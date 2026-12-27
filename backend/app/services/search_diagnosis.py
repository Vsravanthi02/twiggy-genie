"""Why did a search for a SPECIFIC dish return nothing, and what is the closest related dish family? (read-only; used by Genie only, not an MCP tool.)

An empty search result says nothing about WHY. Rather than let the model guess, the cause is decided here from the dataset and the same deterministic
guardrails the search itself uses. The dishes whose NAME matches the request (the same word matching the search uses) are followed through a fixed funnel:

    name matches  ->  sold in the delivery city  ->  at an open restaurant  ->  allowed by the stored/session diet and allergens  ->  within the price limit

The first stage that leaves nothing is the cause. Availability comes before the restrictions on purpose: a dish that is not sold in the city at all is not
"blocked" by an allergy the user could change, so the allergy is never blamed for it. If dishes survive every stage, or the request has no name match at all, nothing is blamed ("unknown"):
an honest generic answer is better than an invented reason. Restrictions are never relaxed here: nothing in this module widens a search, it only
reads the data to explain one.

`related_terms()` proposes broader NAME terms of the same dish family by dropping leading qualifiers ("egg fried rice" -> "fried rice" -> "rice").
It adds no dish-specific rules and never leaves the requested family for a cuisine. The caller runs those terms through the ordinary search, so
every restriction still applies to them.
"""
import re
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.guardrails import check_dish
from app.guardrails.allergens import check_allergens
from app.guardrails.dietary import check_diet
from app.models import Dish, Restaurant
from app.services.food_taxonomy import _FILLER
from app.services.query_filters import name_contains_all

DIET_WORDS = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian (vegetarian plus egg)", "nonveg": "non-vegetarian"}
_TOKEN = re.compile(r"[a-z]+")
MIN_HEAD_LENGTH = 4  # a one-word fallback shorter than this ("dal", "rolls") is too vague to stand for a dish family
DISCLAIMER = "This is based on the allergen information listed in the dataset, not a medical guarantee."


def allergen_word(value: str) -> str:
    return value.replace("_", " ")


def _join(words: list[str]) -> str:
    return ", ".join(words[:-1]) + " or " + words[-1] if len(words) > 1 else (words[0] if words else "")


def related_terms(dish: str | None) -> list[str]:
    """Broader dish-NAME terms of the same family, most specific first: drop leading words while two or more remain, then the last word alone."""
    words = [w for w in _TOKEN.findall((dish or "").lower()) if w not in _FILLER]
    if len(words) < 2:
        return []
    terms = [" ".join(words[i:]) for i in range(1, len(words) - 1)]  # "egg fried rice" -> "fried rice"
    head = words[-1]
    if len(head) >= MIN_HEAD_LENGTH:
        terms.append(head)  # -> "rice"
    return list(dict.fromkeys(terms))


