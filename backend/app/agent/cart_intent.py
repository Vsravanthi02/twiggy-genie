"""Phase 10.5.3: what the USER's current message authorises Genie to do to the cart. Deterministic, fail-closed, never reads model output.

Asking for food is not buying it. "I need egg fried rice", "I want a biryani", "show me dosas", "can I get paneer biryani?" are discovery: Genie may
search and recommend, but the cart stays exactly as it is, whatever the model proposes. A cart change needs one of:

* an EXPLICIT cart instruction in this message ("add two masala dosas", "add the second one", "make it two", "remove the dosa", "replace the dosa
  with idli", "clear my cart"), bound to the dish (by name or by a resolvable reference) and to the quantity the user gave;
* an explicit DELEGATED order ("order me something vegetarian under 300", "get me a light jain lunch", "chicken biryani for two", "pick a peanut-free
  dinner and add it"): ONE dish chosen within every limit, bound to the dish words and quantity the user gave, never a clear or a removal;
* a plain "yes" to the specific offer Genie made in its previous reply ("Shall I add Egg Fried Rice?"), which authorises only that dish.

Negated, hypothetical, conditional, reported and quoted instructions authorise nothing ("don't add it yet", "what happens if I add...", "if I like it
I'll add it later", "my friend said 'add two dosas'"). An authorisation lives for one turn and is used at most once per dish. External MCP clients are
not affected: this is applied only inside Genie's tool executor; a direct REST or MCP `add_to_cart` is already an explicit, structured cart action.
"""
import re
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass, field

from app.agent.confirmation_gate import Reply, classify_reply

# ---- vocabulary ------------------------------------------------------------------------------------------------------
_NUMBERS = {"a": 1, "an": 1, "one": 1, "single": 1, "another": 1, "two": 2, "couple": 2, "pair": 2, "three": 3, "four": 4, "five": 5, "six": 6,
            "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20}
_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "last": -1}
_FILLER = {"the", "a", "an", "my", "some", "of", "more", "plate", "plates", "portion", "portions", "serving", "servings", "please", "pls", "also", "too", "just",
           "only", "x", "nos", "pieces", "piece", "order", "orders", "cart", "basket", "now", "then", "for", "me", "us", "it", "them", "that", "this", "these",
           "those", "one", "ones", "and", "with", "instead", "same", "again", "quickly", "right", "away", "kindly", "genie", "to", "in", "into", "on"}
# Words that describe WHAT KIND of food (a category, a diet, a mood), not a dish name: they never bind a choice to a dish name.
_GENERIC = {"food", "foods", "meal", "meals", "lunch", "dinner", "breakfast", "brunch", "snack", "snacks", "something", "anything", "dish", "dishes", "item",
            "items", "option", "options", "choice", "light", "heavy", "healthy", "spicy", "spice", "hot", "mild", "tasty", "nice", "good", "best", "top",
            "cheap", "cheapest", "affordable", "quick", "fast", "delicious", "yummy", "suitable", "different", "else", "new", "other", "similar", "veg",
            "vegetarian", "veggie", "nonveg", "non", "jain", "vegan", "eggless", "free", "office", "people", "person", "family", "party", "team", "friends",
            "everyone", "whatever", "recommend", "recommended", "popular", "filling", "simple", "local", "favourite", "favorite", "kind", "type", "sort",
            "chinese", "indian", "south", "north", "italian", "continental", "dessert", "desserts", "sweet", "sweets", "seafood", "street", "starter",
            "starters", "main", "course", "drink", "drinks", "beverage", "beverages", "rated", "highly", "high", "low", "calorie", "protein", "fresh", "hearty",
            "peanut", "peanuts", "nut", "nuts", "dairy", "lactose", "gluten", "soy", "soya", "shellfish", "allergy", "allergic", "diet"}

_NEGATED = re.compile(
    r"\b(?:dont|do not|never|not yet|no need to|without|before|stop)\s+(?:\w+\s+){0,3}?(?:add|adding|put|putting|order|ordering|buy|buying|check ?out|checking out|"
    r"place|placing|remove|removing|clear|clearing|change|changing|replace|replacing|touch|touching)\b|\bnot (?:to )?(?:add|order|buy|put)\b|"
    r"\b(?:add|order|buy|put) (?:\w+ ){0,3}?later\b|\bnot (?:right )?now\b|\bjust (?:looking|browsing|checking)\b")
