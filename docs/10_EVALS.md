# 10 — Evaluations

## Status

Offline retrieval, generation, grounding, orchestration, and authoritative review harnesses are
implemented. Results are development evidence, not a production-quality certificate.

## Evaluation layers

| Layer | What it measures | What it does not prove |
| --- | --- | --- |
| Unit and route tests | Deterministic contracts, routing, budgets, failure behavior | Live provider or Qdrant quality |
| Retrieval evaluation | Pooled relevance and latency for dense/sparse/hybrid | Absolute corpus recall |
| Generation controls | Structured output, citations, abstention, provider plumbing | Broad semantic usefulness |
| Grounding pilots | Expected action and exact evidence behavior | Representative production accuracy |
| Phase 4 cases | Graph routing, bounds, mixed requests, QA completeness | General semantic correctness |
| Authoritative review | Human policy labels and semantic calibration | Runtime independent judging |
| Document RAG tests | Parsers, chunk identity, ranking order, quotation checks, abstention | Live corpus relevance or provider quality |

## Current quality gates

Latest local result:

- 291 tests passed;
- 6 live Qdrant integration contracts skipped by default;
- Ruff passed;
- formatting passed;
- mypy passed for 72 source files;
- whitespace checks passed.

The authorized document ingestion wrote 3,076 chunks from 63 readable files across all five
supported formats to `support_documents_v2`. One image-only PDF was explicitly skipped. Live
Qdrant/Jina search, Groq answering, routed orchestration, and Aiven Valkey connectivity passed.

## Document retrieval review

The project owner reviewed the frozen 15-query document pilot: 45 top-three candidates received 16
strong, 19 partial, and 10 irrelevant labels. Treating strong and partial as relevant, binary
Precision@3 was 0.7778, top-result relevance was 0.9333, and at least one relevant result appeared
for 0.9333 of cases. Thirteen cases were answerable from the retrieved evidence; two required
abstention. These are development-pilot measurements, not an independent production benchmark.

The ignored local artifacts are `data/semantic_review/document_retrieval_pilot.json` and
`data/semantic_review/document_retrieval_pilot_summary.json`.

Integration tests run only when `RUN_QDRANT_INTEGRATION=1` is explicitly configured.

## Retrieval pilot

The approved development pilot contains 23 fully judged queries and 462 judged query/document pairs
from the larger deferred pool.

| Mode | Recall@5 | Recall@10 | Precision@5 | MRR | nDCG@5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Dense | — | 0.5250 | — | 0.9710 | 0.7823 |
| Sparse | — | 0.4908 | — | 0.9710 | 0.6757 |
| Hybrid | 0.2658 | 0.5170 | 0.9739 | 0.9710 | 0.7541 |

Only headline values preserved in the approved report are repeated here. These are pooled,
LLM-judgment-based estimates with no completed independent human agreement study. Small differences
do not establish statistical superiority.

The full 150-query run remains deferred.

## Grounding findings

The original grounding sample produced many abstentions because several historical responses were
acknowledgments or promises to investigate rather than usable resolution instructions. Its response
coverage must not be reported as answer accuracy.

A corrected instruction-rubric pilot froze literal action/evidence criteria before generation. It
confirmed that controlled instruction cases can produce source-matching answers and that
acknowledgment-only controls abstain. Live retrieval remained sensitive to whether useful evidence
appeared in the final context.

These pilots motivated the Phase 4 mixed-request and request-part completeness design. They do not
justify relabeling post-hoc failures as successes.

## Phase 4 authoritative review

The project owner completed the synthetic review packet:

- 36 of 36 classification cases reviewed;
- 12 of 12 semantic cases reviewed;
- 9 classification corrections;
- 1 semantic correction;
- 0 contradictory labels for identical reviewed request parts.

The accepted policy distinguishes credentials, reset guidance, authentication methods, generic
sign-in failures, live private values, and mixed requests at the individual request-part level.

Machine-readable artifacts:

- `docs/phase4_authoritative_review.jsonl` — frozen provisional packet;
- `docs/phase4_authoritative_decisions.json` — project-owner decisions;
- `backend/tests/fixtures/phase4_policy_cases.json` — expanded runtime policy regression cases;
- `backend/tests/fixtures/phase4_semantic_cases.json` — semantic calibration cases.

`docs/phase4_authoritative_review.json` is a readable representation of the same frozen packet. The
JSONL file remains the validation input.

## Interpretation rules

- Do not call LLM qrels ground truth.
- Do not call pooled Recall@k absolute recall.
- Do not merge controlled-context and live-retrieval results.
- Do not convert abstention coverage into accuracy.
- Do not fill missing human labels from provisional labels.
- Do not change an expected label after observing a model response.
- Keep failed and interrupted runs separate from successful runs.
- Preserve provider, model, prompt, input hash, and timestamp provenance.

## Remaining evaluation gaps

The document evaluation work has progressed beyond the pilot: query review, primary and targeted
personal human review, secondary review, scoring and selected generated-answer reviews have been
completed as recorded in the project history. The 26-case baseline human review is a selected
sample, not an unbiased estimate of all-query accuracy. Historical ticket evaluation scope and
document evaluation scope must not be conflated.

The latest targeted repair run completed generation and judging for all 10 cases without execution
failures. This does not establish 10 semantic passes. Q038, Q045, Q048 and Q052 remain known
limitations; quality acceptance is conditional and `semantic_quality_verified` remains false.
No further large evaluation is scheduled. The full 150-query ticket evaluation remains deferred;
production latency and representative broad semantic accuracy are not established.

Phase 5 will record acceptance against existing evidence, preserving frozen datasets, baselines,
original judgments and review history. See [the phase plan](12_QUALITY_AND_PERSISTENCE_PLAN.md).

See [Evaluation Pipeline](11_EVALS_PIPELINE.md) for commands and artifact flow.

## Live application comparison

The separately reviewed 30-question chat run exercises durable streaming and the full
orchestrator. Its strict outcome counts, timing and quota denominators are independent of
the earlier document-only and ticket evaluations. The same questions are replayed through
the conversation endpoint with bounded free-tier admission. Four known cases and four new
controls have distinct scorecards. [Method and frozen inputs](validation/live30/protocol.md)
· [Root causes and retrieval comparisons](validation/live30/findings.md)
