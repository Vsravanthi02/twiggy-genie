"""Phase 6: users and conversations never leak into each other; conversation lifecycle limits; request validation; Genie being unavailable."""
import json
import threading

import httpx
import pytest
from sqlalchemy.orm import Session

from app.models import Order
from tests.agent_support import ChatClient, Say, call, last_result, new_message_id
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok, token_of
from tests.shop_helpers import find_dish
from tests.test_genie_confirmation import approve, conv_of, orders, stage
from tests.test_mcp_commerce import snapshot


@pytest.fixture()
def alice(shop_user):
    return shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])


@pytest.fixture()
def bob(shop_user):
    return shop_user(city="Bengaluru", diet="nonveg")


@pytest.fixture()
def dish():
    return find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")


def client(server, user):
    return ChatClient(server, token_of(user))


# ============================================================================================ data isolation
def test_two_users_have_independent_histories_that_never_reach_each_others_model_calls(mcp_server, genie, alice, bob):
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    genie.push(Say("a1"), Say("b1"), Say("a2"), Say("b2"))
    ra = a.send("my secret nickname is Zorblax")
    rb = b.send("hello there")
    a.send("second message from alice", conversation_id=ra.conversation_id)
    b.send("second message from bob", conversation_id=rb.conversation_id)
    for rec in genie.requests:
        text = json.dumps(rec.contents, default=str)
        if "bob" in text or "hello there" in text:
            assert "Zorblax" not in text and "alice" not in text
        if "Zorblax" in text:
            assert "hello there" not in text and "second message from bob" not in text


def test_someone_elses_conversation_id_is_exactly_as_unknown_as_a_made_up_one(mcp_server, genie, alice, bob):
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    genie.push(Say("hi"))
    cid = a.send("hello").conversation_id
    theirs = b.send("hi", conversation_id=cid)
    unknown = b.send("hi", conversation_id="c_" + "x" * 32)
    assert theirs.status_code == unknown.status_code == 404 and theirs.body == unknown.body
    assert theirs.body["detail"]["code"] == "CONVERSATION_NOT_FOUND"
    for method, path in (("GET", f"/api/chat/conversations/{cid}"), ("DELETE", f"/api/chat/conversations/{cid}")):
        r = httpx.request(method, f"{mcp_server.base}{path}", headers=b.headers)
        assert r.status_code == 404 and r.json() == theirs.body
    assert a.get(f"/api/chat/conversations/{cid}").status_code == 200  # alice's conversation is intact after bob's attempts


def test_the_conversation_view_shows_only_the_callers_own_transcript_and_no_confirmation_ids(mcp_server, genie, alice, dish):
    a = client(mcp_server, alice)
    r1 = stage(mcp_server, genie, a, alice, dish)
    view = a.get(f"/api/chat/conversations/{r1.conversation_id}").json()
    assert view["approval_state"] == "AWAITING_ORDER_APPROVAL" and view["pending"]["approval_id"] == r1.approval_id and view["pending"]["stage"] == "initial"
    assert [m["role"] for m in view["messages"]] == ["user", "assistant"] and view["messages"][0]["text"] == "please get my order ready for approval"
    assert "confirmation_id" not in json.dumps(view) and view["session_allergens"] == []


def test_carts_are_isolated_between_users_in_chat(mcp_server, genie, alice, bob, dish, shop_engine):
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=3), Say("added"))
    a.send(f"add three {dish['name']}")
    seen = {}
    genie.push(call("view_cart"), lambda rec: (seen.update(r=last_result(rec, "view_cart")), Say("empty"))[1])
    r = b.send("what is in my cart")
    assert seen["r"]["result"]["items"] == [] and r.of("cart_updated")[-1]["data"]["cart"]["item_count"] == 0
    assert snapshot(shop_engine, alice.id)["items"] == [(dish["id"], 3)]


def test_orders_are_isolated_between_users_in_chat(mcp_server, genie, alice, bob, dish, shop_engine):
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    r1 = stage(mcp_server, genie, a, alice, dish)
    order_id = approve(a, r1).data("order_placed")["order"]["order_id"]
    seen = {}
    genie.push(call("track_order", order_id=order_id), lambda rec: (seen.update(t=last_result(rec, "track_order")), Say("not found"))[1])
    b.send("track my order")
    assert seen["t"]["error"]["code"] == "ORDER_NOT_FOUND"
    genie.push(call("cancel_order", order_id=order_id), lambda rec: (seen.update(c=last_result(rec, "cancel_order")), Say("no"))[1])
    b.send(f"cancel order {order_id}")  # the number is typed by the user, so only the backend's ownership check stops it
    assert seen["c"]["error"]["code"] == "ORDER_NOT_FOUND"
    with Session(shop_engine) as s:
        assert s.get(Order, order_id).status == "PLACED"
    genie.push(call("list_my_orders"), lambda rec: (seen.update(l=last_result(rec, "list_my_orders")), Say("none"))[1])
    b.send("list my orders")
    assert seen["l"]["result"]["orders"] == []


