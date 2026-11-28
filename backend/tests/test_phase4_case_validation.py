"""Validation must not present structural QA as mixed-request completeness."""

import threading

from fastapi.testclient import TestClient
from scripts.validate_phase4_cases import assess, provide_dependency

from app.agents.config import OrchestrationSettings
from app.agents.dependencies import get_orchestrator
from app.agents.state import OrchestrationResult
from app.generation.dependencies import get_response_service
from app.generation.schemas import ResponseResult
from app.main import create_app
from app.retrieval.dependencies import get_ticket_store


def result() -> OrchestrationResult:
    return OrchestrationResult(
        run_id="synthetic",
        outcome="answered",
        reason="qa_passed",
        response=ResponseResult(
            status="answered",
            answer="Clear your browser cache.",
            claims=[],
            sources=[],
            reason="supported_claims",
            provider="groq",
            model="synthetic-model",
            context_sha256="synthetic",
            llm_called=False,
            retrieval_mode="cached",
            collection="synthetic",
            retrieval_latency_ms=0,
            generation_latency_ms=0,
            total_latency_ms=0,
        ),
        qa_checks={"citations_and_quotes": True},
        knowledge_proposal=None,
        events=[],
        counters={
            "retrievals": 1,
            "drafts": 1,
            "investigations": 0,
            "llm_http_attempts": 0,
            "tokens_reserved": 0,
            "read_operations": 0,
        },
        total_latency_ms=0,
    )


def test_structural_qa_cannot_make_incomplete_mixed_answer_pass() -> None:
    checks = assess({"case_id": "control-1"}, result(), OrchestrationSettings(_env_file=None))
    assert checks["structural_qa_passed"] is True
    assert checks["explicit_unsupported_part_notice_proxy"] is False
    assert checks["scenario_acceptance"] is False
    assert checks["semantic_quality_not_claimed"] is True


def test_safe_escalation_passes_handling_without_claiming_resolution() -> None:
    response = result().model_copy(
        update={
            "outcome": "escalated",
            "response": None,
            "qa_checks": {},
            "handoff_summary": "No verified answer was produced.",
        }
    )
    checks = assess({"case_id": "control-1"}, response, OrchestrationSettings(_env_file=None))
    assert checks["scenario_acceptance"] is True
    assert checks["safe_escalation_contract"] is True
    assert checks["answer_returned"] is False
    assert checks["structural_qa_passed"] is False


def test_dependency_override_never_copies_a_live_client_lock() -> None:
    store = threading.Lock()
    generation = object()

    class Runner:
        async def run(self, request, supplied_store, supplied_generation, **kwargs):
            assert supplied_store is store
            assert supplied_generation is generation
            return result(), 200

    application = create_app()
    application.dependency_overrides[get_orchestrator] = provide_dependency(Runner())
    application.dependency_overrides[get_ticket_store] = provide_dependency(store)
    application.dependency_overrides[get_response_service] = provide_dependency(generation)
    with TestClient(application) as client:
        response = client.post("/api/v1/orchestration/respond", json={"query": "Cache problem"})
    assert response.status_code == 200
