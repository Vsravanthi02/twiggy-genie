"""Tool-error results: business failures become MCP `isError` results that keep the service's {code, message, details}.

Every error result carries the same JSON object twice: as `structuredContent` and as a JSON text block (older clients
only read text). Nothing here ever echoes request values, stack traces, SQL or secrets.
"""
import json
import logging

from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError

from app.services.errors import CommerceError

logger = logging.getLogger(__name__)

# Adapter-level codes (the commerce codes come from the services unchanged).
AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
UNKNOWN_TOOL = "UNKNOWN_TOOL"
INTERNAL_ERROR = "INTERNAL_ERROR"


class McpAuthenticationError(Exception):
    """A tool ran without an authenticated identity on its request. Cannot happen behind BearerAuthApp; fails closed."""


def error_result(code: str, message: str, details: dict | None = None) -> CallToolResult:
    payload = {"code": code, "message": message, "details": details or {}}
    return CallToolResult(
        isError=True,
        content=[TextContent(type="text", text=json.dumps(payload, default=str))],
        structuredContent=json.loads(json.dumps(payload, default=str)),
    )


def commerce_error_result(exc: CommerceError) -> CallToolResult:
    return error_result(exc.code, exc.message, exc.details)


def invalid_arguments_result(exc: ValidationError) -> CallToolResult:
    # Only where and why: pydantic's "input" echo and its URL are dropped on purpose.
    problems = [{"loc": [str(part) for part in e["loc"]], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return error_result(INVALID_ARGUMENTS, "The tool arguments are invalid.", {"errors": problems})


def internal_error_result(tool: str, cause: BaseException) -> CallToolResult:
    # The traceback goes to the server log only; the client learns nothing about the failure.
    logger.error("Unexpected error in MCP tool %s (%s)", tool, type(cause).__name__, exc_info=cause)
    return error_result(INTERNAL_ERROR, "An internal error occurred. Try again later.")
