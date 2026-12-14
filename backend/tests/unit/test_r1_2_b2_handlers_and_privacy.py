from __future__ import annotations

import ast
import base64
from datetime import UTC, datetime, timedelta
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
    StoredDayTripDestination,
    StoredInterLegTransit,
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
    """Ensure preview_tokens.py stays parseable by Ubuntu system Python 3.12 in Mobile CI."""
    src_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "travel_partner"
        / "core"
        / "preview_tokens.py"
    )
    ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path), feature_version=(3, 12))
