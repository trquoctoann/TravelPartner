"""Production unit and conformance tests for R1.1-B1 Temporal / TIME-01 domain kernel."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from travel_partner.modules.itinerary.domain.temporal import (
    AmbiguousLocalTimeError,
    CalendarDateOnly,
    FixedInstantEvent,
    FixedLocalEvent,
    InvalidTimezoneError,
    LocalTimeResolutionChoice,
    MaterializationBlockedError,
    NonexistentLocalTimeError,
    RecurringLocalRule,
    RelativeDayItem,
    SystemAuditInstant,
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
