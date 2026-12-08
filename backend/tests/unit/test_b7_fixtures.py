"""Unit tests for `backend/scripts/b7_fixtures.py` fail-closed safety guards."""

from __future__ import annotations

import importlib.util
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_SCRIPT = REPO_ROOT / "backend" / "scripts" / "b7_fixtures.py"


def _load_fixtures_module() -> Any:
    spec = importlib.util.spec_from_file_location("b7_fixtures_unit", FIXTURES_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["b7_fixtures_unit"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("bad_db_url", "expected_match"),
    [
        ("", "empty"),
        ("not-a-url", "invalid"),
        ("sqlite:///travel_partner_test", "unsupported database driver"),
        ("mysql+pymysql://u:p@127.0.0.1:3306/travel_partner_test", "unsupported database driver"),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner",
            "travel_partner_test",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/postgres",
            "travel_partner_test",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner_prod",
            "travel_partner_test",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@db.example.com:5432/travel_partner_test",
            "non-loopback",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@10.0.0.8:5432/travel_partner_test",
            "non-loopback",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner_test?host=10.0.0.8",
            "target-redirect",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner_test?hostaddr=10.0.0.8",
            "target-redirect",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner_test?dbname=travel_partner",
            "target-redirect",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner_test?service=prod",
            "target-redirect",
        ),
        (
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner_test?options=-csearch_path=evil",
            "target-redirect",
        ),
    ],
)
def test_validate_migrator_database_url_rejects_unsafe_or_redirected_targets(
    bad_db_url: str,
    expected_match: str,
) -> None:
    mod = _load_fixtures_module()
    with pytest.raises(ValueError, match=expected_match):
        mod.validate_migrator_database_url(bad_db_url, env={})


@pytest.mark.parametrize(
    "env_var",
    [
        "PGDATABASE",
        "PGHOST",
        "PGHOSTADDR",
        "PGOPTIONS",
        "PGPASSFILE",
        "PGPORT",
        "PGSERVICE",
        "PGSERVICEFILE",
    ],
)
def test_validate_migrator_database_url_rejects_ambient_libpq_overrides(env_var: str) -> None:
    mod = _load_fixtures_module()
    with pytest.raises(ValueError, match=env_var):
        mod.validate_migrator_database_url(
            "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner_test",
            env={env_var: "redirected-value"},
        )


@pytest.mark.parametrize(
    "good_url",
    [
        "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner_test",
        "postgresql://tp_migrator:tp_migrator_local_dev@localhost:5432/travel_partner_test",
        "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@[::1]:5432/travel_partner_test",
    ],
)
def test_validate_migrator_database_url_accepts_loopback_test_database(good_url: str) -> None:
    mod = _load_fixtures_module()
    assert mod.validate_migrator_database_url(good_url, env={}) == good_url


@pytest.mark.parametrize(
    "bad_http_url",
    [
        "",
        "ftp://127.0.0.1:8000",
        "http://192.168.1.50:8000",
        "https://api.travelpartner.example",
        "http://user:pass@127.0.0.1:8000",
    ],
)
def test_validate_loopback_http_url_rejects_remote_or_credentialed_urls(bad_http_url: str) -> None:
    mod = _load_fixtures_module()
    with pytest.raises(ValueError):
        mod.validate_loopback_http_url(bad_http_url, label="API")


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def one(self) -> tuple[Any, ...]:
        assert len(self._rows) == 1
        return self._rows[0]

    def all(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, *, db_name: str, versions: list[str]) -> None:
        self._db_name = db_name
        self._versions = versions

    async def execute(self, statement: Any) -> _FakeResult:
        sql = str(statement)
        if "current_database()" in sql:
            return _FakeResult([(self._db_name, "tp_migrator")])
        if "alembic_version" in sql:
            return _FakeResult([(v,) for v in self._versions])
        raise AssertionError(f"Unexpected SQL: {sql}")


class _FakeEngine:
    def __init__(self, *, db_name: str, versions: list[str]) -> None:
        self._db_name = db_name
        self._versions = versions

    @asynccontextmanager
    async def connect(self) -> Any:
        yield _FakeConnection(db_name=self._db_name, versions=self._versions)


async def test_verify_live_database_target_rejects_wrong_db_or_schema_revision() -> None:
    mod = _load_fixtures_module()

    with pytest.raises(RuntimeError, match="Live database target mismatch"):
        await mod.verify_live_database_target(
            _FakeEngine(db_name="travel_partner", versions=["20261209_0007"])
        )

    with pytest.raises(RuntimeError, match="Alembic schema revision mismatch"):
        await mod.verify_live_database_target(
            _FakeEngine(db_name="travel_partner_test", versions=["20261009_0001"])
        )

    with pytest.raises(RuntimeError, match="Alembic schema revision mismatch"):
        await mod.verify_live_database_target(
            _FakeEngine(db_name="travel_partner_test", versions=["20261209_0007", "20261210_0008"])
        )

    ok = await mod.verify_live_database_target(
        _FakeEngine(db_name="travel_partner_test", versions=["20261209_0007"])
    )
    assert ok == {
        "database": "travel_partner_test",
        "user": "tp_migrator",
        "alembic_version": "20261209_0007",
    }


def test_cli_main_fails_closed_for_development_database_and_parses_subcommands() -> None:
    mod = _load_fixtures_module()
    parser = mod._build_arg_parser()
    assert parser.parse_args(["seed"]).command == "seed"
    assert parser.parse_args(["inspect"]).command == "inspect"
    compete_args = parser.parse_args(["compete", "--target", "both"])
    assert compete_args.command == "compete"
    assert compete_args.target == "both"
    cleanup_args = parser.parse_args(["cleanup", "--hard-delete"])
    assert cleanup_args.command == "cleanup"
    assert cleanup_args.hard_delete is True

    with pytest.raises(ValueError, match="travel_partner_test"):
        mod.main(
            [
                "seed",
                "--migrator-db-url",
                "postgresql+psycopg://tp_migrator:pw@127.0.0.1:5432/travel_partner",
            ]
        )
