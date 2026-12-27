"""The single choke point through which every model-proposed tool call must pass.

Order of checks for each call: allowlist -> not-model-facing (place_order) -> per-turn call budget -> strict argument schema ->
deterministic policy (destructive-intent wording, order-id resolution, session allergies and budget) -> execution (public tools through
the official MCP client with the USER's own token; a few Genie-only cart/order tools through the existing services) -> post-processing
(authoritative events, approval-state updates, boundaries). Mutations are executed one at a time, in order, and are NEVER retried.
"""
import json
import re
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
from app.agent import cart_intent, constraints, conversation_repo, freshness, grounding
from app.agent.conversation import Conversation
from app.agent.llm_client import LlmFunctionCall
from app.agent.tool_registry import Registry, ToolKind, ToolSpec
from app.guardrails.dietary import check_diet
from app.models import Dish
from app.services import cart_service, order_service, search_diagnosis
from app.services.food_taxonomy import CATEGORY_ALIASES
from app.services.restaurant_service import load_user
from app.services.errors import CommerceError
from app.services.search_diagnosis import DIET_WORDS

MCP_BASE = "http://127.0.0.1:8000"  # never contacted: requests go through an in-process ASGI transport (see McpConnection)
MCP_CALL_TIMEOUT = timedelta(seconds=30)
MAX_RESULT_CHARS = 14000
MAX_SEARCHES_PER_TURN = 3  # one targeted search plus at most two bounded alternatives
MAX_MENUS_PER_TURN = 2
EMPTY_SEARCH_NOTE = ("No restaurant matched these filters. `diagnosis` (when present) is the system's own grounded reason, and the system will state it to the user BEFORE your reply: "
                     "do not restate or add to the reason, and never claim a cause that `diagnosis` does not give. When `related_results` has restaurants they are verified alternatives of the same "
                     "dish family that keep every limit: say briefly that they are alternatives (not exact matches) and name at most three of them. When it has none, ask ONE short question "
                     "about broadening the search (for example another cuisine) and do not search again for a cuisine the user did not ask for. Any search you run yourself must keep the same diet, allergen, city and price limits. "
                     "Never suggest changing an allergy or diet setting. Never name a dish or restaurant no tool returned.")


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
    zero_search: bool = False  # a primary search found nothing: later broadening needs the user's say-so
    empty_primary: dict | None = None  # grounded facts about that empty search and the related search that followed it
    stop_reason: str | None = None
    cart_auth: "cart_intent.CartAuthorization | None" = None  # what THIS user message authorises (decided once, from the user's text only)
    cart_grant: Any = None  # the grant a cart call in flight would use; consumed only if the call succeeds
    cart_refused: bool = False  # a cart change the user did not ask for was refused in this turn
    cart_log: list[dict] = field(default_factory=list)  # every Genie cart call this turn, in order: tool, dish ids, quantity, ok, error code
    dish_names: dict[str, str] = field(default_factory=dict)  # names of the dishes those calls touched (from the services, never from the model)
    # Phase 10.6.1: freshness. What THIS turn's tools returned, and the restrictions those results were produced under.
    fresh_names: set[str] = field(default_factory=set)  # lowercase dish and restaurant names returned by a tool in this turn
    searched: bool = False  # a search or a menu succeeded in this turn
    profile: dict | None = None  # the stored diet, allergens and city, read once at the start of the turn
    basis_changes: list[str] = field(default_factory=list)  # what changed since the results this conversation saw last
    results_basis: dict | None = None  # the restrictions this turn's latest search or menu ran under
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
    meta: dict | None = None  # display-safe metadata about a search (role, total, diagnosis); sent with tool_completed and saved in the trace
    extra: dict = field(default_factory=dict)  # grounded additions shown to the model (diagnosis, related_results)
    snapshot: dict | None = None  # Phase 10.5.2: what the result cards show, saved with the reply (never shown to the model)
    restrictions: dict | None = None  # Phase 10.6.1: where each applied restriction comes from (profile or this chat), shown to the model

    def for_model(self) -> dict:
        if not self.ok:
            return {"ok": False, "error": self.payload}
        result = shrink(self.payload)
        if self.name == "search_restaurants" and isinstance(result, dict) and result.get("total") == 0:
            result.update(self.extra)
            result["note"] = EMPTY_SEARCH_NOTE
        if self.restrictions and isinstance(result, dict):
            result["restrictions_applied"] = self.restrictions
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
    async def execute(self, call: LlmFunctionCall, initiated_by: str | None = None) -> ToolOutcome:
        outcome = await self._execute(call, initiated_by)
        spec = self.registry.specs.get(call.name)
        if spec is not None and spec.kind is ToolKind.CART_MUTATION:  # what really happened, for an honest reply when only part of it worked
            args = call.args if isinstance(call.args, dict) else {}
            self.turn.cart_log.append({"tool": call.name, "dish": args.get("dish_id") or args.get("old_dish_id"), "new": args.get("new_dish_id"),
                                       "quantity": args.get("quantity"), "ok": outcome.ok,
                                       "code": None if outcome.ok else (outcome.payload or {}).get("code") if isinstance(outcome.payload, dict) else "UNKNOWN"})
        return outcome

    async def _execute(self, call: LlmFunctionCall, initiated_by: str | None = None) -> ToolOutcome:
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
        turn.emit("tool_started", call_id=call.id or f"{name}-{turn.tool_calls}", name=name, arguments=args, **({"initiated_by": initiated_by} if initiated_by else {}))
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
        if ok and name == "search_restaurants":
            await self._classify_search(args, outcome)
        if ok:
            outcome.snapshot = await self._snapshot(name, payload)
            if name in ("search_restaurants", "get_menu"):
                outcome.restrictions = freshness.applied_sources(freshness.restrictions(turn.profile, self.conv))
        self._after(spec, args, outcome, call)
        if ok and name == "search_restaurants" and outcome.meta and outcome.meta.get("total") == 0 and outcome.meta.get("role") == "primary":
            await self._related_search(args, outcome)
        return outcome

    def _reject(self, name: str, spec: ToolSpec | None, code: str, message: str, **details) -> ToolOutcome:
        self.turn.emit("tool_error", name=name, error=error_payload(code, message, **details), executed=False)
        self.turn.metrics["tools"].append({"name": name, "ok": False, "ms": 0, "rejected": code})
        return ToolOutcome(name, False, error_payload(code, message, **details), spec.kind if spec else None)

    # ------------------------------------------------------------------------------------------------ policy
    async def _policy(self, spec: ToolSpec, args: dict) -> dict | None:
        name, conv, text = spec.name, self.conv, self.turn.user_text
        if spec.kind is ToolKind.CART_MUTATION or name == "preview_order":
            refusal = await self._cart_authorization(name, args)
            if refusal is not None:
                if spec.kind is ToolKind.CART_MUTATION:
                    self.turn.cart_refused = True
                return refusal
        elif name in constraints.INTENT_PATTERNS and not constraints.has_intent(name, text):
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

    # ------------------------------------------------------------------------------------------------ cart authorisation (Phase 10.5.3)
    def authorization(self) -> "cart_intent.CartAuthorization":
        turn, conv = self.turn, self.conv
        if turn.cart_auth is None:
            offer = conv.offer
            offer_valid = bool(offer) and offer.get("turn") == turn.number - 1 and conv.pending is None
            turn.cart_auth = cart_intent.authorize(turn.user_text, offer_valid=offer_valid)
        return turn.cart_auth

    def _refs(self, target: "cart_intent.Target") -> tuple[str, set[str]]:
        """Resolve a reference ("it", "the second one", "the dish I offered") to dish ids: ("ok", ids) or ("ambiguous", set())."""
        conv, ref = self.conv, target.ref
        offer = conv.offer if conv.offer and conv.offer.get("turn") == self.turn.number - 1 else None
        if ref in ("offer", "it") and offer is not None:
            return ("ok", set(offer["dish_ids"])) if not offer.get("ambiguous") and offer["dish_ids"] else ("ambiguous", set())
        if ref == "it" and conv.last_cart_dish and conv.last_cart_turn == self.turn.number - 1:
            return "ok", {conv.last_cart_dish}  # "add one more" right after Genie changed the cart: that dish
        if ref == "it":
            entries = conv.shown_refs
            return ("ok", set(entries[0])) if len(entries) == 1 and len(entries[0]) == 1 else ("ambiguous", set())
        if ref and ref.lstrip("-").isdigit():
            k, entries = int(ref), conv.shown_refs
            entry = entries[k - 1] if 0 < k <= len(entries) else entries[-1] if k == -1 and entries else None
            return ("ok", set(entry)) if entry and len(entry) == 1 else ("ambiguous", set())
        return "ambiguous", set()

    def _dish_matches(self, target: "cart_intent.Target", dish_id: str, dish_name: str | None) -> str:
        """"yes", "no" or "ambiguous": may this target's action touch this dish?"""
        if target.any_dish:
            return "yes"
        if dish_id and re.search(rf"\b{re.escape(dish_id.lower())}\b", self.turn.user_text.lower()):
            return "yes"  # the user typed this dish id themselves
        if target.ref is not None:
            status, ids = self._refs(target)
            if status != "ok":
                return "ambiguous"
            if dish_id not in ids:
                return "no"
            if target.stems and not (dish_name and set(target.stems) <= cart_intent.name_stems(dish_name)):
                return "no"  # "egg fried rice please" accepts the offer only if the offered dish IS egg fried rice
            return "yes"
        if dish_name is None:
            return "no"
        have = cart_intent.name_stems(dish_name)
        if set(target.stems) <= have or any(alt and set(alt) <= have for alt in target.alternatives):
            return "yes"
        return "no"

    def _cart_line_matches(self, target: "cart_intent.Target", dish_id: str, cart: dict) -> str:
        """The same for a dish already in the cart ("remove the dosa", "make it two"): "it" is the only line, or the dish Genie last changed."""
        lines = cart.get("items") or []
        line = next((i for i in lines if i["dish_id"] == dish_id), None)
        if line is None:
            return "yes"  # not in the cart: the service answers CART_ITEM_NOT_FOUND and nothing changes
        if target.ref and target.ref.lstrip("-").isdigit() and not self.conv.shown_refs:
            k = int(target.ref)  # nothing was shown in this chat: "the first one" is the cart's first line
            pick = lines[k - 1] if 0 < k <= len(lines) else lines[-1] if k == -1 else None
            return "ambiguous" if pick is None else ("yes" if pick["dish_id"] == dish_id else "no")
        if target.ref == "it" and not (self.conv.offer and self.conv.offer.get("turn") == self.turn.number - 1):
            if len(lines) == 1:
                return "yes" if lines[0]["dish_id"] == dish_id else "no"
            last = self.conv.last_cart_dish
            if last and any(i["dish_id"] == last for i in lines):
                return "yes" if last == dish_id else "no"
            return "ambiguous"
        if target.stems and line is None:
            return "no"
        return self._dish_matches(target, dish_id, line["name"] if line else None)

    async def _cart_authorization(self, name: str, args: dict) -> dict | None:
        """Fail-closed boundary for every Genie cart change and for a preview: allowed only if the user's CURRENT message asked for it, and only for the dish
        and quantity it named. Model arguments can never grant anything; tool data never reaches this decision."""
        auth, turn = self.authorization(), self.turn
        turn.cart_grant = None
        if name == "preview_order":
            if auth.preview:  # "order/get me/prepare ..." or a checkout request; "pick X and add it to my cart" did not ask for a preview
                return None
            return error_payload("CHECKOUT_NOT_REQUESTED", "No preview: the user has not asked to check out or order in this message. Answer them, and ask whether they want to check out.",
                                 intent=auth.intent)
        not_asked = ("CART_MUTATION_NOT_AUTHORIZED", "Cart not changed: in this message the user did not ask to change the cart (" + auth.reason + "). "
                     "Show what you found and ask whether they want it added. Do not say anything was added or changed.")
        new_id = args.get("dish_id") if name == "add_to_cart" else args.get("new_dish_id") if name == "replace_item" else None
        cart, dishes = await self._read([new_id] if new_id else [])
        dish_name = dishes.get(new_id, {}).get("name") if new_id else None
        turn.dish_names.update({i["dish_id"]: i["name"] for i in cart.get("items") or [] if i.get("name")})
        turn.dish_names.update({k: v["name"] for k, v in dishes.items() if v.get("name")})
        if name == "add_to_cart":
            if not auth.adds:
                return error_payload(*not_asked, intent=auth.intent)
            quantity = args.get("quantity", 1)
            verdicts = [(g, self._dish_matches(g.target, new_id, dish_name)) for g in auth.adds]
            fresh = [(g, v) for g, v in verdicts if not g.used]
            for g, v in fresh:
                if v == "yes" and quantity == (g.quantity or 1):
                    turn.cart_grant = g
                    return None
            if any(v == "ambiguous" for _, v in fresh):
                return error_payload("CART_REFERENCE_AMBIGUOUS", "Cart not changed: it is not clear which dish the user means. Ask ONE short question naming the options; change nothing until they answer.")
            hit = next((g for g, v in fresh if v == "yes"), None)
            if hit is not None:
                return error_payload("CART_MUTATION_NOT_AUTHORIZED", f"Cart not changed: the user asked for quantity {hit.quantity or 1}, not {quantity}. Use exactly the quantity the user gave, or ask.",
                                     intent=auth.intent, quantity_requested=hit.quantity or 1)
            if any(v == "yes" for g, v in verdicts if g.used):
                return error_payload("CART_MUTATION_ALREADY_DONE", "Cart not changed again: this addition was already made in this message. Do not repeat it.")
            asked = " and ".join(g.target.describe() for g in auth.adds)
            return error_payload("CART_MUTATION_NOT_AUTHORIZED", f"Cart not changed: the user asked for {asked}, and {dish_name or 'that dish'} is not what they asked for. Never substitute "
                                 "a different dish: show it as an option and ask the user first.", intent=auth.intent)
        if name == "set_item_quantity":
            if auth.quantity is None or auth.quantity_used:
                return error_payload(*not_asked, intent=auth.intent) if auth.quantity is None else error_payload("CART_MUTATION_ALREADY_DONE", "Cart not changed again: the quantity was already set in this message.")
            target, n = auth.quantity
            verdict = self._cart_line_matches(target, args["dish_id"], cart)
            if verdict == "ambiguous":
                return error_payload("CART_REFERENCE_AMBIGUOUS", "Cart not changed: it is not clear which item the user means. Ask which dish; change nothing until they answer.")
            if verdict != "yes" or args["quantity"] != n:
                return error_payload("CART_MUTATION_NOT_AUTHORIZED", f"Cart not changed: the user asked to set {target.describe()} to {n}. Use exactly that item and quantity, or ask.", intent=auth.intent)
            turn.cart_grant = "quantity"
            return None
        if name == "remove_item":
            for entry in auth.removes:
                if entry[1]:
                    continue
                verdict = self._cart_line_matches(entry[0], args["dish_id"], cart)
                if verdict == "ambiguous":
                    return error_payload("CART_REFERENCE_AMBIGUOUS", "Cart not changed: it is not clear which item the user wants removed. Ask which one; change nothing until they answer.")
                if verdict == "yes":
                    turn.cart_grant = entry
                    return None
            return error_payload(*not_asked, intent=auth.intent) if not auth.removes else error_payload(
                "CART_MUTATION_NOT_AUTHORIZED", "Cart not changed: that is not the item the user asked to remove. Ask which item they mean.", intent=auth.intent)
        if name == "replace_item":
            if auth.replace is None or auth.replace[3]:
                return error_payload(*not_asked, intent=auth.intent)
            old, new, qty, _ = auth.replace
            line = next((i for i in cart.get("items") or [] if i["dish_id"] == args["old_dish_id"]), None)
            v_old = self._cart_line_matches(old, args["old_dish_id"], cart)
            if new.ref == "other":
                shown = [e for e in self.conv.shown_refs if len(e) == 1 and e[0] != args["old_dish_id"]]
                v_new = ("yes" if shown[0][0] == new_id else "no") if len(shown) == 1 else "ambiguous"
            else:
                v_new = self._dish_matches(new, new_id, dish_name)
            if "ambiguous" in (v_old, v_new):
                return error_payload("CART_REFERENCE_AMBIGUOUS", "Cart not changed: it is not clear which dishes the user means. Ask; change nothing until they answer.")
            wanted = qty if qty is not None else (line["quantity"] if line else None)
            if v_old != "yes" or v_new != "yes" or (args.get("quantity") is not None and wanted is not None and args["quantity"] != wanted):
                return error_payload("CART_MUTATION_NOT_AUTHORIZED", f"Cart not changed: the user asked to replace {old.describe()} with {new.describe()}. Use exactly those dishes, or ask.", intent=auth.intent)
            turn.cart_grant = "replace"
            return None
        if name == "clear_cart":
            if not auth.clear:
                return error_payload(*not_asked, intent=auth.intent)
            if auth.clear_used:
                return error_payload("CART_MUTATION_ALREADY_DONE", "The cart was already cleared in this message.")
            turn.cart_grant = "clear"
            return None
        return error_payload(*not_asked, intent=auth.intent)

    def _consume_grant(self, name: str, args: dict) -> None:
        """A grant is used up only by a cart change that SUCCEEDED (a dish the backend refused can be followed by another compatible choice)."""
        auth, grant, conv = self.turn.cart_auth, self.turn.cart_grant, self.conv
        self.turn.cart_grant = None
        if auth is None or grant is None:
            return
        if isinstance(grant, cart_intent.AddGrant):
            grant.used = True
        elif grant == "quantity":
            auth.quantity_used = True
        elif grant == "replace" and auth.replace is not None:
            auth.replace[3] = True
        elif grant == "clear":
            auth.clear_used = True
        elif isinstance(grant, list):
            grant[1] = True
        conv.last_cart_turn = self.turn.number
        conv.last_cart_dish = args.get("dish_id") if name in ("add_to_cart", "set_item_quantity") else args.get("new_dish_id") if name == "replace_item" else conv.last_cart_dish

    def _with_session_filters(self, name: str, args: dict) -> dict:
        """What the user stated in this conversation is applied to EVERY search and menu call, whatever the model passed, so it cannot be lost
        between steps: stated allergies are added, an explicitly requested diet narrows the stored one (never broadens it), and a stated total
        budget caps the price of any single dish (no dish dearer than the whole budget can ever fit).

        Phase 10.6.1: the diet filter is ONLY the diet the user asked for in this chat (`request_diet`, read from their own words). A diet the model adds on
        its own is dropped: an egg allergy is not a request for vegetarian food, so it must not silently narrow the results (the stored profile diet is
        applied by the backend anyway, and the allergy by `exclude_allergens`)."""
        if name not in ("search_restaurants", "get_menu"):
            return args
        conv, out = self.conv, dict(args)
        if conv.session_allergens:
            out["exclude_allergens"] = sorted(set(args.get("exclude_allergens") or []) | conv.session_allergens)
        out.pop("diet", None)
        if conv.request_diet is not None:
            out["diet"] = conv.request_diet
        if name == "get_menu" and "jain_only" in out:
            out["jain_only"] = conv.request_diet == "jain"  # the same rule for the menu's own Jain switch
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
        if name == "search_restaurants" and turn.zero_search and self._broadens_without_asking(args):
            return error_payload("BROADENING_NEEDS_USER", "The exact search found nothing. Do not switch to a wider cuisine or category the user did not ask for: tell the user what was "
                                 "found (or not), and ask whether they want you to broaden the search.")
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

    def _broadens_without_asking(self, args: dict) -> bool:
        """After an empty exact search, a cuisine or category the user never mentioned is a broadening that needs their say-so."""
        turn_text = self.turn.user_text.lower()
        cuisine = (args.get("cuisine") or "").strip().lower()
        if cuisine and cuisine not in turn_text:
            return True
        term = " ".join((args.get("dish") or "").lower().split())
        return bool(term) and term in CATEGORY_ALIASES and term not in turn_text

    async def _snapshot(self, name: str, data: dict) -> dict | None:
        """The saved cards for this result. Search results do not list allergens, so the dishes' allergens AS THEY ARE NOW (at the time of the reply) are
        added, so the record shows what the card was based on. Best effort: a failed lookup leaves the allergens out, never the card."""
        snap = conversation_repo.snapshot(name, data)
        if not snap or snap.get("kind") != "search":
            return snap
        dishes = [d for r in snap["results"] for d in r.get("matching_dishes", []) if isinstance(d, dict) and "allergens" not in d]
        ids = sorted({d.get("dish_id") for d in dishes if d.get("dish_id")})
        if not ids:
            return snap
        factory = self._factory()

        def work():
            with factory() as db:
                return {i: list(a or []) for i, a in db.execute(select(Dish.id, Dish.allergens).where(Dish.id.in_(ids)))}

        try:
            found = await anyio.to_thread.run_sync(work)
        except Exception:  # noqa: BLE001 - the allergen list is a detail of the record, never a reason to lose it
            return snap
        for d in dishes:
            if d.get("dish_id") in found:
                d["allergens"] = found[d["dish_id"]]
        return snap

    async def _classify_search(self, args: dict, outcome: ToolOutcome) -> None:
        """Say what kind of result this search is (exact request, same-family alternative, related broadening, nothing) and, for an empty search for a specific dish,
        decide WHY from the data. Metadata only: it changes nothing the search returned."""
        turn, data = self.turn, outcome.payload
        total = int(data.get("total", 0) or 0)
        applied = data.get("applied") or {}
        dish = (args.get("dish") or "").strip()
        role = "related" if (turn.zero_search and total > 0) else "primary"
        outcome.meta = {"role": role, "total": total, "requested": dish or None}
        if total > 0 or role != "primary":
            return
        turn.zero_search = True
        if not dish or applied.get("dish_category"):
            return  # a category or restaurant-name search names no dish to explain
        factory = self._factory()
        conv = self.conv
        city = applied.get("city") or ""
        max_price = args.get("max_dish_price")

        def work():
            with factory() as db:
                return search_diagnosis.diagnose(db, load_user(db, conv.user_id), dish=dish, city=city, session_allergens=set(conv.session_allergens),
                                                 request_diet=conv.request_diet, max_price=max_price)  # only the user's own stated diet is "from this chat"

        try:
            diag = await anyio.to_thread.run_sync(work)
        except Exception:  # noqa: BLE001 - an explanation is a courtesy: a failure here must never fail the search
            return
        outcome.meta["diagnosis"] = diag
        outcome.extra["diagnosis"] = diag
        turn.empty_primary = {"diagnosis": diag, "city": city, "related_total": None, "related_term": None}

    async def _related_search(self, args: dict, outcome: ToolOutcome) -> None:
        """ONE bounded, same-family search after an empty exact search for a dish ("egg fried rice" -> "fried rice" -> "rice"). It runs through the same public search
        tool with the very same limits (profile and chat diet and allergens, budget, city), so it can never return anything the exact search could not. It is added to
        the step budget like any search and recorded in the trace as its own step; the model is shown its result in the same response."""
        turn, empty = self.turn, self.turn.empty_primary
        if empty is None:
            return
        diag = empty["diagnosis"]
        for term in search_diagnosis.related_terms(args.get("dish")):
            relaxed = {**args, "dish": term}
            key = "search_restaurants" + json.dumps({k: v for k, v in relaxed.items() if k not in ("limit", "sort")}, sort_keys=True, default=str)
            if key in turn.seen_reads or turn.tool_calls >= turn.max_tool_calls or turn.searches >= MAX_SEARCHES_PER_TURN:
                return
            turn.seen_reads.add(key)
            turn.searches += 1
            turn.tool_calls += 1
            call_id = f"related-{turn.id}-{turn.tool_calls}"
            turn.emit("tool_started", call_id=call_id, name="search_restaurants", arguments=relaxed, initiated_by="fallback")
            started = time.monotonic()
            spec = self.registry.specs.get("search_restaurants")
            ok, data, _ = await self._run(spec, relaxed) if spec is not None else (False, {}, False)  # the same path as every other executed tool
            is_error = not ok
            ms = int((time.monotonic() - started) * 1000)
            turn.metrics["tools"].append({"name": "search_restaurants", "ok": not is_error, "ms": ms, "fallback": True})
            if is_error:
                turn.emit("tool_error", call_id=call_id, name="search_restaurants", error=error_payload("TOOL_UNAVAILABLE", "The related search could not be completed."), executed=True)
                return
            total = int(data.get("total", 0) or 0)
            meta = {"role": "alternative", "total": total, "requested": args.get("dish"), "relaxed_to": term,
                    "label": search_diagnosis.alternative_label(diag, term) if total else None}
            turn.digests[call_id] = conversation_repo.digest("search_restaurants", data)
            turn.emit("tool_completed", call_id=call_id, name="search_restaurants", ok=True, duration_ms=ms, summary=summarize("search_restaurants", data), outcome=meta,
                      snapshot=await self._snapshot("search_restaurants", data))
            empty["related_term"] = term
            empty["related_total"] = total
            if total > 0:
                grounding.collect_names(data, self.conv.seen_names)
                grounding.collect_names(data, turn.fresh_names)
                self.conv.known_restaurant_ids.update(r["restaurant_id"] for r in data.get("results", []))
                turn.search_log.append({"args": relaxed, "role": "alternative", "total": total, "applied": data.get("applied", {}), "results": [
                    {"name": r["name"], "dishes": [{"name": d["name"], "price": d["price"], "veg_type": d["veg_type"]} for d in r.get("matching_dishes", [])[:3]]}
                    for r in data.get("results", [])[:3]]})
                outcome.extra["related_results"] = {"searched_dish": term, "total": total, "results": data.get("results", [])[:5]}
                return
        if empty.get("related_term"):
            outcome.extra["related_results"] = {"searched_dish": empty["related_term"], "total": 0, "results": []}

    async def _read(self, dish_ids: list[str]) -> tuple[dict, dict]:
        user_id = self.conv.user_id
        factory = self._factory()

        def work():
            with factory() as db:
                cart = cart_service.get_cart(db, user_id).model_dump(mode="json")
                dishes = {}
                if dish_ids:
                    for d in db.scalars(select(Dish).where(Dish.id.in_(dish_ids))):
                        dishes[d.id] = {"name": d.name, "price": Decimal(d.price), "allergens": d.allergens, "veg_type": d.veg_type, "jain_friendly": d.jain_friendly}
                return cart, dishes

        return await anyio.to_thread.run_sync(work)

    def _chat_diet_problem(self, dish: dict) -> bool:
        """Phase 10.6.1: a diet the user asked for in THIS chat ("Jain only") binds cart changes too, not only searches (fail safe on unreadable data)."""
        diet = self.conv.request_diet
        return diet is not None and not check_diet(diet, dish.get("veg_type"), dish.get("jain_friendly")).ok

    async def _precheck_cart_change(self, name: str, args: dict) -> dict | None:
        conv = self.conv
        if not conv.session_allergens and conv.explicit_budget is None and conv.request_diet is None:
            return None  # nothing stated by the user beyond the stored profile, which the backend enforces itself
        new_id = args.get("dish_id") if name == "add_to_cart" else args.get("new_dish_id") if name == "replace_item" else None
        cart, dishes = await self._read([new_id] if new_id else [])
        new = dishes.get(new_id) if new_id else None
        if new is not None:
            conflict = constraints.allergen_conflicts(conv.session_allergens, new["allergens"])
            if conflict:
                return error_payload("SESSION_ALLERGEN_CONFLICT", f"{new['name']} contains {', '.join(conflict)}, which the user said to avoid. It was not added. Offer a different dish.",
                                     dish_id=new_id, allergens=conflict)
            if self._chat_diet_problem(new):
                return error_payload("SESSION_DIET_CONFLICT", f"{new['name']} does not fit the {DIET_WORDS.get(conv.request_diet, conv.request_diet)} diet the user asked for in this chat. "
                                     "It was not added. Offer a dish that fits.", dish_id=new_id, diet=conv.request_diet)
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
        """Check the WHOLE current cart against the user's stated allergies, diet (Phase 10.6.1) and budget (used before a preview and before placement)."""
        conv = self.conv
        if not conv.session_allergens and conv.explicit_budget is None and conv.request_diet is None:
            return None
        cart, _ = await self._read([])
        _, dishes = await self._read([i["dish_id"] for i in cart["items"]])
        bad = [{"dish_id": i["dish_id"], "name": i["name"], "allergens": c} for i in cart["items"]
               if i["dish_id"] in dishes and (c := constraints.allergen_conflicts(conv.session_allergens, dishes[i["dish_id"]]["allergens"]))]
        if bad:
            return error_payload("SESSION_ALLERGEN_CONFLICT", "The cart contains a dish with an allergen the user said to avoid. Remove or replace it before checkout.", items=bad)
        off_diet = [{"dish_id": i["dish_id"], "name": i["name"]} for i in cart["items"] if i["dish_id"] in dishes and self._chat_diet_problem(dishes[i["dish_id"]])]
        if off_diet:
            word = DIET_WORDS.get(conv.request_diet, conv.request_diet)
            return error_payload("SESSION_DIET_CONFLICT", f"The cart contains {', '.join(i['name'] for i in off_diet)}, which does not fit the {word} diet the user asked for in this chat. "
                                 "Remove or replace it before checkout.", items=off_diet, diet=conv.request_diet)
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
        snap = outcome.snapshot
        turn.emit("tool_completed", call_id=call_id, name=name, ok=True, duration_ms=outcome.duration_ms, summary=summarize(name, outcome.payload),
                  **({"outcome": outcome.meta} if outcome.meta else {}), **({"snapshot": snap} if snap else {}))
        grounding.collect_names(data, conv.seen_names)
        grounding.collect_names(data, turn.fresh_names)
        if name in ("search_restaurants", "get_menu"):
            turn.searched = True
            if turn.profile is not None:
                turn.results_basis = freshness.basis(turn.profile, conv)
        if name == "search_restaurants" and (outcome.meta or {}).get("role") == "primary" and isinstance(call.args, dict):
            conv.last_search = freshness.last_search_args(call.args)  # what was searched for (the user's request), never the restriction filters
        if spec.kind is ToolKind.CART_MUTATION:
            self._consume_grant(name, args)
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
            turn.search_log.append({"args": args, "role": (outcome.meta or {}).get("role"), "total": data.get("total", 0), "applied": data.get("applied", {}), "results": [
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
