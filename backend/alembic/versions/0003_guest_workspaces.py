"""Isolate browser history and share guest admission counters across workers."""

import sqlalchemy as sa

from alembic import op
from app.core.config import get_settings

revision = "0003_guest_workspaces"
down_revision = "0002_conversation_stream"
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = get_settings().database_schema
    op.add_column(
        "conversations",
        sa.Column("workspace", sa.String(64), nullable=False, server_default=""),
        schema=schema,
    )
    op.create_index("ix_conversations_workspace", "conversations", ["workspace"], schema=schema)
    op.create_table(
        "guest_budgets",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("resets_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        schema=schema,
    )
    op.create_index("ix_guest_budgets_resets_at", "guest_budgets", ["resets_at"], schema=schema)


def downgrade() -> None:
    schema = get_settings().database_schema
    # Refuse a downgrade that would expose guest-owned rows as legacy history.
    op.execute(
        sa.text(f"""DO $$ BEGIN IF EXISTS (
        SELECT 1 FROM "{schema}".conversations WHERE workspace <> ''
    ) THEN RAISE EXCEPTION 'Cannot remove workspace isolation while guest conversations exist';
    END IF; END $$""")
    )
    op.drop_table("guest_budgets", schema=schema)
    op.drop_column("conversations", "workspace", schema=schema)
