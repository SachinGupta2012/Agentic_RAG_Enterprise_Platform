"""Diversification and hosted Jina reranking for document chunks."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from app.core.config import DocumentSettings
from app.documents.cache import RerankCache, RerankValues
from app.documents.models import DocumentCandidate
from app.observability import fields


class RerankerError(RuntimeError):
    """Sanitized reranker failure."""


class RerankerNotConfigured(RerankerError):
    """The configured reranker lacks a credential."""


@dataclass(frozen=True)
class RankedCandidate:
    candidate: DocumentCandidate
    score: float


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[\w'-]+", text.casefold()))


def _jaccard(left: str, right: str) -> float:
    left_terms, right_terms = _terms(left), _terms(right)
    union = left_terms | right_terms
    return len(left_terms & right_terms) / len(union) if union else 0.0


def mmr_select(
    candidates: Sequence[DocumentCandidate], *, limit: int, relevance_weight: float
) -> list[DocumentCandidate]:
    """Diversify fused retrieval candidates with a bounded lexical MMR pass."""

    if limit < 1:
        return []
    if not 0 <= relevance_weight <= 1:
        raise ValueError("relevance_weight must be between zero and one")
    remaining = list(candidates)
    selected: list[DocumentCandidate] = []
    max_score = max((abs(candidate.score) for candidate in remaining), default=1.0) or 1.0
    while remaining and len(selected) < limit:
        best = max(
            remaining,
            key=lambda candidate: (
                relevance_weight * (candidate.score / max_score)
                - (1 - relevance_weight)
                * max(
                    (_jaccard(candidate.text, chosen.text) for chosen in selected),
                    default=0.0,
                ),
                candidate.score,
                candidate.chunk_id,
            ),
        )
        selected.append(best)
        remaining.remove(best)
    return selected


class JinaReranker:
    """Thin client for Jina's authenticated `/v1/rerank` endpoint."""

    def __init__(
        self,
        settings: DocumentSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        shared_cache: RerankCache | None = None,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.shared_cache = shared_cache
        self._cache: OrderedDict[str, tuple[float, tuple[tuple[int, float], ...]]] = OrderedDict()
        self._cache_lock = threading.Lock()
        self._telemetry = {
            "local_cache_hits": 0,
            "shared_cache_hits": 0,
            "upstream_requests": 0,
            "retry_requests": 0,
        }
        self._telemetry_lock = threading.Lock()

    def _record(self, key: str) -> None:
        with self._telemetry_lock:
            self._telemetry[key] += 1

    def telemetry(self) -> dict[str, int]:
        """Return sanitized request/cache counters for evaluation and operations."""

        with self._telemetry_lock:
            return dict(self._telemetry)

    def _cache_key(self, query: str, candidates: Sequence[DocumentCandidate], top_n: int) -> str:
        value = {
            "model": self.settings.reranker_model,
            "query": query,
            "top_n": top_n,
            "candidates": [
                [candidate.chunk_id, hashlib.sha256(candidate.text.encode()).hexdigest()]
                for candidate in candidates
            ],
        }
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def _cache_get(
        self, key: str, candidates: Sequence[DocumentCandidate]
    ) -> list[RankedCandidate] | None:
        values: RerankValues | None = None
        if self.settings.reranker_cache_max_entries:
            with self._cache_lock:
                cached = self._cache.get(key)
                if cached is not None:
                    expires_at, values = cached
                    if expires_at <= time.monotonic():
                        del self._cache[key]
                        values = None
                    else:
                        self._cache.move_to_end(key)
                        self._record("local_cache_hits")
        if values is None and self.shared_cache is not None:
            values = self.shared_cache.get(key)
            if values is not None:
                self._record("shared_cache_hits")
                self._local_cache_put(key, values)
        if values is None or any(index >= len(candidates) for index, _ in values):
            return None
        return [RankedCandidate(candidates[index], score) for index, score in values]

    def _local_cache_put(self, key: str, values: RerankValues) -> None:
        if (
            not self.settings.reranker_cache_max_entries
            or not self.settings.reranker_cache_ttl_seconds
        ):
            return
        with self._cache_lock:
            self._cache[key] = (
                time.monotonic() + self.settings.reranker_cache_ttl_seconds,
                values,
            )
            self._cache.move_to_end(key)
            while len(self._cache) > self.settings.reranker_cache_max_entries:
                self._cache.popitem(last=False)

    def _cache_put(self, key: str, values: RerankValues) -> None:
        self._local_cache_put(key, values)
        if self.shared_cache is not None:
            self.shared_cache.set(key, values, self.settings.reranker_cache_ttl_seconds)

    def rerank(
        self, query: str, candidates: Sequence[DocumentCandidate], *, top_n: int
    ) -> list[RankedCandidate]:
        if not candidates:
            return []
        api_key = self.settings.jina_api_key_value
        if not api_key:
            raise RerankerNotConfigured("JINA_API_KEY is required for document reranking")
        requested = min(top_n, len(candidates))
        cache_key = self._cache_key(query, candidates, requested)
        cached = self._cache_get(cache_key, candidates)
        fields(cache_hit=cached is not None)
        if cached is not None:
            return cached
        try:
            with httpx.Client(
                transport=self.transport,
                timeout=self.settings.reranker_timeout_seconds,
            ) as client:
                for attempt in range(self.settings.reranker_max_attempts):
                    self._record("upstream_requests")
                    if attempt:
                        self._record("retry_requests")
                    response = client.post(
                        self.settings.reranker_url,
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                        },
                        json={
                            "model": self.settings.reranker_model,
                            "query": query,
                            "documents": [candidate.text for candidate in candidates],
                            "top_n": requested,
                            "return_documents": False,
                        },
                    )
                    if (
                        response.status_code not in {502, 503, 504}
                        or attempt + 1 >= self.settings.reranker_max_attempts
                    ):
                        break
        except httpx.HTTPError as exc:
            raise RerankerError("Document reranker is unavailable") from exc
        if response.status_code != 200:
            raise RerankerError(f"Document reranker failed (HTTP {response.status_code})")
        try:
            body = response.json()
            results = body["results"]
            ranked: list[RankedCandidate] = []
            seen: set[int] = set()
            for result in results:
                index = int(result["index"])
                score = float(result["relevance_score"])
                if index in seen or index < 0 or index >= len(candidates):
                    raise ValueError("invalid reranker index")
                seen.add(index)
                ranked.append(RankedCandidate(candidates[index], score))
            if len(ranked) != requested:
                raise ValueError("incomplete reranker response")
            self._cache_put(
                cache_key,
                tuple(
                    (int(result["index"]), float(result["relevance_score"])) for result in results
                ),
            )
            return ranked
        except (KeyError, TypeError, ValueError) as exc:
            raise RerankerError("Document reranker returned an invalid response") from exc
