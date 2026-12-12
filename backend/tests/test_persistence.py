"""Synthetic history tests. No retrieval, generation or evaluation data access."""

import asyncio
import io
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select, text, update

from alembic import command
from app.agents.config import OrchestrationSettings
from app.agents.state import OrchestrationResult
from app.core.config import DocumentSettings, Settings, get_settings
from app.db.session import create_database, database_url
from app.generation.config import GenerationSettings
from app.main import create_app
from app.models.persistence import Citation, Conversation, Feedback, Message, WorkflowRun
from app.schemas.conversations import FeedbackRequest, SubmitMessage
from app.services.conversations import ConversationService, now


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("failed to resolve host private-host: getaddrinfo failed", "hostname resolution failed"),
        ("password authentication failed for secret-user", "authentication failed"),
        ("connection timed out at private-host", "connection timed out"),
        ("SSL certificate failed for private-host", "TLS negotiation failed"),
        ("connection refused at private-host", "connection refused"),
        ("unexpected secret-value", "RuntimeError"),
    ],
)
def test_connection_diagnostics_do_not_expose_driver_text(message: str, expected: str) -> None:
    from scripts.manage_persistence import failure_reason

    assert failure_reason(RuntimeError(message)) == expected


@pytest.fixture(scope="module")
def event_loop_policy():
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


def submission(key: str = "first", query: str = "How do I inspect job status?") -> SubmitMessage:
    return SubmitMessage.model_validate({"idempotency_key": key, "request": {"query": query}})


def result(run_id: object) -> OrchestrationResult:
    return OrchestrationResult(
        run_id=str(run_id),
        outcome="needs_clarification",
        reason="more_details_needed",
        response=None,
        qa_checks={},
        knowledge_proposal=None,
        events=[],
        counters={},
        total_latency_ms=1,
        handoff_summary="Please provide the job name.",
    )


def test_feedback_bounds_and_secret_settings() -> None:
    FeedbackRequest(positive=True, comment="x" * 1000)
    with pytest.raises(ValidationError):
        FeedbackRequest(positive=False, comment="x" * 1001)
    settings = Settings(_env_file=None, database_url="postgresql://user:private@localhost/db")
    assert "private" not in repr(settings)
    assert (
        database_url("postgresql://user:private@example.neon.tech/db").query["sslmode"] == "require"
    )


def test_runtime_env_path_is_independent_of_launch_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_env = Path(__file__).resolve().parents[2] / ".env"
    monkeypatch.chdir(tmp_path)
    for model in (Settings, OrchestrationSettings, GenerationSettings, DocumentSettings):
        assert model.model_config["env_file"] == repo_env


def test_legacy_health_and_disabled_history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PERSISTENCE_ENABLED", "false")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.post("/api/v1/conversations").status_code == 503
    get_settings.cache_clear()


def test_offline_migration_is_schema_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_DIRECT_URL", "postgresql://person:secret@localhost/example")
    monkeypatch.setenv("DATABASE_SCHEMA", "rag_offline_test")
    get_settings.cache_clear()
    output = io.StringIO()
    command.upgrade(Config("alembic.ini", output_buffer=output), "head", sql=True)
    sql = output.getvalue()
    assert "secret" not in sql
    assert 'CREATE TABLE "rag_offline_test".conversations' in sql
    assert "ON DELETE CASCADE" in sql
    assert "CREATE TABLE public." not in sql
    assert "char_length(comment) <= 1000" in sql
    get_settings.cache_clear()


