"""Optional, request-local progress observer. Only public node metadata crosses it."""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

observer: ContextVar[Callable[[str, dict], Awaitable[None]] | None] = ContextVar(
    "observer", default=None
)
batch_observer: ContextVar[Callable[[tuple[dict, ...]], Awaitable[None]] | None] = ContextVar(
    "progress_batch_observer", default=None
)
retrieval_topic: ContextVar[str] = ContextVar("retrieval_topic", default="")
clarify_reference: ContextVar[bool] = ContextVar("clarify_reference", default=False)


async def notify(kind: str, data: dict) -> None:
    callback = observer.get()
    if callback:
        await callback(kind, data)
