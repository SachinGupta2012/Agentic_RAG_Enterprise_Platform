# 11 — Evaluation Pipeline

Current milestone: Phase 4 is provisionally closed. The latest recorded validation passed 327
tests with 6 expected integration skips, plus lint, formatting, typing, notebook and whitespace
checks. `targeted_repairs_v4b` completed 10/10 generation/judging executions; semantic acceptance
is not implied. Q038, Q045, Q048 and Q052 remain open limitations. Existing commands below are
reference procedures, not authorization for another evaluation cycle. See
[Phase 5/6 planning](12_QUALITY_AND_PERSISTENCE_PLAN.md).

## Status

The evaluation pipeline is implemented as explicit offline scripts. It is separate from the runtime
API and agent graph. Some commands contact Qdrant or an LLM provider; those commands must be selected
deliberately.

## Safety rules

1. Use the development split, never the held-out evaluation split.
2. Never ingest or modify Qdrant during evaluation.
3. Freeze queries, candidates, rubrics, provider/model, and prompt version before judging.
4. Persist responses before semantic review.
5. Preserve failures and uncertain requests; do not convert them into relevance grade zero.
6. Run a bounded pilot before a larger provider job.
7. Treat all ticket text as untrusted content.

## Artifact locations

| Location | Contents |
| --- | --- |
| `data/eval/` | Git-ignored offline evaluation inputs, outputs, reports, locks, and recovery state |
| `backend/tests/fixtures/` | Committed synthetic regression and calibration cases |
| `docs/phase4_authoritative_*.json*` | Frozen Phase 4 human-review packet and decisions |

Evaluation scripts create new timestamped run directories and do not overwrite previous reports.

## Document semantic evaluation

The versioned document benchmark is separate from ticket evaluation and never reads the protected
ticket evaluation split. Its offline CLI preserves the current runtime architecture until a
challenger passes both retrieval and generated-answer gates.

Prepare the 75-query draft without external calls:

```powershell
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py prepare
```

After the project owner reviews the questions, expected sources, answerability, and rubrics, freeze
the draft. This flag approves only the query draft; it does not authorize external calls:

```powershell
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py `
  freeze --approve-query-draft
```

The remaining stages are resumable:

```powershell
# Explicit read-only Qdrant/Jina/Valkey evaluation
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py retrieve --live

# Explicit cold/warm latency benchmark on the same stratified queries
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py latency --live

# Offline blinded relevance packet and scoring
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py review

# Local-only primary review interface (opens at http://127.0.0.1:8765)
uv run python scripts/review_documents.py --review primary

# Run separately for an independent reviewer, optionally on another local port
uv run python scripts/review_documents.py --review secondary --port 8766

# Prepare and review only candidates explicitly flagged in ambiguous_cases.json
uv run python scripts/review_documents.py --prepare-targeted
uv run python scripts/review_documents.py --review targeted --port 8765
uv run python scripts/review_documents.py --finalize-targeted
uv run python scripts/review_documents.py --correct-project-owner-provenance

uv run --extra documents --extra retrieval python scripts/evaluate_documents.py score

