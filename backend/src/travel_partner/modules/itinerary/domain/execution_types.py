"""Pure-Python immutable types, validation, canonical hashing, and adapters for R1.2-B1.

Implements the internal pure domain contract (`execution-rules/v1`) for daily itinerary
execution, conflict evaluation, Ripple Shift, Disruption Recovery, and Live Transport Switch
with zero framework, database, network, storage, or ambient-clock dependencies.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal

from travel_partner.modules.exploration.domain.entities import (
    ScheduleFixity,
    ScheduleItemStatus,
    compute_jcs_sha256,
)
from travel_partner.modules.finance.domain.money import (
    CURRENCY_REGISTRY_VERSION,
    FxRateSnapshot,
    Money,
    MoneyDomainError,
    RoundingMode,
    convert_money,
    get_currency_spec,
)
from travel_partner.modules.itinerary.domain.entities import TripPlan
from travel_partner.modules.itinerary.domain.records import StoredMaterializedEvent
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousPolicy,
    LocalTimeResolutionChoice,
    NonexistentPolicy,
    TimeDomainError,
    TzProvider,
    format_utc_iso,
)

EXECUTION_RULE_SET_VERSION = "execution-rules/v1"
MAX_SCHEDULE_ITEMS_PER_TRIP = 1_000
MIN_LONG_TRAVEL_MINUTES = 15
MAX_LONG_TRAVEL_MINUTES = 300
DEFAULT_LONG_TRAVEL_MINUTES = 60
MIN_CONTINUOUS_DENSITY_HOURS = 2
MAX_CONTINUOUS_DENSITY_HOURS = 12
DEFAULT_CONTINUOUS_DENSITY_HOURS = 5
MAX_RIPPLE_DELTA_MINUTES = 720
LUNCH_WINDOW_START_MINUTE = 11 * 60  # 11:00
LUNCH_WINDOW_END_MINUTE = 14 * 60  # 14:00
DINNER_WINDOW_START_MINUTE = 18 * 60  # 18:00
DINNER_WINDOW_END_MINUTE = 21 * 60  # 21:00

ScheduleItemKind = Literal["SINGLE_PLACE", "FREE_REST", "COMPOSITE_TOUR"]
ExecutionStatus = Literal["PLANNED", "DONE", "SKIPPED"]
ExecutionTimeBasis = Literal["FIXED_INSTANT", "FIXED_LOCAL", "RELATIVE_DAY"]
TransportMode = Literal[
    "WALK",
    "PUBLIC_TRANSIT",
    "TAXI",
    "MOTORBIKE_SELF_DRIVE",
    "CAR_SELF_DRIVE",
    "BIKE",
    "PLANE",
    "TRAIN",
    "BUS",
    "FERRY",
    "PRIVATE_TRANSFER",
    "CUSTOM",
]
PlaceAvailabilityStatus = Literal[
    "KNOWN_OPEN",
    "KNOWN_CLOSED_HOLIDAY",
    "KNOWN_CLOSED_REGULAR",
    "UNKNOWN",
]
TravelEstimateSource = Literal[
    "MANUAL_OVERRIDE",
    "PROVIDER_ESTIMATE",
    "HAVERSINE_OFFLINE",
    "UNKNOWN",
]
ExecutionBookingStatus = Literal["ACTIVE", "NEEDS_REVIEW", "CANCELLED"]
BookingTargetKind = Literal["LEG", "TRANSIT", "BOUNDARY_TRANSIT", "DAY_TRIP"]
ConflictSeverity = Literal["RED", "YELLOW"]
DisruptionTrigger = Literal["DELAY", "CANCELLATION", "PLACE_CLOSED", "BAD_WEATHER"]
BackupAnchorSource = Literal[
    "CURRENT_LOCATION",
    "LAST_COMPLETED_ITEM",
    "NEXT_SCHEDULED_ITEM",
    "UNAVAILABLE",
]
ExecutionOperationKind = Literal[
    "RIPPLE_SHIFT",
    "DISRUPTION_RECOVERY",
    "TRANSPORT_SWITCH",
]
RippleItemActionKind = Literal["SHORTEN", "SKIP_TO_BACKUP", "KEEP_NEEDS_REVIEW"]
DisruptionItemActionKind = Literal[
    "KEEP",
    "SHORTEN",
    "SKIP_TO_BACKUP",
    "DEFER_TO_DAY",
    "SWAP_WITH_BACKUP",
]
DomainEffectKind = Literal[
    "BACKUP_RETURN",
    "NEEDS_REVIEW_FLAG",
    "DEFER_TO_DAY",
    "BACKUP_SWAP",
    "BOOKING_DETACH_INTENT",
    "SEGMENT_TRANSPORT_UPDATE",
    "BUDGET_COST_IMPACT",
]

VALID_ITEM_KINDS: frozenset[str] = frozenset({"SINGLE_PLACE", "FREE_REST", "COMPOSITE_TOUR"})
VALID_FIXITIES: frozenset[str] = frozenset({"FLEXIBLE", "PINNED", "HARD_BOOKING"})
VALID_EXECUTION_STATUSES: frozenset[str] = frozenset({"PLANNED", "DONE", "SKIPPED"})
VALID_SCHEDULE_STATUSES: frozenset[str] = frozenset({"SCHEDULED", "UNSCHEDULED", "NEEDS_REVIEW"})
VALID_TIME_BASES: frozenset[str] = frozenset({"FIXED_INSTANT", "FIXED_LOCAL", "RELATIVE_DAY"})
VALID_TRANSPORT_MODES: frozenset[str] = frozenset(
    {
        "WALK",
        "PUBLIC_TRANSIT",
        "TAXI",
        "MOTORBIKE_SELF_DRIVE",
        "CAR_SELF_DRIVE",
        "BIKE",
        "PLANE",
        "TRAIN",
        "BUS",
        "FERRY",
        "PRIVATE_TRANSFER",
        "CUSTOM",
    }
)
SELF_DRIVE_MODES: frozenset[str] = frozenset({"MOTORBIKE_SELF_DRIVE", "CAR_SELF_DRIVE"})
VALID_AVAILABILITY_STATUSES: frozenset[str] = frozenset(
    {"KNOWN_OPEN", "KNOWN_CLOSED_HOLIDAY", "KNOWN_CLOSED_REGULAR", "UNKNOWN"}
)
VALID_TRAVEL_SOURCES: frozenset[str] = frozenset(
    {"MANUAL_OVERRIDE", "PROVIDER_ESTIMATE", "HAVERSINE_OFFLINE", "UNKNOWN"}
)
VALID_BOOKING_STATUSES: frozenset[str] = frozenset({"ACTIVE", "NEEDS_REVIEW", "CANCELLED"})
VALID_BOOKING_TARGET_KINDS: frozenset[str] = frozenset(
    {"LEG", "TRANSIT", "BOUNDARY_TRANSIT", "DAY_TRIP"}
)
VALID_AMBIGUOUS_POLICIES: frozenset[str] = frozenset({"REJECT", "EARLIER", "LATER"})
VALID_NONEXISTENT_POLICIES: frozenset[str] = frozenset({"REJECT", "NEXT_VALID", "SHIFT_FORWARD"})
VALID_DISRUPTION_TRIGGERS: frozenset[str] = frozenset(
    {"DELAY", "CANCELLATION", "PLACE_CLOSED", "BAD_WEATHER"}
)
VALID_RIPPLE_ACTIONS: frozenset[str] = frozenset({"SHORTEN", "SKIP_TO_BACKUP", "KEEP_NEEDS_REVIEW"})
VALID_DISRUPTION_ACTIONS: frozenset[str] = frozenset(
    {"KEEP", "SHORTEN", "SKIP_TO_BACKUP", "DEFER_TO_DAY", "SWAP_WITH_BACKUP"}
)
RED_CONFLICT_CODES: frozenset[str] = frozenset(
    {
        "PLACE_CLOSED",
        "SCHEDULE_OVERLAP_OR_TRAVEL_GAP",
        "HARD_BOOKING_ENCROACHMENT",
        "DAY_BOUNDARY_OVERFLOW",
    }
)
YELLOW_CONFLICT_CODES: frozenset[str] = frozenset(
    {
        "PEAK_HOURS_OVERLAP",
        "LONG_TRAVEL_SEGMENT",
        "ROUTE_BACKTRACKING",
        "CONTINUOUS_DENSE_SCHEDULE",
        "MISSING_MEAL_WINDOW",
        "SELF_DRIVE_VEHICLE_LEFT_BEHIND",
    }
)

_COORD_DECIMAL_RE = re.compile(r"\A(-?)(0|[1-9][0-9]*)(?:\.([0-9]{1,8}))?\Z")
_INT_STR_RE = re.compile(r"\A-?(0|[1-9][0-9]*)\Z")
_ISO_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_ISO_TIME_RE = re.compile(r"\A([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?\Z")


class ExecutionDomainError(ValueError):
    """Structured fail-closed error for R1.2-B1 pure execution domain rules."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details: dict[str, Any] = dict(details) if details is not None else {}
        super().__init__(f"{code}: {message}")


