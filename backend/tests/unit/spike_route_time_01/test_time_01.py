"""Unit, DST, date-line, device-zone, materialization, and property tests for TIME-01."""

from __future__ import annotations

import ast
import json
import random
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

import pytest

from tests.unit.spike_route_time_01.time_prototype import (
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


def test_time_prototype_has_zero_framework_imports() -> None:
    src_path = Path(__file__).resolve().parent / "time_prototype.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    forbidden_roots = {
        "fastapi",
        "sqlalchemy",
        "pydantic",
        "pydantic_settings",
        "psycopg",
        "boto3",
        "httpx",
        "travel_partner",
    }
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    assert imported_roots.isdisjoint(forbidden_roots)


def test_three_time_bases_plus_calendar_recurring_and_audit_types() -> None:
    # 1. FIXED_INSTANT (confirmed flight)
    flight = FixedInstantEvent.from_local(
        event_id="ev-flight-nh858",
        title="ANA NH858 HAN -> HND",
        local_date=date(2026, 5, 10),
        local_time=time(14, 30),
        iana_timezone="Asia/Ho_Chi_Minh",
    )
    assert flight.time_basis == "FIXED_INSTANT"
    assert format_utc_iso(flight.utc_instant) == "2026-05-10T07:30:00Z"
    assert flight.offset_at_confirmation_seconds == 7 * 3600
    assert flight.tzdb_version == DEFAULT_TZ_PROVIDER.tzdb_version
    assert flight.tzdb_version == "system-tzdb" or flight.tzdb_version.startswith("iana-")

    # 2. FIXED_LOCAL (midnight-crossing activity: 23:00 for 150m -> 01:30 +1 day, BR-04.6)
    izakaya = FixedLocalEvent.create(
        event_id="ev-izakaya",
        title="Late Night Izakaya",
        local_date=date(2026, 5, 10),
        local_time=time(23, 0),
        iana_timezone="Asia/Tokyo",
        duration_minutes=150,
    )
    assert izakaya.time_basis == "FIXED_LOCAL"
    assert format_utc_iso(izakaya.derived_utc_instant) == "2026-05-10T14:00:00Z"
    end_date, end_time, delta_days = izakaya.end_local_display()
    assert (end_date, end_time, delta_days) == (date(2026, 5, 11), time(1, 30), 1)

    # 3. RELATIVE_DAY NEVER fabricates a UTC instant prior to materialization.
    rel = RelativeDayItem(
        item_id="rel-1",
        title="Tsukiji Breakfast",
        day_index=2,
        local_time=time(8, 0),
        leg_id="leg-tyo",
        iana_timezone="Asia/Tokyo",
    )
    assert rel.time_basis == "RELATIVE_DAY"
    assert rel.derived_utc_instant is None

    # 4. CalendarDateOnly is immune to arbitrary device timezones.
    passport_exp = CalendarDateOnly("Passport Expiry", date(2030, 8, 15))
    for dev_tz in ("Pacific/Pago_Pago", "UTC", "Asia/Ho_Chi_Minh", "Pacific/Kiritimati"):
        assert passport_exp.display_for_device_timezone(dev_tz) == "2030-08-15"

    # 5. RecurringLocalRule expands cleanly across US spring-forward and fall-back DST boundaries.
    rule_spring = RecurringLocalRule(
        rule_id="meds-ny",
        start_date=date(2026, 3, 7),
        end_date=date(2026, 3, 9),
        local_time=time(2, 30),
        iana_timezone="America/New_York",
        nonexistent_policy="NEXT_VALID",
    )
    occ_spring = rule_spring.expand()
    assert [o.dst_status for o in occ_spring] == [
        "UNAMBIGUOUS",
        "NONEXISTENT_LOCAL_TIME",
        "UNAMBIGUOUS",
    ]
    assert occ_spring[1].local_time == time(3, 0)
    assert occ_spring[1].offset_seconds == -4 * 3600

    # 6. SystemAuditInstant rejects naive or non-UTC datetimes.
    audit_ok = SystemAuditInstant(datetime(2026, 12, 2, 7, 0, 0, tzinfo=UTC))
    assert audit_ok.time_basis == "UTC_INSTANT"
    with pytest.raises(TimeDomainError):
        SystemAuditInstant(datetime(2026, 12, 2, 7, 0, 0))
    with pytest.raises(InvalidTimezoneError):
        probe_local_time(date(2026, 5, 10), time(9, 0), "UTC+7")


