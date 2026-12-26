"""Phase 6: the SSE contract, and the free-tier quota protection as seen through the API."""
import asyncio
import json
import re
import threading
import time

import httpx
import pytest

from app.agent.errors import ProviderRateLimited, QuotaExhausted
from app.agent.rate_limiter import LlmRateLimiter
from app.agent.streaming import EVENT_TYPES
from tests.agent_support import ChatClient, Say, call, calls, new_message_id, parse_sse
from tests.mcp_support import call as mcp_call
from tests.mcp_support import ok, token_of
from tests.shop_helpers import find_dish
from tests.test_genie_confirmation import approve, orders, stage


@pytest.fixture()
def user(shop_user):
    return shop_user(city="Bengaluru", diet="veg", allergens=["peanut"])


@pytest.fixture()
def chat(mcp_server, user):
    return ChatClient(mcp_server, token_of(user))


@pytest.fixture()
def dish():
    return find_dish(city="Bengaluru", veg_type="veg", no_allergen="peanut")


def raw_post(server, token, body):
    with httpx.Client(timeout=60) as http:
        with http.stream("POST", f"{server.base}/api/chat", json=body, headers={"Authorization": f"Bearer {token}"}) as response:
            return response.status_code, dict(response.headers), "".join(response.iter_text())


# ============================================================================================ wire format
def test_the_response_is_a_correct_event_stream(mcp_server, genie, user):
    genie.push(Say("hello"))
    status, headers, raw = raw_post(mcp_server, token_of(user), {"message": "hi", "client_message_id": new_message_id()})
    assert status == 200 and headers["content-type"].startswith("text/event-stream")
    assert "no-cache" in headers["cache-control"] and headers["x-accel-buffering"] == "no"
    frames = [f for f in raw.split("\n\n") if f]
    assert frames and all(re.fullmatch(r"id: \d+\nevent: [a-z_]+\ndata: \{.*\}", f, re.S) and "\n" not in f.split("data: ", 1)[1] for f in frames)
    for frame in frames:
        lines = frame.split("\n")
        event = json.loads(lines[2][len("data: "):])
        assert lines[1] == f"event: {event['type']}" and lines[0] == f"id: {event['seq']}" and event["type"] in EVENT_TYPES


def test_events_share_one_envelope_with_increasing_sequence_numbers(chat, genie):
    genie.push(call("view_cart"), Say("empty"))
    r = chat.send("what is in my cart")
    assert all(set(e) == {"type", "conversation_id", "turn_id", "seq", "ts", "data"} for e in r.events)
    assert len({e["conversation_id"] for e in r.events}) == 1 and {e["turn_id"] for e in r.events} == {"t1"}
    seqs = [e["seq"] for e in r.events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]+Z", e["ts"]) for e in r.events)
    genie.push(Say("x"))
    second = chat.send("again", conversation_id=r.conversation_id)
    assert min(e["seq"] for e in second.events) > max(seqs)  # sequence numbers keep counting within the conversation


def test_events_arrive_in_the_order_things_actually_happened(chat, genie, dish):
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), Say("Added it."))
    r = chat.send(f"add one {dish['name']}")
    t = r.types
    assert t[0] == "conversation_started" and t[-2:] == ["usage", "done"]
    assert t.index("tool_started") < t.index("tool_completed") < t.index("cart_updated") < t.index("assistant_delta") < t.index("usage")
    assert t.count("conversation_started") == 1 and t.count("done") == 1
    genie.push(Say("ok"))
    follow = chat.send("another", conversation_id=r.conversation_id)
    assert "conversation_started" not in follow.types  # only the first message of a conversation announces it


def test_the_text_arrives_in_pieces_that_reassemble_exactly(chat, genie, dish):
    long_text = "This is a long answer. " * 12
    genie.push(Say(long_text))
    r = chat.send("tell me a lot")
    deltas = r.of("assistant_delta")
    assert len(deltas) > 3 and r.text == long_text.strip() and r.done["final_text"] == long_text.strip()


