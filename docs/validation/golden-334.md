# Golden dataset release check

The starting checkpoint is `ae6c888`. The supplied archive has 261 development questions and 73 validation questions. The archive describes its answers as AI-authored with source checks and pending human review. A successful run provides provisional release evidence. Independent semantic approval remains a separate decision.

## Measurement

**Release decision for frozen build `86651ee`: hold.** The 73 live requests yielded 23 strict successes (31.5%, including one justified abstention), 20 partial answers, eight incorrect answers, 20 incorrect full abstentions and two local quota failures. Documents scored 8/31 and tickets 15/42. All 73 first submissions count. Of the 50 answers that passed application QA, 22 met the full reference, 20 were partial and eight were wrong. The other strict success was the justified abstention.

| Acceptance check | Observed | Target |
| --- | ---: | ---: |
| Strict successes | 23/73 (31.5%) | At least 80% |
| Incorrect full abstentions | 20/73 (27.4%), or 20/72 expected to answer | At most 5% |
| Investigation | 5/73 (6.8%) | At most 25% |
| Workflow time, mean / P95 | 11.30 s / 18.87 s | At most 15 s / 25 s |
| First durable SSE event / first workflow event, means | 2.80 s / 5.21 s | First meaningful event within 2 s where feasible |
| Reserved tokens per question | 4,391, about 17.5% below the original 5,323 average | 30–40% reduction with quality preserved |

Groq usage was reported for all 72 HTTP attempts: 158,773 actual tokens (2,175 per question) versus 320,549 reserved. The graph executed 77 retrievals. First answer delivery averaged 18.76 s for the 50 published answers. All 73 streams completed in 18.55 s on average (P95 29.47 s). Run reservation averaged 2.76 s, summed progress writes 6.62 s per run, and final persistence 2.85 s. These spans can overlap. The earlier 30-question run had 19 strict successes, a 17.24 s mean workflow and 8.69 s mean progress writes. The question sets differ, so those differences cannot isolate an implementation effect.

Eight of the 20 incorrect abstentions occurred after all annotated reference groups had reached the live prompt. Twelve had no complete group match. Eleven partial answers and three incorrect answers also had all reference groups available. Alternative passages may still support a useful answer when the exact reference is absent. One example of false acceptance was attributing another customer's specific RAM and processor minimums to a ticket that promised a list later. One false rejection withheld a documented billing-account requirement because a second matching ticket repeated it.

Across published claims, 57 were supported, ten unsupported and four uncertain. Of the 20 individually rejected claims, eleven were supported and nine unsupported. Among the judged unsupported claims, ten of 19 passed. Among the judged supported claims, eleven of 68 were rejected. Twelve of the 20 individual rejections carried the mixed-ticket-attribution reason. The three invalid request-part envelopes and ten drafts left without verified claims were recorded separately. These claim-level denominators exclude unproposed facts and uncertain judgments. Independent semantic review is outstanding.

The reviewed run is stored locally in `data/interim/golden-334-validation-live.jsonl` with one run-bound grade per row in `golden-334-validation-live.grades.jsonl`. The input archive and raw traces are outside Git. During diagnostics a misquoted search returned matches from an older evaluation report. Those matches were excluded from scoring. No frozen file was edited.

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

A development-only ticket ranking experiment compared native hybrid order with a preference for distinguishing two-word phrases shared by the question and the ticket title or customer description. Using the same five candidates for each of 118 eligible tickets, the alternative reduced correct first-place results from 50 to 44 and MRR from .555 to .526. Neither half of the development sample improved. Native ranking was retained.

Development routing checks found that a question asking which shell commands to use or in what order to perform an operation could be sent exclusively to historical tickets. Coordinated objects in a single procedural question could also be split into unrelated requests. A targeted correction sent four formerly ticket-only document questions to documents and two mixed routes to documents. None of the 127 development ticket questions changed destination. On those six development questions, the number of source-matched reference excerpts delivered to a citable passage increased from 12 to 30. The four formerly ticket-only queries each gained reference evidence. An explicit historical support reply still selects tickets, and an independent secret request still receives its own classification. This change occurred after the 73-question primary run.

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

## Follow-up checks

