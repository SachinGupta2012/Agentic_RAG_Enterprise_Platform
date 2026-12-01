"""Tests for the local-only document relevance reviewer."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.evaluation.document_review import create_review_app
from app.evaluation.jsonl import read_jsonl, write_jsonl


def review_row(
    review_id: str, *, relevance: int | None = None, reviewer: str = ""
) -> dict[str, object]:
    return {
        "review_id": review_id,
        "query_id": "doc-q0001",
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
