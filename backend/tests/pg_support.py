"""Safety checks for the PostgreSQL integration tests. Pure functions, unit-tested without any database.

The integration tests DROP and recreate the `public` schema of the database they run against, so they refuse to
run unless every one of these holds: PostgreSQL driver, loopback host written explicitly, database named exactly
twiggy_genie_test, nothing that looks like Neon or a pooler, and it is not the production DATABASE_URL.
After connecting, the database must also carry the disposable-database marker comment (see README).
"""
from sqlalchemy.engine import URL, make_url

TEST_DATABASE_NAME = "twiggy_genie_test"
DISPOSABLE_MARKER = "twiggy-genie disposable test database"
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


def check_test_database_url(test_url: str, production_url: str | None = None) -> URL:
    """Return the parsed URL (psycopg driver) or raise ValueError saying what is wrong, never echoing credentials."""
    if not test_url or not test_url.strip():
        raise ValueError("TEST_DATABASE_URL is empty.")
    try:
        url = make_url(test_url.strip())
    except Exception:
        raise ValueError("TEST_DATABASE_URL is not a valid database URL.") from None
    if not url.drivername.startswith("postgresql"):
        raise ValueError("TEST_DATABASE_URL must be a PostgreSQL URL.")
    if url.host not in LOOPBACK_HOSTS:
        raise ValueError("TEST_DATABASE_URL must name a local host explicitly (localhost, 127.0.0.1 or ::1).")
    if url.database != TEST_DATABASE_NAME:
        raise ValueError(f"TEST_DATABASE_URL must point at the dedicated database '{TEST_DATABASE_NAME}'.")
    haystack = f"{url.host} {url.database} {url.query}".lower()
    if "neon" in haystack or "pooler" in haystack:
        raise ValueError("TEST_DATABASE_URL looks like a Neon or pooled endpoint.")
    if production_url:
        try:
            prod = make_url(production_url)
        except Exception:
            prod = None
        if prod is not None and prod.host and (prod.host, prod.database) == (url.host, url.database):
            raise ValueError("TEST_DATABASE_URL must differ from the production DATABASE_URL.")
    return url.set(drivername="postgresql+psycopg")
