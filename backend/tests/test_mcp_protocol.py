"""Phase 5: the MCP endpoint over REAL HTTP with the OFFICIAL MCP client: protocol, schemas, transport and lifecycle."""
import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from app.config import get_mcp_allowed_hosts, get_mcp_allowed_origins
from app.mcp.tools import TOOL_NAMES
from tests.mcp_support import call, fail, ok, run_client, token_of

REQUIRED_TOOLS = [
    "search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order",
]
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}}}


def headers(token, **extra):
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", **extra}


@pytest.fixture()
def token(mcp_server):
    return mcp_server.eval_token()


# ------------------------------------------------------------------------------------------------ protocol
def test_initialize_negotiates_a_protocol_version_and_names_the_server(mcp_server, token):
    init = run_client(mcp_server, token, lambda s: s.initialize())
    assert init.serverInfo.name == "Twiggy Genie"
    assert init.protocolVersion >= "2025-03-26"  # Streamable HTTP exists from this revision on
    assert init.capabilities.tools is not None
    assert "never place an order without the user's own explicit approval" in init.instructions.lower()


def test_older_client_protocol_versions_are_still_negotiated(mcp_server, token):
    body = {**INIT, "params": {**INIT["params"], "protocolVersion": "2024-11-05"}}
    reply = httpx.post(mcp_server.url, headers=headers(token), json=body).json()
    assert reply["result"]["protocolVersion"] == "2024-11-05"


def test_exactly_the_eight_required_tools_in_order(mcp_server, token):
    tools = run_client(mcp_server, token, lambda s: s.list_tools()).tools
    assert [t.name for t in tools] == REQUIRED_TOOLS == list(TOOL_NAMES)
    assert len({t.name for t in tools}) == 8


def test_every_tool_has_valid_input_and_output_json_schemas(mcp_server, token):
    for tool in run_client(mcp_server, token, lambda s: s.list_tools()).tools:
        Draft202012Validator.check_schema(tool.inputSchema)
        assert tool.inputSchema["type"] == "object"
        assert tool.outputSchema is not None, f"{tool.name} has no structured output schema"
        Draft202012Validator.check_schema(tool.outputSchema)
        assert len(tool.description) > 80 and tool.annotations is not None


def test_tool_schemas_never_take_identity_money_or_approval_arguments(mcp_server, token):
    forbidden = {"user_id", "user", "email", "token", "total", "price", "unit_price", "amount", "approved", "approval", "confirm",
                 "confirmed", "status", "force", "override", "skip_confirmation", "address", "delivery_address"}
    tools = {t.name: t for t in run_client(mcp_server, token, lambda s: s.list_tools()).tools}
    for name, tool in tools.items():
        assert not forbidden & set(tool.inputSchema.get("properties", {})), name
    assert set(tools["place_order"].inputSchema["properties"]) == {"confirmation_id"}
    assert tools["place_order"].inputSchema["required"] == ["confirmation_id"]
    assert tools["preview_order"].inputSchema.get("properties", {}) == {} and tools["view_cart"].inputSchema.get("properties", {}) == {}
    assert tools["add_to_cart"].inputSchema["required"] == ["dish_id"]
    assert tools["get_menu"].inputSchema["required"] == ["restaurant_id"]
    assert tools["track_order"].inputSchema["required"] == ["order_id"] == tools["cancel_order"].inputSchema["required"]


def test_annotations_describe_each_tool_accurately(mcp_server, token):
    expected = {  # readOnly, destructive, idempotent
        "search_restaurants": (True, False, True), "get_menu": (True, False, True), "view_cart": (True, False, True),
        "track_order": (True, False, True),
        "add_to_cart": (False, False, False),      # accumulates: NOT idempotent
        "preview_order": (False, False, False),    # persists a confirmation: NOT read-only
        "place_order": (False, True, False),
        "cancel_order": (False, True, True),
    }
    for tool in run_client(mcp_server, token, lambda s: s.list_tools()).tools:
        a = tool.annotations
        assert (a.readOnlyHint, a.destructiveHint, a.idempotentHint) == expected[tool.name], tool.name
        assert a.openWorldHint is False


def test_a_successful_call_has_text_and_structured_content_that_match(mcp_server, token):
    result = call(mcp_server, token, "view_cart")
    data = ok(result)
    assert json.loads(result.content[0].text) == data
    assert data["items"] == [] and data["total"] == "0.00"


# ------------------------------------------------------------------------------------------------ errors
def test_business_errors_are_is_error_results_with_code_message_details(mcp_server, token):
    error = fail(call(mcp_server, token, "place_order", confirmation_id="not-a-confirmation"))
    assert error["code"] == "INVALID_CONFIRMATION" and error["details"] == {}
    assert fail(call(mcp_server, token, "track_order", order_id=424242))["code"] == "ORDER_NOT_FOUND"
    assert fail(call(mcp_server, token, "get_menu", restaurant_id="R9999"))["code"] == "RESTAURANT_NOT_FOUND"


