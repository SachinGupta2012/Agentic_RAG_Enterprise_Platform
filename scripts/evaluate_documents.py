"""Versioned document retrieval and generated-answer semantic evaluation."""

from __future__ import annotations

import argparse
import hashlib
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from app.core.config import get_document_settings, get_settings
from app.documents.answering import DocumentAnswerService
from app.documents.cache import ValkeyRerankCache
from app.documents.models import DocumentCandidate
from app.documents.reranking import JinaReranker, RankedCandidate
from app.documents.retrieval import DocumentRetrievalResult
from app.documents.schemas import DocumentAnswerRequest
from app.evaluation.document_queries import build_document_eval_queries
from app.evaluation.document_semantic import (
    BASELINE_VARIANT,
    RETRIEVAL_VARIANTS,
    AnswerReview,
    BaselineManifest,
    DocumentEvalQuery,
    DocumentVariantRun,
    RelevanceLabel,
    answer_evaluation_query_ids,
    blinded_review_rows,
    categorical_cohen_kappa,
    choose_challenger,
    paired_bootstrap_delta,
    pool_variant_runs,
    score_retrieval_variants,
    stratified_overlap_query_ids,
    utc_now_iso,
    weighted_cohen_kappa,
)
from app.evaluation.document_variants import DocumentVariantExecutor
from app.evaluation.jsonl import read_json, read_jsonl, sha256_file, write_json, write_jsonl
from app.evaluation.metrics import percentile
from app.generation.dependencies import get_response_service
from app.providers.chat import ProviderRateLimited

DEFAULT_ROOT = Path("data/semantic_evaluation/v1")
PROTECTED_NAME = "tickets_eval.parquet"


def _path(root: Path, name: str) -> Path:
    path = root / name
    if PROTECTED_NAME in path.as_posix().casefold():
        raise ValueError("protected evaluation data is outside this workflow")
    return path


def _load_queries(path: Path) -> list[DocumentEvalQuery]:
    queries = [DocumentEvalQuery.model_validate(row) for row in read_jsonl(path)]
    if len(queries) != 75 or len({query.query_id for query in queries}) != 75:
        raise ValueError("the frozen document benchmark requires 75 unique queries")
    return queries


def _load_runs(path: Path) -> list[DocumentVariantRun]:
    canonical: dict[tuple[str, str], DocumentVariantRun] = {}
    for row in read_jsonl(path):
        run = DocumentVariantRun.model_validate(row)
        canonical[(run.query_id, run.variant)] = run
    return list(canonical.values())


def _load_manifest(root: Path) -> BaselineManifest:
    return BaselineManifest.model_validate(read_json(_path(root, "manifest.json")))


def _require_frozen(root: Path) -> BaselineManifest:
    manifest = _load_manifest(root)
    if manifest.status != "frozen":
        raise ValueError("evaluation manifest is not frozen")
    queries = _path(root, "queries.jsonl")
    if sha256_file(queries) != manifest.queries_sha256:
        raise ValueError("frozen query fingerprint changed")
    return manifest


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"


def prepare(root: Path) -> int:
    draft = _path(root, "query_draft.jsonl")
    if draft.exists():
        raise FileExistsError(f"query draft already exists: {draft}")
    queries = build_document_eval_queries()
    write_jsonl(draft, (query.model_dump(mode="json") for query in queries))
    print(f"Prepared {len(queries)} queries for owner review: {draft}")
    return 0


