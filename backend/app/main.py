"""FastAPI application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.db.lifecycle import lifespan as persistence_lifespan
from app.observability import RequestTracing, local_provider, use_tracer


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    provider = None
    if get_settings().observability_enabled:
        try:
            provider = local_provider()
        except Exception:
            logging.getLogger(__name__).warning(
                "local_tracing_unavailable; check the observability extra"
            )
    tracer = provider.get_tracer("app") if provider else None
    app.state.local_tracer = tracer
    try:
        with use_tracer(tracer):
            async with persistence_lifespan(app):
                yield
    finally:
        app.state.local_tracer = None
        if provider:
            try:
                provider.shutdown()
            except Exception:
                logging.getLogger(__name__).warning("local_tracing_shutdown_failed")


def health() -> dict[str, str]:
    """Liveness probe for the API."""

    return {"status": "ok"}


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""

    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Multi-agent RAG platform for enterprise customer support.",
        lifespan=lifespan,
    )
    application.add_middleware(RequestTracing)
    application.include_router(api_router, prefix=settings.api_v1_prefix)
    application.add_api_route(
        "/health",
        health,
        methods=["GET"],
        tags=["health"],
    )
    return application


app = create_app()
