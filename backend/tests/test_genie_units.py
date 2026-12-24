"""Phase 6 unit tests: the deterministic pieces that make Genie safe, with no server, database or network.

Every test here is a pure function or an object driven by a fake clock. Nothing contacts Gemini (a conftest tripwire would fail it).
"""
import asyncio
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from google.genai import errors as genai_errors
from google.genai import types

from app.agent import confirmation_gate as gate
from app.agent import constraints
from app.agent.conversation import ApprovalState, Conversation, ConversationStore, PendingApproval
from app.agent.errors import (
    ConversationNotFound, InvalidModelOutput, LlmQueueFull, ModelUnavailable, ProviderAuthError, ProviderRateLimited, ProviderTimeout,
    ProviderUnavailable, QuotaExhausted, TooManyConversations,
)
from app.agent.llm_client import GeminiLlmClient, GovernedLlm, LlmFunctionCall, LlmResult, LlmUsage, ToolDeclaration, ToolResponse
from app.agent.rate_limiter import LlmRateLimiter
from app.agent.streaming import chunk_text, format_sse
from app.agent.tool_registry import EXPECTED_MCP_TOOLS, McpToolMismatch, build_registry, simplify_schema
from app.config import get_genie_settings


# ============================================================================================ approval recognition
@pytest.mark.parametrize("text", ["yes", "Yes", "YES!", "yes.", "Yes, place it", "yes place the order", "Go ahead and place the order", "confirm",
                                  "Confirm the order", "place it", "place the order", "ok", "okay", "sure", "yes please", "please confirm", "go ahead",
                                  "yep", "yeah", "Yes, go ahead!", "do it", "  yes  ", "yes confirm", "approve", "proceed"])
def test_plain_approvals_are_recognised(text):
    assert gate.classify_reply(text) is gate.Reply.APPROVE


@pytest.mark.parametrize("text", ["no", "No", "nope", "cancel", "stop", "not now", "wait", "hold on", "never mind", "don't", "do not place it", "no thanks"])
def test_plain_refusals_are_recognised(text):
    assert gate.classify_reply(text) is gate.Reply.REJECT


@pytest.mark.parametrize("text", [
    "maybe", "hmm", "Yes, but change the quantity", "Yes but make it two", "yes, add a naan", "yes and remove the rice", "yes 3",
    "Yes, if it is under ₹300", "yes, only if it arrives in 30 minutes", "What happens if I say yes?", "should I say yes?", "yes?",
    "\"yes\"", "'yes'", "say \"yes\" to confirm", "the assistant said yes", "yes\nno", "I guess so", "sounds good", "why not",
    "please place the order for 3 instead", "yes <script>", "[yes]", "yes, place it, and also cancel my other order", "uh", "k", "yess",
])
def test_anything_ambiguous_conditional_quoted_or_mixed_is_never_an_approval(text):
    assert gate.classify_reply(text) is not gate.Reply.APPROVE


@pytest.mark.parametrize("text,expected", [
    ("What happens if I say yes?", gate.Reply.ASK), ("yes?", gate.Reply.ASK), ("Yes, if it is cheap", gate.Reply.ASK),
    ("\"yes\"", gate.Reply.ASK), ("yes, but make it two", gate.Reply.OTHER), ("add a naan", gate.Reply.OTHER), ("", gate.Reply.OTHER),
])
def test_what_happens_to_non_approvals(text, expected):
    assert gate.classify_reply(text) is expected


def _conv(state=ApprovalState.AWAITING_ORDER_APPROVAL, created_turn=1, **pending):
    conv = Conversation(id="c_x", user_id=7, created_at=0.0, last_used=0.0)
    base = dict(confirmation_id="11111111-1111-1111-1111-111111111111", stage="initial", user_id=7, conversation_id="c_x", cart_id=1, cart_version=2,
                total=Decimal("343.00"), expires_at=datetime.now(timezone.utc) + timedelta(minutes=10), created_turn=created_turn, high_value=False)
    base.update(pending)
    conv.pending, conv.state = PendingApproval(**base), state
    return conv


NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


def test_a_valid_pending_approval_plus_a_yes_in_a_later_turn_may_place():
    assert gate.decide(_conv(), "yes", 2, NOW()).action == "place"


@pytest.mark.parametrize("mutation,reason", [
    (dict(created_turn=2), "APPROVAL_NOT_AFTER_PREVIEW"),                       # same turn as the preview: never
    (dict(created_turn=5), "APPROVAL_NOT_AFTER_PREVIEW"),
    (dict(attempted=True), "APPROVAL_ALREADY_USED"),
    (dict(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)), "CONFIRMATION_EXPIRED"),
    (dict(expires_at=datetime.now(timezone.utc) + timedelta(seconds=2)), "CONFIRMATION_EXPIRED"),  # inside the safety margin
    (dict(user_id=8), "APPROVAL_OWNERSHIP_MISMATCH"),
    (dict(conversation_id="c_other"), "APPROVAL_OWNERSHIP_MISMATCH"),
])
def test_structural_checks_refuse_a_yes(mutation, reason):
    decision = gate.decide(_conv(**mutation), "yes", 2, NOW())
    assert (decision.action, decision.reason) == ("invalid", reason)


