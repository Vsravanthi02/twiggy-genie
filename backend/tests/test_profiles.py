"""Profile retrieval/update, user isolation, stale-coordinate handling and cart-version invalidation."""
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Cart, User
from app.schemas.user import ProfileUpdateRequest
from app.services import user_service
from tests.test_auth import PASSWORD, register_payload


def make_user(client, email="user@example.com", **overrides):
    body = client.post("/api/auth/register", json=register_payload(email=email, **overrides)).json()
    return body["user"]["id"], {"Authorization": f"Bearer {body['access_token']}"}


def make_eval_user(client, **overrides):
    payload = {"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500, **overrides}
    token = client.post("/api/eval/token", json=payload).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    return client.get("/api/auth/me", headers=headers).json()["id"], headers


def give_cart(city_engine, user_id, version=1):
    with Session(city_engine) as s, s.begin():
        s.add(Cart(user_id=user_id, version=version))


def cart_version(read, user_id):
    return read(lambda s: s.scalar(select(Cart.version).where(Cart.user_id == user_id)))


def patch(client, headers, **body):
    return client.patch("/api/auth/profile", json=body, headers=headers)


# ---------------- retrieval ----------------
def test_me_returns_own_profile_without_secrets(client):
    _, headers = make_user(client)
    body = client.get("/api/auth/me", headers=headers).json()
    assert body["email"] == "user@example.com" and body["allergens"] == ["peanut"] and body["default_budget"] == "500.00"
    assert set(body) == {"id", "email", "city", "delivery_address", "diet", "allergens", "default_budget", "lat", "lng"}


def test_regular_and_eval_users_can_both_read_their_profile(client):
    _, regular = make_user(client)
    _, evaluation = make_eval_user(client)
    assert client.get("/api/auth/me", headers=regular).status_code == 200
    me = client.get("/api/auth/me", headers=evaluation).json()
    assert me["delivery_address"] is None and me["lat"] is None and me["lng"] is None


# ---------------- updates ----------------
def test_valid_update_applies_and_normalises(client, read):
    uid, headers = make_user(client)
    response = patch(client, headers, diet="Jain", allergens=["peanuts", "dairy"], default_budget=700)
    assert response.status_code == 200
    body = response.json()
    assert (body["diet"], body["allergens"], body["default_budget"]) == ("jain", ["dairy", "peanut"], "700.00")
    stored = read(lambda s: s.get(User, uid))
    assert stored.diet == "jain" and stored.default_budget == Decimal("700.00")


def test_omitted_fields_are_preserved(client):
    _, headers = make_user(client, lat=12.9, lng=77.5)
    body = patch(client, headers, diet="nonveg").json()
    assert (body["city"], body["delivery_address"], body["allergens"], body["lat"], body["lng"]) == (
        "Bengaluru", "12 Example Street", ["peanut"], 12.9, 77.5)


@pytest.mark.parametrize("field,value", [
    ("email", "new@example.com"), ("id", 99), ("password_hash", "x"), ("is_eval", True),
    ("created_at", "2020-01-01T00:00:00Z"), ("updated_at", "2020-01-01T00:00:00Z"), ("password", "NewPassword123"), ("admin", True),
])
def test_protected_fields_cannot_be_updated(client, read, field, value):
    uid, headers = make_user(client)
    before = read(lambda s: s.get(User, uid).email), read(lambda s: s.get(User, uid).is_eval)
    assert patch(client, headers, **{field: value}).status_code == 422
    assert (read(lambda s: s.get(User, uid).email), read(lambda s: s.get(User, uid).is_eval)) == before


@pytest.mark.parametrize("body", [
    {"diet": "vegan"}, {"diet": ""}, {"diet": 5}, {"allergens": ["kryptonite"]}, {"allergens": ["nuts"]}, {"allergens": "peanut"},
    {"default_budget": 0}, {"default_budget": -1}, {"default_budget": 1.234}, {"default_budget": "abc"}, {"default_budget": True},
    {"city": "Atlantis"}, {"city": ""}, {"delivery_address": ""}, {"delivery_address": "x" * 501},
    {"lat": 91, "lng": 0}, {"lat": 0, "lng": 181}, {"lat": "north", "lng": 1},
])
def test_invalid_values_rejected(client, body):
    _, headers = make_user(client)
    assert patch(client, headers, **body).status_code == 422


@pytest.mark.parametrize("field", ["diet", "allergens", "city", "delivery_address"])
def test_required_fields_cannot_be_nulled_for_regular_users(client, field):
    _, headers = make_user(client)
    assert patch(client, headers, **{field: None}).status_code == 422


def test_nullable_fields_can_be_cleared(client):
    _, headers = make_user(client, lat=12.9, lng=77.5)
    body = patch(client, headers, default_budget=None, lat=None, lng=None).json()
    assert body["default_budget"] is None and body["lat"] is None and body["lng"] is None


def test_unknown_city_on_update_changes_nothing(client, read):
    uid, headers = make_user(client)
    patch(client, headers, city="Atlantis", diet="jain")
    assert read(lambda s: s.get(User, uid).diet) == "veg"


# ---------------- coordinates ----------------
def test_coordinates_must_be_a_pair_after_merging(client):
    _, headers = make_user(client)                      # no stored coordinates
    assert patch(client, headers, lat=12.9).status_code == 422
    assert patch(client, headers, lat=12.9, lng=77.5).status_code == 200
    assert patch(client, headers, lat=None).status_code == 422   # would leave lng without lat
    assert patch(client, headers, lat=13.0).status_code == 200   # merged with the stored lng


def test_changing_city_clears_stale_coordinates(client):
    _, headers = make_user(client, lat=12.9, lng=77.5)
    body = patch(client, headers, city="Mumbai").json()
    assert (body["city"], body["lat"], body["lng"]) == ("Mumbai", None, None)


def test_changing_address_clears_stale_coordinates(client):
    _, headers = make_user(client, lat=12.9, lng=77.5)
    body = patch(client, headers, delivery_address="99 Another Road").json()
    assert (body["lat"], body["lng"]) == (None, None)


def test_replacement_coordinates_are_kept_when_location_changes(client):
    _, headers = make_user(client, lat=12.9, lng=77.5)
    body = patch(client, headers, city="Mumbai", lat=19.07, lng=72.87).json()
    assert (body["city"], body["lat"], body["lng"]) == ("Mumbai", 19.07, 72.87)


def test_location_change_with_only_one_new_coordinate_is_rejected(client):
    _, headers = make_user(client, lat=12.9, lng=77.5)
    assert patch(client, headers, city="Mumbai", lat=19.07).status_code == 422


def test_same_city_in_other_casing_keeps_coordinates(client):
    _, headers = make_user(client, lat=12.9, lng=77.5)
    body = patch(client, headers, city="  bengaluru ").json()
    assert (body["lat"], body["lng"]) == (12.9, 77.5)


# ---------------- evaluation users ----------------
def test_eval_user_may_keep_a_null_address_and_can_update_diet(client):
    _, headers = make_eval_user(client)
    body = patch(client, headers, diet="jain", delivery_address=None).json()
    assert body["diet"] == "jain" and body["delivery_address"] is None


def test_eval_user_cannot_clear_city(client):
    _, headers = make_eval_user(client)
    assert patch(client, headers, city=None).status_code == 422


# ---------------- isolation ----------------
def test_users_only_ever_modify_themselves(client, read):
    a_id, a_headers = make_user(client, email="a@example.com")
    b_id, b_headers = make_user(client, email="b@example.com")
    patch(client, a_headers, diet="jain")
    assert read(lambda s: s.get(User, a_id).diet) == "jain"
    assert read(lambda s: s.get(User, b_id).diet) == "veg"
    assert client.get("/api/auth/me", headers=b_headers).json()["diet"] == "veg"


def test_profile_requires_authentication(client):
    assert client.patch("/api/auth/profile", json={"diet": "jain"}).status_code == 401


def test_update_response_has_no_secret_fields(client):
    _, headers = make_user(client)
    text = patch(client, headers, diet="jain").text
    assert "password" not in text and "argon2" not in text


# ---------------- cart version invalidation ----------------
def test_relevant_change_increments_cart_version(client, city_engine, read):
    uid, headers = make_user(client)
    give_cart(city_engine, uid, version=3)
    patch(client, headers, diet="jain")
    assert cart_version(read, uid) == 4
    patch(client, headers, allergens=["soy"])
    patch(client, headers, default_budget=900)
    patch(client, headers, city="Mumbai")
    assert cart_version(read, uid) == 7


def test_one_request_changing_many_fields_bumps_once(client, city_engine, read):
    uid, headers = make_user(client)
    give_cart(city_engine, uid)
    patch(client, headers, diet="jain", allergens=["soy"], default_budget=1, city="Delhi", delivery_address="New place")
    assert cart_version(read, uid) == 2


def test_noop_update_does_not_touch_the_cart(client, city_engine, read):
    uid, headers = make_user(client, lat=12.9, lng=77.5)
    give_cart(city_engine, uid, version=5)
    assert patch(client, headers).status_code == 200                                     # empty body
    assert patch(client, headers, diet="veg", city="bengaluru", default_budget=500).status_code == 200
    assert patch(client, headers, allergens=["Peanuts"], lat=12.9, lng=77.5).status_code == 200
    assert cart_version(read, uid) == 5


def test_other_users_carts_are_untouched(client, city_engine, read):
    a_id, a_headers = make_user(client, email="a@example.com")
    b_id, _ = make_user(client, email="b@example.com")
    give_cart(city_engine, a_id)
    give_cart(city_engine, b_id)
    patch(client, a_headers, diet="jain")
    assert (cart_version(read, a_id), cart_version(read, b_id)) == (2, 1)


def test_profile_update_never_creates_a_cart(client, read):
    _, headers = make_user(client)
    patch(client, headers, diet="jain")
    assert read(lambda s: s.scalar(select(func.count()).select_from(Cart))) == 0


def test_profile_and_cart_version_roll_back_together(client, city_engine, read, monkeypatch):
    uid, _ = make_user(client)
    give_cart(city_engine, uid, version=2)
    with Session(city_engine) as db:
        user = db.get(User, uid)

        def failing_commit():
            raise RuntimeError("simulated failure at commit")

        monkeypatch.setattr(db, "commit", failing_commit)
        with pytest.raises(RuntimeError):
            user_service.update_profile(db, user, ProfileUpdateRequest(diet="jain", default_budget=999))
    assert read(lambda s: s.get(User, uid).diet) == "veg"
    assert read(lambda s: s.get(User, uid).default_budget) == Decimal("500.00")
    assert cart_version(read, uid) == 2


def test_password_login_still_works_after_profile_update(client):
    _, headers = make_user(client)
    patch(client, headers, diet="jain")
    assert client.post("/api/auth/login", json={"email": "user@example.com", "password": PASSWORD}).status_code == 200
