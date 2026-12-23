"""Pure (database-free) validators for profile fields, shared by every schema that accepts them.

Each function either returns the normalised value or raises ValueError with a client-safe message.
Pydantic turns those into HTTP 422 responses. City validation needs the database and lives in user_service.
"""
import math
from decimal import Decimal, InvalidOperation

from email_validator import EmailNotValidError, validate_email

from app.models.user import DIETS

EVAL_EMAIL_DOMAIN = "eval.twiggy.invalid"  # reserved: .invalid never resolves; regular signup may not use it
MAX_EMAIL_LENGTH = 255  # users.email is varchar(255)
MAX_ADDRESS_LENGTH = 500
MAX_CITY_LENGTH = 64  # users.city is varchar(64)
MAX_BUDGET = Decimal("99999999.99")  # Numeric(10, 2)


def reject_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("A boolean is not a valid value here.")
    return value


def normalize_email(value: object) -> str:
    """Trim, lowercase and validate a regular (human) email address."""
    if not isinstance(value, str):
        raise ValueError("Email must be a string.")
    email = value.strip().lower()
    if len(email) > MAX_EMAIL_LENGTH:
        raise ValueError("Email is too long.")
    domain = email.rpartition("@")[2]
    if domain == EVAL_EMAIL_DOMAIN or domain.endswith("." + EVAL_EMAIL_DOMAIN):
        raise ValueError("This email domain is reserved.")
    try:
        return validate_email(email, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        raise ValueError("Enter a valid email address.") from None


def normalize_login_email(value: object) -> str:
    """Login only trims and lowercases; a malformed address simply fails authentication."""
    if not isinstance(value, str):
        raise ValueError("Email must be a string.")
    return value.strip().lower()[:MAX_EMAIL_LENGTH + 1]


def normalize_diet(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Diet must be a string.")
    diet = value.strip().lower()
    if diet not in DIETS:
        raise ValueError(f"Diet must be one of: {', '.join(DIETS)}.")
    return diet


def normalize_city_text(value: object) -> str:
    """Whitespace-normalise a city name. Whether it is a supported city is checked against the database."""
    if not isinstance(value, str):
        raise ValueError("City must be a string.")
    city = " ".join(value.split())
    if not city:
        raise ValueError("City must not be empty.")
    if len(city) > MAX_CITY_LENGTH:
        raise ValueError("City is too long.")
    return city


def normalize_address(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Delivery address must be a string.")
    address = value.strip()
    if not address:
        raise ValueError("Delivery address must not be empty.")
    if len(address) > MAX_ADDRESS_LENGTH:
        raise ValueError(f"Delivery address must be at most {MAX_ADDRESS_LENGTH} characters.")
    return address


def parse_coordinate(value: object, *, limit: float, name: str) -> float:
    reject_bool(value)
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.") from None
    if not math.isfinite(number) or not -limit <= number <= limit:
        raise ValueError(f"{name} must be between -{limit:g} and {limit:g}.")
    return number


def parse_lat(value: object) -> float:
    return parse_coordinate(value, limit=90, name="Latitude")


def parse_lng(value: object) -> float:
    return parse_coordinate(value, limit=180, name="Longitude")


def parse_budget(value: object) -> Decimal:
    """Parse money without floating-point arithmetic. Rejects NaN/inf, <= 0, > 2 decimals, > Numeric(10,2)."""
    reject_bool(value)
    if not isinstance(value, (int, float, str, Decimal)):
        raise ValueError("Budget must be a number.")
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError("Budget must be a number.") from None
    if not amount.is_finite():
        raise ValueError("Budget must be a finite number.")
    if amount <= 0:
        raise ValueError("Budget must be greater than zero.")
    if amount > MAX_BUDGET:  # checked first: quantize() can raise on enormous values
        raise ValueError("Budget is too large.")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Budget may have at most 2 decimal places.")
    return amount.quantize(Decimal("0.01"))
