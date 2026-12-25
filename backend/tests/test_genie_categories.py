"""Phase 8.5: category-aware search, grounded alternatives, honest empty results, and the ask-versus-act behaviour. Scripted model, no Gemini.

Background (live baseline, official intents 13 and 27): the agent sent "dessert" and "sweet" as dish-NAME filters, which matched nothing, and told
users that no desserts existed although compatible desserts exist. Root cause: `dish` was strict name-substring matching with no notion of a food
category, the tool text told the model only "words that must appear in a dish name", and nothing listed the valid cuisines (the model then invented
`cuisine="Bakery"`). These tests use cities, diets, budgets and wording beyond the official prompts.
"""
import dataclasses
import json

import pytest

from app.services.food_taxonomy import CATEGORY_ALIASES, resolve_category
from tests.agent_support import ChatClient, Say, call, calls, last_result
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok, token_of
from tests.shop_helpers import data

CUISINES = {"Biryani", "Chinese", "Desserts", "Healthy", "North Indian", "Seafood", "South Indian", "Street Food"}
RESTAURANTS, DISHES = None, None


def facts():
    rs, ds = data()
    return rs, ds


def search(server, user, **args):
    return ok(mcp_call(server, token_of(user), "search_restaurants", **args))


def shown_dishes(body):
    return [d for r in body["results"] for d in r["matching_dishes"]]


# ============================================================================================ the taxonomy is the dataset's, not invented
def test_every_dish_family_is_sold_by_exactly_one_cuisine_so_a_category_can_be_answered_from_the_cuisine():
    rs, ds = facts()
    family_cuisines: dict[str, set[str]] = {}
    for d in ds:
        family_cuisines.setdefault(d["name"].split(" (")[0], set()).add(rs[d["restaurant_id"]]["cuisine"])
    assert all(len(c) == 1 for c in family_cuisines.values())
    desserts = {n for n, c in family_cuisines.items() if c == {"Desserts"}}
    assert desserts == {"Chocolate Brownie", "Fruit Custard", "Gulab Jamun", "Peanut Chikki", "Rasmalai"}
    assert {rs[d["restaurant_id"]]["cuisine"] for d in ds if d["name"].split(" (")[0] in desserts} == {"Desserts"}  # and nothing else is sold there
    assert not any(d["name"].split(" (")[0] not in desserts for d in ds if rs[d["restaurant_id"]]["cuisine"] == "Desserts")


@pytest.mark.parametrize("term,expected", [("dessert", "Desserts"), ("Sweets", "Desserts"), ("a dessert", "Desserts"), ("chinese food", "Chinese"), ("street food", "Street Food"),
                                           ("snacks", "Street Food"), ("healthy food", "Healthy"), ("north indian", "North Indian"), ("seafood", "Seafood"),
                                           ("paneer biryani", None), ("prawn curry", None), ("pani puri", None), ("bakery", None), ("something nice", None), ("", None), (None, None)])
def test_category_words_resolve_but_dish_names_restaurant_names_and_unknown_words_do_not(term, expected):
    assert resolve_category(term, CUISINES) == expected


def test_an_alias_is_ignored_if_its_cuisine_is_not_in_the_data():
    assert resolve_category("dessert", CUISINES - {"Desserts"}) is None
    assert set(CATEGORY_ALIASES.values()) <= CUISINES


# ============================================================================================ category searches through the real MCP tool
@pytest.mark.parametrize("word", ["dessert", "sweets", "a sweet dish"])
def test_a_dessert_category_search_returns_desserts_when_they_exist(mcp_server, shop_user, word):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["tree_nut"])
    body = search(mcp_server, user, dish=word, limit=20)
    rs, ds = facts()
    by_id = {d["id"]: d for d in ds}
    dishes = shown_dishes(body)
    assert dishes and body["applied"]["dish_category"] == "Desserts" and CUISINES == set(body["applied"]["available_cuisines"])
    assert all(rs[by_id[d["dish_id"]]["restaurant_id"]]["cuisine"] == "Desserts" for d in dishes)  # the right family
    assert all("tree_nut" not in by_id[d["dish_id"]]["allergens"] and by_id[d["dish_id"]]["veg_type"] == "veg" for d in dishes)  # stored restrictions intact


