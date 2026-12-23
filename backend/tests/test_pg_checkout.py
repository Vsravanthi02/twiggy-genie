"""PostgreSQL integration tests for checkout: single use under races, locking, rollback, exact money, UUIDs, timezones.

Skipped (never "passed") unless TEST_DATABASE_URL points at the guarded disposable local database; see pg_support.py.
Each race uses independent sessions released together by a barrier, plus controlled lock-holding with bounded waits.
"""
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Cart, CartItem, Dish, Order, OrderConfirmation, OrderItem, User
from app.schemas.user import ProfileUpdateRequest
from app.services import cart_service, checkout_service, order_service, user_service
from app.services.errors import CommerceError
from app.simulator.order_simulator import process_tick
from tests.pg_common import STEPS, make_user, run_together
from tests.shop_helpers import data, find_dish

pytestmark = pytest.mark.pg


@pytest.fixture(autouse=True)
def _restore_dishes(pg):
    """Tests here edit dish rows (price, allergens); put the whole dataset back afterwards so tests stay independent."""
    yield
    _, dishes = data()
    with pg() as s, s.begin():
        s.execute(
            text("UPDATE dishes SET price = :price, allergens = CAST(:allergens AS json), veg_type = :veg_type, name = :name WHERE id = :id"),
            [{"id": d["id"], "price": d["price"], "allergens": json.dumps(d["allergens"]), "veg_type": d["veg_type"], "name": d["name"]} for d in dishes],
        )


def veg_dish(**kw):
    return find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut", **kw)


def buyer(pg, *, diet="veg", allergens=()):
    """A city-only evaluation user whose cart holds 2 x one eligible dish. Returns (user_id, dish)."""
    user_id = make_user(pg, diet=diet)
    with pg() as s, s.begin():
        s.get(User, user_id).allergens = list(allergens)
    dish = veg_dish()
    with pg() as db:
        cart_service.add_item(db, user_id, dish["id"], 2)
    return user_id, dish


def preview_id(pg, user_id):
    with pg() as db:
        return str(checkout_service.preview_order(db, user_id).confirmation_id)


def place_in_new_session(pg, user_id, confirmation_id, now=None):
    def call():
        with pg() as db:
            return checkout_service.place_order(db, user_id, confirmation_id, now=now)
    return call


def counts(pg):
    with pg() as s:
        return {m.__tablename__: s.scalar(select(func.count()).select_from(m)) for m in (Order, OrderItem, OrderConfirmation)}


def error_codes(results):
    return sorted(r.code for kind, r in results if kind == "err" and isinstance(r, CommerceError))


# ---------------- single use under races ----------------
def test_concurrent_requests_with_one_confirmation_create_exactly_one_order(pg):
    user_id, _ = buyer(pg)
    confirmation = preview_id(pg, user_id)
    results = run_together([place_in_new_session(pg, user_id, confirmation) for _ in range(10)])
    assert [kind for kind, _ in results].count("ok") == 1, results
    unexpected = [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)]
    assert unexpected == []                                                    # no deadlock, no integrity error leaking out
    assert set(error_codes(results)) <= {"CONFIRMATION_ALREADY_USED", "CONFIRMATION_STALE", "CART_EMPTY"}
    assert counts(pg) == {"orders": 1, "order_items": 1, "order_confirmations": 1}
    with pg() as s:
        conf = s.scalar(select(OrderConfirmation))
        assert conf.consumed_at is not None and conf.order_id == s.scalar(select(Order.id))


def test_many_confirmations_for_one_cart_version_still_create_one_order(pg):
    user_id, _ = buyer(pg)
    confirmations = [preview_id(pg, user_id) for _ in range(6)]
    results = run_together([place_in_new_session(pg, user_id, c) for c in confirmations])
    assert [kind for kind, _ in results].count("ok") == 1, results
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []
    assert counts(pg)["orders"] == 1
    with pg() as s:
        assert s.scalar(select(func.count()).select_from(OrderConfirmation).where(OrderConfirmation.consumed_at.is_not(None))) == 1


