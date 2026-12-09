# Live chat quality investigation

## What the original runs establish

All 30 submitted run IDs matched stored workflow results. Twenty-four first drafts abstained,
then Investigation switched sources. One run took the same-context draft repair route.
Four stopped at a quota check before their first model call. Only one answered on its first draft.
The original router sent most reference questions to support tickets unless the user explicitly
named a document or guide. Unrelated ticket evidence explains the repeated alternate searches.
The stored results include event reasons and accepted citations. They do not retain the full
first-pass context or rejected drafts, so the precise validator cause of each historical failure
cannot be reconstructed. [Historical records](historical.jsonl)

Two false acceptances can be verified from their stored citations. In case 11 the quote says
the CLI can get a job. It gives neither a command nor a flag. In case 23 the quotes mention REST
access and copying JSON. Neither gives the creation endpoint. Both assertions passed the old
quote-presence and provenance checks. The new claim checker rejects both records when replayed
against their actual quotes. The indexed Databricks section documents positional CLI syntax
and shows a REST example for retrieving job details. [Claim replay](technical-replay.json) ·
[Frozen question list](baseline.jsonl)

The historical workflow exceeded the sum of displayed stage durations by an average of 12.12
seconds. The node timer included the started-event callback but closed before the finished-event
callback. Both callbacks waited for a committed Neon transaction. An elapsed-time difference on
its own cannot be assigned entirely to a particular database operation. Local spans on the new
requests measure those waits directly. A separate read-only probe saw a 3.82-second first pool
checkout. Four warm checkouts took 243–248 ms, a SELECT took 486–537 ms, and COMMIT took
242–250 ms. These measurements include client, driver and network time. [Neon probe](neon-latency.json)

## Retrieval evidence and changes

Six retrieval variants were compared on six section lookups, followed by four probes for literal
procedural evidence. All six variants found the diagnostic heading in the top three for three
of the six section questions. The metric undercounts files with generic chunk headings.
Neither these heading counts nor the following command ranks establish general retrieval quality.

| Probe | Dense | Sparse | RRF | RRF + MMR | RRF + Jina | RRF + MMR + Jina |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Job detail command, first rank | 2 | absent | 7 | 3 | 9 | 9 |
| CLI get command, first rank | 6 | absent | 10 | 10 | 7 | 7 |
| Queue population command, first rank | 4 | 2 | 2 | 3 | 2 | 2 |
| Metrics setup, first probe rank | absent | 1 | 3 | 3 | 4 | 4 |

Ranks refer to the first matching chunk in the ten returned candidates. The dense and sparse
contributions differed by question. Keeping the existing index, embeddings and reranker was
justified. The implemented change allows deeper document candidates for procedures and comparisons
when the caller takes the default. Verbatim windows are distributed across candidates within
the existing character limit. Identical excerpts from the same source are skipped. Explicit top-k
and trusted ticket scope retain their meaning.
[Heading comparison](retrieval-comparison.jsonl) · [Procedural probe ranks](procedural-retrieval.jsonl)

## Changes in the live path

| Area | What changed |
| --- | --- |
| Triage and routing | Reference questions start with document evidence. Explicit ticket requests and personal incidents keep ticket routing. Noun lists within comparisons and how-to questions can stay together. Independent policy-sensitive requests retain their own disposition. |
| Workflow | A failed document procedure no longer falls back to an unrelated support incident. The bounded alternate-source and draft-repair paths remain available where applicable. State transitions retain caller-supplied field presence. |
| Generation | Document-only orchestration requests use server-assigned passage IDs with Groq structured generation. The service resolves excerpts on the server and bounds the serialized prompt. Independent supported parts can survive a technical failure on another part. |
| Grounding | Claim-associated checks cover flags, HTTP methods and paths, numeric values, field and environment-variable names, some command forms and asserted guarantees. These checks supplement human semantic review. |
| Admission | Known cooldowns and exhausted windows can stop generation-dependent requests before search. The exact request is still reserved immediately before the provider call. Pure policy responses bypass generation. |
| Persistence and streaming | Reuse the committed reservation for initial delivery and execution. Poll the run with its conversation in one query. Use an atomic append for ordinary active-run progress and a locked transition for cancellation. Publish answer text only after validation and final commit. |
| UI and diagnostics | Show distinct quota, availability, verification, evidence, partial, cancelled and interrupted states. Add local timings for durable progress, reservations, provider usage and browser receipt/paint opportunity. Normal responses do not expose diagnostic drafts. |

Two development runs and a two-request compatibility canary are distinct from the final cohort.
The first exposed false rejection of a prose abbreviation. The second showed that validated state
round-tripping erased the distinction between default depth and an explicit override. It also
showed unrelated tickets introduced by splitting a comparison into noun fragments. The canary
preceded the final backwards-compatibility adjustment for independent topics. No rows from
these runs count towards the final metrics.

## Scope and reproducibility

The 30 primary submissions use the original wording with independent turns. Four longstanding
regressions and four new controls are scored separately. The workload uses Groq only and the
production HTTP, SSE and persistence paths. Each conversation created by the harness is purged
after capture. Exact model output can vary between runs. Detailed captures contain redacted
source excerpts and belong in the local review workspace. The frozen review datasets were left
alone. [Scoring protocol](protocol.md) · [Baseline checksums](baseline.sha256)

The controlled run spaces submissions at least one free-tier quota window after the preceding
provider attempt. Its latency figures start at submission and exclude inter-question pacing.
The original browser run had different traffic and potentially different conversation context,
cache warmth and provider capacity. A reduction in provider failures cannot be fully attributed
to code changes in this comparison. The known-cooldown synthetic test directly verifies the
pre-retrieval admission change.

### Affected files

| Responsibility | Files |
| --- | --- |
| Orchestration and routing | `backend/app/agents/graph.py`, `request_parts.py`, `source_router.py` |
| Configuration and budgets | `backend/app/core/config.py`, `io_budget.py`, `backend/app/providers/chat.py` |
| Answer generation and validation | `backend/app/generation/service.py`, `schemas.py`, `grounding.py`, `backend/app/documents/answering.py` |
| Retrieval timing | `backend/app/documents/retrieval.py` |
| Durable SSE | `backend/app/services/conversations.py`, `backend/app/api/v1/streams.py` |
| Browser | `frontend/src/Chat.tsx`, `outcome.ts`, `outcome.test.ts` |
| Backend regressions | `backend/tests/test_chat_quality.py`, `test_local_tracing.py` |
| Measurement | `scripts/compare_live_chat.py`, `measure_chat_browser.py`, `summarize_live_chat.py` and this review directory |
| Developer documentation | `docs/03_NODE_INTELLIGENCE.md`, `09_LLM_GATEWAY.md`, `10_EVALS.md` |
