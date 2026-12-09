# Semantic coverage and durable progress repairs

## Scope

The comparison point is the operator-reported 30-question run with 19 strict successes, seven partial answers, four incorrect full abstentions, no provider failures, two investigations and 30 generation HTTP attempts. Its mean workflow time was 17.24 s, including 8.69 s spent awaiting progress writes. The new validation uses questions supplied in this conversation and fresh controls. Prior datasets, reviews and baseline files were left intact.

## Changes

| Area | Affected modules | Behavior |
| --- | --- | --- |
| Requirements and coverage | `backend/app/generation/requirements.py`, `coverage.py`, `agents/request_parts.py`, `state.py`, `graph.py` | Extract comparative subjects, explicit fields and ordered instructions. Preserve ownership of each verified claim. Check the text of the claim and its citation when deciding which requirements remain open. |
| Document retrieval | `backend/app/agents/source_router.py`, `graph.py`, `documents/retrieval.py`, `answering.py` | Route technical verification procedures to document search. Reserve evidence for individual requirements before the MMR cutoff and after reranking. Select the passage window using the assigned requirement. Reuse one reranker call and the existing search limits. |
| Generation and validation | `backend/app/generation/service.py`, `grounding.py`, `documents/answering.py` | Ask for atomic claims, command operands, procedural coverage and explicit gaps. Distinguish generic role modifiers from named examples. Accept aliases declared by evidence. Check signed quantities and supported unit conversions, command targets, flags, paths, output fields and compound assertions. A narrowly extractable document definition can survive model abstention after validation. |
| Stream durability | `backend/app/agents/progress.py`, `graph.py`, `api/v1/streams.py`, `services/conversations.py` | Append both events for a local triage or QA step atomically before proceeding. Nodes that perform external operations still commit their start separately. A four-node success uses six progress transactions for eight node events. Connections return to the existing pool between writes. |
| Measurement | `scripts/accept_live_chat.py`, `compare_live_chat.py` | Capture reservation, committed progress transactions, final persistence and client SSE timings separately. Optional operator-supplied probes identify the last observed retrieval or generation stage. Probe results do not affect ranking or generation. |

## Validation protocol

Each live request uses the real chat SSE endpoint, with conversation context disabled and a unique idempotency key. The harness uses the configured Groq, Jina, Qdrant and Neon services, waits for quota reservations to age out between requests and reads back the persisted result. It prints exact cited quotes for review. The wall-clock measurements include local HTTP streaming and exclude browser paint. Reservation and final persistence are outside the graph timer. Progress time is inside it.

The live questions were entered through stdin. Only new diagnostic outputs were written. The unit tests use independent synthetic examples. One disposable Neon schema exercised interruption using a child process that exited after committing an event pair and before committing an answer. Ordered replay, cancellation and the absence of an uncommitted answer were checked.

## Automated verification

The six focused development tests cover incorrect target binding, equivalent and mismatched units, missing operands, partial comparative answers, procedural sections surviving ranking and excerpt selection, and single-call recovery of a supported definition. The broader offline command selected 379 tests. Of these, 378 passed on the first run. The remaining tracing test used a persistence double that could only append single events. Its focused rerun passed after the double implemented ordered event pairs. The two selected Neon integration tests passed. The offline run deselected 13 external tests and intentionally omitted `test_preprocessing.py` and `test_legacy_cleanup.py` for the evaluation-file restriction. Frontend tests were outside the changed backend path.

The checks used `uv run --no-sync pytest`, `uv run --no-sync ruff check`, `uv run --no-sync mypy backend/app` and `git diff --check`. Mypy passed for 87 modules. The test environment emitted a pytest-asyncio deprecation warning for the event-loop policy fixture.

## First live check

Eleven questions ran in a single process with fixed settings. This process loaded the repair candidate before the final command-prefix fix. Independent synthetic inputs subsequently reproduced two incomplete commands accepted as prefixes of cited examples. The final validator checks missing targets, operand boundaries and unfilled required placeholders. The initial process continued with its original loaded code.

| Measurement | 11-question result |
| --- | ---: |
| Investigations / retrievals / Groq HTTP attempts | 4 / 12 / 14 |
| Provider failures | 0 |
| Provider-reported tokens / usage records | 28,385 / 14 |
| Mean reserved / actual tokens per submission | 4,988 / 2,580 |
| Workflow mean / P95 | 20.12 s / 35.75 s |
| Mean time waiting on progress writes | 9.82 s |
| Mean database reservation / final commit | 3.17 s / 2.66 s |
| Mean first accepted event / first workflow event | 3.22 s / 6.70 s |
| Mean first answer, seven responses with answer text | 26.05 s |
| Mean end of stream, all eleven | 27.53 s |

