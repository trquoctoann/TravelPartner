from __future__ import annotations

from datetime import date, datetime, time
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Time,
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
        UniqueConstraint(
            "id",
            "trip_id",
            "scope_id",
            "owner_account_id",
            name="uq_trip_plans_id_trip_owner",
        ),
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
    transport_settings_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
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


class BookingModel(Base):
    """Authoritative normalized Booking entity (single source of truth for v2 and v3)."""

    __tablename__ = "bookings"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "plan_id",
            "trip_id",
            "scope_id",
            "owner_account_id",
            name="uq_bookings_id_plan_trip_owner",
        ),
        UniqueConstraint(
            "id",
            "trip_id",
            "scope_id",
            "owner_account_id",
            name="uq_bookings_id_trip_owner",
        ),
        ForeignKeyConstraint(
            ["plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_plans.id",
                "trip_plans.trip_id",
                "trip_plans.scope_id",
                "trip_plans.owner_account_id",
            ],
            name="fk_bookings_plan_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_bookings_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["fx_snapshot_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "fx_rate_snapshots.id",
                "fx_rate_snapshots.trip_id",
                "fx_rate_snapshots.scope_id",
                "fx_rate_snapshots.owner_account_id",
            ],
            name="fk_bookings_fx_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["place_id", "owner_account_id"],
            ["places.id", "places.owner_account_id"],
            name="fk_bookings_place_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(booking_key) <> ''", name="booking_key_non_blank"),
        CheckConstraint("sort_order >= 0", name="sort_order_non_negative"),
        CheckConstraint("btrim(title) <> ''", name="title_non_blank"),
        CheckConstraint(
            "target_kind IN ('LEG', 'TRANSIT', 'BOUNDARY_TRANSIT', 'DAY_TRIP')",
            name="target_kind_valid",
        ),
        CheckConstraint("btrim(target_id) <> ''", name="target_id_non_blank"),
        CheckConstraint(
            "scheduled_day IS NULL OR scheduled_day BETWEEN 1 AND 90",
            name="scheduled_day_range",
        ),
        CheckConstraint(
            "status IN ('ACTIVE', 'NEEDS_REVIEW', 'CANCELLED')",
            name="status_valid",
        ),
        CheckConstraint(
            "time_basis IN ('FIXED_INSTANT', 'FIXED_LOCAL', 'RELATIVE_DAY')",
            name="time_basis_valid",
        ),
        CheckConstraint(
            "iana_timezone IS NULL OR btrim(iana_timezone) <> ''",
            name="iana_timezone_non_blank",
        ),
        CheckConstraint("fold IS NULL OR fold IN (0, 1)", name="fold_valid"),
        CheckConstraint(
            "ambiguous_policy IS NULL OR ambiguous_policy IN ('REJECT', 'EARLIER', 'LATER')",
            name="ambiguous_policy_valid",
        ),
        CheckConstraint(
            "nonexistent_policy IS NULL OR "
            "nonexistent_policy IN ('REJECT', 'NEXT_VALID', 'SHIFT_FORWARD')",
            name="nonexistent_policy_valid",
        ),
        CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 20160",
            name="duration_minutes_range",
        ),
        CheckConstraint(
            "check_in_buffer_minutes BETWEEN 0 AND 1440",
            name="check_in_buffer_range",
        ),
        CheckConstraint(
            "start_utc IS NULL OR end_utc IS NULL OR end_utc >= start_utc",
            name="end_after_start",
        ),
        CheckConstraint(
            "time_basis <> 'RELATIVE_DAY' OR "
            "(start_utc IS NULL AND end_utc IS NULL AND local_date IS NULL)",
            name="relative_day_no_utc",
        ),
        CheckConstraint(
            "source_amount_minor IS NULL OR source_amount_minor >= 0",
            name="source_amount_non_negative",
        ),
        CheckConstraint(
            "source_currency IS NULL OR source_currency ~ '^[A-Z]{3}$'",
            name="source_currency_upper",
        ),
        CheckConstraint(
            "converted_trip_minor IS NULL OR converted_trip_minor >= 0",
            name="converted_amount_non_negative",
        ),
        CheckConstraint(
            "trip_currency IS NULL OR trip_currency ~ '^[A-Z]{3}$'",
            name="trip_currency_upper",
        ),
        CheckConstraint(
            "(source_amount_minor IS NULL AND source_currency IS NULL "
            "AND converted_trip_minor IS NULL AND trip_currency IS NULL "
            "AND fx_snapshot_id IS NULL) OR "
            "(source_amount_minor IS NOT NULL AND source_currency IS NOT NULL "
            "AND converted_trip_minor IS NOT NULL AND trip_currency IS NOT NULL "
            "AND fx_snapshot_id IS NOT NULL)",
            name="money_fields_consistent",
        ),
        CheckConstraint(
            "linked_estimate_key IS NULL OR btrim(linked_estimate_key) <> ''",
            name="linked_estimate_key_non_blank",
        ),
        CheckConstraint(
            "(confirmation_ref_redacted IS NULL) = "
            "(confirmation_ref_encrypted_or_redacted IS NULL)",
            name="confirmation_ref_pair_consistent",
        ),
        CheckConstraint(
            "confirmation_ref_encrypted_or_redacted IS NULL OR "
            "confirmation_ref_encrypted_or_redacted LIKE 'enc:v1:%' OR "
            "confirmation_ref_encrypted_or_redacted LIKE 'redacted:%'",
            name="confirmation_ref_no_raw",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "uq_bookings_active_key",
            "plan_id",
            "booking_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index(
            "ix_bookings_plan",
            "plan_id",
            "status",
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_bookings_trip", "trip_id"),
        Index("ix_bookings_owner", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    booking_key: Mapped[str] = mapped_column(String(96), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("0"),
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    is_hard_booking: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("true"),
    )
    target_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    target_id: Mapped[str] = mapped_column(String(96), nullable=False)
    scheduled_day: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'ACTIVE'"),
    )
    time_basis: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'RELATIVE_DAY'"),
    )
    start_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    local_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    local_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    iana_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    offset_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fold: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    ambiguous_policy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    nonexistent_policy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    tzdb_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    check_in_buffer_minutes: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("0"),
    )
    provider_name: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
        server_default=sa.text("''"),
    )
    confirmation_ref_redacted: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confirmation_ref_encrypted_or_redacted: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )
    source_amount_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_currency: Mapped[str | None] = mapped_column(CHAR(3), nullable=True)
    converted_trip_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    trip_currency: Mapped[str | None] = mapped_column(CHAR(3), nullable=True)
    fx_snapshot_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    linked_estimate_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    free_cancellation_deadline_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    place_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=sa.text("''"),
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


