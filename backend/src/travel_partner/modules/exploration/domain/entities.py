"""Pure-Python exploration and shared route primitives (ADR-005 / ROUTE-01).

Defines shared route error types, value objects (`BoundaryPoint`, `TransitOption`,
`TransitSegment`, `TransitWaypoint`), `CandidateRoute` aggregates, deterministic
RFC 8785 JCS digest helpers (delegating to `travel_partner.core.canonical_json`),
and structural + completeness validation (`N` stops -> `N - 1` internal transits).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from travel_partner.core.canonical_json import canonicalize_jcs, compute_sha256_hex

MAX_TRIP_LEGS = 30
MAX_TRIP_DAYS = 90
ROUTE_RULE_SET_VERSION = "route-rules/v1"

OvernightKind = Literal["NONE", "ON_TRANSPORT", "TRANSIT_LODGING"]
TransitStatus = Literal["UNSPECIFIED", "SPECIFIED"]
ScheduleFixity = Literal["FLEXIBLE", "PINNED", "HARD_BOOKING"]
TripState = Literal["EXPLORING", "PLANNING", "ACTIVE", "COMPLETED", "CANCELLED", "ARCHIVED"]
BudgetBaselineStatus = Literal["UNSET", "SET"]
PricingBasis = Literal["PER_PERSON", "PER_VEHICLE"]
BoundaryKind = Literal["START", "END"]
BookingTargetKind = Literal["LEG", "TRANSIT", "BOUNDARY_TRANSIT", "DAY_TRIP"]
BookingStatus = Literal["ACTIVE", "NEEDS_REVIEW"]
ScheduleItemStatus = Literal["SCHEDULED", "UNSCHEDULED", "NEEDS_REVIEW"]
DurationStrategy = Literal["EXTEND_TRIP", "REDISTRIBUTE_FUTURE_DAYS"]
HardBookingAction = Literal["REATTACH_IF_VALID", "KEEP_IN_NEEDS_REVIEW", "CANCEL_OPERATION"]
TransitDataAction = Literal["REUSE", "KEEP_IN_NEEDS_REVIEW"]
DayTripAction = Literal["REASSIGN_LEG", "PROMOTE_TO_LEG", "MOVE_PLACES_TO_WISHLIST", "REMOVE"]


class RouteDomainError(Exception):
    """Base error for ROUTE-01 domain invariant violations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class RouteInvariantError(RouteDomainError):
    """Raised when a structural route invariant is violated."""


class IncompleteCandidateRouteError(RouteDomainError):
    """Raised when normal finalization is attempted on an incomplete CandidateRoute."""

    def __init__(self, issues: tuple[str, ...]) -> None:
        self.issues = issues
        super().__init__(
            "INCOMPLETE_ESTIMATE",
            f"Candidate route cannot be finalized: {', '.join(issues)}",
        )


class RepreviewRequiredError(RouteDomainError):
    """Raised when structural apply detects stale revision, expiry, rule or hash drift."""


class HardBookingProtectionError(RouteDomainError):
    """Raised when an operation attempts to modify/delete a HardBooking without resolution."""


class DecisionRequiredError(RouteDomainError):
    """Raised when required user dispositions are missing from structural apply."""


class UnsupportedCommandError(RouteDomainError):
    """Raised for commands intentionally excluded from the R1 baseline."""


def compute_jcs_sha256(payload: dict[str, Any]) -> str:
    """Compute SHA-256 hex digest of an RFC 8785 canonical JSON object."""
    return compute_sha256_hex(canonicalize_jcs(payload))


def normalize_city(code: str) -> str:
    return code.strip().upper()


def normalize_country(code: str) -> str:
    return code.strip().upper()


def detect_country_reentries(country_sequence: tuple[str, ...]) -> tuple[str, ...]:
    """Return countries that are exited and re-entered later along the ordered route."""
    compressed: list[str] = []
    for raw in country_sequence:
        country = normalize_country(raw)
        if not country:
            continue
        if not compressed or compressed[-1] != country:
            compressed.append(country)
    seen: set[str] = set()
    reentered: list[str] = []
    for country in compressed:
        if country in seen and country not in reentered:
            reentered.append(country)
        seen.add(country)
    return tuple(reentered)


