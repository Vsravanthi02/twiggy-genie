"""Application settings read from the environment (and the root .env file for local development)."""
import math
import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(REPO_ROOT / ".env")

JWT_ALGORITHM = "HS256"  # fixed: never read from the environment, so it can't be downgraded
MIN_JWT_SECRET_BYTES = 32


def get_database_url() -> str:
    """Return DATABASE_URL, normalised so SQLAlchemy uses the psycopg 3 driver for PostgreSQL."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def get_confirmation_ttl_minutes() -> int:
    """Lifetime of an order-preview confirmation. Default 10 minutes; override with CONFIRMATION_TTL_MINUTES.

    Only the setting exists so far; generation and expiry checks arrive with the checkout service.
    """
    return _positive_int("CONFIRMATION_TTL_MINUTES", 10)


# ---- authentication settings -------------------------------------------------------------------
def get_jwt_secret() -> str:
    """Return the JWT signing secret, or raise. There is deliberately no fallback value.

    Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"
    The error messages never include the secret itself.
    """
    secret = os.environ.get("JWT_SECRET_KEY", "").strip()
    if not secret:
        raise RuntimeError("JWT_SECRET_KEY is not set. Generate a random value and put it in .env.")
    if len(secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES or len(set(secret)) < 10:
        raise RuntimeError(
            f"JWT_SECRET_KEY is too weak: use at least {MIN_JWT_SECRET_BYTES} bytes of random data "
            "(for example secrets.token_urlsafe(48))."
        )
    return secret


def get_jwt_algorithm() -> str:
    """Only HS256 is supported. A different JWT_ALGORITHM in the environment is a configuration error."""
    configured = os.environ.get("JWT_ALGORITHM", JWT_ALGORITHM).strip()
    if configured != JWT_ALGORITHM:
        raise RuntimeError(f"Unsupported JWT_ALGORITHM; only {JWT_ALGORITHM} is allowed.")
    return JWT_ALGORITHM


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number of minutes.") from None
    if value <= 0:
        raise RuntimeError(f"{name} must be greater than zero.")
    return value


def get_access_token_expire_minutes() -> int:
    return _positive_int("ACCESS_TOKEN_EXPIRE_MINUTES", 1440)


def get_eval_token_expire_minutes() -> int:
    """Evaluation token lifetime. The competition spec states none, so it is configurable (default 24h)."""
    return _positive_int("EVAL_TOKEN_EXPIRE_MINUTES", 1440)


def get_jwt_issuer() -> str:
    return os.environ.get("JWT_ISSUER", "").strip() or "twiggy-genie"


def get_jwt_audience() -> str:
    return os.environ.get("JWT_AUDIENCE", "").strip() or "twiggy-genie-api"


def validate_auth_config() -> None:
    """Fail fast (at application startup) if any authentication setting is missing or invalid."""
    get_jwt_secret()
    get_jwt_algorithm()
    get_access_token_expire_minutes()
    get_eval_token_expire_minutes()
    get_cors_allowed_origins()  # a bad value stops startup instead of silently opening or closing browser access


# ---- commerce and simulator settings ------------------------------------------------------------------
def _positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a number.") from None
    if not math.isfinite(value) or value <= 0:
        raise RuntimeError(f"{name} must be greater than zero.")
    return value


def get_delivery_speed_kmh() -> float:
    """Average delivery speed used for travel-time estimates. A simulation assumption, not a measured value."""
    return _positive_float("DELIVERY_SPEED_KMH", 20.0)


def get_max_cart_item_quantity() -> int:
    """Per-dish quantity cap (abuse guard). The competition's ten-biryani order fits comfortably."""
    return _positive_int("MAX_CART_ITEM_QUANTITY", 50)


