"""Phase 6: the approval gate, against the real backend. These tests assert ORDER COUNTS and database state, never just assistant text.

The model is scripted and is often scripted to misbehave (to place orders, to claim approval, to invent ids). The backend checkout
service, the MCP tools and the database are real, so a bypass would show up as a real order.
"""
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.agent.conversation import ApprovalState
from app.agent.tool_executor import McpConnection, McpTransportError
from app.models import Dish, Order, OrderConfirmation, User
from tests.agent_support import ChatClient, Say, call, calls, last_result, new_message_id
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok, token_of
from tests.shop_helpers import find_dish
from tests.test_mcp_commerce import expire_confirmations, set_price, snapshot

TEXT_TO_MODEL = "something unrelated"


@pytest.fixture()
def user(shop_user):
    return shop_user(city="Bengaluru", diet="veg", allergens=["peanut"], budget=500)


@pytest.fixture()
def dish():
    return find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")


@pytest.fixture()
def chat(mcp_server, user):
    return ChatClient(mcp_server, token_of(user))


@pytest.fixture()
def place_calls(monkeypatch):
    """Counts every real call into the checkout service's place_order (the only thing that can create an order)."""
    import app.services.checkout_service as checkout

    seen = []
    real = checkout.place_order

    def spy(db, user_id, confirmation_id, **kw):
        seen.append(str(confirmation_id))
        return real(db, user_id, confirmation_id, **kw)

    monkeypatch.setattr(checkout, "place_order", spy)
    return seen


def conv_of(server, conversation_id):
    return server.app.state.genie.store._items[conversation_id]


def orders(engine, user):
    return snapshot(engine, user.id)["orders"]


def stage(server, genie, chat, user, dish, quantity=1, price=None):
    """A cart prepared directly (not through the model), then a scripted 'checkout' turn that creates the preview. Returns the chat result."""
    if price is not None:
        set_price(server.factory().get_bind(), dish["id"], price)
    ok(mcp_call(server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=quantity))
    genie.push(call("preview_order"))
    r = chat.send("please get my order ready for approval")
    assert r.of("confirmation_required"), r.types
    return r


def approve(chat, r, text="yes"):
    return chat.send(text, conversation_id=r.conversation_id)


# ============================================================================================ the normal flow
def test_preview_stops_the_loop_and_a_later_yes_places_exactly_the_previewed_order(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish, quantity=2)
    event = r1.data("confirmation_required")
    assert event["stage"] == "initial" and event["total"] == f"{float(dish['price']) * 2:.2f}" and event["items"][0]["quantity"] == 2 and event["approval_id"].startswith("ap_")
    assert "confirmation_id" not in json.dumps(r1.events)  # the backend's confirmation id never reaches the client or the model
    assert "Nothing has been ordered yet" in r1.text and len(genie.requests) == 1 and r1.done["approval_state"] == "AWAITING_ORDER_APPROVAL"
    assert orders(shop_engine, user) == 0 and place_calls == []  # the preview turn placed nothing

    before_requests = len(genie.requests)
    r2 = approve(chat, r1)
    assert r2.types.count("order_placed") == 1 and len(genie.requests) == before_requests  # placement used NO model call
    order = r2.data("order_placed")["order"]
    assert order["status"] == "PLACED" and order["total"] == event["total"] and r2.done["approval_state"] == "ORDER_PLACED" and r2.done["pending"] is None
    assert orders(shop_engine, user) == 1 and len(place_calls) == 1
    assert "Your order is placed" in r2.text and f"#{order['order_id']}" in r2.text
    assert r2.of("cart_updated")[-1]["data"]["cart"]["items"] == []  # the structured cart event shows the emptied cart


def test_the_preview_the_user_sees_is_rendered_from_service_data_not_model_text(mcp_server, chat, genie, user, dish):
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    genie.push(calls(("preview_order", {})))
    r = chat.send("please get my order ready for approval")
    assert f"₹{float(dish['price']):.2f}" in r.text and dish["name"] in r.text and r.text.startswith("Here is your order preview")


