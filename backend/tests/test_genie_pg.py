"""Phase 6 on REAL PostgreSQL: Genie's approvals under races, with a scripted model.

Skipped (never "passed") unless TEST_DATABASE_URL points at the guarded disposable local database; see pg_support.py. The server is the real
application over real HTTP; callers are threads released together. The checkout service's own races are tested in test_pg_checkout.py; these
show that the chat layer on top adds no way to place an order twice or to mix users up.
"""
import threading

import jwt
import pytest
from sqlalchemy import func, select

from tests.agent_support import ChatClient, FakeLlm, Say, call, new_message_id
from tests.mcp_support import McpServer
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok
from tests.shop_helpers import find_dish

pytestmark = pytest.mark.pg

CALLERS = 6


@pytest.fixture()
def pg_chat_server(pg):
    server = McpServer(pg).start()
    fake = FakeLlm()
    server.app.state.genie.set_llm(fake)

    def policy(rec):
        last = rec.contents[-1]
        if isinstance(last, dict) and last.get("text") == "preview my order please model":
            return call("preview_order")
        return Say("handled")

    fake.policy = policy
    try:
        yield server, fake
    finally:
        server.stop()


def uid(token):
    return int(jwt.decode(token, options={"verify_signature": False})["sub"])


def order_count(pg, user_id):
    from app.models import Order

    with pg() as s:
        return s.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id))