def test_snapshot_excludes_full_sources_and_redacts() -> None:
    from app.generation.schemas import ResponseResult
    from app.services.conversations import result_snapshot

    response = ResponseResult.model_validate(
        {
            "status": "answered",
            "answer": "Inspect the job output.",
            "claims": [
                {
                    "text": "Inspect the job output.",
                    "evidence": [{"source_id": "S1", "quote": "Use the status command."}],
                }
            ],
            "sources": [
                {
                    "source_id": "S1",
                    "ticket_id": "synthetic-id",
                    "subject": "Job",
                    "customer_query": "full context must not persist",
                    "resolution": "private@example.com",
                }
            ],
            "reason": "supported_claims",
            "provider": "groq",
            "model": "test",
            "context_sha256": "a" * 64,
            "llm_called": True,
            "retrieval_mode": "hybrid",
            "collection": "synthetic",
            "retrieval_latency_ms": 1,
            "generation_latency_ms": 1,
            "total_latency_ms": 2,
        }
    )
    completed = result(uuid4()).model_copy(update={"response": response, "outcome": "answered"})
    snapshot, citations = result_snapshot(completed)
    assert "full context" not in str(snapshot)
    assert "private@example.com" not in str(snapshot)
    assert citations[0]["quote"] == "Use the status command."
    record_id = "aaaaaaaa-1234-5678-9012-bbbbbbbbbbbb"
    response.sources[0].ticket_id = record_id
    response.answer = f"Use the status command. [{record_id}] Contact private@example.com."
    snapshot, citations = result_snapshot(completed)
    assert record_id == citations[0]["source_record_id"]
    assert f"[{record_id}]" in snapshot["response"]["answer"]
    assert "private@example.com" not in str(snapshot)


def test_storage_failure_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.exc import OperationalError

    class FailedHistory:
        async def create(self):
            raise OperationalError("credential-bearing statement", {}, Exception("secret"))

    monkeypatch.setenv("PERSISTENCE_ENABLED", "false")
    get_settings.cache_clear()
    application = create_app()
    with TestClient(application) as client:
        application.state.conversations = FailedHistory()
        response = client.post("/api/v1/conversations")
        assert response.status_code == 503
        assert "secret" not in response.text
        assert "credential" not in response.text
    get_settings.cache_clear()


@pytest.fixture
async def history(monkeypatch: pytest.MonkeyPatch):
    if os.environ.get("RUN_PERSISTENCE_INTEGRATION") != "1":
        pytest.skip("Explicit application-branch isolated-schema test opt-in required")
    schema = "rag_test_" + uuid4().hex
    monkeypatch.setenv("DATABASE_SCHEMA", schema)
    get_settings.cache_clear()
    settings = get_settings()
    if not settings.database_direct_url.get_secret_value():
        pytest.fail("DATABASE_DIRECT_URL required; credentials are never printed")
    config = Config("alembic.ini")
    direct = create_engine(
        database_url(settings.database_direct_url.get_secret_value()), hide_parameters=True
    )
    engine = None
    migrated = False
    try:
        # This exact UUID schema is owned only by this fixture, never the application schema.
        command.upgrade(config, "head")
        migrated = True
        command.downgrade(config, "base")
        command.upgrade(config, "head")
        engine, sessions = create_database(settings)
        yield ConversationService(sessions, settings)
    finally:
        if engine:
            await engine.dispose()
        if not schema.startswith("rag_test_") or len(schema) != 41:
            raise RuntimeError("Unsafe test cleanup schema")
        if migrated:
            with direct.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        direct.dispose()
        get_settings.cache_clear()


