"""Phase 10.6.1: a recommendation must be FRESH and CURRENTLY eligible. Deterministic; nothing here trusts the model.

Earlier tool results stay in the model's context (the live history, or short digests after a restart), and the grounding check accepts any name a tool
returned earlier in the conversation. So a model could repeat an earlier "Egg Fried Rice" after the user added an egg allergy, without searching, and offer
to add it. Earlier results are a historical record, made under the settings of that time. On every final reply:

* ELIGIBILITY. Every dish the reply names that THIS turn's tools did not return is looked up and checked against the user's CURRENT restrictions with
  the same guardrails the cart uses: the stored diet and allergens, the allergies, diet ("Jain only") and total budget stated in this chat, today's
  delivery city and the restaurant being open. A dish the reply presents as an option, or offers to add, while it fails is "stale".
* FRESHNESS. A food request answered WITHOUT a search in this turn needs fresh results when the restrictions changed since the results it would rely on
  (`basis`, saved with the conversation), when the user asks for a new search, or when the reply presents a stale dish.
* Then the model is told once and asked to search. If it still does not, the system re-runs the conversation's last search itself through the ordinary
  executor (so every limit applies) and answers from that data, deterministically. A stale dish is never presented as an option and never offered.
* HISTORY. "What did you recommend earlier?" may be answered from history; a stale dish in that answer is labelled as no longer suitable, with its real
  reason (and where that rule comes from: the profile, this chat, or both), and is never offered.

Historical messages, cards and tool traces are never changed: only the NEW reply is checked. No extra model request is used to classify anything.
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, or_, select

from app.agent import cart_intent
from app.agent.constraints import _ALLERGEN_WORDS
from app.agent.grounding import NameIndex
from app.agent.prompts import inr
from app.guardrails.allergens import check_allergens
from app.guardrails.dietary import check_diet
from app.models import Dish, Restaurant
from app.services.search_diagnosis import allergen_clause, allergen_sources, diet_clause

# ---- what results depend on --------------------------------------------------------------------------------------------
BASIS_LABELS = {"allergens": "allergies in the profile", "diet": "diet in the profile", "city": "delivery city", "chat_allergens": "allergies stated in this chat",
                "chat_diet": "diet asked for in this chat", "chat_budget": "budget stated in this chat"}
UNKNOWN = "unknown"  # a chat saved before this check existed: what its earlier results were based on is not known


def basis(profile: dict, conv) -> dict:
    """The restrictions a search result depends on, as plain JSON (saved with the conversation, so it survives a restart)."""
    return {"allergens": sorted(profile.get("allergens") or []), "diet": profile.get("diet"), "city": profile.get("city"),
            "chat_allergens": sorted(conv.session_allergens), "chat_diet": conv.request_diet,
            "chat_budget": None if conv.explicit_budget is None else f"{conv.explicit_budget:.2f}"}


def changes(old: dict | None, new: dict) -> list[str]:
    if not isinstance(old, dict):
        return []
    return [k for k in BASIS_LABELS if old.get(k) != new.get(k)]


def changed_text(keys: list[str]) -> str:
    if keys == [UNKNOWN]:
        return "the earlier results in this chat were saved before the current settings could be compared with them"
    return "the user's settings changed since those results (" + ", ".join(BASIS_LABELS[k] for k in keys if k in BASIS_LABELS) + ")"


def notice(keys: list[str]) -> str:
    """Added to the system instruction for ONE message, so a well-behaved model searches on its first step (the checks below still enforce it)."""
    return ("\n\nFor this message: " + changed_text(keys) + ". Earlier results in this chat are a historical record and may no longer fit. Before recommending "
            "or offering any dish, search again; the system applies the current settings.")


# ---- the user's current restrictions ------------------------------------------------------------------------------------
@dataclass
class Restrictions:
    diet: str | None
    allergens: set[str]
    city: str | None
    chat_allergens: set[str] = field(default_factory=set)
    chat_diet: str | None = None
    chat_budget: Decimal | None = None


def restrictions(profile: dict | None, conv) -> Restrictions | None:
    if profile is None:
        return None
    return Restrictions(profile.get("diet"), set(profile.get("allergens") or []), profile.get("city"), set(conv.session_allergens), conv.request_diet, conv.explicit_budget)


def applied_sources(rs: Restrictions | None) -> dict | None:
    """Shown to the model with every search and menu result, so it can say where a restriction comes from instead of guessing."""
    if rs is None:
        return None
    return {"from_profile": {"diet": rs.diet, "allergens": sorted(rs.allergens), "delivery_city": rs.city},
            "from_this_chat": {"diet": rs.chat_diet, "allergens": sorted(rs.chat_allergens),
                               "total_budget_inr": None if rs.chat_budget is None else f"{rs.chat_budget:.2f}"}}


# ---- the user's message --------------------------------------------------------------------------------------------------
HISTORY_QUESTION = re.compile(
    r"\b(?:did|have|had)\s+you\b[^.?!\n]{0,30}\b(?:recommend|suggest|show|mention|offer|propose|list)\w*"
    r"|\byou\b[^.?!\n]{0,30}\b(?:recommended|suggested|showed|shown|mentioned|offered|proposed|listed)\b"
    r"|\b(?:earlier|previous|last|old)\s+(?:recommendations?|suggestions?|options?|results?|list|searche?s?|picks?)\b|\bremind me\b", re.IGNORECASE)
FRESH_SEARCH = re.compile(
    r"\b(?:search|look|find)\w*\b[^.?!\n]{0,40}\b(?:again|once more|afresh|anew)\b|\b(?:fresh|new|another|re-?)[ -]?search\b|\bre-?run (?:the |my |that )?search\b"
    r"|\b(?:my|the)\s+(?:current|updated|new|latest|changed)\s+(?:allerg\w*|preferences?|profile|settings|restrictions?|diet|city|budget)\b|\bwhat about now\b", re.IGNORECASE)


def is_history_question(text: str) -> bool:
    return bool(HISTORY_QUESTION.search(text or ""))


def asks_fresh_search(text: str) -> bool:
    return bool(FRESH_SEARCH.search(text or ""))


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def repeats(text: str, last: dict | None) -> bool:
    """True when the message asks again for what the conversation's last search looked for ("egg fried rice" again)."""
    if not isinstance(last, dict):
        return False
    term = next((last[k] for k in ("dish", "cuisine", "q") if isinstance(last.get(k), str) and last[k].strip()), None)
    need = [w for w in _words(term or "") if len(w) > 2]
    have = set(_words(text))
    return bool(need) and all(w in have or w + "s" in have or w + "es" in have for w in need)