def test_replay_after_success_is_rejected_with_the_original_order_id(pg):
    user_id, _ = buyer(pg)
    confirmation = preview_id(pg, user_id)
    first = place_in_new_session(pg, user_id, confirmation)()
    with pytest.raises(CommerceError) as again:
        place_in_new_session(pg, user_id, confirmation)()
    assert again.value.code == "CONFIRMATION_ALREADY_USED" and again.value.details["order_id"] == first.order.order_id
    assert counts(pg)["orders"] == 1


# ---------------- races against cart and profile changes ----------------
def test_concurrent_cart_change_and_placement_serialise_to_a_valid_outcome(pg):
    user_id, dish = buyer(pg)
    other = find_dish(restaurant_id=dish["restaurant_id"], exclude={dish["id"]}, veg_type="veg", no_allergen="peanut")
    confirmation = preview_id(pg, user_id)
    results = run_together([
        place_in_new_session(pg, user_id, confirmation),
        lambda: _add(pg, user_id, other["id"]),
    ])
    placed = results[0][0] == "ok"
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []
    with pg() as s:
        orders = list(s.scalars(select(Order)))
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        items = {i.dish_id: i.quantity for i in s.scalars(select(CartItem).where(CartItem.cart_id == cart.id))}
        if placed:                                                             # the order was exactly what was previewed (2 x dish) ...
            assert len(orders) == 1 and [(i.dish_id, i.quantity) for i in orders[0].items] == [(dish["id"], 2)]
            assert items in ({}, {other["id"]: 1})                             # ... and the add landed before or after, never inside it
        else:                                                                  # the add won; the preview was correctly invalidated
            assert orders == [] and results[0][1].code == "CONFIRMATION_STALE" and items == {dish["id"]: 2, other["id"]: 1}


def _add(pg, user_id, dish_id):
    with pg() as db:
        return cart_service.add_item(db, user_id, dish_id, 1)


def test_a_profile_restriction_added_concurrently_with_placement_cannot_be_bypassed(pg):
    user_id, dish = buyer(pg)
    allergen = "gluten"
    with pg() as s, s.begin():
        s.get(Dish, dish["id"]).allergens = [allergen]                          # the dish declares gluten; the user is not (yet) allergic
    confirmation = preview_id(pg, user_id)

    def add_allergy():
        with pg() as db:
            return user_service.update_profile(db, db.get(User, user_id), ProfileUpdateRequest(allergens=[allergen]))

    results = run_together([place_in_new_session(pg, user_id, confirmation), add_allergy])
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []
    with pg() as s:
        orders = counts(pg)["orders"]
        if orders == 1:                                                        # placement serialised BEFORE the profile change: legitimate
            assert results[0][0] == "ok"
        else:                                                                  # profile change first: the allergen must have blocked it
            assert results[0][0] == "err" and results[0][1].code in ("CONFIRMATION_STALE", "ALLERGEN_VIOLATION")


def test_preview_racing_a_cart_mutation_never_approves_an_inconsistent_snapshot(pg):
    user_id, dish = buyer(pg)
    other = find_dish(restaurant_id=dish["restaurant_id"], exclude={dish["id"]}, veg_type="veg", no_allergen="peanut")

    def previewer():
        with pg() as db:
            return checkout_service.preview_order(db, user_id)

    results = run_together([previewer, lambda: _add(pg, user_id, other["id"])])
    assert [kind for kind, _ in results] == ["ok", "ok"], results
    preview = results[0][1]
    with pg() as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        row = s.get(OrderConfirmation, preview.confirmation_id)
        snap_items = {i["dish_id"]: i["quantity"] for i in row.snapshot["items"]}
        cart_items = {i.dish_id: i.quantity for i in s.scalars(select(CartItem).where(CartItem.cart_id == cart.id))}
        # the stored snapshot, its cart_version and its total always describe ONE real state of the cart
        assert row.cart_version in (2, 3) and row.snapshot["cart"]["version"] == row.cart_version
        if row.cart_version == 3:
            assert snap_items == {dish["id"]: 2, other["id"]: 1} and row.preview_total == Decimal(row.snapshot["total"])
        else:
            assert snap_items == {dish["id"]: 2}
        assert cart.version == 3 and cart_items == {dish["id"]: 2, other["id"]: 1}
    if row.cart_version == 2:                                                  # the preview of the old state must now be unusable
        with pytest.raises(CommerceError) as stale:
            place_in_new_session(pg, user_id, str(preview.confirmation_id))()
        assert stale.value.code == "CONFIRMATION_STALE"


