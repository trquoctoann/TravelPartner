from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from travel_partner.core.auth import Principal


class AccountStatus(StrEnum):
    """Canonical lifecycle state for a TravelPartner account."""

    ACTIVE = "ACTIVE"
    DELETION_PENDING = "DELETION_PENDING"
    DELETED = "DELETED"


class SessionStatus(StrEnum):
    """Terminal revocation state for a trusted server-side account session."""

    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


def _format_utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class Account:
    """Canonical internal user account decoupled from external IdP claims."""

    id: UUID
    issuer: str
    external_subject: str
    external_identity_hash: str
    display_name: str
    preferred_locale: str
    preferred_currency: str
    home_timezone: str
    status: AccountStatus
    deletion_requested_at: datetime | None
    session_epoch: int
    session_revoked_before_utc: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime

    def to_public_snapshot(self) -> dict[str, Any]:
        """Return non-sensitive profile snapshot for 409 VERSION_CONFLICT responses."""
        return {
            "account_id": str(self.id),
            "display_name": self.display_name,
            "preferred_locale": self.preferred_locale,
            "preferred_currency": self.preferred_currency,
            "home_timezone": self.home_timezone,
            "status": self.status.value,
            "session_epoch": self.session_epoch,
            "version": self.version,
            "updated_at": _format_utc_iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class AccountSession:
    """Trusted server-side session bound to a signed JWT session_id/sid hash."""

    id: UUID
    account_id: UUID
    external_session_id_hash: str
    device_id: str
    device_label: str
    status: SessionStatus
    last_seen_at: datetime
    revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AuthenticatedAccountSession:
    """Verified caller identity bound to an ACTIVE internal account and ACTIVE session."""

    principal: Principal
    account: Account
    session: AccountSession
