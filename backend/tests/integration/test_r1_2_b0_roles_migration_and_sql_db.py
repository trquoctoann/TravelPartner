"""Real PostgreSQL 17 integration suite for R1.2-B0 Stage 1 (DB, SEC, JOB-01)."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config as AlembicConfig
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from tests.integration.conftest import (
    BACKEND_ROOT,
    assert_safe_test_database_url,
    run_alembic_cli,
)
from tests.integration.test_db_uow_and_migrations import _compare_xid8
from tests.integration.test_r1_1_explore_plan_budget_db import _cleanup_all_tables, _post_cmd
from tests.integration.test_trips_and_sync_db import (
    _bootstrap_user,
    _MutableClock,
    _running_ec_jwks,
    _sign_es256,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.modules.itinerary.domain.temporal import (
    FixedLocalEvent,
    ZoneInfoTzProvider,
    audit_tzdb_upgrade,
)
from travel_partner.platform.database import (
    build_alembic_include_filters,
    create_async_db_engine,
    create_session_factory,
    load_extension_owned_relations,
)
from travel_partner.platform.models import Base
from travel_partner.platform.schema_manifest import load_schema_manifest
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork
from travel_partner.platform.worker_db import (
    WORKER_DB_FUNCTIONS,
    apply_trip_lifecycle_transition,
    compact_sync_changes,
    discover_due_trip_transitions,
    list_plans_for_tzdb_audit,
    purge_expired_operational_records,
    validate_worker_database_role,
)

pytestmark = pytest.mark.integration

_EXPECTED_TRIP_SYNC_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "scope_id",
        "mode",
        "status",
        "title",
        "destination_summary",
        "notes",
        "base_currency",
        "currency_registry_version",
        "expected_travelers",
        "start_timezone",
        "end_timezone",
        "start_at_utc",
        "end_at_utc",
        "version",
        "deleted_at",
        "created_at",
        "updated_at",
    }
)


def _load_bootstrap_module() -> Any:
    script_path = BACKEND_ROOT / "scripts" / "bootstrap_test_db.py"
    spec = importlib.util.spec_from_file_location("bootstrap_test_db_int", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["bootstrap_test_db_int"] = module
    spec.loader.exec_module(module)
    return module


def _superuser_dsn_for_test_target(migrator_db_url: str) -> str:
    bootstrap_mod = _load_bootstrap_module()
    assert_safe_test_database_url(
        migrator_db_url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    mig_parsed = make_url(migrator_db_url)
    su_parsed = make_url(
        os.environ.get("TP_BOOTSTRAP_SUPERUSER_DSN", bootstrap_mod.DEFAULT_SUPERUSER_DSN)
    )
    return (
        f"postgresql://{quote(su_parsed.username or 'postgres')}:"
        f"{quote(su_parsed.password or '')}@{mig_parsed.host or '127.0.0.1'}:"
        f"{mig_parsed.port or 5432}/postgres"
    )


async def _cleanup_b0_and_all_tables(migrator_db_url: str) -> None:
    await _cleanup_all_tables(migrator_db_url)
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        async with mig_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.job_records"))
            await conn.execute(text("DELETE FROM public.outbox_messages"))
            if (await conn.scalar(text("SELECT to_regclass('public.job_schedules')"))) is not None:
                await conn.execute(
                    text(
                        "DELETE FROM public.job_schedules "
                        "WHERE schedule_key NOT IN ("
                        "  'trip.lifecycle.catchup_sweep', "
                        "  'sync.changes.compact', "
                        "  'temporal.tzdb_upgrade_audit', "
                        "  'retention.purge_expired_operational_records'"
                        ")"
                    )
                )
                await conn.execute(
                    text(
                        "UPDATE public.job_schedules "
                        "SET enabled = false, last_run_at = NULL, lease_token = NULL, "
                        "    lease_expires_at = NULL, payload_json = '{}'::jsonb"
                    )
                )
    finally:
        await mig_engine.dispose()


async def _seed_trip_row(
    migrator_db_url: str,
    *,
    owner_account_id: UUID,
    title: str,
    status: str,
    start_at_utc: datetime | None,
    end_at_utc: datetime | None,
    membership_status: str = "ACTIVE",
    deleted_at: datetime | None = None,
    materialized_events: list[dict[str, Any]] | None = None,
) -> tuple[UUID, UUID | None]:
    trip_id = uuid4()
    scope_id = f"trip:{trip_id}"
    plan_id = uuid4() if materialized_events is not None else None
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.trips ("
                    "  id, owner_account_id, scope_id, mode, status, title, "
                    "  destination_summary, notes, base_currency, expected_travelers, "
                    "  start_timezone, end_timezone, start_at_utc, end_at_utc, version, deleted_at"
                    ") VALUES ("
                    "  :id, :own, :scope, 'SOLO', :st, :title, 'Dest', 'PRIVATE_TRIP_NOTE', "
                    "  'USD', 1, 'Asia/Bangkok', 'Asia/Tokyo', :sat, :eat, 1, :del_at"
                    ")"
                ),
                {
                    "id": trip_id,
                    "own": owner_account_id,
                    "scope": scope_id,
                    "st": status,
                    "title": title,
                    "sat": start_at_utc,
                    "eat": end_at_utc,
                    "del_at": deleted_at,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_memberships ("
                    "  scope_id, account_id, trip_id, role, status, scope_version, key_epoch"
                    ") VALUES (:scope, :own, :tid, 'OWNER', :mst, 1, 1)"
                ),
                {
                    "scope": scope_id,
                    "own": owner_account_id,
                    "tid": trip_id,
                    "mst": membership_status,
                },
            )
            if plan_id is not None and materialized_events is not None:
                await conn.execute(
                    text(
                        "INSERT INTO public.trip_plans ("
                        "  id, trip_id, scope_id, owner_account_id, plan_revision, "
                        "  plan_revision_id, rule_set_version, total_days, expected_travelers, "
                        "  materialized_events_json"
                        ") VALUES ("
                        "  :pid, :tid, :scope, :own, 1, 'rev-1', 'route-rules/v1', 3, 1, "
                        "  CAST(:mev AS jsonb)"
                        ")"
                    ),
                    {
                        "pid": plan_id,
                        "tid": trip_id,
                        "scope": scope_id,
                        "own": owner_account_id,
                        "mev": json.dumps(materialized_events),
                    },
                )
        return trip_id, plan_id
    finally:
        await mig_engine.dispose()


async def test_b0_db01_role_bootstrap_attributes_membership_defaults_and_runtime_validation(
    app_db_url: str,
    migrator_db_url: str,
    worker_db_url: str,
) -> None:
    """B0-DB-01: Repeatable existing-DB role bootstrap, role/ACL inspection, fail-closed checks."""
    target_db = make_url(migrator_db_url).database
    assert target_db is not None
    su_dsn = _superuser_dsn_for_test_target(migrator_db_url)

    # Repeat existing-volume roles-only bootstrap twice on the isolated test DB only.
    bootstrap_mod = _load_bootstrap_module()
    for _ in range(2):
        applied = bootstrap_mod.bootstrap_databases(
            superuser_dsn=su_dsn,
            databases=(target_db,),
            create_missing=False,
        )
        assert applied == (target_db,)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        async with mig_engine.connect() as conn:
            roles = (
                await conn.execute(
                    text(
                        "SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, "
                        "       rolcreaterole, rolinherit, rolbypassrls "
                        "FROM pg_catalog.pg_roles "
                        "WHERE rolname IN ('tp_migrator', 'tp_app', 'tp_worker') "
                        "ORDER BY rolname"
                    )
                )
            ).all()
            by_role = {str(r[0]): tuple(bool(x) for x in r[1:]) for r in roles}
            assert set(by_role.keys()) == {"tp_app", "tp_migrator", "tp_worker"}
            for role_name, attrs in by_role.items():
                can_login, is_super, is_createdb, is_createrole, is_inherit, is_bypassrls = attrs
                assert can_login is True, f"{role_name} must be LOGIN"
                assert is_super is False, f"{role_name} must be NOSUPERUSER"
                assert is_createdb is False, f"{role_name} must be NOCREATEDB"
                assert is_createrole is False, f"{role_name} must be NOCREATEROLE"
                assert is_inherit is False, f"{role_name} must be NOINHERIT"
                assert is_bypassrls is False, f"{role_name} must be NOBYPASSRLS"

            # Zero role memberships conferring inherited access to tp_worker.
            memberships = (
                await conn.execute(
                    text(
                        "SELECT r_role.rolname, r_member.rolname "
                        "FROM pg_catalog.pg_auth_members am "
                        "JOIN pg_catalog.pg_roles r_role ON r_role.oid = am.roleid "
                        "JOIN pg_catalog.pg_roles r_member ON r_member.oid = am.member "
                        "WHERE r_member.rolname IN ('tp_worker', 'tp_app')"
                    )
                )
            ).all()
            assert memberships == []

            # Zero default privileges targeting tp_worker in pg_default_acl.
            worker_default_acls = (
                await conn.execute(
                    text(
                        "SELECT d.defaclobjtype, d.defaclacl::text "
                        "FROM pg_catalog.pg_default_acl d "
                        "WHERE d.defaclacl::text LIKE '%tp_worker%'"
                    )
                )
            ).all()
            assert worker_default_acls == []

            # tp_worker has USAGE only on public schema (no CREATE), and no CREATE for PUBLIC.
            schema_privs = (
                await conn.execute(
                    text(
                        "SELECT "
                        "  has_schema_privilege('tp_worker', 'public', 'USAGE'), "
                        "  has_schema_privilege('tp_worker', 'public', 'CREATE'), "
                        "  has_schema_privilege('tp_app', 'public', 'CREATE'), "
                        "  has_schema_privilege('public', 'public', 'CREATE')"
                    )
                )
            ).one()
            assert tuple(bool(x) for x in schema_privs) == (True, False, False, False)

        # Runtime DB role verification succeeds ONLY for dedicated tp_worker.
        assert await validate_worker_database_role(worker_engine) == "tp_worker"
        with pytest.raises(RuntimeError, match="unauthorized PostgreSQL role"):
            await validate_worker_database_role(app_engine)
        with pytest.raises(RuntimeError, match="unauthorized PostgreSQL role"):
            await validate_worker_database_role(mig_engine)
        with pytest.raises(RuntimeError, match="expected dedicated role"):
            await validate_worker_database_role(worker_engine, expected_role="tp_worker_other")
    finally:
        await worker_engine.dispose()
        await app_engine.dispose()
        await mig_engine.dispose()


async def test_b0_db02_db03_migration_0008_populated_reversibility_and_fail_closed_downgrade(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """B0-DB-02 & B0-DB-03: 2x populated 0007<->0008 cycles, checks, 5 fns, fail-closed down."""
    assert run_alembic_cli(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b0_and_all_tables(migrator_db_url)
    down_init = run_alembic_cli(migrator_db_url, "downgrade", "20261209_0007")
    assert down_init.returncode == 0, down_init.stderr

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    now = datetime(2026, 12, 9, 17, 0, 0, tzinfo=UTC)
    acct_id = uuid4()
    trip_id = uuid4()
    scope_id = f"trip:{trip_id}"
    out_pending_id = uuid4()
    out_dispatched_id = uuid4()
    job_pending_id = uuid4()
    job_leased_id = uuid4()
    job_succeeded_id = uuid4()
    job_dlq_id = uuid4()
    audit_id = uuid4()
    idem_id = uuid4()

    try:
        # Seed representable 0007 domain & reliability rows prior to cycling 0007 -> 0008 -> 0007.
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts ("
                    "  id, issuer, external_subject, external_identity_hash, display_name"
                    ") VALUES (:id, 'https://mig.local', 'sub-mig', :h, 'Migration Tester')"
                ),
                {"id": acct_id, "h": f"ext:sha256:{'a' * 64}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trips ("
                    "  id, owner_account_id, scope_id, mode, status, title, destination_summary, "
                    "  notes, base_currency, expected_travelers, start_at_utc, end_at_utc, version"
                    ") VALUES ("
                    "  :tid, :aid, :sc, 'SOLO', 'PLANNING', 'Mig Trip', 'Kyoto', 'note', "
                    "  'JPY', 2, :sat, :eat, 1"
                    ")"
                ),
                {
                    "tid": trip_id,
                    "aid": acct_id,
                    "sc": scope_id,
                    "sat": now + timedelta(days=1),
                    "eat": now + timedelta(days=5),
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_memberships ("
                    "  scope_id, account_id, trip_id, role, status, scope_version, key_epoch"
                    ") VALUES (:sc, :aid, :tid, 'OWNER', 'ACTIVE', 1, 1)"
                ),
                {"sc": scope_id, "aid": acct_id, "tid": trip_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.sync_changes ("
                    "  scope_id, entity_type, entity_id, change_type, entity_version, "
                    "  origin_operation_id, payload_json, occurred_at"
                    ") VALUES (:sc, 'trip', :tid, 'UPSERT', 1, 'mig-op-1', '{}'::jsonb, :now)"
                ),
                {"sc": scope_id, "tid": trip_id, "now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.idempotency_records ("
                    "  id, actor_id, operation_id, command_type, schema_version, "
                    "  payload_hash, fingerprint_hash, status, response_status_code, "
                    "  response_payload, created_at, updated_at, completed_at, expires_at"
                    ") VALUES ("
                    "  :id, 'acct:mig', 'mig-op-1', 'trip.create', '1', "
                    "  repeat('1', 64), repeat('2', 64), 'COMPLETED', 201, '{}'::jsonb, "
                    "  :now, :now, :now, :exp"
                    ")"
                ),
                {"id": idem_id, "now": now, "exp": now + timedelta(days=185)},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.audit_events ("
                    "  id, occurred_at, actor_id, actor_type, action, target_type, target_id, "
                    "  metadata_json"
                    ") VALUES ("
                    "  :id, :now, 'sys:mig_test', 'system', 'test.seeded', 'trip', "
                    "  :tid, '{}'::jsonb"
                    ")"
                ),
                {"id": audit_id, "now": now, "tid": str(trip_id)},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.outbox_messages ("
                    "  id, event_type, dedup_key, aggregate_type, aggregate_id, payload_json, "
                    "  status, available_at, created_at, dispatched_at"
                    ") VALUES "
                    "  (:o1, 'test.ev', 'mig-out-pending', 'trip', :tid, '{}'::jsonb, "
                    "   'PENDING', :now, :now, NULL), "
                    "  (:o2, 'test.ev', 'mig-out-disp', 'trip', :tid, '{}'::jsonb, "
                    "   'DISPATCHED', :now, :now, :now)"
                ),
                {"o1": out_pending_id, "o2": out_dispatched_id, "tid": str(trip_id), "now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.job_records ("
                    "  id, job_type, dedup_key, source_outbox_id, payload_json, status, "
                    "  attempt_count, max_attempts, available_at, lease_token, leased_by, "
                    "  leased_at, lease_expires_at, created_at, updated_at, completed_at, "
                    "  dead_lettered_at"
                    ") VALUES "
                    "  (:j1, 'test.ev', 'mig-j-pend', :o2, '{}'::jsonb, 'PENDING', 0, 5, :now, "
                    "   NULL, NULL, NULL, NULL, :now, :now, NULL, NULL), "
                    "  (:j2, 'test.ev', 'mig-j-lease', NULL, '{}'::jsonb, 'LEASED', 1, 5, :now, "
                    "   :ltok, 'w1', :now, :lexp, :now, :now, NULL, NULL), "
                    "  (:j3, 'test.ev', 'mig-j-ok', NULL, '{}'::jsonb, 'SUCCEEDED', 1, 5, :now, "
                    "   NULL, NULL, NULL, NULL, :now, :now, :now, NULL), "
                    "  (:j4, 'test.ev', 'mig-j-dlq', NULL, '{}'::jsonb, 'DEAD_LETTER', 5, 5, :now, "
                    "   NULL, NULL, NULL, NULL, :now, :now, NULL, :now)"
                ),
                {
                    "j1": job_pending_id,
                    "j2": job_leased_id,
                    "j3": job_succeeded_id,
                    "j4": job_dlq_id,
                    "o2": out_dispatched_id,
                    "ltok": uuid4(),
                    "now": now,
                    "lexp": now + timedelta(seconds=60),
                },
            )

        # Run TWO full populated 0007 -> 0008 -> 0007 cycles verifying row & privilege retention.
        for cycle in (1, 2):
            up = run_alembic_cli(migrator_db_url, "upgrade", "20261209_0008")
            assert up.returncode == 0, f"Cycle {cycle} upgrade failed: {up.stderr}"
            async with mig_engine.connect() as conn:
                assert (
                    await conn.scalar(text("SELECT version_num FROM public.alembic_version"))
                    == "20261209_0008"
                )
                assert (
                    await conn.scalar(
                        text("SELECT COUNT(*) FROM public.trips WHERE id = :id"),
                        {"id": trip_id},
                    )
                    == 1
                )
                assert await conn.scalar(text("SELECT COUNT(*) FROM public.outbox_messages")) == 2
                assert await conn.scalar(text("SELECT COUNT(*) FROM public.job_records")) == 4
                # All 4 initial business schedules exist and remain DISABLED at B0.
                sched_rows = (
                    await conn.execute(
                        text(
                            "SELECT schedule_key, enabled FROM public.job_schedules "
                            "ORDER BY schedule_key"
                        )
                    )
                ).all()
                assert len(sched_rows) == 4
                assert all(bool(r[1]) is False for r in sched_rows)

            down = run_alembic_cli(migrator_db_url, "downgrade", "20261209_0007")
            assert down.returncode == 0, f"Cycle {cycle} downgrade failed: {down.stderr}"
            async with mig_engine.connect() as conn:
                assert (
                    await conn.scalar(text("SELECT version_num FROM public.alembic_version"))
                    == "20261209_0007"
                )
                assert (
                    await conn.scalar(
                        text("SELECT title FROM public.trips WHERE id = :id"),
                        {"id": trip_id},
                    )
                    == "Mig Trip"
                )
                statuses = sorted(
                    str(s)
                    for s in (
                        await conn.scalars(text("SELECT status FROM public.job_records"))
                    ).all()
                )
                assert statuses == ["DEAD_LETTER", "LEASED", "PENDING", "SUCCEEDED"]
                assert await conn.scalar(text("SELECT to_regclass('public.job_schedules')")) is None
                # Old 0007 tp_app privileges remain intact.
                assert (
                    await conn.scalar(
                        text(
                            "SELECT has_table_privilege('tp_app', 'public.audit_events', 'INSERT')"
                        )
                    )
                    is True
                )
                assert (
                    await conn.scalar(
                        text(
                            "SELECT has_table_privilege('tp_app', 'public.audit_events', 'DELETE')"
                        )
                    )
                    is False
                )

        # Upgrade to 20261209_0008 and inspect catalog, constraints, indexes, and fail-closed abort.
        final_up = run_alembic_cli(migrator_db_url, "upgrade", "20261209_0008")
        assert final_up.returncode == 0, final_up.stderr

        # Catalog proof: exactly 5 worker_* functions, all tp_migrator-owned SECURITY DEFINER.
        async with mig_engine.connect() as conn:
            fn_rows = (
                await conn.execute(
                    text(
                        "SELECT p.proname, pg_catalog.oidvectortypes(p.proargtypes), "
                        "       pg_catalog.pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig "
                        "FROM pg_catalog.pg_proc p "
                        "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                        "WHERE n.nspname = 'public' AND p.proname LIKE 'worker_%' "
                        "ORDER BY p.proname"
                    )
                )
            ).all()
            assert len(fn_rows) == 5
            discovered_sigs = {f"{r[0]}({r[1]})" for r in fn_rows}
            expected_normalized = {
                sig.replace("timestamptz", "timestamp with time zone")
                for sig in WORKER_DB_FUNCTIONS
            }
            assert discovered_sigs == expected_normalized
            for proname, _args, owner, is_secdef, proconfig in fn_rows:
                assert owner == "tp_migrator", f"{proname} must be owned by tp_migrator"
                assert is_secdef is True, f"{proname} must be SECURITY DEFINER"
                assert isinstance(proconfig, list)
                assert "search_path=pg_catalog, public" in proconfig

            # Verify partial indexes exist.
            idx_names = set(
                str(i)
                for i in (
                    await conn.scalars(
                        text(
                            "SELECT indexname FROM pg_catalog.pg_indexes "
                            "WHERE schemaname = 'public' "
                            "  AND indexname IN ("
                            "    'ix_trips_lifecycle_due', "
                            "    'ix_job_schedules_enabled_next_run', "
                            "    'ix_outbox_messages_aggregate', "
                            "    'ix_job_records_source_outbox'"
                            "  )"
                        )
                    )
                ).all()
            )
            assert idx_names == {
                "ix_trips_lifecycle_due",
                "ix_job_schedules_enabled_next_run",
                "ix_outbox_messages_aggregate",
                "ix_job_records_source_outbox",
            }

        # Negative CHECK constraints on outbox_messages, job_records, job_schedules, and trips.
        negative_ddl_cases: tuple[tuple[str, dict[str, Any]], ...] = (
            (
                "INSERT INTO public.outbox_messages ("
                "  id, event_type, dedup_key, aggregate_type, aggregate_id, payload_json, "
                "  status, available_at, created_at, dispatched_at, cancelled_at"
                ") VALUES ("
                "  gen_random_uuid(), 'e', 'bad-out-1', 'trip', '1', '{}'::jsonb, "
                "  'CANCELLED', NOW(), NOW(), NOW(), NOW()"
                ")",
                {},
            ),
            (
                "INSERT INTO public.job_records ("
                "  id, job_type, dedup_key, payload_json, status, attempt_count, max_attempts, "
                "  available_at, created_at, updated_at, dead_lettered_at, resolved_at"
                ") VALUES ("
                "  gen_random_uuid(), 'e', 'bad-job-1', '{}'::jsonb, 'DISCARDED', 1, 3, "
                "  NOW(), NOW(), NOW(), NULL, NOW()"
                ")",
                {},
            ),
            (
                "INSERT INTO public.job_records ("
                "  id, job_type, dedup_key, payload_json, status, attempt_count, max_attempts, "
                "  available_at, created_at, updated_at, cancelled_at, resolved_at"
                ") VALUES ("
                "  gen_random_uuid(), 'e', 'bad-job-2', '{}'::jsonb, 'CANCELLED', 0, 3, "
                "  NOW(), NOW(), NOW(), NOW(), NOW()"
                ")",
                {},
            ),
            (
                "INSERT INTO public.job_schedules ("
                "  schedule_key, job_type, interval_seconds, next_run_at, lease_token"
                ") VALUES ('bad-sched', 'test', 60, NOW(), gen_random_uuid())",
                {},
            ),
            (
                "INSERT INTO public.job_schedules ("
                "  schedule_key, job_type, interval_seconds, next_run_at"
                ") VALUES ('bad-sched-int', 'test', 0, NOW())",
                {},
            ),
            (
                "UPDATE public.trips SET previous_status = 'PLANNING' WHERE id = :tid",
                {"tid": trip_id},
            ),
        )
        for bad_sql, bad_params in negative_ddl_cases:
            async with mig_engine.connect() as conn:
                tx = await conn.begin()
                try:
                    with pytest.raises(IntegrityError):
                        await conn.execute(text(bad_sql), bad_params)
                finally:
                    await tx.rollback()

        # Fail-closed downgrade preflight: B0-only CANCELLED / DISCARDED rows refuse downgrade
        # atomically with zero partial schema drops and zero deleted/reactivated rows!
        cancelled_outbox_id = uuid4()
        discarded_job_id = uuid4()
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.outbox_messages ("
                    "  id, event_type, dedup_key, aggregate_type, aggregate_id, payload_json, "
                    "  status, available_at, created_at, cancelled_at"
                    ") VALUES ("
                    "  :oid, 'test.ev', 'b0-only-cancel', 'trip', :tid, '{}'::jsonb, "
                    "  'CANCELLED', :now, :now, :now"
                    ")"
                ),
                {"oid": cancelled_outbox_id, "tid": str(trip_id), "now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.job_records ("
                    "  id, job_type, dedup_key, payload_json, status, attempt_count, max_attempts, "
                    "  available_at, created_at, updated_at, dead_lettered_at, resolved_at"
                    ") VALUES ("
                    "  :jid, 'test.ev', 'b0-only-discard', '{}'::jsonb, 'DISCARDED', 3, 3, "
                    "  :now, :now, :now, :now, :now"
                    ")"
                ),
                {"jid": discarded_job_id, "now": now},
            )

        blocked_down = run_alembic_cli(migrator_db_url, "downgrade", "20261209_0007")
        assert blocked_down.returncode != 0
        assert "Cannot downgrade 20261209_0008" in blocked_down.stderr

        async with mig_engine.connect() as conn:
            # Revision, functions, job_schedules, and B0-only rows are 100% intact (atomic abort).
            assert (
                await conn.scalar(text("SELECT version_num FROM public.alembic_version"))
                == "20261209_0008"
            )
            assert (
                await conn.scalar(
                    text("SELECT status FROM public.outbox_messages WHERE id = :id"),
                    {"id": cancelled_outbox_id},
                )
                == "CANCELLED"
            )
            assert (
                await conn.scalar(
                    text("SELECT status FROM public.job_records WHERE id = :id"),
                    {"id": discarded_job_id},
                )
                == "DISCARDED"
            )
            assert await conn.scalar(text("SELECT to_regclass('public.job_schedules')")) is not None

        # Upgrade to current head (20261215_0011) and verify zero autogenerate / manifest drift.
        head_up = run_alembic_cli(migrator_db_url, "upgrade", "head")
        assert head_up.returncode == 0, head_up.stderr

        chk = run_alembic_cli(migrator_db_url, "check")
        assert chk.returncode == 0, f"Unexpected Alembic drift: {chk.stdout}\n{chk.stderr}"

        manifest = load_schema_manifest()
        heads = ScriptDirectory.from_config(
            AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
        ).get_heads()
        assert heads == ["20261215_0011"]
        assert "20261215_0011" in manifest.compatible_revisions
        assert manifest.minimum_revision == "20261215_0011"

        sync_engine = create_engine(migrator_db_url, echo=False)
        try:
            with sync_engine.connect() as sconn:
                ext_rels = load_extension_owned_relations(sconn)
                inc_name, inc_obj = build_alembic_include_filters(ext_rels)
                ctx = MigrationContext.configure(
                    sconn,
                    opts={
                        "include_name": inc_name,
                        "include_object": inc_obj,
                        "compare_type": _compare_xid8,
                        "compare_server_default": True,
                    },
                )
                assert compare_metadata(ctx, Base.metadata) == []
        finally:
            sync_engine.dispose()
    finally:
        await mig_engine.dispose()
        assert run_alembic_cli(migrator_db_url, "upgrade", "head").returncode == 0
        await _cleanup_b0_and_all_tables(migrator_db_url)
        _ = app_db_url


async def test_b0_sec01_sec02_privilege_matrix_spoofed_context_and_function_guards(
    app_db_url: str,
    migrator_db_url: str,
    worker_db_url: str,
) -> None:
    """B0-SEC-01 & B0-SEC-02: Role ACL matrix, 42501 spoofing denials, and param/context guards."""
    assert run_alembic_cli(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b0_and_all_tables(migrator_db_url)

    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    victim_account_id = uuid4()
    now = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)

    try:
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts ("
                    "  id, issuer, external_subject, external_identity_hash, display_name"
                    ") VALUES (:id, 'https://sec.local', 'sub-victim', :h, 'Victim User')"
                ),
                {"id": victim_account_id, "h": f"ext:sha256:{'b' * 64}"},
            )
        await _seed_trip_row(
            migrator_db_url,
            owner_account_id=victim_account_id,
            title="Victim Private Trip",
            status="PLANNING",
            start_at_utc=now - timedelta(minutes=10),
            end_at_utc=now + timedelta(days=2),
        )

        # 1. B0-SEC-01: tp_worker denied (42501) on ALL direct domain/private tables and mutations,
        # both unscoped AND with forged victim app.account_id / actor_type='account'.
        forbidden_worker_stmts = (
            "SELECT id FROM public.places LIMIT 1",
            "SELECT id FROM public.account_sessions LIMIT 1",
            "SELECT id FROM public.accounts LIMIT 1",
            "SELECT id FROM public.trip_wishlist_items LIMIT 1",
            "SELECT id FROM public.trips LIMIT 1",
            "SELECT trip_id FROM public.trip_memberships LIMIT 1",
            "SELECT id FROM public.trip_plans LIMIT 1",
            "SELECT id FROM public.trip_legs LIMIT 1",
            "SELECT id FROM public.inter_leg_transits LIMIT 1",
            "SELECT id FROM public.trip_boundary_transits LIMIT 1",
            "SELECT id FROM public.day_trip_destinations LIMIT 1",
            "SELECT id FROM public.needs_review_entries LIMIT 1",
            "SELECT id FROM public.candidate_routes LIMIT 1",
            "SELECT id FROM public.trip_budget_states LIMIT 1",
            "SELECT change_seq FROM public.sync_changes LIMIT 1",
            "SELECT id FROM public.sync_watermarks LIMIT 1",
            "SELECT control_seq FROM public.entitlement_events LIMIT 1",
            "SELECT id FROM public.idempotency_records LIMIT 1",
            "SELECT cache_key FROM public.map_provider_cache LIMIT 1",
            "DELETE FROM public.outbox_messages",
            "DELETE FROM public.job_records",
            "DELETE FROM public.job_schedules",
            "UPDATE public.audit_events SET action = 'tampered'",
            "DELETE FROM public.audit_events",
            "TRUNCATE TABLE public.audit_events",
            "DELETE FROM public.alembic_version",
            "CREATE TABLE public._illegal_worker_tbl (id int)",
            "SET ROLE tp_migrator",
            "SET ROLE tp_app",
        )
        for spoof in (False, True):
            for stmt in forbidden_worker_stmts:
                async with worker_engine.connect() as conn:
                    tx = await conn.begin()
                    try:
                        if spoof:
                            await conn.execute(
                                text(
                                    "SELECT set_config('app.account_id', :aid, true), "
                                    "set_config('app.actor_type', 'account', true), "
                                    "set_config('app.actor_id', :actor, true)"
                                ),
                                {
                                    "aid": str(victim_account_id),
                                    "actor": f"acct:{victim_account_id}",
                                },
                            )
                        with pytest.raises(ProgrammingError) as exc_info:
                            await conn.execute(text(stmt))
                        assert getattr(exc_info.value.orig, "sqlstate", None) == "42501", (
                            f"Expected 42501 for tp_worker `{stmt}` (spoof={spoof}), "
                            f"got {exc_info.value.orig!r}"
                        )
                    finally:
                        await tx.rollback()

        # 2. B0-SEC-01: tp_app denied (42501) on job_schedules, audit tamper, and ALL 5 functions.
        forbidden_app_stmts = (
            "SELECT schedule_key FROM public.job_schedules LIMIT 1",
            "INSERT INTO public.job_schedules "
            "(schedule_key, job_type, interval_seconds, next_run_at) "
            "VALUES ('x', 'y', 60, NOW())",
            "UPDATE public.job_schedules SET enabled = true",
            "DELETE FROM public.job_schedules",
            "UPDATE public.audit_events SET action = 'tampered'",
            "DELETE FROM public.audit_events",
            "TRUNCATE TABLE public.audit_events",
            "SELECT * FROM public.worker_discover_due_trip_transitions(NOW(), 10)",
            "SELECT * FROM public.worker_apply_trip_lifecycle_transition("
            "'00000000-0000-0000-0000-000000000001'::uuid, 1, 'ACTIVE', "
            "'sys:spoof', NOW(), 'sys:spoof')",
            "SELECT * FROM public.worker_compact_sync_changes(NOW() - INTERVAL '30 days')",
            "SELECT * FROM public.worker_list_plans_for_tzdb_audit('iana-2026f', 10)",
            "SELECT * FROM public.worker_purge_expired_operational_records(NOW(), 30, 10)",
        )
        for stmt in forbidden_app_stmts:
            async with app_engine.connect() as conn:
                tx = await conn.begin()
                try:
                    await conn.execute(
                        text(
                            "SELECT set_config('app.actor_type', 'system', true), "
                            "set_config('app.actor_id', 'sys:spoof', true), "
                            "set_config('app.account_id', '', true)"
                        )
                    )
                    with pytest.raises(ProgrammingError) as exc_info:
                        await conn.execute(text(stmt))
                    assert getattr(exc_info.value.orig, "sqlstate", None) == "42501", (
                        f"Expected 42501 for tp_app `{stmt}`, got {exc_info.value.orig!r}"
                    )
                finally:
                    await tx.rollback()

        # 3. B0-SEC-02: System-context enforcement inside all 5 functions under actual tp_worker.
        bad_contexts = (
            # Missing GUCs completely
            ("", "", "", ""),
            # Wrong actor_type
            ("account", f"acct:{victim_account_id}", str(victim_account_id), ""),
            # Non-sys actor_id
            ("system", "worker_without_prefix", "", ""),
            # Empty sys: suffix
            ("system", "sys:", "", ""),
            # System context combined with non-empty account_id MUST fail closed!
            ("system", "sys:worker", str(victim_account_id), ""),
            # System context combined with non-empty external_identity_hash MUST fail closed!
            ("system", "sys:worker", "", f"ext:sha256:{'c' * 64}"),
        )
        worker_fn_probes = (
            "SELECT * FROM public.worker_discover_due_trip_transitions(NOW(), 10)",
            "SELECT * FROM public.worker_apply_trip_lifecycle_transition("
            "'00000000-0000-0000-0000-000000000001'::uuid, 1, 'ACTIVE', "
            "'sys:op', NOW(), 'sys:worker')",
            "SELECT * FROM public.worker_compact_sync_changes(NOW() - INTERVAL '30 days')",
            "SELECT * FROM public.worker_list_plans_for_tzdb_audit('iana-2026f', 10)",
            "SELECT * FROM public.worker_purge_expired_operational_records(NOW(), 30, 10)",
        )
        for actor_type, actor_id, account_id, ext_hash in bad_contexts:
            for probe_sql in worker_fn_probes:
                async with worker_engine.connect() as conn:
                    tx = await conn.begin()
                    try:
                        await conn.execute(
                            text(
                                "SELECT set_config('app.actor_type', :at, true), "
                                "set_config('app.actor_id', :aid, true), "
                                "set_config('app.account_id', :acc, true), "
                                "set_config('app.external_identity_hash', :ext, true)"
                            ),
                            {"at": actor_type, "aid": actor_id, "acc": account_id, "ext": ext_hash},
                        )
                        with pytest.raises(ProgrammingError) as exc_info:
                            await conn.execute(text(probe_sql))
                        assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
                    finally:
                        await tx.rollback()

        # Mismatched p_actor_id vs bound app.actor_id fails closed with 42501.
        async with worker_engine.connect() as conn:
            tx = await conn.begin()
            try:
                await conn.execute(
                    text(
                        "SELECT set_config('app.actor_type', 'system', true), "
                        "set_config('app.actor_id', 'sys:real_worker', true), "
                        "set_config('app.account_id', '', true), "
                        "set_config('app.external_identity_hash', '', true)"
                    )
                )
                with pytest.raises(ProgrammingError) as exc_info:
                    await conn.execute(
                        text(
                            "SELECT * FROM public.worker_apply_trip_lifecycle_transition("
                            "'00000000-0000-0000-0000-000000000001'::uuid, 1, 'ACTIVE', "
                            "'sys:op', NOW(), 'sys:other_worker')"
                        )
                    )
                assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
            finally:
                await tx.rollback()

        # 4. B0-SEC-02: Invalid parameter inputs fail closed with 22023 under valid system context.
        invalid_param_calls = (
            "SELECT * FROM public.worker_discover_due_trip_transitions(NULL, 10)",
            "SELECT * FROM public.worker_discover_due_trip_transitions(NOW(), -1)",
            "SELECT * FROM public.worker_discover_due_trip_transitions(NOW(), 501)",
            "SELECT * FROM public.worker_apply_trip_lifecycle_transition("
            "'00000000-0000-0000-0000-000000000001'::uuid, 0, 'ACTIVE', "
            "'sys:op', NOW(), 'sys:worker')",
            "SELECT * FROM public.worker_apply_trip_lifecycle_transition("
            "'00000000-0000-0000-0000-000000000001'::uuid, 1, 'CANCELLED', "
            "'sys:op', NOW(), 'sys:worker')",
            "SELECT * FROM public.worker_apply_trip_lifecycle_transition("
            "'00000000-0000-0000-0000-000000000001'::uuid, 1, 'ACTIVE', "
            "'user-op', NOW(), 'sys:worker')",
            "SELECT * FROM public.worker_compact_sync_changes(NULL)",
            "SELECT * FROM public.worker_list_plans_for_tzdb_audit('', 10)",
            "SELECT * FROM public.worker_list_plans_for_tzdb_audit('iana-2026f', 0)",
            "SELECT * FROM public.worker_list_plans_for_tzdb_audit('iana-2026f', 201)",
            "SELECT * FROM public.worker_purge_expired_operational_records(NULL, 30, 10)",
            "SELECT * FROM public.worker_purge_expired_operational_records(NOW(), 0, 10)",
            "SELECT * FROM public.worker_purge_expired_operational_records(NOW(), 30, 0)",
            "SELECT * FROM public.worker_purge_expired_operational_records(NOW(), 30, 1001)",
        )
        for bad_call in invalid_param_calls:
            async with worker_engine.connect() as conn:
                tx = await conn.begin()
                try:
                    await conn.execute(
                        text(
                            "SELECT set_config('app.actor_type', 'system', true), "
                            "set_config('app.actor_id', 'sys:worker', true), "
                            "set_config('app.account_id', '', true), "
                            "set_config('app.external_identity_hash', '', true)"
                        )
                    )
                    with pytest.raises(DBAPIError) as param_exc:
                        await conn.execute(text(bad_call))
                    assert getattr(param_exc.value.orig, "sqlstate", None) == "22023", (
                        f"Expected 22023 for `{bad_call}`, got {param_exc.value.orig!r}"
                    )
                finally:
                    await tx.rollback()
    finally:
        await worker_engine.dispose()
        await app_engine.dispose()
        await mig_engine.dispose()
        await _cleanup_b0_and_all_tables(migrator_db_url)


async def test_b0_job01_production_functions_and_adapters_end_to_end(
    app_db_url: str,
    migrator_db_url: str,
    worker_db_url: str,
) -> None:
    """B0-JOB-01 (EXP-JOB-01 replacement): All 4 ops via 5 production functions as tp_worker."""
    assert run_alembic_cli(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b0_and_all_tables(migrator_db_url)

    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_sf = create_session_factory(worker_engine)
    now = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock)
            tok_a = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="b0-acct-a",
                session_id="sess-b0-a",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            tok_b = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="b0-acct-b",
                session_id="sess-b0-b",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                acct_a_str, _ = await _bootstrap_user(
                    client, token=tok_a, device_id="dev-a", display_name="Alpha"
                )
                acct_a_id = UUID(acct_a_str)
                acct_b_str, _ = await _bootstrap_user(
                    client, token=tok_b, device_id="dev-b", display_name="Beta"
                )
                acct_b_id = UUID(acct_b_str)

                # Seed 2 due PLANNING trips + 1 deleted PLANNING trip + 1 revoked-owner trip.
                t_a, _ = await _seed_trip_row(
                    migrator_db_url,
                    owner_account_id=acct_a_id,
                    title="Alpha Due Trip",
                    status="PLANNING",
                    start_at_utc=now - timedelta(minutes=10),
                    end_at_utc=now + timedelta(days=3),
                    materialized_events=[
                        {
                            "event_id": "ev-tz-old",
                            "title": "Dinner",
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-11",
                            "local_time": "10:00:00",
                            "iana_timezone": "Asia/Tokyo",
                            "tzdb_version": "iana-2025a",
                        }
                    ],
                )
                t_b, _ = await _seed_trip_row(
                    migrator_db_url,
                    owner_account_id=acct_b_id,
                    title="Beta Due Trip",
                    status="PLANNING",
                    start_at_utc=now - timedelta(minutes=2),
                    end_at_utc=now + timedelta(days=2),
                )
                t_deleted, _ = await _seed_trip_row(
                    migrator_db_url,
                    owner_account_id=acct_a_id,
                    title="Deleted Trip",
                    status="PLANNING",
                    start_at_utc=now - timedelta(minutes=30),
                    end_at_utc=now + timedelta(days=1),
                    deleted_at=now - timedelta(minutes=5),
                )
                t_revoked, _ = await _seed_trip_row(
                    migrator_db_url,
                    owner_account_id=acct_b_id,
                    title="Revoked Owner Trip",
                    status="PLANNING",
                    start_at_utc=now - timedelta(minutes=30),
                    end_at_utc=now + timedelta(days=1),
                    membership_status="REVOKED",
                )

                # Seed old sync_changes (UPSERT + TOMBSTONE) before fresh live writes.
                async with mig_engine.begin() as conn:
                    old_ts = now - timedelta(days=60)
                    await conn.execute(
                        text(
                            "INSERT INTO public.sync_changes ("
                            "  scope_id, entity_type, entity_id, change_type, entity_version, "
                            "  origin_operation_id, payload_json, occurred_at"
                            ") VALUES "
                            "  (:sc, 'trip', :tid, 'UPSERT', 1, 'b0-old-upsert', "
                            "   '{}'::jsonb, :old), "
                            "  (:sc, 'trip', :tid, 'TOMBSTONE', 2, 'b0-old-tomb', "
                            "   '{}'::jsonb, :old)"
                        ),
                        {"sc": f"trip:{t_a}", "tid": t_a, "old": old_ts},
                    )

                # Create a private manual place for Alpha (must remain inaccessible to tp_worker).
                r_pl = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b0-place-a",
                    command_type="place.create_manual",
                    entity_id=uuid4(),
                    now=now,
                    payload={
                        "trip_id": str(t_a),
                        "display_name": "Alpha Secret Villa",
                        "city": "Hoi An",
                        "country_code": "VN",
                        "iana_timezone": "Asia/Ho_Chi_Minh",
                    },
                )
                assert r_pl.status_code == 201

                # Operation 1: Discover and apply due transitions via production adapters.
                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("trip_lifecycle_worker")
                ) as uow:
                    discovery = await discover_due_trip_transitions(uow.session, now=now, limit=50)
                    assert discovery.total_overdue_count == 2
                    assert discovery.oldest_due_lag_seconds == pytest.approx(600.0, abs=1.0)
                    assert {item.trip_id for item in discovery.items} == {t_a, t_b}

                    # Negative cases: deleted, revoked-owner, stale version, premature completion.
                    del_res = await apply_trip_lifecycle_transition(
                        uow.session,
                        trip_id=t_deleted,
                        expected_version=1,
                        new_status="ACTIVE",
                        origin_operation_id=f"sys:trip.lifecycle:{t_deleted}:ACTIVE:v2",
                        now=now,
                        actor_id="sys:trip_lifecycle_worker",
                    )
                    assert del_res.applied is False
                    rev_res = await apply_trip_lifecycle_transition(
                        uow.session,
                        trip_id=t_revoked,
                        expected_version=1,
                        new_status="ACTIVE",
                        origin_operation_id=f"sys:trip.lifecycle:{t_revoked}:ACTIVE:v2",
                        now=now,
                        actor_id="sys:trip_lifecycle_worker",
                    )
                    assert rev_res.applied is False
                    stale_res = await apply_trip_lifecycle_transition(
                        uow.session,
                        trip_id=t_a,
                        expected_version=99,
                        new_status="ACTIVE",
                        origin_operation_id=f"sys:trip.lifecycle:{t_a}:ACTIVE:v100",
                        now=now,
                        actor_id="sys:trip_lifecycle_worker",
                    )
                    assert stale_res.applied is False
                    premature_res = await apply_trip_lifecycle_transition(
                        uow.session,
                        trip_id=t_a,
                        expected_version=1,
                        new_status="COMPLETED",
                        origin_operation_id=f"sys:trip.lifecycle:{t_a}:COMPLETED:v2",
                        now=now,
                        actor_id="sys:trip_lifecycle_worker",
                    )
                    assert premature_res.applied is False

                    # Apply valid transitions for t_a and t_b.
                    for item in discovery.items:
                        op_id = f"sys:trip.lifecycle:{item.trip_id}:ACTIVE:v{item.version + 1}"
                        applied_res = await apply_trip_lifecycle_transition(
                            uow.session,
                            trip_id=item.trip_id,
                            expected_version=item.version,
                            new_status="ACTIVE",
                            origin_operation_id=op_id,
                            now=now,
                            actor_id="sys:trip_lifecycle_worker",
                        )
                        assert applied_res.applied is True
                        assert applied_res.previous_status == "PLANNING"
                        assert applied_res.new_status == "ACTIVE"
                        assert applied_res.new_version == 2
                        assert applied_res.change_seq is not None

                        # Duplicate call with same version/op_id safely no-ops.
                        dup_res = await apply_trip_lifecycle_transition(
                            uow.session,
                            trip_id=item.trip_id,
                            expected_version=item.version,
                            new_status="ACTIVE",
                            origin_operation_id=op_id,
                            now=now,
                            actor_id="sys:trip_lifecycle_worker",
                        )
                        assert dup_res.applied is False

                    # Empty-set summary after all due trips transitioned.
                    empty_disc = await discover_due_trip_transitions(uow.session, now=now, limit=50)
                    assert empty_disc.items == ()
                    assert empty_disc.total_overdue_count == 0
                    assert empty_disc.oldest_due_lag_seconds == 0.0
                    await uow.commit()

                # Verify each owner sees ONLY their transitioned trip on v2 pull with exact keys.
                for tok, expected_trip in ((tok_a, str(t_a)), (tok_b, str(t_b))):
                    r_pull = await client.get(
                        "/api/v1/sync/changes?protocol_version=2&cursor=v2:0:0&limit=50",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                    assert r_pull.status_code == 200
                    trip_changes = [
                        c
                        for c in r_pull.json()["changes"]
                        if c["entity_type"] == "trip"
                        and c["origin_operation_id"].startswith("sys:trip.lifecycle:")
                    ]
                    assert len(trip_changes) == 1
                    assert trip_changes[0]["entity_id"] == expected_trip
                    assert trip_changes[0]["payload"]["status"] == "ACTIVE"
                    assert set(trip_changes[0]["payload"].keys()) == _EXPECTED_TRIP_SYNC_KEYS
                    assert "owner_account_id" not in trip_changes[0]["payload"]

                # Verify immutable system audit_events.
                async with mig_engine.connect() as conn:
                    audits = (
                        await conn.execute(
                            text(
                                "SELECT actor_type, actor_id, target_id, action "
                                "FROM public.audit_events "
                                "WHERE action = 'trip.lifecycle.auto_transitioned'"
                            )
                        )
                    ).all()
                    assert len(audits) == 2
                    assert all(
                        a[0] == "system" and a[1] == "sys:trip_lifecycle_worker" for a in audits
                    )

                # Seed backdated sync_changes row AFTER live writes to prove live-xid guard.
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO public.sync_changes ("
                            "  scope_id, entity_type, entity_id, change_type, entity_version, "
                            "  origin_operation_id, payload_json, occurred_at"
                            ") VALUES ("
                            "  :sc, 'trip', :tid, 'UPSERT', 1, 'b0-late-backdated', "
                            "  '{}'::jsonb, :old"
                            ")"
                        ),
                        {"sc": f"trip:{t_a}", "tid": t_a, "old": now - timedelta(days=60)},
                    )

                # Operation 2: xid8-safe compaction via production adapter.
                cutoff = now - timedelta(days=30)
                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("compaction_worker")
                ) as uow:
                    comp = await compact_sync_changes(uow.session, retention_cutoff=cutoff)
                    await uow.commit()
                assert comp.compacted_rows == 1
                assert int(comp.new_min_seq) > 0

                # Owner v2 pull from the new watermark cursor still receives fresh lifecycle rows.
                pull_url = (
                    "/api/v1/sync/changes?protocol_version=2"
                    f"&cursor=v2:{comp.new_min_xid}:{comp.new_min_seq}&limit=50"
                )
                r_after_comp = await client.get(
                    pull_url,
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_after_comp.status_code == 200
                assert any(
                    c["entity_id"] == str(t_a) and c["payload"]["status"] == "ACTIVE"
                    for c in r_after_comp.json()["changes"]
                )

                # Operation 3: Non-destructive tzdb discovery via production adapter.
                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("tzdb_audit_worker")
                ) as uow:
                    tz_plans = await list_plans_for_tzdb_audit(
                        uow.session, current_tzdb_version="iana-2026f", limit=50
                    )
                    await uow.commit()
                assert len(tz_plans) == 1
                assert tz_plans[0].trip_id == t_a
                raw_ev = tz_plans[0].materialized_events_json[0]
                ev = FixedLocalEvent.create(
                    event_id=raw_ev["event_id"],
                    title=raw_ev["title"],
                    local_date=datetime.fromisoformat(raw_ev["local_date"]).date(),
                    local_time=datetime.fromisoformat(f"2026-01-01T{raw_ev['local_time']}").time(),
                    iana_timezone=raw_ev["iana_timezone"],
                    tz_provider=ZoneInfoTzProvider(tzdb_version="iana-2025a"),
                )
                assert isinstance(
                    audit_tzdb_upgrade(
                        (ev,), new_tz_provider=ZoneInfoTzProvider(tzdb_version="iana-2026f")
                    ),
                    tuple,
                )

                # Operation 4: Bounded operational retention purge respecting source_outbox_id FK.
                aged = now - timedelta(days=45)
                out_free_id = uuid4()
                out_fk_held_id = uuid4()
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO public.idempotency_records ("
                            "  id, actor_id, operation_id, command_type, schema_version, "
                            "  payload_hash, fingerprint_hash, status, response_status_code, "
                            "  response_payload, created_at, updated_at, completed_at, expires_at"
                            ") VALUES "
                            "  (:id1, 'acct:old', 'op-exp', 'trip.create', '1', "
                            "   repeat('a',64), repeat('b',64), 'COMPLETED', 200, '{}'::jsonb, "
                            "   :c1, :c1, :c1, :e1), "
                            "  (:id2, 'acct:cur', 'op-keep', 'trip.create', '1', "
                            "   repeat('c',64), repeat('d',64), 'COMPLETED', 200, '{}'::jsonb, "
                            "   :c2, :c2, :c2, :e2)"
                        ),
                        {
                            "id1": uuid4(),
                            "c1": now - timedelta(days=220),
                            "e1": now - timedelta(days=30),
                            "id2": uuid4(),
                            "c2": now - timedelta(days=5),
                            "e2": now + timedelta(days=185),
                        },
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO public.outbox_messages ("
                            "  id, event_type, dedup_key, aggregate_type, aggregate_id, "
                            "  payload_json, status, available_at, created_at, dispatched_at"
                            ") VALUES "
                            "  (:o1, 'test.ok', 'aged-out-free', 'trip', '1', '{}'::jsonb, "
                            "   'DISPATCHED', :aged, :aged, :aged), "
                            "  (:o2, 'test.dlq', 'aged-out-fk-held', 'trip', '2', '{}'::jsonb, "
                            "   'DISPATCHED', :aged, :aged, :aged)"
                        ),
                        {"o1": out_free_id, "o2": out_fk_held_id, "aged": aged},
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO public.job_records ("
                            "  id, job_type, dedup_key, source_outbox_id, payload_json, status, "
                            "  attempt_count, max_attempts, available_at, created_at, updated_at, "
                            "  completed_at, dead_lettered_at, cancelled_at, resolved_at"
                            ") VALUES "
                            "  (:j1, 'test.ok', 'aged-ok', :o1, '{}'::jsonb, 'SUCCEEDED', 1, 3, "
                            "   :aged, :aged, :aged, :aged, NULL, NULL, NULL), "
                            "  (:j2, 'test.dlq', 'aged-dlq', :o2, '{}'::jsonb, 'DEAD_LETTER', "
                            "   3, 3, :aged, :aged, :aged, NULL, :aged, NULL, NULL), "
                            "  (:j3, 'test.can', 'aged-can', NULL, '{}'::jsonb, 'CANCELLED', "
                            "   0, 3, :aged, :aged, :aged, NULL, NULL, :aged, NULL), "
                            "  (:j4, 'test.dis', 'aged-dis', NULL, '{}'::jsonb, 'DISCARDED', "
                            "   3, 3, :aged, :aged, :aged, NULL, :aged, NULL, :aged)"
                        ),
                        {
                            "j1": uuid4(),
                            "j2": uuid4(),
                            "j3": uuid4(),
                            "j4": uuid4(),
                            "o1": out_free_id,
                            "o2": out_fk_held_id,
                            "aged": aged,
                        },
                    )

                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("retention_worker")
                ) as uow:
                    purge = await purge_expired_operational_records(
                        uow.session, now=now, queue_retention_days=30, batch_limit=100
                    )
                    await uow.commit()
                assert purge.purged_idempotency == 1
                assert purge.purged_jobs == 3  # aged-ok, aged-can, aged-dis; aged-dlq preserved!
                assert purge.purged_outbox == 1  # aged-out-free purged; aged-out-fk-held preserved!

                async with mig_engine.connect() as conn:
                    idem_ops = set(
                        str(x)
                        for x in (
                            await conn.scalars(
                                text("SELECT operation_id FROM public.idempotency_records")
                            )
                        ).all()
                    )
                    assert "op-keep" in idem_ops
                    assert "op-exp" not in idem_ops

                    rem_jobs = [
                        str(x)
                        for x in (
                            await conn.scalars(text("SELECT dedup_key FROM public.job_records"))
                        ).all()
                    ]
                    assert rem_jobs == ["aged-dlq"]

                    rem_outbox = [
                        str(x)
                        for x in (
                            await conn.scalars(text("SELECT dedup_key FROM public.outbox_messages"))
                        ).all()
                    ]
                    assert rem_outbox == ["aged-out-fk-held"]
    finally:
        await worker_engine.dispose()
        await mig_engine.dispose()
        await _cleanup_b0_and_all_tables(migrator_db_url)
