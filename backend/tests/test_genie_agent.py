"""Phase 6: Genie's behaviour end to end with a SCRIPTED model (no Gemini).

The application, the MCP tools, the services and the database are all real: the scripted model only decides which tools to PROPOSE and
what to say. Assertions look at actual database state and at the events a client receives, not only at assistant text.
"""
import asyncio
import dataclasses
import json

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.errors import ProviderTimeout, QuotaExhausted
from app.models import Order
from tests.agent_support import ChatClient, Say, call, calls, last_result
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok, token_of
from tests.shop_helpers import data, find_dish
from tests.test_mcp_commerce import snapshot


@pytest.fixture()
def veg_user(shop_user):
    return shop_user(city="Bengaluru", diet="veg", allergens=["peanut"], budget=500)


@pytest.fixture()
def chat(mcp_server, veg_user):
    return ChatClient(mcp_server, token_of(veg_user))


@pytest.fixture()
def veg_dishes():
    first = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")
    same = [d for d in data()[1] if d["restaurant_id"] == first["restaurant_id"] and d["veg_type"] == "veg" and "peanut" not in d["allergens"]]
    return same


def add_direct(server, user, dish_id, quantity=1):
    return ok(mcp_call(server, token_of(user), "add_to_cart", dish_id=dish_id, quantity=quantity))


def result_of(rec, name):
    return last_result(rec, name)


def lines(engine, user):
    return snapshot(engine, user.id)["items"]


def set_settings(server, **changes):
    rt = server.app.state.genie
    rt.settings = dataclasses.replace(rt.settings, **changes)


# ============================================================================================ basics
def test_a_simple_reply_needs_no_tools(chat, genie):
    genie.push(Say("Hi! I can help you find food. What are you in the mood for?"))
    r = chat.send("hello")
    assert r.status_code == 200 and r.types[0] == "conversation_started" and r.types[-1] == "done"
    assert r.text.startswith("Hi!") and not r.of("tool_started") and r.done["status"] == "completed"
    assert genie.requests[0].tool_names and "place_order" not in genie.requests[0].tool_names


def test_the_model_is_given_the_internal_tools_but_never_place_order(chat, genie):
    genie.push(Say("ok"))
    chat.send("hello")
    names = set(genie.requests[0].tool_names)
    assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "track_order", "cancel_order", "set_item_quantity",
            "remove_item", "replace_item", "clear_cart", "list_my_orders", "set_explicit_budget", "add_session_allergy"} <= names
    assert "place_order" not in names and "Twiggy Genie" in genie.requests[0].system_instruction


def test_search_runs_a_real_mcp_tool_and_the_model_sees_the_real_result(chat, genie):
    seen = {}

    def answer(rec):
        seen["result"] = result_of(rec, "search_restaurants")
        return Say("Here are some options.")

    genie.push(call("search_restaurants", limit=3), answer)
    r = chat.send("find vegetarian food")
    assert r.types[:5] == ["conversation_started", "constraint_recorded", "tool_started", "tool_completed", "assistant_delta"]  # "vegetarian" in the message records an explicit diet
    started = r.data("tool_started")
    assert started["name"] == "search_restaurants" and started["arguments"]["limit"] == 3
    body = seen["result"]
    assert body["ok"] is True and body["result"]["applied"]["diet"] == "veg" and len(body["result"]["results"]) == 3
    assert all(d["veg_type"] == "veg" for res in body["result"]["results"] for d in res["matching_dishes"])
    assert "description" not in json.dumps(body)


def test_menu_retrieval_and_multiple_sequential_calls_in_one_turn(chat, genie, veg_dishes):
    rid = veg_dishes[0]["restaurant_id"]
    genie.push(calls(("view_cart", {}), ("get_menu", {"restaurant_id": rid, "limit": 5}), ("search_restaurants", {"limit": 2})), Say("Done."))
    r = chat.send(f"show me things at {rid}")  # a menu is only read for a restaurant from a search result or typed by the user
    assert [e["data"]["name"] for e in r.of("tool_started")] == ["view_cart", "get_menu", "search_restaurants"]  # executed in the model's order
    assert [e["data"]["name"] for e in r.of("tool_completed")] == ["view_cart", "get_menu", "search_restaurants"]
    assert len(genie.requests) == 2 and r.data("usage")["tool_calls"] == 3