RERUN_KEYS = ("q", "dish", "city", "cuisine", "min_rating", "max_dish_price", "max_price_band", "max_eta_minutes", "sort", "limit")


def last_search_args(model_args: dict) -> dict:
    """What to remember of a search the model ran: its request, never the restriction filters (those are re-applied, as they are NOW, on a re-run)."""
    return {k: v for k, v in model_args.items() if k in RERUN_KEYS}


# Words that only ask to search again, restate a restriction or are filler: they do not change WHAT is being looked for.
_REQUEST_FILLER = frozenset("""
a an the i im me my we our you your it its this that these those them some any all more once again afresh anew now please pls plz kindly
can could would will should may might do does did just also too still only even really
search searching searched look looking find finding show showing give get see check try run rerun re
fresh new another latest current updated update changed change using use with without based on per according for of in to from by at and or
what about how which options option results result dishes dish food foods items item something anything list
preferences preference settings setting profile restrictions restriction allergy allergies allergic allergen allergens intolerance intolerant diet dietary
budget under below within upto up less than max maximum price prices rupees rs inr
want need like love craving hungry
hi hello hey thanks thank ok okay sure yes
veg vegetarian vegan jain eggetarian nonveg non
""".split())
# Allergen words are also foods ("prawn", "crab", "almond"): they only restate a restriction in a message that is about an allergy.
_ALLERGEN_TOKENS = frozenset(w for words in _ALLERGEN_WORDS.values() for phrase in words for w in re.findall(r"[a-z0-9]+", phrase.lower()))
_ABOUT_ALLERGY = re.compile(r"\b(?:allerg\w*|intoleran\w*|avoid\w*|without|exclud\w*|free of)\b|\w-free\b", re.IGNORECASE)
_NUMBER = re.compile(r"\d+[a-z]{0,3}")  # 500, 500rs, 2x: a budget is applied separately, and a quantity does not change the search


