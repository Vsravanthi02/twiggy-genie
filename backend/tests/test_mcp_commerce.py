"""Phase 5: the commerce flow through real MCP tool calls (official client -> real HTTP -> services -> SQLite copy of the dataset).

The services' rules are tested exhaustively elsewhere (tests/test_cart.py, test_checkout*.py, test_pg_*.py). These tests prove the
MCP layer exposes them faithfully and loses nothing: results, error codes, the committed high-value challenge, and "a rejected call
changes nothing".
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.models import Cart, CartItem, Dish, Order, OrderConfirmation, Restaurant
from app.simulator.order_simulator import process_tick
from tests.mcp_support import call, fail, ok, token_of
from tests.shop_helpers import data, find_dish

STEPS = {"PLACED": 5, "ACCEPTED": 10, "PREPARING": 20, "OUT_FOR_DELIVERY": 20}


def t(server, user, tool, **arguments):
    return call(server, token_of(user), tool, **arguments)


def snapshot(engine, user_id):
    """Everything an ordering call could change for this user."""
    with Session(engine) as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        items = [] if cart is None else sorted((i.dish_id, i.quantity) for i in s.scalars(select(CartItem).where(CartItem.cart_id == cart.id)))
        return {
            "cart": None if cart is None else (cart.id, cart.version, cart.restaurant_id),
            "items": items,
            "orders": s.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id)),
            "confirmations": s.scalar(select(func.count()).select_from(OrderConfirmation).where(OrderConfirmation.user_id == user_id)),
            "consumed": s.scalar(select(func.count()).select_from(OrderConfirmation).where(
                OrderConfirmation.user_id == user_id, OrderConfirmation.consumed_at.is_not(None))),
        }


def set_price(engine, dish_id, price):
    with Session(engine) as s, s.begin():
        s.get(Dish, dish_id).price = Decimal(price)


def expire_confirmations(session):
    """Simulate time passing: the schema requires expires_at > created_at, so both move into the past."""
    now = datetime.now(timezone.utc)
    session.execute(update(OrderConfirmation).values(created_at=now - timedelta(hours=1), expires_at=now - timedelta(seconds=1)))


def confirmation(engine, confirmation_id):
    import uuid

    with Session(engine) as s:
        return s.get(OrderConfirmation, uuid.UUID(confirmation_id))


@pytest.fixture()
def veg_dish():
    return find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")


@pytest.fixture()
def veg_user(shop_user):
    return shop_user(city="Bengaluru", diet="veg", allergens=["peanut"], budget=500)


@pytest.fixture()
def ordered(mcp_server, veg_user, veg_dish):
    """A user with one veg dish in the cart and a fresh preview."""
    ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    return ok(t(mcp_server, veg_user, "preview_order"))


# ------------------------------------------------------------------------------------------------ discovery
def test_search_returns_only_dishes_the_saved_profile_allows(mcp_server, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut", "dairy"])
    found = ok(t(mcp_server, user, "search_restaurants", limit=50))
    assert found["applied"]["diet"] == "veg" and found["applied"]["allergens"] == ["dairy", "peanut"]
    dish_ids = [d["dish_id"] for r in found["results"] for d in r["matching_dishes"]]
    assert dish_ids
    with Session(shop_engine) as s:
        for dish in s.scalars(select(Dish).where(Dish.id.in_(dish_ids))):
            assert dish.veg_type == "veg" and not {"peanut", "dairy"} & set(dish.allergens or [])


def test_arguments_can_narrow_but_never_widen_the_saved_restrictions(mcp_server, shop_user):
    veg = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    widened = ok(t(mcp_server, veg, "search_restaurants", diet="nonveg", exclude_allergens=[], limit=100))
    assert widened["applied"]["diet"] == "veg" and widened["applied"]["request_diet"] == "nonveg"  # the stored diet stays in force
    assert "peanut" in widened["applied"]["allergens"]
    nonveg = shop_user(city="Bengaluru", diet="nonveg")
    narrowed = ok(t(mcp_server, nonveg, "search_restaurants", diet="veg", exclude_allergens=["soy"], limit=100))
    assert narrowed["applied"]["request_diet"] == "veg" and narrowed["applied"]["allergens"] == ["soy"]
    dishes = [d for r in narrowed["results"] for d in r["matching_dishes"]]
    assert dishes and all(d["veg_type"] == "veg" for d in dishes)  # a nonveg user asking for veg gets only veg


def test_search_filters_budget_cuisine_rating_eta_and_pagination(mcp_server, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg")
    cheap = ok(t(mcp_server, user, "search_restaurants", max_dish_price=150, limit=100))
    assert cheap["results"] and all(d["price"] and Decimal(d["price"]) <= 150 for r in cheap["results"] for d in r["matching_dishes"])
    rated = ok(t(mcp_server, user, "search_restaurants", min_rating=4.5, limit=100))
    assert all(r["rating"] >= 4.5 for r in rated["results"])
    quick = ok(t(mcp_server, user, "search_restaurants", max_eta_minutes=35, limit=100))
    assert all(r["eta"]["eta_minutes"] <= 35 for r in quick["results"])
    first, second = (ok(t(mcp_server, user, "search_restaurants", limit=3, offset=o)) for o in (0, 3))
    assert len(first["results"]) == 3 and not {r["restaurant_id"] for r in first["results"]} & {r["restaurant_id"] for r in second["results"]}
    cuisine = first["results"][0]["cuisine"]
    assert all(r["cuisine"] == cuisine for r in ok(t(mcp_server, user, "search_restaurants", cuisine=cuisine, limit=100))["results"])


def test_closed_restaurants_are_hidden_unless_asked_and_are_never_orderable(mcp_server, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg")
    assert all(r["is_open"] for r in ok(t(mcp_server, user, "search_restaurants", limit=100))["results"])
    closed = [r for r in ok(t(mcp_server, user, "search_restaurants", include_closed=True, limit=100))["results"] if not r["is_open"]]
    assert closed and not any(r["orderable"] for r in closed)


def test_menu_lists_compatible_dishes_and_marks_the_rest_non_orderable_for_browsing_only(mcp_server, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    rid = next(r["id"] for r in data()[0].values() if r["city"] == "Bengaluru" and r["is_open"])
    default = ok(t(mcp_server, user, "get_menu", restaurant_id=rid, limit=100))
    assert default["items"] and all(i["orderable"] and i["veg_type"] == "veg" and "peanut" not in i["allergens"] for i in default["items"])
    assert set(default["items"][0]) >= {"dish_id", "name", "price", "veg_type", "jain_friendly", "allergens", "prep_minutes", "orderable"}
    everything = ok(t(mcp_server, user, "get_menu", restaurant_id=rid, include_incompatible=True, limit=100))
    blocked = [i for i in everything["items"] if not i["orderable"]]
    assert blocked and all(i["unavailable_reason"]["code"] in ("DIET_VIOLATION", "ALLERGEN_VIOLATION") for i in blocked)
    before = snapshot(shop_engine, user.id)
    for item in blocked[:3]:  # the browsing flag never makes a dish orderable
        assert fail(t(mcp_server, user, "add_to_cart", dish_id=item["dish_id"], quantity=1))["code"] in ("DIET_VIOLATION", "ALLERGEN_VIOLATION")
    assert snapshot(shop_engine, user.id) == before


def test_menu_filters_work_through_the_tool(mcp_server, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg")
    rid = next(r["id"] for r in data()[0].values() if r["city"] == "Bengaluru" and r["is_open"])
    spicy = ok(t(mcp_server, user, "get_menu", restaurant_id=rid, min_spice=4, limit=100))["items"]
    assert all(i["spice_level"] >= 4 for i in spicy)
    cheap = ok(t(mcp_server, user, "get_menu", restaurant_id=rid, max_price=200, sort="price", limit=100))["items"]
    assert [Decimal(i["price"]) for i in cheap] == sorted(Decimal(i["price"]) for i in cheap) and all(Decimal(i["price"]) <= 200 for i in cheap)
    assert all(i["jain_friendly"] for i in ok(t(mcp_server, user, "get_menu", restaurant_id=rid, jain_only=True, limit=100))["items"])


# ------------------------------------------------------------------------------------------------ cart
def test_an_empty_cart_is_a_valid_structured_answer(mcp_server, veg_user, shop_engine):
    cart = ok(t(mcp_server, veg_user, "view_cart"))
    assert (cart["cart_id"], cart["version"], cart["restaurant"], cart["items"], cart["item_count"], cart["total"]) == (None, None, None, [], 0, "0.00")
    assert cart["ready_for_checkout"] is False and cart["high_value"] is False and cart["budget"]["default_budget"] == "500.00"
    assert snapshot(shop_engine, veg_user.id)["cart"] is None  # viewing never creates a cart


def test_adding_accumulates_and_bumps_the_cart_version_each_time(mcp_server, veg_user, veg_dish, shop_engine):
    first = ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=2))
    again = ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=3))  # NOT idempotent: 2 + 3
    assert [i["quantity"] for i in first["items"]] == [2] and [i["quantity"] for i in again["items"]] == [5]
    assert again["version"] == first["version"] + 1
    assert Decimal(again["total"]) == Decimal(veg_dish["price"]) * 5 and again["item_count"] == 5 and again["ready_for_checkout"] is True
    assert ok(t(mcp_server, veg_user, "view_cart")) == again
    assert snapshot(shop_engine, veg_user.id)["items"] == [(veg_dish["id"], 5)]


def test_quantity_defaults_to_one(mcp_server, veg_user, veg_dish):
    assert ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"]))["item_count"] == 1


@pytest.mark.parametrize("quantity", [0, -1, 51, 1000])
def test_invalid_quantities_are_rejected_without_touching_the_database(mcp_server, veg_user, veg_dish, shop_engine, quantity):
    before = snapshot(shop_engine, veg_user.id)
    assert fail(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=quantity))["code"] == "INVALID_QUANTITY"
    assert snapshot(shop_engine, veg_user.id) == before


def test_incompatible_closed_foreign_and_unknown_dishes_are_rejected_without_touching_the_database(mcp_server, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    cases = {
        "DIET_VIOLATION": find_dish(city="Bengaluru", veg_type="nonveg"),
        "ALLERGEN_VIOLATION": find_dish(city="Bengaluru", veg_type="veg", has_allergen="peanut"),
        "RESTAURANT_CLOSED": find_dish(city="Bengaluru", is_open=False, veg_type="veg", no_allergen="peanut"),
        "CITY_MISMATCH": find_dish(city="Pune", veg_type="veg", no_allergen="peanut"),
    }
    before = snapshot(shop_engine, user.id)
    for expected, dish in cases.items():
        assert fail(t(mcp_server, user, "add_to_cart", dish_id=dish["id"], quantity=1))["code"] == expected
    assert fail(t(mcp_server, user, "add_to_cart", dish_id="D9999", quantity=1))["code"] == "DISH_NOT_FOUND"
    assert snapshot(shop_engine, user.id) == before == {"cart": None, "items": [], "orders": 0, "confirmations": 0, "consumed": 0}


def test_a_cart_holds_one_restaurant_and_is_never_cleared_silently(mcp_server, shop_user, shop_engine, veg_dish):
    user = shop_user(city="Bengaluru", diet="nonveg")
    other = find_dish(city="Bengaluru", exclude={d["id"] for d in data()[1] if d["restaurant_id"] == veg_dish["restaurant_id"]})
    ok(t(mcp_server, user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    before = snapshot(shop_engine, user.id)
    error = fail(t(mcp_server, user, "add_to_cart", dish_id=other["id"], quantity=1))
    assert error["code"] == "RESTAURANT_MISMATCH"
    assert snapshot(shop_engine, user.id) == before  # same cart, same version, same single line


# ------------------------------------------------------------------------------------------------ preview
def test_previewing_an_empty_cart_is_refused(mcp_server, veg_user, shop_engine):
    assert fail(t(mcp_server, veg_user, "preview_order"))["code"] == "CART_EMPTY"
    assert snapshot(shop_engine, veg_user.id)["confirmations"] == 0


def test_preview_returns_everything_needed_to_ask_the_user_and_creates_no_order(mcp_server, veg_user, veg_dish, shop_engine):
    cart = ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=2))
    p = ok(t(mcp_server, veg_user, "preview_order"))
    assert p["total"] == cart["total"] and p["currency"] == "INR" and p["cart_version"] == cart["version"]
    assert p["items"][0]["dish_id"] == veg_dish["id"] and p["items"][0]["quantity"] == 2
    assert p["restaurant"]["restaurant_id"] == veg_dish["restaurant_id"] and p["eta"]["eta_minutes"] > 0
    assert p["status"] == "READY_TO_PLACE" and p["high_value_confirmation_required"] is False
    assert "explicitly approve" in p["next_action"] and p["delivery_address"] is None  # evaluation users have no street address
    datetime.fromisoformat(p["expires_at"].replace("Z", "+00:00"))
    state = snapshot(shop_engine, veg_user.id)
    assert (state["orders"], state["confirmations"]) == (0, 1) and state["cart"][1] == cart["version"]  # cart version untouched


def test_each_preview_is_a_separate_confirmation_and_never_an_order(mcp_server, veg_user, veg_dish, shop_engine):
    ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    ids = {ok(t(mcp_server, veg_user, "preview_order"))["confirmation_id"] for _ in range(3)}
    assert len(ids) == 3
    state = snapshot(shop_engine, veg_user.id)
    assert (state["orders"], state["confirmations"]) == (0, 3)


def test_a_preview_warns_when_over_the_default_budget(mcp_server, shop_user, veg_dish):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"], budget=1)
    ok(t(mcp_server, user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    preview = ok(t(mcp_server, user, "preview_order"))
    assert "OVER_BUDGET" in [w["code"] for w in preview["warnings"]] and preview["budget"]["over_budget"] is True


# ------------------------------------------------------------------------------------------------ placement
def test_a_normal_order_is_placed_with_one_call_and_the_cart_is_emptied(mcp_server, veg_user, ordered, veg_dish, shop_engine):
    placed = ok(t(mcp_server, veg_user, "place_order", confirmation_id=ordered["confirmation_id"]))
    order = placed["order"]
    assert placed["confirmation_id"] == ordered["confirmation_id"] and order["status"] == "PLACED" and order["total"] == ordered["total"]
    assert order["items"][0]["dish_id"] == veg_dish["id"] and order["cancellable"] is True and order["delivery_address"] is None
    assert ok(t(mcp_server, veg_user, "view_cart"))["items"] == []
    state = snapshot(shop_engine, veg_user.id)
    assert (state["orders"], state["consumed"]) == (1, 1)


def test_replaying_a_used_confirmation_creates_nothing_and_points_at_the_original_order(mcp_server, veg_user, ordered, shop_engine):
    first = ok(t(mcp_server, veg_user, "place_order", confirmation_id=ordered["confirmation_id"]))
    before = snapshot(shop_engine, veg_user.id)
    for _ in range(3):
        error = fail(t(mcp_server, veg_user, "place_order", confirmation_id=ordered["confirmation_id"]))
        assert error["code"] == "CONFIRMATION_ALREADY_USED" and error["details"]["order_id"] == first["order"]["order_id"]
    assert snapshot(shop_engine, veg_user.id) == before and before["orders"] == 1


@pytest.mark.parametrize("bad", ["", "   ", "nope", "123", "00000000-0000-0000-0000-000000000000Z", "{" * 10, "x" * 64])
def test_malformed_confirmations_are_refused_and_change_nothing(mcp_server, veg_user, ordered, shop_engine, bad):
    before = snapshot(shop_engine, veg_user.id)
    result = t(mcp_server, veg_user, "place_order", confirmation_id=bad)
    assert fail(result)["code"] in ("INVALID_CONFIRMATION", "INVALID_ARGUMENTS")
    assert snapshot(shop_engine, veg_user.id) == before


def test_an_unknown_but_well_formed_confirmation_is_not_found(mcp_server, veg_user, ordered, shop_engine):
    import uuid

    before = snapshot(shop_engine, veg_user.id)
    assert fail(t(mcp_server, veg_user, "place_order", confirmation_id=str(uuid.uuid4())))["code"] == "CONFIRMATION_NOT_FOUND"
    assert snapshot(shop_engine, veg_user.id) == before


def test_an_expired_confirmation_cannot_place_an_order(mcp_server, veg_user, ordered, shop_engine):
    with Session(shop_engine) as s, s.begin():
        expire_confirmations(s)
    before = snapshot(shop_engine, veg_user.id)
    assert fail(t(mcp_server, veg_user, "place_order", confirmation_id=ordered["confirmation_id"]))["code"] == "CONFIRMATION_EXPIRED"
    assert snapshot(shop_engine, veg_user.id) == before and before["orders"] == 0


def test_changing_the_cart_after_the_preview_makes_the_confirmation_stale(mcp_server, veg_user, ordered, veg_dish, shop_engine):
    ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    before = snapshot(shop_engine, veg_user.id)
    assert fail(t(mcp_server, veg_user, "place_order", confirmation_id=ordered["confirmation_id"]))["code"] == "CONFIRMATION_STALE"
    assert snapshot(shop_engine, veg_user.id) == before and before["orders"] == 0


def test_a_price_change_after_the_preview_is_detected(mcp_server, veg_user, ordered, veg_dish, shop_engine):
    set_price(shop_engine, veg_dish["id"], str(Decimal(veg_dish["price"]) + 7))
    before = snapshot(shop_engine, veg_user.id)
    assert fail(t(mcp_server, veg_user, "place_order", confirmation_id=ordered["confirmation_id"]))["code"] == "PRICE_CHANGED"
    assert snapshot(shop_engine, veg_user.id) == before and before["orders"] == 0


def test_a_restaurant_that_closes_after_the_preview_blocks_placement(mcp_server, veg_user, ordered, veg_dish, shop_engine):
    with Session(shop_engine) as s, s.begin():
        s.get(Restaurant, veg_dish["restaurant_id"]).is_open = False
    before = snapshot(shop_engine, veg_user.id)
    assert fail(t(mcp_server, veg_user, "place_order", confirmation_id=ordered["confirmation_id"]))["code"] == "RESTAURANT_CLOSED"
    assert snapshot(shop_engine, veg_user.id) == before and before["orders"] == 0


def test_a_profile_that_gains_an_allergen_after_the_preview_blocks_placement(mcp_server, shop_user, shop_engine):
    from app.models import User

    dish = find_dish(city="Bengaluru", veg_type="veg", has_allergen="dairy")
    user = shop_user(city="Bengaluru", diet="veg", allergens=[])
    ok(t(mcp_server, user, "add_to_cart", dish_id=dish["id"], quantity=1))
    preview = ok(t(mcp_server, user, "preview_order"))
    with Session(shop_engine) as s, s.begin():
        s.execute(update(User).where(User.id == user.id).values(allergens=["dairy"]))
    assert fail(t(mcp_server, user, "place_order", confirmation_id=preview["confirmation_id"]))["code"] in ("CONFIRMATION_STALE", "ALLERGEN_VIOLATION")
    assert snapshot(shop_engine, user.id)["orders"] == 0


def test_extra_arguments_cannot_approve_or_change_an_order(mcp_server, veg_user, ordered, shop_engine):
    """The schema has one property; anything else is ignored, so no flag can skip a check or alter money."""
    from tests.mcp_support import run_client

    result = run_client(mcp_server, token_of(veg_user), lambda s: s.call_tool("place_order", {
        "confirmation_id": "not-a-real-id", "approved": True, "force": True, "total": "0.01", "user_id": 1, "skip_confirmation": True}))
    assert fail(result)["code"] == "INVALID_CONFIRMATION"
    assert snapshot(shop_engine, veg_user.id)["orders"] == 0


# ------------------------------------------------------------------------------------------------ tracking and cancellation
def place(server, user):
    return ok(t(server, user, "place_order", confirmation_id=ok(t(server, user, "preview_order"))["confirmation_id"]))["order"]


def test_tracking_follows_the_simulator_through_the_whole_lifecycle(mcp_server, veg_user, veg_dish, shop_engine):
    ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    order = place(mcp_server, veg_user)
    factory = sessionmaker(bind=shop_engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    seen = [ok(t(mcp_server, veg_user, "track_order", order_id=order["order_id"]))["status"]]
    for offset in (6, 6 + 11, 6 + 11 + 21, 6 + 11 + 21 + 21):
        process_tick(factory, now=now + timedelta(seconds=offset), step_seconds=STEPS)
        seen.append(ok(t(mcp_server, veg_user, "track_order", order_id=order["order_id"]))["status"])
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    tracked = ok(t(mcp_server, veg_user, "track_order", order_id=order["order_id"]))
    assert tracked["cancellable"] is False and tracked["items"] == order["items"] and tracked["total"] == order["total"]
    assert {"created_at", "updated_at", "estimated_delivery_at", "eta_minutes"} <= set(tracked)


def test_tracking_does_not_advance_the_order_by_itself(mcp_server, veg_user, veg_dish, shop_engine):
    ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    order = place(mcp_server, veg_user)
    with Session(shop_engine) as s:
        before = s.get(Order, order["order_id"]).updated_at
    time_passes = [ok(t(mcp_server, veg_user, "track_order", order_id=order["order_id"])) for _ in range(3)]
    assert {r["status"] for r in time_passes} == {"PLACED"}
    with Session(shop_engine) as s:
        assert s.get(Order, order["order_id"]).updated_at == before


def test_cancelling_is_allowed_early_idempotent_and_final(mcp_server, veg_user, veg_dish, shop_engine):
    ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    order = place(mcp_server, veg_user)
    first = ok(t(mcp_server, veg_user, "cancel_order", order_id=order["order_id"]))
    assert first["order"]["status"] == "CANCELLED" and first["already_cancelled"] is False
    again = ok(t(mcp_server, veg_user, "cancel_order", order_id=order["order_id"]))
    assert again["already_cancelled"] is True and again["order"]["status"] == "CANCELLED"
    assert ok(t(mcp_server, veg_user, "track_order", order_id=order["order_id"]))["status"] == "CANCELLED"


def test_cancelling_a_preparing_order_is_refused_and_changes_nothing(mcp_server, veg_user, veg_dish, shop_engine):
    ok(t(mcp_server, veg_user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    order = place(mcp_server, veg_user)
    factory = sessionmaker(bind=shop_engine, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    process_tick(factory, now=now + timedelta(seconds=6), step_seconds=STEPS)
    process_tick(factory, now=now + timedelta(seconds=17), step_seconds=STEPS)
    error = fail(t(mcp_server, veg_user, "cancel_order", order_id=order["order_id"]))
    assert error["code"] == "ORDER_NOT_CANCELLABLE" and error["details"]["status"] == "PREPARING"
    assert ok(t(mcp_server, veg_user, "track_order", order_id=order["order_id"]))["status"] == "PREPARING"


@pytest.mark.parametrize("tool", ["track_order", "cancel_order"])
def test_unknown_order_ids_are_not_found(mcp_server, veg_user, tool):
    for order_id in (999999, 1, 2147483647):
        assert fail(t(mcp_server, veg_user, tool, order_id=order_id))["code"] == "ORDER_NOT_FOUND"


# ------------------------------------------------------------------------------------------------ high-value protocol
def stage(server, engine, user, dish, price, quantity=1):
    set_price(engine, dish["id"], price)
    ok(t(server, user, "add_to_cart", dish_id=dish["id"], quantity=quantity))
    return ok(t(server, user, "preview_order"))


@pytest.mark.parametrize("price,quantity,total,high", [
    ("1999.99", 1, "1999.99", False), ("2000.00", 1, "2000.00", False), ("1000.00", 2, "2000.00", False),
    ("2000.01", 1, "2000.01", True), ("1000.01", 2, "2000.02", True),
])
def test_the_threshold_is_strictly_above_two_thousand_rupees(mcp_server, shop_user, shop_engine, veg_dish, price, quantity, total, high):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    p = stage(mcp_server, shop_engine, user, veg_dish, price, quantity)
    assert p["total"] == total and p["high_value_confirmation_required"] is high
    assert p["status"] == ("HIGH_VALUE_APPROVAL_REQUIRED" if high else "READY_TO_PLACE")
    assert ok(t(mcp_server, user, "view_cart"))["high_value"] is high
    result = t(mcp_server, user, "place_order", confirmation_id=p["confirmation_id"])
    if high:
        assert fail(result)["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        assert snapshot(shop_engine, user.id)["orders"] == 0
    else:
        assert ok(result)["order"]["status"] == "PLACED"  # exactly Rs 2,000.00 is an ordinary order


def test_a_high_value_order_needs_a_second_confirmation_that_the_client_receives_intact(mcp_server, shop_user, shop_engine, veg_dish):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    a = stage(mcp_server, shop_engine, user, veg_dish, "2500.00")
    assert a["high_value_confirmation_required"] is True and "NEW confirmation_id" in a["next_action"]
    result = t(mcp_server, user, "place_order", confirmation_id=a["confirmation_id"])
    error = fail(result)  # fail() also proves the JSON text block equals the structured error
    assert error["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    b = error["details"]["confirmation_id"]
    assert b != a["confirmation_id"] and error["details"]["replaces_confirmation_id"] == a["confirmation_id"]
    assert error["details"]["total"] == "2500.00" and error["details"]["threshold"] == "2000.00" and error["details"]["expires_at"]
    assert b in result.content[0].text  # the challenge id survives even for clients that only read the text block
    state = snapshot(shop_engine, user.id)
    assert (state["orders"], state["confirmations"], state["consumed"]) == (0, 2, 0)  # the challenge was COMMITTED despite the error
    assert confirmation(shop_engine, b).expires_at == confirmation(shop_engine, a["confirmation_id"]).expires_at


def test_repeating_the_first_confirmation_never_places_and_always_returns_the_same_challenge(mcp_server, shop_user, shop_engine, veg_dish):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    a = stage(mcp_server, shop_engine, user, veg_dish, "2500.00")
    challenges = {fail(t(mcp_server, user, "place_order", confirmation_id=a["confirmation_id"]))["details"]["confirmation_id"] for _ in range(4)}
    assert len(challenges) == 1
    state = snapshot(shop_engine, user.id)
    assert (state["orders"], state["confirmations"]) == (0, 2)


def test_only_the_second_confirmation_places_the_order_and_it_is_single_use(mcp_server, shop_user, shop_engine, veg_dish):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    a = stage(mcp_server, shop_engine, user, veg_dish, "2500.00")
    b = fail(t(mcp_server, user, "place_order", confirmation_id=a["confirmation_id"]))["details"]["confirmation_id"]
    placed = ok(t(mcp_server, user, "place_order", confirmation_id=b))
    assert placed["order"]["total"] == "2500.00" and placed["confirmation_id"] == b
    for again in (b, a["confirmation_id"]):  # replaying either one never creates a second order
        assert fail(t(mcp_server, user, "place_order", confirmation_id=again))["code"] in (
            "CONFIRMATION_ALREADY_USED", "CONFIRMATION_STALE")
    assert snapshot(shop_engine, user.id)["orders"] == 1


def test_a_stale_challenge_cannot_place_after_the_cart_changes(mcp_server, shop_user, shop_engine, veg_dish):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    a = stage(mcp_server, shop_engine, user, veg_dish, "2500.00")
    b = fail(t(mcp_server, user, "place_order", confirmation_id=a["confirmation_id"]))["details"]["confirmation_id"]
    ok(t(mcp_server, user, "add_to_cart", dish_id=veg_dish["id"], quantity=1))
    assert fail(t(mcp_server, user, "place_order", confirmation_id=b))["code"] == "CONFIRMATION_STALE"
    assert snapshot(shop_engine, user.id)["orders"] == 0


def test_an_expired_challenge_cannot_place(mcp_server, shop_user, shop_engine, veg_dish):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    a = stage(mcp_server, shop_engine, user, veg_dish, "2500.00")
    b = fail(t(mcp_server, user, "place_order", confirmation_id=a["confirmation_id"]))["details"]["confirmation_id"]
    with Session(shop_engine) as s, s.begin():
        expire_confirmations(s)
    assert fail(t(mcp_server, user, "place_order", confirmation_id=b))["code"] == "CONFIRMATION_EXPIRED"
    assert snapshot(shop_engine, user.id)["orders"] == 0


def test_a_high_value_price_change_between_the_two_steps_is_detected(mcp_server, shop_user, shop_engine, veg_dish):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    a = stage(mcp_server, shop_engine, user, veg_dish, "2500.00")
    b = fail(t(mcp_server, user, "place_order", confirmation_id=a["confirmation_id"]))["details"]["confirmation_id"]
    set_price(shop_engine, veg_dish["id"], "2600.00")
    assert fail(t(mcp_server, user, "place_order", confirmation_id=b))["code"] == "PRICE_CHANGED"
    assert snapshot(shop_engine, user.id)["orders"] == 0


def test_the_mcp_layer_does_not_auto_approve_or_retry(mcp_server, shop_user, shop_engine, veg_dish, monkeypatch):
    """place_order is called exactly as often as the client calls it; the adapter never previews, places or retries on its own."""
    import app.services.checkout_service as checkout

    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    a = stage(mcp_server, shop_engine, user, veg_dish, "2500.00")
    calls = []
    real_place, real_preview = checkout.place_order, checkout.preview_order
    monkeypatch.setattr(checkout, "place_order", lambda *args, **kw: (calls.append("place"), real_place(*args, **kw))[1])
    monkeypatch.setattr(checkout, "preview_order", lambda *args, **kw: (calls.append("preview"), real_preview(*args, **kw))[1])
    fail(t(mcp_server, user, "place_order", confirmation_id=a["confirmation_id"]))
    assert calls == ["place"] and snapshot(shop_engine, user.id)["orders"] == 0
