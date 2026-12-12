"""Offline metrics and optional real Collector transport checks with synthetic data."""

import gzip
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.observability import event, fields, local_provider, span, use_tracer

from .test_orchestration import Backend, Store, run


async def test_trace_locates_missing_comparison_branch_and_provider_failure():
    sdk = pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    class OneCase(Store):
        def search(self, request):
            self.empty = "cobalt" in request.query.lower()
            return super().search(request)

    exporter = InMemorySpanExporter()
    provider = sdk.TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        with use_tracer(provider.get_tracer("app")):
            await run(
                store=OneCase(delay=0.01),
                query="Compare the support recommendations for the amber inlet and the cobalt relay.",
            )
            await run(backend=Backend(statuses=[429]))
        spans = exporter.get_finished_spans()
        pools = [
            s.attributes
            for s in spans
            if s.name == "evidence.stage" and s.attributes["stage"] == "ticket_candidates"
        ]
        assert any(p["branch"] == 0 and p["source_count"] for p in pools)
        assert any(p["branch"] == 1 and not p["source_count"] for p in pools)
        assert any(
            s.name == "workflow.retrieval" and s.end_time - s.start_time >= 10_000_000
            for s in spans
        )
        limited = next(
            s
            for s in spans
            if s.name == "workflow.run" and s.attributes["reason"] == "provider_quota"
        )
        assert limited.attributes["retry_after"] == 91
        assert any(
            s.context.trace_id == limited.context.trace_id
            and s.name == "generation.http_attempt"
            and s.attributes["status"] == 429
            for s in spans
        )
    finally:
        provider.shutdown()


async def test_metrics_reconcile_with_workflow_and_replay():
    sdk = pytest.importorskip("opentelemetry.sdk.metrics")
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.trace import TracerProvider

    from app.observability.metrics import OperationalMetrics

    reader = InMemoryMetricReader()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(
        OperationalMetrics(sdk.MeterProvider(metric_readers=[reader], shutdown_on_exit=False))
    )
    try:
        with use_tracer(provider.get_tracer("app")):
            answered, _, _, _ = await run()
            unavailable, _, _, _ = await run(backend=Backend(statuses=[429]))
            with span("http.request"):
                fields(replay=True)
                event("stream.reconnected")
        data = reader.get_metrics_data()
        points = {
            m.name: m.data.data_points
            for r in data.resource_metrics
            for scope in r.scope_metrics
            for m in scope.metrics
        }
        assert {p.attributes["outcome"]: p.value for p in points["support.runs"]} == {
            "answered": 1,
            "unavailable": 1,
        }
        assert {p.attributes["kind"]: p.value for p in points["support.tokens"]} == {
            key: sum(r.counters[key] for r in (answered, unavailable))
            for key in ("reported_tokens", "tokens_reserved")
        }
        ops = {p.attributes["operation"]: p.value for p in points["support.operations"]}
        assert ops["provider_attempt"] == 2 and ops["stream.reconnected"] == 1
        assert not any(
            "id" in attr for rows in points.values() for p in rows for attr in p.attributes
        )
    finally:
        provider.shutdown()


async def test_rejected_otlp_export_isolated_from_generation(monkeypatch):
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http")
    attempted = []

    class Rejected(BaseHTTPRequestHandler):
        def do_POST(self):
            attempted.append(self.path)
            self.send_response(401)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Rejected) as sink:
        thread = threading.Thread(target=sink.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("OBSERVABILITY_EXPORT", "collector")
        monkeypatch.setenv("OBSERVABILITY_COLLECTOR_PORT", str(sink.server_port))
        get_settings.cache_clear()
        provider = local_provider()
        try:
            with use_tracer(provider.get_tracer("app")):
                result, status, _, backend = await run()
            assert status == 200 and result.outcome == "answered" and len(backend.calls) == 1
        finally:
            provider.shutdown()
            sink.shutdown()
            thread.join(timeout=3)
    assert any(u.endswith("/v1/traces") for u in attempted)
    assert any(u.endswith("/v1/metrics") for u in attempted)


@pytest.mark.parametrize("outage", ["stopped", "stalled"])
def test_collector_outage_allows_committed_sse(monkeypatch, outage):
    from contextlib import ExitStack

    from fastapi.testclient import TestClient

    from app.main import create_app

    from .test_local_tracing import synthetic_stream

    pytest.importorskip("opentelemetry.exporter.otlp.proto.http")
    entered, release = threading.Event(), threading.Event()

    class Stalled(BaseHTTPRequestHandler):
        def do_POST(self):
            entered.set()
            release.wait(5)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ExitStack() as stack:
        if outage == "stalled":
            sink = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Stalled))
            thread = threading.Thread(target=sink.serve_forever, daemon=True)
            thread.start()
            stack.callback(sink.shutdown)
            port = sink.server_port
        else:
            unused = stack.enter_context(socket.socket())
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        monkeypatch.setenv("OBSERVABILITY_ENABLED", "true")
        monkeypatch.setenv("OBSERVABILITY_EXPORT", "collector")
        monkeypatch.setenv("OBSERVABILITY_COLLECTOR_PORT", str(port))
        monkeypatch.setenv("OTEL_BSP_MAX_EXPORT_BATCH_SIZE", "1")
        get_settings.cache_clear()
        app = create_app()
        history, backend, _, _, cid, _ = synthetic_stream(app)
        with TestClient(app) as client:
            app.state.conversations = history
            try:
                assert client.get("/health").status_code == 200
                if outage == "stalled":
                    assert entered.wait(2)
                start = time.perf_counter()
                reply = client.post(
                    f"/api/v1/conversations/{cid}/messages/stream",
                    json={
                        "idempotency_key": "synthetic",
                        "request": {"query": "Portal login problem"},
                    },
                )
                elapsed = time.perf_counter() - start
                assert reply.status_code == 200 and "event: answer.delta" in reply.text
                assert history.finish.await_count == len(backend.calls) == 1
                assert elapsed < 2
                print(f"{outage} Collector, committed SSE received in {elapsed * 1000:.0f} ms")
            finally:
                release.set()


