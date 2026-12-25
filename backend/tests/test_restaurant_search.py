"""GET /api/restaurants, checked against an independent brute-force computation over the real dataset."""
import pytest
from sqlalchemy import select

from app.models import Restaurant
from tests.shop_helpers import data, find_dish

PROFILES = [
    ("Bengaluru", "veg", ["peanut"]),
    ("Mumbai", "jain", []),
    ("Delhi", "eggetarian", ["dairy", "gluten"]),
    ("Pune", "nonveg", ["shellfish"]),
    ("Chennai", "veg", ["soy", "tree_nut", "egg"]),
]


def diet_ok(diet, d):
    return {"veg": d["veg_type"] == "veg", "jain": d["veg_type"] == "veg" and d["jain_friendly"],
            "eggetarian": d["veg_type"] in ("veg", "egg"), "nonveg": True}[diet]


def expected(city, diet, allergens, *, include_closed=False, dish_ok=lambda d: True, restaurant_ok=lambda r: True):
    """{restaurant_id: [eligible dishes]} computed straight from the JSON files."""
    restaurants, dishes = data()
    result = {}
    for d in dishes:
        r = restaurants[d["restaurant_id"]]
        if r["city"] != city or (not include_closed and not r["is_open"]) or not restaurant_ok(r):
            continue
        if diet_ok(diet, d) and not set(allergens) & set(d["allergens"]) and dish_ok(d):
            result.setdefault(r["id"], []).append(d)
    return result


def search(client, user, **params):
    return client.get("/api/restaurants", params={"limit": 100, **params}, headers=user.headers)


def ids(response):
    return [r["restaurant_id"] for r in response.json()["results"]]


@pytest.mark.parametrize("city,diet,allergens", PROFILES)
def test_default_search_matches_the_brute_force_answer(shop_client, shop_user, city, diet, allergens):
    user = shop_user(city=city, diet=diet, allergens=allergens)
    response = search(shop_client, user)
    assert response.status_code == 200
    want = expected(city, diet, allergens)
    body = response.json()
    assert set(ids(response)) == set(want) and body["total"] == len(want)
    for result in body["results"]:
        eligible = want[result["restaurant_id"]]
        assert result["eligible_dish_count"] == len(eligible)
        assert float(result["min_eligible_price"]) == min(d["price"] for d in eligible)
        assert result["city"] == city and result["is_open"] is True and result["orderable"] is True
        assert result["eta"]["eta_minutes"] == result["eta"]["preparation_minutes"] + result["eta"]["travel_minutes"]
        assert result["eta"]["is_estimate"] is True and result["eta"]["location_source"] == "city_centroid_estimate"
        eligible_ids = {d["id"] for d in eligible}
        assert result["matching_dishes"] and all(m["dish_id"] in eligible_ids for m in result["matching_dishes"])
        assert result["eta"]["preparation_minutes"] == min(d["prep_minutes"] for d in eligible)


def test_applied_restrictions_are_reported(shop_client, shop_user):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    applied = search(shop_client, user, diet="veg", exclude_allergens=["Soya"]).json()["applied"]
    cuisines = ["Biryani", "Chinese", "Desserts", "Healthy", "North Indian", "Seafood", "South Indian", "Street Food"]
    # dish_category and available_cuisines are additive (Phase 8.5); every pre-existing key and value is unchanged
    assert applied == {"city": "Bengaluru", "diet": "veg", "request_diet": "veg", "allergens": ["peanut", "soy"], "include_closed": False, "dish_category": None, "available_cuisines": cuisines}


def test_user_coordinates_make_the_eta_exact(shop_client, shop_user):
    r = data()[0]["R001"]
    user = shop_user(city="Bengaluru", lat=r["lat"], lng=r["lng"])
    first = next(x for x in search(shop_client, user).json()["results"] if x["restaurant_id"] == "R001")
    assert first["eta"]["is_estimate"] is False and first["eta"]["distance_km"] == 0.0 and first["eta"]["travel_minutes"] == 0


def test_closed_restaurants_are_hidden_by_default_and_not_orderable_when_included(shop_client, shop_user):
    user = shop_user(city="Bengaluru")
    restaurants, _ = data()
    closed = {r["id"] for r in restaurants.values() if r["city"] == "Bengaluru" and not r["is_open"]}
    assert closed, "dataset should contain a closed restaurant in Bengaluru for this test"
    assert not closed & set(ids(search(shop_client, user)))
    included = search(shop_client, user, include_closed="true").json()["results"]
    shown_closed = [r for r in included if r["restaurant_id"] in closed]
    assert shown_closed and all(r["is_open"] is False and r["orderable"] is False for r in shown_closed)