The same kube-apiserver question used six progress transactions, down from eight in the earlier trace, and one Groq call. Its progress time increased from 8.70 s to 13.45 s and workflow time increased from 15.02 s to 17.85 s. Across the six normal four-node runs, six progress transactions averaged 7.88 s. The measured improvement is two fewer commits on this path. End-to-end latency remains variable. The hosted database and provider timings were observed together on a local development host. Some initial runs overlapped offline regression checks.

Manual review of the emitted answer and its quoted evidence provisionally counts four strict successes, four partial answers and three full abstentions on answerable questions. The four named regressions produced two abstentions and two partials. The CPU explanation also abstained. Normalization passed its unit controls, but that alone did not establish a working end-to-end answer. The comparison of batch workers and autoscaled replicas reached both subjects, but generalized the example's fixed parallelism beyond its citations. The kube-apiserver timing question passed.

Of the four fresh controls, the node-role comparison, the refusal to attribute an undocumented deletion policy to a named service, and the workspace YAML navigation procedure passed this review. The mixed controller and refresh-token request correctly refused the secret and explained core control loops. It did not identify individual loops or explicitly say the excerpt provided no list, so the review counts it as partial. No actual secret was supplied.

## Final build and acceptance

The final build repeated the four named questions and received two additional unused controls. Both controls passed provisional review. The factual control identified kube-proxy with a citation that directly establishes connection forwarding. The undocumented recovery-interval request received an appropriate evidence-based abstention. Provider failures were zero. The two full abstentions on the named questions count as application-level misses because the reviewed source supports an answer.

| Regression | Delivered result | Where coverage broke |
| --- | --- | --- |
| Q038, node selection | Full abstention | The phrase “workload requirements” was absent from the observed fused candidates. Two claims failed the node-selection responsibility check. This establishes the missing phrase and the citation failure. Other wording in the corpus could express the same fact. |
| Q045, Redis workers | Full abstention | The lease operation reached the ranked candidates and disappeared before prompt delivery. Four claims failed entity or operation binding. The system still needs a way to carry the example identity and the operations into the same cited passage. |
| Q048, autoscaling test | Partial | The replica-watch command reached the ranked candidates and disappeared before delivery. The answer covered the configuration and metrics, then acknowledged the missing observation step. The citation for generating load describes general HPA behavior. It does not document the test procedure. |
| Q052, Job status, details and logs | Partial | The describe command reached the prompt and draft. A compound claim was rejected. The final answer kept status, Pod discovery and logs and explicitly identified the missing details. The earlier run illustrated the opposite risk by attributing output fields to a citation that only showed the command. |

Lexical probes identify observed passage text. A missing probe alone cannot establish semantic absence. No labels or probe outcomes were used to change the application during this final run.

| Final-build measurement | Result |
| --- | ---: |
| Strict / partial / incorrect full abstention, six submissions | 2 / 2 / 2 |
| Strict success on four named regressions | 0 / 4 |
| Investigations / retrievals / Groq HTTP attempts | 2 / 6 / 8 |
| Actual tokens / usage records | 17,788 / 8 |
| Mean reserved / actual tokens per submission | 5,259 / 2,965 |
| Mean workflow / nearest-rank P95 | 23.81 s / 41.05 s |
| Mean progress-write time | 8.99 s |
| Mean run reservation / first accepted SSE event | 2.28 s / 2.47 s |
| Mean first workflow event | 4.73 s |
| Mean final persistence / stream completion | 4.55 s / 32.62 s |
| Mean first answer text, three streams with validated answer text | 30.54 s |

**Release decision: hold.** The targeted final sample missed the strict success, incorrect full abstention, investigation rate, latency and first-event targets. No provider failed, but the final run still required two Groq calls for each of Q038 and Q045. One call is the usual generation path; one bounded repair can add a second. An early no-context decision can avoid a call entirely. Small-cohort P95 here equals the slowest request.

There is no new 30-question success rate. The targeted cohort is deliberately heavy on known failures, and its latency distribution and token reservations cannot establish a population-level improvement against the 30-question baseline. The independent semantic review and the original-cohort comparison remain open. There is also no browser-render latency measurement in this run.

The next development priority is preserving a relevant code block together with its heading and prerequisites during excerpt selection. Build synthetic examples that distinguish a cited command from claims about what it returns. Measure the database commit and polling paths under matched host conditions before changing durability further. Source recognition, alias detection, ordered-step discovery and lexical coverage still have limits, especially for implicit procedures, distant definitions and complex paraphrases.
