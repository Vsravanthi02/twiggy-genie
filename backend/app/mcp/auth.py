"""Bearer authentication for /mcp, in front of the SDK.

Every HTTP request (initialize, tools/list, tools/call, GET, DELETE, anything) must carry `Authorization: Bearer <jwt>`.
The token is validated by the same code as the REST API (`resolve_user_from_token`), the user row must exist, and only
the numeric user id is handed on, in the ASGI scope of THAT request. Tools read the identity from their own request's
scope, so there is no global or per-connection "current user" to leak between callers. Tokens are never logged.
"""
import json
import re
from collections.abc import Callable

import anyio.to_thread
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.dependencies import AuthenticationError, resolve_user_from_token

USER_ID_SCOPE_KEY = "twiggy.user_id"
_BEARER = re.compile(r"Bearer ([^\s]+)", re.IGNORECASE)  # RFC 7235 scheme names are case-insensitive; the token has no spaces


def extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    match = _BEARER.fullmatch(authorization.strip())
    return match.group(1) if match else None


def _resolve_user_id(factory: sessionmaker, token: str) -> int:
    with factory() as db:  # type: Session
        return resolve_user_from_token(db, token).id  # a short read; the session is closed (and rolled back) on exit


async def _reject(send: Send, *, invalid_token: bool) -> None:
    challenge = 'Bearer error="invalid_token"' if invalid_token else "Bearer"
    body = json.dumps({"detail": "Not authenticated."}).encode()
    await send({"type": "http.response.start", "status": 401, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
        (b"www-authenticate", challenge.encode()), (b"cache-control", b"no-store"),
    ]})
    await send({"type": "http.response.body", "body": body})


class BearerAuthApp:
    """ASGI wrapper: authenticate, stamp the request's scope with the user id, then call the MCP app."""

    def __init__(self, app: ASGIApp, get_session_factory: Callable[[], sessionmaker]):
        self.app = app
        self.get_session_factory = get_session_factory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # no websocket/other transports: nothing here is reachable unauthenticated
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        token = extract_bearer_token(Headers(scope=scope).get("authorization"))
        if token is None:
            await _reject(send, invalid_token=False)
            return
        try:
            factory = self.get_session_factory()
            user_id = await anyio.to_thread.run_sync(_resolve_user_id, factory, token)  # sync SQLAlchemy off the event loop
        except AuthenticationError:
            await _reject(send, invalid_token=True)
            return
        scope = {**scope, USER_ID_SCOPE_KEY: user_id}  # a copy: nothing from an earlier request can be inherited
        await self.app(scope, receive, send)


def authenticated_user_id(ctx) -> int:
    """The user id the BearerAuthApp attached to the request that carries this tool call. Fails closed."""
    from app.mcp.errors import McpAuthenticationError

    try:
        scope = ctx.request_context.request.scope
        user_id = scope.get(USER_ID_SCOPE_KEY)
    except (ValueError, AttributeError):
        user_id = None
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise McpAuthenticationError
    return user_id