def prepared(server, *, high_value=False, nth=0):
    """A fresh evaluation user with a cart ready: a small one, or one clearly above Rs 2,000."""
    token = server.eval_token(diet="nonveg", city="Bengaluru")
    dish = find_dish(city="Bengaluru", min_price=100 if high_value else None, max_price=None if high_value else 400, nth=nth)
    quantity = -(-2100 // int(dish["price"])) if high_value else 1
    ok(mcp_call(server, token, "add_to_cart", dish_id=dish["id"], quantity=quantity))
    return token, dish


def preview(chat, conversation_id=None):
    r = chat.send("preview my order please model", conversation_id=conversation_id)
    assert r.of("confirmation_required"), r.types
    return r


def run_together(jobs):
    out, barrier = [None] * len(jobs), threading.Barrier(len(jobs))

    def go(i, job):
        barrier.wait(30)
        out[i] = job()

    threads = [threading.Thread(target=go, args=(i, j)) for i, j in enumerate(jobs)]
    [t.start() for t in threads]
    [t.join(120) for t in threads]
    return out


def test_the_whole_flow_works_on_postgresql(pg_chat_server, pg):
    server, _ = pg_chat_server
    token, dish = prepared(server)
    chat = ChatClient(server, token)
    r1 = preview(chat)
    r2 = chat.send("yes", conversation_id=r1.conversation_id)
    order = r2.data("order_placed")["order"]
    assert order["status"] == "PLACED" and order["total"] == r1.data("confirmation_required")["total"] and order_count(pg, uid(token)) == 1


def test_simultaneous_yes_messages_in_one_conversation_place_one_order(pg_chat_server, pg):
    server, _ = pg_chat_server
    token, _ = prepared(server)
    chat = ChatClient(server, token)
    r1 = preview(chat)
    results = run_together([lambda: chat.send("yes", conversation_id=r1.conversation_id) for _ in range(CALLERS)])
    assert order_count(pg, uid(token)) == 1
    assert sum(1 for r in results if r.status_code == 200 and r.of("order_placed")) == 1 and all(r.status_code in (200, 409) for r in results)


def test_the_same_client_message_sent_many_times_at_once_acts_once(pg_chat_server, pg):
    server, _ = pg_chat_server
    token, _ = prepared(server)
    chat = ChatClient(server, token)
    r1 = preview(chat)
    mid = new_message_id()
    results = run_together([lambda: chat.send("yes", conversation_id=r1.conversation_id, client_message_id=mid) for _ in range(CALLERS)])
    assert order_count(pg, uid(token)) == 1
    done = [r for r in results if r.status_code == 200]
    assert done and all(r.of("order_placed") for r in done) and len({json_events(r) for r in done}) == 1  # replays are identical


def json_events(r):
    import json

    return json.dumps(r.events, sort_keys=True)


def test_two_conversations_racing_to_place_the_same_cart_place_one_order(pg_chat_server, pg):
    server, _ = pg_chat_server
    token, _ = prepared(server)
    chat = ChatClient(server, token)
    r1, r2 = preview(chat), preview(chat)  # two conversations, two previews of the identical cart
    assert r1.conversation_id != r2.conversation_id
    results = run_together([lambda: chat.send("yes", conversation_id=r1.conversation_id), lambda: chat.send("yes", conversation_id=r2.conversation_id)])
    assert order_count(pg, uid(token)) == 1 and sum(1 for r in results if r.of("order_placed")) == 1
    loser = next(r for r in results if not r.of("order_placed"))
    assert "cart changed" in loser.text or loser.of("tool_error")


def test_high_value_challenges_racing_across_two_conversations_still_place_one_order(pg_chat_server, pg):
    server, _ = pg_chat_server
    token, _ = prepared(server, high_value=True)
    chat = ChatClient(server, token)
    r1, r2 = preview(chat), preview(chat)
    assert r1.data("confirmation_required")["high_value"] and r2.data("confirmation_required")["high_value"]
    first = run_together([lambda: chat.send("yes", conversation_id=r1.conversation_id), lambda: chat.send("yes", conversation_id=r2.conversation_id)])
    assert all(r.of("high_value_confirmation_required") for r in first) and order_count(pg, uid(token)) == 0  # two challenges, nothing placed
    second = run_together([lambda: chat.send("yes", conversation_id=r1.conversation_id), lambda: chat.send("yes", conversation_id=r2.conversation_id)])
    assert order_count(pg, uid(token)) == 1 and sum(1 for r in second if r.of("order_placed")) == 1


def test_a_high_value_conversation_needs_two_separate_messages_on_postgresql(pg_chat_server, pg):
    server, _ = pg_chat_server
    token, _ = prepared(server, high_value=True)
    chat = ChatClient(server, token)
    r1 = preview(chat)
    r2 = chat.send("yes", conversation_id=r1.conversation_id)
    assert r2.of("high_value_confirmation_required") and order_count(pg, uid(token)) == 0
    r3 = chat.send("yes", conversation_id=r1.conversation_id)
    assert r3.of("order_placed") and order_count(pg, uid(token)) == 1
    again = chat.send("yes", conversation_id=r1.conversation_id)
    assert not again.of("order_placed") and order_count(pg, uid(token)) == 1


def test_many_users_ordering_through_chat_at_once_each_get_exactly_their_own_order(pg_chat_server, pg):
    server, _ = pg_chat_server
    users = [prepared(server, nth=i * 3) for i in range(CALLERS)]
    chats = [ChatClient(server, t) for t, _ in users]
    previews = [preview(c) for c in chats]
    results = run_together([(lambda c=c, p=p: c.send("yes", conversation_id=p.conversation_id)) for c, p in zip(chats, previews)])
    for (token, dish), r in zip(users, results):
        order = r.data("order_placed")["order"]
        assert order_count(pg, uid(token)) == 1 and [i["dish_id"] for i in order["items"]] == [dish["id"]]
    from app.models import Order

    with pg() as s:
        assert s.scalar(select(func.count()).select_from(Order)) == CALLERS


def test_users_cannot_approve_each_others_conversations_under_load(pg_chat_server, pg):
    server, _ = pg_chat_server
    (ta, _), (tb, _) = prepared(server), prepared(server, nth=5)
    a, b = ChatClient(server, ta), ChatClient(server, tb)
    ra, rb = preview(a), preview(b)
    attacks = run_together([lambda: b.send("yes", conversation_id=ra.conversation_id) for _ in range(3)] + [lambda: a.send("yes", conversation_id=rb.conversation_id) for _ in range(3)])
    assert all(r.status_code == 404 for r in attacks) and order_count(pg, uid(ta)) == order_count(pg, uid(tb)) == 0
    assert a.send("yes", conversation_id=ra.conversation_id).of("order_placed") and b.send("yes", conversation_id=rb.conversation_id).of("order_placed")


def test_database_connections_are_all_returned_after_the_chat_load(pg_chat_server, pg_engine):
    server, _ = pg_chat_server
    token, _ = prepared(server)
    chat = ChatClient(server, token)
    r1 = preview(chat)
    run_together([lambda: chat.send("yes", conversation_id=r1.conversation_id) for _ in range(CALLERS)])
    assert pg_engine.pool.checkedout() == 0
