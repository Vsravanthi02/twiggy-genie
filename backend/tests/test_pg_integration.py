"""PostgreSQL integration tests: locking, concurrency, rollback, numeric precision, timezones, constraints.

These need a DISPOSABLE LOCAL PostgreSQL database and are SKIPPED (not passed) without TEST_DATABASE_URL. See the
README for the one-time setup. Everything destructive happens only after tests/pg_support.py has verified a
loopback host, the exact database name, the disposable marker comment and that it is not the production URL.

Concurrency tests use independent sessions (one connection each) released together by a barrier, and bounded
timeouts. "Waits" are asserted with a short sleep that can only produce a false FAILURE, never a false pass.
"""
import argparse
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import REPO_ROOT
from app.models import Cart, CartItem, Dish, Order, OrderConfirmation, OrderItem, User
from app.schemas.user import ProfileUpdateRequest
from app.services import cart_service, order_service, user_service
from app.services.errors import CommerceError
from app.services.seed import load_dataset, seed
from app.simulator.order_simulator import process_tick
from tests.conftest import BACKEND_DIR
from tests.pg_support import DISPOSABLE_MARKER, TEST_DATABASE_NAME, check_test_database_url
from tests.shop_helpers import data, find_dish, other_restaurant_dish

pytestmark = pytest.mark.pg
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
STEPS = {"PLACED": 5, "ACCEPTED": 10, "PREPARING": 20, "OUT_FOR_DELIVERY": 20}


# ---------------- setup (guarded) ----------------
@pytest.fixture(scope="session")
def pg_engine():
    env_file = dotenv_values(REPO_ROOT / ".env")
    raw = os.environ.get("TEST_DATABASE_URL") or env_file.get("TEST_DATABASE_URL")
    if not raw:
        pytest.skip("TEST_DATABASE_URL is not set: PostgreSQL integration tests were NOT run (see README for setup)")
    try:
        url = check_test_database_url(raw, env_file.get("DATABASE_URL"))
    except ValueError as exc:
        pytest.fail(f"Refusing to run PostgreSQL integration tests: {exc}")
    engine = create_engine(url, pool_size=20, max_overflow=20)
    try:
        with engine.connect() as conn:
            name = conn.scalar(text("select current_database()"))
            marker = conn.scalar(text("select shobj_description(oid, 'pg_database') from pg_database where datname = current_database()"))
            address = conn.scalar(text("select inet_server_addr()::text"))
    except OperationalError as exc:
        pytest.fail(f"Could not connect to the test database ({type(exc.orig).__name__}); check TEST_DATABASE_URL and the README setup.")
    if name != TEST_DATABASE_NAME or marker != DISPOSABLE_MARKER or not (address is None or address.startswith(("127.", "::1"))):
        pytest.fail("Refusing to reset this database: it is not the verified disposable local test database.")
    with engine.begin() as conn:  # only reached after every identity check above passed
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.cmd_opts = argparse.Namespace(x=[f"db_url={url.render_as_string(hide_password=False)}"])
    command.upgrade(config, "head")
    seed(engine, *load_dataset())
    yield engine
    engine.dispose()


@pytest.fixture()
def pg(pg_engine):
    """Session factory on an empty set of user data (restaurants and dishes are kept)."""
    with pg_engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '20s'"))  # a leaked transaction must fail this cleanup, not hang it
        conn.execute(text("TRUNCATE order_confirmations, order_items, orders, cart_items, carts, users RESTART IDENTITY CASCADE"))
    return sessionmaker(bind=pg_engine, expire_on_commit=False)


def make_user(pg, **kw) -> int:
    kw.setdefault("diet", "nonveg")
    kw.setdefault("city", "Bengaluru")
    with pg() as s, s.begin():
        user = User(email=f"u{time.monotonic_ns()}@example.com", password_hash=None, is_eval=True, allergens=[], **kw)
        s.add(user)
        s.flush()
        return user.id


def run_together(functions, timeout=90):
    """Run callables in separate threads released at the same instant; return [("ok", value) | ("err", exception)]."""
    barrier = threading.Barrier(len(functions))

    def wrap(fn):
        def inner():
            barrier.wait(timeout=30)
            try:
                return ("ok", fn())
            except Exception as exc:  # collected so the test can assert on every outcome
                return ("err", exc)
        return inner

    with ThreadPoolExecutor(len(functions)) as pool:
        return [f.result(timeout=timeout) for f in [pool.submit(wrap(fn)) for fn in functions]]


def add_in_new_session(pg, user_id, dish_id, quantity=1):
    def call():
        with pg() as db:
            return cart_service.add_item(db, user_id, dish_id, quantity)
    return call


def order_row(pg, user_id, *, status="PLACED", updated_at=NOW):
    with pg() as s, s.begin():
        order = Order(user_id=user_id, restaurant_id="R001", status=status, total=Decimal("343.00"), eta_minutes=30,
                      delivery_city="Bengaluru", created_at=updated_at, updated_at=updated_at)
        s.add(order)
        s.flush()
        s.add(OrderItem(order_id=order.id, dish_id="D0001", name="Mysore Masala Dosa", unit_price=Decimal("343.00"), quantity=1))
        return order.id