def require_strict_int(value: object, code: str, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ExecutionDomainError(
            code, f"{field_name} must be a strict int (got {type(value).__name__})."
        )
    return value


def require_strict_bool(value: object, code: str, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ExecutionDomainError(
            code, f"{field_name} must be a bool (got {type(value).__name__})."
        )
    return value


def require_non_empty_id(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ExecutionDomainError(
            "INVALID_IDENTIFIER",
            f"{field_name} must be a non-empty trimmed string.",
        )
    return value


def require_enum(value: object, allowed: frozenset[str], field_name: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ExecutionDomainError(
            "INVALID_ENUM",
            f"Invalid {field_name}: {value!r}.",
            details={"field": field_name},
        )
    return value


def parse_exact_minor_int(value: object, field_name: str) -> int:
    if isinstance(value, bool):
        raise ExecutionDomainError("INVALID_MONEY_VALUE", f"{field_name} cannot be bool.")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _INT_STR_RE.fullmatch(value) is not None and value != "-0":
        return int(value)
    raise ExecutionDomainError(
        "INVALID_MONEY_VALUE",
        f"{field_name} must be an exact integer or canonical integer string.",
    )


def parse_iso_date_strict(raw: object, field_name: str) -> date:
    if not isinstance(raw, str) or _ISO_DATE_RE.fullmatch(raw) is None:
        raise ExecutionDomainError("INVALID_TIME_VALUE", f"{field_name} must be YYYY-MM-DD.")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} is not a valid calendar date: {raw!r}."
        ) from exc


def parse_local_time_strict(raw: object, field_name: str) -> tuple[time, str]:
    """Parse HH:MM or HH:MM:SS and return (naive time, canonical HH:MM:SS string)."""
    if not isinstance(raw, str):
        raise ExecutionDomainError("INVALID_TIME_VALUE", f"{field_name} must be a time string.")
    match = _ISO_TIME_RE.fullmatch(raw)
    if match is None:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} must be HH:MM or HH:MM:SS: {raw!r}."
        )
    hour = int(match.group(1))
    minute = int(match.group(2))
    second = int(match.group(3) or "0")
    try:
        parsed = time(hour=hour, minute=minute, second=second)
    except ValueError as exc:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} out of range: {raw!r}."
        ) from exc
    return parsed, parsed.strftime("%H:%M:%S")


def parse_utc_instant_strict(raw: object, field_name: str) -> tuple[datetime, str]:
    """Parse strict UTC ISO-8601 timestamp and return (UTC datetime, canonical ...Z string)."""
    if not isinstance(raw, str) or not raw:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} must be a UTC ISO-8601 string."
        )
    if not (raw.endswith("Z") or raw.endswith("+00:00") or raw.endswith("-00:00")):
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE",
            f"{field_name} must be strictly UTC (ending in Z or +00:00): {raw!r}.",
        )
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} is not valid ISO-8601: {raw!r}."
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} must carry zero UTC offset."
        )
    utc_dt = parsed.astimezone(UTC)
    if utc_dt.microsecond != 0:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} must have whole-second precision."
        )
    return utc_dt, format_utc_iso(utc_dt)


def validate_iana_timezone(
    iana_timezone: object,
    field_name: str,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> str:
    if not isinstance(iana_timezone, str) or not iana_timezone:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"{field_name} must be a non-empty IANA timezone."
        )
    try:
        _ = tz_provider.get_tzinfo(iana_timezone)
    except TimeDomainError as exc:
        raise ExecutionDomainError("INVALID_TIME_VALUE", exc.message) from exc
    return iana_timezone


def _parse_canonical_coord(raw: object, min_val: float, max_val: float, field_name: str) -> str:
    if not isinstance(raw, str) or _COORD_DECIMAL_RE.fullmatch(raw) is None:
        raise ExecutionDomainError(
            "INVALID_COORDINATES",
            f"{field_name} must be a canonical decimal coordinate string (got {raw!r}).",
        )
    val = float(raw)
    if not math.isfinite(val) or val < min_val or val > max_val:
        raise ExecutionDomainError(
            "INVALID_COORDINATES",
            f"{field_name} out of bounds [{min_val}, {max_val}]: {raw!r}.",
        )
    if raw.startswith("-") and val == 0.0:
        raise ExecutionDomainError(
            "INVALID_COORDINATES", f"{field_name} must not be negative zero."
        )
    return raw


@dataclass(frozen=True, slots=True)
class GeoPoint:
    """Float-free canonical geographic point (serialized as strings in JCS hashes)."""

    lat: str
    lon: str

    def __post_init__(self) -> None:
        _parse_canonical_coord(self.lat, -90.0, 90.0, "GeoPoint.lat")
        _parse_canonical_coord(self.lon, -180.0, 180.0, "GeoPoint.lon")

    @property
    def lat_deg(self) -> float:
        return float(self.lat)

    @property
    def lon_deg(self) -> float:
        return float(self.lon)

    def to_canonical_dict(self) -> dict[str, str]:
        return {"lat": self.lat, "lon": self.lon}


@dataclass(frozen=True, slots=True)
class LocalTimeWindow:
    """Half-day/cross-midnight destination-local minute interval `[start_minute, end_minute]`."""

    start_minute: int
    end_minute: int

    def __post_init__(self) -> None:
        s = require_strict_int(self.start_minute, "INVALID_TIME_VALUE", "start_minute")
        e = require_strict_int(self.end_minute, "INVALID_TIME_VALUE", "end_minute")
        if s < 0 or s >= 1440:
            raise ExecutionDomainError(
                "INVALID_TIME_VALUE", f"start_minute must be in 0..1439 (got {s})."
            )
        if e <= s or e > 2880:
            raise ExecutionDomainError(
                "INVALID_TIME_VALUE", f"end_minute must satisfy start < end <= 2880 (got {e})."
            )

    def to_canonical_dict(self) -> dict[str, int]:
        return {"start_minute": self.start_minute, "end_minute": self.end_minute}


@dataclass(frozen=True, slots=True)
class SourceRevisions:
    """Explicit concurrency & snapshot revision vector bound into preview hashes."""

    trip_version: int
    plan_revision: int
    settings_revision: int
    item_revisions: tuple[tuple[str, int], ...]
    booking_revisions: tuple[tuple[str, int], ...]
    availability_revision: str
    travel_estimates_revision: str

    def __post_init__(self) -> None:
        for fname, val in (
            ("trip_version", self.trip_version),
            ("plan_revision", self.plan_revision),
            ("settings_revision", self.settings_revision),
        ):
            v = require_strict_int(val, "INVALID_REVISION", fname)
            if v < 1:
                raise ExecutionDomainError("INVALID_REVISION", f"{fname} must be >= 1.")
        require_non_empty_id(self.availability_revision, "availability_revision")
        require_non_empty_id(self.travel_estimates_revision, "travel_estimates_revision")

        seen_items: set[str] = set()
        for item_id, rev in self.item_revisions:
            require_non_empty_id(item_id, "item_revisions.key")
            r = require_strict_int(rev, "INVALID_REVISION", f"item_revisions[{item_id}]")
            if r < 1:
                raise ExecutionDomainError("INVALID_REVISION", "Item revision must be >= 1.")
            if item_id in seen_items:
                raise ExecutionDomainError("DUPLICATE_ID", f"Duplicate item revision: {item_id}")
            seen_items.add(item_id)

        seen_bks: set[str] = set()
        for bk_id, rev in self.booking_revisions:
            require_non_empty_id(bk_id, "booking_revisions.key")
            r = require_strict_int(rev, "INVALID_REVISION", f"booking_revisions[{bk_id}]")
            if r < 1:
                raise ExecutionDomainError("INVALID_REVISION", "Booking revision must be >= 1.")
            if bk_id in seen_bks:
                raise ExecutionDomainError("DUPLICATE_ID", f"Duplicate booking revision: {bk_id}")
            seen_bks.add(bk_id)

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "availability_revision": self.availability_revision,
            "booking_revisions": {k: v for k, v in sorted(self.booking_revisions)},
            "item_revisions": {k: v for k, v in sorted(self.item_revisions)},
            "plan_revision": self.plan_revision,
            "settings_revision": self.settings_revision,
            "travel_estimates_revision": self.travel_estimates_revision,
            "trip_version": self.trip_version,
        }


