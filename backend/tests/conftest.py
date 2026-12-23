"""Shared test fixtures.

Safety: unit tests only ever use throwaway SQLite files. DATABASE_URL is forced to SQLite *before* the
app is imported, and every engine/migration the tests create passes through assert_safe_url(), which
refuses anything that is not a SQLite URL. The real Neon database in .env can't be reached from here.

SQLite does not enforce foreign keys unless asked, so test engines turn PRAGMA foreign_keys=ON on every
connection. (Migrations run with SQLite's default, because alembic recreates tables there; the
migration tests run PRAGMA foreign_key_check afterwards instead.)
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATABASE_URL"] = f"sqlite:///{Path(tempfile.gettempdir(), 'twiggy_test_bootstrap.db').as_posix()}"
# Dedicated, obviously fake auth settings: tests never depend on (or read) the real signing secret in .env.
TEST_JWT_SECRET = "test-only-signing-secret-never-used-in-production-0123456789"
os.environ.update({
    "JWT_SECRET_KEY": TEST_JWT_SECRET,
    "JWT_ALGORITHM": "HS256",
    "JWT_ISSUER": "twiggy-genie",
    "JWT_AUDIENCE": "twiggy-genie-api",
    "ACCESS_TOKEN_EXPIRE_MINUTES": "1440",
    "EVAL_TOKEN_EXPIRE_MINUTES": "1440",
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]


def assert_safe_url(url: str) -> None:
    """Refuse any non-SQLite URL so tests can never touch Neon or another real database."""
    if not str(url).startswith("sqlite:"):
        raise RuntimeError("Unsafe test database URL: unit tests may only use SQLite.")


def alembic_config(db_url: str) -> Config:
    assert_safe_url(db_url)
    os.environ["DATABASE_URL"] = db_url  # read by migrations/env.py
    return Config(str(BACKEND_DIR / "alembic.ini"))


def migrate(db_url: str, revision: str = "head") -> None:
    """Run the real Alembic migrations against a SQLite db_url."""
    command.upgrade(alembic_config(db_url), revision)


def make_test_engine(db_url: str):
    assert_safe_url(db_url)
    eng = create_engine(db_url)

    @event.listens_for(eng, "connect")
    def _fk_on(dbapi_conn, _):  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    return eng


@pytest.fixture(autouse=True)
def _never_real_database():
    assert_safe_url(os.environ["DATABASE_URL"])
    yield
    assert_safe_url(os.environ["DATABASE_URL"])


@pytest.fixture()
def db_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture()
def engine(db_url):
    """Fresh SQLite database migrated to head, with foreign keys enforced."""
    migrate(db_url)
    eng = make_test_engine(db_url)
    yield eng
    eng.dispose()


@pytest.fixture()
def seeded_engine(engine):
    from app.services.seed import load_dataset, seed

    seed(engine, *load_dataset())
    return engine


@pytest.fixture()
def session(seeded_engine):
    with Session(seeded_engine) as s:
        yield s


# ---- API test fixtures (Phase 2) ----------------------------------------------------------------------
TEST_CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")


@pytest.fixture()
def city_engine(engine):
    """Migrated SQLite database holding one minimal restaurant per supported city (not the full dataset)."""
    from app.models import Restaurant

    with Session(engine) as s, s.begin():
        for i, city in enumerate(TEST_CITIES, start=1):
            s.add(Restaurant(
                id=f"T{i:03d}", name=f"Test Kitchen {i}", city=city, cuisine="Test", description="A test restaurant.",
                lat=12.0 + i, lng=77.0 + i, rating=4.0, open_hours="10:00-23:00", is_open=True, price_band=1,
            ))
    return engine


@pytest.fixture()
def client(city_engine):
    """FastAPI TestClient wired to the isolated SQLite database. Overrides are always cleaned up."""
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from app.database import get_db
    from app.main import create_app

    factory = sessionmaker(bind=city_engine, expire_on_commit=False)

    def override_get_db():
        with factory() as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture()
def read(city_engine):
    """read(lambda s: ...) runs a query in a fresh session, so assertions never see a stale snapshot."""

    def _read(fn):
        with Session(city_engine) as s:
            return fn(s)

    return _read