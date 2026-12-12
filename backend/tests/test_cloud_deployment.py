"""Cloud boundary and worker contracts tested without AWS or an LLM."""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from deploy import runtime
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient


def test_cloud_access_requires_owner_and_does_not_echo_tokens():
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.api_route("/private", methods=["GET", "DELETE"])
    def private():
        return {"ok": True}

    app.add_middleware(
        runtime.WorkspaceAccess, application=app, digest=hashlib.sha256(b"test-owner").hexdigest()
    )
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
    monkeypatch.setattr(
        "app.services.conversations.ConversationService", lambda *args, **kwargs: history
    )
    dispatch = Mock()
    monkeypatch.setattr(runtime, "dispatch", dispatch)
    await runtime.work({"cid": str(cid), "rid": str(rid)})
    dispatch.assert_not_called()
    history.claim_cloud_run.assert_awaited_once_with(cid, rid)
    await runtime.work({"maintenance": True})
    history.maintenance.assert_awaited_once()
    dispatch.assert_called_once_with(cid, rid)
    assert engine.dispose.await_count == 2


def test_guest_can_use_both_search_routes_and_no_admin_endpoint():
    app = FastAPI()
    admit = AsyncMock()
    app.state.conversations = SimpleNamespace(admit_guest=admit)

    @app.post("/api/v1/documents/search")
    @app.post("/api/v1/retrieval/search")
    def search(request: Request):
        return {"workspace": request.state.guest_workspace}

    app.add_middleware(runtime.WorkspaceAccess, application=app, digest="0" * 64)
    with TestClient(app) as client:
        secret = "guest." + "a" * 64
        headers = {"Authorization": "Bearer " + secret}
        key = hashlib.sha256(secret.encode()).hexdigest()
        for collection in ("retrieval", "documents"):
            response = client.post(f"/api/v1/{collection}/search", headers=headers)
            assert response.json() == {"workspace": key}
            assert "no-store" in response.headers["Cache-Control"]
            admit.assert_awaited_with(key, "search")
        assert client.get("/openapi.json", headers=headers).status_code == 403
        assert client.post("/api/v1/orchestration/run", headers=headers).status_code == 403
        admit.side_effect = HTTPException(429, "Limit reached", headers={"Retry-After": "30"})
        limited = client.post("/api/v1/documents/search", headers=headers)
        assert limited.status_code == 429 and limited.headers["Retry-After"] == "30"
