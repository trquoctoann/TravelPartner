from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.clock import Clock
from travel_partner.core.outbox_keys import (
    _require_non_empty,
    build_lifecycle_dedup_key,
    build_notification_dedup_key,
    format_utc_iso_canonical,
    is_future_milestone,
    schedule_generation_matches,
)
from travel_partner.core.ports import (
    JobContext,
    JobHandler,
    OutboxMessageInput,
    PermanentJobError,
    RetryableJobError,
)
from travel_partner.platform.idempotency import validate_persisted_response_payload
from travel_partner.platform.metrics import WorkerMetrics
from travel_partner.platform.models import (
    JobRecordModel,
    JobScheduleModel,
    OutboxMessageModel,
)
from travel_partner.platform.observability import (
    bind_request_context,
    log_event,
    reset_request_context,
)
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork
from travel_partner.platform.worker_db import discover_due_trip_transitions
from travel_partner.platform.worker_operator import (
    DeadLetterJobSummary,
    WorkerOperatorPolicyAuthorizer,
    discard_dead_letter_job,
    list_dead_letter_jobs,
    replay_dead_letter_job,
)

_MAX_ERROR_CODE_LENGTH = 64
_MAX_ERROR_SUMMARY_LENGTH = 256
_MAX_JITTER_FRACTION = 0.25

CANONICAL_WORKER_SCHEDULES: tuple[str, ...] = (
    "trip.lifecycle.catchup_sweep",
    "sync.changes.compact",
    "temporal.tzdb_upgrade_audit",
    "retention.purge_expired_operational_records",
)

# Declared R1.3 reminder and tzdb-review outbox event families held durably without
# fake delivery consumers or UNKNOWN_HANDLER DLQ churn until R1.3 delivery lands.
DEFERRED_OUTBOX_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "reminder.booking.changed",
        "reminder.booking.cancelled",
        "reminder.checklist.scheduled",
        "reminder.checklist.cancelled",
        "reminder.trip.lifecycle.cancelled",
        "temporal.tzdb_upgrade.review_required",
    }
)
_SENSITIVE_SUMMARY_RE = re.compile(
    r"(?i)(?:bearer\s+\S+|postgresql(?:\+psycopg)?://\S+|x-amz-signature=|x-amz-credential=|"
    r"[?&](?:token|sig|signature|password)=|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.)"
)


def compute_retry_delay_seconds(
    *,
    attempt_count: int,
    base_seconds: float,
    max_seconds: float,
    jitter_fraction: float | None = None,
) -> float:
    """Compute exponential retry backoff with bounded additive jitter capped at max_seconds."""
    if base_seconds <= 0 or max_seconds <= 0 or max_seconds < base_seconds:
        raise ValueError("Backoff bounds must be positive with max_seconds >= base_seconds.")
    exponent = min(max(0, attempt_count - 1), 30)
    raw_delay = min(max_seconds, base_seconds * (2.0**exponent))
    if jitter_fraction is None:
        # Use secrets.randbelow for bounded [0, 0.25) jitter without non-crypto PRNG warnings.
        fraction = (secrets.randbelow(1000) / 1000.0) * _MAX_JITTER_FRACTION
    else:
        if jitter_fraction < 0.0 or jitter_fraction > _MAX_JITTER_FRACTION:
            raise ValueError(f"jitter_fraction must be within [0.0, {_MAX_JITTER_FRACTION}].")
        fraction = jitter_fraction
    return min(max_seconds, raw_delay * (1.0 + fraction))


def sanitize_error_code(code: str, *, default: str = "HANDLER_ERROR") -> str:
    cleaned = code.strip().upper()
    if not cleaned or len(cleaned) > _MAX_ERROR_CODE_LENGTH:
        return default
    if any(not (ch.isalnum() or ch in {"_", "-"}) for ch in cleaned):
        return default
    return cleaned


def sanitize_error_summary(summary: str, *, fallback: str = "Job execution failed.") -> str:
    """Normalize and redact error summaries so DSNs, tokens, or signed URLs never persist."""
    collapsed = " ".join(summary.split())
    if not collapsed or _SENSITIVE_SUMMARY_RE.search(collapsed) is not None:
        return fallback
    if len(collapsed) > _MAX_ERROR_SUMMARY_LENGTH:
        return collapsed[: _MAX_ERROR_SUMMARY_LENGTH - 3] + "..."
    return collapsed


# Re-exported pure generation-aware dedup helpers from travel_partner.core.outbox_keys.
__all_outbox_keys__ = (
    build_lifecycle_dedup_key,
    build_notification_dedup_key,
    format_utc_iso_canonical,
    is_future_milestone,
    schedule_generation_matches,
)


@dataclass(frozen=True, slots=True)
class AggregateCancellationResult:
    """Counts of pending outbox and job rows atomically transitioned to CANCELLED."""

    cancelled_outbox_count: int
    cancelled_job_count: int


async def enqueue_job_in_session(
    session: AsyncSession,
    *,
    job_type: str,
    dedup_key: str,
    payload: Mapping[str, Any],
    available_at: datetime,
    now: datetime,
    max_attempts: int = 8,
    source_outbox_id: UUID | None = None,
    request_id: str | None = None,
    correlation_id: str | None = None,
    operation_id: str | None = None,
) -> JobRecordModel | None:
    """Idempotently enqueue a PENDING job_records row by dedup_key within an active transaction."""
    clean_job_type = _require_non_empty(job_type, field_name="job_type", max_length=128)
    clean_dedup_key = _require_non_empty(dedup_key, field_name="dedup_key", max_length=255)
    if isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")
    safe_payload = validate_persisted_response_payload(payload)
    inserted = (
        await session.execute(
            pg_insert(JobRecordModel)
            .values(
                id=uuid4(),
                job_type=clean_job_type,
                dedup_key=clean_dedup_key,
                source_outbox_id=source_outbox_id,
                payload_json=safe_payload,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
                status="PENDING",
                attempt_count=0,
                max_attempts=max_attempts,
                available_at=available_at,
                lease_token=None,
                leased_by=None,
                leased_at=None,
                lease_expires_at=None,
                last_error_code=None,
                last_error_summary=None,
                created_at=now,
                updated_at=now,
                completed_at=None,
                dead_lettered_at=None,
                cancelled_at=None,
                resolved_at=None,
            )
            .on_conflict_do_nothing(index_elements=[JobRecordModel.dedup_key])
            .returning(JobRecordModel)
        )
    ).scalar_one_or_none()
    await session.flush()
    return inserted


