"""Real PostgreSQL 17 integration suite executing JOB-01 experiments EXP-JOB-01..EXP-JOB-08."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from tests.integration.spike_job_01.job01_prototype import (
    SPIKE_WORKER_C2_PASSWORD,
    SPIKE_WORKER_C2_ROLE,
    SPIKE_WORKER_ROLE,
    SpikeJobRunner,
    SpikeLoopbackMetricsServer,
    SpikeOutboxInput,
    SpikeOutboxService,
    SpikeStandingWorkerMetrics,
    build_lifecycle_dedup_key,
    build_notification_dedup_key,
    build_spike_worker_db_url,
    run_leader_safe_lifecycle_sweep,
    setup_spike_job01_roles_and_schema,
    spike_discard_dead_letter_job,
    spike_list_dead_letter_jobs,
    spike_replay_dead_letter_job,
    teardown_spike_job01_roles_and_schema,
)
from tests.integration.test_r1_1_explore_plan_budget_db import _cleanup_all_tables, _post_cmd
from tests.integration.test_trips_and_sync_db import (
    _bootstrap_user,
    _MutableClock,
    _run_alembic,
    _running_ec_jwks,
    _sign_es256,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.auth import AuthorizationDecision, AuthorizationRequest, Principal
from travel_partner.core.clock import FixedClock, SystemUtcClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import JobContext, PermanentJobError, RetryableJobError
from travel_partner.modules.itinerary.domain.temporal import (
    FixedInstantEvent,
    FixedLocalEvent,
    ZoneInfoTzProvider,
    audit_tzdb_upgrade,
)
from travel_partner.platform.audit import AuditWriter
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[3]


class _OperatorPolicyAuthorizer:
    def __init__(self, *, allowed_actions: set[str]) -> None:
        self._allowed = allowed_actions

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        if request.resource_type == "job" and request.action in self._allowed:
            return AuthorizationDecision(allowed=True, reason="authorized operator")
        return AuthorizationDecision(allowed=False, reason="denied by operator policy")


async def _seed_planning_trip_with_boundaries(
    migrator_db_url: str,
    *,
    owner_account_id: UUID,
    title: str,
    status: str,
    start_at_utc: datetime | None,
    end_at_utc: datetime | None,
    start_timezone: str | None = "Asia/Bangkok",
    end_timezone: str | None = "Asia/Tokyo",
    materialized_events: list[dict[str, Any]] | None = None,
) -> tuple[UUID, UUID | None]:
    """Insert a Trip (+ membership + optional TripPlan) as tp_migrator for isolated worker tests."""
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
                    "  start_timezone, end_timezone, start_at_utc, end_at_utc, version"
                    ") VALUES ("
                    "  :id, :own, :scope, 'SOLO', :st, :title, 'Dest', 'SECRET_TRIP_NOTE', "
                    "  'USD', 1, :stz, :etz, :sat, :eat, 1"
                    ")"
                ),
                {
                    "id": trip_id,
                    "own": owner_account_id,
                    "scope": scope_id,
                    "st": status,
                    "title": title,
                    "stz": start_timezone,
                    "etz": end_timezone,
                    "sat": start_at_utc,
                    "eat": end_at_utc,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_memberships ("
                    "  scope_id, account_id, trip_id, role, status, scope_version, key_epoch"
                    ") VALUES (:scope, :own, :tid, 'OWNER', 'ACTIVE', 1, 1)"
                ),
                {"scope": scope_id, "own": owner_account_id, "tid": trip_id},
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


async def test_exp_job_01_worker_privileges_maintenance_ops_and_private_table_denial(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """EXP-JOB-01: Dedicated tp_worker (Candidate 1 & 2), all maintenance ops, 42501 w/ spoof."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)
    setup_spike_job01_roles_and_schema(migrator_db_url, include_candidate_2=True)

    worker_url = build_spike_worker_db_url(app_db_url)
    worker_c2_url = build_spike_worker_db_url(
        app_db_url, role=SPIKE_WORKER_C2_ROLE, password=SPIKE_WORKER_C2_PASSWORD
    )
    worker_engine = create_async_db_engine(
        worker_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_c2_engine = create_async_db_engine(
        worker_c2_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_sf = create_session_factory(worker_engine)

    now = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)

    try:
        # 0. Verify zero BYPASSRLS / SUPERUSER / CREATEROLE on tp_app, tp_worker_spike, C2.
        async with mig_engine.connect() as conn:
            roles = (
                await conn.execute(
                    text(
                        "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole "
                        "FROM pg_roles WHERE rolname IN ('tp_app', :r1, :r2)"
                    ),
                    {"r1": SPIKE_WORKER_ROLE, "r2": SPIKE_WORKER_C2_ROLE},
                )
            ).all()
            assert len(roles) == 3
            for _name, is_super, is_bypass, is_createrole in roles:
                assert is_super is False
                assert is_bypass is False
                assert is_createrole is False

        # 1. Bootstrap 2 real accounts via FastAPI + private place each so RLS & private data exist.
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
                subject="job01-acct-a",
                session_id="sess-job01-a",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            tok_b = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="job01-acct-b",
                session_id="sess-job01-b",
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

                # Seed 2 due PLANNING trips + 1 outdated tzdb plan + expired/active idempotency.
                t_a, _ = await _seed_planning_trip_with_boundaries(
                    migrator_db_url,
                    owner_account_id=acct_a_id,
                    title="Alpha Due Trip",
                    status="PLANNING",
                    start_at_utc=now - timedelta(minutes=5),
                    end_at_utc=now + timedelta(days=3),
                    materialized_events=[
                        {
                            "event_id": "ev-tz-old",
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-11",
                            "local_time": "10:00:00",
                            "iana_timezone": "Asia/Tokyo",
                            "tzdb_version": "iana-2025a",
                        }
                    ],
                )
                t_b, _ = await _seed_planning_trip_with_boundaries(
                    migrator_db_url,
                    owner_account_id=acct_b_id,
                    title="Beta Due Trip",
                    status="PLANNING",
                    start_at_utc=now - timedelta(minutes=1),
                    end_at_utc=now + timedelta(days=2),
                )

                # Create a private Unverified place for Account A.
                r_pl = await _post_cmd(
                    client,
                    tok_a,
                    op_id="job01-place-a",
                    command_type="place.create_manual",
                    entity_id=uuid4(),
                    now=now,
                    payload={
                        "trip_id": str(t_a),
                        "display_name": "Alpha Secret Homestay",
                        "city": "Hoi An",
                        "country_code": "VN",
                        "iana_timezone": "Asia/Ho_Chi_Minh",
                    },
                )
                assert r_pl.status_code == 201

                # Seed 1 expired (>180d past) and 1 non-expired (<180d) idempotency record
                # plus aged terminal vs active spike jobs to validate purge boundaries.
                old_created = now - timedelta(days=220)
                old_expires = now - timedelta(days=30)
                active_created = now - timedelta(days=5)
                active_expires = now + timedelta(days=185)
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
                            "c1": old_created,
                            "e1": old_expires,
                            "id2": uuid4(),
                            "c2": active_created,
                            "e2": active_expires,
                        },
                    )
                    await conn.execute(
                        text(
                            "INSERT INTO public.spike_job01_schedules ("
                            "  schedule_key, job_type, interval_seconds, next_run_at, enabled"
                            ") VALUES ("
                            "  'trip.lifecycle.catchup_sweep', 'trip.lifecycle', 60, :now, true"
                            ")"
                        ),
                        {"now": now},
                    )
                    # Seed 1 aged SUCCEEDED job (purged) and 1 aged DEAD_LETTER (MUST survive).
                    aged = now - timedelta(days=45)
                    await conn.execute(
                        text(
                            "INSERT INTO public.spike_job01_job_records ("
                            "  id, job_type, dedup_key, payload_json, status, attempt_count, "
                            "  max_attempts, available_at, created_at, updated_at, "
                            "  completed_at, dead_lettered_at"
                            ") VALUES "
                            "  (:j1, 'test.ok', 'aged-ok', '{}'::jsonb, 'SUCCEEDED', 1, 3, "
                            "   :aged, :aged, :aged, :aged, NULL), "
                            "  (:j2, 'test.dlq', 'aged-dlq', '{}'::jsonb, 'DEAD_LETTER', 3, 3, "
                            "   :aged, :aged, :aged, NULL, :aged)"
                        ),
                        {"j1": uuid4(), "j2": uuid4(), "aged": aged},
                    )

                # 2. Execute lifecycle sweep as tp_worker_spike (Candidate 1) w/ system context.
                transitions = await run_leader_safe_lifecycle_sweep(worker_sf, clock=clock)
                assert len(transitions) == 2
                assert {tr["trip_id"] for tr in transitions} == {str(t_a), str(t_b)}
                assert all(tr["new_status"] == "ACTIVE" for tr in transitions)

                # Verify each owner receives ONLY their transitioned trip via v2 sync pull.
                for tok, expected_trip in ((tok_a, str(t_a)), (tok_b, str(t_b))):
                    r_pull = await client.get(
                        "/api/v1/sync/changes?protocol_version=2&cursor=v2:0:0&limit=50",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                    assert r_pull.status_code == 200
                    trip_changes = [
                        c for c in r_pull.json()["changes"] if c["entity_type"] == "trip"
                    ]
                    assert len(trip_changes) == 1
                    assert trip_changes[0]["entity_id"] == expected_trip
                    assert trip_changes[0]["payload"]["status"] == "ACTIVE"
                    assert trip_changes[0]["origin_operation_id"].startswith("sys:trip.lifecycle:")

                # Verify immutable system audit_events recorded for both transitions.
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

                # 3. Verify tzdb audit discovery & operational purge under tp_worker_spike.
                async with SqlAlchemyUnitOfWork(
                    worker_sf, actor_context=DbActorContext.system("tzdb_audit_worker")
                ) as uow:
                    tz_plans = (
                        await uow.session.execute(
                            text(
                                "SELECT * FROM public.spike_job01_list_plans_for_tzdb_audit("
                                "'iana-2026f', 50)"
                            )
                        )
                    ).all()
                    assert len(tz_plans) == 1
                    assert tz_plans[0][1] == t_a

                    purged_idem, _purged_out, purged_jobs = (
                        await uow.session.execute(
                            text(
                                "SELECT * FROM "
                                "public.spike_job01_purge_expired_operational_records("
                                ":now, 30, 100)"
                            ),
                            {"now": now},
                        )
                    ).one()
                    await uow.commit()
                    assert purged_idem == 1
                    assert purged_jobs == 1

                # Confirm non-expired <180d idempotency & aged DEAD_LETTER survived purge.
                async with mig_engine.connect() as conn:
                    remaining_idem = (
                        await conn.scalars(
                            text("SELECT operation_id FROM public.idempotency_records")
                        )
                    ).all()
                    assert "op-keep" in remaining_idem
                    assert "op-exp" not in remaining_idem
                    remaining_jobs = (
                        await conn.scalars(
                            text("SELECT dedup_key FROM public.spike_job01_job_records")
                        )
                    ).all()
                    assert remaining_jobs == ["aged-dlq"]

                # 4. CRITICAL NEGATIVE TESTS (Candidate 1 & Candidate 2):
                # Test BOTH unscoped AND with spoofed `SET LOCAL app.account_id = <acct_a_id>`!
                forbidden_c1_queries = (
                    "SELECT id FROM public.places LIMIT 1",
                    "SELECT id FROM public.account_sessions LIMIT 1",
                    "SELECT id FROM public.accounts LIMIT 1",
                    "SELECT id FROM public.trip_wishlist_items LIMIT 1",
                    "SELECT id FROM public.trips LIMIT 1",
                    "SELECT id FROM public.trip_plans LIMIT 1",
                    "SELECT change_seq FROM public.sync_changes LIMIT 1",
                    "SELECT id FROM public.idempotency_records LIMIT 1",
                    "DELETE FROM public.audit_events",
                    "UPDATE public.audit_events SET action = 'tampered'",
                )
                for spoof in (False, True):
                    for sql_stmt in forbidden_c1_queries:
                        async with worker_engine.connect() as conn:
                            tx = await conn.begin()
                            try:
                                if spoof:
                                    await conn.execute(
                                        text(
                                            "SELECT set_config('app.account_id', :aid, true), "
                                            "set_config('app.actor_type', 'account', true)"
                                        ),
                                        {"aid": str(acct_a_id)},
                                    )
                                with pytest.raises(ProgrammingError) as exc_info:
                                    await conn.execute(text(sql_stmt))
                                orig = exc_info.value.orig
                                assert getattr(orig, "sqlstate", None) == "42501", (
                                    f"Expected 42501 for {sql_stmt} (spoof={spoof}), got {orig}"
                                )
                            finally:
                                await tx.rollback()

                # Candidate 2 negative tests (places/sessions/accounts/trips.notes/audit tamper).
                forbidden_c2_queries = (
                    "SELECT id FROM public.places LIMIT 1",
                    "SELECT id FROM public.account_sessions LIMIT 1",
                    "SELECT id FROM public.accounts LIMIT 1",
                    "SELECT id FROM public.trip_wishlist_items LIMIT 1",
                    "SELECT notes FROM public.trips LIMIT 1",
                    "SELECT bookings_json FROM public.trip_plans LIMIT 1",
                    "DELETE FROM public.trips",
                    "DELETE FROM public.audit_events",
                )
                for spoof in (False, True):
                    for sql_stmt in forbidden_c2_queries:
                        async with worker_c2_engine.connect() as conn:
                            tx = await conn.begin()
                            try:
                                if spoof:
                                    await conn.execute(
                                        text(
                                            "SELECT set_config('app.account_id', :aid, true), "
                                            "set_config('app.actor_type', 'account', true)"
                                        ),
                                        {"aid": str(acct_a_id)},
                                    )
                                with pytest.raises(ProgrammingError) as exc_info:
                                    await conn.execute(text(sql_stmt))
                                assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
                            finally:
                                await tx.rollback()

                # 5. Negative test: tp_app MUST get 42501 invoking any SECURITY DEFINER worker fn!
                async with app_engine.connect() as conn:
                    tx = await conn.begin()
                    try:
                        await conn.execute(
                            text(
                                "SELECT set_config('app.actor_type', 'system', true), "
                                "set_config('app.actor_id', 'sys:spoof', true)"
                            )
                        )
                        with pytest.raises(ProgrammingError) as exc_info:
                            await conn.execute(
                                text(
                                    "SELECT * FROM "
                                    "public.spike_job01_discover_due_trip_transitions(NOW(), 10)"
                                )
                            )
                        assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
                    finally:
                        await tx.rollback()
    finally:
        await worker_engine.dispose()
        await worker_c2_engine.dispose()
        await app_engine.dispose()
        await mig_engine.dispose()
        teardown_spike_job01_roles_and_schema(migrator_db_url)
        await _cleanup_all_tables(migrator_db_url)


async def test_exp_job_02_retries_poison_pill_isolation_and_error_redaction(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """EXP-JOB-02: Mixed 20-job workload — backoff, permanent/unknown DLQ, zero HOL blocking."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    setup_spike_job01_roles_and_schema(migrator_db_url)
    worker_engine = create_async_db_engine(
        build_spike_worker_db_url(app_db_url),
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    sf = create_session_factory(worker_engine)
    clock = _MutableClock(datetime(2026, 12, 10, 15, 0, 0, tzinfo=UTC))
    outbox = SpikeOutboxService(sf, clock=clock)

    attempts: dict[str, int] = {}
    succeeded_valid: list[str] = []

    async def _transient_handler(ctx: JobContext) -> None:
        n = attempts.get(ctx.dedup_key, 0) + 1
        attempts[ctx.dedup_key] = n
        if n < 3:
            raise RetryableJobError(
                error_code="UPSTREAM_503",
                safe_summary=(
                    "Failure with secret Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"
                ),
            )

    async def _permanent_handler(ctx: JobContext) -> None:
        _ = ctx
        raise PermanentJobError(
            error_code="INVALID_PAYLOAD",
            safe_summary="Bad DSN postgresql+psycopg://user:pass@127.0.0.1:5432/db",
        )

    async def _valid_handler(ctx: JobContext) -> None:
        succeeded_valid.append(ctx.dedup_key)

    runner = SpikeJobRunner(
        session_factory=sf,
        handlers={
            "exp2.transient": _transient_handler,
            "exp2.permanent": _permanent_handler,
            "exp2.valid": _valid_handler,
        },
        clock=clock,
        worker_id="exp2-worker",
        backoff_base_seconds=2.0,
        backoff_max_seconds=30.0,
    )

    try:
        # Enqueue 20 mixed jobs: 4 transient, 3 permanent, 3 unknown, 10 valid.
        for i in range(4):
            await outbox.enqueue(
                SpikeOutboxInput("exp2.transient", f"exp2-tr-{i}", "test", f"tr-{i}", {})
            )
        for i in range(3):
            await outbox.enqueue(
                SpikeOutboxInput("exp2.permanent", f"exp2-pm-{i}", "test", f"pm-{i}", {})
            )
        for i in range(3):
            await outbox.enqueue(
                SpikeOutboxInput("exp2.unknown_type", f"exp2-uk-{i}", "test", f"uk-{i}", {})
            )
        for i in range(10):
            await outbox.enqueue(
                SpikeOutboxInput("exp2.valid", f"exp2-ok-{i}", "test", f"ok-{i}", {})
            )

        assert await outbox.dispatch_batch(batch_size=50, max_attempts=4) == 20

        # Cycle 1: All 10 valid jobs succeed without HOL blocking; permanent & unknown DLQ in 1 try.
        await runner.run_batch(max_slots=25)
        assert len(succeeded_valid) == 10

        # Advance clock past exponential backoffs for attempt 2 and attempt 3.
        clock.advance(timedelta(seconds=10))
        await runner.run_batch(max_slots=10)
        clock.advance(timedelta(seconds=20))
        await runner.run_batch(max_slots=10)

        assert all(attempts[f"exp2-tr-{i}"] == 3 for i in range(4))

        async with worker_engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT dedup_key, status, attempt_count, last_error_code, "
                        "       last_error_summary "
                        "FROM public.spike_job01_job_records"
                    )
                )
            ).all()
            by_key = {str(r[0]): r for r in rows}
            for i in range(4):
                assert by_key[f"exp2-tr-{i}"][1] == "SUCCEEDED"
                assert by_key[f"exp2-tr-{i}"][2] == 3
            for i in range(3):
                assert by_key[f"exp2-pm-{i}"][1] == "DEAD_LETTER"
                assert by_key[f"exp2-pm-{i}"][2] == 1
                assert "postgresql" not in (by_key[f"exp2-pm-{i}"][4] or "")
                assert by_key[f"exp2-uk-{i}"][1] == "DEAD_LETTER"
                assert by_key[f"exp2-uk-{i}"][3] == "UNKNOWN_HANDLER"
            for row in rows:
                assert "eyJ" not in (row[4] or "")
                assert "Bearer" not in (row[4] or "")
    finally:
        await worker_engine.dispose()
        teardown_spike_job01_roles_and_schema(migrator_db_url)


async def test_exp_job_03_dedup_a_to_b_to_a_rescheduling_and_notification_seam(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """EXP-JOB-03: A->B->A rescheduling for BOTH lifecycle jobs and notifications, plus cancel."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    setup_spike_job01_roles_and_schema(migrator_db_url)
    worker_engine = create_async_db_engine(
        build_spike_worker_db_url(app_db_url),
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    sf = create_session_factory(worker_engine)
    now = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    outbox = SpikeOutboxService(sf, clock=clock)

    trip_id = uuid4()
    acct_id = uuid4()
    checklist_id = uuid4()
    time_a = now + timedelta(hours=2)
    time_b = now + timedelta(hours=5)

    current_gen: dict[str, int] = {"lifecycle": 1, "notify": 1}
    delivered_lifecycle: list[tuple[str, int]] = []
    delivered_notifications: list[tuple[str, int]] = []

    async def _handle_lifecycle(ctx: JobContext) -> None:
        if int(ctx.payload["schedule_generation"]) != current_gen["lifecycle"]:
            return  # Stale-generation defense-in-depth no-op.
        delivered_lifecycle.append((ctx.dedup_key, int(ctx.payload["schedule_generation"])))

    async def _handle_notify(ctx: JobContext) -> None:
        if int(ctx.payload["schedule_generation"]) != current_gen["notify"]:
            return
        delivered_notifications.append((ctx.dedup_key, int(ctx.payload["schedule_generation"])))

    runner = SpikeJobRunner(
        session_factory=sf,
        handlers={"trip.lifecycle.boundary": _handle_lifecycle, "notify.reminder": _handle_notify},
        clock=clock,
        worker_id="exp3-worker",
    )

    try:
        # 1. Schedule Time A (gen1) for lifecycle + notification; same-gen retry deduplicates.
        lc_gen1 = build_lifecycle_dedup_key(
            trip_id=trip_id, target_status="ACTIVE", boundary_utc=time_a, schedule_generation=1
        )
        nt_gen1 = build_notification_dedup_key(
            channel="local_push",
            recipient_account_id=acct_id,
            source_entity_type="checklist_item",
            source_entity_id=checklist_id,
            milestone_kind="T_MINUS_1D",
            occurrence_utc=time_a,
            schedule_generation=1,
        )
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "trip.lifecycle.boundary",
                    lc_gen1,
                    "trip",
                    str(trip_id),
                    {"schedule_generation": 1},
                    available_at=time_a,
                )
            )
            is not None
        )
        # Same-generation retry deduplicates cleanly (returns None).
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "trip.lifecycle.boundary",
                    lc_gen1,
                    "trip",
                    str(trip_id),
                    {"schedule_generation": 1},
                    available_at=time_a,
                )
            )
            is None
        )
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "notify.reminder",
                    nt_gen1,
                    "checklist_item",
                    str(checklist_id),
                    {"schedule_generation": 1},
                    available_at=time_a,
                )
            )
            is not None
        )
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "notify.reminder",
                    nt_gen1,
                    "checklist_item",
                    str(checklist_id),
                    {"schedule_generation": 1},
                    available_at=time_a,
                )
            )
            is None
        )
        assert await outbox.dispatch_batch(dispatch_future=True) == 2

        # 2. Move A -> B (gen2): cancel gen1, enqueue gen2 at time_b.
        current_gen["lifecycle"] = 2
        current_gen["notify"] = 2
        await outbox.cancel_pending_for_aggregate(
            aggregate_type="trip",
            aggregate_id=str(trip_id),
            dedup_prefix=f"trip.lifecycle:{trip_id}:ACTIVE:",
        )
        await outbox.cancel_pending_for_aggregate(
            aggregate_type="checklist_item",
            aggregate_id=str(checklist_id),
            dedup_prefix=f"notify:local_push:{acct_id}:checklist_item:{checklist_id}:",
        )
        lc_gen2 = build_lifecycle_dedup_key(
            trip_id=trip_id, target_status="ACTIVE", boundary_utc=time_b, schedule_generation=2
        )
        nt_gen2 = build_notification_dedup_key(
            channel="local_push",
            recipient_account_id=acct_id,
            source_entity_type="checklist_item",
            source_entity_id=checklist_id,
            milestone_kind="T_MINUS_1D",
            occurrence_utc=time_b,
            schedule_generation=2,
        )
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "trip.lifecycle.boundary",
                    lc_gen2,
                    "trip",
                    str(trip_id),
                    {"schedule_generation": 2},
                    available_at=time_b,
                )
            )
            is not None
        )
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "notify.reminder",
                    nt_gen2,
                    "checklist_item",
                    str(checklist_id),
                    {"schedule_generation": 2},
                    available_at=time_b,
                )
            )
            is not None
        )
        assert await outbox.dispatch_batch(dispatch_future=True) == 2

        # 3. Move B -> back to Time A (gen3): MUST NOT be suppressed by cancelled gen1!
        current_gen["lifecycle"] = 3
        current_gen["notify"] = 3
        await outbox.cancel_pending_for_aggregate(
            aggregate_type="trip",
            aggregate_id=str(trip_id),
            dedup_prefix=f"trip.lifecycle:{trip_id}:ACTIVE:",
        )
        await outbox.cancel_pending_for_aggregate(
            aggregate_type="checklist_item",
            aggregate_id=str(checklist_id),
            dedup_prefix=f"notify:local_push:{acct_id}:checklist_item:{checklist_id}:",
        )
        lc_gen3 = build_lifecycle_dedup_key(
            trip_id=trip_id, target_status="ACTIVE", boundary_utc=time_a, schedule_generation=3
        )
        nt_gen3 = build_notification_dedup_key(
            channel="local_push",
            recipient_account_id=acct_id,
            source_entity_type="checklist_item",
            source_entity_id=checklist_id,
            milestone_kind="T_MINUS_1D",
            occurrence_utc=time_a,
            schedule_generation=3,
        )
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "trip.lifecycle.boundary",
                    lc_gen3,
                    "trip",
                    str(trip_id),
                    {"schedule_generation": 3},
                    available_at=time_a,
                )
            )
            is not None
        )
        assert (
            await outbox.enqueue(
                SpikeOutboxInput(
                    "notify.reminder",
                    nt_gen3,
                    "checklist_item",
                    str(checklist_id),
                    {"schedule_generation": 3},
                    available_at=time_a,
                )
            )
            is not None
        )
        assert await outbox.dispatch_batch(dispatch_future=True) == 2

        # Advance to Time A -> ONLY gen3 delivers cleanly for BOTH lifecycle and notification!
        clock.advance(timedelta(seconds=2 * 3600 + 1))
        await runner.run_batch(max_slots=10)
        assert delivered_lifecycle == [(lc_gen3, 3)]
        assert delivered_notifications == [(nt_gen3, 3)]

        # 4. CancelTrip cancels a newly queued future intent cleanly (0 deliverables).
        trip_cancel_id = uuid4()
        cancel_key = build_lifecycle_dedup_key(
            trip_id=trip_cancel_id,
            target_status="ACTIVE",
            boundary_utc=now + timedelta(days=2),
            schedule_generation=1,
        )
        await outbox.enqueue(
            SpikeOutboxInput(
                "trip.lifecycle.boundary",
                cancel_key,
                "trip",
                str(trip_cancel_id),
                {"schedule_generation": 1},
                available_at=now + timedelta(days=2),
            )
        )
        await outbox.dispatch_batch(dispatch_future=True)
        _, cancelled_jobs = await outbox.cancel_pending_for_aggregate(
            aggregate_type="trip",
            aggregate_id=str(trip_cancel_id),
            dedup_prefix=f"trip.lifecycle:{trip_cancel_id}:",
        )
        assert cancelled_jobs == 1
    finally:
        await worker_engine.dispose()
        teardown_spike_job01_roles_and_schema(migrator_db_url)