def test_tool_events_describe_real_calls_with_real_durations_and_no_hidden_reasoning(chat, genie):
    genie.push(call("search_restaurants", limit=2), Say("ok"))
    r = chat.send("find food")
    started, completed = r.data("tool_started"), r.data("tool_completed")
    assert started["call_id"] == completed["call_id"] and started["arguments"] == {"limit": 2} and completed["ok"] is True
    assert isinstance(completed["duration_ms"], int) and completed["summary"].endswith("matching restaurants")
    assert not any("thought" in k or "reasoning" in k for e in r.events for k in e["data"])
    # a call that was rejected before running produces an error event and NO fabricated start/completion
    genie.push(call("no_such_tool"), Say("sorry"))
    r2 = chat.send("do it", conversation_id=r.conversation_id)
    assert not r2.of("tool_started") and not r2.of("tool_completed") and r2.data("tool_error")["executed"] is False


def test_the_structured_cart_event_is_enough_to_render_a_live_cart(chat, genie, dish):
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=2), Say("ok"))
    cart = chat.send(f"add two {dish['name']} please").of("cart_updated")[-1]["data"]["cart"]
    assert {"cart_id", "version", "restaurant", "items", "item_count", "total", "budget", "high_value", "high_value_threshold", "ready_for_checkout"} <= set(cart)
    line = cart["items"][0]
    assert {"dish_id", "name", "unit_price", "quantity", "line_total"} <= set(line) and line["quantity"] == 2
    assert float(line["line_total"]) == float(line["unit_price"]) * 2 and cart["total"] == line["line_total"]


def test_confirmation_events_carry_the_exact_preview_so_the_frontend_never_reconstructs_totals(mcp_server, chat, genie, user, dish):
    r = stage(mcp_server, genie, chat, user, dish, quantity=2)
    e = r.data("confirmation_required")
    assert {"approval_id", "stage", "total", "currency", "expires_at", "restaurant", "items", "eta", "high_value", "warnings"} <= set(e)
    assert e["items"][0]["quantity"] == 2 and e["total"] == f"{float(dish['price']) * 2:.2f}" and r.types.index("confirmation_required") < r.types.index("assistant_delta")


def test_order_placed_is_emitted_only_after_a_real_placement(mcp_server, chat, genie, user, dish, shop_engine):
    r1 = stage(mcp_server, genie, chat, user, dish)
    assert "order_placed" not in r1.types and "placed" not in r1.text.lower().replace("nothing has been placed", "")
    r2 = approve(chat, r1)
    t = r2.types
    assert t.index("tool_started") < t.index("tool_completed") < t.index("order_placed") < t.index("assistant_delta")
    assert r2.data("order_placed")["order"]["order_id"] == orders(shop_engine, user) and r2.data("order_placed")["order"]["status"] == "PLACED"


def test_no_order_placed_event_when_placement_fails(mcp_server, chat, genie, user, dish, shop_engine):
    from tests.test_mcp_commerce import set_price

    r1 = stage(mcp_server, genie, chat, user, dish)
    set_price(shop_engine, dish["id"], "999.00")
    r2 = approve(chat, r1)
    assert "order_placed" not in r2.types and r2.of("tool_error") and "has been placed" not in r2.text.lower()


def test_the_stream_always_ends_with_usage_then_done_even_after_errors(mcp_server, chat, genie):
    genie.push(QuotaExhausted())
    r = chat.send("hello")
    assert r.types[-3:] == ["error", "usage", "done"] and r.done["status"] == "failed"
    err = r.data("error")["error"]
    assert err["code"] == "LLM_QUOTA_EXHAUSTED" and "traceback" not in json.dumps(err).lower() and "Gemini" not in json.dumps(err)


def test_internal_errors_are_generic(mcp_server, chat, genie, monkeypatch):
    import app.services.restaurant_service as restaurants

    def boom(*a, **k):
        raise RuntimeError("postgresql://user:hunter2@db.internal/secret")

    monkeypatch.setattr(restaurants, "search_restaurants", boom)
    genie.push(call("search_restaurants"), Say("sorry"))
    r = chat.send("find food")
    blob = json.dumps(r.events)
    assert "hunter2" not in blob and "postgresql" not in blob and r.of("tool_error")[0]["data"]["error"]["code"] == "INTERNAL_ERROR"


