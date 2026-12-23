"""Passwords, JWTs, auth configuration, the bearer dependency, registration and login."""
import re
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.auth import tokens
from app.auth.dependencies import AuthenticationError, resolve_user_from_token
from app.auth.password import MAX_PASSWORD_LENGTH, burn_password_check, hash_password, verify_password
from app.auth.tokens import TokenError, create_access_token, decode_access_token, validate_access_token
from app.config import (
    get_access_token_expire_minutes, get_eval_token_expire_minutes, get_jwt_secret, validate_auth_config,
)
from app.models import Cart, User
from app.services import user_service
from tests.conftest import TEST_JWT_SECRET

PASSWORD = "Example-Password-123"


def register_payload(**overrides):
    body = {
        "email": "user@example.com", "password": PASSWORD, "delivery_address": "12 Example Street",
        "city": "Bengaluru", "diet": "veg", "allergens": ["peanuts"], "default_budget": 500,
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not ...}  # pass ... to drop a field


def register(client, **overrides):
    return client.post("/api/auth/register", json=register_payload(**overrides))


def count_users(read):
    return read(lambda s: s.scalar(select(func.count()).select_from(User)))


# ============================ passwords ============================
def test_hash_is_argon2id_and_not_plaintext():
    hashed = hash_password(PASSWORD)
    assert hashed.startswith("$argon2id$") and PASSWORD not in hashed


def test_same_password_gets_different_salted_hashes():
    assert hash_password(PASSWORD) != hash_password(PASSWORD)


def test_verify_correct_and_incorrect_password():
    hashed = hash_password(PASSWORD)
    assert verify_password(PASSWORD, hashed) is True
    assert verify_password(PASSWORD + "x", hashed) is False
    assert verify_password(PASSWORD.upper(), hashed) is False  # passwords are case-sensitive, never altered


@pytest.mark.parametrize("stored", ["not-a-hash", "", None, "$argon2id$garbage", "$2b$12$abcdefghijklmnopqrstuv"])
def test_malformed_stored_hash_is_a_safe_failure(stored):
    assert verify_password(PASSWORD, stored) is False


@pytest.mark.parametrize("bad", ["", "short", "1234567", "x" * (MAX_PASSWORD_LENGTH + 1)])
def test_password_length_enforced(bad):
    with pytest.raises(ValueError):
        hash_password(bad)


def test_boundary_lengths_accepted_and_nothing_is_truncated_or_stripped():
    for pw in ("12345678", "x" * MAX_PASSWORD_LENGTH, "  spaced password  "):
        assert verify_password(pw, hash_password(pw))
    assert not verify_password("spaced password", hash_password("  spaced password  "))
    assert verify_password("a" * MAX_PASSWORD_LENGTH, hash_password("a" * MAX_PASSWORD_LENGTH))
    assert not verify_password("a" * 100, hash_password("a" * MAX_PASSWORD_LENGTH))  # no silent truncation


def test_oversized_password_is_rejected_without_hashing():
    assert verify_password("x" * 100000, hash_password(PASSWORD)) is False


# ============================ JWT ============================
def claims(**overrides):
    now = datetime.now(timezone.utc)
    base = {"sub": "42", "type": "access", "iat": now, "exp": now + timedelta(minutes=5),
            "iss": "twiggy-genie", "aud": "twiggy-genie-api", "jti": "abc"}
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not ...}


def forge(secret=TEST_JWT_SECRET, algorithm="HS256", **overrides):
    return jwt.encode(claims(**overrides), secret, algorithm=algorithm)


def test_valid_token_roundtrip_and_claims():
    token = create_access_token(42, timedelta(minutes=5))
    decoded = decode_access_token(token)
    assert decoded["sub"] == "42" and decoded["type"] == "access"
    assert decoded["iss"] == "twiggy-genie" and decoded["aud"] == "twiggy-genie-api" and decoded["jti"]
    assert decoded["exp"] - decoded["iat"] == 300
    assert validate_access_token(token) == 42
    assert jwt.get_unverified_header(token)["alg"] == "HS256"


def test_token_carries_no_profile_data():
    decoded = decode_access_token(create_access_token(7, timedelta(minutes=1)))
    assert set(decoded) == {"sub", "type", "iat", "exp", "iss", "aud", "jti"}