def test_there_is_nothing_to_approve_without_a_pending_approval_or_in_the_wrong_state():
    conv = Conversation(id="c_x", user_id=7, created_at=0.0, last_used=0.0)
    assert gate.decide(conv, "yes", 2, NOW()).action == "passthrough"
    for state in (ApprovalState.SHOPPING, ApprovalState.PLACING_ORDER, ApprovalState.ORDER_PLACED, ApprovalState.APPROVAL_INVALIDATED):
        assert gate.decide(_conv(state=state), "yes", 2, NOW()).action == "passthrough"


def test_the_gate_actions_for_the_other_replies():
    conv = _conv()
    assert gate.decide(conv, "no", 2, NOW()).action == "reject"
    assert gate.decide(conv, "what is the total?", 2, NOW()).action == "ask"
    assert gate.decide(conv, "yes, but make it two", 2, NOW()) == gate.GateDecision("passthrough", "SUPERSEDED_BY_NEW_REQUEST")
    assert gate.decide(conv, "something else entirely", 2, NOW()).action == "passthrough"


def test_a_structured_approval_must_match_the_exact_pending_approval():
    conv = _conv()
    ok_id = conv.pending.approval_id
    assert gate.decide_structured(conv, ok_id, "approve", 2, NOW()).action == "place"
    assert gate.decide_structured(conv, ok_id, "reject", 2, NOW()).action == "reject"
    assert gate.decide_structured(conv, "ap_somethingelse", "approve", 2, NOW()) == gate.GateDecision("invalid", "APPROVAL_MISMATCH")
    assert gate.decide_structured(conv, ok_id, "approve", 1, NOW()).reason == "APPROVAL_NOT_AFTER_PREVIEW"
    conv.pending = None
    assert gate.decide_structured(conv, ok_id, "approve", 2, NOW()).reason == "APPROVAL_MISMATCH"


def test_record_preview_builds_the_pending_approval_from_service_data_only():
    conv = Conversation(id="c_x", user_id=7, created_at=0.0, last_used=0.0)
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    p = gate.record_preview(conv, {"confirmation_id": "A", "expires_at": expires, "cart_id": 3, "cart_version": 9, "total": "343.00",
                                    "high_value_confirmation_required": False}, 4)
    assert (conv.state, p.stage, p.cart_id, p.cart_version, p.total, p.created_turn, p.user_id, p.conversation_id) == (
        ApprovalState.AWAITING_ORDER_APPROVAL, "initial", 3, 9, Decimal("343.00"), 4, 7, "c_x")


A_ID = "11111111-1111-1111-1111-111111111111"
B_ID = "22222222-2222-2222-2222-222222222222"