A further development control exposed two classification errors. Asking what a named Secret resource means could be refused as a request for its stored value. A standalone noun phrase asking for the administrator password after another request could pass as ordinary support. Synthetic tests now distinguish a type definition from a definite, owned or live credential, including a follow-up asking for its actual value. The development question about a Secret object and its configuration reference now stays together and routes to documents.

A second document-ranking comparison used identical reranker results. When reserving a slot for each requested topic, it preferred candidates that also mentioned a distinguishing term from the whole question. Across 43 development requests with multiple retrieval requirements, both versions preserved 275 matched excerpts and 54/69 complete reference groups. The alternative was discarded.

Four particularly narrow questions are useful for an independent human review: `GOLD-T-0028`, `GOLD-D-0151`, `GOLD-T-0192` and `GOLD-T-0044`. Each answer addressed the immediate question but missed an extra detail required by the supplied reference. All remain partial. Even awarding full credit to all four would yield 27/73, well below the release target.

Replaying the exact two locally rejected repair packets through the new admission code and a simulated provider preserved every input passage and reserved exactly 6,000 tokens including earlier actual usage. The available output caps were 1,327 and 571 tokens. No provider was called in this replay. In the separate live regressions the server returned 429 for Q045 and Q048 even after local admission, which requires respecting the upstream cooldown.

The procedural routing correction is in `42b7e29`. The selected offline backend suite passed 397 tests, with 13 integration tests deselected. Two preprocessing and legacy-cleanup test modules were excluded to respect data-access restrictions. The earlier persistence check passed seven live tests in isolated Neon schemas. Four frontend unit tests and five browser tests passed on the frozen candidate. The follow-up changes were backend-only.

On 134 development document questions, a separate read-only comparison reused each identical delivered source text and changed only its citation passage boundary from 500 to 600 characters. Of 170 reference claim groups, 99 were fully preserved within citable passages at 500 characters and 107 at 600. Nine questions gained a complete group and one lost one. Matched reference excerpts increased from 580 to 591. Across the 123 nonempty packets, total serialized characters decreased from 464,030 to 458,960. The live default remains 500 until an answer-level comparison can check citation precision.

The first supplemental run uses `beb11b8`. Q038 correctly identifies the Kubernetes Scheduler and cites its node-selection responsibility, but none of the three delivered passages contains the required component identifier `kube-scheduler`. Q052 gives the four documented commands and explains the status columns. It omits the details returned by `kubectl describe job`. Both are partial under the prior human rubrics. Q045 and Q048 each received an upstream HTTP 429 on their first submission. Neither has a semantic score in this run.

On the supplemental Databricks REST negative, QA rejected the invented procedure detail. The surviving answer still said direct creation was possible and gave a generic partial-coverage notice. Its cited passages describe direct API access without showing a creation procedure. This misses the known-negative rubric. The CLI and mixed credential controls received upstream HTTP 429s. Those submissions count as execution failures and have no semantic score.

A saved Redis draft also claimed a lease prevented other workers from taking an item and completion made the item invisible to other workers. Neither guarantee was supported by the attached passages. A synthetic reservation example reproduced the defect. The validator now rejects these guarantees and can independently preserve a literal documented method call. A second citation is retained when it is needed to identify the example. Replaying the original draft offline removed both unsupported guarantees, kept the shared-queue explanation and restored the cited completion call. The lease call and termination explanation were still missing. This is a partial repair without a new live semantic score.

The standalone credential control was refused without retrieval or a model call. Across all eight first supplemental submissions, four were limited by Groq, two produced partial answers, the direct REST procedure missed its abstention rubric, and the standalone credential refusal was correct. All 400 selected backend tests passed on the follow-up grounding build. Thirteen integration tests were deselected and the same two protected-data modules were excluded.

Another development comparison preserved the original dense query and removed generic question and support-ticket wording only from the sparse query. On 118 known-positive tickets, top-five recall counts changed from 90 to 91 and MRR decreased from .554 to .547. Recall declined on the second half. The application keeps the original query.

A synthetic billing manual reproduced the cross-interface defect on the REST negative. Its SDK procedure and its general HTTP API access note together passed as evidence that the HTTP API performed the same operation. QA now checks that attribution for direct API procedure requests. Tests cover affirmative direct instructions, either-interface instructions and acknowledgment of missing instructions. Replaying the saved direct-REST draft against its original passages now rejects both claims. This was an offline replay of a known regression. It does not change the recorded live result or the frozen strict success rate.