# Explicit paired Groq generation, followed by offline final reporting
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py answers --live
uv run --extra documents --extra retrieval python scripts/evaluate_documents.py report
```

Read-only retrieval failures remain visible and block scoring. After reviewing them, retry only
failed query/variant pairs with `retrieve --live --retry-failures`; successful results are not
repeated or double-counted.

The six retrieval variants are dense, sparse, hybrid RRF, hybrid plus MMR, hybrid plus Jina, and
the frozen hybrid plus MMR plus Jina baseline. Each contributes its top 10 to a deduplicated,
variant/rank/score-blinded human pool. The primary reviewer labels all candidates; a second reviewer
labels a stratified 15-query overlap. Weighted Cohen's kappa must be at least 0.70 before scoring.
The local review interface binds only to `127.0.0.1`, saves each judgment atomically, resumes at the
first unfinished row, and enforces one reviewer identity per worksheet. It is an offline evaluation
tool and is not mounted in the production API.

The targeted audit command deduplicates the candidate IDs in `ambiguous_cases.json`, preserves their
source worksheet order, and clears prior reviewer, relevance, and reason fields. Previous decisions
are stored separately in `relevance_review_targeted_key.jsonl`; the browser interface never returns
that comparison key. Preparation refuses to overwrite an existing targeted audit.
Finalization verifies the frozen input hashes and immutable worksheet fields, compares the completed
human recheck with the hidden prior decisions, and writes `relevance_review_primary_validated.jsonl`
plus `targeted_review_comparison.json`. The provenance-correction command records the confirmed full
project-owner human review, distinguishes the targeted second human pass, and refreshes affected
hashes without changing relevance labels.

The score report includes nDCG@5, pooled Recall@10, Precision@5, MRR, latency, deterministic paired
bootstrap intervals, and the frozen quality-balanced winner rule. A qualifying challenger is then
compared with the baseline on 40 blinded Groq answer pairs, including mixed, no-answer, and unsafe
controls. Raw artifacts stay under ignored `data/semantic_evaluation/v1/`; aggregate documentation
must retain their hashes and evaluation caveats.

## Retrieval evaluation flow

### Baseline answer evaluation after retaining the retriever

Run `uv run --extra documents --extra retrieval python -m scripts.evaluate_baseline_answers --live`.
Use `--limit 3` for a pilot, then omit it to resume the frozen 40-query subset. This invokes
Groq for document answering and advisory judging, reusing saved retrieval results. The paired
challenger workflow remains separate. Artifacts live in `baseline_generation/` under the evaluation
root: configuration fingerprints, append-only answer/judge runs, aggregate report, and a human
review packet containing flagged answers and five passing examples. Never edit the frozen inputs
between resumes. The report identifies this as document-service evaluation, excluding live
orchestration and routing. Judge scores use the generator's configured Groq model and require human
verification; error-attribution categories are hypotheses, not established root causes.

The fixed judge rubric covers faithfulness, relevance, completeness, citation support, and
abstention, with grades 0–2. Automatic acceptance requires all five grades to equal 2 and valid
citation references. This is a per-answer screening rule, not a production release certificate.

```text
development split
  -> deterministic query sample
  -> dense/sparse/hybrid candidate pool
  -> LLM relevance qrels
  -> human verification worksheet
  -> ranking metrics
  -> latency benchmark
```

### 1. Build development queries

```powershell
uv run python scripts/build_dev_queries.py --limit 150
```

This verifies the development split against its manifest, normalizes query text, removes duplicate
questions, samples deterministically, and assigns stable query IDs.

### 2. Build a candidate pool

This command performs read-only live Qdrant searches:

```powershell
uv run python scripts/build_candidate_pool.py --depth 10
```

Candidates from dense, sparse, and hybrid modes are merged by ticket ID while retaining mode/rank
provenance.

### 3. Generate qrels

Start with a bounded pilot:

```powershell
uv run python scripts/generate_qrels.py --queries-limit 10 --max-pairs 60
```

Only after inspecting failures, quota behavior, and output validity should a larger job be started.
The judge returns relevance grades 0, 1, or 2 in a strict schema.

### 4. Prepare human verification

```powershell
uv run python scripts/verify_qrels_sample.py --size 20
```

The worksheet preserves LLM labels and provides separate blank human fields. Existing human labels
for the same pair are preserved on regeneration.

### 5. Compute metrics

```powershell
uv run python scripts/evaluate_retrieval.py --modes dense,sparse,hybrid --top-k 10
```

Reports include input hashes, judgment coverage, excluded failures, no-relevant-document counts, and
pooled-relevance limitations.

### 6. Measure latency

```powershell
uv run python scripts/benchmark_latency.py --warmup 5 --repeats 30
```

Use the same query set for all modes. Client latency includes network and Qdrant Cloud inference.

## Approved pilot reproduction

The stopped full evaluation produced a complete 23-query subset. Reproduce its frozen offline report
without new retrieval or LLM calls:

```powershell
uv run python scripts/evaluate_pilot.py
```

Do not present this prefix subset as a randomized independent benchmark.

## Generation evaluation

Use cached pilot context to validate provider output without Qdrant access:

```powershell
uv run python scripts/evaluate_generation.py `
  --providers groq `
  --real-queries 3 `
  --pilot-dir data/eval/pilot_23_20261123T090130651464Z
```

This remains a bounded provider and grounding check. It is not a representative semantic benchmark.

## Grounding diagnostics

| Script | Purpose |
| --- | --- |
| `scripts/evaluate_grounding.py` | Original bounded grounding sample |
| `scripts/investigate_abstentions.py` | Diagnose whether refused contexts contained usable evidence |
| `scripts/evaluate_corrected_grounding.py` | Frozen instruction-rubric pilot and controls |

These scripts may make provider or read-only retrieval calls depending on their arguments and
configuration. Review their bounds before execution.

## Phase 4 validation

### Synthetic graph cases

```powershell
uv run python scripts/validate_phase4_cases.py
```

This validates bounded graph behavior against prepared cases. It must not be interpreted as broad
semantic accuracy.

### Live smoke

```powershell
uv run python scripts/validate_phase4_live_smoke.py --run
```

`--run` explicitly authorizes the script's bounded read-only Qdrant and configured-provider calls.
Do not run it as a routine unit test.

