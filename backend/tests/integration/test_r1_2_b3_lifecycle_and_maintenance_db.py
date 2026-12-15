"""Real PostgreSQL 17 integration suite for R1.2-B3 lifecycle, boundaries, settings, and worker."""

from __future__ import annotations

import asyncio
import io
import json
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from tests.integration.conftest import run_alembic_cli
from tests.integration.test_db_uow_and_migrations import _compare_xid8
from tests.integration.test_r1_1_explore_plan_budget_db import _post_cmd
from tests.integration.test_r1_2_b2_migration_rls_and_authority_db import _cleanup_b2_and_all
from tests.integration.test_trips_and_sync_db import (
    _bootstrap_user,
    _MutableClock,
    _run_alembic,
    _running_ec_jwks,
    _sign_es256,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings, load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.bootstrap.worker_handlers import (
    JOB_RETENTION_PURGE_OPERATIONAL,
    JOB_SYNC_CHANGES_COMPACT,
    JOB_TEMPORAL_TZDB_UPGRADE_AUDIT,
    JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP,
    JOB_TRIP_LIFECYCLE_TRANSITION,
    PRODUCTION_WORKER_JOB_TYPES,
)
from travel_partner.core.ports import OutboxMessageInput
from travel_partner.modules.sync.domain.entities import (
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
    compute_snapshot_checksum_v3,
)
from travel_partner.modules.trips.domain.entities import (
    DEFAULT_ALERT_SETTINGS,
    LIFECYCLE_RULE_SET_VERSION,
    TRIP_V1_SYNC_KEYS,
)
from travel_partner.platform.database import (
    build_alembic_include_filters,
    create_async_db_engine,
    create_session_factory,
    load_extension_owned_relations,
)
from travel_partner.platform.metrics import WorkerMetrics
from travel_partner.platform.models import (
    Base,
    JobScheduleModel,
)
from travel_partner.platform.outbox import (
    CANONICAL_WORKER_SCHEDULES,
    DEFERRED_OUTBOX_EVENT_TYPES,
    OutboxWriter,
    PeriodicJobScheduler,
)
from travel_partner.platform.schema_manifest import load_schema_manifest
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork
from travel_partner.platform.worker_db import WORKER_DB_FUNCTIONS, discover_due_trip_transitions
from travel_partner.worker import run_worker_cli_async

pytestmark = pytest.mark.integration

_TEST_KEY_HEX = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


class _SettableClock(_MutableClock):
    def set(self, ts: datetime) -> None:
        self._now = ts.astimezone(UTC)


class _SimulatedTzProvider:
    """Deterministic simulated TzProvider shifting Asia/Bangkok +07:00 -> +08:00."""

    def __init__(self, *, tzdb_version: str, bangkok_offset_hours: int = 8) -> None:
        self.tzdb_version = tzdb_version
        self._bkk = timezone(timedelta(hours=bangkok_offset_hours))
        self._tyo = timezone(timedelta(hours=9))

    def get_tzinfo(self, iana_timezone: str) -> tzinfo:
        if iana_timezone == "Asia/Bangkok":
            return self._bkk
        if iana_timezone == "Asia/Tokyo":
            return self._tyo
        return UTC


async def _cleanup_b3_and_all(migrator_db_url: str) -> None:
    """Reset all domain, queue, checkpoint, and schedule rows cleanly in travel_partner_test."""
    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.begin() as conn:
            for tbl in (
                "tzdb_audit_checkpoints",
                "job_records",
                "outbox_messages",
                "idempotency_records",
                "audit_events",
            ):
                exists = await conn.scalar(text(f"SELECT to_regclass('public.{tbl}')"))
                if exists is not None:
                    await conn.execute(text(f"DELETE FROM public.{tbl}"))  # noqa: S608
            sched_exists = await conn.scalar(text("SELECT to_regclass('public.job_schedules')"))
            if sched_exists is not None:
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
                        "    lease_expires_at = NULL, next_run_at = NOW(), "
                        "    payload_json = '{}'::jsonb"
                    )
                )
            wm_exists = await conn.scalar(text("SELECT to_regclass('public.sync_watermarks')"))
            if wm_exists is not None:
                await conn.execute(
                    text(
                        "UPDATE public.sync_watermarks "
                        "SET min_retained_xid = '0'::xid8, min_retained_seq = 0, "
                        "    updated_at = NOW() "
                        "WHERE id = 1"
                    )
                )
    finally:
        await mig_engine.dispose()
    await _cleanup_b2_and_all(migrator_db_url)


async def _create_b3_planning_trip(
    client: httpx.AsyncClient,
    token: str,
    *,
    now: datetime,
    prefix: str,
    start_at_utc: datetime,
    end_at_utc: datetime,
    start_tz: str = "Asia/Bangkok",
    end_tz: str = "Asia/Tokyo",
) -> tuple[UUID, UUID, int, int, str]:
    trip_id = uuid4()
    route_id = uuid4()
    plan_id = uuid4()
    budget_id = uuid4()

    r_create = await _post_cmd(
        client,
        token,
        op_id=f"{prefix}-trip",
        command_type="trip.create",
        entity_id=trip_id,
        now=now,
        protocol_version=3,
        payload={
            "title": f"{prefix} BKK to TYO Solo",
            "destination_summary": "Japan",
            "base_currency": "JPY",
            "expected_travelers": 1,
            "start_timezone": start_tz,
            "end_timezone": end_tz,
            "start_at_utc": start_at_utc.isoformat(),
            "end_at_utc": end_at_utc.isoformat(),
        },
    )
    assert r_create.status_code == 201, r_create.text
    v_trip = int(r_create.json()["version"])

    r_route = await _post_cmd(
        client,
        token,
        op_id=f"{prefix}-route",
        command_type="route.create",
        entity_id=route_id,
        now=now,
        protocol_version=3,
        payload={
            "trip_id": str(trip_id),
            "title": f"{prefix} Route",
            "total_days": 5,
            "start_boundary": {
                "location_code": "BKK",
                "country_code": "TH",
                "timezone": start_tz,
            },
            "end_boundary": {
                "location_code": "HND",
                "country_code": "JP",
                "timezone": end_tz,
            },
            "main_stops": [
                {
                    "stop_key": "stop-tyo",
                    "city_code": "TYO",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 4,
                }
            ],
        },
    )
    assert r_route.status_code == 201, r_route.text

    r_plan = await _post_cmd(
        client,
        token,
        op_id=f"{prefix}-known",
        command_type="trip.start_known_route",
        entity_id=trip_id,
        base_version=v_trip,
        now=now,
        protocol_version=3,
        payload={
            "candidate_route_id": str(route_id),
            "plan_id": str(plan_id),
            "budget_id": str(budget_id),
            "expected_versions": {"candidate_route_version": 1},
        },
    )
    assert r_plan.status_code == 200, r_plan.text
    ack_trip = next(e for e in r_plan.json()["affected_entities"] if e["entity_type"] == "trip")
    ack_plan = next(
        e for e in r_plan.json()["affected_entities"] if e["entity_type"] == "trip_plan"
    )
    leg_key = str(ack_plan["snapshot"]["legs"][0]["leg_key"])
    return (
        trip_id,
        plan_id,
        int(ack_trip["committed_version"]),
        int(ack_plan["committed_version"]),
        leg_key,
    )


