"""Replayable SSE delivery for durable conversation runs."""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from app.agents.dependencies import GraphRunner, get_orchestrator, get_trusted_filters
from app.agents.progress import batch_observer, clarify_reference, observer, retrieval_topic
from app.agents.state import OrchestrationResult
from app.api.v1.conversations import History
from app.documents.dependencies import get_document_retriever
from app.documents.retrieval import DocumentRetriever
from app.generation.dependencies import get_response_service
from app.generation.service import ResponseService
from app.models.persistence import WorkflowRun
from app.observability import async_span, error, fields
from app.observability import event as trace_event
from app.retrieval.dependencies import get_ticket_store
from app.retrieval.schemas import RetrievalFilters
from app.retrieval.store import QdrantTicketStore
from app.schemas.conversations import SubmitMessage
from app.services.conversations import ConversationService
from app.services.stream_events import cursor, frames

router = APIRouter(prefix="/conversations", tags=["conversation streams"])
log = logging.getLogger(__name__)
workers: set[asyncio.Task] = set()
subscribers = 0
admission = asyncio.Lock()


async def shutdown_workers() -> None:
    pending = list(workers)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


class StreamSubmission(SubmitMessage):
    use_context: bool = False
    regenerate: UUID | None = None


class Rename(BaseModel):
    title: str = Field(min_length=1, max_length=100, pattern=r"\S")


@router.patch("/{cid}")
async def rename(cid: UUID, body: Rename, history: History) -> dict:
    await history.rename(cid, body.title.strip())
    return {"saved": True}


@router.get("/{cid}/history")
async def history_page(
    cid: UUID, history: History, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)
) -> dict:
    return await history.history_page(cid, offset, limit)


@router.post("/{cid}/runs/{rid}/cancel")
async def cancel(cid: UUID, rid: UUID, history: History) -> dict:
    run = await history.stream_run(cid, rid, "cancellation.requested")
    fields(run_id=str(rid), stream_trace_id=(run.stream or {}).get("trace_id"))
    if run.status == "running" and (run.stream or {}).get("cancel_requested"):
        trace_event("cancellation.requested")
    return {
        "run_id": rid,
        "status": run.status,
        "requested": bool(run.stream and run.stream.get("cancel_requested")),
    }


@async_span("workflow.worker")
async def execute(
    history: ConversationService,
    cid: UUID,
    rid: UUID,
    invoke: Callable[[], Awaitable],
    initial: WorkflowRun | None = None,
) -> None:
    @async_span("persistence.progress")
    async def observe(kind: str, data: dict) -> None:
        run = await history.stream_run(cid, rid, kind, data)
        if run.status != "running":
            raise HTTPException(409, "Execution stopped.")

    @async_span("persistence.progress")
    async def observe_pair(entries: tuple[dict, ...]) -> None:
        run = await history.stream_run(cid, rid, "workflow.completed", progress_pair=entries)
        if run.status != "running":
            raise HTTPException(409, "Execution stopped.")

    batch_token = batch_observer.set(observe_pair)
    token = observer.set(observe)
    try:
        run = initial if initial is not None else await history.stream_run(cid, rid)
        fields(run_id=str(rid), stream_trace_id=(run.stream or {}).get("trace_id"))
        topic_token = retrieval_topic.set((run.stream or {}).get("topic", ""))
        clarify_reference.set(bool((run.stream or {}).get("clarify")))
        try:
            result, status = await invoke()
            await history.finish(cid, rid, result, status)
        finally:
            retrieval_topic.reset(topic_token)
    except Exception:
        try:
            final = await history.stream_run(cid, rid, "fail")
            if (final.stream or {}).get("cancelled"):
                trace_event("cancellation.confirmed")
            else:
                error()
        except (HTTPException, SQLAlchemyError):
            error()
            log.warning("stream_finalization_unconfirmed", extra={"run_id": str(rid)})
    finally:
        batch_observer.reset(batch_token)
        observer.reset(token)


