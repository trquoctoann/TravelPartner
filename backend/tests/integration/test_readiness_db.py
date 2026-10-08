from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings
from travel_partner.platform.schema_manifest import SchemaManifest, load_schema_manifest

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic(migrator_db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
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


def _unused_closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(autouse=True)
def _ensure_baseline_migrated(migrator_db_url: str) -> None:
    result = _run_alembic(migrator_db_url, "upgrade", "head")
    assert result.returncode == 0, result.stderr


async def test_readiness_returns_200_when_db_and_manifest_match(app_db_url: str) -> None:
    settings = load_app_settings(
        env_file=None,
        database_enabled=True,
        database_url=app_db_url,
        ready_timeout_seconds=2.0,
    )
    app = create_app(settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        live = await client.get("/health/live")
        ready = await client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}
    assert app.state.session_factory is None


async def test_readiness_returns_503_when_db_down_without_leaking_dsn() -> None:
    closed_port = _unused_closed_port()
    secret_pw = "readiness-db-secret-pw"
    unreachable_dsn = f"postgresql+psycopg://tp_app:{secret_pw}@127.0.0.1:{closed_port}/travel"
    settings = load_app_settings(
        env_file=None,
        database_enabled=True,
        database_url=unreachable_dsn,
        db_connect_timeout_seconds=1.0,
        ready_timeout_seconds=1.0,
    )
    app = create_app(settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        live = await client.get("/health/live")
        ready = await client.get("/health/ready")

    assert live.status_code == 200
    assert ready.status_code == 503
    assert ready.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert ready.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert secret_pw not in ready.text
    assert str(closed_port) not in ready.text
    assert "postgresql" not in ready.text.lower()


async def test_readiness_returns_503_on_pool_timeout_and_recovers(app_db_url: str) -> None:
    settings = load_app_settings(
        env_file=None,
        database_enabled=True,
        database_url=app_db_url,
        db_pool_size=1,
        db_max_overflow=0,
        db_connect_timeout_seconds=2.0,
        ready_timeout_seconds=0.15,
    )
    app = create_app(settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        engine = app.state.resources.db_engine
        assert engine is not None

        # Exhaust the single pooled connection to force readiness pool timeout.
        async with engine.connect():
            started = time.perf_counter()
            ready_blocked = await client.get("/health/ready")
            elapsed = time.perf_counter() - started
            live = await client.get("/health/live")

        assert live.status_code == 200
        assert ready_blocked.status_code == 503
        assert ready_blocked.json()["code"] == "DEPENDENCY_UNAVAILABLE"
        assert elapsed < 1.5

        # Once the held connection returns to the pool, readiness recovers to 200.
        ready_recovered = await client.get("/health/ready")
        assert ready_recovered.status_code == 200
        assert ready_recovered.json() == {"status": "ready"}


async def test_readiness_returns_503_when_revision_missing_and_startup_never_auto_migrates(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    down = _run_alembic(migrator_db_url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    try:
        settings = load_app_settings(
            env_file=None,
            database_enabled=True,
            database_url=app_db_url,
            ready_timeout_seconds=2.0,
        )
        app = create_app(settings)

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            live = await client.get("/health/live")
            ready = await client.get("/health/ready")

        assert live.status_code == 200
        assert ready.status_code == 503
        assert ready.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert ready.json()["code"] == "DEPENDENCY_UNAVAILABLE"
        assert "alembic_version" not in ready.text
    finally:
        up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr


async def test_readiness_rejects_schema_mismatch_and_accepts_expand_compatible_manifest(
    app_db_url: str,
) -> None:
    mismatch_manifest = SchemaManifest(
        compatible_revisions=frozenset({"99999999_9999"}),
        minimum_revision="99999999_9999",
    )
    mismatch_app = create_app(
        load_app_settings(env_file=None, database_enabled=True, database_url=app_db_url),
        schema_manifest=mismatch_manifest,
    )
    async with (
        mismatch_app.router.lifespan_context(mismatch_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mismatch_app),
            base_url="http://testserver",
        ) as client,
    ):
        live = await client.get("/health/live")
        ready = await client.get("/health/ready")

    assert live.status_code == 200
    assert ready.status_code == 503
    assert ready.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    current_manifest = load_schema_manifest()
    assert "99999999_9999" not in ready.text
    for rev in current_manifest.compatible_revisions:
        assert rev not in ready.text

    # Expand-compatible manifest accepting current + newer revision stays healthy on current DB.
    expand_manifest = SchemaManifest(
        compatible_revisions=current_manifest.compatible_revisions | {"20990101_9999"},
        minimum_revision=current_manifest.minimum_revision,
    )
    expand_app = create_app(
        load_app_settings(env_file=None, database_enabled=True, database_url=app_db_url),
        schema_manifest=expand_manifest,
    )
    async with (
        expand_app.router.lifespan_context(expand_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=expand_app),
            base_url="http://testserver",
        ) as client,
    ):
        ready_expand = await client.get("/health/ready")

    assert ready_expand.status_code == 200
    assert ready_expand.json() == {"status": "ready"}
