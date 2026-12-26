"""Phase 8.6: conversations are durable. Scripted model, no Gemini.

A "restart" here is a real second application instance (new process state: empty cache, empty event logs) started on the SAME database, which is exactly
what a restart does. Safety is the point of most of these tests: restrictions the user stated survive, approvals do NOT, and a retried request never
acts twice.
"""
import json
import threading
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.agent.conversation_repo import ConversationRepo, make_title
from app.models import Cart, CartItem, Conversation, ConversationMessage, Order, OrderConfirmation
from tests.agent_support import ChatClient, FakeLlm, Say, call, calls, last_result, new_message_id
from tests.mcp_support import McpServer
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok, token_of
from tests.shop_helpers import find_dish
from tests.test_genie_confirmation import approve, orders
from tests.test_mcp_commerce import snapshot, set_price


@pytest.fixture()
def alice(shop_user):
    return shop_user(city="Bengaluru", diet="nonveg", allergens=["peanut"])


@pytest.fixture()
def bob(shop_user):
    return shop_user(city="Bengaluru", diet="nonveg")


@pytest.fixture()
def dish():
    return find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")


def client(server, user):
    return ChatClient(server, token_of(user))


def restart(old: McpServer, fake_script=()):
    """A second application instance on the same database: nothing carries over in memory."""
    new = McpServer(old.factory).start()
    fake = FakeLlm()
    fake.push(*fake_script)
    new.app.state.genie.set_llm(fake)
    return new, fake


def rows(engine, cid):
    with Session(engine) as s:
        return [(m.seq, m.role, m.kind, m.status, m.text) for m in s.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == cid).order_by(ConversationMessage.seq))]


def get(client_, path):
    return client_.get(path)