_HYPOTHETICAL = re.compile(r"\bwhat (?:happens|happen|would happen|if)\b|\bwhat if\b|\bsuppose\b|\bhypothetical\w*\b|\bif (?:i|you|it|they|we|that|this|its)\b|"
                           r"\bshould i\b|\bwould it\b|\bmight\b|\bmaybe\b|\bperhaps\b|\blater\b|\bwhether\b|\bthinking (?:of|about)\b|\bconsidering\b|\bplanning to\b")
_REPORTED = re.compile(r"\b(?:said|says|told|tells|asked|asks|wrote|texted|messaged|suggested|mentioned)\b")
_QUESTION_START = re.compile(r"^(?:what|whats|why|how|which|who|where|when|is|are|was|were|do|does|did|should|would|could i|can i|may i|will|any|have you|is there|are there)\b")
_POLITE_ASK = re.compile(r"^(?:(?:hey|hi|ok|okay|please|pls|kindly|genie)\s+)*(?:can|could|would|will) you (?:please |kindly )?(?=add|put|order|make|change|set|remove|delete|"
                         r"replace|swap|switch|clear|empty|get me|pick|choose|select|place|check)")

_ADD = re.compile(r"\b(?:add|put|throw in|pop in|i ?ll take|i will take|i ?ll have|i will have|i ?ll get|i will get|let me have|give me|go with|i ?ll go with|i will go with|"
                  r"i ?ll order|i will order|yes add|ok add)\b")
_ADD_END = re.compile(r"\b(?:to|into|in|on) (?:(?:my|the) )?(?:cart|basket|order)\b|\b(?:and|then) (?:check ?out|place|proceed|preview|prepare|order|show)\b|"
                      r"\b(?:as well|for me|right now|now|please|thanks|thank you)\b")
_OPTIONS = re.compile(r"^\s*(?:me )?(?:some |a few |few |more |the |any )?(?:options|suggestions|recommendations|ideas|choices|list|menu|menus|details|info|information|"
                      r"prices|price|idea|alternatives)\b")
_DELEGATE = re.compile(r"^(?:(?:hey|hi|ok|okay|please|pls|kindly|genie|now|so)\s+)*(?:(?:can|could|would|will) you (?:please |kindly )?)?"
                       r"(?:(?:i (?:want|would like|d like|wanna) to|i ?d like to|lets|let s|i ?m going to|i am going to) )?"
                       r"(?:order|buy|book|place an order for|place a order for|get me|pick|choose|select|prepare|arrange)\b(?P<rest>.*)$")
_PICK_NEEDS_ACT = re.compile(r"\b(?:and|then) (?:add|order|prepare|place|put|get|check ?out)\b|\bfor me\b")
_TERSE = re.compile(r"^(?P<rest>(?:[a-z0-9]+ ){0,5}[a-z0-9]+?) for (?:two|three|four|five|six|seven|eight|nine|ten|\d+)(?: (?:people|persons|of us|pax))?(?: (?:please|pls))?$")
_BARE = re.compile(r"^(?:(?:yes|ok|okay|sure)\s+)?(?P<rest>(?:[a-z0-9]+ ){0,5}[a-z0-9]+?)(?: (?:please|pls))?$")
_ACKNOWLEDGEMENTS = {"thanks", "thank you", "thank u", "thx", "ty", "hmm", "hm", "ok", "okay", "cool", "nice", "great", "fine", "alright", "wait", "later",
                     "maybe", "sure", "got it", "noted", "good", "perfect", "awesome", "lol", "k"}
_DISCOVERY_WORDS = re.compile(r"\b(?:need|want|wanna|like|love|craving|crave|feel|feeling|find|show|search|look|looking|suggest|recommend|options|menu|what|which|any|"
                              r"compare|better|best|cheapest|available|near|nearby|around|have|got|see|list|tell|explain|about)\b")
