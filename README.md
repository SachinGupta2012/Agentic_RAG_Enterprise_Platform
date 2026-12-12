# Enterprise Support Intelligence Platform

An enterprise support RAG backend built with FastAPI, Qdrant, grounded LLM generation, and a
bounded LangGraph orchestration layer.

## Current status

Phases 0–4 are implemented. The current backend provides:

- deterministic preprocessing and isolated retrieval/dev/evaluation splits;
- dense, sparse, and hybrid retrieval through Qdrant;
- evidence-grounded response generation with explicit citations;
- bounded orchestration with Triage, Retrieval, Resolution, QA, and conditional Investigation;
- mixed-request handling that answers supported parts and explicitly handles unsupported parts;
- isolated multi-format document RAG for PDF, HTML, TXT, DOCX, and PPTX sources, with optional
  shared Valkey rerank caching;
- offline retrieval, grounding, and authoritative policy evaluation tools.

Phase 4 is provisionally closed. This is a development milestone, not a production-readiness claim.
Hosted visitors can search tickets and documents in a private browser workspace. Phase 5 quality acceptance and Phase 6 durable
PostgreSQL persistence are tracked in [the phase plan](docs/12_QUALITY_AND_PERSISTENCE_PLAN.md).
Persistence is implemented, migrated and locally enabled on Neon, with four live persistence tests
and a separate-process restart check passed. The Phase 4 closure checks passed 327 tests (6 skips);
all 10 targeted generation/judging
cases executed successfully. Q038, Q045, Q048 and Q052 remain known semantic limitations.
The Phase 7 React workspace supports streaming conversations, evidence inspection and search.
See [Frontend application](docs/14_FRONTEND_APPLICATION.md) for local startup and verification.
For hosted staging, follow [Deploy to AWS Lambda and Vercel](docs/15_DEPLOYMENT_AND_CICD.md).

## Runtime flow

```text
Client
  -> FastAPI
  -> Triage
  -> deterministic ticket/document source routing
  -> Retrieval (one or both Qdrant collections)
  -> Resolution (configured LLM provider)
  -> QA
  -> Answer or terminal outcome
```

Investigation permits one bounded alternate-source or repair attempt when evidence is missing or
conflicting.
Knowledge proposals are created after the live graph and are never published automatically.

## Quick start

Requirements: Python 3.11 or 3.12, `uv`, and Qdrant credentials for retrieval-backed requests.

```powershell
Copy-Item .env.example .env
uv sync --extra retrieval --extra orchestration --extra dev --locked
uv run uvicorn app.main:app --reload --app-dir backend
```

The API documentation is available at `http://127.0.0.1:8000/docs`.

## API endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Process liveness |
| `GET /api/v1/health` | Versioned API liveness |
| `GET /api/v1/retrieval/health` | Qdrant collection readiness |
| `POST /api/v1/retrieval/search` | Dense, sparse, or hybrid ticket retrieval |
| `GET /api/v1/responses/providers` | Enabled and configured generation providers |
| `POST /api/v1/responses/generate` | Standalone grounded response generation |
| `POST /api/v1/orchestration/respond` | Bounded Phase 4 response orchestration |
| `GET /api/v1/documents/health` | Separate document collection readiness |
| `POST /api/v1/documents/search` | Hybrid, diversified, reranked document search |
| `POST /api/v1/documents/answer` | Grounded document answer with inline citations |

## Documentation

1. [System overview](docs/01_SYSTEM_OVERVIEW.md)
2. [Ingestion engine](docs/02_INGESTION_ENGINE.md)
3. [Node intelligence](docs/03_NODE_INTELLIGENCE.md)
4. [Tracing and observability](docs/04_TRACING_AND_OBSERVABILITY.md)
5. [Environment variables](docs/05_ENVIRONMENT_VARIABLES.md)
6. [Known gotchas](docs/06_KNOWN_GOTCHAS.md)
7. [FlashRank reranking](docs/07_FLASHRANK_RERANKING.md)
8. [Guardrails](docs/08_GUARDRAILS.md)
9. [LLM gateway](docs/09_LLM_GATEWAY.md)
10. [Evaluations](docs/10_EVALS.md)
11. [Evaluation pipeline](docs/11_EVALS_PIPELINE.md)
12. [Quality acceptance and persistence plan](docs/12_QUALITY_AND_PERSISTENCE_PLAN.md)
13. [Durable persistence](docs/13_DURABLE_PERSISTENCE.md)

## Common commands

```powershell
# Quality gates
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q

# Preprocessing: always dry-run first
uv run --extra data --extra retrieval python processor.py `
  --input data/raw/tickets.csv `
  --dry-run

# Validate an existing split without ingestion
uv run --extra data --extra retrieval python scripts/validate_splits.py `
  --processed-dir data/preprocessing_runs/<run-name>

# Parse and chunk local documents without contacting Qdrant
uv run --extra documents --extra retrieval python scripts/ingest_documents.py --dry-run

# Prepare the offline 75-query document semantic-evaluation draft
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py prepare
```

Ingestion and live Qdrant access are never implied by setup or tests. Run them only through the
explicit scripts and flags documented in the ingestion and evaluation guides.

## Repository map

```text
backend/app/agents/          LangGraph orchestration
backend/app/api/v1/          FastAPI routes
backend/app/evaluation/      Offline evaluation library
backend/app/documents/       Multi-format parsing, chunking, retrieval, reranking, answering
backend/app/generation/      Grounded response generation
backend/app/preprocessing/   Importable preprocessing implementation
backend/app/providers/       LLM HTTP adapters
backend/app/retrieval/       Qdrant retrieval and ingestion support
backend/tests/               Unit and opt-in integration tests
data/                        Git-ignored local datasets and evaluation artifacts
docs/                        Ordered developer documentation
notebooks/                   Thin notebook interface to preprocessing
scripts/                     Explicit operational and evaluation commands
```

## Safety boundary

Never ingest or use the held-out evaluation split for retrieval, tuning, or prompt construction.
Keep credentials in `.env`, never commit it, and do not enable external tracing without an explicit
privacy review. The application does not perform autonomous account changes or automatic knowledge
publication.
