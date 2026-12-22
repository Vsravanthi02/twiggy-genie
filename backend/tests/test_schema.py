"""Schema constraint tests (SQLite, foreign keys ON). They check what the DATABASE rejects.

Limits: SQLite is not PostgreSQL. It does not prove row locking, concurrency, exact NUMERIC behaviour,
jsonb/uuid types or timezone handling; those need the PostgreSQL integration tests planned for later.
"""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import insert, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    CANCELLABLE_STATUSES, ORDER_STATUSES, Cart, CartItem, Dish, Order, OrderConfirmation, OrderItem, User,
)

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def make_user(session, email="a@example.com", **kw) -> User:
    kw.setdefault("password_hash", "hash")
    kw.setdefault("diet", "veg")
    user = User(email=email, **kw)
    session.add(user)
    session.flush()
    return user


def make_cart(session, user) -> Cart:
    cart = Cart(user_id=user.id, restaurant_id="R001")
    session.add(cart)
    session.flush()
    return cart


def make_order(session, user, **kw) -> Order:
    kw.setdefault("restaurant_id", "R001")
    kw.setdefault("total", Decimal("686.00"))
    kw.setdefault("eta_minutes", 35)
    kw.setdefault("delivery_city", "Bengaluru")
    order = Order(user_id=user.id, **kw)
    session.add(order)
    session.flush()
    return order


def make_confirmation(session, user, cart, **kw) -> OrderConfirmation:
    kw.setdefault("cart_version", 1)
    kw.setdefault("restaurant_id", "R001")
    kw.setdefault("preview_total", Decimal("686.00"))
    kw.setdefault("snapshot", {"items": [{"dish_id": "D0001", "unit_price": "343.00", "quantity": 2}]})
    kw.setdefault("requires_high_value_confirmation", False)
    kw.setdefault("created_at", NOW)
    kw.setdefault("expires_at", NOW + timedelta(minutes=10))
    conf = OrderConfirmation(user_id=user.id, cart_id=cart.id, **kw)
    session.add(conf)
    session.flush()
    return conf


def rejected(session, fn):
    """The statement must fail with IntegrityError. Uses a savepoint so the session stays usable."""
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            fn()


# ---------------- users ----------------
@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_all_four_diets_accepted(session, diet):
    assert make_user(session, diet=diet).diet == diet


@pytest.mark.parametrize("diet", ["vegan", "VEG", "egg", ""])
def test_invalid_diet_rejected(session, diet):
    rejected(session, lambda: make_user(session, diet=diet))


def test_missing_diet_rejected(session):
    rejected(session, lambda: session.add(User(email="x@example.com", password_hash="h")) or session.flush())


def test_normal_user_requires_password_hash(session):
    rejected(session, lambda: make_user(session, password_hash=None, is_eval=False))


def test_eval_user_may_be_passwordless_and_defaults(session):
    user = make_user(session, email="eval-1@example.com", password_hash=None, is_eval=True, city="Bengaluru")
    session.refresh(user)
    assert user.password_hash is None and user.is_eval is True
    assert user.allergens == [] and user.delivery_address is None and user.lat is None and user.lng is None


def test_is_eval_defaults_false(session):
    user = make_user(session)
    session.refresh(user)
    assert user.is_eval is False


def test_email_must_be_lowercase(session):
    rejected(session, lambda: make_user(session, email="Mixed@Example.com"))


def test_duplicate_email_rejected(session):
    make_user(session, email="dup@example.com")
    rejected(session, lambda: make_user(session, email="dup@example.com"))


@pytest.mark.parametrize("lat,lng,ok", [
    (12.9, 77.6, True), (None, None, True), (12.9, None, False), (None, 77.6, False),
    (91, 0, False), (-91, 0, False), (0, 181, False), (0, -181, False),
])
def test_coordinates_pairing_and_range(session, lat, lng, ok):
    if ok:
        make_user(session, lat=lat, lng=lng)
    else:
        rejected(session, lambda: make_user(session, lat=lat, lng=lng))


@pytest.mark.parametrize("budget,ok", [(Decimal("500"), True), (None, True), (Decimal("0"), False), (Decimal("-1"), False)])
def test_default_budget_must_be_positive(session, budget, ok):
    if ok:
        make_user(session, default_budget=budget)
    else:
        rejected(session, lambda: make_user(session, default_budget=budget))


def test_null_allergens_rejected_by_database(session):
    # Raw SQL: the ORM would replace None with the column default, so test the database constraint directly.
    sql = text("insert into users (email, password_hash, diet, allergens) values ('n@example.com', 'h', 'veg', NULL)")
    rejected(session, lambda: session.execute(sql))


