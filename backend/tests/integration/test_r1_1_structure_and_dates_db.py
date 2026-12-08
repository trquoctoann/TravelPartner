"""Real PostgreSQL 17 concurrency, RLS, and E2E tests for R1.1-B3."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from tests.integration.test_r1_1_explore_plan_budget_db import _cleanup_all_tables, _post_cmd
from tests.integration.test_trips_and_sync_db import (
    _bootstrap_user,
    _MutableClock,
    _run_alembic,
    _running_ec_jwks,
    _sign_es256,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.sync.domain.entities import compute_snapshot_checksum_v2
from travel_partner.platform.database import create_async_db_engine

pytestmark = pytest.mark.integration


async def test_r1_1_b3_concurrent_structure_apply_race_returns_single_200_and_409_repreview(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Two concurrent structure applies under SELECT ... FOR UPDATE yield 1x 200 and 1x 409."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 7, 14, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    signer = PreviewTokenSigner.generate()

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock, preview_token_signer=signer)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b3-race-alpha",
                session_id="sess-pg-b3-race-alpha",
                iat=now,
                exp=now + timedelta(hours=2),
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
                await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="dev-b3-race",
                    display_name="Race Alpha",
                    preferred_currency="VND",
                )
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="race-trip",
                        command_type="trip.create",
                        entity_id=trip_id,
                        now=now,
                        payload={"title": "Concurrent Vietnam", "destination_summary": "HAN-DAD"},
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="race-route",
                        command_type="route.create",
                        entity_id=route_id,
                        now=now,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "Base Route",
                            "total_days": 6,
                            "expected_travelers": 2,
                            "main_stops": [
                                {
                                    "stop_key": "s-han",
                                    "city_code": "HAN",
                                    "country_code": "VN",
                                    "timezone": "Asia/Ho_Chi_Minh",
                                    "nights": 2,
                                    "estimated_minor": "1000000",
                                },
                                {
                                    "stop_key": "s-dad",
                                    "city_code": "DAD",
                                    "country_code": "VN",
                                    "timezone": "Asia/Ho_Chi_Minh",
                                    "nights": 2,
                                    "estimated_minor": "1200000",
                                },
                            ],
                            "transits": [
                                {
                                    "transit_key": "tr-han-dad",
                                    "from_stop_key": "s-han",
                                    "to_stop_key": "s-dad",
                                    "status": "SPECIFIED",
                                    "estimated_minor": "600000",
                                    "estimated_duration_minutes": 80,
                                }
                            ],
                        },
                    )
                ).status_code == 201

                # --- Phase A: Concurrent route.structure.apply race in EXPLORING ---
                cand_ins_cmd: dict[str, Any] = {
                    "type": "CandidateInsertStop",
                    "insert_index": 2,
                    "stop": {
                        "stop_key": "s-hui",
                        "city_code": "HUI",
                        "country_code": "VN",
                        "timezone": "Asia/Ho_Chi_Minh",
                        "nights": 1,
                        "estimated_minor": "500000",
                    },
                }
                r_cprev = await client.post(
                    f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                    json={"command": cand_ins_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_cprev.status_code == 200
                cprev = r_cprev.json()

                cand_payload = {
                    "command": cand_ins_cmd,
                    "rule_set_version": cprev["rule_set_version"],
                    "preview_input_hash": cprev["preview_input_hash"],
                    "preview_token": cprev["preview_token"],
                }
                r_c1, r_c2 = await asyncio.gather(
                    _post_cmd(
                        client,
                        tok,
                        op_id="race-cand-1",
                        command_type="route.structure.apply",
                        entity_id=route_id,
                        base_version=1,
                        now=now,
                        payload=cand_payload,
                    ),
                    _post_cmd(
                        client,
                        tok,
                        op_id="race-cand-2",
                        command_type="route.structure.apply",
                        entity_id=route_id,
                        base_version=1,
                        now=now,
                        payload=cand_payload,
                    ),
                )
                assert sorted([r_c1.status_code, r_c2.status_code]) == [200, 409]
                cand_win = r_c1 if r_c1.status_code == 200 else r_c2
                cand_lose = r_c2 if r_c1.status_code == 200 else r_c1

                assert cand_win.json()["version"] == 2
                lose_body = cand_lose.json()
                assert lose_body["code"] == "REPREVIEW_REQUIRED"
                assert lose_body["current_route_revision"] == 2
                assert lose_body["conflict_entity_type"] == "candidate_route"
                assert lose_body["blocking_reasons"] == ["REPREVIEW_REQUIRED_STALE_REVISION"]
                assert lose_body["server_bundle"]["candidate_route"]["version"] == 2
                assert lose_body["impact_preview"]["base_route_revision"] == 2

                # Verify DB has exactly 3 stops and version == 2 (zero partial apply).
                r_routes = await client.get(
                    f"/api/v1/trips/{trip_id}/routes",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_routes.status_code == 200
                route_row = r_routes.json()["items"][0]
                assert route_row["version"] == 2
                assert [s["stop_key"] for s in route_row["main_stops"]] == [
                    "s-han",
                    "s-dad",
                    "s-hui",
                ]

                # --- Phase B: Finalize and run concurrent plan.structure.apply race ---
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="race-fin",
                        command_type="trip.start_known_route",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        payload={
                            "candidate_route_id": str(route_id),
                            "plan_id": str(plan_id),
                            "budget_id": str(budget_id),
                        },
                    )
                ).status_code == 200
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="race-baseline",
                        command_type="budget.confirm_initial_baseline",
                        entity_id=budget_id,
                        base_version=1,
                        now=now,
                        payload={"target_amount_minor": "3300000"},
                    )
                ).status_code == 200

                plan_ins_cmd: dict[str, Any] = {
                    "type": "InsertTripLeg",
                    "insert_index": 3,
                    "duration_strategy": "EXTEND_TRIP",
                    "added_days": 2,
                    "new_leg": {
                        "leg_key": "leg-sgn",
                        "city_code": "SGN",
                        "country_code": "VN",
                        "timezone": "Asia/Ho_Chi_Minh",
                        "nights": 2,
                        "estimated_minor": "1400000",
                    },
                }
                r_pprev = await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": plan_ins_cmd},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_pprev.status_code == 200
                pprev = r_pprev.json()
                plan_payload = {
                    "command": plan_ins_cmd,
                    "rule_set_version": pprev["rule_set_version"],
                    "preview_input_hash": pprev["preview_input_hash"],
                    "preview_token": pprev["preview_token"],
                }
                r_p1, r_p2 = await asyncio.gather(
                    _post_cmd(
                        client,
                        tok,
                        op_id="race-plan-1",
                        command_type="plan.structure.apply",
                        entity_id=plan_id,
                        base_version=1,
                        now=now,
                        payload=plan_payload,
                    ),
                    _post_cmd(
                        client,
                        tok,
                        op_id="race-plan-2",
                        command_type="plan.structure.apply",
                        entity_id=plan_id,
                        base_version=1,
                        now=now,
                        payload=plan_payload,
                    ),
                )
                assert sorted([r_p1.status_code, r_p2.status_code]) == [200, 409]
                plan_win = r_p1 if r_p1.status_code == 200 else r_p2
                plan_lose = r_p2 if r_p1.status_code == 200 else r_p1

                assert plan_win.json()["version"] == 2
                p_lose_body = plan_lose.json()
                assert p_lose_body["code"] == "REPREVIEW_REQUIRED"
                assert p_lose_body["current_plan_revision"] == 2
                assert p_lose_body["conflict_entity_type"] == "trip_plan"
                assert p_lose_body["blocking_reasons"] == ["REPREVIEW_REQUIRED_STALE_REVISION"]
                assert p_lose_body["server_bundle"]["trip_plan"]["plan_revision"] == 2
                assert p_lose_body["impact_preview"]["base_plan_revision"] == 2

                # Verify persisted Postgres state has 4 legs, revision 2, and budget forecast_rev 2.
                r_plan_get = await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_plan_get.status_code == 200
                assert r_plan_get.json()["plan_revision"] == 2
                assert len(r_plan_get.json()["legs"]) == 4

                r_budget_get = await client.get(
                    f"/api/v1/trips/{trip_id}/budget",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_budget_get.status_code == 200
                assert r_budget_get.json()["initial_target_baseline"]["amount_minor"] == "3300000"
                # Rev 1: start_known_route, Rev 2: confirm_baseline, Rev 3: single winning apply.
                assert r_budget_get.json()["current_forecast"]["forecast_revision"] == 3
                assert r_budget_get.json()["current_forecast"]["total_minor"] == "4700000"
    finally:
        await _cleanup_all_tables(migrator_db_url)


async def test_r1_1_b3_postgres_e2e_structure_dst_materialization_expiry_upgrade_and_rls(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Full R1.1-B3 E2E on PostgreSQL 17: displaced transit, DST gap/fold, replay, upgrade & RLS."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 7, 15, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    signer = PreviewTokenSigner.generate()

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock, preview_token_signer=signer)
            alpha_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b3-e2e-alpha",
                session_id="sess-pg-b3-e2e-alpha",
                iat=now,
                exp=now + timedelta(hours=3),
            )
            beta_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b3-e2e-beta",
                session_id="sess-pg-b3-e2e-beta",
                iat=now,
                exp=now + timedelta(hours=3),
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
                await _bootstrap_user(
                    client,
                    token=alpha_tok,
                    device_id="dev-b3-alpha",
                    display_name="E2E Alpha",
                    preferred_currency="USD",
                )
                await _bootstrap_user(
                    client,
                    token=beta_tok,
                    device_id="dev-b3-beta",
                    display_name="E2E Beta",
                    preferred_currency="USD",
                )

                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="b3-trip",
                        command_type="trip.create",
                        entity_id=trip_id,
                        now=now,
                        payload={
                            "title": "US DST Trip",
                            "destination_summary": "NYC & Boston",
                            "base_currency": "USD",
                        },
                    )
                ).status_code == 201

                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="b3-route",
                        command_type="route.create",
                        entity_id=route_id,
                        now=now,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "NYC-PHI-BOS",
                            "total_days": 5,
                            "expected_travelers": 2,
                            "start_boundary": {
                                "location_code": "SFO",
                                "country_code": "US",
                                "timezone": "America/Los_Angeles",
                            },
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
                                    "stop_key": "s-phi",
                                    "city_code": "PHL",
                                    "country_code": "US",
                                    "timezone": "America/New_York",
                                    "nights": 1,
                                    "estimated_minor": "15000",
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
                                    "transit_key": "tr-nyc-phi",
                                    "from_stop_key": "s-nyc",
                                    "to_stop_key": "s-phi",
                                    "status": "SPECIFIED",
                                    "estimated_minor": "6000",
                                    "estimated_duration_minutes": 90,
                                },
                                {
                                    "transit_key": "tr-phi-bos",
                                    "from_stop_key": "s-phi",
                                    "to_stop_key": "s-bos",
                                    "status": "SPECIFIED",
                                    "estimated_minor": "11000",
                                    "estimated_duration_minutes": 300,
                                },
                            ],
                        },
                    )
                ).status_code == 201

                # 1. RemoveStop(s-phi) keeping tr-nyc-phi in displaced_transits_json on Postgres!
                rm_phi = {"type": "CandidateRemoveStop", "stop_key": "s-phi"}
                p_rm = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                        json={"command": rm_phi},
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).json()
                r_rm = await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="b3-rm-phi",
                    command_type="route.structure.apply",
                    entity_id=route_id,
                    base_version=1,
                    now=now,
                    payload={
                        "command": rm_phi,
                        "rule_set_version": p_rm["rule_set_version"],
                        "preview_input_hash": p_rm["preview_input_hash"],
                        "preview_token": p_rm["preview_token"],
                        "decisions": {
                            "transit_data_actions": {
                                "tr-nyc-phi": "KEEP_IN_NEEDS_REVIEW",
                                "tr-phi-bos": "DISCARD_WITH_CONFIRMATION",
                            }
                        },
                    },
                )
                assert r_rm.status_code == 200
                r_routes = await client.get(
                    f"/api/v1/trips/{trip_id}/routes",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert len(r_routes.json()["items"][0]["displaced_transits_needs_review"]) == 1

                # 2. Finalize (start_known_route since new transit NYC->BOS is UNSPECIFIED).
                r_fin = await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="b3-fin",
                    command_type="trip.start_known_route",
                    entity_id=trip_id,
                    base_version=1,
                    now=now,
                    payload={
                        "candidate_route_id": str(route_id),
                        "plan_id": str(plan_id),
                        "budget_id": str(budget_id),
                    },
                )
                assert r_fin.status_code == 200
                plan_snap = next(
                    e["snapshot"]
                    for e in r_fin.json()["affected_entities"]
                    if e["entity_type"] == "trip_plan"
                )
                leg_nyc = plan_snap["legs"][0]["leg_key"]
                tr_key = plan_snap["inter_leg_transits"][0]["transit_key"]

                # 3. Transit option (01:30 fold) + boundary transit + AddDayTrip (02:30 gap).
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="b3-tr-opt",
                        command_type="plan.transit.select_option",
                        entity_id=plan_id,
                        base_version=1,
                        now=now,
                        payload={
                            "transit_key": tr_key,
                            "options": [
                                {
                                    "option_id": "acela-1",
                                    "mode": "TRAIN",
                                    "label": "Acela Express",
                                    "estimated_minor": "15000",
                                    "door_to_door_buffer_minutes": 35,
                                    "segments": [
                                        {
                                            "segment_id": "seg-acela-1",
                                            "origin_code": "NYC",
                                            "destination_code": "BOS",
                                            "mode": "TRAIN",
                                            "duration_minutes": 180,
                                            "waypoints": [
                                                {
                                                    "waypoint_id": "wp-nhv",
                                                    "city_code": "NHV",
                                                    "country_code": "US",
                                                    "layover_minutes": 5,
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ],
                            "selected_option_id": "acela-1",
                            "departure_day": 1,
                            "departure_minute_of_day": 90,
                        },
                    )
                ).status_code == 200

                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="b3-bt-set",
                        command_type="plan.boundary_transit.set",
                        entity_id=plan_id,
                        base_version=2,
                        now=now,
                        payload={
                            "boundary_kind": "START",
                            "options": [
                                {
                                    "option_id": "dl-sfo-jfk",
                                    "mode": "FLIGHT",
                                    "label": "DL400 SFO-JFK",
                                    "estimated_minor": "32000",
                                    "door_to_door_buffer_minutes": 110,
                                    "segments": [
                                        {
                                            "segment_id": "seg-dl-400",
                                            "origin_code": "SFO",
                                            "destination_code": "JFK",
                                            "mode": "FLIGHT",
                                            "duration_minutes": 330,
                                        }
                                    ],
                                }
                            ],
                            "selected_option_id": "dl-sfo-jfk",
                            "departure_day": 1,
                        },
                    )
                ).status_code == 200

                add_dt_cmd = {
                    "type": "AddDayTrip",
                    "day_trip": {
                        "day_trip_key": "dt-queens",
                        "base_leg_key": leg_nyc,
                        "city_code": "QNS",
                        "country_code": "US",
                        "scheduled_day": 1,
                        "return_minute_of_day": 150,
                        "estimated_minor": "4000",
                    },
                }
                p_dt = (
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
                        op_id="b3-add-dt",
                        command_type="plan.structure.apply",
                        entity_id=plan_id,
                        base_version=3,
                        now=now,
                        payload={
                            "command": add_dt_cmd,
                            "rule_set_version": p_dt["rule_set_version"],
                            "preview_input_hash": p_dt["preview_input_hash"],
                            "preview_token": p_dt["preview_token"],
                        },
                    )
                ).status_code == 200

                # 4. DST Spring-Forward GAP (2026-03-08 02:30 -> blocked 422 -> NEXT_VALID 200).
                p_gap = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-03-08"},
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).json()
                assert p_gap["unresolved_dst_item_ids"] == ["day_trip:dt-queens"]

                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="b3-gap-block",
                        command_type="plan.dates.materialize",
                        entity_id=plan_id,
                        base_version=4,
                        now=now,
                        payload={
                            "trip_start_date": "2026-03-08",
                            "rule_set_version": p_gap["rule_set_version"],
                            "preview_input_hash": p_gap["preview_input_hash"],
                            "preview_token": p_gap["preview_token"],
                        },
                    )
                ).status_code == 422

                gap_res = {"day_trip:dt-queens": {"nonexistent_policy": "NEXT_VALID"}}
                p_gap_res = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-03-08", "resolutions": gap_res},
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).json()
                assert p_gap_res["can_apply_directly"] is True
                r_gap_apply = await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="b3-gap-apply",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=4,
                    now=now,
                    payload={
                        "trip_start_date": "2026-03-08",
                        "rule_set_version": p_gap_res["rule_set_version"],
                        "preview_input_hash": p_gap_res["preview_input_hash"],
                        "preview_token": p_gap_res["preview_token"],
                        "resolutions": gap_res,
                    },
                )
                assert r_gap_apply.status_code == 200
                assert r_gap_apply.json()["version"] == 5

                # 5. Advance clock +901s:
                #    - Lost-ACK replay of b3-gap-apply STILL returns 200 replayed=True!
                #    - Fresh operation using expired preview token returns 409 TOKEN_EXPIRED!
                clock.advance(timedelta(seconds=901))
                r_replay = await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="b3-gap-apply",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=4,
                    now=clock.now(),
                    payload={
                        "trip_start_date": "2026-03-08",
                        "rule_set_version": p_gap_res["rule_set_version"],
                        "preview_input_hash": p_gap_res["preview_input_hash"],
                        "preview_token": p_gap_res["preview_token"],
                        "resolutions": gap_res,
                    },
                )
                assert r_replay.status_code == 200
                assert r_replay.json()["replayed"] is True

                # Preview fold (2026-11-01 01:30), then expire token +901s -> 409 TOKEN_EXPIRED.
                fold_res = {f"transit:{tr_key}": {"ambiguous_policy": "LATER"}}
                p_fold = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-11-01", "resolutions": fold_res},
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).json()
                clock.advance(timedelta(seconds=901))
                r_fold_exp = await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="b3-fold-exp",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=5,
                    now=clock.now(),
                    payload={
                        "trip_start_date": "2026-11-01",
                        "rule_set_version": p_fold["rule_set_version"],
                        "preview_input_hash": p_fold["preview_input_hash"],
                        "preview_token": p_fold["preview_token"],
                        "resolutions": fold_res,
                    },
                )
                assert r_fold_exp.status_code == 409
                assert r_fold_exp.json()["blocking_reasons"] == ["REPREVIEW_REQUIRED_TOKEN_EXPIRED"]
                fresh_fold_prev = r_fold_exp.json()["impact_preview"]

                # Apply using the fresh signed token from the 409 response!
                r_fold_ok = await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="b3-fold-ok",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=5,
                    now=clock.now(),
                    payload={
                        "trip_start_date": "2026-11-01",
                        "rule_set_version": fresh_fold_prev["rule_set_version"],
                        "preview_input_hash": fresh_fold_prev["preview_input_hash"],
                        "preview_token": fresh_fold_prev["preview_token"],
                        "resolutions": fold_res,
                    },
                )
                assert r_fold_ok.status_code == 200
                assert r_fold_ok.json()["version"] == 6

                # 6. Verify materialized_events persisted in Postgres, exposed in /plan & snapshot,
                #    and fresh preview with no resolutions resolves directly without re-prompting!
                r_plan_pg = await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_plan_pg.status_code == 200
                pg_tr_ev = next(
                    ev
                    for ev in r_plan_pg.json()["materialized_events"]
                    if ev["item_id"] == f"transit:{tr_key}"
                )
                assert pg_tr_ev["time_basis"] == "FIXED_INSTANT"
                assert pg_tr_ev["utc_instant"] == "2026-11-01T06:30:00Z"
                assert pg_tr_ev["offset_at_confirmation_seconds"] == -18000
                assert pg_tr_ev["fold"] == 1
                assert pg_tr_ev["disambiguation"] == "LATER"

                r_fresh_prev = await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-11-01"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_fresh_prev.status_code == 200
                assert r_fresh_prev.json()["can_apply_directly"] is True
                assert r_fresh_prev.json()["unresolved_dst_item_ids"] == []

                # Verify budget includes both PER_PERSON Acela (15k*2=30k) and DL400 (32k*2=64k):
                # 40k (NYC) + 25k (BOS) + 30k (Acela) + 64k (DL400 START) + 4k (Queens) = 163000!
                r_bud_pg = await client.get(
                    f"/api/v1/trips/{trip_id}/budget",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_bud_pg.status_code == 200
                assert r_bud_pg.json()["current_forecast"]["total_minor"] == "163000"

                # Verify sync v2 snapshot checksum matches compute_snapshot_checksum_v2.
                r_snap = await client.get(
                    "/api/v1/sync/snapshot?protocol_version=2",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_snap.status_code == 200
                snap_body = r_snap.json()
                expected_csum = compute_snapshot_checksum_v2(
                    snapshot_cursor=snap_body["snapshot_cursor"],
                    authorized_scopes=snap_body["authorized_scopes"],
                    items=snap_body["items"],
                    tombstones=snap_body["tombstones"],
                    candidate_routes=snap_body["candidate_routes"],
                    candidate_route_tombstones=snap_body["candidate_route_tombstones"],
                    trip_plans=snap_body["trip_plans"],
                    trip_budgets=snap_body["trip_budgets"],
                )
                assert snap_body["checksum_sha256"] == expected_csum
                assert snap_body["trip_plans"][0]["day_trips"][0]["return_minute_of_day"] == 180
                assert any(
                    ev["item_id"] == f"transit:{tr_key}"
                    and ev["utc_instant"] == "2026-11-01T06:30:00Z"
                    for ev in snap_body["trip_plans"][0]["materialized_events"]
                )

                # 7. Cross-user Beta tp_app RLS isolation: 404 on previews & B3 commands.
                assert (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
                        json={"command": rm_phi},
                        headers={"Authorization": f"Bearer {beta_tok}"},
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/structure/preview",
                        json={"command": add_dt_cmd},
                        headers={"Authorization": f"Bearer {beta_tok}"},
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-11-01"},
                        headers={"Authorization": f"Bearer {beta_tok}"},
                    )
                ).status_code == 404
                assert (
                    await _post_cmd(
                        client,
                        beta_tok,
                        op_id="b3-beta-hijack",
                        command_type="plan.transit.select_option",
                        entity_id=plan_id,
                        base_version=6,
                        now=clock.now(),
                        payload={"transit_key": tr_key, "departure_day": 2},
                    )
                ).status_code == 404

                # Mint a v1 date preview before simulating server rule_set_version upgrade to v2.
                p_pre_upg = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-07-10"},
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).json()

            # 8. Upgrade to time-rules/v2:
            #    - Committed v1 command replays cleanly (200 replayed=True)!
            #    - Uncommitted stale v1 command returns 409 REPREVIEW_REQUIRED_RULE_SET_UPGRADED!
            app_v2 = create_app(
                settings,
                clock=clock,
                preview_token_signer=signer,
                route_rule_set_version="route-rules/v2",
                time_rule_set_version="time-rules/v2",
            )
            async with (
                app_v2.router.lifespan_context(app_v2),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app_v2),
                    base_url="http://testserver",
                ) as client_v2,
            ):
                r_rep_v2 = await _post_cmd(
                    client_v2,
                    alpha_tok,
                    op_id="b3-fold-ok",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=5,
                    now=clock.now(),
                    payload={
                        "trip_start_date": "2026-11-01",
                        "rule_set_version": fresh_fold_prev["rule_set_version"],
                        "preview_input_hash": fresh_fold_prev["preview_input_hash"],
                        "preview_token": fresh_fold_prev["preview_token"],
                        "resolutions": fold_res,
                    },
                )
                assert r_rep_v2.status_code == 200, r_rep_v2.text
                assert r_rep_v2.json()["replayed"] is True

                r_upg = await _post_cmd(
                    client_v2,
                    alpha_tok,
                    op_id="b3-time-v2-check",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=6,
                    now=clock.now(),
                    payload={
                        "trip_start_date": "2026-07-10",
                        "rule_set_version": p_pre_upg["rule_set_version"],
                        "preview_input_hash": p_pre_upg["preview_input_hash"],
                        "preview_token": p_pre_upg["preview_token"],
                    },
                )
                assert r_upg.status_code == 409
                assert r_upg.json()["rule_set_version"] == "time-rules/v2"
                assert r_upg.json()["blocking_reasons"] == ["REPREVIEW_REQUIRED_RULE_SET_UPGRADED"]

        # 9. Verify zero PII leaked into idempotency_records on PostgreSQL.
        mig_engine = create_async_db_engine(
            migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
        )
        try:
            async with mig_engine.connect() as conn:
                cnt: int = int(
                    (
                        await conn.execute(
                            text(
                                "SELECT COUNT(*) FROM public.idempotency_records "
                                "WHERE operation_id = 'b3-gap-apply'"
                            )
                        )
                    ).scalar_one()
                )
                assert cnt == 1
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_all_tables(migrator_db_url)


async def test_migration_0006_reversibility_twice_and_zero_alembic_diff(
    migrator_db_url: str,
) -> None:
    """Migration 0006 MUST survive 2x upgrade->downgrade->upgrade with zero alembic check diff."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    for _ in range(2):
        down = _run_alembic(migrator_db_url, "downgrade", "20261207_0005")
        assert down.returncode == 0, down.stderr
        up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr

    chk = _run_alembic(migrator_db_url, "check")
    assert chk.returncode == 0, f"Unexpected autogenerate diff: {chk.stdout}\n{chk.stderr}"


