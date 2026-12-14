"""Pure-Python domain entities, DTOs, and strict validators for Places & Trip Wishlist.

Zero web, ORM, HTTP client, or cloud SDK imports. Enforces ADR-008 provenance, private
`Unverified` manual place invariants (`BR-03.7`), and shared multi-leg city wishlist metadata
(`BR-03.1`, `BR-03.2`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.domain.validators import (
    validate_iana_timezone as _validate_canonical_iana_timezone,
)
from travel_partner.modules.trips.domain.entities import format_utc_iso

PlaceSourceType = Literal[
    "PROVIDER_GEOAPIFY",
    "PROVIDER_PHOTON",
    "PROVIDER_NOMINATIM",
    "MANUAL_USER",
    "MANUAL_OVERRIDE",
]
RoutingSourceType = Literal[
    "PROVIDER_GEOAPIFY",
    "PROVIDER_ORS",
    "HAVERSINE_OFFLINE",
    "MANUAL_OVERRIDE",
]
WishlistPriority = Literal["MUST_GO", "BACKUP"]
LegAssignmentStatus = Literal["UNSCHEDULED", "SCHEDULED", "SKIPPED"]
RoutingTransportMode = Literal["CAR", "BUS", "TRAIN", "PLANE", "FERRY", "WALK", "BIKE"]
DuplicateMatchReason = Literal["EXACT_PROVIDER_ID", "PROXIMITY_AND_NAME", "SAME_CITY_AND_NAME"]

VALID_PLACE_SOURCE_TYPES: frozenset[str] = frozenset(
    {
        "PROVIDER_GEOAPIFY",
        "PROVIDER_PHOTON",
        "PROVIDER_NOMINATIM",
        "MANUAL_USER",
        "MANUAL_OVERRIDE",
    }
)
VALID_WISHLIST_PRIORITIES: frozenset[str] = frozenset({"MUST_GO", "BACKUP"})
VALID_LEG_ASSIGNMENT_STATUSES: frozenset[str] = frozenset({"UNSCHEDULED", "SCHEDULED", "SKIPPED"})
VALID_ROUTING_MODES: frozenset[str] = frozenset(
    {"CAR", "BUS", "TRAIN", "PLANE", "FERRY", "WALK", "BIKE"}
)
ROAD_ROUTING_MODES: frozenset[str] = frozenset({"CAR", "BUS", "WALK", "BIKE"})

_UPPER_2_RE = re.compile(r"^[A-Z]{2}$")
_WEEKDAY_KEYS: frozenset[str] = frozenset({"mon", "tue", "wed", "thu", "fri", "sat", "sun"})


def _val_err(field: str, code: str, message: str) -> AppError:
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
    )


def _has_control_chars(value: str, *, allow_newlines: bool = False) -> bool:
    for ch in value:
        code = ord(ch)
        if allow_newlines and ch in ("\n", "\r", "\t"):
            continue
        if code < 0x20 or code == 0x7F:
            return True
    return False


def validate_place_name(raw: object, *, field: str, max_len: int = 200) -> str:
    if not isinstance(raw, str):
        raise _val_err(field, "string_type", "Value must be a string.")
    cleaned = raw.strip()
    if not cleaned:
        raise _val_err(field, "string_too_short", "Value must not be empty.")
    if len(cleaned) > max_len:
        raise _val_err(field, "string_too_long", f"Value exceeds {max_len} characters.")
    if _has_control_chars(cleaned):
        raise _val_err(field, "value_error", "Value must not contain control characters.")
    return cleaned


def validate_optional_text(
    raw: object,
    *,
    field: str,
    max_len: int,
    allow_newlines: bool = False,
) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _val_err(field, "string_type", "Value must be a string.")
    cleaned = raw.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise _val_err(field, "string_too_long", f"Value exceeds {max_len} characters.")
    if _has_control_chars(cleaned, allow_newlines=allow_newlines):
        raise _val_err(field, "value_error", "Value must not contain control characters.")
    return cleaned


def validate_country_code(raw: object, *, field: str) -> str:
    if not isinstance(raw, str):
        raise _val_err(field, "string_type", "Country code must be a string.")
    cleaned = raw.strip().upper()
    if not _UPPER_2_RE.fullmatch(cleaned):
        raise _val_err(field, "string_pattern_mismatch", "Expected 2-letter ISO country code.")
    return cleaned


def validate_iana_timezone(raw: object, *, field: str) -> str:
    if not isinstance(raw, str):
        raise _val_err(field, "string_type", "Timezone must be an IANA string.")
    if raw != raw.strip():
        raise _val_err(field, "value_error", "Timezone must not have leading or trailing spaces.")
    return _validate_canonical_iana_timezone(raw, field=field)


def validate_wgs84_coordinate(
    raw: object,
    *,
    field: str,
    min_value: float,
    max_value: float,
) -> float:
    if isinstance(raw, bool):
        raise _val_err(field, "float_type", "Coordinate must be a finite number.")
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            raise _val_err(field, "float_parsing", "Coordinate must be a finite number.")
        try:
            val = float(cleaned)
        except ValueError as exc:
            raise _val_err(field, "float_parsing", "Coordinate must be a finite number.") from exc
    else:
        raise _val_err(field, "float_type", "Coordinate must be a finite number.")
    if not math.isfinite(val) or val < min_value or val > max_value:
        raise _val_err(
            field,
            "value_error",
            f"Coordinate must be finite and between {min_value} and {max_value}.",
        )
    return 0.0 if val == 0.0 else val


def format_coordinate_canonical(value: float | None) -> str | None:
    """Format WGS-84 coordinate as a deterministic JCS-safe canonical decimal string (~1.1 cm)."""
    if value is None:
        return None
    if not math.isfinite(value):
        raise ValueError("Coordinate must be finite.")
    formatted = f"{value:.7f}".rstrip("0").rstrip(".")
    if formatted in {"", "-0"}:
        return "0"
    return formatted


def validate_opening_hours_json(
    raw: object,
    *,
    field: str,
) -> dict[str, Any] | None:
    """Validate optional structured opening hours JSON (`weekday_text`, `periods`, `note`)."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "Opening hours must be a JSON object.")
    allowed_keys = frozenset({"weekday_text", "weekly", "note", "is_24_7"})
    for key in raw:
        if not isinstance(key, str) or key not in allowed_keys:
            raise _val_err(
                f"{field}.{key}", "extra_forbidden", "Unexpected field is not permitted."
            )

    normalized: dict[str, Any] = {}
    if "is_24_7" in raw:
        if not isinstance(raw["is_24_7"], bool):
            raise _val_err(f"{field}.is_24_7", "bool_type", "is_24_7 must be a boolean.")
        normalized["is_24_7"] = raw["is_24_7"]
    if "note" in raw and raw["note"] is not None:
        note_val = validate_optional_text(
            raw["note"], field=f"{field}.note", max_len=400, allow_newlines=False
        )
        if note_val is not None:
            normalized["note"] = note_val
    if "weekday_text" in raw and raw["weekday_text"] is not None:
        raw_lines = raw["weekday_text"]
        if not isinstance(raw_lines, list) or len(raw_lines) > 14:
            raise _val_err(
                f"{field}.weekday_text",
                "list_type",
                "weekday_text must be a list of at most 14 strings.",
            )
        lines: list[str] = []
        for idx, line in enumerate(raw_lines):
            lines.append(
                validate_place_name(line, field=f"{field}.weekday_text[{idx}]", max_len=160)
            )
        normalized["weekday_text"] = lines
    if "weekly" in raw and raw["weekly"] is not None:
        raw_weekly = raw["weekly"]
        if not isinstance(raw_weekly, Mapping):
            raise _val_err(f"{field}.weekly", "dict_type", "weekly must be an object by weekday.")
        weekly: dict[str, str] = {}
        for day_k, day_v in sorted(raw_weekly.items(), key=lambda pair: str(pair[0])):
            if not isinstance(day_k, str) or day_k.lower() not in _WEEKDAY_KEYS:
                raise _val_err(
                    f"{field}.weekly.{day_k}",
                    "literal_error",
                    "Weekday key must be one of mon..sun.",
                )
            weekly[day_k.lower()] = validate_place_name(
                day_v, field=f"{field}.weekly.{day_k}", max_len=80
            )
        normalized["weekly"] = weekly
    if not normalized:
        raise _val_err(
            field,
            "value_error",
            "Opening hours object must specify at least one valid field or be null.",
        )
    return normalized


