from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.types import NullType

import travel_partner.modules.accounts.infrastructure.models
import travel_partner.modules.execution.infrastructure.models
import travel_partner.modules.exploration.infrastructure.models
import travel_partner.modules.finance.infrastructure.models
import travel_partner.modules.itinerary.infrastructure.models
import travel_partner.modules.places.infrastructure.models
import travel_partner.modules.sync.infrastructure.models
import travel_partner.modules.trips.infrastructure.models  # noqa: F401
from travel_partner.modules.places.infrastructure.geo import EwkbPointType
from travel_partner.modules.sync.infrastructure.models import Xid8Type
from travel_partner.platform.database import (
    build_alembic_include_filters,
    create_async_db_engine,
    create_session_factory,
    load_extension_owned_relations,
)
from travel_partner.platform.models import Base
from travel_partner.platform.schema_manifest import load_schema_manifest
from travel_partner.platform.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _compare_xid8(
    ctx: Any,
    inspected_column: Any,
    metadata_column: Any,
    inspected_type: Any,
    metadata_type: Any,
) -> bool | None:
    _ = (ctx, inspected_column, metadata_column)
    if isinstance(metadata_type, (Xid8Type, EwkbPointType)) and isinstance(
        inspected_type, NullType
    ):
        return False
    return None


