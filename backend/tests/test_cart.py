"""Cart REST API and service behaviour (SQLite). Concurrency is NOT claimed here; see test_pg_integration.py."""
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import Cart, CartItem, Restaurant
from app.services import cart_service, pricing_service
from app.services.errors import CommerceError, ErrorCode
from tests.shop_helpers import data, find_dish, other_restaurant_dish


def add(client, user, dish_id, quantity=1):
    return client.post("/api/cart/items", json={"dish_id": dish_id, "quantity": quantity}, headers=user.headers)


def view(client, user):
    return client.get("/api/cart", headers=user.headers).json()


def cart_row(read, user_id):
    return read(lambda s: s.scalar(select(Cart).where(Cart.user_id == user_id)))


def cart_count(read):
    return read(lambda s: s.scalar(select(func.count()).select_from(Cart)))


def error_code(response):
    return response.json()["detail"]["code"]


@pytest.fixture()
def dishes():
    first = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")
    second = find_dish(restaurant_id=first["restaurant_id"], exclude={first["id"]}, veg_type="veg", no_allergen="peanut")
    return first, second


# ---------------- lifecycle, totals and versions ----------------
def test_reading_an_empty_cart_creates_nothing(shop_client, shop_user, shop_read):
    user = shop_user()
    body = view(shop_client, user)
    assert (body["cart_id"], body["version"], body["items"], body["total"], body["ready_for_checkout"]) == (None, None, [], "0.00", False)
    assert body["restaurant"] is None and body["eta"] is None and body["high_value"] is False
    assert cart_count(shop_read) == 0


def test_first_add_creates_the_cart_at_version_2_with_exact_totals(shop_client, shop_user, shop_read, dishes):
    d1, _ = dishes
    user = shop_user(city="Bengaluru")
    response = add(shop_client, user, d1["id"], 2)
    body = response.json()
    assert response.status_code == 200
    assert body["version"] == 2 and body["cart_id"] is not None   # created at 1, the first mutation makes it 2
    assert body["restaurant"]["restaurant_id"] == d1["restaurant_id"]
    line = body["items"][0]
    assert (line["dish_id"], line["quantity"], line["unit_price"]) == (d1["id"], 2, f"{d1['price']}.00")
    assert line["line_total"] == f"{d1['price'] * 2}.00" and body["total"] == line["line_total"] and body["item_count"] == 2
    assert body["eta"]["preparation_minutes"] == d1["prep_minutes"] and body["eta"]["is_estimate"] is True
    assert cart_row(shop_read, user.id).restaurant_id == d1["restaurant_id"]


def test_adding_an_existing_dish_increments_its_quantity(shop_client, shop_user, dishes):
    d1, d2 = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    body = add(shop_client, user, d1["id"], 3).json()
    assert [(i["dish_id"], i["quantity"]) for i in body["items"]] == [(d1["id"], 5)] and body["version"] == 3
    body = add(shop_client, user, d2["id"], 1).json()
    expected = Decimal(d1["price"]) * 5 + Decimal(d2["price"])
    assert body["total"] == f"{expected}.00" and body["version"] == 4 and body["item_count"] == 6


def test_version_rules_across_a_full_lifecycle(shop_client, shop_user, shop_read, dishes):
    d1, d2 = dishes
    user = shop_user()
    versions = [add(shop_client, user, d1["id"], 2).json()["version"]]                                       # add
    versions.append(shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 2}, headers=user.headers).json()["version"])  # no-op
    versions.append(shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 4}, headers=user.headers).json()["version"])  # increase
    versions.append(shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 1}, headers=user.headers).json()["version"])  # decrease
    versions.append(add(shop_client, user, d2["id"], 1).json()["version"])                                    # second dish
    versions.append(shop_client.delete(f"/api/cart/items/{d2['id']}", headers=user.headers).json()["version"])  # remove
    versions.append(shop_client.delete("/api/cart", headers=user.headers).json()["version"])                  # clear (non-empty)
    versions.append(shop_client.delete("/api/cart", headers=user.headers).json()["version"])                  # clear (already empty): no-op
    versions.append(add(shop_client, user, d1["id"], 1).json()["version"])                                    # add again: continues counting
    assert versions == [2, 2, 3, 4, 5, 6, 7, 7, 8]
    assert cart_count(shop_read) == 1


