from __future__ import annotations

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from travel_partner.platform.models import Base


class AccountModel(Base):
    """Canonical internal user account mapped from a verified external IdP identity."""

    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("issuer", "external_subject", name="uq_accounts_issuer_subject"),
        UniqueConstraint("external_identity_hash", name="uq_accounts_external_identity_hash"),
        CheckConstraint("btrim(display_name) <> ''", name="display_name_non_blank"),
        CheckConstraint("preferred_currency ~ '^[A-Z]{3}$'", name="currency_upper"),
        CheckConstraint(
            "status IN ('ACTIVE', 'DELETION_PENDING', 'DELETED')",
            name="status_valid",
        ),
        CheckConstraint(
            "(status = 'ACTIVE' AND deletion_requested_at IS NULL) OR "
            "(status <> 'ACTIVE' AND deletion_requested_at IS NOT NULL)",
            name="deletion_ts",
        ),
        CheckConstraint("session_epoch >= 1 AND version >= 1", name="epochs_positive"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(255), nullable=False)
    external_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    external_identity_hash: Mapped[str] = mapped_column(String(75), nullable=False)
    display_name: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        server_default=sa.text("'Traveler'"),
    )
    preferred_locale: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'en'"),
    )
    preferred_currency: Mapped[str] = mapped_column(
        CHAR(3),
        nullable=False,
        server_default=sa.text("'USD'"),
    )
    home_timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        server_default=sa.text("'UTC'"),
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=sa.text("'ACTIVE'"),
    )
    deletion_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    session_epoch: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
    )
    session_revoked_before_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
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


class AccountSessionModel(Base):
    """Trusted server-side session registry bound to signed JWT session_id/sid hashes."""

    __tablename__ = "account_sessions"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "external_session_id_hash",
            name="uq_account_sessions_account_ext_sid",
        ),
        CheckConstraint(
            "external_session_id_hash ~ '^sid:sha256:[0-9a-f]{64}$'",
            name="sid_hash_format",
        ),
        CheckConstraint("status IN ('ACTIVE', 'REVOKED')", name="status"),
        CheckConstraint(
            "(status = 'ACTIVE' AND revoked_at IS NULL) OR "
            "(status = 'REVOKED' AND revoked_at IS NOT NULL)",
            name="revoked_ts",
        ),
        CheckConstraint(
            "btrim(device_id) <> '' AND btrim(device_label) <> ''",
            name="device_meta_non_blank",
        ),
        Index("ix_account_sessions_account_status", "account_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    external_session_id_hash: Mapped[str] = mapped_column(String(75), nullable=False)
    device_id: Mapped[str] = mapped_column(String(128), nullable=False)
    device_label: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=sa.text("'ACTIVE'"),
    )
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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
