"""Public schemas for document retrieval and grounded answering."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.documents.models import DatasetType
from app.generation.config import Provider


class DocumentFilters(BaseModel):
    dataset_type: DatasetType | None = None
    source: str | None = Field(default=None, max_length=500)

    @field_validator("source")
    @classmethod
    def normalize_source(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().replace("\\", "/")
        return normalized or None


class DocumentSearchRequest(BaseModel):
    query: str = Field(min_length=3, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=10)
    filters: DocumentFilters = Field(default_factory=DocumentFilters)

    @field_validator("query")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if len(normalized) < 3:
            raise ValueError("query must contain at least 3 characters")
        return normalized


class DocumentAnswerRequest(DocumentSearchRequest):
    provider: Provider | None = None


class DocumentHit(BaseModel):
    citation: int = Field(ge=1)
    chunk_id: str
    score: float
    rerank_score: float
    source: str
    title: str
    section: str
    position: int = Field(ge=1)
    chunk_index: int = Field(ge=1)
    dataset_type: DatasetType
    snippet: str


class DocumentSearchResponse(BaseModel):
    query: str
    hits: list[DocumentHit]
    count: int
    collection: str
    dense_model: str
    sparse_model: str
    reranker_model: str
    retrieval_mode: Literal["hybrid_rrf_mmr_rerank"] = "hybrid_rrf_mmr_rerank"
    latency_ms: float
    query_pii_redactions: dict[str, int] = Field(default_factory=dict)


class DocumentHealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    collection: str
    chunk_count: int = Field(ge=0)
    dense_model: str
    sparse_model: str
    dense_vector_size: int = Field(ge=1)
    reranker_model: str


class DocumentEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    citation: int = Field(ge=1, le=10)
    quote: str | None = Field(default=None, min_length=12, max_length=600)
    passage_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def evidence_reference(self) -> DocumentEvidence:
        if self.quote is None and self.passage_id is None:
            raise ValueError("Evidence needs a quotation or a supplied passage ID")
        return self


class DocumentClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=3, max_length=1200)
    evidence: list[DocumentEvidence] = Field(min_length=1, max_length=3)


class DocumentPartCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    part_id: str = Field(min_length=1, max_length=10)
    claim_indices: list[int] = Field(default_factory=list, max_length=5)


class DocumentGeneratedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["answered", "insufficient_evidence"]
    claims: list[DocumentClaim] = Field(max_length=5)
    coverage: list[DocumentPartCoverage] = Field(default_factory=list, max_length=30)
    unanswered_aspects: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("unanswered_aspects")
    @classmethod
    def bounded_aspects(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or len(value) > 300 for value in values):
            raise ValueError("Missing aspects must be short descriptions")
        return values


class DocumentSelectedEvidence(BaseModel):
    """Transport schema: generation selects passages, never copies quotations."""

    model_config = ConfigDict(extra="forbid", strict=True)
    citation: int = Field(ge=1, le=10)
    passage_id: int = Field(ge=1)


class DocumentSelectedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=3, max_length=1200)
    evidence: list[DocumentSelectedEvidence] = Field(min_length=1, max_length=3)


class DocumentStructuredPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["answered", "insufficient_evidence"]
    claims: list[DocumentSelectedClaim] = Field(max_length=5)
    coverage: list[DocumentPartCoverage] = Field(max_length=30)
    unanswered_aspects: list[str] = Field(max_length=5)


def document_response_schema() -> dict[str, Any]:
    """Make every transport property required, retaining runtime compatibility defaults."""

    def strict(node: Any) -> Any:
        if isinstance(node, list):
            return [strict(value) for value in node]
        if not isinstance(node, dict):
            return node
        result = {
            key: strict(value) for key, value in node.items() if key not in {"title", "default"}
        }
        if result.get("type") == "object":
            result["required"] = list(result["properties"])
            result["additionalProperties"] = False
        return result

    schema: dict[str, Any] = strict(DocumentStructuredPayload.model_json_schema())
    return schema


class DocumentAnswerResponse(BaseModel):
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    sources: list[DocumentHit]
    reason: Literal["grounded_answer", "no_context", "model_abstained", "unverified_evidence"]
    provider: Provider
    model: str
    prompt_version: str
    collection: str
    reranker_model: str
    llm_called: bool
    retrieval_latency_ms: float
    generation_latency_ms: float
    total_latency_ms: float
    context_sha256: str
    usage: dict[str, int] = Field(default_factory=dict)
    query_pii_redactions: dict[str, int] = Field(default_factory=dict)
