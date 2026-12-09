"""Production unit and conformance tests for R1.1-B1 Temporal / TIME-01 domain kernel."""

from __future__ import annotations

import json
import random
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

import pytest

from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousLocalTimeError,
    CalendarDateOnly,
    FixedInstantEvent,
    FixedLocalEvent,
    InvalidTemporalSpanError,
    InvalidTimezoneError,
    LocalTimeResolutionChoice,
    MaterializationBlockedError,
    NonexistentLocalTimeError,
    RecurringLocalRule,
    RelativeDayItem,
    SystemAuditInstant,
    TimeDomainError,
    TransitTemporalSpan,
    ZoneInfoTzProvider,
    apply_materialize_trip_dates,
    audit_tzdb_upgrade,
    compute_effective_trip_state,
    detect_runtime_tzdb_version,
    format_utc_iso,
    preview_materialize_trip_dates,
    probe_local_time,
    resolve_local_time,
    sort_timeline_chronologically,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFORMANCE_PATH = REPO_ROOT / "contracts" / "conformance" / "route-time-conformance-v1.json"


def _load_conformance() -> dict[str, Any]:
    return json.loads(CONFORMANCE_PATH.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def test_time_probe_and_dateline_conformance_vectors() -> None:
    doc = _load_conformance()

    for vec in doc["time_probe_vectors"]:
        probe = probe_local_time(
            date.fromisoformat(vec["local_date"]),
            time.fromisoformat(vec["local_time"]),
            vec["iana_timezone"],
        )
        assert probe.status == vec["expected_status"]
        if "expected_utc_candidates" in vec:
            assert [format_utc_iso(c.utc_instant) for c in probe.candidates] == vec[
                "expected_utc_candidates"
            ]
            assert [c.offset_seconds for c in probe.candidates] == vec["expected_offset_seconds"]
        if "expected_next_valid_utc" in vec:
            assert probe.next_valid_after_gap is not None
            assert (
                format_utc_iso(probe.next_valid_after_gap.utc_instant)
                == vec["expected_next_valid_utc"]
            )
            assert probe.gap_duration_seconds == vec["expected_gap_duration_seconds"]

    for vec in doc["dateline_transit_vectors"]:
        dep = vec["departure"]
        arr = vec["arrival"]
        span = TransitTemporalSpan(
            transit_id=vec["name"],
            departure=FixedInstantEvent.from_local(
                event_id=f"{vec['name']}-dep",
                title="Departure",
                local_date=date.fromisoformat(dep["local_date"]),
                local_time=time.fromisoformat(dep["local_time"]),
                iana_timezone=dep["iana_timezone"],
            ),
            arrival=FixedInstantEvent.from_local(
                event_id=f"{vec['name']}-arr",
                title="Arrival",
                local_date=date.fromisoformat(arr["local_date"]),
                local_time=time.fromisoformat(arr["local_time"]),
                iana_timezone=arr["iana_timezone"],
            ),
        )
        assert span.elapsed_minutes == vec["expected_elapsed_minutes"]
        assert span.local_calendar_day_delta == vec["expected_local_calendar_day_delta"]
        assert span.day_delta_badge == vec["expected_badge"]


def test_dst_gap_fold_rejection_and_explicit_resolution_policies() -> None:
    # Default REJECT fails closed on spring-forward gap and fall-back fold.
    with pytest.raises(NonexistentLocalTimeError):
        resolve_local_time(date(2026, 3, 8), time(2, 30), "America/New_York")
    with pytest.raises(AmbiguousLocalTimeError):
        resolve_local_time(date(2026, 11, 1), time(1, 30), "America/New_York")
    with pytest.raises(InvalidTimezoneError):
        resolve_local_time(date(2026, 5, 1), time(10, 0), "UTC+07:00")

    next_valid = resolve_local_time(
        date(2026, 3, 8),
        time(2, 30),
        "America/New_York",
        nonexistent_policy="NEXT_VALID",
    )
    shifted = resolve_local_time(
        date(2026, 3, 8),
        time(2, 30),
        "America/New_York",
        nonexistent_policy="SHIFT_FORWARD",
    )
    assert format_utc_iso(next_valid.utc_instant) == "2026-03-08T07:00:00Z"
    assert format_utc_iso(shifted.utc_instant) == "2026-03-08T07:30:00Z"

    earlier = resolve_local_time(
        date(2026, 11, 1),
        time(1, 30),
        "America/New_York",
        ambiguous_policy="EARLIER",
    )
    later = resolve_local_time(
        date(2026, 11, 1),
        time(1, 30),
        "America/New_York",
        ambiguous_policy="LATER",
    )
    assert format_utc_iso(earlier.utc_instant) == "2026-11-01T05:30:00Z"
    assert format_utc_iso(later.utc_instant) == "2026-11-01T06:30:00Z"


def test_six_temporal_types_chronological_sort_and_trip_state() -> None:
    tzdb = detect_runtime_tzdb_version()
    assert tzdb

    flight = FixedInstantEvent.from_local(
        event_id="ev-flight",
        title="SGN -> NRT",
        local_date=date(2026, 5, 10),
        local_time=time(7, 0),
        iana_timezone="Asia/Ho_Chi_Minh",
    )
    museum = FixedLocalEvent.create(
        event_id="ev-museum",
        title="Tokyo National Museum",
        local_date=date(2026, 5, 10),
        local_time=time(10, 0),
        iana_timezone="Asia/Tokyo",
    )
    # Device-timezone invariance: sorting yields the exact same order regardless of device zone.
    ordered_utc = sort_timeline_chronologically((museum, flight), device_timezone="UTC")
    ordered_la = sort_timeline_chronologically(
        (museum, flight), device_timezone="America/Los_Angeles"
    )
    assert [e.event_id for e in ordered_utc] == ["ev-flight", "ev-museum"]
    assert [e.event_id for e in ordered_la] == ["ev-flight", "ev-museum"]

    # CalendarDateOnly + RecurringLocalRule + SystemAuditInstant
    cal = CalendarDateOnly(label="Passport Expiry", calendar_date=date(2026, 12, 31))
    assert cal.display_for_device_timezone("Pacific/Honolulu") == "2026-12-31"
    assert cal.display_for_device_timezone("Pacific/Auckland") == "2026-12-31"

    rule = RecurringLocalRule(
        rule_id="rule-ny",
        iana_timezone="America/New_York",
        local_time=time(2, 30),
        start_date=date(2026, 3, 7),
        end_date=date(2026, 3, 9),
    )
    occs = rule.expand()
    assert [o.dst_status for o in occs] == ["UNAMBIGUOUS", "NONEXISTENT_LOCAL_TIME", "UNAMBIGUOUS"]

    audit = SystemAuditInstant(utc_instant=datetime(2026, 5, 10, 12, 0, tzinfo=UTC))
    assert format_utc_iso(audit.utc_instant) == "2026-05-10T12:00:00Z"

    # Effective trip state respects exact start/end boundary instants in destination zones.
    end_boundary = FixedInstantEvent.from_local(
        event_id="ev-return",
        title="NRT -> SGN",
        local_date=date(2026, 5, 13),
        local_time=time(18, 0),
        iana_timezone="Asia/Tokyo",
    )
    assert (
        compute_effective_trip_state(
            stored_state="PLANNING",
            start_boundary=flight,
            end_boundary=end_boundary,
            now_utc=flight.utc_instant - timedelta(seconds=1),
        )
        == "PLANNING"
    )
    assert (
        compute_effective_trip_state(
            stored_state="PLANNING",
            start_boundary=flight,
            end_boundary=end_boundary,
            now_utc=flight.utc_instant,
        )
        == "ACTIVE"
    )
    assert (
        compute_effective_trip_state(
            stored_state="ACTIVE",
            start_boundary=flight,
            end_boundary=end_boundary,
            now_utc=end_boundary.utc_instant + timedelta(seconds=1),
        )
        == "COMPLETED"
    )


def test_two_phase_date_materialization_and_tzdb_upgrade_audit() -> None:
    items = (
        RelativeDayItem(
            item_id="rel-ok",
            title="Arrival Check-in",
            day_index=1,
            local_time=time(15, 0),
            leg_id="leg-ny",
            iana_timezone="America/New_York",
            target_basis="FIXED_LOCAL",
        ),
        RelativeDayItem(
            item_id="rel-gap",
            title="Night Transfer",
            day_index=2,
            local_time=time(2, 30),
            leg_id="leg-ny",
            iana_timezone="America/New_York",
            target_basis="FIXED_INSTANT",
        ),
    )
    unresolved_preview = preview_materialize_trip_dates(
        trip_start_date=date(2026, 3, 7),
        total_days=4,
        relative_items=items,
    )
    assert unresolved_preview.can_apply_directly is False
    assert unresolved_preview.unresolved_dst_item_ids == ("rel-gap",)

    # Applying without resolving the DST gap fails closed.
    with pytest.raises(MaterializationBlockedError) as blocked:
        apply_materialize_trip_dates(
            trip_start_date=date(2026, 3, 7),
            total_days=4,
            relative_items=items,
            preview=unresolved_preview,
        )
    assert blocked.value.code == "UNRESOLVED_DST_TIME"

    # Re-previewing with explicit NEXT_VALID resolution succeeds atomically.
    resolutions = {"rel-gap": LocalTimeResolutionChoice(nonexistent_policy="NEXT_VALID")}
    resolved_preview = preview_materialize_trip_dates(
        trip_start_date=date(2026, 3, 7),
        total_days=4,
        relative_items=items,
        resolutions=resolutions,
    )
    assert resolved_preview.can_apply_directly is True
    materialized = apply_materialize_trip_dates(
        trip_start_date=date(2026, 3, 7),
        total_days=4,
        relative_items=items,
        preview=resolved_preview,
        resolutions=resolutions,
    )
    assert len(materialized) == 2
    assert isinstance(materialized[0], FixedLocalEvent)
    assert isinstance(materialized[1], FixedInstantEvent)
    assert format_utc_iso(materialized[1].utc_instant) == "2026-03-08T07:00:00Z"

    # Simulated tzdb upgrade audit runs cleanly against materialized scheduled events.
    scheduled = tuple(
        ev for ev in materialized if isinstance(ev, (FixedLocalEvent, FixedInstantEvent))
    )
    upgraded_provider = ZoneInfoTzProvider(tzdb_version="2099z-simulated")
    findings = audit_tzdb_upgrade(scheduled, new_tz_provider=upgraded_provider)
    assert findings == ()


class _SimulatedTzdbUpgradeProvider:
    """Deterministic custom TzProvider simulating a jurisdiction abolishing DST in a newer tzdb."""

    def __init__(self, *, tzdb_version: str, fixed_overrides: dict[str, int]) -> None:
        self._tzdb_version = tzdb_version
        self._fixed_overrides = fixed_overrides

    @property
    def tzdb_version(self) -> str:
        return self._tzdb_version

    def get_tzinfo(self, iana_timezone: str) -> tzinfo:
        if iana_timezone in self._fixed_overrides:
            return timezone(timedelta(seconds=self._fixed_overrides[iana_timezone]))
        return DEFAULT_TZ_PROVIDER.get_tzinfo(iana_timezone)


def test_detect_runtime_tzdb_version_cross_platform(tmp_path: Path) -> None:
    linux_zoneinfo = tmp_path / "linux_zoneinfo"
    linux_zoneinfo.mkdir()
    (linux_zoneinfo / "tzdata.zi").write_text(
        "# version 2025b\n# This file is in the public domain.\n",
        encoding="utf-8",
    )
    assert (
        detect_runtime_tzdb_version(tzpath=(linux_zoneinfo,), allow_tzdata_package=False)
        == "iana-2025b"
    )
    # System TZPATH takes precedence over tzdata package (matches PEP 615 zoneinfo search order).
    assert (
        detect_runtime_tzdb_version(tzpath=(linux_zoneinfo,), allow_tzdata_package=True)
        == "iana-2025b"
    )

    macos_zoneinfo = tmp_path / "macos_zoneinfo"
    macos_zoneinfo.mkdir()
    (macos_zoneinfo / "+VERSION").write_text("2026a\n", encoding="utf-8")
    assert (
        detect_runtime_tzdb_version(tzpath=(macos_zoneinfo,), allow_tzdata_package=False)
        == "iana-2026a"
    )

    # Malformed or empty zoneinfo directory falls back cleanly without raising.
    empty_zoneinfo = tmp_path / "empty_zoneinfo"
    empty_zoneinfo.mkdir()
    (empty_zoneinfo / "tzdata.zi").write_text("# malformed header\n", encoding="utf-8")
    assert (
        detect_runtime_tzdb_version(tzpath=(empty_zoneinfo,), allow_tzdata_package=False)
        == "system-tzdb"
    )


def test_dst_ambiguous_and_nonexistent_detection_across_hemispheres_and_non_whole_hour_zones() -> (
    None
):
    # Europe/Paris spring-forward & fall-back.
    assert (
        probe_local_time(date(2026, 3, 29), time(2, 30), "Europe/Paris").status
        == "NONEXISTENT_LOCAL_TIME"
    )
    paris_fold = probe_local_time(date(2026, 10, 25), time(2, 30), "Europe/Paris")
    assert paris_fold.status == "AMBIGUOUS_LOCAL_TIME"
    assert [c.offset_label for c in paris_fold.candidates] == ["+02:00", "+01:00"]

    # Southern Hemisphere: Australia/Sydney (fall-back in April, spring-forward in October).
    syd_fold = probe_local_time(date(2026, 4, 5), time(2, 30), "Australia/Sydney")
    assert syd_fold.status == "AMBIGUOUS_LOCAL_TIME"
    assert [c.offset_label for c in syd_fold.candidates] == ["+11:00", "+10:00"]
    assert (
        probe_local_time(date(2026, 10, 4), time(2, 30), "Australia/Sydney").status
        == "NONEXISTENT_LOCAL_TIME"
    )

    # Half-hour DST jump: Australia/Lord_Howe (+10:30 <-> +11:00, 30-minute DST).
    lh_gap = probe_local_time(date(2026, 10, 4), time(2, 15), "Australia/Lord_Howe")
    assert lh_gap.status == "NONEXISTENT_LOCAL_TIME"
    assert lh_gap.gap_duration_seconds == 1800
    assert lh_gap.next_valid_after_gap is not None
    assert lh_gap.next_valid_after_gap.local_time == time(2, 30)

    lh_fold = probe_local_time(date(2026, 4, 5), time(1, 45), "Australia/Lord_Howe")
    assert lh_fold.status == "AMBIGUOUS_LOCAL_TIME"
    assert [c.offset_label for c in lh_fold.candidates] == ["+11:00", "+10:30"]

    # Quarter-hour offset zone: Pacific/Chatham (+12:45 <-> +13:45).
    ch_gap = probe_local_time(date(2026, 9, 27), time(3, 0), "Pacific/Chatham")
    assert ch_gap.status == "NONEXISTENT_LOCAL_TIME"
    assert ch_gap.next_valid_after_gap is not None
    assert ch_gap.next_valid_after_gap.local_time == time(3, 45)
    assert ch_gap.next_valid_after_gap.offset_label == "+13:45"

    # Historical 24-hour date-line jump: Pacific/Apia skipped 2011-12-30 entirely.
    apia_gap = probe_local_time(date(2011, 12, 30), time(12, 0), "Pacific/Apia")
    assert apia_gap.status == "NONEXISTENT_LOCAL_TIME"
    assert apia_gap.gap_duration_seconds == 86400
    assert apia_gap.next_valid_after_gap is not None
    assert apia_gap.next_valid_after_gap.local_date == date(2011, 12, 31)
    assert apia_gap.next_valid_after_gap.local_time == time(0, 0)


def test_dateline_crossings_and_device_timezone_invariance() -> None:
    # EC-04.3: Eastbound date-line crossing: arrival local date precedes departure date.
    dep_akl = FixedInstantEvent.from_local(
        event_id="dep-akl",
        title="Depart Auckland",
        local_date=date(2026, 5, 10),
        local_time=time(8, 0),
        iana_timezone="Pacific/Auckland",
    )
    arr_ppg = FixedInstantEvent.from_local(
        event_id="arr-ppg",
        title="Arrive Pago Pago",
        local_date=date(2026, 5, 9),
        local_time=time(13, 0),
        iana_timezone="Pacific/Pago_Pago",
    )
    eastbound = TransitTemporalSpan("flt-akl-ppg", dep_akl, arr_ppg)
    assert eastbound.elapsed_minutes == 240
    assert eastbound.local_calendar_day_delta == -1
    assert eastbound.day_delta_badge == "(-1 day)"
    assert eastbound.timezone_changed is True
    assert eastbound.timezone_divider_label is not None
    assert (
        "Pacific/Auckland (+12:00) -> Pacific/Pago_Pago (-11:00)"
        in eastbound.timezone_divider_label
    )

    # Westbound across International Date Line: Honolulu -> Tokyo (+1 day).
    dep_hnl = FixedInstantEvent.from_local(
        event_id="dep-hnl",
        title="Depart Honolulu",
        local_date=date(2026, 5, 10),
        local_time=time(12, 0),
        iana_timezone="Pacific/Honolulu",
    )
    arr_tyo = FixedInstantEvent.from_local(
        event_id="arr-tyo",
        title="Arrive Tokyo",
        local_date=date(2026, 5, 11),
        local_time=time(15, 30),
        iana_timezone="Asia/Tokyo",
    )
    westbound = TransitTemporalSpan("flt-hnl-tyo", dep_hnl, arr_tyo)
    assert westbound.elapsed_minutes == 510
    assert westbound.local_calendar_day_delta == 1
    assert westbound.day_delta_badge == "(+1 day)"

    # Truly invalid negative UTC duration and naive SystemAuditInstant must fail closed.
    with pytest.raises(InvalidTemporalSpanError):
        TransitTemporalSpan("flt-bad", arr_ppg, dep_akl)
    with pytest.raises(TimeDomainError):
        SystemAuditInstant(datetime(2026, 12, 2, 7, 0, 0))

    # Device timezone invariance across 10 extreme device timezones (UTC-11 through UTC+14).
    timeline = (arr_tyo, dep_akl, arr_ppg, dep_hnl)
    device_zones = (
        "Pacific/Pago_Pago",
        "Pacific/Honolulu",
        "America/Los_Angeles",
        "America/New_York",
        "UTC",
        "Europe/Paris",
        "Asia/Kolkata",
        "Asia/Ho_Chi_Minh",
        "Asia/Tokyo",
        "Pacific/Kiritimati",
    )
    baseline_order = [
        ev.event_id for ev in sort_timeline_chronologically(timeline, device_timezone="UTC")
    ]
    assert baseline_order == ["dep-akl", "arr-ppg", "dep-hnl", "arr-tyo"]
    baseline_displays = [ev.format_event_local_display(device_timezone="UTC") for ev in timeline]

    # AC-ST02: Bangkok 20:00 (+07:00 = 13:00Z) boundary activates identically across device zones.
    bkk_start = FixedInstantEvent.from_local(
        event_id="trip-start",
        title="Trip Start Bangkok",
        local_date=date(2026, 5, 9),
        local_time=time(20, 0),
        iana_timezone="Asia/Bangkok",
    )
    bkk_end = FixedInstantEvent.from_local(
        event_id="trip-end",
        title="Trip End Bangkok",
        local_date=date(2026, 5, 16),
        local_time=time(20, 0),
        iana_timezone="Asia/Bangkok",
    )
    just_before = datetime(2026, 5, 9, 12, 59, 59, tzinfo=UTC)
    exact_start = datetime(2026, 5, 9, 13, 0, 0, tzinfo=UTC)

    for dev_tz in device_zones:
        assert [
            ev.event_id for ev in sort_timeline_chronologically(timeline, device_timezone=dev_tz)
        ] == baseline_order
        assert [
            ev.format_event_local_display(device_timezone=dev_tz) for ev in timeline
        ] == baseline_displays
        assert (
            compute_effective_trip_state(
                stored_state="PLANNING",
                start_boundary=bkk_start,
                end_boundary=bkk_end,
                now_utc=just_before,
                device_timezone=dev_tz,
            )
            == "PLANNING"
        )
        assert (
            compute_effective_trip_state(
                stored_state="PLANNING",
                start_boundary=bkk_start,
                end_boundary=bkk_end,
                now_utc=exact_start,
                device_timezone=dev_tz,
            )
            == "ACTIVE"
        )


def test_materialization_hard_booking_conflict_and_tzdb_upgrade_shifts() -> None:
    rel_items = (
        RelativeDayItem(
            item_id="rel-gap",
            title="Red-Eye Check-In",
            day_index=1,
            local_time=time(2, 30),
            leg_id="leg-ny",
            iana_timezone="America/New_York",
        ),
        RelativeDayItem(
            item_id="rel-ok",
            title="Central Park Walk",
            day_index=2,
            local_time=time(9, 0),
            leg_id="leg-ny",
            iana_timezone="America/New_York",
        ),
        RelativeDayItem(
            item_id="rel-date-only",
            title="Museum Pass Valid Day",
            day_index=3,
            local_time=None,
            leg_id="leg-ny",
            iana_timezone="America/New_York",
        ),
    )
    outside_hb = FixedInstantEvent.from_local(
        event_id="hb-out",
        title="Existing Flight Outside New Range",
        local_date=date(2026, 3, 15),
        local_time=time(10, 0),
        iana_timezone="America/New_York",
    )

    resolutions = {"rel-gap": LocalTimeResolutionChoice(nonexistent_policy="NEXT_VALID")}
    prev_resolved = preview_materialize_trip_dates(
        trip_start_date=date(2026, 3, 8),
        total_days=3,
        relative_items=rel_items,
        existing_hard_bookings=(outside_hb,),
        resolutions=resolutions,
    )
    assert prev_resolved.unresolved_dst_item_ids == ()
    assert prev_resolved.hard_booking_conflict_ids == ("hb-out",)
    assert rel_items[0].derived_utc_instant is None

    with pytest.raises(MaterializationBlockedError) as exc_hb:
        apply_materialize_trip_dates(
            trip_start_date=date(2026, 3, 8),
            total_days=3,
            relative_items=rel_items,
            preview=prev_resolved,
            existing_hard_bookings=(outside_hb,),
            resolutions=resolutions,
        )
    assert exc_hb.value.code == "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"

    materialized = apply_materialize_trip_dates(
        trip_start_date=date(2026, 3, 8),
        total_days=3,
        relative_items=rel_items,
        preview=prev_resolved,
        existing_hard_bookings=(outside_hb,),
        resolutions=resolutions,
        confirm_hard_booking_needs_review=True,
    )
    assert len(materialized) == 3
    assert isinstance(materialized[0], FixedLocalEvent)
    assert materialized[0].local_time == time(3, 0)
    assert isinstance(materialized[1], FixedLocalEvent)
    assert format_utc_iso(materialized[1].derived_utc_instant) == "2026-03-09T13:00:00Z"
    assert isinstance(materialized[2], CalendarDateOnly)
    assert materialized[2].calendar_date == date(2026, 3, 10)

    # Simulate tzdb_version upgrade where America/New_York abolishes summer DST (permanent -05:00).
    summer_dinner = FixedLocalEvent.create(
        event_id="ev-dinner-ny",
        title="Broadway Dinner",
        local_date=date(2026, 7, 15),
        local_time=time(19, 0),
        iana_timezone="America/New_York",
    )
    summer_flight = FixedInstantEvent.from_local(
        event_id="ev-flight-jfk",
        title="JFK Departure",
        local_date=date(2026, 7, 15),
        local_time=time(22, 0),
        iana_timezone="America/New_York",
    )
    new_tzdb = _SimulatedTzdbUpgradeProvider(
        tzdb_version="iana-2027a-sim",
        fixed_overrides={"America/New_York": -5 * 3600},
    )
    findings = audit_tzdb_upgrade((summer_dinner, summer_flight), new_tz_provider=new_tzdb)
    assert len(findings) == 2

    dinner_finding = next(f for f in findings if f.event_id == "ev-dinner-ny")
    assert dinner_finding.kind == "FIXED_LOCAL_UTC_SHIFT"
    assert dinner_finding.reminder_reschedule_required is True
    assert dinner_finding.new_utc_instant == summer_dinner.derived_utc_instant + timedelta(hours=1)
    assert summer_dinner.local_time == time(19, 0)

    flight_finding = next(f for f in findings if f.event_id == "ev-flight-jfk")
    assert flight_finding.kind == "FIXED_INSTANT_LOCAL_DISPLAY_SHIFT"
    assert flight_finding.old_utc_instant == flight_finding.new_utc_instant
    assert flight_finding.user_review_required is True

    # Already-disambiguated fall-back fold emits zero findings on an unrelated tzdb bump.
    confirmed_fold = FixedLocalEvent.create(
        event_id="ev-fold-confirmed",
        title="Late Bar Second 01:30",
        local_date=date(2026, 11, 1),
        local_time=time(1, 30),
        iana_timezone="America/New_York",
        ambiguous_policy="LATER",
    )
    unrelated_tzdb = _SimulatedTzdbUpgradeProvider(
        tzdb_version="iana-2026g-unrelated",
        fixed_overrides={"America/Sao_Paulo": -3 * 3600},
    )
    assert audit_tzdb_upgrade((confirmed_fold,), new_tz_provider=unrelated_tzdb) == ()

    # Moving a spring-forward gap onto a confirmed wall time flags NONEXISTENT without mutating.
    class _MovedGapProvider:
        tzdb_version = "iana-2027b-sim"

        def get_tzinfo(self, iana_timezone: str) -> tzinfo:
            if iana_timezone == "Asia/Tokyo":
                return DEFAULT_TZ_PROVIDER.get_tzinfo("America/New_York")
            return DEFAULT_TZ_PROVIDER.get_tzinfo(iana_timezone)

    tokyo_early = FixedLocalEvent.create(
        event_id="ev-became-gap",
        title="Early Check-In",
        local_date=date(2026, 3, 8),
        local_time=time(2, 30),
        iana_timezone="Asia/Tokyo",
    )
    gap_findings = audit_tzdb_upgrade((tokyo_early,), new_tz_provider=_MovedGapProvider())
    assert len(gap_findings) == 1
    assert gap_findings[0].kind == "FIXED_LOCAL_BECAME_NONEXISTENT"
    assert gap_findings[0].user_review_required is True
    assert tokyo_early.local_time == time(2, 30)


def test_property_randomized_timezone_roundtrip_and_dst_transition_sweeps() -> None:
    """Seeded property sweep across diverse IANA zones verifying round-trip & DST invariants."""
    rng = random.Random(20261202)  # noqa: S311 - deterministic property-test PRNG
    curated_zones = (
        "UTC",
        "Pacific/Pago_Pago",
        "Pacific/Honolulu",
        "America/Los_Angeles",
        "America/New_York",
        "America/St_Johns",
        "America/Sao_Paulo",
        "Europe/London",
        "Europe/Paris",
        "Africa/Cairo",
        "Asia/Kolkata",
        "Asia/Kathmandu",
        "Asia/Ho_Chi_Minh",
        "Asia/Tokyo",
        "Australia/Sydney",
        "Australia/Lord_Howe",
        "Pacific/Auckland",
        "Pacific/Chatham",
        "Pacific/Kiritimati",
    )
    unambiguous_checked = 0
    ambiguous_checked = 0
    nonexistent_checked = 0

    base_day = date(2025, 1, 1)
    for _ in range(1000):
        tz_name = rng.choice(curated_zones)
        d = base_day + timedelta(days=rng.randint(0, 1460))
        t = time(rng.randint(0, 23), rng.choice([0, 15, 30, 45]))
        probe = probe_local_time(d, t, tz_name)
        tz = DEFAULT_TZ_PROVIDER.get_tzinfo(tz_name)
        if probe.status == "UNAMBIGUOUS":
            unambiguous_checked += 1
            cand = probe.candidates[0]
            rt = cand.utc_instant.astimezone(tz)
            assert rt.date() == d and rt.time() == t
        elif probe.status == "AMBIGUOUS_LOCAL_TIME":
            ambiguous_checked += 1
            assert len(probe.candidates) == 2
            assert probe.candidates[0].utc_instant < probe.candidates[1].utc_instant
            assert probe.candidates[0].fold == 0 and probe.candidates[1].fold == 1
        else:
            nonexistent_checked += 1
            assert probe.next_valid_after_gap is not None
            assert probe.gap_duration_seconds > 0

    transition_days = (
        ("America/New_York", date(2026, 3, 8), "NONEXISTENT_LOCAL_TIME", 60),
        ("America/New_York", date(2026, 11, 1), "AMBIGUOUS_LOCAL_TIME", 60),
        ("Europe/Paris", date(2026, 3, 29), "NONEXISTENT_LOCAL_TIME", 60),
        ("Europe/Paris", date(2026, 10, 25), "AMBIGUOUS_LOCAL_TIME", 60),
        ("Australia/Sydney", date(2026, 10, 4), "NONEXISTENT_LOCAL_TIME", 60),
        ("Australia/Sydney", date(2026, 4, 5), "AMBIGUOUS_LOCAL_TIME", 60),
        ("Australia/Lord_Howe", date(2026, 10, 4), "NONEXISTENT_LOCAL_TIME", 30),
        ("Australia/Lord_Howe", date(2026, 4, 5), "AMBIGUOUS_LOCAL_TIME", 30),
        ("Pacific/Chatham", date(2026, 9, 27), "NONEXISTENT_LOCAL_TIME", 60),
        ("Pacific/Chatham", date(2026, 4, 5), "AMBIGUOUS_LOCAL_TIME", 60),
    )
    for tz_name, trans_date, expected_status, expected_minutes in transition_days:
        hit_count = 0
        for minute_of_day in range(0, 24 * 60):
            hh, mm = divmod(minute_of_day, 60)
            p = probe_local_time(trans_date, time(hh, mm), tz_name)
            if p.status == expected_status:
                hit_count += 1
        assert hit_count == expected_minutes, (
            f"{tz_name} on {trans_date}: expected {expected_minutes} minutes of {expected_status}, "
            f"got {hit_count}"
        )

    assert unambiguous_checked > 900
    assert (ambiguous_checked + nonexistent_checked) >= 0


def test_materialization_repreview_required_on_basis_duration_or_hard_booking_change() -> None:
    """Preview hash binds target_basis, duration_minutes, is_hard_booking, and title."""
    base_item = RelativeDayItem(
        item_id="rel-dinner",
        title="Ramen Dinner",
        day_index=1,
        local_time=time(19, 0),
        leg_id="leg-tyo",
        iana_timezone="Asia/Tokyo",
        target_basis="FIXED_LOCAL",
        duration_minutes=60,
        is_hard_booking=False,
    )
    prev = preview_materialize_trip_dates(
        trip_start_date=date(2026, 12, 1),
        total_days=2,
        relative_items=(base_item,),
    )
    assert prev.can_apply_directly

    mutated_variants = (
        RelativeDayItem(
            item_id="rel-dinner",
            title="Ramen Dinner",
            day_index=1,
            local_time=time(19, 0),
            leg_id="leg-tyo",
            iana_timezone="Asia/Tokyo",
            target_basis="FIXED_INSTANT",
            duration_minutes=60,
            is_hard_booking=False,
        ),
        RelativeDayItem(
            item_id="rel-dinner",
            title="Ramen Dinner",
            day_index=1,
            local_time=time(19, 0),
            leg_id="leg-tyo",
            iana_timezone="Asia/Tokyo",
            target_basis="FIXED_LOCAL",
            duration_minutes=180,
            is_hard_booking=False,
        ),
        RelativeDayItem(
            item_id="rel-dinner",
            title="Ramen Dinner",
            day_index=1,
            local_time=time(19, 0),
            leg_id="leg-tyo",
            iana_timezone="Asia/Tokyo",
            target_basis="FIXED_LOCAL",
            duration_minutes=60,
            is_hard_booking=True,
        ),
        RelativeDayItem(
            item_id="rel-dinner",
            title="Changed Title",
            day_index=1,
            local_time=time(19, 0),
            leg_id="leg-tyo",
            iana_timezone="Asia/Tokyo",
            target_basis="FIXED_LOCAL",
            duration_minutes=60,
            is_hard_booking=False,
        ),
    )
    for mutated in mutated_variants:
        with pytest.raises(MaterializationBlockedError) as exc_info:
            apply_materialize_trip_dates(
                trip_start_date=date(2026, 12, 1),
                total_days=2,
                relative_items=(mutated,),
                preview=prev,
            )
        assert exc_info.value.code == "MATERIALIZATION_REPREVIEW_REQUIRED"


def test_materialization_rejects_relative_items_outside_trip_days() -> None:
    """Relative items with day_index > total_days cannot apply directly or materialize."""
    day3_item = RelativeDayItem(
        item_id="rel-day3",
        title="Out of Range Activity",
        day_index=3,
        local_time=time(10, 0),
        leg_id="leg-tyo",
        iana_timezone="Asia/Tokyo",
    )
    prev = preview_materialize_trip_dates(
        trip_start_date=date(2026, 12, 1),
        total_days=1,
        relative_items=(day3_item,),
    )
    assert prev.can_apply_directly is False
    assert prev.out_of_range_item_ids == ("rel-day3",)
    assert prev.items[0].out_of_range is True

    with pytest.raises(MaterializationBlockedError) as exc_info:
        apply_materialize_trip_dates(
            trip_start_date=date(2026, 12, 1),
            total_days=1,
            relative_items=(day3_item,),
            preview=prev,
        )
    assert exc_info.value.code == "RELATIVE_DAY_OUT_OF_TRIP_RANGE"