class OutboxWriter:
    """Appends durable outbox intents inside the caller's domain UnitOfWork (never commits)."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    async def enqueue(
        self,
        session: AsyncSession,
        message: OutboxMessageInput,
    ) -> OutboxMessageModel | None:
        """Idempotently stage a PENDING outbox message by dedup_key within the active UoW."""
        event_type = _require_non_empty(message.event_type, field_name="event_type", max_length=128)
        dedup_key = _require_non_empty(message.dedup_key, field_name="dedup_key", max_length=255)
        aggregate_type = _require_non_empty(
            message.aggregate_type, field_name="aggregate_type", max_length=64
        )
        aggregate_id = _require_non_empty(
            message.aggregate_id, field_name="aggregate_id", max_length=128
        )
        safe_payload = validate_persisted_response_payload(message.payload)
        now = self._clock.now()
        available_at = message.available_at if message.available_at is not None else now

        inserted = (
            await session.execute(
                pg_insert(OutboxMessageModel)
                .values(
                    id=uuid4(),
                    event_type=event_type,
                    dedup_key=dedup_key,
                    aggregate_type=aggregate_type,
                    aggregate_id=aggregate_id,
                    payload_json=safe_payload,
                    request_id=message.request_id,
                    correlation_id=message.correlation_id,
                    operation_id=message.operation_id,
                    status="PENDING",
                    available_at=available_at,
                    created_at=now,
                    dispatched_at=None,
                    cancelled_at=None,
                )
                .on_conflict_do_nothing(index_elements=[OutboxMessageModel.dedup_key])
                .returning(OutboxMessageModel)
            )
        ).scalar_one_or_none()
        await session.flush()
        return inserted

    async def cancel_pending_for_aggregate(
        self,
        session: AsyncSession,
        *,
        aggregate_type: str,
        aggregate_id: str,
        dedup_prefix: str | None = None,
    ) -> AggregateCancellationResult:
        """Atomically cancel PENDING outbox and linked PENDING jobs inside caller's active UoW."""
        clean_agg_type = _require_non_empty(
            aggregate_type, field_name="aggregate_type", max_length=64
        )
        clean_agg_id = _require_non_empty(aggregate_id, field_name="aggregate_id", max_length=128)
        clean_prefix = (
            _require_non_empty(dedup_prefix, field_name="dedup_prefix", max_length=255)
            if dedup_prefix is not None
            else None
        )
        now = self._clock.now()

        outbox_stmt = (
            update(OutboxMessageModel)
            .where(
                OutboxMessageModel.aggregate_type == clean_agg_type,
                OutboxMessageModel.aggregate_id == clean_agg_id,
                OutboxMessageModel.status == "PENDING",
            )
            .values(status="CANCELLED", cancelled_at=now)
            .returning(OutboxMessageModel.id)
        )
        if clean_prefix is not None:
            outbox_stmt = outbox_stmt.where(
                func.left(OutboxMessageModel.dedup_key, len(clean_prefix)) == clean_prefix
            )
        cancelled_outbox_ids = (await session.execute(outbox_stmt)).scalars().all()

        aggregate_outbox_ids = select(OutboxMessageModel.id).where(
            OutboxMessageModel.aggregate_type == clean_agg_type,
            OutboxMessageModel.aggregate_id == clean_agg_id,
        )
        job_stmt = (
            update(JobRecordModel)
            .where(
                JobRecordModel.status == "PENDING",
                JobRecordModel.source_outbox_id.in_(aggregate_outbox_ids),
            )
            .values(status="CANCELLED", cancelled_at=now, updated_at=now)
            .returning(JobRecordModel.id)
        )
        if clean_prefix is not None:
            job_stmt = job_stmt.where(
                func.left(JobRecordModel.dedup_key, len(clean_prefix)) == clean_prefix
            )
        cancelled_job_ids = (await session.execute(job_stmt)).scalars().all()
        await session.flush()
        return AggregateCancellationResult(
            cancelled_outbox_count=len(cancelled_outbox_ids),
            cancelled_job_count=len(cancelled_job_ids),
        )

    async def cancel_pending_for_trip(
        self,
        session: AsyncSession,
        *,
        trip_id: UUID,
    ) -> AggregateCancellationResult:
        """Atomically cancel all PENDING outbox/job rows scoped strictly to one `trip_id`.

        Safe under `tp_worker` least-privilege permissions (operates solely on operational
        `outbox_messages` and `job_records` using explicit aggregate_id or payload_json->>'trip_id'
        matching; never reads private domain tables or affects unrelated trips).
        """
        trip_id_str = str(trip_id)
        now = self._clock.now()
        outbox_scope = or_(
            and_(
                OutboxMessageModel.aggregate_type == "trip",
                OutboxMessageModel.aggregate_id == trip_id_str,
            ),
            OutboxMessageModel.payload_json["trip_id"].astext == trip_id_str,
        )
        outbox_stmt = (
            update(OutboxMessageModel)
            .where(
                OutboxMessageModel.status == "PENDING",
                outbox_scope,
            )
            .values(status="CANCELLED", cancelled_at=now)
            .returning(OutboxMessageModel.id)
        )
        cancelled_outbox_ids = (await session.execute(outbox_stmt)).scalars().all()

        matching_outbox_ids = select(OutboxMessageModel.id).where(outbox_scope)
        job_stmt = (
            update(JobRecordModel)
            .where(
                JobRecordModel.status == "PENDING",
                or_(
                    JobRecordModel.source_outbox_id.in_(matching_outbox_ids),
                    JobRecordModel.payload_json["trip_id"].astext == trip_id_str,
                ),
            )
            .values(status="CANCELLED", cancelled_at=now, updated_at=now)
            .returning(JobRecordModel.id)
        )
        cancelled_job_ids = (await session.execute(job_stmt)).scalars().all()
        await session.flush()
        return AggregateCancellationResult(
            cancelled_outbox_count=len(cancelled_outbox_ids),
            cancelled_job_count=len(cancelled_job_ids),
        )


async def sync_worker_schedules(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    enabled_schedules: Collection[str],
    clock: Clock,
) -> dict[str, bool]:
    """Idempotently align `job_schedules.enabled` for canonical schedules without resetting leases.

    Preserves `next_run_at`, `last_run_at`, `lease_token`, and `lease_expires_at` across restarts.
    """
    enabled_set = frozenset(enabled_schedules)
    unknown = sorted(enabled_set - set(CANONICAL_WORKER_SCHEDULES))
    if unknown:
        raise ValueError(f"Unknown canonical worker schedule key(s): {', '.join(unknown)}.")

    now = clock.now()
    result: dict[str, bool] = {}
    async with SqlAlchemyUnitOfWork(
        session_factory,
        actor_context=DbActorContext.system("worker_bootstrap"),
    ) as uow:
        rows = (
            await uow.session.scalars(
                select(JobScheduleModel)
                .where(JobScheduleModel.schedule_key.in_(CANONICAL_WORKER_SCHEDULES))
                .order_by(JobScheduleModel.schedule_key.asc())
                .with_for_update()
            )
        ).all()
        for row in rows:
            target_enabled = row.schedule_key in enabled_set
            if row.enabled != target_enabled:
                row.enabled = target_enabled
                row.updated_at = now
            result[row.schedule_key] = row.enabled
        await uow.commit()
    return result


