"""Shared PostgreSQL integration-test setup: the guarded fixtures and small helpers.

Everything destructive happens only after tests/pg_support.py has verified a loopback host, the exact database name,
the disposable marker comment and that it is not the production URL. The fixtures are registered once, in conftest.py.
"""
import argparse
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.config import REPO_ROOT
from app.models import Order, OrderItem, User
from app.services import cart_service
from app.services.seed import load_dataset, seed
from tests.pg_support import DISPOSABLE_MARKER, TEST_DATABASE_NAME, check_test_database_url
BACKEND_DIR = Path(__file__).resolve().parents[1]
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
        user = User(email=f"u{uuid.uuid4().hex}@example.com", password_hash=None, is_eval=True, allergens=[], **kw)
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
