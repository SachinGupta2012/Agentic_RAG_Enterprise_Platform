"""A subscriber disconnect and a database failure must never trigger another draft."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.api.v1.streams import delivery, execute
from app.services.stream_events import new_stream


async def test_purged_stream_closes_without_delivering_an_answer():
    cid, rid = uuid4(), uuid4()
    db = SimpleNamespace(
        stream_run=AsyncMock(side_effect=HTTPException(404)),
        settings=SimpleNamespace(stream_poll_seconds=0, stream_heartbeat_seconds=10),
    )
    row = SimpleNamespace(stream=new_stream(), status="running", result=None, finished_at=None)
    stream = delivery(db, cid, rid, 0, initial=row)
    assert "run.accepted" in await anext(stream)
    assert [f async for f in stream] == []


async def test_concurrent_subscribers_cannot_take_the_same_slot(monkeypatch):
    from app.api.v1 import streams

    entered, release = asyncio.Event(), asyncio.Event()

    async def held():
        entered.set()
        await release.wait()
        yield b"done"

    monkeypatch.setattr(streams, "subscribers", 0)
    first, second = streams.LimitedStream(held()), streams.LimitedStream(held())
    first.limit = second.limit = 1
    scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
    delivery_task = asyncio.create_task(first(scope, AsyncMock(), AsyncMock()))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        send = AsyncMock()
        await second(scope, AsyncMock(), send)
        assert send.await_args_list[0].args[0]["status"] == 429
    finally:
        release.set()
        await delivery_task
    assert streams.subscribers == 0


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
