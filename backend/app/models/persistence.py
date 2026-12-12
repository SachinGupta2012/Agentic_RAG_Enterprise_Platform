"""Relational application history. No embeddings or full source documents."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Conversation(Base):
    __tablename__ = "conversations"
    workspace: Mapped[str] = mapped_column(String(64), server_default="", index=True)
    title: Mapped[str | None] = mapped_column(String(100))
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    next_sequence: Mapped[int] = mapped_column(default=1)


class GuestBudget(Base):
    __tablename__ = "guest_budgets"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    resets_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    used: Mapped[int]


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sequence"),
        CheckConstraint("role IN ('user', 'assistant')"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("application.conversations.id", ondelete="CASCADE"), index=True
    )
    sequence: Mapped[int]
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"
    stream: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    __table_args__ = (
        UniqueConstraint("conversation_id", "idempotency_key"),
        CheckConstraint("status IN ('running', 'completed', 'failed', 'interrupted')"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("application.conversations.id", ondelete="CASCADE"), index=True
    )
    input_message_id: Mapped[UUID] = mapped_column(
        ForeignKey("application.messages.id", ondelete="CASCADE"), unique=True
    )
    output_message_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("application.messages.id", ondelete="CASCADE"), unique=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None]
    result: Mapped[dict | None] = mapped_column(JSONB)


class Citation(Base):
    __tablename__ = "citations"
    __table_args__ = (UniqueConstraint("message_id", "ordinal"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    message_id: Mapped[UUID] = mapped_column(
        ForeignKey("application.messages.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int]
    source_id: Mapped[str] = mapped_column(String(128))
    snapshot: Mapped[dict] = mapped_column(JSONB)


class Feedback(Base):
    __tablename__ = "feedback"
    __table_args__ = (CheckConstraint("char_length(comment) <= 1000"),)
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    message_id: Mapped[UUID] = mapped_column(
        ForeignKey("application.messages.id", ondelete="CASCADE"), unique=True
    )
    positive: Mapped[bool]
    comment: Mapped[str] = mapped_column(String(1000), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
