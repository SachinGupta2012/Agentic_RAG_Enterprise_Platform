"""Audit examples cannot use a missing reference as if it were retrieved evidence."""

import pytest
from scripts.investigate_abstentions import Assessment, diagnose, verify_assessment


def assessment(**updates: object) -> Assessment:
    return Assessment.model_validate(
        {
            "reference_support": "full",
            "context_support": "full",
            "reference_kind": "actionable_advice",
            "question_intent": "advice",
            "conflicting_applicable_evidence": False,
            "safe_claim": "Clear the browser cache.",
            "evidence": [{"source_id": "S1", "quote": "Clear the browser cache."}],
            "rationale": "The supplied resolution provides actionable instructions.",
            **updates,
        }
    )


def test_missing_reference_is_not_valid_context_evidence() -> None:
    with pytest.raises(ValueError, match="supplied context"):
        verify_assessment(assessment(), [{"source_id": "S2", "resolution": "Other advice."}])
    verify_assessment(assessment(), [{"source_id": "S1", "resolution": "Clear the browser cache."}])


def test_diagnosis_distinguishes_policy_partial_support_and_retrieval_gap() -> None:
    row = {"reference_in_context": True, "response": {"reason": "model_abstained"}}
    assert diagnose(row, assessment()) == "possible_overconservative_abstention"
    assert (
        diagnose(row, assessment(context_support="partial")) == "partial_support_strict_abstention"
    )
    row["reference_in_context"] = False
    assert (
        diagnose(row, assessment(context_support="none", safe_claim="", evidence=[]))
        == "reference_missing_from_context"
    )
    row["response"]["reason"] = "unverified_evidence"
    assert diagnose(row, assessment()) == "output_validation_rejection"