@pytest.mark.integration
async def test_real_collector_fanout(monkeypatch, tmp_path):
    executable = os.getenv("SUPPORT_TEST_COLLECTOR")
    if not executable:
        pytest.skip("Set SUPPORT_TEST_COLLECTOR to a local otelcol-contrib executable")
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http")
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
        ExportMetricsServiceRequest,
    )
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    received = []

    class Sink(BaseHTTPRequestHandler):
        def do_POST(self):
            content = self.rfile.read(int(self.headers["content-length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                content = gzip.decompress(content)
            received.append((self.path, self.headers.get("Authorization"), content))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Sink) as sink, socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", 0))
        port = port_probe.getsockname()[1]
        port_probe.close()
        thread = threading.Thread(target=sink.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{sink.server_port}"
        collector_env = {
            **os.environ,
            "GRAFANA_INSTANCE_ID": "fixture",
            "GRAFANA_API_TOKEN": "fixture",
            "GRAFANA_OTLP_ENDPOINT": endpoint + "/grafana",
            "LANGFUSE_HOST": endpoint,
            "LANGFUSE_PROJECT_ID": "fixture",
            "LANGFUSE_SECRET_KEY": "fixture",
        }
        config = Path(__file__).resolve().parents[2] / "monitoring" / "collector.yaml"
        with (tmp_path / "collector.log").open("w") as log:
            proc = subprocess.Popen(
                [
                    executable,
                    "--config",
                    str(config),
                    f"--set=receivers.otlp.protocols.http.endpoint=127.0.0.1:{port}",
                    "--set=processors.probabilistic_sampler.sampling_percentage=100",
                    "--set=service.telemetry.metrics.level=none",
                ],
                env=collector_env,
                stdout=log,
                stderr=log,
            )
            try:
                for _ in range(80):
                    assert proc.poll() is None, "Collector failed to start"
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                            break
                    except OSError:
                        time.sleep(0.05)
                else:
                    pytest.fail("Local OTLP listener did not start")
                monkeypatch.setenv("OBSERVABILITY_EXPORT", "collector")
                monkeypatch.setenv("OBSERVABILITY_COLLECTOR_PORT", str(port))
                get_settings.cache_clear()
                provider = local_provider()
                try:
                    with use_tracer(provider.get_tracer("app")):
                        result, status, _, _ = await run()
                        with span("persistence.finish"):
                            fields(
                                query="PRIVATE_SENTINEL",
                                authorization="PRIVATE_HEADER",
                                answer="PRIVATE_ANSWER",
                            )
                    assert status == 200
                finally:
                    provider.shutdown()
                for _ in range(80):
                    if len({p for p, _, _ in received}) == 3:
                        break
                    time.sleep(0.05)
            finally:
                proc.terminate()
                proc.wait(timeout=10)
                sink.shutdown()
                thread.join(timeout=3)
    traces = {}
    metrics = set()
    for path, auth, body in received:
        assert all(
            x not in body
            for x in (
                b"PRIVATE_SENTINEL",
                b"PRIVATE_HEADER",
                b"PRIVATE_ANSWER",
                b"Clear the browser",
                b"Portal login",
                b"ticket-1",
            )
        )
        if path.endswith("/metrics"):
            assert path == "/grafana/v1/metrics" and auth.startswith("Basic ")
            for r in ExportMetricsServiceRequest.FromString(body).resource_metrics:
                metrics.update(m.name for s in r.scope_metrics for m in s.metrics)
        else:
            rows = traces.setdefault(path, [])
            for r in ExportTraceServiceRequest.FromString(body).resource_spans:
                rows.extend(span for s in r.scope_spans for span in s.spans)
            assert (
                auth == "Bearer fixture" if path.startswith("/api/") else auth.startswith("Basic ")
            )
    ai = traces["/api/public/otel/v1/traces"]
    ops = traces["/grafana/v1/traces"]
    assert any(s.name == "persistence.finish" for s in ops)
    assert all(s.name != "persistence.finish" for s in ai)
    assert len([s for s in ai if s.name == "generation.http_attempt"]) == 1
    assert {s.trace_id for s in ai} <= {s.trace_id for s in ops}
    assert any(
        a.key == "langfuse.observation.metadata.run_id" and a.value.string_value == result.run_id
        for s in ai
        for a in s.attributes
    )
    assert {"support.tokens", "support.runs", "support.evidence.sources"} <= metrics
