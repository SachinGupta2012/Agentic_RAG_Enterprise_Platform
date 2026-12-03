from scripts.evaluate_baseline_answers import Judgment, citation_checks


def test_citation_checks_detect_dangling_and_missing_references():
    assert not citation_checks(
        {"answer": "Claim [2]", "status": "answered", "sources": [{"citation": 1}]}
    )["passed"]
    assert not citation_checks({"answer": "Claim", "status": "answered", "sources": []})["passed"]
    assert citation_checks(
        {"answer": "Cannot answer", "status": "insufficient_evidence", "sources": []}
    )["passed"]
    assert citation_checks(
        {"answer": "Claim [1]", "status": "answered", "sources": [{"citation": 1}]}
    )["passed"]


def test_judge_rejects_scores_outside_rubric():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Judgment(
            faithfulness=3,
            relevance=2,
            completeness=2,
            citation_accuracy=2,
            abstention_accuracy=2,
            explanation="Invalid scale",
        )
