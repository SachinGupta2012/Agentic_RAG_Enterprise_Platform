"""Durable single-user history; legacy endpoints remain stateless."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.agents.dependencies import GraphRunner, get_orchestrator, get_trusted_filters
from app.documents.dependencies import get_document_retriever
from app.documents.retrieval import DocumentRetriever
from app.generation.dependencies import get_response_service
from app.generation.service import ResponseService
from app.observability import fields
from app.retrieval.dependencies import get_ticket_store
from app.retrieval.schemas import RetrievalFilters
from app.retrieval.store import QdrantTicketStore
from app.schemas.conversations import FeedbackRequest, SubmitMessage
from app.services.conversations import ConversationService

router = APIRouter(prefix="/conversations", tags=["conversations"])


async def service(request: Request) -> AsyncIterator[ConversationService]:
    history = getattr(request.app.state, "conversations", None)
    if history is None:
        fields(reason="persistence_disabled")
        raise HTTPException(503, "Persistence is disabled.")
    try:
        workspace = getattr(request.state, "guest_workspace", None)
        if workspace is not None:
            history = ConversationService(history.sessions, history.settings, workspace=workspace)
        yield history
    except SQLAlchemyError:
        fields(reason="storage_unavailable")
        raise HTTPException(
            503, "Durable storage unavailable; result was not confirmed saved."
        ) from None


History = Annotated[ConversationService, Depends(service)]


@router.post("", status_code=201)
async def create(history: History) -> dict:
    return await history.create()


@router.get("")
async def list_conversations(
    history: History,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    q: str = Query("", max_length=200),
) -> list[dict]:
    return await history.list_conversations(offset, limit, q)


@router.delete("/{conversation_id}", status_code=204)
async def purge(conversation_id: UUID, history: History) -> Response:
    await history.purge(conversation_id)
    return Response(status_code=204)


@router.get("/{conversation_id}/messages")
async def messages(
    conversation_id: UUID,
    history: History,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
) -> list[dict]:
    return await history.messages(conversation_id, offset, limit)


@router.get("/{conversation_id}/runs/{run_id}")
async def read_run(conversation_id: UUID, run_id: UUID, history: History) -> dict:
    return await history.read_run(conversation_id, run_id)


@router.put("/{conversation_id}/messages/{message_id}/feedback", status_code=204)
async def feedback(
    conversation_id: UUID, message_id: UUID, request: FeedbackRequest, history: History
) -> Response:
    await history.feedback(conversation_id, message_id, request)
    return Response(status_code=204)


@router.post("/{conversation_id}/messages")
async def submit(
    conversation_id: UUID,
    submission: SubmitMessage,
    history: History,
    graph: Annotated[GraphRunner, Depends(get_orchestrator)],
    store: Annotated[QdrantTicketStore, Depends(get_ticket_store)],
    generation: Annotated[ResponseService, Depends(get_response_service)],
    documents: Annotated[DocumentRetriever, Depends(get_document_retriever)],
    scope: Annotated[RetrievalFilters, Depends(get_trusted_filters)],
) -> JSONResponse:
    if submission.request.provider not in (None, "groq") or generation.settings.provider != "groq":
        raise HTTPException(422, "Conversation generation requires Groq.")
    run_id, saved, status = await history.begin(conversation_id, submission)
    if saved is None:
        try:
            result, status = await graph.run(
                submission.request,
                store,
                generation,
                trusted_filters=scope,
                document_retriever=documents,
                run_id=str(run_id),
            )
        except PermissionError:
            await history.fail(run_id)
            raise HTTPException(403, "Requested filters are outside the allowed scope.") from None
        except Exception:
            await history.fail(run_id)
            raise HTTPException(500, "Workflow failed; no automatic retry was made.") from None
        saved = await history.finish(conversation_id, run_id, result, status)
    retry_after = saved["result"].get("retry_after")
    headers = {"Retry-After": str(retry_after)} if retry_after else None
    return JSONResponse(status_code=status, content=saved, headers=headers)
