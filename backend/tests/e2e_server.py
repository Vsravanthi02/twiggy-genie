"""TEST-ONLY backend for the Playwright end-to-end tests. It is never imported by the application and is not a production entry point.

It runs the REAL application (create_app: real auth, cart, checkout, confirmation gate, SSE API, /mcp, order simulator code) on a
throwaway SQLite database seeded with the real dataset, and replaces ONLY the language model with the scripted fake used by the backend
tests. Nothing here can reach Neon or Gemini: the database URL is forced to a temp SQLite file and GEMINI_API_KEY is forced empty.

Test-only control endpoints (under /__e2e, present only in this process):
  POST /__e2e/script   {"steps": [...]}  queue scripted model replies. A step is {"say": "text"},
                       {"calls": [{"name": "...", "args": {...}}], "text": ""}, or {"error": "quota" | "unavailable"}.
  POST /__e2e/clear                      drop unused scripted replies (called before every journey).
  POST /__e2e/tick                       advance every order by exactly one simulator step (deterministic order tracking).
  POST /__e2e/reset-limits               nothing to reset (limits are generous); kept so tests can state intent.

Run:  python -m tests.e2e_server --port 8765
"""
import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# Importing conftest sets the safe, fake test environment (SQLite URL, fake JWT secret, empty Gemini key) BEFORE the app is imported.
from tests import conftest  # noqa: E402,F401  (imported for its environment side effects)

os.environ["GEMINI_API_KEY"] = ""
os.environ["SIMULATOR_ENABLED"] = "false"  # orders advance only through /__e2e/tick, so tests are deterministic

import uvicorn  # noqa: E402
from fastapi import APIRouter  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.agent.errors import ProviderUnavailable, QuotaExhausted  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.seed import load_dataset, seed  # noqa: E402
from app.simulator.order_simulator import process_tick  # noqa: E402
from tests.agent_support import Calls, FakeLlm, Say  # noqa: E402


class Step(BaseModel):
    say: str | None = None
    calls: list[dict] | None = None
    text: str = ""
    error: str | None = None


class Script(BaseModel):
    steps: list[Step]


def build() -> tuple:
    folder = Path(tempfile.mkdtemp(prefix="twiggy_e2e_"))
    url = f"sqlite:///{(folder / 'e2e.db').as_posix()}"
    conftest.assert_safe_url(url)
    conftest.migrate(url)
    engine = conftest.make_test_engine(url)
    seed(engine, *load_dataset())
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    app = create_app()
    app.state.session_factory = factory

    def override_get_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    fake = FakeLlm(model="scripted-e2e-model")
    app.state.genie.set_llm(fake)

    router = APIRouter(prefix="/__e2e")

    @router.post("/script")
    def script(body: Script) -> dict:
        for s in body.steps:
            if s.error == "quota":
                fake.push(QuotaExhausted())
            elif s.error == "unavailable":
                fake.push(ProviderUnavailable())
            elif s.calls is not None:
                fake.push(Calls([(c["name"], c.get("args", {})) for c in s.calls], s.text))
            else:
                fake.push(Say(s.say or ""))
        return {"queued": len(fake.script)}

    @router.post("/clear")
    def clear() -> dict:
        """Drop any unused scripted replies so one journey can never consume another journey's script."""
        dropped = len(fake.script)
        fake.script.clear()
        return {"dropped": dropped}

    @router.post("/tick")
    def tick(frm: str = "PLACED") -> dict:
        """Advance orders that are currently in status `frm` by exactly one step (the others are held back), so tests are deterministic."""
        steps = {k: (0.0 if k == frm else 1e9) for k in ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY")}
        return {"moved": process_tick(factory, step_seconds=steps)}

    @router.post("/restart")
    def restart() -> dict:
        """Simulate a backend restart: forget every in-memory conversation and event log. The database (the real
        source of truth) is untouched, exactly as after a real process restart."""
        app.state.genie.store.drop_cache()
        return {"cache": "dropped"}

    @router.get("/pending")
    def pending() -> dict:
        return {"unused_steps": len(fake.script), "model_requests": len(fake.requests)}

    app.include_router(router)
    return app, folder


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    application, workdir = build()
    try:
        uvicorn.run(application, host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
