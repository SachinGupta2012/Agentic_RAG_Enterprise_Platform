"""Application settings loaded from environment variables and `.env`."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """Runtime configuration for the backend."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Enterprise Support Intelligence Platform"
    app_env: str = "development"
    api_allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "::1")
    api_browser_origins: tuple[str, ...] = tuple(
        f"http://{host}:{port}"
        for host in ("localhost", "127.0.0.1", "[::1]")
        for port in (5173, 4173, 8000)
    )
    api_v1_prefix: str = "/api/v1"
    database_url: SecretStr = SecretStr("")
    database_direct_url: SecretStr = SecretStr("")
    persistence_enabled: bool = False
    cloud_worker_name: str = ""
    # (per browser, shared across all guests); per minute except chat_daily.
    guest_limits: dict[str, tuple[int, int]] = {
        "chat": (3, 6),
        "chat_daily": (15, 100),
        "search": (12, 60),
        "workspace": (90, 300),
    }
    observability_enabled: bool = False
    observability_export: Literal["console", "collector"] = "console"
    observability_collector_port: int = Field(default=4318, ge=1, le=65535)
    observability_collector_autostart: bool = True
    observability_collector_executable: str = ""
    stream_poll_seconds: float = Field(default=0.8, ge=0.2, le=10)
    stream_heartbeat_seconds: int = Field(default=12, ge=2, le=60)
    stream_max_clients: int = Field(default=12, ge=1, le=64)
    stream_max_workers: int = Field(default=4, ge=1, le=16)
    generation_repair_min_output_tokens: int = Field(default=512, ge=256, le=4096)
    stream_context_chars: int = Field(default=240, ge=40, le=500)
    database_schema: str = Field(default="rag_application", pattern=r"^[a-z][a-z0-9_]{0,62}$")
    database_pool_size: int = Field(default=3, ge=1, le=10)
    database_timeout_seconds: int = Field(default=10, ge=1, le=60)
    persistence_retention_days: int = Field(default=90, ge=1, le=90)
    persistence_cleanup_seconds: int = Field(default=60, ge=1, le=3600)
    persistence_lease_seconds: int = Field(default=300, ge=30, le=3600)

    # Qdrant Cloud. The alias keeps the old misspelled variable working.
    qdrant_url: str = ""
    qdrant_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("QDRANT_API_KEY", "QUADRANT_API_KEY"),
    )
    qdrant_collection: str = "support_tickets_v1"
    qdrant_dense_model: str = "sentence-transformers/all-minilm-l6-v2"
    qdrant_sparse_model: str = "qdrant/bm25"
    qdrant_dense_vector: str = "dense"
    qdrant_sparse_vector: str = "bm25"
    qdrant_dense_vector_size: int = Field(default=384, ge=1)

    # Retrieval behaviour.
    retrieval_default_mode: Literal["dense", "sparse", "hybrid"] = "hybrid"
    retrieval_prefetch_limit: int = 50
    historical_ticket_top_k: int = Field(default=5, ge=1, le=5)
    ticket_comparison_candidate_limit: int = Field(default=20, ge=1, le=50)
    ticket_comparison_branch_slots: int = Field(default=3, ge=2, le=5)
    retrieval_rrf_k: int = Field(default=60, ge=1)
    retrieval_timeout_seconds: int = 60
    retrieval_batch_size: int = 64

    @property
    def qdrant_api_key_value(self) -> str:
        """Return the API key without exposing it in logs or reprs."""

        return self.qdrant_api_key.get_secret_value()


class DocumentSettings(BaseSettings):
    """Multi-format document ingestion and retrieval settings."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ENV_FILE,
        env_prefix="DOCUMENT_",
        case_sensitive=False,
        extra="ignore",
    )

    noisy_root: Path = Path("data/noisy_data")
    true_root: Path = Path("data/true_data")
    collection: str = "support_documents_v2"
    chunk_tokens: int = Field(default=800, ge=800, le=1200)
    chunk_overlap_tokens: int = Field(default=100, ge=80, le=180)
    dense_text_tokens: int = Field(default=256, ge=64, le=256)
    candidate_k: int = Field(default=20, ge=5, le=50)
    answer_chunk_chars: int = Field(default=2400, ge=600, le=8000)
    answer_passage_chars: int = Field(default=500, ge=100, le=600)
    retrieval_window_tokens: int = Field(default=300, ge=250, le=350)
    procedure_candidate_depth: int = Field(default=10, ge=3, le=10)
    top_k: int = Field(default=5, ge=1, le=10)
    mmr_lambda: float = Field(default=0.7, ge=0, le=1)
    max_file_bytes: int = Field(default=25 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    reranker_provider: Literal["jina"] = "jina"
    reranker_model: str = "jina-reranker-v2-base-multilingual"
    reranker_url: str = "https://api.jina.ai/v1/rerank"
    reranker_timeout_seconds: float = Field(default=30, gt=0, le=60)
    reranker_max_attempts: int = Field(default=2, ge=1, le=2)
    reranker_cache_ttl_seconds: int = Field(default=300, ge=0, le=3600)
    reranker_cache_max_entries: int = Field(default=128, ge=0, le=1024)
    jina_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="JINA_API_KEY")
    valkey_url: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("VALKEY_URL", "REDIS_URL")
    )
    valkey_key_prefix: str = Field(default="support-rag", min_length=1, max_length=64)
    valkey_socket_timeout_seconds: float = Field(default=2, gt=0, le=10)

    @model_validator(mode="after")
    def valid_document_bounds(self) -> "DocumentSettings":
        if self.chunk_overlap_tokens >= self.chunk_tokens:
            raise ValueError("Document chunk overlap must be smaller than chunk size")
        if self.top_k > self.candidate_k:
            raise ValueError("Document top_k cannot exceed candidate_k")
        return self

    @property
    def jina_api_key_value(self) -> str:
        return self.jina_api_key.get_secret_value().strip()

    @property
    def valkey_url_value(self) -> str:
        return self.valkey_url.get_secret_value().strip()


class GroundingPilotSettings(BaseSettings):
    """Bounds for the optional, read-only 40-question generation evaluation."""

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="GROUNDING_PILOT_", extra="ignore"
    )
    retrieval_path: Path = Path("data/processed/tickets_retrieval.parquet")
    output_root: Path = Path("data/eval")
    deadline_seconds: int = Field(default=900, ge=60, le=900)
    max_quota_wait_seconds: int = Field(default=60, ge=1, le=60)
    audit_deadline_seconds: int = Field(default=300, ge=60, le=300)
    audit_max_output_tokens: int = Field(default=1024, ge=512, le=1536)
    corrected_deadline_seconds: int = Field(default=600, ge=60, le=600)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance."""

    return Settings()


