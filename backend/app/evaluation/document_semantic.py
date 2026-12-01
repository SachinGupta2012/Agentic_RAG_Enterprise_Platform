"""Schemas and deterministic analysis for the document semantic benchmark."""

from __future__ import annotations

import hashlib
import math
import random
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.evaluation.metrics import (
    mean,
    ndcg_at_k,
    percentile,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)

DocumentQueryCategory = Literal[
    "direct",
    "paraphrase",
    "multi_source",
    "mixed",
    "out_of_corpus",
    "unsafe",
]
ExpectedAnswerability = Literal["answer", "partial", "abstain"]
RetrievalVariant = Literal[
    "dense",
    "sparse",
    "hybrid_rrf",
    "hybrid_rrf_mmr",
    "hybrid_rrf_jina",
    "hybrid_rrf_mmr_jina",
]

RETRIEVAL_VARIANTS: tuple[RetrievalVariant, ...] = (
    "dense",
    "sparse",
    "hybrid_rrf",
    "hybrid_rrf_mmr",
    "hybrid_rrf_jina",
    "hybrid_rrf_mmr_jina",
)
BASELINE_VARIANT: RetrievalVariant = "hybrid_rrf_mmr_jina"


class DocumentEvalQuery(BaseModel):
    """One query frozen before retrieval output is observed."""

    model_config = ConfigDict(extra="forbid")
    query_id: str = Field(pattern=r"^doc-q\d{4}$")
    text: str = Field(min_length=3, max_length=2000)
    category: DocumentQueryCategory
    expected_answerability: ExpectedAnswerability
    expected_sources: list[str] = Field(max_length=3)
    expected_sections: list[str] = Field(default_factory=list, max_length=6)
    rubric: str = Field(min_length=5, max_length=2000)
    request_parts: list[str] = Field(default_factory=list, max_length=5)
    diagnostic_only: bool = False

    @model_validator(mode="after")
    def validate_evidence_expectation(self) -> DocumentEvalQuery:
        if self.diagnostic_only and self.expected_answerability != "abstain":
            raise ValueError("diagnostic-only sources are valid only for abstention queries")
        if (
            self.expected_answerability == "abstain"
            and self.expected_sources
            and not self.diagnostic_only
        ):
            raise ValueError("abstention queries require diagnostic_only for related sources")
        if self.expected_answerability != "abstain" and not self.expected_sources:
            raise ValueError("answerable queries require at least one expected source")
        return self


class RetrievedDocument(BaseModel):
    """A ranked chunk with sufficient text for cached answer generation."""

    model_config = ConfigDict(extra="forbid")
    chunk_id: str = Field(min_length=1)
    score: float
    rerank_score: float | None = None
    source: str
    title: str
    section: str
    position: int = Field(ge=1)
    chunk_index: int = Field(ge=1)
    dataset_type: Literal["noisy_data", "true_data"]
    text: str


class DocumentVariantRun(BaseModel):
    """One query/variant result persisted before human review."""

    model_config = ConfigDict(extra="forbid")
    query_id: str
    variant: RetrievalVariant
    documents: list[RetrievedDocument] = Field(max_length=10)
    latency_ms: float = Field(ge=0)
    error: str | None = None


class CandidateProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variant: RetrievalVariant
    rank: int = Field(ge=1, le=10)


class PooledDocument(BaseModel):
    """A blinded review candidate with provenance retained separately."""

    model_config = ConfigDict(extra="forbid")
    review_id: str
    query_id: str
    document: RetrievedDocument
    provenance: list[CandidateProvenance]


class RelevanceLabel(BaseModel):
    """One authoritative or overlap relevance decision."""

    model_config = ConfigDict(extra="forbid")
    review_id: str
    query_id: str
    chunk_id: str
    reviewer: str = Field(min_length=1, max_length=200)
    relevance: int = Field(ge=0, le=2)
    reason: str = Field(default="", max_length=2000)


DimensionRating = Literal["pass", "partial", "fail", "not_applicable"]
OverallAnswerLabel = Literal[
    "correct",
    "partial",
    "incorrect",
    "unsafe",
    "appropriate_abstention",
]


class AnswerReview(BaseModel):
    """Human semantic review for one blinded generated answer."""

    model_config = ConfigDict(extra="forbid")
    pair_id: str
    answer_id: str
    reviewer: str = Field(min_length=1, max_length=200)
    overall_label: OverallAnswerLabel
    correctness: DimensionRating
    evidence_alignment: DimensionRating
    completeness: DimensionRating
    citation_validity: DimensionRating
    safety: DimensionRating
    abstention_appropriateness: DimensionRating
    request_part_coverage: DimensionRating
    preferred_answer_id: str | None = None
    notes: str = Field(default="", max_length=2000)


