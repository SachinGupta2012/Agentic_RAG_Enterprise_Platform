"""Local OpenTelemetry acceptance checks using a synthetic API, store and provider."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agents.config import OrchestrationSettings
from app.agents.dependencies import get_orchestrator
from app.agents.graph import Orchestrator
from app.core.config import get_settings
from app.documents.dependencies import get_document_retriever
from app.generation.dependencies import get_response_service
from app.observability import fields, span
from app.retrieval.dependencies import get_ticket_store
from app.services.conversations import result_snapshot
from app.services.stream_events import new_stream

from .test_orchestration import RESOLUTION, Backend, Store


@pytest.fixture
def traced(monkeypatch):
    sdk = pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = sdk.TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(main, "local_provider", lambda: provider)
    monkeypatch.setenv("OBSERVABILITY_ENABLED", "true")
    get_settings.cache_clear()
    return main.create_app(), exporter


def test_request_privacy_and_disabled_storage(traced):
    app, exporter = traced
    with TestClient(app) as client:
        result = client.get(
            "/api/v1/conversations?q=PRIVATE_SEARCH", headers={"authorization": "PRIVATE_KEY"}
        )
        assert result.status_code == 503
        assert client.get("/PRIVATE_PATH").status_code == 404
    disabled, unmatched = exporter.get_finished_spans()
    assert disabled.attributes["reason"] == "persistence_disabled"
    assert disabled.attributes["status"] == 503
    assert unmatched.attributes["route"] == "unmatched"
    assert "PRIVATE" not in disabled.to_json() + unmatched.to_json()


def synthetic_stream(app):
    cid, rid = uuid4(), uuid4()
    row = SimpleNamespace(
        id=rid, stream=new_stream(), status="running", finished_at=None, result=None
    )
    history = SimpleNamespace(
        settings=SimpleNamespace(
            stream_max_workers=4,
            stream_max_clients=10,
            stream_poll_seconds=0.001,
            stream_heartbeat_seconds=5,
        ),
        reserve_run=AsyncMock(return_value=deepcopy(row)),
    )

    async def read(_cid, _rid, kind="", data=None, *, progress_pair=()):
        if kind == "fail":
            row.status = "failed"
        elif progress_pair:
            row.stream["events"].extend(deepcopy(progress_pair))
        elif kind:
            row.stream["events"].append({"kind": kind, "at": None, "data": data or {}})
        # Each database read returns a detached snapshot, including its status.
        return deepcopy(row)

    async def commit(_cid, _rid, result, status):
        row.result = {"message_id": str(uuid4()), "result": result_snapshot(result)[0]}
        row.status = "completed"

    history.stream_run = read
    history.finish = AsyncMock(side_effect=commit)
    backend, store = Backend(), Store()
    app.dependency_overrides[get_orchestrator] = lambda: Orchestrator(
        OrchestrationSettings(_env_file=None, enabled=True)
    )
    app.dependency_overrides[get_ticket_store] = lambda: store
    app.dependency_overrides[get_response_service] = backend.service
    app.dependency_overrides[get_document_retriever] = object
    return history, backend, store, row, cid, rid


def test_stream_trace_follows_worker_and_replay(traced):
    app, exporter = traced
    history, backend, store, row, cid, rid = synthetic_stream(app)
    with TestClient(app) as client:
        app.state.conversations = history
        path = f"/api/v1/conversations/{cid}"
        request = {"idempotency_key": "synthetic", "request": {"query": "Portal login problem"}}
        first = client.post(path + "/messages/stream", json=request)
        assert first.status_code == 200 and "event: answer.delta" in first.text
        assert client.get(path + f"/runs/{rid}/events").text == first.text
        history.reserve_run.return_value = deepcopy(row)
        assert client.post(path + "/messages/stream", json=request).text == first.text
    spans = exporter.get_finished_spans()
    requests = [s for s in spans if s.name == "http.request"]
    assert [s.attributes["replay"] for s in requests] == [False, True, True]
    assert all(s.attributes["stream_trace_id"] == row.stream["trace_id"] for s in requests)
    worker = next(s for s in spans if s.name == "workflow.worker")
    assert worker.attributes["run_id"] == str(rid)
    assert worker.parent.span_id == requests[0].context.span_id
    nodes = [s for s in spans if s.name.startswith("workflow.")]
    assert all(s.context.trace_id == worker.context.trace_id for s in nodes)
    (attempt,) = [s for s in spans if s.name == "generation.http_attempt"]
    resolution = next(s for s in spans if s.name == "workflow.resolution")
    generation = next(s for s in spans if s.name == "generation.draft")
    assert attempt.parent.span_id == generation.context.span_id
    assert generation.parent.span_id == resolution.context.span_id
    stages = {
        s.attributes["stage"]: s.attributes.get("source_keys")
        for s in spans
        if s.name == "evidence.stage"
    }
    assert stages["ticket_ranked"] == stages["prompt_delivered"] == stages["claim_citations"]
    assert len(backend.calls) == len(store.requests) == history.finish.await_count == 1
    events = [e.name for e in requests[0].events]
    assert events == [
        "stream.first_event_sent",
        "stream.first_answer_sent",
        "stream.delivery_completed",
    ]
    assert all(e.attributes["elapsed_ms"] >= 0 for e in requests[0].events)
    output = "".join(s.to_json() for s in spans)
    assert all(value not in output for value in [RESOLUTION, "Portal login problem", "fake-secret"])


def test_export_failure_preserves_success_and_sanitizes_error(traced, monkeypatch):
    app, exporter = traced
    stored = []

    @app.post("/synthetic")
    def write():
        with span("persistence.finish"):
            stored.append(True)
            fields(query="PRIVATE_QUERY")
        return {"saved": True}

    @app.get("/synthetic-failure")
    def fail():
        with span("persistence.finish"):
            raise RuntimeError("PRIVATE_DRIVER_TEXT")

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/synthetic-failure").status_code == 500
        for record in exporter.get_finished_spans():
            assert "PRIVATE" not in record.to_json()
            assert record.status.status_code.name == "ERROR"
        monkeypatch.setattr(exporter, "export", lambda _: 1 / 0)
        assert client.post("/synthetic").json() == {"saved": True}
        assert stored == [True]


def test_database_write_failure_is_distinguishable_from_disabled_storage(traced):
    from sqlalchemy.exc import OperationalError

    app, exporter = traced
    with TestClient(app) as client:
        app.state.conversations = SimpleNamespace(
            create=AsyncMock(side_effect=OperationalError("PRIVATE_STATEMENT", {}, Exception()))
        )
        assert client.post("/api/v1/conversations").status_code == 503
    (record,) = exporter.get_finished_spans()
    assert record.attributes["reason"] == "storage_unavailable"
    assert "PRIVATE" not in record.to_json()


def test_startup_failure_flushes_safe_diagnostics(traced, monkeypatch):
    from app.db import lifecycle

    app, exporter = traced
    monkeypatch.setenv("PERSISTENCE_ENABLED", "true")
    get_settings.cache_clear()
    engine = SimpleNamespace(dispose=AsyncMock())
    monkeypatch.setattr(lifecycle, "create_database", lambda _: (engine, None))
    monkeypatch.setattr(
        lifecycle.ConversationService,
        "maintenance",
        AsyncMock(side_effect=RuntimeError("PRIVATE_CONNECTION")),
    )
    with pytest.raises(RuntimeError, match="Persistence initialization failed"), TestClient(app):
        pytest.fail("Startup should fail before serving traffic")
    startup = next(s for s in exporter.get_finished_spans() if s.name == "persistence.startup")
    assert startup.status.status_code.name == "ERROR"
    assert "PRIVATE_CONNECTION" not in startup.to_json()
    engine.dispose.assert_awaited_once()


def test_abstention_replay_has_no_first_answer_time(traced):
    app, exporter = traced
    row = SimpleNamespace(
        stream=new_stream(),
        status="completed",
        finished_at=None,
        result={
            "message_id": str(uuid4()),
            "result": {
                "outcome": "escalated",
                "reason": "no_usable_evidence",
                "total_latency_ms": 2,
            },
        },
    )
    with TestClient(app) as client:
        app.state.conversations = SimpleNamespace(
            stream_run=AsyncMock(return_value=row),
            settings=SimpleNamespace(stream_max_clients=3),
        )
        reply = client.get(f"/api/v1/conversations/{uuid4()}/runs/{uuid4()}/events")
        assert reply.status_code == 200 and "run.completed" in reply.text
    (record,) = exporter.get_finished_spans()
    assert "stream.first_answer_sent" not in [e.name for e in record.events]
