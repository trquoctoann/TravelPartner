"""Add materialized_events_json to trip_plans for lossless TIME-01 temporal persistence.

Revision ID: 20261208_0006
Revises: 20261207_0005
Create Date: 2026-12-08 08:40:00+07:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261208_0006"
down_revision: str | Sequence[str] | None = "20261207_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "trip_plans",
        sa.Column(
            "materialized_events_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("trip_plans", "materialized_events_json", schema="public")