_CHECKOUT = re.compile(r"\bcheck ?out\b|\bplace (?:the |my |an |a |this )?order\b|\bproceed\b|\bready to order\b|\b(?:get|make) (?:my |the |this )?order ready\b|"
                       r"\bprepare (?:the |my |an |a |this )?order\b|\bready for approval\b|\b(?:review|preview) (?:my |the |this )?order\b|\border (?:preview|summary)\b|\bconfirm (?:the |my |this )?order\b|"
                       r"\bfinali[sz]e\b|\b(?:order|buy) (?:it|this|that|them|these|those|everything|all of (?:it|them)|now)\b")
_CONSTRAINT_CUT = re.compile(r"\b(?:under|below|within|less than|upto|up to|max|maximum|that|which|who|with(?:out)?|no|from|at|near|in \d|by|around|costing|"
                             r"(?:my |the |a |total )?budget|i|whatever|anything you|you (?:pick|choose|decide|like|think)|your (?:choice|pick|call)|surprise me|"
                             r"for (?:the|my|our|lunch|dinner|breakfast|tonight|today|tomorrow|office|party|family|kids)|so that|because|since|i am|im|i m|i have)\b")
_SIMILAR_OK = re.compile(r"\bor (?:something|anything) (?:similar|like (?:it|that))\b|\bor similar\b|\bor an? alternative\b|\bany alternative\b|\balternatives? (?:is|are) (?:fine|ok|okay)\b|"
                         r"\bsimilar is fine\b|\bwhatever is available\b|\bor whatever\b|\bsubstitute (?:is|if)\b")

_QTY_SET = [
    re.compile(r"\bmake (?:it|that|them|this|those|the (?P<d1>[a-z ]+?)) (?:just |only |exactly )?(?P<n>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty)\b"),
    re.compile(r"\b(?:change|set|update|increase|decrease|reduce|bump|raise|lower)(?: the)? (?:quantity|qty|number|count|amount)(?: of (?:the )?(?P<d1>[a-z ]+?))? to "
               r"(?P<n>\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty)\b"),
    re.compile(r"\b(?:change|set|update|increase|decrease|reduce|bump|raise|lower) (?:the )?(?P<d1>[a-z ]+?) to (?P<n>\d+|one|two|three|four|five|six|seven|eight|nine|ten|"
               r"eleven|twelve|fifteen|twenty)\b"),
    re.compile(r"\bi (?:want|need|ll have|will have) (?P<n>\d+|one|two|three|four|five|six|seven|eight|nine|ten) (?:of (?:it|them|those)|instead)\b"),
]
_REMOVE = re.compile(r"\b(?:remove|delete|take out|take off|get rid of|drop)\b(?P<rest>.*)$")
_REPLACE = re.compile(r"\b(?:replace|swap|switch|substitute|exchange|change)\b(?P<old>.+?)\b(?:with|for|to|by)\b(?P<new>.+)$")
_INSTEAD_OF = re.compile(r"(?P<new>.+?)\binstead of\b(?P<old>.+)$")
_CLEAR = re.compile(r"\b(?:clear|empty|reset)\b(?: (?:out )?(?:my|the|whole|entire|this))?(?: (?:whole|entire))? (?:cart|basket|order)\b|\bstart (?:over|again)\b|"
                    r"\b(?:remove|delete) (?:everything|all(?: items| the items)?)\b|\bscrap (?:everything|it all)\b|\bclear (?:it|everything|all)\b")
_REFERENCE = re.compile(r"^(?:it|this|that|them|those|these|this one|that one|the same|same|same one|that dish|this dish|the one|"
                        r"(?:the )?(?P<ord>first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th)(?: one| option| dish| item| choice| suggestion| recommendation)?|"
                        r"(?:option|number|no|choice|item) ?(?P<num>\d)|(?:the )?other(?: one)?)$")
_OFFER = re.compile(r"\b(?:shall|should|can|may) i (?:go ahead and |also )?add\b|\bwould you like (?:me )?to add\b|\bwould you like (?:it|this|that|one) added\b|"
                    r"\b(?:do you )?want me to add\b|\bshould i put\b|\bwould you like (?:me )?to put\b|\bwant (?:it|this|that|one) (?:added|in your cart)\b")


