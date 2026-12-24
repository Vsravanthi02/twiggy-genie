"""Phase 5: Bearer authentication on /mcp, tested over real HTTP (not helper functions)."""
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest

from tests.conftest import TEST_JWT_SECRET
from tests.mcp_support import call, fail, ok, run_client, token_for, token_of

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
CALL = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "view_cart", "arguments": {}}}
BASE_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


def post(server, body, authorization=None):
    headers = dict(BASE_HEADERS)
    if authorization is not None:
        headers["Authorization"] = authorization
    return httpx.post(server.url, headers=headers, json=body)


def claims(**overrides):
    now = datetime.now(timezone.utc)
    base = {"sub": "1", "type": "access", "iat": now, "exp": now + timedelta(minutes=5), "iss": "twiggy-genie",
            "aud": "twiggy-genie-api", "jti": "abc"}
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not ...}


def forge(secret=TEST_JWT_SECRET, algorithm="HS256", **overrides):
    return jwt.encode(claims(**overrides), secret, algorithm=algorithm)


def assert_rejected(reply):
    assert reply.status_code == 401, reply.text
    assert reply.headers["www-authenticate"].startswith("Bearer")
    assert reply.json() == {"detail": "Not authenticated."}  # identical for every cause: nothing to learn from it


# ------------------------------------------------------------------------------------------------ rejection
@pytest.mark.parametrize("body", [INIT, LIST, CALL], ids=["initialize", "tools/list", "tools/call"])
def test_every_kind_of_mcp_request_needs_authentication(mcp_server, body):
    reply = post(mcp_server, body)
    assert_rejected(reply)
    assert "www-authenticate" in reply.headers and reply.headers["www-authenticate"] == "Bearer"  # no token at all: plain challenge


@pytest.mark.parametrize("header", [
    "", "Bearer", "Basic dXNlcjpwYXNz", "Token abc", "Bearer a b", "Bearer not-a-jwt", "Bearer a.b.c", "Bearer " + "x" * 6000,
    "Bearer null", "Bearer undefined", "Bearer Bearer", "Bearer  two-spaces-then-junk",
])
def test_malformed_authorization_headers_are_rejected(mcp_server, header):
    assert_rejected(httpx.post(mcp_server.url, headers={**BASE_HEADERS, "Authorization": header}, json=INIT))


@pytest.mark.parametrize("header", [None, "", " ", "Bearer", "Bearer ", "Bearer a b", "Basic abc", "Token abc", "Bearerabc", "Bearer\tabc", "Bearer a\nb"])
def test_the_header_parser_extracts_nothing_from_anything_that_is_not_exactly_scheme_and_one_token(header):
    from app.mcp.auth import extract_bearer_token

    assert extract_bearer_token(header) is None


def test_the_header_parser_extracts_a_well_formed_token():
    from app.mcp.auth import extract_bearer_token

    assert extract_bearer_token("Bearer abc.def.ghi") == "abc.def.ghi" == extract_bearer_token("  bearer abc.def.ghi  ")


@pytest.mark.parametrize("token", [
    forge(secret="a-completely-different-signing-secret-0123456789abcdef"),   # invalid signature
    forge(exp=datetime.now(timezone.utc) - timedelta(minutes=1)),            # expired
    forge(iss="someone-else"), forge(aud="another-api"),                     # wrong issuer / audience
    forge(type="refresh"), forge(type=...),                                  # wrong / missing type
    forge(sub=...), forge(exp=...), forge(jti=...), forge(iat=...), forge(iss=...), forge(aud=...),  # required claim missing
    forge(sub="0"), forge(sub="-5"), forge(sub="01"), forge(sub="1.0"), forge(sub="abc"), forge(sub=7), forge(sub="9" * 20),  # bad subject
    forge(algorithm="HS512"),                                                # wrong algorithm
    jwt.encode(claims(), None, algorithm="none"),                            # unsigned
], ids=lambda t: t[-12:])
def test_forged_or_invalid_tokens_are_rejected_with_a_bearer_challenge(mcp_server, token):
    reply = post(mcp_server, INIT, f"Bearer {token}")
    assert_rejected(reply)
    assert reply.headers["www-authenticate"] == 'Bearer error="invalid_token"'


def test_a_valid_token_for_a_user_that_does_not_exist_is_rejected(mcp_server):
    assert_rejected(post(mcp_server, INIT, f"Bearer {token_for(987654)}"))


def test_a_token_for_a_user_deleted_after_issue_stops_working(mcp_server, shop_user, shop_engine):
    from sqlalchemy import delete
    from sqlalchemy.orm import Session

    from app.models import User

    user = shop_user()
    token = token_of(user)
    assert post(mcp_server, INIT, f"Bearer {token}").status_code == 200
    with Session(shop_engine) as s, s.begin():
        s.execute(delete(User).where(User.id == user.id))
    assert_rejected(post(mcp_server, INIT, f"Bearer {token}"))


def test_a_token_that_expires_after_working_stops_working(mcp_server, shop_user):
    user = shop_user()
    from app.auth.tokens import create_access_token

    token = create_access_token(user.id, timedelta(seconds=2))
    assert ok(call(mcp_server, token, "view_cart"))["items"] == []
    time.sleep(3.2)
    assert_rejected(post(mcp_server, INIT, f"Bearer {token}"))