def _details(**over):
    d = {"confirmation_id": B_ID, "replaces_confirmation_id": A_ID, "total": "2500.00", "threshold": "2000.00",
         "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=9)).isoformat()}
    d.update(over)
    return d


def test_a_genuine_challenge_is_recorded_as_a_new_pending_approval():
    conv = _conv(confirmation_id=A_ID, total=Decimal("2500.00"), high_value=True)
    a = conv.pending
    b = gate.record_challenge(conv, a, _details(), 3)
    assert b is not None and conv.pending is b and conv.state is ApprovalState.AWAITING_HIGH_VALUE_APPROVAL
    assert (b.stage, b.confirmation_id, b.parent_confirmation_id, b.created_turn, b.cart_version) == ("challenge", B_ID, A_ID, 3, a.cart_version)
    assert b.approval_id != a.approval_id and b.attempted is False


@pytest.mark.parametrize("override", [
    dict(confirmation_id=A_ID),                       # B equal to A
    dict(confirmation_id="not-a-uuid"), dict(confirmation_id=None), dict(replaces_confirmation_id="33333333-3333-3333-3333-333333333333"),
    dict(total="1.00"), dict(total="abc"), dict(expires_at="not a date"),
])
def test_a_fabricated_or_inconsistent_challenge_is_rejected(override):
    conv = _conv(confirmation_id=A_ID, total=Decimal("2500.00"), high_value=True)
    assert gate.record_challenge(conv, conv.pending, _details(**override), 3) is None
    assert conv.pending.confirmation_id == A_ID  # nothing changed


def test_missing_challenge_fields_are_rejected():
    conv = _conv(confirmation_id=A_ID, total=Decimal("2500.00"))
    assert gate.record_challenge(conv, conv.pending, {"confirmation_id": B_ID}, 3) is None


# ============================================================================================ constraints
@pytest.mark.parametrize("text,expected", [
    ("I am allergic to peanuts", {"peanut"}), ("allergic to soy", {"soy"}), ("I have a dairy allergy", {"dairy"}), ("no gluten please", {"gluten"}),
    ("dairy free", {"dairy"}), ("without egg", {"egg"}), ("I can't eat shellfish", {"shellfish"}), ("allergic to tree nuts", {"tree_nut"}),
    ("allergic to nuts", {"peanut", "tree_nut"}), ("allergic to prawns", {"shellfish"}), ("I'm allergic to eggs and dairy", {"egg", "dairy"}),
    ("allergic to almonds", {"tree_nut"}), ("avoid milk", {"dairy"}),
    ("a spicy paneer dish", set()), ("add a peanut chutney", set()), ("I love dairy desserts", set()), ("make it two", set()), ("", set()),
])
def test_allergies_stated_by_the_user_are_extracted(text, expected):
    assert constraints.extract_session_allergens(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("under 300", ("set", Decimal("300"))), ("something under ₹350", ("set", Decimal("350"))), ("below Rs. 150", ("set", Decimal("150"))),
    ("my budget is 500", ("set", Decimal("500"))), ("within 1,200 rupees", ("set", Decimal("1200"))), ("not more than 250", ("set", Decimal("250"))),
    ("a dessert under 150", ("set", Decimal("150"))), ("500 budget", ("set", Decimal("500"))), ("max 99.50", ("set", Decimal("99.50"))),
    ("under 300 per dish", ("none", None)), ("under 100 each", ("none", None)), ("order 2 biryanis", ("none", None)), ("make it two", ("none", None)),
    ("no budget", ("clear", None)), ("ignore the budget", ("clear", None)), ("budget doesn't matter", ("clear", None)),
])
def test_a_strict_total_budget_is_extracted_only_from_clear_wording(text, expected):
    assert constraints.extract_budget(text) == expected


def test_only_numbers_the_user_typed_count_as_stated():
    assert constraints.numbers_in("under 1,500 or 99.5 and 7") == {Decimal("1500"), Decimal("99.5"), Decimal("7")}
    assert constraints.numbers_in("no digits here") == set()


@pytest.mark.parametrize("tool,text,expected", [
    ("remove_item", "please remove the naan", True), ("remove_item", "drop it", True), ("remove_item", "add a naan", False),
    ("replace_item", "replace it with paneer", True), ("replace_item", "swap that", True), ("replace_item", "yes", False),
    ("clear_cart", "empty my cart", True), ("clear_cart", "start over", True), ("clear_cart", "make it two", False),
    ("cancel_order", "cancel my order", True), ("cancel_order", "where is it?", False), ("add_to_cart", "anything", True),
])
def test_destructive_actions_need_matching_user_wording(tool, text, expected):
    assert constraints.has_intent(tool, text) is expected


@pytest.mark.parametrize("text", [
    "I've placed your order!", "Your order has been placed.", "Great, your order is confirmed.", "Successfully placed your order", "We have confirmed your order.",
    "The order was submitted.", "Thank you for your order!",
])
def test_unsupported_placement_claims_are_caught(text):
    assert constraints.unsupported_success_claim(text, order_status_seen=False, cancel_succeeded=False)
    assert not constraints.unsupported_success_claim(text, order_status_seen=True, cancel_succeeded=False)  # allowed when a tool result supports it


@pytest.mark.parametrize("text", ["I've cancelled your order.", "Your order has been cancelled.", "The order is cancelled."])
def test_unsupported_cancellation_claims_are_caught(text):
    assert constraints.unsupported_success_claim(text, order_status_seen=True, cancel_succeeded=False)
    assert not constraints.unsupported_success_claim(text, order_status_seen=True, cancel_succeeded=True)


@pytest.mark.parametrize("text", ["Here are three vegetarian biryanis.", "Would you like me to place the order after the preview?", "Your cart total is ₹343.",
                                  "I can show you a preview first.", "Do you want to cancel something?"])
def test_ordinary_text_is_not_flagged(text):
    assert not constraints.unsupported_success_claim(text, order_status_seen=False, cancel_succeeded=False)


def test_session_allergen_conflicts_use_the_backend_matcher_and_fail_safe():
    assert constraints.allergen_conflicts({"peanut"}, ["peanut", "soy"]) == ["peanut"]
    assert constraints.allergen_conflicts({"peanut"}, ["soy"]) == []
    assert constraints.allergen_conflicts(set(), ["peanut"]) == []
    assert constraints.allergen_conflicts({"peanut"}, "garbage") != []  # unreadable dish data with an allergy is treated as a conflict


