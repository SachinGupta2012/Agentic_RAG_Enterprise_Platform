"""Initial application history. Frozen DDL, independent of runtime model changes."""

from alembic import op
from app.core.config import get_settings

revision = "0001_application_history"
down_revision = None
branch_labels = None
depends_on = None

DDL = [
    "\nCREATE TABLE application.conversations (\n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tnext_sequence INTEGER NOT NULL, \n\tPRIMARY KEY (id)\n)\n\n",
    "CREATE INDEX ix_application_conversations_expires_at ON application.conversations (expires_at)",
    "\nCREATE TABLE application.messages (\n\tid UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tsequence INTEGER NOT NULL, \n\trole VARCHAR(16) NOT NULL, \n\tcontent TEXT NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (conversation_id, sequence), \n\tCHECK (role IN ('user', 'assistant')), \n\tFOREIGN KEY(conversation_id) REFERENCES application.conversations (id) ON DELETE CASCADE\n)\n\n",
    "CREATE INDEX ix_application_messages_conversation_id ON application.messages (conversation_id)",
    "\nCREATE TABLE application.citations (\n\tid UUID NOT NULL, \n\tmessage_id UUID NOT NULL, \n\tordinal INTEGER NOT NULL, \n\tsource_id VARCHAR(128) NOT NULL, \n\tsnapshot JSONB NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (message_id, ordinal), \n\tFOREIGN KEY(message_id) REFERENCES application.messages (id) ON DELETE CASCADE\n)\n\n",
    "CREATE INDEX ix_application_citations_message_id ON application.citations (message_id)",
    "\nCREATE TABLE application.feedback (\n\tid UUID NOT NULL, \n\tmessage_id UUID NOT NULL, \n\tpositive BOOLEAN NOT NULL, \n\tcomment VARCHAR(1000) NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (id), \n\tCHECK (char_length(comment) <= 1000), \n\tUNIQUE (message_id), \n\tFOREIGN KEY(message_id) REFERENCES application.messages (id) ON DELETE CASCADE\n)\n\n",
    "\nCREATE TABLE application.workflow_runs (\n\tid UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tinput_message_id UUID NOT NULL, \n\toutput_message_id UUID, \n\tidempotency_key VARCHAR(128) NOT NULL, \n\trequest_hash VARCHAR(64) NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tlease_expires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\thttp_status INTEGER, \n\tresult JSONB, \n\tPRIMARY KEY (id), \n\tUNIQUE (conversation_id, idempotency_key), \n\tCHECK (status IN ('running', 'completed', 'failed', 'interrupted')), \n\tFOREIGN KEY(conversation_id) REFERENCES application.conversations (id) ON DELETE CASCADE, \n\tUNIQUE (input_message_id), \n\tFOREIGN KEY(input_message_id) REFERENCES application.messages (id) ON DELETE CASCADE, \n\tUNIQUE (output_message_id), \n\tFOREIGN KEY(output_message_id) REFERENCES application.messages (id) ON DELETE CASCADE\n)\n\n",
    "CREATE INDEX ix_application_workflow_runs_lease_expires_at ON application.workflow_runs (lease_expires_at)",
    "CREATE INDEX ix_application_workflow_runs_conversation_id ON application.workflow_runs (conversation_id)",
]


def upgrade() -> None:
    schema = get_settings().database_schema
    for statement in DDL:
        op.execute(statement.replace("application.", f'"{schema}".'))


def downgrade() -> None:
    schema = get_settings().database_schema
    for name in ("citations", "feedback", "workflow_runs", "messages", "conversations"):
        op.execute(f'DROP TABLE "{schema}"."{name}"')
