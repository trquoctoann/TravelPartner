from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.integration.conftest import assert_safe_worker_test_database_url
from travel_partner.bootstrap import worker as worker_bootstrap_mod
from travel_partner.bootstrap.config import (
    SettingsValidationError,
    load_app_settings,
    load_worker_settings,
)
from travel_partner.bootstrap.worker import create_worker_runtime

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


def _make_worker_test_settings() -> Any:
    return load_worker_settings(
        env_file=None,
        database_enabled=True,
        database_url="postgresql+psycopg://tp_worker:pw@127.0.0.1:5432/travel_partner_test",
        metrics_enabled=True,
        worker_metrics_host="127.0.0.1",
        worker_metrics_port=19101,
    )


async def test_worker_lifespan_cleans_up_resources_when_cancelled_during_initial_metrics_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1 regression: cancelling during startup metrics collection closes listener & engine."""
    counts = {"server_started": 0, "server_closed": 0, "engine_disposed": 0}
    collection_started = asyncio.Event()
    never_finishes = asyncio.Event()

    class _FakeEngine:
        async def dispose(self) -> None:
            counts["engine_disposed"] += 1

    class _FakeMetricsServer:
        def __init__(self, **_kwargs: Any) -> None:
            self.bound_port: int | None = 19101

        async def start(self) -> None:
            counts["server_started"] += 1

        async def close(self) -> None:
            counts["server_closed"] += 1

    async def _noop_validate(_engine: Any, *, expected_role: str) -> None:
        _ = expected_role

    async def _noop_sync_schedules(
        _sf: Any, *, enabled_schedules: Any, clock: Any
    ) -> dict[str, bool]:
        _ = (enabled_schedules, clock)
        return {}

    async def _blocking_collect(_sf: Any, *, clock: Any, metrics: Any) -> None:
        _ = (clock, metrics)
        collection_started.set()
        await never_finishes.wait()

    monkeypatch.setattr(
        worker_bootstrap_mod, "create_async_db_engine", lambda *a, **k: _FakeEngine()
    )
    monkeypatch.setattr(worker_bootstrap_mod, "validate_worker_database_role", _noop_validate)
    monkeypatch.setattr(worker_bootstrap_mod, "sync_worker_schedules", _noop_sync_schedules)
    monkeypatch.setattr(worker_bootstrap_mod, "create_session_factory", lambda _e: object())
    monkeypatch.setattr(worker_bootstrap_mod, "WorkerMetricsServer", _FakeMetricsServer)
    monkeypatch.setattr(
        worker_bootstrap_mod, "collect_worker_standing_snapshots", _blocking_collect
    )

    runtime = create_worker_runtime(_make_worker_test_settings())

    async def _enter_lifespan() -> None:
        async with runtime.lifespan():
            raise AssertionError("lifespan must not yield after startup cancellation")

    task = asyncio.create_task(_enter_lifespan())
    await asyncio.wait_for(collection_started.wait(), timeout=2.0)
    captured_resources = runtime.resources
    assert captured_resources is not None
    assert captured_resources.closed is False

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert counts["server_started"] == 1
    assert counts["server_closed"] == 1
    assert counts["engine_disposed"] == 1
    assert captured_resources.closed is True
    assert runtime.resources is None


async def test_worker_lifespan_releases_real_metrics_port_and_allows_reentry_after_startup_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real loopback socket must be closed on startup cancellation so re-entry rebinds cleanly."""
    disposed = 0
    collection_started = asyncio.Event()
    never_finishes = asyncio.Event()
    block_collection = True

    class _FakeEngine:
        async def dispose(self) -> None:
            nonlocal disposed
            disposed += 1

    async def _noop_validate(_engine: Any, *, expected_role: str) -> None:
        _ = expected_role

    async def _noop_sync_schedules(
        _sf: Any, *, enabled_schedules: Any, clock: Any
    ) -> dict[str, bool]:
        _ = (enabled_schedules, clock)
        return {}

    async def _collect(_sf: Any, *, clock: Any, metrics: Any) -> None:
        _ = (clock, metrics)
        if block_collection:
            collection_started.set()
            await never_finishes.wait()

    monkeypatch.setattr(
        worker_bootstrap_mod, "create_async_db_engine", lambda *a, **k: _FakeEngine()
    )
    monkeypatch.setattr(worker_bootstrap_mod, "validate_worker_database_role", _noop_validate)
    monkeypatch.setattr(worker_bootstrap_mod, "sync_worker_schedules", _noop_sync_schedules)
    monkeypatch.setattr(worker_bootstrap_mod, "create_session_factory", lambda _e: object())
    monkeypatch.setattr(worker_bootstrap_mod, "collect_worker_standing_snapshots", _collect)

    runtime = create_worker_runtime(_make_worker_test_settings(), metrics_server_port_override=0)

    async def _enter_and_block() -> None:
        async with runtime.lifespan():
            raise AssertionError("lifespan must not yield after startup cancellation")

    task = asyncio.create_task(_enter_and_block())
    await asyncio.wait_for(collection_started.wait(), timeout=2.0)
    assert runtime.resources is not None
    assert runtime.resources.metrics_server is not None
    bound_port = runtime.resources.metrics_server.bound_port
    assert bound_port is not None and bound_port > 0

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert disposed == 1
    assert runtime.resources is None

    # Re-entering on the exact same TCP port succeeds without EADDRINUSE.
    block_collection = False
    runtime_retry = create_worker_runtime(
        _make_worker_test_settings(),
        metrics_server_port_override=bound_port,
    )
    async with runtime_retry.lifespan() as resources:
        assert resources.metrics_server is not None
        assert resources.metrics_server.bound_port == bound_port
    assert disposed == 2
    assert runtime_retry.resources is None


