"""Parse and ingest multi-format files into the separate Qdrant document collection.

Dry-run validation never creates a Qdrant client:
    uv run --extra documents --extra retrieval python scripts/ingest_documents.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import get_document_settings, get_settings
from app.documents.chunking import chunk_document
from app.documents.models import DatasetType, DocumentChunk
from app.documents.parsing import DocumentParseError, discover_documents, parse_document
from app.documents.store import QdrantDocumentStore


@dataclass(frozen=True)
class PreparationResult:
    chunks: list[DocumentChunk]
    formats: Counter[str]
    datasets: Counter[str]
    errors: tuple[str, ...]


def configure_parser_logging() -> None:
    """Keep recoverable third-party parser diagnostics from flooding dry-run output."""

    logging.getLogger("pypdf").setLevel(logging.ERROR)
    logging.getLogger("fontTools").setLevel(logging.ERROR)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Parse and chunk without Qdrant I/O.")
    mode.add_argument("--write", action="store_true", help="Write to the configured collection.")
    parser.add_argument("--noisy-root", type=Path)
    parser.add_argument("--true-root", type=Path)
    parser.add_argument("--collection")
    parser.add_argument("--limit-files", type=int)
    parser.add_argument("--batch-size", type=int)
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Explicitly skip unreadable/no-text files after reporting them.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("data/document_ingestion_report.json"),
        help="Metadata-only report written after a real ingestion.",
    )
    return parser.parse_args(argv)


def prepare_chunks(
    roots: dict[DatasetType, Path], *, limit_files: int | None = None
) -> PreparationResult:
    settings = get_document_settings()
    discovered = discover_documents(roots)
    if limit_files is not None:
        if limit_files < 1:
            raise DocumentParseError("--limit-files must be positive")
        discovered = discovered[:limit_files]
    if not discovered:
        raise DocumentParseError("No supported documents were found")

    chunks: list[DocumentChunk] = []
    formats: Counter[str] = Counter()
    datasets: Counter[str] = Counter()
    errors: list[str] = []
    for path, dataset_type, root in discovered:
        try:
            parsed = parse_document(
                path,
                dataset_type,
                root,
                max_file_bytes=settings.max_file_bytes,
            )
            source_chunks = chunk_document(
                parsed,
                chunk_tokens=settings.chunk_tokens,
                overlap_tokens=settings.chunk_overlap_tokens,
                dense_text_tokens=settings.dense_text_tokens,
            )
            if not source_chunks:
                raise DocumentParseError(f"No chunks were produced: {path.name}")
            chunks.extend(source_chunks)
            formats[parsed.extension] += 1
            datasets[parsed.dataset_type] += 1
        except DocumentParseError as exc:
            errors.append(f"{dataset_type}/{path.name}: {exc}")
    return PreparationResult(chunks, formats, datasets, tuple(errors))


def main(argv: list[str] | None = None) -> int:
    configure_parser_logging()
    args = parse_args(argv)
    runtime_settings = get_settings()
    document_settings = get_document_settings()
    roots: dict[DatasetType, Path] = {
        "noisy_data": args.noisy_root or document_settings.noisy_root,
        "true_data": args.true_root or document_settings.true_root,
    }
    if args.collection:
        document_settings = document_settings.model_copy(update={"collection": args.collection})
    if document_settings.collection == runtime_settings.qdrant_collection:
        print("Document collection must not reuse the ticket collection.", file=sys.stderr)
        return 1

    try:
        prepared = prepare_chunks(roots, limit_files=args.limit_files)
    except DocumentParseError as exc:
        print(f"Document ingestion validation failed: {exc}", file=sys.stderr)
        return 1

    chunks = prepared.chunks
    formats = prepared.formats
    datasets = prepared.datasets
    source_ids = {chunk.source_id for chunk in chunks}
    print(f"Prepared {len(chunks)} chunks from {len(source_ids)} files.")
    print(f"Formats: {json.dumps(dict(sorted(formats.items())))}")
    print(f"Datasets: {json.dumps(dict(sorted(datasets.items())))}")
    print(
        f"Chunk profile: {document_settings.chunk_tokens} tokens with "
        f"{document_settings.chunk_overlap_tokens} overlap; dense input capped at "
        f"{document_settings.dense_text_tokens} tokens."
    )
    if prepared.errors:
        print(f"Skipped {len(prepared.errors)} unreadable/no-text document(s):", file=sys.stderr)
        for error in prepared.errors:
            print(f"- {error}", file=sys.stderr)
        if not args.allow_partial:
            print("Re-run with --allow-partial to accept these explicit skips.", file=sys.stderr)
            return 1
    if args.dry_run:
        print("Dry run complete; no Qdrant connection or write was made.")
        return 0

    batch_size = args.batch_size or runtime_settings.retrieval_batch_size
    if batch_size < 1:
        print("--batch-size must be positive", file=sys.stderr)
        return 1
    store = QdrantDocumentStore(runtime_settings, document_settings)
    started = time.perf_counter()
    try:
        store.ensure_collection()
        by_source: dict[str, list[DocumentChunk]] = {}
        for chunk in chunks:
            by_source.setdefault(chunk.source_id, []).append(chunk)
        written = sum(
            store.replace_source_chunks(source_chunks, batch_size=batch_size)
            for source_chunks in by_source.values()
        )
        count = store.health().chunk_count
    except Exception as exc:
        print(f"Document ingestion failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    finally:
        store.close()

    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "collection": document_settings.collection,
        "dense_model": runtime_settings.qdrant_dense_model,
        "dense_vector_size": runtime_settings.qdrant_dense_vector_size,
        "sparse_model": runtime_settings.qdrant_sparse_model,
        "chunk_tokens": document_settings.chunk_tokens,
        "chunk_overlap_tokens": document_settings.chunk_overlap_tokens,
        "dense_text_tokens": document_settings.dense_text_tokens,
        "source_files": len(source_ids),
        "skipped_files": len(prepared.errors),
        "skipped_sources": list(prepared.errors),
        "chunks_upserted": written,
        "collection_chunk_count": count,
        "formats": dict(sorted(formats.items())),
        "datasets": dict(sorted(datasets.items())),
        "upsert_strategy": "deterministic chunk IDs; upsert new source version then delete stale IDs",
        "duration_seconds": round(time.perf_counter() - started, 3),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Upserted {written} chunks; collection now contains {count} chunks.")
    print(f"Report: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
