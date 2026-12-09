from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, delete, insert, select, text

from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    Principal,
)
from travel_partner.core.clock import FixedClock, SystemUtcClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import JobContext, OutboxMessageInput, RetryableJobError
from travel_partner.platform.audit import AuditWriter
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import (
    AuditEventModel,
    JobRecordModel,
    OutboxMessageModel,
)
from travel_partner.platform.outbox import (
    JobHandlerRegistry,
    JobRunner,
    OutboxDispatcher,
    OutboxWriter,
    replay_dead_letter_job,
)
from travel_partner.platform.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]


class _ToggleAuthorizer:
    def __init__(self, *, allowed: bool) -> None:
        self.allowed = allowed

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        _ = request
        return AuthorizationDecision(
            allowed=self.allowed,
            reason="allowed by test" if self.allowed else "denied by test",
        )


async def test_transactional_outbox_commit_rollback_and_idempotent_dispatcher(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    session_factory = create_session_factory(app_engine)

    scratch_name = f"_outbox_dom_{uuid4().hex[:12]}"
    metadata = MetaData()
    domain_table = Table(
        scratch_name,
        metadata,
        Column("id", Integer, primary_key=True),
        schema="public",
    )

    clock = FixedClock(datetime(2026, 11, 6, 10, 0, tzinfo=UTC))
    writer = OutboxWriter(clock)
    committed_key = f"outbox-commit-{uuid4().hex[:12]}"
    rolled_back_key = f"outbox-rollback-{uuid4().hex[:12]}"
    keys = [committed_key, rolled_back_key]

    try:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.create_all)

        # 1. Domain mutation + outbox write commit atomically; duplicate dedup_key is idempotent.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(insert(domain_table).values(id=1))
            first = await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.notify",
                    dedup_key=committed_key,
                    aggregate_type="test_dom",
                    aggregate_id="1",
                    payload={"target_id": "1"},
                    request_id="req-outbox-1",
                    operation_id="op-outbox-1",
                ),
            )
            duplicate = await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.notify",
                    dedup_key=committed_key,
                    aggregate_type="test_dom",
                    aggregate_id="1",
                    payload={"target_id": "1"},
                ),
            )
            assert first is not None
            assert duplicate is None
            await uow.commit()

        # 2. Rolled-back transaction produces zero outbox messages.
        with pytest.raises(RuntimeError, match="abort-outbox"):
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(insert(domain_table).values(id=2))
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type="test.notify",
                        dedup_key=rolled_back_key,
                        aggregate_type="test_dom",
                        aggregate_id="2",
                        payload={"target_id": "2"},
                    ),
                )
                raise RuntimeError("abort-outbox")

        # 3. Two concurrent dispatchers relay the committed message into exactly one job.
        d1 = OutboxDispatcher(
            session_factory, clock=clock, worker_id="dispatcher-1", default_max_attempts=3
        )
        d2 = OutboxDispatcher(
            session_factory, clock=clock, worker_id="dispatcher-2", default_max_attempts=3
        )
        counts = await asyncio.gather(d1.dispatch_batch(), d2.dispatch_batch())
        assert sum(counts) == 1
        assert d1.last_poll_at == clock.now()
        assert d2.last_poll_at == clock.now()

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            outbox_rows = (
                await uow.session.scalars(
                    select(OutboxMessageModel).where(OutboxMessageModel.dedup_key.in_(keys))
                )
            ).all()
            assert len(outbox_rows) == 1
            assert outbox_rows[0].dedup_key == committed_key
            assert outbox_rows[0].status == "DISPATCHED"
            assert outbox_rows[0].dispatched_at == clock.now()

            job_rows = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key.in_(keys))
                )
            ).all()
            assert len(job_rows) == 1
            assert job_rows[0].source_outbox_id == outbox_rows[0].id
            assert job_rows[0].status == "PENDING"
            assert job_rows[0].operation_id == "op-outbox-1"
    finally:
        try:
            try:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.execute(
                        delete(JobRecordModel).where(JobRecordModel.dedup_key.in_(keys))
                    )
                    await mig_conn.execute(
                        delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.in_(keys))
                    )
            finally:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.run_sync(metadata.drop_all)
        finally:
            await app_engine.dispose()
            await migrator_engine.dispose()


