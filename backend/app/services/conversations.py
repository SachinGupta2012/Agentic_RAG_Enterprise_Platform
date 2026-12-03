"""Short transactions around existing orchestration, never around external calls."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.state import OrchestrationResult
from app.core.config import Settings
from app.models.persistence import Citation, Conversation, Feedback, Message, WorkflowRun
from app.retrieval.pii import redact_pii
from app.schemas.conversations import FeedbackRequest, SubmitMessage


def now() -> datetime:
    return datetime.now(UTC)


def redact(value: object) -> object:
    if isinstance(value, str):
        return redact_pii(value)[0]
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    return value


def result_snapshot(result: OrchestrationResult) -> tuple[dict, list[dict]]:
    """Keep only cited excerpts, never full retrieved issue/resolution text."""
    payload = result.model_dump(mode="json")
    citations: list[dict] = []
    if result.response:
        sources = {source.source_id: source for source in result.response.sources}
        for claim in result.response.claims:
            for evidence in claim.evidence:
                source = sources[evidence.source_id]
                snapshot = {
                    "source_id": source.source_id,
                    "source_record_id": source.ticket_id,
                    "title": source.subject,
                    "quote": evidence.quote,
                    "collection": result.response.collection,
                }
                if snapshot not in citations:
                    citations.append(snapshot)
        payload["response"]["sources"] = citations
    # Model/type roundtrip ensures all nested values are JSON-safe and redacted.
    return json.loads(json.dumps(redact(payload))), json.loads(json.dumps(redact(citations)))


class ConversationService:
    def __init__(self, sessions: async_sessionmaker, settings: Settings) -> None:
        self.sessions = sessions
        self.settings = settings

    async def bounds(self, session: AsyncSession) -> None:
        timeout = str(self.settings.database_timeout_seconds * 1000)
        await session.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"), {"timeout": timeout}
        )
        await session.execute(
            text("SELECT set_config('lock_timeout', :timeout, true)"), {"timeout": timeout}
        )

    async def conversation(self, session: AsyncSession, identity: UUID) -> Conversation:
        row = await session.scalar(
            select(Conversation).where(Conversation.id == identity).with_for_update()
        )
        if row is None or row.expires_at <= now():
            raise HTTPException(404, "Conversation not found.")
        return row

    async def create(self) -> dict:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            created = now()
            row = Conversation(
                created_at=created,
                expires_at=created + timedelta(days=self.settings.persistence_retention_days),
            )
            session.add(row)
            await session.flush()
            result = {"id": str(row.id), "created_at": created, "expires_at": row.expires_at}
        return result

    async def list_conversations(self, offset: int, limit: int) -> list[dict]:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            rows = await session.scalars(
                select(Conversation)
                .where(Conversation.expires_at > now())
                .order_by(Conversation.created_at, Conversation.id)
                .offset(offset)
                .limit(limit)
            )
            return [
                {"id": str(row.id), "created_at": row.created_at, "expires_at": row.expires_at}
                for row in rows
            ]

    async def purge(self, identity: UUID) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            # Cascade removes messages, runs, citations and feedback, including active runs.
            await session.execute(delete(Conversation).where(Conversation.id == identity))

    async def maintenance(self) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            timestamp = now()
            await session.execute(delete(Conversation).where(Conversation.expires_at <= timestamp))
            await session.execute(
                update(WorkflowRun)
                .where(WorkflowRun.status == "running", WorkflowRun.lease_expires_at <= timestamp)
                .values(status="interrupted", finished_at=timestamp)
            )

    async def begin(
        self, identity: UUID, submission: SubmitMessage
    ) -> tuple[UUID, dict | None, int]:
        fingerprint = hashlib.sha256(submission.request.model_dump_json().encode()).hexdigest()
        async with self.sessions.begin() as session:
            await self.bounds(session)
            conversation = await self.conversation(session, identity)
            prior = await session.scalar(
                select(WorkflowRun).where(
                    WorkflowRun.conversation_id == identity,
                    WorkflowRun.idempotency_key == submission.idempotency_key,
                )
            )
            if prior:
                if prior.request_hash != fingerprint:
                    raise HTTPException(409, "Idempotency key was used for a different request.")
                if prior.status == "completed":
                    return prior.id, prior.result, prior.http_status or 200
                raise HTTPException(409, {"run_id": str(prior.id), "status": prior.status})
            timestamp = now()
            message = Message(
                conversation_id=identity,
                sequence=conversation.next_sequence,
                role="user",
                content=redact_pii(submission.request.query)[0],
                created_at=timestamp,
            )
            conversation.next_sequence += 1
            session.add(message)
            await session.flush()
            run = WorkflowRun(
                conversation_id=identity,
                input_message_id=message.id,
                idempotency_key=submission.idempotency_key,
                request_hash=fingerprint,
                status="running",
                created_at=timestamp,
                lease_expires_at=timestamp
                + timedelta(seconds=self.settings.persistence_lease_seconds),
            )
            session.add(run)
            await session.flush()
            run_id = run.id
        return run_id, None, 200

    async def finish(
        self, identity: UUID, run_id: UUID, result: OrchestrationResult, status: int
    ) -> dict:
        payload, citations = result_snapshot(result)
        async with self.sessions.begin() as session:
            await self.bounds(session)
            conversation = await self.conversation(session, identity)
            run = await session.scalar(
                select(WorkflowRun)
                .where(
                    WorkflowRun.id == run_id,
                    WorkflowRun.conversation_id == identity,
                )
                .with_for_update()
            )
            if run is None or run.status != "running" or run.lease_expires_at <= now():
                raise HTTPException(409, "Run interrupted or purged; result was not saved.")
            if result.run_id != str(run_id):
                raise ValueError("Workflow correlation mismatch")
            message = Message(
                conversation_id=identity,
                sequence=conversation.next_sequence,
                role="assistant",
                content=redact_pii(
                    result.response.answer
                    if result.response
                    else (result.handoff_summary or result.reason)
                )[0],
                created_at=now(),
            )
            conversation.next_sequence += 1
            session.add(message)
            await session.flush()
            for ordinal, citation in enumerate(citations, 1):
                session.add(
                    Citation(
                        message_id=message.id,
                        ordinal=ordinal,
                        source_id=citation["source_id"],
                        snapshot=citation,
                    )
                )
            payload = {"message_id": str(message.id), "result": payload}
            run.output_message_id = message.id
            run.status = "completed"
            run.finished_at = now()
            run.http_status = status
            run.result = payload
        return payload

    async def fail(self, run_id: UUID) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            await session.execute(
                update(WorkflowRun)
                .where(
                    WorkflowRun.id == run_id,
                    WorkflowRun.status == "running",
                )
                .values(status="failed", finished_at=now())
            )

    async def messages(self, identity: UUID, offset: int, limit: int) -> list[dict]:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            await self.conversation(session, identity)
            rows = await session.scalars(
                select(Message)
                .where(Message.conversation_id == identity)
                .order_by(Message.sequence)
                .offset(offset)
                .limit(limit)
            )
            return [
                {
                    "id": str(row.id),
                    "role": row.role,
                    "content": row.content,
                    "sequence": row.sequence,
                    "created_at": row.created_at,
                }
                for row in rows
            ]

    async def read_run(self, identity: UUID, run_id: UUID) -> dict:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            await self.conversation(session, identity)
            row = await session.scalar(
                select(WorkflowRun).where(
                    WorkflowRun.id == run_id, WorkflowRun.conversation_id == identity
                )
            )
            if row is None:
                raise HTTPException(404, "Run not found.")
            return {
                "run_id": str(row.id),
                "status": row.status,
                "http_status": row.http_status,
                "result": row.result,
            }

    async def feedback(self, identity: UUID, message_id: UUID, feedback: FeedbackRequest) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            await self.conversation(session, identity)
            message = await session.scalar(
                select(Message).where(
                    Message.id == message_id,
                    Message.conversation_id == identity,
                    Message.role == "assistant",
                )
            )
            if message is None:
                raise HTTPException(404, "Assistant message not found.")
            values = {
                "positive": feedback.positive,
                "comment": redact_pii(feedback.comment)[0],
                "updated_at": now(),
            }
            await session.execute(
                insert(Feedback)
                .values(message_id=message_id, **values)
                .on_conflict_do_update(index_elements=[Feedback.message_id], set_=values)
            )
