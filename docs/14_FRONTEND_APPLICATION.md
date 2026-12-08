# 14 — Support Desk frontend

Run the FastAPI application from the repository root with `uv run python scripts/serve.py`. Enable orchestration and Phase 6 persistence with the existing backend settings. The conversation routes require Alembic revision `0002_conversation_stream`. For a fresh database run `uv run python scripts/manage_persistence.py migrate`.

Set `PERSISTENCE_ENABLED=true` and `ORCHESTRATION_ENABLED=true` in the project-root `.env`. Restart the backend after editing this file so the startup lifespan can initialize conversation storage. To check persistence, request `GET /api/v1/conversations?limit=1`. An HTTP 200 response with an empty list is valid for a new chat history.

In a second PowerShell terminal run:

```powershell
cd frontend
npm.cmd ci
npm.cmd run dev
```

Open the local URL printed by Vite. Vite proxies relative `/api` requests to port 8000. Keep Groq, Neon, Jina, Qdrant and Valkey configuration in the backend environment. The browser remembers the theme locally.

## Chat and evidence

Create a conversation, send a question, and select a citation to inspect the saved quote. Reopening history restores outcomes, feedback and run correlation. The history search covers redacted messages and titles. Deleting a conversation purges related records under the existing retention policy. The sidebar also provides independent ticket and document searches.

## Conversation API additions

| Endpoint under /api/v1/conversations/{id} | Behavior |
| --- | --- |
| POST /messages/stream | Reserve one run for an idempotency key and return SSE |
| GET /runs/{run_id}/events | Reconnect using the last processed SSE ID |
| POST /runs/{run_id}/cancel | Request cancellation at a workflow boundary |
| GET /history | Page messages with saved assistant results, feedback, run IDs and status |
| PATCH / | Rename the conversation; use the conversation URL without a trailing slash |

The stream envelope carries version, type, conversation/run/trace IDs, sequence, timestamp and public event data. Version 1 IDs have the form `run_uuid:sequence`. A keepalive comment carries no sequence. Public node events are recorded in a bounded workflow log under the run row. The committed snapshot determines final evidence, answer chunks and the terminal event in stable order. This gives a reconnecting reader the same logical event sequence without storing a second copy of the answer. Treat the ordering and chunk boundaries as part of the v1 replay format.

A disconnected client can reconnect from history or retry delivery with the same key. An explicit regeneration creates a new run. Cancellation cooperates with node boundaries. A synchronous provider call already in flight can finish remotely. Completion and cancellation serialize on the run. A worker lost at process shutdown is handled by Phase 6 lease reconciliation.

Conversation context uses the preceding eligible redacted user question for short referential follow-ups and adds it only to the retrieval query. Ambiguous references can request clarification. The trace drawer reports server workflow timing. The client measures elapsed time to first event, first delivered answer text and terminal delivery; reconnect measurements are relative to the new connection. Browser performance marks capture delivery interruptions, reconnections and observed cancellations locally.

## Tests

Use `npm.cmd run build`, `npm.cmd test`, and `npm.cmd run e2e` in frontend. Install Chromium once with `npx.cmd playwright install chromium`. Default browser tests use synthetic response fixtures. Backend tests cover event projection, interrupted delivery, commit failure and withheld content. Live PostgreSQL tests require the existing explicit integration flag and use isolated schemas.

Q038, Q045, Q048 and Q052 remain the documented semantic limitations. Showing an answer or a citation in the frontend does not change its quality verdict.
