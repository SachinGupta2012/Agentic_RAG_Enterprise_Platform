"""Hybrid retrieval, MMR diversification, and reranking orchestration."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from app.core.config import DocumentSettings
from app.documents.models import DocumentCandidate
from app.documents.reranking import RankedCandidate, mmr_select
from app.documents.schemas import DocumentHit, DocumentSearchRequest, DocumentSearchResponse
from app.documents.store import QdrantDocumentStore
from app.documents.windows import section_windows
from app.generation.coverage import coverage_probes, observe_coverage
from app.generation.requirements import documented_steps, representatives, terms
from app.observability import evidence_stage, fields, span
from app.retrieval.pii import redact_pii


class Reranker(Protocol):
    def rerank(
        self, query: str, candidates: Sequence[DocumentCandidate], *, top_n: int
    ) -> list[RankedCandidate]: ...


@dataclass(frozen=True)
class DocumentRetrievalResult:
    query: str
    ranked: list[RankedCandidate]
    latency_ms: float
    query_pii_redactions: dict[str, int]


def _snippet(text: str, limit: int = 900) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:-") + "..."


class FacetSearchRequest(DocumentSearchRequest):
    """Internal query; the public search endpoint continues to use DocumentSearchRequest."""

    facets: tuple[str, ...]


def _responsibility_section(query: str, candidates: Sequence[DocumentCandidate]) -> str:
    """Prefer a component's own description when it explicitly performs the requested action."""
    request = re.search(
        r"\b(?:which|what|who)\b[^?]{0,100}?\b(?:selects?|chooses?|assigns?)\s+(.+)", query, re.I
    )
    if not request:
        return ""
    objects = terms(request[1])
    for item in candidates:
        heading = item.section.strip()
        if not re.fullmatch(r"[\w-]+(?: [\w-]+){0,2}", heading) or not re.search(
            r"\b" + re.escape(heading) + r"\b", item.text[:160], re.I
        ):
            continue
        for match in re.finditer(
            r"\b(?:selects?|chooses?|assigns?|finds? (?:an? )?(?:suitable|matching|available))\s+([^.;!?]{1,90})",
            item.text,
            re.I,
        ):
            if terms(match[1]) & objects:
                return item.chunk_id
    return ""


class DocumentRetriever:
    def __init__(
        self,
        store: QdrantDocumentStore,
        reranker: Reranker,
        settings: DocumentSettings,
    ) -> None:
        self.store = store
        self.reranker = reranker
        self.settings = settings

    @span("retrieval.document")
    def retrieve(self, request: DocumentSearchRequest) -> DocumentRetrievalResult:
        started = time.perf_counter()
        query, redactions = redact_pii(request.query)
        candidate_k = max(self.settings.candidate_k, request.top_k * 3)
        with span("retrieval.document_candidates"):
            retrieved = self.store.search_candidates(
                query,
                candidate_k=candidate_k,
                filters=request.filters,
            )
            evidence_stage("document_candidates", ("DOC:" + c.chunk_id[:12] for c in retrieved))
        diversified = mmr_select(
            retrieved,
            limit=min(len(retrieved), max(request.top_k * 3, request.top_k)),
            relevance_weight=self.settings.mmr_lambda,
        )
        facets = (
            (*request.facets, *documented_steps(query, [c.text for c in retrieved]))
            if isinstance(request, FacetSearchRequest)
            else ()
        )
        responsibility = (
            _responsibility_section(query, retrieved)
            if isinstance(request, FacetSearchRequest) and not facets
            else ""
        )
        if coverage_probes.get():
            for item in retrieved:
                observe_coverage("fused", item.text, item.source)
        if responsibility:
            leading = next(c for c in retrieved if c.chunk_id == responsibility)
            diversified = ([leading] + [c for c in diversified if c.chunk_id != responsibility])[
                : len(diversified)
            ]
        if facets:
            evidence = [f"{c.section} {c.title} {c.text}" for c in retrieved]
            pinned = [retrieved[i] for i in representatives(facets, evidence)[: request.top_k]]
            ids = {c.chunk_id for c in pinned}
            diversified = (pinned + [c for c in diversified if c.chunk_id not in ids])[
                : len(diversified)
            ]
        if isinstance(request, FacetSearchRequest):
            # Existing Qdrant points locate parent chunks. The reranker sees the
            # most relevant child of each parent, within its existing candidate limit.
            focus = query + " " + " ".join(facets)
            children = []
            for c in diversified:
                windows = section_windows(c.text, self.settings.retrieval_window_tokens)
                if not windows:
                    continue
                if len(windows) == 1 and windows[0] == c.text:
                    children.append(c)
                    continue
                winner = (representatives([focus], windows) or [0])[0]
                children.append(
                    replace(
                        c,
                        text=windows[winner],
                        metadata={**c.metadata, "section_windows": windows, "window_index": winner},
                    )
                )
            diversified = children
        fields(candidates=len(retrieved))
        if coverage_probes.get():
            for item in diversified:
                observe_coverage("mmr", item.text, item.source)
        with span("retrieval.rerank"):
            evidence_stage("rerank_input", ("DOC:" + c.chunk_id[:12] for c in diversified))
            fields(candidates=len(diversified))
            ranked = self.reranker.rerank(
                query,
                diversified,
                top_n=len(diversified) if facets or responsibility else request.top_k,
            )
            if facets:
                # Use one reranker call on the same candidates. Reserve slots before
                # cutting the returned ranking down to the caller's original limit.
                texts = [
                    f"{r.candidate.section} {r.candidate.title} {r.candidate.text}" for r in ranked
                ]
                indices = representatives(facets, texts)
                order = indices + [i for i in range(len(ranked)) if i not in indices]
                ranked = [ranked[i] for i in order[: request.top_k]]
            elif responsibility:
                ranked = sorted(ranked, key=lambda r: r.candidate.chunk_id != responsibility)[
                    : request.top_k
                ]
            fields(hits=len(ranked))
            evidence_stage("rerank_selected", ("DOC:" + r.candidate.chunk_id[:12] for r in ranked))
        return DocumentRetrievalResult(
            query=query,
            ranked=ranked,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            query_pii_redactions=redactions.as_dict(),
        )

    def search(self, request: DocumentSearchRequest) -> DocumentSearchResponse:
        result = self.retrieve(request)
        hits = [
            DocumentHit(
                citation=index,
                chunk_id=item.candidate.chunk_id,
                score=item.candidate.score,
                rerank_score=item.score,
                source=item.candidate.source,
                title=item.candidate.title,
                section=item.candidate.section,
                position=item.candidate.position,
                chunk_index=item.candidate.chunk_index,
                dataset_type=item.candidate.dataset_type,
                snippet=_snippet(item.candidate.text),
            )
            for index, item in enumerate(result.ranked, 1)
        ]
        return DocumentSearchResponse(
            query=result.query,
            hits=hits,
            count=len(hits),
            collection=self.store.collection_name,
            dense_model=self.store.settings.qdrant_dense_model,
            sparse_model=self.store.settings.qdrant_sparse_model,
            reranker_model=self.settings.reranker_model,
            latency_ms=result.latency_ms,
            query_pii_redactions=result.query_pii_redactions,
        )