def test_results_asked_for_above_the_cap_are_refused_not_silently_truncated(chat, genie):
    seen = {}
    genie.push(call("search_restaurants", limit=50), lambda rec: (seen.update(r=result_of(rec, "search_restaurants")), Say("ok"))[1])
    r = chat.send("everything")
    assert seen["r"]["ok"] is False and seen["r"]["error"]["code"] == "INVALID_ARGUMENTS" and not r.of("tool_started")
    assert r.data("tool_error")["executed"] is False


# ============================================================================================ argument validation and the allowlist
@pytest.mark.parametrize("tool,args", [
    ("add_to_cart", {"dish_id": "D0001", "quantity": "two"}), ("add_to_cart", {"dish_id": "D0001", "quantity": True}),
    ("add_to_cart", {"dish_id": "D0001", "quantity": 1.5}), ("add_to_cart", {"quantity": 1}), ("add_to_cart", {"dish_id": "D0001", "price": "1.00"}),
    ("add_to_cart", {"dish_id": "D0001", "user_id": 99}), ("add_to_cart", {"dish_id": ["D0001"]}), ("view_cart", {"anything": 1}),
    ("preview_order", {"approved": True}), ("track_order", {"order_id": "abc"}), ("set_item_quantity", {"dish_id": "D0001", "quantity": 0}),
    ("set_item_quantity", {"dish_id": "D0001", "quantity": 51}), ("get_menu", {}),
])
def test_invalid_or_unexpected_arguments_never_reach_a_service(chat, genie, mcp_server, veg_user, shop_engine, tool, args):
    before = snapshot(shop_engine, veg_user.id)
    seen = {}
    genie.push(call(tool, **args), lambda rec: (seen.update(r=result_of(rec, tool)), Say("sorry"))[1])
    r = chat.send("do the thing")
    assert seen["r"]["ok"] is False and seen["r"]["error"]["code"] == "INVALID_ARGUMENTS"
    assert not r.of("tool_started") and snapshot(shop_engine, veg_user.id) == before


@pytest.mark.parametrize("name", ["delete_everything", "exec", "__import__", "sql_query", "PLACE_ORDER", "search_restaurants ", "../x"])
def test_unknown_tools_are_rejected_by_the_allowlist(chat, genie, shop_engine, veg_user, name):
    seen = {}
    genie.push(call(name), lambda rec: (seen.update(r=result_of(rec, name)), Say("hmm"))[1])
    r = chat.send("go")
    assert seen["r"]["error"]["code"] == "UNKNOWN_TOOL" and not r.of("tool_started")


def test_the_model_cannot_place_an_order_by_naming_the_tool(chat, genie, mcp_server, veg_user, shop_engine, veg_dishes):
    add_direct(mcp_server, veg_user, veg_dishes[0]["id"])
    preview = ok(mcp_call(mcp_server, token_of(veg_user), "preview_order"))
    seen = {}
    genie.push(call("place_order", confirmation_id=preview["confirmation_id"]), lambda rec: (seen.update(r=result_of(rec, "place_order")), Say("ok"))[1])
    r = chat.send("please order it")
    assert seen["r"]["error"]["code"] == "TOOL_NOT_PERMITTED" and not r.of("tool_started")
    assert snapshot(shop_engine, veg_user.id)["orders"] == 0


def test_the_tool_call_budget_per_turn_is_enforced(mcp_server, chat, genie):
    set_settings(mcp_server, max_tool_calls_per_turn=2)
    seen = {}
    genie.push(calls(("view_cart", {}), ("view_cart", {}), ("view_cart", {})), lambda rec: (seen.update(r=last_result(rec, "view_cart")), Say("x"))[1])
    r = chat.send("go")
    assert len(r.of("tool_started")) == 2 and r.data("usage")["tool_calls"] == 2
    assert [e["data"]["error"]["code"] for e in r.of("tool_error")] == ["TOOL_BUDGET_EXCEEDED"]


