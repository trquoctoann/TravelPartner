from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx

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
from travel_partner.core.clock import FixedClock
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.accounts.application.service import AccountsService
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.execution.application.service import ExecutionService
from travel_partner.modules.exploration.application.service import ExplorationService
from travel_partner.modules.finance.application.service import FinanceService
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.sync.application.service import SyncService
from travel_partner.modules.sync.domain.entities import (
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
    compute_snapshot_checksum_v3,
)
from travel_partner.modules.trips.application.service import TripsService
from travel_partner.platform.crypto import AesGcmBookingRefProtector

_TEST_KEY_HEX = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


def _make_token(
    priv: Any,
    *,
    issuer: str,
    sub: str,
    now: datetime,
    session_id: str,
    scope: str | None = None,
) -> str:
    return _mint_jwt(
        priv,
        issuer=issuer,
        subject=sub,
        session_id=session_id,
        iat=now,
        exp=now + timedelta(hours=1),
        role=None if scope is not None else "authenticated",
        scope=scope,
    )


def _build_full_app(
    clock: FixedClock,
    jwks_server: Any,
) -> tuple[
    _InMemorySyncStore,
    Any,
]:
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()
    protector = AesGcmBookingRefProtector.from_encoded_key(_TEST_KEY_HEX)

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
        uow_factory=uow_factory,
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory,
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
    )
    execution_service = ExecutionService(
        uow_factory=uow_factory,
        authorizer=authorizer,
        clock=clock,
    )
    finance_service = FinanceService(uow_factory=uow_factory, authorizer=authorizer)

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
    return sync_store, app