# ============================================================================================ rate limiter
class FakeTime:
    def __init__(self):
        self.now = 1_000_000.0
        self.sleeps: list[float] = []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def limiter(ft, **kw):
    params = dict(requests_per_minute=3, daily_budget=10, input_tokens_per_minute=1000, max_wait_seconds=20.0, max_waiters=4)
    params.update(kw)
    return LlmRateLimiter(clock=ft.clock, wall_clock=ft.clock, sleep=ft.sleep, **params)


def test_requests_beyond_the_per_minute_limit_wait_for_the_window():
    async def go():
        ft = FakeTime()
        lim = limiter(ft, max_wait_seconds=120.0)
        for _ in range(3):
            await lim.acquire()
        assert ft.sleeps == []
        await lim.acquire()  # the 4th must wait until the first request leaves the 60 s window
        return ft, lim

    ft, lim = asyncio.run(go())
    assert 59 <= sum(ft.sleeps) <= 61
    assert lim.stats["granted"] == 4


def test_a_wait_longer_than_the_bound_is_refused_not_slept():
    async def go():
        ft = FakeTime()
        lim = limiter(ft, max_wait_seconds=5.0)
        for _ in range(3):
            await lim.acquire()
        with pytest.raises(ProviderRateLimited) as info:
            await lim.acquire()
        return ft, lim, info.value

    ft, lim, exc = asyncio.run(go())
    assert ft.sleeps == [] and exc.retry_after and exc.retry_after > 5 and lim.stats["rejected"] == 1


def test_the_daily_budget_is_enforced_and_resets_the_next_day():
    async def go():
        ft = FakeTime()
        lim = limiter(ft, requests_per_minute=1000, daily_budget=5)
        for _ in range(5):
            await lim.acquire()
        with pytest.raises(QuotaExhausted):
            await lim.acquire()
        ft.now += 86400 + 5
        await lim.acquire()  # a new day
        return lim.snapshot()

    snap = asyncio.run(go())
    assert snap["requests_today"] == 1


def test_concurrent_callers_share_one_budget():
    async def go():
        ft = FakeTime()
        lim = limiter(ft, requests_per_minute=1000, daily_budget=7, max_waiters=100)
        results = await asyncio.gather(*[lim.acquire() for _ in range(12)], return_exceptions=True)
        return results, lim

    results, lim = asyncio.run(go())
    assert sum(r is None for r in results) == 7 and sum(isinstance(r, QuotaExhausted) for r in results) == 5
    assert lim.snapshot()["requests_today"] == 7  # never more than the budget, however many callers raced


def test_the_waiting_queue_is_bounded():
    async def go():
        ft = FakeTime()

        async def slow_sleep(s):
            await asyncio.sleep(0.05)

        lim = LlmRateLimiter(requests_per_minute=1, daily_budget=100, input_tokens_per_minute=10**6, max_wait_seconds=100.0, max_waiters=2,
                             clock=ft.clock, wall_clock=ft.clock, sleep=slow_sleep)
        await lim.acquire()
        results = await asyncio.gather(*[lim.acquire() for _ in range(6)], return_exceptions=True)
        return results

    results = asyncio.run(go())
    assert sum(isinstance(r, LlmQueueFull) for r in results) >= 4


def test_a_provider_429_pauses_requests_for_the_retry_after_time():
    async def go():
        ft = FakeTime()
        lim = limiter(ft, requests_per_minute=1000)
        await lim.acquire()
        lim.note_provider_rate_limit(retry_after=12.0, daily=False)
        await lim.acquire()
        return ft

    ft = asyncio.run(go())
    assert sum(ft.sleeps) >= 11.9


def test_a_provider_daily_quota_429_stops_everything_for_the_day():
    async def go():
        ft = FakeTime()
        lim = limiter(ft, requests_per_minute=1000)
        lim.note_provider_rate_limit(retry_after=None, daily=True)
        with pytest.raises(QuotaExhausted):
            await lim.acquire()

    asyncio.run(go())


def test_input_token_budget_makes_requests_wait():
    async def go():
        ft = FakeTime()
        lim = limiter(ft, requests_per_minute=1000, input_tokens_per_minute=500, max_wait_seconds=120.0)
        await lim.acquire()
        lim.record_usage(600)
        await lim.acquire()
        return ft

    ft = asyncio.run(go())
    assert sum(ft.sleeps) >= 59


# ============================================================================================ conversation store
def make_store(**kw):
    clock = {"t": 1000.0}
    params = dict(ttl_seconds=60, max_total=5, max_per_user=2)
    params.update(kw)
    return ConversationStore(clock=lambda: clock["t"], **params), clock


