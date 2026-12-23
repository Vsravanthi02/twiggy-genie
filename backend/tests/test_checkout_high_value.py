"""High-value orders (strictly above Rs 2,000): the hardened two-confirmation challenge protocol (Phase 4.1).

    preview -> A    place(A) -> never places; creates ONE challenge B and returns it    place(B) -> placed

An identical retry of place(A) can never satisfy the extra step. Prices are set on a synthetic dish row in the throwaway
test database to hit the exact boundaries; the real dataset is never modified.
"""
import copy
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_confirmation_ttl_minutes
from app.models import Dish, Order, OrderConfirmation
from app.services import checkout_service, order_service
from tests.shop_helpers import find_dish
from tests.test_checkout import add, code, confirmation_row, count, place, preview


@pytest.fixture()
def dish():
    return find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")


def set_price(engine, dish_id, price):
    with Session(engine) as s, s.begin():
        s.get(Dish, dish_id).price = Decimal(price)


def basket(client, engine, shop_user, dish, price, quantity=1):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    set_price(engine, dish["id"], price)
    add(client, user, dish["id"], quantity)
    return user


def meta(engine, confirmation_id):
    return confirmation_row(engine, confirmation_id).snapshot["challenge"]


def material(snapshot):
    """Everything except the server-controlled protocol metadata and the informational parts."""
    return {k: v for k, v in snapshot.items() if k not in ("challenge", "created_at", "eta")}


def challenge_for(client, engine, user, original):
    """Call place(A) and return B's id (asserting that nothing was placed)."""
    response = place(client, user, original)
    assert response.status_code == 409 and code(response) == "HIGH_VALUE_CONFIRMATION_REQUIRED", response.text
    return response.json()["detail"]["details"]["confirmation_id"]


def confirmations(engine):
    return count(engine, OrderConfirmation)


# ---------------- the threshold itself ----------------
@pytest.mark.parametrize("price,quantity,expected_total,high", [
    ("1999.99", 1, "1999.99", False),
    ("2000.00", 1, "2000.00", False),     # exactly Rs 2,000: standard confirmation only
    ("2000.01", 1, "2000.01", True),
    ("1000.00", 2, "2000.00", False),
    ("1000.01", 2, "2000.02", True),
    ("0.10", 3, "0.30", False),
])
def test_the_threshold_boundary(shop_client, shop_engine, shop_user, dish, price, quantity, expected_total, high):
    user = basket(shop_client, shop_engine, shop_user, dish, price, quantity)
    body = preview(shop_client, user).json()
    assert body["total"] == expected_total and body["high_value_confirmation_required"] is high
    assert body["status"] == ("HIGH_VALUE_APPROVAL_REQUIRED" if high else "READY_TO_PLACE") and body["high_value_threshold"] == "2000.00"
    assert confirmation_row(shop_engine, body["confirmation_id"]).requires_high_value_confirmation is high
    first = place(shop_client, user, body["confirmation_id"])
    if high:
        assert first.status_code == 409 and code(first) == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        assert count(shop_engine, Order) == 0 and confirmations(shop_engine) == 2           # A plus its one challenge B
    else:                                                                                   # normal orders are unaffected
        assert first.status_code == 200 and first.json()["order"]["total"] == expected_total
        assert confirmations(shop_engine) == 1                                              # no challenge was ever created


