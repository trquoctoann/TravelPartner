"""Create accounts and account_sessions tables with least-privilege grants and fail-closed RLS.

Revision ID: 20261204_0003
Revises: 20261025_0002
Create Date: 2026-12-04 10:15:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261204_0003"
down_revision: str | Sequence[str] | None = "20261025_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("issuer", sa.String(length=255), nullable=False),
        sa.Column("external_subject", sa.String(length=255), nullable=False),
        sa.Column("external_identity_hash", sa.String(length=75), nullable=False),
        sa.Column(
            "display_name",
            sa.String(length=120),
            server_default=sa.text("'Traveler'"),
            nullable=False,
        ),
        sa.Column(
            "preferred_locale",
            sa.String(length=16),
            server_default=sa.text("'en'"),
            nullable=False,
        ),
        sa.Column(
            "preferred_currency",
            sa.CHAR(length=3),
            server_default=sa.text("'USD'"),
            nullable=False,
        ),
        sa.Column(
            "home_timezone",
            sa.String(length=64),
            server_default=sa.text("'UTC'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'ACTIVE'"),
            nullable=False,
        ),
        sa.Column("deletion_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "session_epoch",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("session_revoked_before_utc", sa.DateTime(timezone=True), nullable=True),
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
            "btrim(display_name) <> ''",
            name=op.f("ck_accounts_display_name_non_blank"),
        ),
        sa.CheckConstraint(
            "preferred_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_accounts_currency_upper"),
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'DELETION_PENDING', 'DELETED')",
            name=op.f("ck_accounts_status_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'ACTIVE' AND deletion_requested_at IS NULL) OR "
            "(status <> 'ACTIVE' AND deletion_requested_at IS NOT NULL)",
            name=op.f("ck_accounts_deletion_ts"),
        ),
        sa.CheckConstraint(
            "session_epoch >= 1 AND version >= 1",
            name=op.f("ck_accounts_epochs_positive"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounts")),
        sa.UniqueConstraint("issuer", "external_subject", name="uq_accounts_issuer_subject"),
        sa.UniqueConstraint(
            "external_identity_hash",
            name="uq_accounts_external_identity_hash",
        ),
    )

    op.create_table(
        "account_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("external_session_id_hash", sa.String(length=75), nullable=False),
        sa.Column("device_id", sa.String(length=128), nullable=False),
        sa.Column("device_label", sa.String(length=120), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'ACTIVE'"),
            nullable=False,
        ),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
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
            "external_session_id_hash ~ '^sid:sha256:[0-9a-f]{64}$'",
            name=op.f("ck_account_sessions_sid_hash_format"),
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'REVOKED')",
            name=op.f("ck_account_sessions_status"),
        ),
        sa.CheckConstraint(
            "(status = 'ACTIVE' AND revoked_at IS NULL) OR "
            "(status = 'REVOKED' AND revoked_at IS NOT NULL)",
            name=op.f("ck_account_sessions_revoked_ts"),
        ),
        sa.CheckConstraint(
            "btrim(device_id) <> '' AND btrim(device_label) <> ''",
            name=op.f("ck_account_sessions_device_meta_non_blank"),
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_account_sessions_account_id_accounts"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_sessions")),
        sa.UniqueConstraint(
            "account_id",
            "external_session_id_hash",
            name="uq_account_sessions_account_ext_sid",
        ),
    )
    op.create_index(
        "ix_account_sessions_account_status",
        "account_sessions",
        ["account_id", "status"],
        unique=False,
    )

    op.execute(sa.text("REVOKE ALL ON TABLE public.accounts FROM PUBLIC;"))
    op.execute(sa.text("REVOKE ALL ON TABLE public.account_sessions FROM PUBLIC;"))
    op.execute(sa.text("ALTER TABLE public.accounts ENABLE ROW LEVEL SECURITY;"))
    op.execute(sa.text("ALTER TABLE public.account_sessions ENABLE ROW LEVEL SECURITY;"))

    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN
                    REVOKE ALL ON TABLE public.accounts FROM tp_app;
                    GRANT SELECT, INSERT, UPDATE ON TABLE public.accounts TO tp_app;

                    CREATE POLICY accounts_self_select ON public.accounts
                        FOR SELECT TO tp_app
                        USING (
                            external_identity_hash
                                = NULLIF(current_setting('app.external_identity_hash', true), '')
                            OR id = NULLIF(current_setting('app.account_id', true), '')::uuid
                        );

                    CREATE POLICY accounts_self_insert ON public.accounts
                        FOR INSERT TO tp_app
                        WITH CHECK (
                            external_identity_hash
                                = NULLIF(current_setting('app.external_identity_hash', true), '')
                            AND status = 'ACTIVE'
                        );

                    CREATE POLICY accounts_self_update ON public.accounts
                        FOR UPDATE TO tp_app
                        USING (
                            id = NULLIF(current_setting('app.account_id', true), '')::uuid
                        )
                        WITH CHECK (
                            id = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND external_identity_hash
                                = NULLIF(current_setting('app.external_identity_hash', true), '')
                        );

                    REVOKE ALL ON TABLE public.account_sessions FROM tp_app;
                    GRANT SELECT, INSERT, UPDATE ON TABLE public.account_sessions TO tp_app;

                    CREATE POLICY account_sessions_self_select ON public.account_sessions
                        FOR SELECT TO tp_app
                        USING (
                            account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
                        );

                    CREATE POLICY account_sessions_self_insert ON public.account_sessions
                        FOR INSERT TO tp_app
                        WITH CHECK (
                            account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND status = 'ACTIVE'
                        );

                    CREATE POLICY account_sessions_self_update ON public.account_sessions
                        FOR UPDATE TO tp_app
                        USING (
                            account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND status = 'ACTIVE'
                        )
                        WITH CHECK (
                            account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
                            AND status IN ('ACTIVE', 'REVOKED')
                        );
                END IF;
            END
            $$;
            """
        )
    )


def downgrade() -> None:
    op.drop_index("ix_account_sessions_account_status", table_name="account_sessions")
    op.drop_table("account_sessions")
    op.drop_table("accounts")