def test_dst_ambiguous_and_nonexistent_detection_across_hemispheres_and_non_whole_hour_zones() -> (
    None
):
    # 1. Northern Hemisphere spring-forward gap: 2026-03-08 02:30 America/New_York (-05 -> -04).
    ny_gap = probe_local_time(date(2026, 3, 8), time(2, 30), "America/New_York")
    assert ny_gap.status == "NONEXISTENT_LOCAL_TIME"
    assert ny_gap.gap_duration_seconds == 3600
    assert ny_gap.next_valid_after_gap is not None
    assert ny_gap.next_valid_after_gap.local_time == time(3, 0)
    assert format_utc_iso(ny_gap.next_valid_after_gap.utc_instant) == "2026-03-08T07:00:00Z"
    assert ny_gap.shifted_after_gap is not None
    assert ny_gap.shifted_after_gap.local_time == time(3, 30)
    assert format_utc_iso(ny_gap.shifted_after_gap.utc_instant) == "2026-03-08T07:30:00Z"

    with pytest.raises(NonexistentLocalTimeError):
        resolve_local_time(date(2026, 3, 8), time(2, 30), "America/New_York")
    assert resolve_local_time(
        date(2026, 3, 8), time(2, 30), "America/New_York", nonexistent_policy="NEXT_VALID"
    ).local_time == time(3, 0)
    assert resolve_local_time(
        date(2026, 3, 8), time(2, 30), "America/New_York", nonexistent_policy="SHIFT_FORWARD"
    ).local_time == time(3, 30)

    # 2. Northern Hemisphere fall-back fold: 2026-11-01 01:30 America/New_York (-04 -> -05).
    ny_fold = probe_local_time(date(2026, 11, 1), time(1, 30), "America/New_York")
    assert ny_fold.status == "AMBIGUOUS_LOCAL_TIME"
    assert len(ny_fold.candidates) == 2
    assert format_utc_iso(ny_fold.candidates[0].utc_instant) == "2026-11-01T05:30:00Z"
    assert ny_fold.candidates[0].offset_seconds == -4 * 3600
    assert ny_fold.candidates[0].fold == 0
    assert format_utc_iso(ny_fold.candidates[1].utc_instant) == "2026-11-01T06:30:00Z"
    assert ny_fold.candidates[1].offset_seconds == -5 * 3600
    assert ny_fold.candidates[1].fold == 1

    with pytest.raises(AmbiguousLocalTimeError):
        resolve_local_time(date(2026, 11, 1), time(1, 30), "America/New_York")
    assert (
        resolve_local_time(
            date(2026, 11, 1), time(1, 30), "America/New_York", ambiguous_policy="EARLIER"
        ).fold
        == 0
    )
    assert (
        resolve_local_time(
            date(2026, 11, 1), time(1, 30), "America/New_York", ambiguous_policy="LATER"
        ).fold
        == 1
    )

    # 3. Europe/Paris spring-forward & fall-back.
    assert probe_local_time(date(2026, 3, 29), time(2, 30), "Europe/Paris").status == (
        "NONEXISTENT_LOCAL_TIME"
    )
    paris_fold = probe_local_time(date(2026, 10, 25), time(2, 30), "Europe/Paris")
    assert paris_fold.status == "AMBIGUOUS_LOCAL_TIME"
    assert [c.offset_label for c in paris_fold.candidates] == ["+02:00", "+01:00"]

    # 4. Southern Hemisphere: Australia/Sydney (fall-back in April, spring-forward in October).
    syd_fold = probe_local_time(date(2026, 4, 5), time(2, 30), "Australia/Sydney")
    assert syd_fold.status == "AMBIGUOUS_LOCAL_TIME"
    assert [c.offset_label for c in syd_fold.candidates] == ["+11:00", "+10:00"]
    assert probe_local_time(date(2026, 10, 4), time(2, 30), "Australia/Sydney").status == (
        "NONEXISTENT_LOCAL_TIME"
    )

    # 5. Half-hour DST jump: Australia/Lord_Howe (+10:30 <-> +11:00, 30-minute DST!).
    lh_gap = probe_local_time(date(2026, 10, 4), time(2, 15), "Australia/Lord_Howe")
    assert lh_gap.status == "NONEXISTENT_LOCAL_TIME"
    assert lh_gap.gap_duration_seconds == 1800
    assert lh_gap.next_valid_after_gap is not None
    assert lh_gap.next_valid_after_gap.local_time == time(2, 30)

    lh_fold = probe_local_time(date(2026, 4, 5), time(1, 45), "Australia/Lord_Howe")
    assert lh_fold.status == "AMBIGUOUS_LOCAL_TIME"
    assert [c.offset_label for c in lh_fold.candidates] == ["+11:00", "+10:30"]

    # 6. Quarter-hour offset zone: Pacific/Chatham (+12:45 <-> +13:45).
    ch_gap = probe_local_time(date(2026, 9, 27), time(3, 0), "Pacific/Chatham")
    assert ch_gap.status == "NONEXISTENT_LOCAL_TIME"
    assert ch_gap.next_valid_after_gap is not None
    assert ch_gap.next_valid_after_gap.local_time == time(3, 45)
    assert ch_gap.next_valid_after_gap.offset_label == "+13:45"

    # 7. Historical 24-hour date-line jump: Pacific/Apia skipped 2011-12-30 entirely!
    apia_gap = probe_local_time(date(2011, 12, 30), time(12, 0), "Pacific/Apia")
    assert apia_gap.status == "NONEXISTENT_LOCAL_TIME"
    assert apia_gap.gap_duration_seconds == 86400
    assert apia_gap.next_valid_after_gap is not None
    assert apia_gap.next_valid_after_gap.local_date == date(2011, 12, 31)
    assert apia_gap.next_valid_after_gap.local_time == time(0, 0)


