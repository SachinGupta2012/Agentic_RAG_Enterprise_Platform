"""Replay the supplied live-chat cohort using normal HTTP/SSE and scoped free-tier calls."""

import argparse
import asyncio
import hashlib
import json
import socket
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.agents.dependencies import get_orchestrator
from app.core.config import get_settings
from app.documents.answering import example_sources
from app.generation.config import get_generation_settings
from app.generation.coverage import CoverageProbe, coverage_probes
from app.generation.service import review_chunk_ids, review_trace
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1] / "docs/validation/live30"


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines() if line]


def scoped_case_ids(path):
    """Select every run whose captured document locators match a named example."""
    selected = set()
    for case in rows(path):
        for attempt in case["attempts"]:
            ctx = attempt["context"]
            locators = [
                {"source": s["customer_query"].partition(" | ")[0]}
                for s in ctx["sources"]
                if s["ticket_id"].startswith("DOC:")
            ]
            if any(example_sources(p["text"], locators) for p in ctx.get("request_parts", [])):
                selected.add(case["id"])
    return selected


async def run(
    output,
    limit,
    scope_replay=None,
    probes_path=None,
    supplied_cases=None,
    observe=None,
    resume_supplied=False,
):
    settings = get_generation_settings()
    if settings.provider != "groq" or not get_settings().persistence_enabled:
        raise ValueError("Groq and application persistence must be enabled")
    if supplied_cases is None:
        for line in (ROOT / "baseline.sha256").read_text().splitlines():
            digest, name = line.split()
            if (
                hashlib.sha256((ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                != digest
            ):
                raise ValueError("Frozen baseline checksum mismatch")
        complete = {r["id"] for r in rows(output)} if output.exists() else set()
        cases = [
            r
            for name in ("baseline.jsonl", "regressions.jsonl")
            for r in rows(ROOT / name)
            if r["id"] not in complete
        ]
    else:
        if resume_supplied and (
            not output.resolve().is_relative_to(ROOT.parents[2] / "data" / "interim")
            or not output.with_suffix(".manifest.json").exists()
        ):
            raise ValueError("Resume requires a matching manifest under data/interim")
        if (
            (
                not resume_supplied
                and (output.exists() or output.with_suffix(".manifest.json").exists())
            )
            or scope_replay
            or probes_path
        ):
            raise ValueError("Supplied prompts require a new output and no evaluation-file inputs")
        cases = list(supplied_cases)
        if not cases or len({r["id"] for r in cases}) != len(cases):
            raise ValueError("Supply nonempty cases with unique IDs")
    if limit:
        cases = cases[:limit]
    if scope_replay:
        selected = scoped_case_ids(scope_replay)
        cases = [r for r in cases if r["id"] in selected]
    if not cases:
        return
    # Refuse to combine measurements from two different runtime implementations.
    fingerprint = hashlib.sha256()
    for path in sorted((ROOT.parents[2] / "backend/app").rglob("*.py")):
        fingerprint.update(path.read_bytes().replace(b"\r\n", b"\n"))
    manifest = {
        "runtime_sha256": fingerprint.hexdigest(),
        "model": settings.groq_model,
        "context_chars": settings.context_chars,
        "tpm": settings.tokens_per_minute,
        "max_output_tokens": settings.max_output_tokens,
    }
    manifest_path = output.with_suffix(".manifest.json")
    if supplied_cases is not None:
        manifest["supplied_prompts_sha256"] = hashlib.sha256(
            json.dumps(cases, sort_keys=True).encode()
        ).hexdigest()
    if probes_path:
        manifest["coverage_probes_sha256"] = hashlib.sha256(probes_path.read_bytes()).hexdigest()
    if manifest_path.exists():
        if json.loads(manifest_path.read_text()) != manifest:
            raise ValueError("Candidate runtime or settings differ; choose a new output")
    else:
        with manifest_path.open("x") as f:
            json.dump(manifest, f, indent=2)
    if resume_supplied and output.exists():
        completed = [r["id"] for r in rows(output)]
        if len(completed) != len(set(completed)) or completed != [
            r["id"] for r in cases[: len(completed)]
        ]:
            raise ValueError("Saved submissions are not an ordered prefix of the frozen run")
        cases = cases[len(completed) :]
        if not cases:
            return
    trace = []
    definitions = rows(probes_path) if probes_path else []
    probes = []
    graph = get_orchestrator()

    class ObservedGraph:
        async def run(self, *args, **kwargs):
            token = review_trace.set(trace)
            chunk_token = review_chunk_ids.set({})
            coverage_token = coverage_probes.set(tuple(probes))
            try:
                return await graph.run(*args, **kwargs)
            finally:
                review_trace.reset(token)
                review_chunk_ids.reset(chunk_token)
                coverage_probes.reset(coverage_token)

    app = create_app()
    local_spans = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(local_spans))
    app.dependency_overrides[get_orchestrator] = ObservedGraph
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/api/v1/conversations"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(60):
                while not server.started:
                    if task.done():
                        raise RuntimeError("Local API startup failed")
                    await asyncio.sleep(0.05)
            app.state.local_tracer = provider.get_tracer("local-quality-comparison")
            async with httpx.AsyncClient(timeout=150, trust_env=False) as client:
                created = await client.post(url)
                created.raise_for_status()
                conversation = url + "/" + created.json()["id"]
                try:
                    for index, case in enumerate(cases):
                        trace.clear()
                        probes[:] = [
                            CoverageProbe(r["evidence"], r["answer"], r.get("part", ""))
                            for r in definitions
                            if r["id"] == case["id"]
                        ]
                        if supplied_cases is not None:
                            probes.extend(
                                CoverageProbe(p["evidence"], p["answer"])
                                for p in case.get("probes", [])
                            )
                        local_spans.clear()
                        start = time.perf_counter()
                        timing = {}
                        key = str(uuid4())
                        body = {
                            "idempotency_key": key,
                            "request": {"query": case["query"]},
                            "use_context": False,
                        }
                        async with client.stream(
                            "POST", conversation + "/messages/stream", json=body
                        ) as response:
                            response.raise_for_status()
                            timing["headers_ms"] = round((time.perf_counter() - start) * 1000)
                            rid = response.headers["x-run-id"]
                            async for line in response.aiter_lines():
                                if not line.startswith("data: "):
                                    continue
                                frame = json.loads(line[6:])
                                ms = round((time.perf_counter() - start) * 1000)
                                timing.setdefault("first_event_ms", ms)
                                if frame["type"] == "answer.delta":
                                    timing.setdefault("first_answer_ms", ms)
                                if frame["type"] == "workflow.started":
                                    timing.setdefault("first_workflow_event_ms", ms)
                        timing["delivery_ms"] = round((time.perf_counter() - start) * 1000)
                        lookup = await client.get(conversation + "/runs/" + rid)
                        lookup.raise_for_status()
                        saved = lookup.json()
                        result = (saved["result"] or {}).get("result") or {}
                        stage_trace = [
                            {
                                "query_id": case["id"],
                                "attempt": n,
                                "selected_chunk_ids": a["selected_chunk_ids"],
                                # Unedited model draft except for existing local PII redaction.
                                "raw_generator_output": a.get("draft"),
                                "generator_abstained": a["generator_abstained"],
                                "validator_status": a["validator_status"],
                                "validator_reason": a["validator_reason"],
                            }
                            for n, a in enumerate(trace, 1)
                        ] or [
                            {
                                "query_id": case["id"],
                                "attempt": 0,
                                "selected_chunk_ids": [],
                                "raw_generator_output": None,
                                "generator_abstained": None,
                                "validator_status": "NOT_RUN",
                                "validator_reason": result.get("reason"),
                            }
                        ]
                        record = {
                            "id": case["id"],
                            "run": rid,
                            "status": saved["status"],
                            "timing": timing,
                            "result": result,
                            "attempts": trace,
                            "stage_trace": stage_trace,
                            "coverage_probes": [
                                {
                                    "stages": sorted(p.stages),
                                    "finding": p.finding(),
                                    "repair_limited": p.repair_limited,
                                }
                                for p in probes
                            ],
                            "spans_ms": [
                                {
                                    "name": s.name,
                                    "ms": round((s.end_time - s.start_time) / 1e6, 2),
                                    "cache_hit": (s.attributes or {}).get("cache_hit"),
                                }
                                for s in local_spans.get_finished_spans()
                            ],
                        }
                        with output.open("a", encoding="utf8", newline="\n") as f:
                            f.write(json.dumps(record, ensure_ascii=False) + "\n")
                        print(case["id"], result.get("reason", saved["status"]), timing, flush=True)
                        if observe:
                            observe(case, record)
                        # Wait for the previous reservations to age out even after recovery.
                        if index + 1 < len(cases):
                            end_times = [
                                s.end_time
                                for s in local_spans.get_finished_spans()
                                if s.name == "generation.http_attempt" and s.end_time is not None
                            ]
                            elapsed = (time.time_ns() - max(end_times)) / 1e9 if end_times else 0
                            await asyncio.sleep(
                                max(
                                    0,
                                    61 - elapsed
                                    if result.get("counters", {}).get("llm_http_attempts")
                                    else 0,
                                    result.get("retry_after") or 0,
                                )
                            )
                finally:
                    (await client.delete(conversation)).raise_for_status()
        finally:
            server.should_exit = True
            await task
            provider.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--scope-replay", type=Path)
    parser.add_argument(
        "--coverage-probes", type=Path, help="Optional reviewed lexical anchors in JSONL."
    )
    args = parser.parse_args()
    if args.output.resolve().name in {"baseline.jsonl", "historical.jsonl", "regressions.jsonl"}:
        parser.error("Choose a new candidate output")
    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        runner.run(run(args.output, args.limit, args.scope_replay, args.coverage_probes))
