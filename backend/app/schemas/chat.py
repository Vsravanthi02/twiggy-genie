"""Chat API contracts. Nothing here accepts a user id, a price, a confirmation id or a free-form "approved" flag."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ApprovalAction(BaseModel):
    """A user-initiated button press, bound to ONE specific server-generated pending approval (the opaque `approval_id`
    delivered in a `confirmation_required` or `high_value_confirmation_required` event). It is not a boolean the client can invent."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str = Field(min_length=8, max_length=64, pattern=r"^ap_[A-Za-z0-9_-]+$")
    decision: Literal["approve", "reject"]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str | None = Field(default=None, min_length=4, max_length=64, description="Omit or null to start a new conversation")
    message: str = Field(default="", max_length=20000, description="The user's message. May be empty only when `approval` is given")
    client_message_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
                                   description="Unique per user message. Re-sending the same id replays the earlier result instead of acting again")
    approval: ApprovalAction | None = None

    @model_validator(mode="after")
    def _message_or_approval(self):
        if "\x00" in self.message:
            raise ValueError("The message contains an invalid character.")
        if self.approval is None and not self.message.strip():
            raise ValueError("A message is required.")
        return self


class ChatStatus(BaseModel):
    available: bool
    reason: Literal["disabled", "no_api_key", "invalid_configuration"] | None
    model: str | None


class PendingView(BaseModel):
    approval_id: str
    stage: Literal["initial", "challenge"]
    total: str
    currency: str = "INR"
    expires_at: str
    high_value: bool


class TranscriptMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str
    turn_id: str
    ts: str


class ConversationView(BaseModel):
    conversation_id: str
    approval_state: str
    pending: PendingView | None
    explicit_budget_inr: str | None
    session_allergens: list[str]
    messages: list[TranscriptMessage]