def test_each_token_has_a_unique_jti():
    a, b = (decode_access_token(create_access_token(1, timedelta(minutes=1)))["jti"] for _ in range(2))
    assert a != b


@pytest.mark.parametrize("bad_id", [0, -1, True, "1", 1.5, 2**31, None])
def test_cannot_create_token_for_invalid_user_id(bad_id):
    with pytest.raises(ValueError):
        create_access_token(bad_id, timedelta(minutes=1))


@pytest.mark.parametrize("lifetime", [timedelta(0), timedelta(minutes=-1)])
def test_cannot_create_token_with_nonpositive_lifetime(lifetime):
    with pytest.raises(ValueError):
        create_access_token(1, lifetime)


def test_expired_token_rejected():
    with pytest.raises(TokenError):
        validate_access_token(forge(exp=datetime.now(timezone.utc) - timedelta(seconds=5)))


def test_tampered_payload_rejected():
    head, payload, sig = create_access_token(1, timedelta(minutes=5)).split(".")
    flipped = ("A" if payload[5] != "A" else "B")
    with pytest.raises(TokenError):
        validate_access_token(f"{head}.{payload[:5]}{flipped}{payload[6:]}.{sig}")


def test_wrong_signature_rejected():
    with pytest.raises(TokenError):
        validate_access_token(forge(secret="a-completely-different-secret-0123456789abcdef"))


@pytest.mark.parametrize("field,value", [("iss", "someone-else"), ("aud", "another-api")])
def test_wrong_issuer_or_audience_rejected(field, value):
    with pytest.raises(TokenError):
        validate_access_token(forge(**{field: value}))


@pytest.mark.parametrize("missing", tokens.REQUIRED_CLAIMS)
def test_every_required_claim_must_be_present(missing):
    with pytest.raises(TokenError):
        validate_access_token(forge(**{missing: ...}))


@pytest.mark.parametrize("sub", ["abc", "0", "-1", "1.5", "007", "", " 1", "99999999999", 42, None])
def test_invalid_subject_rejected(sub):
    with pytest.raises(TokenError):
        validate_access_token(forge(sub=sub))


@pytest.mark.parametrize("token_type", ["refresh", "ACCESS", "", None, 1])
def test_unexpected_token_type_rejected(token_type):
    with pytest.raises(TokenError):
        validate_access_token(forge(type=token_type))


def test_unsigned_token_rejected():
    with pytest.raises(TokenError):
        validate_access_token(jwt.encode(claims(), None, algorithm="none"))


@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
@pytest.mark.parametrize("algorithm", ["HS384", "HS512"])
def test_algorithm_substitution_rejected_even_with_the_right_secret(algorithm):
    with pytest.raises(TokenError):
        validate_access_token(forge(algorithm=algorithm))


@pytest.mark.parametrize("garbage", ["", "abc", "a.b.c", "....", None, 123, "Bearer x"])
def test_malformed_tokens_rejected(garbage):
    with pytest.raises(TokenError):
        validate_access_token(garbage)