def test_nothing_sensitive_ever_appears_in_the_stream_or_the_conversation_view(mcp_server, chat, genie, user, dish, shop_engine):
    r1 = stage(mcp_server, genie, chat, user, dish)
    r2 = approve(chat, r1)
    view = chat.get(f"/api/chat/conversations/{r1.conversation_id}").text
    everything = r1.raw + r2.raw + view + json.dumps([(x.system_instruction, x.contents) for x in genie.requests], default=str)
    secrets_ = [chat.token, "test-only-signing-secret", "Authorization", "Bearer ", "GEMINI", "DATABASE_URL", "password_hash"]
    for s in secrets_:
        assert s not in everything, s
    assert not re.search(r"AIza[0-9A-Za-z_-]{20,}", everything)


def test_a_keepalive_comment_is_sent_while_waiting(mcp_server, chat, genie, monkeypatch):
    import app.agent.streaming as streaming

    monkeypatch.setattr(streaming, "KEEPALIVE_SECONDS", 0.2)

    async def slow(rec):
        await asyncio.sleep(0.8)
        return Say("worth the wait")

    genie.push(slow)
    status, headers, raw = raw_post(mcp_server, chat.token, {"message": "hi", "client_message_id": new_message_id()})
    assert ": keepalive" in raw and "worth the wait" in "".join(e["data"]["text"] for e in parse_sse(raw) if e["type"] == "assistant_delta")


def test_a_client_that_leaves_during_a_read_only_turn_stops_the_work_and_the_turn_is_replayable(mcp_server, chat, genie, user, dish, shop_engine):
    async def slow(rec):
        await asyncio.sleep(1.5)
        return calls(("add_to_cart", {"dish_id": dish["id"], "quantity": 1}))

    genie.push(slow, Say("never needed"))
    mid = new_message_id()
    with httpx.Client(timeout=30) as http:
        with http.stream("POST", f"{mcp_server.base}/api/chat", json={"message": f"add one {dish['name']}", "client_message_id": mid}, headers=chat.headers) as response:
            next(response.iter_bytes())  # the first event, then the client disconnects
    time.sleep(3.0)
    from tests.test_mcp_commerce import snapshot

    assert snapshot(shop_engine, user.id)["cart"] is None  # the queued mutation was NOT started for a client that had gone
    replay = chat.send(f"add one {dish['name']}", client_message_id=mid)
    assert replay.status_code == 200 and replay.done["status"] == "cancelled" and not replay.of("cart_updated")
    cid = replay.conversation_id
    genie.push(Say("fine"))
    assert chat.send("next", conversation_id=cid).status_code == 200  # the conversation is not left busy


# ============================================================================================ free-tier protection through the API
def use_limiter(server, **kw):
    rt = server.app.state.genie
    params = dict(requests_per_minute=1000, daily_budget=1000, input_tokens_per_minute=10**7, max_wait_seconds=1.0)
    params.update(kw)
    rt.limiter = LlmRateLimiter(**params)
    rt._governed = None  # rebuild the governed client around the new limiter
    return rt.limiter


def test_the_daily_budget_stops_model_calls_but_not_the_rest_of_the_app(mcp_server, chat, genie, user, dish, shop_engine):
    limiter = use_limiter(mcp_server, daily_budget=2)
    genie.push(Say("one"), Say("two"), Say("must never be requested"))
    assert chat.send("a").text == "one" and chat.send("b").text == "two"
    r = chat.send("c")
    assert r.data("error")["error"]["code"] == "LLM_QUOTA_EXHAUSTED" and len(genie.requests) == 2  # the third never reached the model
    assert limiter.snapshot()["requests_today"] == 2
    assert not mcp_call(mcp_server, token_of(user), "view_cart").isError