async def test_worker_lifespan_cleans_up_engine_when_cancelled_during_metrics_server_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling while metrics_server.start() awaits still closes listener and disposes engine."""
    counts = {"server_closed": 0, "engine_disposed": 0}
    start_entered = asyncio.Event()
    never_finishes = asyncio.Event()

    class _FakeEngine:
        async def dispose(self) -> None:
            counts["engine_disposed"] += 1

    class _BlockingMetricsServer:
        def __init__(self, **_kwargs: Any) -> None:
            self.bound_port: int | None = None

        async def start(self) -> None:
            start_entered.set()
            await never_finishes.wait()

        async def close(self) -> None:
            counts["server_closed"] += 1

    async def _noop_validate(_engine: Any, *, expected_role: str) -> None:
        _ = expected_role

    async def _noop_sync_schedules(
        _sf: Any, *, enabled_schedules: Any, clock: Any
    ) -> dict[str, bool]:
        _ = (enabled_schedules, clock)
        return {}

    monkeypatch.setattr(
        worker_bootstrap_mod, "create_async_db_engine", lambda *a, **k: _FakeEngine()
    )
    monkeypatch.setattr(worker_bootstrap_mod, "validate_worker_database_role", _noop_validate)
    monkeypatch.setattr(worker_bootstrap_mod, "sync_worker_schedules", _noop_sync_schedules)
    monkeypatch.setattr(worker_bootstrap_mod, "create_session_factory", lambda _e: object())
    monkeypatch.setattr(worker_bootstrap_mod, "WorkerMetricsServer", _BlockingMetricsServer)

    runtime = create_worker_runtime(_make_worker_test_settings())

    async def _enter() -> None:
        async with runtime.lifespan():
            raise AssertionError("lifespan must not yield after start cancellation")

    task = asyncio.create_task(_enter())
    await asyncio.wait_for(start_entered.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert counts["server_closed"] == 1
    assert counts["engine_disposed"] == 1
    assert runtime.resources is None
