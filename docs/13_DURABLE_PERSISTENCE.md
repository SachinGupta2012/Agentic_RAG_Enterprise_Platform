# 13 — Durable Application Persistence

## Status and boundary

Implemented and live-validated on the user-selected Neon application branch. Both configured
hostnames now resolve consistently through local and public DNS; both pooled and direct database
connections succeeded. No system DNS settings or hosts-file entries were changed. The earlier
resolution failures are historical; their precise cause was not established.

The additive application migration succeeded and `PERSISTENCE_ENABLED=true` is set in local
`.env`. Four live integration tests passed in disposable UUID schemas, including fresh-application
replay with citations and feedback. A separate two-process verification saved/read the same result
and purged its synthetic records. Real credentials remain in `.env` and were never printed.

New conversation endpoints alone persist history. Legacy APIs and response contracts remain
unchanged. Qdrant remains retrieval storage and Valkey remains rerank caching. Conversation history
is never injected into prompts. Conversation generation requires Groq; no new provider fallback,
tenant model, frontend, deployment or external telemetry integration is added.

## Implemented tables

All five tables live in the configurable `rag_application` PostgreSQL schema. SQLAlchemy models
are in `backend/app/models/persistence.py`; the frozen initial Alembic revision is in
`backend/alembic/versions/0001_application_history.py`.

- `conversations`: UUID, creation/expiry timestamps and next message sequence.
- `messages`: conversation, sequence, role, redacted text and creation timestamp.
- `workflow_runs`: shared graph run UUID, conversation/input/output message references, idempotency
  key and request hash, lifecycle state, lease/finish timestamps, HTTP status and bounded result JSON.
- `citations`: assistant message, ordinal, source identifier and minimal validated snapshot.
- `feedback`: one editable positive/negative vote per assistant message, comment and update time.

Result JSON preserves graph outcome, versions, counters, context hash and bounded events; full
retrieved source text is replaced by cited excerpts and source/title/collection locators. The existing
email/phone/URL redactor is applied to stored text. It is pattern-based, not a guarantee that every
possible secret or personal identifier can be detected. No raw prompts or provider errors are stored.

## New endpoints

| Method/path under `/api/v1` | Contract |
| --- | --- |
| POST `/conversations` | Create conversation; return ID and creation/expiry timestamps |
| GET `/conversations` | List unexpired conversations; offset/limit pagination (maximum 100) |
| DELETE `/conversations/{id}` | Immediate hard purge of conversation and all related rows; idempotent 204 |
| POST `/conversations/{id}/messages` | Submit `{idempotency_key, request}`; request uses existing orchestration schema |
| GET `/conversations/{id}/messages` | Paginated redacted message history |
| GET `/conversations/{id}/runs/{run_id}` | Read persisted run state/status/result |
| PUT `/conversations/{id}/messages/{message_id}/feedback` | Upsert `{positive: true/false, comment: "..."}`; at most 1,000 characters |

Submission returns `{message_id, result}` after durable commit. `result` is a history representation
of the orchestration result with minimal sources, not a change to the legacy orchestration response.
The original graph HTTP status and Retry-After are preserved for completed/replayed submissions.
Reuse of a key for another request returns 409; running/failed/interrupted keys also return 409
without another LLM call. A new explicit attempt requires a new key. Database failures return a
sanitized 503; a response lost after commit is recovered by replaying the original key.

## Transactions and restart safety

Transaction A locks the conversation briefly, allocates sequence and commits user message plus
running record. The graph runs without an open database transaction. Transaction B checks run
state/lease, then commits assistant message, citations and terminal result atomically. The same
UUID appears in local trace events and the stored result. Database sessions never enter graph state.

Completion and purge serialize on the conversation. A purged or expired conversation cannot be
recreated by a late worker. Expired running records become interrupted; a stale worker cannot
finalize. There is no graph replay or automatic provider resend. A crash after Groq responds but
before result commit can lose that answer: this is not an exactly-once provider guarantee.

## Retention

Conversations expire 90 days after creation (configurable downward, never above 90). Messages,
runs, citations and feedback are deleted together through foreign-key cascades. They are hidden
from APIs at expiry. Physical row deletion runs at API startup and every 60 seconds while enabled;
when the application is stopped it resumes on next startup, not via an external scheduler.
`manage_persistence.py cleanup` provides an explicit maintenance command without starting the API.
No deployment scheduling was introduced. Cleanup failures emit a sanitized local error and retry
on the next interval. Immediate purge commits before returning 204 and also removes active runs.

This deletes live application rows, not provider-managed backups/PITR copies. Neon backup retention
is a separate operator policy; the application cannot promise immediate erasure from those copies.

## Configuration and explicit operations

`DATABASE_URL` is the pooled runtime connection; `DATABASE_DIRECT_URL` is the direct migration
connection to the same branch/database. Settings mask URLs and preserve TLS requirements. The
application does not create tables on startup. `PERSISTENCE_ENABLED` defaults to false.

For an explicit connection check or a fresh installation, run from the repository root:

```powershell
uv run python scripts/manage_persistence.py check
uv run python scripts/manage_persistence.py sql
$env:RUN_PERSISTENCE_INTEGRATION = '1'
uv run pytest backend/tests/test_persistence.py -m integration -q --tb=short
Remove-Item Env:RUN_PERSISTENCE_INTEGRATION
uv run python scripts/manage_persistence.py migrate
```

Migration refuses a nonempty unversioned target schema. Never downgrade the retained application
schema. Tests create/drop only fresh `rag_test_<uuid>` schemas on the approved application branch.
They test upgrade/downgrade/upgrade, replay, concurrent idempotency, feedback, retention and purge.

After successful migration, set `PERSISTENCE_ENABLED=true` in `.env`. On Windows use:

```powershell
uv run python scripts/serve.py
```

This local launcher selects the event loop required by async psycopg. Legacy endpoints can operate
with persistence disabled. Enabled persistence fails startup if storage is unavailable or unmigrated.
Its lease must exceed the existing workflow deadline by more than 30 seconds. Local persistence is
now enabled; `.env.example` stays disabled so new checkouts require an explicit migration first.

The following explicitly creates and purges a synthetic conversation in the configured application
schema to verify durability across two separate Python processes; it never calls Qdrant or Groq:

```powershell
uv run python scripts/validate_persistence_live.py --live
```

## Acceptance and remaining boundaries

Final local gates: 338 tests passed, 10 opt-in tests skipped (6 Qdrant, 4 persistence). The four
persistence tests were also run explicitly against Neon and all passed. Ruff lint/format, mypy,
notebook syntax and whitespace checks passed. Commands used include `manage_persistence.py check`,
`manage_persistence.py migrate`, the focused live persistence tests, `validate_persistence_live.py
--live`, and the ordinary full `uv run pytest -q --tb=short` regression suite.

Live acceptance passed: upgrade/downgrade/upgrade in disposable schemas; durable replay and
feedback upsert; concurrent idempotency; interrupted-run rejection; retention and purge during
work; citation/feedback survival across fresh application lifespans; and separate-process restart.
The application schema was migrated separately and is never downgraded by these tests.

Ordinary tests explicitly disable persistence even when local `.env` enables it. Integration tests
remain opt-in. The Windows pytest loop-policy fixture emits a non-failing deprecation warning.
No new semantic evaluation or provider call was needed. Q038, Q045, Q048 and Q052 remain the
Phase 5 semantic limitations. Retention while stopped, provider backup retention and uncertain
external-call recovery retain the boundaries described above.
