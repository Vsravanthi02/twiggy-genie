"""Helpers for commerce tests: pick dishes/restaurants from the real dataset by property."""
from functools import lru_cache

from app.services.seed import load_dataset


@lru_cache
def data():
    restaurants, dishes = load_dataset()
    return {r["id"]: r for r in restaurants}, dishes


def restaurants_where(**conds):
    rs, _ = data()
    return [r for r in rs.values() if all(r[k] == v for k, v in conds.items())]


def find_dish(*, city="Bengaluru", is_open=True, veg_type=None, jain=None, has_allergen=None, no_allergen=None,
              restaurant_id=None, exclude=(), min_price=None, max_price=None, name=None, nth=0):
    """The nth dish (by id) matching every given property. Raises if there is none (tests must not silently pass)."""
    rs, dishes = data()
    found = []
    for d in dishes:
        r = rs[d["restaurant_id"]]
        if city is not None and r["city"] != city: continue
        if is_open is not None and r["is_open"] != is_open: continue
        if restaurant_id is not None and d["restaurant_id"] != restaurant_id: continue
        if veg_type is not None and d["veg_type"] != veg_type: continue
        if jain is not None and d["jain_friendly"] != jain: continue
        if has_allergen is not None and has_allergen not in d["allergens"]: continue
        if no_allergen is not None and no_allergen in d["allergens"]: continue
        if d["id"] in exclude: continue
        if min_price is not None and d["price"] < min_price: continue
        if max_price is not None and d["price"] > max_price: continue
        if name is not None and d["name"] != name: continue
        found.append(d)
    assert len(found) > nth, f"no dataset dish matches the requested properties (nth={nth})"
    return found[nth]


def other_restaurant_dish(first, **kw):
    """A dish from a DIFFERENT restaurant in the same city as `first`."""
    rs, dishes = data()
    return find_dish(city=rs[first["restaurant_id"]]["city"], exclude={d["id"] for d in dishes if d["restaurant_id"] == first["restaurant_id"]}, **kw)