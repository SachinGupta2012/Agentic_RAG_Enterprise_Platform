"""Four core LangGraph nodes plus one bounded, conditional investigation node."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
from typing import Any
from uuid import uuid4

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith.run_helpers import tracing_context

from app.agents.config import OrchestrationSettings
from app.agents.knowledge import build_knowledge_proposal
from app.agents.progress import batch_observer, clarify_reference, notify, retrieval_topic
from app.agents.request_parts import (
    MAX_REQUEST_PARTS,
    evidence_clarification,
    partition_request,
    required_notices,
    supported_query,
)
from app.agents.source_router import route_request_parts, single_ticket_request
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
from app.core.config import get_document_settings, get_settings
from app.core.io_budget import BudgetExceeded, RunBudget, active_budget
from app.documents.reranking import RerankerError
from app.documents.retrieval import DocumentRetriever, FacetSearchRequest
from app.documents.windows import expanded_window, section_windows
from app.generation.coverage import observe_coverage, record_limited_repair
from app.generation.requirements import (
    case_terms,
    documented_steps,
    missing_requirements,
    representatives,
    requirements,
    selection_facets,
    terms,
)
from app.generation.schemas import EvidenceSource, GenerationRequestPart
from app.generation.service import (
    PART_PROMPT_VERSION,
    ResponseService,
    TicketStore,
    bound_sources,
    coverage_evidence,
    generation_context,
    review_chunk_ids,
    ticket_evidence,
)
from app.observability import async_span, error, evidence_stage, fields, span
from app.providers.chat import ProviderError, ProviderNotConfigured, ProviderRateLimited
from app.retrieval.pii import redact_pii
from app.retrieval.schemas import (
    RetrievalFilters,
    RetrievalMode,
    RetrievalSearchRequest,
    requested_ticket_ids,
)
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
    # Preserve caller field presence on the nested request (including an explicit
    # top_k equal to its default) across node transitions.
    return WorkData.model_validate(
        {**data.model_dump(exclude={"request"}), "request": data.request, **changes}
    )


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
    for part in parts:
        observe_coverage("part", part.text)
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
    if context.document_retriever is None or context.filters.model_dump(exclude_none=True):
        retrieval_target = "ticket"
        part_targets = dict.fromkeys(part_targets, "ticket")
    if clarify_reference.get() and len(parts) == 1:
        return terminal(
            update(data, request_parts=parts),
            "followup_reference_unclear",
            outcome="needs_clarification",
        )
    intent = "general_support"
    context.generation.check_availability(data.provider)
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


def can_repair(data: WorkData, context: RunContext) -> bool:
    if not can_investigate(data, context) or data.drafts >= context.settings.max_drafts:
        return False
    budget = context.budget
    cost = budget.last_reservation
    if (
        budget.llm_attempts < budget.attempt_limit
        and budget.tokens_reserved + cost <= budget.token_limit
    ):
        try:
            context.generation.check_availability(data.provider, cost or None)
            return True
        except ProviderRateLimited:
            pass
    budget.repairs_skipped_budget += 1
    record_limited_repair()
    return False


def user_outcome(data: WorkData) -> str:
    notices = required_notices(data.request_parts)
    messages = {
        "provider_quota": "The AI provider's usage limit has been reached. Please retry after the cooldown.",
        "provider_unavailable": "The generation service is temporarily unavailable. Please try again later.",
        "provider_configuration": "The generation service is unavailable.",
        "retrieval_unavailable": "The knowledge search service is temporarily unavailable.",
        "unverified_evidence": "I could not verify a reliable answer against the retrieved sources.",
        "qa_rejected": "I could not verify a reliable answer against the retrieved sources.",
        "model_abstained": "I could not verify the requested details from the sources retrieved for this question.",
    }
    if data.reason == "provider_quota" and data.retry_after:
        messages["provider_quota"] = (
            f"The AI provider's usage limit has been reached. Please retry in {data.retry_after} seconds."
        )
    if data.retrieval_target == "ticket" and data.reason in {
        "model_abstained",
        "unverified_evidence",
    }:
        messages[data.reason] += " A ticket ID can narrow the search to the exact support reply."
    if data.outcome == "unavailable" or data.reason in messages:
        notices.insert(
            0,
            messages.get(
                data.reason, "The request could not complete within the available limits."
            ),
        )
    elif data.outcome == "needs_clarification" and not notices:
        notices.append("Please provide more detail about the system or task you mean.")
    elif not notices or any(p.disposition == "supported" for p in data.request_parts):
        notices.insert(
            0,
            "The retrieved sources do not contain enough verified information to answer this request.",
        )
    return "\n\n".join(notices)


def refined_query(query: str) -> str:
    """Return the only deterministic retry query currently allowed by policy."""
    return re.sub(
        r"^(?:hi[,! ]+|hello[,! ]+|please\s+|help me with\s+)+", "", query, flags=re.I
    ).strip()


def comparison_queries(question: str, facets: list[str]) -> list[str]:
    search_queries = list(facets)
    # A comparative predicate applies to both objects. Keep it on the
    # second search as well, without adding the first product's name.
    shared = re.match(r"^(.{3,100}?\b(?:for|about))\s+(.+)", facets[0], re.I)
    if shared:
        search_queries[1] = shared[1] + " " + re.sub(r"^for\s+", "", facets[1], flags=re.I)
    else:
        background = re.search(r"\b(?:two|both)\s+([^:?!]+):", question, re.I)
        if background:
            search_queries = [background[1] + ": " + f for f in facets]
    return search_queries


def _ticket_evidence(
    data: WorkData, context: RunContext, *, reserved_reads: int = 0, retry_empty_part: bool = False
) -> tuple[list[EvidenceSource], dict[str, int], str, str]:
    settings = get_settings()
    depth = data.request.top_k
    explicit_limit = "top_k" in data.request.model_fields_set
    facets = (
        requirements(data.query)
        if (
            data.retrieval_target == "ticket"
            and re.search(
                r"\b(?:compared?|contrast|difference|differ|versus|(?:two|both)\b.{0,60}\b(?:cases|tickets|incidents|replies))\b",
                data.query,
                re.I,
            )
        )
        else []
    )
    branches = facets if len(facets) == 2 and all(len(f) >= 3 for f in facets) else [data.query]
    ticket_ids = requested_ticket_ids(data.query)
    if ticket_ids and all(any(i in branch.lower() for i in ticket_ids) for branch in branches):
        # Both locators are already known. Fetch them together under the caller's scope.
        branches = [data.query]
    comparison = len(branches) == 2
    search_queries = list(branches)
    if comparison:
        search_queries = comparison_queries(data.query, facets)
        pool_depth = min(
            settings.ticket_comparison_candidate_limit,
            data.request.prefetch_limit or settings.retrieval_prefetch_limit,
        )
        if not explicit_limit:
            depth = settings.ticket_comparison_branch_slots * len(branches)
    else:
        if not explicit_limit and single_ticket_request(data.query):
            depth = max(depth, settings.historical_ticket_top_k)
        pool_depth = depth

    pools: list[list[EvidenceSource]] = []
    ranks: dict[str, int] = {}
    modes: list[str] = []
    collection = ""

    def search(branch: str, search_mode: RetrievalMode) -> list[EvidenceSource]:
        nonlocal collection
        exact_ids = [i for i in ticket_ids if i in branch.lower()][:depth]
        if exact_ids:
            # A customer-supplied ticket ID is a locator; other customers' tickets
            # cannot substitute for an inaccessible or missing record.
            payloads = context.store.fetch_payloads(exact_ids, filters=context.filters)
            ordered_ids = exact_ids
            modes.append("ticket_id")
            collection = getattr(context.store, "collection_name", settings.qdrant_collection)
        else:
            result, payloads = ticket_evidence(
                context.store,
                RetrievalSearchRequest(
                    query=branch,
                    top_k=pool_depth,
                    mode=search_mode,
                    prefetch_limit=data.request.prefetch_limit,
                    filters=context.filters.model_copy(deep=True),
                ),
            )
            ordered_ids = [h.ticket_id for h in result.hits]
            modes.append(result.retrieval_mode)
            collection = result.collection
        context.budget.remaining()
        pool = []
        for rank, ticket_id in enumerate(ordered_ids, 1):
            payload = payloads.get(ticket_id, {})
            if payload.get("split") != "retrieval" or not payload.get("agent_response"):
                continue
            observe_coverage("ticket_pool", str(payload["agent_response"]), ticket_id)
            ranks[ticket_id] = min(rank, ranks.get(ticket_id, rank))
            pool.append(
                EvidenceSource(
                    source_id="",
                    ticket_id=ticket_id,
                    subject=str(payload.get("subject") or ""),
                    customer_query=str(payload.get("customer_query") or ""),
                    resolution=str(payload["agent_response"]),
                )
            )
        return pool

    for branch_index, branch in enumerate(search_queries):
        if context.budget.reads >= context.budget.read_limit - reserved_reads:
            pools.append([])
            continue
        pools.append(search(branch[:2000], data.request.mode))
        evidence_stage("ticket_candidates", (s.ticket_id for s in pools[-1]), branch=branch_index)

    if comparison:
        # Ticket subjects identify the case. A common answer or similar remedy
        # alone cannot identify which historical reply was requested.
        identifiers = [case_terms(f) for f in branches]
        native = [list(pool) for pool in pools]
        for idx, pool in enumerate(pools):
            if any(i in search_queries[idx].lower() for i in ticket_ids):
                continue
            focus = identifiers[idx] - identifiers[1 - idx]
            # Look for the issue descriptors together in one ticket. A union
            # across different customers would conceal a missing case.
            if not focus or any(
                focus <= case_terms(s.subject + " " + s.customer_query) for s in pool
            ):
                continue
            if context.budget.reads + 1 > context.budget.read_limit - reserved_reads:
                break
            focused = " ".join(
                w
                for w in re.findall(r"[\w.]+(?:[-][\w.]+)*", branches[idx])
                if case_terms(w) & focus
            ).strip()
            if len(focused) < 3:
                continue
            retry_mode = data.request.mode
            if "mode" not in data.request.model_fields_set and retry_mode == "hybrid":
                retry_mode = "sparse"
            if retry_mode == data.request.mode and focused.casefold() == branches[idx].casefold():
                continue
            present = {s.ticket_id for s in pool}
            pool.extend(s for s in search(focused, retry_mode) if s.ticket_id not in present)
            evidence_stage("ticket_candidates_after_retry", (s.ticket_id for s in pool), branch=idx)

        metadata = {
            s.ticket_id: case_terms(s.subject + " " + s.customer_query)
            for pool in pools
            for s in pool
        }
        frequencies = Counter(word for words in metadata.values() for word in words)
        for idx, pool in enumerate(pools):
            focus = identifiers[idx] - identifiers[1 - idx] or identifiers[idx]
            weights = {
                w: math.log1p(len(metadata) / frequencies[w]) for w in focus if w in frequencies
            }
            scores = []
            for source in pool:
                linked = focus & metadata[source.ticket_id]
                subject = case_terms(source.subject)
                reply = case_terms(source.resolution)
                score = sum(weights[w] * (1 + (w in reply)) for w in sorted(linked))
                # An issue explicitly named in the question is a stronger locator
                # than its terms scattered across the request and the reply.
                named_issue = len(subject) >= 2 and subject <= identifiers[idx]
                scores.append(((named_issue, score), source))
            # Stable ties retain native order; retry-only hits started at the tail.
            pool[:] = [
                source for _, source in sorted(scores, key=lambda pair: pair[0], reverse=True)
            ]
            # Reserve places for both a case-identity match and the native semantic
            # leader. Pure lexical ranking can drop a relevant paraphrase.
            if native[idx] and pool[0].ticket_id != native[idx][0].ticket_id:
                leader = native[idx][0]
                pool.remove(leader)
                pool.insert(1, leader)

        selected: dict[str, EvidenceSource] = {}
        for _ in range(settings.ticket_comparison_branch_slots):
            for pool in pools:
                if len(selected) >= depth:
                    break
                available = [s for s in pool if s.ticket_id not in selected]
                if available:
                    selected[available[0].ticket_id] = available[0]
        sources = list(selected.values())
    else:
        sources = pools[0]
        if (
            retry_empty_part
            and not ticket_ids
            and not sources
            and modes
            and context.budget.reads < context.budget.read_limit - reserved_reads
            and data.request.mode == "hybrid"
            and "mode" not in data.request.model_fields_set
        ):
            sources = search(branches[0], "sparse")
    evidence_stage("ticket_ranked", (s.ticket_id for s in sources))
    for source in sources:
        chunks = section_windows(source.resolution, get_document_settings().retrieval_window_tokens)
        if len(chunks) > 1:
            winner = (representatives([data.query], chunks) or [0])[0]
            source._ranked_excerpt = chunks[winner]
            source.resolution = expanded_window(
                chunks, winner, get_document_settings().answer_chunk_chars
            )
    return (
        sources,
        {s.ticket_id: ranks[s.ticket_id] for s in sources},
        "+".join(dict.fromkeys(modes)),
        collection,
    )


def _document_evidence(
    data: WorkData, context: RunContext
) -> tuple[list[EvidenceSource], dict[str, int], str, str]:
    if context.document_retriever is None:
        return [], {}, "hybrid_rrf_mmr_rerank", "support_documents_v2"
    depth = data.request.top_k
    procedural = re.search(
        r"\b(?:how (?:do|can|to)|compare|contrast|command|procedure|steps|work together)\b",
        data.query,
        re.I,
    )
    if procedural and "top_k" not in data.request.model_fields_set:
        depth = max(depth, get_document_settings().procedure_candidate_depth)
    search_query = data.query
    if re.search(r"\b(?:verify|validate|demonstrate)\b", search_query, re.I) and procedural:
        search_query += " testing procedure"
    supported = [p.text for p in data.request_parts if p.disposition == "supported"]
    facets = [
        f for p in supported for f in (selection_facets(p) or ([p] if len(supported) > 1 else []))
    ]
    result = context.document_retriever.retrieve(
        FacetSearchRequest(query=search_query, top_k=depth, facets=tuple(facets))
    )
    sources: list[EvidenceSource] = []
    ranks: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    available = context.generation.settings.context_chars
    # Share the existing prompt budget across more source sections. Explicit caller
    # limits and collection ownership still apply.
    window = min(1500, available // max(1, len(result.ranked)) - 260)
    # An executable test can span setup, stimulus and observation. Borrow space
    # from other excerpts within the same allocation when this is the request.
    windows = [max(180, window)] * len(result.ranked)
    if len(windows) > 1 and "generate the test stimulus" in facets:
        for i, item in enumerate(result.ranked):
            if re.search(
                r"\b(?:test(?:ing|s)?|verif(?:y|ication)|validation)\b",
                item.candidate.section,
                re.I,
            ) and re.search(r"\$\s+[a-z]\w*", item.candidate.text):
                borrow = min(1500, len(item.candidate.text)) - windows[i]
                for j in reversed(range(len(windows))):
                    if i == j or borrow <= 0:
                        continue
                    amount = min(borrow, max(0, windows[j] - 180))
                    windows[j] -= amount
                    windows[i] += amount
                    borrow -= amount
                break
    texts = [r.candidate.section + " " + r.candidate.text for r in result.ranked]
    focus: dict[int, list[str]] = {}
    for facet in facets:
        for best in representatives([facet], texts):
            focus.setdefault(best, []).append(facet)
    for index, ranked in enumerate(result.ranked, 1):
        candidate = ranked.candidate
        observe_coverage("candidate", candidate.text, candidate.source)
        siblings = candidate.metadata.get("section_windows")
        winner = candidate.metadata.get("window_index")
        if isinstance(siblings, list) and isinstance(winner, int):
            excerpt = expanded_window(
                siblings, winner, max(windows[index - 1], len(candidate.text))
            )
        else:
            excerpt = document_window(
                candidate.text, data.query, windows[index - 1], focus.get(index - 1, facets)
            )
        identity = (candidate.source, " ".join(excerpt.split()))
        if identity in seen:
            continue
        observe_coverage("excerpt", excerpt, candidate.source)
        seen.add(identity)
        citation_id = f"DOC:{candidate.chunk_id[:12]}"
        if (chunk_ids := review_chunk_ids.get()) is not None:
            chunk_ids[citation_id] = candidate.chunk_id
        ranks[citation_id] = index
        sources.append(
            EvidenceSource(
                source_id="",
                ticket_id=citation_id,
                subject=candidate.title,
                customer_query=(
                    f"{candidate.source} | {candidate.section} | position {candidate.position}"
                ),
                resolution=excerpt,
            )
        )
        if isinstance(siblings, list) and isinstance(winner, int):
            sources[-1]._ranked_excerpt = candidate.text
    return sources, ranks, "hybrid_rrf_mmr_rerank", context.document_retriever.store.collection_name


def document_window(text: str, query: str, budget: int, facets: list[str] | None = None) -> str:
    """Keep a contiguous verbatim window; prefer the head when coverage ties."""
    limit = min(1500, budget)
    if len(text) <= limit:
        return text
    query_terms = terms(query)
    mechanism = re.search(
        r"\b(?:coordinate|coordination|synchronize|synchronization|acquire|acknowledge|release|terminate|termination|control flow)\b",
        query,
        re.I,
    )
    procedural = re.search(
        r"\b(?:how|steps?|commands?|operands?|procedure|execute|verify|test|configuration|values?)\b",
        query,
        re.I,
    )
    starts = [0, *(m.end() for m in re.finditer(r"\s+", text))]
    windows = []
    next_start = 0
    facet_words = [terms(f) for f in (facets or [])]
    for start in starts:
        if start and start < next_start:
            continue
        window = text[start : start + limit]
        if start + limit < len(text) and not text[start + limit].isspace():
            cut = max((m.start() for m in re.finditer(r"\s+", window)), default=0)
            if cut:
                window = window[:cut]
        windows.append((window, terms(window)))
        next_start = start + limit // 4
    # Labels in configuration and code often spell concepts as one identifier.
    # Weight a matching word less if it appears in every competing window.
    vocabulary = query_terms.union(*facet_words)
    weights = {w: 1 / max(1, sum(w in words for _, words in windows)) for w in vocabulary}

    def score(item: tuple[str, set[str]]) -> tuple[float, int, float]:
        window, words = item
        covered = sum(sum(weights[w] for w in sorted(focus & words)) for focus in facet_words)
        relevance = sum(weights[w] for w in sorted(query_terms & words))
        if (
            procedural
            and relevance
            and re.search(
                r"\b\w+[.]\w+\(|(?:^|\s)--?[a-zA-Z][\w-]*|\b[\w.-]+:\s*[\w./-]+|\$\s+\w+", window
            )
        ):
            relevance *= 1.25
        operations = 0
        if "generate the test stimulus" in (facets or []):
            operations = len(set(re.findall(r"\$\s+([\w.-]+\s+[\w.-]+)", window)))
        elif mechanism and re.search(r"\b(?:while|if|for|until)\b", window):
            # Executable control flow can express a mechanism even when code
            # uses short identifiers instead of the wording in the question.
            operations = min(4, len(set(re.findall(r"\b\w+\.([A-Za-z_]\w*)\(", window))))
        return covered, operations, relevance

    return max(windows, key=score)[0]


def prioritize_parts(parts: list[str], sources: list[EvidenceSource]) -> list[EvidenceSource]:
    """Reserve an early slot for each distinct facet before applying the shared budget."""
    if len(parts) < 2 or not sources:
        return sources

    first = representatives(
        parts, [" ".join((s.subject, s.customer_query, s.resolution)) for s in sources]
    )
    return [sources[i] for i in first] + [s for i, s in enumerate(sources) if i not in first]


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
    supported = [p for p in data.request_parts if p.disposition == "supported"]
    batches: list[list[EvidenceSource]] = []
    for target_index, source_target in enumerate(targets):
        routed = [
            p
            for p in supported
            if data.part_retrieval_targets.get(p.part_id) in {source_target, "both"}
        ]
        # Keep a single comparison's shared qualifiers when the parser has split
        # its background from a trailing question. Explicitly routed independent
        # requests go to their own corpus, with no secret or unsupported parts.
        shared_comparison = bool(
            len(targets) == 1
            and re.search(r"\b(?:two|both)\b[^:?!]*:", data.query, re.I)
            and len(requirements(data.query)) == 2
        )
        independent = bool(
            routed and len(supported) > 1 and not shared_comparison and not data.investigations
        )
        jobs = (
            [update(data, query=p.text, request_parts=[p]) for p in routed]
            if independent
            else [data]
        )
        if source_target == "document" and not data.investigations:
            doc_jobs = []
            for job in jobs:
                facets = requirements(job.query)
                if len(facets) == 2 and re.search(
                    r"\b(?:compared?|contrast|differ|difference|versus)\b", job.query, re.I
                ):
                    for facet in comparison_queries(job.query, facets):
                        # Query-only branches do not change the request owners used by QA.
                        doc_jobs.append(update(job, query=facet[:2000], request_parts=[]))
                    independent = True
                else:
                    doc_jobs.append(job)
            jobs = doc_jobs
        for job_index, job in enumerate(jobs):
            if context.budget.reads >= context.budget.read_limit:
                break
            pending = len(jobs) - job_index - 1 + len(targets) - target_index - 1
            reserved = min(pending, max(0, context.budget.read_limit - context.budget.reads - 1))
            with span("retrieval.branch"):
                fields(
                    branch=job_index,
                    corpus=source_target,
                    owners=",".join(
                        p.part_id
                        for p in (job.request_parts or routed)
                        if p.disposition == "supported"
                    ),
                )
                if source_target == "ticket":
                    found, found_ranks, mode, collection = _ticket_evidence(
                        job, context, reserved_reads=reserved, retry_empty_part=independent
                    )
                    for source in found:
                        observe_coverage("candidate", source.resolution, source.ticket_id)
                        observe_coverage("excerpt", source.resolution, source.ticket_id)
                else:
                    found, found_ranks, mode, collection = _document_evidence(job, context)
                    if (
                        independent
                        and not found
                        and context.budget.reads < context.budget.read_limit - reserved
                    ):
                        focus = " ".join(
                            w for w in re.findall(r"[\w.-]+", job.query) if case_terms(w)
                        )
                        if len(focus) >= 3 and focus.casefold() != job.query.casefold():
                            found, found_ranks, mode, collection = _document_evidence(
                                update(job, query=focus), context
                            )
                evidence_stage(
                    "excerpt_selected",
                    (s.ticket_id for s in found),
                    sizes=(len(s.resolution) for s in found),
                )
            batches.append(found)
            ranks.update(found_ranks)
            modes.append(mode)
            collections.append(collection)
    # Interleave each branch's first winner before admitting its lower hits.
    seen = set()
    for group in zip_longest(*batches):
        for source in group:
            if source is not None and source.ticket_id not in seen:
                sources.append(source)
                seen.add(source.ticket_id)
    if len(batches) > 1 and "top_k" in data.request.model_fields_set:
        sources = sources[: data.request.top_k]
    sources = bound_sources(sources, context.generation.settings.context_chars)
    evidence_stage("context_packed", (s.ticket_id for s in sources))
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
        exact_miss = not sources and modes and all(mode == "ticket_id" for mode in modes)
        target = "investigation" if not exact_miss and can_investigate(data, context) else "end"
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
        partial_part_ids=[],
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
        # A manual cannot establish what support told a particular customer.
        and not single_ticket_request(data.supported_query)
        and context.document_retriever is not None
        and not context.filters.model_dump(exclude_none=True)
        and "document" not in attempted
    ):
        return "document"
    # An unrelated support incident cannot establish a reference procedure.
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
    if data.retrieval_target == "document" and data.reason == "qa_rejected" and data.recovery_term:
        refined = (refined + " " + data.recovery_term)[:2000]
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
            evidence_clarification(
                part,
                data.retrieval_target,
                part.part_id in generated.partial_part_ids,
                generated.missing_facets.get(part.part_id),
            )
            for part in supported_parts
            if part.part_id in generated.unanswered_part_ids | generated.partial_part_ids
        ]
        notices = [*clarified, *required_notices(data.request_parts)]
        if notices:
            draft.answer = "\n\n".join([draft.answer, *notices])
    target: Node = "qa" if draft.status == "answered" else "end"
    if draft.reason == "unverified_evidence" and can_repair(data, context):
        target = "investigation"
    if (
        draft.reason == "model_abstained"
        and can_repair(data, context)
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
        partial_part_ids=sorted(generated.partial_part_ids),
        missing_facets=generated.missing_facets,
        claim_owners=list(generated.claim_owners),
        recovery_term=generated.recovery_term,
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
        generation_context(
            data.supported_query,
            draft.sources,
            [
                GenerationRequestPart(part_id=part.part_id, text=part.text)
                for part in data.request_parts
                if part.disposition == "supported"
            ],
        ),
        ensure_ascii=False,
    )
    citations_valid = bool(draft.claims) and all(
        claim.evidence
        and all(
            evidence.source_id in sources
            and len(" ".join(evidence.quote.split())) >= 12
            and " ".join(evidence.quote.split())
            in " ".join(sources[evidence.source_id].resolution.split())
            for evidence in claim.evidence
        )
        for claim in draft.claims
    )
    lines = [claim.with_citations(sources) for claim in draft.claims]
    clarified = [
        evidence_clarification(
            part,
            data.retrieval_target,
            part.part_id in data.partial_part_ids,
            data.missing_facets.get(part.part_id),
        )
        for part in data.request_parts
        if part.part_id in data.clarified_part_ids or part.part_id in data.partial_part_ids
    ]
    notices = [*clarified, *required_notices(data.request_parts)]
    expected_answer = "\n\n".join([*lines, *notices])
    supported_parts = [part for part in data.request_parts if part.disposition == "supported"]
    non_supported_parts = [part for part in data.request_parts if part.disposition != "supported"]
    gaps = {
        p.part_id: gap
        for p in supported_parts
        if p.part_id in data.answered_part_ids
        if (
            gap := missing_requirements(
                p.text,
                [
                    (c.text, coverage_evidence(p.text, c, sources))
                    for owner, c in zip(data.claim_owners, draft.claims, strict=False)
                    if owner == p.part_id
                ],
                documented_steps(p.text, [s.resolution for s in draft.sources]),
            )
        )
    }
    checks = {
        "answered": draft.status == "answered" and draft.reason == "supported_claims",
        "context_version": data.draft_version == data.context_version,
        "provenance": draft.provider == data.provider
        and draft.model == data.model
        and draft.prompt_version == PART_PROMPT_VERSION,
        "source_identity": bool(draft.sources)
        and len(sources) == len(draft.sources)
        and all(
            source.source_id == f"S{index}"
            and source.ticket_id in original
            and source
            == original[source.ticket_id].model_copy(update={"source_id": source.source_id})
            for index, source in enumerate(draft.sources, 1)
        ),
        "context_hash": draft.context_sha256
        == hashlib.sha256(expected_context.encode()).hexdigest(),
        "citations_and_quotes": citations_valid,
        "answer_matches_claims": draft.answer == expected_answer,
        "request_part_completeness": bool(supported_parts)
        and len(data.claim_owners) == len(draft.claims)
        and set(data.claim_owners) == set(data.answered_part_ids)
        and gaps == data.missing_facets
        and set(gaps).issubset(data.partial_part_ids)
        and bool(data.answered_part_ids)
        and set(data.partial_part_ids).issubset(data.answered_part_ids)
        and not (set(data.answered_part_ids) & set(data.clarified_part_ids))
        and {part.part_id for part in supported_parts}
        == set(data.answered_part_ids) | set(data.clarified_part_ids)
        and all(
            evidence_clarification(part, data.retrieval_target) in draft.answer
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
        next_node="end" if passed else "investigation" if can_repair(data, context) else "end",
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
        # Pure nodes have no remote side effects. Commit both observations before
        # accepting their transition. External I/O nodes still commit start first.
        batch = batch_observer.get() if node in {"triage", "qa"} else None
        began = datetime.now(UTC).isoformat() if batch else ""
        if not batch:
            await notify("workflow.started", {"node": node})
        context.budget.progress_ms += (time.perf_counter() - started) * 1000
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
            if data.drafts > 1:
                record_limited_repair()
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
        before_write = time.perf_counter()
        completed = {
            "node": node,
            "route": event.route,
            "reason": event.reason,
            "duration_ms": event.duration_ms,
        }
        if batch:
            await batch(
                (
                    {"kind": "workflow.started", "at": began, "data": {"node": node}},
                    {
                        "kind": "workflow.completed",
                        "at": datetime.now(UTC).isoformat(),
                        "data": completed,
                    },
                )
            )
        else:
            await notify("workflow.completed", completed)
        context.budget.progress_ms += (time.perf_counter() - before_write) * 1000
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
                "reported_tokens": budget.reported_tokens,
                "usage_reports": budget.usage_reports,
                "progress_observer_ms": round(budget.progress_ms),
                "repairs_skipped_budget": budget.repairs_skipped_budget,
                "answered_parts": len(data.answered_part_ids),
                "partial_parts": len(data.partial_part_ids),
                "unanswered_parts": len(data.clarified_part_ids)
                + sum(part.disposition != "supported" for part in data.request_parts),
                "read_operations": budget.reads,
            },
            total_latency_ms=round((time.perf_counter() - started) * 1000, 2),
            handoff_summary=None if data.outcome == "answered" else user_outcome(data),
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
            retry_after=result.retry_after,
            graph_version=result.graph_version,
            **result.counters,
        )
        if data.http_status >= 500:
            error()
        return result, data.http_status