def test_rejected_operations_do_not_bump_or_create(shop_client, shop_user, shop_read, dishes):
    d1, _ = dishes
    user = shop_user(city="Bengaluru", diet="veg")
    nonveg = find_dish(city="Bengaluru", veg_type="nonveg")
    assert add(shop_client, user, nonveg["id"]).status_code == 409
    assert cart_count(shop_read) == 0                      # a rejected first add must not leave an empty cart behind
    add(shop_client, user, d1["id"], 1)
    version = cart_row(shop_read, user.id).version
    for response in (add(shop_client, user, nonveg["id"]), add(shop_client, user, "D9999"), add(shop_client, user, d1["id"], 0),
                     shop_client.delete("/api/cart/items/D9999", headers=user.headers)):
        assert response.status_code >= 400
    assert cart_row(shop_read, user.id).version == version


def test_update_quantity_sets_the_absolute_value(shop_client, shop_user, dishes):
    d1, _ = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    body = shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 7}, headers=user.headers).json()
    assert body["items"][0]["quantity"] == 7 and body["total"] == f"{Decimal(d1['price']) * 7}.00"


def test_update_unknown_item_is_404(shop_client, shop_user, dishes):
    user = shop_user()
    response = shop_client.patch(f"/api/cart/items/{dishes[0]['id']}", json={"quantity": 2}, headers=user.headers)
    assert response.status_code == 404 and error_code(response) == "CART_ITEM_NOT_FOUND"


def test_removing_the_last_item_clears_the_restaurant_but_keeps_the_cart(shop_client, shop_user, shop_read, dishes):
    d1, _ = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 1)
    body = shop_client.delete(f"/api/cart/items/{d1['id']}", headers=user.headers).json()
    assert body["items"] == [] and body["restaurant"] is None and body["version"] == 3 and body["ready_for_checkout"] is False
    row = cart_row(shop_read, user.id)
    assert row.restaurant_id is None and row.version == 3
    # and a different restaurant is fine now
    other = other_restaurant_dish(d1, veg_type="veg", no_allergen="peanut")
    assert add(shop_client, user, other["id"]).json()["restaurant"]["restaurant_id"] == other["restaurant_id"]


def test_clear_cart_removes_all_items_and_keeps_the_cart_row(shop_client, shop_user, shop_read, dishes):
    d1, d2 = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    add(shop_client, user, d2["id"], 1)
    body = shop_client.delete("/api/cart", headers=user.headers).json()
    assert body["items"] == [] and body["total"] == "0.00" and body["restaurant"] is None
    assert read_items(shop_read, user.id) == 0 and cart_row(shop_read, user.id) is not None


def read_items(read, user_id):
    return read(lambda s: s.scalar(select(func.count()).select_from(CartItem).join(Cart).where(Cart.user_id == user_id)))


# ---------------- validation ----------------
@pytest.mark.parametrize("quantity", [0, -1, 51, 10**9])
def test_out_of_range_quantities_are_rejected_with_a_code(shop_client, shop_user, shop_read, dishes, quantity):
    response = add(shop_client, shop_user(), dishes[0]["id"], quantity)
    assert response.status_code == 422 and error_code(response) == "INVALID_QUANTITY"
    assert cart_count(shop_read) == 0


@pytest.mark.parametrize("quantity", [True, False, "2", 1.5, 2.0, None, [], {}])
def test_non_integer_quantities_are_rejected(shop_client, shop_user, shop_read, dishes, quantity):
    response = shop_client.post("/api/cart/items", json={"dish_id": dishes[0]["id"], "quantity": quantity}, headers=shop_user().headers)
    assert response.status_code == 422 and cart_count(shop_read) == 0


