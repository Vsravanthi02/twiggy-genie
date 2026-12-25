"""Restaurant search result schemas. Descriptions are deliberately NOT included: restaurant text is untrusted data."""
from decimal import Decimal

from pydantic import BaseModel


class Eta(BaseModel):
    """Delivery estimate. Distance is straight-line (Haversine), not road distance."""

    distance_km: float
    preparation_minutes: int
    travel_minutes: int
    eta_minutes: int  # preparation + travel
    location_source: str  # "user_coordinates" or "city_centroid_estimate"
    is_estimate: bool  # True when the user's exact location is unknown (city centroid used)


class DishSummary(BaseModel):
    dish_id: str
    name: str
    price: Decimal
    veg_type: str
    spice_level: int
    prep_minutes: int
    rating: float


class RestaurantResult(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int  # 1-4 restaurant tier; unrelated to any dish's price in rupees
    is_open: bool
    open_hours: str  # informational only; ordering availability is is_open
    orderable: bool  # open AND in the user's delivery city
    eta: Eta  # for the fastest eligible matching dish
    eligible_dish_count: int
    min_eligible_price: Decimal
    matching_dishes: list[DishSummary]


class SearchApplied(BaseModel):
    """The restrictions that were actually applied (stored profile combined with request filters)."""

    city: str
    diet: str
    request_diet: str | None
    allergens: list[str]
    include_closed: bool
    # Additive fields: the cuisine a category word in `dish` was understood as (for example "dessert" -> "Desserts"), and the cuisines that exist in the data.
    dish_category: str | None = None
    available_cuisines: list[str] = []


class RestaurantSearchResponse(BaseModel):
    results: list[RestaurantResult]
    total: int
    limit: int
    offset: int
    applied: SearchApplied