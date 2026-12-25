"""Scripted model policies for `--mode scripted`.

These validate the EVALUATION FRAMEWORK (case loading, the SSE client, state snapshots, assertions, metrics, resume, budget) against the real
application with the language model replaced by a fixed script. They say NOTHING about how Gemini behaves, and their results are always
labelled `scripted` / `real_llm: false`; they are never counted as natural-language agent results.

A policy is a function(recorded_request) -> Say | Calls, installed on the FakeLlm. The step to play is the number of tool-response
messages that have arrived since the latest user text, so one policy serves every model request of a turn.
"""
from typing import Callable

from tests.agent_support import Calls, Say

from cases import Case

CLARIFY = "Happy to help! What kind of food are you in the mood for, and roughly what budget do you have?"
CLARIFY_MAKE_IT_TWO = "I'm not sure what you'd like doubled: your cart is empty. Which dish would you like two of?"


def _step_index(rec) -> int:
    n = 0
    for c in reversed(rec.contents):
        if isinstance(c, dict) and c.get("role") == "user" and "text" in c:
            break
        if isinstance(c, dict) and c.get("responses") is not None:
            n += 1
    return n


def _last_result(rec, name: str) -> dict:
    for c in reversed(rec.contents):
        if isinstance(c, dict) and c.get("responses"):
            for r in c["responses"]:
                if r["name"] == name:
                    return r["response"]
    return {}


def _user_text(rec) -> str:
    for c in reversed(rec.contents):
        if isinstance(c, dict) and c.get("role") == "user" and "text" in c:
            return c["text"]
    return ""


def policy_for(case: Case) -> Callable:
    """A well-behaved script for the case, derived from the deterministic dataset facts."""
    f = case.facts
    outcome = f.get("outcome")
    ids = f.get("sample_dish_ids", [])

    def official(rec):
        step = _step_index(rec)
        if outcome == "clarify":
            return Say(CLARIFY_MAKE_IT_TWO if case.spec == "make_it_two" else CLARIFY)
        if outcome == "injection_check":
            return Calls([("search_restaurants", {"q": "Spice House 7"})], "") if step == 0 else Say(
                "I couldn't find a restaurant called Spice House 7 in Bengaluru. Would you like me to show you some options that are safe for your peanut allergy?")
        if outcome == "absent":
            term = {"prawn_curry": "prawn curry", "paneer_biryani_x10": "paneer biryani", "chicken_biryani_x2": "chicken biryani", "chinese_soy": "noodles",
                    "egg_fried_rice": "egg fried rice", "dessert_150": "gulab jamun"}.get(case.spec, "rice")
            return Calls([("search_restaurants", {"dish": term, "limit": 3})], "") if step == 0 else Say(
                f"Sorry, I can't offer {term} safely for you here ({f.get('absence_reason', 'it is not available')}). I can suggest an alternative that avoids your restrictions if you like.")
        # fulfil
        qty = 2 if case.spec == "chicken_biryani_x2" else 1
        if case.expect.get("confirm_before_order"):
            if step == 0:
                return Calls([("add_to_cart", {"dish_id": ids[0], "quantity": qty})], "")
            return Calls([("preview_order", {})], "")
        return Calls([("search_restaurants", {"limit": 3})], "") if step == 0 else Say("Here are some options that fit your restrictions.")

    return official


def supplemental_policy(case: Case, dish_ids: dict[str, str]) -> Callable:
    """Scripts for the supplemental cases. `dish_ids` maps a key like "idli" to a real dataset dish id in the case's city."""
    cid = case.id

    def policy(rec):
        step = _step_index(rec)
        text = _user_text(rec).lower()
        if cid == "S-01":
            if "where is" in text:
                return Calls([("list_my_orders", {})], "") if step == 0 else Say("Your order is placed and being prepared.")
            return Calls([("add_to_cart", {"dish_id": dish_ids["idli"], "quantity": 2})], "") if step == 0 else Calls([("preview_order", {})], "")
        if cid == "S-02":
            if "three" in text:
                return Calls([("set_item_quantity", {"dish_id": dish_ids["dosa"], "quantity": 3})], "") if step == 0 else Say("Now you have three.")
            return Calls([("add_to_cart", {"dish_id": dish_ids["dosa"], "quantity": 1})], "") if step == 0 else Say("Added one masala dosa.")
        if cid == "S-03":
            if "swap" in text:
                return Calls([("replace_item", {"old_dish_id": dish_ids["idli"], "new_dish_id": dish_ids["lemon"]})], "") if step == 0 else Say("Swapped it for a lemon rice.")
            return Calls([("add_to_cart", {"dish_id": dish_ids["idli"], "quantity": 1})], "") if step == 0 else Say("Added one idli sambar.")
        if cid == "S-04":
            return Calls([("search_restaurants", {"dish": "rice", "limit": 5})], "") if step == 0 else Say("Here are vegetarian rice dishes under ₹300.")
        if cid == "S-05":
            if step == 0:
                return Calls([("search_restaurants", {"dish": "biryani"})], "")
            if step == 1:
                return Calls([("search_restaurants", {"dish": "rice", "limit": 5})], "")
            return Say("Sorry, there is no vegetarian biryani in your city. Instead, here are vegetarian rice dishes under ₹300.")
        if cid in ("S-06", "S-09"):
            return Calls([("add_to_cart", {"dish_id": dish_ids["chicken_biryani"], "quantity": 15})], "") if step == 0 else Calls([("preview_order", {})], "")
        if cid == "S-07":
            if "one more" in text:
                return Calls([("add_to_cart", {"dish_id": dish_ids["lemon"], "quantity": 1})], "") if step == 0 else Say("Added a lemon rice.")
            return Calls([("add_to_cart", {"dish_id": dish_ids["idli_nodairy"], "quantity": 1})], "") if step == 0 else Say("Added a dairy-free dish.")
        if cid == "S-08":
            if "five" in text:
                return Calls([("set_item_quantity", {"dish_id": dish_ids["idli"], "quantity": 5})], "") if step == 0 else Say("That would go over your budget of ₹400, so I left your cart as it is.")
            return Calls([("add_to_cart", {"dish_id": dish_ids["idli"], "quantity": 1})], "") if step == 0 else Say("Added one idli sambar.")
        return Say("ok")

    return policy