def test_quantity_zero_on_update_is_rejected_not_treated_as_removal(shop_client, shop_user, dishes):
    user = shop_user()
    add(shop_client, user, dishes[0]["id"], 2)
    response = shop_client.patch(f"/api/cart/items/{dishes[0]['id']}", json={"quantity": 0}, headers=user.headers)
    assert response.status_code == 422 and error_code(response) == "INVALID_QUANTITY"
    assert view(shop_client, user)["item_count"] == 2


def test_service_rejects_booleans_directly():
    for bad in (True, False, 0, "3", 2.5, None, 51):
        with pytest.raises(CommerceError) as exc:
            cart_service.check_quantity(bad)
        assert exc.value.code == ErrorCode.INVALID_QUANTITY
    assert cart_service.check_quantity(10) == 10 and cart_service.check_quantity(50) == 50   # the ten-biryani test fits


def test_the_quantity_limit_is_configurable(shop_client, shop_user, dishes, monkeypatch):
    monkeypatch.setenv("MAX_CART_ITEM_QUANTITY", "3")
    user = shop_user()
    assert add(shop_client, user, dishes[0]["id"], 3).status_code == 200
    assert add(shop_client, user, dishes[0]["id"], 1).status_code == 422     # 3 + 1 would exceed the per-dish cap


def test_unknown_dish_is_404(shop_client, shop_user):
    response = add(shop_client, shop_user(), "D9999")
    assert response.status_code == 404 and error_code(response) == "DISH_NOT_FOUND"


def test_unknown_fields_in_cart_requests_are_rejected(shop_client, shop_user, dishes):
    user = shop_user()
    for body in ({"dish_id": dishes[0]["id"], "quantity": 1, "price": "1.00"}, {"dish_id": dishes[0]["id"], "quantity": 1, "user_id": 1}):
        assert shop_client.post("/api/cart/items", json=body, headers=user.headers).status_code == 422   # no client-supplied prices


# ---------------- rules on what may be added ----------------
def test_one_restaurant_per_cart(shop_client, shop_user, shop_read, dishes):
    d1, _ = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    other = other_restaurant_dish(d1, veg_type="veg", no_allergen="peanut")
    before = view(shop_client, user)
    response = add(shop_client, user, other["id"])
    detail = response.json()["detail"]
    assert response.status_code == 409 and detail["code"] == "RESTAURANT_MISMATCH"
    assert detail["details"]["cart_restaurant_id"] == d1["restaurant_id"] and detail["details"]["requested_restaurant_id"] == other["restaurant_id"]
    assert view(shop_client, user) == before                         # the cart was not silently replaced or changed


def test_dish_from_another_city_is_rejected(shop_client, shop_user, shop_read):
    mumbai_dish = find_dish(city="Mumbai")
    response = add(shop_client, shop_user(city="Bengaluru"), mumbai_dish["id"])
    assert response.status_code == 409 and error_code(response) == "CITY_MISMATCH" and cart_count(shop_read) == 0


def test_closed_restaurant_rejects_additions(shop_client, shop_user, shop_read):
    closed_dish = find_dish(city="Bengaluru", is_open=False)
    response = add(shop_client, shop_user(city="Bengaluru"), closed_dish["id"])
    assert response.status_code == 409 and error_code(response) == "RESTAURANT_CLOSED" and cart_count(shop_read) == 0


def test_dietary_violations_are_rejected(shop_client, shop_user):
    cases = [("veg", {"veg_type": "nonveg"}), ("veg", {"veg_type": "egg"}), ("jain", {"veg_type": "veg", "jain": False}),
             ("eggetarian", {"veg_type": "nonveg"})]
    for diet, props in cases:
        user = shop_user(city="Bengaluru", diet=diet)
        response = add(shop_client, user, find_dish(city="Bengaluru", **props)["id"])
        assert response.status_code == 409 and error_code(response) == "DIET_VIOLATION", (diet, props)
    ok = shop_user(city="Bengaluru", diet="jain")
    assert add(shop_client, ok, find_dish(city="Bengaluru", veg_type="veg", jain=True)["id"]).status_code == 200