async def test_two_workers_disjoint_skip_locked_claims_and_no_db_lock_held_during_handler(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    engine_w1 = create_async_db_engine(
        app_db_url, pool_size=3, max_overflow=0, connect_timeout_seconds=3.0
    )
    engine_w2 = create_async_db_engine(
        app_db_url, pool_size=3, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf_w1 = create_session_factory(engine_w1)
    sf_w2 = create_session_factory(engine_w2)

    clock = FixedClock(datetime(2026, 11, 6, 11, 0, tzinfo=UTC))
    writer = OutboxWriter(clock)
    prefix = f"race-{uuid4().hex[:10]}"
    dedup_keys = [f"{prefix}-{i}" for i in range(10)]
    lock_probe_key = f"{prefix}-lock-probe"
    all_keys = [*dedup_keys, lock_probe_key]
    executed_by: dict[str, list[str]] = {}

    async def _make_handler(worker_label: str) -> JobHandlerRegistry:
        reg = JobHandlerRegistry()

        async def _handle(ctx: JobContext) -> None:
            executed_by.setdefault(ctx.dedup_key, []).append(worker_label)
            await asyncio.sleep(0.01)

        reg.register("test.concurrent_job", _handle)
        return reg

    try:
        async with SqlAlchemyUnitOfWork(sf_w1) as uow:
            for key in dedup_keys:
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type="test.concurrent_job",
                        dedup_key=key,
                        aggregate_type="test_batch",
                        aggregate_id=key,
                        payload={"key": key},
                    ),
                )
            await uow.commit()

        dispatcher = OutboxDispatcher(
            sf_w1, clock=clock, worker_id="disp-race", batch_size=20, default_max_attempts=3
        )
        assert await dispatcher.dispatch_batch() == 10

        reg_1 = await _make_handler("worker-1")
        reg_2 = await _make_handler("worker-2")
        runner_1 = JobRunner(
            sf_w1, registry=reg_1, clock=clock, worker_id="worker-1", batch_size=5, lease_seconds=30
        )
        runner_2 = JobRunner(
            sf_w2, registry=reg_2, clock=clock, worker_id="worker-2", batch_size=5, lease_seconds=30
        )

        # Two workers claim concurrently with SKIP LOCKED -> disjoint sets, zero double runs.
        c1, c2 = await asyncio.gather(runner_1.claim_batch(), runner_2.claim_batch())
        ids_1 = {ctx.job_id for ctx in c1}
        ids_2 = {ctx.job_id for ctx in c2}
        assert len(ids_1) == 5
        assert len(ids_2) == 5
        assert ids_1.isdisjoint(ids_2)

        outcomes_1, outcomes_2 = await asyncio.gather(
            asyncio.gather(*(runner_1.execute_claimed_job(ctx) for ctx in c1)),
            asyncio.gather(*(runner_2.execute_claimed_job(ctx) for ctx in c2)),
        )
        assert list(outcomes_1) == ["succeeded"] * 5
        assert list(outcomes_2) == ["succeeded"] * 5
        assert len(executed_by) == 10
        assert all(len(workers) == 1 for workers in executed_by.values())

        # Prove no DB transaction/row lock is held while a handler runs (FOR UPDATE NOWAIT works).
        async with SqlAlchemyUnitOfWork(sf_w1) as uow:
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.lock_probe",
                    dedup_key=lock_probe_key,
                    aggregate_type="test_probe",
                    aggregate_id="probe",
                    payload={"probe": True},
                ),
            )
            await uow.commit()
        assert await dispatcher.dispatch_batch() == 1

        in_handler = asyncio.Event()
        release_handler = asyncio.Event()
        probed_job_id: list[UUID] = []

        probe_registry = JobHandlerRegistry()

        async def _probe_handler(ctx: JobContext) -> None:
            probed_job_id.append(ctx.job_id)
            in_handler.set()
            await release_handler.wait()

        probe_registry.register("test.lock_probe", _probe_handler)
        probe_runner = JobRunner(
            sf_w1,
            registry=probe_registry,
            clock=clock,
            worker_id="worker-probe",
            batch_size=1,
            lease_seconds=30,
        )
        run_task = asyncio.create_task(probe_runner.run_batch())
        await in_handler.wait()

        # If claim_batch held a row lock across handler execution, NOWAIT would raise an error.
        async with SqlAlchemyUnitOfWork(sf_w2) as probe_uow:
            locked_row = (
                await probe_uow.session.scalars(
                    select(JobRecordModel)
                    .where(JobRecordModel.id == probed_job_id[0])
                    .with_for_update(nowait=True)
                )
            ).one()
            assert locked_row.status == "LEASED"
            await probe_uow.rollback()

        release_handler.set()
        assert await run_task == ["succeeded"]
    finally:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.in_(all_keys))
            )
            await mig_conn.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.in_(all_keys))
            )
        await engine_w1.dispose()
        await engine_w2.dispose()
        await migrator_engine.dispose()


