# 01 — System Overview

## Status

Implemented through Phase 4. The backend is suitable for bounded development and evaluation. It is
not yet production-ready because authenticated tenant isolation, durable workflow persistence, a
frontend, and independent semantic-quality validation are not implemented.

## Purpose

The platform answers enterprise support questions from a historical ticket corpus while preserving
evidence provenance and refusing to present unsupported statements as facts.

The design separates four concerns:

1. offline preprocessing and dataset isolation;
2. Qdrant-backed retrieval;
3. grounded LLM response generation;
4. bounded LangGraph orchestration and structural QA.

## Architecture

```mermaid
flowchart LR
    C[Client] --> A[FastAPI]
    A --> O[Orchestration]
    A --> RAPI[Standalone retrieval]
    A --> GAPI[Standalone generation]
    O --> R[Qdrant retrieval]
    O --> G[LLM gateway]
    O --> Q[Structural QA]
    RAPI --> R
    GAPI --> R
    GAPI --> G
    Q --> OUT[Answer or terminal outcome]
    O -. after graph .-> K[Unreviewed knowledge proposal]
```

The orchestration endpoint reuses the existing retrieval and generation services. It does not
rebuild them and does not retrieve twice for one normal request.

## Runtime components

| Component | Location | Responsibility |
| --- | --- | --- |
| FastAPI application | `backend/app/main.py` | Application creation and API mounting |
| API routes | `backend/app/api/v1/` | Health, retrieval, generation, and orchestration contracts |
| Orchestration | `backend/app/agents/` | Request partitioning, graph routing, budgets, QA, outcomes |
| Retrieval | `backend/app/retrieval/` | Qdrant search, source fetching, ingestion support, PII redaction |
| Generation | `backend/app/generation/` | Evidence-bound requests and response validation |
| Providers | `backend/app/providers/` | Groq, Gemini, and Cloudflare HTTP adapters |
| Preprocessing | `backend/app/preprocessing/` | Importable cleaning, splitting, isolation, and export logic |
| Evaluation | `backend/app/evaluation/` | Offline query, qrels, metrics, recovery, and human-review logic |

## API surface

| Method and path | Behavior |
| --- | --- |
| `GET /health` | Process liveness only |
| `GET /api/v1/health` | Versioned API liveness only |
| `GET /api/v1/retrieval/health` | Verifies configured Qdrant collection readiness |
| `POST /api/v1/retrieval/search` | Searches with dense, sparse, or hybrid mode |
| `GET /api/v1/responses/providers` | Reports provider enablement and configuration state |
| `POST /api/v1/responses/generate` | Performs standalone retrieval-backed grounded generation |
| `POST /api/v1/orchestration/respond` | Runs the bounded Phase 4 workflow |

OpenAPI documentation is served by FastAPI at `/docs`.

## Request paths

### Standalone retrieval

```text
request -> validated retrieval filters -> Qdrant search -> bounded metadata response
```

### Standalone generation

```text
request -> retrieval -> payload fetch -> bounded evidence -> selected provider -> validated answer
```

### Orchestrated response

```text
request -> Triage -> Retrieval -> Resolution -> QA -> answered
                    |              |           |
                    +-> Investigation <-------+
                    +---------------------------> terminal outcome
```

Investigation is conditional and limited to one recovery episode. Escalation is an outcome, not a
graph node. Knowledge proposals are generated only after the graph succeeds.

## Data boundaries

| Split or store | Intended use | Runtime-visible |
| --- | --- | --- |
| Retrieval split | Historical support corpus and Qdrant ingestion | Yes |
| Development split | Query selection and tuning | No |
| Evaluation split | Future independent evaluation only | Never |
| Qdrant collection | Runtime dense/sparse vectors and ticket payloads | Yes |
| `data/eval/` | Local offline evaluation artifacts | No |

The evaluation split must never be embedded, indexed, used for prompt construction, or opened by
routine validation.

## Deployment boundary

The runtime service needs `backend/app`, the selected runtime dependencies, and environment
configuration. It does not need local Parquet datasets, notebooks, evaluation artifacts, or
historical experiment outputs after Qdrant has been provisioned.

## Quality status

The latest local gate completed with 263 passing tests and 6 intentionally skipped live Qdrant
contracts. Ruff, formatting, mypy, and whitespace checks passed. Live integrations remain opt-in.

## Current limitations

- No authenticated tenant boundary is wired into the public deployment yet.
- Workflow and knowledge-proposal state are request-local and not durably persisted.
- Structural QA proves schema, provenance, quotation, and request-part coverage—not general semantic
  correctness.
- Request classification is deterministic and bounded by its reviewed patterns.
- FlashRank or another cross-encoder reranker is not implemented.
- Knowledge proposals cannot be published automatically.

See [Known Gotchas](06_KNOWN_GOTCHAS.md) before changing runtime behavior.