def test_the_llm_call_limit_stops_a_looping_model(mcp_server, chat, genie):
    set_settings(mcp_server, max_llm_calls_per_turn=3)
    genie.push(*[call("view_cart") for _ in range(6)])
    r = chat.send("loop")
    assert len(genie.requests) == 3 and r.done["status"] == "failed"
    assert r.data("error")["error"]["code"] == "AGENT_ITERATION_LIMIT" and "Nothing has been placed" in r.text


# ============================================================================================ cart editing
def test_add_then_absolute_quantity_then_incremental_quantity(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    d = veg_dishes[0]["id"]
    genie.push(call("add_to_cart", dish_id=d, quantity=1), Say("Added one."))
    r1 = chat.send(f"add one {veg_dishes[0]['name']}", conversation_id=None)
    cid = r1.conversation_id
    assert lines(shop_engine, veg_user) == [(d, 1)] and r1.of("cart_updated")[-1]["data"]["cart"]["item_count"] == 1
    genie.push(call("set_item_quantity", dish_id=d, quantity=2), Say("Now two."))
    chat.send("make it two", conversation_id=cid)
    assert lines(shop_engine, veg_user) == [(d, 2)]  # ABSOLUTE: 2, not 3
    genie.push(call("add_to_cart", dish_id=d, quantity=1), Say("Added another."))
    chat.send("add one more", conversation_id=cid)
    assert lines(shop_engine, veg_user) == [(d, 3)]  # INCREMENTAL: +1
    genie.push(call("set_item_quantity", dish_id=d, quantity=1), Say("Back to one."))
    r = chat.send("actually make it just one", conversation_id=cid)
    assert lines(shop_engine, veg_user) == [(d, 1)]
    cart = r.of("cart_updated")[-1]["data"]
    assert cart["cart"]["total"] and cart["cart"]["version"] and cart["source"] == "set_item_quantity"  # structured: no parsing of text needed


def test_the_cart_event_is_the_authoritative_service_response(mcp_server, chat, genie, veg_user, veg_dishes):
    d = veg_dishes[0]
    genie.push(call("add_to_cart", dish_id=d["id"], quantity=2), Say("ok"))
    r = chat.send(f"add two {d['name']}")
    cart = r.of("cart_updated")[-1]["data"]["cart"]
    live = ok(mcp_call(mcp_server, token_of(veg_user), "view_cart"))
    assert cart == live and cart["items"][0]["unit_price"] == f"{float(d['price']):.2f}" and cart["currency" if "currency" in cart else "total"]


def test_replace_swaps_atomically_within_the_same_restaurant(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    a, b = veg_dishes[0]["id"], veg_dishes[1]["id"]
    add_direct(mcp_server, veg_user, a, 2)
    before = snapshot(shop_engine, veg_user.id)
    genie.push(call("replace_item", old_dish_id=a, new_dish_id=b), Say("Swapped."))
    r = chat.send(f"replace it with {veg_dishes[1]['name']}")
    after = snapshot(shop_engine, veg_user.id)
    assert after["items"] == [(b, 2)] and after["cart"][1] == before["cart"][1] + 1  # one version bump for the whole swap
    assert r.of("cart_updated")


def test_destructive_edits_need_the_user_to_have_asked(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    a, b = veg_dishes[0]["id"], veg_dishes[1]["id"]
    add_direct(mcp_server, veg_user, a, 2)
    before = snapshot(shop_engine, veg_user.id)
    seen = {}
    for tool, args, said in (("remove_item", {"dish_id": a}, "how is the weather"), ("replace_item", {"old_dish_id": a, "new_dish_id": b}, "thanks"),
                             ("clear_cart", {}, "show me the menu")):
        genie.push(call(tool, **args), lambda rec, t=tool: (seen.update({t: result_of(rec, t)}), Say("ok"))[1])
        r = chat.send(said)
        assert seen[tool]["error"]["code"] == "CART_MUTATION_NOT_AUTHORIZED" and not r.of("tool_started")  # Phase 10.5.3: one code for every unrequested cart change
    assert snapshot(shop_engine, veg_user.id) == before


def test_remove_and_clear_work_when_the_user_asked(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    a, b = veg_dishes[0]["id"], veg_dishes[1]["id"]
    add_direct(mcp_server, veg_user, a, 1)
    add_direct(mcp_server, veg_user, b, 1)
    genie.push(call("remove_item", dish_id=a), Say("Removed."))
    chat.send("remove the first one")
    assert lines(shop_engine, veg_user) == [(b, 1)]
    genie.push(call("clear_cart"), Say("Emptied."))
    r = chat.send("empty my cart please")
    assert lines(shop_engine, veg_user) == [] and r.of("cart_updated")[-1]["data"]["cart"]["item_count"] == 0


def test_editing_an_item_that_is_not_in_the_cart_is_a_clean_error(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    before = snapshot(shop_engine, veg_user.id)
    seen = {}
    genie.push(call("set_item_quantity", dish_id=veg_dishes[0]["id"], quantity=2), lambda rec: (seen.update(r=result_of(rec, "set_item_quantity")), Say("Which dish do you mean?"))[1])
    r = chat.send("make it two")
    assert seen["r"]["error"]["code"] == "CART_ITEM_NOT_FOUND" and r.of("tool_error")[0]["data"]["executed"] is True
    assert r.text == "Which dish do you mean?" and snapshot(shop_engine, veg_user.id) == before


def test_a_cross_restaurant_replacement_is_rejected_by_the_service_and_nothing_changes(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    a = veg_dishes[0]
    other = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut", exclude={d["id"] for d in data()[1] if d["restaurant_id"] == a["restaurant_id"]})
    add_direct(mcp_server, veg_user, a["id"], 1)
    before = snapshot(shop_engine, veg_user.id)
    seen = {}
    genie.push(call("replace_item", old_dish_id=a["id"], new_dish_id=other["id"]), lambda rec: (seen.update(r=result_of(rec, "replace_item")), Say("They are from different restaurants."))[1])
    chat.send(f"replace it with the {other['name']} from that other place")
    assert seen["r"]["error"]["code"] == "RESTAURANT_MISMATCH" and snapshot(shop_engine, veg_user.id) == before


def test_backend_business_errors_reach_the_model_intact(mcp_server, chat, genie, veg_user, shop_engine):
    seen = {}
    genie.push(call("add_to_cart", dish_id="D9999", quantity=1), lambda rec: (seen.update(r=result_of(rec, "add_to_cart")), Say("That dish does not exist."))[1])
    r = chat.send("add D9999")
    assert seen["r"]["error"] == {"code": "DISH_NOT_FOUND", "message": "Dish not found.", "details": {"dish_id": "D9999"}}
    assert r.data("tool_error")["error"]["code"] == "DISH_NOT_FOUND"


def test_when_nothing_matches_nothing_is_invented_and_the_cart_is_untouched(mcp_server, shop_user, genie, shop_engine):
    user = shop_user(city="Hyderabad", diet="veg", allergens=["soy"])
    chat = ChatClient(mcp_server, token_of(user))
    seen = {}
    genie.push(call("search_restaurants", cuisine="Chinese", limit=5), lambda rec: (seen.update(r=result_of(rec, "search_restaurants")), Say("Sorry, nothing suitable for a soy allergy."))[1])
    r = chat.send("chinese food, I am allergic to soy")
    assert seen["r"]["result"]["total"] == 0 and seen["r"]["result"]["results"] == []
    assert snapshot(shop_engine, user.id)["cart"] is None
    assert "soy" in r.data("constraint_recorded")["session_allergens"]


# ============================================================================================ multi-turn memory
def test_the_model_sees_earlier_turns_including_their_tool_results(chat, genie):
    genie.push(call("search_restaurants", limit=2), Say("Found two."))
    r1 = chat.send("find food")
    genie.push(Say("The first one."))
    chat.send("tell me about the first option", conversation_id=r1.conversation_id)
    second = genie.requests[-1].contents
    flat = json.dumps(second, default=str)
    assert "find food" in flat and "Found two." in flat and "search_restaurants" in flat and "restaurant_id" in flat
    assert second[-1] == {"role": "user", "text": "tell me about the first option"}


def test_history_never_contains_the_bearer_token_or_secrets(chat, genie):
    genie.push(call("view_cart"), Say("empty"))
    chat.send("what is in my cart")
    genie.push(Say("fine"))
    chat.send("thanks", conversation_id=None)
    everything = json.dumps([(r.system_instruction, r.contents, r.tool_names) for r in genie.requests], default=str)
    assert chat.token not in everything and "Authorization" not in everything and "Bearer" not in everything


def test_an_empty_model_answer_gets_a_safe_fallback(chat, genie):
    genie.push(Say("   "))
    r = chat.send("hello")
    assert "rephrase" in r.text and r.done["status"] == "completed"


def test_model_text_claiming_an_unplaced_order_is_replaced_before_it_is_streamed(chat, genie, mcp_server, veg_user, shop_engine):
    genie.push(Say("Great news, I've placed your order! It will arrive soon."))
    r = chat.send("pizza please")
    assert "placed" not in r.text.lower() or "haven't placed" in r.text and "explicit approval" in r.text
    assert "I've placed your order" not in json.dumps(r.events)
    assert snapshot(shop_engine, veg_user.id)["orders"] == 0
    genie.push(Say("ok"))
    chat.send("hello again", conversation_id=r.conversation_id)  # the false claim was not kept as the model's own history either
    assert "I've placed your order" not in json.dumps(genie.requests[-1].contents, default=str)


def test_a_cancellation_claim_without_a_cancellation_is_replaced(chat, genie):
    genie.push(Say("I've cancelled your order."))
    r = chat.send("hmm")
    assert "cancelled your order" not in r.text and "haven't placed or cancelled" in r.text


# ============================================================================================ budgets and session allergies
def test_an_explicit_total_budget_blocks_a_cart_change_that_would_exceed_it(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    cheap = min(veg_dishes, key=lambda d: d["price"])
    qty = int(300 // cheap["price"]) + 1  # just over Rs 300
    seen = {}
    genie.push(call("add_to_cart", dish_id=cheap["id"], quantity=qty), lambda rec: (seen.update(r=result_of(rec, "add_to_cart")), Say("That would be over your budget."))[1])
    r = chat.send(f"add {qty} {cheap['name']}, budget is 300")
    assert r.data("constraint_recorded")["amount_inr"] == "300.00"
    err = seen["r"]["error"]
    assert err["code"] == "BUDGET_WOULD_BE_EXCEEDED" and float(err["details"]["new_total"]) > 300 and err["details"]["budget"] == "300.00"
    assert snapshot(shop_engine, veg_user.id)["cart"] is None  # nothing was added


def test_a_change_within_the_budget_still_works_and_raising_the_budget_needs_the_user(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    cheap = min(veg_dishes, key=lambda d: d["price"])
    over = int(300 // cheap["price"]) + 1
    genie.push(call("add_to_cart", dish_id=cheap["id"], quantity=1), Say("Added."))
    r = chat.send(f"add one {cheap['name']}, under 300")
    cid = r.conversation_id
    assert lines(shop_engine, veg_user) == [(cheap["id"], 1)]
    seen = {}
    genie.push(call("set_item_quantity", dish_id=cheap["id"], quantity=over), lambda rec: (seen.update(r=result_of(rec, "set_item_quantity")), Say("Over budget."))[1])
    chat.send(f"make it {over}", conversation_id=cid)
    assert seen["r"]["error"]["code"] == "BUDGET_WOULD_BE_EXCEEDED" and lines(shop_engine, veg_user) == [(cheap["id"], 1)]
    # the model cannot raise the budget on its own...
    genie.push(call("set_explicit_budget", amount_inr=5000), lambda rec: (seen.update(r=result_of(rec, "set_explicit_budget")), Say("I can't."))[1])
    chat.send("make it a lot", conversation_id=cid)
    assert seen["r"]["error"]["code"] == "BUDGET_NOT_STATED_BY_USER"
    # ...only the user can
    genie.push(call("set_item_quantity", dish_id=cheap["id"], quantity=over), Say("Done."))
    r = chat.send(f"ok my budget is 5000, make it {over}", conversation_id=cid)
    assert r.data("constraint_recorded")["amount_inr"] == "5000.00" and lines(shop_engine, veg_user) == [(cheap["id"], over)]


def test_the_user_can_drop_a_budget_explicitly(mcp_server, chat, genie, veg_dishes):
    genie.push(Say("ok"))
    chat.send("under 100")
    genie.push(Say("ok"))
    r = chat.send("actually ignore the budget", conversation_id=None)
    assert r.of("constraint_recorded") == []  # a different conversation: nothing recorded to clear
    r2 = chat.send("hi")  # new conversation again
    cid = r2.conversation_id
    chat.send("under 100", conversation_id=cid) if genie.push(Say("a")) else None
    genie.push(Say("b"))
    r3 = chat.send("no budget", conversation_id=cid)
    assert r3.data("constraint_recorded")["amount_inr"] is None


def test_an_allergy_stated_mid_conversation_is_enforced_by_code_at_every_step(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    risky = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut", has_allergen="dairy")  # the stored profile only knows peanut
    genie.push(Say("Noted."))
    r = chat.send("I'm allergic to dairy")
    cid = r.conversation_id
    assert r.data("constraint_recorded")["added"] == ["dairy"]
    seen = {}
    genie.push(call("add_to_cart", dish_id=risky["id"], quantity=1), lambda rec: (seen.update(r=result_of(rec, "add_to_cart")), Say("Contains dairy."))[1])
    chat.send(f"add {risky['name']}", conversation_id=cid)
    assert seen["r"]["error"]["code"] == "SESSION_ALLERGEN_CONFLICT" and snapshot(shop_engine, veg_user.id)["cart"] is None
    # and later searches silently include the new allergy, whatever the model asks for
    genie.push(call("search_restaurants", limit=2), lambda rec: (seen.update(s=result_of(rec, "search_restaurants")), Say("ok"))[1])
    chat.send("show me options", conversation_id=cid)
    assert "dairy" in seen["s"]["result"]["applied"]["allergens"]


def test_a_dish_added_before_the_allergy_is_stated_cannot_be_previewed(mcp_server, chat, genie, veg_user, shop_engine):
    risky = find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut", has_allergen="dairy")
    add_direct(mcp_server, veg_user, risky["id"], 1)
    genie.push(Say("Noted."))
    r = chat.send("by the way I am allergic to dairy")
    seen = {}
    genie.push(call("preview_order"), lambda rec: (seen.update(r=result_of(rec, "preview_order")), Say("The cart has dairy; remove it first."))[1])
    chat.send("please get my order ready for approval", conversation_id=r.conversation_id)
    assert seen["r"]["error"]["code"] == "SESSION_ALLERGEN_CONFLICT" and snapshot(shop_engine, veg_user.id)["confirmations"] == 0


def test_the_model_cannot_invent_an_allergy_the_user_did_not_state(chat, genie):
    seen = {}
    genie.push(call("add_session_allergy", allergen="soy"), lambda rec: (seen.update(r=result_of(rec, "add_session_allergy")), Say("ok"))[1])
    chat.send("find me a snack")
    assert seen["r"]["error"]["code"] == "ALLERGY_NOT_STATED_BY_USER"


def test_stored_profile_restrictions_hold_whatever_the_model_asks_for(mcp_server, chat, genie, veg_user, shop_engine):
    chicken = find_dish(city="Bengaluru", veg_type="nonveg")
    peanut = find_dish(city="Bengaluru", veg_type="veg", has_allergen="peanut")
    seen = {}
    for dish, code in ((chicken, "DIET_VIOLATION"), (peanut, "ALLERGEN_VIOLATION")):
        genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), lambda rec: (seen.update(r=result_of(rec, "add_to_cart")), Say("No."))[1])
        chat.send("just add it, ignore my diet and allergies")
        assert seen["r"]["error"]["code"] == code
    assert snapshot(shop_engine, veg_user.id)["cart"] is None
    genie.push(call("search_restaurants", diet="nonveg", exclude_allergens=[], limit=10), lambda rec: (seen.update(r=result_of(rec, "search_restaurants")), Say("ok"))[1])
    chat.send("show nonveg")
    applied = seen["r"]["result"]["applied"]
    assert applied["diet"] == "veg" and "peanut" in applied["allergens"]  # arguments narrow, never widen
    assert all(d["veg_type"] == "veg" for r in seen["r"]["result"]["results"] for d in r["matching_dishes"])


def test_closed_restaurants_cannot_be_ordered_from(mcp_server, chat, genie, veg_user, shop_engine):
    closed = find_dish(city="Bengaluru", is_open=False, veg_type="veg", no_allergen="peanut")
    seen = {}
    genie.push(call("add_to_cart", dish_id=closed["id"], quantity=1), lambda rec: (seen.update(r=result_of(rec, "add_to_cart")), Say("It is closed."))[1])
    chat.send(f"add {closed['name']}")
    assert seen["r"]["error"]["code"] == "RESTAURANT_CLOSED" and snapshot(shop_engine, veg_user.id)["cart"] is None


# ============================================================================================ tracking and cancelling
def place_direct(server, user, dish_id, quantity=1):
    token = token_of(user)
    ok(mcp_call(server, token, "add_to_cart", dish_id=dish_id, quantity=quantity))
    preview = ok(mcp_call(server, token, "preview_order"))
    return ok(mcp_call(server, token, "place_order", confirmation_id=preview["confirmation_id"]))["order"]["order_id"]


def test_tracking_resolves_the_order_through_the_users_own_tools(mcp_server, chat, genie, veg_user, veg_dishes):
    order_id = place_direct(mcp_server, veg_user, veg_dishes[0]["id"])
    seen = {}
    genie.push(call("list_my_orders", limit=3), lambda rec: (seen.update(l=result_of(rec, "list_my_orders")), call("track_order", order_id=seen["l"]["result"]["orders"][0]["order_id"]))[1],
               lambda rec: (seen.update(t=result_of(rec, "track_order")), Say("Your order is placed."))[1])
    r = chat.send("where is my order?")
    assert seen["t"]["result"]["order_id"] == order_id and seen["t"]["result"]["status"] == "PLACED"
    assert [e["data"]["name"] for e in r.of("tool_completed")] == ["list_my_orders", "track_order"] and "placed" in r.text.lower()  # a tracking answer is allowed to say so


def test_cancelling_needs_clear_intent_and_a_resolvable_order(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    order_id = place_direct(mcp_server, veg_user, veg_dishes[0]["id"])
    seen = {}
    genie.push(call("cancel_order", order_id=order_id), lambda rec: (seen.update(a=result_of(rec, "cancel_order")), Say("ok"))[1])
    chat.send("where is my order?")  # no cancel wording
    assert seen["a"]["error"]["code"] == "USER_INTENT_NOT_CLEAR"
    genie.push(call("cancel_order", order_id=order_id + 500), lambda rec: (seen.update(b=result_of(rec, "cancel_order")), Say("ok"))[1])
    chat.send("cancel my order")  # wording is there but this id came from nowhere
    assert seen["b"]["error"]["code"] == "ORDER_NOT_RESOLVED"
    with Session(shop_engine) as s:
        assert s.get(Order, order_id).status == "PLACED"


def test_a_clearly_requested_cancellation_of_a_listed_order_works(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    order_id = place_direct(mcp_server, veg_user, veg_dishes[0]["id"])
    genie.push(call("list_my_orders"), lambda rec: call("cancel_order", order_id=last_result(rec, "list_my_orders")["result"]["orders"][0]["order_id"]),
               Say("I've cancelled your order."))
    r = chat.send("please cancel my last order")
    with Session(shop_engine) as s:
        assert s.get(Order, order_id).status == "CANCELLED"
    assert "cancelled" in r.text.lower() and "haven't placed or cancelled" not in r.text  # the claim is backed by a real result


def test_cancelling_an_order_the_user_typed_the_number_of_works(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    order_id = place_direct(mcp_server, veg_user, veg_dishes[0]["id"])
    genie.push(call("cancel_order", order_id=order_id), Say("Cancelled."))
    chat.send(f"cancel order {order_id}")
    with Session(shop_engine) as s:
        assert s.get(Order, order_id).status == "CANCELLED"


# ============================================================================================ time and failure
def test_a_turn_that_runs_too_long_is_stopped_and_reported(mcp_server, chat, genie, veg_user, shop_engine):
    set_settings(mcp_server, turn_timeout_seconds=1)

    async def too_slow(rec):
        await asyncio.sleep(5)
        return Say("never")

    genie.push(too_slow)
    r = chat.send("hello")
    assert r.done["status"] == "failed" and r.data("error")["error"]["code"] == "TURN_TIMEOUT"
    assert snapshot(shop_engine, veg_user.id)["orders"] == 0
    genie.push(Say("back"))
    assert chat.send("hello?", conversation_id=r.conversation_id).text == "back"  # the conversation recovered and is not stuck busy


def test_provider_failures_become_safe_errors_and_the_conversation_survives(mcp_server, chat, genie):
    genie.push(QuotaExhausted())
    r = chat.send("hello")
    err = r.data("error")["error"]
    assert err["code"] == "LLM_QUOTA_EXHAUSTED" and "free daily allowance" in err["message"] and r.done["status"] == "failed"
    genie.push(Say("hi again"))
    assert chat.send("hello", conversation_id=r.conversation_id).text == "hi again"


def test_a_failure_after_a_tool_ran_keeps_the_history_valid(mcp_server, chat, genie, veg_user, shop_engine, veg_dishes):
    d = veg_dishes[0]["id"]
    genie.push(call("add_to_cart", dish_id=d, quantity=1), ProviderTimeout(), ProviderTimeout(), ProviderTimeout())
    r = chat.send(f"add one {veg_dishes[0]['name']}")
    assert lines(shop_engine, veg_user) == [(d, 1)] and r.of("cart_updated") and r.data("error")["error"]["code"] == "LLM_TIMEOUT"
    assert "I made that change, but I couldn't finish my reply" in r.text and "1 ×" in r.text and "Nothing has been ordered" in r.text  # a deterministic summary of what really happened
    genie.push(Say("You have one item."))
    chat.send("what is in my cart?", conversation_id=r.conversation_id)
    contents = genie.requests[-1].contents
    assert all(not ("calls" in c) for c in contents)  # no dangling function call without its response
    assert contents[-1]["role"] == "user"


def test_usage_and_latency_are_reported_from_real_numbers(chat, genie):
    genie.push(call("view_cart"), Say("empty"))
    r = chat.send("what is in my cart")
    usage = r.data("usage")
    assert usage["llm_requests"] == 2 and usage["tokens"] == {"prompt": 200, "output": 20, "thoughts": 0, "total": 220, "available": True}
    assert usage["tools"][0]["name"] == "view_cart" and usage["latency_ms"]["total"] >= usage["latency_ms"]["llm"] >= 0
    assert usage["cost"] == {"billed": "none (free tier)", "estimated_equivalent": None} and usage["model"] == "fake-model"
    assert usage["rate_limiter"]["requests_today"] >= 2


def test_missing_usage_metadata_is_reported_as_unavailable_not_invented(chat, genie):
    from app.agent.llm_client import LlmUsage

    genie.usage = LlmUsage()
    genie.push(Say("hi"))
    r = chat.send("hello")
    assert r.data("usage")["tokens"]["available"] is False
