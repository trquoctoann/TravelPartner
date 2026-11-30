"""Disposable AUTH-01/DATA-01 spike tables with PostGIS column and fail-closed RLS.

Revision ID: 20261130_spike01
Revises:
Create Date: 2026-11-30 16:40:00+07:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from tests.integration.spike_auth_data_01.prototype import GeometryPoint4326

revision: str = "20261130_spike01"
down_revision: str | None = None
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
    op.create_table(
        "spike_accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("issuer", sa.String(length=255), nullable=False),
        sa.Column("external_subject", sa.String(length=255), nullable=False),
        sa.Column("external_identity_hash", sa.String(length=75), nullable=False),
        sa.Column("display_label", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("issuer", "external_subject", name="uq_spike_accounts_external"),
        sa.UniqueConstraint(
            "external_identity_hash",
            name="uq_spike_accounts_external_identity_hash",
        ),
        sa.CheckConstraint(
            "btrim(display_label) <> ''",
            name="ck_spike_accounts_display_label_non_empty",
        ),
    )

    op.create_table(
        "spike_private_resources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "owner_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "spike_accounts.id",
                name="fk_spike_private_resources_owner_account_id_spike_accounts",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column(
            "visibility",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'private'"),
        ),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("secret_note", sa.String(length=500), nullable=False),
        sa.Column("location", GeometryPoint4326(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "visibility = 'private'",
            name="ck_spike_private_resources_visibility_private_only",
        ),
        sa.CheckConstraint(
            "btrim(title) <> ''",
            name="ck_spike_private_resources_title_non_empty",
        ),
        sa.CheckConstraint(
            "version >= 1",
            name="ck_spike_private_resources_version_positive",
        ),
        sa.CheckConstraint(
            "location IS NULL OR ("
            "ST_SRID(location) = 4326 "
            "AND ST_X(location) BETWEEN -180 AND 180 "
            "AND ST_Y(location) BETWEEN -90 AND 90)",
            name="ck_spike_private_resources_location_wgs84_bounds",
        ),
    )
    op.create_index(
        "ix_spike_private_resources_owner_id",
        "spike_private_resources",
        ["owner_account_id"],
        unique=False,
    )

    # Strict role privileges and fail-closed PostgreSQL RLS policies for tp_app.
    op.execute("REVOKE ALL ON TABLE public.spike_accounts FROM PUBLIC, tp_app;")
    op.execute("REVOKE ALL ON TABLE public.spike_private_resources FROM PUBLIC, tp_app;")
    op.execute("GRANT SELECT, INSERT ON TABLE public.spike_accounts TO tp_app;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.spike_private_resources TO tp_app;"
    )

    op.execute("ALTER TABLE public.spike_accounts ENABLE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY spike_accounts_self_select ON public.spike_accounts "
        "FOR SELECT TO tp_app "
        "USING ("
        "external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), '') "
        "OR id = NULLIF(current_setting('app.account_id', true), '')::uuid"
        ");"
    )
    op.execute(
        "CREATE POLICY spike_accounts_self_insert ON public.spike_accounts "
        "FOR INSERT TO tp_app "
        "WITH CHECK ("
        "external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), '')"
        ");"
    )

    op.execute("ALTER TABLE public.spike_private_resources ENABLE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY spike_private_resources_owner_select ON public.spike_private_resources "
        "FOR SELECT TO tp_app "
        "USING (owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid);"
    )
    op.execute(
        "CREATE POLICY spike_private_resources_owner_insert ON public.spike_private_resources "
        "FOR INSERT TO tp_app "
        "WITH CHECK (owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid);"
    )
    op.execute(
        "CREATE POLICY spike_private_resources_owner_update ON public.spike_private_resources "
        "FOR UPDATE TO tp_app "
        "USING (owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid) "
        "WITH CHECK (owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid);"
    )
    op.execute(
        "CREATE POLICY spike_private_resources_owner_delete ON public.spike_private_resources "
        "FOR DELETE TO tp_app "
        "USING (owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid);"
    )


def downgrade() -> None:
    op.drop_index("ix_spike_private_resources_owner_id", table_name="spike_private_resources")
    op.drop_table("spike_private_resources")
    op.drop_table("spike_accounts")
