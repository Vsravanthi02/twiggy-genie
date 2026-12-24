"""Minimal runnable client for the Twiggy Genie MCP server, using the official `mcp` SDK (pinned: mcp==1.30.0).

It lists the tools, searches restaurants and shows the cart. It never places an order, so it is safe to run against any server.

    MCP_TOKEN=<token> python scripts/mcp_client_example.py            # PowerShell: $env:MCP_TOKEN="<token>"
    MCP_URL=https://your-host/mcp MCP_TOKEN=<token> python scripts/mcp_client_example.py

MCP_TOKEN comes from POST /api/eval/token (evaluation user) or POST /api/auth/login. It is read from the environment, never printed.
"""
import asyncio
import json
import os
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

URL = os.environ.get("MCP_URL", "http://127.0.0.1:8000/mcp")
TOKEN = os.environ.get("MCP_TOKEN", "")


async def main() -> int:
    if not TOKEN:
        print("Set MCP_TOKEN (see the docstring).")
        return 2
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=httpx.Timeout(30.0, read=120.0)) as http:
        async with streamable_http_client(URL, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                print(f"Connected to {init.serverInfo.name} (protocol {init.protocolVersion})")
                tools = (await session.list_tools()).tools
                print("Tools:", ", ".join(t.name for t in tools))

                found = await session.call_tool("search_restaurants", {"limit": 3})
                if found.isError:  # business failures arrive as isError=true with {code, message, details}
                    print("search failed:", json.dumps(found.structuredContent))
                    return 1
                for r in found.structuredContent["results"]:
                    print(f"  {r['restaurant_id']} {r['name']} ({r['cuisine']}, {r['eligible_dish_count']} eligible dishes)")

                cart = await session.call_tool("view_cart", {})
                print("Cart total:", cart.structuredContent["total"], "INR,", cart.structuredContent["item_count"], "item(s)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
