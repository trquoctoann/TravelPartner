"""Isolated pure-Python domain prototype for Sprint 0 ROUTE-01.

Proves route continuity (`N-1` transit invariant), Main Stop / Day-Trip / Waypoint /
overnight transit distinctions, completeness gating vs. Known-Route Shortcut (`EC-01.1`),
two-phase `PreviewStructureChange` -> `ApplyStructureChange`, Day-Trip promotion with
base-leg splitting, `HardBooking` immutability, and pet-project caps (`<= 30` legs,
`<= 90` days) with zero web/DB/cloud SDK imports.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal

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
    """Raised when ApplyStructureChange detects stale revision, expiry, rule or hash drift."""


class HardBookingProtectionError(RouteDomainError):
    """Raised when an operation attempts to modify/delete a HardBooking without resolution."""


class DecisionRequiredError(RouteDomainError):
    """Raised when required user dispositions are missing from ApplyStructureChange."""


class UnsupportedCommandError(RouteDomainError):
    """Raised for commands intentionally excluded from the R1 baseline."""


def canonicalize_jcs(value: Any) -> str:
    """Deterministic RFC 8785 subset serializer matching TypeScript conformance output."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        raise TypeError("Floating-point values are forbidden in deterministic domain hashes.")
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonicalize_jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda pair: str(pair[0]))
        parts = [
            f"{json.dumps(str(k), ensure_ascii=False)}:{canonicalize_jcs(v)}" for k, v in items
        ]
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"Unsupported type for JCS canonicalization: {type(value)!r}")


def compute_jcs_sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()


def _normalize_city(code: str) -> str:
    return code.strip().upper()


def _normalize_country(code: str) -> str:
    return code.strip().upper()


