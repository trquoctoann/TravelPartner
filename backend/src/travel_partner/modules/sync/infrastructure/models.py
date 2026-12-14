from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Uuid,
    cast,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import UserDefinedType

from travel_partner.platform.models import Base

_MAX_XID8 = (2**64) - 1


class Xid8Type(UserDefinedType[int]):
    """PostgreSQL 64-bit monotonic transaction ID (`xid8`) mapped cleanly to Python int."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        _ = kw
        return "xid8"

    def bind_expression(self, bindvalue: Any) -> ColumnElement[Any]:
        return cast(bindvalue, self)

    def column_expression(self, col: Any) -> ColumnElement[Any]:
        return cast(col, String)

    def bind_processor(self, dialect: Any) -> Any:
        _ = dialect

        def _process(value: int | str | None) -> str | None:
            if value is None:
                return None
            parsed = int(value)
            if parsed < 0 or parsed > _MAX_XID8:
                raise ValueError("xid8 value out of 64-bit unsigned range.")
            return str(parsed)

        return _process

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        _ = (dialect, coltype)

        def _process(value: int | str | None) -> int | None:
            if value is None:
                return None
            return int(value)

        return _process


class SyncChangeModel(Base):
    """Append-only commit-safe xid8 domain change log partitioned by trip scope."""

    __tablename__ = "sync_changes"
    __table_args__ = (
        CheckConstraint(
            "entity_type IN ('trip', 'candidate_route', 'trip_plan', "
            "'trip_budget', 'place', 'wishlist_item', "
            "'booking', 'schedule_item', 'trip_lodging', 'checklist_item')",
            name="entity_type",
        ),
        CheckConstraint("change_type IN ('UPSERT', 'TOMBSTONE')", name="type"),
        CheckConstraint("entity_version >= 1", name="version"),
        Index("ix_sync_changes_commit_seq", "commit_xid", "change_seq"),
        Index("ix_sync_changes_scope_seq", "scope_id", "change_seq"),
        Index("ix_sync_changes_origin_op", "origin_operation_id"),
    )

    change_seq: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True),
        primary_key=True,
    )
    commit_xid: Mapped[int] = mapped_column(
        Xid8Type(),
        nullable=False,
        server_default=sa.text("pg_current_xact_id()"),
    )
    scope_id: Mapped[str] = mapped_column(
        String(96),
        ForeignKey("trips.scope_id", ondelete="RESTRICT"),
        nullable=False,
    )
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_version: Mapped[int] = mapped_column(Integer, nullable=False)
    origin_operation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


class EntitlementEventModel(Base):
    """Append-only non-sensitive scope entitlement control stream bound to trip memberships."""

    __tablename__ = "entitlement_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["scope_id", "target_account_id"],
            ["trip_memberships.scope_id", "trip_memberships.account_id"],
            name="fk_entitlement_events_membership",
            ondelete="RESTRICT",
        ),
        CheckConstraint("status IN ('ACTIVE', 'REVOKED')", name="status"),
        CheckConstraint("scope_version >= 1 AND key_epoch >= 1", name="versions"),
        Index(
            "ix_entitlement_events_target_commit",
            "target_account_id",
            "commit_xid",
            "control_seq",
        ),
    )

    control_seq: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True),
        primary_key=True,
    )
    commit_xid: Mapped[int] = mapped_column(
        Xid8Type(),
        nullable=False,
        server_default=sa.text("pg_current_xact_id()"),
    )
    target_account_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    scope_version: Mapped[int] = mapped_column(Integer, nullable=False)
    key_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


class SyncWatermarkModel(Base):
    """Singleton server compaction retention horizon (read-only for tp_app)."""

    __tablename__ = "sync_watermarks"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("min_retained_seq >= 0", name="non_negative"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    min_retained_xid: Mapped[int] = mapped_column(
        Xid8Type(),
        nullable=False,
        server_default=sa.text("'0'::xid8"),
    )
    min_retained_seq: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=sa.text("0"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )
