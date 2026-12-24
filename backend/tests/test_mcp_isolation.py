"""Phase 5: users must never see or affect each other through /mcp (identity, carts, confirmations, orders, sessions).

SQLite is used here to prove ROUTING of identity (who is the caller?), not locking or transactional races: those are tested on real
PostgreSQL in test_mcp_pg.py. Nothing in this file claims otherwise.
"""
import asyncio
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.mcp.auth import USER_ID_SCOPE_KEY, BearerAuthApp, authenticated_user_id
from app.mcp.errors import McpAuthenticationError
from app.models import Order
from tests.mcp_support import call, fail, ok, token_for, token_of
from tests.shop_helpers import find_dish


def t(server, user, tool, **arguments):
    return call(server, token_of(user), tool, **arguments)


def stage(server, user, dish, quantity=1):
    ok(t(server, user, "add_to_cart", dish_id=dish["id"], quantity=quantity))
    return ok(t(server, user, "preview_order"))


# ------------------------------------------------------------------------------------------------ data isolation
def test_two_users_have_independent_carts(mcp_server, shop_user):
    a, b = shop_user(city="Bengaluru", diet="nonveg"), shop_user(city="Bengaluru", diet="nonveg")
    dish_a, dish_b = find_dish(city="Bengaluru", nth=0), find_dish(city="Bengaluru", nth=5)
    ok(t(mcp_server, a, "add_to_cart", dish_id=dish_a["id"], quantity=2))
    assert ok(t(mcp_server, b, "view_cart"))["items"] == []
    ok(t(mcp_server, b, "add_to_cart", dish_id=dish_b["id"], quantity=1))
    assert [(i["dish_id"], i["quantity"]) for i in ok(t(mcp_server, a, "view_cart"))["items"]] == [(dish_a["id"], 2)]
    assert [(i["dish_id"], i["quantity"]) for i in ok(t(mcp_server, b, "view_cart"))["items"]] == [(dish_b["id"], 1)]


def test_dietary_restrictions_belong_to_their_own_user(mcp_server, shop_user, shop_engine):
    veg, nonveg = shop_user(city="Bengaluru", diet="veg"), shop_user(city="Bengaluru", diet="nonveg")
    chicken = find_dish(city="Bengaluru", veg_type="nonveg")
    for _ in range(2):  # interleave so a leaked "last user" would flip an outcome
        assert fail(t(mcp_server, veg, "add_to_cart", dish_id=chicken["id"]))["code"] == "DIET_VIOLATION"
        assert ok(t(mcp_server, nonveg, "add_to_cart", dish_id=chicken["id"]))["item_count"] >= 1
    assert ok(t(mcp_server, veg, "view_cart"))["items"] == []


def test_a_confirmation_belongs_to_one_user_and_looks_unknown_to_everyone_else(mcp_server, shop_user, shop_engine):
    a, b = shop_user(city="Bengaluru", diet="nonveg"), shop_user(city="Bengaluru", diet="nonveg")
    dish = find_dish(city="Bengaluru")
    preview = stage(mcp_server, a, dish)
    ok(t(mcp_server, b, "add_to_cart", dish_id=dish["id"]))
    theirs = fail(t(mcp_server, b, "place_order", confirmation_id=preview["confirmation_id"]))
    unknown = fail(t(mcp_server, b, "place_order", confirmation_id=str(uuid.uuid4())))
    assert theirs == unknown and theirs["code"] == "CONFIRMATION_NOT_FOUND"  # indistinguishable: no existence oracle
    with Session(shop_engine) as s:
        assert s.scalar(select(func.count()).select_from(Order)) == 0
    assert ok(t(mcp_server, a, "place_order", confirmation_id=preview["confirmation_id"]))["order"]["status"] == "PLACED"  # still A's to use