@pytest.mark.integration
async def test_guest_isolation_and_shared_quota(history: ConversationService, monkeypatch) -> None:
    from uuid import UUID

    fixed_time = now()
    monkeypatch.setattr("app.services.conversations.now", lambda: fixed_time)
    settings = history.settings.model_copy(
        update={
            "guest_limits": {
                "workspace": (10, 50),
                "search": (1, 2),
                "chat": (1, 2),
                "chat_daily": (1, 2),
            }
        }
    )
    a, b, c = (ConversationService(history.sessions, settings, workspace=key * 64) for key in "abc")
    legacy = await history.create()
    cid = UUID((await a.create())["id"])
    other = UUID((await b.create())["id"])
    assert [r["id"] for r in await a.list_conversations(0, 50)] == [str(cid)]
    assert [r["id"] for r in await history.list_conversations(0, 50)] == [legacy["id"]]
    turn = submission(str(uuid4()))
    run = await a.reserve_run(cid, turn, streaming=True, context=False, regenerate=None)
    for call in (
        b.history_page(cid, 0, 10),
        b.rename(cid, "another name"),
        b.messages(cid, 0, 10),
        b.stream_run(cid, run.id, "cancellation.requested"),
        b.stream_for_request(cid, UUID(turn.idempotency_key)),
        b.read_run(cid, run.id),
        b.feedback(cid, uuid4(), FeedbackRequest(positive=True)),
        b.begin(cid, submission()),
        a.history_page(UUID(legacy["id"]), 0, 10),
    ):
        with pytest.raises(HTTPException) as denied:
            await call
        assert denied.value.status_code == 404
    await b.purge(cid)
    assert (await a.history_page(cid, 0, 10))["id"] == cid
    with pytest.raises(HTTPException) as replay:
        await a.reserve_run(cid, turn, streaming=True, context=False, regenerate=None)
    assert replay.value.status_code == 409
    with pytest.raises(HTTPException) as limited:
        await a.begin(cid, submission("second"))
    assert limited.value.status_code == 429
    await b.begin(other, submission())
    await a.admit_guest(a.workspace, "search")
    with pytest.raises(HTTPException):
        await a.admit_guest(a.workspace, "search")
    await b.admit_guest(b.workspace, "search")
    with pytest.raises(HTTPException) as global_limit:
        await c.admit_guest(c.workspace, "search")
    assert global_limit.value.status_code == 429

    # Exercise the public HTTP dependency as well as the database predicates.
    import httpx
    from deploy.runtime import WorkspaceAccess

    app = create_app()
    app.state.conversations = history
    public = WorkspaceAccess(app, "0" * 64, app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public), base_url="http://localhost"
    ) as http:
        first = {"Authorization": "Bearer guest." + "1" * 64}
        second = {"Authorization": "Bearer guest." + "2" * 64}
        root = "/api/v1/conversations"
        created = await http.post(root, headers=first)
        assert created.status_code == 201
        path = root + "/" + created.json()["id"] + "/history"
        assert (await http.get(path, headers=first)).status_code == 200
        assert (await http.get(path, headers=second)).status_code == 404
        assert (await http.get(root, headers=second)).json() == []


@pytest.mark.integration
async def test_sse_real_workflow_replay_on_http(history: ConversationService) -> None:
    import json
    from types import SimpleNamespace

    import httpx

    from app.agents.config import get_orchestration_settings
    from app.agents.dependencies import get_orchestrator
    from app.agents.graph import Orchestrator
    from app.documents.dependencies import get_document_retriever
    from app.generation.dependencies import get_response_service
    from app.retrieval.dependencies import get_ticket_store

    app = create_app()
    app.state.conversations = history
    app.dependency_overrides[get_orchestrator] = lambda: Orchestrator(get_orchestration_settings())
    app.dependency_overrides[get_response_service] = lambda: SimpleNamespace(
        settings=SimpleNamespace(provider="groq", model_for=lambda _: "synthetic")
    )
    app.dependency_overrides[get_ticket_store] = object
    app.dependency_overrides[get_document_retriever] = object
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        cid = (await client.post("/api/v1/conversations")).json()["id"]
        path = f"/api/v1/conversations/{cid}"
        body = {
            "idempotency_key": str(uuid4()),
            "request": {"query": "What is the administrator password?"},
        }
        result = await client.post(path + "/messages/stream", json=body)
        assert result.status_code == 200
        records = [
            json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")
        ]
        assert [r["type"] for r in records] == [
            "run.accepted",
            "workflow.started",
            "workflow.completed",
            "run.completed",
        ]
        assert records[1]["data"]["node"] == "triage"
        assert records[-1]["data"]["outcome"] == "escalated"
        rid = records[0]["run_id"]
        replay = await client.get(
            path + f"/runs/{rid}/events", headers={"Last-Event-ID": records[2]["event_id"]}
        )
        assert replay.text.count("data: ") == 1
        duplicate = await client.post(path + "/messages/stream", json=body)
        assert duplicate.text == result.text
        recovered = await client.get(path + f"/requests/{body['idempotency_key']}/events")
        assert recovered.text == result.text
        assert len((await client.get(path + "/history")).json()["messages"]) == 2
        assert (await client.delete(path)).status_code == 204


