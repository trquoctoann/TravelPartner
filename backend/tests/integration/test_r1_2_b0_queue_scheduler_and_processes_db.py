from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, date, datetime, timedelta
from datetime import time as wall_time
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.integration.conftest import assert_safe_worker_test_database_url
from tests.integration.test_trips_and_sync_db import _bootstrap_user
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings, load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.core.auth import Principal, TokenVerifier, derive_external_identity_hash
from travel_partner.core.clock import FixedClock
from travel_partner.core.ports import (
    JobContext,
    OutboxMessageInput,
    PermanentJobError,
    RetryableJobError,
)
from travel_partner.modules.itinerary.domain.temporal import (
    FixedLocalEvent,
    ZoneInfoTzProvider,
    audit_tzdb_upgrade,
)
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.metrics import WorkerMetrics
from travel_partner.platform.models import (
    JobRecordModel,
    JobScheduleModel,
    OutboxMessageModel,
)
from travel_partner.platform.outbox import (
    JobHandlerRegistry,
    JobRunner,
    OutboxDispatcher,
    OutboxWriter,
    PeriodicJobScheduler,
    build_lifecycle_dedup_key,
    build_notification_dedup_key,
    collect_job_queue_snapshot,
    enqueue_job_in_session,
    is_future_milestone,
    schedule_generation_matches,
)
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork
from travel_partner.platform.worker_db import (
    apply_trip_lifecycle_transition,
    compact_sync_changes,
    discover_due_trip_transitions,
    list_plans_for_tzdb_audit,
    purge_expired_operational_records,
)

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]
_JWT_SAMPLE = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c2VyLTEyMyJ9.signaturepart"
_DSN_SAMPLE = "postgresql+psycopg://tp_worker:super_secret_pw@127.0.0.1:5432/travel_partner_test"


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class _StaticTokenVerifier(TokenVerifier):
    def __init__(self, principals_by_token: dict[str, Principal]) -> None:
        self._principals = principals_by_token

    async def verify(self, token: str) -> Principal:
        return self._principals[token]


def _spawn_worker_process(
    cmd: list[str],
    *,
    env: dict[str, str],
    new_process_group: bool = False,
) -> subprocess.Popen[str]:
    kwargs: dict[str, Any] = {
        "cwd": str(BACKEND_ROOT),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
    }
    if new_process_group and sys.platform == "win32":
        kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return subprocess.Popen(cmd, **kwargs)  # noqa: S603


async def _wait_for_file(
    path: Path,
    proc: subprocess.Popen[str],
    *,
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while not await asyncio.to_thread(path.exists):
        if proc.poll() is not None:
            stdout, stderr = await asyncio.to_thread(proc.communicate, None, 3)
            raise AssertionError(
                f"Subprocess exited prematurely (rc={proc.returncode}): "
                f"stdout={stdout!r} stderr={stderr!r}"
            )
        if time.monotonic() > deadline:
            raise AssertionError(f"Timed out waiting for marker file {path}")
        await asyncio.sleep(0.05)
    raw = await asyncio.to_thread(path.read_text, "utf-8")
    return dict(json.loads(raw))


async def _cleanup_prefix(migrator_db_url: str, prefix: str) -> None:
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        async with mig_engine.begin() as conn:
            await conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}%"))
            )
            await conn.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.like(f"{prefix}%"))
            )
    finally:
        await mig_engine.dispose()


