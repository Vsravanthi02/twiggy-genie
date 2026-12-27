"""Phase 10.6.1: recommendations are FRESH and CURRENTLY eligible, restriction sources are stated truthfully, and a diet stated in a chat binds every path.

Regressions for real tester reports:
  1. after adding an egg allergy to the profile, repeating "Show me egg fried rice under 500." got the OLD egg fried rice recommendations again, with no new
     search, and an offer to add one (the reply was "grounded" only because an earlier tool result had returned those names);
  2. "I need egg fried rice under 500, with egg allergy" was searched as VEGETARIAN (the model added diet=veg on its own) and the reply said the egg allergy
     came from the profile although it was stated only in the chat;
  3. "Jain only" stated in a chat narrowed searches, but an explicit add of a non-Jain dish still went through.
The scripted model below deliberately answers from history, as a careless model would. Assertions are about what the user is shown, what is offered, what
the system searched and what the database holds; no live model is used.
"""
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import freshness
from app.agent.grounding import NameIndex
from app.models import Conversation as ConversationRow
from app.services import search_diagnosis
from tests.agent_support import ChatClient, Say, call, calls, last_result
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok, token_of
from tests.test_genie_persistence import restart
from tests.test_mcp_commerce import snapshot

EGG_LARGE, EGG_URBAN = "D0464", "D2854"  # "Egg Fried Rice (Large)" at Royal Co 19 (₹286) and "Egg Fried Rice" at Urban Point 115 (₹272); both list egg and soy
SCHEZWAN = "D0452"  # "Schezwan Fried Rice", Royal Co 19, vegetarian, NOT Jain-friendly, lists soy
JAIN_LEMON = "D0010"  # "Lemon Rice (Regular)", Chaat Hub 1, Jain-friendly
NOT_JAIN_SAME_PLACE = "D0001"  # "Mysore Masala Dosa", Chaat Hub 1, vegetarian but not Jain-friendly
ASK = "Show me egg fried rice under 500."


def client(server, user):
    return ChatClient(server, token_of(user))


def profile(c, **body):
    r = httpx.patch(f"{c.server.base}/api/auth/profile", json=body, headers=c.headers)
    assert r.status_code == 200, r.text


def started(r):
    return [e["data"] for e in r.of("tool_started")]


def codes(r):
    return [e["data"]["error"]["code"] for e in r.of("tool_error")]


def cards(r):
    """Every dish id the result cards of this reply show."""
    return {d["dish_id"] for e in r.of("tool_completed") for res in (e["data"].get("snapshot") or {}).get("results", []) for d in res.get("matching_dishes", [])}


def stale_from_first_search(held):
    """The reply a model gives from a search result; kept so the SAME text can be replayed later, from history, without searching."""
    def step(rec):
        res = last_result(rec, "search_restaurants")["result"]["results"]
        lines = [f"- {d['name']} from {r['name']}: ₹{d['price']}" for r in res[:2] for d in r["matching_dishes"][:1]]
        held["first"] = (res[0]["matching_dishes"][0]["name"], res[0]["name"])
        held["text"] = "Here are egg fried rice options under ₹500:\n" + "\n".join(lines) + f"\nShall I add the {held['first'][0]} from {held['first'][1]}?"
        return Say(held["text"])
    return step


def first_turn(server, genie, user, message=ASK, dish="egg fried rice", **search):
    c, held = client(server, user), {}
    genie.push(call("search_restaurants", dish=dish, **({"max_dish_price": 500} if not search else search)), stale_from_first_search(held))
    r = c.send(message)
    assert r.done["status"] == "completed" and "Shall I add" in r.text
    return c, r.conversation_id, held


def conv_row(engine, cid):
    with Session(engine) as s:
        return s.scalars(select(ConversationRow).where(ConversationRow.id == cid)).one()


