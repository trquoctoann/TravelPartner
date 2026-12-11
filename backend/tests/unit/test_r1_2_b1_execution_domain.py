"""Production unit and conformance tests for R1.2-B1 pure execution domain."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time

import pytest

from travel_partner.modules.itinerary.domain.entities import (
    BookingRecord,
    DayTripDestination,
    InterLegTransit,
    ScheduleItemRecord,
    TripLeg,
    TripPlan,
)
from travel_partner.modules.itinerary.domain.execution_conflicts import (
    evaluate_schedule_conflicts,
)
from travel_partner.modules.itinerary.domain.execution_types import (
    EXECUTION_RULE_SET_VERSION,
    BackupCandidate,
    BookingSnapshot,
    ExecutionDomainError,
    ExecutionScheduleContext,
    ExecutionScheduleItem,
    GeoPoint,
    LegExecutionContext,
    LocalTimeWindow,
    PlaceAvailability,
    PlaceOpeningOverride,
    SourceRevisions,
    TravelEstimate,
    TripWarningSettings,
    WarningDismissal,
    adapt_trip_plan_snapshot,
)
from travel_partner.modules.itinerary.domain.temporal import (
    FixedInstantEvent,
    compute_effective_trip_state,
)


def _base_revisions() -> SourceRevisions:
    return SourceRevisions(
        trip_version=1,
        plan_revision=1,
        settings_revision=1,
        item_revisions=(("i-1", 1),),
        booking_revisions=(),
        availability_revision="avail-v1",
        travel_estimates_revision="travel-v1",
    )


def _tokyo_leg() -> LegExecutionContext:
    return LegExecutionContext(
        leg_id="leg-tyo",
        city_code="TYO",
        country_code="JP",
        iana_timezone="Asia/Tokyo",
        start_day=1,
        end_day=5,
        default_transport_mode="PUBLIC_TRANSIT",
        day_trip_ids=("dt-nikko",),
    )


def test_stage_a_closed_hours_override_endpoint_equality_and_cross_midnight() -> None:
    # Shared Place says closed on 2026-05-10 (holiday), and another open place has split + midnight.
    shared_avail = (
        PlaceAvailability(
            place_id="pl-shrine",
            local_date="2026-05-10",
            status="KNOWN_CLOSED_HOLIDAY",
        ),
        PlaceAvailability(
            place_id="pl-izakaya",
            local_date="2026-05-10",
            status="KNOWN_OPEN",
            opening_windows=(LocalTimeWindow(1320, 1560),),  # 22:00 - 02:00 next day
            is_meal_venue=True,
        ),
        PlaceAvailability(
            place_id="pl-izakaya",
            local_date="2026-05-11",
            status="KNOWN_OPEN",
            opening_windows=(LocalTimeWindow(1080, 1380),),
            previous_day_overnight_windows=(LocalTimeWindow(1320, 1560),),
            is_meal_venue=True,
        ),
    )
    items = (
        ExecutionScheduleItem(
            item_id="i-shrine",
            title="Meiji Shrine",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="09:00:00",
            duration_minutes=60,
            place_id="pl-shrine",
        ),
        ExecutionScheduleItem(
            item_id="i-izakaya",
            title="Late Izakaya",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="22:00:00",
            duration_minutes=150,  # 22:00 - 00:30 crosses midnight inside 22:00-02:00
            place_id="pl-izakaya",
        ),
        ExecutionScheduleItem(
            item_id="i-after-midnight",
            title="After Midnight Snack",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=2,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-11",
            local_time="00:30:00",
            duration_minutes=90,  # 00:30 - 02:00 exact endpoint equality on prior-day tail
            place_id="pl-izakaya",
        ),
    )
    ctx_closed = ExecutionScheduleContext(
        trip_id="trip-1",
        plan_id="plan-1",
        trip_currency="JPY",
        source_revisions=_base_revisions(),
        legs=(_tokyo_leg(),),
        items=items,
        place_availabilities=shared_avail,
        tzdb_version="iana-2026f",
    )
    res_closed = evaluate_schedule_conflicts(ctx_closed)
    assert res_closed.rule_set_version == EXECUTION_RULE_SET_VERSION
    assert [r.code for r in res_closed.red_errors] == ["PLACE_CLOSED"]
    assert res_closed.red_errors[0].affected_item_ids == ("i-shrine",)
    assert res_closed.red_errors[0].dismissible is False

    # Attempting to dismiss a RED error NEVER hides it and emits RED_ERROR_NOT_DISMISSIBLE.
    ctx_try_dismiss_red = replace(
        ctx_closed,
        dismissals=(
            WarningDismissal(
                finding_fingerprint=res_closed.red_errors[0].finding_fingerprint,
                finding_code="PLACE_CLOSED",
                input_revision_hash=res_closed.red_errors[0].input_revision_hash,
            ),
        ),
    )
    res_still_red = evaluate_schedule_conflicts(ctx_try_dismiss_red)
    assert [r.code for r in res_still_red.red_errors] == ["PLACE_CLOSED"]
    assert any(d.code == "RED_ERROR_NOT_DISMISSIBLE" for d in res_still_red.diagnostics)

    # Trip-only override clears shrine closed error without mutating shared_avail.
    ctx_override = replace(
        ctx_closed,
        opening_overrides=(
            PlaceOpeningOverride(
                place_id="pl-shrine",
                local_date="2026-05-10",
                reason="Confirmed open for Golden Week special hours",
                is_closed=False,
                windows=(LocalTimeWindow(540, 600),),  # 09:00 - 10:00 exact endpoint equality
            ),
        ),
    )
    res_override = evaluate_schedule_conflicts(ctx_override)
    assert res_override.red_errors == ()
    assert shared_avail[0].status == "KNOWN_CLOSED_HOLIDAY"


def test_stage_a_yellow_thresholds_dismissals_material_change_tour_and_free_rest() -> None:
    items = (
        ExecutionScheduleItem(
            item_id="i-tour",
            title="Full Day Fuji Tour",
            kind="COMPOSITE_TOUR",
            fixity="HARD_BOOKING",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="08:00:00",
            duration_minutes=420,  # 08:00 - 15:00 covers lunch; meals_included=True suppresses meal
            place_id="pl-tour",
            child_place_ids=("pl-lake", "pl-pagoda"),
            meals_included=True,
        ),
        ExecutionScheduleItem(
            item_id="i-rest",
            title="Hotel Nap",
            kind="FREE_REST",
            fixity="FLEXIBLE",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="15:00:00",
            duration_minutes=60,
            place_id=None,
        ),
        ExecutionScheduleItem(
            item_id="i-spot",
            title="Shibuya Sky",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="17:15:00",
            duration_minutes=60,
            place_id="pl-sky",
        ),
    )
    avails = (
        PlaceAvailability(
            place_id="pl-tour",
            local_date="2026-05-10",
            status="KNOWN_OPEN",
            opening_windows=(LocalTimeWindow(420, 1020),),
        ),
        PlaceAvailability(
            place_id="pl-sky",
            local_date="2026-05-10",
            status="KNOWN_OPEN",
            opening_windows=(LocalTimeWindow(600, 1320),),
            peak_windows=(LocalTimeWindow(1020, 1140),),  # 17:00 - 19:00 overlaps 17:15-18:15
        ),
    )
    estimates = (
        TravelEstimate(
            from_item_id="i-rest",
            to_item_id="i-spot",
            mode="PUBLIC_TRANSIT",
            duration_minutes=75,  # > default 60m -> LONG_TRAVEL_SEGMENT
        ),
    )
    ctx = ExecutionScheduleContext(
        trip_id="trip-1",
        plan_id="plan-1",
        trip_currency="JPY",
        source_revisions=_base_revisions(),
        legs=(_tokyo_leg(),),
        items=items,
        place_availabilities=avails,
        travel_estimates=estimates,
        tzdb_version="iana-2026f",
    )
    res = evaluate_schedule_conflicts(ctx)
    assert res.red_errors == ()
    codes = [w.code for w in res.yellow_warnings]
    meal_slots = [
        dict(w.details)["meal_slot"] for w in res.yellow_warnings if w.code == "MISSING_MEAL_WINDOW"
    ]
    assert "LUNCH" not in meal_slots  # meals_included=True prevented false lunch warning
    assert "DINNER" in meal_slots  # 17:15-18:15 overlaps dinner 18:00-21:00 with no meal
    assert "LONG_TRAVEL_SEGMENT" in codes
    assert "PEAK_HOURS_OVERLAP" in codes
    assert "CONTINUOUS_DENSE_SCHEDULE" in codes  # 08:00-15:00 = 420m > 300m

    # AC-04.2: Raising long_travel_minutes from 60 to 90 clears LONG_TRAVEL_SEGMENT immediately.
    ctx_90 = replace(ctx, warning_settings=TripWarningSettings(long_travel_minutes=90))
    res_90 = evaluate_schedule_conflicts(ctx_90)
    assert "LONG_TRAVEL_SEGMENT" not in [w.code for w in res_90.yellow_warnings]

    # Individual Yellow dismissal hides exact finding, but material travel change resurfaces it!
    lt_finding = next(w for w in res.yellow_warnings if w.code == "LONG_TRAVEL_SEGMENT")
    dismissal = WarningDismissal(
        finding_fingerprint=lt_finding.finding_fingerprint,
        finding_code=lt_finding.code,
        input_revision_hash=lt_finding.input_revision_hash,
    )
    res_dismissed = evaluate_schedule_conflicts(replace(ctx, dismissals=(dismissal,)))
    assert "LONG_TRAVEL_SEGMENT" not in [w.code for w in res_dismissed.yellow_warnings]
    assert "LONG_TRAVEL_SEGMENT" in [w.code for w in res_dismissed.dismissed_warnings]

    ctx_material_change = replace(
        ctx,
        dismissals=(dismissal,),
        travel_estimates=(
            TravelEstimate(
                from_item_id="i-rest",
                to_item_id="i-spot",
                mode="PUBLIC_TRANSIT",
                duration_minutes=85,  # materially changed from 75 -> 85
            ),
        ),
        items=(
            items[0],
            items[1],
            replace(items[2], local_time="17:25:00"),
        ),
    )
    res_changed = evaluate_schedule_conflicts(ctx_material_change)
    assert "LONG_TRAVEL_SEGMENT" in [w.code for w in res_changed.yellow_warnings]


def test_stage_a_r1_1_plan_adapter_and_effective_state_oracle() -> None:
    plan = TripPlan(
        plan_id="plan-r11",
        plan_revision=2,
        plan_revision_id="plan-r11-rev-2",
        trip_state="PLANNING",
        total_days=3,
        expected_travelers=1,
        legs=(TripLeg("leg-1", "TYO", "JP", "Asia/Tokyo", 1, 3, 2),),
        inter_leg_transits=(),
        day_trips=(DayTripDestination("dt-1", "leg-1", "NIKKO", "JP", scheduled_day=2),),
        bookings=(BookingRecord("bk-1", "Museum", True, "LEG", "leg-1", scheduled_day=1),),
        schedule_items=(
            ScheduleItemRecord(
                "it-1", "leg-1", None, "Coffee", 1, 600, 660, "FLEXIBLE", place_id="pl-coffee"
            ),
        ),
    )
    adapted = adapt_trip_plan_snapshot(
        trip_id="trip-r11",
        trip_version=3,
        trip_currency="JPY",
        plan=plan,
        tzdb_version="iana-2026f",
    )
    assert adapted.plan_id == "plan-r11"
    assert len(adapted.items) == 1
    assert adapted.items[0].time_basis == "RELATIVE_DAY"
    assert adapted.items[0].start_utc is None
    res = evaluate_schedule_conflicts(adapted)
    assert any(d.code == "RELATIVE_DAY_UNMATERIALIZED" for d in res.diagnostics)

    # Effective trip state oracle parity check
    start_ev = FixedInstantEvent.from_local(
        event_id="start",
        title="Start",
        local_date=date(2026, 5, 10),
        local_time=time(20, 0),
        iana_timezone="Asia/Bangkok",
    )
    end_ev = FixedInstantEvent.from_local(
        event_id="end",
        title="End",
        local_date=date(2026, 5, 15),
        local_time=time(20, 0),
        iana_timezone="Asia/Bangkok",
    )
    assert (
        compute_effective_trip_state(
            stored_state="ACTIVE",
            start_boundary=start_ev,
            end_boundary=end_ev,
            now_utc=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
            device_timezone="Pacific/Kiritimati",
        )
        == "ACTIVE"
    )

    with pytest.raises(ExecutionDomainError) as exc_info:
        TripWarningSettings(long_travel_minutes=14)
    assert exc_info.value.code == "INVALID_WARNING_THRESHOLD"
    assert isinstance(
        BackupCandidate("bc-1", "Backup", "leg-1", location=GeoPoint("35.6", "139.7")),
        BackupCandidate,
    )
    assert isinstance(
        BookingSnapshot(
            "bk-2", "Train", True, "TRANSIT", "tr-1", "ACTIVE", "FIXED_INSTANT", "Asia/Tokyo"
        ),
        BookingSnapshot,
    )
    assert isinstance(InterLegTransit("tr-1", "leg-1", "leg-2"), InterLegTransit)


def test_stage_b_ripple_ac06_1_keep_needs_review_dst_and_bounds() -> None:
    from travel_partner.modules.itinerary.domain import (
        MAX_SCHEDULE_ITEMS_PER_TRIP,
        LocalTimeResolutionChoice,
        RippleItemDecision,
        RippleShiftDecisions,
        RippleShiftRequest,
        apply_ripple_shift,
        preview_ripple_shift,
    )

    # AC-06.1: Cafe 10:00-11:00, Walk 11:30-13:00 (FLEXIBLE), Museum 13:30-15:30 (HARD_BOOKING)
    bk_museum = BookingSnapshot(
        booking_id="bk-museum",
        title="Tokyo National Museum Ticket",
        is_hard_booking=True,
        target_kind="LEG",
        target_id="leg-tyo",
        status="ACTIVE",
        time_basis="FIXED_LOCAL",
        iana_timezone="Asia/Tokyo",
        local_date="2026-05-10",
        local_time="13:30:00",
        check_in_buffer_minutes=0,
    )
    items = (
        ExecutionScheduleItem(
            item_id="i-cafe",
            title="Coffee",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="10:00:00",
            duration_minutes=60,
            place_id="pl-cafe",
        ),
        ExecutionScheduleItem(
            item_id="i-walk",
            title="City Walk",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="11:30:00",
            duration_minutes=90,
            place_id="pl-walk",
        ),
        ExecutionScheduleItem(
            item_id="i-museum",
            title="Museum Ticket",
            kind="SINGLE_PLACE",
            fixity="HARD_BOOKING",
            execution_status="PLANNED",
            schedule_status="SCHEDULED",
            leg_id="leg-tyo",
            day_index=1,
            time_basis="FIXED_LOCAL",
            iana_timezone="Asia/Tokyo",
            local_date="2026-05-10",
            local_time="13:30:00",
            duration_minutes=120,
            place_id="pl-museum",
            booking_id="bk-museum",
        ),
    )
    ctx = ExecutionScheduleContext(
        trip_id="trip-ac061",
        plan_id="plan-ac061",
        trip_currency="JPY",
        source_revisions=SourceRevisions(
            trip_version=1,
            plan_revision=1,
            settings_revision=1,
            item_revisions=(("i-cafe", 1), ("i-museum", 1), ("i-walk", 1)),
            booking_revisions=(("bk-museum", 1),),
            availability_revision="avail-v1",
            travel_estimates_revision="travel-v1",
        ),
        legs=(_tokyo_leg(),),
        items=items,
        bookings=(bk_museum,),
        place_availabilities=(
            PlaceAvailability("pl-cafe", "2026-05-10", "KNOWN_OPEN", (LocalTimeWindow(480, 1080),)),
            PlaceAvailability("pl-walk", "2026-05-10", "KNOWN_OPEN", (LocalTimeWindow(480, 1200),)),
            PlaceAvailability(
                "pl-museum", "2026-05-10", "KNOWN_OPEN", (LocalTimeWindow(540, 1080),)
            ),
        ),
        travel_estimates=(
            TravelEstimate("i-cafe", "i-walk", "PUBLIC_TRANSIT", duration_minutes=15),
            TravelEstimate("i-walk", "i-museum", "PUBLIC_TRANSIT", duration_minutes=0),
        ),
        tzdb_version="iana-2026f",
    )
    req = RippleShiftRequest(
        anchor_item_id="i-cafe",
        delta_minutes=60,
        scope_leg_id="leg-tyo",
        scope_day_index=1,
    )
    prev = preview_ripple_shift(ctx, req)
    assert prev.can_apply is False
    assert prev.blocking_reason_codes == ("RED_CONFLICTS_REQUIRE_DECISION",)
    assert prev.protected_item_ids == ("i-museum",)
    assert [r.code for r in prev.resulting_conflicts.red_errors] == ["HARD_BOOKING_ENCROACHMENT"]
    assert dict(prev.resulting_conflicts.red_errors[0].details)["encroachment_minutes"] == 30
    # Non-mutating preview: museum and cafe untouched on input context
    assert ctx.items[0].local_time == "10:00:00"
    assert ctx.items[2].local_time == "13:30:00"

    # Apply without decision fails closed with DECISION_REQUIRED.
    with pytest.raises(ExecutionDomainError) as exc_dec:
        apply_ripple_shift(ctx, req, prev)
    assert exc_dec.value.code == "DECISION_REQUIRED"

    # KEEP_NEEDS_REVIEW retains the Red finding visibly while leaving Museum untouched.
    req_knr = replace(
        req,
        decisions=RippleShiftDecisions(
            item_actions={"i-walk": RippleItemDecision(action="KEEP_NEEDS_REVIEW")}
        ),
    )
    prev_knr = preview_ripple_shift(ctx, req_knr)
    assert prev_knr.can_apply is True
    assert [r.code for r in prev_knr.resulting_conflicts.red_errors] == [
        "HARD_BOOKING_ENCROACHMENT"
    ]
    applied_knr = apply_ripple_shift(ctx, req_knr, prev_knr)
    assert applied_knr.updated_context.items[2] == ctx.items[2]  # HardBooking unchanged
    assert applied_knr.updated_context.bookings == ctx.bookings
    assert applied_knr.updated_context.items[1].schedule_status == "NEEDS_REVIEW"
    assert [e.effect_type for e in applied_knr.proposed_effects] == ["NEEDS_REVIEW_FLAG"]

    # Stale revision fails closed with STALE_PREVIEW_REVISION.
    stale_ctx = replace(
        ctx,
        source_revisions=replace(ctx.source_revisions, plan_revision=2),
    )
    with pytest.raises(ExecutionDomainError) as exc_stale:
        apply_ripple_shift(stale_ctx, req_knr, prev_knr)
    assert exc_stale.value.code == "STALE_PREVIEW_REVISION"

    # DST gap handling in Ripple Shift (America/New_York 2026-03-08 01:30 +60m -> 02:30 gap)
    ny_leg = LegExecutionContext("leg-ny", "NYC", "US", "America/New_York", 1, 2)
    ny_ctx = ExecutionScheduleContext(
        trip_id="trip-ny",
        plan_id="plan-ny",
        trip_currency="USD",
        source_revisions=SourceRevisions(1, 1, 1, (("i-ny", 1),), (), "avail-v1", "travel-v1"),
        legs=(ny_leg,),
        items=(
            ExecutionScheduleItem(
                item_id="i-ny",
                title="Late Jazz",
                kind="FREE_REST",
                fixity="FLEXIBLE",
                execution_status="PLANNED",
                schedule_status="SCHEDULED",
                leg_id="leg-ny",
                day_index=1,
                time_basis="FIXED_LOCAL",
                iana_timezone="America/New_York",
                local_date="2026-03-08",
                local_time="01:30:00",
                duration_minutes=60,
            ),
        ),
        tzdb_version="iana-2026f",
    )
    ny_req = RippleShiftRequest("i-ny", 60, "leg-ny", 1)
    ny_prev_blocked = preview_ripple_shift(ny_ctx, ny_req)
    assert ny_prev_blocked.can_apply is False
    assert ny_prev_blocked.unresolved_dst_item_ids == ("i-ny",)

    ny_req_nv = replace(
        ny_req,
        dst_resolutions={"i-ny": LocalTimeResolutionChoice(nonexistent_policy="NEXT_VALID")},
    )
    ny_prev_nv = preview_ripple_shift(ny_ctx, ny_req_nv)
    assert ny_prev_nv.can_apply is True
    assert ny_prev_nv.shifted_items[0].new_local_time == "03:00:00"

    # ASR-14 0 / 1 / 1,000 / 1,001 item boundary check
    empty_ctx = replace(ctx, items=(), bookings=(), travel_estimates=())
    assert evaluate_schedule_conflicts(empty_ctx).ordered_item_ids == ()
    assert len(ny_ctx.items) == 1

    def _make_n_items(n: int) -> tuple[ExecutionScheduleItem, ...]:
        return tuple(
            ExecutionScheduleItem(
                item_id=f"it-{i:04d}",
                title=f"Item {i}",
                kind="FREE_REST",
                fixity="FLEXIBLE",
                execution_status="PLANNED",
                schedule_status="SCHEDULED",
                leg_id="leg-tyo",
                day_index=1 + (i % 5),
                time_basis="RELATIVE_DAY",
                iana_timezone="Asia/Tokyo",
                local_time="09:00:00",
                duration_minutes=30,
            )
            for i in range(n)
        )

    ctx_1000 = replace(empty_ctx, items=_make_n_items(MAX_SCHEDULE_ITEMS_PER_TRIP))
    assert len(evaluate_schedule_conflicts(ctx_1000).ordered_item_ids) == 1000

    ctx_1001 = replace(empty_ctx, items=_make_n_items(MAX_SCHEDULE_ITEMS_PER_TRIP + 1))
    with pytest.raises(ExecutionDomainError) as exc_cap:
        evaluate_schedule_conflicts(ctx_1001)
    assert exc_cap.value.code == "SCHEDULE_ITEM_LIMIT_EXCEEDED"


def test_stage_b_disruption_and_transport_switch_ac06_2() -> None:
    from travel_partner.modules.itinerary.domain import (
        DisruptionDecisions,
        DisruptionItemDecision,
        DisruptionRecoveryRequest,
        TransportSwitchRequest,
        apply_disruption_recovery,
        apply_transport_switch,
        preview_disruption_recovery,
        preview_transport_switch,
    )

    # AC-06.2: planned Taxi 15m/150,000 VND, realtime quote 350,000 VND, Bus 40m/20,000 VND,
    # from_item ends 10:00, HardBooking starts 10:45 with 15m check-in buffer -> deadline 10:30,
    # Bus arrives 10:40 -> exact 10m HardBooking lateness!
    bk_train = BookingSnapshot(
        booking_id="bk-train",
        title="Express Train",
        is_hard_booking=True,
        target_kind="TRANSIT",
        target_id="tr-1",
        status="ACTIVE",
        time_basis="FIXED_INSTANT",
        iana_timezone="Asia/Ho_Chi_Minh",
        start_utc="2026-05-10T03:45:00Z",  # 10:45 +07:00
        end_utc="2026-05-10T05:45:00Z",
        check_in_buffer_minutes=15,
    )
    vn_leg = LegExecutionContext(
        "leg-sgn", "SGN", "VN", "Asia/Ho_Chi_Minh", 1, 3, "TAXI", day_trip_ids=("dt-cuchi",)
    )
    ctx = ExecutionScheduleContext(
        trip_id="trip-ac062",
        plan_id="plan-ac062",
        trip_currency="VND",
        source_revisions=SourceRevisions(
            1, 1, 1, (("i-hotel", 1), ("i-train", 1)), (("bk-train", 1),), "avail-v1", "travel-v1"
        ),
        legs=(vn_leg,),
        items=(
            ExecutionScheduleItem(
                item_id="i-hotel",
                title="Checkout",
                kind="SINGLE_PLACE",
                fixity="FLEXIBLE",
                execution_status="PLANNED",
                schedule_status="SCHEDULED",
                leg_id="leg-sgn",
                day_index=1,
                time_basis="FIXED_LOCAL",
                iana_timezone="Asia/Ho_Chi_Minh",
                local_date="2026-05-10",
                local_time="09:00:00",
                duration_minutes=60,  # ends 10:00 +07:00
                place_id="pl-hotel",
                location=GeoPoint("10.7769", "106.7009"),
            ),
            ExecutionScheduleItem(
                item_id="i-train",
                title="Express Train",
                kind="SINGLE_PLACE",
                fixity="HARD_BOOKING",
                execution_status="PLANNED",
                schedule_status="SCHEDULED",
                leg_id="leg-sgn",
                day_index=1,
                time_basis="FIXED_INSTANT",
                iana_timezone="Asia/Ho_Chi_Minh",
                start_utc="2026-05-10T03:45:00Z",  # 10:45 +07:00
                end_utc="2026-05-10T05:45:00Z",
                duration_minutes=120,
                place_id="pl-station",
                booking_id="bk-train",
                incoming_transport_mode="TAXI",
            ),
        ),
        bookings=(bk_train,),
        place_availabilities=(
            PlaceAvailability("pl-hotel", "2026-05-10", "KNOWN_OPEN", (LocalTimeWindow(0, 1440),)),
            PlaceAvailability(
                "pl-station", "2026-05-10", "KNOWN_OPEN", (LocalTimeWindow(0, 1440),)
            ),
        ),
        travel_estimates=(
            TravelEstimate("i-hotel", "i-train", "TAXI", 15, 150000, "VND"),
            TravelEstimate("i-hotel", "i-train", "BUS", 40, 20000, "VND"),
        ),
        backup_candidates=(
            BackupCandidate(
                "pl-b1", "Cu Chi Backup", "leg-sgn", "dt-cuchi", GeoPoint("11.1424", "106.4622")
            ),
            BackupCandidate(
                "pl-b2", "Central Cafe", "leg-sgn", None, GeoPoint("10.7750", "106.7000")
            ),
        ),
        tzdb_version="iana-2026f",
    )

    sw_req = TransportSwitchRequest(
        from_item_id="i-hotel",
        to_item_id="i-train",
        planned_mode="TAXI",
        new_mode="BUS",
        realtime_quote_minor=350000,
        realtime_quote_currency="VND",
        inter_leg_booking_id="bk-train",
    )
    sw_prev = preview_transport_switch(ctx, sw_req)
    assert sw_prev.duration_delta_minutes == 25
    assert sw_prev.cost_delta_vs_planned_minor_str == "-130000"
    assert sw_prev.cost_delta_vs_realtime_quote_minor_str == "-330000"
    assert sw_prev.combined_ripple_eligible is False
    assert sw_prev.requires_hard_booking_detach_confirmation is True
    assert sw_prev.can_apply is False
    assert [r.code for r in sw_prev.resulting_conflicts.red_errors] == ["HARD_BOOKING_ENCROACHMENT"]
    assert dict(sw_prev.resulting_conflicts.red_errors[0].details)["encroachment_minutes"] == 10

    # Confirming detach + keep needs review applies cleanly with booking record unchanged.
    sw_req_ok = replace(sw_req, confirm_hard_booking_detach=True, confirm_keep_needs_review=True)
    sw_prev_ok = preview_transport_switch(ctx, sw_req_ok)
    assert sw_prev_ok.can_apply is True
    sw_applied = apply_transport_switch(ctx, sw_req_ok, sw_prev_ok)
    assert sw_applied.updated_context.bookings == ctx.bookings
    detach_eff = next(
        e for e in sw_applied.proposed_effects if e.effect_type == "BOOKING_DETACH_INTENT"
    )
    assert dict(detach_eff.details)["external_vendor_cancelled"] is False

    # Disruption PLACE_CLOSED with fallback anchor NEXT_SCHEDULED_ITEM -> SWAP_WITH_BACKUP
    dis_req = DisruptionRecoveryRequest(
        trigger="PLACE_CLOSED",
        scope_leg_id="leg-sgn",
        scope_day_index=1,
        resume_after_utc="2026-05-10T01:00:00Z",
        disrupted_item_id="i-hotel",
    )
    dis_prev = preview_disruption_recovery(ctx, dis_req)
    assert dis_prev.can_apply is False
    assert dis_prev.backup_anchor_source == "NEXT_SCHEDULED_ITEM"
    assert dis_prev.backup_anchor_item_id == "i-hotel"
    assert dis_prev.backup_rankings[0].place_id == "pl-b2"

    dis_req_swap = replace(
        dis_req,
        decisions=DisruptionDecisions(
            item_actions={
                "i-hotel": DisruptionItemDecision(
                    action="SWAP_WITH_BACKUP", backup_place_id="pl-b2", return_to_backup=True
                )
            }
        ),
    )
    dis_prev_swap = preview_disruption_recovery(ctx, dis_req_swap)
    assert dis_prev_swap.can_apply is True
    dis_applied = apply_disruption_recovery(ctx, dis_req_swap, dis_prev_swap)
    assert dis_applied.updated_context.items[0].place_id == "pl-b2"
    assert (
        dis_applied.updated_context.items[1] == ctx.items[1]
    )  # FIXED_INSTANT HardBooking unchanged
