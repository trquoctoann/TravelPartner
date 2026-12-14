from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base with deterministic PostgreSQL constraint naming."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class IdempotencyRecordModel(Base):
    """Deduplication ledger scoped canonically by UNIQUE(actor_id, operation_id)."""

    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "actor_id",
            "operation_id",
            name="uq_idempotency_records_actor_id_operation_id",
        ),
        CheckConstraint("status IN ('IN_PROGRESS', 'COMPLETED')", name="status_valid"),
        CheckConstraint(
            "(status = 'IN_PROGRESS' AND lock_token IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND completed_at IS NULL) OR "
            "(status = 'COMPLETED' AND lock_token IS NULL AND lease_expires_at IS NULL "
            "AND response_status_code IS NOT NULL AND response_payload IS NOT NULL "
            "AND completed_at IS NOT NULL)",
            name="state_invariants",
        ),
        CheckConstraint(
            "expires_at >= created_at + INTERVAL '180 days'",
            name="min_retention_180d",
        ),
        Index("ix_idempotency_records_expires_at", "expires_at"),
        Index(
            "ix_idempotency_records_in_progress_lease",
            "lease_expires_at",
            postgresql_where=sa.text("status = 'IN_PROGRESS'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    operation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    command_type: Mapped[str] = mapped_column(String(128), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_set_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    fingerprint_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    device_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    lock_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    response_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    response_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AuditEventModel(Base):
    """Append-only transactional audit trail storing allowlisted, redacted metadata."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint("actor_type IN ('account', 'external', 'system')", name="actor_type_valid"),
        Index("ix_audit_events_target", "target_type", "target_id", "occurred_at"),
        Index("ix_audit_events_actor", "actor_id", "occurred_at"),
        Index("ix_audit_events_operation_id", "operation_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    on_behalf_of_actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    before_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    operation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    )


class OutboxMessageModel(Base):
    """Durable domain intent committed atomically with domain state before job dispatch."""

    __tablename__ = "outbox_messages"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_outbox_messages_dedup_key"),
        CheckConstraint(
            "status IN ('PENDING', 'DISPATCHED', 'CANCELLED')",
            name="status_valid",
        ),
        CheckConstraint(
            "(status = 'PENDING' AND dispatched_at IS NULL AND cancelled_at IS NULL) OR "
            "(status = 'DISPATCHED' AND dispatched_at IS NOT NULL AND cancelled_at IS NULL) OR "
            "(status = 'CANCELLED' AND dispatched_at IS NULL AND cancelled_at IS NOT NULL)",
            name="state_invariants",
        ),
        Index(
            "ix_outbox_messages_pending_available",
            "available_at",
            "created_at",
            postgresql_where=sa.text("status = 'PENDING'"),
        ),
        Index(
            "ix_outbox_messages_aggregate",
            "aggregate_type",
            "aggregate_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    operation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JobRecordModel(Base):
    """Executable background job with PostgreSQL lease fencing, backoff, and DLQ states."""

    __tablename__ = "job_records"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_job_records_dedup_key"),
        CheckConstraint(
            "status IN ('PENDING', 'LEASED', 'SUCCEEDED', 'DEAD_LETTER', 'CANCELLED', 'DISCARDED')",
            name="status_valid",
        ),
        CheckConstraint("attempt_count >= 0 AND max_attempts >= 1", name="attempts_valid"),
        CheckConstraint(
            "(status = 'LEASED' AND lease_token IS NOT NULL AND leased_by IS NOT NULL "
            "AND leased_at IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NULL "
            "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
            "(status = 'PENDING' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NULL "
            "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
            "(status = 'SUCCEEDED' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NOT NULL AND dead_lettered_at IS NULL "
            "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
            "(status = 'DEAD_LETTER' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NOT NULL "
            "AND cancelled_at IS NULL AND resolved_at IS NULL) OR "
            "(status = 'CANCELLED' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NULL "
            "AND cancelled_at IS NOT NULL AND resolved_at IS NULL) OR "
            "(status = 'DISCARDED' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NOT NULL "
            "AND cancelled_at IS NULL AND resolved_at IS NOT NULL)",
            name="state_invariants",
        ),
        Index(
            "ix_job_records_claimable_pending",
            "available_at",
            "created_at",
            postgresql_where=sa.text("status = 'PENDING'"),
        ),
        Index(
            "ix_job_records_expired_leases",
            "lease_expires_at",
            postgresql_where=sa.text("status = 'LEASED'"),
        ),
        Index(
            "ix_job_records_dead_letter",
            "dead_lettered_at",
            postgresql_where=sa.text("status = 'DEAD_LETTER'"),
        ),
        Index(
            "ix_job_records_source_outbox",
            "source_outbox_id",
            postgresql_where=sa.text("source_outbox_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    job_type: Mapped[str] = mapped_column(String(128), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False)
    source_outbox_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("outbox_messages.id", ondelete="SET NULL"),
        nullable=True,
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    operation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("0"),
    )
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    leased_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    leased_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_summary: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dead_lettered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JobScheduleModel(Base):
    """Leader-safe periodic schedule definitions polled strictly by tp_worker."""

    __tablename__ = "job_schedules"
    __table_args__ = (
        CheckConstraint("btrim(schedule_key) <> ''", name="schedule_key_non_blank"),
        CheckConstraint("btrim(job_type) <> ''", name="job_type_non_blank"),
        CheckConstraint("interval_seconds >= 1", name="interval_positive"),
        CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        CheckConstraint(
            "(lease_token IS NULL AND lease_expires_at IS NULL) OR "
            "(lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="lease_pair",
        ),
        Index(
            "ix_job_schedules_enabled_next_run",
            "next_run_at",
            postgresql_where=sa.text("enabled = true"),
        ),
    )

    schedule_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    job_type: Mapped[str] = mapped_column(String(128), nullable=False)
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("5"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


class TzdbAuditCheckpointModel(Base):
    """Append-only operational deduplication checkpoint for non-destructive tzdb audits."""

    __tablename__ = "tzdb_audit_checkpoints"
    __table_args__ = (
        CheckConstraint("plan_revision >= 1", name="plan_revision_positive"),
        CheckConstraint("btrim(audited_tzdb_version) <> ''", name="tzdb_non_blank"),
        CheckConstraint("finding_count >= 0", name="finding_count_non_negative"),
        CheckConstraint(
            "outcome IN ('NO_FINDINGS', 'FINDINGS_RECORDED')",
            name="outcome_valid",
        ),
        Index("ix_tzdb_audit_checkpoints_audited_at", "audited_at"),
    )

    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    audited_tzdb_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    finding_count: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    audited_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )
