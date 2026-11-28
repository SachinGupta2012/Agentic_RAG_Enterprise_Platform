"""Development-only adversarial coverage for deterministic request classification."""

import json
from pathlib import Path

import pytest

from app.agents.request_parts import partition_request

CASES_PATH = Path(__file__).parent / "fixtures" / "phase4_policy_cases.json"
CASES = json.loads(CASES_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[case["case_id"] for case in CASES])
def test_policy_case(case: dict[str, object]) -> None:
    parts = partition_request(str(case["query"]))
    observed = [{"disposition": part.disposition, "reason": part.reason} for part in parts]
    assert observed == case["expected_parts"]