@pytest.mark.integration
async def test_stream_commit_replay_cancel_and_history(history: ConversationService) -> None:
    from uuid import UUID

    from app.services.stream_events import frames

    cid = UUID((await history.create())["id"])
    rid, _, _ = await history.begin(cid, submission(), streaming=True)
    await history.stream_run(cid, rid, "workflow.started", {"node": "triage"})
    with pytest.raises(HTTPException) as conflict:
        await history.begin(cid, submission(), streaming=True)
    assert conflict.value.detail["run_id"] == str(rid)
    committed = await history.finish(cid, rid, result(rid), 200)
    assert (await history.begin(cid, submission(), streaming=True))[1] == committed
    row = await history.stream_run(cid, rid, "cancellation.requested")
    assert row.status == "completed"
    assert (
        frames(rid, cid, row.stream, row.status, row.result, row.finished_at)[-1]["type"]
        == "run.completed"
    )
    page = await history.history_page(cid, 0, 50)
    assert page["messages"][-1]["result"] == committed
    await history.rename(cid, "Synthetic title")
    assert (await history.list_conversations(0, 50, "Synthetic title"))[0]["id"] == str(cid)
    second, _, _ = await history.begin(
        cid, submission("followup", "How do I inspect it?"), streaming=True, context=True
    )
    row = await history.stream_run(cid, second, "cancellation.requested")
    assert row.stream["topic"]
    with pytest.raises(HTTPException):
        await history.finish(cid, second, result(second), 200)
    row = await history.stream_run(cid, second, "workflow.started", {"node": "qa"})
    assert (
        frames(second, cid, row.stream, row.status, row.result, row.finished_at)[-1]["type"]
        == "run.cancelled"
    )
    await history.purge(cid)
    with pytest.raises(HTTPException):
        await history.stream_run(cid, second)


@pytest.mark.integration
async def test_history_replay_feedback_and_immediate_purge(history: ConversationService) -> None:
    from uuid import UUID

    identity = UUID((await history.create())["id"])
    request = submission(query="Contact person@example.com about job status")
    run_id, cached, _ = await history.begin(identity, request)
    assert cached is None
    payload = await history.finish(identity, run_id, result(run_id), 200)
    restarted = ConversationService(history.sessions, history.settings)
    assert (await restarted.begin(identity, request))[1] == payload
    with pytest.raises(HTTPException) as changed:
        await history.begin(identity, submission(query="different request"))
    assert changed.value.status_code == 409
    messages = await restarted.messages(identity, 0, 50)
    assert "person@example.com" not in str(messages)
    assert "[EMAIL_REDACTED]" in str(messages)
    message_id = UUID(payload["message_id"])
    await history.feedback(identity, message_id, FeedbackRequest(positive=True, comment="Useful"))
    await history.feedback(
        identity, message_id, FeedbackRequest(positive=False, comment="Incomplete")
    )
    async with history.sessions.begin() as session:
        assert await session.scalar(select(func.count()).select_from(Feedback)) == 1
    await history.purge(identity)
    async with history.sessions.begin() as session:
        for model in (Conversation, Message, WorkflowRun, Citation, Feedback):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.integration
async def test_progress_pair_survives_restart_and_respects_cancellation(
    history: ConversationService,
) -> None:
    import subprocess
    import sys
    from uuid import UUID

    from app.services.stream_events import frames, timestamp

    cid = UUID((await history.create())["id"])
    rid, _, _ = await history.begin(cid, submission("pair"), streaming=True)
    pair = tuple(
        {"kind": kind, "data": {"node": "triage"}, "at": timestamp()}
        for kind in ("workflow.started", "workflow.completed")
    )
    # Exit a separate worker without shutdown/finish. No in-process event queue
    # is available to the recovering service.
    worker = """
import asyncio, json, os, sys
from uuid import UUID
from app.core.config import get_settings
from app.db.session import create_database
from app.services.conversations import ConversationService
async def main():
    settings=get_settings()
    _, sessions=create_database(settings)
    service=ConversationService(sessions,settings)
    await service.stream_run(UUID(sys.argv[1]), UUID(sys.argv[2]), "workflow.completed", progress_pair=tuple(json.loads(sys.argv[3])))
    os._exit(0)
with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
    runner.run(main())
"""
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", worker, str(cid), str(rid), json.dumps(pair)],
        check=True,
        timeout=90,
    )
    reopened = ConversationService(history.sessions, history.settings)
    row = await reopened.stream_run(cid, rid)
    prior = frames(rid, cid, row.stream, row.status, row.result, row.finished_at)
    assert [f["type"] for f in prior] == ["run.accepted", "workflow.started", "workflow.completed"]
    async with history.sessions.begin() as session:
        await session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == rid)
            .values(lease_expires_at=now() - timedelta(seconds=1))
        )
    await reopened.maintenance()
    row = await reopened.stream_run(cid, rid)
    replay = frames(rid, cid, row.stream, row.status, row.result, row.finished_at)
    assert replay[:-1] == prior and replay[-1]["type"] == "run.interrupted"
    assert not row.result
    second, _, _ = await history.begin(cid, submission("pair-cancel"), streaming=True)
    await history.stream_run(cid, second, "cancellation.requested")
    row = await history.stream_run(cid, second, "workflow.completed", progress_pair=pair)
    assert row.status == "interrupted"
    assert not any(e["kind"].startswith("workflow.") for e in row.stream["events"])