async def test_worker_lease_expiry_and_stale_worker_fencing_blocks_all_late_updates(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    session_factory = create_session_factory(app_engine)

    clock = FixedClock(datetime(2026, 11, 6, 12, 0, tzinfo=UTC))
    writer = OutboxWriter(clock)
    dedup_key = f"fence-{uuid4().hex[:12]}"

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.fenced",
                    dedup_key=dedup_key,
                    aggregate_type="test_fence",
                    aggregate_id="1",
                    payload={"step": 1},
                ),
            )
            await uow.commit()

        dispatcher = OutboxDispatcher(
            session_factory, clock=clock, worker_id="disp-fence", default_max_attempts=3
        )
        assert await dispatcher.dispatch_batch() == 1

        registry = JobHandlerRegistry()
        worker_a = JobRunner(
            session_factory,
            registry=registry,
            clock=clock,
            worker_id="worker-a",
            batch_size=1,
            lease_seconds=30,
        )
        worker_b = JobRunner(
            session_factory,
            registry=registry,
            clock=clock,
            worker_id="worker-b",
            batch_size=1,
            lease_seconds=30,
        )

        # Worker A claims job with lease_token T1; lease renewal works while active.
        claimed_a = await worker_a.claim_batch()
        assert len(claimed_a) == 1
        ctx_a = claimed_a[0]
        assert ctx_a.attempt_count == 1
        assert await worker_a.renew_lease(job_id=ctx_a.job_id, lease_token=ctx_a.lease_token)

        # While T1 is still active, Worker B cannot claim the job.
        assert await worker_b.claim_batch() == []

        # Advance clock past T1 expiry -> Worker B reclaims with fresh lease_token T2.
        clock.advance(timedelta(seconds=31))
        claimed_b = await worker_b.claim_batch()
        assert len(claimed_b) == 1
        ctx_b = claimed_b[0]
        assert ctx_b.job_id == ctx_a.job_id
        assert ctx_b.attempt_count == 2
        assert ctx_b.lease_token != ctx_a.lease_token

        # Stale Worker A cannot renew, retry, dead-letter, or ACK using obsolete T1.
        assert not await worker_a.renew_lease(job_id=ctx_a.job_id, lease_token=ctx_a.lease_token)
        assert not await worker_a.schedule_retry(
            job_id=ctx_a.job_id,
            lease_token=ctx_a.lease_token,
            attempt_count=ctx_a.attempt_count,
            error_code="STALE",
            safe_summary="stale",
        )
        assert not await worker_a.move_to_dead_letter(
            job_id=ctx_a.job_id,
            lease_token=ctx_a.lease_token,
            error_code="STALE",
            safe_summary="stale",
        )
        assert not await worker_a.ack_succeeded(job_id=ctx_a.job_id, lease_token=ctx_a.lease_token)

        # Worker B owns T2 and ACKs SUCCEEDED cleanly.
        assert await worker_b.ack_succeeded(job_id=ctx_b.job_id, lease_token=ctx_b.lease_token)
        assert not await worker_a.ack_succeeded(job_id=ctx_a.job_id, lease_token=ctx_a.lease_token)

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            row = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.id == ctx_a.job_id)
                )
            ).one()
            assert row.status == "SUCCEEDED"
            assert row.attempt_count == 2
            assert row.lease_token is None
            assert row.completed_at == clock.now()
    finally:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key == dedup_key)
            )
            await mig_conn.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key == dedup_key)
            )
        await app_engine.dispose()
        await migrator_engine.dispose()