@dataclass(frozen=True)
class BoundaryPoint:
    location_code: str
    country_code: str
    timezone: str


@dataclass(frozen=True)
class TransitWaypoint:
    waypoint_id: str
    city_code: str
    country_code: str
    layover_minutes: int = 0
    transit_hotel_night: bool = False


@dataclass(frozen=True)
class TransitSegment:
    segment_id: str
    origin_code: str
    destination_code: str
    mode: str
    duration_minutes: int
    waypoints: tuple[TransitWaypoint, ...] = ()


@dataclass(frozen=True)
class TransitOption:
    option_id: str
    label: str
    mode: str
    segments: tuple[TransitSegment, ...]
    door_to_door_buffer_minutes: int = 0
    overnight_kind: OvernightKind = "NONE"
    overnight_nights: int = 0
    included_in_main_ticket: bool = False
    estimated_minor: int | None = None
    pricing_basis: PricingBasis = "PER_PERSON"
    vehicle_capacity: int | None = None
    participant_ids: tuple[str, ...] = ()

    @property
    def door_to_door_minutes(self) -> int:
        seg_minutes = sum(s.duration_minutes for s in self.segments)
        layover_minutes = sum(w.layover_minutes for s in self.segments for w in s.waypoints)
        return seg_minutes + layover_minutes + self.door_to_door_buffer_minutes


@dataclass(frozen=True)
class CandidateMainStop:
    stop_id: str
    city_code: str
    country_code: str
    timezone: str
    nights: int
    estimated_minor: int | None = None
    purpose_note: str = ""
    overlap_lodging_minor: int = 0


@dataclass(frozen=True)
class CandidateDayTrip:
    day_trip_id: str
    base_stop_id: str
    city_code: str
    country_code: str
    estimated_minor: int | None = None
    notes: str = ""


@dataclass(frozen=True)
class CandidateTransit:
    transit_id: str
    from_stop_id: str
    to_stop_id: str
    status: TransitStatus = "UNSPECIFIED"
    options: tuple[TransitOption, ...] = ()
    selected_option_id: str | None = None
    estimated_minor: int | None = None
    estimated_duration_minutes: int | None = None
    overnight_kind: OvernightKind = "NONE"
    overnight_nights: int = 0
    included_in_main_ticket: bool = False

    @property
    def has_user_data(self) -> bool:
        return (
            self.status == "SPECIFIED"
            or len(self.options) > 0
            or self.estimated_minor is not None
            or self.estimated_duration_minutes is not None
            or self.included_in_main_ticket
        )


@dataclass(frozen=True)
class DisplacedCandidateTransit:
    """Preserved CandidateTransit parked for reuse or Needs Review (BR-01.15, AC-01.15)."""

    entry_id: str
    original_transit: CandidateTransit
    original_from_city_code: str
    original_to_city_code: str
    reason: str = "BROKEN_BY_CANDIDATE_STRUCTURE_CHANGE"


@dataclass(frozen=True)
class CandidateRoute:
    route_id: str
    route_revision: int
    total_days: int
    expected_travelers: int
    main_stops: tuple[CandidateMainStop, ...]
    transits: tuple[CandidateTransit, ...]
    day_trips: tuple[CandidateDayTrip, ...] = ()
    day_budget_contexts: tuple[tuple[int, str], ...] = ()
    start_boundary: BoundaryPoint | None = None
    end_boundary: BoundaryPoint | None = None
    source_plan_revision_id: str | None = None
    displaced_transits_needs_review: tuple[DisplacedCandidateTransit, ...] = ()


@dataclass(frozen=True)
class CandidateRouteValidation:
    structural_errors: tuple[str, ...]
    completeness_issues: tuple[str, ...]
    country_reentry_warnings: tuple[str, ...]
    distinct_countries: tuple[str, ...]
    total_allocated_nights: int
    expected_nights: int

    @property
    def is_structurally_valid(self) -> bool:
        return len(self.structural_errors) == 0

    @property
    def is_complete_for_standard_finalize(self) -> bool:
        return len(self.structural_errors) == 0 and len(self.completeness_issues) == 0

    @property
    def estimate_status(self) -> Literal["COMPLETE", "INCOMPLETE_ESTIMATE"]:
        return "COMPLETE" if self.is_complete_for_standard_finalize else "INCOMPLETE_ESTIMATE"