def test_unauthenticated_requests_never_reach_the_business_services(mcp_server, monkeypatch):
    import app.services.cart_service as cart
    import app.services.checkout_service as checkout
    import app.services.menu_service as menu
    import app.services.order_service as orders
    import app.services.restaurant_service as restaurants

    reached = []

    def tripwire(label):
        def fn(*a, **k):
            reached.append(label)
            raise AssertionError(f"{label} was reached")
        return fn

    for module, names in ((cart, ["get_cart", "add_item"]), (checkout, ["preview_order", "place_order"]),
                          (menu, ["get_menu"]), (orders, ["track_order", "cancel_order"]), (restaurants, ["search_restaurants"])):
        for name in names:
            monkeypatch.setattr(module, name, tripwire(name))
    tools = {"search_restaurants": {}, "get_menu": {"restaurant_id": "R001"}, "add_to_cart": {"dish_id": "D0001", "quantity": 1},
             "view_cart": {}, "preview_order": {}, "place_order": {"confirmation_id": "x"}, "track_order": {"order_id": 1},
             "cancel_order": {"order_id": 1}}
    for name, arguments in tools.items():
        body = {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        for authorization in (None, "Bearer junk", f"Bearer {forge(secret='wrong-secret-wrong-secret-wrong-secret-xyz')}"):
            assert_rejected(post(mcp_server, body, authorization))
    assert reached == []
    # positive control: the same tripwire IS reached once the caller is authenticated (so the check above can fail)
    token = mcp_server.eval_token()
    assert fail(call(mcp_server, token, "view_cart"))["code"] == "INTERNAL_ERROR"
    assert reached == ["get_cart"]


# ------------------------------------------------------------------------------------------------ acceptance
def test_regular_and_evaluation_user_tokens_both_work(mcp_server, shop_user):
    regular = shop_user(regular=True, city="Pune", diet="veg")
    assert ok(call(mcp_server, token_of(regular), "view_cart"))["items"] == []
    evaluation = mcp_server.eval_token(city="Mumbai", diet="jain")
    applied = ok(call(mcp_server, evaluation, "search_restaurants", limit=1))["applied"]
    assert (applied["city"], applied["diet"]) == ("Mumbai", "jain")


def test_scheme_name_is_case_insensitive_per_rfc_7235(mcp_server):
    token = mcp_server.eval_token()
    for scheme in ("Bearer", "bearer", "BEARER"):
        assert post(mcp_server, INIT, f"{scheme} {token}").status_code == 200


def test_register_login_token_works_on_mcp_too(mcp_server):
    body = {"email": "mcp.person@example.com", "password": "Example-Password-123", "delivery_address": "12 Example Street",
            "city": "Pune", "diet": "veg", "allergens": [], "default_budget": 300}
    registered = httpx.post(mcp_server.base + "/api/auth/register", json=body)
    assert registered.status_code in (200, 201), registered.text
    login = httpx.post(mcp_server.base + "/api/auth/login", json={"email": body["email"], "password": body["password"]})
    assert login.status_code == 200, login.text
    token = login.json().get("access_token") or login.json().get("token")
    assert ok(call(mcp_server, token, "search_restaurants", limit=1))["applied"]["city"] == "Pune"


# ------------------------------------------------------------------------------------------------ identity per request
def test_different_tokens_on_one_server_act_as_different_users(mcp_server, shop_user):
    pune = shop_user(city="Pune", diet="veg")
    delhi = shop_user(city="Delhi", diet="nonveg")
    for _ in range(3):  # alternate, so a stale "current user" would show up
        a = ok(call(mcp_server, token_of(pune), "search_restaurants", limit=1))["applied"]
        b = ok(call(mcp_server, token_of(delhi), "search_restaurants", limit=1))["applied"]
        assert (a["city"], a["diet"]) == ("Pune", "veg") and (b["city"], b["diet"]) == ("Delhi", "nonveg")


def test_the_profile_is_read_fresh_on_every_request(mcp_server, shop_user, shop_engine):
    from sqlalchemy import update
    from sqlalchemy.orm import Session

    from app.models import User

    user = shop_user(city="Pune", diet="nonveg")
    token = token_of(user)
    assert ok(call(mcp_server, token, "search_restaurants", limit=1))["applied"]["diet"] == "nonveg"
    with Session(shop_engine) as s, s.begin():
        s.execute(update(User).where(User.id == user.id).values(diet="veg", allergens=["peanut"]))
    applied = ok(call(mcp_server, token, "search_restaurants", limit=1))["applied"]
    assert applied["diet"] == "veg" and "peanut" in applied["allergens"]


def test_identity_is_never_taken_from_arguments(mcp_server, shop_user):
    me, other = shop_user(city="Pune"), shop_user(city="Delhi")
    attempt = {"user_id": other.id, "email": "x@y.z", "token": token_of(other), "authorization": f"Bearer {token_of(other)}", "limit": 1}
    result = run_client(mcp_server, token_of(me), lambda s: s.call_tool("search_restaurants", attempt))
    assert ok(result)["applied"]["city"] == "Pune"


# ------------------------------------------------------------------------------------------------ secrets
def test_tokens_and_authorization_headers_are_never_logged(mcp_server, caplog):
    good = mcp_server.eval_token()
    bad = forge(secret="a-completely-different-signing-secret-0123456789abcdef")
    with caplog.at_level(logging.DEBUG):
        call(mcp_server, good, "view_cart")
        call(mcp_server, good, "place_order", confirmation_id="not-valid")
        post(mcp_server, INIT, f"Bearer {bad}")
        httpx.post(mcp_server.url, headers={**BASE_HEADERS, "Authorization": f"Bearer {good}"}, content=b"{broken")
    text = caplog.text + "".join(str(r.args) for r in caplog.records)
    for secret in (good, bad, good.split(".")[1], TEST_JWT_SECRET):
        assert secret not in text