async def test_exp_job_04_delayed_future_execution_and_queue_fairness(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """EXP-JOB-04: 500 future jobs (+7d) + 20 due jobs — zero premature claim, accurate gauges."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    setup_spike_job01_roles_and_schema(migrator_db_url)
    worker_engine = create_async_db_engine(
        build_spike_worker_db_url(app_db_url),
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    sf = create_session_factory(worker_engine)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    executed: list[str] = []

    async def _ok(ctx: JobContext) -> None:
        executed.append(ctx.dedup_key)

    runner = SpikeJobRunner(
        session_factory=sf, handlers={"exp4.job": _ok}, clock=clock, worker_id="exp4-worker"
    )
    metrics = SpikeStandingWorkerMetrics()

    try:
        future_at = now + timedelta(days=7)
        due_at = now - timedelta(seconds=5)
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("exp4_seed")
        ) as uow:
            rows = [
                {
                    "id": uuid4(),
                    "job_type": "exp4.job",
                    "dedup_key": f"exp4-fut-{i}",
                    "avail": future_at,
                    "now": now,
                }
                for i in range(500)
            ] + [
                {
                    "id": uuid4(),
                    "job_type": "exp4.job",
                    "dedup_key": f"exp4-due-{i}",
                    "avail": due_at,
                    "now": now,
                }
                for i in range(20)
            ]
            await uow.session.execute(
                text(
                    "INSERT INTO public.spike_job01_job_records ("
                    "  id, job_type, dedup_key, payload_json, status, attempt_count, "
                    "  max_attempts, available_at, created_at, updated_at"
                    ") VALUES ("
                    "  :id, :job_type, :dedup_key, '{}'::jsonb, 'PENDING', 0, 3, :avail, :now, :now"
                    ")"
                ),
                rows,
            )
            await uow.commit()

        await metrics.collect(sf, clock=clock)
        assert metrics.job_pending.labels(job_type="exp4.job")._value.get() == 20.0
        assert metrics.job_scheduled_future.labels(job_type="exp4.job")._value.get() == 500.0
        assert metrics.job_oldest_due_age_seconds.labels(job_type="exp4.job")._value.get() == 5.0

        outcomes = await runner.run_batch(max_slots=30)
        assert len(outcomes) == 20
        assert len(executed) == 20
        assert all(k.startswith("exp4-due-") for k in executed)

        await metrics.collect(sf, clock=clock)
        assert metrics.job_pending.labels(job_type="exp4.job")._value.get() == 0.0
        assert metrics.job_oldest_due_age_seconds.labels(job_type="exp4.job")._value.get() == 0.0
        assert metrics.job_scheduled_future.labels(job_type="exp4.job")._value.get() == 500.0
    finally:
        await worker_engine.dispose()
        teardown_spike_job01_roles_and_schema(migrator_db_url)


async def test_exp_job_05_audited_dlq_inspection_replay_and_terminal_discard(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """EXP-JOB-05: Unauthorized denial (403), sanitized listing, audited replay & DISCARDED."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)
    setup_spike_job01_roles_and_schema(migrator_db_url)
    worker_engine = create_async_db_engine(
        build_spike_worker_db_url(app_db_url),
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    sf = create_session_factory(worker_engine)
    now = datetime(2026, 12, 10, 16, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    audit_writer = AuditWriter(clock)
    metrics = SpikeStandingWorkerMetrics()

    operator = Principal(
        issuer="https://ops.local",
        subject="ops-admin-1",
        internal_account_id="ops-admin-acct",
        scopes=frozenset({"worker:admin"}),
    )
    denied_auth = _OperatorPolicyAuthorizer(allowed_actions=set())
    allowed_auth = _OperatorPolicyAuthorizer(
        allowed_actions={"worker.job.inspect", "worker.job.replay", "worker.job.discard"}
    )

    replayed_keys: list[str] = []

    async def _fixed_handler(ctx: JobContext) -> None:
        replayed_keys.append(ctx.dedup_key)

    runner = SpikeJobRunner(
        session_factory=sf,
        handlers={"exp5.fixable": _fixed_handler},
        clock=clock,
        worker_id="exp5-worker",
    )

    try:
        j_fixable = uuid4()
        j_poison = uuid4()
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("exp5_seed")
        ) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO public.spike_job01_job_records ("
                    "  id, job_type, dedup_key, payload_json, status, attempt_count, "
                    "  max_attempts, available_at, last_error_code, last_error_summary, "
                    "  created_at, updated_at, dead_lettered_at"
                    ") VALUES "
                    "  (:j1, 'exp5.fixable', 'dlq-fix-1', '{}'::jsonb, 'DEAD_LETTER', 3, 3, "
                    "   :now, 'UPSTREAM_503', 'Transient failure.', :now, :now, :now), "
                    "  (:j2, 'exp5.poison', 'dlq-poison-1', '{}'::jsonb, 'DEAD_LETTER', 1, 3, "
                    "   :now, 'UNKNOWN_HANDLER', 'No handler registered.', :now, :now, :now)"
                ),
                {"j1": j_fixable, "j2": j_poison, "now": now},
            )
            await uow.commit()

        await metrics.collect(sf, clock=clock)
        assert (
            metrics.job_dead_letter_count.labels(job_type="exp5.fixable")._value.get()
            + metrics.job_dead_letter_count.labels(job_type="exp5.poison")._value.get()
            == 2.0
        )

        # 1. Unauthorized operator denied with FORBIDDEN (zero DB changes).
        with pytest.raises(AppError) as denied_err:
            await spike_replay_dead_letter_job(
                sf,
                job_id=j_fixable,
                principal=operator,
                authorizer=denied_auth,
                audit_writer=audit_writer,
                clock=clock,
                reason="unauthorized attempt",
            )
        assert denied_err.value.code == ErrorCode.FORBIDDEN

        # 2. Authorized listing returns sanitized metadata for both DLQ jobs.
        listed = await spike_list_dead_letter_jobs(sf, principal=operator, authorizer=allowed_auth)
        assert len(listed) == 2

        # 3. Authorized replay of fixable job -> executes once + writes audit_events.
        await spike_replay_dead_letter_job(
            sf,
            job_id=j_fixable,
            principal=operator,
            authorizer=allowed_auth,
            audit_writer=audit_writer,
            clock=clock,
            reason="handler fixed after deploy",
        )
        assert await runner.run_batch(max_slots=5) == ["succeeded"]
        assert replayed_keys == ["dlq-fix-1"]

        await metrics.collect(sf, clock=clock)
        assert metrics.job_dead_letter_count.labels(job_type="exp5.fixable")._value.get() == 0.0
        assert metrics.job_dead_letter_count.labels(job_type="exp5.poison")._value.get() == 1.0

        # 4. Authorized terminal discard of poison pill -> DISCARDED + audit_events + DLQ=0.
        await spike_discard_dead_letter_job(
            sf,
            job_id=j_poison,
            principal=operator,
            authorizer=allowed_auth,
            audit_writer=audit_writer,
            clock=clock,
            reason="obsolete event type retired",
        )
        await metrics.collect(sf, clock=clock)
        assert metrics.job_dead_letter_count.labels(job_type="exp5.poison")._value.get() == 0.0

        async with worker_engine.connect() as conn:
            audit_actions = (
                await conn.scalars(
                    text(
                        "SELECT action FROM public.audit_events "
                        "WHERE target_type = 'job' ORDER BY occurred_at ASC, action ASC"
                    )
                )
            ).all()
            assert sorted(audit_actions) == [
                "worker.job.dead_letter_discarded",
                "worker.job.dead_letter_replayed",
            ]
    finally:
        await worker_engine.dispose()
        teardown_spike_job01_roles_and_schema(migrator_db_url)
        await _cleanup_all_tables(migrator_db_url)


async def test_exp_job_06_multiprocess_sigkill_lease_heartbeat_and_graceful_sigterm(
    app_db_url: str,
    migrator_db_url: str,
    tmp_path: Path,
) -> None:
    """EXP-JOB-06: Real 2-OS-process SIGKILL, >2x-lease heartbeat, lease-loss cancel, SIGTERM."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    setup_spike_job01_roles_and_schema(migrator_db_url)
    worker_url = build_spike_worker_db_url(app_db_url)
    worker_engine = create_async_db_engine(
        worker_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf = create_session_factory(worker_engine)
    mig_dsn = migrator_db_url.replace("postgresql+psycopg://", "postgresql://", 1)

    effect_table = f"_spike_job01_eff_{uuid4().hex[:8]}"
    with psycopg.connect(mig_dsn, autocommit=True) as conn:
        conn.execute(
            f"CREATE TABLE public.{effect_table} ("
            "  dedup_key varchar(255) PRIMARY KEY, "
            "  worker_id varchar(128) NOT NULL, "
            "  attempt_count integer NOT NULL"
            ");"
            f"GRANT SELECT, INSERT ON TABLE public.{effect_table} TO {SPIKE_WORKER_ROLE};"
        )

    sub_env = {**os.environ, "TP_SPIKE_WORKER_DB_URL": worker_url, "PYTHONPATH": str(BACKEND_ROOT)}
    harness_mod = "tests.integration.spike_job_01._spike_worker_subprocess"
    outbox = SpikeOutboxService(sf, clock=SystemUtcClock())

    try:
        # Part A: Long-running handler (>2x lease_seconds=1.5s, hold=3.2s) succeeds via heartbeat.
        hb_marker = tmp_path / "hb_done.json"
        await outbox.enqueue(SpikeOutboxInput("exp6.hb", "exp6-hb-1", "test", "hb-1", {}))
        await outbox.dispatch_batch()
        proc_hb = await asyncio.to_thread(
            lambda: subprocess.Popen(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    harness_mod,
                    "--mode",
                    "heartbeat",
                    "--worker-id",
                    "os-worker-hb",
                    "--job-type",
                    "exp6.hb",
                    "--effect-table",
                    effect_table,
                    "--lease-seconds",
                    "1.5",
                    "--hold-seconds",
                    "3.2",
                    "--marker-file",
                    str(hb_marker),
                ],
                cwd=str(BACKEND_ROOT),
                env=sub_env,
            )
        )
        assert await asyncio.to_thread(proc_hb.wait, 25) == 0
        hb_info = json.loads(hb_marker.read_text(encoding="utf-8"))
        assert int(hb_info["renewals_completed"]) >= 2

        # Part B: Lease-loss cancellation — if renew_lease fails, handler cancels <= 1s.
        cancelled_seen = False

        async def _slow_lost_handler(ctx: JobContext) -> None:
            nonlocal cancelled_seen
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                cancelled_seen = True
                raise

        loss_runner = SpikeJobRunner(
            session_factory=sf,
            handlers={"exp6.loss": _slow_lost_handler},
            clock=SystemUtcClock(),
            worker_id="loss-worker",
            lease_seconds=3.0,
            enable_heartbeat=True,
            heartbeat_interval_seconds=0.15,
        )
        await outbox.enqueue(SpikeOutboxInput("exp6.loss", "exp6-loss-1", "test", "l-1", {}))
        await outbox.dispatch_batch()
        claimed_loss = await loss_runner.claim_one()
        assert claimed_loss is not None
        # Steal the lease token in DB to simulate another worker reclaiming it.
        async with worker_engine.begin() as w_conn:
            await w_conn.execute(
                text(
                    "UPDATE public.spike_job01_job_records "
                    "SET lease_token = :stolen, leased_by = 'thief-worker' WHERE id = :id"
                ),
                {"stolen": uuid4(), "id": claimed_loss.job_id},
            )
        t0 = time.perf_counter()
        loss_outcome = await loss_runner.execute_claimed(claimed_loss)
        elapsed = time.perf_counter() - t0
        assert loss_outcome == "lease_lost"
        assert cancelled_seen is True
        assert loss_runner.lease_loss_cancellations == 1
        assert elapsed < 1.0

        # Part C: 2 Real OS Worker Subprocesses — SIGKILL Worker 1, Worker 2 reclaims once.
        crash_marker = tmp_path / "crash_ready.json"
        await outbox.enqueue(SpikeOutboxInput("exp6.crash", "exp6-crash-1", "test", "c-1", {}))
        await outbox.dispatch_batch()
        proc_w1 = await asyncio.to_thread(
            lambda: subprocess.Popen(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    harness_mod,
                    "--mode",
                    "crash",
                    "--worker-id",
                    "os-worker-1",
                    "--job-type",
                    "exp6.crash",
                    "--lease-seconds",
                    "1.5",
                    "--marker-file",
                    str(crash_marker),
                ],
                cwd=str(BACKEND_ROOT),
                env=sub_env,
            )
        )
        try:
            for _ in range(300):
                if crash_marker.is_file():
                    break
                await asyncio.sleep(0.05)
            assert crash_marker.is_file(), "Worker 1 failed to claim crash job in time."
            w1_info = json.loads(crash_marker.read_text(encoding="utf-8"))
            proc_w1.kill()
            await asyncio.to_thread(proc_w1.wait, 10)
        finally:
            if proc_w1.poll() is None:
                proc_w1.kill()

        # Wait past 1.5s lease expiry, then launch Worker 2 to reclaim & finish.
        await asyncio.sleep(1.8)
        proc_w2 = await asyncio.to_thread(
            lambda: subprocess.Popen(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    harness_mod,
                    "--mode",
                    "reclaim",
                    "--worker-id",
                    "os-worker-2",
                    "--job-type",
                    "exp6.crash",
                    "--effect-table",
                    effect_table,
                    "--lease-seconds",
                    "5.0",
                ],
                cwd=str(BACKEND_ROOT),
                env=sub_env,
            )
        )
        assert await asyncio.to_thread(proc_w2.wait, 20) == 0

        # Late stale ACK from killed Worker 1's obsolete lease_token is rejected (0 rows).
        stale_runner = SpikeJobRunner(
            session_factory=sf, handlers={}, clock=SystemUtcClock(), worker_id="stale-w1"
        )
        assert (
            await stale_runner.ack_succeeded(
                job_id=UUID(str(w1_info["job_id"])),
                lease_token=UUID(str(w1_info["lease_token"])),
            )
            is False
        )

        # Part D: Graceful SIGTERM / stop_event drains strictly the active slot (<= 1 job of 10).
        stop_event = asyncio.Event()
        drained: list[str] = []

        async def _drain_handler(ctx: JobContext) -> None:
            drained.append(ctx.dedup_key)
            stop_event.set()  # Simulate SIGTERM arriving during slot #1.

        for i in range(10):
            await outbox.enqueue(
                SpikeOutboxInput("exp6.drain", f"exp6-drain-{i}", "test", f"d-{i}", {})
            )
        await outbox.dispatch_batch(batch_size=20)
        drain_runner = SpikeJobRunner(
            session_factory=sf,
            handlers={"exp6.drain": _drain_handler},
            clock=SystemUtcClock(),
            worker_id="drain-worker",
        )
        drain_outcomes = await drain_runner.run_batch(max_slots=10, stop_event=stop_event)
        assert drain_outcomes == ["succeeded"]
        assert len(drained) == 1

        async with worker_engine.connect() as w_conn:
            eff_rows = (
                await w_conn.execute(
                    text(
                        f"SELECT dedup_key, worker_id, attempt_count "  # noqa: S608
                        f"FROM public.{effect_table} ORDER BY dedup_key"
                    )
                )
            ).all()
            assert eff_rows == [
                ("exp6-crash-1", "os-worker-2", 2),
                ("exp6-hb-1", "os-worker-hb", 1),
            ]
    finally:
        await worker_engine.dispose()
        with psycopg.connect(mig_dsn, autocommit=True) as conn:
            conn.execute(f"DROP TABLE IF EXISTS public.{effect_table}")
        teardown_spike_job01_roles_and_schema(migrator_db_url)


async def test_exp_job_07_outage_catchup_compaction_and_tzdb_upgrade_audit(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """EXP-JOB-07: 6-day outage catch-up, concurrent sweepers, xid8 compaction & tzdb audit."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)
    setup_spike_job01_roles_and_schema(migrator_db_url)

    worker_url = build_spike_worker_db_url(app_db_url)
    w_eng_1 = create_async_db_engine(
        worker_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    w_eng_2 = create_async_db_engine(
        worker_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf_1 = create_session_factory(w_eng_1)
    sf_2 = create_session_factory(w_eng_2)
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )

    # Simulate Day 0 -> Day +6 worker outage.
    day0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    day6 = day0 + timedelta(days=6)
    clock = _MutableClock(day6)

    try:
        acct_id = uuid4()
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts ("
                    "  id, issuer, external_subject, external_identity_hash, display_name"
                    ") VALUES (:id, 'https://spike.local', 'sub-outage', :h, 'Outage Traveler')"
                ),
                {"id": acct_id, "h": f"ext:sha256:{'1' * 64}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.spike_job01_schedules ("
                    "  schedule_key, job_type, interval_seconds, next_run_at, enabled"
                    ") VALUES ('trip.lifecycle.catchup_sweep', 'trip.lifecycle', 60, :due, true)"
                ),
                {"due": day0},
            )

        # Trip A: Bangkok 20:00 +07:00 = 13:00Z on Day 5 -> due for ACTIVE.
        bkk_start = datetime(2026, 12, 6, 13, 0, 0, tzinfo=UTC)
        trip_a, _ = await _seed_planning_trip_with_boundaries(
            migrator_db_url,
            owner_account_id=acct_id,
            title="Trip A BKK Start",
            status="PLANNING",
            start_at_utc=bkk_start,
            end_at_utc=day6 + timedelta(days=5),
            materialized_events=[
                {
                    "event_id": "ev-fixed-local",
                    "title": "Dinner",
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-08",
                    "local_time": "19:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "derived_utc_instant": "2026-12-08T10:00:00Z",
                    "offset_at_confirmation_seconds": 32400,
                    "fold": 0,
                    "tzdb_version": "iana-2025a",
                }
            ],
        )
        # Trip B: 3-day trip (Day 1..Day 4) — BOTH start and end elapsed during 6-day outage!
        trip_b, _ = await _seed_planning_trip_with_boundaries(
            migrator_db_url,
            owner_account_id=acct_id,
            title="Trip B Spanned Outage",
            status="PLANNING",
            start_at_utc=day0 + timedelta(days=1),
            end_at_utc=day0 + timedelta(days=4),
        )
        # Trip C: ACTIVE trip whose end passed on Day 5 -> due for COMPLETED.
        trip_c, _ = await _seed_planning_trip_with_boundaries(
            migrator_db_url,
            owner_account_id=acct_id,
            title="Trip C Active Ended",
            status="ACTIVE",
            start_at_utc=day0 - timedelta(days=2),
            end_at_utc=day0 + timedelta(days=5),
        )
        # Trip D: Undated EXPLORING trip -> MUST remain untouched.
        trip_d, _ = await _seed_planning_trip_with_boundaries(
            migrator_db_url,
            owner_account_id=acct_id,
            title="Trip D Exploring",
            status="EXPLORING",
            start_at_utc=None,
            end_at_utc=None,
        )

        # Seed an old UPSERT and an old TOMBSTONE BEFORE the Day-6 lifecycle transitions so
        # their commit_xid precedes the live retention window (realistic chronological order).
        async with mig_engine.begin() as conn:
            old_ts = day0 - timedelta(days=60)
            await conn.execute(
                text(
                    "INSERT INTO public.sync_changes ("
                    "  scope_id, entity_type, entity_id, change_type, entity_version, "
                    "  origin_operation_id, payload_json, occurred_at"
                    ") VALUES "
                    "  (:sc, 'trip', :tid, 'UPSERT', 1, 'old-upsert', '{}'::jsonb, :old), "
                    "  (:sc, 'trip', :tid, 'TOMBSTONE', 2, 'old-tomb', '{}'::jsonb, :old)"
                ),
                {"sc": f"trip:{trip_d}", "tid": trip_d, "old": old_ts},
            )

        # Run 2 concurrent leader-safe sweepers simultaneously -> zero duplicate transitions!
        res_1, res_2 = await asyncio.gather(
            run_leader_safe_lifecycle_sweep(sf_1, clock=clock),
            run_leader_safe_lifecycle_sweep(sf_2, clock=clock),
        )
        all_tr = res_1 + res_2
        assert len(all_tr) == 3
        assert (len(res_1) == 3 and len(res_2) == 0) or (len(res_1) == 0 and len(res_2) == 3)

        # Running a follow-up sweep after interval passes is 100% idempotent (0 new transitions).
        clock.advance(timedelta(seconds=120))
        assert await run_leader_safe_lifecycle_sweep(sf_1, clock=clock) == []

        async with mig_engine.connect() as conn:
            st_rows = (
                await conn.execute(
                    text("SELECT id, status, version FROM public.trips ORDER BY title")
                )
            ).all()
            by_id = {r[0]: (str(r[1]), int(r[2])) for r in st_rows}
            assert by_id[trip_a] == ("ACTIVE", 2)
            assert by_id[trip_b] == ("COMPLETED", 2)
            assert by_id[trip_c] == ("COMPLETED", 2)
            assert by_id[trip_d] == ("EXPLORING", 1)

        # Execute xid8-safe compaction as tp_worker_spike.
        async with SqlAlchemyUnitOfWork(
            sf_1, actor_context=DbActorContext.system("compaction_worker")
        ) as uow:
            compact_row: tuple[Any, ...] = tuple(
                (
                    await uow.session.execute(
                        text("SELECT * FROM public.spike_job01_compact_sync_changes(:cutoff)"),
                        {"cutoff": day0 - timedelta(days=30)},
                    )
                ).one()
            )
            compacted, new_xid, new_seq = compact_row
            await uow.commit()
            assert compacted == 1  # Old UPSERT deleted; old TOMBSTONE strictly preserved!
            assert int(new_seq) > 0
            assert int(new_xid) > 0

        async with mig_engine.connect() as conn:
            tomb_cnt = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM public.sync_changes "
                    "WHERE origin_operation_id = 'old-tomb'"
                )
            )
            assert tomb_cnt == 1
            live_cnt = await conn.scalar(text("SELECT COUNT(*) FROM public.sync_changes"))
            assert live_cnt == 4  # 1 preserved TOMBSTONE + 3 live Day-6 lifecycle UPSERTs.

        # Execute non-destructive tzdb_version audit via tp_worker_spike + audit_tzdb_upgrade.
        async with SqlAlchemyUnitOfWork(
            sf_1, actor_context=DbActorContext.system("tzdb_audit_worker")
        ) as uow:
            plans = (
                await uow.session.execute(
                    text(
                        "SELECT * FROM public.spike_job01_list_plans_for_tzdb_audit("
                        "'iana-2026f', 50)"
                    )
                )
            ).all()
            await uow.commit()
        assert len(plans) == 1
        raw_ev = plans[0][4][0]
        # Rehydrate and verify non-destructive audit runs cleanly without mutating DB JSON.
        ev = FixedLocalEvent.create(
            event_id=raw_ev["event_id"],
            title=raw_ev["title"],
            local_date=datetime.fromisoformat(raw_ev["local_date"]).date(),
            local_time=datetime.fromisoformat(f"2026-01-01T{raw_ev['local_time']}").time(),
            iana_timezone=raw_ev["iana_timezone"],
            tz_provider=ZoneInfoTzProvider(tzdb_version="iana-2025a"),
        )
        findings = audit_tzdb_upgrade(
            (ev,), new_tz_provider=ZoneInfoTzProvider(tzdb_version="iana-2026f")
        )
        assert isinstance(findings, tuple)
        # Ensure original DB materialized_events_json was untouched (still iana-2025a).
        async with mig_engine.connect() as conn:
            stored_ver = await conn.scalar(
                text(
                    "SELECT materialized_events_json->0->>'tzdb_version' "
                    "FROM public.trip_plans WHERE trip_id = :tid"
                ),
                {"tid": trip_a},
            )
            assert stored_ver == "iana-2025a"
            _ = FixedInstantEvent  # Verify temporal import parity.
    finally:
        await w_eng_1.dispose()
        await w_eng_2.dispose()
        await mig_engine.dispose()
        teardown_spike_job01_roles_and_schema(migrator_db_url)
        await _cleanup_all_tables(migrator_db_url)


