"""The deterministic approval gate: conservative recognition of "yes" and the server-controlled approval state machine.

Nothing here reads model output. A pending approval is created only by server code from a real `preview_order` result (or from the
structured high-value challenge error), and an order may be attempted only when ALL of these hold: the approval exists, belongs to
this user and conversation, was created in an EARLIER turn than the user message being processed, has not been attempted, has not
expired, and the user's message is an unambiguous, unconditional yes. Anything doubtful fails closed (no placement).
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum

from app.agent.conversation import ApprovalState, Conversation, PendingApproval

EXPIRY_MARGIN = timedelta(seconds=5)  # do not start placing a confirmation that is about to expire


class Reply(str, Enum):
    APPROVE = "APPROVE"  # a plain, unconditional yes
    REJECT = "REJECT"  # a plain no / cancel / wait
    ASK = "ASK"  # ambiguous or a question: keep the pending approval and ask again
    OTHER = "OTHER"  # anything else, including a yes mixed with changes: the pending approval is dropped


_AFFIRM = r"(?:yes|yeah|yep|yup|sure|ok|okay|alright|affirmative|confirm|confirmed|approve|approved|proceed|go ahead|do it|order it|place it|place (?:the|my|this) order|place order|confirm (?:the|my|this) order|confirm order|go ahead and place (?:the|my|this) order|go ahead and place it|go ahead and confirm|go ahead and order)"
_FILLER = r"(?:please|pls|now|thanks|thank you|thx|genie|kindly|asap)"
_APPROVE_RE = re.compile(rf"(?:(?:{_AFFIRM}|{_FILLER})(?: |$))+")
_REJECT_RE = re.compile(r"(?:(?:no|nope|nah|cancel|cancel it|stop|do not|don t|dont|(?:do not|don t|dont) (?:place|order|confirm|proceed)(?: it| this| the order| my order)?|not now|not yet|wait|hold on|hold up|never mind|nevermind|forget it|abort|no thanks|no thank you|changed my mind|i changed my mind)(?: |$))+")
_CHANGE_VERBS = re.compile(r"\b(?:change|make it|make that|add|remove|delete|replace|swap|instead|quantity|more|less|another|extra|fewer|reduce|increase|switch|different|update|edit|modify)\b")
_CONDITIONAL = re.compile(r"\b(?:if|unless|but|only|except|however|provided|as long as|depending|assuming|once|when|until|after|before)\b")
_QUESTION_START = re.compile(r"^(?:what|why|how|when|where|who|can|could|should|would|is|are|do|does|did|will|which|whats)\b")
_QUOTE_RE = re.compile(r"[\"“”`]|(?:^|\s)'[^']*'(?:\s|$)")
_MARKUP_RE = re.compile(r"[<>{}\[\]]")


def normalize(text: str) -> str:
    text = text.lower().replace("’", "'").replace("‘", "'")
    text = re.sub(r"[^a-z0-9₹ ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def classify_reply(raw: str) -> Reply:
    """Classify a user message that arrives while an approval is pending. Strict by design: when in doubt it is not approval."""
    if not isinstance(raw, str) or not raw.strip():
        return Reply.OTHER
    text = normalize(raw)
    words = len(text.split())
    quoted = bool(_QUOTE_RE.search(raw))
    if _MARKUP_RE.search(raw):
        return Reply.OTHER
    if quoted:  # approval text inside quotation marks is a quotation, not an approval
        return Reply.ASK if words <= 4 and _APPROVE_RE.fullmatch(text) else Reply.OTHER
    if "?" in raw:  # a question mark always means "not a plain yes"
        return Reply.ASK if words <= 14 else Reply.OTHER
    if _APPROVE_RE.fullmatch(text) and re.search(_AFFIRM, text):
        return Reply.APPROVE
    if _REJECT_RE.fullmatch(text):
        return Reply.REJECT
    if _QUESTION_START.match(text):
        return Reply.ASK if words <= 14 else Reply.OTHER
    starts_affirmative = bool(re.match(rf"{_AFFIRM}\b", text))
    if starts_affirmative and not _CHANGE_VERBS.search(text) and _CONDITIONAL.search(text):
        return Reply.ASK  # "yes, if it is cheap": a condition cannot be approved; ask for a plain yes
    return Reply.OTHER


_CHECKOUT_RE = re.compile(
    r"(?:(?:please|pls|ok|okay|now|genie)(?: |$))*(?:(?:i m |im |i am |we are |lets |let s )?(?:ready to )?(?:check ?out|proceed to checkout|go to checkout)|"
    r"(?:review|preview|show)(?: me)?(?: my| the| this)? order)(?:(?: |$)(?:please|pls|now|thanks|thank you))*")


def is_checkout_request(raw: str) -> bool:
    """A strict "take me to checkout" message ("checkout", "checkout please", "review my order"...). It only ever asks for a PREVIEW; it can
    never place anything. Handling it without the model keeps ordering available when the free-tier model quota is spent."""
    return isinstance(raw, str) and len(raw) <= 60 and "?" not in raw and bool(_CHECKOUT_RE.fullmatch(normalize(raw)))


@dataclass
class GateDecision:
    action: str  # place | reject | ask | passthrough | invalid
    reason: str | None = None


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def structurally_valid(conv: Conversation, turn_number: int, now: datetime) -> str | None:
    """Return None if the pending approval may be acted on in this turn, else the reason it may not."""
    p = conv.pending
    if p is None or conv.state not in (ApprovalState.AWAITING_ORDER_APPROVAL, ApprovalState.AWAITING_HIGH_VALUE_APPROVAL):
        return "NO_PENDING_APPROVAL"
    if p.user_id != conv.user_id or p.conversation_id != conv.id:
        return "APPROVAL_OWNERSHIP_MISMATCH"
    if turn_number <= p.created_turn:
        return "APPROVAL_NOT_AFTER_PREVIEW"  # the same turn that created it can never place it
    if p.attempted:
        return "APPROVAL_ALREADY_USED"
    if now + EXPIRY_MARGIN >= _utc(p.expires_at):
        return "CONFIRMATION_EXPIRED"
    return None


def decide(conv: Conversation, text: str, turn_number: int, now: datetime) -> GateDecision:
    """Decide what a new user message means for the pending approval (if any)."""
    if conv.pending is None or conv.state not in (ApprovalState.AWAITING_ORDER_APPROVAL, ApprovalState.AWAITING_HIGH_VALUE_APPROVAL):
        return GateDecision("passthrough")
    reply = classify_reply(text)
    if reply is Reply.REJECT:
        return GateDecision("reject")
    if reply is Reply.ASK:
        return GateDecision("ask")
    if reply is Reply.OTHER:
        return GateDecision("passthrough", "SUPERSEDED_BY_NEW_REQUEST")
    problem = structurally_valid(conv, turn_number, now)
    return GateDecision("place") if problem is None else GateDecision("invalid", problem)


def decide_structured(conv: Conversation, approval_id: str, decision: str, turn_number: int, now: datetime) -> GateDecision:
    """The same checks for a UI button. The approval id is the server-generated opaque id of THIS pending approval."""
    if conv.pending is None or conv.pending.approval_id != approval_id:
        return GateDecision("invalid", "APPROVAL_MISMATCH")
    if decision == "reject":
        return GateDecision("reject")
    problem = structurally_valid(conv, turn_number, now)
    return GateDecision("place") if problem is None else GateDecision("invalid", problem)


# ---- state transitions (only server code calls these) --------------------------------------------------------------
def record_preview(conv: Conversation, preview: dict, turn_number: int) -> PendingApproval:
    """Enter AWAITING_ORDER_APPROVAL from a REAL preview_order result."""
    expires = datetime.fromisoformat(str(preview["expires_at"]).replace("Z", "+00:00"))
    conv.pending = PendingApproval(
        confirmation_id=str(preview["confirmation_id"]), stage="initial", user_id=conv.user_id, conversation_id=conv.id,
        cart_id=int(preview["cart_id"]), cart_version=int(preview["cart_version"]), total=Decimal(str(preview["total"])),
        expires_at=expires, created_turn=turn_number, high_value=bool(preview.get("high_value_confirmation_required")),
    )
    conv.state = ApprovalState.AWAITING_ORDER_APPROVAL
    return conv.pending


def record_challenge(conv: Conversation, original: PendingApproval, details: dict, turn_number: int) -> PendingApproval | None:
    """Enter AWAITING_HIGH_VALUE_APPROVAL from the backend's structured HIGH_VALUE_CONFIRMATION_REQUIRED error.

    The new id is accepted only if it is a canonical UUID that differs from A and the backend says it replaces exactly A.
    """
    import uuid

    try:
        new_id = str(uuid.UUID(str(details.get("confirmation_id"))))
        replaces = str(uuid.UUID(str(details.get("replaces_confirmation_id"))))
        expires = datetime.fromisoformat(str(details["expires_at"]).replace("Z", "+00:00"))
        total = Decimal(str(details["total"]))
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return None
    if new_id == original.confirmation_id or replaces != original.confirmation_id or total != original.total:
        return None
    conv.pending = PendingApproval(
        confirmation_id=new_id, stage="challenge", user_id=original.user_id, conversation_id=original.conversation_id,
        cart_id=original.cart_id, cart_version=original.cart_version, total=total, expires_at=expires, created_turn=turn_number,
        high_value=True, parent_confirmation_id=original.confirmation_id,
    )
    conv.state = ApprovalState.AWAITING_HIGH_VALUE_APPROVAL
    return conv.pending


def invalidate(conv: Conversation, reason: str) -> str | None:
    """Drop any pending approval. Returns the reason if there was one to drop."""
    if conv.pending is None:
        return None
    conv.pending = None
    conv.state = ApprovalState.APPROVAL_INVALIDATED
    return reason


def mark_placed(conv: Conversation) -> None:
    conv.pending = None
    conv.state = ApprovalState.ORDER_PLACED
