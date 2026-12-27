"""Menu retrieval (shared by REST, the future MCP tool and the agent).

By default only dishes that satisfy the user's STORED diet and allergens are listed. With include_incompatible
the whole menu is returned for browsing, but every dish carries orderable and, when false, a structured reason.
Request filters only narrow (see restaurant_service). A closed restaurant can be browsed; its items are marked
RESTAURANT_CLOSED. Restaurant description text is never returned.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.guardrails import check_dish
from app.guardrails.dietary import check_diet
from app.models import Dish, Restaurant
from app.schemas.dish import MenuItem, MenuResponse, MenuRestaurant, UnavailableReason
from app.services import eta_service
from app.services.errors import CommerceError, ErrorCode
from app.services.query_filters import (
    clean_text, invalid, name_contains_all, parse_allergen_filter, parse_choice, parse_diet_filter, parse_int,
    parse_pagination, parse_price, parse_rating,
)
from app.services.restaurant_service import load_user

SORTS = ("name", "price", "rating", "prep")


def get_menu(
    db: Session,
    user_id: int,
    restaurant_id: str,
    *,
    q: str | None = None,
    max_price=None,
    min_rating: float | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    diet: str | None = None,
    jain_only: bool = False,
    exclude_allergens=None,
    include_incompatible: bool = False,
    sort: str = "name",
    limit: int | None = None,
    offset: int | None = None,
) -> MenuResponse:
    user = load_user(db, user_id)
    q = clean_text(q, "q")
    max_price = parse_price(max_price, "max_price")
    min_rating = parse_rating(min_rating, "min_rating")
    min_spice, max_spice = parse_int(min_spice, "min_spice", 0, 5), parse_int(max_spice, "max_spice", 0, 5)
    request_diet = parse_diet_filter(diet)
    for flag, name in ((jain_only, "jain_only"), (include_incompatible, "include_incompatible")):
        if not isinstance(flag, bool):
            raise invalid(f"{name} must be true or false.", name)
    allergens = sorted(set(user.allergens or []) | set(parse_allergen_filter(exclude_allergens)))
    sort = parse_choice(sort, "sort", SORTS)
    limit, offset = parse_pagination(limit, offset)

    restaurant = db.get(Restaurant, restaurant_id) if isinstance(restaurant_id, str) and restaurant_id else None
    if restaurant is None:
        raise CommerceError(ErrorCode.RESTAURANT_NOT_FOUND, "Restaurant not found.", {"restaurant_id": str(restaurant_id)[:32]})

    stmt = select(Dish).where(Dish.restaurant_id == restaurant.id)
    if max_price is not None:
        stmt = stmt.where(Dish.price <= max_price)
    if min_rating is not None:
        stmt = stmt.where(Dish.rating >= min_rating)
    if min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= min_spice)
    if max_spice is not None:
        stmt = stmt.where(Dish.spice_level <= max_spice)
    name_clause = name_contains_all(Dish.name, q)
    if name_clause is not None:
        stmt = stmt.where(name_clause)
    dishes = db.scalars(stmt.order_by(Dish.id)).all()

    narrowing = [d for d in (request_diet, "jain" if jain_only else None) if d]
    open_ok = bool(restaurant.is_open)
    city_ok = restaurant.city == user.city
    items: list[MenuItem] = []
    for d in dishes:
        if any(not check_diet(wanted, d.veg_type, d.jain_friendly).ok for wanted in narrowing):
            continue  # a narrowing diet filter is a hard filter on what is listed, never just a warning
        check = check_dish(user.diet, allergens, d)
        reason = check.reason()
        if check.ok:
            if not open_ok:
                reason = {"code": ErrorCode.RESTAURANT_CLOSED, "message": "This restaurant is currently closed.", "conflicting_allergens": []}
            elif not city_ok:
                reason = {"code": ErrorCode.CITY_MISMATCH, "message": "This restaurant is outside your delivery city.", "conflicting_allergens": []}
        elif not include_incompatible:
            continue
        items.append(MenuItem(
            dish_id=d.id, name=d.name, veg_type=d.veg_type, jain_friendly=d.jain_friendly, spice_level=d.spice_level,
            allergens=list(d.allergens), price=d.price, prep_minutes=d.prep_minutes, rating=d.rating,
            orderable=reason is None, unavailable_reason=UnavailableReason(**reason) if reason else None,
        ))

    keys = {
        "name": lambda i: (i.name.lower(), i.dish_id),
        "price": lambda i: (i.price, i.dish_id),
        "rating": lambda i: (-i.rating, i.dish_id),
        "prep": lambda i: (i.prep_minutes, i.dish_id),
    }
    items.sort(key=keys[sort])

    location = eta_service.resolve_user_location(db, user)
    travel = eta_service.eta_for(location, restaurant, 0)
    note = None if (open_ok and city_ok) else ("This restaurant is closed, so nothing can be ordered right now." if not open_ok else "This restaurant is outside your delivery city, so nothing can be ordered.")
    response = MenuResponse(
        restaurant=MenuRestaurant(
            restaurant_id=restaurant.id, name=restaurant.name, city=restaurant.city, cuisine=restaurant.cuisine,
            rating=restaurant.rating, price_band=restaurant.price_band, is_open=open_ok, open_hours=restaurant.open_hours,
            orderable=open_ok and city_ok, ordering_note=note,
        ),
        items=items[offset:offset + limit], total=len(items), limit=limit, offset=offset,
        diet=user.diet, allergens=allergens, eta_travel=travel,
    )
    db.rollback()  # read-only: end the transaction so no connection sits idle inside one
    return response


MAX_STATUS_IDS = 40


def dish_status(db: Session, user_id: int, dish_ids: list[str], exclude_allergens=None, conversation_id: str | None = None) -> list[dict]:
    """Phase 10.5.2: can these dishes be ordered NOW? Used for dishes shown in a saved chat, whose cards are a historical record.

    Uses the same rules as adding to the cart (cart_service._require_orderable): today's stored diet and allergens (plus any allergens the caller adds,
    for example ones stated in the chat), the restaurant open now and in today's delivery city, and today's price. It only reports; the cart and
    checkout still enforce everything themselves, so this can never make an incompatible dish orderable.
    """
    from app.services.cart_service import chat_diet_reason, conversation_restrictions  # local import: cart_service is the owner of the add-time rules

    user = load_user(db, user_id)
    # Phase 10.5.3: a chat's own allergies are read from the caller's own conversation on the server; what the client sends can only ADD to them.
    # Phase 10.6.1: so is the diet asked for in that chat ("Jain only"); it only ever narrows.
    stated, chat_diet = conversation_restrictions(db, user_id, conversation_id) if conversation_id is not None else ([], None)
    allergens = sorted(set(user.allergens or []) | set(parse_allergen_filter(exclude_allergens)) | set(stated))
    out: list[dict] = []
    for dish_id in list(dict.fromkeys(i for i in dish_ids if isinstance(i, str) and i))[:MAX_STATUS_IDS]:
        dish = db.get(Dish, dish_id)
        if dish is None:
            out.append({"dish_id": dish_id, "orderable": False, "price": None,
                        "reason": {"code": ErrorCode.DISH_NOT_FOUND, "message": "This dish is no longer available.", "conflicting_allergens": []}})
            continue
        restaurant = db.get(Restaurant, dish.restaurant_id)
        check = check_dish(user.diet, allergens, dish)
        reason = check.reason()
        if reason is None and (why := chat_diet_reason(chat_diet, dish)) is not None:
            reason = {"code": ErrorCode.DIET_VIOLATION, "message": why, "conflicting_allergens": []}
        if reason is None and not restaurant.is_open:
            reason = {"code": ErrorCode.RESTAURANT_CLOSED, "message": f"{restaurant.name} is closed right now.", "conflicting_allergens": []}
        elif reason is None and restaurant.city != user.city:
            reason = {"code": ErrorCode.CITY_MISMATCH, "message": f"{restaurant.name} is outside your current delivery city.", "conflicting_allergens": []}
        out.append({"dish_id": dish.id, "orderable": reason is None, "price": f"{dish.price:.2f}", "reason": reason})
    db.rollback()  # read-only
    return out
