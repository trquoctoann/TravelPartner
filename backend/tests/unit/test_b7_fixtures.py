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
    expected_rev = mod.EXPECTED_ALEMBIC_REVISION

    with pytest.raises(RuntimeError, match="Live database target mismatch"):
        await mod.verify_live_database_target(
            _FakeEngine(db_name="travel_partner", versions=[expected_rev])
        )

    with pytest.raises(RuntimeError, match="Alembic schema revision mismatch"):
        await mod.verify_live_database_target(
            _FakeEngine(db_name="travel_partner_test", versions=["20261009_0001"])
        )

    with pytest.raises(RuntimeError, match="Alembic schema revision mismatch"):
        await mod.verify_live_database_target(
            _FakeEngine(db_name="travel_partner_test", versions=[expected_rev, "20261210_9999"])
        )

    ok = await mod.verify_live_database_target(
        _FakeEngine(db_name="travel_partner_test", versions=[expected_rev])
    )
    assert ok == {
        "database": "travel_partner_test",
        "user": "tp_migrator",
        "alembic_version": expected_rev,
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


def _make_probe_jwt(issuer: str, subject: str, session_id: str) -> str:
    import base64
    import json

    def _b64(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    header = _b64({"alg": "ES256", "typ": "JWT"})
    payload = _b64({"iss": issuer, "sub": subject, "session_id": session_id})
    return f"{header}.{payload}.sig"


class _ProbeTrackingConnection:
    def __init__(self, *, db_name: str, versions: list[str], executed_sql: list[str]) -> None:
        self._db_name = db_name
        self._versions = versions
        self._executed_sql = executed_sql

    async def execute(self, statement: Any, params: Any = None) -> _FakeResult:
        sql = str(statement)
        self._executed_sql.append(sql)
        if "current_database()" in sql:
            return _FakeResult([(self._db_name, "tp_migrator")])
        if "alembic_version" in sql:
            return _FakeResult([(v,) for v in self._versions])
        if (
            "INSERT INTO public.accounts" in sql
            or "INSERT INTO public.account_sessions" in sql
            or "DELETE FROM public.account_sessions" in sql
            or "DELETE FROM public.accounts" in sql
        ):
            return _FakeResult([])
        raise AssertionError(f"Unexpected SQL: {sql}")


class _ProbeTrackingEngine:
    def __init__(self, *, db_name: str = "travel_partner_test") -> None:
        self.db_name = db_name
        self.versions = [_load_fixtures_module().EXPECTED_ALEMBIC_REVISION]
        self.executed_sql: list[str] = []
        self.disposed = False

    @asynccontextmanager
    async def connect(self) -> Any:
        yield _ProbeTrackingConnection(
            db_name=self.db_name, versions=self.versions, executed_sql=self.executed_sql
        )

    @asynccontextmanager
    async def begin(self) -> Any:
        yield _ProbeTrackingConnection(
            db_name=self.db_name, versions=self.versions, executed_sql=self.executed_sql
        )

    async def dispose(self) -> None:
        self.disposed = True


@pytest.mark.parametrize("subcommand", ["seed", "inspect", "compete", "cleanup"])
async def test_all_subcommands_abort_with_zero_api_mutations_when_api_points_to_different_db(
    monkeypatch: pytest.MonkeyPatch,
    subcommand: str,
) -> None:
    """Loopback API backed by another DB fails closed before bootstrap or any API mutation."""
    import httpx

    mod = _load_fixtures_module()
    fake_engine = _ProbeTrackingEngine()
    monkeypatch.setattr(mod, "create_async_db_engine", lambda *a, **kw: fake_engine)

    api_calls: list[tuple[str, str]] = []

    def _mismatched_api_handler(request: httpx.Request) -> httpx.Response:
        api_calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/health/ready":
            return httpx.Response(200, json={"status": "ready"})
        if request.method == "GET" and request.url.path == "/api/v1/account":
            # Simulates an API bound to a different DB (e.g. travel_partner) where probe is absent.
            return httpx.Response(
                403,
                json={"code": "FORBIDDEN", "detail": "Account bootstrap is required."},
            )
        raise AssertionError(
            f"Unexpected API call after DB-binding mismatch: {request.method} {request.url.path}"
        )

    def _auth_stub_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/auth/v1/signup":
            tok = _make_probe_jwt("http://127.0.0.1:8001/auth/v1", "probe-sub-1", "probe-sid-1")
            return httpx.Response(200, json={"access_token": tok})
        raise AssertionError(f"Unexpected auth stub call: {request.method} {request.url.path}")

    config = mod.build_validated_config(env={})
    api_transport = httpx.MockTransport(_mismatched_api_handler)
    auth_transport = httpx.MockTransport(_auth_stub_handler)

    with pytest.raises(RuntimeError, match="API-to-database binding verification failed"):
        if subcommand == "seed":
            await mod.seed_fixtures(
                config, api_transport=api_transport, auth_transport=auth_transport
            )
        elif subcommand == "inspect":
            await mod.inspect_fixtures(
                config, api_transport=api_transport, auth_transport=auth_transport
            )
        elif subcommand == "compete":
            await mod.commit_competing_edits(
                config, api_transport=api_transport, auth_transport=auth_transport
            )
        else:
            await mod.cleanup_fixtures(
                config, api_transport=api_transport, auth_transport=auth_transport
            )

    # Strictly read-only GET probes only; zero POST/PUT/PATCH/DELETE mutations sent to api_url.
    assert api_calls == [("GET", "/health/ready"), ("GET", "/api/v1/account")]
    assert all(method == "GET" for method, _ in api_calls)
    # Ephemeral probe rows were always cleaned up in finally.
    assert any("DELETE FROM public.account_sessions" in s for s in fake_engine.executed_sql)
    assert any("DELETE FROM public.accounts" in s for s in fake_engine.executed_sql)
    assert fake_engine.disposed is True


async def test_verify_api_bound_rejects_spoofed_account_response_and_cleans_probe() -> None:
    """A rogue loopback API returning 200 with a mismatched nonce/account_id is rejected."""
    import httpx

    mod = _load_fixtures_module()
    fake_engine = _ProbeTrackingEngine()

    def _spoofed_api_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health/ready":
            return httpx.Response(200, json={"status": "ready"})
        if request.url.path == "/api/v1/account":
            return httpx.Response(
                200,
                json={
                    "account_id": "00000000-0000-0000-0000-000000000001",
                    "current_session_id": "00000000-0000-0000-0000-000000000002",
                    "display_name": "spoofed",
                },
            )
        raise AssertionError(f"Unexpected call: {request.method} {request.url.path}")

    def _auth_handler(request: httpx.Request) -> httpx.Response:
        tok = _make_probe_jwt("http://127.0.0.1:8001/auth/v1", "probe-sub-2", "probe-sid-2")
        return httpx.Response(200, json={"access_token": tok})

    async with (
        httpx.AsyncClient(
            base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(_spoofed_api_handler)
        ) as api_client,
        httpx.AsyncClient(
            base_url="http://127.0.0.1:8001", transport=httpx.MockTransport(_auth_handler)
        ) as auth_client,
    ):
        with pytest.raises(RuntimeError, match="did not match the ephemeral probe"):
            await mod.verify_api_bound_to_verified_database(
                engine=fake_engine,
                api_client=api_client,
                auth_client=auth_client,
                publishable_key="local-dev-publishable-key",
            )

    assert any("DELETE FROM public.account_sessions" in s for s in fake_engine.executed_sql)
    assert any("DELETE FROM public.accounts" in s for s in fake_engine.executed_sql)