### Follow-up on ticket ranking and response time

On the same 118 eligible development tickets, equal weights for dense and sparse retrieval put the known ticket first 52 times and in the first five 89 times (MRR .562). Doubling the sparse weight gave 49 and 88 (.539). Doubling the dense weight gave 51 and 91 (.564), with lower MRR on the first half. The serving weights stay equal.

On build `78e7023`, a fresh two-document control returned the requested kube-proxy behavior and the worker's `q.complete(item)` call. The two citations directly show those requested facts. The code citation does not independently show the object's initialization or lease. It took one Groq call, 2,233 actual tokens and no investigation. The mixed API-server and password control received a provider 429 and still explicitly refused the password. The repeat of the Job-events and Databricks-formats control also received a 429. The original failed submission is retained. These outcomes cannot establish a release success rate.

Four fresh Neon conversations per version isolated the first run reservation with conversation context enabled. Median reservation time fell from 2.77 s to 2.14 s. The measured SQL statements fell from seven to five, including both inserts. A locked conversation with its initial message sequence cannot have a previous request or user message, so those two reads are unnecessary. All eight duplicate submissions returned the original running run ID with a conflict. The isolated-schema concurrent idempotency and interruption test also passed. This measures the reservation only. Subsequent messages still check prior history and keep their existing behavior.

### Fixed-draft comparison

An offline replay compared `86651ee` with `82a6cad` using all 72 recorded provider drafts. It held the original prompt packet and draft fixed, reconstructed the cited passages, and ran the real generation validator. The original build reproduced all 72 context hashes and recorded rejection decisions. Each build returned 50 drafts with supported claims, rejected 13, and recorded nine model abstentions. Four outputs changed whitespace. After whitespace normalization, every validated claim and its associated evidence matched across builds. This isolates validation from retrieval and generation, and provides no evidence of a strict-score improvement on these 73 submissions.

A development ticket replay exposed a different completeness problem. A reply offered general documentation, a guide conditional on learning about the customer's environment, and a follow-up call. The model combined the offers and conditions in one claim. QA rejected the combined claim. A prototype that copied a single offer sentence could omit eligibility limits stated in the following sentence, as an independent synthetic ticket demonstrated. That prototype was discarded.

### Two-ticket comparisons

In development, the parser mistook the infinitive in "failing to start" for a comparison boundary, dropped a capitalized product suffix at a clause boundary, and sent a presentation instruction to retrieval as another request. Two questions consequently searched both the manuals and the tickets. The corrected routing sends each to tickets alone, keeps the actual product names and preserves the instruction to distinguish the remedies. It also recognizes parallel requests of the form "for A and for B." An independent synthetic mixed request still refuses the credential part.

For an explicitly two-sided ticket comparison with default limits, one native search now returns a bounded pool of up to 12. The existing representative-selection function reserves evidence for each side using ticket subjects and customer descriptions. The model still receives at most the requested answer depth. Explicit search-depth overrides retain their original behavior. In a development comparison, issuing separate searches for each side preserved six of twelve reference ticket IDs, the same as the original search. Using representatives from a single pool preserved nine of twelve without an extra search.

The normal pipeline was then run through prompt construction on all eight two-ticket development questions using `82a6cad` and the repaired implementation. Source-bound excerpts in citable passages increased from 21 to 30. Complete required evidence groups increased from 6/16 to 10/16. Three questions had evidence for both required groups, compared with one before. Four improved and none lost a complete group. One question still had zero complete groups. Rankings can vary between live calls. These were development evidence measurements, without answer generation or a revised strict grade.

Ticket identity remains a separate difficulty. On one read-only search over 118 eligible development questions, 89 returned a known ticket in the first five. Six of these also included another ticket with an identical normalized title and different reply. None had identical normalized title and customer description. A local in-memory lexical index over the 16,000 retrieval tickets' subjects and customer issues recovered 68/118 at five. Combining it with native retrieval recovered 90/118, the same as native on that pass, and reduced first-place hits from 52 to 41. It was discarded.

