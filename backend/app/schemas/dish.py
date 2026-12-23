"""Menu schemas."""
from decimal import Decimal

from pydantic import BaseModel

from app.schemas.restaurant import Eta


class UnavailableReason(BaseModel):
    code: str  # DIET_VIOLATION, ALLERGEN_VIOLATION, RESTAURANT_CLOSED or CITY_MISMATCH
    message: str
    conflicting_allergens: list[str] = []


class MenuItem(BaseModel):
    dish_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: Decimal
    prep_minutes: int
    rating: float
    orderable: bool
    unavailable_reason: UnavailableReason | None = None


class MenuRestaurant(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    orderable: bool
    ordering_note: str | None = None


class MenuResponse(BaseModel):
    restaurant: MenuRestaurant
    items: list[MenuItem]
    total: int
    limit: int
    offset: int
    diet: str
    allergens: list[str]
    eta_travel: Eta  # travel part for this restaurant; per-dish ETA = this travel + the dish's prep_minutes