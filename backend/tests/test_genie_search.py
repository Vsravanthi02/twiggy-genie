"""Phase 7.1: search discipline and constraint preservation, with a SCRIPTED model (no Gemini).

Regression for a real manual session: a non-vegetarian user asked for "a vegetarian biryani under ₹300". The model searched repeatedly, dropped
the vegetarian and price limits on later searches, browsed an unrelated dessert restaurant's menu and ran out of steps. These tests pin the
code-level behaviour that now prevents that, whatever the model proposes. (The dataset has no biryani in Bengaluru at all: every biryani dish
is in Hyderabad, Chennai or Mumbai, so "no exact match" is the correct answer for that city.)
"""
import dataclasses
import json
from decimal import Decimal

import pytest

from app.agent import constraints
from app.models import Order
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from tests.agent_support import ChatClient, Say, call, calls, last_result
from tests.mcp_support import token_of


@pytest.fixture()
def user(shop_user):
    # the profile of the manual-test account: non-vegetarian, no dairy, default budget 400
    return shop_user(city="Bengaluru", diet="nonveg", allergens=["dairy"], budget=400)


@pytest.fixture()
def chat(mcp_server, user):
    return ChatClient(mcp_server, token_of(user))


def seen_into(store, key, tool="search_restaurants"):
    return lambda rec: (store.update({key: last_result(rec, tool)}), Say("ok"))[1]


def dishes_of(body):
    return [d for r in body["result"]["results"] for d in r["matching_dishes"]]


# ============================================================================================ explicit diet vs stored diet
@pytest.mark.parametrize("text,expected", [
    ("Find a vegetarian biryani under ₹300", ("set", "veg")), ("veg thali please", ("set", "veg")), ("pure veg only", ("set", "veg")),
    ("something jain", ("set", "jain")), ("eggetarian options", ("set", "eggetarian")), ("non-veg biryani", ("clear", None)),
    ("non vegetarian please", ("clear", None)), ("any food is fine", ("clear", None)), ("show me biryani", ("none", None)), ("vegetables soup", ("none", None)),
])
def test_explicit_diet_wording(text, expected):
    assert constraints.extract_requested_diet(text) == expected


def test_an_explicit_vegetarian_request_narrows_a_nonveg_profile_even_if_the_model_forgets_the_filter(chat, genie):
    seen = {}
    genie.push(call("search_restaurants", dish="rice", limit=5), seen_into(seen, "r"))  # the model passes NO diet and NO price
    r = chat.send("Find me a vegetarian rice dish under ₹300")
    args = r.data("tool_started")["arguments"]
    assert args["diet"] == "veg" and args["max_dish_price"] == 300.0
    assert {e["data"]["kind"] for e in r.of("constraint_recorded")} == {"diet", "budget"}
    found = dishes_of(seen["r"])
    assert found and all(d["veg_type"] == "veg" and Decimal(d["price"]) <= 300 for d in found)  # no egg, nothing over budget
    assert seen["r"]["result"]["applied"]["request_diet"] == "veg" and "dairy" in seen["r"]["result"]["applied"]["allergens"]


def test_the_model_cannot_loosen_the_diet_or_price_on_a_later_search(chat, genie):
    genie.push(call("search_restaurants", dish="rice", diet="nonveg", max_dish_price=1000), Say("ok"))
    r = chat.send("veg rice under 300 please")
    args = r.data("tool_started")["arguments"]
    assert args["diet"] == "veg" and args["max_dish_price"] == 300.0  # the stricter of the model's value and the user's own limit


def test_a_later_nonveg_request_lifts_only_the_narrowing_never_the_stored_allergy(chat, genie):
    genie.push(Say("ok"), call("search_restaurants", dish="rice", limit=5), Say("ok"))
    first = chat.send("vegetarian today")
    r2 = chat.send("actually non-veg is fine, show rice", conversation_id=first.conversation_id)
    assert [e["data"].get("diet") for e in first.of("constraint_recorded")] == ["veg"]
    assert [e["data"].get("diet") for e in r2.of("constraint_recorded")] == [None]
    assert "diet" not in r2.data("tool_started")["arguments"]  # narrowing lifted; the stored profile (and its dairy exclusion) still applies server-side


