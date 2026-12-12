"""FastAPI application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.db.lifecycle import lifespan as persistence_lifespan
from app.observability import RequestTracing, local_provider, use_tracer
from app.observability.collector import start_collector, stop_collector


class LocalAccess:
    """Check browser origins and Host before a request can reach the local API."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            settings = get_settings()
            headers = Headers(scope=scope)
            hosts = headers.getlist("host")
            origins = headers.getlist("origin")
            try:
                address = urlsplit("//" + hosts[0]) if len(hosts) == 1 else None
                allowed = (
                    address is not None
                    and address.hostname in settings.api_allowed_hosts
                    and address.username is None
                    and not (address.path or address.query or address.fragment)
                )
            except ValueError:
                allowed = False
            if not allowed or (
                origins and (len(origins) != 1 or origins[0] not in settings.api_browser_origins)
            ):
                await PlainTextResponse("Local access only.", status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    provider = None
    settings = get_settings()
    collector = start_collector(settings)
    if settings.observability_enabled:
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
        if collector is not None:
            stop_collector(collector)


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
    application.add_middleware(LocalAccess)
    application.include_router(api_router, prefix=settings.api_v1_prefix)
    application.add_api_route(
        "/health",
        health,
        methods=["GET"],
        tags=["health"],
    )
    return application


app = create_app()
