from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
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


class TripPlanModel(Base):
    """Active structured TripPlan aggregate root (1:1 per Solo Trip once finalized)."""

    __tablename__ = "trip_plans"
    __table_args__ = (
        UniqueConstraint("trip_id", name="uq_trip_plans_trip_id"),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_plans_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("plan_revision >= 1", name="plan_revision_positive"),
        CheckConstraint("btrim(plan_revision_id) <> ''", name="plan_revision_id_non_blank"),
        CheckConstraint("total_days BETWEEN 1 AND 90", name="total_days_range"),
        CheckConstraint("expected_travelers BETWEEN 1 AND 20", name="travelers_range"),
        Index("ix_trip_plans_owner", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    plan_revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
    )
    plan_revision_id: Mapped[str] = mapped_column(String(128), nullable=False)
    rule_set_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'route-rules/v1'"),
    )
    total_days: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    expected_travelers: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("1"),
    )
    start_boundary_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    end_boundary_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    day_budget_contexts_json: Mapped[list[list[Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    wishlist_place_ids_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    bookings_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    schedule_items_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    materialized_events_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    source_candidate_route_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("candidate_routes.id", ondelete="RESTRICT"),
        nullable=True,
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


class TripLegModel(Base):
    """Ordered TripLeg inside a TripPlan (including valid 0-night transit-city legs)."""

    __tablename__ = "trip_legs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_legs_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(leg_key) <> ''", name="leg_key_non_blank"),
        CheckConstraint("position BETWEEN 0 AND 29", name="position_range"),
        CheckConstraint("btrim(city_code) <> ''", name="city_code_non_blank"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code_upper"),
        CheckConstraint("btrim(timezone) <> ''", name="timezone_non_blank"),
        CheckConstraint("start_day BETWEEN 1 AND 90", name="start_day_range"),
        CheckConstraint("end_day BETWEEN 1 AND 90", name="end_day_range"),
        CheckConstraint("end_day >= start_day", name="day_order"),
        CheckConstraint("nights BETWEEN 0 AND 89", name="nights_range"),
        CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name="estimated_non_negative",
        ),
        Index(
            "uq_trip_legs_active_key",
            "plan_id",
            "leg_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index(
            "uq_trip_legs_active_pos",
            "plan_id",
            "position",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_trip_legs_plan", "plan_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_plans.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    leg_key: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    city_code: Mapped[str] = mapped_column(String(32), nullable=False)
    country_code: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    start_day: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    end_day: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    nights: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    started: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
    )
    estimated_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_stop_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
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


class InterLegTransitModel(Base):
    """Connecting internal transit linking consecutive TripLegs (strictly N - 1 per plan)."""

    __tablename__ = "inter_leg_transits"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_inter_leg_transits_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(transit_key) <> ''", name="transit_key_non_blank"),
        CheckConstraint("position BETWEEN 0 AND 28", name="position_range"),
        CheckConstraint("btrim(from_leg_key) <> ''", name="from_leg_non_blank"),
        CheckConstraint("btrim(to_leg_key) <> ''", name="to_leg_non_blank"),
        CheckConstraint("status IN ('UNSPECIFIED', 'SPECIFIED')", name="status_valid"),
        CheckConstraint(
            "overnight_kind IN ('NONE', 'ON_TRANSPORT', 'TRANSIT_LODGING')",
            name="overnight_kind_valid",
        ),
        CheckConstraint("overnight_nights >= 0", name="overnight_nights_non_negative"),
        CheckConstraint(
            "departure_day IS NULL OR departure_day BETWEEN 1 AND 90",
            name="departure_day_range",
        ),
        CheckConstraint(
            "departure_minute_of_day IS NULL OR departure_minute_of_day BETWEEN 0 AND 1439",
            name="departure_minute_range",
        ),
        CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name="estimated_non_negative",
        ),
        CheckConstraint(
            "estimated_duration_minutes IS NULL OR estimated_duration_minutes >= 0",
            name="duration_non_negative",
        ),
        Index(
            "uq_inter_leg_transits_active_key",
            "plan_id",
            "transit_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index(
            "uq_inter_leg_transits_active_pos",
            "plan_id",
            "position",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_inter_leg_transits_plan", "plan_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_plans.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    transit_key: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    from_leg_key: Mapped[str] = mapped_column(String(64), nullable=False)
    to_leg_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'UNSPECIFIED'"),
    )
    options_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    selected_option_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    overnight_kind: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=sa.text("'NONE'"),
    )
    overnight_nights: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("0"),
    )
    departure_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    departure_minute_of_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    started: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
    )
    estimated_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    estimated_duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    included_in_main_ticket: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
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