async def collect_outbox_queue_snapshot(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    metrics: WorkerMetrics,
    deferred_event_types: Collection[str] = DEFERRED_OUTBOX_EVENT_TYPES,
) -> None:
    """Query bounded due PENDING executable and deferred-held outbox gauges."""
    now = clock.now()
    deferred_set = frozenset(deferred_event_types)
    try:
        async with SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.system("worker_metrics"),
        ) as uow:
            exec_stmt = select(
                OutboxMessageModel.event_type,
                func.count(OutboxMessageModel.id),
                func.min(OutboxMessageModel.available_at),
            ).where(
                OutboxMessageModel.status == "PENDING",
                OutboxMessageModel.available_at <= now,
            )
            if deferred_set:
                exec_stmt = exec_stmt.where(OutboxMessageModel.event_type.notin_(deferred_set))
            raw_rows = (
                await uow.session.execute(exec_stmt.group_by(OutboxMessageModel.event_type))
            ).all()

            deferred_raw_rows: list[Any] = []
            if deferred_set:
                deferred_raw_rows = list(
                    (
                        await uow.session.execute(
                            select(
                                OutboxMessageModel.event_type,
                                func.count(OutboxMessageModel.id),
                            )
                            .where(
                                OutboxMessageModel.status == "PENDING",
                                OutboxMessageModel.event_type.in_(deferred_set),
                            )
                            .group_by(OutboxMessageModel.event_type)
                        )
                    ).all()
                )
    except SQLAlchemyTimeoutError:
        metrics.record_db_pool_timeout()
        raise

    snapshot_rows = [(str(row[0]), int(row[1]), row[2]) for row in raw_rows]
    deferred_snapshot = [(str(row[0]), int(row[1])) for row in deferred_raw_rows]
    metrics.update_outbox_snapshot(snapshot_rows, now=now, deferred_rows=deferred_snapshot)
    metrics.record_stage_successful_poll(stage="dispatcher", timestamp=now)


async def collect_job_queue_snapshot(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    metrics: WorkerMetrics,
) -> None:
    """Query bounded due, future, leased, and DLQ job gauges; leaves gauges stale on fail."""
    now = clock.now()
    try:
        async with SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.system("worker_metrics"),
        ) as uow:
            due_rows = (
                await uow.session.execute(
                    select(
                        JobRecordModel.job_type,
                        func.count(JobRecordModel.id),
                        func.min(JobRecordModel.available_at),
                    )
                    .where(
                        JobRecordModel.status == "PENDING",
                        JobRecordModel.available_at <= now,
                    )
                    .group_by(JobRecordModel.job_type)
                )
            ).all()
            future_rows = (
                await uow.session.execute(
                    select(
                        JobRecordModel.job_type,
                        func.count(JobRecordModel.id),
                    )
                    .where(
                        JobRecordModel.status == "PENDING",
                        JobRecordModel.available_at > now,
                    )
                    .group_by(JobRecordModel.job_type)
                )
            ).all()
            leased_rows = (
                await uow.session.execute(
                    select(
                        JobRecordModel.job_type,
                        func.count(JobRecordModel.id),
                    )
                    .where(JobRecordModel.status == "LEASED")
                    .group_by(JobRecordModel.job_type)
                )
            ).all()
            dlq_rows = (
                await uow.session.execute(
                    select(
                        JobRecordModel.job_type,
                        func.count(JobRecordModel.id),
                    )
                    .where(JobRecordModel.status == "DEAD_LETTER")
                    .group_by(JobRecordModel.job_type)
                )
            ).all()
    except SQLAlchemyTimeoutError:
        metrics.record_db_pool_timeout()
        raise

    snapshot_rows = [(str(row[0]), int(row[1]), row[2]) for row in due_rows]
    future_snapshot = [(str(row[0]), int(row[1])) for row in future_rows]
    leased_snapshot = [(str(row[0]), int(row[1])) for row in leased_rows]
    dlq_snapshot = [(str(row[0]), int(row[1])) for row in dlq_rows]
    metrics.update_job_snapshot(
        snapshot_rows,
        now=now,
        future_rows=future_snapshot,
        leased_rows=leased_snapshot,
        dead_letter_rows=dlq_snapshot,
    )
    metrics.record_stage_successful_poll(stage="runner", timestamp=now)


async def collect_trip_lifecycle_snapshot(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    metrics: WorkerMetrics,
) -> None:
    """Query exact full-set overdue trip lifecycle count & lag via Candidate 1 SQL function."""
    now = clock.now()
    try:
        async with SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.system("worker_metrics"),
        ) as uow:
            discovery = await discover_due_trip_transitions(uow.session, now=now, limit=0)
    except SQLAlchemyTimeoutError:
        metrics.record_db_pool_timeout()
        raise

    metrics.update_trip_lifecycle_snapshot(
        overdue_count=discovery.total_overdue_count,
        oldest_due_lag_seconds=discovery.oldest_due_lag_seconds,
    )


async def collect_worker_standing_snapshots(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    metrics: WorkerMetrics,
) -> None:
    """Refresh all standing outbox, job, and trip-lifecycle visibility gauges."""
    await collect_outbox_queue_snapshot(session_factory, clock=clock, metrics=metrics)
    await collect_job_queue_snapshot(session_factory, clock=clock, metrics=metrics)
    await collect_trip_lifecycle_snapshot(session_factory, clock=clock, metrics=metrics)