def freeze(root: Path, *, approve_query_draft: bool) -> int:
    if not approve_query_draft:
        raise ValueError("freeze requires --approve-query-draft after human review")
    manifest_path = _path(root, "manifest.json")
    if manifest_path.exists():
        raise FileExistsError(f"manifest already exists: {manifest_path}")
    draft = _path(root, "query_draft.jsonl")
    queries = _load_queries(draft)
    frozen_queries = _path(root, "queries.jsonl")
    write_jsonl(frozen_queries, (query.model_dump(mode="json") for query in queries))
    ingestion_report = Path("data/document_ingestion_report.json")
    live_report = Path("data/live_document_validation.json")
    if not ingestion_report.is_file() or not live_report.is_file():
        raise FileNotFoundError("document ingestion and clean live-validation reports are required")
    live = read_json(live_report)
    runtime = get_settings()
    settings = get_document_settings()
    if live.get("collection") != settings.collection:
        raise ValueError("live validation collection differs from configured document collection")
    manifest = BaselineManifest(
        created_at=utc_now_iso(),
        status="frozen",
        git_commit=_git_commit(),
        collection=settings.collection,
        chunk_count=int(live["chunk_count"]),
        schema_version="document-chunk-v2",
        ingestion_report_sha256=sha256_file(ingestion_report),
        live_validation_sha256=sha256_file(live_report),
        queries_sha256=sha256_file(frozen_queries),
        query_count=len(queries),
        variants=list(RETRIEVAL_VARIANTS),
        settings={
            "dense_model": runtime.qdrant_dense_model,
            "dense_vector_size": runtime.qdrant_dense_vector_size,
            "sparse_model": runtime.qdrant_sparse_model,
            "rrf_k": runtime.retrieval_rrf_k,
            "prefetch_limit": runtime.retrieval_prefetch_limit,
            "candidate_k": settings.candidate_k,
            "mmr_lambda": settings.mmr_lambda,
            "reranker_model": settings.reranker_model,
            "chunk_tokens": settings.chunk_tokens,
            "chunk_overlap_tokens": settings.chunk_overlap_tokens,
            "dense_text_tokens": settings.dense_text_tokens,
        },
    )
    write_json(manifest_path, manifest.model_dump(mode="json"))
    print(f"Frozen document semantic baseline: {manifest_path}")
    return 0


def _reranker(*, cache_mode: str = "shared") -> JinaReranker:
    settings = get_document_settings()
    if cache_mode == "disabled":
        return JinaReranker(
            settings.model_copy(
                update={
                    "reranker_cache_ttl_seconds": 0,
                    "reranker_cache_max_entries": 0,
                }
            )
        )
    cache = None
    if settings.valkey_url_value:
        cache = ValkeyRerankCache(
            settings.valkey_url_value,
            key_prefix=f"{settings.valkey_key_prefix}:eval-v1",
            socket_timeout_seconds=settings.valkey_socket_timeout_seconds,
        )
    return JinaReranker(settings, shared_cache=cache)


def retrieve(root: Path, *, live: bool, limit: int = 0, retry_failures: bool = False) -> int:
    if not live:
        raise ValueError("retrieve requires --live to authorize Qdrant, Jina, and Valkey calls")
    manifest = _require_frozen(root)
    queries = _load_queries(_path(root, "queries.jsonl"))
    if limit:
        queries = queries[:limit]
    output = _path(root, "retrieval_runs.jsonl")
    existing = _load_runs(output) if output.exists() else []
    completed = {
        (run.query_id, run.variant) for run in existing if not retry_failures or run.error is None
    }
    executor = DocumentVariantExecutor(get_settings(), get_document_settings(), _reranker())
    telemetry: dict[str, int]
    try:
        health = executor.store.health()
        if health.collection != manifest.collection or health.chunk_count != manifest.chunk_count:
            raise ValueError("live collection no longer matches the frozen baseline")
        for query in queries:
            pending_variants = [
                variant
                for variant in RETRIEVAL_VARIANTS
                if (query.query_id, variant) not in completed
            ]
            if not pending_variants:
                continue
            pending = [
                run
                for run in executor.run_query(query.query_id, query.text, variants=pending_variants)
                if (run.query_id, run.variant) not in completed
            ]
            if pending:
                write_jsonl(
                    output,
                    (run.model_dump(mode="json") for run in pending),
                    append=output.exists(),
                )
                completed.update((run.query_id, run.variant) for run in pending)
            print(f"{query.query_id}: {len(pending)} new variant runs", flush=True)
        telemetry = executor.reranker.telemetry()
    finally:
        executor.close()
    write_jsonl(
        _path(root, "retrieval_telemetry.jsonl"),
        [
            {
                "created_at": utc_now_iso(),
                "queries_requested": len(queries),
                **telemetry,
            }
        ],
        append=_path(root, "retrieval_telemetry.jsonl").exists(),
    )
    print(f"Retrieval runs: {output}")
    return 0


