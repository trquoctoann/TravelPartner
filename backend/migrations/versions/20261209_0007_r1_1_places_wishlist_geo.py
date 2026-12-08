"""Add places, trip_wishlist_items, and map_provider_cache with PostGIS GiST & RLS.

Revision ID: 20261209_0007
Revises: 20261208_0006
Create Date: 2026-12-09 09:00:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from travel_partner.modules.places.infrastructure.geo import EwkbPointType

revision: str = "20261209_0007"
down_revision: str | Sequence[str] | None = "20261208_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_PLACES_RLS_PREDICATE = (
    "owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid"
)
_WISHLIST_RLS_PREDICATE = (
    "owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "
    "AND EXISTS ("
    "SELECT 1 FROM public.trip_memberships tm "
    "WHERE tm.scope_id = trip_wishlist_items.scope_id "
    "AND tm.trip_id = trip_wishlist_items.trip_id "
    "AND tm.account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "
    "AND tm.status = 'ACTIVE'"
    ")"
)


def upgrade() -> None:
    # 1. Account-owned Place snapshots (verified provider or private Unverified manual).
    op.create_table(
        "places",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("native_name", sa.String(length=200), nullable=True),
        sa.Column("normalized_name", sa.String(length=240), nullable=False),
        sa.Column("city", sa.String(length=120), nullable=False),
        sa.Column("city_key", sa.String(length=160), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=False),
        sa.Column("iana_timezone", sa.String(length=64), nullable=False),
        sa.Column(
            "address",
            sa.String(length=400),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column(
            "category",
            sa.String(length=64),
            server_default=sa.text("'general'"),
            nullable=False,
        ),
        sa.Column("latitude", sa.Double(), nullable=True),
        sa.Column("longitude", sa.Double(), nullable=True),
        sa.Column("location", EwkbPointType(), nullable=True),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_ref", sa.String(length=128), nullable=True),
        sa.Column(
            "attribution_text",
            sa.String(length=240),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column(
            "is_verified",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "opening_hours_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "observed_at_utc",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "notes",
            sa.String(length=2000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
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
            "btrim(display_name) <> ''",
            name=op.f("ck_places_display_name_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(normalized_name) <> ''",
            name=op.f("ck_places_normalized_name_non_blank"),
        ),
        sa.CheckConstraint("btrim(city) <> ''", name=op.f("ck_places_city_non_blank")),
        sa.CheckConstraint("btrim(city_key) <> ''", name=op.f("ck_places_city_key_non_blank")),
        sa.CheckConstraint(
            "country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_places_country_code_upper"),
        ),
        sa.CheckConstraint(
            "btrim(iana_timezone) <> ''",
            name=op.f("ck_places_iana_timezone_non_blank"),
        ),
        sa.CheckConstraint(
            "latitude IS NULL OR (latitude >= -90.0 AND latitude <= 90.0)",
            name=op.f("ck_places_latitude_wgs84"),
        ),
        sa.CheckConstraint(
            "longitude IS NULL OR (longitude >= -180.0 AND longitude <= 180.0)",
            name=op.f("ck_places_longitude_wgs84"),
        ),
        sa.CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)",
            name=op.f("ck_places_lat_lon_pair_consistent"),
        ),
        sa.CheckConstraint(
            "(latitude IS NULL) = (location IS NULL)",
            name=op.f("ck_places_coords_location_consistent"),
        ),
        sa.CheckConstraint(
            "source_type IN ('PROVIDER_GEOAPIFY', 'PROVIDER_PHOTON', 'PROVIDER_NOMINATIM', "
            "'MANUAL_USER', 'MANUAL_OVERRIDE')",
            name=op.f("ck_places_source_type_allowed"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_places_version_positive")),
        sa.ForeignKeyConstraint(
            ["owner_account_id"],
            ["accounts.id"],
            name=op.f("fk_places_owner_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_places")),
    )
    op.create_index("ix_places_owner", "places", ["owner_account_id"])
    op.create_index(
        "ix_places_owner_city",
        "places",
        ["owner_account_id", "city_key"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_places_owner_source",
        "places",
        ["owner_account_id", "source_type", "source_ref"],
        postgresql_where=sa.text("source_ref IS NOT NULL AND deleted_at IS NULL"),
    )
    op.create_index(
        "ix_places_location_gist",
        "places",
        ["location"],
        postgresql_using="gist",
    )

    # 2. Trip-scoped Wishlist items (shared per city across repeated-city legs).
    op.create_table(
        "trip_wishlist_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("place_id", sa.Uuid(), nullable=False),
        sa.Column("city_key", sa.String(length=160), nullable=False),
        sa.Column(
            "priority",
            sa.String(length=16),
            server_default=sa.text("'MUST_GO'"),
            nullable=False,
        ),
        sa.Column(
            "leg_assignments_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "opening_hours_override_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "notes",
            sa.String(length=2000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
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
            "btrim(city_key) <> ''",
            name=op.f("ck_trip_wishlist_items_city_key_non_blank"),
        ),
        sa.CheckConstraint(
            "priority IN ('MUST_GO', 'BACKUP')",
            name=op.f("ck_trip_wishlist_items_priority_allowed"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_trip_wishlist_items_version_positive")),
        sa.ForeignKeyConstraint(
            ["place_id"],
            ["places.id"],
            name=op.f("fk_trip_wishlist_items_place_id_places"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_wishlist_items_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_wishlist_items")),
    )
    op.create_index(
        "ix_trip_wishlist_items_trip_city",
        "trip_wishlist_items",
        ["trip_id", "city_key"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "uq_trip_wishlist_items_active_trip_place",
        "trip_wishlist_items",
        ["trip_id", "place_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # 3. Strictly non-PII server-side map/routing provider TTL cache.
    op.create_table(
        "map_provider_cache",
        sa.Column("cache_key", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("operation", sa.String(length=32), nullable=False),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "cached_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "btrim(cache_key) <> ''",
            name=op.f("ck_map_provider_cache_cache_key_non_blank"),
        ),
        sa.CheckConstraint(
            "btrim(provider) <> ''",
            name=op.f("ck_map_provider_cache_provider_non_blank"),
        ),
        sa.CheckConstraint(
            "operation IN ('search', 'reverse', 'route')",
            name=op.f("ck_map_provider_cache_operation_allowed"),
        ),
        sa.CheckConstraint(
            "expires_at > cached_at",
            name=op.f("ck_map_provider_cache_expires_after_cached"),
        ),
        sa.PrimaryKeyConstraint("cache_key", name=op.f("pk_map_provider_cache")),
    )
    op.create_index("ix_map_provider_cache_expires", "map_provider_cache", ["expires_at"])

    # 4. Strict REVOKE PUBLIC, ENABLE ROW LEVEL SECURITY, least-privilege tp_app grants,
    #    owner-only RLS on places (`BR-03.7`/`AC-03.10`), and acyclic membership RLS on wishlist.
    for tbl in ("places", "trip_wishlist_items", "map_provider_cache"):
        op.execute(sa.text(f"REVOKE ALL ON TABLE public.{tbl} FROM PUBLIC;"))

    op.execute(sa.text("ALTER TABLE public.places ENABLE ROW LEVEL SECURITY;"))
    op.execute(sa.text("ALTER TABLE public.trip_wishlist_items ENABLE ROW LEVEL SECURITY;"))

    places_pred = _PLACES_RLS_PREDICATE
    wishlist_pred = _WISHLIST_RLS_PREDICATE

    rls_ddl = (
        "DO $$\n"  # noqa: S608
        "BEGIN\n"
        "    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN\n"
        "        REVOKE ALL ON TABLE public.places FROM tp_app;\n"
        "        GRANT SELECT, INSERT, UPDATE ON TABLE public.places TO tp_app;\n"
        "        CREATE POLICY places_owner_select ON public.places\n"
        f"            FOR SELECT TO tp_app USING ({places_pred});\n"
        "        CREATE POLICY places_owner_insert ON public.places\n"
        f"            FOR INSERT TO tp_app WITH CHECK ({places_pred});\n"
        "        CREATE POLICY places_owner_update ON public.places\n"
        f"            FOR UPDATE TO tp_app USING ({places_pred}) WITH CHECK ({places_pred});\n"
        "        REVOKE ALL ON TABLE public.trip_wishlist_items FROM tp_app;\n"
        "        GRANT SELECT, INSERT, UPDATE ON TABLE public.trip_wishlist_items TO tp_app;\n"
        "        CREATE POLICY trip_wishlist_items_owner_select ON public.trip_wishlist_items\n"
        f"            FOR SELECT TO tp_app USING ({wishlist_pred});\n"
        "        CREATE POLICY trip_wishlist_items_owner_insert ON public.trip_wishlist_items\n"
        f"            FOR INSERT TO tp_app WITH CHECK ({wishlist_pred});\n"
        "        CREATE POLICY trip_wishlist_items_owner_update ON public.trip_wishlist_items\n"
        "            FOR UPDATE TO tp_app\n"
        f"            USING ({wishlist_pred}) WITH CHECK ({wishlist_pred});\n"
        "        REVOKE ALL ON TABLE public.map_provider_cache FROM tp_app;\n"
        "        GRANT SELECT, INSERT, UPDATE, DELETE\n"
        "            ON TABLE public.map_provider_cache TO tp_app;\n"
        "    END IF;\n"
        "END\n"
        "$$;"
    )
    op.execute(sa.text(rls_ddl))


def downgrade() -> None:
    # 1. Clean up B4 sync/idempotency metadata if rolling back from a populated DB.
    op.execute(
        sa.text("DELETE FROM public.sync_changes WHERE entity_type IN ('place', 'wishlist_item');")
    )
    op.execute(
        sa.text(
            """
            DELETE FROM public.idempotency_records
            WHERE command_type LIKE 'place.%'
               OR command_type LIKE 'wishlist.%';
            """
        )
    )

    # 2. Drop RLS policies before dropping tables.
    for suffix in ("owner_update", "owner_insert", "owner_select"):
        op.execute(
            sa.text(
                f"DROP POLICY IF EXISTS trip_wishlist_items_{suffix} ON public.trip_wishlist_items;"
            )
        )
    for suffix in ("owner_update", "owner_insert", "owner_select"):
        op.execute(sa.text(f"DROP POLICY IF EXISTS places_{suffix} ON public.places;"))

    # 3. Drop tables and indexes in reverse FK dependency order.
    op.drop_index("ix_map_provider_cache_expires", table_name="map_provider_cache")
    op.drop_table("map_provider_cache")

    op.drop_index(
        "uq_trip_wishlist_items_active_trip_place",
        table_name="trip_wishlist_items",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "ix_trip_wishlist_items_trip_city",
        table_name="trip_wishlist_items",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("trip_wishlist_items")

    op.drop_index("ix_places_location_gist", table_name="places", postgresql_using="gist")
    op.drop_index(
        "ix_places_owner_source",
        table_name="places",
        postgresql_where=sa.text("source_ref IS NOT NULL AND deleted_at IS NULL"),
    )
    op.drop_index(
        "ix_places_owner_city",
        table_name="places",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_places_owner", table_name="places")
    op.drop_table("places")