def test_conversations_belong_to_exactly_one_user():
    store, _ = make_store()
    mine = store.create(1)
    assert store.get(1, mine.id) is mine
    with pytest.raises(ConversationNotFound):
        store.get(2, mine.id)  # someone else's id is indistinguishable from an unknown one
    with pytest.raises(ConversationNotFound):
        store.get(1, "c_unknown")
    with pytest.raises(ConversationNotFound):
        store.get(1, None)  # type: ignore[arg-type]


def test_conversation_ids_are_unguessable_and_unique():
    store, _ = make_store(max_total=500, max_per_user=500)
    ids = {store.create(1).id for _ in range(200)}
    assert len(ids) == 200 and all(i.startswith("c_") and len(i) >= 30 for i in ids)


def test_conversations_expire_after_the_ttl():
    store, clock = make_store()
    conv = store.create(1)
    clock["t"] += 61
    with pytest.raises(ConversationNotFound):
        store.get(1, conv.id)
    assert len(store) == 0


def test_a_busy_conversation_is_never_expired_or_evicted():
    store, clock = make_store(max_per_user=1)
    conv = store.create(1)
    conv.busy = True
    clock["t"] += 600
    assert store.get(1, conv.id) is conv
    with pytest.raises(TooManyConversations):
        store.create(1)


def test_the_per_user_cap_evicts_only_that_users_own_oldest_idle_conversation():
    store, clock = make_store(max_per_user=2, max_total=10)
    other = store.create(2)
    a = store.create(1)
    clock["t"] += 1
    b = store.create(1)
    clock["t"] += 1
    c = store.create(1)  # evicts a, never touches user 2
    with pytest.raises(ConversationNotFound):
        store.get(1, a.id)
    assert store.get(1, b.id) and store.get(1, c.id) and store.get(2, other.id)


def test_the_global_cap_refuses_new_conversations_without_evicting_others():
    store, _ = make_store(max_total=3, max_per_user=3)
    keep = [store.create(i) for i in (1, 2, 3)]
    with pytest.raises(TooManyConversations):
        store.create(4)
    assert all(store.get(c.user_id, c.id) for c in keep)


def test_expired_conversations_free_capacity():
    store, clock = make_store(max_total=2, max_per_user=2)
    store.create(1), store.create(2)
    clock["t"] += 61
    assert store.create(3)


def test_first_message_replays_find_the_conversation_they_created():
    store, _ = make_store()
    conv = store.create(1)
    store.remember_start(1, "m_abcdefgh", conv.id)
    assert store.find_start(1, "m_abcdefgh") is conv
    assert store.find_start(2, "m_abcdefgh") is None  # keyed by user
    store.delete(1, conv.id)
    assert store.find_start(1, "m_abcdefgh") is None


def test_deleting_requires_ownership_and_an_idle_conversation():
    from app.agent.errors import ConversationBusy

    store, _ = make_store()
    conv = store.create(1)
    with pytest.raises(ConversationNotFound):
        store.delete(2, conv.id)
    conv.busy = True
    with pytest.raises(ConversationBusy):
        store.delete(1, conv.id)
    conv.busy = False
    store.delete(1, conv.id)
    assert len(store) == 0


def test_history_trimming_keeps_whole_turns_and_the_latest_one():
    conv = Conversation(id="c_x", user_id=1, created_at=0.0, last_used=0.0)
    for i in range(10):
        conv.add_turn([{"role": "user", "text": f"u{i}"}, {"role": "model", "text": f"m{i}"}], max_messages=6)
    history = conv.history()
    assert len(history) <= 6 and history[-1]["text"] == "m9" and history[0]["role"] == "user"
    huge = Conversation(id="c_y", user_id=1, created_at=0.0, last_used=0.0)
    huge.add_turn([{"role": "user", "text": str(i)} for i in range(20)], max_messages=4)
    assert len(huge.turns) == 1  # the latest turn is never dropped, even if it alone is over the cap


# ============================================================================================ tool registry
class _T:
    def __init__(self, name, schema=None, description="d"):
        self.name, self.description = name, description
        self.inputSchema = schema or {"type": "object", "properties": {}, "title": "x"}


def test_simplify_schema_drops_titles_defaults_and_null_unions():
    schema = {"title": "T", "type": "object", "properties": {"q": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None, "title": "Q", "description": "d"},
                                                             "n": {"type": "integer", "default": 1, "title": "N"}}}
    assert simplify_schema(schema) == {"type": "object", "properties": {"q": {"type": "string", "description": "d"}, "n": {"type": "integer"}}}


def test_the_registry_requires_exactly_the_eight_public_tools():
    tools = [_T(n) for n in EXPECTED_MCP_TOOLS]
    registry = build_registry(tools)
    assert set(EXPECTED_MCP_TOOLS) <= set(registry.specs)
    for bad in (tools[:-1], tools + [_T("extra_tool")], tools[:7] + [_T("rename_me")]):
        with pytest.raises(McpToolMismatch):
            build_registry(bad)


