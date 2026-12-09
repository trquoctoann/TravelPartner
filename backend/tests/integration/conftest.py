from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

BACKEND_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_LOCAL_APP_DB_URL = (
    "postgresql+psycopg://tp_app:tp_app_local_dev@127.0.0.1:5432/travel_partner_test"
)
DEFAULT_LOCAL_MIGRATOR_DB_URL = (
    "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner_test"
)
DEFAULT_LOCAL_WORKER_DB_URL = (
    "postgresql+psycopg://tp_worker:tp_worker_local_dev@127.0.0.1:5432/travel_partner_test"
)
_ALLOWED_DRIVERS: frozenset[str] = frozenset({"postgresql+psycopg", "postgresql"})
_LOCAL_SAFE_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_SAFE_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# Query parameters that override or redirect SQLAlchemy/libpq connection targets.
_FORBIDDEN_TARGET_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "conninfo",
        "database",
        "dbname",
        "dsn",
        "host",
        "hostaddr",
        "pgservice",
        "port",
        "service",
        "servicefile",
    }
)
# Ambient libpq variables that can silently redirect even an explicit host/dbname URL.
_FORBIDDEN_PG_ENV_OVERRIDES: tuple[str, ...] = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")


def assert_no_unsafe_pg_env_overrides(env: Mapping[str, str] | None = None) -> None:
    """Refuse ambient libpq target override variables that bypass URL host/database checks."""
    source = os.environ if env is None else env
    for key in _FORBIDDEN_PG_ENV_OVERRIDES:
        if source.get(key, "").strip():
            raise ValueError(
                f"Refusing to run integration tests while libpq override variable {key!r} is set."
            )


def assert_safe_test_database_url(url: str, *, allow_remote: bool = False) -> None:
    """Refuse to run destructive integration tests against non-test or redirected DB targets."""
    raw = url.strip()
    if not raw:
        raise ValueError("Refusing to run integration tests with an empty database URL.")

    try:
        parsed = make_url(raw)
    except Exception:
        raise ValueError(
            "Refusing to run integration tests with an invalid database URL."
        ) from None

    if parsed.drivername not in _ALLOWED_DRIVERS:
        raise ValueError(
            f"Refusing to run integration tests with unsupported database driver "
            f"{parsed.drivername!r}; expected PostgreSQL."
        )

    for raw_key in parsed.query:
        if raw_key.lower() in _FORBIDDEN_TARGET_QUERY_PARAMS:
            raise ValueError(
                f"Refusing test database URL with connection-target query parameter {raw_key!r}; "
                "specify host, port, and test database name solely in the URL authority and path."
            )

    dialect = parsed.get_dialect()()
    _, connect_kwargs = dialect.create_connect_args(parsed)
    for key in connect_kwargs:
        key_lower = str(key).lower()
        if key_lower in _FORBIDDEN_TARGET_QUERY_PARAMS and key_lower not in {
            "dbname",
            "host",
            "port",
        }:
            raise ValueError(
                f"Refusing test database URL with effective target override argument {key!r}."
            )

    effective_db = connect_kwargs.get("dbname")
    if (
        not isinstance(effective_db, str)
        or effective_db != parsed.database
        or not _SAFE_DB_NAME_RE.fullmatch(effective_db)
        or not (effective_db.endswith("_test") or effective_db == "test")
    ):
        raise ValueError(
            f"Refusing to run integration tests against non-test database {effective_db!r}; "
            "use a dedicated '*_test' database such as 'travel_partner_test'."
        )

    effective_host = connect_kwargs.get("host")
    if (
        not isinstance(effective_host, str)
        or not effective_host
        or effective_host != parsed.host
        or "," in effective_host
        or any(ch.isspace() for ch in effective_host)
    ):
        raise ValueError(
            f"Refusing to run integration tests against ambiguous or empty host {effective_host!r}."
        )

    normalized_host = effective_host.strip("[]").lower()
    if not allow_remote and normalized_host not in _LOCAL_SAFE_HOSTS:
        raise ValueError(
            f"Refusing to run destructive integration tests against non-local host "
            f"{normalized_host!r}; set TP_ALLOW_REMOTE_TEST_DB=1 only for disposable remote CI "
            "databases."
        )


def assert_safe_worker_test_database_url(url: str, *, allow_remote: bool = False) -> None:
    """Validate that a worker integration test URL targets a safe test DB as tp_worker."""
    assert_safe_test_database_url(url, allow_remote=allow_remote)
    parsed = make_url(url.strip())
    if parsed.username != "tp_worker":
        raise ValueError(
            "Refusing to run worker integration tests without dedicated 'tp_worker' credentials."
        )


@pytest.fixture(scope="session")
def app_db_url() -> str:
    assert_no_unsafe_pg_env_overrides()
    url = os.environ.get("TP_TEST_DATABASE_URL", DEFAULT_LOCAL_APP_DB_URL)
    assert_safe_test_database_url(
        url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    return url


@pytest.fixture(scope="session")
def migrator_db_url() -> str:
    assert_no_unsafe_pg_env_overrides()
    url = os.environ.get("TP_TEST_MIGRATOR_URL", DEFAULT_LOCAL_MIGRATOR_DB_URL)
    assert_safe_test_database_url(
        url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    return url


@pytest.fixture(scope="session")
def worker_db_url() -> str:
    assert_no_unsafe_pg_env_overrides()
    url = os.environ.get("TP_TEST_WORKER_URL", DEFAULT_LOCAL_WORKER_DB_URL)
    assert_safe_worker_test_database_url(
        url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    return url


def run_alembic_cli(migrator_db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run Alembic CLI isolated from ambient TP_* and PG* variables."""
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TP_") and not k.upper().startswith("PG")
    }
    clean_env["TP_DB_MIGRATOR_URL"] = migrator_db_url
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.fixture(scope="session", autouse=True)
def _ensure_test_database_migrated(migrator_db_url: str) -> None:
    """Ensure migrations are applied before any integration test runs on a fresh database."""
    result = run_alembic_cli(migrator_db_url, "upgrade", "head")
    assert result.returncode == 0, f"Alembic upgrade head failed: {result.stderr}"
