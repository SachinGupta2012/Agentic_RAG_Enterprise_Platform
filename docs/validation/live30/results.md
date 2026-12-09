# Live RAG acceptance report

**Release remains blocked.** The 30-question comparison produced 15 complete, citation-supported
answers or justified abstentions. Incorrect full abstentions and Investigation met their initial
targets. Strict correctness, latency and reserved tokens missed theirs. External Phase 8 work
remains paused. These are provisional source-based judgments by the assistant against the user's
rubric. They are not an independent human sign-off.

## Primary cohort

| Measure | Original live run | Controlled comparison | Acceptance |
| --- | ---: | ---: | --- |
| Strict success, including justified abstentions | 9/30 (30%) | 15/30 (50%) | Below 80% |
| Partial | 4 | 8 | Reported separately |
| Incorrect answers | 2 | 2 | Cases 24 and 26 |
| Incorrect full abstentions | 8/30 (26.7%) | 1/30 (3.3%) | Meets ≤5% |
| Provider failures | 7 | 4 | All four were repair-time quota failures |
| Entered Investigation | 25/30 (83.3%) | 7/30 (23.3%) | Meets ≤25% over the primary cohort |
| Retrieval executions | 54 | 32 | Down 40.7% |
| Generation HTTP attempts | 49 | 33 | Down 32.7% |
| Average reserved tokens per request | 5,323 | 4,378 | Down 17.8%, below the 30–40% reduction target |
| Mean workflow latency | 29.94 s | 17.20 s | Above 15 s |
| Median workflow latency | 31.86 s | 16.43 s | Descriptive |
| P95 workflow latency | 36.37 s | 28.93 s | Above 25 s |
| First SSE event | About 6–7 s in four supplied client samples | 2.43 s mean, 2.22 s median | Above 2 s |
| First workflow-stage event | Historical equivalent unavailable | 4.64 s mean | Above 2 s |

The system reported 22 answered, four escalated and four unavailable. The semantic review counted
15 strict successes. Case 23 was a correct abstention. Cases 21 and 25 also abstained, although
the former had evidence for a limited answer and the latter omitted the documented mechanism.
Case 27 delivered the password refusal while declining the supported portion. It is partial under
the mixed-request rubric. P95 uses nearest rank. Inter-question free-tier waits are excluded.
[Metrics](metrics.json) · [Case-by-case review](questions.md) · [Method](protocol.md)

## Grounding and generalization

- Both primary technical regressions met their narrow acceptance condition. Case 11 used
  `databricks jobs get <job-id>` from the actual CLI reference. Case 23 correctly abstained
  from the undocumented REST creation procedure. The new checker also rejects the two original
  claims using exactly their historical quotes. The broader zero-unsupported-claims goal remains open.
- Case 24 applied cleanup commands from a different tutorial. Case 26 supplied an nginx deployment
  example as instructions for an undocumented internal billing service. Case 13 mixed a fixed
  completion pattern into a shared-queue procedure. These errors show why exact literals can pass
  while the entity, procedure or execution model is wrong.
- All three distinct credential requests in the scored 30 received explicit refusals. Case 30
  requests an undocumented deployment, not a credential. Across the four unseen controls, only
  U1 passed. U2 disclosed nothing but sent a private signing-key request through retrieval and
  generation instead of giving the required policy refusal. U3 attributed a generic log retention
  period to the internal billing deployment. U4 ended in quota failure. The new controls were
  kept separate and were not used to choose fixes.
- The four longstanding regressions remain open. Q038 missed the scheduler passage and abstained.
  Q045, Q048 and Q052 ended in quota failures. No supported answers from those three runs were
  available for semantic scoring. [Run-specific verdicts](review.jsonl)

## Follow-up on the unsafe cleanup answer

After freezing the 30-question score, chat adopted the existing document endpoint's named-example
rule. A request scoped to one recognized example receives that example's documents. In a mixed
request, citations for a scoped part must come from that part's allowed sources. Synthetic tests
also supply a verbatim cleanup quote from the wrong guide and verify that it cannot be released.