def test_two_conversations_of_one_user_cannot_both_place_the_same_cart(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    r1 = stage(mcp_server, genie, a, alice, dish)  # conversation 1 previews the cart
    genie.push(call("preview_order"))
    r2 = a.send("please get my order ready for approval")  # conversation 2 previews the very same cart
    assert r2.conversation_id != r1.conversation_id
    assert approve(a, r1).of("order_placed") and orders(shop_engine, alice) == 1
    r3 = approve(a, r2)  # the cart it approved no longer exists
    assert not r3.of("order_placed") and orders(shop_engine, alice) == 1 and "cart changed" in r3.text


def test_the_same_client_message_id_is_scoped_to_its_conversation_and_user(mcp_server, genie, alice, bob):
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    mid = new_message_id()
    genie.push(Say("alice's answer"), Say("bob's answer"))
    ra = a.send("hi", client_message_id=mid)
    rb = b.send("hi", client_message_id=mid)  # same id, different user: a separate conversation, not a replay of alice's
    assert ra.text == "alice's answer" and rb.text == "bob's answer" and ra.conversation_id != rb.conversation_id


def test_concurrent_turns_from_different_users_do_not_mix(mcp_server, genie, alice, bob, dish, shop_engine):
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    chicken = find_dish(city="Bengaluru", veg_type="nonveg")
    def policy(rec):
        text = json.dumps(rec.contents, default=str)
        who = "alice" if "alice" in text else "bob"
        if isinstance(rec.contents[-1], dict) and "responses" in rec.contents[-1]:
            return Say("done: " + who)
        return call("add_to_cart", dish_id=dish["id"], quantity=1) if who == "alice" else call("add_to_cart", dish_id=chicken["id"], quantity=2)

    genie.policy = policy
    results = {}
    barrier = threading.Barrier(2)

    def go(name, c, text):
        barrier.wait(10)
        results[name] = c.send(text)

    ts = [threading.Thread(target=go, args=("alice", a, f"alice here: add one {dish['name']}")), threading.Thread(target=go, args=("bob", b, f"bob here: add two {chicken['name']}"))]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert results["alice"].status_code == results["bob"].status_code == 200
    assert snapshot(shop_engine, alice.id)["items"] == [(dish["id"], 1)] and snapshot(shop_engine, bob.id)["items"] == [(chicken["id"], 2)]


# ============================================================================================ lifecycle limits
def test_an_idle_conversation_leaves_the_cache_after_its_time_to_live_but_is_restored_from_saved_history(mcp_server, genie, alice):
    # Phase 8.6: the TTL only bounds the in-memory cache. The conversation is saved, so its owner can still reopen and continue it.
    a = client(mcp_server, alice)
    genie.push(Say("hi"))
    cid = a.send("hello").conversation_id
    conv_of(mcp_server, cid).last_used -= 3 * 3600
    mcp_server.app.state.genie.store.sweep()
    assert cid not in mcp_server.app.state.genie.store._items  # evicted from memory ...
    genie.push(Say("I am still here."))
    r = a.send("still there?", conversation_id=cid)
    assert r.status_code == 200 and "still here" in r.text and a.get(f"/api/chat/conversations/{cid}").status_code == 200  # ... and restored on demand


def test_cache_caps_evict_from_memory_only_and_the_stored_cap_is_the_retention_limit(mcp_server, genie, alice, bob):
    # Phase 8.6: the per-user and global caps now bound the in-memory CACHE; an evicted conversation is saved and restores on its next use.
    store = mcp_server.app.state.genie.store
    store.max_per_user, store.max_total = 2, 3
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    genie.push(*[Say("ok")] * 12)
    ids = [a.send("hi").conversation_id for _ in range(3)]  # the third evicts alice's own oldest idle conversation from the cache
    assert ids[0] not in store._items
    assert a.send("again", conversation_id=ids[0]).status_code == 200  # ... but it is restored, not lost
    b.send("hello")
    assert b.send("one more", conversation_id=None).status_code == 200  # the global cap evicts another idle conversation from the cache instead of refusing
    assert len(store) <= 3
    # retention: only the newest N saved conversations per user are kept
    store.stored_cap = 2
    store.max_per_user, store.max_total = 50, 500
    newest = [a.send("hi").conversation_id for _ in range(3)]
    listed = httpx.get(f"{mcp_server.base}/api/chat/conversations", headers=a.headers).json()
    assert listed["total"] == 2 and [c["conversation_id"] for c in listed["conversations"]] == newest[::-1][:2]
    assert a.get(f"/api/chat/conversations/{ids[1]}").status_code == 404  # an older one fell off the retention limit
    assert b.get(f"/api/chat/conversations/{newest[0]}").status_code == 404


def test_deleting_a_conversation_forgets_it_and_its_pending_approval_but_not_the_cart(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    r1 = stage(mcp_server, genie, a, alice, dish)
    assert httpx.delete(f"{mcp_server.base}/api/chat/conversations/{r1.conversation_id}", headers=a.headers).status_code == 204
    assert approve(a, r1).status_code == 404 and orders(shop_engine, alice) == 0
    assert snapshot(shop_engine, alice.id)["items"] == [(dish["id"], 1)]


def test_history_is_bounded_and_stays_structurally_valid(mcp_server, genie, alice):
    import dataclasses

    rt = mcp_server.app.state.genie
    rt.settings = dataclasses.replace(rt.settings, max_history_messages=6)
    a = client(mcp_server, alice)
    genie.push(*[Say(f"answer {i}") for i in range(12)])
    cid = None
    for i in range(12):
        cid = a.send(f"message {i}", conversation_id=cid).conversation_id
    last = genie.requests[-1].contents
    assert len(last) <= 7 and last[0]["role"] == "user" and last[-1] == {"role": "user", "text": "message 11"}


# ============================================================================================ request validation and access
@pytest.mark.parametrize("body", [
    {"message": "", "client_message_id": "m_12345678"}, {"message": "   ", "client_message_id": "m_12345678"}, {"client_message_id": "m_12345678"},
    {"message": "hi"}, {"message": "hi", "client_message_id": "short"}, {"message": "hi", "client_message_id": "has spaces here!"},
    {"message": "hi", "client_message_id": "m_12345678", "user_id": 1}, {"message": "hi", "client_message_id": "m_12345678", "approved": True},
    {"message": "hi", "client_message_id": "m_12345678", "confirmation_id": "x"}, {"message": "hi\x00", "client_message_id": "m_12345678"},
    {"message": "hi", "client_message_id": "m_12345678", "conversation_id": ""}, {"message": 5, "client_message_id": "m_12345678"},
    {"message": "x" * 20001, "client_message_id": "m_12345678"},
])
def test_malformed_chat_requests_are_rejected_with_422(mcp_server, genie, alice, body):
    r = httpx.post(f"{mcp_server.base}/api/chat", json=body, headers=client(mcp_server, alice).headers)
    assert r.status_code == 422 and genie.requests == []


def test_a_message_over_the_configured_limit_is_refused_before_any_model_call(mcp_server, genie, alice):
    r = client(mcp_server, alice).send("x" * 4001)
    assert r.status_code == 422 and r.body["detail"]["code"] == "MESSAGE_TOO_LONG" and genie.requests == []
    genie.push(Say("fine"))
    assert client(mcp_server, alice).send("x" * 4000).status_code == 200


def test_chat_requires_a_valid_bearer_token(mcp_server, genie, alice):
    body = {"message": "hi", "client_message_id": "m_12345678"}
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic abc"}):
        assert httpx.post(f"{mcp_server.base}/api/chat", json=body, headers=headers).status_code == 401
    assert httpx.get(f"{mcp_server.base}/api/chat/status").status_code == 401
    assert httpx.get(f"{mcp_server.base}/api/chat/conversations/c_x").status_code == 401
    assert genie.requests == []


def test_a_users_token_is_the_only_identity_chat_acts_as(mcp_server, genie, alice, bob, dish, shop_engine):
    a = client(mcp_server, alice)
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1, user_id=bob.id), lambda rec: Say("rejected"))
    a.send("add for bob")
    assert snapshot(shop_engine, bob.id)["cart"] is None and snapshot(shop_engine, alice.id)["cart"] is None  # the extra argument was rejected outright


