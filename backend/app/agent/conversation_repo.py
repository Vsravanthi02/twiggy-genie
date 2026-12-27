"""Database access for durable conversations. Plain synchronous functions with SHORT transactions: callers run them in a worker thread, and nothing here
is ever held open while waiting for the model.

Everything is scoped by user: a conversation id that exists but belongs to someone else behaves exactly like one that does not exist.
No credentials, bearer tokens, API keys, confirmation ids or approval ids are written here.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.models import Conversation as ConversationRow
from app.models import ConversationMessage as MessageRow

MAX_CONTEXT_ITEMS = 400  # bounds on the persisted "what may be mentioned" sets
TITLE_MAX = 60


def now() -> datetime:
    return datetime.now(timezone.utc)


def make_title(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    return (t[: TITLE_MAX - 1] + "…") if len(t) > TITLE_MAX else (t or "New conversation")


@dataclass
class StoredMessage:
    seq: int
    role: str
    kind: str
    text: str
    turn_id: str
    client_message_id: str | None
    status: str
    tool_trace: list | None
    created_at: datetime


@dataclass
class StoredConversation:
    id: str
    user_id: int
    title: str
    created_at: datetime
    updated_at: datetime
    turn_counter: int
    explicit_budget: Decimal | None
    session_allergens: list[str]
    request_diet: str | None
    context: dict
    last_state: str
    messages: list[StoredMessage] = field(default_factory=list)


def _msg(m: MessageRow) -> StoredMessage:
    return StoredMessage(m.seq, m.role, m.kind, m.text, m.turn_id, m.client_message_id, m.status, m.tool_trace, m.created_at)


class ConversationRepo:
    def __init__(self, get_session_factory: Callable[[], sessionmaker]):
        self._factory = get_session_factory

    def _session(self) -> Session:
        return self._factory()()

    # ---- lifecycle -----------------------------------------------------------------------------------------------------
    def create(self, user_id: int, conversation_id: str) -> None:
        with self._session() as db, db.begin():
            ts = now()
            db.add(ConversationRow(id=conversation_id, user_id=user_id, title="New conversation", created_at=ts, updated_at=ts, session_allergens=[], context={}))

    def exists(self, user_id: int, conversation_id: str) -> bool:
        with self._session() as db:
            return db.scalar(select(func.count()).select_from(ConversationRow).where(ConversationRow.id == conversation_id, ConversationRow.user_id == user_id)) == 1

    def load(self, user_id: int, conversation_id: str, message_limit: int | None = None) -> StoredConversation | None:
        """The conversation (with its most recent `message_limit` messages, oldest first), or None if it does not exist or is not this user's."""
        with self._session() as db:
            c = db.scalar(select(ConversationRow).where(ConversationRow.id == conversation_id, ConversationRow.user_id == user_id))
            if c is None:
                return None
            q = select(MessageRow).where(MessageRow.conversation_id == conversation_id).order_by(MessageRow.seq.desc())
            if message_limit:
                q = q.limit(message_limit)
            rows = list(reversed(db.scalars(q).all()))
            return StoredConversation(c.id, c.user_id, c.title, c.created_at, c.updated_at, c.turn_counter, c.explicit_budget, list(c.session_allergens or []), c.request_diet,
                                      dict(c.context or {}), c.last_state, [_msg(m) for m in rows])

    def mark_interrupted(self, conversation_id: str) -> int:
        """Turns that were running when a previous process died: they are reported as interrupted, never resumed or repeated."""
        with self._session() as db, db.begin():
            return db.execute(update(MessageRow).where(MessageRow.conversation_id == conversation_id, MessageRow.status == "pending").values(status="interrupted")).rowcount

    def delete(self, user_id: int, conversation_id: str) -> bool:
        with self._session() as db, db.begin():
            if db.scalar(select(func.count()).select_from(ConversationRow).where(ConversationRow.id == conversation_id, ConversationRow.user_id == user_id)) != 1:
                return False
            db.execute(delete(MessageRow).where(MessageRow.conversation_id == conversation_id))  # explicit (SQLite only cascades with foreign keys switched on)
            db.execute(delete(ConversationRow).where(ConversationRow.id == conversation_id))
            return True

    def prune(self, user_id: int, keep: int, protect: set[str]) -> int:
        """Retention: keep each user's `keep` most recently active conversations; older ones (never a protected/active one) are deleted."""
        with self._session() as db, db.begin():
            ids = db.scalars(select(ConversationRow.id).where(ConversationRow.user_id == user_id).order_by(ConversationRow.updated_at.desc(), ConversationRow.id)).all()
            old = [i for i in ids[keep:] if i not in protect]
            if old:
                db.execute(delete(MessageRow).where(MessageRow.conversation_id.in_(old)))
                db.execute(delete(ConversationRow).where(ConversationRow.id.in_(old)))
            return len(old)

    # ---- reading for the API ------------------------------------------------------------------------------------------------
    def list_for_user(self, user_id: int, limit: int, offset: int) -> tuple[list[dict], int]:
        with self._session() as db:
            total = db.scalar(select(func.count()).select_from(ConversationRow).where(ConversationRow.user_id == user_id)) or 0
            rows = db.execute(select(ConversationRow.id, ConversationRow.title, ConversationRow.created_at, ConversationRow.updated_at)
                              .where(ConversationRow.user_id == user_id).order_by(ConversationRow.updated_at.desc(), ConversationRow.id).limit(limit).offset(offset)).all()
            counts = dict(db.execute(select(MessageRow.conversation_id, func.count()).where(MessageRow.conversation_id.in_([r.id for r in rows]), MessageRow.kind == "message")
                                     .group_by(MessageRow.conversation_id)).all()) if rows else {}
            return [{"conversation_id": r.id, "title": r.title, "created_at": r.created_at, "updated_at": r.updated_at, "message_count": counts.get(r.id, 0)} for r in rows], total

    def find_client_message(self, user_id: int, client_message_id: str, conversation_id: str | None = None) -> tuple[str, StoredMessage, StoredMessage | None] | None:
        """The user's earlier turn started by this client_message_id: (conversation id, the user row, its assistant row if the turn finished)."""
        with self._session() as db:
            q = (select(MessageRow).join(ConversationRow, ConversationRow.id == MessageRow.conversation_id)
                 .where(ConversationRow.user_id == user_id, MessageRow.client_message_id == client_message_id))
            if conversation_id:
                q = q.where(MessageRow.conversation_id == conversation_id)
            row = db.scalar(q)
            if row is None:
                return None
            reply = db.scalar(select(MessageRow).where(MessageRow.conversation_id == row.conversation_id, MessageRow.turn_id == row.turn_id, MessageRow.role == "assistant"))
            return row.conversation_id, _msg(row), (_msg(reply) if reply else None)

    # ---- writing a turn --------------------------------------------------------------------------------------------------------
    def begin_turn(self, conversation_id: str, *, turn_number: int, turn_id: str, client_message_id: str, text: str, kind: str, restrictions: dict, context: dict) -> int:
        """Record the user's message as PENDING (so a crash leaves evidence of the turn) and the restrictions stated so far. One short transaction."""
        with self._session() as db, db.begin():
            seq = (db.scalar(select(func.max(MessageRow.seq)).where(MessageRow.conversation_id == conversation_id)) or 0) + 1
            db.add(MessageRow(conversation_id=conversation_id, seq=seq, role="user", kind=kind, text=text, turn_id=turn_id, client_message_id=client_message_id, status="pending", created_at=now()))
            conv = db.get(ConversationRow, conversation_id)
            if kind == "message" and conv.title == "New conversation":
                conv.title = make_title(text)
            self._apply_state(conv, turn_number, restrictions, context)
            conv.updated_at = now()
            return seq

    def save_restrictions(self, conversation_id: str, restrictions: dict, context: dict) -> None:
        """Persist what the user just said about allergies, diet or budget right away (not only at the end of the turn)."""
        with self._session() as db, db.begin():
            conv = db.get(ConversationRow, conversation_id)
            if conv is not None:
                self._apply_state(conv, None, restrictions, context)

    def finish_turn(self, conversation_id: str, *, turn_number: int, turn_id: str, status: str, text: str, tool_trace: list | None, last_state: str, restrictions: dict, context: dict) -> None:
        with self._session() as db, db.begin():
            seq = (db.scalar(select(func.max(MessageRow.seq)).where(MessageRow.conversation_id == conversation_id)) or 0) + 1
            db.add(MessageRow(conversation_id=conversation_id, seq=seq, role="assistant", kind="message", text=text, turn_id=turn_id, status=status, tool_trace=tool_trace, created_at=now()))
            db.execute(update(MessageRow).where(MessageRow.conversation_id == conversation_id, MessageRow.turn_id == turn_id, MessageRow.role == "user").values(status=status))
            conv = db.get(ConversationRow, conversation_id)
            self._apply_state(conv, turn_number, restrictions, context)
            conv.last_state = last_state
            conv.updated_at = now()

    @staticmethod
    def _apply_state(conv: ConversationRow, turn_number: int | None, restrictions: dict, context: dict) -> None:
        if turn_number is not None:
            conv.turn_counter = max(conv.turn_counter, turn_number)
        conv.explicit_budget = restrictions.get("explicit_budget")
        conv.session_allergens = sorted(restrictions.get("session_allergens") or [])
        conv.request_diet = restrictions.get("request_diet")
        conv.context = {k: (dict(v) if isinstance(v, dict) else sorted(v)[:MAX_CONTEXT_ITEMS]) for k, v in context.items()}  # Phase 10.6.1: small dicts (results basis) as they are


