from __future__ import annotations

from datetime import datetime
from decimal import Decimal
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
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
)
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


class FxRateSnapshotModel(Base):
    """Append-only immutable FX conversion rate snapshot (`NUMERIC(24, 12)`)."""

    __tablename__ = "fx_rate_snapshots"
    __table_args__ = (
        UniqueConstraint("trip_id", "snapshot_key", name="uq_fx_rate_snapshots_trip_key"),
        UniqueConstraint(
            "id",
            "trip_id",
            "scope_id",
            "owner_account_id",
            name="uq_fx_rate_snapshots_id_trip_owner",
        ),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_fx_rate_snapshots_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(snapshot_key) <> ''", name="snapshot_key_non_blank"),
        CheckConstraint("base_currency ~ '^[A-Z]{3}$'", name="base_currency_upper"),
        CheckConstraint("quote_currency ~ '^[A-Z]{3}$'", name="quote_currency_upper"),
        CheckConstraint("rate > 0", name="rate_positive"),
        CheckConstraint(
            "source_type IN ('PROVIDER_REFERENCE', 'MANUAL_OVERRIDE', "
            "'CARD_STATEMENT', 'CASH_EXCHANGE')",
            name="source_type_valid",
        ),
        CheckConstraint("btrim(source_ref) <> ''", name="source_ref_non_blank"),
        CheckConstraint(
            "rounding_mode IN ('ROUND_HALF_EVEN', 'ROUND_HALF_UP', 'ROUND_DOWN')",
            name="rounding_mode_valid",
        ),
        Index("ix_fx_rate_snapshots_trip_observed", "trip_id", "observed_at_utc"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    snapshot_key: Mapped[str] = mapped_column(String(96), nullable=False)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    base_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    quote_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    currency_registry_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'iso4217-subset/v1'"),
    )
    rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    rounding_mode: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=sa.text("'ROUND_HALF_EVEN'"),
    )
    observed_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


class TripBudgetStateModel(Base):
    """Per-trip Three-View Budget aggregate root preserving immutable InitialTargetBaseline."""

    __tablename__ = "trip_budget_states"
    __table_args__ = (
        UniqueConstraint("trip_id", name="uq_trip_budget_states_trip_id"),
        UniqueConstraint(
            "id",
            "trip_id",
            "scope_id",
            "owner_account_id",
            name="uq_trip_budget_states_id_trip_owner",
        ),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_budget_states_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("trip_currency ~ '^[A-Z]{3}$'", name="trip_currency_upper"),
        CheckConstraint(
            "initial_target_budget_status IN ('UNSET', 'SET')",
            name="baseline_status_valid",
        ),
        CheckConstraint(
            "(initial_target_budget_status = 'UNSET' AND initial_target_budget_minor IS NULL "
            "AND baseline_set_at_utc IS NULL AND baseline_source_revision IS NULL) OR "
            "(initial_target_budget_status = 'SET' AND initial_target_budget_minor IS NOT NULL "
            "AND initial_target_budget_minor >= 0 AND baseline_set_at_utc IS NOT NULL)",
            name="baseline_state_invariants",
        ),
        CheckConstraint("forecast_revision >= 1", name="forecast_revision_positive"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_trip_budget_states_owner", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trip_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    currency_registry_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'iso4217-subset/v1'"),
    )
    initial_target_budget_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'UNSET'"),
    )
    initial_target_budget_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    baseline_set_at_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    baseline_source_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    forecast_revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
    )
    version: Mapped[int] = mapped_column(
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


class ForecastRevisionSnapshotModel(Base):
    """Append-only forecast revision history snapshots for CurrentForecast."""

    __tablename__ = "forecast_revision_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "budget_state_id",
            "revision",
            name="uq_forecast_revision_snapshots_budget_rev",
        ),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_forecast_revision_snapshots_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("btrim(reason) <> ''", name="reason_non_blank"),
        CheckConstraint("forecast_total_minor >= 0", name="forecast_total_non_negative"),
        CheckConstraint("unbooked_estimates_minor >= 0", name="unbooked_non_negative"),
        CheckConstraint("confirmed_bookings_minor >= 0", name="confirmed_non_negative"),
        Index("ix_forecast_revision_snapshots_trip", "trip_id", "revision"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    budget_state_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_budget_states.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    recorded_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(String(160), nullable=False)
    forecast_total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unbooked_estimates_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    confirmed_bookings_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


class BudgetEstimateItemModel(Base):
    """Planning CurrentForecast estimate lines (strictly estimates, never bookings/actuals)."""

    __tablename__ = "budget_estimate_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_budget_estimate_items_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(estimate_key) <> ''", name="estimate_key_non_blank"),
        CheckConstraint(f"level IN ({_COST_LEVELS_SQL})", name="level_valid"),
        CheckConstraint("btrim(source_ref_id) <> ''", name="source_ref_non_blank"),
        CheckConstraint(f"category IN ({_COST_CATEGORIES_SQL})", name="category_valid"),
        CheckConstraint(f"unit_basis IN ({_UNIT_BASES_SQL})", name="unit_basis_valid"),
        CheckConstraint("unit_amount_minor >= 0", name="unit_amount_non_negative"),
        CheckConstraint("days_applied >= 1", name="days_applied_positive"),
        CheckConstraint("nights_applied >= 0", name="nights_applied_non_negative"),
        CheckConstraint("room_capacity >= 1", name="room_capacity_positive"),
        CheckConstraint("vehicle_capacity >= 1", name="vehicle_capacity_positive"),
        CheckConstraint("trips_count >= 1", name="trips_count_positive"),
        CheckConstraint("source_amount_minor >= 0", name="source_amount_non_negative"),
        CheckConstraint("source_currency ~ '^[A-Z]{3}$'", name="source_currency_upper"),
        CheckConstraint("converted_trip_minor >= 0", name="converted_amount_non_negative"),
        CheckConstraint("trip_currency ~ '^[A-Z]{3}$'", name="trip_currency_upper"),
        CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name="country_code_upper",
        ),
        CheckConstraint(
            "level <> 'COUNTRY_VISA' OR country_code IS NOT NULL",
            name="visa_country_required",
        ),
        Index(
            "uq_budget_estimate_items_active_key",
            "budget_state_id",
            "estimate_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_budget_estimate_items_budget", "budget_state_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    budget_state_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trip_budget_states.id", ondelete="RESTRICT"),
        nullable=False,
    )
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    estimate_key: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref_id: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    unit_basis: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'GROUP_FLAT'"),
    )
    unit_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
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
    source_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    converted_trip_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    trip_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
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
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.text("true"),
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