async def _post_cmd(
    client: httpx.AsyncClient,
    token: str,
    *,
    op_id: str,
    command_type: str,
    entity_id: UUID,
    now: datetime,
    payload: dict[str, Any],
    base_version: int | None = None,
    protocol_version: int = 3,
) -> httpx.Response:
    body: dict[str, Any] = {
        "operation_id": op_id,
        "device_id": "r1-2-v3-device",
        "sync_protocol_version": protocol_version,
        "command_type": command_type,
        "entity_id": str(entity_id),
        "client_created_at": now.isoformat(),
        "payload": payload,
    }
    if base_version is not None:
        body["base_version"] = base_version
    return await client.post(
        "/api/v1/sync/commands",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_v3_snapshot_golden_checksums_and_sensitivity() -> None:
    empty_hash = compute_snapshot_checksum_v3(
        snapshot_cursor="v3:0:0",
        authorized_scopes=[],
        items=[],
        tombstones=[],
        candidate_routes=[],
        candidate_route_tombstones=[],
        trip_plans=[],
        trip_budgets=[],
        places=[],
        wishlist_items=[],
        wishlist_item_tombstones=[],
        bookings=[],
        booking_tombstones=[],
        schedule_items=[],
        schedule_item_tombstones=[],
        trip_lodgings=[],
        trip_lodging_tombstones=[],
        checklist_items=[],
        checklist_item_tombstones=[],
    )
    assert empty_hash == "7fcab19b1edcf08abbbb47672abc518376c686aa0b912f7b691fa0e0e648e83d"

    populated_hash = compute_snapshot_checksum_v3(
        snapshot_cursor="v3:42:7",
        authorized_scopes=[
            {
                "scope_version": 1,
                "scope_id": "trip:00000000-0000-0000-0000-000000000001",
                "key_epoch": 1,
            }
        ],
        items=[],
        tombstones=[],
        candidate_routes=[],
        candidate_route_tombstones=[],
        trip_plans=[],
        trip_budgets=[],
        places=[],
        wishlist_items=[],
        wishlist_item_tombstones=[],
        bookings=[
            {
                "version": 1,
                "status": "ACTIVE",
                "id": "00000000-0000-0000-0000-000000000010",
                "booking_key": "bk-1",
            }
        ],
        booking_tombstones=[],
        schedule_items=[
            {
                "title": "Phở Bát Đàn — 東京",
                "version": 1,
                "item_key": "it-1",
                "id": "00000000-0000-0000-0000-000000000020",
            }
        ],
        schedule_item_tombstones=[
            {
                "version": 2,
                "updated_at": "2026-12-14T03:00:00Z",
                "scope_id": "trip:00000000-0000-0000-0000-000000000001",
                "id": "00000000-0000-0000-0000-000000000021",
                "deleted_at": "2026-12-14T03:00:00Z",
            }
        ],
        trip_lodgings=[
            {
                "version": 1,
                "name": "Ryokan",
                "leg_key": "leg-1",
                "id": "00000000-0000-0000-0000-000000000030",
            }
        ],
        trip_lodging_tombstones=[],
        checklist_items=[
            {
                "version": 1,
                "title": "Check passport",
                "status": "NOT_STARTED",
                "id": "00000000-0000-0000-0000-000000000040",
            }
        ],
        checklist_item_tombstones=[],
    )
    assert populated_hash == "6698b7b92aab1b255e52aec2cf84399129465a49f6a933f7eb99fa9a1a5aae66"

    # Single-field sensitivity check
    mutated_hash = compute_snapshot_checksum_v3(
        snapshot_cursor="v3:42:8",
        authorized_scopes=[
            {
                "key_epoch": 1,
                "scope_id": "trip:00000000-0000-0000-0000-000000000001",
                "scope_version": 1,
            }
        ],
        items=[],
        tombstones=[],
        candidate_routes=[],
        candidate_route_tombstones=[],
        trip_plans=[],
        trip_budgets=[],
        places=[],
        wishlist_items=[],
        wishlist_item_tombstones=[],
        bookings=[
            {
                "booking_key": "bk-1",
                "id": "00000000-0000-0000-0000-000000000010",
                "status": "ACTIVE",
                "version": 1,
            }
        ],
        booking_tombstones=[],
        schedule_items=[
            {
                "id": "00000000-0000-0000-0000-000000000020",
                "item_key": "it-1",
                "title": "Phở Bát Đàn — 東京",
                "version": 1,
            }
        ],
        schedule_item_tombstones=[
            {
                "deleted_at": "2026-12-14T03:00:00Z",
                "id": "00000000-0000-0000-0000-000000000021",
                "scope_id": "trip:00000000-0000-0000-0000-000000000001",
                "updated_at": "2026-12-14T03:00:00Z",
                "version": 2,
            }
        ],
        trip_lodgings=[
            {
                "id": "00000000-0000-0000-0000-000000000030",
                "leg_key": "leg-1",
                "name": "Ryokan",
                "version": 1,
            }
        ],
        trip_lodging_tombstones=[],
        checklist_items=[
            {
                "id": "00000000-0000-0000-0000-000000000040",
                "status": "NOT_STARTED",
                "title": "Check passport",
                "version": 1,
            }
        ],
        checklist_item_tombstones=[],
    )
    assert mutated_hash != populated_hash


async def test_sync_v3_protocol_negotiation_and_cursor_410_upgrade_guard() -> None:
    now = datetime(2026, 12, 14, 9, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks_server, ec_priv):
        _store, app = _build_full_app(clock, jwks_server)
        tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-v3-guard",
            now=now,
            session_id="sess-v3-guard",
        )
        headers = {"Authorization": f"Bearer {tok}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            boot = await client.post(
                "/api/v1/account/bootstrap",
                json={"display_name": "V3 Guard", "preferred_currency": "JPY"},
                headers=headers,
            )
            assert boot.status_code == 201

            trip_id = uuid4()
            r_trip = await _post_cmd(
                client,
                tok,
                op_id="op-v3-trip-1",
                command_type="trip.create",
                entity_id=trip_id,
                now=now,
                protocol_version=3,
                payload={"title": "Kyoto Solo", "destination_summary": "Kyoto"},
            )
            assert r_trip.status_code == 201

            # 1. Unsupported protocol versions -> 426 [1, 2, 3]
            for bad_ver in (0, 4, 99):
                r_ch = await client.get(
                    f"/api/v1/sync/changes?protocol_version={bad_ver}", headers=headers
                )
                assert r_ch.status_code == 426
                assert r_ch.json()["supported_versions"] == [1, 2, 3]

                r_sn = await client.get(
                    f"/api/v1/sync/snapshot?protocol_version={bad_ver}", headers=headers
                )
                assert r_sn.status_code == 426
                assert r_sn.json()["supported_versions"] == [1, 2, 3]

                r_cm = await _post_cmd(
                    client,
                    tok,
                    op_id=f"op-bad-ver-{bad_ver}",
                    command_type="trip.create",
                    entity_id=uuid4(),
                    now=now,
                    protocol_version=bad_ver,
                    payload={"title": "Bad"},
                )
                assert r_cm.status_code == 426
                assert r_cm.json()["supported_versions"] == [1, 2, 3]

            # 2. B2 v3 commands rejected on v1 and v2 with 426 supported_versions=[3]
            for low_ver in (1, 2):
                r_low = await _post_cmd(
                    client,
                    tok,
                    op_id=f"op-b2-low-{low_ver}",
                    command_type="checklist.item.create",
                    entity_id=uuid4(),
                    now=now,
                    protocol_version=low_ver,
                    payload={"trip_id": str(trip_id), "title": "Passport"},
                )
                assert r_low.status_code == 426
                assert r_low.json()["code"] == "SYNC_PROTOCOL_UNSUPPORTED"
                assert r_low.json()["supported_versions"] == [3]

            # 3. Initial zero cursors accepted on v3 (v3:0:0, 0:0, v2:0:0)
            for zero_cur in ("v3:0:0", "0:0", "v2:0:0"):
                r_zero = await client.get(
                    f"/api/v1/sync/changes?protocol_version=3&cursor={zero_cur}",
                    headers=headers,
                )
                assert r_zero.status_code == 200
                body = r_zero.json()
                assert body["protocol_version"] == 3
                assert body["next_cursor"].startswith("v3:")
                assert len(body["changes"]) == 1

            # 4. Non-zero bare v1 cursor AND non-zero v2: cursor on v3 -> 410 SYNC_CURSOR_EXPIRED
            for stale_cur in ("10:1", "v2:10:1"):
                r_410 = await client.get(
                    f"/api/v1/sync/changes?protocol_version=3&cursor={stale_cur}&control_cursor=0:0",
                    headers=headers,
                )
                assert r_410.status_code == 410
                p = r_410.json()
                assert p["code"] == "SYNC_CURSOR_EXPIRED"
                assert p["resync_required"] is True
                assert p["min_retained_cursor"] == "v3:0:0"
                assert len(p["entitlement_events"]) == 1
                assert p["entitlement_events"][0]["scope_id"] == f"trip:{trip_id}"
                assert p["next_control_cursor"] != "0:0"

            # 5. Cross-version v3: cursor rejected on v1 and v2 with 422
            for low_ver in (1, 2):
                r_422 = await client.get(
                    f"/api/v1/sync/changes?protocol_version={low_ver}&cursor=v3:0:0",
                    headers=headers,
                )
                assert r_422.status_code == 422
                assert r_422.json()["code"] == "VALIDATION_ERROR"

            # 6. Malformed / leading-zero / overflowing v3 cursors -> 422
            for bad_cur in (
                "v3:01:0",
                "v3:1:01",
                "v3:-1:0",
                "v4:0:0",
                "v3:18446744073709551616:0",
                "v3:1:9223372036854775808",
            ):
                r_bad = await client.get(
                    f"/api/v1/sync/changes?protocol_version=3&cursor={bad_cur}",
                    headers=headers,
                )
                assert r_bad.status_code == 422