async def delivery(
    history: ConversationService,
    cid: UUID,
    rid: UUID,
    offset: int,
    initial: WorkflowRun | None = None,
) -> AsyncIterator[str]:
    global subscribers
    subscribers += 1
    last = time.monotonic()
    first_event = first_answer = True
    try:
        while True:
            run = initial if initial is not None else await history.stream_run(cid, rid)
            initial = None
            events = frames(rid, cid, run.stream or {}, run.status, run.result, run.finished_at)
            for event in events[offset:]:
                offset = event["sequence"]
                yield f"id: {event['event_id']}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n"
                if first_event:
                    trace_event("stream.first_event_sent")
                    first_event = False
                if first_answer and event["type"] == "answer.delta":
                    trace_event("stream.first_answer_sent")
                    first_answer = False
                last = time.monotonic()
            if run.status != "running":
                trace_event("stream.delivery_completed")
                return
            if time.monotonic() - last >= history.settings.stream_heartbeat_seconds:
                yield f": heartbeat {rid}\n\n"
                last = time.monotonic()
            await asyncio.sleep(history.settings.stream_poll_seconds)
    finally:
        subscribers -= 1


async def response(
    history: ConversationService,
    cid: UUID,
    rid: UUID,
    last: str | None,
    *,
    replay: bool = False,
    initial: WorkflowRun | None = None,
) -> StreamingResponse:
    if subscribers >= history.settings.stream_max_clients:
        raise HTTPException(429, "Stream subscriber limit reached.")
    offset = cursor(last, rid)
    run = initial if initial is not None else await history.stream_run(cid, rid)
    fields(run_id=str(rid), stream_trace_id=(run.stream or {}).get("trace_id"), replay=replay)
    if offset > len(frames(rid, cid, run.stream or {}, run.status, run.result, run.finished_at)):
        raise HTTPException(409, "Cursor exceeds available history.")
    return StreamingResponse(
        delivery(history, cid, rid, offset, initial=run),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Run-ID": str(rid)},
    )


@router.get("/{cid}/runs/{rid}/events")
async def reconnect(
    cid: UUID,
    rid: UUID,
    history: History,
    last: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    trace_event("stream.reconnected")
    return await response(history, cid, rid, last, replay=True)


@router.post("/{cid}/messages/stream")
async def submit(
    cid: UUID,
    submission: StreamSubmission,
    history: History,
    graph: Annotated[GraphRunner, Depends(get_orchestrator)],
    generation: Annotated[ResponseService, Depends(get_response_service)],
    store: Annotated[QdrantTicketStore, Depends(get_ticket_store)],
    documents: Annotated[DocumentRetriever, Depends(get_document_retriever)],
    scope: Annotated[RetrievalFilters, Depends(get_trusted_filters)],
) -> StreamingResponse:
    if submission.request.provider not in (None, "groq") or generation.settings.provider != "groq":
        raise HTTPException(422, "Conversation generation requires Groq.")
    async with admission:
        if len(workers) >= history.settings.stream_max_workers:
            raise HTTPException(429, "Workflow capacity reached.", headers={"Retry-After": "2"})
        try:
            reserved = await history.reserve_run(
                cid,
                submission,
                streaming=True,
                context=submission.use_context,
                regenerate=submission.regenerate,
            )
        except HTTPException as exc:
            if exc.status_code != 409 or not isinstance(exc.detail, dict):
                raise
            return await response(history, cid, UUID(exc.detail["run_id"]), None, replay=True)
        rid = reserved.id
        replay = reserved.status == "completed"
        if not replay:

            async def invoke() -> tuple[OrchestrationResult, int]:
                return await graph.run(
                    submission.request,
                    store,
                    generation,
                    trusted_filters=scope,
                    document_retriever=documents,
                    run_id=str(rid),
                )

            task = asyncio.create_task(execute(history, cid, rid, invoke, initial=reserved))
            workers.add(task)
            task.add_done_callback(workers.discard)
    return await response(history, cid, rid, None, replay=replay, initial=reserved)
