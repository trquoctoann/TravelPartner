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
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from travel_partner.platform.models import Base

_COST_LEVELS_SQL = (
    "'DESTINATION_MAIN_STOP', 'DESTINATION_DAY_TRIP', 'INTERNAL_TRANSIT', "
    "'COUNTRY_VISA', 'TRIP_LEVEL'"
)
_COST_CATEGORIES_SQL = (
    "'MAIN_TICKET', 'LODGING', 'FOOD', 'LOCAL_TRANSIT', 'INTER_LEG_TRANSIT', "
    "'SIGHTSEEING', 'VISA_DOCS', 'INSURANCE', 'CONTINGENCY', 'OVERLAP_LODGING', 'OTHER'"
)
_UNIT_BASES_SQL = (
    "'PER_PERSON', 'PER_PERSON_PER_DAY', 'PER_ROOM_PER_NIGHT', 'PER_VEHICLE_OR_TRIP', 'GROUP_FLAT'"
)


class CandidateRouteModel(Base):
    """Exploring CandidateRoute aggregate root anchored to a Solo Trip."""

    __tablename__ = "candidate_routes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_routes_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(title) <> ''", name="title_non_blank"),
        CheckConstraint("total_days BETWEEN 1 AND 90", name="total_days_range"),
        CheckConstraint("expected_travelers BETWEEN 1 AND 20", name="travelers_range"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "uq_candidate_routes_trip_anchor",
            "trip_id",
            unique=True,
            postgresql_where=sa.text("is_anchor = true AND deleted_at IS NULL"),
        ),
        Index("ix_candidate_routes_owner", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=sa.text("''"),
    )
    is_anchor: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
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
    displaced_transits_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    source_plan_revision_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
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


Index(
    "ix_candidate_routes_trip_active",
    CandidateRouteModel.trip_id,
    CandidateRouteModel.updated_at.desc(),
    CandidateRouteModel.id,
    postgresql_where=sa.text("deleted_at IS NULL"),
)


