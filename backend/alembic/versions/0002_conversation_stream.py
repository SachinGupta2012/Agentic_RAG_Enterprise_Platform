"""Titles and bounded, replayable workflow metadata."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op
from app.core.config import get_settings

revision = "0002_conversation_stream"
down_revision = "0001_application_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = get_settings().database_schema
    op.add_column("conversations", sa.Column("title", sa.String(100)), schema=schema)
    op.add_column("workflow_runs", sa.Column("stream", JSONB()), schema=schema)


def downgrade() -> None:
    schema = get_settings().database_schema
    op.drop_column("workflow_runs", "stream", schema=schema)
    op.drop_column("conversations", "title", schema=schema)