@lru_cache(maxsize=1)
def get_document_settings() -> DocumentSettings:
    return DocumentSettings()


# Shared preprocessing configuration; runtime Qdrant settings above remain independent.
COLUMN_ALIASES = {
    "subject": ("subject", "title", "ticket_subject"),
    "customer_query": (
        "body",
        "description",
        "query",
        "message",
        "ticket_description",
        "customer_query",
    ),
    "agent_response": ("answer", "response", "resolution", "agent_response"),
    "category": ("type", "category", "ticket_type"),
    "department": ("queue", "department", "team"),
    "priority": ("priority", "urgency"),
    "language": ("language", "lang"),
}
PRIORITIES = {
    "low": "low",
    "1": "low",
    "p1": "low",
    "medium": "medium",
    "normal": "medium",
    "moderate": "medium",
    "2": "medium",
    "p2": "medium",
    "high": "high",
    "3": "high",
    "p3": "high",
    "urgent": "high",
    "critical": "critical",
    "4": "critical",
    "p4": "critical",
    "severe": "critical",
}
CATEGORIES = {
    "incident": "Incident",
    "request": "Request",
    "problem": "Problem",
    "change": "Change",
    "question": "Request",
    "inquiry": "Request",
    "bug": "Problem",
}
LANGUAGES = {
    "en": "en",
    "english": "en",
    "de": "de",
    "german": "de",
    "deutsch": "de",
    "es": "es",
    "spanish": "es",
    "español": "es",
    "fr": "fr",
    "french": "fr",
    "français": "fr",
    "pt": "pt",
    "portuguese": "pt",
    "português": "pt",
}


DEPARTMENTS = {
    name.lower(): name
    for name in (
        "Technical Support",
        "Customer Service",
        "Billing and Payments",
        "Product Support",
        "IT Support",
        "Returns and Exchanges",
        "Sales and Pre-Sales",
        "Human Resources",
        "Service Outages and Maintenance",
        "General Inquiry",
    )
}


class PreprocessingSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="PREPROCESS_", extra="ignore", env_ignore_empty=True
    )
    input: Path | None = None
    hf_dataset: str | None = None
    hf_revision: str | None = None
    source_dataset: str = "tobiasbueck/multilingual-customer-support-tickets"
    retrieval_rows: int = Field(default=16000, ge=1)
    dev_rows: int = Field(default=2000, ge=1)
    eval_rows: int = Field(default=2000, ge=1)
    random_seed: int = 42
    target_languages: list[str] = Field(default_factory=lambda: ["en"])
    min_query_chars: int = Field(default=20, ge=1)
    max_query_chars: int = Field(default=20000, ge=1)
    near_dup_threshold: float = Field(default=0.88, gt=0, le=1)
    hash_features: int = Field(default=65536, ge=1024)
    neighbor_batch_size: int = Field(default=256, ge=1, le=2048)
    output_root: Path = Path("data/preprocessing_runs")
    dense_model: str = "sentence-transformers/all-minilm-l6-v2"
    dense_max_tokens: int = Field(default=256, ge=16, le=256)
    sparse_max_tokens: int = Field(default=2048, ge=32, le=8192)
    sparse_issue_fraction: float = Field(default=0.5, gt=0, lt=1)
    column_aliases: dict[str, tuple[str, ...]] = Field(default_factory=lambda: dict(COLUMN_ALIASES))
    priority_map: dict[str, str] = Field(default_factory=lambda: dict(PRIORITIES))
    category_map: dict[str, str] = Field(default_factory=lambda: dict(CATEGORIES))
    department_map: dict[str, str] = Field(default_factory=lambda: dict(DEPARTMENTS))
    language_map: dict[str, str] = Field(default_factory=lambda: dict(LANGUAGES))

    @model_validator(mode="after")
    def valid_bounds(self) -> "PreprocessingSettings":
        if self.max_query_chars < self.min_query_chars:
            raise ValueError("Maximum query length must not be below minimum")
        if self.input is not None and self.hf_dataset:
            raise ValueError("Configure exactly one raw source, not both local and Hugging Face")
        if self.dense_model != "sentence-transformers/all-minilm-l6-v2":
            raise ValueError(
                "Token budget is pinned to the MiniLM tokenizer; other models require a new profile"
            )
        if not self.target_languages:
            raise ValueError("At least one explicit target language is required")
        issue_tokens = int(self.sparse_max_tokens * self.sparse_issue_fraction)
        if min(issue_tokens, self.sparse_max_tokens - issue_tokens) < 8:
            raise ValueError(
                "Sparse text must reserve at least eight reference tokens for each section"
            )
        return self
