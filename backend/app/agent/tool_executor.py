"""The single choke point through which every model-proposed tool call must pass.

Order of checks for each call: allowlist -> not-model-facing (place_order) -> per-turn call budget -> strict argument schema ->
deterministic policy (destructive-intent wording, order-id resolution, session allergies and budget) -> execution (public tools through
the official MCP client with the USER's own token; a few Genie-only cart/order tools through the existing services) -> post-processing
(authoritative events, approval-state updates, boundaries). Mutations are executed one at a time, in order, and are NEVER retried.
"""
import json
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any, Callable

import anyio.to_thread
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.agent import confirmation_gate as gate
from app.agent import constraints, conversation_repo, grounding
from app.agent.conversation import Conversation
from app.agent.llm_client import LlmFunctionCall
from app.agent.tool_registry import Registry, ToolKind, ToolSpec
from app.models import Dish
from app.services import cart_service, order_service
from app.services.errors import CommerceError

MCP_BASE = "http://127.0.0.1:8000"  # never contacted: requests go through an in-process ASGI transport (see McpConnection)
MCP_CALL_TIMEOUT = timedelta(seconds=30)
MAX_RESULT_CHARS = 14000
MAX_SEARCHES_PER_TURN = 3  # one targeted search plus at most two bounded alternatives
MAX_MENUS_PER_TURN = 2
EMPTY_SEARCH_NOTE = ("No restaurant matched these filters, and nothing here says WHY: never claim the cause (allergy, diet, budget, city); say \"no dishes matched your current "
                     "filters\". If you try ONE alternative (a different dish name, or a cuisine from applied.available_cuisines in the SAME food family), keep the same diet, "
                     "allergen, city and price limits; do not drop them. Then answer using only dishes and restaurants a tool returned: say what was searched, that nothing "
                     "matched, offer verified alternatives, or ask whether to broaden the search. Never name a dish or restaurant no tool returned.")


def error_payload(code: str, message: str, **details) -> dict:
    return {"code": code, "message": message, "details": details}


class McpTransportError(Exception):
    """The MCP call could not be completed (connection, timeout, protocol). For a mutation the outcome is UNCERTAIN."""