class TripBoundaryTransitModel(Base):
    """START/END boundary transit outside N - 1 connecting trip boundaries to first/last leg."""

    __tablename__ = "trip_boundary_transits"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_boundary_transits_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(boundary_key) <> ''", name="boundary_key_non_blank"),
        CheckConstraint("boundary_kind IN ('START', 'END')", name="boundary_kind_valid"),
        CheckConstraint("btrim(from_location_code) <> ''", name="from_location_non_blank"),
        CheckConstraint("btrim(to_location_code) <> ''", name="to_location_non_blank"),
        CheckConstraint("btrim(leg_key) <> ''", name="leg_key_non_blank"),
        CheckConstraint("status IN ('UNSPECIFIED', 'SPECIFIED')", name="status_valid"),
        CheckConstraint(
            "departure_day IS NULL OR departure_day BETWEEN 1 AND 90",
            name="departure_day_range",
        ),
        Index(
            "uq_trip_boundary_transits_active_key",
            "plan_id",
            "boundary_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index(
            "uq_trip_boundary_transits_active_kind",
            "plan_id",
            "boundary_kind",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_trip_boundary_transits_plan", "plan_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_plans.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    boundary_key: Mapped[str] = mapped_column(String(64), nullable=False)
    boundary_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    from_location_code: Mapped[str] = mapped_column(String(32), nullable=False)
    to_location_code: Mapped[str] = mapped_column(String(32), nullable=False)
    leg_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'UNSPECIFIED'"),
    )
    options_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    selected_option_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    departure_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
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


class DayTripDestinationModel(Base):
    """Zero-night Day-Trip attached to one base TripLeg inside a TripPlan."""

    __tablename__ = "day_trip_destinations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_day_trip_destinations_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(day_trip_key) <> ''", name="day_trip_key_non_blank"),
        CheckConstraint("btrim(base_leg_key) <> ''", name="base_leg_non_blank"),
        CheckConstraint("btrim(city_code) <> ''", name="city_code_non_blank"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code_upper"),
        CheckConstraint(
            "scheduled_day IS NULL OR scheduled_day BETWEEN 1 AND 90",
            name="scheduled_day_range",
        ),
        CheckConstraint(
            "return_minute_of_day IS NULL OR return_minute_of_day BETWEEN 0 AND 1439",
            name="return_minute_range",
        ),
        CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name="estimated_non_negative",
        ),
        Index(
            "uq_day_trip_destinations_active_key",
            "plan_id",
            "day_trip_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_day_trip_destinations_plan", "plan_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_plans.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    day_trip_key: Mapped[str] = mapped_column(String(64), nullable=False)
    base_leg_key: Mapped[str] = mapped_column(String(64), nullable=False)
    city_code: Mapped[str] = mapped_column(String(32), nullable=False)
    country_code: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    scheduled_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    return_minute_of_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    place_ids_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    estimated_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    notes: Mapped[str] = mapped_column(
        String(1000),
        nullable=False,
        server_default=sa.text("''"),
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


class NeedsReviewEntryModel(Base):
    """Non-destructive parked Needs Review record preserving displaced plan data."""

    __tablename__ = "needs_review_entries"
    __table_args__ = (
        UniqueConstraint("plan_id", "entry_key", name="uq_needs_review_entries_plan_key"),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_needs_review_entries_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(entry_key) <> ''", name="entry_key_non_blank"),
        CheckConstraint(
            "source_kind IN ('HARD_BOOKING', 'BOOKING', 'TRANSIT', 'DAY_TRIP', 'SCHEDULE_ITEM')",
            name="source_kind_valid",
        ),
        CheckConstraint("btrim(source_id) <> ''", name="source_id_non_blank"),
        CheckConstraint("btrim(reason) <> ''", name="reason_non_blank"),
        CheckConstraint("btrim(original_target_id) <> ''", name="original_target_non_blank"),
        CheckConstraint(
            "resolution_status IN ('OPEN', 'RESOLVED')",
            name="resolution_status_valid",
        ),
        Index("ix_needs_review_entries_plan", "plan_id", "resolution_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_plans.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    entry_key: Mapped[str] = mapped_column(String(96), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    source_id: Mapped[str] = mapped_column(String(96), nullable=False)
    reason: Mapped[str] = mapped_column(String(128), nullable=False)
    original_target_id: Mapped[str] = mapped_column(String(96), nullable=False)
    resolution_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'OPEN'"),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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
