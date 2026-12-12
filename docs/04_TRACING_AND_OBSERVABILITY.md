# 04 — Tracing and Observability

## Status

The API supports opt-in OpenTelemetry traces and metrics. Local console and local Collector export share the same instrumentation.
The terminal exporter requires no cloud credentials or collector.

## Trace a local chat on Windows

From the repository root, stop the current backend and run:

```powershell
$env:OBSERVABILITY_ENABLED = "true"
uv sync --locked --inexact --extra observability
uv run --no-sync python scripts/serve.py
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

## Phase 8 monitoring

### Follow a failed or slow chat

1. Copy **Trace** from the chat footer. Search Langfuse observations by the top-level metadata key `stream_trace_id`. In Grafana Explore, search the corresponding span attribute or paste the 32-character OpenTelemetry trace ID. A reconnect can have another HTTP trace for the same public UUID.
2. In `workflow.retrieval`, inspect `retrieval.branch`. Its owners are request-part IDs such as P1. The corpus and branch number distinguish each search. For ticket comparisons, `ticket_candidates` records the two initial pools separately. Follow the ordered source keys through ranking, excerpt selection, packing and `prompt_delivered`. Document stages expose the fused candidates and the input and output of reranking. A bounded list contains up to 64 keys, with the full unique count in `source_count`. Excerpt and prompt sizes show how much source material reached each stage.
3. In `generation.draft`, compare model abstention with claim or schema rejection. Rejection spans contain the claim index and server reason code. Accepted claims link their request part to the cited source keys. For partial answers, coverage spans count missing facets. Rejected drafts, reasons written by the model and evidence text stay out of the export. To match a known record locally, take the first 24 hex characters of SHA-256 over its UTF-8 ticket ID or its application citation ID including the `DOC:` prefix. Source survival measures availability. A reviewer determines whether an excerpt supports the claim.
4. Compare the workflow duration with `persistence.begin` (run reservation), `persistence.progress`, `persistence.finish` (final commit) and `stream.first_answer_sent`. The `progress_wait` histogram records the time the graph awaited its progress callbacks, including scheduling overhead. That interval is already inside workflow duration. The browser's first paint and network delivery stay in local DevTools.
5. The workflow counters separate reserved and provider-reported tokens. A missing usage report produces no reported-token sample. The provider-attempt count measures actual HTTP attempts. Quota outcomes carry their retry hint. Workflow outcome counts come from graph execution. SSE delivery timings and cancellations are separate, including successful replay without generation.

### Connect hosted monitoring from a local machine

Keep the application running on Windows. Install OpenTelemetry Collector **Contrib** 0.167.0 for your OS and verify its release checksum. The checked-in configuration uses its loopback OTLP/HTTP receiver, bounded export queues, a memory limit and bounded retries. [Collector releases](https://github.com/open-telemetry/opentelemetry-collector-releases/releases/tag/v0.167.0)

1. Copy the regional Langfuse host, project ID and project secret key into the existing `.env` in the repository root. Copy the Grafana Cloud OTLP endpoint (including its supplied base path), instance ID and write token from your stack's OpenTelemetry connection settings. Use HTTPS for both hosted destinations. The collector appends signal paths. Keep all six values in the server environment. [Langfuse OTLP setup](https://langfuse.com/integrations/native/opentelemetry) ? [Grafana Cloud OTLP setup](https://grafana.com/docs/grafana-cloud/send-data/otlp/send-data-otlp/)
2. Place the verified executable in `monitoring/bin/otelcol-contrib.exe` on Windows, install it on PATH, or set `OBSERVABILITY_COLLECTOR_EXECUTABLE` to its absolute path. Set `OBSERVABILITY_ENABLED=true` and `OBSERVABILITY_EXPORT=collector` in the root `.env`.

```powershell
uv run python scripts/serve.py
```

3. The API starts the Collector during application startup and reuses a working local OTLP receiver if one is already listening. On normal shutdown it flushes telemetry and stops its own child process. If startup fails, check the backend terminal for a Collector warning. Chat remains available. For an independently managed Collector, use `OBSERVABILITY_COLLECTOR_AUTOSTART=false`. For SDK queue diagnostics, set `$env:OTEL_PYTHON_SDK_INTERNAL_METRICS_ENABLED="true"` in the launching shell before starting the API.
4. Import [RAG behavior](../monitoring/rag-behavior.json) and [Operations](../monitoring/operations.json) in Grafana using **Dashboards ? Import**. Select the stack's Prometheus metrics data source. The collector sends all application metrics, AI-related spans to Langfuse and a 10% trace sample to Grafana. A single run can be absent from the Grafana trace sample. For a controlled correlation check, temporarily set the sampler to 100% in a local copy of the collector configuration.
5. Import the three [Prometheus-compatible rules](../monitoring/alerts.yaml) into the Grafana Cloud Metrics rule namespace when ready. They cover repeated provider failures, durable-write failures and P95 workflow latency above 25 seconds with at least ten runs in the 15-minute window. Notifications require your chosen contact point. For a quiet development instance, widen the dashboard time range when a rate panel has too few samples. A successful workflow outcome or a passing QA check carries no independent semantic grade.
6. Verify one synthetic chat appears in Langfuse, check Grafana metrics after two export intervals, then reconnect to the saved run and check the provider-attempt count. Review the two services' retention and ingestion limits before sending regular traffic. Cloud telemetry has its own retention lifecycle. The application's 90-day deletion policy governs its local conversation records.

### Verification

The integration test runs the actual Collector with two temporary localhost OTLP receivers. It checks authentication headers, Grafana metrics, trace routing, shared trace IDs, source-key privacy and single generation. It uses synthetic support data. Configure its executable path and run the following from the repository root.

```powershell
$env:SUPPORT_TEST_COLLECTOR = (Get-Command otelcol-contrib).Source
uv run --no-sync pytest -q backend/tests/test_local_tracing.py backend/tests/test_monitoring.py
promtool test rules monitoring/alerts.test.yaml
```

A local Windows overhead check paired 60 synthetic workflows with tracing off and 60 with loopback OTLP collection, alternating order after four warm-up pairs. Each run produced one answer and one mock provider call. Mean wall time was 28.57 ms off and 30.55 ms on. P95 was 35.75 ms off and 38.73 ms on. The receiver got 960 distinct spans from 960 finished spans, including warm-up. This measures local instrumentation overhead on mocked dependencies. Hosted ingestion, real provider latency and browser delivery require a separate cloud smoke check.
