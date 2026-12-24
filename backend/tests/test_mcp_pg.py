"""Phase 5 on REAL PostgreSQL: MCP concurrency, single use, the high-value challenge under races, and isolation between callers.

Skipped (never "passed") unless TEST_DATABASE_URL points at the guarded disposable local database; see pg_support.py. The server is the
real application over real HTTP; the callers are the official MCP client in separate threads released together by a barrier.
The service-level races themselves are tested in test_pg_checkout.py; these tests prove the MCP layer adds none of its own.
"""
import jwt
import pytest
from sqlalchemy import func, select

from app.models import Cart, CartItem, Order, OrderConfirmation
from tests.mcp_support import McpServer, call, fail, ok
from tests.pg_common import run_together
from tests.shop_helpers import find_dish

pytestmark = pytest.mark.pg

CALLERS = 8


@pytest.fixture()
def pg_server(pg):
    server = McpServer(pg).start()
    try:
        yield server
    finally:
        server.stop()


def user_id(token: str) -> int:
    return int(jwt.decode(token, options={"verify_signature": False})["sub"])


def counts(pg, uid):
    with pg() as s:
        return {
            "orders": s.scalar(select(func.count()).select_from(Order).where(Order.user_id == uid)),
            "confirmations": s.scalar(select(func.count()).select_from(OrderConfirmation).where(OrderConfirmation.user_id == uid)),
            "consumed": s.scalar(select(func.count()).select_from(OrderConfirmation).where(
                OrderConfirmation.user_id == uid, OrderConfirmation.consumed_at.is_not(None))),
        }


def outcomes(results):
    """[(code or 'OK', structured)] for run_together results of MCP calls."""
    parsed = []
    for kind, value in results:
        assert kind == "ok", value  # a transport failure or crash is a test failure, not an outcome
        parsed.append(("ERR:" + value.structuredContent["code"] if value.isError else "OK", value.structuredContent))
    return parsed