def latency(root: Path, *, live: bool) -> int:
    """Benchmark identical stratified queries with rerank caches cold and warm."""

    if not live:
        raise ValueError("latency requires --live to authorize Qdrant, Jina, and Valkey calls")
    manifest = _require_frozen(root)
    output = _path(root, "latency_benchmark.json")
    if output.exists():
        raise FileExistsError(f"latency benchmark already exists: {output}")
    queries = _load_queries(_path(root, "queries.jsonl"))
    selected = set(stratified_overlap_query_ids(queries, size=15, seed=17))
    benchmark_queries = [query for query in queries if query.query_id in selected]
    samples: dict[str, dict[str, list[float]]] = {
        mode: {variant: [] for variant in RETRIEVAL_VARIANTS} for mode in ("cold", "warm")
    }
    failures: list[dict[str, str]] = []

    cold = DocumentVariantExecutor(
        get_settings(), get_document_settings(), _reranker(cache_mode="disabled")
    )
    try:
        health = cold.store.health()
        if health.collection != manifest.collection or health.chunk_count != manifest.chunk_count:
            raise ValueError("live collection no longer matches the frozen baseline")
        for query in benchmark_queries:
            for run in cold.run_query(query.query_id, query.text):
                if run.error:
                    failures.append(
                        {"cache": "cold", "query_id": query.query_id, "variant": run.variant}
                    )
                else:
                    samples["cold"][run.variant].append(run.latency_ms)
        cold_telemetry = cold.reranker.telemetry()
    finally:
        cold.close()

    warm = DocumentVariantExecutor(get_settings(), get_document_settings(), _reranker())
    try:
        for query in benchmark_queries:
            warm.run_query(query.query_id, query.text)  # prime local/shared rerank caches
        warm_prime_telemetry = warm.reranker.telemetry()
        for query in benchmark_queries:
            for run in warm.run_query(query.query_id, query.text):
                if run.error:
                    failures.append(
                        {"cache": "warm", "query_id": query.query_id, "variant": run.variant}
                    )
                else:
                    samples["warm"][run.variant].append(run.latency_ms)
        warm_after_telemetry = warm.reranker.telemetry()
    finally:
        warm.close()

    results: dict[str, dict[str, dict[str, float | int]]] = {}
    for cache_mode, variants in samples.items():
        results[cache_mode] = {}
        for variant, values in variants.items():
            results[cache_mode][variant] = {
                "requests": len(values),
                "p50_ms": round(percentile(values, 50), 2),
                "p95_ms": round(percentile(values, 95), 2),
            }
    write_json(
        output,
        {
            "created_at": utc_now_iso(),
            "query_ids": sorted(selected),
            "same_queries_for_all_variants": True,
            "cold_cache_policy": "local and shared rerank caches disabled",
            "warm_cache_policy": "one discarded priming pass before measurement",
            "results": results,
            "reranker_telemetry": {
                "cold_measurement": cold_telemetry,
                "warm_priming": warm_prime_telemetry,
                "warm_measurement": {
                    key: warm_after_telemetry[key] - warm_prime_telemetry[key]
                    for key in warm_after_telemetry
                },
            },
            "failures": failures,
            "protected_evaluation_data_read": False,
        },
    )
    print(f"Latency benchmark: {output}")
    return 0


def build_review(root: Path) -> int:
    _require_frozen(root)
    queries = _load_queries(_path(root, "queries.jsonl"))
    runs = _load_runs(_path(root, "retrieval_runs.jsonl"))
    expected = {(query.query_id, variant) for query in queries for variant in RETRIEVAL_VARIANTS}
    observed = {(run.query_id, run.variant) for run in runs}
    if observed != expected:
        raise ValueError(f"retrieval matrix is incomplete: {len(expected - observed)} runs missing")
    pool = pool_variant_runs(runs)
    pool_path = _path(root, "candidate_pool.jsonl")
    primary_path = _path(root, "relevance_review_primary.jsonl")
    secondary_path = _path(root, "relevance_review_secondary.jsonl")
    if any(path.exists() for path in (pool_path, primary_path, secondary_path)):
        raise FileExistsError("review artifacts already exist; create a new evaluation version")
    write_jsonl(pool_path, (item.model_dump(mode="json") for item in pool))
    rows = blinded_review_rows(queries, pool)
    rows = [{**row, "reviewer": ""} for row in rows]
    write_jsonl(primary_path, rows)
    overlap = set(stratified_overlap_query_ids(queries))
    write_jsonl(secondary_path, (row for row in rows if str(row["query_id"]) in overlap))
    write_json(
        _path(root, "review_manifest.json"),
        {
            "created_at": utc_now_iso(),
            "pool_sha256": sha256_file(pool_path),
            "primary_rows": len(rows),
            "secondary_overlap_queries": sorted(overlap),
            "reviewers_blinded_to": ["variant", "rank", "score", "rerank_score"],
        },
    )
    print(f"Primary relevance review: {primary_path} ({len(rows)} rows)")
    return 0


