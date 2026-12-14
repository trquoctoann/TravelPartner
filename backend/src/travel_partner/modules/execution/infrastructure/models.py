"""SQLAlchemy ORM models for the Execution module (`checklist_items`)."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from travel_partner.platform.models import Base


class ChecklistItemModel(Base):
    """Trip-scoped manual Solo Checklist item decoupled from heavy TripPlan structural locks."""

    __tablename__ = "checklist_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_checklist_items_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["linked_place_id", "owner_account_id"],
            ["places.id", "places.owner_account_id"],
            name="fk_checklist_items_place_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["linked_booking_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_checklist_items_booking_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(title) <> ''", name="title_non_blank"),
        CheckConstraint(
            "status IN ('NOT_STARTED', 'IN_PROGRESS', 'DONE', 'SKIPPED')",
            name="status_valid",
        ),
        CheckConstraint(
            "phase IN ('PRE_TRIP', 'PACKING', 'DOCUMENTS', 'BOOKING', 'ON_TRIP', 'OTHER')",
            name="phase_valid",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "ix_checklist_items_trip",
            "trip_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_checklist_items_owner", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'NOT_STARTED'"),
    )
    phase: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'PRE_TRIP'"),
    )
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=sa.text("''"),
    )
    linked_place_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    linked_booking_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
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