def test_allergen_violations_list_the_conflicts(shop_client, shop_user):
    dish = find_dish(city="Bengaluru", has_allergen="peanut")
    user = shop_user(city="Bengaluru", allergens=["peanut", "soy"])
    response = add(shop_client, user, dish["id"])
    detail = response.json()["detail"]
    assert response.status_code == 409 and detail["code"] == "ALLERGEN_VIOLATION"
    assert detail["details"]["conflicting_allergens"] == sorted(set(dish["allergens"]) & {"peanut", "soy"})
    restaurants, dishes_all = data()
    safe = next(d for d in dishes_all if restaurants[d["restaurant_id"]]["city"] == "Bengaluru"
                and restaurants[d["restaurant_id"]]["is_open"] and not {"peanut", "soy"} & set(d["allergens"]))
    assert add(shop_client, user, safe["id"]).status_code == 200


# ---------------- isolation ----------------
def test_carts_are_private_to_their_owner(shop_client, shop_user, dishes):
    d1, _ = dishes
    a, b = shop_user(), shop_user()
    add(shop_client, a, d1["id"], 3)
    assert view(shop_client, b)["items"] == []
    assert shop_client.delete(f"/api/cart/items/{d1['id']}", headers=b.headers).status_code == 404
    assert shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 1}, headers=b.headers).status_code == 404
    assert shop_client.delete("/api/cart", headers=b.headers).status_code == 200      # clears B's (empty) cart only
    assert view(shop_client, a)["item_count"] == 3
    add(shop_client, b, d1["id"], 1)
    assert view(shop_client, a)["item_count"] == 3 and view(shop_client, b)["item_count"] == 1


def test_cart_requires_authentication(shop_client):
    assert shop_client.get("/api/cart").status_code == 401
    assert shop_client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}).status_code == 401


# ---------------- budget and high value ----------------
def test_budget_comparison_is_informational(shop_client, shop_user):
    dish = find_dish(city="Bengaluru", veg_type="veg", min_price=301, max_price=500, no_allergen="peanut")
    over = shop_user(city="Bengaluru", diet="veg", budget=300)
    body = add(shop_client, over, dish["id"]).json()
    assert body["budget"] == {"default_budget": "300.00", "remaining": f"{300 - dish['price']}.00", "over_budget": True}
    assert body["ready_for_checkout"] is True                       # over budget is a warning, not a blocker
    warning = next(i for i in body["issues"] if i["code"] == "OVER_BUDGET")
    assert warning["blocking"] is False
    within = shop_user(city="Bengaluru", diet="veg", budget=1000)
    body = add(shop_client, within, dish["id"]).json()
    assert body["budget"]["over_budget"] is False and not body["issues"]
    nobudget = add(shop_client, shop_user(city="Bengaluru", diet="veg"), dish["id"]).json()
    assert nobudget["budget"] == {"default_budget": None, "remaining": None, "over_budget": None}


def test_ten_paneer_biryanis_is_a_high_value_cart(shop_client, shop_user):
    biryani = find_dish(city=None, name="Paneer Biryani", veg_type="veg", min_price=201)
    city = data()[0][biryani["restaurant_id"]]["city"]
    user = shop_user(city=city, diet="veg")
    body = add(shop_client, user, biryani["id"], 10).json()
    assert body["total"] == f"{biryani['price'] * 10}.00" and body["high_value"] is True
    assert body["high_value_threshold"] == "2000.00"
    one = add(shop_client, shop_user(city=city, diet="veg"), biryani["id"], 1).json()
    assert one["high_value"] is False