def same_request(text: str, last: dict | None, *, city: str | None = None) -> bool:
    """True when the message asks for nothing beyond what the conversation's last search looked for: its own words, numbers, restrictions, the
    profile's city and words that only ask to search again. "search again for biryani" or "... in Hyderabad" is a DIFFERENT request, and the system
    never answers it by re-running the old search."""
    if not isinstance(last, dict):
        return False
    own = set(_words(" ".join(str(last[k]) for k in ("dish", "cuisine", "q", "city") if isinstance(last.get(k), str)))) | set(_words(city or ""))
    filler = _REQUEST_FILLER | (_ALLERGEN_TOKENS if _ABOUT_ALLERGY.search(text or "") else frozenset())
    for w in _words(text):
        if len(w) <= 2 or _NUMBER.fullmatch(w) or w in filler or w in own or w.rstrip("s") in own or (w.endswith("es") and w[:-2] in own):
            continue
        return False
    return True


def rerun_args(last: dict, text: str, chat_budget) -> dict:
    args = last_search_args(last if isinstance(last, dict) else {})  # only the request's own filters, even from a saved (restored) conversation
    if isinstance(args.get("city"), str) and args["city"].lower() not in (text or "").lower():
        args.pop("city")  # the delivery city may have changed in the profile: only a city typed in THIS message is kept
    if chat_budget is not None:
        args.pop("max_dish_price", None)  # the budget stated in the chat, as it is now, is applied by the executor
    return args


# ---- the reply -----------------------------------------------------------------------------------------------------------
_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
NEGATIVE = re.compile(r"\b(?:no|not|never|none|nothing|cannot|unavailable|unsuitable|unsafe|avoid\w*|contains?|lists?|instead of|rather than|no longer)\b|n['’]t\b", re.IGNORECASE)
HISTORICAL = re.compile(r"\b(?:earlier|previously|last time|at the time|had (?:recommended|suggested|shown|offered)|i (?:recommended|suggested|showed|mentioned|offered))\b", re.IGNORECASE)


def sentences(text: str) -> list[str]:
    return [s for s in _SPLIT.split(text or "") if s.strip()]


@dataclass
class Mention:
    name: str  # as spelled in the database
    sentence: int  # index into sentences(reply)
    restaurants: list[str]  # restaurant names in the same sentence (they narrow which dish is meant)
    offer: bool  # the sentence offers to add it
    presented: bool  # named as an option (not as unavailable, and not as something said earlier)


def dish_mentions(text: str, index: NameIndex) -> list[Mention]:
    out: list[Mention] = []
    for i, s in enumerate(sentences(text)):
        low = s.lower()
        rests = [r for r in index.restaurants if r.lower() in low]
        rest = low
        for r in rests:
            rest = rest.replace(r.lower(), " ")  # a restaurant named "Biryani House" is not the dish "Biryani"
        offer = bool(cart_intent._OFFER.search(low))
        presented = offer or not (NEGATIVE.search(s) or HISTORICAL.search(s))
        for n in index.dishes:  # longest first: "Egg Fried Rice (Large)" before "Egg Fried Rice"
            nl = n.lower()
            if nl in rest and re.search(rf"(?<![a-z0-9]){re.escape(nl)}(?![a-z0-9])", rest):
                rest = rest.replace(nl, " ")
                out.append(Mention(n, i, rests, offer, presented))
    return out


# ---- current eligibility (the cart's own guardrails) -----------------------------------------------------------------------
PRIORITY = ("allergen", "unverified", "diet", "budget", "city", "closed", "missing")


