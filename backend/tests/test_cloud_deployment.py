"""Cloud boundary and worker contracts tested without AWS or an LLM."""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from deploy import runtime
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_cloud_access_requires_owner_and_does_not_echo_tokens():
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.api_route("/private", methods=["GET", "DELETE"])
    def private():
        return {"ok": True}

    app.add_middleware(runtime.OwnerAccess, digest=hashlib.sha256(b"test-owner").hexdigest())
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        for token in ("", "Bearer wrong", "test-owner"):
            for method in ("GET", "DELETE"):
                reply = client.request(method, "/private", headers={"Authorization": token})
                assert reply.status_code == 401
                assert "test-owner" not in reply.text
        assert (
            client.get("/private", headers={"Authorization": "Bearer test-owner"}).status_code
            == 200
        )


async def test_worker_skips_duplicate_and_recovers_pending_dispatch(monkeypatch):
    cid, rid = uuid4(), uuid4()
    engine = SimpleNamespace(dispose=AsyncMock())
    history = SimpleNamespace(
        claim_cloud_run=AsyncMock(return_value=None),
        maintenance=AsyncMock(),
        pending_cloud_runs=AsyncMock(return_value=[(cid, rid)]),
    )
    monkeypatch.setattr("app.db.session.create_database", lambda settings: (engine, None))
    monkeypatch.setattr("app.services.conversations.ConversationService", lambda *args: history)
    dispatch = Mock()
    monkeypatch.setattr(runtime, "dispatch", dispatch)
    await runtime.work({"cid": str(cid), "rid": str(rid)})
    dispatch.assert_not_called()
    history.claim_cloud_run.assert_awaited_once_with(cid, rid)
    await runtime.work({"maintenance": True})
    history.maintenance.assert_awaited_once()
    dispatch.assert_called_once_with(cid, rid)
    assert engine.dispose.await_count == 2
