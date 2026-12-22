"""Dataset integrity checks on the supplied files in data/ (no database needed)."""
import csv
import copy

import pytest

from app.services.seed import DATA_DIR, DatasetError, load_dataset, validate_dataset


@pytest.fixture(scope="module")
def dataset():
    return load_dataset()


def test_counts(dataset):
    restaurants, dishes = dataset
    assert len(restaurants) == 120
    assert len(dishes) == 3000


def test_original_ids_preserved(dataset):
    restaurants, dishes = dataset
    assert [r["id"] for r in restaurants] == [f"R{i:03d}" for i in range(1, 121)]
    assert [d["id"] for d in dishes] == [f"D{i:04d}" for i in range(1, 3001)]


def test_25_dishes_per_restaurant(dataset):
    restaurants, dishes = dataset
    for r in restaurants:
        assert sum(d["restaurant_id"] == r["id"] for d in dishes) == 25


def test_dataset_is_valid(dataset):
    validate_dataset(*dataset)


def test_intents_count():
    import json

    assert len(json.loads((DATA_DIR / "intents.json").read_text(encoding="utf-8"))) == 40


def test_json_and_csv_agree(dataset):
    restaurants, dishes = dataset
    with open(DATA_DIR / "restaurants.csv", encoding="utf-8", newline="") as f:
        assert [r["id"] for r in csv.DictReader(f)] == [r["id"] for r in restaurants]
    with open(DATA_DIR / "dishes.csv", encoding="utf-8", newline="") as f:
        assert [r["id"] for r in csv.DictReader(f)] == [d["id"] for d in dishes]


def test_validation_rejects_bad_data(dataset):
    restaurants, dishes = dataset
    bad = copy.deepcopy(dishes)
    bad[0]["restaurant_id"] = "R999"
    with pytest.raises(DatasetError, match="unknown restaurant_id"):
        validate_dataset(restaurants, bad)

    bad = copy.deepcopy(dishes)
    bad[1]["veg_type"] = "vegan"
    with pytest.raises(DatasetError, match="veg_type"):
        validate_dataset(restaurants, bad)

    with pytest.raises(DatasetError, match="expected 3000 dishes"):
        validate_dataset(restaurants, dishes[:-1])
