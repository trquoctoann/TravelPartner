"""Production unit and conformance tests for R1.2-B1 pure execution domain."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import pytest

from travel_partner.modules.exploration.domain.entities import (
    canonicalize_jcs,
    compute_jcs_sha256,
)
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


# ---------------------------------------------------------------------------
# Stage C — Shared Conformance Suite (`contracts/conformance/execution-v1.json`)
# ---------------------------------------------------------------------------

_CONFORMANCE_PATH = (
    Path(__file__).resolve().parents[3] / "contracts" / "conformance" / "execution-v1.json"
)
_EXPECTED_CONFORMANCE_TOP_KEYS = {
    "fixture_version",
    "rule_set_version",
    "provenance",
    "jcs_hash_vectors",
    "effective_trip_state_vectors",
    "dst_resolution_vectors",
    "conflict_evaluation_vectors",
    "ripple_shift_vectors",
    "disruption_recovery_vectors",
    "transport_switch_vectors",
    "validation_and_bounds_vectors",
    "seeded_cross_language_parity_vectors",
}


def _load_execution_conformance() -> dict[str, Any]:
    raw: dict[str, Any] = json.loads(_CONFORMANCE_PATH.read_text(encoding="utf-8"))
    actual_keys = set(raw.keys())
    assert actual_keys == _EXPECTED_CONFORMANCE_TOP_KEYS, (
        f"Unexpected or missing top-level sections in execution-v1.json: "
        f"missing={_EXPECTED_CONFORMANCE_TOP_KEYS - actual_keys}, "
        f"unknown={actual_keys - _EXPECTED_CONFORMANCE_TOP_KEYS}"
    )
    assert raw["fixture_version"] == "execution-conformance/v1"
    assert raw["rule_set_version"] == EXECUTION_RULE_SET_VERSION
    return raw


def _parse_ripple_request(raw: dict[str, Any]) -> Any:
    from travel_partner.modules.itinerary.domain import (
        LocalTimeResolutionChoice,
        RippleItemDecision,
        RippleShiftDecisions,
        RippleShiftRequest,
    )

    dst = None
    if raw.get("dst_resolutions"):
        dst = {
            k: LocalTimeResolutionChoice(
                ambiguous_policy=v.get("ambiguous_policy", "REJECT"),
                nonexistent_policy=v.get("nonexistent_policy", "REJECT"),
            )
            for k, v in raw["dst_resolutions"].items()
        }
    decs = None
    if raw.get("decisions") is not None:
        item_actions = {
            k: RippleItemDecision(
                action=v["action"],
                new_duration_minutes=v.get("new_duration_minutes"),
                return_to_backup=v.get("return_to_backup", True),
            )
            for k, v in raw["decisions"].get("item_actions", {}).items()
        }
        decs = RippleShiftDecisions(item_actions=item_actions)
    return RippleShiftRequest(
        anchor_item_id=raw["anchor_item_id"],
        delta_minutes=raw["delta_minutes"],
        scope_leg_id=raw["scope_leg_id"],
        scope_day_index=raw["scope_day_index"],
        scope_day_trip_id=raw.get("scope_day_trip_id"),
        cutoff_utc=raw.get("cutoff_utc"),
        dst_resolutions=dst,
        decisions=decs,
    )


def _parse_disruption_request(raw: dict[str, Any]) -> Any:
    from travel_partner.modules.itinerary.domain import (
        DisruptionDecisions,
        DisruptionItemDecision,
        DisruptionRecoveryRequest,
        LocalTimeResolutionChoice,
    )

    dst = None
    if raw.get("dst_resolutions"):
        dst = {
            k: LocalTimeResolutionChoice(
                ambiguous_policy=v.get("ambiguous_policy", "REJECT"),
                nonexistent_policy=v.get("nonexistent_policy", "REJECT"),
            )
            for k, v in raw["dst_resolutions"].items()
        }
    decs = None
    if raw.get("decisions") is not None:
        item_actions = {
            k: DisruptionItemDecision(
                action=v["action"],
                new_duration_minutes=v.get("new_duration_minutes"),
                return_to_backup=v.get("return_to_backup", True),
                target_day_index=v.get("target_day_index"),
                backup_place_id=v.get("backup_place_id"),
            )
            for k, v in raw["decisions"].get("item_actions", {}).items()
        }
        decs = DisruptionDecisions(item_actions=item_actions)
    loc = raw.get("current_location")
    return DisruptionRecoveryRequest(
        trigger=raw["trigger"],
        scope_leg_id=raw["scope_leg_id"],
        scope_day_index=raw["scope_day_index"],
        resume_after_utc=raw["resume_after_utc"],
        scope_day_trip_id=raw.get("scope_day_trip_id"),
        disrupted_item_id=raw.get("disrupted_item_id"),
        delay_minutes=raw.get("delay_minutes", 0),
        current_location=GeoPoint(loc["lat"], loc["lon"]) if loc else None,
        current_location_day_trip_id=raw.get("current_location_day_trip_id"),
        dst_resolutions=dst,
        decisions=decs,
    )


def _parse_transport_request(raw: dict[str, Any]) -> Any:
    from travel_partner.modules.itinerary.domain import (
        LocalTimeResolutionChoice,
        TransportSwitchRequest,
    )
    from travel_partner.modules.itinerary.domain.execution_types import fx_snapshot_from_dict

    dst = None
    if raw.get("dst_resolutions"):
        dst = {
            k: LocalTimeResolutionChoice(
                ambiguous_policy=v.get("ambiguous_policy", "REJECT"),
                nonexistent_policy=v.get("nonexistent_policy", "REJECT"),
            )
            for k, v in raw["dst_resolutions"].items()
        }
    return TransportSwitchRequest(
        from_item_id=raw["from_item_id"],
        to_item_id=raw["to_item_id"],
        planned_mode=raw["planned_mode"],
        new_mode=raw["new_mode"],
        planned_duration_minutes=raw.get("planned_duration_minutes"),
        new_duration_minutes=raw.get("new_duration_minutes"),
        planned_cost_minor=(
            int(raw["planned_cost_minor"]) if raw.get("planned_cost_minor") is not None else None
        ),
        planned_cost_currency=raw.get("planned_cost_currency"),
        planned_fx_snapshot=fx_snapshot_from_dict(raw.get("planned_fx_snapshot")),
        realtime_quote_minor=(
            int(raw["realtime_quote_minor"])
            if raw.get("realtime_quote_minor") is not None
            else None
        ),
        realtime_quote_currency=raw.get("realtime_quote_currency"),
        realtime_quote_fx_snapshot=fx_snapshot_from_dict(raw.get("realtime_quote_fx_snapshot")),
        new_cost_minor=(
            int(raw["new_cost_minor"]) if raw.get("new_cost_minor") is not None else None
        ),
        new_cost_currency=raw.get("new_cost_currency"),
        new_fx_snapshot=fx_snapshot_from_dict(raw.get("new_fx_snapshot")),
        new_check_in_buffer_minutes=raw.get("new_check_in_buffer_minutes"),
        apply_ripple_shift=raw.get("apply_ripple_shift", False),
        inter_leg_booking_id=raw.get("inter_leg_booking_id"),
        confirm_hard_booking_detach=raw.get("confirm_hard_booking_detach", False),
        confirm_keep_needs_review=raw.get("confirm_keep_needs_review", False),
        dst_resolutions=dst,
    )


def test_stage_c_shared_conformance_execution_v1_complete_parity() -> None:
    """Independently evaluate all 100 vectors across all 9 sections of execution-v1.json."""
    from travel_partner.modules.itinerary.domain import (
        apply_disruption_recovery,
        apply_ripple_shift,
        apply_transport_switch,
        execution_context_from_dict,
        preview_disruption_recovery,
        preview_ripple_shift,
        preview_transport_switch,
        resolve_local_time,
    )
    from travel_partner.modules.itinerary.domain.execution_types import parse_utc_instant_strict
    from travel_partner.modules.itinerary.domain.temporal import TimeDomainError, format_utc_iso

    doc = _load_execution_conformance()
    executed = 0

    # 1. JCS hash parity vectors
    jcs_vecs = doc["jcs_hash_vectors"]
    assert len(jcs_vecs) >= 2
    for v in jcs_vecs:
        assert canonicalize_jcs(v["payload"]) == v["expected_jcs"], v["name"]
        assert compute_jcs_sha256(v["payload"]) == v["expected_sha256"], v["name"]
        executed += 1

    # 2. Effective trip state vectors
    state_vecs = doc["effective_trip_state_vectors"]
    assert len(state_vecs) >= 9
    for v in state_vecs:
        inp = v["input"]
        sb_dt = parse_utc_instant_strict(inp["start_boundary_utc"], "start")[0]
        eb_dt = parse_utc_instant_strict(inp["end_boundary_utc"], "end")[0]
        sb = FixedInstantEvent(
            event_id="start",
            title="start",
            utc_instant=sb_dt,
            iana_timezone="UTC",
            original_local_date=sb_dt.date(),
            original_local_time=sb_dt.time().replace(tzinfo=None),
            offset_at_confirmation_seconds=0,
            tzdb_version="iana-2026f",
        )
        eb = FixedInstantEvent(
            event_id="end",
            title="end",
            utc_instant=eb_dt,
            iana_timezone="UTC",
            original_local_date=eb_dt.date(),
            original_local_time=eb_dt.time().replace(tzinfo=None),
            offset_at_confirmation_seconds=0,
            tzdb_version="iana-2026f",
        )
        now_dt = datetime.fromisoformat(inp["now_utc"].replace("Z", "+00:00"))
        if "expected_error_code" in v:
            with pytest.raises(TimeDomainError) as exc_s:
                compute_effective_trip_state(
                    stored_state=inp["stored_state"],
                    start_boundary=sb,
                    end_boundary=eb,
                    now_utc=now_dt,
                    device_timezone=inp["device_timezone"],
                )
            assert exc_s.value.code == v["expected_error_code"], v["name"]
        else:
            got_state = compute_effective_trip_state(
                stored_state=inp["stored_state"],
                start_boundary=sb,
                end_boundary=eb,
                now_utc=now_dt,
                device_timezone=inp["device_timezone"],
            )
            assert got_state == v["expected_state"], v["name"]
        executed += 1

    # 3. DST resolution vectors
    dst_vecs = doc["dst_resolution_vectors"]
    assert len(dst_vecs) >= 6
    for v in dst_vecs:
        inp = v["input"]
        d = date.fromisoformat(inp["local_date"])
        t = time.fromisoformat(inp["local_time"])
        if "expected_error_code" in v:
            with pytest.raises(TimeDomainError) as exc_d:
                resolve_local_time(
                    d,
                    t,
                    inp["iana_timezone"],
                    ambiguous_policy=inp.get("ambiguous_policy", "REJECT"),
                    nonexistent_policy=inp.get("nonexistent_policy", "REJECT"),
                )
            assert exc_d.value.code == v["expected_error_code"], v["name"]
        else:
            cand = resolve_local_time(
                d,
                t,
                inp["iana_timezone"],
                ambiguous_policy=inp.get("ambiguous_policy", "REJECT"),
                nonexistent_policy=inp.get("nonexistent_policy", "REJECT"),
            )
            exp = v["expected"]
            assert format_utc_iso(cand.utc_instant) == exp["utc_iso"], v["name"]
            assert cand.local_date.isoformat() == exp["local_date"], v["name"]
            assert cand.local_time.isoformat(timespec="seconds") == exp["local_time"], v["name"]
            assert cand.offset_seconds == exp["offset_seconds"], v["name"]
            assert cand.fold == exp["fold"], v["name"]
        executed += 1

    # 4. Conflict evaluation vectors
    con_vecs = doc["conflict_evaluation_vectors"]
    assert len(con_vecs) >= 18
    for v in con_vecs:
        raw_ctx = deepcopy(v["context"])
        ctx = execution_context_from_dict(raw_ctx)
        res = evaluate_schedule_conflicts(ctx)
        assert raw_ctx == v["context"], f"{v['name']} mutated raw context"
        exp = v["expected"]
        assert [r.to_canonical_dict() for r in res.red_errors] == exp["red_errors"], v["name"]
        assert [y.to_canonical_dict() for y in res.yellow_warnings] == exp["yellow_warnings"], v[
            "name"
        ]
        assert [d.to_canonical_dict() for d in res.dismissed_warnings] == exp[
            "dismissed_warnings"
        ], v["name"]
        assert [d.to_canonical_dict() for d in res.diagnostics] == exp["diagnostics"], v["name"]
        # Device-timezone invariance check
        ctx_kiri = replace(ctx, device_timezone="Pacific/Kiritimati")
        ctx_pago = replace(ctx, device_timezone="Pacific/Pago_Pago")
        assert (
            evaluate_schedule_conflicts(ctx_kiri).to_canonical_dict()
            == evaluate_schedule_conflicts(ctx_pago).to_canonical_dict()
        ), f"{v['name']} violated device timezone invariance"
        executed += 1

    # 5. Ripple Shift vectors
    rip_vecs = doc["ripple_shift_vectors"]
    assert len(rip_vecs) >= 28
    for v in rip_vecs:
        raw_ctx = deepcopy(v["context"])
        raw_req = deepcopy(v["request"])
        ctx = execution_context_from_dict(raw_ctx)
        req = _parse_ripple_request(raw_req)
        if "expected_preview_error_code" in v:
            with pytest.raises(ExecutionDomainError) as exc_p:
                preview_ripple_shift(ctx, req)
            assert exc_p.value.code == v["expected_preview_error_code"], v["name"]
            assert raw_ctx == v["context"]
            executed += 1
            continue

        prev = preview_ripple_shift(ctx, req)
        assert prev.to_canonical_dict() == v["expected_preview"], v["name"]
        # Deterministic repeat preview
        assert preview_ripple_shift(ctx, req).to_canonical_dict() == v["expected_preview"]
        assert raw_ctx == v["context"]
        assert raw_req == v["request"]

        ov = v.get("apply_override") or {}
        apply_ctx = execution_context_from_dict(ov["context"]) if "context" in ov else ctx
        apply_req = _parse_ripple_request(ov["request"]) if "request" in ov else req
        apply_prev = (
            replace(prev, preview_input_hash=ov["tamper_hash"]) if "tamper_hash" in ov else prev
        )
        exp_apply = v["expected_apply"]
        if "expected_error_code" in exp_apply:
            before_canon = apply_ctx.to_canonical_dict(tzdb_version=apply_ctx.tzdb_version)
            with pytest.raises(ExecutionDomainError) as exc_a:
                apply_ripple_shift(apply_ctx, apply_req, apply_prev)
            assert exc_a.value.code == exp_apply["expected_error_code"], v["name"]
            assert apply_ctx.to_canonical_dict(tzdb_version=apply_ctx.tzdb_version) == before_canon
        else:
            applied = apply_ripple_shift(apply_ctx, apply_req, apply_prev)
            assert applied.preview_input_hash == exp_apply["preview_input_hash"], v["name"]
            assert [e.to_canonical_dict() for e in applied.proposed_effects] == exp_apply[
                "proposed_effects"
            ], v["name"]
            assert [it.to_canonical_dict() for it in applied.updated_context.items] == exp_apply[
                "updated_items"
            ], v["name"]
        executed += 1

    # 6. Disruption Recovery vectors
    dis_vecs = doc["disruption_recovery_vectors"]
    assert len(dis_vecs) >= 14
    for v in dis_vecs:
        raw_ctx = deepcopy(v["context"])
        ctx = execution_context_from_dict(raw_ctx)
        req = _parse_disruption_request(v["request"])
        if "expected_preview_error_code" in v:
            with pytest.raises(ExecutionDomainError) as exc_dp:
                preview_disruption_recovery(ctx, req)
            assert exc_dp.value.code == v["expected_preview_error_code"], v["name"]
            assert raw_ctx == v["context"]
            executed += 1
            continue

        dis_prev = preview_disruption_recovery(ctx, req)
        assert dis_prev.to_canonical_dict() == v["expected_preview"], v["name"]
        assert raw_ctx == v["context"]

        exp_apply = v["expected_apply"]
        if "expected_error_code" in exp_apply:
            with pytest.raises(ExecutionDomainError) as exc_da:
                apply_disruption_recovery(ctx, req, dis_prev)
            assert exc_da.value.code == exp_apply["expected_error_code"], v["name"]
        else:
            applied = apply_disruption_recovery(ctx, req, dis_prev)
            assert applied.preview_input_hash == exp_apply["preview_input_hash"], v["name"]
            assert [e.to_canonical_dict() for e in applied.proposed_effects] == exp_apply[
                "proposed_effects"
            ], v["name"]
            assert [it.to_canonical_dict() for it in applied.updated_context.items] == exp_apply[
                "updated_items"
            ], v["name"]
        executed += 1

    # 7. Transport Switch vectors
    trn_vecs = doc["transport_switch_vectors"]
    assert len(trn_vecs) >= 11
    for v in trn_vecs:
        raw_ctx = deepcopy(v["context"])
        ctx = execution_context_from_dict(raw_ctx)
        req = _parse_transport_request(v["request"])
        if "expected_preview_error_code" in v:
            with pytest.raises(ExecutionDomainError) as exc_tp:
                preview_transport_switch(ctx, req)
            assert exc_tp.value.code == v["expected_preview_error_code"], v["name"]
            executed += 1
            continue

        trn_prev = preview_transport_switch(ctx, req)
        assert trn_prev.to_canonical_dict() == v["expected_preview"], v["name"]
        assert raw_ctx == v["context"]

        exp_apply = v["expected_apply"]
        if "expected_error_code" in exp_apply:
            with pytest.raises(ExecutionDomainError) as exc_ta:
                apply_transport_switch(ctx, req, trn_prev)
            assert exc_ta.value.code == exp_apply["expected_error_code"], v["name"]
        else:
            applied = apply_transport_switch(ctx, req, trn_prev)
            assert applied.preview_input_hash == exp_apply["preview_input_hash"], v["name"]
            assert [e.to_canonical_dict() for e in applied.proposed_effects] == exp_apply[
                "proposed_effects"
            ], v["name"]
            assert [it.to_canonical_dict() for it in applied.updated_context.items] == exp_apply[
                "updated_items"
            ], v["name"]
        executed += 1

    # 8. Validation and boundary vectors
    val_vecs = doc["validation_and_bounds_vectors"]
    assert len(val_vecs) >= 13
    for v in val_vecs:
        if v.get("expected_valid"):
            res = evaluate_schedule_conflicts(execution_context_from_dict(v["context"]))
            assert res.red_errors == (), v["name"]
        else:
            with pytest.raises(ExecutionDomainError) as exc_v:
                evaluate_schedule_conflicts(execution_context_from_dict(v["context"]))
            assert exc_v.value.code == v["expected_error_code"], v["name"]
        executed += 1

    # 9. Seeded cross-language randomized parity vectors
    seed_vecs = doc["seeded_cross_language_parity_vectors"]
    assert len(seed_vecs) == 20
    for v in seed_vecs:
        ctx = execution_context_from_dict(v["context"])
        if v["operation"] == "RIPPLE_SHIFT":
            got_rip = preview_ripple_shift(ctx, _parse_ripple_request(v["request"]))
            assert got_rip.to_canonical_dict() == v["expected_preview"], v["name"]
        elif v["operation"] == "DISRUPTION_RECOVERY":
            got_dis = preview_disruption_recovery(ctx, _parse_disruption_request(v["request"]))
            assert got_dis.to_canonical_dict() == v["expected_preview"], v["name"]
        else:
            raise AssertionError(f"Unknown seeded operation: {v['operation']}")
        executed += 1

    expected_total = sum(len(v) for v in doc.values() if isinstance(v, list))
    assert executed == expected_total == 126


def test_f1_f2_f3_review_regressions_exact_invariants() -> None:
    """Explicit regression assertions for independent review findings F1, F2, and F3."""
    from travel_partner.modules.itinerary.domain import (
        DisruptionDecisions,
        DisruptionItemDecision,
        DisruptionRecoveryRequest,
        apply_disruption_recovery,
        apply_ripple_shift,
        execution_context_from_dict,
        preview_disruption_recovery,
        preview_ripple_shift,
    )
    from travel_partner.modules.itinerary.domain.execution_conflicts import resolve_execution_item

    doc = _load_execution_conformance()

    # F1: Exact UTC interval 05:45Z..06:15Z across 2026-11-01 America/New_York fold
    fold_vec = next(
        v
        for v in doc["conflict_evaluation_vectors"]
        if v["name"] == "dst_fold_visit_crosses_closing_time_place_closed"
    )
    fold_ctx = execution_context_from_dict(fold_vec["context"])
    resolved_fold = resolve_execution_item(fold_ctx.items[0], booking_by_id={})
    assert resolved_fold.start_utc_iso == "2026-11-01T05:45:00Z"
    assert resolved_fold.end_utc_iso == "2026-11-01T06:15:00Z"
    fold_eval = evaluate_schedule_conflicts(fold_ctx)
    assert [r.code for r in fold_eval.red_errors] == ["PLACE_CLOSED"]

    # F1 peak across fold: 01:45..01:50 EDT = 5 real minutes
    peak_vec = next(
        v
        for v in doc["conflict_evaluation_vectors"]
        if v["name"] == "dst_fold_visit_contained_in_overnight_tail_with_5m_peak_overlap"
    )
    peak_eval = evaluate_schedule_conflicts(execution_context_from_dict(peak_vec["context"]))
    assert peak_eval.red_errors == ()
    assert [y.code for y in peak_eval.yellow_warnings] == ["PEAK_HOURS_OVERLAP"]
    assert dict(peak_eval.yellow_warnings[0].details)["overlap_minutes"] == 5

    # F2: Positive & negative RELATIVE_DAY start overflows fail closed even under KEEP_NEEDS_REVIEW
    for vec_name in (
        "ripple_relative_day_positive_start_overflow_blocks_keep_needs_review",
        "ripple_relative_day_negative_start_overflow_blocks_keep_needs_review",
    ):
        v = next(x for x in doc["ripple_shift_vectors"] if x["name"] == vec_name)
        ctx = execution_context_from_dict(v["context"])
        req = _parse_ripple_request(v["request"])
        prev = preview_ripple_shift(ctx, req)
        assert prev.can_apply is False
        assert "UNREPRESENTABLE_RELATIVE_DAY_START" in prev.blocking_reason_codes
        assert prev.shifted_items == ()
        with pytest.raises(ExecutionDomainError) as exc_info:
            apply_ripple_shift(ctx, req, prev)
        assert exc_info.value.code == "DECISION_REQUIRED"

    # F2: Representable RELATIVE_DAY start + end-only overflow preserves exact time & seconds
    rep_vec_name = (
        "ripple_relative_day_representable_start_end_overflow_keep_needs_review_preserves_seconds"
    )
    rep_vec = next(x for x in doc["ripple_shift_vectors"] if x["name"] == rep_vec_name)
    rep_ctx = execution_context_from_dict(rep_vec["context"])
    rep_req = _parse_ripple_request(rep_vec["request"])
    rep_prev = preview_ripple_shift(rep_ctx, rep_req)
    assert rep_prev.can_apply is True
    rep_applied = apply_ripple_shift(rep_ctx, rep_req, rep_prev)
    upd = rep_applied.updated_context.items[0]
    assert upd.local_time == "23:30:15"
    assert upd.day_index == 1
    assert upd.duration_minutes == 60
    assert upd.local_date is None
    assert upd.start_utc is None
    assert upd.end_utc is None
    assert upd.schedule_status == "NEEDS_REVIEW"
    assert [r.code for r in rep_applied.resulting_conflicts.red_errors] == ["DAY_BOUNDARY_OVERFLOW"]

    # F2 in Disruption DELAY: unrepresentable RELATIVE_DAY start blocked until DEFER_TO_DAY
    pos_ctx = execution_context_from_dict(
        next(
            x
            for x in doc["ripple_shift_vectors"]
            if x["name"] == "ripple_relative_day_positive_start_overflow_blocks_keep_needs_review"
        )["context"]
    )
    dis_delay_req = DisruptionRecoveryRequest(
        trigger="DELAY",
        scope_leg_id="leg-nyc",
        scope_day_index=1,
        resume_after_utc="2026-05-10T00:00:00Z",
        delay_minutes=60,
    )
    dis_prev_blk = preview_disruption_recovery(pos_ctx, dis_delay_req)
    assert dis_prev_blk.can_apply is False
    assert "UNREPRESENTABLE_RELATIVE_DAY_START" in dis_prev_blk.blocking_reason_codes
    dis_defer_req = replace(
        dis_delay_req,
        decisions=DisruptionDecisions(
            item_actions={
                "i-rel-late": DisruptionItemDecision(action="DEFER_TO_DAY", target_day_index=2)
            }
        ),
    )
    dis_prev_ok = preview_disruption_recovery(pos_ctx, dis_defer_req)
    assert dis_prev_ok.can_apply is True
    dis_applied = apply_disruption_recovery(pos_ctx, dis_defer_req, dis_prev_ok)
    assert dis_applied.updated_context.items[0].day_index == 2
    assert dis_applied.updated_context.items[0].schedule_status == "UNSCHEDULED"

    # F3: Foreign Day-Trip disrupted_item_id fails with CROSS_SCOPE_REFERENCE & zero mutation
    f3_vec = next(
        x
        for x in doc["disruption_recovery_vectors"]
        if x["name"] == "disruption_foreign_day_trip_disrupted_item_rejected_cross_scope"
    )
    f3_ctx = execution_context_from_dict(f3_vec["context"])
    f3_before = f3_ctx.to_canonical_dict(tzdb_version=f3_ctx.tzdb_version)
    with pytest.raises(ExecutionDomainError) as exc_f3:
        preview_disruption_recovery(f3_ctx, _parse_disruption_request(f3_vec["request"]))
    assert exc_f3.value.code == "CROSS_SCOPE_REFERENCE"
    assert f3_ctx.to_canonical_dict(tzdb_version=f3_ctx.tzdb_version) == f3_before


def test_f4_f5_f6_f7_recheck_regressions_exact_invariants() -> None:
    """Explicit regression assertions for independent re-review findings F4, F5, F6, and F7."""
    from travel_partner.modules.itinerary.domain import (
        DisruptionRecoveryRequest,
        RippleShiftRequest,
        apply_disruption_recovery,
        apply_ripple_shift,
        apply_transport_switch,
        execution_context_from_dict,
        preview_disruption_recovery,
        preview_ripple_shift,
        preview_transport_switch,
    )

    doc = _load_execution_conformance()

    # F4: Empty optional IDs fail closed; null/omitted scope_day_trip_id intentionally widens scope
    f4_empty_vec = next(
        x
        for x in doc["disruption_recovery_vectors"]
        if x["name"] == "disruption_empty_scope_day_trip_id_rejected_cross_scope"
    )
    f4_ctx = execution_context_from_dict(f4_empty_vec["context"])
    with pytest.raises(ExecutionDomainError) as exc_f4_empty:
        preview_disruption_recovery(f4_ctx, _parse_disruption_request(f4_empty_vec["request"]))
    assert exc_f4_empty.value.code == "CROSS_SCOPE_REFERENCE"

    # Explicit None (omitted) widens scope to shift both Day-Trip and base-leg items
    f4_wide_req = DisruptionRecoveryRequest(
        trigger="DELAY",
        scope_leg_id="leg-osa",
        scope_day_index=1,
        resume_after_utc="2026-05-10T01:30:00Z",
        delay_minutes=10,
    )
    f4_wide_prev = preview_disruption_recovery(f4_ctx, f4_wide_req)
    assert f4_wide_prev.can_apply is True
    f4_wide_applied = apply_disruption_recovery(f4_ctx, f4_wide_req, f4_wide_prev)
    base_after_wide = next(
        it for it in f4_wide_applied.updated_context.items if it.item_id == "i-base-osa"
    )
    assert base_after_wide.local_time == "15:10:00"

    # Valid scope_day_trip_id="dt-nara" isolates Day-Trip and leaves base-leg item untouched
    f4_dt_req = replace(f4_wide_req, scope_day_trip_id="dt-nara")
    f4_dt_prev = preview_disruption_recovery(f4_ctx, f4_dt_req)
    assert f4_dt_prev.can_apply is True
    f4_dt_applied = apply_disruption_recovery(f4_ctx, f4_dt_req, f4_dt_prev)
    base_after_dt = next(
        it for it in f4_dt_applied.updated_context.items if it.item_id == "i-base-osa"
    )
    assert base_after_dt.local_time == "15:00:00"

    # F4: empty disrupted_item_id -> CROSS_SCOPE_REFERENCE; None -> INVALID_DISRUPTION_TRIGGER
    with pytest.raises(ExecutionDomainError) as exc_f4_pc_empty:
        preview_disruption_recovery(
            f4_ctx,
            DisruptionRecoveryRequest(
                trigger="PLACE_CLOSED",
                scope_leg_id="leg-osa",
                scope_day_index=1,
                scope_day_trip_id="dt-nara",
                resume_after_utc="2026-05-10T01:30:00Z",
                disrupted_item_id="",
            ),
        )
    assert exc_f4_pc_empty.value.code == "CROSS_SCOPE_REFERENCE"

    with pytest.raises(ExecutionDomainError) as exc_f4_pc_none:
        preview_disruption_recovery(
            f4_ctx,
            DisruptionRecoveryRequest(
                trigger="PLACE_CLOSED",
                scope_leg_id="leg-osa",
                scope_day_index=1,
                scope_day_trip_id="dt-nara",
                resume_after_utc="2026-05-10T01:30:00Z",
            ),
        )
    assert exc_f4_pc_none.value.code == "INVALID_DISRUPTION_TRIGGER"

    # F5: Existing overnight RELATIVE_DAY shifted -30m does NOT emit DAY_BOUNDARY_OVERFLOW,
    # whereas +30m pushing start >= 24:00:00 still blocks unconditionally.
    f5_ov_vec = next(
        x
        for x in doc["ripple_shift_vectors"]
        if x["name"] == "ripple_relative_day_existing_overnight_reduced_minus_30m_no_overflow"
    )
    f5_ov_ctx = execution_context_from_dict(f5_ov_vec["context"])
    f5_ov_req = _parse_ripple_request(f5_ov_vec["request"])
    f5_ov_prev = preview_ripple_shift(f5_ov_ctx, f5_ov_req)
    assert f5_ov_prev.can_apply is True
    assert f5_ov_prev.resulting_conflicts.red_errors == ()
    f5_ov_applied = apply_ripple_shift(f5_ov_ctx, f5_ov_req, f5_ov_prev)
    ov_item = f5_ov_applied.updated_context.items[0]
    assert ov_item.local_time == "23:00:15"
    assert ov_item.day_index == 1
    assert ov_item.start_utc is None
    assert ov_item.end_utc is None

    f5_ov_unrep_prev = preview_ripple_shift(
        f5_ov_ctx,
        RippleShiftRequest("i-rel-ov", 30, "leg-nyc", 1),
    )
    assert f5_ov_unrep_prev.can_apply is False
    assert "UNREPRESENTABLE_RELATIVE_DAY_START" in f5_ov_unrep_prev.blocking_reason_codes

    # F6: RELATIVE_DAY anchor eligibility and conflict ordering compare complete local seconds
    f6_vec = next(
        x
        for x in doc["ripple_shift_vectors"]
        if x["name"] == "ripple_relative_day_anchor_seconds_eligibility_before_equal_after"
    )
    f6_ctx = execution_context_from_dict(f6_vec["context"])
    f6_baseline = evaluate_schedule_conflicts(f6_ctx)
    assert f6_baseline.ordered_item_ids == ("i-before", "i-anchor", "i-equal", "i-after")
    f6_req = _parse_ripple_request(f6_vec["request"])
    f6_prev = preview_ripple_shift(f6_ctx, f6_req)
    assert f6_prev.can_apply is True
    assert [s.item_id for s in f6_prev.shifted_items] == ["i-after", "i-anchor", "i-equal"]
    f6_applied = apply_ripple_shift(f6_ctx, f6_req, f6_prev)
    by_id = {it.item_id: it.local_time for it in f6_applied.updated_context.items}
    assert by_id == {
        "i-before": "10:00:05",
        "i-anchor": "10:10:45",
        "i-equal": "10:10:45",
        "i-after": "10:10:55",
    }

    # F7: Combined Transport Switch + Ripple on RELATIVE_DAY and delayed Backup swap
    f7_trn_vec = next(
        x
        for x in doc["transport_switch_vectors"]
        if x["name"]
        == "transport_combined_ripple_unrepresentable_relative_day_blocks_confirm_keep_needs_review"
    )
    f7_trn_ctx = execution_context_from_dict(f7_trn_vec["context"])
    f7_trn_req = _parse_transport_request(f7_trn_vec["request"])
    f7_trn_prev = preview_transport_switch(f7_trn_ctx, f7_trn_req)
    assert f7_trn_prev.can_apply is False
    assert "UNREPRESENTABLE_RELATIVE_DAY_START" in f7_trn_prev.blocking_reason_codes
    with pytest.raises(ExecutionDomainError) as exc_f7_trn:
        apply_transport_switch(f7_trn_ctx, f7_trn_req, f7_trn_prev)
    assert exc_f7_trn.value.code == "DECISION_REQUIRED"

    f7_dis_vec = next(
        x
        for x in doc["disruption_recovery_vectors"]
        if x["name"] == "disruption_delay_unrepresentable_relative_day_backup_swap_blocked"
    )
    f7_dis_ctx = execution_context_from_dict(f7_dis_vec["context"])
    f7_dis_req = _parse_disruption_request(f7_dis_vec["request"])
    f7_dis_prev = preview_disruption_recovery(f7_dis_ctx, f7_dis_req)
    assert f7_dis_prev.can_apply is False
    assert "UNREPRESENTABLE_RELATIVE_DAY_START" in f7_dis_prev.blocking_reason_codes
    with pytest.raises(ExecutionDomainError) as exc_f7_dis:
        apply_disruption_recovery(f7_dis_ctx, f7_dis_req, f7_dis_prev)
    assert exc_f7_dis.value.code == "DECISION_REQUIRED"