class ScheduleItemModel(Base):
    """Authoritative normalized ScheduleItem entity (single source of truth for v2 and v3)."""

    __tablename__ = "schedule_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_plans.id",
                "trip_plans.trip_id",
                "trip_plans.scope_id",
                "trip_plans.owner_account_id",
            ],
            name="fk_schedule_items_plan_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_schedule_items_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["booking_id", "plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.plan_id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_schedule_items_booking_plan_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["place_id", "owner_account_id"],
            ["places.id", "places.owner_account_id"],
            name="fk_schedule_items_place_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(item_key) <> ''", name="item_key_non_blank"),
        CheckConstraint("sort_order >= 0", name="sort_order_non_negative"),
        CheckConstraint("leg_key IS NULL OR btrim(leg_key) <> ''", name="leg_key_non_blank"),
        CheckConstraint(
            "day_trip_key IS NULL OR btrim(day_trip_key) <> ''",
            name="day_trip_key_non_blank",
        ),
        CheckConstraint("btrim(title) <> ''", name="title_non_blank"),
        CheckConstraint(
            "kind IN ('SINGLE_PLACE', 'FREE_REST', 'COMPOSITE_TOUR')",
            name="kind_valid",
        ),
        CheckConstraint(
            "fixity IN ('FLEXIBLE', 'PINNED', 'HARD_BOOKING')",
            name="fixity_valid",
        ),
        CheckConstraint(
            "plan_status IN ('SCHEDULED', 'UNSCHEDULED', 'NEEDS_REVIEW')",
            name="plan_status_valid",
        ),
        CheckConstraint(
            "execution_status IN ('PLANNED', 'DONE', 'SKIPPED')",
            name="execution_status_valid",
        ),
        CheckConstraint(
            "day_index IS NULL OR day_index BETWEEN 1 AND 90",
            name="day_index_range",
        ),
        CheckConstraint("start_minute BETWEEN 0 AND 1439", name="start_minute_range"),
        CheckConstraint("end_minute BETWEEN 0 AND 2880", name="end_minute_range"),
        CheckConstraint("end_minute >= start_minute", name="minute_order"),
        CheckConstraint(
            "time_basis IN ('FIXED_INSTANT', 'FIXED_LOCAL', 'RELATIVE_DAY')",
            name="time_basis_valid",
        ),
        CheckConstraint(
            "iana_timezone IS NULL OR btrim(iana_timezone) <> ''",
            name="iana_timezone_non_blank",
        ),
        CheckConstraint("fold IS NULL OR fold IN (0, 1)", name="fold_valid"),
        CheckConstraint(
            "ambiguous_policy IS NULL OR ambiguous_policy IN ('REJECT', 'EARLIER', 'LATER')",
            name="ambiguous_policy_valid",
        ),
        CheckConstraint(
            "nonexistent_policy IS NULL OR "
            "nonexistent_policy IN ('REJECT', 'NEXT_VALID', 'SHIFT_FORWARD')",
            name="nonexistent_policy_valid",
        ),
        CheckConstraint(
            "duration_minutes BETWEEN 1 AND 20160",
            name="duration_minutes_range",
        ),
        CheckConstraint(
            "start_utc IS NULL OR end_utc IS NULL OR end_utc >= start_utc",
            name="end_after_start",
        ),
        CheckConstraint(
            "time_basis <> 'RELATIVE_DAY' OR "
            "(start_utc IS NULL AND end_utc IS NULL AND local_date IS NULL)",
            name="relative_day_no_utc",
        ),
        CheckConstraint(
            "legacy_place_key IS NULL OR btrim(legacy_place_key) <> ''",
            name="legacy_place_key_non_blank",
        ),
        CheckConstraint(
            "place_id IS NULL OR legacy_place_key IS NULL",
            name="place_ref_exclusive",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "uq_schedule_items_active_key",
            "plan_id",
            "item_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index(
            "ix_schedule_items_plan_day",
            "plan_id",
            "day_index",
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_schedule_items_trip", "trip_id"),
        Index("ix_schedule_items_owner", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    item_key: Mapped[str] = mapped_column(String(96), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("0"),
    )
    leg_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    day_trip_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=sa.text("'SINGLE_PLACE'"),
    )
    fixity: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'FLEXIBLE'"),
    )
    plan_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'SCHEDULED'"),
    )
    execution_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'PLANNED'"),
    )
    day_index: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    start_minute: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("0"),
    )
    end_minute: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("60"),
    )
    time_basis: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'RELATIVE_DAY'"),
    )
    start_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    local_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    local_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    iana_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    offset_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fold: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    ambiguous_policy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    nonexistent_policy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    tzdb_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_minutes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("60"),
    )
    booking_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    place_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    legacy_place_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    child_place_ids_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    participants_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[\"owner\"]'::jsonb"),
    )
    meals_included_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    is_meal: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
    )
    is_must_go: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
    )
    indoor_suitable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    dismissed_warnings_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    segment_transport_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=sa.text("''"),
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


