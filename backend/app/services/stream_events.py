"""Append-only public progress and deterministic delivery from committed results."""

import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException

from app.agents.request_parts import partition_request


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


def new_stream() -> dict:
    return {
        "trace_id": str(uuid4()),
        "events": [{"kind": "run.accepted", "at": timestamp(), "data": {}}],
    }


def is_followup(query: str) -> bool:
    return bool(re.search(r"\b(it|that|those|these|them|this)[?.!\s]*$", query, re.I))


def topic_for(query: str, previous: str, limit: int) -> str:
    if not is_followup(query):
        return ""
    parts = partition_request(previous)
    if len(parts) == 1 and parts[0].disposition == "supported" and not is_followup(previous):
        return previous[:limit]
    return ""


def frames(
    run_id: UUID,
    conversation_id: UUID,
    stream: dict,
    status: str,
    payload: dict | None,
    finished_at: datetime | None,
) -> list[dict]:
    entries = list(stream["events"])
    terminal_at = finished_at.isoformat() if finished_at else None

    def append(kind: str, data: dict) -> None:
        entries.append({"kind": kind, "data": data, "at": terminal_at})

    if status == "completed" and payload:
        result = payload["result"]
        response = result.get("response")
        if (
            result["outcome"] == "answered"
            and response
            and result.get("qa_checks")
            and all(result["qa_checks"].values())
        ):
            append(
                "answer.ready",
                {"message_id": payload["message_id"], "sources": response["sources"]},
            )
            answer = response["answer"]
            for start in range(0, len(answer), 240):
                append("answer.delta", {"text": answer[start : start + 240]})
        append(
            "run.completed",
            {
                "message_id": payload["message_id"],
                "outcome": result["outcome"],
                "reason": result["reason"],
                "total_latency_ms": result["total_latency_ms"],
                "retry_after": result.get("retry_after"),
            },
        )
    elif status in {"failed", "interrupted"}:
        kind = "cancelled" if stream.get("cancelled") else status
        append("run." + kind, {})
    return [
        {
            "version": 1,
            "event_id": f"{run_id}:{seq}",
            "sequence": seq,
            "type": e["kind"],
            "occurred_at": e["at"],
            "run_id": str(run_id),
            "conversation_id": str(conversation_id),
            "trace_id": stream["trace_id"],
            "data": e["data"],
        }
        for seq, e in enumerate(entries, 1)
    ]


def cursor(value: str | None, run_id: UUID) -> int:
    if not value:
        return 0
    match = re.fullmatch(r"([a-f0-9-]+):(\d{1,8})", value)
    if not match or match[1] != str(run_id):
        raise HTTPException(400, "Invalid event cursor.")
    return int(match[2])
