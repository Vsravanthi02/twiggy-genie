"""Process-wide Genie services, built once per application and kept on `app.state.genie`.

If Genie is not configured (no key, disabled, or an invalid Genie setting) the runtime reports itself unavailable and the chat
endpoint answers 503; nothing else in the application is affected and the app still starts.
"""
import asyncio
import logging
import sys
from collections.abc import Callable

from sqlalchemy.orm import sessionmaker

from app.agent.conversation_repo import ConversationRepo
from app.agent.conversation import ConversationStore
from app.agent.errors import GenieUnavailable
from app.agent.llm_client import GeminiLlmClient, GovernedLlm, LlmClient
from app.agent.rate_limiter import LlmRateLimiter
from app.agent.tool_executor import McpConnection
from app.agent.tool_registry import Registry, build_registry
from app.config import GenieSettings, get_gemini_api_key, get_genie_settings

logger = logging.getLogger("twiggy.agent")


def configure_logging(level: str) -> None:
    """Genie logs through its own logger and handler. FastMCP calls logging.basicConfig (root level WARNING), which would otherwise hide
    these lines; propagate=False also keeps them out of whatever the root logger is set to. Only ids, counts and latencies are logged:
    never message text, tokens, keys or Authorization headers."""
    logger.setLevel(level)
    logger.propagate = False
    if not any(getattr(h, "_twiggy", False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        handler._twiggy = True  # type: ignore[attr-defined]
        logger.addHandler(handler)


class GenieRuntime:
    def __init__(self, app, settings: GenieSettings | None, *, session_factory: Callable[[], sessionmaker], llm: LlmClient | None = None,
                 limiter: LlmRateLimiter | None = None, config_error: str | None = None, sleep=asyncio.sleep):
        self.app, self.settings, self.config_error = app, settings, config_error
        self.get_session_factory = session_factory
        self._llm = llm
        self._governed: GovernedLlm | None = None
        self._registry: Registry | None = None
        self._registry_lock = asyncio.Lock()
        self._user_locks: dict[int, asyncio.Lock] = {}
        self._sleep = sleep
        self._tasks: set[asyncio.Task] = set()
        self.store: ConversationStore | None = None
        self.repo: ConversationRepo | None = None
        self.limiter: LlmRateLimiter | None = limiter
        if settings is not None:
            configure_logging(settings.log_level)
            self.repo = ConversationRepo(session_factory)
            self.store = ConversationStore(ttl_seconds=settings.conversation_ttl_minutes * 60, max_total=settings.max_conversations,
                                           max_per_user=settings.max_conversations_per_user, repo=self.repo, stored_cap=settings.max_stored_conversations_per_user,
                                           restore_messages=settings.max_history_messages * 2)
            self.limiter = limiter or LlmRateLimiter(
                requests_per_minute=settings.requests_per_minute, daily_budget=settings.daily_request_budget,
                input_tokens_per_minute=settings.input_tokens_per_minute, max_wait_seconds=settings.max_queue_wait_seconds)

    @classmethod
    def from_environment(cls, app, session_factory: Callable[[], sessionmaker]) -> "GenieRuntime":
        try:
            return cls(app, get_genie_settings(), session_factory=session_factory)
        except RuntimeError as exc:  # an invalid Genie setting disables Genie only; the message names the setting, never a value
            logging.getLogger("twiggy.agent").error("Genie disabled by invalid configuration: %s", exc)
            return cls(app, None, session_factory=session_factory, config_error=str(exc))

    def set_llm(self, llm: LlmClient | None) -> None:
        """Inject a model client (tests use a scripted fake). The shared rate limiter still applies."""
        self._llm = llm
        self._governed = None

    # ---- availability ------------------------------------------------------------------------------------------------
    @property
    def available(self) -> bool:
        s = self.settings
        return s is not None and s.enabled and (self._llm is not None or s.api_key_present)

    def unavailable_reason(self) -> str | None:
        if self.settings is None:
            return "invalid_configuration"
        if not self.settings.enabled:
            return "disabled"
        if self._llm is None and not self.settings.api_key_present:
            return "no_api_key"
        return None

    def public_status(self) -> dict:
        s = self.settings
        return {"available": self.available, "reason": self.unavailable_reason(), "model": self.model_name()}

    def model_name(self) -> str | None:
        """The model that actually answers (an injected client's own name, else the configured Gemini model)."""
        if self._llm is not None:
            return getattr(self._llm, "model", None)
        return self.settings.model if self.settings else None

    # ---- collaborators -----------------------------------------------------------------------------------------------
    def llm(self) -> GovernedLlm:
        if not self.available:
            raise GenieUnavailable()
        if self._governed is None:
            client = self._llm or GeminiLlmClient(get_gemini_api_key(), self.settings.model)
            self._governed = GovernedLlm(client, self.limiter, sleep=self._sleep)
        return self._governed

    async def registry(self, mcp: McpConnection) -> Registry:
        """Discover the MCP tools once per process (their schemas are static) and refuse to run if they are not exactly the expected eight."""
        if self._registry is None:
            async with self._registry_lock:
                if self._registry is None:
                    self._registry = build_registry(await mcp.list_tools())
        return self._registry

    def user_lock(self, user_id: int) -> asyncio.Lock:
        """Serialises one user's cart changes, previews, placements and cancellations across all of their conversations in this process.
        (The database's own locks remain the real authority; this just avoids pointless interleaving.)"""
        if len(self._user_locks) > 5000:
            self._user_locks = {k: v for k, v in self._user_locks.items() if v.locked()}
        return self._user_locks.setdefault(user_id, asyncio.Lock())

    # ---- running turns ----------------------------------------------------------------------------------------------
    def spawn(self, coro) -> asyncio.Task:
        """Run a turn as its own task, independent of the HTTP response, and keep a reference so it is not garbage collected."""
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def shutdown(self, grace_seconds: float = 10.0) -> None:
        """Application shutdown: give running turns a moment to finish (a checkout must not be cut in half), then cancel the rest."""
        tasks = list(self._tasks)
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=grace_seconds)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
