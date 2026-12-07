"""Pure-Python Planning/Active TripPlan entities and fail-closed invariant verifier."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from travel_partner.modules.exploration.domain.entities import (
    MAX_TRIP_DAYS,
    MAX_TRIP_LEGS,
    BookingStatus,
    BookingTargetKind,
    BoundaryKind,
    BoundaryPoint,
    BudgetBaselineStatus,
    OvernightKind,
    RouteInvariantError,
    ScheduleFixity,
    ScheduleItemStatus,
    TransitOption,
    TransitStatus,
    TripState,
    normalize_city,
)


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
    departure_day: int | None = None


def is_boundary_day_within_window(
    bt: TripBoundaryTransit,
    bt_leg: TripLeg,
    day: int,
    total_days: int,
) -> bool:
    """Validate a boundary transit day against trip movement bounds (supports AC-ST02).

    - START boundary (origin -> first leg, e.g. Day 1 outbound flight before Day 2
      destination stay): ``1 <= day <= first_leg.start_day``.
    - END boundary (last leg -> return home, including overnight return arriving on a
      later trip day): ``last_leg.end_day <= day <= total_days``.
    """
    if not (1 <= day <= total_days):
        return False
    if bt.boundary_kind == "START":
        return 1 <= day <= bt_leg.start_day
    return bt_leg.end_day <= day <= total_days


def is_boundary_booking_day_valid(
    bt: TripBoundaryTransit,
    bt_leg: TripLeg,
    scheduled_day: int,
    total_days: int,
) -> bool:
    """Validate an ACTIVE BOUNDARY_TRANSIT booking day against movement/trip bounds."""
    if not is_boundary_day_within_window(bt, bt_leg, scheduled_day, total_days):
        return False
    return bt.departure_day is None or scheduled_day == bt.departure_day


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
    day_budget_contexts: tuple[tuple[int, str], ...] = ()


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
        if leg.end_day - leg.start_day < leg.nights:
            raise RouteInvariantError(
                "TRUNCATED_LEG_STAY",
                f"Leg {leg.leg_id} ({leg.start_day}..{leg.end_day}) spans fewer days than "
                f"declared nights={leg.nights}.",
            )

    for idx in range(len(plan.legs) - 1):
        cur_leg = plan.legs[idx]
        nxt_leg = plan.legs[idx + 1]
        if normalize_city(cur_leg.city_code) == normalize_city(nxt_leg.city_code):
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
    total_allocated_nights = sum(leg.nights for leg in plan.legs) + sum(
        tr.overnight_nights for tr in plan.inter_leg_transits
    )
    if total_allocated_nights > plan.total_days - 1:
        raise RouteInvariantError(
            "INSUFFICIENT_TRIP_DURATION",
            f"Allocated nights ({total_allocated_nights}) exceed trip capacity "
            f"({plan.total_days - 1} nights across {plan.total_days} days).",
        )

    for idx, tr in enumerate(plan.inter_leg_transits):
        from_leg = plan.legs[idx]
        to_leg = plan.legs[idx + 1]
        if tr.from_leg_id != from_leg.leg_id or tr.to_leg_id != to_leg.leg_id:
            raise RouteInvariantError(
                "TRANSIT_ENDPOINTS_MISMATCH",
                f"Transit {tr.transit_id} does not connect legs[{idx}] -> legs[{idx + 1}].",
            )
        if (
            tr.overnight_nights < 0
            or (tr.overnight_kind == "NONE" and tr.overnight_nights > 0)
            or (tr.overnight_kind != "NONE" and tr.overnight_nights < 1)
        ):
            raise RouteInvariantError(
                "INVALID_OVERNIGHT_COMBINATION",
                f"Transit {tr.transit_id} has inconsistent overnight spec "
                f"({tr.overnight_kind}, {tr.overnight_nights}).",
            )
        if to_leg.start_day - from_leg.end_day < tr.overnight_nights:
            raise RouteInvariantError(
                "MISSING_OVERNIGHT_TRANSIT_GAP",
                f"Transit {tr.transit_id} requires {tr.overnight_nights} overnight night(s) "
                f"between {from_leg.leg_id} (ends day {from_leg.end_day}) and "
                f"{to_leg.leg_id} (starts day {to_leg.start_day}).",
            )
        if tr.departure_day is not None and not (
            from_leg.start_day <= tr.departure_day <= from_leg.end_day
            and tr.departure_day + tr.overnight_nights <= to_leg.start_day
        ):
            raise RouteInvariantError(
                "INVALID_TRANSIT_DEPARTURE_DAY",
                f"Transit {tr.transit_id} departure_day={tr.departure_day} "
                f"(overnight_nights={tr.overnight_nights}) breaks chronology.",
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
    if plan.start_boundary is not None and normalize_city(
        plan.start_boundary.location_code
    ) != normalize_city(plan.legs[0].city_code):
        expected_boundary_kinds.add("START")
    if plan.end_boundary is not None and normalize_city(
        plan.end_boundary.location_code
    ) != normalize_city(plan.legs[-1].city_code):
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
    for bt in plan.boundary_transits:
        if bt.leg_id not in leg_by_id:
            raise RouteInvariantError(
                "BOUNDARY_TRANSIT_UNKNOWN_LEG",
                f"Boundary transit {bt.boundary_transit_id} references unknown leg {bt.leg_id}.",
            )
        expected_bt_leg_id = (
            plan.legs[0].leg_id if bt.boundary_kind == "START" else plan.legs[-1].leg_id
        )
        if bt.leg_id != expected_bt_leg_id:
            raise RouteInvariantError(
                "BOUNDARY_TRANSIT_LEG_MISMATCH",
                f"Boundary transit {bt.boundary_transit_id} ({bt.boundary_kind}) must attach to "
                f"{expected_bt_leg_id}, got {bt.leg_id}.",
            )
        if bt.departure_day is not None and not is_boundary_day_within_window(
            bt, leg_by_id[bt.leg_id], bt.departure_day, plan.total_days
        ):
            raise RouteInvariantError(
                "INVALID_BOUNDARY_TRANSIT_DEPARTURE_DAY",
                f"Boundary transit {bt.boundary_transit_id} departure_day={bt.departure_day} "
                f"is outside its valid movement window.",
            )

    item_ids = [item.item_id for item in plan.schedule_items]
    if len(set(item_ids)) != len(item_ids):
        raise RouteInvariantError("DUPLICATE_SCHEDULE_ITEM", "Duplicate schedule item IDs.")

    transit_by_id = {t.transit_id: t for t in plan.inter_leg_transits}
    boundary_by_id = {bt.boundary_transit_id: bt for bt in plan.boundary_transits}
    day_trip_by_id = {dt.day_trip_id: dt for dt in plan.day_trips}
    for bk in plan.bookings:
        if bk.status != "ACTIVE":
            continue
        valid_target = (
            (bk.target_kind == "LEG" and bk.target_id in leg_by_id)
            or (bk.target_kind == "TRANSIT" and bk.target_id in transit_by_id)
            or (bk.target_kind == "BOUNDARY_TRANSIT" and bk.target_id in boundary_by_id)
            or (bk.target_kind == "DAY_TRIP" and bk.target_id in day_trip_by_id)
        )
        if not valid_target:
            raise RouteInvariantError(
                "DANGLING_ACTIVE_BOOKING",
                f"Active booking {bk.booking_id} misses {bk.target_kind}:{bk.target_id}.",
            )
        if bk.scheduled_day is not None:
            if bk.target_kind == "LEG":
                target_leg = leg_by_id[bk.target_id]
                if not (target_leg.start_day <= bk.scheduled_day <= target_leg.end_day):
                    raise RouteInvariantError(
                        "ACTIVE_BOOKING_OUTSIDE_LEG_DAYS",
                        f"Active booking {bk.booking_id} day {bk.scheduled_day} outside "
                        f"leg {target_leg.leg_id} ({target_leg.start_day}..{target_leg.end_day}).",
                    )
            elif bk.target_kind == "TRANSIT":
                target_tr = transit_by_id[bk.target_id]
                if target_tr.departure_day is not None and (
                    bk.scheduled_day != target_tr.departure_day
                ):
                    raise RouteInvariantError(
                        "ACTIVE_BOOKING_TRANSIT_DAY_MISMATCH",
                        f"Active booking {bk.booking_id} day {bk.scheduled_day} != "
                        f"transit {target_tr.transit_id} departure_day={target_tr.departure_day}.",
                    )
            elif bk.target_kind == "DAY_TRIP":
                target_dt = day_trip_by_id[bk.target_id]
                base_leg = leg_by_id[target_dt.base_leg_id]
                if not (base_leg.start_day <= bk.scheduled_day <= base_leg.end_day) or (
                    target_dt.scheduled_day is not None
                    and bk.scheduled_day != target_dt.scheduled_day
                ):
                    raise RouteInvariantError(
                        "ACTIVE_BOOKING_DAY_TRIP_DAY_MISMATCH",
                        f"Active booking {bk.booking_id} day {bk.scheduled_day} conflicts with "
                        f"day trip {target_dt.day_trip_id}.",
                    )
            elif bk.target_kind == "BOUNDARY_TRANSIT":
                target_bt = boundary_by_id[bk.target_id]
                bt_leg = leg_by_id[target_bt.leg_id]
                if not is_boundary_booking_day_valid(
                    target_bt, bt_leg, bk.scheduled_day, plan.total_days
                ):
                    raise RouteInvariantError(
                        "ACTIVE_BOOKING_OUTSIDE_BOUNDARY_WINDOW",
                        f"Active booking {bk.booking_id} day {bk.scheduled_day} outside "
                        f"boundary transit {target_bt.boundary_transit_id} "
                        f"({target_bt.boundary_kind}) movement window.",
                    )

    for it in plan.schedule_items:
        if it.status in ("SCHEDULED", "UNSCHEDULED"):
            if it.leg_id is not None and it.leg_id not in leg_by_id:
                raise RouteInvariantError(
                    "ORPHAN_SCHEDULE_ITEM_LEG",
                    f"Schedule item {it.item_id} ({it.status}) references unknown leg {it.leg_id}.",
                )
            if it.day_trip_id is not None and it.day_trip_id not in day_trip_by_id:
                raise RouteInvariantError(
                    "ORPHAN_SCHEDULE_ITEM_DAY_TRIP",
                    f"Schedule item {it.item_id} ({it.status}) references unknown "
                    f"day_trip {it.day_trip_id}.",
                )
        if (
            it.fixity == "HARD_BOOKING"
            and it.status == "SCHEDULED"
            and it.leg_id is not None
            and it.leg_id in leg_by_id
            and it.day_index is not None
        ):
            it_leg = leg_by_id[it.leg_id]
            if not (it_leg.start_day <= it.day_index <= it_leg.end_day):
                raise RouteInvariantError(
                    "SCHEDULED_HARD_BOOKING_ITEM_OUTSIDE_LEG_DAYS",
                    f"Scheduled HardBooking item {it.item_id} day {it.day_index} outside "
                    f"leg {it_leg.leg_id} ({it_leg.start_day}..{it_leg.end_day}).",
                )


def _allocate_unique_boundary_id(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 1
    while candidate in used:
        suffix += 1
        candidate = f"{base}-{suffix}"
    used.add(candidate)
    return candidate


def build_boundary_transits(
    legs: tuple[TripLeg, ...],
    start_boundary: BoundaryPoint | None,
    end_boundary: BoundaryPoint | None,
    existing: tuple[TripBoundaryTransit, ...] = (),
    *,
    total_days: int | None = None,
    reserved_ids: frozenset[str] = frozenset(),
) -> tuple[TripBoundaryTransit, ...]:
    existing_by_kind = {bt.boundary_kind: bt for bt in existing}
    used_ids: set[str] = {bt.boundary_transit_id for bt in existing} | set(reserved_ids)
    result: list[TripBoundaryTransit] = []
    if start_boundary is not None and normalize_city(
        start_boundary.location_code
    ) != normalize_city(legs[0].city_code):
        prev = existing_by_kind.get("START")
        if (
            prev is not None
            and normalize_city(prev.from_location_code)
            == normalize_city(start_boundary.location_code)
            and normalize_city(prev.to_location_code) == normalize_city(legs[0].city_code)
            and prev.leg_id == legs[0].leg_id
        ):
            if prev.departure_day is not None and prev.departure_day > legs[0].start_day:
                result.append(replace(prev, departure_day=legs[0].start_day))
            else:
                result.append(prev)
        else:
            bt_id = _allocate_unique_boundary_id(f"bt-start-{legs[0].leg_id}", used_ids)
            result.append(
                TripBoundaryTransit(
                    boundary_transit_id=bt_id,
                    boundary_kind="START",
                    from_location_code=start_boundary.location_code,
                    to_location_code=legs[0].city_code,
                    leg_id=legs[0].leg_id,
                    status="UNSPECIFIED",
                )
            )
    if end_boundary is not None and normalize_city(end_boundary.location_code) != normalize_city(
        legs[-1].city_code
    ):
        prev = existing_by_kind.get("END")
        if (
            prev is not None
            and normalize_city(prev.from_location_code) == normalize_city(legs[-1].city_code)
            and normalize_city(prev.to_location_code) == normalize_city(end_boundary.location_code)
            and prev.leg_id == legs[-1].leg_id
        ):
            max_day = total_days if total_days is not None else legs[-1].end_day
            if prev.departure_day is not None and not (
                legs[-1].end_day <= prev.departure_day <= max_day
            ):
                clamped = max(legs[-1].end_day, min(prev.departure_day, max_day))
                result.append(replace(prev, departure_day=clamped))
            else:
                result.append(prev)
        else:
            bt_id = _allocate_unique_boundary_id(f"bt-end-{legs[-1].leg_id}", used_ids)
            result.append(
                TripBoundaryTransit(
                    boundary_transit_id=bt_id,
                    boundary_kind="END",
                    from_location_code=legs[-1].city_code,
                    to_location_code=end_boundary.location_code,
                    leg_id=legs[-1].leg_id,
                    status="UNSPECIFIED",
                )
            )
    return tuple(result)
