# Golden dataset release check

The starting checkpoint is `ae6c888`. The supplied archive has 261 development questions and 73 validation questions. The archive describes its answers as AI-authored with source checks and pending human review. A successful run provides provisional release evidence. Independent semantic approval remains a separate decision.

## Measurement

- Search the configured document and ticket collections separately with dense, sparse and hybrid queries at K = 5. For each question with a supported claim and a known positive source, calculate the fraction of known sources recovered and the reciprocal rank of the first known source. Average over those questions. Unjudged sources can also be relevant.
- Run normal routing, retrieval, reranking, excerpt selection and prompt construction. Use the question alone as input. Outside the application, take the source-bound reference quotes and measure which survive each stage. The stage recorder intentionally stops at the first model submission. Its diagnostic stop is excluded from provider-failure counts.
- Count a fully matched claim group when all its annotated reference excerpts survive. This is a conservative textual coverage measure. Paraphrases, alternative evidence and evidence spanning multiple citation passages need semantic review. Tickets have no reranker in the production pipeline.
- For end-to-end runs, create a temporary conversation and use the real streaming endpoint, Groq and durable persistence. Disable conversation context, use fresh idempotency keys and pace sequential submissions within quota. Recover the persisted result, account for every primary request, and review the answer, cited quotes and any rejected draft claims separately.
- Freeze application code before validation. Generate from the questions-only member of the ZIP. Score the resulting answers against the reference afterward. Keep the earlier evaluation datasets and user reviews intact.

## Development checkpoint

| Known-positive retrieval at K = 5 | Dense recall / MRR | Sparse recall / MRR | Hybrid recall / MRR |
| --- | --- | --- | --- |
| Documents, 130 eligible | .842 / .756 | .865 / .799 | .904 / .848 |
| Tickets, 118 eligible | .648 / .440 | .670 / .543 | .742 / .552 |

The first application build delivered all annotated excerpts for 82 of 170 supported document claim groups and 100 of 175 ticket claim groups. One repair candidate raised those counts to 90 and 108. On the same development questions, document excerpt preservation improved from 569/592 to 633/646 ranked reference excerpts. These are stage measurements; no answer-quality credit is awarded for retrieval alone.

The last complete development-stage trace before the provider-schema correction delivered 96/170 document and 117/175 ticket claim groups in individually citable passages. Grouping adjacent delivered passages from the same source raised these to 109/170 and 118/175. The earlier build delivered 480 annotated document excerpts in one piece. The later build delivered 577. Across the eight matched live development questions, the initial build used nine Groq calls and 17,559 reported tokens. The third candidate used eight calls and 17,428 reported tokens. Mean workflow time moved from 10.96 to 10.30 seconds and mean reservations from 4,570 to 4,461 tokens. This small development comparison is descriptive.

The development runs exposed three practical defects. Questions that cited historical replies sometimes went to documents. Coordinated fields and background statements sometimes became separate requests. Ticket models sometimes stitched quotations together and failed verbatim verification. Changes use the source cues in the question, keep linked requirements together and let the model select numbered ticket passages. Independent controls also verify preservation of a supported read command when its output explanation fails. A persisted ticket UUID containing several numeric groups now survives privacy masking while actual private text stays redacted.

A separate development trace measured packing before and after the source applicability filter. On that pass, all 676 matched document excerpts survived the first size budget. The applicability filter admitted 603, prompt serialization retained 595 and 580 matched within one passage. Of 153 matched ticket excerpts, 147 passed the applicability filter and 146 matched within one passage. Several nearly identical tickets and differently expressed example names need closer scope checking. Simply enlarging the prompt would leave these losses in place. Repeated live searches showed small ranking differences, so these pass-specific counts are kept separate.