def digest(name: str, payload: Any, limit: int = 700) -> str:
    """A short, plain-text reminder of what a tool returned (ids, names, prices), kept so that "add the first one" still works after a restart.
    Never contains ids that authorise anything (no confirmation ids, no approval ids)."""
    try:
        if name == "search_restaurants":
            parts = [f"{r['restaurant_id']} {r['name']}: " + ", ".join(f"{d['dish_id']} {d['name']} ₹{d['price']}" for d in r.get("matching_dishes", [])[:3]) for r in payload.get("results", [])[:5]]
            text = f"search found {payload.get('total', 0)} restaurant(s): " + " | ".join(parts)
        elif name == "get_menu":
            text = f"menu of {payload['restaurant']['name']} ({payload['restaurant']['restaurant_id']}): " + ", ".join(f"{i['dish_id']} {i['name']} ₹{i['price']}" for i in payload.get("items", [])[:8])
        elif name in ("view_cart", "add_to_cart", "set_item_quantity", "remove_item", "replace_item", "clear_cart"):
            text = "cart: " + (", ".join(f"{i['quantity']}x {i['dish_id']} {i['name']}" for i in payload.get("items", [])) or "empty") + f" total ₹{payload.get('total')}"
        elif name == "preview_order":
            text = f"order preview total ₹{payload.get('total')} (not placed)"
        elif name in ("track_order", "cancel_order"):
            o = payload.get("order", payload)
            text = f"order {o.get('order_id')} is {o.get('status')}"
        elif name == "list_my_orders":
            text = "orders: " + ", ".join(f"{o['order_id']} {o['status']}" for o in payload.get("orders", [])[:5])
        else:
            return ""
    except (KeyError, TypeError, AttributeError):
        return ""
    return text[:limit]


