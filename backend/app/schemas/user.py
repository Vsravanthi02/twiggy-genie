"""Shared field types plus the user profile request/response schemas.

Every field type runs the same validators from app.services.profile_validation / allergen_service, so
registration, profile updates and evaluation users can never disagree about what is valid.
"""
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict

from app.services.allergen_service import normalize_allergens
from app.services.profile_validation import (
    normalize_address,
    normalize_city_text,
    normalize_diet,
    normalize_email,
    parse_budget,
    parse_lat,
    parse_lng,
)

Email = Annotated[str, BeforeValidator(normalize_email)]
Diet = Annotated[str, BeforeValidator(normalize_diet)]
CityText = Annotated[str, BeforeValidator(normalize_city_text)]
Address = Annotated[str, BeforeValidator(normalize_address)]
Allergens = Annotated[list[str], BeforeValidator(normalize_allergens)]
Budget = Annotated[Decimal, BeforeValidator(parse_budget)]
Latitude = Annotated[float, BeforeValidator(parse_lat)]
Longitude = Annotated[float, BeforeValidator(parse_lng)]


class UserResponse(BaseModel):
    """Safe public view of a user. Never includes password_hash or internal flags."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    city: str | None
    delivery_address: str | None
    diet: str
    allergens: list[str]
    default_budget: Decimal | None  # serialised as a string, e.g. "500.00"
    lat: float | None
    lng: float | None


class ProfileUpdateRequest(BaseModel):
    """Partial update. Omitted fields are untouched; an explicit null is only legal where documented.

    Unknown or protected fields (id, email, password_hash, is_eval, created_at, ...) are rejected, not ignored.
    """

    model_config = ConfigDict(extra="forbid")

    delivery_address: Address | None = None
    city: CityText | None = None
    lat: Latitude | None = None
    lng: Longitude | None = None
    diet: Diet | None = None
    allergens: Allergens | None = None
    default_budget: Budget | None = None
