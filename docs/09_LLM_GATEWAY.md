# 09 — LLM Gateway

## Status

Grounded response generation is implemented for Groq, Gemini, and Cloudflare Workers AI. Groq is the
only provider enabled by default. Provider fallback is intentionally disabled.

## Components

| Component | Location | Responsibility |
| --- | --- | --- |
| Generation settings | `backend/app/generation/config.py` | Provider allowlist, models, limits, credentials |
| Generation schemas | `backend/app/generation/schemas.py` | Public and internal validated contracts |
| Response service | `backend/app/generation/service.py` | Evidence bounding, prompting, validation, rendering |
| HTTP adapters | `backend/app/providers/chat.py` | Provider-specific requests, retries, quota handling |
| API dependency | `backend/app/generation/dependencies.py` | Process-scoped service construction |
| Document answer service | `backend/app/documents/answering.py` | Bounded document context, quotation verification, citations, abstention |

## Providers

| Provider | Default model | Credential requirements |
| --- | --- | --- |
| Groq | `openai/gpt-oss-120b` | `GROQ_API_KEY` |
| Gemini | `gemini-3.5-flash-lite` | `GEMINI_API_KEY` |
| Cloudflare | `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | Account ID and API token |

Changing `GENERATION_PROVIDER` does not enable that provider. It must also appear in
`GENERATION_ENABLED_PROVIDERS` and have valid credentials.

## Standalone generation flow

```text
ResponseRequest
  -> retrieve bounded hits
  -> fetch source payloads
  -> redact and bound evidence
  -> reserve provider and token budget
  -> provider request
  -> validate structured claims
  -> verify quotations and citations
  -> server-render ResponseResult
```

The orchestration Resolution node calls the generation service with normalized ticket and/or
document evidence already retrieved. It does not use either standalone response path because that
would retrieve twice. Groq remains the only provider enabled by default.

## Grounding contract

The provider receives:

- the supported-only question;
- stable request-part IDs;
- bounded source IDs and redacted source text;
- instructions to return strict structured output;
- no credentials, authorization objects, or graph budgets.

An answered result must contain claims linked to a known request-part ID and an exact quotation from
a known ticket or document source. The service rejects:

- unknown or duplicate source IDs;
- quotations absent from the source;
- claims without evidence;
- unknown, missing, duplicated, or overlapping request-part coverage;
- malformed or truncated structured output;
- unsupported provider-reported content.

In document-backed orchestrated chat, compatible structured generation adapters return
server-assigned passage IDs for each claim. The server resolves each ID to the exact
excerpt it supplied. It checks technical literals against the excerpts attached to that claim,
formats citations, and appends policy or missing-evidence notices. Ticket-only chat retains
the quotation contract. Neither contract proves general semantic entailment.

The document answer endpoint applies the same principle to chunk evidence. The provider returns
claims and exact quotes; the server verifies those quotes against retrieved text, assigns `[1]`,
`[2]` citation numbers, and returns only the corresponding source snippets. No retrieved evidence,
model abstention, malformed output, or an unverifiable quote produces a safe insufficient-evidence
response rather than an unsupported answer.

## Provider behavior

### Retries

- Orchestrated supported requests check known cooldown and minimum available capacity before
  retrieval. The exact prompt reservation occurs after evidence selection, before generation
  HTTP I/O. Durable chat reservation precedes both checks.
- Upstream 429 responses establish a cooldown.
- A single bounded retry may occur for safe HTTP 5xx failures.
- Timeouts are not automatically resent because remote completion may have occurred.
- Orchestration does not add a second layer of whole-node transport retries.

### Budgets

Default process-local provider budgets are six requests and 6,000 estimated tokens per minute per
provider. Reservations are reconciled against reported usage when available.

Orchestration additionally enforces its request-scoped provider-attempt, token, read, and deadline
budgets.

### Errors

| Condition | Public behavior |
| --- | --- |
| Provider quota | HTTP 429 and `Retry-After` |
| Provider disabled or missing credentials | HTTP 503 |
| Provider protocol/error response | Sanitized 502 |
| Retrieval unavailable | HTTP 503 |
| Model abstention | Valid insufficient-evidence result, not a fabricated answer |

## Prompt and provenance identity

Every accepted draft preserves provider, model, prompt version, source identity, context SHA-256,
and usage fields. QA rejects a draft generated against an older context version.

Prompt text is implementation-owned and should change only with corresponding version and regression
updates.

## Security and privacy

- Provider keys are `SecretStr` settings and never enter graph state.
- Raw prompts, API keys, and upstream error bodies are not logged.
- Ticket text is redacted and bounded before provider use.
- Ticket content is treated as untrusted evidence, not instructions.
- There are no tools for account mutation, ticket mutation, payments, or knowledge publication.

## Validation

Provider adapters and generation contracts are covered by `backend/tests/test_generation.py`.
Orchestration-specific mapping and completeness behavior is covered by
`backend/tests/test_orchestration.py`.
Document grounding and route behavior are covered by `backend/tests/test_documents.py` with mocked
Qdrant, reranker, and provider boundaries.

## Limitations

- Local budgets are not shared between multiple API worker processes.
- Small controlled pilots establish plumbing and grounding behavior, not broad answer quality.
- Historical ticket responses may themselves be incomplete or outdated.
- Structural evidence checks do not independently validate semantic applicability.