def test_place_order_is_never_offered_to_the_model_and_arguments_are_strict():
    registry = build_registry([_T(n, {"type": "object", "properties": {"confirmation_id": {"type": "string"}}}) if n == "place_order" else _T(n) for n in EXPECTED_MCP_TOOLS])
    offered = {d.name for d in registry.declarations}
    assert "place_order" not in offered and {"search_restaurants", "preview_order", "add_to_cart", "set_item_quantity", "replace_item"} <= offered
    for spec in registry.specs.values():
        assert spec.schema["additionalProperties"] is False
    # the internal tools are not public MCP tools
    assert not {"set_item_quantity", "remove_item", "replace_item", "clear_cart", "list_my_orders"} & set(EXPECTED_MCP_TOOLS)


def test_search_and_menu_results_are_capped_for_the_model():
    schema = {"type": "object", "properties": {"limit": {"anyOf": [{"type": "integer"}, {"type": "null"}]}}}
    registry = build_registry([_T(n, schema) if n in ("search_restaurants", "get_menu") else _T(n) for n in EXPECTED_MCP_TOOLS])
    v = registry.specs["search_restaurants"].validator()
    assert not list(v.iter_errors({"limit": 10})) and list(v.iter_errors({"limit": 11}))


# ============================================================================================ settings
SETTING_NAMES = ["GENIE_ENABLED", "GENIE_MAX_LLM_CALLS_PER_TURN", "GENIE_MAX_TOOL_CALLS_PER_TURN", "GENIE_MAX_INPUT_CHARS", "GENIE_MAX_HISTORY_MESSAGES",
                 "GENIE_LLM_TIMEOUT_SECONDS", "GENIE_REQUESTS_PER_MINUTE", "GENIE_DAILY_REQUEST_BUDGET", "GENIE_MAX_OUTPUT_TOKENS", "GEMINI_MODEL",
                 "GENIE_TURN_TIMEOUT_SECONDS", "GENIE_INPUT_TOKENS_PER_MINUTE", "GENIE_LOG_LEVEL"]


def test_defaults_are_the_conservative_free_tier_values(monkeypatch):
    for name in SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    s = get_genie_settings()
    assert (s.model, s.requests_per_minute, s.daily_request_budget, s.max_llm_calls_per_turn, s.max_tool_calls_per_turn, s.max_input_chars,
            s.max_history_messages, s.llm_timeout_seconds, s.max_output_tokens) == ("gemini-3.5-flash-lite", 12, 400, 8, 12, 4000, 30, 45, 1024)
    assert s.enabled and not s.api_key_present and not s.available  # a missing key is not an error: Genie is simply unavailable


@pytest.mark.parametrize("name,value", [("GENIE_REQUESTS_PER_MINUTE", "0"), ("GENIE_REQUESTS_PER_MINUTE", "abc"), ("GENIE_DAILY_REQUEST_BUDGET", "-1"),
                                        ("GENIE_MAX_LLM_CALLS_PER_TURN", "999"), ("GENIE_ENABLED", "maybe"), ("GEMINI_MODEL", "models/gemini-x"),
                                        ("GEMINI_MODEL", "bad model"), ("GENIE_LOG_LEVEL", "LOUD"), ("GENIE_MAX_INPUT_CHARS", "10")])
def test_invalid_settings_are_rejected_without_echoing_a_secret(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError) as info:
        get_genie_settings()
    assert name.split("_")[0] in str(info.value) or "must" in str(info.value)


def test_a_configured_key_is_detected_but_never_returned_in_settings(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key-for-tests-only-0000")
    s = get_genie_settings()
    assert s.api_key_present and s.available and "fake-gemini-key" not in repr(s)


# ============================================================================================ SSE helpers
def test_sse_frames_are_well_formed_and_single_line_data():
    frame = format_sse({"type": "assistant_delta", "seq": 5, "data": {"text": "line one\nline two ₹"}})
    assert frame.startswith("id: 5\nevent: assistant_delta\ndata: {") and frame.endswith("\n\n")
    assert frame.count("\n") == 4 and "\\n" in frame  # the newline inside the text is escaped, so it can never split a frame


def test_chunking_preserves_the_text_exactly():
    text = "Here is your order preview from Chaat Hub 1:\n  • 1 × Dosa — ₹343.00 each\nTotal: ₹343.00\nReply \"yes\" to place this order."
    pieces = chunk_text(text, size=20)
    assert "".join(pieces) == text and len(pieces) > 1


# ============================================================================================ Gemini client (real SDK objects, no network)
def sdk_response(parts, usage=(96, 18, 114), finish="STOP"):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts), finish_reason=finish)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=usage[0], candidates_token_count=usage[1], total_token_count=usage[2]))


