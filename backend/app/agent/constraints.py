"""Deterministic user-stated constraints and intent checks. None of this trusts the model.

* Allergies and a strict total budget that the USER states in a conversation become server-side constraints. The backend only knows the
  stored profile, so Genie enforces these itself before cart changes and before a preview. The model may only register values that
  literally appear in the user's own message of the current turn (so tool data or a confused model cannot invent or loosen them).
* Destructive actions (remove, replace, clear, cancel) need matching wording in the user's current message.
* A guard catches model text that claims an order was placed or cancelled when no tool result supports it.
"""
import re
from decimal import Decimal, InvalidOperation

from app.guardrails.allergens import check_allergens
from app.services.allergen_service import ALLERGEN_ALIASES, ALLERGEN_VOCABULARY

# ---- allergies -----------------------------------------------------------------------------------------------------
_ALLERGY_TRIGGER = re.compile(r"\b(?:allerg\w*|intoleran\w*|avoid\w*|without|free|no|cannot|can t|cant|can not|don t|dont|do not|not)\b")
_ALLERGEN_WORDS: dict[str, tuple[str, ...]] = {
    "dairy": ("dairy", "milk", "lactose"), "egg": ("egg", "eggs"), "gluten": ("gluten", "wheat"), "peanut": ("peanut", "peanuts"),
    "shellfish": ("shellfish", "prawn", "prawns", "shrimp", "crab", "lobster"), "soy": ("soy", "soya"),
    "tree_nut": ("tree nut", "tree nuts", "treenut", "treenuts", "almond", "almonds", "cashew", "cashews", "walnut", "walnuts", "pistachio", "pistachios"),
}
_AMBIGUOUS_NUTS = re.compile(r"\bnuts?\b")


def extract_session_allergens(text: str) -> set[str]:
    """Canonical allergens the user mentions in allergy-style wording. Ambiguous "nuts" adds BOTH nut allergens (the safe direction)."""
    lowered = re.sub(r"[^a-z0-9 ]+", " ", text.lower().replace("-", " "))
    lowered = re.sub(r"\s+", " ", lowered)
    if not _ALLERGY_TRIGGER.search(lowered):
        return set()
    found: set[str] = set()
    for canonical, words in _ALLERGEN_WORDS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", lowered) for w in words):
            found.add(canonical)
    for alias, canonical in ALLERGEN_ALIASES.items():
        if re.search(rf"\b{re.escape(alias.replace('-', ' ').replace('_', ' '))}\b", lowered):
            found.add(canonical)
    if _AMBIGUOUS_NUTS.search(lowered) and not found & {"peanut", "tree_nut"}:
        found |= {"peanut", "tree_nut"}
    return found & set(ALLERGEN_VOCABULARY)


def allergen_conflicts(session_allergens: set[str], dish_allergens: object) -> list[str]:
    """Reuse the backend's own matcher (it fails safe on unreadable dish data)."""
    if not session_allergens:
        return []
    result = check_allergens(sorted(session_allergens), dish_allergens)
    return [] if result.ok else list(result.conflicts) or ["unknown"]


# ---- budget --------------------------------------------------------------------------------------------------------
_CURRENCY = r"(?:rs\.?|inr|₹|rupees?)?"
_BUDGET_RE = re.compile(
    rf"(?:under|below|within|less than|lower than|up ?to|at most|maximum(?: of)?|max(?: of)?|not (?:more|above|over) than|budget(?: is| of| around)?|cap(?:ped)? at|no more than)\s*{_CURRENCY}\s*(\d[\d,]*(?:\.\d+)?)"
    rf"|{_CURRENCY}\s*(\d[\d,]*(?:\.\d+)?)\s*(?:budget|max|limit|maximum)", re.IGNORECASE)
_NO_BUDGET_RE = re.compile(r"\b(?:no budget|no limit|without (?:a )?budget|ignore (?:the |my )?budget|budget (?:doesn.?t|does not|isn.?t|is not) (?:matter|an issue|a problem)|remove (?:the |my )?budget|never mind (?:the )?budget)\b", re.IGNORECASE)
_PER_DISH_RE = re.compile(r"\b(?:per dish|each|per plate|per piece|a piece|per item|apiece|per head)\b", re.IGNORECASE)