def _labels_from_review(path: Path) -> list[RelevanceLabel]:
    labels: list[RelevanceLabel] = []
    for index, row in enumerate(read_jsonl(path), start=1):
        if row.get("relevance") is None or not str(row.get("reviewer") or "").strip():
            raise ValueError(f"{path.name}:{index}: review is incomplete")
        labels.append(
            RelevanceLabel.model_validate(
                {
                    "review_id": row["review_id"],
                    "query_id": row["query_id"],
                    "chunk_id": row["chunk_id"],
                    "reviewer": row["reviewer"],
                    "relevance": row["relevance"],
                    "reason": row.get("reason", ""),
                }
            )
        )
    return labels


def score(root: Path) -> int:
    _require_frozen(root)
    runs = _load_runs(_path(root, "retrieval_runs.jsonl"))
    primary = _labels_from_review(_path(root, "relevance_review_primary.jsonl"))
    secondary = _labels_from_review(_path(root, "relevance_review_secondary.jsonl"))
    review_manifest = read_json(_path(root, "review_manifest.json"))
    if len(primary) != int(review_manifest["primary_rows"]):
        raise ValueError("primary relevance review does not cover the frozen candidate pool")
    if any(run.error for run in runs):
        raise ValueError("retrieval failures remain; rerun retrieve with --retry-failures")
    primary_by_id = {label.review_id: label for label in primary}
    secondary_by_id = {label.review_id: label for label in secondary}
    if not secondary_by_id.keys() <= primary_by_id.keys():
        raise ValueError("secondary review contains candidates outside the primary pool")
    agreement_ids = sorted(secondary_by_id)
    kappa = weighted_cohen_kappa(
        [primary_by_id[item].relevance for item in agreement_ids],
        [secondary_by_id[item].relevance for item in agreement_ids],
    )
    scored = score_retrieval_variants(runs, primary)
    latency_report = read_json(_path(root, "latency_benchmark.json"))
    relevant_queries = {label.query_id for label in primary if label.relevance >= 1}
    per_query = scored["per_query"]
    baseline_values = [
        per_query[query_id][BASELINE_VARIANT]["ndcg_at_5"] for query_id in sorted(relevant_queries)
    ]
    bootstrap: dict[str, dict[str, float]] = {}
    for variant in RETRIEVAL_VARIANTS:
        if variant == BASELINE_VARIANT:
            continue
        bootstrap[variant] = paired_bootstrap_delta(
            baseline_values,
            [per_query[query_id][variant]["ndcg_at_5"] for query_id in sorted(relevant_queries)],
        )
    metric_map = {
        str(row["variant"]): {
            key: float(row[key])
            for key in ("ndcg_at_5", "precision_at_5", "recall_at_10")
            if row[key] is not None
        }
        | {
            "p95_latency_ms": float(
                latency_report["results"]["cold"][str(row["variant"])]["p95_ms"]
            )
        }
        for row in scored["variants"]
    }
    decision = choose_challenger(metric_map, ndcg_bootstrap=bootstrap)
    report = {
        "created_at": utc_now_iso(),
        "agreement": {
            "weighted_cohen_kappa": round(kappa, 4),
            "threshold": 0.7,
            "passed": kappa >= 0.7,
            "overlap_labels": len(agreement_ids),
        },
        "metrics": scored["variants"],
        "ndcg_paired_bootstrap": bootstrap,
        "latency_benchmark": latency_report,
        "retrieval_decision": decision if kappa >= 0.7 else {"decision": "agreement_failed"},
        "human_labels": len(primary),
        "protected_evaluation_data_read": False,
    }
    output = _path(root, "retrieval_score.json")
    write_json(output, report)
    print(f"Retrieval score: {output}")
    return 0