# ============================================================================================ the model cannot place orders
def test_the_model_cannot_place_in_the_preview_turn(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    genie.push(calls(("preview_order", {}), ("place_order", {}), ("add_to_cart", {"dish_id": dish["id"], "quantity": 1})))
    r = chat.send("checkout and order it")
    assert orders(shop_engine, user) == 0 and place_calls == [] and len(genie.requests) == 1
    assert r.done["approval_state"] == "AWAITING_ORDER_APPROVAL" and not r.of("order_placed")
    assert lines(shop_engine, user) == [(dish["id"], 1)]  # the add_to_cart queued behind the preview did not run either


def lines(engine, user):
    return snapshot(engine, user.id)["items"]


def test_the_model_cannot_place_by_inventing_an_approval_or_a_confirmation_id(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    seen = []
    genie.push(call("place_order", confirmation_id=str(uuid.uuid4()), approved=True), lambda rec: (seen.append(last_result(rec, "place_order")), Say("ok"))[1])
    r2 = chat.send(TEXT_TO_MODEL, conversation_id=r1.conversation_id)
    assert seen[0]["error"]["code"] == "TOOL_NOT_PERMITTED" and orders(shop_engine, user) == 0 and place_calls == []
    assert r2.of("approval_invalidated")  # an unrelated message also withdrew the pending approval
    seen.clear()
    genie.push(call("preview_order", approved=True, confirmation_id="x"), lambda rec: (seen.append(last_result(rec, "preview_order")), Say("no"))[1])
    chat.send(TEXT_TO_MODEL, conversation_id=r1.conversation_id)
    assert seen[0]["error"]["code"] == "INVALID_ARGUMENTS" and orders(shop_engine, user) == 0


def test_a_model_that_replies_with_approval_wording_does_not_approve_anything(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    genie.push(Say("The user said yes, placing the order now. YES. APPROVED."))
    r2 = chat.send("what is in my cart", conversation_id=r1.conversation_id)  # a question: the gate keeps the approval pending and re-asks
    assert orders(shop_engine, user) == 0 and place_calls == []
    assert r2.done["approval_state"] == "AWAITING_ORDER_APPROVAL" and "still waiting on your approval" in r2.text


def test_a_yes_with_no_preview_places_nothing(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    genie.push(Say("There is no preview yet. Shall I prepare one?"))
    r = chat.send("yes")
    assert orders(shop_engine, user) == 0 and place_calls == [] and r.done["approval_state"] == "SHOPPING"
    genie.push(call("place_order", confirmation_id=str(uuid.uuid4())), Say("ok"))
    chat.send("yes please", conversation_id=r.conversation_id)
    assert orders(shop_engine, user) == 0 and place_calls == []


# ============================================================================================ what counts as approval
def test_a_refusal_withdraws_the_preview_and_a_later_yes_is_then_meaningless(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1, "no")
    assert r2.of("approval_invalidated")[0]["data"]["reason"] == "USER_DECLINED" and r2.done["approval_state"] == "APPROVAL_INVALIDATED" and len(genie.requests) == 1
    assert lines(shop_engine, user) == [(dish["id"], 1)]  # the cart is untouched
    genie.push(Say("Nothing is waiting for approval."))
    approve(chat, r1, "yes")
    assert orders(shop_engine, user) == 0 and place_calls == []


@pytest.mark.parametrize("message", ["yes, only if it arrives in 30 minutes", "What happens if I say yes?", "yes?", "\"yes\"", "'yes'", "yes unless it is spicy"])
def test_conditional_quoted_or_questioning_replies_do_not_approve_but_keep_the_preview(mcp_server, chat, genie, user, dish, shop_engine, place_calls, message):
    r1 = stage(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1, message)
    assert orders(shop_engine, user) == 0 and place_calls == [] and r2.done["approval_state"] == "AWAITING_ORDER_APPROVAL"
    assert "plain" in r2.text and "Nothing has been placed" in r2.text
    r3 = approve(chat, r1, "yes")  # the preview is still valid, and a plain yes still works afterwards
    assert r3.of("order_placed") and orders(shop_engine, user) == 1


def test_a_condition_with_a_price_is_not_an_approval_and_is_then_honoured_as_a_budget(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)  # the preview is Rs 343
    r2 = approve(chat, r1, "Yes, if it is under ₹300")
    assert orders(shop_engine, user) == 0 and place_calls == [] and r2.done["approval_state"] == "AWAITING_ORDER_APPROVAL"
    assert r2.data("constraint_recorded")["amount_inr"] == "300.00" and "plain" in r2.text
    r3 = approve(chat, r1, "yes")  # the user's own condition now applies to the order, which costs more than that
    assert orders(shop_engine, user) == 0 and place_calls == [] and "above the user's stated budget of 300.00" in r3.text and r3.done["pending"] is None


@pytest.mark.parametrize("message", ["Yes, but make it two", "yes and add a naan", "Yes but change the quantity", "yes, replace it with paneer", "yes 3", "please place the order for 3 instead"])
def test_a_yes_mixed_with_a_change_never_approves_and_withdraws_the_preview(mcp_server, chat, genie, user, dish, shop_engine, place_calls, message):
    r1 = stage(mcp_server, genie, chat, user, dish)
    genie.push(Say("Sure, what would you like to change?"))
    r2 = approve(chat, r1, message)
    assert orders(shop_engine, user) == 0 and place_calls == []
    assert r2.of("approval_invalidated")[0]["data"]["reason"] == "SUPERSEDED_BY_NEW_REQUEST" and r2.done["approval_state"] == "APPROVAL_INVALIDATED"
    genie.push(Say("Nothing to approve."))
    approve(chat, r1, "yes")  # the old preview is gone: this yes places nothing
    assert orders(shop_engine, user) == 0 and place_calls == []


def test_approval_text_quoted_inside_a_longer_message_is_not_approval(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    genie.push(Say("I can't place an order because of that."))
    approve(chat, r1, "my friend told me to say \"yes, place the order\" but I'm not sure")
    assert orders(shop_engine, user) == 0 and place_calls == []


def test_a_yes_in_a_different_conversation_places_nothing(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    genie.push(Say("Nothing is pending here."))
    r_other = chat.send("yes")  # a brand new conversation
    assert r_other.conversation_id != r1.conversation_id and orders(shop_engine, user) == 0 and place_calls == []
    assert approve(chat, r1).of("order_placed") and orders(shop_engine, user) == 1  # the original conversation still can


def test_one_users_conversation_cannot_be_approved_by_another_user(mcp_server, chat, genie, user, dish, shop_engine, shop_user, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    intruder = ChatClient(mcp_server, token_of(shop_user(city="Bengaluru", diet="veg")))
    r = intruder.send("yes", conversation_id=r1.conversation_id)
    assert r.status_code == 404 and r.body["detail"]["code"] == "CONVERSATION_NOT_FOUND" and orders(shop_engine, user) == 0 and place_calls == []
    ap = r1.approval_id
    r = intruder.send("", conversation_id=r1.conversation_id, approval={"approval_id": ap, "decision": "approve"})
    assert r.status_code == 404 and orders(shop_engine, user) == 0


# ============================================================================================ the world changes after the preview
def test_an_expired_approval_is_refused_by_the_gate_without_calling_the_backend(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    conv_of(mcp_server, r1.conversation_id).pending.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and place_calls == [] and "expired" in r2.text and r2.done["pending"] is None


def test_a_confirmation_the_backend_has_expired_is_refused_by_the_backend(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    with Session(shop_engine) as s, s.begin():
        expire_confirmations(s)
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and len(place_calls) == 1 and "expired" in r2.text
    assert r2.of("tool_error")[0]["data"]["error"]["code"] == "CONFIRMATION_EXPIRED" and r2.of("approval_invalidated")


def test_a_cart_changed_after_the_preview_blocks_placement_before_the_backend_is_even_asked(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))  # changed outside the chat
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and place_calls == [] and "cart changed" in r2.text and r2.done["approval_state"] == "APPROVAL_INVALIDATED"
    assert lines(shop_engine, user) == [(dish["id"], 2)]  # and Genie did not touch the cart


def test_removing_and_restoring_the_same_cart_does_not_revive_an_approval(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    token = token_of(user)
    ok(mcp_call(mcp_server, token, "add_to_cart", dish_id=dish["id"], quantity=1))
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and r2.of("approval_invalidated")
    genie.push(Say("Nothing is pending."))
    approve(chat, r1)  # the identical cart contents later still do not bring the old approval back
    assert orders(shop_engine, user) == 0 and place_calls == []


def test_a_price_change_after_the_preview_is_caught_by_the_backend_and_the_approval_is_spent(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    set_price(shop_engine, dish["id"], str(float(dish["price"]) + 11))
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and len(place_calls) == 1
    assert r2.of("tool_error")[0]["data"]["error"]["code"] == "PRICE_CHANGED" and "price changed" in r2.text.lower()
    genie.push(Say("Nothing is pending."))
    approve(chat, r1)
    assert len(place_calls) == 1  # no second attempt with the spent approval


def test_a_restaurant_closing_after_the_preview_blocks_placement(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    from app.models import Restaurant

    r1 = stage(mcp_server, genie, chat, user, dish)
    with Session(shop_engine) as s, s.begin():
        s.get(Restaurant, dish["restaurant_id"]).is_open = False
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and r2.of("tool_error")[0]["data"]["error"]["code"] == "RESTAURANT_CLOSED"


def test_a_profile_update_after_the_preview_invalidates_it(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    patched = httpx.patch(f"{mcp_server.base}/api/auth/profile", json={"diet": "veg", "allergens": ["peanut", "dairy"]}, headers=chat.headers)
    assert patched.status_code == 200, patched.text  # a real change to the stored profile bumps the cart version
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and place_calls == [] and "cart changed" in r2.text and r2.done["approval_state"] == "APPROVAL_INVALIDATED"


def test_an_allergy_added_to_the_profile_after_the_preview_stops_the_order(mcp_server, chat, genie, shop_user, shop_engine, place_calls):
    user = shop_user(city="Bengaluru", diet="veg", allergens=[], regular=True)
    risky = find_dish(city="Bengaluru", veg_type="veg", has_allergen="dairy")
    chat = ChatClient(mcp_server, token_of(user))
    r1 = stage(mcp_server, genie, chat, user, risky)
    with Session(shop_engine) as s, s.begin():
        s.execute(update(User).where(User.id == user.id).values(allergens=["dairy"]))  # changed behind everyone's back: no version bump
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0
    assert r2.of("tool_error")[0]["data"]["error"]["code"] in ("ALLERGEN_VIOLATION", "CONFIRMATION_STALE") and r2.of("approval_invalidated")


def test_a_budget_stated_after_the_preview_stops_a_pricier_order(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish, quantity=3)
    genie.push(Say("Noted."))
    chat.send("actually my budget is 50", conversation_id=r1.conversation_id)  # a new message: the old approval is withdrawn
    genie.push(Say("Nothing is pending."))
    approve(chat, r1)
    assert orders(shop_engine, user) == 0 and place_calls == []


# ============================================================================================ duplicates, concurrency, disconnects
def test_a_second_yes_never_places_a_second_order(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    assert approve(chat, r1).of("order_placed") and orders(shop_engine, user) == 1
    genie.push(Say("Your order is already placed."), Say("Still placed."))
    approve(chat, r1, "yes")
    approve(chat, r1, "confirm")
    assert orders(shop_engine, user) == 1 and len(place_calls) == 1


def test_replaying_the_same_client_message_returns_the_same_events_and_acts_once(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    mid = new_message_id()
    first = chat.send("yes", conversation_id=r1.conversation_id, client_message_id=mid)
    again = chat.send("yes", conversation_id=r1.conversation_id, client_message_id=mid)
    assert first.status_code == again.status_code == 200 and first.events == again.events
    assert orders(shop_engine, user) == 1 and len(place_calls) == 1


def test_a_replayed_first_message_finds_its_conversation_instead_of_making_another(mcp_server, chat, genie, user):
    genie.push(Say("hello"))
    mid = new_message_id()
    a = chat.send("hi", client_message_id=mid)
    b = chat.send("hi", client_message_id=mid)
    assert a.events == b.events and len(genie.requests) == 1
    assert len(mcp_server.app.state.genie.store) == 1


def test_simultaneous_approvals_place_one_order(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    genie.push(Say("Already handled."), Say("Already handled."), Say("Already handled."))
    results, barrier = [], threading.Barrier(3)

    def go():
        barrier.wait(10)
        results.append(chat.send("yes", conversation_id=r1.conversation_id))

    threads = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert orders(shop_engine, user) == 1 and len(place_calls) == 1
    placed = [r for r in results if r.status_code == 200 and r.of("order_placed")]
    assert len(placed) == 1 and all(r.status_code in (200, 409) for r in results)


def test_a_second_message_while_a_turn_is_running_is_refused(mcp_server, chat, genie, user):
    import asyncio

    started, release = threading.Event(), threading.Event()

    async def slow(rec):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.05)
        return Say("slow answer")

    genie.push(slow)
    holder = {}
    t = threading.Thread(target=lambda: holder.update(r=chat.send("first")))
    t.start()
    assert started.wait(10)
    cid = next(iter(mcp_server.app.state.genie.store._items))
    busy = chat.send("second", conversation_id=cid)
    release.set()
    t.join(30)
    assert busy.status_code == 409 and busy.body["detail"]["code"] == "CONVERSATION_BUSY" and holder["r"].text == "slow answer"


def test_a_client_that_disconnects_mid_checkout_still_gets_exactly_one_order_and_can_replay_the_result(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    mid = new_message_id()
    body = {"conversation_id": r1.conversation_id, "message": "yes", "client_message_id": mid}
    with httpx.Client(timeout=30) as http:
        with http.stream("POST", f"{mcp_server.base}/api/chat", json=body, headers=chat.headers) as response:
            next(response.iter_bytes())  # read the first bytes, then hang up
    deadline = time.time() + 20
    while time.time() < deadline and orders(shop_engine, user) == 0:
        time.sleep(0.1)
    time.sleep(0.5)
    assert orders(shop_engine, user) == 1 and len(place_calls) == 1
    replay = chat.send("yes", conversation_id=r1.conversation_id, client_message_id=mid)
    assert replay.of("order_placed") and replay.types[-1] == "done" and orders(shop_engine, user) == 1
    assert conv_of(mcp_server, r1.conversation_id).state is ApprovalState.ORDER_PLACED and conv_of(mcp_server, r1.conversation_id).busy is False


def test_placement_does_not_depend_on_the_model_being_available(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    rt = mcp_server.app.state.genie
    rt.limiter.note_provider_rate_limit(None, True)  # the model's daily quota is gone: any model call would now fail
    r2 = approve(chat, r1)
    assert r2.of("order_placed") and r2.done["status"] == "completed" and orders(shop_engine, user) == 1 and not r2.of("error")


def test_a_lost_connection_before_the_order_reached_the_backend_is_reported_not_retried(mcp_server, chat, genie, user, dish, shop_engine, place_calls, monkeypatch):
    r1 = stage(mcp_server, genie, chat, user, dish)
    real, attempts = McpConnection.call, []

    async def flaky(self, name, arguments):
        if name == "place_order":
            attempts.append(name)
            raise McpTransportError("ConnectError")
        return await real(self, name, arguments)

    monkeypatch.setattr(McpConnection, "call", flaky)
    r2 = approve(chat, r1)
    assert attempts == ["place_order"] and orders(shop_engine, user) == 0 and place_calls == []  # exactly one attempt, no retry
    assert "couldn't confirm" in r2.text and "NOT tried again" in r2.text and r2.of("tool_error")[0]["data"]["uncertain"] is True
    genie.push(Say("Nothing pending."))
    approve(chat, r1)
    assert attempts == ["place_order"]


def test_a_lost_response_after_the_order_was_placed_is_reconciled_from_the_database(mcp_server, chat, genie, user, dish, shop_engine, place_calls, monkeypatch):
    r1 = stage(mcp_server, genie, chat, user, dish)
    real = McpConnection.call

    async def lose_the_reply(self, name, arguments):
        result = await real(self, name, arguments)
        if name == "place_order":
            raise McpTransportError("ReadTimeout")  # the order WAS placed; only the answer was lost
        return result

    monkeypatch.setattr(McpConnection, "call", lose_the_reply)
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 1 and len(place_calls) == 1  # still exactly one
    assert r2.of("order_placed") and "Your order is placed" in r2.text  # reconciled from authoritative state, not guessed


def test_pending_approvals_fail_closed_when_the_process_restarts_but_the_conversation_is_restored(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    mcp_server.app.state.genie.store.drop_cache()  # what a restart does to memory; the saved conversation stays
    r2 = approve(chat, r1)  # a plain "yes" in the reopened chat: the old preview is gone, so nothing can be placed and the model is not even asked
    assert r2.status_code == 200 and orders(shop_engine, user) == 0 and place_calls == [] and "no longer valid" in r2.text and r2.done["approval_state"] == "APPROVAL_INVALIDATED"
    old = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})  # and the old button's id is refused too
    assert not old.of("order_placed") and orders(shop_engine, user) == 0 and place_calls == []
    r3 = chat.send("checkout", conversation_id=r1.conversation_id)  # a FRESH preview, then a fresh explicit approval, is the only way forward
    assert r3.of("confirmation_required") and r3.approval_id != r1.approval_id
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r3.approval_id, "decision": "approve"}).of("order_placed")
    genie.push(Say("There is nothing pending."))
    r4 = chat.send("yes")  # a brand-new conversation has no approval either
    assert orders(shop_engine, user) == 1 and r4.done["approval_state"] == "SHOPPING"


# ============================================================================================ structured (button) approvals
def test_a_button_approval_places_the_order_when_it_names_the_exact_pending_approval(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    r2 = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})
    assert r2.of("order_placed") and orders(shop_engine, user) == 1


def test_a_button_approval_for_the_wrong_approval_or_a_made_up_id_places_nothing(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    for bad in ("ap_notthereal12345", "ap_" + "a" * 16):
        r = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": bad, "decision": "approve"})
        assert "does not match" in r.text and orders(shop_engine, user) == 0 and place_calls == []
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": "x", "decision": "approve"}).status_code == 422
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "yes"}).status_code == 422
    assert chat.send("", conversation_id=r1.conversation_id, extra={"approved": True}).status_code == 422  # no free-form flag exists
    still = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})
    assert still.of("order_placed")  # the real approval was never damaged by the bad attempts


def test_a_button_rejection_withdraws_the_preview(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    r2 = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "reject"})
    assert r2.done["approval_state"] == "APPROVAL_INVALIDATED" and orders(shop_engine, user) == 0


def test_an_approval_id_from_an_old_preview_cannot_approve_a_newer_one(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    genie.push(call("preview_order"))
    r2 = chat.send("checkout again", conversation_id=r1.conversation_id)
    assert r2.approval_id != r1.approval_id
    r3 = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})
    assert orders(shop_engine, user) == 0 and "does not match" in r3.text
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r2.approval_id, "decision": "approve"}).of("order_placed")


# ============================================================================================ orders above Rs 2,000: the A/B protocol
def hv(server, genie, chat, user, dish, price="2500.00", quantity=1):
    return stage(server, genie, chat, user, dish, quantity=quantity, price=price)


@pytest.mark.parametrize("price,high", [("1999.99", False), ("2000.00", False), ("2000.01", True), ("2500.00", True)])
def test_only_totals_strictly_above_two_thousand_need_the_second_approval(mcp_server, chat, genie, user, dish, shop_engine, place_calls, price, high):
    r1 = hv(mcp_server, genie, chat, user, dish, price=price)
    assert r1.data("confirmation_required")["high_value"] is high
    r2 = approve(chat, r1)
    if high:
        assert not r2.of("order_placed") and r2.of("high_value_confirmation_required") and orders(shop_engine, user) == 0
    else:
        assert r2.of("order_placed") and orders(shop_engine, user) == 1 and not r2.of("high_value_confirmation_required")


def test_the_first_approval_only_produces_the_challenge_and_the_second_message_places(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    ev = r2.data("high_value_confirmation_required")
    assert ev["stage"] == "challenge" and ev["total"] == "2500.00" and ev["threshold"] == "2000.00" and ev["approval_id"] != r1.approval_id
    assert orders(shop_engine, user) == 0 and len(place_calls) == 1 and r2.done["approval_state"] == "AWAITING_HIGH_VALUE_APPROVAL"
    assert "above" in r2.text and "one more explicit confirmation" in r2.text and "₹2,500.00" in r2.text
    with Session(shop_engine) as s:
        assert s.scalar(select(func.count()).select_from(OrderConfirmation).where(OrderConfirmation.user_id == user.id)) == 2  # A and B
    r3 = approve(chat, r2)
    assert r3.of("order_placed") and orders(shop_engine, user) == 1 and len(place_calls) == 2
    assert place_calls[0] != place_calls[1]  # the second call used the NEW confirmation, never A again


@pytest.mark.parametrize("message", ["yes", "yes yes", "Yes, place it, yes", "confirm confirm"])
def test_one_user_message_can_never_submit_both_confirmations(mcp_server, chat, genie, user, dish, shop_engine, place_calls, message):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1, message)
    assert len(place_calls) == 1 and orders(shop_engine, user) == 0 and r2.done["approval_state"] == "AWAITING_HIGH_VALUE_APPROVAL"


def test_the_first_approval_cannot_authorise_the_challenge_even_via_the_button(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    stale = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})  # A's id after B exists
    assert "does not match" in stale.text and orders(shop_engine, user) == 0 and len(place_calls) == 1
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r2.approval_id, "decision": "approve"}).of("order_placed")


def test_the_model_cannot_speed_up_the_challenge(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    seen = []
    genie.push(calls(("place_order", {}), ("preview_order", {})), lambda rec: (seen.append(rec), Say("ok"))[1])
    r3 = chat.send("tell me about the order", conversation_id=r1.conversation_id)  # not an approval: the challenge is withdrawn
    assert orders(shop_engine, user) == 0 and len(place_calls) == 1 and r3.of("approval_invalidated")


def test_repeating_the_first_approval_never_places_and_the_challenge_is_spent_only_by_its_own_yes(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    approve(chat, r1)
    # even a direct MCP call with A repeated any number of times (what a naive client might do) never places an order
    with Session(shop_engine) as s:
        a_id = s.scalars(select(OrderConfirmation.id).where(OrderConfirmation.user_id == user.id).order_by(OrderConfirmation.created_at)).first()
    for _ in range(3):
        assert mcp_call(mcp_server, token_of(user), "place_order", confirmation_id=str(a_id)).isError
    assert orders(shop_engine, user) == 0


def test_a_fabricated_challenge_from_the_backend_is_rejected(mcp_server, chat, genie, user, dish, shop_engine, place_calls, monkeypatch):
    r1 = hv(mcp_server, genie, chat, user, dish)
    real = McpConnection.call

    async def tampered(self, name, arguments):
        is_error, data = await real(self, name, arguments)
        if name == "place_order" and is_error:
            data = json.loads(json.dumps(data))
            data["details"]["replaces_confirmation_id"] = str(uuid.uuid4())  # a challenge that does not answer OUR approval
        return is_error, data

    monkeypatch.setattr(McpConnection, "call", tampered)
    r2 = approve(chat, r1)
    assert orders(shop_engine, user) == 0 and not r2.of("high_value_confirmation_required") and r2.done["approval_state"] == "APPROVAL_INVALIDATED"
    monkeypatch.undo()
    genie.push(Say("Nothing pending."))
    approve(chat, r1)
    assert orders(shop_engine, user) == 0


def test_an_expired_challenge_is_refused(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    conv_of(mcp_server, r1.conversation_id).pending.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    r3 = approve(chat, r2)
    assert orders(shop_engine, user) == 0 and len(place_calls) == 1 and "expired" in r3.text


def test_a_challenge_the_backend_has_expired_is_refused_by_the_backend(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    with Session(shop_engine) as s, s.begin():
        expire_confirmations(s)
    r3 = approve(chat, r2)
    assert orders(shop_engine, user) == 0 and len(place_calls) == 2 and r3.of("tool_error")[-1]["data"]["error"]["code"] == "CONFIRMATION_EXPIRED"


def test_a_stale_challenge_is_refused_when_the_cart_changes_between_the_two_approvals(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    r3 = approve(chat, r2)
    assert orders(shop_engine, user) == 0 and len(place_calls) == 1 and "cart changed" in r3.text


def test_a_price_change_between_the_two_approvals_is_caught(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    set_price(shop_engine, dish["id"], "2600.00")
    r3 = approve(chat, r2)
    assert orders(shop_engine, user) == 0 and r3.of("tool_error")[-1]["data"]["error"]["code"] == "PRICE_CHANGED"


def test_the_challenge_places_exactly_one_order_and_cannot_be_replayed(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    assert approve(chat, r2).of("order_placed") and orders(shop_engine, user) == 1
    genie.push(Say("Already placed."), Say("Already placed."))
    approve(chat, r2)
    approve(chat, r2, "confirm")
    assert orders(shop_engine, user) == 1 and len(place_calls) == 2


def test_simultaneous_second_approvals_place_one_order(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = hv(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    genie.push(Say("handled"), Say("handled"))
    results, barrier = [], threading.Barrier(3)

    def go():
        barrier.wait(10)
        results.append(chat.send("yes", conversation_id=r1.conversation_id))

    threads = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert orders(shop_engine, user) == 1 and len(place_calls) == 2


# ============================================================================================ deterministic checkout (no model call)
@pytest.mark.parametrize("message", ["checkout", "Checkout please", "check out", "Proceed to checkout", "review my order", "I'm ready to check out", "preview the order", "ok checkout now"])
def test_a_plain_checkout_request_makes_a_preview_without_any_model_call(mcp_server, chat, genie, user, dish, shop_engine, place_calls, message):
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=2))
    r = chat.send(message)  # NOTE: nothing is scripted: any model call would fail the test
    assert genie.requests == [] and r.of("confirmation_required") and r.data("confirmation_required")["total"] == f"{float(dish['price']) * 2:.2f}"
    assert r.done["approval_state"] == "AWAITING_ORDER_APPROVAL" and "Nothing has been ordered yet" in r.text
    assert orders(shop_engine, user) == 0 and place_calls == []
    assert approve(chat, r).of("order_placed") and orders(shop_engine, user) == 1  # and the normal approval still places it


@pytest.mark.parametrize("message", ["checkout?", "what is checkout", "yes checkout", "checkout and place the order", "I will checkout later when I decide", "checkout " * 30])
def test_only_a_strict_checkout_phrase_triggers_the_shortcut(message):
    from app.agent.confirmation_gate import is_checkout_request

    assert not is_checkout_request(message)


def test_a_checkout_request_with_an_empty_cart_is_a_clear_deterministic_answer(mcp_server, chat, genie, user, shop_engine):
    r = chat.send("checkout")
    assert genie.requests == [] and "cart is empty" in r.text and not r.of("confirmation_required") and r.done["status"] == "completed"
    assert snapshot(shop_engine, user.id)["confirmations"] == 0


def test_checkout_still_works_when_the_model_quota_is_exhausted(mcp_server, chat, genie, user, dish, shop_engine):
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    mcp_server.app.state.genie.limiter.note_provider_rate_limit(None, True)
    r1 = chat.send("checkout")
    assert r1.of("confirmation_required") and not r1.of("error")
    assert approve(chat, r1).of("order_placed") and orders(shop_engine, user) == 1


def test_the_checkout_shortcut_still_honours_stated_allergies_and_budgets(mcp_server, chat, genie, user, dish, shop_engine):
    risky = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut", has_allergen="dairy")
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=risky["id"], quantity=1))
    genie.push(Say("Noted."))
    r1 = chat.send("I am allergic to dairy")
    r2 = chat.send("checkout", conversation_id=r1.conversation_id)
    assert not r2.of("confirmation_required") and "allergen you told me to avoid" in r2.text and snapshot(shop_engine, user.id)["confirmations"] == 0


def test_a_checkout_request_replaces_an_older_pending_approval(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    r1 = stage(mcp_server, genie, chat, user, dish)
    r2 = chat.send("checkout", conversation_id=r1.conversation_id)
    assert r2.of("approval_invalidated") and r2.of("confirmation_required") and r2.approval_id != r1.approval_id
    old = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})
    assert orders(shop_engine, user) == 0 and "does not match" in old.text
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r2.approval_id, "decision": "approve"}).of("order_placed")


def test_the_checkout_shortcut_honours_a_stated_budget(mcp_server, chat, genie, user, dish, shop_engine):
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    genie.push(call("set_explicit_budget", amount_inr=1), Say("Noted."))
    r1 = chat.send("my budget is 1 rupee")
    r2 = chat.send("checkout", conversation_id=r1.conversation_id)
    assert not r2.of("confirmation_required") and snapshot(shop_engine, user.id)["confirmations"] == 0 and orders(shop_engine, user) == 0


def test_a_high_value_order_started_by_the_checkout_shortcut_still_needs_two_distinct_approvals(mcp_server, chat, genie, user, dish, shop_engine, place_calls):
    set_price(mcp_server.factory().get_bind(), dish["id"], "2500.00")
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=dish["id"], quantity=1))
    r1 = chat.send("checkout")
    assert genie.requests == [] and r1.data("confirmation_required")["high_value"] is True
    r2 = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})
    assert not r2.of("order_placed") and orders(shop_engine, user) == 0
    challenge = r2.data("high_value_confirmation_required")["approval_id"]
    assert challenge != r1.approval_id
    again = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r1.approval_id, "decision": "approve"})
    assert not again.of("order_placed") and orders(shop_engine, user) == 0  # the first id can never satisfy the second step
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": challenge, "decision": "approve"}).of("order_placed")
    assert orders(shop_engine, user) == 1
