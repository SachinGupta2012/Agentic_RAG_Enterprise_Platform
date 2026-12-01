"""Internal document pipeline models."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from app.retrieval.pii import RedactionCounts

DatasetType = Literal["noisy_data", "true_data"]
SUPPORTED_EXTENSIONS = frozenset({".pdf", ".html", ".txt", ".docx", ".pptx"})


@dataclass(frozen=True)
class ParsedSection:
    """A parser-owned logical section before token-aware chunking."""

    text: str
    section: str
    position: int


@dataclass(frozen=True)
class ParsedDocument:
    """A normalized source document with stable provenance."""

    path: Path
    source: str
    source_id: str
    source_sha256: str
    dataset_type: DatasetType
    title: str
    extension: str
    sections: tuple[ParsedSection, ...]


@dataclass(frozen=True)
class DocumentChunk:
    """A redacted document chunk ready for Qdrant inference and storage."""

    chunk_id: str
    source_id: str
    source_sha256: str
    source: str
    title: str
    section: str
    position: int
    chunk_index: int
    token_start: int
    token_end: int
    token_count: int
    dataset_type: DatasetType
    extension: str
    text: str
    dense_text: str
    pii_redactions: RedactionCounts
    dense_strategy: str = "title-section-head-middle-tail-v1"
    schema_version: str = "document-chunk-v2"


@dataclass(frozen=True)
class DocumentCandidate:
    """A retrieved chunk before or after reranking."""

    chunk_id: str
    text: str
    source: str
    title: str
    section: str
    position: int
    chunk_index: int
    dataset_type: DatasetType
    score: float
    rerank_score: float | None = None
    metadata: dict[str, object] = field(default_factory=dict)
