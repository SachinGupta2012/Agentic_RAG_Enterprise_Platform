"""Short transactions around existing orchestration, never around external calls."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from psycopg import Error as DriverError
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy import case, delete, select, text, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from app.agents.state import OrchestrationResult
from app.core.config import Settings
from app.models.persistence import (
    Citation,
    Conversation,
    Feedback,
    GuestBudget,
    Message,
    WorkflowRun,
)
from app.observability import async_span, fields
from app.retrieval.pii import redact_pii
from app.schemas.conversations import FeedbackRequest, SubmitMessage
from app.services.stream_events import is_followup, new_stream, timestamp, topic_for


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
                if source.ticket_id.startswith("DOC:"):
                    locator = source.customer_query.rsplit(" | ", 2)
                    if len(locator) == 3 and locator[2].startswith("position "):
                        snapshot.update(
                            source=locator[0], section=locator[1], position=locator[2][9:]
                        )
                if snapshot not in citations:
                    citations.append(snapshot)
        payload["response"]["sources"] = citations
    # Model/type roundtrip ensures all nested values are JSON-safe and redacted.
    saved = json.loads(json.dumps(redact(payload)))
    saved_citations = json.loads(json.dumps(redact(citations)))
    saved["run_id"] = str(UUID(result.run_id)) if _uuid(result.run_id) else saved["run_id"]
    if result.response:
        trusted = {
            item["source_record_id"] for item in citations if _uuid(item["source_record_id"])
        }
        # Some UUIDs contain digit groups shaped like phone numbers. Preserve only
        # server-issued citation markers, while redacting ordinary answer text.
        if trusted:
            marker = "(" + "|".join(re.escape("[" + key + "]") for key in sorted(trusted)) + ")"
            saved["response"]["answer"] = "".join(
                part if i % 2 else redact_pii(part)[0]
                for i, part in enumerate(re.split(marker, result.response.answer))
            )
        for clean, original in zip(saved_citations, citations, strict=True):
            if original["source_record_id"] in trusted:
                clean["source_record_id"] = original["source_record_id"]
        saved["response"]["sources"] = saved_citations
    return saved, saved_citations


def _uuid(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


class ConversationService:
    async def stream_run(
        self,
        cid: UUID,
        rid: UUID,
        kind: str = "",
        data: dict | None = None,
        *,
        progress_pair: tuple[dict, ...] = (),
    ) -> WorkflowRun:
        async with self.sessions.begin() as session:
            if kind in {"workflow.started", "workflow.completed"}:
                entries = progress_pair or ({"kind": kind, "data": data or {}, "at": timestamp()},)
                if progress_pair and (
                    [e["kind"] for e in entries] != ["workflow.started", "workflow.completed"]
                    or entries[0]["data"]["node"] != entries[1]["data"]["node"]
                    or entries[0]["data"]["node"] not in {"triage", "qa"}
                ):
                    raise ValueError("Invalid pure-node event pair")
                connection = await session.connection()
                driver = (await connection.get_raw_connection()).driver_connection
                schema = sql.Identifier(self.settings.database_schema)
                progress_sql = sql.SQL(
                    "UPDATE {s}.workflow_runs AS r SET stream=jsonb_set(r.stream, '{{events}}', "
                    "(r.stream->'events') || %s) FROM {s}.conversations AS c "
                    "WHERE r.id=%s AND r.conversation_id=%s AND c.id=r.conversation_id "
                    "AND (%s::text IS NULL OR c.workspace=%s) "
                    "AND c.expires_at > now() AND r.status='running' "
                    "AND r.stream->'events' IS NOT NULL "
                    "AND (r.stream->>'cancel_requested')::boolean IS NOT TRUE RETURNING r.*"
                ).format(s=schema)
                timeout = str(self.settings.database_timeout_seconds * 1000)
                # Same short transaction and commit barrier; send the timeout settings
                # and append without waiting a network round trip between statements.
                try:
                    async with driver.cursor(row_factory=dict_row) as cursor:
                        async with driver.pipeline():
                            await driver.execute(
                                "SELECT set_config('statement_timeout', %s, true), "
                                "set_config('lock_timeout', %s, true)",
                                (timeout, timeout),
                            )
                            await cursor.execute(
                                progress_sql,
                                (Jsonb(list(entries)), rid, cid, self.workspace, self.workspace),
                            )
                        row = await cursor.fetchone()
                except DriverError:
                    raise SQLAlchemyError("Progress persistence failed.") from None
                if row is not None:
                    return WorkflowRun(**row)
            else:
                await self.bounds(session)
            statement = (
                select(WorkflowRun)
                .join(Conversation, Conversation.id == WorkflowRun.conversation_id)
                .where(
                    WorkflowRun.id == rid,
                    Conversation.id == cid,
                    self.workspace_filter,
                    Conversation.expires_at > now(),
                )
            )
            if kind:
                statement = statement.with_for_update(of=WorkflowRun)
            run = await session.scalar(statement)
            if not run or not run.stream:
                raise HTTPException(404, "Stream unavailable.")
            meta = dict(run.stream)
            if kind and run.status == "running":
                if kind == "cancellation.requested" and not meta.get("cancel_requested"):
                    meta["cancel_requested"] = True
                elif kind == "cancellation.requested":
                    return run
                elif meta.get("cancel_requested"):
                    meta["cancelled"] = True
                    run.status = "interrupted"
                    run.finished_at = now()
                    run.stream = meta
                    return run
                elif kind == "fail":
                    run.status = "failed"
                    run.finished_at = now()
                    return run
                meta["events"] = [
                    *meta["events"],
                    *(progress_pair or ({"kind": kind, "data": data or {}, "at": timestamp()},)),
                ]
                run.stream = meta
            return run

    @async_span("persistence.rename")
    async def rename(self, identity: UUID, title: str) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            conversation = await self.conversation(session, identity)
            conversation.title = redact_pii(title)[0][:100]

    async def stream_for_request(self, identity: UUID, key: UUID) -> WorkflowRun:
        """Recover a browser turn even if its first response headers were lost."""
        async with self.sessions.begin() as session:
            await self.bounds(session)
            run = await session.scalar(
                select(WorkflowRun)
                .join(Conversation, Conversation.id == WorkflowRun.conversation_id)
                .where(
                    Conversation.id == identity,
                    self.workspace_filter,
                    Conversation.expires_at > now(),
                    WorkflowRun.idempotency_key == str(key),
                )
            )
            if run is None or not run.stream:
                raise HTTPException(404, "Turn has not been saved.")
            return run

    async def history_page(self, identity: UUID, offset: int, limit: int) -> dict:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            conversation = await self.conversation(session, identity)
            rows = list(
                await session.scalars(
                    select(Message)
                    .where(Message.conversation_id == identity)
                    .order_by(Message.sequence)
                    .offset(offset)
                    .limit(limit)
                )
            )
            ids = [m.id for m in rows]
            runs = list(
                await session.scalars(
                    select(WorkflowRun).where(
                        WorkflowRun.conversation_id == identity,
                        WorkflowRun.input_message_id.in_(ids)
                        | WorkflowRun.output_message_id.in_(ids),
                    )
                )
            )
            votes = {
                v.message_id: v
                for v in await session.scalars(select(Feedback).where(Feedback.message_id.in_(ids)))
            }
            by_message = {key: r for r in runs for key in (r.input_message_id, r.output_message_id)}
            messages = []
            for m in rows:
                run = by_message.get(m.id)
                vote = votes.get(m.id)
                meta = (run.stream or {}) if run else {}
                messages.append(
                    {
                        "id": m.id,
                        "role": m.role,
                        "content": m.content,
                        "sequence": m.sequence,
                        "run_id": run.id if run else None,
                        "trace_id": meta.get("trace_id"),
                        "status": ("cancelled" if meta.get("cancelled") else run.status)
                        if run
                        else None,
                        "result": run.result if run and m.role == "assistant" else None,
                        "feedback": {"positive": vote.positive, "comment": vote.comment}
                        if vote
                        else None,
                    }
                )
            return {
                "id": identity,
                "title": conversation.title,
                "expires_at": conversation.expires_at,
                "messages": messages,
            }

    def __init__(
        self, sessions: async_sessionmaker, settings: Settings, *, workspace: str | None = ""
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.workspace = workspace

    @property
    def workspace_filter(self) -> ColumnElement[bool]:
        # Only the private Lambda worker receives None, so it can finish any claimed run.
        return true() if self.workspace is None else Conversation.workspace == self.workspace

    async def admit_guest(self, workspace: str, category: str) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            await self.charge_guest(session, workspace, category)

    async def charge_guest(self, session: AsyncSession, workspace: str, category: str) -> None:
        guest, shared = self.settings.guest_limits[category]
        windows = [(60, guest, shared)]
        if category == "chat":
            windows.append((86400, *self.settings.guest_limits["chat_daily"]))
        at = now()
        for seconds, individual_limit, shared_limit in windows:
            end = datetime.fromtimestamp((int(at.timestamp()) // seconds + 1) * seconds, UTC)
            for who, limit in (("all", shared_limit), (workspace, individual_limit)):
                counter = insert(GuestBudget).values(
                    key=f"{category}:{seconds}:{who}", used=1, resets_at=end
                )
                expired = GuestBudget.resets_at <= at
                accepted = await session.scalar(
                    counter.on_conflict_do_update(
                        index_elements=[GuestBudget.key],
                        set_={
                            "used": case((expired, 1), else_=GuestBudget.used + 1),
                            "resets_at": end,
                        },
                        where=expired | (GuestBudget.used < limit),
                    ).returning(GuestBudget.used)
                )
                if accepted is None:
                    raise HTTPException(
                        429,
                        "Guest usage limit reached. Please try again later.",
                        headers={
                            "Retry-After": str(max(1, int(end.timestamp()) - int(at.timestamp())))
                        },
                    )

    async def bounds(self, session: AsyncSession) -> None:
        timeout = str(self.settings.database_timeout_seconds * 1000)
        await session.execute(
            text(
                "SELECT set_config('statement_timeout', :timeout, true), "
                "set_config('lock_timeout', :timeout, true)"
            ),
            {"timeout": timeout},
        )

    async def conversation(self, session: AsyncSession, identity: UUID) -> Conversation:
        row = await session.scalar(
            select(Conversation)
            .where(Conversation.id == identity, self.workspace_filter)
            .with_for_update()
        )
        if row is None or row.expires_at <= now():
            raise HTTPException(404, "Conversation not found.")
        return row

    @async_span("persistence.create")
    async def create(self) -> dict:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            created = now()
            row = Conversation(
                workspace=self.workspace or "",
                created_at=created,
                expires_at=created + timedelta(days=self.settings.persistence_retention_days),
            )
            session.add(row)
            await session.flush()
            result = {"id": str(row.id), "created_at": created, "expires_at": row.expires_at}
        return result

    async def list_conversations(self, offset: int, limit: int, q: str = "") -> list[dict]:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            query = select(Conversation).where(
                Conversation.expires_at > now(), self.workspace_filter
            )
            if q:
                query = query.where(
                    Conversation.title.icontains(q, autoescape=True)
                    | Conversation.id.in_(
                        select(Message.conversation_id).where(
                            Message.content.icontains(q, autoescape=True)
                        )
                    )
                )
            rows = await session.scalars(
                query.order_by(Conversation.created_at, Conversation.id).offset(offset).limit(limit)
            )
            return [
                {
                    "id": str(row.id),
                    "title": row.title,
                    "created_at": row.created_at,
                    "expires_at": row.expires_at,
                }
                for row in rows
            ]

    @async_span("persistence.purge")
    async def purge(self, identity: UUID) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            # Cascade removes messages, runs, citations and feedback, including active runs.
            await session.execute(
                delete(Conversation).where(Conversation.id == identity, self.workspace_filter)
            )

    @async_span("persistence.maintenance")
    async def maintenance(self) -> None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            timestamp = now()
            await session.execute(delete(GuestBudget).where(GuestBudget.resets_at <= timestamp))
            await session.execute(delete(Conversation).where(Conversation.expires_at <= timestamp))
            await session.execute(
                update(WorkflowRun)
                .where(WorkflowRun.status == "running", WorkflowRun.lease_expires_at <= timestamp)
                .values(status="interrupted", finished_at=timestamp)
            )

    async def begin(
        self,
        identity: UUID,
        submission: SubmitMessage,
        *,
        streaming: bool = False,
        context: bool = False,
        regenerate: UUID | None = None,
    ) -> tuple[UUID, dict | None, int]:
        run = await self.reserve_run(
            identity, submission, streaming=streaming, context=context, regenerate=regenerate
        )
        return run.id, run.result, run.http_status or 200

    @async_span("persistence.begin")
    async def reserve_run(
        self,
        identity: UUID,
        submission: SubmitMessage,
        *,
        streaming: bool,
        context: bool,
        regenerate: UUID | None,
        allow_new: bool = True,
    ) -> WorkflowRun:
        """Return the committed snapshot, also used as the first SSE delivery frame."""
        fingerprint = hashlib.sha256(submission.request.model_dump_json().encode()).hexdigest()
        async with self.sessions.begin() as session:
            await self.bounds(session)
            conversation = await self.conversation(session, identity)
            # This row is locked. A reservation inserts its user message and
            # increments the sequence in the same transaction as its run.
            has_history = conversation.next_sequence > 1
            prior = None
            if has_history:
                prior = await session.scalar(
                    select(WorkflowRun).where(
                        WorkflowRun.conversation_id == identity,
                        WorkflowRun.idempotency_key == submission.idempotency_key,
                    )
                )
            if prior:
                if streaming and (
                    not prior.stream
                    or prior.stream.get("context") != context
                    or prior.stream.get("regenerate") != (str(regenerate) if regenerate else None)
                ):
                    raise HTTPException(409, "Key belongs to a different submission.")
                if prior.request_hash != fingerprint:
                    raise HTTPException(409, "Idempotency key was used for a different request.")
                if prior.status == "completed":
                    return prior
                raise HTTPException(409, {"run_id": str(prior.id), "status": prior.status})
            if not allow_new:
                raise HTTPException(429, "Workflow capacity reached.", headers={"Retry-After": "2"})
            if self.workspace:
                await self.charge_guest(session, self.workspace, "chat")
            timestamp = now()
            metadata = None
            if streaming:
                metadata = new_stream()
                if self.settings.cloud_worker_name:
                    # Persist only options. The query is already stored in the redacted message.
                    metadata["pending_request"] = submission.request.model_dump(
                        mode="json", exclude={"query"}
                    )
                metadata.update(
                    context=context, regenerate=str(regenerate) if regenerate else None, topic=""
                )
                if regenerate:
                    original = await session.scalar(
                        select(WorkflowRun).where(
                            WorkflowRun.id == regenerate, WorkflowRun.conversation_id == identity
                        )
                    )
                    original_input = (
                        await session.get(Message, original.input_message_id) if original else None
                    )
                    if (
                        not original
                        or original.status == "running"
                        or not original_input
                        or submission.request.query != original_input.content
                    ):
                        raise HTTPException(409, "Original request is unavailable or differs.")
                    metadata["topic"] = (original.stream or {}).get("topic", "")
                    metadata["context_message_id"] = (original.stream or {}).get(
                        "context_message_id"
                    )
                elif context and has_history:
                    previous = await session.scalar(
                        select(Message)
                        .where(Message.conversation_id == identity, Message.role == "user")
                        .order_by(Message.sequence.desc())
                        .limit(1)
                    )
                    if previous:
                        metadata["topic"] = topic_for(
                            submission.request.query,
                            previous.content,
                            self.settings.stream_context_chars,
                        )
                        if metadata["topic"]:
                            metadata["context_message_id"] = str(previous.id)
                metadata["clarify"] = (
                    context and is_followup(submission.request.query) and not metadata["topic"]
                )
                metadata["effective_query_hash"] = hashlib.sha256(
                    (submission.request.query + " " + metadata["topic"]).strip().encode()
                ).hexdigest()
            message = Message(
                conversation_id=identity,
                sequence=conversation.next_sequence,
                role="user",
                content=redact_pii(submission.request.query)[0],
                created_at=timestamp,
            )
            conversation.next_sequence += 1
            if not conversation.title:
                conversation.title = message.content[:100]
            session.add(message)
            await session.flush()
            run = WorkflowRun(
                stream=metadata,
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
            fields(run_id=str(run_id), stream_trace_id=(metadata or {}).get("trace_id"))
        return run

    async def pending_cloud_runs(self) -> list[tuple[UUID, UUID]]:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            rows = await session.execute(
                select(WorkflowRun.conversation_id, WorkflowRun.id)
                .where(
                    WorkflowRun.status == "running",
                    WorkflowRun.stream.op("?")("pending_request"),
                    WorkflowRun.lease_expires_at > now(),
                )
                .order_by(WorkflowRun.created_at)
                .limit(4)
            )
            return [(cid, rid) for cid, rid in rows]

    async def claim_cloud_run(self, cid: UUID, rid: UUID) -> tuple[WorkflowRun, dict] | None:
        async with self.sessions.begin() as session:
            await self.bounds(session)
            run = await session.scalar(
                select(WorkflowRun)
                .join(Conversation, Conversation.id == WorkflowRun.conversation_id)
                .where(
                    WorkflowRun.id == rid,
                    Conversation.id == cid,
                    Conversation.expires_at > now(),
                    WorkflowRun.status == "running",
                    WorkflowRun.lease_expires_at > now(),
                )
                .with_for_update(of=WorkflowRun)
            )
            if run is None or "pending_request" not in (run.stream or {}):
                return None
            meta = dict(run.stream)
            options = meta.pop("pending_request")
            run.stream = meta
            run.lease_expires_at = now() + timedelta(
                seconds=self.settings.persistence_lease_seconds
            )
            message = await session.get(Message, run.input_message_id)
            if message is None:
                raise RuntimeError("Missing durable request")
            return run, {**options, "query": message.content}

    @async_span("persistence.finish")
    async def finish(
        self, identity: UUID, run_id: UUID, result: OrchestrationResult, status: int
    ) -> dict:
        fields(run_id=str(run_id))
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
            if run.stream and run.stream.get("cancel_requested"):
                raise HTTPException(409, "Cancellation pending.")
            if (
                run.stream
                and result.outcome == "answered"
                and (
                    not result.response
                    or not result.qa_checks
                    or not all(result.qa_checks.values())
                )
            ):
                raise ValueError("Unverified streaming result")
            message = Message(
                conversation_id=identity,
                sequence=conversation.next_sequence,
                role="assistant",
                content=payload["response"]["answer"]
                if result.response
                else (payload.get("handoff_summary") or payload["reason"]),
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

    @async_span("persistence.fail")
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

    @async_span("persistence.feedback")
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
