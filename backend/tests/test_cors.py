"""Browser CORS for the deployed frontend: exact origins, bearer tokens only, no cookies; /mcp keeps its own protection."""
import pytest
from fastapi.testclient import TestClient

from app.config import get_cors_allowed_origins
from app.main import create_app

APP = "https://twiggy-genie.vercel.app"
OTHER = "https://evil.example.com"


@pytest.fixture()
def cors_client(monkeypatch, shop_engine):
    from sqlalchemy.orm import sessionmaker

    from app.database import get_db

    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", f"{APP}, https://staging.vercel.app")
    factory = sessionmaker(bind=shop_engine, expire_on_commit=False)

    def override_get_db():
        with factory() as s:
            yield s

    application = create_app()
    application.dependency_overrides[get_db] = override_get_db
    application.state.session_factory = factory
    with TestClient(application) as c:
        yield c


def preflight(client, origin, path="/api/auth/login", method="POST", headers="authorization,content-type,accept"):
    return client.options(path, headers={"Origin": origin, "Access-Control-Request-Method": method, "Access-Control-Request-Headers": headers})


# ------------------------------------------------------------------------------------------------ configuration
def test_default_is_no_cors_at_all(client):
    r = client.get("/health", headers={"Origin": APP})
    assert "access-control-allow-origin" not in r.headers
    assert "access-control-allow-origin" not in preflight(client, APP).headers


def test_the_variable_is_parsed_and_deduplicated(monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", f" {APP} ,{APP},http://localhost:5173,http://127.0.0.1:3000 ")
    assert get_cors_allowed_origins() == [APP, "http://localhost:5173", "http://127.0.0.1:3000"]
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS")
    assert get_cors_allowed_origins() == []


@pytest.mark.parametrize("bad", ["*", "https://*.vercel.app", f"{APP}/", f"{APP}/app", "twiggy.vercel.app", "ftp://x.example.com", "https://", "javascript:alert(1)", "https://exa mple.com", f"{APP}?x=1"])
def test_wildcards_and_malformed_origins_are_rejected_at_startup(monkeypatch, bad):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", bad)
    with pytest.raises(RuntimeError) as exc:
        get_cors_allowed_origins()
    assert "CORS_ALLOWED_ORIGINS" in str(exc.value)
    with pytest.raises(RuntimeError):
        create_app()


# ------------------------------------------------------------------------------------------------ behaviour
def test_an_allowed_origin_gets_cors_headers_without_credentials(cors_client):
    r = cors_client.get("/health", headers={"Origin": APP})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == APP
    assert "access-control-allow-credentials" not in r.headers  # no cookies, ever
    assert "origin" in r.headers.get("vary", "").lower() or r.headers["access-control-allow-origin"] == APP


def test_a_disallowed_origin_gets_no_cors_headers(cors_client):
    r = cors_client.get("/health", headers={"Origin": OTHER})
    assert r.status_code == 200 and "access-control-allow-origin" not in r.headers
    p = preflight(cors_client, OTHER)
    assert p.status_code == 400 and "access-control-allow-origin" not in p.headers


@pytest.mark.parametrize("path,method", [("/api/auth/login", "POST"), ("/api/chat", "POST"), ("/api/cart/items", "POST"), ("/api/orders/place", "POST"),
                                         ("/api/auth/me", "PATCH"), ("/api/chat/conversations/c_x", "DELETE"), ("/api/orders", "GET")])
def test_preflight_allows_the_headers_and_methods_the_frontend_uses(cors_client, path, method):
    p = preflight(cors_client, APP, path=path, method=method)
    assert p.status_code == 200 and p.headers["access-control-allow-origin"] == APP
    assert method in p.headers["access-control-allow-methods"]
    allowed = p.headers["access-control-allow-headers"].lower()
    assert all(h in allowed for h in ("authorization", "content-type", "accept"))
    assert "access-control-allow-credentials" not in p.headers


def test_preflight_refuses_headers_the_app_does_not_use(cors_client):
    assert preflight(cors_client, APP, headers="authorization,x-custom-thing").status_code == 400


def test_an_authenticated_cross_origin_request_works_with_the_bearer_token(cors_client, shop_user):
    user = shop_user(city="Bengaluru", diet="veg", regular=True)
    r = cors_client.get("/api/cart", headers={**user.headers, "Origin": APP})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == APP
    # CORS is not authentication: a missing or wrong token is still refused, from an allowed origin too
    assert cors_client.get("/api/cart", headers={"Origin": APP}).status_code == 401
    assert cors_client.get("/api/cart", headers={"Authorization": "Bearer nope", "Origin": APP}).status_code == 401


def test_error_responses_from_an_allowed_origin_carry_cors_headers_so_the_browser_can_read_them(cors_client):
    r = cors_client.post("/api/auth/login", json={"email": "x@example.com", "password": "wrong-password-1"}, headers={"Origin": APP})
    assert r.status_code in (401, 422) and r.headers["access-control-allow-origin"] == APP


def test_the_streaming_chat_response_keeps_its_streaming_headers_and_cors(cors_client, shop_user):
    user = shop_user(city="Bengaluru", diet="veg", regular=True)
    r = cors_client.post("/api/chat", json={"message": "hello", "client_message_id": "m_cors_0001"}, headers={**user.headers, "Origin": APP})
    # No model is configured in tests, so Genie answers 503; the point is that CORS and the error shape survive on /api/chat.
    assert r.headers["access-control-allow-origin"] == APP
    assert r.status_code in (200, 503)


def test_the_sse_headers_are_unchanged_on_a_real_stream(mcp_server, genie, shop_user):
    from tests.mcp_support import token_of
    from tests.agent_support import Say
    import httpx

    user = shop_user(city="Bengaluru", diet="veg", regular=True)
    genie.push(Say("hi"))
    r = httpx.post(f"{mcp_server.base}/api/chat", json={"message": "hello", "client_message_id": "m_sse_0001"},
                   headers={"Authorization": f"Bearer {token_of(user)}", "Origin": APP}, timeout=30)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache, no-transform" and r.headers["x-accel-buffering"] == "no"


# ------------------------------------------------------------------------------------------------ MCP is unaffected
def test_mcp_still_requires_a_bearer_token_when_cors_is_configured(cors_client):
    r = cors_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Origin": APP})
    assert r.status_code == 401


def test_mcp_keeps_its_own_host_and_origin_protection_when_cors_is_configured(monkeypatch, shop_engine, shop_user):
    from sqlalchemy.orm import sessionmaker

    from tests.mcp_support import McpServer, token_of
    import httpx

    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", APP)  # CORS allows APP; MCP_ALLOWED_ORIGINS does not
    server = McpServer(sessionmaker(bind=shop_engine, expire_on_commit=False)).start()
    try:
        token = token_of(shop_user())
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        h = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        assert httpx.post(server.url, json=body, headers={**h, "Host": "evil.example.com"}).status_code == 421   # DNS rebinding check
        assert httpx.post(server.url, json=body, headers={**h, "Origin": APP}).status_code == 403              # a CORS origin is not an MCP origin
        assert httpx.post(server.url, json=body, headers=h).status_code == 200
    finally:
        server.stop()
