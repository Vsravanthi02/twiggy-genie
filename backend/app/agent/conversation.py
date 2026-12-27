"""Server-controlled conversation state for Genie: bounded, isolated, in memory.

Each conversation belongs to exactly one user and every lookup re-checks that; an unknown id and someone else's id are the same error.
Authoritative commerce data (cart, prices, orders, profile) is NEVER taken from here: this holds the dialogue, the approval state
machine and a few user-stated constraints. LIMITATIONS, stated honestly: it lives in this process, so a restart (or a second worker)
forgets every conversation and every pending approval, which therefore fail closed (the user simply asks to check out again).
There is no durable memory and none is claimed.
"""
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from app.agent.errors import ConversationNotFound, TooManyConversations


class ApprovalState(str, Enum):
    SHOPPING = "SHOPPING"
    AWAITING_ORDER_APPROVAL = "AWAITING_ORDER_APPROVAL"
    AWAITING_HIGH_VALUE_APPROVAL = "AWAITING_HIGH_VALUE_APPROVAL"
    PLACING_ORDER = "PLACING_ORDER"
    ORDER_PLACED = "ORDER_PLACED"
    APPROVAL_INVALIDATED = "APPROVAL_INVALIDATED"


@dataclass
class PendingApproval:
    """What the user is being asked to approve. Created ONLY by server code from a real service result, never from model output."""

    confirmation_id: str
    stage: str  # "initial" (confirmation A) or "challenge" (the second, high-value confirmation B)
    user_id: int
    conversation_id: str
    cart_id: int
    cart_version: int
    total: Decimal
    expires_at: datetime
    created_turn: int
    high_value: bool
    parent_confirmation_id: str | None = None
    approval_id: str = field(default_factory=lambda: "ap_" + secrets.token_urlsafe(12))
    attempted: bool = False  # set BEFORE placement is tried: an approval can be used at most once, whatever happens next


@dataclass
class ProcessedTurn:
    client_message_id: str
    turn_id: str
    status: str = "running"  # running | done
    events: list[dict] = field(default_factory=list)


@dataclass
class Conversation:
    id: str
    user_id: int
    created_at: float
    last_used: float
    turns: list[list[Any]] = field(default_factory=list)  # provider-native contents, grouped per user turn so trimming stays valid
    transcript: list[dict] = field(default_factory=list)  # plain text for the history endpoint
    state: ApprovalState = ApprovalState.SHOPPING
    pending: PendingApproval | None = None
    explicit_budget: Decimal | None = None  # a strict TOTAL the user stated in this conversation (not the stored default budget)
    session_allergens: set[str] = field(default_factory=set)  # allergies stated in this conversation, on top of the stored profile
    request_diet: str | None = None  # a diet the user explicitly asked for (jain / veg / eggetarian); only ever NARROWS the stored diet
    seen_names: set[str] = field(default_factory=set)  # lowercase restaurant and dish names that tool results in this conversation returned (what may be mentioned)
    known_restaurant_ids: set[str] = field(default_factory=set)  # restaurant ids seen in search results (get_menu is limited to these)
    known_order_ids: set[int] = field(default_factory=set)  # order ids seen in tool results or typed by the user
    # Phase 10.5.3: what "the second one", "it" and a "yes" to an offer refer to. Display data only; never authorises anything by itself.
    shown_refs: list[list[str]] = field(default_factory=list)  # dish ids of the last reply that showed results, in the order the reply named them
    shown_dishes: list[dict] = field(default_factory=list)  # {dish_id, name, restaurant} of those cards
    offer: dict | None = None  # Genie's offer to add ONE specific dish, valid only for the very next user message
    last_cart_dish: str | None = None  # the dish the latest successful Genie cart change touched ("make it two", "add one more")
    last_cart_turn: int = 0  # the turn of that change
    # Phase 10.6.1: what earlier results were based on, so a changed profile or chat restriction is noticed (saved with the conversation).
    results_basis: dict | None = None  # the restrictions the latest search or menu in this conversation ran under
    last_search: dict | None = None  # what that search looked for (dish, cuisine, budget...), never its restriction filters
    title: str = "New conversation"
    restored: bool = False  # rebuilt from the database after a restart / cache eviction (its approval state is NEVER restored as actionable)
    restore_notice: str | None = None  # shown to the user when a preview/approval that was open before the restart has been invalidated
    restored_rows: list | None = None  # stored messages the model context is rebuilt from, once, at the next turn
    turn_counter: int = 0
    busy: bool = False
    processed: OrderedDict = field(default_factory=OrderedDict)
    event_seq: int = 0

    def next_turn(self) -> tuple[int, str]:
        self.turn_counter += 1
        return self.turn_counter, f"t{self.turn_counter}"

    def add_turn(self, contents: list[Any], max_messages: int) -> None:
        self.turns.append(contents)
        while len(self.turns) > 1 and sum(len(t) for t in self.turns) > max_messages:
            self.turns.pop(0)

    def history(self) -> list[Any]:
        return [c for turn in self.turns for c in turn]

    def note(self, role: str, text: str, turn_id: str, ts: str, limit: int = 200) -> None:
        self.transcript.append({"role": role, "text": text, "turn_id": turn_id, "ts": ts})
        del self.transcript[:-limit]

    def remember_processed(self, entry: ProcessedTurn, keep: int = 20) -> None:
        self.processed[entry.client_message_id] = entry
        while len(self.processed) > keep:
            self.processed.popitem(last=False)


