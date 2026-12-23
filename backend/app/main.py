"""FastAPI application entry point: app creation, router registration and error handling.

The /mcp mount is not implemented yet. No CORS middleware is configured (none existed); it will be added
with an explicit frontend origin when the frontend phase needs it.
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api import auth as auth_api
from app.api import eval as eval_api
from app.config import validate_auth_config
from app.services.user_service import DuplicateEmailError, ProfileValidationError


@asynccontextmanager
async def lifespan(_: FastAPI):
    validate_auth_config()  # refuse to start with a missing or weak JWT secret
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Twiggy Genie API", lifespan=lifespan)
    app.include_router(auth_api.router)
    app.include_router(eval_api.router)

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

    return app


app = create_app()