# ---------------- concurrency ----------------
def test_concurrent_first_additions_create_exactly_one_cart(pg):
    user_id = make_user(pg)
    dish = find_dish(city="Bengaluru")
    results = run_together([add_in_new_session(pg, user_id, dish["id"]) for _ in range(8)])
    assert [kind for kind, _ in results] == ["ok"] * 8, results
    with pg() as s:
        assert s.scalar(select(func.count()).select_from(Cart).where(Cart.user_id == user_id)) == 1
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        assert cart.version == 1 + 8                                    # created at 1, then one bump per addition: none lost
        assert s.scalar(select(CartItem.quantity).where(CartItem.cart_id == cart.id)) == 8


def test_concurrent_additions_of_different_dishes_are_all_kept(pg):
    user_id = make_user(pg)
    first = find_dish(city="Bengaluru")
    same_restaurant = [d for d in data()[1] if d["restaurant_id"] == first["restaurant_id"]][:6]
    results = run_together([add_in_new_session(pg, user_id, d["id"], 2) for d in same_restaurant])
    assert all(kind == "ok" for kind, _ in results), results
    with pg() as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        assert cart.version == 1 + len(same_restaurant)
        assert s.scalar(select(func.count()).select_from(CartItem).where(CartItem.cart_id == cart.id)) == len(same_restaurant)


def test_concurrent_quantity_updates_do_not_lose_an_update(pg):
    user_id = make_user(pg)
    dish = find_dish(city="Bengaluru")
    with pg() as db:
        cart_service.add_item(db, user_id, dish["id"], 1)               # version 2
    def setter(q):
        def call():
            with pg() as db:
                return cart_service.update_quantity(db, user_id, dish["id"], q)
        return call
    results = run_together([setter(3), setter(5)])
    assert all(kind == "ok" for kind, _ in results), results
    with pg() as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        assert s.scalar(select(CartItem.quantity).where(CartItem.cart_id == cart.id)) in (3, 5)
        assert cart.version == 4                                          # both changes took effect, one after the other


def test_commerce_and_profile_operations_wait_for_the_user_row_lock(pg):
    user_id = make_user(pg)
    dish = find_dish(city="Bengaluru")
    holder = pg()
    try:
        cart_service.lock_user_and_cart(holder, user_id)                 # an open transaction now holds the user row lock
        with ThreadPoolExecutor(2) as pool:
            adding = pool.submit(add_in_new_session(pg, user_id, dish["id"]))
            def profile():
                with pg() as db:
                    return user_service.update_profile(db, db.get(User, user_id), ProfileUpdateRequest(diet="veg"))
            updating = pool.submit(profile)
            time.sleep(1.0)
            blocked = not adding.done() and not updating.done()           # both must still be waiting behind the lock
            holder.commit()                                               # release in every case, so a failure cannot leak the lock
            assert blocked
            adding.result(timeout=30)
            updating.result(timeout=30)                                   # changing the diet is allowed; it just had to wait
    finally:
        holder.rollback()                                                 # no-op after the commit; releases the lock if we failed early
        holder.close()


def test_profile_updates_and_cart_mutations_never_deadlock(pg):
    user_id = make_user(pg)
    veg_dish = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")

    def toggler(diet):
        def call():
            with pg() as db:
                return user_service.update_profile(db, db.get(User, user_id), ProfileUpdateRequest(diet=diet))
        return call

    work = []
    for i in range(10):
        work.append(add_in_new_session(pg, user_id, veg_dish["id"]))
        work.append(toggler("veg" if i % 2 == 0 else "nonveg"))
    results = run_together(work, timeout=120)
    unexpected = [r for kind, r in results if kind == "err" and not isinstance(r, CommerceError)]
    assert unexpected == [], unexpected                                   # in particular: no DeadlockDetected
    added = sum(1 for (kind, _), fn in zip(results, work) if kind == "ok" and fn.__qualname__.startswith("add_in_new_session"))
    with pg() as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        assert s.scalar(select(CartItem.quantity).where(CartItem.cart_id == cart.id)) == added
        assert cart.version >= 1 + added


def test_a_rejected_operation_rolls_back_and_releases_its_locks(pg):
    user_id = make_user(pg)
    d1 = find_dish(city="Bengaluru")
    other = other_restaurant_dish(d1)
    with pg() as db:
        cart_service.add_item(db, user_id, d1["id"], 2)
    with pg() as db, pytest.raises(CommerceError):
        cart_service.add_item(db, user_id, other["id"], 1)               # RESTAURANT_MISMATCH
    with pg() as s:
        cart = s.scalar(select(Cart).where(Cart.user_id == user_id))
        assert cart.version == 2 and cart.restaurant_id == d1["restaurant_id"]
    start = time.monotonic()
    with pg() as db:
        cart_service.add_item(db, user_id, d1["id"], 1)                  # would hang if the failed transaction kept its locks
    assert time.monotonic() - start < 10


