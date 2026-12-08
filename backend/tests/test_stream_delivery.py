"""A subscriber disconnect and a database failure must never trigger another draft."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError

from app.api.v1.streams import delivery, execute
from app.services.stream_events import new_stream


@pytest.mark.asyncio
async def test_disconnect_during_draft_then_commit_failure():
    cid, rid = uuid4(), uuid4()
    row = SimpleNamespace(stream=new_stream(), status="running", result=None, finished_at=None)
    db = SimpleNamespace(
        settings=SimpleNamespace(stream_poll_seconds=0.001, stream_heartbeat_seconds=10)
    )

    async def load(_cid, _rid, kind="", data=None):
        if kind == "fail":
            row.status = "failed"
        return row

    db.stream_run = load
    db.finish = AsyncMock(side_effect=OperationalError("synthetic", {}, Exception()))
    release = asyncio.Event()
    calls = []

    async def graph():
        calls.append(rid)
        await release.wait()
        return "withheld draft", 200

    worker = asyncio.create_task(execute(db, cid, rid, graph))
    first = delivery(db, cid, rid, 0)
    assert "run.accepted" in await anext(first)
    await first.aclose()
    assert not worker.done()
    release.set()
    await worker
    replay = [part async for part in delivery(db, cid, rid, 1)]
    assert calls == [rid]
    assert len(replay) == 1 and "run.failed" in replay[0]
    assert "withheld draft" not in replay[0] and "answer.delta" not in replay[0]