An additional development failure had applicable evidence on screen and the correct diagnostics in the model's draft. It supplied four references on one claim. The provider's structured schema allowed this while the server enforced a maximum of three. The release candidate asks Groq to enforce the same claim and citation limits as the server. A direct synthetic Groq test accepted the revised schema. Another development control exposed a difference between fenced code blocks and inline commands. Both forms now undergo the same technical checks. The validation manifest records `1679befc2dd72b8669edd065450e20505ceb988afc47bb990f7bd4a10e229e73`. Formatting the fenced-command helper produced `54337b9c52ffd7290b94cba098142b0fc2c953da01b1e4c4e65f9ab8139bcba3`. Reconstructing the pre-format file reproduced the first fingerprint and both files produced identical Python syntax trees.

The immediately preceding four-question live run measured the same retrieval changes and the earlier validator. Q038 cited the dedicated Scheduler slide and named the Kubernetes Scheduler, but omitted the exact `kube-scheduler` identifier required by the prior human review. Q045 cited the Redis leasing and completion calls, but omitted waiting and termination and inferred protection from other workers. Q048 now delivered the stimulus, CPU command and replica watch command. The answer omitted the watch command after QA rejected a claim about the output. Its load generator also contained a redacted URL. Q052 returned all four requested commands, but the explanation of the Job detail fields remained incomplete. None earns full credit under the previous strict rubrics. These four are reported separately from the 73 golden validation questions.

### Retrieval decisions

Hybrid retrieval returned the known historical ticket on 66.5% of eligible development questions at K = 3 and 74.2% at K = 5. The application now uses five when the question explicitly asks about one historical reply and the caller leaves the limit at its default. A trial on 24 development questions gave Jina the same 12 hybrid ticket candidates. Returning its first three reduced recall from .646 to .438 and MRR from .521 to .382, adding 1.63 seconds on average. The ticket path keeps native hybrid ranking and reuses the payload from the search result.

On 109 development document questions without explicit comparison facets, the Jina top three preserved 612 annotated excerpts and 104 complete claim groups. Reserving a slot for the highest native result preserved 603 and 103. Using only the native top three preserved 549 and 92. The broad ranking change was discarded. For explicit “which component selects” questions, the application can retain a component's own section when it describes the requested action and object. Passive assignment claims also undergo the responsibility check. A listed component alone is insufficient evidence.

### Validation evidence before generation

The 73 validation prompts contain 30 document and 42 ticket questions eligible for known-positive retrieval scoring. One document question has no positive requirement. The table measures the known source at K = 5. It does not establish that the correct passage reached generation.

All 31 document questions in this validation split reference `true_data/pods_autoscale.html`. The 42 ticket questions each reference one historical ticket. The split contains one expected full abstention, eight answers requiring an explicit limitation, and zero credential or cross-source questions. It cannot independently establish release quality for credential handling or multi-source answers. The fixed regression and supplemental controls remain separate denominators.

Three additional controls were specified before obtaining their answers. One needs both the Kubernetes Job events command and the three Databricks job code formats. Another needs both the node connection-forwarding component and the Redis worker completion call. The third needs the Kubernetes REST component and an explicit refusal of a production database password. The expected evidence includes both source documents for each comparison, a separate citation for each supported assertion, and no secret in the mixed answer.

| Collection | Dense recall / MRR | Sparse recall / MRR | Hybrid recall / MRR |
| --- | --- | --- | --- |
| Documents | .933 / .917 | .933 / .911 | 1.000 / .978 |
| Tickets | .595 / .414 | .762 / .566 | .810 / .622 |

| Stage | Document reference excerpts | Complete document claim groups, of 35 | Ticket reference excerpts | Complete ticket claim groups, of 63 |
| --- | ---: | ---: | ---: | ---: |
| Hybrid document candidates before diversification | 91 | 23 | — | — |
| After document diversification | 81 | 20 | — | — |
| Selected results | 77 | 18 | 56 | 47 |
| Selected excerpts | 71 | 15 | 56 | 47 |
| Present anywhere within the delivered source | 61 | 14 | 53 | 44 |
| Present within one citable passage | 48 | 8 | 52 | 42 |