@dataclass(frozen=True, slots=True)
class TripWarningSettings:
    """Trip-scoped Yellow warning thresholds and per-category enable switches (BR-04.10)."""

    long_travel_minutes: int = DEFAULT_LONG_TRAVEL_MINUTES
    continuous_density_hours: int = DEFAULT_CONTINUOUS_DENSITY_HOURS
    peak_overlap_enabled: bool = True
    long_travel_enabled: bool = True
    backtracking_enabled: bool = True
    continuous_density_enabled: bool = True
    missing_meal_enabled: bool = True

    def __post_init__(self) -> None:
        lt = require_strict_int(
            self.long_travel_minutes, "INVALID_WARNING_THRESHOLD", "long_travel_minutes"
        )
        if not (MIN_LONG_TRAVEL_MINUTES <= lt <= MAX_LONG_TRAVEL_MINUTES):
            raise ExecutionDomainError(
                "INVALID_WARNING_THRESHOLD",
                f"long_travel_minutes must be in 15..300 (got {lt}).",
            )
        cd = require_strict_int(
            self.continuous_density_hours, "INVALID_WARNING_THRESHOLD", "continuous_density_hours"
        )
        if not (MIN_CONTINUOUS_DENSITY_HOURS <= cd <= MAX_CONTINUOUS_DENSITY_HOURS):
            raise ExecutionDomainError(
                "INVALID_WARNING_THRESHOLD",
                f"continuous_density_hours must be in 2..12 (got {cd}).",
            )
        for fname in (
            "peak_overlap_enabled",
            "long_travel_enabled",
            "backtracking_enabled",
            "continuous_density_enabled",
            "missing_meal_enabled",
        ):
            require_strict_bool(getattr(self, fname), "INVALID_WARNING_THRESHOLD", fname)

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "backtracking_enabled": self.backtracking_enabled,
            "continuous_density_enabled": self.continuous_density_enabled,
            "continuous_density_hours": self.continuous_density_hours,
            "long_travel_enabled": self.long_travel_enabled,
            "long_travel_minutes": self.long_travel_minutes,
            "missing_meal_enabled": self.missing_meal_enabled,
            "peak_overlap_enabled": self.peak_overlap_enabled,
        }


@dataclass(frozen=True, slots=True)
class WarningDismissal:
    """Individual Yellow warning dismissal bound to finding fingerprint and material input hash."""

    finding_fingerprint: str
    finding_code: str
    input_revision_hash: str

    def __post_init__(self) -> None:
        require_non_empty_id(self.finding_fingerprint, "finding_fingerprint")
        require_non_empty_id(self.finding_code, "finding_code")
        require_non_empty_id(self.input_revision_hash, "input_revision_hash")

    def to_canonical_dict(self) -> dict[str, str]:
        return {
            "finding_code": self.finding_code,
            "finding_fingerprint": self.finding_fingerprint,
            "input_revision_hash": self.input_revision_hash,
        }


@dataclass(frozen=True, slots=True)
class PlaceAvailability:
    """Shared Place reference opening/peak/location snapshot for a local calendar date."""

    place_id: str
    local_date: str
    status: PlaceAvailabilityStatus
    opening_windows: tuple[LocalTimeWindow, ...] = ()
    previous_day_overnight_windows: tuple[LocalTimeWindow, ...] = ()
    peak_windows: tuple[LocalTimeWindow, ...] = ()
    location: GeoPoint | None = None
    is_meal_venue: bool = False
    indoor_suitable: bool = True

    def __post_init__(self) -> None:
        require_non_empty_id(self.place_id, "PlaceAvailability.place_id")
        parse_iso_date_strict(self.local_date, "PlaceAvailability.local_date")
        require_enum(self.status, VALID_AVAILABILITY_STATUSES, "PlaceAvailability.status")
        require_strict_bool(self.is_meal_venue, "INVALID_ENUM", "is_meal_venue")
        require_strict_bool(self.indoor_suitable, "INVALID_ENUM", "indoor_suitable")

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "indoor_suitable": self.indoor_suitable,
            "is_meal_venue": self.is_meal_venue,
            "local_date": self.local_date,
            "location": self.location.to_canonical_dict() if self.location is not None else None,
            "opening_windows": [
                w.to_canonical_dict()
                for w in sorted(self.opening_windows, key=lambda x: (x.start_minute, x.end_minute))
            ],
            "peak_windows": [
                w.to_canonical_dict()
                for w in sorted(self.peak_windows, key=lambda x: (x.start_minute, x.end_minute))
            ],
            "place_id": self.place_id,
            "previous_day_overnight_windows": [
                w.to_canonical_dict()
                for w in sorted(
                    self.previous_day_overnight_windows,
                    key=lambda x: (x.start_minute, x.end_minute),
                )
            ],
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class PlaceOpeningOverride:
    """Trip-only opening-hours override with mandatory reason (never mutates shared Place)."""

    place_id: str
    local_date: str
    reason: str
    is_closed: bool = False
    windows: tuple[LocalTimeWindow, ...] = ()

    def __post_init__(self) -> None:
        require_non_empty_id(self.place_id, "PlaceOpeningOverride.place_id")
        if self.local_date != "*":
            parse_iso_date_strict(self.local_date, "PlaceOpeningOverride.local_date")
        require_non_empty_id(self.reason, "PlaceOpeningOverride.reason")
        require_strict_bool(self.is_closed, "INVALID_ENUM", "PlaceOpeningOverride.is_closed")
        if not self.is_closed and len(self.windows) == 0:
            raise ExecutionDomainError(
                "INVALID_TIME_VALUE",
                "Open PlaceOpeningOverride must supply at least one LocalTimeWindow.",
            )

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "is_closed": self.is_closed,
            "local_date": self.local_date,
            "place_id": self.place_id,
            "reason": self.reason,
            "windows": [
                w.to_canonical_dict()
                for w in sorted(self.windows, key=lambda x: (x.start_minute, x.end_minute))
            ],
        }


@dataclass(frozen=True, slots=True)
class TravelEstimate:
    """Explicit segment travel estimate; unknown duration/cost stays None (never fabricated)."""

    from_item_id: str
    to_item_id: str
    mode: TransportMode
    duration_minutes: int | None = None
    cost_minor: int | None = None
    cost_currency: str | None = None
    fx_snapshot: FxRateSnapshot | None = None
    source: TravelEstimateSource = "PROVIDER_ESTIMATE"
    backtracking_detected: bool | None = None

    def __post_init__(self) -> None:
        require_non_empty_id(self.from_item_id, "TravelEstimate.from_item_id")
        require_non_empty_id(self.to_item_id, "TravelEstimate.to_item_id")
        require_enum(self.mode, VALID_TRANSPORT_MODES, "TravelEstimate.mode")
        require_enum(self.source, VALID_TRAVEL_SOURCES, "TravelEstimate.source")
        if self.duration_minutes is not None:
            d = require_strict_int(
                self.duration_minutes, "INVALID_DURATION", "TravelEstimate.duration_minutes"
            )
            if d < 0:
                raise ExecutionDomainError(
                    "INVALID_DURATION", "TravelEstimate.duration_minutes must be >= 0."
                )
        if self.cost_minor is not None:
            c = parse_exact_minor_int(self.cost_minor, "TravelEstimate.cost_minor")
            if c < 0:
                raise ExecutionDomainError(
                    "INVALID_MONEY_VALUE", "TravelEstimate.cost_minor must be >= 0."
                )
            if self.cost_currency is None:
                raise ExecutionDomainError(
                    "INVALID_MONEY_VALUE",
                    "TravelEstimate.cost_currency is required when cost_minor is provided.",
                )
            try:
                get_currency_spec(self.cost_currency)
            except MoneyDomainError as exc:
                raise ExecutionDomainError("INVALID_MONEY_VALUE", exc.message) from exc
        if self.backtracking_detected is not None:
            require_strict_bool(
                self.backtracking_detected, "INVALID_ENUM", "TravelEstimate.backtracking_detected"
            )

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "backtracking_detected": self.backtracking_detected,
            "cost_currency": self.cost_currency,
            "cost_minor": str(self.cost_minor) if self.cost_minor is not None else None,
            "duration_minutes": self.duration_minutes,
            "from_item_id": self.from_item_id,
            "fx_snapshot": serialize_fx_snapshot(self.fx_snapshot),
            "mode": self.mode,
            "source": self.source,
            "to_item_id": self.to_item_id,
        }


def serialize_fx_snapshot(snapshot: FxRateSnapshot | None) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    return {
        "base_currency": snapshot.base_currency,
        "currency_registry_version": snapshot.currency_registry_version,
        "observed_at_utc": snapshot.observed_at_utc,
        "quote_currency": snapshot.quote_currency,
        "rate": snapshot.rate,
        "rounding_mode": snapshot.rounding_mode,
        "snapshot_id": snapshot.snapshot_id,
        "source_ref": snapshot.source_ref,
        "source_type": snapshot.source_type,
    }


