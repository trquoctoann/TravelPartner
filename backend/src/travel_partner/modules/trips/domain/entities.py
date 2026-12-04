from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from travel_partner.core.errors import AppError, ErrorCode


class TripMode(StrEnum):
    """Trip collaboration mode (strictly SOLO in R1.0)."""

    SOLO = "SOLO"


class TripStatus(StrEnum):
    """Canonical lifecycle state for a TravelPartner Trip."""

    EXPLORING = "EXPLORING"
    PLANNING = "PLANNING"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    ARCHIVED = "ARCHIVED"


class MembershipRole(StrEnum):
    """Trip entitlement role (strictly OWNER in R1.0)."""

    OWNER = "OWNER"


class MembershipStatus(StrEnum):
    """Terminal revocation status for a trip membership scope."""

    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


def trip_scope_id(trip_id: UUID) -> str:
    """Return canonical immutable scope identifier `trip:<uuid>`."""
    return f"trip:{trip_id}"


def format_utc_iso(value: datetime) -> str:
    """Serialize a timezone-aware datetime as canonical UTC ISO-8601 ending in 'Z'."""
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class Trip:
    """Canonical Solo Trip entity."""

    id: UUID
    owner_account_id: UUID
    scope_id: str
    mode: TripMode
    status: TripStatus
    title: str
    destination_summary: str
    notes: str
    base_currency: str
    currency_registry_version: str
    expected_travelers: int
    start_timezone: str | None
    end_timezone: str | None
    start_at_utc: datetime | None
    end_at_utc: datetime | None
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def to_sync_dto(self) -> dict[str, Any]:
        """Serialize canonical non-sensitive Trip representation for sync payloads & snapshots."""
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "mode": self.mode.value,
            "status": self.status.value,
            "title": self.title,
            "destination_summary": self.destination_summary,
            "notes": self.notes,
            "base_currency": self.base_currency,
            "currency_registry_version": self.currency_registry_version,
            "expected_travelers": self.expected_travelers,
            "start_timezone": self.start_timezone,
            "end_timezone": self.end_timezone,
            "start_at_utc": (
                format_utc_iso(self.start_at_utc) if self.start_at_utc is not None else None
            ),
            "end_at_utc": (
                format_utc_iso(self.end_at_utc) if self.end_at_utc is not None else None
            ),
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        """Serialize minimal non-sensitive deletion marker preserving tombstone version."""
        if self.deleted_at is None:
            raise ValueError("Cannot serialize an active trip as a tombstone.")
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "version": self.version,
            "deleted_at": format_utc_iso(self.deleted_at),
            "updated_at": format_utc_iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class TripMembership:
    """Single-owner R1.0 entitlement record linking an account to a trip scope."""

    scope_id: str
    account_id: UUID
    trip_id: UUID
    role: MembershipRole
    status: MembershipStatus
    scope_version: int
    key_epoch: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class TripListCursor:
    """Opaque keyset cursor for `(updated_at DESC, id ASC)` Solo Trip listing."""

    updated_at: datetime
    trip_id: UUID

    def encode(self) -> str:
        raw = json.dumps(
            {
                "id": str(self.trip_id),
                "updated_at": format_utc_iso(self.updated_at),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    @classmethod
    def decode(cls, token: str) -> TripListCursor:
        cleaned = token.strip()
        if not cleaned or len(cleaned) > 256:
            raise _invalid_cursor_error()
        padding = "=" * ((4 - (len(cleaned) % 4)) % 4)
        try:
            decoded = base64.urlsafe_b64decode((cleaned + padding).encode("ascii"))
            parsed = json.loads(decoded.decode("utf-8"))
        except Exception as exc:
            raise _invalid_cursor_error() from exc

        if (
            not isinstance(parsed, dict)
            or set(parsed.keys()) != {"id", "updated_at"}
            or not isinstance(parsed["id"], str)
            or not isinstance(parsed["updated_at"], str)
        ):
            raise _invalid_cursor_error()
        try:
            trip_id = UUID(parsed["id"])
            updated_at = datetime.fromisoformat(parsed["updated_at"])
        except ValueError as exc:
            raise _invalid_cursor_error() from exc
        if updated_at.tzinfo is None:
            raise _invalid_cursor_error()
        return cls(updated_at=updated_at.astimezone(UTC), trip_id=trip_id)


def _invalid_cursor_error() -> AppError:
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=(
            {
                "field": "query.cursor",
                "code": "value_error",
                "message": "Cursor token is invalid.",
            },
        ),
    )