async def test_b0_job02_mixed_workload_retries_jitter_poison_pill_and_redaction(
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B0-JOB-02 / EXP-JOB-02: 20-job mixed workload, attempt-3 recovery, DLQ, zero secret leaks."""
    prefix = f"b0j2-{uuid4().hex[:8]}"
    now = datetime(2026, 12, 10, 9, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf = create_session_factory(worker_engine)
    writer = OutboxWriter(clock)

    succeeded_valid: list[str] = []
    succeeded_transient: list[str] = []
    transient_attempts: dict[str, int] = {}

    async def _valid_handler(ctx: JobContext) -> None:
        succeeded_valid.append(ctx.dedup_key)

    async def _transient_handler(ctx: JobContext) -> None:
        transient_attempts[ctx.dedup_key] = ctx.attempt_count
        if ctx.attempt_count < 3:
            raise RetryableJobError(
                error_code="UPSTREAM_503",
                safe_summary=f"Temp error with Bearer {_JWT_SAMPLE} and {_DSN_SAMPLE}",
            )
        succeeded_transient.append(ctx.dedup_key)

    async def _permanent_handler(_ctx: JobContext) -> None:
        raise PermanentJobError(
            error_code="INVALID_PAYLOAD",
            safe_summary=f"Bad token Bearer {_JWT_SAMPLE} on {_DSN_SAMPLE}",
        )

    registry = JobHandlerRegistry()
    registry.register(f"{prefix}.valid", _valid_handler)
    registry.register(f"{prefix}.transient", _transient_handler)
    registry.register(f"{prefix}.permanent", _permanent_handler)

    logger = logging.getLogger(f"test.b0_job02.{prefix}")
    logger.setLevel(logging.DEBUG)
    log_capture = _ListLogHandler()
    logger.addHandler(log_capture)

    dispatcher = OutboxDispatcher(
        sf,
        clock=clock,
        worker_id=f"disp-{prefix}",
        batch_size=30,
        default_max_attempts=4,
        logger=logger,
    )
    runner = JobRunner(
        sf,
        registry=registry,
        clock=clock,
        worker_id=f"run-{prefix}",
        batch_size=25,
        lease_seconds=30,
        backoff_base_seconds=2.0,
        backoff_max_seconds=30.0,
        logger=logger,
    )

    try:
        # Enqueue 20 mixed jobs: 3 permanent, 3 unknown, 4 transient, 10 valid (poison pills first
        # to prove zero head-of-line blocking of the 10 valid jobs).
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job02_seed")
        ) as uow:
            for i in range(3):
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.permanent",
                        dedup_key=f"{prefix}-perm-{i}",
                        aggregate_type="test",
                        aggregate_id=f"p-{i}",
                        payload={"kind": "permanent", "idx": i},
                    ),
                )
            for i in range(3):
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.unknown",
                        dedup_key=f"{prefix}-unk-{i}",
                        aggregate_type="test",
                        aggregate_id=f"u-{i}",
                        payload={"kind": "unknown", "idx": i},
                    ),
                )
            for i in range(4):
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.transient",
                        dedup_key=f"{prefix}-trans-{i}",
                        aggregate_type="test",
                        aggregate_id=f"t-{i}",
                        payload={"kind": "transient", "idx": i},
                    ),
                )
            for i in range(10):
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.valid",
                        dedup_key=f"{prefix}-valid-{i}",
                        aggregate_type="test",
                        aggregate_id=f"v-{i}",
                        payload={"kind": "valid", "idx": i},
                    ),
                )
            await uow.commit()

        assert await dispatcher.dispatch_batch() == 20

        # Poll 1: all 10 valid succeed immediately (zero HOL blocking); 3 perm + 3 unknown DLQ in 1.
        poll1_outcomes = await runner.run_batch()
        assert len(poll1_outcomes) == 20
        assert len(succeeded_valid) == 10
        assert poll1_outcomes.count("succeeded") == 10
        assert poll1_outcomes.count("dead_letter") == 6
        assert poll1_outcomes.count("retry") == 4

        # Inspect attempt-1 backoff bounds (2.0s .. 2.5s) and verify zero raw secrets persisted.
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job02_verify")
        ) as uow:
            rows = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}%"))
                )
            ).all()
            by_key = {row.dedup_key: row for row in rows}
            for i in range(3):
                perm = by_key[f"{prefix}-perm-{i}"]
                assert perm.status == "DEAD_LETTER"
                assert perm.attempt_count == 1
                assert perm.dead_lettered_at == now
                assert perm.last_error_code == "INVALID_PAYLOAD"
                assert perm.last_error_summary == "Job execution failed."

                unk = by_key[f"{prefix}-unk-{i}"]
                assert unk.status == "DEAD_LETTER"
                assert unk.attempt_count == 1
                assert unk.last_error_code == "UNKNOWN_HANDLER"

            for i in range(4):
                tr = by_key[f"{prefix}-trans-{i}"]
                assert tr.status == "PENDING"
                assert tr.attempt_count == 1
                assert tr.last_error_code == "UPSTREAM_503"
                assert tr.last_error_summary == "Job execution failed."
                delay_1 = (tr.available_at - now).total_seconds()
                assert 2.0 <= delay_1 <= 2.5

        # Attempt 2 (advance 3s -> past 2.5s jitter): fails again with attempt-2 backoff 4..5s.
        clock.advance(timedelta(seconds=3))
        poll2_time = clock.now()
        poll2_outcomes = await runner.run_batch()
        assert poll2_outcomes == ["retry", "retry", "retry", "retry"]

        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job02_verify")
        ) as uow:
            trans_rows = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}-trans-%"))
                )
            ).all()
            for tr in trans_rows:
                assert tr.attempt_count == 2
                delay_2 = (tr.available_at - poll2_time).total_seconds()
                assert 4.0 <= delay_2 <= 5.0

        # Attempt 3 (advance 6s -> past 5s bounded jitter): all 4 transient jobs recover cleanly!
        clock.advance(timedelta(seconds=6))
        poll3_outcomes = await runner.run_batch()
        assert poll3_outcomes == ["succeeded", "succeeded", "succeeded", "succeeded"]
        assert len(succeeded_transient) == 4
        assert all(att == 3 for att in transient_attempts.values())

        # Verify zero raw JWT or DSN appeared in stored DB errors OR emitted worker logs.
        all_logs = "\n".join(log_capture.messages)
        assert _JWT_SAMPLE not in all_logs
        assert "super_secret_pw" not in all_logs
        assert "postgresql+psycopg://" not in all_logs
    finally:
        logger.removeHandler(log_capture)
        await worker_engine.dispose()
        await _cleanup_prefix(migrator_db_url, prefix)


async def test_b0_job03_generation_superseding_a_to_b_to_a_cancellation_and_rollback(
    app_db_url: str,
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B0-JOB-03 / EXP-JOB-03: dedup, durable A->B->A race, cancel default, past-guard, rollback."""
    prefix = f"b0j3-{uuid4().hex[:8]}"
    gen_table = f"_b0_gen_{uuid4().hex[:10]}"
    now = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_sf = create_session_factory(app_engine)
    worker_sf = create_session_factory(worker_engine)
    writer = OutboxWriter(clock)

    trip_id = uuid4()
    acct_id = uuid4()
    checklist_id = uuid4()
    trip_b_id = uuid4()
    checklist_b_id = uuid4()
    time_a = now + timedelta(hours=2)
    time_b = now + timedelta(hours=6)

    delivered_lifecycle: list[tuple[str, int]] = []
    delivered_reminders: list[tuple[str, int]] = []
    stale_noops: list[str] = []

    async def _get_db_generation(entity_type: str, entity_id: str) -> int:
        async with worker_engine.connect() as conn:
            val = await conn.scalar(
                text(
                    f"SELECT generation FROM public.{gen_table} "  # noqa: S608
                    "WHERE entity_type = :et AND entity_id = :eid"
                ),
                {"et": entity_type, "eid": entity_id},
            )
            assert val is not None
            return int(val)

    async def _set_db_generation(session: Any, entity_type: str, entity_id: str, gen: int) -> None:
        await session.execute(
            text(
                f"INSERT INTO public.{gen_table} (entity_type, entity_id, generation) "  # noqa: S608
                "VALUES (:et, :eid, :g) "
                "ON CONFLICT (entity_type, entity_id) "
                "DO UPDATE SET generation = EXCLUDED.generation"
            ),
            {"et": entity_type, "eid": entity_id, "g": gen},
        )

    async def _lifecycle_handler(ctx: JobContext) -> None:
        auth_gen = await _get_db_generation("trip", str(ctx.payload["aggregate_id"]))
        job_gen = int(ctx.payload["schedule_generation"])
        if not schedule_generation_matches(
            authoritative_generation=auth_gen, job_generation=job_gen
        ):
            stale_noops.append(ctx.dedup_key)
            return
        delivered_lifecycle.append((ctx.dedup_key, job_gen))

    async def _reminder_handler(ctx: JobContext) -> None:
        auth_gen = await _get_db_generation("checklist_item", str(ctx.payload["aggregate_id"]))
        job_gen = int(ctx.payload["schedule_generation"])
        if not schedule_generation_matches(
            authoritative_generation=auth_gen, job_generation=job_gen
        ):
            stale_noops.append(ctx.dedup_key)
            return
        delivered_reminders.append((ctx.dedup_key, job_gen))

    registry = JobHandlerRegistry()
    registry.register(f"{prefix}.trip.lifecycle", _lifecycle_handler)
    registry.register(f"{prefix}.notify.reminder", _reminder_handler)

    dispatcher = OutboxDispatcher(worker_sf, clock=clock, worker_id=f"disp-{prefix}", batch_size=20)
    runner = JobRunner(
        worker_sf, registry=registry, clock=clock, worker_id=f"run-{prefix}", batch_size=20
    )
    created_keys: list[str] = []

    try:
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    f"CREATE TABLE public.{gen_table} ("
                    "  entity_type text NOT NULL, "
                    "  entity_id text NOT NULL, "
                    "  generation integer NOT NULL, "
                    "  PRIMARY KEY (entity_type, entity_id)"
                    ")"
                )
            )
            await conn.execute(
                text(
                    f"GRANT SELECT, INSERT, UPDATE ON TABLE public.{gen_table} TO tp_app, tp_worker"
                )
            )

        # Past-milestone guard (BR-08.9): past and exact-now milestones must be suppressed.
        assert is_future_milestone(now - timedelta(minutes=1), now=now) is False
        assert is_future_milestone(now, now=now) is False
        assert is_future_milestone(time_a, now=now) is True

        # 1. Enqueue gen1 at Time A (with duplicate same-generation retry collapsing via dedup_key).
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
        created_keys.extend([lc_gen1, nt_gen1])

        async with SqlAlchemyUnitOfWork(app_sf) as uow:
            await _set_db_generation(uow.session, "trip", str(trip_id), 1)
            await _set_db_generation(uow.session, "checklist_item", str(checklist_id), 1)
            first_lc = await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=f"{prefix}.trip.lifecycle",
                    dedup_key=lc_gen1,
                    aggregate_type="trip",
                    aggregate_id=str(trip_id),
                    payload={"schedule_generation": 1, "aggregate_id": str(trip_id)},
                    available_at=time_a,
                ),
            )
            dup_lc = await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=f"{prefix}.trip.lifecycle",
                    dedup_key=lc_gen1,
                    aggregate_type="trip",
                    aggregate_id=str(trip_id),
                    payload={"schedule_generation": 1, "aggregate_id": str(trip_id)},
                    available_at=time_a,
                ),
            )
            first_nt = await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=f"{prefix}.notify.reminder",
                    dedup_key=nt_gen1,
                    aggregate_type="checklist_item",
                    aggregate_id=str(checklist_id),
                    payload={"schedule_generation": 1, "aggregate_id": str(checklist_id)},
                    available_at=time_a,
                ),
            )
            dup_nt = await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=f"{prefix}.notify.reminder",
                    dedup_key=nt_gen1,
                    aggregate_type="checklist_item",
                    aggregate_id=str(checklist_id),
                    payload={"schedule_generation": 1, "aggregate_id": str(checklist_id)},
                    available_at=time_a,
                ),
            )
            assert first_lc is not None and dup_lc is None
            assert first_nt is not None and dup_nt is None
            await uow.commit()

        assert await dispatcher.dispatch_batch(dispatch_future=True) == 2

        # Advance to Time A and CLAIM both gen1 jobs into LEASED state (before gen2/gen3 happen!).
        clock.advance(timedelta(hours=2))
        claimed_gen1 = await runner.claim_batch(limit=10)
        assert {c.dedup_key for c in claimed_gen1} == {lc_gen1, nt_gen1}

        # 2. Durable reschedule A -> B (gen2) while gen1 is already LEASED.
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
        created_keys.extend([lc_gen2, nt_gen2])
        async with SqlAlchemyUnitOfWork(app_sf) as uow:
            await _set_db_generation(uow.session, "trip", str(trip_id), 2)
            await _set_db_generation(uow.session, "checklist_item", str(checklist_id), 2)
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=f"{prefix}.trip.lifecycle",
                    dedup_key=lc_gen2,
                    aggregate_type="trip",
                    aggregate_id=str(trip_id),
                    payload={"schedule_generation": 2, "aggregate_id": str(trip_id)},
                    available_at=time_b,
                ),
            )
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=f"{prefix}.notify.reminder",
                    dedup_key=nt_gen2,
                    aggregate_type="checklist_item",
                    aggregate_id=str(checklist_id),
                    payload={"schedule_generation": 2, "aggregate_id": str(checklist_id)},
                    available_at=time_b,
                ),
            )
            await uow.commit()
        assert await dispatcher.dispatch_batch(dispatch_future=True) == 2

        # 3. Rollback atomicity: failed source-mutation UoW MUST roll back BOTH cancellation & gen3.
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
        created_keys.extend([lc_gen3, nt_gen3])
        with pytest.raises(RuntimeError, match="simulated_mutation_abort"):
            async with SqlAlchemyUnitOfWork(app_sf) as uow:
                await _set_db_generation(uow.session, "trip", str(trip_id), 3)
                cancel_res = await writer.cancel_pending_for_aggregate(
                    uow.session,
                    aggregate_type="trip",
                    aggregate_id=str(trip_id),
                )
                assert cancel_res.cancelled_job_count == 1
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.trip.lifecycle",
                        dedup_key=lc_gen3,
                        aggregate_type="trip",
                        aggregate_id=str(trip_id),
                        payload={"schedule_generation": 3, "aggregate_id": str(trip_id)},
                        available_at=time_a,
                    ),
                )
                raise RuntimeError("simulated_mutation_abort")

        # Verify rollback kept gen2 PENDING, gen=2, and 0 gen3 rows!
        assert await _get_db_generation("trip", str(trip_id)) == 2
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b0_job03_verify")
        ) as uow:
            gen2_job = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key == lc_gen2)
                )
            ).one()
            assert gen2_job.status == "PENDING"
            assert gen2_job.cancelled_at is None
            assert (
                await uow.session.scalars(
                    select(OutboxMessageModel).where(OutboxMessageModel.dedup_key == lc_gen3)
                )
            ).one_or_none() is None

        # 4. Now commit reschedule B -> back to Time A (gen3) atomically!
        async with SqlAlchemyUnitOfWork(app_sf) as uow:
            await _set_db_generation(uow.session, "trip", str(trip_id), 3)
            await _set_db_generation(uow.session, "checklist_item", str(checklist_id), 3)
            c_trip = await writer.cancel_pending_for_aggregate(
                uow.session, aggregate_type="trip", aggregate_id=str(trip_id)
            )
            c_rem = await writer.cancel_pending_for_aggregate(
                uow.session, aggregate_type="checklist_item", aggregate_id=str(checklist_id)
            )
            assert c_trip.cancelled_job_count == 1
            assert c_rem.cancelled_job_count == 1
            assert (
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.trip.lifecycle",
                        dedup_key=lc_gen3,
                        aggregate_type="trip",
                        aggregate_id=str(trip_id),
                        payload={"schedule_generation": 3, "aggregate_id": str(trip_id)},
                        available_at=time_a,
                    ),
                )
                is not None
            )
            assert (
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.notify.reminder",
                        dedup_key=nt_gen3,
                        aggregate_type="checklist_item",
                        aggregate_id=str(checklist_id),
                        payload={"schedule_generation": 3, "aggregate_id": str(checklist_id)},
                        available_at=time_a,
                    ),
                )
                is not None
            )
            await uow.commit()
        assert await dispatcher.dispatch_batch(dispatch_future=True) == 2

        # Resume already-leased stale gen1 handlers -> 0 side effects!
        for stale_ctx in claimed_gen1:
            assert await runner.execute_claimed_job(stale_ctx) == "succeeded"
        assert set(stale_noops) == {lc_gen1, nt_gen1}
        assert delivered_lifecycle == []
        assert delivered_reminders == []

        # Run due gen3 jobs -> ONLY gen3 delivers cleanly at Time A!
        await runner.run_batch()
        assert delivered_lifecycle == [(lc_gen3, 3)]
        assert delivered_reminders == [(nt_gen3, 3)]

        # 5. Aggregate-wide default cancellation (dedup_prefix=None) cancels BOTH lifecycle and
        # reminder intents belonging to Trip A (both undispatched outbox AND dispatched jobs) while
        # preserving unrelated Trip B intents!
        trip_a_shared = uuid4()
        future_due = clock.now() + timedelta(hours=1)
        lc_a_disp = build_lifecycle_dedup_key(
            trip_id=trip_a_shared,
            target_status="ACTIVE",
            boundary_utc=future_due,
            schedule_generation=1,
        )
        nt_a_pending_outbox = build_notification_dedup_key(
            channel="local_push",
            recipient_account_id=acct_id,
            source_entity_type="trip",
            source_entity_id=trip_a_shared,
            milestone_kind="T_MINUS_1D",
            occurrence_utc=future_due,
            schedule_generation=1,
        )
        lc_b_keep = build_lifecycle_dedup_key(
            trip_id=trip_b_id,
            target_status="ACTIVE",
            boundary_utc=future_due,
            schedule_generation=1,
        )
        nt_b_keep = build_notification_dedup_key(
            channel="local_push",
            recipient_account_id=acct_id,
            source_entity_type="checklist_item",
            source_entity_id=checklist_b_id,
            milestone_kind="T_MINUS_1D",
            occurrence_utc=future_due,
            schedule_generation=1,
        )
        created_keys.extend([lc_a_disp, nt_a_pending_outbox, lc_b_keep, nt_b_keep])

        async with SqlAlchemyUnitOfWork(app_sf) as uow:
            await _set_db_generation(uow.session, "trip", str(trip_b_id), 1)
            await _set_db_generation(uow.session, "checklist_item", str(checklist_b_id), 1)
            # Enqueue Trip A lifecycle + Trip B intents and dispatch them into job_records.
            for inp in (
                OutboxMessageInput(
                    event_type=f"{prefix}.trip.lifecycle",
                    dedup_key=lc_a_disp,
                    aggregate_type="trip",
                    aggregate_id=str(trip_a_shared),
                    payload={"schedule_generation": 1, "aggregate_id": str(trip_a_shared)},
                    available_at=future_due,
                ),
                OutboxMessageInput(
                    event_type=f"{prefix}.trip.lifecycle",
                    dedup_key=lc_b_keep,
                    aggregate_type="trip",
                    aggregate_id=str(trip_b_id),
                    payload={"schedule_generation": 1, "aggregate_id": str(trip_b_id)},
                    available_at=future_due,
                ),
                OutboxMessageInput(
                    event_type=f"{prefix}.notify.reminder",
                    dedup_key=nt_b_keep,
                    aggregate_type="checklist_item",
                    aggregate_id=str(checklist_b_id),
                    payload={"schedule_generation": 1, "aggregate_id": str(checklist_b_id)},
                    available_at=future_due,
                ),
            ):
                assert await writer.enqueue(uow.session, inp) is not None
            await uow.commit()

        assert await dispatcher.dispatch_batch(dispatch_future=True) == 3

        # Enqueue Trip A reminder intent (left PENDING in outbox_messages) then cancel Trip A
        # with default dedup_prefix=None -> cancels BOTH dispatched lifecycle job AND pending
        # reminder outbox row under aggregate ("trip", str(trip_a_shared)).
        async with SqlAlchemyUnitOfWork(app_sf) as uow:
            assert (
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type=f"{prefix}.notify.reminder",
                        dedup_key=nt_a_pending_outbox,
                        aggregate_type="trip",
                        aggregate_id=str(trip_a_shared),
                        payload={"schedule_generation": 1, "aggregate_id": str(trip_a_shared)},
                        available_at=future_due,
                    ),
                )
                is not None
            )
            agg_cancel = await writer.cancel_pending_for_aggregate(
                uow.session,
                aggregate_type="trip",
                aggregate_id=str(trip_a_shared),
                dedup_prefix=None,
            )
            assert agg_cancel.cancelled_outbox_count == 1
            assert agg_cancel.cancelled_job_count == 1
            await uow.commit()

        # Verify Trip B intents still deliver cleanly when due while Trip A intents never run.
        clock.advance(timedelta(hours=2))
        assert await dispatcher.dispatch_batch(dispatch_future=True) == 0
        await runner.run_batch()
        assert (lc_b_keep, 1) in delivered_lifecycle
        assert (nt_b_keep, 1) in delivered_reminders
        assert all(k != lc_a_disp for k, _ in delivered_lifecycle)
        assert all(k != nt_a_pending_outbox for k, _ in delivered_reminders)
    finally:
        await app_engine.dispose()
        await worker_engine.dispose()
        async with mig_engine.begin() as conn:
            await conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.in_(created_keys))
            )
            await conn.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.in_(created_keys))
            )
            await conn.execute(text(f"DROP TABLE IF EXISTS public.{gen_table}"))
        await mig_engine.dispose()