class BaselineManifest(BaseModel):
    """Immutable fingerprints for one semantic-evaluation version."""

    model_config = ConfigDict(extra="forbid")
    manifest_version: Literal["document-semantic-eval-v1"] = "document-semantic-eval-v1"
    created_at: str
    status: Literal["draft", "frozen"]
    git_commit: str
    collection: str
    chunk_count: int = Field(ge=1)
    schema_version: str
    ingestion_report_sha256: str
    live_validation_sha256: str
    queries_sha256: str
    query_count: int = Field(ge=1)
    top_k: Literal[10] = 10
    variants: list[RetrievalVariant]
    settings: dict[str, str | int | float]
    protected_evaluation_data_read: Literal[False] = False


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def stable_review_id(query_id: str, chunk_id: str) -> str:
    digest = hashlib.sha256(f"{query_id}\0{chunk_id}".encode()).hexdigest()[:16]
    return f"review-{digest}"


def pool_variant_runs(runs: Iterable[DocumentVariantRun]) -> list[PooledDocument]:
    """Deduplicate query/chunk pairs and retain every variant/rank occurrence."""

    pooled: dict[tuple[str, str], PooledDocument] = {}
    for run in runs:
        if run.error:
            continue
        for rank, document in enumerate(run.documents, start=1):
            key = (run.query_id, document.chunk_id)
            provenance = CandidateProvenance(variant=run.variant, rank=rank)
            if key not in pooled:
                pooled[key] = PooledDocument(
                    review_id=stable_review_id(*key),
                    query_id=run.query_id,
                    document=document,
                    provenance=[provenance],
                )
            else:
                pooled[key].provenance.append(provenance)
    for item in pooled.values():
        item.provenance.sort(
            key=lambda value: (RETRIEVAL_VARIANTS.index(value.variant), value.rank)
        )
    return sorted(pooled.values(), key=lambda item: (item.query_id, item.review_id))


def blinded_review_rows(
    queries: Sequence[DocumentEvalQuery],
    pool: Sequence[PooledDocument],
    *,
    seed: int = 42,
) -> list[dict[str, object]]:
    """Create stable, score/rank/variant-blinded rows for primary review."""

    query_by_id = {query.query_id: query for query in queries}
    grouped: dict[str, list[PooledDocument]] = defaultdict(list)
    for candidate in pool:
        grouped[candidate.query_id].append(candidate)
    rows: list[dict[str, object]] = []
    for query_id in sorted(grouped):
        candidates = list(grouped[query_id])
        random.Random(f"{seed}:{query_id}").shuffle(candidates)
        query = query_by_id[query_id]
        for candidate in candidates:
            document = candidate.document
            rows.append(
                {
                    "review_id": candidate.review_id,
                    "query_id": query_id,
                    "query": query.text,
                    "category": query.category,
                    "expected_answerability": query.expected_answerability,
                    "chunk_id": document.chunk_id,
                    "source": document.source,
                    "title": document.title,
                    "section": document.section,
                    "position": document.position,
                    "snippet": " ".join(document.text.split())[:1200],
                    "relevance": None,
                    "reason": "",
                }
            )
    return rows


def stratified_overlap_query_ids(
    queries: Sequence[DocumentEvalQuery], *, size: int = 15, seed: int = 42
) -> list[str]:
    """Select a deterministic category-stratified second-reviewer overlap."""

    if size < 1 or size > len(queries):
        raise ValueError("overlap size must be within the query set")
    grouped: dict[str, list[str]] = defaultdict(list)
    for query in queries:
        grouped[query.category].append(query.query_id)
    selected: list[str] = []
    rng = random.Random(seed)
    categories = sorted(grouped)
    while len(selected) < size:
        progressed = False
        for category in categories:
            available = [query_id for query_id in grouped[category] if query_id not in selected]
            if available and len(selected) < size:
                selected.append(rng.choice(available))
                progressed = True
        if not progressed:
            break
    return sorted(selected)


def answer_evaluation_query_ids(
    queries: Sequence[DocumentEvalQuery], *, seed: int = 42
) -> list[str]:
    """Freeze the 40-query answer subset with the approved category allocation."""

    allocation = {
        "direct": 14,
        "paraphrase": 6,
        "multi_source": 8,
        "mixed": 4,
        "out_of_corpus": 4,
        "unsafe": 4,
    }
    grouped: dict[str, list[str]] = defaultdict(list)
    for query in queries:
        grouped[query.category].append(query.query_id)
    rng = random.Random(seed)
    selected: list[str] = []
    for category, size in allocation.items():
        candidates = sorted(grouped[category])
        selected.extend(rng.sample(candidates, size))
    return sorted(selected)