def test_allergens_roundtrip_and_no_shared_default(session):
    a = make_user(session, email="a1@example.com", allergens=["peanut", "dairy"])
    b = make_user(session, email="b1@example.com")
    c = make_user(session, email="c1@example.com")
    session.expire_all()
    assert a.allergens == ["peanut", "dairy"] and b.allergens == [] and b.allergens is not c.allergens


# ---------------- carts ----------------
def test_cart_version_defaults_to_one_and_persists(session):
    cart = make_cart(session, make_user(session))
    session.refresh(cart)
    assert cart.version == 1 and cart.created_at is not None
    cart.version = 3
    session.flush()
    session.expire_all()
    assert cart.version == 3


def test_cart_version_must_be_positive(session):
    user = make_user(session)
    rejected(session, lambda: session.add(Cart(user_id=user.id, version=0)) or session.flush())


def test_one_cart_per_user(session):
    user = make_user(session)
    make_cart(session, user)
    rejected(session, lambda: make_cart(session, user))


def test_cart_item_quantity_must_be_positive(session):
    cart = make_cart(session, make_user(session))
    rejected(session, lambda: session.add(CartItem(cart_id=cart.id, dish_id="D0001", quantity=0)) or session.flush())


def test_duplicate_cart_item_rejected(session):
    cart = make_cart(session, make_user(session))
    session.add(CartItem(cart_id=cart.id, dish_id="D0001", quantity=1))
    session.flush()
    rejected(session, lambda: session.add(CartItem(cart_id=cart.id, dish_id="D0001", quantity=2)) or session.flush())


# ---------------- orders ----------------
@pytest.mark.parametrize("status", ORDER_STATUSES)
def test_valid_order_statuses(session, status):
    assert make_order(session, make_user(session), status=status).status == status


@pytest.mark.parametrize("status", ["placed", "SHIPPED", "", "Accepted"])
def test_invalid_order_status_rejected(session, status):
    user = make_user(session)
    rejected(session, lambda: make_order(session, user, status=status))


def test_status_constants():
    assert ORDER_STATUSES == ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED")
    assert CANCELLABLE_STATUSES == ("PLACED", "ACCEPTED")


def test_order_defaults_to_placed(session):
    order = make_order(session, make_user(session))
    session.refresh(order)
    assert order.status == "PLACED"


def test_order_total_and_eta_nonnegative(session):
    user = make_user(session)
    rejected(session, lambda: make_order(session, user, total=Decimal("-0.01")))
    rejected(session, lambda: make_order(session, user, eta_minutes=-1))


def test_order_requires_city_but_not_address(session):
    user = make_user(session)
    order = make_order(session, user, delivery_address=None)
    assert order.delivery_address is None
    rejected(session, lambda: make_order(session, user, delivery_city=None))


def test_order_item_quantity_and_price_checks(session):
    order = make_order(session, make_user(session))
    rejected(session, lambda: session.add(
        OrderItem(order_id=order.id, dish_id="D0001", name="x", unit_price=Decimal("1"), quantity=0)) or session.flush())
    rejected(session, lambda: session.add(
        OrderItem(order_id=order.id, dish_id="D0001", name="x", unit_price=Decimal("-1"), quantity=1)) or session.flush())


def test_duplicate_order_item_rejected(session):
    order = make_order(session, make_user(session))
    session.add(OrderItem(order_id=order.id, dish_id="D0001", name="x", unit_price=Decimal("1"), quantity=1))
    session.flush()
    rejected(session, lambda: session.add(
        OrderItem(order_id=order.id, dish_id="D0001", name="y", unit_price=Decimal("2"), quantity=1)) or session.flush())


def test_order_items_are_historical_snapshots(session):
    """Two dosas at Rs 343; later the menu price and name change; the order must still say Rs 686."""
    user = make_user(session)
    order = make_order(session, user, total=Decimal("686.00"))
    dish = session.get(Dish, "D0001")
    session.add(OrderItem(order_id=order.id, dish_id=dish.id, name=dish.name, unit_price=dish.price, quantity=2))
    session.flush()
    original_name = dish.name

    dish.price = Decimal("500.00")
    dish.name = "Renamed Dosa"
    user.delivery_address = "New address"
    session.flush()
    session.expire_all()

    item = session.get(Order, order.id).items[0]
    assert item.name == original_name and item.unit_price == Decimal("343.00")
    assert item.unit_price * item.quantity == Decimal("686.00")
    assert session.get(Order, order.id).delivery_address is None  # snapshot independent of later profile edits


