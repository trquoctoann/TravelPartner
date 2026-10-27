from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import (
    AuthorizationRequest,
    Authorizer,
    Principal,
    require_authorized,
)
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import (
    JobContext,
    JobHandler,
    OutboxMessageInput,
    PermanentJobError,
    RetryableJobError,
)
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.idempotency import validate_persisted_response_payload
from travel_partner.platform.metrics import WorkerMetrics
from travel_partner.platform.models import JobRecordModel, OutboxMessageModel
from travel_partner.platform.observability import (
    bind_request_context,
    log_event,
    reset_request_context,
)
from travel_partner.platform.uow import SqlAlchemyUnitOfWork

_MAX_ERROR_CODE_LENGTH = 64
_MAX_ERROR_SUMMARY_LENGTH = 256
_MAX_JITTER_FRACTION = 0.25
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


def _require_non_empty(value: str, *, field_name: str, max_length: int) -> str:
    if not value or value != value.strip() or len(value) > max_length:
        raise ValueError(f"{field_name} must be a non-empty canonical string (<= {max_length}).")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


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
                )
                .on_conflict_do_nothing(index_elements=[OutboxMessageModel.dedup_key])
                .returning(OutboxMessageModel)
            )
        ).scalar_one_or_none()
        await session.flush()
        return inserted


async def collect_outbox_queue_snapshot(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    metrics: WorkerMetrics,
) -> None:
    """Query bounded due PENDING outbox gauges; leaves gauges stale on DB failure."""
    now = clock.now()
    try:
        async with session_factory() as session:
            raw_rows = (
                await session.execute(
                    select(
                        OutboxMessageModel.event_type,
                        func.count(OutboxMessageModel.id),
                        func.min(OutboxMessageModel.available_at),
                    )
                    .where(
                        OutboxMessageModel.status == "PENDING",
                        OutboxMessageModel.available_at <= now,
                    )
                    .group_by(OutboxMessageModel.event_type)
                )
            ).all()
    except SQLAlchemyTimeoutError:
        metrics.record_db_pool_timeout()
        raise

    snapshot_rows = [(str(row[0]), int(row[1]), row[2]) for row in raw_rows]
    metrics.update_outbox_snapshot(snapshot_rows, now=now)
    metrics.record_stage_successful_poll(stage="dispatcher", timestamp=now)