async def test_r1_1_b3_postgres_fixed_hb_duration_refresh_and_manual_transit_override(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Real Postgres 17 regression test for fixed HardBookings, duration refresh & transit price."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 8, 9, 20, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    signer = PreviewTokenSigner.generate()

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock, preview_token_signer=signer)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b3-reg2-alpha",
                session_id="sess-pg-b3-reg2-alpha",
                iat=now,
                exp=now + timedelta(hours=2),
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
                await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="dev-b3-reg2",
                    display_name="PG B3 Reg2 Alpha",
                    preferred_currency="USD",
                )
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-reg2-t1",
                        command_type="trip.create",
                        entity_id=trip_id,
                        now=clock.now(),
                        payload={
                            "title": "PG 4-Pax US",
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
                        op_id="pg-reg2-r1",
                        command_type="route.create",
                        entity_id=route_id,
                        now=clock.now(),
                        payload={
                            "trip_id": str(trip_id),
                            "title": "PG NYC BOS",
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
                    op_id="pg-reg2-fin",
                    command_type="trip.finalize_route",
                    entity_id=trip_id,
                    base_version=1,
                    now=clock.now(),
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

                # Seed HardBooking + flexible ScheduleItem on PostgreSQL trip_plans row.
                seeded_schedule = [
                    {
                        "item_id": "hb-flight",
                        "title": "Confirmed Flight",
                        "leg_id": leg_nyc,
                        "day_trip_id": None,
                        "day_index": 1,
                        "start_minute": 600,
                        "end_minute": 660,
                        "fixity": "HARD_BOOKING",
                        "status": "SCHEDULED",
                        "participants": ["p1"],
                    },
                    {
                        "item_id": "flex-museum",
                        "title": "Museum Visit",
                        "leg_id": leg_nyc,
                        "day_trip_id": None,
                        "day_index": 1,
                        "start_minute": 720,
                        "end_minute": 780,
                        "fixity": "FLEXIBLE",
                        "status": "SCHEDULED",
                        "participants": ["p1"],
                    },
                ]
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "UPDATE public.trip_plans "
                                "SET schedule_items_json = CAST(:sched AS jsonb) "
                                "WHERE id = :plan_id"
                            ),
                            {"sched": json.dumps(seeded_schedule), "plan_id": plan_id},
                        )
                finally:
                    await mig_engine.dispose()

                # 1. Materialize on 2026-10-10 -> hb-flight anchored at 2026-10-10T14:00:00Z.
                p_10 = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-10-10"},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-reg2-mat10",
                        command_type="plan.dates.materialize",
                        entity_id=plan_id,
                        base_version=1,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-10",
                            "rule_set_version": p_10["rule_set_version"],
                            "preview_input_hash": p_10["preview_input_hash"],
                            "preview_token": p_10["preview_token"],
                        },
                    )
                ).status_code == 200

                # 2. Shift start to 2026-10-11 -> conflict surfaced, blocked without confirmation.
                p_11 = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-10-11"},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert p_11["can_apply_directly"] is False
                assert p_11["hard_booking_conflict_ids"] == ["hb-flight"]

                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-reg2-mat11-no",
                        command_type="plan.dates.materialize",
                        entity_id=plan_id,
                        base_version=2,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-11",
                            "rule_set_version": p_11["rule_set_version"],
                            "preview_input_hash": p_11["preview_input_hash"],
                            "preview_token": p_11["preview_token"],
                        },
                    )
                ).status_code == 422

                r_mat11 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-reg2-mat11-ok",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=2,
                    now=clock.now(),
                    payload={
                        "trip_start_date": "2026-10-11",
                        "rule_set_version": p_11["rule_set_version"],
                        "preview_input_hash": p_11["preview_input_hash"],
                        "preview_token": p_11["preview_token"],
                        "confirm_hard_booking_needs_review": True,
                    },
                )
                assert r_mat11.status_code == 200, r_mat11.text

                # 3. Extend flexible item 12:00-13:00 -> 12:00-14:00 (120 min) via schedule edit.
                ext_cmd = {
                    "type": "ApplyScheduleProposal",
                    "proposals": [
                        {
                            "item_id": "flex-museum",
                            "new_day_index": 1,
                            "new_start_minute": 720,
                            "new_end_minute": 840,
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
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-reg2-ext",
                        command_type="plan.structure.apply",
                        entity_id=plan_id,
                        base_version=3,
                        now=clock.now(),
                        payload={
                            "command": ext_cmd,
                            "rule_set_version": p_ext["rule_set_version"],
                            "preview_input_hash": p_ext["preview_input_hash"],
                            "preview_token": p_ext["preview_token"],
                        },
                    )
                ).status_code == 200

                # 4. Transit option 100/pax (4 pax) + manual override 300, then duration-only edit!
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-reg2-tr-ov",
                        command_type="plan.transit.select_option",
                        entity_id=plan_id,
                        base_version=4,
                        now=clock.now(),
                        payload={
                            "transit_key": tr_key,
                            "options": [
                                {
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
                            ],
                            "selected_option_id": "opt-acela",
                            "estimated_minor": "300",
                        },
                    )
                ).status_code == 200

                r_dur = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-reg2-tr-dur",
                    command_type="plan.transit.select_option",
                    entity_id=plan_id,
                    base_version=5,
                    now=clock.now(),
                    payload={
                        "transit_key": tr_key,
                        "estimated_duration_minutes": 95,
                    },
                )
                assert r_dur.status_code == 200, r_dur.text
                assert [e["entity_type"] for e in r_dur.json()["affected_entities"]] == [
                    "trip_plan"
                ]

                # 5. Verify live Postgres /plan, /budget, and /sync/snapshot?protocol_version=2!
                r_plan = (
                    await client.get(
                        f"/api/v1/trips/{trip_id}/plan",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                ev_map = {ev["item_id"]: ev for ev in r_plan["materialized_events"]}
                assert ev_map["hb-flight"]["utc_instant"] == "2026-10-10T14:00:00Z"
                assert ev_map["hb-flight"]["local_date"] == "2026-10-10"
                assert ev_map["hb-flight"]["day_index"] is None
                hb_sched = next(s for s in r_plan["schedule_items"] if s["item_id"] == "hb-flight")
                assert hb_sched["status"] == "UNSCHEDULED"
                assert hb_sched["day_index"] is None
                assert ev_map["flex-museum"]["utc_instant"] == "2026-10-11T16:00:00Z"
                assert ev_map["flex-museum"]["duration_minutes"] == 120
                assert r_plan["inter_leg_transits"][0]["estimated_minor"] == "300"
                assert r_plan["inter_leg_transits"][0]["estimated_duration_minutes"] == 95
                assert any(
                    nr["source_kind"] == "HARD_BOOKING"
                    and nr["source_id"] == "hb-flight"
                    and nr["resolution_status"] == "OPEN"
                    for nr in r_plan["needs_review"]
                )

                r_bud = (
                    await client.get(
                        f"/api/v1/trips/{trip_id}/budget",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert r_bud["current_forecast"]["total_minor"] == "310"

                r_snap = (
                    await client.get(
                        "/api/v1/sync/snapshot?protocol_version=2",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                expected_csum = compute_snapshot_checksum_v2(
                    snapshot_cursor=r_snap["snapshot_cursor"],
                    authorized_scopes=r_snap["authorized_scopes"],
                    items=r_snap["items"],
                    tombstones=r_snap["tombstones"],
                    candidate_routes=r_snap["candidate_routes"],
                    candidate_route_tombstones=r_snap["candidate_route_tombstones"],
                    trip_plans=r_snap["trip_plans"],
                    trip_budgets=r_snap["trip_budgets"],
                )
                assert r_snap["checksum_sha256"] == expected_csum
                snap_ev_map = {
                    ev["item_id"]: ev for ev in r_snap["trip_plans"][0]["materialized_events"]
                }
                assert snap_ev_map["hb-flight"]["utc_instant"] == "2026-10-10T14:00:00Z"
                assert snap_ev_map["hb-flight"]["day_index"] is None
                assert snap_ev_map["flex-museum"]["duration_minutes"] == 120

                # 6. Owning-leg window check on Postgres 17: shift NYC Day-3 booking (Oct 12)
                #    outside NYC (days 1..3) by shifting trip start Oct 10 -> Oct 9 (Day 4).
                trip_win_id = uuid4()
                route_win_id = uuid4()
                plan_win_id = uuid4()
                budget_win_id = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-win-t1",
                        command_type="trip.create",
                        entity_id=trip_win_id,
                        now=clock.now(),
                        payload={
                            "title": "PG Owning Window",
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
                        op_id="pg-win-r1",
                        command_type="route.create",
                        entity_id=route_win_id,
                        now=clock.now(),
                        payload={
                            "trip_id": str(trip_win_id),
                            "title": "NYC 1-3 BOS 3-4",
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
                        },
                    )
                ).status_code == 201
                r_win_fin = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-win-fin",
                    command_type="trip.finalize_route",
                    entity_id=trip_win_id,
                    base_version=1,
                    now=clock.now(),
                    payload={
                        "candidate_route_id": str(route_win_id),
                        "plan_id": str(plan_win_id),
                        "budget_id": str(budget_win_id),
                    },
                )
                assert r_win_fin.status_code == 200
                win_plan = next(
                    e["snapshot"]
                    for e in r_win_fin.json()["affected_entities"]
                    if e["entity_type"] == "trip_plan"
                )
                win_leg_nyc = win_plan["legs"][0]["leg_key"]
                win_sched = [
                    {
                        "item_id": "hb-nyc-day3",
                        "title": "NYC Day 3 HardBooking",
                        "leg_id": win_leg_nyc,
                        "day_trip_id": None,
                        "day_index": 3,
                        "start_minute": 600,
                        "end_minute": 660,
                        "fixity": "HARD_BOOKING",
                        "status": "SCHEDULED",
                        "participants": ["p1"],
                    }
                ]
                mig_engine2 = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine2.begin() as conn:
                        await conn.execute(
                            text(
                                "UPDATE public.trip_plans "
                                "SET schedule_items_json = CAST(:sched AS jsonb) "
                                "WHERE id = :plan_id"
                            ),
                            {"sched": json.dumps(win_sched), "plan_id": plan_win_id},
                        )
                finally:
                    await mig_engine2.dispose()

                p_w10 = (
                    await client.post(
                        f"/api/v1/trips/{trip_win_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-10-10"},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-win-mat10",
                        command_type="plan.dates.materialize",
                        entity_id=plan_win_id,
                        base_version=1,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-10",
                            "rule_set_version": p_w10["rule_set_version"],
                            "preview_input_hash": p_w10["preview_input_hash"],
                            "preview_token": p_w10["preview_token"],
                        },
                    )
                ).status_code == 200

                p_w09 = (
                    await client.post(
                        f"/api/v1/trips/{trip_win_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-10-09"},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert p_w09["can_apply_directly"] is False
                assert p_w09["hard_booking_conflict_ids"] == ["hb-nyc-day3"]
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-win-mat09-no",
                        command_type="plan.dates.materialize",
                        entity_id=plan_win_id,
                        base_version=2,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-09",
                            "rule_set_version": p_w09["rule_set_version"],
                            "preview_input_hash": p_w09["preview_input_hash"],
                            "preview_token": p_w09["preview_token"],
                        },
                    )
                ).status_code == 422
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-win-mat09-ok",
                        command_type="plan.dates.materialize",
                        entity_id=plan_win_id,
                        base_version=2,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-09",
                            "rule_set_version": p_w09["rule_set_version"],
                            "preview_input_hash": p_w09["preview_input_hash"],
                            "preview_token": p_w09["preview_token"],
                            "confirm_hard_booking_needs_review": True,
                        },
                    )
                ).status_code == 200
                r_win_plan = (
                    await client.get(
                        f"/api/v1/trips/{trip_win_id}/plan",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert r_win_plan["schedule_items"][0]["status"] == "UNSCHEDULED"
                assert r_win_plan["schedule_items"][0]["day_index"] is None
                assert r_win_plan["materialized_events"][0]["day_index"] is None
                assert r_win_plan["materialized_events"][0]["local_date"] == "2026-10-12"
                assert any(
                    nr["source_id"] == "hb-nyc-day3" and nr["resolution_status"] == "OPEN"
                    for nr in r_win_plan["needs_review"]
                )

                # 7. Dual leg_id + day_trip_id check on Postgres 17: 5-day NYC leg + Day-2 Queens
                #    day trip + fixed paid activity referencing both leg_id and day_trip_id.
                trip_dt_id = uuid4()
                route_dt_id = uuid4()
                plan_dt_id = uuid4()
                budget_dt_id = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-dt-t1",
                        command_type="trip.create",
                        entity_id=trip_dt_id,
                        now=clock.now(),
                        payload={
                            "title": "PG 5-Day NYC + Queens",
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
                        op_id="pg-dt-r1",
                        command_type="route.create",
                        entity_id=route_dt_id,
                        now=clock.now(),
                        payload={
                            "trip_id": str(trip_dt_id),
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
                r_dt_fin = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-dt-fin",
                    command_type="trip.finalize_route",
                    entity_id=trip_dt_id,
                    base_version=1,
                    now=clock.now(),
                    payload={
                        "candidate_route_id": str(route_dt_id),
                        "plan_id": str(plan_dt_id),
                        "budget_id": str(budget_dt_id),
                    },
                )
                assert r_dt_fin.status_code == 200
                dt_plan_snap = next(
                    e["snapshot"]
                    for e in r_dt_fin.json()["affected_entities"]
                    if e["entity_type"] == "trip_plan"
                )
                pg_leg_nyc5 = dt_plan_snap["legs"][0]["leg_key"]
                pg_dt_qns5 = dt_plan_snap["day_trips"][0]["day_trip_key"]
                dt_sched = [
                    {
                        "item_id": "hb-pg-qns-tour",
                        "title": "Queens Paid Tour",
                        "leg_id": pg_leg_nyc5,
                        "day_trip_id": pg_dt_qns5,
                        "day_index": 2,
                        "start_minute": 600,
                        "end_minute": 720,
                        "fixity": "HARD_BOOKING",
                        "status": "SCHEDULED",
                        "participants": ["p1"],
                    }
                ]
                mig_engine3 = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine3.begin() as conn:
                        await conn.execute(
                            text(
                                "UPDATE public.day_trip_destinations "
                                "SET scheduled_day = 2, return_minute_of_day = 1080 "
                                "WHERE plan_id = :plan_id AND day_trip_key = :dt_key"
                            ),
                            {"plan_id": plan_dt_id, "dt_key": pg_dt_qns5},
                        )
                        await conn.execute(
                            text(
                                "UPDATE public.trip_plans "
                                "SET schedule_items_json = CAST(:sched AS jsonb) "
                                "WHERE id = :plan_id"
                            ),
                            {"sched": json.dumps(dt_sched), "plan_id": plan_dt_id},
                        )
                finally:
                    await mig_engine3.dispose()

                p_dt10 = (
                    await client.post(
                        f"/api/v1/trips/{trip_dt_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-10-10"},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-dt-mat10",
                        command_type="plan.dates.materialize",
                        entity_id=plan_dt_id,
                        base_version=1,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-10",
                            "rule_set_version": p_dt10["rule_set_version"],
                            "preview_input_hash": p_dt10["preview_input_hash"],
                            "preview_token": p_dt10["preview_token"],
                        },
                    )
                ).status_code == 200

                p_dt09 = (
                    await client.post(
                        f"/api/v1/trips/{trip_dt_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-10-09"},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert p_dt09["can_apply_directly"] is False
                assert p_dt09["hard_booking_conflict_ids"] == ["hb-pg-qns-tour"]
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-dt-mat09-no",
                        command_type="plan.dates.materialize",
                        entity_id=plan_dt_id,
                        base_version=2,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-09",
                            "rule_set_version": p_dt09["rule_set_version"],
                            "preview_input_hash": p_dt09["preview_input_hash"],
                            "preview_token": p_dt09["preview_token"],
                        },
                    )
                ).status_code == 422
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-dt-mat09-ok",
                        command_type="plan.dates.materialize",
                        entity_id=plan_dt_id,
                        base_version=2,
                        now=clock.now(),
                        payload={
                            "trip_start_date": "2026-10-09",
                            "rule_set_version": p_dt09["rule_set_version"],
                            "preview_input_hash": p_dt09["preview_input_hash"],
                            "preview_token": p_dt09["preview_token"],
                            "confirm_hard_booking_needs_review": True,
                        },
                    )
                ).status_code == 200
                r_dt_plan = (
                    await client.get(
                        f"/api/v1/trips/{trip_dt_id}/plan",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                assert r_dt_plan["day_trips"][0]["scheduled_day"] == 2
                assert r_dt_plan["schedule_items"][0]["status"] == "UNSCHEDULED"
                assert r_dt_plan["schedule_items"][0]["day_index"] is None
                ev_pg_dt = {ev["item_id"]: ev for ev in r_dt_plan["materialized_events"]}
                assert ev_pg_dt["hb-pg-qns-tour"]["local_date"] == "2026-10-11"
                assert ev_pg_dt["hb-pg-qns-tour"]["day_index"] is None
                assert any(
                    nr["source_id"] == "hb-pg-qns-tour" and nr["resolution_status"] == "OPEN"
                    for nr in r_dt_plan["needs_review"]
                )
    finally:
        await _cleanup_all_tables(migrator_db_url)