async def test_retry_backoff_dead_letter_unknown_handler_and_audited_manual_replay(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    session_factory = create_session_factory(app_engine)

    clock = FixedClock(datetime(2026, 11, 6, 13, 0, tzinfo=UTC))
    writer = OutboxWriter(clock)
    audit_writer = AuditWriter(clock)
    operator = Principal(
        issuer="https://auth.example.com",
        subject=f"ops-{uuid4().hex[:8]}",
        internal_account_id=f"ops-{uuid4().hex[:8]}",
    )

    unknown_key = f"unknown-{uuid4().hex[:10]}"
    retry_key = f"retry-{uuid4().hex[:10]}"
    expired_max_key = f"expmax-{uuid4().hex[:10]}"
    all_keys = [unknown_key, retry_key, expired_max_key]
    replayed_job_ids: list[str] = []

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.unregistered_event",
                    dedup_key=unknown_key,
                    aggregate_type="test_dlq",
                    aggregate_id="u1",
                    payload={"k": "v"},
                    operation_id=f"op-{unknown_key}",
                ),
            )
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.flaky_job",
                    dedup_key=retry_key,
                    aggregate_type="test_dlq",
                    aggregate_id="r1",
                    payload={"k": "v"},
                    operation_id=f"op-{retry_key}",
                ),
            )
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.crash_on_last",
                    dedup_key=expired_max_key,
                    aggregate_type="test_dlq",
                    aggregate_id="e1",
                    payload={"k": "v"},
                ),
            )
            await uow.commit()

        dispatcher = OutboxDispatcher(
            session_factory,
            clock=clock,
            worker_id="disp-dlq",
            batch_size=10,
            default_max_attempts=2,
        )
        assert await dispatcher.dispatch_batch() == 3

        should_succeed = False

        async def _flaky_handler(ctx: JobContext) -> None:
            if should_succeed:
                return
            if ctx.attempt_count == 1:
                # Secret in raw exception must never persist into last_error_summary.
                raise RuntimeError("boom Bearer secret-token-must-not-leak")
            raise RetryableJobError(
                error_code="UPSTREAM_UNAVAILABLE",
                safe_summary="Transient upstream failure.",
            )

        registry = JobHandlerRegistry()
        registry.register("test.flaky_job", _flaky_handler)

        runner = JobRunner(
            session_factory,
            registry=registry,
            clock=clock,
            worker_id="worker-dlq",
            batch_size=10,
            lease_seconds=30,
            backoff_base_seconds=5.0,
            backoff_max_seconds=60.0,
            jitter_provider=lambda: 0.0,
        )

        # Claim all 3 jobs; leave expired_max_key leased to test expired-max-attempts reaper.
        claimed = await runner.claim_batch()
        by_key = {ctx.dedup_key: ctx for ctx in claimed}
        assert set(by_key.keys()) == set(all_keys)

        # 1. Unknown handler goes straight to DEAD_LETTER (never SUCCEEDED).
        assert await runner.execute_claimed_job(by_key[unknown_key]) == "dead_letter"

        # 2. First flaky attempt schedules retry with 5s backoff and redacted summary.
        assert await runner.execute_claimed_job(by_key[retry_key]) == "retry"
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            retry_row = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key == retry_key)
                )
            ).one()
            assert retry_row.status == "PENDING"
            assert retry_row.attempt_count == 1
            assert retry_row.available_at == clock.now() + timedelta(seconds=5)
            assert retry_row.last_error_code == "HANDLER_UNEXPECTED_ERROR"
            assert retry_row.last_error_summary == "Handler raised RuntimeError."
            assert "secret-token" not in (retry_row.last_error_summary or "")

        # Before 5s backoff elapses, retry_key is NOT claimable.
        clock.advance(timedelta(seconds=4))
        assert await runner.claim_batch() == []

        # After 5s backoff elapses, second attempt fails and exhausts max_attempts=2 -> DEAD_LETTER.
        clock.advance(timedelta(seconds=2))
        assert await runner.run_batch() == ["dead_letter"]

        # 3. Exhaust expired_max_key lease on its final attempt -> reaped straight to DEAD_LETTER.
        clock.advance(timedelta(seconds=31))
        reclaimed_exp = await runner.claim_batch()
        assert [c.dedup_key for c in reclaimed_exp] == [expired_max_key]
        assert reclaimed_exp[0].attempt_count == 2
        # Simulate crash on final attempt (never ACKed); advance past lease expiry.
        clock.advance(timedelta(seconds=31))
        assert await runner.claim_batch() == []

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            rows = {
                row.dedup_key: row
                for row in (
                    await uow.session.scalars(
                        select(JobRecordModel).where(JobRecordModel.dedup_key.in_(all_keys))
                    )
                ).all()
            }
            assert rows[unknown_key].status == "DEAD_LETTER"
            assert rows[unknown_key].last_error_code == "UNKNOWN_HANDLER"
            assert rows[retry_key].status == "DEAD_LETTER"
            assert rows[retry_key].last_error_code == "UPSTREAM_UNAVAILABLE"
            assert rows[expired_max_key].status == "DEAD_LETTER"
            assert rows[expired_max_key].last_error_code == "LEASE_EXPIRED_MAX_ATTEMPTS"
            retry_job_id = rows[retry_key].id
            replayed_job_ids.append(str(retry_job_id))

        # 4. Unauthorized manual replay fails with 403 FORBIDDEN and leaves job in DEAD_LETTER.
        with pytest.raises(AppError) as deny_exc:
            await replay_dead_letter_job(
                session_factory,
                job_id=retry_job_id,
                principal=operator,
                authorizer=_ToggleAuthorizer(allowed=False),
                audit_writer=audit_writer,
                clock=clock,
                reason="operator_retry",
            )
        assert deny_exc.value.code == ErrorCode.FORBIDDEN

        # 5. Authorized manual replay moves DEAD_LETTER -> PENDING and writes an audit record.
        replayed = await replay_dead_letter_job(
            session_factory,
            job_id=retry_job_id,
            principal=operator,
            authorizer=_ToggleAuthorizer(allowed=True),
            audit_writer=audit_writer,
            clock=clock,
            reason="upstream_restored",
            request_id="req-replay-1",
        )
        assert replayed.status == "PENDING"
        assert replayed.attempt_count == 0

        should_succeed = True
        assert await runner.run_batch() == ["succeeded"]

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            final_job = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.id == retry_job_id)
                )
            ).one()
            assert final_job.status == "SUCCEEDED"

            audits = (
                await uow.session.scalars(
                    select(AuditEventModel).where(
                        AuditEventModel.target_type == "job",
                        AuditEventModel.target_id == str(retry_job_id),
                    )
                )
            ).all()
            assert len(audits) == 1
            assert audits[0].action == "worker.job.dead_letter_replayed"
            assert audits[0].actor_id == operator.actor_key
            assert audits[0].metadata_json["reason"] == "upstream_restored"
            assert audits[0].metadata_json["previous_status"] == "DEAD_LETTER"
            assert audits[0].metadata_json["new_status"] == "PENDING"
    finally:
        async with migrator_engine.begin() as mig_conn:
            if replayed_job_ids:
                await mig_conn.execute(
                    delete(AuditEventModel).where(AuditEventModel.target_id.in_(replayed_job_ids))
                )
            await mig_conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.in_(all_keys))
            )
            await mig_conn.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.in_(all_keys))
            )
        await app_engine.dispose()
        await migrator_engine.dispose()


