"""GET /api/restaurants/{id}/menu."""
import pytest

from tests.shop_helpers import data, restaurants_where
from tests.test_restaurant_search import diet_ok


def menu(client, user, restaurant_id, **params):
    return client.get(f"/api/restaurants/{restaurant_id}/menu", params={"limit": 100, **params}, headers=user.headers)


def dishes_of(restaurant_id):
    return [d for d in data()[1] if d["restaurant_id"] == restaurant_id]


def open_restaurant(city="Bengaluru"):
    return next(r for r in restaurants_where(city=city, is_open=True))


def test_menu_lists_only_compatible_dishes_by_default(shop_client, shop_user):
    r = open_restaurant()
    user = shop_user(city="Bengaluru", diet="veg", allergens=["gluten"])
    body = menu(shop_client, user, r["id"]).json()
    want = {d["id"] for d in dishes_of(r["id"]) if diet_ok("veg", d) and "gluten" not in d["allergens"]}
    assert {i["dish_id"] for i in body["items"]} == want and body["total"] == len(want)
    assert all(i["orderable"] and i["unavailable_reason"] is None for i in body["items"])
    assert body["restaurant"]["orderable"] is True and body["restaurant"]["ordering_note"] is None
    assert body["diet"] == "veg" and body["allergens"] == ["gluten"]
    assert set(body["items"][0]) >= {"dish_id", "name", "veg_type", "jain_friendly", "spice_level", "allergens", "price", "prep_minutes", "rating"}


def test_include_incompatible_shows_everything_and_marks_each_reason(shop_client, shop_user):
    r = next(
        r for r in restaurants_where(city="Bengaluru", is_open=True)
        if any(d["veg_type"] == "veg" and set(d["allergens"]) & {"dairy", "soy"} for d in dishes_of(r["id"]))
        and any(d["veg_type"] != "veg" for d in dishes_of(r["id"]))
        and any(d["veg_type"] == "veg" and not set(d["allergens"]) & {"dairy", "soy"} for d in dishes_of(r["id"]))
    )
    user = shop_user(city="Bengaluru", diet="veg", allergens=["dairy", "soy"])
    body = menu(shop_client, user, r["id"], include_incompatible="true").json()
    all_dishes = {d["id"]: d for d in dishes_of(r["id"])}
    assert {i["dish_id"] for i in body["items"]} == set(all_dishes)
    seen = set()
    for item in body["items"]:
        d = all_dishes[item["dish_id"]]
        if not diet_ok("veg", d):
            assert (item["orderable"], item["unavailable_reason"]["code"]) == (False, "DIET_VIOLATION")
        elif set(d["allergens"]) & {"dairy", "soy"}:
            assert (item["orderable"], item["unavailable_reason"]["code"]) == (False, "ALLERGEN_VIOLATION")
            assert item["unavailable_reason"]["conflicting_allergens"] == sorted(set(d["allergens"]) & {"dairy", "soy"})
        else:
            assert item["orderable"] is True
        seen.add(item["unavailable_reason"]["code"] if item["unavailable_reason"] else None)
    assert seen == {None, "DIET_VIOLATION", "ALLERGEN_VIOLATION"}


def test_jain_user_sees_only_jain_friendly_vegetarian_dishes(shop_client, shop_user):
    r = open_restaurant()
    body = menu(shop_client, shop_user(city="Bengaluru", diet="jain"), r["id"]).json()
    assert body["items"] and all(i["veg_type"] == "veg" and i["jain_friendly"] for i in body["items"])
    assert {i["dish_id"] for i in body["items"]} == {d["id"] for d in dishes_of(r["id"]) if diet_ok("jain", d)}


def test_jain_only_filter_narrows_a_vegetarian_user(shop_client, shop_user):
    r = open_restaurant()
    veg = shop_user(city="Bengaluru", diet="veg")
    plain = {i["dish_id"] for i in menu(shop_client, veg, r["id"]).json()["items"]}
    jain = menu(shop_client, veg, r["id"], jain_only="true").json()["items"]
    assert jain and {i["dish_id"] for i in jain} < plain and all(i["jain_friendly"] for i in jain)


def test_request_diet_never_broadens_the_stored_diet(shop_client, shop_user):
    r = open_restaurant()
    veg = shop_user(city="Bengaluru", diet="veg")
    asked = menu(shop_client, veg, r["id"], diet="nonveg").json()["items"]
    assert {i["dish_id"] for i in asked} == {i["dish_id"] for i in menu(shop_client, veg, r["id"]).json()["items"]}
    assert all(i["veg_type"] == "veg" for i in asked)
    # even when browsing incompatible dishes, a narrowing filter still hides what doesn't match it
    only_veg = menu(shop_client, shop_user(city="Bengaluru", diet="nonveg"), r["id"], diet="veg", include_incompatible="true").json()["items"]
    assert only_veg and all(i["veg_type"] == "veg" for i in only_veg)


