"""Retention and expired-run reconciliation while the API is running."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from app.agents.config import get_orchestration_settings
from app.api.v1.streams import shutdown_workers
from app.core.config import get_settings
from app.db.session import create_database
from app.observability import span
from app.services.conversations import ConversationService

logger = logging.getLogger(__name__)


async def maintain(history: ConversationService, interval: int) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await history.maintenance()
        except Exception:
            logger.error("persistence_maintenance_failed")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if not settings.persistence_enabled:
        yield
        return
    with span("persistence.configure"):
        if settings.persistence_lease_seconds <= get_orchestration_settings().timeout_seconds + 30:
            raise ValueError(
                "Persistence lease must exceed workflow timeout by more than 30 seconds"
            )
        engine, sessions = create_database(settings)
    task = None
    try:
        history = ConversationService(sessions, settings)
        # Fail startup safely if migration/connectivity is missing; no automatic schema changes.
        try:
            with span("persistence.startup"):
                await history.maintenance()
        except Exception:
            raise RuntimeError(
                "Persistence initialization failed; check database and migrations"
            ) from None
        app.state.conversations = history
        task = asyncio.create_task(maintain(history, settings.persistence_cleanup_seconds))
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await shutdown_workers()
        app.state.conversations = None
        await engine.dispose()