# ---------------- high-value challenge protocol (Phase 4.1) ----------------
def high_value_buyer(pg, price="2500.00"):
    user_id, dish = buyer(pg)
    with pg() as s, s.begin():
        s.get(Dish, dish["id"]).price = Decimal(price)
    return user_id, dish


def issue_challenge(pg, user_id, original):
    with pytest.raises(CommerceError) as refused:
        place_in_new_session(pg, user_id, original)()
    assert refused.value.code == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    return refused.value.details["confirmation_id"]


def test_concurrent_calls_with_the_original_confirmation_issue_exactly_one_challenge_and_place_nothing(pg):
    user_id, _ = high_value_buyer(pg)
    original = preview_id(pg, user_id)
    results = run_together([place_in_new_session(pg, user_id, original) for _ in range(12)])
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []      # no deadlock or leaked integrity error
    assert [kind for kind, _ in results] == ["err"] * 12                                                # NOTHING placed
    assert {r.code for _, r in results} == {"HIGH_VALUE_CONFIRMATION_REQUIRED"}
    assert len({r.details["confirmation_id"] for _, r in results}) == 1                                 # every caller got the SAME challenge
    assert counts(pg) == {"orders": 0, "order_items": 0, "order_confirmations": 2}                      # the original plus exactly one challenge
    with pg() as s:
        a, b = s.get(OrderConfirmation, uuid.UUID(original)), s.get(OrderConfirmation, uuid.UUID(results[0][1].details["confirmation_id"]))
        assert a.consumed_at is None and a.snapshot["challenge"]["state"] == "superseded" and a.snapshot["challenge"]["challenge_id"] == str(b.id)
        assert b.snapshot["challenge"]["parent_id"] == original and b.expires_at == a.expires_at and b.expires_at.tzinfo is not None
        assert b.created_at < b.expires_at and b.preview_total == a.preview_total == Decimal("5000.00")


def test_repeated_calls_never_create_more_than_one_challenge(pg):
    user_id, _ = high_value_buyer(pg)
    original = preview_id(pg, user_id)
    ids = {issue_challenge(pg, user_id, original) for _ in range(6)}
    assert len(ids) == 1 and counts(pg)["order_confirmations"] == 2 and counts(pg)["orders"] == 0


def test_concurrent_placement_with_the_challenge_creates_exactly_one_order(pg):
    user_id, _ = high_value_buyer(pg)
    challenge = issue_challenge(pg, user_id, preview_id(pg, user_id))
    results = run_together([place_in_new_session(pg, user_id, challenge) for _ in range(10)])
    assert [kind for kind, _ in results].count("ok") == 1, results
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []
    assert set(error_codes(results)) <= {"CONFIRMATION_ALREADY_USED", "CONFIRMATION_STALE", "CART_EMPTY"}
    assert counts(pg) == {"orders": 1, "order_items": 1, "order_confirmations": 2}
    with pg() as s:
        used = s.get(OrderConfirmation, uuid.UUID(challenge))
        assert used.consumed_at is not None and used.order_id == s.scalar(select(Order.id)) and s.scalar(select(Order.total)) == Decimal("5000.00")


def test_the_original_confirmation_can_never_place_even_racing_the_challenge(pg):
    user_id, _ = high_value_buyer(pg)
    original = preview_id(pg, user_id)
    challenge = issue_challenge(pg, user_id, original)
    results = run_together([place_in_new_session(pg, user_id, original) for _ in range(6)] + [place_in_new_session(pg, user_id, challenge)])
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []
    assert [kind for kind, _ in results[:6]] == ["err"] * 6                                             # the original never placed anything
    assert counts(pg)["orders"] == (1 if results[6][0] == "ok" else 0) and counts(pg)["orders"] <= 1