def convert_minor_to_trip_currency(
    *,
    amount_minor: int,
    currency: str,
    trip_currency: str,
    fx_snapshot: FxRateSnapshot | None,
) -> int:
    """Convert exact integer minor units into `trip_currency` using ADR-005 Money/FX."""
    try:
        money = Money(amount_minor=amount_minor, currency=currency)
        if currency == trip_currency:
            return money.amount_minor
        if fx_snapshot is None:
            raise ExecutionDomainError(
                "CURRENCY_MISMATCH",
                f"FX snapshot required to convert {currency} -> {trip_currency}.",
            )
        if fx_snapshot.base_currency != currency or fx_snapshot.quote_currency != trip_currency:
            raise ExecutionDomainError(
                "CURRENCY_MISMATCH",
                f"FX snapshot {fx_snapshot.base_currency}->{fx_snapshot.quote_currency} "
                f"does not match {currency}->{trip_currency}.",
            )
        converted = convert_money(money, fx_snapshot)
        return converted.converted.amount_minor
    except MoneyDomainError as exc:
        code = "CURRENCY_MISMATCH" if "CURRENCY" in exc.code else "INVALID_MONEY_VALUE"
        raise ExecutionDomainError(code, exc.message) from exc


@dataclass(frozen=True, slots=True)
class BookingSnapshot:
    """Immutable booking record protected across Ripple, Disruption, and Transport Switch."""

    booking_id: str
    title: str
    is_hard_booking: bool
    target_kind: BookingTargetKind
    target_id: str
    status: ExecutionBookingStatus
    time_basis: ExecutionTimeBasis
    iana_timezone: str
    start_utc: str | None = None
    end_utc: str | None = None
    local_date: str | None = None
    local_time: str | None = None
    check_in_buffer_minutes: int = 0
    tzdb_version: str | None = None
    version: int = 1

    def __post_init__(self) -> None:
        require_non_empty_id(self.booking_id, "BookingSnapshot.booking_id")
        require_non_empty_id(self.title, "BookingSnapshot.title")
        require_strict_bool(self.is_hard_booking, "INVALID_ENUM", "BookingSnapshot.is_hard_booking")
        require_enum(self.target_kind, VALID_BOOKING_TARGET_KINDS, "BookingSnapshot.target_kind")
        require_non_empty_id(self.target_id, "BookingSnapshot.target_id")
        require_enum(self.status, VALID_BOOKING_STATUSES, "BookingSnapshot.status")
        require_enum(self.time_basis, VALID_TIME_BASES, "BookingSnapshot.time_basis")
        buf = require_strict_int(
            self.check_in_buffer_minutes, "INVALID_DURATION", "check_in_buffer_minutes"
        )
        if buf < 0:
            raise ExecutionDomainError(
                "INVALID_DURATION", "BookingSnapshot.check_in_buffer_minutes must be >= 0."
            )
        ver = require_strict_int(self.version, "INVALID_REVISION", "BookingSnapshot.version")
        if ver < 1:
            raise ExecutionDomainError("INVALID_REVISION", "BookingSnapshot.version must be >= 1.")
        if self.start_utc is not None:
            parse_utc_instant_strict(self.start_utc, "BookingSnapshot.start_utc")
        if self.end_utc is not None:
            parse_utc_instant_strict(self.end_utc, "BookingSnapshot.end_utc")
        if self.local_date is not None:
            parse_iso_date_strict(self.local_date, "BookingSnapshot.local_date")
        if self.local_time is not None:
            parse_local_time_strict(self.local_time, "BookingSnapshot.local_time")

    def to_canonical_dict(self) -> dict[str, Any]:
        norm_start = (
            parse_utc_instant_strict(self.start_utc, "BookingSnapshot.start_utc")[1]
            if self.start_utc is not None
            else None
        )
        norm_end = (
            parse_utc_instant_strict(self.end_utc, "BookingSnapshot.end_utc")[1]
            if self.end_utc is not None
            else None
        )
        norm_lt = (
            parse_local_time_strict(self.local_time, "BookingSnapshot.local_time")[1]
            if self.local_time is not None
            else None
        )
        return {
            "booking_id": self.booking_id,
            "check_in_buffer_minutes": self.check_in_buffer_minutes,
            "end_utc": norm_end,
            "iana_timezone": self.iana_timezone,
            "is_hard_booking": self.is_hard_booking,
            "local_date": self.local_date,
            "local_time": norm_lt,
            "start_utc": norm_start,
            "status": self.status,
            "target_id": self.target_id,
            "target_kind": self.target_kind,
            "time_basis": self.time_basis,
            "title": self.title,
            "tzdb_version": self.tzdb_version,
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class LegExecutionContext:
    """Leg metadata & transport defaults supplied to the pure execution domain."""

    leg_id: str
    city_code: str
    country_code: str
    iana_timezone: str
    start_day: int
    end_day: int
    default_transport_mode: TransportMode = "PUBLIC_TRANSIT"
    max_walk_minutes: int | None = 15
    prefer_door_to_door: bool = False
    day_trip_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        require_non_empty_id(self.leg_id, "LegExecutionContext.leg_id")
        require_non_empty_id(self.city_code, "LegExecutionContext.city_code")
        require_non_empty_id(self.country_code, "LegExecutionContext.country_code")
        sd = require_strict_int(self.start_day, "INVALID_TIME_VALUE", "Leg.start_day")
        ed = require_strict_int(self.end_day, "INVALID_TIME_VALUE", "Leg.end_day")
        if sd < 1 or ed < sd or ed > 90:
            raise ExecutionDomainError("INVALID_TIME_VALUE", f"Invalid leg day bounds {sd}..{ed}.")
        require_enum(
            self.default_transport_mode, VALID_TRANSPORT_MODES, "Leg.default_transport_mode"
        )
        if self.max_walk_minutes is not None:
            mw = require_strict_int(self.max_walk_minutes, "INVALID_DURATION", "max_walk_minutes")
            if not (5 <= mw <= 60):
                raise ExecutionDomainError(
                    "INVALID_DURATION", f"max_walk_minutes must be 5..60 or None (got {mw})."
                )
        require_strict_bool(self.prefer_door_to_door, "INVALID_ENUM", "prefer_door_to_door")
        for dt_id in self.day_trip_ids:
            require_non_empty_id(dt_id, "Leg.day_trip_ids")

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "city_code": self.city_code,
            "country_code": self.country_code,
            "day_trip_ids": sorted(self.day_trip_ids),
            "default_transport_mode": self.default_transport_mode,
            "end_day": self.end_day,
            "iana_timezone": self.iana_timezone,
            "leg_id": self.leg_id,
            "max_walk_minutes": self.max_walk_minutes,
            "prefer_door_to_door": self.prefer_door_to_door,
            "start_day": self.start_day,
        }


