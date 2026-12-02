"""Disposable ARCH-01/SYNC-01 sync tables with RLS and entitlement control stream.

Revision ID: 20261202_spike02
Revises:
Create Date: 2026-12-02 08:42:00+07:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from tests.integration.spike_arch_sync_01.prototype import Xid8Type

revision: str = "20261202_spike02"
down_revision: str | None = None
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "spike_sync_accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("issuer", sa.String(length=255), nullable=False),
        sa.Column("external_subject", sa.String(length=255), nullable=False),
        sa.Column("external_identity_hash", sa.String(length=75), nullable=False),
        sa.Column("display_label", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("issuer", "external_subject", name="uq_spike_sync_accounts_external"),
        sa.UniqueConstraint(
            "external_identity_hash",
            name="uq_spike_sync_accounts_external_identity_hash",
        ),
        sa.CheckConstraint(
            "btrim(display_label) <> ''",
            name="ck_spike_sync_accounts_display_label_non_empty",
        ),
    )

    op.create_table(
        "spike_sync_memberships",
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "spike_sync_accounts.id",
                name="fk_spike_sync_memberships_account_id_spike_sync_accounts",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("scope_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("key_epoch", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("scope_id", "account_id", name="pk_spike_sync_memberships"),
        sa.CheckConstraint(
            "role IN ('OWNER', 'EDITOR')",
            name="ck_spike_sync_memberships_role_valid",
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'REVOKED')",
            name="ck_spike_sync_memberships_status_valid",
        ),
        sa.CheckConstraint(
            "scope_version >= 1",
            name="ck_spike_sync_memberships_scope_version_positive",
        ),
        sa.CheckConstraint(
            "key_epoch >= 1",
            name="ck_spike_sync_memberships_key_epoch_positive",
        ),
    )
    op.create_index(
        "ix_spike_sync_memberships_account_status",
        "spike_sync_memberships",
        ["account_id", "status"],
        unique=False,
    )

    op.create_table(
        "spike_sync_trips",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "owner_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "spike_sync_accounts.id",
                name="fk_spike_sync_trips_owner_account_id_spike_sync_accounts",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("destination", sa.String(length=160), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=False, server_default=sa.text("''")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("scope_id", name="uq_spike_sync_trips_scope_id"),
        sa.CheckConstraint(
            "btrim(title) <> ''",
            name="ck_spike_sync_trips_title_non_empty",
        ),
        sa.CheckConstraint(
            "btrim(destination) <> ''",
            name="ck_spike_sync_trips_destination_non_empty",
        ),
        sa.CheckConstraint(
            "version >= 1",
            name="ck_spike_sync_trips_version_positive",
        ),
    )
    op.create_index(
        "ix_spike_sync_trips_owner_id",
        "spike_sync_trips",
        ["owner_account_id"],
        unique=False,
    )

    op.create_table(
        "spike_sync_changes",
        sa.Column(
            "change_seq",
            sa.BigInteger(),
            sa.Identity(always=True),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "commit_xid",
            Xid8Type(),
            nullable=False,
            server_default=sa.text("pg_current_xact_id()"),
        ),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("change_type", sa.String(length=16), nullable=False),
        sa.Column("entity_version", sa.Integer(), nullable=False),
        sa.Column("origin_operation_id", sa.String(length=128), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "entity_type = 'trip'",
            name="ck_spike_sync_changes_entity_type_trip",
        ),
        sa.CheckConstraint(
            "change_type IN ('UPSERT', 'TOMBSTONE')",
            name="ck_spike_sync_changes_change_type_valid",
        ),
        sa.CheckConstraint(
            "entity_version >= 1",
            name="ck_spike_sync_changes_entity_version_positive",
        ),
    )
    op.create_index(
        "ix_spike_sync_changes_scope_seq",
        "spike_sync_changes",
        ["scope_id", "change_seq"],
        unique=False,
    )
    op.create_index(
        "ix_spike_sync_changes_xid_seq",
        "spike_sync_changes",
        ["commit_xid", "change_seq"],
        unique=False,
    )

    op.create_table(
        "spike_entitlement_events",
        sa.Column(
            "control_seq",
            sa.BigInteger(),
            sa.Identity(always=True),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "commit_xid",
            Xid8Type(),
            nullable=False,
            server_default=sa.text("pg_current_xact_id()"),
        ),
        sa.Column(
            "target_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "spike_sync_accounts.id",
                name="fk_spike_entitlement_target_acct",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("scope_version", sa.Integer(), nullable=False),
        sa.Column("key_epoch", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'REVOKED')",
            name="ck_spike_entitlement_events_status_valid",
        ),
        sa.CheckConstraint(
            "scope_version >= 1",
            name="ck_spike_entitlement_events_scope_version_positive",
        ),
        sa.CheckConstraint(
            "key_epoch >= 1",
            name="ck_spike_entitlement_events_key_epoch_positive",
        ),
    )
    op.create_index(
        "ix_spike_entitlement_events_target_seq",
        "spike_entitlement_events",
        ["target_account_id", "control_seq"],
        unique=False,
    )
    op.create_index(
        "ix_spike_entitlement_events_target_xid_seq",
        "spike_entitlement_events",
        ["target_account_id", "commit_xid", "control_seq"],
        unique=False,
    )

    op.create_table(
        "spike_sync_watermarks",
        sa.Column("id", sa.SmallInteger(), primary_key=True, nullable=False),
        sa.Column(
            "min_retained_xid",
            Xid8Type(),
            nullable=False,
            server_default=sa.text("'0'::xid8"),
        ),
        sa.Column(
            "min_retained_seq",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_spike_sync_watermarks_singleton"),
        sa.CheckConstraint(
            "min_retained_seq >= 0",
            name="ck_spike_sync_watermarks_non_negative",
        ),
    )
    op.execute(
        "INSERT INTO public.spike_sync_watermarks "
        "(id, min_retained_xid, min_retained_seq, updated_at) "
        "VALUES (1, '0'::xid8, 0, NOW());"
    )

    # Strict tp_app privileges: no DELETE on trips/changes/entitlements and no watermark writes.
    for table_name in (
        "spike_sync_accounts",
        "spike_sync_memberships",
        "spike_sync_trips",
        "spike_sync_changes",
        "spike_entitlement_events",
        "spike_sync_watermarks",
    ):
        op.execute(f"REVOKE ALL ON TABLE public.{table_name} FROM PUBLIC, tp_app;")

    op.execute("GRANT SELECT, INSERT ON TABLE public.spike_sync_accounts TO tp_app;")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE public.spike_sync_memberships TO tp_app;")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE public.spike_sync_trips TO tp_app;")
    op.execute("GRANT SELECT, INSERT ON TABLE public.spike_sync_changes TO tp_app;")
    op.execute("GRANT SELECT, INSERT ON TABLE public.spike_entitlement_events TO tp_app;")
    op.execute("GRANT SELECT ON TABLE public.spike_sync_watermarks TO tp_app;")

    op.execute(
        """
        DO $$
        DECLARE
            seq_name text;
        BEGIN
            seq_name := pg_get_serial_sequence('public.spike_sync_changes', 'change_seq');
            IF seq_name IS NOT NULL THEN
                EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO tp_app', seq_name);
            END IF;
            seq_name := pg_get_serial_sequence('public.spike_entitlement_events', 'control_seq');
            IF seq_name IS NOT NULL THEN
                EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO tp_app', seq_name);
            END IF;
        END $$;
        """
    )

    # Fail-closed PostgreSQL RLS policies for tp_app.
    op.execute("ALTER TABLE public.spike_sync_accounts ENABLE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY spike_sync_accounts_self_select ON public.spike_sync_accounts "
        "FOR SELECT TO tp_app "
        "USING ("
        "external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), '') "
        "OR id = NULLIF(current_setting('app.account_id', true), '')::uuid"
        ");"
    )
    op.execute(
        "CREATE POLICY spike_sync_accounts_self_insert ON public.spike_sync_accounts "
        "FOR INSERT TO tp_app "
        "WITH CHECK ("
        "external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), '')"
        ");"
    )

    op.execute("ALTER TABLE public.spike_sync_memberships ENABLE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY spike_sync_memberships_self_select ON public.spike_sync_memberships "
        "FOR SELECT TO tp_app "
        "USING (account_id = NULLIF(current_setting('app.account_id', true), '')::uuid);"
    )
    op.execute(
        "CREATE POLICY spike_sync_memberships_self_insert ON public.spike_sync_memberships "
        "FOR INSERT TO tp_app "
        "WITH CHECK ("
        "account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "
        "AND status = 'ACTIVE'"
        ");"
    )
    op.execute(
        "CREATE POLICY spike_sync_memberships_self_update ON public.spike_sync_memberships "
        "FOR UPDATE TO tp_app "
        "USING (account_id = NULLIF(current_setting('app.account_id', true), '')::uuid) "
        "WITH CHECK (account_id = NULLIF(current_setting('app.account_id', true), '')::uuid);"
    )

    active_membership_expr = (
        "EXISTS ("
        "SELECT 1 FROM public.spike_sync_memberships m "
        "WHERE m.scope_id = {table}.scope_id "
        "AND m.account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "
        "AND m.status = 'ACTIVE'"
        ")"
    )

    op.execute("ALTER TABLE public.spike_sync_trips ENABLE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY spike_sync_trips_active_select ON public.spike_sync_trips "
        "FOR SELECT TO tp_app "
        f"USING ({active_membership_expr.format(table='spike_sync_trips')});"
    )
    op.execute(
        "CREATE POLICY spike_sync_trips_owner_insert ON public.spike_sync_trips "
        "FOR INSERT TO tp_app "
        "WITH CHECK ("
        "owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "
        f"AND {active_membership_expr.format(table='spike_sync_trips')}"
        ");"
    )
    op.execute(
        "CREATE POLICY spike_sync_trips_active_update ON public.spike_sync_trips "
        "FOR UPDATE TO tp_app "
        f"USING ({active_membership_expr.format(table='spike_sync_trips')}) "
        f"WITH CHECK ({active_membership_expr.format(table='spike_sync_trips')});"
    )

    op.execute("ALTER TABLE public.spike_sync_changes ENABLE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY spike_sync_changes_active_select ON public.spike_sync_changes "
        "FOR SELECT TO tp_app "
        f"USING ({active_membership_expr.format(table='spike_sync_changes')});"
    )
    op.execute(
        "CREATE POLICY spike_sync_changes_active_insert ON public.spike_sync_changes "
        "FOR INSERT TO tp_app "
        f"WITH CHECK ({active_membership_expr.format(table='spike_sync_changes')});"
    )

    # Entitlement control stream remains readable by target_account_id even after trip access is
    # revoked, carrying zero sensitive domain payloads.
    op.execute("ALTER TABLE public.spike_entitlement_events ENABLE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY spike_entitlement_events_target_select ON public.spike_entitlement_events "
        "FOR SELECT TO tp_app "
        "USING (target_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid);"
    )
    op.execute(
        "CREATE POLICY spike_entitlement_events_target_insert ON public.spike_entitlement_events "
        "FOR INSERT TO tp_app "
        "WITH CHECK ("
        "target_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid"
        ");"
    )


def downgrade() -> None:
    op.drop_table("spike_sync_watermarks")
    op.drop_index(
        "ix_spike_entitlement_events_target_xid_seq",
        table_name="spike_entitlement_events",
    )
    op.drop_index("ix_spike_entitlement_events_target_seq", table_name="spike_entitlement_events")
    op.drop_table("spike_entitlement_events")
    op.drop_index("ix_spike_sync_changes_xid_seq", table_name="spike_sync_changes")
    op.drop_index("ix_spike_sync_changes_scope_seq", table_name="spike_sync_changes")
    op.drop_table("spike_sync_changes")
    op.drop_index("ix_spike_sync_trips_owner_id", table_name="spike_sync_trips")
    op.drop_table("spike_sync_trips")
    op.drop_index("ix_spike_sync_memberships_account_status", table_name="spike_sync_memberships")
    op.drop_table("spike_sync_memberships")
    op.drop_table("spike_sync_accounts")