def test_issuing_the_challenge_racing_a_cart_change_never_leaves_a_usable_stale_challenge(pg):
    user_id, dish = high_value_buyer(pg)
    other = find_dish(restaurant_id=dish["restaurant_id"], exclude={dish["id"]}, veg_type="veg", no_allergen="peanut")
    original = preview_id(pg, user_id)
    results = run_together([place_in_new_session(pg, user_id, original), lambda: _add(pg, user_id, other["id"])])
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []
    assert results[0][0] == "err" and results[1][0] == "ok" and counts(pg)["orders"] == 0
    assert counts(pg)["order_confirmations"] in (1, 2)                                                  # a challenge may exist, but...
    with pg() as s:
        for conf in s.scalars(select(OrderConfirmation)):                                               # ...none of them can place the changed cart
            with pytest.raises(CommerceError) as dead:
                place_in_new_session(pg, user_id, str(conf.id))()
            assert dead.value.code == "CONFIRMATION_STALE"
    assert counts(pg)["orders"] == 0


def test_a_failure_while_issuing_the_challenge_rolls_back_and_releases_locks(pg, monkeypatch):
    user_id, _ = high_value_buyer(pg)
    original = preview_id(pg, user_id)
    with pg() as s:
        snapshot_before = s.get(OrderConfirmation, uuid.UUID(original)).snapshot

    def boom(*args, **kwargs):
        raise RuntimeError("injected failure after the challenge row was added and the original was marked superseded")

    monkeypatch.setattr(checkout_service, "_challenge_details", boom)
    with pytest.raises(RuntimeError):
        place_in_new_session(pg, user_id, original)()
    monkeypatch.undo()
    assert counts(pg)["order_confirmations"] == 1                                                       # the challenge row did not survive
    with pg() as s:
        assert s.get(OrderConfirmation, uuid.UUID(original)).snapshot == snapshot_before               # the original was not marked
    started = time.monotonic()
    challenge = issue_challenge(pg, user_id, original)                                                  # would hang if locks had leaked
    assert time.monotonic() - started < 10 and counts(pg)["order_confirmations"] == 2
    assert place_in_new_session(pg, user_id, challenge)().order.status == "PLACED"


def test_a_failed_placement_of_the_challenge_is_atomic_and_retryable(pg, monkeypatch):
    user_id, _ = high_value_buyer(pg)
    challenge = issue_challenge(pg, user_id, preview_id(pg, user_id))
    before = counts(pg)

    def boom(*args, **kwargs):
        raise RuntimeError("injected failure after the order and the consumption were written")

    monkeypatch.setattr(order_service, "_view", boom)
    with pytest.raises(RuntimeError):
        place_in_new_session(pg, user_id, challenge)()
    monkeypatch.undo()
    assert counts(pg) == before
    with pg() as s:
        assert s.get(OrderConfirmation, uuid.UUID(challenge)).consumed_at is None
    assert place_in_new_session(pg, user_id, challenge)().order.total == Decimal("5000.00")


def test_a_used_challenge_cannot_be_replayed_into_a_second_order(pg):
    user_id, _ = high_value_buyer(pg)
    original = preview_id(pg, user_id)
    challenge = issue_challenge(pg, user_id, original)
    placed = place_in_new_session(pg, user_id, challenge)()
    for replay in (challenge, original):
        with pytest.raises(CommerceError) as exc:
            place_in_new_session(pg, user_id, replay)()
        assert exc.value.code in ("CONFIRMATION_ALREADY_USED", "CONFIRMATION_STALE")
    assert counts(pg)["orders"] == 1 and placed.order.total == Decimal("5000.00")


def test_normal_orders_never_create_a_challenge(pg):
    user_id, _ = buyer(pg)
    placed = place_in_new_session(pg, user_id, preview_id(pg, user_id))()
    assert placed.order.status == "PLACED" and counts(pg)["order_confirmations"] == 1

# ---------------- locks and rollback ----------------
def test_placement_waits_for_the_user_row_lock_and_then_proceeds(pg):
    user_id, _ = buyer(pg)
    confirmation = preview_id(pg, user_id)
    holder = pg()
    try:
        cart_service.lock_user_and_cart(holder, user_id)                       # another transaction holds user + cart locks
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(place_in_new_session(pg, user_id, confirmation))
            time.sleep(1.0)
            blocked = not future.done()
            holder.commit()
            assert blocked
            assert future.result(timeout=30).order.status == "PLACED"
    finally:
        holder.rollback()
        holder.close()