class CandidateMainStopModel(Base):
    """Ordered Main Stop inside a CandidateRoute (including valid 0-night stops)."""

    __tablename__ = "candidate_main_stops"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_main_stops_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(stop_key) <> ''", name="stop_key_non_blank"),
        CheckConstraint("position BETWEEN 0 AND 29", name="position_range"),
        CheckConstraint("btrim(city_code) <> ''", name="city_code_non_blank"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code_upper"),
        CheckConstraint("btrim(timezone) <> ''", name="timezone_non_blank"),
        CheckConstraint("nights BETWEEN 0 AND 89", name="nights_range"),
        CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name="estimated_non_negative",
        ),
        CheckConstraint("overlap_lodging_minor >= 0", name="overlap_non_negative"),
        Index(
            "uq_candidate_main_stops_active_key",
            "route_id",
            "stop_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index(
            "uq_candidate_main_stops_active_pos",
            "route_id",
            "position",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_candidate_main_stops_route", "route_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    route_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("candidate_routes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    stop_key: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    city_code: Mapped[str] = mapped_column(String(32), nullable=False)
    country_code: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    nights: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    estimated_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    overlap_lodging_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=sa.text("0"),
    )
    spend_tier: Mapped[str | None] = mapped_column(String(32), nullable=True)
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


class CandidateTransitModel(Base):
    """Connecting internal transit linking consecutive stops (strictly N - 1 per route)."""

    __tablename__ = "candidate_transits"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_transits_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(transit_key) <> ''", name="transit_key_non_blank"),
        CheckConstraint("position BETWEEN 0 AND 28", name="position_range"),
        CheckConstraint("btrim(from_stop_key) <> ''", name="from_stop_non_blank"),
        CheckConstraint("btrim(to_stop_key) <> ''", name="to_stop_non_blank"),
        CheckConstraint("status IN ('UNSPECIFIED', 'SPECIFIED')", name="status_valid"),
        CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name="estimated_non_negative",
        ),
        CheckConstraint(
            "estimated_duration_minutes IS NULL OR estimated_duration_minutes >= 0",
            name="duration_non_negative",
        ),
        CheckConstraint(
            "overnight_kind IN ('NONE', 'ON_TRANSPORT', 'TRANSIT_LODGING')",
            name="overnight_kind_valid",
        ),
        CheckConstraint("overnight_nights >= 0", name="overnight_nights_non_negative"),
        Index(
            "uq_candidate_transits_active_key",
            "route_id",
            "transit_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index(
            "uq_candidate_transits_active_pos",
            "route_id",
            "position",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_candidate_transits_route", "route_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    route_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("candidate_routes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    transit_key: Mapped[str] = mapped_column(String(64), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    from_stop_key: Mapped[str] = mapped_column(String(64), nullable=False)
    to_stop_key: Mapped[str] = mapped_column(String(64), nullable=False)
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
    estimated_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    estimated_duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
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


class CandidateDayTripModel(Base):
    """Zero-night Day-Trip attached to one base stop inside a CandidateRoute."""

    __tablename__ = "candidate_day_trips"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_day_trips_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(day_trip_key) <> ''", name="day_trip_key_non_blank"),
        CheckConstraint("btrim(base_stop_key) <> ''", name="base_stop_non_blank"),
        CheckConstraint("btrim(city_code) <> ''", name="city_code_non_blank"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code_upper"),
        CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name="estimated_non_negative",
        ),
        Index(
            "uq_candidate_day_trips_active_key",
            "route_id",
            "day_trip_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_candidate_day_trips_route", "route_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    route_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("candidate_routes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    day_trip_key: Mapped[str] = mapped_column(String(64), nullable=False)
    base_stop_key: Mapped[str] = mapped_column(String(64), nullable=False)
    city_code: Mapped[str] = mapped_column(String(32), nullable=False)
    country_code: Mapped[str] = mapped_column(CHAR(2), nullable=False)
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


class RouteCostLineModel(Base):
    """Four-level Exploring cost estimate line bound to an immutable FX snapshot."""

    __tablename__ = "route_cost_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_route_cost_lines_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(line_key) <> ''", name="line_key_non_blank"),
        CheckConstraint(f"level IN ({_COST_LEVELS_SQL})", name="level_valid"),
        CheckConstraint("btrim(source_ref_id) <> ''", name="source_ref_non_blank"),
        CheckConstraint(f"category IN ({_COST_CATEGORIES_SQL})", name="category_valid"),
        CheckConstraint(f"unit_basis IN ({_UNIT_BASES_SQL})", name="unit_basis_valid"),
        CheckConstraint("unit_amount_minor >= 0", name="unit_amount_non_negative"),
        CheckConstraint("unit_currency ~ '^[A-Z]{3}$'", name="unit_currency_upper"),
        CheckConstraint("days_applied >= 1", name="days_applied_positive"),
        CheckConstraint("nights_applied >= 0", name="nights_applied_non_negative"),
        CheckConstraint("room_capacity >= 1", name="room_capacity_positive"),
        CheckConstraint("vehicle_capacity >= 1", name="vehicle_capacity_positive"),
        CheckConstraint("trips_count >= 1", name="trips_count_positive"),
        CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name="country_code_upper",
        ),
        Index(
            "uq_route_cost_lines_active_key",
            "route_id",
            "line_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_route_cost_lines_route", "route_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    route_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("candidate_routes.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    line_key: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    unit_basis: Mapped[str] = mapped_column(String(32), nullable=False)
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unit_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    currency_registry_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'iso4217-subset/v1'"),
    )
    fx_snapshot_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("fx_rate_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    )
    days_applied: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("1"),
    )
    nights_applied: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("0"),
    )
    room_capacity: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("2"),
    )
    vehicle_capacity: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("4"),
    )
    trips_count: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        server_default=sa.text("1"),
    )
    included_in_main_ticket: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
    )
    country_code: Mapped[str | None] = mapped_column(CHAR(2), nullable=True)
    is_reentry_surcharge: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("false"),
    )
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