def _spawn_worker_process(
    cmd: list[str],
    *,
    env: dict[str, str],
) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603
        cmd,
        cwd=BACKEND_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


async def test_two_os_worker_processes_hard_crash_and_lease_recovery(
    app_db_url: str,
    migrator_db_url: str,
    worker_db_url: str,
    tmp_path: Path,
) -> None:
    """Spawn two real worker OS processes, hard-kill Worker 1, and verify Worker 2 recovers."""
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    session_factory = create_session_factory(app_engine)

    effect_table_name = f"_worker_proc_fx_{uuid4().hex[:10]}"
    metadata = MetaData()
    effect_table = Table(
        effect_table_name,
        metadata,
        Column("dedup_key", String(255), primary_key=True),
        Column("worker_id", String(128), nullable=False),
        Column("attempt_count", Integer, nullable=False),
        schema="public",
    )

    job_type = f"test.proc_crash_{uuid4().hex[:8]}"
    dedup_key = f"proc-crash-{uuid4().hex[:10]}"
    ready_file = tmp_path / "worker1-claimed.json"
    clock = SystemUtcClock()
    writer = OutboxWriter(clock)

    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TP_") and not k.upper().startswith("PG")
    }
    clean_env["TP_TEST_WORKER_URL"] = worker_db_url
    if os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1":
        clean_env["TP_ALLOW_REMOTE_TEST_DB"] = "1"

    proc1: subprocess.Popen[str] | None = None
    proc2: subprocess.Popen[str] | None = None

    try:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.create_all)
            # tp_worker has zero default table grants; grant only this test effect table.
            await mig_conn.execute(
                text(f"GRANT SELECT, INSERT ON TABLE public.{effect_table_name} TO tp_worker")
            )

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=job_type,
                    dedup_key=dedup_key,
                    aggregate_type="test_proc",
                    aggregate_id="1",
                    payload={"source": "two-process-test"},
                ),
            )
            await uow.commit()

        # Launch OS Worker Process 1 with a 1-second lease; it stalls inside the handler.
        proc1 = await asyncio.to_thread(
            _spawn_worker_process,
            [
                sys.executable,
                "-m",
                "tests.integration._worker_crash_harness",
                "--mode",
                "crash",
                "--worker-id",
                "worker-proc-1",
                "--job-type",
                job_type,
                "--table",
                effect_table_name,
                "--lease-seconds",
                "1",
                "--ready-file",
                str(ready_file),
            ],
            env=clean_env,
        )

        # Wait up to 8s for Worker Process 1 to dispatch, claim the lease, and enter handler.
        deadline = time.monotonic() + 8.0
        while not await asyncio.to_thread(ready_file.exists):
            if proc1.poll() is not None:
                _, stderr_1 = await asyncio.to_thread(proc1.communicate, None, 2)
                raise AssertionError(f"Worker 1 exited prematurely: {stderr_1}")
            if time.monotonic() > deadline:
                raise AssertionError("Timed out waiting for Worker 1 to claim job lease.")
            await asyncio.sleep(0.05)

        claim_info = json.loads(await asyncio.to_thread(ready_file.read_text, "utf-8"))
        assert claim_info["worker_id"] == "worker-proc-1"
        assert claim_info["attempt_count"] == 1

        # Confirm PostgreSQL shows LEASED by worker-proc-1 before hard kill.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            leased_row = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key == dedup_key)
                )
            ).one()
            assert leased_row.status == "LEASED"
            assert leased_row.leased_by == "worker-proc-1"
            assert leased_row.attempt_count == 1

        # Hard-kill OS Worker Process 1 without graceful shutdown or cleanup.
        proc1.kill()
        await asyncio.to_thread(proc1.wait, 5)
        proc1 = None

        # Wait for the 1-second lease to expire in real wall-clock time.
        await asyncio.sleep(1.3)

        # Launch OS Worker Process 2 to reclaim the expired lease and complete the job.
        proc2 = await asyncio.to_thread(
            _spawn_worker_process,
            [
                sys.executable,
                "-m",
                "tests.integration._worker_crash_harness",
                "--mode",
                "succeed",
                "--worker-id",
                "worker-proc-2",
                "--job-type",
                job_type,
                "--table",
                effect_table_name,
                "--lease-seconds",
                "5",
            ],
            env=clean_env,
        )
        _, stderr_2 = await asyncio.to_thread(proc2.communicate, None, 10)
        assert proc2.returncode == 0, f"Worker 2 failed: {stderr_2}"
        proc2 = None

        # Verify job recovered cleanly to SUCCEEDED on attempt 2 with a single side-effect row.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            final_job = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key == dedup_key)
                )
            ).one()
            assert final_job.status == "SUCCEEDED"
            assert final_job.attempt_count == 2
            assert final_job.lease_token is None
            assert final_job.completed_at is not None

            fx_rows = (
                await uow.session.execute(
                    select(
                        effect_table.c.dedup_key,
                        effect_table.c.worker_id,
                        effect_table.c.attempt_count,
                    )
                )
            ).all()
            assert fx_rows == [(dedup_key, "worker-proc-2", 2)]
    finally:
        for proc in (proc1, proc2):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        try:
            try:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.execute(
                        delete(JobRecordModel).where(JobRecordModel.dedup_key == dedup_key)
                    )
                    await mig_conn.execute(
                        delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key == dedup_key)
                    )
            finally:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.run_sync(metadata.drop_all)
        finally:
            await app_engine.dispose()
            await migrator_engine.dispose()


