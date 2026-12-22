"""Database engine, session factory and declarative Base."""
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import get_database_url


class Base(DeclarativeBase):
    """Base class for all ORM models."""


def make_engine(url: str | None = None) -> Engine:
    # pool_pre_ping: Neon free tier suspends idle compute, so stale connections must be re-checked.
    return create_engine(url or get_database_url(), pool_pre_ping=True)


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)