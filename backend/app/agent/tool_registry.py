"""Everything Genie may run, in one explicit allowlist.

* The eight public tools come from the live MCP server (their JSON Schemas are discovered, not copied), and the server must expose
  EXACTLY those eight names or Genie refuses to run.
* `place_order` is deliberately NOT offered to the model: placement happens only through the approval gate, with the confirmation id
  the server recorded. A model that nevertheless names it gets TOOL_NOT_PERMITTED.
* A few Genie-only internal tools cover cart editing and conversation state. They are NOT public MCP tools.
* Arguments are validated against a strict schema (unknown arguments are rejected), so a made-up field such as `approved`,
  `user_id`, `price` or `confirmation_id` never reaches a service.
"""
from dataclasses import dataclass
from enum import Enum
from typing import Any

from jsonschema import Draft202012Validator

from app.agent.llm_client import ToolDeclaration

EXPECTED_MCP_TOOLS = (
    "search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order",
)
MAX_RESULTS_FOR_MODEL = 10  # keeps tool results (and so input tokens) bounded


class ToolKind(str, Enum):
    READ = "read"
    CART_MUTATION = "cart_mutation"
    PREVIEW = "preview"  # creates a confirmation: a confirmation boundary
    PLACE = "place"
    CANCEL = "cancel"
    SESSION_STATE = "session_state"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict  # JSON Schema used for validation (additionalProperties is always false)
    kind: ToolKind
    source: str  # "mcp" | "internal"
    model_facing: bool = True

    def validator(self) -> Draft202012Validator:
        return Draft202012Validator(self.schema)


KINDS = {
    "search_restaurants": ToolKind.READ, "get_menu": ToolKind.READ, "view_cart": ToolKind.READ, "track_order": ToolKind.READ,
    "add_to_cart": ToolKind.CART_MUTATION, "preview_order": ToolKind.PREVIEW, "place_order": ToolKind.PLACE, "cancel_order": ToolKind.CANCEL,
}


def simplify_schema(node: Any) -> Any:
    """Make an MCP/pydantic JSON Schema simple for the model: drop titles and defaults, turn `X or null` into plain optional X."""
    if isinstance(node, list):
        return [simplify_schema(n) for n in node]
    if not isinstance(node, dict):
        return node
    node = {k: v for k, v in node.items() if k not in ("title", "default", "$schema")}
    options = node.get("anyOf")
    if isinstance(options, list):
        concrete = [o for o in options if not (isinstance(o, dict) and o.get("type") == "null")]
        if len(concrete) == 1:
            merged = {k: v for k, v in node.items() if k != "anyOf"}
            merged.update(concrete[0])
            return simplify_schema(merged)
    return {k: simplify_schema(v) for k, v in node.items()}


def _strict(schema: dict) -> dict:
    schema = dict(schema)
    schema["type"] = "object"
    schema.setdefault("properties", {})
    schema["additionalProperties"] = False
    return schema


def _mcp_spec(tool) -> ToolSpec:
    schema = _strict(simplify_schema(tool.inputSchema))
    description = (tool.description or "").strip()
    props = schema["properties"]
    if tool.name in ("search_restaurants", "get_menu") and "limit" in props:
        props["limit"] = {**props["limit"], "maximum": MAX_RESULTS_FOR_MODEL}
        description += f" Ask for at most {MAX_RESULTS_FOR_MODEL} results per call."
    if tool.name == "cancel_order":
        description += (" Call this ONLY when the user has clearly asked to cancel a specific order; if it is unclear which order, "
                        "call list_my_orders and ask which one.")
    if tool.name == "preview_order":
        description += (" After it succeeds Genie shows the user the preview and stops; the order can only be placed by the user's "
                        "NEXT message, so never tell the user an order is placed.")
    return ToolSpec(tool.name, description, schema, KINDS[tool.name], "mcp", model_facing=tool.name != "place_order")


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


_DISH_ID = {"type": "string", "minLength": 1, "maxLength": 16, "description": "A dish id such as D0001 taken from a tool result"}

INTERNAL_TOOLS = (
    ToolSpec("set_item_quantity",
             "Set the ABSOLUTE quantity of a dish that is already in the cart (for example 'make it two' means quantity 2). "
             "Use add_to_cart only to ADD more. Returns the updated cart.",
             _obj({"dish_id": _DISH_ID, "quantity": {"type": "integer", "minimum": 1, "maximum": 50}}, ["dish_id", "quantity"]),
             ToolKind.CART_MUTATION, "internal"),
    ToolSpec("remove_item", "Remove one dish from the cart. Use only when the user asked to remove it. Returns the updated cart.",
             _obj({"dish_id": _DISH_ID}, ["dish_id"]), ToolKind.CART_MUTATION, "internal"),
    ToolSpec("replace_item",
             "Swap one cart item for another dish from the SAME restaurant in a single step. Both ids must come from tool results; never invent "
             "a dish. quantity defaults to the old line's quantity. Returns the updated cart.",
             _obj({"old_dish_id": _DISH_ID, "new_dish_id": _DISH_ID, "quantity": {"type": "integer", "minimum": 1, "maximum": 50}},
                  ["old_dish_id", "new_dish_id"]), ToolKind.CART_MUTATION, "internal"),
    ToolSpec("clear_cart", "Remove everything from the cart. Use only when the user clearly asked to empty or start over.",
             _obj({}), ToolKind.CART_MUTATION, "internal"),
    ToolSpec("list_my_orders", "List the user's most recent orders (newest first) with their ids and statuses. Use it to find an order id.",
             _obj({"limit": {"type": "integer", "minimum": 1, "maximum": 10}}), ToolKind.READ, "internal"),
    ToolSpec("set_explicit_budget",
             "Record a strict TOTAL budget in rupees that the user just stated in THEIR OWN message (for example 'under 300'). The amount must "
             "be a number the user typed in this turn. Genie will then refuse cart changes and previews that exceed it.",
             _obj({"amount_inr": {"type": "number", "exclusiveMinimum": 0}}, ["amount_inr"]), ToolKind.SESSION_STATE, "internal"),
    ToolSpec("add_session_allergy",
             "Record an allergy the user just stated in THEIR OWN message (peanut, tree_nut, dairy, egg, gluten, soy or shellfish). "
             "It becomes a hard safety constraint for this conversation. Never use it to remove or relax an allergy.",
             _obj({"allergen": {"type": "string", "enum": ["peanut", "tree_nut", "dairy", "egg", "gluten", "soy", "shellfish"]}}, ["allergen"]),
             ToolKind.SESSION_STATE, "internal"),
)


class McpToolMismatch(RuntimeError):
    """The MCP server does not expose exactly the eight expected tools."""


@dataclass
class Registry:
    specs: dict[str, ToolSpec]

    @property
    def declarations(self) -> list[ToolDeclaration]:
        return [ToolDeclaration(s.name, s.description, s.schema) for s in self.specs.values() if s.model_facing]


def build_registry(mcp_tools: list) -> Registry:
    names = [t.name for t in mcp_tools]
    if sorted(names) != sorted(EXPECTED_MCP_TOOLS):
        raise McpToolMismatch("The MCP server does not expose exactly the expected tools.")
    specs = {t.name: _mcp_spec(t) for t in mcp_tools}
    for spec in INTERNAL_TOOLS:
        specs[spec.name] = spec
    for spec in specs.values():  # fail fast on any schema the validator or the model could not use
        Draft202012Validator.check_schema(spec.schema)
    return Registry(specs)
