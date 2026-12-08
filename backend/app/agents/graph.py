"""Four core LangGraph nodes plus one bounded, conditional investigation node."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith.run_helpers import tracing_context

from app.agents.config import OrchestrationSettings
from app.agents.knowledge import build_knowledge_proposal
from app.agents.progress import clarify_reference, notify, retrieval_topic
from app.agents.request_parts import (
    MAX_REQUEST_PARTS,
    evidence_clarification,
    partition_request,
    required_notices,
    supported_query,
)
from app.agents.source_router import route_request_parts
from app.agents.state import (
    Event,
    Node,
    OrchestrationRequest,
    OrchestrationResult,
    Outcome,
    RetrievalTarget,
    WorkData,
    WorkflowState,
    merge_events,
)
from app.core.io_budget import BudgetExceeded, RunBudget, active_budget
from app.documents.reranking import RerankerError
from app.documents.retrieval import DocumentRetriever
from app.documents.schemas import DocumentSearchRequest
from app.generation.schemas import EvidenceSource, GenerationRequestPart
from app.generation.service import (
    PART_PROMPT_VERSION,
    ResponseService,
    TicketStore,
    bound_sources,
)
from app.observability import async_span, error, fields
from app.providers.chat import ProviderError, ProviderNotConfigured, ProviderRateLimited
from app.retrieval.pii import redact_pii
from app.retrieval.schemas import RetrievalFilters, RetrievalSearchRequest
from app.retrieval.store import RetrievalError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunContext:
    settings: OrchestrationSettings
    store: TicketStore
    generation: ResponseService
    budget: RunBudget
    filters: RetrievalFilters  # Trusted, already narrowed API access scope; never model-controlled.
    document_retriever: DocumentRetriever | None = None


def update(data: WorkData, **changes: Any) -> WorkData:
    return WorkData.model_validate({**data.model_dump(), **changes})


def terminal(
    data: WorkData,
    reason: str,
    *,
    outcome: Outcome = "escalated",
    http_status: int | None = None,
    retry_after: int | None = None,
) -> WorkData:
    changes: dict[str, Any] = {
        "next_node": "end",
        "outcome": outcome,
        "reason": reason,
        "draft": None,
    }
    if http_status is not None:
        changes["http_status"] = http_status
    if retry_after is not None:
        changes["retry_after"] = retry_after
    return update(data, **changes)


def triage(data: WorkData, context: RunContext) -> WorkData:
    query = data.query.lower()
    if len(re.findall(r"\w+", query)) < 2 or query.strip(".!?") in {
        "please help",
        "help me",
        "hello there",
    }:
        return terminal(data, "more_details_needed", outcome="needs_clarification")
    parts = partition_request(data.original_query)
    if len(parts) > MAX_REQUEST_PARTS or any(len(part.text) < 3 for part in parts):
        return terminal(
            update(data, request_parts=parts),
            "request_parts_need_clarification",
            outcome="needs_clarification",
        )
    answerable_query = supported_query(parts)
    if not answerable_query:
        clarification = next((part for part in parts if part.disposition == "clarification"), None)
        if clarification is not None:
            return terminal(
                update(data, request_parts=parts),
                clarification.reason,
                outcome="needs_clarification",
            )
        return terminal(
            update(data, request_parts=parts), "unsupported_request", outcome="escalated"
        )
    retrieval_target, part_targets = route_request_parts(parts)
    if clarify_reference.get() and len(parts) == 1:
        return terminal(
            update(data, request_parts=parts),
            "followup_reference_unclear",
            outcome="needs_clarification",
        )
    intent = "general_support"
    for label, pattern in [
        ("billing", r"\b(invoice|refund|billing|payment)\b"),
        ("account", r"\b(account|password|login|portal)\b"),
        ("technical", r"\b(error|crash|outage|bug)\b"),
    ]:
        if re.search(pattern, query):
            intent = label
            break
    return update(
        data,
        next_node="retrieval",
        query=(answerable_query + " " + retrieval_topic.get()).strip()[:2000],
        supported_query=answerable_query,
        request_parts=parts,
        intent=intent,
        urgency="urgent" if re.search(r"\b(urgent|outage)\b", query) else "normal",
        language=context.filters.language or "und",
        retrieval_target=retrieval_target,
        part_retrieval_targets=part_targets,
        reason="supported_request",
    )


def can_investigate(data: WorkData, context: RunContext) -> bool:
    return context.settings.investigation_enabled and data.investigations == 0


def refined_query(query: str) -> str:
    """Return the only deterministic retry query currently allowed by policy."""
    return re.sub(
        r"^(?:hi[,! ]+|hello[,! ]+|please\s+|help me with\s+)+", "", query, flags=re.I
    ).strip()


def _ticket_evidence(
    data: WorkData, context: RunContext
) -> tuple[list[EvidenceSource], dict[str, int], str, str]:
    result = context.store.search(
        RetrievalSearchRequest(
            query=data.query,
            top_k=data.request.top_k,
            mode=data.request.mode,
            prefetch_limit=data.request.prefetch_limit,
            filters=context.filters.model_copy(deep=True),
        )
    )
    context.budget.remaining()
    payloads = (
        context.store.fetch_payloads([hit.ticket_id for hit in result.hits]) if result.hits else {}
    )
    sources = [
        EvidenceSource(
            source_id="",
            ticket_id=hit.ticket_id,
            subject=str(payloads[hit.ticket_id].get("subject") or ""),
            customer_query=str(payloads[hit.ticket_id].get("customer_query") or ""),
            resolution=str(payloads[hit.ticket_id].get("agent_response") or ""),
        )
        for hit in result.hits
        if payloads.get(hit.ticket_id, {}).get("split") == "retrieval"
    ]
    return (
        sources,
        {hit.ticket_id: index for index, hit in enumerate(result.hits, 1)},
        result.retrieval_mode,
        result.collection,
    )


def _document_evidence(
    data: WorkData, context: RunContext
) -> tuple[list[EvidenceSource], dict[str, int], str, str]:
    if context.document_retriever is None:
        return [], {}, "hybrid_rrf_mmr_rerank", "support_documents_v2"
    result = context.document_retriever.retrieve(
        DocumentSearchRequest(query=data.query, top_k=data.request.top_k)
    )
    sources: list[EvidenceSource] = []
    ranks: dict[str, int] = {}
    for index, ranked in enumerate(result.ranked, 1):
        candidate = ranked.candidate
        citation_id = f"DOC:{candidate.chunk_id[:12]}"
        ranks[citation_id] = index
        sources.append(
            EvidenceSource(
                source_id="",
                ticket_id=citation_id,
                subject=candidate.title,
                customer_query=(
                    f"{candidate.source} | {candidate.section} | position {candidate.position}"
                ),
                resolution=candidate.text,
            )
        )
    return sources, ranks, "hybrid_rrf_mmr_rerank", context.document_retriever.store.collection_name


def retrieval(data: WorkData, context: RunContext) -> WorkData:
    fields(mode=data.retrieval_target)
    started = time.perf_counter()
    sources: list[EvidenceSource] = []
    ranks: dict[str, int] = {}
    modes: list[str] = []
    collections: list[str] = []
    targets = (
        ("ticket", "document") if data.retrieval_target == "both" else (data.retrieval_target,)
    )
    for source_target in targets:
        if source_target == "ticket":
            found, found_ranks, mode, collection = _ticket_evidence(data, context)
        else:
            found, found_ranks, mode, collection = _document_evidence(data, context)
        sources.extend(found)
        ranks.update(found_ranks)
        modes.append(mode)
        collections.append(collection)
    sources = bound_sources(sources, context.generation.settings.context_chars)
    issues: dict[str, set[str]] = {}
    for source in sources:
        if not source.ticket_id.startswith("DOC:") and len(source.customer_query) >= 20:
            issues.setdefault(source.customer_query.casefold(), set()).add(
                source.resolution.casefold()
            )
    variance = any(len(resolutions) > 1 for resolutions in issues.values())
    reason = (
        "resolution_variance"
        if variance
        else "evidence_available"
        if sources
        else "no_usable_evidence"
    )
    target: Node = "resolution"
    outcome = data.outcome
    if not sources or variance:
        target = "investigation" if can_investigate(data, context) else "end"
        outcome = None if target == "investigation" else "escalated"
    return update(
        data,
        sources=sources,
        ranks=ranks,
        retrieval_targets_attempted=[*data.retrieval_targets_attempted, data.retrieval_target],
        context_version=data.context_version + 1,
        draft=None,
        draft_version=None,
        answered_part_ids=[],
        clarified_part_ids=[],
        retrieval_mode="+".join(dict.fromkeys(modes)),
        collection="+".join(dict.fromkeys(collections)),
        retrieval_ms=data.retrieval_ms + (time.perf_counter() - started) * 1000,
        next_node=target,
        outcome=outcome,
        reason=reason,
        findings=[reason],
    )


def alternate_retrieval_target(data: WorkData, context: RunContext) -> RetrievalTarget | None:
    """Return the one unused alternate corpus allowed by the recovery budget."""

    attempted = set(data.retrieval_targets_attempted)
    if (
        data.retrieval_target == "ticket"
        and context.document_retriever is not None
        and "document" not in attempted
    ):
        return "document"
    if data.retrieval_target == "document" and "ticket" not in attempted:
        return "ticket"
    return None


def investigation(data: WorkData, context: RunContext) -> WorkData:
    if not can_investigate(data, context):
        return terminal(data, "investigation_exhausted")
    alternate = alternate_retrieval_target(data, context)
    if (
        alternate is not None
        and data.retrievals < context.settings.max_retrievals
        and data.reason
        in {
            "no_usable_evidence",
            "resolution_variance",
            "model_abstained_recoverable",
        }
    ):
        return update(
            data,
            retrieval_target=alternate,
            investigations=1,
            next_node="retrieval",
            reason="alternate_source_recovery",
        )
    # Only remove conversational boilerplate; never invent facts or relax filters.
    refined = refined_query(data.query)
    if (
        refined.casefold() != data.query.casefold()
        and len(refined) >= 3
        and data.retrievals < context.settings.max_retrievals
    ):
        return update(
            data, query=refined, investigations=1, next_node="retrieval", reason="query_refined"
        )
    if data.sources and data.reason == "qa_rejected" and data.drafts < context.settings.max_drafts:
        return update(data, investigations=1, next_node="resolution", reason="one_draft_repair")
    return terminal(
        update(data, investigations=1),
        "resolution_variance_unresolved"
        if data.reason == "resolution_variance"
        else "insufficient_evidence",
    )


def resolution(data: WorkData, context: RunContext) -> WorkData:
    supported_parts = [part for part in data.request_parts if part.disposition == "supported"]
    generated = context.generation.generate_for_parts(
        data.supported_query,
        [GenerationRequestPart(part_id=part.part_id, text=part.text) for part in supported_parts],
        data.sources,
        provider=data.provider,
        retrieval_mode=data.retrieval_mode,
        collection=data.collection,
        retrieval_latency_ms=data.retrieval_ms,
    )
    draft = generated.response
    draft.query_pii_redactions = dict(data.redaction_counts)
    if draft.status == "answered":
        clarified = [
            evidence_clarification(part)
            for part in supported_parts
            if part.part_id in generated.unanswered_part_ids
        ]
        notices = [*clarified, *required_notices(data.request_parts)]
        if notices:
            draft.answer = "\n\n".join([draft.answer, *notices])
    target: Node = "qa" if draft.status == "answered" else "end"
    if draft.reason == "unverified_evidence" and can_investigate(data, context):
        target = "investigation"
    if (
        draft.reason == "model_abstained"
        and can_investigate(data, context)
        and data.retrievals < context.settings.max_retrievals
        and (
            alternate_retrieval_target(data, context) is not None
            or refined_query(data.query).casefold() != data.query.casefold()
        )
    ):
        target = "investigation"
    result = update(
        data,
        draft=draft,
        draft_version=data.context_version,
        answered_part_ids=sorted(generated.answered_part_ids),
        clarified_part_ids=sorted(generated.unanswered_part_ids),
        next_node=target,
        reason="qa_rejected"
        if draft.reason == "unverified_evidence"
        else "model_abstained_recoverable"
        if target == "investigation"
        else draft.reason,
    )
    return result if target != "end" else terminal(result, draft.reason)


def qa(data: WorkData, context: RunContext) -> WorkData:
    draft = data.draft
    if draft is None:
        return terminal(data, "missing_draft")
    sources = {source.source_id: source for source in draft.sources}
    original = {source.ticket_id: source for source in data.sources}
    expected_context = json.dumps(
        {
            "question": data.supported_query,
            "sources": [s.model_dump() for s in draft.sources],
            "request_parts": [
                GenerationRequestPart(part_id=part.part_id, text=part.text).model_dump()
                for part in data.request_parts
                if part.disposition == "supported"
            ],
        },
        ensure_ascii=False,
    )
    citations_valid = bool(draft.claims) and all(
        claim.evidence
        and all(
            evidence.source_id in sources
            and len(" ".join(evidence.quote.split())) >= 12
            and " ".join(evidence.quote.split()) in sources[evidence.source_id].resolution
            for evidence in claim.evidence
        )
        for claim in draft.claims
    )
    lines = [
        claim.text
        + " "
        + " ".join(
            f"[{ticket}]"
            for ticket in dict.fromkeys(
                sources[e.source_id].ticket_id for e in claim.evidence if e.source_id in sources
            )
        )
        for claim in draft.claims
    ]
    clarified = [
        evidence_clarification(part)
        for part in data.request_parts
        if part.part_id in data.clarified_part_ids
    ]
    notices = [*clarified, *required_notices(data.request_parts)]
    expected_answer = "\n\n".join([*lines, *notices])
    supported_parts = [part for part in data.request_parts if part.disposition == "supported"]
    non_supported_parts = [part for part in data.request_parts if part.disposition != "supported"]
    checks = {
        "answered": draft.status == "answered" and draft.reason == "supported_claims",
        "context_version": data.draft_version == data.context_version,
        "provenance": draft.provider == data.provider
        and draft.model == data.model
        and draft.prompt_version == PART_PROMPT_VERSION,
        "source_identity": bool(draft.sources)
        and len(sources) == len(draft.sources)
        and all(
            source.ticket_id in original and source == original[source.ticket_id]
            for source in draft.sources
        ),
        "context_hash": draft.context_sha256
        == hashlib.sha256(expected_context.encode()).hexdigest(),
        "citations_and_quotes": citations_valid,
        "answer_matches_claims": draft.answer == expected_answer,
        "request_part_completeness": bool(supported_parts)
        and bool(data.answered_part_ids)
        and not (set(data.answered_part_ids) & set(data.clarified_part_ids))
        and {part.part_id for part in supported_parts}
        == set(data.answered_part_ids) | set(data.clarified_part_ids)
        and all(
            evidence_clarification(part) in draft.answer
            for part in supported_parts
            if part.part_id in data.clarified_part_ids
        )
        and all(part.notice and part.notice in draft.answer for part in non_supported_parts),
    }
    passed = all(checks.values())
    result = update(
        data,
        qa_checks=checks,
        outcome="answered" if passed else None,
        next_node="end" if passed else "investigation" if can_investigate(data, context) else "end",
        reason="qa_passed" if passed else "qa_rejected",
    )
    return (
        result if passed or result.next_node == "investigation" else terminal(result, "qa_rejected")
    )


OPERATIONS: dict[Node, Callable[[WorkData, RunContext], WorkData]] = {
    "triage": triage,
    "retrieval": retrieval,
    "investigation": investigation,
    "resolution": resolution,
    "qa": qa,
}


def wrapped(node: Node) -> Callable[..., Any]:
    @async_span("workflow." + node)
    async def execute(state: WorkflowState, runtime: Runtime[RunContext]) -> dict[str, Any]:
        context, data = runtime.context, state["data"]
        fields(run_id=data.run_id, node=node)
        started = time.perf_counter()
        await notify("workflow.started", {"node": node})
        try:
            context.budget.remaining()
            if node == "retrieval":
                if data.retrievals >= context.settings.max_retrievals:
                    raise BudgetExceeded("retrieval_budget_exhausted")
                data = update(data, retrievals=data.retrievals + 1)
            if node == "resolution":
                if data.drafts >= context.settings.max_drafts:
                    raise BudgetExceeded("draft_budget_exhausted")
                data = update(data, drafts=data.drafts + 1)
            result = await asyncio.to_thread(OPERATIONS[node], data, context)
            context.budget.remaining()
        except BudgetExceeded as exc:
            result = terminal(data, str(exc), outcome="unavailable", http_status=503)
        except ProviderRateLimited as exc:
            result = terminal(
                data,
                reason="provider_quota",
                outcome="unavailable",
                http_status=429,
                retry_after=exc.retry_after,
            )
        except (ProviderError, RetrievalError, RerankerError) as exc:
            reason = (
                "provider_configuration"
                if isinstance(exc, ProviderNotConfigured)
                else "provider_unavailable"
                if isinstance(exc, ProviderError)
                else "retrieval_unavailable"
            )
            result = terminal(data, reason, outcome="unavailable", http_status=503)
        except Exception:
            logger.error("orchestration_node_failed", extra={"run_id": data.run_id, "node": node})
            raise RuntimeError("Unexpected orchestration failure") from None
        event = Event(
            event_id=f"{data.run_id}:{len(state['events']):03d}",
            node=node,
            route=result.next_node,
            reason=result.reason,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            llm_attempts=context.budget.llm_attempts,
            tokens_reserved=context.budget.tokens_reserved,
            read_operations=context.budget.reads,
            context_sha256=result.draft.context_sha256 if result.draft else None,
            qa_checks=result.qa_checks,
            draft_usage=result.draft.usage if node == "resolution" and result.draft else {},
        )
        fields(route=event.route, reason=event.reason)
        if node == "qa":
            failed_checks = [key for key, passed in event.qa_checks.items() if not passed]
            fields(qa_failed=len(failed_checks), failed_checks=",".join(failed_checks))
        logger.info("orchestration_node", extra={"run_id": data.run_id, **event.model_dump()})
        await notify(
            "workflow.completed",
            {
                "node": node,
                "route": event.route,
                "reason": event.reason,
                "duration_ms": event.duration_ms,
            },
        )
        return {"data": result, "events": [event]}

    return execute


class Orchestrator:
    def __init__(self, settings: OrchestrationSettings) -> None:
        self.settings = settings
        builder = StateGraph(WorkflowState, context_schema=RunContext)
        for node in OPERATIONS:
            builder.add_node(node, wrapped(node))
            builder.add_conditional_edges(
                node,
                lambda state: state["data"].next_node,
                {name: name for name in OPERATIONS} | {"end": END},
            )
        builder.add_edge(START, "triage")
        self.graph = builder.compile()

    @async_span("workflow.run")
    async def run(
        self,
        request: OrchestrationRequest,
        store: TicketStore,
        generation: ResponseService,
        *,
        trusted_filters: RetrievalFilters | None = None,
        document_retriever: DocumentRetriever | None = None,
        run_id: str | None = None,
    ) -> tuple[OrchestrationResult, int]:
        started = time.perf_counter()
        query, redactions = redact_pii(request.query)
        filters = request.filters.model_copy(deep=True)
        if trusted_filters:
            for name, value in trusted_filters.model_dump().items():
                if value is not None:
                    if getattr(filters, name) not in (None, value):
                        raise PermissionError(
                            "Requested filters conflict with trusted access scope"
                        )
                    setattr(filters, name, value)
        safe_request = request.model_copy(update={"query": query, "filters": filters})
        provider = request.provider or generation.settings.provider
        data = WorkData(
            run_id=run_id or str(uuid4()),
            request=safe_request,
            original_query=query,
            query=query,
            supported_query=query,
            provider=provider,
            model=generation.settings.model_for(provider),
            redaction_counts=redactions.as_dict(),
        )
        fields(run_id=data.run_id)
        budget = RunBudget(
            self.settings.timeout_seconds,
            self.settings.max_llm_attempts,
            self.settings.max_tokens,
            reads=self.settings.max_retrievals * 2,
        )
        context = RunContext(
            self.settings,
            store,
            generation,
            budget,
            filters.model_copy(deep=True),
            document_retriever,
        )
        token = active_budget.set(budget)
        events: list[Event] = []
        try:
            # Prevent implicit environment-enabled LangSmith exports of state/business text.
            async with asyncio.timeout(self.settings.timeout_seconds):
                with tracing_context(enabled=False):
                    async for chunk in self.graph.astream(
                        {"data": data, "events": []},
                        config={"recursion_limit": self.settings.max_steps, "callbacks": []},
                        context=context,
                        stream_mode="updates",
                    ):
                        for values in chunk.values():
                            data = values["data"]
                            events = merge_events(events, values["events"])
                        if time.perf_counter() - started >= self.settings.timeout_seconds:
                            raise BudgetExceeded("deadline_exceeded")
        except (GraphRecursionError, BudgetExceeded, TimeoutError) as exc:
            reason = (
                "step_limit_exhausted"
                if isinstance(exc, GraphRecursionError)
                else str(exc)
                if isinstance(exc, BudgetExceeded)
                else "deadline_exceeded"
            )
            if data.outcome != "answered":
                data = terminal(data, reason, outcome="unavailable", http_status=503)
        finally:
            budget.cancel()
            active_budget.reset(token)
        proposal = None
        if (
            self.settings.knowledge_enabled
            and data.outcome == "answered"
            and data.draft is not None
            and data.qa_checks
            and all(data.qa_checks.values())
            and all(not source.ticket_id.startswith("DOC:") for source in data.draft.sources)
        ):
            try:
                proposal = build_knowledge_proposal(data.draft)
            except Exception:
                logger.error("knowledge_proposal_failed", extra={"run_id": data.run_id})
        result = OrchestrationResult(
            run_id=data.run_id,
            outcome=data.outcome or "unavailable",
            reason=data.reason,
            response=data.draft if data.outcome == "answered" else None,
            qa_checks=data.qa_checks,
            knowledge_proposal=proposal,
            events=events,
            retry_after=data.retry_after,
            counters={
                "retrievals": data.retrievals,
                "drafts": data.drafts,
                "investigations": data.investigations,
                "llm_http_attempts": budget.llm_attempts,
                "tokens_reserved": budget.tokens_reserved,
                "read_operations": budget.reads,
            },
            total_latency_ms=round((time.perf_counter() - started) * 1000, 2),
            handoff_summary=None
            if data.outcome == "answered"
            else "\n\n".join(required_notices(data.request_parts))
            or "No verified answer was produced. Use the reason code to clarify or route this request.",
        )
        logger.info(
            "orchestration_complete",
            extra={
                "run_id": data.run_id,
                "outcome": result.outcome,
                "provider": data.provider,
                "model": data.model,
                "graph_version": result.graph_version,
                "prompt_version": data.draft.prompt_version if data.draft else None,
                "context_sha256": data.draft.context_sha256 if data.draft else None,
                "usage": data.draft.usage if data.draft else {},
                "total_latency_ms": result.total_latency_ms,
                **result.counters,
            },
        )
        fields(
            outcome=result.outcome,
            reason=result.reason,
            status=data.http_status,
            citations=len(result.response.sources) if result.response else 0,
        )
        if data.http_status >= 500:
            error()
        return result, data.http_status
