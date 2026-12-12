# 08 — Guardrails

## Status

Runtime and offline safety controls are implemented for the current development scope. They do not
replace authentication, tenant isolation, compliance review, or independent semantic evaluation.

## Threat model

The system treats these inputs as untrusted:

- API request text and filters;
- historical ticket content;
- provider output;
- provider error responses;
- evaluation candidate text;
- model-proposed request-part mappings;
- environment configuration supplied outside validated settings.

## Request guardrails

### Schema validation

FastAPI and Pydantic reject unknown or invalid request fields. Callers cannot submit graph routes,
budget limits, provider credentials, arbitrary state, or tool definitions.

### Request-part classification

Triage independently classifies explicit request parts. Private secrets and unsupported requests are
removed before retrieval and generation. Clarification parts receive deterministic safe guidance.

Recognized private-secret requests include passwords, passcodes, credentials, access tokens, API
keys, private keys, and reviewed indirect administrator/root credential wording.

### Trusted filters

Authorization scope enters through a server dependency and is intersected with request filters.
Conflicts fail before retrieval. Model output and ticket text cannot broaden this scope.

The current empty default scope supports single-corpus development; it is not authenticated
multi-tenant isolation.

### Deterministic source routing

Ticket/document routing uses reviewed lexical signals rather than an LLM. Unsupported and secret
parts are removed before routing. The graph records attempted targets and permits at most one
alternate-source recovery, preventing duplicate or open-ended retrieval.

## Data guardrails

### Split isolation

- Retrieval data may be ingested.
- Development data may be used for offline query selection and tuning.
- Evaluation data is quarantined.
- Routine validation uses manifests and hashed isolation metadata instead of opening held-out data.

### PII redaction

Pattern-based redaction covers email, URL, and phone-like values before ticket content enters runtime
state or provider context. It is a safety net, not a complete data-loss-prevention or compliance
system.

### Bounded context

Retrieval count, source fields, text length, dense tokens, sparse tokens, and generation context are
bounded by server configuration. Full datasets are never placed into prompts.

## Retrieval guardrails

- Collection names and vector names come from validated server settings.
- Dense dimension mismatch fails instead of silently querying an incompatible collection.
- Ingestion rejects evaluation paths and unexpected split metadata.
- Ingestion is separate from API startup and supports dry-run verification.
- Runtime tools are read-only; the orchestration graph has no ingestion tool.
- Document sources are restricted to configured roots, supported extensions, regular non-symlink
  files, and a bounded file size.
- The document collection must differ from the existing ticket collection.
- Document replacement upserts new deterministic chunks before deleting stale chunks for one source.

## LLM guardrails

### Explicit provider selection

Only allowlisted, configured providers may run. The gateway does not silently fall back to another
provider or model.

### Grounded output schema

Resolution output must map request-part IDs to claims and exact source quotations. Unknown,
duplicated, missing, or overlapping request-part coverage is rejected.

### Server-rendered answer

The final answer is assembled from validated claims and deterministic notices. The model cannot
remove a required secret refusal, live-data clarification, or evidence insufficiency notice.

### No claimed external actions

The model may explain a supported process. It must not claim that it changed an account, unlocked a
user, issued a refund, updated a ticket, or performed another external action.

## Budget and termination guardrails

Default orchestration limits:

| Budget | Limit |
| --- | ---: |
| Run deadline | 120 seconds |
| Retrieval passes | 2 |
| Draft attempts | 2 |
| Investigation episodes | 1 |
| Provider HTTP attempts | 4 |
| Estimated tokens | 12,000 |
| Graph steps | 16 |

Provider retries consume the same run-wide attempt and deadline budgets. The graph has no
indefinite-loop route.

## QA guardrails

QA rejects an answer unless it verifies:

- pinned provider/model/prompt/context identity;
- original source identity and ticket provenance;
- exact evidence quotations and valid citations;
- current context hash and version;
- deterministic rendered-answer equivalence;
- complete supported-part coverage;
- all required non-supported-part notices.

A rejected draft is never returned as an answer.

## Knowledge guardrails

Knowledge output is created only after QA succeeds. A proposal:

- contains stable source-ticket references;
- is marked `unreviewed`;
- has `publication_allowed=false`;
- performs no persistence, Qdrant write, or provider call;
- cannot invalidate or alter the response already produced.

## Error guardrails

- Quota errors return 429 with `Retry-After`.
- Unconfigured dependencies return a sanitized 503 or `unavailable` outcome.
- Scope conflicts return 403 before external I/O.
- Unexpected orchestration failures return a sanitized 500.
- Raw provider errors, prompts, keys, and ticket text are not returned to clients.
- Document answers accept only exact quotations from retrieved chunks; citations and displayed
  snippets are assembled by the server, and insufficient evidence returns a safe abstention.

## Local single-user operation

Run the API on loopback. The default Host allowlist covers localhost, IPv4 loopback and IPv6 loopback. Browser origins are limited to the local Vite, preview and API ports (5173, 4173 and 8000). For another local development port, configure `API_BROWSER_ORIGINS` as a JSON array of exact origins in the root `.env`. Keep `API_ALLOWED_HOSTS` restricted to the hosts you use. A local process under your account can access the API. Public or shared deployment requires a separate access-control review.

The browser stores one opaque turn ID per pending conversation in tab session storage. It sends that ID as `idempotency_key`. After refresh it can recover the saved run using `GET /api/v1/conversations/{cid}/requests/{key}/events`, even if the original response headers were lost. If the original request never reached the database, resend the question. Regenerate creates a fresh turn ID.

Neon owns run identity, ordered stream events and final answers. Final writes lock the conversation row and check its expiry and the run status. Purge removes dependent rows in the same transaction. Expiry cleanup runs at startup and periodically while the API is running. Valkey caches document reranking scores. A cache timeout falls back to ordinary reranking within the request budget.

Groq cooldowns are tracked per API process. Known cooldowns stop generation requests before evidence search. Standalone searches remain available. Collector exports run in the background. Hosted services may retain opaque IDs and timing data after local deletion under their own retention policies.

These checks cover local reliability and privacy. Independent semantic evaluation remains necessary for answer quality.
