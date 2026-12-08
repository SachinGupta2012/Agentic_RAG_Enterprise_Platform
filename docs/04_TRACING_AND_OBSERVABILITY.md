# 04 — Tracing and Observability

## Status

The API supports opt-in local OpenTelemetry traces alongside its structured workflow logs.
The terminal exporter requires no cloud credentials or collector.

## Trace a local chat on Windows

From the repository root, stop the current backend and run:

```powershell
$env:OBSERVABILITY_ENABLED = "true"
uv run --extra observability python scripts/serve.py
```

Alternatively, set `OBSERVABILITY_ENABLED=true` in the root `.env` and restart the
backend with the same launcher. Export is asynchronous, so allow a few seconds
after the request completes. Each exported span occupies one JSON line.

1. Submit a question in chat and copy **Trace** from the answer or saved history.
2. Search the terminal for that UUID under `stream_trace_id`. Its original
   `http.request` span has `replay=false`. Copy its OpenTelemetry `context.trace_id`
   to find the related workflow, retrieval, provider, QA and persistence spans.
3. Reconnect to a saved run. Delivery uses a separate HTTP trace with the same
   public UUID and `replay=true`. A fresh generation has its own run ID.

Stream timing events measure elapsed time from the start of each HTTP request to
the first SSE event sent, the first committed answer text sent, and completion.
Browser timings remain available in DevTools under `support.stream.*`. A client
disconnect, a cancellation request, and a worker-confirmed cancellation are
distinct events. Delivery without answer text has no first-answer measurement.

For a 503 on conversation creation, check `http.request` for
`reason=persistence_disabled` or `reason=storage_unavailable`. Startup failures
appear on `persistence.configure` or `persistence.startup`. Provider attempts
record the HTTP status and attempt number. Request attributes use route
templates. The exporter omits request bodies, headers, URL parameters, raw
exception details, prompts, answers, and citation text.

Set the flag to `false` and restart to disable local tracing. The terminal has
no trace retention guarantee. A bounded queue may drop spans under load.

## Objectives

Observability must answer these questions without exposing customer text or credentials:

- Which graph route ran?
- Why did a node continue, recover, or terminate?
- How many retrieval, provider, token, and read operations were consumed?
- Which provider, model, prompt version, graph version, and context hash produced the result?
- Which QA checks passed or failed?
- Was the run answered, escalated, unavailable, or awaiting clarification?

## Response-level telemetry

The orchestration response includes:

| Field | Meaning |
| --- | --- |
| `run_id` | Unique request-scoped identifier |
| `events` | Bounded node/route/reason timeline without business text |
| `counters` | Retrievals, drafts, investigations, provider attempts, tokens, and reads |
| `total_latency_ms` | End-to-end graph latency |
| `qa_checks` | Named structural QA results |
| `graph_version` | Orchestration contract version |
| `semantic_quality_verified` | Always false until independent semantic verification exists |
| `retry_after` | Backoff hint when applicable |

Events are deduplicated by event ID and capped so state cannot grow without limit.

## Application logging

`app.agents.graph` emits structured completion fields at `INFO` and sanitized unexpected failures at
`ERROR`. Configure Python logging in the hosting environment; the repository does not force a remote
sink.

Useful completion fields include:

- run ID and outcome;
- provider, model, prompt, and graph versions;
- retrieval, generation, investigation, read, token, and provider-attempt counts;
- context SHA-256;
- QA results and total latency.

Retrieval routes log unexpected service failures without returning raw upstream details to clients.

## Privacy rules

Never log:

- API keys, tokens, passwords, or authorization headers;
- raw provider error bodies;
- full customer questions, ticket content, prompts, or answers;
- model-controlled budget or authorization values;
- evaluation records or held-out data.

Use stable identifiers, counts, booleans, versions, hashes, and sanitized reason codes instead.

## Provider telemetry

Provider adapters retain the selected provider/model and reconcile reserved token budgets against
reported usage. Rate-limit responses propagate a bounded `Retry-After` value. Raw prompts and error
bodies are not placed in API responses or orchestration events.

Offline evaluation runners may write request-status and numeric quota telemetry to local
`data/eval/` artifacts. Those files are not runtime traces and must not contain ticket text or keys.

## External tracing

Implicit LangSmith export is disabled inside orchestration runs. `LANGFUSE_*` variables are reserved
but currently unused.

Before enabling any external trace platform:

1. define exactly which metadata fields may leave the environment;
2. disable prompt, response, and ticket-content capture by default;
3. establish tenant isolation and retention limits;
4. add failure isolation so telemetry cannot break responses;
5. add tests proving credentials and business content are absent.

## Operational checks

| Check | Expected signal |
| --- | --- |
| API process alive | `GET /health` returns `{"status":"ok"}` |
| Retrieval ready | `GET /api/v1/retrieval/health` reports collection state/count |
| Provider inventory | `GET /api/v1/responses/providers` reports enabled/configured flags |
| Orchestration healthy | Response has a bounded event list, counters, and terminal outcome |
| Quota exhausted | HTTP 429 and `Retry-After` |
| Dependency unavailable | Sanitized 503 or workflow `unavailable` outcome |

## Current limitations

- Counters are request-local and not persisted across restarts.
- Multiple API workers do not share process-local generation budgets.
- No metrics exporter, dashboard, alerting policy, or trace retention system exists.
- Context hashes support identity checks but do not make logged content recoverable.
