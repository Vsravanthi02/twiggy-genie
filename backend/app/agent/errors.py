"""Errors raised by the Genie agent. Every message is safe to show a client: no keys, tokens, stack traces or provider internals."""


class AgentError(Exception):
    code = "AGENT_ERROR"
    http_status = 500
    message = "Genie ran into a problem."

    def __init__(self, message: str | None = None, **details):
        super().__init__(message or self.message)
        self.message = message or self.message
        self.details = details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


class GenieUnavailable(AgentError):
    code = "GENIE_UNAVAILABLE"
    http_status = 503
    message = "The Genie assistant is not available right now. The rest of the app (search, cart, orders) still works."


class ConversationNotFound(AgentError):
    code = "CONVERSATION_NOT_FOUND"
    http_status = 404
    message = "No such conversation."  # identical for unknown ids and other users' ids


class ConversationBusy(AgentError):
    code = "CONVERSATION_BUSY"
    http_status = 409
    message = "Genie is still working on your previous message in this conversation."


class ApprovalMismatch(AgentError):
    code = "APPROVAL_MISMATCH"
    http_status = 409
    message = "That approval does not match the order Genie is waiting on."


class TooManyConversations(AgentError):
    code = "TOO_MANY_CONVERSATIONS"
    http_status = 429
    message = "Too many open conversations. Reuse or reset an existing one."


# ---- language-model provider failures (all retry/quota decisions are made from these types) -------------------
class LlmError(AgentError):
    code = "LLM_ERROR"
    http_status = 502
    message = "The language model could not answer right now."
    retryable = False


class ProviderRateLimited(LlmError):
    code = "LLM_RATE_LIMITED"
    http_status = 429
    message = "Genie is busy right now. Please try again in a moment."
    retryable = True

    def __init__(self, message: str | None = None, *, retry_after: float | None = None, daily: bool = False, **details):
        super().__init__(message, **details)
        self.retry_after = retry_after
        self.daily = daily


class QuotaExhausted(LlmError):
    code = "LLM_QUOTA_EXHAUSTED"
    http_status = 429
    message = "Genie has used up its free daily allowance for today. Search, cart and orders still work; please try Genie again later."


class LlmQueueFull(LlmError):
    code = "LLM_QUEUE_FULL"
    http_status = 429
    message = "Genie is handling too many requests right now. Please try again shortly."


class ProviderAuthError(LlmError):
    code = "LLM_AUTH_ERROR"
    http_status = 503
    message = "Genie is not configured correctly (the model credentials were rejected). The rest of the app still works."


class ModelUnavailable(LlmError):
    code = "LLM_MODEL_UNAVAILABLE"
    http_status = 503
    message = "The configured language model is not available. The rest of the app still works."


class ProviderTimeout(LlmError):
    code = "LLM_TIMEOUT"
    http_status = 504
    message = "The language model took too long to answer."
    retryable = True


class ProviderUnavailable(LlmError):
    code = "LLM_UNAVAILABLE"
    http_status = 502
    message = "The language model is temporarily unavailable."
    retryable = True


class InvalidModelOutput(LlmError):
    code = "LLM_INVALID_OUTPUT"
    http_status = 502
    message = "The language model returned something Genie could not use."