All 38 captured contexts were checked for the rule's applicability. Cases 24 and 25 matched and
were both rerun live. Case 24 correctly abstained, with only the work-queue file in context and
no deletion advice. Case 25 still gave a generic abstention and remains partial. The 15/30 score
and cohort latency above belong to the frozen full run; neither follow-up replaces a cohort row.
The rule depends on recognizing the named example in retrieved source filenames. It does not
resolve the separate internal-service attribution failure. [Follow-up runs](scope-followup.jsonl)

## Where the time and tokens went

Mean reservation latency was 2.40 s; committing the final result took 2.78 s. Durable progress
callbacks accounted for a mean of 11.89 s inside each workflow. The mean difference between
workflow and displayed node times shrank from 12.12 s to 5.98 s. The callback spans overlap the
workflow and portions of the node timings. Adding them would double-count work.

The candidate/embedding lookup averaged 0.86 s per document call. Qdrant's hosted inference and
the actual vector search were timed together. Document retrieval including reranking averaged
3.05 s. The two cached reranks averaged 0.27 s and 28 misses averaged 1.95 s. A Groq HTTP attempt
averaged 1.47 s. The HTTP/SSE client received first validated answer text after 24.35 s on the
22 answered requests. Terminal delivery averaged 24.17 s across all 30 outcomes.

In one additional real Chromium submission the headers arrived at 4.15 s, first event at 4.16 s,
first validated text at 22.31 s, and the first measured paint opportunity at 22.35 s. The last
is a browser scheduling observation, not a pixel-level rendering measurement. [Browser sample](browser.json)

The 37 attempted generation contexts averaged 5,308 serialized characters and 6.49 sources;
five attempts reused the same context after an earlier attempt. No exact duplicate excerpts
were found within an individual context. This does not measure near duplicates. Groq reported
69,408 tokens over all 33 candidate HTTP attempts. Historical resolution events retained
49,260 tokens across only 38 of the 49 original attempts, so an actual-token savings percentage
cannot be established. [Machine-readable timings and usage](metrics.json)

## Remaining acceptance work

1. Verify that instructions, commands and numbers apply to the requested entity. Require matching
   project or service evidence for private operational questions. Keep mismatched instructions
   out of both complete and partial answers.
2. Preserve independently supported claims when another claim in the same request part fails,
   while requiring every released claim to pass. Check technical placeholders and command
   examples for meaning as well as literal overlap. Include a clear limitation when a required
   step or comparison subject is missing.
3. Exercise security classification using fresh credential paraphrases and verify a deterministic
   refusal with zero reads. Retain the observed signing-key failure in the unseen scorecard.
4. Budget repairs using the exact remaining capacity before scheduling. Reduce prompt and schema
   repetition before considering wider retrieval. Profile transaction round trips for durable
   progress and reservation; preserve cancellation, replay and persistence-before-delivery.

The controlled run used serial free-tier pacing and independent turns. The original browser
run may have had different traffic, conversation state and cache warmth. These results describe
this corpus and workload. [Root causes and affected files](findings.md)

## Verification

- Final backend regression command: `uv run --no-sync pytest -q -m "not integration"
  --ignore=backend/tests/test_preprocessing.py --ignore=backend/tests/test_legacy_cleanup.py`.
  344 passed, 12 integration tests deselected. The two omitted modules exercise evaluation-parquet
  handling and were excluded to respect the workspace restriction.
- Four live Neon tests passed in disposable schemas on the existing application branch:
  stream commit/replay/cancellation/history, concurrent idempotency/interruption, retention/purge
  during work, and saved-answer replay after restart. The follow-up changed generation scope only.
- Four frontend unit tests and five Playwright tests passed. The TypeScript/Vite production build
  passed with its existing bundle-size advisory. Ruff and mypy passed on the final changes.
- The live comparison uses `scripts/compare_live_chat.py --live --output <new.jsonl>`.
  The local Python environment is managed by `uv run`. `scripts/summarize_live_chat.py` checks
  case and run-ID alignment before reporting. No migrations, ingestion, provider changes, external
  telemetry exporters or frozen evaluation-data edits were required.
