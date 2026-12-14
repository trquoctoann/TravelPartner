from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from travel_partner.core.errors import AppError, ErrorCode

LIFECYCLE_RULE_SET_VERSION = "lifecycle-rules/v1"
TRASH_RECOVERY_WINDOW_DAYS = 30
EARLY_ACTIVATION_WINDOW_HOURS = 24

DEFAULT_ALERT_SETTINGS: dict[str, Any] = {
    "backtracking_enabled": True,
    "continuous_density_enabled": True,
    "continuous_density_hours": 6,
    "long_travel_enabled": True,
    "long_travel_minutes": 90,
    "missing_meal_enabled": True,
    "peak_overlap_enabled": True,
}

TRIP_V1_SYNC_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "scope_id",
        "mode",
        "status",
        "title",
        "destination_summary",
        "notes",
        "base_currency",
        "currency_registry_version",
        "expected_travelers",
        "start_timezone",
        "end_timezone",
        "start_at_utc",
        "end_at_utc",
        "version",
        "deleted_at",
        "created_at",
        "updated_at",
    }
)


def default_alert_settings_dict() -> dict[str, Any]:
    """Return a fresh copy of the canonical 7-key TripWarningSettings dict."""
    return dict(DEFAULT_ALERT_SETTINGS)


def canonicalize_alert_settings(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Fill missing keys with canonical defaults without coercing invalid types silently."""
    base = default_alert_settings_dict()
    if not raw:
        return base
    for key in (
        "backtracking_enabled",
        "continuous_density_enabled",
        "long_travel_enabled",
        "missing_meal_enabled",
        "peak_overlap_enabled",
    ):
        val = raw.get(key)
        if isinstance(val, bool):
            base[key] = val
    lt = raw.get("long_travel_minutes")
    if not isinstance(lt, bool) and isinstance(lt, int) and 15 <= lt <= 300:
        base["long_travel_minutes"] = lt
    cd = raw.get("continuous_density_hours")
    if not isinstance(cd, bool) and isinstance(cd, int) and 2 <= cd <= 12:
        base["continuous_density_hours"] = cd
    return base


def project_trip_sync_payload(
    payload: Mapping[str, Any],
    *,
    protocol_version: int,
) -> dict[str, Any]:
    """Project a stored Trip UPSERT payload to exact v1/v2 (18-key) or v3 (20-key) wire shape."""
    if protocol_version >= 3:
        projected = dict(payload)
        if "previous_status" not in projected:
            projected["previous_status"] = None
        raw_settings = projected.get("alert_settings")
        projected["alert_settings"] = canonicalize_alert_settings(
            raw_settings if isinstance(raw_settings, Mapping) else None
        )
        return projected
    return {k: v for k, v in payload.items() if k in TRIP_V1_SYNC_KEYS}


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
    previous_status: TripStatus | None = None
    alert_settings: dict[str, Any] = field(default_factory=default_alert_settings_dict)

    def to_sync_dto(self, *, protocol_version: int = 1) -> dict[str, Any]:
        """Serialize canonical non-sensitive Trip DTO (18 keys for v1/v2; 20 keys for v3)."""
        dto: dict[str, Any] = {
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
        if protocol_version >= 3:
            dto["previous_status"] = (
                self.previous_status.value if self.previous_status is not None else None
            )
            dto["alert_settings"] = canonicalize_alert_settings(self.alert_settings)
        return dto

    def to_v3_sync_dto(self) -> dict[str, Any]:
        """Serialize canonical 20-key Sync v3 Trip representation."""
        return self.to_sync_dto(protocol_version=3)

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