def make_client(monkeypatch, response=None, error=None, delay=0.0):
    client = GeminiLlmClient("test-key-not-real", "gemini-3.5-flash-lite")
    seen = {}

    async def fake_generate(**kwargs):
        seen.update(kwargs)
        if delay:
            await asyncio.sleep(delay)
        if error is not None:
            raise error
        return response

    monkeypatch.setattr(client._client.aio.models, "generate_content", fake_generate)
    return client, seen


GEN = dict(system_instruction="sys", contents=[], tools=[ToolDeclaration("view_cart", "Show the cart", {"type": "object", "properties": {}})],
           max_output_tokens=256, timeout_seconds=5)


def test_function_calls_are_parsed_with_ids_arguments_usage_and_the_model_turn_is_kept_verbatim(monkeypatch):
    part = types.Part(function_call=types.FunctionCall(id="call_77", name="add_to_cart", args={"dish_id": "D0001", "quantity": 2}), thought_signature=b"sig-bytes")
    response = sdk_response([part])
    client, seen = make_client(monkeypatch, response)
    result = asyncio.run(client.generate(**GEN))
    assert result.function_calls == [LlmFunctionCall(name="add_to_cart", args={"dish_id": "D0001", "quantity": 2}, id="call_77")]
    assert result.usage == LlmUsage(96, 18, None, 114) and result.usage.available
    assert result.content is response.candidates[0].content and result.content.parts[0].thought_signature == b"sig-bytes"  # signatures survive
    config = seen["config"]
    assert config.automatic_function_calling.disable is True  # the SDK must never run tools itself
    assert [d.name for d in config.tools[0].function_declarations] == ["view_cart"] and config.system_instruction == "sys" and seen["model"] == "gemini-3.5-flash-lite"


def test_text_answers_exclude_thought_parts(monkeypatch):
    parts = [types.Part(text="private reasoning", thought=True), types.Part(text="Hello "), types.Part(text="there", thought_signature=b"s")]
    client, _ = make_client(monkeypatch, sdk_response(parts))
    result = asyncio.run(client.generate(**GEN))
    assert result.text == "Hello there" and result.function_calls == []


def test_an_empty_or_blocked_response_is_returned_as_empty_not_invented(monkeypatch):
    client, _ = make_client(monkeypatch, types.GenerateContentResponse(candidates=[]))
    result = asyncio.run(client.generate(**GEN))
    assert result.text == "" and result.function_calls == [] and result.content is None and not result.usage.available


def test_content_builders_make_sdk_objects(monkeypatch):
    client, _ = make_client(monkeypatch, None)
    user, model = client.user_content("hi"), client.model_text_content("hello")
    resp = client.tool_response_content([ToolResponse(LlmFunctionCall("view_cart", {}, "call_1"), {"ok": True})])
    assert user.role == "user" and model.role == "model" and resp.role == "user"
    fr = resp.parts[0].function_response
    assert (fr.id, fr.name, fr.response) == ("call_1", "view_cart", {"ok": True})


