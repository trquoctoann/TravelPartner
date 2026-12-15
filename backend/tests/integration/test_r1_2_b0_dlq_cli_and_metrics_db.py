from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from travel_partner.bootstrap.config import load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.core.auth import Principal
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import AuditEventInput, JobContext
from travel_partner.platform.audit import AuditWriter
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.metrics import WorkerMetrics
from travel_partner.platform.models import AuditEventModel, JobRecordModel
from travel_partner.platform.outbox import (
    JobHandlerRegistry,
    JobRunner,
    collect_job_queue_snapshot,
    collect_trip_lifecycle_snapshot,
    collect_worker_standing_snapshots,
)
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork
from travel_partner.platform.worker_db import discover_due_trip_transitions
from travel_partner.platform.worker_operator import (
    WorkerOperatorPolicyAuthorizer,
    build_trusted_operator_principal,
    discard_dead_letter_job,
    replay_dead_letter_job,
)

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]
_JWT_SECRET = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ2aWN0aW0ifQ.rawsigtoken"
_DSN_SECRET = (
    "postgresql+psycopg://tp_worker:tp_worker_local_dev@127.0.0.1:5432/travel_partner_test"
)


def _run_cli_subprocess(
    args: list[str],
    *,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "travel_partner.worker", *args],
        cwd=str(BACKEND_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def _parse_metrics(text_body: str) -> dict[str, list[Any]]:
    parsed: dict[str, list[Any]] = {}
    for family in text_string_to_metric_families(text_body):
        parsed[family.name] = list(family.samples)
    return parsed


def _sample_value(
    metrics: dict[str, list[Any]],
    family_name: str,
    sample_name: str,
    labels: dict[str, str],
) -> float:
    for sample in metrics.get(family_name, ()):
        if sample.name == sample_name and sample.labels == labels:
            return float(sample.value)
    raise AssertionError(f"Metric sample {sample_name}{labels} not found in {family_name}")


class _FailingAuditWriter(AuditWriter):
    async def record(self, session: AsyncSession, event: AuditEventInput) -> AuditEventModel:
        _ = (session, event)
        raise RuntimeError("simulated audit ledger failure")


async def test_b0_job05_real_dlq_cli_auth_audit_rollback_guards_and_standing_counts(
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B0-JOB-05 / EXP-JOB-05: Real CLI list/replay/discard, fail-closed auth, audit rollback."""
    prefix = f"b0j5-{uuid4().hex[:8]}"
    jt = f"b0j5.{uuid4().hex[:8]}.job"
    # Anchor seeded timestamps on a single captured real UTC baseline so the future PENDING
    # guard job stays strictly ahead of the real CLI subprocess's SystemUtcClock on any date.
    baseline_now = datetime.now(UTC)
    clock = FixedClock(baseline_now)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf = create_session_factory(worker_engine)

    job1_id = uuid4()
    job2_id = uuid4()
    pending_job_id = uuid4()
    replayed_keys: list[str] = []

    base_env = os.environ.copy()
    base_env["PYTHONPATH"] = str(BACKEND_ROOT / "src")
    base_env["TP_ENVIRONMENT"] = "local"
    base_env["TP_DATABASE_ENABLED"] = "true"
    base_env["TP_DATABASE_URL"] = worker_db_url
    base_env["TP_WORKER_DB_ROLE"] = "tp_worker"
    base_env.pop("TP_WORKER_OPERATOR_ALLOWLIST", None)
    base_env.pop("TP_WORKER_OPERATOR_IDENTITY", None)

    try:
        # 1. Seed 2 DEAD_LETTER jobs (with sensitive payload_json that CLI MUST NEVER display)
        #    plus 1 PENDING job for wrong-state guard checks.
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job05_seed")
        ) as uow:
            uow.session.add_all(
                [
                    JobRecordModel(
                        id=job1_id,
                        job_type=jt,
                        dedup_key=f"{prefix}-dlq-1",
                        source_outbox_id=None,
                        payload_json={
                            "secret_note": f"Bearer {_JWT_SECRET}",
                            "dsn_hint": _DSN_SECRET,
                        },
                        status="DEAD_LETTER",
                        attempt_count=3,
                        max_attempts=3,
                        available_at=baseline_now - timedelta(minutes=10),
                        last_error_code="PERMANENT_FAIL",
                        last_error_summary=f"Injected Bearer {_JWT_SECRET}",
                        created_at=baseline_now - timedelta(minutes=15),
                        updated_at=baseline_now - timedelta(minutes=10),
                        dead_lettered_at=baseline_now - timedelta(minutes=10),
                    ),
                    JobRecordModel(
                        id=job2_id,
                        job_type=jt,
                        dedup_key=f"{prefix}-dlq-2",
                        source_outbox_id=None,
                        payload_json={"secret_note": _DSN_SECRET},
                        status="DEAD_LETTER",
                        attempt_count=1,
                        max_attempts=3,
                        available_at=baseline_now - timedelta(minutes=5),
                        last_error_code="UNKNOWN_HANDLER",
                        last_error_summary="No handler registered for job type.",
                        created_at=baseline_now - timedelta(minutes=8),
                        updated_at=baseline_now - timedelta(minutes=5),
                        dead_lettered_at=baseline_now - timedelta(minutes=5),
                    ),
                    JobRecordModel(
                        id=pending_job_id,
                        job_type=jt,
                        dedup_key=f"{prefix}-pending-1",
                        source_outbox_id=None,
                        payload_json={"ok": True},
                        status="PENDING",
                        attempt_count=0,
                        max_attempts=3,
                        available_at=baseline_now + timedelta(hours=1),
                        created_at=baseline_now,
                        updated_at=baseline_now,
                    ),
                ]
            )
            await uow.commit()

        metrics = WorkerMetrics(allowed_job_types=(jt,))
        await collect_job_queue_snapshot(sf, clock=clock, metrics=metrics)
        assert metrics.job_dead_letter_count.labels(job_type=jt)._value.get() == 2.0

        # 2. Fail-closed CLI denials: unconfigured, fabricated --operator-id, rogue env identity.
        res_unconf = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "list", "--job-type", jt],
            env=base_env,
        )
        assert res_unconf.returncode != 0
        assert "FORBIDDEN" in res_unconf.stderr

        # Fabricated --operator-id without trusted env identity MUST fail closed.
        env_allow_only = {**base_env, "TP_WORKER_OPERATOR_ALLOWLIST": "ops.oncall"}
        res_fab = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "replay", str(job1_id), "--reason", "spoof", "--operator-id", "ops.oncall"],
            env=env_allow_only,
        )
        assert res_fab.returncode != 0
        assert "FORBIDDEN" in res_fab.stderr

        # Unauthorized env identity not in allowlist MUST fail closed.
        env_rogue = {
            **base_env,
            "TP_WORKER_OPERATOR_ALLOWLIST": "ops.oncall",
            "TP_WORKER_OPERATOR_IDENTITY": "ops.rogue",
        }
        res_rogue = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "discard", str(job2_id), "--reason", "unauthorized"],
            env=env_rogue,
        )
        assert res_rogue.returncode != 0
        assert "FORBIDDEN" in res_rogue.stderr

        # Mismatched --operator-id against configured env identity MUST fail closed.
        env_ok = {
            **base_env,
            "TP_WORKER_OPERATOR_ALLOWLIST": "ops.oncall,ops.lead",
            "TP_WORKER_OPERATOR_IDENTITY": "ops.oncall",
        }
        res_mismatch = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "list", "--operator-id", "ops.lead"],
            env=env_ok,
        )
        assert res_mismatch.returncode != 0
        assert "FORBIDDEN" in res_mismatch.stderr

        # Verify 0 DB mutations occurred across all rejected calls.
        await collect_job_queue_snapshot(sf, clock=clock, metrics=metrics)
        assert metrics.job_dead_letter_count.labels(job_type=jt)._value.get() == 2.0

        # 3. Audit-failure rollback: failed AuditWriter rolls back replay AND discard atomically!
        op_policy = WorkerOperatorPolicyAuthorizer(allowed_operators=("ops.oncall",))
        op_principal = build_trusted_operator_principal("ops.oncall")
        failing_audit = _FailingAuditWriter(clock)

        with pytest.raises(RuntimeError, match="simulated audit ledger failure"):
            await replay_dead_letter_job(
                sf,
                job_id=job1_id,
                principal=op_principal,
                authorizer=op_policy,
                audit_writer=failing_audit,
                clock=clock,
                reason="Should roll back on audit failure",
            )
        with pytest.raises(RuntimeError, match="simulated audit ledger failure"):
            await discard_dead_letter_job(
                sf,
                job_id=job2_id,
                principal=op_principal,
                authorizer=op_policy,
                audit_writer=failing_audit,
                clock=clock,
                reason="Should roll back on audit failure",
            )

        # Ordinary customer Principal rejected directly by WorkerOperatorPolicyAuthorizer.
        customer_principal = Principal(
            issuer="https://idp.local",
            subject="cust-1",
            internal_account_id=str(uuid4()),
            token_role="authenticated",
            scopes=frozenset({"worker.job.replay", "worker.job.discard"}),
        )
        with pytest.raises(AppError) as cust_exc:
            await replay_dead_letter_job(
                sf,
                job_id=job1_id,
                principal=customer_principal,
                authorizer=op_policy,
                audit_writer=AuditWriter(clock),
                clock=clock,
                reason="Customer attempt",
            )
        assert cust_exc.value.code == ErrorCode.FORBIDDEN

        # Both DLQ jobs MUST still be untouched DEAD_LETTER with 0 audit rows!
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job05_verify")
        ) as uow:
            for jid in (job1_id, job2_id):
                row = (
                    await uow.session.scalars(
                        select(JobRecordModel).where(JobRecordModel.id == jid)
                    )
                ).one()
                assert row.status == "DEAD_LETTER"
                assert row.resolved_at is None
                assert row.dead_lettered_at is not None
            audit_cnt = await uow.session.scalar(
                select(func.count(AuditEventModel.id)).where(
                    AuditEventModel.target_id.in_([str(job1_id), str(job2_id)])
                )
            )
            assert audit_cnt == 0

        # 4. Authorized CLI `dlq list` returns strictly sanitized metadata (0 raw secrets/payload).
        res_list = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "list", "--job-type", jt, "--limit", "10", "--operator-id", "ops.oncall"],
            env=env_ok,
        )
        assert res_list.returncode == 0, res_list.stderr
        assert _JWT_SECRET not in res_list.stdout
        assert _DSN_SECRET not in res_list.stdout
        assert "tp_worker_local_dev" not in res_list.stdout
        assert "payload_json" not in res_list.stdout
        list_body = json.loads(res_list.stdout)
        assert list_body["count"] == 2
        listed_by_id = {item["job_id"]: item for item in list_body["jobs"]}
        assert set(listed_by_id.keys()) == {str(job1_id), str(job2_id)}
        assert listed_by_id[str(job1_id)]["last_error_summary"] == "Job execution failed."

        # Reject reason containing raw secret via CLI without changing DB.
        res_bad_reason = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "replay", str(job1_id), "--reason", f"bad Bearer {_JWT_SECRET}"],
            env=env_ok,
        )
        assert res_bad_reason.returncode != 0
        assert "VALIDATION_ERROR" in res_bad_reason.stderr

        # Wrong-state guard: replaying or discarding PENDING job fails with VERSION_CONFLICT.
        res_wrong_replay = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "replay", str(pending_job_id), "--reason", "Wrong state test"],
            env=env_ok,
        )
        assert res_wrong_replay.returncode != 0
        assert "VERSION_CONFLICT" in res_wrong_replay.stderr

        res_wrong_discard = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "discard", str(pending_job_id), "--reason", "Wrong state test"],
            env=env_ok,
        )
        assert res_wrong_discard.returncode != 0
        assert "VERSION_CONFLICT" in res_wrong_discard.stderr

        # 5. Authorized CLI `dlq replay` on job1 -> PENDING -> DLQ count 2 -> 1 -> runs once OK!
        res_replay = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "replay", str(job1_id), "--reason", "Fixed handler bug; safe idempotent retry"],
            env=env_ok,
        )
        assert res_replay.returncode == 0, res_replay.stderr
        replay_body = json.loads(res_replay.stdout)
        assert replay_body["status"] == "PENDING"
        assert replay_body["attempt_count"] == 0

        # Repeated replay on already-replayed job1 fails with VERSION_CONFLICT.
        res_repeat_replay = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "replay", str(job1_id), "--reason", "Duplicate replay"],
            env=env_ok,
        )
        assert res_repeat_replay.returncode != 0
        assert "VERSION_CONFLICT" in res_repeat_replay.stderr

        post_replay_now = max(baseline_now, datetime.now(UTC)) + timedelta(seconds=5)
        assert post_replay_now < baseline_now + timedelta(hours=1)
        run_clock = FixedClock(post_replay_now)

        await collect_job_queue_snapshot(sf, clock=run_clock, metrics=metrics)
        assert metrics.job_dead_letter_count.labels(job_type=jt)._value.get() == 1.0
        assert metrics.job_pending.labels(job_type=jt)._value.get() == 1.0
        assert metrics.job_scheduled_future.labels(job_type=jt)._value.get() == 1.0

        # Execute replayed job1 once idempotently to SUCCEEDED while pending_job_id stays future.

        async def _replay_ok(ctx: JobContext) -> None:
            replayed_keys.append(ctx.dedup_key)

        reg = JobHandlerRegistry()
        reg.register(jt, _replay_ok)
        runner = JobRunner(sf, registry=reg, clock=run_clock, worker_id=f"rep-{prefix}")
        # Execute only job1 (pending_job_id is at baseline_now + 1h so won't be claimed).
        outcomes = await runner.run_batch(max_slots=5)
        assert outcomes == ["succeeded"]
        assert replayed_keys == [f"{prefix}-dlq-1"]

        # 6. Authorized CLI `dlq discard` on job2 -> DISCARDED -> DLQ count 1 -> 0!
        res_discard = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "discard", str(job2_id), "--reason", "Obsolete job type retired"],
            env=env_ok,
        )
        assert res_discard.returncode == 0, res_discard.stderr
        discard_body = json.loads(res_discard.stdout)
        assert discard_body["status"] == "DISCARDED"
        assert discard_body["resolved_at"] is not None

        # Repeated discard AND replay of terminal DISCARDED job2 fail with VERSION_CONFLICT.
        res_repeat_discard = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "discard", str(job2_id), "--reason", "Repeat discard"],
            env=env_ok,
        )
        assert res_repeat_discard.returncode != 0
        assert "VERSION_CONFLICT" in res_repeat_discard.stderr

        res_replay_discarded = await asyncio.to_thread(
            _run_cli_subprocess,
            ["dlq", "replay", str(job2_id), "--reason", "Attempt replay after discard"],
            env=env_ok,
        )
        assert res_replay_discarded.returncode != 0
        assert "VERSION_CONFLICT" in res_replay_discarded.stderr

        post_discard_clock = FixedClock(max(baseline_now, datetime.now(UTC)) + timedelta(seconds=5))
        await collect_job_queue_snapshot(sf, clock=post_discard_clock, metrics=metrics)
        assert metrics.job_dead_letter_count.labels(job_type=jt)._value.get() == 0.0
        assert metrics.job_scheduled_future.labels(job_type=jt)._value.get() == 1.0

        # 7. Verify timestamps and exact canonical immutable audit_events rows in PostgreSQL.
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job05_verify")
        ) as uow:
            j1 = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.id == job1_id)
                )
            ).one()
            assert j1.status == "SUCCEEDED"
            assert j1.dead_lettered_at is None
            assert j1.resolved_at is None

            j2 = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.id == job2_id)
                )
            ).one()
            assert j2.status == "DISCARDED"
            assert j2.dead_lettered_at is not None
            assert j2.resolved_at is not None
            assert j2.resolved_at >= j2.dead_lettered_at

            pending_row = (
                await uow.session.scalars(
                    select(JobRecordModel).where(JobRecordModel.id == pending_job_id)
                )
            ).one()
            assert pending_row.status == "PENDING"
            assert pending_row.attempt_count == 0

            audits = (
                await uow.session.scalars(
                    select(AuditEventModel)
                    .where(AuditEventModel.target_id.in_([str(job1_id), str(job2_id)]))
                    .order_by(AuditEventModel.occurred_at.asc())
                )
            ).all()
            assert len(audits) == 2
            by_target = {a.target_id: a for a in audits}

            a1 = by_target[str(job1_id)]
            assert a1.action == "worker.job.dead_letter_replayed"
            assert a1.actor_type == "system"
            assert a1.actor_id == "sys:operator:ops.oncall"
            assert a1.metadata_json["reason"] == "Fixed handler bug; safe idempotent retry"
            assert a1.metadata_json["previous_status"] == "DEAD_LETTER"
            assert a1.metadata_json["new_status"] == "PENDING"

            a2 = by_target[str(job2_id)]
            assert a2.action == "worker.job.dead_letter_discarded"
            assert a2.actor_type == "system"
            assert a2.actor_id == "sys:operator:ops.oncall"
            assert a2.metadata_json["reason"] == "Obsolete job type retired"
            assert a2.metadata_json["previous_status"] == "DEAD_LETTER"
            assert a2.metadata_json["new_status"] == "DISCARDED"
    finally:
        await worker_engine.dispose()
        async with mig_engine.begin() as conn:
            await conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}%"))
            )
            await conn.execute(
                delete(AuditEventModel).where(
                    AuditEventModel.target_id.in_([str(job1_id), str(job2_id)])
                )
            )
        await mig_engine.dispose()


async def test_b0_job08_standing_metrics_over_500_trips_restart_persistence_and_failure_safety(
    worker_db_url: str,
    migrator_db_url: str,
) -> None:
    """B0-JOB-08 / EXP-JOB-08: /metrics & /health/live, >500 overdue, restart, failure bounds."""
    prefix = f"b0j8-{uuid4().hex[:8]}"
    jt = f"b0j8.{uuid4().hex[:8]}.job"
    now = datetime(2026, 12, 10, 18, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    worker_engine = create_async_db_engine(
        worker_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf = create_session_factory(worker_engine)
    acct_id = uuid4()
    overdue_trip_ids = [uuid4() for _ in range(510)]

    try:
        # 1. Clean baseline: verify empty-set lifecycle summary returns 0 count and 0.0 lag!
        async with mig_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.trip_memberships"))
            await conn.execute(text("DELETE FROM public.trip_plans"))
            await conn.execute(text("DELETE FROM public.trips"))

        empty_metrics = WorkerMetrics(allowed_job_types=(jt,))
        await collect_trip_lifecycle_snapshot(sf, clock=clock, metrics=empty_metrics)
        assert empty_metrics.trip_lifecycle_overdue_count._value.get() == 0.0
        assert empty_metrics.trip_lifecycle_transition_lag_seconds._value.get() == 0.0

        # 2. Seed 510 overdue PLANNING trips (oldest overdue by 720s, rest by 60..569s)
        #    plus 2 DEAD_LETTER, 1 LEASED, and 5 future PENDING jobs!
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts ("
                    "  id, issuer, external_subject, external_identity_hash, display_name"
                    ") VALUES (:id, 'https://b0j8.local', :sub, :h, 'Metrics Owner')"
                ),
                {
                    "id": acct_id,
                    "sub": f"sub-{prefix}",
                    "h": f"ext:sha256:{uuid4().hex}{uuid4().hex}",
                },
            )
            trip_rows = []
            mem_rows = []
            for idx, tid in enumerate(overdue_trip_ids):
                sc = f"trip:{tid}"
                lag_sec = 720 if idx == 0 else (60 + idx)
                trip_rows.append(
                    {
                        "tid": tid,
                        "aid": acct_id,
                        "sc": sc,
                        "title": f"Overdue {idx}",
                        "sat": now - timedelta(seconds=lag_sec),
                        "eat": now + timedelta(days=3),
                        "c": now - timedelta(days=1),
                    }
                )
                mem_rows.append({"sc": sc, "aid": acct_id, "tid": tid})
            await conn.execute(
                text(
                    "INSERT INTO public.trips ("
                    "  id, owner_account_id, scope_id, mode, status, title, destination_summary, "
                    "  notes, base_currency, expected_travelers, start_at_utc, end_at_utc, "
                    "  version, created_at, updated_at"
                    ") VALUES ("
                    "  :tid, :aid, :sc, 'SOLO', 'PLANNING', :title, 'Hanoi', '', 'VND', 1, "
                    "  :sat, :eat, 1, :c, :c"
                    ")"
                ),
                trip_rows,
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_memberships ("
                    "  scope_id, account_id, trip_id, role, status, scope_version, key_epoch"
                    ") VALUES (:sc, :aid, :tid, 'OWNER', 'ACTIVE', 1, 1)"
                ),
                mem_rows,
            )

        # Verify worker_discover_due_trip_transitions(now, 500) caps items at 500 while reporting
        # exact full-set total_overdue_count == 510 and oldest_due_lag_seconds == 720.0!
        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job08_disc")
        ) as uow:
            full_disc = await discover_due_trip_transitions(uow.session, now=now, limit=500)
            assert len(full_disc.items) == 500
            assert full_disc.total_overdue_count == 510
            assert full_disc.oldest_due_lag_seconds == pytest.approx(720.0, abs=0.5)

        async with SqlAlchemyUnitOfWork(
            sf, actor_context=DbActorContext.system("b0_job08_seed_jobs")
        ) as uow:
            seed_jobs = [
                JobRecordModel(
                    id=uuid4(),
                    job_type=jt,
                    dedup_key=f"{prefix}-dlq-{i}",
                    payload_json={},
                    status="DEAD_LETTER",
                    attempt_count=3,
                    max_attempts=3,
                    available_at=now - timedelta(minutes=5),
                    created_at=now - timedelta(minutes=10),
                    updated_at=now - timedelta(minutes=5),
                    dead_lettered_at=now - timedelta(minutes=5),
                )
                for i in range(2)
            ] + [
                JobRecordModel(
                    id=uuid4(),
                    job_type=jt,
                    dedup_key=f"{prefix}-leased-0",
                    payload_json={},
                    status="LEASED",
                    attempt_count=1,
                    max_attempts=3,
                    available_at=now - timedelta(seconds=10),
                    lease_token=uuid4(),
                    leased_by="active-w",
                    leased_at=now - timedelta(seconds=5),
                    lease_expires_at=now + timedelta(seconds=60),
                    created_at=now - timedelta(seconds=15),
                    updated_at=now - timedelta(seconds=5),
                ),
                *[
                    JobRecordModel(
                        id=uuid4(),
                        job_type=jt,
                        dedup_key=f"{prefix}-fut-{i}",
                        payload_json={},
                        status="PENDING",
                        attempt_count=0,
                        max_attempts=3,
                        available_at=now + timedelta(days=2),
                        created_at=now,
                        updated_at=now,
                    )
                    for i in range(5)
                ],
            ]
            uow.session.add_all(seed_jobs)
            await uow.commit()

        # 3. Simulated worker restart: brand-new WorkerRuntime + fresh WorkerMetrics registry
        #    scrapes live private loopback /health/live and /metrics immediately on startup!
        worker_settings = load_worker_settings(
            env_file=None,
            database_enabled=True,
            database_url=worker_db_url,
            metrics_enabled=True,
            worker_metrics_host="127.0.0.1",
        )
        fresh_metrics = WorkerMetrics(allowed_job_types=(jt,))
        runtime = create_worker_runtime(
            worker_settings,
            clock=clock,
            metrics=fresh_metrics,
            metrics_server_port_override=0,
        )
        async with runtime.lifespan() as resources:
            assert resources.metrics_server is not None
            port = resources.metrics_server.bound_port
            assert port is not None and port > 0
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                r_live = await client.get("/health/live")
                assert r_live.status_code == 200
                assert r_live.json() == {"status": "alive"}
                assert r_live.headers["cache-control"] == "no-store"

                r_metrics = await client.get("/metrics")
                assert r_metrics.status_code == 200
                body = r_metrics.text

            parsed = _parse_metrics(body)
            assert (
                _sample_value(
                    parsed, "job_dead_letter_count", "job_dead_letter_count", {"job_type": jt}
                )
                == 2.0
            )
            assert (
                _sample_value(parsed, "job_leased_active", "job_leased_active", {"job_type": jt})
                == 1.0
            )
            assert (
                _sample_value(
                    parsed, "job_scheduled_future", "job_scheduled_future", {"job_type": jt}
                )
                == 5.0
            )
            assert (
                _sample_value(
                    parsed, "trip_lifecycle_overdue_count", "trip_lifecycle_overdue_count", {}
                )
                == 510.0
            )
            assert _sample_value(
                parsed,
                "trip_lifecycle_transition_lag_seconds",
                "trip_lifecycle_transition_lag_seconds",
                {},
            ) == pytest.approx(720.0, abs=0.5)

            # Cardinality & zero-PII/ID label checks (well below 500 worker series budget).
            total_samples = sum(len(samples) for samples in parsed.values())
            assert total_samples < 500
            for forbidden_label in (
                "trip_id",
                "job_id",
                "operation_id",
                "account_id",
                "request_id",
            ):
                assert f"{forbidden_label}=" not in body
            assert "tp_worker_local_dev" not in body

            # 4. Failed DB collection MUST retain last-success values & NOT advance poll timestamp!
            poll_ts_before = fresh_metrics.queue_last_successful_poll_timestamp_seconds.labels(
                stage="runner"
            )._value.get()
            clock.advance(timedelta(seconds=90))

            def _failing_sf() -> Any:
                raise RuntimeError("simulated DB failure")

            with pytest.raises(RuntimeError, match="simulated DB failure"):
                await collect_worker_standing_snapshots(
                    _failing_sf,  # type: ignore[arg-type]
                    clock=clock,
                    metrics=fresh_metrics,
                )
            with pytest.raises(RuntimeError, match="simulated DB failure"):
                await collect_trip_lifecycle_snapshot(
                    _failing_sf,  # type: ignore[arg-type]
                    clock=clock,
                    metrics=fresh_metrics,
                )
            assert fresh_metrics.job_dead_letter_count.labels(job_type=jt)._value.get() == 2.0
            assert fresh_metrics.trip_lifecycle_overdue_count._value.get() == 510.0
            assert (
                fresh_metrics.queue_last_successful_poll_timestamp_seconds.labels(
                    stage="runner"
                )._value.get()
                == poll_ts_before
            )
    finally:
        await worker_engine.dispose()
        async with mig_engine.begin() as conn:
            await conn.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}%"))
            )
            await conn.execute(
                text("DELETE FROM public.trip_memberships WHERE account_id = :aid"),
                {"aid": acct_id},
            )
            await conn.execute(
                text("DELETE FROM public.trips WHERE owner_account_id = :aid"),
                {"aid": acct_id},
            )
            await conn.execute(
                text("DELETE FROM public.accounts WHERE id = :aid"),
                {"aid": acct_id},
            )
            await conn.execute(
                text(
                    "UPDATE public.job_schedules "
                    "SET enabled = false, last_run_at = NULL, lease_token = NULL, "
                    "    lease_expires_at = NULL, payload_json = '{}'::jsonb"
                )
            )
        await mig_engine.dispose()
