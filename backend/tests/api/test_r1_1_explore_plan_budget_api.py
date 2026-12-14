from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from tests.api.test_accounts_api import _InMemoryAccountsStore, _InMemoryAccountsUoWFactory
from tests.api.test_trips_and_sync_api import (
    _InMemoryIdempotencyCoordinator,
    _InMemorySyncStore,
    _InMemorySyncUoWFactory,
    _mint_jwt,
    _running_ec_jwks,
)
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.clock import FixedClock
from travel_partner.modules.accounts.application.service import AccountsService
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.exploration.application.service import ExplorationService
from travel_partner.modules.finance.application.service import FinanceService
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.domain.entities import BookingRecord
from travel_partner.modules.sync.application.service import SyncService
from travel_partner.modules.sync.domain.entities import (
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
)
from travel_partner.modules.trips.application.service import TripsService


def _make_token(
    priv: ec.EllipticCurvePrivateKey,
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


def _build_services(
    clock: FixedClock,
) -> tuple[
    _InMemorySyncStore,
    AccountsService,
    TripsService,
    SyncService,
    ExplorationService,
    ItineraryService,
    FinanceService,
]:
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    sync_uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    return (
        sync_store,
        AccountsService(
            uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
            authorizer=authorizer,
            clock=clock,
        ),
        TripsService(uow_factory=sync_uow_factory, authorizer=authorizer),
        SyncService(
            uow_factory=sync_uow_factory,
            idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, sync_uow_factory),
            authorizer=authorizer,
            clock=clock,
        ),
        ExplorationService(uow_factory=sync_uow_factory, authorizer=authorizer),
        ItineraryService(uow_factory=sync_uow_factory, authorizer=authorizer),
        FinanceService(uow_factory=sync_uow_factory, authorizer=authorizer),
    )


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
    protocol_version: int = 2,
) -> httpx.Response:
    body: dict[str, Any] = {
        "operation_id": op_id,
        "device_id": "r1-1-test-device",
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


async def test_r1_1_read_endpoints_fail_closed_and_enforce_scopes_and_isolation() -> None:
    now = datetime(2026, 12, 7, 9, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    (
        _store,
        accounts_service,
        trips_service,
        sync_service,
        exploration_service,
        itinerary_service,
        finance_service,
    ) = _build_services(clock)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_audience=("authenticated",),
            auth_jwks_url=jwks_server.jwks_url,
            auth_algorithms=(AuthAlgorithm.ES256,),
        )
        app = create_app(
            settings,
            clock=clock,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            finance_service=finance_service,
        )
        alpha_tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-r1-alpha",
            now=now,
            session_id="sess-r1-alpha",
        )
        alpha_ro_tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-r1-alpha",
            now=now,
            session_id="sess-r1-alpha",
            scope="trips:read",
        )
        beta_tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-r1-beta",
            now=now,
            session_id="sess-r1-beta",
        )
        trip_id = uuid4()
        route_id = uuid4()

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            # 1. Unauthenticated -> 401 on all 4 R1.1 read endpoints.
            for path in (
                f"/api/v1/trips/{trip_id}/routes",
                f"/api/v1/trips/{trip_id}/routes/comparison",
                f"/api/v1/trips/{trip_id}/plan",
                f"/api/v1/trips/{trip_id}/budget",
            ):
                r_unauth = await client.get(path)
                assert r_unauth.status_code == 401
                assert r_unauth.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)

            # Bootstrap Alpha & Beta.
            assert (
                await client.post(
                    "/api/v1/account/bootstrap",
                    json={"display_name": "Alpha", "preferred_currency": "VND"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 201
            assert (
                await client.post(
                    "/api/v1/account/bootstrap",
                    json={"display_name": "Beta", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {beta_tok}"},
                )
            ).status_code == 201

            # Create Trip for Alpha.
            r_trip = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-t1",
                command_type="trip.create",
                entity_id=trip_id,
                now=now,
                payload={"title": "Japan Autumn", "destination_summary": "Tokyo & Kyoto"},
            )
            assert r_trip.status_code == 201

            # 2. R1.1 write command on sync_protocol_version=1 MUST fail closed with 426.
            r_v1_r11 = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-r1-v1-reject",
                command_type="route.create",
                entity_id=route_id,
                now=now,
                protocol_version=1,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Blocked on v1",
                    "total_days": 4,
                    "main_stops": [
                        {
                            "stop_key": "s1",
                            "city_code": "TYO",
                            "country_code": "JP",
                            "timezone": "Asia/Tokyo",
                            "nights": 3,
                        }
                    ],
                },
            )
            assert r_v1_r11.status_code == 426
            assert r_v1_r11.json()["code"] == "SYNC_PROTOCOL_UNSUPPORTED"
            assert r_v1_r11.json()["supported_versions"] == [2, 3]

            # 3. Narrowed trips:read token allowed on reads, denied 403 on R1.1 writes.
            r_ro_list = await client.get(
                f"/api/v1/trips/{trip_id}/routes",
                headers={"Authorization": f"Bearer {alpha_ro_tok}"},
            )
            assert r_ro_list.status_code == 200
            assert r_ro_list.json()["items"] == []

            r_ro_write = await _post_cmd(
                client,
                alpha_ro_tok,
                op_id="op-r1-ro-deny",
                command_type="route.create",
                entity_id=route_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "title": "RO denied",
                    "total_days": 4,
                    "main_stops": [
                        {
                            "stop_key": "s1",
                            "city_code": "TYO",
                            "country_code": "JP",
                            "timezone": "Asia/Tokyo",
                            "nights": 3,
                        }
                    ],
                },
            )
            assert r_ro_write.status_code == 403
            assert r_ro_write.json()["code"] == "FORBIDDEN"

            # 4. Missing plan & budget on EXPLORING trip -> 404.
            assert (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 404
            assert (
                await client.get(
                    f"/api/v1/trips/{trip_id}/budget",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 404

            # 5. Cross-account Beta access to Alpha's trip MUST conceal with 404 on all 4 reads.
            for path in (
                f"/api/v1/trips/{trip_id}/routes",
                f"/api/v1/trips/{trip_id}/routes/comparison",
                f"/api/v1/trips/{trip_id}/plan",
                f"/api/v1/trips/{trip_id}/budget",
            ):
                r_beta = await client.get(
                    path,
                    headers={"Authorization": f"Bearer {beta_tok}"},
                )
                assert r_beta.status_code == 404
                assert r_beta.json()["code"] == "NOT_FOUND"


async def test_r1_1_explore_compare_finalize_budget_and_sync_v2_end_to_end() -> None:
    now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    (
        store,
        accounts_service,
        trips_service,
        sync_service,
        exploration_service,
        itinerary_service,
        finance_service,
    ) = _build_services(clock)

    private_note_sentinel = "SUPER_SECRET_SOLO_ITINERARY_NOTE_4242"

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_audience=("authenticated",),
            auth_jwks_url=jwks_server.jwks_url,
            auth_algorithms=(AuthAlgorithm.ES256,),
        )
        app = create_app(
            settings,
            clock=clock,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            finance_service=finance_service,
        )
        alpha_tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-e2e-alpha",
            now=now,
            session_id="sess-e2e-alpha",
        )
        trip_id = uuid4()
        route_a_id = uuid4()
        route_b_id = uuid4()
        plan_id = uuid4()
        budget_id = uuid4()
        mirror_route_id = uuid4()
        mirror_route_2_id = uuid4()

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            # Bootstrap Alpha (preferred_currency=VND).
            assert (
                await client.post(
                    "/api/v1/account/bootstrap",
                    json={"display_name": "Explorer", "preferred_currency": "VND"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 201

            # 1. Create Solo Trip via v1 command (then verify v1 cursor).
            r_trip = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-trip-1",
                command_type="trip.create",
                entity_id=trip_id,
                now=now,
                protocol_version=1,
                payload={
                    "title": "Japan + Vietnam Loop",
                    "destination_summary": "Hanoi & Tokyo",
                    "expected_travelers": 2,
                    "notes": private_note_sentinel,
                },
            )
            assert r_trip.status_code == 201
            assert r_trip.json()["entity_type"] == "trip"

            # Pull on v1 to obtain a real non-zero bare v1 cursor.
            r_v1_pull_1 = await client.get(
                "/api/v1/sync/changes?protocol_version=1",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_v1_pull_1.status_code == 200
            v1_cursor_after_trip = r_v1_pull_1.json()["next_cursor"]
            assert ":" in v1_cursor_after_trip
            assert not v1_cursor_after_trip.startswith("v2:")

            # 2. route.create Route A (with 0-night transit stop, boundaries, N-1 transits).
            r_route_a = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-route-a",
                command_type="route.create",
                entity_id=route_a_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Route A: Hanoi -> Da Nang (0n) -> Tokyo",
                    "notes": private_note_sentinel,
                    "total_days": 6,
                    "expected_travelers": 2,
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
                    "main_stops": [
                        {
                            "stop_key": "stop-han",
                            "city_code": "HAN",
                            "country_code": "VN",
                            "timezone": "Asia/Ho_Chi_Minh",
                            "nights": 2,
                            "estimated_minor": "2000000",
                            "overlap_lodging_minor": "250000",
                            "spend_tier": "MID",
                        },
                        {
                            "stop_key": "stop-dad",
                            "city_code": "DAD",
                            "country_code": "VN",
                            "timezone": "Asia/Ho_Chi_Minh",
                            "nights": 0,
                            "estimated_minor": "300000",
                        },
                        {
                            "stop_key": "stop-tyo",
                            "city_code": "TYO",
                            "country_code": "JP",
                            "timezone": "Asia/Tokyo",
                            "nights": 3,
                            "estimated_minor": "8000000",
                        },
                    ],
                    "transits": [
                        {
                            "transit_key": "tr-1",
                            "from_stop_key": "stop-han",
                            "to_stop_key": "stop-dad",
                            "status": "SPECIFIED",
                            "estimated_minor": "1500000",
                            "estimated_duration_minutes": 85,
                        },
                        {
                            "transit_key": "tr-2",
                            "from_stop_key": "stop-dad",
                            "to_stop_key": "stop-tyo",
                            "status": "UNSPECIFIED",
                        },
                    ],
                    "day_budget_contexts": [[1, "stop-han"], [3, "stop-dad"], [4, "stop-tyo"]],
                },
            )
            assert r_route_a.status_code == 201
            a_body = r_route_a.json()
            assert a_body["entity_type"] == "candidate_route"
            assert a_body["version"] == 1
            assert len(a_body["affected_entities"]) == 1
            assert a_body["affected_entities"][0]["snapshot"]["is_anchor"] is True

            # 3. route.update_meta, route.stop.update_details, route.transit.upsert, day_trip.
            r_meta = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-route-a-meta",
                command_type="route.update_meta",
                entity_id=route_a_id,
                base_version=1,
                now=now,
                payload={"title": "Route A: Hanoi -> Da Nang -> Tokyo (Refined)"},
            )
            assert r_meta.status_code == 200
            assert r_meta.json()["version"] == 2

            r_stop = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-route-a-stop",
                command_type="route.stop.update_details",
                entity_id=route_a_id,
                base_version=2,
                now=now,
                payload={
                    "stop_key": "stop-han",
                    "estimated_minor": "2200000",
                    "spend_tier": "COMFORT",
                    "notes": "Old Quarter boutique hotel",
                },
            )
            assert r_stop.status_code == 200
            assert r_stop.json()["version"] == 3

            r_tr = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-route-a-transit",
                command_type="route.transit.upsert",
                entity_id=route_a_id,
                base_version=3,
                now=now,
                payload={
                    "transit_key": "tr-2",
                    "status": "SPECIFIED",
                    "estimated_minor": "6000000",
                    "estimated_duration_minutes": 340,
                    "selected_option_id": "opt-flt-1",
                    "options": [
                        {
                            "option_id": "opt-flt-1",
                            "label": "DAD -> NRT direct",
                            "mode": "FLIGHT",
                            "door_to_door_buffer_minutes": 120,
                            "estimated_minor": "6000000",
                            "pricing_basis": "PER_PERSON",
                            "segments": [
                                {
                                    "segment_id": "seg-1",
                                    "origin_code": "DAD",
                                    "destination_code": "TYO",
                                    "mode": "FLIGHT",
                                    "duration_minutes": 340,
                                    "waypoints": [
                                        {
                                            "waypoint_id": "wp-1",
                                            "city_code": "TPE",
                                            "country_code": "TW",
                                            "layover_minutes": 90,
                                            "transit_hotel_night": False,
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                },
            )
            assert r_tr.status_code == 200
            assert r_tr.json()["version"] == 4

            r_dt = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-route-a-dt",
                command_type="route.day_trip.upsert",
                entity_id=route_a_id,
                base_version=4,
                now=now,
                payload={
                    "day_trip_key": "dt-nikko",
                    "base_stop_key": "stop-tyo",
                    "city_code": "NIKKO",
                    "country_code": "JP",
                    "estimated_minor": "1200000",
                    "notes": "Shinkansen day trip",
                },
            )
            assert r_dt.status_code == 200
            assert r_dt.json()["version"] == 5

            # 4. Multi-currency route.cost_line.upsert (JPY -> VND) + route.cost_line.remove.
            fx_spec = {
                "snapshot_key": "fx-jpy-vnd-2026-12-07",
                "base_currency": "JPY",
                "quote_currency": "VND",
                "rate": "165.50",
                "source_type": "MANUAL_OVERRIDE",
                "source_ref": "user-manual-rate",
                "observed_at_utc": now.isoformat(),
                "rounding_mode": "ROUND_HALF_EVEN",
            }
            r_cl1 = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-cl1",
                command_type="route.cost_line.upsert",
                entity_id=route_a_id,
                base_version=5,
                now=now,
                payload={
                    "line_key": "cl-tyo-hotel",
                    "level": "DESTINATION_MAIN_STOP",
                    "source_ref_id": "stop-tyo",
                    "category": "LODGING",
                    "unit_basis": "PER_ROOM_PER_NIGHT",
                    "unit_amount_minor": "15000",
                    "unit_currency": "JPY",
                    "fx_snapshot": fx_spec,
                    "nights_applied": 3,
                    "room_capacity": 2,
                },
            )
            assert r_cl1.status_code == 200
            assert r_cl1.json()["version"] == 6
            created_fx_id = r_cl1.json()["affected_entities"][0]["snapshot"]["cost_lines"][0][
                "fx_snapshot_id"
            ]

            r_cl2 = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-cl2",
                command_type="route.cost_line.upsert",
                entity_id=route_a_id,
                base_version=6,
                now=now,
                payload={
                    "line_key": "cl-temp",
                    "level": "TRIP_LEVEL",
                    "source_ref_id": str(trip_id),
                    "category": "INSURANCE",
                    "unit_basis": "GROUP_FLAT",
                    "unit_amount_minor": "5000",
                    "unit_currency": "JPY",
                    "fx_snapshot_id": created_fx_id,
                },
            )
            assert r_cl2.status_code == 200
            assert r_cl2.json()["version"] == 7

            r_cl_rm = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-cl-rm",
                command_type="route.cost_line.remove",
                entity_id=route_a_id,
                base_version=7,
                now=now,
                payload={"line_key": "cl-temp"},
            )
            assert r_cl_rm.status_code == 200
            assert r_cl_rm.json()["version"] == 8
            assert len(r_cl_rm.json()["affected_entities"][0]["snapshot"]["cost_lines"]) == 1

            # 5. Create Route B (incomplete, non-anchor) & swap anchor via route.set_anchor.
            r_route_b = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-route-b",
                command_type="route.create",
                entity_id=route_b_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Route B: Quick Tokyo (Incomplete)",
                    "total_days": 4,
                    "expected_travelers": 2,
                    "main_stops": [
                        {
                            "stop_key": "stop-b-tyo",
                            "city_code": "TYO",
                            "country_code": "JP",
                            "timezone": "Asia/Tokyo",
                            "nights": 3,
                        }
                    ],
                },
            )
            assert r_route_b.status_code == 201
            assert r_route_b.json()["affected_entities"][0]["snapshot"]["is_anchor"] is False

            r_anchor = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-set-anchor",
                command_type="route.set_anchor",
                entity_id=route_b_id,
                base_version=1,
                now=now,
                payload={},
            )
            assert r_anchor.status_code == 200
            anchor_affected = r_anchor.json()["affected_entities"]
            # Multi-entity ACK contains BOTH newly promoted anchor (v2) AND demoted anchor (v9).
            assert len(anchor_affected) == 2
            affected_by_id = {e["entity_id"]: e for e in anchor_affected}
            assert affected_by_id[str(route_b_id)]["committed_version"] == 2
            assert affected_by_id[str(route_b_id)]["snapshot"]["is_anchor"] is True
            assert affected_by_id[str(route_a_id)]["committed_version"] == 9
            assert affected_by_id[str(route_a_id)]["snapshot"]["is_anchor"] is False

            # 6. Read endpoints: GET /routes & GET /routes/comparison.
            r_list = await client.get(
                f"/api/v1/trips/{trip_id}/routes",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_list.status_code == 200
            assert len(r_list.json()["items"]) == 2

            r_cmp = await client.get(
                f"/api/v1/trips/{trip_id}/routes/comparison",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_cmp.status_code == 200
            cmp_body = r_cmp.json()
            assert cmp_body["anchor_route_id"] == str(route_b_id)
            assert len(cmp_body["entries"]) == 2
            entry_a = next(e for e in cmp_body["entries"] if e["route_id"] == str(route_a_id))
            # Explicit cl-tyo-hotel (15000 JPY * 3 nights * 165.50 = 7,447,500 VND) overrides
            # stop-tyo only, while uncovered stops/overlap/transits/day-trips remain preserved:
            # 2,200,000 + 250,000 + 300,000 + 7,447,500 + 1,500,000 + 6,000,000 + 1,200,000.
            assert entry_a["group_total_minor"] == "18897500"
            assert entry_a["fx_observed_dates_utc"] == ["2026-12-07T10:00:00Z"]

            # 7. Known-route shortcut (EC-01.1) on incomplete Route B -> PLANNING + UNSET baseline.
            r_known = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-known",
                command_type="trip.start_known_route",
                entity_id=trip_id,
                base_version=1,
                now=now,
                payload={
                    "candidate_route_id": str(route_b_id),
                    "plan_id": str(plan_id),
                    "budget_id": str(budget_id),
                    "expected_versions": {"candidate_route_version": 2},
                },
            )
            assert r_known.status_code == 200
            known_body = r_known.json()
            assert known_body["server_trip"]["status"] == "PLANNING"
            assert known_body["version"] == 2
            assert [e["entity_type"] for e in known_body["affected_entities"]] == [
                "trip",
                "trip_plan",
                "trip_budget",
            ]

            r_plan_1 = await client.get(
                f"/api/v1/trips/{trip_id}/plan",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_plan_1.status_code == 200
            assert r_plan_1.json()["plan_revision"] == 1
            assert len(r_plan_1.json()["legs"]) == 1

            r_budget_1 = await client.get(
                f"/api/v1/trips/{trip_id}/budget",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_budget_1.status_code == 200
            b1 = r_budget_1.json()
            assert b1["initial_target_baseline"]["status"] == "UNSET"
            assert b1["initial_target_baseline"]["amount_minor"] is None
            assert b1["current_forecast"]["variance_vs_baseline_minor"] is None
            assert b1["actual_spending"]["variance_vs_baseline_minor"] is None

            # 8. trip.return_to_exploring -> EXPLORING + linked CandidateRoute copy.
            r_ret = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-return-1",
                command_type="trip.return_to_exploring",
                entity_id=trip_id,
                base_version=2,
                now=now,
                payload={
                    "new_route_id": str(mirror_route_id),
                    "title": "Mirrored Plan Copy",
                    "expected_versions": {"plan_revision": 1},
                },
            )
            assert r_ret.status_code == 200
            assert r_ret.json()["server_trip"]["status"] == "EXPLORING"
            assert r_ret.json()["version"] == 3
            assert [e["entity_type"] for e in r_ret.json()["affected_entities"]] == [
                "trip",
                "candidate_route",
            ]

            # 9. Idempotent re-finalize on unchanged mirrored route -> plan_revision stays 1, UNSET!
            r_refin_noop = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-refin-noop",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=3,
                now=now,
                payload={
                    "candidate_route_id": str(mirror_route_id),
                    "expected_versions": {
                        "candidate_route_version": 1,
                        "plan_revision": 1,
                        "budget_version": 1,
                    },
                },
            )
            assert r_refin_noop.status_code == 200
            assert r_refin_noop.json()["server_trip"]["status"] == "PLANNING"
            assert r_refin_noop.json()["version"] == 4
            # Plan revision unchanged & baseline stays UNSET.
            r_plan_noop = await client.get(
                f"/api/v1/trips/{trip_id}/plan",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_plan_noop.json()["plan_revision"] == 1
            r_budget_noop = await client.get(
                f"/api/v1/trips/{trip_id}/budget",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_budget_noop.json()["initial_target_baseline"]["status"] == "UNSET"

            # 10. budget.confirm_initial_baseline (UNSET -> SET, set-once!).
            r_confirm = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-confirm-baseline",
                command_type="budget.confirm_initial_baseline",
                entity_id=budget_id,
                base_version=1,
                now=now,
                payload={"target_amount_minor": "12000000"},
            )
            assert r_confirm.status_code == 200
            assert r_confirm.json()["version"] == 2
            assert (
                r_confirm.json()["affected_entities"][0]["snapshot"]["initial_target_budget_status"]
                == "SET"
            )
            assert (
                r_confirm.json()["affected_entities"][0]["snapshot"]["initial_target_budget_minor"]
                == "12000000"
            )

            # Second confirm MUST fail closed with 422 BASELINE_ALREADY_SET.
            r_confirm_dup = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-confirm-baseline-2",
                command_type="budget.confirm_initial_baseline",
                entity_id=budget_id,
                base_version=2,
                now=now,
                payload={"target_amount_minor": "99999999"},
            )
            assert r_confirm_dup.status_code == 422
            assert "BASELINE_ALREADY_SET" in r_confirm_dup.json()["blocking_reasons"]

            # 11. Return to Exploring, edit stop estimate, re-finalize -> plan_rev=2, locked!
            r_ret2 = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-return-2",
                command_type="trip.return_to_exploring",
                entity_id=trip_id,
                base_version=4,
                now=now,
                payload={"new_route_id": str(mirror_route_2_id)},
            )
            assert r_ret2.status_code == 200
            assert r_ret2.json()["version"] == 5

            mirror2_stop_key = r_ret2.json()["affected_entities"][1]["snapshot"]["main_stops"][0][
                "stop_key"
            ]
            r_edit_m2 = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-edit-m2",
                command_type="route.stop.update_details",
                entity_id=mirror_route_2_id,
                base_version=1,
                now=now,
                payload={"stop_key": mirror2_stop_key, "estimated_minor": "15000000"},
            )
            assert r_edit_m2.status_code == 200

            # Stale candidate_route_version MUST return 409 VERSION_CONFLICT with server_bundle!
            r_stale_fin = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-fin-stale",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=5,
                now=now,
                payload={
                    "candidate_route_id": str(mirror_route_2_id),
                    "expected_versions": {"candidate_route_version": 1},
                },
            )
            assert r_stale_fin.status_code == 409
            stale_json = r_stale_fin.json()
            assert stale_json["code"] == "VERSION_CONFLICT"
            assert stale_json["conflict_entity_type"] == "candidate_route"
            assert stale_json["conflict_entity_id"] == str(mirror_route_2_id)
            assert "server_bundle" in stale_json
            assert stale_json["server_bundle"]["trip"]["version"] == 5

            # Re-finalizing modified incomplete mirror without boundaries/contexts MUST fail 422!
            r_incomp = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-fin-incomp",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=5,
                now=now,
                payload={
                    "candidate_route_id": str(mirror_route_2_id),
                    "expected_versions": {"candidate_route_version": 2},
                },
            )
            assert r_incomp.status_code == 422
            assert "MISSING_START_BOUNDARY" in r_incomp.json()["blocking_reasons"]

            # Complete mirror_route_2 boundaries & day_budget_contexts via route.update_meta (v3).
            r_complete_m2 = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-complete-m2",
                command_type="route.update_meta",
                entity_id=mirror_route_2_id,
                base_version=2,
                now=now,
                payload={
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
                        [1, mirror2_stop_key],
                        [2, mirror2_stop_key],
                        [3, mirror2_stop_key],
                        [4, mirror2_stop_key],
                    ],
                },
            )
            assert r_complete_m2.status_code == 200
            assert r_complete_m2.json()["version"] == 3

            # Now re-finalize with exact versions -> plan_revision=2, baseline stays 12000000!
            r_refin_mod = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-fin-mod",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=5,
                now=now,
                payload={
                    "candidate_route_id": str(mirror_route_2_id),
                    "expected_versions": {
                        "candidate_route_version": 3,
                        "plan_revision": 1,
                        "budget_version": 2,
                    },
                },
            )
            assert r_refin_mod.status_code == 200
            fin_mod_body = r_refin_mod.json()
            assert fin_mod_body["version"] == 6
            fin_mod_by_type = {e["entity_type"]: e for e in fin_mod_body["affected_entities"]}
            assert fin_mod_by_type["trip_plan"]["committed_version"] == 2
            assert fin_mod_by_type["trip_budget"]["committed_version"] == 3
            assert (
                fin_mod_by_type["trip_budget"]["snapshot"]["initial_target_budget_minor"]
                == "12000000"
            )

            # 12. budget.estimate.upsert -> increments forecast_revision, preserves baseline!
            r_est = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-est-upsert",
                command_type="budget.estimate.upsert",
                entity_id=budget_id,
                base_version=3,
                now=now,
                payload={
                    "estimate_key": "est-extra-food",
                    "level": "TRIP_LEVEL",
                    "source_ref_id": str(trip_id),
                    "category": "FOOD",
                    "source_amount_minor": "10000",
                    "source_currency": "JPY",
                    "fx_snapshot_id": created_fx_id,
                    "reason": "FOOD_BUDGET_REFINED",
                    "notes": private_note_sentinel,
                },
            )
            assert r_est.status_code == 200
            assert r_est.json()["version"] == 4

            r_budget_final = await client.get(
                f"/api/v1/trips/{trip_id}/budget",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_budget_final.status_code == 200
            bf = r_budget_final.json()
            assert bf["initial_target_baseline"]["status"] == "SET"
            assert bf["initial_target_baseline"]["amount_minor"] == "12000000"
            # 15,000,000 (stop) + 1,655,000 (10,000 JPY * 165.50) = 16,655,000 VND.
            assert bf["current_forecast"]["total_minor"] == "16655000"
            assert bf["current_forecast"]["variance_vs_baseline_minor"] == "4655000"
            assert len(bf["current_forecast"]["revision_history"]) >= 3

            # 13. Lost-ACK replay preserves exact committed_version and stores ZERO PII!
            r_replay = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-fin-mod",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=5,
                now=now,
                payload={
                    "candidate_route_id": str(mirror_route_2_id),
                    "expected_versions": {
                        "candidate_route_version": 3,
                        "plan_revision": 1,
                        "budget_version": 2,
                    },
                },
            )
            assert r_replay.status_code == 200
            replay_body = r_replay.json()
            assert replay_body["replayed"] is True
            assert replay_body["version"] == 6
            replay_by_type = {e["entity_type"]: e for e in replay_body["affected_entities"]}
            # Even though trip_budget is now at v4, replay returns exact committed_version=3!
            assert replay_by_type["trip_budget"]["committed_version"] == 3
            assert replay_by_type["trip_plan"]["committed_version"] == 2
            # Verify zero PII sentinel in persisted idempotency records!
            for record in store.idempotency.values():
                assert private_note_sentinel not in str(record["response_payload"])

            # 14. route.delete Route A (return to exploring or delete directly? Wait: Trip is
            # PLANNING now, so route.delete is rejected while PLANNING unless we test on a new
            # EXPLORING trip or return first — let's verify PLANNING blocks route edits!).
            r_del_blocked = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-del-blocked",
                command_type="route.delete",
                entity_id=route_a_id,
                base_version=9,
                now=now,
                payload={},
            )
            assert r_del_blocked.status_code == 422

            # Return to Exploring briefly, delete Route A, and verify tombstone!
            r_ret3 = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-return-3",
                command_type="trip.return_to_exploring",
                entity_id=trip_id,
                base_version=6,
                now=now,
                payload={"new_route_id": str(uuid4())},
            )
            assert r_ret3.status_code == 200

            r_del_a = await _post_cmd(
                client,
                alpha_tok,
                op_id="op-e2e-del-a",
                command_type="route.delete",
                entity_id=route_a_id,
                base_version=9,
                now=now,
                payload={},
            )
            assert r_del_a.status_code == 200
            assert r_del_a.json()["deleted_at"] is not None

            # 15. Sync v1 compatibility & v2 silent-skip 410 guard & v2 snapshot checksum parity.
            r_v1_changes = await client.get(
                f"/api/v1/sync/changes?protocol_version=1&cursor={v1_cursor_after_trip}",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_v1_changes.status_code == 200
            assert all(ch["entity_type"] == "trip" for ch in r_v1_changes.json()["changes"])
            assert not r_v1_changes.json()["next_cursor"].startswith("v2:")

            r_v1_snap = await client.get(
                "/api/v1/sync/snapshot?protocol_version=1",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_v1_snap.status_code == 200
            v1_snap = r_v1_snap.json()
            assert v1_snap["candidate_routes"] is None
            assert v1_snap["trip_plans"] is None
            assert v1_snap["trip_budgets"] is None
            expected_v1_digest = compute_snapshot_checksum(
                snapshot_cursor=v1_snap["snapshot_cursor"],
                authorized_scopes=v1_snap["authorized_scopes"],
                items=v1_snap["items"],
                tombstones=v1_snap["tombstones"],
            )
            assert v1_snap["checksum_sha256"] == expected_v1_digest

            # Bare non-zero v1 cursor on v2 -> 410 SYNC_CURSOR_EXPIRED + entitlement_events!
            r_v2_bare = await client.get(
                f"/api/v1/sync/changes?protocol_version=2&cursor={v1_cursor_after_trip}",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_v2_bare.status_code == 410
            bare_err = r_v2_bare.json()
            assert bare_err["code"] == "SYNC_CURSOR_EXPIRED"
            assert bare_err["resync_required"] is True
            assert len(bare_err["entitlement_events"]) >= 1
            assert bare_err["min_retained_cursor"].startswith("v2:")

            # v2 snapshot returns all 4 R1.1 collections + v2 cursor + valid v2 JCS checksum!
            r_v2_snap = await client.get(
                "/api/v1/sync/snapshot?protocol_version=2",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_v2_snap.status_code == 200
            v2_snap = r_v2_snap.json()
            assert v2_snap["snapshot_cursor"].startswith("v2:")
            assert len(v2_snap["candidate_route_tombstones"]) == 1
            assert v2_snap["candidate_route_tombstones"][0]["id"] == str(route_a_id)
            assert len(v2_snap["trip_plans"]) == 1
            assert len(v2_snap["trip_budgets"]) == 1
            expected_v2_digest = compute_snapshot_checksum_v2(
                snapshot_cursor=v2_snap["snapshot_cursor"],
                authorized_scopes=v2_snap["authorized_scopes"],
                items=v2_snap["items"],
                tombstones=v2_snap["tombstones"],
                candidate_routes=v2_snap["candidate_routes"],
                candidate_route_tombstones=v2_snap["candidate_route_tombstones"],
                trip_plans=v2_snap["trip_plans"],
                trip_budgets=v2_snap["trip_budgets"],
            )
            assert v2_snap["checksum_sha256"] == expected_v2_digest

            # Incremental v2 pull from initial "0:0" delivers mixed entity types with v2: cursors.
            r_v2_all = await client.get(
                "/api/v1/sync/changes?protocol_version=2&cursor=0:0",
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_v2_all.status_code == 200
            seen_types = {ch["entity_type"] for ch in r_v2_all.json()["changes"]}
            assert {"trip", "candidate_route", "trip_plan", "trip_budget"}.issubset(seen_types)
            assert all(ch["cursor"].startswith("v2:") for ch in r_v2_all.json()["changes"])


async def test_r1_1_refinalize_hard_booking_protection_requires_explicit_decision() -> None:
    """Re-finalizing over an ACTIVE HardBooking MUST fail closed until decision is provided."""
    now = datetime(2026, 12, 7, 11, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    (
        store,
        accounts_service,
        trips_service,
        sync_service,
        exploration_service,
        itinerary_service,
        finance_service,
    ) = _build_services(clock)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_audience=("authenticated",),
            auth_jwks_url=jwks_server.jwks_url,
            auth_algorithms=(AuthAlgorithm.ES256,),
        )
        app = create_app(
            settings,
            clock=clock,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            finance_service=finance_service,
        )
        tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-hb-user",
            now=now,
            session_id="sess-hb-user",
        )
        trip_id = uuid4()
        route_1_id = uuid4()
        route_2_id = uuid4()
        plan_id = uuid4()
        budget_id = uuid4()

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
                    json={"display_name": "Booking Guard", "preferred_currency": "VND"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201

            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="hb-trip",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={"title": "Hotel Protected", "destination_summary": "Hanoi"},
                )
            ).status_code == 201

            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="hb-r1",
                    command_type="route.create",
                    entity_id=route_1_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Hanoi Plan",
                        "total_days": 4,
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
                        "main_stops": [
                            {
                                "stop_key": "stop-han",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 3,
                                "estimated_minor": "3000000",
                            }
                        ],
                        "day_budget_contexts": [
                            [1, "stop-han"],
                            [2, "stop-han"],
                            [3, "stop-han"],
                            [4, "stop-han"],
                        ],
                    },
                )
            ).status_code == 201

            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="hb-fin-1",
                    command_type="trip.finalize_route",
                    entity_id=trip_id,
                    base_version=1,
                    now=now,
                    payload={
                        "candidate_route_id": str(route_1_id),
                        "plan_id": str(plan_id),
                        "budget_id": str(budget_id),
                    },
                )
            ).status_code == 200

            # Attach an ACTIVE HardBooking to the persisted Hanoi leg.
            stored_plan = store.r1_1.plans[plan_id]
            leg_0 = stored_plan.legs[0]
            booking_ref = BookingRecord(
                booking_id="bk-han-hotel-1",
                title="Sofitel Metropole Hanoi",
                is_hard_booking=True,
                target_kind="LEG",
                target_id=leg_0.leg_key,
                scheduled_day=1,
                status="ACTIVE",
            )
            store.r1_1.plans[plan_id] = replace(
                stored_plan,
                bookings=(booking_ref,),
            )

            # Return to Exploring and create a different route (HUE instead of HAN).
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="hb-ret",
                    command_type="trip.return_to_exploring",
                    entity_id=trip_id,
                    base_version=2,
                    now=now,
                    payload={"new_route_id": str(uuid4())},
                )
            ).status_code == 200

            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="hb-r2",
                    command_type="route.create",
                    entity_id=route_2_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Switch to Hue",
                        "total_days": 4,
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
                        "main_stops": [
                            {
                                "stop_key": "stop-hue",
                                "city_code": "HUE",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 3,
                                "estimated_minor": "3500000",
                            }
                        ],
                        "day_budget_contexts": [
                            [1, "stop-hue"],
                            [2, "stop-hue"],
                            [3, "stop-hue"],
                            [4, "stop-hue"],
                        ],
                    },
                )
            ).status_code == 201

            # Re-finalize WITHOUT explicit decision MUST fail closed (422 DECISION_REQUIRED)!
            r_missing_dec = await _post_cmd(
                client,
                tok,
                op_id="hb-fin-missing-dec",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=3,
                now=now,
                payload={"candidate_route_id": str(route_2_id)},
            )
            assert r_missing_dec.status_code == 422
            assert "bk-han-hotel-1" in r_missing_dec.json()["required_decisions"]

            # Re-finalize WITH KEEP_IN_NEEDS_REVIEW preserves the HardBooking in needs_review!
            r_with_dec = await _post_cmd(
                client,
                tok,
                op_id="hb-fin-with-dec",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=3,
                now=now,
                payload={
                    "candidate_route_id": str(route_2_id),
                    "decisions": {
                        "hard_booking_actions": {"bk-han-hotel-1": "KEEP_IN_NEEDS_REVIEW"}
                    },
                },
            )
            assert r_with_dec.status_code == 200
            r_plan_after = await client.get(
                f"/api/v1/trips/{trip_id}/plan",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_plan_after.status_code == 200
            nr_ids = [entry["source_id"] for entry in r_plan_after.json()["needs_review"]]
            assert "bk-han-hotel-1" in nr_ids


async def test_r1_1_cost_lines_preserve_uncovered_estimates_and_cost_only_refinalize() -> None:
    """Regressions for B2 review P2 #1 & #2: preserve estimates, mirror costs, detect cost edits."""
    now = datetime(2026, 12, 7, 14, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    (
        _store,
        accounts_service,
        trips_service,
        sync_service,
        exploration_service,
        itinerary_service,
        finance_service,
    ) = _build_services(clock)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_audience=("authenticated",),
            auth_jwks_url=jwks_server.jwks_url,
            auth_algorithms=(AuthAlgorithm.ES256,),
        )
        app = create_app(
            settings,
            clock=clock,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            finance_service=finance_service,
        )
        tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-cost-regress",
            now=now,
            session_id="sess-cost-regress",
        )
        trip_id = uuid4()
        route_id = uuid4()
        plan_id = uuid4()
        budget_id = uuid4()
        mirror_1_id = uuid4()
        mirror_2_id = uuid4()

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
                    json={"display_name": "Cost Tester", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="cr-trip",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={"title": "Cost Preservation", "destination_summary": "Tokyo"},
                )
            ).status_code == 201

            # Complete route totaling 100 (USD cents).
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="cr-route",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Base 100",
                        "total_days": 2,
                        "start_boundary": {
                            "location_code": "SFO",
                            "country_code": "US",
                            "timezone": "America/Los_Angeles",
                        },
                        "end_boundary": {
                            "location_code": "SFO",
                            "country_code": "US",
                            "timezone": "America/Los_Angeles",
                        },
                        "main_stops": [
                            {
                                "stop_key": "s1",
                                "city_code": "TYO",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 1,
                                "estimated_minor": "100",
                            }
                        ],
                        "day_budget_contexts": [[1, "s1"], [2, "s1"]],
                    },
                )
            ).status_code == 201

            # P2 #1 repro: adding TRIP_LEVEL insurance of 50 MUST make total 150 (never 50!).
            usd_identity_fx = {
                "snapshot_key": "fx-usd-id",
                "base_currency": "USD",
                "quote_currency": "USD",
                "rate": "1",
                "source_type": "PROVIDER_REFERENCE",
                "source_ref": "identity",
                "observed_at_utc": now.isoformat(),
            }
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="cr-ins-1",
                    command_type="route.cost_line.upsert",
                    entity_id=route_id,
                    base_version=1,
                    now=now,
                    payload={
                        "line_key": "cl-ins-1",
                        "level": "TRIP_LEVEL",
                        "source_ref_id": str(trip_id),
                        "category": "INSURANCE",
                        "unit_basis": "GROUP_FLAT",
                        "unit_amount_minor": "50",
                        "unit_currency": "USD",
                        "fx_snapshot": usd_identity_fx,
                    },
                )
            ).status_code == 200

            r_cmp_1 = await client.get(
                f"/api/v1/trips/{trip_id}/routes/comparison",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_cmp_1.status_code == 200
            assert r_cmp_1.json()["entries"][0]["group_total_minor"] == "150"

            # Finalize freezes 150 as immutable baseline.
            r_fin_1 = await _post_cmd(
                client,
                tok,
                op_id="cr-fin-1",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=1,
                now=now,
                payload={
                    "candidate_route_id": str(route_id),
                    "plan_id": str(plan_id),
                    "budget_id": str(budget_id),
                },
            )
            assert r_fin_1.status_code == 200
            r_b1 = await client.get(
                f"/api/v1/trips/{trip_id}/budget",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_b1.json()["initial_target_baseline"]["amount_minor"] == "150"
            assert r_b1.json()["current_forecast"]["total_minor"] == "150"

            # P2 #2 repro: Return to Exploring MUST preserve existing cost_lines (cl-ins-1).
            r_ret_1 = await _post_cmd(
                client,
                tok,
                op_id="cr-ret-1",
                command_type="trip.return_to_exploring",
                entity_id=trip_id,
                base_version=2,
                now=now,
                payload={"new_route_id": str(mirror_1_id)},
            )
            assert r_ret_1.status_code == 200
            mirror_1_snap = r_ret_1.json()["affected_entities"][1]["snapshot"]
            assert [c["line_key"] for c in mirror_1_snap["cost_lines"]] == ["cl-ins-1"]

            # Add a second TRIP_LEVEL insurance line (+25) -> cost-only edit (structure unchanged!).
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="cr-ins-2",
                    command_type="route.cost_line.upsert",
                    entity_id=mirror_1_id,
                    base_version=1,
                    now=now,
                    payload={
                        "line_key": "cl-ins-2",
                        "level": "TRIP_LEVEL",
                        "source_ref_id": str(trip_id),
                        "category": "INSURANCE",
                        "unit_basis": "GROUP_FLAT",
                        "unit_amount_minor": "25",
                        "unit_currency": "USD",
                        "fx_snapshot": usd_identity_fx,
                    },
                )
            ).status_code == 200

            # Re-finalizing cost-only edit MUST update TripBudgetState (forecast=175, rev=2)
            # while keeping baseline immutable at 150 and plan_revision at 1!
            r_fin_2 = await _post_cmd(
                client,
                tok,
                op_id="cr-fin-2",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=3,
                now=now,
                payload={"candidate_route_id": str(mirror_1_id)},
            )
            assert r_fin_2.status_code == 200
            assert [e["entity_type"] for e in r_fin_2.json()["affected_entities"]] == [
                "trip",
                "trip_budget",
            ]
            r_b2 = await client.get(
                f"/api/v1/trips/{trip_id}/budget",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_b2.json()["initial_target_baseline"]["amount_minor"] == "150"
            assert r_b2.json()["current_forecast"]["forecast_revision"] == 2
            assert r_b2.json()["current_forecast"]["total_minor"] == "175"

            # Return a second time and re-finalize UNCHANGED -> true exact restore (no budget bump).
            r_ret_2 = await _post_cmd(
                client,
                tok,
                op_id="cr-ret-2",
                command_type="trip.return_to_exploring",
                entity_id=trip_id,
                base_version=4,
                now=now,
                payload={"new_route_id": str(mirror_2_id)},
            )
            assert r_ret_2.status_code == 200
            mirror_2_snap = r_ret_2.json()["affected_entities"][1]["snapshot"]
            assert [c["line_key"] for c in mirror_2_snap["cost_lines"]] == [
                "cl-ins-1",
                "cl-ins-2",
            ]

            r_fin_3 = await _post_cmd(
                client,
                tok,
                op_id="cr-fin-3",
                command_type="trip.finalize_route",
                entity_id=trip_id,
                base_version=5,
                now=now,
                payload={"candidate_route_id": str(mirror_2_id)},
            )
            assert r_fin_3.status_code == 200
            assert [e["entity_type"] for e in r_fin_3.json()["affected_entities"]] == ["trip"]
            r_b3 = await client.get(
                f"/api/v1/trips/{trip_id}/budget",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_b3.json()["current_forecast"]["forecast_revision"] == 2
            assert r_b3.json()["current_forecast"]["total_minor"] == "175"


async def test_r1_1_base_currency_guard_and_traveler_adoption_on_finalize() -> None:
    """Regressions for B2 review P2 #3 (base_currency guard v1/v2) & P2 #4 (AC-01.24 travelers)."""
    now = datetime(2026, 12, 7, 15, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    (
        store,
        accounts_service,
        trips_service,
        sync_service,
        exploration_service,
        itinerary_service,
        finance_service,
    ) = _build_services(clock)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_audience=("authenticated",),
            auth_jwks_url=jwks_server.jwks_url,
            auth_algorithms=(AuthAlgorithm.ES256,),
        )
        app = create_app(
            settings,
            clock=clock,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            finance_service=finance_service,
        )
        tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-ccy-trav",
            now=now,
            session_id="sess-ccy-trav",
        )
        trip_std_id = uuid4()
        route_std_id = uuid4()
        trip_known_id = uuid4()
        route_known_id = uuid4()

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
                    json={"display_name": "Currency Guard", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201

            # 1. Brand-new unpriced EXPLORING trip allows base_currency change on v1 & v2.
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-trip-1",
                    command_type="trip.create",
                    entity_id=trip_std_id,
                    now=now,
                    protocol_version=1,
                    payload={
                        "title": "Currency & Travelers",
                        "destination_summary": "Paris",
                        "expected_travelers": 2,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-ccy-ok-v1",
                    command_type="trip.update",
                    entity_id=trip_std_id,
                    base_version=1,
                    now=now,
                    protocol_version=1,
                    payload={"base_currency": "EUR"},
                )
            ).status_code == 200
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-ccy-ok-v2",
                    command_type="trip.update",
                    entity_id=trip_std_id,
                    base_version=2,
                    now=now,
                    protocol_version=2,
                    payload={"base_currency": "USD"},
                )
            ).status_code == 200

            # 2. Add priced CandidateRoute with 4 travelers (vs Trip's 2 travelers) & FX cost line.
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-route-std",
                    command_type="route.create",
                    entity_id=route_std_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_std_id),
                        "title": "Group of 4",
                        "total_days": 3,
                        "expected_travelers": 4,
                        "start_boundary": {
                            "location_code": "JFK",
                            "country_code": "US",
                            "timezone": "America/New_York",
                        },
                        "end_boundary": {
                            "location_code": "JFK",
                            "country_code": "US",
                            "timezone": "America/New_York",
                        },
                        "main_stops": [
                            {
                                "stop_key": "s-par",
                                "city_code": "PAR",
                                "country_code": "FR",
                                "timezone": "Europe/Paris",
                                "nights": 2,
                                "estimated_minor": "50000",
                            }
                        ],
                        "day_budget_contexts": [[1, "s-par"], [2, "s-par"], [3, "s-par"]],
                        "cost_lines": [
                            {
                                "line_key": "cl-ins",
                                "level": "TRIP_LEVEL",
                                "source_ref_id": str(trip_std_id),
                                "category": "INSURANCE",
                                "unit_basis": "GROUP_FLAT",
                                "unit_amount_minor": "10000",
                                "unit_currency": "USD",
                                "fx_snapshot": {
                                    "snapshot_key": "fx-usd-id-ct",
                                    "base_currency": "USD",
                                    "quote_currency": "USD",
                                    "rate": "1",
                                    "source_type": "PROVIDER_REFERENCE",
                                    "source_ref": "identity",
                                    "observed_at_utc": now.isoformat(),
                                },
                            }
                        ],
                    },
                )
            ).status_code == 201

            # P2 #3 repro: base_currency USD -> EUR MUST fail 422 on BOTH v1 AND v2!
            for proto in (1, 2):
                r_bad_ccy = await _post_cmd(
                    client,
                    tok,
                    op_id=f"ct-ccy-blocked-route-v{proto}",
                    command_type="trip.update",
                    entity_id=trip_std_id,
                    base_version=3,
                    now=now,
                    protocol_version=proto,
                    payload={"base_currency": "EUR"},
                )
                assert r_bad_ccy.status_code == 422
                assert (
                    "BASE_CURRENCY_CHANGE_BLOCKED_BY_PRICED_ROUTES"
                    in r_bad_ccy.json()["blocking_reasons"]
                )

            # P2 #4 repro (standard finalize): Trip MUST adopt route's expected_travelers=4!
            r_fin = await _post_cmd(
                client,
                tok,
                op_id="ct-fin-std",
                command_type="trip.finalize_route",
                entity_id=trip_std_id,
                base_version=3,
                now=now,
                payload={"candidate_route_id": str(route_std_id)},
            )
            assert r_fin.status_code == 200
            assert r_fin.json()["server_trip"]["expected_travelers"] == 4
            assert len([m for m in store.memberships.values() if m.trip_id == trip_std_id]) == 1
            r_plan = await client.get(
                f"/api/v1/trips/{trip_std_id}/plan",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_plan.json()["expected_travelers"] == 4

            # Return to Exploring -> retained plan/budget still blocks base_currency on v1 & v2!
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-ret-std",
                    command_type="trip.return_to_exploring",
                    entity_id=trip_std_id,
                    base_version=4,
                    now=now,
                    payload={"new_route_id": str(uuid4())},
                )
            ).status_code == 200
            for proto in (1, 2):
                r_bad_ret = await _post_cmd(
                    client,
                    tok,
                    op_id=f"ct-ccy-blocked-ret-v{proto}",
                    command_type="trip.update",
                    entity_id=trip_std_id,
                    base_version=5,
                    now=now,
                    protocol_version=proto,
                    payload={"base_currency": "EUR"},
                )
                assert r_bad_ret.status_code == 422
                assert (
                    "BASE_CURRENCY_CHANGE_BLOCKED_BY_EXISTING_BUDGET"
                    in r_bad_ret.json()["blocking_reasons"]
                )
            # Subsequent route reads continue succeeding cleanly with zero FX_QUOTE_MISMATCH!
            assert (
                await client.get(
                    f"/api/v1/trips/{trip_std_id}/routes",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 200

            # P2 #4 repro (known-route shortcut EC-01.1): Trip adopts expected_travelers=5!
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-trip-known",
                    command_type="trip.create",
                    entity_id=trip_known_id,
                    now=now,
                    payload={
                        "title": "Known Shortcut 5",
                        "destination_summary": "Seoul",
                        "expected_travelers": 2,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-route-known",
                    command_type="route.create",
                    entity_id=route_known_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_known_id),
                        "title": "Seoul 5 Travelers",
                        "total_days": 3,
                        "expected_travelers": 5,
                        "main_stops": [
                            {
                                "stop_key": "s-sel",
                                "city_code": "SEL",
                                "country_code": "KR",
                                "timezone": "Asia/Seoul",
                                "nights": 2,
                            }
                        ],
                    },
                )
            ).status_code == 201
            r_known = await _post_cmd(
                client,
                tok,
                op_id="ct-start-known",
                command_type="trip.start_known_route",
                entity_id=trip_known_id,
                base_version=1,
                now=now,
                payload={"candidate_route_id": str(route_known_id)},
            )
            assert r_known.status_code == 200
            assert r_known.json()["server_trip"]["expected_travelers"] == 5
            assert len([m for m in store.memberships.values() if m.trip_id == trip_known_id]) == 1

            # Returning an incomplete known-route trip to Exploring and adding only a TRIP_LEVEL
            # cost line MUST still enforce standard completeness (cannot bypass 422 via cost edit).
            known_mirror_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-known-ret",
                    command_type="trip.return_to_exploring",
                    entity_id=trip_known_id,
                    base_version=2,
                    now=now,
                    payload={"new_route_id": str(known_mirror_id)},
                )
            ).status_code == 200
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="ct-known-ins",
                    command_type="route.cost_line.upsert",
                    entity_id=known_mirror_id,
                    base_version=1,
                    now=now,
                    payload={
                        "line_key": "cl-known-ins",
                        "level": "TRIP_LEVEL",
                        "source_ref_id": str(trip_known_id),
                        "category": "INSURANCE",
                        "unit_basis": "GROUP_FLAT",
                        "unit_amount_minor": "500",
                        "unit_currency": "USD",
                        "fx_snapshot": {
                            "snapshot_key": "fx-usd-id-known",
                            "base_currency": "USD",
                            "quote_currency": "USD",
                            "rate": "1",
                            "source_type": "PROVIDER_REFERENCE",
                            "source_ref": "identity",
                            "observed_at_utc": now.isoformat(),
                        },
                    },
                )
            ).status_code == 200
            r_known_incomp = await _post_cmd(
                client,
                tok,
                op_id="ct-known-fin-incomp",
                command_type="trip.finalize_route",
                entity_id=trip_known_id,
                base_version=3,
                now=now,
                payload={"candidate_route_id": str(known_mirror_id)},
            )
            assert r_known_incomp.status_code == 422
            assert "MISSING_START_BOUNDARY" in r_known_incomp.json()["blocking_reasons"]


