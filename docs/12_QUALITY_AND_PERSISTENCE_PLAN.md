# 12 — Quality Acceptance and Durable Persistence

## Milestone decision

Phase 4 is provisionally closed as a bounded single-user backend milestone. Phase 5 retains
conditional quality acceptance and the four limitations below. Phase 6 application code is now
implemented and live-validated on the application Neon branch; migration and local activation passed.
The design below records the original proposal; the implemented contract and operating instructions
are authoritative in [Durable Persistence](13_DURABLE_PERSISTENCE.md).
No evaluation data was opened or rerun for persistence work.

Phase 4 closure checks: 327 tests passed, 6 expected live Qdrant integration skips; Ruff lint and
formatting, mypy, notebook checks and `git diff --check` passed. The `targeted_repairs_v4b` run
completed generation and advisory judging for 10/10 cases without execution failures. Execution
success is not semantic correctness, human approval or production readiness.

| Known limitation | Observed issue | Acceptance treatment |
| --- | --- | --- |
| Q038 | Dedicated scheduler evidence absent from cached context; unsupported role claim rejected | Retain evidence-gap limitation |
| Q045 | Abstention despite available leasing/completion evidence | Retain over-abstention defect |
| Q048 | Complete testing section absent; available partial guidance underused | Retain retrieval and completeness defects |
| Q052 | Execution recovered, but Job details coverage including `kubectl describe job` omitted | Retain answer-completeness defect |

## Phase 5: bounded quality acceptance

1. Reconcile milestone documentation with the recorded results above; keep prior reports intact.
2. Record owner acceptance as conditional on these four limitations, with links to existing run
   identifiers and personal human decisions. Do not relabel old answers or copy reference answers
   into generation inputs. No new global accuracy number is justified by the targeted sample.
3. Keep `semantic_quality_verified=false`. Record new judgments separately if later authorized.
4. Close acceptance administration when the owner agrees to the limitation register. No new large
   evaluation, retrieval change, prompt repair loop or baseline promotion is part of this phase.

Frozen datasets, manifests, baselines, original answers, judgments and review history remain
unchanged. Phase 6 does not import evaluation artifacts into the runtime database.

## Inspection findings and scope

`backend/app/db/` and `backend/app/models/` contain only package scaffolding. SQLAlchemy 2,
Alembic and psycopg are already dependencies. No Alembic setup exists. Settings currently expose
`database_url` as a plain string with a local default; `DATABASE_DIRECT_URL` is not modeled.
`.env.example` already declares both Neon URLs. Real `.env` credentials were not inspected and
Neon connectivity was not tested.

Persist application history only. Qdrant stays the vector/evidence retrieval store; Valkey stays
the rerank cache. Groq remains the sole configured generation provider. No tenant tables,
frontend, deployment changes, external telemetry or knowledge publication are included.

## Phase 6: proposed schema

Use SQLAlchemy 2 typed declarative models, PostgreSQL UUID primary keys, timezone-aware UTC
timestamps, explicit foreign keys and database constraints. Use JSONB only for bounded existing
response/telemetry snapshots, not as a substitute for relational ownership.

| Model/table | Principal fields and constraints |
| --- | --- |
| Conversation / conversations | id, optional title, created_at, updated_at, archived_at; no tenant/user identity model |
| Message / messages | id, conversation_id, sequence, role (user/assistant), redacted content, created_at; unique conversation/sequence; unique optional completed_run_id for one assistant result per run |
| WorkflowRun / workflow_runs | id matching graph run_id, conversation_id, input_message_id, idempotency_key, request_hash, status, outcome, sanitized reason, started_at, finished_at, lease_expires_at, owner_token, versions, provider/model, context hash, counters, QA checks, bounded events, exact response JSON and HTTP status/retry metadata; unique conversation/idempotency_key |
| Citation / citations | id, assistant_message_id, ordinal, source kind, collection, source/point ID, title/section/position where available, validated quote/snippet, content hash; unique message/ordinal; preserve claim-to-source mapping in response snapshot |
| Feedback / feedback | id, assistant_message_id, rating (positive/negative), optional bounded redacted comment, created_at, updated_at; unique assistant message for single-user upsert |

