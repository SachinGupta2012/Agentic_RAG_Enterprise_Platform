"""Local tracing. SDK imports are needed only when the feature is enabled."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
    from opentelemetry.trace import Span, Tracer

_tracer: ContextVar[Tracer | None] = ContextVar("local_tracer", default=None)
_span: ContextVar[Span | None] = ContextVar("local_span", default=None)
_request_start: ContextVar[float | None] = ContextVar("request_start", default=None)

# Only pass server-owned codes and measurements at call sites.
_FIELDS = frozenset(
    {
        "method",
        "route",
        "status",
        "run_id",
        "stream_trace_id",
        "node",
        "outcome",
        "reason",
        "attempt",
        "provider",
        "mode",
        "candidates",
        "hits",
        "citations",
        "qa_failed",
        "failed_checks",
        "total_tokens",
        "replay",
        "cache_hit",
        "stage",
        "branch",
        "owners",
        "corpus",
        "source_count",
        "part",
        "claim_index",
        "drafts",
        "tokens_reserved",
        "reported_tokens",
        "usage_reports",
        "investigations",
        "repairs_skipped_budget",
        "progress_observer_ms",
        "partial_parts",
        "unanswered_parts",
        "answered_parts",
        "claims_generated",
        "claims_accepted",
        "generator_abstained",
        "missing_count",
        "retry_after",
        "prompt_version",
        "graph_version",
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "langfuse.observation.type",
    }
)


def local_provider() -> TracerProvider:
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    from app.core.config import get_settings
    from app.observability.metrics import OperationalMetrics, metric_provider

    settings = get_settings()
    resource = Resource({"service.name": "agentic-rag-api"})
    provider = TracerProvider(resource=resource, sampler=ALWAYS_ON, shutdown_on_exit=False)

    # One searchable line per span. Export off the request path with a bounded queue.
    def format_span(record: ReadableSpan) -> str:
        return record.to_json(indent=None) + "\n"

    exporter: SpanExporter
    endpoint = ""
    if settings.observability_export == "collector":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        endpoint = f"http://127.0.0.1:{settings.observability_collector_port}"
        exporter = OTLPSpanExporter(endpoint=endpoint + "/v1/traces", timeout=2)
    else:
        exporter = ConsoleSpanExporter(formatter=format_span)
    meters = metric_provider(resource, endpoint)
    provider.add_span_processor(BatchSpanProcessor(exporter, meter_provider=meters))
    provider.add_span_processor(OperationalMetrics(meters))
    return provider


@contextmanager
def use_tracer(tracer: Tracer | None) -> Iterator[None]:
    token = _tracer.set(tracer)
    try:
        yield
    finally:
        _tracer.reset(token)


def fields(**values: str | int | float | bool | None) -> None:
    current = _span.get()
    if current is not None:
        for key, value in values.items():
            if key in _FIELDS and value is not None:
                current.set_attribute(key, value)


def event(name: str) -> None:
    current = _span.get()
    if current is not None:
        start = _request_start.get()
        attributes = {"elapsed_ms": round((time.monotonic() - start) * 1000, 2)} if start else {}
        current.add_event(name, attributes)


def evidence_stage(
    stage: str, ids: Iterable[str], *, branch: int | None = None, sizes: Iterable[int] | None = None
) -> None:
    """Join selection stages without exporting identifiers, source paths or business text."""
    if _tracer.get() is None:
        return
    unique = list(dict.fromkeys(ids))
    with span("evidence.stage"):
        fields(stage=stage, source_count=len(unique), branch=branch)
        current = _span.get()
        if current is not None and unique:
            current.set_attribute(
                "source_keys", [hashlib.sha256(i.encode()).hexdigest()[:24] for i in unique[:64]]
            )
            if sizes is not None:
                current.set_attribute("source_chars", tuple(sizes)[:64])


def claim_rejection(index: int, code: str, owner: str) -> None:
    # Codes here are constants from the application validators, never exception text.
    if _tracer.get() is not None:
        with span("validation.rejection"):
            fields(
                claim_index=index, reason=code, part=owner if re.fullmatch(r"P\d+", owner) else None
            )


def error() -> None:
    if (current := _span.get()) is not None:
        from opentelemetry.trace import StatusCode

        current.set_status(StatusCode.ERROR)


@contextmanager
def span(name: str, *, server: bool = False) -> Iterator[None]:
    tracer = _tracer.get()
    if tracer is None:
        yield
        return
    from opentelemetry.trace import SpanKind

    with tracer.start_as_current_span(
        name,
        kind=SpanKind.SERVER if server else SpanKind.INTERNAL,
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        token = _span.set(current)
        try:
            yield
        except HTTPException as exc:
            fields(status=exc.status_code)
            if exc.status_code >= 500:
                error()
            raise
        except Exception:
            error()
            raise
        finally:
            _span.reset(token)


@asynccontextmanager
async def async_span(name: str) -> AsyncIterator[None]:
    with span(name):
        yield


class RequestTracing:
    """Trace route templates and response codes without inspecting headers or bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        tracer = getattr(scope["app"].state, "local_tracer", None)
        if scope["type"] != "http" or tracer is None:
            await self.app(scope, receive, send)
            return

        disconnected = False
        response_started = False
        response_complete = False

        def mark_disconnect() -> None:
            nonlocal disconnected
            if not disconnected and not response_complete:
                event("http.disconnected")
                disconnected = True

        async def receive_request() -> Message:
            message = await receive()
            if message["type"] == "http.disconnect":
                mark_disconnect()
            return message

        async def send_response(message: Message) -> None:
            nonlocal response_started, response_complete
            if message["type"] == "http.response.start":
                response_started = True
                fields(status=message["status"])
                if message["status"] >= 500:
                    error()
            try:
                await send(message)
                if message["type"] == "http.response.body" and not message.get("more_body"):
                    response_complete = True
            except OSError:
                mark_disconnect()
                raise

        start = _request_start.set(time.monotonic())
        try:
            with use_tracer(tracer), span("http.request", server=True):
                method = scope["method"]
                fields(
                    method=method
                    if method in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}
                    else "OTHER"
                )
                try:
                    await self.app(scope, receive_request, send_response)
                except Exception:
                    if not response_started:
                        fields(status=500)
                    raise
                finally:
                    fields(route=getattr(scope.get("route"), "path", "unmatched"))
        finally:
            _request_start.reset(start)
