from __future__ import annotations

import os
from urllib.parse import urlparse

import pytest

DEFAULT_LOCAL_APP_DB_URL = (
    "postgresql+psycopg://tp_app:tp_app_local_dev@127.0.0.1:5432/travel_partner_test"
)
DEFAULT_LOCAL_MIGRATOR_DB_URL = (
    "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner_test"
)
_LOCAL_SAFE_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def assert_safe_test_database_url(url: str, *, allow_remote: bool = False) -> None:
    """Refuse to run destructive integration tests against non-test or unexpected remote DBs."""
    parsed = urlparse(url.strip())
    db_name = parsed.path.lstrip("/")
    host = (parsed.hostname or "").lower()
    if not db_name or not (db_name.endswith("_test") or db_name == "test"):
        raise ValueError(
            f"Refusing to run integration tests against non-test database {db_name!r}; "
            "use a dedicated '*_test' database such as 'travel_partner_test'."
        )
    if not allow_remote and host not in _LOCAL_SAFE_HOSTS:
        raise ValueError(
            f"Refusing to run destructive integration tests against non-local host {host!r}; "
            "set TP_ALLOW_REMOTE_TEST_DB=1 only for disposable remote CI databases."
        )


@pytest.fixture(scope="session")
def app_db_url() -> str:
    url = os.environ.get("TP_TEST_DATABASE_URL", DEFAULT_LOCAL_APP_DB_URL)
    assert_safe_test_database_url(
        url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    return url


@pytest.fixture(scope="session")
def migrator_db_url() -> str:
    url = os.environ.get("TP_TEST_MIGRATOR_URL", DEFAULT_LOCAL_MIGRATOR_DB_URL)
    assert_safe_test_database_url(
        url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    return url
