"""POST /api/eval/token: the mandatory, public evaluation-token endpoint."""
import re
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.auth.tokens import decode_access_token, validate_access_token
from app.models import Cart, User

CONTRACT_BODY = {"diet": "veg", "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500}
EVAL_EMAIL = re.compile(r"eval-[0-9a-f]{32}@eval\.twiggy\.invalid")


def request_token(client, **overrides):
    body = {**CONTRACT_BODY, **overrides}
    return client.post("/api/eval/token", json={k: v for k, v in body.items() if v is not ...})


def count_users(read):
    return read(lambda s: s.scalar(select(func.count()).select_from(User)))


def user_of(read, token):
    return read(lambda s: s.get(User, validate_access_token(token)))


def test_exact_contract_request_and_response(client):
    response = client.post("/api/eval/token", json=CONTRACT_BODY)   # no Authorization header
    assert response.status_code == 200
    body = response.json()
    assert list(body) == ["token"] and isinstance(body["token"], str) and body["token"].count(".") == 2
    assert "access_token" not in body


def test_created_user_matches_the_request(client, read):
    token = request_token(client).json()["token"]
    user = user_of(read, token)
    assert user.is_eval is True and user.password_hash is None
    assert user.delivery_address is None and user.lat is None and user.lng is None
    assert (user.diet, user.city, user.allergens, user.default_budget) == ("veg", "Bengaluru", ["peanut"], 500)
    assert EVAL_EMAIL.fullmatch(user.email)


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_all_four_diets(client, read, diet):
    token = request_token(client, diet=diet).json()["token"]
    assert user_of(read, token).diet == diet


def test_inputs_are_normalised(client, read):
    token = request_token(client, diet=" Jain ", city="  mumbai", allergens=["Tree Nuts", "EGGS", "soya", "egg"], budget="250.50").json()["token"]
    user = user_of(read, token)
    assert (user.diet, user.city, user.allergens, str(user.default_budget)) == ("jain", "Mumbai", ["egg", "soy", "tree_nut"], "250.50")


def test_missing_allergens_means_none(client, read):
    assert user_of(read, request_token(client, allergens=...).json()["token"]).allergens == []


def test_repeated_identical_requests_create_distinct_users(client, read):
    responses = [request_token(client).json()["token"] for _ in range(3)]
    users = [user_of(read, t) for t in responses]
    assert len({u.id for u in users}) == 3
    assert len({u.email for u in users}) == 3
    assert len(set(responses)) == 3
    assert count_users(read) == 3


def test_token_authenticates_like_any_other_token(client):
    token = request_token(client).json()["token"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    body = me.json()
    assert (body["diet"], body["city"], body["allergens"], body["default_budget"]) == ("veg", "Bengaluru", ["peanut"], "500.00")
    assert body["delivery_address"] is None and body["lat"] is None and body["lng"] is None


def test_different_tokens_resolve_to_different_users(client):
    ids = {
        client.get("/api/auth/me", headers={"Authorization": f"Bearer {request_token(client).json()['token']}"}).json()["id"]
        for _ in range(3)
    }
    assert len(ids) == 3


def test_eval_users_never_share_carts(client, city_engine, read):
    a = user_of(read, request_token(client).json()["token"])
    b = user_of(read, request_token(client).json()["token"])
    from sqlalchemy.orm import Session

    with Session(city_engine) as s, s.begin():
        s.add(Cart(user_id=a.id))
    assert read(lambda s: s.scalar(select(func.count()).select_from(Cart).where(Cart.user_id == b.id))) == 0


def test_eval_users_cannot_use_password_login(client, read):
    user = user_of(read, request_token(client).json()["token"])
    for password in ("", "anything-at-all", "Example-Password-123"):
        response = client.post("/api/auth/login", json={"email": user.email, "password": password or "x"})
        assert response.status_code == 401


@pytest.mark.parametrize("override", [
    {"diet": "vegan"}, {"diet": ""}, {"diet": None}, {"diet": ...}, {"diet": 3},
    {"city": "Atlantis"}, {"city": ""}, {"city": None}, {"city": ...},
    {"allergens": ["kryptonite"]}, {"allergens": ["nuts"]}, {"allergens": "peanut"}, {"allergens": None}, {"allergens": [1]},
    {"budget": ...}, {"budget": None}, {"budget": 0}, {"budget": -10}, {"budget": "abc"}, {"budget": 1.234},
    {"budget": True}, {"budget": 10**9}, {"budget": "NaN"}, {"budget": "Infinity"},
])
def test_invalid_requests_are_422_and_create_no_user(client, read, override):
    response = request_token(client, **override)
    assert response.status_code == 422
    assert "token" not in response.text
    assert count_users(read) == 0


def test_empty_and_non_json_bodies_rejected(client, read):
    assert client.post("/api/eval/token", json={}).status_code == 422
    assert client.post("/api/eval/token", content="not json", headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post("/api/eval/token").status_code == 422
    assert count_users(read) == 0


def test_extra_fields_cannot_influence_the_created_user(client, read):
    token = request_token(client, is_eval=False, email="attacker@example.com", password="Password123",
                          delivery_address="1 Fake Street", lat=1.0, lng=2.0, id=1).json()["token"]
    user = user_of(read, token)
    assert user.is_eval is True and user.password_hash is None and EVAL_EMAIL.fullmatch(user.email)
    assert (user.delivery_address, user.lat, user.lng) == (None, None, None)


def test_eval_token_lifetime_comes_from_its_own_setting(client, monkeypatch):
    monkeypatch.setenv("EVAL_TOKEN_EXPIRE_MINUTES", "7")
    monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", "99")
    claims = decode_access_token(request_token(client).json()["token"])
    assert claims["exp"] - claims["iat"] == timedelta(minutes=7).total_seconds()


def test_endpoint_is_in_openapi_with_the_exact_path(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/eval/token" in paths and "post" in paths["/api/eval/token"]
    assert {"/api/auth/register", "/api/auth/login", "/api/auth/me", "/api/auth/profile"} <= set(paths)