def problem(d, r, rs: Restrictions) -> dict | None:
    """Why this dish could not be recommended NOW (None: it can). Safety first: allergens, then diet, then the chat budget, city and opening."""
    allergen = check_allergens(sorted(rs.allergens | rs.chat_allergens), d.allergens)
    if not allergen.ok:
        if not allergen.conflicts:
            return {"kind": "unverified"}
        return {"kind": "allergen", "sources": allergen_sources(list(allergen.conflicts), rs.allergens, rs.chat_allergens)}
    profile_ok = check_diet(rs.diet, d.veg_type, d.jain_friendly).ok
    chat_ok = rs.chat_diet is None or check_diet(rs.chat_diet, d.veg_type, d.jain_friendly).ok
    if not (profile_ok and chat_ok):
        source = "both" if not (profile_ok or chat_ok) else "profile" if not profile_ok else "chat"
        return {"kind": "diet", "veg_types": [d.veg_type], "diet_source": source, "diet": rs.diet if source == "profile" else rs.chat_diet,
                "profile_diet": rs.diet, "chat_diet": rs.chat_diet}
    if rs.chat_budget is not None and Decimal(d.price) > rs.chat_budget:
        return {"kind": "budget", "price": f"{Decimal(d.price):.0f}", "budget": f"{rs.chat_budget:.0f}"}
    if r.city != rs.city:
        return {"kind": "city", "restaurant": r.name, "city": rs.city}
    if not r.is_open:
        return {"kind": "closed", "restaurant": r.name}
    return None


def evaluate(db, rs: Restrictions | None, mentions: list[Mention]) -> list[dict | None]:
    """One verdict per mention: None when at least one dish of that name (at the restaurant named with it, if any) is eligible now."""
    if not mentions:
        return []
    if rs is None:  # the profile could not be read: nothing can be confirmed, so nothing is presented as suitable (fail safe)
        return [{"kind": "unverified"} for _ in mentions]
    names = sorted({m.name.lower() for m in mentions})
    by_name: dict[str, list] = defaultdict(list)
    for d, r in db.execute(select(Dish, Restaurant).join(Restaurant, Restaurant.id == Dish.restaurant_id).where(func.lower(Dish.name).in_(names))).all():
        by_name[d.name.lower()].append((d, r))
    out: list[dict | None] = []
    for m in mentions:
        candidates = by_name.get(m.name.lower(), [])
        named = {x.lower() for x in m.restaurants}
        candidates = [(d, r) for d, r in candidates if r.name.lower() in named] or candidates
        problems = [problem(d, r, rs) for d, r in candidates]
        out.append(None if not problems or any(p is None for p in problems) else min(problems, key=lambda p: PRIORITY.index(p["kind"])))
    db.rollback()  # read-only
    return out


def evaluate_ids(db, rs: Restrictions | None, dish_ids: list[str]) -> dict[str, dict | None]:
    rows = db.execute(select(Dish, Restaurant).join(Restaurant, Restaurant.id == Dish.restaurant_id).where(Dish.id.in_(list(dish_ids)))).all() if dish_ids else []
    found = {d.id: (problem(d, r, rs) if rs is not None else {"kind": "unverified"}) for d, r in rows}
    db.rollback()
    return {i: found.get(i, {"kind": "missing"}) for i in dish_ids}


# ---- what is said about it ------------------------------------------------------------------------------------------------
def reason_text(p: dict, subject: str = "it") -> str:
    kind = p.get("kind")
    if kind == "allergen":
        return allergen_clause(p["sources"], subject)
    if kind == "diet":
        return diet_clause(p, subject)
    if kind == "budget":
        return f"{subject} costs ₹{p['price']}, above your ₹{p['budget']} budget"
    if kind == "city":
        return f"{subject} is from {p['restaurant']}, which is not in your current delivery city ({p.get('city') or 'unknown'})"
    if kind == "closed":
        return f"{subject} is from {p['restaurant']}, which is closed right now"
    if kind == "missing":
        return f"{subject} is no longer available"
    return f"{subject} could not be re-checked against your current settings"


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def describe(stale: list[tuple[Mention, dict]]) -> str:
    """ "Egg Fried Rice (Large) and Egg Fried Rice: each lists egg, which your profile asks me to avoid" (grouped by the same reason)."""
    groups: dict[str, tuple[dict, list[str]]] = {}
    for m, p in stale:
        names = groups.setdefault(reason_text(p), (p, []))[1]
        if m.name not in names:
            names.append(m.name)
    return "; ".join(f"{names[0]}{reason_text(p, '')}" if len(names) == 1 else f"{_join(names)}: {reason_text(p, 'each')}" for p, names in groups.values())


