"""Foundation baseline verifying PostGIS availability and least-privilege version table access.

Revision ID: 20261009_0001
Revises:
Create Date: 2026-10-09 10:00:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261009_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    postgis_installed = bind.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis')")
    )
    if not postgis_installed:
        raise RuntimeError(
            "PostGIS extension must be installed by a database administrator before migrating."
        )

    # Allow the runtime app role read-only visibility into alembic_version for readiness checks
    # while blocking any runtime mutation of migration state.
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN
                    REVOKE ALL ON TABLE public.alembic_version FROM tp_app;
                    GRANT SELECT ON TABLE public.alembic_version TO tp_app;
                END IF;
            END
            $$;
            """
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app')
                   AND to_regclass('public.alembic_version') IS NOT NULL THEN
                    REVOKE SELECT ON TABLE public.alembic_version FROM tp_app;
                END IF;
            END
            $$;
            """
        )
    )