def get_simulator_enabled() -> bool:
    return os.environ.get("SIMULATOR_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def get_simulator_poll_interval_seconds() -> float:
    return _positive_float("SIMULATOR_POLL_INTERVAL_SECONDS", 2.0)


def get_simulator_idle_recovery_seconds() -> float:
    """While no order is active the simulator does not poll; this long sleep is only a safety net against a missed wake-up.

    Keep it well above Neon's compute auto-suspend delay (about 5 minutes) or it would keep the database awake. Default 30 minutes.
    """
    return _positive_float("SIMULATOR_IDLE_RECOVERY_SECONDS", 1800.0)


def get_simulator_step_seconds() -> dict[str, float]:
    """Seconds an order stays in each status before the simulator advances it (accelerated demo timings)."""
    return {
        "PLACED": _positive_float("SIMULATOR_PLACED_SECONDS", 5.0),
        "ACCEPTED": _positive_float("SIMULATOR_ACCEPTED_SECONDS", 10.0),
        "PREPARING": _positive_float("SIMULATOR_PREPARING_SECONDS", 20.0),
        "OUT_FOR_DELIVERY": _positive_float("SIMULATOR_OUT_FOR_DELIVERY_SECONDS", 20.0),
    }


def get_high_value_threshold() -> Decimal:
    """Orders strictly ABOVE this many rupees need an extra approval step. The competition value is 2000.

    Read only from the server's environment (never from a request, a model or a client). The default is the competition
    value; a test asserts it. A different value is a deliberate deployment decision, validated here.
    """
    raw = os.environ.get("HIGH_VALUE_THRESHOLD_INR", "").strip() or "2000"
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise RuntimeError("HIGH_VALUE_THRESHOLD_INR must be a number.") from None
    if not value.is_finite() or value <= 0 or value > Decimal("99999999.99"):
        raise RuntimeError("HIGH_VALUE_THRESHOLD_INR must be a positive amount.")
    return value.quantize(Decimal("0.01"))

# ---- MCP transport security (Phase 5) ------------------------------------------------------------------------
_LOCAL_MCP_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
_LOCAL_MCP_ORIGINS = ("http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*")


def _csv_setting(name: str) -> list[str]:
    values = [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]
    for value in values:
        if "*" in value.replace(":*", "") or any(c.isspace() for c in value) or "/" in value.replace("://", ""):
            raise RuntimeError(f"{name} entries must be exact host[:port] or origin values; wildcards and paths are not allowed.")
    return values


def get_mcp_allowed_hosts() -> list[str]:
    """Host header values the /mcp endpoint accepts (DNS-rebinding protection stays ON).

    Always includes loopback with any port. Add the deployed public host (no scheme, with a port only if it is not the
    standard 80/443), e.g. MCP_ALLOWED_HOSTS=twiggy-genie.onrender.com. A bare "*" is rejected: it would disable the check.
    """
    hosts = _csv_setting("MCP_ALLOWED_HOSTS")
    if any("://" in h for h in hosts):
        raise RuntimeError("MCP_ALLOWED_HOSTS entries are hosts, not URLs (no https://).")
    return [*_LOCAL_MCP_HOSTS, *hosts]


def get_mcp_allowed_origins() -> list[str]:
    """Browser Origin values the /mcp endpoint accepts. Requests with no Origin header (non-browser clients) are unaffected."""
    origins = _csv_setting("MCP_ALLOWED_ORIGINS")
    if any(not o.startswith(("http://", "https://")) for o in origins):
        raise RuntimeError("MCP_ALLOWED_ORIGINS entries must be full origins such as https://app.example.com.")
    return [*_LOCAL_MCP_ORIGINS, *origins]


# ---- Browser CORS (Phase 10.1B) -------------------------------------------------------------------------------
_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?$|^https?://\[[0-9A-Fa-f:]+\](:[0-9]{1,5})?$")


def get_cors_allowed_origins() -> list[str]:
    """Origins of browser apps allowed to call the REST/chat API cross-origin (e.g. the Vercel frontend).

    CORS_ALLOWED_ORIGINS=https://twiggy-genie.vercel.app,https://twiggy-genie-git-main-me.vercel.app
    Exact origins only: scheme + host (+ port), no path, no trailing slash, no wildcard. Empty (the default) means no
    cross-origin browser access at all, which is what local development needs (Vite proxies /api, so the browser stays same-origin).
    This is separate from MCP_ALLOWED_ORIGINS, which guards /mcp only.
    """
    origins = [v.strip() for v in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if v.strip()]
    for origin in origins:
        if "*" in origin:
            raise RuntimeError("CORS_ALLOWED_ORIGINS must list exact origins; wildcards are not allowed.")
        if not _ORIGIN_RE.fullmatch(origin):
            raise RuntimeError("CORS_ALLOWED_ORIGINS entries must be origins such as https://app.example.com (scheme and host, no path or trailing slash).")
    return list(dict.fromkeys(origins))


# ---- Genie agent settings (Phase 6) --------------------------------------------------------------------------
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"  # exact API id, verified against the live model list (display name "Gemini 3.5 Flash Lite")


def _bounded_int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be a whole number.") from None
    if not low <= value <= high:
        raise RuntimeError(f"{name} must be between {low} and {high}.")
    return value


def _bool_setting(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise RuntimeError(f"{name} must be true or false.")


def get_gemini_api_key() -> str:
    """The Gemini key, or "" when absent. It is only ever read here; never log or return it to a client."""
    return os.environ.get("GEMINI_API_KEY", "").strip()


def get_gemini_model() -> str:
    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,80}", model):
        raise RuntimeError("GEMINI_MODEL must be a plain model id such as gemini-3.5-flash-lite (no 'models/' prefix).")
    return model


@dataclass(frozen=True)
class GenieSettings:
    enabled: bool
    api_key_present: bool
    model: str
    max_llm_calls_per_turn: int
    max_tool_calls_per_turn: int
    max_input_chars: int
    max_history_messages: int
    llm_timeout_seconds: int
    turn_timeout_seconds: int
    requests_per_minute: int
    daily_request_budget: int
    input_tokens_per_minute: int
    max_output_tokens: int
    conversation_ttl_minutes: int
    max_conversations: int
    max_conversations_per_user: int
    max_stored_conversations_per_user: int
    max_queue_wait_seconds: int
    log_level: str

    @property
    def available(self) -> bool:
        return self.enabled and self.api_key_present


def get_genie_settings() -> GenieSettings:
    """Validated Genie settings. Raises RuntimeError (naming only the setting) for a bad value; a missing key is NOT an error."""
    level = os.environ.get("GENIE_LOG_LEVEL", "INFO").strip().upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise RuntimeError("GENIE_LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR.")
    return GenieSettings(
        enabled=_bool_setting("GENIE_ENABLED", True),
        api_key_present=bool(get_gemini_api_key()),
        model=get_gemini_model(),
        max_llm_calls_per_turn=_bounded_int("GENIE_MAX_LLM_CALLS_PER_TURN", 8, 1, 20),
        max_tool_calls_per_turn=_bounded_int("GENIE_MAX_TOOL_CALLS_PER_TURN", 12, 1, 40),
        max_input_chars=_bounded_int("GENIE_MAX_INPUT_CHARS", 4000, 50, 20000),
        max_history_messages=_bounded_int("GENIE_MAX_HISTORY_MESSAGES", 30, 4, 200),
        llm_timeout_seconds=_bounded_int("GENIE_LLM_TIMEOUT_SECONDS", 45, 5, 300),
        turn_timeout_seconds=_bounded_int("GENIE_TURN_TIMEOUT_SECONDS", 120, 10, 900),
        requests_per_minute=_bounded_int("GENIE_REQUESTS_PER_MINUTE", 12, 1, 1000),
        daily_request_budget=_bounded_int("GENIE_DAILY_REQUEST_BUDGET", 400, 1, 100000),
        input_tokens_per_minute=_bounded_int("GENIE_INPUT_TOKENS_PER_MINUTE", 200000, 1000, 10000000),
        max_output_tokens=_bounded_int("GENIE_MAX_OUTPUT_TOKENS", 1024, 64, 8192),
        conversation_ttl_minutes=_bounded_int("GENIE_CONVERSATION_TTL_MINUTES", 60, 1, 1440),
        max_conversations=_bounded_int("GENIE_MAX_CONVERSATIONS", 500, 1, 100000),
        max_conversations_per_user=_bounded_int("GENIE_MAX_CONVERSATIONS_PER_USER", 5, 1, 100),
        max_stored_conversations_per_user=_bounded_int("GENIE_MAX_STORED_CONVERSATIONS_PER_USER", 100, 1, 1000),
        max_queue_wait_seconds=_bounded_int("GENIE_MAX_QUEUE_WAIT_SECONDS", 45, 1, 120),
        log_level=level,
    )
