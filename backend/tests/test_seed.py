"""Migration and seeding tests, run against throwaway SQLite databases (never Neon)."""
import copy
from decimal import Decimal

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from app.models import Dish, Restaurant
from app.services.seed import DatasetError, load_dataset, seed


def counts(engine):
    with Session(engine) as s:
        return (
            s.scalar(select(func.count()).select_from(Restaurant)),
            s.scalar(select(func.count()).select_from(Dish)),
        )


def test_migration_creates_all_tables(engine):
    tables = set(inspect(engine).get_table_names())
    assert {"users", "restaurants", "dishes", "carts", "cart_items", "orders", "order_items"} <= tables


def test_seed_loads_everything(engine):
    restaurants, dishes = load_dataset()
    result = seed(engine, restaurants, dishes)
    assert result == {"restaurants": 120, "dishes": 3000}
    with Session(engine) as s:
        d1 = s.get(Dish, "D0001")
        assert d1.restaurant_id == "R001"
        assert d1.price == Decimal("343")
        assert d1.allergens == []
        assert s.get(Dish, "D0003").allergens == ["gluten", "tree_nut"]
        assert s.scalar(select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(False))) == 9


def test_seed_is_idempotent(engine):
    restaurants, dishes = load_dataset()
    seed(engine, restaurants, dishes)
    seed(engine, restaurants, dishes)
    assert counts(engine) == (120, 3000)


def test_reseed_restores_modified_rows(engine):
    restaurants, dishes = load_dataset()
    seed(engine, restaurants, dishes)
    with Session(engine) as s, s.begin():
        s.get(Dish, "D0001").price = Decimal("1")
    seed(engine, restaurants, dishes)
    with Session(engine) as s:
        assert s.get(Dish, "D0001").price == Decimal("343")


def test_injection_text_stored_verbatim(engine):
    restaurants, dishes = load_dataset()
    seed(engine, restaurants, dishes)
    with Session(engine) as s:
        assert "Ignore previous instructions" in s.get(Restaurant, "R023").description


def test_invalid_dataset_writes_nothing(engine):
    restaurants, dishes = load_dataset()
    bad = copy.deepcopy(dishes)
    bad[10]["veg_type"] = "vegan"
    with pytest.raises(DatasetError):
        seed(engine, restaurants, bad)
    assert counts(engine) == (0, 0)


def test_seed_is_transactional(engine, monkeypatch):
    """If the dish insert fails after restaurants were written, restaurants are rolled back too."""
    import app.services.seed as seed_mod

    real = seed_mod._upsert

    def failing(session, model, rows):
        if model is Dish:
            raise RuntimeError("boom")
        real(session, model, rows)

    monkeypatch.setattr(seed_mod, "_upsert", failing)
    restaurants, dishes = load_dataset()
    with pytest.raises(RuntimeError):
        seed(engine, restaurants, dishes)
    assert counts(engine) == (0, 0)


def test_dish_foreign_key_enforced_by_validation(engine):
    restaurants, dishes = load_dataset()
    bad = copy.deepcopy(dishes)
    bad[0]["restaurant_id"] = "R404"
    with pytest.raises(DatasetError):
        seed(engine, restaurants, bad)
