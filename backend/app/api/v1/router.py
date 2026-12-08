"""Version 1 API router."""

from fastapi import APIRouter

from app.api.v1 import conversations, documents, orchestration, responses, retrieval, streams

api_router = APIRouter()


@api_router.get("/health", tags=["health"])
def health() -> dict[str, str]:
    """Liveness probe for the API."""

    return {"status": "ok"}


api_router.include_router(retrieval.router)
api_router.include_router(responses.router)
api_router.include_router(orchestration.router)
api_router.include_router(documents.router)
api_router.include_router(conversations.router)
api_router.include_router(streams.router)