# ---------------- foreign keys ----------------
def test_foreign_keys_are_enforced(session):
    user = make_user(session)
    cart = make_cart(session, user)
    rejected(session, lambda: session.add(CartItem(cart_id=cart.id, dish_id="D9999", quantity=1)) or session.flush())
    rejected(session, lambda: session.add(Cart(user_id=99999)) or session.flush())
    rejected(session, lambda: make_order(session, user, restaurant_id="R999"))
    rejected(session, lambda: session.add(Dish(
        id="DX", restaurant_id="R999", name="n", veg_type="veg", jain_friendly=False, spice_level=1,
        allergens=[], price=Decimal("1"), prep_minutes=5, rating=4.0)) or session.flush())


# ---------------- order confirmations ----------------
def test_confirmation_persists_with_decimal_safe_snapshot(session):
    user = make_user(session)
    conf = make_confirmation(session, user, make_cart(session, user))
    session.expire_all()
    stored = session.get(OrderConfirmation, conf.id)
    assert isinstance(stored.id, uuid.UUID) and stored.cart_version == 1
    assert stored.preview_total == Decimal("686.00")
    assert stored.snapshot["items"][0]["unit_price"] == "343.00"  # money stored as a string, not a float
    assert stored.consumed_at is None and stored.order_id is None and stored.requires_high_value_confirmation is False


def test_confirmation_ids_are_unique_and_random(session):
    user = make_user(session)
    cart = make_cart(session, user)
    a, b = make_confirmation(session, user, cart), make_confirmation(session, user, cart)
    assert a.id != b.id
    # Insert the same primary key with Core (bypasses the ORM identity map) so the DATABASE must reject it.
    duplicate = insert(OrderConfirmation.__table__).values(
        id=a.id, user_id=user.id, cart_id=cart.id, cart_version=1, restaurant_id="R001",
        preview_total=Decimal("1"), snapshot={}, requires_high_value_confirmation=False,
        created_at=NOW, expires_at=NOW + timedelta(minutes=10),
    )
    rejected(session, lambda: session.execute(duplicate))


@pytest.mark.parametrize("field", [
    "cart_version", "restaurant_id", "preview_total", "snapshot", "requires_high_value_confirmation", "expires_at",
])
def test_confirmation_required_fields(session, field):
    user = make_user(session)
    cart = make_cart(session, user)
    rejected(session, lambda: make_confirmation(session, user, cart, **{field: None}))


def test_confirmation_cart_version_and_total_checks(session):
    user = make_user(session)
    cart = make_cart(session, user)
    rejected(session, lambda: make_confirmation(session, user, cart, cart_version=0))
    rejected(session, lambda: make_confirmation(session, user, cart, preview_total=Decimal("-1")))


def test_confirmation_expiry_must_be_after_creation(session):
    user = make_user(session)
    cart = make_cart(session, user)
    rejected(session, lambda: make_confirmation(session, user, cart, expires_at=NOW))
    rejected(session, lambda: make_confirmation(session, user, cart, expires_at=NOW - timedelta(minutes=1)))


def test_confirmation_user_must_own_the_cart(session):
    owner = make_user(session, email="owner@example.com")
    other = make_user(session, email="other@example.com")
    cart = make_cart(session, owner)
    rejected(session, lambda: session.add(OrderConfirmation(
        user_id=other.id, cart_id=cart.id, cart_version=1, restaurant_id="R001", preview_total=Decimal("1"),
        snapshot={}, requires_high_value_confirmation=False, created_at=NOW, expires_at=NOW + timedelta(minutes=10),
    )) or session.flush())


def test_confirmation_consumption_state_is_consistent(session):
    user = make_user(session)
    cart = make_cart(session, user)
    order = make_order(session, user)
    rejected(session, lambda: make_confirmation(session, user, cart, consumed_at=NOW))  # consumed without order
    rejected(session, lambda: make_confirmation(session, user, cart, order_id=order.id))  # order without consumed_at
    ok = make_confirmation(session, user, cart, consumed_at=NOW, order_id=order.id)
    assert ok.order_id == order.id


def test_one_order_cannot_be_linked_to_two_confirmations(session):
    user = make_user(session)
    cart = make_cart(session, user)
    order = make_order(session, user)
    make_confirmation(session, user, cart, consumed_at=NOW, order_id=order.id)
    rejected(session, lambda: make_confirmation(session, user, cart, consumed_at=NOW, order_id=order.id))


def test_confirmation_requires_existing_order(session):
    user = make_user(session)
    cart = make_cart(session, user)
    rejected(session, lambda: make_confirmation(session, user, cart, consumed_at=NOW, order_id=424242))