@dataclass(frozen=True, slots=True)
class GeoPoint:
    """Lossless WGS-84 point `(latitude, longitude)` backed by PostGIS EWKB `Point, 4326`."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        if (
            isinstance(self.latitude, bool)
            or isinstance(self.longitude, bool)
            or not math.isfinite(self.latitude)
            or not math.isfinite(self.longitude)
            or not (-90.0 <= self.latitude <= 90.0)
            or not (-180.0 <= self.longitude <= 180.0)
        ):
            raise ValueError("GeoPoint requires finite WGS-84 latitude (-90..90) and longitude.")


@dataclass(frozen=True, slots=True)
class PlaceCandidate:
    """Standardized provider search or reverse-geocode result (never bulk-persisted)."""

    display_name: str
    native_name: str | None
    city: str
    country_code: str
    iana_timezone: str | None
    address: str
    category: str
    latitude: float
    longitude: float
    source_type: PlaceSourceType
    source_ref: str
    attribution_text: str
    observed_at_utc: datetime
    expires_at_utc: datetime | None = None
    opening_hours: dict[str, Any] | None = None

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "display_name": self.display_name,
            "native_name": self.native_name,
            "city": self.city,
            "country_code": self.country_code,
            "iana_timezone": self.iana_timezone,
            "address": self.address,
            "category": self.category,
            "latitude": format_coordinate_canonical(self.latitude),
            "longitude": format_coordinate_canonical(self.longitude),
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "attribution_text": self.attribution_text,
            "observed_at_utc": format_utc_iso(self.observed_at_utc),
            "expires_at_utc": (
                format_utc_iso(self.expires_at_utc) if self.expires_at_utc is not None else None
            ),
            "opening_hours": dict(self.opening_hours) if self.opening_hours is not None else None,
        }


@dataclass(frozen=True, slots=True)
class DuplicateCandidate:
    """Potential nearby or identical saved place returned by 3-step 100m deduplication."""

    place_id: UUID
    display_name: str
    native_name: str | None
    city: str
    country_code: str
    latitude: float | None
    longitude: float | None
    source_type: PlaceSourceType
    is_verified: bool
    distance_meters: float | None
    name_similarity: float
    match_reason: DuplicateMatchReason

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "place_id": str(self.place_id),
            "display_name": self.display_name,
            "native_name": self.native_name,
            "city": self.city,
            "country_code": self.country_code,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "source_type": self.source_type,
            "is_verified": self.is_verified,
            "distance_meters": (
                round(self.distance_meters, 2) if self.distance_meters is not None else None
            ),
            "name_similarity": round(self.name_similarity, 4),
            "match_reason": self.match_reason,
        }


@dataclass(frozen=True, slots=True)
class RouteDurationEstimate:
    """Numeric distance & travel duration estimate with ADR-008 provenance (no raw geometries)."""

    mode: RoutingTransportMode
    distance_km: float
    duration_minutes: int
    source_type: RoutingSourceType
    source_ref: str
    attribution_text: str
    observed_at_utc: datetime
    expires_at_utc: datetime | None = None
    is_fallback: bool = False

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "distance_km": round(self.distance_km, 2),
            "duration_minutes": self.duration_minutes,
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "attribution_text": self.attribution_text,
            "observed_at_utc": format_utc_iso(self.observed_at_utc),
            "expires_at_utc": (
                format_utc_iso(self.expires_at_utc) if self.expires_at_utc is not None else None
            ),
            "is_fallback": self.is_fallback,
        }


@dataclass(frozen=True, slots=True)
class StoredPlace:
    """Persisted account-owned Place snapshot (verified provider or private Unverified manual)."""

    id: UUID
    owner_account_id: UUID
    display_name: str
    native_name: str | None
    normalized_name: str
    city: str
    city_key: str
    country_code: str
    iana_timezone: str
    address: str
    category: str
    latitude: float | None
    longitude: float | None
    source_type: PlaceSourceType
    source_ref: str | None
    attribution_text: str
    is_verified: bool
    opening_hours: dict[str, Any] | None
    observed_at_utc: datetime
    expires_at_utc: datetime | None
    notes: str
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    requires_advance_booking: bool = False
    advance_booking_lead_days: int | None = None
    suggested_duration_minutes: int | None = None
    peak_hours: dict[str, Any] | None = None

    @property
    def point(self) -> GeoPoint | None:
        if self.latitude is None or self.longitude is None:
            return None
        return GeoPoint(latitude=self.latitude, longitude=self.longitude)

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "display_name": self.display_name,
            "native_name": self.native_name,
            "normalized_name": self.normalized_name,
            "city": self.city,
            "city_key": self.city_key,
            "country_code": self.country_code,
            "iana_timezone": self.iana_timezone,
            "address": self.address,
            "category": self.category,
            "latitude": format_coordinate_canonical(self.latitude),
            "longitude": format_coordinate_canonical(self.longitude),
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "attribution_text": self.attribution_text,
            "is_verified": self.is_verified,
            "opening_hours": dict(self.opening_hours) if self.opening_hours is not None else None,
            "observed_at_utc": format_utc_iso(self.observed_at_utc),
            "expires_at_utc": (
                format_utc_iso(self.expires_at_utc) if self.expires_at_utc is not None else None
            ),
            "notes": self.notes,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "updated_at": format_utc_iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class StoredTripWishlistItem:
    """Persisted Trip Wishlist entry linking a Trip to an owned Place across shared-city legs."""

    id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    place_id: UUID
    city_key: str
    priority: WishlistPriority
    leg_assignments: tuple[tuple[str, LegAssignmentStatus], ...]
    opening_hours_override: dict[str, Any] | None
    notes: str
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def leg_assignments_dict(self) -> dict[str, LegAssignmentStatus]:
        return dict(sorted(self.leg_assignments))

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "place_id": str(self.place_id),
            "city_key": self.city_key,
            "priority": self.priority,
            "leg_assignments": self.leg_assignments_dict(),
            "opening_hours_override": (
                dict(self.opening_hours_override)
                if self.opening_hours_override is not None
                else None
            ),
            "notes": self.notes,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "updated_at": format_utc_iso(self.updated_at),
        }