# ============================ configuration ============================
def test_token_lifetimes_are_configurable(monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", "15")
    monkeypatch.setenv("EVAL_TOKEN_EXPIRE_MINUTES", "30")
    assert (get_access_token_expire_minutes(), get_eval_token_expire_minutes()) == (15, 30)
    monkeypatch.delenv("ACCESS_TOKEN_EXPIRE_MINUTES")
    monkeypatch.delenv("EVAL_TOKEN_EXPIRE_MINUTES")
    assert (get_access_token_expire_minutes(), get_eval_token_expire_minutes()) == (1440, 1440)


@pytest.mark.parametrize("bad", ["0", "-5", "abc", "1.5"])
def test_invalid_lifetime_settings_rejected(monkeypatch, bad):
    monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", bad)
    with pytest.raises(RuntimeError):
        validate_auth_config()


@pytest.mark.parametrize("secret", ["", "   ", "short", "a" * 40, "change-me"])
def test_missing_or_weak_secret_is_refused_without_echoing_it(monkeypatch, secret):
    monkeypatch.setenv("JWT_SECRET_KEY", secret)
    with pytest.raises(RuntimeError) as exc:
        get_jwt_secret()
    assert secret.strip() == "" or secret not in str(exc.value)


def test_unset_secret_has_no_fallback(monkeypatch):
    monkeypatch.delenv("JWT_SECRET_KEY")
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        create_access_token(1, timedelta(minutes=1))


def test_only_hs256_is_allowed(monkeypatch):
    monkeypatch.setenv("JWT_ALGORITHM", "HS512")
    with pytest.raises(RuntimeError):
        validate_auth_config()


def test_app_refuses_to_start_with_a_weak_secret(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app

    monkeypatch.setenv("JWT_SECRET_KEY", "weak")
    with pytest.raises(RuntimeError):
        with TestClient(create_app()):
            pass


# ============================ bearer dependency (/api/auth/me) ============================
def test_missing_token_is_401_with_challenge_header(client):
    response = client.get("/api/auth/me")
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("header", ["Basic dXNlcjpwdw==", "Bearer", "Bearer ", "Token abc", "abc", "Bearer a b"])
def test_malformed_authorization_headers_rejected(client, header):
    response = client.get("/api/auth/me", headers={"Authorization": header})
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"


def test_garbage_and_expired_tokens_rejected(client):
    for token in ("garbage", forge(exp=datetime.now(timezone.utc) - timedelta(minutes=1))):
        response = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401


def test_valid_token_for_nonexistent_user_rejected(client):
    token = create_access_token(99999, timedelta(minutes=5))
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_valid_token_resolves_the_user(client):
    body = register(client).json()
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["id"] == body["user"]["id"]


def test_user_id_in_query_cannot_change_identity(client):
    a = register(client, email="a@example.com").json()
    b = register(client, email="b@example.com").json()
    me = client.get(f"/api/auth/me?user_id={b['user']['id']}", headers={"Authorization": f"Bearer {a['access_token']}"})
    assert me.json()["email"] == "a@example.com"


def test_resolver_is_usable_without_fastapi(client, city_engine, read):
    """The future MCP server calls this directly with a session and a token."""
    token = register(client).json()["access_token"]
    from sqlalchemy.orm import Session

    with Session(city_engine) as s:
        assert resolve_user_from_token(s, token).email == "user@example.com"
        with pytest.raises(AuthenticationError):
            resolve_user_from_token(s, "nonsense")
        with pytest.raises(AuthenticationError):
            resolve_user_from_token(s, create_access_token(424242, timedelta(minutes=1)))


# ============================ registration ============================
def test_successful_registration(client, read):
    response = register(client)
    assert response.status_code == 201
    body = response.json()
    assert body["token_type"] == "bearer" and body["access_token"]
    assert body["user"] == {
        "id": body["user"]["id"], "email": "user@example.com", "city": "Bengaluru",
        "delivery_address": "12 Example Street", "diet": "veg", "allergens": ["peanut"],
        "default_budget": "500.00", "lat": None, "lng": None,
    }
    user = read(lambda s: s.scalar(select(User)))
    assert user.is_eval is False and user.password_hash.startswith("$argon2id$")


def test_response_never_contains_hash_or_password(client):
    text = register(client).text
    assert "argon2" not in text and PASSWORD not in text and "password" not in text


def test_registration_does_not_create_a_cart(client, read):
    register(client)
    assert read(lambda s: s.scalar(select(func.count()).select_from(Cart))) == 0


def test_email_is_trimmed_and_lowercased(client):
    assert register(client, email="  Mixed.Case@Example.COM ").json()["user"]["email"] == "mixed.case@example.com"


def test_duplicate_email_is_409_including_other_casing(client, read):
    assert register(client).status_code == 201
    assert register(client).status_code == 409
    assert register(client, email="USER@EXAMPLE.COM").status_code == 409
    assert count_users(read) == 1


def test_database_unique_index_decides_a_registration_race(city_engine):
    """Simulates two requests that both passed the pre-check: the second insert must fail cleanly."""
    from sqlalchemy.orm import Session

    with Session(city_engine) as s:
        user_service._save_new_user(s, User(email="race@example.com", password_hash="h", diet="veg"))
    with Session(city_engine) as s:
        with pytest.raises(user_service.DuplicateEmailError):
            user_service._save_new_user(s, User(email="race@example.com", password_hash="h", diet="veg"))
        assert s.scalar(select(func.count()).select_from(User)) == 1  # the session is still usable after rollback


@pytest.mark.parametrize("email", ["not-an-email", "a@", "@b.com", "a b@c.com", "", "a@b", "x" * 250 + "@example.com", 5, None])
def test_invalid_email_rejected(client, email):
    assert register(client, email=email).status_code == 422


@pytest.mark.parametrize("email", ["x@eval.twiggy.invalid", "x@sub.eval.twiggy.invalid", "X@EVAL.TWIGGY.INVALID"])
def test_reserved_evaluation_domain_rejected(client, email):
    assert register(client, email=email).status_code == 422


def test_missing_password_rejected(client):
    assert register(client, password=...).status_code == 422


@pytest.mark.parametrize("password", ["", "short", "1234567", "x" * 129, None, 12345678])
def test_invalid_password_rejected_and_never_echoed(client, password):
    response = register(client, password=password)
    assert response.status_code == 422
    assert "input" not in response.text and (not isinstance(password, str) or not password or password not in response.text)


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg", " VEG ", "NonVeg"])
def test_all_valid_diets_accepted_and_normalised(client, diet, read):
    response = register(client, diet=diet)
    assert response.status_code == 201
    assert response.json()["user"]["diet"] == diet.strip().lower()


@pytest.mark.parametrize("diet", [..., None, "", "vegan", "egg", "pescatarian", 5, ["veg"]])
def test_missing_or_invalid_diet_rejected_never_defaulted(client, diet, read):
    assert register(client, diet=diet).status_code == 422
    assert count_users(read) == 0


@pytest.mark.parametrize("city,canonical", [("bengaluru", "Bengaluru"), ("  MUMBAI ", "Mumbai"), ("new  delhi", None), ("Atlantis", None), ("", None), (5, None)])
def test_city_must_be_supported_and_is_canonicalised(client, city, canonical, read):
    response = register(client, city=city)
    if canonical:
        assert response.status_code == 201 and response.json()["user"]["city"] == canonical
    else:
        assert response.status_code == 422 and count_users(read) == 0


def test_missing_city_rejected(client):
    assert register(client, city=...).status_code == 422


@pytest.mark.parametrize("address", [..., None, "", "   ", "x" * 501])
def test_regular_user_needs_a_valid_address(client, address, read):
    assert register(client, delivery_address=address).status_code == 422
    assert count_users(read) == 0


@pytest.mark.parametrize("coords", [{"lat": 12.9}, {"lng": 77.6}, {"lat": 91, "lng": 0}, {"lat": 0, "lng": 181},
                                    {"lat": -91, "lng": 0}, {"lat": "x", "lng": 1}, {"lat": True, "lng": 1}])
def test_invalid_coordinates_rejected(client, coords):
    assert register(client, **coords).status_code == 422


@pytest.mark.parametrize("raw", ['{"lat": NaN, "lng": 1}', '{"lat": 1, "lng": Infinity}', '{"lat": -Infinity, "lng": 1}', '{"default_budget": 1e400}', '{"default_budget": NaN}'])
def test_non_finite_coordinates_rejected(client, raw):
    payload = register_payload()
    body = raw[:-1] + ", " + ", ".join(f'"{k}": "{v}"' for k, v in payload.items()) + "}"
    response = client.post("/api/auth/register", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 422


def test_valid_coordinates_accepted(client):
    user = register(client, lat=12.9716, lng=77.5946).json()["user"]
    assert (user["lat"], user["lng"]) == (12.9716, 77.5946)


@pytest.mark.parametrize("budget,expected", [(500, "500.00"), ("499.50", "499.50"), (0.5, "0.50"), (99999999.99, "99999999.99")])
def test_valid_budgets(client, budget, expected):
    assert register(client, default_budget=budget).json()["user"]["default_budget"] == expected


@pytest.mark.parametrize("budget", [0, -5, "abc", 1.234, "10.001", True, 10**9, "NaN", "Infinity", "1e400", [], {}])
def test_invalid_budgets_rejected_not_rounded(client, budget):
    assert register(client, default_budget=budget).status_code == 422


def test_budget_is_optional(client):
    assert register(client, default_budget=...).json()["user"]["default_budget"] is None


def test_allergens_are_normalised(client):
    user = register(client, allergens=["Peanuts", "tree nuts", "DAIRY", "dairy"]).json()["user"]
    assert user["allergens"] == ["dairy", "peanut", "tree_nut"]


@pytest.mark.parametrize("allergens", ["peanut", None, ["kryptonite"], ["nuts"], [1], [None], {"a": 1}])
def test_bad_allergens_rejected(client, allergens):
    assert register(client, allergens=allergens).status_code == 422


def test_omitted_allergens_means_none_declared(client):
    assert register(client, allergens=...).json()["user"]["allergens"] == []


@pytest.mark.parametrize("extra", [{"is_eval": True}, {"id": 99}, {"password_hash": "x"}, {"created_at": "2020-01-01"},
                                   {"updated_at": "2020-01-01"}, {"admin": True}])
def test_protected_and_unknown_fields_rejected(client, extra, read):
    assert client.post("/api/auth/register", json={**register_payload(), **extra}).status_code == 422
    assert count_users(read) == 0


def test_failed_registration_leaves_no_partial_user(client, read):
    register(client, city="Atlantis")
    register(client, diet="vegan")
    register(client, allergens=["kryptonite"])
    assert count_users(read) == 0


# ============================ login ============================
def login(client, email="user@example.com", password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_login_succeeds_and_token_works(client):
    register(client)
    response = login(client)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access_token", "token_type", "user"} and body["token_type"] == "bearer"
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["email"] == "user@example.com"


def test_login_email_is_case_and_whitespace_insensitive(client):
    register(client)
    assert login(client, email="  USER@Example.com ").status_code == 200


def test_login_failures_are_identical_and_generic(client):
    register(client)
    eval_token = client.post("/api/eval/token", json={"diet": "veg", "city": "Pune", "budget": 100})
    assert eval_token.status_code == 200
    eval_email = client.get("/api/auth/me", headers={"Authorization": f"Bearer {eval_token.json()['token']}"}).json()["email"]
    responses = [
        login(client, password="wrong-password-1"),   # wrong password
        login(client, email="nobody@example.com"),     # unknown user
        login(client, email=eval_email),               # evaluation account
    ]
    assert all(r.status_code == 401 for r in responses)
    assert all(r.headers["www-authenticate"] == "Bearer" for r in responses)
    assert len({r.text for r in responses}) == 1
    assert responses[0].json() == {"detail": "Invalid email or password."}


def test_eval_flagged_account_cannot_password_login_even_if_it_has_a_hash(client, city_engine):
    """The database allows is_eval=true with a hash; the login rule must not rely on the hash being NULL."""
    from sqlalchemy.orm import Session

    with Session(city_engine) as s, s.begin():
        s.add(User(email="evalhash@example.com", password_hash=hash_password(PASSWORD), is_eval=True, diet="veg"))
    assert login(client, email="evalhash@example.com").status_code == 401


def test_dummy_hash_check_runs_for_unknown_and_eval_accounts_only(client, monkeypatch):
    register(client)
    calls = []
    monkeypatch.setattr(user_service, "burn_password_check", lambda pw: calls.append(pw))
    login(client, email="nobody@example.com")
    assert len(calls) == 1
    login(client, password="wrong-password-1")  # real account: a real verification already did the work
    assert len(calls) == 1


def test_login_rejects_unexpected_fields_and_missing_values(client):
    assert client.post("/api/auth/login", json={"email": "a@b.com", "password": "x", "is_eval": True}).status_code == 422
    assert client.post("/api/auth/login", json={"email": "a@b.com"}).status_code == 422
    assert client.post("/api/auth/login", json={"email": "a@b.com", "password": ""}).status_code == 422


def test_token_lifetime_comes_from_settings(client, monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", "11")
    token = register(client).json()["access_token"]
    decoded = decode_access_token(token)
    assert decoded["exp"] - decoded["iat"] == 11 * 60


def test_burn_password_check_is_harmless():
    assert burn_password_check("whatever") is None
