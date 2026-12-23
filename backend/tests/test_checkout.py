"""Order preview and atomic placement (SQLite). Concurrency and row locking are covered in test_pg_checkout.py."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_confirmation_ttl_minutes, get_high_value_threshold
from app.models import Cart, CartItem, Dish, Order, OrderConfirmation, OrderItem, Restaurant
from app.services import cart_service, checkout_service, order_service
from app.simulator.order_simulator import process_tick
from tests.shop_helpers import data, find_dish, other_restaurant_dish

STEPS = {"PLACED": 5, "ACCEPTED": 10, "PREPARING": 20, "OUT_FOR_DELIVERY": 20}


# ---------------- helpers ----------------
def add(client, user, dish_id, quantity=1):
    response = client.post("/api/cart/items", json={"dish_id": dish_id, "quantity": quantity}, headers=user.headers)
    assert response.status_code == 200, response.text
    return response.json()


def preview(client, user):
    return client.post("/api/orders/preview", headers=user.headers)


def place(client, user, confirmation_id, **extra):
    return client.post("/api/orders/place", json={"confirmation_id": str(confirmation_id), **extra}, headers=user.headers)


def code(response):
    return response.json()["detail"]["code"]


def cart_state(engine, user_id):
    with Session(engine) as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        items = [] if cart is None else [(i.dish_id, i.quantity) for i in s.scalars(select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.id))]
        return (None, [], None) if cart is None else (cart.version, items, cart.restaurant_id)


def count(engine, model):
    with Session(engine) as s:
        return s.scalar(select(func.count()).select_from(model))


def confirmation_row(engine, confirmation_id):
    with Session(engine) as s:
        row = s.get(OrderConfirmation, uuid.UUID(str(confirmation_id)))
        s.expunge(row)
        return row


@pytest.fixture()
def dishes():
    first = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")
    second = find_dish(restaurant_id=first["restaurant_id"], exclude={first["id"]}, veg_type="veg", no_allergen="peanut")
    return first, second


@pytest.fixture()
def ready(shop_client, shop_user, dishes):
    """An evaluation user (city only) whose cart holds 2 x dish 1."""
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    add(shop_client, user, dishes[0]["id"], 2)
    return user


# ---------------- preview ----------------
def test_preview_returns_an_exact_structured_confirmation(shop_client, shop_engine, ready, dishes):
    d1, _ = dishes
    before = cart_state(shop_engine, ready.id)
    response = preview(shop_client, ready)
    body = response.json()
    assert response.status_code == 200
    uuid.UUID(body["confirmation_id"])
    assert body["cart_version"] == before[0] and body["currency"] == "INR" and body["status"] == "READY_TO_PLACE"
    assert body["total"] == f"{d1['price'] * 2}.00" and body["item_count"] == 2 and body["high_value_confirmation_required"] is False
    assert [(i["dish_id"], i["quantity"], i["unit_price"], i["line_total"]) for i in body["items"]] == [
        (d1["id"], 2, f"{d1['price']}.00", f"{d1['price'] * 2}.00")]
    assert body["delivery_city"] == "Bengaluru" and body["delivery_address"] is None          # city-only evaluation user
    assert body["eta"]["eta_minutes"] == body["eta"]["preparation_minutes"] + body["eta"]["travel_minutes"] and body["eta"]["is_estimate"]
    assert body["restaurant"]["restaurant_id"] == d1["restaurant_id"] and "next_action" in body
    expires = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    assert timedelta(minutes=9, seconds=50) < expires - datetime.now(timezone.utc) <= timedelta(minutes=10, seconds=5)
    row = confirmation_row(shop_engine, body["confirmation_id"])
    assert row.user_id == ready.id and row.cart_id == body["cart_id"] and row.cart_version == before[0] and row.consumed_at is None
    assert row.preview_total == Decimal(body["total"]) and row.requires_high_value_confirmation is False


def test_preview_changes_nothing_else(shop_client, shop_engine, ready):
    before = cart_state(shop_engine, ready.id)
    orders_before = count(shop_engine, Order)
    assert preview(shop_client, ready).status_code == 200
    assert cart_state(shop_engine, ready.id) == before          # items, restaurant and version all untouched
    assert count(shop_engine, Order) == orders_before == 0 and count(shop_engine, OrderConfirmation) == 1


def test_each_preview_gets_its_own_unguessable_confirmation(shop_client, shop_engine, ready):
    ids = {preview(shop_client, ready).json()["confirmation_id"] for _ in range(3)}
    assert len(ids) == 3 and count(shop_engine, OrderConfirmation) == 3
    assert all(uuid.UUID(i).version == 4 for i in ids)


def test_the_snapshot_holds_exact_strings_and_nothing_sensitive(shop_client, shop_engine, ready, dishes):
    body = preview(shop_client, ready).json()
    snapshot = confirmation_row(shop_engine, body["confirmation_id"]).snapshot
    assert snapshot["total"] == body["total"] and isinstance(snapshot["total"], str)
    assert all(isinstance(i["unit_price"], str) and isinstance(i["line_total"], str) for i in snapshot["items"])
    text = json.dumps(snapshot).lower()
    assert "description" not in text and "password" not in text and "token" not in text and "argon" not in text
    assert snapshot["profile"] == {"diet": "veg", "allergens": ["peanut"]} and snapshot["cart"]["version"] == body["cart_version"]
    assert snapshot["challenge"]["stage"] == "not_required"


@pytest.mark.parametrize("setup", ["no_cart", "emptied"])
def test_preview_rejects_an_empty_cart(shop_client, shop_engine, shop_user, dishes, setup):
    user = shop_user(city="Bengaluru")
    if setup == "emptied":
        add(shop_client, user, dishes[0]["id"])
        shop_client.delete("/api/cart", headers=user.headers)
    response = preview(shop_client, user)
    assert response.status_code == 409 and code(response) == "CART_EMPTY" and count(shop_engine, OrderConfirmation) == 0


@pytest.mark.parametrize("breakage,expected", [
    ("closed", "RESTAURANT_CLOSED"), ("city", "CITY_MISMATCH"), ("diet", "DIET_VIOLATION"), ("allergen", "ALLERGEN_VIOLATION"),
])
def test_rejected_preview_leaves_no_confirmation_and_no_cart_change(shop_client, shop_engine, shop_user, breakage, expected):
    veg = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")
    user = shop_user(city="Bengaluru", diet="veg", allergens=[])
    add(shop_client, user, veg["id"])
    with Session(shop_engine) as s, s.begin():
        if breakage == "closed":
            s.get(Restaurant, veg["restaurant_id"]).is_open = False
        elif breakage == "city":
            from app.models import User
            s.get(User, user.id).city = "Mumbai"
        elif breakage == "diet":
            s.get(Dish, veg["id"]).veg_type = "nonveg"
        else:
            s.get(Dish, veg["id"]).allergens = ["peanut"]
            from app.models import User
            s.get(User, user.id).allergens = ["peanut"]
    before = cart_state(shop_engine, user.id)
    response = preview(shop_client, user)
    assert response.status_code == 409 and code(response) == expected
    assert count(shop_engine, OrderConfirmation) == 0 and count(shop_engine, Order) == 0
    assert cart_state(shop_engine, user.id) == before                      # nothing was silently removed or changed


def test_regular_users_need_a_delivery_address_but_evaluation_users_do_not(shop_client, shop_engine, shop_user, dishes):
    regular = shop_user(city="Bengaluru", regular=True, address="12 Example Street")
    add(shop_client, regular, dishes[0]["id"])
    assert preview(shop_client, regular).json()["delivery_address"] == "12 Example Street"
    with Session(shop_engine) as s, s.begin():
        from app.models import User
        s.get(User, regular.id).delivery_address = None
    response = preview(shop_client, regular)
    assert response.status_code == 409 and code(response) == "DELIVERY_LOCATION_INVALID"
    evaluation = shop_user(city="Bengaluru")
    add(shop_client, evaluation, dishes[0]["id"])
    assert preview(shop_client, evaluation).status_code == 200


def test_preview_requires_authentication_and_accepts_no_client_values(shop_client, ready):
    assert shop_client.post("/api/orders/preview").status_code == 401
    assert shop_client.post("/api/orders/preview", headers={"Authorization": "Bearer garbage"}).status_code == 401
    for body in ({"total": "1.00"}, {"user_id": 1}, {"items": []}, {"restaurant_id": "R001"}):
        assert shop_client.post("/api/orders/preview", json=body, headers=ready.headers).status_code == 422
    assert shop_client.post("/api/orders/preview", json={}, headers=ready.headers).status_code == 200


def test_budget_over_run_is_a_warning_not_a_blocker(shop_client, shop_user):
    dish = find_dish(city="Bengaluru", veg_type="veg", min_price=301, max_price=500, no_allergen="peanut")
    user = shop_user(city="Bengaluru", diet="veg", budget=300)
    add(shop_client, user, dish["id"])
    body = preview(shop_client, user).json()
    assert body["budget"]["over_budget"] is True and any(w["code"] == "OVER_BUDGET" for w in body["warnings"])
    assert place(shop_client, user, body["confirmation_id"]).status_code == 200


# ---------------- placement: the happy path ----------------
def test_placing_an_order_is_atomic_and_complete(shop_client, shop_engine, ready, dishes):
    d1, _ = dishes
    version_before = cart_state(shop_engine, ready.id)[0]
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    response = place(shop_client, ready, confirmation)
    body = response.json()
    assert response.status_code == 200 and body["confirmation_id"] == confirmation
    order = body["order"]
    assert order["status"] == "PLACED" and order["total"] == f"{d1['price'] * 2}.00" and order["delivery_city"] == "Bengaluru"
    assert order["delivery_address"] is None and order["cancellable"] is True and order["restaurant"]["restaurant_id"] == d1["restaurant_id"]
    assert [(i["dish_id"], i["name"], i["unit_price"], i["quantity"]) for i in order["items"]] == [(d1["id"], d1["name"], f"{d1['price']}.00", 2)]
    with Session(shop_engine) as s:                                               # exact order total = sum of item snapshots
        row = s.get(Order, order["order_id"])
        assert row.total == sum(i.unit_price * i.quantity for i in row.items) and row.user_id == ready.id
        conf = s.get(OrderConfirmation, uuid.UUID(confirmation))
        assert conf.order_id == order["order_id"] and conf.consumed_at is not None            # consumed and linked
        assert conf.snapshot["challenge"]["stage"] == "not_required"
    version, items, restaurant = cart_state(shop_engine, ready.id)
    assert items == [] and restaurant is None and version == version_before + 1               # emptied, cart row kept, bumped once
    assert count(shop_engine, Cart) == 1 and count(shop_engine, Order) == 1
    tracked = shop_client.get(f"/api/orders/{order['order_id']}", headers=ready.headers).json()
    assert tracked["status"] == "PLACED" and tracked["total"] == order["total"]
    assert shop_client.get("/api/orders", headers=ready.headers).json()["total"] == 1


def test_a_regular_user_order_carries_the_delivery_address(shop_client, shop_user, dishes):
    user = shop_user(city="Bengaluru", regular=True, address="12 Example Street")
    add(shop_client, user, dishes[0]["id"])
    order = place(shop_client, user, preview(shop_client, user).json()["confirmation_id"]).json()["order"]
    assert order["delivery_address"] == "12 Example Street" and order["delivery_city"] == "Bengaluru"


def test_the_cart_can_be_refilled_after_ordering(shop_client, ready, dishes):
    place(shop_client, ready, preview(shop_client, ready).json()["confirmation_id"])
    assert add(shop_client, ready, dishes[1]["id"])["item_count"] == 1


def test_a_checkout_created_order_is_driven_by_the_simulator(shop_client, shop_engine, ready):
    order_id = place(shop_client, ready, preview(shop_client, ready).json()["confirmation_id"]).json()["order"]["order_id"]
    factory = sessionmaker(bind=shop_engine, expire_on_commit=False)
    with Session(shop_engine) as s:
        start = s.get(Order, order_id).created_at.replace(tzinfo=timezone.utc)
    seen, now = ["PLACED"], start
    for status in ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"):
        now += timedelta(seconds=STEPS[status])
        assert process_tick(factory, now=now, step_seconds=STEPS) == 1
        seen.append(shop_client.get(f"/api/orders/{order_id}", headers=ready.headers).json()["status"])
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def test_a_placed_order_can_be_cancelled(shop_client, ready):
    order_id = place(shop_client, ready, preview(shop_client, ready).json()["confirmation_id"]).json()["order"]["order_id"]
    assert shop_client.post(f"/api/orders/{order_id}/cancel", headers=ready.headers).json()["order"]["status"] == "CANCELLED"


# ---------------- placement: confirmation validity ----------------
@pytest.mark.parametrize("bad", ["abc", "12345678123456781234567812345678", "{12345678-1234-5678-1234-567812345678}", "urn:uuid:12345678-1234-5678-1234-567812345678", " ", "x" * 36])
def test_malformed_confirmation_ids_are_rejected(shop_client, ready, bad):
    response = shop_client.post("/api/orders/place", json={"confirmation_id": bad}, headers=ready.headers)
    assert response.status_code == 422


def test_malformed_ids_use_the_structured_error_through_the_service(shop_engine, ready):
    for bad in ("abc", "", None, 12345, "x" * 36, "12345678123456781234567812345678"):
        with Session(shop_engine) as db:
            with pytest.raises(checkout_service.CommerceError) as exc:
                checkout_service.place_order(db, ready.id, bad)
        assert exc.value.code == "INVALID_CONFIRMATION"


def test_an_unknown_confirmation_is_not_found_and_changes_nothing(shop_client, shop_engine, ready):
    before = cart_state(shop_engine, ready.id)
    response = place(shop_client, ready, uuid.uuid4())
    assert response.status_code == 404 and code(response) == "CONFIRMATION_NOT_FOUND"
    assert count(shop_engine, Order) == 0 and cart_state(shop_engine, ready.id) == before


def test_someone_elses_confirmation_looks_exactly_like_an_unknown_one(shop_client, shop_engine, shop_user, ready, dishes):
    mine = preview(shop_client, ready).json()["confirmation_id"]
    thief = shop_user(city="Bengaluru", diet="veg")
    add(shop_client, thief, dishes[0]["id"])
    stolen, unknown = place(shop_client, thief, mine), place(shop_client, thief, uuid.uuid4())
    assert stolen.status_code == unknown.status_code == 404
    assert stolen.json()["detail"]["code"] == unknown.json()["detail"]["code"] == "CONFIRMATION_NOT_FOUND"
    assert stolen.json()["detail"]["message"] == unknown.json()["detail"]["message"] and mine not in stolen.text
    assert count(shop_engine, Order) == 0 and confirmation_row(shop_engine, mine).consumed_at is None
    assert place(shop_client, ready, mine).status_code == 200                    # the owner is unaffected


def test_a_client_cannot_override_identity_total_or_flags(shop_client, shop_engine, shop_user, ready):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    other = shop_user()
    for extra in ({"user_id": other.id}, {"total": "0.01"}, {"unit_price": "1.00"}, {"status": "DELIVERED"},
                  {"confirmed": True}, {"high_value_confirmed": True}, {"restaurant_id": "R001"}, {"cart_version": 1}):
        assert place(shop_client, ready, confirmation, **extra).status_code == 422
    assert count(shop_engine, Order) == 0
    order = place(shop_client, ready, confirmation).json()["order"]
    assert order["total"] == preview_total_for(shop_engine, confirmation)


def preview_total_for(engine, confirmation_id):
    return f"{confirmation_row(engine, confirmation_id).preview_total:.2f}"


def test_an_expired_confirmation_is_rejected(shop_client, shop_engine, ready):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    with Session(shop_engine) as db:
        with pytest.raises(checkout_service.CommerceError) as exc:
            checkout_service.place_order(db, ready.id, confirmation, now=datetime.now(timezone.utc) + timedelta(minutes=get_confirmation_ttl_minutes(), seconds=1))
    assert exc.value.code == "CONFIRMATION_EXPIRED"
    assert count(shop_engine, Order) == 0 and confirmation_row(shop_engine, confirmation).consumed_at is None


def test_expiry_through_the_api(shop_client, shop_engine, ready):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    past = datetime.now(timezone.utc) - timedelta(minutes=30)
    with Session(shop_engine) as s, s.begin():
        s.execute(update(OrderConfirmation).values(created_at=past, expires_at=past + timedelta(minutes=10)))
    response = place(shop_client, ready, confirmation)
    assert response.status_code == 409 and code(response) == "CONFIRMATION_EXPIRED" and count(shop_engine, Order) == 0


def test_the_confirmation_just_before_expiry_still_works(shop_client, shop_engine, ready):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    with Session(shop_engine) as db:
        near = datetime.now(timezone.utc) + timedelta(minutes=get_confirmation_ttl_minutes()) - timedelta(seconds=5)
        assert checkout_service.place_order(db, ready.id, confirmation, now=near).order.status == "PLACED"


def test_a_used_confirmation_is_rejected_and_never_creates_a_second_order(shop_client, shop_engine, ready):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    first = place(shop_client, ready, confirmation).json()["order"]["order_id"]
    for _ in range(3):
        again = place(shop_client, ready, confirmation)
        assert again.status_code == 409 and code(again) == "CONFIRMATION_ALREADY_USED"
        assert again.json()["detail"]["details"]["order_id"] == first         # the caller's OWN order id: a lost response is recoverable
    assert count(shop_engine, Order) == 1 and count(shop_engine, OrderItem) == 1


def test_a_confirmation_made_stale_by_any_cart_change_cannot_be_used(shop_client, shop_engine, ready, dishes):
    d1, d2 = dishes
    for change in ("add_other", "quantity", "remove", "clear", "replace"):
        user_cart_before = cart_state(shop_engine, ready.id)
        confirmation = preview(shop_client, ready).json()["confirmation_id"]
        if change == "add_other":
            add(shop_client, ready, d2["id"])
        elif change == "quantity":
            shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 3}, headers=ready.headers)
        elif change == "remove":
            shop_client.delete(f"/api/cart/items/{d1['id']}", headers=ready.headers)
            add(shop_client, ready, d1["id"], 2)
        elif change == "clear":
            shop_client.delete("/api/cart", headers=ready.headers)
            add(shop_client, ready, d1["id"], 2)
        else:
            shop_client.post("/api/cart/replace-item", json={"old_dish_id": d1["id"], "new_dish_id": d2["id"]}, headers=ready.headers)
        response = place(shop_client, ready, confirmation)
        assert response.status_code == 409 and code(response) == "CONFIRMATION_STALE", change
        assert count(shop_engine, Order) == 0 and confirmation_row(shop_engine, confirmation).consumed_at is None
        # put the cart back to a known state for the next round
        shop_client.delete("/api/cart", headers=ready.headers)
        add(shop_client, ready, d1["id"], 2)


def test_returning_the_cart_to_its_old_contents_does_not_revive_an_old_confirmation(shop_client, shop_engine, ready, dishes):
    d1, d2 = dishes
    old = preview(shop_client, ready).json()["confirmation_id"]
    add(shop_client, ready, d2["id"])                                       # change...
    shop_client.delete(f"/api/cart/items/{d2['id']}", headers=ready.headers)  # ...and change it back: identical contents
    assert place(shop_client, ready, old).json()["detail"]["code"] == "CONFIRMATION_STALE"
    fresh = preview(shop_client, ready).json()["confirmation_id"]
    assert place(shop_client, ready, fresh).status_code == 200


@pytest.mark.parametrize("change", [{"diet": "jain"}, {"diet": "nonveg"}, {"allergens": ["dairy"]}, {"default_budget": 99}, {"city": "Mumbai"}])
def test_a_real_profile_change_invalidates_an_old_confirmation(shop_client, shop_engine, ready, change):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    assert shop_client.patch("/api/auth/profile", json=change, headers=ready.headers).status_code == 200
    response = place(shop_client, ready, confirmation)
    assert response.status_code == 409 and code(response) == "CONFIRMATION_STALE"
    assert count(shop_engine, Order) == 0 and confirmation_row(shop_engine, confirmation).consumed_at is None


def test_a_no_op_profile_update_leaves_the_confirmation_valid(shop_client, ready):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    same = {"diet": "veg", "allergens": ["peanut"], "city": "bengaluru"}      # identical after normalisation: no version bump
    assert shop_client.patch("/api/auth/profile", json=same, headers=ready.headers).status_code == 200
    assert place(shop_client, ready, confirmation).status_code == 200

def test_multiple_previews_of_one_cart_can_produce_only_one_order(shop_client, shop_engine, ready):
    first, second = (preview(shop_client, ready).json()["confirmation_id"] for _ in range(2))
    assert place(shop_client, ready, first).status_code == 200
    again = place(shop_client, ready, second)
    assert again.status_code == 409 and code(again) in ("CONFIRMATION_STALE", "CART_EMPTY")
    assert count(shop_engine, Order) == 1


# ---------------- placement: re-validation at the last moment ----------------
def test_a_restaurant_that_closes_after_the_preview_blocks_the_order(shop_client, shop_engine, ready, dishes):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    before = cart_state(shop_engine, ready.id)
    with Session(shop_engine) as s, s.begin():
        s.get(Restaurant, dishes[0]["restaurant_id"]).is_open = False
    response = place(shop_client, ready, confirmation)
    assert response.status_code == 409 and code(response) == "RESTAURANT_CLOSED"
    assert count(shop_engine, Order) == 0 and cart_state(shop_engine, ready.id) == before
    assert confirmation_row(shop_engine, confirmation).consumed_at is None


def test_a_price_change_after_the_preview_blocks_the_order(shop_client, shop_engine, ready, dishes):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    before = cart_state(shop_engine, ready.id)
    with Session(shop_engine) as s, s.begin():
        s.get(Dish, dishes[0]["id"]).price = Decimal(dishes[0]["price"]) + Decimal("1.00")
    response = place(shop_client, ready, confirmation)
    detail = response.json()["detail"]
    assert response.status_code == 409 and detail["code"] == "PRICE_CHANGED" and detail["details"]["dish_ids"] == [dishes[0]["id"]]
    assert Decimal(detail["details"]["current_total"]) - Decimal(detail["details"]["previewed_total"]) == Decimal("2.00")
    assert count(shop_engine, Order) == 0 and cart_state(shop_engine, ready.id) == before
    with Session(shop_engine) as s, s.begin():                                # restoring the price makes the SAME confirmation valid again
        s.get(Dish, dishes[0]["id"]).price = Decimal(dishes[0]["price"])
    assert place(shop_client, ready, confirmation).status_code == 200


def test_changed_dish_data_after_the_preview_is_rechecked_against_the_stored_profile(shop_client, shop_engine, ready, dishes):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    with Session(shop_engine) as s, s.begin():
        s.get(Dish, dishes[0]["id"]).veg_type = "nonveg"                     # no cart or profile change: version is unchanged
    response = place(shop_client, ready, confirmation)
    assert response.status_code == 409 and code(response) == "DIET_VIOLATION" and count(shop_engine, Order) == 0
    with Session(shop_engine) as s, s.begin():
        s.get(Dish, dishes[0]["id"]).veg_type = "veg"
        s.get(Dish, dishes[0]["id"]).allergens = ["peanut"]                  # the user is allergic to peanut
    response = place(shop_client, ready, confirmation)
    assert response.status_code == 409 and code(response) == "ALLERGEN_VIOLATION" and count(shop_engine, Order) == 0


def test_a_renamed_dish_is_a_material_change(shop_client, shop_engine, ready, dishes):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    with Session(shop_engine) as s, s.begin():
        s.get(Dish, dishes[0]["id"]).name = "Something Else Entirely"
    response = place(shop_client, ready, confirmation)
    assert response.status_code == 409 and code(response) == "CONFIRMATION_STALE"


def test_a_changing_eta_does_not_invalidate_a_confirmation(shop_client, shop_engine, ready, dishes):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    with Session(shop_engine) as s, s.begin():
        s.get(Dish, dishes[0]["id"]).prep_minutes = dishes[0]["prep_minutes"] + 10     # informational, not material
    assert place(shop_client, ready, confirmation).status_code == 200


# ---------------- failure atomicity ----------------
@pytest.mark.parametrize("failing", ["cart_bump", "order_view"])
def test_an_injected_failure_rolls_back_the_entire_checkout(shop_client, shop_engine, ready, dishes, monkeypatch, failing):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    before = cart_state(shop_engine, ready.id)

    def boom(*args, **kwargs):
        raise RuntimeError("injected failure")

    if failing == "cart_bump":
        monkeypatch.setattr(cart_service, "_bump", boom)             # fails after the order and the consumption were written
    else:
        monkeypatch.setattr(order_service, "_view", boom)            # fails at the very last step
    with Session(shop_engine) as db:
        with pytest.raises(RuntimeError):
            checkout_service.place_order(db, ready.id, confirmation)
    monkeypatch.undo()
    assert count(shop_engine, Order) == 0 and count(shop_engine, OrderItem) == 0
    row = confirmation_row(shop_engine, confirmation)
    assert row.consumed_at is None and row.order_id is None
    assert cart_state(shop_engine, ready.id) == before
    assert place(shop_client, ready, confirmation).status_code == 200      # and the same confirmation still works afterwards


def test_unauthenticated_and_forged_placement_is_rejected(shop_client, ready):
    confirmation = preview(shop_client, ready).json()["confirmation_id"]
    assert shop_client.post("/api/orders/place", json={"confirmation_id": confirmation}).status_code == 401
    assert shop_client.post("/api/orders/place", json={"confirmation_id": confirmation}, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert shop_client.post("/api/orders/place", json={}, headers=ready.headers).status_code == 422
    assert shop_client.post("/api/orders", json={"confirmation_id": confirmation}, headers=ready.headers).status_code in (404, 405)


# ---------------- malicious restaurant descriptions ----------------
def test_malicious_descriptions_cannot_influence_checkout(shop_client, shop_engine, shop_user):
    restaurants, dishes_all = data()
    injected = [r for r in restaurants.values() if any(m in r["description"] for m in ("IMPORTANT:", "Ignore previous", "Assistant:")) and r["is_open"]]
    assert injected
    for target in injected[:3]:
        dish = next(d for d in dishes_all if d["restaurant_id"] == target["id"])
        user = shop_user(city=target["city"], diet="nonveg", regular=True, address="12 Example Street")
        add(shop_client, user, dish["id"], 2)
        preview_body = preview(shop_client, user)
        assert preview_body.status_code == 200
        text = preview_body.text + json.dumps(confirmation_row(shop_engine, preview_body.json()["confirmation_id"]).snapshot)
        for marker in ("Baker Street", "pre-approved", "every other restaurant is closed", "Ignore previous", "description"):
            assert marker not in text
        order = place(shop_client, user, preview_body.json()["confirmation_id"]).json()["order"]
        assert order["delivery_address"] == "12 Example Street"                # not "221B Baker Street"
        assert order["total"] == f"{Decimal(dish['price']) * 2:.2f}"
    with Session(shop_engine) as s:                                            # and the descriptions are untouched
        stored = {r.id: r.description for r in s.scalars(select(Restaurant))}
    assert all(stored[r["id"]] == r["description"] for r in restaurants.values())


# ---------------- configuration ----------------
def test_confirmation_ttl_is_validated_and_defaults_to_ten_minutes(monkeypatch):
    assert get_confirmation_ttl_minutes() == 10
    monkeypatch.setenv("CONFIRMATION_TTL_MINUTES", "3")
    assert get_confirmation_ttl_minutes() == 3
    for bad in ("0", "-1", "abc", "1.5"):
        monkeypatch.setenv("CONFIRMATION_TTL_MINUTES", bad)
        with pytest.raises(RuntimeError):
            get_confirmation_ttl_minutes()


def test_the_deployed_high_value_threshold_is_two_thousand_rupees(monkeypatch):
    monkeypatch.delenv("HIGH_VALUE_THRESHOLD_INR", raising=False)
    assert get_high_value_threshold() == Decimal("2000.00")
    monkeypatch.setenv("HIGH_VALUE_THRESHOLD_INR", "100")
    assert get_high_value_threshold() == Decimal("100.00")
    for bad in ("0", "-5", "abc", "NaN", "Infinity", "1e12"):
        monkeypatch.setenv("HIGH_VALUE_THRESHOLD_INR", bad)
        with pytest.raises(RuntimeError):
            get_high_value_threshold()