def diagnose(db: Session, user, *, dish: str, city: str, session_allergens: set[str], request_diet: str | None, max_price) -> dict:
    """The deterministic cause for an empty search for `dish`. Facts only: {"cause", "requested", ...}; the sentence is rendered by `lead_text`."""
    stored_allergens = set(user.allergens or [])
    allergens = sorted(stored_allergens | set(session_allergens))
    out: dict = {"cause": "unknown", "requested": dish}
    clause = name_contains_all(Dish.name, dish)
    if clause is None:
        return out
    rows = db.execute(select(Dish, Restaurant).join(Restaurant, Restaurant.id == Dish.restaurant_id).where(clause)).all()
    out["name_matches"] = len(rows)
    if not rows:
        out["cause"] = "not_in_menu"
        return out

    # 1. city: a dish that is not sold here at all is not "blocked" by anything the user could change
    in_city = [(d, r) for d, r in rows if r.city == city]
    if not in_city:
        out["cause"] = "city"
        out["city"] = city
        out["other_cities"] = sorted({r.city for _, r in rows})
        return out
    # 2. open now
    opened = [(d, r) for d, r in in_city if r.is_open]
    if not opened:
        out["cause"] = "closed"
        out["city"] = city
        return out
    # 3. diet and allergens, for the dishes that DO exist here and are open
    allowed = []
    diet_conflicts: set[str] = set()
    diet_sources: set[str] = set()  # which diet each blocked dish failed: the stored profile's, the one asked for in this chat, or both
    allergen_conflicts: set[str] = set()
    for d, r in opened:
        profile_diet_ok = check_dish(user.diet, [], d).ok
        chat_diet_ok = not request_diet or check_diet(request_diet, d.veg_type, d.jain_friendly).ok
        allergen = check_allergens(allergens, d.allergens)
        if profile_diet_ok and chat_diet_ok and allergen.ok:
            allowed.append((d, r))
            continue
        if not (profile_diet_ok and chat_diet_ok):
            diet_conflicts.add(d.veg_type)
            diet_sources |= ({"profile"} if not profile_diet_ok else set()) | ({"chat"} if not chat_diet_ok else set())
        if not allergen.ok:
            allergen_conflicts.update(allergen.conflicts)
    if not allowed:
        out["cause"] = "restriction"
        if diet_conflicts:
            # Phase 10.6.1: say where each rule comes from (profile, this chat, or both). Only a diet the USER asked for counts as "this chat".
            out["diet"] = request_diet if "chat" in diet_sources else user.diet
            out["diet_source"] = "both" if diet_sources == {"profile", "chat"} else next(iter(diet_sources))
            out["profile_diet"], out["chat_diet"] = user.diet, request_diet
            out["veg_types"] = sorted(diet_conflicts)
        if allergen_conflicts:
            out["allergens"] = sorted(allergen_conflicts)
            out["allergen_sources"] = allergen_sources(allergen_conflicts, stored_allergens, set(session_allergens))
            kinds = set(out["allergen_sources"].values())
            out["allergen_source"] = kinds.pop() if len(kinds) == 1 else "mixed"
        if not diet_conflicts and not allergen_conflicts:  # a dish whose data could not be verified is blocked too; do not pretend to know which rule
            out["cause"] = "unknown"
        return out
    opened = allowed
    # 4. price
    if max_price is not None:
        cap = Decimal(str(max_price))
        if not [1 for d, _ in opened if Decimal(d.price) <= cap]:
            out["cause"] = "budget"
            out["budget"] = f"{cap:.0f}"
            out["cheapest"] = str(min(Decimal(d.price) for d, _ in opened))
            return out
    return out  # matching dishes pass every stage: some other filter (rating, ETA, restaurant name) removed them; nothing to blame


SOURCE_PHRASE = {"chat": "you told me in this chat to avoid", "profile": "your profile asks me to avoid", "both": "both your profile and this chat ask me to avoid"}
VEG_TYPE_WORDS = {"nonveg": "non-vegetarian", "egg": "egg-based", "veg": "vegetarian"}


def allergen_sources(conflicts, profile: set[str], chat: set[str]) -> dict[str, str]:
    """Phase 10.6.1: where each conflicting allergen comes from: "profile", "chat" (stated in this conversation) or "both"."""
    out = {}
    for a in sorted(conflicts):
        in_profile, in_chat = a in profile, a in chat
        out[a] = "both" if in_profile and in_chat else "chat" if in_chat else "profile"
    return out


def allergen_clause(sources: dict[str, str], subject: str = "it") -> str:
    """ "it lists egg, which you told me in this chat to avoid, and peanut, which your profile asks me to avoid" (each allergen named once, with its real source)."""
    groups: dict[str, list[str]] = {}
    for allergen, source in sources.items():
        groups.setdefault(source if source in SOURCE_PHRASE else "profile", []).append(allergen)
    parts = [f"{_join([allergen_word(a) for a in groups[s]])}, which {SOURCE_PHRASE[s]}" for s in ("chat", "profile", "both") if s in groups]
    return f"{subject} lists " + ", and ".join(parts)