@dataclass(frozen=True, slots=True)
class ExecutionScheduleItem:
    """Immutable schedule item carrying full identity, fixity, and TIME-01 provenance."""

    item_id: str
    title: str
    kind: ScheduleItemKind
    fixity: ScheduleFixity
    execution_status: ExecutionStatus
    schedule_status: ScheduleItemStatus
    leg_id: str
    day_index: int
    time_basis: ExecutionTimeBasis
    iana_timezone: str
    duration_minutes: int
    day_trip_id: str | None = None
    # FIXED_INSTANT fields
    start_utc: str | None = None
    end_utc: str | None = None
    original_local_date: str | None = None
    original_local_time: str | None = None
    # FIXED_LOCAL / RELATIVE_DAY fields
    local_date: str | None = None
    local_time: str | None = None
    ambiguous_policy: AmbiguousPolicy = "REJECT"
    nonexistent_policy: NonexistentPolicy = "REJECT"
    fold: Literal[0, 1] | None = None
    offset_at_confirmation_seconds: int | None = None
    tzdb_version: str | None = None
    # Activity semantics
    place_id: str | None = None
    child_place_ids: tuple[str, ...] = ()
    meals_included: bool = False
    is_meal: bool = False
    is_must_go: bool = False
    min_duration_minutes: int | None = None
    booking_id: str | None = None
    check_in_buffer_minutes: int = 0
    incoming_transport_mode: TransportMode | None = None
    location: GeoPoint | None = None
    indoor_suitable: bool | None = None
    version: int = 1

    def __post_init__(self) -> None:
        require_non_empty_id(self.item_id, "ExecutionScheduleItem.item_id")
        require_non_empty_id(self.title, "ExecutionScheduleItem.title")
        require_enum(self.kind, VALID_ITEM_KINDS, "ExecutionScheduleItem.kind")
        require_enum(self.fixity, VALID_FIXITIES, "ExecutionScheduleItem.fixity")
        require_enum(
            self.execution_status,
            VALID_EXECUTION_STATUSES,
            "ExecutionScheduleItem.execution_status",
        )
        require_enum(
            self.schedule_status, VALID_SCHEDULE_STATUSES, "ExecutionScheduleItem.schedule_status"
        )
        require_non_empty_id(self.leg_id, "ExecutionScheduleItem.leg_id")
        day_i = require_strict_int(self.day_index, "INVALID_TIME_VALUE", "day_index")
        if not (1 <= day_i <= 90):
            raise ExecutionDomainError("INVALID_TIME_VALUE", f"day_index must be 1..90 ({day_i}).")
        require_enum(self.time_basis, VALID_TIME_BASES, "ExecutionScheduleItem.time_basis")
        dur = require_strict_int(self.duration_minutes, "INVALID_DURATION", "duration_minutes")
        if dur <= 0:
            raise ExecutionDomainError("INVALID_DURATION", "duration_minutes must be > 0.")
        require_enum(self.ambiguous_policy, VALID_AMBIGUOUS_POLICIES, "ambiguous_policy")
        require_enum(self.nonexistent_policy, VALID_NONEXISTENT_POLICIES, "nonexistent_policy")
        if self.fold is not None and self.fold not in (0, 1):
            raise ExecutionDomainError("INVALID_TIME_VALUE", f"fold must be 0 or 1 ({self.fold}).")
        buf = require_strict_int(
            self.check_in_buffer_minutes, "INVALID_DURATION", "check_in_buffer_minutes"
        )
        if buf < 0:
            raise ExecutionDomainError("INVALID_DURATION", "check_in_buffer_minutes must be >= 0.")
        if self.min_duration_minutes is not None:
            md = require_strict_int(
                self.min_duration_minutes, "INVALID_DURATION", "min_duration_minutes"
            )
            if md <= 0 or md > dur:
                raise ExecutionDomainError(
                    "INVALID_DURATION", "min_duration_minutes must be in 1..duration_minutes."
                )
        if self.incoming_transport_mode is not None:
            require_enum(
                self.incoming_transport_mode, VALID_TRANSPORT_MODES, "incoming_transport_mode"
            )
        ver = require_strict_int(self.version, "INVALID_REVISION", "ExecutionScheduleItem.version")
        if ver < 1:
            raise ExecutionDomainError("INVALID_REVISION", "item version must be >= 1.")

        if self.time_basis == "FIXED_INSTANT":
            if self.start_utc is None or self.end_utc is None:
                raise ExecutionDomainError(
                    "INVALID_TIME_VALUE",
                    f"FIXED_INSTANT item {self.item_id} requires start_utc and end_utc.",
                )
            s_dt, _ = parse_utc_instant_strict(self.start_utc, "start_utc")
            e_dt, _ = parse_utc_instant_strict(self.end_utc, "end_utc")
            if e_dt <= s_dt:
                raise ExecutionDomainError(
                    "INVALID_DURATION",
                    f"FIXED_INSTANT item {self.item_id} end_utc must be strictly after start_utc.",
                )
        elif self.time_basis == "FIXED_LOCAL":
            if self.local_date is None or self.local_time is None:
                raise ExecutionDomainError(
                    "INVALID_TIME_VALUE",
                    f"FIXED_LOCAL item {self.item_id} requires local_date and local_time.",
                )
            parse_iso_date_strict(self.local_date, "local_date")
            parse_local_time_strict(self.local_time, "local_time")
        else:
            # RELATIVE_DAY MUST NEVER carry fabricated UTC instants.
            if self.start_utc is not None or self.end_utc is not None:
                raise ExecutionDomainError(
                    "INVALID_TIME_VALUE",
                    f"RELATIVE_DAY item {self.item_id} must not carry fabricated UTC instants.",
                )
            if self.local_time is not None:
                parse_local_time_strict(self.local_time, "local_time")

        if self.day_trip_id is not None:
            require_non_empty_id(self.day_trip_id, "day_trip_id")
        if self.place_id is not None:
            require_non_empty_id(self.place_id, "place_id")
        for cid in self.child_place_ids:
            require_non_empty_id(cid, "child_place_ids")
        if self.booking_id is not None:
            require_non_empty_id(self.booking_id, "booking_id")

    def to_canonical_dict(self) -> dict[str, Any]:
        norm_start = (
            parse_utc_instant_strict(self.start_utc, "start_utc")[1]
            if self.start_utc is not None
            else None
        )
        norm_end = (
            parse_utc_instant_strict(self.end_utc, "end_utc")[1]
            if self.end_utc is not None
            else None
        )
        norm_lt = (
            parse_local_time_strict(self.local_time, "local_time")[1]
            if self.local_time is not None
            else None
        )
        norm_orig_lt = (
            parse_local_time_strict(self.original_local_time, "original_local_time")[1]
            if self.original_local_time is not None
            else None
        )
        return {
            "ambiguous_policy": self.ambiguous_policy,
            "booking_id": self.booking_id,
            "check_in_buffer_minutes": self.check_in_buffer_minutes,
            "child_place_ids": sorted(self.child_place_ids),
            "day_index": self.day_index,
            "day_trip_id": self.day_trip_id,
            "duration_minutes": self.duration_minutes,
            "end_utc": norm_end,
            "execution_status": self.execution_status,
            "fixity": self.fixity,
            "fold": self.fold,
            "iana_timezone": self.iana_timezone,
            "incoming_transport_mode": self.incoming_transport_mode,
            "indoor_suitable": self.indoor_suitable,
            "is_meal": self.is_meal,
            "is_must_go": self.is_must_go,
            "item_id": self.item_id,
            "kind": self.kind,
            "leg_id": self.leg_id,
            "local_date": self.local_date,
            "local_time": norm_lt,
            "location": self.location.to_canonical_dict() if self.location is not None else None,
            "meals_included": self.meals_included,
            "min_duration_minutes": self.min_duration_minutes,
            "nonexistent_policy": self.nonexistent_policy,
            "offset_at_confirmation_seconds": self.offset_at_confirmation_seconds,
            "original_local_date": self.original_local_date,
            "original_local_time": norm_orig_lt,
            "place_id": self.place_id,
            "schedule_status": self.schedule_status,
            "start_utc": norm_start,
            "time_basis": self.time_basis,
            "title": self.title,
            "tzdb_version": self.tzdb_version,
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class BackupCandidate:
    """Supplied Backup wishlist place candidate for Disruption swap ranking."""

    place_id: str
    title: str
    leg_id: str
    day_trip_id: str | None = None
    location: GeoPoint | None = None
    suggested_duration_minutes: int = 60
    indoor_suitable: bool = True
    is_must_go: bool = False

    def __post_init__(self) -> None:
        require_non_empty_id(self.place_id, "BackupCandidate.place_id")
        require_non_empty_id(self.title, "BackupCandidate.title")
        require_non_empty_id(self.leg_id, "BackupCandidate.leg_id")
        if self.day_trip_id is not None:
            require_non_empty_id(self.day_trip_id, "BackupCandidate.day_trip_id")
        dur = require_strict_int(
            self.suggested_duration_minutes, "INVALID_DURATION", "suggested_duration_minutes"
        )
        if dur <= 0:
            raise ExecutionDomainError(
                "INVALID_DURATION", "suggested_duration_minutes must be > 0."
            )

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "day_trip_id": self.day_trip_id,
            "indoor_suitable": self.indoor_suitable,
            "is_must_go": self.is_must_go,
            "leg_id": self.leg_id,
            "location": self.location.to_canonical_dict() if self.location is not None else None,
            "place_id": self.place_id,
            "suggested_duration_minutes": self.suggested_duration_minutes,
            "title": self.title,
        }


@dataclass(frozen=True, slots=True)
class ExecutionScheduleContext:
    """Complete immutable input snapshot for conflict evaluation and execution previews."""

    trip_id: str
    plan_id: str
    trip_currency: str
    source_revisions: SourceRevisions
    legs: tuple[LegExecutionContext, ...]
    items: tuple[ExecutionScheduleItem, ...]
    bookings: tuple[BookingSnapshot, ...] = ()
    warning_settings: TripWarningSettings = TripWarningSettings()
    place_availabilities: tuple[PlaceAvailability, ...] = ()
    opening_overrides: tuple[PlaceOpeningOverride, ...] = ()
    travel_estimates: tuple[TravelEstimate, ...] = ()
    dismissals: tuple[WarningDismissal, ...] = ()
    backup_candidates: tuple[BackupCandidate, ...] = ()
    tzdb_version: str = ""
    device_timezone: str = "UTC"

    def to_canonical_dict(self, *, tzdb_version: str) -> dict[str, Any]:
        """Serialize every behavior-relevant field for JCS hashing (excludes device_timezone)."""
        return {
            "backup_candidates": [
                b.to_canonical_dict()
                for b in sorted(self.backup_candidates, key=lambda x: x.place_id)
            ],
            "bookings": [
                b.to_canonical_dict() for b in sorted(self.bookings, key=lambda x: x.booking_id)
            ],
            "dismissals": [
                d.to_canonical_dict()
                for d in sorted(
                    self.dismissals,
                    key=lambda x: (x.finding_fingerprint, x.input_revision_hash, x.finding_code),
                )
            ],
            "items": [it.to_canonical_dict() for it in sorted(self.items, key=lambda x: x.item_id)],
            "legs": [leg.to_canonical_dict() for leg in self.legs],
            "opening_overrides": [
                o.to_canonical_dict()
                for o in sorted(
                    self.opening_overrides, key=lambda x: (x.place_id, x.local_date, x.reason)
                )
            ],
            "place_availabilities": [
                p.to_canonical_dict()
                for p in sorted(self.place_availabilities, key=lambda x: (x.place_id, x.local_date))
            ],
            "plan_id": self.plan_id,
            "source_revisions": self.source_revisions.to_canonical_dict(),
            "travel_estimates": [
                t.to_canonical_dict()
                for t in sorted(
                    self.travel_estimates,
                    key=lambda x: (x.from_item_id, x.to_item_id, x.mode),
                )
            ],
            "trip_currency": self.trip_currency,
            "trip_id": self.trip_id,
            "tzdb_version": tzdb_version,
            "warning_settings": self.warning_settings.to_canonical_dict(),
        }


