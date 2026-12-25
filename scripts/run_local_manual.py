"""Run the REAL Twiggy Genie backend (real Gemini model from your ignored .env) on a local, isolated, seeded SQLite database, for manual testing.

Storage modes:
  * persistent (DEFAULT): .local/manual/twiggy_manual.db at the repo root (the .local/ folder is gitignored). Accounts, password hashes,
    profiles, carts and orders survive restarts, so you register once. Startup only runs `alembic upgrade head` and an upsert-only seed
    (it never deletes rows), so existing data is never reset. To start fresh, stop the server and delete that file yourself.
  * temp (--db temp): a throwaway file that is deleted when you stop the server.
Conversations stay in server memory by design, so chat history is lost on restart in both modes.

Safety:
  * DATABASE_URL is forced to a local SQLite file BEFORE the app is imported (config.py never overrides variables that are already set),
    so Neon, Archiva and the PostgreSQL test database are unreachable from this process. The script refuses to start otherwise.
  * Only GEMINI_API_KEY / GEMINI_MODEL / JWT settings are read from .env (by the app itself); nothing is printed.
  * Free-tier limits stay on (requests/minute, tokens/minute); the daily request budget is capped lower for manual sessions (--daily-budget).
  * The /__e2e test-control endpoints live only in backend/tests/e2e_server.py; this script never imports it.
Passwords are stored only as Argon2id hashes and the JWT secret comes from your .env, exactly as in the real app.

Run from the repo root:  .venv\\Scripts\\python scripts\\run_local_manual.py --port 8000
"""
import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8000)
parser.add_argument("--db", choices=("persistent", "temp"), default="persistent", help="persistent (default): keep data in .local/manual/; temp: delete on exit")
parser.add_argument("--data-dir", type=Path, default=None, help="folder for the persistent database (default: .local/manual at the repo root)")
parser.add_argument("--daily-budget", type=int, default=40, help="max Gemini requests this process will make per day (default 40)")
args = parser.parse_args()

if args.db == "persistent":
    workdir = (args.data_dir or ROOT / ".local" / "manual").resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    db_file = workdir / "twiggy_manual.db"
else:
    workdir = Path(tempfile.mkdtemp(prefix="twiggy_manual_"))
    db_file = workdir / "manual.db"
db_url = f"sqlite:///{db_file.as_posix()}"
os.environ["DATABASE_URL"] = db_url  # must happen before anything imports app.config
os.environ["GENIE_DAILY_REQUEST_BUDGET"] = str(args.daily_budget)
os.environ["SIMULATOR_ENABLED"] = "true"

import uvicorn  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

if not (db_url.startswith("sqlite:///") and db_file.parent == workdir):
    raise SystemExit("Refusing to start: the database is not the local SQLite file.")

from app.config import get_genie_settings  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.seed import load_dataset, seed  # noqa: E402

cfg = Config(str(BACKEND / "alembic.ini"))
command.upgrade(cfg, "head")
engine = create_engine(db_url)


@event.listens_for(engine, "connect")
def _fk_on(dbapi_conn, _):  # noqa: ANN001
    dbapi_conn.execute("PRAGMA foreign_keys=ON")


seed(engine, *load_dataset())
factory = sessionmaker(bind=engine, expire_on_commit=False)

app = create_app()
app.state.session_factory = factory


def override_get_db():
    with factory() as s:
        yield s


app.dependency_overrides[get_db] = override_get_db

g = get_genie_settings()
where = f"{db_file} (kept between restarts)" if args.db == "persistent" else f"{db_file} (deleted on exit)"
print(f"Isolated SQLite database: {where}; Neon/Archiva/PostgreSQL are not used.")
print(f"Genie enabled={g.enabled} key_present={g.api_key_present} model={g.model} daily_budget={g.daily_request_budget}")
print(f"API on http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
try:
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
finally:
    engine.dispose()
    if args.db == "temp":
        shutil.rmtree(workdir, ignore_errors=True)
