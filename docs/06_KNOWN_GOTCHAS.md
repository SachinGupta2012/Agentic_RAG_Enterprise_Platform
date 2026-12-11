# 06 — Known Gotchas

## Status

This document lists failure modes and assumptions that are easy to miss during development.

Phase 4 is provisionally closed with known semantic limitations: Q038 lacks dedicated scheduler
evidence; Q045 still over-abstains despite available evidence; Q048 misses testing evidence and
useful partial guidance; Q052 omits Job details coverage. The 10/10 targeted execution result is
not a 10/10 semantic pass. See [the Phase 5/6 plan](12_QUALITY_AND_PERSISTENCE_PLAN.md).

## Environment and commands

### Use `uv`

The repository is managed by `uv`. Use `uv sync` and `uv run`; do not install project dependencies
with bare `pip`. If `uv` is not on `PATH`, fix the local tool installation before changing project
dependency declarations.

### Windows examples are PowerShell

Commands in this documentation use PowerShell line continuation with a backtick. Do not copy them
unchanged into Bash.

### Optional LangGraph import

The base retrieval/generation API can start without the orchestration extra. The orchestration route
is opt-in and requires the compatible LangGraph dependency.

## Data safety

### Never read the evaluation Parquet during routine work

`tickets_eval.parquet` is quarantined. Routine validation uses manifest IDs and isolation metadata,
not the held-out file. Never ingest it, select prompts from it, or use it to repair metadata.

### `data/processed` is the legacy export

The original split has no isolation sidecar. Validation correctly fails closed. Use
`data/preprocessing_runs/legacy_clean_20261125/` for subsequent offline split validation.

### Data folders are ignored

Datasets and local evaluation outputs are intentionally git-ignored. A clean checkout does not
contain the working corpus. Preserve required artifacts outside Git before replacing a machine.

### Dry-run does not authorize ingestion

Preprocessing and ingestion are separate operations. Removing `--dry-run` from
`scripts/ingest_qdrant.py` can write to the configured collection and requires explicit approval.
The same rule applies to `scripts/ingest_documents.py --write`.

## Retrieval

### Dense dimensions must match

The configured dense vector size, model, and vector names must match the existing Qdrant collection.
A mismatch returns a readiness failure; do not recreate or overwrite the collection automatically.

### Dense and sparse text are intentionally asymmetric

Dense input emphasizes subject and customer issue. Sparse input can include the historical
resolution. Evaluation comparisons must account for this difference.

### Retrieval evaluation is pooled

Reported recall is relative to judged pooled candidates, not absolute recall across all 16,000
tickets. Unjudged corpus documents are not known negatives.

### Document chunks and dense inputs have different bounds

Document chunks are 800 tokens by default, while the existing MiniLM dense profile accepts a
bounded 256-token representation. The dense representation deterministically includes title,
section, and head/middle/tail coverage instead of only the beginning. BM25 and answering retain the
full bounded chunk. Increasing the dense cap without changing the model profile does not add useful
embedding context; semantic benefit still requires a frozen relevance benchmark.

### Document reranking is an external boundary

Document search sends the query and bounded candidate text to the configured Jina endpoint. Missing
credentials or reranker failure returns an unavailable response; there is no silent ranking
fallback. Successful reranks are cached process-locally for five minutes and, when `VALKEY_URL` is
configured, in a fail-open shared cache containing only hashed keys and result indices/scores. Safe
502/503/504 failures receive at most one retry. Review data-processing terms and model licensing
before production use.

### PDF parsing is not OCR

`pypdf` extracts an existing text layer. Scanned/image-only PDFs need a separately approved OCR
stage. DOCX tables, PPTX tables, and speaker notes are extracted; embedded images and complex object
semantics remain excluded. The PDF parser falls back to `pdfplumber`, but neither parser performs
OCR. Use `--allow-partial` only after reviewing every reported skip.

## Generation

### No provider fallback

Provider selection is explicit. A missing key or disabled provider fails instead of silently
switching providers, models, or privacy boundaries.

### Timeouts are not blindly retried

An LLM timeout may have completed remotely. The provider layer avoids automatic uncertain resends.
Do not add node-level retries around the adapter because that amplifies calls and quota usage.

### A citation is not semantic proof

QA validates source identity and exact quotation. It does not prove that every model inference is
correct or that the historical resolution applies universally.

## Orchestration

### Clarification parts do not block supported parts

A mixed request proceeds when at least one supported part exists. Non-supported parts are removed
before retrieval/generation and receive deterministic notices in the final answer.

### Investigation is not an open-ended agent

It has one bounded recovery episode. Adding retries or model calls requires updating shared budgets
and termination tests.

### Knowledge does not publish

Post-graph knowledge output is an unreviewed proposal with `publication_allowed=false`. No current
code persists or inserts it into Qdrant.

### `semantic_quality_verified` remains false

The authoritative review calibrates expected behavior but does not turn structural QA into an
independent semantic judge.

## Observability and security

### A cloud dashboard is empty

The default exporter writes to the terminal. Cloud delivery requires collector mode and a running Collector with both destinations configured. Metrics export on a 30-second interval. Grafana receives a 10% trace sample by default. Check a missing run in Langfuse using its public trace ID. See [Tracing and observability](04_TRACING_AND_OBSERVABILITY.md).

### Authentication variables are placeholders

JWT-related variables do not mean authentication or tenant isolation is implemented. This project
currently has an explicit single-user deployment scope. Add a real identity source and tenant
policy before any multi-user or public deployment.

### Multiple workers have separate local quotas

Generation budgets are process-local. Multiple API workers do not coordinate local rate limits;
provider quotas remain authoritative.

## Testing

### Six integration tests are intentionally skipped

Live Qdrant contracts require `RUN_QDRANT_INTEGRATION=1`. Do not enable them casually because they
contact the configured external service.

### Historical artifacts are not current quality gates

Dated reports under `data/eval/` document specific runs. The current source is verified by Ruff,
mypy, pytest, and explicit live validation—not by the presence of an old report file.

### Avoid changing test labels after observing output

Evaluation rubrics and authoritative classifications must be frozen before assessing model output.
Preserve disagreements rather than rewriting provisional labels.