def test_the_preview_tells_the_caller_what_will_happen(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    body = preview(shop_client, user).json()
    assert "NEW confirmation_id" in body["next_action"] and "will NOT place" in body["next_action"]
    assert meta(shop_engine, body["confirmation_id"])["stage"] == "initial"


# ---------------- the protocol, step by step ----------------
def test_the_full_protocol(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2000.01")
    a = preview(shop_client, user).json()["confirmation_id"]
    a_before = material(confirmation_row(shop_engine, a).snapshot)
    cart_before = shop_client.get("/api/cart", headers=user.headers).json()

    first = place(shop_client, user, a)                                  # 1. place(A): refused, and a challenge is issued
    detail = first.json()["detail"]
    b = detail["details"]["confirmation_id"]
    assert first.status_code == 409 and detail["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    assert b != a and detail["details"]["replaces_confirmation_id"] == a and uuid.UUID(b).version == 4
    assert detail["details"]["total"] == "2000.01" and detail["details"]["threshold"] == "2000.00"
    assert count(shop_engine, Order) == 0 and shop_client.get("/api/cart", headers=user.headers).json() == cart_before

    row_a, row_b = confirmation_row(shop_engine, a), confirmation_row(shop_engine, b)
    assert row_a.consumed_at is None and row_a.order_id is None                              # supersession does not misuse the consumed pair
    assert meta(shop_engine, a) | {"issued_at": None} == {"stage": "initial", "state": "superseded", "challenge_id": b, "parent_id": None, "issued_at": None}
    assert meta(shop_engine, b)["stage"] == "challenge" and meta(shop_engine, b)["parent_id"] == a
    assert (row_b.user_id, row_b.cart_id, row_b.cart_version, row_b.restaurant_id, row_b.preview_total) == (
        row_a.user_id, row_a.cart_id, row_a.cart_version, row_a.restaurant_id, row_a.preview_total)
    assert row_b.expires_at == row_a.expires_at and row_b.consumed_at is None                # never outlives the original
    assert material(row_b.snapshot) == material(row_a.snapshot) == a_before                  # the approved material data was not altered
    assert detail["details"]["expires_at"].startswith(row_a.expires_at.strftime("%Y-%m-%dT%H:%M"))

    for _ in range(4):                                                   # 2. repeating place(A) NEVER places and never mints a new challenge
        again = place(shop_client, user, a)
        assert again.status_code == 409 and code(again) == "HIGH_VALUE_CONFIRMATION_REQUIRED"
        assert again.json()["detail"]["details"]["confirmation_id"] == b                     # the SAME challenge
    assert count(shop_engine, Order) == 0 and confirmations(shop_engine) == 2

    second = place(shop_client, user, b)                                 # 3. place(B): placed
    assert second.status_code == 200 and second.json()["order"]["total"] == "2000.01" and second.json()["confirmation_id"] == b
    assert count(shop_engine, Order) == 1 and confirmations(shop_engine) == 2
    consumed = confirmation_row(shop_engine, b)
    assert consumed.consumed_at is not None and consumed.order_id == second.json()["order"]["order_id"]

    reuse_b = place(shop_client, user, b)                                # 4. nothing can be replayed
    assert reuse_b.status_code == 409 and code(reuse_b) == "CONFIRMATION_ALREADY_USED"
    assert reuse_b.json()["detail"]["details"]["order_id"] == consumed.order_id
    assert code(place(shop_client, user, a)) == "CONFIRMATION_STALE"     # the cart moved on: A is dead too
    assert count(shop_engine, Order) == 1


def test_the_stage_is_decided_by_the_server_not_the_client(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    for extra in ({"stage": "challenge"}, {"challenge": True}, {"confirmed": True}, {"high_value_confirmed": True},
                  {"approved": True}, {"parent_id": a}, {"override": True}, {"total": "1.00"}):
        assert place(shop_client, user, a, **extra).status_code == 422
    assert count(shop_engine, Order) == 0 and confirmations(shop_engine) == 1                # rejected before anything was issued
    for query in ("?confirmed=true", "?stage=challenge", "?approved=1"):
        buyer = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
        fresh = preview(shop_client, buyer).json()["confirmation_id"]
        response = shop_client.post(f"/api/orders/place{query}", json={"confirmation_id": fresh}, headers=buyer.headers)
        assert response.status_code == 409 and code(response) == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    assert count(shop_engine, Order) == 0


def test_a_random_or_forged_second_confirmation_is_rejected(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    b = challenge_for(shop_client, shop_engine, user, a)
    assert code(place(shop_client, user, uuid.uuid4())) == "CONFIRMATION_NOT_FOUND"          # random id

    def forge(parent_id, challenge_state):
        """A row that LOOKS like a second-stage confirmation but was not issued by the protocol."""
        original = confirmation_row(shop_engine, a)
        snapshot = copy.deepcopy(original.snapshot)
        snapshot["challenge"] = {"stage": "challenge", "state": challenge_state, "challenge_id": None, "parent_id": parent_id, "issued_at": None}
        forged = uuid.uuid4()
        with Session(shop_engine) as s, s.begin():
            s.add(OrderConfirmation(
                id=forged, user_id=original.user_id, cart_id=original.cart_id, cart_version=original.cart_version,
                restaurant_id=original.restaurant_id, preview_total=original.preview_total, snapshot=snapshot,
                requires_high_value_confirmation=True, created_at=original.created_at, expires_at=original.expires_at))
        return forged

    for forged in (forge(str(uuid.uuid4()), None),        # parent does not exist
                   forge(a, None),                        # parent exists but never issued THIS id as its challenge
                   forge("not-a-uuid", None), forge(None, None)):
        response = place(shop_client, user, forged)
        assert response.status_code == 409 and code(response) == "CONFIRMATION_STALE", response.text
    assert count(shop_engine, Order) == 0
    assert place(shop_client, user, b).status_code == 200                                    # the genuine challenge still works


def test_a_challenge_that_differs_from_what_was_previewed_is_rejected(shop_client, shop_engine, shop_user, dish):
    """B must describe exactly what the user was shown in A. Here B's stored snapshot AND the live menu are both changed to
    agree with each other, so only the comparison against the original preview (A) can notice."""
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    b = challenge_for(shop_client, shop_engine, user, a)
    with Session(shop_engine) as s, s.begin():
        s.get(Dish, dish["id"]).name = "Something The User Never Saw"
        row = s.get(OrderConfirmation, uuid.UUID(b))
        tampered = copy.deepcopy(row.snapshot)
        tampered["items"][0]["name"] = "Something The User Never Saw"
        row.snapshot = tampered
    response = place(shop_client, user, b)
    assert response.status_code == 409 and code(response) == "CONFIRMATION_STALE" and count(shop_engine, Order) == 0
    # the untouched original preview is still consistent with the real challenge only when nothing was tampered with
    assert confirmation_row(shop_engine, a).snapshot["items"][0]["name"] == dish["name"]

def test_another_users_challenge_is_rejected(shop_client, shop_engine, shop_user, dish):
    owner = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, owner).json()["confirmation_id"]
    b = challenge_for(shop_client, shop_engine, owner, a)
    thief = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    add(shop_client, thief, dish["id"], 1)
    for stolen in (a, b):
        response = place(shop_client, thief, stolen)
        assert response.status_code == 404 and code(response) == "CONFIRMATION_NOT_FOUND"
    assert count(shop_engine, Order) == 0 and confirmation_row(shop_engine, b).consumed_at is None


# ---------------- expiry ----------------
def test_the_challenge_expires_with_the_original_and_never_later(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    expires = confirmation_row(shop_engine, a).expires_at.replace(tzinfo=timezone.utc)
    late = expires - timedelta(seconds=2)                                  # the challenge is issued just before the original expires
    with Session(shop_engine) as db:
        with pytest.raises(checkout_service.CommerceError) as issued:
            checkout_service.place_order(db, user.id, a, now=late)
    b = issued.value.details["confirmation_id"]
    assert confirmation_row(shop_engine, b).expires_at.replace(tzinfo=timezone.utc) == expires            # NOT now + TTL
    with Session(shop_engine) as db:
        with pytest.raises(checkout_service.CommerceError) as dead:
            checkout_service.place_order(db, user.id, b, now=expires + timedelta(seconds=1))
    assert dead.value.code == "CONFIRMATION_EXPIRED"
    with Session(shop_engine) as db:
        with pytest.raises(checkout_service.CommerceError) as exactly:
            checkout_service.place_order(db, user.id, b, now=expires)
    assert exactly.value.code == "CONFIRMATION_EXPIRED" and count(shop_engine, Order) == 0


def test_an_expired_original_cannot_issue_a_challenge(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    with Session(shop_engine) as db:
        with pytest.raises(checkout_service.CommerceError) as exc:
            checkout_service.place_order(db, user.id, a, now=datetime.now(timezone.utc) + timedelta(minutes=get_confirmation_ttl_minutes(), seconds=1))
    assert exc.value.code == "CONFIRMATION_EXPIRED" and confirmations(shop_engine) == 1


# ---------------- anything that changes invalidates the challenge ----------------
@pytest.mark.parametrize("change", ["add", "quantity", "remove_and_restore", "clear_and_restore"])
def test_cart_changes_invalidate_the_challenge(shop_client, shop_engine, shop_user, dish, change):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    b = challenge_for(shop_client, shop_engine, user, a)
    other = find_dish(restaurant_id=dish["restaurant_id"], exclude={dish["id"]}, veg_type="veg", no_allergen="peanut")
    if change == "add":
        add(shop_client, user, other["id"])
    elif change == "quantity":
        shop_client.patch(f"/api/cart/items/{dish['id']}", json={"quantity": 2}, headers=user.headers)
    elif change == "remove_and_restore":
        shop_client.delete(f"/api/cart/items/{dish['id']}", headers=user.headers)
        add(shop_client, user, dish["id"])
    else:
        shop_client.delete("/api/cart", headers=user.headers)
        add(shop_client, user, dish["id"])
    for dead in (b, a):
        response = place(shop_client, user, dead)
        assert response.status_code == 409 and code(response) == "CONFIRMATION_STALE"
    assert count(shop_engine, Order) == 0
    fresh = preview(shop_client, user).json()["confirmation_id"]              # a new preview starts the protocol over, with its own challenge
    assert challenge_for(shop_client, shop_engine, user, fresh) not in (a, b)


@pytest.mark.parametrize("profile_change", [{"allergens": ["dairy"]}, {"diet": "nonveg"}, {"default_budget": 99}, {"city": "Mumbai"}])
def test_relevant_profile_changes_invalidate_the_challenge(shop_client, shop_engine, shop_user, dish, profile_change):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    b = challenge_for(shop_client, shop_engine, user, a)
    assert shop_client.patch("/api/auth/profile", json=profile_change, headers=user.headers).status_code == 200
    response = place(shop_client, user, b)
    assert response.status_code == 409 and code(response) == "CONFIRMATION_STALE" and count(shop_engine, Order) == 0


def test_a_no_op_profile_update_keeps_the_challenge_valid(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    b = challenge_for(shop_client, shop_engine, user, preview(shop_client, user).json()["confirmation_id"])
    assert shop_client.patch("/api/auth/profile", json={"diet": "veg", "city": "bengaluru"}, headers=user.headers).status_code == 200
    assert place(shop_client, user, b).status_code == 200


def test_a_price_change_invalidates_the_challenge(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    b = challenge_for(shop_client, shop_engine, user, preview(shop_client, user).json()["confirmation_id"])
    set_price(shop_engine, dish["id"], "2500.50")
    response = place(shop_client, user, b)
    assert response.status_code == 409 and code(response) == "PRICE_CHANGED" and count(shop_engine, Order) == 0
    set_price(shop_engine, dish["id"], "2500.00")                              # restoring the price makes the SAME challenge valid again
    assert place(shop_client, user, b).status_code == 200


def test_a_restaurant_closing_after_the_challenge_blocks_placement(shop_client, shop_engine, shop_user, dish):
    from app.models import Restaurant

    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    b = challenge_for(shop_client, shop_engine, user, preview(shop_client, user).json()["confirmation_id"])
    with Session(shop_engine) as s, s.begin():
        s.get(Restaurant, dish["restaurant_id"]).is_open = False
    response = place(shop_client, user, b)
    assert response.status_code == 409 and code(response) == "RESTAURANT_CLOSED" and count(shop_engine, Order) == 0
    assert confirmation_row(shop_engine, b).consumed_at is None


def test_a_closed_restaurant_cannot_even_get_a_challenge_issued(shop_client, shop_engine, shop_user, dish):
    from app.models import Restaurant

    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    with Session(shop_engine) as s, s.begin():
        s.get(Restaurant, dish["restaurant_id"]).is_open = False
    refused = place(shop_client, user, a)
    assert refused.status_code == 409 and code(refused) == "RESTAURANT_CLOSED"
    assert confirmations(shop_engine) == 1 and meta(shop_engine, a)["state"] is None       # no challenge, original untouched

# ---------------- single use ----------------
def test_two_previews_of_one_cart_each_get_their_own_challenge_and_only_one_order_results(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a1, a2 = (preview(shop_client, user).json()["confirmation_id"] for _ in range(2))
    b1, b2 = challenge_for(shop_client, shop_engine, user, a1), challenge_for(shop_client, shop_engine, user, a2)
    assert len({a1, a2, b1, b2}) == 4 and confirmations(shop_engine) == 4
    assert place(shop_client, user, b1).status_code == 200
    second = place(shop_client, user, b2)
    assert second.status_code == 409 and code(second) in ("CONFIRMATION_STALE", "CART_EMPTY") and count(shop_engine, Order) == 1


def test_a_price_rise_across_the_threshold_after_preview_cannot_slip_through(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "1999.99")
    body = preview(shop_client, user).json()
    assert body["high_value_confirmation_required"] is False
    set_price(shop_engine, dish["id"], "2000.01")
    response = place(shop_client, user, body["confirmation_id"])
    assert response.status_code == 409 and code(response) == "PRICE_CHANGED" and count(shop_engine, Order) == 0 and confirmations(shop_engine) == 1


# ---------------- atomicity (SQLite; the same properties run on PostgreSQL in test_pg_checkout.py) ----------------
def test_a_failure_while_issuing_the_challenge_rolls_back_everything_related(shop_client, shop_engine, shop_user, dish, monkeypatch):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    original = confirmation_row(shop_engine, a).snapshot

    def boom(*args, **kwargs):
        raise RuntimeError("injected failure after the challenge row was added and the original was marked")

    monkeypatch.setattr(checkout_service, "_challenge_details", boom)
    with Session(shop_engine) as db:
        with pytest.raises(RuntimeError):
            checkout_service.place_order(db, user.id, a)
    monkeypatch.undo()
    assert confirmations(shop_engine) == 1                                  # no challenge row survived
    assert confirmation_row(shop_engine, a).snapshot == original            # the original was not marked superseded
    b = challenge_for(shop_client, shop_engine, user, a)                    # and issuing works normally afterwards
    assert confirmations(shop_engine) == 2 and place(shop_client, user, b).status_code == 200


def test_a_failure_during_placement_of_the_challenge_rolls_back_atomically(shop_client, shop_engine, shop_user, dish, monkeypatch):
    user = basket(shop_client, shop_engine, shop_user, dish, "2500.00")
    a = preview(shop_client, user).json()["confirmation_id"]
    b = challenge_for(shop_client, shop_engine, user, a)
    snapshot_a, snapshot_b = confirmation_row(shop_engine, a).snapshot, confirmation_row(shop_engine, b).snapshot

    def boom(*args, **kwargs):
        raise RuntimeError("injected failure after the order and the consumption were written")

    monkeypatch.setattr(order_service, "_view", boom)
    with Session(shop_engine) as db:
        with pytest.raises(RuntimeError):
            checkout_service.place_order(db, user.id, b)
    monkeypatch.undo()
    assert count(shop_engine, Order) == 0 and confirmation_row(shop_engine, b).consumed_at is None
    assert confirmation_row(shop_engine, a).snapshot == snapshot_a and confirmation_row(shop_engine, b).snapshot == snapshot_b
    assert place(shop_client, user, b).status_code == 200                   # the same challenge still works afterwards


# ---------------- configuration ----------------
def test_the_threshold_is_read_only_from_server_configuration(shop_client, shop_engine, shop_user, dish, monkeypatch):
    monkeypatch.setenv("HIGH_VALUE_THRESHOLD_INR", "100")
    user = basket(shop_client, shop_engine, shop_user, dish, "100.01")
    body = preview(shop_client, user).json()
    assert body["high_value_confirmation_required"] is True and body["high_value_threshold"] == "100.00"
    monkeypatch.delenv("HIGH_VALUE_THRESHOLD_INR")
    assert preview(shop_client, user).json()["high_value_confirmation_required"] is False   # back to the deployed Rs 2,000


def test_the_deployed_competition_value_is_two_thousand(shop_client, shop_engine, shop_user, dish):
    user = basket(shop_client, shop_engine, shop_user, dish, "500.00")
    assert preview(shop_client, user).json()["high_value_threshold"] == "2000.00"
    assert shop_client.get("/api/cart", headers=user.headers).json()["high_value_threshold"] == "2000.00"
