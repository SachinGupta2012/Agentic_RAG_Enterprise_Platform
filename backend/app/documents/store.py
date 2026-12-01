"""Qdrant collection adapter for parsed document chunks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from qdrant_client import QdrantClient, models

from app.core.config import DocumentSettings, Settings
from app.core.io_budget import read_timeout
from app.documents.models import DatasetType, DocumentCandidate, DocumentChunk
from app.documents.schemas import DocumentFilters, DocumentHealthResponse
from app.retrieval.store import (
    RetrievalCollectionMissing,
    RetrievalDimensionMismatch,
    RetrievalNotConfigured,
    RetrievalUnavailable,
)

DOCUMENT_PAYLOAD_INDEXES: dict[str, Any] = {
    "source_id": models.PayloadSchemaType.KEYWORD,
    "source": models.PayloadSchemaType.KEYWORD,
    "dataset_type": models.PayloadSchemaType.KEYWORD,
    "extension": models.PayloadSchemaType.KEYWORD,
    "schema_version": models.PayloadSchemaType.KEYWORD,
    "position": models.PayloadSchemaType.INTEGER,
}


def build_document_filter(filters: DocumentFilters) -> models.Filter | None:
    conditions: list[models.FieldCondition] = []
    if filters.dataset_type:
        conditions.append(
            models.FieldCondition(
                key="dataset_type", match=models.MatchValue(value=filters.dataset_type)
            )
        )
    if filters.source:
        conditions.append(
            models.FieldCondition(key="source", match=models.MatchValue(value=filters.source))
        )
    return models.Filter(must=conditions) if conditions else None


def build_document_point(
    chunk: DocumentChunk,
    *,
    dense_model: str,
    sparse_model: str,
    dense_vector: str,
    sparse_vector: str,
) -> models.PointStruct:
    return models.PointStruct(
        id=chunk.chunk_id,
        vector={
            dense_vector: models.Document(text=chunk.dense_text, model=dense_model),
            sparse_vector: models.Document(text=chunk.text, model=sparse_model),
        },
        payload={
            "chunk_id": chunk.chunk_id,
            "source_id": chunk.source_id,
            "source_sha256": chunk.source_sha256,
            "source": chunk.source,
            "title": chunk.title,
            "section": chunk.section,
            "position": chunk.position,
            "chunk_index": chunk.chunk_index,
            "token_start": chunk.token_start,
            "token_end": chunk.token_end,
            "token_count": chunk.token_count,
            "dataset_type": chunk.dataset_type,
            "extension": chunk.extension,
            "text": chunk.text,
            "dense_strategy": chunk.dense_strategy,
            "pii_redactions": chunk.pii_redactions.as_dict(),
            "schema_version": chunk.schema_version,
        },
    )


class QdrantDocumentStore:
    """A separate document collection in the existing Qdrant deployment."""

    def __init__(
        self,
        settings: Settings,
        document_settings: DocumentSettings,
        client: QdrantClient | None = None,
    ) -> None:
        if document_settings.collection == settings.qdrant_collection:
            raise ValueError("Document and ticket collections must be different")
        self.settings = settings
        self.document_settings = document_settings
        self._client = client

    @property
    def collection_name(self) -> str:
        return self.document_settings.collection

    @property
    def client(self) -> QdrantClient:
        if self._client is None:
            url = self.settings.qdrant_url.strip()
            api_key = self.settings.qdrant_api_key_value.strip()
            if not url or not api_key:
                raise RetrievalNotConfigured(
                    "Qdrant is not configured. Set QDRANT_URL and QDRANT_API_KEY."
                )
            try:
                self._client = QdrantClient(
                    url=url,
                    api_key=api_key,
                    cloud_inference=True,
                    timeout=self.settings.retrieval_timeout_seconds,
                )
            except Exception as exc:  # pragma: no cover - environmental constructor failure
                raise RetrievalUnavailable("Could not initialize Qdrant.") from exc
        return self._client

    def ensure_collection(self) -> None:
        if not self.client.collection_exists(self.collection_name):
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config={
                    self.settings.qdrant_dense_vector: models.VectorParams(
                        size=self.settings.qdrant_dense_vector_size,
                        distance=models.Distance.COSINE,
                    )
                },
                sparse_vectors_config={
                    self.settings.qdrant_sparse_vector: models.SparseVectorParams()
                },
            )
        self.validate_dimensions()
        info = self.client.get_collection(self.collection_name)
        existing = set((info.payload_schema or {}).keys())
        for field_name, schema in DOCUMENT_PAYLOAD_INDEXES.items():
            if field_name not in existing:
                self.client.create_payload_index(
                    collection_name=self.collection_name,
                    field_name=field_name,
                    field_schema=schema,
                    wait=True,
                )

    def validate_dimensions(self) -> int:
        info = self.client.get_collection(self.collection_name)
        vectors = info.config.params.vectors
        params = (
            vectors.get(self.settings.qdrant_dense_vector)
            if isinstance(vectors, Mapping)
            else vectors
        )
        if params is None:
            raise RetrievalDimensionMismatch(
                f"Document collection has no vector named {self.settings.qdrant_dense_vector!r}"
            )
        actual = int(params.size)
        if actual != self.settings.qdrant_dense_vector_size:
            raise RetrievalDimensionMismatch(
                f"Document collection dimension {actual} does not match configured dimension "
                f"{self.settings.qdrant_dense_vector_size}"
            )
        return actual

    def health(self) -> DocumentHealthResponse:
        if not self.client.collection_exists(self.collection_name):
            raise RetrievalCollectionMissing("Document collection is not ready")
        size = self.validate_dimensions()
        try:
            count = int(self.client.count(collection_name=self.collection_name, exact=True).count)
        except Exception as exc:
            raise RetrievalUnavailable("Document collection is unavailable") from exc
        return DocumentHealthResponse(
            collection=self.collection_name,
            chunk_count=count,
            dense_model=self.settings.qdrant_dense_model,
            sparse_model=self.settings.qdrant_sparse_model,
            dense_vector_size=size,
            reranker_model=self.document_settings.reranker_model,
        )

    def replace_source_chunks(self, chunks: Sequence[DocumentChunk], *, batch_size: int) -> int:
        """Upsert deterministic chunks, then remove stale IDs for the same source."""

        if not chunks:
            return 0
        source_ids = {chunk.source_id for chunk in chunks}
        if len(source_ids) != 1:
            raise ValueError("replace_source_chunks requires exactly one source")
        source_id = chunks[0].source_id
        old_ids = self._source_chunk_ids(source_id)
        new_ids = {chunk.chunk_id for chunk in chunks}
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start : start + batch_size]
            self.client.upsert(
                collection_name=self.collection_name,
                points=[
                    build_document_point(
                        chunk,
                        dense_model=self.settings.qdrant_dense_model,
                        sparse_model=self.settings.qdrant_sparse_model,
                        dense_vector=self.settings.qdrant_dense_vector,
                        sparse_vector=self.settings.qdrant_sparse_vector,
                    )
                    for chunk in batch
                ],
                wait=True,
            )
        stale = sorted(old_ids - new_ids)
        if stale:
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=models.PointIdsList(points=stale),
                wait=True,
            )
        return len(chunks)

    def _source_chunk_ids(self, source_id: str) -> set[str]:
        found: set[str] = set()
        offset: Any = None
        source_filter = models.Filter(
            must=[models.FieldCondition(key="source_id", match=models.MatchValue(value=source_id))]
        )
        while True:
            points, offset = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=source_filter,
                limit=256,
                offset=offset,
                with_payload=False,
                with_vectors=False,
            )
            found.update(str(point.id) for point in points)
            if offset is None:
                return found

    def search_candidates(
        self, query: str, *, candidate_k: int, filters: DocumentFilters
    ) -> list[DocumentCandidate]:
        query_filter = build_document_filter(filters)
        try:
            response = self.client.query_points(
                collection_name=self.collection_name,
                prefetch=[
                    models.Prefetch(
                        query=models.Document(text=query, model=self.settings.qdrant_dense_model),
                        using=self.settings.qdrant_dense_vector,
                        filter=query_filter,
                        limit=max(candidate_k, self.settings.retrieval_prefetch_limit),
                    ),
                    models.Prefetch(
                        query=models.Document(text=query, model=self.settings.qdrant_sparse_model),
                        using=self.settings.qdrant_sparse_vector,
                        filter=query_filter,
                        limit=max(candidate_k, self.settings.retrieval_prefetch_limit),
                    ),
                ],
                query=models.RrfQuery(rrf=models.Rrf(k=self.settings.retrieval_rrf_k)),
                query_filter=query_filter,
                limit=candidate_k,
                with_payload=True,
                with_vectors=False,
                **read_timeout(),
            )
        except Exception as exc:
            raise RetrievalUnavailable("Document retrieval is unavailable") from exc
        candidates: list[DocumentCandidate] = []
        for point in response.points:
            payload = dict(point.payload or {})
            if payload.get("schema_version") not in {"document-chunk-v1", "document-chunk-v2"}:
                continue
            dataset_type = str(payload.get("dataset_type") or "")
            if dataset_type not in {"noisy_data", "true_data"}:
                continue
            candidates.append(
                DocumentCandidate(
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
            )
        return candidates

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
