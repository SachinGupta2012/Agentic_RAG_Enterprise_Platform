# 04 — Tracing and Observability

## Status

Local structured observability is implemented. External Langfuse export and distributed tracing are
not implemented or enabled.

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