SNAPSHOT_RESTAURANTS = 5
SNAPSHOT_DISHES = 3
SNAPSHOT_MENU_ITEMS = 8


def snapshot(name: str, payload: Any) -> dict | None:
    """Phase 10.5.2: exactly what the result cards showed when the reply was made (the tool's own result, trimmed to what is drawn), so a saved chat is
    redrawn from it and never re-fetched with today's profile. Display data only: never ids that authorise anything. It is a historical record, not
    authoritative for price, allergen safety or checkout: those are always re-checked against current data."""
    try:
        if name == "search_restaurants":
            applied = payload.get("applied") or {}
            return {"kind": "search", "total": payload.get("total", 0),
                    "applied": {k: applied.get(k) for k in ("city", "diet", "request_diet", "allergens", "dish_category")},
                    "results": [{**{k: v for k, v in r.items() if k != "matching_dishes"}, "matching_dishes": [dict(d) for d in r.get("matching_dishes", [])[:SNAPSHOT_DISHES]]}
                                for r in payload.get("results", [])[:SNAPSHOT_RESTAURANTS]]}
        if name == "get_menu":
            return {"kind": "menu", "total": payload.get("total", 0), "restaurant": payload.get("restaurant"), "items": [dict(i) for i in payload.get("items", [])[:SNAPSHOT_MENU_ITEMS]]}
    except (AttributeError, TypeError):
        return None
    return None