class TripLodgingModel(Base):
    """Trip-scoped normalized lodging stay anchored to a TripLeg."""

    __tablename__ = "trip_lodgings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_plans.id",
                "trip_plans.trip_id",
                "trip_plans.scope_id",
                "trip_plans.owner_account_id",
            ],
            name="fk_trip_lodgings_plan_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_lodgings_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["booking_id", "plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.plan_id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_trip_lodgings_booking_plan_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(leg_key) <> ''", name="leg_key_non_blank"),
        CheckConstraint("btrim(name) <> ''", name="name_non_blank"),
        CheckConstraint(
            "latitude IS NULL OR (latitude >= -90.0 AND latitude <= 90.0)",
            name="latitude_wgs84",
        ),
        CheckConstraint(
            "longitude IS NULL OR (longitude >= -180.0 AND longitude <= 180.0)",
            name="longitude_wgs84",
        ),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)",
            name="lat_lon_pair_consistent",
        ),
        CheckConstraint(
            "check_out_local_date >= check_in_local_date",
            name="check_out_after_check_in",
        ),
        CheckConstraint("btrim(iana_timezone) <> ''", name="iana_timezone_non_blank"),
        CheckConstraint("occupants BETWEEN 1 AND 20", name="occupants_range"),
        CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name="estimated_non_negative",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "ix_trip_lodgings_plan",
            "plan_id",
            "leg_key",
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_trip_lodgings_trip", "trip_id"),
        Index("ix_trip_lodgings_owner", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    leg_key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    address: Mapped[str] = mapped_column(
        String(400),
        nullable=False,
        server_default=sa.text("''"),
    )
    latitude: Mapped[float | None] = mapped_column(Double(), nullable=True)
    longitude: Mapped[float | None] = mapped_column(Double(), nullable=True)
    check_in_local_date: Mapped[date] = mapped_column(Date, nullable=False)
    check_in_local_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    check_out_local_date: Mapped[date] = mapped_column(Date, nullable=False)
    check_out_local_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    iana_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    occupants: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("1"),
    )
    estimated_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    booking_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=sa.text("''"),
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