def test_genie_unavailable_does_not_affect_the_rest_of_the_application(mcp_server, alice):
    rt = mcp_server.app.state.genie
    rt.set_llm(None)  # no injected model and (in tests) no API key
    a = client(mcp_server, alice)
    r = a.send("hello")
    assert r.status_code == 503 and r.body["detail"]["code"] == "GENIE_UNAVAILABLE" and "still works" in r.body["detail"]["message"]
    assert a.get("/api/chat/status").json() == {"available": False, "reason": "no_api_key", "model": "gemini-3.5-flash-lite"}
    assert httpx.get(f"{mcp_server.base}/health").json() == {"status": "ok"}
    assert httpx.get(f"{mcp_server.base}/api/restaurants", headers=a.headers).status_code == 200
    assert not mcp_call(mcp_server, token_of(alice), "view_cart").isError  # MCP and REST work without a key


def test_a_disabled_or_misconfigured_genie_only_disables_chat(monkeypatch, shop_engine):
    from sqlalchemy.orm import sessionmaker

    from tests.mcp_support import McpServer

    for env, reason in (({"GENIE_ENABLED": "false", "GEMINI_API_KEY": "k" * 20}, "disabled"), ({"GENIE_REQUESTS_PER_MINUTE": "0"}, "invalid_configuration")):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        server = McpServer(sessionmaker(bind=shop_engine, expire_on_commit=False)).start()  # the app still starts
        try:
            token = server.eval_token()
            status = httpx.get(f"{server.base}/api/chat/status", headers={"Authorization": f"Bearer {token}"}).json()
            assert status["available"] is False and status["reason"] == reason and "k" * 20 not in json.dumps(status)
            assert httpx.get(f"{server.base}/health").status_code == 200
        finally:
            server.stop()
        monkeypatch.undo()


def test_the_status_endpoint_never_reveals_the_key(mcp_server, genie, alice):
    status = client(mcp_server, alice).get("/api/chat/status")
    assert status.json() == {"available": True, "reason": None, "model": "fake-model"} and "key" not in status.text.lower()