### Authoritative review summary

```powershell
uv run python scripts/summarize_phase4_authoritative_review.py `
  --input docs/phase4_authoritative_review.jsonl `
  --decisions docs/phase4_authoritative_decisions.json
```

The checked-in decisions produce a complete summary with no contradictory labels.

## Recovery behavior

Long qrels runs use:

- a single-writer lock;
- an input/configuration resume sidecar;
- a pending-request marker for uncertain in-flight calls;
- append-and-sync persistence;
- bounded retry and quota cooldown handling;
- a stop marker for controlled shutdown.

Never remove a lock without checking the recorded process. An uncertain provider request is not
automatically resent because remote completion may have occurred.

## Quality gates

### Re-evaluating document answer fixes

Keep the original `baseline_generation` directory immutable. Run a challenger against the
same frozen queries and cached retrieval in a separate output directory:

```powershell
uv run --extra documents --extra retrieval python -m scripts.evaluate_baseline_answers `
  --live --output-name targeted_repairs_v4b `
  --query-ids doc-q0019 doc-q0038 doc-q0045 doc-q0048 doc-q0049 `
    doc-q0052 doc-q0053 doc-q0054 doc-q0055 doc-q0056
```

This calls Groq for generation and advisory judging; it does not query Qdrant or Jina or
ingest documents. Resume with the same command. Completed judgments are skipped, and
saved answers are reused when only judging remains. Configuration fingerprints prevent
mixing different implementations in one output directory.

Omit `--query-ids` for the entire frozen cohort in a new output directory. The explicit
subset is validated against that cohort and frozen into its own manifest. Reference answers
are evaluation targets only; the generator receives the question and cached retrieval.

The v4 document prompt asks for supported partial answers, request-part coverage, precise
terminology, and evidence from the correct source/example. The server adds existing
credential-refusal notices and evidence-gap notices. A bad quotation invalidates its claim;
other verified claims can survive. The model selects server-assigned literal passage IDs,
avoiding quotation-copy errors. Legacy quote payloads still normalize whitespace on both
sides without accepting approximate quotations. Malformed payloads and invalid coverage
fail closed. Explicit named examples can restrict supporting sources when a two-word
filename phrase matches the requested example; explicit comparisons retain multiple sources.
This scope check is conservative and heuristic, not general semantic entailment verification.
For Groq GPT-OSS models, document generation and advisory judging opt into strict JSON-schema
decoding. All object properties are required and additional properties are forbidden; runtime
validation remains in place. Other provider contracts retain their existing JSON mode. Schema
bytes count toward token admission, and retry hints wait until enough reservations expire to
satisfy both token and request limits. There are no extra generation or retrieval calls.

A narrow runtime check also rejects atomicity, exactly-once, duplicate-free and guarantee
assertions when the selected evidence does not positively state the corresponding property.
It preserves other verified claims and records the rejection reason. This is a lexical guard
against unsupported reliability promises, not a substitute for semantic citation review.
Strict decoding prevents malformed shapes; it does not establish factual correctness.
Simple selection-role claims also require the named subject and a selection action in the
same cited evidence sentence; a component list alone is insufficient. This check is lexical
and may reject paraphrases. For command/status questions, explicit output-field definitions
in an already-cited section can be appended verbatim within the existing passage-size bound.
This supplies documented details without extra model calls or benchmark-specific answers.
Quote presence is not proof of semantic entailment: citation accuracy still requires review.

Each challenger row includes an opt-in `generation_trace`: the exact constructed context,
omitted citation IDs, PII-redacted completion, and validation diagnostics. These local review
artifacts contain document content and are not part of the public response contract. Use
them to distinguish candidate retrieval gaps, context-budget omissions, and rejected claims.
Existing baseline rows lack completion traces. Original context can be reconstructed from
frozen inputs only when its SHA-256 matches the recorded response hash; this establishes
delivered evidence but does not establish why an unrecorded completion failed validation.

The completed personal human review covers 26 selected baseline cases (flagged cases plus
pass samples), not an unbiased estimate of all-query accuracy. Preserve original human
verdicts separately from subsequent diagnostic findings. The exact-context audit matches
all 40 baseline hashes and shows previously omitted evidence for Q003, Q045, and Q050.
The project owner reconsidered all three against that context and approved incorrect-abstention
verdicts; each original decision remains in the worksheet's `review_history` field.
Advisory judge scores do not
replace human decisions. OCR, embedding changes, reingestion, and retrieval architecture
changes are outside this targeted generation repair.

After changing evaluation code or fixtures:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
git diff --check
```

Live Qdrant integration tests remain disabled unless `RUN_QDRANT_INTEGRATION=1` is explicitly set.