def test_invalid_arguments_are_structured_and_never_echo_the_input(mcp_server, token):
    secret = "super-secret-value-9876"
    for arguments in ({"dish_id": "D0001", "quantity": secret}, {"dish_id": "D0001", "quantity": 1.5}, {"dish_id": "D0001", "quantity": True},
                      {"dish_id": 123}, {}):
        result = call(mcp_server, token, "add_to_cart", **arguments)
        error = fail(result)
        assert error["code"] == "INVALID_ARGUMENTS", arguments
        assert secret not in json.dumps(result.model_dump())
        assert all(set(e) == {"loc", "msg", "type"} for e in error["details"]["errors"])
    assert fail(call(mcp_server, token, "add_to_cart", dish_id="D0001", quantity=0))["code"] == "INVALID_QUANTITY"  # service rule
    assert fail(call(mcp_server, token, "track_order", order_id="abc"))["code"] == "INVALID_ARGUMENTS"
    assert fail(call(mcp_server, token, "track_order", order_id=0))["code"] == "INVALID_ARGUMENTS"
    assert fail(call(mcp_server, token, "search_restaurants", max_eta_minutes="fast"))["code"] == "INVALID_ARGUMENTS"
    assert fail(call(mcp_server, token, "search_restaurants", sort="nonsense"))["code"] == "INVALID_FILTER"  # service rule


def test_an_unknown_tool_is_an_error_not_a_call_into_the_application(mcp_server, token):
    for name in ("delete_everything", "__import__", "../../etc/passwd", "place_order ", "PLACE_ORDER"):
        assert fail(call(mcp_server, token, name))["code"] == "UNKNOWN_TOOL"


def test_unexpected_exceptions_become_a_generic_internal_error(mcp_server, token, monkeypatch):
    from app.services import cart_service

    def boom(*a, **k):
        raise RuntimeError("postgresql://user:hunter2@db.internal/secret SELECT * FROM users")

    monkeypatch.setattr(cart_service, "get_cart", boom)
    result = call(mcp_server, token, "view_cart")
    error = fail(result)
    assert error == {"code": "INTERNAL_ERROR", "message": "An internal error occurred. Try again later.", "details": {}}
    assert "hunter2" not in json.dumps(result.model_dump()) and "SELECT" not in json.dumps(result.model_dump())


# ------------------------------------------------------------------------------------------------ transport
def test_mcp_is_served_at_exactly_slash_mcp_without_redirects(mcp_server, token):
    client = httpx.Client(follow_redirects=False)
    reply = client.post(mcp_server.url, headers=headers(token), json=INIT)
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("application/json")
    for path in ("/mcp/mcp", "/sse", "/messages/", "/mcp/sse", "/mcp.json"):  # no accidental duplicates or legacy transports
        assert client.post(mcp_server.base + path, headers=headers(token), json=INIT).status_code == 404, path
    trailing = client.post(mcp_server.base + "/mcp/", headers=headers(token), json=INIT)
    assert trailing.status_code == 307 and trailing.headers["location"].endswith("/mcp")  # Starlette's slash redirect, no MCP content
    assert client.post(mcp_server.base + "/mcp/", json=INIT).content == b""  # nothing served without credentials either


def test_only_post_is_served_and_it_is_checked_after_authentication(mcp_server, token):
    for method in ("GET", "DELETE", "PUT", "PATCH"):
        reply = httpx.request(method, mcp_server.url, headers=headers(token), timeout=5)
        assert reply.status_code == 405 and reply.headers["allow"] == "POST", method  # no held-open SSE stream (see PostOnlyApp)
        assert httpx.request(method, mcp_server.url, timeout=5).status_code == 401, method  # unauthenticated: nothing is revealed


def test_malformed_requests_get_protocol_level_errors_not_server_errors(mcp_server, token):
    bad_json = httpx.post(mcp_server.url, headers=headers(token), content=b"{not json")
    assert bad_json.status_code == 400 and bad_json.json()["error"]["code"] == -32700
    wrong_type = httpx.post(mcp_server.url, headers={**headers(token), "Content-Type": "text/plain"}, content=b"x")
    assert wrong_type.status_code == 400
    no_accept = httpx.post(mcp_server.url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json=INIT)
    assert no_accept.status_code == 406
    unknown = httpx.post(mcp_server.url, headers=headers(token), json={"jsonrpc": "2.0", "id": 4, "method": "nope/nope"})
    assert unknown.status_code == 200 and unknown.json()["error"]["code"] == -32602
    assert httpx.post(mcp_server.url, headers=headers(token), content=b"x" * (5 * 1024 * 1024)).status_code == 413


def test_dns_rebinding_protection_stays_on(mcp_server, token):
    assert httpx.post(mcp_server.url, headers={**headers(token), "Host": "evil.example"}, json=INIT).status_code == 421
    assert httpx.post(mcp_server.url, headers={**headers(token), "Origin": "https://evil.example"}, json=INIT).status_code == 403
    assert httpx.post(mcp_server.url, headers={**headers(token), "Origin": "http://localhost:3000"}, json=INIT).status_code == 200