def test_checkout_approval_still_works_after_the_model_quota_is_gone(mcp_server, chat, genie, user, dish, shop_engine):
    r1 = stage(mcp_server, genie, chat, user, dish)
    use_limiter(mcp_server, daily_budget=1)
    mcp_server.app.state.genie.limiter.note_provider_rate_limit(None, True)
    r2 = approve(chat, r1)
    assert r2.of("order_placed") and orders(shop_engine, user) == 1


def test_the_per_minute_limit_makes_extra_requests_wait_or_fail_fast_instead_of_hammering_the_provider(mcp_server, chat, genie):
    use_limiter(mcp_server, requests_per_minute=2, max_wait_seconds=0.5)
    genie.push(Say("1"), Say("2"), Say("never"))
    chat.send("a"), chat.send("b")
    started = time.monotonic()
    r = chat.send("c")
    assert time.monotonic() - started < 5 and r.data("error")["error"]["code"] == "LLM_RATE_LIMITED" and len(genie.requests) == 2
    assert "busy" in r.data("error")["error"]["message"]


def test_a_provider_429_is_retried_once_the_provider_says_it_is_ok_and_every_attempt_is_counted(mcp_server, chat, genie):
    limiter = use_limiter(mcp_server)
    genie.push(ProviderRateLimited(retry_after=0.1), Say("recovered"))
    r = chat.send("hello")
    assert r.text == "recovered" and len(genie.requests) == 2 and r.data("usage")["llm_requests"] == 2
    assert limiter.snapshot()["requests_today"] == 2 and limiter.snapshot()["provider_429"] == 1


def test_a_daily_quota_429_is_not_retried_and_blocks_further_requests(mcp_server, chat, genie):
    use_limiter(mcp_server)
    genie.push(ProviderRateLimited(daily=True), Say("must never be requested"))
    r = chat.send("hello")
    assert r.data("error")["error"]["code"] == "LLM_QUOTA_EXHAUSTED" and len(genie.requests) == 1
    again = chat.send("hello?", conversation_id=r.conversation_id)
    assert again.data("error")["error"]["code"] == "LLM_QUOTA_EXHAUSTED" and len(genie.requests) == 1  # stopped locally, no further provider call


def test_a_failing_model_never_causes_a_commerce_mutation_to_be_repeated(mcp_server, chat, genie, user, dish, shop_engine):
    from app.agent.errors import ProviderUnavailable
    from tests.test_mcp_commerce import snapshot

    use_limiter(mcp_server)
    genie.push(call("add_to_cart", dish_id=dish["id"], quantity=1), ProviderUnavailable(), ProviderUnavailable(), ProviderUnavailable())
    chat.send(f"add one {dish['name']}")
    assert snapshot(shop_engine, user.id)["items"] == [(dish["id"], 1)]  # added exactly once despite three failed model calls


def test_concurrent_users_share_one_budget_exactly(mcp_server, genie, shop_user):
    limiter = use_limiter(mcp_server, daily_budget=4, max_wait_seconds=5.0)
    genie.policy = lambda rec: Say("answered")
    users = [shop_user(city="Bengaluru", diet="veg") for _ in range(7)]
    results, barrier = [], threading.Barrier(len(users))

    def go(u):
        barrier.wait(10)
        results.append(ChatClient(mcp_server, token_of(u)).send("hi"))

    ts = [threading.Thread(target=go, args=(u,)) for u in users]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    answered = [r for r in results if r.of("assistant_delta")]
    refused = [r for r in results if r.of("error") and r.data("error")["error"]["code"] == "LLM_QUOTA_EXHAUSTED"]
    assert len(answered) == 4 and len(refused) == 3 and len(genie.requests) == 4 and limiter.snapshot()["requests_today"] == 4


def test_the_default_limits_are_below_the_observed_free_tier_limits():
    from app.config import get_genie_settings

    import os

    saved = {k: os.environ.pop(k, None) for k in ("GENIE_REQUESTS_PER_MINUTE", "GENIE_DAILY_REQUEST_BUDGET", "GENIE_INPUT_TOKENS_PER_MINUTE")}
    try:
        s = get_genie_settings()
        assert s.requests_per_minute < 15 and s.daily_request_budget < 500 and s.input_tokens_per_minute < 250_000
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
