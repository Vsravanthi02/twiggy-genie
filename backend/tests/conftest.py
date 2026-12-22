"""Shared test fixtures.

Safety: tests only ever use throwaway SQLite files. DATABASE_URL is forced to SQLite *before*
the app is imported, so the real Neon database in .env can never be reached from the tests.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATABASE_URL"] = f"sqlite:///{Path(tempfile.gettempdir(), 'twiggy_test_bootstrap.db').as_posix()}"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]


def migrate(db_url: str) -> None:
    """Run the real Alembic migrations against db_url."""
    os.environ["DATABASE_URL"] = db_url
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")


@pytest.fixture()
def engine(tmp_path):
    url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    migrate(url)
    eng = create_engine(url)
    yield eng
    eng.dispose()