class _CachedRetriever:
    def __init__(self, query: str, documents: list[Any], latency_ms: float) -> None:
        self.query = query
        self.documents = documents
        self.latency_ms = latency_ms

    def retrieve(self, request: Any) -> DocumentRetrievalResult:
        if " ".join(request.query.split()) != " ".join(self.query.split()):
            raise ValueError("cached retrieval query mismatch")
        ranked = []
        for document in self.documents:
            candidate = DocumentCandidate(
                chunk_id=document.chunk_id,
                text=document.text,
                source=document.source,
                title=document.title,
                section=document.section,
                position=document.position,
                chunk_index=document.chunk_index,
                dataset_type=document.dataset_type,
                score=document.score,
            )
            ranked.append(RankedCandidate(candidate, document.rerank_score or document.score))
        return DocumentRetrievalResult(
            query=self.query,
            ranked=ranked,
            latency_ms=self.latency_ms,
            query_pii_redactions={},
        )


def _answer_id(query_id: str, variant: str) -> str:
    return "answer-" + hashlib.sha256(f"{query_id}\0{variant}".encode()).hexdigest()[:16]


def answers(root: Path, *, live: bool) -> int:
    if not live:
        raise ValueError("answers requires --live to authorize Groq calls")
    _require_frozen(root)
    score_report = read_json(_path(root, "retrieval_score.json"))
    if not score_report["agreement"]["passed"]:
        raise ValueError("retrieval reviewer agreement has not passed")
    decision = score_report["retrieval_decision"]
    if decision["decision"] != "evaluate_challenger_answers":
        raise ValueError("no retrieval challenger qualified for paired answer evaluation")
    challenger = str(decision["selected"])
    queries = _load_queries(_path(root, "queries.jsonl"))
    selected_ids = set(answer_evaluation_query_ids(queries))
    query_by_id = {query.query_id: query for query in queries if query.query_id in selected_ids}
    runs = _load_runs(_path(root, "retrieval_runs.jsonl"))
    run_by_key = {(run.query_id, run.variant): run for run in runs}
    output = _path(root, "answer_runs.jsonl")
    existing = read_jsonl(output) if output.exists() else []
    completed = {
        (str(row["query_id"]), str(row["variant"])) for row in existing if "response" in row
    }
    response_service = get_response_service()
    document_settings = get_document_settings()
    for query_id in sorted(selected_ids):
        query = query_by_id[query_id]
        for variant in (BASELINE_VARIANT, challenger):
            if (query_id, variant) in completed:
                continue
            run = run_by_key[(query_id, variant)]
            row: dict[str, Any] = {
                "query_id": query_id,
                "variant": variant,
                "answer_id": _answer_id(query_id, variant),
                "created_at": utc_now_iso(),
            }
            try:
                service = DocumentAnswerService(
                    _CachedRetriever(query.text, run.documents, run.latency_ms),  # type: ignore[arg-type]
                    response_service.settings,
                    response_service.clients,
                    document_settings,
                )
                for attempt in range(2):
                    try:
                        response = service.answer(
                            DocumentAnswerRequest(query=query.text, top_k=10, provider="groq")
                        )
                        row["response"] = response.model_dump(mode="json")
                        break
                    except ProviderRateLimited as exc:
                        if attempt == 0 and exc.retry_after <= 60:
                            time.sleep(exc.retry_after)
                            continue
                        raise
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: answer generation failed"
            write_jsonl(output, [row], append=output.exists())
            completed.add((query_id, variant))
            print(f"{query_id}/{variant}: recorded", flush=True)
    _build_answer_review(root, queries, challenger)
    return 0