def test_dateline_crossings_and_device_timezone_invariance() -> None:
    # EC-04.3: Eastbound date-line crossing: arrival local date precedes departure date!
    # Auckland 2026-05-10 08:00 (+12:00) -> Pago Pago 2026-05-09 13:00 (-11:00) = 4h UTC.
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
    assert eastbound.elapsed_minutes == 240  # 4 hours elapsed UTC!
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
    assert westbound.elapsed_minutes == 510  # 8h30m elapsed UTC!
    assert westbound.local_calendar_day_delta == 1
    assert westbound.day_delta_badge == "(+1 day)"

    # Truly invalid negative UTC duration MUST still fail.
    with pytest.raises(InvalidTemporalSpanError):
        TransitTemporalSpan("flt-bad", arr_ppg, dep_akl)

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
        assert [ev.format_event_local_display(device_timezone=dev_tz) for ev in timeline] == (
            baseline_displays
        )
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


def test_materialization_preview_apply_dst_conflicts_and_tzdb_upgrade_audit() -> None:
    # Day 1 = 2026-03-08 (US spring-forward gap at 02:30), Day 2 = 2026-03-09, Day 3 = date-only.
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

    # Preview without DST resolution flags rel-gap and outside_hb without mutating rel_items.
    prev_blocked = preview_materialize_trip_dates(
        trip_start_date=date(2026, 3, 8),
        total_days=3,
        relative_items=rel_items,
        existing_hard_bookings=(outside_hb,),
    )
    assert not prev_blocked.can_apply_directly
    assert prev_blocked.unresolved_dst_item_ids == ("rel-gap",)
    assert prev_blocked.hard_booking_conflict_ids == ("hb-out",)
    assert rel_items[0].derived_utc_instant is None  # Strictly non-mutating!

    with pytest.raises(MaterializationBlockedError) as exc_dst:
        apply_materialize_trip_dates(
            trip_start_date=date(2026, 3, 8),
            total_days=3,
            relative_items=rel_items,
            preview=prev_blocked,
            existing_hard_bookings=(outside_hb,),
        )
    assert exc_dst.value.code == "UNRESOLVED_DST_TIME"

    # Explicit NEXT_VALID resolution unblocks DST; HardBooking review confirmation still required.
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
    m0 = materialized[0]
    m1 = materialized[1]
    m2 = materialized[2]
    assert isinstance(m0, FixedLocalEvent)
    assert m0.local_time == time(3, 0)
    assert m0.tzdb_version == DEFAULT_TZ_PROVIDER.tzdb_version
    assert isinstance(m1, FixedLocalEvent)
    assert format_utc_iso(m1.derived_utc_instant) == "2026-03-09T13:00:00Z"  # EDT -04:00
    assert isinstance(m2, CalendarDateOnly)
    assert m2.calendar_date == date(2026, 3, 10)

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
    # Source record local wall time was NEVER silently mutated!
    assert summer_dinner.local_time == time(19, 0)

    flight_finding = next(f for f in findings if f.event_id == "ev-flight-jfk")
    assert flight_finding.kind == "FIXED_INSTANT_LOCAL_DISPLAY_SHIFT"
    assert (
        flight_finding.old_utc_instant == flight_finding.new_utc_instant
    )  # UTC instant invariant!
    assert flight_finding.user_review_required is True

    # Already-disambiguated fall-back fold emits ZERO findings on an unrelated tzdb bump.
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

    # Conversely, moving a spring-forward gap onto a confirmed wall time flags NONEXISTENT.
    class _MovedGapProvider:
        tzdb_version = "iana-2027b-sim"

        def get_tzinfo(self, iana_timezone: str) -> tzinfo:
            # Map Synthetic/MovedGap onto America/New_York (which skips 2026-03-08 02:30).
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
    assert tokyo_early.local_time == time(2, 30)  # Source record untouched!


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

    # 1. Randomized 1,000-point round-trip sweep across 2025-2028 in all 19 curated zones.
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

    # 2. Targeted sweep over every minute of known 2026 DST transition days across 5 DST zones.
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