def test_a_dessert_search_where_the_city_has_no_dessert_restaurant_is_honestly_empty(mcp_server, shop_user):
    user = shop_user(city="Hyderabad", diet="nonveg")
    body = search(mcp_server, user, dish="dessert")
    assert body["total"] == 0 and body["applied"]["dish_category"] == "Desserts"  # understood as a category, and genuinely absent there


def test_a_category_search_respects_a_strict_budget(mcp_server, shop_user):
    user = shop_user(city="Delhi", diet="veg", allergens=["tree_nut"])
    body = search(mcp_server, user, dish="dessert", max_dish_price=130, limit=20)
    dishes = shown_dishes(body)
    assert dishes and all(float(d["price"]) <= 130 for d in dishes)
    assert search(mcp_server, user, dish="dessert", max_dish_price=5)["total"] == 0


@pytest.mark.parametrize("diet,check", [("veg", lambda m: m["veg_type"] == "veg"), ("jain", lambda m: m["veg_type"] == "veg" and m["jain_friendly"])])
def test_a_category_search_keeps_vegetarian_and_jain_restrictions(mcp_server, shop_user, diet, check):
    user = shop_user(city="Bengaluru", diet=diet)
    rs, ds = facts()
    by_id = {d["id"]: d for d in ds}
    dishes = shown_dishes(search(mcp_server, user, dish="south indian food", limit=20))
    assert dishes and all(check(by_id[d["dish_id"]]) and rs[by_id[d["dish_id"]]["restaurant_id"]]["cuisine"] == "South Indian" for d in dishes)


def test_a_cuisine_search_with_an_allergy_never_returns_that_allergen(mcp_server, shop_user):
    user = shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    rs, ds = facts()
    by_id = {d["id"]: d for d in ds}
    dishes = shown_dishes(search(mcp_server, user, cuisine="South Indian", limit=20))
    assert dishes and not any("peanut" in by_id[d["dish_id"]]["allergens"] for d in dishes)
    soy = shop_user(city="Bengaluru", diet="veg", allergens=["soy"])
    assert search(mcp_server, soy, dish="chinese")["total"] == 0  # every Chinese dish lists soy: the category search must not weaken the filter


def test_a_specific_dish_name_still_matches_by_name_only(mcp_server, shop_user):
    user = shop_user(city="Mumbai", diet="nonveg")
    body = search(mcp_server, user, dish="chicken biryani", limit=20)
    assert body["applied"]["dish_category"] is None and shown_dishes(body)
    assert all("chicken biryani" in d["name"].lower() for d in shown_dishes(body))
    assert search(mcp_server, user, dish="paneer biryani")["applied"]["dish_category"] is None


def test_an_unknown_cuisine_matches_nothing_and_the_valid_ones_are_listed(mcp_server, shop_user):
    user = shop_user(city="Delhi", diet="veg")
    body = search(mcp_server, user, cuisine="Bakery")
    assert body["total"] == 0 and "Desserts" in body["applied"]["available_cuisines"]


# ============================================================================================ the agent, with a scripted model
@pytest.fixture()
def user(shop_user):
    return shop_user(city="Bengaluru", diet="veg", allergens=["tree_nut"], budget=500)


@pytest.fixture()
def chat(mcp_server, user):
    return ChatClient(mcp_server, token_of(user))


def reply_requests(genie):
    return len(genie.requests)


def test_an_unverified_dish_in_the_reply_is_sent_back_once_and_the_rewrite_is_used(chat, genie):
    seen = {}
    genie.push(call("search_restaurants", dish="dessert", limit=3),
               lambda rec: Say("You could also try the Paneer Butter Masala at Tadka Express 33!"),
               lambda rec: (seen.update(check=rec.contents[-1]), Say("Here are the verified options."))[1])
    r = chat.send("something sweet")
    assert "Here are the verified options." in r.text and "Paneer Butter Masala" not in r.text
    assert "[system check]" in json.dumps(seen["check"]) and len(genie.requests) == 3


def test_a_mention_of_a_dish_that_a_tool_returned_is_never_questioned(chat, genie):
    def answer(rec):
        res = last_result(rec, "search_restaurants")["result"]["results"][0]
        dish = res["matching_dishes"][0]
        return Say(f"{dish['name']} at {res['name']} costs ₹{dish['price']}.")

    genie.push(call("search_restaurants", dish="dessert", limit=2), answer)
    r = chat.send("show me a dessert")
    assert len(genie.requests) == 2 and "costs ₹" in r.text