Six context-enabled, provider-free HTTP/SSE control runs compared the previous and optimized reservation methods in alternating order, three fresh conversations per method. Median accepted-event time fell from 3.08 s to 2.36 s. The first workflow event fell from 5.06 s to 4.64 s, and stream completion from 7.17 s to 6.77 s. The first run had a cold-start delay (8.74 s to acceptance). The two-second event target remains unmet. Separate live provider diagnostics explicitly reported a daily token limit despite remaining request and short-window token capacity.

### Release check on `8f70a94`

The latest read-only stage check covered all 73 validation questions and stopped before generation. Sixty-nine reached prompt construction. Compared with the earlier release stage run, document excerpts reaching individual citable passages increased from 48/132 to 50/132, and complete document evidence groups from 8/37 to 9/37. Ticket excerpts stayed at 58/87 and complete ticket groups at 47/69. This cohort has no two-source questions. It cannot verify the development improvement on two-ticket comparisons.

On the document questions, the hybrid search returned 27/37 complete reference groups. Diversity selection retained 23, reranking retained 21, excerpt selection retained 17 and the assembled source text retained 16. Nine matched inside individual citable passages. A reference crossing a boundary can still be supported by multiple citations. These counts locate evidence losses and cannot score a generated answer.

The separate four-pair development experiment compared the current ticket answer schema with a schema that selects one historical reply before citing its passages. Both variants used identical source packets and the normal validator. Five of eight submissions received Groq HTTP 429 for the daily token allowance, despite observing the provider cooldowns. The three completed generations consumed 6,782 tokens. The current schema combined two replies on one case and the validator rejected the claim. The alternative produced one complete answer and one partial answer. No question received a successful generation from both variants. The experiment cannot establish a winner, and the alternative remains outside the application.

**Release remains on hold.** No new end-to-end strict score is established. The last measured score is 23/73. The two new synthetic comparison regressions passed, and the final selected backend suite passed all 403 tests. Thirteen integration tests were deselected and the preprocessing and legacy-cleanup modules were excluded. The standalone-app import test failed once during the first full gate, passed in isolation and passed on the full retry. A separate live Neon concurrency test passed. The outstanding checks need sufficient free-tier token capacity and independent semantic review. The product choice for genuinely conflicting ticket remedies is still open.

## Reproduction commands

Use `uv run python scripts/evaluate_golden.py` with `--archive data/golden_rag_dev_validation_334.zip`, `--split development` or `--split validation`, and a new `--output` file under `data/interim`. The default reads saved measurements. Add `--live` for read-only Qdrant measurements, `--live --pipeline` for stage tracing, or `--live --chat` for the live answering path. Use `--review --start 0 --count 3` on a saved chat run to compare a small page of answers with their references and citations.

Use `--chat` alone to summarize operational measurements from saved runs. A matching interrupted live run can continue with `--resume`. The runner checks the application fingerprint, provider configuration, prompt list and ordered completed IDs. Validation uses archive SHA-256 `3d2f3393fd38f5d300e84fa1a7cd70ff9183ea9eb2b16235f43498906d9a248c`. Local review traces are ignored by Git.

For semantic scoring, use `--grades` with a JSONL review containing the question ID, run ID, verdict, and a support judgment for every published claim and every individually rejected claim. Each list follows the order in the review worksheet. Whole-draft schema failures are reported separately. The scorer rejects missing validation submissions, duplicate grades, mismatched run IDs and incomplete claim audits. An equivalent citation can earn credit after checking its applicability. An unsupported technical addition makes a response incorrect even when other parts are useful.

## Eight-refusal diagnosis and two-ticket context gate

**Gate 1 failed. Release remains on hold.** The original rubric requires both historical replies and all of their required evidence to reach the prompt for each of eight development questions. The latest candidate delivered both sides on three. Generation changes and the 30-question Gate 2 run await a passing context gate.

### Why the eight original requests were refused

The eight historical requests had all reference groups present across their saved attempts. The diagnostic replay checked every original prompt hash and replayed nine recorded model outputs through the validator. All nine outputs declared an answer. One question had two attempts. Every attempt was rejected. The earlier claim reviews support the following distinctions.

