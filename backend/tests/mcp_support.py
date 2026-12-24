"""Helpers for the MCP tests: a REAL uvicorn server (own thread, loopback, ephemeral port) and the OFFICIAL MCP client.

Every call opens a fresh connection (initialize + tool call), which matches how a stateless server is used and means no
client-side state can hide a server-side leak. The server runs the real application (create_app) against an isolated
database passed in as a session factory; nothing here can reach Neon.
"""
import asyncio
import threading
import time
from datetime import timedelta

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.auth.tokens import create_access_token


class McpServer:
    def __init__(self, session_factory):
        from app.database import get_db
        from app.main import create_app

        self.factory = session_factory
        self.app = create_app()
        self.app.state.session_factory = session_factory

        def override_get_db():
            with session_factory() as s:
                yield s

        self.app.dependency_overrides[get_db] = override_get_db
        self._server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=0, log_level="warning"))
        self._thread = threading.Thread(target=self._server.run, daemon=True, name="mcp-test-server")
        self.port = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.base}/mcp"

    def start(self) -> "McpServer":
        self._thread.start()
        deadline = time.monotonic() + 30
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the test MCP server failed to start")
            time.sleep(0.02)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]
        return self

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=30)
        assert not self._thread.is_alive(), "the test MCP server did not shut down"

    def eval_token(self, **profile) -> str:
        body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
        response = httpx.post(f"{self.base}/api/eval/token", json=body)
        assert response.status_code == 200, response.text
        return response.json()["token"]


def token_of(shop_user_obj) -> str:
    return shop_user_obj.headers["Authorization"].split(" ", 1)[1]


def token_for(user_id: int, minutes: int = 30) -> str:
    return create_access_token(user_id, timedelta(minutes=minutes))


def run_client(server: McpServer, token: str, fn):
    """Open one official-SDK session with this Bearer token, run `await fn(session)`, close cleanly."""

    async def main():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx.Timeout(30.0, read=120.0)) as http:
            async with streamable_http_client(server.url, http_client=http) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await fn(session)

    return asyncio.run(main())


def call(server: McpServer, token: str, tool: str, **arguments):
    return run_client(server, token, lambda session: session.call_tool(tool, arguments))


def ok(result) -> dict:
    """Assert a successful tool call and return its structured content."""
    assert not result.isError, result.content
    assert result.structuredContent is not None
    return result.structuredContent


def fail(result) -> dict:
    """Assert a business/validation failure; return its {code, message, details}. The text block must carry the same JSON."""
    import json

    assert result.isError, result.structuredContent
    error = result.structuredContent
    assert set(error) == {"code", "message", "details"}
    assert json.loads(result.content[0].text) == error
    return error