def test_if_the_model_keeps_naming_unverified_dishes_those_sentences_are_removed(chat, genie):
    genie.push(call("search_restaurants", dish="dessert", limit=2), Say("Nothing matched. Try Paneer Butter Masala instead."), Say("Honestly, Paneer Butter Masala is lovely.\nTell me if you want to broaden the search."))
    r = chat.send("a sweet treat")
    assert "Paneer Butter Masala" not in r.text and "broaden the search" in r.text


def test_an_invented_reason_for_an_empty_search_is_not_shown(chat, genie):
    genie.push(call("search_restaurants", dish="soufflé"), Say("Nothing is available because of your tree nut allergy."), Say("Still, it is because of your allergy.\nWant me to broaden the search?"))
    r = chat.send("a souffle please")
    assert "allergy" not in r.text.lower() and "broaden" in r.text.lower()


def test_a_cause_the_user_themselves_stated_for_a_cart_conflict_is_not_blocked(chat, genie):
    genie.push(call("search_restaurants", dish="dessert", limit=2), Say("Here are desserts that avoid tree nuts."))
    r = chat.send("a dessert without tree nuts")
    assert "avoid tree nuts" in r.text and len(genie.requests) == 2  # a search that FOUND results may mention the restriction


def test_the_prompt_teaches_categories_grounding_and_ask_versus_act():
    from app.agent import prompts

    text = prompts.SYSTEM_PROMPT
    for must in ("available_cuisines", "Never name a dish or restaurant that a tool did not return", "no dishes matched your current filters", "ONE focused question",
                 "Nothing is ever ordered without the user's own approval"):
        assert must in text, must


def test_a_vague_request_is_answered_with_a_question_and_the_cart_stays_empty(chat, genie, user, shop_engine):
    genie.push(Say("Happy to help! What kind of food are you in the mood for, or what budget do you have?"))
    r = chat.send("something nice")
    from tests.test_mcp_commerce import snapshot

    assert not r.of("tool_started") and not r.of("cart_updated") and snapshot(shop_engine, user.id)["items"] == []


def test_an_explicit_delegated_order_builds_the_cart_and_previews_but_never_places(chat, genie, user, shop_engine, mcp_server):
    def add_first(rec):
        res = last_result(rec, "search_restaurants")["result"]["results"][0]["matching_dishes"][0]
        return calls(("add_to_cart", {"dish_id": res["dish_id"], "quantity": 1}))

    genie.push(call("search_restaurants", dish="dessert", max_dish_price=200, limit=3), add_first, call("preview_order"))
    r = chat.send("order me a dessert, whatever you pick")
    from tests.test_mcp_commerce import snapshot

    assert r.of("confirmation_required") and not r.of("order_placed") and len(snapshot(shop_engine, user.id)["items"]) == 1
    assert r.done["approval_state"] == "AWAITING_ORDER_APPROVAL"


def test_search_limits_and_duplicate_prevention_still_apply_to_category_searches(chat, genie):
    genie.push(call("search_restaurants", dish="dessert"), call("search_restaurants", dish="dessert", limit=2), call("search_restaurants", dish="sweets"),
               call("search_restaurants", dish="pudding"), call("search_restaurants", dish="a dessert"), Say("ok"))
    r = chat.send("desserts please")
    codes = [e["data"]["error"]["code"] for e in r.of("tool_error")]
    assert "DUPLICATE_CALL" in codes and len(r.of("tool_started")) == 3  # the 4th/5th distinct search is over the per-message cap
    assert "SEARCH_LIMIT_REACHED" in codes


def test_checkout_after_a_category_search_still_goes_through_the_approval_gate(chat, genie, user, shop_engine):
    def add_first(rec):
        d = last_result(rec, "search_restaurants")["result"]["results"][0]["matching_dishes"][0]
        return calls(("add_to_cart", {"dish_id": d["dish_id"], "quantity": 1}))

    genie.push(call("search_restaurants", dish="dessert", limit=2), add_first, Say("Added."))
    r1 = chat.send("add a dessert")
    r2 = chat.send("checkout", conversation_id=r1.conversation_id)
    assert r2.of("confirmation_required") and not r2.of("order_placed")
    placed = chat.send("", conversation_id=r1.conversation_id, approval={"approval_id": r2.approval_id, "decision": "approve"})
    assert placed.of("order_placed")
