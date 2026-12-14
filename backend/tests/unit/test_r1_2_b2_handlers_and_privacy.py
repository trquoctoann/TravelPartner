from __future__ import annotations

import ast
import base64
from dataclasses import replace as dc_replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.exceptions import InvalidTag

from tests.api.test_accounts_api import _InMemoryAccountsStore, _InMemoryAccountsUoWFactory
from tests.api.test_trips_and_sync_api import (
    _InMemoryIdempotencyCoordinator,
    _InMemorySyncStore,
    _InMemorySyncUoWFactory,
    _mint_jwt,
    _running_ec_jwks,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.auth import AuthorizationRequest, Principal
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import redact_confirmation_ref
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.accounts.application.service import AccountsService
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.execution.application.service import ExecutionService
from travel_partner.modules.exploration.application.service import ExplorationService
from travel_partner.modules.finance.application.service import FinanceService
from travel_partner.modules.finance.domain.money import CURRENCY_REGISTRY_VERSION
from travel_partner.modules.finance.domain.records import (
    StoredBudgetEstimateItem,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredMaterializedEvent,
    StoredNeedsReviewEntry,
    StoredScheduleItem,
    StoredTripLeg,
    StoredTripPlan,
)
from travel_partner.modules.places.domain.entities import (
    StoredPlace,
    StoredTripWishlistItem,
)
from travel_partner.modules.sync.application.r1_1_handlers import CommandExecutionContext
from travel_partner.modules.sync.application.r1_2_b2_codec import (
    validate_and_canonicalize_b2_command,
)
from travel_partner.modules.sync.application.r1_2_b2_handlers import (
    execute_r1_2_b2_sync_command,
    resolve_b2_command_trip_id,
)
from travel_partner.modules.sync.application.service import SyncService
from travel_partner.modules.sync.domain.entities import V3_SYNC_COMMAND_TYPES, SyncCommandType
from travel_partner.modules.trips.application.service import TripsService
from travel_partner.modules.trips.domain.entities import (
    MembershipRole,
    MembershipStatus,
    Trip,
    TripMembership,
    TripMode,
    TripStatus,
    trip_scope_id,
)
from travel_partner.platform.crypto import AesGcmBookingRefProtector, parse_booking_ref_key_bytes
from travel_partner.platform.idempotency import _check_safe_result_node

TEST_KEY_HEX = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def _seed_planning_trip(
    store: _InMemorySyncStore,
    *,
    account_id: UUID,
    now: datetime,
    trip_status: TripStatus = TripStatus.PLANNING,
    start_at_utc: datetime | None = None,
    end_at_utc: datetime | None = None,
) -> tuple[Trip, StoredTripPlan, StoredTripBudgetState, StoredPlace, StoredTripWishlistItem]:
    trip_id = uuid4()
    plan_id = uuid4()
    budget_id = uuid4()
    fx_id = uuid4()
    place_id = uuid4()
    wl_id = uuid4()
    scope_id = trip_scope_id(trip_id)

    trip = Trip(
        id=trip_id,
        owner_account_id=account_id,
        scope_id=scope_id,
        mode=TripMode.SOLO,
        status=trip_status,
        title="Tokyo Solo Execution",
        destination_summary="Tokyo & Kyoto",
        notes="",
        base_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        expected_travelers=1,
        start_timezone="Asia/Tokyo",
        end_timezone="Asia/Tokyo",
        start_at_utc=start_at_utc,
        end_at_utc=end_at_utc,
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    store.trips[trip_id] = trip
    store.memberships[(scope_id, account_id)] = TripMembership(
        scope_id=scope_id,
        account_id=account_id,
        trip_id=trip_id,
        role=MembershipRole.OWNER,
        status=MembershipStatus.ACTIVE,
        scope_version=1,
        key_epoch=1,
        created_at=now,
        updated_at=now,
    )
    leg1 = StoredTripLeg(
        id=uuid4(),
        plan_id=plan_id,
        leg_key="leg-tokyo",
        position=0,
        city_code="TYO",
        country_code="JP",
        timezone="Asia/Tokyo",
        start_day=1,
        end_day=3,
        nights=2,
        started=False,
        estimated_minor=20000,
        source_stop_key=None,
    )
    leg2 = StoredTripLeg(
        id=uuid4(),
        plan_id=plan_id,
        leg_key="leg-kyoto",
        position=1,
        city_code="KYO",
        country_code="JP",
        timezone="Asia/Tokyo",
        start_day=4,
        end_day=5,
        nights=1,
        started=False,
        estimated_minor=15000,
        source_stop_key=None,
    )
    dt1 = StoredDayTripDestination(
        id=uuid4(),
        plan_id=plan_id,
        day_trip_key="dt-nikko",
        base_leg_key="leg-tokyo",
        city_code="NIK",
        country_code="JP",
        scheduled_day=2,
        return_minute_of_day=1080,
        place_ids=(),
        estimated_minor=5000,
        notes="",
    )
    tr1 = StoredInterLegTransit(
        id=uuid4(),
        plan_id=plan_id,
        transit_key="tr-tyo-kyo",
        position=0,
        from_leg_key="leg-tokyo",
        to_leg_key="leg-kyoto",
        status="SPECIFIED",
        options=(),
        selected_option_id=None,
        overnight_kind="NONE",
        overnight_nights=0,
        departure_day=4,
        departure_minute_of_day=540,
        started=False,
        estimated_minor=14000,
        estimated_duration_minutes=140,
        included_in_main_ticket=False,
    )
    plan = StoredTripPlan(
        id=plan_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        plan_revision=1,
        plan_revision_id=f"plan:{plan_id}:rev:1",
        rule_set_version="route-rules/v1",
        total_days=5,
        expected_travelers=1,
        start_boundary=None,
        end_boundary=None,
        day_budget_contexts=(),
        wishlist_place_ids=(str(place_id),),
        bookings=(),
        schedule_items=(),
        source_candidate_route_id=None,
        created_at=now,
        updated_at=now,
        legs=(leg1, leg2),
        inter_leg_transits=(tr1,),
        boundary_transits=(),
        day_trips=(dt1,),
        needs_review=(),
        materialized_events=(),
    )
    store.r1_1.plans[plan_id] = plan

    fx = StoredFxRateSnapshot(
        id=fx_id,
        snapshot_key="fx-jpy-jpy",
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        base_currency="JPY",
        quote_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        rate="1",
        source_type="MANUAL_OVERRIDE",
        source_ref="seed",
        rounding_mode="ROUND_HALF_EVEN",
        observed_at_utc=now,
        created_at=now,
    )
    store.r1_1.fx_snapshots[fx_id] = fx
    est_hotel = StoredBudgetEstimateItem(
        id=uuid4(),
        budget_state_id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        estimate_key="est-hotel-tyo",
        level="DESTINATION_MAIN_STOP",
        source_ref_id="leg-tokyo",
        category="LODGING",
        unit_basis="GROUP_FLAT",
        unit_amount_minor=20000,
        days_applied=1,
        nights_applied=2,
        room_capacity=1,
        vehicle_capacity=1,
        trips_count=1,
        source_amount_minor=20000,
        source_currency="JPY",
        converted_trip_minor=20000,
        trip_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        fx_snapshot_id=fx_id,
        fx_snapshot=fx,
        included_in_main_ticket=False,
        country_code="JP",
        is_reentry_surcharge=False,
        is_active=True,
        notes="",
        created_at=now,
        updated_at=now,
    )
    est_included_transit = StoredBudgetEstimateItem(
        id=uuid4(),
        budget_state_id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        estimate_key="est-included-transit",
        level="INTERNAL_TRANSIT",
        source_ref_id="tr-tyo-kyo",
        category="INTER_LEG_TRANSIT",
        unit_basis="GROUP_FLAT",
        unit_amount_minor=0,
        days_applied=1,
        nights_applied=0,
        room_capacity=1,
        vehicle_capacity=1,
        trips_count=1,
        source_amount_minor=0,
        source_currency="JPY",
        converted_trip_minor=0,
        trip_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        fx_snapshot_id=fx_id,
        fx_snapshot=fx,
        included_in_main_ticket=True,
        country_code="JP",
        is_reentry_surcharge=False,
        is_active=True,
        notes="",
        created_at=now,
        updated_at=now,
    )
    budget = StoredTripBudgetState(
        id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        trip_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        initial_target_budget_status="SET",
        initial_target_budget_minor=20000,
        baseline_set_at_utc=now,
        baseline_source_revision=1,
        forecast_revision=1,
        version=1,
        created_at=now,
        updated_at=now,
        estimates=(est_hotel, est_included_transit),
        forecast_history=(),
        booking_commitments=(),
    )
    store.r1_1.budgets[budget_id] = budget
    store.r1_1.estimates[budget_id] = [est_hotel, est_included_transit]
    store.r1_1.forecast_history[budget_id] = []
    store.r1_1.booking_commitments[budget_id] = []

    place = StoredPlace(
        id=place_id,
        owner_account_id=account_id,
        display_name="Senso-ji Temple",
        native_name=None,
        normalized_name="sensoji temple",
        city="Tokyo",
        city_key="tyo",
        country_code="JP",
        iana_timezone="Asia/Tokyo",
        address="Asakusa",
        category="sightseeing",
        latitude=35.714765,
        longitude=139.796655,
        source_type="MANUAL_USER",
        source_ref=None,
        attribution_text="",
        is_verified=False,
        opening_hours={"weekly": {"mon": "06:00-17:00", "tue": "06:00-17:00"}},
        observed_at_utc=now,
        expires_at_utc=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    store.r1_1.places[place_id] = place

    wishlist = StoredTripWishlistItem(
        id=wl_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        place_id=place_id,
        city_key="tyo",
        priority="BACKUP",
        leg_assignments=(("leg-tokyo", "UNSCHEDULED"),),
        opening_hours_override=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    store.r1_1.wishlist_items[wl_id] = wishlist
    return trip, plan, budget, place, wishlist


def test_booking_ref_protector_aes_gcm_aad_and_redaction_rules() -> None:
    assert redact_confirmation_ref("   ") == "***"
    assert redact_confirmation_ref("AB12") == "***"
    assert redact_confirmation_ref("AB123") == "***"
    assert redact_confirmation_ref("PNR987654") == "***7654"

    # Unconfigured protector fails closed to redacted storage (zero raw plaintext).
    fallback = AesGcmBookingRefProtector.from_encoded_key(None)
    assert not fallback.encryption_enabled
    acct, trip_id, bk_id = uuid4(), uuid4(), uuid4()
    res_fallback = fallback.protect(
        raw_ref="SECRET-PNR-9999",
        owner_account_id=acct,
        trip_id=trip_id,
        booking_id=bk_id,
    )
    assert res_fallback.redacted == "***9999"
    assert res_fallback.encrypted_or_redacted == "redacted:***9999"
    assert "SECRET-PNR" not in (res_fallback.encrypted_or_redacted or "")

    # AES-256-GCM protector round-trips with matching AAD and rejects any tampered AAD context.
    protector = AesGcmBookingRefProtector.from_encoded_key(TEST_KEY_HEX)
    assert protector.encryption_enabled
    protected = protector.protect(
        raw_ref="JL-CONF-8821",
        owner_account_id=acct,
        trip_id=trip_id,
        booking_id=bk_id,
    )
    assert protected.redacted == "***8821"
    assert protected.encrypted_or_redacted is not None
    assert protected.encrypted_or_redacted.startswith("enc:v1:")
    assert "JL-CONF-8821" not in protected.encrypted_or_redacted

    plaintext = protector.decrypt(
        protected.encrypted_or_redacted,
        owner_account_id=acct,
        trip_id=trip_id,
        booking_id=bk_id,
    )
    assert plaintext == "JL-CONF-8821"

    for wrong_args in (
        (uuid4(), trip_id, bk_id),
        (acct, uuid4(), bk_id),
        (acct, trip_id, uuid4()),
    ):
        with pytest.raises(InvalidTag):
            protector.decrypt(
                protected.encrypted_or_redacted,
                owner_account_id=wrong_args[0],
                trip_id=wrong_args[1],
                booking_id=wrong_args[2],
            )

    # Key parser accepts 32-byte base64url and rejects invalid lengths.
    b64_key = base64.urlsafe_b64encode(bytes.fromhex(TEST_KEY_HEX)).decode("ascii").rstrip("=")
    assert len(parse_booking_ref_key_bytes(b64_key)) == 32
    with pytest.raises(ValueError, match="32 bytes"):
        parse_booking_ref_key_bytes("too-short")

    # AppSettings redacts booking_ref_encryption_key cleanly.
    settings = load_app_settings(env_file=None, booking_ref_encryption_key=TEST_KEY_HEX)
    summary = settings.redacted_summary()
    assert TEST_KEY_HEX not in str(summary)
    assert summary["booking_ref_encryption_key_configured"] is True

    # Idempotency forbidden key guard rejects confirmation_ref / notes leaks.
    for forbidden_key in ("confirmation_ref", "confirmation_ref_encrypted_or_redacted", "notes"):
        with pytest.raises(ValueError, match="sensitive key"):
            _check_safe_result_node({forbidden_key: "secret"})


async def test_b2_policies_and_codec_strict_invariants() -> None:
    authorizer = R1PolicyAuthorizer()
    owner_id = str(uuid4())
    other_id = str(uuid4())
    owner_rw = Principal(
        subject="sub-owner",
        issuer="https://issuer.test",
        scopes=frozenset({"trips:read", "trips:write"}),
        internal_account_id=owner_id,
    )
    owner_ro = Principal(
        subject="sub-owner",
        issuer="https://issuer.test",
        scopes=frozenset({"trips:read"}),
        internal_account_id=owner_id,
    )

    for read_action in (
        "schedule.read",
        "bookings.read",
        "lodgings.read",
        "conflicts.read",
        "checklist.read",
        "today.read",
        "schedule.ripple_shift.preview",
        "schedule.disruption.preview",
        "schedule.transport.switch.preview",
    ):
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=owner_ro,
                    action=read_action,
                    resource_type="trip",
                    resource_id="t1",
                    owner_account_id=owner_id,
                )
            )
        ).allowed
        assert not (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=owner_ro,
                    action=read_action,
                    resource_type="trip",
                    resource_id="t1",
                    owner_account_id=other_id,
                )
            )
        ).allowed

    for cmd in V3_SYNC_COMMAND_TYPES:
        action = f"sync.command.{cmd.value}"
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=owner_rw,
                    action=action,
                    resource_type="trip",
                    resource_id="t1",
                    owner_account_id=owner_id,
                )
            )
        ).allowed
        assert not (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=owner_ro,
                    action=action,
                    resource_type="trip",
                    resource_id="t1",
                    owner_account_id=owner_id,
                )
            )
        ).allowed

    # Codec F4 empty-string vs None, HardBooking create ban, Red dismissal ban, extra='forbid'.
    with pytest.raises(AppError) as exc_f4:
        validate_and_canonicalize_b2_command(
            command_type=SyncCommandType.SCHEDULE_ITEM_CREATE,
            entity_id=uuid4(),
            base_version=0,
            raw_payload={
                "trip_id": str(uuid4()),
                "title": "Walk",
                "leg_key": "leg-1",
                "day_trip_key": "",
                "day_index": 1,
                "time_basis": "RELATIVE_DAY",
                "duration_minutes": 30,
            },
        )
    assert exc_f4.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppError) as exc_hb:
        validate_and_canonicalize_b2_command(
            command_type=SyncCommandType.SCHEDULE_ITEM_CREATE,
            entity_id=uuid4(),
            base_version=0,
            raw_payload={
                "trip_id": str(uuid4()),
                "title": "Flight",
                "fixity": "HARD_BOOKING",
                "leg_key": "leg-1",
                "day_index": 1,
                "time_basis": "RELATIVE_DAY",
                "duration_minutes": 60,
            },
        )
    assert exc_hb.value.extensions == {"blocking_reasons": ["HARD_BOOKING_PROTECTED"]}

    with pytest.raises(AppError) as exc_red:
        validate_and_canonicalize_b2_command(
            command_type=SyncCommandType.SCHEDULE_ITEM_UPDATE,
            entity_id=uuid4(),
            base_version=1,
            raw_payload={
                "dismissed_warnings": [
                    {
                        "finding_fingerprint": "fp1",
                        "finding_code": "PLACE_CLOSED",
                        "input_revision_hash": "h1",
                    }
                ]
            },
        )
    assert exc_red.value.extensions == {"blocking_reasons": ["RED_CONFLICT_NON_DISMISSIBLE"]}


