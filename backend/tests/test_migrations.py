"""Alembic migration tests on throwaway SQLite databases (never Neon)."""
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.database import Base
from app.models import Dish, Restaurant
from app.services.seed import load_dataset, seed
from tests.conftest import alembic_config, make_test_engine, migrate

ALL_TABLES = {
    "users", "restaurants", "dishes", "carts", "cart_items", "orders", "order_items", "order_confirmations",
}  # the original eight application tables; 0003 adds "conversations" and "conversation_messages" (see test_genie_persistence.py)


def columns(engine, table):
    return {c["name"]: c for c in inspect(engine).get_columns(table)}


def check_names(engine, table):
    return {c["name"] for c in inspect(engine).get_check_constraints(table)}


def test_fresh_database_migrates_to_head(db_url):
    migrate(db_url)
    engine = make_test_engine(db_url)
    assert ALL_TABLES <= set(inspect(engine).get_table_names())
    with engine.connect() as conn:
        assert conn.execute(text("select version_num from alembic_version")).scalar() == "0003"  # head (0003 adds the conversation tables)


def test_0002_schema_details(engine):
    users = columns(engine, "users")
    assert users["diet"]["nullable"] is False and users["password_hash"]["nullable"] is True
    assert users["is_eval"]["nullable"] is False and users["allergens"]["nullable"] is False
    assert {"delivery_address", "city", "lat", "lng", "default_budget", "updated_at"} <= set(users)
    assert {"ck_users_diet", "ck_users_email_lowercase", "ck_users_password_required"} <= check_names(engine, "users")

    assert {"version", "created_at"} <= set(columns(engine, "carts"))
    orders = columns(engine, "orders")
    assert orders["eta_minutes"]["nullable"] is False and orders["delivery_city"]["nullable"] is False
    assert orders["delivery_address"]["nullable"] is True
    conf = columns(engine, "order_confirmations")
    assert conf["consumed_at"]["nullable"] is True and conf["order_id"]["nullable"] is True
    assert {"ck_order_confirmations_expiry", "ck_order_confirmations_consumed"} <= check_names(engine, "order_confirmations")


def test_models_and_migrations_agree(engine):
    """No drift between the ORM models and the migrated schema (columns, nullability, tables)."""
    with engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    # Ignore type/default rendering differences SQLite reports; what matters is no missing/extra objects or nullability drift.
    significant = [d for d in diffs if (d[0] if isinstance(d, tuple) else d[0][0]) not in ("modify_type", "modify_default")]
    assert significant == [], significant


def test_upgrade_from_0001_preserves_dataset(db_url):
    migrate(db_url, "0001")
    engine = make_test_engine(db_url)
    restaurants, dishes = load_dataset()
    seed(engine, restaurants, dishes)  # data seeded under the OLD schema
    before = {}
    with Session(engine) as s:
        before["d1"] = (s.get(Dish, "D0001").name, s.get(Dish, "D0001").price)
        before["r23"] = s.get(Restaurant, "R023").description

    migrate(db_url, "head")
    engine.dispose()
    engine = make_test_engine(db_url)
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(Restaurant)) == 120
        assert s.scalar(select(func.count()).select_from(Dish)) == 3000
        assert (s.get(Dish, "D0001").name, s.get(Dish, "D0001").price) == before["d1"]
        assert s.get(Restaurant, "R023").description == before["r23"]
        assert "Ignore previous instructions" in before["r23"]
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []  # no broken references after table recreation


def test_upgrade_refuses_when_users_exist(db_url):
    """0002 adds mandatory columns without defaults, so it must refuse (not invent values) if users exist."""
    migrate(db_url, "0001")
    engine = make_test_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("insert into users (email, password_hash) values ('old@example.com', 'h')"))
    with pytest.raises(RuntimeError, match="Refusing to migrate"):
        migrate(db_url, "head")


def test_downgrade_to_0001_and_back(db_url):
    migrate(db_url)
    command.downgrade(alembic_config(db_url), "0001")
    engine = make_test_engine(db_url)
    assert "order_confirmations" not in set(inspect(engine).get_table_names())
    assert "diet" not in columns(engine, "users") and columns(engine, "users")["password_hash"]["nullable"] is False
    assert "version" not in columns(engine, "carts")
    engine.dispose()
    migrate(db_url)  # and up again
    assert "order_confirmations" in set(inspect(make_test_engine(db_url)).get_table_names())