async def test_sync_v3_end_to_end_commands_changes_snapshot_and_v1_v2_compatibility() -> None:
    now = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks_server, ec_priv):
        store, app = _build_full_app(clock, jwks_server)
        tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-v3-e2e",
            now=now,
            session_id="sess-v3-e2e",
        )
        headers = {"Authorization": f"Bearer {tok}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            assert (
                await client.post(
                    "/api/v1/account/bootstrap",
                    json={"display_name": "Solo Explorer", "preferred_currency": "JPY"},
                    headers=headers,
                )
            ).status_code == 201

            trip_id = uuid4()
            route_id = uuid4()
            plan_id = uuid4()
            budget_id = uuid4()

            # Create Trip + Route + Finalize on protocol_version=3
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-e2e-trip",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    protocol_version=3,
                    payload={
                        "title": "Japan Solo",
                        "destination_summary": "Tokyo & Kyoto",
                        "base_currency": "JPY",
                        "start_timezone": "Asia/Tokyo",
                        "end_timezone": "Asia/Tokyo",
                    },
                )
            ).status_code == 201

            r_route = await _post_cmd(
                client,
                tok,
                op_id="op-e2e-route",
                command_type="route.create",
                entity_id=route_id,
                now=now,
                protocol_version=3,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Main Route",
                    "total_days": 5,
                    "start_boundary": {
                        "location_code": "SGN",
                        "country_code": "VN",
                        "timezone": "Asia/Ho_Chi_Minh",
                    },
                    "end_boundary": {
                        "location_code": "SGN",
                        "country_code": "VN",
                        "timezone": "Asia/Ho_Chi_Minh",
                    },
                    "day_budget_contexts": [
                        [1, "stop-tyo"],
                        [2, "stop-tyo"],
                        [3, "stop-tyo"],
                        [4, "stop-kyo"],
                        [5, "stop-kyo"],
                    ],
                    "main_stops": [
                        {
                            "stop_key": "stop-tyo",
                            "city_code": "TYO",
                            "country_code": "JP",
                            "timezone": "Asia/Tokyo",
                            "nights": 2,
                            "estimated_minor": "20000",
                        },
                        {
                            "stop_key": "stop-kyo",
                            "city_code": "KYO",
                            "country_code": "JP",
                            "timezone": "Asia/Tokyo",
                            "nights": 2,
                            "estimated_minor": "15000",
                        },
                    ],
                    "transits": [
                        {
                            "transit_key": "tr-tyo-kyo",
                            "from_stop_key": "stop-tyo",
                            "to_stop_key": "stop-kyo",
                            "status": "SPECIFIED",
                            "estimated_minor": "14000",
                            "estimated_duration_minutes": 140,
                        }
                    ],
                },
            )
            assert r_route.status_code == 201

            r_fin = await _post_cmd(
                client,
                tok,
                op_id="op-e2e-finalize",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=1,
                now=now,
                protocol_version=3,
                payload={
                    "candidate_route_id": str(route_id),
                    "plan_id": str(plan_id),
                    "budget_id": str(budget_id),
                    "expected_versions": {"candidate_route_version": 1},
                },
            )
            assert r_fin.status_code == 200
            fin_aff = {e["entity_type"]: e for e in r_fin.json()["affected_entities"]}
            assert UUID(fin_aff["trip_plan"]["entity_id"]) == plan_id
            plan_rev = fin_aff["trip_plan"]["committed_version"]
            leg1_key = fin_aff["trip_plan"]["snapshot"]["legs"][0]["leg_key"]
            assert plan_rev == 1

            # Schedule items: create -> update -> pin_toggle -> set_status -> delete
            item1_id = uuid4()
            item2_id = uuid4()
            item_del_id = uuid4()
            r_si1 = await _post_cmd(
                client,
                tok,
                op_id="op-si-1",
                command_type="schedule.item.create",
                entity_id=item1_id,
                base_version=0,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "item_key": "it-morning",
                    "title": "Phở Bát Đàn — 東京",
                    "leg_key": leg1_key,
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-20",
                    "local_time": "09:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
            )
            assert r_si1.status_code == 201
            assert r_si1.json()["entity_type"] == "schedule_item"

            r_si2 = await _post_cmd(
                client,
                tok,
                op_id="op-si-2",
                command_type="schedule.item.create",
                entity_id=item2_id,
                base_version=0,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "item_key": "it-museum",
                    "title": "National Museum",
                    "leg_key": leg1_key,
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-20",
                    "local_time": "11:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 90,
                },
            )
            assert r_si2.status_code == 201

            r_si_del_create = await _post_cmd(
                client,
                tok,
                op_id="op-si-del-c",
                command_type="schedule.item.create",
                entity_id=item_del_id,
                base_version=0,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "item_key": "it-temp",
                    "title": "Temp Walk",
                    "leg_key": leg1_key,
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-20",
                    "local_time": "15:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 45,
                },
            )
            assert r_si_del_create.status_code == 201

            r_upd = await _post_cmd(
                client,
                tok,
                op_id="op-si-1-upd",
                command_type="schedule.item.update",
                entity_id=item1_id,
                base_version=1,
                now=now,
                payload={"notes": "Arrive early"},
            )
            assert r_upd.status_code == 200

            r_pin = await _post_cmd(
                client,
                tok,
                op_id="op-si-1-pin",
                command_type="schedule.item.pin_toggle",
                entity_id=item1_id,
                base_version=2,
                now=now,
                payload={"pinned": True},
            )
            assert r_pin.status_code == 200
            plan_rev_before_status = store.r1_1.plans[plan_id].plan_revision

            r_status = await _post_cmd(
                client,
                tok,
                op_id="op-si-1-status",
                command_type="schedule.item.set_status",
                entity_id=item1_id,
                base_version=3,
                now=now,
                payload={"execution_status": "DONE"},
            )
            assert r_status.status_code == 200
            assert store.r1_1.plans[plan_id].plan_revision == plan_rev_before_status

            r_del = await _post_cmd(
                client,
                tok,
                op_id="op-si-del",
                command_type="schedule.item.delete",
                entity_id=item_del_id,
                base_version=1,
                now=now,
                payload={"return_to_backup": True},
            )
            assert r_del.status_code == 200

            # Booking upsert with raw PNR -> verify zero raw PNR everywhere
            raw_pnr = "SECRET-PNR-9876"
            bk_id = uuid4()
            r_bk = await _post_cmd(
                client,
                tok,
                op_id="op-bk-1",
                command_type="booking.upsert",
                entity_id=bk_id,
                base_version=0,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "booking_key": "bk-hotel-tyo",
                    "title": "Tokyo Boutique Hotel",
                    "is_hard_booking": True,
                    "target_kind": "LEG",
                    "target_id": leg1_key,
                    "scheduled_day": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-20",
                    "local_time": "14:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "confirmation_ref": raw_pnr,
                    "free_cancellation_deadline_utc": "2026-12-18T12:00:00Z",
                },
            )
            assert r_bk.status_code == 201
            assert raw_pnr not in r_bk.text
            bk_aff = {e["entity_type"]: e for e in r_bk.json()["affected_entities"]}
            assert bk_aff["booking"]["snapshot"]["confirmation_ref_redacted"] == "***9876"

            # Preview + Apply Ripple Shift via HTTP
            r_prev = await client.post(
                f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                json={
                    "request": {
                        "anchor_item_id": "it-museum",
                        "delta_minutes": 15,
                        "scope_leg_id": leg1_key,
                        "scope_day_index": 1,
                    }
                },
                headers=headers,
            )
            assert r_prev.status_code == 200
            prev = r_prev.json()
            cur_plan_rev = store.r1_1.plans[plan_id].plan_revision
            r_apply = await _post_cmd(
                client,
                tok,
                op_id="op-ripple-apply",
                command_type="schedule.ripple_shift.apply",
                entity_id=plan_id,
                base_version=cur_plan_rev,
                now=now,
                payload={
                    "preview_input_hash": prev["preview_input_hash"],
                    "preview_token": prev["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": {
                        "anchor_item_id": "it-museum",
                        "delta_minutes": 15,
                        "scope_leg_id": leg1_key,
                        "scope_day_index": 1,
                    },
                },
            )
            assert r_apply.status_code == 200

            # Preview + Apply Disruption Recovery via HTTP
            r_dis_prev = await client.post(
                f"/api/v1/trips/{trip_id}/schedule/disruption/preview",
                json={
                    "request": {
                        "trigger": "BAD_WEATHER",
                        "scope_leg_id": leg1_key,
                        "scope_day_index": 1,
                        "resume_after_utc": "2026-12-20T00:00:00Z",
                    }
                },
                headers=headers,
            )
            assert r_dis_prev.status_code == 200
            dis_prev = r_dis_prev.json()
            assert dis_prev["can_apply"] is True
            cur_plan_rev = store.r1_1.plans[plan_id].plan_revision
            r_dis_apply = await _post_cmd(
                client,
                tok,
                op_id="op-dis-apply",
                command_type="schedule.disruption.apply",
                entity_id=plan_id,
                base_version=cur_plan_rev,
                now=now,
                payload={
                    "preview_input_hash": dis_prev["preview_input_hash"],
                    "preview_token": dis_prev["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": {
                        "trigger": "BAD_WEATHER",
                        "scope_leg_id": leg1_key,
                        "scope_day_index": 1,
                        "resume_after_utc": "2026-12-20T00:00:00Z",
                    },
                },
            )
            assert r_dis_apply.status_code == 200

            # Preview + Apply Transport Switch detaching HardBooking -> NeedsReview -> Resolve
            ts_req = {
                "from_item_id": "it-morning",
                "to_item_id": "it-museum",
                "planned_mode": "TRAIN",
                "new_mode": "TAXI",
                "planned_duration_minutes": 30,
                "new_duration_minutes": 15,
                "inter_leg_booking_id": "bk-hotel-tyo",
                "confirm_hard_booking_detach": True,
            }
            r_ts_prev = await client.post(
                f"/api/v1/trips/{trip_id}/schedule/transport-switch/preview",
                json={"request": ts_req},
                headers=headers,
            )
            assert r_ts_prev.status_code == 200
            ts_prev = r_ts_prev.json()
            assert ts_prev["can_apply"] is True
            detach_effects = [
                eff
                for eff in ts_prev["proposed_effects"]
                if eff["effect_type"] == "BOOKING_DETACH_INTENT"
            ]
            assert len(detach_effects) == 1
            assert detach_effects[0]["details"]["external_vendor_cancelled"] is False

            cur_plan_rev = store.r1_1.plans[plan_id].plan_revision
            r_ts_apply = await _post_cmd(
                client,
                tok,
                op_id="op-ts-apply",
                command_type="schedule.transport.switch",
                entity_id=plan_id,
                base_version=cur_plan_rev,
                now=now,
                payload={
                    "preview_input_hash": ts_prev["preview_input_hash"],
                    "preview_token": ts_prev["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_req,
                },
            )
            assert r_ts_apply.status_code == 200
            nr_entries = store.r1_1.plans[plan_id].needs_review
            assert len(nr_entries) == 1
            nr_key = nr_entries[0].entry_key

            cur_plan_rev = store.r1_1.plans[plan_id].plan_revision
            r_nr = await _post_cmd(
                client,
                tok,
                op_id="op-nr-resolve",
                command_type="needs_review.resolve",
                entity_id=plan_id,
                base_version=cur_plan_rev,
                now=now,
                payload={
                    "entry_key": nr_key,
                    "resolution_action": "MARK_CANCELLED",
                },
            )
            assert r_nr.status_code == 200
            assert store.r1_1.bookings[bk_id].status == "CANCELLED"

            # Lodging upsert + update + delete
            lg1_id = uuid4()
            lg2_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-lg-1",
                    command_type="lodging.upsert",
                    entity_id=lg1_id,
                    base_version=0,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "leg_key": leg1_key,
                        "name": "Ryokan Hanabi",
                        "check_in_local_date": "2026-12-20",
                        "check_out_local_date": "2026-12-22",
                        "iana_timezone": "Asia/Tokyo",
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-lg-2",
                    command_type="lodging.upsert",
                    entity_id=lg2_id,
                    base_version=0,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "leg_key": leg1_key,
                        "name": "Temporary Capsule",
                        "check_in_local_date": "2026-12-20",
                        "check_out_local_date": "2026-12-21",
                        "iana_timezone": "Asia/Tokyo",
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-lg-2-del",
                    command_type="lodging.delete",
                    entity_id=lg2_id,
                    base_version=1,
                    now=now,
                    payload={},
                )
            ).status_code == 200

            # Checklist create + update + set_status(DONE, never creates booking) + delete
            bookings_before_cl = len(store.r1_1.bookings)
            cl1_id = uuid4()
            cl2_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-cl-1",
                    command_type="checklist.item.create",
                    entity_id=cl1_id,
                    base_version=0,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Confirm JR Pass",
                        "due_date": "2026-12-19",
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-cl-1-done",
                    command_type="checklist.item.set_status",
                    entity_id=cl1_id,
                    base_version=1,
                    now=now,
                    payload={"status": "DONE"},
                )
            ).status_code == 200
            assert len(store.r1_1.bookings) == bookings_before_cl

            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-cl-2",
                    command_type="checklist.item.create",
                    entity_id=cl2_id,
                    base_version=0,
                    now=now,
                    payload={"trip_id": str(trip_id), "title": "Buy umbrella"},
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-cl-2-del",
                    command_type="checklist.item.delete",
                    entity_id=cl2_id,
                    base_version=1,
                    now=now,
                    payload={},
                )
            ).status_code == 200

            # Compare v1, v2, and v3 /sync/changes feeds
            ch_v1 = (
                await client.get(
                    "/api/v1/sync/changes?protocol_version=1&cursor=0:0&limit=200",
                    headers=headers,
                )
            ).json()
            assert ch_v1["protocol_version"] == 1
            assert not ch_v1["next_cursor"].startswith("v")
            assert {c["entity_type"] for c in ch_v1["changes"]} == {"trip"}

            ch_v2 = (
                await client.get(
                    "/api/v1/sync/changes?protocol_version=2&cursor=v2:0:0&limit=200",
                    headers=headers,
                )
            ).json()
            assert ch_v2["protocol_version"] == 2
            assert ch_v2["next_cursor"].startswith("v2:")
            v2_types = {c["entity_type"] for c in ch_v2["changes"]}
            assert v2_types <= {
                "trip",
                "candidate_route",
                "trip_plan",
                "trip_budget",
                "place",
                "wishlist_item",
            }
            assert "booking" not in v2_types
            assert "schedule_item" not in v2_types
            assert "trip_lodging" not in v2_types
            assert "checklist_item" not in v2_types

            r_ch_v3 = await client.get(
                "/api/v1/sync/changes?protocol_version=3&cursor=v3:0:0&limit=200",
                headers=headers,
            )
            assert r_ch_v3.status_code == 200
            assert raw_pnr not in r_ch_v3.text
            ch_v3 = r_ch_v3.json()
            assert ch_v3["protocol_version"] == 3
            assert ch_v3["next_cursor"].startswith("v3:")
            v3_types = {c["entity_type"] for c in ch_v3["changes"]}
            assert {
                "trip",
                "candidate_route",
                "trip_plan",
                "trip_budget",
                "booking",
                "schedule_item",
                "trip_lodging",
                "checklist_item",
            } <= v3_types

            # Compare v1, v2, and v3 /sync/snapshot responses and checksums
            sn_v1 = (
                await client.get("/api/v1/sync/snapshot?protocol_version=1", headers=headers)
            ).json()
            assert sn_v1["protocol_version"] == 1
            assert not sn_v1["snapshot_cursor"].startswith("v")
            assert sn_v1["candidate_routes"] is None
            assert sn_v1["bookings"] is None
            assert sn_v1["schedule_items"] is None
            assert sn_v1["trip_lodgings"] is None
            assert sn_v1["checklist_items"] is None
            assert sn_v1["checksum_sha256"] == compute_snapshot_checksum(
                snapshot_cursor=sn_v1["snapshot_cursor"],
                authorized_scopes=sn_v1["authorized_scopes"],
                items=sn_v1["items"],
                tombstones=sn_v1["tombstones"],
            )

            sn_v2 = (
                await client.get("/api/v1/sync/snapshot?protocol_version=2", headers=headers)
            ).json()
            assert sn_v2["protocol_version"] == 2
            assert sn_v2["snapshot_cursor"].startswith("v2:")
            assert sn_v2["bookings"] is None
            assert sn_v2["booking_tombstones"] is None
            assert sn_v2["schedule_items"] is None
            assert sn_v2["schedule_item_tombstones"] is None
            assert sn_v2["trip_lodgings"] is None
            assert sn_v2["trip_lodging_tombstones"] is None
            assert sn_v2["checklist_items"] is None
            assert sn_v2["checklist_item_tombstones"] is None
            assert len(sn_v2["trip_plans"]) == 1
            assert len(sn_v2["trip_plans"][0]["schedule_items"]) == 2
            assert sn_v2["checksum_sha256"] == compute_snapshot_checksum_v2(
                snapshot_cursor=sn_v2["snapshot_cursor"],
                authorized_scopes=sn_v2["authorized_scopes"],
                items=sn_v2["items"],
                tombstones=sn_v2["tombstones"],
                candidate_routes=sn_v2["candidate_routes"],
                candidate_route_tombstones=sn_v2["candidate_route_tombstones"],
                trip_plans=sn_v2["trip_plans"],
                trip_budgets=sn_v2["trip_budgets"],
                places=sn_v2["places"],
                wishlist_items=sn_v2["wishlist_items"],
                wishlist_item_tombstones=sn_v2["wishlist_item_tombstones"],
            )

            r_sn_v3 = await client.get("/api/v1/sync/snapshot?protocol_version=3", headers=headers)
            assert r_sn_v3.status_code == 200
            assert raw_pnr not in r_sn_v3.text
            sn_v3 = r_sn_v3.json()
            assert sn_v3["protocol_version"] == 3
            assert sn_v3["snapshot_cursor"].startswith("v3:")
            assert len(sn_v3["bookings"]) == 1
            assert len(sn_v3["schedule_items"]) == 2
            assert len(sn_v3["schedule_item_tombstones"]) == 2  # deleted temp + cancelled hard bk
            assert len(sn_v3["trip_lodgings"]) == 1
            assert len(sn_v3["trip_lodging_tombstones"]) == 1
            assert len(sn_v3["checklist_items"]) == 1
            assert len(sn_v3["checklist_item_tombstones"]) == 1
            assert sn_v3["checksum_sha256"] == compute_snapshot_checksum_v3(
                snapshot_cursor=sn_v3["snapshot_cursor"],
                authorized_scopes=sn_v3["authorized_scopes"],
                items=sn_v3["items"],
                tombstones=sn_v3["tombstones"],
                candidate_routes=sn_v3["candidate_routes"],
                candidate_route_tombstones=sn_v3["candidate_route_tombstones"],
                trip_plans=sn_v3["trip_plans"],
                trip_budgets=sn_v3["trip_budgets"],
                places=sn_v3["places"],
                wishlist_items=sn_v3["wishlist_items"],
                wishlist_item_tombstones=sn_v3["wishlist_item_tombstones"],
                bookings=sn_v3["bookings"],
                booking_tombstones=sn_v3["booking_tombstones"],
                schedule_items=sn_v3["schedule_items"],
                schedule_item_tombstones=sn_v3["schedule_item_tombstones"],
                trip_lodgings=sn_v3["trip_lodgings"],
                trip_lodging_tombstones=sn_v3["trip_lodging_tombstones"],
                checklist_items=sn_v3["checklist_items"],
                checklist_item_tombstones=sn_v3["checklist_item_tombstones"],
            )

            # Confirm zero raw PNR in idempotency records, audits, bookings, or outbox messages
            assert len(store.idempotency) > 0
            assert raw_pnr not in str(store.idempotency)
            assert len(store.accounts_store.audit_events) > 0
            assert raw_pnr not in str(store.accounts_store.audit_events)
            assert len(store.r1_1.outbox_messages) > 0
            assert raw_pnr not in str(store.r1_1.outbox_messages)
            assert raw_pnr not in str(store.r1_1.bookings)