async def test_b3_migration_0010_reversibility_privilege_boundary_and_spoofed_context_db(
    app_db_url: str,
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B3-MIG-01 / B3-PRIV-01: 0009<->0010 2x reversibility, 0 drift, Candidate 1 perms."""
    assert run_alembic_cli(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b3_and_all(migrator_db_url)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        # 1. Populate data + checkpoint, then verify 0010 -> 0009 -> 0010 reversibility TWICE!
        acct_id = uuid4()
        trip_id = uuid4()
        plan_id = uuid4()
        scope_id = f"trip:{trip_id}"
        now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)

        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts "
                    "(id, issuer, external_subject, external_identity_hash, display_name) "
                    "VALUES (:id, 'https://b3-mig.local', 'sub-mig', 'hash-mig-0010', 'Mig User')"
                ),
                {"id": acct_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trips "
                    "(id, scope_id, owner_account_id, title, destination_summary, mode, status, "
                    " previous_status, base_currency, currency_registry_version, "
                    " expected_travelers, alert_settings_json, version, created_at, updated_at) "
                    "VALUES (:tid, :sc, :aid, 'Mig Trip', 'Japan', 'SOLO', 'ARCHIVED', "
                    " 'COMPLETED', 'JPY', 'iso4217-subset/v1', 1, CAST(:alert_json AS jsonb), "
                    " 2, :now, :now)"
                ),
                {
                    "tid": trip_id,
                    "sc": scope_id,
                    "aid": acct_id,
                    "alert_json": '{"long_travel_minutes": 45}',
                    "now": now,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_memberships "
                    "(scope_id, account_id, trip_id, role, status, scope_version, key_epoch) "
                    "VALUES (:sc, :aid, :tid, 'OWNER', 'ACTIVE', 1, 1)"
                ),
                {"tid": trip_id, "sc": scope_id, "aid": acct_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_plans "
                    "(id, trip_id, scope_id, owner_account_id, plan_revision, plan_revision_id, "
                    " rule_set_version, total_days, expected_travelers, created_at, updated_at) "
                    "VALUES (:pid, :tid, :sc, :aid, 1, :prid, 'route-rules/v1', 3, 1, :now, :now)"
                ),
                {
                    "pid": plan_id,
                    "tid": trip_id,
                    "sc": scope_id,
                    "aid": acct_id,
                    "prid": f"{plan_id}-rev-1",
                    "now": now,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.tzdb_audit_checkpoints "
                    "(plan_id, trip_id, plan_revision, audited_tzdb_version, outcome, "
                    " finding_count, audited_at) "
                    "VALUES (:pid, :tid, 1, '2026a', 'NO_FINDINGS', 0, :now)"
                ),
                {"pid": plan_id, "tid": trip_id, "now": now},
            )

        for _cycle in range(2):
            assert run_alembic_cli(migrator_db_url, "downgrade", "20261214_0010").returncode == 0
            assert run_alembic_cli(migrator_db_url, "upgrade", "20261215_0011").returncode == 0

        for _cycle in range(2):
            assert run_alembic_cli(migrator_db_url, "downgrade", "20261214_0009").returncode == 0
            assert run_alembic_cli(migrator_db_url, "upgrade", "20261215_0011").returncode == 0
            # Re-populate checkpoint row between cycles so second downgrade is also populated.
            async with mig_engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO public.tzdb_audit_checkpoints "
                        "(plan_id, trip_id, plan_revision, audited_tzdb_version, outcome, "
                        " finding_count, audited_at) "
                        "VALUES (:pid, :tid, 1, '2026a', 'NO_FINDINGS', 0, :now) "
                        "ON CONFLICT DO NOTHING"
                    ),
                    {"pid": plan_id, "tid": trip_id, "now": now},
                )

        # 2. Zero alembic check & SQLAlchemy metadata drift + exact schema manifest alignment.
        assert run_alembic_cli(migrator_db_url, "check").returncode == 0
        manifest = load_schema_manifest()
        assert manifest.minimum_revision == "20261215_0011"
        assert "20261215_0011" in manifest.compatible_revisions

        sync_eng = create_engine(migrator_db_url)
        try:
            with sync_eng.connect() as sconn:
                ext_rels = load_extension_owned_relations(sconn)
                inc_name, inc_obj = build_alembic_include_filters(ext_rels)
                mc = MigrationContext.configure(
                    sconn,
                    opts={
                        "compare_type": _compare_xid8,
                        "compare_server_default": True,
                        "include_object": inc_obj,
                        "include_name": inc_name,
                    },
                )
                assert compare_metadata(mc, Base.metadata) == []
        finally:
            sync_eng.dispose()

        # 3. Exact 5 Candidate 1 tp_migrator-owned SECURITY DEFINER functions (no 6th function!).
        async with mig_engine.connect() as conn:
            fn_rows = (
                await conn.execute(
                    text(
                        "SELECT p.proname || '(' || pg_catalog.oidvectortypes(p.proargtypes) "
                        "       || ')', pg_catalog.pg_get_userbyid(p.proowner), "
                        "       p.prosecdef, p.proconfig "
                        "FROM pg_catalog.pg_proc p "
                        "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                        "WHERE n.nspname = 'public' AND p.proname LIKE 'worker_%' "
                        "ORDER BY p.proname"
                    )
                )
            ).all()
            expected_sigs = {
                sig.replace("timestamptz", "timestamp with time zone")
                for sig in WORKER_DB_FUNCTIONS
            }
            assert {str(r[0]) for r in fn_rows} == expected_sigs
            for sig, owner, is_secdef, proconfig in fn_rows:
                assert owner == "tp_migrator", sig
                assert is_secdef is True, sig
                assert isinstance(proconfig, list)
                assert "search_path=pg_catalog, public" in proconfig, sig

        # 4. tp_app denied (42501) on tzdb_audit_checkpoints AND all 5 worker functions!
        async with app_engine.connect() as conn:
            for sql in (
                "SELECT count(*) FROM public.tzdb_audit_checkpoints",
                "SELECT * FROM public.worker_discover_due_trip_transitions(NOW(), 1)",
                "SELECT * FROM public.worker_compact_sync_changes(NOW())",
                "SELECT * FROM public.worker_list_plans_for_tzdb_audit('2026a', 1)",
                "SELECT * FROM public.worker_purge_expired_operational_records(NOW(), 30, 1)",
            ):
                with pytest.raises(ProgrammingError) as exc_app:
                    await conn.execute(text(sql))
                assert getattr(exc_app.value.orig, "sqlstate", None) == "42501"
                await conn.rollback()

        # 5. Real tp_worker (unscoped AND spoofed-account) denied (42501) on private domain tables,
        #    on calling functions with spoofed app.account_id, and on UPDATE/DELETE checkpoints!
        async with worker_engine.connect() as conn:
            for tbl in ("trips", "trip_plans", "bookings", "accounts", "sync_changes"):
                with pytest.raises(ProgrammingError) as exc_w:
                    await conn.execute(text(f"SELECT count(*) FROM public.{tbl}"))  # noqa: S608
                assert getattr(exc_w.value.orig, "sqlstate", None) == "42501"
                await conn.rollback()

            # Spoofed app.account_id GUC must NOT grant table access OR worker function execution!
            await conn.execute(
                text(
                    "SELECT set_config('app.actor_type', 'account', false), "
                    "       set_config('app.actor_id', :aid, false), "
                    "       set_config('app.account_id', :aid, false)"
                ),
                {"aid": str(acct_id)},
            )
            with pytest.raises(ProgrammingError) as exc_spoof_tbl:
                await conn.execute(text("SELECT count(*) FROM public.trips"))
            assert getattr(exc_spoof_tbl.value.orig, "sqlstate", None) == "42501"
            await conn.rollback()

            await conn.execute(
                text(
                    "SELECT set_config('app.actor_type', 'system', false), "
                    "       set_config('app.actor_id', 'sys:spoof', false), "
                    "       set_config('app.account_id', :aid, false)"
                ),
                {"aid": str(acct_id)},
            )
            with pytest.raises(DBAPIError) as exc_spoof_fn:
                await conn.execute(
                    text("SELECT * FROM public.worker_list_plans_for_tzdb_audit('2026a', 5)")
                )
            assert getattr(exc_spoof_fn.value.orig, "sqlstate", None) == "42501"
            await conn.rollback()

            # Append-only check on tzdb_audit_checkpoints: tp_worker can SELECT/INSERT, not DELETE
            cnt = await conn.scalar(text("SELECT count(*) FROM public.tzdb_audit_checkpoints"))
            assert cnt == 1
            with pytest.raises(ProgrammingError) as exc_del:
                await conn.execute(text("DELETE FROM public.tzdb_audit_checkpoints"))
            assert getattr(exc_del.value.orig, "sqlstate", None) == "42501"
            await conn.rollback()
    finally:
        await mig_engine.dispose()
        await app_engine.dispose()
        await worker_engine.dispose()
        await _cleanup_b3_and_all(migrator_db_url)


async def test_b3_commands_previews_settings_archive_trash_and_privacy_db(
    app_db_url: str,
    migrator_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B3-WIRE/STATE/RESTORE/BOUNDARY/PREVIEW/SETTINGS/SYNC/TXN-01 against real PG17 + RLS."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b3_and_all(migrator_db_url)

    start = datetime(2026, 8, 10, 0, 0, 0, tzinfo=UTC)
    end = datetime(2026, 8, 15, 14, 59, 59, tzinfo=UTC)
    now = start - timedelta(hours=24, seconds=1)  # 1s BEFORE 24h activation window
    clock = _SettableClock(now)
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )

    try:
        with _running_ec_jwks() as (jwks, priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(settings, clock=clock)
            sess_a = "pg-b3-sess-a"
            sess_b = "pg-b3-sess-b"

            def _tok(sub: str, sess: str, ts: datetime) -> str:
                return _sign_es256(
                    priv,
                    issuer=jwks.issuer,
                    subject=sub,
                    session_id=sess,
                    iat=ts,
                    exp=ts + timedelta(hours=2),
                )

            tok_a = _tok("pg-b3-user-a", sess_a, now)
            tok_b = _tok("pg-b3-user-b", sess_b, now)

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client, token=tok_a, device_id="dev-b3-a", display_name="User A"
                )
                await _bootstrap_user(
                    client, token=tok_b, device_id="dev-b3-b", display_name="User B"
                )

                trip_id, plan_id, v_trip, v_plan, leg_key = await _create_b3_planning_trip(
                    client,
                    tok_a,
                    now=now,
                    prefix="b3pg",
                    start_at_utc=start,
                    end_at_utc=end,
                )

                # Add a HardBooking, two schedule items (with 40m travel), and future/past checklist
                bk_id = uuid4()
                r_bk = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-bk-1",
                    command_type="booking.upsert",
                    entity_id=bk_id,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "bk-shinkansen",
                        "title": "Nozomi Reserved",
                        "is_hard_booking": True,
                        "target_kind": "LEG",
                        "target_id": leg_key,
                        "scheduled_day": 5,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-08-14T10:00:00Z",
                        "end_utc": "2026-08-14T11:30:01Z",
                        "iana_timezone": "Asia/Tokyo",
                        "free_cancellation_deadline_utc": "2026-08-08T12:00:00Z",  # Already past
                    },
                )
                assert r_bk.status_code == 201, r_bk.text
                v_plan = next(
                    e["committed_version"]
                    for e in r_bk.json()["affected_entities"]
                    if e["entity_type"] == "trip_plan"
                )

                for idx, (ikey, lt, seg) in enumerate(
                    [
                        ("it-a", "09:00:00", None),
                        (
                            "it-b",
                            "11:00:00",
                            {
                                "from_item_id": "it-a",
                                "mode": "PUBLIC_TRANSIT",
                                "duration_minutes": 40,
                            },
                        ),
                    ],
                    start=1,
                ):
                    pl: dict[str, Any] = {
                        "trip_id": str(trip_id),
                        "item_key": ikey,
                        "title": f"Stop {idx}",
                        "kind": "SINGLE_PLACE",
                        "fixity": "FLEXIBLE",
                        "leg_key": leg_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-08-10",
                        "local_time": lt,
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    }
                    if seg is not None:
                        pl["segment_transport"] = seg
                    r_si = await _post_cmd(
                        client,
                        tok_a,
                        op_id=f"b3pg-si-{idx}",
                        command_type="schedule.item.create",
                        entity_id=uuid4(),
                        now=now,
                        protocol_version=3,
                        payload=pl,
                    )
                    assert r_si.status_code == 201, r_si.text
                    v_plan = next(
                        e["committed_version"]
                        for e in r_si.json()["affected_entities"]
                        if e["entity_type"] == "trip_plan"
                    )

                cl_future = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok_a,
                        op_id="b3pg-cl-fut",
                        command_type="checklist.item.create",
                        entity_id=cl_future,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "Pick up Pocket WiFi",
                            "phase": "BOOKING",
                            "due_date": "2026-08-14",
                        },
                    )
                ).status_code == 201

                # 1. Exact 24h edge: 1s before fails 422, exact equality succeeds!
                r_early = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-act-early",
                    command_type="trip.activate",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=now,
                    protocol_version=3,
                    payload={},
                )
                assert r_early.status_code == 422
                assert "ACTIVATION_WINDOW_NOT_OPEN" in r_early.json()["blocking_reasons"]

                # 2. Two-account privacy: User B cannot preview or mutate User A's trip!
                assert (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/cancel/preview",
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                ).status_code == 404
                assert (
                    await _post_cmd(
                        client,
                        tok_b,
                        op_id="b3pg-b-hack",
                        command_type="trip.settings.update",
                        entity_id=trip_id,
                        base_version=v_trip,
                        now=now,
                        protocol_version=3,
                        payload={"long_travel_minutes": 30},
                    )
                ).status_code in {403, 404}

                # 3. TRASH restore before 30d: child rehydration + future-only reminders!
                r_del = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-del-1",
                    command_type="trip.delete",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=now,
                    protocol_version=3,
                    payload={},
                )
                assert r_del.status_code == 200, r_del.text
                v_trip = int(r_del.json()["version"])

                t_restore = start - timedelta(hours=24)  # Exact 24h edge AND < 30d trash window
                clock.set(t_restore)
                tok_a = _tok("pg-b3-user-a", sess_a, t_restore)
                r_rest = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-rest-trash",
                    command_type="trip.restore",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={"restore_kind": "TRASH"},
                )
                assert r_rest.status_code == 200, r_rest.text
                v_trip = int(r_rest.json()["version"])
                aff_types = {e["entity_type"] for e in r_rest.json()["affected_entities"]}
                assert {"trip", "trip_plan", "booking", "schedule_item", "checklist_item"}.issubset(
                    aff_types
                )

                # Verify ONLY strictly future reminders were scheduled (expired free_cancel NOT!)
                async with mig_engine.connect() as conn:
                    rem_rows = (
                        await conn.execute(
                            text(
                                "SELECT event_type, payload_json->>'milestone_kind' "
                                "FROM public.outbox_messages "
                                "WHERE status = 'PENDING' AND event_type LIKE 'reminder.%' "
                                "  AND operation_id = 'b3pg-rest-trash'"
                            )
                        )
                    ).all()
                    rem_pairs = {(str(r[0]), str(r[1])) for r in rem_rows}
                    assert ("reminder.booking.changed", "booking_start") in rem_pairs
                    assert ("reminder.checklist.scheduled", "due_date") in rem_pairs
                    assert ("reminder.booking.changed", "free_cancel_deadline") not in rem_pairs

                # 4. Exact 24h manual activation succeeds & opening GET never mutates!
                r_act = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-act-exact",
                    command_type="trip.activate",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={},
                )
                assert r_act.status_code == 200, r_act.text
                v_trip = int(r_act.json()["version"])

                # 5. Settings drive live GET /conflicts & invalidate stale Ripple Shift preview!
                r_c0 = await client.get(
                    f"/api/v1/trips/{trip_id}/conflicts",
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert "LONG_TRAVEL_SEGMENT" not in [
                    f["code"] for f in r_c0.json()["yellow_warnings"]
                ]

                r_set = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-set-30",
                    command_type="trip.settings.update",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={"long_travel_minutes": 30},
                )
                assert r_set.status_code == 200, r_set.text
                v_trip = int(r_set.json()["version"])

                r_c1 = await client.get(
                    f"/api/v1/trips/{trip_id}/conflicts",
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert "LONG_TRAVEL_SEGMENT" in [f["code"] for f in r_c1.json()["yellow_warnings"]]

                r_rp = await client.post(
                    f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                    json={
                        "request": {
                            "scope_leg_id": leg_key,
                            "scope_day_index": 1,
                            "anchor_item_id": "it-a",
                            "delta_minutes": 15,
                        }
                    },
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_rp.status_code == 200, r_rp.text
                rp = r_rp.json()

                # Reset settings -> old Ripple Shift preview returns 409 REPREVIEW_REQUIRED!
                r_reset = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-set-reset",
                    command_type="trip.settings.update",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={"reset_to_defaults": True},
                )
                assert r_reset.status_code == 200
                v_trip = int(r_reset.json()["version"])

                r_rp_stale = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-rp-stale",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=v_plan,
                    now=t_restore,
                    protocol_version=3,
                    payload={
                        "request": {
                            "scope_leg_id": leg_key,
                            "scope_day_index": 1,
                            "anchor_item_id": "it-a",
                            "delta_minutes": 15,
                        },
                        "rule_set_version": rp["rule_set_version"],
                        "preview_input_hash": rp["preview_input_hash"],
                        "preview_token": rp["preview_token"],
                    },
                )
                assert r_rp_stale.status_code == 409
                assert r_rp_stale.json()["code"] == "REPREVIEW_REQUIRED"

                # 6. ACTIVE boundaries: start immutable, shortening across 11:30:01Z HardBooking
                #    blocked at 11:30:00Z, allowed at 11:30:01Z, and valid extension succeeds!
                r_b_block = await client.post(
                    f"/api/v1/trips/{trip_id}/boundaries/preview",
                    json={"end_at_utc": "2026-08-14T11:30:00Z"},
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_b_block.status_code == 200
                assert r_b_block.json()["can_apply"] is False
                assert str(bk_id) in r_b_block.json()["protected_hard_booking_ids"]

                r_b_ext = await client.post(
                    f"/api/v1/trips/{trip_id}/boundaries/preview",
                    json={"end_at_utc": "2026-08-17T14:59:59Z"},
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_b_ext.status_code == 200 and r_b_ext.json()["can_apply"] is True

                # Injected real PG outbox failure on trip.update_boundaries -> ZERO partial commit!
                orig_enqueue = OutboxWriter.enqueue

                async def _fail_outbox(self: Any, session: Any, message: Any) -> Any:
                    raise RuntimeError("pg-injected-outbox-fault")

                monkeypatch.setattr(OutboxWriter, "enqueue", _fail_outbox)
                r_fault = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-bnd-fault",
                    command_type="trip.update_boundaries",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={
                        "end_at_utc": "2026-08-17T14:59:59Z",
                        "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                        "preview_input_hash": r_b_ext.json()["preview_input_hash"],
                        "preview_token": r_b_ext.json()["preview_token"],
                    },
                )
                assert r_fault.status_code == 500
                monkeypatch.setattr(OutboxWriter, "enqueue", orig_enqueue)

                async with mig_engine.connect() as conn:
                    cur_ver = await conn.scalar(
                        text("SELECT version FROM public.trips WHERE id = :tid"),
                        {"tid": trip_id},
                    )
                    assert cur_ver == v_trip  # Zero partial commit!

                # Retry same op_id after clearing fault -> succeeds cleanly!
                r_bnd_ok = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-bnd-fault",
                    command_type="trip.update_boundaries",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={
                        "end_at_utc": "2026-08-17T14:59:59Z",
                        "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                        "preview_input_hash": r_b_ext.json()["preview_input_hash"],
                        "preview_token": r_b_ext.json()["preview_token"],
                    },
                )
                assert r_bnd_ok.status_code == 200, r_bnd_ok.text
                v_trip = int(r_bnd_ok.json()["version"])

                # 7. Complete -> Archive -> Sync v1/v2/v3 checksum parity -> Restore(ARCHIVE)
                r_comp = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-comp",
                    command_type="trip.complete",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={"confirm_complete": True},
                )
                assert r_comp.status_code == 200
                v_trip = int(r_comp.json()["version"])

                r_arch = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-arch",
                    command_type="trip.archive",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={},
                )
                assert r_arch.status_code == 200
                v_trip = int(r_arch.json()["version"])

                # Verify real PG17 v1/v2 18-key vs v3 20-key snapshot checksums & changes!
                for pv in (1, 2, 3):
                    r_sn = await client.get(
                        f"/api/v1/sync/snapshot?protocol_version={pv}",
                        headers={"Authorization": f"Bearer {tok_a}"},
                    )
                    assert r_sn.status_code == 200, r_sn.text
                    sn = r_sn.json()
                    t_item = sn["items"][0]
                    if pv < 3:
                        assert set(t_item.keys()) == TRIP_V1_SYNC_KEYS
                    else:
                        assert set(t_item.keys()) == TRIP_V1_SYNC_KEYS | {
                            "previous_status",
                            "alert_settings",
                        }
                        assert t_item["previous_status"] == "COMPLETED"
                        assert t_item["alert_settings"] == DEFAULT_ALERT_SETTINGS
                    if pv == 1:
                        assert sn["checksum_sha256"] == compute_snapshot_checksum(
                            snapshot_cursor=sn["snapshot_cursor"],
                            authorized_scopes=sn["authorized_scopes"],
                            items=sn["items"],
                            tombstones=sn["tombstones"],
                        )
                    elif pv == 2:
                        assert sn["checksum_sha256"] == compute_snapshot_checksum_v2(
                            snapshot_cursor=sn["snapshot_cursor"],
                            authorized_scopes=sn["authorized_scopes"],
                            items=sn["items"],
                            tombstones=sn["tombstones"],
                            candidate_routes=sn["candidate_routes"],
                            candidate_route_tombstones=sn["candidate_route_tombstones"],
                            trip_plans=sn["trip_plans"],
                            trip_budgets=sn["trip_budgets"],
                        )
                    else:
                        assert sn["checksum_sha256"] == compute_snapshot_checksum_v3(
                            snapshot_cursor=sn["snapshot_cursor"],
                            authorized_scopes=sn["authorized_scopes"],
                            items=sn["items"],
                            tombstones=sn["tombstones"],
                            candidate_routes=sn["candidate_routes"],
                            candidate_route_tombstones=sn["candidate_route_tombstones"],
                            trip_plans=sn["trip_plans"],
                            trip_budgets=sn["trip_budgets"],
                            places=sn["places"],
                            wishlist_items=sn["wishlist_items"],
                            wishlist_item_tombstones=sn["wishlist_item_tombstones"],
                            bookings=sn["bookings"],
                            booking_tombstones=sn["booking_tombstones"],
                            schedule_items=sn["schedule_items"],
                            schedule_item_tombstones=sn["schedule_item_tombstones"],
                            trip_lodgings=sn["trip_lodgings"],
                            trip_lodging_tombstones=sn["trip_lodging_tombstones"],
                            checklist_items=sn["checklist_items"],
                            checklist_item_tombstones=sn["checklist_item_tombstones"],
                        )

                # Fail-closed ARCHIVE restore if previous_status is corrupted to NULL
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text("UPDATE public.trips SET previous_status = NULL WHERE id = :tid"),
                        {"tid": trip_id},
                    )
                r_null_prev = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-unarch-null",
                    command_type="trip.restore",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={"restore_kind": "ARCHIVE"},
                )
                assert r_null_prev.status_code == 422
                assert "MISSING_ARCHIVE_PREVIOUS_STATUS" in r_null_prev.json()["blocking_reasons"]

                # Restore previous_status='COMPLETED' -> unarchive succeeds cleanly!
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE public.trips SET previous_status = 'COMPLETED' WHERE id = :tid"
                        ),
                        {"tid": trip_id},
                    )
                r_unarch = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-unarch-ok",
                    command_type="trip.restore",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={"restore_kind": "ARCHIVE"},
                )
                assert r_unarch.status_code == 200
                v_trip = int(r_unarch.json()["version"])

                # 8. Soft-delete + exact 30-day deadline -> REJECTED!
                r_del2 = await _post_cmd(
                    client,
                    tok_a,
                    op_id="b3pg-del-2",
                    command_type="trip.delete",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_restore,
                    protocol_version=3,
                    payload={},
                )
                assert r_del2.status_code == 200
                v_trip = int(r_del2.json()["version"])

                t_30d = t_restore + timedelta(days=30)
                clock.set(t_30d)
                tok_30d = _tok("pg-b3-user-a", sess_a, t_30d)
                r_30d = await _post_cmd(
                    client,
                    tok_30d,
                    op_id="b3pg-rest-30d",
                    command_type="trip.restore",
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=t_30d,
                    protocol_version=3,
                    payload={"restore_kind": "TRASH"},
                )
                assert r_30d.status_code == 422
                assert "TRASH_RETENTION_WINDOW_EXPIRED" in r_30d.json()["blocking_reasons"]

                # 9. Revoked membership cannot restore a soft-deleted trip (never revives!)
                t_rev_trip = uuid4()
                r_t2 = await _post_cmd(
                    client,
                    tok_30d,
                    op_id="b3pg-rev-create",
                    command_type="trip.create",
                    entity_id=t_rev_trip,
                    now=t_30d,
                    protocol_version=3,
                    payload={
                        "title": "Revoked Trip",
                        "destination_summary": "Japan",
                        "base_currency": "JPY",
                        "expected_travelers": 1,
                    },
                )
                assert r_t2.status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok_30d,
                        op_id="b3pg-rev-del",
                        command_type="trip.delete",
                        entity_id=t_rev_trip,
                        base_version=1,
                        now=t_30d,
                        protocol_version=3,
                        payload={},
                    )
                ).status_code == 200
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE public.trip_memberships SET status = 'REVOKED' "
                            "WHERE trip_id = :tid"
                        ),
                        {"tid": t_rev_trip},
                    )
                r_rev_rest = await _post_cmd(
                    client,
                    tok_30d,
                    op_id="b3pg-rev-restore",
                    command_type="trip.restore",
                    entity_id=t_rev_trip,
                    base_version=2,
                    now=t_30d,
                    protocol_version=3,
                    payload={"restore_kind": "TRASH"},
                )
                assert r_rev_rest.status_code in {403, 404}
    finally:
        await mig_engine.dispose()
        await _cleanup_b3_and_all(migrator_db_url)


async def test_b3_lifecycle_generations_races_outage_bkk_tyo_and_catchup_db(
    app_db_url: str,
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B3-GEN/RACE/WORKER/CATCHUP-01: BKK/TYO, A->B->A, stale gen, outage, races, >limit."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b3_and_all(migrator_db_url)

    # Bangkok start: 2026-08-10 00:00:00 Asia/Bangkok == 2026-08-09T17:00:00Z!
    # At 2026-08-09T16:59:59Z, Tokyo is ALREADY 2026-08-10 01:59:59 JST, but Bangkok is 23:59:59!
    bkk_start = datetime(2026, 8, 9, 17, 0, 0, tzinfo=UTC)
    tyo_end = datetime(2026, 8, 14, 14, 59, 59, tzinfo=UTC)
    t0 = datetime(2026, 8, 1, 10, 0, 0, tzinfo=UTC)
    clock = _SettableClock(t0)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_sf = create_session_factory(worker_engine)

    try:
        with _running_ec_jwks() as (jwks, priv):
            app_settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(app_settings, clock=clock)
            tok = _sign_es256(
                priv,
                issuer=jwks.issuer,
                subject="pg-b3-worker-life",
                session_id="pg-b3-wl-sess",
                iat=t0,
                exp=t0 + timedelta(days=30),
            )
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="dev-b3-wl",
                    display_name="Worker Life User",
                )

                # 1. Create BKK->TYO trip & exercise A->B->A + stale LEASED gen1 resuming after gen3
                trip_bkk, _, v_bkk, _, _ = await _create_b3_planning_trip(
                    client,
                    tok,
                    now=t0,
                    prefix="bkk",
                    start_at_utc=bkk_start,
                    end_at_utc=tyo_end,
                )
                # Dispatch gen_a outbox into job_records and capture its job_id to simulate stale
                # LEASED gen1 resuming AFTER trip moves A -> B -> A!
                w_settings = load_worker_settings(
                    env_file=None,
                    database_enabled=True,
                    database_url=worker_db_url,
                    worker_enabled_schedules=(JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP,),
                    worker_catchup_page_limit=2,
                    worker_catchup_max_pages=2,
                    metrics_enabled=False,
                )
                w_rt = create_worker_runtime(w_settings, clock=clock)
                async with w_rt.lifespan() as res:
                    assert res.registry.registered_types() == PRODUCTION_WORKER_JOB_TYPES
                    assert await res.dispatcher.dispatch_batch() >= 1

                # Mutate boundary A -> B, then B -> A (each increments trip.version!)
                for step_label, new_start_iso in (
                    ("to-b", "2026-08-11T17:00:00Z"),
                    ("back-a", "2026-08-09T17:00:00Z"),
                ):
                    p = (
                        await client.post(
                            f"/api/v1/trips/{trip_bkk}/boundaries/preview",
                            json={"start_at_utc": new_start_iso},
                            headers={"Authorization": f"Bearer {tok}"},
                        )
                    ).json()
                    r_ap = await _post_cmd(
                        client,
                        tok,
                        op_id=f"bkk-{step_label}",
                        command_type="trip.update_boundaries",
                        entity_id=trip_bkk,
                        base_version=v_bkk,
                        now=t0,
                        protocol_version=3,
                        payload={
                            "start_at_utc": new_start_iso,
                            "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                            "preview_input_hash": p["preview_input_hash"],
                            "preview_token": p["preview_token"],
                        },
                    )
                    assert r_ap.status_code == 200, r_ap.text
                    v_bkk = int(r_ap.json()["version"])

                # Also mutate settings (unrelated version bump!) -> replaces valid lifecycle job!
                r_set = await _post_cmd(
                    client,
                    tok,
                    op_id="bkk-set-bump",
                    command_type="trip.settings.update",
                    entity_id=trip_bkk,
                    base_version=v_bkk,
                    now=t0,
                    protocol_version=3,
                    payload={"long_travel_minutes": 45},
                )
                assert r_set.status_code == 200
                v_bkk = int(r_set.json()["version"])

                # Simulate stale gen2 job still arriving at bkk_start + 10s -> MUST no-op!
                clock.set(
                    bkk_start - timedelta(seconds=1)
                )  # 16:59:59Z (Aug 10 in Tokyo, Aug 9 BKK)
                async with w_rt.lifespan() as res:
                    await w_rt.run_cycle()
                async with mig_engine.connect() as conn:
                    st_before = await conn.scalar(
                        text("SELECT status FROM public.trips WHERE id = :tid"),
                        {"tid": trip_bkk},
                    )
                    assert st_before == "PLANNING"  # Must NOT activate 1s before BKK start!

                # Advance to exact Bangkok start (17:00:00Z): stale gen2 no-ops, current gen wins!
                clock.set(bkk_start)
                # Re-insert a stale gen2 executable job to prove stale LEASED gen2 is a safe no-op!
                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("b3_stale_gen_test")
                ) as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO public.job_records "
                            "(id, job_type, dedup_key, payload_json, status, attempt_count, "
                            " max_attempts, available_at, created_at, updated_at) "
                            "VALUES (:id, :jt, :dk, CAST(:pl AS jsonb), 'PENDING', 0, 3, "
                            "        :now, :now, :now)"
                        ),
                        {
                            "id": uuid4(),
                            "jt": JOB_TRIP_LIFECYCLE_TRANSITION,
                            "dk": f"trip.lifecycle:{trip_bkk}:ACTIVE:stale-gen2",
                            "pl": json.dumps(
                                {
                                    "trip_id": str(trip_bkk),
                                    "expected_version": 2,
                                    "target_status": "ACTIVE",
                                }
                            ),
                            "now": bkk_start,
                        },
                    )
                    await uow.commit()

                async with w_rt.lifespan() as res:
                    await w_rt.run_cycle()

                async with mig_engine.connect() as conn:
                    row = (
                        await conn.execute(
                            text("SELECT status, version FROM public.trips WHERE id = :tid"),
                            {"tid": trip_bkk},
                        )
                    ).one()
                    assert row[0] == "ACTIVE"
                    assert row[1] == v_bkk + 1
                    v_bkk = int(row[1])
                    # Verify worker emitted canonical 20-key Trip v3 DTO in sync_changes!
                    sc_payload = await conn.scalar(
                        text(
                            "SELECT payload_json FROM public.sync_changes "
                            "WHERE entity_id = :tid AND entity_version = :ver"
                        ),
                        {"tid": trip_bkk, "ver": v_bkk},
                    )
                    assert set(sc_payload.keys()) == TRIP_V1_SYNC_KEYS | {
                        "previous_status",
                        "alert_settings",
                    }
                    assert sc_payload["alert_settings"]["long_travel_minutes"] == 45
                    # Verify follow-up COMPLETED job was atomically enqueued at gen=v_bkk!
                    comp_outbox = await conn.scalar(
                        text(
                            "SELECT dedup_key FROM public.outbox_messages "
                            "WHERE aggregate_id = :tid AND status = 'PENDING' "
                            "  AND event_type = 'trip.lifecycle.transition'"
                        ),
                        {"tid": str(trip_bkk)},
                    )
                    assert comp_outbox is not None and ":COMPLETED:" in comp_outbox
                    assert f":gen{v_bkk}" in comp_outbox

                # 2. Multi-day outage direct PLANNING -> COMPLETED + unrelated trip preserved +
                #    >limit fair catch-up progress (6 overdue trips, page_limit=2, max_pages=2)!
                outage_trips: list[UUID] = []
                for idx in range(6):
                    tid_o, _, _, _, _ = await _create_b3_planning_trip(
                        client,
                        tok,
                        now=bkk_start,
                        prefix=f"outage-{idx}",
                        start_at_utc=bkk_start + timedelta(days=1),
                        end_at_utc=bkk_start + timedelta(days=2),
                    )
                    outage_trips.append(tid_o)

                # Unrelated future trip with a pending reminder (MUST NOT be touched!)
                unrelated_tid, _, _, _, _ = await _create_b3_planning_trip(
                    client,
                    tok,
                    now=bkk_start,
                    prefix="unrelated",
                    start_at_utc=bkk_start + timedelta(days=20),
                    end_at_utc=bkk_start + timedelta(days=25),
                )
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="unrel-cl",
                        command_type="checklist.item.create",
                        entity_id=uuid4(),
                        now=bkk_start,
                        protocol_version=3,
                        payload={
                            "trip_id": str(unrelated_tid),
                            "title": "Keep Me",
                            "phase": "PACKING",
                            "due_date": "2026-08-29",
                        },
                    )
                ).status_code == 201

                # Jump clock 10 days forward (multi-day outage: all 6 outage_trips + bkk ended!)
                t_after_outage = bkk_start + timedelta(days=10)
                clock.set(t_after_outage)
                # Ensure catchup schedule is due now
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE public.job_schedules SET next_run_at = :now "
                            "WHERE schedule_key = 'trip.lifecycle.catchup_sweep'"
                        ),
                        {"now": t_after_outage},
                    )

                async with w_rt.lifespan() as res:
                    # Cycle 1: scheduler claims catchup -> processes 4 (2 pages x limit 2) +
                    # enqueues continuation job!
                    await w_rt.run_cycle()
                    # Cycle 2: continuation job drains remaining overdue trips!
                    await w_rt.run_cycle()

                async with mig_engine.connect() as conn:
                    status_rows = (
                        await conn.execute(
                            text("SELECT id, status FROM public.trips WHERE id = ANY(:ids)"),
                            {"ids": [*outage_trips, trip_bkk, unrelated_tid]},
                        )
                    ).all()
                    statuses: dict[UUID, str] = {r[0]: str(r[1]) for r in status_rows}
                    for tid_o in outage_trips:
                        assert statuses[tid_o] == "COMPLETED"
                    assert statuses[trip_bkk] == "COMPLETED"
                    assert statuses[unrelated_tid] == "PLANNING"
                    # Unrelated trip's pending checklist reminder is STILL PENDING!
                    unrel_rem = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.outbox_messages "
                            "WHERE status = 'PENDING' AND payload_json->>'trip_id' = :tid "
                            "  AND event_type = 'reminder.checklist.scheduled'"
                        ),
                        {"tid": str(unrelated_tid)},
                    )
                    assert unrel_rem == 1

                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("b3_verify_overdue_zero")
                ) as uow:
                    disc = await discover_due_trip_transitions(
                        uow.session, now=t_after_outage, limit=0
                    )
                    assert disc.total_overdue_count == 0

                # 3. Manual vs Worker race on same due trip -> exactly 1 committed transition,
                #    1 sync_change, and 1 transition audit event!
                t_race = t_after_outage + timedelta(days=5)
                clock.set(t_race)
                tok_race = _sign_es256(
                    priv,
                    issuer=jwks.issuer,
                    subject="pg-b3-worker-life",
                    session_id="pg-b3-wl-sess",
                    iat=t_race,
                    exp=t_race + timedelta(days=10),
                )
                race_tid, _, v_race, _, _ = await _create_b3_planning_trip(
                    client,
                    tok_race,
                    now=t_race,
                    prefix="race-mw",
                    start_at_utc=t_race + timedelta(hours=1),
                    end_at_utc=t_race + timedelta(days=3),
                )
                clock.set(t_race + timedelta(hours=1))
                w_race_rt = create_worker_runtime(w_settings, clock=clock)
                async with w_race_rt.lifespan() as res_race:
                    await res_race.dispatcher.dispatch_batch()
                    man_resp, _ = await asyncio.gather(
                        _post_cmd(
                            client,
                            tok_race,
                            op_id="race-mw-manual-act",
                            command_type="trip.activate",
                            entity_id=race_tid,
                            base_version=v_race,
                            now=t_race + timedelta(hours=1),
                            protocol_version=3,
                            payload={},
                        ),
                        w_race_rt.run_cycle(),
                    )
                assert man_resp.status_code in {200, 409}
                async with mig_engine.connect() as conn:
                    r_row = (
                        await conn.execute(
                            text("SELECT status, version FROM public.trips WHERE id = :tid"),
                            {"tid": race_tid},
                        )
                    ).one()
                    assert r_row == ("ACTIVE", v_race + 1)
                    sc_cnt = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.sync_changes "
                            "WHERE entity_id = :tid AND entity_version = :ver"
                        ),
                        {"tid": race_tid, "ver": v_race + 1},
                    )
                    assert sc_cnt == 1
                    aud_cnt = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.audit_events "
                            "WHERE target_id = :tid "
                            "  AND action IN ('trip.activated', 'trip.lifecycle.auto_transitioned')"
                        ),
                        {"tid": str(race_tid)},
                    )
                    assert aud_cnt == 1

                # 4. Cancel while lifecycle job already exists / stale LEASED job resumes ->
                #    cancelled trip is NEVER revived!
                can_tid, _, v_can, _, _ = await _create_b3_planning_trip(
                    client,
                    tok_race,
                    now=t_race + timedelta(hours=1),
                    prefix="race-cancel",
                    start_at_utc=t_race + timedelta(hours=2),
                    end_at_utc=t_race + timedelta(days=3),
                )
                r_can_prev = await client.post(
                    f"/api/v1/trips/{can_tid}/cancel/preview",
                    headers={"Authorization": f"Bearer {tok_race}"},
                )
                assert r_can_prev.status_code == 200
                r_can = await _post_cmd(
                    client,
                    tok_race,
                    op_id="race-cancel-apply",
                    command_type="trip.cancel",
                    entity_id=can_tid,
                    base_version=v_can,
                    now=t_race + timedelta(hours=1),
                    protocol_version=3,
                    payload={
                        "confirm_cancel": True,
                        "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                        "preview_input_hash": r_can_prev.json()["preview_input_hash"],
                        "preview_token": r_can_prev.json()["preview_token"],
                    },
                )
                assert r_can.status_code == 200, r_can.text
                # Simulate stale LEASED job resuming at start time after cancellation!
                clock.set(t_race + timedelta(hours=2))
                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("b3_cancel_revive_guard")
                ) as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO public.job_records "
                            "(id, job_type, dedup_key, payload_json, status, attempt_count, "
                            " max_attempts, available_at, created_at, updated_at) "
                            "VALUES (:id, :jt, :dk, CAST(:pl AS jsonb), 'PENDING', 0, 3, "
                            "        :now, :now, :now)"
                        ),
                        {
                            "id": uuid4(),
                            "jt": JOB_TRIP_LIFECYCLE_TRANSITION,
                            "dk": f"trip.lifecycle:{can_tid}:ACTIVE:stale-after-cancel",
                            "pl": json.dumps(
                                {
                                    "trip_id": str(can_tid),
                                    "expected_version": v_can,
                                    "target_status": "ACTIVE",
                                }
                            ),
                            "now": t_race + timedelta(hours=2),
                        },
                    )
                    await uow.commit()
                w_can_rt = create_worker_runtime(w_settings, clock=clock)
                async with w_can_rt.lifespan():
                    await w_can_rt.run_cycle()
                async with mig_engine.connect() as conn:
                    can_st = await conn.scalar(
                        text("SELECT status FROM public.trips WHERE id = :tid"),
                        {"tid": can_tid},
                    )
                    assert can_st == "CANCELLED"
    finally:
        await mig_engine.dispose()
        await worker_engine.dispose()
        await _cleanup_b3_and_all(migrator_db_url)


async def test_b3_enabled_schedules_maintenance_deferred_holds_and_rollback_db(
    app_db_url: str,
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B3-SCHED/DEFERRED/COMPACT/TZDB/RETENTION/OPS-01: All 4 real schedules, holds & CLI."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b3_and_all(migrator_db_url)

    t0 = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
    clock = _SettableClock(t0)
    sim_tz = _SimulatedTzProvider(tzdb_version="2026b-sim", bangkok_offset_hours=8)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_sf = create_session_factory(worker_engine)

    try:
        # --- 1. Seed 3 plans (> tzdb page_limit=2!), compaction rows, retention rows, deferred
        #        outbox intents + 1 unexpected unknown executable outbox event ---
        acct_id = uuid4()
        plan_ids: list[UUID] = []
        trip_ids: list[UUID] = []
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts "
                    "(id, issuer, external_subject, external_identity_hash, display_name) "
                    "VALUES (:id, 'https://b3-maint.local', 'sub-maint', 'hash-b3-maint', 'Maint')"
                ),
                {"id": acct_id},
            )
            for idx in range(3):
                tid = uuid4()
                pid = uuid4()
                sc = f"trip:{tid}"
                trip_ids.append(tid)
                plan_ids.append(pid)
                # Plan 0: Bangkok FIXED_LOCAL + FIXED_INSTANT (produces 2 findings under +08 sim!)
                # Plan 1: Tokyo FIXED_LOCAL (0 findings -> tests NO_FINDINGS checkpoint dedup!)
                # Plan 2: Bangkok FIXED_LOCAL (beyond page 1 limit=2 -> tests >limit continuation!)
                if idx == 0:
                    mat_events = [
                        {
                            "item_id": "bkk-dinner",
                            "title": "Secret User Dinner PII",
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-08-12",
                            "local_time": "19:00:00",
                            "iana_timezone": "Asia/Bangkok",
                            "utc_instant": "2026-08-12T12:00:00Z",
                            "offset_at_confirmation_seconds": 25200,
                            "fold": 0,
                            "disambiguation": "EARLIER",
                            "duration_minutes": 60,
                            "is_hard_booking": False,
                            "tzdb_version": "2026a",
                        },
                        {
                            "item_id": "bkk-flight",
                            "title": "Secret Flight PNR999",
                            "time_basis": "FIXED_INSTANT",
                            "local_date": "2026-08-12",
                            "local_time": "10:00:00",
                            "iana_timezone": "Asia/Bangkok",
                            "utc_instant": "2026-08-12T03:00:00Z",
                            "offset_at_confirmation_seconds": 25200,
                            "is_hard_booking": True,
                            "tzdb_version": "2026a",
                        },
                    ]
                elif idx == 1:
                    mat_events = [
                        {
                            "item_id": "tyo-museum",
                            "title": "Tokyo Museum",
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-08-12",
                            "local_time": "10:00:00",
                            "iana_timezone": "Asia/Tokyo",
                            "utc_instant": "2026-08-12T01:00:00Z",
                            "offset_at_confirmation_seconds": 32400,
                            "fold": 0,
                            "disambiguation": "EARLIER",
                            "duration_minutes": 60,
                            "is_hard_booking": False,
                            "tzdb_version": "2026a",
                        }
                    ]
                else:
                    mat_events = [
                        {
                            "item_id": "bkk-page2",
                            "title": "Page 2 Dinner",
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-08-13",
                            "local_time": "20:00:00",
                            "iana_timezone": "Asia/Bangkok",
                            "utc_instant": "2026-08-13T13:00:00Z",
                            "offset_at_confirmation_seconds": 25200,
                            "fold": 0,
                            "disambiguation": "EARLIER",
                            "duration_minutes": 60,
                            "is_hard_booking": False,
                            "tzdb_version": "2026a",
                        }
                    ]
                await conn.execute(
                    text(
                        "INSERT INTO public.trips "
                        "(id, scope_id, owner_account_id, title, destination_summary, mode, "
                        " status, base_currency, currency_registry_version, expected_travelers, "
                        " start_timezone, end_timezone, start_at_utc, end_at_utc, version, "
                        " created_at, updated_at) "
                        "VALUES (:tid, :sc, :aid, :title, 'Japan', 'SOLO', 'PLANNING', 'JPY', "
                        " 'iso4217-subset/v1', 1, 'Asia/Bangkok', 'Asia/Tokyo', :st, :en, 1, "
                        " :now, :now)"
                    ),
                    {
                        "tid": tid,
                        "sc": sc,
                        "aid": acct_id,
                        "title": f"TZ Plan Trip {idx}",
                        "st": t0 + timedelta(days=5),
                        "en": t0 + timedelta(days=10),
                        "now": t0,
                    },
                )
                await conn.execute(
                    text(
                        "INSERT INTO public.trip_memberships "
                        "(scope_id, account_id, trip_id, role, status, scope_version, key_epoch) "
                        "VALUES (:sc, :aid, :tid, 'OWNER', 'ACTIVE', 1, 1)"
                    ),
                    {"tid": tid, "sc": sc, "aid": acct_id},
                )
                await conn.execute(
                    text(
                        "INSERT INTO public.trip_plans "
                        "(id, trip_id, scope_id, owner_account_id, plan_revision, "
                        " plan_revision_id, rule_set_version, total_days, expected_travelers, "
                        " materialized_events_json, created_at, updated_at) "
                        "VALUES (:pid, :tid, :sc, :aid, 1, :prid, 'route-rules/v1', 5, 1, "
                        " CAST(:mat AS jsonb), :now, :now)"
                    ),
                    {
                        "pid": pid,
                        "tid": tid,
                        "sc": sc,
                        "aid": acct_id,
                        "prid": f"{pid}-rev-1",
                        "mat": json.dumps(mat_events),
                        "now": t0 + timedelta(seconds=idx),
                    },
                )

            # Compaction fixtures: 1 old UPSERT (60d old) + 1 old TOMBSTONE (kept!) committed
            # BEFORE fresh live rows, plus 1 late-committing backdated row committed AFTER!
            await conn.execute(
                text(
                    "INSERT INTO public.sync_changes "
                    "(scope_id, entity_type, entity_id, change_type, entity_version, "
                    " origin_operation_id, payload_json, occurred_at) "
                    "VALUES "
                    "(:sc, 'trip', :e1, 'UPSERT', 1, 'op-old-1', '{}'::jsonb, :old), "
                    "(:sc, 'trip', :e2, 'TOMBSTONE', 2, 'op-old-tomb', '{}'::jsonb, :old)"
                ),
                {
                    "sc": f"trip:{trip_ids[0]}",
                    "e1": uuid4(),
                    "e2": uuid4(),
                    "old": t0 - timedelta(days=60),
                },
            )

        # Fresh row in a separate committed transaction (defines min_retained_live_xid!)
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.sync_changes "
                    "(scope_id, entity_type, entity_id, change_type, entity_version, "
                    " origin_operation_id, payload_json, occurred_at) "
                    "VALUES (:sc, 'trip', :e3, 'UPSERT', 1, 'op-fresh-1', '{}'::jsonb, :now)"
                ),
                {"sc": f"trip:{trip_ids[0]}", "e3": uuid4(), "now": t0},
            )

        # Late-committing backdated row (occurred_at 60d old, commit_xid > min_retained_live_xid!)
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.sync_changes "
                    "(scope_id, entity_type, entity_id, change_type, entity_version, "
                    " origin_operation_id, payload_json, occurred_at) "
                    "VALUES (:sc, 'trip', :e4, 'UPSERT', 1, 'op-late-backdated', '{}'::jsonb, :old)"
                ),
                {
                    "sc": f"trip:{trip_ids[0]}",
                    "e4": uuid4(),
                    "old": t0 - timedelta(days=60),
                },
            )

        # Operational retention fixtures (exact idempotency_records schema):
        # - 1 expired idempotency (>180d) -> PURGED
        # - 1 valid idempotency (<180d) -> PRESERVED
        # - 1 old SUCCEEDED job (45d old) -> PURGED
        # - 1 old DEAD_LETTER job (45d old) + FK-referenced outbox -> PRESERVED!
        async with mig_engine.begin() as conn:
            old_45d = t0 - timedelta(days=45)
            await conn.execute(
                text(
                    "INSERT INTO public.idempotency_records "
                    "(id, actor_id, operation_id, command_type, schema_version, payload_hash, "
                    " fingerprint_hash, status, response_status_code, response_payload, "
                    " created_at, updated_at, completed_at, expires_at) VALUES "
                    "(:id1, 'acct:exp', 'op-exp', 'trip.create', '1', :fp1, :fp1, 'COMPLETED', "
                    " 201, '{}'::jsonb, :c1, :c1, :c1, :e1), "
                    "(:id2, 'acct:keep', 'op-keep', 'trip.create', '1', :fp2, :fp2, 'COMPLETED', "
                    " 201, '{}'::jsonb, :now, :now, :now, :e2)"
                ),
                {
                    "id1": uuid4(),
                    "id2": uuid4(),
                    "fp1": "a" * 64,
                    "fp2": "b" * 64,
                    "c1": t0 - timedelta(days=200),
                    "e1": t0 - timedelta(days=1),
                    "now": t0,
                    "e2": t0 + timedelta(days=180),
                },
            )
            dlq_outbox_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO public.outbox_messages "
                    "(id, event_type, dedup_key, aggregate_type, aggregate_id, payload_json, "
                    " status, available_at, created_at, dispatched_at) "
                    "VALUES (:oid, 'test.fk.keep', 'dk-fk-keep', 'trip', :tid, '{}'::jsonb, "
                    " 'DISPATCHED', :old, :old, :old)"
                ),
                {"oid": dlq_outbox_id, "tid": str(trip_ids[0]), "old": old_45d},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.job_records "
                    "(id, job_type, dedup_key, source_outbox_id, payload_json, status, "
                    " attempt_count, max_attempts, available_at, created_at, updated_at, "
                    " completed_at, dead_lettered_at) VALUES "
                    "(:j1, 'sync.changes.compact', 'dk-old-ok', NULL, '{}'::jsonb, 'SUCCEEDED', "
                    " 1, 8, :old, :old, :old, :old, NULL), "
                    "(:j2, 'test.fk.keep', 'dk-old-dlq', :oid, '{}'::jsonb, 'DEAD_LETTER', "
                    " 8, 8, :old, :old, :old, NULL, :old)"
                ),
                {"j1": uuid4(), "j2": uuid4(), "oid": dlq_outbox_id, "old": old_45d},
            )

            # Set all 4 canonical schedules due right now!
            await conn.execute(
                text("UPDATE public.job_schedules SET next_run_at = :now"),
                {"now": t0},
            )

        # Enqueue all 6 declared deferred R1.3 event types + 1 unexpected unknown executable event
        ow = OutboxWriter(clock)
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b3_seed_deferred")
        ) as uow:
            for ev_type in sorted(DEFERRED_OUTBOX_EVENT_TYPES):
                await ow.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        aggregate_type="trip",
                        aggregate_id=str(trip_ids[0]),
                        event_type=ev_type,
                        dedup_key=f"b3-hold:{ev_type}",
                        payload={"trip_id": str(trip_ids[0])},
                        available_at=t0 - timedelta(minutes=5),
                    ),
                )
            await ow.enqueue(
                uow.session,
                OutboxMessageInput(
                    aggregate_type="trip",
                    aggregate_id=str(trip_ids[0]),
                    event_type="rogue.unknown.executable",
                    dedup_key="b3-unknown-exec",
                    payload={"trip_id": str(trip_ids[0])},
                    available_at=t0 - timedelta(minutes=1),
                ),
            )
            await uow.commit()

        # --- 2. Run default-enabled B3 worker runtime across all 4 real schedules! ---
        metrics = WorkerMetrics()
        w_settings = load_worker_settings(
            env_file=None,
            database_enabled=True,
            database_url=worker_db_url,
            worker_batch_size=10,
            worker_tzdb_page_limit=2,
            worker_tzdb_max_pages=1,  # Forces >limit continuation for Plan 2!
            worker_operator_allowlist=("ops-b3",),
            worker_operator_identity="ops-b3",
            metrics_enabled=False,
        )
        runtime = create_worker_runtime(
            w_settings, clock=clock, metrics=metrics, tz_provider=sim_tz
        )

        async with runtime.lifespan() as resources:
            assert resources.registry.registered_types() == PRODUCTION_WORKER_JOB_TYPES
            # Confirm all 4 canonical schedules are enabled automatically!
            async with SqlAlchemyUnitOfWork(
                worker_sf, actor_context=DbActorContext.system("b3_sched_check")
            ) as uow:
                sched_rows = (
                    await uow.session.scalars(
                        select(JobScheduleModel).order_by(JobScheduleModel.schedule_key.asc())
                    )
                ).all()
                assert {r.schedule_key for r in sched_rows if r.enabled} == set(
                    CANONICAL_WORKER_SCHEDULES
                )

            # Two concurrent replicas tick scheduler -> coalesces to 1 job per schedule (4 total)!
            sched_b = PeriodicJobScheduler(
                worker_sf,
                clock=clock,
                worker_id="replica-b",
                batch_size=10,
            )
            c1, c2 = await asyncio.gather(
                resources.scheduler.tick(),
                sched_b.tick(),
            )
            assert c1 + c2 == 4

            # Capture next_run_at after scheduling; verify restart preserves next_run_at!
            async with SqlAlchemyUnitOfWork(
                worker_sf, actor_context=DbActorContext.system("b3_next_run_check")
            ) as uow:
                saved_next_runs = {
                    r.schedule_key: r.next_run_at
                    for r in (await uow.session.scalars(select(JobScheduleModel))).all()
                }

            # Run cycles: cycle 1 runs all 4 schedules + rogue unknown event; cycle 2 runs tzdb
            # continuation for Plan 2!
            await runtime.run_cycle()
            await runtime.run_cycle()

        # Restart a second worker instance -> verify next_run_at was preserved idempotently!
        runtime_restart = create_worker_runtime(w_settings, clock=clock, tz_provider=sim_tz)
        async with (
            runtime_restart.lifespan(),
            SqlAlchemyUnitOfWork(
                worker_sf, actor_context=DbActorContext.system("b3_restart_check")
            ) as uow,
        ):
            after_restart_runs = {
                r.schedule_key: r.next_run_at
                for r in (await uow.session.scalars(select(JobScheduleModel))).all()
            }
            assert after_restart_runs == saved_next_runs

        # --- 3. Verify EVERY B3-DEFERRED, B3-COMPACT, B3-TZDB, and B3-RETENTION outcome! ---
        async with mig_engine.connect() as conn:
            # 3a. Deferred R1.3 intents stayed PENDING in outbox (never dispatched, 0 DLQ);
            #     unexpected rogue.unknown.executable was dispatched and quarantined UNKNOWN_HANDLER
            held_rows = (
                await conn.execute(
                    text(
                        "SELECT event_type, status FROM public.outbox_messages "
                        "WHERE dedup_key LIKE 'b3-hold:%'"
                    )
                )
            ).all()
            assert len(held_rows) == len(DEFERRED_OUTBOX_EVENT_TYPES)
            assert all(str(r[1]) == "PENDING" for r in held_rows)
            for ev_type in DEFERRED_OUTBOX_EVENT_TYPES:
                assert metrics.outbox_pending_messages.labels(event_type=ev_type)._value.get() == 0
                assert (
                    metrics.outbox_deferred_held_messages.labels(event_type=ev_type)._value.get()
                    >= 1
                )

            rogue_job = (
                await conn.execute(
                    text(
                        "SELECT status, last_error_code FROM public.job_records "
                        "WHERE dedup_key = 'b3-unknown-exec'"
                    )
                )
            ).one()
            assert rogue_job == ("DEAD_LETTER", "UNKNOWN_HANDLER")

            # 3b. Compaction deleted old UPSERT, kept TOMBSTONE, fresh row & late-backdated row!
            rem_ops = {
                str(r[0])
                for r in (
                    await conn.execute(text("SELECT origin_operation_id FROM public.sync_changes"))
                ).all()
            }
            assert "op-old-1" not in rem_ops
            assert "op-old-tomb" in rem_ops
            assert "op-fresh-1" in rem_ops
            assert "op-late-backdated" in rem_ops

            # Prove active-XID safe_xmin guard: hold an open writing XID, insert an aged row AFTER
            # it with a newer commit_xid, run compaction directly -> aged row is PROTECTED until
            # the active XID finishes!
            async with mig_engine.connect() as holder_conn:
                holder_tx = await holder_conn.begin()
                try:
                    await holder_conn.execute(text("SELECT pg_current_xact_id()"))
                    async with mig_engine.begin() as writer_conn:
                        await writer_conn.execute(
                            text(
                                "INSERT INTO public.sync_changes "
                                "(scope_id, entity_type, entity_id, change_type, entity_version, "
                                " origin_operation_id, payload_json, occurred_at) "
                                "VALUES (:sc, 'trip', :eid, 'UPSERT', 1, 'op-held-by-xmin', "
                                " '{}'::jsonb, :old)"
                            ),
                            {
                                "sc": f"trip:{trip_ids[0]}",
                                "eid": uuid4(),
                                "old": t0 - timedelta(days=90),
                            },
                        )
                    async with SqlAlchemyUnitOfWork(
                        worker_sf, actor_context=DbActorContext.system("b3_xmin_guard")
                    ) as uow:
                        await uow.session.execute(
                            text("SELECT * FROM public.worker_compact_sync_changes(:cutoff)"),
                            {"cutoff": t0 - timedelta(days=30)},
                        )
                        await uow.commit()
                    held_cnt = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.sync_changes "
                            "WHERE origin_operation_id = 'op-held-by-xmin'"
                        )
                    )
                    assert held_cnt == 1
                finally:
                    await holder_tx.rollback()

            # Prove v1/v2/v3 410 SYNC_CURSOR_EXPIRED + snapshot recovery after compaction!
            with _running_ec_jwks() as (jwks_c, priv_c):
                app_c = create_app(
                    load_app_settings(
                        env_file=None,
                        database_enabled=True,
                        database_url=app_db_url,
                        auth_enabled=True,
                        auth_issuer=jwks_c.issuer,
                        auth_audience=("authenticated",),
                        auth_jwks_url=jwks_c.jwks_url,
                        auth_algorithms=(AuthAlgorithm.ES256,),
                    ),
                    clock=clock,
                )
                tok_c = _sign_es256(
                    priv_c,
                    issuer=jwks_c.issuer,
                    subject="sub-maint",
                    session_id="sess-maint-comp",
                    iat=t0,
                    exp=t0 + timedelta(hours=2),
                )
                async with (
                    app_c.router.lifespan_context(app_c),
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app_c),
                        base_url="http://testserver",
                    ) as c_client,
                ):
                    await _bootstrap_user(
                        c_client,
                        token=tok_c,
                        device_id="dev-b3-comp",
                        display_name="Comp User",
                    )
                    for pv, stale_cursor in ((1, "1:1"), (2, "v2:1:1"), (3, "v3:1:1")):
                        r_410 = await c_client.get(
                            f"/api/v1/sync/changes?protocol_version={pv}&cursor={stale_cursor}"
                            "&limit=10",
                            headers={"Authorization": f"Bearer {tok_c}"},
                        )
                        assert r_410.status_code == 410, r_410.text
                        assert r_410.json()["code"] == "SYNC_CURSOR_EXPIRED"
                        r_rec = await c_client.get(
                            f"/api/v1/sync/snapshot?protocol_version={pv}",
                            headers={"Authorization": f"Bearer {tok_c}"},
                        )
                        assert r_rec.status_code == 200, r_rec.text

            # 3c. TZDB audit: all 3 plans checkpointed (Plan 0=2 findings, Plan 1=0 NO_FINDINGS,
            #     Plan 2=1 finding via continuation!), source trip_plans 100% UNMUTATED,
            #     3 deferred review intents enqueued with zero raw user titles/PII!
            cp_rows = {
                r[0]: (str(r[1]), int(r[2]))
                for r in (
                    await conn.execute(
                        text(
                            "SELECT plan_id, outcome, finding_count "
                            "FROM public.tzdb_audit_checkpoints "
                            "WHERE audited_tzdb_version = '2026b-sim'"
                        )
                    )
                ).all()
            }
            assert cp_rows[plan_ids[0]] == ("FINDINGS_RECORDED", 2)
            assert cp_rows[plan_ids[1]] == ("NO_FINDINGS", 0)
            assert cp_rows[plan_ids[2]] == ("FINDINGS_RECORDED", 1)

            # Non-destructive proof: Plan 0 still has original tzdb_version='2026a' & rev 1!
            p0_rev, p0_mat = (
                await conn.execute(
                    text(
                        "SELECT plan_revision, materialized_events_json "
                        "FROM public.trip_plans WHERE id = :pid"
                    ),
                    {"pid": plan_ids[0]},
                )
            ).one()
            assert p0_rev == 1
            assert isinstance(p0_mat, list)
            assert all(ev["tzdb_version"] == "2026a" for ev in p0_mat)

            tz_outbox = (
                await conn.execute(
                    text(
                        "SELECT dedup_key, payload_json FROM public.outbox_messages "
                        "WHERE event_type = 'temporal.tzdb_upgrade.review_required' "
                        "  AND dedup_key LIKE 'tzdb.audit:%'"
                    )
                )
            ).all()
            assert len(tz_outbox) == 3
            for _dk, pl in tz_outbox:
                serialized = json.dumps(pl)
                assert "Secret User Dinner PII" not in serialized
                assert "PNR999" not in serialized

            # Idempotent re-run of tzdb audit produces ZERO duplicate checkpoints/outbox/audits!
            async with SqlAlchemyUnitOfWork(
                worker_sf, actor_context=DbActorContext.system("b3_tz_rerun")
            ) as uow:
                await uow.session.execute(
                    text(
                        "INSERT INTO public.job_records "
                        "(id, job_type, dedup_key, payload_json, status, attempt_count, "
                        " max_attempts, available_at, created_at, updated_at) "
                        "VALUES (:id, :jt, 'b3-tz-rerun', '{}'::jsonb, 'PENDING', 0, 3, "
                        " :now, :now, :now)"
                    ),
                    {"id": uuid4(), "jt": JOB_TEMPORAL_TZDB_UPGRADE_AUDIT, "now": t0},
                )
                await uow.commit()
            rt_rerun = create_worker_runtime(w_settings, clock=clock, tz_provider=sim_tz)
            async with rt_rerun.lifespan():
                await rt_rerun.run_cycle()
            assert (
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM public.outbox_messages "
                        "WHERE event_type = 'temporal.tzdb_upgrade.review_required' "
                        "  AND dedup_key LIKE 'tzdb.audit:%'"
                    )
                )
                == 3
            )

            # Superseded-plan guard: bump Plan 0 from rev 1 -> rev 2 while another TZDB audit
            # discovers rev 2 -> simulate superseding rev 2 -> rev 3 mid-audit so rev 2 is NOT
            # checkpointed and rev 3 IS cleanly audited on the next pass!
            async with mig_engine.begin() as uconn:
                await uconn.execute(
                    text(
                        "UPDATE public.trip_plans SET plan_revision = 2, "
                        "plan_revision_id = :prid, updated_at = :ts WHERE id = :pid"
                    ),
                    {
                        "pid": plan_ids[0],
                        "prid": f"{plan_ids[0]}-rev-2",
                        "ts": t0 + timedelta(minutes=1),
                    },
                )
            async with SqlAlchemyUnitOfWork(
                worker_sf, actor_context=DbActorContext.system("b3_tz_sup")
            ) as uow:
                await uow.session.execute(
                    text(
                        "INSERT INTO public.job_records "
                        "(id, job_type, dedup_key, payload_json, status, attempt_count, "
                        " max_attempts, available_at, created_at, updated_at) "
                        "VALUES (:id, :jt, 'b3-tz-superseded', '{}'::jsonb, 'PENDING', 0, 3, "
                        " :now, :now, :now)"
                    ),
                    {"id": uuid4(), "jt": JOB_TEMPORAL_TZDB_UPGRADE_AUDIT, "now": t0},
                )
                await uow.commit()

            class _SupersedingTzProvider(_SimulatedTzProvider):
                def __init__(self) -> None:
                    super().__init__(tzdb_version="2026b-sim", bangkok_offset_hours=8)
                    self.bumped = False

                def get_tzinfo(self, iana_timezone: str) -> tzinfo:
                    if not self.bumped:
                        self.bumped = True
                        sync_e = create_engine(migrator_db_url)
                        try:
                            with sync_e.begin() as sc:
                                sc.execute(
                                    text(
                                        "UPDATE public.trip_plans SET plan_revision = 3, "
                                        "plan_revision_id = :prid, updated_at = :ts "
                                        "WHERE id = :pid AND plan_revision = 2"
                                    ),
                                    {
                                        "pid": plan_ids[0],
                                        "prid": f"{plan_ids[0]}-rev-3",
                                        "ts": t0 + timedelta(minutes=2),
                                    },
                                )
                        finally:
                            sync_e.dispose()
                    return super().get_tzinfo(iana_timezone)

            rt_sup = create_worker_runtime(
                w_settings, clock=clock, tz_provider=_SupersedingTzProvider()
            )
            async with rt_sup.lifespan():
                await rt_sup.run_cycle()  # rev 2 superseded mid-audit -> skipped + continuation
                await rt_sup.run_cycle()  # continuation audits rev 3 cleanly!

            sup_revs = {
                int(r[0])
                for r in (
                    await conn.execute(
                        text(
                            "SELECT plan_revision FROM public.tzdb_audit_checkpoints "
                            "WHERE plan_id = :pid AND audited_tzdb_version = '2026b-sim'"
                        ),
                        {"pid": plan_ids[0]},
                    )
                ).all()
            }
            assert sup_revs == {1, 3}  # rev 2 was NEVER checkpointed; rev 3 succeeded!
            rev2_outbox = await conn.scalar(
                text("SELECT count(*) FROM public.outbox_messages WHERE dedup_key LIKE :pat"),
                {"pat": f"tzdb.audit:{plan_ids[0]}:rev2:%"},
            )
            assert rev2_outbox == 0

            # 3d. Operational retention purged expired >180d idempotency & old SUCCEEDED job,
            #     preserved <180d idempotency, DEAD_LETTER job, FK outbox, domain trips & audit!
            idem_ops = {
                str(r[0])
                for r in (
                    await conn.execute(text("SELECT operation_id FROM public.idempotency_records"))
                ).all()
            }
            assert "op-exp" not in idem_ops
            assert "op-keep" in idem_ops

            assert (
                await conn.scalar(
                    text("SELECT count(*) FROM public.job_records WHERE dedup_key = 'dk-old-ok'")
                )
                == 0
            )
            assert (
                await conn.scalar(
                    text("SELECT count(*) FROM public.job_records WHERE dedup_key = 'dk-old-dlq'")
                )
                == 1
            )
            assert (
                await conn.scalar(
                    text(
                        "SELECT count(*) FROM public.outbox_messages WHERE dedup_key = 'dk-fk-keep'"
                    )
                )
                == 1
            )
            assert await conn.scalar(text("SELECT count(*) FROM public.trips")) == 3

        # --- 4. Audited Schedule Pause / Resume CLI (`travel-partner-worker schedules`) ---
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        rc_list = await run_worker_cli_async(
            ["schedules", "list"],
            settings=w_settings,
            clock=clock,
            stdout=out_buf,
            stderr=err_buf,
        )
        assert rc_list == 0, err_buf.getvalue()
        assert json.loads(out_buf.getvalue())["count"] == 4

        out_buf = io.StringIO()
        rc_pause = await run_worker_cli_async(
            [
                "schedules",
                "pause",
                JOB_SYNC_CHANGES_COMPACT,
                "--reason",
                "Controlled rollback test",
            ],
            settings=w_settings,
            clock=clock,
            stdout=out_buf,
            stderr=err_buf,
        )
        assert rc_pause == 0, err_buf.getvalue()
        paused_json = json.loads(out_buf.getvalue())
        assert paused_json["enabled"] is False
        assert paused_json["next_run_at"] == saved_next_runs[JOB_SYNC_CHANGES_COMPACT].isoformat()

        # Verify immutable audit_events row recorded for schedule pause!
        async with mig_engine.connect() as conn:
            audit_cnt = await conn.scalar(
                text(
                    "SELECT count(*) FROM public.audit_events "
                    "WHERE action = 'worker.schedule.paused' "
                    "  AND target_id = :sk"
                ),
                {"sk": JOB_SYNC_CHANGES_COMPACT},
            )
            assert audit_cnt == 1

        # Unauthorized CLI call (blank allowlist) fails closed (exit 2)!
        unauth_ws = load_worker_settings(
            env_file=None,
            database_enabled=True,
            database_url=worker_db_url,
            metrics_enabled=False,
        )
        rc_deny = await run_worker_cli_async(
            ["schedules", "pause", JOB_SYNC_CHANGES_COMPACT, "--reason", "Unauthorized"],
            settings=unauth_ws,
            clock=clock,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        assert rc_deny == 2
        assert JOB_RETENTION_PURGE_OPERATIONAL in PRODUCTION_WORKER_JOB_TYPES
        assert JOB_TEMPORAL_TZDB_UPGRADE_AUDIT in PRODUCTION_WORKER_JOB_TYPES
    finally:
        await mig_engine.dispose()
        await worker_engine.dispose()
        await _cleanup_b3_and_all(migrator_db_url)


@pytest.mark.asyncio
async def test_b3_f1_f2_f3_real_pg17_remediation_regressions(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Real PG17 end-to-end regressions closing review findings B3-F1, B3-F2, and B3-F3."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b3_and_all(migrator_db_url)

    t0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    clock = _SettableClock(t0)
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )

    try:
        with _running_ec_jwks() as (jwks, priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(settings, clock=clock)
            sess_a = "pg-b3-fix-sess"

            def _tok(ts: datetime) -> str:
                return _sign_es256(
                    priv,
                    issuer=jwks.issuer,
                    subject="pg-b3-fix-user",
                    session_id=sess_a,
                    iat=ts,
                    exp=ts + timedelta(hours=2),
                )

            tok = _tok(t0)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client, token=tok, device_id="dev-b3-fix", display_name="Fix User"
                )

                # --- B3-F1: Real PG17 UNIQUE(dedup_key) round-trip after TRASH restore ---
                f1_trip_id, _f1_plan_id, v_f1_trip, _, f1_leg = await _create_b3_planning_trip(
                    client,
                    tok,
                    now=t0,
                    prefix="f1pg",
                    start_at_utc=datetime(2026, 12, 18, 0, 0, 0, tzinfo=UTC),
                    end_at_utc=datetime(2026, 12, 23, 0, 0, 0, tzinfo=UTC),
                )
                cl_id = uuid4()
                r_cl = await _post_cmd(
                    client,
                    tok,
                    op_id="f1pg-cl-1",
                    command_type="checklist.item.create",
                    entity_id=cl_id,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "trip_id": str(f1_trip_id),
                        "title": "Check Passport",
                        "phase": "DOCUMENTS",
                        "due_date": "2026-12-19",
                    },
                )
                assert r_cl.status_code == 201, r_cl.text
                v_cl = int(r_cl.json()["version"])

                bk_f1_id = uuid4()
                r_bk1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f1pg-bk-1",
                    command_type="booking.upsert",
                    entity_id=bk_f1_id,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "trip_id": str(f1_trip_id),
                        "booking_key": "bk-f1pg",
                        "title": "Narita Express",
                        "is_hard_booking": True,
                        "target_kind": "LEG",
                        "target_id": f1_leg,
                        "scheduled_day": 2,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-12-20T01:00:00Z",
                        "end_utc": "2026-12-20T02:30:00Z",
                        "iana_timezone": "Asia/Tokyo",
                        "free_cancellation_deadline_utc": "2026-12-19T01:00:00Z",
                    },
                )
                assert r_bk1.status_code == 201, r_bk1.text
                v_bk1 = int(r_bk1.json()["version"])

                r_del1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f1pg-del-1",
                    command_type="trip.delete",
                    entity_id=f1_trip_id,
                    base_version=v_f1_trip,
                    now=t0,
                    protocol_version=3,
                    payload={},
                )
                assert r_del1.status_code == 200, r_del1.text
                v_f1_trip = int(r_del1.json()["version"])

                r_res1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f1pg-res-1",
                    command_type="trip.restore",
                    entity_id=f1_trip_id,
                    base_version=v_f1_trip,
                    now=t0,
                    protocol_version=3,
                    payload={"restore_kind": "TRASH"},
                )
                assert r_res1.status_code == 200, r_res1.text
                v_f1_trip = int(r_res1.json()["version"])
                assert v_f1_trip == 4

                # Idempotent replay of trip.restore produces zero duplicate outbox rows!
                r_res1_rep = await _post_cmd(
                    client,
                    tok,
                    op_id="f1pg-res-1",
                    command_type="trip.restore",
                    entity_id=f1_trip_id,
                    base_version=v_f1_trip - 1,
                    now=t0,
                    protocol_version=3,
                    payload={"restore_kind": "TRASH"},
                )
                assert r_res1_rep.status_code == 200

                # Exact reviewer repro: v2 Dec 20 -> v3 -> v4 -> v5 back to Dec 19!
                for tag, patch in (
                    ("v2", {"due_date": "2026-12-20"}),
                    ("v3", {"title": "Check Passport + Visa"}),
                    ("v4", {"title": "Check Passport + Visa + Copies"}),
                    ("v5", {"due_date": "2026-12-19"}),
                ):
                    r_u = await _post_cmd(
                        client,
                        tok,
                        op_id=f"f1pg-cl-{tag}",
                        command_type="checklist.item.update",
                        entity_id=cl_id,
                        base_version=v_cl,
                        now=t0,
                        protocol_version=3,
                        payload=patch,
                    )
                    assert r_u.status_code == 200, r_u.text
                    v_cl = int(r_u.json()["version"])
                assert v_cl == 5

                for tag, s_iso, dl_iso in (
                    ("v2", "2026-12-21T01:00:00Z", "2026-12-20T01:00:00Z"),
                    ("v3", "2026-12-21T02:00:00Z", "2026-12-20T02:00:00Z"),
                    ("v4", "2026-12-21T03:00:00Z", "2026-12-20T03:00:00Z"),
                    ("v5", "2026-12-20T01:00:00Z", "2026-12-19T01:00:00Z"),
                ):
                    r_bu = await _post_cmd(
                        client,
                        tok,
                        op_id=f"f1pg-bk-{tag}",
                        command_type="booking.upsert",
                        entity_id=bk_f1_id,
                        base_version=v_bk1,
                        now=t0,
                        protocol_version=3,
                        payload={
                            "trip_id": str(f1_trip_id),
                            "booking_key": "bk-f1pg",
                            "title": "Narita Express",
                            "is_hard_booking": True,
                            "target_kind": "LEG",
                            "target_id": f1_leg,
                            "scheduled_day": 2,
                            "time_basis": "FIXED_INSTANT",
                            "start_utc": s_iso,
                            "end_utc": "2026-12-22T02:30:00Z",
                            "iana_timezone": "Asia/Tokyo",
                            "free_cancellation_deadline_utc": dl_iso,
                        },
                    )
                    assert r_bu.status_code == 200, r_bu.text
                    v_bk1 = int(r_bu.json()["version"])
                assert v_bk1 == 5

                async with mig_engine.connect() as conn:
                    cl_pending: list[str] = [
                        str(r[0])
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT dedup_key FROM public.outbox_messages "
                                    "WHERE aggregate_id = :aid AND status = 'PENDING' "
                                    "  AND event_type = 'reminder.checklist.scheduled'"
                                ),
                                {"aid": str(cl_id)},
                            )
                        ).all()
                    ]
                    assert len(cl_pending) == 1
                    assert ":local_hook:" in cl_pending[0]
                    assert cl_pending[0].endswith("2026-12-19T09:00:00Z:gen5")

                    bk_pending: list[str] = [
                        str(r[0])
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT dedup_key FROM public.outbox_messages "
                                    "WHERE aggregate_id = :aid AND status = 'PENDING' "
                                    "  AND event_type = 'reminder.booking.changed'"
                                ),
                                {"aid": str(bk_f1_id)},
                            )
                        ).all()
                    ]
                    assert len(bk_pending) == 2
                    assert all(":local_hook:" in dk and dk.endswith(":gen5") for dk in bk_pending)

                # --- B3-F3: Real PG17 boundary shift + wishlist + materialized_events cleanup ---
                f3_trip_id, f3_plan_id, v_f3_trip, _, f3_leg = await _create_b3_planning_trip(
                    client,
                    tok,
                    now=t0,
                    prefix="f3pg",
                    start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                    end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
                )
                # Create manual place + wishlist item assigned to Day-1 flex item
                place_id = uuid4()
                r_pl = await _post_cmd(
                    client,
                    tok,
                    op_id="f3pg-place",
                    command_type="place.create_manual",
                    entity_id=place_id,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "trip_id": str(f3_trip_id),
                        "display_name": "Sensoji Temple",
                        "city": "Tokyo",
                        "country_code": "JP",
                        "category": "attraction",
                        "latitude": 35.7148,
                        "longitude": 139.7967,
                    },
                )
                assert r_pl.status_code == 201, r_pl.text
                wl_id = uuid4()
                r_wl = await _post_cmd(
                    client,
                    tok,
                    op_id="f3pg-wl",
                    command_type="wishlist.upsert",
                    entity_id=wl_id,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "trip_id": str(f3_trip_id),
                        "place_id": str(place_id),
                        "priority": "MUST_GO",
                        "leg_assignments": {f3_leg: "UNSCHEDULED"},
                    },
                )
                assert r_wl.status_code == 201, r_wl.text

                flex_id = uuid4()
                r_flex = await _post_cmd(
                    client,
                    tok,
                    op_id="f3pg-flex",
                    command_type="schedule.item.create",
                    entity_id=flex_id,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "trip_id": str(f3_trip_id),
                        "item_key": "dated-flex",
                        "title": "Sensoji Evening",
                        "kind": "SINGLE_PLACE",
                        "fixity": "FLEXIBLE",
                        "leg_key": f3_leg,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-15",
                        "local_time": "16:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "place_id": str(place_id),
                    },
                )
                assert r_flex.status_code == 201, r_flex.text

                stay_id = uuid4()
                r_stay = await _post_cmd(
                    client,
                    tok,
                    op_id="f3pg-stay",
                    command_type="schedule.item.create",
                    entity_id=stay_id,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "trip_id": str(f3_trip_id),
                        "item_key": "dated-stay",
                        "title": "Day 3 Cafe",
                        "kind": "FREE_REST",
                        "fixity": "FLEXIBLE",
                        "leg_key": f3_leg,
                        "day_index": 3,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-17",
                        "local_time": "11:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    },
                )
                assert r_stay.status_code == 201, r_stay.text
                v_plan_f3 = next(
                    a["committed_version"]
                    for a in r_stay.json()["affected_entities"]
                    if a["entity_type"] == "trip_plan"
                )

                r_mp = await client.post(
                    f"/api/v1/trips/{f3_trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-12-15"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_mp.status_code == 200, r_mp.text
                mp = r_mp.json()
                r_ma = await _post_cmd(
                    client,
                    tok,
                    op_id="f3pg-mat",
                    command_type="plan.dates.materialize",
                    entity_id=f3_plan_id,
                    base_version=v_plan_f3,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "trip_start_date": "2026-12-15",
                        "rule_set_version": mp["rule_set_version"],
                        "preview_input_hash": mp["preview_input_hash"],
                        "preview_token": mp["preview_token"],
                        "resolutions": {},
                    },
                )
                assert r_ma.status_code == 200, r_ma.text
                v_f3_trip = next(
                    a["committed_version"]
                    for a in r_ma.json()["affected_entities"]
                    if a["entity_type"] == "trip"
                )

                r_bp = await client.post(
                    f"/api/v1/trips/{f3_trip_id}/boundaries/preview",
                    json={"start_at_utc": "2026-12-16T07:00:00Z"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_bp.status_code == 200, r_bp.text
                bp = r_bp.json()
                assert bp["requires_schedule_item_decision"] is True
                assert str(flex_id) in bp["out_of_range_schedule_item_ids"]
                assert "dated-flex" in bp["affected_materialized_event_ids"]

                # Without decision -> 422 with zero PG writes!
                r_fail = await _post_cmd(
                    client,
                    tok,
                    op_id="f3pg-no-dec",
                    command_type="trip.update_boundaries",
                    entity_id=f3_trip_id,
                    base_version=v_f3_trip,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "start_at_utc": "2026-12-16T07:00:00Z",
                        "rule_set_version": bp["rule_set_version"],
                        "preview_input_hash": bp["preview_input_hash"],
                        "preview_token": bp["preview_token"],
                    },
                )
                assert r_fail.status_code == 422
                assert "SCHEDULE_IMPACT_DECISION_REQUIRED" in r_fail.json()["blocking_reasons"]

                # With PARK_NEEDS_REVIEW -> atomic reconcile across schedule_items, wishlist, plan!
                r_ok = await _post_cmd(
                    client,
                    tok,
                    op_id="f3pg-park",
                    command_type="trip.update_boundaries",
                    entity_id=f3_trip_id,
                    base_version=v_f3_trip,
                    now=t0,
                    protocol_version=3,
                    payload={
                        "start_at_utc": "2026-12-16T07:00:00Z",
                        "rule_set_version": bp["rule_set_version"],
                        "preview_input_hash": bp["preview_input_hash"],
                        "preview_token": bp["preview_token"],
                        "out_of_range_schedule_decision": "PARK_NEEDS_REVIEW",
                    },
                )
                assert r_ok.status_code == 200, r_ok.text
                async with mig_engine.connect() as conn:
                    flex_row = (
                        await conn.execute(
                            text(
                                "SELECT plan_status, day_index, local_date::text "
                                "FROM public.schedule_items WHERE id = :sid"
                            ),
                            {"sid": flex_id},
                        )
                    ).one()
                    assert flex_row[0] == "NEEDS_REVIEW"
                    assert flex_row[1] is None
                    assert flex_row[2] == "2026-12-15"

                    stay_row = (
                        await conn.execute(
                            text(
                                "SELECT plan_status, day_index FROM public.schedule_items "
                                "WHERE id = :sid"
                            ),
                            {"sid": stay_id},
                        )
                    ).one()
                    assert stay_row[0] == "SCHEDULED"
                    assert stay_row[1] == 3

                    wl_leg_json = await conn.scalar(
                        text(
                            "SELECT leg_assignments_json FROM public.trip_wishlist_items "
                            "WHERE id = :wid"
                        ),
                        {"wid": wl_id},
                    )
                    # B2 invariant: parked NEEDS_REVIEW visits remain tracked as SCHEDULED on
                    # their leg until deleted/unscheduled/skipped by user resolution.
                    assert wl_leg_json[f3_leg] == "SCHEDULED"

                    mat_json = await conn.scalar(
                        text(
                            "SELECT materialized_events_json FROM public.trip_plans WHERE id = :pid"
                        ),
                        {"pid": f3_plan_id},
                    )
                    mat_ids = {ev["item_id"] for ev in mat_json}
                    assert "dated-flex" not in mat_ids
                    assert "dated-stay" in mat_ids

                    nr_cnt = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.needs_review_entries "
                            "WHERE plan_id = :pid AND source_kind = 'SCHEDULE_ITEM' "
                            "  AND source_id = 'dated-flex' AND resolution_status = 'OPEN'"
                        ),
                        {"pid": f3_plan_id},
                    )
                    assert nr_cnt == 1

                # --- B3-F2: Real PG17 SKIPPED linked HardBooking item still blocks shorten ---
                t_active = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
                clock.set(t_active)
                tok_act = _tok(t_active)
                f2_trip_id, _, v_f2_trip, _, f2_leg = await _create_b3_planning_trip(
                    client,
                    tok_act,
                    now=t_active,
                    prefix="f2pg",
                    start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                    end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
                )
                r_act = await _post_cmd(
                    client,
                    tok_act,
                    op_id="f2pg-act",
                    command_type="trip.activate",
                    entity_id=f2_trip_id,
                    base_version=v_f2_trip,
                    now=t_active,
                    protocol_version=3,
                    payload={},
                )
                assert r_act.status_code == 200, r_act.text
                v_f2_trip = int(r_act.json()["version"])

                bk2_id = uuid4()
                r_bk2 = await _post_cmd(
                    client,
                    tok_act,
                    op_id="f2pg-bk",
                    command_type="booking.upsert",
                    entity_id=bk2_id,
                    now=t_active,
                    protocol_version=3,
                    payload={
                        "trip_id": str(f2_trip_id),
                        "booking_key": "bk-f2pg-18",
                        "title": "TeamLab Future",
                        "is_hard_booking": True,
                        "target_kind": "LEG",
                        "target_id": f2_leg,
                        "scheduled_day": 4,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-12-18T01:00:00Z",
                        "end_utc": "2026-12-18T02:00:00Z",
                        "iana_timezone": "Asia/Tokyo",
                    },
                )
                assert r_bk2.status_code == 201, r_bk2.text
                v_bk2 = int(r_bk2.json()["version"])
                si2_ack = next(
                    a
                    for a in r_bk2.json()["affected_entities"]
                    if a["entity_type"] == "schedule_item"
                )
                r_skip = await _post_cmd(
                    client,
                    tok_act,
                    op_id="f2pg-skip",
                    command_type="schedule.item.set_status",
                    entity_id=UUID(str(si2_ack["entity_id"])),
                    base_version=int(si2_ack["committed_version"]),
                    now=t_active,
                    protocol_version=3,
                    payload={"execution_status": "SKIPPED"},
                )
                assert r_skip.status_code == 200, r_skip.text

                r_f2_prev = await client.post(
                    f"/api/v1/trips/{f2_trip_id}/boundaries/preview",
                    json={"end_at_utc": "2026-12-17T12:00:00Z"},
                    headers={"Authorization": f"Bearer {tok_act}"},
                )
                assert r_f2_prev.status_code == 200, r_f2_prev.text
                f2_bp = r_f2_prev.json()
                assert f2_bp["can_apply"] is False
                assert (
                    "ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING" in f2_bp["blocking_reasons"]
                )
                assert str(bk2_id) in f2_bp["protected_hard_booking_ids"]

                r_f2_blocked = await _post_cmd(
                    client,
                    tok_act,
                    op_id="f2pg-shorten-blocked",
                    command_type="trip.update_boundaries",
                    entity_id=f2_trip_id,
                    base_version=v_f2_trip,
                    now=t_active,
                    protocol_version=3,
                    payload={
                        "end_at_utc": "2026-12-17T12:00:00Z",
                        "rule_set_version": f2_bp["rule_set_version"],
                        "preview_input_hash": f2_bp["preview_input_hash"],
                        "preview_token": f2_bp["preview_token"],
                        "confirm_hard_booking_impact": True,
                    },
                )
                assert r_f2_blocked.status_code == 422

                # Explicit booking.cancel lifts the guard lawfully!
                r_cancel_bk2 = await _post_cmd(
                    client,
                    tok_act,
                    op_id="f2pg-bk-cancel",
                    command_type="booking.cancel",
                    entity_id=bk2_id,
                    base_version=v_bk2,
                    now=t_active,
                    protocol_version=3,
                    payload={"reason": "Trip shortened"},
                )
                assert r_cancel_bk2.status_code == 200, r_cancel_bk2.text
                r_f2_prev2 = await client.post(
                    f"/api/v1/trips/{f2_trip_id}/boundaries/preview",
                    json={"end_at_utc": "2026-12-17T12:00:00Z"},
                    headers={"Authorization": f"Bearer {tok_act}"},
                )
                assert r_f2_prev2.status_code == 200
                assert r_f2_prev2.json()["can_apply"] is True
    finally:
        await mig_engine.dispose()
        await _cleanup_b3_and_all(migrator_db_url)


@pytest.mark.asyncio
async def test_b3_f4_tzdb_audit_for_share_closes_post_recheck_race_pg17(
    app_db_url: str,
    worker_db_url: str,
    migrator_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B3-F4 PG17 concurrency proof: FOR SHARE serializes post-recheck user edits & cancels."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b3_and_all(migrator_db_url)

    t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
    clock = _SettableClock(t0)
    sim_tz = _SimulatedTzProvider(tzdb_version="2026b-sim", bangkok_offset_hours=8)
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_sf = create_session_factory(worker_engine)

    import travel_partner.bootstrap.worker_handlers as wh_mod
    from travel_partner.platform.worker_db import list_plans_for_tzdb_audit as orig_list_plans

    async def _seed_bkk_materialized_trip(
        client: httpx.AsyncClient,
        tok: str,
        *,
        prefix: str,
    ) -> tuple[UUID, UUID, int, str]:
        trip_id, plan_id, v_trip, _, leg_key = await _create_b3_planning_trip(
            client,
            tok,
            now=t0,
            prefix=prefix,
            start_at_utc=datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC),
            end_at_utc=datetime(2026, 12, 25, 0, 0, 0, tzinfo=UTC),
        )
        # Inject one 2026a Asia/Bangkok materialized event so 2026b-sim emits 1 finding!
        bkk_ev = [
            {
                "item_id": f"{prefix}-ev-1",
                "title": "Grand Palace Visit",
                "day_index": 1,
                "leg_id": leg_key,
                "time_basis": "FIXED_LOCAL",
                "local_date": "2026-12-20",
                "local_time": "10:00:00",
                "iana_timezone": "Asia/Bangkok",
                "utc_instant": "2026-12-20T03:00:00Z",
                "offset_at_confirmation_seconds": 25200,
                "fold": 0,
                "tzdb_version": "2026a",
                "duration_minutes": 90,
                "is_hard_booking": False,
            }
        ]
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE public.trip_plans "
                    "SET materialized_events_json = CAST(:evs AS jsonb) "
                    "WHERE id = :pid"
                ),
                {"evs": json.dumps(bkk_ev), "pid": plan_id},
            )
        return trip_id, plan_id, v_trip, leg_key

    async def _enqueue_tzdb_job(dedup: str) -> None:
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b3_f4_seed")
        ) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO public.job_records "
                    "(id, job_type, dedup_key, payload_json, status, attempt_count, "
                    " max_attempts, available_at, created_at, updated_at) "
                    "VALUES (:id, :jt, :dk, '{}'::jsonb, 'PENDING', 0, 3, :now, :now, :now)"
                ),
                {"id": uuid4(), "jt": JOB_TEMPORAL_TZDB_UPGRADE_AUDIT, "dk": dedup, "now": t0},
            )
            await uow.commit()

    try:
        with _running_ec_jwks() as (jwks, priv):
            app_settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(app_settings, clock=clock)
            tok = _sign_es256(
                priv,
                issuer=jwks.issuer,
                subject="pg-b3-f4-user",
                session_id="pg-b3-f4-sess",
                iat=t0,
                exp=t0 + timedelta(hours=2),
            )
            w_settings = load_worker_settings(
                env_file=None,
                database_enabled=True,
                database_url=worker_db_url,
                worker_enabled_schedules=(),
                worker_batch_size=10,
                worker_tzdb_page_limit=20,
                worker_tzdb_max_pages=2,
                metrics_enabled=False,
            )

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client, token=tok, device_id="dev-b3-f4", display_name="F4 Race User"
                )

                # --- Case 1: Exact reviewer post-recheck gate vs schedule.item.create ---
                t1_id, p1_id, _v1, leg1 = await _seed_bkk_materialized_trip(
                    client, tok, prefix="f4mut"
                )
                call_num = 0
                entered_post_recheck = asyncio.Event()
                release_worker = asyncio.Event()

                async def _gated_list_plans(session: Any, **kwargs: Any) -> Any:
                    nonlocal call_num
                    call_num += 1
                    res = await orig_list_plans(session, **kwargs)
                    if call_num == 2:
                        # Inside Step 3 AFTER real FOR SHARE recheck returned, BEFORE writes/commit!
                        entered_post_recheck.set()
                        await asyncio.wait_for(release_worker.wait(), timeout=10.0)
                    return res

                monkeypatch.setattr(wh_mod, "list_plans_for_tzdb_audit", _gated_list_plans)
                await _enqueue_tzdb_job("f4-race-mutate")

                rt1 = create_worker_runtime(w_settings, clock=clock, tz_provider=sim_tz)
                async with rt1.lifespan():
                    worker_task = asyncio.create_task(rt1.run_cycle())
                    await asyncio.wait_for(entered_post_recheck.wait(), timeout=10.0)

                    # Launch concurrent user schedule.item.create while worker holds FOR SHARE!
                    user_task = asyncio.create_task(
                        _post_cmd(
                            client,
                            tok,
                            op_id="f4-concurrent-si",
                            command_type="schedule.item.create",
                            entity_id=uuid4(),
                            now=t0,
                            protocol_version=3,
                            payload={
                                "trip_id": str(t1_id),
                                "item_key": "f4-new-item",
                                "title": "Concurrent Cafe",
                                "kind": "FREE_REST",
                                "fixity": "FLEXIBLE",
                                "leg_key": leg1,
                                "day_index": 2,
                                "time_basis": "FIXED_LOCAL",
                                "local_date": "2026-12-21",
                                "local_time": "14:00:00",
                                "iana_timezone": "Asia/Tokyo",
                                "duration_minutes": 45,
                            },
                        )
                    )
                    # Prove PostgreSQL FOR SHARE blocks the user mutation from committing mid-window
                    await asyncio.sleep(0.25)
                    assert not user_task.done(), "User mutation bypassed FOR SHARE lock!"

                    release_worker.set()
                    await worker_task
                    r_user = await user_task
                    assert r_user.status_code == 201, r_user.text

                async with mig_engine.connect() as conn:
                    rev_after = await conn.scalar(
                        text("SELECT plan_revision FROM public.trip_plans WHERE id = :pid"),
                        {"pid": p1_id},
                    )
                    assert rev_after == 2
                    stale_pending = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.outbox_messages "
                            "WHERE aggregate_id = :pid AND status = 'PENDING' "
                            "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                        ),
                        {"pid": str(p1_id)},
                    )
                    stale_cancelled = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.outbox_messages "
                            "WHERE aggregate_id = :pid AND status = 'CANCELLED' "
                            "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                        ),
                        {"pid": str(p1_id)},
                    )
                    # Zero stale rev-1 PENDING intents survive; the rev-1 intent committed under
                    # FOR SHARE was immediately CANCELLED by the serialized user mutation!
                    assert stale_pending == 0
                    assert stale_cancelled == 1

                # Next TZDB audit cleanly audits rev 2!
                monkeypatch.setattr(wh_mod, "list_plans_for_tzdb_audit", orig_list_plans)
                await _enqueue_tzdb_job("f4-audit-rev2")
                rt1_next = create_worker_runtime(w_settings, clock=clock, tz_provider=sim_tz)
                async with rt1_next.lifespan():
                    await rt1_next.run_cycle()
                async with mig_engine.connect() as conn:
                    rev2_pending: list[str] = [
                        str(r[0])
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT dedup_key FROM public.outbox_messages "
                                    "WHERE aggregate_id = :pid AND status = 'PENDING' "
                                    "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                                ),
                                {"pid": str(p1_id)},
                            )
                        ).all()
                    ]
                    assert len(rev2_pending) == 1
                    assert f":{p1_id}:rev2:" in rev2_pending[0]

                # --- Case 2: Post-recheck gate vs trip.cancel (zero pending survives!) ---
                t2_id, p2_id, v2_trip, _ = await _seed_bkk_materialized_trip(
                    client, tok, prefix="f4can"
                )
                r_cp = await client.post(
                    f"/api/v1/trips/{t2_id}/cancel/preview",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_cp.status_code == 200
                cp = r_cp.json()

                call_num = 0
                entered_post_recheck = asyncio.Event()
                release_worker = asyncio.Event()
                monkeypatch.setattr(wh_mod, "list_plans_for_tzdb_audit", _gated_list_plans)
                await _enqueue_tzdb_job("f4-race-cancel")
                rt2 = create_worker_runtime(w_settings, clock=clock, tz_provider=sim_tz)
                async with rt2.lifespan():
                    w_task2 = asyncio.create_task(rt2.run_cycle())
                    await asyncio.wait_for(entered_post_recheck.wait(), timeout=10.0)
                    cancel_task = asyncio.create_task(
                        _post_cmd(
                            client,
                            tok,
                            op_id="f4-concurrent-cancel",
                            command_type="trip.cancel",
                            entity_id=t2_id,
                            base_version=v2_trip,
                            now=t0,
                            protocol_version=3,
                            payload={
                                "confirm_cancel": True,
                                "rule_set_version": cp["rule_set_version"],
                                "preview_input_hash": cp["preview_input_hash"],
                                "preview_token": cp["preview_token"],
                            },
                        )
                    )
                    await asyncio.sleep(0.25)
                    assert not cancel_task.done()
                    release_worker.set()
                    await w_task2
                    r_can = await cancel_task
                    assert r_can.status_code == 200, r_can.text

                async with mig_engine.connect() as conn:
                    assert (
                        await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.outbox_messages "
                                "WHERE aggregate_id = :pid AND status = 'PENDING' "
                                "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                            ),
                            {"pid": str(p2_id)},
                        )
                        == 0
                    )
                    assert (
                        await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.outbox_messages "
                                "WHERE aggregate_id = :pid AND status = 'CANCELLED' "
                                "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                            ),
                            {"pid": str(p2_id)},
                        )
                        == 1
                    )

                # --- Case 3: Post-recheck gate vs trip.delete (zero pending survives!) ---
                t3_id, p3_id, v3_trip, _ = await _seed_bkk_materialized_trip(
                    client, tok, prefix="f4del"
                )
                call_num = 0
                entered_post_recheck = asyncio.Event()
                release_worker = asyncio.Event()
                await _enqueue_tzdb_job("f4-race-delete")
                rt3 = create_worker_runtime(w_settings, clock=clock, tz_provider=sim_tz)
                async with rt3.lifespan():
                    w_task3 = asyncio.create_task(rt3.run_cycle())
                    await asyncio.wait_for(entered_post_recheck.wait(), timeout=10.0)
                    del_task = asyncio.create_task(
                        _post_cmd(
                            client,
                            tok,
                            op_id="f4-concurrent-delete",
                            command_type="trip.delete",
                            entity_id=t3_id,
                            base_version=v3_trip,
                            now=t0,
                            protocol_version=3,
                            payload={},
                        )
                    )
                    await asyncio.sleep(0.25)
                    assert not del_task.done()
                    release_worker.set()
                    await w_task3
                    r_del = await del_task
                    assert r_del.status_code == 200, r_del.text

                async with mig_engine.connect() as conn:
                    assert (
                        await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.outbox_messages "
                                "WHERE aggregate_id = :pid AND status = 'PENDING' "
                                "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                            ),
                            {"pid": str(p3_id)},
                        )
                        == 0
                    )
                    assert (
                        await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.outbox_messages "
                                "WHERE aggregate_id = :pid AND status = 'CANCELLED' "
                                "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                            ),
                            {"pid": str(p3_id)},
                        )
                        == 1
                    )

                # --- Case 4: Two concurrent TZDB audit workers deduplicate with 0 deadlocks ---
                monkeypatch.setattr(wh_mod, "list_plans_for_tzdb_audit", orig_list_plans)
                _t4_id, p4_id, _, _ = await _seed_bkk_materialized_trip(client, tok, prefix="f4dup")
                await _enqueue_tzdb_job("f4-concurrent-w1")
                await _enqueue_tzdb_job("f4-concurrent-w2")
                w_settings_b1 = load_worker_settings(
                    env_file=None,
                    database_enabled=True,
                    database_url=worker_db_url,
                    worker_enabled_schedules=(),
                    worker_batch_size=1,
                    worker_tzdb_page_limit=20,
                    worker_tzdb_max_pages=2,
                    metrics_enabled=False,
                )
                rt_a = create_worker_runtime(w_settings_b1, clock=clock, tz_provider=sim_tz)
                rt_b = create_worker_runtime(w_settings_b1, clock=clock, tz_provider=sim_tz)
                async with rt_a.lifespan(), rt_b.lifespan():
                    await asyncio.gather(rt_a.run_cycle(), rt_b.run_cycle())

                async with mig_engine.connect() as conn:
                    chk_cnt = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.tzdb_audit_checkpoints "
                            "WHERE plan_id = :pid AND plan_revision = 1 "
                            "  AND audited_tzdb_version = '2026b-sim'"
                        ),
                        {"pid": p4_id},
                    )
                    out_cnt = await conn.scalar(
                        text(
                            "SELECT count(*) FROM public.outbox_messages "
                            "WHERE aggregate_id = :pid AND status = 'PENDING' "
                            "  AND event_type = 'temporal.tzdb_upgrade.review_required'"
                        ),
                        {"pid": str(p4_id)},
                    )
                    assert chk_cnt == 1
                    assert out_cnt == 1
    finally:
        await mig_engine.dispose()
        await worker_engine.dispose()
        await _cleanup_b3_and_all(migrator_db_url)


@pytest.mark.asyncio
async def test_b3_f5_materialized_done_history_preserved_and_controls_pg17(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Real PG17 B3-F5 regression: materialized past-DONE history + controls + mixed parking."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b3_and_all(migrator_db_url)

    now = datetime(2026, 12, 15, 9, 0, 0, tzinfo=UTC)
    clock = _SettableClock(now)
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )

    try:
        with _running_ec_jwks() as (jwks, priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(settings, clock=clock)
            tok = _sign_es256(
                priv,
                issuer=jwks.issuer,
                subject="pg-b3-f5-user",
                session_id="pg-b3-f5-sess",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client, token=tok, device_id="dev-b3-f5", display_name="F5 History User"
                )

                # --- 1. Exact reviewer repro: materialized past-DONE item alone ---
                t1_id, p1_id, _v1, _, leg1 = await _create_b3_planning_trip(
                    client,
                    tok,
                    now=now,
                    prefix="f5mat",
                    start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                    end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
                )
                done1_id = uuid4()
                r_d1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-d1-create",
                    command_type="schedule.item.create",
                    entity_id=done1_id,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(t1_id),
                        "item_key": "dated-flex",
                        "title": "Past Completed Day 1",
                        "kind": "FREE_REST",
                        "fixity": "FLEXIBLE",
                        "leg_key": leg1,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-15",
                        "local_time": "16:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 30,
                    },
                )
                assert r_d1.status_code == 201, r_d1.text
                v_p1 = next(
                    a["committed_version"]
                    for a in r_d1.json()["affected_entities"]
                    if a["entity_type"] == "trip_plan"
                )
                r_mp1 = await client.post(
                    f"/api/v1/trips/{t1_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-12-15"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_mp1.status_code == 200, r_mp1.text
                mp1 = r_mp1.json()
                r_ma1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-mat-1",
                    command_type="plan.dates.materialize",
                    entity_id=p1_id,
                    base_version=v_p1,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_start_date": "2026-12-15",
                        "rule_set_version": mp1["rule_set_version"],
                        "preview_input_hash": mp1["preview_input_hash"],
                        "preview_token": mp1["preview_token"],
                        "resolutions": {},
                    },
                )
                assert r_ma1.status_code == 200, r_ma1.text
                v_t1 = next(
                    a["committed_version"]
                    for a in r_ma1.json()["affected_entities"]
                    if a["entity_type"] == "trip"
                )
                async with mig_engine.connect() as conn:
                    d1_ver_pre = int(
                        await conn.scalar(
                            text("SELECT version FROM public.schedule_items WHERE id = :sid"),
                            {"sid": done1_id},
                        )
                    )
                r_mark1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-d1-done",
                    command_type="schedule.item.set_status",
                    entity_id=done1_id,
                    base_version=d1_ver_pre,
                    now=now,
                    protocol_version=3,
                    payload={"execution_status": "DONE"},
                )
                assert r_mark1.status_code == 200, r_mark1.text
                d1_ver_done = int(r_mark1.json()["version"])
                async with mig_engine.connect() as conn:
                    p1_rev_before = int(
                        await conn.scalar(
                            text("SELECT plan_revision FROM public.trip_plans WHERE id = :pid"),
                            {"pid": p1_id},
                        )
                    )

                r_bp1 = await client.post(
                    f"/api/v1/trips/{t1_id}/boundaries/preview",
                    json={"start_at_utc": "2026-12-16T07:00:00Z"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_bp1.status_code == 200, r_bp1.text
                bp1 = r_bp1.json()
                assert bp1["can_apply"] is True
                assert bp1["requires_schedule_item_decision"] is False
                assert bp1["out_of_range_schedule_item_ids"] == []
                assert bp1["affected_materialized_event_ids"] == []

                r_ap1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-apply-1",
                    command_type="trip.update_boundaries",
                    entity_id=t1_id,
                    base_version=v_t1,
                    now=now,
                    protocol_version=3,
                    payload={
                        "start_at_utc": "2026-12-16T07:00:00Z",
                        "rule_set_version": bp1["rule_set_version"],
                        "preview_input_hash": bp1["preview_input_hash"],
                        "preview_token": bp1["preview_token"],
                    },
                )
                assert r_ap1.status_code == 200, r_ap1.text
                assert [a["entity_type"] for a in r_ap1.json()["affected_entities"]] == ["trip"]

                async with mig_engine.connect() as conn:
                    row_d1 = (
                        await conn.execute(
                            text(
                                "SELECT plan_status, execution_status, day_index, version, "
                                "       local_date::text "
                                "FROM public.schedule_items WHERE id = :sid"
                            ),
                            {"sid": done1_id},
                        )
                    ).one()
                    assert row_d1 == ("SCHEDULED", "DONE", 1, d1_ver_done, "2026-12-15")
                    p1_row = (
                        await conn.execute(
                            text(
                                "SELECT plan_revision, materialized_events_json, "
                                "       schedule_items_json "
                                "FROM public.trip_plans WHERE id = :pid"
                            ),
                            {"pid": p1_id},
                        )
                    ).one()
                    assert int(p1_row[0]) == p1_rev_before
                    assert any(ev["item_id"] == "dated-flex" for ev in p1_row[1])
                    assert any(
                        it["item_id"] == "dated-flex"
                        and it["status"] == "SCHEDULED"
                        and it["day_index"] == 1
                        for it in p1_row[2]
                    )
                    assert (
                        await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.needs_review_entries "
                                "WHERE plan_id = :pid"
                            ),
                            {"pid": p1_id},
                        )
                        == 0
                    )

                # --- 2. No-materialization control: past-DONE FIXED_LOCAL preserved identically ---
                t_ctrl, p_ctrl, v_t_ctrl, _, leg_ctrl = await _create_b3_planning_trip(
                    client,
                    tok,
                    now=now,
                    prefix="f5ctrl",
                    start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                    end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
                )
                ctrl_id = uuid4()
                r_c_cr = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-ctrl-create",
                    command_type="schedule.item.create",
                    entity_id=ctrl_id,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(t_ctrl),
                        "item_key": "unmat-done",
                        "title": "Non-materialized Done",
                        "kind": "FREE_REST",
                        "fixity": "FLEXIBLE",
                        "leg_key": leg_ctrl,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-15",
                        "local_time": "16:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 30,
                    },
                )
                assert r_c_cr.status_code == 201, r_c_cr.text
                r_c_dn = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-ctrl-done",
                    command_type="schedule.item.set_status",
                    entity_id=ctrl_id,
                    base_version=int(r_c_cr.json()["version"]),
                    now=now,
                    protocol_version=3,
                    payload={"execution_status": "DONE"},
                )
                assert r_c_dn.status_code == 200, r_c_dn.text
                ctrl_ver_done = int(r_c_dn.json()["version"])

                r_bpc = await client.post(
                    f"/api/v1/trips/{t_ctrl}/boundaries/preview",
                    json={"start_at_utc": "2026-12-16T07:00:00Z"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_bpc.status_code == 200
                bpc = r_bpc.json()
                assert bpc["requires_schedule_item_decision"] is False
                r_apc = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-ctrl-apply",
                    command_type="trip.update_boundaries",
                    entity_id=t_ctrl,
                    base_version=v_t_ctrl,
                    now=now,
                    protocol_version=3,
                    payload={
                        "start_at_utc": "2026-12-16T07:00:00Z",
                        "rule_set_version": bpc["rule_set_version"],
                        "preview_input_hash": bpc["preview_input_hash"],
                        "preview_token": bpc["preview_token"],
                    },
                )
                assert r_apc.status_code == 200, r_apc.text
                async with mig_engine.connect() as conn:
                    row_ctrl = (
                        await conn.execute(
                            text(
                                "SELECT plan_status, execution_status, day_index, version "
                                "FROM public.schedule_items WHERE id = :sid"
                            ),
                            {"sid": ctrl_id},
                        )
                    ).one()
                    assert row_ctrl == ("SCHEDULED", "DONE", 1, ctrl_ver_done)
                    assert (
                        await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.needs_review_entries "
                                "WHERE plan_id = :pid"
                            ),
                            {"pid": p_ctrl},
                        )
                        == 0
                    )

                # --- 3. Mixed PG17 trip: past-DONE + future-PLANNED + Day-3 + future HB ---
                t_mix, p_mix, _v_mix, _, leg_mix = await _create_b3_planning_trip(
                    client,
                    tok,
                    now=now,
                    prefix="f5mix",
                    start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                    end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
                )
                mix_done_id = uuid4()
                mix_fut_id = uuid4()
                mix_stay_id = uuid4()
                v_p_mix = 1
                for tag, eid, ikey, ldate, ltime, didx, dur in (
                    ("done", mix_done_id, "mix-done", "2026-12-15", "16:30:00", 1, 30),
                    ("fut", mix_fut_id, "mix-future", "2026-12-15", "20:00:00", 1, 30),
                    ("stay", mix_stay_id, "mix-stay", "2026-12-17", "11:00:00", 3, 60),
                ):
                    r_mc = await _post_cmd(
                        client,
                        tok,
                        op_id=f"f5pg-mix-{tag}",
                        command_type="schedule.item.create",
                        entity_id=eid,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(t_mix),
                            "item_key": ikey,
                            "title": f"Mix {tag}",
                            "kind": "FREE_REST",
                            "fixity": "FLEXIBLE",
                            "leg_key": leg_mix,
                            "day_index": didx,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": ldate,
                            "local_time": ltime,
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": dur,
                        },
                    )
                    assert r_mc.status_code == 201, r_mc.text
                    v_p_mix = next(
                        a["committed_version"]
                        for a in r_mc.json()["affected_entities"]
                        if a["entity_type"] == "trip_plan"
                    )

                mix_hb_id = uuid4()
                r_mhb = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-mix-hb",
                    command_type="booking.upsert",
                    entity_id=mix_hb_id,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(t_mix),
                        "booking_key": "mix-hb-18",
                        "title": "Future HardBooking",
                        "is_hard_booking": True,
                        "target_kind": "LEG",
                        "target_id": leg_mix,
                        "scheduled_day": 4,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-12-18T01:00:00Z",
                        "end_utc": "2026-12-18T02:00:00Z",
                        "iana_timezone": "Asia/Tokyo",
                    },
                )
                assert r_mhb.status_code == 201, r_mhb.text
                v_p_mix = next(
                    a["committed_version"]
                    for a in r_mhb.json()["affected_entities"]
                    if a["entity_type"] == "trip_plan"
                )

                r_mpm = await client.post(
                    f"/api/v1/trips/{t_mix}/dates/materialize/preview",
                    json={"trip_start_date": "2026-12-15"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_mpm.status_code == 200
                mpm = r_mpm.json()
                r_mam = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-mix-mat",
                    command_type="plan.dates.materialize",
                    entity_id=p_mix,
                    base_version=v_p_mix,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_start_date": "2026-12-15",
                        "rule_set_version": mpm["rule_set_version"],
                        "preview_input_hash": mpm["preview_input_hash"],
                        "preview_token": mpm["preview_token"],
                        "resolutions": {},
                    },
                )
                assert r_mam.status_code == 200, r_mam.text
                v_t_mix = next(
                    a["committed_version"]
                    for a in r_mam.json()["affected_entities"]
                    if a["entity_type"] == "trip"
                )

                async with mig_engine.connect() as conn:
                    md_ver_pre = int(
                        await conn.scalar(
                            text("SELECT version FROM public.schedule_items WHERE id = :sid"),
                            {"sid": mix_done_id},
                        )
                    )
                    ms_ver_pre = int(
                        await conn.scalar(
                            text("SELECT version FROM public.schedule_items WHERE id = :sid"),
                            {"sid": mix_stay_id},
                        )
                    )
                r_md_dn = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-mix-done-set",
                    command_type="schedule.item.set_status",
                    entity_id=mix_done_id,
                    base_version=md_ver_pre,
                    now=now,
                    protocol_version=3,
                    payload={"execution_status": "DONE"},
                )
                assert r_md_dn.status_code == 200, r_md_dn.text
                md_ver_done = int(r_md_dn.json()["version"])

                r_bpm = await client.post(
                    f"/api/v1/trips/{t_mix}/boundaries/preview",
                    json={"start_at_utc": "2026-12-16T07:00:00Z"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_bpm.status_code == 200, r_bpm.text
                bpm = r_bpm.json()
                assert bpm["requires_schedule_item_decision"] is True
                assert bpm["out_of_range_schedule_item_ids"] == [str(mix_fut_id)]
                assert bpm["affected_materialized_event_ids"] == ["mix-future"]

                # Missing decision rejects with 422 and zero writes!
                r_mix_422 = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-mix-no-dec",
                    command_type="trip.update_boundaries",
                    entity_id=t_mix,
                    base_version=v_t_mix,
                    now=now,
                    protocol_version=3,
                    payload={
                        "start_at_utc": "2026-12-16T07:00:00Z",
                        "rule_set_version": bpm["rule_set_version"],
                        "preview_input_hash": bpm["preview_input_hash"],
                        "preview_token": bpm["preview_token"],
                    },
                )
                assert r_mix_422.status_code == 422
                assert "SCHEDULE_IMPACT_DECISION_REQUIRED" in r_mix_422.json()["blocking_reasons"]

                # Confirmed PARK_NEEDS_REVIEW parks ONLY mix-future; DONE, stay, and HB intact!
                r_mix_ok = await _post_cmd(
                    client,
                    tok,
                    op_id="f5pg-mix-park",
                    command_type="trip.update_boundaries",
                    entity_id=t_mix,
                    base_version=v_t_mix,
                    now=now,
                    protocol_version=3,
                    payload={
                        "start_at_utc": "2026-12-16T07:00:00Z",
                        "rule_set_version": bpm["rule_set_version"],
                        "preview_input_hash": bpm["preview_input_hash"],
                        "preview_token": bpm["preview_token"],
                        "out_of_range_schedule_decision": "PARK_NEEDS_REVIEW",
                    },
                )
                assert r_mix_ok.status_code == 200, r_mix_ok.text
                ack_ids = {a["entity_id"] for a in r_mix_ok.json()["affected_entities"]}
                assert str(mix_fut_id) in ack_ids
                assert str(mix_done_id) not in ack_ids
                assert str(mix_stay_id) not in ack_ids

                async with mig_engine.connect() as conn:
                    assert (
                        await conn.execute(
                            text(
                                "SELECT plan_status, day_index FROM public.schedule_items "
                                "WHERE id = :sid"
                            ),
                            {"sid": mix_fut_id},
                        )
                    ).one() == ("NEEDS_REVIEW", None)
                    assert (
                        await conn.execute(
                            text(
                                "SELECT plan_status, execution_status, day_index, version "
                                "FROM public.schedule_items WHERE id = :sid"
                            ),
                            {"sid": mix_done_id},
                        )
                    ).one() == ("SCHEDULED", "DONE", 1, md_ver_done)
                    assert (
                        await conn.execute(
                            text(
                                "SELECT plan_status, day_index, version "
                                "FROM public.schedule_items WHERE id = :sid"
                            ),
                            {"sid": mix_stay_id},
                        )
                    ).one() == ("SCHEDULED", 3, ms_ver_pre)

                    mix_mat_json = await conn.scalar(
                        text(
                            "SELECT materialized_events_json FROM public.trip_plans WHERE id = :pid"
                        ),
                        {"pid": p_mix},
                    )
                    mix_mat_ids = {ev["item_id"] for ev in mix_mat_json}
                    assert "mix-future" not in mix_mat_ids
                    assert "mix-done" in mix_mat_ids
                    assert "mix-stay" in mix_mat_ids

                    nr_rows: list[str] = [
                        str(r[0])
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT source_id FROM public.needs_review_entries "
                                    "WHERE plan_id = :pid AND resolution_status = 'OPEN'"
                                ),
                                {"pid": p_mix},
                            )
                        ).all()
                    ]
                    assert nr_rows == ["mix-future"]

                    # Verify sync_changes parity: mix-future emitted; mix-done NOT emitted!
                    sc_ids: set[str] = {
                        str(r[0])
                        for r in (
                            await conn.execute(
                                text(
                                    "SELECT entity_id::text FROM public.sync_changes "
                                    "WHERE origin_operation_id = 'f5pg-mix-park'"
                                )
                            )
                        ).all()
                    }
                    assert str(mix_fut_id) in sc_ids
                    assert str(t_mix) in sc_ids
                    assert str(p_mix) in sc_ids
                    assert str(mix_done_id) not in sc_ids
                    assert str(mix_stay_id) not in sc_ids
    finally:
        await mig_engine.dispose()
        await _cleanup_b3_and_all(migrator_db_url)
