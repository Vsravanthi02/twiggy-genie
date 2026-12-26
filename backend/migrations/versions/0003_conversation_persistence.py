"""durable Genie conversations: conversations and conversation_messages

Revision ID: 0003
Revises: 0002

Additive only: two new tables. Nothing in the existing eight tables is altered, no data is read or rewritten, and the downgrade drops only these
two tables (which discards saved chat history). Works on PostgreSQL and SQLite.
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(120), nullable=False, server_default="New conversation"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("turn_counter", sa.Integer, nullable=False, server_default="0"),
        sa.Column("explicit_budget", sa.Numeric(10, 2), nullable=True),
        sa.Column("session_allergens", sa.JSON, nullable=False),
        sa.Column("request_diet", sa.String(16), nullable=True),
        sa.Column("context", sa.JSON, nullable=False),
        sa.Column("last_state", sa.String(40), nullable=False, server_default="SHOPPING"),
        sa.CheckConstraint("turn_counter >= 0", name="ck_conversations_turn_counter"),
        sa.CheckConstraint("explicit_budget IS NULL OR explicit_budget > 0", name="ck_conversations_explicit_budget"),
    )
    op.create_index("ix_conversations_user_updated", "conversations", ["user_id", "updated_at"])
    op.create_table(
        "conversation_messages",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("conversation_id", sa.String(64), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False, server_default="message"),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("turn_id", sa.String(16), nullable=False),
        sa.Column("client_message_id", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="done"),
        sa.Column("tool_trace", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("conversation_id", "seq", name="uq_conversation_messages_seq"),
        sa.UniqueConstraint("conversation_id", "client_message_id", name="uq_conversation_messages_client_id"),
        sa.CheckConstraint("seq >= 1", name="ck_conversation_messages_seq"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_conversation_messages_role"),
        sa.CheckConstraint("kind IN ('message', 'approval')", name="ck_conversation_messages_kind"),
        sa.CheckConstraint("status IN ('pending', 'done', 'failed', 'interrupted')", name="ck_conversation_messages_status"),
    )
    op.create_index("ix_conversation_messages_client_id", "conversation_messages", ["client_message_id"])


def downgrade() -> None:
    op.drop_index("ix_conversation_messages_client_id", table_name="conversation_messages")
    op.drop_table("conversation_messages")
    op.drop_index("ix_conversations_user_updated", table_name="conversations")
    op.drop_table("conversations")