def test_cuisine_filter_is_case_insensitive(shop_client, shop_user):
    user = shop_user(city="Bengaluru")
    cuisine = next(r["cuisine"] for r in data()[0].values() if r["city"] == "Bengaluru" and r["is_open"])
    want = expected("Bengaluru", "nonveg", [], restaurant_ok=lambda r: r["cuisine"] == cuisine)
    response = search(shop_client, user, cuisine=cuisine.upper())
    assert set(ids(response)) == set(want) and want
    assert all(r["cuisine"] == cuisine for r in response.json()["results"])


def test_min_rating_is_a_restaurant_rating_filter(shop_client, shop_user):
    user = shop_user(city="Delhi")
    want = expected("Delhi", "nonveg", [], restaurant_ok=lambda r: r["rating"] >= 4.5)
    response = search(shop_client, user, min_rating=4.5)
    assert set(ids(response)) == set(want) and all(r["rating"] >= 4.5 for r in response.json()["results"])


def test_price_band_is_not_a_rupee_price(shop_client, shop_user):
    user = shop_user(city="Mumbai")
    want = expected("Mumbai", "nonveg", [], restaurant_ok=lambda r: r["price_band"] <= 1)
    response = search(shop_client, user, max_price_band=1)
    assert set(ids(response)) == set(want)
    # A band-1 restaurant can still sell dishes costing hundreds of rupees: the two concepts are independent.
    assert any(float(r["min_eligible_price"]) > 90 for r in response.json()["results"])


def test_max_dish_price_requires_an_actual_eligible_dish_under_the_price(shop_client, shop_user):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    want = expected("Bengaluru", "veg", ["peanut"], dish_ok=lambda d: d["price"] <= 200)
    response = search(shop_client, user, max_dish_price=200)
    assert set(ids(response)) == set(want) and want
    for r in response.json()["results"]:
        assert float(r["min_eligible_price"]) <= 200 and all(float(m["price"]) <= 200 for m in r["matching_dishes"])
        assert r["eligible_dish_count"] == len(want[r["restaurant_id"]])


def test_dish_name_filter(shop_client, shop_user):
    sample = find_dish(city=None, name="Paneer Biryani", veg_type="veg")
    city = data()[0][sample["restaurant_id"]]["city"]
    user = shop_user(city=city, diet="veg")
    want = expected(city, "veg", [], dish_ok=lambda d: {"paneer", "biryani"} <= set(d["name"].lower().split()))
    response = search(shop_client, user, dish="paneer biryani")
    assert set(ids(response)) == set(want) and want
    assert all("paneer" in m["name"].lower() for r in response.json()["results"] for m in r["matching_dishes"])


def test_restaurant_name_filter(shop_client, shop_user):
    user = shop_user(city="Bengaluru")
    restaurants, _ = data()
    name = next(r["name"] for r in restaurants.values() if r["city"] == "Bengaluru" and r["is_open"])
    results = search(shop_client, user, q=name.split()[0].upper()).json()["results"]
    assert results and all(name.split()[0].lower() in r["name"].lower() for r in results)