RESTORE_NOTICE = ("This chat was reopened after a restart, so the order preview that was open in it is no longer valid and nothing was placed. "
                  "Ask me to check out again for a fresh preview, then approve it.")
OPEN_APPROVAL_STATES = ("AWAITING_ORDER_APPROVAL", "AWAITING_HIGH_VALUE_APPROVAL", "PLACING_ORDER")


class ConversationStore:
    """Conversations in memory (a CACHE when a repository is attached) with the database as the authority.

    With a repository: create/delete write through; a miss in memory restores the conversation from the database for its OWNER only; evicting from memory
    (TTL, capacity) loses nothing because the history is saved. Restoring never revives an approval and never trusts a historical cart.
    Without a repository the behaviour is the original memory-only one (used by unit tests of the pure logic).
    """

    def __init__(self, *, ttl_seconds: float, max_total: int, max_per_user: int, clock: Callable[[], float] = time.time, repo=None, stored_cap: int = 100, restore_messages: int = 60):
        self.ttl, self.max_total, self.max_per_user, self._clock = ttl_seconds, max_total, max_per_user, clock
        self.repo, self.stored_cap, self.restore_messages = repo, stored_cap, restore_messages
        self._items: dict[str, Conversation] = {}
        self._starts: OrderedDict[tuple[int, str], str] = OrderedDict()  # (user, client_message_id) -> conversation id, for replayed first messages
        self._lock = threading.RLock()  # database work runs in worker threads, so the cache's own mutations are serialised

    def __len__(self) -> int:
        return len(self._items)

    def _expired(self, conv: Conversation) -> bool:
        return not conv.busy and self._clock() - conv.last_used > self.ttl

    def sweep(self) -> int:
        stale = [cid for cid, c in self._items.items() if self._expired(c)]
        for cid in stale:
            del self._items[cid]
        return len(stale)

    def drop_cache(self) -> None:
        """Forget everything in memory (what a process restart does). Used by tests and the test-only server; the database is untouched."""
        self._items.clear()
        self._starts.clear()

    def _make_room(self, user_id: int) -> None:
        mine = sorted((c for c in self._items.values() if c.user_id == user_id), key=lambda c: c.last_used)
        if len(mine) >= self.max_per_user:
            idle = [c for c in mine if not c.busy]
            if not idle:
                raise TooManyConversations()
            del self._items[idle[0].id]  # only the user's OWN oldest idle conversation is ever evicted from the cache
        if len(self._items) >= self.max_total:
            if self.repo is None:
                raise TooManyConversations()  # memory-only: never evict other users' conversations to make room
            idle = sorted((c for c in self._items.values() if not c.busy and c.pending is None), key=lambda c: c.last_used)
            if not idle:
                raise TooManyConversations()
            del self._items[idle[0].id]  # cache only: the evicted conversation is saved and restores on its next use

    def _create(self, user_id: int) -> Conversation:
        self.sweep()
        self._make_room(user_id)
        now = self._clock()
        conv = Conversation(id="c_" + secrets.token_urlsafe(24), user_id=user_id, created_at=now, last_used=now)
        if self.repo is not None:
            self.repo.create(user_id, conv.id)
            self.repo.prune(user_id, self.stored_cap, protect={conv.id} | {c.id for c in self._items.values() if c.user_id == user_id and c.busy})
        self._items[conv.id] = conv
        return conv

    def _get(self, user_id: int, conversation_id: str) -> Conversation:
        conv = self._items.get(conversation_id) if isinstance(conversation_id, str) else None
        if conv is not None and self._expired(conv):
            del self._items[conversation_id]
            conv = None
        if conv is None and self.repo is not None and isinstance(conversation_id, str):
            conv = self._restore(user_id, conversation_id)
        if conv is None or conv.user_id != user_id:
            raise ConversationNotFound()  # identical for "unknown", "expired" and "not yours"
        conv.last_used = self._clock()
        return conv

    def _restore(self, user_id: int, conversation_id: str) -> Conversation | None:
        stored = self.repo.load(user_id, conversation_id, message_limit=self.restore_messages)  # None unless it exists AND is this user's
        if stored is None:
            return None
        self.repo.mark_interrupted(conversation_id)  # a turn still "pending" belongs to a process that no longer exists: report it, never resume it
        self._make_room(user_id)
        ctx = stored.context
        now = self._clock()
        conv = Conversation(id=stored.id, user_id=user_id, created_at=now, last_used=now, title=stored.title, restored=True, turn_counter=stored.turn_counter,
                            explicit_budget=stored.explicit_budget, session_allergens=set(stored.session_allergens), request_diet=stored.request_diet,
                            seen_names=set(ctx.get("seen_names", [])), known_restaurant_ids=set(ctx.get("known_restaurant_ids", [])),
                            known_order_ids={int(i) for i in ctx.get("known_order_ids", [])}, restored_rows=stored.messages,
                            results_basis=ctx.get("results_basis") if isinstance(ctx.get("results_basis"), dict) else None,
                            last_search=ctx.get("last_search") if isinstance(ctx.get("last_search"), dict) else None)
        if stored.last_state in OPEN_APPROVAL_STATES:
            conv.state, conv.restore_notice = ApprovalState.APPROVAL_INVALIDATED, RESTORE_NOTICE
        self._items[conv.id] = conv
        return conv

    def _delete(self, user_id: int, conversation_id: str) -> None:
        conv = self.get(user_id, conversation_id)
        if conv.busy:
            from app.agent.errors import ConversationBusy

            raise ConversationBusy()
        if self.repo is not None:
            self.repo.delete(user_id, conversation_id)
        self._items.pop(conv.id, None)

    def _find_start(self, user_id: int, client_message_id: str) -> Conversation | None:
        cid = self._starts.get((user_id, client_message_id))
        if cid is None and self.repo is not None:
            found = self.repo.find_client_message(user_id, client_message_id)
            cid = found[0] if found else None
        if cid is None:
            return None
        try:
            return self.get(user_id, cid)
        except ConversationNotFound:
            return None

    def create(self, user_id: int) -> Conversation:
        with self._lock:
            return self._create(user_id)

    def get(self, user_id: int, conversation_id: str) -> Conversation:
        with self._lock:
            return self._get(user_id, conversation_id)

    def delete(self, user_id: int, conversation_id: str) -> None:
        with self._lock:
            self._delete(user_id, conversation_id)

    def find_start(self, user_id: int, client_message_id: str) -> Conversation | None:
        with self._lock:
            return self._find_start(user_id, client_message_id)

    def remember_start(self, user_id: int, client_message_id: str, conversation_id: str, keep: int = 2000) -> None:
        self._starts[(user_id, client_message_id)] = conversation_id
        while len(self._starts) > keep:
            self._starts.popitem(last=False)