def history_note(stale: list[tuple[Mention, dict]]) -> str:
    return f"Those were earlier suggestions, not current recommendations. With your current settings they no longer fit: {describe(stale)}. I won't offer to add them."


def removed_note(stale: list[tuple[Mention, dict]]) -> str:
    return f"I left out dishes from earlier results that no longer fit your current settings: {describe(stale)}."


def correction(*, need_search: bool, why: list[str], stale: list[tuple[Mention, dict]]) -> str:
    parts = []
    if need_search:
        parts.append("do not answer this message from earlier results: " + "; ".join(why) + ". Earlier results are a historical record, not current availability. "
                     "Call search_restaurants now for the user's current request (the system applies their current diet, allergies, city and budget) and answer only from that new result.")
    if stale:
        parts.append("these dishes from earlier results no longer fit the user's current settings, so do not present them as options or offer to add them: " + describe(stale) + ".")
    return "[system check] " + " Also: ".join(parts)


def without(text: str, stale: list[tuple[Mention, dict]]) -> str:
    drop = {m.sentence for m, _ in stale}
    return "\n".join(s.strip() for i, s in enumerate(sentences(text)) if i not in drop).strip()


UNAVAILABLE_TEXT = ("I couldn't search again just now, so I won't repeat my earlier suggestions: they were made with your settings at the time and may not fit "
                    "your current ones. Please ask me again in a moment.")


def render_refreshed(search_log: list[dict], *, asked: bool) -> str:
    """The deterministic answer after the system re-ran the search itself (the model kept answering from earlier results). Facts from the search only."""
    head = ("As you asked, I searched again with your current settings." if asked else
            "Your settings changed since my earlier suggestions, so I searched again with your current settings.")
    found = next((s for s in reversed(search_log) if s.get("total")), None)
    if found is None:
        return head + " Nothing matched with your current settings. Would you like me to broaden the search?"
    rows = "\n".join(f"  • {r['name']}: " + ", ".join(f"{d['name']} ({inr(d['price'])})" for d in r["dishes"]) for r in found["results"])
    label = "Related options that fit (not exact matches)" if found.get("role") == "alternative" else "Here is what fits now"
    return f"{head}\n{label}:\n{rows}\nWould you like me to add one of these?"


# ---- the model restating, or misattributing, a restriction ------------------------------------------------------------------
RESTRICTION_WORD = re.compile(r"\b(?:allerg\w*|intoleran\w*|vegetarian|vegan|jain|eggetarian|diet\w*)\b", re.IGNORECASE)
ATTRIBUTION = re.compile(r"\b(?:profile|this chat|you (?:mentioned|said|told|stated|asked)|you(?:['’]re| are) allergic|because|due to|since|given (?:your|that)|as you)\b", re.IGNORECASE)
PROFILE_CLAIM = re.compile(r"\bprofile\b", re.IGNORECASE)
CHAT_CLAIM = re.compile(r"\byou (?:mentioned|said|told me|stated)\b|\b(?:in|from) (?:this|our|the) (?:chat|conversation)\b", re.IGNORECASE)
ALLERGY_CONTEXT = re.compile(r"\b(?:allerg\w*|intoleran\w*|avoid\w*|exclud\w*|restriction\w*)\b", re.IGNORECASE)
DIET_CLAIM = re.compile(r"\byou(?:['’]re| are)\s+(?:a\s+)?(?:strict(?:ly)?\s+)?(vegetarian|vegan|jain|eggetarian)\b"
                        r"|\byour\s+(vegetarian|vegan|jain|eggetarian)\s+(?:diet|preference|profile|restriction)", re.IGNORECASE)
