"""Pure-Python Exploring <-> Planning finalization and return-to-exploring transitions."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from travel_partner.modules.exploration.domain.entities import (
    BudgetBaselineStatus,
    CandidateDayTrip,
    CandidateMainStop,
    CandidateRoute,
    CandidateTransit,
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
    TripLeg,
    TripPlan,
    assert_plan_invariants,
    build_boundary_transits,
)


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
    boundary_transits = build_boundary_transits(legs, route.start_boundary, route.end_boundary)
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

    # BR-ST04 / AC-ST03: On re-finalizing a different route, move orphaned or out-of-window
    # bookings to Needs Review.
    carried_bookings: list[BookingRecord] = []
    carried_review: list[NeedsReviewEntry] = []
    if existing_plan is not None:
        new_legs_by_id = {leg.leg_id: leg for leg in legs}
        for bk in existing_plan.bookings:
            target_leg = new_legs_by_id.get(bk.target_id) if bk.target_kind == "LEG" else None
            in_window = target_leg is not None and (
                bk.scheduled_day is None
                or target_leg.start_day <= bk.scheduled_day <= target_leg.end_day
            )
            if in_window:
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
    boundary_transits = build_boundary_transits(legs, route.start_boundary, route.end_boundary)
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
