"""Order history, tracking and cancellation. Orders are created as fixtures directly in the test database:
public order placement does not exist until Phase 4, and no test (or route) creates orders through the API."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import CANCELLABLE_STATUSES, ORDER_STATUSES, Dish, Order, OrderItem

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
DEFAULT_ITEMS = [("D0001", "Mysore Masala Dosa", Decimal("343.00"), 2), ("D0002", "Chettinad Chicken", Decimal("286.00"), 1)]


def make_order(engine, user_id, *, status="PLACED", items=None, created_at=T0, updated_at=None, restaurant_id="R001",
               delivery_city="Bengaluru", delivery_address="12 Example Street", eta_minutes=40):
    items = DEFAULT_ITEMS if items is None else items
    with Session(engine) as s, s.begin():
        order = Order(
            user_id=user_id, restaurant_id=restaurant_id, status=status, total=sum(p * q for _, _, p, q in items),
            eta_minutes=eta_minutes, delivery_city=delivery_city, delivery_address=delivery_address,
            created_at=created_at, updated_at=updated_at or created_at,
        )
        s.add(order)
        s.flush()
        for dish_id, name, price, qty in items:
            s.add(OrderItem(order_id=order.id, dish_id=dish_id, name=name, unit_price=price, quantity=qty))
        return order.id


def get(client, user, order_id):
    return client.get(f"/api/orders/{order_id}", headers=user.headers)


def cancel(client, user, order_id):
    return client.post(f"/api/orders/{order_id}/cancel", headers=user.headers)


# ---------------- history ----------------
def test_history_is_newest_first_with_a_stable_tiebreak(shop_client, shop_user, shop_engine):
    user = shop_user()
    old = make_order(shop_engine, user.id, created_at=T0)
    tie_a = make_order(shop_engine, user.id, created_at=T0 + timedelta(hours=1))
    tie_b = make_order(shop_engine, user.id, created_at=T0 + timedelta(hours=1))
    newest = make_order(shop_engine, user.id, created_at=T0 + timedelta(hours=2))
    body = shop_client.get("/api/orders", headers=user.headers).json()
    assert [o["order_id"] for o in body["orders"]] == [newest, tie_b, tie_a, old] and body["total"] == 4


def test_history_pagination_and_isolation(shop_client, shop_user, shop_engine):
    a, b = shop_user(), shop_user()
    mine = [make_order(shop_engine, a.id, created_at=T0 + timedelta(minutes=i)) for i in range(5)]
    theirs = make_order(shop_engine, b.id)
    pages = []
    for offset in (0, 2, 4):
        body = shop_client.get("/api/orders", params={"limit": 2, "offset": offset}, headers=a.headers).json()
        assert body["total"] == 5
        pages += [o["order_id"] for o in body["orders"]]
    assert pages == list(reversed(mine)) and theirs not in pages
    assert [o["order_id"] for o in shop_client.get("/api/orders", headers=b.headers).json()["orders"]] == [theirs]
    assert shop_client.get("/api/orders", params={"limit": 0}, headers=a.headers).status_code == 422


def test_history_for_a_new_user_is_empty(shop_client, shop_user):
    assert shop_client.get("/api/orders", headers=shop_user().headers).json() == {"orders": [], "total": 0, "limit": 20, "offset": 0}


def test_orders_are_historical_snapshots_not_live_menu_data(shop_client, shop_user, shop_engine):
    user = shop_user()
    order_id = make_order(shop_engine, user.id, items=[("D0001", "Mysore Masala Dosa", Decimal("120.00"), 2)], delivery_city="Bengaluru", delivery_address="Old address")
    with Session(shop_engine) as s, s.begin():
        dish = s.get(Dish, "D0001")
        dish.price, dish.name = Decimal("150.00"), "Renamed Dosa"
    body = get(shop_client, user, order_id).json()
    assert body["items"][0]["name"] == "Mysore Masala Dosa" and body["items"][0]["unit_price"] == "120.00"
    assert body["items"][0]["line_total"] == "240.00" and body["total"] == "240.00"       # not 300
    listed = shop_client.get("/api/orders", headers=user.headers).json()["orders"][0]
    assert listed["total"] == "240.00" and listed["items"][0]["unit_price"] == "120.00"


# ---------------- tracking ----------------
def test_tracking_returns_the_stored_snapshot(shop_client, shop_user, shop_engine):
    user = shop_user()
    order_id = make_order(shop_engine, user.id, eta_minutes=45, delivery_address=None)
    body = get(shop_client, user, order_id).json()
    assert body["order_id"] == order_id and body["status"] == "PLACED" and body["restaurant"]["restaurant_id"] == "R001"
    assert body["restaurant"]["name"] == "Chaat Hub 1"
    assert [(i["dish_id"], i["quantity"]) for i in body["items"]] == [("D0001", 2), ("D0002", 1)]
    assert body["total"] == "972.00" and body["delivery_city"] == "Bengaluru" and body["delivery_address"] is None
    assert body["eta_minutes"] == 45 and body["estimated_delivery_at"].startswith("2026-01-01T12:45:00")
    assert body["created_at"].startswith("2026-01-01T12:00:00") and body["updated_at"]
    assert set(body) == {"order_id", "status", "restaurant", "items", "total", "delivery_city", "delivery_address",
                         "eta_minutes", "estimated_delivery_at", "created_at", "updated_at", "cancellable"}


@pytest.mark.parametrize("status", ORDER_STATUSES)
def test_cancellable_flag_follows_the_policy(shop_client, shop_user, shop_engine, status):
    user = shop_user()
    assert get(shop_client, user, make_order(shop_engine, user.id, status=status)).json()["cancellable"] is (status in CANCELLABLE_STATUSES)


def test_someone_elses_order_looks_exactly_like_a_missing_one(shop_client, shop_user, shop_engine):
    owner, other = shop_user(), shop_user()
    order_id = make_order(shop_engine, owner.id)
    stolen, missing = get(shop_client, other, order_id), get(shop_client, other, order_id + 1000)
    assert stolen.status_code == missing.status_code == 404
    assert stolen.json()["detail"]["code"] == "ORDER_NOT_FOUND"
    assert stolen.json()["detail"]["message"] == missing.json()["detail"]["message"]
    assert "R001" not in stolen.text and "Mysore" not in stolen.text


@pytest.mark.parametrize("bad_id", ["0", "-1", "99999999999999"])
def test_unusable_order_ids_are_not_found(shop_client, shop_user, bad_id):
    assert get(shop_client, shop_user(), bad_id).status_code == 404


def test_non_numeric_order_id_is_a_validation_error(shop_client, shop_user):
    assert get(shop_client, shop_user(), "abc").status_code == 422


def test_order_routes_require_authentication(shop_client):
    assert shop_client.get("/api/orders").status_code == 401
    assert shop_client.get("/api/orders/1").status_code == 401
    assert shop_client.post("/api/orders/1/cancel").status_code == 401


# ---------------- cancellation ----------------
@pytest.mark.parametrize("status", ["PLACED", "ACCEPTED"])
def test_cancelling_an_eligible_order(shop_client, shop_user, shop_engine, status):
    user = shop_user()
    order_id = make_order(shop_engine, user.id, status=status, updated_at=T0)
    response = cancel(shop_client, user, order_id)
    body = response.json()
    assert response.status_code == 200 and body["already_cancelled"] is False
    assert body["order"]["status"] == "CANCELLED" and body["order"]["cancellable"] is False
    assert body["order"]["updated_at"] > "2026-01-01T12:00:00"                       # updated_at moved forward
    with Session(shop_engine) as s:                                                  # kept, never deleted, with its items
        assert s.get(Order, order_id).status == "CANCELLED"
        assert s.scalar(select(func.count()).select_from(OrderItem).where(OrderItem.order_id == order_id)) == 2


@pytest.mark.parametrize("status", ["PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"])
def test_orders_past_acceptance_cannot_be_cancelled(shop_client, shop_user, shop_engine, status):
    user = shop_user()
    order_id = make_order(shop_engine, user.id, status=status)
    response = cancel(shop_client, user, order_id)
    detail = response.json()["detail"]
    assert response.status_code == 409 and detail["code"] == "ORDER_NOT_CANCELLABLE"
    assert detail["details"]["status"] == status and detail["details"]["cancellable_statuses"] == ["PLACED", "ACCEPTED"]
    assert get(shop_client, user, order_id).json()["status"] == status


def test_repeated_cancellation_is_idempotent_with_no_new_side_effects(shop_client, shop_user, shop_engine):
    user = shop_user()
    order_id = make_order(shop_engine, user.id)
    first = cancel(shop_client, user, order_id).json()
    second = cancel(shop_client, user, order_id).json()
    third = cancel(shop_client, user, order_id)
    assert first["already_cancelled"] is False and second["already_cancelled"] is True and third.status_code == 200
    assert second["order"] == {**first["order"]}                                     # identical, including updated_at


def test_cannot_cancel_someone_elses_order(shop_client, shop_user, shop_engine):
    owner, other = shop_user(), shop_user()
    order_id = make_order(shop_engine, owner.id)
    response = cancel(shop_client, other, order_id)
    assert response.status_code == 404 and response.json()["detail"]["code"] == "ORDER_NOT_FOUND"
    assert get(shop_client, owner, order_id).json()["status"] == "PLACED"


def test_cancel_cannot_overwrite_a_status_that_moved_on_after_it_was_read(shop_client, shop_user, shop_engine, monkeypatch):
    """Deterministic version of the cancel-vs-simulator race: the order is read as ACCEPTED (cancellable), then another
    transaction advances it to PREPARING before the cancel writes. The cancel must refuse, not overwrite PREPARING."""
    from sqlalchemy import update

    from app.services import order_service

    user = shop_user()
    order_id = make_order(shop_engine, user.id, status="ACCEPTED")
    real = order_service._fetch_own

    def fetched_then_overtaken(db, user_id, oid, *, lock=False):
        order = real(db, user_id, oid, lock=lock)                       # the cancel now holds a stale 'ACCEPTED'
        with Session(shop_engine) as other, other.begin():              # ...and the simulator moves the order on
            other.execute(update(Order).where(Order.id == oid).values(status="PREPARING"))
        return order

    monkeypatch.setattr(order_service, "_fetch_own", fetched_then_overtaken)
    response = cancel(shop_client, user, order_id)
    monkeypatch.undo()
    assert response.status_code == 409 and response.json()["detail"]["code"] == "ORDER_NOT_CANCELLABLE"
    assert response.json()["detail"]["details"]["status"] == "PREPARING"
    assert get(shop_client, user, order_id).json()["status"] == "PREPARING"   # not clobbered to CANCELLED


def test_cancelling_a_missing_order_is_404(shop_client, shop_user):
    assert cancel(shop_client, shop_user(), 424242).status_code == 404


# ---------------- orders can only be created through a confirmation ----------------
def test_there_is_no_way_to_create_an_order_that_bypasses_a_confirmation(shop_client, shop_user):
    """Phase 4: POST /api/orders/place exists, but it needs a confirmation_id from POST /api/orders/preview. Nothing else creates orders."""
    user = shop_user()
    for method, path in (("POST", "/api/orders"), ("PUT", "/api/orders"), ("POST", "/api/orders/1"),
                         ("POST", "/api/cart/checkout"), ("POST", "/api/orders/confirm"), ("POST", "/api/orders/create")):
        assert shop_client.request(method, path, json={}, headers=user.headers).status_code in (404, 405)
    assert shop_client.post("/api/orders/place", json={}, headers=user.headers).status_code == 422                     # confirmation required
    assert shop_client.post("/api/orders/place", json={"total": "1.00", "items": []}, headers=user.headers).status_code == 422
    paths = shop_client.get("/openapi.json").json()["paths"]
    creating = {(path, m) for path, ops in paths.items() for m in ops if m == "post" and path.startswith("/api/orders") and "cancel" not in path}
    assert creating == {("/api/orders/preview", "post"), ("/api/orders/place", "post")}