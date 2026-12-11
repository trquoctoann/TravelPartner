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
