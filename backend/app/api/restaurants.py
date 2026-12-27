"""Restaurant search and menu routes. Thin: authenticate, pass parameters to the shared services, return typed results.

All filters are validated by the services (INVALID_FILTER -> 422), so REST and the future MCP tools behave alike.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.dish import MenuResponse
from app.schemas.restaurant import RestaurantSearchResponse
from app.services.errors import CommerceError, ErrorCode
from app.services import menu_service, restaurant_service

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])


@router.get("", response_model=RestaurantSearchResponse)
def search_restaurants(
    q: str | None = Query(None, description="Words that must appear in the restaurant name"),
    dish: str | None = Query(None, description="Words that must appear in a dish name"),
    city: str | None = Query(None, description="Browse another city (results are not orderable). Default: your city"),
    cuisine: str | None = None,
    min_rating: float | None = Query(None, description="Minimum RESTAURANT rating, 0-5"),
    max_dish_price: str | None = Query(None, description="Maximum price in rupees of a single eligible dish"),
    max_price_band: int | None = Query(None, description="Maximum restaurant price band, 1-4 (not a rupee amount)"),
    diet: str | None = Query(None, description="Narrows your stored diet; can never broaden it"),
    exclude_allergens: list[str] | None = Query(None, description="Added to your stored allergens"),
    max_eta_minutes: int | None = None,
    include_closed: bool = False,
    sort: str = "rating",
    limit: int | None = None,
    offset: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RestaurantSearchResponse:
    return restaurant_service.search_restaurants(
        db, user.id, q=q, dish=dish, city=city, cuisine=cuisine, min_rating=min_rating, max_dish_price=max_dish_price,
        max_price_band=max_price_band, diet=diet, exclude_allergens=exclude_allergens, max_eta_minutes=max_eta_minutes,
        include_closed=include_closed, sort=sort, limit=limit, offset=offset,
    )


@router.get("/dish-status")
def dish_status(
    ids: str = Query(..., max_length=1000, description="Comma-separated dish ids (at most 40)"),
    exclude_allergens: list[str] | None = Query(None, description="Added to your stored allergens"),
    conversation_id: str | None = Query(None, min_length=1, max_length=64, description="Your own Genie conversation: its stated allergies and diet are applied too"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Can these dishes be ordered now, under today's profile? For the cards of a saved chat, which are shown exactly as they were; never authoritative for checkout."""
    parsed = list(dict.fromkeys(s.strip() for s in ids.split(",") if s.strip()))
    if not parsed or len(parsed) > menu_service.MAX_STATUS_IDS:
        raise CommerceError(ErrorCode.INVALID_FILTER, f"Give between 1 and {menu_service.MAX_STATUS_IDS} dish ids.")
    return {"dishes": menu_service.dish_status(db, user.id, parsed, exclude_allergens, conversation_id)}


@router.get("/{restaurant_id}/menu", response_model=MenuResponse)
def get_menu(
    restaurant_id: str,
    q: str | None = None,
    max_price: str | None = Query(None, description="Maximum dish price in rupees"),
    min_rating: float | None = Query(None, description="Minimum DISH rating, 0-5"),
    min_spice: int | None = None,
    max_spice: int | None = None,
    diet: str | None = Query(None, description="Narrows your stored diet; can never broaden it"),
    jain_only: bool = False,
    exclude_allergens: list[str] | None = Query(None),
    include_incompatible: bool = Query(False, description="Browse dishes you cannot order; each is marked with a reason"),
    sort: str = "name",
    limit: int | None = None,
    offset: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MenuResponse:
    return menu_service.get_menu(
        db, user.id, restaurant_id, q=q, max_price=max_price, min_rating=min_rating, min_spice=min_spice,
        max_spice=max_spice, diet=diet, jain_only=jain_only, exclude_allergens=exclude_allergens,
        include_incompatible=include_incompatible, sort=sort, limit=limit, offset=offset,
    )