async def test_b0_job04_future_delayed_isolation_and_fairness_gauges(
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B0-JOB-04 / EXP-JOB-04: 500 future (+7d) + 20 due jobs, 0 early claims, exact gauges."""
    prefix = f"b0j4-{uuid4().hex[:8]}"
    job_type = f"b0j4.{uuid4().hex[:8]}.job"
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf = create_session_factory(worker_engine)
    executed: list[str] = []

    async def _ok(ctx: JobContext) -> None:
        executed.append(ctx.dedup_key)

    registry = JobHandlerRegistry()
    registry.register(job_type, _ok)
    metrics = WorkerMetrics(allowed_job_types=(job_type,))
    runner = JobRunner(
        sf,
        registry=registry,
        clock=clock,
        worker_id=f"run-{prefix}",
        batch_size=30,
        metrics=metrics,
    )

    try:
        future_at = now + timedelta(days=7)
        due_at = now - timedelta(seconds=5)
        rows = [
            {
                "id": uuid4(),
                "job_type": job_type,
                "dedup_key": f"{prefix}-fut-{i}",
                "source_outbox_id": None,
                "payload_json": {"idx": i},
                "status": "PENDING",
                "attempt_count": 0,
                "max_attempts": 3,
                "available_at": future_at,
                "created_at": now,
                "updated_at": now,
            }
            for i in range(500)
        ] + [
            {
                "id": uuid4(),
                "job_type": job_type,
                "dedup_key": f"{prefix}-due-{i}",
                "source_outbox_id": None,
                "payload_json": {"idx": i},
                "status": "PENDING",
                "attempt_count": 0,
                "max_attempts": 3,
                "available_at": due_at,
                "created_at": now,
                "updated_at": now,
            }
            for i in range(20)
        ]

        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job04_seed")
        ) as uow:
            await uow.session.execute(pg_insert(JobRecordModel).values(rows))
            await uow.commit()

        await collect_job_queue_snapshot(sf, clock=clock, metrics=metrics)
        assert metrics.job_pending.labels(job_type=job_type)._value.get() == 20.0
        assert metrics.job_oldest_due_age_seconds.labels(job_type=job_type)._value.get() == 5.0
        assert metrics.job_scheduled_future.labels(job_type=job_type)._value.get() == 500.0

        outcomes = await runner.run_batch(max_slots=30)
        assert len(outcomes) == 20
        assert all(o == "succeeded" for o in outcomes)
        assert len(executed) == 20
        assert all(k.startswith(f"{prefix}-due-") for k in executed)

        # Future-only queue: 0 due pending, 0 oldest due age (no stale-due false alert), 500 future!
        assert metrics.job_pending.labels(job_type=job_type)._value.get() == 0.0
        assert metrics.job_oldest_due_age_seconds.labels(job_type=job_type)._value.get() == 0.0
        assert metrics.job_scheduled_future.labels(job_type=job_type)._value.get() == 500.0
    finally:
        await worker_engine.dispose()
        await _cleanup_prefix(migrator_db_url, prefix)


async def test_b0_job06_os02_multiprocess_heartbeat_sigkill_fault_modes_and_os_signal_drain(
    worker_db_url: str,
    migrator_db_url: str,
    tmp_path: Path,
) -> None:
    """B0-JOB-06 & B0-OS-02: real OS workers (>2x lease, SIGKILL, OS drain) & 4 fault modes."""
    assert_safe_worker_test_database_url(
        worker_db_url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    prefix = f"b0j6-{uuid4().hex[:8]}"
    effect_table = f"_b0_eff_{uuid4().hex[:10]}"
    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf = create_session_factory(worker_engine)

    clean_env = os.environ.copy()
    clean_env["TP_TEST_WORKER_URL"] = worker_db_url
    clean_env["PYTHONPATH"] = str(BACKEND_ROOT / "src") + os.pathsep + str(BACKEND_ROOT)

    procs: list[subprocess.Popen[str]] = []
    try:
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    f"CREATE TABLE public.{effect_table} ("
                    "  dedup_key varchar(255) PRIMARY KEY, "
                    "  worker_id varchar(128) NOT NULL, "
                    "  attempt_count integer NOT NULL"
                    ")"
                )
            )
            await conn.execute(
                text(f"GRANT SELECT, INSERT ON TABLE public.{effect_table} TO tp_worker")
            )

        # --- PART A: Real OS worker running handler > 2x lease (2.8s vs 1s) with >= 2 renewals ---
        hb_job_type = f"{prefix}.hb"
        hb_key = f"{prefix}-hb-1"
        hb_now = datetime.now(UTC)
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job06_seed")
        ) as uow:
            await enqueue_job_in_session(
                uow.session,
                job_type=hb_job_type,
                dedup_key=hb_key,
                payload={"kind": "heartbeat"},
                available_at=hb_now,
                now=hb_now,
                max_attempts=3,
            )
            await uow.commit()

        hb_ready = tmp_path / "hb_ready.json"
        hb_result = tmp_path / "hb_result.json"
        proc_hb = await asyncio.to_thread(
            _spawn_worker_process,
            [
                sys.executable,
                "-m",
                "tests.integration._b0_worker_process_harness",
                "--mode",
                "heartbeat",
                "--worker-id",
                f"hb-w1-{prefix}",
                "--job-type",
                hb_job_type,
                "--effect-table",
                effect_table,
                "--lease-seconds",
                "1",
                "--hold-seconds",
                "2.8",
                "--ready-file",
                str(hb_ready),
                "--result-file",
                str(hb_result),
            ],
            env=clean_env,
        )
        procs.append(proc_hb)
        _, stderr_hb = await asyncio.to_thread(proc_hb.communicate, None, 20)
        assert proc_hb.returncode == 0, f"Heartbeat worker failed: {stderr_hb}"
        hb_info = json.loads(await asyncio.to_thread(hb_result.read_text, "utf-8"))
        assert hb_info["renewals"] >= 2, f"Expected >= 2 lease renewals, got {hb_info}"
        assert hb_info["runtime_closed"] is True

        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job06_verify")
        ) as uow:
            hb_row = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key == hb_key)
                )
            ).one()
            assert hb_row.status == "SUCCEEDED"
            assert hb_row.attempt_count == 1
            fx_count = await uow.session.scalar(
                text(
                    f"SELECT COUNT(*) FROM public.{effect_table} "  # noqa: S608
                    "WHERE dedup_key = :dk"
                ),
                {"dk": hb_key},
            )
            assert fx_count == 1

        # --- PART B: All 4 supervised fault/cancellation modes cancel AND join tasks <= 1.0s ---
        clock = FixedClock(datetime(2026, 12, 10, 15, 0, 0, tzinfo=UTC))

        async def _assert_fault_mode(
            mode_name: str,
            runner_cls: type[JobRunner],
            *,
            steal_lease: bool = False,
            outer_cancel: bool = False,
            handler_timeout: float | None = None,
        ) -> None:
            jt = f"{prefix}.{mode_name}"
            dk = f"{prefix}-{mode_name}"
            started_evt = asyncio.Event()
            cleanup_joined = False
            post_loss_effects = 0
            captured_task: asyncio.Task[None] | None = None

            async def _slow_handler(_ctx: JobContext) -> None:
                nonlocal cleanup_joined, post_loss_effects, captured_task
                captured_task = asyncio.current_task()
                started_evt.set()
                try:
                    await asyncio.sleep(30.0)
                    post_loss_effects += 1
                except asyncio.CancelledError:
                    await asyncio.sleep(0.02)
                    cleanup_joined = True
                    raise

            reg = JobHandlerRegistry()
            reg.register(jt, _slow_handler)
            test_runner = runner_cls(
                sf,
                registry=reg,
                clock=clock,
                worker_id=f"fault-{mode_name}",
                lease_seconds=2.0,
                handler_timeout_seconds=handler_timeout,
                enable_heartbeat=True,
                heartbeat_interval_seconds=0.1,
                heartbeat_timeout_seconds=0.15,
            )

            async with SqlAlchemyUnitOfWork(
                sf, actor_context=DbActorContext.system("b0_job06_fault")
            ) as uow:
                await enqueue_job_in_session(
                    uow.session,
                    job_type=jt,
                    dedup_key=dk,
                    payload={"mode": mode_name},
                    available_at=clock.now(),
                    now=clock.now(),
                    max_attempts=3,
                )
                await uow.commit()

            claimed = await test_runner.claim_batch(limit=1)
            assert len(claimed) == 1
            ctx = claimed[0]

            exec_task = asyncio.create_task(test_runner.execute_claimed_job(ctx))
            await asyncio.wait_for(started_evt.wait(), timeout=2.0)

            t0 = time.monotonic()
            if steal_lease:
                async with SqlAlchemyUnitOfWork(
                    sf, actor_context=DbActorContext.system("b0_job06_steal")
                ) as uow:
                    row = (
                        await uow.session.scalars(
                            select(JobRecordModel).where(JobRecordModel.id == ctx.job_id)
                        )
                    ).one()
                    row.lease_token = uuid4()
                    row.leased_by = "other-worker"
                    await uow.commit()
                outcome = await asyncio.wait_for(exec_task, timeout=1.0)
                assert outcome == "lease_lost"
                assert test_runner.lease_loss_cancellations == 1
            elif outer_cancel:
                exec_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(exec_task, timeout=1.0)
            elif handler_timeout is not None:
                outcome = await asyncio.wait_for(exec_task, timeout=1.5)
                assert outcome == "retry"
            else:
                outcome = await asyncio.wait_for(exec_task, timeout=1.0)
                assert outcome == "lease_lost"
                assert test_runner.lease_loss_cancellations == 1

            elapsed = time.monotonic() - t0
            assert elapsed <= 1.0, f"{mode_name} took {elapsed:.3f}s (> 1.0s)"
            assert cleanup_joined is True, f"{mode_name} did not join handler cleanup!"
            assert captured_task is not None and captured_task.done()
            assert post_loss_effects == 0

        # Mode 1: Lease theft (renew_lease -> False)
        await _assert_fault_mode("lease_theft", JobRunner, steal_lease=True)

        # Mode 2: Renewal exception (renew_lease raises RuntimeError)
        class _ErrorHeartbeatRunner(JobRunner):
            async def renew_lease(
                self,
                *,
                job_id: UUID,
                lease_token: UUID,
                lease_seconds: int | float | None = None,
            ) -> bool:
                _ = (job_id, lease_token, lease_seconds)
                raise RuntimeError("simulated DB blip")

        await _assert_fault_mode("hb_exception", _ErrorHeartbeatRunner)

        # Mode 3: Renewal timeout (renew_lease hangs beyond heartbeat_timeout_seconds)
        class _HangingHeartbeatRunner(JobRunner):
            async def renew_lease(
                self,
                *,
                job_id: UUID,
                lease_token: UUID,
                lease_seconds: int | float | None = None,
            ) -> bool:
                _ = (job_id, lease_token, lease_seconds)
                await asyncio.sleep(5.0)
                return True

        await _assert_fault_mode("hb_timeout", _HangingHeartbeatRunner)

        # Mode 4: Outer-caller cancellation (cancels & joins handler + hb, preserves CancelledError)
        await _assert_fault_mode("outer_cancel", JobRunner, outer_cancel=True)

        # Mode 5: Handler execution timeout (HANDLER_TIMEOUT -> retry, owned tasks joined)
        await _assert_fault_mode("handler_timeout", JobRunner, handler_timeout=0.25)

        # --- PART C: Real 2-OS-process SIGKILL crash -> Worker 2 reclaim & stale fencing ---
        crash_jt = f"{prefix}.crash"
        crash_key = f"{prefix}-crash-1"
        crash_now = datetime.now(UTC)
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job06_crash_seed")
        ) as uow:
            await enqueue_job_in_session(
                uow.session,
                job_type=crash_jt,
                dedup_key=crash_key,
                payload={"kind": "crash"},
                available_at=crash_now,
                now=crash_now,
                max_attempts=3,
            )
            await uow.commit()

        crash_ready = tmp_path / "crash_ready.json"
        proc_w1 = await asyncio.to_thread(
            _spawn_worker_process,
            [
                sys.executable,
                "-m",
                "tests.integration._b0_worker_process_harness",
                "--mode",
                "crash",
                "--worker-id",
                f"crash-w1-{prefix}",
                "--job-type",
                crash_jt,
                "--effect-table",
                effect_table,
                "--lease-seconds",
                "1",
                "--hold-seconds",
                "30",
                "--ready-file",
                str(crash_ready),
            ],
            env=clean_env,
        )
        procs.append(proc_w1)
        w1_claim = await _wait_for_file(crash_ready, proc_w1, timeout_seconds=10.0)
        stale_job_id = UUID(w1_claim["job_id"])
        stale_token = UUID(w1_claim["lease_token"])

        # Hard-kill Worker 1 (POSIX SIGKILL / Win32 TerminateProcess).
        proc_w1.kill()
        await asyncio.to_thread(proc_w1.wait, 5)

        # Wait past 1s lease expiry, then start Worker 2 to reclaim & finish.
        await asyncio.sleep(1.3)
        reclaim_result = tmp_path / "reclaim_result.json"
        proc_w2 = await asyncio.to_thread(
            _spawn_worker_process,
            [
                sys.executable,
                "-m",
                "tests.integration._b0_worker_process_harness",
                "--mode",
                "reclaim",
                "--worker-id",
                f"crash-w2-{prefix}",
                "--job-type",
                crash_jt,
                "--effect-table",
                effect_table,
                "--lease-seconds",
                "5",
                "--result-file",
                str(reclaim_result),
            ],
            env=clean_env,
        )
        procs.append(proc_w2)
        _, stderr_w2 = await asyncio.to_thread(proc_w2.communicate, None, 15)
        assert proc_w2.returncode == 0, f"Worker 2 reclaim failed: {stderr_w2}"

        # Verify stale Worker 1 lease token is fenced across ALL 4 mutations (renew/ack/retry/dlq).
        fence_runner = JobRunner(
            sf, registry=JobHandlerRegistry(), clock=clock, worker_id=f"stale-{prefix}"
        )
        assert await fence_runner.renew_lease(job_id=stale_job_id, lease_token=stale_token) is False
        assert (
            await fence_runner.ack_succeeded(job_id=stale_job_id, lease_token=stale_token) is False
        )
        assert (
            await fence_runner.schedule_retry(
                job_id=stale_job_id,
                lease_token=stale_token,
                attempt_count=1,
                error_code="STALE",
                safe_summary="stale",
            )
            is False
        )
        assert (
            await fence_runner.move_to_dead_letter(
                job_id=stale_job_id,
                lease_token=stale_token,
                error_code="STALE",
                safe_summary="stale",
            )
            is False
        )

        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job06_verify")
        ) as uow:
            reclaimed_row = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.id == stale_job_id)
                )
            ).one()
            assert reclaimed_row.status == "SUCCEEDED"
            assert reclaimed_row.attempt_count == 2
            fx_rows = (
                await uow.session.execute(
                    text(
                        f"SELECT worker_id, attempt_count FROM public.{effect_table} "  # noqa: S608
                        "WHERE dedup_key = :dk"
                    ),
                    {"dk": crash_key},
                )
            ).all()
            assert fx_rows == [(f"crash-w2-{prefix}", 2)]

        # --- PART D: Real OS stop signal (POSIX SIGTERM on Linux / SIGBREAK on Windows) ---
        drain_jt = f"{prefix}.drain"
        drain_now = datetime.now(UTC)
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job06_drain_seed")
        ) as uow:
            for i in range(5):
                await enqueue_job_in_session(
                    uow.session,
                    job_type=drain_jt,
                    dedup_key=f"{prefix}-drain-{i}",
                    payload={"idx": i},
                    available_at=drain_now + timedelta(milliseconds=i),
                    now=drain_now,
                    max_attempts=3,
                )
            await uow.commit()

        drain_ready = tmp_path / "drain_ready.json"
        drain_result = tmp_path / "drain_result.json"
        proc_drain = await asyncio.to_thread(
            _spawn_worker_process,
            [
                sys.executable,
                "-m",
                "tests.integration._b0_worker_process_harness",
                "--mode",
                "signal_drain",
                "--worker-id",
                f"drain-w-{prefix}",
                "--job-type",
                drain_jt,
                "--effect-table",
                effect_table,
                "--lease-seconds",
                "5",
                "--hold-seconds",
                "0.8",
                "--batch-size",
                "5",
                "--enable-metrics",
                "--ready-file",
                str(drain_ready),
                "--result-file",
                str(drain_result),
            ],
            env=clean_env,
            new_process_group=True,
        )
        procs.append(proc_drain)
        await _wait_for_file(drain_ready, proc_drain, timeout_seconds=10.0)

        # Deliver real OS stop signal while slot 1 of 5 is executing!
        if sys.platform == "win32":
            proc_drain.send_signal(getattr(signal, "CTRL_BREAK_EVENT"))  # noqa: B009
        else:
            proc_drain.send_signal(signal.SIGTERM)

        _, stderr_drain = await asyncio.to_thread(proc_drain.communicate, None, 15)
        assert proc_drain.returncode == 0, f"Signal drain worker failed: {stderr_drain}"
        drain_info = json.loads(await asyncio.to_thread(drain_result.read_text, "utf-8"))
        assert drain_info["completed_slots"] == 1
        assert drain_info["runtime_closed"] is True

        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job06_verify")
        ) as uow:
            drain_rows = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}-drain-%"))
                )
            ).all()
            statuses = [r.status for r in drain_rows]
            assert statuses.count("SUCCEEDED") == 1
            assert statuses.count("PENDING") == 4
            assert statuses.count("LEASED") == 0
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        await worker_engine.dispose()
        async with mig_engine.begin() as conn:
            await conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}%"))
            )
            await conn.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.like(f"{prefix}%"))
            )
            await conn.execute(text(f"DROP TABLE IF EXISTS public.{effect_table}"))
        await mig_engine.dispose()


async def test_b0_job07_os01_os03_scheduler_outage_compaction_tzdb_retention_and_b0_defaults(
    app_db_url: str,
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B0-JOB-07, B0-OS-01 & B0-OS-03: outage sweep, compaction bounds, tzdb, retention, B0 idle."""
    prefix = f"b0j7-{uuid4().hex[:8]}"
    day0 = datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)
    day6 = day0 + timedelta(days=6)
    clock = FixedClock(day6)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=6, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_sf = create_session_factory(worker_engine)

    acct_id = uuid4()
    trip_a_id = uuid4()  # PLANNING -> ACTIVE (Bangkok 20:00 +07:00 = 13:00Z Day 5)
    trip_b_id = uuid4()  # PLANNING -> COMPLETED (start Day 1, end Day 4, both elapsed)
    trip_c_id = uuid4()  # ACTIVE -> COMPLETED (end Day 5)
    trip_d_id = uuid4()  # EXPLORING (undated) -> untouched
    trip_deleted_id = uuid4()  # soft-deleted PLANNING -> rejected
    trip_revoked_id = uuid4()  # revoked owner membership -> rejected
    trip_terminal_id = uuid4()  # CANCELLED -> rejected
    plan_old_tz_id = uuid4()
    plan_curr_tz_id = uuid4()

    custom_sched_key = f"{prefix}.lifecycle.sweep"
    crash_sched_key = f"{prefix}.crash.sched"
    outbox_old_free_id = uuid4()
    outbox_old_fk_held_id = uuid4()
    job_old_done_id = uuid4()
    job_active_dlq_id = uuid4()
    job_active_pending_id = uuid4()
    job_active_leased_id = uuid4()
    idem_expired_id = uuid4()
    idem_live_id = uuid4()
    audit_keep_id = uuid4()
    tombstone_entity_id = uuid4()
    old_upsert_entity_id = uuid4()
    backdated_entity_id = uuid4()

    try:
        # --- 1. B0-OS-03 / B3-SCHED-01: Default B3 runtime registers all 5 production handlers
        #        and enables the 4 canonical schedules with 0 UNKNOWN_HANDLER DLQ churn, while
        #        explicit config pause (worker_enabled_schedules=()) keeps all 4 schedules paused.
        from travel_partner.bootstrap.worker_handlers import PRODUCTION_WORKER_JOB_TYPES

        paused_settings = load_worker_settings(
            env_file=None,
            database_enabled=True,
            database_url=worker_db_url,
            worker_batch_size=10,
            worker_enabled_schedules=(),
            metrics_enabled=False,
        )
        default_metrics = WorkerMetrics()
        default_runtime = create_worker_runtime(
            paused_settings,
            clock=clock,
            metrics=default_metrics,
        )
        async with default_runtime.lifespan() as resources:
            assert resources.registry.registered_types() == PRODUCTION_WORKER_JOB_TYPES
            dispatched, outcomes = await default_runtime.run_cycle()
            assert dispatched == 0
            assert outcomes == []
            assert resources.scheduler.last_poll_at == day6
            assert (
                default_metrics.queue_last_successful_poll_timestamp_seconds.labels(
                    stage="scheduler"
                )._value.get()
                == day6.timestamp()
            )
            # Confirm zero enabled schedules and zero UNKNOWN_HANDLER DLQ churn under paused config.
            async with SqlAlchemyUnitOfWork(
                worker_sf, actor_context=DbActorContext.system("b0_os03_verify")
            ) as uow:
                sched_enabled = await uow.session.scalar(
                    select(func.count(JobScheduleModel.schedule_key)).where(
                        JobScheduleModel.enabled.is_(True)
                    )
                )
                assert sched_enabled == 0
                unknown_dlq = await uow.session.scalar(
                    select(func.count(JobRecordModel.id)).where(
                        JobRecordModel.status == "DEAD_LETTER",
                        JobRecordModel.last_error_code == "UNKNOWN_HANDLER",
                    )
                )
                assert unknown_dlq == 0

        # --- 2. Seed Day-0..Day-6 outage fixtures, tzdb plans, compaction & retention fixtures ---
        async with mig_engine.begin() as conn:
            # Clean any leftover sync_changes / watermarks for deterministic compaction bounds.
            await conn.execute(text("DELETE FROM public.sync_changes"))
            await conn.execute(
                text(
                    "UPDATE public.sync_watermarks "
                    "SET min_retained_xid = '0'::xid8, min_retained_seq = 0, updated_at = :now "
                    "WHERE id = 1"
                ),
                {"now": day0},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.accounts ("
                    "  id, issuer, external_subject, external_identity_hash, display_name"
                    ") VALUES (:id, 'https://b0j7.local', :sub, :h, 'Outage Owner')"
                ),
                {
                    "id": acct_id,
                    "sub": f"sub-{prefix}",
                    "h": derive_external_identity_hash("https://b0j7.local", f"sub-{prefix}"),
                },
            )

            trips_seed = [
                # Trip A: PLANNING, start Day 5 13:00Z (= 20:00 +07:00), end Day 10
                (
                    trip_a_id,
                    "PLANNING",
                    day0 + timedelta(days=5, hours=13),
                    day0 + timedelta(days=10),
                    None,
                    "ACTIVE",
                ),
                # Trip B: PLANNING, start Day 1, end Day 4 (both elapsed -> direct COMPLETED!)
                (
                    trip_b_id,
                    "PLANNING",
                    day0 + timedelta(days=1),
                    day0 + timedelta(days=4),
                    None,
                    "ACTIVE",
                ),
                # Trip C: ACTIVE, start Day 1, end Day 5 -> COMPLETED
                (
                    trip_c_id,
                    "ACTIVE",
                    day0 + timedelta(days=1),
                    day0 + timedelta(days=5),
                    None,
                    "ACTIVE",
                ),
                # Trip D: EXPLORING undated -> untouched
                (trip_d_id, "EXPLORING", None, None, None, "ACTIVE"),
                # Soft-deleted PLANNING -> must not transition
                (
                    trip_deleted_id,
                    "PLANNING",
                    day0 + timedelta(days=1),
                    day0 + timedelta(days=2),
                    day0 + timedelta(hours=1),
                    "ACTIVE",
                ),
                # Revoked owner membership -> must not transition
                (
                    trip_revoked_id,
                    "PLANNING",
                    day0 + timedelta(days=1),
                    day0 + timedelta(days=2),
                    None,
                    "REVOKED",
                ),
                # Terminal CANCELLED -> must not transition
                (
                    trip_terminal_id,
                    "CANCELLED",
                    day0 + timedelta(days=1),
                    day0 + timedelta(days=2),
                    None,
                    "ACTIVE",
                ),
            ]
            for tid, st, sat, eat, del_at, mem_st in trips_seed:
                sc = f"trip:{tid}"
                await conn.execute(
                    text(
                        "INSERT INTO public.trips ("
                        "  id, owner_account_id, scope_id, mode, status, title, "
                        "  destination_summary, notes, base_currency, expected_travelers, "
                        "  start_timezone, end_timezone, start_at_utc, end_at_utc, "
                        "  version, deleted_at, created_at, updated_at"
                        ") VALUES ("
                        "  :tid, :aid, :sc, 'SOLO', :st, :title, 'Bangkok', '', 'THB', 1, "
                        "  'Asia/Bangkok', 'Asia/Bangkok', :sat, :eat, 1, :del_at, :c, :c"
                        ")"
                    ),
                    {
                        "tid": tid,
                        "aid": acct_id,
                        "sc": sc,
                        "st": st,
                        "title": f"Trip {st}",
                        "sat": sat,
                        "eat": eat,
                        "del_at": del_at,
                        "c": day0,
                    },
                )
                await conn.execute(
                    text(
                        "INSERT INTO public.trip_memberships ("
                        "  scope_id, account_id, trip_id, role, status, scope_version, key_epoch"
                        ") VALUES (:sc, :aid, :tid, 'OWNER', :mst, 1, 1)"
                    ),
                    {"sc": sc, "aid": acct_id, "tid": tid, "mst": mem_st},
                )

            # Seed aged UPSERT (> 30d) + aged TOMBSTONE (> 30d) BEFORE live Day-6 transitions.
            await conn.execute(
                text(
                    "INSERT INTO public.sync_changes ("
                    "  scope_id, entity_type, entity_id, change_type, entity_version, "
                    "  origin_operation_id, payload_json, occurred_at"
                    ") VALUES "
                    "  (:sc, 'trip', :old_u, 'UPSERT', 1, :op1, '{}'::jsonb, :old_ts), "
                    "  (:sc, 'trip', :old_t, 'TOMBSTONE', 2, :op2, '{}'::jsonb, :old_ts)"
                ),
                {
                    "sc": f"trip:{trip_a_id}",
                    "old_u": old_upsert_entity_id,
                    "old_t": tombstone_entity_id,
                    "op1": f"{prefix}-old-upsert",
                    "op2": f"{prefix}-old-tombstone",
                    "old_ts": day0 - timedelta(days=45),
                },
            )

            # Seed 2 trip_plans for non-destructive tzdb audit (1 outdated 2025a, 1 current 2026f).
            old_events = [
                {
                    "event_id": "evt-old-1",
                    "local_wall_datetime": "2026-12-06T09:00:00",
                    "iana_timezone": "Asia/Bangkok",
                    "utc_instant": "2026-12-06T02:00:00Z",
                    "offset_minutes": 420,
                    "fold": 0,
                    "tzdb_version": "iana-2025a",
                }
            ]
            curr_events = [
                {
                    "event_id": "evt-curr-1",
                    "local_wall_datetime": "2026-12-06T10:00:00",
                    "iana_timezone": "Asia/Bangkok",
                    "utc_instant": "2026-12-06T03:00:00Z",
                    "offset_minutes": 420,
                    "fold": 0,
                    "tzdb_version": "iana-2026f",
                }
            ]
            await conn.execute(
                text(
                    "INSERT INTO public.trip_plans ("
                    "  id, trip_id, scope_id, owner_account_id, plan_revision, "
                    "  plan_revision_id, total_days, materialized_events_json, "
                    "  created_at, updated_at"
                    ") VALUES "
                    "  (:p1, :ta, :sca, :aid, 1, 'rev-1', 5, CAST(:ev1 AS jsonb), :d0, :d0), "
                    "  (:p2, :tc, :scc, :aid, 1, 'rev-1', 5, CAST(:ev2 AS jsonb), :d0, :d0)"
                ),
                {
                    "p1": plan_old_tz_id,
                    "ta": trip_a_id,
                    "sca": f"trip:{trip_a_id}",
                    "aid": acct_id,
                    "ev1": json.dumps(old_events),
                    "p2": plan_curr_tz_id,
                    "tc": trip_c_id,
                    "scc": f"trip:{trip_c_id}",
                    "ev2": json.dumps(curr_events),
                    "d0": day0,
                },
            )

            # Seed operational retention fixtures (expired > 180d vs live < 180d idempotency,
            # aged terminal job vs active PENDING/LEASED/DEAD_LETTER, FK-held aged outbox, audit).
            await conn.execute(
                text(
                    "INSERT INTO public.idempotency_records ("
                    "  id, actor_id, operation_id, command_type, schema_version, "
                    "  payload_hash, fingerprint_hash, status, response_status_code, "
                    "  response_payload, created_at, updated_at, completed_at, expires_at"
                    ") VALUES "
                    "  (:i1, 'acct:ret', :op_exp, 'trip.create', '1', repeat('a', 64), "
                    "   repeat('b', 64), 'COMPLETED', 201, '{}'::jsonb, "
                    "   :c_old, :c_old, :c_old, :e_old), "
                    "  (:i2, 'acct:ret', :op_live, 'trip.create', '1', repeat('c', 64), "
                    "   repeat('d', 64), 'COMPLETED', 201, '{}'::jsonb, "
                    "   :c_new, :c_new, :c_new, :e_new)"
                ),
                {
                    "i1": idem_expired_id,
                    "op_exp": f"{prefix}-idem-exp",
                    "c_old": day6 - timedelta(days=220),
                    "e_old": day6 - timedelta(days=5),
                    "i2": idem_live_id,
                    "op_live": f"{prefix}-idem-live",
                    "c_new": day6 - timedelta(days=10),
                    "e_new": day6 + timedelta(days=175),
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.outbox_messages ("
                    "  id, event_type, dedup_key, aggregate_type, aggregate_id, payload_json, "
                    "  status, available_at, created_at, dispatched_at"
                    ") VALUES "
                    "  (:o1, 'ret.ev', :dk1, 'trip', :ta, '{}'::jsonb, "
                    "   'DISPATCHED', :old, :old, :old), "
                    "  (:o2, 'ret.ev', :dk2, 'trip', :ta, '{}'::jsonb, "
                    "   'DISPATCHED', :old, :old, :old)"
                ),
                {
                    "o1": outbox_old_free_id,
                    "dk1": f"{prefix}-out-old-free",
                    "o2": outbox_old_fk_held_id,
                    "dk2": f"{prefix}-out-old-fk-held",
                    "ta": str(trip_a_id),
                    "old": day6 - timedelta(days=45),
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.job_records ("
                    "  id, job_type, dedup_key, source_outbox_id, payload_json, status, "
                    "  attempt_count, max_attempts, available_at, lease_token, leased_by, "
                    "  leased_at, lease_expires_at, created_at, updated_at, completed_at, "
                    "  dead_lettered_at"
                    ") VALUES "
                    "  (:j1, 'ret.ev', :jdk1, :o1, '{}'::jsonb, 'SUCCEEDED', 1, 3, :old, "
                    "   NULL, NULL, NULL, NULL, :old, :old, :old, NULL), "
                    "  (:j2, 'ret.ev', :jdk2, :o2, '{}'::jsonb, 'DEAD_LETTER', 3, 3, :old, "
                    "   NULL, NULL, NULL, NULL, :old, :old, NULL, :old), "
                    "  (:j3, 'ret.ev', :jdk3, NULL, '{}'::jsonb, 'PENDING', 0, 3, :old, "
                    "   NULL, NULL, NULL, NULL, :old, :old, NULL, NULL), "
                    "  (:j4, 'ret.ev', :jdk4, NULL, '{}'::jsonb, 'LEASED', 1, 3, :old, "
                    "   :ltok, 'w-active', :d6, :lexp, :old, :old, NULL, NULL)"
                ),
                {
                    "j1": job_old_done_id,
                    "jdk1": f"{prefix}-job-old-done",
                    "o1": outbox_old_free_id,
                    "j2": job_active_dlq_id,
                    "jdk2": f"{prefix}-job-dlq",
                    "o2": outbox_old_fk_held_id,
                    "j3": job_active_pending_id,
                    "jdk3": f"{prefix}-job-pend",
                    "j4": job_active_leased_id,
                    "jdk4": f"{prefix}-job-leased",
                    "ltok": uuid4(),
                    "old": day6 - timedelta(days=45),
                    "d6": day6,
                    "lexp": day6 + timedelta(minutes=5),
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.audit_events ("
                    "  id, occurred_at, actor_id, actor_type, action, target_type, target_id, "
                    "  metadata_json"
                    ") VALUES ("
                    "  :id, :old, 'sys:ret_test', 'system', 'ret.keep', 'trip', :ta, '{}'::jsonb"
                    ")"
                ),
                {"id": audit_keep_id, "old": day6 - timedelta(days=400), "ta": str(trip_a_id)},
            )

        # --- 3. Negative boundary guards (premature completion, deleted, revoked, terminal) ---
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b0_job07_guard")
        ) as uow:
            premature = await apply_trip_lifecycle_transition(
                uow.session,
                trip_id=trip_a_id,
                expected_version=1,
                new_status="COMPLETED",
                origin_operation_id=f"sys:premature:{prefix}",
                now=day6,
                actor_id="sys:b0_job07_guard",
            )
            assert premature.applied is False
            assert premature.new_status == "PLANNING"

            for bad_tid in (trip_deleted_id, trip_revoked_id, trip_terminal_id):
                res = await apply_trip_lifecycle_transition(
                    uow.session,
                    trip_id=bad_tid,
                    expected_version=1,
                    new_status="ACTIVE",
                    origin_operation_id=f"sys:bad:{prefix}:{bad_tid}",
                    now=day6,
                    actor_id="sys:b0_job07_guard",
                )
                assert res.applied is False
            await uow.commit()

        # --- 4. Two concurrent PeriodicJobScheduler instances across 6-day outage + lock check ---
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b0_job07_sched_seed")
        ) as uow:
            uow.session.add(
                JobScheduleModel(
                    schedule_key=custom_sched_key,
                    job_type=f"{prefix}.trip.sweep",
                    payload_json={"mode": "outage_catchup"},
                    interval_seconds=60,
                    max_attempts=5,
                    next_run_at=day0 + timedelta(minutes=1),  # 6 days overdue!
                    enabled=True,
                    created_at=day0,
                    updated_at=day0,
                )
            )
            await uow.commit()

        s1 = PeriodicJobScheduler(
            worker_sf, clock=clock, worker_id=f"sched-1-{prefix}", lease_seconds=30
        )
        s2 = PeriodicJobScheduler(
            worker_sf, clock=clock, worker_id=f"sched-2-{prefix}", lease_seconds=30
        )
        tick_counts = await asyncio.gather(s1.tick(), s2.tick())
        assert sum(tick_counts) == 1  # Strictly ONE scheduler enqueued the single catch-up job!

        # Verify next_run_at jumped cleanly to day6 + 60s (no 8,640-occurrence backlog).
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b0_job07_verify")
        ) as uow:
            sched_row = (
                await uow.session.scalars(
                    select(JobScheduleModel).where(
                        JobScheduleModel.schedule_key == custom_sched_key
                    )
                )
            ).one()
            assert sched_row.last_run_at == day6
            assert sched_row.next_run_at == day6 + timedelta(seconds=60)
            assert sched_row.lease_token is None

        # Execute the scheduled outage sweep job; also assert ZERO DB row locks held during handler.
        transitions_applied: list[tuple[UUID, str, str, int]] = []
        row_locks_during_handler: list[int] = []

        async def _outage_sweep_handler(ctx: JobContext) -> None:
            # Verify no job_records/job_schedules row lock is held when handler begins I/O!
            async with mig_engine.connect() as lock_conn:
                locked = await lock_conn.scalar(
                    text(
                        "SELECT COUNT(*) FROM pg_locks l "
                        "JOIN pg_class c ON c.oid = l.relation "
                        "WHERE c.relname IN ('job_records', 'job_schedules') "
                        "  AND l.locktype = 'tuple' AND l.granted = true"
                    )
                )
                row_locks_during_handler.append(int(locked or 0))

            async with SqlAlchemyUnitOfWork(
                worker_sf, actor_context=DbActorContext.system("trip_lifecycle_worker")
            ) as uow:
                discovery = await discover_due_trip_transitions(uow.session, now=day6, limit=50)
                for item in discovery.items:
                    target: Literal["ACTIVE", "COMPLETED"] = (
                        "COMPLETED"
                        if (item.end_at_utc is not None and item.end_at_utc <= day6)
                        else "ACTIVE"
                    )
                    res = await apply_trip_lifecycle_transition(
                        uow.session,
                        trip_id=item.trip_id,
                        expected_version=item.version,
                        new_status=target,
                        origin_operation_id=f"sys:sweep:{ctx.job_id}:{item.trip_id}:{target}",
                        now=day6,
                        actor_id="sys:trip_lifecycle_worker",
                    )
                    if res.applied and res.previous_status and res.new_status and res.new_version:
                        transitions_applied.append(
                            (item.trip_id, res.previous_status, res.new_status, res.new_version)
                        )
                await uow.commit()

        reg = JobHandlerRegistry()
        reg.register(f"{prefix}.trip.sweep", _outage_sweep_handler)
        runner = JobRunner(worker_sf, registry=reg, clock=clock, worker_id=f"sweep-r-{prefix}")
        # Execute ONLY the scheduled sweep job (ignore our seeded retention PENDING job).
        sweep_jobs = await runner.claim_batch(limit=5)
        sweep_ctx = next(c for c in sweep_jobs if c.job_type == f"{prefix}.trip.sweep")
        # Release any other claimed job back (keep retention test row untouched).
        for other in sweep_jobs:
            if other.job_id != sweep_ctx.job_id:
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE public.job_records SET status='PENDING', attempt_count=0, "
                            "lease_token=NULL, leased_by=NULL, leased_at=NULL, "
                            "lease_expires_at=NULL WHERE id = :id"
                        ),
                        {"id": other.job_id},
                    )
        assert await runner.execute_claimed_job(sweep_ctx) == "succeeded"
        assert row_locks_during_handler == [0]

        assert set(transitions_applied) == {
            (trip_a_id, "PLANNING", "ACTIVE", 2),
            (trip_b_id, "PLANNING", "COMPLETED", 2),
            (trip_c_id, "ACTIVE", "COMPLETED", 2),
        }

        # Repeat sweep + stale version attempt -> 0 additional transitions/versions/sync/audit!
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("trip_lifecycle_worker")
        ) as uow:
            disc_after = await discover_due_trip_transitions(uow.session, now=day6, limit=50)
            assert disc_after.total_overdue_count == 0
            assert disc_after.items == ()
            stale_res = await apply_trip_lifecycle_transition(
                uow.session,
                trip_id=trip_a_id,
                expected_version=1,
                new_status="ACTIVE",
                origin_operation_id=f"sys:stale:{prefix}",
                now=day6,
                actor_id="sys:trip_lifecycle_worker",
            )
            assert stale_res.applied is False
            await uow.commit()

        # Verify Trip D (EXPLORING) untouched at v1.
        async with mig_engine.connect() as conn:
            d_row = (
                await conn.execute(
                    text("SELECT status, version FROM public.trips WHERE id = :id"),
                    {"id": trip_d_id},
                )
            ).one()
            assert (d_row[0], int(d_row[1])) == ("EXPLORING", 1)

        # --- 5. Compaction: safe xmin AND live-retention xid with backdated out-of-order row ---
        # Insert a backdated occurred_at row (-60d) COMMITTED AFTER live Day-6 rows!
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.sync_changes ("
                    "  scope_id, entity_type, entity_id, change_type, entity_version, "
                    "  origin_operation_id, payload_json, occurred_at"
                    ") VALUES ("
                    "  :sc, 'trip', :eid, 'UPSERT', 1, :op, '{}'::jsonb, :old_ts"
                    ")"
                ),
                {
                    "sc": f"trip:{trip_a_id}",
                    "eid": backdated_entity_id,
                    "op": f"{prefix}-backdated-ooo",
                    "old_ts": day0 - timedelta(days=60),
                },
            )

        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("sync_compactor")
        ) as uow:
            comp = await compact_sync_changes(
                uow.session, retention_cutoff=day6 - timedelta(days=30)
            )
            await uow.commit()

        # Exactly 1 aged pre-live UPSERT compacted; tombstone, backdated & 3 Day-6 rows kept!
        assert comp.compacted_rows == 1
        async with mig_engine.connect() as conn:
            remaining_ops = {
                str(op)
                for op in (
                    await conn.scalars(text("SELECT origin_operation_id FROM public.sync_changes"))
                ).all()
            }
            assert f"{prefix}-old-upsert" not in remaining_ops
            assert f"{prefix}-old-tombstone" in remaining_ops
            assert f"{prefix}-backdated-ooo" in remaining_ops
            live_min_xid = await conn.scalar(
                text(
                    "SELECT MIN(commit_xid)::text FROM public.sync_changes "
                    "WHERE occurred_at >= :cutoff"
                ),
                {"cutoff": day6 - timedelta(days=30)},
            )
            assert live_min_xid is not None
            assert int(comp.new_min_xid) < int(live_min_xid)

        # Live owner v2 sync pull still returns 200 OK with live Day-6 Trip A transition!
        owner_principal = Principal(
            subject=f"sub-{prefix}",
            issuer="https://b0j7.local",
            session_id=f"sess-{prefix}",
            issued_at=day6,
            token_role="authenticated",
        )
        app = create_app(
            load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer="https://b0j7.local",
                auth_audience="travel-partner-api",
                auth_jwks_url="https://b0j7.local/.well-known/jwks.json",
                metrics_enabled=False,
            ),
            clock=clock,
            token_verifier=_StaticTokenVerifier({"owner-tok": owner_principal}),
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            boot_acct_id, _ = await _bootstrap_user(
                client,
                token="owner-tok",
                device_id=f"dev-{prefix}",
                display_name="Outage Owner",
            )
            assert boot_acct_id == str(acct_id)
            pull_resp = await client.get(
                "/api/v1/sync/changes",
                params={
                    "protocol_version": 2,
                    "cursor": f"v2:{comp.new_min_xid}:{comp.new_min_seq}",
                    "limit": 50,
                },
                headers={"Authorization": "Bearer owner-tok"},
            )
            assert pull_resp.status_code == 200, pull_resp.text
            pull_body = pull_resp.json()
            trip_changes = [
                ch
                for ch in pull_body["changes"]
                if ch["entity_id"] == str(trip_a_id) and ch["change_type"] == "UPSERT"
            ]
            assert len(trip_changes) == 1
            assert trip_changes[0]["payload"]["status"] == "ACTIVE"
            assert trip_changes[0]["payload"]["version"] == 2

        # --- 6. Non-destructive tzdb upgrade audit leaves stored trip_plans untouched ---
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("tzdb_auditor")
        ) as uow:
            plans = await list_plans_for_tzdb_audit(
                uow.session, current_tzdb_version="iana-2026f", limit=50
            )
            assert [p.plan_id for p in plans] == [plan_old_tz_id]
            events_for_audit: list[FixedLocalEvent] = []
            for ev in plans[0].materialized_events_json:
                local_dt = datetime.fromisoformat(str(ev["local_wall_datetime"]))
                events_for_audit.append(
                    FixedLocalEvent(
                        event_id=str(ev["event_id"]),
                        title="Audited event",
                        local_date=date(local_dt.year, local_dt.month, local_dt.day),
                        local_time=wall_time(local_dt.hour, local_dt.minute, local_dt.second),
                        iana_timezone=str(ev["iana_timezone"]),
                        disambiguation="REJECT",
                        fold=0 if int(ev["fold"]) == 0 else 1,
                        offset_at_confirmation_seconds=int(ev["offset_minutes"]) * 60,
                        derived_utc_instant=datetime.fromisoformat(str(ev["utc_instant"])),
                        tzdb_version=str(ev["tzdb_version"]),
                    )
                )
            findings = audit_tzdb_upgrade(
                tuple(events_for_audit),
                new_tz_provider=ZoneInfoTzProvider(tzdb_version="iana-2026f"),
            )
            assert findings == ()
            await uow.commit()

        async with mig_engine.connect() as conn:
            stored_json = await conn.scalar(
                text("SELECT materialized_events_json FROM public.trip_plans WHERE id = :pid"),
                {"pid": plan_old_tz_id},
            )
            assert stored_json[0]["tzdb_version"] == "iana-2025a"

        # --- 7. Retention preserves >=180d idempotency, active/DLQ jobs, FK & audit ---
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("retention_worker")
        ) as uow:
            purge = await purge_expired_operational_records(
                uow.session,
                now=day6,
                queue_retention_days=30,
                batch_limit=100,
            )
            await uow.commit()

        assert purge.purged_idempotency >= 1
        assert purge.purged_jobs >= 1
        assert purge.purged_outbox >= 1
        async with mig_engine.connect() as conn:
            # Expired idempotency purged; unexpired >= 180d kept.
            assert (
                await conn.scalar(
                    text("SELECT COUNT(*) FROM public.idempotency_records WHERE id = :id"),
                    {"id": idem_expired_id},
                )
                == 0
            )
            assert (
                await conn.scalar(
                    text("SELECT COUNT(*) FROM public.idempotency_records WHERE id = :id"),
                    {"id": idem_live_id},
                )
                == 1
            )
            # Aged SUCCEEDED job & free outbox purged; PENDING/LEASED/DLQ & FK-held outbox kept!
            assert (
                await conn.scalar(
                    text("SELECT COUNT(*) FROM public.job_records WHERE id = :id"),
                    {"id": job_old_done_id},
                )
                == 0
            )
            assert (
                await conn.scalar(
                    text("SELECT COUNT(*) FROM public.outbox_messages WHERE id = :id"),
                    {"id": outbox_old_free_id},
                )
                == 0
            )
            assert (
                await conn.scalar(
                    text("SELECT COUNT(*) FROM public.outbox_messages WHERE id = :id"),
                    {"id": outbox_old_fk_held_id},
                )
                == 1
            )
            for keep_jid in (job_active_dlq_id, job_active_pending_id, job_active_leased_id):
                assert (
                    await conn.scalar(
                        text("SELECT COUNT(*) FROM public.job_records WHERE id = :id"),
                        {"id": keep_jid},
                    )
                    == 1
                )
            # Audit events & trips completely preserved!
            assert (
                await conn.scalar(
                    text("SELECT COUNT(*) FROM public.audit_events WHERE id = :id"),
                    {"id": audit_keep_id},
                )
                == 1
            )
            assert (
                await conn.scalar(
                    text("SELECT COUNT(*) FROM public.trips WHERE id = :id"),
                    {"id": trip_a_id},
                )
                == 1
            )

        # --- 8. B0-OS-01: Scheduler crash/reclaim fencing & stop_event gating ---
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b0_os01_seed")
        ) as uow:
            uow.session.add(
                JobScheduleModel(
                    schedule_key=crash_sched_key,
                    job_type=f"{prefix}.crash.sched.job",
                    payload_json={},
                    interval_seconds=60,
                    max_attempts=5,
                    next_run_at=day6 - timedelta(seconds=10),
                    enabled=True,
                    created_at=day6,
                    updated_at=day6,
                )
            )
            await uow.commit()

        # Stop event already set -> 0 claims!
        stopped = asyncio.Event()
        stopped.set()
        assert await s1.tick(stop_event=stopped) == 0

        # Worker 1 claims schedule & crashes; after expiry Worker 2 reclaims & commits.
        c1 = await s1.claim_due_schedules(limit=1)
        assert len(c1) == 1 and c1[0].schedule_key == crash_sched_key
        # Before expiry, Worker 2 cannot claim it.
        assert await s2.claim_due_schedules(limit=1) == []

        clock.advance(timedelta(seconds=31))
        c2 = await s2.claim_due_schedules(limit=1)
        assert len(c2) == 1 and c2[0].schedule_key == crash_sched_key
        assert await s2.commit_claimed_schedule(c2[0]) is True

        # Stale Worker 1 wakes up -> fenced! Returns False and inserts 0 duplicate jobs.
        assert await s1.commit_claimed_schedule(c1[0]) is False
        async with SqlAlchemyUnitOfWork(
            worker_sf, actor_context=DbActorContext.system("b0_os01_verify")
        ) as uow:
            sched_jobs = await uow.session.scalar(
                select(func.count(JobRecordModel.id)).where(
                    JobRecordModel.job_type == f"{prefix}.crash.sched.job"
                )
            )
            assert sched_jobs == 1
    finally:
        await worker_engine.dispose()
        async with mig_engine.begin() as conn:
            await conn.execute(
                delete(JobScheduleModel).where(
                    JobScheduleModel.schedule_key.in_([custom_sched_key, crash_sched_key])
                )
            )
            await conn.execute(
                delete(JobRecordModel).where(
                    JobRecordModel.dedup_key.like(f"{prefix}%")
                    | JobRecordModel.dedup_key.like(f"schedule:{prefix}%")
                )
            )
            await conn.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.like(f"{prefix}%"))
            )
            await conn.execute(
                text("DELETE FROM public.idempotency_records WHERE operation_id LIKE :p"),
                {"p": f"{prefix}%"},
            )
            await conn.execute(
                text(
                    "DELETE FROM public.audit_events WHERE id = :aid "
                    "OR target_id IN (:t1, :t2, :t3, :t4, :t5, :t6, :t7)"
                ),
                {
                    "aid": audit_keep_id,
                    "t1": str(trip_a_id),
                    "t2": str(trip_b_id),
                    "t3": str(trip_c_id),
                    "t4": str(trip_d_id),
                    "t5": str(trip_deleted_id),
                    "t6": str(trip_revoked_id),
                    "t7": str(trip_terminal_id),
                },
            )
            await conn.execute(text("DELETE FROM public.sync_changes"))
            await conn.execute(
                text(
                    "UPDATE public.sync_watermarks "
                    "SET min_retained_xid = '0'::xid8, min_retained_seq = 0, updated_at = NOW() "
                    "WHERE id = 1"
                )
            )
            await conn.execute(
                text("DELETE FROM public.trip_plans WHERE id IN (:p1, :p2)"),
                {"p1": plan_old_tz_id, "p2": plan_curr_tz_id},
            )
            for tid in (
                trip_a_id,
                trip_b_id,
                trip_c_id,
                trip_d_id,
                trip_deleted_id,
                trip_revoked_id,
                trip_terminal_id,
            ):
                await conn.execute(
                    text("DELETE FROM public.trip_memberships WHERE trip_id = :tid"),
                    {"tid": tid},
                )
                await conn.execute(
                    text("DELETE FROM public.trips WHERE id = :tid"),
                    {"tid": tid},
                )
            await conn.execute(
                text("DELETE FROM public.account_sessions WHERE account_id = :aid"),
                {"aid": acct_id},
            )
            await conn.execute(
                text("DELETE FROM public.audit_events WHERE target_id = :aid"),
                {"aid": str(acct_id)},
            )
            await conn.execute(
                text("DELETE FROM public.accounts WHERE id = :aid"),
                {"aid": acct_id},
            )
        await mig_engine.dispose()