def to_decimal(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and 0 < number <= Decimal("99999999") else None


def extract_budget(text: str) -> tuple[str, Decimal | None]:
    """Return ("set", amount), ("clear", None) or ("none", None). "Under 300" is read as a cap on the ORDER TOTAL (the competition's
    max_total); wording like "per dish"/"each" is a per-dish price filter instead, which the search tools handle, so it is not stored."""
    if _NO_BUDGET_RE.search(text):
        return "clear", None
    match = _BUDGET_RE.search(text)
    if not match or _PER_DISH_RE.search(text):
        return "none", None
    amount = to_decimal(match.group(1) or match.group(2))
    return ("set", amount) if amount is not None else ("none", None)


def numbers_in(text: str) -> set[Decimal]:
    return {d for token in re.findall(r"\d[\d,]*(?:\.\d+)?", text) if (d := to_decimal(token)) is not None}


# ---- explicit diet for the CURRENT request -------------------------------------------------------------------------
# The stored profile may be broad ("nonveg"); an explicit "vegetarian"/"jain" request narrows what is searched. Narrowing is always safe
# (the backend intersects it with the stored diet and can never broaden it). "non-veg" / "any food" lifts a narrowing stated earlier.
_NON_VEG_RE = re.compile(r"\bnon[ -]?veg(?:etarian)?\b|\bany (?:food|kind|diet)\b", re.IGNORECASE)
_JAIN_RE = re.compile(r"\bjain\b", re.IGNORECASE)
_VEG_RE = re.compile(r"\b(?:pure[ -])?veg(?:etarian)?\b", re.IGNORECASE)
_EGGETARIAN_RE = re.compile(r"\beggetarian\b", re.IGNORECASE)
_DIET_STRICTNESS = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


def extract_requested_diet(text: str) -> tuple[str, str | None]:
    """("set", diet) for an explicit jain / vegetarian / eggetarian request, ("clear", None) for a non-veg one, else ("none", None)."""
    if _NON_VEG_RE.search(text):
        return "clear", None
    if _JAIN_RE.search(text):
        return "set", "jain"
    if _VEG_RE.search(text):
        return "set", "veg"
    if _EGGETARIAN_RE.search(text):
        return "set", "eggetarian"
    return "none", None


def stricter_diet(a: str | None, b: str | None) -> str | None:
    """The narrower of two diets (None means no narrowing)."""
    return max((d for d in (a, b) if d in _DIET_STRICTNESS), key=lambda d: _DIET_STRICTNESS[d], default=None)


# ---- intent wording for destructive actions ------------------------------------------------------------------------
INTENT_PATTERNS = {
    "remove_item": re.compile(r"\b(?:remove|delete|drop|take out|take off|get rid|without|no more|cut|skip|scrap)\b", re.IGNORECASE),
    "replace_item": re.compile(r"\b(?:replace|swap|switch|instead|change|rather|exchange|substitute|convert)\b", re.IGNORECASE),
    "clear_cart": re.compile(r"\b(?:clear|empty|reset|start over|start again|remove (?:everything|all)|delete (?:everything|all)|cancel (?:the |my )?cart|scrap (?:everything|it all))\b", re.IGNORECASE),
    "cancel_order": re.compile(r"\b(?:cancel|call off|withdraw|stop (?:my|the) order|abort)\b", re.IGNORECASE),
}


def has_intent(tool: str, user_text: str) -> bool:
    pattern = INTENT_PATTERNS.get(tool)
    return True if pattern is None else bool(pattern.search(user_text))


# ---- false success claims -----------------------------------------------------------------------------------------
_PLACED_CLAIM = re.compile(
    r"\b(?:i(?:'ve| have)?|we(?:'ve| have)?)\s+(?:now\s+|successfully\s+)?(?:placed|confirmed|submitted|booked)\b[^.!?\n]{0,40}\border\b"
    r"|\border\b[^.!?\n]{0,25}\b(?:has been|is now|is|was|got)\s+(?:successfully\s+)?(?:placed|confirmed|submitted|booked)\b"
    r"|\bsuccessfully\s+(?:placed|ordered)\b|\bthank you for (?:your|the) order\b", re.IGNORECASE)
_CANCEL_CLAIM = re.compile(
    r"\b(?:i(?:'ve| have)?\s+)?(?:cancelled|canceled)\s+(?:your|the)\s+order\b|\border\b[^.!?\n]{0,25}\b(?:has been|is now|is|was)\s+(?:cancelled|canceled)\b", re.IGNORECASE)

SAFE_NO_CLAIM_TEXT = ("I haven't placed or cancelled any order in this step. To order, I'll show you a preview with the exact total and wait "
                      "for your explicit approval before anything is placed.")


def unsupported_success_claim(text: str, *, order_status_seen: bool, cancel_succeeded: bool) -> bool:
    """True if `text` says an order was placed/confirmed/cancelled but nothing in this turn supports it."""
    if _PLACED_CLAIM.search(text) and not order_status_seen:
        return True
    if _CANCEL_CLAIM.search(text) and not cancel_succeeded:
        return True
    return False


# ---- false cart claims (Phase 10.5.3) ----------------------------------------------------------------------------------
_CART_CLAIM = re.compile(
    r"\b(?:i(?:'ve| have)?|we(?:'ve| have)?)\s+(?:now\s+|just\s+|also\s+|successfully\s+|gone ahead and\s+|went ahead and\s+)?(?:added|put|removed|swapped|replaced|cleared|emptied|updated|increased|reduced)\b"
    r"|\b(?:has|have) been (?:added|removed|swapped|replaced|updated)\b|\b(?:is|are) now in your (?:cart|basket)\b|\badded\b[^.!?\n]{0,50}\bto your (?:cart|basket)\b"
    r"|\byour (?:cart|basket) (?:now )?(?:has|contains|includes)\b|^\s*(?:added|done|removed|swapped)\b", re.IGNORECASE | re.MULTILINE)
CART_UNCHANGED_NOTE = "I haven't changed your cart. If you'd like one of these, tell me which one to add."


def without_cart_claims(text: str, *, refused: bool) -> str:
    """When no cart change succeeded in this turn, remove any sentence claiming one, and say plainly that the cart is unchanged if a change was refused."""
    if not text:
        return text
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n", text) if s.strip()]
    claims = [s for s in sentences if _CART_CLAIM.search(s)]
    if not claims and not refused:
        return text
    body = text
    for s in claims:
        body = body.replace(s, "")
    body = re.sub(r"[ \t]{2,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if CART_UNCHANGED_NOTE not in body:
        body = (body + "\n\n" + CART_UNCHANGED_NOTE).strip()
    return body

# ---- partly successful cart changes (Phase 10.5.3) ---------------------------------------------------------------------
_NOT_A_FAILURE = {"CART_MUTATION_ALREADY_DONE"}  # the change WAS made, earlier in the same message
_UNREQUESTED = {"CART_MUTATION_NOT_AUTHORIZED", "CART_REFERENCE_AMBIGUOUS"}  # the user never asked for it: nothing to report as "not done"
_WHY = {
    "ALLERGEN_VIOLATION": "it conflicts with your allergy settings", "SESSION_ALLERGEN_CONFLICT": "it contains something you said to avoid",
    "SESSION_DIET_CONFLICT": "it does not fit the diet you asked for in this chat",
    "DIET_VIOLATION": "it does not match your dietary preference", "RESTAURANT_CLOSED": "the restaurant is closed right now",
    "CITY_MISMATCH": "the restaurant is outside your delivery city", "RESTAURANT_MISMATCH": "your cart has dishes from a different restaurant",
    "DISH_NOT_FOUND": "that dish is not available", "CART_ITEM_NOT_FOUND": "it is not in your cart", "BUDGET_WOULD_BE_EXCEEDED": "it would go over your budget",
    "INVALID_QUANTITY": "that quantity is not allowed",
}


def _key(entry: dict) -> tuple:
    return entry["tool"], entry.get("dish"), entry.get("new")


def unresolved_cart_failures(log: list[dict]) -> list[dict]:
    """Cart calls in this turn that failed and were not followed by a successful call for the same action and dish."""
    out = []
    for i, e in enumerate(log):
        if e["ok"] or e.get("code") in _NOT_A_FAILURE:
            continue
        if any(later["ok"] and _key(later) == _key(e) for later in log[i + 1:]):
            continue  # e.g. a wrong quantity refused, then the right one applied
        out.append(e)
    return out


def with_cart_outcome(text: str, log: list[dict], names: dict[str, str], cart: dict | None) -> str:
    """Some cart changes succeeded and some did not. The model's own claims about the cart cannot be trusted sentence by sentence, so they are removed and
    replaced by what the services actually did, what was not done (and why, when known) and the resulting cart. Never "I added both" when one failed."""
    name = lambda d: names.get(d or "", "that dish")  # noqa: E731
    done: list[str] = []
    for e in log:
        if not e["ok"]:
            continue
        q = e.get("quantity")
        phrase = {"add_to_cart": f"added {q or 1} × {name(e.get('dish'))}", "set_item_quantity": f"set {name(e.get('dish'))} to {q}",
                  "remove_item": f"removed {name(e.get('dish'))}", "replace_item": f"replaced {name(e.get('dish'))} with {name(e.get('new'))}",
                  "clear_cart": "emptied the cart"}.get(e["tool"], "changed the cart")
        if phrase not in done:
            done.append(phrase)
    failed: list[str] = []
    for e in unresolved_cart_failures(log):
        if e.get("code") in _UNREQUESTED:
            continue
        phrase = {"add_to_cart": f"{name(e.get('dish'))} was not added", "set_item_quantity": f"the quantity of {name(e.get('dish'))} was not changed",
                  "remove_item": f"{name(e.get('dish'))} was not removed", "replace_item": f"{name(e.get('dish'))} was not replaced",
                  "clear_cart": "the cart was not emptied"}.get(e["tool"], "one change was not made")
        why = _WHY.get(e.get("code") or "")
        phrase = f"{phrase} ({why})" if why else phrase
        if phrase not in failed:
            failed.append(phrase)
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n", text or "") if s.strip()]
    body = text or ""
    for s in sentences:
        if _CART_CLAIM.search(s):
            body = body.replace(s, "")
    body = re.sub(r"[ \t]{2,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    parts = ["What changed in your cart: " + "; ".join(done) + "."] if done else []
    if failed:
        parts.append("Not changed: " + "; ".join(failed) + ".")
    if cart is not None:
        from app.agent.prompts import inr  # local import: prompts is a sibling module that does not import this one at load time

        items = cart.get("items") or []
        parts.append("Your cart now has: " + "; ".join(f"{i['quantity']} × {i['name']}" for i in items) + f" (total {inr(cart['total'])})." if items else "Your cart is now empty.")
    return (body + "\n\n" + " ".join(parts)).strip()