def test_a_high_value_challenge_is_equally_private(mcp_server, shop_user, shop_engine):
    a, b = shop_user(city="Bengaluru", diet="nonveg"), shop_user(city="Bengaluru", diet="nonveg")
    dish = find_dish(city="Bengaluru")
    dish = find_dish(city="Bengaluru", min_price=100)
    preview = stage(mcp_server, a, dish, quantity=-(-2100 // int(dish["price"])))  # smallest quantity that is clearly above Rs 2,000
    assert preview["high_value_confirmation_required"] is True
    challenge = fail(t(mcp_server, a, "place_order", confirmation_id=preview["confirmation_id"]))["details"]["confirmation_id"]
    ok(t(mcp_server, b, "add_to_cart", dish_id=dish["id"], quantity=int(preview["item_count"])))
    for stolen in (preview["confirmation_id"], challenge):
        assert fail(t(mcp_server, b, "place_order", confirmation_id=stolen))["code"] == "CONFIRMATION_NOT_FOUND"
    with Session(shop_engine) as s:
        assert s.scalar(select(func.count()).select_from(Order)) == 0


@pytest.mark.parametrize("tool", ["track_order", "cancel_order"])
def test_another_users_order_looks_exactly_like_a_missing_order(mcp_server, shop_user, shop_engine, tool):
    a, b = shop_user(city="Bengaluru", diet="nonveg"), shop_user(city="Bengaluru", diet="nonveg")
    preview = stage(mcp_server, a, find_dish(city="Bengaluru"))
    order_id = ok(t(mcp_server, a, "place_order", confirmation_id=preview["confirmation_id"]))["order"]["order_id"]
    theirs = fail(t(mcp_server, b, tool, order_id=order_id))
    missing = fail(t(mcp_server, b, tool, order_id=order_id + 1000))
    assert theirs["code"] == missing["code"] == "ORDER_NOT_FOUND" and theirs["message"] == missing["message"]
    assert ok(t(mcp_server, a, "track_order", order_id=order_id))["status"] == "PLACED"  # B's attempt changed nothing
    assert "order_id" not in str(theirs["details"].get("status", ""))


def test_a_users_orders_are_never_visible_to_another_users_tracking_loop(mcp_server, shop_user):
    users = [shop_user(city="Bengaluru", diet="nonveg") for _ in range(3)]
    order_ids = {}
    for i, user in enumerate(users):
        preview = stage(mcp_server, user, find_dish(city="Bengaluru", nth=i))
        order_ids[user.id] = ok(t(mcp_server, user, "place_order", confirmation_id=preview["confirmation_id"]))["order"]["order_id"]
    for viewer in users:
        for owner in users:
            result = t(mcp_server, viewer, "track_order", order_id=order_ids[owner.id])
            assert (not result.isError) == (viewer.id == owner.id)


# ------------------------------------------------------------------------------------------------ concurrency of identity
def test_concurrent_calls_from_different_users_keep_their_own_identity(mcp_server, shop_user):
    cities = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
    users = [shop_user(city=city, diet="veg" if i % 2 else "nonveg") for i, city in enumerate(cities)]
    barrier = threading.Barrier(len(users))

    def worker(user):
        barrier.wait(timeout=30)
        seen = []
        for _ in range(4):
            applied = ok(t(mcp_server, user, "search_restaurants", limit=1))["applied"]
            seen.append((applied["city"], applied["diet"]))
        return user, seen

    with ThreadPoolExecutor(len(users)) as pool:
        outcomes = list(pool.map(worker, users))
    for user, seen in outcomes:
        expected = (cities[users.index(user)], "veg" if users.index(user) % 2 else "nonveg")
        assert set(seen) == {expected}


def test_concurrent_cart_writes_by_different_users_land_in_their_own_carts(mcp_server, shop_user):
    users = [shop_user(city="Bengaluru", diet="nonveg") for _ in range(5)]
    dishes = [find_dish(city="Bengaluru", nth=i * 3) for i in range(5)]
    barrier = threading.Barrier(len(users))

    def worker(i):
        barrier.wait(timeout=30)
        return ok(t(mcp_server, users[i], "add_to_cart", dish_id=dishes[i]["id"], quantity=i + 1))

    with ThreadPoolExecutor(len(users)) as pool:
        list(pool.map(worker, range(5)))
    for i, user in enumerate(users):
        items = ok(t(mcp_server, user, "view_cart"))["items"]
        assert [(x["dish_id"], x["quantity"]) for x in items] == [(dishes[i]["id"], i + 1)]


def test_an_exception_for_one_caller_does_not_leak_into_the_next_call(mcp_server, shop_user, monkeypatch):
    import app.services.cart_service as cart

    a, b = shop_user(city="Pune", diet="veg"), shop_user(city="Delhi", diet="nonveg")
    real = cart.get_cart
    monkeypatch.setattr(cart, "get_cart", lambda *args, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert fail(t(mcp_server, a, "view_cart"))["code"] == "INTERNAL_ERROR"
    monkeypatch.setattr(cart, "get_cart", real)
    assert ok(t(mcp_server, b, "view_cart"))["budget"] is not None
    assert ok(t(mcp_server, b, "search_restaurants", limit=1))["applied"]["city"] == "Delhi"
    assert ok(t(mcp_server, a, "search_restaurants", limit=1))["applied"]["city"] == "Pune"


def test_database_sessions_are_always_returned_even_when_tools_fail(mcp_server, shop_user, shop_engine, monkeypatch):
    import app.services.restaurant_service as restaurants

    user = shop_user(city="Bengaluru", diet="nonveg")
    for _ in range(3):
        ok(t(mcp_server, user, "view_cart"))
        fail(t(mcp_server, user, "track_order", order_id=1))
        fail(t(mcp_server, user, "add_to_cart", dish_id="D9999"))
        fail(t(mcp_server, user, "search_restaurants", sort="bad"))
    monkeypatch.setattr(restaurants, "search_restaurants", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    fail(t(mcp_server, user, "search_restaurants"))
    assert shop_engine.pool.checkedout() == 0


# ------------------------------------------------------------------------------------------------ the scope mechanism itself
class _Recorder:
    def __init__(self):
        self.scopes = []

    async def __call__(self, scope, receive, send):
        self.scopes.append(scope)
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})


def run_asgi(app, scope):
    sent = []

    async def go():
        async def send(message):
            sent.append(message)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        await app(scope, receive, send)

    asyncio.run(go())
    return sent


def http_scope(token=None, **extra):
    headers = [] if token is None else [(b"authorization", f"Bearer {token}".encode())]
    return {"type": "http", "method": "POST", "path": "/mcp", "headers": headers, **extra}


def test_the_auth_wrapper_stamps_a_copy_of_the_scope_and_overrides_any_preexisting_value(shop_user, shop_engine):
    from sqlalchemy.orm import sessionmaker

    user = shop_user()
    inner = _Recorder()
    app = BearerAuthApp(inner, lambda: sessionmaker(bind=shop_engine, expire_on_commit=False))
    original = http_scope(token_of(user), **{USER_ID_SCOPE_KEY: 999999})  # a value planted upstream must not survive
    assert run_asgi(app, original)[0]["status"] == 204
    assert inner.scopes[0][USER_ID_SCOPE_KEY] == user.id and inner.scopes[0] is not original
    assert original[USER_ID_SCOPE_KEY] == 999999  # the caller's own dict was not mutated
    second = http_scope(token_of(shop_user()))
    run_asgi(app, second)
    assert inner.scopes[1][USER_ID_SCOPE_KEY] != inner.scopes[0][USER_ID_SCOPE_KEY]


def test_the_auth_wrapper_does_not_call_the_app_for_bad_credentials_or_non_http_scopes(shop_user, shop_engine):
    from sqlalchemy.orm import sessionmaker

    inner = _Recorder()
    app = BearerAuthApp(inner, lambda: sessionmaker(bind=shop_engine, expire_on_commit=False))
    assert run_asgi(app, http_scope(token_for(31337)))[0]["status"] == 401
    assert run_asgi(app, http_scope())[0]["status"] == 401
    assert run_asgi(app, {"type": "websocket", "path": "/mcp", "headers": []})[0] == {"type": "websocket.close", "code": 1008}
    assert inner.scopes == []


class _Ctx:
    def __init__(self, scope):
        self.request_context = type("RC", (), {"request": type("R", (), {"scope": scope})()})()


@pytest.mark.parametrize("scope", [{}, {USER_ID_SCOPE_KEY: None}, {USER_ID_SCOPE_KEY: 0}, {USER_ID_SCOPE_KEY: -3},
                                   {USER_ID_SCOPE_KEY: True}, {USER_ID_SCOPE_KEY: "5"}, {USER_ID_SCOPE_KEY: 5.0}])
def test_tools_fail_closed_when_the_request_carries_no_valid_identity(scope):
    with pytest.raises(McpAuthenticationError):
        authenticated_user_id(_Ctx(scope))


def test_tools_fail_closed_without_any_request_context():
    class NoRequest:
        @property
        def request_context(self):
            raise ValueError("Context is not available outside of a request")

    with pytest.raises(McpAuthenticationError):
        authenticated_user_id(NoRequest())
    assert authenticated_user_id(_Ctx({USER_ID_SCOPE_KEY: 7})) == 7


# ------------------------------------------------------------------------------------------------ added after the negative checks
def test_overlapping_requests_keep_their_own_identity_even_when_one_is_slow(mcp_server, shop_user, monkeypatch):
    """Request A is authenticated, then stalls; request B authenticates meanwhile. A must still act as A.

    Sequential tests cannot see identity kept in shared state (each call sets and reads it back to back); an in-flight overlap can.
    """
    from mcp.server.fastmcp.tools.base import Tool

    original = Tool.run

    async def slow_run(self, *args, **kwargs):
        await asyncio.sleep(0.6)  # time between authentication and the tool actually running (looked up per call, so it takes effect)
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(Tool, "run", slow_run)
    pune, delhi = shop_user(city="Pune", diet="veg"), shop_user(city="Delhi", diet="nonveg")
    seen = {}

    def run(label, user, delay):
        threading.Event().wait(delay)
        applied = ok(t(mcp_server, user, "search_restaurants", limit=1))["applied"]
        seen[label] = (applied["city"], applied["diet"])

    first = threading.Thread(target=run, args=("pune", pune, 0.0))
    second = threading.Thread(target=run, args=("delhi", delhi, 0.25))  # authenticates while the first call is still waiting
    first.start(), second.start()
    first.join(60), second.join(60)
    assert seen == {"pune": ("Pune", "veg"), "delhi": ("Delhi", "nonveg")}


def test_sessions_are_closed_even_if_a_service_leaves_its_transaction_open(mcp_server, shop_user, shop_engine, monkeypatch):
    from sqlalchemy import select as sa_select

    import app.services.order_service as orders
    from app.services.errors import CommerceError

    held = []

    def sloppy(db, user_id, order_id):
        db.execute(sa_select(1))  # opens a transaction and a connection...
        held.append(db)  # ...and the session stays reachable, so only an explicit close can release it
        raise CommerceError("ORDER_NOT_FOUND", "Order not found.", {"order_id": order_id})

    monkeypatch.setattr(orders, "track_order", sloppy)
    user = shop_user(city="Bengaluru", diet="nonveg")
    assert fail(t(mcp_server, user, "track_order", order_id=5))["code"] == "ORDER_NOT_FOUND"
    assert len(held) == 1 and not held[0].in_transaction()
    assert shop_engine.pool.checkedout() == 0