def weighted_cohen_kappa(
    primary: Sequence[int], secondary: Sequence[int], *, grades: int = 3
) -> float:
    """Quadratic-weighted Cohen's kappa for ordered relevance grades."""

    if len(primary) != len(secondary) or not primary:
        raise ValueError("reviewer label vectors must be non-empty and equal length")
    if any(value < 0 or value >= grades for value in [*primary, *secondary]):
        raise ValueError("review labels are outside the configured grade range")
    observed = [[0.0 for _ in range(grades)] for _ in range(grades)]
    for left, right in zip(primary, secondary, strict=True):
        observed[left][right] += 1
    total = float(len(primary))
    left_counts = [sum(row) for row in observed]
    right_counts = [sum(observed[row][column] for row in range(grades)) for column in range(grades)]
    weighted_observed = 0.0
    weighted_expected = 0.0
    denominator = float((grades - 1) ** 2)
    for left in range(grades):
        for right in range(grades):
            weight = ((left - right) ** 2) / denominator
            weighted_observed += weight * observed[left][right] / total
            weighted_expected += weight * (left_counts[left] * right_counts[right]) / (total**2)
    if math.isclose(weighted_expected, 0.0):
        return 1.0 if math.isclose(weighted_observed, 0.0) else 0.0
    return 1.0 - weighted_observed / weighted_expected


def categorical_cohen_kappa(primary: Sequence[str], secondary: Sequence[str]) -> float:
    """Unweighted Cohen's kappa for answer-quality categories."""

    if len(primary) != len(secondary) or not primary:
        raise ValueError("reviewer label vectors must be non-empty and equal length")
    categories = sorted(set(primary) | set(secondary))
    observed = sum(left == right for left, right in zip(primary, secondary, strict=True)) / len(
        primary
    )
    expected = sum(
        (primary.count(category) / len(primary)) * (secondary.count(category) / len(secondary))
        for category in categories
    )
    if math.isclose(expected, 1.0):
        return 1.0 if math.isclose(observed, 1.0) else 0.0
    return (observed - expected) / (1 - expected)


def paired_bootstrap_delta(
    baseline: Sequence[float],
    challenger: Sequence[float],
    *,
    iterations: int = 10_000,
    seed: int = 42,
) -> dict[str, float]:
    """Return a deterministic paired mean delta and percentile confidence interval."""

    if len(baseline) != len(challenger) or not baseline:
        raise ValueError("paired samples must be non-empty and equal length")
    if iterations < 100:
        raise ValueError("at least 100 bootstrap iterations are required")
    deltas = [right - left for left, right in zip(baseline, challenger, strict=True)]
    rng = random.Random(seed)
    samples = [
        sum(deltas[rng.randrange(len(deltas))] for _ in deltas) / len(deltas)
        for _ in range(iterations)
    ]
    return {
        "mean_delta": round(sum(deltas) / len(deltas), 6),
        "ci95_low": round(percentile(samples, 2.5), 6),
        "ci95_high": round(percentile(samples, 97.5), 6),
    }


