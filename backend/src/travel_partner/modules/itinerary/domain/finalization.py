"""Pure-Python Exploring <-> Planning finalization and return-to-exploring transitions.

Preserves all existing TripPlan data (`schedule_items`, `bookings`, `wishlist_place_ids`,
prior `needs_review` entries, and immutable `InitialTargetBaseline`) during re-finalization
(`BR-ST04`), and restores unchanged known-route plans (`UNSET` baseline) before enforcing
the standard estimate completeness gate (`AC-ST10`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from travel_partner.modules.exploration.domain.entities import (
    BoundaryPoint,
    BudgetBaselineStatus,
    CandidateDayTrip,
    CandidateMainStop,
    CandidateRoute,
    CandidateTransit,
    DecisionRequiredError,
    HardBookingAction,
    HardBookingProtectionError,
    IncompleteCandidateRouteError,
    RouteInvariantError,
    normalize_city,
    normalize_country,
    validate_candidate_route,
)
from travel_partner.modules.itinerary.domain.entities import (
    BookingRecord,
    DayTripDestination,
    InterLegTransit,
    NeedsReviewEntry,
    ScheduleItemRecord,
    TripBoundaryTransit,
    TripLeg,
    TripPlan,
    assert_plan_invariants,
    build_boundary_transits,
    is_boundary_booking_day_valid,
)


@dataclass(frozen=True)
class RefinalizeDecisions:
    """Explicit Owner dispositions when re-finalizing a structurally changed route (`BR-ST04`)."""

    hard_booking_actions: tuple[tuple[str, HardBookingAction], ...] = ()

    def booking_action(self, target_id: str) -> HardBookingAction | None:
        return dict(self.hard_booking_actions).get(target_id)


@dataclass(frozen=True)
class RefinalizeImpactPreview:
    """Pure Phase-1 impact summary when re-finalizing a `CandidateRoute` onto an existing plan."""

    is_exact_restore: bool
    displaced_hard_booking_ids: tuple[str, ...]
    displaced_soft_booking_ids: tuple[str, ...]
    displaced_hard_schedule_item_ids: tuple[str, ...]
    unscheduled_item_ids: tuple[str, ...]
    displaced_transit_ids: tuple[str, ...]
    displaced_day_trip_ids: tuple[str, ...]
    forecast_revision_needed: bool


def _derive_leg_day_ranges(route: CandidateRoute) -> dict[str, tuple[int, int]]:
    """Derive strictly monotonic non-truncated (start_day, end_day) from nights & overnight gaps."""
    overnight_by_pair = {(t.from_stop_id, t.to_stop_id): t.overnight_nights for t in route.transits}
    ranges: dict[str, tuple[int, int]] = {}
    cursor = 1
    for idx, stop in enumerate(route.main_stops):
        if stop.nights < 0:
            raise RouteInvariantError(
                "NEGATIVE_STOP_NIGHTS",
                f"Main stop {stop.stop_id} has negative nights={stop.nights}.",
            )
        start_day = cursor
        end_day = start_day + stop.nights
        if start_day > route.total_days or end_day > route.total_days:
            raise RouteInvariantError(
                "INSUFFICIENT_TRIP_DURATION",
                f"Main stop {stop.stop_id} ({start_day}..{end_day}) exceeds "
                f"total_days={route.total_days}.",
            )
        ranges[stop.stop_id] = (start_day, end_day)
        cursor = end_day
        if idx < len(route.main_stops) - 1:
            overnight = overnight_by_pair.get((stop.stop_id, route.main_stops[idx + 1].stop_id), 0)
            cursor += max(0, overnight)
            if cursor > route.total_days:
                raise RouteInvariantError(
                    "INSUFFICIENT_TRIP_DURATION",
                    f"Overnight transit after {stop.stop_id} exceeds "
                    f"total_days={route.total_days}.",
                )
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
                normalize_city(route.start_boundary.location_code),
                normalize_country(route.start_boundary.country_code),
                route.start_boundary.timezone,
            )
            if route.start_boundary is not None
            else None
        ),
        "end_boundary": (
            (
                normalize_city(route.end_boundary.location_code),
                normalize_country(route.end_boundary.country_code),
                route.end_boundary.timezone,
            )
            if route.end_boundary is not None
            else None
        ),
        "main_stops": tuple(
            (
                s.stop_id,
                normalize_city(s.city_code),
                normalize_country(s.country_code),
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
                    normalize_city(dt.city_code),
                    normalize_country(dt.country_code),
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


def _allocate_unique_id(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 1
    while candidate in used:
        suffix += 1
        candidate = f"{base}-{suffix}"
    used.add(candidate)
    return candidate


def _same_destination(
    city_a: str,
    country_a: str,
    city_b: str,
    country_b: str,
) -> bool:
    return normalize_city(city_a) == normalize_city(city_b) and normalize_country(
        country_a
    ) == normalize_country(country_b)


def _same_boundary_point(
    old_point: BoundaryPoint | None,
    new_point: BoundaryPoint | None,
) -> bool:
    if old_point is None or new_point is None:
        return old_point is None and new_point is None
    return _same_destination(
        old_point.location_code,
        old_point.country_code,
        new_point.location_code,
        new_point.country_code,
    )


def _build_reconciled_plan_topology(
    route: CandidateRoute,
    existing_plan: TripPlan | None,
) -> tuple[
    tuple[TripLeg, ...],
    tuple[InterLegTransit, ...],
    tuple[TripBoundaryTransit, ...],
    tuple[DayTripDestination, ...],
]:
    """Build legs, transits, boundaries, and day-trips while preserving IDs only on semantic match.

    Existing IDs are reserved upfront so an unmatched or destination-changed entity never collides
    with a retired leg, transit, day-trip, or boundary-transit ID.
    """
    ranges = _derive_leg_day_ranges(route)
    used_leg_ids: set[str] = (
        {old_leg.leg_id for old_leg in existing_plan.legs}
        | {bk.target_id for bk in existing_plan.bookings if bk.target_kind == "LEG"}
        | {it.leg_id for it in existing_plan.schedule_items if it.leg_id is not None}
        if existing_plan is not None
        else set()
    )
    claimed_old_legs: set[str] = set()
    stop_to_leg_id: dict[str, str] = {}

    if existing_plan is not None:
        for s in route.main_stops:
            matched_leg: TripLeg | None = None
            for old_leg in existing_plan.legs:
                if old_leg.leg_id in claimed_old_legs:
                    continue
                if not _same_destination(
                    old_leg.city_code, old_leg.country_code, s.city_code, s.country_code
                ):
                    continue
                if s.stop_id in {old_leg.source_stop_id, old_leg.leg_id} or (
                    f"leg-{s.stop_id}" == old_leg.leg_id
                ):
                    matched_leg = old_leg
                    break
            if matched_leg is not None:
                claimed_old_legs.add(matched_leg.leg_id)
                used_leg_ids.add(matched_leg.leg_id)
                stop_to_leg_id[s.stop_id] = matched_leg.leg_id
            else:
                stop_to_leg_id[s.stop_id] = _allocate_unique_id(f"leg-{s.stop_id}", used_leg_ids)
    else:
        for s in route.main_stops:
            stop_to_leg_id[s.stop_id] = _allocate_unique_id(f"leg-{s.stop_id}", used_leg_ids)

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
    leg_by_id = {leg.leg_id: leg for leg in legs}
    old_leg_by_id: dict[str, TripLeg] = (
        {old_leg.leg_id: old_leg for old_leg in existing_plan.legs}
        if existing_plan is not None
        else {}
    )

    old_transit_by_pair: dict[tuple[str, str], InterLegTransit] = (
        {(t.from_leg_id, t.to_leg_id): t for t in existing_plan.inter_leg_transits}
        if existing_plan is not None
        else {}
    )
    used_transit_ids: set[str] = (
        {t.transit_id for t in existing_plan.inter_leg_transits}
        | {bk.target_id for bk in existing_plan.bookings if bk.target_kind == "TRANSIT"}
        if existing_plan is not None
        else set()
    )
    claimed_old_transits: set[str] = set()
    transits_list: list[InterLegTransit] = []
    for t in route.transits:
        from_leg_id = stop_to_leg_id[t.from_stop_id]
        to_leg_id = stop_to_leg_id[t.to_stop_id]
        old_tr = old_transit_by_pair.get((from_leg_id, to_leg_id))
        old_from_leg = old_leg_by_id.get(from_leg_id)
        old_to_leg = old_leg_by_id.get(to_leg_id)
        new_from_leg = leg_by_id[from_leg_id]
        new_to_leg = leg_by_id[to_leg_id]
        if (
            old_tr is not None
            and old_tr.transit_id not in claimed_old_transits
            and old_from_leg is not None
            and old_to_leg is not None
            and _same_destination(
                old_from_leg.city_code,
                old_from_leg.country_code,
                new_from_leg.city_code,
                new_from_leg.country_code,
            )
            and _same_destination(
                old_to_leg.city_code,
                old_to_leg.country_code,
                new_to_leg.city_code,
                new_to_leg.country_code,
            )
        ):
            tid = old_tr.transit_id
            claimed_old_transits.add(tid)
            used_transit_ids.add(tid)
            dep_min = old_tr.departure_minute_of_day
        else:
            tid = _allocate_unique_id(f"ilt-{t.transit_id}", used_transit_ids)
            dep_min = None
        transits_list.append(
            InterLegTransit(
                transit_id=tid,
                from_leg_id=from_leg_id,
                to_leg_id=to_leg_id,
                status=t.status,
                options=t.options,
                selected_option_id=t.selected_option_id,
                overnight_kind=t.overnight_kind,
                overnight_nights=t.overnight_nights,
                departure_day=ranges[t.from_stop_id][1],
                departure_minute_of_day=dep_min,
                estimated_minor=t.estimated_minor,
                estimated_duration_minutes=t.estimated_duration_minutes,
                included_in_main_ticket=t.included_in_main_ticket,
            )
        )
    transits = tuple(transits_list)

    used_dt_ids: set[str] = (
        {old_dt.day_trip_id for old_dt in existing_plan.day_trips}
        | {bk.target_id for bk in existing_plan.bookings if bk.target_kind == "DAY_TRIP"}
        | {it.day_trip_id for it in existing_plan.schedule_items if it.day_trip_id is not None}
        if existing_plan is not None
        else set()
    )
    claimed_old_dts: set[str] = set()
    day_trips_list: list[DayTripDestination] = []
    for dt in route.day_trips:
        base_leg_id = stop_to_leg_id[dt.base_stop_id]
        base_leg = leg_by_id[base_leg_id]
        matched_dt: DayTripDestination | None = None
        if existing_plan is not None:
            semantic_candidates = [
                old_dt
                for old_dt in existing_plan.day_trips
                if old_dt.day_trip_id not in claimed_old_dts
                and old_dt.base_leg_id == base_leg_id
                and _same_destination(
                    old_dt.city_code, old_dt.country_code, dt.city_code, dt.country_code
                )
            ]
            for old_dt in semantic_candidates:
                if (
                    dt.day_trip_id in {old_dt.day_trip_id, f"from-{old_dt.day_trip_id}"}
                    or f"dt-{dt.day_trip_id}" == old_dt.day_trip_id
                ):
                    matched_dt = old_dt
                    break
            if matched_dt is None and semantic_candidates:
                matched_dt = semantic_candidates[0]
        if matched_dt is not None:
            claimed_old_dts.add(matched_dt.day_trip_id)
            used_dt_ids.add(matched_dt.day_trip_id)
            preserved_day = (
                matched_dt.scheduled_day
                if matched_dt.scheduled_day is not None
                and base_leg.start_day <= matched_dt.scheduled_day <= base_leg.end_day
                else None
            )
            day_trips_list.append(
                DayTripDestination(
                    day_trip_id=matched_dt.day_trip_id,
                    base_leg_id=base_leg_id,
                    city_code=dt.city_code,
                    country_code=dt.country_code,
                    scheduled_day=preserved_day,
                    return_minute_of_day=(
                        matched_dt.return_minute_of_day if preserved_day is not None else None
                    ),
                    place_ids=matched_dt.place_ids,
                    estimated_minor=dt.estimated_minor,
                    notes=dt.notes,
                )
            )
        else:
            dt_id = _allocate_unique_id(f"dt-{dt.day_trip_id}", used_dt_ids)
            day_trips_list.append(
                DayTripDestination(
                    day_trip_id=dt_id,
                    base_leg_id=base_leg_id,
                    city_code=dt.city_code,
                    country_code=dt.country_code,
                    estimated_minor=dt.estimated_minor,
                    notes=dt.notes,
                )
            )
    day_trips = tuple(day_trips_list)

    reserved_bt_ids: frozenset[str] = (
        frozenset(
            {bt.boundary_transit_id for bt in existing_plan.boundary_transits}
            | {
                bk.target_id
                for bk in existing_plan.bookings
                if bk.target_kind == "BOUNDARY_TRANSIT"
            }
        )
        if existing_plan is not None
        else frozenset()
    )
    reusable_existing_boundaries: tuple[TripBoundaryTransit, ...] = ()
    if existing_plan is not None:
        reusable_list: list[TripBoundaryTransit] = []
        for old_bt in existing_plan.boundary_transits:
            if old_bt.boundary_kind == "START" and not _same_boundary_point(
                existing_plan.start_boundary, route.start_boundary
            ):
                continue
            if old_bt.boundary_kind == "END" and not _same_boundary_point(
                existing_plan.end_boundary, route.end_boundary
            ):
                continue
            reusable_list.append(old_bt)
        reusable_existing_boundaries = tuple(reusable_list)

    boundary_transits = build_boundary_transits(
        legs,
        route.start_boundary,
        route.end_boundary,
        existing=reusable_existing_boundaries,
        total_days=route.total_days,
        reserved_ids=reserved_bt_ids,
    )
    return legs, transits, boundary_transits, day_trips


def _is_booking_valid_on_topology(
    bk: BookingRecord,
    *,
    existing_plan: TripPlan,
    leg_by_id: dict[str, TripLeg],
    transit_by_id: dict[str, InterLegTransit],
    boundary_by_id: dict[str, TripBoundaryTransit],
    day_trip_by_id: dict[str, DayTripDestination],
    old_leg_by_id: dict[str, TripLeg],
    old_transit_by_id: dict[str, InterLegTransit],
    old_boundary_by_id: dict[str, TripBoundaryTransit],
    old_day_trip_by_id: dict[str, DayTripDestination],
    new_start_boundary: BoundaryPoint | None,
    new_end_boundary: BoundaryPoint | None,
    total_days: int,
) -> bool:
    if bk.target_kind == "LEG":
        leg = leg_by_id.get(bk.target_id)
        if leg is None:
            return False
        old_leg = old_leg_by_id.get(bk.target_id)
        if old_leg is not None and not _same_destination(
            old_leg.city_code, old_leg.country_code, leg.city_code, leg.country_code
        ):
            return False
        return bk.scheduled_day is None or (leg.start_day <= bk.scheduled_day <= leg.end_day)
    if bk.target_kind == "TRANSIT":
        tr = transit_by_id.get(bk.target_id)
        if tr is None:
            return False
        old_tr = old_transit_by_id.get(bk.target_id)
        if old_tr is not None:
            if old_tr.from_leg_id != tr.from_leg_id or old_tr.to_leg_id != tr.to_leg_id:
                return False
            old_from = old_leg_by_id.get(old_tr.from_leg_id)
            old_to = old_leg_by_id.get(old_tr.to_leg_id)
            new_from = leg_by_id.get(tr.from_leg_id)
            new_to = leg_by_id.get(tr.to_leg_id)
            if (
                old_from is None
                or old_to is None
                or new_from is None
                or new_to is None
                or not _same_destination(
                    old_from.city_code,
                    old_from.country_code,
                    new_from.city_code,
                    new_from.country_code,
                )
                or not _same_destination(
                    old_to.city_code, old_to.country_code, new_to.city_code, new_to.country_code
                )
            ):
                return False
        return (
            bk.scheduled_day is None
            or tr.departure_day is None
            or bk.scheduled_day == tr.departure_day
        )
    if bk.target_kind == "DAY_TRIP":
        dt = day_trip_by_id.get(bk.target_id)
        if dt is None:
            return False
        base_leg = leg_by_id.get(dt.base_leg_id)
        if base_leg is None:
            return False
        old_dt = old_day_trip_by_id.get(bk.target_id)
        if old_dt is not None:
            if old_dt.base_leg_id != dt.base_leg_id or not _same_destination(
                old_dt.city_code, old_dt.country_code, dt.city_code, dt.country_code
            ):
                return False
            old_base = old_leg_by_id.get(old_dt.base_leg_id)
            if old_base is not None and not _same_destination(
                old_base.city_code,
                old_base.country_code,
                base_leg.city_code,
                base_leg.country_code,
            ):
                return False
        if bk.scheduled_day is None:
            return True
        return (base_leg.start_day <= bk.scheduled_day <= base_leg.end_day) and (
            dt.scheduled_day is None or bk.scheduled_day == dt.scheduled_day
        )
    bt = boundary_by_id.get(bk.target_id)
    if bt is None:
        return False
    bt_leg = leg_by_id.get(bt.leg_id)
    if bt_leg is None:
        return False
    old_bt = old_boundary_by_id.get(bk.target_id)
    if old_bt is not None:
        if (
            old_bt.boundary_kind != bt.boundary_kind
            or old_bt.leg_id != bt.leg_id
            or normalize_city(old_bt.from_location_code) != normalize_city(bt.from_location_code)
            or normalize_city(old_bt.to_location_code) != normalize_city(bt.to_location_code)
        ):
            return False
        old_bt_leg = old_leg_by_id.get(old_bt.leg_id)
        if old_bt_leg is not None and not _same_destination(
            old_bt_leg.city_code, old_bt_leg.country_code, bt_leg.city_code, bt_leg.country_code
        ):
            return False
        if bt.boundary_kind == "START" and not _same_boundary_point(
            existing_plan.start_boundary, new_start_boundary
        ):
            return False
        if bt.boundary_kind == "END" and not _same_boundary_point(
            existing_plan.end_boundary, new_end_boundary
        ):
            return False
    return bk.scheduled_day is None or is_boundary_booking_day_valid(
        bt, bt_leg, bk.scheduled_day, total_days
    )


def _reconcile_existing_plan_details(
    existing_plan: TripPlan,
    *,
    legs: tuple[TripLeg, ...],
    transits: tuple[InterLegTransit, ...],
    boundary_transits: tuple[TripBoundaryTransit, ...],
    day_trips: tuple[DayTripDestination, ...],
    new_start_boundary: BoundaryPoint | None,
    new_end_boundary: BoundaryPoint | None,
    total_days: int,
    decisions: RefinalizeDecisions,
    enforce_decisions: bool,
) -> tuple[
    tuple[BookingRecord, ...],
    tuple[ScheduleItemRecord, ...],
    tuple[str, ...],
    tuple[NeedsReviewEntry, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    """Reconcile bookings, schedule items, wishlist, and Needs Review with zero silent loss."""
    leg_by_id = {leg.leg_id: leg for leg in legs}
    transit_by_id = {t.transit_id: t for t in transits}
    boundary_by_id = {bt.boundary_transit_id: bt for bt in boundary_transits}
    day_trip_by_id = {dt.day_trip_id: dt for dt in day_trips}
    old_leg_by_id = {leg.leg_id: leg for leg in existing_plan.legs}
    old_transit_by_id = {t.transit_id: t for t in existing_plan.inter_leg_transits}
    old_boundary_by_id = {bt.boundary_transit_id: bt for bt in existing_plan.boundary_transits}
    old_day_trip_by_id = {dt.day_trip_id: dt for dt in existing_plan.day_trips}

    carried_review: list[NeedsReviewEntry] = list(existing_plan.needs_review)
    existing_review_ids = {entry.entry_id for entry in carried_review}

    def _append_review(entry: NeedsReviewEntry) -> None:
        if entry.entry_id not in existing_review_ids:
            existing_review_ids.add(entry.entry_id)
            carried_review.append(entry)

    carried_wishlist: list[str] = list(existing_plan.wishlist_place_ids)
    wishlist_seen = set(carried_wishlist)

    def _append_wishlist(place_id: str | None) -> None:
        if place_id is not None and place_id not in wishlist_seen:
            wishlist_seen.add(place_id)
            carried_wishlist.append(place_id)

    carried_bookings: list[BookingRecord] = []
    displaced_hard_bookings: list[str] = []
    displaced_hard_booking_ids: set[str] = set()
    displaced_soft_bookings: list[str] = []
    displaced_booking_ids: set[str] = set()

    for bk in existing_plan.bookings:
        if bk.status == "NEEDS_REVIEW":
            carried_bookings.append(bk)
            continue
        if _is_booking_valid_on_topology(
            bk,
            existing_plan=existing_plan,
            leg_by_id=leg_by_id,
            transit_by_id=transit_by_id,
            boundary_by_id=boundary_by_id,
            day_trip_by_id=day_trip_by_id,
            old_leg_by_id=old_leg_by_id,
            old_transit_by_id=old_transit_by_id,
            old_boundary_by_id=old_boundary_by_id,
            old_day_trip_by_id=old_day_trip_by_id,
            new_start_boundary=new_start_boundary,
            new_end_boundary=new_end_boundary,
            total_days=total_days,
        ):
            carried_bookings.append(bk)
            continue

        displaced_booking_ids.add(bk.booking_id)
        if bk.is_hard_booking:
            displaced_hard_bookings.append(bk.booking_id)
            displaced_hard_booking_ids.add(bk.booking_id)
            if enforce_decisions:
                action = decisions.booking_action(bk.booking_id)
                if action is None:
                    raise DecisionRequiredError(
                        "HARD_BOOKING_DECISION_REQUIRED",
                        f"HardBooking {bk.booking_id} requires an explicit disposition.",
                    )
                if action == "CANCEL_OPERATION":
                    raise HardBookingProtectionError(
                        "OPERATION_CANCELLED_BY_HARD_BOOKING_DECISION",
                        f"Re-finalization cancelled by HardBooking {bk.booking_id} decision.",
                    )
                if action == "REATTACH_IF_VALID":
                    raise HardBookingProtectionError(
                        "HARD_BOOKING_REATTACH_INVALID",
                        f"HardBooking {bk.booking_id} target {bk.target_id} is no longer valid "
                        "on the updated candidate route.",
                    )
        else:
            displaced_soft_bookings.append(bk.booking_id)

        carried_bookings.append(replace(bk, status="NEEDS_REVIEW"))
        _append_review(
            NeedsReviewEntry(
                entry_id=f"nr-refinalize-{bk.booking_id}",
                source_kind="HARD_BOOKING" if bk.is_hard_booking else "BOOKING",
                source_id=bk.booking_id,
                reason="REPLACED_BY_NEW_CANDIDATE_ROUTE",
                original_target_id=bk.target_id,
            )
        )

    carried_items: list[ScheduleItemRecord] = []
    displaced_hard_items: list[str] = []
    unscheduled_items: list[str] = []

    for it in existing_plan.schedule_items:
        if it.status == "NEEDS_REVIEW":
            carried_items.append(it)
            continue
        if it.status == "UNSCHEDULED":
            new_leg_id = it.leg_id if it.leg_id in leg_by_id else None
            new_dt_id = it.day_trip_id if it.day_trip_id in day_trip_by_id else None
            if (it.leg_id is not None and new_leg_id is None) or (
                it.day_trip_id is not None and new_dt_id is None
            ):
                _append_wishlist(it.place_id)
            carried_items.append(replace(it, leg_id=new_leg_id, day_trip_id=new_dt_id))
            continue

        # status == "SCHEDULED"
        leg_ok = it.leg_id is None or it.leg_id in leg_by_id
        if leg_ok and it.leg_id is not None:
            old_it_leg = old_leg_by_id.get(it.leg_id)
            new_it_leg = leg_by_id[it.leg_id]
            if old_it_leg is not None and not _same_destination(
                old_it_leg.city_code,
                old_it_leg.country_code,
                new_it_leg.city_code,
                new_it_leg.country_code,
            ):
                leg_ok = False
        dt_ok = it.day_trip_id is None or it.day_trip_id in day_trip_by_id
        if dt_ok and it.day_trip_id is not None:
            old_it_dt = old_day_trip_by_id.get(it.day_trip_id)
            new_it_dt = day_trip_by_id[it.day_trip_id]
            if old_it_dt is not None and (
                old_it_dt.base_leg_id != new_it_dt.base_leg_id
                or not _same_destination(
                    old_it_dt.city_code,
                    old_it_dt.country_code,
                    new_it_dt.city_code,
                    new_it_dt.country_code,
                )
            ):
                dt_ok = False
        day_ok = True
        if leg_ok and it.leg_id is not None and it.day_index is not None:
            target_leg = leg_by_id[it.leg_id]
            day_ok = target_leg.start_day <= it.day_index <= target_leg.end_day
        if day_ok and dt_ok and it.day_trip_id is not None and it.day_index is not None:
            target_dt = day_trip_by_id[it.day_trip_id]
            dt_base_leg = leg_by_id.get(target_dt.base_leg_id)
            if (
                dt_base_leg is None
                or not (dt_base_leg.start_day <= it.day_index <= dt_base_leg.end_day)
                or (target_dt.scheduled_day is not None and it.day_index != target_dt.scheduled_day)
            ):
                day_ok = False
        linked_booking_ok = it.booking_id is None or it.booking_id not in displaced_booking_ids

        if leg_ok and dt_ok and day_ok and linked_booking_ok:
            carried_items.append(it)
            continue

        if it.fixity == "HARD_BOOKING":
            displaced_hard_items.append(it.item_id)
            if enforce_decisions:
                linked_already_handled = (
                    it.booking_id is not None and it.booking_id in displaced_hard_booking_ids
                )
                action = decisions.booking_action(it.item_id) or (
                    decisions.booking_action(it.booking_id) if it.booking_id is not None else None
                )
                if action == "CANCEL_OPERATION":
                    raise HardBookingProtectionError(
                        "OPERATION_CANCELLED_BY_HARD_BOOKING_DECISION",
                        f"Re-finalization cancelled by HardBooking item {it.item_id} decision.",
                    )
                if action == "REATTACH_IF_VALID":
                    raise HardBookingProtectionError(
                        "HARD_BOOKING_REATTACH_INVALID",
                        f"HardBooking schedule item {it.item_id} is no longer valid on the "
                        "updated candidate route.",
                    )
                if action is None and not linked_already_handled:
                    raise DecisionRequiredError(
                        "HARD_BOOKING_DECISION_REQUIRED",
                        f"HardBooking schedule item {it.item_id} requires an explicit disposition.",
                    )
            carried_items.append(replace(it, status="NEEDS_REVIEW"))
            _append_review(
                NeedsReviewEntry(
                    entry_id=f"nr-refinalize-item-{it.item_id}",
                    source_kind="SCHEDULE_ITEM",
                    source_id=it.item_id,
                    reason="REPLACED_BY_NEW_CANDIDATE_ROUTE",
                    original_target_id=it.leg_id or it.day_trip_id or "plan",
                )
            )
        else:
            unscheduled_items.append(it.item_id)
            new_leg_id = it.leg_id if leg_ok and it.leg_id in leg_by_id else None
            new_dt_id = it.day_trip_id if dt_ok and it.day_trip_id in day_trip_by_id else None
            carried_items.append(
                replace(
                    it,
                    status="UNSCHEDULED",
                    day_index=None,
                    leg_id=new_leg_id,
                    day_trip_id=new_dt_id,
                )
            )
            if not leg_ok or not dt_ok:
                _append_wishlist(it.place_id)
                _append_review(
                    NeedsReviewEntry(
                        entry_id=f"nr-refinalize-item-{it.item_id}",
                        source_kind="SCHEDULE_ITEM",
                        source_id=it.item_id,
                        reason="REPLACED_BY_NEW_CANDIDATE_ROUTE",
                        original_target_id=it.leg_id or it.day_trip_id or "plan",
                    )
                )

    displaced_transits: list[str] = []
    for old_tr in existing_plan.inter_leg_transits:
        if old_tr.transit_id not in transit_by_id and old_tr.has_user_data:
            displaced_transits.append(old_tr.transit_id)
            _append_review(
                NeedsReviewEntry(
                    entry_id=f"nr-refinalize-transit-{old_tr.transit_id}",
                    source_kind="TRANSIT",
                    source_id=old_tr.transit_id,
                    reason="REPLACED_BY_NEW_CANDIDATE_ROUTE",
                    original_target_id=f"{old_tr.from_leg_id}->{old_tr.to_leg_id}",
                )
            )

    displaced_day_trips: list[str] = []
    for old_dt in existing_plan.day_trips:
        if old_dt.day_trip_id not in day_trip_by_id:
            displaced_day_trips.append(old_dt.day_trip_id)
            for pid in old_dt.place_ids:
                _append_wishlist(pid)
            _append_review(
                NeedsReviewEntry(
                    entry_id=f"nr-refinalize-dt-{old_dt.day_trip_id}",
                    source_kind="DAY_TRIP",
                    source_id=old_dt.day_trip_id,
                    reason="REPLACED_BY_NEW_CANDIDATE_ROUTE",
                    original_target_id=old_dt.base_leg_id,
                )
            )

    return (
        tuple(carried_bookings),
        tuple(carried_items),
        tuple(carried_wishlist),
        tuple(carried_review),
        tuple(sorted(displaced_hard_bookings)),
        tuple(sorted(displaced_soft_bookings)),
        tuple(sorted(displaced_hard_items)),
        tuple(sorted(unscheduled_items)),
        tuple(sorted(displaced_transits)),
        tuple(sorted(displaced_day_trips)),
    )


def preview_refinalize_candidate_route(
    route: CandidateRoute,
    existing_plan: TripPlan,
) -> RefinalizeImpactPreview:
    """Pure Phase-1 impact preview before re-finalizing a CandidateRoute onto an existing plan."""
    validation = validate_candidate_route(route)
    if not validation.is_structurally_valid:
        raise RouteInvariantError(
            validation.structural_errors[0],
            f"Candidate route violates invariants: {', '.join(validation.structural_errors)}",
        )
    if (
        route.source_plan_revision_id == existing_plan.plan_revision_id
        and _route_matches_existing_plan_exactly(route, existing_plan)
    ):
        return RefinalizeImpactPreview(
            is_exact_restore=True,
            displaced_hard_booking_ids=(),
            displaced_soft_booking_ids=(),
            displaced_hard_schedule_item_ids=(),
            unscheduled_item_ids=(),
            displaced_transit_ids=(),
            displaced_day_trip_ids=(),
            forecast_revision_needed=False,
        )
    if not validation.is_complete_for_standard_finalize:
        raise IncompleteCandidateRouteError(validation.completeness_issues)

    legs, transits, boundary_transits, day_trips = _build_reconciled_plan_topology(
        route, existing_plan
    )
    (
        _,
        _,
        _,
        _,
        displaced_hard_bks,
        displaced_soft_bks,
        displaced_hard_items,
        unscheduled_items,
        displaced_transits,
        displaced_dts,
    ) = _reconcile_existing_plan_details(
        existing_plan,
        legs=legs,
        transits=transits,
        boundary_transits=boundary_transits,
        day_trips=day_trips,
        new_start_boundary=route.start_boundary,
        new_end_boundary=route.end_boundary,
        total_days=route.total_days,
        decisions=RefinalizeDecisions(),
        enforce_decisions=False,
    )
    return RefinalizeImpactPreview(
        is_exact_restore=False,
        displaced_hard_booking_ids=displaced_hard_bks,
        displaced_soft_booking_ids=displaced_soft_bks,
        displaced_hard_schedule_item_ids=displaced_hard_items,
        unscheduled_item_ids=unscheduled_items,
        displaced_transit_ids=displaced_transits,
        displaced_day_trip_ids=displaced_dts,
        forecast_revision_needed=True,
    )


def finalize_candidate_route(
    route: CandidateRoute,
    *,
    plan_id: str = "plan-1",
    existing_plan: TripPlan | None = None,
    decisions: RefinalizeDecisions = RefinalizeDecisions(),
) -> TripPlan:
    """Finalize a CandidateRoute into Planning TripLegs, InterLegTransits & DayTrips.

    - Restores an unchanged mirrored `existing_plan` (including `EC-01.1` known-route plans
      with `UNSET` baseline and missing estimates) BEFORE enforcing the standard completeness
      gate (`AC-ST10`).
    - When re-finalizing a changed route onto `existing_plan`, preserves `schedule_items`,
      `bookings`, `wishlist_place_ids`, prior `needs_review` entries, and immutable
      `InitialTargetBaseline`, parking only displaced items in `Needs Review` (`BR-ST04`).
    """
    validation = validate_candidate_route(route)
    if not validation.is_structurally_valid:
        raise RouteInvariantError(
            validation.structural_errors[0],
            f"Candidate route violates invariants: {', '.join(validation.structural_errors)}",
        )

    # BR-ST04 / AC-ST10: Restore unchanged existing plan (including UNSET known-route plans)
    # BEFORE enforcing standard completeness for a new or modified finalization.
    if (
        existing_plan is not None
        and route.source_plan_revision_id == existing_plan.plan_revision_id
        and _route_matches_existing_plan_exactly(route, existing_plan)
    ):
        return replace(existing_plan, trip_state="PLANNING")

    if not validation.is_complete_for_standard_finalize:
        raise IncompleteCandidateRouteError(validation.completeness_issues)

    legs, transits, boundary_transits, day_trips = _build_reconciled_plan_topology(
        route, existing_plan
    )
    computed_total = _compute_candidate_total_minor(route)

    # Preserve immutable initial target budget across re-finalizations (BR-01.9).
    if existing_plan is not None and existing_plan.initial_target_budget_status == "SET":
        baseline_status: BudgetBaselineStatus = "SET"
        baseline_minor = existing_plan.initial_target_budget_minor
        forecast_rev = existing_plan.forecast_revision + 1
        next_rev = existing_plan.plan_revision + 1
    elif existing_plan is not None:
        baseline_status = "SET"
        baseline_minor = computed_total
        forecast_rev = existing_plan.forecast_revision + 1
        next_rev = existing_plan.plan_revision + 1
    else:
        baseline_status = "SET"
        baseline_minor = computed_total
        forecast_rev = 1
        next_rev = 1

    if existing_plan is not None:
        (
            carried_bookings,
            carried_items,
            carried_wishlist,
            carried_review,
            _,
            _,
            _,
            _,
            _,
            _,
        ) = _reconcile_existing_plan_details(
            existing_plan,
            legs=legs,
            transits=transits,
            boundary_transits=boundary_transits,
            day_trips=day_trips,
            new_start_boundary=route.start_boundary,
            new_end_boundary=route.end_boundary,
            total_days=route.total_days,
            decisions=decisions,
            enforce_decisions=True,
        )
    else:
        carried_bookings = ()
        carried_items = ()
        carried_wishlist = ()
        carried_review = ()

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
        bookings=carried_bookings,
        schedule_items=carried_items,
        wishlist_place_ids=carried_wishlist,
        needs_review=carried_review,
        start_boundary=route.start_boundary,
        end_boundary=route.end_boundary,
        initial_target_budget_status=baseline_status,
        initial_target_budget_minor=baseline_minor,
        forecast_revision=forecast_rev,
        source_candidate_route_id=route.route_id,
        day_budget_contexts=tuple(sorted(route.day_budget_contexts)),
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

    legs, transits, boundary_transits, day_trips = _build_reconciled_plan_topology(route, None)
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
        day_budget_contexts=tuple(sorted(route.day_budget_contexts)),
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
    valid_stop_ids = {s.stop_id for s in stops}
    stored_ctx = plan.day_budget_contexts
    if (
        len(stored_ctx) == plan.total_days
        and {d for d, _ in stored_ctx} == set(range(1, plan.total_days + 1))
        and all(sid in valid_stop_ids for _, sid in stored_ctx)
    ):
        projected_day_contexts = tuple(sorted(stored_ctx))
    else:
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
        projected_day_contexts = tuple(sorted(day_contexts))

    return CandidateRoute(
        route_id=new_route_id,
        route_revision=1,
        total_days=plan.total_days,
        expected_travelers=plan.expected_travelers,
        main_stops=stops,
        transits=transits,
        day_trips=day_trips,
        day_budget_contexts=projected_day_contexts,
        start_boundary=plan.start_boundary,
        end_boundary=plan.end_boundary,
        source_plan_revision_id=plan.plan_revision_id,
    )