def test_a_configured_public_host_is_accepted_and_others_still_are_not(monkeypatch, shop_engine):
    from sqlalchemy.orm import sessionmaker

    from tests.mcp_support import McpServer

    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "mcp.example.test")
    monkeypatch.setenv("MCP_ALLOWED_ORIGINS", "https://app.example.test")
    server = McpServer(sessionmaker(bind=shop_engine, expire_on_commit=False)).start()
    try:
        tok = server.eval_token()
        assert httpx.post(server.url, headers={**headers(tok), "Host": "mcp.example.test"}, json=INIT).status_code == 200
        assert httpx.post(server.url, headers={**headers(tok), "Origin": "https://app.example.test"}, json=INIT).status_code == 200
        assert httpx.post(server.url, headers={**headers(tok), "Host": "other.example.test"}, json=INIT).status_code == 421
        assert httpx.post(server.url, headers={**headers(tok), "Origin": "https://other.example.test"}, json=INIT).status_code == 403
    finally:
        server.stop()


@pytest.mark.parametrize("name,value", [
    ("MCP_ALLOWED_HOSTS", "*"), ("MCP_ALLOWED_HOSTS", "*.example.com"), ("MCP_ALLOWED_HOSTS", "https://example.com"),
    ("MCP_ALLOWED_HOSTS", "example.com/path"), ("MCP_ALLOWED_ORIGINS", "*"), ("MCP_ALLOWED_ORIGINS", "example.com"),
    ("MCP_ALLOWED_ORIGINS", "https://*.example.com"),
])
def test_wildcard_and_malformed_allow_lists_are_refused(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        get_mcp_allowed_hosts() if name == "MCP_ALLOWED_HOSTS" else get_mcp_allowed_origins()


def test_loopback_is_always_allowed_and_extras_are_appended(monkeypatch):
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", " a.example.com , b.example.com:8443 ")
    hosts = get_mcp_allowed_hosts()
    assert {"127.0.0.1:*", "localhost:*", "[::1]:*", "a.example.com", "b.example.com:8443"} <= set(hosts)


# ------------------------------------------------------------------------------------------------ lifecycle
def test_existing_rest_routes_and_health_are_unchanged(mcp_server, token):
    assert httpx.get(mcp_server.base + "/health").json() == {"status": "ok"}
    assert httpx.get(mcp_server.base + "/api/restaurants").status_code == 401
    assert httpx.get(mcp_server.base + "/api/restaurants", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert httpx.post(mcp_server.base + "/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 100}).json().keys() == {"token"}


def test_the_endpoint_is_503_outside_the_application_lifespan_and_can_restart(shop_engine):
    from sqlalchemy.orm import sessionmaker

    from app.main import create_app

    app = create_app()
    app.state.session_factory = sessionmaker(bind=shop_engine, expire_on_commit=False)
    assert TestClient(app).post("/mcp", json=INIT).status_code == 503  # before startup
    for _ in range(2):  # the SDK's session manager can only run once: a fresh one must be built per lifespan
        with TestClient(app, base_url="http://127.0.0.1") as client:
            assert client.post("/mcp", json=INIT).status_code == 401  # up, and demanding credentials
        assert TestClient(app).post("/mcp", json=INIT).status_code == 503  # after shutdown


def test_startup_runs_one_simulator_and_one_mcp_session_manager(monkeypatch, shop_engine):
    from sqlalchemy.orm import sessionmaker

    import app.main as main

    started = []

    async def fake_simulator(factory, stop):
        started.append(factory)
        await stop.wait()

    monkeypatch.setenv("SIMULATOR_ENABLED", "true")
    monkeypatch.setattr(main, "run_simulator", fake_simulator)
    app = main.create_app()
    app.state.session_factory = sessionmaker(bind=shop_engine, expire_on_commit=False)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/mcp", json=INIT).status_code == 401
        assert len(started) == 1
    assert len(started) == 1


def test_server_threads_do_not_outlive_shutdown(shop_engine):
    from sqlalchemy.orm import sessionmaker

    from tests.mcp_support import McpServer

    before = {t.name for t in threading.enumerate()}
    server = McpServer(sessionmaker(bind=shop_engine, expire_on_commit=False)).start()
    call(server, server.eval_token(), "view_cart")
    server.stop()
    assert "mcp-test-server" not in {t.name for t in threading.enumerate()} - before


def test_the_connection_closes_gracefully_and_the_server_keeps_serving(mcp_server, token):
    for _ in range(3):  # connect, use, disconnect; repeatedly
        assert run_client(mcp_server, token, lambda s: s.list_tools()) is not None
    assert ok(call(mcp_server, token, "view_cart"))["items"] == []


def test_token_helper_reads_the_bearer_token(shop_user):
    assert token_of(shop_user()).count(".") == 2
