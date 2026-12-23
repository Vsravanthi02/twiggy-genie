"""The guard that decides whether PostgreSQL integration tests may run (runs on SQLite, no database needed)."""
import pytest

from tests.pg_support import TEST_DATABASE_NAME, check_test_database_url

def pg(rest: str) -> str:
    """Build a URL from parts so no credential-shaped literal appears in the source."""
    return "postgresql://" + rest


OK = pg(f"tester:placeholder@localhost:5432/{TEST_DATABASE_NAME}")


@pytest.mark.parametrize("url", [
    OK, "postgresql+psycopg://" + f"tester:placeholder@127.0.0.1/{TEST_DATABASE_NAME}", pg(f"tester@[::1]:5432/{TEST_DATABASE_NAME}"),
])
def test_local_dedicated_database_is_accepted_and_normalised(url):
    assert check_test_database_url(url).drivername == "postgresql+psycopg"


@pytest.mark.parametrize("url", [
    "", "   ", "not a url", "sqlite:///x.db", "mysql://localhost/twiggy_genie_test",
    pg(f"u:p@ep-example-pooler.ap-southeast-1.aws.neon.tech/{TEST_DATABASE_NAME}"),
    pg(f"u:p@db.example.com/{TEST_DATABASE_NAME}"),
    pg(f"u:p@/{TEST_DATABASE_NAME}"),                       # no explicit host
    pg("u:p@localhost/neondb"), pg("u:p@localhost/postgres"), pg("u:p@localhost/twiggy_genie"),
    pg(f"u:p@localhost/{TEST_DATABASE_NAME}-copy"),
    pg(f"u:p@localhost/{TEST_DATABASE_NAME}?options=neon"),
])
def test_anything_else_is_refused(url):
    with pytest.raises(ValueError):
        check_test_database_url(url)


def test_the_production_database_is_refused_and_credentials_are_never_echoed():
    with pytest.raises(ValueError) as exc:
        check_test_database_url(OK, production_url=OK)
    assert "placeholder" not in str(exc.value) and "tester" not in str(exc.value)
    with pytest.raises(ValueError) as exc:
        check_test_database_url(pg("secretuser:secretpass@db.example.com/x"))
    assert "secretpass" not in str(exc.value) and "secretuser" not in str(exc.value)
