# 11 — Evaluation Pipeline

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

The score report includes nDCG@5, pooled Recall@10, Precision@5, MRR, latency, deterministic paired
bootstrap intervals, and the frozen quality-balanced winner rule. A qualifying challenger is then
compared with the baseline on 40 blinded Groq answer pairs, including mixed, no-answer, and unsafe
controls. Raw artifacts stay under ignored `data/semantic_evaluation/v1/`; aggregate documentation
must retain their hashes and evaluation caveats.

## Retrieval evaluation flow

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

After changing evaluation code or fixtures:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
git diff --check
```

Live Qdrant integration tests remain disabled unless `RUN_QDRANT_INTEGRATION=1` is explicitly set.
