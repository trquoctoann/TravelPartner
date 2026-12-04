"""Create solo trips, memberships, sync changes, entitlement events, and watermarks.

Revision ID: 20261204_0004
Revises: 20261204_0003
Create Date: 2026-12-04 11:00:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from travel_partner.modules.sync.infrastructure.models import Xid8Type

revision: str = "20261204_0004"
down_revision: str | Sequence[str] | None = "20261204_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trips",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column(
            "mode",
            sa.String(length=16),
            server_default=sa.text("'SOLO'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'EXPLORING'"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("destination_summary", sa.String(length=160), nullable=False),
        sa.Column(
            "notes",
            sa.String(length=2000),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column(
            "base_currency",
            sa.CHAR(length=3),
            server_default=sa.text("'USD'"),
            nullable=False,
        ),
        sa.Column(
            "currency_registry_version",
            sa.String(length=32),
            server_default=sa.text("'iso4217-subset/v1'"),
            nullable=False,
        ),
        sa.Column(
            "expected_travelers",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("start_timezone", sa.String(length=64), nullable=True),
        sa.Column("end_timezone", sa.String(length=64), nullable=True),
        sa.Column("start_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_at_utc", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "scope_id = ('trip:' || id::text)",
            name=op.f("ck_trips_scope_format"),
        ),
        sa.CheckConstraint("mode = 'SOLO'", name=op.f("ck_trips_mode_r1")),
        sa.CheckConstraint(
            "status IN ('EXPLORING', 'PLANNING', 'ACTIVE', 'COMPLETED', 'CANCELLED', 'ARCHIVED')",
            name=op.f("ck_trips_status_valid"),
        ),
        sa.CheckConstraint("btrim(title) <> ''", name=op.f("ck_trips_title_non_blank")),
        sa.CheckConstraint(
            "btrim(destination_summary) <> ''",
            name=op.f("ck_trips_dest_non_blank"),
        ),
        sa.CheckConstraint(
            "base_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_trips_currency_upper"),
        ),
        sa.CheckConstraint(
            "expected_travelers BETWEEN 1 AND 20",
            name=op.f("ck_trips_travelers_range"),
        ),
        sa.CheckConstraint(
            "start_at_utc IS NULL OR end_at_utc IS NULL OR end_at_utc >= start_at_utc",
            name=op.f("ck_trips_boundary_order"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_trips_version_positive")),
        sa.CheckConstraint(
            "NOT (status = 'ACTIVE' AND deleted_at IS NOT NULL)",
            name=op.f("ck_trips_no_delete_while_active"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_account_id"],
            ["accounts.id"],
            name=op.f("fk_trips_owner_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trips")),
        sa.UniqueConstraint("scope_id", name="uq_trips_scope_id"),
        sa.UniqueConstraint(
            "id",
            "scope_id",
            "owner_account_id",
            name="uq_trips_id_scope_owner",
        ),
    )
    op.create_index("ix_trips_owner_all", "trips", ["owner_account_id"], unique=False)
    op.create_index(
        "ix_trips_owner_updated",
        "trips",
        ["owner_account_id", sa.literal_column("updated_at DESC"), "id"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "trip_memberships",
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column(
            "role",
            sa.String(length=16),
            server_default=sa.text("'OWNER'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'ACTIVE'"),
            nullable=False,
        ),
        sa.Column(
            "scope_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "key_epoch",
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
        sa.CheckConstraint("role = 'OWNER'", name=op.f("ck_trip_memberships_role")),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'REVOKED')",
            name=op.f("ck_trip_memberships_status"),
        ),
        sa.CheckConstraint(
            "scope_version >= 1 AND key_epoch >= 1",
            name=op.f("ck_trip_memberships_versions"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_trip_memberships_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_memberships_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("scope_id", "account_id", name=op.f("pk_trip_memberships")),
        sa.UniqueConstraint("trip_id", name="uq_trip_memberships_trip_owner"),
    )
    op.create_index(
        "ix_trip_memberships_account_status",
        "trip_memberships",
        ["account_id", "status"],
        unique=False,
    )

    op.create_table(
        "sync_changes",
        sa.Column(
            "change_seq",
            sa.BigInteger(),
            sa.Identity(always=True),
            nullable=False,
        ),
        sa.Column(
            "commit_xid",
            Xid8Type(),
            server_default=sa.text("pg_current_xact_id()"),
            nullable=False,
        ),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("change_type", sa.String(length=16), nullable=False),
        sa.Column("entity_version", sa.Integer(), nullable=False),
        sa.Column("origin_operation_id", sa.String(length=128), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "entity_type IN ('trip')",
            name=op.f("ck_sync_changes_entity_type"),
        ),
        sa.CheckConstraint(
            "change_type IN ('UPSERT', 'TOMBSTONE')",
            name=op.f("ck_sync_changes_type"),
        ),
        sa.CheckConstraint("entity_version >= 1", name=op.f("ck_sync_changes_version")),
        sa.ForeignKeyConstraint(
            ["scope_id"],
            ["trips.scope_id"],
            name=op.f("fk_sync_changes_scope_id_trips"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("change_seq", name=op.f("pk_sync_changes")),
    )
    op.create_index(
        "ix_sync_changes_commit_seq",
        "sync_changes",
        ["commit_xid", "change_seq"],
        unique=False,
    )
    op.create_index(
        "ix_sync_changes_scope_seq",
        "sync_changes",
        ["scope_id", "change_seq"],
        unique=False,
    )
    op.create_index(
        "ix_sync_changes_origin_op",
        "sync_changes",
        ["origin_operation_id"],
        unique=False,
    )

    op.create_table(
        "entitlement_events",
        sa.Column(
            "control_seq",
            sa.BigInteger(),
            sa.Identity(always=True),
            nullable=False,
        ),
        sa.Column(
            "commit_xid",
            Xid8Type(),
            server_default=sa.text("pg_current_xact_id()"),
            nullable=False,
        ),
        sa.Column("target_account_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("scope_version", sa.Integer(), nullable=False),
        sa.Column("key_epoch", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'REVOKED')",
            name=op.f("ck_entitlement_events_status"),
        ),
        sa.CheckConstraint(
            "scope_version >= 1 AND key_epoch >= 1",
            name=op.f("ck_entitlement_events_versions"),
        ),
        sa.ForeignKeyConstraint(
            ["target_account_id"],
            ["accounts.id"],
            name=op.f("fk_entitlement_events_target_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["scope_id", "target_account_id"],
            ["trip_memberships.scope_id", "trip_memberships.account_id"],
            name="fk_entitlement_events_membership",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("control_seq", name=op.f("pk_entitlement_events")),
    )
    op.create_index(
        "ix_entitlement_events_target_commit",
        "entitlement_events",
        ["target_account_id", "commit_xid", "control_seq"],
        unique=False,
    )

    op.create_table(
        "sync_watermarks",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column(
            "min_retained_xid",
            Xid8Type(),
            server_default=sa.text("'0'::xid8"),
            nullable=False,
        ),
        sa.Column(
            "min_retained_seq",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_sync_watermarks_singleton")),
        sa.CheckConstraint("min_retained_seq >= 0", name=op.f("ck_sync_watermarks_non_negative")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sync_watermarks")),
    )

    op.execute(
        sa.text(
            "INSERT INTO public.sync_watermarks (id, min_retained_xid, min_retained_seq, "
            "updated_at) VALUES (1, '0'::xid8, 0, NOW()) ON CONFLICT (id) DO NOTHING;"
        )
    )

    for tbl in (
        "trips",
        "trip_memberships",
        "sync_changes",
        "entitlement_events",
        "sync_watermarks",
    ):
        op.execute(sa.text(f"REVOKE ALL ON TABLE public.{tbl} FROM PUBLIC;"))

    for rls_tbl in ("trips", "trip_memberships", "sync_changes", "entitlement_events"):
        op.execute(sa.text(f"ALTER TABLE public.{rls_tbl} ENABLE ROW LEVEL SECURITY;"))

    # Least-privilege grants and strictly acyclic PostgreSQL 17 RLS DAG:
    #   sync_changes -> trips -> trip_memberships -> empty set (zero 42P17 recursion).
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN
                    REVOKE ALL ON TABLE public.trips FROM tp_app;
                    GRANT SELECT, INSERT, UPDATE ON TABLE public.trips TO tp_app;

                    CREATE POLICY trips_owner_select ON public.trips
                        FOR SELECT TO tp_app
                        USING (
                            owner_account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND NOT EXISTS (
                                SELECT 1 FROM public.trip_memberships m
                                WHERE m.trip_id = trips.id
                                  AND m.scope_id = trips.scope_id
                                  AND m.account_id = trips.owner_account_id
                                  AND m.status = 'REVOKED'
                            )
                        );

                    CREATE POLICY trips_owner_insert ON public.trips
                        FOR INSERT TO tp_app
                        WITH CHECK (
                            owner_account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND mode = 'SOLO'
                        );

                    CREATE POLICY trips_owner_update ON public.trips
                        FOR UPDATE TO tp_app
                        USING (
                            owner_account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND EXISTS (
                                SELECT 1 FROM public.trip_memberships m
                                WHERE m.trip_id = trips.id
                                  AND m.scope_id = trips.scope_id
                                  AND m.account_id = trips.owner_account_id
                                  AND m.status = 'ACTIVE'
                            )
                        )
                        WITH CHECK (
                            owner_account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND mode = 'SOLO'
                            AND EXISTS (
                                SELECT 1 FROM public.trip_memberships m
                                WHERE m.trip_id = trips.id
                                  AND m.scope_id = trips.scope_id
                                  AND m.account_id = trips.owner_account_id
                                  AND m.status = 'ACTIVE'
                            )
                        );

                    REVOKE ALL ON TABLE public.trip_memberships FROM tp_app;
                    GRANT SELECT, INSERT, UPDATE ON TABLE public.trip_memberships TO tp_app;

                    CREATE POLICY trip_memberships_self_select ON public.trip_memberships
                        FOR SELECT TO tp_app
                        USING (
                            account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                        );

                    CREATE POLICY trip_memberships_owner_insert ON public.trip_memberships
                        FOR INSERT TO tp_app
                        WITH CHECK (
                            account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND role = 'OWNER'
                            AND status = 'ACTIVE'
                        );

                    CREATE POLICY trip_memberships_owner_update ON public.trip_memberships
                        FOR UPDATE TO tp_app
                        USING (
                            account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND status = 'ACTIVE'
                        )
                        WITH CHECK (
                            account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND role = 'OWNER'
                            AND status IN ('ACTIVE', 'REVOKED')
                        );

                    REVOKE ALL ON TABLE public.sync_changes FROM tp_app;
                    GRANT SELECT, INSERT ON TABLE public.sync_changes TO tp_app;
                    EXECUTE format(
                        'GRANT USAGE, SELECT ON SEQUENCE %s TO tp_app',
                        pg_get_serial_sequence('public.sync_changes', 'change_seq')
                    );

                    CREATE POLICY sync_changes_owner_select ON public.sync_changes
                        FOR SELECT TO tp_app
                        USING (
                            EXISTS (
                                SELECT 1
                                FROM public.trips t
                                JOIN public.trip_memberships m
                                  ON m.trip_id = t.id
                                 AND m.scope_id = t.scope_id
                                 AND m.account_id = t.owner_account_id
                                WHERE t.scope_id = sync_changes.scope_id
                                  AND m.account_id
                                      = NULLIF(current_setting('app.account_id', true), '')::uuid
                                  AND m.status = 'ACTIVE'
                            )
                        );

                    CREATE POLICY sync_changes_owner_insert ON public.sync_changes
                        FOR INSERT TO tp_app
                        WITH CHECK (
                            EXISTS (
                                SELECT 1
                                FROM public.trips t
                                JOIN public.trip_memberships m
                                  ON m.trip_id = t.id
                                 AND m.scope_id = t.scope_id
                                 AND m.account_id = t.owner_account_id
                                WHERE t.scope_id = sync_changes.scope_id
                                  AND m.account_id
                                      = NULLIF(current_setting('app.account_id', true), '')::uuid
                                  AND m.status = 'ACTIVE'
                            )
                        );

                    REVOKE ALL ON TABLE public.entitlement_events FROM tp_app;
                    GRANT SELECT, INSERT ON TABLE public.entitlement_events TO tp_app;
                    EXECUTE format(
                        'GRANT USAGE, SELECT ON SEQUENCE %s TO tp_app',
                        pg_get_serial_sequence('public.entitlement_events', 'control_seq')
                    );

                    CREATE POLICY entitlement_events_self_select ON public.entitlement_events
                        FOR SELECT TO tp_app
                        USING (
                            target_account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                        );

                    CREATE POLICY entitlement_events_self_insert ON public.entitlement_events
                        FOR INSERT TO tp_app
                        WITH CHECK (
                            target_account_id
                                = NULLIF(current_setting('app.account_id', true), '')::uuid
                        );

                    REVOKE ALL ON TABLE public.sync_watermarks FROM tp_app;
                    GRANT SELECT ON TABLE public.sync_watermarks TO tp_app;
                END IF;
            END
            $$;
            """
        )
    )


