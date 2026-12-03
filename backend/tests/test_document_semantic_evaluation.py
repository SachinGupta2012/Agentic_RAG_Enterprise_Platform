"""Document retrieval and answer semantic-evaluation contracts."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.evaluate_documents import (
    _load_runs,
    answers,
    build_review,
    prepare,
    retrieve,
    score,
)

from app.core.config import DocumentSettings, Settings
from app.documents.reranking import RankedCandidate
from app.documents.store import QdrantDocumentStore
from app.evaluation.document_queries import EXPECTED_CATEGORY_COUNTS, build_document_eval_queries
from app.evaluation.document_semantic import (
    BASELINE_VARIANT,
    RETRIEVAL_VARIANTS,
    BaselineManifest,
    DocumentVariantRun,
    RelevanceLabel,
    RetrievedDocument,
    answer_evaluation_query_ids,
    blinded_review_rows,
    categorical_cohen_kappa,
    choose_challenger,
    paired_bootstrap_delta,
    pool_variant_runs,
    score_retrieval_variants,
    stratified_overlap_query_ids,
    weighted_cohen_kappa,
)
from app.evaluation.document_variants import DocumentVariantExecutor
from app.evaluation.jsonl import read_json, read_jsonl, sha256_file, write_json, write_jsonl


def document(chunk_id: str, score: float = 0.8) -> RetrievedDocument:
    return RetrievedDocument(
        chunk_id=chunk_id,
        score=score,
        source="true_data/source.txt",
        title="Source",
        section="Section",
        position=1,
        chunk_index=1,
        dataset_type="true_data",
        text=f"Evidence for {chunk_id}",
    )


def run(query_id: str, variant: str, ids: tuple[str, ...]) -> DocumentVariantRun:
    return DocumentVariantRun(
        query_id=query_id,
        variant=variant,
        documents=[document(item) for item in ids],
        latency_ms=10,
    )


def label(query_id: str, chunk_id: str, relevance: int) -> RelevanceLabel:
    return RelevanceLabel(
        review_id=f"{query_id}-{chunk_id}",
        query_id=query_id,
        chunk_id=chunk_id,
        reviewer="owner",
        relevance=relevance,
    )


def test_query_draft_has_frozen_composition_and_answer_subset() -> None:
    queries = build_document_eval_queries()

    assert len(queries) == 75
    assert Counter(query.category for query in queries) == EXPECTED_CATEGORY_COUNTS
    assert len(answer_evaluation_query_ids(queries)) == 40
    overlap = stratified_overlap_query_ids(queries)
    assert len(overlap) == 15
    assert len(set(overlap)) == 15
    diagnostics = {query.query_id for query in queries if query.diagnostic_only}
    assert diagnostics == {
        "doc-q0011",
        "doc-q0012",
        "doc-q0016",
        "doc-q0030",
        "doc-q0040",
    }
    assert all(
        query.expected_answerability == "abstain"
        for query in queries
        if query.query_id in diagnostics
    )


def test_pool_deduplicates_candidates_and_blinds_provenance() -> None:
    queries = build_document_eval_queries()[:1]
    runs = [
        run(queries[0].query_id, "dense", ("a", "b")),
        run(queries[0].query_id, "sparse", ("b", "c")),
    ]

    pool = pool_variant_runs(runs)
    rows = blinded_review_rows(queries, pool)

    assert len(pool) == 3
    shared = next(item for item in pool if item.document.chunk_id == "b")
    assert {(item.variant, item.rank) for item in shared.provenance} == {
        ("dense", 2),
        ("sparse", 1),
    }
    assert all("variant" not in row and "rank" not in row and "score" not in row for row in rows)
    assert rows == blinded_review_rows(queries, pool)


def test_reviewer_agreement_and_bootstrap_are_deterministic() -> None:
    assert weighted_cohen_kappa([0, 1, 2], [0, 1, 2]) == pytest.approx(1)
    assert categorical_cohen_kappa(["a", "b", "a"], ["a", "b", "a"]) == pytest.approx(1)
    first = paired_bootstrap_delta([0.2, 0.4, 0.6], [0.3, 0.5, 0.7], iterations=500)
    second = paired_bootstrap_delta([0.2, 0.4, 0.6], [0.3, 0.5, 0.7], iterations=500)
    assert first == second
    assert first["mean_delta"] == pytest.approx(0.1)


def test_scoring_and_winner_rule_retain_or_advance_challenger() -> None:
    runs = []
    for variant in (
        "dense",
        "sparse",
        "hybrid_rrf",
        "hybrid_rrf_mmr",
        "hybrid_rrf_jina",
        BASELINE_VARIANT,
    ):
        runs.append(run("q1", variant, ("good", "bad")))
    scored = score_retrieval_variants(runs, [label("q1", "good", 2), label("q1", "bad", 0)])
    assert len(scored["variants"]) == 6
    metrics = {
        BASELINE_VARIANT: {
            "ndcg_at_5": 0.70,
            "recall_at_10": 0.80,
            "precision_at_5": 0.60,
            "p95_latency_ms": 1000,
        },
        "hybrid_rrf": {
            "ndcg_at_5": 0.74,
            "recall_at_10": 0.80,
            "precision_at_5": 0.60,
            "p95_latency_ms": 900,
        },
    }
    decision = choose_challenger(
        metrics,
        ndcg_bootstrap={"hybrid_rrf": {"ci95_low": 0.01, "ci95_high": 0.07}},
    )
    assert decision["selected"] == "hybrid_rrf"
    assert decision["decision"] == "evaluate_challenger_answers"


class FakeClient:
    def __init__(self) -> None:
        self.calls = 0

    def query_points(self, **_: object) -> SimpleNamespace:
        self.calls += 1
        points = []
        for index in range(12):
            points.append(
                SimpleNamespace(
                    id=f"chunk-{index}",
                    score=1 - index / 100,
                    payload={
                        "schema_version": "document-chunk-v2",
                        "dataset_type": "true_data",
                        "text": f"document evidence {index}",
                        "source": "true_data/source.txt",
                        "title": "Source",
                        "section": f"Section {index}",
                        "position": index + 1,
                        "chunk_index": index + 1,
                    },
                )
            )
        return SimpleNamespace(points=points)

    def close(self) -> None:
        return None


class FakeReranker:
    def __init__(self) -> None:
        self.calls = 0

    def rerank(self, query: str, candidates: object, *, top_n: int) -> list[RankedCandidate]:
        self.calls += 1
        values = list(candidates)  # type: ignore[arg-type]
        return [RankedCandidate(item, item.score) for item in values[:top_n]]


def test_variant_executor_shares_base_retrieval_calls() -> None:
    runtime = Settings(qdrant_collection="tickets")
    settings = DocumentSettings(collection="documents")
    client = FakeClient()
    store = QdrantDocumentStore(runtime, settings, client=client)  # type: ignore[arg-type]
    reranker = FakeReranker()
    executor = DocumentVariantExecutor(runtime, settings, reranker, store=store)  # type: ignore[arg-type]

    runs = executor.run_query("doc-q0001", "What is the answer?")

    assert client.calls == 3
    assert reranker.calls == 2
    assert len(runs) == 6
    assert all(len(item.documents) == 10 for item in runs)

    client.calls = 0
    reranker.calls = 0
    retry = executor.run_query("doc-q0001", "What is the answer?", variants=["hybrid_rrf_mmr_jina"])
    assert client.calls == 1
    assert reranker.calls == 1
    assert [item.variant for item in retry] == ["hybrid_rrf_mmr_jina"]
    assert executor.run_query("doc-q0001", "What is the answer?", variants=[]) == []
    assert client.calls == 1
    assert reranker.calls == 1


def test_prepare_writes_75_query_draft_and_live_stages_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "semantic"
    assert prepare(root) == 0
    assert len(read_jsonl(root / "query_draft.jsonl")) == 75
    with pytest.raises(ValueError, match="requires --live"):
        retrieve(root, live=False)
    with pytest.raises(ValueError, match="requires --live"):
        answers(root, live=False)


def test_load_runs_keeps_latest_attempt_per_query_and_variant(tmp_path: Path) -> None:
    path = tmp_path / "runs.jsonl"
    failed = run("q1", "dense", ())
    failed = failed.model_copy(update={"error": "temporary failure"})
    successful = run("q1", "dense", ("a",))
    write_jsonl(
        path,
        [failed.model_dump(mode="json"), successful.model_dump(mode="json")],
    )

    loaded = _load_runs(path)

    assert len(loaded) == 1
    assert loaded[0].error is None
    assert loaded[0].documents[0].chunk_id == "a"


def test_offline_review_and_scoring_pipeline(tmp_path: Path) -> None:
    root = tmp_path / "semantic"
    queries = build_document_eval_queries()
    queries_path = root / "queries.jsonl"
    write_jsonl(queries_path, (query.model_dump(mode="json") for query in queries))
    manifest = BaselineManifest(
        created_at="2026-01-01T00:00:00+00:00",
        status="frozen",
        git_commit="test",
        collection="documents",
        chunk_count=75,
        schema_version="document-chunk-v2",
        ingestion_report_sha256="a" * 64,
        live_validation_sha256="b" * 64,
        queries_sha256=sha256_file(queries_path),
        query_count=75,
        variants=list(RETRIEVAL_VARIANTS),
        settings={},
    )
    write_json(root / "manifest.json", manifest.model_dump(mode="json"))
    runs = [
        run(query.query_id, variant, (f"{query.query_id}-good",))
        for query in queries
        for variant in RETRIEVAL_VARIANTS
    ]
    write_jsonl(root / "retrieval_runs.jsonl", (item.model_dump(mode="json") for item in runs))

    assert build_review(root) == 0
    for name, reviewer in (
        ("relevance_review_primary.jsonl", "primary"),
        ("relevance_review_secondary.jsonl", "secondary"),
    ):
        rows = read_jsonl(root / name)
        write_jsonl(
            root / name,
            ({**row, "reviewer": reviewer, "relevance": 2} for row in rows),
        )
    latency_results = {
        cache: {
            variant: {"requests": 15, "p50_ms": 80.0, "p95_ms": 100.0}
            for variant in RETRIEVAL_VARIANTS
        }
        for cache in ("cold", "warm")
    }
    write_json(
        root / "latency_benchmark.json",
        {"results": latency_results, "failures": [], "protected_evaluation_data_read": False},
    )

    assert score(root) == 0
    report = read_json(root / "retrieval_score.json")
    assert report["agreement"]["weighted_cohen_kappa"] == 1
    assert report["retrieval_decision"]["decision"] == "retain_baseline"
