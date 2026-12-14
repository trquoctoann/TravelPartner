"""Fast Stage B unit tests for normalized execution DTOs and single-authority diffing."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time
from uuid import UUID, uuid4

import pytest

from tests.api._in_memory_r1_1 import InMemoryItineraryRepo
from travel_partner.modules.execution.domain.entities import StoredChecklistItem
from travel_partner.modules.finance.domain.records import (
    StoredBudgetBookingCommitment,
    StoredBudgetEstimateItem,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.domain.entities import BookingRecord, ScheduleItemRecord
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredScheduleItem,
    StoredTripLeg,
    StoredTripLodging,
    StoredTripPlan,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipRole,
    MembershipStatus,
    TripMembership,
)


def test_normalized_sync_dtos_preserve_exact_seconds_redaction_and_money_strings() -> None:
    now = datetime(2026, 12, 14, 4, 0, 0, tzinfo=UTC)
    plan_id = uuid4()
    trip_id = uuid4()
    owner_id = uuid4()
    scope_id = f"trip:{trip_id}"

    bk = StoredBooking(
        id=uuid4(),
        plan_id=plan_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        booking_key="bk-shinkansen",
        sort_order=0,
        title="Nozomi 15",
        is_hard_booking=True,
        target_kind="TRANSIT",
        target_id="tr-1",
        scheduled_day=2,
        status="ACTIVE",
        time_basis="FIXED_LOCAL",
        start_utc=datetime(2026, 4, 2, 1, 0, 30, tzinfo=UTC),
        end_utc=datetime(2026, 4, 2, 3, 15, 30, tzinfo=UTC),
        local_date=date(2026, 4, 2),
        local_time=time(10, 0, 30),
        iana_timezone="Asia/Tokyo",
        offset_seconds=32400,
        fold=0,
        ambiguous_policy="EARLIER",
        nonexistent_policy="SHIFT_FORWARD",
        tzdb_version="2025a",
        duration_minutes=135,
        check_in_buffer_minutes=15,
        provider_name="JR Central",
        confirmation_ref_redacted="***7890",
        confirmation_ref_encrypted_or_redacted="redacted:***7890",
        source_amount_minor=14170,
        source_currency="JPY",
        converted_trip_minor=14170,
        trip_currency="JPY",
        fx_snapshot_id=uuid4(),
        linked_estimate_key="est-tr-1",
        free_cancellation_deadline_utc=datetime(2026, 4, 1, 0, 0, 0, tzinfo=UTC),
        place_id=None,
        notes="Window seat E",
        version=2,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    bk_dto = bk.to_sync_dto()
    assert bk_dto["local_time"] == "10:00:30"
    assert bk_dto["source_amount_minor"] == "14170"
    assert bk_dto["confirmation_ref_redacted"] == "***7890"
    assert "confirmation_ref_encrypted_or_redacted" not in bk_dto
    assert "confirmation_ref" not in bk_dto

    item = StoredScheduleItem(
        id=uuid4(),
        plan_id=plan_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        item_key="it-morning",
        sort_order=0,
        leg_key="leg-tyo",
        day_trip_key=None,
        title="Senso-ji",
        kind="SINGLE_PLACE",
        fixity="FLEXIBLE",
        plan_status="SCHEDULED",
        execution_status="DONE",
        day_index=1,
        start_minute=600,
        end_minute=690,
        time_basis="RELATIVE_DAY",
        start_utc=None,
        end_utc=None,
        local_date=None,
        local_time=time(10, 0, 45),
        iana_timezone="Asia/Tokyo",
        offset_seconds=None,
        fold=None,
        ambiguous_policy=None,
        nonexistent_policy=None,
        tzdb_version=None,
        duration_minutes=90,
        booking_id=None,
        booking_key=None,
        place_id=None,
        legacy_place_key="place-sensoji",
        child_place_ids=(),
        participants=("owner",),
        meals_included=(),
        is_meal=False,
        is_must_go=True,
        indoor_suitable=False,
        dismissed_warnings=("warn-1",),
        segment_transport={"mode": "TRANSIT"},
        notes="Arrive early",
        version=3,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    it_dto = item.to_sync_dto()
    assert it_dto["local_time"] == "10:00:45"
    assert it_dto["execution_status"] == "DONE"
    assert it_dto["dismissed_warnings"] == ["warn-1"]

    lodging = StoredTripLodging(
        id=uuid4(),
        plan_id=plan_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        leg_key="leg-tyo",
        name="Shinjuku Granbell",
        address="Kabukicho",
        latitude=35.6962,
        longitude=139.7042,
        check_in_local_date=date(2026, 4, 1),
        check_in_local_time=time(15, 0, 0),
        check_out_local_date=date(2026, 4, 4),
        check_out_local_time=time(11, 0, 0),
        iana_timezone="Asia/Tokyo",
        occupants=1,
        estimated_minor=45000,
        booking_id=bk.id,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    lg_dto = lodging.to_sync_dto()
    assert lg_dto["latitude"] == "35.6962"
    assert lg_dto["estimated_minor"] == "45000"
    assert lg_dto["check_in_local_time"] == "15:00:00"

    chk = StoredChecklistItem(
        id=uuid4(),
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        title="Activate eSIM",
        status="NOT_STARTED",
        phase="PRE_TRIP",
        due_date=date(2026, 3, 28),
        notes="",
        linked_place_id=None,
        linked_booking_id=bk.id,
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    assert chk.to_sync_dto()["due_date"] == "2026-03-28"


def test_budget_booking_commitment_replaces_linked_estimate_in_three_view_report() -> None:
    now = datetime(2026, 12, 14, 4, 0, 0, tzinfo=UTC)
    trip_id = uuid4()
    owner_id = uuid4()
    budget_id = uuid4()
    scope_id = f"trip:{trip_id}"
    fx = StoredFxRateSnapshot(
        id=uuid4(),
        snapshot_key="fx-jpy-jpy",
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        base_currency="JPY",
        quote_currency="JPY",
        currency_registry_version="iso4217-subset/v1",
        rate="1",
        source_type="PROVIDER_REFERENCE",
        source_ref="identity",
        rounding_mode="ROUND_HALF_EVEN",
        observed_at_utc=now,
        created_at=now,
    )
    est = StoredBudgetEstimateItem(
        id=uuid4(),
        budget_state_id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        estimate_key="est-hotel-tyo",
        level="DESTINATION_MAIN_STOP",
        source_ref_id="leg-tyo",
        category="LODGING",
        unit_basis="GROUP_FLAT",
        unit_amount_minor=50000,
        days_applied=1,
        nights_applied=2,
        room_capacity=2,
        vehicle_capacity=4,
        trips_count=1,
        source_amount_minor=50000,
        source_currency="JPY",
        converted_trip_minor=50000,
        trip_currency="JPY",
        currency_registry_version="iso4217-subset/v1",
        fx_snapshot_id=fx.id,
        fx_snapshot=fx,
        included_in_main_ticket=False,
        country_code="JP",
        is_reentry_surcharge=False,
        is_active=True,
        notes="",
        created_at=now,
        updated_at=now,
    )
    commitment = StoredBudgetBookingCommitment(
        id=uuid4(),
        budget_state_id=budget_id,
        booking_id=uuid4(),
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        booking_key="bk-hotel-tyo",
        status="CONFIRMED",
        source_amount_minor=62000,
        source_currency="JPY",
        converted_trip_minor=62000,
        trip_currency="JPY",
        currency_registry_version="iso4217-subset/v1",
        fx_snapshot_id=fx.id,
        fx_snapshot=fx,
        linked_estimate_key="est-hotel-tyo",
        leg_key="leg-tyo",
        country_code="JP",
        created_at=now,
        updated_at=now,
    )
    budget = StoredTripBudgetState(
        id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        trip_currency="JPY",
        currency_registry_version="iso4217-subset/v1",
        initial_target_budget_status="SET",
        initial_target_budget_minor=50000,
        baseline_set_at_utc=now,
        baseline_source_revision=1,
        forecast_revision=2,
        version=2,
        created_at=now,
        updated_at=now,
        estimates=(est,),
        forecast_history=(),
        booking_commitments=(commitment,),
    )
    report = budget.to_three_view_report()
    # Estimate 50,000 is replaced once by confirmed booking 62,000 (zero double-counting).
    assert report.unbooked_estimates_minor == 0
    assert report.confirmed_bookings_minor == 62000
    assert report.current_forecast_minor == 62000
    assert report.initial_target_budget_minor == 50000
    assert report.actual_net_minor == 0


@pytest.mark.asyncio
async def test_single_authority_diff_preserves_execution_metadata_and_tombstones_removals() -> None:
    now = datetime(2026, 12, 14, 4, 0, 0, tzinfo=UTC)
    trip_id = uuid4()
    plan_id = uuid4()
    owner_id = uuid4()
    scope_id = f"trip:{trip_id}"
    memberships = {
        (scope_id, owner_id): TripMembership(
            scope_id=scope_id,
            account_id=owner_id,
            trip_id=trip_id,
            role=MembershipRole.OWNER,
            status=MembershipStatus.ACTIVE,
            scope_version=1,
            key_epoch=1,
            created_at=now,
            updated_at=now,
        )
    }
    plans: dict[UUID, StoredTripPlan] = {}
    bookings: dict[UUID, StoredBooking] = {}
    items: dict[UUID, StoredScheduleItem] = {}
    repo = InMemoryItineraryRepo(
        plans=plans,
        memberships=memberships,
        account_id_getter=lambda: owner_id,
        bookings=bookings,
        schedule_items=items,
    )
    plan_v1 = StoredTripPlan(
        id=plan_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=owner_id,
        plan_revision=1,
        plan_revision_id=f"{plan_id}-rev-1",
        rule_set_version="route-rules/v1",
        total_days=3,
        expected_travelers=1,
        start_boundary=None,
        end_boundary=None,
        day_budget_contexts=(),
        wishlist_place_ids=(),
        bookings=(BookingRecord("bk-1", "Tokyo Hotel", True, "LEG", "leg-tyo", 1),),
        schedule_items=(
            ScheduleItemRecord(
                "it-keep", "leg-tyo", None, "Senso-ji", 1, 540, 630, "FLEXIBLE", None, None
            ),
            ScheduleItemRecord(
                "it-remove", "leg-tyo", None, "Shibuya", 1, 700, 790, "FLEXIBLE", None, None
            ),
        ),
        source_candidate_route_id=None,
        created_at=now,
        updated_at=now,
        legs=(
            StoredTripLeg(
                id=uuid4(),
                plan_id=plan_id,
                leg_key="leg-tyo",
                position=0,
                city_code="TYO",
                country_code="JP",
                timezone="Asia/Tokyo",
                start_day=1,
                end_day=3,
                nights=2,
                started=False,
                estimated_minor=None,
                source_stop_key=None,
            ),
        ),
    )
    diff_1 = await repo.upsert_plan_snapshot_with_diff(plan_v1, retired_at=now)
    assert len(diff_1.changed_bookings) == 1
    assert len(diff_1.changed_schedule_items) == 2

    # Mutate R1.2-only execution metadata on `it-keep`.
    keep_row = await repo.get_active_schedule_item_by_key(plan_id=plan_id, item_key="it-keep")
    assert keep_row is not None
    await repo.update_schedule_item(
        replace(
            keep_row,
            execution_status="DONE",
            notes="Visited at sunrise",
            dismissed_warnings=("warn-crowds",),
            segment_transport={"mode": "WALK"},
            version=keep_row.version + 1,
        )
    )

    # Apply a v2 structural update that shifts `it-keep` and removes `it-remove`.
    plan_v2 = replace(
        diff_1.plan,
        plan_revision=2,
        plan_revision_id=f"{plan_id}-rev-2",
        schedule_items=(
            ScheduleItemRecord(
                "it-keep", "leg-tyo", None, "Senso-ji", 2, 540, 630, "FLEXIBLE", None, None
            ),
        ),
    )
    diff_2 = await repo.upsert_plan_snapshot_with_diff(plan_v2, retired_at=now)
    assert len(diff_2.changed_bookings) == 0
    assert len(diff_2.changed_schedule_items) == 2

    reloaded_keep = await repo.get_active_schedule_item_by_key(plan_id=plan_id, item_key="it-keep")
    assert reloaded_keep is not None
    assert reloaded_keep.day_index == 2
    assert reloaded_keep.version == 3
    assert reloaded_keep.execution_status == "DONE"
    assert reloaded_keep.notes == "Visited at sunrise"
    assert reloaded_keep.dismissed_warnings == ("warn-crowds",)
    assert reloaded_keep.segment_transport == {"mode": "WALK"}

    removed = next(it for it in diff_2.changed_schedule_items if it.item_key == "it-remove")
    assert removed.deleted_at is not None
    assert removed.version == 2