async def test_b2_handlers_schedule_booking_finance_outbox_preview_apply_and_checklist() -> None:
    now = datetime(2026, 12, 14, 6, 0, 0, tzinfo=UTC)
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    account_id = uuid4()
    principal = Principal(
        subject="sub-b2",
        issuer="https://issuer.test",
        scopes=frozenset({"trips:read", "trips:write"}),
        internal_account_id=str(account_id),
    )
    trip, plan, budget, place, _wl = _seed_planning_trip(sync_store, account_id=account_id, now=now)
    signer = PreviewTokenSigner.generate()
    protector = AesGcmBookingRefProtector.from_encoded_key(TEST_KEY_HEX)

    async def _run_b2(
        cmd_type: SyncCommandType,
        entity_id: UUID,
        raw_payload: dict[str, Any],
        *,
        base_version: int | None = None,
        op_id: str | None = None,
    ) -> tuple[Any, CommandExecutionContext]:
        canon = validate_and_canonicalize_b2_command(
            command_type=cmd_type,
            entity_id=entity_id,
            base_version=base_version,
            raw_payload=raw_payload,
        )
        ctx = CommandExecutionContext()
        async with uow_factory.open_for_principal(principal) as uow:
            t_id = await resolve_b2_command_trip_id(
                uow, command_type=cmd_type, entity_id=entity_id, canonical=canon
            )
            out = await execute_r1_2_b2_sync_command(
                domain_uow=uow,
                command_type=cmd_type,
                auth_principal=principal,
                account_id=account_id,
                entity_id=entity_id,
                target_trip_id=t_id,
                base_version=base_version,
                canonical=canon,
                operation_id=op_id or f"op-{uuid4()}",
                now=now,
                request_id="req-1",
                correlation_id="corr-1",
                ctx=ctx,
                preview_token_signer=signer,
                booking_ref_protector=protector,
            )
            await uow.commit()
        return out, ctx

    # 1. Create schedule item preserving exact seconds (F6) and updating wishlist to SCHEDULED.
    item1_id = uuid4()
    out1, _ = await _run_b2(
        SyncCommandType.SCHEDULE_ITEM_CREATE,
        item1_id,
        {
            "trip_id": str(trip.id),
            "item_key": "it-morning",
            "title": "Visit Senso-ji",
            "leg_key": "leg-tokyo",
            "day_index": 1,
            "time_basis": "RELATIVE_DAY",
            "local_time": "10:00:45",
            "duration_minutes": 60,
            "place_id": str(place.id),
        },
        base_version=0,
    )
    assert out1.status_code == 201
    lt1 = sync_store.r1_1.schedule_items[item1_id].local_time
    assert lt1 is not None
    assert lt1.strftime("%H:%M:%S") == "10:00:45"
    assert sync_store.r1_1.plans[plan.id].plan_revision == 2
    assert (
        dict(next(iter(sync_store.r1_1.wishlist_items.values())).leg_assignments)["leg-tokyo"]
        == "SCHEDULED"
    )

    # 2. Pure set_status bumps item.version WITHOUT bumping plan_revision.
    out_st, _ = await _run_b2(
        SyncCommandType.SCHEDULE_ITEM_SET_STATUS,
        item1_id,
        {"execution_status": "DONE"},
        base_version=1,
    )
    assert out_st.status_code == 200
    assert sync_store.r1_1.schedule_items[item1_id].version == 2
    assert sync_store.r1_1.plans[plan.id].plan_revision == 2

    # Reset back to PLANNED & toggle PINNED (bumps plan_revision to 3).
    await _run_b2(
        SyncCommandType.SCHEDULE_ITEM_SET_STATUS,
        item1_id,
        {"execution_status": "PLANNED"},
        base_version=2,
    )
    await _run_b2(
        SyncCommandType.SCHEDULE_ITEM_PIN_TOGGLE,
        item1_id,
        {"pinned": True},
        base_version=3,
    )
    assert sync_store.r1_1.schedule_items[item1_id].fixity == "PINNED"
    assert sync_store.r1_1.plans[plan.id].plan_revision == 3
    await _run_b2(
        SyncCommandType.SCHEDULE_ITEM_PIN_TOGGLE,
        item1_id,
        {"pinned": False},
        base_version=4,
    )
    assert sync_store.r1_1.plans[plan.id].plan_revision == 4

    # Execution-only notes/dismissed_warnings update does NOT bump plan_revision.
    await _run_b2(
        SyncCommandType.SCHEDULE_ITEM_UPDATE,
        item1_id,
        {
            "notes": "Bring coins for omikuji",
            "dismissed_warnings": [
                {
                    "finding_fingerprint": "fp-warn",
                    "finding_code": "PEAK_HOURS_OVERLAP",
                    "input_revision_hash": "rev-hash",
                }
            ],
        },
        base_version=5,
    )
    assert sync_store.r1_1.plans[plan.id].plan_revision == 4
    assert sync_store.r1_1.schedule_items[item1_id].version == 6

    # 3. Booking upsert with encrypted confirmation_ref + BudgetBookingCommitment + outbox.
    # First prove included_in_main_ticket estimate link fails closed with 422 and zero writes!
    bad_bk_id = uuid4()
    with pytest.raises(AppError) as exc_inc:
        await _run_b2(
            SyncCommandType.BOOKING_UPSERT,
            bad_bk_id,
            {
                "trip_id": str(trip.id),
                "booking_key": "bk-bad",
                "title": "Included Transfer",
                "target_kind": "TRANSIT",
                "target_id": "tr-tyo-kyo",
                "scheduled_day": 4,
                "time_basis": "FIXED_INSTANT",
                "start_utc": "2026-12-20T01:00:00Z",
                "end_utc": "2026-12-20T03:20:00Z",
                "source_amount_minor": "5000",
                "source_currency": "JPY",
                "linked_estimate_key": "est-included-transit",
            },
            base_version=0,
        )
    assert exc_inc.value.code == ErrorCode.VALIDATION_ERROR
    assert exc_inc.value.extensions == {"blocking_reasons": ["BOOKING_LINKED_TO_INCLUDED_TRANSIT"]}
    assert bad_bk_id not in sync_store.r1_1.bookings

    # Create valid priced HardBooking replacing est-hotel-tyo (20,000 -> 24,000, no double count).
    bk_id = uuid4()
    raw_pnr = "SECRET-CONF-9988"
    out_bk, _ = await _run_b2(
        SyncCommandType.BOOKING_UPSERT,
        bk_id,
        {
            "trip_id": str(trip.id),
            "booking_key": "bk-hotel",
            "title": "Park Hotel Tokyo",
            "is_hard_booking": True,
            "target_kind": "LEG",
            "target_id": "leg-tokyo",
            "scheduled_day": 1,
            "time_basis": "FIXED_INSTANT",
            "start_utc": "2026-12-20T06:00:00Z",
            "end_utc": "2026-12-20T07:00:00Z",
            "confirmation_ref": raw_pnr,
            "source_amount_minor": "24000",
            "source_currency": "JPY",
            "linked_estimate_key": "est-hotel-tyo",
            "free_cancellation_deadline_utc": "2026-12-18T00:00:00Z",
        },
        base_version=0,
    )
    assert out_bk.status_code == 201
    stored_bk = sync_store.r1_1.bookings[bk_id]
    assert stored_bk.confirmation_ref_redacted == "***9988"
    assert stored_bk.confirmation_ref_encrypted_or_redacted is not None
    assert stored_bk.confirmation_ref_encrypted_or_redacted.startswith("enc:v1:")
    assert raw_pnr not in str(stored_bk.to_sync_dto())
    assert raw_pnr not in str(sync_store.r1_1.outbox_messages)
    assert raw_pnr not in str(out_bk.response_payload)

    # AC-07.7 budget math: Baseline stays 20,000; Forecast = 24,000 (not 44,000); Actual = 0.
    budget_dto = sync_store.r1_1.budgets[budget.id].to_sync_dto()
    assert budget_dto["initial_target_budget_minor"] == "20000"
    assert budget_dto["current_forecast_total_minor"] == "24000"
    assert budget_dto["unbooked_estimates_minor"] == "0"
    assert budget_dto["confirmed_bookings_minor"] == "24000"
    assert budget_dto["actual_spending_total_minor"] == "0"

    # Outbox has 2 future milestones (free_cancel_deadline + booking_start).
    bk_outbox = [m for m in sync_store.r1_1.outbox_messages if m["aggregate_id"] == str(bk_id)]
    assert len(bk_outbox) == 2
    assert all(m["event_type"] == "reminder.booking.changed" for m in bk_outbox)

    # HardBooking linked schedule item cannot be deleted directly via schedule.item.delete.
    hb_item = next(it for it in sync_store.r1_1.schedule_items.values() if it.booking_id == bk_id)
    with pytest.raises(AppError) as exc_del_hb:
        await _run_b2(
            SyncCommandType.SCHEDULE_ITEM_DELETE,
            hb_item.id,
            {},
            base_version=hb_item.version,
        )
    assert exc_del_hb.value.extensions == {"blocking_reasons": ["HARD_BOOKING_PROTECTED"]}

    # 4. Cancel booking -> restores estimate fallback (Forecast -> 20,000) & cancels outbox.
    _, cancel_ctx = await _run_b2(
        SyncCommandType.BOOKING_CANCEL,
        bk_id,
        {"reason": "Changed dates"},
        base_version=1,
    )
    assert sync_store.r1_1.bookings[bk_id].status == "CANCELLED"
    assert sync_store.r1_1.schedule_items[hb_item.id].deleted_at is not None
    assert cancel_ctx.affected_entities is not None
    budget_after_cancel_ack = next(
        a for a in cancel_ctx.affected_entities if a.entity_type == "trip_budget"
    )
    budget_after_cancel = budget_after_cancel_ack.snapshot
    assert budget_after_cancel["initial_target_budget_minor"] == "20000"
    assert budget_after_cancel["current_forecast_total_minor"] == "20000"
    assert budget_after_cancel["unbooked_estimates_minor"] == "20000"
    assert budget_after_cancel["confirmed_bookings_minor"] == "0"
    assert budget_after_cancel["actual_spending_total_minor"] == "0"
    cancelled_outbox = [
        m
        for m in sync_store.r1_1.outbox_messages
        if m["aggregate_id"] == str(bk_id) and m["status"] == "CANCELLED"
    ]
    assert len(cancelled_outbox) == 2
    assert any(
        m["event_type"] == "reminder.booking.cancelled"
        for m in sync_store.r1_1.outbox_messages
        if m["aggregate_id"] == str(bk_id)
    )

    # 5. Lodging upsert & delete.
    lodge_id = uuid4()
    out_lodge, _ = await _run_b2(
        SyncCommandType.LODGING_UPSERT,
        lodge_id,
        {
            "trip_id": str(trip.id),
            "leg_key": "leg-tokyo",
            "name": "Ryokan Asakusa",
            "check_in_local_date": "2026-12-20",
            "check_out_local_date": "2026-12-22",
            "iana_timezone": "Asia/Tokyo",
            "latitude": "35.7148",
            "longitude": "139.7967",
            "occupants": 1,
            "estimated_minor": "20000",
        },
        base_version=0,
    )
    assert out_lodge.status_code == 201
    await _run_b2(SyncCommandType.LODGING_DELETE, lodge_id, {}, base_version=1)
    assert sync_store.r1_1.trip_lodgings[lodge_id].deleted_at is not None

    # 6. Checklist CRUD: decoupled from plan_revision & DONE never creates a booking.
    plan_rev_before_cl = sync_store.r1_1.plans[plan.id].plan_revision
    bookings_before_cl = len(sync_store.r1_1.bookings)
    cl_id = uuid4()
    out_cl, _ = await _run_b2(
        SyncCommandType.CHECKLIST_ITEM_CREATE,
        cl_id,
        {
            "trip_id": str(trip.id),
            "title": "Book JR Pass",
            "phase": "BOOKING",
            "due_date": "2026-12-19",
        },
        base_version=0,
    )
    assert out_cl.status_code == 201
    assert any(
        m["event_type"] == "reminder.checklist.scheduled"
        for m in sync_store.r1_1.outbox_messages
        if m["aggregate_id"] == str(cl_id)
    )
    await _run_b2(
        SyncCommandType.CHECKLIST_ITEM_SET_STATUS,
        cl_id,
        {"status": "DONE"},
        base_version=1,
    )
    assert sync_store.r1_1.checklist_items[cl_id].status == "DONE"
    assert len(sync_store.r1_1.bookings) == bookings_before_cl
    assert sync_store.r1_1.plans[plan.id].plan_revision == plan_rev_before_cl
    assert any(
        m["event_type"] == "reminder.checklist.cancelled"
        for m in sync_store.r1_1.outbox_messages
        if m["aggregate_id"] == str(cl_id)
    )
    await _run_b2(SyncCommandType.CHECKLIST_ITEM_DELETE, cl_id, {}, base_version=2)
    assert sync_store.r1_1.checklist_items[cl_id].deleted_at is not None

    # 7. Past due checklist item skips outbox reminder scheduling cleanly.
    past_cl_id = uuid4()
    await _run_b2(
        SyncCommandType.CHECKLIST_ITEM_CREATE,
        past_cl_id,
        {
            "trip_id": str(trip.id),
            "title": "Already passed task",
            "due_date": "2026-12-10",
        },
        base_version=0,
    )
    assert not any(m["aggregate_id"] == str(past_cl_id) for m in sync_store.r1_1.outbox_messages)

    # 8. Schedule item delete returns linked place to BACKUP/UNSCHEDULED without deleting Place.
    await _run_b2(
        SyncCommandType.SCHEDULE_ITEM_DELETE,
        item1_id,
        {"return_to_backup": True},
        base_version=6,
    )
    assert place.id in sync_store.r1_1.places
    assert sync_store.r1_1.places[place.id].deleted_at is None
    wl_after = next(iter(sync_store.r1_1.wishlist_items.values()))
    assert wl_after.priority == "BACKUP"
    assert dict(wl_after.leg_assignments)["leg-tokyo"] == "UNSCHEDULED"