Constrain run status to running/completed/failed/interrupted and keep it separate from existing
graph outcomes (answered/needs_clarification/escalated/unavailable). Application persistence must
not reinterpret those outcomes. All normal terminal graph results can be completed executions.
Use composite ownership constraints where necessary to prevent linking messages from another
conversation. Feedback/citations must target assistant messages, enforced by the service and tests.
Index conversation/timestamp or sequence, run status/lease expiry, and all lookup foreign keys.
Use archive-only lifecycle initially; avoid automatic destructive cascade/retention jobs until agreed.

Citation snapshots preserve the evidence shown with an answer even if Qdrant changes later.
Do not store embeddings, complete source documents, credentials, raw prompts, raw provider errors
or the entire `WorkData` object. Apply existing redaction before persistence; define retention and
allowed snippet storage before implementation. Response snapshots must preserve citation ordering.

## API integration and transactions

Recommended additive API: create/list/archive conversations; list messages/runs; submit a message
to a conversation; read a run; upsert feedback. Put these under `/api/v1/conversations` and use new
schemas. Existing endpoints, JSON shapes, HTTP statuses and retrieval behavior stay unchanged.
Conversation history is stored for display only, not added to retrieval or generation prompts.

The new submit endpoint delegates to the existing orchestration service. Add only an internal,
optional server-supplied run ID to `GraphRunner.run`; existing callers retain UUID generation.
No database session enters LangGraph state. The same ID connects database rows, graph events,
responses and existing local logs; no external tracing integration is required.

Transaction A: lock the conversation briefly to allocate sequence, insert redacted user message
and running record with idempotency key/request hash, then commit before any external call.
Reject reused keys with a different request hash. Replays of completed keys return the stored
status/body; running keys return in-progress without calling Groq again.

Execute retrieval/graph/Groq outside a database transaction. Transaction B atomically saves the
assistant message, citations, exact response snapshot, counters/events and terminal run status.
Return a completed durable response only after commit. Concurrent finalizers use status/owner
compare-and-set and uniqueness constraints. Failure before Transaction A means no external call;
failure after external work must never trigger an automatic repeat of generation.

Use async SQLAlchemy with the existing psycopg driver, one session per operation/task, explicit
transaction context managers and rollback on failure. Initialize/dispose the engine in app
lifecycle; connect only when the persistence feature is enabled. Keep database timeouts and pool
bounds in `core/config.py`; database readiness is separate from existing process liveness.

## Restart safety

Persist the run before work and give it a bounded lease longer than the configured workflow
deadline plus finalization allowance. Reconcile expired running rows with a compare-and-set to
interrupted; do not mark a different live worker's run interrupted merely because a process starts.
A late worker must not commit after its lease/ownership is lost. Completed results survive restart.

Do not resume partial LangGraph execution or automatically resend uncertain provider requests.
A crash after Groq succeeds but before Transaction B commits may lose the answer; the run becomes
interrupted and requires an explicit new attempt with a new key. This provides durable history and
deduplicated committed results, not exactly-once external calls. A committed response lost in transit
is recovered through idempotent replay. Local generation budgets still reset on restart; distributed
quota enforcement is outside scope and Valkey is not repurposed.

## Configuration and migrations

Add secret-valued pooled/direct URLs, persistence enable flag, pool limits, connection/statement
timeouts and run-lease allowance to `core/config.py`. Accept standard Neon PostgreSQL URLs through
safe URL parsing and select the psycopg dialect without losing TLS query parameters. Never log URLs.
Use pooled `DATABASE_URL` for runtime and direct `DATABASE_DIRECT_URL` for Alembic. Keep URLs out
of `alembic.ini`, migration files and generated SQL. Require TLS for Neon connections.

Create an additive initial Alembic revision for the five tables, constraints and indexes. Explicitly
import model metadata in `env.py`; do not use `create_all` or auto-migrate at application startup.
Generate/review offline SQL first, then test upgrade on an isolated disposable PostgreSQL database
or approved Neon test branch. Verify an empty database and preservation of unrelated existing tables.
Run migrations once via the direct connection, before enabling runtime persistence. Do not stamp or
modify an unknown existing schema. No backfill from evaluation artifacts or Qdrant is required.

