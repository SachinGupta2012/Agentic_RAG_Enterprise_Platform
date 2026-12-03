"""Tests for the local-only document relevance reviewer."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.evaluation.document_review import (
    build_targeted_review,
    correct_project_owner_provenance,
    create_review_app,
    finalize_targeted_review,
)
from app.evaluation.jsonl import read_json, read_jsonl, write_json, write_jsonl


def review_row(
    review_id: str,
    *,
    query_id: str = "doc-q0001",
    relevance: int | None = None,
    reviewer: str = "",
) -> dict[str, object]:
    return {
        "review_id": review_id,
        "query_id": query_id,
        "query": "How do I inspect a Job?",
        "category": "direct",
        "expected_answerability": "answer",
        "chunk_id": f"chunk-{review_id}",
        "source": "jobs.html",
        "title": "Kubernetes Jobs",
        "section": "Inspecting Jobs",
        "position": 1,
        "snippet": "Use kubectl describe job to inspect a Job.",
        "reviewer": reviewer,
        "relevance": relevance,
        "reason": "",
    }


def build_client(tmp_path: Path) -> tuple[TestClient, Path]:
    root = tmp_path / "semantic"
    path = root / "relevance_review_primary.jsonl"
    write_jsonl(path, [review_row("review-1"), review_row("review-2")])
    return TestClient(create_review_app(root, "primary")), path


def test_review_interface_saves_and_resumes_atomically(tmp_path: Path) -> None:
    client, path = build_client(tmp_path)

    page = client.get("/")
    assert page.status_code == 200
    assert "Document relevance review" in page.text
    assert page.headers["x-frame-options"] == "DENY"

    initial = client.get("/api/state").json()
    assert initial["index"] == 0
    assert initial["completed"] == 0
    assert "variant" not in initial["row"]
    assert "score" not in initial["row"]

    saved = client.post(
        "/api/reviews/review-1",
        json={"reviewer": "project-owner", "relevance": 2, "reason": "Directly answers."},
    )
    assert saved.status_code == 200
    rows = read_jsonl(path)
    assert rows[0]["reviewer"] == "project-owner"
    assert rows[0]["relevance"] == 2
    assert rows[0]["reason"] == "Directly answers."
    assert rows[0]["query"] == "How do I inspect a Job?"
    assert not list(path.parent.glob("*.tmp"))

    resumed = client.get("/api/state").json()
    assert resumed["index"] == 1
    assert resumed["completed"] == 1


def test_review_interface_enforces_one_reviewer_per_worksheet(tmp_path: Path) -> None:
    client, _ = build_client(tmp_path)
    first = client.post(
        "/api/reviews/review-1",
        json={"reviewer": "primary-reviewer", "relevance": 1, "reason": ""},
    )
    assert first.status_code == 200

    conflict = client.post(
        "/api/reviews/review-2",
        json={"reviewer": "different-reviewer", "relevance": 2, "reason": ""},
    )
    assert conflict.status_code == 409
    assert "same identity" in conflict.json()["detail"]


def test_review_interface_validates_scores_and_identifiers(tmp_path: Path) -> None:
    client, _ = build_client(tmp_path)

    invalid_score = client.post(
        "/api/reviews/review-1",
        json={"reviewer": "reviewer", "relevance": 3, "reason": ""},
    )
    assert invalid_score.status_code == 422

    missing = client.post(
        "/api/reviews/missing",
        json={"reviewer": "reviewer", "relevance": 0, "reason": ""},
    )
    assert missing.status_code == 404


def targeted_inputs(tmp_path: Path, *, include_unknown: bool = False) -> Path:
    root = tmp_path / "semantic"
    rows = [
        review_row("review-1", relevance=2, reviewer="project-owner"),
        review_row("review-2", query_id="doc-q0002", relevance=0, reviewer="project-owner"),
        review_row("review-3", query_id="doc-q0003", relevance=1, reviewer="project-owner"),
    ]
    rows[0]["reason"] = "Strong evidence."
    rows[2]["reason"] = "Partial evidence."
    write_jsonl(root / "relevance_review_primary_reviewed.jsonl", rows)
    candidate_ids = ["review-3", "review-1", "review-3"]
    if include_unknown:
        candidate_ids.append("review-missing")
    write_json(
        root / "ambiguous_cases.json",
        {"methodology_note": "test", "cases": [{"candidate_review_ids": candidate_ids}]},
    )
    write_json(
        root / "review_evidence.json",
        {
            "reviews": [
                {"review_id": row["review_id"], "review_origin": "project_owner_human_review"}
                for row in rows
            ]
        },
    )
    return root


def test_targeted_review_is_deduplicated_ordered_and_label_blinded(tmp_path: Path) -> None:
    root = targeted_inputs(tmp_path)

    manifest = build_targeted_review(root)

    assert manifest["targeted_rows"] == 2
    assert manifest["unique_queries"] == 2
    rows = read_jsonl(root / "relevance_review_targeted.jsonl")
    assert [row["review_id"] for row in rows] == ["review-1", "review-3"]
    assert all(row["relevance"] is None for row in rows)
    assert all(row["reviewer"] == "" for row in rows)
    assert all(row["reason"] == "" for row in rows)
    key = read_jsonl(root / "relevance_review_targeted_key.jsonl")
    assert [row["prior_relevance"] for row in key] == [2, 1]
    assert [row["prior_reason"] for row in key] == ["Strong evidence.", "Partial evidence."]
    assert all(row["prior_origin"] == "project_owner_human_review" for row in key)
    saved_manifest = read_json(root / "targeted_review_manifest.json")
    assert saved_manifest["targeted_review_sha256"] == manifest["targeted_review_sha256"]


def test_targeted_review_refuses_overwrite(tmp_path: Path) -> None:
    root = targeted_inputs(tmp_path)
    build_targeted_review(root)

    with pytest.raises(FileExistsError, match="already exist"):
        build_targeted_review(root)


def test_targeted_review_rejects_unknown_candidate_ids(tmp_path: Path) -> None:
    root = targeted_inputs(tmp_path, include_unknown=True)

    with pytest.raises(ValueError, match="unknown review IDs"):
        build_targeted_review(root)


def complete_targeted_review(root: Path) -> None:
    rows = read_jsonl(root / "relevance_review_targeted.jsonl")
    completed = []
    for index, row in enumerate(rows):
        completed.append(
            {
                **row,
                "reviewer": "human-reviewer",
                "relevance": 0 if index == 0 else 1,
                "reason": "Human audit decision.",
            }
        )
    write_jsonl(root / "relevance_review_targeted.jsonl", completed)


def test_finalize_targeted_review_preserves_provenance_and_reports_disagreements(
    tmp_path: Path,
) -> None:
    root = targeted_inputs(tmp_path)
    build_targeted_review(root)
    complete_targeted_review(root)

    report = finalize_targeted_review(root)

    assert report["rows"] == 2
    assert report["exact_agreements"] == 1
    assert report["disagreements"] == 1
    assert report["weighted_cohen_kappa"] is None
    assert report["kappa_interpretation"] == "not_computed_for_targeted_nonrandom_sample"
    validated = read_jsonl(root / "relevance_review_primary_validated.jsonl")
    by_id = {row["review_id"]: row for row in validated}
    assert by_id["review-1"]["reviewer"] == "human-reviewer"
    assert by_id["review-1"]["relevance"] == 0
    assert by_id["review-2"]["reviewer"] == "project-owner"
    assert by_id["review-3"]["reviewer"] == "human-reviewer"
    assert report["provenance_counts"] == {
        "project_owner_human_review_rechecked": 2,
        "project_owner_human_review": 1,
    }
    saved = read_json(root / "targeted_review_comparison.json")
    assert saved["validated_primary_sha256"] == report["validated_primary_sha256"]


def test_finalize_targeted_review_rejects_incomplete_or_tampered_rows(tmp_path: Path) -> None:
    root = targeted_inputs(tmp_path)
    build_targeted_review(root)

    with pytest.raises(ValueError, match="incomplete"):
        finalize_targeted_review(root)

    rows = read_jsonl(root / "relevance_review_targeted.jsonl")
    rows[0]["query"] = "Tampered query"
    write_jsonl(root / "relevance_review_targeted.jsonl", rows)
    with pytest.raises(ValueError, match="immutable field changed"):
        finalize_targeted_review(root)


def test_correct_project_owner_provenance_refreshes_derived_artifacts(tmp_path: Path) -> None:
    root = targeted_inputs(tmp_path)
    build_targeted_review(root)
    complete_targeted_review(root)
    finalize_targeted_review(root)

    correction = correct_project_owner_provenance(root)

    assert correction["primary_human_rows"] == 3
    assert correction["targeted_human_rechecks"] == 2
    evidence = read_json(root / "review_evidence.json")
    assert all(row["review_origin"] == "project_owner_human_review" for row in evidence["reviews"])
    assert "personally reviewed" in evidence["reviewer_attribution"]
    validated = read_jsonl(root / "relevance_review_primary_validated.jsonl")
    assert {row["reviewer"] for row in validated} == {"project-owner", "human-reviewer"}
    report = read_json(root / "targeted_review_comparison.json")
    assert report["primary_review_provenance"] == {"project_owner_human_review": 3}
    assert report["verification_counts"] == {"targeted_human_recheck": 2}
    assert "project owner" in report["provenance_note"]
