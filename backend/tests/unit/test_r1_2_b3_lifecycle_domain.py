"""Pure domain and codec unit tests for R1.2-B3 trip lifecycle, boundaries, and settings."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID, uuid4

import pytest

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredMaterializedEvent,
    StoredScheduleItem,
    StoredTripBoundaryTransit,
    StoredTripLeg,
    StoredTripLodging,
    StoredTripPlan,
)
from travel_partner.modules.sync.application.r1_2_b3_codec import (
    parse_boundaries_preview_request,
    validate_and_canonicalize_b3_command,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType
from travel_partner.modules.trips.domain.entities import (
    DEFAULT_ALERT_SETTINGS,
    LIFECYCLE_RULE_SET_VERSION,
    TRIP_V1_SYNC_KEYS,
    Trip,
    TripMode,
    TripStatus,
    canonicalize_alert_settings,
    project_trip_sync_payload,
)
from travel_partner.modules.trips.domain.lifecycle import (
    apply_warning_settings_patch,
    build_warning_settings_from_trip,
    compute_boundaries_impact,
    compute_cancel_impact,
    validate_manual_activate,
    validate_manual_complete,
    validate_trip_archive,
    validate_trip_cancel_state,
    validate_trip_restore,
)


def _make_trip(
    *,
    status: TripStatus = TripStatus.PLANNING,
    previous_status: TripStatus | None = None,
    start_at_utc: datetime | None = datetime(2026, 8, 10, 0, 0, 0, tzinfo=UTC),
    end_at_utc: datetime | None = datetime(2026, 8, 15, 23, 59, 59, tzinfo=UTC),
    start_timezone: str | None = "Asia/Bangkok",
    end_timezone: str | None = "Asia/Tokyo",
    deleted_at: datetime | None = None,
    version: int = 3,
    alert_settings: dict[str, object] | None = None,
) -> Trip:
    now = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
    return Trip(
        id=uuid4(),
        scope_id=f"trip:{uuid4()}",
        owner_account_id=uuid4(),
        title="Tokyo & Kyoto Solo",
        destination_summary="Japan",
        notes="",
        mode=TripMode.SOLO,
        status=status,
        previous_status=previous_status,
        base_currency="JPY",
        currency_registry_version="iso4217-v1",
        expected_travelers=1,
        start_timezone=start_timezone,
        end_timezone=end_timezone,
        start_at_utc=start_at_utc,
        end_at_utc=end_at_utc,
        alert_settings=(
            alert_settings if alert_settings is not None else canonicalize_alert_settings(None)
        ),
        version=version,
        deleted_at=deleted_at,
        created_at=now,
        updated_at=now,
    )


def _make_plan(
    trip: Trip,
    *,
    legs: tuple[StoredTripLeg, ...] = (),
    boundary_transits: tuple[StoredTripBoundaryTransit, ...] = (),
    materialized_events: tuple[StoredMaterializedEvent, ...] = (),
) -> StoredTripPlan:
    now = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
    plan_id = uuid4()
    eff_legs = legs or (
        StoredTripLeg(
            id=uuid4(),
            plan_id=plan_id,
            leg_key="leg-tokyo",
            position=0,
            city_code="TYO",
            country_code="JP",
            timezone="Asia/Tokyo",
            nights=5,
            start_day=1,
            end_day=6,
            started=False,
            estimated_minor=None,
            source_stop_key=None,
            transport_settings_json={},
        ),
    )
    return StoredTripPlan(
        id=plan_id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        plan_revision=2,
        plan_revision_id=f"{plan_id}-rev-2",
        rule_set_version="route-rules/v1",
        total_days=6,
        expected_travelers=1,
        start_boundary=None,
        end_boundary=None,
        day_budget_contexts=(),
        wishlist_place_ids=(),
        bookings=(),
        schedule_items=(),
        source_candidate_route_id=None,
        created_at=now,
        updated_at=now,
        legs=eff_legs,
        inter_leg_transits=(),
        boundary_transits=boundary_transits,
        day_trips=(),
        needs_review=(),
        materialized_events=materialized_events,
    )


def _make_booking(
    trip: Trip,
    plan_id: UUID,
    *,
    booking_key: str,
    title: str,
    target_kind: Literal["LEG", "TRANSIT", "BOUNDARY_TRANSIT", "DAY_TRIP"] = "LEG",
    target_id: str = "leg-tokyo",
    scheduled_day: int | None = 5,
    status: Literal["ACTIVE", "NEEDS_REVIEW", "CANCELLED"] = "ACTIVE",
    time_basis: Literal["FIXED_INSTANT", "FIXED_LOCAL", "RELATIVE_DAY"] = "FIXED_INSTANT",
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    local_date: date | None = None,
    local_time: time | None = None,
    iana_timezone: str | None = "Asia/Tokyo",
    duration_minutes: int | None = 60,
    converted_trip_minor: int | None = None,
    now: datetime = datetime(2026, 8, 11, 12, 0, 0, tzinfo=UTC),
) -> StoredBooking:
    return StoredBooking(
        id=uuid4(),
        trip_id=trip.id,
        plan_id=plan_id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        booking_key=booking_key,
        title=title,
        is_hard_booking=True,
        target_kind=target_kind,
        target_id=target_id,
        scheduled_day=scheduled_day,
        status=status,
        time_basis=time_basis,
        start_utc=start_utc,
        end_utc=end_utc,
        local_date=local_date,
        local_time=local_time,
        iana_timezone=iana_timezone,
        offset_seconds=32400 if iana_timezone == "Asia/Tokyo" else None,
        fold=0 if local_date is not None else None,
        ambiguous_policy=None,
        nonexistent_policy=None,
        tzdb_version="2026a" if start_utc is not None else None,
        duration_minutes=duration_minutes,
        check_in_buffer_minutes=0,
        provider_name="Provider",
        confirmation_ref_redacted=None,
        confirmation_ref_encrypted_or_redacted=None,
        source_amount_minor=converted_trip_minor,
        source_currency="JPY" if converted_trip_minor is not None else None,
        converted_trip_minor=converted_trip_minor,
        trip_currency="JPY" if converted_trip_minor is not None else None,
        fx_snapshot_id=None,
        linked_estimate_key=None,
        free_cancellation_deadline_utc=None,
        place_id=None,
        notes="",
        sort_order=0,
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )


def test_b3_codec_strict_validation_and_bool_as_int_rejection() -> None:
    eid = uuid4()
    # 1. trip.activate accepts only empty payload (forbids unknown/extra fields)
    act = validate_and_canonicalize_b3_command(
        command_type=SyncCommandType.TRIP_ACTIVATE,
        entity_id=eid,
        base_version=2,
        raw_payload={},
    )
    assert act["base_version"] == 2
    assert act["rule_set_version"] == LIFECYCLE_RULE_SET_VERSION

    with pytest.raises(AppError) as exc_unknown:
        validate_and_canonicalize_b3_command(
            command_type=SyncCommandType.TRIP_ACTIVATE,
            entity_id=eid,
            base_version=2,
            raw_payload={"extra": 1},
        )
    assert exc_unknown.value.code == ErrorCode.VALIDATION_ERROR

    # 2. trip.complete requires confirm_complete=True (rejects missing/false)
    with pytest.raises(AppError) as exc_false:
        validate_and_canonicalize_b3_command(
            command_type=SyncCommandType.TRIP_COMPLETE,
            entity_id=eid,
            base_version=3,
            raw_payload={},
        )
    assert exc_false.value.code == ErrorCode.VALIDATION_ERROR
    comp = validate_and_canonicalize_b3_command(
        command_type=SyncCommandType.TRIP_COMPLETE,
        entity_id=eid,
        base_version=3,
        raw_payload={"confirm_complete": True},
    )
    assert comp["confirm_complete"] is True

    # 3. trip.archive accepts only empty payload
    arch = validate_and_canonicalize_b3_command(
        command_type=SyncCommandType.TRIP_ARCHIVE,
        entity_id=eid,
        base_version=4,
        raw_payload={},
    )
    assert arch["base_version"] == 4
    with pytest.raises(AppError):
        validate_and_canonicalize_b3_command(
            command_type=SyncCommandType.TRIP_ARCHIVE,
            entity_id=eid,
            base_version=4,
            raw_payload={"reason": "x"},
        )

    # 4. trip.restore requires explicit restore_kind (ARCHIVE or TRASH)
    for kind in ("ARCHIVE", "TRASH"):
        res = validate_and_canonicalize_b3_command(
            command_type=SyncCommandType.TRIP_RESTORE,
            entity_id=eid,
            base_version=5,
            raw_payload={"restore_kind": kind},
        )
        assert res["restore_kind"] == kind
    for bad in ({}, {"restore_kind": "AUTO"}):
        with pytest.raises(AppError):
            validate_and_canonicalize_b3_command(
                command_type=SyncCommandType.TRIP_RESTORE,
                entity_id=eid,
                base_version=5,
                raw_payload=bad,
            )

    # 5. trip.settings.update rejects bool-as-int, empty patch, and reset+field override
    for bad_set in (
        {},
        {"long_travel_minutes": True},
        {"continuous_density_hours": False},
        {"reset_to_defaults": True, "long_travel_minutes": 45},
    ):
        with pytest.raises(AppError):
            validate_and_canonicalize_b3_command(
                command_type=SyncCommandType.TRIP_SETTINGS_UPDATE,
                entity_id=eid,
                base_version=6,
                raw_payload=bad_set,
            )
    reset_ok = validate_and_canonicalize_b3_command(
        command_type=SyncCommandType.TRIP_SETTINGS_UPDATE,
        entity_id=eid,
        base_version=6,
        raw_payload={"reset_to_defaults": True},
    )
    assert reset_ok["reset_to_defaults"] is True

    # 6. Boundaries preview requires at least one boundary field
    with pytest.raises(AppError):
        parse_boundaries_preview_request({})
    parsed, provided = parse_boundaries_preview_request(
        {"end_at_utc": "2026-08-18T12:00:00Z", "end_timezone": "Asia/Tokyo"}
    )
    assert provided == {"end_at_utc", "end_timezone"}
    assert parsed["end_at_utc"] == "2026-08-18T12:00:00Z"
    assert parsed["end_timezone"] == "Asia/Tokyo"


def test_b3_manual_activation_exact_24h_boundary_and_state_matrix() -> None:
    start = datetime(2026, 8, 10, 10, 0, 0, tzinfo=UTC)
    end = datetime(2026, 8, 15, 10, 0, 0, tzinfo=UTC)
    trip = _make_trip(status=TripStatus.PLANNING, start_at_utc=start, end_at_utc=end)

    # Exact equality (now == start - 24h) is ALLOWED
    validate_manual_activate(trip, now=start - timedelta(hours=24))
    validate_manual_activate(trip, now=start - timedelta(hours=1))
    validate_manual_activate(trip, now=start + timedelta(hours=2))

    # 1 second before the 24h window is REJECTED
    with pytest.raises(AppError) as exc_early:
        validate_manual_activate(trip, now=start - timedelta(hours=24, seconds=1))
    assert exc_early.value.code == ErrorCode.VALIDATION_ERROR
    assert exc_early.value.extensions is not None
    assert "ACTIVATION_WINDOW_NOT_OPEN" in exc_early.value.extensions["blocking_reasons"]

    # Elapsed end (now == end or now > end) cannot be activated
    for bad_now in (end, end + timedelta(seconds=1)):
        with pytest.raises(AppError) as exc_elapsed:
            validate_manual_activate(trip, now=bad_now)
        assert exc_elapsed.value.extensions is not None
        assert "TRIP_END_ALREADY_ELAPSED" in exc_elapsed.value.extensions["blocking_reasons"]

    # Missing dates or timezones rejected
    for missing_kw in (
        {"start_at_utc": None},
        {"end_at_utc": None},
        {"start_timezone": None},
        {"end_timezone": None},
    ):
        incomplete = _make_trip(status=TripStatus.PLANNING, **missing_kw)  # type: ignore[arg-type]
        with pytest.raises(AppError) as exc_miss:
            validate_manual_activate(incomplete, now=start)
        assert exc_miss.value.extensions is not None
        assert "TRIP_DATES_REQUIRED_FOR_ACTIVATION" in exc_miss.value.extensions["blocking_reasons"]

    # Non-PLANNING states (including terminal states) never reactivate
    for st in (
        TripStatus.EXPLORING,
        TripStatus.ACTIVE,
        TripStatus.COMPLETED,
        TripStatus.CANCELLED,
        TripStatus.ARCHIVED,
    ):
        t = _make_trip(status=st, start_at_utc=start, end_at_utc=end)
        with pytest.raises(AppError) as exc_st:
            validate_manual_activate(t, now=start)
        assert exc_st.value.extensions is not None
        assert "INVALID_STATE_TRANSITION" in exc_st.value.extensions["blocking_reasons"]


def test_b3_complete_cancel_archive_and_explicit_restore_matrix() -> None:
    now = datetime(2026, 8, 12, 12, 0, 0, tzinfo=UTC)

    # Complete: ACTIVE only + confirm_complete=True
    validate_manual_complete(_make_trip(status=TripStatus.ACTIVE), confirm_complete=True)
    with pytest.raises(AppError):
        validate_manual_complete(_make_trip(status=TripStatus.ACTIVE), confirm_complete=False)
    for st in (
        TripStatus.EXPLORING,
        TripStatus.PLANNING,
        TripStatus.COMPLETED,
        TripStatus.CANCELLED,
        TripStatus.ARCHIVED,
    ):
        with pytest.raises(AppError):
            validate_manual_complete(_make_trip(status=st), confirm_complete=True)

    # Cancel: EXPLORING/PLANNING/ACTIVE only
    for st in (TripStatus.EXPLORING, TripStatus.PLANNING, TripStatus.ACTIVE):
        validate_trip_cancel_state(_make_trip(status=st))
    for st in (TripStatus.COMPLETED, TripStatus.CANCELLED, TripStatus.ARCHIVED):
        with pytest.raises(AppError):
            validate_trip_cancel_state(_make_trip(status=st))

    # Archive: COMPLETED/CANCELLED only
    for st in (TripStatus.COMPLETED, TripStatus.CANCELLED):
        validate_trip_archive(_make_trip(status=st))
    for st in (TripStatus.EXPLORING, TripStatus.PLANNING, TripStatus.ACTIVE, TripStatus.ARCHIVED):
        with pytest.raises(AppError):
            validate_trip_archive(_make_trip(status=st))

    # ARCHIVE restore: exact previous_status or fail-closed
    assert validate_trip_restore(
        _make_trip(status=TripStatus.ARCHIVED, previous_status=TripStatus.COMPLETED),
        restore_kind="ARCHIVE",
        now=now,
    ) == (TripStatus.COMPLETED, None)
    assert validate_trip_restore(
        _make_trip(status=TripStatus.ARCHIVED, previous_status=TripStatus.CANCELLED),
        restore_kind="ARCHIVE",
        now=now,
    ) == (TripStatus.CANCELLED, None)
    with pytest.raises(AppError) as exc_null_prev:
        validate_trip_restore(
            _make_trip(status=TripStatus.ARCHIVED, previous_status=None),
            restore_kind="ARCHIVE",
            now=now,
        )
    assert exc_null_prev.value.extensions is not None
    assert "MISSING_ARCHIVE_PREVIOUS_STATUS" in exc_null_prev.value.extensions["blocking_reasons"]

    with pytest.raises(AppError) as exc_mismatch:
        validate_trip_restore(
            _make_trip(status=TripStatus.PLANNING, deleted_at=now - timedelta(days=1)),
            restore_kind="ARCHIVE",
            now=now,
        )
    assert exc_mismatch.value.extensions is not None
    assert "RESTORE_KIND_MISMATCH" in exc_mismatch.value.extensions["blocking_reasons"]

    # TRASH restore: strictly before deleted_at + 30 days
    deleted_at = datetime(2026, 8, 1, 10, 0, 0, tzinfo=UTC)
    trashed = _make_trip(status=TripStatus.PLANNING, deleted_at=deleted_at)
    assert validate_trip_restore(
        trashed,
        restore_kind="TRASH",
        now=deleted_at + timedelta(days=30) - timedelta(seconds=1),
    ) == (TripStatus.PLANNING, None)
    for expired_now in (
        deleted_at + timedelta(days=30),
        deleted_at + timedelta(days=30, seconds=1),
    ):
        with pytest.raises(AppError) as exc_exp:
            validate_trip_restore(trashed, restore_kind="TRASH", now=expired_now)
        assert exc_exp.value.extensions is not None
        assert "TRASH_RETENTION_WINDOW_EXPIRED" in exc_exp.value.extensions["blocking_reasons"]

    with pytest.raises(AppError) as exc_not_del:
        validate_trip_restore(
            _make_trip(status=TripStatus.ARCHIVED, previous_status=TripStatus.COMPLETED),
            restore_kind="TRASH",
            now=now,
        )
    assert exc_not_del.value.extensions is not None
    assert "RESTORE_KIND_MISMATCH" in exc_not_del.value.extensions["blocking_reasons"]


def test_b3_warning_settings_ranges_patch_reset_and_projection() -> None:
    defaults = canonicalize_alert_settings(None)
    assert defaults == DEFAULT_ALERT_SETTINGS
    patched, changed = apply_warning_settings_patch(
        defaults,
        patch={
            "long_travel_minutes": 15,
            "continuous_density_hours": 12,
            "backtracking_enabled": False,
        },
    )
    assert set(changed) == {
        "long_travel_minutes",
        "continuous_density_hours",
        "backtracking_enabled",
    }
    assert patched["long_travel_minutes"] == 15
    assert patched["continuous_density_hours"] == 12
    assert patched["backtracking_enabled"] is False
    assert patched["missing_meal_enabled"] is True

    trip = _make_trip(alert_settings=patched)
    b1_ws = build_warning_settings_from_trip(trip)
    assert b1_ws.long_travel_minutes == 15
    assert b1_ws.continuous_density_hours == 12
    assert b1_ws.backtracking_enabled is False

    reset, _ = apply_warning_settings_patch(patched, patch={}, reset_to_defaults=True)
    assert reset == DEFAULT_ALERT_SETTINGS

    for bad_patch in (
        {"long_travel_minutes": 14},
        {"long_travel_minutes": 301},
        {"continuous_density_hours": 1},
        {"continuous_density_hours": 13},
    ):
        with pytest.raises(AppError):
            apply_warning_settings_patch(defaults, patch=bad_patch)

    v3_dto = trip.to_v3_sync_dto()
    v1_dto = trip.to_sync_dto(protocol_version=1)
    v2_dto = trip.to_sync_dto(protocol_version=2)
    assert set(v1_dto.keys()) == TRIP_V1_SYNC_KEYS
    assert set(v2_dto.keys()) == TRIP_V1_SYNC_KEYS
    assert set(v3_dto.keys()) == TRIP_V1_SYNC_KEYS | {"previous_status", "alert_settings"}
    assert project_trip_sync_payload(v3_dto, protocol_version=2) == v2_dto
    assert project_trip_sync_payload(v3_dto, protocol_version=3) == v3_dto


def test_b3_active_boundaries_exact_seconds_parked_needs_review_and_exceptions() -> None:
    now = datetime(2026, 8, 11, 12, 0, 0, tzinfo=UTC)
    orig_start = datetime(2026, 8, 10, 0, 0, 0, tzinfo=UTC)
    orig_end = datetime(2026, 8, 15, 14, 59, 59, tzinfo=UTC)
    trip = _make_trip(
        status=TripStatus.ACTIVE,
        start_at_utc=orig_start,
        end_at_utc=orig_end,
        start_timezone="Asia/Bangkok",
        end_timezone="Asia/Tokyo",
    )
    plan = _make_plan(
        trip,
        boundary_transits=(
            StoredTripBoundaryTransit(
                id=uuid4(),
                plan_id=uuid4(),
                boundary_key="bt-start",
                boundary_kind="START",
                from_location_code="BKK",
                to_location_code="HND",
                leg_key="leg-tokyo",
                status="SPECIFIED",
                options=(),
                selected_option_id=None,
                departure_day=1,
            ),
        ),
    )

    # 1. Changing ACTIVE start_at_utc or start_timezone is blocked
    imp_start = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=datetime(2026, 8, 10, 0, 0, 1, tzinfo=UTC),
        new_end_at_utc=orig_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert not imp_start.can_apply
    assert "ACTIVE_TRIP_START_IMMUTABLE" in imp_start.blocking_reasons

    imp_tz = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=orig_end,
        new_start_timezone="Asia/Tokyo",
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert not imp_tz.can_apply
    assert "ACTIVE_TRIP_START_IMMUTABLE" in imp_tz.blocking_reasons

    # 2. Valid end extension succeeds
    imp_ext = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=datetime(2026, 8, 17, 14, 59, 59, tzinfo=UTC),
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_ext.can_apply
    assert imp_ext.lifecycle_effect == "SCHEDULE_COMPLETED"

    # 3. Exact-second HardBooking shortening check: booking ends at 2026-08-14T15:00:01Z
    hb_exact = _make_booking(
        trip,
        plan.id,
        booking_key="bk-exact",
        title="Shinkansen Reserved",
        start_utc=datetime(2026, 8, 14, 14, 0, 0, tzinfo=UTC),
        end_utc=datetime(2026, 8, 14, 15, 0, 1, tzinfo=UTC),
        local_date=date(2026, 8, 14),
        local_time=time(23, 0, 0),
        converted_trip_minor=14000,
        now=now,
    )
    imp_short_block = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(hb_exact,),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=datetime(2026, 8, 14, 15, 0, 0, tzinfo=UTC),
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert not imp_short_block.can_apply
    assert "ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING" in imp_short_block.blocking_reasons
    assert str(hb_exact.id) in imp_short_block.protected_hard_booking_ids

    imp_short_ok = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(hb_exact,),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=datetime(2026, 8, 14, 15, 0, 1, tzinfo=UTC),
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_short_ok.can_apply

    # 4. Parked/detached NEEDS_REVIEW HardBooking (no dates/day at all) blocks ACTIVE shortening!
    hb_parked = _make_booking(
        trip,
        plan.id,
        booking_key="bk-parked",
        title="Detached Hard Reservation",
        scheduled_day=None,
        status="NEEDS_REVIEW",
        time_basis="RELATIVE_DAY",
        start_utc=None,
        end_utc=None,
        local_date=None,
        local_time=None,
        iana_timezone=None,
        now=now,
    )
    imp_parked = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(hb_parked,),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=datetime(2026, 8, 14, 14, 59, 59, tzinfo=UTC),
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert not imp_parked.can_apply
    assert str(hb_parked.id) in imp_parked.protected_hard_booking_ids

    # 5. Settled final-leg lodging next-morning <= 12:00 checkout allowed; 13:00 blocked!
    lodging_bk = _make_booking(
        trip,
        plan.id,
        booking_key="bk-hotel",
        title="Tokyo Final Hotel",
        scheduled_day=4,
        time_basis="FIXED_LOCAL",
        start_utc=datetime(2026, 8, 13, 6, 0, 0, tzinfo=UTC),
        end_utc=datetime(2026, 8, 15, 2, 0, 0, tzinfo=UTC),
        local_date=date(2026, 8, 13),
        local_time=time(15, 0, 0),
        duration_minutes=None,
        now=now,
    )
    lodging_ok = StoredTripLodging(
        id=uuid4(),
        trip_id=trip.id,
        plan_id=plan.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        leg_key="leg-tokyo",
        booking_id=lodging_bk.id,
        name="Tokyo Hotel",
        address="Shinjuku",
        latitude=None,
        longitude=None,
        check_in_local_date=date(2026, 8, 13),
        check_in_local_time=time(15, 0, 0),
        check_out_local_date=date(2026, 8, 15),
        check_out_local_time=time(11, 0, 0),
        iana_timezone="Asia/Tokyo",
        occupants=1,
        estimated_minor=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    imp_lodging_ok = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(lodging_bk,),
        schedule_items=(),
        lodgings=(lodging_ok,),
        new_start_at_utc=orig_start,
        new_end_at_utc=datetime(2026, 8, 14, 14, 59, 59, tzinfo=UTC),
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_lodging_ok.can_apply

    lodging_late = StoredTripLodging(
        id=uuid4(),
        trip_id=trip.id,
        plan_id=plan.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        leg_key="leg-tokyo",
        booking_id=lodging_bk.id,
        name="Tokyo Hotel Late",
        address="Shinjuku",
        latitude=None,
        longitude=None,
        check_in_local_date=date(2026, 8, 13),
        check_in_local_time=time(15, 0, 0),
        check_out_local_date=date(2026, 8, 15),
        check_out_local_time=time(13, 0, 0),
        iana_timezone="Asia/Tokyo",
        occupants=1,
        estimated_minor=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    imp_lodging_late = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(lodging_bk,),
        schedule_items=(),
        lodgings=(lodging_late,),
        new_start_at_utc=orig_start,
        new_end_at_utc=datetime(2026, 8, 14, 14, 59, 59, tzinfo=UTC),
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert not imp_lodging_late.can_apply
    assert str(lodging_bk.id) in imp_lodging_late.protected_hard_booking_ids

    # 6. Early-arrival START boundary transit (12h before PLANNING start) ok; 25h flagged
    planning_trip = _make_trip(
        status=TripStatus.PLANNING,
        start_at_utc=orig_start,
        end_at_utc=orig_end,
    )
    early_bt_bk = _make_booking(
        planning_trip,
        plan.id,
        booking_key="bk-flight-in",
        title="BKK -> HND Overnight Flight",
        target_kind="BOUNDARY_TRANSIT",
        target_id="bt-start",
        scheduled_day=1,
        start_utc=datetime(2026, 8, 9, 12, 0, 0, tzinfo=UTC),
        end_utc=datetime(2026, 8, 9, 18, 0, 0, tzinfo=UTC),
        local_date=date(2026, 8, 9),
        local_time=time(19, 0, 0),
        iana_timezone="Asia/Bangkok",
        duration_minutes=360,
        now=now,
    )
    imp_early_ok = compute_boundaries_impact(
        trip=planning_trip,
        plan=plan,
        bookings=(early_bt_bk,),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=orig_end,
        new_start_timezone=planning_trip.start_timezone,
        new_end_timezone=planning_trip.end_timezone,
        now=now,
    )
    assert imp_early_ok.out_of_range_hard_booking_ids == ()
    assert not imp_early_ok.requires_hard_booking_confirmation

    imp_early_too_far = compute_boundaries_impact(
        trip=planning_trip,
        plan=plan,
        bookings=(early_bt_bk,),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=datetime(2026, 8, 10, 13, 0, 0, tzinfo=UTC),
        new_end_at_utc=orig_end,
        new_start_timezone=planning_trip.start_timezone,
        new_end_timezone=planning_trip.end_timezone,
        now=now,
    )
    assert str(early_bt_bk.id) in imp_early_too_far.out_of_range_hard_booking_ids
    assert imp_early_too_far.requires_hard_booking_confirmation

    # 7. Cancel impact summarizes active reservations & forecast without fabricating Vault
    cancel_imp = compute_cancel_impact(
        trip=trip,
        bookings=(hb_exact,),
        schedule_items=(
            StoredScheduleItem(
                id=uuid4(),
                trip_id=trip.id,
                plan_id=plan.id,
                scope_id=trip.scope_id,
                owner_account_id=trip.owner_account_id,
                item_key="si-1",
                title="Shinkansen",
                kind="SINGLE_PLACE",
                fixity="HARD_BOOKING",
                plan_status="SCHEDULED",
                execution_status="PLANNED",
                leg_key="leg-tokyo",
                day_trip_key=None,
                day_index=5,
                start_minute=600,
                end_minute=660,
                time_basis="FIXED_INSTANT",
                start_utc=hb_exact.start_utc,
                end_utc=hb_exact.end_utc,
                local_date=hb_exact.local_date,
                local_time=hb_exact.local_time,
                iana_timezone="Asia/Tokyo",
                offset_seconds=32400,
                fold=0,
                ambiguous_policy=None,
                nonexistent_policy=None,
                tzdb_version="2026a",
                duration_minutes=60,
                booking_id=hb_exact.id,
                booking_key=hb_exact.booking_key,
                place_id=None,
                legacy_place_key=None,
                is_must_go=False,
                indoor_suitable=True,
                segment_transport=None,
                participants=(),
                notes="",
                sort_order=0,
                child_place_ids=(),
                meals_included=(),
                is_meal=False,
                dismissed_warnings=(),
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            ),
        ),
        checklist_items=(),
        budget=None,
        rule_set_version=LIFECYCLE_RULE_SET_VERSION,
        now=now,
    )
    assert cancel_imp.can_apply is True
    assert len(cancel_imp.active_hard_bookings) == 1
    assert cancel_imp.active_hard_bookings[0].booking_key == "bk-exact"
    assert cancel_imp.confirmed_bookings_total_minor == 14000
    assert cancel_imp.active_schedule_item_count == 1
    assert len(cancel_imp.preview_input_hash) == 64


def test_b3_f2_skipped_or_done_execution_status_never_bypasses_future_hard_booking_guard() -> None:
    """B3-F2 regression: execution-only SKIPPED/DONE must never lift ACTIVE shortening guard."""
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
    orig_start = datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC)
    orig_end = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    shortened_end = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
    trip = _make_trip(status=TripStatus.ACTIVE, start_at_utc=orig_start, end_at_utc=orig_end)
    plan = _make_plan(trip)

    future_hb = _make_booking(
        trip,
        plan.id,
        booking_key="bk-future-hb",
        title="TeamLab Future Ticket",
        scheduled_day=4,
        start_utc=datetime(2026, 12, 18, 1, 0, 0, tzinfo=UTC),
        end_utc=datetime(2026, 12, 18, 2, 0, 0, tzinfo=UTC),
        local_date=date(2026, 12, 18),
        local_time=time(10, 0, 0),
        duration_minutes=60,
        now=now,
    )
    for exec_status in ("SKIPPED", "DONE"):
        linked_si = StoredScheduleItem(
            id=uuid4(),
            trip_id=trip.id,
            plan_id=plan.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            item_key="si-future-hb",
            title="TeamLab Future Ticket",
            kind="SINGLE_PLACE",
            fixity="HARD_BOOKING",
            plan_status="SCHEDULED",
            execution_status=exec_status,
            leg_key="leg-tokyo",
            day_trip_key=None,
            day_index=4,
            start_minute=600,
            end_minute=660,
            time_basis="FIXED_INSTANT",
            start_utc=future_hb.start_utc,
            end_utc=future_hb.end_utc,
            local_date=future_hb.local_date,
            local_time=future_hb.local_time,
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy=None,
            nonexistent_policy=None,
            tzdb_version="2026a",
            duration_minutes=60,
            booking_id=future_hb.id,
            booking_key=future_hb.booking_key,
            place_id=None,
            legacy_place_key=None,
            is_must_go=False,
            indoor_suitable=True,
            segment_transport=None,
            participants=(),
            notes="",
            sort_order=0,
            child_place_ids=(),
            meals_included=(),
            is_meal=False,
            dismissed_warnings=(),
            version=2,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        imp = compute_boundaries_impact(
            trip=trip,
            plan=plan,
            bookings=(future_hb,),
            schedule_items=(linked_si,),
            lodgings=(),
            new_start_at_utc=orig_start,
            new_end_at_utc=shortened_end,
            new_start_timezone=trip.start_timezone,
            new_end_timezone=trip.end_timezone,
            now=now,
        )
        assert not imp.can_apply
        assert "ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING" in imp.blocking_reasons
        assert str(future_hb.id) in imp.protected_hard_booking_ids

        # Unlinked HARD_BOOKING schedule_item in the future must also stay protected!
        unlinked_hb_si = replace(linked_si, booking_id=None, booking_key=None)
        imp_unlinked = compute_boundaries_impact(
            trip=trip,
            plan=plan,
            bookings=(),
            schedule_items=(unlinked_hb_si,),
            lodgings=(),
            new_start_at_utc=orig_start,
            new_end_at_utc=shortened_end,
            new_start_timezone=trip.start_timezone,
            new_end_timezone=trip.end_timezone,
            now=now,
        )
        assert not imp_unlinked.can_apply
        assert "ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING" in imp_unlinked.blocking_reasons
        assert unlinked_hb_si.item_key in imp_unlinked.protected_hard_booking_ids

    # Legitimate control 1: CANCELLED booking allows shortening
    cancelled_hb = replace(future_hb, status="CANCELLED")
    imp_cancelled = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(cancelled_hb,),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=shortened_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_cancelled.can_apply is True
    assert imp_cancelled.protected_hard_booking_ids == ()

    # Legitimate control 2: Completed past booking (end <= now) allows shortening
    past_hb = replace(
        future_hb,
        start_utc=datetime(2026, 12, 16, 1, 0, 0, tzinfo=UTC),
        end_utc=datetime(2026, 12, 16, 2, 0, 0, tzinfo=UTC),
        local_date=date(2026, 12, 16),
    )
    imp_past = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(past_hb,),
        schedule_items=(),
        lodgings=(),
        new_start_at_utc=orig_start,
        new_end_at_utc=shortened_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_past.can_apply is True


def test_b3_f3_ordinary_schedule_item_decision_and_unlinked_lodging_guard() -> None:
    """B3-F3 regression: ordinary items require decision; unlinked lodgings block fail-closed."""
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    orig_start = datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC)
    orig_end = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
    new_start = datetime(2026, 12, 16, 7, 0, 0, tzinfo=UTC)
    trip = _make_trip(status=TripStatus.PLANNING, start_at_utc=orig_start, end_at_utc=orig_end)
    plan = _make_plan(trip)

    flex_si = StoredScheduleItem(
        id=uuid4(),
        trip_id=trip.id,
        plan_id=plan.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        item_key="dated-flex",
        title="Arrival Rest",
        kind="FREE_REST",
        fixity="FLEXIBLE",
        plan_status="SCHEDULED",
        execution_status="PLANNED",
        leg_key="leg-tokyo",
        day_trip_key=None,
        day_index=1,
        start_minute=990,
        end_minute=1050,
        time_basis="FIXED_LOCAL",
        start_utc=datetime(2026, 12, 15, 7, 30, 0, tzinfo=UTC),
        end_utc=datetime(2026, 12, 15, 8, 30, 0, tzinfo=UTC),
        local_date=date(2026, 12, 15),
        local_time=time(16, 30, 0),
        iana_timezone="Asia/Tokyo",
        offset_seconds=32400,
        fold=0,
        ambiguous_policy="EARLIER",
        nonexistent_policy="NEXT_VALID",
        tzdb_version="2026a",
        duration_minutes=60,
        booking_id=None,
        booking_key=None,
        place_id=None,
        legacy_place_key=None,
        is_must_go=False,
        indoor_suitable=True,
        segment_transport=None,
        participants=(),
        notes="",
        sort_order=0,
        child_place_ids=(),
        meals_included=(),
        is_meal=False,
        dismissed_warnings=(),
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    imp = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(),
        schedule_items=(flex_si,),
        lodgings=(),
        new_start_at_utc=new_start,
        new_end_at_utc=orig_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp.can_apply is True
    assert imp.requires_hard_booking_confirmation is False
    assert imp.requires_schedule_item_decision is True
    assert str(flex_si.id) in imp.out_of_range_schedule_item_ids

    # Once already parked into NEEDS_REVIEW with day_index=None, it is not re-flagged!
    parked_flex = replace(flex_si, plan_status="NEEDS_REVIEW", day_index=None, version=2)
    imp_after = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(),
        schedule_items=(parked_flex,),
        lodgings=(),
        new_start_at_utc=new_start,
        new_end_at_utc=orig_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_after.requires_schedule_item_decision is False
    assert imp_after.out_of_range_schedule_item_ids == ()
    assert imp_after.preview_input_hash != imp.preview_input_hash

    # Unlinked out-of-range TripLodging blocks fail-closed with LODGING_OUTSIDE_TRIP_BOUNDARIES
    unlinked_lg = StoredTripLodging(
        id=uuid4(),
        trip_id=trip.id,
        plan_id=plan.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        leg_key="leg-tokyo",
        name="Unlinked Ryokan",
        address="Shinjuku",
        latitude=None,
        longitude=None,
        check_in_local_date=date(2026, 12, 15),
        check_in_local_time=time(15, 0, 0),
        check_out_local_date=date(2026, 12, 17),
        check_out_local_time=time(11, 0, 0),
        iana_timezone="Asia/Tokyo",
        occupants=1,
        estimated_minor=None,
        booking_id=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    imp_lg = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=(),
        schedule_items=(),
        lodgings=(unlinked_lg,),
        new_start_at_utc=new_start,
        new_end_at_utc=orig_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_lg.can_apply is False
    assert "LODGING_OUTSIDE_TRIP_BOUNDARIES" in imp_lg.blocking_reasons
    assert f"lodging:{unlinked_lg.id}" in imp_lg.out_of_range_schedule_item_ids

    # Codec validation for out_of_range_schedule_decision
    eid = uuid4()
    h64 = "c" * 64
    ok_cmd = validate_and_canonicalize_b3_command(
        command_type=SyncCommandType.TRIP_UPDATE_BOUNDARIES,
        entity_id=eid,
        base_version=2,
        raw_payload={
            "start_at_utc": "2026-12-16T07:00:00Z",
            "preview_input_hash": h64,
            "out_of_range_schedule_decision": "PARK_NEEDS_REVIEW",
        },
    )
    assert ok_cmd["out_of_range_schedule_decision"] == "PARK_NEEDS_REVIEW"
    with pytest.raises(AppError):
        validate_and_canonicalize_b3_command(
            command_type=SyncCommandType.TRIP_UPDATE_BOUNDARIES,
            entity_id=eid,
            base_version=2,
            raw_payload={
                "start_at_utc": "2026-12-16T07:00:00Z",
                "preview_input_hash": h64,
                "out_of_range_schedule_decision": "DELETE_ALL",
            },
        )


def test_b3_f5_materialized_done_history_preserved_in_boundary_preview() -> None:
    """B3-F5 regression: materialized DONE history never triggers parking or stripping."""
    now = datetime(2026, 12, 15, 9, 0, 0, tzinfo=UTC)
    orig_start = datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC)
    orig_end = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
    new_start = datetime(2026, 12, 16, 7, 0, 0, tzinfo=UTC)
    trip = _make_trip(status=TripStatus.PLANNING, start_at_utc=orig_start, end_at_utc=orig_end)

    mat_done_ev = StoredMaterializedEvent(
        item_id="dated-done",
        title="Arrival Lunch",
        day_index=1,
        time_basis="FIXED_LOCAL",
        local_date="2026-12-15",
        local_time="16:30:00",
        iana_timezone="Asia/Tokyo",
        utc_instant="2026-12-15T07:30:00Z",
        offset_at_confirmation_seconds=32400,
        fold=0,
        disambiguation="EARLIER",
        nonexistent_policy="NEXT_VALID",
        tzdb_version="2026a",
        duration_minutes=30,
        is_hard_booking=False,
    )
    mat_future_ev = StoredMaterializedEvent(
        item_id="dated-future",
        title="Evening Walk",
        day_index=1,
        time_basis="FIXED_LOCAL",
        local_date="2026-12-15",
        local_time="20:00:00",
        iana_timezone="Asia/Tokyo",
        utc_instant="2026-12-15T11:00:00Z",
        offset_at_confirmation_seconds=32400,
        fold=0,
        disambiguation="EARLIER",
        nonexistent_policy="NEXT_VALID",
        tzdb_version="2026a",
        duration_minutes=30,
        is_hard_booking=False,
    )
    plan_done_only = _make_plan(trip, materialized_events=(mat_done_ev,))
    done_si = StoredScheduleItem(
        id=uuid4(),
        trip_id=trip.id,
        plan_id=plan_done_only.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        item_key="dated-done",
        title="Arrival Lunch",
        kind="FREE_REST",
        fixity="FLEXIBLE",
        plan_status="SCHEDULED",
        execution_status="DONE",
        leg_key="leg-tokyo",
        day_trip_key=None,
        day_index=1,
        start_minute=990,
        end_minute=1020,
        time_basis="FIXED_LOCAL",
        start_utc=datetime(2026, 12, 15, 7, 30, 0, tzinfo=UTC),
        end_utc=datetime(2026, 12, 15, 8, 0, 0, tzinfo=UTC),
        local_date=date(2026, 12, 15),
        local_time=time(16, 30, 0),
        iana_timezone="Asia/Tokyo",
        offset_seconds=32400,
        fold=0,
        ambiguous_policy="EARLIER",
        nonexistent_policy="NEXT_VALID",
        tzdb_version="2026a",
        duration_minutes=30,
        booking_id=None,
        booking_key=None,
        place_id=None,
        legacy_place_key=None,
        is_must_go=False,
        indoor_suitable=True,
        segment_transport=None,
        participants=(),
        notes="",
        sort_order=0,
        child_place_ids=(),
        meals_included=(),
        is_meal=False,
        dismissed_warnings=(),
        version=2,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )

    # 1. Materialized past-DONE item alone: zero schedule/materialized impact, no decision required!
    imp_done = compute_boundaries_impact(
        trip=trip,
        plan=plan_done_only,
        bookings=(),
        schedule_items=(done_si,),
        lodgings=(),
        new_start_at_utc=new_start,
        new_end_at_utc=orig_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_done.can_apply is True
    assert imp_done.requires_schedule_item_decision is False
    assert imp_done.out_of_range_schedule_item_ids == ()
    assert imp_done.affected_materialized_event_ids == ()

    # 2. Mixed with future-PLANNED materialized item: ONLY future item flagged, DONE preserved!
    plan_mixed = _make_plan(trip, materialized_events=(mat_done_ev, mat_future_ev))
    future_si = replace(
        done_si,
        id=uuid4(),
        plan_id=plan_mixed.id,
        item_key="dated-future",
        title="Evening Walk",
        execution_status="PLANNED",
        start_minute=1200,
        end_minute=1230,
        start_utc=datetime(2026, 12, 15, 11, 0, 0, tzinfo=UTC),
        end_utc=datetime(2026, 12, 15, 11, 30, 0, tzinfo=UTC),
        local_time=time(20, 0, 0),
        version=1,
    )
    done_si_mixed = replace(done_si, plan_id=plan_mixed.id)
    imp_mixed = compute_boundaries_impact(
        trip=trip,
        plan=plan_mixed,
        bookings=(),
        schedule_items=(done_si_mixed, future_si),
        lodgings=(),
        new_start_at_utc=new_start,
        new_end_at_utc=orig_end,
        new_start_timezone=trip.start_timezone,
        new_end_timezone=trip.end_timezone,
        now=now,
    )
    assert imp_mixed.can_apply is True
    assert imp_mixed.requires_schedule_item_decision is True
    assert imp_mixed.out_of_range_schedule_item_ids == (str(future_si.id),)
    assert imp_mixed.affected_materialized_event_ids == ("dated-future",)