async def test_r1_1_mirror_pricing_rules_visa_metadata_and_plan_change_forecast_rev() -> None:
    """Regressions for B2 review P2s: pricing rules on mirror, visa country, & BR-01.9 revisions."""
    now = datetime(2026, 12, 7, 19, 30, 0, tzinfo=UTC)
    clock = FixedClock(now)
    (
        _store,
        accounts_service,
        trips_service,
        sync_service,
        exploration_service,
        itinerary_service,
        finance_service,
    ) = _build_services(clock)

    with _running_ec_jwks() as (jwks_server, ec_priv):
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_audience=("authenticated",),
            auth_jwks_url=jwks_server.jwks_url,
            auth_algorithms=(AuthAlgorithm.ES256,),
        )
        app = create_app(
            settings,
            clock=clock,
            accounts_service=accounts_service,
            trips_service=trips_service,
            sync_service=sync_service,
            exploration_service=exploration_service,
            itinerary_service=itinerary_service,
            finance_service=finance_service,
        )
        tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-mirror-meta",
            now=now,
            session_id="sess-mirror-meta",
        )
        usd_fx = {
            "snapshot_key": "fx-usd-id-mirror",
            "base_currency": "USD",
            "quote_currency": "USD",
            "rate": "1",
            "source_type": "PROVIDER_REFERENCE",
            "source_ref": "identity",
            "observed_at_utc": now.isoformat(),
        }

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
                    json={"display_name": "Mirror Tester", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201

            # --- Case 1 (P2 #1): Preserve pricing rules (PER_PERSON + quantity/capacity) ---
            trip_p1_id = uuid4()
            route_p1_id = uuid4()
            mirror_p1_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p1-trip",
                    command_type="trip.create",
                    entity_id=trip_p1_id,
                    now=now,
                    payload={
                        "title": "Per-Person Pricing",
                        "destination_summary": "Hanoi",
                        "expected_travelers": 2,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p1-route",
                    command_type="route.create",
                    entity_id=route_p1_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_p1_id),
                        "title": "Dynamic Pricing Route",
                        "total_days": 3,
                        "expected_travelers": 2,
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
                        "main_stops": [
                            {
                                "stop_key": "s-han",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "100",
                            }
                        ],
                        "day_budget_contexts": [[1, "s-han"], [2, "s-han"], [3, "s-han"]],
                        "cost_lines": [
                            {
                                "line_key": "cl-ins-pp",
                                "level": "TRIP_LEVEL",
                                "source_ref_id": str(trip_p1_id),
                                "category": "INSURANCE",
                                "unit_basis": "PER_PERSON",
                                "unit_amount_minor": "50",
                                "unit_currency": "USD",
                                "fx_snapshot": usd_fx,
                            },
                            {
                                "line_key": "cl-van",
                                "level": "TRIP_LEVEL",
                                "source_ref_id": str(trip_p1_id),
                                "category": "LOCAL_TRANSIT",
                                "unit_basis": "PER_VEHICLE_OR_TRIP",
                                "unit_amount_minor": "40",
                                "unit_currency": "USD",
                                "fx_snapshot": usd_fx,
                                "vehicle_capacity": 3,
                                "trips_count": 2,
                            },
                        ],
                    },
                )
            ).status_code == 201

            # 2 travelers: stop(100) + ins(50*2=100) + van(ceil(2/3)*2*40=80) = 280.
            r_cmp_p1 = await client.get(
                f"/api/v1/trips/{trip_p1_id}/routes/comparison",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_cmp_p1.status_code == 200
            assert r_cmp_p1.json()["entries"][0]["group_total_minor"] == "280"

            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p1-fin-1",
                    command_type="trip.finalize_route",
                    entity_id=trip_p1_id,
                    base_version=1,
                    now=now,
                    payload={"candidate_route_id": str(route_p1_id)},
                )
            ).status_code == 200

            r_ret_p1 = await _post_cmd(
                client,
                tok,
                op_id="mm-p1-ret-1",
                command_type="trip.return_to_exploring",
                entity_id=trip_p1_id,
                base_version=2,
                now=now,
                payload={"new_route_id": str(mirror_p1_id)},
            )
            assert r_ret_p1.status_code == 200
            mirrored_lines_p1 = {
                cl["line_key"]: cl
                for cl in r_ret_p1.json()["affected_entities"][1]["snapshot"]["cost_lines"]
            }
            assert mirrored_lines_p1["cl-ins-pp"]["unit_basis"] == "PER_PERSON"
            assert mirrored_lines_p1["cl-ins-pp"]["unit_amount_minor"] == "50"
            assert mirrored_lines_p1["cl-van"]["unit_basis"] == "PER_VEHICLE_OR_TRIP"
            assert mirrored_lines_p1["cl-van"]["unit_amount_minor"] == "40"
            assert mirrored_lines_p1["cl-van"]["vehicle_capacity"] == 3
            assert mirrored_lines_p1["cl-van"]["trips_count"] == 2

            # Change travelers 2 -> 4 on mirror: stop(100) + ins(50*4=200) + van(ceil(4/3)*2*40=160)
            # = 460 (previously stayed flat at 280!).
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p1-trav-4",
                    command_type="route.update_meta",
                    entity_id=mirror_p1_id,
                    base_version=1,
                    now=now,
                    payload={"expected_travelers": 4},
                )
            ).status_code == 200
            r_cmp_p1_after = await client.get(
                f"/api/v1/trips/{trip_p1_id}/routes/comparison",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_cmp_p1_after.status_code == 200
            mirror_p1_entry = next(
                e for e in r_cmp_p1_after.json()["entries"] if e["route_id"] == str(mirror_p1_id)
            )
            assert mirror_p1_entry["group_total_minor"] == "460"

            r_fin_p1_2 = await _post_cmd(
                client,
                tok,
                op_id="mm-p1-fin-2",
                command_type="trip.finalize_route",
                entity_id=trip_p1_id,
                base_version=3,
                now=now,
                payload={"candidate_route_id": str(mirror_p1_id)},
            )
            assert r_fin_p1_2.status_code == 200
            r_b_p1 = await client.get(
                f"/api/v1/trips/{trip_p1_id}/budget",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_b_p1.json()["initial_target_baseline"]["amount_minor"] == "280"
            assert r_b_p1.json()["current_forecast"]["total_minor"] == "460"
            assert r_b_p1.json()["current_forecast"]["forecast_revision"] == 2

            # --- Case 2 (P2 #2): Preserve explicit visa country_code & is_reentry_surcharge ---
            trip_p2_id = uuid4()
            route_p2_id = uuid4()
            mirror_p2_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p2-trip",
                    command_type="trip.create",
                    entity_id=trip_p2_id,
                    now=now,
                    payload={
                        "title": "HAN to TYO Visa",
                        "destination_summary": "Hanoi & Tokyo",
                        "expected_travelers": 2,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p2-route",
                    command_type="route.create",
                    entity_id=route_p2_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_p2_id),
                        "title": "HAN(VN)->TYO(JP)",
                        "total_days": 5,
                        "expected_travelers": 2,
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
                        "main_stops": [
                            {
                                "stop_key": "s-han",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "200",
                            },
                            {
                                "stop_key": "s-tyo",
                                "city_code": "TYO",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 2,
                                "estimated_minor": "400",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "t-han-tyo",
                                "from_stop_key": "s-han",
                                "to_stop_key": "s-tyo",
                                "status": "SPECIFIED",
                                "estimated_minor": "150",
                                "estimated_duration_minutes": 300,
                            }
                        ],
                        "day_budget_contexts": [
                            [1, "s-han"],
                            [2, "s-han"],
                            [3, "s-tyo"],
                            [4, "s-tyo"],
                            [5, "s-tyo"],
                        ],
                        "cost_lines": [
                            {
                                "line_key": "cl-visa-jp-base",
                                "level": "COUNTRY_VISA",
                                "source_ref_id": "visa-item-1",
                                "category": "VISA_DOCS",
                                "unit_basis": "PER_PERSON",
                                "unit_amount_minor": "30",
                                "unit_currency": "USD",
                                "fx_snapshot": usd_fx,
                                "country_code": "JP",
                                "is_reentry_surcharge": False,
                            },
                            {
                                "line_key": "cl-visa-jp-reentry",
                                "level": "COUNTRY_VISA",
                                "source_ref_id": "visa-item-2",
                                "category": "VISA_DOCS",
                                "unit_basis": "PER_PERSON",
                                "unit_amount_minor": "15",
                                "unit_currency": "USD",
                                "fx_snapshot": usd_fx,
                                "country_code": "JP",
                                "is_reentry_surcharge": True,
                            },
                        ],
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p2-fin",
                    command_type="trip.finalize_route",
                    entity_id=trip_p2_id,
                    base_version=1,
                    now=now,
                    payload={"candidate_route_id": str(route_p2_id)},
                )
            ).status_code == 200
            r_ret_p2 = await _post_cmd(
                client,
                tok,
                op_id="mm-p2-ret",
                command_type="trip.return_to_exploring",
                entity_id=trip_p2_id,
                base_version=2,
                now=now,
                payload={"new_route_id": str(mirror_p2_id)},
            )
            assert r_ret_p2.status_code == 200
            mirrored_visa = {
                cl["line_key"]: cl
                for cl in r_ret_p2.json()["affected_entities"][1]["snapshot"]["cost_lines"]
            }
            assert mirrored_visa["cl-visa-jp-base"]["source_ref_id"] == "visa-item-1"
            assert mirrored_visa["cl-visa-jp-base"]["country_code"] == "JP"
            assert mirrored_visa["cl-visa-jp-base"]["is_reentry_surcharge"] is False
            assert mirrored_visa["cl-visa-jp-reentry"]["source_ref_id"] == "visa-item-2"
            assert mirrored_visa["cl-visa-jp-reentry"]["country_code"] == "JP"
            assert mirrored_visa["cl-visa-jp-reentry"]["is_reentry_surcharge"] is True

            # --- Case 3 (P2 #3): BR-01.9 forecast revision on assumption change w/ flat costs ---
            trip_p3_id = uuid4()
            route_p3_id = uuid4()
            mirror_p3_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p3-trip",
                    command_type="trip.create",
                    entity_id=trip_p3_id,
                    now=now,
                    payload={
                        "title": "Flat Cost Traveler Assumption",
                        "destination_summary": "Da Nang",
                        "expected_travelers": 4,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p3-route",
                    command_type="route.create",
                    entity_id=route_p3_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_p3_id),
                        "title": "Flat Villa Route",
                        "total_days": 3,
                        "expected_travelers": 4,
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
                        "main_stops": [
                            {
                                "stop_key": "s-dad",
                                "city_code": "DAD",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "500",
                            }
                        ],
                        "day_budget_contexts": [[1, "s-dad"], [2, "s-dad"], [3, "s-dad"]],
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p3-fin-1",
                    command_type="trip.finalize_route",
                    entity_id=trip_p3_id,
                    base_version=1,
                    now=now,
                    payload={"candidate_route_id": str(route_p3_id)},
                )
            ).status_code == 200
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p3-ret",
                    command_type="trip.return_to_exploring",
                    entity_id=trip_p3_id,
                    base_version=2,
                    now=now,
                    payload={"new_route_id": str(mirror_p3_id)},
                )
            ).status_code == 200
            # Change travelers 4 -> 6 while total cost stays flat at 500!
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mm-p3-trav-6",
                    command_type="route.update_meta",
                    entity_id=mirror_p3_id,
                    base_version=1,
                    now=now,
                    payload={"expected_travelers": 6},
                )
            ).status_code == 200
            r_fin_p3_2 = await _post_cmd(
                client,
                tok,
                op_id="mm-p3-fin-2",
                command_type="trip.finalize_route",
                entity_id=trip_p3_id,
                base_version=3,
                now=now,
                payload={"candidate_route_id": str(mirror_p3_id)},
            )
            assert r_fin_p3_2.status_code == 200
            p3_ack_by_type = {e["entity_type"]: e for e in r_fin_p3_2.json()["affected_entities"]}
            assert set(p3_ack_by_type) == {"trip", "trip_plan", "trip_budget"}
            assert p3_ack_by_type["trip_plan"]["committed_version"] == 2
            assert p3_ack_by_type["trip_budget"]["committed_version"] == 2
            assert r_fin_p3_2.json()["server_trip"]["expected_travelers"] == 6

            r_b_p3 = await client.get(
                f"/api/v1/trips/{trip_p3_id}/budget",
                headers={"Authorization": f"Bearer {tok}"},
            )
            b_p3 = r_b_p3.json()
            assert b_p3["initial_target_baseline"]["status"] == "SET"
            assert b_p3["initial_target_baseline"]["amount_minor"] == "500"
            assert b_p3["initial_target_baseline"]["source_revision"] == 1
            assert b_p3["current_forecast"]["forecast_revision"] == 2
            assert b_p3["current_forecast"]["total_minor"] == "500"
            assert len(b_p3["current_forecast"]["revision_history"]) == 2
