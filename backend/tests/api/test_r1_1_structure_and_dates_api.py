"""Fast API contract tests for R1.1-B3 structural preview/apply, TIME-01 dates, and transits."""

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
from travel_partner.core.clock import Clock
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.accounts.application.service import AccountsService
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.exploration.application.service import ExplorationService
from travel_partner.modules.exploration.domain.entities import ROUTE_RULE_SET_VERSION
from travel_partner.modules.finance.application.service import FinanceService
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.domain.entities import BookingRecord, ScheduleItemRecord
from travel_partner.modules.itinerary.domain.temporal import TIME_RULE_SET_VERSION
from travel_partner.modules.sync.application.service import SyncService
from travel_partner.modules.trips.application.service import TripsService
from travel_partner.modules.trips.domain.entities import TripStatus


class _MutableClock(Clock):
    def __init__(self, initial: datetime) -> None:
        self._now = initial

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        self._now = self._now + delta
        return self._now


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
        exp=now + timedelta(hours=2),
        role=None if scope is not None else "authenticated",
        scope=scope,
    )


def _build_services(
    clock: Clock,
    *,
    preview_signer: PreviewTokenSigner | None = None,
    route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
    time_rule_set_version: str = TIME_RULE_SET_VERSION,
    existing_accounts_store: _InMemoryAccountsStore | None = None,
    existing_sync_store: _InMemorySyncStore | None = None,
) -> tuple[
    _InMemoryAccountsStore,
    _InMemorySyncStore,
    PreviewTokenSigner,
    AccountsService,
    TripsService,
    SyncService,
    ExplorationService,
    ItineraryService,
    FinanceService,
]:
    accounts_store = (
        existing_accounts_store if existing_accounts_store is not None else _InMemoryAccountsStore()
    )
    sync_store = (
        existing_sync_store
        if existing_sync_store is not None
        else _InMemorySyncStore(accounts_store)
    )
    sync_uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    signer = preview_signer if preview_signer is not None else PreviewTokenSigner.generate()
    return (
        accounts_store,
        sync_store,
        signer,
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
            preview_token_signer=signer,
            route_rule_set_version=route_rule_set_version,
            time_rule_set_version=time_rule_set_version,
        ),
        ExplorationService(
            uow_factory=sync_uow_factory,
            authorizer=authorizer,
            clock=clock,
            preview_token_signer=signer,
            route_rule_set_version=route_rule_set_version,
        ),
        ItineraryService(
            uow_factory=sync_uow_factory,
            authorizer=authorizer,
            clock=clock,
            preview_token_signer=signer,
            route_rule_set_version=route_rule_set_version,
            time_rule_set_version=time_rule_set_version,
        ),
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
        "device_id": "r1-1-b3-device",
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


async def test_candidate_route_structure_preview_apply_offline_expiry_and_upgrade() -> None:
    """Cover CandidateRoute structural preview/apply in EXPLORING with zero TripPlan."""
    now = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    (
        accounts_store,
        sync_store,
        signer,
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
            sub="sub-b3-cand-alpha",
            now=now,
            session_id="sess-b3-cand-alpha",
        )
        alpha_ro_tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-b3-cand-alpha",
            now=now,
            session_id="sess-b3-cand-alpha",
            scope="trips:read",
        )
        beta_tok = _make_token(
            ec_priv,
            issuer=jwks_server.issuer,
            sub="sub-b3-cand-beta",
            now=now,
            session_id="sess-b3-cand-beta",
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
            for tok, name in ((alpha_tok, "Alpha"), (beta_tok, "Beta")):
                assert (
                    await client.post(
                        "/api/v1/account/bootstrap",
                        json={"display_name": name, "preferred_currency": "VND"},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).status_code == 201

            # 1. Create EXPLORING trip + CandidateRoute [HAN(s1), DAD(s2), HAN(s3)] + data.
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="cand-t1",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={"title": "Vietnam Loop", "destination_summary": "Hanoi & Danang"},
                )
            ).status_code == 201
            r_create = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-r1",
                command_type="route.create",
                entity_id=route_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Option A",
                    "total_days": 7,
                    "expected_travelers": 2,
                    "main_stops": [
                        {
                            "stop_key": "s1",
                            "city_code": "HAN",
                            "country_code": "VN",
                            "timezone": "Asia/Ho_Chi_Minh",
                            "nights": 2,
                            "estimated_minor": "1000000",
                        },
                        {
                            "stop_key": "s2",
                            "city_code": "DAD",
                            "country_code": "VN",
                            "timezone": "Asia/Ho_Chi_Minh",
                            "nights": 2,
                            "estimated_minor": "1200000",
                        },
                        {
                            "stop_key": "s3",
                            "city_code": "HAN",
                            "country_code": "VN",
                            "timezone": "Asia/Ho_Chi_Minh",
                            "nights": 2,
                            "estimated_minor": "900000",
                        },
                    ],
                    "transits": [
                        {
                            "transit_key": "tr-1-2",
                            "from_stop_key": "s1",
                            "to_stop_key": "s2",
                            "status": "SPECIFIED",
                            "estimated_minor": "800000",
                            "estimated_duration_minutes": 80,
                            "options": [
                                {
                                    "option_id": "opt-vn-1",
                                    "mode": "FLIGHT",
                                    "label": "VN161 HAN-DAD",
                                    "estimated_minor": "800000",
                                    "door_to_door_buffer_minutes": 100,
                                    "segments": [
                                        {
                                            "segment_id": "seg-vn-1",
                                            "origin_code": "HAN",
                                            "destination_code": "DAD",
                                            "mode": "FLIGHT",
                                            "duration_minutes": 80,
                                        }
                                    ],
                                }
                            ],
                            "selected_option_id": "opt-vn-1",
                        },
                        {
                            "transit_key": "tr-2-3",
                            "from_stop_key": "s2",
                            "to_stop_key": "s3",
                            "status": "SPECIFIED",
                            "estimated_minor": "750000",
                            "estimated_duration_minutes": 85,
                        },
                    ],
                    "day_trips": [
                        {
                            "day_trip_key": "dt-hoi-an",
                            "base_stop_key": "s2",
                            "city_code": "HOI",
                            "country_code": "VN",
                            "estimated_minor": "300000",
                            "notes": "Lantern town",
                        }
                    ],
                },
            )
            assert r_create.status_code == 201

            # Confirm zero TripPlan exists while EXPLORING.
            assert (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 404

            # 2. Scope, isolation, duplicate JSON keys, extra_forbidden, and v1 426 checks.
            remove_s2_cmd = {"type": "CandidateRemoveStop", "stop_key": "s2"}

            # Read-only trips:read token CAN preview (200) but CANNOT apply (403).
            r_ro_prev = await client.post(
                f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                json={"command": remove_s2_cmd},
                headers={"Authorization": f"Bearer {alpha_ro_tok}"},
            )
            assert r_ro_prev.status_code == 200
            prev_s2 = r_ro_prev.json()
            assert prev_s2["base_route_revision"] == 1
            assert prev_s2["can_proceed_with_decisions"] is True
            assert sorted(prev_s2["broken_transits_with_data_ids"]) == ["tr-1-2", "tr-2-3"]
            assert prev_s2["orphaned_day_trip_ids"] == ["dt-hoi-an"]
            assert prev_s2["adjacent_merge_pairs"] == [["s1", "s3"]]
            assert prev_s2["preview_token"].startswith("tpv1.")

            # Cross-user Beta receives 404 on Alpha's preview endpoint.
            assert (
                await client.post(
                    f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                    json={"command": remove_s2_cmd},
                    headers={"Authorization": f"Bearer {beta_tok}"},
                )
            ).status_code == 404

            # StrictJsonRoute rejects duplicate JSON keys and unknown fields (422).
            r_dup = await client.post(
                f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                content='{"command":{"type":"CandidateRemoveStop","stop_key":"s2","stop_key":"s2"}}',
                headers={
                    "Authorization": f"Bearer {alpha_tok}",
                    "Content-Type": "application/json",
                },
            )
            assert r_dup.status_code == 422
            assert (
                await client.post(
                    f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                    json={"command": remove_s2_cmd, "unexpected": True},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 422

            # trips:read scope blocked on sync write command (403).
            r_ro_apply = await _post_cmd(
                client,
                alpha_ro_tok,
                op_id="cand-ro-apply",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=now,
                payload={
                    "command": remove_s2_cmd,
                    "rule_set_version": prev_s2["rule_set_version"],
                    "preview_input_hash": prev_s2["preview_input_hash"],
                    "preview_token": prev_s2["preview_token"],
                },
            )
            assert r_ro_apply.status_code == 403

            # sync_protocol_version=1 MUST fail closed with 426 UPGRADE_REQUIRED.
            r_v1 = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-v1-block",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=now,
                protocol_version=1,
                payload={
                    "command": remove_s2_cmd,
                    "rule_set_version": prev_s2["rule_set_version"],
                    "preview_input_hash": prev_s2["preview_input_hash"],
                    "preview_token": prev_s2["preview_token"],
                },
            )
            assert r_v1.status_code == 426

            # 3. Missing decisions MUST fail with 422 + required_decisions (zero mutation).
            r_missing_dec = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-missing-dec",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=now,
                payload={
                    "command": remove_s2_cmd,
                    "rule_set_version": prev_s2["rule_set_version"],
                    "preview_input_hash": prev_s2["preview_input_hash"],
                    "preview_token": prev_s2["preview_token"],
                    "decisions": {},
                },
            )
            assert r_missing_dec.status_code == 422
            assert (
                "ADJACENT_CITY_MERGE_CONFIRMATION_REQUIRED"
                in r_missing_dec.json()["blocking_reasons"]
            )
            assert sync_store.r1_1.routes[route_id].version == 1

            # 4. Tampered preview_token -> 409 REPREVIEW_REQUIRED_INVALID_TOKEN with fresh preview.
            r_tampered = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-tampered",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=now,
                payload={
                    "command": remove_s2_cmd,
                    "rule_set_version": prev_s2["rule_set_version"],
                    "preview_input_hash": prev_s2["preview_input_hash"],
                    "preview_token": prev_s2["preview_token"] + "tamper",
                },
            )
            assert r_tampered.status_code == 409
            body_tampered = r_tampered.json()
            assert body_tampered["code"] == "REPREVIEW_REQUIRED"
            assert body_tampered["blocking_reasons"] == ["REPREVIEW_REQUIRED_INVALID_TOKEN"]
            assert body_tampered["current_route_revision"] == 1
            assert body_tampered["server_bundle"]["candidate_route"]["version"] == 1
            assert body_tampered["impact_preview"]["preview_token"].startswith("tpv1.")

            # 5. Token expiry (+901s) -> 409 REPREVIEW_REQUIRED_TOKEN_EXPIRED + fresh token.
            clock.advance(timedelta(seconds=901))
            r_expired = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-expired",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=clock.now(),
                payload={
                    "command": remove_s2_cmd,
                    "rule_set_version": prev_s2["rule_set_version"],
                    "preview_input_hash": prev_s2["preview_input_hash"],
                    "preview_token": prev_s2["preview_token"],
                },
            )
            assert r_expired.status_code == 409
            body_exp = r_expired.json()
            assert body_exp["code"] == "REPREVIEW_REQUIRED"
            assert body_exp["blocking_reasons"] == ["REPREVIEW_REQUIRED_TOKEN_EXPIRED"]
            fresh_prev = body_exp["impact_preview"]

            # 6. Apply RemoveStop(s2) using the fresh signed token + explicit decisions:
            #    keep tr-1-2 in review, discard tr-2-3, reassign dt-hoi-an -> s1, confirm merge.
            r_apply_s2 = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-apply-rm-s2",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=clock.now(),
                payload={
                    "command": remove_s2_cmd,
                    "rule_set_version": fresh_prev["rule_set_version"],
                    "preview_input_hash": fresh_prev["preview_input_hash"],
                    "preview_token": fresh_prev["preview_token"],
                    "decisions": {
                        "transit_data_actions": {
                            "tr-1-2": "KEEP_IN_NEEDS_REVIEW",
                            "tr-2-3": "DISCARD_WITH_CONFIRMATION",
                        },
                        "day_trip_actions": {
                            "dt-hoi-an": {"action": "REASSIGN_STOP", "target_stop_key": "s1"}
                        },
                        "confirm_adjacent_city_merge": True,
                    },
                },
            )
            assert r_apply_s2.status_code == 200
            ack_s2 = r_apply_s2.json()
            assert ack_s2["version"] == 2
            snap_s2 = ack_s2["affected_entities"][0]["snapshot"]
            assert [s["stop_key"] for s in snap_s2["main_stops"]] == ["s1"]
            # s1 (2 nights, 1M) + s3 (2 nights, 900k) merged -> 4 nights, 1.9M!
            assert snap_s2["main_stops"][0]["nights"] == 4
            assert snap_s2["main_stops"][0]["estimated_minor"] == "1900000"
            assert len(snap_s2["displaced_transits_needs_review"]) == 1
            assert (
                snap_s2["displaced_transits_needs_review"][0]["original_transit"]["transit_id"]
                == "tr-1-2"
            )
            assert snap_s2["day_trips"][0]["base_stop_key"] == "s1"

            # 7. Lost-ACK replay AFTER preview_token expires (>901s later) STILL returns 200!
            clock.advance(timedelta(seconds=905))
            r_replay = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-apply-rm-s2",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=clock.now(),
                payload={
                    "command": remove_s2_cmd,
                    "rule_set_version": fresh_prev["rule_set_version"],
                    "preview_input_hash": fresh_prev["preview_input_hash"],
                    "preview_token": fresh_prev["preview_token"],
                    "decisions": {
                        "transit_data_actions": {
                            "tr-1-2": "KEEP_IN_NEEDS_REVIEW",
                            "tr-2-3": "DISCARD_WITH_CONFIRMATION",
                        },
                        "day_trip_actions": {
                            "dt-hoi-an": {"action": "REASSIGN_STOP", "target_stop_key": "s1"}
                        },
                        "confirm_adjacent_city_merge": True,
                    },
                },
            )
            assert r_replay.status_code == 200
            assert r_replay.json()["replayed"] is True
            assert r_replay.json()["version"] == 2

            # 8. InsertStop + Offline Solo Apply (omitting preview_token) + drift detection.
            insert_hue_cmd = {
                "type": "CandidateInsertStop",
                "insert_index": 1,
                "stop": {
                    "stop_key": "s-hue",
                    "city_code": "HUI",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                    "nights": 2,
                    "estimated_minor": "700000",
                    "spend_tier": "MID",
                    "notes": "Imperial city",
                },
            }
            r_prev_ins = await client.post(
                f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                json={"command": insert_hue_cmd},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_prev_ins.status_code == 200
            prev_ins = r_prev_ins.json()

            # Offline Solo drift: wrong preview_input_hash -> 409 REPREVIEW_REQUIRED_IMPACT_DRIFT.
            r_drift = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-offline-drift",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=2,
                now=clock.now(),
                payload={
                    "command": insert_hue_cmd,
                    "rule_set_version": prev_ins["rule_set_version"],
                    "preview_input_hash": "0" * 64,
                },
            )
            assert r_drift.status_code == 409
            assert r_drift.json()["blocking_reasons"] == ["REPREVIEW_REQUIRED_IMPACT_DRIFT"]

            # Offline Solo valid: NO preview_token, matching preview_input_hash -> 200!
            r_offline_ok = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-offline-ok",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=2,
                now=clock.now(),
                payload={
                    "command": insert_hue_cmd,
                    "rule_set_version": prev_ins["rule_set_version"],
                    "preview_input_hash": prev_ins["preview_input_hash"],
                },
            )
            assert r_offline_ok.status_code == 200
            assert r_offline_ok.json()["version"] == 3
            snap_ins = r_offline_ok.json()["affected_entities"][0]["snapshot"]
            assert [s["stop_key"] for s in snap_ins["main_stops"]] == ["s1", "s-hue"]
            assert snap_ins["main_stops"][1]["spend_tier"] == "MID"
            assert snap_ins["main_stops"][1]["notes"] == "Imperial city"

            # 9. ReorderStops + RemoveDayTrip via preview/apply.
            reorder_cmd = {
                "type": "CandidateReorderStops",
                "ordered_stop_keys": ["s-hue", "s1"],
            }
            r_prev_reord = await client.post(
                f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                json={"command": reorder_cmd},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_prev_reord.status_code == 200
            p_reord = r_prev_reord.json()
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="cand-reorder",
                    command_type="route.structure.apply",
                    entity_id=route_id,
                    base_version=3,
                    now=clock.now(),
                    payload={
                        "command": reorder_cmd,
                        "rule_set_version": p_reord["rule_set_version"],
                        "preview_input_hash": p_reord["preview_input_hash"],
                        "preview_token": p_reord["preview_token"],
                    },
                )
            ).status_code == 200

            rm_dt_cmd = {"type": "CandidateRemoveDayTrip", "day_trip_key": "dt-hoi-an"}
            r_prev_rmdt = await client.post(
                f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                json={"command": rm_dt_cmd},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_prev_rmdt.status_code == 200
            p_rmdt = r_prev_rmdt.json()
            r_rmdt = await _post_cmd(
                client,
                alpha_tok,
                op_id="cand-rmdt",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=4,
                now=clock.now(),
                payload={
                    "command": rm_dt_cmd,
                    "rule_set_version": p_rmdt["rule_set_version"],
                    "preview_input_hash": p_rmdt["preview_input_hash"],
                    "preview_token": p_rmdt["preview_token"],
                },
            )
            assert r_rmdt.status_code == 200
            assert r_rmdt.json()["affected_entities"][0]["snapshot"]["day_trips"] == []

            # 10. Simulate server rule_set_version upgrade (v1 -> v2) with existing v1 preview!
            (
                _,
                _,
                _,
                acc_v2,
                trp_v2,
                sync_v2,
                exp_v2,
                itin_v2,
                fin_v2,
            ) = _build_services(
                clock,
                preview_signer=signer,
                route_rule_set_version="route-rules/v2",
                existing_accounts_store=accounts_store,
                existing_sync_store=sync_store,
            )
            app_v2 = create_app(
                settings,
                clock=clock,
                accounts_service=acc_v2,
                trips_service=trp_v2,
                sync_service=sync_v2,
                exploration_service=exp_v2,
                itinerary_service=itin_v2,
                finance_service=fin_v2,
            )
            # Get a valid v1 preview at version 5 BEFORE switching to v2 app.
            insert_v1_cmd = {
                "type": "CandidateInsertStop",
                "insert_index": 2,
                "stop": {
                    "stop_key": "s-sgn",
                    "city_code": "SGN",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                    "nights": 1,
                    "estimated_minor": "500000",
                },
            }
            p_v1 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                    json={"command": insert_v1_cmd},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()

        async with (
            app_v2.router.lifespan_context(app_v2),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_v2),
                base_url="http://testserver",
            ) as client_v2,
        ):
            r_upgraded = await _post_cmd(
                client_v2,
                alpha_tok,
                op_id="cand-rule-upgrade",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=5,
                now=clock.now(),
                payload={
                    "command": insert_v1_cmd,
                    "rule_set_version": p_v1["rule_set_version"],
                    "preview_input_hash": p_v1["preview_input_hash"],
                    "preview_token": p_v1["preview_token"],
                },
            )
            assert r_upgraded.status_code == 409
            upg_body = r_upgraded.json()
            assert upg_body["code"] == "REPREVIEW_REQUIRED"
            assert upg_body["rule_set_version"] == "route-rules/v2"
            assert upg_body["blocking_reasons"] == ["REPREVIEW_REQUIRED_RULE_SET_UPGRADED"]
            assert upg_body["impact_preview"]["rule_set_version"] == "route-rules/v2"
            assert sync_store.r1_1.routes[route_id].version == 5