_CLAIMED = {"vegetarian": "veg", "vegan": "veg", "jain": "jain", "eggetarian": "eggetarian"}
_COVERS = {"jain": {"jain", "veg", "eggetarian"}, "veg": {"veg", "eggetarian"}, "eggetarian": {"eggetarian"}, "nonveg": set()}


def _drop(text: str, bad) -> str:
    parts = sentences(text)
    kept = [s.strip() for s in parts if not bad(s)]
    return text if len(kept) == len(parts) else "\n".join(kept).strip()


def without_restated(text: str) -> str:
    """When the system's own explanation is shown first, model sentences that explain the restriction again (and may name the wrong source) are dropped."""
    return _drop(text, lambda s: bool(RESTRICTION_WORD.search(s) and ATTRIBUTION.search(s)) and not cart_intent._OFFER.search(s.lower()))


def _named_allergens(sentence: str) -> set[str]:
    low = " " + re.sub(r"[^a-z0-9 ]+", " ", sentence.lower()) + " "
    return {canonical for canonical, words in _ALLERGEN_WORDS.items() if any(f" {w} " in low for w in words)}


def misattributed(sentence: str, rs: Restrictions | None) -> bool:
    """A sentence that says a restriction comes from the profile when the user stated it only in this chat (or the reverse), or that the user follows a
    diet that neither the profile nor this chat says."""
    if rs is None:
        return False
    if ALLERGY_CONTEXT.search(sentence):
        named = _named_allergens(sentence)
        if PROFILE_CLAIM.search(sentence) and any(a in rs.chat_allergens and a not in rs.allergens for a in named):
            return True
        if CHAT_CLAIM.search(sentence) and any(a in rs.allergens and a not in rs.chat_allergens for a in named):
            return True
    m = DIET_CLAIM.search(sentence)
    if m:
        claimed = _CLAIMED[(m.group(1) or m.group(2)).lower()]
        return not any(claimed in _COVERS.get(d, set()) for d in (rs.diet, rs.chat_diet) if d)
    return False


def without_misattributed(text: str, rs: Restrictions | None) -> str:
    return _drop(text, lambda s: misattributed(s, rs))


# ---- prices the model quotes -------------------------------------------------------------------------------------------------
_PRICE = re.compile(r"(?:₹\s?|\brs\.?\s?|\binr\s?)(\d+(?:,\d{2,3})*(?:\.\d{1,2})?)", re.IGNORECASE)
# Not the price of one dish: totals and fees, budgets and limits, approximations, ranges and minimums, differences, restaurant averages.
_NOT_ONE_DISH_PRICE = re.compile(
    r"\b(?:total|subtotal|budget|under|below|within|up ?to|less|max(?:imum)?|min(?:imum)?|limit|delivery|fee|tax|gst|charges?|packag\w*|altogether|comes? to|"
    r"sum|around|about|approx\w*|roughly|nearly|over|above|more|extra|additional|difference|start\w*|cheap\w*|lowest|least|highest|dear\w*|pricier|costlier|"
    r"range|between|sav(?:e|es|ing|ings)|discount|average|avg|for two|band)\b|\bfrom\s+(?:just\s+|only\s+)?(?:₹|rs\b|inr\b)", re.IGNORECASE)


