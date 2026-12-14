"""Fail-closed operator authorization policy and audited DLQ operations (ADR-007 3.6-3.7)."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import (
    ActorType,
    AuthorizationDecision,
    AuthorizationRequest,
    Authorizer,
    DenyByDefaultAuthorizer,
    Principal,
    derive_system_actor_key,
    require_authorized,
)
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import AuditEventInput
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.models import JobRecordModel, JobScheduleModel
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

WORKER_OPERATOR_ISSUER = "urn:travel-partner:worker-operator"
WORKER_OPERATOR_ROLE = "worker_operator"
WORKER_OPERATOR_ACTIONS: frozenset[str] = frozenset(
    {
        "worker.job.list",
        "worker.job.replay",
        "worker.job.discard",
    }
)
WORKER_SCHEDULE_OPERATOR_ACTIONS: frozenset[str] = frozenset(
    {"worker.schedule.list", "worker.schedule.manage"}
)
_ALL_WORKER_OPERATOR_ACTIONS: frozenset[str] = (
    WORKER_OPERATOR_ACTIONS | WORKER_SCHEDULE_OPERATOR_ACTIONS
)
_CANONICAL_SCHEDULE_KEYS: frozenset[str] = frozenset(
    {
        "trip.lifecycle.catchup_sweep",
        "sync.changes.compact",
        "temporal.tzdb_upgrade_audit",
        "retention.purge_expired_operational_records",
    }
)

_OPERATOR_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{1,63}$")
_MAX_REASON_LENGTH = 256
_MAX_DLQ_LIST_LIMIT = 200
_SENSITIVE_TEXT_RE = re.compile(
    r"(?i)(?:bearer\s+\S+|postgresql(?:\+psycopg)?://\S+|x-amz-signature=|x-amz-credential=|"
    r"[?&](?:token|sig|signature|password)=|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.)"
)


def _validate_operator_reason(reason: str) -> str:
    if not isinstance(reason, str) or not reason or reason != reason.strip():
        raise ValueError("reason must be a non-empty canonical string without outer spaces.")
    if len(reason) > _MAX_REASON_LENGTH:
        raise ValueError(f"reason must not exceed {_MAX_REASON_LENGTH} characters.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in reason):
        raise ValueError("reason must not contain control characters.")
    if _SENSITIVE_TEXT_RE.search(reason) is not None:
        raise ValueError("reason must not contain credentials, tokens, or signed URLs.")
    return reason


def _sanitize_summary_for_display(summary: str | None) -> str | None:
    if summary is None:
        return None
    collapsed = " ".join(summary.split())
    if not collapsed or _SENSITIVE_TEXT_RE.search(collapsed) is not None:
        return "Job execution failed."
    if len(collapsed) > _MAX_REASON_LENGTH:
        return collapsed[: _MAX_REASON_LENGTH - 3] + "..."
    return collapsed


def _validate_operator_id(operator_id: str) -> str:
    if not isinstance(operator_id, str) or not _OPERATOR_ID_RE.fullmatch(operator_id):
        raise ValueError("Operator identity must match '^[a-z0-9][a-z0-9._:-]{1,63}$'.")
    return operator_id


def build_trusted_operator_principal(
    operator_id: str,
    *,
    actions: Collection[str] = _ALL_WORKER_OPERATOR_ACTIONS,
) -> Principal:
    """Build a dedicated non-customer operator Principal for WorkerOperatorPolicyAuthorizer."""
    clean_id = _validate_operator_id(operator_id)
    normalized_actions = frozenset(act for act in actions if act in _ALL_WORKER_OPERATOR_ACTIONS)
    return Principal(
        issuer=WORKER_OPERATOR_ISSUER,
        subject=clean_id,
        scopes=normalized_actions,
        internal_account_id=None,
        token_role=WORKER_OPERATOR_ROLE,
    )


def resolve_cli_operator_principal(
    *,
    configured_operator_identity: str | None,
    requested_operator_id: str | None = None,
) -> Principal:
    """Resolve trusted CLI operator strictly from server/env config (never arbitrary CLI flags)."""
    if configured_operator_identity is None or not configured_operator_identity.strip():
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail=(
                "Worker operator identity is not configured in the trusted runtime environment."
            ),
        )
    try:
        trusted_id = _validate_operator_id(configured_operator_identity.strip())
    except ValueError as exc:
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail="Configured worker operator identity is invalid.",
        ) from exc

    if requested_operator_id is not None and requested_operator_id.strip() != trusted_id:
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail="Requested operator identity does not match the trusted operator context.",
        )
    return build_trusted_operator_principal(trusted_id)


class WorkerOperatorPolicyAuthorizer(DenyByDefaultAuthorizer):
    """Separate fail-closed policy authorizing ONLY configured worker operators for DLQ ops."""

    def __init__(self, *, allowed_operators: Collection[str]) -> None:
        validated: set[str] = set()
        for entry in allowed_operators:
            validated.add(_validate_operator_id(entry))
        self._allowed_operators: frozenset[str] = frozenset(validated)

    @property
    def allowed_operators(self) -> frozenset[str]:
        return self._allowed_operators

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        if not self._allowed_operators:
            return AuthorizationDecision(
                allowed=False,
                reason="No worker operators are configured in the operator allowlist.",
            )
        valid_job_action = (
            request.resource_type == "job" and request.action in WORKER_OPERATOR_ACTIONS
        )
        valid_schedule_action = (
            request.resource_type == "schedule"
            and request.action in WORKER_SCHEDULE_OPERATOR_ACTIONS
        )
        if not (valid_job_action or valid_schedule_action):
            return AuthorizationDecision(
                allowed=False,
                reason="Action is outside the worker operator policy boundary.",
            )
        principal = request.principal
        if (
            principal.issuer != WORKER_OPERATOR_ISSUER
            or principal.token_role != WORKER_OPERATOR_ROLE
            or principal.internal_account_id is not None
        ):
            return AuthorizationDecision(
                allowed=False,
                reason="Ordinary application principals cannot perform worker operator actions.",
            )
        if principal.subject not in self._allowed_operators:
            return AuthorizationDecision(
                allowed=False,
                reason="Operator identity is not authorized in TP_WORKER_OPERATOR_ALLOWLIST.",
            )
        if request.action not in principal.scopes:
            return AuthorizationDecision(
                allowed=False,
                reason="Operator principal lacks required action scope.",
            )
        return AuthorizationDecision(
            allowed=True,
            reason=f"Authorized worker operator {principal.subject!r} for {request.action}.",
        )


def _build_dlq_audit_event(
    principal: Principal,
    *,
    action: str,
    job: JobRecordModel,
    before_version: int,
    after_version: int,
    previous_status: str,
    new_status: str,
    clean_reason: str,
    request_id: str | None,
    correlation_id: str | None,
) -> AuditEventInput:
    metadata: dict[str, Any] = {
        "reason": clean_reason,
        "job_id": str(job.id),
        "job_type": job.job_type,
        "previous_status": previous_status,
        "new_status": new_status,
        "source": "worker_dlq_cli",
    }
    if (
        principal.issuer == WORKER_OPERATOR_ISSUER
        and principal.token_role == WORKER_OPERATOR_ROLE
        and principal.internal_account_id is None
    ):
        return AuditEventInput(
            actor_id=derive_system_actor_key(f"operator:{principal.subject}"),
            actor_type=ActorType.SYSTEM,
            action=action,
            target_type="job",
            target_id=str(job.id),
            before_version=before_version,
            after_version=after_version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=job.operation_id,
            metadata=metadata,
        )
    return build_audit_event_for_principal(
        principal,
        action=action,
        target_type="job",
        target_id=str(job.id),
        before_version=before_version,
        after_version=after_version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=job.operation_id,
        metadata=metadata,
    )


@dataclass(frozen=True, slots=True)
class DeadLetterJobSummary:
    """Sanitized DLQ job metadata safe for CLI inspection (never includes payload_json)."""

    job_id: UUID
    job_type: str
    dedup_key: str
    status: str
    attempt_count: int
    max_attempts: int
    last_error_code: str | None
    last_error_summary: str | None
    created_at: datetime
    dead_lettered_at: datetime | None
    updated_at: datetime

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "job_id": str(self.job_id),
            "job_type": self.job_type,
            "dedup_key": self.dedup_key,
            "status": self.status,
            "attempt_count": self.attempt_count,
            "max_attempts": self.max_attempts,
            "last_error_code": self.last_error_code,
            "last_error_summary": self.last_error_summary,
            "created_at": self.created_at.isoformat(),
            "dead_lettered_at": (
                self.dead_lettered_at.isoformat() if self.dead_lettered_at is not None else None
            ),
            "updated_at": self.updated_at.isoformat(),
        }


async def list_dead_letter_jobs(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    principal: Principal,
    authorizer: Authorizer,
    limit: int = 50,
    job_type: str | None = None,
) -> tuple[DeadLetterJobSummary, ...]:
    """Authorize and list bounded, sanitized DEAD_LETTER job metadata (never raw payload_json)."""
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not (1 <= limit <= _MAX_DLQ_LIST_LIMIT)
    ):
        raise ValueError(f"limit must be an integer within 1..{_MAX_DLQ_LIST_LIMIT}.")
    clean_job_type: str | None = None
    if job_type is not None:
        stripped = job_type.strip()
        if not stripped or len(stripped) > 128:
            raise ValueError("job_type filter must be a non-empty string (<= 128 chars).")
        clean_job_type = stripped

    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.job.list",
            resource_type="job",
            resource_id="*",
        ),
    )

    async with SqlAlchemyUnitOfWork(
        session_factory,
        actor_context=DbActorContext.system("worker_dlq"),
    ) as uow:
        stmt = select(JobRecordModel).where(JobRecordModel.status == "DEAD_LETTER")
        if clean_job_type is not None:
            stmt = stmt.where(JobRecordModel.job_type == clean_job_type)
        rows = (
            await uow.session.scalars(
                stmt.order_by(
                    JobRecordModel.dead_lettered_at.desc(),
                    JobRecordModel.id.asc(),
                ).limit(limit)
            )
        ).all()
        return tuple(
            DeadLetterJobSummary(
                job_id=row.id,
                job_type=row.job_type,
                dedup_key=row.dedup_key,
                status=row.status,
                attempt_count=row.attempt_count,
                max_attempts=row.max_attempts,
                last_error_code=row.last_error_code,
                last_error_summary=_sanitize_summary_for_display(row.last_error_summary),
                created_at=row.created_at,
                dead_lettered_at=row.dead_lettered_at,
                updated_at=row.updated_at,
            )
            for row in rows
        )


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
    clean_reason = _validate_operator_reason(reason)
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
    async with SqlAlchemyUnitOfWork(
        session_factory,
        actor_context=DbActorContext.system("worker_dlq"),
    ) as uow:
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
        job.cancelled_at = None
        job.resolved_at = None
        job.last_error_code = None
        job.last_error_summary = None
        job.updated_at = now

        await audit_writer.record(
            uow.session,
            _build_dlq_audit_event(
                principal,
                action="worker.job.dead_letter_replayed",
                job=job,
                before_version=previous_attempts,
                after_version=job.attempt_count,
                previous_status="DEAD_LETTER",
                new_status="PENDING",
                clean_reason=clean_reason,
                request_id=request_id,
                correlation_id=correlation_id,
            ),
        )
        await uow.commit()
        return job


async def discard_dead_letter_job(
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
) -> JobRecordModel:
    """Authorize and atomically retire a DEAD_LETTER job to terminal DISCARDED with audit."""
    clean_reason = _validate_operator_reason(reason)
    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.job.discard",
            resource_type="job",
            resource_id=str(job_id),
        ),
    )

    now = clock.now()
    async with SqlAlchemyUnitOfWork(
        session_factory,
        actor_context=DbActorContext.system("worker_dlq"),
    ) as uow:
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
                detail="Only dead-lettered jobs can be discarded.",
            )

        attempts = job.attempt_count
        job.status = "DISCARDED"
        job.lease_token = None
        job.leased_by = None
        job.leased_at = None
        job.lease_expires_at = None
        job.completed_at = None
        job.cancelled_at = None
        # Retain original dead_lettered_at and record operator resolution timestamp.
        if job.dead_lettered_at is None:
            job.dead_lettered_at = now
        job.resolved_at = now
        job.updated_at = now

        await audit_writer.record(
            uow.session,
            _build_dlq_audit_event(
                principal,
                action="worker.job.dead_letter_discarded",
                job=job,
                before_version=attempts,
                after_version=attempts,
                previous_status="DEAD_LETTER",
                new_status="DISCARDED",
                clean_reason=clean_reason,
                request_id=request_id,
                correlation_id=correlation_id,
            ),
        )
        await uow.commit()
        return job


@dataclass(frozen=True, slots=True)
class JobScheduleSummary:
    """Sanitized recurring job schedule metadata safe for operator CLI inspection."""

    schedule_key: str
    job_type: str
    interval_seconds: int
    enabled: bool
    next_run_at: datetime
    last_run_at: datetime | None
    lease_active: bool
    updated_at: datetime

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "schedule_key": self.schedule_key,
            "job_type": self.job_type,
            "interval_seconds": self.interval_seconds,
            "enabled": self.enabled,
            "next_run_at": self.next_run_at.isoformat(),
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at is not None else None,
            "lease_active": self.lease_active,
            "updated_at": self.updated_at.isoformat(),
        }


async def list_job_schedules(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    principal: Principal,
    authorizer: Authorizer,
    clock: Clock,
) -> tuple[JobScheduleSummary, ...]:
    """Authorize and list canonical recurring worker schedules without raw payloads."""
    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.schedule.list",
            resource_type="schedule",
            resource_id="*",
        ),
    )
    now = clock.now()
    async with SqlAlchemyUnitOfWork(
        session_factory,
        actor_context=DbActorContext.system("worker_schedule_cli"),
    ) as uow:
        rows = (
            await uow.session.scalars(
                select(JobScheduleModel).order_by(JobScheduleModel.schedule_key.asc())
            )
        ).all()
        return tuple(
            JobScheduleSummary(
                schedule_key=row.schedule_key,
                job_type=row.job_type,
                interval_seconds=row.interval_seconds,
                enabled=row.enabled,
                next_run_at=row.next_run_at,
                last_run_at=row.last_run_at,
                lease_active=(row.lease_expires_at is not None and row.lease_expires_at > now),
                updated_at=row.updated_at,
            )
            for row in rows
        )


async def set_job_schedule_enabled(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    schedule_key: str,
    enabled: bool,
    principal: Principal,
    authorizer: Authorizer,
    audit_writer: AuditWriter,
    clock: Clock,
    reason: str,
    request_id: str | None = None,
    correlation_id: str | None = None,
) -> JobScheduleSummary:
    """Atomically enable or pause a canonical recurring schedule with an immutable audit event.

    Preserves `next_run_at`, `last_run_at`, and any active lease state cleanly.
    """
    clean_key = schedule_key.strip()
    if clean_key not in _CANONICAL_SCHEDULE_KEYS:
        raise ValueError(f"Unknown canonical worker schedule key: {schedule_key!r}.")
    clean_reason = _validate_operator_reason(reason)
    await require_authorized(
        authorizer,
        AuthorizationRequest(
            principal=principal,
            action="worker.schedule.manage",
            resource_type="schedule",
            resource_id=clean_key,
        ),
    )

    now = clock.now()
    async with SqlAlchemyUnitOfWork(
        session_factory,
        actor_context=DbActorContext.system("worker_schedule_cli"),
    ) as uow:
        row = (
            await uow.session.scalars(
                select(JobScheduleModel)
                .where(JobScheduleModel.schedule_key == clean_key)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested worker schedule was not found.",
            )
        previous_enabled = row.enabled
        row.enabled = bool(enabled)
        row.updated_at = now

        action = "worker.schedule.enabled" if enabled else "worker.schedule.paused"
        metadata: dict[str, Any] = {
            "reason": clean_reason,
            "schedule_key": clean_key,
            "job_type": row.job_type,
            "previous_status": "ENABLED" if previous_enabled else "PAUSED",
            "new_status": "ENABLED" if enabled else "PAUSED",
            "outcome": "enabled" if enabled else "paused",
            "source": "worker_schedule_cli",
        }
        if (
            principal.issuer == WORKER_OPERATOR_ISSUER
            and principal.token_role == WORKER_OPERATOR_ROLE
            and principal.internal_account_id is None
        ):
            audit_event = AuditEventInput(
                actor_id=derive_system_actor_key(f"operator:{principal.subject}"),
                actor_type=ActorType.SYSTEM,
                action=action,
                target_type="job_schedule",
                target_id=clean_key,
                request_id=request_id,
                correlation_id=correlation_id,
                metadata=metadata,
            )
        else:
            audit_event = build_audit_event_for_principal(
                principal,
                action=action,
                target_type="job_schedule",
                target_id=clean_key,
                request_id=request_id,
                correlation_id=correlation_id,
                metadata=metadata,
            )
        await audit_writer.record(uow.session, audit_event)
        await uow.commit()
        return JobScheduleSummary(
            schedule_key=row.schedule_key,
            job_type=row.job_type,
            interval_seconds=row.interval_seconds,
            enabled=row.enabled,
            next_run_at=row.next_run_at,
            last_run_at=row.last_run_at,
            lease_active=(row.lease_expires_at is not None and row.lease_expires_at > now),
            updated_at=row.updated_at,
        )