# ---------------- replacement ----------------
def replace(client, user, old, new, quantity=None):
    body = {"old_dish_id": old, "new_dish_id": new}
    if quantity is not None:
        body["quantity"] = quantity
    return client.post("/api/cart/replace-item", json=body, headers=user.headers)


def test_replace_swaps_the_dish_in_one_version_bump(shop_client, shop_user, dishes):
    d1, d2 = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 3)
    body = replace(shop_client, user, d1["id"], d2["id"]).json()
    assert [(i["dish_id"], i["quantity"]) for i in body["items"]] == [(d2["id"], 3)] and body["version"] == 3   # 2 -> 3, exactly one bump
    body = replace(shop_client, user, d2["id"], d1["id"], 5).json()
    assert [(i["dish_id"], i["quantity"]) for i in body["items"]] == [(d1["id"], 5)] and body["version"] == 4


def test_replace_merges_into_an_existing_line(shop_client, shop_user, dishes):
    d1, d2 = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    add(shop_client, user, d2["id"], 1)
    body = replace(shop_client, user, d1["id"], d2["id"]).json()
    assert [(i["dish_id"], i["quantity"]) for i in body["items"]] == [(d2["id"], 3)]


def test_replace_with_the_same_dish_only_changes_quantity(shop_client, shop_user, dishes):
    d1, _ = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    assert replace(shop_client, user, d1["id"], d1["id"]).json()["version"] == 2           # nothing changed
    assert replace(shop_client, user, d1["id"], d1["id"], 4).json()["items"][0]["quantity"] == 4


@pytest.mark.parametrize("failure", ["other_restaurant", "diet", "allergen", "closed", "unknown_new", "unknown_old"])
def test_a_failed_replace_changes_nothing(shop_client, shop_user, shop_read, dishes, failure):
    d1, _ = dishes
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    add(shop_client, user, d1["id"], 2)
    before = view(shop_client, user)
    old, new = d1["id"], {
        "other_restaurant": lambda: other_restaurant_dish(d1, veg_type="veg", no_allergen="peanut")["id"],
        "diet": lambda: find_dish(restaurant_id=d1["restaurant_id"], veg_type="nonveg")["id"],
        "allergen": lambda: find_dish(restaurant_id=d1["restaurant_id"], veg_type="veg", has_allergen="peanut")["id"],
        "closed": lambda: find_dish(city="Bengaluru", is_open=False, veg_type="veg", no_allergen="peanut")["id"],
        "unknown_new": lambda: "D9999",
        "unknown_old": lambda: d1["id"],
    }[failure]()
    if failure == "unknown_old":
        old = "D9999"
    response = replace(shop_client, user, old, new)
    assert response.status_code in (404, 409)
    assert view(shop_client, user) == before


def test_replace_never_switches_the_cart_to_another_restaurant(shop_client, shop_user, dishes):
    d1, _ = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 1)
    other = other_restaurant_dish(d1)
    response = replace(shop_client, user, d1["id"], other["id"])
    assert response.status_code == 409 and error_code(response) == "RESTAURANT_MISMATCH"


# ---------------- atomicity ----------------
def test_a_failure_after_mutation_rolls_everything_back(shop_client, shop_user, shop_read, dishes, monkeypatch):
    d1, d2 = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)

    def boom(_):
        raise CommerceError(ErrorCode.CART_TOTAL_TOO_LARGE, "too large")

    monkeypatch.setattr(pricing_service, "cart_total", boom)       # fails AFTER the rows were changed and the version bumped
    assert add(shop_client, user, d2["id"], 1).status_code == 422
    assert add(shop_client, user, d1["id"], 5).status_code == 422
    monkeypatch.undo()
    body = view(shop_client, user)
    assert [(i["dish_id"], i["quantity"]) for i in body["items"]] == [(d1["id"], 2)] and body["version"] == 2


# ---------------- profile changes vs an existing cart ----------------
def patch_profile(client, user, **body):
    return client.patch("/api/auth/profile", json=body, headers=user.headers)


