"""Additive single-user conversation request contracts."""

from pydantic import BaseModel, ConfigDict, Field

from app.agents.state import OrchestrationRequest


class SubmitMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    request: OrchestrationRequest


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    positive: bool
    comment: str = Field(default="", max_length=1000)