def test_a_stated_allergy_survives_every_fallback_search(chat, genie):
    genie.push(call("search_restaurants", dish="biryani"), call("search_restaurants", dish="rice"), call("search_restaurants", cuisine="South Indian"), Say("ok"))
    r = chat.send("I am allergic to peanuts, find biryani")
    started = r.of("tool_started")
    # Phase 10.5.1: after an empty exact search a cuisine the user never named is a broadening that needs their say-so, so the third search is refused, not run.
    assert len(started) == 2 and all("peanut" in e["data"]["arguments"]["exclude_allergens"] and "dairy" not in e["data"]["arguments"]["exclude_allergens"] for e in started)
    assert [e["data"]["error"]["code"] for e in r.of("tool_error")] == ["BROADENING_NEEDS_USER"]


# ============================================================================================ budget during alternative search
def test_the_stated_budget_caps_every_alternative_search_and_menu(chat, genie):
    genie.push(call("search_restaurants", dish="biryani"), call("search_restaurants", dish="rice", max_dish_price=900), Say("ok"))
    r = chat.send("biryani under 250")
    assert [e["data"]["arguments"]["max_dish_price"] for e in r.of("tool_started")] == [250.0, 250.0]


def test_the_menu_inherits_the_budget_diet_and_allergies(chat, genie):
    seen = {}
    genie.push(call("search_restaurants", dish="rice", limit=1),
               lambda rec: calls(("get_menu", {"restaurant_id": last_result(rec, "search_restaurants")["result"]["results"][0]["restaurant_id"]})), seen_into(seen, "m", "get_menu"))
    r = chat.send("vegetarian rice under 300, I am allergic to soy")
    menu_args = [e["data"]["arguments"] for e in r.of("tool_started") if e["data"]["name"] == "get_menu"][0]
    assert menu_args["max_price"] == 300.0 and menu_args["diet"] == "veg" and "soy" in menu_args["exclude_allergens"]
    items = seen["m"]["result"]["items"]
    assert items and all(i["veg_type"] == "veg" and Decimal(i["price"]) <= 300 for i in items)


# ============================================================================================ duplicates, bounds, relevance
def test_an_identical_search_is_not_run_twice(chat, genie):
    seen = {}
    genie.push(call("search_restaurants", dish="rice"), call("search_restaurants", dish="rice", limit=2), seen_into(seen, "r"))  # same call, only `limit` differs
    r = chat.send("find rice")
    assert len(r.of("tool_started")) == 1
    errors = r.of("tool_error")
    assert len(errors) == 1 and errors[0]["data"]["error"]["code"] == "DUPLICATE_CALL" and errors[0]["data"]["executed"] is False
    assert r.data("usage")["tool_calls"] == 1  # a refused duplicate does not spend the tool-call budget


def test_repeated_empty_searches_are_bounded_and_the_model_is_told_to_stop(chat, genie):
    seen = {}
    names = ["veg dum biryani", "dum biryani", "hyderabadi biryani", "biryani special"]  # the dataset has no biryani in Bengaluru
    genie.push(*[call("search_restaurants", dish=n) for n in names[:3]], call("search_restaurants", dish=names[3]),
               lambda rec: (seen.update(r=last_result(rec, "search_restaurants")), Say("There is no biryani in Bengaluru."))[1])
    r = chat.send("find a biryani")
    assert len(r.of("tool_started")) == 3  # the budget covers the system's own related searches too, so the total stays bounded
    codes = [e["data"]["error"]["code"] for e in r.of("tool_error")]
    assert codes and set(codes) <= {"SEARCH_LIMIT_REACHED", "DUPLICATE_CALL"} and "SEARCH_LIMIT_REACHED" in codes
    assert seen["r"]["ok"] is False and "Answer the user now" in seen["r"]["error"]["message"]
    assert "no biryani" in r.text.lower()


def test_an_empty_result_carries_a_note_that_keeps_the_limits(chat, genie):
    seen = {}
    genie.push(call("search_restaurants", dish="biryani"), seen_into(seen, "r"))
    chat.send("vegetarian biryani")
    body = seen["r"]
    assert body["result"]["total"] == 0 and "keep the same diet" in body["result"]["note"]