def big_basket(server, token, *, city="Bengaluru"):
    """Put a clearly high-value basket (> Rs 2,000) in the cart and preview it."""
    dish = find_dish(city=city, min_price=100)
    quantity = -(-2100 // int(dish["price"]))
    ok(call(server, token, "add_to_cart", dish_id=dish["id"], quantity=quantity))
    preview = ok(call(server, token, "preview_order"))
    assert preview["high_value_confirmation_required"] is True
    return preview


def small_preview(server, token, *, nth=0, quantity=1):
    dish = find_dish(city="Bengaluru", max_price=1000, nth=nth)
    ok(call(server, token, "add_to_cart", dish_id=dish["id"], quantity=quantity))
    return dish, ok(call(server, token, "preview_order"))


# ------------------------------------------------------------------------------------------------ basics on PostgreSQL
def test_the_full_flow_works_over_mcp_on_real_postgresql_with_exact_money(pg_server, pg):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    dish, preview = small_preview(pg_server, token, quantity=3)
    order = ok(call(pg_server, token, "place_order", confirmation_id=preview["confirmation_id"]))["order"]
    assert order["total"] == preview["total"] == f"{int(dish['price']) * 3:.2f}"
    with pg() as s:
        row = s.get(Order, order["order_id"])
        assert str(row.total) == order["total"] and row.user_id == user_id(token) and row.status == "PLACED"
    assert ok(call(pg_server, token, "track_order", order_id=order["order_id"]))["status"] == "PLACED"
    assert ok(call(pg_server, token, "cancel_order", order_id=order["order_id"]))["order"]["status"] == "CANCELLED"


# ------------------------------------------------------------------------------------------------ races
def test_concurrent_place_order_calls_with_one_confirmation_create_exactly_one_order(pg_server, pg):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    _, preview = small_preview(pg_server, token)
    results = outcomes(run_together([lambda: call(pg_server, token, "place_order", confirmation_id=preview["confirmation_id"])] * CALLERS))
    kinds = [kind for kind, _ in results]
    assert kinds.count("OK") == 1 and kinds.count("ERR:CONFIRMATION_ALREADY_USED") == CALLERS - 1, kinds
    winner = next(body for kind, body in results if kind == "OK")["order"]["order_id"]
    assert all(body["details"]["order_id"] == winner for kind, body in results if kind != "OK")  # every loser is pointed at the one order
    assert counts(pg, user_id(token)) == {"orders": 1, "confirmations": 1, "consumed": 1}


def test_concurrent_first_confirmations_issue_one_challenge_and_place_nothing(pg_server, pg):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    a = big_basket(pg_server, token)
    results = outcomes(run_together([lambda: call(pg_server, token, "place_order", confirmation_id=a["confirmation_id"])] * CALLERS))
    assert {kind for kind, _ in results} == {"ERR:HIGH_VALUE_CONFIRMATION_REQUIRED"}
    assert len({body["details"]["confirmation_id"] for _, body in results}) == 1  # one challenge, however many callers
    assert counts(pg, user_id(token)) == {"orders": 0, "confirmations": 2, "consumed": 0}  # A and exactly one B, committed


def test_concurrent_second_confirmations_place_exactly_one_order(pg_server, pg):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    a = big_basket(pg_server, token)
    b = fail(call(pg_server, token, "place_order", confirmation_id=a["confirmation_id"]))["details"]["confirmation_id"]
    kinds = [kind for kind, _ in outcomes(run_together([lambda: call(pg_server, token, "place_order", confirmation_id=b)] * CALLERS))]
    assert kinds.count("OK") == 1 and kinds.count("ERR:CONFIRMATION_ALREADY_USED") == CALLERS - 1, kinds
    assert counts(pg, user_id(token)) == {"orders": 1, "confirmations": 2, "consumed": 1}


def test_a_mix_of_first_and_second_confirmations_in_one_burst_places_at_most_one_order(pg_server, pg):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    a = big_basket(pg_server, token)
    b = fail(call(pg_server, token, "place_order", confirmation_id=a["confirmation_id"]))["details"]["confirmation_id"]
    calls = [lambda: call(pg_server, token, "place_order", confirmation_id=a["confirmation_id"])] * 4 + \
            [lambda: call(pg_server, token, "place_order", confirmation_id=b)] * 4
    kinds = [kind for kind, _ in outcomes(run_together(calls))]
    assert kinds.count("OK") == 1, kinds
    assert counts(pg, user_id(token))["orders"] == 1


def test_concurrent_cancellations_cancel_once_and_report_the_rest_as_repeats(pg_server, pg):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    _, preview = small_preview(pg_server, token)
    order_id = ok(call(pg_server, token, "place_order", confirmation_id=preview["confirmation_id"]))["order"]["order_id"]
    results = outcomes(run_together([lambda: call(pg_server, token, "cancel_order", order_id=order_id)] * CALLERS))
    assert {kind for kind, _ in results} == {"OK"}
    assert [body["already_cancelled"] for _, body in results].count(False) == 1
    assert ok(call(pg_server, token, "track_order", order_id=order_id))["status"] == "CANCELLED"


def test_concurrent_adds_by_one_user_accumulate_exactly(pg_server, pg):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    dish = find_dish(city="Bengaluru")
    kinds = [kind for kind, _ in outcomes(run_together([lambda: call(pg_server, token, "add_to_cart", dish_id=dish["id"], quantity=1)] * 10))]
    assert kinds == ["OK"] * 10
    cart = ok(call(pg_server, token, "view_cart"))
    assert [(i["dish_id"], i["quantity"]) for i in cart["items"]] == [(dish["id"], 10)]
    with pg() as s:
        assert s.scalar(select(Cart.version).where(Cart.user_id == user_id(token))) == 11  # created at 1, +1 per real change


# ------------------------------------------------------------------------------------------------ isolation under load
def test_many_users_ordering_at_once_each_get_exactly_their_own_order(pg_server, pg):
    tokens = [pg_server.eval_token(diet="nonveg", city="Bengaluru") for _ in range(CALLERS)]
    dishes = [find_dish(city="Bengaluru", max_price=200, nth=i * 4) for i in range(CALLERS)]  # 8 x Rs 200 = Rs 1,600: never high-value
    previews = []
    for i, token in enumerate(tokens):
        ok(call(pg_server, token, "add_to_cart", dish_id=dishes[i]["id"], quantity=i + 1))
        previews.append(ok(call(pg_server, token, "preview_order")))
    results = outcomes(run_together([
        (lambda t=t, p=p: call(pg_server, t, "place_order", confirmation_id=p["confirmation_id"])) for t, p in zip(tokens, previews)]))
    assert [kind for kind, _ in results] == ["OK"] * CALLERS
    for i, (_, body) in enumerate(results):
        order = body["order"]
        assert [(x["dish_id"], x["quantity"]) for x in order["items"]] == [(dishes[i]["id"], i + 1)]
        assert counts(pg, user_id(tokens[i])) == {"orders": 1, "confirmations": 1, "consumed": 1}
    with pg() as s:
        assert s.scalar(select(func.count()).select_from(Order)) == CALLERS
        assert s.scalar(select(func.count()).select_from(CartItem)) == 0


def test_two_users_hammering_each_others_ids_never_cross_while_their_own_flows_succeed(pg_server, pg):
    a, b = pg_server.eval_token(diet="nonveg", city="Bengaluru"), pg_server.eval_token(diet="nonveg", city="Bengaluru")
    _, a_preview = small_preview(pg_server, a, nth=0)
    _, b_preview = small_preview(pg_server, b, nth=1)
    calls = []
    for _ in range(4):
        calls.append(lambda: ("b_steals_a", call(pg_server, b, "place_order", confirmation_id=a_preview["confirmation_id"])))
        calls.append(lambda: ("a_steals_b", call(pg_server, a, "place_order", confirmation_id=b_preview["confirmation_id"])))
    results = run_together([(lambda f=f: f()) for f in calls])
    for kind, value in results:
        assert kind == "ok"
        label, result = value
        assert fail(result)["code"] == "CONFIRMATION_NOT_FOUND", label
    assert counts(pg, user_id(a))["orders"] == counts(pg, user_id(b))["orders"] == 0
    assert ok(call(pg_server, a, "place_order", confirmation_id=a_preview["confirmation_id"]))["order"]["status"] == "PLACED"
    assert ok(call(pg_server, b, "place_order", confirmation_id=b_preview["confirmation_id"]))["order"]["status"] == "PLACED"


def test_concurrent_callers_with_different_profiles_never_see_each_others_restrictions(pg_server):
    veg = pg_server.eval_token(diet="veg", allergens=["peanuts"], city="Pune")
    nonveg = pg_server.eval_token(diet="nonveg", allergens=[], city="Delhi")
    jobs = [(veg if i % 2 == 0 else nonveg) for i in range(16)]
    results = run_together([(lambda tok=tok: call(pg_server, tok, "search_restaurants", limit=1)) for tok in jobs])
    for (kind, result), tok in zip(results, jobs):
        assert kind == "ok"
        applied = ok(result)["applied"]
        assert (applied["city"], applied["diet"]) == (("Pune", "veg") if tok == veg else ("Delhi", "nonveg"))
        assert ("peanut" in applied["allergens"]) == (tok == veg)


def test_database_connections_are_all_returned_after_a_burst(pg_server, pg_engine):
    token = pg_server.eval_token(diet="nonveg", city="Bengaluru")
    run_together([lambda: call(pg_server, token, "view_cart")] * 12 + [lambda: call(pg_server, token, "track_order", order_id=1)] * 6)
    assert pg_engine.pool.checkedout() == 0
