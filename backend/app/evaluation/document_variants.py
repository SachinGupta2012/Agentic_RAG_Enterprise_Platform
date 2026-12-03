"""Read-only document retrieval variants used only by offline evaluation."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any, cast

from qdrant_client import models

from app.core.config import DocumentSettings, Settings
from app.core.io_budget import read_timeout
from app.documents.models import DatasetType, DocumentCandidate
from app.documents.reranking import JinaReranker, RankedCandidate, mmr_select
from app.documents.schemas import DocumentFilters
from app.documents.store import QdrantDocumentStore, build_document_filter
from app.evaluation.document_semantic import (
    RETRIEVAL_VARIANTS,
    DocumentVariantRun,
    RetrievalVariant,
    RetrievedDocument,
)
from app.retrieval.pii import redact_pii


class DocumentVariantExecutor:
    """Execute six variants while sharing each query's three base Qdrant searches."""

    def __init__(
        self,
        runtime_settings: Settings,
        document_settings: DocumentSettings,
        reranker: JinaReranker,
        *,
        store: QdrantDocumentStore | None = None,
    ) -> None:
        self.runtime_settings = runtime_settings
        self.document_settings = document_settings
        self.reranker = reranker
        self.store = store or QdrantDocumentStore(runtime_settings, document_settings)

    def close(self) -> None:
        self.store.close()

    def run_query(
        self,
        query_id: str,
        query: str,
        *,
        top_k: int = 10,
        variants: Sequence[RetrievalVariant] = RETRIEVAL_VARIANTS,
    ) -> list[DocumentVariantRun]:
        """Run all variants without duplicating identical hybrid candidate retrieval."""

        if top_k != 10:
            raise ValueError("the frozen document benchmark requires top_k=10")
        requested = set(variants)
        if requested - set(RETRIEVAL_VARIANTS):
            raise ValueError("unknown retrieval variant")
        if not requested:
            return []
        normalized_query = redact_pii(query)[0]
        dense, dense_ms, dense_error = (
            self._safe_base_search(normalized_query, mode="dense", limit=top_k)
            if "dense" in requested
            else ([], 0.0, None)
        )
        sparse, sparse_ms, sparse_error = (
            self._safe_base_search(normalized_query, mode="sparse", limit=top_k)
            if "sparse" in requested
            else ([], 0.0, None)
        )
        candidate_depth = max(self.document_settings.candidate_k, top_k * 3)
        hybrid, hybrid_ms, hybrid_error = (
            self._safe_base_search(normalized_query, mode="hybrid", limit=candidate_depth)
            if requested - {"dense", "sparse"}
            else ([], 0.0, None)
        )
        runs = [
            self._run(query_id, "dense", dense, dense_ms, dense_error, top_k),
            self._run(query_id, "sparse", sparse, sparse_ms, sparse_error, top_k),
            self._run(query_id, "hybrid_rrf", hybrid, hybrid_ms, hybrid_error, top_k),
        ]
        if hybrid_error:
            for variant in (
                "hybrid_rrf_mmr",
                "hybrid_rrf_jina",
                "hybrid_rrf_mmr_jina",
            ):
                runs.append(self._run(query_id, variant, [], hybrid_ms, hybrid_error, top_k))
            return [run for run in runs if run.variant in requested]

        mmr_started = time.perf_counter()
        mmr_top = mmr_select(
            hybrid,
            limit=top_k,
            relevance_weight=self.document_settings.mmr_lambda,
        )
        mmr_ms = hybrid_ms + (time.perf_counter() - mmr_started) * 1000
        runs.append(self._run(query_id, "hybrid_rrf_mmr", mmr_top, mmr_ms, None, top_k))
        if "hybrid_rrf_jina" in requested:
            runs.append(
                self._reranked_run(
                    query_id,
                    "hybrid_rrf_jina",
                    normalized_query,
                    hybrid,
                    hybrid_ms,
                    top_k,
                )
            )
        diversified = mmr_select(
            hybrid,
            limit=min(len(hybrid), max(top_k * 3, top_k)),
            relevance_weight=self.document_settings.mmr_lambda,
        )
        if "hybrid_rrf_mmr_jina" in requested:
            runs.append(
                self._reranked_run(
                    query_id,
                    "hybrid_rrf_mmr_jina",
                    normalized_query,
                    diversified,
                    hybrid_ms,
                    top_k,
                )
            )
        return [run for run in runs if run.variant in requested]

    def _safe_base_search(
        self, query: str, *, mode: str, limit: int
    ) -> tuple[list[DocumentCandidate], float, str | None]:
        started = time.perf_counter()
        try:
            return (
                self._base_search(query, mode=mode, limit=limit),
                round((time.perf_counter() - started) * 1000, 2),
                None,
            )
        except Exception as exc:
            latency = round((time.perf_counter() - started) * 1000, 2)
            return [], latency, f"{type(exc).__name__}: document retrieval failed"

    def _base_search(self, query: str, *, mode: str, limit: int) -> list[DocumentCandidate]:
        query_filter = build_document_filter(DocumentFilters())
        if mode == "hybrid":
            response = self.store.client.query_points(
                collection_name=self.store.collection_name,
                prefetch=[
                    models.Prefetch(
                        query=models.Document(
                            text=query, model=self.runtime_settings.qdrant_dense_model
                        ),
                        using=self.runtime_settings.qdrant_dense_vector,
                        filter=query_filter,
                        limit=max(limit, self.runtime_settings.retrieval_prefetch_limit),
                    ),
                    models.Prefetch(
                        query=models.Document(
                            text=query, model=self.runtime_settings.qdrant_sparse_model
                        ),
                        using=self.runtime_settings.qdrant_sparse_vector,
                        filter=query_filter,
                        limit=max(limit, self.runtime_settings.retrieval_prefetch_limit),
                    ),
                ],
                query=models.RrfQuery(rrf=models.Rrf(k=self.runtime_settings.retrieval_rrf_k)),
                query_filter=query_filter,
                limit=limit,
                with_payload=True,
                with_vectors=False,
                **read_timeout(),
            )
        else:
            dense = mode == "dense"
            response = self.store.client.query_points(
                collection_name=self.store.collection_name,
                query=models.Document(
                    text=query,
                    model=(
                        self.runtime_settings.qdrant_dense_model
                        if dense
                        else self.runtime_settings.qdrant_sparse_model
                    ),
                ),
                using=(
                    self.runtime_settings.qdrant_dense_vector
                    if dense
                    else self.runtime_settings.qdrant_sparse_vector
                ),
                query_filter=query_filter,
                limit=limit,
                with_payload=True,
                with_vectors=False,
                **read_timeout(),
            )
        return [
            candidate
            for point in response.points
            if (candidate := self._candidate(point)) is not None
        ]

    @staticmethod
    def _candidate(point: Any) -> DocumentCandidate | None:
        payload: Mapping[str, Any] = point.payload or {}
        if payload.get("schema_version") not in {"document-chunk-v1", "document-chunk-v2"}:
            return None
        dataset_type = str(payload.get("dataset_type") or "")
        if dataset_type not in {"noisy_data", "true_data"}:
            return None
        return DocumentCandidate(
            chunk_id=str(point.id),
            text=str(payload.get("text") or ""),
            source=str(payload.get("source") or ""),
            title=str(payload.get("title") or ""),
            section=str(payload.get("section") or ""),
            position=int(payload.get("position") or 1),
            chunk_index=int(payload.get("chunk_index") or 1),
            dataset_type=cast(DatasetType, dataset_type),
            score=float(point.score),
        )

    def _reranked_run(
        self,
        query_id: str,
        variant: RetrievalVariant,
        query: str,
        candidates: Sequence[DocumentCandidate],
        base_latency_ms: float,
        top_k: int,
    ) -> DocumentVariantRun:
        started = time.perf_counter()
        try:
            ranked = self.reranker.rerank(query, candidates, top_n=top_k)
            latency = base_latency_ms + (time.perf_counter() - started) * 1000
            return self._ranked_run(query_id, variant, ranked, latency)
        except Exception as exc:
            latency = base_latency_ms + (time.perf_counter() - started) * 1000
            return DocumentVariantRun(
                query_id=query_id,
                variant=variant,
                documents=[],
                latency_ms=round(latency, 2),
                error=f"{type(exc).__name__}: document reranking failed",
            )

    def _run(
        self,
        query_id: str,
        variant: RetrievalVariant,
        candidates: Sequence[DocumentCandidate],
        latency_ms: float,
        error: str | None,
        top_k: int,
    ) -> DocumentVariantRun:
        if error:
            return DocumentVariantRun(
                query_id=query_id,
                variant=variant,
                documents=[],
                latency_ms=round(latency_ms, 2),
                error=error,
            )
        ranked = [RankedCandidate(candidate, candidate.score) for candidate in candidates[:top_k]]
        return self._ranked_run(query_id, variant, ranked, latency_ms)

    @staticmethod
    def _ranked_run(
        query_id: str,
        variant: RetrievalVariant,
        ranked: Sequence[RankedCandidate],
        latency_ms: float,
    ) -> DocumentVariantRun:
        documents = [
            RetrievedDocument(
                chunk_id=item.candidate.chunk_id,
                score=item.candidate.score,
                rerank_score=(item.score if variant.endswith("jina") else None),
                source=item.candidate.source,
                title=item.candidate.title,
                section=item.candidate.section,
                position=item.candidate.position,
                chunk_index=item.candidate.chunk_index,
                dataset_type=item.candidate.dataset_type,
                text=item.candidate.text,
            )
            for item in ranked
        ]
        return DocumentVariantRun(
            query_id=query_id,
            variant=variant,
            documents=documents,
            latency_ms=round(latency_ms, 2),
        )