def validate_candidate_route(route: CandidateRoute) -> CandidateRouteValidation:
    """Validate structural invariants (always mandatory) and completeness gate."""
    structural_errors: list[str] = []
    completeness_issues: list[str] = []

    if route.total_days < 1:
        structural_errors.append("INVALID_TOTAL_DAYS")
    elif route.total_days > MAX_TRIP_DAYS:
        structural_errors.append("EXCEEDS_MAX_DAYS")

    if route.expected_travelers < 1:
        structural_errors.append("INVALID_EXPECTED_TRAVELERS")

    if len(route.main_stops) < 1:
        structural_errors.append("NO_MAIN_STOP")
    elif len(route.main_stops) > MAX_TRIP_LEGS:
        structural_errors.append("EXCEEDS_MAX_LEGS")

    stop_ids = [s.stop_id for s in route.main_stops]
    if len(set(stop_ids)) != len(stop_ids):
        structural_errors.append("DUPLICATE_STOP_ID")
    stop_id_set = set(stop_ids)

    transit_ids = [t.transit_id for t in route.transits]
    if len(set(transit_ids)) != len(transit_ids):
        structural_errors.append("DUPLICATE_TRANSIT_ID")

    day_trip_ids = [dt.day_trip_id for dt in route.day_trips]
    if len(set(day_trip_ids)) != len(day_trip_ids):
        structural_errors.append("DUPLICATE_DAY_TRIP_ID")

    # Adjacent same-city Main Stops must be merged; non-adjacent repeats are valid.
    for idx in range(len(route.main_stops) - 1):
        if normalize_city(route.main_stops[idx].city_code) == normalize_city(
            route.main_stops[idx + 1].city_code
        ):
            s_a = route.main_stops[idx].stop_id
            s_b = route.main_stops[idx + 1].stop_id
            structural_errors.append(f"ADJACENT_DUPLICATE_CITY:{s_a}:{s_b}")

    # Exact N-1 CandidateTransit blocks linking consecutive Main Stops.
    expected_transits = max(0, len(route.main_stops) - 1)
    if len(route.transits) != expected_transits:
        structural_errors.append(
            f"TRANSIT_COUNT_MISMATCH:expected={expected_transits}:actual={len(route.transits)}"
        )
    else:
        for idx, tr in enumerate(route.transits):
            expected_from = route.main_stops[idx].stop_id
            expected_to = route.main_stops[idx + 1].stop_id
            if tr.from_stop_id != expected_from or tr.to_stop_id != expected_to:
                structural_errors.append(f"TRANSIT_ENDPOINTS_MISMATCH:{tr.transit_id}")

    for stop in route.main_stops:
        if stop.nights < 0:
            structural_errors.append(f"NEGATIVE_STOP_NIGHTS:{stop.stop_id}")

    for tr in route.transits:
        if tr.overnight_nights < 0:
            structural_errors.append(f"NEGATIVE_TRANSIT_NIGHTS:{tr.transit_id}")
        if tr.overnight_kind == "NONE" and tr.overnight_nights > 0:
            structural_errors.append(f"INVALID_OVERNIGHT_COMBINATION:{tr.transit_id}")
        if tr.overnight_kind != "NONE" and tr.overnight_nights < 1:
            structural_errors.append(f"INVALID_OVERNIGHT_COMBINATION:{tr.transit_id}")
        if tr.selected_option_id is not None:
            opt_ids = {opt.option_id for opt in tr.options}
            if tr.selected_option_id not in opt_ids:
                structural_errors.append(f"UNKNOWN_SELECTED_OPTION:{tr.transit_id}")
        if len({opt.option_id for opt in tr.options}) != len(tr.options):
            structural_errors.append(f"DUPLICATE_OPTION_ID:{tr.transit_id}")
        for opt in tr.options:
            bad_opt_overnight = (
                opt.overnight_nights < 0
                or (opt.overnight_kind == "NONE" and opt.overnight_nights > 0)
                or (opt.overnight_kind != "NONE" and opt.overnight_nights < 1)
            )
            if bad_opt_overnight:
                structural_errors.append(f"INVALID_OPTION_OVERNIGHT:{opt.option_id}")

    for dt in route.day_trips:
        if dt.base_stop_id not in stop_id_set:
            structural_errors.append(f"ORPHAN_DAY_TRIP:{dt.day_trip_id}")

    # Completeness gate (required for standard comparison/finalization, bypassed by EC-01.1).
    if route.start_boundary is None or not route.start_boundary.location_code.strip():
        completeness_issues.append("MISSING_START_BOUNDARY")
    if route.end_boundary is None or not route.end_boundary.location_code.strip():
        completeness_issues.append("MISSING_END_BOUNDARY")

    # Every day 1..total_days must map to exactly one Main Stop budget context.
    day_seen: set[int] = set()
    day_context_bad = False
    for day_idx, ctx_stop_id in route.day_budget_contexts:
        if day_idx < 1 or day_idx > route.total_days:
            day_context_bad = True
        if day_idx in day_seen:
            completeness_issues.append(f"DUPLICATE_DAY_BUDGET_CONTEXT:{day_idx}")
        day_seen.add(day_idx)
        if ctx_stop_id not in stop_id_set:
            day_context_bad = True
    if day_context_bad or day_seen != set(range(1, max(1, route.total_days) + 1)):
        completeness_issues.append("INCOMPLETE_DAY_BUDGET_CONTEXTS")

    expected_nights = max(0, route.total_days - 1)
    allocated_nights = sum(max(0, s.nights) for s in route.main_stops) + sum(
        max(0, t.overnight_nights) for t in route.transits
    )
    if allocated_nights != expected_nights:
        completeness_issues.append(
            f"NIGHT_ALLOCATION_MISMATCH:allocated={allocated_nights}:expected={expected_nights}"
        )

    for stop in route.main_stops:
        if stop.estimated_minor is None:
            completeness_issues.append(f"MISSING_STOP_ESTIMATE:{stop.stop_id}")

    for tr in route.transits:
        if not tr.included_in_main_ticket and (
            tr.estimated_minor is None or tr.estimated_duration_minutes is None
        ):
            completeness_issues.append(f"MISSING_TRANSIT_ESTIMATE:{tr.transit_id}")

    reentries = detect_country_reentries(tuple(s.country_code for s in route.main_stops))
    distinct_countries = tuple(
        dict.fromkeys(normalize_country(s.country_code) for s in route.main_stops)
    )

    return CandidateRouteValidation(
        structural_errors=tuple(structural_errors),
        completeness_issues=tuple(completeness_issues),
        country_reentry_warnings=reentries,
        distinct_countries=distinct_countries,
        total_allocated_nights=allocated_nights,
        expected_nights=expected_nights,
    )


__all__ = [
    "MAX_TRIP_DAYS",
    "MAX_TRIP_LEGS",
    "ROUTE_RULE_SET_VERSION",
    "BookingStatus",
    "BookingTargetKind",
    "BoundaryKind",
    "BoundaryPoint",
    "BudgetBaselineStatus",
    "CandidateDayTrip",
    "CandidateMainStop",
    "CandidateRoute",
    "CandidateRouteValidation",
    "CandidateTransit",
    "DayTripAction",
    "DecisionRequiredError",
    "DisplacedCandidateTransit",
    "DurationStrategy",
    "HardBookingAction",
    "HardBookingProtectionError",
    "IncompleteCandidateRouteError",
    "OvernightKind",
    "PricingBasis",
    "RepreviewRequiredError",
    "RouteDomainError",
    "RouteInvariantError",
    "ScheduleFixity",
    "ScheduleItemStatus",
    "TransitDataAction",
    "TransitOption",
    "TransitSegment",
    "TransitStatus",
    "TransitWaypoint",
    "TripState",
    "UnsupportedCommandError",
    "canonicalize_jcs",
    "compute_jcs_sha256",
    "detect_country_reentries",
    "normalize_city",
    "normalize_country",
    "validate_candidate_route",
]