def validate_execution_context(
    context: ExecutionScheduleContext,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> str:
    """Validate all structural, scope, bound, enum, currency, and IANA invariants.

    Returns the effective `tzdb_version` used for evaluation.
    """
    require_non_empty_id(context.trip_id, "trip_id")
    require_non_empty_id(context.plan_id, "plan_id")
    try:
        get_currency_spec(context.trip_currency)
    except MoneyDomainError as exc:
        raise ExecutionDomainError("INVALID_MONEY_VALUE", exc.message) from exc

    validate_iana_timezone(context.device_timezone, "device_timezone", tz_provider=tz_provider)
    if len(context.items) > MAX_SCHEDULE_ITEMS_PER_TRIP:
        raise ExecutionDomainError(
            "SCHEDULE_ITEM_LIMIT_EXCEEDED",
            f"Schedule item count {len(context.items)} exceeds hard cap "
            f"{MAX_SCHEDULE_ITEMS_PER_TRIP}.",
            details={"count": len(context.items), "limit": MAX_SCHEDULE_ITEMS_PER_TRIP},
        )

    leg_by_id: dict[str, LegExecutionContext] = {}
    all_day_trip_to_leg: dict[str, str] = {}
    for leg in context.legs:
        if leg.leg_id in leg_by_id:
            raise ExecutionDomainError("DUPLICATE_ID", f"Duplicate leg_id: {leg.leg_id}")
        validate_iana_timezone(
            leg.iana_timezone, f"leg[{leg.leg_id}].iana_timezone", tz_provider=tz_provider
        )
        leg_by_id[leg.leg_id] = leg
        for dt_id in leg.day_trip_ids:
            if dt_id in all_day_trip_to_leg:
                raise ExecutionDomainError("DUPLICATE_ID", f"Duplicate day_trip_id: {dt_id}")
            all_day_trip_to_leg[dt_id] = leg.leg_id

    booking_by_id: dict[str, BookingSnapshot] = {}
    for bk in context.bookings:
        if bk.booking_id in booking_by_id:
            raise ExecutionDomainError("DUPLICATE_ID", f"Duplicate booking_id: {bk.booking_id}")
        validate_iana_timezone(
            bk.iana_timezone, f"booking[{bk.booking_id}].iana_timezone", tz_provider=tz_provider
        )
        if bk.target_kind == "LEG" and bk.target_id not in leg_by_id:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"Booking {bk.booking_id} targets unknown leg {bk.target_id}.",
            )
        if bk.target_kind == "DAY_TRIP" and bk.target_id not in all_day_trip_to_leg:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"Booking {bk.booking_id} targets unknown day_trip {bk.target_id}.",
            )
        booking_by_id[bk.booking_id] = bk

    item_ids: set[str] = set()
    for item in context.items:
        if item.item_id in item_ids:
            raise ExecutionDomainError("DUPLICATE_ID", f"Duplicate item_id: {item.item_id}")
        item_ids.add(item.item_id)
        validate_iana_timezone(
            item.iana_timezone, f"item[{item.item_id}].iana_timezone", tz_provider=tz_provider
        )
        item_leg = leg_by_id.get(item.leg_id)
        if item_leg is None:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"Item {item.item_id} references unknown leg {item.leg_id}.",
            )
        if not (item_leg.start_day <= item.day_index <= item_leg.end_day):
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"Item {item.item_id} day_index={item.day_index} outside leg {item_leg.leg_id} "
                f"days {item_leg.start_day}..{item_leg.end_day}.",
            )
        if item.day_trip_id is not None:
            owner_leg = all_day_trip_to_leg.get(item.day_trip_id)
            if owner_leg != item.leg_id:
                raise ExecutionDomainError(
                    "CROSS_SCOPE_REFERENCE",
                    f"Item {item.item_id} day_trip_id={item.day_trip_id} "
                    f"does not belong to leg {item.leg_id}.",
                )
        if item.booking_id is not None and item.booking_id not in booking_by_id:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"Item {item.item_id} references unknown booking {item.booking_id}.",
            )

    seen_avail: set[tuple[str, str]] = set()
    for pa in context.place_availabilities:
        key = (pa.place_id, pa.local_date)
        if key in seen_avail:
            raise ExecutionDomainError(
                "DUPLICATE_ID", f"Duplicate PlaceAvailability for {pa.place_id} on {pa.local_date}."
            )
        seen_avail.add(key)

    seen_overrides: set[tuple[str, str]] = set()
    for ov in context.opening_overrides:
        key = (ov.place_id, ov.local_date)
        if key in seen_overrides:
            raise ExecutionDomainError(
                "DUPLICATE_ID",
                f"Duplicate PlaceOpeningOverride for {ov.place_id} on {ov.local_date}.",
            )
        seen_overrides.add(key)

    seen_estimates: set[tuple[str, str, str]] = set()
    for te in context.travel_estimates:
        if te.from_item_id not in item_ids or te.to_item_id not in item_ids:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"TravelEstimate ({te.from_item_id} -> {te.to_item_id}) references unknown item.",
            )
        est_key = (te.from_item_id, te.to_item_id, te.mode)
        if est_key in seen_estimates:
            raise ExecutionDomainError(
                "DUPLICATE_ID",
                f"Duplicate TravelEstimate for ({te.from_item_id}, {te.to_item_id}, {te.mode}).",
            )
        seen_estimates.add(est_key)

    seen_backups: set[str] = set()
    for bc in context.backup_candidates:
        if bc.place_id in seen_backups:
            raise ExecutionDomainError(
                "DUPLICATE_ID", f"Duplicate BackupCandidate place_id: {bc.place_id}."
            )
        seen_backups.add(bc.place_id)
        if bc.leg_id not in leg_by_id:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"BackupCandidate {bc.place_id} references unknown leg {bc.leg_id}.",
            )
        if bc.day_trip_id is not None and all_day_trip_to_leg.get(bc.day_trip_id) != bc.leg_id:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"BackupCandidate {bc.place_id} day_trip_id={bc.day_trip_id} "
                f"does not belong to leg {bc.leg_id}.",
            )

    effective_tzdb = (
        context.tzdb_version.strip() if context.tzdb_version else tz_provider.tzdb_version
    )
    require_non_empty_id(effective_tzdb, "tzdb_version")
    return effective_tzdb


# ---------------------------------------------------------------------------
# Pure Snapshot Adapters (No I/O)
# ---------------------------------------------------------------------------


def fx_snapshot_from_dict(raw: Mapping[str, Any] | None) -> FxRateSnapshot | None:
    if raw is None:
        return None
    rounding_raw = str(raw.get("rounding_mode", "ROUND_HALF_EVEN"))
    rounding: RoundingMode = (
        "ROUND_HALF_UP"
        if rounding_raw == "ROUND_HALF_UP"
        else ("ROUND_DOWN" if rounding_raw == "ROUND_DOWN" else "ROUND_HALF_EVEN")
    )
    try:
        return FxRateSnapshot(
            snapshot_id=str(raw["snapshot_id"]),
            base_currency=str(raw["base_currency"]),
            quote_currency=str(raw["quote_currency"]),
            rate=str(raw["rate"]),
            source_type=raw.get("source_type", "PROVIDER_REFERENCE"),
            source_ref=str(raw.get("source_ref", "conformance")),
            observed_at_utc=str(raw.get("observed_at_utc", "2026-12-11T00:00:00Z")),
            rounding_mode=rounding,
            currency_registry_version=str(
                raw.get("currency_registry_version", CURRENCY_REGISTRY_VERSION)
            ),
        )
    except (KeyError, MoneyDomainError) as exc:
        raise ExecutionDomainError("INVALID_MONEY_VALUE", str(exc)) from exc


def geo_point_from_dict(raw: Mapping[str, Any] | None) -> GeoPoint | None:
    if raw is None:
        return None
    return GeoPoint(lat=raw["lat"], lon=raw["lon"])


