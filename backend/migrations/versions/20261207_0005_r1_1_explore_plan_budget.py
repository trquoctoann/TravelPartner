"""Create R1.1 Explore, Planning, and Budget tables and expand sync_changes entity types.

Revision ID: 20261207_0005
Revises: 20261204_0004
Create Date: 2026-12-07 15:00:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261207_0005"
down_revision: str | Sequence[str] | None = "20261204_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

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

_APPEND_ONLY_TABLES: tuple[str, ...] = (
    "fx_rate_snapshots",
    "forecast_revision_snapshots",
)

_MUTABLE_R1_1_TABLES: tuple[str, ...] = (
    "candidate_routes",
    "candidate_main_stops",
    "candidate_transits",
    "candidate_day_trips",
    "route_cost_lines",
    "trip_plans",
    "trip_legs",
    "inter_leg_transits",
    "trip_boundary_transits",
    "day_trip_destinations",
    "needs_review_entries",
    "trip_budget_states",
    "budget_estimate_items",
)

_ALL_R1_1_TABLES: tuple[str, ...] = _APPEND_ONLY_TABLES + _MUTABLE_R1_1_TABLES


def _rls_membership_predicate(table: str) -> str:
    if table not in _ALL_R1_1_TABLES:
        raise ValueError(f"Unsupported RLS table name: {table}")
    return (
        f"owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "  # noqa: S608
        f"AND EXISTS ("
        f"SELECT 1 FROM public.trip_memberships m "
        f"WHERE m.trip_id = {table}.trip_id "
        f"AND m.scope_id = {table}.scope_id "
        f"AND m.account_id = {table}.owner_account_id "
        f"AND m.status = 'ACTIVE'"
        f")"
    )


def upgrade() -> None:
    # 1. Immutable FX conversion snapshots (referenced by route_cost_lines & budget_estimate_items).
    op.create_table(
        "fx_rate_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_key", sa.String(length=96), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("base_currency", sa.CHAR(length=3), nullable=False),
        sa.Column("quote_currency", sa.CHAR(length=3), nullable=False),
        sa.Column(
            "currency_registry_version",
            sa.String(length=32),
            server_default=sa.text("'iso4217-subset/v1'"),
            nullable=False,
        ),
        sa.Column("rate", sa.Numeric(precision=24, scale=12), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_ref", sa.String(length=160), nullable=False),
        sa.Column(
            "rounding_mode",
            sa.String(length=24),
            server_default=sa.text("'ROUND_HALF_EVEN'"),
            nullable=False,
        ),
        sa.Column("observed_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(snapshot_key) <> ''",
            name=op.f("ck_fx_rate_snapshots_snapshot_key_non_blank"),
        ),
        sa.CheckConstraint(
            "base_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_fx_rate_snapshots_base_currency_upper"),
        ),
        sa.CheckConstraint(
            "quote_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_fx_rate_snapshots_quote_currency_upper"),
        ),
        sa.CheckConstraint("rate > 0", name=op.f("ck_fx_rate_snapshots_rate_positive")),
        sa.CheckConstraint(
            "source_type IN ('PROVIDER_REFERENCE', 'MANUAL_OVERRIDE', "
            "'CARD_STATEMENT', 'CASH_EXCHANGE')",
            name=op.f("ck_fx_rate_snapshots_source_type_valid"),
        ),
        sa.CheckConstraint(
            "btrim(source_ref) <> ''",
            name=op.f("ck_fx_rate_snapshots_source_ref_non_blank"),
        ),
        sa.CheckConstraint(
            "rounding_mode IN ('ROUND_HALF_EVEN', 'ROUND_HALF_UP', 'ROUND_DOWN')",
            name=op.f("ck_fx_rate_snapshots_rounding_mode_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_fx_rate_snapshots_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fx_rate_snapshots")),
        sa.UniqueConstraint("trip_id", "snapshot_key", name="uq_fx_rate_snapshots_trip_key"),
    )
    op.create_index(
        "ix_fx_rate_snapshots_trip_observed",
        "fx_rate_snapshots",
        ["trip_id", "observed_at_utc"],
        unique=False,
    )

    # 2. Exploring: CandidateRoute + MainStops + N-1 Transits + DayTrips + 4-Level CostLines.
    op.create_table(
        "candidate_routes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column(
            "notes",
            sa.String(length=2000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column(
            "is_anchor",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("total_days", sa.SmallInteger(), nullable=False),
        sa.Column(
            "expected_travelers",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "start_boundary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "end_boundary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "day_budget_contexts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "displaced_transits_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("source_plan_revision_id", sa.String(length=128), nullable=True),
        sa.Column(
            "version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(title) <> ''", name=op.f("ck_candidate_routes_title_non_blank")),
        sa.CheckConstraint(
            "total_days BETWEEN 1 AND 90", name=op.f("ck_candidate_routes_total_days_range")
        ),
        sa.CheckConstraint(
            "expected_travelers BETWEEN 1 AND 20",
            name=op.f("ck_candidate_routes_travelers_range"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_candidate_routes_version_positive")),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_routes_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_candidate_routes")),
    )
    op.create_index("ix_candidate_routes_owner", "candidate_routes", ["owner_account_id"])
    op.create_index(
        "uq_candidate_routes_trip_anchor",
        "candidate_routes",
        ["trip_id"],
        unique=True,
        postgresql_where=sa.text("is_anchor = true AND deleted_at IS NULL"),
    )
    op.create_index(
        "ix_candidate_routes_trip_active",
        "candidate_routes",
        ["trip_id", sa.literal_column("updated_at DESC"), "id"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "candidate_main_stops",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("stop_key", sa.String(length=64), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("city_code", sa.String(length=32), nullable=False),
        sa.Column("country_code", sa.CHAR(length=2), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("nights", sa.SmallInteger(), nullable=False),
        sa.Column("estimated_minor", sa.BigInteger(), nullable=True),
        sa.Column(
            "overlap_lodging_minor",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("spend_tier", sa.String(length=32), nullable=True),
        sa.Column(
            "notes",
            sa.String(length=1000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(stop_key) <> ''", name=op.f("ck_candidate_main_stops_stop_key_non_blank")
        ),
        sa.CheckConstraint(
            "position BETWEEN 0 AND 29", name=op.f("ck_candidate_main_stops_position_range")
        ),
        sa.CheckConstraint(
            "btrim(city_code) <> ''", name=op.f("ck_candidate_main_stops_city_code_non_blank")
        ),
        sa.CheckConstraint(
            "country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_candidate_main_stops_country_code_upper"),
        ),
        sa.CheckConstraint(
            "btrim(timezone) <> ''", name=op.f("ck_candidate_main_stops_timezone_non_blank")
        ),
        sa.CheckConstraint(
            "nights BETWEEN 0 AND 89", name=op.f("ck_candidate_main_stops_nights_range")
        ),
        sa.CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name=op.f("ck_candidate_main_stops_estimated_non_negative"),
        ),
        sa.CheckConstraint(
            "overlap_lodging_minor >= 0",
            name=op.f("ck_candidate_main_stops_overlap_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["route_id"],
            ["candidate_routes.id"],
            name=op.f("fk_candidate_main_stops_route_id_candidate_routes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_main_stops_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_candidate_main_stops")),
    )
    op.create_index("ix_candidate_main_stops_route", "candidate_main_stops", ["route_id"])
    op.create_index(
        "uq_candidate_main_stops_active_key",
        "candidate_main_stops",
        ["route_id", "stop_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_candidate_main_stops_active_pos",
        "candidate_main_stops",
        ["route_id", "position"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "candidate_transits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("transit_key", sa.String(length=64), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("from_stop_key", sa.String(length=64), nullable=False),
        sa.Column("to_stop_key", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'UNSPECIFIED'"),
            nullable=False,
        ),
        sa.Column(
            "options_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("selected_option_id", sa.String(length=64), nullable=True),
        sa.Column("estimated_minor", sa.BigInteger(), nullable=True),
        sa.Column("estimated_duration_minutes", sa.Integer(), nullable=True),
        sa.Column(
            "overnight_kind",
            sa.String(length=24),
            server_default=sa.text("'NONE'"),
            nullable=False,
        ),
        sa.Column(
            "overnight_nights",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "included_in_main_ticket",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(transit_key) <> ''", name=op.f("ck_candidate_transits_transit_key_non_blank")
        ),
        sa.CheckConstraint(
            "position BETWEEN 0 AND 28", name=op.f("ck_candidate_transits_position_range")
        ),
        sa.CheckConstraint(
            "btrim(from_stop_key) <> ''", name=op.f("ck_candidate_transits_from_stop_non_blank")
        ),
        sa.CheckConstraint(
            "btrim(to_stop_key) <> ''", name=op.f("ck_candidate_transits_to_stop_non_blank")
        ),
        sa.CheckConstraint(
            "status IN ('UNSPECIFIED', 'SPECIFIED')",
            name=op.f("ck_candidate_transits_status_valid"),
        ),
        sa.CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name=op.f("ck_candidate_transits_estimated_non_negative"),
        ),
        sa.CheckConstraint(
            "estimated_duration_minutes IS NULL OR estimated_duration_minutes >= 0",
            name=op.f("ck_candidate_transits_duration_non_negative"),
        ),
        sa.CheckConstraint(
            "overnight_kind IN ('NONE', 'ON_TRANSPORT', 'TRANSIT_LODGING')",
            name=op.f("ck_candidate_transits_overnight_kind_valid"),
        ),
        sa.CheckConstraint(
            "overnight_nights >= 0",
            name=op.f("ck_candidate_transits_overnight_nights_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["route_id"],
            ["candidate_routes.id"],
            name=op.f("fk_candidate_transits_route_id_candidate_routes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_transits_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_candidate_transits")),
    )
    op.create_index("ix_candidate_transits_route", "candidate_transits", ["route_id"])
    op.create_index(
        "uq_candidate_transits_active_key",
        "candidate_transits",
        ["route_id", "transit_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_candidate_transits_active_pos",
        "candidate_transits",
        ["route_id", "position"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "candidate_day_trips",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("day_trip_key", sa.String(length=64), nullable=False),
        sa.Column("base_stop_key", sa.String(length=64), nullable=False),
        sa.Column("city_code", sa.String(length=32), nullable=False),
        sa.Column("country_code", sa.CHAR(length=2), nullable=False),
        sa.Column("estimated_minor", sa.BigInteger(), nullable=True),
        sa.Column(
            "notes",
            sa.String(length=1000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(day_trip_key) <> ''",
            name=op.f("ck_candidate_day_trips_day_trip_key_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(base_stop_key) <> ''",
            name=op.f("ck_candidate_day_trips_base_stop_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(city_code) <> ''", name=op.f("ck_candidate_day_trips_city_code_non_blank")
        ),
        sa.CheckConstraint(
            "country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_candidate_day_trips_country_code_upper"),
        ),
        sa.CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name=op.f("ck_candidate_day_trips_estimated_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["route_id"],
            ["candidate_routes.id"],
            name=op.f("fk_candidate_day_trips_route_id_candidate_routes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_candidate_day_trips_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_candidate_day_trips")),
    )
    op.create_index("ix_candidate_day_trips_route", "candidate_day_trips", ["route_id"])
    op.create_index(
        "uq_candidate_day_trips_active_key",
        "candidate_day_trips",
        ["route_id", "day_trip_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "route_cost_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("line_key", sa.String(length=64), nullable=False),
        sa.Column("level", sa.String(length=32), nullable=False),
        sa.Column("source_ref_id", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("unit_basis", sa.String(length=32), nullable=False),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("unit_currency", sa.CHAR(length=3), nullable=False),
        sa.Column(
            "currency_registry_version",
            sa.String(length=32),
            server_default=sa.text("'iso4217-subset/v1'"),
            nullable=False,
        ),
        sa.Column("fx_snapshot_id", sa.Uuid(), nullable=False),
        sa.Column(
            "days_applied",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "nights_applied",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "room_capacity",
            sa.SmallInteger(),
            server_default=sa.text("2"),
            nullable=False,
        ),
        sa.Column(
            "vehicle_capacity",
            sa.SmallInteger(),
            server_default=sa.text("4"),
            nullable=False,
        ),
        sa.Column(
            "trips_count",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "included_in_main_ticket",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("country_code", sa.CHAR(length=2), nullable=True),
        sa.Column(
            "is_reentry_surcharge",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "notes",
            sa.String(length=1000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(line_key) <> ''", name=op.f("ck_route_cost_lines_line_key_non_blank")
        ),
        sa.CheckConstraint(
            f"level IN ({_COST_LEVELS_SQL})", name=op.f("ck_route_cost_lines_level_valid")
        ),
        sa.CheckConstraint(
            "btrim(source_ref_id) <> ''", name=op.f("ck_route_cost_lines_source_ref_non_blank")
        ),
        sa.CheckConstraint(
            f"category IN ({_COST_CATEGORIES_SQL})",
            name=op.f("ck_route_cost_lines_category_valid"),
        ),
        sa.CheckConstraint(
            f"unit_basis IN ({_UNIT_BASES_SQL})",
            name=op.f("ck_route_cost_lines_unit_basis_valid"),
        ),
        sa.CheckConstraint(
            "unit_amount_minor >= 0", name=op.f("ck_route_cost_lines_unit_amount_non_negative")
        ),
        sa.CheckConstraint(
            "unit_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_route_cost_lines_unit_currency_upper"),
        ),
        sa.CheckConstraint(
            "days_applied >= 1", name=op.f("ck_route_cost_lines_days_applied_positive")
        ),
        sa.CheckConstraint(
            "nights_applied >= 0", name=op.f("ck_route_cost_lines_nights_applied_non_negative")
        ),
        sa.CheckConstraint(
            "room_capacity >= 1", name=op.f("ck_route_cost_lines_room_capacity_positive")
        ),
        sa.CheckConstraint(
            "vehicle_capacity >= 1", name=op.f("ck_route_cost_lines_vehicle_capacity_positive")
        ),
        sa.CheckConstraint(
            "trips_count >= 1", name=op.f("ck_route_cost_lines_trips_count_positive")
        ),
        sa.CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_route_cost_lines_country_code_upper"),
        ),
        sa.ForeignKeyConstraint(
            ["fx_snapshot_id"],
            ["fx_rate_snapshots.id"],
            name=op.f("fk_route_cost_lines_fx_snapshot_id_fx_rate_snapshots"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["route_id"],
            ["candidate_routes.id"],
            name=op.f("fk_route_cost_lines_route_id_candidate_routes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_route_cost_lines_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_route_cost_lines")),
    )
    op.create_index("ix_route_cost_lines_route", "route_cost_lines", ["route_id"])
    op.create_index(
        "uq_route_cost_lines_active_key",
        "route_cost_lines",
        ["route_id", "line_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # 3. Planning: TripPlan + Legs + InterLegTransits + BoundaryTransits + DayTrips + NeedsReview.
    op.create_table(
        "trip_plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column(
            "plan_revision",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("plan_revision_id", sa.String(length=128), nullable=False),
        sa.Column(
            "rule_set_version",
            sa.String(length=32),
            server_default=sa.text("'route-rules/v1'"),
            nullable=False,
        ),
        sa.Column("total_days", sa.SmallInteger(), nullable=False),
        sa.Column(
            "expected_travelers",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "start_boundary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "end_boundary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "day_budget_contexts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "wishlist_place_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "bookings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "schedule_items_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("source_candidate_route_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("plan_revision >= 1", name=op.f("ck_trip_plans_plan_revision_positive")),
        sa.CheckConstraint(
            "btrim(plan_revision_id) <> ''",
            name=op.f("ck_trip_plans_plan_revision_id_non_blank"),
        ),
        sa.CheckConstraint(
            "total_days BETWEEN 1 AND 90", name=op.f("ck_trip_plans_total_days_range")
        ),
        sa.CheckConstraint(
            "expected_travelers BETWEEN 1 AND 20", name=op.f("ck_trip_plans_travelers_range")
        ),
        sa.ForeignKeyConstraint(
            ["source_candidate_route_id"],
            ["candidate_routes.id"],
            name=op.f("fk_trip_plans_source_candidate_route_id_candidate_routes"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_plans_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_plans")),
        sa.UniqueConstraint("trip_id", name="uq_trip_plans_trip_id"),
    )
    op.create_index("ix_trip_plans_owner", "trip_plans", ["owner_account_id"])

    op.create_table(
        "trip_legs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("leg_key", sa.String(length=64), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("city_code", sa.String(length=32), nullable=False),
        sa.Column("country_code", sa.CHAR(length=2), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("start_day", sa.SmallInteger(), nullable=False),
        sa.Column("end_day", sa.SmallInteger(), nullable=False),
        sa.Column("nights", sa.SmallInteger(), nullable=False),
        sa.Column(
            "started",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("estimated_minor", sa.BigInteger(), nullable=True),
        sa.Column("source_stop_key", sa.String(length=64), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(leg_key) <> ''", name=op.f("ck_trip_legs_leg_key_non_blank")),
        sa.CheckConstraint("position BETWEEN 0 AND 29", name=op.f("ck_trip_legs_position_range")),
        sa.CheckConstraint("btrim(city_code) <> ''", name=op.f("ck_trip_legs_city_code_non_blank")),
        sa.CheckConstraint(
            "country_code ~ '^[A-Z]{2}$'", name=op.f("ck_trip_legs_country_code_upper")
        ),
        sa.CheckConstraint("btrim(timezone) <> ''", name=op.f("ck_trip_legs_timezone_non_blank")),
        sa.CheckConstraint("start_day BETWEEN 1 AND 90", name=op.f("ck_trip_legs_start_day_range")),
        sa.CheckConstraint("end_day BETWEEN 1 AND 90", name=op.f("ck_trip_legs_end_day_range")),
        sa.CheckConstraint("end_day >= start_day", name=op.f("ck_trip_legs_day_order")),
        sa.CheckConstraint("nights BETWEEN 0 AND 89", name=op.f("ck_trip_legs_nights_range")),
        sa.CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name=op.f("ck_trip_legs_estimated_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["trip_plans.id"],
            name=op.f("fk_trip_legs_plan_id_trip_plans"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_legs_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_legs")),
    )
    op.create_index("ix_trip_legs_plan", "trip_legs", ["plan_id"])
    op.create_index(
        "uq_trip_legs_active_key",
        "trip_legs",
        ["plan_id", "leg_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_trip_legs_active_pos",
        "trip_legs",
        ["plan_id", "position"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "inter_leg_transits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("transit_key", sa.String(length=64), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("from_leg_key", sa.String(length=64), nullable=False),
        sa.Column("to_leg_key", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'UNSPECIFIED'"),
            nullable=False,
        ),
        sa.Column(
            "options_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("selected_option_id", sa.String(length=64), nullable=True),
        sa.Column(
            "overnight_kind",
            sa.String(length=24),
            server_default=sa.text("'NONE'"),
            nullable=False,
        ),
        sa.Column(
            "overnight_nights",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("departure_day", sa.SmallInteger(), nullable=True),
        sa.Column("departure_minute_of_day", sa.SmallInteger(), nullable=True),
        sa.Column(
            "started",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("estimated_minor", sa.BigInteger(), nullable=True),
        sa.Column("estimated_duration_minutes", sa.Integer(), nullable=True),
        sa.Column(
            "included_in_main_ticket",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(transit_key) <> ''", name=op.f("ck_inter_leg_transits_transit_key_non_blank")
        ),
        sa.CheckConstraint(
            "position BETWEEN 0 AND 28", name=op.f("ck_inter_leg_transits_position_range")
        ),
        sa.CheckConstraint(
            "btrim(from_leg_key) <> ''", name=op.f("ck_inter_leg_transits_from_leg_non_blank")
        ),
        sa.CheckConstraint(
            "btrim(to_leg_key) <> ''", name=op.f("ck_inter_leg_transits_to_leg_non_blank")
        ),
        sa.CheckConstraint(
            "status IN ('UNSPECIFIED', 'SPECIFIED')",
            name=op.f("ck_inter_leg_transits_status_valid"),
        ),
        sa.CheckConstraint(
            "overnight_kind IN ('NONE', 'ON_TRANSPORT', 'TRANSIT_LODGING')",
            name=op.f("ck_inter_leg_transits_overnight_kind_valid"),
        ),
        sa.CheckConstraint(
            "overnight_nights >= 0",
            name=op.f("ck_inter_leg_transits_overnight_nights_non_negative"),
        ),
        sa.CheckConstraint(
            "departure_day IS NULL OR departure_day BETWEEN 1 AND 90",
            name=op.f("ck_inter_leg_transits_departure_day_range"),
        ),
        sa.CheckConstraint(
            "departure_minute_of_day IS NULL OR departure_minute_of_day BETWEEN 0 AND 1439",
            name=op.f("ck_inter_leg_transits_departure_minute_range"),
        ),
        sa.CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name=op.f("ck_inter_leg_transits_estimated_non_negative"),
        ),
        sa.CheckConstraint(
            "estimated_duration_minutes IS NULL OR estimated_duration_minutes >= 0",
            name=op.f("ck_inter_leg_transits_duration_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["trip_plans.id"],
            name=op.f("fk_inter_leg_transits_plan_id_trip_plans"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_inter_leg_transits_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inter_leg_transits")),
    )
    op.create_index("ix_inter_leg_transits_plan", "inter_leg_transits", ["plan_id"])
    op.create_index(
        "uq_inter_leg_transits_active_key",
        "inter_leg_transits",
        ["plan_id", "transit_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_inter_leg_transits_active_pos",
        "inter_leg_transits",
        ["plan_id", "position"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "trip_boundary_transits",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("boundary_key", sa.String(length=64), nullable=False),
        sa.Column("boundary_kind", sa.String(length=8), nullable=False),
        sa.Column("from_location_code", sa.String(length=32), nullable=False),
        sa.Column("to_location_code", sa.String(length=32), nullable=False),
        sa.Column("leg_key", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'UNSPECIFIED'"),
            nullable=False,
        ),
        sa.Column(
            "options_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("selected_option_id", sa.String(length=64), nullable=True),
        sa.Column("departure_day", sa.SmallInteger(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(boundary_key) <> ''",
            name=op.f("ck_trip_boundary_transits_boundary_key_non_blank"),
        ),
        sa.CheckConstraint(
            "boundary_kind IN ('START', 'END')",
            name=op.f("ck_trip_boundary_transits_boundary_kind_valid"),
        ),
        sa.CheckConstraint(
            "btrim(from_location_code) <> ''",
            name=op.f("ck_trip_boundary_transits_from_location_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(to_location_code) <> ''",
            name=op.f("ck_trip_boundary_transits_to_location_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(leg_key) <> ''", name=op.f("ck_trip_boundary_transits_leg_key_non_blank")
        ),
        sa.CheckConstraint(
            "status IN ('UNSPECIFIED', 'SPECIFIED')",
            name=op.f("ck_trip_boundary_transits_status_valid"),
        ),
        sa.CheckConstraint(
            "departure_day IS NULL OR departure_day BETWEEN 1 AND 90",
            name=op.f("ck_trip_boundary_transits_departure_day_range"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["trip_plans.id"],
            name=op.f("fk_trip_boundary_transits_plan_id_trip_plans"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_boundary_transits_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_boundary_transits")),
    )
    op.create_index("ix_trip_boundary_transits_plan", "trip_boundary_transits", ["plan_id"])
    op.create_index(
        "uq_trip_boundary_transits_active_key",
        "trip_boundary_transits",
        ["plan_id", "boundary_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_trip_boundary_transits_active_kind",
        "trip_boundary_transits",
        ["plan_id", "boundary_kind"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "day_trip_destinations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("day_trip_key", sa.String(length=64), nullable=False),
        sa.Column("base_leg_key", sa.String(length=64), nullable=False),
        sa.Column("city_code", sa.String(length=32), nullable=False),
        sa.Column("country_code", sa.CHAR(length=2), nullable=False),
        sa.Column("scheduled_day", sa.SmallInteger(), nullable=True),
        sa.Column("return_minute_of_day", sa.SmallInteger(), nullable=True),
        sa.Column(
            "place_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("estimated_minor", sa.BigInteger(), nullable=True),
        sa.Column(
            "notes",
            sa.String(length=1000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(day_trip_key) <> ''",
            name=op.f("ck_day_trip_destinations_day_trip_key_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(base_leg_key) <> ''",
            name=op.f("ck_day_trip_destinations_base_leg_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(city_code) <> ''", name=op.f("ck_day_trip_destinations_city_code_non_blank")
        ),
        sa.CheckConstraint(
            "country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_day_trip_destinations_country_code_upper"),
        ),
        sa.CheckConstraint(
            "scheduled_day IS NULL OR scheduled_day BETWEEN 1 AND 90",
            name=op.f("ck_day_trip_destinations_scheduled_day_range"),
        ),
        sa.CheckConstraint(
            "return_minute_of_day IS NULL OR return_minute_of_day BETWEEN 0 AND 1439",
            name=op.f("ck_day_trip_destinations_return_minute_range"),
        ),
        sa.CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name=op.f("ck_day_trip_destinations_estimated_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["trip_plans.id"],
            name=op.f("fk_day_trip_destinations_plan_id_trip_plans"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_day_trip_destinations_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_day_trip_destinations")),
    )
    op.create_index("ix_day_trip_destinations_plan", "day_trip_destinations", ["plan_id"])
    op.create_index(
        "uq_day_trip_destinations_active_key",
        "day_trip_destinations",
        ["plan_id", "day_trip_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "needs_review_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("entry_key", sa.String(length=96), nullable=False),
        sa.Column("source_kind", sa.String(length=24), nullable=False),
        sa.Column("source_id", sa.String(length=96), nullable=False),
        sa.Column("reason", sa.String(length=128), nullable=False),
        sa.Column("original_target_id", sa.String(length=96), nullable=False),
        sa.Column(
            "resolution_status",
            sa.String(length=16),
            server_default=sa.text("'OPEN'"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(entry_key) <> ''", name=op.f("ck_needs_review_entries_entry_key_non_blank")
        ),
        sa.CheckConstraint(
            "source_kind IN ('HARD_BOOKING', 'BOOKING', 'TRANSIT', 'DAY_TRIP', 'SCHEDULE_ITEM')",
            name=op.f("ck_needs_review_entries_source_kind_valid"),
        ),
        sa.CheckConstraint(
            "btrim(source_id) <> ''", name=op.f("ck_needs_review_entries_source_id_non_blank")
        ),
        sa.CheckConstraint(
            "btrim(reason) <> ''", name=op.f("ck_needs_review_entries_reason_non_blank")
        ),
        sa.CheckConstraint(
            "btrim(original_target_id) <> ''",
            name=op.f("ck_needs_review_entries_original_target_non_blank"),
        ),
        sa.CheckConstraint(
            "resolution_status IN ('OPEN', 'RESOLVED')",
            name=op.f("ck_needs_review_entries_resolution_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["trip_plans.id"],
            name=op.f("fk_needs_review_entries_plan_id_trip_plans"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_needs_review_entries_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_needs_review_entries")),
        sa.UniqueConstraint("plan_id", "entry_key", name="uq_needs_review_entries_plan_key"),
    )
    op.create_index(
        "ix_needs_review_entries_plan",
        "needs_review_entries",
        ["plan_id", "resolution_status"],
    )

    # 4. Finance (R1.1 slice): TripBudgetState + ForecastRevisionSnapshots + BudgetEstimateItems.
    op.create_table(
        "trip_budget_states",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("trip_currency", sa.CHAR(length=3), nullable=False),
        sa.Column(
            "currency_registry_version",
            sa.String(length=32),
            server_default=sa.text("'iso4217-subset/v1'"),
            nullable=False,
        ),
        sa.Column(
            "initial_target_budget_status",
            sa.String(length=16),
            server_default=sa.text("'UNSET'"),
            nullable=False,
        ),
        sa.Column("initial_target_budget_minor", sa.BigInteger(), nullable=True),
        sa.Column("baseline_set_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("baseline_source_revision", sa.Integer(), nullable=True),
        sa.Column(
            "forecast_revision",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "trip_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_trip_budget_states_trip_currency_upper"),
        ),
        sa.CheckConstraint(
            "initial_target_budget_status IN ('UNSET', 'SET')",
            name=op.f("ck_trip_budget_states_baseline_status_valid"),
        ),
        sa.CheckConstraint(
            "(initial_target_budget_status = 'UNSET' AND initial_target_budget_minor IS NULL "
            "AND baseline_set_at_utc IS NULL AND baseline_source_revision IS NULL) OR "
            "(initial_target_budget_status = 'SET' AND initial_target_budget_minor IS NOT NULL "
            "AND initial_target_budget_minor >= 0 AND baseline_set_at_utc IS NOT NULL)",
            name=op.f("ck_trip_budget_states_baseline_state_invariants"),
        ),
        sa.CheckConstraint(
            "forecast_revision >= 1",
            name=op.f("ck_trip_budget_states_forecast_revision_positive"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_trip_budget_states_version_positive")),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_budget_states_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_budget_states")),
        sa.UniqueConstraint("trip_id", name="uq_trip_budget_states_trip_id"),
    )
    op.create_index("ix_trip_budget_states_owner", "trip_budget_states", ["owner_account_id"])

    op.create_table(
        "forecast_revision_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("budget_state_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("recorded_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(length=160), nullable=False),
        sa.Column("forecast_total_minor", sa.BigInteger(), nullable=False),
        sa.Column("unbooked_estimates_minor", sa.BigInteger(), nullable=False),
        sa.Column("confirmed_bookings_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "revision >= 1", name=op.f("ck_forecast_revision_snapshots_revision_positive")
        ),
        sa.CheckConstraint(
            "btrim(reason) <> ''", name=op.f("ck_forecast_revision_snapshots_reason_non_blank")
        ),
        sa.CheckConstraint(
            "forecast_total_minor >= 0",
            name=op.f("ck_forecast_revision_snapshots_forecast_total_non_negative"),
        ),
        sa.CheckConstraint(
            "unbooked_estimates_minor >= 0",
            name=op.f("ck_forecast_revision_snapshots_unbooked_non_negative"),
        ),
        sa.CheckConstraint(
            "confirmed_bookings_minor >= 0",
            name=op.f("ck_forecast_revision_snapshots_confirmed_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["budget_state_id"],
            ["trip_budget_states.id"],
            name=op.f("fk_forecast_revision_snapshots_budget_state_id_trip_budget_states"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_forecast_revision_snapshots_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_revision_snapshots")),
        sa.UniqueConstraint(
            "budget_state_id",
            "revision",
            name="uq_forecast_revision_snapshots_budget_rev",
        ),
    )
    op.create_index(
        "ix_forecast_revision_snapshots_trip",
        "forecast_revision_snapshots",
        ["trip_id", "revision"],
    )

    op.create_table(
        "budget_estimate_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("budget_state_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("estimate_key", sa.String(length=64), nullable=False),
        sa.Column("level", sa.String(length=32), nullable=False),
        sa.Column("source_ref_id", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column(
            "unit_basis",
            sa.String(length=32),
            server_default=sa.text("'GROUP_FLAT'"),
            nullable=False,
        ),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "days_applied",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "nights_applied",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "room_capacity",
            sa.SmallInteger(),
            server_default=sa.text("2"),
            nullable=False,
        ),
        sa.Column(
            "vehicle_capacity",
            sa.SmallInteger(),
            server_default=sa.text("4"),
            nullable=False,
        ),
        sa.Column(
            "trips_count",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("source_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("source_currency", sa.CHAR(length=3), nullable=False),
        sa.Column("converted_trip_minor", sa.BigInteger(), nullable=False),
        sa.Column("trip_currency", sa.CHAR(length=3), nullable=False),
        sa.Column(
            "currency_registry_version",
            sa.String(length=32),
            server_default=sa.text("'iso4217-subset/v1'"),
            nullable=False,
        ),
        sa.Column("fx_snapshot_id", sa.Uuid(), nullable=False),
        sa.Column(
            "included_in_main_ticket",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("country_code", sa.CHAR(length=2), nullable=True),
        sa.Column(
            "is_reentry_surcharge",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "notes",
            sa.String(length=1000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(estimate_key) <> ''",
            name=op.f("ck_budget_estimate_items_estimate_key_non_blank"),
        ),
        sa.CheckConstraint(
            f"level IN ({_COST_LEVELS_SQL})", name=op.f("ck_budget_estimate_items_level_valid")
        ),
        sa.CheckConstraint(
            "btrim(source_ref_id) <> ''",
            name=op.f("ck_budget_estimate_items_source_ref_non_blank"),
        ),
        sa.CheckConstraint(
            f"category IN ({_COST_CATEGORIES_SQL})",
            name=op.f("ck_budget_estimate_items_category_valid"),
        ),
        sa.CheckConstraint(
            f"unit_basis IN ({_UNIT_BASES_SQL})",
            name=op.f("ck_budget_estimate_items_unit_basis_valid"),
        ),
        sa.CheckConstraint(
            "unit_amount_minor >= 0",
            name=op.f("ck_budget_estimate_items_unit_amount_non_negative"),
        ),
        sa.CheckConstraint(
            "days_applied >= 1",
            name=op.f("ck_budget_estimate_items_days_applied_positive"),
        ),
        sa.CheckConstraint(
            "nights_applied >= 0",
            name=op.f("ck_budget_estimate_items_nights_applied_non_negative"),
        ),
        sa.CheckConstraint(
            "room_capacity >= 1",
            name=op.f("ck_budget_estimate_items_room_capacity_positive"),
        ),
        sa.CheckConstraint(
            "vehicle_capacity >= 1",
            name=op.f("ck_budget_estimate_items_vehicle_capacity_positive"),
        ),
        sa.CheckConstraint(
            "trips_count >= 1",
            name=op.f("ck_budget_estimate_items_trips_count_positive"),
        ),
        sa.CheckConstraint(
            "source_amount_minor >= 0",
            name=op.f("ck_budget_estimate_items_source_amount_non_negative"),
        ),
        sa.CheckConstraint(
            "source_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_budget_estimate_items_source_currency_upper"),
        ),
        sa.CheckConstraint(
            "converted_trip_minor >= 0",
            name=op.f("ck_budget_estimate_items_converted_amount_non_negative"),
        ),
        sa.CheckConstraint(
            "trip_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_budget_estimate_items_trip_currency_upper"),
        ),
        sa.CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_budget_estimate_items_country_code_upper"),
        ),
        sa.CheckConstraint(
            "level <> 'COUNTRY_VISA' OR country_code IS NOT NULL",
            name=op.f("ck_budget_estimate_items_visa_country_required"),
        ),
        sa.ForeignKeyConstraint(
            ["budget_state_id"],
            ["trip_budget_states.id"],
            name=op.f("fk_budget_estimate_items_budget_state_id_trip_budget_states"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["fx_snapshot_id"],
            ["fx_rate_snapshots.id"],
            name=op.f("fk_budget_estimate_items_fx_snapshot_id_fx_rate_snapshots"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_budget_estimate_items_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_budget_estimate_items")),
    )
    op.create_index("ix_budget_estimate_items_budget", "budget_estimate_items", ["budget_state_id"])
    op.create_index(
        "uq_budget_estimate_items_active_key",
        "budget_estimate_items",
        ["budget_state_id", "estimate_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # 5. Expand public.sync_changes entity_type allowlist for v2 sync.
    op.drop_constraint(op.f("ck_sync_changes_entity_type"), "sync_changes", type_="check")
    op.create_check_constraint(
        op.f("ck_sync_changes_entity_type"),
        "sync_changes",
        "entity_type IN ('trip', 'candidate_route', 'trip_plan', "
        "'trip_budget', 'place', 'wishlist_item')",
    )

    # 6. Strict REVOKE PUBLIC, ENABLE ROW LEVEL SECURITY, least-privilege tp_app grants
    # (ZERO DELETE on all 15 tables; append-only SELECT+INSERT on fx & forecast snapshots),
    # and depth-1 acyclic RLS policies (<table> -> trip_memberships -> empty set).
    for tbl in _ALL_R1_1_TABLES:
        op.execute(sa.text(f"REVOKE ALL ON TABLE public.{tbl} FROM PUBLIC;"))
        op.execute(sa.text(f"ALTER TABLE public.{tbl} ENABLE ROW LEVEL SECURITY;"))

    rls_statements: list[str] = []
    for tbl in _APPEND_ONLY_TABLES:
        pred = _rls_membership_predicate(tbl)
        rls_statements.append(
            f"""
            REVOKE ALL ON TABLE public.{tbl} FROM tp_app;
            GRANT SELECT, INSERT ON TABLE public.{tbl} TO tp_app;
            CREATE POLICY {tbl}_owner_select ON public.{tbl}
                FOR SELECT TO tp_app
                USING ({pred});
            CREATE POLICY {tbl}_owner_insert ON public.{tbl}
                FOR INSERT TO tp_app
                WITH CHECK ({pred});
            """
        )

    for tbl in _MUTABLE_R1_1_TABLES:
        pred = _rls_membership_predicate(tbl)
        rls_statements.append(
            f"""
            REVOKE ALL ON TABLE public.{tbl} FROM tp_app;
            GRANT SELECT, INSERT, UPDATE ON TABLE public.{tbl} TO tp_app;
            CREATE POLICY {tbl}_owner_select ON public.{tbl}
                FOR SELECT TO tp_app
                USING ({pred});
            CREATE POLICY {tbl}_owner_insert ON public.{tbl}
                FOR INSERT TO tp_app
                WITH CHECK ({pred});
            CREATE POLICY {tbl}_owner_update ON public.{tbl}
                FOR UPDATE TO tp_app
                USING ({pred})
                WITH CHECK ({pred});
            """
        )

    rls_body = "\n".join(rls_statements)
    rls_ddl = (
        "DO $$\n"  # noqa: S608
        "BEGIN\n"
        "    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN\n"
        f"{rls_body}\n"
        "    END IF;\n"
        "END\n"
        "$$;"
    )
    op.execute(sa.text(rls_ddl))


def downgrade() -> None:
    # 1. Reconcile populated v2 change-log and R1.1 idempotency metadata before restoring the
    #    R1.0 trip-only check constraint, preserving all R1.0 trip/account rows verbatim.
    op.execute(sa.text("DELETE FROM public.sync_changes WHERE entity_type <> 'trip';"))
    op.execute(
        sa.text(
            """
            DELETE FROM public.idempotency_records
            WHERE command_type LIKE 'route.%'
               OR command_type LIKE 'budget.%'
               OR command_type LIKE 'plan.%'
               OR command_type LIKE 'place.%'
               OR command_type LIKE 'wishlist.%'
               OR command_type IN (
                    'trip.finalize_route',
                    'trip.start_known_route',
                    'trip.return_to_exploring'
               )
               OR (
                    response_payload IS NOT NULL
                    AND (
                        (
                            response_payload ? 'entity_type'
                            AND response_payload->>'entity_type' <> 'trip'
                        )
                        OR (
                            response_payload ? 'affected_entities'
                            AND jsonb_typeof(response_payload->'affected_entities') = 'array'
                            AND EXISTS (
                                SELECT 1
                                FROM jsonb_array_elements(response_payload->'affected_entities')
                                    AS elem
                                WHERE elem->>'entity_type' <> 'trip'
                            )
                        )
                    )
               );
            """
        )
    )

    # 2. Restore R1.0 sync_changes entity_type constraint.
    op.drop_constraint(op.f("ck_sync_changes_entity_type"), "sync_changes", type_="check")
    op.create_check_constraint(
        op.f("ck_sync_changes_entity_type"),
        "sync_changes",
        "entity_type IN ('trip')",
    )

    # 3. Drop all RLS policies before dropping tables.
    for tbl in reversed(_MUTABLE_R1_1_TABLES):
        for suffix in ("owner_update", "owner_insert", "owner_select"):
            op.execute(sa.text(f"DROP POLICY IF EXISTS {tbl}_{suffix} ON public.{tbl};"))
    for tbl in reversed(_APPEND_ONLY_TABLES):
        for suffix in ("owner_insert", "owner_select"):
            op.execute(sa.text(f"DROP POLICY IF EXISTS {tbl}_{suffix} ON public.{tbl};"))

    # 3. Drop tables in strict reverse foreign-key dependency order.
    op.drop_index(
        "uq_budget_estimate_items_active_key",
        table_name="budget_estimate_items",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_budget_estimate_items_budget", table_name="budget_estimate_items")
    op.drop_table("budget_estimate_items")

    op.drop_index(
        "ix_forecast_revision_snapshots_trip",
        table_name="forecast_revision_snapshots",
    )
    op.drop_table("forecast_revision_snapshots")

    op.drop_index("ix_trip_budget_states_owner", table_name="trip_budget_states")
    op.drop_table("trip_budget_states")

    op.drop_index("ix_needs_review_entries_plan", table_name="needs_review_entries")
    op.drop_table("needs_review_entries")

    op.drop_index(
        "uq_day_trip_destinations_active_key",
        table_name="day_trip_destinations",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_day_trip_destinations_plan", table_name="day_trip_destinations")
    op.drop_table("day_trip_destinations")

    op.drop_index(
        "uq_trip_boundary_transits_active_kind",
        table_name="trip_boundary_transits",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_trip_boundary_transits_active_key",
        table_name="trip_boundary_transits",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_trip_boundary_transits_plan", table_name="trip_boundary_transits")
    op.drop_table("trip_boundary_transits")

    op.drop_index(
        "uq_inter_leg_transits_active_pos",
        table_name="inter_leg_transits",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_inter_leg_transits_active_key",
        table_name="inter_leg_transits",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_inter_leg_transits_plan", table_name="inter_leg_transits")
    op.drop_table("inter_leg_transits")

    op.drop_index(
        "uq_trip_legs_active_pos",
        table_name="trip_legs",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_trip_legs_active_key",
        table_name="trip_legs",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_trip_legs_plan", table_name="trip_legs")
    op.drop_table("trip_legs")

    op.drop_index("ix_trip_plans_owner", table_name="trip_plans")
    op.drop_table("trip_plans")

    op.drop_index(
        "uq_route_cost_lines_active_key",
        table_name="route_cost_lines",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_route_cost_lines_route", table_name="route_cost_lines")
    op.drop_table("route_cost_lines")

    op.drop_index(
        "uq_candidate_day_trips_active_key",
        table_name="candidate_day_trips",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_candidate_day_trips_route", table_name="candidate_day_trips")
    op.drop_table("candidate_day_trips")

    op.drop_index(
        "uq_candidate_transits_active_pos",
        table_name="candidate_transits",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_candidate_transits_active_key",
        table_name="candidate_transits",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_candidate_transits_route", table_name="candidate_transits")
    op.drop_table("candidate_transits")

    op.drop_index(
        "uq_candidate_main_stops_active_pos",
        table_name="candidate_main_stops",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_candidate_main_stops_active_key",
        table_name="candidate_main_stops",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_candidate_main_stops_route", table_name="candidate_main_stops")
    op.drop_table("candidate_main_stops")

    op.drop_index(
        "ix_candidate_routes_trip_active",
        table_name="candidate_routes",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_candidate_routes_trip_anchor",
        table_name="candidate_routes",
        postgresql_where=sa.text("is_anchor = true AND deleted_at IS NULL"),
    )
    op.drop_index("ix_candidate_routes_owner", table_name="candidate_routes")
    op.drop_table("candidate_routes")

    op.drop_index("ix_fx_rate_snapshots_trip_observed", table_name="fx_rate_snapshots")
    op.drop_table("fx_rate_snapshots")