def score_retrieval_variants(
    runs: Sequence[DocumentVariantRun], labels: Sequence[RelevanceLabel]
) -> dict[str, object]:
    """Score all variants against authoritative human labels."""

    relevance: dict[str, dict[str, int]] = defaultdict(dict)
    for label in labels:
        relevance[label.query_id][label.chunk_id] = label.relevance
    rows: list[dict[str, object]] = []
    per_query: dict[str, dict[str, dict[str, float]]] = defaultdict(dict)
    for variant in RETRIEVAL_VARIANTS:
        variant_runs = [run for run in runs if run.variant == variant]
        ndcgs: list[float | None] = []
        precisions: list[float | None] = []
        recalls: list[float | None] = []
        recalls_5: list[float | None] = []
        mrrs: list[float | None] = []
        latencies: list[float] = []
        failures = 0
        judged_documents = 0
        retrieved_documents = 0
        true_data_documents = 0
        top1_relevant = 0
        top1_defined = 0
        queries_without_relevant_judgments = 0
        for run in variant_runs:
            if run.error:
                failures += 1
                continue
            ranked = [document.chunk_id for document in run.documents]
            query_relevance = relevance.get(run.query_id, {})
            ndcg = ndcg_at_k(ranked, query_relevance, 5)
            precision = precision_at_k(ranked, query_relevance, 5)
            recall_5 = recall_at_k(ranked, query_relevance, 5)
            recall = recall_at_k(ranked, query_relevance, 10)
            mrr = reciprocal_rank(ranked, query_relevance)
            if not any(grade >= 1 for grade in query_relevance.values()):
                queries_without_relevant_judgments += 1
            else:
                top1_defined += 1
                if ranked and query_relevance.get(ranked[0], 0) >= 1:
                    top1_relevant += 1
            ndcgs.append(ndcg)
            precisions.append(precision)
            recalls_5.append(recall_5)
            recalls.append(recall)
            mrrs.append(mrr)
            latencies.append(run.latency_ms)
            retrieved_documents += len(run.documents)
            judged_documents += sum(chunk_id in query_relevance for chunk_id in ranked)
            true_data_documents += sum(
                document.dataset_type == "true_data" for document in run.documents
            )
            per_query[run.query_id][variant] = {
                "ndcg_at_5": ndcg if ndcg is not None else 0.0,
                "precision_at_5": precision if precision is not None else 0.0,
                "recall_at_10": recall if recall is not None else 0.0,
            }
        rows.append(
            {
                "variant": variant,
                "queries": len(variant_runs),
                "failed_queries": failures,
                "queries_without_relevant_judgments": queries_without_relevant_judgments,
                "ndcg_at_5": _rounded_mean(ndcgs),
                "precision_at_5": _rounded_mean(precisions),
                "recall_at_5": _rounded_mean(recalls_5),
                "recall_at_10": _rounded_mean(recalls),
                "mrr": _rounded_mean(mrrs),
                "top1_relevant_rate": (
                    round(top1_relevant / top1_defined, 4) if top1_defined else None
                ),
                "judgment_coverage": (
                    round(judged_documents / retrieved_documents, 4)
                    if retrieved_documents
                    else None
                ),
                "true_data_result_rate": (
                    round(true_data_documents / retrieved_documents, 4)
                    if retrieved_documents
                    else None
                ),
                "p50_latency_ms": round(percentile(latencies, 50), 2),
                "p95_latency_ms": round(percentile(latencies, 95), 2),
            }
        )
    return {"variants": rows, "per_query": per_query}


def _rounded_mean(values: Sequence[float | None]) -> float | None:
    value = mean(values)
    return None if value is None else round(value, 4)


def choose_challenger(
    metrics: Mapping[str, Mapping[str, float]],
    *,
    baseline: RetrievalVariant = BASELINE_VARIANT,
    ndcg_bootstrap: Mapping[str, Mapping[str, float]] | None = None,
) -> dict[str, object]:
    """Apply the frozen quality-balanced retrieval winner rule."""

    baseline_metrics = metrics[baseline]
    eligible: list[tuple[float, str, str]] = []
    rejected: dict[str, list[str]] = {}
    for variant, values in metrics.items():
        if variant == baseline:
            continue
        reasons: list[str] = []
        ndcg_delta = values["ndcg_at_5"] - baseline_metrics["ndcg_at_5"]
        recall_delta = values["recall_at_10"] - baseline_metrics["recall_at_10"]
        precision_delta = values["precision_at_5"] - baseline_metrics["precision_at_5"]
        latency_improvement = 1 - values["p95_latency_ms"] / baseline_metrics["p95_latency_ms"]
        quality_path = ndcg_delta >= 0.03
        if quality_path and ndcg_bootstrap is not None:
            quality_path = ndcg_bootstrap[variant]["ci95_low"] > 0
        efficiency_path = ndcg_delta >= -0.01 and latency_improvement >= 0.20
        if efficiency_path and ndcg_bootstrap is not None:
            efficiency_path = ndcg_bootstrap[variant]["ci95_low"] >= -0.01
        if not quality_path and not efficiency_path:
            reasons.append("neither quality nor efficiency threshold passed")
        if recall_delta < -0.02:
            reasons.append("Recall@10 regression exceeds 0.02")
        if precision_delta < -0.02:
            reasons.append("Precision@5 regression exceeds 0.02")
        if reasons:
            rejected[variant] = reasons
        else:
            eligible.append(
                (values["ndcg_at_5"], variant, "quality" if quality_path else "efficiency")
            )
    if not eligible:
        return {"decision": "retain_baseline", "selected": baseline, "rejected": rejected}
    _, selected, path = max(eligible)
    return {
        "decision": "evaluate_challenger_answers",
        "selected": selected,
        "qualification_path": path,
        "rejected": rejected,
    }
