"""FastAPI application entry point: app creation, router registration, error handling, the order simulator and /mcp.

/mcp is the remote MCP server (Streamable HTTP, Bearer-authenticated), mounted as one exact route. CORS is off unless
CORS_ALLOWED_ORIGINS lists exact browser origins (Phase 10.1B); /mcp has its own Host/Origin protection.
"""
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.agent.errors import AgentError
from app.agent.runtime import GenieRuntime
from app.api import auth as auth_api
from app.api import chat as chat_api
from app.api import cart as cart_api
from app.api import eval as eval_api
from app.api import orders as orders_api
from app.api import restaurants as restaurants_api
from app.config import get_cors_allowed_origins, get_simulator_enabled, validate_auth_config
from app.database import get_session_factory
from app.mcp.server import McpGateway
from app.services.errors import CommerceError, http_status_for
from app.services.user_service import DuplicateEmailError, ProfileValidationError
from app.simulator.order_simulator import run_simulator


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_auth_config()  # refuse to start with a missing or weak JWT secret
    stop = asyncio.Event()
    task = None
    try:
        async with app.state.mcp.lifespan():  # the MCP session manager runs for exactly as long as the app does
            if get_simulator_enabled():  # SIMULATOR_ENABLED=false turns the background worker off (tests do this)
                factory = getattr(app.state, 'session_factory', None) or get_session_factory()
                task = asyncio.create_task(run_simulator(factory, stop))
            yield
    finally:
        await app.state.genie.shutdown()  # let any running Genie turn (possibly mid-checkout) finish before the rest shuts down
        stop.set()  # clean shutdown: the loop wakes immediately and finishes its current tick
        if task is not None:
            await task


def create_app() -> FastAPI:
    app = FastAPI(title="Twiggy Genie API", lifespan=lifespan)
    cors_origins = get_cors_allowed_origins()
    if cors_origins:  # none configured (local dev, tests): no CORS headers at all, the browser stays same-origin
        # Bearer tokens travel in the Authorization header, never in cookies, so credentials stay OFF. Exact origins only.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Accept"],
            max_age=600,
        )
    # Tests (and any embedding code) may set app.state.session_factory; otherwise the default engine is used. Read at call time.
    app.state.mcp = McpGateway(lambda: getattr(app.state, 'session_factory', None) or get_session_factory())
    app.add_route("/mcp", app.state.mcp)  # exactly /mcp: no mount prefix, so no /mcp/mcp and no redirect; all methods reach the auth check
    # Genie (Phase 6). Missing or invalid Gemini configuration only disables chat; every other route and /mcp work without it.
    app.state.genie = GenieRuntime.from_environment(app, lambda: getattr(app.state, 'session_factory', None) or get_session_factory())
    app.include_router(auth_api.router)
    app.include_router(chat_api.router)
    app.include_router(eval_api.router)
    app.include_router(restaurants_api.router)
    app.include_router(cart_api.router)
    app.include_router(orders_api.router)

    @app.get("/health", tags=["meta"])
    def health() -> dict:
        return {"status": "ok"}

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default body echoes the submitted value ("input"), which would send a rejected
        # password straight back to the client. Return only where and why.
        detail = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(ProfileValidationError)
    async def profile_error(_: Request, exc: ProfileValidationError) -> JSONResponse:
        detail = [{"loc": ["body", exc.field], "msg": exc.message, "type": "value_error"}]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(DuplicateEmailError)
    async def duplicate_email(_: Request, __: DuplicateEmailError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "An account with this email already exists."})

    @app.exception_handler(AgentError)
    async def agent_error(_: Request, exc: AgentError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"detail": exc.as_dict()})

    @app.exception_handler(CommerceError)
    async def commerce_error(_: Request, exc: CommerceError) -> JSONResponse:
        return JSONResponse(status_code=http_status_for(exc.code), content={"detail": exc.as_dict()})

    return app


app = create_app()