class OutboxDispatcher:
    """Relays due PENDING outbox messages into idempotent executable job_records."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Clock,
        worker_id: str,
        batch_size: int = 10,
        default_max_attempts: int = 8,
        event_to_job_type: Callable[[str], str] | None = None,
        deferred_event_types: Collection[str] = DEFERRED_OUTBOX_EVENT_TYPES,
        metrics: WorkerMetrics | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        if default_max_attempts < 1:
            raise ValueError("default_max_attempts must be at least 1.")
        self._session_factory = session_factory
        self._clock = clock
        self._worker_id = worker_id
        self._batch_size = batch_size
        self._default_max_attempts = default_max_attempts
        self._event_to_job_type = (
            event_to_job_type if event_to_job_type is not None else lambda event_type: event_type
        )
        self._deferred_event_types: frozenset[str] = frozenset(deferred_event_types)
        self._metrics = metrics
        self._logger = (
            logger if logger is not None else logging.getLogger("travel_partner.worker.dispatcher")
        )
        self._actor_context = DbActorContext.system("worker_dispatcher")
        self.last_poll_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None

    async def dispatch_batch(
        self,
        *,
        dispatch_future: bool = True,
        stop_event: asyncio.Event | None = None,
    ) -> int:
        """Claim a batch of PENDING outbox messages and create idempotent jobs atomically."""
        if stop_event is not None and stop_event.is_set():
            return 0
        now = self._clock.now()
        dispatched_count = 0

        try:
            async with SqlAlchemyUnitOfWork(
                self._session_factory,
                actor_context=self._actor_context,
            ) as uow:
                stmt = select(OutboxMessageModel).where(OutboxMessageModel.status == "PENDING")
                if self._deferred_event_types:
                    stmt = stmt.where(
                        OutboxMessageModel.event_type.notin_(self._deferred_event_types)
                    )
                if not dispatch_future:
                    stmt = stmt.where(OutboxMessageModel.available_at <= now)
                messages = (
                    await uow.session.scalars(
                        stmt.order_by(
                            OutboxMessageModel.available_at.asc(),
                            OutboxMessageModel.created_at.asc(),
                        )
                        .limit(self._batch_size)
                        .with_for_update(skip_locked=True)
                    )
                ).all()

                for msg in messages:
                    job_type = _require_non_empty(
                        self._event_to_job_type(msg.event_type),
                        field_name="job_type",
                        max_length=128,
                    )
                    await uow.session.execute(
                        pg_insert(JobRecordModel)
                        .values(
                            id=uuid4(),
                            job_type=job_type,
                            dedup_key=msg.dedup_key,
                            source_outbox_id=msg.id,
                            payload_json=dict(msg.payload_json),
                            request_id=msg.request_id,
                            correlation_id=msg.correlation_id,
                            operation_id=msg.operation_id,
                            status="PENDING",
                            attempt_count=0,
                            max_attempts=self._default_max_attempts,
                            available_at=msg.available_at,
                            lease_token=None,
                            leased_by=None,
                            leased_at=None,
                            lease_expires_at=None,
                            last_error_code=None,
                            last_error_summary=None,
                            created_at=now,
                            updated_at=now,
                            completed_at=None,
                            dead_lettered_at=None,
                            cancelled_at=None,
                            resolved_at=None,
                        )
                        .on_conflict_do_nothing(index_elements=[JobRecordModel.dedup_key])
                    )
                    msg.status = "DISPATCHED"
                    msg.dispatched_at = now
                    dispatched_count += 1

                await uow.commit()
        except SQLAlchemyTimeoutError:
            if self._metrics is not None:
                self._metrics.record_db_pool_timeout()
            raise

        self.last_poll_at = now
        self.last_heartbeat_at = now
        if self._metrics is not None and not (stop_event is not None and stop_event.is_set()):
            await collect_outbox_queue_snapshot(
                self._session_factory,
                clock=self._clock,
                metrics=self._metrics,
                deferred_event_types=self._deferred_event_types,
            )
        if dispatched_count > 0:
            log_event(
                self._logger,
                logging.INFO,
                "outbox.batch_dispatched",
                stage="dispatcher",
                worker_id=self._worker_id,
                batch_count=dispatched_count,
                outcome="dispatched",
            )
        return dispatched_count


@dataclass(frozen=True, slots=True)
class ClaimedSchedule:
    """Fenced claim on a due periodic schedule occurrence prior to enqueue/advance commit."""

    schedule_key: str
    job_type: str
    payload: Mapping[str, Any]
    interval_seconds: int
    max_attempts: int
    scheduled_for: datetime
    lease_token: UUID
    lease_expires_at: datetime


class PeriodicJobScheduler:
    """Leader-safe SKIP LOCKED scheduler coordinating recurring job_schedules occurrences."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Clock,
        worker_id: str,
        batch_size: int = 10,
        lease_seconds: int | float = 30,
        default_max_attempts: int = 8,
        metrics: WorkerMetrics | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive.")
        if default_max_attempts < 1:
            raise ValueError("default_max_attempts must be at least 1.")
        self._session_factory = session_factory
        self._clock = clock
        self._worker_id = worker_id
        self._batch_size = batch_size
        self._lease_seconds = float(lease_seconds)
        self._default_max_attempts = default_max_attempts
        self._metrics = metrics
        self._logger = (
            logger if logger is not None else logging.getLogger("travel_partner.worker.scheduler")
        )
        self._actor_context = DbActorContext.system("worker_scheduler")
        self.last_poll_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None

    async def claim_due_schedules(
        self,
        *,
        limit: int | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> list[ClaimedSchedule]:
        """Claim due enabled schedules with SKIP LOCKED leases and commit immediately."""
        if stop_event is not None and stop_event.is_set():
            return []
        effective_limit = self._batch_size if limit is None else limit
        if effective_limit < 1:
            raise ValueError("limit must be at least 1.")

        now = self._clock.now()
        lease_expires_at = now + timedelta(seconds=self._lease_seconds)
        claimed: list[ClaimedSchedule] = []

        try:
            async with SqlAlchemyUnitOfWork(
                self._session_factory,
                actor_context=self._actor_context,
            ) as uow:
                rows = (
                    await uow.session.scalars(
                        select(JobScheduleModel)
                        .where(
                            JobScheduleModel.enabled.is_(True),
                            JobScheduleModel.next_run_at <= now,
                            or_(
                                JobScheduleModel.lease_expires_at.is_(None),
                                JobScheduleModel.lease_expires_at <= now,
                            ),
                        )
                        .order_by(
                            JobScheduleModel.next_run_at.asc(),
                            JobScheduleModel.schedule_key.asc(),
                        )
                        .limit(effective_limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()

                for row in rows:
                    lease_token = uuid4()
                    row.lease_token = lease_token
                    row.lease_expires_at = lease_expires_at
                    row.updated_at = now
                    claimed.append(
                        ClaimedSchedule(
                            schedule_key=row.schedule_key,
                            job_type=row.job_type,
                            payload=dict(row.payload_json),
                            interval_seconds=row.interval_seconds,
                            max_attempts=row.max_attempts,
                            scheduled_for=row.next_run_at,
                            lease_token=lease_token,
                            lease_expires_at=lease_expires_at,
                        )
                    )
                await uow.commit()
        except SQLAlchemyTimeoutError:
            if self._metrics is not None:
                self._metrics.record_db_pool_timeout()
            raise

        self.last_poll_at = now
        self.last_heartbeat_at = now
        if self._metrics is not None:
            self._metrics.record_stage_successful_poll(stage="scheduler", timestamp=now)
        return claimed

    async def commit_claimed_schedule(self, claim: ClaimedSchedule) -> bool:
        """Atomically enqueue the occurrence job and advance next_run_at, fenced by lease_token."""
        now = self._clock.now()
        # Advance from current wall clock so multi-day outages emit one catch-up job, not backlog.
        next_run_at = now + timedelta(seconds=claim.interval_seconds)
        dedup_key = _require_non_empty(
            f"schedule:{claim.schedule_key}:{format_utc_iso_canonical(claim.scheduled_for)}",
            field_name="dedup_key",
            max_length=255,
        )
        occurrence_payload: dict[str, Any] = {
            "schedule_key": claim.schedule_key,
            "scheduled_for_utc": format_utc_iso_canonical(claim.scheduled_for),
            **dict(claim.payload),
        }

        try:
            async with SqlAlchemyUnitOfWork(
                self._session_factory,
                actor_context=self._actor_context,
            ) as uow:
                updated_key = (
                    await uow.session.execute(
                        update(JobScheduleModel)
                        .where(
                            JobScheduleModel.schedule_key == claim.schedule_key,
                            JobScheduleModel.enabled.is_(True),
                            JobScheduleModel.lease_token == claim.lease_token,
                        )
                        .values(
                            last_run_at=now,
                            next_run_at=next_run_at,
                            lease_token=None,
                            lease_expires_at=None,
                            updated_at=now,
                        )
                        .returning(JobScheduleModel.schedule_key)
                    )
                ).scalar_one_or_none()
                if updated_key is None:
                    await uow.rollback()
                    log_event(
                        self._logger,
                        logging.WARNING,
                        "scheduler.stale_commit_rejected",
                        stage="scheduler",
                        worker_id=self._worker_id,
                        outcome="lease_lost",
                    )
                    return False

                await enqueue_job_in_session(
                    uow.session,
                    job_type=claim.job_type,
                    dedup_key=dedup_key,
                    payload=occurrence_payload,
                    available_at=now,
                    now=now,
                    max_attempts=claim.max_attempts,
                )
                await uow.commit()
        except SQLAlchemyTimeoutError:
            if self._metrics is not None:
                self._metrics.record_db_pool_timeout()
            raise

        self.last_heartbeat_at = now
        if self._metrics is not None:
            self._metrics.record_stage_heartbeat(stage="scheduler", timestamp=now)
        log_event(
            self._logger,
            logging.INFO,
            "scheduler.occurrence_enqueued",
            stage="scheduler",
            worker_id=self._worker_id,
            job_type=claim.job_type,
            outcome="enqueued",
        )
        return True

    async def tick(self, *, stop_event: asyncio.Event | None = None) -> int:
        """Poll and enqueue up to batch_size due schedule occurrences one slot at a time."""
        enqueued = 0
        for _ in range(self._batch_size):
            if stop_event is not None and stop_event.is_set():
                break
            claimed = await self.claim_due_schedules(limit=1, stop_event=stop_event)
            if not claimed:
                break
            if await self.commit_claimed_schedule(claimed[0]):
                enqueued += 1
        return enqueued


class JobHandlerRegistry:
    """Explicit registry mapping job_type identifiers to async handlers (empty by default)."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(
        self,
        job_type: str,
        handler: JobHandler,
        *,
        replace: bool = False,
    ) -> None:
        validated = _require_non_empty(job_type, field_name="job_type", max_length=128)
        if validated in self._handlers and not replace:
            raise ValueError(f"Handler already registered for job_type {validated!r}.")
        self._handlers[validated] = handler

    def get(self, job_type: str) -> JobHandler | None:
        return self._handlers.get(job_type)

    def registered_types(self) -> frozenset[str]:
        return frozenset(self._handlers.keys())


class JobRunner:
    """PostgreSQL-backed job runner enforcing SKIP LOCKED leases, fencing, backoff, and DLQ."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        registry: JobHandlerRegistry,
        clock: Clock,
        worker_id: str,
        batch_size: int = 10,
        lease_seconds: int | float = 60,
        backoff_base_seconds: float = 2.0,
        backoff_max_seconds: float = 300.0,
        handler_timeout_seconds: float | None = None,
        enable_heartbeat: bool = True,
        heartbeat_interval_seconds: float | None = None,
        heartbeat_timeout_seconds: float | None = None,
        jitter_provider: Callable[[], float] | None = None,
        metrics: WorkerMetrics | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive.")
        if backoff_base_seconds <= 0 or backoff_max_seconds < backoff_base_seconds:
            raise ValueError("Backoff bounds must be positive with max >= base.")
        lease_float = float(lease_seconds)
        if handler_timeout_seconds is None:
            resolved_timeout = (
                max(lease_float * 5.0, 300.0) if enable_heartbeat else max(0.5, lease_float * 0.8)
            )
        else:
            resolved_timeout = handler_timeout_seconds
        if resolved_timeout <= 0:
            raise ValueError("handler_timeout_seconds must be positive.")

        resolved_hb_interval = (
            max(0.05, lease_float / 3.0)
            if heartbeat_interval_seconds is None
            else heartbeat_interval_seconds
        )
        if resolved_hb_interval <= 0:
            raise ValueError("heartbeat_interval_seconds must be positive.")

        resolved_hb_timeout = (
            max(0.05, min(resolved_hb_interval * 1.5, lease_float / 2.0))
            if heartbeat_timeout_seconds is None
            else heartbeat_timeout_seconds
        )
        if resolved_hb_timeout <= 0:
            raise ValueError("heartbeat_timeout_seconds must be positive.")

        self._session_factory = session_factory
        self._registry = registry
        self._clock = clock
        self._worker_id = worker_id
        self._batch_size = batch_size
        self._lease_seconds = lease_float
        self._backoff_base_seconds = backoff_base_seconds
        self._backoff_max_seconds = backoff_max_seconds
        self._handler_timeout_seconds = resolved_timeout
        self._enable_heartbeat = enable_heartbeat
        self._heartbeat_interval_seconds = resolved_hb_interval
        self._heartbeat_timeout_seconds = resolved_hb_timeout
        self._jitter_provider = jitter_provider
        self._metrics = metrics
        self._logger = (
            logger if logger is not None else logging.getLogger("travel_partner.worker.runner")
        )
        self._actor_context = DbActorContext.system("worker_runner")
        self.last_poll_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None
        self.lease_renewals_succeeded: int = 0
        self.lease_loss_cancellations: int = 0

    async def reap_expired_exhausted_leases(self) -> int:
        """Move expired LEASED jobs that already hit max_attempts directly to DEAD_LETTER."""
        now = self._clock.now()
        reaped_types: list[str] = []
        try:
            async with SqlAlchemyUnitOfWork(
                self._session_factory,
                actor_context=self._actor_context,
            ) as uow:
                expired_rows = (
                    await uow.session.scalars(
                        select(JobRecordModel)
                        .where(
                            JobRecordModel.status == "LEASED",
                            JobRecordModel.lease_expires_at <= now,
                            JobRecordModel.attempt_count >= JobRecordModel.max_attempts,
                        )
                        .order_by(JobRecordModel.lease_expires_at.asc())
                        .limit(self._batch_size)
                        .with_for_update(skip_locked=True)
                    )
                ).all()

                for row in expired_rows:
                    row.status = "DEAD_LETTER"
                    row.lease_token = None
                    row.leased_by = None
                    row.leased_at = None
                    row.lease_expires_at = None
                    row.last_error_code = "LEASE_EXPIRED_MAX_ATTEMPTS"
                    row.last_error_summary = "Job lease expired after reaching maximum attempts."
                    row.dead_lettered_at = now
                    row.updated_at = now
                    reaped_types.append(row.job_type)

                await uow.commit()
        except SQLAlchemyTimeoutError:
            if self._metrics is not None:
                self._metrics.record_db_pool_timeout()
            raise

        reaped = len(reaped_types)
        if reaped > 0:
            if self._metrics is not None:
                for job_type in reaped_types:
                    self._metrics.record_job_attempt(
                        job_type=job_type,
                        outcome="dead_letter",
                        duration_seconds=None,
                    )
            log_event(
                self._logger,
                logging.WARNING,
                "job.expired_leases_dead_lettered",
                stage="runner",
                worker_id=self._worker_id,
                batch_count=reaped,
                outcome="dead_letter",
                error_code="LEASE_EXPIRED_MAX_ATTEMPTS",
            )
        return reaped

    async def claim_batch(self, *, limit: int | None = None) -> list[JobContext]:
        """Atomically claim due PENDING or expired-lease jobs and commit before handler I/O."""
        effective_limit = self._batch_size if limit is None else limit
        if effective_limit < 1:
            raise ValueError("limit must be at least 1.")

        await self.reap_expired_exhausted_leases()

        now = self._clock.now()
        lease_expires_at = now + timedelta(seconds=self._lease_seconds)
        claimed: list[JobContext] = []

        try:
            async with SqlAlchemyUnitOfWork(
                self._session_factory,
                actor_context=self._actor_context,
            ) as uow:
                rows = (
                    await uow.session.scalars(
                        select(JobRecordModel)
                        .where(
                            or_(
                                and_(
                                    JobRecordModel.status == "PENDING",
                                    JobRecordModel.available_at <= now,
                                    JobRecordModel.attempt_count < JobRecordModel.max_attempts,
                                ),
                                and_(
                                    JobRecordModel.status == "LEASED",
                                    JobRecordModel.lease_expires_at <= now,
                                    JobRecordModel.attempt_count < JobRecordModel.max_attempts,
                                ),
                            )
                        )
                        .order_by(
                            JobRecordModel.available_at.asc(),
                            JobRecordModel.created_at.asc(),
                        )
                        .limit(effective_limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()

                for row in rows:
                    # Fresh lease token fences out any previous worker whose lease expired.
                    lease_token = uuid4()
                    row.status = "LEASED"
                    row.attempt_count += 1
                    row.lease_token = lease_token
                    row.leased_by = self._worker_id
                    row.leased_at = now
                    row.lease_expires_at = lease_expires_at
                    row.updated_at = now
                    claimed.append(
                        JobContext(
                            job_id=row.id,
                            job_type=row.job_type,
                            dedup_key=row.dedup_key,
                            payload=dict(row.payload_json),
                            attempt_count=row.attempt_count,
                            max_attempts=row.max_attempts,
                            lease_token=lease_token,
                            lease_expires_at=lease_expires_at,
                            source_outbox_id=row.source_outbox_id,
                            request_id=row.request_id,
                            correlation_id=row.correlation_id,
                            operation_id=row.operation_id,
                        )
                    )

                await uow.commit()
        except SQLAlchemyTimeoutError:
            if self._metrics is not None:
                self._metrics.record_db_pool_timeout()
            raise

        self.last_poll_at = now
        self.last_heartbeat_at = now
        if self._metrics is not None:
            self._metrics.record_stage_successful_poll(stage="runner", timestamp=now)
        return claimed

    async def renew_lease(
        self,
        *,
        job_id: UUID,
        lease_token: UUID,
        lease_seconds: int | float | None = None,
    ) -> bool:
        """Extend an active lease only if the caller still owns the current lease_token."""
        extension = self._lease_seconds if lease_seconds is None else float(lease_seconds)
        if extension <= 0:
            raise ValueError("lease_seconds must be positive.")
        now = self._clock.now()
        new_expiry = now + timedelta(seconds=extension)

        async with SqlAlchemyUnitOfWork(
            self._session_factory,
            actor_context=self._actor_context,
        ) as uow:
            updated_id = (
                await uow.session.execute(
                    update(JobRecordModel)
                    .where(
                        JobRecordModel.id == job_id,
                        JobRecordModel.status == "LEASED",
                        JobRecordModel.lease_token == lease_token,
                    )
                    .values(
                        lease_expires_at=new_expiry,
                        updated_at=now,
                    )
                    .returning(JobRecordModel.id)
                )
            ).scalar_one_or_none()
            await uow.commit()
        if updated_id is not None:
            self.last_heartbeat_at = now
            self.lease_renewals_succeeded += 1
            if self._metrics is not None:
                self._metrics.record_stage_heartbeat(stage="runner", timestamp=now)
            return True
        return False

    async def ack_succeeded(self, *, job_id: UUID, lease_token: UUID) -> bool:
        """Finalize a job as SUCCEEDED only when lease_token still matches the active lease."""
        now = self._clock.now()
        async with SqlAlchemyUnitOfWork(
            self._session_factory,
            actor_context=self._actor_context,
        ) as uow:
            updated_id = (
                await uow.session.execute(
                    update(JobRecordModel)
                    .where(
                        JobRecordModel.id == job_id,
                        JobRecordModel.status == "LEASED",
                        JobRecordModel.lease_token == lease_token,
                    )
                    .values(
                        status="SUCCEEDED",
                        lease_token=None,
                        leased_by=None,
                        leased_at=None,
                        lease_expires_at=None,
                        last_error_code=None,
                        last_error_summary=None,
                        completed_at=now,
                        updated_at=now,
                    )
                    .returning(JobRecordModel.id)
                )
            ).scalar_one_or_none()
            await uow.commit()

        if updated_id is None:
            log_event(
                self._logger,
                logging.WARNING,
                "job.stale_ack_rejected",
                stage="runner",
                worker_id=self._worker_id,
                job_id=str(job_id),
                outcome="lease_lost",
            )
            return False
        return True

    async def schedule_retry(
        self,
        *,
        job_id: UUID,
        lease_token: UUID,
        attempt_count: int,
        error_code: str,
        safe_summary: str,
    ) -> bool:
        """Return a leased job to PENDING with exponential backoff, fenced by lease_token."""
        now = self._clock.now()
        jitter = self._jitter_provider() if self._jitter_provider is not None else None
        delay = compute_retry_delay_seconds(
            attempt_count=attempt_count,
            base_seconds=self._backoff_base_seconds,
            max_seconds=self._backoff_max_seconds,
            jitter_fraction=jitter,
        )
        next_available = now + timedelta(seconds=delay)
        clean_code = sanitize_error_code(error_code, default="HANDLER_TRANSIENT_ERROR")
        clean_summary = sanitize_error_summary(safe_summary)

        async with SqlAlchemyUnitOfWork(
            self._session_factory,
            actor_context=self._actor_context,
        ) as uow:
            updated_id = (
                await uow.session.execute(
                    update(JobRecordModel)
                    .where(
                        JobRecordModel.id == job_id,
                        JobRecordModel.status == "LEASED",
                        JobRecordModel.lease_token == lease_token,
                    )
                    .values(
                        status="PENDING",
                        available_at=next_available,
                        lease_token=None,
                        leased_by=None,
                        leased_at=None,
                        lease_expires_at=None,
                        last_error_code=clean_code,
                        last_error_summary=clean_summary,
                        updated_at=now,
                    )
                    .returning(JobRecordModel.id)
                )
            ).scalar_one_or_none()
            await uow.commit()

        if updated_id is None:
            log_event(
                self._logger,
                logging.WARNING,
                "job.stale_retry_rejected",
                stage="runner",
                worker_id=self._worker_id,
                job_id=str(job_id),
                attempt=attempt_count,
                outcome="lease_lost",
            )
            return False
        return True

    async def move_to_dead_letter(
        self,
        *,
        job_id: UUID,
        lease_token: UUID,
        error_code: str,
        safe_summary: str,
    ) -> bool:
        """Quarantine a leased job to DEAD_LETTER, fenced by lease_token."""
        now = self._clock.now()
        clean_code = sanitize_error_code(error_code, default="HANDLER_PERMANENT_ERROR")
        clean_summary = sanitize_error_summary(safe_summary)

        async with SqlAlchemyUnitOfWork(
            self._session_factory,
            actor_context=self._actor_context,
        ) as uow:
            updated_id = (
                await uow.session.execute(
                    update(JobRecordModel)
                    .where(
                        JobRecordModel.id == job_id,
                        JobRecordModel.status == "LEASED",
                        JobRecordModel.lease_token == lease_token,
                    )
                    .values(
                        status="DEAD_LETTER",
                        lease_token=None,
                        leased_by=None,
                        leased_at=None,
                        lease_expires_at=None,
                        last_error_code=clean_code,
                        last_error_summary=clean_summary,
                        dead_lettered_at=now,
                        updated_at=now,
                    )
                    .returning(JobRecordModel.id)
                )
            ).scalar_one_or_none()
            await uow.commit()

        if updated_id is None:
            log_event(
                self._logger,
                logging.WARNING,
                "job.stale_dead_letter_rejected",
                stage="runner",
                worker_id=self._worker_id,
                job_id=str(job_id),
                outcome="lease_lost",
            )
            return False
        return True

    async def execute_claimed_job(self, ctx: JobContext) -> str:
        """Execute a claimed job outside any DB transaction and apply a fenced outcome update."""
        started = time.perf_counter()
        ctx_tokens = (
            bind_request_context(
                request_id=ctx.request_id,
                correlation_id=ctx.correlation_id,
            )
            if ctx.request_id is not None
            else None
        )
        try:
            # Skip invocation completely if the lease already expired before execution starts.
            remaining_lease_seconds = (ctx.lease_expires_at - self._clock.now()).total_seconds()
            if remaining_lease_seconds <= 0:
                self._log_completion(
                    ctx,
                    started=started,
                    level=logging.WARNING,
                    event="job.stale_claim_skipped",
                    outcome="lease_lost",
                )
                return "lease_lost"

            handler = self._registry.get(ctx.job_type)
            if handler is None:
                applied = await self.move_to_dead_letter(
                    job_id=ctx.job_id,
                    lease_token=ctx.lease_token,
                    error_code="UNKNOWN_HANDLER",
                    safe_summary="No handler registered for job type.",
                )
                outcome = "dead_letter" if applied else "lease_lost"
                self._log_completion(
                    ctx,
                    started=started,
                    level=logging.ERROR,
                    event="job.unknown_handler_dead_lettered",
                    outcome=outcome,
                    error_code="UNKNOWN_HANDLER",
                )
                return outcome

            effective_timeout = (
                self._handler_timeout_seconds
                if self._enable_heartbeat
                else min(self._handler_timeout_seconds, remaining_lease_seconds)
            )
            lease_lost_flag = False
            lease_lost_reason = "lease_lost"
            handler_cancelled = False
            handler_task: asyncio.Task[None] = asyncio.create_task(handler(ctx))

            def _cancel_handler_once() -> None:
                nonlocal handler_cancelled
                if not handler_cancelled and not handler_task.done():
                    handler_cancelled = True
                    handler_task.cancel()

            async def _heartbeat_loop() -> None:
                nonlocal lease_lost_flag, lease_lost_reason
                while not handler_task.done():
                    await asyncio.sleep(self._heartbeat_interval_seconds)
                    if handler_task.done():
                        break
                    try:
                        still_owned = await asyncio.wait_for(
                            self.renew_lease(job_id=ctx.job_id, lease_token=ctx.lease_token),
                            timeout=self._heartbeat_timeout_seconds,
                        )
                    except TimeoutError:
                        lease_lost_flag = True
                        lease_lost_reason = "heartbeat_timeout"
                        self.lease_loss_cancellations += 1
                        _cancel_handler_once()
                        break
                    except Exception:
                        lease_lost_flag = True
                        lease_lost_reason = "heartbeat_error"
                        self.lease_loss_cancellations += 1
                        _cancel_handler_once()
                        break
                    if not still_owned:
                        lease_lost_flag = True
                        lease_lost_reason = "lease_superseded"
                        self.lease_loss_cancellations += 1
                        _cancel_handler_once()
                        break

            hb_task: asyncio.Task[None] | None = (
                asyncio.create_task(_heartbeat_loop()) if self._enable_heartbeat else None
            )
            try:
                try:
                    async with asyncio.timeout(effective_timeout):
                        if hb_task is not None:
                            done, _pending = await asyncio.wait(
                                {handler_task, hb_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if hb_task in done and not handler_task.done():
                                if not hb_task.cancelled():
                                    _ = hb_task.exception()
                                if not lease_lost_flag:
                                    lease_lost_flag = True
                                    lease_lost_reason = "heartbeat_exited"
                                    self.lease_loss_cancellations += 1
                                _cancel_handler_once()
                        await handler_task
                finally:
                    # Cancel once and join both owned tasks before returning or mutating DB state.
                    if hb_task is not None and not hb_task.done():
                        hb_task.cancel()
                    _cancel_handler_once()
                    if hb_task is not None:
                        if not hb_task.done():
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await hb_task
                        elif not hb_task.cancelled():
                            _ = hb_task.exception()
                    if not handler_task.done():
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await handler_task
                    elif not handler_task.cancelled():
                        _ = handler_task.exception()
            except asyncio.CancelledError:
                current_task = asyncio.current_task()
                outer_cancelled = current_task is not None and current_task.cancelling() > 0
                if lease_lost_flag and not outer_cancelled:
                    self._log_completion(
                        ctx,
                        started=started,
                        level=logging.WARNING,
                        event="job.lease_lost_cancelled",
                        outcome="lease_lost",
                        error_code=sanitize_error_code(lease_lost_reason, default="LEASE_LOST"),
                    )
                    return "lease_lost"
                raise
            except PermanentJobError as exc:
                if lease_lost_flag:
                    self._log_completion(
                        ctx,
                        started=started,
                        level=logging.WARNING,
                        event="job.lease_lost_cancelled",
                        outcome="lease_lost",
                        error_code=sanitize_error_code(lease_lost_reason, default="LEASE_LOST"),
                    )
                    return "lease_lost"
                applied = await self.move_to_dead_letter(
                    job_id=ctx.job_id,
                    lease_token=ctx.lease_token,
                    error_code=exc.error_code,
                    safe_summary=exc.safe_summary,
                )
                outcome = "dead_letter" if applied else "lease_lost"
                self._log_completion(
                    ctx,
                    started=started,
                    level=logging.ERROR,
                    event="job.dead_lettered",
                    outcome=outcome,
                    error_code=sanitize_error_code(exc.error_code),
                    exception_type=type(exc).__name__,
                )
                return outcome
            except RetryableJobError as exc:
                if lease_lost_flag:
                    self._log_completion(
                        ctx,
                        started=started,
                        level=logging.WARNING,
                        event="job.lease_lost_cancelled",
                        outcome="lease_lost",
                        error_code=sanitize_error_code(lease_lost_reason, default="LEASE_LOST"),
                    )
                    return "lease_lost"
                return await self._handle_retryable_failure(
                    ctx,
                    started=started,
                    error_code=exc.error_code,
                    safe_summary=exc.safe_summary,
                    exception_type=type(exc).__name__,
                )
            except TimeoutError:
                if lease_lost_flag:
                    self._log_completion(
                        ctx,
                        started=started,
                        level=logging.WARNING,
                        event="job.lease_lost_cancelled",
                        outcome="lease_lost",
                        error_code=sanitize_error_code(lease_lost_reason, default="LEASE_LOST"),
                    )
                    return "lease_lost"
                return await self._handle_retryable_failure(
                    ctx,
                    started=started,
                    error_code="HANDLER_TIMEOUT",
                    safe_summary="Job handler exceeded execution timeout.",
                    exception_type="TimeoutError",
                )
            except Exception as exc:
                if lease_lost_flag:
                    self._log_completion(
                        ctx,
                        started=started,
                        level=logging.WARNING,
                        event="job.lease_lost_cancelled",
                        outcome="lease_lost",
                        error_code=sanitize_error_code(lease_lost_reason, default="LEASE_LOST"),
                    )
                    return "lease_lost"
                # Never persist raw exception messages that may contain credentials or PII.
                return await self._handle_retryable_failure(
                    ctx,
                    started=started,
                    error_code="HANDLER_UNEXPECTED_ERROR",
                    safe_summary=f"Handler raised {type(exc).__name__}.",
                    exception_type=type(exc).__name__,
                )

            if lease_lost_flag:
                self._log_completion(
                    ctx,
                    started=started,
                    level=logging.WARNING,
                    event="job.lease_lost_cancelled",
                    outcome="lease_lost",
                    error_code=sanitize_error_code(lease_lost_reason, default="LEASE_LOST"),
                )
                return "lease_lost"

            applied = await self.ack_succeeded(job_id=ctx.job_id, lease_token=ctx.lease_token)
            outcome = "succeeded" if applied else "lease_lost"
            self._log_completion(
                ctx,
                started=started,
                level=logging.INFO if applied else logging.WARNING,
                event="job.succeeded" if applied else "job.stale_ack_rejected",
                outcome=outcome,
            )
            return outcome
        finally:
            if ctx_tokens is not None:
                reset_request_context(ctx_tokens)

    async def _handle_retryable_failure(
        self,
        ctx: JobContext,
        *,
        started: float,
        error_code: str,
        safe_summary: str,
        exception_type: str,
    ) -> str:
        clean_code = sanitize_error_code(error_code, default="HANDLER_TRANSIENT_ERROR")
        if ctx.attempt_count >= ctx.max_attempts:
            applied = await self.move_to_dead_letter(
                job_id=ctx.job_id,
                lease_token=ctx.lease_token,
                error_code=clean_code,
                safe_summary=safe_summary,
            )
            outcome = "dead_letter" if applied else "lease_lost"
            self._log_completion(
                ctx,
                started=started,
                level=logging.ERROR,
                event="job.dead_lettered",
                outcome=outcome,
                error_code=clean_code,
                exception_type=exception_type,
            )
            return outcome

        applied = await self.schedule_retry(
            job_id=ctx.job_id,
            lease_token=ctx.lease_token,
            attempt_count=ctx.attempt_count,
            error_code=clean_code,
            safe_summary=safe_summary,
        )
        outcome = "retry" if applied else "lease_lost"
        self._log_completion(
            ctx,
            started=started,
            level=logging.WARNING,
            event="job.retry_scheduled",
            outcome=outcome,
            error_code=clean_code,
            exception_type=exception_type,
        )
        return outcome

    def _log_completion(
        self,
        ctx: JobContext,
        *,
        started: float,
        level: int,
        event: str,
        outcome: str,
        error_code: str | None = None,
        exception_type: str | None = None,
    ) -> None:
        duration_seconds = max(0.0, time.perf_counter() - started)
        duration_ms = round(duration_seconds * 1000.0, 2)
        if self._metrics is not None:
            self._metrics.record_job_attempt(
                job_type=ctx.job_type,
                outcome=outcome,
                duration_seconds=duration_seconds,
            )
        log_event(
            self._logger,
            level,
            event,
            stage="runner",
            worker_id=self._worker_id,
            job_id=str(ctx.job_id),
            job_type=ctx.job_type,
            operation_id=ctx.operation_id,
            attempt=ctx.attempt_count,
            duration_ms=duration_ms,
            outcome=outcome,
            error_code=error_code,
            exception_type=exception_type,
        )

    async def run_batch(
        self,
        *,
        max_slots: int | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> list[str]:
        """Claim and execute up to max_slots jobs one slot at a time, honoring stop_event."""
        slots = self._batch_size if max_slots is None else max_slots
        if slots < 1:
            raise ValueError("max_slots must be at least 1.")
        outcomes: list[str] = []
        for _ in range(slots):
            if stop_event is not None and stop_event.is_set():
                break
            # Claim only when an execution slot is free so later jobs do not age out in memory.
            claimed = await self.claim_batch(limit=1)
            if not claimed:
                break
            outcomes.append(await self.execute_claimed_job(claimed[0]))
        if self._metrics is not None and not (stop_event is not None and stop_event.is_set()):
            await collect_job_queue_snapshot(
                self._session_factory,
                clock=self._clock,
                metrics=self._metrics,
            )
        return outcomes


__all__ = [
    "AggregateCancellationResult",
    "ClaimedSchedule",
    "DeadLetterJobSummary",
    "JobHandlerRegistry",
    "JobRunner",
    "OutboxDispatcher",
    "OutboxWriter",
    "PeriodicJobScheduler",
    "WorkerOperatorPolicyAuthorizer",
    "build_lifecycle_dedup_key",
    "build_notification_dedup_key",
    "collect_job_queue_snapshot",
    "collect_outbox_queue_snapshot",
    "collect_trip_lifecycle_snapshot",
    "collect_worker_standing_snapshots",
    "compute_retry_delay_seconds",
    "discard_dead_letter_job",
    "enqueue_job_in_session",
    "format_utc_iso_canonical",
    "is_future_milestone",
    "list_dead_letter_jobs",
    "replay_dead_letter_job",
    "sanitize_error_code",
    "sanitize_error_summary",
    "schedule_generation_matches",
]
