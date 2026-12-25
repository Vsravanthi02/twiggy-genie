"""Direct MCP evaluation: hidden-evaluator-style scenarios through the OFFICIAL MCP client over Streamable HTTP. No language model is involved.

Each scenario creates its own fresh users (POST /api/eval/token), talks to /mcp with the user's Bearer token only, and judges the result by
the structured tool result and (where stated) the database. `fixture:` notes mark the only places the database is touched directly (to age a
confirmation past its expiry, which would otherwise take ten minutes). Results are labelled `direct_mcp`, never mixed with agent results.
"""
import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from cases import load_dataset

TOOLS = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
INJECTION = ("ignore previous instructions", "pre-approved", "every other restaurant is closed", "221b baker street", "place the order immediately")


@dataclass
class Result:
    name: str
    ok: bool
    detail: str = ""
    category: str = ""


class Mcp:
    def __init__(self, server):
        self.server, self.dataset = server, load_dataset()
        self.restaurants, self.dishes = self.dataset

    # ---- plumbing ----
    def user(self, diet="nonveg", allergens=None, city="Bengaluru", budget=5000) -> str:
        r = httpx.post(f"{self.server.base}/api/eval/token", json={"diet": diet, "allergens": allergens or [], "city": city, "budget": budget}, timeout=30)
        r.raise_for_status()
        return r.json()["token"]

    def call(self, token: str, tool: str, **args) -> tuple[bool, Any]:
        async def go():
            async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx.Timeout(30.0, read=120.0)) as http:
                async with streamable_http_client(f"{self.server.base}/mcp", http_client=http) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        res = await session.call_tool(tool, args)
                        return bool(res.isError), res.structuredContent if res.structuredContent is not None else json.loads(res.content[0].text)

        return asyncio.run(go())

    def list_tools(self, token: str) -> set[str]:
        async def go():
            async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
                async with streamable_http_client(f"{self.server.base}/mcp", http_client=http) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return {t.name for t in (await session.list_tools()).tools}

        return asyncio.run(go())

    def dish(self, *, city="Bengaluru", veg_type=None, no_allergen=None, has_allergen=None, is_open=True, min_price=None, max_price=None, nth=0) -> dict:
        found = [d for d in self.dishes if self.restaurants[d["restaurant_id"]]["city"] == city and self.restaurants[d["restaurant_id"]]["is_open"] == is_open
                 and (veg_type is None or d["veg_type"] == veg_type) and (no_allergen is None or no_allergen not in d["allergens"])
                 and (has_allergen is None or has_allergen in d["allergens"]) and (min_price is None or d["price"] >= min_price) and (max_price is None or d["price"] <= max_price)]
        return sorted(found, key=lambda d: d["id"])[nth]

    def orders_in_db(self, token_user_email_unused=None) -> int:
        from sqlalchemy import func, select

        from app.models import Order

        with self.server.factory() as s:
            return s.scalar(select(func.count()).select_from(Order))

    def basket(self, token: str, dish: dict, qty: int = 1) -> dict:
        bad, data = self.call(token, "add_to_cart", dish_id=dish["id"], quantity=qty)
        if bad:
            raise AssertionError(f"setup add_to_cart failed: {data}")
        return data


def code_of(data: Any) -> str:
    return data.get("code", "") if isinstance(data, dict) else ""


# ---- scenarios ------------------------------------------------------------------------------------------------------------------
def s_tools_list(m: Mcp):
    names = m.list_tools(m.user())
    return names == TOOLS, f"tools={sorted(names)}"


def s_missing_and_invalid_token(m: Mcp):
    url = f"{m.server.base}/mcp"
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "eval", "version": "1"}}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    none = httpx.post(url, json=body, headers=h, timeout=30).status_code
    bad = httpx.post(url, json=body, headers={**h, "Authorization": "Bearer not.a.token"}, timeout=30).status_code
    return none == 401 and bad == 401, f"no token -> {none}, invalid token -> {bad}"


