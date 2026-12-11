"""Operational measurements from completed, unsampled application spans."""

from __future__ import annotations

import logging

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    ConsoleMetricExporter,
    MetricExporter,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor
from opentelemetry.trace import StatusCode


def metric_provider(resource: Resource, endpoint: str) -> MeterProvider:
    exporter: MetricExporter
    if endpoint:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter

        exporter = OTLPMetricExporter(endpoint=endpoint + "/v1/metrics", timeout=2)
    else:
        exporter = ConsoleMetricExporter(formatter=lambda data: data.to_json(indent=None) + "\n")
    return MeterProvider(
        resource=resource,
        shutdown_on_exit=False,
        metric_readers=[PeriodicExportingMetricReader(exporter, export_interval_millis=30_000)],
        views=[
            View(
                instrument_name="support.duration",
                aggregation=ExplicitBucketHistogramAggregation(
                    [0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 20, 25, 30, 60, 120]
                ),
            )
        ],
    )


class OperationalMetrics(SpanProcessor):
    def __init__(self, provider: MeterProvider) -> None:
        self.provider = provider
        meter = provider.get_meter("support.operational")
        self.duration = meter.create_histogram("support.duration", unit="s")
        self.runs = meter.create_counter("support.runs")
        self.operations = meter.create_counter("support.operations")
        self.tokens = meter.create_counter("support.tokens")
        self.evidence = meter.create_histogram("support.evidence.sources")
        self.claims = meter.create_counter("support.claims")

    def on_end(self, span: ReadableSpan) -> None:
        try:
            self._record(span)
        except Exception:
            # This processor runs on the request thread; instrumentation must fail open.
            logging.getLogger(__name__).warning("operational_metric_record_failed")

    def _record(self, span: ReadableSpan) -> None:
        a = span.attributes or {}
        name = span.name
        if span.start_time is None or span.end_time is None:
            return
        elapsed = (span.end_time - span.start_time) / 1e9
        if name == "workflow.run":
            default = "stopped" if a.get("status") == 409 else "execution_error"
            outcome = str(a.get("outcome", default))
            if outcome == "answered" and (a.get("partial_parts") or a.get("unanswered_parts")):
                outcome = "partial"
            self.runs.add(1, {"outcome": outcome, "reason": str(a.get("reason", default))})
            self.duration.record(elapsed, {"stage": "workflow"})
            for key in ("investigations", "repairs_skipped_budget"):
                self.operations.add(int(str(a.get(key, 0))), {"operation": key})
            if "progress_observer_ms" in a:
                self.duration.record(
                    float(str(a["progress_observer_ms"])) / 1000, {"stage": "progress_wait"}
                )
            if a.get("reason") == "provider_quota" and a.get("retry_after") is not None:
                self.duration.record(float(str(a["retry_after"])), {"stage": "provider_cooldown"})
            for key in ("tokens_reserved", "reported_tokens"):
                if key in a and (key != "reported_tokens" or a.get("usage_reports")):
                    self.tokens.add(int(str(a[key])), {"kind": key})
        elif name.startswith("persistence.") or name in {
            "generation.http_attempt",
            "retrieval.document_candidates",
            "retrieval.rerank",
            "retrieval.ticket",
            "workflow.retrieval",
            "workflow.resolution",
            "workflow.qa",
        }:
            self.duration.record(elapsed, {"stage": name})
            if name == "generation.http_attempt":
                self.operations.add(1, {"operation": "provider_attempt"})
            if name.startswith("persistence.") and span.status.status_code == StatusCode.ERROR:
                self.operations.add(1, {"operation": "storage_error", "stage": name})
        elif name == "evidence.stage":
            self.evidence.record(int(str(a.get("source_count", 0))), {"stage": str(a["stage"])})
        elif name == "validation.rejection":
            self.claims.add(1, {"decision": "rejected", "reason": str(a["reason"])})
        elif name == "generation.draft":
            for key in ("claims_generated", "claims_accepted"):
                if key in a:
                    self.claims.add(int(str(a[key])), {"decision": key})
        for event in span.events:
            if event.name in {
                "stream.first_event_sent",
                "stream.first_answer_sent",
                "stream.delivery_completed",
            }:
                self.duration.record(
                    float(str((event.attributes or {}).get("elapsed_ms", 0))) / 1000,
                    {"stage": event.name, "replay": bool(a.get("replay"))},
                )
            if event.name in {
                "http.disconnected",
                "stream.reconnected",
                "cancellation.requested",
                "cancellation.confirmed",
            }:
                self.operations.add(1, {"operation": event.name})

    def shutdown(self) -> None:
        self.provider.shutdown()
