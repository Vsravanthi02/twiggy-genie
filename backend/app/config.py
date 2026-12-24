"""Application settings read from the environment (and the root .env file for local development)."""
import math
import os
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