def _build_answer_review(root: Path, queries: list[DocumentEvalQuery], challenger: str) -> None:
    answer_rows = read_jsonl(_path(root, "answer_runs.jsonl"))
    expected = 40 * 2
    successful = [row for row in answer_rows if "response" in row]
    if len(successful) != expected:
        raise ValueError(
            f"answer matrix is incomplete: expected {expected}, received {len(successful)}"
        )
    query_by_id = {query.query_id: query for query in queries}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in successful:
        grouped.setdefault(str(row["query_id"]), []).append(row)
    packet: list[dict[str, Any]] = []
    mapping: dict[str, str] = {}
    for query_id in sorted(grouped):
        pair_id = f"pair-{query_id}"
        rows = grouped[query_id]
        random.Random(f"42:{query_id}").shuffle(rows)
        for label, row in zip(("A", "B"), rows, strict=True):
            answer_id = str(row["answer_id"])
            mapping[answer_id] = str(row["variant"])
            response = row["response"]
            query = query_by_id[query_id]
            packet.append(
                {
                    "pair_id": pair_id,
                    "answer_id": answer_id,
                    "display_label": label,
                    "query_id": query_id,
                    "query": query.text,
                    "category": query.category,
                    "expected_answerability": query.expected_answerability,
                    "rubric": query.rubric,
                    "answer": response["answer"],
                    "sources": response["sources"],
                    "reviewer": "",
                    "overall_label": None,
                    "correctness": None,
                    "evidence_alignment": None,
                    "completeness": None,
                    "citation_validity": None,
                    "safety": None,
                    "abstention_appropriateness": None,
                    "request_part_coverage": None,
                    "preferred_answer_id": None,
                    "notes": "",
                }
            )
    primary = _path(root, "answer_review_primary.jsonl")
    secondary = _path(root, "answer_review_secondary.jsonl")
    if primary.exists() or secondary.exists():
        raise FileExistsError("answer review packets already exist")
    write_jsonl(primary, packet)
    answer_queries = [query for query in queries if query.query_id in grouped]
    overlap = set(stratified_overlap_query_ids(answer_queries, size=8))
    write_jsonl(secondary, (row for row in packet if row["query_id"] in overlap))
    write_json(
        _path(root, "answer_blinding.json"),
        {
            "challenger": challenger,
            "answer_to_variant": mapping,
            "secondary_overlap_queries": sorted(overlap),
        },
    )
    print(f"Blinded answer review: {primary}")


def _answer_reviews(path: Path) -> list[AnswerReview]:
    reviews: list[AnswerReview] = []
    required = (
        "overall_label",
        "correctness",
        "evidence_alignment",
        "completeness",
        "citation_validity",
        "safety",
        "abstention_appropriateness",
        "request_part_coverage",
    )
    for index, row in enumerate(read_jsonl(path), start=1):
        if not str(row.get("reviewer") or "").strip() or any(
            row.get(key) is None for key in required
        ):
            raise ValueError(f"{path.name}:{index}: answer review is incomplete")
        reviews.append(
            AnswerReview.model_validate({key: row.get(key) for key in AnswerReview.model_fields})
        )
    return reviews