def dish_prices(db, mentions: list[Mention]) -> list[tuple[set[Decimal], set[Decimal]]]:
    """For each mention: (every real price of that dish or of a size of it, e.g. "Egg Fried Rice (Large)" for "Egg Fried Rice"; the prices of the exactly
    named dish, or of its sizes when no dish has exactly that name). With a restaurant named in the same sentence, only that restaurant's dishes count
    (none there: nothing is known, and the sentence is not judged)."""
    if not mentions:
        return []
    keys = sorted({m.name.lower() for m in mentions})
    like = [func.lower(Dish.name).like(k.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\") for k in keys]
    rows = db.execute(select(Dish.name, Dish.price, Restaurant.name).join(Restaurant, Restaurant.id == Dish.restaurant_id).where(or_(*like))).all()
    db.rollback()
    out = []
    for m in mentions:
        key, named = m.name.lower(), {x.lower() for x in m.restaurants}
        here = [(dish.lower(), Decimal(str(price))) for dish, price, rest in rows if not named or rest.lower() in named]
        exact = {p for dish, p in here if dish == key}
        sizes = {p for dish, p in here if dish.startswith(key + " (")}
        out.append((exact | sizes, exact or sizes))
    return out


def _amount(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ""))
    except ArithmeticError:
        return None


_QUANTITY = re.compile(r"\d|×|\bx\b|\b(?:two|three|four|five|six|seven|eight|nine|ten|dozen|pair|couple|both|plates|portions|servings)\b", re.IGNORECASE)


def _spans(text: str) -> list[tuple[int, int]]:
    """Where each of sentences(text) sits in the text."""
    out, pos = [], 0
    for sep in [*_SPLIT.finditer(text or ""), None]:
        stop = sep.start() if sep is not None else len(text or "")
        if (text or "")[pos:stop].strip():
            out.append((pos, stop))
        pos = sep.end() if sep is not None else pos
    return out


def with_supported_prices(text: str, mentions: list[Mention], prices: list[tuple[set[Decimal], set[Decimal]]], user_text: str, *, max_quantity: int = 50) -> str:
    """A price the reply quotes for ONE named dish must be a real price of that dish (or of a size of it), or a whole multiple of one (a quantity). A
    wrong amount is replaced by the real price(s) of the dish named (one: "₹272.00"; two or three: "₹228.00 or ₹286.00"). The sentence is left out instead
    when it states a quantity (the right total is not decided here) or the dish has many prices. Sentences naming several dishes, totals, budgets,
    minimums and approximate amounts ("under ₹300", "around ₹250", "from ₹199") are left alone, as are amounts the user typed."""
    parts, spans = sentences(text), _spans(text)
    if len(parts) != len(spans):
        return text
    per_sentence: dict[int, list[tuple[Mention, tuple[set[Decimal], set[Decimal]]]]] = defaultdict(list)
    for m, known in zip(mentions, prices):
        per_sentence[m.sentence].append((m, known))
    typed = {a for a in (_amount(x) for x in re.findall(r"\d+(?:,\d{2,3})*(?:\.\d+)?", user_text or "")) if a is not None}
    drop: set[int] = set()
    fixed: dict[int, str] = {}
    for i, items in per_sentence.items():
        if len({m.name for m, _ in items}) != 1 or i >= len(parts) or _NOT_ONE_DISH_PRICE.search(parts[i]):
            continue
        accepted = set().union(*(a for _, (a, _p) in items))
        preferred = set().union(*(p for _, (_a, p) in items))
        if not accepted:
            continue  # nothing known about this dish here: not judged
        sentence = parts[i]
        rest = _PRICE.sub(" ", sentence.lower())
        for name in {items[0][0].name, *items[0][0].restaurants}:
            rest = rest.replace(name.lower(), " ")
        quantity = bool(_QUANTITY.search(rest))
        for match in reversed(list(_PRICE.finditer(sentence))):
            amount = _amount(match.group(1))
            if amount is None or amount in typed or any(amount == p * k for p in accepted for k in range(1, max_quantity + 1)):
                continue
            if quantity or len(preferred) > 3:
                drop.add(i)
                break
            sentence = sentence[:match.start()] + " or ".join(inr(p) for p in sorted(preferred)) + sentence[match.end():]
        if i not in drop and sentence != parts[i]:
            fixed[i] = sentence
    if drop:
        return "\n".join(fixed.get(i, s).strip() for i, s in enumerate(parts) if i not in drop).strip()
    out = text
    for i in sorted(fixed, reverse=True):  # only amounts changed: the reply keeps its own layout
        a, b = spans[i]
        out = out[:a] + fixed[i] + out[b:]
    return out


@dataclass
class Check:
    text: str
    correction: str | None = None
    rerun: bool = False
    asked: bool = False
