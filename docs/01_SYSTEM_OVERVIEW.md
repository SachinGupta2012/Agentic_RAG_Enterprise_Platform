# 01 — System Overview

## Status

Implemented through Phase 4, now provisionally closed with known semantic limitations. The backend
is suitable for bounded development and evaluation in single-user scope. Phase 5 will record quality
acceptance; Phase 6 persistence is implemented, migrated and live-validated on Neon, with local
activation complete. See [Durable Persistence](13_DURABLE_PERSISTENCE.md) for operating details.
See [the phase plan](12_QUALITY_AND_PERSISTENCE_PLAN.md) for the latest recorded validation,
limitations, database design and acceptance criteria. [Frontend application](14_FRONTEND_APPLICATION.md)
describes the Phase 7 single-user workspace and replayable conversation streams.

## Purpose

The platform answers enterprise support questions from historical tickets or an isolated document
corpus while preserving evidence provenance and refusing to present unsupported statements as
facts.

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
    A --> DAPI[Document search and answers]
    O --> R[Qdrant retrieval]
    O --> G[LLM gateway]
    O --> Q[Structural QA]
    RAPI --> R
    GAPI --> R
    GAPI --> G
    DAPI --> DR[Document retrieval and reranking]
    DR --> DQ[(support_documents_v2)]
    DAPI --> G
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
| Documents | `backend/app/documents/` | Multi-format parsing, chunking, retrieval, reranking, and grounded answers |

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
| `GET /api/v1/documents/health` | Verifies the isolated document collection |
| `POST /api/v1/documents/search` | Runs hybrid document retrieval, diversity selection, and reranking |
| `POST /api/v1/documents/answer` | Returns a grounded answer with source-mapped inline citations |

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
request -> Triage + deterministic source routing
        -> ticket retrieval, document retrieval, or both
        -> Resolution -> QA -> answered
              |           |
              +-> Investigation (one alternate-source or repair attempt)
              +---------------------------------> terminal outcome
```

Investigation is conditional and limited to one recovery episode. Escalation is an outcome, not a
graph node. Knowledge proposals are generated only after the graph succeeds.

### Document response

```text
question -> hybrid Qdrant candidates -> lexical MMR -> hosted reranker
         -> bounded source context -> selected LLM -> verified quotations
         -> server-rendered answer and cited snippets
```

The standalone document endpoints remain available. Phase 4 orchestration can also select ticket,
document, or combined evidence without an additional LLM routing call. Explicit source signals are
routed directly; ambiguous support requests retain the ticket-first behavior and may try documents
once only when evidence is absent. Existing response shapes remain unchanged.

## Data boundaries

| Split or store | Intended use | Runtime-visible |
| --- | --- | --- |
| Retrieval split | Historical support corpus and Qdrant ingestion | Yes |
| Development split | Query selection and tuning | No |
| Evaluation split | Future independent evaluation only | Never |
| Qdrant collection | Runtime dense/sparse vectors and ticket payloads | Yes |
| `data/eval/` | Local offline evaluation artifacts | No |
| `data/noisy_data/`, `data/true_data/` | Operator-supplied document sources | Ingestion only |
| `support_documents_v2` | Current chunked document corpus | Document endpoints and routed orchestration |

The evaluation split must never be embedded, indexed, used for prompt construction, or opened by
routine validation.

## Deployment boundary

The runtime service needs `backend/app`, the selected runtime dependencies, and environment
configuration. It does not need local Parquet datasets, notebooks, evaluation artifacts, or
historical experiment outputs after Qdrant has been provisioned.

## Quality status

The live `support_documents_v2` collection contains 3,076 chunks from 63 readable files. Qdrant,
Jina, Groq, routed orchestration, and Aiven Valkey connectivity have been explicitly validated.
Routine automated tests still mock external services; live integrations remain opt-in.

## Current limitations

- The supported deployment scope is single-user. Authentication and tenant isolation would be
  required before exposing the service to multiple untrusted users.
- Live graph state remains request-local; new conversation APIs persist terminal results, history,
  citations and feedback. Partial graph execution is not resumed after restart.
- Structural QA proves schema, provenance, quotation, and request-part coverage—not general semantic
  correctness.
- Request classification is deterministic and bounded by its reviewed patterns.
- Ticket retrieval has no cross-encoder reranker; the separate document path uses configurable Jina reranking.
- Image-only PDFs are intentionally out of scope because OCR is not enabled.
- Knowledge proposals cannot be published automatically.

See [Known Gotchas](06_KNOWN_GOTCHAS.md) before changing runtime behavior.