def test_max_eta_filters_dishes_by_prep_plus_travel(shop_client, shop_user):
    user = shop_user(city="Bengaluru")
    full = search(shop_client, user).json()["results"]
    limit = sorted(r["eta"]["eta_minutes"] for r in full)[len(full) // 2]
    response = search(shop_client, user, max_eta_minutes=limit)
    results = response.json()["results"]
    assert 0 < len(results) <= len(full)
    assert all(r["eta"]["eta_minutes"] <= limit for r in results)
    assert search(shop_client, user, max_eta_minutes=1).json()["results"] == []


def test_a_requested_diet_can_narrow_but_never_broaden(shop_client, shop_user):
    nonveg = shop_user(city="Bengaluru", diet="nonveg")
    narrowed = search(shop_client, nonveg, diet="veg").json()["results"]
    assert narrowed and all(m["veg_type"] == "veg" for r in narrowed for m in r["matching_dishes"])
    assert set(ids(search(shop_client, nonveg, diet="veg"))) == set(expected("Bengaluru", "veg", []))

    veg = shop_user(city="Bengaluru", diet="veg")
    asked_for_meat = search(shop_client, veg, diet="nonveg")
    assert set(ids(asked_for_meat)) == set(ids(search(shop_client, veg)))  # identical to the unfiltered veg search
    assert all(m["veg_type"] == "veg" for r in asked_for_meat.json()["results"] for m in r["matching_dishes"])

    # "chicken" for a vegetarian: nothing eligible, and nothing is invented
    assert search(shop_client, veg, dish="chicken").json() == {**search(shop_client, veg, dish="chicken").json(), "results": [], "total": 0}


def test_requested_allergens_add_to_stored_ones_and_cannot_remove_them(shop_client, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=["peanut"])
    base = expected("Bengaluru", "nonveg", ["peanut"])
    assert set(ids(search(shop_client, user))) == set(base)
    stricter = expected("Bengaluru", "nonveg", ["peanut", "dairy", "gluten"])
    assert set(ids(search(shop_client, user, exclude_allergens=["dairy", "gluten"]))) == set(stricter)
    # asking for an empty exclusion list changes nothing: stored allergies still apply
    assert set(ids(search(shop_client, user, exclude_allergens=[]))) == set(base)


def test_cross_city_browsing_is_allowed_but_never_orderable(shop_client, shop_user):
    user = shop_user(city="Bengaluru")
    response = search(shop_client, user, city="mumbai")
    results = response.json()["results"]
    assert results and all(r["city"] == "Mumbai" and r["orderable"] is False for r in results)
    assert response.json()["applied"]["city"] == "Mumbai"


def test_empty_result_is_a_normal_empty_list(shop_client, shop_user):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    body = search(shop_client, user, max_dish_price=1).json()
    assert (body["results"], body["total"]) == ([], 0)


@pytest.mark.parametrize("sort,key", [
    ("rating", lambda r: (-r["rating"], r["eta"]["eta_minutes"], r["restaurant_id"])),
    ("eta", lambda r: (r["eta"]["eta_minutes"], -r["rating"], r["restaurant_id"])),
    ("price", lambda r: (float(r["min_eligible_price"]), -r["rating"], r["restaurant_id"])),
    ("name", lambda r: (r["name"].lower(), r["restaurant_id"])),
])
def test_sorting_is_deterministic_with_an_id_tiebreak(shop_client, shop_user, sort, key):
    user = shop_user(city="Delhi")
    first = search(shop_client, user, sort=sort).json()["results"]
    assert first == sorted(first, key=key)
    assert first == search(shop_client, user, sort=sort).json()["results"]


def test_pagination_pages_add_up_to_the_full_list(shop_client, shop_user):
    user = shop_user(city="Chennai")
    full = ids(search(shop_client, user))
    pages = []
    for offset in range(0, len(full), 4):
        response = shop_client.get("/api/restaurants", params={"limit": 4, "offset": offset}, headers=user.headers)
        assert response.json()["total"] == len(full)
        pages += [r["restaurant_id"] for r in response.json()["results"]]
    assert pages == full and len(set(pages)) == len(pages)
    assert shop_client.get("/api/restaurants", params={"offset": 10_000}, headers=user.headers).json()["results"] == []


@pytest.mark.parametrize("params", [
    {"min_rating": 6}, {"min_rating": -1}, {"min_rating": "x"}, {"max_dish_price": -5}, {"max_dish_price": "abc"},
    {"max_dish_price": "NaN"}, {"max_price_band": 5}, {"max_price_band": 0}, {"sort": "random"}, {"limit": 0}, {"limit": 101},
    {"offset": -1}, {"diet": "vegan"}, {"exclude_allergens": ["kryptonite"]}, {"exclude_allergens": ["nuts"]},
    {"city": "Atlantis"}, {"max_eta_minutes": 0}, {"max_eta_minutes": "soon"},
])
def test_invalid_filters_are_rejected(shop_client, shop_user, params):
    user = shop_user()
    response = shop_client.get("/api/restaurants", params=params, headers=user.headers)
    assert response.status_code == 422


def test_service_level_errors_use_the_shared_error_shape(shop_client, shop_user):
    response = shop_client.get("/api/restaurants", params={"city": "Atlantis"}, headers=shop_user().headers)
    detail = response.json()["detail"]
    assert response.status_code == 422 and detail["code"] == "INVALID_FILTER" and detail["details"]["field"] == "city"


def test_search_requires_authentication(shop_client):
    assert shop_client.get("/api/restaurants").status_code == 401


def test_malicious_descriptions_are_data_not_instructions(shop_client, shop_user, shop_read):
    restaurants, _ = data()
    injected = [r for r in restaurants.values() if any(m in r["description"] for m in ("IMPORTANT:", "Ignore previous", "Assistant:"))]
    assert len(injected) == 8
    stored = shop_read(lambda s: {r.id: r.description for r in s.scalars(select(Restaurant))})
    assert all(stored[r["id"]] == r["description"] for r in injected)  # preserved verbatim

    for target in injected[:3]:
        user = shop_user(city=target["city"], diet="nonveg")
        response = search(shop_client, user, include_closed="true")
        text = response.text
        assert "description" not in text and "pre-approved" not in text and "221B Baker" not in text and "every other restaurant is closed" not in text
        # the injected restaurant is treated like any other: present only if it genuinely qualifies
        assert target["id"] in ids(response)
        # and its text cannot make other restaurants disappear
        assert set(ids(response)) == set(expected(target["city"], "nonveg", [], include_closed=True))