def detect_country_reentries(country_sequence: tuple[str, ...]) -> tuple[str, ...]:
    """Return countries that are exited and re-entered later along the ordered route."""
    compressed: list[str] = []
    for raw in country_sequence:
        country = _normalize_country(raw)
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
        if _normalize_city(route.main_stops[idx].city_code) == _normalize_city(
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

    # Detect destination country re-entry (e.g. JP -> KR -> JP) without false-positiving
    # on a standard round-trip return to start/end home boundary.
    reentries = detect_country_reentries(tuple(s.country_code for s in route.main_stops))
    distinct_countries = tuple(
        dict.fromkeys(_normalize_country(s.country_code) for s in route.main_stops)
    )

    return CandidateRouteValidation(
        structural_errors=tuple(structural_errors),
        completeness_issues=tuple(completeness_issues),
        country_reentry_warnings=reentries,
        distinct_countries=distinct_countries,
        total_allocated_nights=allocated_nights,
        expected_nights=expected_nights,
    )


@dataclass(frozen=True)
class CandidateEditResult:
    route: CandidateRoute
    displaced_transits_with_data: tuple[CandidateTransit, ...]
    created_transit_ids: tuple[str, ...]


def _reconcile_candidate_transits(
    new_stops: tuple[CandidateMainStop, ...],
    old_transits: tuple[CandidateTransit, ...],
    *,
    transit_id_prefix: str = "ct",
) -> tuple[tuple[CandidateTransit, ...], tuple[CandidateTransit, ...], tuple[str, ...]]:
    """Rebuild exact N-1 CandidateTransit blocks without silently dropping user data."""
    by_pair: dict[tuple[str, str], CandidateTransit] = {
        (t.from_stop_id, t.to_stop_id): t for t in old_transits
    }
    used_ids: set[str] = set()
    rebuilt: list[CandidateTransit] = []
    created: list[str] = []
    existing_all_ids = {t.transit_id for t in old_transits}

    for idx in range(len(new_stops) - 1):
        pair = (new_stops[idx].stop_id, new_stops[idx + 1].stop_id)
        if pair in by_pair:
            tr = by_pair[pair]
            rebuilt.append(tr)
            used_ids.add(tr.transit_id)
        else:
            candidate_id = f"{transit_id_prefix}-{pair[0]}-to-{pair[1]}"
            suffix = 1
            while candidate_id in existing_all_ids:
                suffix += 1
                candidate_id = f"{transit_id_prefix}-{pair[0]}-to-{pair[1]}-{suffix}"
            existing_all_ids.add(candidate_id)
            created.append(candidate_id)
            rebuilt.append(
                CandidateTransit(
                    transit_id=candidate_id,
                    from_stop_id=pair[0],
                    to_stop_id=pair[1],
                    status="UNSPECIFIED",
                )
            )

    displaced = tuple(t for t in old_transits if t.transit_id not in used_ids and t.has_user_data)
    return tuple(rebuilt), displaced, tuple(created)


def candidate_insert_stop(
    route: CandidateRoute,
    stop: CandidateMainStop,
    insert_index: int,
) -> CandidateEditResult:
    """Insert a CandidateMainStop while maintaining N-1 transits and preserving displaced data."""
    if insert_index < 0 or insert_index > len(route.main_stops):
        raise RouteInvariantError("INVALID_INSERT_INDEX", f"Invalid insert index: {insert_index}")
    if len(route.main_stops) + 1 > MAX_TRIP_LEGS:
        raise RouteInvariantError("EXCEEDS_MAX_LEGS", "Cannot exceed 30 stops.")
    if any(s.stop_id == stop.stop_id for s in route.main_stops):
        raise RouteInvariantError("DUPLICATE_STOP_ID", f"Duplicate stop_id: {stop.stop_id}")

    new_stops = (*route.main_stops[:insert_index], stop, *route.main_stops[insert_index:])
    for idx in range(len(new_stops) - 1):
        if _normalize_city(new_stops[idx].city_code) == _normalize_city(
            new_stops[idx + 1].city_code
        ):
            raise RouteInvariantError(
                "ADJACENT_DUPLICATE_CITY",
                "Adjacent Main Stops cannot share the same city; merge instead.",
            )

    rebuilt, displaced, created = _reconcile_candidate_transits(new_stops, route.transits)
    updated = replace(
        route,
        route_revision=route.route_revision + 1,
        main_stops=new_stops,
        transits=rebuilt,
    )
    return CandidateEditResult(
        route=updated,
        displaced_transits_with_data=displaced,
        created_transit_ids=created,
    )


def candidate_remove_stop(route: CandidateRoute, stop_id: str) -> CandidateEditResult:
    """Remove a CandidateMainStop while maintaining N-1 transits and surfacing displaced data."""
    if len(route.main_stops) <= 1:
        raise RouteInvariantError("NO_MAIN_STOP", "Cannot remove the last Main Stop.")
    if not any(s.stop_id == stop_id for s in route.main_stops):
        raise RouteInvariantError("UNKNOWN_STOP_ID", f"Unknown stop_id: {stop_id}")

    new_stops = tuple(s for s in route.main_stops if s.stop_id != stop_id)
    for idx in range(len(new_stops) - 1):
        if _normalize_city(new_stops[idx].city_code) == _normalize_city(
            new_stops[idx + 1].city_code
        ):
            raise RouteInvariantError(
                "ADJACENT_DUPLICATE_CITY",
                "Removing stop leaves adjacent same-city stops; merge explicitly first.",
            )

    new_day_trips = tuple(dt for dt in route.day_trips if dt.base_stop_id != stop_id)
    rebuilt, displaced, created = _reconcile_candidate_transits(new_stops, route.transits)
    updated = replace(
        route,
        route_revision=route.route_revision + 1,
        main_stops=new_stops,
        transits=rebuilt,
        day_trips=new_day_trips,
    )
    return CandidateEditResult(
        route=updated,
        displaced_transits_with_data=displaced,
        created_transit_ids=created,
    )


def candidate_reorder_stops(
    route: CandidateRoute,
    ordered_stop_ids: tuple[str, ...],
) -> CandidateEditResult:
    """Reorder CandidateMainStops while maintaining N-1 transits and surfacing displaced data."""
    by_id = {s.stop_id: s for s in route.main_stops}
    if len(ordered_stop_ids) != len(route.main_stops) or set(ordered_stop_ids) != set(by_id):
        raise RouteInvariantError("INVALID_REORDER", "ordered_stop_ids must be a full permutation.")
    new_stops = tuple(by_id[sid] for sid in ordered_stop_ids)
    for idx in range(len(new_stops) - 1):
        if _normalize_city(new_stops[idx].city_code) == _normalize_city(
            new_stops[idx + 1].city_code
        ):
            raise RouteInvariantError(
                "ADJACENT_DUPLICATE_CITY",
                "Reordering produces adjacent same-city stops; merge explicitly.",
            )
    rebuilt, displaced, created = _reconcile_candidate_transits(new_stops, route.transits)
    updated = replace(
        route,
        route_revision=route.route_revision + 1,
        main_stops=new_stops,
        transits=rebuilt,
    )
    return CandidateEditResult(
        route=updated,
        displaced_transits_with_data=displaced,
        created_transit_ids=created,
    )


# ---------------------------------------------------------------------------
# Planning / Active TripPlan Domain Model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TripLeg:
    leg_id: str
    city_code: str
    country_code: str
    timezone: str
    start_day: int
    end_day: int
    nights: int
    started: bool = False
    estimated_minor: int | None = None
    source_stop_id: str | None = None

    @property
    def requires_lodging(self) -> bool:
        return self.nights > 0


@dataclass(frozen=True)
class InterLegTransit:
    transit_id: str
    from_leg_id: str
    to_leg_id: str
    status: TransitStatus = "UNSPECIFIED"
    options: tuple[TransitOption, ...] = ()
    selected_option_id: str | None = None
    overnight_kind: OvernightKind = "NONE"
    overnight_nights: int = 0
    departure_day: int | None = None
    departure_minute_of_day: int | None = None
    started: bool = False
    estimated_minor: int | None = None
    estimated_duration_minutes: int | None = None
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
class TripBoundaryTransit:
    boundary_transit_id: str
    boundary_kind: BoundaryKind
    from_location_code: str
    to_location_code: str
    leg_id: str
    status: TransitStatus = "UNSPECIFIED"


@dataclass(frozen=True)
class DayTripDestination:
    day_trip_id: str
    base_leg_id: str
    city_code: str
    country_code: str
    scheduled_day: int | None = None
    return_minute_of_day: int | None = None
    place_ids: tuple[str, ...] = ()
    estimated_minor: int | None = None
    notes: str = ""


@dataclass(frozen=True)
class BookingRecord:
    booking_id: str
    title: str
    is_hard_booking: bool
    target_kind: BookingTargetKind
    target_id: str
    scheduled_day: int | None = None
    status: BookingStatus = "ACTIVE"


@dataclass(frozen=True)
class ScheduleItemRecord:
    item_id: str
    leg_id: str | None
    day_trip_id: str | None
    title: str
    day_index: int | None
    start_minute: int
    end_minute: int
    fixity: ScheduleFixity
    booking_id: str | None = None
    place_id: str | None = None
    participants: tuple[str, ...] = ("owner",)
    status: ScheduleItemStatus = "SCHEDULED"


@dataclass(frozen=True)
class NeedsReviewEntry:
    entry_id: str
    source_kind: Literal["HARD_BOOKING", "BOOKING", "TRANSIT", "DAY_TRIP", "SCHEDULE_ITEM"]
    source_id: str
    reason: str
    original_target_id: str


@dataclass(frozen=True)
class TripPlan:
    plan_id: str
    plan_revision: int
    plan_revision_id: str
    trip_state: TripState
    total_days: int
    expected_travelers: int
    legs: tuple[TripLeg, ...]
    inter_leg_transits: tuple[InterLegTransit, ...]
    boundary_transits: tuple[TripBoundaryTransit, ...] = ()
    day_trips: tuple[DayTripDestination, ...] = ()
    bookings: tuple[BookingRecord, ...] = ()
    schedule_items: tuple[ScheduleItemRecord, ...] = ()
    wishlist_place_ids: tuple[str, ...] = ()
    needs_review: tuple[NeedsReviewEntry, ...] = ()
    start_boundary: BoundaryPoint | None = None
    end_boundary: BoundaryPoint | None = None
    initial_target_budget_status: BudgetBaselineStatus = "UNSET"
    initial_target_budget_minor: int | None = None
    forecast_revision: int = 1
    source_candidate_route_id: str | None = None


def assert_plan_invariants(plan: TripPlan) -> None:
    """Fail-closed verifier of all mandatory TripPlan route invariants."""
    if len(plan.legs) < 1:
        raise RouteInvariantError("NO_LEGS", "TripPlan must contain at least one TripLeg.")
    if len(plan.legs) > MAX_TRIP_LEGS:
        raise RouteInvariantError("EXCEEDS_MAX_LEGS", f"TripPlan exceeds {MAX_TRIP_LEGS} legs.")
    if plan.total_days < 1 or plan.total_days > MAX_TRIP_DAYS:
        raise RouteInvariantError("EXCEEDS_MAX_DAYS", f"TripPlan total_days={plan.total_days}.")

    leg_ids = [leg.leg_id for leg in plan.legs]
    if len(set(leg_ids)) != len(leg_ids):
        raise RouteInvariantError("DUPLICATE_LEG_ID", "TripPlan contains duplicate leg_ids.")
    leg_id_set = set(leg_ids)
    leg_by_id = {leg.leg_id: leg for leg in plan.legs}

    for leg in plan.legs:
        if leg.nights < 0:
            raise RouteInvariantError(
                "NEGATIVE_LEG_NIGHTS", f"Leg {leg.leg_id} has negative nights."
            )
        if not (1 <= leg.start_day <= leg.end_day <= plan.total_days):
            raise RouteInvariantError(
                "INVALID_LEG_DAY_RANGE",
                f"Leg {leg.leg_id} ({leg.start_day}..{leg.end_day}) outside 1..{plan.total_days}.",
            )

    for idx in range(len(plan.legs) - 1):
        cur_leg = plan.legs[idx]
        nxt_leg = plan.legs[idx + 1]
        if _normalize_city(cur_leg.city_code) == _normalize_city(nxt_leg.city_code):
            raise RouteInvariantError(
                "ADJACENT_DUPLICATE_CITY",
                f"Adjacent TripLegs share city {cur_leg.city_code}.",
            )
        if cur_leg.start_day > nxt_leg.start_day or cur_leg.end_day > nxt_leg.start_day:
            raise RouteInvariantError(
                "NON_MONOTONIC_LEG_TIMELINE",
                f"Leg {cur_leg.leg_id} ({cur_leg.start_day}..{cur_leg.end_day}) "
                f"cannot precede {nxt_leg.leg_id} ({nxt_leg.start_day}..{nxt_leg.end_day}).",
            )

    expected_transits = len(plan.legs) - 1
    if len(plan.inter_leg_transits) != expected_transits:
        raise RouteInvariantError(
            "TRANSIT_COUNT_MISMATCH",
            f"Expected {expected_transits} InterLegTransits, got {len(plan.inter_leg_transits)}.",
        )
    for idx, tr in enumerate(plan.inter_leg_transits):
        from_leg = plan.legs[idx]
        to_leg = plan.legs[idx + 1]
        if tr.from_leg_id != from_leg.leg_id or tr.to_leg_id != to_leg.leg_id:
            raise RouteInvariantError(
                "TRANSIT_ENDPOINTS_MISMATCH",
                f"Transit {tr.transit_id} does not connect legs[{idx}] -> legs[{idx + 1}].",
            )
        if tr.departure_day is not None and not (
            from_leg.start_day <= tr.departure_day <= from_leg.end_day
            and tr.departure_day <= to_leg.start_day
        ):
            raise RouteInvariantError(
                "INVALID_TRANSIT_DEPARTURE_DAY",
                f"Transit {tr.transit_id} departure_day={tr.departure_day} breaks chronology.",
            )

    for dt in plan.day_trips:
        if dt.base_leg_id not in leg_id_set:
            raise RouteInvariantError(
                "ORPHAN_DAY_TRIP",
                f"DayTrip {dt.day_trip_id} references unknown base_leg_id {dt.base_leg_id}.",
            )
        if dt.scheduled_day is not None:
            base = leg_by_id[dt.base_leg_id]
            if not (base.start_day <= dt.scheduled_day <= base.end_day):
                raise RouteInvariantError(
                    "DAY_TRIP_OUTSIDE_BASE_LEG_DAYS",
                    f"DayTrip {dt.day_trip_id} day {dt.scheduled_day} outside "
                    f"{base.start_day}..{base.end_day}.",
                )

    # Boundary transits must match start/end boundary vs first/last leg cities.
    expected_boundary_kinds: set[BoundaryKind] = set()
    if plan.start_boundary is not None and _normalize_city(
        plan.start_boundary.location_code
    ) != _normalize_city(plan.legs[0].city_code):
        expected_boundary_kinds.add("START")
    if plan.end_boundary is not None and _normalize_city(
        plan.end_boundary.location_code
    ) != _normalize_city(plan.legs[-1].city_code):
        expected_boundary_kinds.add("END")
    actual_boundary_kinds = {bt.boundary_kind for bt in plan.boundary_transits}
    if len(plan.boundary_transits) != len(actual_boundary_kinds):
        raise RouteInvariantError("DUPLICATE_BOUNDARY_TRANSIT", "Duplicate boundary transit kind.")
    if actual_boundary_kinds != expected_boundary_kinds:
        raise RouteInvariantError(
            "BOUNDARY_TRANSIT_MISMATCH",
            f"Expected boundary transits {sorted(expected_boundary_kinds)}, "
            f"got {sorted(actual_boundary_kinds)}.",
        )

    item_ids = [item.item_id for item in plan.schedule_items]
    if len(set(item_ids)) != len(item_ids):
        raise RouteInvariantError("DUPLICATE_SCHEDULE_ITEM", "Duplicate schedule item IDs.")

    transit_id_set = {t.transit_id for t in plan.inter_leg_transits}
    boundary_id_set = {bt.boundary_transit_id for bt in plan.boundary_transits}
    day_trip_id_set = {dt.day_trip_id for dt in plan.day_trips}
    for bk in plan.bookings:
        if bk.status != "ACTIVE":
            continue
        valid_target = (
            (bk.target_kind == "LEG" and bk.target_id in leg_id_set)
            or (bk.target_kind == "TRANSIT" and bk.target_id in transit_id_set)
            or (bk.target_kind == "BOUNDARY_TRANSIT" and bk.target_id in boundary_id_set)
            or (bk.target_kind == "DAY_TRIP" and bk.target_id in day_trip_id_set)
        )
        if not valid_target:
            raise RouteInvariantError(
                "DANGLING_ACTIVE_BOOKING",
                f"Active booking {bk.booking_id} misses {bk.target_kind}:{bk.target_id}.",
            )


def _build_boundary_transits(
    legs: tuple[TripLeg, ...],
    start_boundary: BoundaryPoint | None,
    end_boundary: BoundaryPoint | None,
    existing: tuple[TripBoundaryTransit, ...] = (),
) -> tuple[TripBoundaryTransit, ...]:
    existing_by_kind = {bt.boundary_kind: bt for bt in existing}
    result: list[TripBoundaryTransit] = []
    if start_boundary is not None and _normalize_city(
        start_boundary.location_code
    ) != _normalize_city(legs[0].city_code):
        prev = existing_by_kind.get("START")
        if (
            prev is not None
            and _normalize_city(prev.from_location_code)
            == _normalize_city(start_boundary.location_code)
            and prev.leg_id == legs[0].leg_id
        ):
            result.append(prev)
        else:
            result.append(
                TripBoundaryTransit(
                    boundary_transit_id=f"bt-start-{legs[0].leg_id}",
                    boundary_kind="START",
                    from_location_code=start_boundary.location_code,
                    to_location_code=legs[0].city_code,
                    leg_id=legs[0].leg_id,
                    status="UNSPECIFIED",
                )
            )
    if end_boundary is not None and _normalize_city(end_boundary.location_code) != _normalize_city(
        legs[-1].city_code
    ):
        prev = existing_by_kind.get("END")
        if (
            prev is not None
            and _normalize_city(prev.to_location_code)
            == _normalize_city(end_boundary.location_code)
            and prev.leg_id == legs[-1].leg_id
        ):
            result.append(prev)
        else:
            result.append(
                TripBoundaryTransit(
                    boundary_transit_id=f"bt-end-{legs[-1].leg_id}",
                    boundary_kind="END",
                    from_location_code=legs[-1].city_code,
                    to_location_code=end_boundary.location_code,
                    leg_id=legs[-1].leg_id,
                    status="UNSPECIFIED",
                )
            )
    return tuple(result)


def _derive_leg_day_ranges(route: CandidateRoute) -> dict[str, tuple[int, int]]:
    days_by_stop: dict[str, list[int]] = {s.stop_id: [] for s in route.main_stops}
    for day_idx, stop_id in route.day_budget_contexts:
        if stop_id in days_by_stop:
            days_by_stop[stop_id].append(day_idx)
    ranges: dict[str, tuple[int, int]] = {}
    cursor = 1
    for stop in route.main_stops:
        assigned = sorted(days_by_stop[stop.stop_id])
        if assigned:
            ranges[stop.stop_id] = (assigned[0], assigned[-1])
            cursor = assigned[-1]
        else:
            start_day = min(cursor, route.total_days)
            end_day = min(start_day + max(0, stop.nights), route.total_days)
            ranges[stop.stop_id] = (start_day, end_day)
            cursor = end_day
    return ranges


def _compute_candidate_total_minor(route: CandidateRoute) -> int:
    total = 0
    for s in route.main_stops:
        total += (s.estimated_minor or 0) + s.overlap_lodging_minor
    for dt in route.day_trips:
        total += dt.estimated_minor or 0
    for tr in route.transits:
        if not tr.included_in_main_ticket:
            total += tr.estimated_minor or 0
    return total


def _canonical_route_equivalence_key(route: CandidateRoute) -> dict[str, Any]:
    """Complete semantic key of CandidateRoute used to guard idempotent re-finalization."""
    return {
        "total_days": route.total_days,
        "expected_travelers": route.expected_travelers,
        "start_boundary": (
            (
                _normalize_city(route.start_boundary.location_code),
                _normalize_country(route.start_boundary.country_code),
                route.start_boundary.timezone,
            )
            if route.start_boundary is not None
            else None
        ),
        "end_boundary": (
            (
                _normalize_city(route.end_boundary.location_code),
                _normalize_country(route.end_boundary.country_code),
                route.end_boundary.timezone,
            )
            if route.end_boundary is not None
            else None
        ),
        "main_stops": tuple(
            (
                s.stop_id,
                _normalize_city(s.city_code),
                _normalize_country(s.country_code),
                s.timezone,
                s.nights,
                s.estimated_minor,
                s.overlap_lodging_minor,
            )
            for s in route.main_stops
        ),
        "transits": tuple(
            (
                t.from_stop_id,
                t.to_stop_id,
                t.status,
                t.options,
                t.selected_option_id,
                t.estimated_minor,
                t.estimated_duration_minutes,
                t.overnight_kind,
                t.overnight_nights,
                t.included_in_main_ticket,
            )
            for t in route.transits
        ),
        "day_trips": tuple(
            sorted(
                (
                    dt.base_stop_id,
                    _normalize_city(dt.city_code),
                    _normalize_country(dt.country_code),
                    dt.estimated_minor,
                    dt.notes,
                )
                for dt in route.day_trips
            )
        ),
        "day_budget_contexts": tuple(sorted(route.day_budget_contexts)),
    }


def _route_matches_existing_plan_exactly(route: CandidateRoute, existing_plan: TripPlan) -> bool:
    """BR-ST04 / AC-ST10: Restore existing plan ONLY when every projected route field matches."""
    if existing_plan.trip_state != "PLANNING":
        return False
    projected = return_plan_to_exploring(existing_plan, new_route_id=route.route_id)
    return _canonical_route_equivalence_key(route) == _canonical_route_equivalence_key(projected)


def finalize_candidate_route(
    route: CandidateRoute,
    *,
    plan_id: str = "plan-1",
    existing_plan: TripPlan | None = None,
) -> TripPlan:
    """Finalize a complete CandidateRoute into Planning TripLegs, InterLegTransits & DayTrips."""
    validation = validate_candidate_route(route)
    if not validation.is_structurally_valid:
        raise RouteInvariantError(
            validation.structural_errors[0],
            f"Candidate route violates invariants: {', '.join(validation.structural_errors)}",
        )
    if not validation.is_complete_for_standard_finalize:
        raise IncompleteCandidateRouteError(validation.completeness_issues)

    # BR-ST04 / AC-ST10: Restore existing plan ONLY on complete semantic equivalence.
    if (
        existing_plan is not None
        and route.source_plan_revision_id == existing_plan.plan_revision_id
        and _route_matches_existing_plan_exactly(route, existing_plan)
    ):
        return replace(existing_plan, trip_state="PLANNING")

    ranges = _derive_leg_day_ranges(route)
    stop_to_leg_id = {s.stop_id: f"leg-{s.stop_id}" for s in route.main_stops}
    legs = tuple(
        TripLeg(
            leg_id=stop_to_leg_id[s.stop_id],
            city_code=s.city_code,
            country_code=s.country_code,
            timezone=s.timezone,
            start_day=ranges[s.stop_id][0],
            end_day=ranges[s.stop_id][1],
            nights=s.nights,
            estimated_minor=s.estimated_minor,
            source_stop_id=s.stop_id,
        )
        for s in route.main_stops
    )
    transits = tuple(
        InterLegTransit(
            transit_id=f"ilt-{t.transit_id}",
            from_leg_id=stop_to_leg_id[t.from_stop_id],
            to_leg_id=stop_to_leg_id[t.to_stop_id],
            status=t.status,
            options=t.options,
            selected_option_id=t.selected_option_id,
            overnight_kind=t.overnight_kind,
            overnight_nights=t.overnight_nights,
            departure_day=ranges[t.from_stop_id][1],
            estimated_minor=t.estimated_minor,
            estimated_duration_minutes=t.estimated_duration_minutes,
            included_in_main_ticket=t.included_in_main_ticket,
        )
        for t in route.transits
    )
    day_trips = tuple(
        DayTripDestination(
            day_trip_id=f"dt-{dt.day_trip_id}",
            base_leg_id=stop_to_leg_id[dt.base_stop_id],
            city_code=dt.city_code,
            country_code=dt.country_code,
            estimated_minor=dt.estimated_minor,
            notes=dt.notes,
        )
        for dt in route.day_trips
    )
    boundary_transits = _build_boundary_transits(legs, route.start_boundary, route.end_boundary)
    computed_total = _compute_candidate_total_minor(route)

    # Preserve immutable initial target budget across re-finalizations (BR-01.9).
    if existing_plan is not None and existing_plan.initial_target_budget_status == "SET":
        baseline_status: BudgetBaselineStatus = "SET"
        baseline_minor = existing_plan.initial_target_budget_minor
        forecast_rev = existing_plan.forecast_revision + 1
        next_rev = existing_plan.plan_revision + 1
    else:
        baseline_status = "SET"
        baseline_minor = computed_total
        forecast_rev = 1
        next_rev = 1

    # BR-ST04 / AC-ST03: On re-finalizing a different route, move orphaned bookings to Needs Review.
    carried_bookings: list[BookingRecord] = []
    carried_review: list[NeedsReviewEntry] = []
    if existing_plan is not None:
        new_leg_ids = {leg.leg_id for leg in legs}
        for bk in existing_plan.bookings:
            if bk.target_kind == "LEG" and bk.target_id in new_leg_ids:
                carried_bookings.append(bk)
            else:
                carried_bookings.append(replace(bk, status="NEEDS_REVIEW"))
                carried_review.append(
                    NeedsReviewEntry(
                        entry_id=f"nr-refinalize-{bk.booking_id}",
                        source_kind="HARD_BOOKING" if bk.is_hard_booking else "BOOKING",
                        source_id=bk.booking_id,
                        reason="REPLACED_BY_NEW_CANDIDATE_ROUTE",
                        original_target_id=bk.target_id,
                    )
                )

    plan = TripPlan(
        plan_id=plan_id,
        plan_revision=next_rev,
        plan_revision_id=f"{plan_id}-rev-{next_rev}",
        trip_state="PLANNING",
        total_days=route.total_days,
        expected_travelers=route.expected_travelers,
        legs=legs,
        inter_leg_transits=transits,
        boundary_transits=boundary_transits,
        day_trips=day_trips,
        bookings=tuple(carried_bookings),
        needs_review=tuple(carried_review),
        start_boundary=route.start_boundary,
        end_boundary=route.end_boundary,
        initial_target_budget_status=baseline_status,
        initial_target_budget_minor=baseline_minor,
        forecast_revision=forecast_rev,
        source_candidate_route_id=route.route_id,
    )
    assert_plan_invariants(plan)
    return plan


def start_planning_from_known_route(
    route: CandidateRoute,
    *,
    plan_id: str = "plan-known-1",
) -> TripPlan:
    """EC-01.1 shortcut: enter Planning without budget completeness gate; baseline stays UNSET."""
    validation = validate_candidate_route(route)
    if not validation.is_structurally_valid:
        raise RouteInvariantError(
            validation.structural_errors[0],
            f"Known-route shortcut violates invariants: {', '.join(validation.structural_errors)}",
        )

    ranges = _derive_leg_day_ranges(route)
    stop_to_leg_id = {s.stop_id: f"leg-{s.stop_id}" for s in route.main_stops}
    legs = tuple(
        TripLeg(
            leg_id=stop_to_leg_id[s.stop_id],
            city_code=s.city_code,
            country_code=s.country_code,
            timezone=s.timezone,
            start_day=ranges[s.stop_id][0],
            end_day=ranges[s.stop_id][1],
            nights=s.nights,
            estimated_minor=s.estimated_minor,
            source_stop_id=s.stop_id,
        )
        for s in route.main_stops
    )
    transits = tuple(
        InterLegTransit(
            transit_id=f"ilt-{t.transit_id}",
            from_leg_id=stop_to_leg_id[t.from_stop_id],
            to_leg_id=stop_to_leg_id[t.to_stop_id],
            status=t.status,
            options=t.options,
            selected_option_id=t.selected_option_id,
            overnight_kind=t.overnight_kind,
            overnight_nights=t.overnight_nights,
            departure_day=ranges[t.from_stop_id][1],
            estimated_minor=t.estimated_minor,
            estimated_duration_minutes=t.estimated_duration_minutes,
            included_in_main_ticket=t.included_in_main_ticket,
        )
        for t in route.transits
    )
    day_trips = tuple(
        DayTripDestination(
            day_trip_id=f"dt-{dt.day_trip_id}",
            base_leg_id=stop_to_leg_id[dt.base_stop_id],
            city_code=dt.city_code,
            country_code=dt.country_code,
            estimated_minor=dt.estimated_minor,
            notes=dt.notes,
        )
        for dt in route.day_trips
    )
    boundary_transits = _build_boundary_transits(legs, route.start_boundary, route.end_boundary)
    plan = TripPlan(
        plan_id=plan_id,
        plan_revision=1,
        plan_revision_id=f"{plan_id}-rev-1",
        trip_state="PLANNING",
        total_days=route.total_days,
        expected_travelers=route.expected_travelers,
        legs=legs,
        inter_leg_transits=transits,
        boundary_transits=boundary_transits,
        day_trips=day_trips,
        start_boundary=route.start_boundary,
        end_boundary=route.end_boundary,
        initial_target_budget_status="UNSET",
        initial_target_budget_minor=None,
        forecast_revision=1,
        source_candidate_route_id=route.route_id,
    )
    assert_plan_invariants(plan)
    return plan


def return_plan_to_exploring(plan: TripPlan, *, new_route_id: str) -> CandidateRoute:
    """BR-ST04 / AC-ST09: project current Planning structure back to CandidateRoute read-only."""
    if plan.trip_state != "PLANNING":
        raise RouteInvariantError(
            "INVALID_STATE_TRANSITION",
            "Only PLANNING trips may return to EXPLORING.",
        )
    stops = tuple(
        CandidateMainStop(
            stop_id=leg.source_stop_id or leg.leg_id,
            city_code=leg.city_code,
            country_code=leg.country_code,
            timezone=leg.timezone,
            nights=leg.nights,
            estimated_minor=leg.estimated_minor,
        )
        for leg in plan.legs
    )
    leg_to_stop = {leg.leg_id: (leg.source_stop_id or leg.leg_id) for leg in plan.legs}
    transits = tuple(
        CandidateTransit(
            transit_id=f"from-{t.transit_id}",
            from_stop_id=leg_to_stop[t.from_leg_id],
            to_stop_id=leg_to_stop[t.to_leg_id],
            status=t.status,
            options=t.options,
            selected_option_id=t.selected_option_id,
            estimated_minor=t.estimated_minor,
            estimated_duration_minutes=t.estimated_duration_minutes,
            overnight_kind=t.overnight_kind,
            overnight_nights=t.overnight_nights,
            included_in_main_ticket=t.included_in_main_ticket,
        )
        for t in plan.inter_leg_transits
    )
    day_trips = tuple(
        CandidateDayTrip(
            day_trip_id=f"from-{dt.day_trip_id}",
            base_stop_id=leg_to_stop[dt.base_leg_id],
            city_code=dt.city_code,
            country_code=dt.country_code,
            estimated_minor=dt.estimated_minor,
            notes=dt.notes,
        )
        for dt in plan.day_trips
    )
    day_contexts: list[tuple[int, str]] = []
    assigned_days: set[int] = set()
    for leg in plan.legs:
        for d in range(leg.start_day, leg.end_day + 1):
            if 1 <= d <= plan.total_days and d not in assigned_days:
                day_contexts.append((d, leg_to_stop[leg.leg_id]))
                assigned_days.add(d)
    for d in range(1, plan.total_days + 1):
        if d not in assigned_days:
            day_contexts.append((d, leg_to_stop[plan.legs[-1].leg_id]))

    return CandidateRoute(
        route_id=new_route_id,
        route_revision=1,
        total_days=plan.total_days,
        expected_travelers=plan.expected_travelers,
        main_stops=stops,
        transits=transits,
        day_trips=day_trips,
        day_budget_contexts=tuple(sorted(day_contexts)),
        start_boundary=plan.start_boundary,
        end_boundary=plan.end_boundary,
        source_plan_revision_id=plan.plan_revision_id,
    )


# ---------------------------------------------------------------------------
# Structural Commands, Impact Preview & Atomic Copy-on-Write Apply
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InsertTripLegCommand:
    new_leg: TripLeg
    insert_index: int
    duration_strategy: DurationStrategy = "EXTEND_TRIP"
    added_days: int = 0


@dataclass(frozen=True)
class RemoveTripLegCommand:
    leg_id: str


@dataclass(frozen=True)
class MoveTripLegCommand:
    new_leg_order: tuple[str, ...]


@dataclass(frozen=True)
class AddDayTripCommand:
    day_trip: DayTripDestination


@dataclass(frozen=True)
class ScheduleDayTripCommand:
    day_trip_id: str
    scheduled_day: int
    return_minute_of_day: int


@dataclass(frozen=True)
class RemoveDayTripCommand:
    day_trip_id: str


@dataclass(frozen=True)
class PromoteDayTripToTripLegCommand:
    day_trip_id: str
    new_leg_id: str
    new_leg_timezone: str
    nights: int
    split_base_leg: bool = True
    return_leg_id: str | None = None
    added_days: int = 0


@dataclass(frozen=True)
class DemoteTripLegToDayTripCommand:
    leg_id: str
    target_base_leg_id: str


@dataclass(frozen=True)
class ScheduleSlotProposal:
    item_id: str
    new_day_index: int
    new_start_minute: int
    new_end_minute: int


@dataclass(frozen=True)
class ApplyScheduleProposalCommand:
    proposals: tuple[ScheduleSlotProposal, ...]


@dataclass(frozen=True)
class FullDaySwapCommand:
    leg_id: str
    day_a: int
    day_b: int


StructureCommand = (
    InsertTripLegCommand
    | RemoveTripLegCommand
    | MoveTripLegCommand
    | AddDayTripCommand
    | ScheduleDayTripCommand
    | RemoveDayTripCommand
    | PromoteDayTripToTripLegCommand
    | DemoteTripLegToDayTripCommand
    | ApplyScheduleProposalCommand
    | FullDaySwapCommand
)


@dataclass(frozen=True)
class DayTripDecision:
    action: DayTripAction
    target_leg_id: str | None = None
    promoted_leg_id: str | None = None
    promoted_timezone: str = "UTC"


@dataclass(frozen=True)
class StructureChangeDecisions:
    hard_booking_actions: tuple[tuple[str, HardBookingAction], ...] = ()
    transit_data_actions: tuple[tuple[str, TransitDataAction], ...] = ()
    day_trip_actions: tuple[tuple[str, DayTripDecision], ...] = ()
    confirm_adjacent_city_merge: bool = False
    confirm_pinned_swap: bool = False
    confirm_apply_with_red_conflicts: bool = False

    def booking_action(self, booking_id: str) -> HardBookingAction | None:
        return dict(self.hard_booking_actions).get(booking_id)

    def transit_action(self, transit_id: str) -> TransitDataAction | None:
        return dict(self.transit_data_actions).get(transit_id)

    def day_trip_action(self, day_trip_id: str) -> DayTripDecision | None:
        return dict(self.day_trip_actions).get(day_trip_id)


@dataclass(frozen=True)
class StructureImpactPreview:
    command_type: str
    base_plan_revision: int
    rule_set_version: str
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    resulting_leg_count: int
    resulting_total_days: int
    blocking_reasons: tuple[str, ...]
    affected_hard_booking_ids: tuple[str, ...]
    affected_soft_booking_ids: tuple[str, ...]
    broken_transits_with_data_ids: tuple[str, ...]
    reusable_broken_transit_ids: tuple[str, ...]
    orphaned_day_trip_ids: tuple[str, ...]
    unscheduled_item_ids: tuple[str, ...]
    preserved_hard_booking_ids_on_original_slot: tuple[str, ...]
    red_conflict_item_ids: tuple[str, ...]
    adjacent_merge_pairs: tuple[tuple[str, str], ...]
    boundaries_changed: tuple[BoundaryKind, ...]
    visa_reentry_warnings: tuple[str, ...]
    budget_forecast_revision_needed: bool

    @property
    def can_proceed_with_decisions(self) -> bool:
        return len(self.blocking_reasons) == 0


def _serialize_command_for_hash(command: StructureCommand) -> dict[str, Any]:
    if isinstance(command, InsertTripLegCommand):
        return {
            "type": "InsertTripLeg",
            "insert_index": command.insert_index,
            "duration_strategy": command.duration_strategy,
            "added_days": command.added_days,
            "new_leg": {
                "leg_id": command.new_leg.leg_id,
                "city_code": _normalize_city(command.new_leg.city_code),
                "country_code": _normalize_country(command.new_leg.country_code),
                "timezone": command.new_leg.timezone,
                "start_day": command.new_leg.start_day,
                "end_day": command.new_leg.end_day,
                "nights": command.new_leg.nights,
            },
        }
    if isinstance(command, RemoveTripLegCommand):
        return {"type": "RemoveTripLeg", "leg_id": command.leg_id}
    if isinstance(command, MoveTripLegCommand):
        return {"type": "MoveTripLeg", "new_leg_order": list(command.new_leg_order)}
    if isinstance(command, AddDayTripCommand):
        return {
            "type": "AddDayTrip",
            "day_trip_id": command.day_trip.day_trip_id,
            "base_leg_id": command.day_trip.base_leg_id,
            "city_code": _normalize_city(command.day_trip.city_code),
        }
    if isinstance(command, ScheduleDayTripCommand):
        return {
            "type": "ScheduleDayTrip",
            "day_trip_id": command.day_trip_id,
            "scheduled_day": command.scheduled_day,
            "return_minute_of_day": command.return_minute_of_day,
        }
    if isinstance(command, RemoveDayTripCommand):
        return {"type": "RemoveDayTrip", "day_trip_id": command.day_trip_id}
    if isinstance(command, PromoteDayTripToTripLegCommand):
        return {
            "type": "PromoteDayTripToTripLeg",
            "day_trip_id": command.day_trip_id,
            "new_leg_id": command.new_leg_id,
            "new_leg_timezone": command.new_leg_timezone,
            "nights": command.nights,
            "split_base_leg": command.split_base_leg,
            "return_leg_id": command.return_leg_id,
            "added_days": command.added_days,
        }
    if isinstance(command, DemoteTripLegToDayTripCommand):
        return {
            "type": "DemoteTripLegToDayTrip",
            "leg_id": command.leg_id,
            "target_base_leg_id": command.target_base_leg_id,
        }
    if isinstance(command, ApplyScheduleProposalCommand):
        return {
            "type": "ApplyScheduleProposal",
            "proposals": [
                {
                    "item_id": p.item_id,
                    "new_day_index": p.new_day_index,
                    "new_start_minute": p.new_start_minute,
                    "new_end_minute": p.new_end_minute,
                }
                for p in command.proposals
            ],
        }
    return {
        "type": "FullDaySwap",
        "leg_id": command.leg_id,
        "day_a": command.day_a,
        "day_b": command.day_b,
    }


def _plan_snapshot_for_hash(plan: TripPlan) -> dict[str, Any]:
    return {
        "plan_id": plan.plan_id,
        "plan_revision": plan.plan_revision,
        "trip_state": plan.trip_state,
        "total_days": plan.total_days,
        "legs": [
            {
                "leg_id": leg.leg_id,
                "city_code": _normalize_city(leg.city_code),
                "country_code": _normalize_country(leg.country_code),
                "nights": leg.nights,
                "started": leg.started,
            }
            for leg in plan.legs
        ],
        "transits": [
            {
                "transit_id": t.transit_id,
                "from_leg_id": t.from_leg_id,
                "to_leg_id": t.to_leg_id,
                "status": t.status,
                "started": t.started,
            }
            for t in plan.inter_leg_transits
        ],
        "day_trips": [
            {
                "day_trip_id": dt.day_trip_id,
                "base_leg_id": dt.base_leg_id,
                "scheduled_day": dt.scheduled_day,
            }
            for dt in plan.day_trips
        ],
        "hard_bookings": sorted(
            bk.booking_id for bk in plan.bookings if bk.is_hard_booking and bk.status == "ACTIVE"
        ),
    }


def _compute_adjacent_merge_plan(
    ordered_legs: tuple[TripLeg, ...],
) -> tuple[tuple[TripLeg, ...], tuple[tuple[str, str], ...], dict[str, str]]:
    """Collapse adjacent same-city legs into keeper legs, returning merge pairs & redirects."""
    merged: list[TripLeg] = []
    merge_pairs: list[tuple[str, str]] = []
    merged_from_to: dict[str, str] = {}
    for leg in ordered_legs:
        if merged and _normalize_city(merged[-1].city_code) == _normalize_city(leg.city_code):
            keeper = merged[-1]
            merged[-1] = replace(
                keeper,
                end_day=max(keeper.end_day, leg.end_day),
                nights=keeper.nights + leg.nights,
            )
            merge_pairs.append((keeper.leg_id, leg.leg_id))
            merged_from_to[leg.leg_id] = keeper.leg_id
        else:
            merged.append(leg)
    return tuple(merged), tuple(merge_pairs), merged_from_to


def _recalculate_leg_timeline(
    legs: tuple[TripLeg, ...],
    total_days: int,
    old_transits: tuple[InterLegTransit, ...],
) -> tuple[TripLeg, ...]:
    """Recompute strictly monotonic chronological (start_day, end_day) across editable legs."""
    overnight_by_pair = {(t.from_leg_id, t.to_leg_id): t.overnight_nights for t in old_transits}
    recalculated: list[TripLeg] = []
    cursor = 1
    for idx, leg in enumerate(legs):
        if leg.started:
            recalculated.append(leg)
            cursor = leg.end_day
        else:
            start_day = min(max(1, cursor), total_days)
            end_day = min(start_day + max(0, leg.nights), total_days)
            recalculated.append(replace(leg, start_day=start_day, end_day=end_day))
            cursor = end_day
        if idx < len(legs) - 1:
            overnight = overnight_by_pair.get((leg.leg_id, legs[idx + 1].leg_id), 0)
            cursor = min(total_days, cursor + max(0, overnight))
    return tuple(recalculated)


def _is_transit_compatible_for_reuse(
    old_tr: InterLegTransit,
    old_leg_by_id: dict[str, TripLeg],
    new_from_leg: TripLeg,
    new_to_leg: TripLeg,
) -> bool:
    """Verify origin/destination city AND every option segment endpoint match the new pair."""
    old_from = old_leg_by_id.get(old_tr.from_leg_id)
    old_to = old_leg_by_id.get(old_tr.to_leg_id)
    if old_from is None or old_to is None:
        return False
    new_from_city = _normalize_city(new_from_leg.city_code)
    new_to_city = _normalize_city(new_to_leg.city_code)
    if (
        _normalize_city(old_from.city_code) != new_from_city
        or _normalize_city(old_to.city_code) != new_to_city
    ):
        return False
    for opt in old_tr.options:
        if opt.segments:
            if _normalize_city(opt.segments[0].origin_code) != new_from_city:
                return False
            if _normalize_city(opt.segments[-1].destination_code) != new_to_city:
                return False
            for seg_idx in range(len(opt.segments) - 1):
                if _normalize_city(opt.segments[seg_idx].destination_code) != _normalize_city(
                    opt.segments[seg_idx + 1].origin_code
                ):
                    return False
    return True


def _compute_reusable_broken_transits(
    old_legs: tuple[TripLeg, ...],
    old_transits: tuple[InterLegTransit, ...],
    new_legs: tuple[TripLeg, ...],
    broken_transit_ids: set[str],
) -> tuple[str, ...]:
    """Return broken transits that have at least one endpoint-compatible newly created target."""
    old_leg_by_id = {leg.leg_id: leg for leg in old_legs}
    old_pairs = {(t.from_leg_id, t.to_leg_id) for t in old_transits}
    new_created_pairs = [
        (new_legs[idx], new_legs[idx + 1])
        for idx in range(len(new_legs) - 1)
        if (new_legs[idx].leg_id, new_legs[idx + 1].leg_id) not in old_pairs
    ]
    reusable: list[str] = []
    for tr in old_transits:
        if tr.transit_id not in broken_transit_ids or not tr.has_user_data:
            continue
        if any(
            _is_transit_compatible_for_reuse(tr, old_leg_by_id, f_leg, t_leg)
            for f_leg, t_leg in new_created_pairs
        ):
            reusable.append(tr.transit_id)
    return tuple(sorted(reusable))


def _is_leg_started_or_in_flight(plan: TripPlan, leg_index: int) -> bool:
    """BR-ST10: leg is locked as past/in-flight if started or its incoming transit started."""
    if plan.legs[leg_index].started:
        return True
    return bool(leg_index > 0 and plan.inter_leg_transits[leg_index - 1].started)


def _bookings_for_targets(
    plan: TripPlan,
    *,
    leg_ids: set[str] | None = None,
    transit_ids: set[str] | None = None,
    boundary_ids: set[str] | None = None,
    day_trip_ids: set[str] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    hard: list[str] = []
    soft: list[str] = []
    for bk in plan.bookings:
        if bk.status != "ACTIVE":
            continue
        hit = (
            (bk.target_kind == "LEG" and leg_ids is not None and bk.target_id in leg_ids)
            or (
                bk.target_kind == "TRANSIT"
                and transit_ids is not None
                and bk.target_id in transit_ids
            )
            or (
                bk.target_kind == "BOUNDARY_TRANSIT"
                and boundary_ids is not None
                and bk.target_id in boundary_ids
            )
            or (
                bk.target_kind == "DAY_TRIP"
                and day_trip_ids is not None
                and bk.target_id in day_trip_ids
            )
        )
        if hit:
            if bk.is_hard_booking:
                hard.append(bk.booking_id)
            else:
                soft.append(bk.booking_id)
    return tuple(sorted(hard)), tuple(sorted(soft))


def _intervals_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def _participants_overlap(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    return bool(set(a) & set(b))


def preview_structure_change(
    plan: TripPlan,
    command: StructureCommand,
    *,
    now_utc: datetime,
    rule_set_version: str = ROUTE_RULE_SET_VERSION,
    token_ttl_seconds: int = 900,
) -> StructureImpactPreview:
    """Strictly pure, non-mutating Impact Preview (Phase 1 of Preview -> Apply contract)."""
    if isinstance(command, DemoteTripLegToDayTripCommand):
        raise UnsupportedCommandError(
            "TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED",
            "Demoting TripLeg to DayTrip is excluded from the R1 baseline pending BA Decision Log.",
        )

    assert_plan_invariants(plan)

    blocking: list[str] = []
    affected_hard: tuple[str, ...] = ()
    affected_soft: tuple[str, ...] = ()
    broken_transits_with_data: list[str] = []
    orphaned_day_trips: list[str] = []
    unscheduled_items: list[str] = []
    preserved_hard_slots: list[str] = []
    red_conflicts: list[str] = []
    adjacent_merge_pairs: list[tuple[str, str]] = []
    boundaries_changed: list[BoundaryKind] = []
    resulting_legs: tuple[TripLeg, ...] = plan.legs
    resulting_total_days = plan.total_days
    budget_revision_needed = False

    if plan.trip_state not in ("PLANNING", "ACTIVE"):
        blocking.append(f"IMMUTABLE_TRIP_STATE:{plan.trip_state}")

    if isinstance(command, InsertTripLegCommand):
        budget_revision_needed = True
        if command.insert_index < 0 or command.insert_index > len(plan.legs):
            blocking.append("INVALID_INSERT_INDEX")
        if any(leg.leg_id == command.new_leg.leg_id for leg in plan.legs):
            blocking.append("DUPLICATE_LEG_ID")
        if command.new_leg.nights < 0:
            blocking.append("NEGATIVE_LEG_NIGHTS")

        if (
            plan.trip_state == "ACTIVE"
            and 0 <= command.insert_index <= len(plan.legs)
            and any(
                _is_leg_started_or_in_flight(plan, i)
                for i in range(command.insert_index, len(plan.legs))
            )
        ):
            blocking.append("ACTIVE_PAST_OR_STARTED_LEG_LOCKED")

        added = command.added_days if command.duration_strategy == "EXTEND_TRIP" else 0
        resulting_total_days = plan.total_days + max(0, added)
        if len(plan.legs) + 1 > MAX_TRIP_LEGS:
            blocking.append("EXCEEDS_MAX_LEGS")
        if resulting_total_days > MAX_TRIP_DAYS:
            blocking.append("EXCEEDS_MAX_DAYS")

        if 0 <= command.insert_index <= len(plan.legs):
            resulting_legs = (
                *plan.legs[: command.insert_index],
                command.new_leg,
                *plan.legs[command.insert_index :],
            )
            if command.insert_index > 0 and _normalize_city(
                plan.legs[command.insert_index - 1].city_code
            ) == _normalize_city(command.new_leg.city_code):
                blocking.append("ADJACENT_DUPLICATE_CITY")
            if command.insert_index < len(plan.legs) and _normalize_city(
                plan.legs[command.insert_index].city_code
            ) == _normalize_city(command.new_leg.city_code):
                blocking.append("ADJACENT_DUPLICATE_CITY")

            broken_t_ids: set[str] = set()
            if 0 < command.insert_index < len(plan.legs):
                split_tr = plan.inter_leg_transits[command.insert_index - 1]
                broken_t_ids.add(split_tr.transit_id)
                if split_tr.has_user_data:
                    broken_transits_with_data.append(split_tr.transit_id)

            replaced_bt_ids: set[str] = set()
            if command.insert_index == 0 and plan.start_boundary is not None:
                boundaries_changed.append("START")
                for bt in plan.boundary_transits:
                    if bt.boundary_kind == "START":
                        replaced_bt_ids.add(bt.boundary_transit_id)
            if command.insert_index == len(plan.legs) and plan.end_boundary is not None:
                boundaries_changed.append("END")
                for bt in plan.boundary_transits:
                    if bt.boundary_kind == "END":
                        replaced_bt_ids.add(bt.boundary_transit_id)

            recalc_insert = _recalculate_leg_timeline(
                resulting_legs, resulting_total_days, plan.inter_leg_transits
            )
            old_ranges_ins = {leg.leg_id: (leg.start_day, leg.end_day) for leg in plan.legs}
            shifted_leg_ids = {
                leg.leg_id
                for leg in recalc_insert
                if leg.leg_id in old_ranges_ins
                and (leg.start_day, leg.end_day) != old_ranges_ins[leg.leg_id]
            }
            affected_hard, affected_soft = _bookings_for_targets(
                plan,
                leg_ids=shifted_leg_ids,
                transit_ids=broken_t_ids,
                boundary_ids=replaced_bt_ids,
            )

    elif isinstance(command, RemoveTripLegCommand):
        budget_revision_needed = True
        idx_list = [i for i, leg in enumerate(plan.legs) if leg.leg_id == command.leg_id]
        if not idx_list:
            blocking.append("UNKNOWN_LEG_ID")
        elif len(plan.legs) <= 1:
            blocking.append("LAST_LEG_CANNOT_BE_REMOVED")
        else:
            rem_idx = idx_list[0]
            if plan.trip_state == "ACTIVE" and _is_leg_started_or_in_flight(plan, rem_idx):
                blocking.append("ACTIVE_PAST_OR_STARTED_LEG_LOCKED")

            remaining = plan.legs[:rem_idx] + plan.legs[rem_idx + 1 :]
            merged_preview_legs, merge_pairs, merged_from_to = _compute_adjacent_merge_plan(
                remaining
            )
            adjacent_merge_pairs.extend(merge_pairs)
            resulting_legs = merged_preview_legs

            broken_t_ids = set()
            if rem_idx > 0:
                t_in = plan.inter_leg_transits[rem_idx - 1]
                broken_t_ids.add(t_in.transit_id)
                if t_in.has_user_data:
                    broken_transits_with_data.append(t_in.transit_id)
            if rem_idx < len(plan.legs) - 1:
                t_out = plan.inter_leg_transits[rem_idx]
                broken_t_ids.add(t_out.transit_id)
                if t_out.has_user_data:
                    broken_transits_with_data.append(t_out.transit_id)

            replaced_bt_ids = set()
            if (
                resulting_legs
                and resulting_legs[0].leg_id != plan.legs[0].leg_id
                and plan.start_boundary is not None
            ):
                boundaries_changed.append("START")
                for bt in plan.boundary_transits:
                    if bt.boundary_kind == "START":
                        replaced_bt_ids.add(bt.boundary_transit_id)
            if (
                resulting_legs
                and resulting_legs[-1].leg_id != plan.legs[-1].leg_id
                and plan.end_boundary is not None
            ):
                boundaries_changed.append("END")
                for bt in plan.boundary_transits:
                    if bt.boundary_kind == "END":
                        replaced_bt_ids.add(bt.boundary_transit_id)

            orphaned_day_trips = sorted(
                dt.day_trip_id for dt in plan.day_trips if dt.base_leg_id == command.leg_id
            )
            for item in plan.schedule_items:
                if item.leg_id == command.leg_id and item.fixity != "HARD_BOOKING":
                    unscheduled_items.append(item.item_id)

            affected_leg_ids = {command.leg_id} | set(merged_from_to.keys())
            affected_hard, affected_soft = _bookings_for_targets(
                plan,
                leg_ids=affected_leg_ids,
                transit_ids=broken_t_ids,
                boundary_ids=replaced_bt_ids,
                day_trip_ids=set(orphaned_day_trips),
            )

    elif isinstance(command, MoveTripLegCommand):
        budget_revision_needed = True
        by_id = {leg.leg_id: leg for leg in plan.legs}
        if len(command.new_leg_order) != len(plan.legs) or set(command.new_leg_order) != set(by_id):
            blocking.append("INVALID_LEG_ORDER")
        else:
            if plan.trip_state == "ACTIVE":
                for pos, leg in enumerate(plan.legs):
                    if _is_leg_started_or_in_flight(plan, pos) and (
                        command.new_leg_order[pos] != leg.leg_id
                    ):
                        blocking.append("ACTIVE_PAST_OR_STARTED_LEG_LOCKED")
                        break

            reordered = tuple(by_id[lid] for lid in command.new_leg_order)
            merged_preview_legs, merge_pairs, merged_from_to = _compute_adjacent_merge_plan(
                reordered
            )
            adjacent_merge_pairs.extend(merge_pairs)
            resulting_legs = merged_preview_legs

            new_pairs = {
                (resulting_legs[idx].leg_id, resulting_legs[idx + 1].leg_id)
                for idx in range(len(resulting_legs) - 1)
            }
            broken_t_ids = set()
            for tr in plan.inter_leg_transits:
                if (tr.from_leg_id, tr.to_leg_id) not in new_pairs:
                    broken_t_ids.add(tr.transit_id)
                    if tr.has_user_data:
                        broken_transits_with_data.append(tr.transit_id)

            moved_leg_ids = {
                leg.leg_id
                for idx, leg in enumerate(plan.legs)
                if command.new_leg_order[idx] != leg.leg_id
            } | set(merged_from_to.keys())
            replaced_bt_ids = set()
            if resulting_legs[0].leg_id != plan.legs[0].leg_id and plan.start_boundary is not None:
                boundaries_changed.append("START")
                for bt in plan.boundary_transits:
                    if bt.boundary_kind == "START":
                        replaced_bt_ids.add(bt.boundary_transit_id)
            if resulting_legs[-1].leg_id != plan.legs[-1].leg_id and plan.end_boundary is not None:
                boundaries_changed.append("END")
                for bt in plan.boundary_transits:
                    if bt.boundary_kind == "END":
                        replaced_bt_ids.add(bt.boundary_transit_id)

            # EC-04.2: HardBookings on moved or merged-away legs require explicit disposition.
            affected_hard, affected_soft = _bookings_for_targets(
                plan,
                leg_ids=moved_leg_ids,
                transit_ids=broken_t_ids,
                boundary_ids=replaced_bt_ids,
            )

    elif isinstance(command, AddDayTripCommand):
        leg_ids = {leg.leg_id for leg in plan.legs}
        if command.day_trip.base_leg_id not in leg_ids:
            blocking.append("UNKNOWN_BASE_LEG")
        if any(dt.day_trip_id == command.day_trip.day_trip_id for dt in plan.day_trips):
            blocking.append("DUPLICATE_DAY_TRIP_ID")
        budget_revision_needed = command.day_trip.estimated_minor is not None

    elif isinstance(command, ScheduleDayTripCommand):
        dt_match = [dt for dt in plan.day_trips if dt.day_trip_id == command.day_trip_id]
        if not dt_match:
            blocking.append("UNKNOWN_DAY_TRIP")
        else:
            dt = dt_match[0]
            base_leg = next(leg for leg in plan.legs if leg.leg_id == dt.base_leg_id)
            if not (base_leg.start_day <= command.scheduled_day <= base_leg.end_day):
                blocking.append("DAY_TRIP_OUTSIDE_BASE_LEG_DAYS")
            outgoing = next(
                (t for t in plan.inter_leg_transits if t.from_leg_id == base_leg.leg_id),
                None,
            )
            if (
                outgoing is not None
                and outgoing.departure_day == command.scheduled_day
                and outgoing.departure_minute_of_day is not None
                and command.return_minute_of_day > outgoing.departure_minute_of_day
            ):
                blocking.append("DAY_TRIP_CONFLICTS_WITH_DEPARTING_TRANSIT")

    elif isinstance(command, RemoveDayTripCommand):
        dt_match = [dt for dt in plan.day_trips if dt.day_trip_id == command.day_trip_id]
        if not dt_match:
            blocking.append("UNKNOWN_DAY_TRIP")
        else:
            budget_revision_needed = True
            for item in plan.schedule_items:
                if item.day_trip_id == command.day_trip_id and item.fixity != "HARD_BOOKING":
                    unscheduled_items.append(item.item_id)
            affected_hard, affected_soft = _bookings_for_targets(
                plan,
                day_trip_ids={command.day_trip_id},
            )

    elif isinstance(command, PromoteDayTripToTripLegCommand):
        budget_revision_needed = True
        dt_match = [dt for dt in plan.day_trips if dt.day_trip_id == command.day_trip_id]
        if not dt_match:
            blocking.append("UNKNOWN_DAY_TRIP")
        else:
            dt = dt_match[0]
            base_idx = next(i for i, leg in enumerate(plan.legs) if leg.leg_id == dt.base_leg_id)
            base_leg = plan.legs[base_idx]
            if plan.trip_state == "ACTIVE" and _is_leg_started_or_in_flight(plan, base_idx):
                blocking.append("ACTIVE_PAST_OR_STARTED_LEG_LOCKED")
            if any(leg.leg_id == command.new_leg_id for leg in plan.legs):
                blocking.append("DUPLICATE_LEG_ID")
            if _normalize_city(dt.city_code) == _normalize_city(base_leg.city_code):
                blocking.append("ADJACENT_DUPLICATE_CITY")
            if command.nights < 0:
                blocking.append("NEGATIVE_LEG_NIGHTS")

            extra_legs = 2 if command.split_base_leg else 1
            if len(plan.legs) + extra_legs > MAX_TRIP_LEGS:
                blocking.append("EXCEEDS_MAX_LEGS")
            resulting_total_days = plan.total_days + max(0, command.added_days)
            if resulting_total_days > MAX_TRIP_DAYS:
                blocking.append("EXCEEDS_MAX_DAYS")

            if command.split_base_leg:
                ret_id = command.return_leg_id or f"{base_leg.leg_id}-return"
                if any(leg.leg_id == ret_id for leg in plan.legs) or ret_id == command.new_leg_id:
                    blocking.append("DUPLICATE_RETURN_LEG_ID")
                promoted_leg = TripLeg(
                    leg_id=command.new_leg_id,
                    city_code=dt.city_code,
                    country_code=dt.country_code,
                    timezone=command.new_leg_timezone,
                    start_day=dt.scheduled_day or base_leg.start_day,
                    end_day=min(
                        resulting_total_days,
                        (dt.scheduled_day or base_leg.start_day) + command.nights,
                    ),
                    nights=command.nights,
                    estimated_minor=dt.estimated_minor,
                )
                return_leg = replace(base_leg, leg_id=ret_id)
                resulting_legs = (
                    *plan.legs[: base_idx + 1],
                    promoted_leg,
                    return_leg,
                    *plan.legs[base_idx + 1 :],
                )
                broken_t_ids = set()
                if base_idx < len(plan.legs) - 1:
                    broken_tr = plan.inter_leg_transits[base_idx]
                    broken_t_ids.add(broken_tr.transit_id)
                    if broken_tr.has_user_data:
                        broken_transits_with_data.append(broken_tr.transit_id)
                replaced_bt_ids = set()
                if base_idx == len(plan.legs) - 1 and plan.end_boundary is not None:
                    boundaries_changed.append("END")
                    for bt in plan.boundary_transits:
                        if bt.boundary_kind == "END":
                            replaced_bt_ids.add(bt.boundary_transit_id)
                affected_hard, affected_soft = _bookings_for_targets(
                    plan,
                    leg_ids={base_leg.leg_id},
                    transit_ids=broken_t_ids,
                    boundary_ids=replaced_bt_ids,
                )
            else:
                promoted_leg = TripLeg(
                    leg_id=command.new_leg_id,
                    city_code=dt.city_code,
                    country_code=dt.country_code,
                    timezone=command.new_leg_timezone,
                    start_day=base_leg.end_day,
                    end_day=min(resulting_total_days, base_leg.end_day + command.nights),
                    nights=command.nights,
                    estimated_minor=dt.estimated_minor,
                )
                if base_idx + 1 < len(plan.legs) and _normalize_city(
                    plan.legs[base_idx + 1].city_code
                ) == _normalize_city(dt.city_code):
                    blocking.append("ADJACENT_DUPLICATE_CITY")
                resulting_legs = (
                    *plan.legs[: base_idx + 1],
                    promoted_leg,
                    *plan.legs[base_idx + 1 :],
                )
                broken_t_ids = set()
                if base_idx < len(plan.legs) - 1:
                    broken_tr = plan.inter_leg_transits[base_idx]
                    broken_t_ids.add(broken_tr.transit_id)
                    if broken_tr.has_user_data:
                        broken_transits_with_data.append(broken_tr.transit_id)
                replaced_bt_ids = set()
                if base_idx == len(plan.legs) - 1 and plan.end_boundary is not None:
                    boundaries_changed.append("END")
                    for bt in plan.boundary_transits:
                        if bt.boundary_kind == "END":
                            replaced_bt_ids.add(bt.boundary_transit_id)
                affected_hard, affected_soft = _bookings_for_targets(
                    plan,
                    transit_ids=broken_t_ids,
                    boundary_ids=replaced_bt_ids,
                )

    elif isinstance(command, ApplyScheduleProposalCommand):
        items_by_id = {it.item_id: it for it in plan.schedule_items}
        hard_items = [it for it in plan.schedule_items if it.fixity == "HARD_BOOKING"]
        for prop in command.proposals:
            proposed_item = items_by_id.get(prop.item_id)
            if proposed_item is None:
                blocking.append(f"UNKNOWN_SCHEDULE_ITEM:{prop.item_id}")
                continue
            if proposed_item.fixity == "HARD_BOOKING":
                blocking.append(f"HARD_BOOKING_IMMUTABLE:{proposed_item.item_id}")
                preserved_hard_slots.append(proposed_item.item_id)
                continue
            if proposed_item.fixity == "PINNED":
                blocking.append(f"PINNED_ITEM_PROTECTED_FROM_OPTIMIZER:{proposed_item.item_id}")
                continue
            for hb in hard_items:
                if (
                    hb.leg_id == proposed_item.leg_id
                    and hb.day_index == prop.new_day_index
                    and _participants_overlap(proposed_item.participants, hb.participants)
                    and _intervals_overlap(
                        prop.new_start_minute,
                        prop.new_end_minute,
                        hb.start_minute,
                        hb.end_minute,
                    )
                ):
                    red_conflicts.append(proposed_item.item_id)
                    preserved_hard_slots.append(hb.item_id)

    elif isinstance(command, FullDaySwapCommand):
        leg_match = [leg for leg in plan.legs if leg.leg_id == command.leg_id]
        if not leg_match:
            blocking.append("UNKNOWN_LEG_ID")
        else:
            leg = leg_match[0]
            if not (leg.start_day <= command.day_a <= leg.end_day) or not (
                leg.start_day <= command.day_b <= leg.end_day
            ):
                blocking.append("SWAP_DAY_OUTSIDE_LEG")
            if command.day_a == command.day_b:
                blocking.append("SWAP_SAME_DAY")
            # HardBookings stay locked on their original day; detect overlaps with swapped items.
            day_items = [
                it
                for it in plan.schedule_items
                if it.leg_id == command.leg_id and it.day_index in (command.day_a, command.day_b)
            ]
            hard_on_a = [
                it
                for it in day_items
                if it.fixity == "HARD_BOOKING" and it.day_index == command.day_a
            ]
            hard_on_b = [
                it
                for it in day_items
                if it.fixity == "HARD_BOOKING" and it.day_index == command.day_b
            ]
            preserved_hard_slots.extend(sorted(it.item_id for it in (*hard_on_a, *hard_on_b)))
            for it in day_items:
                if it.fixity == "HARD_BOOKING":
                    continue
                target_hards = hard_on_b if it.day_index == command.day_a else hard_on_a
                for hb in target_hards:
                    if _participants_overlap(it.participants, hb.participants) and (
                        _intervals_overlap(
                            it.start_minute, it.end_minute, hb.start_minute, hb.end_minute
                        )
                    ):
                        red_conflicts.append(it.item_id)

    visa_reentries = detect_country_reentries(tuple(leg.country_code for leg in resulting_legs))
    reusable_broken = _compute_reusable_broken_transits(
        plan.legs,
        plan.inter_leg_transits,
        resulting_legs,
        set(broken_transits_with_data),
    )

    cmd_payload = _serialize_command_for_hash(command)
    hash_input = {
        "base_plan": _plan_snapshot_for_hash(plan),
        "command": cmd_payload,
        "rule_set_version": rule_set_version,
    }
    preview_input_hash = compute_jcs_sha256(hash_input)
    token_material = {
        "blocking_reasons": sorted(set(blocking)),
        "preview_input_hash": preview_input_hash,
        "resulting_leg_count": len(resulting_legs),
        "resulting_total_days": resulting_total_days,
    }
    preview_token = f"prev_{compute_jcs_sha256(token_material)[:24]}"

    return StructureImpactPreview(
        command_type=str(cmd_payload["type"]),
        base_plan_revision=plan.plan_revision,
        rule_set_version=rule_set_version,
        preview_input_hash=preview_input_hash,
        preview_token=preview_token,
        expires_at_utc=now_utc + timedelta(seconds=token_ttl_seconds),
        resulting_leg_count=len(resulting_legs),
        resulting_total_days=resulting_total_days,
        blocking_reasons=tuple(sorted(set(blocking))),
        affected_hard_booking_ids=affected_hard,
        affected_soft_booking_ids=affected_soft,
        broken_transits_with_data_ids=tuple(sorted(set(broken_transits_with_data))),
        reusable_broken_transit_ids=reusable_broken,
        orphaned_day_trip_ids=tuple(sorted(set(orphaned_day_trips))),
        unscheduled_item_ids=tuple(sorted(set(unscheduled_items))),
        preserved_hard_booking_ids_on_original_slot=tuple(sorted(set(preserved_hard_slots))),
        red_conflict_item_ids=tuple(sorted(set(red_conflicts))),
        adjacent_merge_pairs=tuple(adjacent_merge_pairs),
        boundaries_changed=tuple(boundaries_changed),
        visa_reentry_warnings=visa_reentries,
        budget_forecast_revision_needed=budget_revision_needed,
    )


def _rebuild_plan_transits(
    new_legs: tuple[TripLeg, ...],
    old_legs: tuple[TripLeg, ...],
    old_transits: tuple[InterLegTransit, ...],
    *,
    decisions: StructureChangeDecisions,
    review_entries: list[NeedsReviewEntry],
) -> tuple[InterLegTransit, ...]:
    by_pair = {(t.from_leg_id, t.to_leg_id): t for t in old_transits}
    old_leg_by_id = {leg.leg_id: leg for leg in old_legs}
    used_ids: set[str] = set()
    existing_ids = {t.transit_id for t in old_transits}
    rebuilt: list[InterLegTransit] = []
    newly_created_indices: set[int] = set()

    for idx in range(len(new_legs) - 1):
        pair = (new_legs[idx].leg_id, new_legs[idx + 1].leg_id)
        if pair in by_pair:
            tr = by_pair[pair]
            updated_dep = tr.departure_day if tr.started else new_legs[idx].end_day
            rebuilt.append(replace(tr, departure_day=updated_dep))
            used_ids.add(tr.transit_id)
        else:
            tid = f"ilt-{pair[0]}-to-{pair[1]}"
            counter = 1
            while tid in existing_ids:
                counter += 1
                tid = f"ilt-{pair[0]}-to-{pair[1]}-{counter}"
            existing_ids.add(tid)
            newly_created_indices.add(idx)
            rebuilt.append(
                InterLegTransit(
                    transit_id=tid,
                    from_leg_id=pair[0],
                    to_leg_id=pair[1],
                    status="UNSPECIFIED",
                    departure_day=new_legs[idx].end_day,
                )
            )

    claimed_reuse_indices: set[int] = set()
    for old_tr in old_transits:
        if old_tr.transit_id not in used_ids and old_tr.has_user_data:
            act = decisions.transit_action(old_tr.transit_id)
            if act is None:
                raise DecisionRequiredError(
                    "TRANSIT_DECISION_REQUIRED",
                    f"Broken transit {old_tr.transit_id} with user data requires a decision.",
                )
            if act == "KEEP_IN_NEEDS_REVIEW":
                review_entries.append(
                    NeedsReviewEntry(
                        entry_id=f"nr-transit-{old_tr.transit_id}",
                        source_kind="TRANSIT",
                        source_id=old_tr.transit_id,
                        reason="STRUCTURAL_ROUTE_CHANGE",
                        original_target_id=f"{old_tr.from_leg_id}->{old_tr.to_leg_id}",
                    )
                )
            elif act == "REUSE":
                compatible_indices = [
                    idx
                    for idx in sorted(newly_created_indices)
                    if _is_transit_compatible_for_reuse(
                        old_tr,
                        old_leg_by_id,
                        new_legs[idx],
                        new_legs[idx + 1],
                    )
                ]
                if not compatible_indices:
                    raise RouteInvariantError(
                        "INCOMPATIBLE_TRANSIT_REUSE",
                        f"Broken transit {old_tr.transit_id} endpoints/segments are incompatible "
                        "with any newly created leg pair; keep in Needs Review instead.",
                    )
                available_indices = [
                    i for i in compatible_indices if i not in claimed_reuse_indices
                ]
                if not available_indices:
                    raise RouteInvariantError(
                        "DUPLICATE_TRANSIT_REUSE_TARGET",
                        f"All compatible transit slots for {old_tr.transit_id} are already claimed "
                        "by another reuse decision.",
                    )
                target_idx = available_indices[0]
                claimed_reuse_indices.add(target_idx)
                candidate = rebuilt[target_idx]
                rebuilt[target_idx] = replace(
                    candidate,
                    status=old_tr.status,
                    options=old_tr.options,
                    selected_option_id=old_tr.selected_option_id,
                    overnight_kind=old_tr.overnight_kind,
                    overnight_nights=old_tr.overnight_nights,
                    estimated_minor=old_tr.estimated_minor,
                    estimated_duration_minutes=old_tr.estimated_duration_minutes,
                    included_in_main_ticket=old_tr.included_in_main_ticket,
                )

    return tuple(rebuilt)


def _apply_booking_decisions(
    bookings: tuple[BookingRecord, ...],
    affected_hard_ids: tuple[str, ...],
    affected_soft_ids: tuple[str, ...],
    decisions: StructureChangeDecisions,
    review_entries: list[NeedsReviewEntry],
    valid_leg_ids: set[str],
    valid_transit_ids: set[str],
    valid_boundary_ids: set[str],
    valid_day_trip_ids: set[str],
    valid_legs_by_id: dict[str, TripLeg] | None = None,
    reattach_day_trip_to_leg: tuple[str, str] | None = None,
    merged_leg_redirects: dict[str, str] | None = None,
) -> tuple[BookingRecord, ...]:
    affected_hard_set = set(affected_hard_ids)
    affected_soft_set = set(affected_soft_ids)
    redirects = merged_leg_redirects or {}
    legs_map = valid_legs_by_id or {}
    updated: list[BookingRecord] = []
    for bk in bookings:
        if (
            reattach_day_trip_to_leg is not None
            and bk.status == "ACTIVE"
            and bk.target_kind == "DAY_TRIP"
            and bk.target_id == reattach_day_trip_to_leg[0]
        ):
            updated.append(replace(bk, target_kind="LEG", target_id=reattach_day_trip_to_leg[1]))
            continue

        resolved_leg_id = (
            redirects.get(bk.target_id, bk.target_id) if bk.target_kind == "LEG" else bk.target_id
        )
        leg_window_ok = True
        if bk.target_kind == "LEG" and resolved_leg_id in legs_map and bk.scheduled_day is not None:
            target_leg = legs_map[resolved_leg_id]
            leg_window_ok = target_leg.start_day <= bk.scheduled_day <= target_leg.end_day
        target_still_valid = (
            (bk.target_kind == "LEG" and resolved_leg_id in valid_leg_ids and leg_window_ok)
            or (bk.target_kind == "TRANSIT" and bk.target_id in valid_transit_ids)
            or (bk.target_kind == "BOUNDARY_TRANSIT" and bk.target_id in valid_boundary_ids)
            or (bk.target_kind == "DAY_TRIP" and bk.target_id in valid_day_trip_ids)
        )

        if bk.booking_id in affected_hard_set:
            action = decisions.booking_action(bk.booking_id)
            if action is None:
                raise HardBookingProtectionError(
                    "HARD_BOOKING_DECISION_REQUIRED",
                    f"HardBooking {bk.booking_id} requires explicit disposition before applying.",
                )
            if action == "CANCEL_OPERATION":
                raise HardBookingProtectionError(
                    "OPERATION_CANCELLED_FOR_HARD_BOOKING",
                    f"Owner cancelled operation to preserve HardBooking {bk.booking_id}.",
                )
            if action == "REATTACH_IF_VALID":
                if not target_still_valid:
                    raise HardBookingProtectionError(
                        "HARD_BOOKING_REATTACH_INVALID",
                        f"HardBooking {bk.booking_id} target {bk.target_id} no longer exists.",
                    )
                if bk.target_kind == "LEG" and resolved_leg_id != bk.target_id:
                    updated.append(replace(bk, target_id=resolved_leg_id))
                else:
                    updated.append(bk)
            else:
                updated.append(replace(bk, status="NEEDS_REVIEW"))
                review_entries.append(
                    NeedsReviewEntry(
                        entry_id=f"nr-hb-{bk.booking_id}",
                        source_kind="HARD_BOOKING",
                        source_id=bk.booking_id,
                        reason="STRUCTURAL_ROUTE_CHANGE",
                        original_target_id=bk.target_id,
                    )
                )
        elif bk.booking_id in affected_soft_set:
            if (
                bk.target_kind == "LEG"
                and resolved_leg_id != bk.target_id
                and resolved_leg_id in valid_leg_ids
            ):
                updated.append(replace(bk, target_id=resolved_leg_id))
            elif not target_still_valid:
                updated.append(replace(bk, status="NEEDS_REVIEW"))
                review_entries.append(
                    NeedsReviewEntry(
                        entry_id=f"nr-bk-{bk.booking_id}",
                        source_kind="BOOKING",
                        source_id=bk.booking_id,
                        reason="STRUCTURAL_ROUTE_CHANGE",
                        original_target_id=bk.target_id,
                    )
                )
            else:
                updated.append(bk)
        else:
            updated.append(bk)
    return tuple(updated)


def apply_structure_change(
    plan: TripPlan,
    command: StructureCommand,
    preview: StructureImpactPreview,
    *,
    decisions: StructureChangeDecisions = StructureChangeDecisions(),
    now_utc: datetime,
    current_rule_set_version: str = ROUTE_RULE_SET_VERSION,
) -> TripPlan:
    """Atomic copy-on-write ApplyStructureChange (Phase 2 of Preview -> Apply contract)."""
    if preview.base_plan_revision != plan.plan_revision:
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_STALE_REVISION",
            f"Preview revision {preview.base_plan_revision} != plan revision {plan.plan_revision}.",
        )
    if preview.rule_set_version != current_rule_set_version:
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_RULE_SET_UPGRADED",
            f"Rule set changed from {preview.rule_set_version} to {current_rule_set_version}.",
        )
    if now_utc > preview.expires_at_utc:
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_TOKEN_EXPIRED",
            "Structure preview token has expired; run PreviewStructureChange again.",
        )

    fresh_preview = preview_structure_change(
        plan,
        command,
        now_utc=now_utc,
        rule_set_version=current_rule_set_version,
    )
    if (
        fresh_preview.preview_input_hash != preview.preview_input_hash
        or fresh_preview.preview_token != preview.preview_token
    ):
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_IMPACT_DRIFT",
            "Recomputed preview hash/impact no longer matches supplied preview token.",
        )

    if not fresh_preview.can_proceed_with_decisions:
        first_reason = fresh_preview.blocking_reasons[0]
        if first_reason.startswith("HARD_BOOKING_"):
            raise HardBookingProtectionError(first_reason, f"Blocked: {first_reason}")
        raise RouteInvariantError(
            first_reason,
            f"Command blocked by preview: {', '.join(fresh_preview.blocking_reasons)}",
        )

    if fresh_preview.adjacent_merge_pairs and not decisions.confirm_adjacent_city_merge:
        raise DecisionRequiredError(
            "ADJACENT_CITY_MERGE_CONFIRMATION_REQUIRED",
            "Operation leaves adjacent same-city legs; explicit merge confirmation is required.",
        )

    new_review = list(plan.needs_review)
    new_legs = plan.legs
    new_day_trips = list(plan.day_trips)
    new_items = list(plan.schedule_items)
    new_wishlist = list(plan.wishlist_place_ids)
    new_total_days = fresh_preview.resulting_total_days
    merged_leg_redirects: dict[str, str] = {}
    leg_structure_changed = False
    new_forecast_rev = (
        plan.forecast_revision + 1
        if fresh_preview.budget_forecast_revision_needed
        else plan.forecast_revision
    )

    if isinstance(command, InsertTripLegCommand):
        leg_structure_changed = True
        new_legs = (
            *plan.legs[: command.insert_index],
            command.new_leg,
            *plan.legs[command.insert_index :],
        )

    elif isinstance(command, RemoveTripLegCommand):
        leg_structure_changed = True
        rem_idx = next(i for i, leg in enumerate(plan.legs) if leg.leg_id == command.leg_id)
        remaining_list = list(plan.legs[:rem_idx] + plan.legs[rem_idx + 1 :])

        # Handle orphaned Day-Trips strictly per explicit user decision (EC-04.10).
        rebuilt_day_trips: list[DayTripDestination] = []
        promoted_from_removed: list[TripLeg] = []
        for dt in new_day_trips:
            if dt.base_leg_id != command.leg_id:
                rebuilt_day_trips.append(dt)
                continue
            dt_decision = decisions.day_trip_action(dt.day_trip_id)
            if dt_decision is None:
                raise DecisionRequiredError(
                    "DAY_TRIP_DECISION_REQUIRED",
                    f"Orphaned DayTrip {dt.day_trip_id} requires explicit disposition.",
                )
            if dt_decision.action == "REASSIGN_LEG":
                valid_remaining_ids = {leg.leg_id for leg in remaining_list}
                if (
                    dt_decision.target_leg_id is None
                    or dt_decision.target_leg_id not in valid_remaining_ids
                ):
                    raise RouteInvariantError(
                        "INVALID_DAY_TRIP_REASSIGN_TARGET",
                        "Reassignment target leg does not exist after removal.",
                    )
                rebuilt_day_trips.append(
                    replace(dt, base_leg_id=dt_decision.target_leg_id, scheduled_day=None)
                )
            elif dt_decision.action == "PROMOTE_TO_LEG":
                promo_id = dt_decision.promoted_leg_id or f"leg-from-{dt.day_trip_id}"
                promoted_from_removed.append(
                    TripLeg(
                        leg_id=promo_id,
                        city_code=dt.city_code,
                        country_code=dt.country_code,
                        timezone=dt_decision.promoted_timezone,
                        start_day=plan.legs[rem_idx].start_day,
                        end_day=plan.legs[rem_idx].start_day,
                        nights=0,
                        estimated_minor=dt.estimated_minor,
                    )
                )
            elif dt_decision.action == "MOVE_PLACES_TO_WISHLIST":
                for pid in dt.place_ids:
                    if pid not in new_wishlist:
                        new_wishlist.append(pid)
            elif dt_decision.action == "REMOVE":
                pass
        new_day_trips = rebuilt_day_trips

        if promoted_from_removed:
            remaining_list = (
                remaining_list[:rem_idx] + promoted_from_removed + remaining_list[rem_idx:]
            )

        # Merge newly adjacent same-city legs only when explicitly confirmed (EC-04.13).
        if decisions.confirm_adjacent_city_merge:
            new_legs, _, merged_leg_redirects = _compute_adjacent_merge_plan(tuple(remaining_list))
        else:
            new_legs = tuple(remaining_list)

        if merged_leg_redirects:
            new_day_trips = [
                replace(
                    dt,
                    base_leg_id=merged_leg_redirects.get(dt.base_leg_id, dt.base_leg_id),
                )
                for dt in new_day_trips
            ]

        # Move non-HardBooking items of removed leg to UNSCHEDULED (never silently delete).
        updated_items: list[ScheduleItemRecord] = []
        for item in new_items:
            if item.leg_id == command.leg_id:
                if item.fixity == "HARD_BOOKING":
                    updated_items.append(replace(item, status="NEEDS_REVIEW"))
                else:
                    updated_items.append(
                        replace(item, leg_id=None, day_index=None, status="UNSCHEDULED")
                    )
            elif item.leg_id in merged_leg_redirects:
                updated_items.append(replace(item, leg_id=merged_leg_redirects[item.leg_id]))
            else:
                updated_items.append(item)
        new_items = updated_items

    elif isinstance(command, MoveTripLegCommand):
        leg_structure_changed = True
        by_id = {leg.leg_id: leg for leg in plan.legs}
        ordered_tuple = tuple(by_id[lid] for lid in command.new_leg_order)
        if decisions.confirm_adjacent_city_merge:
            new_legs, _, merged_leg_redirects = _compute_adjacent_merge_plan(ordered_tuple)
        else:
            new_legs = ordered_tuple
        if merged_leg_redirects:
            new_day_trips = [
                replace(
                    dt,
                    base_leg_id=merged_leg_redirects.get(dt.base_leg_id, dt.base_leg_id),
                )
                for dt in new_day_trips
            ]
            new_items = [
                replace(it, leg_id=merged_leg_redirects.get(it.leg_id, it.leg_id))
                if it.leg_id is not None
                else it
                for it in new_items
            ]

    elif isinstance(command, AddDayTripCommand):
        new_day_trips.append(command.day_trip)

    elif isinstance(command, ScheduleDayTripCommand):
        new_day_trips = [
            replace(
                dt,
                scheduled_day=command.scheduled_day,
                return_minute_of_day=command.return_minute_of_day,
            )
            if dt.day_trip_id == command.day_trip_id
            else dt
            for dt in new_day_trips
        ]

    elif isinstance(command, RemoveDayTripCommand):
        target_dt = next(dt for dt in new_day_trips if dt.day_trip_id == command.day_trip_id)
        new_day_trips = [dt for dt in new_day_trips if dt.day_trip_id != command.day_trip_id]
        for pid in target_dt.place_ids:
            if pid not in new_wishlist:
                new_wishlist.append(pid)
        new_items = [
            replace(it, day_trip_id=None, day_index=None, status="UNSCHEDULED")
            if it.day_trip_id == command.day_trip_id and it.fixity != "HARD_BOOKING"
            else (
                replace(it, status="NEEDS_REVIEW") if it.day_trip_id == command.day_trip_id else it
            )
            for it in new_items
        ]

    elif isinstance(command, PromoteDayTripToTripLegCommand):
        leg_structure_changed = True
        target_dt = next(dt for dt in new_day_trips if dt.day_trip_id == command.day_trip_id)
        base_idx = next(i for i, leg in enumerate(plan.legs) if leg.leg_id == target_dt.base_leg_id)
        base_leg = plan.legs[base_idx]
        split_day = target_dt.scheduled_day or base_leg.start_day
        promoted_leg = TripLeg(
            leg_id=command.new_leg_id,
            city_code=target_dt.city_code,
            country_code=target_dt.country_code,
            timezone=command.new_leg_timezone,
            start_day=split_day,
            end_day=min(new_total_days, split_day + command.nights),
            nights=command.nights,
            estimated_minor=target_dt.estimated_minor,
        )
        ret_id = command.return_leg_id or f"{base_leg.leg_id}-return"
        if command.split_base_leg:
            first_nights = max(0, split_day - base_leg.start_day)
            second_nights = max(0, base_leg.nights - first_nights - command.nights)
            first_part = replace(base_leg, end_day=split_day, nights=first_nights)
            second_part = replace(
                base_leg,
                leg_id=ret_id,
                start_day=promoted_leg.end_day,
                end_day=max(promoted_leg.end_day, base_leg.end_day + command.added_days),
                nights=second_nights,
            )
            new_legs = (
                *plan.legs[:base_idx],
                first_part,
                promoted_leg,
                second_part,
                *plan.legs[base_idx + 1 :],
            )
        else:
            new_legs = (*plan.legs[: base_idx + 1], promoted_leg, *plan.legs[base_idx + 1 :])

        # Remove promoted DayTrip, re-anchor later sibling DayTrips on split base leg,
        # and MOVE (never duplicate) the promoted DayTrip's activities to the new TripLeg.
        reanchored_day_trips: list[DayTripDestination] = []
        for dt in new_day_trips:
            if dt.day_trip_id == command.day_trip_id:
                continue
            if (
                command.split_base_leg
                and dt.base_leg_id == base_leg.leg_id
                and dt.scheduled_day is not None
                and dt.scheduled_day > split_day
            ):
                reanchored_day_trips.append(replace(dt, base_leg_id=ret_id))
            else:
                reanchored_day_trips.append(dt)
        new_day_trips = reanchored_day_trips
        new_items = [
            replace(it, leg_id=command.new_leg_id, day_trip_id=None)
            if it.day_trip_id == command.day_trip_id
            else it
            for it in new_items
        ]

    elif isinstance(command, ApplyScheduleProposalCommand):
        prop_by_id = {p.item_id: p for p in command.proposals}
        updated_items = []
        for it in new_items:
            prop = prop_by_id.get(it.item_id)
            if prop is None:
                updated_items.append(it)
            else:
                updated_items.append(
                    replace(
                        it,
                        day_index=prop.new_day_index,
                        start_minute=prop.new_start_minute,
                        end_minute=prop.new_end_minute,
                    )
                )
        new_items = updated_items

    elif isinstance(command, FullDaySwapCommand):
        has_pinned = any(
            it.leg_id == command.leg_id
            and it.day_index in (command.day_a, command.day_b)
            and it.fixity == "PINNED"
            for it in new_items
        )
        if has_pinned and not decisions.confirm_pinned_swap:
            raise DecisionRequiredError(
                "PINNED_SWAP_CONFIRMATION_REQUIRED",
                "FullDaySwap moves PINNED items and requires explicit confirmation.",
            )
        swapped: list[ScheduleItemRecord] = []
        for it in new_items:
            if it.leg_id == command.leg_id and it.day_index in (command.day_a, command.day_b):
                if it.fixity == "HARD_BOOKING":
                    # BR-04.5 / AC-04.4: HardBookings ALWAYS remain on their original day.
                    swapped.append(it)
                else:
                    new_day = command.day_b if it.day_index == command.day_a else command.day_a
                    swapped.append(replace(it, day_index=new_day))
            else:
                swapped.append(it)
        new_items = swapped

    reattach_dt_to_leg: tuple[str, str] | None = None
    if isinstance(command, PromoteDayTripToTripLegCommand):
        reattach_dt_to_leg = (command.day_trip_id, command.new_leg_id)

    if isinstance(command, ApplyScheduleProposalCommand) and fresh_preview.red_conflict_item_ids:
        if not decisions.confirm_apply_with_red_conflicts:
            raise HardBookingProtectionError(
                "RED_CONFLICT_CONFIRMATION_REQUIRED",
                "Schedule proposal collides with a HardBooking; explicit confirmation required.",
            )
        red_set = set(fresh_preview.red_conflict_item_ids)
        new_items = [
            replace(it, status="NEEDS_REVIEW") if it.item_id in red_set else it for it in new_items
        ]
        for conflict_id in fresh_preview.red_conflict_item_ids:
            new_review.append(
                NeedsReviewEntry(
                    entry_id=f"nr-conflict-{conflict_id}",
                    source_kind="SCHEDULE_ITEM",
                    source_id=conflict_id,
                    reason="HARD_BOOKING_TIME_CONFLICT",
                    original_target_id=conflict_id,
                )
            )
    elif isinstance(command, FullDaySwapCommand) and fresh_preview.red_conflict_item_ids:
        if not decisions.confirm_apply_with_red_conflicts:
            raise HardBookingProtectionError(
                "RED_CONFLICT_CONFIRMATION_REQUIRED",
                "FullDaySwap creates a HardBooking overlap; explicit confirmation required.",
            )
        red_set = set(fresh_preview.red_conflict_item_ids)
        new_items = [
            replace(it, status="NEEDS_REVIEW") if it.item_id in red_set else it for it in new_items
        ]
        for conflict_id in fresh_preview.red_conflict_item_ids:
            new_review.append(
                NeedsReviewEntry(
                    entry_id=f"nr-swap-conflict-{conflict_id}",
                    source_kind="SCHEDULE_ITEM",
                    source_id=conflict_id,
                    reason="HARD_BOOKING_TIME_CONFLICT",
                    original_target_id=conflict_id,
                )
            )

    if leg_structure_changed:
        old_ranges = {leg.leg_id: (leg.start_day, leg.end_day) for leg in plan.legs}
        new_legs = _recalculate_leg_timeline(new_legs, new_total_days, plan.inter_leg_transits)
        new_ranges = {leg.leg_id: (leg.start_day, leg.end_day) for leg in new_legs}

        # Reconcile scheduled Day-Trips with recalculated leg windows.
        reconciled_dts: list[DayTripDestination] = []
        for dt in new_day_trips:
            if dt.scheduled_day is not None and dt.base_leg_id in new_ranges:
                n_start, n_end = new_ranges[dt.base_leg_id]
                o_start = old_ranges.get(dt.base_leg_id, (n_start, n_end))[0]
                shifted = dt.scheduled_day + (n_start - o_start)
                if n_start <= shifted <= n_end:
                    reconciled_dts.append(replace(dt, scheduled_day=shifted))
                else:
                    reconciled_dts.append(replace(dt, scheduled_day=None))
            else:
                reconciled_dts.append(dt)
        new_day_trips = reconciled_dts

        # EC-04.2: Shift FLEXIBLE/PINNED items with their leg; NEVER auto-shift HardBookings.
        reconciled_items: list[ScheduleItemRecord] = []
        for it in new_items:
            if it.leg_id is None or it.day_index is None or it.leg_id not in new_ranges:
                reconciled_items.append(it)
                continue
            n_start, n_end = new_ranges[it.leg_id]
            o_start = old_ranges.get(it.leg_id, (n_start, n_end))[0]
            if it.fixity == "HARD_BOOKING":
                if not (n_start <= it.day_index <= n_end):
                    reconciled_items.append(replace(it, status="NEEDS_REVIEW"))
                    new_review.append(
                        NeedsReviewEntry(
                            entry_id=f"nr-hb-item-{it.item_id}",
                            source_kind="SCHEDULE_ITEM",
                            source_id=it.item_id,
                            reason="HARD_BOOKING_OUTSIDE_RECALCULATED_LEG_DAYS",
                            original_target_id=it.leg_id,
                        )
                    )
                else:
                    reconciled_items.append(it)
            else:
                shifted_day = it.day_index + (n_start - o_start)
                if n_start <= shifted_day <= n_end:
                    reconciled_items.append(replace(it, day_index=shifted_day))
                else:
                    reconciled_items.append(replace(it, day_index=None, status="UNSCHEDULED"))
        new_items = reconciled_items

    new_transits = _rebuild_plan_transits(
        new_legs,
        plan.legs,
        plan.inter_leg_transits,
        decisions=decisions,
        review_entries=new_review,
    )
    new_boundaries = _build_boundary_transits(
        new_legs,
        plan.start_boundary,
        plan.end_boundary,
        existing=plan.boundary_transits,
    )
    new_bookings = _apply_booking_decisions(
        plan.bookings,
        fresh_preview.affected_hard_booking_ids,
        fresh_preview.affected_soft_booking_ids,
        decisions,
        new_review,
        valid_leg_ids={leg.leg_id for leg in new_legs},
        valid_transit_ids={t.transit_id for t in new_transits},
        valid_boundary_ids={bt.boundary_transit_id for bt in new_boundaries},
        valid_day_trip_ids={dt.day_trip_id for dt in new_day_trips},
        valid_legs_by_id={leg.leg_id: leg for leg in new_legs},
        reattach_day_trip_to_leg=reattach_dt_to_leg,
        merged_leg_redirects=merged_leg_redirects,
    )

    next_rev = plan.plan_revision + 1
    result = replace(
        plan,
        plan_revision=next_rev,
        plan_revision_id=f"{plan.plan_id}-rev-{next_rev}",
        total_days=new_total_days,
        legs=new_legs,
        inter_leg_transits=new_transits,
        boundary_transits=new_boundaries,
        day_trips=tuple(new_day_trips),
        bookings=new_bookings,
        schedule_items=tuple(new_items),
        wishlist_place_ids=tuple(new_wishlist),
        needs_review=tuple(new_review),
        forecast_revision=new_forecast_rev,
    )
    assert_plan_invariants(result)
    return result