Rollback normally disables the new feature while retaining data. A downgrade drops only these
new tables and is destructive: test it only on disposable data, and never run it against retained
history without an explicit backup/deletion decision. Migration credentials may have DDL rights;
runtime access should only require the application DML permissions.

## Affected files during implementation

| Files | Work |
| --- | --- |
| `backend/app/core/config.py`, `.env.example`, `docs/05_ENVIRONMENT_VARIABLES.md` | Secret URL fields and bounded persistence settings |
| `backend/app/db/base.py`, `session.py` | Declarative base, engine/session lifecycle |
| `backend/app/models/persistence.py`, `models/__init__.py` | Five typed models and metadata imports |
| `backend/app/services/conversations.py` | Transaction orchestration, idempotency, finalization and interrupted-run reconciliation |
| `backend/app/schemas/conversations.py` | Additive API contracts and limits |
| `backend/app/api/v1/conversations.py`, `router.py`, `main.py` | New routes, dependency wiring and lifecycle |
| `backend/app/agents/graph.py` | Optional internal run-ID injection only |
| `alembic.ini`, `backend/alembic/env.py`, `script.py.mako`, `versions/0001_application_history.py` | Explicit migration setup and initial schema |
| `backend/tests/test_persistence.py`, `test_conversations.py`, `test_persistence_integration.py` | Unit, contract, real PostgreSQL and restart tests |

Existing generation/retrieval endpoints and state contracts should not need changes. No dependency
upgrade is planned; revise the lockfile only if implementation proves a missing dependency.

## Tests and acceptance criteria

Start with focused synthetic tests: redaction, source snapshots, graph/run-ID correlation,
idempotency/hash mismatch, unchanged legacy responses and Groq-only configuration. Test SQL
constraints, transactions, migrations and concurrency against real isolated PostgreSQL, not SQLite.
Use fake retrieval/provider services: no Qdrant, ingestion, Valkey changes or new paid evaluation.

Inject failures before initial commit, during external work, before/after final commit and during
client delivery. Verify rollback, no orphan citations, no duplicate assistant messages, durable
replay, expired-run interruption and refusal of stale finalizers. Verify no automatic Groq resend,
no secret-bearing diagnostics and that disabled persistence leaves legacy APIs operational.

Acceptance: all five entity types survive restart; replay returns identical committed result;
feedback/citations attach to the correct conversation; external calls never hold transactions;
existing API tests pass unchanged; migrations preserve unrelated tables; four semantic limitations
remain disclosed. Run narrow tests first, then full pytest once and Ruff/mypy/notebook/whitespace
gates. No new claim of general semantic accuracy follows from persistence tests.

## Approved implementation decisions

1. Only the new conversation APIs persist history; legacy APIs stay stateless.
2. Store redacted messages and minimal citation snapshots for at most 90 days, with automated
   hard deletion and immediate user-requested purge. Retention is measured from conversation
   creation so subsequent activity cannot extend the lifetime of older messages.
3. Durable-write failures return errors; no automatic regeneration of uncertain/interrupted runs.
4. Feedback is positive/negative with an optional comment of at most 1,000 characters.
5. The user explicitly selected the application Neon branch, not a separate branch. Integration
   tests use newly generated disposable `rag_test_<uuid>` schemas only. Application tables live
   in `rag_application`; no test downgrades or drops that schema.

Earlier DNS failures have cleared without system resolver changes. Both database connections now
work. Four isolated-schema integration tests, the application migration and a separate-process
restart check passed; local persistence is enabled. The synthetic verification records were purged.

## Implementation references

The pooled/runtime and direct/migration split follows [Neon's connection guidance](https://neon.com/docs/connect/connection-pooling).
Short explicit transaction scopes and isolated sessions follow [SQLAlchemy session guidance](https://docs.sqlalchemy.org/en/20/orm/session_basics.html).
