from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import ActorType


@dataclass(frozen=True, slots=True)
class ReadinessStatus:
    """Safe dependency readiness outcome returned by a ReadinessChecker."""

    ready: bool
    code: str
    detail: str


class ReadinessChecker(Protocol):
    """Port evaluated by GET /health/ready to verify runtime dependencies."""

    async def check(self) -> ReadinessStatus: ...


class UnwiredReadinessChecker:
    """Default FND-03A readiness boundary before database/schema wiring in FND-03B."""

    async def check(self) -> ReadinessStatus:
        return ReadinessStatus(
            ready=False,
            code="READINESS_UNWIRED",
            detail="Database and schema readiness checks are not wired in this build.",
        )


class UnitOfWork(Protocol):
    """Explicit transaction boundary owned by application use cases."""

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


@dataclass(frozen=True, slots=True)
class IdempotencyFingerprint:
    """Immutable command identity and RFC 8785 SHA-256 payload/envelope digests."""

    command_type: str
    schema_version: str
    rule_set_version: str | None
    payload_hash: str
    fingerprint_hash: str


@dataclass(frozen=True, slots=True)
class IdempotencyExecutionResult:
    """Outcome of executing or replaying an idempotent command."""

    operation_id: str
    actor_id: str
    status_code: int
    response_payload: dict[str, Any]
    replayed: bool
    fingerprint: IdempotencyFingerprint


@dataclass(frozen=True, slots=True)
class AuditEventInput:
    """Pure application input for an append-only transactional audit event."""

    actor_id: str
    actor_type: ActorType
    action: str
    target_type: str
    target_id: str
    before_version: int | None = None
    after_version: int | None = None
    on_behalf_of_actor_id: str | None = None
    request_id: str | None = None
    correlation_id: str | None = None
    operation_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OutboxMessageInput:
    """Pure durable domain intent written to the outbox within the domain transaction."""

    event_type: str
    dedup_key: str
    aggregate_type: str
    aggregate_id: str
    payload: Mapping[str, Any]
    available_at: datetime | None = None
    request_id: str | None = None
    correlation_id: str | None = None
    operation_id: str | None = None


@dataclass(frozen=True, slots=True)
class JobContext:
    """Immutable execution context passed to an asynchronous background job handler."""

    job_id: UUID
    job_type: str
    dedup_key: str
    payload: Mapping[str, Any]
    attempt_count: int
    max_attempts: int
    lease_token: UUID
    lease_expires_at: datetime
    source_outbox_id: UUID | None = None
    request_id: str | None = None
    correlation_id: str | None = None
    operation_id: str | None = None


class JobHandler(Protocol):
    """Async background job handler invoked outside database claim transactions."""

    async def __call__(self, context: JobContext, /) -> None: ...


class RetryableJobError(Exception):
    """Classified transient job failure that should be retried with backoff until max attempts."""

    def __init__(self, *, error_code: str = "HANDLER_TRANSIENT_ERROR", safe_summary: str) -> None:
        super().__init__(safe_summary)
        self.error_code = error_code
        self.safe_summary = safe_summary


class PermanentJobError(Exception):
    """Classified non-retryable job failure that should move directly to DEAD_LETTER."""

    def __init__(self, *, error_code: str = "HANDLER_PERMANENT_ERROR", safe_summary: str) -> None:
        super().__init__(safe_summary)
        self.error_code = error_code
        self.safe_summary = safe_summary


class LeaseLostError(RuntimeError):
    """Raised when a worker attempts to finalize a job with an expired or superseded lease."""


@dataclass(frozen=True, slots=True)
class ProtectedConfirmationRef:
    """Non-plaintext display mask and protected storage token for booking confirmation refs."""

    redacted: str
    encrypted_or_redacted: str


def redact_confirmation_ref(raw_ref: str) -> str:
    """Derive a deterministic non-sensitive display mask from a booking confirmation ref."""
    cleaned = raw_ref.strip()
    if len(cleaned) >= 6:
        return f"***{cleaned[-4:]}"
    return "***"


class BookingRefProtector(Protocol):
    """Port protecting raw booking confirmation references before database persistence."""

    def protect(
        self,
        raw_ref: str,
        *,
        owner_account_id: UUID,
        trip_id: UUID,
        booking_id: UUID,
    ) -> ProtectedConfirmationRef: ...


class RedactingBookingRefProtector:
    """Fail-closed default protector storing strictly redacted references (zero plaintext)."""

    def protect(
        self,
        raw_ref: str,
        *,
        owner_account_id: UUID,
        trip_id: UUID,
        booking_id: UUID,
    ) -> ProtectedConfirmationRef:
        _ = (owner_account_id, trip_id, booking_id)
        masked = redact_confirmation_ref(raw_ref)
        return ProtectedConfirmationRef(
            redacted=masked,
            encrypted_or_redacted=f"redacted:{masked}",
        )
