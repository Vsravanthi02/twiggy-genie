"""Application settings read from the environment (and the root .env file for local development)."""
import os
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(REPO_ROOT / ".env")


def get_database_url() -> str:
    """Return DATABASE_URL, normalised so SQLAlchemy uses the psycopg 3 driver for PostgreSQL."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url

def get_confirmation_ttl_minutes() -> int:
    """Lifetime of an order-preview confirmation. Default 10 minutes; override with CONFIRMATION_TTL_MINUTES.

    Only the setting exists so far; generation and expiry checks arrive with the checkout service.
    """
    return int(os.environ.get("CONFIRMATION_TTL_MINUTES", "10"))