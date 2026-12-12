# 05 — Environment Variables

## Status

Configuration is loaded from `.env` through Pydantic settings. Copy `.env.example` to `.env` and
keep real credentials out of version control.

```powershell
Copy-Item .env.example .env
```

Unknown variables are ignored by settings models. Invalid bounded values fail validation instead of
silently expanding runtime limits.

## Application

Phase 6 implements secret-valued `DATABASE_URL` (pooled runtime) and `DATABASE_DIRECT_URL`
(direct migrations). Adding credentials does not activate persistence: explicitly migrate first,
then enable `PERSISTENCE_ENABLED`. Migration and live validation have passed on the application
branch, and persistence is now enabled in local `.env`; the example remains opt-in.
See [Durable Persistence](13_DURABLE_PERSISTENCE.md).

| Persistence variable | Default | Purpose |
| --- | --- | --- |
| `PERSISTENCE_ENABLED` | false | Enable new durable APIs and retention maintenance |
| `DATABASE_SCHEMA` | rag_application | Isolated application table schema |
| `DATABASE_POOL_SIZE` | 3 | Maximum runtime connections per process |
| `DATABASE_TIMEOUT_SECONDS` | 10 | Connection, pool, statement and lock bounds |
| `PERSISTENCE_RETENTION_DAYS` | 90 | Maximum conversation age, configurable downward |
| `PERSISTENCE_CLEANUP_SECONDS` | 60 | Retention and interrupted-run sweep interval |
| `PERSISTENCE_LEASE_SECONDS` | 300 | Run finalization deadline; must exceed graph timeout |

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_NAME` | Enterprise Support Intelligence Platform | FastAPI title |
| `APP_ENV` | `development` | Environment label |
| `API_V1_PREFIX` | `/api/v1` | Versioned API prefix |

## Qdrant and retrieval

| Variable | Default | Purpose |
| --- | --- | --- |
| `QDRANT_URL` | Empty | Qdrant Cloud URL; required for live retrieval |
| `QDRANT_API_KEY` | Empty | Qdrant credential |
| `QDRANT_COLLECTION` | `support_tickets_v1` | Collection name |
| `QDRANT_DENSE_MODEL` | `sentence-transformers/all-minilm-l6-v2` | Cloud dense inference model |
| `QDRANT_DENSE_VECTOR_SIZE` | `384` | Expected dense dimension |
| `QDRANT_SPARSE_MODEL` | `qdrant/bm25` | Sparse inference model |
| `QDRANT_DENSE_VECTOR` | `dense` | Dense vector name |
| `QDRANT_SPARSE_VECTOR` | `bm25` | Sparse vector name |
| `RETRIEVAL_DEFAULT_MODE` | `hybrid` | Default search mode |
| `RETRIEVAL_PREFETCH_LIMIT` | `50` | Per-branch hybrid candidate limit |
| `RETRIEVAL_RRF_K` | `60` | Reciprocal-rank-fusion constant |
| `RETRIEVAL_TIMEOUT_SECONDS` | `60` | Retrieval timeout |
| `RETRIEVAL_BATCH_SIZE` | `64` | Ingestion batch size |

The configured dense dimension and vector names must match the existing collection exactly.

## Document RAG

| Variable | Default | Purpose |
| --- | --- | --- |
| `DOCUMENT_NOISY_ROOT` | `data/noisy_data` | Noisy-source document root |
| `DOCUMENT_TRUE_ROOT` | `data/true_data` | Trusted-source document root |
| `DOCUMENT_COLLECTION` | `support_documents_v2` | Isolated document collection |
| `DOCUMENT_CHUNK_TOKENS` | `800` | Token-aware chunk size |
| `DOCUMENT_CHUNK_OVERLAP_TOKENS` | `100` | Adjacent chunk overlap |
| `DOCUMENT_DENSE_TEXT_TOKENS` | `256` | MiniLM dense-input cap |
| `DOCUMENT_CANDIDATE_K` | `20` | Hybrid candidates before diversity/reranking |
| `DOCUMENT_TOP_K` | `5` | Default final result count |
| `DOCUMENT_ANSWER_CHUNK_CHARS` | `2400` | Per-chunk generation excerpt cap; the total context still obeys `GENERATION_CONTEXT_CHARS` |
| `DOCUMENT_ANSWER_PASSAGE_CHARS` | `500` | Maximum literal passage size presented for evidence selection |
| `DOCUMENT_MMR_LAMBDA` | `0.7` | Relevance/diversity balance |
| `DOCUMENT_MAX_FILE_BYTES` | `26214400` | Per-file parser limit |
| `DOCUMENT_RERANKER_PROVIDER` | `jina` | Configured reranker implementation |
| `DOCUMENT_RERANKER_MODEL` | `jina-reranker-v2-base-multilingual` | Hosted reranker model |
| `DOCUMENT_RERANKER_URL` | Jina `/v1/rerank` | Reranker endpoint |
| `DOCUMENT_RERANKER_TIMEOUT_SECONDS` | `30` | Reranker request timeout |
| `DOCUMENT_RERANKER_MAX_ATTEMPTS` | `2` | Initial call plus one safe 502/503/504 retry |
| `DOCUMENT_RERANKER_CACHE_TTL_SECONDS` | `300` | Successful process-local rerank cache lifetime |
| `DOCUMENT_RERANKER_CACHE_MAX_ENTRIES` | `128` | Maximum process-local rerank cache entries |
| `VALKEY_URL` / `REDIS_URL` | Empty | Optional shared Valkey/Redis-compatible rerank cache URL |
| `DOCUMENT_VALKEY_KEY_PREFIX` | `support-rag` | Namespace for hashed rerank cache keys |
| `DOCUMENT_VALKEY_SOCKET_TIMEOUT_SECONDS` | `2` | Shared-cache connect/read timeout |
| `JINA_API_KEY` | Empty | Hosted reranker credential |

Chunk size is validated between 800 and 1,200 tokens, overlap between 80 and 180 tokens, and overlap
must remain smaller than chunk size. The document collection must differ from the ticket collection.
The shared cache is fail-open and stores only hashed request keys plus result indices/scores; it
never stores raw queries or chunks.

## Preprocessing

| Variable | Default | Purpose |
| --- | --- | --- |
| `PREPROCESS_INPUT` | Empty | Local CSV or single-CSV ZIP |
| `PREPROCESS_HF_DATASET` | Empty | Optional public Hugging Face dataset |
| `PREPROCESS_HF_REVISION` | Empty | Required exact 40-character commit when using Hugging Face |
| `PREPROCESS_SOURCE_DATASET` | Public Kaggle dataset ID | Provenance label |
| `PREPROCESS_RETRIEVAL_ROWS` | `16000` | Retrieval target |
| `PREPROCESS_DEV_ROWS` | `2000` | Development target |
| `PREPROCESS_EVAL_ROWS` | `2000` | Evaluation target |
| `PREPROCESS_RANDOM_SEED` | `42` | Deterministic split seed |
| `PREPROCESS_TARGET_LANGUAGES` | `["en"]` | Accepted normalized languages |
| `PREPROCESS_MIN_QUERY_CHARS` | `20` | Minimum issue length |
| `PREPROCESS_MAX_QUERY_CHARS` | `20000` | Maximum issue length |
| `PREPROCESS_NEAR_DUP_THRESHOLD` | `0.88` | Lexical grouping threshold |
| `PREPROCESS_HASH_FEATURES` | `65536` | Stateless hashing dimension |
| `PREPROCESS_NEIGHBOR_BATCH_SIZE` | `256` | Neighbor-query batch size |
| `PREPROCESS_OUTPUT_ROOT` | `data/preprocessing_runs` | Fresh-run parent directory |
| `PREPROCESS_DENSE_MODEL` | MiniLM model | Recorded dense model profile |
| `PREPROCESS_DENSE_MAX_TOKENS` | `256` | Dense WordPiece cap |
| `PREPROCESS_SPARSE_MAX_TOKENS` | `2048` | Sparse safety cap |
| `PREPROCESS_SPARSE_ISSUE_FRACTION` | `0.5` | Sparse issue/resolution allocation |

`PREPROCESS_INPUT` and `PREPROCESS_HF_DATASET` are mutually exclusive.

## Generation providers

| Variable | Default | Purpose |
| --- | --- | --- |
| `GROQ_API_KEY` | Empty | Groq runtime and optional judge credential |
| `GEMINI_API_KEY` | Empty | Gemini runtime and optional judge credential |
| `CLOUDFLARE_API_TOKEN` | Empty | Cloudflare Workers AI token |
| `CLOUDFLARE_ACCOUNT_ID` | Empty | Cloudflare account ID |
| `GENERATION_PROVIDER` | `groq` | Explicit default provider |
| `GENERATION_ENABLED_PROVIDERS` | `["groq"]` | Allowlisted runtime providers |
| `GENERATION_GROQ_MODEL` | `openai/gpt-oss-120b` | Groq model |
| `GENERATION_GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model |
| `GENERATION_CLOUDFLARE_MODEL` | `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | Cloudflare model |
| `GENERATION_TEMPERATURE` | `0` | Sampling temperature |
| `GENERATION_MAX_OUTPUT_TOKENS` | `1536` | Per-generation output cap |
| `GENERATION_REPAIR_MIN_OUTPUT_TOKENS` | `512` | Minimum output room for a structured repair when the remaining local quota is too small for the normal cap. A lower configured maximum still applies. |
| `GENERATION_TIMEOUT_SECONDS` | `30` | Provider timeout |
| `GENERATION_CONTEXT_CHARS` | `8000` | Bounded evidence context |
| `GENERATION_REQUESTS_PER_MINUTE` | `6` | Process-local request admission limit |
| `GENERATION_TOKENS_PER_MINUTE` | `6000` | Process-local token admission limit |

There is no automatic provider fallback. A requested provider must be enabled and configured.

## Orchestration

| Variable | Default | Allowed maximum |
| --- | ---: | ---: |
| `ORCHESTRATION_ENABLED` | `false` | Boolean |
| `ORCHESTRATION_INVESTIGATION_ENABLED` | `true` | Boolean |
| `ORCHESTRATION_KNOWLEDGE_ENABLED` | `true` | Boolean |
| `ORCHESTRATION_TIMEOUT_SECONDS` | `120` | `120` |
| `ORCHESTRATION_MAX_RETRIEVALS` | `2` | `2` |
| `ORCHESTRATION_MAX_DRAFTS` | `2` | `2` |
| `ORCHESTRATION_MAX_LLM_ATTEMPTS` | `4` | `4` |
| `ORCHESTRATION_MAX_TOKENS` | `12000` | `16000` |
| `ORCHESTRATION_MAX_STEPS` | `16` | `16` |

These values are server-owned. Request payloads cannot override them.

## Offline relevance judge

| Variable | Default | Purpose |
| --- | --- | --- |
| `JUDGE_PROVIDER` | `groq` | `groq` or `gemini` |
| `JUDGE_MODEL` | Provider default | Explicit judge model |
| `JUDGE_TEMPERATURE` | `0` | Judge sampling temperature |
| `JUDGE_MAX_OUTPUT_TOKENS` | `1024` | Judge output cap |
| `JUDGE_REASONING_EFFORT` | `low` | Recorded reasoning profile |
| `JUDGE_TIMEOUT_SECONDS` | `60` | Request timeout |
| `JUDGE_MAX_RETRIES` | `5` | Transient retry cap |
| `JUDGE_OUTPUT_RETRIES` | `2` | Invalid-output retry cap |
| `JUDGE_BACKOFF_BASE_SECONDS` | `2` | Backoff base |
| `JUDGE_BACKOFF_MAX_SECONDS` | `60` | Backoff ceiling |
| `JUDGE_REQUESTS_PER_MINUTE` | `0` | Optional spacing; zero means settings-level unlimited |
| `JUDGE_MAX_DOCUMENT_CHARS` | `4000` | Per-document prompt bound |

Judge settings are offline-only and do not affect runtime generation.

## Observability

| Setting | Purpose |
| --- | --- |
| `OBSERVABILITY_ENABLED` | Turns on traces and metrics. Defaults to false. |
| `OBSERVABILITY_EXPORT` | Defaults to `console`. Select `collector` for loopback OTLP/HTTP. |
| `OBSERVABILITY_COLLECTOR_PORT` | Loopback receiver port, default 4318. Used by both the backend and the Collector it starts. |
| `OBSERVABILITY_COLLECTOR_AUTOSTART` | Defaults to true in collector mode. Use false for a separately managed receiver. |
| `OBSERVABILITY_COLLECTOR_EXECUTABLE` | Optional executable path. By default the backend checks `monitoring/bin` and then PATH. |
| `LANGFUSE_HOST`, `LANGFUSE_PROJECT_ID`, `LANGFUSE_SECRET_KEY` | Collector destination, project identifier and project secret for Langfuse OTLP ingestion. |
| `GRAFANA_OTLP_ENDPOINT`, `GRAFANA_INSTANCE_ID`, `GRAFANA_API_TOKEN` | Collector destination, OTLP username and access policy token with metrics and traces write permissions. |

Use the optional Python observability extra. Store the six hosted monitoring settings in the existing root `.env`. The Collector launch command loads that file. See [Tracing and observability](04_TRACING_AND_OBSERVABILITY.md).

## Reserved variables

The following variables are present for future phases but are not active runtime features:

- `JWT_SECRET_KEY`, `JWT_ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES`,
  `REFRESH_TOKEN_EXPIRE_DAYS` — authentication is not implemented.
- `REDIS_URL` is an active compatibility alias for `VALKEY_URL`, not a reserved variable.

Do not interpret configuration placeholders as implemented security or infrastructure.
