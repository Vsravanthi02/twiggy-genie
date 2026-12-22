"""Dataset loading, validation and idempotent seeding (restaurants and dishes only)."""
import json
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.config import REPO_ROOT
from app.models import Dish, Restaurant

DATA_DIR = REPO_ROOT / "data"
EXPECTED_RESTAURANTS = 120
EXPECTED_DISHES = 3000
VEG_TYPES = {"veg", "egg", "nonveg"}


class DatasetError(ValueError):
    """Raised when the dataset files are inconsistent. Nothing is written to the database."""


def load_dataset(data_dir: Path = DATA_DIR) -> tuple[list[dict], list[dict]]:
    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8"))
    return restaurants, dishes


def validate_dataset(restaurants: list[dict], dishes: list[dict], *, expect_counts: bool = True) -> None:
    errors: list[str] = []
    if expect_counts:
        if len(restaurants) != EXPECTED_RESTAURANTS:
            errors.append(f"expected {EXPECTED_RESTAURANTS} restaurants, got {len(restaurants)}")
        if len(dishes) != EXPECTED_DISHES:
            errors.append(f"expected {EXPECTED_DISHES} dishes, got {len(dishes)}")

    rest_ids = [r["id"] for r in restaurants]
    dish_ids = [d["id"] for d in dishes]
    if len(set(rest_ids)) != len(rest_ids):
        errors.append("duplicate restaurant ids")
    if len(set(dish_ids)) != len(dish_ids):
        errors.append("duplicate dish ids")

    known = set(rest_ids)
    for r in restaurants:
        if not 1 <= r["price_band"] <= 4:
            errors.append(f"{r['id']}: price_band out of range")
        if not 0 <= r["rating"] <= 5:
            errors.append(f"{r['id']}: rating out of range")
        if not isinstance(r["is_open"], bool):
            errors.append(f"{r['id']}: is_open is not a boolean")
    for d in dishes:
        if d["restaurant_id"] not in known:
            errors.append(f"{d['id']}: unknown restaurant_id {d['restaurant_id']}")
        if d["veg_type"] not in VEG_TYPES:
            errors.append(f"{d['id']}: bad veg_type {d['veg_type']!r}")
        if not 0 <= d["spice_level"] <= 5:
            errors.append(f"{d['id']}: spice_level out of range")
        if d["price"] < 0:
            errors.append(f"{d['id']}: negative price")
        if not isinstance(d["allergens"], list):
            errors.append(f"{d['id']}: allergens is not a list")
    if errors:
        raise DatasetError("; ".join(errors[:20]) + (f" (+{len(errors) - 20} more)" if len(errors) > 20 else ""))


def _upsert(session: Session, model, rows: list[dict]) -> None:
    """INSERT ... ON CONFLICT (id) DO UPDATE, so re-running the seed never duplicates rows."""
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise RuntimeError(f"unsupported dialect {dialect}")
    stmt = insert(model)
    update_cols = {c.name: stmt.excluded[c.name] for c in model.__table__.columns if c.name != "id"}
    session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols), rows)


def seed(engine: Engine, restaurants: list[dict], dishes: list[dict]) -> dict:
    """Validate, then upsert everything in ONE transaction: all rows are written or none are.

    Existing rows with ids in the dataset are overwritten with dataset values; rows not in the
    dataset are left alone (the seed never deletes).
    """
    validate_dataset(restaurants, dishes)
    dish_rows = [{**d, "price": Decimal(str(d["price"]))} for d in dishes]
    with Session(engine) as session, session.begin():
        _upsert(session, Restaurant, restaurants)  # parents first (foreign key)
        _upsert(session, Dish, dish_rows)
        counts = {
            "restaurants": session.scalar(select(func.count()).select_from(Restaurant)),
            "dishes": session.scalar(select(func.count()).select_from(Dish)),
        }
    return counts