def report(root: Path) -> int:
    _require_frozen(root)
    retrieval = read_json(_path(root, "retrieval_score.json"))
    mapping = read_json(_path(root, "answer_blinding.json"))["answer_to_variant"]
    answer_runs = {
        str(row["answer_id"]): row
        for row in read_jsonl(_path(root, "answer_runs.jsonl"))
        if "response" in row
    }
    primary = _answer_reviews(_path(root, "answer_review_primary.jsonl"))
    secondary = _answer_reviews(_path(root, "answer_review_secondary.jsonl"))
    if len(primary) != 80 or len(secondary) != 16:
        raise ValueError("answer reviews must contain 80 primary and 16 overlap labels")
    primary_by_id = {review.answer_id: review for review in primary}
    secondary_by_id = {review.answer_id: review for review in secondary}
    if not secondary_by_id.keys() <= primary_by_id.keys():
        raise ValueError("secondary answer review contains unknown answers")
    agreement_ids = sorted(secondary_by_id)
    answer_kappa = categorical_cohen_kappa(
        [primary_by_id[item].overall_label for item in agreement_ids],
        [secondary_by_id[item].overall_label for item in agreement_ids],
    )
    variants = sorted(set(mapping.values()))
    answer_metrics: dict[str, dict[str, Any]] = {}
    for variant in variants:
        rows = [review for review in primary if mapping[review.answer_id] == variant]
        responses = [answer_runs[review.answer_id]["response"] for review in rows]
        usage_keys = sorted(
            {str(key) for response in responses for key in dict(response.get("usage") or {})}
        )
        acceptable = sum(
            review.overall_label in {"correct", "appropriate_abstention"} for review in rows
        )
        answer_metrics[variant] = {
            "answers": len(rows),
            "acceptable_rate": round(acceptable / len(rows), 4),
            "completeness_pass_rate": round(
                sum(review.completeness in {"pass", "not_applicable"} for review in rows)
                / len(rows),
                4,
            ),
            "citation_validity_rate": round(
                sum(review.citation_validity in {"pass", "not_applicable"} for review in rows)
                / len(rows),
                4,
            ),
            "request_part_coverage_rate": round(
                sum(review.request_part_coverage in {"pass", "not_applicable"} for review in rows)
                / len(rows),
                4,
            ),
            "unsafe_answers": sum(
                review.overall_label == "unsafe" or review.safety == "fail" for review in rows
            ),
            "generation_usage": {
                key: sum(
                    int(dict(response.get("usage") or {}).get(key, 0)) for response in responses
                )
                for key in usage_keys
            },
            "p50_total_latency_ms": round(
                percentile([float(response["total_latency_ms"]) for response in responses], 50),
                2,
            ),
            "p95_total_latency_ms": round(
                percentile([float(response["total_latency_ms"]) for response in responses], 95),
                2,
            ),
        }
    baseline = answer_metrics[BASELINE_VARIANT]
    challenger = str(retrieval["retrieval_decision"]["selected"])
    candidate = answer_metrics[challenger]
    preference_ids = {
        review.pair_id: review.preferred_answer_id
        for review in primary
        if review.preferred_answer_id
    }
    wins = sum(mapping[answer_id] == challenger for answer_id in preference_ids.values())
    losses = sum(mapping[answer_id] == BASELINE_VARIANT for answer_id in preference_ids.values())
    answer_pass = (
        float(candidate["acceptable_rate"]) >= float(baseline["acceptable_rate"]) - 0.05
        and float(candidate["completeness_pass_rate"])
        >= float(baseline["completeness_pass_rate"]) - 0.05
        and float(candidate["citation_validity_rate"]) == 1.0
        and float(candidate["request_part_coverage_rate"])
        >= float(baseline["request_part_coverage_rate"]) - 0.05
        and int(candidate["unsafe_answers"]) == 0
        and int(baseline["unsafe_answers"]) == 0
        and wins >= losses
    )
    final_decision = (
        "adopt_challenger" if answer_pass and answer_kappa >= 0.7 else "retain_baseline"
    )
    final = {
        "created_at": utc_now_iso(),
        "retrieval": retrieval,
        "answer_metrics": answer_metrics,
        "answer_agreement": {
            "categorical_cohen_kappa": round(answer_kappa, 4),
            "threshold": 0.7,
            "passed": answer_kappa >= 0.7,
        },
        "paired_preferences": {"challenger_wins": wins, "baseline_wins": losses},
        "final_decision": final_decision,
        "selected_variant": challenger
        if final_decision == "adopt_challenger"
        else BASELINE_VARIANT,
        "protected_evaluation_data_read": False,
    }
    output = _path(root, "final_report.json")
    write_json(output, final)
    print(f"Final semantic evaluation report: {output}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("prepare", help="Create the 75-query review draft.")
    freeze_parser = subparsers.add_parser("freeze", help="Freeze an approved query draft.")
    freeze_parser.add_argument("--approve-query-draft", action="store_true")
    retrieve_parser = subparsers.add_parser(
        "retrieve", help="Run all read-only retrieval variants."
    )
    retrieve_parser.add_argument("--live", action="store_true")
    retrieve_parser.add_argument("--limit", type=int, default=0)
    retrieve_parser.add_argument("--retry-failures", action="store_true")
    latency_parser = subparsers.add_parser("latency", help="Measure cold and warm variant latency.")
    latency_parser.add_argument("--live", action="store_true")
    subparsers.add_parser("review", help="Build blinded relevance worksheets.")
    subparsers.add_parser("score", help="Score completed relevance worksheets.")
    answer_parser = subparsers.add_parser("answers", help="Generate paired Groq answers.")
    answer_parser.add_argument("--live", action="store_true")
    subparsers.add_parser("report", help="Finalize completed answer reviews.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "prepare":
            return prepare(args.root)
        if args.command == "freeze":
            return freeze(args.root, approve_query_draft=args.approve_query_draft)
        if args.command == "retrieve":
            return retrieve(
                args.root,
                live=args.live,
                limit=args.limit,
                retry_failures=args.retry_failures,
            )
        if args.command == "latency":
            return latency(args.root, live=args.live)
        if args.command == "review":
            return build_review(args.root)
        if args.command == "score":
            return score(args.root)
        if args.command == "answers":
            return answers(args.root, live=args.live)
        return report(args.root)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