def test_extra_allergen_exclusions_are_added(shop_client, shop_user):
    r = open_restaurant()
    user = shop_user(city="Bengaluru", allergens=["peanut"])
    items = menu(shop_client, user, r["id"], exclude_allergens=["egg"]).json()["items"]
    assert items and all("egg" not in i["allergens"] and "peanut" not in i["allergens"] for i in items)


def test_price_rating_spice_and_name_filters(shop_client, shop_user):
    r = open_restaurant()
    user = shop_user(city="Bengaluru")
    ds = dishes_of(r["id"])
    ids_ = lambda **p: {i["dish_id"] for i in menu(shop_client, user, r["id"], **p).json()["items"]}
    median = sorted(d["price"] for d in ds)[len(ds) // 2]
    assert ids_(max_price=median) == {d["id"] for d in ds if d["price"] <= median}
    assert ids_(min_rating=4.0) == {d["id"] for d in ds if d["rating"] >= 4.0}
    assert ids_(min_spice=3, max_spice=4) == {d["id"] for d in ds if 3 <= d["spice_level"] <= 4}
    word = ds[0]["name"].split()[0]
    assert ids_(q=word.lower()) == {d["id"] for d in ds if word.lower() in d["name"].lower()}
    assert ids_(q="zzzz-nothing") == set()


@pytest.mark.parametrize("sort,key", [
    ("name", lambda i: (i["name"].lower(), i["dish_id"])), ("price", lambda i: (float(i["price"]), i["dish_id"])),
    ("rating", lambda i: (-i["rating"], i["dish_id"])), ("prep", lambda i: (i["prep_minutes"], i["dish_id"])),
])
def test_sorting_is_stable_and_pagination_is_consistent(shop_client, shop_user, sort, key):
    r = open_restaurant()
    user = shop_user(city="Bengaluru")
    full = menu(shop_client, user, r["id"], sort=sort).json()["items"]
    assert full == sorted(full, key=key)
    paged = []
    for offset in range(0, len(full), 7):
        paged += shop_client.get(f"/api/restaurants/{r['id']}/menu", params={"sort": sort, "limit": 7, "offset": offset}, headers=user.headers).json()["items"]
    assert paged == full


def test_nonexistent_restaurant_is_a_structured_404(shop_client, shop_user):
    response = menu(shop_client, shop_user(), "R999")
    assert response.status_code == 404 and response.json()["detail"]["code"] == "RESTAURANT_NOT_FOUND"


def test_closed_restaurant_can_be_browsed_but_nothing_is_orderable(shop_client, shop_user):
    closed = restaurants_where(city="Bengaluru", is_open=False)[0]
    body = menu(shop_client, shop_user(city="Bengaluru"), closed["id"]).json()
    assert body["restaurant"]["is_open"] is False and body["restaurant"]["orderable"] is False and body["restaurant"]["ordering_note"]
    assert body["items"] and all(i["orderable"] is False and i["unavailable_reason"]["code"] == "RESTAURANT_CLOSED" for i in body["items"])


def test_restaurant_in_another_city_is_browsable_but_not_orderable(shop_client, shop_user):
    r = open_restaurant("Mumbai")
    body = menu(shop_client, shop_user(city="Bengaluru"), r["id"]).json()
    assert body["restaurant"]["orderable"] is False
    assert body["items"] and all(i["unavailable_reason"]["code"] == "CITY_MISMATCH" for i in body["items"])


def test_eta_travel_is_reported(shop_client, shop_user):
    r = open_restaurant()
    eta = menu(shop_client, shop_user(city="Bengaluru"), r["id"]).json()["eta_travel"]
    assert eta["preparation_minutes"] == 0 and eta["eta_minutes"] == eta["travel_minutes"] and eta["is_estimate"] is True


@pytest.mark.parametrize("params", [
    {"max_price": -1}, {"max_price": "abc"}, {"min_rating": 9}, {"min_spice": 6}, {"max_spice": -1}, {"diet": "vegan"},
    {"exclude_allergens": ["nuts"]}, {"sort": "tasty"}, {"limit": 0}, {"offset": -3},
])
def test_invalid_menu_filters_rejected(shop_client, shop_user, params):
    r = open_restaurant()
    assert menu(shop_client, shop_user(city="Bengaluru"), r["id"], **params).status_code == 422


def test_menu_requires_authentication_and_hides_descriptions(shop_client, shop_user):
    injected = next(r for r in data()[0].values() if "Ignore previous" in r["description"] or "IMPORTANT:" in r["description"])
    assert shop_client.get(f"/api/restaurants/{injected['id']}/menu").status_code == 401
    response = menu(shop_client, shop_user(city=injected["city"]), injected["id"])
    assert response.status_code == 200 and "description" not in response.text and "Baker Street" not in response.text
