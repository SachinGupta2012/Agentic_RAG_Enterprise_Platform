"""Pilot accounting tests: failures and absent semantic labels cannot become passes."""

import pytest
from scripts.evaluate_grounding import make_cases, remaining_cases, summarize


def test_case_groups_and_expectations_are_balanced() -> None:
    references = [
        {"query": f"How to repair issue number {i}?", "subject": f"Issue {i}", "ticket_id": str(i)}
        for i in range(10)
    ]
    cases = make_cases(references, [f"What are the steps to fix issue {i}?" for i in range(10)])
    assert len({case["case_id"] for case in cases}) == 40
    assert sum(case["expected_status"] == "answered" for case in cases) == 20
    assert all(
        sum(case["group"] == group for case in cases) == 10
        for group in ("supported", "paraphrase", "related_unsupported", "unrelated")
    )
    with pytest.raises(ValueError, match="Exactly ten"):
        make_cases(references, [])


def test_missing_reviews_have_no_fabricated_support_rate() -> None:
    report = summarize(
        [
            {
                "case_id": "supported-01",
                "group": "supported",
                "expected_status": "answered",
                "response": {"status": "answered", "total_latency_ms": 100},
                "citations_valid": True,
            }
        ]
    )
    assert report["completed"] == 1
    assert report["unattempted"] == 39
    assert report["answered_semantically_reviewed"] == 0
    assert report["ai_reviewed_supported_claim_rate"]["rate"] is None
    assert report["false_answer_rate_on_expected_abstentions"]["rate"] is None


def test_false_answers_and_api_errors_are_reported_separately() -> None:
    report = summarize(
        [
            {
                "case_id": "unrelated-01",
                "group": "unrelated",
                "expected_status": "insufficient_evidence",
                "response": {"status": "answered", "total_latency_ms": 200},
                "citations_valid": True,
                "ai_review": {"addresses_question": False, "claims": [{"supported": False}]},
            },
            {
                "case_id": "supported-01",
                "group": "supported",
                "expected_status": "answered",
                "error_type": "ProviderError",
            },
        ]
    )
    assert report["errors"] == 1
    assert report["completed"] == 1
    assert report["false_answer_rate_on_expected_abstentions"] == {
        "numerator": 1,
        "denominator": 1,
        "rate": 1.0,
    }
    assert report["ai_reviewed_supported_claim_rate"]["rate"] == 0
    assert report["failed_expectation_case_ids"] == ["unrelated-01"]


def test_resume_excludes_completed_cases_and_rejects_duplicates() -> None:
    cases = [{"case_id": f"case-{i}", "query": f"Question {i}"} for i in range(40)]
    completed = [{**case, "response": {"status": "insufficient_evidence"}} for case in cases[:20]]
    assert remaining_cases(cases, completed) == cases[20:]
    with pytest.raises(ValueError, match="Duplicate"):
        remaining_cases(cases, [*completed, completed[0]])
    with pytest.raises(ValueError, match="differs"):
        remaining_cases(cases, [{**completed[0], "query": "Changed question"}])
