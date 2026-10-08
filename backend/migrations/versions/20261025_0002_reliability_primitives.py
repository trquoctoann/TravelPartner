"""Create foundation reliability tables: idempotency, audit, outbox, and job queues.

Revision ID: 20261025_0002
Revises: 20261009_0001
Create Date: 2026-10-25 14:00:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261025_0002"
down_revision: str | Sequence[str] | None = "20261009_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("operation_id", sa.String(length=128), nullable=False),
        sa.Column("command_type", sa.String(length=128), nullable=False),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("rule_set_version", sa.String(length=64), nullable=True),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("fingerprint_hash", sa.String(length=64), nullable=False),
        sa.Column("device_id", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("lock_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("response_status_code", sa.Integer(), nullable=True),
        sa.Column("response_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("response_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('IN_PROGRESS', 'COMPLETED')",
            name=op.f("ck_idempotency_records_status_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'IN_PROGRESS' AND lock_token IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND completed_at IS NULL) OR "
            "(status = 'COMPLETED' AND lock_token IS NULL AND lease_expires_at IS NULL "
            "AND response_status_code IS NOT NULL AND response_payload IS NOT NULL "
            "AND completed_at IS NOT NULL)",
            name=op.f("ck_idempotency_records_state_invariants"),
        ),
        sa.CheckConstraint(
            "expires_at >= created_at + INTERVAL '180 days'",
            name=op.f("ck_idempotency_records_min_retention_180d"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_records")),
        sa.UniqueConstraint(
            "actor_id",
            "operation_id",
            name="uq_idempotency_records_actor_id_operation_id",
        ),
    )
    op.create_index(
        "ix_idempotency_records_expires_at",
        "idempotency_records",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_idempotency_records_in_progress_lease",
        "idempotency_records",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'IN_PROGRESS'"),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("on_behalf_of_actor_id", sa.String(length=128), nullable=True),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("before_version", sa.Integer(), nullable=True),
        sa.Column("after_version", sa.Integer(), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("operation_id", sa.String(length=128), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor_type IN ('account', 'external', 'system')",
            name=op.f("ck_audit_events_actor_type_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
    )
    op.create_index(
        "ix_audit_events_actor",
        "audit_events",
        ["actor_id", "occurred_at"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_operation_id",
        "audit_events",
        ["operation_id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_target",
        "audit_events",
        ["target_type", "target_id", "occurred_at"],
        unique=False,
    )

    # Enforce append-only semantics for the runtime role at the PostgreSQL privilege layer.
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN
                    REVOKE ALL ON TABLE public.audit_events FROM tp_app;
                    GRANT SELECT, INSERT ON TABLE public.audit_events TO tp_app;
                END IF;
            END
            $$;
            """
        )
    )

    op.create_table(
        "outbox_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=128), nullable=False),
        sa.Column("dedup_key", sa.String(length=255), nullable=False),
        sa.Column("aggregate_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_id", sa.String(length=128), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("operation_id", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'DISPATCHED')",
            name=op.f("ck_outbox_messages_status_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'PENDING' AND dispatched_at IS NULL) OR "
            "(status = 'DISPATCHED' AND dispatched_at IS NOT NULL)",
            name=op.f("ck_outbox_messages_state_invariants"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbox_messages")),
        sa.UniqueConstraint("dedup_key", name="uq_outbox_messages_dedup_key"),
    )
    op.create_index(
        "ix_outbox_messages_pending_available",
        "outbox_messages",
        ["available_at", "created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )

    op.create_table(
        "job_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_type", sa.String(length=128), nullable=False),
        sa.Column("dedup_key", sa.String(length=255), nullable=False),
        sa.Column("source_outbox_id", sa.Uuid(), nullable=True),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("operation_id", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("leased_by", sa.String(length=128), nullable=True),
        sa.Column("leased_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_summary", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dead_lettered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'LEASED', 'SUCCEEDED', 'DEAD_LETTER')",
            name=op.f("ck_job_records_status_valid"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts >= 1",
            name=op.f("ck_job_records_attempts_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'LEASED' AND lease_token IS NOT NULL AND leased_by IS NOT NULL "
            "AND leased_at IS NOT NULL AND lease_expires_at IS NOT NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NULL) OR "
            "(status = 'PENDING' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NULL) OR "
            "(status = 'SUCCEEDED' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NOT NULL AND dead_lettered_at IS NULL) OR "
            "(status = 'DEAD_LETTER' AND lease_token IS NULL AND leased_by IS NULL "
            "AND leased_at IS NULL AND lease_expires_at IS NULL "
            "AND completed_at IS NULL AND dead_lettered_at IS NOT NULL)",
            name=op.f("ck_job_records_state_invariants"),
        ),
        sa.ForeignKeyConstraint(
            ["source_outbox_id"],
            ["outbox_messages.id"],
            name=op.f("fk_job_records_source_outbox_id_outbox_messages"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_records")),
        sa.UniqueConstraint("dedup_key", name="uq_job_records_dedup_key"),
    )
    op.create_index(
        "ix_job_records_claimable_pending",
        "job_records",
        ["available_at", "created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "ix_job_records_dead_letter",
        "job_records",
        ["dead_lettered_at"],
        unique=False,
        postgresql_where=sa.text("status = 'DEAD_LETTER'"),
    )
    op.create_index(
        "ix_job_records_expired_leases",
        "job_records",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'LEASED'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_job_records_expired_leases",
        table_name="job_records",
        postgresql_where=sa.text("status = 'LEASED'"),
    )
    op.drop_index(
        "ix_job_records_dead_letter",
        table_name="job_records",
        postgresql_where=sa.text("status = 'DEAD_LETTER'"),
    )
    op.drop_index(
        "ix_job_records_claimable_pending",
        table_name="job_records",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.drop_table("job_records")

    op.drop_index(
        "ix_outbox_messages_pending_available",
        table_name="outbox_messages",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.drop_table("outbox_messages")

    op.drop_index("ix_audit_events_target", table_name="audit_events")
    op.drop_index("ix_audit_events_operation_id", table_name="audit_events")
    op.drop_index("ix_audit_events_actor", table_name="audit_events")
    op.drop_table("audit_events")

    op.drop_index(
        "ix_idempotency_records_in_progress_lease",
        table_name="idempotency_records",
        postgresql_where=sa.text("status = 'IN_PROGRESS'"),
    )
    op.drop_index("ix_idempotency_records_expires_at", table_name="idempotency_records")
    op.drop_table("idempotency_records")