| Rejection | Questions | What the recorded evidence shows |
| --- | ---: | --- |
| Mixed ticket attribution | 4 | In two cases a single relevant reply supported the requested fact despite an extra citation. In two cases the draft actually mixed facts from different tickets. |
| Entity or operation mismatch | 1 | The cited evidence identified the requested deployment. The draft provided a supported part. |
| Unsupported argument | 1 | The cited shell script contained the command under discussion. |
| Unsupported clause | 1 | Two passages in the same section supported the rejected explanation. |
| Invalid request-part coverage | 1 | The draft answered one part and failed to account for the remaining part. |

This explains the historical outcomes. Replaying a saved completion cannot measure how often a new Groq generation will produce the same draft. The opt-in local evaluation trace records each attempt, selected source identifiers, the PII-redacted draft before validation, generator abstention and explicit validator disposition. Historical document IDs are the original public chunk locators. New fully instrumented document runs can record full Qdrant IDs. No draft is sent to the browser.

### Where the two-ticket evidence disappears

Both candidate runs used eight read-only development queries through normal prompt assembly, with generation stopped at the prompt boundary. The evidence checks used source-bound quotes after retrieval. Neither the questions' reference ticket IDs nor their expected answers went into the search or the ranker.

| Build or variant | Questions with both sides | Complete evidence groups | Citable reference excerpts |
| --- | ---: | ---: | ---: |
| Previous build | 3/8 | 10/16 | 30 |
| Independent branch searches and reserved slots | 3/8 | 10/16 | 30 |
| Refined branch queries and metadata weighting | 3/8 | 10/16 | 31 |

| Development ID | Required groups found in the two top-20 pools | Groups selected | Groups delivered intact |
| --- | ---: | ---: | ---: |
| GOLD-T-0201 | 2 | 2 | 2 |
| GOLD-T-0202 | 2 | 2 | 2 |
| GOLD-T-0203 | 2 | 1 | 1 |
| GOLD-T-0204 | 1 | 1 | 1 |
| GOLD-T-0205 | 1 | 0 | 0 |
| GOLD-T-0206 | 1 | 1 | 1 |
| GOLD-T-0207 | 2 | 2 | 2 |
| GOLD-T-0208 | 2 | 1 | 1 |
| **Total** | **13/16** | **10/16** | **10/16** |

Three groups never reached the search pools. Selection discarded three more. Every selected group survived packing into a citable passage. Different variants succeeded on different questions. The extra excerpt did not increase the count of complete comparisons.

Ticket records contain one historical reply each. Branches retrieve up to 20 tickets apiece and reserve three distinct records per branch, subject to the caller's explicit limit and the shared prompt budget. Identity matching uses searchable subject and issue text because tickets lack a canonical product-entity field. A reserved slot can still hold the wrong historical case. The read-only diagnostic confirmed the expected records for the invoice and collaboration cases exist in the ticket collection.

Document experiments use the existing vector points as parent candidates and score approximately 300-token child windows before reranking. Neighbor expansion stays in the available parent and preserves the parent's citation. Complete fenced blocks and tables remain intact where boundaries exist. The current citation contract cannot represent an indivisible block over 600 characters as one quote. Older indexed text may already have lost its line breaks or ancestor headings. Breadcrumbs contain the available source, title and section. No collection was rebuilt.

To repeat the context gate on Windows, run from the repository root with the project environment configured:

```powershell
$env:PYTHONPATH = 'backend;scripts'
$caseArgs = 201..208 | ForEach-Object { '--case-id'; 'GOLD-T-{0:D4}' -f $_ }
uv run --no-sync python scripts/evaluate_golden.py --archive data/golden_rag_dev_validation_334.zip --split development --pipeline --live --output data/interim/eight-ticket-context-repeat.jsonl @caseArgs
```

The output path must be new. Local artifacts are `data/interim/eight-refusals-traced-replay.jsonl`, `data/interim/eight-refusals-live-before-context.jsonl`, and the two `data/interim/golden-334-compare-routing-gate1-*.jsonl` files. The frozen baseline and historical grades remain intact.

The supplemental fresh Groq run on the pre-context-change build completed four submissions. Two returned answers and two hit provider quota. The first answer omitted the documented target Deployment name. The other cited a different historical ticket from the one specified in the reference. Neither QA pass establishes a strict success. After the second quota response requested another 852 seconds, the supplemental run stopped. Four questions therefore have deterministic replays only. The temporary Neon conversation was removed after verifying it contained exactly those four evaluation runs. No overall fresh success rate is reported.

The backend regression command was `uv run --no-sync pytest -q -m 'not integration' --ignore=backend/tests/test_preprocessing.py --ignore=backend/tests/test_legacy_cleanup.py`. It passed 406 tests, deselected 13 integration tests and excluded the two protected-data modules. Ruff and mypy passed. The two context candidates remain local, unapproved for release.

## Ticket comparison and claim validation repairs

The eight development comparisons each require evidence from two particular historical tickets. The table counts a group only when the exact required evidence survives with the correct ticket ID. Finding another customer who described the same issue can produce a plausible answer and still miss the required ticket.

| Measure | Earlier trace | Repaired path |
| --- | ---: | ---: |
| Required evidence groups found by search | 13/16 | 14/16 |
| Required groups delivered to the generator | 10/16 | 11/16 |
| Comparisons with some required evidence delivered | 7/8 | 8/8 |
| Comparisons with both tickets' required evidence delivered | 3/8 | 3/8 |
| Previously refused questions with a verified answer or partial answer on replay | 0/8 | 5/8 |

Each supported question part now searches its own collection. Comparison branches carry the shared issue into both searches, reserve places in the result list and use the existing read budget for a targeted follow-up. The final eight comparisons used 24 read operations in total, ranging from two to four per question. The result for development case 0204 improved from one side to both, while 0207 fell from both to one. Of the five missing evidence groups, two were already absent from the search pools. Three reached the pool and fell out during selection. All eleven selected groups reached the prompt. A separate Jina trial on the saved candidates recovered 8/16 reference tickets in its per-branch top three. It was not adopted for ticket ranking.

The refusal replay reused nine original drafts from eight questions and their original model inputs. Two drafts now pass, three yield a partial answer and three questions still receive no verified answer. Three known mixed-customer drafts across two questions remain rejected. A third question about investment support remains unresolved. The repairs distinguish the customer who asked from the agent who replied, preserve demonstrably supported statements when a secondary claim fails, and flag ambiguous ticket identity when different cases fit the description but give different instructions.

A live invoice comparison demonstrated why the identity check matters. Several tickets described an overcharge, with different follow-up instructions. The model attributed one customer's instructions to the requested case. On the identical saved draft and inputs, the final validator removed that attribution and kept the supported reply about disputed invoice lines. A separate live document answer reproduced a completeness problem. It returned a supported shell loop but omitted documented workload configuration. Passing validation therefore still requires a separate completeness assessment for release.

The final context trace is `data/interim/eight-ticket-final-case-bound.jsonl`. The final same-draft replay is `data/interim/eight-refusals-final-case-bound.jsonl`. Fresh generation and same-draft replay are measured separately. These targeted checks do not establish an updated strict success rate on the original 30 questions or the frozen validation cohort.

The two completed live smoke requests used one Groq call each, consumed 2,421 and 2,820 tokens respectively, and took 13.54 and 12.50 seconds inside the workflow. First durable events arrived at 2.34 and 2.52 seconds, and first answer text at 20.95 and 19.90 seconds. Both requests completed before the final invoice ambiguity check was added. A subsequent live repeat of the invoice case hit provider quota after one HTTP attempt and returned no answer. It has no semantic score. Its trace is `data/interim/invoice-final-identity-live.jsonl`.

The backend pytest command above passed 411 tests, with 13 integration tests deselected, the same two protected-data modules excluded and one pytest-asyncio deprecation warning. Ruff and mypy passed. Frontend tests were outside the changed code. Files changed for this repair were `backend/app/agents/{graph,request_parts}.py`, `backend/app/generation/{grounding,requirements,service}.py`, `backend/tests/{test_orchestration,test_semantic_repairs}.py`, `scripts/evaluate_golden.py` and this report.

**Release decision remains on hold.** Both required replies reach the model for only three of eight comparisons. The live document answer also shows that verified statements can still leave out required details. Neither the targeted trace replay nor the automated tests establish end-to-end semantic acceptance.