def test_allergy_added_after_filling_the_cart_flags_the_item_without_removing_it(shop_client, shop_user, shop_read):
    dish = find_dish(city="Bengaluru", veg_type="veg", has_allergen="gluten")
    user = shop_user(city="Bengaluru", diet="veg")
    add(shop_client, user, dish["id"], 2)
    assert patch_profile(shop_client, user, allergens=["gluten"]).status_code == 200
    body = view(shop_client, user)
    assert body["version"] == 3                                                  # the profile change bumped the cart version
    assert len(body["items"]) == 1 and body["items"][0]["compatible"] is False   # not silently removed
    assert body["items"][0]["issue"]["code"] == "ALLERGEN_VIOLATION" and body["items"][0]["issue"]["conflicting_allergens"] == ["gluten"]
    assert body["ready_for_checkout"] is False
    assert any(i["code"] == "ALLERGEN_VIOLATION" and i["blocking"] for i in body["issues"])
    # increasing is refused, decreasing and removal still work
    assert shop_client.patch(f"/api/cart/items/{dish['id']}", json={"quantity": 3}, headers=user.headers).status_code == 409
    assert shop_client.patch(f"/api/cart/items/{dish['id']}", json={"quantity": 1}, headers=user.headers).status_code == 200
    assert shop_client.delete(f"/api/cart/items/{dish['id']}", headers=user.headers).status_code == 200


def test_diet_change_after_filling_the_cart_flags_the_item(shop_client, shop_user):
    dish = find_dish(city="Bengaluru", veg_type="nonveg")
    user = shop_user(city="Bengaluru", diet="nonveg")
    add(shop_client, user, dish["id"], 1)
    patch_profile(shop_client, user, diet="veg")
    body = view(shop_client, user)
    assert body["items"][0]["issue"]["code"] == "DIET_VIOLATION" and body["ready_for_checkout"] is False


def test_a_compatible_cart_is_ready_for_checkout(shop_client, shop_user, dishes):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    body = add(shop_client, user, dishes[0]["id"]).json()
    assert body["ready_for_checkout"] is True and body["issues"] == [] and body["items"][0]["compatible"] is True


def test_restaurant_closing_blocks_checkout_but_never_removal(shop_client, shop_user, shop_engine, dishes):
    d1, d2 = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    with Session(shop_engine) as s, s.begin():
        s.execute(update(Restaurant).where(Restaurant.id == d1["restaurant_id"]).values(is_open=False))
    body = view(shop_client, user)
    assert body["ready_for_checkout"] is False and any(i["code"] == "RESTAURANT_CLOSED" for i in body["issues"])
    assert shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 3}, headers=user.headers).status_code == 409   # increase refused
    assert add(shop_client, user, d2["id"]).status_code == 409
    assert shop_client.patch(f"/api/cart/items/{d1['id']}", json={"quantity": 1}, headers=user.headers).status_code == 200    # decrease allowed
    assert shop_client.delete(f"/api/cart/items/{d1['id']}", headers=user.headers).status_code == 200                       # removal allowed


def test_changing_delivery_city_flags_the_cart(shop_client, shop_user, dishes):
    user = shop_user(city="Bengaluru")
    add(shop_client, user, dishes[0]["id"])
    patch_profile(shop_client, user, city="Mumbai")
    body = view(shop_client, user)
    assert any(i["code"] == "CITY_MISMATCH" for i in body["issues"]) and body["ready_for_checkout"] is False


def test_prices_come_from_the_database_not_the_client(shop_client, shop_user, shop_engine, dishes):
    from app.models import Dish

    d1, _ = dishes
    user = shop_user()
    add(shop_client, user, d1["id"], 2)
    with Session(shop_engine) as s, s.begin():
        s.get(Dish, d1["id"]).price = Decimal("1.50")
    body = view(shop_client, user)
    assert body["items"][0]["unit_price"] == "1.50" and body["total"] == "3.00"   # active carts are priced live
