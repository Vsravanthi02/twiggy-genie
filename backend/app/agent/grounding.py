"""Deterministic reply checks that do not trust the model: no unverified dishes or restaurants, and no invented reason for an empty search.

* GROUNDING. Every restaurant or dish name (as spelled in the database) that the final reply mentions must have been returned by a tool in this
  conversation (a search, a menu, the cart, a preview, an order) or been typed by the user. Otherwise the model is shown the problem once and asked to
  rewrite; if it still does it, the offending sentences are dropped. This stops an "alternative" that nothing verified exists, and a hypothetical
  suggestion ("try gulab jamun") from being presented as if it were available.
* HONEST EMPTINESS. When every search in the turn returned nothing, nothing in the tool result says why, so the reply must not blame the user's allergy,
  diet or budget. The same one-rewrite-then-drop treatment applies.
No schema, MCP contract or safety rule changes: this only constrains what the assistant may SAY.
"""
import re
from dataclasses import dataclass
from typing import Any

import anyio.to_thread
from sqlalchemy import select

from app.models import Dish, Restaurant

CAUSE = re.compile(r"(?:because|due to|since|as)\b[^.!?\n]{0,60}\b(?:allerg\w*|diet\w*|vegetarian|jain|shellfish|egg|soy|gluten|dairy|peanut|tree nut|nuts?|budget)\b"
                   r"|\b(?:allerg\w*|dietary (?:profile|restriction|preference)s?)\b[^.!?\n]{0,40}\b(?:means?|prevents?|rules? out|excludes?|blocks?|cannot|can(?:'|’)?t)\b"
                   r"|\b(?:cannot|can(?:'|’)?t|can not|unable to) be ordered\b[^.!?\n]{0,40}\b(?:allerg\w*|diet\w*)", re.IGNORECASE)
NO_MATCH_TEXT = ("No dishes matched your current filters (your saved diet and allergy settings are always applied). "
                 "Would you like me to broaden the search, for example another cuisine or a higher budget?")


@dataclass
class NameIndex:
    restaurants: list[str]
    dishes: list[str]  # longest first, so "Chicken Biryani (Combo)" is matched before "Chicken Biryani"


def load_index(session_factory) -> NameIndex:
    with session_factory() as db:
        dishes = sorted({n for n in db.scalars(select(Dish.name))}, key=len, reverse=True)
        restaurants = sorted({n for n in db.scalars(select(Restaurant.name))}, key=len, reverse=True)
    return NameIndex(restaurants, dishes)


async def get_index(rt) -> NameIndex:
    if getattr(rt, "_name_index", None) is None:
        rt._name_index = await anyio.to_thread.run_sync(load_index, rt.get_session_factory())
    return rt._name_index


def collect_names(payload: Any, into: set[str]) -> None:
    """Names of every restaurant and dish that a tool result contains (they become mentionable)."""
    if isinstance(payload, dict):
        if ("dish_id" in payload or "restaurant_id" in payload) and isinstance(payload.get("name"), str):
            into.add(payload["name"].lower())
        for v in payload.values():
            collect_names(v, into)
    elif isinstance(payload, list):
        for v in payload:
            collect_names(v, into)


def mentioned(text: str, index: NameIndex) -> list[str]:
    low, found = text.lower(), []
    for n in index.restaurants:
        if n.lower() in low:
            found.append(n)
    remaining = low
    for n in index.dishes:
        if n.lower() in remaining:
            found.append(n)
            remaining = remaining.replace(n.lower(), " ")
    return found


def ungrounded(text: str, index: NameIndex, seen: set[str], user_text: str) -> list[str]:
    seen_blob, user = " | ".join(seen), user_text.lower()
    return [n for n in mentioned(text, index) if n.lower() not in seen_blob and n.lower() not in user]


GROUNDED_CAUSES = {"restriction", "budget"}  # causes the search diagnosis can prove from the data; the model may then mention them


def invents_a_cause(text: str, search_log: list[dict], tools_ran: list[str], diagnosed: bool = False) -> bool:
    """True when every search this turn was empty (and nothing else produced results) and the reply nevertheless blames allergy / diet / budget, unless the diagnosis proved it."""
    searched = [s for s in search_log if s]
    return not diagnosed and bool(searched) and all(s["total"] == 0 for s in searched) and "get_menu" not in tools_ran and bool(CAUSE.search(text))


def correction(bad_names: list[str], cause: bool) -> str:
    parts = []
    if bad_names:
        parts.append(f"your reply mentions {bad_names}, but no tool result in this conversation returned them (and the user did not name them). Do not mention dishes or restaurants "
                     "that tools did not return, not even as hypothetical suggestions to search for. Rewrite using only tool results; if there is no verified alternative, say so and ask whether to broaden the search.")
    if cause:
        parts.append("every search returned nothing and nothing tells you WHY, so do not blame the user's allergy, diet or budget. Say that no dishes matched the current filters and ask whether to broaden the search.")
    return "[system check] " + " Also: ".join(parts)


def drop_problem_sentences(text: str, bad_names: list[str], cause: bool) -> str:
    kept = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        low = sentence.lower()
        if any(n.lower() in low for n in bad_names) or (cause and CAUSE.search(sentence)):
            continue
        if sentence.strip():
            kept.append(sentence.strip())
    return "\n".join(kept).strip() or NO_MATCH_TEXT


# NEVER SUGGEST LOOSENING A SAFETY SETTING. The prompt forbids it; this removes such a sentence from the reply even if the model writes it (budget is not a safety setting).
RELAXATION = re.compile(
    r"\b(?:remov\w*|drop\w*|disabl\w*|turn(?:ing)? off|switch(?:ing)? off|ignor\w*|skip\w*|waiv\w*|relax\w*|lift\w*|clear\w*|chang\w*|updat\w*|edit\w*|adjust\w*)\b[^.!?\n]{0,50}"
    r"\b(?:allerg\w*|dietary (?:profile|restriction|preference|setting)s?|diet(?:ary)? setting|food restriction)\b", re.IGNORECASE)


def drop_safety_relaxation(text: str) -> str:
    if not RELAXATION.search(text):
        return text  # the common case: leave the reply (and its formatting) exactly as written
    kept = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip() and not RELAXATION.search(s)]
    return "\n".join(kept) if kept else "I can only suggest dishes that fit your saved diet and allergy settings."
