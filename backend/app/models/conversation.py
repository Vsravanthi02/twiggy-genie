"""Durable Genie conversations: metadata and an ordered message log. The database is the source of truth for chat HISTORY and for the restrictions
the user stated in a conversation; an in-process cache may speed things up but nothing correct depends on it surviving a restart.

What is deliberately NOT stored: bearer tokens, API keys, confirmation or approval ids (an approval is never restored as actionable; see the agent's
restore logic), and the provider's native model messages (they can carry provider-internal metadata and are rebuilt, bounded, from the plain
text and compact tool digests below).
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

MESSAGE_ROLES = ("user", "assistant")
MESSAGE_KINDS = ("message", "approval")
MESSAGE_STATUSES = ("pending", "done", "failed", "interrupted")


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("turn_counter >= 0", name="ck_conversations_turn_counter"),
        CheckConstraint("explicit_budget IS NULL OR explicit_budget > 0", name="ck_conversations_explicit_budget"),
        Index("ix_conversations_user_updated", "user_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # the same opaque "c_..." id the API already uses
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120), default="New conversation")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    turn_counter: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Restrictions the user stated IN this conversation (they stay effective after a restart; the stored profile is always re-read and wins).
    explicit_budget: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    session_allergens: Mapped[list] = mapped_column(JSON, default=list)
    request_diet: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Names and ids that tool results in this conversation returned (what the assistant may mention / which menus it may read); bounded lists.
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    # Informational only: the approval state when the conversation was last saved. Never used to authorise anything.
    last_state: Mapped[str] = mapped_column(String(40), default="SHOPPING", server_default="SHOPPING")

    messages: Mapped[list["ConversationMessage"]] = relationship(back_populates="conversation", cascade="all, delete-orphan", order_by="ConversationMessage.seq")


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_conversation_messages_seq"),
        # NULLs are allowed many times (assistant rows); a given client_message_id can start only ONE turn in a conversation.
        UniqueConstraint("conversation_id", "client_message_id", name="uq_conversation_messages_client_id"),
        CheckConstraint("seq >= 1", name="ck_conversation_messages_seq"),
        CheckConstraint("role IN ('user', 'assistant')", name="ck_conversation_messages_role"),
        CheckConstraint("kind IN ('message', 'approval')", name="ck_conversation_messages_kind"),
        CheckConstraint("status IN ('pending', 'done', 'failed', 'interrupted')", name="ck_conversation_messages_status"),
        Index("ix_conversation_messages_client_id", "client_message_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)  # 1, 2, 3 ...: the deterministic order
    role: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16), default="message", server_default="message")
    text: Mapped[str] = mapped_column(Text, default="")
    turn_id: Mapped[str] = mapped_column(String(16), default="")
    client_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # set on the USER row that starts a turn
    # pending: a turn is running / was running; done: finished; failed: finished with an error; interrupted: the process died mid-turn (set on restore).
    status: Mapped[str] = mapped_column(String(16), default="done", server_default="done")
    tool_trace: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)  # compact, display-safe trace + digests, on ASSISTANT rows
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversation: Mapped[Conversation] = relationship(back_populates="messages")