async def test_trip_plan_structure_commands_hard_bookings_active_lock_caps_and_budget() -> None:
    """Cover all TripPlan StructureCommands, HardBooking protection, ACTIVE lock, caps, & budget."""
    now = datetime(2026, 12, 7, 11, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    (
        _accounts_store,
        sync_store,
        _signer,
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
            sub="sub-b3-plan-alpha",
            now=now,
            session_id="sess-b3-plan-alpha",
        )
        trip_id = uuid4()
        route_id = uuid4()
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
                    json={"display_name": "Alpha", "preferred_currency": "VND"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 201

            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="p-trip",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={"title": "Japan Plan", "destination_summary": "Tokyo & Kyoto"},
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="p-route",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Japan Classic",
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
                        "day_budget_contexts": [
                            [1, "s-tyo"],
                            [2, "s-tyo"],
                            [3, "s-tyo"],
                            [4, "s-kyo"],
                            [5, "s-kyo"],
                            [6, "s-kyo"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s-tyo",
                                "city_code": "TYO",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 3,
                                "estimated_minor": "3000000",
                            },
                            {
                                "stop_key": "s-kyo",
                                "city_code": "KYO",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 2,
                                "estimated_minor": "2000000",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-tyo-kyo",
                                "from_stop_key": "s-tyo",
                                "to_stop_key": "s-kyo",
                                "status": "SPECIFIED",
                                "estimated_minor": "500000",
                                "estimated_duration_minutes": 140,
                            }
                        ],
                    },
                )
            ).status_code == 201

            # Finalize with complete route (freezes initial target budget = 5,500,000 VND).
            r_fin = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-fin",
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
            assert r_fin.status_code == 200, r_fin.text
            plan_snap = next(
                e["snapshot"]
                for e in r_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            leg_tyo = plan_snap["legs"][0]["leg_key"]
            leg_kyo = plan_snap["legs"][1]["leg_key"]
            assert plan_snap["plan_revision"] == 1

            # 1. DemoteTripLegToDayTrip MUST fail closed with 422 TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED.
            r_demote = await client.post(
                f"/api/v1/trips/{trip_id}/structure/preview",
                json={
                    "command": {
                        "type": "DemoteTripLegToDayTrip",
                        "leg_key": leg_kyo,
                        "target_base_leg_key": leg_tyo,
                    }
                },
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_demote.status_code == 422
            assert r_demote.json()["blocking_reasons"] == ["TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED"]

            # 2. >90 days cap MUST surface EXCEEDS_MAX_DAYS in preview and reject apply.
            oversized_cmd = {
                "type": "InsertTripLeg",
                "insert_index": 2,
                "duration_strategy": "EXTEND_TRIP",
                "added_days": 86,
                "new_leg": {
                    "leg_key": "leg-osa-giant",
                    "city_code": "OSA",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 86,
                    "estimated_minor": "1000000",
                },
            }
            r_over_prev = await client.post(
                f"/api/v1/trips/{trip_id}/structure/preview",
                json={"command": oversized_cmd},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_over_prev.status_code == 200
            over_prev = r_over_prev.json()
            assert over_prev["can_proceed_with_decisions"] is False
            assert "EXCEEDS_MAX_DAYS" in over_prev["blocking_reasons"]
            r_over_apply = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-over-days",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=1,
                now=now,
                payload={
                    "command": oversized_cmd,
                    "rule_set_version": over_prev["rule_set_version"],
                    "preview_input_hash": over_prev["preview_input_hash"],
                    "preview_token": over_prev["preview_token"],
                },
            )
            assert r_over_apply.status_code == 422
            assert "EXCEEDS_MAX_DAYS" in r_over_apply.json()["blocking_reasons"]

            # 3. InsertTripLeg (+2 days, Osaka 1.5M VND) -> updates forecast, preserves baseline.
            insert_osa_cmd = {
                "type": "InsertTripLeg",
                "insert_index": 2,
                "duration_strategy": "EXTEND_TRIP",
                "added_days": 2,
                "new_leg": {
                    "leg_key": "leg-osa",
                    "city_code": "OSA",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 2,
                    "estimated_minor": "1500000",
                },
            }
            p_ins = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": insert_osa_cmd},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()
            assert p_ins["can_proceed_with_decisions"] is True
            assert p_ins["resulting_leg_count"] == 3
            assert p_ins["resulting_total_days"] == 8
            assert p_ins["budget_forecast_revision_needed"] is True

            r_ins = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-ins-osa",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=1,
                now=now,
                payload={
                    "command": insert_osa_cmd,
                    "rule_set_version": p_ins["rule_set_version"],
                    "preview_input_hash": p_ins["preview_input_hash"],
                    "preview_token": p_ins["preview_token"],
                },
            )
            assert r_ins.status_code == 200
            ins_ack = r_ins.json()
            assert ins_ack["version"] == 2
            affected_types = {e["entity_type"] for e in ins_ack["affected_entities"]}
            assert affected_types == {"trip_plan", "trip_budget"}
            budget_after_ins = next(
                e["snapshot"]
                for e in ins_ack["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            # Baseline stays 5.5M; forecast_revision increments to 2 and total becomes 7.0M!
            assert budget_after_ins["initial_target_budget_minor"] == "5500000"
            assert budget_after_ins["forecast_revision"] == 2
            assert budget_after_ins["current_forecast_total_minor"] == "7000000"

            # 4. AddDayTrip (Nara on Kyoto) + ScheduleDayTrip + PromoteDayTripToTripLeg!
            add_dt_cmd = {
                "type": "AddDayTrip",
                "day_trip": {
                    "day_trip_key": "dt-nara",
                    "base_leg_key": leg_kyo,
                    "city_code": "NAR",
                    "country_code": "JP",
                    "place_ids": ["pl-todaiji"],
                    "estimated_minor": "250000",
                    "notes": "Deer park",
                },
            }
            p_add_dt = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": add_dt_cmd},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="p-add-dt",
                    command_type="plan.structure.apply",
                    entity_id=plan_id,
                    base_version=2,
                    now=now,
                    payload={
                        "command": add_dt_cmd,
                        "rule_set_version": p_add_dt["rule_set_version"],
                        "preview_input_hash": p_add_dt["preview_input_hash"],
                        "preview_token": p_add_dt["preview_token"],
                    },
                )
            ).status_code == 200

            sched_dt_cmd = {
                "type": "ScheduleDayTrip",
                "day_trip_key": "dt-nara",
                "scheduled_day": 5,
                "return_minute_of_day": 1080,
            }
            p_sched_dt = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": sched_dt_cmd},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="p-sched-dt",
                    command_type="plan.structure.apply",
                    entity_id=plan_id,
                    base_version=3,
                    now=now,
                    payload={
                        "command": sched_dt_cmd,
                        "rule_set_version": p_sched_dt["rule_set_version"],
                        "preview_input_hash": p_sched_dt["preview_input_hash"],
                        "preview_token": p_sched_dt["preview_token"],
                    },
                )
            ).status_code == 200

            # 5. Seed HardBooking + Pinned/Flexible/HardBooking schedule items to test
            #    FullDaySwap, RemoveTripLeg HardBooking disposition, and ACTIVE lock.
            cur_plan = sync_store.r1_1.plans[plan_id]
            sync_store.r1_1.plans[plan_id] = replace(
                cur_plan,
                bookings=(
                    BookingRecord(
                        booking_id="bk-osa-hotel",
                        title="Osaka Non-Refundable Hotel",
                        target_kind="LEG",
                        target_id="leg-osa",
                        is_hard_booking=True,
                        status="ACTIVE",
                        scheduled_day=7,
                    ),
                ),
                schedule_items=(
                    ScheduleItemRecord(
                        item_id="it-tyo-hb",
                        title="TeamLab Hard Ticket",
                        leg_id=leg_tyo,
                        day_trip_id=None,
                        day_index=1,
                        start_minute=600,
                        end_minute=720,
                        fixity="HARD_BOOKING",
                        status="SCHEDULED",
                        participants=("p1",),
                    ),
                    ScheduleItemRecord(
                        item_id="it-tyo-pinned",
                        title="Sushi Dinner",
                        leg_id=leg_tyo,
                        day_trip_id=None,
                        day_index=2,
                        start_minute=600,
                        end_minute=720,
                        fixity="PINNED",
                        status="SCHEDULED",
                        participants=("p1",),
                    ),
                    ScheduleItemRecord(
                        item_id="it-tyo-flex",
                        title="Ueno Park",
                        leg_id=leg_tyo,
                        day_trip_id=None,
                        day_index=1,
                        start_minute=840,
                        end_minute=960,
                        fixity="FLEXIBLE",
                        status="SCHEDULED",
                        participants=("p1",),
                    ),
                ),
            )

            # 5a. FullDaySwap on leg_tyo day 1 <-> day 2:
            #     HARD_BOOKING stays on day 1 -> red conflict with pinned day-2 item at 600-720!
            swap_cmd = {"type": "FullDaySwap", "leg_key": leg_tyo, "day_a": 1, "day_b": 2}
            p_swap = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": swap_cmd},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()
            assert p_swap["preserved_hard_booking_ids_on_original_slot"] == ["it-tyo-hb"]
            assert p_swap["red_conflict_item_ids"] == ["it-tyo-pinned"]

            # Without confirmations -> 422.
            r_swap_block = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-swap-block",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=4,
                now=now,
                payload={
                    "command": swap_cmd,
                    "rule_set_version": p_swap["rule_set_version"],
                    "preview_input_hash": p_swap["preview_input_hash"],
                    "preview_token": p_swap["preview_token"],
                    "decisions": {},
                },
            )
            assert r_swap_block.status_code == 422

            # With confirm_pinned_swap + confirm_apply_with_red_conflicts -> 200!
            r_swap_ok = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-swap-ok",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=4,
                now=now,
                payload={
                    "command": swap_cmd,
                    "rule_set_version": p_swap["rule_set_version"],
                    "preview_input_hash": p_swap["preview_input_hash"],
                    "preview_token": p_swap["preview_token"],
                    "decisions": {
                        "confirm_pinned_swap": True,
                        "confirm_apply_with_red_conflicts": True,
                    },
                },
            )
            assert r_swap_ok.status_code == 200
            swapped_items = {
                it["item_id"]: it
                for it in r_swap_ok.json()["affected_entities"][0]["snapshot"]["schedule_items"]
            }
            assert swapped_items["it-tyo-hb"]["day_index"] == 1
            assert swapped_items["it-tyo-pinned"]["day_index"] == 1
            assert swapped_items["it-tyo-flex"]["day_index"] == 2

            # 5b. RemoveTripLeg(leg-osa) with active HardBooking -> requires MOVE_TO_NEEDS_REVIEW.
            rm_osa_cmd = {"type": "RemoveTripLeg", "leg_key": "leg-osa"}
            p_rm_osa = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": rm_osa_cmd},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()
            assert p_rm_osa["affected_hard_booking_ids"] == ["bk-osa-hotel"]

            # Omitting HardBooking decision -> 422 + required_decisions=['bk-osa-hotel'].
            r_hb_block = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-rm-osa-block",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=5,
                now=now,
                payload={
                    "command": rm_osa_cmd,
                    "rule_set_version": p_rm_osa["rule_set_version"],
                    "preview_input_hash": p_rm_osa["preview_input_hash"],
                    "preview_token": p_rm_osa["preview_token"],
                    "decisions": {},
                },
            )
            assert r_hb_block.status_code == 422
            assert "bk-osa-hotel" in r_hb_block.json()["required_decisions"]

            # Explicit MOVE_TO_NEEDS_REVIEW -> 200, NeedsReviewEntry persisted, forecast drops back!
            r_hb_ok = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-rm-osa-ok",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=5,
                now=now,
                payload={
                    "command": rm_osa_cmd,
                    "rule_set_version": p_rm_osa["rule_set_version"],
                    "preview_input_hash": p_rm_osa["preview_input_hash"],
                    "preview_token": p_rm_osa["preview_token"],
                    "decisions": {"hard_booking_actions": {"bk-osa-hotel": "MOVE_TO_NEEDS_REVIEW"}},
                },
            )
            assert r_hb_ok.status_code == 200
            rm_snap = next(
                e["snapshot"]
                for e in r_hb_ok.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            assert any(nr["source_id"] == "bk-osa-hotel" for nr in rm_snap["needs_review"])

            # 6. Transition to ACTIVE with leg_tyo started=True -> RemoveTripLeg MUST block!
            sync_store.trips[trip_id] = replace(sync_store.trips[trip_id], status=TripStatus.ACTIVE)
            p_cur = sync_store.r1_1.plans[plan_id]
            sync_store.r1_1.plans[plan_id] = replace(
                p_cur,
                legs=tuple(replace(leg, started=(leg.leg_key == leg_tyo)) for leg in p_cur.legs),
            )
            r_active_prev = await client.post(
                f"/api/v1/trips/{trip_id}/structure/preview",
                json={"command": {"type": "RemoveTripLeg", "leg_key": leg_tyo}},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_active_prev.status_code == 200
            active_prev = r_active_prev.json()
            assert active_prev["can_proceed_with_decisions"] is False
            assert "ACTIVE_PAST_OR_STARTED_LEG_LOCKED" in active_prev["blocking_reasons"]

            r_active_apply = await _post_cmd(
                client,
                alpha_tok,
                op_id="p-active-block",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=6,
                now=now,
                payload={
                    "command": {"type": "RemoveTripLeg", "leg_key": leg_tyo},
                    "rule_set_version": active_prev["rule_set_version"],
                    "preview_input_hash": active_prev["preview_input_hash"],
                    "preview_token": active_prev["preview_token"],
                },
            )
            assert r_active_apply.status_code == 422
            assert "ACTIVE_PAST_OR_STARTED_LEG_LOCKED" in r_active_apply.json()["blocking_reasons"]


async def test_time_materialization_dst_gap_fold_and_transit_boundary_commands() -> None:
    """Cover plan.transit.select_option, plan.boundary_transit.set, and TIME-01 DST gating."""
    now = datetime(2026, 12, 7, 13, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    (
        accounts_store,
        sync_store,
        signer,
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
            sub="sub-b3-dst-alpha",
            now=now,
            session_id="sess-b3-dst-alpha",
        )
        trip_id = uuid4()
        route_id = uuid4()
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
                    json={"display_name": "Alpha", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).status_code == 201

            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="dst-t1",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={
                        "title": "US East Coast",
                        "destination_summary": "NYC & Boston",
                        "base_currency": "USD",
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="dst-r1",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "NYC-BOS",
                        "total_days": 4,
                        "expected_travelers": 2,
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
                        "day_budget_contexts": [
                            [1, "s-nyc"],
                            [2, "s-nyc"],
                            [3, "s-bos"],
                            [4, "s-bos"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s-nyc",
                                "city_code": "NYC",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 2,
                                "estimated_minor": "40000",
                            },
                            {
                                "stop_key": "s-bos",
                                "city_code": "BOS",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 1,
                                "estimated_minor": "25000",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-nyc-bos",
                                "from_stop_key": "s-nyc",
                                "to_stop_key": "s-bos",
                                "status": "SPECIFIED",
                                "estimated_minor": "12000",
                                "estimated_duration_minutes": 210,
                            }
                        ],
                    },
                )
            ).status_code == 201

            r_fin = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-fin",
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
            assert r_fin.status_code == 200, r_fin.text
            plan_snap = next(
                e["snapshot"]
                for e in r_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            leg_nyc = plan_snap["legs"][0]["leg_key"]
            tr_key = plan_snap["inter_leg_transits"][0]["transit_key"]

            # 1. plan.transit.select_option (waypoints, day 1 @ 01:30) -> updates budget!
            r_tr = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-tr-opt",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=1,
                now=now,
                payload={
                    "transit_key": tr_key,
                    "options": [
                        {
                            "option_id": "amtrak-acela",
                            "mode": "TRAIN",
                            "label": "Acela via Providence",
                            "estimated_minor": "18000",
                            "door_to_door_buffer_minutes": 45,
                            "segments": [
                                {
                                    "segment_id": "seg-acela",
                                    "origin_code": "NYC",
                                    "destination_code": "BOS",
                                    "mode": "TRAIN",
                                    "duration_minutes": 180,
                                    "waypoints": [
                                        {
                                            "waypoint_id": "wp-pvd",
                                            "city_code": "PVD",
                                            "country_code": "US",
                                            "layover_minutes": 10,
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                    "selected_option_id": "amtrak-acela",
                    "departure_day": 1,
                    "departure_minute_of_day": 90,
                },
            )
            assert r_tr.status_code == 200
            tr_ack = r_tr.json()
            assert tr_ack["version"] == 2
            tr_budget = next(
                e["snapshot"]
                for e in tr_ack["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert tr_budget["initial_target_budget_minor"] == "77000"
            assert tr_budget["forecast_revision"] == 2
            # 40000 (NYC) + 25000 (BOS) + 18000*2 (Acela PER_PERSON x 2 travelers) = 101000.
            assert tr_budget["current_forecast_total_minor"] == "101000"

            # Stale plan_revision on plan.transit.select_option -> 409 VERSION_CONFLICT.
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="dst-tr-stale",
                    command_type="plan.transit.select_option",
                    entity_id=plan_id,
                    base_version=1,
                    now=now,
                    payload={"transit_key": tr_key, "departure_day": 2},
                )
            ).status_code == 409

            # 2. plan.boundary_transit.set: update START boundary option & reject out-of-window day.
            r_bt_bad = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-bt-bad",
                command_type="plan.boundary_transit.set",
                entity_id=plan_id,
                base_version=2,
                now=now,
                payload={"boundary_kind": "START", "departure_day": 3},
            )
            assert r_bt_bad.status_code == 422
            assert "INVALID_BOUNDARY_TRANSIT_DEPARTURE_DAY" in r_bt_bad.json()["blocking_reasons"]

            r_bt_ok = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-bt-ok",
                command_type="plan.boundary_transit.set",
                entity_id=plan_id,
                base_version=2,
                now=now,
                payload={
                    "boundary_kind": "START",
                    "options": [
                        {
                            "option_id": "ua-sfo-jfk",
                            "mode": "FLIGHT",
                            "label": "UA515 SFO-JFK",
                            "estimated_minor": "35000",
                            "door_to_door_buffer_minutes": 120,
                            "segments": [
                                {
                                    "segment_id": "seg-ua-515",
                                    "origin_code": "SFO",
                                    "destination_code": "JFK",
                                    "mode": "FLIGHT",
                                    "duration_minutes": 330,
                                }
                            ],
                        }
                    ],
                    "selected_option_id": "ua-sfo-jfk",
                    "departure_day": 1,
                },
            )
            assert r_bt_ok.status_code == 200
            bt_plan_snap = next(
                e["snapshot"]
                for e in r_bt_ok.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            bt_snap = next(
                b for b in bt_plan_snap["boundary_transits"] if b["boundary_kind"] == "START"
            )
            assert bt_snap["selected_option_id"] == "ua-sfo-jfk"
            bt_budget_snap = next(
                e["snapshot"]
                for e in r_bt_ok.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            # 101000 + 35000*2 (UA515 PER_PERSON x 2 travelers) = 171000.
            assert bt_budget_snap["current_forecast_total_minor"] == "171000"

            # Changing start_boundary to LAX clears stale SFO->NYC option and drops its 70000 cost!
            r_bt_lax = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-bt-lax",
                command_type="plan.boundary_transit.set",
                entity_id=plan_id,
                base_version=3,
                now=now,
                payload={
                    "boundary_kind": "START",
                    "boundary_point": {
                        "location_code": "LAX",
                        "country_code": "US",
                        "timezone": "America/Los_Angeles",
                    },
                },
            )
            assert r_bt_lax.status_code == 200
            bt_lax_plan = next(
                e["snapshot"]
                for e in r_bt_lax.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            bt_lax = next(
                b for b in bt_lax_plan["boundary_transits"] if b["boundary_kind"] == "START"
            )
            assert bt_lax["from_location_code"] == "LAX"
            assert bt_lax["options"] == []
            assert bt_lax["selected_option_id"] is None
            bt_lax_budget = next(
                e["snapshot"]
                for e in r_bt_lax.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert bt_lax_budget["current_forecast_total_minor"] == "101000"

            # 3. Add + schedule a DayTrip on day 1 at 02:30 (150 min) to trigger spring-forward gap
            #    on 2026-03-08 America/New_York!
            add_dt = {
                "type": "AddDayTrip",
                "day_trip": {
                    "day_trip_key": "dt-bklyn",
                    "base_leg_key": leg_nyc,
                    "city_code": "BKN",
                    "country_code": "US",
                    "scheduled_day": 1,
                    "return_minute_of_day": 150,
                    "estimated_minor": "5000",
                },
            }
            p_dt = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": add_dt},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()
            assert (
                await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="dst-add-dt",
                    command_type="plan.structure.apply",
                    entity_id=plan_id,
                    base_version=4,
                    now=now,
                    payload={
                        "command": add_dt,
                        "rule_set_version": p_dt["rule_set_version"],
                        "preview_input_hash": p_dt["preview_input_hash"],
                        "preview_token": p_dt["preview_token"],
                    },
                )
            ).status_code == 200

            # 4a. DST Spring-Forward GAP (2026-03-08 02:30 America/New_York -> NONEXISTENT).
            r_gap_prev = await client.post(
                f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                json={"trip_start_date": "2026-03-08"},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_gap_prev.status_code == 200
            gap_prev = r_gap_prev.json()
            assert gap_prev["can_apply_directly"] is False
            assert gap_prev["unresolved_dst_item_ids"] == ["day_trip:dt-bklyn"]
            dt_item_prev = next(
                it for it in gap_prev["items"] if it["item_id"] == "day_trip:dt-bklyn"
            )
            assert dt_item_prev["dst_status"] == "NONEXISTENT_LOCAL_TIME"
            assert dt_item_prev["probe"]["next_valid_after_gap"]["local_time"] == "03:00:00"

            # Applying unresolved DST gap -> 422 UNRESOLVED_DST_TIME + NONEXISTENT_LOCAL_TIME.
            r_gap_block = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-gap-block",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=5,
                now=now,
                payload={
                    "trip_start_date": "2026-03-08",
                    "rule_set_version": gap_prev["rule_set_version"],
                    "preview_input_hash": gap_prev["preview_input_hash"],
                    "preview_token": gap_prev["preview_token"],
                },
            )
            assert r_gap_block.status_code == 422
            assert "UNRESOLVED_DST_TIME" in r_gap_block.json()["blocking_reasons"]
            assert "NONEXISTENT_LOCAL_TIME" in r_gap_block.json()["blocking_reasons"]
            assert r_gap_block.json()["required_decisions"] == ["day_trip:dt-bklyn"]

            # Preview & apply with NEXT_VALID -> updates return_minute_of_day to 180 (03:00)!
            gap_resolutions = {"day_trip:dt-bklyn": {"nonexistent_policy": "NEXT_VALID"}}
            r_gap_prev2 = await client.post(
                f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                json={"trip_start_date": "2026-03-08", "resolutions": gap_resolutions},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_gap_prev2.status_code == 200
            gap_prev2 = r_gap_prev2.json()
            assert gap_prev2["can_apply_directly"] is True

            r_gap_ok = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-gap-ok",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=5,
                now=now,
                payload={
                    "trip_start_date": "2026-03-08",
                    "rule_set_version": gap_prev2["rule_set_version"],
                    "preview_input_hash": gap_prev2["preview_input_hash"],
                    "preview_token": gap_prev2["preview_token"],
                    "resolutions": gap_resolutions,
                },
            )
            assert r_gap_ok.status_code == 200
            gap_ack = r_gap_ok.json()
            assert gap_ack["version"] == 6
            assert {e["entity_type"] for e in gap_ack["affected_entities"]} == {
                "trip_plan",
                "trip",
                "trip_budget",
            }
            mat_plan = next(
                e["snapshot"]
                for e in gap_ack["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            assert mat_plan["day_trips"][0]["return_minute_of_day"] == 180
            mat_trip = next(
                e["snapshot"] for e in gap_ack["affected_entities"] if e["entity_type"] == "trip"
            )
            assert mat_trip["start_at_utc"] is not None
            assert mat_trip["end_at_utc"] is not None

            # 4b. DST Fall-Back FOLD (2026-11-01 01:30 America/New_York -> AMBIGUOUS transit).
            r_fold_prev = await client.post(
                f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                json={"trip_start_date": "2026-11-01"},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_fold_prev.status_code == 200
            fold_prev = r_fold_prev.json()
            assert fold_prev["can_apply_directly"] is False
            assert fold_prev["unresolved_dst_item_ids"] == [f"transit:{tr_key}"]
            tr_prev = next(it for it in fold_prev["items"] if it["item_id"] == f"transit:{tr_key}")
            assert tr_prev["dst_status"] == "AMBIGUOUS_LOCAL_TIME"
            assert len(tr_prev["probe"]["candidates"]) == 2

            # Applying unresolved fold -> 422 AMBIGUOUS_LOCAL_TIME.
            r_fold_block = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-fold-block",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=6,
                now=now,
                payload={
                    "trip_start_date": "2026-11-01",
                    "rule_set_version": fold_prev["rule_set_version"],
                    "preview_input_hash": fold_prev["preview_input_hash"],
                    "preview_token": fold_prev["preview_token"],
                },
            )
            assert r_fold_block.status_code == 422
            assert "AMBIGUOUS_LOCAL_TIME" in r_fold_block.json()["blocking_reasons"]

            # Resolve fold with ambiguous_policy="LATER" (-05:00 -> 06:30Z) and apply!
            fold_res = {f"transit:{tr_key}": {"ambiguous_policy": "LATER"}}
            r_fold_prev2 = await client.post(
                f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                json={"trip_start_date": "2026-11-01", "resolutions": fold_res},
                headers={"Authorization": f"Bearer {alpha_tok}"},
            )
            assert r_fold_prev2.status_code == 200
            fold_prev2 = r_fold_prev2.json()
            assert fold_prev2["can_apply_directly"] is True
            tr_res_prev = next(
                it for it in fold_prev2["items"] if it["item_id"] == f"transit:{tr_key}"
            )
            assert tr_res_prev["resolved_offset_seconds"] == -18000
            assert tr_res_prev["resolved_utc_instant"] == "2026-11-01T06:30:00Z"

            r_fold_ok = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-fold-ok",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=6,
                now=now,
                payload={
                    "trip_start_date": "2026-11-01",
                    "rule_set_version": fold_prev2["rule_set_version"],
                    "preview_input_hash": fold_prev2["preview_input_hash"],
                    "preview_token": fold_prev2["preview_token"],
                    "resolutions": fold_res,
                },
            )
            assert r_fold_ok.status_code == 200
            assert r_fold_ok.json()["version"] == 7

            # 5. ACTIVE started-transit lock on plan.transit.select_option -> 422.
            sync_store.trips[trip_id] = replace(sync_store.trips[trip_id], status=TripStatus.ACTIVE)
            p_cur = sync_store.r1_1.plans[plan_id]
            sync_store.r1_1.plans[plan_id] = replace(
                p_cur,
                inter_leg_transits=tuple(
                    replace(tr, started=True) for tr in p_cur.inter_leg_transits
                ),
            )
            r_tr_locked = await _post_cmd(
                client,
                alpha_tok,
                op_id="dst-tr-locked",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=7,
                now=now,
                payload={"transit_key": tr_key, "departure_day": 2},
            )
            assert r_tr_locked.status_code == 422
            assert "ACTIVE_PAST_OR_STARTED_TRANSIT_LOCKED" in r_tr_locked.json()["blocking_reasons"]

            # 6. Verify RFC 9457 content type and time_rule_set_version upgrade -> 409!
            p_time_v1 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-07-01"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
            ).json()

        (
            _,
            _,
            _,
            acc_tv2,
            trp_tv2,
            sync_tv2,
            exp_tv2,
            itin_tv2,
            fin_tv2,
        ) = _build_services(
            clock,
            preview_signer=signer,
            time_rule_set_version="time-rules/v2",
            existing_accounts_store=accounts_store,
            existing_sync_store=sync_store,
        )
        app_tv2 = create_app(
            settings,
            clock=clock,
            accounts_service=acc_tv2,
            trips_service=trp_tv2,
            sync_service=sync_tv2,
            exploration_service=exp_tv2,
            itinerary_service=itin_tv2,
            finance_service=fin_tv2,
        )
        async with (
            app_tv2.router.lifespan_context(app_tv2),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_tv2),
                base_url="http://testserver",
            ) as client_tv2,
        ):
            r_t_upg = await _post_cmd(
                client_tv2,
                alpha_tok,
                op_id="dst-time-upgrade",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=7,
                now=clock.now(),
                payload={
                    "trip_start_date": "2026-07-01",
                    "rule_set_version": p_time_v1["rule_set_version"],
                    "preview_input_hash": p_time_v1["preview_input_hash"],
                    "preview_token": p_time_v1["preview_token"],
                },
            )
            assert r_t_upg.status_code == 409
            assert r_t_upg.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
            t_upg_body = r_t_upg.json()
            assert t_upg_body["code"] == "REPREVIEW_REQUIRED"
            assert t_upg_body["rule_set_version"] == "time-rules/v2"
            assert t_upg_body["blocking_reasons"] == ["REPREVIEW_REQUIRED_RULE_SET_UPGRADED"]
            assert t_upg_body["impact_preview"]["rule_set_version"] == "time-rules/v2"


async def test_r1_1_b3_edge_cases_promote_merge_boundary_hard_booking_and_extend() -> None:
    """Adversarial B3 edge cases: promote Day-Trip, merge budget sync, HB boundary, & extend."""
    now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    (
        _accounts_store,
        sync_store,
        _signer,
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
            sub="sub-b3-edge-alpha",
            now=now,
            session_id="sess-b3-edge-alpha",
        )
        trip_id = uuid4()
        route_id = uuid4()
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
                    json={"display_name": "Edge Alpha", "preferred_currency": "VND"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="edge-t1",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={"title": "VN Edge Loop", "destination_summary": "HAN-DAD-HAN"},
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="edge-r1",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "HAN-DAD-HAN",
                        "total_days": 8,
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
                        "day_budget_contexts": [
                            [1, "s1"],
                            [2, "s1"],
                            [3, "s1"],
                            [4, "s2"],
                            [5, "s2"],
                            [6, "s3"],
                            [7, "s3"],
                            [8, "s3"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s1",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 3,
                                "estimated_minor": "1000000",
                            },
                            {
                                "stop_key": "s2",
                                "city_code": "DAD",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "2000000",
                            },
                            {
                                "stop_key": "s3",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "1500000",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-1-2",
                                "from_stop_key": "s1",
                                "to_stop_key": "s2",
                                "status": "SPECIFIED",
                                "estimated_minor": "500000",
                                "estimated_duration_minutes": 80,
                            },
                            {
                                "transit_key": "tr-2-3",
                                "from_stop_key": "s2",
                                "to_stop_key": "s3",
                                "status": "SPECIFIED",
                                "estimated_minor": "500000",
                                "estimated_duration_minutes": 80,
                            },
                        ],
                    },
                )
            ).status_code == 201

            # Finalize: baseline = 1M + 2M + 1.5M + 0.5M + 0.5M = 5,500,000 VND.
            r_fin = await _post_cmd(
                client,
                tok,
                op_id="edge-fin",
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
            assert r_fin.status_code == 200, r_fin.text
            p_snap = next(
                e["snapshot"]
                for e in r_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            leg1, leg2, _leg3 = [leg["leg_key"] for leg in p_snap["legs"]]
            tr1, tr2 = [tr["transit_key"] for tr in p_snap["inter_leg_transits"]]
            start_bt_key = next(
                b["boundary_key"]
                for b in p_snap["boundary_transits"]
                if b["boundary_kind"] == "START"
            )

            # 1. RemoveTripLeg(leg2=DAD) merging leg1(HAN, 1M) + leg3(HAN, 1.5M) -> forecast = 2.5M!
            rm_leg2 = {"type": "RemoveTripLeg", "leg_key": leg2}
            p_rm = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": rm_leg2},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert len(p_rm["adjacent_merge_pairs"]) == 1
            r_rm = await _post_cmd(
                client,
                tok,
                op_id="edge-rm-leg2",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=1,
                now=now,
                payload={
                    "command": rm_leg2,
                    "rule_set_version": p_rm["rule_set_version"],
                    "preview_input_hash": p_rm["preview_input_hash"],
                    "preview_token": p_rm["preview_token"],
                    "decisions": {
                        "transit_data_actions": {
                            tr1: "DISCARD_WITH_CONFIRMATION",
                            tr2: "DISCARD_WITH_CONFIRMATION",
                        },
                        "confirm_adjacent_city_merge": True,
                    },
                },
            )
            assert r_rm.status_code == 200, r_rm.text
            b_after_merge = next(
                e["snapshot"]
                for e in r_rm.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert b_after_merge["initial_target_budget_minor"] == "5500000"
            # Merged HAN leg MUST retain 1M + 1.5M = 2,500,000 VND (zero dropped leg cost)!
            assert b_after_merge["current_forecast_total_minor"] == "2500000"

            # 2. AddDayTrip (Ninh Binh) on merged HAN leg, then PromoteDayTripToTripLeg!
            add_nb = {
                "type": "AddDayTrip",
                "day_trip": {
                    "day_trip_key": "dt-nb",
                    "base_leg_key": leg1,
                    "city_code": "NBI",
                    "country_code": "VN",
                    "scheduled_day": 3,
                    "return_minute_of_day": 1140,
                    "estimated_minor": "400000",
                },
            }
            p_nb = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": add_nb},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="edge-add-nb",
                    command_type="plan.structure.apply",
                    entity_id=plan_id,
                    base_version=2,
                    now=now,
                    payload={
                        "command": add_nb,
                        "rule_set_version": p_nb["rule_set_version"],
                        "preview_input_hash": p_nb["preview_input_hash"],
                        "preview_token": p_nb["preview_token"],
                    },
                )
            ).status_code == 200

            promo_cmd = {
                "type": "PromoteDayTripToTripLeg",
                "day_trip_key": "dt-nb",
                "new_leg_key": "leg-nb",
                "new_leg_timezone": "Asia/Ho_Chi_Minh",
                "nights": 1,
                "split_base_leg": True,
                "return_leg_key": "leg-han-return",
                "duration_strategy": "EXTEND_TRIP",
                "added_days": 1,
            }
            p_promo = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": promo_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_promo["can_proceed_with_decisions"] is True
            assert p_promo["resulting_leg_count"] == 3
            r_promo = await _post_cmd(
                client,
                tok,
                op_id="edge-promo-nb",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=3,
                now=now,
                payload={
                    "command": promo_cmd,
                    "rule_set_version": p_promo["rule_set_version"],
                    "preview_input_hash": p_promo["preview_input_hash"],
                    "preview_token": p_promo["preview_token"],
                },
            )
            assert r_promo.status_code == 200, r_promo.text
            promo_plan = next(
                e["snapshot"]
                for e in r_promo.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            assert [leg["leg_key"] for leg in promo_plan["legs"]] == [
                leg1,
                "leg-nb",
                "leg-han-return",
            ]
            # Splitting HAN MUST NOT double-count HAN's 2.5M onto leg-han-return!
            promo_budget = next(
                e["snapshot"]
                for e in r_promo.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert promo_budget["current_forecast_total_minor"] == "2900000"

            # 3. Materialize dates, then InsertTripLeg(+2 days) MUST extend Trip.end_at_utc!
            p_mat = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-08-01"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            r_mat = await _post_cmd(
                client,
                tok,
                op_id="edge-mat",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=4,
                now=now,
                payload={
                    "trip_start_date": "2026-08-01",
                    "rule_set_version": p_mat["rule_set_version"],
                    "preview_input_hash": p_mat["preview_input_hash"],
                    "preview_token": p_mat["preview_token"],
                },
            )
            assert r_mat.status_code == 200
            old_end_utc = next(
                e["snapshot"]["end_at_utc"]
                for e in r_mat.json()["affected_entities"]
                if e["entity_type"] == "trip"
            )

            ext_cmd = {
                "type": "InsertTripLeg",
                "insert_index": 3,
                "duration_strategy": "EXTEND_TRIP",
                "added_days": 2,
                "new_leg": {
                    "leg_key": "leg-sapa",
                    "city_code": "SAP",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                    "nights": 2,
                    "estimated_minor": "900000",
                },
            }
            p_ext = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": ext_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            r_ext = await _post_cmd(
                client,
                tok,
                op_id="edge-ext-mat",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=5,
                now=now,
                payload={
                    "command": ext_cmd,
                    "rule_set_version": p_ext["rule_set_version"],
                    "preview_input_hash": p_ext["preview_input_hash"],
                    "preview_token": p_ext["preview_token"],
                },
            )
            assert r_ext.status_code == 200
            ext_trip = next(
                e["snapshot"]
                for e in r_ext.json()["affected_entities"]
                if e["entity_type"] == "trip"
            )
            assert ext_trip["end_at_utc"] > old_end_utc

            # 4. Seed active HardBooking on START boundary -> boundary change MUST block 422!
            p_now = sync_store.r1_1.plans[plan_id]
            sync_store.r1_1.plans[plan_id] = replace(
                p_now,
                bookings=(
                    BookingRecord(
                        booking_id="bk-flight-sgn-han",
                        title="VN210 SGN-HAN Hard Flight",
                        is_hard_booking=True,
                        target_kind="BOUNDARY_TRANSIT",
                        target_id=start_bt_key,
                        scheduled_day=1,
                        status="ACTIVE",
                    ),
                ),
            )
            r_bt_hb = await _post_cmd(
                client,
                tok,
                op_id="edge-bt-hb-block",
                command_type="plan.boundary_transit.set",
                entity_id=plan_id,
                base_version=6,
                now=now,
                payload={
                    "boundary_kind": "START",
                    "boundary_point": {
                        "location_code": "SIN",
                        "country_code": "SG",
                        "timezone": "Asia/Singapore",
                    },
                },
            )
            assert r_bt_hb.status_code == 422
            assert "HARD_BOOKING_PROTECTION_REQUIRED" in r_bt_hb.json()["blocking_reasons"]
            assert r_bt_hb.json()["required_decisions"] == ["bk-flight-sgn-han"]


async def test_r1_1_b3_review_regressions_all_six_findings() -> None:
    """Regression suite covering all 5 P2 and 1 P3 findings from B3 review."""
    import base64

    now = datetime(2026, 12, 8, 9, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    (
        accounts_store,
        sync_store,
        signer,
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
            sub="sub-b3-reg-alpha",
            now=now,
            session_id="sess-b3-reg-alpha",
        )
        trip_id = uuid4()
        route_id = uuid4()
        plan_id = uuid4()
        budget_id = uuid4()

        # Second trip for HAN->HUE->HAN mixed synthetic+explicit merge test (P2 #4).
        trip_merge_id = uuid4()
        route_merge_id = uuid4()
        plan_merge_id = uuid4()
        budget_merge_id = uuid4()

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
                    json={"display_name": "Reg Alpha", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201

            # --- Setup Trip 1: 4 travelers, forecast = 10, NYC -> BOS, START SFO ---
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="reg-t1",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={
                        "title": "4-Traveler US Trip",
                        "destination_summary": "NYC & BOS",
                        "base_currency": "USD",
                        "expected_travelers": 4,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="reg-r1",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "US Group Route",
                        "total_days": 4,
                        "expected_travelers": 4,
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
                        "day_budget_contexts": [
                            [1, "s-nyc"],
                            [2, "s-nyc"],
                            [3, "s-bos"],
                            [4, "s-bos"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s-nyc",
                                "city_code": "NYC",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 2,
                                "estimated_minor": "10",
                            },
                            {
                                "stop_key": "s-bos",
                                "city_code": "BOS",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 1,
                                "estimated_minor": "0",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-nb",
                                "from_stop_key": "s-nyc",
                                "to_stop_key": "s-bos",
                                "status": "SPECIFIED",
                                "estimated_minor": "0",
                                "estimated_duration_minutes": 180,
                            }
                        ],
                    },
                )
            ).status_code == 201

            # --- P3 #6: Non-ASCII Unicode preview token with decodable 32-byte MAC -> 409! ---
            fake_mac = base64.urlsafe_b64encode(b"\xab" * 32).rstrip(b"=").decode("ascii")
            unicode_token = f"tpv1.éééé.{fake_mac}"
            ins_cmd = {
                "type": "CandidateInsertStop",
                "insert_index": 2,
                "stop": {
                    "stop_key": "s-dc",
                    "city_code": "WAS",
                    "country_code": "US",
                    "timezone": "America/New_York",
                    "nights": 0,
                    "estimated_minor": "0",
                },
            }
            p_cand = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                    json={"command": ins_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            r_uni = await _post_cmd(
                client,
                tok,
                op_id="reg-unicode-tok",
                command_type="route.structure.apply",
                entity_id=route_id,
                base_version=1,
                now=now,
                payload={
                    "command": ins_cmd,
                    "rule_set_version": p_cand["rule_set_version"],
                    "preview_input_hash": p_cand["preview_input_hash"],
                    "preview_token": unicode_token,
                },
            )
            assert r_uni.status_code == 409
            assert r_uni.json()["code"] == "REPREVIEW_REQUIRED"
            assert r_uni.json()["blocking_reasons"] == ["REPREVIEW_REQUIRED_INVALID_TOKEN"]

            # Finalize Trip 1 (baseline & initial forecast = 10).
            r_fin = await _post_cmd(
                client,
                tok,
                op_id="reg-fin",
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
            assert r_fin.status_code == 200, r_fin.text
            plan_snap = next(
                e["snapshot"]
                for e in r_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            tr_key = plan_snap["inter_leg_transits"][0]["transit_key"]

            # --- P2 #5: Selecting START flight 100/person for 4 travelers -> forecast 410! ---
            r_bt_4 = await _post_cmd(
                client,
                tok,
                op_id="reg-bt-4pax",
                command_type="plan.boundary_transit.set",
                entity_id=plan_id,
                base_version=1,
                now=now,
                payload={
                    "boundary_kind": "START",
                    "options": [
                        {
                            "option_id": "flt-start",
                            "mode": "FLIGHT",
                            "label": "SFO-JFK",
                            "estimated_minor": "100",
                            "pricing_basis": "PER_PERSON",
                            "segments": [
                                {
                                    "segment_id": "seg-1",
                                    "origin_code": "SFO",
                                    "destination_code": "NYC",
                                    "mode": "FLIGHT",
                                    "duration_minutes": 300,
                                }
                            ],
                        }
                    ],
                    "selected_option_id": "flt-start",
                    "departure_day": 1,
                },
            )
            assert r_bt_4.status_code == 200
            bt_4_budget = next(
                e["snapshot"]
                for e in r_bt_4.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert bt_4_budget["current_forecast_total_minor"] == "410"
            assert bt_4_budget["forecast_revision"] == 2

            # Clear START boundary selection -> forecast drops back to 10!
            r_bt_clear = await _post_cmd(
                client,
                tok,
                op_id="reg-bt-clear",
                command_type="plan.boundary_transit.set",
                entity_id=plan_id,
                base_version=2,
                now=now,
                payload={"boundary_kind": "START", "selected_option_id": None},
            )
            assert r_bt_clear.status_code == 200
            bt_clr_budget = next(
                e["snapshot"]
                for e in r_bt_clear.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert bt_clr_budget["current_forecast_total_minor"] == "10"

            # --- P2 #3: Transit pricing rules (PER_PERSON, participants, PER_VEHICLE cap) ---
            # 3a. PER_PERSON 100 x 4 travelers -> forecast = 410!
            r_tr_pp = await _post_cmd(
                client,
                tok,
                op_id="reg-tr-pp",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=3,
                now=now,
                payload={
                    "transit_key": tr_key,
                    "options": [
                        {
                            "option_id": "opt-pp-all",
                            "mode": "TRAIN",
                            "label": "Train all 4",
                            "estimated_minor": "100",
                            "pricing_basis": "PER_PERSON",
                            "segments": [
                                {
                                    "segment_id": "s1",
                                    "origin_code": "NYC",
                                    "destination_code": "BOS",
                                    "mode": "TRAIN",
                                    "duration_minutes": 180,
                                }
                            ],
                        },
                        {
                            "option_id": "opt-pp-2",
                            "mode": "TRAIN",
                            "label": "Train 2 pax",
                            "estimated_minor": "100",
                            "pricing_basis": "PER_PERSON",
                            "participant_ids": ["p1", "p2"],
                            "segments": [
                                {
                                    "segment_id": "s2",
                                    "origin_code": "NYC",
                                    "destination_code": "BOS",
                                    "mode": "TRAIN",
                                    "duration_minutes": 180,
                                }
                            ],
                        },
                        {
                            "option_id": "opt-veh",
                            "mode": "CAR",
                            "label": "Sedan cap 3",
                            "estimated_minor": "150",
                            "pricing_basis": "PER_VEHICLE",
                            "vehicle_capacity": 3,
                            "segments": [
                                {
                                    "segment_id": "s3",
                                    "origin_code": "NYC",
                                    "destination_code": "BOS",
                                    "mode": "CAR",
                                    "duration_minutes": 240,
                                }
                            ],
                        },
                    ],
                    "selected_option_id": "opt-pp-all",
                    "departure_day": 1,
                    "departure_minute_of_day": 90,
                },
            )
            assert r_tr_pp.status_code == 200
            b_pp = next(
                e["snapshot"]
                for e in r_tr_pp.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert b_pp["current_forecast_total_minor"] == "410"

            # 3b. Partial participation (2 of 4 travelers) -> 2 * 100 + 10 = 210!
            r_tr_2 = await _post_cmd(
                client,
                tok,
                op_id="reg-tr-2pax",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=4,
                now=now,
                payload={"transit_key": tr_key, "selected_option_id": "opt-pp-2"},
            )
            assert r_tr_2.status_code == 200
            b_2 = next(
                e["snapshot"]
                for e in r_tr_2.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert b_2["current_forecast_total_minor"] == "210"

            # 3c. PER_VEHICLE cap=3 for 4 travelers -> ceil(4/3) = 2 vehicles * 150 + 10 = 310!
            r_tr_veh = await _post_cmd(
                client,
                tok,
                op_id="reg-tr-veh",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=5,
                now=now,
                payload={"transit_key": tr_key, "selected_option_id": "opt-veh"},
            )
            assert r_tr_veh.status_code == 200
            b_veh = next(
                e["snapshot"]
                for e in r_tr_veh.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert b_veh["current_forecast_total_minor"] == "310"

            # --- P2 #1: Persist resolved temporal events (EARLIER 05:30Z vs LATER 06:30Z) ---
            res_earlier = {f"transit:{tr_key}": {"ambiguous_policy": "EARLIER"}}
            p_ear = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-11-01", "resolutions": res_earlier},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_ear["can_apply_directly"] is True
            r_mat_ear = await _post_cmd(
                client,
                tok,
                op_id="reg-mat-earlier",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=6,
                now=now,
                payload={
                    "trip_start_date": "2026-11-01",
                    "rule_set_version": p_ear["rule_set_version"],
                    "preview_input_hash": p_ear["preview_input_hash"],
                    "preview_token": p_ear["preview_token"],
                    "resolutions": res_earlier,
                },
            )
            assert r_mat_ear.status_code == 200

            # Verify GET /plan & GET /sync/snapshot expose EARLIER (05:30Z, fold=0, -14400, tzdb).
            plan_ear = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            ev_ear = next(
                ev for ev in plan_ear["materialized_events"] if ev["item_id"] == f"transit:{tr_key}"
            )
            assert ev_ear["time_basis"] == "FIXED_INSTANT"
            assert ev_ear["utc_instant"] == "2026-11-01T05:30:00Z"
            assert ev_ear["offset_at_confirmation_seconds"] == -14400
            assert ev_ear["fold"] == 0
            assert ev_ear["disambiguation"] == "EARLIER"
            assert ev_ear["tzdb_version"]

            snap_ear = (
                await client.get(
                    "/api/v1/sync/snapshot?protocol_version=2",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            snap_ev_ear = next(
                ev
                for ev in snap_ear["trip_plans"][0]["materialized_events"]
                if ev["item_id"] == f"transit:{tr_key}"
            )
            assert snap_ev_ear == ev_ear

            # Fresh preview with NO resolutions MUST NOT re-prompt; resolves directly to 05:30Z!
            p_fresh_ear = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-11-01"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_fresh_ear["can_apply_directly"] is True
            assert p_fresh_ear["unresolved_dst_item_ids"] == []
            fresh_tr_ear = next(
                it for it in p_fresh_ear["items"] if it["item_id"] == f"transit:{tr_key}"
            )
            assert fresh_tr_ear["resolved_utc_instant"] == "2026-11-01T05:30:00Z"

            # Explicit switch to LATER persists DISTINCT schedule data (06:30Z, fold=1, -18000)!
            res_later = {f"transit:{tr_key}": {"ambiguous_policy": "LATER"}}
            p_lat = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-11-01", "resolutions": res_later},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            mat_later_payload = {
                "trip_start_date": "2026-11-01",
                "rule_set_version": p_lat["rule_set_version"],
                "preview_input_hash": p_lat["preview_input_hash"],
                "preview_token": p_lat["preview_token"],
                "resolutions": res_later,
            }
            r_mat_lat = await _post_cmd(
                client,
                tok,
                op_id="reg-mat-later",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=7,
                now=now,
                payload=mat_later_payload,
            )
            assert r_mat_lat.status_code == 200
            plan_lat = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            ev_lat = next(
                ev for ev in plan_lat["materialized_events"] if ev["item_id"] == f"transit:{tr_key}"
            )
            assert ev_lat["utc_instant"] == "2026-11-01T06:30:00Z"
            assert ev_lat["offset_at_confirmation_seconds"] == -18000
            assert ev_lat["fold"] == 1
            assert ev_lat["disambiguation"] == "LATER"
            assert ev_lat != ev_ear

            # Fresh preview with NO resolutions now resolves directly to 06:30Z!
            p_fresh_lat = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-11-01"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_fresh_lat["can_apply_directly"] is True
            fresh_tr_lat = next(
                it for it in p_fresh_lat["items"] if it["item_id"] == f"transit:{tr_key}"
            )
            assert fresh_tr_lat["resolved_utc_instant"] == "2026-11-01T06:30:00Z"

            # --- P2 #4: HAN(synth 100) -> HUE(50) -> HAN(explicit 200) -> merge = 300! ---
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mrg-t",
                    command_type="trip.create",
                    entity_id=trip_merge_id,
                    now=now,
                    payload={
                        "title": "Merge Forecast Repro",
                        "destination_summary": "HAN-HUE-HAN",
                        "base_currency": "USD",
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mrg-r",
                    command_type="route.create",
                    entity_id=route_merge_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_merge_id),
                        "title": "HAN-HUE-HAN Mixed",
                        "total_days": 6,
                        "expected_travelers": 1,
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
                            [1, "s-han-1"],
                            [2, "s-han-1"],
                            [3, "s-hue"],
                            [4, "s-hue"],
                            [5, "s-han-2"],
                            [6, "s-han-2"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s-han-1",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "100",
                            },
                            {
                                "stop_key": "s-hue",
                                "city_code": "HUI",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 1,
                                "estimated_minor": "50",
                            },
                            {
                                "stop_key": "s-han-2",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "200",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-1",
                                "from_stop_key": "s-han-1",
                                "to_stop_key": "s-hue",
                                "status": "SPECIFIED",
                                "estimated_minor": "0",
                                "estimated_duration_minutes": 60,
                            },
                            {
                                "transit_key": "tr-2",
                                "from_stop_key": "s-hue",
                                "to_stop_key": "s-han-2",
                                "status": "SPECIFIED",
                                "estimated_minor": "0",
                                "estimated_duration_minutes": 60,
                            },
                        ],
                    },
                )
            ).status_code == 201
            # Add explicit lodging cost line 200 on s-han-2!
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="mrg-cl",
                    command_type="route.cost_line.upsert",
                    entity_id=route_merge_id,
                    base_version=1,
                    now=now,
                    payload={
                        "line_key": "cl-han2-lodging",
                        "level": "DESTINATION_MAIN_STOP",
                        "source_ref_id": "s-han-2",
                        "category": "LODGING",
                        "unit_basis": "GROUP_FLAT",
                        "unit_amount_minor": "200",
                        "unit_currency": "USD",
                        "fx_snapshot": {
                            "snapshot_key": "fx-usd-id",
                            "base_currency": "USD",
                            "quote_currency": "USD",
                            "rate": "1",
                            "source_type": "MANUAL_OVERRIDE",
                            "source_ref": "identity",
                            "observed_at_utc": now.isoformat(),
                        },
                    },
                )
            ).status_code == 200
            r_mrg_fin = await _post_cmd(
                client,
                tok,
                op_id="mrg-fin",
                command_type="trip.finalize_route",
                entity_id=trip_merge_id,
                base_version=1,
                now=now,
                payload={
                    "candidate_route_id": str(route_merge_id),
                    "plan_id": str(plan_merge_id),
                    "budget_id": str(budget_merge_id),
                },
            )
            assert r_mrg_fin.status_code == 200, r_mrg_fin.text
            mrg_plan = next(
                e["snapshot"]
                for e in r_mrg_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            leg_hue = mrg_plan["legs"][1]["leg_key"]
            tr_m1, tr_m2 = [t["transit_key"] for t in mrg_plan["inter_leg_transits"]]

            rm_hue_cmd = {"type": "RemoveTripLeg", "leg_key": leg_hue}
            p_rm_hue = (
                await client.post(
                    f"/api/v1/trips/{trip_merge_id}/structure/preview",
                    json={"command": rm_hue_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            rm_hue_payload = {
                "command": rm_hue_cmd,
                "rule_set_version": p_rm_hue["rule_set_version"],
                "preview_input_hash": p_rm_hue["preview_input_hash"],
                "preview_token": p_rm_hue["preview_token"],
                "decisions": {
                    "transit_data_actions": {
                        tr_m1: "DISCARD_WITH_CONFIRMATION",
                        tr_m2: "DISCARD_WITH_CONFIRMATION",
                    },
                    "confirm_adjacent_city_merge": True,
                },
            }
            r_rm_hue = await _post_cmd(
                client,
                tok,
                op_id="mrg-rm-hue",
                command_type="plan.structure.apply",
                entity_id=plan_merge_id,
                base_version=1,
                now=now,
                payload=rm_hue_payload,
            )
            assert r_rm_hue.status_code == 200, r_rm_hue.text
            mrg_budget = next(
                e["snapshot"]
                for e in r_rm_hue.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            # MUST be 100 (synthetic) + 200 (explicit) = 300, NEVER double-counted 500!
            assert mrg_budget["current_forecast_total_minor"] == "300"

            # Symmetric merge check: HAN(explicit 100) -> HUE(50) -> HAN(synthetic 200) -> 300
            # across BOTH CandidateRoute and TripPlan structural merges!
            trip_sym_id = uuid4()
            route_sym_id = uuid4()
            route_sym_plan_id = uuid4()
            plan_sym_id = uuid4()
            budget_sym_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="sym-trip",
                    command_type="trip.create",
                    entity_id=trip_sym_id,
                    now=now,
                    payload={
                        "title": "Symmetric Merge Test",
                        "destination_summary": "Vietnam",
                        "expected_travelers": 1,
                    },
                )
            ).status_code == 201
            sym_route_payload = {
                "trip_id": str(trip_sym_id),
                "title": "HAN explicit - HUE - HAN synth",
                "total_days": 6,
                "expected_travelers": 1,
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
                    [1, "s-han-1"],
                    [2, "s-han-1"],
                    [3, "s-hue"],
                    [4, "s-hue"],
                    [5, "s-han-2"],
                    [6, "s-han-2"],
                ],
                "main_stops": [
                    {
                        "stop_key": "s-han-1",
                        "city_code": "HAN",
                        "country_code": "VN",
                        "timezone": "Asia/Ho_Chi_Minh",
                        "nights": 2,
                        "estimated_minor": "100",
                    },
                    {
                        "stop_key": "s-hue",
                        "city_code": "HUI",
                        "country_code": "VN",
                        "timezone": "Asia/Ho_Chi_Minh",
                        "nights": 1,
                        "estimated_minor": "50",
                    },
                    {
                        "stop_key": "s-han-2",
                        "city_code": "HAN",
                        "country_code": "VN",
                        "timezone": "Asia/Ho_Chi_Minh",
                        "nights": 2,
                        "estimated_minor": "200",
                    },
                ],
                "transits": [
                    {
                        "transit_key": "tr-1",
                        "from_stop_key": "s-han-1",
                        "to_stop_key": "s-hue",
                        "status": "SPECIFIED",
                        "estimated_minor": "0",
                        "estimated_duration_minutes": 60,
                    },
                    {
                        "transit_key": "tr-2",
                        "from_stop_key": "s-hue",
                        "to_stop_key": "s-han-2",
                        "status": "SPECIFIED",
                        "estimated_minor": "0",
                        "estimated_duration_minutes": 60,
                    },
                ],
                "cost_lines": [
                    {
                        "line_key": "cl-han1-lodging",
                        "level": "DESTINATION_MAIN_STOP",
                        "source_ref_id": "s-han-1",
                        "category": "LODGING",
                        "unit_basis": "GROUP_FLAT",
                        "unit_amount_minor": "100",
                        "unit_currency": "USD",
                        "fx_snapshot": {
                            "snapshot_key": "fx-usd-id-sym",
                            "base_currency": "USD",
                            "quote_currency": "USD",
                            "rate": "1",
                            "source_type": "MANUAL_OVERRIDE",
                            "source_ref": "identity",
                            "observed_at_utc": now.isoformat(),
                        },
                    }
                ],
            }
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="sym-route-1",
                    command_type="route.create",
                    entity_id=route_sym_id,
                    now=now,
                    payload=sym_route_payload,
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="sym-route-2",
                    command_type="route.create",
                    entity_id=route_sym_plan_id,
                    now=now,
                    payload=dict(sym_route_payload, title="Copy for TripPlan merge"),
                )
            ).status_code == 201

            # 4a. CandidateRoute structural remove HUE -> HAN(explicit 100) + HAN(synth 200) = 300!
            cand_rm_hue_cmd = {"type": "CandidateRemoveStop", "stop_key": "s-hue"}
            p_cand_rm = (
                await client.post(
                    f"/api/v1/trips/{trip_sym_id}/routes/{route_sym_id}/structure/preview",
                    json={"command": cand_rm_hue_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            r_cand_rm = await _post_cmd(
                client,
                tok,
                op_id="sym-cand-rm-hue",
                command_type="route.structure.apply",
                entity_id=route_sym_id,
                base_version=1,
                now=now,
                payload={
                    "command": cand_rm_hue_cmd,
                    "rule_set_version": p_cand_rm["rule_set_version"],
                    "preview_input_hash": p_cand_rm["preview_input_hash"],
                    "preview_token": p_cand_rm["preview_token"],
                    "decisions": {
                        "transit_data_actions": {
                            "tr-1": "DISCARD_WITH_CONFIRMATION",
                            "tr-2": "DISCARD_WITH_CONFIRMATION",
                        },
                        "confirm_adjacent_city_merge": True,
                    },
                },
            )
            assert r_cand_rm.status_code == 200, r_cand_rm.text
            r_sym_routes = await client.get(
                f"/api/v1/trips/{trip_sym_id}/routes",
                headers={"Authorization": f"Bearer {tok}"},
            )
            merged_route_dto = next(
                r for r in r_sym_routes.json()["items"] if r["id"] == str(route_sym_id)
            )
            assert merged_route_dto["cost_rollup"]["group_total_minor"] == "300"

            # 4b. TripPlan structural remove HUE -> HAN(explicit 100) + HAN(synth 200) = 300!
            r_sym_fin = await _post_cmd(
                client,
                tok,
                op_id="sym-fin",
                command_type="trip.finalize_route",
                entity_id=trip_sym_id,
                base_version=1,
                now=now,
                payload={
                    "candidate_route_id": str(route_sym_plan_id),
                    "plan_id": str(plan_sym_id),
                    "budget_id": str(budget_sym_id),
                },
            )
            assert r_sym_fin.status_code == 200, r_sym_fin.text
            sym_plan_dto = next(
                e["snapshot"]
                for e in r_sym_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            sym_hue_leg = sym_plan_dto["legs"][1]["leg_key"]
            sym_tr1, sym_tr2 = [t["transit_key"] for t in sym_plan_dto["inter_leg_transits"]]
            sym_rm_cmd = {"type": "RemoveTripLeg", "leg_key": sym_hue_leg}
            p_sym_rm = (
                await client.post(
                    f"/api/v1/trips/{trip_sym_id}/structure/preview",
                    json={"command": sym_rm_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            r_sym_rm = await _post_cmd(
                client,
                tok,
                op_id="sym-plan-rm-hue",
                command_type="plan.structure.apply",
                entity_id=plan_sym_id,
                base_version=1,
                now=now,
                payload={
                    "command": sym_rm_cmd,
                    "rule_set_version": p_sym_rm["rule_set_version"],
                    "preview_input_hash": p_sym_rm["preview_input_hash"],
                    "preview_token": p_sym_rm["preview_token"],
                    "decisions": {
                        "transit_data_actions": {
                            sym_tr1: "DISCARD_WITH_CONFIRMATION",
                            sym_tr2: "DISCARD_WITH_CONFIRMATION",
                        },
                        "confirm_adjacent_city_merge": True,
                    },
                },
            )
            assert r_sym_rm.status_code == 200, r_sym_rm.text
            sym_budget = next(
                e["snapshot"]
                for e in r_sym_rm.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert sym_budget["current_forecast_total_minor"] == "300"

        # --- P2 #2: Server upgrades route-rules/v1->v2 and time-rules/v1->v2! ---
        (
            _,
            _,
            _,
            acc_v2,
            trp_v2,
            sync_v2,
            exp_v2,
            itin_v2,
            fin_v2,
        ) = _build_services(
            clock,
            preview_signer=signer,
            route_rule_set_version="route-rules/v2",
            time_rule_set_version="time-rules/v2",
            existing_accounts_store=accounts_store,
            existing_sync_store=sync_store,
        )
        app_v2 = create_app(
            settings,
            clock=clock,
            accounts_service=acc_v2,
            trips_service=trp_v2,
            sync_service=sync_v2,
            exploration_service=exp_v2,
            itinerary_service=itin_v2,
            finance_service=fin_v2,
        )
        async with (
            app_v2.router.lifespan_context(app_v2),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_v2),
                base_url="http://testserver",
            ) as client_v2,
        ):
            # 2a. Already-committed plan.structure.apply under route-rules/v1 replays 200!
            r_rep_struct = await _post_cmd(
                client_v2,
                tok,
                op_id="mrg-rm-hue",
                command_type="plan.structure.apply",
                entity_id=plan_merge_id,
                base_version=1,
                now=now,
                payload=rm_hue_payload,
            )
            assert r_rep_struct.status_code == 200, r_rep_struct.text
            assert r_rep_struct.json()["replayed"] is True
            assert r_rep_struct.json()["version"] == 2

            # 2b. Already-committed plan.dates.materialize under time-rules/v1 replays 200!
            r_rep_mat = await _post_cmd(
                client_v2,
                tok,
                op_id="reg-mat-later",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=7,
                now=now,
                payload=mat_later_payload,
            )
            assert r_rep_mat.status_code == 200, r_rep_mat.text
            assert r_rep_mat.json()["replayed"] is True

            # 2c. Brand-new uncommitted stale v1 intent STILL gets 409 REPREVIEW_REQUIRED!
            r_stale_new = await _post_cmd(
                client_v2,
                tok,
                op_id="reg-uncommitted-v1",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=8,
                now=now,
                payload=mat_later_payload,
            )
            assert r_stale_new.status_code == 409
            assert r_stale_new.json()["code"] == "REPREVIEW_REQUIRED"
            assert r_stale_new.json()["blocking_reasons"] == [
                "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
            ]

            # 2d. Tampering with committed op_id's rule_set_version STILL gets IDEMPOTENCY_MISMATCH!
            tampered_payload = dict(rm_hue_payload, rule_set_version="route-rules/v2")
            r_tamper = await _post_cmd(
                client_v2,
                tok,
                op_id="mrg-rm-hue",
                command_type="plan.structure.apply",
                entity_id=plan_merge_id,
                base_version=1,
                now=now,
                payload=tampered_payload,
            )
            assert r_tamper.status_code == 409
            assert r_tamper.json()["code"] == "IDEMPOTENCY_MISMATCH"


async def test_r1_1_b3_second_review_regressions_fixed_hb_duration_and_manual_transit() -> None:
    """Regression suite for the 3 P2 findings from second B3 review (3855460)."""
    now = datetime(2026, 12, 8, 9, 15, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    (
        _,
        sync_store,
        _,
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
            sub="sub-b3-reg2-alpha",
            now=now,
            session_id="sess-b3-reg2-alpha",
        )
        trip_id = uuid4()
        route_id = uuid4()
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
                    json={"display_name": "Reg2 Alpha", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="reg2-t1",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={
                        "title": "4-Traveler NYC BOS",
                        "destination_summary": "NYC & BOS",
                        "base_currency": "USD",
                        "expected_travelers": 4,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="reg2-r1",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "NYC to BOS",
                        "total_days": 4,
                        "expected_travelers": 4,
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
                        "day_budget_contexts": [
                            [1, "s-nyc"],
                            [2, "s-nyc"],
                            [3, "s-bos"],
                            [4, "s-bos"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s-nyc",
                                "city_code": "NYC",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 2,
                                "estimated_minor": "10",
                            },
                            {
                                "stop_key": "s-bos",
                                "city_code": "BOS",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 1,
                                "estimated_minor": "0",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-nb",
                                "from_stop_key": "s-nyc",
                                "to_stop_key": "s-bos",
                                "status": "SPECIFIED",
                                "estimated_minor": "0",
                                "estimated_duration_minutes": 60,
                            }
                        ],
                    },
                )
            ).status_code == 201
            r_fin = await _post_cmd(
                client,
                tok,
                op_id="reg2-fin",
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
            assert r_fin.status_code == 200, r_fin.text
            plan_snap = next(
                e["snapshot"]
                for e in r_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            leg_nyc = plan_snap["legs"][0]["leg_key"]
            tr_key = plan_snap["inter_leg_transits"][0]["transit_key"]

            # Seed one HardBooking (10:00-11:00 Day 1) and one Flexible item (10:00-11:00 Day 1).
            stored_plan = sync_store.r1_1.plans[plan_id]
            sync_store.r1_1.plans[plan_id] = replace(
                stored_plan,
                schedule_items=(
                    ScheduleItemRecord(
                        item_id="hb-flight",
                        title="Confirmed Flight",
                        leg_id=leg_nyc,
                        day_trip_id=None,
                        day_index=1,
                        start_minute=600,
                        end_minute=660,
                        fixity="HARD_BOOKING",
                        status="SCHEDULED",
                        participants=("p1",),
                    ),
                    ScheduleItemRecord(
                        item_id="flex-museum",
                        title="Museum Visit",
                        leg_id=leg_nyc,
                        day_trip_id=None,
                        day_index=1,
                        start_minute=600,
                        end_minute=660,
                        fixity="FLEXIBLE",
                        status="SCHEDULED",
                        participants=("p1",),
                    ),
                ),
            )

            # --- P2 #1: Preserve already-fixed HardBooking instants on re-materialization ---
            # 1a. Initial materialization on 2026-10-10 fixes hb-flight at 2026-10-10T14:00:00Z!
            p_oct10 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-10"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_oct10["can_apply_directly"] is True
            r_mat10 = await _post_cmd(
                client,
                tok,
                op_id="reg2-mat-oct10",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=1,
                now=now,
                payload={
                    "trip_start_date": "2026-10-10",
                    "rule_set_version": p_oct10["rule_set_version"],
                    "preview_input_hash": p_oct10["preview_input_hash"],
                    "preview_token": p_oct10["preview_token"],
                },
            )
            assert r_mat10.status_code == 200, r_mat10.text
            plan_after_10 = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            hb_ev_10 = next(
                ev for ev in plan_after_10["materialized_events"] if ev["item_id"] == "hb-flight"
            )
            assert hb_ev_10["utc_instant"] == "2026-10-10T14:00:00Z"
            assert hb_ev_10["local_date"] == "2026-10-10"
            assert hb_ev_10["is_hard_booking"] is True

            # 1b. Shifting trip_start_date to 2026-10-11 MUST report hb-flight conflict!
            p_oct11 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-11"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_oct11["can_apply_directly"] is False
            assert p_oct11["hard_booking_conflict_ids"] == ["hb-flight"]
            assert all(it["item_id"] != "hb-flight" for it in p_oct11["items"])

            # 1c. Apply without confirm_hard_booking_needs_review=True MUST fail 422!
            r_mat11_blocked = await _post_cmd(
                client,
                tok,
                op_id="reg2-mat-oct11-blocked",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=2,
                now=now,
                payload={
                    "trip_start_date": "2026-10-11",
                    "rule_set_version": p_oct11["rule_set_version"],
                    "preview_input_hash": p_oct11["preview_input_hash"],
                    "preview_token": p_oct11["preview_token"],
                },
            )
            assert r_mat11_blocked.status_code == 422
            assert (
                "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"
                in (r_mat11_blocked.json()["blocking_reasons"])
            )
            assert r_mat11_blocked.json()["required_decisions"] == ["hb-flight"]

            # 1d. Apply WITH confirm_hard_booking_needs_review=True preserves 2026-10-10T14:00:00Z,
            #     records OPEN NeedsReview, and shifts flexible item to 2026-10-11T14:00:00Z!
            r_mat11_ok = await _post_cmd(
                client,
                tok,
                op_id="reg2-mat-oct11-ok",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=2,
                now=now,
                payload={
                    "trip_start_date": "2026-10-11",
                    "rule_set_version": p_oct11["rule_set_version"],
                    "preview_input_hash": p_oct11["preview_input_hash"],
                    "preview_token": p_oct11["preview_token"],
                    "confirm_hard_booking_needs_review": True,
                },
            )
            assert r_mat11_ok.status_code == 200, r_mat11_ok.text
            plan_after_11 = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            ev_by_id_11 = {ev["item_id"]: ev for ev in plan_after_11["materialized_events"]}
            assert ev_by_id_11["hb-flight"]["utc_instant"] == "2026-10-10T14:00:00Z"
            assert ev_by_id_11["hb-flight"]["local_date"] == "2026-10-10"
            assert ev_by_id_11["hb-flight"]["day_index"] is None
            hb_sched_11 = next(
                s for s in plan_after_11["schedule_items"] if s["item_id"] == "hb-flight"
            )
            assert hb_sched_11["status"] == "UNSCHEDULED"
            assert hb_sched_11["day_index"] is None
            assert ev_by_id_11["flex-museum"]["utc_instant"] == "2026-10-11T14:00:00Z"
            assert ev_by_id_11["flex-museum"]["local_date"] == "2026-10-11"
            assert any(
                nr["source_kind"] == "HARD_BOOKING"
                and nr["source_id"] == "hb-flight"
                and nr["reason"] == "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"
                and nr["resolution_status"] == "OPEN"
                for nr in plan_after_11["needs_review"]
            )

            # 1e. Shifting start earlier to 2026-10-09 keeps hb-flight at 2026-10-10T14:00Z
            #     on Day 2 (within NYC leg 1..2) and resolves the NeedsReview entry!
            p_oct09 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-09"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_oct09["can_apply_directly"] is True
            assert p_oct09["hard_booking_conflict_ids"] == []
            r_mat09 = await _post_cmd(
                client,
                tok,
                op_id="reg2-mat-oct09",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=3,
                now=now,
                payload={
                    "trip_start_date": "2026-10-09",
                    "rule_set_version": p_oct09["rule_set_version"],
                    "preview_input_hash": p_oct09["preview_input_hash"],
                    "preview_token": p_oct09["preview_token"],
                },
            )
            assert r_mat09.status_code == 200, r_mat09.text
            plan_after_09 = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            ev_by_id_09 = {ev["item_id"]: ev for ev in plan_after_09["materialized_events"]}
            assert ev_by_id_09["hb-flight"]["utc_instant"] == "2026-10-10T14:00:00Z"
            assert ev_by_id_09["hb-flight"]["local_date"] == "2026-10-10"
            assert ev_by_id_09["hb-flight"]["day_index"] == 2
            hb_sched_09 = next(
                s for s in plan_after_09["schedule_items"] if s["item_id"] == "hb-flight"
            )
            assert hb_sched_09["day_index"] == 2
            assert ev_by_id_09["flex-museum"]["utc_instant"] == "2026-10-09T14:00:00Z"
            assert ev_by_id_09["flex-museum"]["duration_minutes"] == 60
            assert any(
                nr["source_id"] == "hb-flight" and nr["resolution_status"] == "RESOLVED"
                for nr in plan_after_09["needs_review"]
            )

            # --- P2 #2: Refresh materialized metadata after duration edits ---
            # 2a. ApplyScheduleProposal extending flex-museum 10:00-11:00 -> 10:00-12:00 (120 min)
            ext_cmd = {
                "type": "ApplyScheduleProposal",
                "proposals": [
                    {
                        "item_id": "flex-museum",
                        "new_day_index": 1,
                        "new_start_minute": 600,
                        "new_end_minute": 720,
                    }
                ],
            }
            p_ext = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": ext_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            r_ext = await _post_cmd(
                client,
                tok,
                op_id="reg2-extend-dur",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=4,
                now=now,
                payload={
                    "command": ext_cmd,
                    "rule_set_version": p_ext["rule_set_version"],
                    "preview_input_hash": p_ext["preview_input_hash"],
                    "preview_token": p_ext["preview_token"],
                },
            )
            assert r_ext.status_code == 200, r_ext.text
            plan_after_ext = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            flex_sched = next(
                s for s in plan_after_ext["schedule_items"] if s["item_id"] == "flex-museum"
            )
            flex_ev = next(
                ev for ev in plan_after_ext["materialized_events"] if ev["item_id"] == "flex-museum"
            )
            assert flex_sched["end_minute"] - flex_sched["start_minute"] == 120
            assert flex_ev["duration_minutes"] == 120
            assert flex_ev["utc_instant"] == "2026-10-09T14:00:00Z"

            snap_after_ext = (
                await client.get(
                    "/api/v1/sync/snapshot?protocol_version=2",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            snap_flex_ev = next(
                ev
                for ev in snap_after_ext["trip_plans"][0]["materialized_events"]
                if ev["item_id"] == "flex-museum"
            )
            assert snap_flex_ev["duration_minutes"] == 120

            # 2b. Moving start time 10:00 -> 11:00 invalidates stale materialized metadata cleanly.
            shift_cmd = {
                "type": "ApplyScheduleProposal",
                "proposals": [
                    {
                        "item_id": "flex-museum",
                        "new_day_index": 1,
                        "new_start_minute": 660,
                        "new_end_minute": 780,
                    }
                ],
            }
            p_shift = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": shift_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            r_shift = await _post_cmd(
                client,
                tok,
                op_id="reg2-shift-start",
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=5,
                now=now,
                payload={
                    "command": shift_cmd,
                    "rule_set_version": p_shift["rule_set_version"],
                    "preview_input_hash": p_shift["preview_input_hash"],
                    "preview_token": p_shift["preview_token"],
                },
            )
            assert r_shift.status_code == 200, r_shift.text
            plan_after_shift = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            mat_ids_shift = {ev["item_id"] for ev in plan_after_shift["materialized_events"]}
            assert "flex-museum" not in mat_ids_shift
            assert "hb-flight" in mat_ids_shift

            # --- P2 #3: Preserve manual prices on non-price transit edits ---
            # 3a. 4 travelers, 100/person opt, group override 300 -> plan=300, budget=310
            opt_acela = {
                "option_id": "opt-acela",
                "mode": "TRAIN",
                "label": "Acela Express",
                "pricing_basis": "PER_PERSON",
                "estimated_minor": "100",
                "included_in_main_ticket": False,
                "overnight_kind": "NONE",
                "overnight_nights": 0,
                "segments": [
                    {
                        "segment_id": "seg-acela",
                        "origin_code": "NYC",
                        "destination_code": "BOS",
                        "mode": "TRAIN",
                        "duration_minutes": 60,
                    }
                ],
            }
            r_tr_override = await _post_cmd(
                client,
                tok,
                op_id="reg2-tr-override",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=6,
                now=now,
                payload={
                    "transit_key": tr_key,
                    "options": [opt_acela],
                    "selected_option_id": "opt-acela",
                    "estimated_minor": "300",
                    "departure_day": 2,
                    "departure_minute_of_day": 600,
                },
            )
            assert r_tr_override.status_code == 200, r_tr_override.text
            assert {e["entity_type"] for e in r_tr_override.json()["affected_entities"]} == {
                "trip_plan",
                "trip_budget",
            }
            tr_plan_1 = next(
                e["snapshot"]
                for e in r_tr_override.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            tr_bud_1 = next(
                e["snapshot"]
                for e in r_tr_override.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert tr_plan_1["inter_leg_transits"][0]["estimated_minor"] == "300"
            assert tr_bud_1["current_forecast_total_minor"] == "310"

            # Materialize transit on 2026-10-09 so we also verify duration refresh on transit!
            p_mat_tr = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-09"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="reg2-mat-tr",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=7,
                    now=now,
                    payload={
                        "trip_start_date": "2026-10-09",
                        "rule_set_version": p_mat_tr["rule_set_version"],
                        "preview_input_hash": p_mat_tr["preview_input_hash"],
                        "preview_token": p_mat_tr["preview_token"],
                    },
                )
            ).status_code == 200

            # 3b. Duration-only edit MUST preserve manual override 300 on plan & budget (310),
            #     include only trip_plan in ACK, and refresh materialized transit duration to 95!
            r_tr_dur = await _post_cmd(
                client,
                tok,
                op_id="reg2-tr-dur-only",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=8,
                now=now,
                payload={
                    "transit_key": tr_key,
                    "estimated_duration_minutes": 95,
                },
            )
            assert r_tr_dur.status_code == 200, r_tr_dur.text
            assert [e["entity_type"] for e in r_tr_dur.json()["affected_entities"]] == ["trip_plan"]
            tr_plan_2 = r_tr_dur.json()["affected_entities"][0]["snapshot"]
            assert tr_plan_2["inter_leg_transits"][0]["estimated_minor"] == "300"
            assert tr_plan_2["inter_leg_transits"][0]["estimated_duration_minutes"] == 95
            tr_mat_ev = next(
                ev
                for ev in tr_plan_2["materialized_events"]
                if ev["item_id"] == f"transit:{tr_key}"
            )
            assert tr_mat_ev["duration_minutes"] == 95
            bud_after_dur = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/budget",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert bud_after_dur["current_forecast"]["total_minor"] == "310"

            # 3c. Departure-only edit preserves BOTH manual price 300 AND custom duration 95!
            r_tr_dep = await _post_cmd(
                client,
                tok,
                op_id="reg2-tr-dep-only",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=9,
                now=now,
                payload={
                    "transit_key": tr_key,
                    "departure_minute_of_day": 630,
                },
            )
            assert r_tr_dep.status_code == 200, r_tr_dep.text
            assert [e["entity_type"] for e in r_tr_dep.json()["affected_entities"]] == ["trip_plan"]
            tr_plan_3 = r_tr_dep.json()["affected_entities"][0]["snapshot"]
            assert tr_plan_3["inter_leg_transits"][0]["estimated_minor"] == "300"
            assert tr_plan_3["inter_leg_transits"][0]["estimated_duration_minutes"] == 95

            # 3d. Adding an unrelated alternative option without changing selected opt keeps 300!
            opt_bus = {
                "option_id": "opt-bus",
                "mode": "BUS",
                "label": "Express Bus",
                "pricing_basis": "PER_PERSON",
                "estimated_minor": "50",
                "included_in_main_ticket": False,
                "overnight_kind": "NONE",
                "overnight_nights": 0,
                "segments": [
                    {
                        "segment_id": "seg-bus",
                        "origin_code": "NYC",
                        "destination_code": "BOS",
                        "mode": "BUS",
                        "duration_minutes": 180,
                    }
                ],
            }
            r_tr_add_alt = await _post_cmd(
                client,
                tok,
                op_id="reg2-tr-add-alt",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=10,
                now=now,
                payload={
                    "transit_key": tr_key,
                    "options": [opt_acela, opt_bus],
                },
            )
            assert r_tr_add_alt.status_code == 200, r_tr_add_alt.text
            assert [e["entity_type"] for e in r_tr_add_alt.json()["affected_entities"]] == [
                "trip_plan"
            ]
            assert (
                r_tr_add_alt.json()["affected_entities"][0]["snapshot"]["inter_leg_transits"][0][
                    "estimated_minor"
                ]
                == "300"
            )

            # 3e. Explicitly switching selected_option_id to opt-bus (50*4=200) updates BOTH!
            r_tr_switch = await _post_cmd(
                client,
                tok,
                op_id="reg2-tr-switch-bus",
                command_type="plan.transit.select_option",
                entity_id=plan_id,
                base_version=11,
                now=now,
                payload={
                    "transit_key": tr_key,
                    "selected_option_id": "opt-bus",
                },
            )
            assert r_tr_switch.status_code == 200, r_tr_switch.text
            assert {e["entity_type"] for e in r_tr_switch.json()["affected_entities"]} == {
                "trip_plan",
                "trip_budget",
            }
            tr_plan_4 = next(
                e["snapshot"]
                for e in r_tr_switch.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            tr_bud_4 = next(
                e["snapshot"]
                for e in r_tr_switch.json()["affected_entities"]
                if e["entity_type"] == "trip_budget"
            )
            assert tr_plan_4["inter_leg_transits"][0]["estimated_minor"] == "200"
            assert tr_plan_4["inter_leg_transits"][0]["estimated_duration_minutes"] == 180
            assert tr_bud_4["current_forecast_total_minor"] == "210"


async def test_r1_1_b3_preserved_hard_booking_owning_window_validation_leg_transit_daytrip() -> (
    None
):
    """Owning-window placement validation for leg, transit, and day-trip HardBookings."""
    now = datetime(2026, 12, 8, 9, 35, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    (
        _,
        sync_store,
        _,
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
            sub="sub-b3-win-alpha",
            now=now,
            session_id="sess-b3-win-alpha",
        )
        trip_id = uuid4()
        route_id = uuid4()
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
                    json={"display_name": "Win Alpha", "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="win-t1",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={
                        "title": "NYC 1-3 BOS 3-4",
                        "destination_summary": "NYC & BOS",
                        "base_currency": "USD",
                        "expected_travelers": 2,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="win-r1",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "NYC 2n -> BOS 1n",
                        "total_days": 4,
                        "expected_travelers": 2,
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
                        "day_budget_contexts": [
                            [1, "s-nyc"],
                            [2, "s-nyc"],
                            [3, "s-nyc"],
                            [4, "s-bos"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s-nyc",
                                "city_code": "NYC",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 2,
                                "estimated_minor": "100",
                            },
                            {
                                "stop_key": "s-bos",
                                "city_code": "BOS",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 1,
                                "estimated_minor": "100",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-nb",
                                "from_stop_key": "s-nyc",
                                "to_stop_key": "s-bos",
                                "status": "SPECIFIED",
                                "estimated_minor": "50",
                                "estimated_duration_minutes": 180,
                            }
                        ],
                        "day_trips": [
                            {
                                "day_trip_key": "dt-queens",
                                "base_stop_key": "s-nyc",
                                "city_code": "QNS",
                                "country_code": "US",
                                "estimated_minor": "25",
                            }
                        ],
                    },
                )
            ).status_code == 201
            r_fin = await _post_cmd(
                client,
                tok,
                op_id="win-fin",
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
            assert r_fin.status_code == 200, r_fin.text
            plan_snap = next(
                e["snapshot"]
                for e in r_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            leg_nyc = plan_snap["legs"][0]["leg_key"]
            tr_key = plan_snap["inter_leg_transits"][0]["transit_key"]
            dt_key = plan_snap["day_trips"][0]["day_trip_key"]
            assert plan_snap["legs"][0]["start_day"] == 1
            assert plan_snap["legs"][0]["end_day"] == 3
            assert plan_snap["legs"][1]["start_day"] == 3
            assert plan_snap["legs"][1]["end_day"] == 4

            # Seed Day-3 HardBookings across all three placement types:
            # 1) Leg schedule item on NYC (days 1..3),
            # 2) Inter-leg transit NYC->BOS departing Day 3 at 10:00,
            # 3) Day trip attached to NYC scheduled Day 3 returning at 18:00.
            cur_plan = sync_store.r1_1.plans[plan_id]
            sync_store.r1_1.plans[plan_id] = replace(
                cur_plan,
                inter_leg_transits=tuple(
                    replace(tr, departure_day=3, departure_minute_of_day=600)
                    for tr in cur_plan.inter_leg_transits
                ),
                day_trips=tuple(
                    replace(dt, scheduled_day=3, return_minute_of_day=1080)
                    for dt in cur_plan.day_trips
                ),
                bookings=(
                    BookingRecord(
                        booking_id="bk-nyc-show",
                        title="Broadway Show",
                        target_kind="LEG",
                        target_id=leg_nyc,
                        is_hard_booking=True,
                        status="ACTIVE",
                        scheduled_day=3,
                    ),
                    BookingRecord(
                        booking_id="bk-tr-nb",
                        title="Acela NYC->BOS",
                        target_kind="TRANSIT",
                        target_id=tr_key,
                        is_hard_booking=True,
                        status="ACTIVE",
                        scheduled_day=3,
                    ),
                    BookingRecord(
                        booking_id="bk-dt-queens",
                        title="Queens Food Tour",
                        target_kind="DAY_TRIP",
                        target_id=dt_key,
                        is_hard_booking=True,
                        status="ACTIVE",
                        scheduled_day=3,
                    ),
                ),
                schedule_items=(
                    ScheduleItemRecord(
                        item_id="hb-nyc-show",
                        title="Broadway Show",
                        leg_id=leg_nyc,
                        day_trip_id=None,
                        day_index=3,
                        start_minute=600,
                        end_minute=720,
                        fixity="HARD_BOOKING",
                        booking_id="bk-nyc-show",
                        status="SCHEDULED",
                        participants=("p1",),
                    ),
                ),
            )

            # 1. Initial materialization on 2026-10-10 fixes all three on Oct 12 (Day 3).
            p_oct10 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-10"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_oct10["can_apply_directly"] is True
            assert p_oct10["hard_booking_conflict_ids"] == []
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="win-mat-oct10",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=1,
                    now=now,
                    payload={
                        "trip_start_date": "2026-10-10",
                        "rule_set_version": p_oct10["rule_set_version"],
                        "preview_input_hash": p_oct10["preview_input_hash"],
                        "preview_token": p_oct10["preview_token"],
                    },
                )
            ).status_code == 200

            # 2. Moving start from Oct 10 -> Oct 9 makes Oct 12 Day 4 (inside trip 1..4,
            #    but OUTSIDE NYC 1..3, transit window 1..3, and day-trip base leg 1..3)!
            expected_conflicts = sorted([f"day_trip:{dt_key}", "hb-nyc-show", f"transit:{tr_key}"])
            p_oct09 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-09"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_oct09["can_apply_directly"] is False
            assert p_oct09["hard_booking_conflict_ids"] == expected_conflicts

            # 3. Apply WITHOUT confirm_hard_booking_needs_review=True MUST reject 422!
            r_blocked = await _post_cmd(
                client,
                tok,
                op_id="win-mat-oct09-blocked",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=2,
                now=now,
                payload={
                    "trip_start_date": "2026-10-09",
                    "rule_set_version": p_oct09["rule_set_version"],
                    "preview_input_hash": p_oct09["preview_input_hash"],
                    "preview_token": p_oct09["preview_token"],
                },
            )
            assert r_blocked.status_code == 422
            assert r_blocked.json()["blocking_reasons"] == [
                "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"
            ]
            assert r_blocked.json()["required_decisions"] == expected_conflicts

            # 4. Apply WITH confirm_hard_booking_needs_review=True succeeds, clears stale
            #    day indices (no contradictory day_index=3), preserves Oct 12 UTC instants,
            #    parks bookings in NEEDS_REVIEW, and creates OPEN NeedsReview entries!
            r_confirmed = await _post_cmd(
                client,
                tok,
                op_id="win-mat-oct09-confirmed",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=2,
                now=now,
                payload={
                    "trip_start_date": "2026-10-09",
                    "rule_set_version": p_oct09["rule_set_version"],
                    "preview_input_hash": p_oct09["preview_input_hash"],
                    "preview_token": p_oct09["preview_token"],
                    "confirm_hard_booking_needs_review": True,
                },
            )
            assert r_confirmed.status_code == 200, r_confirmed.text
            plan_09 = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            ev_09 = {ev["item_id"]: ev for ev in plan_09["materialized_events"]}
            assert ev_09["hb-nyc-show"]["local_date"] == "2026-10-12"
            assert ev_09["hb-nyc-show"]["utc_instant"] == "2026-10-12T14:00:00Z"
            assert ev_09["hb-nyc-show"]["day_index"] is None
            assert ev_09[f"transit:{tr_key}"]["local_date"] == "2026-10-12"
            assert ev_09[f"transit:{tr_key}"]["utc_instant"] == "2026-10-12T14:00:00Z"
            assert ev_09[f"transit:{tr_key}"]["day_index"] is None
            assert ev_09[f"day_trip:{dt_key}"]["local_date"] == "2026-10-12"
            assert ev_09[f"day_trip:{dt_key}"]["utc_instant"] == "2026-10-12T22:00:00Z"
            assert ev_09[f"day_trip:{dt_key}"]["day_index"] is None

            assert plan_09["schedule_items"][0]["status"] == "UNSCHEDULED"
            assert plan_09["schedule_items"][0]["day_index"] is None
            assert plan_09["inter_leg_transits"][0]["departure_day"] is None
            assert plan_09["day_trips"][0]["scheduled_day"] is None
            for bk in plan_09["bookings"]:
                assert bk["status"] == "NEEDS_REVIEW"
                assert bk["scheduled_day"] is None
            open_nr_sources = sorted(
                nr["source_id"]
                for nr in plan_09["needs_review"]
                if nr["reason"] == "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"
                and nr["resolution_status"] == "OPEN"
            )
            assert open_nr_sources == expected_conflicts

            # 5. Re-previewing Oct 9 while parked STILL reports all three conflicts!
            p_oct09_again = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-09"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_oct09_again["can_apply_directly"] is False
            assert p_oct09_again["hard_booking_conflict_ids"] == expected_conflicts

            # 6. Moving trip_start_date BACK to Oct 10 restores Day 3 within all three windows,
            #    re-attaches items/bookings cleanly, and resolves all NeedsReview entries!
            p_back10 = (
                await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-10"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_back10["can_apply_directly"] is True
            assert p_back10["hard_booking_conflict_ids"] == []
            r_back10 = await _post_cmd(
                client,
                tok,
                op_id="win-mat-back-oct10",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=3,
                now=now,
                payload={
                    "trip_start_date": "2026-10-10",
                    "rule_set_version": p_back10["rule_set_version"],
                    "preview_input_hash": p_back10["preview_input_hash"],
                    "preview_token": p_back10["preview_token"],
                },
            )
            assert r_back10.status_code == 200, r_back10.text
            plan_back10 = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            ev_b10 = {ev["item_id"]: ev for ev in plan_back10["materialized_events"]}
            assert ev_b10["hb-nyc-show"]["day_index"] == 3
            assert ev_b10["hb-nyc-show"]["utc_instant"] == "2026-10-12T14:00:00Z"
            assert ev_b10[f"transit:{tr_key}"]["day_index"] == 3
            assert ev_b10[f"day_trip:{dt_key}"]["day_index"] == 3
            assert plan_back10["schedule_items"][0]["status"] == "SCHEDULED"
            assert plan_back10["schedule_items"][0]["day_index"] == 3
            assert plan_back10["inter_leg_transits"][0]["departure_day"] == 3
            assert plan_back10["day_trips"][0]["scheduled_day"] == 3
            for bk in plan_back10["bookings"]:
                assert bk["status"] == "ACTIVE"
                assert bk["scheduled_day"] == 3
            assert all(nr["resolution_status"] == "RESOLVED" for nr in plan_back10["needs_review"])

            # 7. Dual leg_id + day_trip_id activity alignment:
            #    5-day NYC leg (days 1..5), relative Day-2 Queens day trip, and fixed paid activity
            #    referencing BOTH leg_id=leg_nyc5 AND day_trip_id=dt_qns5. Moving start Oct 10 ->
            #    Oct 9 puts the fixed activity on Day 3 (inside NYC 1..5) while the Queens day trip
            #    stays on Day 2 -> MUST report conflict, block 422 without confirmation, park with
            #    OPEN NeedsReview when confirmed, and re-attach on Day 3 once the day trip moves to
            #    Day 3!
            trip_dual_id = uuid4()
            route_dual_id = uuid4()
            plan_dual_id = uuid4()
            budget_dual_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="dual-t1",
                    command_type="trip.create",
                    entity_id=trip_dual_id,
                    now=now,
                    payload={
                        "title": "5-Day NYC + Queens Day Trip",
                        "destination_summary": "NYC",
                        "base_currency": "USD",
                        "expected_travelers": 2,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="dual-r1",
                    command_type="route.create",
                    entity_id=route_dual_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_dual_id),
                        "title": "NYC 5d",
                        "total_days": 5,
                        "expected_travelers": 2,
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
                        "day_budget_contexts": [
                            [1, "s-nyc5"],
                            [2, "s-nyc5"],
                            [3, "s-nyc5"],
                            [4, "s-nyc5"],
                            [5, "s-nyc5"],
                        ],
                        "main_stops": [
                            {
                                "stop_key": "s-nyc5",
                                "city_code": "NYC",
                                "country_code": "US",
                                "timezone": "America/New_York",
                                "nights": 4,
                                "estimated_minor": "200",
                            }
                        ],
                        "day_trips": [
                            {
                                "day_trip_key": "dt-qns5",
                                "base_stop_key": "s-nyc5",
                                "city_code": "QNS",
                                "country_code": "US",
                                "estimated_minor": "30",
                            }
                        ],
                    },
                )
            ).status_code == 201
            r_dual_fin = await _post_cmd(
                client,
                tok,
                op_id="dual-fin",
                command_type="trip.finalize_route",
                entity_id=trip_dual_id,
                base_version=1,
                now=now,
                payload={
                    "candidate_route_id": str(route_dual_id),
                    "plan_id": str(plan_dual_id),
                    "budget_id": str(budget_dual_id),
                },
            )
            assert r_dual_fin.status_code == 200, r_dual_fin.text
            dual_snap = next(
                e["snapshot"]
                for e in r_dual_fin.json()["affected_entities"]
                if e["entity_type"] == "trip_plan"
            )
            leg_nyc5 = dual_snap["legs"][0]["leg_key"]
            dt_qns5 = dual_snap["day_trips"][0]["day_trip_key"]

            cur_dual = sync_store.r1_1.plans[plan_dual_id]
            sync_store.r1_1.plans[plan_dual_id] = replace(
                cur_dual,
                day_trips=tuple(
                    replace(dt, scheduled_day=2, return_minute_of_day=1080)
                    for dt in cur_dual.day_trips
                ),
                schedule_items=(
                    ScheduleItemRecord(
                        item_id="hb-qns-paid-tour",
                        title="Queens Paid Tasting Tour",
                        leg_id=leg_nyc5,
                        day_trip_id=dt_qns5,
                        day_index=2,
                        start_minute=600,
                        end_minute=720,
                        fixity="HARD_BOOKING",
                        status="SCHEDULED",
                        participants=("p1",),
                    ),
                ),
            )

            # Materialize on Oct 10 -> hb-qns-paid-tour anchored on Oct 11 (Day 2).
            p_d10 = (
                await client.post(
                    f"/api/v1/trips/{trip_dual_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-10"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_d10["can_apply_directly"] is True
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="dual-mat-10",
                    command_type="plan.dates.materialize",
                    entity_id=plan_dual_id,
                    base_version=1,
                    now=now,
                    payload={
                        "trip_start_date": "2026-10-10",
                        "rule_set_version": p_d10["rule_set_version"],
                        "preview_input_hash": p_d10["preview_input_hash"],
                        "preview_token": p_d10["preview_token"],
                    },
                )
            ).status_code == 200

            # Shift start Oct 10 -> Oct 9: Oct 11 is Day 3 (inside NYC 1..5), but Queens day trip
            # remains Day 2 -> conflict MUST be surfaced and apply MUST block 422 without confirm!
            p_d09 = (
                await client.post(
                    f"/api/v1/trips/{trip_dual_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-09"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_d09["can_apply_directly"] is False
            assert p_d09["hard_booking_conflict_ids"] == ["hb-qns-paid-tour"]

            r_d09_no = await _post_cmd(
                client,
                tok,
                op_id="dual-mat-09-no",
                command_type="plan.dates.materialize",
                entity_id=plan_dual_id,
                base_version=2,
                now=now,
                payload={
                    "trip_start_date": "2026-10-09",
                    "rule_set_version": p_d09["rule_set_version"],
                    "preview_input_hash": p_d09["preview_input_hash"],
                    "preview_token": p_d09["preview_token"],
                },
            )
            assert r_d09_no.status_code == 422
            assert r_d09_no.json()["blocking_reasons"] == [
                "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"
            ]
            assert r_d09_no.json()["required_decisions"] == ["hb-qns-paid-tour"]

            r_d09_ok = await _post_cmd(
                client,
                tok,
                op_id="dual-mat-09-ok",
                command_type="plan.dates.materialize",
                entity_id=plan_dual_id,
                base_version=2,
                now=now,
                payload={
                    "trip_start_date": "2026-10-09",
                    "rule_set_version": p_d09["rule_set_version"],
                    "preview_input_hash": p_d09["preview_input_hash"],
                    "preview_token": p_d09["preview_token"],
                    "confirm_hard_booking_needs_review": True,
                },
            )
            assert r_d09_ok.status_code == 200, r_d09_ok.text
            dual_plan_09 = (
                await client.get(
                    f"/api/v1/trips/{trip_dual_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert dual_plan_09["day_trips"][0]["scheduled_day"] == 2
            assert dual_plan_09["schedule_items"][0]["status"] == "UNSCHEDULED"
            assert dual_plan_09["schedule_items"][0]["day_index"] is None
            ev_d09 = {ev["item_id"]: ev for ev in dual_plan_09["materialized_events"]}
            assert ev_d09["hb-qns-paid-tour"]["local_date"] == "2026-10-11"
            assert ev_d09["hb-qns-paid-tour"]["utc_instant"] == "2026-10-11T14:00:00Z"
            assert ev_d09["hb-qns-paid-tour"]["day_index"] is None
            assert any(
                nr["source_id"] == "hb-qns-paid-tour" and nr["resolution_status"] == "OPEN"
                for nr in dual_plan_09["needs_review"]
            )

            # Rescheduling the Queens day trip to Day 3 re-aligns with Oct 11 under Oct 9 start!
            sched_dt_cmd = {
                "type": "ScheduleDayTrip",
                "day_trip_key": dt_qns5,
                "scheduled_day": 3,
                "return_minute_of_day": 1080,
            }
            p_sdt = (
                await client.post(
                    f"/api/v1/trips/{trip_dual_id}/structure/preview",
                    json={"command": sched_dt_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="dual-sched-dt3",
                    command_type="plan.structure.apply",
                    entity_id=plan_dual_id,
                    base_version=3,
                    now=now,
                    payload={
                        "command": sched_dt_cmd,
                        "rule_set_version": p_sdt["rule_set_version"],
                        "preview_input_hash": p_sdt["preview_input_hash"],
                        "preview_token": p_sdt["preview_token"],
                    },
                )
            ).status_code == 200

            p_d09_aligned = (
                await client.post(
                    f"/api/v1/trips/{trip_dual_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-10-09"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert p_d09_aligned["can_apply_directly"] is True
            assert p_d09_aligned["hard_booking_conflict_ids"] == []
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="dual-mat-09-aligned",
                    command_type="plan.dates.materialize",
                    entity_id=plan_dual_id,
                    base_version=4,
                    now=now,
                    payload={
                        "trip_start_date": "2026-10-09",
                        "rule_set_version": p_d09_aligned["rule_set_version"],
                        "preview_input_hash": p_d09_aligned["preview_input_hash"],
                        "preview_token": p_d09_aligned["preview_token"],
                    },
                )
            ).status_code == 200
            dual_plan_aligned = (
                await client.get(
                    f"/api/v1/trips/{trip_dual_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert dual_plan_aligned["schedule_items"][0]["status"] == "SCHEDULED"
            assert dual_plan_aligned["schedule_items"][0]["day_index"] == 3
            ev_aligned = {ev["item_id"]: ev for ev in dual_plan_aligned["materialized_events"]}
            assert ev_aligned["hb-qns-paid-tour"]["day_index"] == 3
            assert ev_aligned["hb-qns-paid-tour"]["utc_instant"] == "2026-10-11T14:00:00Z"
            assert all(
                nr["resolution_status"] == "RESOLVED" for nr in dual_plan_aligned["needs_review"]
            )