def execution_context_from_dict(raw: Mapping[str, Any]) -> ExecutionScheduleContext:
    """Pure adapter hydrating an ExecutionScheduleContext from a canonical JSON mapping."""
    rev_raw = raw["source_revisions"]
    revisions = SourceRevisions(
        trip_version=rev_raw["trip_version"],
        plan_revision=rev_raw["plan_revision"],
        settings_revision=rev_raw["settings_revision"],
        item_revisions=tuple(
            sorted((str(k), v) for k, v in rev_raw.get("item_revisions", {}).items())
        ),
        booking_revisions=tuple(
            sorted((str(k), v) for k, v in rev_raw.get("booking_revisions", {}).items())
        ),
        availability_revision=rev_raw["availability_revision"],
        travel_estimates_revision=rev_raw["travel_estimates_revision"],
    )

    ws_raw = raw.get("warning_settings") or {}
    warning_settings = TripWarningSettings(
        long_travel_minutes=ws_raw.get("long_travel_minutes", DEFAULT_LONG_TRAVEL_MINUTES),
        continuous_density_hours=ws_raw.get(
            "continuous_density_hours", DEFAULT_CONTINUOUS_DENSITY_HOURS
        ),
        peak_overlap_enabled=ws_raw.get("peak_overlap_enabled", True),
        long_travel_enabled=ws_raw.get("long_travel_enabled", True),
        backtracking_enabled=ws_raw.get("backtracking_enabled", True),
        continuous_density_enabled=ws_raw.get("continuous_density_enabled", True),
        missing_meal_enabled=ws_raw.get("missing_meal_enabled", True),
    )

    legs = tuple(
        LegExecutionContext(
            leg_id=lg["leg_id"],
            city_code=lg["city_code"],
            country_code=lg["country_code"],
            iana_timezone=lg["iana_timezone"],
            start_day=lg["start_day"],
            end_day=lg["end_day"],
            default_transport_mode=lg.get("default_transport_mode", "PUBLIC_TRANSIT"),
            max_walk_minutes=lg.get("max_walk_minutes", 15),
            prefer_door_to_door=lg.get("prefer_door_to_door", False),
            day_trip_ids=tuple(lg.get("day_trip_ids", ())),
        )
        for lg in raw.get("legs", ())
    )

    bookings = tuple(
        BookingSnapshot(
            booking_id=bk["booking_id"],
            title=bk["title"],
            is_hard_booking=bk["is_hard_booking"],
            target_kind=bk["target_kind"],
            target_id=bk["target_id"],
            status=bk.get("status", "ACTIVE"),
            time_basis=bk.get("time_basis", "FIXED_LOCAL"),
            iana_timezone=bk["iana_timezone"],
            start_utc=bk.get("start_utc"),
            end_utc=bk.get("end_utc"),
            local_date=bk.get("local_date"),
            local_time=bk.get("local_time"),
            check_in_buffer_minutes=bk.get("check_in_buffer_minutes", 0),
            tzdb_version=bk.get("tzdb_version"),
            version=bk.get("version", 1),
        )
        for bk in raw.get("bookings", ())
    )

    items = tuple(
        ExecutionScheduleItem(
            item_id=it["item_id"],
            title=it["title"],
            kind=it.get("kind", "SINGLE_PLACE"),
            fixity=it["fixity"],
            execution_status=it.get("execution_status", "PLANNED"),
            schedule_status=it.get("schedule_status", "SCHEDULED"),
            leg_id=it["leg_id"],
            day_index=it["day_index"],
            time_basis=it["time_basis"],
            iana_timezone=it["iana_timezone"],
            duration_minutes=it["duration_minutes"],
            day_trip_id=it.get("day_trip_id"),
            start_utc=it.get("start_utc"),
            end_utc=it.get("end_utc"),
            original_local_date=it.get("original_local_date"),
            original_local_time=it.get("original_local_time"),
            local_date=it.get("local_date"),
            local_time=it.get("local_time"),
            ambiguous_policy=it.get("ambiguous_policy", "REJECT"),
            nonexistent_policy=it.get("nonexistent_policy", "REJECT"),
            fold=it.get("fold"),
            offset_at_confirmation_seconds=it.get("offset_at_confirmation_seconds"),
            tzdb_version=it.get("tzdb_version"),
            place_id=it.get("place_id"),
            child_place_ids=tuple(it.get("child_place_ids", ())),
            meals_included=it.get("meals_included", False),
            is_meal=it.get("is_meal", False),
            is_must_go=it.get("is_must_go", False),
            min_duration_minutes=it.get("min_duration_minutes"),
            booking_id=it.get("booking_id"),
            check_in_buffer_minutes=it.get("check_in_buffer_minutes", 0),
            incoming_transport_mode=it.get("incoming_transport_mode"),
            location=geo_point_from_dict(it.get("location")),
            indoor_suitable=it.get("indoor_suitable"),
            version=it.get("version", 1),
        )
        for it in raw.get("items", ())
    )

    place_availabilities = tuple(
        PlaceAvailability(
            place_id=pa["place_id"],
            local_date=pa["local_date"],
            status=pa["status"],
            opening_windows=tuple(
                LocalTimeWindow(w["start_minute"], w["end_minute"])
                for w in pa.get("opening_windows", ())
            ),
            previous_day_overnight_windows=tuple(
                LocalTimeWindow(w["start_minute"], w["end_minute"])
                for w in pa.get("previous_day_overnight_windows", ())
            ),
            peak_windows=tuple(
                LocalTimeWindow(w["start_minute"], w["end_minute"])
                for w in pa.get("peak_windows", ())
            ),
            location=geo_point_from_dict(pa.get("location")),
            is_meal_venue=pa.get("is_meal_venue", False),
            indoor_suitable=pa.get("indoor_suitable", True),
        )
        for pa in raw.get("place_availabilities", ())
    )

    opening_overrides = tuple(
        PlaceOpeningOverride(
            place_id=ov["place_id"],
            local_date=ov["local_date"],
            reason=ov["reason"],
            is_closed=ov.get("is_closed", False),
            windows=tuple(
                LocalTimeWindow(w["start_minute"], w["end_minute"]) for w in ov.get("windows", ())
            ),
        )
        for ov in raw.get("opening_overrides", ())
    )

    travel_estimates = tuple(
        TravelEstimate(
            from_item_id=te["from_item_id"],
            to_item_id=te["to_item_id"],
            mode=te["mode"],
            duration_minutes=te.get("duration_minutes"),
            cost_minor=(
                parse_exact_minor_int(te["cost_minor"], "travel_estimates.cost_minor")
                if te.get("cost_minor") is not None
                else None
            ),
            cost_currency=te.get("cost_currency"),
            fx_snapshot=fx_snapshot_from_dict(te.get("fx_snapshot")),
            source=te.get("source", "PROVIDER_ESTIMATE"),
            backtracking_detected=te.get("backtracking_detected"),
        )
        for te in raw.get("travel_estimates", ())
    )

    dismissals = tuple(
        WarningDismissal(
            finding_fingerprint=d["finding_fingerprint"],
            finding_code=d["finding_code"],
            input_revision_hash=d["input_revision_hash"],
        )
        for d in raw.get("dismissals", ())
    )

    backup_candidates = tuple(
        BackupCandidate(
            place_id=bc["place_id"],
            title=bc["title"],
            leg_id=bc["leg_id"],
            day_trip_id=bc.get("day_trip_id"),
            location=geo_point_from_dict(bc.get("location")),
            suggested_duration_minutes=bc.get("suggested_duration_minutes", 60),
            indoor_suitable=bc.get("indoor_suitable", True),
            is_must_go=bc.get("is_must_go", False),
        )
        for bc in raw.get("backup_candidates", ())
    )

    return ExecutionScheduleContext(
        trip_id=raw["trip_id"],
        plan_id=raw["plan_id"],
        trip_currency=raw["trip_currency"],
        source_revisions=revisions,
        legs=legs,
        items=items,
        bookings=bookings,
        warning_settings=warning_settings,
        place_availabilities=place_availabilities,
        opening_overrides=opening_overrides,
        travel_estimates=travel_estimates,
        dismissals=dismissals,
        backup_candidates=backup_candidates,
        tzdb_version=str(raw.get("tzdb_version", "")),
        device_timezone=str(raw.get("device_timezone", "UTC")),
    )