@pytest.mark.integration
async def test_concurrent_idempotency_and_interrupted_run(history: ConversationService) -> None:
    from uuid import UUID

    identity = UUID((await history.create())["id"])
    outcomes = await asyncio.gather(
        history.begin(identity, submission()),
        history.begin(identity, submission()),
        return_exceptions=True,
    )
    assert sum(isinstance(value, tuple) for value in outcomes) == 1
    run_id = next(value[0] for value in outcomes if isinstance(value, tuple))
    async with history.sessions.begin() as session:
        await session.execute(
            update(WorkflowRun).values(lease_expires_at=now() - timedelta(seconds=1))
        )
    await history.maintenance()
    assert (await history.read_run(identity, run_id))["status"] == "interrupted"
    with pytest.raises(HTTPException):
        await history.finish(identity, run_id, result(run_id), 200)
    assert len(await history.messages(identity, 0, 50)) == 1


@pytest.mark.integration
async def test_disconnect_after_commit_replays_one_answer_at_capacity(history: ConversationService):
    from uuid import UUID

    from app.agents.config import OrchestrationSettings
    from app.agents.graph import Orchestrator
    from app.api.v1.streams import delivery

    from .test_orchestration import Backend, Store

    cid, key = UUID((await history.create())["id"]), uuid4()
    turn = submission(str(key), "Portal login problem")
    args = {"streaming": True, "context": False, "regenerate": None}
    reserved = await history.reserve_run(cid, turn, **args)
    first = delivery(history, cid, reserved.id, 0, reserved)
    assert "run.accepted" in await anext(first)
    with pytest.raises(HTTPException) as busy:
        await history.reserve_run(cid, turn, allow_new=False, **args)
    assert busy.value.detail["run_id"] == str(reserved.id)
    with pytest.raises(HTTPException) as new_turn:
        await history.reserve_run(cid, submission("another"), allow_new=False, **args)
    assert new_turn.value.status_code == 429
    backend = Backend()
    graph = Orchestrator(OrchestrationSettings(_env_file=None, enabled=True))
    answer, status = await graph.run(
        turn.request, Store(), backend.service(), run_id=str(reserved.id)
    )
    assert answer.outcome == "answered"
    await history.finish(cid, reserved.id, answer, status)
    await first.aclose()
    saved = await history.stream_for_request(cid, key)
    replay = "".join([f async for f in delivery(history, cid, saved.id, 0, saved)])
    assert "event: answer.delta" in replay and "event: run.completed" in replay
    assert (await history.reserve_run(cid, turn, allow_new=False, **args)).id == reserved.id
    assert len(await history.messages(cid, 0, 50)) == 2 and len(backend.calls) == 1
    await history.purge(cid)
    with pytest.raises(HTTPException) as deleted:
        await history.stream_for_request(cid, key)
    assert deleted.value.status_code == 404


@pytest.mark.integration
async def test_cloud_reservation_can_only_be_claimed_once(history: ConversationService):
    from uuid import UUID

    history.settings = history.settings.model_copy(update={"cloud_worker_name": "synthetic-worker"})
    cid = UUID((await history.create())["id"])
    rid, _, _ = await history.begin(cid, submission(), streaming=True)
    assert (cid, rid) in await history.pending_cloud_runs()
    claims = await asyncio.gather(
        history.claim_cloud_run(cid, rid), history.claim_cloud_run(cid, rid)
    )
    assert sum(item is not None for item in claims) == 1
    _, options = next(item for item in claims if item is not None)
    assert options["query"] == submission().request.query
    assert (cid, rid) not in await history.pending_cloud_runs()
    await history.purge(cid)
    assert await history.claim_cloud_run(cid, rid) is None