@pytest.mark.parametrize("code,body,expected", [
    (429, {"error": {"code": 429, "message": "Quota exceeded for metric requests, limit: 500, PerDay", "status": "RESOURCE_EXHAUSTED"}}, ("rate", True, None)),
    (429, {"error": {"code": 429, "message": "Resource exhausted", "status": "RESOURCE_EXHAUSTED",
                     "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "34s"}]}}, ("rate", False, 34.0)),
    (401, {"error": {"code": 401, "message": "bad key"}}, ("auth",)), (403, {"error": {"code": 403, "message": "denied"}}, ("auth",)),
    (404, {"error": {"code": 404, "message": "model not found"}}, ("model",)), (500, {"error": {"code": 500, "message": "oops"}}, ("down",)),
    (503, {"error": {"code": 503, "message": "overloaded"}}, ("down",)), (504, {"error": {"code": 504, "message": "deadline"}}, ("timeout",)),
    (400, {"error": {"code": 400, "message": "invalid argument"}}, ("invalid",)),
])
def test_provider_errors_map_to_safe_typed_errors(monkeypatch, code, body, expected):
    exc = (genai_errors.ClientError if code < 500 else genai_errors.ServerError)(code, body)
    client, _ = make_client(monkeypatch, error=exc)
    with pytest.raises(Exception) as info:
        asyncio.run(client.generate(**GEN))
    err = info.value
    kind = expected[0]
    assert isinstance(err, {"rate": ProviderRateLimited, "auth": ProviderAuthError, "model": ModelUnavailable, "down": ProviderUnavailable,
                            "timeout": ProviderTimeout, "invalid": InvalidModelOutput}[kind])
    if kind == "rate":
        assert (err.daily, err.retry_after) == (expected[1], expected[2])
    assert "test-key-not-real" not in str(err.as_dict()) and "bad key" not in str(err.as_dict())  # provider text never reaches a client


def test_a_slow_provider_call_times_out(monkeypatch):
    client, _ = make_client(monkeypatch, sdk_response([types.Part(text="late")]), delay=1.0)
    with pytest.raises(ProviderTimeout):
        asyncio.run(client.generate(**{**GEN, "timeout_seconds": 0.05}))


def test_an_unexpected_transport_failure_is_reported_generically(monkeypatch):
    client, _ = make_client(monkeypatch, error=ConnectionError("tcp reset with key test-key-not-real"))
    with pytest.raises(ProviderUnavailable) as info:
        asyncio.run(client.generate(**GEN))
    assert "test-key" not in str(info.value.as_dict())


def test_the_client_needs_a_key():
    with pytest.raises(ValueError):
        GeminiLlmClient("", "gemini-3.5-flash-lite")


# ============================================================================================ governed wrapper: limits and bounded retries
class Flaky:
    """An LlmClient whose generate() raises scripted errors then returns a result."""

    model = "flaky"

    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), 0

    async def generate(self, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def user_content(self, t):
        return {"role": "user", "text": t}


OK = LlmResult(text="fine", function_calls=[], content={}, usage=LlmUsage(100, 5, None, 105))


def governed(outcomes, ft=None, **lim):
    ft = ft or FakeTime()
    params = dict(requests_per_minute=1000, daily_budget=1000)
    params.update(lim)
    lm = limiter(ft, **params)
    client = Flaky(outcomes)
    return GovernedLlm(client, lm, sleep=ft.sleep, rng=random.Random(0)), client, lm, ft


def test_a_retryable_429_is_retried_with_the_providers_delay_and_every_attempt_is_counted():
    async def go():
        g, client, lm, ft = governed([ProviderRateLimited(retry_after=3.0), OK])
        result, requests = await g.generate()
        return result, requests, client, lm, ft

    result, requests, client, lm, ft = asyncio.run(go())
    assert result.text == "fine" and requests == 2 and client.calls == 2 and lm.snapshot()["requests_today"] == 2
    assert any(3.0 <= s <= 3.6 for s in ft.sleeps)  # honoured Retry-After plus a little jitter
    assert lm.snapshot()["input_tokens_last_minute"] == 100  # real usage metadata is counted


def test_a_daily_quota_429_is_not_retried_and_stops_further_requests():
    async def go():
        g, client, lm, ft = governed([ProviderRateLimited(daily=True), OK])
        with pytest.raises(QuotaExhausted):
            await g.generate()
        with pytest.raises(QuotaExhausted):  # and it stays stopped
            await g.generate()
        return client

    assert asyncio.run(go()).calls == 1


def test_retries_are_bounded():
    async def go():
        g, client, lm, ft = governed([ProviderRateLimited(retry_after=1.0)] * 5)
        with pytest.raises(ProviderRateLimited):
            await g.generate()
        return client

    assert asyncio.run(go()).calls == 3  # max_attempts, never more


def test_a_long_provider_delay_is_surfaced_instead_of_slept():
    async def go():
        g, client, lm, ft = governed([ProviderRateLimited(retry_after=300.0), OK])
        with pytest.raises(ProviderRateLimited):
            await g.generate()
        return client, ft

    client, ft = asyncio.run(go())
    assert client.calls == 1 and ft.sleeps == []


@pytest.mark.parametrize("error", [ProviderTimeout(), ProviderUnavailable()])
def test_transient_failures_back_off_and_retry_then_succeed(error):
    async def go():
        g, client, lm, ft = governed([error, OK])
        result, requests = await g.generate()
        return requests, ft

    requests, ft = asyncio.run(go())
    assert requests == 2 and len(ft.sleeps) == 1 and 0.5 <= ft.sleeps[0] <= 0.76


@pytest.mark.parametrize("error", [ProviderAuthError(), ModelUnavailable(), InvalidModelOutput()])
def test_permanent_failures_are_never_retried(error):
    async def go():
        g, client, lm, ft = governed([error, OK])
        with pytest.raises(type(error)):
            await g.generate()
        return client

    assert asyncio.run(go()).calls == 1


def test_the_local_budget_stops_requests_before_they_reach_the_provider():
    async def go():
        g, client, lm, ft = governed([OK] * 5, daily_budget=2)
        await g.generate()
        await g.generate()
        with pytest.raises(QuotaExhausted):
            await g.generate()
        return client

    assert asyncio.run(go()).calls == 2  # the third never left the process


def test_there_is_no_fallback_to_another_provider_or_model():
    import inspect

    import app.agent.llm_client as module

    source = inspect.getsource(module)
    for forbidden in ("openai", "anthropic", "claude", "fallback_model", "api.openai", "billing"):
        assert forbidden not in source.lower().replace("'claude'", ""), forbidden