async def test_exp_job_08_standing_metrics_restart_persistence_and_cardinality(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """EXP-JOB-08: Live /metrics & /health/live, restart DLQ persistence, zero ID cardinality."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)
    setup_spike_job01_roles_and_schema(migrator_db_url)
    worker_engine = create_async_db_engine(
        build_spike_worker_db_url(app_db_url),
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    sf = create_session_factory(worker_engine)
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    now = datetime(2026, 12, 10, 18, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    server: SpikeLoopbackMetricsServer | None = None
    try:
        acct_id = uuid4()
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts ("
                    "  id, issuer, external_subject, external_identity_hash, display_name"
                    ") VALUES (:id, 'https://spike.local', 'sub-metrics', :h, 'Metrics User')"
                ),
                {"id": acct_id, "h": f"ext:sha256:{'2' * 64}"},
            )
        overdue_trip, _ = await _seed_planning_trip_with_boundaries(
            migrator_db_url,
            owner_account_id=acct_id,
            title="Overdue Trip",
            status="PLANNING",
            start_at_utc=now - timedelta(seconds=120),
            end_at_utc=now + timedelta(days=2),
        )
        dlq_job_id = uuid4()
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("exp8_seed")
        ) as uow:
            await uow.session.execute(
                text(
                    "INSERT INTO public.spike_job01_job_records ("
                    "  id, job_type, dedup_key, payload_json, status, attempt_count, "
                    "  max_attempts, available_at, created_at, updated_at, dead_lettered_at"
                    ") VALUES ("
                    "  :jid, 'trip.lifecycle', 'exp8-dlq', '{}'::jsonb, 'DEAD_LETTER', 3, 3, "
                    "  :now, :now, :now, :now"
                    ")"
                ),
                {"jid": dlq_job_id, "now": now},
            )
            await uow.commit()

        # Instantiate a FRESH metrics registry (simulating worker process restart!).
        fresh_metrics = SpikeStandingWorkerMetrics()
        await fresh_metrics.collect(sf, clock=clock)
        server = SpikeLoopbackMetricsServer(fresh_metrics)
        await server.start()
        assert server.bound_port is not None

        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.bound_port}") as client:
            r_live = await client.get("/health/live")
            assert r_live.status_code == 200
            assert r_live.json()["status"] == "ok"

            r_met = await client.get("/metrics")
            assert r_met.status_code == 200
            body = r_met.text
            assert 'job_dead_letter_count{job_type="trip.lifecycle"} 1.0' in body
            assert "trip_lifecycle_overdue_count 1.0" in body
            assert "trip_lifecycle_transition_lag_seconds 120.0" in body
            # Zero high-cardinality UUIDs or secrets in Prometheus output.
            assert str(overdue_trip) not in body
            assert str(dlq_job_id) not in body
            assert str(acct_id) not in body
            assert fresh_metrics.sample_count() < 500
    finally:
        if server is not None:
            await server.close()
        await worker_engine.dispose()
        await mig_engine.dispose()
        teardown_spike_job01_roles_and_schema(migrator_db_url)
        await _cleanup_all_tables(migrator_db_url)