@pytest.mark.integration
async def test_retention_and_purge_during_work(history: ConversationService) -> None:
    from uuid import UUID

    identity = UUID((await history.create())["id"])
    run_id, _, _ = await history.begin(identity, submission())
    await history.purge(identity)
    with pytest.raises(HTTPException):
        await history.finish(identity, run_id, result(run_id), 200)
    with pytest.raises(HTTPException) as lost:
        await history.stream_run(identity, run_id)
    assert lost.value.status_code == 404
    expired = UUID((await history.create())["id"])
    async with history.sessions.begin() as session:
        await session.execute(
            update(Conversation)
            .where(Conversation.id == expired)
            .values(expires_at=now() - timedelta(seconds=1))
        )
    await history.maintenance()
    assert await history.list_conversations(0, 50) == []


@pytest.mark.integration
async def test_api_restart_replays_saved_answer_without_generation(
    history: ConversationService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import httpx

    from app.agents.dependencies import get_orchestrator
    from app.documents.dependencies import get_document_retriever
    from app.generation.dependencies import get_response_service
    from app.generation.schemas import ResponseResult
    from app.retrieval.dependencies import get_ticket_store

    calls = []

    class SyntheticGraph:
        async def run(self, *args, **kwargs):
            calls.append(kwargs["run_id"])
            response = ResponseResult.model_validate(
                {
                    "status": "answered",
                    "answer": "Inspect the job output. [S1]",
                    "claims": [
                        {
                            "text": "Inspect the job output.",
                            "evidence": [{"source_id": "S1", "quote": "Use the status command."}],
                        }
                    ],
                    "sources": [
                        {
                            "source_id": "S1",
                            "ticket_id": "synthetic-id",
                            "subject": "Job",
                            "customer_query": "Full source should not persist",
                            "resolution": "Unused",
                        }
                    ],
                    "reason": "supported_claims",
                    "provider": "groq",
                    "model": "synthetic",
                    "context_sha256": "a" * 64,
                    "llm_called": False,
                    "retrieval_mode": "synthetic",
                    "collection": "synthetic",
                    "retrieval_latency_ms": 0,
                    "generation_latency_ms": 0,
                    "total_latency_ms": 0,
                }
            )
            return result(kwargs["run_id"]).model_copy(
                update={"response": response, "outcome": "answered"}
            ), 200

    monkeypatch.setenv("PERSISTENCE_ENABLED", "true")
    get_settings.cache_clear()

    def application():
        app = create_app()
        app.dependency_overrides[get_orchestrator] = lambda: SyntheticGraph()
        app.dependency_overrides[get_response_service] = lambda: SimpleNamespace(
            settings=SimpleNamespace(provider="groq")
        )
        app.dependency_overrides[get_ticket_store] = lambda: object()
        app.dependency_overrides[get_document_retriever] = lambda: object()
        return app

    first = application()
    async with (
        first.router.lifespan_context(first),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=first), base_url="http://test"
        ) as client,
    ):
        created = await client.post("/api/v1/conversations")
        assert created.status_code == 201
        identity = created.json()["id"]
        path = f"/api/v1/conversations/{identity}"
        answer = await client.post(path + "/messages", json=submission().model_dump(mode="json"))
        assert answer.status_code == 200
        saved = answer.json()
        message_id = saved["message_id"]
        assert (
            await client.put(
                path + f"/messages/{message_id}/feedback",
                json={"positive": True, "comment": "Synthetic restart check"},
            )
        ).status_code == 204
    # Fresh engine, sessions and lifespan: no in-process result cache survives.
    second = application()
    async with (
        second.router.lifespan_context(second),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=second), base_url="http://test"
        ) as client,
    ):
        replay = await client.post(path + "/messages", json=submission().model_dump(mode="json"))
        assert replay.json() == saved
        assert len(calls) == 1
        assert len((await client.get(path + "/messages")).json()) == 2
        async with history.sessions.begin() as session:
            assert await session.scalar(select(func.count()).select_from(Citation)) == 1
            assert await session.scalar(select(func.count()).select_from(Feedback)) == 1
        assert (await client.delete(path)).status_code == 204
        assert (await client.get(path + "/messages")).status_code == 404
    get_settings.cache_clear()