def test_a_failed_placement_rolls_back_and_releases_every_lock(pg, monkeypatch):
    user_id, _ = buyer(pg)
    confirmation = preview_id(pg, user_id)
    before = counts(pg)

    def boom(*args, **kwargs):
        raise RuntimeError("injected failure after the order and the consumption were written")

    monkeypatch.setattr(order_service, "_view", boom)
    with pytest.raises(RuntimeError):
        place_in_new_session(pg, user_id, confirmation)()
    monkeypatch.undo()
    assert counts(pg) == before
    with pg() as s:
        assert s.get(OrderConfirmation, uuid.UUID(confirmation)).consumed_at is None
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        assert s.scalar(select(func.count()).select_from(CartItem).where(CartItem.cart_id == cart.id)) == 1
    started = time.monotonic()
    assert place_in_new_session(pg, user_id, confirmation)().order.status == "PLACED"   # would hang if locks had leaked
    assert time.monotonic() - started < 10


def test_checkout_and_profile_updates_never_deadlock(pg):
    user_id, dish = buyer(pg)

    def toggler(diet):
        def call():
            with pg() as db:
                return user_service.update_profile(db, db.get(User, user_id), ProfileUpdateRequest(diet=diet))
        return call

    def previewer():
        with pg() as db:
            return checkout_service.preview_order(db, user_id)

    work = []
    for i in range(8):
        work += [previewer, toggler("veg" if i % 2 else "nonveg"), lambda: _noop_place(pg, user_id)]
    results = run_together(work, timeout=120)
    assert [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)] == []   # in particular no DeadlockDetected


def _noop_place(pg, user_id):
    with pg() as db:
        latest = db.scalar(select(OrderConfirmation.id).where(OrderConfirmation.user_id == user_id).order_by(OrderConfirmation.created_at.desc()).limit(1))
    if latest is None:
        return None
    return place_in_new_session(pg, user_id, str(latest))()


# ---------------- exact values, UUIDs, timezones ----------------
def test_money_uuids_and_timestamps_are_exact_on_postgresql(pg):
    user_id, dish = buyer(pg)
    with pg() as s, s.begin():
        s.get(Dish, dish["id"]).price = Decimal("0.10")
    start = datetime.now(timezone.utc)
    body = None
    with pg() as db:
        body = checkout_service.preview_order(db, user_id)
    assert body.total == Decimal("0.20") and isinstance(body.confirmation_id, uuid.UUID) and body.confirmation_id.version == 4
    assert body.expires_at.tzinfo is not None and timedelta(minutes=9, seconds=55) < body.expires_at - start < timedelta(minutes=10, seconds=5)
    placed = place_in_new_session(pg, user_id, str(body.confirmation_id))()
    assert placed.order.total == Decimal("0.20") and placed.order.created_at.tzinfo is not None
    with pg() as s:
        row = s.get(OrderConfirmation, body.confirmation_id)
        assert row.consumed_at.tzinfo is not None and row.expires_at.tzinfo is not None and row.consumed_at < row.expires_at
        assert row.snapshot["total"] == "0.20" and row.snapshot["items"][0]["unit_price"] == "0.10"
        assert s.scalar(text("select pg_typeof(id)::text from order_confirmations limit 1")) == "uuid"
        assert s.get(Order, placed.order.order_id).total == Decimal("0.20")


def test_the_database_itself_rejects_an_order_linked_to_two_confirmations(pg):
    from sqlalchemy.exc import IntegrityError

    user_id, _ = buyer(pg)
    first, second = preview_id(pg, user_id), preview_id(pg, user_id)
    order_id = place_in_new_session(pg, user_id, first)().order.order_id
    with pytest.raises(IntegrityError):
        with pg() as s, s.begin():
            s.execute(text("update order_confirmations set consumed_at = now(), order_id = :o where id = :c"), {"o": order_id, "c": second})


def test_a_placed_order_is_advanced_by_the_simulator_on_postgresql(pg):
    user_id, _ = buyer(pg)
    placed = place_in_new_session(pg, user_id, preview_id(pg, user_id))()
    now = placed.order.created_at
    seen = [placed.order.status]
    for status in ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"):
        now = now + timedelta(seconds=STEPS[status])
        assert process_tick(pg, now=now, step_seconds=STEPS) == 1
        with pg() as s:
            seen.append(s.get(Order, placed.order.order_id).status)
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
