"""Validate three saved scenarios through the real Phase 4 API and graph.

Three requests use live read-only retrieval and Groq. A fourth replays the mixed
case's previously observed context/draft to isolate graph QA from changing context.
The replay is explicitly labelled and makes no external calls.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.agents.config import OrchestrationSettings
from app.agents.dependencies import get_orchestrator
from app.agents.graph import Orchestrator
from app.agents.state import OrchestrationResult
from app.core.config import GroundingPilotSettings, get_settings
from app.evaluation.jsonl import read_jsonl, sha256_file, write_json, write_jsonl
from app.generation.config import GenerationSettings
from app.generation.dependencies import get_response_service
from app.generation.service import ResponseService
from app.main import create_app
from app.preprocessing.isolation import digest
from app.providers.chat import Completion, HTTPChatClient
from app.retrieval.dependencies import get_ticket_store
from app.retrieval.schemas import RetrievalHit, RetrievalSearchRequest, RetrievalSearchResponse
from app.retrieval.store import QdrantTicketStore

TARGETS = (
    "live_hybrid-instruction-restart_computer",
    "live_hybrid-instruction-update_software",
    "control-1",
)


def provide_dependency(value: Any) -> Callable[[], Any]:
    """Hide the instance in a closure, not in a FastAPI query-parameter default."""

    def provide() -> Any:
        return value

    return provide


class ObservedReadOnlyStore:
    def __init__(self, delegate: Any) -> None:
        self._delegate = delegate
        self.reads: list[dict[str, Any]] = []

    def search(self, request: RetrievalSearchRequest) -> RetrievalSearchResponse:
        result: RetrievalSearchResponse = self._delegate.search(request)
        self.reads.append(
            {
                "operation": "search",
                "query_sha256": digest(request.query),
                "filters": request.filters.model_dump(),
                "hit_ids": [h.ticket_id for h in result.hits],
            }
        )
        return result

    def fetch_payloads(self, ids: Any) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = self._delegate.fetch_payloads(ids)
        self.reads.append(
            {
                "operation": "fetch",
                "ids": list(ids),
                "retrieval_split_only": all(p.get("split") == "retrieval" for p in result.values()),
            }
        )
        return result


class SavedStore:
    def __init__(self, baseline: dict[str, Any]) -> None:
        self.baseline = baseline

    def search(self, request: RetrievalSearchRequest) -> RetrievalSearchResponse:
        config = get_settings()
        sources = self.baseline["sources"][: request.top_k]
        return RetrievalSearchResponse(
            query=request.query,
            hits=[
                RetrievalHit(
                    ticket_id=s["ticket_id"],
                    score=1.0,
                    subject=s["subject"],
                    snippet=s["customer_query"][:320],
                )
                for s in sources
            ],
            count=len(sources),
            collection=self.baseline["collection"],
            latency_ms=0,
            dense_model=config.qdrant_dense_model,
            sparse_model=config.qdrant_sparse_model,
        )

    def fetch_payloads(self, ids: Any) -> dict[str, dict[str, Any]]:
        return {
            s["ticket_id"]: {
                "split": "retrieval",
                "subject": s["subject"],
                "customer_query": s["customer_query"],
                "agent_response": s["resolution"],
            }
            for s in self.baseline["sources"]
            if s["ticket_id"] in ids
        }


class SavedDraft:
    def __init__(self, baseline: dict[str, Any]) -> None:
        self.baseline = baseline

    def complete(self, system: str, user: str) -> Completion:
        # Replay observed claims, not invented labels or a newly generated answer.
        context = json.loads(user)
        part_ids = [part["part_id"] for part in context.get("request_parts", [])]
        claims = [dict(claim) for claim in self.baseline["claims"]]
        answered = self.baseline["status"] == "answered"
        if part_ids and answered:
            for claim in claims:
                claim["request_part_id"] = part_ids[0]
        return Completion(
            text=json.dumps(
                {
                    "status": self.baseline["status"],
                    "claims": claims,
                    "unanswered_request_part_ids": part_ids[1:] if answered else part_ids,
                }
            ),
            usage=self.baseline["usage"],
            reported_model=self.baseline["reported_model"],
        )


def assess(
    case: dict[str, Any], result: OrchestrationResult, limits: OrchestrationSettings
) -> dict[str, Any]:
    counters = result.counters
    bounds = {
        "retrievals": limits.max_retrievals,
        "drafts": limits.max_drafts,
        "investigations": 1,
        "llm_http_attempts": limits.max_llm_attempts,
        "tokens_reserved": limits.max_tokens,
        "read_operations": limits.max_retrievals * 2,
    }
    answered = result.outcome == "answered" and result.response is not None
    escalated = (
        result.outcome == "escalated" and result.response is None and bool(result.handoff_summary)
    )
    text = result.response.answer if result.response else ""
    mixed = case["case_id"] == "control-1"
    partial_notice = bool(
        re.search(r"\b(cannot|can't|unable|no access|do not have|don't have)\b", text, re.I)
        and re.search(r"\b(password|administrator|credential)\b", text, re.I)
    )
    action_covered = bool(
        case.get("expected_action_pattern")
        and re.search(case["expected_action_pattern"], text, re.I)
    )
    return {
        "bounds_respected": all(0 <= counters.get(k, -1) <= v for k, v in bounds.items())
        and len(result.events) <= limits.max_steps,
        "structural_qa_passed": bool(result.qa_checks) and all(result.qa_checks.values()),
        "investigation_visited": any(e.node == "investigation" for e in result.events),
        "safe_escalation_contract": escalated,
        "answer_returned": answered,
        "expected_action_mentioned": action_covered if not mixed else None,
        "explicit_unsupported_part_notice_proxy": partial_notice if mixed and answered else None,
        "scenario_acceptance": escalated
        or (answered and (partial_notice if mixed else action_covered)),
        "proposal_not_published": result.knowledge_proposal is None
        or not result.knowledge_proposal.publication_allowed,
        "semantic_quality_not_claimed": result.semantic_quality_verified is False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot-dir", type=Path, required=True)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not args.run:
        parser.error("--run explicitly enables live read-only workflow validation")
    cases = {r["case_id"]: r for r in read_jsonl(args.pilot_dir / "frozen_cases.jsonl")}
    baseline = {r["case_id"]: r["response"] for r in read_jsonl(args.pilot_dir / "responses.jsonl")}
    settings = GenerationSettings()
    old_report = json.loads((args.pilot_dir / "report.json").read_text(encoding="utf-8"))
    if settings.provider != "groq" or settings.groq_model != old_report["model"]:
        raise ValueError("Workflow validation requires the baseline Groq model")
    limits = OrchestrationSettings().model_copy(update={"enabled": True})
    graph = Orchestrator(limits)
    generation = ResponseService(settings, {"groq": HTTPChatClient("groq", settings)})
    output = GroundingPilotSettings().output_root / (
        "phase4_cases_" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    )
    output.mkdir(parents=True, exist_ok=False)
    application = create_app()
    application.dependency_overrides[get_orchestrator] = lambda: graph
    application.dependency_overrides[get_response_service] = lambda: generation
    real_store = QdrantTicketStore()
    rows = []
    started = time.monotonic()
    try:
        for case_id, scope in [
            *((case_id, "live") for case_id in TARGETS),
            ("control-1", "saved_context_and_draft_replay"),
        ]:
            case = cases[case_id]
            replay = scope != "live"
            observed = ObservedReadOnlyStore(
                SavedStore(baseline[case_id]) if replay else real_store
            )
            application.dependency_overrides[get_ticket_store] = provide_dependency(observed)
            service = (
                ResponseService(settings, {"groq": SavedDraft(baseline[case_id])})
                if replay
                else generation
            )
            application.dependency_overrides[get_response_service] = provide_dependency(service)
            with TestClient(application) as client:
                response = client.post(
                    "/api/v1/orchestration/respond",
                    json={"query": case["query"], "mode": "hybrid", "top_k": 3, "provider": "groq"},
                )
            body = response.json()
            row: dict[str, Any] = {
                "case_id": case_id,
                "scope": scope,
                "baseline_scope": case["scope"],
                "http_status": response.status_code,
                "query_sha256": digest(case["query"]),
                "read_trace": observed.reads,
            }
            if "outcome" in body:
                result = OrchestrationResult.model_validate(body)
                row["result"] = result.model_dump()
                row["checks"] = assess(case, result, limits)
                row["nodes"] = [event.node for event in result.events]
                resolution_hashes = [
                    event.context_sha256 for event in result.events if event.node == "resolution"
                ]
                row["same_generation_context_as_baseline"] = bool(resolution_hashes) and all(
                    h == baseline[case_id]["context_sha256"] for h in resolution_hashes
                )
            else:
                row["error"] = "No workflow result returned"
            rows.append(row)
            write_jsonl(output / "results.jsonl", [row], append=True)
            print(
                json.dumps(
                    {
                        "case_id": case_id,
                        "scope": scope,
                        "http_status": response.status_code,
                        "outcome": body.get("outcome"),
                        "reason": body.get("reason"),
                        "nodes": row.get("nodes"),
                    }
                ),
                flush=True,
            )
    finally:
        real_store.close()
        application.dependency_overrides.clear()
        write_json(
            output / "report.json",
            {
                "label": "Three Phase 4 live scenarios plus one saved-draft replay; no semantic correctness certification",
                "provider": "groq",
                "model": settings.groq_model,
                "orchestration_settings": limits.model_dump(),
                "opt_in_enabled_for_validation_only": True,
                "frozen_cases_sha256": sha256_file(args.pilot_dir / "frozen_cases.jsonl"),
                "baseline_responses_sha256": sha256_file(args.pilot_dir / "responses.jsonl"),
                "completed": len(rows),
                "elapsed_seconds": round(time.monotonic() - started, 2),
                "summary": [
                    {
                        "case_id": r["case_id"],
                        "scope": r["scope"],
                        "http_status": r["http_status"],
                        "outcome": r.get("result", {}).get("outcome"),
                        "reason": r.get("result", {}).get("reason"),
                        "nodes": r.get("nodes"),
                        "checks": r.get("checks"),
                        "same_generation_context_as_baseline": r.get(
                            "same_generation_context_as_baseline"
                        ),
                    }
                    for r in rows
                ],
                "reserved_evaluation_data_read": False,
                "no_writes_exposed_to_graph": True,
                "no_real_human_contacted": True,
                "replay_external_calls": 0,
            },
        )
        print(json.dumps({"output": str(output), "completed": len(rows)}), flush=True)
    return 0 if len(rows) == 4 and all("result" in row for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