# ============================================================================================ persistence
def test_a_conversation_and_its_messages_are_saved_in_order_with_title_and_timestamps(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    genie.push(Say("Hello! What would you like?"), Say("Sure, noted."))
    r1 = a.send("  hi   there, I would like something tasty   ")
    r2 = a.send("anything vegetarian please", conversation_id=r1.conversation_id)
    assert [(s, role, st) for s, role, _, st, _ in rows(shop_engine, r1.conversation_id)] == [(1, "user", "done"), (2, "assistant", "done"), (3, "user", "done"), (4, "assistant", "done")]
    view = a.get(f"/api/chat/conversations/{r1.conversation_id}").json()
    assert [m["text"] for m in view["messages"]] == ["  hi   there, I would like something tasty   ".strip(), "Hello! What would you like?", "anything vegetarian please", "Sure, noted."]
    assert view["title"] == make_title("hi there, I would like something tasty") == "hi there, I would like something tasty"
    listed = a.get("/api/chat/conversations").json()
    assert listed["total"] == 1 and listed["conversations"][0]["conversation_id"] == r1.conversation_id and listed["conversations"][0]["message_count"] == 4
    created, updated = (datetime.fromisoformat(listed["conversations"][0][k]) for k in ("created_at", "updated_at"))
    assert updated >= created and created.tzinfo is not None
    assert r2.status_code == 200


def test_tool_traces_are_saved_for_display_without_internal_metadata(mcp_server, genie, alice):
    a = client(mcp_server, alice)
    genie.push(call("search_restaurants", dish="dessert", limit=2), Say("Here are some desserts."))
    r = a.send("show me a dessert")
    view = a.get(f"/api/chat/conversations/{r.conversation_id}").json()
    tools = view["messages"][1]["tools"]
    assert tools and tools[0]["name"] == "search_restaurants" and tools[0]["status"] == "ok" and tools[0]["arguments"]["dish"] == "dessert"
    blob = json.dumps(view)
    assert "digest" not in blob and "call_id" not in blob and "thought" not in blob and "Bearer" not in blob


def test_a_fresh_cache_restores_the_conversation_and_it_can_be_continued_with_its_context(mcp_server, genie, alice):
    a = client(mcp_server, alice)
    genie.push(call("search_restaurants", dish="dessert", limit=2), Say("I found desserts."))
    r1 = a.send("show me a dessert")
    mcp_server.app.state.genie.store.drop_cache()
    seen = {}
    genie.push(lambda rec: (seen.update(history=json.dumps(rec.contents, default=str)), Say("Continuing."))[1])
    r2 = a.send("which one is cheapest?", conversation_id=r1.conversation_id)
    assert r2.status_code == 200 and "Continuing." in r2.text
    assert "show me a dessert" in seen["history"] and "I found desserts." in seen["history"] and "search found" in seen["history"]  # text AND a compact digest of what the tool returned


def test_the_conversation_survives_a_real_application_restart(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    genie.push(Say("first reply"))
    r1 = a.send("remember this chat")
    new, fake = restart(mcp_server, [Say("second reply")])
    try:
        b = client(new, alice)
        view = b.get(f"/api/chat/conversations/{r1.conversation_id}").json()
        assert [m["text"] for m in view["messages"]] == ["remember this chat", "first reply"]
        r2 = b.send("and continue", conversation_id=r1.conversation_id)
        assert r2.status_code == 200 and "second reply" in r2.text
        assert [m["text"] for m in b.get(f"/api/chat/conversations/{r1.conversation_id}").json()["messages"]][-2:] == ["and continue", "second reply"]
        assert [s for s, *_ in rows(shop_engine, r1.conversation_id)] == [1, 2, 3, 4]
    finally:
        new.stop()


def test_deleting_a_conversation_removes_it_and_its_messages_but_not_the_cart_or_orders(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added."))
    r = a.send(f"add one {dish['name']}")
    placed_order = None
    from tests.test_genie_confirmation import stage  # a second conversation with a real order
    r2 = a.send("checkout", conversation_id=r.conversation_id)
    assert r2.of("confirmation_required")
    assert a.send("", conversation_id=r.conversation_id, approval={"approval_id": r2.approval_id, "decision": "approve"}).of("order_placed")
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=2), Say("Added again."))
    r3 = a.send(f"add two {dish['name']}")
    with Session(shop_engine) as s:
        before = (s.scalar(select(func.count()).select_from(Order)), s.scalar(select(func.count()).select_from(CartItem)))
    assert httpx.delete(f"{mcp_server.base}/api/chat/conversations/{r.conversation_id}", headers=a.headers).status_code == 204
    assert rows(shop_engine, r.conversation_id) == [] and a.get(f"/api/chat/conversations/{r.conversation_id}").status_code == 404
    with Session(shop_engine) as s:
        assert (s.scalar(select(func.count()).select_from(Order)), s.scalar(select(func.count()).select_from(CartItem))) == before and before[0] == 1 and before[1] >= 1
        assert s.scalar(select(func.count()).select_from(Conversation).where(Conversation.id == r3.conversation_id)) == 1  # other conversations are untouched
    del placed_order, stage


# ============================================================================================ authentication and isolation
def test_the_conversation_endpoints_need_authentication(mcp_server, genie, alice):
    a = client(mcp_server, alice)
    genie.push(Say("hi"))
    cid = a.send("hello").conversation_id
    for method, path in (("GET", "/api/chat/conversations"), ("GET", f"/api/chat/conversations/{cid}"), ("DELETE", f"/api/chat/conversations/{cid}")):
        assert httpx.request(method, f"{mcp_server.base}{path}").status_code == 401
        assert httpx.request(method, f"{mcp_server.base}{path}", headers={"Authorization": "Bearer not.a.token"}).status_code == 401


def test_users_cannot_list_read_continue_or_delete_each_others_conversations(mcp_server, genie, alice, bob, shop_engine):
    a, b = client(mcp_server, alice), client(mcp_server, bob)
    genie.push(Say("alice reply"), Say("bob reply"))
    cid = a.send("alice secret plan").conversation_id
    bid = b.send("bob chat").conversation_id
    assert [c["conversation_id"] for c in b.get("/api/chat/conversations").json()["conversations"]] == [bid]
    assert [c["conversation_id"] for c in a.get("/api/chat/conversations").json()["conversations"]] == [cid]
    assert b.get(f"/api/chat/conversations/{cid}").status_code == 404
    unknown = b.get(f"/api/chat/conversations/c_{'x' * 32}")
    assert b.get(f"/api/chat/conversations/{cid}").json() == unknown.json()  # indistinguishable from a made-up id
    assert b.send("let me in", conversation_id=cid).status_code == 404
    assert httpx.delete(f"{mcp_server.base}/api/chat/conversations/{cid}", headers=b.headers).status_code == 404
    assert rows(shop_engine, cid)[0][4] == "alice secret plan" and len(rows(shop_engine, cid)) == 2  # untouched
    # also after a restart, when the cache is empty and the owner check runs against the database
    mcp_server.app.state.genie.store.drop_cache()
    assert b.get(f"/api/chat/conversations/{cid}").status_code == 404 and a.get(f"/api/chat/conversations/{cid}").status_code == 200
    assert "alice secret plan" not in json.dumps(b.get("/api/chat/conversations").json())


def test_the_list_is_ordered_by_recent_activity_and_bounded(mcp_server, genie, alice):
    a = client(mcp_server, alice)
    genie.push(*[Say("ok")] * 5)
    ids = [a.send(f"chat {i}").conversation_id for i in range(3)]
    a.send("bump the first", conversation_id=ids[0])
    listed = a.get("/api/chat/conversations").json()
    assert [c["conversation_id"] for c in listed["conversations"]] == [ids[0], ids[2], ids[1]]
    page = a.get("/api/chat/conversations?limit=2&offset=1").json()
    assert page["total"] == 3 and len(page["conversations"]) == 2 and a.get("/api/chat/conversations?limit=1000").status_code == 422


# ============================================================================================ restrictions survive a restart; the profile stays authoritative
def test_a_stated_allergy_survives_a_restart_and_still_blocks_cart_additions(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    dairy = find_dish(city="Bengaluru", veg_type="nonveg", has_allergen="dairy", no_allergen="peanut")
    genie.push(Say("Noted."))
    r1 = a.send("I am allergic to dairy")
    new, fake = restart(mcp_server, [call("add_to_cart", dish_id=dairy["id"], quantity=1), Say("I could not add that.")])
    try:
        b = client(new, alice)
        r2 = b.send(f"add {dairy['name']} please", conversation_id=r1.conversation_id)  # Phase 10.5.3: named (nothing was shown, so "that dish" is ambiguous)
        err = [e["data"]["error"]["code"] for e in r2.of("tool_error")]
        assert err == ["SESSION_ALLERGEN_CONFLICT"] and snapshot(shop_engine, alice.id)["items"] == []
    finally:
        new.stop()


def test_a_stated_diet_and_budget_survive_a_restart(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    genie.push(Say("ok"))
    r1 = a.send("I only want vegetarian food and my budget is 300 in total")
    new, fake = restart(mcp_server, [call("search_restaurants", dish="rice", limit=2), Say("Here.")])
    try:
        b = client(new, alice)
        view = b.get(f"/api/chat/conversations/{r1.conversation_id}").json()
        assert view["explicit_budget_inr"] == "300.00"
        r2 = b.send("show rice", conversation_id=r1.conversation_id)
        args = r2.data("tool_started")["arguments"]
        assert args["diet"] == "veg" and args["max_dish_price"] == 300.0  # the restored restrictions are applied to the model's call
    finally:
        new.stop()


def test_the_stored_profile_stays_authoritative_in_a_restored_conversation(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    peanut = find_dish(city="Bengaluru", has_allergen="peanut", veg_type="nonveg")
    genie.push(Say("hello"))
    r1 = a.send("hi")
    mcp_server.app.state.genie.store.drop_cache()
    genie.push(call("add_to_cart", dish_id=peanut["id"], quantity=1), Say("Could not add."))
    r2 = a.send("add the peanut dish", conversation_id=r1.conversation_id)
    assert r2.of("tool_error") or r2.of("tool_completed")
    assert snapshot(shop_engine, alice.id)["items"] == []  # the profile's peanut allergy was re-read and enforced, whatever the saved chat says


# ============================================================================================ approvals never survive a restart
def test_a_restored_conversation_cannot_place_an_order_from_an_old_preview_or_a_yes(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added."))
    r1 = a.send(f"add one {dish['name']}")
    r2 = a.send("checkout", conversation_id=r1.conversation_id)
    assert r2.of("confirmation_required")
    new, fake = restart(mcp_server)
    try:
        b = client(new, alice)
        view = b.get(f"/api/chat/conversations/{r1.conversation_id}").json()
        assert view["pending"] is None and view["approval_state"] == "APPROVAL_INVALIDATED" and "no longer valid" in view["restore_notice"]
        assert any("Reply" in m["text"] and m["role"] == "assistant" for m in view["messages"])  # the old preview text is still VISIBLE history ...
        for attempt in (lambda: b.send("yes", conversation_id=r1.conversation_id), lambda: b.send("", conversation_id=r1.conversation_id, approval={"approval_id": r2.approval_id, "decision": "approve"})):
            res = attempt()
            assert not res.of("order_placed")
        assert orders(shop_engine, alice) == 0 and fake.requests == []  # ... but cannot authorise anything, and the model was never even asked
    finally:
        new.stop()


def test_a_high_value_order_needs_fresh_confirmations_after_a_restart(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    set_price(shop_engine, dish["id"], "2500.00")
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added."))
    r1 = a.send(f"add one {dish['name']}")
    p1 = a.send("checkout", conversation_id=r1.conversation_id)
    first = a.send("", conversation_id=r1.conversation_id, approval={"approval_id": p1.approval_id, "decision": "approve"})
    challenge = first.data("high_value_confirmation_required")["approval_id"]
    assert orders(shop_engine, alice) == 0
    new, _ = restart(mcp_server)
    try:
        b = client(new, alice)
        stale = b.send("", conversation_id=r1.conversation_id, approval={"approval_id": challenge, "decision": "approve"})  # the second-step id from before the restart
        assert not stale.of("order_placed") and orders(shop_engine, alice) == 0
        f1 = b.send("checkout", conversation_id=r1.conversation_id)
        assert f1.of("confirmation_required") and f1.data("confirmation_required")["high_value"] is True
        step1 = b.send("", conversation_id=r1.conversation_id, approval={"approval_id": f1.approval_id, "decision": "approve"})
        assert step1.of("high_value_confirmation_required") and orders(shop_engine, alice) == 0  # still needs the second, distinct approval
        step2 = b.send("", conversation_id=r1.conversation_id, approval={"approval_id": step1.data("high_value_confirmation_required")["approval_id"], "decision": "approve"})
        assert step2.of("order_placed") and orders(shop_engine, alice) == 1
    finally:
        new.stop()


def test_a_stale_or_expired_confirmation_stays_rejected_by_the_service_after_a_restart(mcp_server, alice, dish, shop_engine):
    token = token_of(alice)
    ok(mcp_call(mcp_server, token, "add_to_cart", dish_id=dish["id"], quantity=1))
    pre = ok(mcp_call(mcp_server, token, "preview_order"))
    with Session(shop_engine) as s, s.begin():
        row = s.get(OrderConfirmation, __import__("uuid").UUID(pre["confirmation_id"]))
        row.created_at, row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=30), datetime.now(timezone.utc) - timedelta(minutes=20)
    new, _ = restart(mcp_server)
    try:
        res = mcp_call(new, token, "place_order", confirmation_id=pre["confirmation_id"])
        assert res.isError and res.structuredContent["code"] == "CONFIRMATION_EXPIRED" and orders(shop_engine, alice) == 0
    finally:
        new.stop()


# ============================================================================================ replay and interrupted turns
def test_a_duplicate_client_message_id_never_repeats_a_cart_change_even_after_a_restart(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    cmid = new_message_id()
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added one."))
    r1 = a.send("add a dish", client_message_id=cmid)
    assert snapshot(shop_engine, alice.id)["items"] == [(dish["id"], 1)]
    new, fake = restart(mcp_server)
    try:
        b = client(new, alice)
        again = b.send("add a dish", conversation_id=r1.conversation_id, client_message_id=cmid)  # the browser retries after the restart
        assert again.status_code == 200 and "Added one." in again.text and again.done["status"] == "completed"
        assert snapshot(shop_engine, alice.id)["items"] == [(dish["id"], 1)] and fake.requests == []  # replayed from saved history: no tool, no model
        first_again = b.send("add a dish", client_message_id=cmid)  # even as a "new conversation" request: the first message finds its conversation
        assert first_again.conversation_id == r1.conversation_id and snapshot(shop_engine, alice.id)["items"] == [(dish["id"], 1)]
    finally:
        new.stop()


def test_a_retry_after_the_order_was_committed_does_not_create_a_second_order(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added."))
    r1 = a.send(f"add one {dish['name']}")
    p = a.send("checkout", conversation_id=r1.conversation_id)
    cmid = new_message_id()
    placed = a.send("", conversation_id=r1.conversation_id, client_message_id=cmid, approval={"approval_id": p.approval_id, "decision": "approve"})
    assert placed.of("order_placed") and orders(shop_engine, alice) == 1
    new, _ = restart(mcp_server)  # the browser never saw the response, the server restarted, the browser retries the SAME approval request
    try:
        retry = client(new, alice).send("", conversation_id=r1.conversation_id, client_message_id=cmid, approval={"approval_id": p.approval_id, "decision": "approve"})
        assert not retry.of("order_placed") and orders(shop_engine, alice) == 1 and "Your order is placed" in retry.text  # the saved reply, not a second order
    finally:
        new.stop()


def test_a_turn_that_was_running_when_the_process_died_is_reported_interrupted_and_never_resumed(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    genie.push(Say("hello"))
    cid = a.send("hi").conversation_id
    repo = ConversationRepo(lambda: sessionmaker(bind=shop_engine, expire_on_commit=False))
    cmid = new_message_id()
    repo.begin_turn(cid, turn_number=2, turn_id="t2", client_message_id=cmid, text="add a dish", kind="message", restrictions={}, context={})  # ... then the process "died"
    new, fake = restart(mcp_server)
    try:
        r = client(new, alice).send("add a dish", conversation_id=cid, client_message_id=cmid)
        assert r.of("error")[0]["data"]["error"]["code"] == "TURN_INTERRUPTED" and r.done["status"] == "failed"
        assert fake.requests == [] and snapshot(shop_engine, alice.id)["items"] == [] and orders(shop_engine, alice) == 0  # nothing was re-executed
        assert [m[3] for m in rows(shop_engine, cid)] == ["done", "done", "interrupted"]
        view = client(new, alice).get(f"/api/chat/conversations/{cid}").json()
        assert view["messages"][-1]["status"] == "interrupted"
    finally:
        new.stop()


def test_restoring_a_conversation_never_re_executes_its_historical_tool_calls(mcp_server, genie, alice, dish, shop_engine):
    a = client(mcp_server, alice)
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added."))
    r1 = a.send(f"add one {dish['name']}")
    new, fake = restart(mcp_server, [Say("Anything else?")])
    try:
        b = client(new, alice)
        b.get(f"/api/chat/conversations/{r1.conversation_id}")
        res = b.send("thanks", conversation_id=r1.conversation_id)
        assert not res.of("tool_started") and snapshot(shop_engine, alice.id)["items"] == [(dish["id"], 1)]  # still exactly one, not two
    finally:
        new.stop()


def test_two_simultaneous_turns_cannot_corrupt_the_history(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    genie.push(Say("first"))
    cid = a.send("start").conversation_id
    release = threading.Event()
    async def slow(rec):  # an awaitable step: the event loop stays free, the turn stays in flight
        while not release.is_set():
            await __import__("asyncio").sleep(0.05)
        return Say("slow reply")

    genie.push(slow, Say("never used"))
    out = {}
    t = threading.Thread(target=lambda: out.update(slow=a.send("slow one", conversation_id=cid)))
    t.start()
    for _ in range(100):
        if any(r[4] == "slow one" for r in rows(shop_engine, cid)):
            break
        threading.Event().wait(0.05)
    busy = a.send("overlapping", conversation_id=cid)
    release.set()
    t.join(30)
    assert busy.status_code == 409 and out["slow"].status_code == 200
    got = rows(shop_engine, cid)
    assert [r[0] for r in got] == [1, 2, 3, 4] and [r[1] for r in got] == ["user", "assistant", "user", "assistant"] and "overlapping" not in [r[4] for r in got]


def test_the_model_context_after_a_restore_stays_bounded_while_the_visible_history_is_complete(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    rt = mcp_server.app.state.genie
    genie.push(*[Say(f"reply {i}") for i in range(30)])
    cid = a.send("message 0").conversation_id
    for i in range(1, 30):
        a.send(f"message {i}", conversation_id=cid)
    rt.store.drop_cache()
    seen = {}
    genie.push(lambda rec: (seen.update(n=len(rec.contents)), Say("ok"))[1])
    a.send("one more", conversation_id=cid)
    assert seen["n"] <= rt.settings.max_history_messages + 2  # bounded by the same limit as a live conversation
    assert len(a.get(f"/api/chat/conversations/{cid}").json()["messages"]) == 62  # nothing user-visible was dropped (30 + 1 turns, two rows each)


def test_a_failed_save_rolls_back_and_leaves_no_partial_rows(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    genie.push(Say("hello"))
    cid = a.send("hi", client_message_id="dup_client_id_1").conversation_id
    repo = ConversationRepo(lambda: sessionmaker(bind=shop_engine, expire_on_commit=False))
    before = rows(shop_engine, cid)
    with pytest.raises(IntegrityError):
        repo.begin_turn(cid, turn_number=9, turn_id="t9", client_message_id="dup_client_id_1", text="again", kind="message", restrictions={"session_allergens": {"soy"}}, context={})
    assert rows(shop_engine, cid) == before
    with Session(shop_engine) as s:
        conv = s.get(Conversation, cid)
        assert conv.turn_counter == 1 and conv.session_allergens == []  # the half-applied state changes rolled back with it


def test_nothing_secret_is_ever_stored_in_conversation_rows(mcp_server, genie, alice, shop_engine):
    a = client(mcp_server, alice)
    genie.push(call("search_restaurants", dish="dessert", limit=1), Say("ok"))
    a.send("a dessert please")
    token = alice.headers["Authorization"].split(" ", 1)[1]
    with Session(shop_engine) as s:
        blob = json.dumps([(c.title, c.context, c.session_allergens) for c in s.scalars(select(Conversation))], default=str)
        blob += json.dumps([(m.text, m.tool_trace) for m in s.scalars(select(ConversationMessage))], default=str)
    assert token not in blob and "Bearer" not in blob and "confirmation_id" not in blob and "ap_" not in blob


# ============================================================================================ migration (SQLite; PostgreSQL is in test_conversation_pg.py)
def test_the_migration_upgrades_an_existing_0002_database_without_touching_its_data(tmp_path):
    from sqlalchemy import inspect, text

    from app.models import User
    from tests.conftest import make_test_engine, migrate

    url = f"sqlite:///{(tmp_path / 'old.db').as_posix()}"
    migrate(url, "0002")
    engine = make_test_engine(url)
    assert "conversations" not in inspect(engine).get_table_names()
    with Session(engine) as s, s.begin():
        s.add(User(email="old@example.com", password_hash="x", is_eval=False, city="Pune", diet="veg", allergens=["soy"], delivery_address="1 Old Rd"))
    with engine.connect() as c:
        before = {t: c.execute(text(f"select * from {t}")).fetchall() for t in ("users", "carts", "orders", "restaurants", "dishes")}
    engine.dispose()
    migrate(url)  # head
    engine = make_test_engine(url)
    with engine.connect() as c:
        assert c.execute(text("select version_num from alembic_version")).scalar() == "0003"
        after = {t: c.execute(text(f"select * from {t}")).fetchall() for t in before}
    assert after == before and len(before["users"]) == 1
    names = set(inspect(engine).get_table_names())
    assert {"conversations", "conversation_messages"} <= names
    uniques = {u["name"] for u in inspect(engine).get_unique_constraints("conversation_messages")}
    assert {"uq_conversation_messages_seq", "uq_conversation_messages_client_id"} <= uniques
    checks = {c["name"] for c in inspect(engine).get_check_constraints("conversation_messages")}
    assert {"ck_conversation_messages_role", "ck_conversation_messages_status", "ck_conversation_messages_seq"} <= checks
    assert "ix_conversations_user_updated" in {i["name"] for i in inspect(engine).get_indexes("conversations")}
    migrate(url, "0002") if False else None


def test_the_database_enforces_ownership_ordering_uniqueness_and_cascades(shop_engine, shop_user):
    u1, u2 = shop_user(), shop_user()
    with Session(shop_engine) as s, s.begin():
        s.add(Conversation(id="c_one", user_id=u1.id, title="t", session_allergens=[], context={}))
        s.add(ConversationMessage(conversation_id="c_one", seq=1, role="user", text="a", turn_id="t1", client_message_id="cm_one_1"))
    for bad in (dict(seq=1, role="user", client_message_id="x_other_1"), dict(seq=2, role="user", client_message_id="cm_one_1"), dict(seq=0, role="user"),
                dict(seq=3, role="system"), dict(seq=4, role="user", status="weird"), dict(seq=5, role="user", kind="other")):
        with pytest.raises(IntegrityError):
            with Session(shop_engine) as s, s.begin():
                s.add(ConversationMessage(conversation_id="c_one", text="b", turn_id="t2", **bad))
    with pytest.raises(IntegrityError):  # a conversation must belong to a real user
        with Session(shop_engine) as s, s.begin():
            s.add(Conversation(id="c_ghost", user_id=987654, title="t", session_allergens=[], context={}))
    repo = ConversationRepo(lambda: sessionmaker(bind=shop_engine, expire_on_commit=False))
    assert repo.load(u2.id, "c_one") is None and repo.load(u1.id, "c_one") is not None  # ownership is part of every read
    assert repo.delete(u2.id, "c_one") is False and repo.delete(u1.id, "c_one") is True
    with Session(shop_engine) as s:
        assert s.scalar(select(func.count()).select_from(ConversationMessage)) == 0
