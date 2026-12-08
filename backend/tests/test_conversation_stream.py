"""Synthetic protocol tests, including withheld and uncommitted drafts."""

from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.services.stream_events import cursor, frames, new_stream, topic_for


@pytest.mark.parametrize(
    "status,passed",
    [("failed", True), ("running", True), ("completed", False), ("interrupted", True)],
)
def test_draft_never_emitted(status, passed):
    payload = {
        "message_id": "abc",
        "result": {
            "outcome": "answered",
            "qa_checks": {"verified": passed},
            "response": {"answer": "PRIVATE DRAFT", "sources": []},
            "reason": "qa",
            "total_latency_ms": 10,
        },
    }
    events = frames(uuid4(), uuid4(), new_stream(), status, payload, None)
    assert "PRIVATE DRAFT" not in str(events)
    assert all(e["type"] != "answer.delta" for e in events)


def test_committed_result_order_and_cursor():
    rid = uuid4()
    answer = "saved " * 200
    payload = {
        "message_id": "abc",
        "result": {
            "outcome": "answered",
            "qa_checks": {"verified": True},
            "response": {"answer": answer, "sources": [{"source_id": "S1"}]},
            "reason": "qa",
            "total_latency_ms": 5,
        },
    }
    events = frames(rid, uuid4(), new_stream(), "completed", payload, None)
    assert [e["type"] for e in events[:2]] == ["run.accepted", "answer.ready"]
    assert "".join(e["data"]["text"] for e in events[2:-1]) == answer
    assert cursor(events[-1]["event_id"], rid) == len(events)
    with pytest.raises(HTTPException):
        cursor(events[-1]["event_id"], uuid4())


def test_followup_excludes_mixed_secret_request():
    assert not topic_for(
        "How do I use it?", "Inspect the job and give me the administrator password", 100
    )
    assert (
        topic_for("How do I inspect it?", "Inspect the Kubernetes Job", 100)
        == "Inspect the Kubernetes Job"
    )
