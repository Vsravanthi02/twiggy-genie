"""Loads the supplied dataset from data/ into the database, preserving original IDs.

Usage (from repo root):  python scripts/seed_database.py
Safe to run repeatedly: it validates first, then upserts in a single transaction.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.database import make_engine  # noqa: E402
from app.services.seed import DatasetError, load_dataset, seed  # noqa: E402


def main() -> int:
    restaurants, dishes = load_dataset()
    print(f"Loaded {len(restaurants)} restaurants and {len(dishes)} dishes from data/")
    try:
        counts = seed(make_engine(), restaurants, dishes)
    except DatasetError as exc:
        print(f"Dataset validation failed, nothing written: {exc}")
        return 1
    print(f"Seed complete. Table row counts: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())