def _norm(raw: str) -> str:
    """Lowercase, quotation removed (quoted text is never an instruction), apostrophes folded ("don't" -> "dont")."""
    text = raw.lower().replace("’", "'").replace("‘", "'")
    text = re.sub(r"\"[^\"]*\"|“[^”]*”|«[^»]*»|`[^`]*`", " ", text)
    text = re.sub(r"(?<![a-z0-9])'[^']{2,}'(?![a-z0-9])", " ", text)
    text = text.replace("'", "")
    return text


def _plain(text: str) -> str:
    text = re.sub(r"[^a-z0-9₹ ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def name_stems(name: str) -> set[str]:
    return {stem(w) for w in _plain(name.lower()).split()}


def _number(word: str) -> int | None:
    if word.isdigit():
        n = int(word)
        return n if 0 < n <= 999 else None
    return _NUMBERS.get(word)


# ---- what a message authorises ------------------------------------------------------------------------------------------
@dataclass
class Target:
    """Which dish an action may touch: dish-name words the user gave (all must be in the dish name), a reference to something shown, or any dish."""
    stems: tuple[str, ...] = ()
    ref: str | None = None  # "it" | "offer" | "other" | an ordinal "1".."5" | "-1" (last)
    alternatives: tuple[tuple[str, ...], ...] = ()  # same-family words the user explicitly accepted ("or something similar")
    phrase: str = ""

    @property
    def any_dish(self) -> bool:
        return not self.stems and self.ref is None

    def describe(self) -> str:
        return self.phrase or ("the dish you referred to" if self.ref else "a dish")


@dataclass
class AddGrant:
    target: Target
    quantity: int | None  # what the user said; None means exactly 1
    used: bool = False


@dataclass
class CartAuthorization:
    intent: str  # discovery | explicit | delegated | offer_accepted | checkout | none
    reason: str
    adds: list[AddGrant] = field(default_factory=list)
    quantity: tuple[Target, int] | None = None
    quantity_used: bool = False
    removes: list[list] = field(default_factory=list)  # [Target, used]
    replace: list | None = None  # [old Target, new Target, quantity | None, used]
    clear: bool = False
    clear_used: bool = False
    preview: bool = False

    @property
    def mutates(self) -> bool:
        return bool(self.adds or self.quantity or self.removes or self.replace or self.clear)


def _content_stems(phrase: str) -> tuple[str, ...]:
    phrase = re.sub(r"\b(?:no|without|non)\s+\w+|\b\w+\s+free\b", " ", _plain(phrase))  # "peanut free", "no onion": limits, not dish names
    words = [w for w in phrase.split() if w not in _FILLER and not w.isdigit() and w not in _NUMBERS]
    return tuple(dict.fromkeys(stem(w) for w in words if w not in _GENERIC and stem(w) not in _GENERIC))


def _target(phrase: str, *, delegated: bool = False) -> tuple[Target, int | None]:
    """Parse "two masala dosas", "the second one", "it", "something spicy" into a target and a stated quantity."""
    phrase = _plain(phrase)
    qty = None
    words = phrase.split()
    while words and (words[0] in ("the", "my", "some", "of", "x") or _number(words[0]) is not None or words[0] in ("more", "couple", "pair")):
        n = _number(words[0])
        if n is not None and qty is None and words[0] not in ("a", "an"):
            qty = n
        words.pop(0)
        if words and words[0] in ("more", "of", "x"):
            words.pop(0)
    rest = " ".join(words)
    m = _REFERENCE.fullmatch(rest) if rest else None
    if m is not None:
        if m.group("ord"):
            return Target(ref=str(_ORDINALS[m.group("ord")]), phrase=rest), qty
        if m.group("num"):
            return Target(ref=m.group("num"), phrase=rest), qty
        if "other" in rest:
            return Target(ref="other", phrase=rest), qty
        return Target(ref="it", phrase=rest), qty
    if not rest:
        return (Target(phrase="") if delegated else Target(ref="it")), qty
    stems = _content_stems(rest)
    return Target(stems=stems, phrase=rest), qty


def _allow_family(target: Target) -> None:
    """The user explicitly accepted "something similar": the same dish family (egg fried rice -> fried rice -> rice) is then allowed, nothing wider."""
    if target.stems:
        from app.services.search_diagnosis import related_terms
        target.alternatives = tuple(tuple(stem(w) for w in t.split()) for t in related_terms(" ".join(target.stems)))


def _cut(rest: str) -> str:
    m = _CONSTRAINT_CUT.search(" " + rest + " ")
    return (" " + rest + " ")[: m.start()] if m else rest


def _clauses(text: str) -> list[str]:
    return [c for c in (_plain(p) for p in re.split(r"[.;!?\n]+| but ", text)) if c]


def authorize(raw: str, *, offer_valid: bool) -> CartAuthorization:
    """Decide, from the user's message alone, what Genie may do to the cart in this turn."""
    if not isinstance(raw, str) or not raw.strip():
        return CartAuthorization("none", "empty message")
    text = _norm(raw)
    plain = _plain(text)
    is_question = raw.strip().endswith("?") or bool(_QUESTION_START.match(plain))
    polite = bool(_POLITE_ASK.match(plain))
    if _NEGATED.search(plain):
        return CartAuthorization("discovery", "the message says not to change the cart (yet)")
    if _HYPOTHETICAL.search(plain):
        return CartAuthorization("discovery", "the message is hypothetical or conditional")
    if is_question and not polite:
        return CartAuthorization("discovery", "the message is a question")
    if _REPORTED.search(plain):
        return CartAuthorization("discovery", "the message reports what someone else said")
    # a plain yes to Genie's own specific offer in its previous reply
    if classify_reply(raw) is Reply.APPROVE:
        if offer_valid:
            return CartAuthorization("offer_accepted", "a plain yes to the dish Genie offered in its previous reply", adds=[AddGrant(Target(ref="offer", phrase="the dish I offered"), None)])
        if _CHECKOUT.search(plain):  # "place the order please" with nothing pending: a preview (never an order; placing still needs the approval flow)
            return CartAuthorization("checkout", "a checkout request", preview=True)
        return CartAuthorization("none", "a yes with no specific offer to accept")
    similar = bool(_SIMILAR_OK.search(plain))
    if similar:
        text = _SIMILAR_OK.sub(" ", text)
        plain = _plain(text)
    auth = CartAuthorization("explicit", "an explicit cart instruction")
    auth.preview = bool(_CHECKOUT.search(plain))
    delegated = _DELEGATE.match(plain)
    if delegated is not None:
        verb_rest = delegated.group("rest")
        head = plain[: len(plain) - len(verb_rest)]
        picks = bool(re.search(r"\b(?:pick|choose|select|arrange)\b", head))
        if (head.rstrip().endswith("get me") and _OPTIONS.match(verb_rest)) or (picks and not _PICK_NEEDS_ACT.search(verb_rest)):
            return CartAuthorization("discovery", "a request for options, not an order")
        rest = re.sub(r"^\s*(?:me|us)\b", " ", verb_rest)
        rest = re.sub(r"\b(?:and|then) (?:add|order|prepare|place|put|get|check ?out)\b.*$", " ", rest)
        lead = re.match(r"\s*(?:(?:some|one|two|three|a few) of )?(?P<ref>it|this|that|these|those|this one|that one|the (?:first|second|third|fourth|fifth|last)(?: one| option)?)\b", rest)
        target, qty = _target(lead.group("ref") if lead else _cut(rest), delegated=True)  # "order that": the reference, never "any dish"
        servings = re.search(r"\bfor (two|three|four|five|six|seven|eight|nine|ten|\d+)(?: people| persons| of us| pax)?\b", plain)
        if qty is None and servings:
            qty = _number(servings.group(1))
        if similar:
            _allow_family(target)
        auth.intent, auth.reason = "delegated", "an explicit order that delegates the choice"
        auth.adds = [AddGrant(target, qty)]
        auth.preview = auth.preview or bool(re.search(r"\b(?:order|buy|book|prepare|arrange|get me)\b", head))
        return auth
    terse = _TERSE.fullmatch(plain)
    cart_words = bool(re.search(r"\b(?:cart|basket|checkout|check out|remove|delete|replace|swap|clear|empty|reset|make it|quantity)\b", plain))
    if terse is not None and not cart_words and not auth.preview and not _DISCOVERY_WORDS.search(terse.group("rest")) and not _ADD.search(plain):
        n = re.search(r"for (two|three|four|five|six|seven|eight|nine|ten|\d+)\b", plain)
        target, qty = _target(terse.group("rest"), delegated=True)
        if target.stems:
            auth.intent, auth.reason = "delegated", "a short order for a named dish and a number of people (\"chicken biryani for two\")"
            auth.adds = [AddGrant(target, _number(n.group(1)) if n else qty)]
            auth.preview = True
            return auth
    if offer_valid and not cart_words and not auth.preview and not _ADD.search(plain):
        bare = _BARE.fullmatch(plain)  # "egg fried rice please" right after Genie offered exactly that dish: accepting the offer, bound to its name too
        if bare is not None and bare.group("rest") not in _ACKNOWLEDGEMENTS and not _DISCOVERY_WORDS.search(bare.group("rest")):
            target, qty = _target(bare.group("rest"))
            if target.stems:
                return CartAuthorization("offer_accepted", "the user named the one dish Genie offered in its previous reply",
                                         adds=[AddGrant(Target(stems=target.stems, ref="offer", phrase=target.phrase), qty)])
    for clause in _clauses(text):
        if _CLEAR.search(clause):
            auth.clear = True
            continue
        rep = _INSTEAD_OF.search(clause) if "instead of" in clause else _REPLACE.search(clause)
        if rep is not None and not _QTY_SET[1].search(clause) and not _QTY_SET[2].search(clause):
            old, _ = _target(_cut(rep.group("old")))
            new, q = _target(_cut(re.sub(r"\binstead\b", " ", rep.group("new"))))
            auth.replace = [old, new, q, False]
            continue
        matched_qty = next((m for p in _QTY_SET if (m := p.search(clause))), None)
        if matched_qty is not None:
            d = matched_qty.groupdict().get("d1")
            target = _target(d)[0] if d else Target(ref="it")
            n = _number(matched_qty.group("n"))
            if n is not None:
                auth.quantity = (target, n)
            continue
        rem = _REMOVE.search(clause)
        if rem is not None:
            rest = re.sub(r"\b(?:from|out of) (?:my|the) (?:cart|basket|order)\b.*$", "", rem.group("rest"))
            if not rest.strip() and re.sub(r"\b(?:please|pls|kindly|ok|okay|now|also|and|then|just|genie)\b", " ", clause[: rem.start()]).strip():
                continue  # "chat to delete", "things i might remove": a trailing verb with no object is not an instruction
            auth.removes.append([_target(rest)[0], False])
            continue
        add = _ADD.search(clause)
        if add is not None:
            rest = clause[add.end():]
            if add.group(0) in ("give me",) and _OPTIONS.match(rest):
                continue
            end = _ADD_END.search(rest)
            rest = rest[: end.start()] if end else rest
            for item in re.split(r",| and | plus | & ", rest):
                if item.strip() or not auth.adds:
                    target, qty = _target(_cut(item))
                    if similar:
                        _allow_family(target)
                    auth.adds.append(AddGrant(target, qty))
    if not auth.mutates:
        if auth.preview:
            return CartAuthorization("checkout", "a checkout request", preview=True)
        return CartAuthorization("discovery", "no cart instruction in the message (asking, browsing or recommending)")
    return auth


# ---- references to what was shown ---------------------------------------------------------------------------------------
def shown_dishes(snapshots: list[dict]) -> list[dict]:
    """Every dish card a reply drew, in display order: {dish_id, name, restaurant, price}."""
    out: list[dict] = []
    for s in snapshots:
        if not isinstance(s, dict):
            continue
        if s.get("kind") == "search":
            for r in s.get("results") or []:
                for d in r.get("matching_dishes") or []:
                    out.append({"dish_id": d.get("dish_id"), "name": d.get("name", ""), "restaurant": r.get("name", ""), "price": d.get("price")})
        elif s.get("kind") == "menu":
            rname = (s.get("restaurant") or {}).get("name", "")
            for i in s.get("items") or []:
                out.append({"dish_id": i.get("dish_id"), "name": i.get("name", ""), "restaurant": rname, "price": i.get("price")})
    return [d for d in out if d["dish_id"]]


def _amount(value) -> "Decimal | None":
    try:
        return Decimal(str(value).replace(",", "")).normalize()
    except (InvalidOperation, ValueError, TypeError):
        return None


def reference_list(reply_text: str, snapshots: list[dict]) -> list[list[str]]:
    """What "the first / second one" means after a reply: the dishes in the order the REPLY named them (each entry: the matching dish ids, narrowed by a
    restaurant name, then by a price, on the same line), or, when the reply names fewer than two, the cards in display order."""
    dishes = shown_dishes(snapshots)
    if not dishes:
        return []
    text = (reply_text or "").lower()
    names = sorted({d["name"].lower() for d in dishes if d["name"]}, key=len, reverse=True)
    found: list[tuple[int, str]] = []
    for n in names:
        for m in re.finditer(re.escape(n), text):
            if not any(s <= m.start() < s + len(o) for s, o in found):  # a longer name already covers this spot ("egg fried rice (large)" vs "egg fried rice")
                found.append((m.start(), n))
    found.sort()
    entries: list[list[str]] = []
    seen: set[str] = set()
    for pos, n in found:
        line_start = text.rfind("\n", 0, pos) + 1
        line_end = text.find("\n", pos)
        line = text[line_start: line_end if line_end >= 0 else len(text)]
        ids = [d["dish_id"] for d in dishes if d["name"].lower() == n]
        narrowed = [d["dish_id"] for d in dishes if d["name"].lower() == n and d["restaurant"] and d["restaurant"].lower() in line]
        ids = narrowed or ids
        if len(set(ids)) > 1:  # same name at the same restaurant: the price the reply quoted on that line can still tell them apart
            prices = {_amount(p) for p in re.findall(r"(?:₹|rs\.?|inr)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", line)} - {None}
            by_price = [d["dish_id"] for d in dishes if d["dish_id"] in ids and _amount(d.get("price")) in prices]
            ids = by_price if len(set(by_price)) == 1 else ids
        key = ",".join(sorted(ids))
        if key not in seen:
            seen.add(key)
            entries.append(list(dict.fromkeys(ids)))
    if len(entries) >= 2:
        return entries
    return [[d["dish_id"]] for d in dishes]


def detect_offer(reply_text: str, snapshots: list[dict], earlier: list[dict] | None = None) -> dict | None:
    """Genie's own offer to add ONE specific dish at the end of its reply ("Shall I add Egg Fried Rice from Wok Express?"). A "yes" in the next message
    authorises exactly that. More than one candidate dish makes the offer ambiguous (a yes then needs a clarifying question)."""
    if not reply_text:
        return None
    sentences = re.split(r"(?<=[.!?])\s+|\n", reply_text)
    offers = [s for s in sentences if _OFFER.search(s.lower())]
    if not offers:
        return None
    sentence = offers[-1].lower()
    dishes = shown_dishes(snapshots) + list(earlier or [])
    names = sorted({d["name"].lower() for d in dishes if d["name"]}, key=len, reverse=True)
    hit: list[str] = []
    rest = sentence
    for n in names:
        if n in rest:
            hit.append(n)
            rest = rest.replace(n, " ")
    if not hit:
        return {"dish_ids": [], "ambiguous": True, "quantity": None}
    ids = [d["dish_id"] for d in dishes if d["name"].lower() in hit]
    narrowed = [d["dish_id"] for d in dishes if d["name"].lower() in hit and d["restaurant"] and d["restaurant"].lower() in sentence]
    ids = list(dict.fromkeys(narrowed or ids))
    qty = None
    m = re.search(r"\badd (\d+|two|three|four|five|six|seven|eight|nine|ten)\b", sentence)
    if m:
        qty = _number(m.group(1))
    return {"dish_ids": ids, "ambiguous": len(hit) != 1 or len(ids) != 1, "quantity": qty}
