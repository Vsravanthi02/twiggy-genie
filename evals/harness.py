"""A disposable, isolated copy of the REAL application for evaluations.

* The database is a throwaway SQLite file in a fresh temp folder, migrated with the real Alembic migrations and seeded with the official
  dataset. DATABASE_URL is forced to it BEFORE the app is imported (config never overrides variables that are already set), and the server
  refuses to start otherwise: Neon, Archiva, the persistent manual database and the PostgreSQL test database are unreachable.
* The JWT signing secret is a random per-run value: the real secret in .env is never used to sign evaluation tokens.
* scripted mode: GEMINI_API_KEY is forced empty and a scripted model is injected; real mode: the key is read from .env by the application
  only (never printed), and the app's own free-tier limiter is capped by the run-level request budget.
* The simulator is off: orders do not advance unless a case asks the application to.
Users are created through the public POST /api/eval/token endpoint; everything else goes through the same HTTP interfaces a client uses.
The temp folder is deleted on exit.
"""
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"


class Recorder:
    """Evidence collected inside the evaluation process only (nothing in the application changes): the structured result of every tool the agent
    executed, and how long the application's own free-tier limiter made requests wait."""

    def __init__(self):
        self.tool_results: list[dict] = []
        self.limiter_wait_ms = 0.0

    def mark(self) -> tuple[int, float]:
        return len(self.tool_results), self.limiter_wait_ms

    def since(self, mark: tuple[int, float]) -> tuple[list[dict], float]:
        return self.tool_results[mark[0]:], self.limiter_wait_ms - mark[1]


MAX_RECORDED_CHARS = 24000


class EvalServer:
    def __init__(self, mode: str, request_budget: int | None = None):
        if mode not in ("scripted", "real", "mcp"):
            raise ValueError(mode)
        self.mode, self.request_budget = mode, request_budget
        self.workdir: Path | None = None
        self.db_url = ""
        self.engine = None
        self.factory = None
        self.app = None
        self.fake = None
        self.recorder = Recorder()
        self._server = None
        self._thread: threading.Thread | None = None
        self.port = 0

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "EvalServer":
        self.workdir = Path(tempfile.mkdtemp(prefix="twiggy_eval_"))
        db_file = self.workdir / "eval.db"
        self.db_url = f"sqlite:///{db_file.as_posix()}"
        os.environ["DATABASE_URL"] = self.db_url
        os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(48)
        os.environ["SIMULATOR_ENABLED"] = "false"
        os.environ["GENIE_ENABLED"] = "true"
        if self.mode == "real":
            os.environ["GENIE_DAILY_REQUEST_BUDGET"] = str(self.request_budget if self.request_budget is not None else 30)
        else:
            os.environ["GEMINI_API_KEY"] = ""  # shadows .env: a scripted or MCP run can never reach Gemini
            os.environ["GEMINI_MODEL"] = ""
            os.environ["GENIE_REQUESTS_PER_MINUTE"] = "1000"
            os.environ["GENIE_DAILY_REQUEST_BUDGET"] = "100000"
        if str(BACKEND) not in sys.path:
            sys.path.insert(0, str(BACKEND))
        if not (self.db_url.startswith("sqlite:///") and self.workdir.name in self.db_url):
            raise SystemExit("Refusing to start: the evaluation database is not the disposable SQLite file.")

        import uvicorn
        from alembic import command
        from alembic.config import Config
        from sqlalchemy import create_engine, event
        from sqlalchemy.orm import sessionmaker

        from app.database import get_db
        from app.main import create_app
        from app.services.seed import load_dataset, seed

        command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")
        self.engine = create_engine(self.db_url)

        @event.listens_for(self.engine, "connect")
        def _fk_on(dbapi_conn, _):  # noqa: ANN001
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

        seed(self.engine, *load_dataset())
        self.factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.app = create_app()
        self.app.state.session_factory = self.factory

        def override_get_db():
            with self.factory() as s:
                yield s

        self.app.dependency_overrides[get_db] = override_get_db
        if self.mode == "scripted":
            from tests.agent_support import FakeLlm

            self.fake = FakeLlm(model="scripted-eval-model")
            self.app.state.genie.set_llm(self.fake)
        self._install_recorder()
        self._server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=0, log_level="warning"))
        self._thread = threading.Thread(target=self._server.run, daemon=True, name="eval-server")
        self._thread.start()
        deadline = time.monotonic() + 60
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the evaluation server failed to start")
            time.sleep(0.05)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]
        return self

    def _install_recorder(self) -> None:
        """Wrap (in this process only) the one function every tool call goes through, and the limiter's wait, to record what actually happened."""
        import json as _json
        import time as _time

        from app.agent import tool_executor as te

        recorder = self.recorder
        original = te.ToolExecutor._run

        async def recording_run(executor, spec, args):
            ok, payload, uncertain = await original(executor, spec, args)
            text = _json.dumps(payload, default=str)
            recorder.tool_results.append({"name": spec.name, "arguments": args, "ok": ok, "uncertain": uncertain,
                                          "result": payload if len(text) <= MAX_RECORDED_CHARS else {"_truncated": True, "preview": text[:MAX_RECORDED_CHARS]}})
            return ok, payload, uncertain

        original_call = te.McpConnection.call

        async def recording_call(conn, name, arguments):
            is_error, data = await original_call(conn, name, arguments)
            if name == "place_order":  # the approved placement does not go through ToolExecutor._run; record it here so no executed tool is missing
                recorder.tool_results.append({"name": name, "arguments": {"confirmation_id": "[redacted]"}, "ok": not is_error, "uncertain": False, "result": data})
            return is_error, data

        te.ToolExecutor._run = recording_run
        te.McpConnection.call = recording_call

        def restore():
            te.ToolExecutor._run = original
            te.McpConnection.call = original_call

        self._restore = restore
        limiter = self.app.state.genie.limiter
        if limiter is not None:
            real_acquire = limiter.acquire

            async def timed_acquire():
                started = _time.monotonic()
                try:
                    return await real_acquire()
                finally:
                    recorder.limiter_wait_ms += (_time.monotonic() - started) * 1000

            limiter.acquire = timed_acquire

    def genie_available(self) -> bool:
        s = self.app.state.genie
        return bool(s.available)

    def stop(self) -> None:
        if getattr(self, "_restore", None):
            self._restore()
        if self._server is not None:
            self._server.should_exit = True
            if self._thread:
                self._thread.join(timeout=30)
        if self.engine is not None:
            self.engine.dispose()
        if self.workdir is not None:
            shutil.rmtree(self.workdir, ignore_errors=True)

    def __enter__(self) -> "EvalServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
