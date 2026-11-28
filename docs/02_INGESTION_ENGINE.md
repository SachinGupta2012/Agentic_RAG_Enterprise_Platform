# 02 — Ingestion Engine

## Status

Implemented. Routine preprocessing and validation do not contact Qdrant. Qdrant ingestion is a
separate, explicit command and must not be run without authorization.

## Purpose

The ingestion engine converts the public multilingual customer-support dataset into deterministic,
redacted, isolated retrieval, development, and evaluation splits. The notebook and command-line
interfaces call the same importable functions.

## Source

- Dataset: `tobiasbueck/multilingual-customer-support-tickets`
- License: CC BY 4.0
- Optional mirror: `miku1211/customer-support-tickets`
- Supported inputs: one local CSV, a ZIP containing exactly one CSV, or a pinned Hugging Face commit

An unpinned remote dataset revision is rejected.

## Entrypoints

| Entrypoint | Use |
| --- | --- |
| `support-preprocess` | Installed CLI from `app.preprocessing.cli:main` |
| `processor.py` | Compatibility wrapper around the same CLI |
| `commands.cmd` | Windows wrapper for `processor.py` |
| `notebooks/01_dataset_ingestion.ipynb` | Thin notebook interface; contains no independent pipeline logic |
| `scripts/validate_splits.py` | Offline validation of an existing export |
| `scripts/ingest_qdrant.py` | Explicit Qdrant ingestion command |

## Processing flow

```text
Acquire
  -> validate source and schema
  -> profile
  -> normalize and redact
  -> remove exact duplicates
  -> group near-duplicate issues
  -> group-aware split
  -> build bounded indexing text
  -> write Parquet and integrity metadata
```

Near-duplicate grouping uses stateless hashing features and batched cosine-radius queries. It does
not fit a vocabulary or IDF across future held-out records. Whole detected groups are placed in one
split only.

## Output contract

| File | Purpose |
| --- | --- |
| `tickets_retrieval.parquet` | Historical corpus eligible for Qdrant ingestion |
| `tickets_dev.parquet` | Development queries and tuning only |
| `tickets_eval.parquet` | Quarantined held-out evaluation split |
| `data_quality_report.json` | Cleaning, distribution, and duplicate statistics |
| `split_manifest.json` | Counts, configuration, and SHA-256 checksums |
| `split_isolation.json` | Checksum-bound hashed split membership and groups |

New runs use fresh directories under `data/preprocessing_runs/`. Existing datasets are never
overwritten.

## Internal ticket schema

| Field | Meaning |
| --- | --- |
| `ticket_id` | Deterministic generated UUID |
| `source_ticket_id` | Original dataset locator |
| `subject` | Normalized ticket subject |
| `customer_query` | Redacted customer issue |
| `agent_response` | Redacted historical response |
| `category`, `department`, `priority`, `language` | Normalized labels |
| `tags` | Deduplicated JSON list |
| `resolution_status` | Inferred from response presence; not proof of resolution quality |
| `created_at` | Null because the source has no reliable timestamp |
| `metadata` | Provenance, source row, source version, group, and split |

## Split policy

Default targets are 16,000 retrieval, 2,000 development, and 2,000 evaluation records. Exact target
sizes fail closed if group integrity makes them impossible.

The legacy export lacks the isolation sidecar required by current validation. A repaired export is
stored under `data/preprocessing_runs/legacy_clean_20261125/`. Use that directory for future offline
split validation. The existing Qdrant collection was intentionally left unchanged.

## Token-aware indexing

- Dense profile: `minilm-wordpiece-v2`.
- Dense input: subject plus issue, capped at 256 WordPiece tokens including special tokens.
- Sparse input: issue plus resolution, capped by the configured 2,048-token safety budget.
- One Qdrant point represents one ticket; the current pipeline does not create overlapping chunks.

The tokenizer asset is packaged at `backend/app/preprocessing/assets/minilm_tokenizer.json` so token
accounting does not require a runtime model download.

## Safe commands

Always start with a dry run:

```powershell
uv run --extra data --extra retrieval python processor.py `
  --input data/raw/tickets.csv `
  --dry-run
```

Create a new export:

```powershell
uv run --extra data --extra retrieval python processor.py `
  --input data/raw/tickets.csv `
  --output-dir data/preprocessing_runs/<new-run>
```

Validate it without reading the evaluation Parquet:

```powershell
uv run --extra data --extra retrieval python scripts/validate_splits.py `
  --processed-dir data/preprocessing_runs/<new-run>
```

Ingestion is intentionally separate:

```powershell
uv run --extra retrieval python scripts/ingest_qdrant.py --dry-run
```

Do not remove `--dry-run` unless ingestion has been explicitly authorized and the target collection,
manifest, and isolation metadata have been verified.

## Failure behavior

- Evaluation paths are rejected by preprocessing validation and ingestion.
- Missing source columns fail instead of producing partial records.
- Ambiguous ZIP inputs fail instead of selecting an arbitrary CSV.
- Existing output directories are never overwritten.
- Collection schema or vector-dimension mismatch fails before upsert.
- The evaluation split is never used to reconstruct missing legacy metadata.

## Verification

Relevant tests are in `test_preprocessing.py`, `test_legacy_cleanup.py`, and `test_ingestion.py`.
Routine tests use temporary data and mocked stores; live Qdrant contracts are opt-in.
