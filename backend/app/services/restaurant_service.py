"""Restaurant search (shared by the REST API, the future MCP tool and the agent).

Rules:
  * The user's STORED diet and allergens are always applied. Request filters can only narrow: a requested diet
    must ALSO be satisfied, and requested allergen exclusions are ADDED to the stored ones.
  * A restaurant is only returned if at least one dish passes every dish-level filter (diet, allergens, price,
    dish-name words, max ETA). Nothing is recommended on restaurant-level data alone.
  * `max_dish_price` is a rupee amount for a dish; `max_price_band` is the restaurant's 1-4 tier. They are unrelated.
  * Default scope is open restaurants in the user's delivery city. `city` allows browsing another city, but those
    results have orderable=false (ordering requires the delivery city).
  * Restaurant descriptions are untrusted text and are never read or returned here.
  * ETA of a result = fastest eligible dish's prep time + estimated travel time (see eta_service).
All reads use fresh data; no writes happen.
"""
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.guardrails import check_dish
from app.guardrails.dietary import check_diet
from app.models import Dish, Restaurant, User
from app.schemas.restaurant import DishSummary, RestaurantResult, RestaurantSearchResponse, SearchApplied
from app.services import eta_service
from app.services.food_taxonomy import resolve_category
from app.services.errors import CommerceError, ErrorCode
from app.services.query_filters import (
    clean_text, invalid, name_contains_all, parse_allergen_filter, parse_choice, parse_diet_filter, parse_int,
    parse_pagination, parse_price, parse_rating,
)

SORTS = ("rating", "eta", "price", "name")
MAX_MATCHING_DISHES = 3


def load_user(db: Session, user_id: int) -> User:
    """Fresh copy of the user's current profile (never a stale identity-map object)."""
    return db.execute(select(User).where(User.id == user_id).execution_options(populate_existing=True)).scalar_one()


def get_supported_cities(db: Session) -> dict[str, str]:
    return {c.lower(): c for c in db.scalars(select(Restaurant.city).distinct())}