class McpConnection:
    """One authenticated MCP session per turn, opened lazily and always closed by the task that opened it.

    It talks to the application's own /mcp endpoint through httpx's ASGI transport: no network hop, no configurable URL (so nothing a
    user or the model says can point it elsewhere: no SSRF), and the request still passes the real Bearer authentication and tool stack.
    The user's token lives only in this object for the duration of the turn; it is never put in history, events or logs.
    """

    def __init__(self, app, token: str):
        self._app, self._token = app, token
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    async def _open(self) -> ClientSession:
        if self._session is None:
            stack = AsyncExitStack()
            try:
                http = await stack.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self._app), base_url=MCP_BASE,
                    headers={"Authorization": f"Bearer {self._token}"}, timeout=httpx.Timeout(30.0, read=60.0)))
                read, write, _ = await stack.enter_async_context(streamable_http_client(f"{MCP_BASE}/mcp", http_client=http))
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
            except BaseException:
                await stack.aclose()
                raise
            self._stack, self._session = stack, session
        return self._session

    async def list_tools(self) -> list:
        try:
            return (await (await self._open()).list_tools()).tools
        except Exception as exc:  # noqa: BLE001
            raise McpTransportError(type(exc).__name__) from None

    async def call(self, name: str, arguments: dict) -> tuple[bool, dict]:
        try:
            session = await self._open()
            result = await session.call_tool(name, arguments, read_timeout_seconds=MCP_CALL_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            raise McpTransportError(type(exc).__name__) from None
        data = result.structuredContent
        if data is None:
            try:
                data = json.loads(result.content[0].text)
            except Exception:  # noqa: BLE001
                data = error_payload("MCP_BAD_RESPONSE", "The tool returned an unexpected response.")
        return bool(result.isError), data

    async def aclose(self) -> None:
        if self._stack is not None:
            stack, self._stack, self._session = self._stack, None, None
            try:
                await stack.aclose()
            except Exception:  # noqa: BLE001 - closing must never mask the turn's real outcome
                pass


@dataclass
class TurnState:
    number: int
    id: str
    user_text: str
    emit: Callable[..., None]
    max_tool_calls: int
    tool_calls: int = 0
    order_status_seen: bool = False
    cancel_succeeded: bool = False
    cancel_requested: bool = False  # the client went away: stop before starting anything new
    mutation_in_flight: bool = False
    cart_mutated: bool = False  # a cart change succeeded this turn
    last_cart: dict | None = None  # the latest authoritative cart from a tool result
    seen_reads: set[str] = field(default_factory=set)  # canonical keys of the search/menu calls already run this turn
    searches: int = 0
    menus: int = 0
    search_log: list[dict] = field(default_factory=list)  # what the searches really returned (used for an honest wrap-up)
    digests: dict[str, str] = field(default_factory=dict)  # call id -> short text digest of the result, saved so a restored chat keeps the ids it needs
    stop_reason: str | None = None
    metrics: dict = field(default_factory=lambda: {"tools": [], "confirmation_gate_rejections": 0})


@dataclass
class ToolOutcome:
    name: str
    ok: bool
    payload: dict
    kind: ToolKind | None
    duration_ms: int = 0
    boundary: bool = False  # a confirmation was created: nothing else may run this turn and Genie must stop
    uncertain: bool = False

    def for_model(self) -> dict:
        if not self.ok:
            return {"ok": False, "error": self.payload}
        result = shrink(self.payload)
        if self.name == "search_restaurants" and isinstance(result, dict) and result.get("total") == 0:
            result["note"] = EMPTY_SEARCH_NOTE
        return {"ok": True, "result": result}


def shrink(data: Any, max_chars: int = MAX_RESULT_CHARS) -> Any:
    """Bound what is sent back to the model: drop trailing list items from the largest list until the result fits."""
    text = json.dumps(data, default=str)
    if len(text) <= max_chars:
        return json.loads(text)
    data = json.loads(text)
    for _ in range(400):
        lists: list[list] = []

        def collect(node):
            if isinstance(node, dict):
                for v in node.values():
                    collect(v)
            elif isinstance(node, list):
                lists.append(node)
                for v in node:
                    collect(v)

        collect(data)
        lists = [lst for lst in lists if len(lst) > 1]
        if not lists or len(json.dumps(data, default=str)) <= max_chars:
            break
        max(lists, key=lambda lst: len(json.dumps(lst, default=str))).pop()
    if isinstance(data, dict):
        data["_truncated"] = True
    return data


def summarize(name: str, payload: dict) -> str:
    try:
        if name == "search_restaurants":
            return f"{payload['total']} matching restaurants"
        if name == "get_menu":
            return f"{payload['total']} dishes at {payload['restaurant']['name']}"
        if name in ("view_cart", "add_to_cart", "set_item_quantity", "remove_item", "replace_item", "clear_cart"):
            return f"cart: {payload['item_count']} items, total {payload['total']}"
        if name == "preview_order":
            return f"preview ready, total {payload['total']}"
        if name == "track_order":
            return f"order {payload['order_id']} is {payload['status']}"
        if name == "cancel_order":
            return f"order {payload['order']['order_id']} {payload['order']['status'].lower()}"
        if name == "list_my_orders":
            return f"{len(payload['orders'])} recent orders"
    except (KeyError, TypeError):
        pass
    return "done"


class ToolExecutor:
    def __init__(self, *, session_factory: Callable[[], sessionmaker], conv: Conversation, turn: TurnState, mcp: McpConnection, registry: Registry):
        self._factory, self.conv, self.turn, self.mcp, self.registry = session_factory, conv, turn, mcp, registry

    # ------------------------------------------------------------------------------------------------ entry point
    async def execute(self, call: LlmFunctionCall) -> ToolOutcome:
        name, turn = call.name, self.turn
        spec = self.registry.specs.get(name)
        if spec is None:
            return self._reject(name, None, "UNKNOWN_TOOL", "That tool does not exist.")
        if spec.kind is ToolKind.PLACE or not spec.model_facing:
            return self._reject(name, spec, "TOOL_NOT_PERMITTED", "Orders are placed only by the system after the user's own explicit approval, never by a tool call.")
        if turn.tool_calls >= turn.max_tool_calls:
            return self._reject(name, spec, "TOOL_BUDGET_EXCEEDED", "Too many tool calls in one turn.")
        args = call.args if isinstance(call.args, dict) else None
        if args is None:
            return self._reject(name, spec, "INVALID_ARGUMENTS", "Arguments must be an object.")
        problems = sorted(spec.validator().iter_errors(args), key=lambda e: list(e.absolute_path))
        if problems:
            return self._reject(name, spec, "INVALID_ARGUMENTS", "The tool arguments are invalid.",
                                errors=[{"field": ".".join(str(p) for p in e.absolute_path) or "(arguments)", "rule": e.validator} for e in problems[:5]])
        refusal = await self._policy(spec, args)
        if refusal is not None:
            return self._reject(name, spec, refusal["code"], refusal["message"], **refusal.get("details", {}))
        args = self._with_session_filters(name, args)
        refusal = self._read_refusal(name, args)
        if refusal is not None:
            return self._reject(name, spec, refusal["code"], refusal["message"])
        turn.tool_calls += 1
        turn.emit("tool_started", call_id=call.id or f"{name}-{turn.tool_calls}", name=name, arguments=args)
        started = time.monotonic()
        mutating = spec.kind in (ToolKind.CART_MUTATION, ToolKind.PREVIEW, ToolKind.CANCEL)
        turn.mutation_in_flight = mutating
        try:
            ok, payload, uncertain = await self._run(spec, args)
        finally:
            turn.mutation_in_flight = False
        ms = int((time.monotonic() - started) * 1000)
        outcome = ToolOutcome(name, ok, payload, spec.kind, ms, uncertain=uncertain)
        turn.metrics["tools"].append({"name": name, "ok": ok, "ms": ms})
        self._after(spec, args, outcome, call)
        return outcome

    def _reject(self, name: str, spec: ToolSpec | None, code: str, message: str, **details) -> ToolOutcome:
        self.turn.emit("tool_error", name=name, error=error_payload(code, message, **details), executed=False)
        self.turn.metrics["tools"].append({"name": name, "ok": False, "ms": 0, "rejected": code})
        return ToolOutcome(name, False, error_payload(code, message, **details), spec.kind if spec else None)

    # ------------------------------------------------------------------------------------------------ policy
    async def _policy(self, spec: ToolSpec, args: dict) -> dict | None:
        name, conv, text = spec.name, self.conv, self.turn.user_text
        if name in constraints.INTENT_PATTERNS and not constraints.has_intent(name, text):
            return error_payload("USER_INTENT_NOT_CLEAR", f"{name} needs the user to have clearly asked for it in their current message. Ask the user first.")
        if name == "cancel_order":
            order_id = args["order_id"]
            if order_id not in conv.known_order_ids and Decimal(order_id) not in constraints.numbers_in(text):
                return error_payload("ORDER_NOT_RESOLVED", "That order id did not come from the user or from an earlier tool result. Use list_my_orders and ask which order.")
        if name == "set_explicit_budget":
            amount = constraints.to_decimal(args["amount_inr"])
            if amount is None or amount not in constraints.numbers_in(text):
                return error_payload("BUDGET_NOT_STATED_BY_USER", "The budget must be an amount the user typed in this message.")
        if name == "add_session_allergy" and args["allergen"] not in constraints.extract_session_allergens(text):
            return error_payload("ALLERGY_NOT_STATED_BY_USER", "The user did not state that allergy in this message.")
        if name in ("add_to_cart", "set_item_quantity", "replace_item"):
            return await self._precheck_cart_change(name, args)
        if name == "preview_order":
            return await self.cart_constraint_problem()
        return None

    def _with_session_filters(self, name: str, args: dict) -> dict:
        """What the user stated in this conversation is applied to EVERY search and menu call, whatever the model passed, so it cannot be lost
        between steps: stated allergies are added, an explicitly requested diet narrows the stored one (never broadens it), and a stated total
        budget caps the price of any single dish (no dish dearer than the whole budget can ever fit)."""
        if name not in ("search_restaurants", "get_menu"):
            return args
        conv, out = self.conv, dict(args)
        if conv.session_allergens:
            out["exclude_allergens"] = sorted(set(args.get("exclude_allergens") or []) | conv.session_allergens)
        diet = constraints.stricter_diet(args.get("diet"), conv.request_diet)
        if diet is not None:
            out["diet"] = diet
        if conv.explicit_budget is not None:
            key = "max_dish_price" if name == "search_restaurants" else "max_price"
            given = constraints.to_decimal(args.get(key)) if args.get(key) is not None else None
            out[key] = float(min(given, conv.explicit_budget)) if given is not None else float(conv.explicit_budget)
        return out

    def _read_refusal(self, name: str, args: dict) -> dict | None:
        """Deterministic search discipline: no repeated or near-identical calls, a small bounded number of searches and menus per message, and
        menus only for restaurants that actually appeared in a search result (not for any restaurant whose name merely resembles the request)."""
        turn = self.turn
        if name not in ("search_restaurants", "get_menu"):
            return None
        key = name + json.dumps({k: v for k, v in args.items() if k not in ("limit", "sort")}, sort_keys=True, default=str)
        if key in turn.seen_reads:
            return error_payload("DUPLICATE_CALL", "You already ran this exact call in this message; its result is above. Use it, or answer the user now.")
        if name == "search_restaurants" and turn.searches >= MAX_SEARCHES_PER_TURN:
            return error_payload("SEARCH_LIMIT_REACHED", "Enough searches have been run for one message. Answer the user now from the results you already have.")
        if name == "get_menu":
            if turn.menus >= MAX_MENUS_PER_TURN:
                return error_payload("MENU_LIMIT_REACHED", "Enough menus have been read for one message. Answer the user now from the results you already have.")
            rid = args.get("restaurant_id")
            if rid not in self.conv.known_restaurant_ids and str(rid) not in turn.user_text:
                return error_payload("RESTAURANT_NOT_FROM_RESULTS", "Read menus only for restaurants returned by a search in this conversation. Search first.")
        turn.seen_reads.add(key)
        if name == "search_restaurants":
            turn.searches += 1
        else:
            turn.menus += 1
        return None

    async def _read(self, dish_ids: list[str]) -> tuple[dict, dict]:
        user_id = self.conv.user_id
        factory = self._factory()

        def work():
            with factory() as db:
                cart = cart_service.get_cart(db, user_id).model_dump(mode="json")
                dishes = {}
                if dish_ids:
                    for d in db.scalars(select(Dish).where(Dish.id.in_(dish_ids))):
                        dishes[d.id] = {"name": d.name, "price": Decimal(d.price), "allergens": d.allergens}
                return cart, dishes

        return await anyio.to_thread.run_sync(work)

    async def _precheck_cart_change(self, name: str, args: dict) -> dict | None:
        conv = self.conv
        if not conv.session_allergens and conv.explicit_budget is None:
            return None  # nothing stated by the user beyond the stored profile, which the backend enforces itself
        new_id = args.get("dish_id") if name == "add_to_cart" else args.get("new_dish_id") if name == "replace_item" else None
        cart, dishes = await self._read([new_id] if new_id else [])
        new = dishes.get(new_id) if new_id else None
        if new is not None:
            conflict = constraints.allergen_conflicts(conv.session_allergens, new["allergens"])
            if conflict:
                return error_payload("SESSION_ALLERGEN_CONFLICT", f"{new['name']} contains {', '.join(conflict)}, which the user said to avoid. It was not added. Offer a different dish.",
                                     dish_id=new_id, allergens=conflict)
        if conv.explicit_budget is None:
            return None
        items = {i["dish_id"]: i for i in cart["items"]}
        total = Decimal(cart["total"])
        if name == "add_to_cart" and new is not None:
            projected = total + new["price"] * args.get("quantity", 1)
        elif name == "set_item_quantity" and args["dish_id"] in items:
            line = items[args["dish_id"]]
            projected = total - Decimal(line["line_total"]) + Decimal(line["unit_price"]) * args["quantity"]
        elif name == "replace_item" and args["old_dish_id"] in items and new is not None:
            old = items[args["old_dish_id"]]
            qty = args.get("quantity", old["quantity"])
            projected = total - Decimal(old["line_total"]) + new["price"] * qty + (Decimal(items[new_id]["line_total"]) if new_id in items else 0)
        else:
            return None  # the backend will report the real problem (unknown item, wrong restaurant, ...)
        if projected > conv.explicit_budget and projected > total:
            return error_payload("BUDGET_WOULD_BE_EXCEEDED",
                                 f"This change would make the total {projected:.2f} rupees, above the user's stated budget of {conv.explicit_budget:.2f}. Nothing was changed. "
                                 "Tell the user the new total and ask how they want to proceed.", current_total=f"{total:.2f}", new_total=f"{projected:.2f}", budget=f"{conv.explicit_budget:.2f}")
        return None

    async def cart_constraint_problem(self) -> dict | None:
        """Check the WHOLE current cart against the user's stated allergies and budget (used before a preview and before placement)."""
        conv = self.conv
        if not conv.session_allergens and conv.explicit_budget is None:
            return None
        cart, _ = await self._read([])
        _, dishes = await self._read([i["dish_id"] for i in cart["items"]])
        bad = [{"dish_id": i["dish_id"], "name": i["name"], "allergens": c} for i in cart["items"]
               if i["dish_id"] in dishes and (c := constraints.allergen_conflicts(conv.session_allergens, dishes[i["dish_id"]]["allergens"]))]
        if bad:
            return error_payload("SESSION_ALLERGEN_CONFLICT", "The cart contains a dish with an allergen the user said to avoid. Remove or replace it before checkout.", items=bad)
        if conv.explicit_budget is not None and Decimal(cart["total"]) > conv.explicit_budget:
            return error_payload("BUDGET_EXCEEDED", f"The cart total {cart['total']} is above the user's stated budget of {conv.explicit_budget:.2f}. Ask the user how to proceed.",
                                 total=cart["total"], budget=f"{conv.explicit_budget:.2f}")
        return None

    # ------------------------------------------------------------------------------------------------ execution
    async def _run(self, spec: ToolSpec, args: dict) -> tuple[bool, dict, bool]:
        if spec.source == "mcp":
            try:
                is_error, data = await self.mcp.call(spec.name, args)
            except McpTransportError as exc:
                if spec.kind in (ToolKind.READ,):
                    return False, error_payload("TOOL_UNAVAILABLE", "The tool could not be reached. Nothing was changed."), False
                return False, error_payload("OUTCOME_UNCERTAIN", "The connection failed, so it is not known whether this took effect. It was NOT retried. "
                                            "Check the cart or orders before doing anything else."), True
            return (not is_error), data, False
        return await self._run_internal(spec, args)

    async def _run_internal(self, spec: ToolSpec, args: dict) -> tuple[bool, dict, bool]:
        name, conv = spec.name, self.conv
        if spec.kind is ToolKind.SESSION_STATE:
            if name == "set_explicit_budget":
                conv.explicit_budget = constraints.to_decimal(args["amount_inr"])
                return True, {"explicit_budget_inr": f"{conv.explicit_budget:.2f}"}, False
            conv.session_allergens.add(args["allergen"])
            return True, {"session_allergens": sorted(conv.session_allergens)}, False
        user_id, factory = conv.user_id, self._factory()

        def work():
            with factory() as db:
                if name == "set_item_quantity":
                    return cart_service.update_quantity(db, user_id, args["dish_id"], args["quantity"]).model_dump(mode="json")
                if name == "remove_item":
                    return cart_service.remove_item(db, user_id, args["dish_id"]).model_dump(mode="json")
                if name == "replace_item":
                    return cart_service.replace_item(db, user_id, args["old_dish_id"], args["new_dish_id"], args.get("quantity")).model_dump(mode="json")
                if name == "clear_cart":
                    return cart_service.clear_cart(db, user_id).model_dump(mode="json")
                if name == "list_my_orders":
                    return order_service.list_orders(db, user_id, args.get("limit", 5), 0).model_dump(mode="json")
                raise KeyError(name)

        try:
            return True, await anyio.to_thread.run_sync(work), False
        except CommerceError as exc:
            return False, exc.as_dict(), False

    # ------------------------------------------------------------------------------------------------ after a call
    def _after(self, spec: ToolSpec, args: dict, outcome: ToolOutcome, call: LlmFunctionCall) -> None:
        turn, conv, name = self.turn, self.conv, spec.name
        call_id = call.id or f"{name}-{turn.tool_calls}"
        if not outcome.ok:
            turn.emit("tool_error", call_id=call_id, name=name, error=outcome.payload, executed=True, uncertain=outcome.uncertain)
            return
        data = outcome.payload
        turn.digests[call_id] = conversation_repo.digest(name, data)  # before the event, so the saved trace can carry it
        turn.emit("tool_completed", call_id=call_id, name=name, ok=True, duration_ms=outcome.duration_ms, summary=summarize(name, outcome.payload))
        grounding.collect_names(data, conv.seen_names)
        if spec.kind is ToolKind.CART_MUTATION:
            if gate.invalidate(conv, "CART_CHANGED"):
                turn.emit("approval_invalidated", reason="CART_CHANGED")
            turn.cart_mutated, turn.last_cart = True, data
            turn.emit("cart_updated", cart=data, source=name)
        elif name == "view_cart":
            turn.last_cart = data
            turn.emit("cart_updated", cart=data, source=name)
        elif spec.kind is ToolKind.PREVIEW:
            pending = gate.record_preview(conv, data, turn.number)
            outcome.boundary = True
            turn.stop_reason = "CONFIRMATION_BOUNDARY"
            turn.emit("confirmation_required", approval_id=pending.approval_id, stage="initial", total=data["total"], currency=data.get("currency", "INR"),
                      expires_at=data["expires_at"], restaurant=data["restaurant"], items=data["items"], eta=data.get("eta"),
                      high_value=pending.high_value, high_value_threshold=data.get("high_value_threshold"), warnings=data.get("warnings", []),
                      delivery_city=data.get("delivery_city"), delivery_address=data.get("delivery_address"))
        elif name == "search_restaurants":
            conv.known_restaurant_ids.update(r["restaurant_id"] for r in data.get("results", []))
            turn.search_log.append({"args": args, "total": data.get("total", 0), "applied": data.get("applied", {}), "results": [
                {"name": r["name"], "dishes": [{"name": d["name"], "price": d["price"], "veg_type": d["veg_type"]} for d in r.get("matching_dishes", [])[:3]]}
                for r in data.get("results", [])[:3]]})
        elif name == "track_order":
            conv.known_order_ids.add(int(data["order_id"]))
            turn.order_status_seen = True
        elif name == "list_my_orders":
            conv.known_order_ids.update(int(o["order_id"]) for o in data["orders"])
            turn.order_status_seen = True
        elif name == "cancel_order":
            conv.known_order_ids.add(int(data["order"]["order_id"]))
            turn.cancel_succeeded = True
            turn.order_status_seen = True