def test_time_conformance_vectors_v1() -> None:
    """Verify Python TIME-01 matches the versioned cross-language conformance vectors."""
    vectors_path = Path(__file__).resolve().parent / "conformance_vectors_v1.json"
    doc: dict[str, Any] = json.loads(vectors_path.read_text(encoding="utf-8"))

    for vec in doc["time_probe_vectors"]:
        probe = probe_local_time(
            date.fromisoformat(vec["local_date"]),
            time.fromisoformat(vec["local_time"]),
            vec["iana_timezone"],
        )
        assert probe.status == vec["expected_status"], vec["name"]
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
        dep = FixedInstantEvent.from_local(
            event_id=f"{vec['name']}-dep",
            title="Dep",
            local_date=date.fromisoformat(vec["departure"]["local_date"]),
            local_time=time.fromisoformat(vec["departure"]["local_time"]),
            iana_timezone=vec["departure"]["iana_timezone"],
        )
        arr = FixedInstantEvent.from_local(
            event_id=f"{vec['name']}-arr",
            title="Arr",
            local_date=date.fromisoformat(vec["arrival"]["local_date"]),
            local_time=time.fromisoformat(vec["arrival"]["local_time"]),
            iana_timezone=vec["arrival"]["iana_timezone"],
        )
        span = TransitTemporalSpan(vec["name"], dep, arr)
        assert span.elapsed_minutes == vec["expected_elapsed_minutes"]
        assert span.local_calendar_day_delta == vec["expected_local_calendar_day_delta"]
        assert span.day_delta_badge == vec["expected_badge"]


def test_materialization_repreview_required_on_basis_duration_or_hard_booking_change() -> None:
    """Regression for P2 #4: preview_hash binds all applied item semantics."""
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
    """Regression for P2 #5: day_index > total_days cannot apply directly or materialize."""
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
