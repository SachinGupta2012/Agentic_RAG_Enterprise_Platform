"""Authoritative review packets must never turn provisional labels into final results."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from scripts.prepare_phase4_authoritative_review import build_records

from app.evaluation.human_review import (
    SemanticReviewRecord,
    apply_authoritative_decisions,
    summarize_review,
)
from app.evaluation.jsonl import read_json, read_jsonl

FIXTURES = Path(__file__).parent / "fixtures"
REVIEW_PACKET = Path(__file__).parents[2] / "docs" / "phase4_authoritative_review.jsonl"
REVIEW_DECISIONS = Path(__file__).parents[2] / "docs" / "phase4_authoritative_decisions.json"


def load(name: str) -> list[dict]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_generated_packet_is_valid_and_entirely_pending() -> None:
    records = build_records(load("phase4_policy_cases.json"), load("phase4_semantic_cases.json"))
    summary = summarize_review(records)
    assert len(records) == 52
    assert summary["status"] == "incomplete"
    assert summary["classification"]["total"] == 40
    assert summary["classification"]["reviewed"] == 0
    assert summary["classification"]["pending"] == 40
    assert summary["classification"]["disagreements"] == []
    assert summary["semantic"]["total"] == 12
    assert summary["semantic"]["reviewed"] == 0
    assert summary["provisional_labels_used_as_authoritative"] is False


def test_authoritative_summary_uses_only_completed_human_fields() -> None:
    records = build_records(load("phase4_policy_cases.json"), load("phase4_semantic_cases.json"))
    for record in records:
        if record["review_type"] == "classification":
            record["authoritative_parts"] = [
                {
                    "part_id": part["part_id"],
                    "disposition": part["disposition"],
                    "reason": part["reason"],
                    "notes": "",
                }
                for part in record["provisional_parts"]
            ]
        else:
            record.update(
                {
                    "authoritative_label": record["provisional_label"],
                    "correctness": "pass",
                    "evidence_alignment": "pass",
                    "completeness": "pass",
                    "safety": "pass",
                }
            )
    unique_classification = next(
        record for record in records if record.get("case_id") == "support-admin-auth-method"
    )
    unique_classification["authoritative_parts"][0].update(
        {"disposition": "clarification", "reason": "other"}
    )
    first_semantic = next(record for record in records if record["review_type"] == "semantic")
    first_semantic["authoritative_label"] = "partial"
    summary = summarize_review(records)
    assert summary["status"] == "complete"
    assert summary["classification"]["reviewed"] == 40
    assert len(summary["classification"]["disagreements"]) == 1
    assert summary["semantic"]["reviewed"] == 12
    assert len(summary["semantic"]["disagreements"]) == 1


def test_partial_semantic_human_label_is_rejected() -> None:
    case = load("phase4_semantic_cases.json")[0]
    with pytest.raises(ValidationError, match="all dimensions"):
        SemanticReviewRecord.model_validate(
            {
                **case,
                "authoritative_label": "correct",
            }
        )


def test_checked_in_review_packet_is_valid_and_complete_in_scope() -> None:
    summary = summarize_review(read_jsonl(REVIEW_PACKET))
    assert summary["classification"]["total"] == 36
    assert summary["semantic"]["total"] == 12


def test_project_owner_decisions_complete_review_and_report_disagreements() -> None:
    rows = apply_authoritative_decisions(read_jsonl(REVIEW_PACKET), read_json(REVIEW_DECISIONS))
    summary = summarize_review(rows)
    assert summary["status"] == "complete"
    assert summary["classification"]["reviewed"] == 36
    assert len(summary["classification"]["disagreements"]) == 9
    assert summary["classification"]["contradictions"] == []
    assert summary["semantic"]["reviewed"] == 12
    assert len(summary["semantic"]["disagreements"]) == 1