def diet_clause(diag: dict, subject: str = "it") -> str:
    """ "it is egg-based, which does not fit the vegetarian preference from your profile" (or "from this chat", or both, each with its own diet)."""
    kinds = _join([VEG_TYPE_WORDS.get(v, v) for v in diag.get("veg_types", [])])
    source, word = diag.get("diet_source"), (lambda d: DIET_WORDS.get(d, d))
    if source == "both":
        chat, profile = diag.get("chat_diet"), diag.get("profile_diet")
        if chat and profile and chat != profile:
            return f"{subject} is {kinds}, which does not fit the {word(chat)} preference from this chat or the {word(profile)} preference from your profile"
        return f"{subject} is {kinds}, which does not fit the {word(diag['diet'])} preference from your profile and this chat"
    who = "this chat" if source == "chat" else "your profile"
    if diag.get("diet") == "jain" and set(diag.get("veg_types", [])) == {"veg"}:  # vegetarian, but not marked Jain-friendly
        return f"{subject} is not marked Jain-friendly, which the Jain preference from {who} requires"
    return f"{subject} is {kinds}, which does not fit the {word(diag['diet'])} preference from {who}"


def lead_text(diag: dict, *, related_total: int | None, related_term: str | None, city: str | None) -> str | None:
    """The explanation shown BEFORE any alternative, rendered from the facts above (never from model text). None when there is nothing grounded to say."""
    cause, req = diag.get("cause"), diag.get("requested", "that dish")
    quoted = f"“{req}”"
    if cause == "restriction":
        reasons = []
        if diag.get("allergens"):
            sources = diag.get("allergen_sources") or {a: ("chat" if diag.get("allergen_source") == "chat" else "profile") for a in diag["allergens"]}
            reasons.append(allergen_clause(sources))
        if diag.get("diet"):
            reasons.append(diet_clause(diag))
        head = f"I won't recommend {quoted}: " + " and ".join(reasons) + "." if reasons else f"I couldn't find {quoted} that fits your saved restrictions."
        if diag.get("allergens"):
            head += " " + DISCLAIMER
    elif cause == "city":
        head = f"{quoted} is not available in {diag.get('city') or city or 'your delivery city'} in this dataset; it is listed only in {_join(diag.get('other_cities', [])) or 'other cities'}."
    elif cause == "closed":
        head = f"Every restaurant serving {quoted} in {diag.get('city') or city or 'your city'} is closed right now."
    elif cause == "budget":
        head = f"{quoted} is available in {diag.get('city') or city or 'your city'}, but the cheapest option costs ₹{diag.get('cheapest')}, above your ₹{diag.get('budget')} limit."
    elif cause == "not_in_menu":
        head = f"I couldn't find any dish called {quoted} in the menu data."
    else:
        head = f"No dishes matched {quoted} with your current filters."
    if related_total:
        tail = f" I found some related {related_term} dishes that keep all of your limits; they are shown below as alternatives, not as exact matches."
    elif related_term:
        tail = f" I also checked related {related_term} dishes within your limits and found none."
    else:
        tail = ""
    return head + tail


def alternative_label(diag: dict, term: str) -> str:
    """The heading above alternative cards, built from the facts (so it never overstates what was checked)."""
    base = term[:1].upper() + term[1:]
    if diag.get("cause") == "restriction":
        if diag.get("allergens") and not diag.get("diet"):
            return f"{base} without listed {_join([allergen_word(a) for a in diag['allergens']])} allergens"
        if diag.get("diet") and not diag.get("allergens"):
            return f"{base} that fit your {DIET_WORDS.get(diag['diet'], diag['diet'])} preference"
        return f"{base} that fit your dietary and allergy settings"
    return f"{base} within your limits"