async def test_run_batch_claims_per_slot_so_later_jobs_never_lose_leases_while_waiting(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """With a 60s lease and three 40s handlers, sequential batch slots never expire queued jobs."""
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    engine_1 = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    engine_2 = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf_1 = create_session_factory(engine_1)
    sf_2 = create_session_factory(engine_2)

    clock = FixedClock(datetime(2026, 11, 7, 10, 0, tzinfo=UTC))
    writer = OutboxWriter(clock)
    prefix = f"batch-lease-{uuid4().hex[:10]}"
    batch_keys = [f"{prefix}-{i}" for i in range(3)]
    stale_skip_key = f"{prefix}-stale-skip"
    all_keys = [*batch_keys, stale_skip_key]

    executed: list[tuple[str, str]] = []
    expired_reclaims = 0

    try:
        async with SqlAlchemyUnitOfWork(sf_1) as uow:
            for key in batch_keys:
                await writer.enqueue(
                    uow.session,
                    OutboxMessageInput(
                        event_type="test.slow_batch_job",
                        dedup_key=key,
                        aggregate_type="test_batch",
                        aggregate_id=key,
                        payload={"key": key},
                    ),
                )
            await uow.commit()

        dispatcher = OutboxDispatcher(
            sf_1, clock=clock, worker_id="disp-batch-lease", batch_size=10, default_max_attempts=3
        )
        assert await dispatcher.dispatch_batch() == 3

        async def _check_second_runner_reclaims_no_expired_leases() -> None:
            nonlocal expired_reclaims
            # Confirm no OTHER job in this batch is sitting LEASED with an expired lease.
            now = clock.now()
            async with SqlAlchemyUnitOfWork(sf_2) as check_uow:
                expired_rows = (
                    await check_uow.session.scalars(
                        select(JobRecordModel).where(
                            JobRecordModel.dedup_key.in_(batch_keys),
                            JobRecordModel.status == "LEASED",
                            JobRecordModel.lease_expires_at <= now,
                        )
                    )
                ).all()
                expired_reclaims += len(expired_rows)

        reg_1 = JobHandlerRegistry()

        async def _slow_handler(ctx: JobContext) -> None:
            # Verify only the currently executing job is LEASED while remaining jobs stay PENDING.
            async with SqlAlchemyUnitOfWork(sf_2) as inspect_uow:
                leased = (
                    await inspect_uow.session.scalars(
                        select(JobRecordModel.dedup_key).where(
                            JobRecordModel.dedup_key.in_(batch_keys),
                            JobRecordModel.status == "LEASED",
                        )
                    )
                ).all()
                assert leased == [ctx.dedup_key]
            clock.advance(timedelta(seconds=40))
            await _check_second_runner_reclaims_no_expired_leases()
            executed.append(("worker-1", ctx.dedup_key))

        reg_1.register("test.slow_batch_job", _slow_handler)
        runner_1 = JobRunner(
            sf_1,
            registry=reg_1,
            clock=clock,
            worker_id="worker-1",
            batch_size=10,
            lease_seconds=60,
        )

        outcomes = await runner_1.run_batch()
        assert outcomes == ["succeeded", "succeeded", "succeeded"]
        assert expired_reclaims == 0
        assert len(executed) == 3
        assert len({key for _, key in executed}) == 3

        async with SqlAlchemyUnitOfWork(sf_1) as uow:
            rows = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.dedup_key.in_(batch_keys))
                )
            ).all()
            assert len(rows) == 3
            assert all(row.status == "SUCCEEDED" and row.attempt_count == 1 for row in rows)

        # Direct pre-execution guard: if a claimed job's lease expires before execute_claimed_job
        # starts, the runner must skip invoking the handler completely.
        async with SqlAlchemyUnitOfWork(sf_1) as uow:
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type="test.stale_skip_job",
                    dedup_key=stale_skip_key,
                    aggregate_type="test_batch",
                    aggregate_id=stale_skip_key,
                    payload={"key": stale_skip_key},
                ),
            )
            await uow.commit()
        assert await dispatcher.dispatch_batch() == 1

        stale_calls = 0
        skip_reg = JobHandlerRegistry()

        async def _must_not_run(ctx: JobContext) -> None:
            nonlocal stale_calls
            _ = ctx
            stale_calls += 1

        skip_reg.register("test.stale_skip_job", _must_not_run)
        skip_runner = JobRunner(
            sf_1,
            registry=skip_reg,
            clock=clock,
            worker_id="worker-skip",
            batch_size=1,
            lease_seconds=60,
        )
        claimed_stale = await skip_runner.claim_batch(limit=1)
        assert len(claimed_stale) == 1
        clock.advance(timedelta(seconds=61))
        assert await skip_runner.execute_claimed_job(claimed_stale[0]) == "lease_lost"
        assert stale_calls == 0
    finally:
        try:
            async with migrator_engine.begin() as mig_conn:
                await mig_conn.execute(
                    delete(JobRecordModel).where(JobRecordModel.dedup_key.in_(all_keys))
                )
                await mig_conn.execute(
                    delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.in_(all_keys))
                )
        finally:
            await engine_1.dispose()
            await engine_2.dispose()
            await migrator_engine.dispose()
