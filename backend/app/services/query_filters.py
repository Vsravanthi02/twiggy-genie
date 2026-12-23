"""Validation and SQL helpers for search/menu filters. Bad values raise CommerceError(INVALID_FILTER)."""
import math
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from app.services.allergen_service import AllergenError, normalize_allergens
from app.services.errors import CommerceError, ErrorCode
from app.services.profile_validation import normalize_diet

MAX_TEXT_LENGTH = 100
MAX_LIMIT = 100
DEFAULT_LIMIT = 20


def invalid(message: str, field: str) -> CommerceError:
    return CommerceError(ErrorCode.INVALID_FILTER, message, {"field": field})


def clean_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid(f"{field} must be text.", field)
    text = " ".join(value.split())
    if len(text) > MAX_TEXT_LENGTH:
        raise invalid(f"{field} is too long.", field)
    return text or None


def parse_rating(value: object, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise invalid(f"{field} must be a number between 0 and 5.", field)
    try:
        number = float(value)
    except ValueError:
        raise invalid(f"{field} must be a number between 0 and 5.", field) from None
    if not math.isfinite(number) or not 0 <= number <= 5:
        raise invalid(f"{field} must be a number between 0 and 5.", field)
    return number


def parse_price(value: object, field: str) -> Decimal | None:
    """A maximum price in rupees. Decimal only, never float arithmetic."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise invalid(f"{field} must be a positive amount.", field)
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        raise invalid(f"{field} must be a positive amount.", field) from None
    if not amount.is_finite() or amount <= 0 or amount > Decimal("99999999.99"):
        raise invalid(f"{field} must be a positive amount.", field)
    return amount


def parse_int(value: object, field: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid(f"{field} must be a whole number from {low} to {high}.", field)
    return value


def parse_diet_filter(value: object) -> str | None:
    if value is None:
        return None
    try:
        return normalize_diet(value)
    except ValueError as exc:
        raise invalid(str(exc), "diet") from None


def parse_allergen_filter(values: object) -> list[str]:
    if values is None:
        return []
    try:
        return normalize_allergens(values)
    except AllergenError as exc:
        raise invalid(str(exc), "exclude_allergens") from None


def parse_pagination(limit: object, offset: object) -> tuple[int, int]:
    limit = DEFAULT_LIMIT if limit is None else parse_int(limit, "limit", 1, MAX_LIMIT)
    offset = 0 if offset is None else parse_int(offset, "offset", 0, 1_000_000)
    return limit, offset


def parse_choice(value: object, field: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise invalid(f"{field} must be one of: {', '.join(choices)}.", field)
    return value


def name_contains_all(column, text: str | None):
    """SQL: every word of `text` appears (case-insensitively) in `column`. LIKE wildcards in input are escaped."""
    if not text:
        return None
    clauses = []
    for token in text.lower().split():
        escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append(func.lower(column).like(f"%{escaped}%", escape="\\"))
    return and_(*clauses)