def downgrade() -> None:
    # Drop RLS policies first because trips policies reference trip_memberships.
    for tbl, pol in (
        ("entitlement_events", "entitlement_events_self_insert"),
        ("entitlement_events", "entitlement_events_self_select"),
        ("sync_changes", "sync_changes_owner_insert"),
        ("sync_changes", "sync_changes_owner_select"),
        ("trip_memberships", "trip_memberships_owner_update"),
        ("trip_memberships", "trip_memberships_owner_insert"),
        ("trip_memberships", "trip_memberships_self_select"),
        ("trips", "trips_owner_update"),
        ("trips", "trips_owner_insert"),
        ("trips", "trips_owner_select"),
    ):
        op.execute(sa.text(f"DROP POLICY IF EXISTS {pol} ON public.{tbl};"))

    op.drop_table("sync_watermarks")

    op.drop_index("ix_entitlement_events_target_commit", table_name="entitlement_events")
    op.drop_table("entitlement_events")

    op.drop_index("ix_sync_changes_origin_op", table_name="sync_changes")
    op.drop_index("ix_sync_changes_scope_seq", table_name="sync_changes")
    op.drop_index("ix_sync_changes_commit_seq", table_name="sync_changes")
    op.drop_table("sync_changes")

    op.drop_index("ix_trip_memberships_account_status", table_name="trip_memberships")
    op.drop_table("trip_memberships")

    op.drop_index(
        "ix_trips_owner_updated",
        table_name="trips",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index("ix_trips_owner_all", table_name="trips")
    op.drop_table("trips")