def test_a_menu_is_refused_for_a_restaurant_that_no_search_returned(chat, genie, mcp_server):
    seen = {}
    genie.push(call("get_menu", restaurant_id="R031"), seen_into(seen, "m", "get_menu"))  # a restaurant whose NAME merely resembles the request
    r = chat.send("biryani please")
    assert not r.of("tool_started") and seen["m"]["error"]["code"] == "RESTAURANT_NOT_FROM_RESULTS"


def test_a_menu_is_allowed_for_a_restaurant_from_a_search_result(chat, genie):
    genie.push(call("search_restaurants", dish="rice", limit=1),
               lambda rec: calls(("get_menu", {"restaurant_id": last_result(rec, "search_restaurants")["result"]["results"][0]["restaurant_id"]})), Say("ok"))
    r = chat.send("rice")
    assert [e["data"]["name"] for e in r.of("tool_started")] == ["search_restaurants", "get_menu"]


def test_alternatives_returned_are_real_eligible_dishes(chat, genie):
    seen = {}
    genie.push(call("search_restaurants", dish="biryani"), call("search_restaurants", cuisine="South Indian", limit=5), seen_into(seen, "r"))
    chat.send("vegetarian biryani under 300, or any South Indian dish")  # the user names the cuisine, so broadening to it is allowed
    body = seen["r"]
    assert body["result"]["total"] > 0
    assert all(d["veg_type"] == "veg" and Decimal(d["price"]) <= 300 for d in dishes_of(body))


# ============================================================================================ graceful completion
def test_running_out_of_steps_still_reports_the_verified_results_and_places_nothing(mcp_server, chat, genie, shop_engine, user):
    rt = mcp_server.app.state.genie
    rt.settings = dataclasses.replace(rt.settings, max_llm_calls_per_turn=3)
    genie.push(call("search_restaurants", dish="rice", limit=2), call("search_restaurants", dish="dosa", limit=2), call("search_restaurants", dish="thali", limit=2))
    r = chat.send("vegetarian food under 300")
    assert "ran out of steps" in r.text and "I ran 3 searches" in r.text and "Nothing has been placed" in r.text
    assert "diet: veg" in r.text and "avoiding dairy" in r.text
    assert "₹" in r.text  # the real results of the last search that found matches are listed
    assert r.of("error")[0]["data"]["error"]["code"] == "AGENT_ITERATION_LIMIT"
    with Session(shop_engine) as s:
        assert s.scalar(select(func.count()).select_from(Order)) == 0


def test_the_step_limit_text_never_invents_results_when_nothing_matched(mcp_server, chat, genie):
    rt = mcp_server.app.state.genie
    rt.settings = dataclasses.replace(rt.settings, max_llm_calls_per_turn=2)
    genie.push(call("search_restaurants", dish="biryani"), call("search_restaurants", dish="dum biryani"))
    r = chat.send("vegetarian biryani")
    assert "None of the searches found a match" in r.text and "Nothing has been placed" in r.text and "₹" not in r.text


# ============================================================================================ checkout safety is unchanged
def test_a_search_heavy_conversation_still_checks_out_through_the_gate(chat, genie, mcp_server, user, shop_engine):
    genie.push(call("search_restaurants", dish="rice", limit=1), lambda rec: calls(("add_to_cart", {"dish_id": last_result(rec, "search_restaurants")["result"]["results"][0]["matching_dishes"][0]["dish_id"], "quantity": 1})), Say("Added."))
    r1 = chat.send("add a vegetarian rice dish under 300")  # Phase 10.5.3: a description alone ("vegetarian rice under 300") no longer changes the cart
    assert r1.of("cart_updated")
    r2 = chat.send("checkout", conversation_id=r1.conversation_id)
    assert r2.of("confirmation_required") and not r2.of("order_placed")
    with Session(shop_engine) as s:
        assert s.scalar(select(func.count()).select_from(Order)) == 0
    assert chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r2.approval_id, "decision": "approve"}).of("order_placed")