# ============================================================================================ A. freshness after a change
def test_repeating_a_search_after_adding_an_egg_allergy_never_repeats_the_old_recommendations(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    profile(c, allergens=["egg"])
    genie.push(Say(held["text"]), Say(held["text"]))  # the careless model answers from history, twice: even after it is told not to
    r = c.send(ASK, conversation_id=cid)
    assert r.done["status"] == "completed"
    fresh = started(r)
    assert [s["name"] for s in fresh] == ["search_restaurants", "search_restaurants"] and fresh[0]["initiated_by"] == "fallback"  # the system searched again itself
    assert fresh[0]["arguments"] == {"dish": "egg fried rice", "max_dish_price": 500.0}  # the request again, with no stale filter copied from the old search
    assert r.text.startswith("I won't recommend “egg fried rice”: it lists egg, which your profile asks me to avoid.")
    assert "Shall I add" not in r.text and held["text"].splitlines()[1] not in r.text  # the old list and the old offer are gone
    assert not cards(r) & {EGG_LARGE, EGG_URBAN} and cards(r)  # the cards are the FRESH, egg-free alternatives
    genie.push(calls(("add_to_cart", {"dish_id": EGG_LARGE, "quantity": 1})), Say("Done."))
    yes = c.send("yes", conversation_id=cid)  # a yes to the old offer adds nothing
    assert snapshot(shop_engine, user.id)["items"] == [] and not yes.of("cart_updated") and codes(yes)


def test_a_model_that_obeys_the_correction_answers_from_its_own_fresh_search(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    profile(c, allergens=["egg"])
    before = len(genie.requests)
    genie.push(Say(held["text"]), call("search_restaurants", dish="egg fried rice", max_dish_price=500), Say("Here are fried rice dishes without egg."))
    r = c.send(ASK, conversation_id=cid)
    assert len(genie.requests) - before == 3  # the stale answer, then the search it was told to run, then the answer from it: one extra request
    correction = genie.requests[before + 1].contents[-1]["text"]
    assert correction.startswith("[system check] do not answer this message from earlier results") and "allergies in the profile" in correction
    assert "initiated_by" not in started(r)[0] and r.text.endswith("Here are fried rice dishes without egg.")
    assert "Shall I add" not in r.text


def test_the_settings_change_is_announced_to_the_model_before_it_answers(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, _ = first_turn(mcp_server, genie, user)
    profile(c, allergens=["egg"])
    genie.push(call("search_restaurants", dish="egg fried rice", max_dish_price=500), Say("No egg fried rice fits now; here are alternatives."))
    c.send(ASK, conversation_id=cid)
    assert "the user's settings changed since those results (allergies in the profile)" in genie.requests[-2].system_instruction  # guidance; the checks enforce


def test_after_removing_an_allergy_a_repeated_search_finds_what_is_now_allowed(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=["egg"])
    c = client(mcp_server, user)
    old = "Sorry, there is no egg fried rice that fits your allergies."
    genie.push(call("search_restaurants", dish="egg fried rice", max_dish_price=500), Say(old))
    r1 = c.send(ASK)
    assert r1.text.startswith("I won't recommend")
    profile(c, allergens=[])
    genie.push(Say(old), Say(old))  # the careless model repeats the old "nothing fits" from history
    r2 = c.send(ASK, conversation_id=r1.conversation_id)
    assert started(r2)[0]["initiated_by"] == "fallback" and "Egg Fried Rice" in r2.text and old not in r2.text
    assert cards(r2) & {EGG_URBAN, EGG_LARGE, "D0469", "D0470", "D0471", "D1664"}  # egg fried rice is shown again, from the new search


def test_after_a_restart_the_saved_basis_still_detects_the_change(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    assert conv_row(shop_engine, cid).context["results_basis"] == {"allergens": [], "diet": "nonveg", "city": "Bengaluru", "chat_allergens": [], "chat_diet": None,
                                                                   "chat_budget": "500.00"}
    assert conv_row(shop_engine, cid).context["last_search"] == {"dish": "egg fried rice", "max_dish_price": 500}
    profile(c, allergens=["egg"])
    new, _ = restart(mcp_server, [Say(held["text"]), Say(held["text"])])
    try:
        r = ChatClient(new, token_of(user)).send(ASK, conversation_id=cid)
        assert started(r)[0]["initiated_by"] == "fallback" and "which your profile asks me to avoid" in r.text and "Shall I add" not in r.text
    finally:
        new.stop()


def test_an_allergy_stated_in_the_chat_invalidates_earlier_recommendations(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    genie.push(Say(held["text"]), Say(held["text"]))
    r = c.send("I'm allergic to egg. Show me egg fried rice under 500 again.", conversation_id=cid)
    assert started(r)[0]["arguments"]["exclude_allergens"] == ["egg"]  # the chat's allergy is applied to the new search
    assert r.text.startswith("I won't recommend “egg fried rice”: it lists egg, which you told me in this chat to avoid.")
    assert "Shall I add" not in r.text


def test_jain_stated_in_the_chat_removes_earlier_non_jain_recommendations(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c = client(mcp_server, user)
    genie.push(call("search_restaurants", dish="schezwan fried rice"), Say("Schezwan Fried Rice from Royal Co 19 is a good pick."))
    r1 = c.send("show me schezwan fried rice")
    stale = "Schezwan Fried Rice from Royal Co 19 (₹286) is a good pick. Shall I add the Schezwan Fried Rice from Royal Co 19?"
    genie.push(Say(stale), Say(stale))
    r2 = c.send("Jain only please", conversation_id=r1.conversation_id)
    assert "is a good pick" not in r2.text and "Shall I add" not in r2.text
    assert r2.text == ("I left out dishes from earlier results that no longer fit your current settings: Schezwan Fried Rice is not marked Jain-friendly, which the "
                       "Jain preference from this chat requires.")
    genie.push(calls(("add_to_cart", {"dish_id": SCHEZWAN, "quantity": 1})), Say("Added."))
    yes = c.send("yes", conversation_id=r1.conversation_id)
    assert not yes.of("cart_updated")  # no offer was remembered for it


def test_a_city_change_runs_the_search_again_in_the_new_city(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    profile(c, city="Hyderabad")
    genie.push(Say(held["text"]), Say(held["text"]))
    r = c.send(ASK, conversation_id=cid)
    assert started(r)[0]["initiated_by"] == "fallback" and "city" not in started(r)[0]["arguments"]
    assert "is not available in Hyderabad" in r.text and "Shall I add" not in r.text and held["first"][1] not in r.text.split("\n\n")[-1]


def test_a_lower_budget_in_the_chat_never_repeats_dearer_dishes(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    genie.push(Say(held["text"]), Say(held["text"]))
    r = c.send("Show me egg fried rice under 250.", conversation_id=cid)
    run = started(r)[0]
    assert run["initiated_by"] == "fallback" and run["arguments"]["max_dish_price"] == 250.0  # the budget as stated NOW, not the 500 of the old search
    assert "₹286" not in r.text and "₹272" not in r.text and "Shall I add" not in r.text


def test_an_explicit_request_to_search_again_is_honoured_even_without_a_change(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    genie.push(Say(held["text"]), Say(held["text"]))
    r = c.send("Search again for egg fried rice using my current preferences", conversation_id=cid)
    assert started(r)[0]["initiated_by"] == "fallback" and r.text.startswith("As you asked, I searched again with your current settings.")


def test_a_new_search_request_is_never_answered_with_old_results_or_with_the_old_search(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    genie.push(Say(held["text"]), Say(held["text"]))  # the model ignores the request, then the correction, and repeats the egg fried rice list
    r = c.send("search again for biryani", conversation_id=cid)
    assert not started(r)  # the system never runs the OLD search (egg fried rice) in place of the one the user asked for
    assert r.text == freshness.UNAVAILABLE_TEXT  # and the old list is not passed off as the result of a new search


def test_the_fallback_search_obeys_the_turns_search_limit(mcp_server, genie, shop_user, monkeypatch):
    from app.agent import tool_executor

    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    profile(c, allergens=["egg"])
    monkeypatch.setattr(tool_executor, "MAX_SEARCHES_PER_TURN", 0)  # as if this message had already used every search it may run
    genie.push(Say(held["text"]), Say(held["text"]))
    r = c.send(ASK, conversation_id=cid)
    assert codes(r) == ["SEARCH_LIMIT_REACHED"] and not r.of("tool_completed")  # refused by the ordinary policy: nothing beyond the limit runs
    assert r.text == freshness.UNAVAILABLE_TEXT and "Shall I add" not in r.text  # and the old list is not shown instead


def test_an_offer_made_before_an_allergy_was_added_cannot_add_that_dish(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c = client(mcp_server, user)
    genie.push(call("search_restaurants", dish="egg fried rice", max_dish_price=500),
               Say("Egg Fried Rice from Urban Point 115 is ₹272.00. Shall I add the Egg Fried Rice from Urban Point 115?"))
    cid = c.send(ASK).conversation_id
    assert mcp_server.app.state.genie.store._items[cid].offer["dish_ids"] == [EGG_URBAN]  # a real offer of one specific dish
    profile(c, allergens=["egg"])
    genie.push(calls(("add_to_cart", {"dish_id": EGG_URBAN, "quantity": 1})), Say("Added."))
    r = c.send("yes", conversation_id=cid)
    assert codes(r) == ["ALLERGEN_VIOLATION"] and snapshot(shop_engine, user.id)["items"] == []  # the service checks today's profile on the add
    assert "Added" not in r.text


def test_earlier_dishes_that_cannot_be_checked_now_are_never_presented(mcp_server, genie, shop_user, monkeypatch):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)

    def unreadable(*_a, **_k):
        raise RuntimeError("database unavailable")
    monkeypatch.setattr(freshness, "evaluate", unreadable)
    genie.push(Say(held["text"]), Say(held["text"]))
    r = c.send("which one is best?", conversation_id=cid)
    assert r.done["status"] == "completed" and "Shall I add" not in r.text and "₹286" not in r.text
    assert "could not be re-checked against your current settings" in r.text


def test_an_unchanged_follow_up_is_not_searched_again(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    before = len(genie.requests)
    genie.push(Say(f"The {held['first'][0]} from {held['first'][1]} is the top-rated one."))
    r = c.send("Which one is better?", conversation_id=cid)
    assert len(genie.requests) - before == 1 and not started(r) and r.text == f"The {held['first'][0]} from {held['first'][1]} is the top-rated one."


# ============================================================================================ B. history stays history
def test_what_did_you_recommend_earlier_is_answered_as_history_and_labelled(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    profile(c, allergens=["egg"])
    answer = f"Earlier I recommended {held['first'][0]} from {held['first'][1]}."
    before = len(genie.requests)
    genie.push(Say(answer))
    r = c.send("What did you recommend earlier?", conversation_id=cid)
    assert len(genie.requests) - before == 1 and not started(r)  # no correction and no search: history may be told
    assert r.text.startswith(answer)
    assert r.text.endswith(f"Those were earlier suggestions, not current recommendations. With your current settings they no longer fit: {held['first'][0]} lists egg, "
                           "which your profile asks me to avoid. I won't offer to add them.")


def test_a_historical_answer_never_offers_an_ineligible_dish(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    profile(c, allergens=["egg"])
    dish, rest = held["first"]
    genie.push(Say(f"Earlier I recommended {dish} from {rest}. Shall I add the {dish} from {rest}?"))
    r = c.send("Which dishes did you suggest before?", conversation_id=cid)
    assert "Shall I add" not in r.text and "I won't offer to add them." in r.text
    genie.push(calls(("add_to_cart", {"dish_id": EGG_LARGE, "quantity": 1})), Say("Done."))
    c.send("yes", conversation_id=cid)
    assert snapshot(shop_engine, user.id)["items"] == []


def test_historical_messages_and_cards_are_never_rewritten(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid, held = first_turn(mcp_server, genie, user)
    before = c.get(f"/api/chat/conversations/{cid}").json()["messages"][:2]
    profile(c, allergens=["egg"], city="Hyderabad")
    genie.push(Say(held["text"]), Say(held["text"]))
    c.send(ASK, conversation_id=cid)
    after = c.get(f"/api/chat/conversations/{cid}").json()["messages"]
    assert after[:2] == before and before[1]["text"] == held["text"]  # the first reply, its cards and its trace exactly as they were
    assert len(after) == 4


# ============================================================================================ C. no unrequested diet, truthful sources
def test_an_egg_allergy_in_the_chat_never_imposes_a_vegetarian_filter(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=["peanut"])
    c = client(mcp_server, user)
    genie.push(call("search_restaurants", dish="egg fried rice", max_dish_price=500, diet="veg", exclude_allergens=["egg"]),
               Say("Would you like Schezwan Fried Rice instead?"))
    r = c.send("I need egg fried rice under 500, with egg allergy.")
    assert all("diet" not in s["arguments"] for s in started(r))  # the model's own "veg" is dropped from the search AND from the related search
    assert r.text.startswith("I won't recommend “egg fried rice”: it lists egg, which you told me in this chat to avoid.")
    assert "vegetarian" not in r.text.lower()
    row = conv_row(shop_engine, r.conversation_id)
    assert row.request_diet is None and row.session_allergens == ["egg"]  # nothing the model passed became a stored chat preference


@pytest.mark.parametrize("message, expected", [("vegetarian fried rice please", "veg"), ("Jain fried rice please", "jain"), ("eggetarian fried rice please", "eggetarian")])
def test_an_explicit_vegetarian_or_jain_request_still_narrows_the_search(mcp_server, genie, shop_user, message, expected):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    genie.push(call("search_restaurants", dish="fried rice"), Say("Here are some."))
    r = client(mcp_server, user).send(message)
    assert started(r)[0]["arguments"]["diet"] == expected


@pytest.mark.parametrize("stored, said, phrase", [
    ([], "I'm allergic to egg. Egg fried rice under 500 please.", "which you told me in this chat to avoid"),
    (["egg"], "Egg fried rice under 500 please.", "which your profile asks me to avoid"),
    (["egg"], "I'm allergic to egg. Egg fried rice under 500 please.", "which both your profile and this chat ask me to avoid"),
])
def test_the_explanation_names_where_each_restriction_comes_from(mcp_server, genie, shop_user, stored, said, phrase):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=stored)
    genie.push(call("search_restaurants", dish="egg fried rice", max_dish_price=500), Say("Would you like an alternative?"))
    r = client(mcp_server, user).send(said)
    assert r.text.startswith(f"I won't recommend “egg fried rice”: it lists egg, {phrase}.")


def test_mixed_and_dietary_sources_are_each_named_with_their_own_source():
    sources = search_diagnosis.allergen_sources({"egg", "soy"}, profile={"soy"}, chat={"egg"})
    assert sources == {"egg": "chat", "soy": "profile"}
    lead = search_diagnosis.lead_text({"cause": "restriction", "requested": "egg fried rice", "allergens": ["egg", "soy"], "allergen_sources": sources},
                                      related_total=None, related_term=None, city=None)
    assert lead.startswith("I won't recommend “egg fried rice”: it lists egg, which you told me in this chat to avoid, and soy, which your profile asks me to avoid.")
    both = {"veg_types": ["egg"], "diet_source": "both", "diet": "jain", "chat_diet": "jain", "profile_diet": "veg"}
    assert search_diagnosis.diet_clause(both) == "it is egg-based, which does not fit the Jain preference from this chat or the vegetarian preference from your profile"
    same = {"veg_types": ["nonveg"], "diet_source": "both", "diet": "veg", "chat_diet": "veg", "profile_diet": "veg"}
    assert search_diagnosis.diet_clause(same) == "it is non-vegetarian, which does not fit the vegetarian preference from your profile and this chat"


def test_the_model_is_told_where_each_restriction_comes_from(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=["peanut"])
    seen = {}
    genie.push(call("search_restaurants", dish="fried rice", max_dish_price=500), lambda rec: (seen.update(r=last_result(rec, "search_restaurants")), Say("ok"))[1])
    client(mcp_server, user).send("I'm allergic to egg, show me fried rice under 500")
    assert seen["r"]["result"]["restrictions_applied"] == {"from_profile": {"diet": "nonveg", "allergens": ["peanut"], "delivery_city": "Bengaluru"},
                                                           "from_this_chat": {"diet": None, "allergens": ["egg"], "total_budget_inr": "500.00"}}


def test_a_model_sentence_that_misattributes_a_restriction_is_removed(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=["peanut"])
    genie.push(call("search_restaurants", dish="schezwan fried rice"),
               Say("Since your profile lists an egg allergy and you are vegetarian, I kept to egg-free dishes. Schezwan Fried Rice from Royal Co 19 looks good."))
    r = client(mcp_server, user).send("I'm allergic to egg, show me schezwan fried rice")
    assert r.text == "Schezwan Fried Rice from Royal Co 19 looks good."


def test_a_price_the_model_gets_wrong_is_corrected_from_the_data(mcp_server, genie, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    genie.push(call("search_restaurants", dish="egg fried rice", max_dish_price=500),
               Say("Egg Fried Rice from Urban Point 115 costs ₹199. Egg Fried Rice (Large) from Royal Co 19 is ₹250, a good pick.\nShall I add one?"))
    r = client(mcp_server, user).send(ASK)
    # Urban Point 115's "Egg Fried Rice" is ₹272; Royal Co 19 has two "Egg Fried Rice (Large)", at ₹228 and ₹286. The layout of the reply is kept.
    assert r.text == ("Egg Fried Rice from Urban Point 115 costs ₹272.00. Egg Fried Rice (Large) from Royal Co 19 is ₹228.00 or ₹286.00, a good pick.\n"
                      "Shall I add one?")


def test_the_mcp_search_result_itself_is_unchanged(mcp_server, shop_user):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    result = ok(mcp_call(mcp_server, token_of(user), "search_restaurants", dish="egg fried rice"))
    assert "restrictions_applied" not in result and set(result) == {"results", "total", "limit", "offset", "applied"}  # the Genie-only addition never reaches MCP


# ============================================================================================ D. a diet stated in the chat binds every path
def jain_chat(server, genie, user):
    c = client(server, user)
    genie.push(Say("Noted: Jain only."))
    r = c.send("Jain only please")
    return c, r.conversation_id


def test_jain_in_the_chat_blocks_genie_adds_and_replacements(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid = jain_chat(mcp_server, genie, user)
    genie.push(calls(("add_to_cart", {"dish_id": SCHEZWAN, "quantity": 1})), Say("Added."))
    r = c.send("add schezwan fried rice", conversation_id=cid)
    assert codes(r) == ["SESSION_DIET_CONFLICT"] and snapshot(shop_engine, user.id)["items"] == []
    genie.push(calls(("add_to_cart", {"dish_id": JAIN_LEMON, "quantity": 1})), Say("Added a lemon rice."))
    assert not codes(c.send("add lemon rice (regular)", conversation_id=cid))  # a Jain dish is still fine
    genie.push(calls(("replace_item", {"old_dish_id": JAIN_LEMON, "new_dish_id": NOT_JAIN_SAME_PLACE})), Say("Swapped."))
    swap = c.send("replace the lemon rice with the mysore masala dosa", conversation_id=cid)  # vegetarian, same restaurant, but not Jain-friendly
    assert codes(swap) == ["SESSION_DIET_CONFLICT"] and snapshot(shop_engine, user.id)["items"] == [(JAIN_LEMON, 1)]


def test_jain_in_the_chat_blocks_the_chats_add_button_and_marks_its_cards(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid = jain_chat(mcp_server, genie, user)
    add = httpx.post(f"{mcp_server.base}/api/cart/items", json={"dish_id": EGG_URBAN, "quantity": 1, "conversation_id": cid}, headers=c.headers)
    assert add.status_code == 409 and add.json()["detail"]["code"] == "DIET_VIOLATION" and add.json()["detail"]["details"]["source"] == "conversation"
    assert snapshot(shop_engine, user.id)["items"] == []
    status = c.get(f"/api/restaurants/dish-status?ids={EGG_URBAN},{JAIN_LEMON}&conversation_id={cid}").json()["dishes"]
    assert [(d["dish_id"], d["orderable"]) for d in status] == [(EGG_URBAN, False), (JAIN_LEMON, True)]
    assert status[0]["reason"]["message"] == "Egg Fried Rice does not fit the Jain diet you asked for in this chat."


def test_vegetarian_in_the_chat_blocks_the_add_button_and_genie_adds_of_egg_dishes(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c = client(mcp_server, user)
    genie.push(Say("Noted: vegetarian only."))
    cid = c.send("vegetarian only please").conversation_id
    assert conv_row(shop_engine, cid).request_diet == "veg"
    add = httpx.post(f"{mcp_server.base}/api/cart/items", json={"dish_id": EGG_URBAN, "quantity": 1, "conversation_id": cid}, headers=c.headers)
    assert add.status_code == 409 and add.json()["detail"]["code"] == "DIET_VIOLATION"
    assert add.json()["detail"]["message"] == "Egg Fried Rice does not fit the vegetarian diet you asked for in this chat."
    genie.push(calls(("add_to_cart", {"dish_id": EGG_URBAN, "quantity": 1})), Say("Added."))
    assert codes(c.send("add egg fried rice", conversation_id=cid)) == ["SESSION_DIET_CONFLICT"]
    assert snapshot(shop_engine, user.id)["items"] == []
    genie.push(calls(("add_to_cart", {"dish_id": SCHEZWAN, "quantity": 1})), Say("Added a schezwan fried rice."))
    assert not codes(c.send("add schezwan fried rice", conversation_id=cid))  # vegetarian, so it fits
    assert snapshot(shop_engine, user.id)["items"] == [(SCHEZWAN, 1)]


def test_a_cart_that_breaks_the_chat_diet_is_never_previewed_or_placed(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=SCHEZWAN, quantity=1))  # added outside the chat, before Jain was asked for
    c, cid = jain_chat(mcp_server, genie, user)
    r = c.send("checkout", conversation_id=cid)
    assert r.text == "I can't prepare this order: Schezwan Fried Rice does not fit the Jain diet you asked for in this chat. Please remove or replace it first."
    assert not r.of("confirmation_required") and snapshot(shop_engine, user.id)["orders"] == 0
    # placement re-checks it too: a preview made BEFORE the diet was stated can never be approved afterwards
    c2 = client(mcp_server, user)
    preview = c2.send("checkout")
    assert preview.of("confirmation_required")
    mcp_server.app.state.genie.store._items[preview.conversation_id].request_diet = "jain"  # as if the chat had just said "Jain only"
    placed = c2.send("yes", conversation_id=preview.conversation_id)
    assert "I can't place this order" in placed.text and snapshot(shop_engine, user.id)["orders"] == 0


def test_a_chat_allergy_blocks_a_replacement_too(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id="D0005", quantity=1))  # Idli Sambar, Chaat Hub 1: no listed allergens
    c = client(mcp_server, user)
    genie.push(Say("Noted."))
    cid = c.send("I'm allergic to gluten").conversation_id
    genie.push(calls(("replace_item", {"old_dish_id": "D0005", "new_dish_id": "D0003"})), Say("Swapped."))
    r = c.send("replace the idli sambar with the rava upma", conversation_id=cid)  # Rava Upma, same restaurant, lists gluten
    assert codes(r) == ["SESSION_ALLERGEN_CONFLICT"] and snapshot(shop_engine, user.id)["items"] == [("D0005", 1)]


def test_a_chat_diet_stated_after_the_preview_stops_the_order(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=SCHEZWAN, quantity=1))
    c = client(mcp_server, user)
    preview = c.send("checkout")
    assert preview.of("confirmation_required")
    genie.push(Say("Noted: Jain only."))
    c.send("Jain only please", conversation_id=preview.conversation_id)  # stated AFTER the preview
    genie.push(Say("Nothing is pending."))
    c.send("", conversation_id=preview.conversation_id, approval={"approval_id": preview.approval_id, "decision": "approve"})
    again = c.send("checkout", conversation_id=preview.conversation_id)
    assert snapshot(shop_engine, user.id)["orders"] == 0 and not again.of("confirmation_required")
    assert again.text == "I can't prepare this order: Schezwan Fried Rice does not fit the Jain diet you asked for in this chat. Please remove or replace it first."


def test_other_chats_plain_rest_and_mcp_are_unaffected(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, _ = jain_chat(mcp_server, genie, user)
    genie.push(Say("Hello!"))
    other = c.send("hi")  # another conversation of the same user, no diet stated
    add = httpx.post(f"{mcp_server.base}/api/cart/items", json={"dish_id": EGG_URBAN, "quantity": 1, "conversation_id": other.conversation_id}, headers=c.headers)
    assert add.status_code == 200
    assert httpx.post(f"{mcp_server.base}/api/cart/items", json={"dish_id": EGG_URBAN, "quantity": 1}, headers=c.headers).status_code == 200  # plain REST: as before
    ok(mcp_call(mcp_server, token_of(user), "add_to_cart", dish_id=EGG_URBAN, quantity=1))  # external MCP: as before
    assert snapshot(shop_engine, user.id)["items"] == [(EGG_URBAN, 3)]


def test_another_users_chat_cannot_be_used_to_read_or_apply_restrictions(mcp_server, genie, shop_user):
    owner, intruder = shop_user(city="Bengaluru"), shop_user(city="Bengaluru")
    _, cid = jain_chat(mcp_server, genie, owner)
    other = client(mcp_server, intruder)
    assert other.get(f"/api/restaurants/dish-status?ids={EGG_URBAN}&conversation_id={cid}").status_code == 404
    add = httpx.post(f"{mcp_server.base}/api/cart/items", json={"dish_id": EGG_URBAN, "quantity": 1, "conversation_id": cid}, headers=other.headers)
    assert add.status_code == 404 and add.json()["detail"]["code"] == "CONVERSATION_NOT_FOUND"


def test_the_chat_diet_survives_a_restart(mcp_server, genie, shop_user, shop_engine):
    user = shop_user(city="Bengaluru", diet="nonveg", allergens=[])
    c, cid = jain_chat(mcp_server, genie, user)
    assert conv_row(shop_engine, cid).request_diet == "jain"
    new, _ = restart(mcp_server, [calls(("add_to_cart", {"dish_id": SCHEZWAN, "quantity": 1})), Say("Added.")])
    try:
        r = ChatClient(new, token_of(user)).send("add schezwan fried rice", conversation_id=cid)
        assert codes(r) == ["SESSION_DIET_CONFLICT"] and snapshot(shop_engine, user.id)["items"] == []
    finally:
        new.stop()


# ============================================================================================ E. the deterministic pieces
INDEX = NameIndex(restaurants=["Royal Co 19", "Urban Point 115"], dishes=["Egg Fried Rice (Large)", "Schezwan Fried Rice", "Egg Fried Rice"])


@pytest.mark.parametrize("text, history", [("What did you recommend earlier?", True), ("Which dishes did you suggest before?", True), ("remind me of the earlier options", True),
                                           ("Can you show me egg fried rice?", False), ("Show me biryani before adding anything.", False), ("Show me egg fried rice under 500.", False)])
def test_history_questions_are_told_apart_from_requests(text, history):
    assert freshness.is_history_question(text) is history


@pytest.mark.parametrize("text, asked", [("Search again for egg fried rice using my current allergy preferences", True), ("look again please", True), ("what about now?", True),
                                         ("show me the cart again", False), ("try again", False), ("add it again", False), ("Show me egg fried rice", False)])
def test_explicit_requests_for_a_new_search(text, asked):
    assert freshness.asks_fresh_search(text) is asked


def test_a_repeat_is_the_same_request_and_a_rerun_copies_no_stale_filter():
    last = {"dish": "egg fried rice", "max_dish_price": 500, "city": "Bengaluru"}
    assert freshness.repeats("Show me egg fried rice under 500.", last) and not freshness.repeats("show me biryani", last) and not freshness.repeats("hi", None)
    assert freshness.last_search_args({"dish": "x", "diet": "veg", "exclude_allergens": ["egg"], "limit": 3}) == {"dish": "x", "limit": 3}
    assert freshness.rerun_args(last, "egg fried rice again", None) == {"dish": "egg fried rice", "max_dish_price": 500}  # the profile's city applies now
    assert freshness.rerun_args(last, "egg fried rice in Bengaluru", 300) == {"dish": "egg fried rice", "city": "Bengaluru"}  # the stated budget is re-applied


@pytest.mark.parametrize("text, same", [
    ("Show me egg fried rice under 500.", True), ("Search again for egg fried rice using my current allergy preferences", True), ("search again please", True),
    ("what about now?", True), ("I need egg fried rice under 500, with egg allergy.", True), ("search again, I'm allergic to prawns now", True),
    ("Show me egg fried rice in Bengaluru", True), ("search again for biryani", False), ("search again in Hyderabad", False),
    ("egg fried rice and paneer tikka", False), ("show me egg fried rice from Royal Co 19", False), ("search again for crab", False)])
def test_the_system_only_ever_re_runs_the_same_request(text, same):
    assert freshness.same_request(text, {"dish": "egg fried rice", "max_dish_price": 500}, city="Bengaluru") is same


def test_a_re_run_never_replays_an_old_restriction_even_from_a_saved_conversation():
    saved = {"dish": "egg fried rice", "diet": "veg", "exclude_allergens": ["peanut"], "jain_only": True, "city": "Pune", "max_dish_price": 300}  # e.g. an altered row
    assert freshness.rerun_args(saved, "egg fried rice again", None) == {"dish": "egg fried rice", "max_dish_price": 300}
    assert freshness.rerun_args(saved, "egg fried rice in Pune", 250) == {"dish": "egg fried rice", "city": "Pune"}
    assert freshness.rerun_args("not a dict", "again", None) == {}


def test_mentions_tell_options_from_unavailability_and_history():
    text = ("Egg Fried Rice (Large) from Royal Co 19 is great. Egg Fried Rice is not available. Earlier I recommended Schezwan Fried Rice.\n"
            "Shall I add the Egg Fried Rice from Urban Point 115?")
    found = [(m.name, m.presented, m.offer, m.restaurants) for m in freshness.dish_mentions(text, INDEX)]
    assert found == [("Egg Fried Rice (Large)", True, False, ["Royal Co 19"]), ("Egg Fried Rice", False, False, []), ("Schezwan Fried Rice", False, False, []),
                     ("Egg Fried Rice", True, True, ["Urban Point 115"])]


def test_reasons_are_grouped_and_attributed():
    a, b = freshness.Mention("Egg Fried Rice (Large)", 0, [], False, True), freshness.Mention("Egg Fried Rice", 1, [], False, True)
    egg = {"kind": "allergen", "sources": {"egg": "profile"}}
    assert freshness.describe([(a, egg), (b, egg)]) == "Egg Fried Rice (Large) and Egg Fried Rice: each lists egg, which your profile asks me to avoid"
    assert freshness.reason_text({"kind": "budget", "price": "286", "budget": "250"}) == "it costs ₹286, above your ₹250 budget"
    assert freshness.reason_text({"kind": "city", "restaurant": "Royal Co 19", "city": "Hyderabad"}) == "it is from Royal Co 19, which is not in your current delivery city (Hyderabad)"


def test_misattribution_is_detected_only_when_the_source_is_really_wrong():
    rs = freshness.Restrictions(diet="nonveg", allergens={"peanut"}, city="Bengaluru", chat_allergens={"egg"})
    assert freshness.misattributed("Since your profile lists an egg allergy, I removed egg dishes.", rs)
    assert freshness.misattributed("As you mentioned your peanut allergy, I avoided peanuts.", rs)
    assert freshness.misattributed("Because you are vegetarian, I kept to veg dishes.", rs)
    assert not freshness.misattributed("Your profile lists a peanut allergy, so I avoided peanuts.", rs)
    assert not freshness.misattributed("You told me in this chat about your egg allergy.", rs)
    assert not freshness.misattributed("Here are your veg options.", rs)


def test_only_a_wrong_price_for_one_named_dish_is_changed():
    def one(name, *rests):
        return [freshness.Mention(name, 0, list(rests), False, True)]
    urban, at_urban = one("Egg Fried Rice", "Urban Point 115"), [({Decimal("272.00"), Decimal("409.00")}, {Decimal("272.00")})]  # its "(Special)" is ₹409

    def fixed(text, typed="", mentions=urban, prices=at_urban):
        return freshness.with_supported_prices(text, mentions, prices, typed)
    assert fixed("Egg Fried Rice from Urban Point 115 costs INR 199! It is tasty.") == "Egg Fried Rice from Urban Point 115 costs ₹272.00! It is tasty."
    sizes = [({Decimal("286"), Decimal("228")}, {Decimal("286"), Decimal("228")})]
    assert fixed("It's Egg Fried Rice (Large) at Royal Co 19 for ₹250.", mentions=one("Egg Fried Rice (Large)", "Royal Co 19"), prices=sizes) == \
        "It's Egg Fried Rice (Large) at Royal Co 19 for ₹228.00 or ₹286.00."
    for kept, typed in [("Egg Fried Rice from Urban Point 115 is ₹272.", ""), ("Egg Fried Rice from Urban Point 115 is ₹409 (the special).", ""),
                        ("2 x Egg Fried Rice from Urban Point 115 for ₹544.", ""), ("Egg Fried Rice from Urban Point 115 fits under ₹300.", ""),
                        ("Egg Fried Rice from Urban Point 115 is around ₹250.", ""), ("Egg Fried Rice from Urban Point 115 is within your ₹400 budget.", ""),
                        ("Urban Point 115 has Egg Fried Rice from ₹199.", ""), ("Egg Fried Rice from Urban Point 115 for ₹350?", "egg fried rice for 350 please")]:
        assert fixed(kept, typed) == kept  # real prices and quantities of them, budgets, approximations, minimums and amounts the user typed
    assert fixed("2 x Egg Fried Rice from Urban Point 115 for ₹600.\nEnjoy!") == "Enjoy!"  # a wrong total is never "corrected" into a unit price
    two = [freshness.Mention("Egg Fried Rice", 0, [], False, True), freshness.Mention("Schezwan Fried Rice", 0, [], False, True)]
    assert fixed("Egg Fried Rice and Schezwan Fried Rice are ₹100.", mentions=two, prices=at_urban * 2) == "Egg Fried Rice and Schezwan Fried Rice are ₹100."
    assert fixed("Egg Fried Rice from Urban Point 115 is ₹100.", prices=[(set(), set())]) == "Egg Fried Rice from Urban Point 115 is ₹100."  # nothing known


# ============================================================================================ F. on real PostgreSQL (guarded; skipped unless TEST_DATABASE_URL is set)
@pytest.mark.pg
def test_on_postgresql_the_saved_basis_survives_a_restart_and_the_repeat_is_searched_again(pg):
    from datetime import timedelta

    from app.auth.tokens import create_access_token
    from tests.agent_support import FakeLlm
    from tests.mcp_support import McpServer
    from tests.pg_common import make_user

    uid = make_user(pg, city="Bengaluru", diet="nonveg")
    token = create_access_token(uid, timedelta(minutes=30))
    server, fake, held = McpServer(pg).start(), FakeLlm(), {}
    try:
        server.app.state.genie.set_llm(fake)
        c = ChatClient(server, token)
        fake.push(call("search_restaurants", dish="egg fried rice", max_dish_price=500), stale_from_first_search(held))
        cid = c.send(ASK).conversation_id
        profile(c, allergens=["egg"])
    finally:
        server.stop()
    with pg() as s:  # the basis and the last search are a JSON round trip on PostgreSQL
        context = s.scalars(select(ConversationRow).where(ConversationRow.id == cid)).one().context
    assert context["results_basis"] == {"allergens": [], "diet": "nonveg", "city": "Bengaluru", "chat_allergens": [], "chat_diet": None, "chat_budget": "500.00"}
    assert context["last_search"] == {"dish": "egg fried rice", "max_dish_price": 500}
    new, again = McpServer(pg).start(), FakeLlm()
    try:
        new.app.state.genie.set_llm(again)
        again.push(Say(held["text"]), Say(held["text"]))  # after the restart the careless model answers from the restored history
        r = ChatClient(new, token).send(ASK, conversation_id=cid)
        assert started(r)[0]["initiated_by"] == "fallback" and "it lists egg, which your profile asks me to avoid" in r.text and "Shall I add" not in r.text
    finally:
        new.stop()
