from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.integration.conftest import assert_safe_worker_test_database_url
from travel_partner.bootstrap.config import (
    SettingsValidationError,
    load_app_settings,
    load_worker_settings,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
BOOTSTRAP_SCRIPT = REPO_ROOT / "backend" / "scripts" / "bootstrap_test_db.py"


def _load_bootstrap_module() -> Any:
    spec = importlib.util.spec_from_file_location("bootstrap_test_db_mod", BOOTSTRAP_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["bootstrap_test_db_mod"] = module
    spec.loader.exec_module(module)
    return module


def test_worker_settings_rejects_app_migrator_superuser_and_mismatched_roles() -> None:
    secret_pw = "very-secret-worker-pw-9876"
    for bad_role in ("tp_app", "tp_migrator", "postgres", "other_role"):
        dsn = f"postgresql+psycopg://{bad_role}:{secret_pw}@127.0.0.1:5432/travel_partner_test"
        with pytest.raises(SettingsValidationError, match="TP_DATABASE_URL") as exc_info:
            load_worker_settings(
                env_file=None,
                database_enabled=True,
                database_url=dsn,
            )
        assert secret_pw not in str(exc_info.value)

    for forbidden_target in ("tp_app", "tp_migrator", "postgres", "Bad-Role"):
        with pytest.raises(SettingsValidationError, match="TP_WORKER_DB_ROLE"):
            load_worker_settings(
                env_file=None,
                worker_db_role=forbidden_target,
            )

    valid = load_worker_settings(
        env_file=None,
        database_enabled=True,
        database_url=(
            f"postgresql+psycopg://tp_worker:{secret_pw}@127.0.0.1:5432/travel_partner_test"
        ),
    )
    assert valid.worker_db_role == "tp_worker"
    summary = valid.redacted_summary()
    assert summary["worker_db_role"] == "tp_worker"
    assert secret_pw not in str(summary)


def test_app_settings_rejects_worker_migrator_and_postgres_roles() -> None:
    secret_pw = "very-secret-api-pw-1234"
    for bad_role in ("tp_worker", "tp_migrator", "postgres"):
        dsn = f"postgresql+psycopg://{bad_role}:{secret_pw}@127.0.0.1:5432/travel_partner_test"
        with pytest.raises(SettingsValidationError, match="TP_DATABASE_URL") as exc_info:
            load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=dsn,
            )
        assert secret_pw not in str(exc_info.value)


def test_roles_sql_provisions_least_privilege_tp_worker_without_default_grants() -> None:
    bootstrap_mod = _load_bootstrap_module()
    sql_text = Path(bootstrap_mod.ROLES_SQL_PATH).read_text(encoding="utf-8")
    assert "CREATE ROLE tp_worker" in sql_text
    assert "GRANT CONNECT ON DATABASE %I TO tp_worker" in sql_text
    assert "GRANT USAGE ON SCHEMA public TO tp_worker" in sql_text
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO tp_worker" not in sql_text
    assert "TO tp_worker;" not in sql_text.split("ALTER DEFAULT PRIVILEGES", maxsplit=1)[1]


def test_bootstrap_script_parses_database_names_and_rejects_unsafe_identifiers() -> None:
    bootstrap_mod = _load_bootstrap_module()
    assert bootstrap_mod.parse_database_names("travel_partner, travel_partner_test") == (
        "travel_partner",
        "travel_partner_test",
    )
    assert bootstrap_mod.parse_database_names("travel_partner_test") == ("travel_partner_test",)
    for bad in ("", "   ", "travel; DROP DATABASE x", "travel.partner"):
        with pytest.raises(ValueError):
            bootstrap_mod.parse_database_names(bad)


def test_worker_test_db_url_guard_enforces_isolated_test_db_and_tp_worker_role() -> None:
    assert_safe_worker_test_database_url(
        "postgresql+psycopg://tp_worker:pw@127.0.0.1:5432/travel_partner_test"
    )
    with pytest.raises(ValueError, match="tp_worker"):
        assert_safe_worker_test_database_url(
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test"
        )
    with pytest.raises(ValueError, match="non-test database"):
        assert_safe_worker_test_database_url(
            "postgresql+psycopg://tp_worker:pw@127.0.0.1:5432/travel_partner"
        )
    with pytest.raises(ValueError, match="non-local host"):
        assert_safe_worker_test_database_url(
            "postgresql+psycopg://tp_worker:pw@db.prod.internal:5432/travel_partner_test"
        )
