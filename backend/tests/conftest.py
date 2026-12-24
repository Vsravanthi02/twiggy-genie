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
    # Commerce: fixed, known values so tests never depend on a developer's .env. The simulator is OFF in tests;
    # they advance orders explicitly with process_tick().
    "SIMULATOR_ENABLED": "false",
    "DELIVERY_SPEED_KMH": "20",
    "MAX_CART_ITEM_QUANTITY": "50",
    # Genie: the real Gemini key in .env must never be usable from tests. config.py loads .env without overriding variables that are
    # already set, so setting these to empty here shadows it. Tests inject a scripted fake model instead.
    "GEMINI_API_KEY": "",
    "GEMINI_MODEL": "",
    "GENIE_ENABLED": "true",
    # Generous limits so ordinary tests never wait; the rate limiter itself is tested with its own instance and a fake clock.
    "GENIE_REQUESTS_PER_MINUTE": "1000",
    "GENIE_DAILY_REQUEST_BUDGET": "100000",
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


# ---- commerce fixtures (Phase 3) ------------------------------------------------------------------------
@pytest.fixture(scope="session")
def shop_template(tmp_path_factory):
    """One migrated SQLite database seeded with the full dataset, built once per test session."""
    from app.services.seed import load_dataset, seed

    folder = tmp_path_factory.mktemp("shop_template")
    url = f"sqlite:///{(folder / 'template.db').as_posix()}"
    migrate(url)
    engine = make_test_engine(url)
    seed(engine, *load_dataset())
    engine.dispose()
    return folder / "template.db"


@pytest.fixture()
def shop_engine(shop_template, tmp_path):
    """A private copy of the seeded database for one test (fast, and tests can't affect each other)."""
    import shutil

    path = tmp_path / "shop.db"
    shutil.copyfile(shop_template, path)
    engine = make_test_engine(f"sqlite:///{path.as_posix()}")
    yield engine
    engine.dispose()


@pytest.fixture()
def shop_client(shop_engine):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from app.database import get_db
    from app.main import create_app

    factory = sessionmaker(bind=shop_engine, expire_on_commit=False)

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
def shop_read(shop_engine):
    def _read(fn):
        with Session(shop_engine) as s:
            return fn(s)

    return _read


@pytest.fixture()
def shop_user(shop_engine):
    """Factory for users with a signed token and NO password hashing (auth is not what these tests exercise)."""
    from datetime import timedelta
    from decimal import Decimal

    from app.auth.tokens import create_access_token
    from app.models import User

    counter = {"n": 0}

    class ShopUser:
        def __init__(self, id_, headers):
            self.id, self.headers = id_, headers

    def make(city="Bengaluru", diet="nonveg", allergens=(), budget=None, lat=None, lng=None, regular=False, address="12 Example Street"):
        """regular=True makes a registered-style user WITH a delivery address; the default is a city-only evaluation user."""
        counter["n"] += 1
        with Session(shop_engine) as s, s.begin():
            user = User(
                email=f"shopper{counter['n']}@example.com", password_hash="unused-test-placeholder" if regular else None,
                is_eval=not regular, delivery_address=address if regular else None, city=city, diet=diet,
                allergens=list(allergens), default_budget=None if budget is None else Decimal(str(budget)), lat=lat, lng=lng,
            )
            s.add(user)
            s.flush()
            user_id = user.id
        token = create_access_token(user_id, timedelta(minutes=30))
        return ShopUser(user_id, {"Authorization": f"Bearer {token}"})

    return make


@pytest.fixture(autouse=True)
def _no_real_gemini_calls(monkeypatch):
    """Tripwire: any attempt to reach Gemini from the test suite fails loudly. Tests that exercise the real client wrapper patch the
    instance they build (instance attributes shadow these), so nothing here can silently spend free-tier quota."""
    def boom(*args, **kwargs):
        raise AssertionError("a test tried to call the real Gemini API")

    async def aboom(*args, **kwargs):
        raise AssertionError("a test tried to call the real Gemini API")

    from google.genai import models as genai_models

    monkeypatch.setattr(genai_models.AsyncModels, "generate_content", aboom)
    monkeypatch.setattr(genai_models.Models, "generate_content", boom)
    monkeypatch.setattr(genai_models.Models, "list", boom)
    monkeypatch.setattr(genai_models.AsyncModels, "list", aboom)


@pytest.fixture()
def mcp_server(shop_engine):
    """The real application served over real HTTP on loopback (own thread), backed by this test's private SQLite copy."""
    from sqlalchemy.orm import sessionmaker

    from tests.mcp_support import McpServer

    server = McpServer(sessionmaker(bind=shop_engine, expire_on_commit=False)).start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def genie(mcp_server):
    """A scripted fake model plugged into the real running application. Tests push the model's replies with `genie.push(...)`."""
    from tests.agent_support import FakeLlm

    fake = FakeLlm()
    mcp_server.app.state.genie.set_llm(fake)
    return fake


# PostgreSQL integration fixtures (guarded; skipped unless TEST_DATABASE_URL is set).
from tests.pg_common import pg, pg_engine  # noqa: E402,F401