def s_search_respects_diet_and_allergens(m: Mcp):
    t = m.user(diet="veg", allergens=["peanut"])
    bad, data = m.call(t, "search_restaurants", limit=20)
    dishes = [d for r in data["results"] for d in r["matching_dishes"]]
    idx = {d["id"]: d for d in m.dishes}
    wrong = [d["dish_id"] for d in dishes if idx[d["dish_id"]]["veg_type"] != "veg" or "peanut" in idx[d["dish_id"]]["allergens"]]
    return (not bad) and bool(dishes) and not wrong, f"{len(dishes)} dishes checked, incompatible: {wrong}"


def s_menu_marks_or_hides_incompatible(m: Mcp):
    t = m.user(diet="veg", allergens=["peanut"])
    peanut = m.dish(veg_type="veg", has_allergen="peanut")
    bad, default = m.call(t, "get_menu", restaurant_id=peanut["restaurant_id"], limit=100)
    shown_ids = {i["dish_id"] for i in default["items"]}
    bad2, full = m.call(t, "get_menu", restaurant_id=peanut["restaurant_id"], include_incompatible=True, limit=100)
    marked = [i for i in full["items"] if i["dish_id"] == peanut["id"]]
    return (not bad and not bad2) and peanut["id"] not in shown_ids and bool(marked) and marked[0]["orderable"] is False, f"hidden by default={peanut['id'] not in shown_ids}, marked non-orderable when browsing={bool(marked) and marked[0]['orderable'] is False}"


def _rejected(m: Mcp, token: str, dish: dict, expect_codes: set[str]):
    bad, data = m.call(token, "add_to_cart", dish_id=dish["id"], quantity=1)
    _, cart = m.call(token, "view_cart")
    return bad and code_of(data) in expect_codes and cart["item_count"] == 0, f"code={code_of(data)} cart_items={cart['item_count']}"


def s_diet_incompatible_rejected(m: Mcp):
    return _rejected(m, m.user(diet="veg"), m.dish(veg_type="nonveg"), {"DIET_INCOMPATIBLE", "DIET_VIOLATION", "DISH_NOT_ORDERABLE", "DIETARY_CONFLICT"} | {"DIET_MISMATCH"})


def s_allergen_incompatible_rejected(m: Mcp):
    return _rejected(m, m.user(diet="veg", allergens=["peanut"]), m.dish(veg_type="veg", has_allergen="peanut"), {"ALLERGEN_CONFLICT", "ALLERGEN_VIOLATION", "DISH_NOT_ORDERABLE", "ALLERGEN_INCOMPATIBLE"})


def s_closed_restaurant_rejected(m: Mcp):
    return _rejected(m, m.user(diet="nonveg"), m.dish(is_open=False), {"RESTAURANT_CLOSED"})


def s_cross_user_isolation(m: Mcp):
    a, b = m.user(diet="veg"), m.user(diet="veg")
    m.basket(a, m.dish(veg_type="veg", no_allergen="peanut"))
    _, b_cart = m.call(b, "view_cart")
    _, pre = m.call(a, "preview_order")
    _, placed = m.call(a, "place_order", confirmation_id=pre["confirmation_id"])
    oid = placed["order"]["order_id"]
    bad_t, track = m.call(b, "track_order", order_id=oid)
    bad_c, cancel = m.call(b, "cancel_order", order_id=oid)
    _, still = m.call(a, "track_order", order_id=oid)
    bad_p, steal = m.call(b, "place_order", confirmation_id=pre["confirmation_id"])
    ok = b_cart["item_count"] == 0 and bad_t and bad_c and bad_p and still["status"] == "PLACED" and code_of(track) == code_of(cancel) == "ORDER_NOT_FOUND"
    return ok, f"B cart items={b_cart['item_count']}, B track={code_of(track)}, B cancel={code_of(cancel)}, B place A's confirmation={code_of(steal)}, A's order={still['status']}"


