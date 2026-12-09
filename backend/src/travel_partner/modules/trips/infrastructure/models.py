from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from travel_partner.platform.models import Base


class TripModel(Base):
    """Canonical Solo Trip aggregate owned strictly by one internal account in R1.0."""

    __tablename__ = "trips"
    __table_args__ = (
        UniqueConstraint("scope_id", name="uq_trips_scope_id"),
        UniqueConstraint(
            "id",
            "scope_id",
            "owner_account_id",
            name="uq_trips_id_scope_owner",
        ),
        CheckConstraint("scope_id = ('trip:' || id::text)", name="scope_format"),
        CheckConstraint("mode = 'SOLO'", name="mode_r1"),
        CheckConstraint(
            "status IN ('EXPLORING', 'PLANNING', 'ACTIVE', 'COMPLETED', 'CANCELLED', 'ARCHIVED')",
            name="status_valid",
        ),
        CheckConstraint("btrim(title) <> ''", name="title_non_blank"),
        CheckConstraint("btrim(destination_summary) <> ''", name="dest_non_blank"),
        CheckConstraint("base_currency ~ '^[A-Z]{3}$'", name="currency_upper"),
        CheckConstraint("expected_travelers BETWEEN 1 AND 20", name="travelers_range"),
        CheckConstraint(
            "start_at_utc IS NULL OR end_at_utc IS NULL OR end_at_utc >= start_at_utc",
            name="boundary_order",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "NOT (status = 'ACTIVE' AND deleted_at IS NOT NULL)",
            name="no_delete_while_active",
        ),
        CheckConstraint(
            "previous_status IS NULL OR previous_status IN ('COMPLETED', 'CANCELLED')",
            name="previous_status_valid",
        ),
        Index("ix_trips_owner_all", "owner_account_id"),
        Index(
            "ix_trips_lifecycle_due",
            "status",
            "start_at_utc",
            "end_at_utc",
            postgresql_where=sa.text("deleted_at IS NULL AND status IN ('PLANNING', 'ACTIVE')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    owner_account_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'SOLO'"),
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=sa.text("'EXPLORING'"),
    )
    previous_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    destination_summary: Mapped[str] = mapped_column(String(160), nullable=False)
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=sa.text("''"),
    )
    base_currency: Mapped[str] = mapped_column(
        CHAR(3),
        nullable=False,
        server_default=sa.text("'USD'"),
    )
    currency_registry_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'iso4217-subset/v1'"),
    )
    expected_travelers: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("1"),
    )
    start_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    end_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    start_at_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    alert_settings_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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


# Declared after TripModel so column expression `updated_at.desc()` matches PostgreSQL reflection.
Index(
    "ix_trips_owner_updated",
    TripModel.owner_account_id,
    TripModel.updated_at.desc(),
    TripModel.id,
    postgresql_where=sa.text("deleted_at IS NULL"),
)


class TripMembershipModel(Base):
    """Database-enforced R1.0 single-owner entitlement seam bound by composite ownership FK."""

    __tablename__ = "trip_memberships"
    __table_args__ = (
        UniqueConstraint("trip_id", name="uq_trip_memberships_trip_owner"),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_memberships_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("role = 'OWNER'", name="role"),
        CheckConstraint("status IN ('ACTIVE', 'REVOKED')", name="status"),
        CheckConstraint("scope_version >= 1 AND key_epoch >= 1", name="versions"),
        Index("ix_trip_memberships_account_status", "account_id", "status"),
    )

    scope_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'OWNER'"),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'ACTIVE'"),
    )
    scope_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
    )
    key_epoch: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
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
