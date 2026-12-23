"""Database engine, session factory and declarative Base."""
from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_database_url


class Base(DeclarativeBase):
    """Base class for all ORM models."""


def make_engine(url: str | None = None) -> Engine:
    # pool_pre_ping: Neon free tier suspends idle compute, so stale connections must be re-checked.
    return create_engine(url or get_database_url(), pool_pre_ping=True)


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)


@lru_cache
def _default_session_factory() -> sessionmaker:
    return make_session_factory(make_engine())


def get_session_factory() -> sessionmaker:
    return _default_session_factory()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed (uncommitted work is rolled back)."""
    with _default_session_factory()() as session:
        yield session
