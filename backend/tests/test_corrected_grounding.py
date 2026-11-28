"""Corrected cases require an instruction before assigning expected answer content."""

from types import SimpleNamespace

import pandas as pd
from scripts.evaluate_corrected_grounding import check_result, freeze_cases, instruction_excerpt


def test_promises_mentions_and_conditional_steps_are_not_unqualified_instructions() -> None:
    pattern = r"clear your browser cache"
    assert instruction_excerpt("We will clear your browser cache soon.", pattern) is None
    assert instruction_excerpt("Do not clear your browser cache.", pattern) is None
    assert instruction_excerpt("If support asks, clear your browser cache.", pattern) is None
    assert (
        instruction_excerpt("Please clear your browser cache.", pattern)
        == "Please clear your browser cache."
    )


def test_cases_freeze_source_proofs_and_distinguish_retrieval_scope() -> None:
    instructions = [
        "Please clear your browser cache.",
        "Please restart your computer.",
        "Please update your software.",
        "Please check your internet connection.",
    ]
    frame = pd.DataFrame(
        [
            {
                "ticket_id": str(i),
                "agent_response": text + " This is the documented step.",
                "subject": "Synthetic issue",
                "customer_query": "Synthetic question",
            }
            for i, text in enumerate(instructions)
        ]
    )
    acknowledgments = [
        {
            "ticket_id": f"ack-{i}",
            "query": "Synthetic question",
            "subject": "Synthetic issue",
            "resolution": "Thank you. We will investigate your request.",
        }
        for i in range(4)
    ]
    cases = freeze_cases(frame, acknowledgments)
    assert len({case["case_id"] for case in cases}) == 17
    assert sum(case["scope"] == "live_hybrid" for case in cases) == 3
    positives = [case for case in cases if case["expected_status"] == "answered"]
    assert len(positives) == 9
    assert all(
        case["expected_evidence_quote"] in case["source"]["resolution"] for case in positives
    )
    assert all(case["scope"] == "controlled" for case in cases if case["group"] == "acknowledgment")


def test_action_coverage_does_not_accept_negated_instruction() -> None:
    case = {"expected_status": "answered", "expected_action_pattern": "clear your browser cache"}
    response = SimpleNamespace(
        status="answered",
        claims=[
            SimpleNamespace(
                text="Do not clear your browser cache.",
                evidence=[SimpleNamespace(quote="Please clear your browser cache.")],
            )
        ],
    )
    result = check_result(case, response)
    assert result["status_matches"] is True
    assert result["expected_action_mentioned"] is False
    assert result["expected_action_in_cited_quote"] is True
