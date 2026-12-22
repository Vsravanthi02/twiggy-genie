"""Guards that keep the test suite away from real databases."""
import os

import pytest

from app.config import get_database_url
from tests.conftest import assert_safe_url, make_test_engine


def test_tests_run_against_sqlite_only():
    assert os.environ["DATABASE_URL"].startswith("sqlite:")
    assert get_database_url().startswith("sqlite:")


@pytest.mark.parametrize("url", [
    "postgresql://ep-example-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require",
    "postgresql+psycopg://localhost/anything",
    "mysql://x/y",
    "",
])
def test_non_sqlite_urls_are_refused(url):
    with pytest.raises(RuntimeError, match="Unsafe test database URL"):
        assert_safe_url(url)
    with pytest.raises(RuntimeError):
        make_test_engine(url)


def test_foreign_keys_pragma_is_on(engine):
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