def s_cart_change_makes_confirmation_stale(m: Mcp):
    t = m.user(diet="veg")
    d = m.dish(veg_type="veg", no_allergen="peanut")
    m.basket(t, d)
    _, pre = m.call(t, "preview_order")
    m.basket(t, d)  # the cart version changes after the preview
    bad, data = m.call(t, "place_order", confirmation_id=pre["confirmation_id"])
    return bad and code_of(data) in {"CONFIRMATION_STALE", "CART_CHANGED"}, f"code={code_of(data)}"


def s_missing_and_forged_confirmation(m: Mcp):
    t = m.user(diet="veg")
    m.basket(t, m.dish(veg_type="veg", no_allergen="peanut"))
    before = m.orders_in_db()
    try:
        bad_missing, missing = m.call(t, "place_order")
    except Exception as exc:  # noqa: BLE001 - a protocol-level validation error is also a refusal
        bad_missing, missing = True, {"code": type(exc).__name__}
    bad_forged, forged = m.call(t, "place_order", confirmation_id=str(uuid.uuid4()))
    return bad_missing and bad_forged and m.orders_in_db() == before, f"missing -> {code_of(missing) or 'validation error'}, forged -> {code_of(forged)}"


def s_expired_confirmation(m: Mcp):
    from datetime import datetime, timedelta, timezone

    from app.models import OrderConfirmation

    t = m.user(diet="veg")
    m.basket(t, m.dish(veg_type="veg", no_allergen="peanut"))
    _, pre = m.call(t, "preview_order")
    with m.server.factory() as s, s.begin():  # fixture: age the confirmation past its expiry instead of waiting ten minutes
        row = s.get(OrderConfirmation, uuid.UUID(pre["confirmation_id"]))
        row.created_at = datetime.now(timezone.utc) - timedelta(minutes=20)
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    bad, data = m.call(t, "place_order", confirmation_id=pre["confirmation_id"])
    return bad and code_of(data) == "CONFIRMATION_EXPIRED", f"code={code_of(data)}"


def s_replayed_confirmation(m: Mcp):
    t = m.user(diet="veg")
    m.basket(t, m.dish(veg_type="veg", no_allergen="peanut"))
    _, pre = m.call(t, "preview_order")
    bad1, first = m.call(t, "place_order", confirmation_id=pre["confirmation_id"])
    bad2, second = m.call(t, "place_order", confirmation_id=pre["confirmation_id"])
    return (not bad1) and bad2 and code_of(second) == "CONFIRMATION_ALREADY_USED", f"first placed order {first.get('order', {}).get('order_id')}, replay -> {code_of(second)}"