async def test_sync_v3_lost_ack_replay_intervening_writes_compaction_and_pre_upgrade_v2() -> None:
    now = datetime(2026, 12, 14, 11, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks_server, ec_priv):
        store, app = _build_full_app(clock, jwks_server)
        tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-v3-replay",
            now=now,
            session_id="sess-v3-replay",
        )
        headers = {"Authorization": f"Bearer {tok}"}

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            assert (
                await client.post(
                    "/api/v1/account/bootstrap",
                    json={"display_name": "Replay User", "preferred_currency": "JPY"},
                    headers=headers,
                )
            ).status_code == 201

            trip_id = uuid4()
            route_id = uuid4()

            # Pre-upgrade v2 commands replay cleanly with unchanged fingerprints
            r_trip = await _post_cmd(
                client,
                tok,
                op_id="op-pre-v2-trip",
                command_type="trip.create",
                entity_id=trip_id,
                now=now,
                protocol_version=2,
                payload={"title": "Pre-upgrade Trip", "destination_summary": "Osaka"},
            )
            assert r_trip.status_code == 201

            route_payload = {
                "trip_id": str(trip_id),
                "title": "Osaka Route",
                "total_days": 3,
                "main_stops": [
                    {
                        "stop_key": "stop-osa",
                        "city_code": "OSA",
                        "country_code": "JP",
                        "timezone": "Asia/Tokyo",
                        "nights": 2,
                    }
                ],
            }
            r_route = await _post_cmd(
                client,
                tok,
                op_id="op-pre-v2-route",
                command_type="route.create",
                entity_id=route_id,
                now=now,
                protocol_version=2,
                payload=route_payload,
            )
            assert r_route.status_code == 201
            r_route_replay = await _post_cmd(
                client,
                tok,
                op_id="op-pre-v2-route",
                command_type="route.create",
                entity_id=route_id,
                now=now,
                protocol_version=2,
                payload=route_payload,
            )
            assert r_route_replay.status_code == 200
            assert r_route_replay.json()["replayed"] is True

            r_fin = await _post_cmd(
                client,
                tok,
                op_id="op-pre-v2-fin",
                command_type="trip.start_known_route",
                entity_id=trip_id,
                base_version=1,
                now=now,
                protocol_version=2,
                payload={
                    "candidate_route_id": str(route_id),
                    "plan_id": str(uuid4()),
                    "budget_id": str(uuid4()),
                    "expected_versions": {"candidate_route_version": 1},
                },
            )
            assert r_fin.status_code == 200
            fin_aff = {e["entity_type"]: e for e in r_fin.json()["affected_entities"]}
            leg_key = fin_aff["trip_plan"]["snapshot"]["legs"][0]["leg_key"]

            # Fresh v3 booking.upsert create -> 201
            raw_pnr = "CONF-REPLAY-7777"
            bk_id = uuid4()
            bk_create_payload = {
                "trip_id": str(trip_id),
                "booking_key": "bk-replay",
                "title": "Osaka Hotel V1",
                "is_hard_booking": True,
                "target_kind": "LEG",
                "target_id": leg_key,
                "scheduled_day": 1,
                "time_basis": "FIXED_LOCAL",
                "local_date": "2026-12-20",
                "local_time": "15:00:00",
                "iana_timezone": "Asia/Tokyo",
                "duration_minutes": 60,
                "confirmation_ref": raw_pnr,
            }
            r_bk1 = await _post_cmd(
                client,
                tok,
                op_id="op-v3-bk-create",
                command_type="booking.upsert",
                entity_id=bk_id,
                base_version=0,
                now=now,
                protocol_version=3,
                payload=bk_create_payload,
            )
            assert r_bk1.status_code == 201
            assert r_bk1.json()["replayed"] is False
            assert r_bk1.json()["version"] == 1

            # Intervening update bumps booking to version=2 with new title
            r_bk2 = await _post_cmd(
                client,
                tok,
                op_id="op-v3-bk-update",
                command_type="booking.upsert",
                entity_id=bk_id,
                base_version=1,
                now=now,
                protocol_version=3,
                payload={**bk_create_payload, "title": "Osaka Hotel V2"},
            )
            assert r_bk2.status_code == 200
            assert r_bk2.json()["version"] == 2

            # Replay original create op -> 200, replayed=True, keeps committed_version=1 & V1 snap
            r_replay1 = await _post_cmd(
                client,
                tok,
                op_id="op-v3-bk-create",
                command_type="booking.upsert",
                entity_id=bk_id,
                base_version=0,
                now=now,
                protocol_version=3,
                payload=bk_create_payload,
            )
            assert r_replay1.status_code == 200
            assert raw_pnr not in r_replay1.text
            rep1_body = r_replay1.json()
            assert rep1_body["replayed"] is True
            assert rep1_body["version"] == 1
            rep1_aff = {e["entity_type"]: e for e in rep1_body["affected_entities"]}
            assert rep1_aff["booking"]["committed_version"] == 1
            assert rep1_aff["booking"]["snapshot"]["title"] == "Osaka Hotel V1"
            assert rep1_aff["booking"]["snapshot"]["confirmation_ref_redacted"] == "***7777"

            # Simulate sync_changes compaction -> live RLS fallback still keeps committed_version=1
            store.sync_changes = [
                ch for ch in store.sync_changes if ch.origin_operation_id != "op-v3-bk-create"
            ]
            r_replay2 = await _post_cmd(
                client,
                tok,
                op_id="op-v3-bk-create",
                command_type="booking.upsert",
                entity_id=bk_id,
                base_version=0,
                now=now,
                protocol_version=3,
                payload=bk_create_payload,
            )
            assert r_replay2.status_code == 200
            assert raw_pnr not in r_replay2.text
            rep2_body = r_replay2.json()
            assert rep2_body["replayed"] is True
            assert rep2_body["version"] == 1
            rep2_aff = {e["entity_type"]: e for e in rep2_body["affected_entities"]}
            assert rep2_aff["booking"]["committed_version"] == 1
            assert rep2_aff["booking"]["snapshot"]["title"] == "Osaka Hotel V2"
            assert rep2_aff["booking"]["snapshot"]["confirmation_ref_redacted"] == "***7777"

            # Altered payload with same operation_id -> 409 IDEMPOTENCY_MISMATCH
            r_mismatch = await _post_cmd(
                client,
                tok,
                op_id="op-v3-bk-create",
                command_type="booking.upsert",
                entity_id=bk_id,
                base_version=0,
                now=now,
                protocol_version=3,
                payload={**bk_create_payload, "title": "Tampered Title"},
            )
            assert r_mismatch.status_code == 409
            assert r_mismatch.json()["code"] == "IDEMPOTENCY_MISMATCH"