class BudgetBookingCommitmentModel(Base):
    """Persisted CurrentForecast booking commitment replacing linked estimates (AC-07.7)."""

    __tablename__ = "budget_booking_commitments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["budget_state_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_budget_states.id",
                "trip_budget_states.trip_id",
                "trip_budget_states.scope_id",
                "trip_budget_states.owner_account_id",
            ],
            name="fk_budget_booking_commitments_budget_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["booking_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_budget_booking_commitments_booking_trip_owner",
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
            name="fk_budget_booking_commitments_fx_trip_owner",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_budget_booking_commitments_trip_owner",
            ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(booking_key) <> ''", name="booking_key_non_blank"),
        CheckConstraint("status IN ('CONFIRMED', 'CANCELLED')", name="status_valid"),
        CheckConstraint("source_amount_minor >= 0", name="source_amount_non_negative"),
        CheckConstraint("source_currency ~ '^[A-Z]{3}$'", name="source_currency_upper"),
        CheckConstraint("converted_trip_minor >= 0", name="converted_amount_non_negative"),
        CheckConstraint("trip_currency ~ '^[A-Z]{3}$'", name="trip_currency_upper"),
        CheckConstraint(
            "linked_estimate_key IS NULL OR btrim(linked_estimate_key) <> ''",
            name="linked_estimate_key_non_blank",
        ),
        CheckConstraint(
            "leg_key IS NULL OR btrim(leg_key) <> ''",
            name="leg_key_non_blank",
        ),
        CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name="country_code_upper",
        ),
        Index(
            "uq_budget_booking_commitments_active_booking",
            "budget_state_id",
            "booking_id",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
        ),
        Index("ix_budget_booking_commitments_budget", "budget_state_id"),
        Index("ix_budget_booking_commitments_trip", "trip_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    budget_state_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    booking_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    booking_key: Mapped[str] = mapped_column(String(96), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'CONFIRMED'"),
    )
    source_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    converted_trip_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    trip_currency: Mapped[str] = mapped_column(CHAR(3), nullable=False)
    currency_registry_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'iso4217-subset/v1'"),
    )
    fx_snapshot_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    linked_estimate_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    leg_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    country_code: Mapped[str | None] = mapped_column(CHAR(2), nullable=True)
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