def _run_alembic(migrator_db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    # Strip unrelated TP_* and libpq PG* variables so migration CLI uses only TP_DB_MIGRATOR_URL.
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


def test_schema_manifest_matches_reviewed_alembic_head() -> None:
    manifest = load_schema_manifest()
    alembic_cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    heads = script_dir.get_heads()
    assert len(heads) == 1
    assert heads[0] in manifest.compatible_revisions
    assert manifest.minimum_revision in manifest.compatible_revisions


async def test_alembic_migration_from_clean_state_and_readonly_version_table(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    # Start from a clean base, upgrade to head, verify downgrade/re-upgrade reversibility.
    down = _run_alembic(migrator_db_url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    try:
        up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr
    except BaseException:
        _run_alembic(migrator_db_url, "upgrade", "head")
        raise

    # Offline SQL script generation must succeed without live bind queries.
    offline_up = _run_alembic(migrator_db_url, "upgrade", "head", "--sql")
    assert offline_up.returncode == 0, offline_up.stderr
    assert "pg_extension" in offline_up.stdout
    assert "GRANT SELECT ON TABLE public.alembic_version TO tp_app" in offline_up.stdout
    assert "CREATE TABLE idempotency_records" in offline_up.stdout
    assert "CREATE TABLE audit_events" in offline_up.stdout
    assert "CREATE TABLE outbox_messages" in offline_up.stdout
    assert "CREATE TABLE job_records" in offline_up.stdout
    assert "CREATE TABLE accounts" in offline_up.stdout
    assert "CREATE TABLE account_sessions" in offline_up.stdout
    assert "CREATE TABLE trips" in offline_up.stdout
    assert "CREATE TABLE trip_memberships" in offline_up.stdout
    assert "CREATE TABLE sync_changes" in offline_up.stdout
    assert "CREATE TABLE entitlement_events" in offline_up.stdout
    assert "CREATE TABLE sync_watermarks" in offline_up.stdout
    for r1_1_table in (
        "fx_rate_snapshots",
        "candidate_routes",
        "candidate_main_stops",
        "candidate_transits",
        "candidate_day_trips",
        "route_cost_lines",
        "trip_plans",
        "trip_legs",
        "inter_leg_transits",
        "trip_boundary_transits",
        "day_trip_destinations",
        "needs_review_entries",
        "trip_budget_states",
        "forecast_revision_snapshots",
        "budget_estimate_items",
        "places",
        "trip_wishlist_items",
        "map_provider_cache",
        "job_schedules",
        "bookings",
        "schedule_items",
        "trip_lodgings",
        "checklist_items",
        "budget_booking_commitments",
    ):
        assert f"CREATE TABLE {r1_1_table}" in offline_up.stdout

    offline_down = _run_alembic(migrator_db_url, "downgrade", "20261025_0002:base", "--sql")
    assert offline_down.returncode == 0, offline_down.stderr
    assert "DROP TABLE job_records" in offline_down.stdout
    assert "REVOKE SELECT ON TABLE public.alembic_version FROM tp_app" in offline_down.stdout

    # Autogenerate comparison against freshly migrated PostGIS DB must propose zero changes.
    check = _run_alembic(migrator_db_url, "check")
    assert check.returncode == 0, f"Unexpected autogenerate diff: {check.stdout}\n{check.stderr}"

    sync_engine = create_engine(migrator_db_url, echo=False)
    try:
        with sync_engine.connect() as conn:
            ext_relations = load_extension_owned_relations(conn)
            include_name, include_object = build_alembic_include_filters(ext_relations)

            migration_ctx = MigrationContext.configure(
                conn,
                opts={
                    "include_name": include_name,
                    "include_object": include_object,
                    "compare_type": _compare_xid8,
                    "compare_server_default": True,
                },
            )
            diff = compare_metadata(migration_ctx, Base.metadata)
            assert diff == []
    finally:
        sync_engine.dispose()

    manifest = load_schema_manifest()
    app_engine = create_async_db_engine(
        app_db_url,
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with app_engine.connect() as conn:
            revision = await conn.scalar(text("SELECT version_num FROM public.alembic_version"))
        assert isinstance(revision, str)
        assert revision in manifest.compatible_revisions

        # Runtime app role must not be allowed to modify alembic_version.
        with pytest.raises(ProgrammingError) as exc_info:
            async with app_engine.begin() as conn:
                await conn.execute(text("DELETE FROM public.alembic_version"))
        assert isinstance(exc_info.value.orig, psycopg.errors.InsufficientPrivilege)
    finally:
        await app_engine.dispose()


def test_alembic_compare_metadata_tracks_ordinary_public_layer_table(
    migrator_db_url: str,
) -> None:
    """An ordinary non-extension table named `public.layer` must never be hidden by filters."""
    layer_ddl_metadata = MetaData()
    Table(
        "layer",
        layer_ddl_metadata,
        Column("id", Integer, primary_key=True),
        Column("label", String(64), nullable=False),
        schema="public",
    )

    app_metadata = MetaData(naming_convention=Base.metadata.naming_convention)
    for base_table in Base.metadata.tables.values():
        base_table.to_metadata(app_metadata)
    Table(
        "layer",
        app_metadata,
        Column("id", Integer, primary_key=True),
        Column("label", String(64), nullable=False),
    )

    sync_engine = create_engine(migrator_db_url, echo=False)
    try:
        # Use explicit `public` schema DDL so checkfirst/drop never collides with `topology.layer`.
        with sync_engine.begin() as conn:
            layer_ddl_metadata.create_all(conn)

        with sync_engine.connect() as conn:
            ext_relations = load_extension_owned_relations(conn)
            include_name, include_object = build_alembic_include_filters(ext_relations)

            # Default-schema comparison: matching `public.layer` produces zero diff.
            default_ctx = MigrationContext.configure(
                conn,
                opts={
                    "include_name": include_name,
                    "include_object": include_object,
                    "compare_type": _compare_xid8,
                    "compare_server_default": True,
                },
            )
            assert compare_metadata(default_ctx, app_metadata) == []

            # Base.metadata without `layer` must detect its removal while ignoring PostGIS.
            drift = compare_metadata(default_ctx, Base.metadata)
            assert len(drift) == 1
            assert drift[0][0] == "remove_table"
            assert drift[0][1].name == "layer"

            # Explicit schema comparison (`include_schemas=True`) also matches `public.layer`.
            schema_ctx = MigrationContext.configure(
                conn,
                opts={
                    "include_name": include_name,
                    "include_object": include_object,
                    "include_schemas": True,
                    "compare_type": _compare_xid8,
                    "compare_server_default": True,
                },
            )
            assert compare_metadata(schema_ctx, app_metadata) == []
    finally:
        with sync_engine.begin() as conn:
            layer_ddl_metadata.drop_all(conn)
        sync_engine.dispose()


async def test_uow_commit_rollback_uncommitted_and_cancellation_release_connections(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    # Single-connection pool proves rollback/cancellation always releases the connection back.
    app_engine = create_async_db_engine(
        app_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=2.0,
    )
    session_factory = create_session_factory(app_engine)

    scratch_name = f"_uow_test_{uuid4().hex[:12]}"
    metadata = MetaData()
    scratch_table = Table(
        scratch_name,
        metadata,
        Column("id", Integer, primary_key=True),
        Column("label", String(64), nullable=False),
        schema="public",
    )

    try:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.create_all)

        # 1. Explicit commit persists the write.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(insert(scratch_table).values(id=1, label="committed"))
            await uow.commit()

        # 2. Clean exit without commit rolls back (never auto-commits).
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(insert(scratch_table).values(id=2, label="uncommitted"))

        # 3. Exception rolls back and releases the connection.
        with pytest.raises(RuntimeError, match="abort-uow"):
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(insert(scratch_table).values(id=3, label="failed"))
                raise RuntimeError("abort-uow")

        # 4. Task cancellation mid-transaction rolls back and releases the connection to the pool.
        inserted_event = asyncio.Event()
        release_event = asyncio.Event()

        async def _cancelled_writer() -> None:
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(insert(scratch_table).values(id=4, label="cancelled"))
                await uow.session.flush()
                inserted_event.set()
                await release_event.wait()
                await uow.commit()  # pragma: no cover

        task = asyncio.create_task(_cancelled_writer())
        await inserted_event.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Pool size is 1 with max_overflow=0: succeeding here proves zero leaked connections.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            rows = (
                await uow.session.execute(
                    select(scratch_table.c.id, scratch_table.c.label).order_by(scratch_table.c.id)
                )
            ).all()
        assert rows == [(1, "committed")]
    finally:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.drop_all)
        await app_engine.dispose()
        await migrator_engine.dispose()


async def test_uow_isolates_concurrent_tasks_and_transaction_local_settings(
    app_db_url: str,
) -> None:
    app_engine = create_async_db_engine(
        app_db_url,
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    session_factory = create_session_factory(app_engine)

    try:
        # Concurrent tasks each receive an isolated AsyncSession without sharing transaction state.
        async def _run_isolated(actor_label: str) -> tuple[int, str | None]:
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                session_id = id(uow.session)
                await uow.session.execute(
                    text("SELECT set_config('app.test_actor', :actor, true)"),
                    {"actor": actor_label},
                )
                await asyncio.sleep(0.02)
                observed = await uow.session.scalar(
                    text("SELECT current_setting('app.test_actor', true)")
                )
                await uow.commit()
                return session_id, str(observed) if observed is not None else None

        results = await asyncio.gather(
            _run_isolated("actor-1"),
            _run_isolated("actor-2"),
            _run_isolated("actor-3"),
            _run_isolated("actor-4"),
        )
        session_ids = {sid for sid, _ in results}
        assert len(session_ids) == 4
        assert [actor for _, actor in results] == ["actor-1", "actor-2", "actor-3", "actor-4"]

        # Transaction-local settings (SET LOCAL / set_config(..., true)) must not leak on reuse.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            leaked = await uow.session.scalar(
                text("SELECT current_setting('app.test_actor', true)")
            )
            assert leaked in (None, "")
    finally:
        await app_engine.dispose()