async def test_b2_read_and_preview_http_endpoints_and_repreview_required() -> None:
    now = datetime(2026, 12, 20, 4, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()

    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
        authorizer=authorizer,
        clock=clock,
    )
    trips_service = TripsService(uow_factory=uow_factory, authorizer=authorizer)
    sync_service = SyncService(
        uow_factory=uow_factory,
        idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, uow_factory),
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
    )
    exploration_service = ExplorationService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    execution_service = ExecutionService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock
    )
    finance_service = FinanceService(uow_factory=uow_factory, authorizer=authorizer)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_jwks_url=jwks_server.jwks_url,
            auth_audience=("authenticated",),
            auth_algorithms=(AuthAlgorithm.ES256,),
            database_enabled=False,
        )
        app = create_app(
            settings=settings,
            clock=clock,
            authorizer=authorizer,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            execution_service=execution_service,
            finance_service=finance_service,
            preview_token_signer=signer,
        )

        token = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="sub-b2-api",
            session_id="sess-b2-api",
            iat=now,
            exp=now + timedelta(hours=1),
            role="authenticated",
        )
        headers = {"Authorization": f"Bearer {token}"}

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                boot = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "b2-dev", "preferred_currency": "JPY"},
                    headers=headers,
                )
                assert boot.status_code == 201
                account_id = UUID(boot.json()["account_id"])

                # Seed PLANNING trip with start_at_utc <= now < end_at_utc (Today stays read-only).
                trip, plan, _budget, _place, _wl = _seed_planning_trip(
                    sync_store,
                    account_id=account_id,
                    now=now,
                    trip_status=TripStatus.PLANNING,
                    start_at_utc=datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC),
                    end_at_utc=datetime(2026, 12, 25, 0, 0, 0, tzinfo=UTC),
                )
                principal = Principal(
                    subject="sub-b2-api",
                    issuer=jwks_server.issuer,
                    scopes=frozenset({"trips:read", "trips:write"}),
                    internal_account_id=str(account_id),
                )
                item_a = uuid4()
                item_b = uuid4()
                for iid, key, title, ltime in (
                    (item_a, "it-a", "Morning Shrine", "09:00:00"),
                    (item_b, "it-b", "Afternoon Museum", "11:00:00"),
                ):
                    canon = validate_and_canonicalize_b2_command(
                        command_type=SyncCommandType.SCHEDULE_ITEM_CREATE,
                        entity_id=iid,
                        base_version=0,
                        raw_payload={
                            "trip_id": str(trip.id),
                            "item_key": key,
                            "title": title,
                            "leg_key": "leg-tokyo",
                            "day_index": 1,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-20",
                            "local_time": ltime,
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": 60,
                        },
                    )
                    async with uow_factory.open_for_principal(principal) as uow:
                        await execute_r1_2_b2_sync_command(
                            domain_uow=uow,
                            command_type=SyncCommandType.SCHEDULE_ITEM_CREATE,
                            auth_principal=principal,
                            account_id=account_id,
                            entity_id=iid,
                            target_trip_id=trip.id,
                            base_version=0,
                            canonical=canon,
                            operation_id=f"op-seed-{key}",
                            now=now,
                            request_id=None,
                            correlation_id=None,
                            ctx=CommandExecutionContext(),
                        )
                        await uow.commit()

                # Test all 6 GET read endpoints.
                r_sched = await client.get(f"/api/v1/trips/{trip.id}/schedule", headers=headers)
                assert r_sched.status_code == 200
                assert len(r_sched.json()["items"]) == 2

                r_bk = await client.get(f"/api/v1/trips/{trip.id}/bookings", headers=headers)
                assert r_bk.status_code == 200

                r_lg = await client.get(f"/api/v1/trips/{trip.id}/lodgings", headers=headers)
                assert r_lg.status_code == 200

                r_cf = await client.get(f"/api/v1/trips/{trip.id}/conflicts", headers=headers)
                assert r_cf.status_code == 200
                assert r_cf.json()["ordered_item_ids"] == ["it-a", "it-b"]

                r_cl = await client.get(f"/api/v1/trips/{trip.id}/checklist", headers=headers)
                assert r_cl.status_code == 200

                # Today evaluates effective_trip_state=ACTIVE while keeping stored status PLANNING.
                r_today = await client.get(
                    f"/api/v1/trips/{trip.id}/today?device_timezone=America/New_York",
                    headers=headers,
                )
                assert r_today.status_code == 200
                today_body = r_today.json()
                assert today_body["stored_trip_state"] == "PLANNING"
                assert today_body["effective_trip_state"] == "ACTIVE"
                assert [it["item_key"] for it in today_body["ordered_items"]] == ["it-a", "it-b"]
                assert sync_store.trips[trip.id].status == TripStatus.PLANNING

                # Test all 3 non-mutating Preview POST endpoints.
                r_prev = await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                    json={
                        "request": {
                            "anchor_item_id": "it-a",
                            "delta_minutes": 30,
                            "scope_leg_id": "leg-tokyo",
                            "scope_day_index": 1,
                        }
                    },
                    headers=headers,
                )
                assert r_prev.status_code == 200
                prev_data = r_prev.json()
                assert prev_data["can_apply"] is True
                assert prev_data["preview_token"].startswith("tpv1.")
                assert len(prev_data["shifted_items"]) == 2
                # Non-mutating: plan revision unchanged after preview.
                plan_rev_before = sync_store.r1_1.plans[plan.id].plan_revision
                assert plan_rev_before == 3

                r_dis = await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/disruption/preview",
                    json={
                        "request": {
                            "trigger": "BAD_WEATHER",
                            "scope_leg_id": "leg-tokyo",
                            "scope_day_index": 1,
                            "resume_after_utc": "2026-12-20T00:00:00Z",
                        }
                    },
                    headers=headers,
                )
                assert r_dis.status_code == 200
                assert r_dis.json()["operation"] == "DISRUPTION_RECOVERY"

                r_ts = await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/transport-switch/preview",
                    json={
                        "request": {
                            "from_item_id": "it-a",
                            "to_item_id": "it-b",
                            "planned_mode": "PUBLIC_TRANSIT",
                            "new_mode": "TAXI",
                            "planned_duration_minutes": 30,
                            "new_duration_minutes": 15,
                            "planned_cost_minor": "500",
                            "planned_cost_currency": "JPY",
                            "new_cost_minor": "2500",
                            "new_cost_currency": "JPY",
                        }
                    },
                    headers=headers,
                )
                assert r_ts.status_code == 200
                assert r_ts.json()["cost_delta_vs_planned_minor_str"] == "2000"

                # Stale hash on Ripple Shift apply fails closed with 409 REPREVIEW_REQUIRED.
                stale_canon = validate_and_canonicalize_b2_command(
                    command_type=SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
                    entity_id=plan.id,
                    base_version=plan_rev_before,
                    raw_payload={
                        "preview_input_hash": "0" * 64,
                        "rule_set_version": "execution-rules/v1",
                        "request": {
                            "anchor_item_id": "it-a",
                            "delta_minutes": 30,
                            "scope_leg_id": "leg-tokyo",
                            "scope_day_index": 1,
                        },
                    },
                )
                with pytest.raises(AppError) as exc_stale:
                    async with uow_factory.open_for_principal(principal) as uow:
                        await execute_r1_2_b2_sync_command(
                            domain_uow=uow,
                            command_type=SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
                            auth_principal=principal,
                            account_id=account_id,
                            entity_id=plan.id,
                            target_trip_id=trip.id,
                            base_version=plan_rev_before,
                            canonical=stale_canon,
                            operation_id="op-stale-ripple",
                            now=now,
                            request_id=None,
                            correlation_id=None,
                            ctx=CommandExecutionContext(),
                            preview_token_signer=signer,
                        )
                assert exc_stale.value.code == ErrorCode.REPREVIEW_REQUIRED
                assert exc_stale.value.extensions is not None
                assert (
                    exc_stale.value.extensions["impact_preview"]["preview_input_hash"]
                    == prev_data["preview_input_hash"]
                )
                assert exc_stale.value.extensions["server_bundle"]["trip_plan"]["id"] == str(
                    plan.id
                )

                # Valid hash + signed token succeeds and shifts both items +30 min!
                valid_canon = validate_and_canonicalize_b2_command(
                    command_type=SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
                    entity_id=plan.id,
                    base_version=plan_rev_before,
                    raw_payload={
                        "preview_input_hash": prev_data["preview_input_hash"],
                        "preview_token": prev_data["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": {
                            "anchor_item_id": "it-a",
                            "delta_minutes": 30,
                            "scope_leg_id": "leg-tokyo",
                            "scope_day_index": 1,
                        },
                    },
                )
                async with uow_factory.open_for_principal(principal) as uow:
                    out_apply = await execute_r1_2_b2_sync_command(
                        domain_uow=uow,
                        command_type=SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
                        auth_principal=principal,
                        account_id=account_id,
                        entity_id=plan.id,
                        target_trip_id=trip.id,
                        base_version=plan_rev_before,
                        canonical=valid_canon,
                        operation_id="op-apply-ripple",
                        now=now,
                        request_id=None,
                        correlation_id=None,
                        ctx=CommandExecutionContext(),
                        preview_token_signer=signer,
                    )
                    await uow.commit()
                assert out_apply.status_code == 200
                lt_a = sync_store.r1_1.schedule_items[item_a].local_time
                assert lt_a is not None
                assert lt_a.strftime("%H:%M:%S") == "09:30:00"
                lt_b = sync_store.r1_1.schedule_items[item_b].local_time
                assert lt_b is not None
                assert lt_b.strftime("%H:%M:%S") == "11:30:00"
                assert sync_store.r1_1.plans[plan.id].plan_revision == 4


def test_preview_tokens_is_python_312_syntax_compatible_for_mobile_ci_bridge() -> None:
    """Ensure preview_tokens.py & codec modules stay parseable by Python 3.12 in Mobile CI."""
    src_root = Path(__file__).resolve().parents[2] / "src" / "travel_partner"
    for rel_path in (
        "core/preview_tokens.py",
        "modules/sync/application/r1_2_b2_codec.py",
        "modules/sync/application/r1_2_b2_handlers.py",
        "modules/itinerary/application/execution_adapter.py",
        "modules/itinerary/domain/execution_transforms.py",
    ):
        src_path = src_root / rel_path
        ast.parse(
            src_path.read_text(encoding="utf-8"), filename=str(src_path), feature_version=(3, 12)
        )


async def test_b2_review_findings_f1_to_f4_unit_and_api_regressions() -> None:
    """Regression suite for independent R1.2-B2 review findings F1, F2, F3, and F4."""
    from travel_partner.modules.itinerary.domain.records import PlanSnapshotDiff
    from travel_partner.modules.sync.application.r1_1_b3_handlers import emit_plan_diff_sync_changes

    now = datetime(2026, 12, 14, 7, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()
    protector = AesGcmBookingRefProtector.from_encoded_key(TEST_KEY_HEX)

    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
        authorizer=authorizer,
        clock=clock,
    )
    trips_service = TripsService(uow_factory=uow_factory, authorizer=authorizer)
    sync_service = SyncService(
        uow_factory=uow_factory,
        idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, uow_factory),
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        booking_ref_protector=protector,
    )
    exploration_service = ExplorationService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    execution_service = ExecutionService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock
    )
    finance_service = FinanceService(uow_factory=uow_factory, authorizer=authorizer)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_jwks_url=jwks_server.jwks_url,
            auth_audience=("authenticated",),
            auth_algorithms=(AuthAlgorithm.ES256,),
            database_enabled=False,
        )
        app = create_app(
            settings=settings,
            clock=clock,
            authorizer=authorizer,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            execution_service=execution_service,
            finance_service=finance_service,
            preview_token_signer=signer,
            booking_ref_protector=protector,
        )
        token = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="sub-b2-f1-f4",
            session_id="sess-b2-f1-f4",
            iat=now,
            exp=now + timedelta(hours=1),
            role="authenticated",
        )
        headers = {"Authorization": f"Bearer {token}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            boot = await client.post(
                "/api/v1/account/bootstrap",
                json={"device_id": "b2-fix-dev", "preferred_currency": "JPY"},
                headers=headers,
            )
            assert boot.status_code == 201
            account_id = UUID(boot.json()["account_id"])

            trip, plan, budget, place1, wl1 = _seed_planning_trip(
                sync_store,
                account_id=account_id,
                now=now,
            )
            # Set place1 wishlist to MUST_GO; add place2 (unknown hours, BACKUP), unscheduled
            # DayTrip, and an unbooked LOCAL_TRANSIT budget bucket on leg-tokyo.
            wl1_must = StoredTripWishlistItem(
                id=wl1.id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=account_id,
                place_id=place1.id,
                city_key="tyo",
                priority="MUST_GO",
                leg_assignments=(("leg-tokyo", "UNSCHEDULED"),),
                opening_hours_override=None,
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            sync_store.r1_1.wishlist_items[wl1.id] = wl1_must

            place2_id = uuid4()
            place2 = StoredPlace(
                id=place2_id,
                owner_account_id=account_id,
                display_name="Meiji Jingu Shrine",
                native_name=None,
                normalized_name="meiji jingu shrine",
                city="Tokyo",
                city_key="tyo",
                country_code="JP",
                iana_timezone="Asia/Tokyo",
                address="Shibuya",
                category="sightseeing",
                latitude=35.676398,
                longitude=139.699326,
                source_type="MANUAL_USER",
                source_ref=None,
                attribution_text="",
                is_verified=False,
                opening_hours=None,  # Explicit unknown opening hours
                observed_at_utc=now,
                expires_at_utc=None,
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            sync_store.r1_1.places[place2_id] = place2
            wl2_id = uuid4()
            sync_store.r1_1.wishlist_items[wl2_id] = StoredTripWishlistItem(
                id=wl2_id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=account_id,
                place_id=place2_id,
                city_key="tyo",
                priority="BACKUP",
                leg_assignments=(("leg-tokyo", "UNSCHEDULED"),),
                opening_hours_override=None,
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )

            # Add an unscheduled DayTrip alongside dt-nikko (Day 2, return 18:00).
            dt_unsched = StoredDayTripDestination(
                id=uuid4(),
                plan_id=plan.id,
                day_trip_key="dt-kamakura-unsched",
                base_leg_key="leg-tokyo",
                city_code="KAM",
                country_code="JP",
                scheduled_day=None,
                return_minute_of_day=1080,
                place_ids=(),
                estimated_minor=3000,
                notes="",
            )
            sync_store.r1_1.plans[plan.id] = StoredTripPlan(
                id=plan.id,
                trip_id=plan.trip_id,
                scope_id=plan.scope_id,
                owner_account_id=plan.owner_account_id,
                plan_revision=plan.plan_revision,
                plan_revision_id=plan.plan_revision_id,
                rule_set_version=plan.rule_set_version,
                total_days=plan.total_days,
                expected_travelers=plan.expected_travelers,
                start_boundary=plan.start_boundary,
                end_boundary=plan.end_boundary,
                day_budget_contexts=plan.day_budget_contexts,
                wishlist_place_ids=(str(place1.id), str(place2_id)),
                bookings=plan.bookings,
                schedule_items=plan.schedule_items,
                source_candidate_route_id=plan.source_candidate_route_id,
                created_at=plan.created_at,
                updated_at=plan.updated_at,
                legs=plan.legs,
                inter_leg_transits=plan.inter_leg_transits,
                boundary_transits=plan.boundary_transits,
                day_trips=(*plan.day_trips, dt_unsched),
                needs_review=plan.needs_review,
                materialized_events=plan.materialized_events,
            )

            # Seed an active unbooked LOCAL_TRANSIT budget bucket (3,000 JPY) on leg-tokyo.
            fx_seed = next(iter(sync_store.r1_1.fx_snapshots.values()))
            est_local_tyo = StoredBudgetEstimateItem(
                id=uuid4(),
                budget_state_id=budget.id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=account_id,
                estimate_key="est-local-transit-tyo",
                level="DESTINATION_MAIN_STOP",
                source_ref_id="leg-tokyo",
                category="LOCAL_TRANSIT",
                unit_basis="GROUP_FLAT",
                unit_amount_minor=3000,
                days_applied=1,
                nights_applied=0,
                room_capacity=1,
                vehicle_capacity=1,
                trips_count=1,
                source_amount_minor=3000,
                source_currency="JPY",
                converted_trip_minor=3000,
                trip_currency="JPY",
                currency_registry_version=CURRENCY_REGISTRY_VERSION,
                fx_snapshot_id=fx_seed.id,
                fx_snapshot=fx_seed,
                included_in_main_ticket=False,
                country_code="JP",
                is_reentry_surcharge=False,
                is_active=True,
                notes="",
                created_at=now,
                updated_at=now,
            )
            sync_store.r1_1.estimates[budget.id].append(est_local_tyo)
            sync_store.r1_1.budgets[budget.id] = StoredTripBudgetState(
                id=budget.id,
                trip_id=budget.trip_id,
                scope_id=budget.scope_id,
                owner_account_id=budget.owner_account_id,
                trip_currency=budget.trip_currency,
                currency_registry_version=budget.currency_registry_version,
                initial_target_budget_status="SET",
                initial_target_budget_minor=23000,
                baseline_set_at_utc=now,
                baseline_source_revision=1,
                forecast_revision=1,
                version=1,
                created_at=now,
                updated_at=now,
                estimates=(*budget.estimates, est_local_tyo),
                forecast_history=(),
                booking_commitments=(),
            )

            async def _cmd(
                op_id: str,
                command_type: str,
                entity_id: UUID,
                payload: dict[str, Any],
                *,
                base_version: int | None = None,
            ) -> httpx.Response:
                body: dict[str, Any] = {
                    "operation_id": op_id,
                    "device_id": "b2-fix-dev",
                    "sync_protocol_version": 3,
                    "command_type": command_type,
                    "entity_id": str(entity_id),
                    "client_created_at": now.isoformat(),
                    "payload": payload,
                }
                if base_version is not None:
                    body["base_version"] = base_version
                return await client.post("/api/v1/sync/commands", json=body, headers=headers)

            # ------------------------------------------------------------------
            # F1: Live Red conflict evaluation on schedule.item.create & update
            # ------------------------------------------------------------------
            it1_id = uuid4()
            r1 = await _cmd(
                "f1-c1",
                "schedule.item.create",
                it1_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-f1-1",
                    "title": "Senso-ji Morning",
                    "leg_key": "leg-tokyo",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",  # Monday: Senso-ji open 06:00-17:00
                    "local_time": "10:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "place_id": str(place1.id),
                },
                base_version=0,
            )
            assert r1.status_code == 201, r1.text
            rev_after_1 = sync_store.r1_1.plans[plan.id].plan_revision

            # Overlapping create (10:30-11:30) MUST fail closed with 422 and zero partial writes!
            bad_overlap_id = uuid4()
            r_ov = await _cmd(
                "f1-c-overlap",
                "schedule.item.create",
                bad_overlap_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-f1-overlap",
                    "title": "Overlapping Walk",
                    "leg_key": "leg-tokyo",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "10:30:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
                base_version=0,
            )
            assert r_ov.status_code == 422
            ov_body = r_ov.json()
            assert "RED_CONFLICTS_REQUIRE_DECISION" in ov_body["blocking_reasons"]
            assert "SCHEDULE_OVERLAP_OR_TRAVEL_GAP" in ov_body["blocking_reasons"]
            assert ov_body["required_decisions"] == ["it-f1-overlap"]
            assert len(ov_body["impact_preview"]["red_errors"]) == 1
            assert bad_overlap_id not in sync_store.r1_1.schedule_items
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_after_1

            # Unknown opening hours (place2) & non-overlapping 12:00 MUST succeed (never blocked!).
            it2_id = uuid4()
            r2 = await _cmd(
                "f1-c2-unknown-hours",
                "schedule.item.create",
                it2_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-f1-2",
                    "title": "Meiji Jingu Visit",
                    "leg_key": "leg-tokyo",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "12:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "place_id": str(place2_id),
                },
                base_version=0,
            )
            assert r2.status_code == 201, r2.text
            assert sync_store.r1_1.schedule_items[it2_id].plan_status == "SCHEDULED"

            # Updating it2 from 12:00 -> 10:30 MUST fail closed with 422 and zero mutation!
            r_upd_ov = await _cmd(
                "f1-upd-overlap",
                "schedule.item.update",
                it2_id,
                {"local_time": "10:30:00"},
                base_version=1,
            )
            assert r_upd_ov.status_code == 422
            assert "SCHEDULE_OVERLAP_OR_TRAVEL_GAP" in r_upd_ov.json()["blocking_reasons"]
            assert sync_store.r1_1.schedule_items[it2_id].version == 1
            lt_it2 = sync_store.r1_1.schedule_items[it2_id].local_time
            assert lt_it2 is not None and lt_it2.strftime("%H:%M:%S") == "12:00:00"

            # Closed-hours create (Senso-ji closes 17:00 on Monday) MUST fail closed with 422!
            r_closed = await _cmd(
                "f1-c-closed",
                "schedule.item.create",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-f1-closed",
                    "title": "Late Senso-ji",
                    "leg_key": "leg-tokyo",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "18:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "place_id": str(place1.id),
                },
                base_version=0,
            )
            assert r_closed.status_code == 422
            assert "PLACE_CLOSED" in r_closed.json()["blocking_reasons"]

            # Confirmed HARD_BOOKING (14:00-15:00, 15m check-in buffer) rejects encroaching create!
            hb_bk_id = uuid4()
            r_hb = await _cmd(
                "f1-hb-create",
                "booking.upsert",
                hb_bk_id,
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-museum-ticket",
                    "title": "Ghibli Museum Ticket",
                    "is_hard_booking": True,
                    "target_kind": "LEG",
                    "target_id": "leg-tokyo",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "14:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "check_in_buffer_minutes": 15,
                    "source_amount_minor": "4000",
                    "source_currency": "JPY",
                },
                base_version=0,
            )
            assert r_hb.status_code == 201, r_hb.text

            r_hb_ov = await _cmd(
                "f1-c-over-hb",
                "schedule.item.create",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-over-hb",
                    "title": "Encroaching Lunch",
                    "leg_key": "leg-tokyo",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "13:15:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 45,  # ends 14:00 > 13:45 deadline
                },
                base_version=0,
            )
            assert r_hb_ov.status_code == 422
            assert "HARD_BOOKING_ENCROACHMENT" in r_hb_ov.json()["blocking_reasons"]

            # Explicit allow_needs_review=True saves NEEDS_REVIEW + open NeedsReview, keeping Red!
            nr_item_id = uuid4()
            r_nr_ok = await _cmd(
                "f1-c-allow-nr",
                "schedule.item.create",
                nr_item_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-f1-nr",
                    "title": "Confirmed NeedsReview Overlap",
                    "leg_key": "leg-tokyo",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "10:30:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 30,
                    "allow_needs_review": True,
                },
                base_version=0,
            )
            assert r_nr_ok.status_code == 201, r_nr_ok.text
            assert sync_store.r1_1.schedule_items[nr_item_id].plan_status == "NEEDS_REVIEW"
            assert any(
                nr.source_id == "it-f1-nr" and nr.resolution_status == "OPEN"
                for nr in sync_store.r1_1.plans[plan.id].needs_review
            )
            r_cf = await client.get(f"/api/v1/trips/{trip.id}/conflicts", headers=headers)
            assert r_cf.status_code == 200
            assert any(
                err["code"] == "SCHEDULE_OVERLAP_OR_TRAVEL_GAP"
                and "it-f1-nr" in err["affected_item_ids"]
                for err in r_cf.json()["red_errors"]
            )
            # Resolving the conflict via schedule.item.update clears NEEDS_REVIEW -> SCHEDULED!
            r_nr_clear = await _cmd(
                "f1-u-clear-nr",
                "schedule.item.update",
                nr_item_id,
                {"local_time": "08:00:00"},
                base_version=1,
            )
            assert r_nr_clear.status_code == 200, r_nr_clear.text
            assert sync_store.r1_1.schedule_items[nr_item_id].plan_status == "SCHEDULED"
            assert all(
                nr.resolution_status == "RESOLVED"
                for nr in sync_store.r1_1.plans[plan.id].needs_review
                if nr.source_id == "it-f1-nr"
            )

            # ------------------------------------------------------------------
            # F2: Transport switch persists BUDGET_COST_IMPACT atomically
            # ------------------------------------------------------------------
            # Budget: Baseline=23,000; Forecast=20,000(lodging)+3,000(local)+4,000(bk)=27,000
            b_before = (await client.get(f"/api/v1/trips/{trip.id}/budget", headers=headers)).json()
            assert b_before["current_forecast"]["total_minor"] == "27000"
            assert b_before["initial_target_baseline"]["amount_minor"] == "23000"
            assert b_before["actual_spending"]["total_minor"] == "0"
            bv_before = b_before["version"]

            ts_req_drop = {
                "from_item_id": "it-f1-1",
                "to_item_id": "it-f1-2",
                "planned_mode": "TAXI",
                "new_mode": "WALK",
                "planned_duration_minutes": 15,
                "new_duration_minutes": 30,
                "planned_cost_minor": "1500",
                "planned_cost_currency": "JPY",
                "new_cost_minor": "0",
                "new_cost_currency": "JPY",
            }
            r_tsp1 = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/transport-switch/preview",
                json={"request": ts_req_drop},
                headers=headers,
            )
            assert r_tsp1.status_code == 200
            tsp1 = r_tsp1.json()
            assert tsp1["cost_delta_vs_planned_minor_str"] == "-1500"
            r_tsa1 = await _cmd(
                "f2-ts-drop",
                "schedule.transport.switch",
                plan.id,
                {
                    "preview_input_hash": tsp1["preview_input_hash"],
                    "preview_token": tsp1["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_req_drop,
                    "expected_versions": {"budget_version": bv_before},
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_tsa1.status_code == 200, r_tsa1.text
            tsa1_aff = {e["entity_type"]: e for e in r_tsa1.json()["affected_entities"]}
            assert "trip_budget" in tsa1_aff
            assert tsa1_aff["trip_budget"]["committed_version"] == bv_before + 1
            b_after1 = (await client.get(f"/api/v1/trips/{trip.id}/budget", headers=headers)).json()
            # Forecast drops by EXACT -1,500 JPY (27,000 -> 25,500); baseline & actual untouched!
            assert b_after1["current_forecast"]["total_minor"] == "25500"
            assert b_after1["initial_target_baseline"]["amount_minor"] == "23000"
            assert b_after1["actual_spending"]["total_minor"] == "0"
            assert b_after1["current_forecast"]["confirmed_bookings_minor"] == "4000"
            est_map1 = {e["estimate_key"]: e for e in b_after1["current_forecast"]["estimates"]}
            assert est_map1["est-hotel-tyo"]["converted_trip_minor"] == "20000"
            assert est_map1["est-local-transit-tyo"]["converted_trip_minor"] == "1500"

            # Subsequent switch on SAME segment WALK (0) -> TAXI (2000) raises forecast +2,000!
            ts_req_up = {
                "from_item_id": "it-f1-1",
                "to_item_id": "it-f1-2",
                "planned_mode": "WALK",
                "new_mode": "TAXI",
                "planned_duration_minutes": 30,
                "new_duration_minutes": 15,
                "planned_cost_minor": "0",
                "planned_cost_currency": "JPY",
                "new_cost_minor": "2000",
                "new_cost_currency": "JPY",
            }
            r_tsp2 = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/transport-switch/preview",
                json={"request": ts_req_up},
                headers=headers,
            )
            assert r_tsp2.status_code == 200
            tsp2 = r_tsp2.json()
            r_tsa2 = await _cmd(
                "f2-ts-up",
                "schedule.transport.switch",
                plan.id,
                {
                    "preview_input_hash": tsp2["preview_input_hash"],
                    "preview_token": tsp2["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_req_up,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_tsa2.status_code == 200
            b_after2 = (await client.get(f"/api/v1/trips/{trip.id}/budget", headers=headers)).json()
            assert b_after2["current_forecast"]["total_minor"] == "27500"
            assert b_after2["initial_target_baseline"]["amount_minor"] == "23000"

            # Unknown price (new_cost_minor=None) MUST NOT fabricate 0 or mutate budget!
            bv_before_unk = b_after2["version"]
            ts_req_unk = {
                "from_item_id": "it-f1-1",
                "to_item_id": "it-f1-2",
                "planned_mode": "TAXI",
                "new_mode": "PUBLIC_TRANSIT",
                "planned_duration_minutes": 15,
                "new_duration_minutes": 25,
            }
            r_tsp_unk = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/transport-switch/preview",
                json={"request": ts_req_unk},
                headers=headers,
            )
            assert r_tsp_unk.status_code == 200
            tsp_unk = r_tsp_unk.json()
            r_tsa_unk = await _cmd(
                "f2-ts-unknown",
                "schedule.transport.switch",
                plan.id,
                {
                    "preview_input_hash": tsp_unk["preview_input_hash"],
                    "preview_token": tsp_unk["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_req_unk,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_tsa_unk.status_code == 200
            assert "trip_budget" not in {
                e["entity_type"] for e in r_tsa_unk.json()["affected_entities"]
            }
            assert sync_store.r1_1.budgets[budget.id].version == bv_before_unk

            # Unbooked TAXI -> WALK on a leg with NO LOCAL_TRANSIT estimate (only unrelated
            # LODGING) MUST NOT blindly subtract from unrelated LODGING while recording revision!
            it_kyo_1 = uuid4()
            it_kyo_2 = uuid4()
            for op_k, iid, ikey, ltime in (
                ("f2-kyo-1", it_kyo_1, "it-kyo-a", "09:00:00"),
                ("f2-kyo-2", it_kyo_2, "it-kyo-b", "11:00:00"),
            ):
                r_kc = await _cmd(
                    op_k,
                    "schedule.item.create",
                    iid,
                    {
                        "trip_id": str(trip.id),
                        "item_key": ikey,
                        "title": f"Kyoto {ikey}",
                        "leg_key": "leg-kyoto",
                        "day_index": 4,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-24",
                        "local_time": ltime,
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    },
                    base_version=0,
                )
                assert r_kc.status_code == 201, r_kc.text

            b_before_kyo = (
                await client.get(f"/api/v1/trips/{trip.id}/budget", headers=headers)
            ).json()
            bv_before_kyo_ts = b_before_kyo["version"]
            fc_before_kyo_ts = b_before_kyo["current_forecast"]["total_minor"]
            ts_kyo_req = {
                "from_item_id": "it-kyo-a",
                "to_item_id": "it-kyo-b",
                "planned_mode": "TAXI",
                "new_mode": "WALK",
                "planned_duration_minutes": 15,
                "new_duration_minutes": 30,
                "planned_cost_minor": "1500",
                "planned_cost_currency": "JPY",
                "new_cost_minor": "0",
                "new_cost_currency": "JPY",
            }
            r_tsp_kyo = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/transport-switch/preview",
                json={"request": ts_kyo_req},
                headers=headers,
            )
            assert r_tsp_kyo.status_code == 200
            tsp_kyo = r_tsp_kyo.json()
            r_tsa_kyo = await _cmd(
                "f2-ts-kyo-no-local",
                "schedule.transport.switch",
                plan.id,
                {
                    "preview_input_hash": tsp_kyo["preview_input_hash"],
                    "preview_token": tsp_kyo["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_kyo_req,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_tsa_kyo.status_code == 200
            assert "trip_budget" in {
                e["entity_type"] for e in r_tsa_kyo.json()["affected_entities"]
            }
            b_after_kyo = (
                await client.get(f"/api/v1/trips/{trip.id}/budget", headers=headers)
            ).json()
            assert b_after_kyo["version"] == bv_before_kyo_ts + 1
            # Unrelated LODGING (est-hotel-tyo = 20,000) MUST NOT be reduced!
            assert b_after_kyo["current_forecast"]["total_minor"] == fc_before_kyo_ts
            assert (
                next(
                    e
                    for e in b_after_kyo["current_forecast"]["estimates"]
                    if e["estimate_key"] == "est-hotel-tyo"
                )["converted_trip_minor"]
                == "20000"
            )

            # Booked-detach switch keeps booking NEEDS_REVIEW & CONFIRMED commitment intact!
            ts_req_det = {
                "from_item_id": "it-f1-1",
                "to_item_id": "it-f1-2",
                "planned_mode": "TRAIN",
                "new_mode": "BUS",
                "planned_duration_minutes": 30,
                "new_duration_minutes": 40,
                "new_cost_minor": "1200",
                "new_cost_currency": "JPY",
                "inter_leg_booking_id": "bk-museum-ticket",
                "confirm_hard_booking_detach": True,
            }
            r_tsp_det = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/transport-switch/preview",
                json={"request": ts_req_det},
                headers=headers,
            )
            assert r_tsp_det.status_code == 200
            tsp_det = r_tsp_det.json()
            r_tsa_det = await _cmd(
                "f2-ts-detach",
                "schedule.transport.switch",
                plan.id,
                {
                    "preview_input_hash": tsp_det["preview_input_hash"],
                    "preview_token": tsp_det["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_req_det,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_tsa_det.status_code == 200
            assert sync_store.r1_1.bookings[hb_bk_id].status == "NEEDS_REVIEW"
            b_after_det = (
                await client.get(f"/api/v1/trips/{trip.id}/budget", headers=headers)
            ).json()
            assert b_after_det["current_forecast"]["confirmed_bookings_minor"] == "4000"
            assert b_after_det["current_forecast"]["total_minor"] == "26700"  # 20k+1.5k+1.2k+4k

            # ------------------------------------------------------------------
            # F3: DayTrip scheduled_day & return_minute_of_day validation
            # ------------------------------------------------------------------
            # dt-nikko is scheduled on Day 2 (return 18:00). Day 1 MUST fail closed!
            bad_dt_day_id = uuid4()
            r_dt_wrong = await _cmd(
                "f3-wrong-day",
                "schedule.item.create",
                bad_dt_day_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-nikko-wrong-day",
                    "title": "Toshogu Shrine",
                    "leg_key": "leg-tokyo",
                    "day_trip_key": "dt-nikko",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "16:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
                base_version=0,
            )
            assert r_dt_wrong.status_code == 422
            assert "DAY_TRIP_DAY_MISMATCH" in r_dt_wrong.json()["blocking_reasons"]
            assert bad_dt_day_id not in sync_store.r1_1.schedule_items

            # Unscheduled DayTrip MUST fail closed!
            r_dt_unsched = await _cmd(
                "f3-unsched",
                "schedule.item.create",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-kamakura",
                    "title": "Great Buddha",
                    "leg_key": "leg-tokyo",
                    "day_trip_key": "dt-kamakura-unsched",
                    "day_index": 2,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-22",
                    "local_time": "10:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
                base_version=0,
            )
            assert r_dt_unsched.status_code == 422
            assert "DAY_TRIP_UNSCHEDULED" in r_dt_unsched.json()["blocking_reasons"]

            # Return-window overflow (17:30 + 60m = 18:30 > 18:00) MUST fail closed!
            r_dt_ret = await _cmd(
                "f3-ret-overflow",
                "schedule.item.create",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-nikko-late",
                    "title": "Late Lake Chuzenji",
                    "leg_key": "leg-tokyo",
                    "day_trip_key": "dt-nikko",
                    "day_index": 2,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-22",
                    "local_time": "17:30:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
                base_version=0,
            )
            assert r_dt_ret.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_dt_ret.json()["blocking_reasons"]

            # Valid Day-2 Nikko item inside return window (10:00-11:00) MUST succeed!
            nikko_ok_id = uuid4()
            r_dt_ok = await _cmd(
                "f3-ok-day2",
                "schedule.item.create",
                nikko_ok_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-nikko-day2",
                    "title": "Nikko Toshogu",
                    "leg_key": "leg-tokyo",
                    "day_trip_key": "dt-nikko",
                    "day_index": 2,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-22",
                    "local_time": "10:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "place_id": str(place1.id),  # Second visit of place1 in leg-tokyo (for F4!)
                },
                base_version=0,
            )
            assert r_dt_ok.status_code == 201, r_dt_ok.text

            # Updating valid Day-2 Nikko item to Day 1 or past return window MUST fail closed!
            r_dt_upd_bad = await _cmd(
                "f3-upd-day1",
                "schedule.item.update",
                nikko_ok_id,
                {"day_index": 1},
                base_version=1,
            )
            assert r_dt_upd_bad.status_code == 422
            assert "DAY_TRIP_DAY_MISMATCH" in r_dt_upd_bad.json()["blocking_reasons"]
            assert sync_store.r1_1.schedule_items[nikko_ok_id].day_index == 2

            r_dt_upd_late = await _cmd(
                "f3-upd-late",
                "schedule.item.update",
                nikko_ok_id,
                {"local_time": "17:30:00"},
                base_version=1,
            )
            assert r_dt_upd_late.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_dt_upd_late.json()["blocking_reasons"]

            # Preview targeting dt-nikko on Day 1 MUST also fail closed!
            r_dt_prev_bad = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={
                    "request": {
                        "anchor_item_id": "it-nikko-day2",
                        "delta_minutes": 15,
                        "scope_leg_id": "leg-tokyo",
                        "scope_day_index": 1,
                        "scope_day_trip_id": "dt-nikko",
                    }
                },
                headers=headers,
            )
            assert r_dt_prev_bad.status_code == 422
            assert "DAY_TRIP_DAY_MISMATCH" in r_dt_prev_bad.json()["blocking_reasons"]

            # Booking upsert targeting dt-nikko on wrong day rejected; omitted day defaults Day 2!
            r_dt_bk_bad = await _cmd(
                "f3-bk-wrong-day",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nikko-bad",
                    "title": "Nikko Express Bad",
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-nikko",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "08:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
                base_version=0,
            )
            assert r_dt_bk_bad.status_code == 422
            assert "DAY_TRIP_DAY_MISMATCH" in r_dt_bk_bad.json()["blocking_reasons"]

            dt_bk_ok_id = uuid4()
            r_dt_bk_ok = await _cmd(
                "f3-bk-ok",
                "booking.upsert",
                dt_bk_ok_id,
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nikko-pass",
                    "title": "Nikko Shrine Pass",
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-nikko",
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-22",
                    "local_time": "14:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
                base_version=0,
            )
            assert r_dt_bk_ok.status_code == 201, r_dt_bk_ok.text
            linked_dt_hb = next(
                it for it in sync_store.r1_1.schedule_items.values() if it.booking_id == dt_bk_ok_id
            )
            assert linked_dt_hb.day_index == 2  # Defaulted to dt.scheduled_day=2, NOT leg start 1!

            # ------------------------------------------------------------------
            # F4: Wishlist assignments stay synchronized with surviving visits
            # ------------------------------------------------------------------
            # place1 currently has TWO active visits in leg-tokyo: it-f1-1 (Day 1) & it-nikko-day2
            assert dict(sync_store.r1_1.wishlist_items[wl1.id].leg_assignments)["leg-tokyo"] == (
                "SCHEDULED"
            )
            assert sync_store.r1_1.wishlist_items[wl1.id].priority == "MUST_GO"

            # Deleting Day 1 visit ONLY MUST keep leg-tokyo=SCHEDULED and priority=MUST_GO!
            r_del_one = await _cmd(
                "f4-del-first-visit",
                "schedule.item.delete",
                it1_id,
                {"return_to_backup": True},
                base_version=sync_store.r1_1.schedule_items[it1_id].version,
            )
            assert r_del_one.status_code == 200, r_del_one.text
            assert dict(sync_store.r1_1.wishlist_items[wl1.id].leg_assignments)["leg-tokyo"] == (
                "SCHEDULED"
            )
            assert sync_store.r1_1.wishlist_items[wl1.id].priority == "MUST_GO"

            # Deleting the LAST surviving visit of place1 MUST flip leg-tokyo=UNSCHEDULED + BACKUP!
            r_del_last = await _cmd(
                "f4-del-last-visit",
                "schedule.item.delete",
                nikko_ok_id,
                {"return_to_backup": True},
                base_version=sync_store.r1_1.schedule_items[nikko_ok_id].version,
            )
            assert r_del_last.status_code == 200, r_del_last.text
            assert "wishlist_item" in {
                e["entity_type"] for e in r_del_last.json()["affected_entities"]
            }
            assert dict(sync_store.r1_1.wishlist_items[wl1.id].leg_assignments)["leg-tokyo"] == (
                "UNSCHEDULED"
            )
            assert sync_store.r1_1.wishlist_items[wl1.id].priority == "BACKUP"

            # Same-city place replacement via schedule.item.update (place2 -> place1):
            # place2 MUST flip to UNSCHEDULED and place1 MUST flip to SCHEDULED!
            assert dict(sync_store.r1_1.wishlist_items[wl2_id].leg_assignments)["leg-tokyo"] == (
                "SCHEDULED"
            )
            r_swap_place = await _cmd(
                "f4-replace-place",
                "schedule.item.update",
                it2_id,
                {"place_id": str(place1.id)},
                base_version=sync_store.r1_1.schedule_items[it2_id].version,
            )
            assert r_swap_place.status_code == 200, r_swap_place.text
            wl_acks = [
                e
                for e in r_swap_place.json()["affected_entities"]
                if e["entity_type"] == "wishlist_item"
            ]
            assert len(wl_acks) == 2
            assert dict(sync_store.r1_1.wishlist_items[wl2_id].leg_assignments)["leg-tokyo"] == (
                "UNSCHEDULED"
            )
            assert dict(sync_store.r1_1.wishlist_items[wl1.id].leg_assignments)["leg-tokyo"] == (
                "SCHEDULED"
            )

            # Moving item from leg-tokyo to leg-kyoto updates BOTH legs in ONE version bump!
            wl1_ver_before_move = sync_store.r1_1.wishlist_items[wl1.id].version
            r_move_leg = await _cmd(
                "f4-move-leg",
                "schedule.item.update",
                it2_id,
                {"leg_key": "leg-kyoto", "day_index": 4, "local_date": "2026-12-24"},
                base_version=sync_store.r1_1.schedule_items[it2_id].version,
            )
            assert r_move_leg.status_code == 200, r_move_leg.text
            wl1_moved = sync_store.r1_1.wishlist_items[wl1.id]
            assert wl1_moved.version == wl1_ver_before_move + 1
            assert dict(wl1_moved.leg_assignments)["leg-tokyo"] == "UNSCHEDULED"
            assert dict(wl1_moved.leg_assignments)["leg-kyoto"] == "SCHEDULED"

            # v2 structural retirement (emit_plan_diff_sync_changes) keeps surviving leg SCHEDULED!
            # Schedule place1 again on leg-tokyo Day 1, then simulate v2 retiring ONLY leg-kyoto.
            it_tyo_surv_id = uuid4()
            r_surv = await _cmd(
                "f4-recreate-tyo",
                "schedule.item.create",
                it_tyo_surv_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-tyo-surv",
                    "title": "Senso-ji Surviving",
                    "leg_key": "leg-tokyo",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-21",
                    "local_time": "09:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 45,
                    "place_id": str(place1.id),
                },
                base_version=0,
            )
            assert r_surv.status_code == 201, r_surv.text
            assert dict(sync_store.r1_1.wishlist_items[wl1.id].leg_assignments) == {
                "leg-kyoto": "SCHEDULED",
                "leg-tokyo": "SCHEDULED",
            }

            principal_v2 = Principal(
                subject="sub-b2-f1-f4",
                issuer=jwks_server.issuer,
                scopes=frozenset({"trips:read", "trips:write"}),
                internal_account_id=str(account_id),
            )
            kyoto_item = sync_store.r1_1.schedule_items[it2_id]
            retired_kyoto_item = dc_replace(
                kyoto_item,
                leg_key=None,
                day_index=None,
                plan_status="UNSCHEDULED",
                version=kyoto_item.version + 1,
                updated_at=now,
            )
            sync_store.r1_1.schedule_items[it2_id] = retired_kyoto_item
            v2_aff: list[Any] = []
            async with uow_factory.open_for_principal(principal_v2) as uow:
                await emit_plan_diff_sync_changes(
                    uow,
                    trip=trip,
                    diff=PlanSnapshotDiff(
                        plan=sync_store.r1_1.plans[plan.id],
                        changed_bookings=(),
                        changed_schedule_items=(retired_kyoto_item,),
                    ),
                    operation_id="op-v2-retire-kyoto",
                    now=now,
                    sync_protocol_version=3,
                    affected=v2_aff,
                )
                await uow.commit()
            assert dict(sync_store.r1_1.wishlist_items[wl1.id].leg_assignments) == {
                "leg-kyoto": "UNSCHEDULED",
                "leg-tokyo": "SCHEDULED",
            }
            assert any(a.entity_type == "wishlist_item" for a in v2_aff)

            # Multi-item Disruption SWAP_WITH_BACKUP: swap place1 (only Tokyo visit) for place2!
            dis_req = {
                "trigger": "PLACE_CLOSED",
                "scope_leg_id": "leg-tokyo",
                "scope_day_index": 1,
                "resume_after_utc": "2026-12-20T23:00:00Z",
                "disrupted_item_id": "it-tyo-surv",
                "decisions": {
                    "item_actions": {
                        "it-tyo-surv": {
                            "action": "SWAP_WITH_BACKUP",
                            "backup_place_id": str(place2_id),
                            "return_to_backup": True,
                        }
                    }
                },
            }
            r_dis_p = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/disruption/preview",
                json={"request": dis_req},
                headers=headers,
            )
            assert r_dis_p.status_code == 200, r_dis_p.text
            dis_p = r_dis_p.json()
            assert dis_p["can_apply"] is True
            r_dis_a = await _cmd(
                "f4-disruption-swap",
                "schedule.disruption.apply",
                plan.id,
                {
                    "preview_input_hash": dis_p["preview_input_hash"],
                    "preview_token": dis_p["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": dis_req,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_dis_a.status_code == 200, r_dis_a.text
            assert dict(sync_store.r1_1.wishlist_items[wl1.id].leg_assignments)["leg-tokyo"] == (
                "UNSCHEDULED"
            )
            assert sync_store.r1_1.wishlist_items[wl1.id].priority == "BACKUP"
            assert dict(sync_store.r1_1.wishlist_items[wl2_id].leg_assignments)["leg-tokyo"] == (
                "SCHEDULED"
            )


async def test_b2_rereview_f3_execution_day_trip_window_and_f5_needs_review_guard() -> None:
    """Unit/API regression suite for R1.2-B2 re-review findings F3 (execution) and F5."""
    now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()
    protector = AesGcmBookingRefProtector.from_encoded_key(TEST_KEY_HEX)
    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
        authorizer=authorizer,
        clock=clock,
    )
    trips_service = TripsService(uow_factory=uow_factory, authorizer=authorizer)
    sync_service = SyncService(
        uow_factory=uow_factory,
        idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, uow_factory),
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        booking_ref_protector=protector,
    )
    exploration_service = ExplorationService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    execution_service = ExecutionService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock
    )
    finance_service = FinanceService(uow_factory=uow_factory, authorizer=authorizer)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_jwks_url=jwks_server.jwks_url,
            auth_audience=("authenticated",),
            auth_algorithms=(AuthAlgorithm.ES256,),
            database_enabled=False,
        )
        app = create_app(
            settings=settings,
            clock=clock,
            authorizer=authorizer,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            execution_service=execution_service,
            finance_service=finance_service,
            preview_token_signer=signer,
            booking_ref_protector=protector,
        )
        token = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="sub-b2-rerev-f3-f5",
            session_id="sess-b2-rerev-f3-f5",
            iat=now,
            exp=now + timedelta(hours=1),
            role="authenticated",
        )
        headers = {"Authorization": f"Bearer {token}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            boot = await client.post(
                "/api/v1/account/bootstrap",
                json={"device_id": "dev-b2-rerev", "preferred_currency": "JPY"},
                headers=headers,
            )
            assert boot.status_code == 201
            account_id = UUID(boot.json()["account_id"])

            trip, plan, _budget, _place1, _wl1 = _seed_planning_trip(
                sync_store, account_id=account_id, now=now
            )
            leg_tyo = plan.legs[0]

            async def _cmd(
                op_id: str,
                ctype: str,
                eid: UUID,
                payload: dict[str, Any],
                *,
                base_version: int | None,
            ) -> httpx.Response:
                body: dict[str, Any] = {
                    "operation_id": op_id,
                    "device_id": "dev-b2-rerev",
                    "sync_protocol_version": 3,
                    "command_type": ctype,
                    "entity_id": str(eid),
                    "client_created_at": now.isoformat(),
                    "payload": payload,
                }
                if base_version is not None:
                    body["base_version"] = base_version
                return await client.post("/api/v1/sync/commands", json=body, headers=headers)

            # -----------------------------------------------------------------
            # F3: Execution preview + locked Apply enforce DayTrip return cutoff
            # -----------------------------------------------------------------
            it_prot_id = uuid4()
            it_a_id = uuid4()
            it_b_id = uuid4()
            assert (
                await _cmd(
                    "f3-prot",
                    "schedule.item.create",
                    it_prot_id,
                    {
                        "trip_id": str(trip.id),
                        "item_key": "it-dt-prot",
                        "title": "Pinned Shrine",
                        "fixity": "PINNED",
                        "leg_key": leg_tyo.leg_key,
                        "day_trip_key": "dt-nikko",
                        "day_index": 2,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-22",
                        "local_time": "15:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 30,
                    },
                    base_version=0,
                )
            ).status_code == 201
            assert (
                await _cmd(
                    "f3-a",
                    "schedule.item.create",
                    it_a_id,
                    {
                        "trip_id": str(trip.id),
                        "item_key": "it-dt-a",
                        "title": "Nikko Tea",
                        "leg_key": leg_tyo.leg_key,
                        "day_trip_key": "dt-nikko",
                        "day_index": 2,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-22",
                        "local_time": "16:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 30,
                    },
                    base_version=0,
                )
            ).status_code == 201
            assert (
                await _cmd(
                    "f3-b",
                    "schedule.item.create",
                    it_b_id,
                    {
                        "trip_id": str(trip.id),
                        "item_key": "it-dt-b",
                        "title": "Nikko Souvenirs",
                        "leg_key": leg_tyo.leg_key,
                        "day_trip_key": "dt-nikko",
                        "day_index": 2,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-22",
                        "local_time": "17:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 30,
                    },
                    base_version=0,
                )
            ).status_code == 201

            # 1) Exact reviewer repro: +60m moves it-dt-a -> 17:30-18:00 (exact cutoff OK)
            #    and it-dt-b -> 18:00-18:30 (EXCEEDS 18:00)! Preview MUST set can_apply=False
            #    and Apply MUST reject 422 with ZERO partial writes (it-dt-a stays 16:30!).
            rev_before_f3 = sync_store.r1_1.plans[plan.id].plan_revision
            rip_overflow_req = {
                "anchor_item_id": "it-dt-a",
                "delta_minutes": 60,
                "scope_leg_id": leg_tyo.leg_key,
                "scope_day_index": 2,
                "scope_day_trip_id": "dt-nikko",
            }
            r_rp_ov = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={"request": rip_overflow_req},
                headers=headers,
            )
            assert r_rp_ov.status_code == 200, r_rp_ov.text
            rp_ov = r_rp_ov.json()
            assert rp_ov["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_ov["blocking_reason_codes"]
            dt_reds = [
                e
                for e in rp_ov["resulting_conflicts"]["red_errors"]
                if e["code"] == "DAY_TRIP_RETURN_WINDOW_EXCEEDED"
            ]
            assert len(dt_reds) == 1
            assert dt_reds[0]["affected_item_ids"] == ["it-dt-b"]

            r_ra_ov = await _cmd(
                "f3-rip-overflow-apply",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_ov["preview_input_hash"],
                    "preview_token": rp_ov["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_overflow_req,
                },
                base_version=rev_before_f3,
            )
            assert r_ra_ov.status_code == 422, r_ra_ov.text
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ra_ov.json()["blocking_reasons"]
            assert r_ra_ov.json()["required_decisions"] == ["it-dt-b"]
            # Zero partial writes!
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_before_f3
            assert sync_store.r1_1.schedule_items[it_a_id].local_time == time(16, 30, 0)
            assert sync_store.r1_1.schedule_items[it_b_id].local_time == time(17, 0, 0)
            assert sync_store.r1_1.schedule_items[it_prot_id].local_time == time(15, 0, 0)

            # 2) KEEP_NEEDS_REVIEW MUST NOT bypass DayTrip return cutoff!
            rip_keep_nr_req = {
                **rip_overflow_req,
                "decisions": {"item_actions": {"it-dt-b": {"action": "KEEP_NEEDS_REVIEW"}}},
            }
            r_rp_knr = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={"request": rip_keep_nr_req},
                headers=headers,
            )
            assert r_rp_knr.status_code == 200
            rp_knr = r_rp_knr.json()
            assert rp_knr["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_knr["blocking_reason_codes"]
            r_ra_knr = await _cmd(
                "f3-rip-knr-apply",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_knr["preview_input_hash"],
                    "preview_token": rp_knr["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_keep_nr_req,
                },
                base_version=rev_before_f3,
            )
            assert r_ra_knr.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ra_knr.json()["blocking_reasons"]

            # 3) Exact-seconds precision: 16:30:05 (25m -> 16:55:05) + 65m -> ends 18:00:05 blocked!
            r_upd_sec = await _cmd(
                "f3-a-sec",
                "schedule.item.update",
                it_a_id,
                {"local_time": "16:30:05", "duration_minutes": 25},
                base_version=1,
            )
            assert r_upd_sec.status_code == 200, r_upd_sec.text
            r_rp_sec = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={"request": {**rip_overflow_req, "delta_minutes": 65}},
                headers=headers,
            )
            assert r_rp_sec.status_code == 200
            sec_ids = [
                e["affected_item_ids"][0]
                for e in r_rp_sec.json()["resulting_conflicts"]["red_errors"]
                if e["code"] == "DAY_TRIP_RETURN_WINDOW_EXCEEDED"
            ]
            assert sorted(sec_ids) == ["it-dt-a", "it-dt-b"]
            # Restore exact 16:30:00 (30m) for exact-cutoff acceptance proof
            assert (
                await _cmd(
                    "f3-a-restore",
                    "schedule.item.update",
                    it_a_id,
                    {"local_time": "16:30:00", "duration_minutes": 30},
                    base_version=2,
                )
            ).status_code == 200

            # 4) Resolving it-dt-b via SKIP_TO_BACKUP -> it-dt-a lands on exact 18:00 cutoff!
            rip_ok_req = {
                **rip_overflow_req,
                "decisions": {
                    "item_actions": {
                        "it-dt-b": {"action": "SKIP_TO_BACKUP", "return_to_backup": True},
                    }
                },
            }
            r_rp_ok = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={"request": rip_ok_req},
                headers=headers,
            )
            assert r_rp_ok.status_code == 200, r_rp_ok.text
            rp_ok = r_rp_ok.json()
            assert rp_ok["can_apply"] is True
            r_ra_ok = await _cmd(
                "f3-rip-ok-apply",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_ok["preview_input_hash"],
                    "preview_token": rp_ok["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_ok_req,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_ra_ok.status_code == 200, r_ra_ok.text
            assert sync_store.r1_1.schedule_items[it_a_id].local_time == time(17, 30, 0)
            assert sync_store.r1_1.schedule_items[it_a_id].day_trip_key == "dt-nikko"
            assert sync_store.r1_1.schedule_items[it_b_id].plan_status == "UNSCHEDULED"
            assert sync_store.r1_1.schedule_items[it_prot_id].local_time == time(15, 0, 0)

            # 5) Disruption DELAY (+30m on it-dt-a at 17:30-18:00 -> 18:00-18:30) blocked!
            dis_ov_req = {
                "trigger": "DELAY",
                "scope_leg_id": leg_tyo.leg_key,
                "scope_day_index": 2,
                "scope_day_trip_id": "dt-nikko",
                "resume_after_utc": "2026-12-22T07:00:00Z",
                "delay_minutes": 30,
            }
            r_dp_ov = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/disruption/preview",
                json={"request": dis_ov_req},
                headers=headers,
            )
            assert r_dp_ov.status_code == 200, r_dp_ov.text
            dp_ov = r_dp_ov.json()
            assert dp_ov["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in dp_ov["blocking_reason_codes"]
            assert "it-dt-a" in dp_ov["impacted_item_ids"]
            rev_pre_dis = sync_store.r1_1.plans[plan.id].plan_revision
            r_da_ov = await _cmd(
                "f3-dis-ov-apply",
                "schedule.disruption.apply",
                plan.id,
                {
                    "preview_input_hash": dp_ov["preview_input_hash"],
                    "preview_token": dp_ov["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": dis_ov_req,
                },
                base_version=rev_pre_dis,
            )
            assert r_da_ov.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_da_ov.json()["blocking_reasons"]
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_pre_dis

            # 6) Transport Switch with apply_ripple_shift=True pushing it-dt-a past 18:00 blocked!
            ts_ov_req = {
                "from_item_id": "it-dt-prot",
                "to_item_id": "it-dt-a",
                "planned_mode": "BUS",
                "new_mode": "WALK",
                "planned_duration_minutes": 15,
                "new_duration_minutes": 45,
                "apply_ripple_shift": True,
                "confirm_keep_needs_review": True,
            }
            r_tp_ov = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/transport-switch/preview",
                json={"request": ts_ov_req},
                headers=headers,
            )
            assert r_tp_ov.status_code == 200, r_tp_ov.text
            tp_ov = r_tp_ov.json()
            assert tp_ov["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in tp_ov["blocking_reason_codes"]
            r_ta_ov = await _cmd(
                "f3-ts-ov-apply",
                "schedule.transport.switch",
                plan.id,
                {
                    "preview_input_hash": tp_ov["preview_input_hash"],
                    "preview_token": tp_ov["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_ov_req,
                },
                base_version=rev_pre_dis,
            )
            assert r_ta_ov.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ta_ov.json()["blocking_reasons"]
            assert sync_store.r1_1.schedule_items[it_a_id].local_time == time(17, 30, 0)

            # 7) Same-day outgoing InterLegTransit cutoff (17:00 < 18:00) enforced in preview!
            cur_plan = sync_store.r1_1.plans[plan.id]
            sync_store.r1_1.plans[plan.id] = dc_replace(
                cur_plan,
                inter_leg_transits=(
                    StoredInterLegTransit(
                        id=uuid4(),
                        plan_id=plan.id,
                        transit_key="tr-out-day2",
                        from_leg_key=leg_tyo.leg_key,
                        to_leg_key="leg-kyoto",
                        position=0,
                        status="SPECIFIED",
                        options=(),
                        selected_option_id=None,
                        overnight_kind="NONE",
                        overnight_nights=0,
                        departure_day=2,
                        departure_minute_of_day=1020,  # 17:00 tighter than 18:00
                        started=False,
                        estimated_minor=14000,
                        estimated_duration_minutes=140,
                        included_in_main_ticket=False,
                    ),
                ),
            )
            # Shifting it-dt-a from 17:30 by -45m -> 16:45-17:15 still exceeds 17:00 transit cutoff!
            rip_tr_req = {
                "anchor_item_id": "it-dt-a",
                "delta_minutes": -45,
                "scope_leg_id": leg_tyo.leg_key,
                "scope_day_index": 2,
                "scope_day_trip_id": "dt-nikko",
            }
            r_rp_tr = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={"request": rip_tr_req},
                headers=headers,
            )
            assert r_rp_tr.status_code == 200
            assert r_rp_tr.json()["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_rp_tr.json()["blocking_reason_codes"]

            # -----------------------------------------------------------------
            # F5: Metadata edits MUST NOT promote parked/booking/structural NEEDS_REVIEW
            # -----------------------------------------------------------------
            # Clear temporary day-2 transit for F5 checks
            sync_store.r1_1.plans[plan.id] = dc_replace(
                sync_store.r1_1.plans[plan.id], inter_leg_transits=()
            )

            # Case A (exact reviewer repro): parked HardBooking with null leg/day,
            # booking NEEDS_REVIEW, linked item NEEDS_REVIEW, open HARD_BOOKING review entry.
            parked_bk_id = uuid4()
            parked_it_id = uuid4()
            parked_bk = StoredBooking(
                id=parked_bk_id,
                plan_id=plan.id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=account_id,
                booking_key="bk-parked-f5",
                sort_order=0,
                title="Orphaned Shinkansen",
                is_hard_booking=True,
                target_kind="LEG",
                target_id="leg-removed",
                scheduled_day=None,
                status="NEEDS_REVIEW",
                time_basis="FIXED_LOCAL",
                start_utc=None,
                end_utc=None,
                local_date=date(2026, 12, 23),
                local_time=time(10, 0, 0),
                iana_timezone="Asia/Tokyo",
                offset_seconds=32400,
                fold=0,
                ambiguous_policy="REJECT",
                nonexistent_policy="REJECT",
                tzdb_version="2026a",
                duration_minutes=60,
                check_in_buffer_minutes=0,
                provider_name="",
                confirmation_ref_redacted=None,
                confirmation_ref_encrypted_or_redacted=None,
                source_amount_minor=None,
                source_currency=None,
                converted_trip_minor=None,
                trip_currency=None,
                fx_snapshot_id=None,
                linked_estimate_key=None,
                free_cancellation_deadline_utc=None,
                place_id=None,
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            parked_it = StoredScheduleItem(
                id=parked_it_id,
                plan_id=plan.id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=account_id,
                item_key="it-parked-bk-f5",
                sort_order=20,
                leg_key=None,
                day_trip_key=None,
                title="Orphaned Shinkansen",
                kind="SINGLE_PLACE",
                fixity="HARD_BOOKING",
                plan_status="NEEDS_REVIEW",
                execution_status="PLANNED",
                day_index=None,
                start_minute=600,
                end_minute=660,
                time_basis="FIXED_LOCAL",
                start_utc=None,
                end_utc=None,
                local_date=date(2026, 12, 23),
                local_time=time(10, 0, 0),
                iana_timezone="Asia/Tokyo",
                offset_seconds=32400,
                fold=0,
                ambiguous_policy="REJECT",
                nonexistent_policy="REJECT",
                tzdb_version="2026a",
                duration_minutes=60,
                booking_id=parked_bk_id,
                booking_key="bk-parked-f5",
                place_id=None,
                legacy_place_key=None,
                child_place_ids=(),
                participants=("owner",),
                meals_included=(),
                is_meal=False,
                is_must_go=False,
                indoor_suitable=None,
                dismissed_warnings=(),
                segment_transport=None,
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            nr_parked_bk = StoredNeedsReviewEntry(
                id=uuid4(),
                plan_id=plan.id,
                entry_key="nr-bk-parked-f5",
                source_kind="HARD_BOOKING",
                source_id="bk-parked-f5",
                reason="STRUCTURAL_ROUTE_CHANGE",
                original_target_id="leg-removed",
                resolution_status="OPEN",
                resolved_at=None,
            )

            # Case B: Detached HardBooking STILL placed on leg-tokyo Day 1 (non-null leg/day!)
            det_bk_id = uuid4()
            det_it_id = uuid4()
            det_bk = dc_replace(
                parked_bk,
                id=det_bk_id,
                booking_key="bk-detached-f5",
                title="Detached Express",
                target_id=leg_tyo.leg_key,
                scheduled_day=1,
                local_date=date(2026, 12, 21),
                local_time=time(14, 0, 0),
            )
            det_it = dc_replace(
                parked_it,
                id=det_it_id,
                item_key="it-detached-bk-f5",
                sort_order=21,
                leg_key=leg_tyo.leg_key,
                title="Detached Express",
                day_index=1,
                start_minute=840,
                end_minute=900,
                local_date=date(2026, 12, 21),
                local_time=time(14, 0, 0),
                booking_id=det_bk_id,
                booking_key="bk-detached-f5",
            )
            nr_det_bk = StoredNeedsReviewEntry(
                id=uuid4(),
                plan_id=plan.id,
                entry_key="detach:bk-detached-f5:2",
                source_kind="HARD_BOOKING",
                source_id="bk-detached-f5",
                reason="INTER_LEG_TRANSPORT_SWITCH",
                original_target_id=leg_tyo.leg_key,
                resolution_status="OPEN",
                resolved_at=None,
            )

            # Case C: Parked flexible structural item (REPLACED_BY_NEW_CANDIDATE_ROUTE)
            parked_flex_id = uuid4()
            parked_flex = dc_replace(
                parked_it,
                id=parked_flex_id,
                item_key="it-parked-flex-f5",
                sort_order=22,
                title="Refinalized Walk",
                fixity="FLEXIBLE",
                start_minute=660,
                end_minute=720,
                local_time=time(11, 0, 0),
                booking_id=None,
                booking_key=None,
            )
            nr_parked_flex = StoredNeedsReviewEntry(
                id=uuid4(),
                plan_id=plan.id,
                entry_key="nr-refinalize-item-it-parked-flex-f5",
                source_kind="SCHEDULE_ITEM",
                source_id="it-parked-flex-f5",
                reason="REPLACED_BY_NEW_CANDIDATE_ROUTE",
                original_target_id="leg-old",
                resolution_status="OPEN",
                resolved_at=None,
            )

            sync_store.r1_1.bookings[parked_bk_id] = parked_bk
            sync_store.r1_1.bookings[det_bk_id] = det_bk
            sync_store.r1_1.schedule_items[parked_it_id] = parked_it
            sync_store.r1_1.schedule_items[det_it_id] = det_it
            sync_store.r1_1.schedule_items[parked_flex_id] = parked_flex
            sync_store.r1_1.plans[plan.id] = dc_replace(
                sync_store.r1_1.plans[plan.id],
                needs_review=(
                    *sync_store.r1_1.plans[plan.id].needs_review,
                    nr_parked_bk,
                    nr_det_bk,
                    nr_parked_flex,
                ),
            )

            # Title-only edit on parked HardBooking preserves NEEDS_REVIEW + null leg/day!
            r_f5_a = await _cmd(
                "f5-rename-parked-bk",
                "schedule.item.update",
                parked_it_id,
                {"title": "Renamed Parked Shinkansen"},
                base_version=1,
            )
            assert r_f5_a.status_code == 200, r_f5_a.text
            saved_parked = sync_store.r1_1.schedule_items[parked_it_id]
            assert saved_parked.title == "Renamed Parked Shinkansen"
            assert saved_parked.plan_status == "NEEDS_REVIEW"
            assert saved_parked.leg_key is None
            assert saved_parked.day_index is None
            assert sync_store.r1_1.bookings[parked_bk_id].status == "NEEDS_REVIEW"
            assert (
                next(
                    nr
                    for nr in sync_store.r1_1.plans[plan.id].needs_review
                    if nr.entry_key == "nr-bk-parked-f5"
                ).resolution_status
                == "OPEN"
            )

            # Title-only edit on detached HardBooking (non-null leg/day) preserves NEEDS_REVIEW!
            r_f5_b = await _cmd(
                "f5-rename-detached-bk",
                "schedule.item.update",
                det_it_id,
                {"title": "Renamed Detached Express"},
                base_version=1,
            )
            assert r_f5_b.status_code == 200, r_f5_b.text
            assert sync_store.r1_1.schedule_items[det_it_id].plan_status == "NEEDS_REVIEW"
            assert sync_store.r1_1.bookings[det_bk_id].status == "NEEDS_REVIEW"
            assert (
                next(
                    nr
                    for nr in sync_store.r1_1.plans[plan.id].needs_review
                    if nr.entry_key == "detach:bk-detached-f5:2"
                ).resolution_status
                == "OPEN"
            )

            # Title-only edit on parked flexible structural item preserves NEEDS_REVIEW + entry!
            r_f5_c = await _cmd(
                "f5-rename-parked-flex",
                "schedule.item.update",
                parked_flex_id,
                {"title": "Renamed Refinalized Walk"},
                base_version=1,
            )
            assert r_f5_c.status_code == 200, r_f5_c.text
            assert sync_store.r1_1.schedule_items[parked_flex_id].plan_status == "NEEDS_REVIEW"
            assert sync_store.r1_1.schedule_items[parked_flex_id].leg_key is None
            assert (
                next(
                    nr
                    for nr in sync_store.r1_1.plans[plan.id].needs_review
                    if nr.entry_key == "nr-refinalize-item-it-parked-flex-f5"
                ).resolution_status
                == "OPEN"
            )

            # Half-placed leg_key without day_index rejected 422!
            r_f5_half = await _cmd(
                "f5-half-place",
                "schedule.item.update",
                parked_flex_id,
                {"leg_key": leg_tyo.leg_key},
                base_version=2,
            )
            assert r_f5_half.status_code == 422

            # Normal F1 conflict resolution STILL clears NEEDS_REVIEW -> SCHEDULED cleanly
            # while leaving structural & booking review entries untouched!
            base_it_id = uuid4()
            ov_it_id = uuid4()
            assert (
                await _cmd(
                    "f5-base-ok",
                    "schedule.item.create",
                    base_it_id,
                    {
                        "trip_id": str(trip.id),
                        "item_key": "it-f5-base",
                        "title": "Morning Coffee",
                        "leg_key": leg_tyo.leg_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "09:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    },
                    base_version=0,
                )
            ).status_code == 201
            assert (
                await _cmd(
                    "f5-ov-nr",
                    "schedule.item.create",
                    ov_it_id,
                    {
                        "trip_id": str(trip.id),
                        "item_key": "it-f5-ov",
                        "title": "Overlapping Walk",
                        "leg_key": leg_tyo.leg_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "09:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 45,
                        "allow_needs_review": True,
                    },
                    base_version=0,
                )
            ).status_code == 201
            assert sync_store.r1_1.schedule_items[ov_it_id].plan_status == "NEEDS_REVIEW"
            r_f5_clear = await _cmd(
                "f5-ov-clear",
                "schedule.item.update",
                ov_it_id,
                {"local_time": "11:00:00"},
                base_version=1,
            )
            assert r_f5_clear.status_code == 200, r_f5_clear.text
            assert sync_store.r1_1.schedule_items[ov_it_id].plan_status == "SCHEDULED"
            assert all(
                nr.resolution_status == "RESOLVED"
                for nr in sync_store.r1_1.plans[plan.id].needs_review
                if nr.source_id == "it-f5-ov"
            )
            assert (
                next(
                    nr
                    for nr in sync_store.r1_1.plans[plan.id].needs_review
                    if nr.entry_key == "nr-bk-parked-f5"
                ).resolution_status
                == "OPEN"
            )


async def test_b2_rereview_f6_dst_fallback_day_trip_return_window() -> None:
    """Unit/API regression suite for R1.2-B2 re-review finding F6 (DST fall-back return cutoff)."""
    from travel_partner.modules.itinerary.application.execution_adapter import (
        evaluate_day_trip_return_window,
    )

    # Pure helper controls: cross-fold valid, exact cutoff, genuine overflow, spring gap, midnight.
    # 2026-11-01 America/New_York: 02:00-05:00 = 07:00:00Z (unambiguous).
    ex_ord, unres_ord, _, _, _ = evaluate_day_trip_return_window(
        cutoff_minute=120,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 11, 1, 4, 45, 0, tzinfo=UTC),
        end_utc=datetime(2026, 11, 1, 5, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 11, 1),
    )
    assert ex_ord is False
    assert unres_ord == ()

    # Cross-fold 05:45Z -> 06:15Z (01:45-04:00 -> 01:15-05:00): ends 45m before 07:00Z!
    ex_fold, unres_fold, s_fold, e_fold, _ = evaluate_day_trip_return_window(
        cutoff_minute=120,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 11, 1, 5, 45, 0, tzinfo=UTC),
        end_utc=datetime(2026, 11, 1, 6, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 11, 1),
    )
    assert ex_fold is False
    assert unres_fold == ()
    assert (s_fold, e_fold) == (6300, 4500)  # Honest actual local wall-clock seconds, not 8100!

    # Exact cutoff 06:30Z -> 07:00Z (01:30-05:00 -> 02:00-05:00)
    ex_exact, unres_exact, _, _, _ = evaluate_day_trip_return_window(
        cutoff_minute=120,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 11, 1, 6, 30, 0, tzinfo=UTC),
        end_utc=datetime(2026, 11, 1, 7, 0, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 11, 1),
    )
    assert ex_exact is False
    assert unres_exact == ()

    # Exact-second overflow 07:00:01Z > 07:00:00Z
    ex_1s, unres_1s, _, _, _ = evaluate_day_trip_return_window(
        cutoff_minute=120,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 11, 1, 6, 30, 1, tzinfo=UTC),
        end_utc=datetime(2026, 11, 1, 7, 0, 1, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 11, 1),
    )
    assert ex_1s is True
    assert unres_1s == ()

    # Genuine overflow 06:45Z -> 07:15Z (01:45-05:00 -> 02:15-05:00)
    ex_late, unres_late, _, _, _ = evaluate_day_trip_return_window(
        cutoff_minute=120,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 11, 1, 6, 45, 0, tzinfo=UTC),
        end_utc=datetime(2026, 11, 1, 7, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 11, 1),
    )
    assert ex_late is True
    assert unres_late == ()

    # Spring-forward gap 2026-03-08 America/New_York (01:45-05:00 -> 03:15-04:00 = 06:45Z..07:15Z)
    ex_gap_ok, unres_gap_ok, _, _, _ = evaluate_day_trip_return_window(
        cutoff_minute=210,  # 03:30-04:00 = 07:30Z
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 3, 8, 6, 45, 0, tzinfo=UTC),
        end_utc=datetime(2026, 3, 8, 7, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 3, 8),
    )
    assert ex_gap_ok is False
    assert unres_gap_ok == ()
    ex_gap_bad, unres_gap_bad, _, _, _ = evaluate_day_trip_return_window(
        cutoff_minute=180,  # 03:00-04:00 = 07:00Z
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 3, 8, 6, 45, 0, tzinfo=UTC),
        end_utc=datetime(2026, 3, 8, 7, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 3, 8),
    )
    assert ex_gap_bad is True
    assert unres_gap_bad == ()

    # Midnight rollover on dated day still caught!
    ex_mid, unres_mid, _, _, _ = evaluate_day_trip_return_window(
        cutoff_minute=23 * 60 + 55,
        leg_timezone="Asia/Tokyo",
        start_utc=datetime(2026, 12, 22, 15, 30, 0, tzinfo=UTC),  # 2026-12-23 00:30 JST
        end_utc=datetime(2026, 12, 22, 16, 0, 0, tzinfo=UTC),  # 2026-12-23 01:00 JST
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 12, 22),
    )
    assert ex_mid is True
    assert unres_mid == ()

    # Full HTTP API regression: America/New_York DayTrip (2026-11-01, return 02:00)
    now = datetime(2026, 12, 14, 16, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()
    protector = AesGcmBookingRefProtector.from_encoded_key(TEST_KEY_HEX)
    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
        authorizer=authorizer,
        clock=clock,
    )
    trips_service = TripsService(uow_factory=uow_factory, authorizer=authorizer)
    sync_service = SyncService(
        uow_factory=uow_factory,
        idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, uow_factory),
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        booking_ref_protector=protector,
    )
    exploration_service = ExplorationService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    execution_service = ExecutionService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock
    )
    finance_service = FinanceService(uow_factory=uow_factory, authorizer=authorizer)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_jwks_url=jwks_server.jwks_url,
            auth_audience=("authenticated",),
            auth_algorithms=(AuthAlgorithm.ES256,),
            database_enabled=False,
        )
        app = create_app(
            settings=settings,
            clock=clock,
            authorizer=authorizer,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            execution_service=execution_service,
            finance_service=finance_service,
            preview_token_signer=signer,
            booking_ref_protector=protector,
        )
        token = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="sub-b2-f6-dst",
            session_id="sess-b2-f6-dst",
            iat=now,
            exp=now + timedelta(hours=1),
            role="authenticated",
        )
        headers = {"Authorization": f"Bearer {token}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            boot = await client.post(
                "/api/v1/account/bootstrap",
                json={"device_id": "dev-b2-f6", "preferred_currency": "USD"},
                headers=headers,
            )
            assert boot.status_code == 201
            account_id = UUID(boot.json()["account_id"])

            trip, plan, _budget, _place1, _wl1 = _seed_planning_trip(
                sync_store, account_id=account_id, now=now
            )
            ny_trip = dc_replace(
                trip,
                start_timezone="America/New_York",
                end_timezone="America/New_York",
                start_at_utc=datetime(2026, 11, 1, 4, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 11, 5, 4, 0, 0, tzinfo=UTC),
            )
            sync_store.trips[trip.id] = ny_trip
            leg_ny = StoredTripLeg(
                id=plan.legs[0].id,
                plan_id=plan.id,
                leg_key="leg-ny",
                position=0,
                city_code="NYC",
                country_code="US",
                timezone="America/New_York",
                start_day=1,
                end_day=3,
                nights=2,
                started=False,
                estimated_minor=20000,
                source_stop_key=None,
            )
            dt_hudson = StoredDayTripDestination(
                id=uuid4(),
                plan_id=plan.id,
                day_trip_key="dt-hudson",
                base_leg_key="leg-ny",
                city_code="HUD",
                country_code="US",
                scheduled_day=1,
                return_minute_of_day=120,  # 02:00 America/New_York -> 07:00:00Z on 2026-11-01
                place_ids=(),
                estimated_minor=2000,
                notes="",
            )
            sync_store.r1_1.plans[plan.id] = dc_replace(
                plan,
                legs=(leg_ny,),
                inter_leg_transits=(),
                day_trips=(dt_hudson,),
            )

            async def _cmd(
                op_id: str,
                ctype: str,
                eid: UUID,
                payload: dict[str, Any],
                *,
                base_version: int | None,
            ) -> httpx.Response:
                body: dict[str, Any] = {
                    "operation_id": op_id,
                    "device_id": "dev-b2-f6",
                    "sync_protocol_version": 3,
                    "command_type": ctype,
                    "entity_id": str(eid),
                    "client_created_at": now.isoformat(),
                    "payload": payload,
                }
                if base_version is not None:
                    body["base_version"] = base_version
                return await client.post("/api/v1/sync/commands", json=body, headers=headers)

            # 1) Ordinary control: 04:45Z-05:15Z (00:45-04:00 -> 01:15-04:00) -> 201
            r_ord = await _cmd(
                "f6-bk-ord",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-ny-ord",
                    "title": "Early Ferry",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-hudson",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T04:45:00Z",
                    "end_utc": "2026-11-01T05:15:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_ord.status_code == 201, r_ord.text

            # 2) Exact reviewer F6 repro: cross-fold 05:45Z-06:15Z -> 201!
            bk_fold_id = uuid4()
            r_fold = await _cmd(
                "f6-bk-fold",
                "booking.upsert",
                bk_fold_id,
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-ny-fold",
                    "title": "Cross-Fold Late Train",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-hudson",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T05:45:00Z",
                    "end_utc": "2026-11-01T06:15:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_fold.status_code == 201, r_fold.text
            assert sync_store.r1_1.bookings[bk_fold_id].status == "ACTIVE"

            # 3) Exact cutoff: 06:30Z-07:00Z (01:30-05:00 -> 02:00-05:00) -> 201
            r_ex = await _cmd(
                "f6-bk-exact",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-ny-exact",
                    "title": "Exact Return Train",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-hudson",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T06:30:00Z",
                    "end_utc": "2026-11-01T07:00:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_ex.status_code == 201, r_ex.text

            # 4) Exact-second overflow: 06:30:05Z-07:00:05Z -> 422 DAY_TRIP_RETURN_WINDOW_EXCEEDED
            r_5s = await _cmd(
                "f6-bk-5s",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-ny-5s",
                    "title": "Five Seconds Past",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-hudson",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T06:30:05Z",
                    "end_utc": "2026-11-01T07:00:05Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_5s.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_5s.json()["blocking_reasons"]

            # 5) Actual overflow control: 06:45Z-07:15Z (01:45-05:00 -> 02:15-05:00) -> 422
            r_late = await _cmd(
                "f6-bk-late",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-ny-late",
                    "title": "Too Late Train",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-hudson",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T06:45:00Z",
                    "end_utc": "2026-11-01T07:15:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_late.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_late.json()["blocking_reasons"]

            # 6) Shared Preview + locked-Apply path across the 2026-11-01 fall-back fold!
            for op_c, bk_k in (("f6-can-fold", "bk-ny-fold"), ("f6-can-ex", "bk-ny-exact")):
                bk_obj = next(b for b in sync_store.r1_1.bookings.values() if b.booking_key == bk_k)
                assert (
                    await _cmd(
                        op_c,
                        "booking.cancel",
                        bk_obj.id,
                        {"remove_linked_schedule_items": True},
                        base_version=bk_obj.version,
                    )
                ).status_code == 200

            flex_ny_id = uuid4()
            r_flex = await _cmd(
                "f6-flex-create",
                "schedule.item.create",
                flex_ny_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-ny-flex",
                    "title": "Hudson Walk",
                    "leg_key": "leg-ny",
                    "day_trip_key": "dt-hudson",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-11-01",
                    "local_time": "00:15:00",
                    "iana_timezone": "America/New_York",
                    "duration_minutes": 30,
                },
                base_version=0,
            )
            assert r_flex.status_code == 201, r_flex.text

            # Shift +90m with LATER -> 01:45-05:00 -> 02:15-05:00 (06:45Z-07:15Z) -> BLOCKED!
            rip_later = {
                "anchor_item_id": "it-ny-flex",
                "delta_minutes": 90,
                "scope_leg_id": "leg-ny",
                "scope_day_index": 1,
                "scope_day_trip_id": "dt-hudson",
                "dst_resolutions": {
                    "it-ny-flex": {"ambiguous_policy": "LATER", "nonexistent_policy": "REJECT"}
                },
            }
            rp_later = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                    json={"request": rip_later},
                    headers=headers,
                )
            ).json()
            assert rp_later["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_later["blocking_reason_codes"]
            rev_pre_later = sync_store.r1_1.plans[plan.id].plan_revision
            r_app_later = await _cmd(
                "f6-rip-later",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_later["preview_input_hash"],
                    "preview_token": rp_later["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_later,
                },
                base_version=rev_pre_later,
            )
            assert r_app_later.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_app_later.json()["blocking_reasons"]
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_pre_later

            # Shift +90m with EARLIER -> 01:45-04:00 -> 01:15-05:00 (05:45Z-06:15Z) -> VALID!
            rip_earlier = {
                **rip_later,
                "dst_resolutions": {
                    "it-ny-flex": {"ambiguous_policy": "EARLIER", "nonexistent_policy": "REJECT"}
                },
            }
            rp_earlier = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                    json={"request": rip_earlier},
                    headers=headers,
                )
            ).json()
            assert rp_earlier["can_apply"] is True
            r_app_earlier = await _cmd(
                "f6-rip-earlier",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_earlier["preview_input_hash"],
                    "preview_token": rp_earlier["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_earlier,
                },
                base_version=rev_pre_later,
            )
            assert r_app_earlier.status_code == 200, r_app_earlier.text
            saved_ny = sync_store.r1_1.schedule_items[flex_ny_id]
            assert saved_ny.start_utc == datetime(2026, 11, 1, 5, 45, 0, tzinfo=UTC)
            assert saved_ny.end_utc == datetime(2026, 11, 1, 6, 15, 0, tzinfo=UTC)
            assert saved_ny.fold == 0


async def test_b2_rereview_f7_confirmed_and_unresolved_dst_day_trip_cutoffs() -> None:
    """Unit/API regression suite for R1.2-B2 re-review-3 finding F7 (DST cutoff provenance)."""
    from travel_partner.modules.itinerary.application.execution_adapter import (
        evaluate_day_trip_return_window,
    )
    from travel_partner.modules.itinerary.domain.temporal import DEFAULT_TZ_PROVIDER

    now = datetime(2026, 12, 14, 17, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()
    protector = AesGcmBookingRefProtector.from_encoded_key(TEST_KEY_HEX)
    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
        authorizer=authorizer,
        clock=clock,
    )
    trips_service = TripsService(uow_factory=uow_factory, authorizer=authorizer)
    sync_service = SyncService(
        uow_factory=uow_factory,
        idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, uow_factory),
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        booking_ref_protector=protector,
    )
    exploration_service = ExplorationService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    execution_service = ExecutionService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock
    )
    finance_service = FinanceService(uow_factory=uow_factory, authorizer=authorizer)

    # -----------------------------------------------------------------
    # 1) Pure helper checks: unresolved fold/gap, stale metadata, and
    #    confirmed FIXED_INSTANT outgoing-transit authority across TZDB drift
    # -----------------------------------------------------------------
    dummy_acct = uuid4()
    _tr_u, plan_u, _, _, _ = _seed_planning_trip(sync_store, account_id=dummy_acct, now=now)
    leg_u = StoredTripLeg(
        id=plan_u.legs[0].id,
        plan_id=plan_u.id,
        leg_key="leg-ny",
        position=0,
        city_code="NYC",
        country_code="US",
        timezone="America/New_York",
        start_day=1,
        end_day=3,
        nights=2,
        started=False,
        estimated_minor=20000,
        source_stop_key=None,
    )
    dt_fold = StoredDayTripDestination(
        id=uuid4(),
        plan_id=plan_u.id,
        day_trip_key="nyc-night",
        base_leg_key="leg-ny",
        city_code="BK",
        country_code="US",
        scheduled_day=1,
        return_minute_of_day=90,  # 01:30 America/New_York (ambiguous on 2026-11-01)
        place_ids=(),
        estimated_minor=2000,
        notes="",
    )
    plan_fold_unres = dc_replace(
        plan_u, legs=(leg_u,), inter_leg_transits=(), day_trips=(dt_fold,), materialized_events=()
    )

    # Unresolved fold -> fail closed!
    ex_u, unres_u, _, _, strict_u = evaluate_day_trip_return_window(
        plan=plan_fold_unres,
        day_trip=dt_fold,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 11, 1, 5, 0, 0, tzinfo=UTC),
        end_utc=datetime(2026, 11, 1, 5, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=15,
        reference_date=date(2026, 11, 1),
    )
    assert ex_u is False
    assert strict_u is None
    assert len(unres_u) == 1
    assert unres_u[0].source_item_id == "day_trip:nyc-night"
    assert unres_u[0].dst_status == "AMBIGUOUS_LOCAL_TIME"

    # Unresolved spring-forward gap (02:30 on 2026-03-08) -> fail closed!
    dt_gap = dc_replace(dt_fold, day_trip_key="nyc-spring", return_minute_of_day=150)
    plan_gap_unres = dc_replace(plan_fold_unres, day_trips=(dt_gap,), materialized_events=())
    ex_gu, unres_gu, _, _, _ = evaluate_day_trip_return_window(
        plan=plan_gap_unres,
        day_trip=dt_gap,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 3, 8, 6, 15, 0, tzinfo=UTC),
        end_utc=datetime(2026, 3, 8, 6, 45, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 3, 8),
    )
    assert ex_gu is False
    assert len(unres_gu) == 1
    assert unres_gu[0].source_item_id == "day_trip:nyc-spring"
    assert unres_gu[0].dst_status == "NONEXISTENT_LOCAL_TIME"

    # Stored gap resolutions on raw gap minute 02:30 (NEXT_VALID=07:00Z, SHIFT_FORWARD=07:30Z)
    ev_gap_nv = StoredMaterializedEvent(
        item_id="day_trip:nyc-spring",
        title="DayTrip nyc-spring",
        time_basis="FIXED_LOCAL",
        day_index=1,
        local_date="2026-03-08",
        local_time="03:00:00",
        iana_timezone="America/New_York",
        utc_instant="2026-03-08T07:00:00Z",
        offset_at_confirmation_seconds=-14400,
        fold=0,
        disambiguation=None,
        nonexistent_policy="NEXT_VALID",
        duration_minutes=None,
        is_hard_booking=False,
        tzdb_version=DEFAULT_TZ_PROVIDER.tzdb_version,
    )
    ex_gnv, unres_gnv, _, _, st_gnv = evaluate_day_trip_return_window(
        plan=dc_replace(plan_gap_unres, materialized_events=(ev_gap_nv,)),
        day_trip=dt_gap,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 3, 8, 6, 45, 0, tzinfo=UTC),
        end_utc=datetime(2026, 3, 8, 7, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 3, 8),
    )
    assert unres_gnv == ()
    assert ex_gnv is True
    assert st_gnv is not None and st_gnv.cutoff_utc == datetime(2026, 3, 8, 7, 0, 0, tzinfo=UTC)

    ev_gap_sf = dc_replace(
        ev_gap_nv,
        local_time="03:30:00",
        utc_instant="2026-03-08T07:30:00Z",
        nonexistent_policy="SHIFT_FORWARD",
    )
    ex_gsf, unres_gsf, _, _, st_gsf = evaluate_day_trip_return_window(
        plan=dc_replace(plan_gap_unres, materialized_events=(ev_gap_sf,)),
        day_trip=dt_gap,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 3, 8, 6, 45, 0, tzinfo=UTC),
        end_utc=datetime(2026, 3, 8, 7, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=30,
        reference_date=date(2026, 3, 8),
    )
    assert unres_gsf == ()
    assert ex_gsf is False
    assert st_gsf is not None and st_gsf.cutoff_utc == datetime(2026, 3, 8, 7, 30, 0, tzinfo=UTC)

    # Stale materialization rejection (mismatched local_time, local_date, tzdb_version, offset)
    valid_earlier_ev = StoredMaterializedEvent(
        item_id="day_trip:nyc-night",
        title="DayTrip nyc-night",
        time_basis="FIXED_LOCAL",
        day_index=1,
        local_date="2026-11-01",
        local_time="01:30:00",
        iana_timezone="America/New_York",
        utc_instant="2026-11-01T05:30:00Z",
        offset_at_confirmation_seconds=-14400,
        fold=0,
        disambiguation="EARLIER",
        nonexistent_policy=None,
        duration_minutes=None,
        is_hard_booking=False,
        tzdb_version=DEFAULT_TZ_PROVIDER.tzdb_version,
    )
    for stale_ev, test_dt, test_ref in (
        # DayTrip return edited to 01:45 without re-materializing
        (valid_earlier_ev, dc_replace(dt_fold, return_minute_of_day=105), date(2026, 11, 1)),
        # Trip shifted to 2027-11-07 fold date without re-materializing
        (valid_earlier_ev, dt_fold, date(2027, 11, 7)),
        # Stale TZDB version on FIXED_LOCAL day_trip
        (dc_replace(valid_earlier_ev, tzdb_version="2025a"), dt_fold, date(2026, 11, 1)),
        # Corrupted offset/instant mismatch
        (
            dc_replace(valid_earlier_ev, offset_at_confirmation_seconds=-18000),
            dt_fold,
            date(2026, 11, 1),
        ),
    ):
        stale_plan = dc_replace(
            plan_fold_unres, day_trips=(test_dt,), materialized_events=(stale_ev,)
        )
        _, unres_stale, _, _, _ = evaluate_day_trip_return_window(
            plan=stale_plan,
            day_trip=test_dt,
            leg_timezone="America/New_York",
            start_utc=datetime(test_ref.year, test_ref.month, test_ref.day, 5, 40, 0, tzinfo=UTC),
            end_utc=datetime(test_ref.year, test_ref.month, test_ref.day, 5, 50, 0, tzinfo=UTC),
            local_time_obj=None,
            duration_minutes=10,
            reference_date=test_ref,
        )
        assert len(unres_stale) == 1
        assert unres_stale[0].dst_status == "AMBIGUOUS_LOCAL_TIME"

    # Confirmed FIXED_INSTANT outgoing transit (01:30 EARLIER = 05:30Z, even with prior tzdb)
    # enforces the stricter 05:30Z cutoff even when day_trip:nyc-night is confirmed LATER (06:30Z)!
    tr_out = StoredInterLegTransit(
        id=uuid4(),
        plan_id=plan_u.id,
        transit_key="tr-ny-bos",
        from_leg_key="leg-ny",
        to_leg_key="leg-bos",
        position=0,
        status="SPECIFIED",
        options=(),
        selected_option_id=None,
        overnight_kind="NONE",
        overnight_nights=0,
        departure_day=1,
        departure_minute_of_day=90,  # 01:30 America/New_York
        started=False,
        estimated_minor=5000,
        estimated_duration_minutes=180,
        included_in_main_ticket=False,
    )
    dt_later_ev = dc_replace(
        valid_earlier_ev,
        utc_instant="2026-11-01T06:30:00Z",
        offset_at_confirmation_seconds=-18000,
        fold=1,
        disambiguation="LATER",
    )
    tr_earlier_drifted_ev = StoredMaterializedEvent(
        item_id="transit:tr-ny-bos",
        title="Transit tr-ny-bos",
        time_basis="FIXED_INSTANT",
        day_index=1,
        local_date="2026-11-01",
        local_time="01:30:00",
        iana_timezone="America/New_York",
        utc_instant="2026-11-01T05:30:00Z",
        offset_at_confirmation_seconds=-14400,
        fold=0,
        disambiguation="EARLIER",
        nonexistent_policy=None,
        duration_minutes=180,
        is_hard_booking=True,
        tzdb_version="2025a",  # Drifted TZDB: FIXED_INSTANT keeps confirmed UTC instant!
    )
    plan_tr_strict = dc_replace(
        plan_fold_unres,
        inter_leg_transits=(tr_out,),
        materialized_events=(dt_later_ev, tr_earlier_drifted_ev),
    )
    ex_tr, unres_tr, _, _, strict_tr = evaluate_day_trip_return_window(
        plan=plan_tr_strict,
        day_trip=dt_fold,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 11, 1, 5, 40, 0, tzinfo=UTC),
        end_utc=datetime(2026, 11, 1, 5, 50, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=10,
        reference_date=date(2026, 11, 1),
    )
    assert unres_tr == ()
    assert ex_tr is True
    assert strict_tr is not None
    assert strict_tr.source_item_id == "transit:tr-ny-bos"
    assert strict_tr.cutoff_utc == datetime(2026, 11, 1, 5, 30, 0, tzinfo=UTC)

    # -----------------------------------------------------------------
    # 2) Full HTTP API end-to-end with real plan.dates.materialize
    # -----------------------------------------------------------------
    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_jwks_url=jwks_server.jwks_url,
            auth_audience=("authenticated",),
            auth_algorithms=(AuthAlgorithm.ES256,),
            database_enabled=False,
        )
        app = create_app(
            settings=settings,
            clock=clock,
            authorizer=authorizer,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            execution_service=execution_service,
            finance_service=finance_service,
            preview_token_signer=signer,
            booking_ref_protector=protector,
        )
        token = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="sub-b2-f7-dst",
            session_id="sess-b2-f7-dst",
            iat=now,
            exp=now + timedelta(hours=1),
            role="authenticated",
        )
        headers = {"Authorization": f"Bearer {token}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            boot = await client.post(
                "/api/v1/account/bootstrap",
                json={"device_id": "dev-b2-f7", "preferred_currency": "USD"},
                headers=headers,
            )
            assert boot.status_code == 201
            account_id = UUID(boot.json()["account_id"])

            trip, plan, _budget, _p1, _wl1 = _seed_planning_trip(
                sync_store, account_id=account_id, now=now
            )
            sync_store.trips[trip.id] = dc_replace(
                trip,
                start_timezone="America/New_York",
                end_timezone="America/New_York",
                start_at_utc=datetime(2026, 11, 1, 4, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 11, 4, 4, 59, 59, tzinfo=UTC),
            )
            leg_ny = StoredTripLeg(
                id=plan.legs[0].id,
                plan_id=plan.id,
                leg_key="leg-ny",
                position=0,
                city_code="NYC",
                country_code="US",
                timezone="America/New_York",
                start_day=1,
                end_day=3,
                nights=2,
                started=False,
                estimated_minor=20000,
                source_stop_key=None,
            )
            dt_night = StoredDayTripDestination(
                id=uuid4(),
                plan_id=plan.id,
                day_trip_key="nyc-night",
                base_leg_key="leg-ny",
                city_code="BK",
                country_code="US",
                scheduled_day=1,
                return_minute_of_day=90,  # 01:30 America/New_York (ambiguous on 2026-11-01)
                place_ids=(),
                estimated_minor=2000,
                notes="",
            )
            sync_store.r1_1.plans[plan.id] = dc_replace(
                plan,
                legs=(leg_ny,),
                inter_leg_transits=(),
                day_trips=(dt_night,),
                materialized_events=(),
            )

            async def _cmd(
                op_id: str,
                ctype: str,
                eid: UUID,
                payload: dict[str, Any],
                *,
                base_version: int | None,
            ) -> httpx.Response:
                body: dict[str, Any] = {
                    "operation_id": op_id,
                    "device_id": "dev-b2-f7",
                    "sync_protocol_version": 3,
                    "command_type": ctype,
                    "entity_id": str(eid),
                    "client_created_at": now.isoformat(),
                    "payload": payload,
                }
                if base_version is not None:
                    body["base_version"] = base_version
                return await client.post("/api/v1/sync/commands", json=body, headers=headers)

            # (a) Unresolved fold cutoff -> ordinary booking.upsert & schedule.item.create
            #     MUST fail closed with UNRESOLVED_DST_TIME + AMBIGUOUS_LOCAL_TIME!
            bk_unres_id = uuid4()
            r_unres_bk = await _cmd(
                "f7-bk-unres",
                "booking.upsert",
                bk_unres_id,
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nyc-unres",
                    "title": "Before Either Fold",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-night",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T05:00:00Z",
                    "end_utc": "2026-11-01T05:15:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_unres_bk.status_code == 422, r_unres_bk.text
            assert set(r_unres_bk.json()["blocking_reasons"]) >= {
                "UNRESOLVED_DST_TIME",
                "AMBIGUOUS_LOCAL_TIME",
            }
            assert r_unres_bk.json()["required_decisions"] == ["day_trip:nyc-night"]
            assert bk_unres_id not in sync_store.r1_1.bookings

            si_unres_id = uuid4()
            r_unres_si = await _cmd(
                "f7-si-unres",
                "schedule.item.create",
                si_unres_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-nyc-unres",
                    "title": "Early Cafe Before Fold",
                    "leg_key": "leg-ny",
                    "day_trip_key": "nyc-night",
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-11-01",
                    "local_time": "00:15:00",
                    "iana_timezone": "America/New_York",
                    "duration_minutes": 30,
                },
                base_version=0,
            )
            assert r_unres_si.status_code == 422, r_unres_si.text
            assert set(r_unres_si.json()["blocking_reasons"]) >= {
                "UNRESOLVED_DST_TIME",
                "AMBIGUOUS_LOCAL_TIME",
            }
            assert r_unres_si.json()["required_decisions"] == ["day_trip:nyc-night"]
            assert si_unres_id not in sync_store.r1_1.schedule_items

            # Seed an existing schedule item to verify shared preview + Apply fail closed too!
            flex_id = uuid4()
            sync_store.r1_1.schedule_items[flex_id] = StoredScheduleItem(
                id=flex_id,
                plan_id=plan.id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=account_id,
                item_key="it-nyc-early",
                sort_order=1,
                leg_key="leg-ny",
                day_trip_key="nyc-night",
                title="Late Night Walk",
                kind="SINGLE_PLACE",
                fixity="FLEXIBLE",
                plan_status="SCHEDULED",
                execution_status="PLANNED",
                day_index=1,
                start_minute=15,
                end_minute=45,
                time_basis="FIXED_LOCAL",
                start_utc=datetime(2026, 11, 1, 4, 15, 0, tzinfo=UTC),
                end_utc=datetime(2026, 11, 1, 4, 45, 0, tzinfo=UTC),
                local_date=date(2026, 11, 1),
                local_time=time(0, 15, 0),
                iana_timezone="America/New_York",
                offset_seconds=-14400,
                fold=0,
                ambiguous_policy="REJECT",
                nonexistent_policy="REJECT",
                tzdb_version=DEFAULT_TZ_PROVIDER.tzdb_version,
                duration_minutes=30,
                booking_id=None,
                booking_key=None,
                place_id=None,
                legacy_place_key=None,
                child_place_ids=(),
                participants=("owner",),
                meals_included=(),
                is_meal=False,
                is_must_go=False,
                indoor_suitable=None,
                dismissed_warnings=(),
                segment_transport=None,
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            rip_req = {
                "anchor_item_id": "it-nyc-early",
                "delta_minutes": 60,
                "scope_leg_id": "leg-ny",
                "scope_day_index": 1,
                "scope_day_trip_id": "nyc-night",
                "dst_resolutions": {
                    "it-nyc-early": {
                        "ambiguous_policy": "EARLIER",
                        "nonexistent_policy": "REJECT",
                    }
                },
            }
            r_rp_unres = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={"request": rip_req},
                headers=headers,
            )
            assert r_rp_unres.status_code == 200, r_rp_unres.text
            rp_unres = r_rp_unres.json()
            assert rp_unres["can_apply"] is False
            assert "UNRESOLVED_DST_TIME" in rp_unres["blocking_reason_codes"]
            assert "day_trip:nyc-night" in rp_unres["unresolved_dst_item_ids"]
            assert any(
                d["code"] == "UNRESOLVED_DST_TIME"
                and d["details"].get("dst_status") == "AMBIGUOUS_LOCAL_TIME"
                and d["details"].get("cutoff_source_id") == "day_trip:nyc-night"
                for d in rp_unres["diagnostics"]
            )
            rev_pre = sync_store.r1_1.plans[plan.id].plan_revision
            r_ra_unres = await _cmd(
                "f7-rip-unres",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_unres["preview_input_hash"],
                    "preview_token": rp_unres["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_req,
                },
                base_version=rev_pre,
            )
            assert r_ra_unres.status_code == 422, r_ra_unres.text
            assert set(r_ra_unres.json()["blocking_reasons"]) >= {
                "UNRESOLVED_DST_TIME",
                "AMBIGUOUS_LOCAL_TIME",
            }
            assert r_ra_unres.json()["required_decisions"] == ["day_trip:nyc-night"]
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_pre
            assert sync_store.r1_1.schedule_items[flex_id].local_time == time(0, 15, 0)

            # (b) Exact reviewer F7 repro: materialize nyc-night with EARLIER (05:30Z, fold=0)!
            earlier_res = {"day_trip:nyc-night": {"ambiguous_policy": "EARLIER"}}
            r_mp_e = await client.post(
                f"/api/v1/trips/{trip.id}/dates/materialize/preview",
                json={"trip_start_date": "2026-11-01", "resolutions": earlier_res},
                headers=headers,
            )
            assert r_mp_e.status_code == 200, r_mp_e.text
            mp_e = r_mp_e.json()
            assert mp_e["can_apply_directly"] is True
            r_ma_e = await _cmd(
                "f7-mat-earlier",
                "plan.dates.materialize",
                plan.id,
                {
                    "trip_start_date": "2026-11-01",
                    "rule_set_version": mp_e["rule_set_version"],
                    "preview_input_hash": mp_e["preview_input_hash"],
                    "preview_token": mp_e["preview_token"],
                    "resolutions": earlier_res,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_ma_e.status_code == 200, r_ma_e.text
            ev_e = next(
                ev
                for ev in sync_store.r1_1.plans[plan.id].materialized_events
                if ev.item_id == "day_trip:nyc-night"
            )
            assert ev_e.utc_instant == "2026-11-01T05:30:00Z"
            assert ev_e.fold == 0
            assert ev_e.offset_at_confirmation_seconds == -14400
            assert ev_e.disambiguation == "EARLIER"

            # Exact reviewer F7 repro: 05:40Z-05:50Z ends 20m AFTER confirmed 05:30Z -> 422!
            bk_f7_repro_id = uuid4()
            r_f7_repro = await _cmd(
                "f7-repro-540z",
                "booking.upsert",
                bk_f7_repro_id,
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nyc-540z",
                    "title": "Past Confirmed Earlier Cutoff",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-night",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T05:40:00Z",
                    "end_utc": "2026-11-01T05:50:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_f7_repro.status_code == 422, r_f7_repro.text
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_f7_repro.json()["blocking_reasons"]
            assert bk_f7_repro_id not in sync_store.r1_1.bookings

            # Exact confirmed EARLIER cutoff 04:45Z-05:30Z (ends at exact 05:30Z) -> 201!
            r_f7_e_ok = await _cmd(
                "f7-earlier-ok",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nyc-530z",
                    "title": "Exact Earlier Cutoff",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-night",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T04:45:00Z",
                    "end_utc": "2026-11-01T05:30:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_f7_e_ok.status_code == 201, r_f7_e_ok.text

            # Ripple Shift +60m EARLIER (05:15Z-05:45Z) exceeds confirmed 05:30Z -> BLOCKED!
            rp_e = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                    json={"request": rip_req},
                    headers=headers,
                )
            ).json()
            assert rp_e["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_e["blocking_reason_codes"]
            rev_e = sync_store.r1_1.plans[plan.id].plan_revision
            r_ra_e = await _cmd(
                "f7-rip-earlier-block",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_e["preview_input_hash"],
                    "preview_token": rp_e["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_req,
                },
                base_version=rev_e,
            )
            assert r_ra_e.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ra_e.json()["blocking_reasons"]
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_e

            # (c) Explicitly confirmed LATER (06:30Z, fold=1) control via plan.dates.materialize!
            later_res = {"day_trip:nyc-night": {"ambiguous_policy": "LATER"}}
            mp_l = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-11-01", "resolutions": later_res},
                    headers=headers,
                )
            ).json()
            assert mp_l["can_apply_directly"] is True
            r_ma_l = await _cmd(
                "f7-mat-later",
                "plan.dates.materialize",
                plan.id,
                {
                    "trip_start_date": "2026-11-01",
                    "rule_set_version": mp_l["rule_set_version"],
                    "preview_input_hash": mp_l["preview_input_hash"],
                    "preview_token": mp_l["preview_token"],
                    "resolutions": later_res,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_ma_l.status_code == 200, r_ma_l.text
            # Now 05:40Z-05:50Z is 40m BEFORE confirmed 06:30Z -> 201!
            r_l_ok = await _cmd(
                "f7-later-540z-ok",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nyc-540z-later",
                    "title": "Valid Under Confirmed Later",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-night",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T05:40:00Z",
                    "end_utc": "2026-11-01T05:50:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_l_ok.status_code == 201, r_l_ok.text
            # Cross-fold 05:45Z-06:15Z -> still valid before 06:30Z -> 201!
            r_l_fold = await _cmd(
                "f7-later-fold-ok",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nyc-fold-later",
                    "title": "Cross-Fold Before Later Cutoff",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-night",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T05:45:00Z",
                    "end_utc": "2026-11-01T06:15:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_l_fold.status_code == 201, r_l_fold.text
            # Overflow past confirmed LATER (06:40Z-06:50Z > 06:30Z) -> 422!
            r_l_over = await _cmd(
                "f7-later-over",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-nyc-640z-over",
                    "title": "Past Confirmed Later Cutoff",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-night",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-11-01T06:40:00Z",
                    "end_utc": "2026-11-01T06:50:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_l_over.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_l_over.json()["blocking_reasons"]
            # Cancel bookings before ripple shift so no overlap with 05:15Z-05:45Z
            for op_c, bk_k in (
                ("f7-can-530", "bk-nyc-530z"),
                ("f7-can-540", "bk-nyc-540z-later"),
                ("f7-can-fold", "bk-nyc-fold-later"),
            ):
                bk_o = next(b for b in sync_store.r1_1.bookings.values() if b.booking_key == bk_k)
                assert (
                    await _cmd(
                        op_c,
                        "booking.cancel",
                        bk_o.id,
                        {"remove_linked_schedule_items": True},
                        base_version=bk_o.version,
                    )
                ).status_code == 200
            # Ripple Shift +60m EARLIER (05:15Z-05:45Z) now fits inside confirmed 06:30Z -> 200!
            rp_l = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                    json={"request": rip_req},
                    headers=headers,
                )
            ).json()
            assert rp_l["can_apply"] is True
            r_ra_l = await _cmd(
                "f7-rip-later-ok",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_l["preview_input_hash"],
                    "preview_token": rp_l["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_req,
                },
                base_version=sync_store.r1_1.plans[plan.id].plan_revision,
            )
            assert r_ra_l.status_code == 200, r_ra_l.text
            assert sync_store.r1_1.schedule_items[flex_id].end_utc == datetime(
                2026, 11, 1, 5, 45, 0, tzinfo=UTC
            )

            # (d) Spring-forward gap (2026-03-08 America/New_York, DayTrip return 02:30):
            #     unresolved -> 422, NEXT_VALID -> 07:00Z, SHIFT_FORWARD -> 07:30Z!
            dt_spring_nv = StoredDayTripDestination(
                id=uuid4(),
                plan_id=plan.id,
                day_trip_key="nyc-spring-nv",
                base_leg_key="leg-ny",
                city_code="QN",
                country_code="US",
                scheduled_day=1,
                return_minute_of_day=150,  # 02:30 nonexistent on 2026-03-08
                place_ids=(),
                estimated_minor=2000,
                notes="",
            )
            dt_spring_sf = StoredDayTripDestination(
                id=uuid4(),
                plan_id=plan.id,
                day_trip_key="nyc-spring-sf",
                base_leg_key="leg-ny",
                city_code="BX",
                country_code="US",
                scheduled_day=1,
                return_minute_of_day=150,  # 02:30 nonexistent on 2026-03-08
                place_ids=(),
                estimated_minor=2000,
                notes="",
            )
            sync_store.trips[trip.id] = dc_replace(
                sync_store.trips[trip.id],
                start_at_utc=datetime(2026, 3, 8, 5, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 3, 11, 3, 59, 59, tzinfo=UTC),
            )
            sync_store.r1_1.plans[plan.id] = dc_replace(
                sync_store.r1_1.plans[plan.id],
                day_trips=(dt_night, dt_spring_nv, dt_spring_sf),
                materialized_events=(),
            )
            # Unresolved gap -> 422 UNRESOLVED_DST_TIME + NONEXISTENT_LOCAL_TIME
            r_gap_u = await _cmd(
                "f7-gap-unres",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-gap-unres",
                    "title": "Before Gap",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-spring-nv",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T06:15:00Z",
                    "end_utc": "2026-03-08T06:45:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_gap_u.status_code == 422
            assert set(r_gap_u.json()["blocking_reasons"]) >= {
                "UNRESOLVED_DST_TIME",
                "NONEXISTENT_LOCAL_TIME",
            }
            assert r_gap_u.json()["required_decisions"] == ["day_trip:nyc-spring-nv"]

            # Materialize both gap DayTrips: NEXT_VALID (07:00Z) vs SHIFT_FORWARD (07:30Z)
            gap_res = {
                "day_trip:nyc-spring-nv": {"nonexistent_policy": "NEXT_VALID"},
                "day_trip:nyc-spring-sf": {"nonexistent_policy": "SHIFT_FORWARD"},
            }
            mp_gap = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-03-08", "resolutions": gap_res},
                    headers=headers,
                )
            ).json()
            assert mp_gap["can_apply_directly"] is True
            assert (
                await _cmd(
                    "f7-mat-gap",
                    "plan.dates.materialize",
                    plan.id,
                    {
                        "trip_start_date": "2026-03-08",
                        "rule_set_version": mp_gap["rule_set_version"],
                        "preview_input_hash": mp_gap["preview_input_hash"],
                        "preview_token": mp_gap["preview_token"],
                        "resolutions": gap_res,
                    },
                    base_version=sync_store.r1_1.plans[plan.id].plan_revision,
                )
            ).status_code == 200
            # NEXT_VALID (03:00 = 07:00Z): 06:30Z-07:00Z passes, 06:45Z-07:15Z blocked!
            assert (
                await _cmd(
                    "f7-nv-ok",
                    "booking.upsert",
                    uuid4(),
                    {
                        "trip_id": str(trip.id),
                        "booking_key": "bk-gap-nv-ok",
                        "title": "Exact Next Valid",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-spring-nv",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-03-08T06:30:00Z",
                        "end_utc": "2026-03-08T07:00:00Z",
                        "iana_timezone": "America/New_York",
                    },
                    base_version=0,
                )
            ).status_code == 201
            r_nv_over = await _cmd(
                "f7-nv-over",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-gap-nv-over",
                    "title": "Past Next Valid",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-spring-nv",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T06:45:00Z",
                    "end_utc": "2026-03-08T07:15:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_nv_over.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_nv_over.json()["blocking_reasons"]

            # SHIFT_FORWARD (03:30 = 07:30Z): 07:00Z-07:30Z passes, 07:15Z-07:45Z blocked!
            r_sf_ok = await _cmd(
                "f7-sf-ok",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-gap-sf-ok",
                    "title": "Exact Shift Forward",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-spring-sf",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T07:00:00Z",
                    "end_utc": "2026-03-08T07:30:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_sf_ok.status_code == 201, r_sf_ok.text
            r_sf_over = await _cmd(
                "f7-sf-over",
                "booking.upsert",
                uuid4(),
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-gap-sf-over",
                    "title": "Past Shift Forward",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "nyc-spring-sf",
                    "scheduled_day": 1,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T07:15:00Z",
                    "end_utc": "2026-03-08T07:45:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_sf_over.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_sf_over.json()["blocking_reasons"]


async def test_b2_rereview_f7_fixed_instant_gap_to_unambiguous_tzdb_drift() -> None:
    """F7 TZDB-drift regression: confirmed gap-resolved FIXED_INSTANT transit retains UTC authority.

    Uses clearly labelled simulated fixed-offset TzProviders to model a timezone-rule update
    (gap -> unambiguous); makes no claim about live IANA rule changes.
    """
    from datetime import timezone, tzinfo

    from travel_partner.modules.itinerary.application.execution_adapter import (
        evaluate_day_trip_return_window,
    )
    from travel_partner.modules.itinerary.application.structure_codec import (
        build_relative_items_from_plan,
        build_stored_materialized_events,
    )
    from travel_partner.modules.itinerary.domain.entities import assert_plan_invariants
    from travel_partner.modules.itinerary.domain.temporal import (
        DEFAULT_TZ_PROVIDER,
        LocalTimeResolutionChoice,
        apply_materialize_trip_dates,
        preview_materialize_trip_dates,
    )

    class _SimulatedFixedOffsetTzProvider:
        """Simulated updated TzProvider overriding America/New_York to a fixed offset."""

        def __init__(self, *, version: str, ny_offset_hours: int) -> None:
            self._version = version
            self._ny_tz = timezone(timedelta(hours=ny_offset_hours))

        @property
        def tzdb_version(self) -> str:
            return self._version

        def get_tzinfo(self, iana_timezone: str) -> tzinfo:
            if iana_timezone == "America/New_York":
                return self._ny_tz
            return DEFAULT_TZ_PROVIDER.get_tzinfo(iana_timezone)

    sim_ny_utc5 = _SimulatedFixedOffsetTzProvider(
        version="review-simulated-NY-no-DST-utc-5", ny_offset_hours=-5
    )
    sim_ny_utc4 = _SimulatedFixedOffsetTzProvider(
        version="review-simulated-NY-no-DST-utc-4", ny_offset_hours=-4
    )
    sim_ny_utc6 = _SimulatedFixedOffsetTzProvider(
        version="review-simulated-NY-no-DST-utc-6", ny_offset_hours=-6
    )

    now = datetime(2026, 12, 14, 17, 30, 0, tzinfo=UTC)
    clock = FixedClock(now)

    def _build_spring_transit_plan(
        base_plan: StoredTripPlan,
        *,
        policy: str,
    ) -> tuple[StoredTripPlan, StoredDayTripDestination]:
        leg1 = StoredTripLeg(
            id=base_plan.legs[0].id,
            plan_id=base_plan.id,
            leg_key="leg-ny",
            position=0,
            city_code="NYC",
            country_code="US",
            timezone="America/New_York",
            start_day=1,
            end_day=3,
            nights=2,
            started=False,
            estimated_minor=20000,
            source_stop_key=None,
        )
        leg2 = StoredTripLeg(
            id=uuid4(),
            plan_id=base_plan.id,
            leg_key="leg-bos",
            position=1,
            city_code="BOS",
            country_code="US",
            timezone="America/New_York",
            start_day=3,
            end_day=5,
            nights=2,
            started=False,
            estimated_minor=20000,
            source_stop_key=None,
        )
        tr_out = StoredInterLegTransit(
            id=uuid4(),
            plan_id=base_plan.id,
            transit_key="tr-ny-bos",
            from_leg_key="leg-ny",
            to_leg_key="leg-bos",
            position=0,
            status="SPECIFIED",
            options=(),
            selected_option_id=None,
            overnight_kind="NONE",
            overnight_nights=0,
            departure_day=3,
            departure_minute_of_day=150,  # 02:30 America/New_York (gap on 2026-03-08)
            started=False,
            estimated_minor=5000,
            estimated_duration_minutes=180,
            included_in_main_ticket=False,
        )
        dt_bk = StoredDayTripDestination(
            id=uuid4(),
            plan_id=base_plan.id,
            day_trip_key="dt-brooklyn",
            base_leg_key="leg-ny",
            city_code="BK",
            country_code="US",
            scheduled_day=3,
            return_minute_of_day=240,  # 04:00 (later than transit; transit is stricter bound)
            place_ids=(),
            estimated_minor=2000,
            notes="",
        )
        unmat = dc_replace(
            base_plan,
            total_days=5,
            legs=(leg1, leg2),
            inter_leg_transits=(tr_out,),
            day_trips=(dt_bk,),
            schedule_items=(),
            bookings=(),
            materialized_events=(),
        )
        assert_plan_invariants(unmat.to_domain())
        rel_items = build_relative_items_from_plan(unmat)
        choice = LocalTimeResolutionChoice(
            nonexistent_policy="NEXT_VALID" if policy == "NEXT_VALID" else "SHIFT_FORWARD"
        )
        res_map = {"transit:tr-ny-bos": choice}
        mat_prev = preview_materialize_trip_dates(
            trip_start_date=date(2026, 3, 6),  # Day 3 == 2026-03-08
            total_days=5,
            relative_items=rel_items,
            resolutions=res_map,
            tz_provider=DEFAULT_TZ_PROVIDER,
        )
        assert mat_prev.can_apply_directly is True
        mat_events = apply_materialize_trip_dates(
            trip_start_date=date(2026, 3, 6),
            total_days=5,
            relative_items=rel_items,
            preview=mat_prev,
            resolutions=res_map,
            tz_provider=DEFAULT_TZ_PROVIDER,
        )
        stored_mat = build_stored_materialized_events(
            relative_items=rel_items,
            materialized_events=mat_events,
            preview=mat_prev,
            effective_resolutions=res_map,
        )
        # Retain raw departure_minute_of_day=150 (02:30) while storing real materialized event!
        return dc_replace(unmat, materialized_events=stored_mat), dt_bk

    # -----------------------------------------------------------------
    # 1) Pure helper + real production materialization: NEXT_VALID & SHIFT_FORWARD
    # -----------------------------------------------------------------
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()
    protector = AesGcmBookingRefProtector.from_encoded_key(TEST_KEY_HEX)

    _tr0, base_plan0, _, _, _ = _seed_planning_trip(sync_store, account_id=uuid4(), now=now)
    plan_nv, dt_nv = _build_spring_transit_plan(base_plan0, policy="NEXT_VALID")
    ev_nv = next(ev for ev in plan_nv.materialized_events if ev.item_id == "transit:tr-ny-bos")
    assert ev_nv.time_basis == "FIXED_INSTANT"
    assert ev_nv.local_date == "2026-03-08"
    assert ev_nv.local_time == "03:00:00"
    assert ev_nv.utc_instant == "2026-03-08T07:00:00Z"
    assert ev_nv.offset_at_confirmation_seconds == -14400
    assert ev_nv.nonexistent_policy == "NEXT_VALID"

    # Under simulated UTC-05 (raw 02:30 -> unambiguous 07:30Z), confirmed 07:00Z MUST govern!
    ex_nv_late, unres_nv_late, _, _, st_nv_late = evaluate_day_trip_return_window(
        plan=plan_nv,
        day_trip=dt_nv,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 3, 8, 7, 5, 0, tzinfo=UTC),
        end_utc=datetime(2026, 3, 8, 7, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=10,
        reference_date=date(2026, 3, 8),
        tz_provider=sim_ny_utc5,
    )
    assert unres_nv_late == ()
    assert ex_nv_late is True
    assert st_nv_late is not None
    assert st_nv_late.source_item_id == "transit:tr-ny-bos"
    assert st_nv_late.cutoff_utc == datetime(2026, 3, 8, 7, 0, 0, tzinfo=UTC)

    # Exact-cutoff equality (06:45Z-07:00Z) and valid prior interval (06:40Z-06:55Z) pass!
    for s_utc, e_utc in (
        (datetime(2026, 3, 8, 6, 45, 0, tzinfo=UTC), datetime(2026, 3, 8, 7, 0, 0, tzinfo=UTC)),
        (datetime(2026, 3, 8, 6, 40, 0, tzinfo=UTC), datetime(2026, 3, 8, 6, 55, 0, tzinfo=UTC)),
    ):
        ex_ok, unres_ok, _, _, st_ok = evaluate_day_trip_return_window(
            plan=plan_nv,
            day_trip=dt_nv,
            leg_timezone="America/New_York",
            start_utc=s_utc,
            end_utc=e_utc,
            local_time_obj=None,
            duration_minutes=15,
            reference_date=date(2026, 3, 8),
            tz_provider=sim_ny_utc5,
        )
        assert unres_ok == ()
        assert ex_ok is False
        assert st_ok is not None and st_ok.cutoff_utc == datetime(2026, 3, 8, 7, 0, 0, tzinfo=UTC)

    # SHIFT_FORWARD (02:30 -> 03:30 = 07:30Z) under BOTH UTC-06 (raw->08:30Z) and UTC-04 (06:30Z)
    plan_sf, dt_sf = _build_spring_transit_plan(base_plan0, policy="SHIFT_FORWARD")
    ev_sf = next(ev for ev in plan_sf.materialized_events if ev.item_id == "transit:tr-ny-bos")
    assert ev_sf.local_time == "03:30:00"
    assert ev_sf.utc_instant == "2026-03-08T07:30:00Z"
    assert ev_sf.nonexistent_policy == "SHIFT_FORWARD"

    for sim_prov in (sim_ny_utc6, sim_ny_utc4):
        ex_sf_late, unres_sf_late, _, _, st_sf = evaluate_day_trip_return_window(
            plan=plan_sf,
            day_trip=dt_sf,
            leg_timezone="America/New_York",
            start_utc=datetime(2026, 3, 8, 7, 35, 0, tzinfo=UTC),
            end_utc=datetime(2026, 3, 8, 7, 45, 0, tzinfo=UTC),
            local_time_obj=None,
            duration_minutes=10,
            reference_date=date(2026, 3, 8),
            tz_provider=sim_prov,
        )
        assert unres_sf_late == ()
        assert ex_sf_late is True
        assert st_sf is not None and st_sf.cutoff_utc == datetime(2026, 3, 8, 7, 30, 0, tzinfo=UTC)

        ex_sf_ok, unres_sf_ok, _, _, _ = evaluate_day_trip_return_window(
            plan=plan_sf,
            day_trip=dt_sf,
            leg_timezone="America/New_York",
            start_utc=datetime(2026, 3, 8, 7, 15, 0, tzinfo=UTC),
            end_utc=datetime(2026, 3, 8, 7, 30, 0, tzinfo=UTC),
            local_time_obj=None,
            duration_minutes=15,
            reference_date=date(2026, 3, 8),
            tz_provider=sim_prov,
        )
        assert unres_sf_ok == ()
        assert ex_sf_ok is False

    # Fail-closed stale / corrupted FIXED_INSTANT provenance under drifted provider:
    # NEVER silently substitute newly derived 07:30Z candidate!
    for bad_plan in (
        # Corrupted offset (-18000 does not match 03:00 + 07:00Z)
        dc_replace(
            plan_nv,
            materialized_events=(dc_replace(ev_nv, offset_at_confirmation_seconds=-18000),),
        ),
        # Stale edited transit (05:00 -> delta < 0)
        dc_replace(
            plan_nv,
            inter_leg_transits=(
                dc_replace(plan_nv.inter_leg_transits[0], departure_minute_of_day=300),
            ),
        ),
        # Stale local_date (2026-03-07)
        dc_replace(
            plan_nv,
            materialized_events=(
                dc_replace(
                    ev_nv,
                    local_date="2026-03-07",
                    utc_instant="2026-03-07T07:00:00Z",
                ),
            ),
        ),
        # Wrong iana_timezone
        dc_replace(
            plan_nv,
            materialized_events=(dc_replace(ev_nv, iana_timezone="Europe/London"),),
        ),
        # Wrong day_index
        dc_replace(
            plan_nv,
            materialized_events=(dc_replace(ev_nv, day_index=2),),
        ),
    ):
        ex_bad, unres_bad, _, _, st_bad = evaluate_day_trip_return_window(
            plan=bad_plan,
            day_trip=dt_nv,
            leg_timezone="America/New_York",
            start_utc=datetime(2026, 3, 8, 6, 40, 0, tzinfo=UTC),
            end_utc=datetime(2026, 3, 8, 6, 55, 0, tzinfo=UTC),
            local_time_obj=None,
            duration_minutes=15,
            reference_date=date(2026, 3, 8),
            tz_provider=sim_ny_utc5,
        )
        assert ex_bad is False
        assert st_bad is None
        assert len(unres_bad) == 1
        assert unres_bad[0].source_item_id == "transit:tr-ny-bos"
        assert unres_bad[0].dst_status == "UNRESOLVED_TZDB_DRIFT"

    # FIXED_LOCAL DayTrip without outgoing transit retains local wall-clock authority under drift!
    dt_local_only = dc_replace(dt_nv, day_trip_key="dt-local-gap", return_minute_of_day=150)
    plan_local_only = dc_replace(
        plan_nv,
        inter_leg_transits=(),
        day_trips=(dt_local_only,),
        materialized_events=(
            dc_replace(
                ev_nv,
                item_id="day_trip:dt-local-gap",
                time_basis="FIXED_LOCAL",
                is_hard_booking=False,
            ),
        ),
    )
    ex_fl, unres_fl, _, _, st_fl = evaluate_day_trip_return_window(
        plan=plan_local_only,
        day_trip=dt_local_only,
        leg_timezone="America/New_York",
        start_utc=datetime(2026, 3, 8, 7, 5, 0, tzinfo=UTC),
        end_utc=datetime(2026, 3, 8, 7, 15, 0, tzinfo=UTC),
        local_time_obj=None,
        duration_minutes=10,
        reference_date=date(2026, 3, 8),
        tz_provider=sim_ny_utc5,
    )
    assert unres_fl == ()
    assert ex_fl is False
    assert st_fl is not None and st_fl.cutoff_utc == datetime(2026, 3, 8, 7, 30, 0, tzinfo=UTC)

    # -----------------------------------------------------------------
    # 2) Production HTTP ordinary writes + shared preview + locked Apply
    #    with simulated updated TzProvider (UTC-05 year-round)
    # -----------------------------------------------------------------
    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
        authorizer=authorizer,
        clock=clock,
    )
    trips_service = TripsService(uow_factory=uow_factory, authorizer=authorizer)
    sync_service = SyncService(
        uow_factory=uow_factory,
        idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, uow_factory),
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        booking_ref_protector=protector,
        tz_provider=sim_ny_utc5,
    )
    exploration_service = ExplorationService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock, preview_token_signer=signer
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory,
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        tz_provider=sim_ny_utc5,
    )
    execution_service = ExecutionService(
        uow_factory=uow_factory, authorizer=authorizer, clock=clock
    )
    finance_service = FinanceService(uow_factory=uow_factory, authorizer=authorizer)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_jwks_url=jwks_server.jwks_url,
            auth_audience=("authenticated",),
            auth_algorithms=(AuthAlgorithm.ES256,),
            database_enabled=False,
        )
        app = create_app(
            settings=settings,
            clock=clock,
            authorizer=authorizer,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            execution_service=execution_service,
            finance_service=finance_service,
            preview_token_signer=signer,
            booking_ref_protector=protector,
        )
        token = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="sub-b2-f7-drift",
            session_id="sess-b2-f7-drift",
            iat=now,
            exp=now + timedelta(hours=1),
            role="authenticated",
        )
        headers = {"Authorization": f"Bearer {token}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            boot = await client.post(
                "/api/v1/account/bootstrap",
                json={"device_id": "dev-b2-f7-drift", "preferred_currency": "USD"},
                headers=headers,
            )
            assert boot.status_code == 201
            account_id = UUID(boot.json()["account_id"])

            trip, plan, _, _, _ = _seed_planning_trip(sync_store, account_id=account_id, now=now)
            sync_store.trips[trip.id] = dc_replace(
                trip,
                start_timezone="America/New_York",
                end_timezone="America/New_York",
                start_at_utc=datetime(2026, 3, 6, 5, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 3, 11, 3, 59, 59, tzinfo=UTC),
            )
            plan_http, _ = _build_spring_transit_plan(plan, policy="NEXT_VALID")
            sync_store.r1_1.plans[plan.id] = plan_http

            async def _cmd(
                op_id: str,
                ctype: str,
                eid: UUID,
                payload: dict[str, Any],
                *,
                base_version: int | None,
            ) -> httpx.Response:
                body: dict[str, Any] = {
                    "operation_id": op_id,
                    "device_id": "dev-b2-f7-drift",
                    "sync_protocol_version": 3,
                    "command_type": ctype,
                    "entity_id": str(eid),
                    "client_created_at": now.isoformat(),
                    "payload": payload,
                }
                if base_version is not None:
                    body["base_version"] = base_version
                return await client.post("/api/v1/sync/commands", json=body, headers=headers)

            # Exact reviewer repro: schedule.item.create 07:05Z-07:15Z -> 422, ZERO writes!
            late_si_id = uuid4()
            r_late_si = await _cmd(
                "f7-drift-si-late",
                "schedule.item.create",
                late_si_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-drift-late",
                    "title": "Past Confirmed 07:00Z Transit",
                    "leg_key": "leg-ny",
                    "day_trip_key": "dt-brooklyn",
                    "day_index": 3,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T07:05:00Z",
                    "end_utc": "2026-03-08T07:15:00Z",
                    "iana_timezone": "America/New_York",
                    "duration_minutes": 10,
                },
                base_version=0,
            )
            assert r_late_si.status_code == 422, r_late_si.text
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_late_si.json()["blocking_reasons"]
            assert late_si_id not in sync_store.r1_1.schedule_items

            # Same late interval via booking.upsert -> 422, ZERO writes!
            late_bk_id = uuid4()
            r_late_bk = await _cmd(
                "f7-drift-bk-late",
                "booking.upsert",
                late_bk_id,
                {
                    "trip_id": str(trip.id),
                    "booking_key": "bk-drift-late",
                    "title": "Booking Past 07:00Z Transit",
                    "is_hard_booking": True,
                    "target_kind": "DAY_TRIP",
                    "target_id": "dt-brooklyn",
                    "scheduled_day": 3,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T07:05:00Z",
                    "end_utc": "2026-03-08T07:15:00Z",
                    "iana_timezone": "America/New_York",
                },
                base_version=0,
            )
            assert r_late_bk.status_code == 422, r_late_bk.text
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_late_bk.json()["blocking_reasons"]
            assert late_bk_id not in sync_store.r1_1.bookings

            # Exact-cutoff equality (06:45Z-07:00Z) accepted -> 201!
            eq_si_id = uuid4()
            r_eq_si = await _cmd(
                "f7-drift-si-exact",
                "schedule.item.create",
                eq_si_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-drift-exact",
                    "title": "Ends At Exact 07:00Z",
                    "leg_key": "leg-ny",
                    "day_trip_key": "dt-brooklyn",
                    "day_index": 3,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T06:45:00Z",
                    "end_utc": "2026-03-08T07:00:00Z",
                    "iana_timezone": "America/New_York",
                    "duration_minutes": 15,
                },
                base_version=0,
            )
            assert r_eq_si.status_code == 201, r_eq_si.text
            assert (
                await _cmd(
                    "f7-drift-si-exact-del",
                    "schedule.item.delete",
                    eq_si_id,
                    {"return_to_backup": False},
                    base_version=1,
                )
            ).status_code == 200

            # Shared Preview + locked Apply under drifted provider:
            # Create FIXED_LOCAL 01:20-01:40 (under UTC-05 = 06:20Z-06:40Z, valid before 07:00Z)
            shift_si_id = uuid4()
            r_shift_cr = await _cmd(
                "f7-drift-si-shift",
                "schedule.item.create",
                shift_si_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-drift-shift",
                    "title": "Early Ferry Walk",
                    "leg_key": "leg-ny",
                    "day_trip_key": "dt-brooklyn",
                    "day_index": 3,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-03-08",
                    "local_time": "01:20:00",
                    "iana_timezone": "America/New_York",
                    "duration_minutes": 20,
                },
                base_version=0,
            )
            assert r_shift_cr.status_code == 201, r_shift_cr.text

            # Shift +45m -> 02:05-02:25 (07:05Z-07:25Z > confirmed 07:00Z) -> BLOCKED!
            rip_bad = {
                "anchor_item_id": "it-drift-shift",
                "delta_minutes": 45,
                "scope_leg_id": "leg-ny",
                "scope_day_index": 3,
                "scope_day_trip_id": "dt-brooklyn",
            }
            r_rp_bad = await client.post(
                f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                json={"request": rip_bad},
                headers=headers,
            )
            assert r_rp_bad.status_code == 200, r_rp_bad.text
            rp_bad = r_rp_bad.json()
            assert rp_bad["can_apply"] is False
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_bad["blocking_reason_codes"]
            assert any(
                e["code"] == "DAY_TRIP_RETURN_WINDOW_EXCEEDED"
                and e["details"].get("cutoff_source_id") == "transit:tr-ny-bos"
                for e in rp_bad["resulting_conflicts"]["red_errors"]
            )
            rev_pre = sync_store.r1_1.plans[plan.id].plan_revision
            r_ra_bad = await _cmd(
                "f7-drift-rip-bad",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_bad["preview_input_hash"],
                    "preview_token": rp_bad["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_bad,
                },
                base_version=rev_pre,
            )
            assert r_ra_bad.status_code == 422
            assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ra_bad.json()["blocking_reasons"]
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_pre
            assert sync_store.r1_1.schedule_items[shift_si_id].local_time == time(1, 20, 0)

            # Shift +20m -> 01:40-02:00 (06:40Z-07:00Z, exact confirmed cutoff!) -> 200!
            rip_eq = {**rip_bad, "delta_minutes": 20}
            rp_eq = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                    json={"request": rip_eq},
                    headers=headers,
                )
            ).json()
            assert rp_eq["can_apply"] is True
            r_ra_eq = await _cmd(
                "f7-drift-rip-eq",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_eq["preview_input_hash"],
                    "preview_token": rp_eq["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_eq,
                },
                base_version=rev_pre,
            )
            assert r_ra_eq.status_code == 200, r_ra_eq.text
            assert sync_store.r1_1.schedule_items[shift_si_id].end_utc == datetime(
                2026, 3, 8, 7, 0, 0, tzinfo=UTC
            )

            # Corrupted drifted provenance -> fail closed on ordinary write & preview/Apply!
            cur_p = sync_store.r1_1.plans[plan.id]
            bad_ev = dc_replace(
                next(e for e in cur_p.materialized_events if e.item_id == "transit:tr-ny-bos"),
                offset_at_confirmation_seconds=-18000,
            )
            sync_store.r1_1.plans[plan.id] = dc_replace(cur_p, materialized_events=(bad_ev,))
            corrupt_si_id = uuid4()
            r_corrupt = await _cmd(
                "f7-drift-corrupt-si",
                "schedule.item.create",
                corrupt_si_id,
                {
                    "trip_id": str(trip.id),
                    "item_key": "it-drift-corrupt",
                    "title": "Should Require Review",
                    "leg_key": "leg-ny",
                    "day_trip_key": "dt-brooklyn",
                    "day_index": 3,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-03-08T06:00:00Z",
                    "end_utc": "2026-03-08T06:15:00Z",
                    "iana_timezone": "America/New_York",
                    "duration_minutes": 15,
                },
                base_version=0,
            )
            assert r_corrupt.status_code == 422, r_corrupt.text
            assert set(r_corrupt.json()["blocking_reasons"]) >= {
                "UNRESOLVED_DST_TIME",
                "UNRESOLVED_TZDB_DRIFT",
            }
            assert r_corrupt.json()["required_decisions"] == ["transit:tr-ny-bos"]
            assert corrupt_si_id not in sync_store.r1_1.schedule_items

            rip_corrupt = {**rip_bad, "delta_minutes": -10}
            rp_corrupt = (
                await client.post(
                    f"/api/v1/trips/{trip.id}/schedule/ripple-shift/preview",
                    json={"request": rip_corrupt},
                    headers=headers,
                )
            ).json()
            assert rp_corrupt["can_apply"] is False
            assert "UNRESOLVED_DST_TIME" in rp_corrupt["blocking_reason_codes"]
            assert "transit:tr-ny-bos" in rp_corrupt["unresolved_dst_item_ids"]
            rev_c = sync_store.r1_1.plans[plan.id].plan_revision
            r_ra_corrupt = await _cmd(
                "f7-drift-rip-corrupt",
                "schedule.ripple_shift.apply",
                plan.id,
                {
                    "preview_input_hash": rp_corrupt["preview_input_hash"],
                    "preview_token": rp_corrupt["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": rip_corrupt,
                },
                base_version=rev_c,
            )
            assert r_ra_corrupt.status_code == 422
            assert set(r_ra_corrupt.json()["blocking_reasons"]) >= {
                "UNRESOLVED_DST_TIME",
                "UNRESOLVED_TZDB_DRIFT",
            }
            assert r_ra_corrupt.json()["required_decisions"] == ["transit:tr-ny-bos"]
            assert sync_store.r1_1.plans[plan.id].plan_revision == rev_c