def adapt_trip_plan_snapshot(
    *,
    trip_id: str,
    trip_version: int,
    trip_currency: str,
    plan: TripPlan,
    materialized_events: Sequence[StoredMaterializedEvent] = (),
    warning_settings: TripWarningSettings = TripWarningSettings(),
    settings_revision: int = 1,
    place_availabilities: tuple[PlaceAvailability, ...] = (),
    opening_overrides: tuple[PlaceOpeningOverride, ...] = (),
    travel_estimates: tuple[TravelEstimate, ...] = (),
    dismissals: tuple[WarningDismissal, ...] = (),
    backup_candidates: tuple[BackupCandidate, ...] = (),
    availability_revision: str = "avail-v1",
    travel_estimates_revision: str = "travel-v1",
    tzdb_version: str = "",
    device_timezone: str = "UTC",
) -> ExecutionScheduleContext:
    """Pure adapter projecting an R1.1 TripPlan + materialized events into R1.2-B1 execution."""
    dt_by_leg: dict[str, list[str]] = {}
    for dt in plan.day_trips:
        dt_by_leg.setdefault(dt.base_leg_id, []).append(dt.day_trip_id)

    leg_tz: dict[str, str] = {}
    legs: list[LegExecutionContext] = []
    for lg in plan.legs:
        leg_tz[lg.leg_id] = lg.timezone
        legs.append(
            LegExecutionContext(
                leg_id=lg.leg_id,
                city_code=lg.city_code,
                country_code=lg.country_code,
                iana_timezone=lg.timezone,
                start_day=lg.start_day,
                end_day=lg.end_day,
                day_trip_ids=tuple(sorted(dt_by_leg.get(lg.leg_id, ()))),
            )
        )

    mat_by_id = {ev.item_id: ev for ev in materialized_events}
    default_tz = plan.legs[0].timezone if plan.legs else "UTC"

    bookings = tuple(
        BookingSnapshot(
            booking_id=bk.booking_id,
            title=bk.title,
            is_hard_booking=bk.is_hard_booking,
            target_kind=bk.target_kind,
            target_id=bk.target_id,
            status=bk.status,
            time_basis="RELATIVE_DAY",
            iana_timezone=leg_tz.get(bk.target_id, default_tz),
        )
        for bk in plan.bookings
    )

    items: list[ExecutionScheduleItem] = []
    for it in plan.schedule_items:
        if it.leg_id is None or it.day_index is None:
            continue
        ev = mat_by_id.get(it.item_id)
        item_tz = ev.iana_timezone if ev is not None else leg_tz.get(it.leg_id, default_tz)
        dur = max(1, it.end_minute - it.start_minute)
        if ev is not None and ev.time_basis == "FIXED_INSTANT" and ev.utc_instant is not None:
            s_dt, s_iso = parse_utc_instant_strict(ev.utc_instant, "ev.utc_instant")
            e_iso = format_utc_iso(s_dt + timedelta(minutes=ev.duration_minutes or dur))
            items.append(
                ExecutionScheduleItem(
                    item_id=it.item_id,
                    title=it.title,
                    kind="SINGLE_PLACE" if it.place_id else "FREE_REST",
                    fixity=it.fixity,
                    execution_status="PLANNED",
                    schedule_status=it.status,
                    leg_id=it.leg_id,
                    day_trip_id=it.day_trip_id,
                    day_index=it.day_index,
                    time_basis="FIXED_INSTANT",
                    iana_timezone=item_tz,
                    duration_minutes=ev.duration_minutes or dur,
                    start_utc=s_iso,
                    end_utc=e_iso,
                    original_local_date=ev.local_date,
                    original_local_time=ev.local_time,
                    offset_at_confirmation_seconds=ev.offset_at_confirmation_seconds,
                    tzdb_version=ev.tzdb_version,
                    place_id=it.place_id,
                    booking_id=it.booking_id,
                )
            )
        elif ev is not None and ev.time_basis == "FIXED_LOCAL" and ev.local_time is not None:
            items.append(
                ExecutionScheduleItem(
                    item_id=it.item_id,
                    title=it.title,
                    kind="SINGLE_PLACE" if it.place_id else "FREE_REST",
                    fixity=it.fixity,
                    execution_status="PLANNED",
                    schedule_status=it.status,
                    leg_id=it.leg_id,
                    day_trip_id=it.day_trip_id,
                    day_index=it.day_index,
                    time_basis="FIXED_LOCAL",
                    iana_timezone=item_tz,
                    duration_minutes=ev.duration_minutes or dur,
                    local_date=ev.local_date,
                    local_time=ev.local_time,
                    ambiguous_policy=ev.disambiguation or "REJECT",
                    nonexistent_policy=ev.nonexistent_policy or "REJECT",
                    fold=ev.fold,
                    offset_at_confirmation_seconds=ev.offset_at_confirmation_seconds,
                    tzdb_version=ev.tzdb_version,
                    place_id=it.place_id,
                    booking_id=it.booking_id,
                )
            )
        else:
            hh, mm = divmod(max(0, min(1439, it.start_minute)), 60)
            items.append(
                ExecutionScheduleItem(
                    item_id=it.item_id,
                    title=it.title,
                    kind="SINGLE_PLACE" if it.place_id else "FREE_REST",
                    fixity=it.fixity,
                    execution_status="PLANNED",
                    schedule_status=it.status,
                    leg_id=it.leg_id,
                    day_trip_id=it.day_trip_id,
                    day_index=it.day_index,
                    time_basis="RELATIVE_DAY",
                    iana_timezone=item_tz,
                    duration_minutes=dur,
                    local_time=f"{hh:02d}:{mm:02d}:00",
                    place_id=it.place_id,
                    booking_id=it.booking_id,
                )
            )

    revisions = SourceRevisions(
        trip_version=trip_version,
        plan_revision=plan.plan_revision,
        settings_revision=settings_revision,
        item_revisions=tuple(sorted((it.item_id, it.version) for it in items)),
        booking_revisions=tuple(sorted((bk.booking_id, bk.version) for bk in bookings)),
        availability_revision=availability_revision,
        travel_estimates_revision=travel_estimates_revision,
    )
    return ExecutionScheduleContext(
        trip_id=trip_id,
        plan_id=plan.plan_id,
        trip_currency=trip_currency,
        source_revisions=revisions,
        legs=tuple(legs),
        items=tuple(items),
        bookings=bookings,
        warning_settings=warning_settings,
        place_availabilities=place_availabilities,
        opening_overrides=opening_overrides,
        travel_estimates=travel_estimates,
        dismissals=dismissals,
        backup_candidates=backup_candidates,
        tzdb_version=tzdb_version,
        device_timezone=device_timezone,
    )


def hash_canonical_payload(payload: Mapping[str, Any]) -> str:
    """Compute RFC 8785 JCS SHA-256 hex digest using the shared pure domain helper."""
    return compute_jcs_sha256(dict(payload))


def round_non_negative_meters(meters: float) -> int:
    """Round non-negative Haversine meters identically to JS `Math.round(meters)`."""
    return math.floor(meters + 0.5)


__all__ = [
    "DEFAULT_CONTINUOUS_DENSITY_HOURS",
    "DEFAULT_LONG_TRAVEL_MINUTES",
    "DINNER_WINDOW_END_MINUTE",
    "DINNER_WINDOW_START_MINUTE",
    "EXECUTION_RULE_SET_VERSION",
    "LUNCH_WINDOW_END_MINUTE",
    "LUNCH_WINDOW_START_MINUTE",
    "MAX_CONTINUOUS_DENSITY_HOURS",
    "MAX_LONG_TRAVEL_MINUTES",
    "MAX_RIPPLE_DELTA_MINUTES",
    "MAX_SCHEDULE_ITEMS_PER_TRIP",
    "MIN_CONTINUOUS_DENSITY_HOURS",
    "MIN_LONG_TRAVEL_MINUTES",
    "RED_CONFLICT_CODES",
    "SELF_DRIVE_MODES",
    "VALID_AMBIGUOUS_POLICIES",
    "VALID_DISRUPTION_ACTIONS",
    "VALID_DISRUPTION_TRIGGERS",
    "VALID_NONEXISTENT_POLICIES",
    "VALID_RIPPLE_ACTIONS",
    "VALID_TRANSPORT_MODES",
    "YELLOW_CONFLICT_CODES",
    "BackupAnchorSource",
    "BackupCandidate",
    "BookingSnapshot",
    "ConflictSeverity",
    "DisruptionItemActionKind",
    "DisruptionTrigger",
    "DomainEffectKind",
    "ExecutionBookingStatus",
    "ExecutionDomainError",
    "ExecutionOperationKind",
    "ExecutionScheduleContext",
    "ExecutionScheduleItem",
    "ExecutionStatus",
    "ExecutionTimeBasis",
    "GeoPoint",
    "LegExecutionContext",
    "LocalTimeResolutionChoice",
    "LocalTimeWindow",
    "PlaceAvailability",
    "PlaceAvailabilityStatus",
    "PlaceOpeningOverride",
    "RippleItemActionKind",
    "ScheduleItemKind",
    "SourceRevisions",
    "TransportMode",
    "TravelEstimate",
    "TravelEstimateSource",
    "TripWarningSettings",
    "WarningDismissal",
    "adapt_trip_plan_snapshot",
    "convert_minor_to_trip_currency",
    "execution_context_from_dict",
    "fx_snapshot_from_dict",
    "geo_point_from_dict",
    "hash_canonical_payload",
    "parse_exact_minor_int",
    "parse_iso_date_strict",
    "parse_local_time_strict",
    "parse_utc_instant_strict",
    "require_enum",
    "require_non_empty_id",
    "require_strict_bool",
    "require_strict_int",
    "round_non_negative_meters",
    "serialize_fx_snapshot",
    "validate_execution_context",
    "validate_iana_timezone",
]
