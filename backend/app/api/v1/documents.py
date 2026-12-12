"""Multi-format document retrieval and grounded answering endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.documents.answering import DocumentAnswerService
from app.documents.dependencies import get_document_answer_service, get_document_store
from app.documents.reranking import RerankerError, RerankerNotConfigured
from app.documents.schemas import (
    DocumentAnswerRequest,
    DocumentAnswerResponse,
    DocumentHealthResponse,
    DocumentSearchRequest,
    DocumentSearchResponse,
)
from app.documents.store import QdrantDocumentStore
from app.providers.chat import ProviderError, ProviderNotConfigured, ProviderRateLimited
from app.retrieval.store import RetrievalError

router = APIRouter(prefix="/documents", tags=["documents"])


@router.get("/health", response_model=DocumentHealthResponse)
def health(
    store: Annotated[QdrantDocumentStore, Depends(get_document_store)],
) -> DocumentHealthResponse:
    try:
        return store.health()
    except RetrievalError as exc:
        raise HTTPException(503, "Document collection is unavailable or not ready.") from exc


@router.post("/search", response_model=DocumentSearchResponse)
def search(
    request: DocumentSearchRequest,
    service: Annotated[DocumentAnswerService, Depends(get_document_answer_service)],
) -> DocumentSearchResponse:
    try:
        return service.search(request)
    except RerankerNotConfigured as exc:
        raise HTTPException(503, "Document reranker is not configured.") from exc
    except RerankerError:
        raise HTTPException(503, "Document reranking is temporarily unavailable.") from None
    except RetrievalError as exc:
        raise HTTPException(503, "Document retrieval is unavailable.") from exc


@router.post("/answer", response_model=DocumentAnswerResponse)
def answer(
    request: DocumentAnswerRequest,
    service: Annotated[DocumentAnswerService, Depends(get_document_answer_service)],
) -> DocumentAnswerResponse:
    try:
        return service.answer(request)
    except ProviderRateLimited as exc:
        raise HTTPException(
            429,
            "Generation quota is temporarily unavailable.",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    except (ProviderNotConfigured, RerankerNotConfigured) as exc:
        raise HTTPException(503, "Document answering is not configured.") from exc
    except RerankerError:
        raise HTTPException(503, "Document reranking is temporarily unavailable.") from None
    except ProviderError as exc:
        raise HTTPException(502, "Document answer generation failed.") from exc
    except RetrievalError as exc:
        raise HTTPException(503, "Document retrieval is unavailable.") from exc
