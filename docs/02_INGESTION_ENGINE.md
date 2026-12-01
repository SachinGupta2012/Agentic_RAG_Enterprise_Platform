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
| `scripts/ingest_documents.py` | Multi-format document parse/chunk validation and explicit ingestion |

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

## Multi-format documents

Document ingestion is isolated from ticket ingestion. It recursively discovers supported files in
`data/noisy_data/` and `data/true_data/`, rejects symlinks and paths outside those roots, and routes
by extension:

| Extension | Parser | Position metadata |
| --- | --- | --- |
| `.pdf` | `pypdf` | Page number |
| `.html` | Beautiful Soup | Heading-derived section |
| `.txt` | UTF-8/Windows text loader | File section |
| `.docx` | `python-docx` | Heading-derived section |
| `.pptx` | `python-pptx` | Slide number and title |

Each section is split deterministically into 800-token chunks with 100-token overlap. A stable
UUID5 chunk ID is derived from source identity, source hash, section position, and chunk position.
Payloads retain source, title, section, position, dataset type, content hash, token range, and
redacted chunk text. Dense input is capped at 256 WordPiece tokens to match the existing MiniLM
profile; the complete bounded chunk is available to BM25 and answering.

The current collection is `support_documents_v2`, with the existing 384-dimensional
`sentence-transformers/all-minilm-l6-v2` dense model and `qdrant/bm25` sparse model. A write replaces
one source safely: new deterministic points are upserted before stale points for that source are
deleted. Version 2 records the improved title/section/head/middle/tail dense representation while
preserving the full chunk for BM25 and answering. The ticket collection and retained v1 document
collection are never recreated or modified.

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

Validate every local document without creating a Qdrant client:

```powershell
uv run --extra documents --extra retrieval python scripts/ingest_documents.py --dry-run
```

`--write` is deliberately mutually exclusive with `--dry-run`. Use it only after explicit
authorization, review of the dry-run report, and confirmation of the target collection.
By default, any unreadable or no-text source fails before Qdrant is contacted. After reviewing the
reported filenames, `--allow-partial` explicitly accepts those skips for either mode; the ingestion
report records them.

Do not remove `--dry-run` unless ingestion has been explicitly authorized and the target collection,
manifest, and isolation metadata have been verified.

## Failure behavior

- Evaluation paths are rejected by preprocessing validation and ingestion.
- Missing source columns fail instead of producing partial records.
- Ambiguous ZIP inputs fail instead of selecting an arbitrary CSV.
- Existing output directories are never overwritten.
- Collection schema or vector-dimension mismatch fails before upsert.
- The evaluation split is never used to reconstruct missing legacy metadata.
- Unsupported, oversized, empty, encrypted, or malformed documents fail explicitly.
- Image-only PDFs produce no usable text; OCR is outside the current parser.

## Verification

Relevant tests are in `test_preprocessing.py`, `test_legacy_cleanup.py`, and `test_ingestion.py`.
Routine tests use temporary data and mocked stores; live Qdrant contracts are opt-in. Document
tests are in `backend/tests/test_documents.py` and exercise all five parser routes, deterministic
chunking, safe replacement ordering, diversified/reranked retrieval, citations, abstention, and API
compatibility without contacting Qdrant or an LLM provider.

The authorized live ingestion discovered 64 files, parsed 63 files into 3,076 chunks, and explicitly
skipped one image-only PDF with no extractable text. The parsed formats were 46 PDF, 5 HTML, 5 TXT,
4 DOCX, and 3 PPTX. All 3,076 chunks were upserted to `support_documents_v2`; the ingestion report
is written to the ignored local `data/document_ingestion_report.json` artifact.