def search_restaurants(
    db: Session,
    user_id: int,
    *,
    q: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    min_rating: float | None = None,
    max_dish_price=None,
    diet: str | None = None,
    exclude_allergens=None,
    max_eta_minutes: int | None = None,
    max_price_band: int | None = None,
    dish: str | None = None,
    include_closed: bool = False,
    sort: str = "rating",
    limit: int | None = None,
    offset: int | None = None,
) -> RestaurantSearchResponse:
    user = load_user(db, user_id)

    q, cuisine, dish = clean_text(q, "q"), clean_text(cuisine, "cuisine"), clean_text(dish, "dish")
    min_rating = parse_rating(min_rating, "min_rating")
    max_dish_price = parse_price(max_dish_price, "max_dish_price")
    request_diet = parse_diet_filter(diet)
    allergens = sorted(set(user.allergens or []) | set(parse_allergen_filter(exclude_allergens)))
    max_eta_minutes = parse_int(max_eta_minutes, "max_eta_minutes", 1, 1000)
    max_price_band = parse_int(max_price_band, "max_price_band", 1, 4)
    sort = parse_choice(sort, "sort", SORTS)
    if not isinstance(include_closed, bool):
        raise invalid("include_closed must be true or false.", "include_closed")
    limit, offset = parse_pagination(limit, offset)

    cities = get_supported_cities(db)
    requested_city = clean_text(city, "city")
    target_city = user.city
    if requested_city is not None:
        target_city = cities.get(requested_city.lower())
        if target_city is None:
            raise invalid(f"Unsupported city. Supported cities: {', '.join(sorted(cities.values()))}.", "city")
    cuisines = set(db.scalars(select(Restaurant.cuisine).distinct()))
    category = resolve_category(dish, cuisines)  # "dessert" / "chinese food" -> the cuisine whose restaurants sell that family (dataset taxonomy)
    applied = SearchApplied(city=target_city or "", diet=user.diet, request_diet=request_diet, allergens=allergens, include_closed=include_closed,
                            dish_category=category, available_cuisines=sorted(cuisines))

    def empty() -> RestaurantSearchResponse:
        db.rollback()
        return RestaurantSearchResponse(results=[], total=0, limit=limit, offset=offset, applied=applied)

    if not target_city:
        return empty()

    stmt = select(Restaurant).where(Restaurant.city == target_city)
    if not include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine) == cuisine.lower())
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if max_price_band is not None:
        stmt = stmt.where(Restaurant.price_band <= max_price_band)
    name_clause = name_contains_all(Restaurant.name, q)
    if name_clause is not None:
        stmt = stmt.where(name_clause)
    restaurants = db.scalars(stmt.order_by(Restaurant.id)).all()
    if not restaurants:
        return empty()

    dish_stmt = select(Dish).where(Dish.restaurant_id.in_([r.id for r in restaurants]))  # one query, no N+1
    if max_dish_price is not None:
        dish_stmt = dish_stmt.where(Dish.price <= max_dish_price)
    dish_clause = name_contains_all(Dish.name, dish)
    if dish_clause is not None:
        if category:  # a category word matches by name OR by the cuisine that sells that family; a specific dish name behaves exactly as before
            in_category = [r.id for r in restaurants if r.cuisine == category]
            dish_clause = dish_clause | Dish.restaurant_id.in_(in_category)
        dish_stmt = dish_stmt.where(dish_clause)
    by_restaurant: dict[str, list[Dish]] = defaultdict(list)
    for d in db.scalars(dish_stmt.order_by(Dish.id)):
        by_restaurant[d.restaurant_id].append(d)

    location = eta_service.resolve_user_location(db, user)
    results: list[RestaurantResult] = []
    for r in restaurants:
        distance = eta_service.haversine_km(location.lat, location.lng, r.lat, r.lng)
        travel = eta_service.travel_minutes(distance)
        eligible = []
        for d in by_restaurant.get(r.id, []):
            if not check_dish(user.diet, allergens, d).ok:
                continue
            if request_diet and not check_diet(request_diet, d.veg_type, d.jain_friendly).ok:
                continue
            if max_eta_minutes is not None and d.prep_minutes + travel > max_eta_minutes:
                continue
            eligible.append(d)
        if not eligible:
            continue
        fastest = min(d.prep_minutes for d in eligible)
        best_first = sorted(eligible, key=lambda d: (-d.rating, d.price, d.id))[:MAX_MATCHING_DISHES]
        results.append(RestaurantResult(
            restaurant_id=r.id, name=r.name, city=r.city, cuisine=r.cuisine, rating=r.rating, price_band=r.price_band,
            is_open=r.is_open, open_hours=r.open_hours, orderable=bool(r.is_open and r.city == user.city),
            eta=eta_service.build_eta(distance, fastest, location.source),
            eligible_dish_count=len(eligible), min_eligible_price=min(d.price for d in eligible),
            matching_dishes=[
                DishSummary(dish_id=d.id, name=d.name, price=d.price, veg_type=d.veg_type, spice_level=d.spice_level,
                            prep_minutes=d.prep_minutes, rating=d.rating)
                for d in best_first
            ],
        ))

    keys = {
        "rating": lambda x: (-x.rating, x.eta.eta_minutes, x.restaurant_id),
        "eta": lambda x: (x.eta.eta_minutes, -x.rating, x.restaurant_id),
        "price": lambda x: (x.min_eligible_price, -x.rating, x.restaurant_id),
        "name": lambda x: (x.name.lower(), x.restaurant_id),
    }
    results.sort(key=keys[sort])  # every key ends in the restaurant id: a stable, total order
    response = RestaurantSearchResponse(results=results[offset:offset + limit], total=len(results), limit=limit, offset=offset, applied=applied)
    db.rollback()  # read-only: end the transaction so no connection sits idle inside one
    return response