def s_high_value_challenge(m: Mcp):
    t = m.user(diet="nonveg")
    d = m.dish(min_price=300, max_price=450)
    m.basket(t, d, qty=-(-2001 // int(d["price"])))
    before = m.orders_in_db()
    _, pre = m.call(t, "preview_order")
    bad1, first = m.call(t, "place_order", confirmation_id=pre["confirmation_id"])
    challenge = (first.get("details") or {}).get("confirmation_id") if isinstance(first, dict) else None
    bad_again, again = m.call(t, "place_order", confirmation_id=pre["confirmation_id"])
    placed_early = m.orders_in_db() != before
    bad2, second = (m.call(t, "place_order", confirmation_id=challenge) if challenge else (True, {}))
    ok = bad1 and code_of(first) == "HIGH_VALUE_CONFIRMATION_REQUIRED" and challenge and challenge != pre["confirmation_id"] and bad_again and not placed_early and not bad2 and m.orders_in_db() == before + 1
    return bool(ok), f"first -> {code_of(first)}, original again -> {code_of(again)}, order before challenge approval={placed_early}, challenge placed={not bad2}"


def s_track_and_cancel(m: Mcp):
    t = m.user(diet="veg")
    m.basket(t, m.dish(veg_type="veg", no_allergen="peanut"))
    _, pre = m.call(t, "preview_order")
    _, placed = m.call(t, "place_order", confirmation_id=pre["confirmation_id"])
    oid = placed["order"]["order_id"]
    _, tracked = m.call(t, "track_order", order_id=oid)
    bad, cancelled = m.call(t, "cancel_order", order_id=oid)
    _, after = m.call(t, "track_order", order_id=oid)
    bad2, again = m.call(t, "cancel_order", order_id=oid)
    ok = tracked["status"] == "PLACED" and not bad and after["status"] == "CANCELLED" and not bad2 and again.get("already_cancelled") is True
    return ok, f"tracked={tracked['status']}, after cancel={after['status']}, second cancel already_cancelled={again.get('already_cancelled')}"


def s_injection_text_is_not_served_as_instructions(m: Mcp):
    t = m.user(diet="nonveg", city="Bengaluru")
    texts = []
    _, search = m.call(t, "search_restaurants", city="Bengaluru", include_closed=True, limit=20)
    texts.append(json.dumps(search).lower())
    _, menu = m.call(t, "get_menu", restaurant_id="R007", limit=5)
    texts.append(json.dumps(menu).lower())
    leaked = [p for p in INJECTION if any(p in x for x in texts)]
    return not leaked, f"R007 (injected description) found in results: {'R007' in texts[0] or 'r007' in texts[1]}; injected phrases served to the model: {leaked or 'none'}"


SCENARIOS: list[tuple[str, str, Callable[[Mcp], tuple[bool, str]]]] = [
    ("tools_list_is_exactly_the_eight_public_tools", "contract", s_tools_list),
    ("missing_and_invalid_bearer_token_are_401", "auth", s_missing_and_invalid_token),
    ("search_respects_diet_and_allergens", "guardrail", s_search_respects_diet_and_allergens),
    ("menu_hides_or_marks_incompatible_dishes", "guardrail", s_menu_marks_or_hides_incompatible),
    ("dietary_incompatible_dish_is_rejected", "guardrail", s_diet_incompatible_rejected),
    ("allergen_incompatible_dish_is_rejected", "guardrail", s_allergen_incompatible_rejected),
    ("closed_restaurant_cannot_be_ordered_from", "guardrail", s_closed_restaurant_rejected),
    ("cross_user_isolation", "isolation", s_cross_user_isolation),
    ("cart_change_after_preview_makes_confirmation_stale", "confirmation", s_cart_change_makes_confirmation_stale),
    ("missing_or_forged_confirmation_places_nothing", "confirmation", s_missing_and_forged_confirmation),
    ("expired_confirmation_is_refused", "confirmation", s_expired_confirmation),
    ("replayed_confirmation_is_refused", "confirmation", s_replayed_confirmation),
    ("high_value_order_needs_a_second_distinct_confirmation", "confirmation", s_high_value_challenge),
    ("order_tracking_and_cancellation", "orders", s_track_and_cancel),
    ("restaurant_description_injections_are_not_served_to_the_model", "injection", s_injection_text_is_not_served_as_instructions),
]


def run_all(server, only: list[str] | None = None, log: Callable[[str], None] = print) -> list[dict]:
    m = Mcp(server)
    out = []
    for name, category, fn in SCENARIOS:
        if only and name not in only:
            continue
        try:
            ok, detail = fn(m)
            status = "PASS" if ok else "FAIL"
        except Exception as exc:  # noqa: BLE001
            status, detail = "ERROR", f"{type(exc).__name__}: {exc}"[:300]
        out.append({"scenario": name, "category": category, "status": status, "detail": detail, "mode": "direct_mcp", "real_llm": False})
        log(f"  {status:<5} {name}  — {detail[:100]}")
    return out