The document reranker preserved 77/81 matched excerpts (95.1%) and excerpt selection preserved 71/77 (92.2%). Ten further excerpts disappeared before prompt delivery. Thirteen survived delivery across passage boundaries and were harder to cite in one piece. The model can cite multiple passages. The counts use only supported claim annotations and allow each source-bound reference excerpt to count once per question. Native search at K = 5 and the actual routed answering pipeline use different depths.

The first checkpoint commit is `ae6c888` and the frozen evaluation candidate is `86651ee`. A subsequent development-only experiment found that the applicability filter interpreted the first word of hyphenated topics such as “cluster-management” as introducing a named cluster. The corrected scanner preserved an actual name in “project-orion service” and rejected a different service. Across all 127 development ticket questions, identical selected evidence gave 117/175 complete citable claim groups before the correction and 122/175 afterward. Source-admitted annotated excerpts rose from 147/153 to 153/153. The 73-question primary run remains attributable to the preceding frozen candidate.

Some partial grades deserve human scrutiny. A question asking for three security capability groups received all three names, while its reference also required details of each group. Another question asked what information support needed to discuss fees and its reference required an explicit statement that no price was given. The original grades retain these requirements. Independently supporting duplicate ticket citations earned credit when they described the same circumstances and conveyed the same advice.

A saved development trace showed a request about a particular support reply being retried against the document manuals after the ticket answer abstained. A synthetic replay reproduced the extra retrieval and model call. The follow-up fix confines that recovery to tickets. A general support question can still recover from a manual, and a question explicitly asking for both sources can still use both.

A separate synthetic replay showed that two individually verified shell commands had their line break removed when the answer was assembled. The follow-up fix preserves the verified formatting and puts the citation below a closing code fence. It changes neither the approved commands nor their evidence. Both follow-up fixes were made after the primary candidate was frozen.

Two limited repairs had one successful Groq call each. Reconstructing the exact token reservation showed why local preflight admitted a retry. With a 6,000-token minute, the first draft used 1,672 or 1,571 tokens. The first reservation estimates were 3,998 and 3,784. The larger repair prompts required 4,537 and 5,394, including the usual output allowance. Each exceeded the remaining quota. The follow-up implementation can reduce only the optional repair's output allowance while preserving its entire input, schema, rate limit and validation. A synthetic two-call test reproduced both admission and refusal at the floor. The 512-token default floor exceeds the largest reported output (343) across 36 matched development completions. A successful synthetic admission does not establish semantic improvement or guarantee a provider will accept the call.

## Reproduction

Use `uv run python scripts/evaluate_golden.py` with `--archive data/golden_rag_dev_validation_334.zip`, `--split development` or `--split validation`, and a new `--output` file under `data/interim`. The default reads saved measurements. Add `--live` for read-only Qdrant measurements, `--live --pipeline` for stage tracing, or `--live --chat` for the live answering path. Use `--review --start 0 --count 3` on a saved chat run to compare a small page of answers with their references and citations.

Use `--chat` alone to summarize operational measurements from saved runs. A matching interrupted live run can continue with `--resume`. The runner checks the application fingerprint, provider configuration, prompt list and ordered completed IDs. Validation uses archive SHA-256 `3d2f3393fd38f5d300e84fa1a7cd70ff9183ea9eb2b16235f43498906d9a248c`. Local review traces are ignored by Git.

For semantic scoring, use `--grades` with a JSONL review containing the question ID, run ID, verdict, and a support judgment for every published claim and every individually rejected claim. Each list follows the order in the review worksheet. Whole-draft schema failures are reported separately. The scorer rejects missing validation submissions, duplicate grades, mismatched run IDs and incomplete claim audits. An equivalent citation can earn credit after checking its applicability. An unsupported technical addition makes a response incorrect even when other parts are useful.