# ---------------- simulator and cancellation ----------------
def test_cancellation_racing_the_simulator_always_ends_cancelled(pg):
    user_id = make_user(pg)
    order_ids = [order_row(pg, user_id) for _ in range(10)]
    def canceller(order_id):
        def call():
            with pg() as db:
                return order_service.cancel_order(db, user_id, order_id)
        return call
    def ticker():
        return process_tick(pg, now=NOW + timedelta(minutes=5), step_seconds=STEPS)
    results = run_together([canceller(i) for i in order_ids] + [ticker, ticker, ticker])
    cancels = results[:10]
    assert all(kind == "ok" for kind, _ in cancels), cancels             # PLACED and ACCEPTED are both cancellable
    with pg() as s:
        assert [s.get(Order, i).status for i in order_ids] == ["CANCELLED"] * 10   # no transition resurrected a cancelled order


def test_several_simulator_workers_perform_each_transition_exactly_once(pg):
    user_id = make_user(pg)
    order_ids = [order_row(pg, user_id) for _ in range(10)]
    now = NOW + timedelta(seconds=5)
    results = run_together([lambda: process_tick(pg, now=now, step_seconds=STEPS) for _ in range(8)])
    assert all(kind == "ok" for kind, _ in results), results
    assert sum(value for _, value in results) == 10                      # not 80: every order moved exactly once
    with pg() as s:
        assert {s.get(Order, i).status for i in order_ids} == {"ACCEPTED"}


# ---------------- numeric precision, timezones, constraints ----------------
def test_money_is_exact_in_numeric_columns(pg):
    user_id = make_user(pg)
    dish = find_dish(city="Bengaluru")
    with pg() as s, s.begin():
        s.get(Dish, dish["id"]).price = Decimal("0.10")
    with pg() as db:
        view = cart_service.add_item(db, user_id, dish["id"], 3)
    assert str(view.total) == "0.30"                                      # 0.1 * 3 with floats would be 0.30000000000000004
    with pg() as s, s.begin():
        s.get(Dish, dish["id"]).price = Decimal(str(dish["price"]))      # restore the dataset value
    big = Decimal("99999999.99")
    with pg() as s, s.begin():
        order = Order(user_id=user_id, restaurant_id="R001", total=big, eta_minutes=1, delivery_city="Bengaluru")
        s.add(order)
        s.flush()
        order_id = order.id
    with pg() as s:
        assert s.get(Order, order_id).total == big


def test_timestamps_are_timezone_aware_and_keep_the_instant(pg):
    user_id = make_user(pg)
    ist = timezone(timedelta(hours=5, minutes=30))
    placed = datetime(2026, 1, 1, 17, 30, 0, tzinfo=ist)                  # 12:00 UTC
    order_id = order_row(pg, user_id, updated_at=placed)
    with pg() as s:
        order = s.get(Order, order_id)
        assert order.created_at.tzinfo is not None and order.created_at == NOW
        user = s.get(User, user_id)
        assert user.created_at.tzinfo is not None and abs(datetime.now(timezone.utc) - user.created_at) < timedelta(minutes=5)


@pytest.mark.parametrize("make", [
    lambda uid: Order(user_id=uid, restaurant_id="R001", total=Decimal("-1"), eta_minutes=1, delivery_city="Bengaluru"),
    lambda uid: Order(user_id=uid, restaurant_id="R001", total=Decimal("1"), eta_minutes=1, delivery_city="Bengaluru", status="SHIPPED"),
    lambda uid: Order(user_id=uid, restaurant_id="R001", total=Decimal("1"), eta_minutes=-5, delivery_city="Bengaluru"),
    lambda uid: Cart(user_id=uid, version=0),
])
def test_postgresql_enforces_the_check_constraints(pg, make):
    user_id = make_user(pg)
    with pytest.raises(IntegrityError):
        with pg() as s, s.begin():
            s.add(make(user_id))


def test_postgresql_enforces_uniqueness_and_foreign_keys(pg):
    user_id = make_user(pg)
    with pg() as s, s.begin():
        cart = Cart(user_id=user_id)
        s.add(cart)
        s.flush()
        s.add(CartItem(cart_id=cart.id, dish_id="D0001", quantity=1))
        cart_id = cart.id
    with pytest.raises(IntegrityError):                                    # duplicate (cart, dish)
        with pg() as s, s.begin():
            s.add(CartItem(cart_id=cart_id, dish_id="D0001", quantity=1))
    with pytest.raises(IntegrityError):                                    # unknown dish
        with pg() as s, s.begin():
            s.add(CartItem(cart_id=cart_id, dish_id="D9999", quantity=1))
    other = make_user(pg)
    with pytest.raises(IntegrityError):                                    # confirmation pairing a user with someone else's cart
        with pg() as s, s.begin():
            s.add(OrderConfirmation(
                user_id=other, cart_id=cart_id, cart_version=1, restaurant_id="R001", preview_total=Decimal("1"), snapshot={},
                requires_high_value_confirmation=False, created_at=NOW, expires_at=NOW + timedelta(minutes=10)))