async def collect_job_queue_snapshot(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    clock: Clock,
    metrics: WorkerMetrics,
) -> None:
    """Query bounded due PENDING job gauges (excluding future jobs); leaves gauges stale on fail."""
    now = clock.now()
    try:
        async with session_factory() as session:
            raw_rows = (
                await session.execute(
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
    except SQLAlchemyTimeoutError:
        metrics.record_db_pool_timeout()
        raise

    snapshot_rows = [(str(row[0]), int(row[1]), row[2]) for row in raw_rows]
    metrics.update_job_snapshot(snapshot_rows, now=now)
    metrics.record_stage_successful_poll(stage="runner", timestamp=now)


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
        self._metrics = metrics
        self._logger = (
            logger if logger is not None else logging.getLogger("travel_partner.worker.dispatcher")
        )
        self.last_poll_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None

    async def dispatch_batch(self) -> int:
        """Claim a batch of due PENDING outbox messages and create idempotent jobs atomically."""
        now = self._clock.now()
        dispatched_count = 0

        try:
            async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
                messages = (
                    await uow.session.scalars(
                        select(OutboxMessageModel)
                        .where(
                            OutboxMessageModel.status == "PENDING",
                            OutboxMessageModel.available_at <= now,
                        )
                        .order_by(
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
        if self._metrics is not None:
            await collect_outbox_queue_snapshot(
                self._session_factory,
                clock=self._clock,
                metrics=self._metrics,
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
        lease_seconds: int = 60,
        backoff_base_seconds: float = 2.0,
        backoff_max_seconds: float = 300.0,
        handler_timeout_seconds: float | None = None,
        jitter_provider: Callable[[], float] | None = None,
        metrics: WorkerMetrics | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1.")
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be at least 1.")
        if backoff_base_seconds <= 0 or backoff_max_seconds < backoff_base_seconds:
            raise ValueError("Backoff bounds must be positive with max >= base.")
        resolved_timeout = (
            max(0.5, lease_seconds * 0.8)
            if handler_timeout_seconds is None
            else handler_timeout_seconds
        )
        if resolved_timeout <= 0:
            raise ValueError("handler_timeout_seconds must be positive.")

        self._session_factory = session_factory
        self._registry = registry
        self._clock = clock
        self._worker_id = worker_id
        self._batch_size = batch_size
        self._lease_seconds = lease_seconds
        self._backoff_base_seconds = backoff_base_seconds
        self._backoff_max_seconds = backoff_max_seconds
        self._handler_timeout_seconds = resolved_timeout
        self._jitter_provider = jitter_provider
        self._metrics = metrics
        self._logger = (
            logger if logger is not None else logging.getLogger("travel_partner.worker.runner")
        )
        self.last_poll_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None

    async def reap_expired_exhausted_leases(self) -> int:
        """Move expired LEASED jobs that already hit max_attempts directly to DEAD_LETTER."""
        now = self._clock.now()
        reaped_types: list[str] = []
        try:
            async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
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
            async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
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
        lease_seconds: int | None = None,
    ) -> bool:
        """Extend an active lease only if the caller still owns the current lease_token."""
        extension = self._lease_seconds if lease_seconds is None else lease_seconds
        if extension < 1:
            raise ValueError("lease_seconds must be at least 1.")
        now = self._clock.now()
        new_expiry = now + timedelta(seconds=extension)

        async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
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
        return updated_id is not None

    async def ack_succeeded(self, *, job_id: UUID, lease_token: UUID) -> bool:
        """Finalize a job as SUCCEEDED only when lease_token still matches the active lease."""
        now = self._clock.now()
        async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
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

        async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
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

        async with SqlAlchemyUnitOfWork(self._session_factory) as uow:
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

            effective_timeout = min(self._handler_timeout_seconds, remaining_lease_seconds)
            try:
                async with asyncio.timeout(effective_timeout):
                    await handler(ctx)
            except PermanentJobError as exc:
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
                return await self._handle_retryable_failure(
                    ctx,
                    started=started,
                    error_code=exc.error_code,
                    safe_summary=exc.safe_summary,
                    exception_type=type(exc).__name__,
                )
            except TimeoutError:
                return await self._handle_retryable_failure(
                    ctx,
                    started=started,
                    error_code="HANDLER_TIMEOUT",
                    safe_summary="Job handler exceeded execution timeout.",
                    exception_type="TimeoutError",
                )
            except Exception as exc:
                # Never persist raw exception messages that may contain credentials or PII.
                return await self._handle_retryable_failure(
                    ctx,
                    started=started,
                    error_code="HANDLER_UNEXPECTED_ERROR",
                    safe_summary=f"Handler raised {type(exc).__name__}.",
                    exception_type=type(exc).__name__,
                )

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

    async def run_batch(self) -> list[str]:
        """Claim and execute up to batch_size jobs one slot at a time so leases never idle."""
        outcomes: list[str] = []
        for _ in range(self._batch_size):
            # Claim only when an execution slot is free so later jobs do not age out in memory.
            claimed = await self.claim_batch(limit=1)
            if not claimed:
                break
            outcomes.append(await self.execute_claimed_job(claimed[0]))
        if self._metrics is not None:
            await collect_job_queue_snapshot(
                self._session_factory,
                clock=self._clock,
                metrics=self._metrics,
            )
        return outcomes


async def replay_dead_letter_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    job_id: UUID,
    principal: Principal,
    authorizer: Authorizer,
    audit_writer: AuditWriter,
    clock: Clock,
    reason: str,
    request_id: str | None = None,
    correlation_id: str | None = None,
    reset_attempts: bool = True,
) -> JobRecordModel:
    """Authorize and atomically move a DEAD_LETTER job back to PENDING with an audit event."""
    clean_reason = _require_non_empty(reason, field_name="reason", max_length=256)
    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.job.replay",
            resource_type="job",
            resource_id=str(job_id),
        ),
    )

    now = clock.now()
    async with SqlAlchemyUnitOfWork(session_factory) as uow:
        job = (
            await uow.session.scalars(
                select(JobRecordModel).where(JobRecordModel.id == job_id).with_for_update()
            )
        ).one_or_none()
        if job is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested job was not found.",
            )
        if job.status != "DEAD_LETTER":
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Only dead-lettered jobs can be manually replayed.",
            )

        previous_attempts = job.attempt_count
        job.status = "PENDING"
        if reset_attempts:
            job.attempt_count = 0
        else:
            job.max_attempts = max(job.max_attempts, job.attempt_count + 1)
        job.available_at = now
        job.dead_lettered_at = None
        job.last_error_code = None
        job.last_error_summary = None
        job.updated_at = now

        await audit_writer.record(
            uow.session,
            build_audit_event_for_principal(
                principal,
                action="worker.job.dead_letter_replayed",
                target_type="job",
                target_id=str(job.id),
                before_version=previous_attempts,
                after_version=job.attempt_count,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=job.operation_id,
                metadata={
                    "reason": clean_reason,
                    "job_id": str(job.id),
                    "job_type": job.job_type,
                    "previous_status": "DEAD_LETTER",
                    "new_status": "PENDING",
                },
            ),
        )
        await uow.commit()
        return job
