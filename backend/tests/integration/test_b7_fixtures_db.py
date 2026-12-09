"""Real PostgreSQL 17 + FastAPI + dev GoTrue stub integration proof for `scripts/b7_fixtures.py`."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from tests.integration.test_r1_1_explore_plan_budget_db import _cleanup_all_tables, _post_cmd
from tests.integration.test_trips_and_sync_db import _run_alembic
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.platform.database import create_async_db_engine

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_SCRIPT = REPO_ROOT / "backend" / "scripts" / "b7_fixtures.py"
AUTH_STUB_SCRIPT = REPO_ROOT / "backend" / "scripts" / "dev_supabase_auth_stub.py"


def _load_script_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


async def test_b7_fixtures_end_to_end_seed_sync_conflicts_and_scoped_cleanup_on_postgres_17(
    app_db_url: str,
    migrator_db_url: str,
    tmp_path: Path,
) -> None:
    """Validate repeatable seeding, v2 sync/snapshot parity, Cat 3/4 flows, and scoped cleanup."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    fixtures_mod = _load_script_module("b7_fixtures_int", FIXTURES_SCRIPT)
    auth_mod = _load_script_module("dev_supabase_auth_stub_b7_int", AUTH_STUB_SCRIPT)

    auth_app, _auth_state = auth_mod.create_dev_auth_stub_app(
        issuer="http://127.0.0.1:8001/auth/v1",
        publishable_key="local-dev-publishable-key",
    )
    auth_transport = httpx.ASGITransport(app=auth_app)

    settings = load_app_settings(
        env_file=None,
        database_enabled=True,
        database_url=app_db_url,
        auth_enabled=True,
        auth_issuer="http://127.0.0.1:8001/auth/v1",
        auth_audience=("authenticated",),
        auth_jwks_url="http://127.0.0.1:8001/auth/v1/.well-known/jwks.json",
        auth_algorithms=(AuthAlgorithm.ES256,),
        map_provider="none",
        routing_provider="none",
    )
    api_app = create_app(
        settings,
        http_client_factory=lambda _s: httpx.AsyncClient(
            transport=auth_transport,
            base_url="http://127.0.0.1:8001",
            timeout=httpx.Timeout(10.0),
        ),
    )
    api_transport = httpx.ASGITransport(app=api_app)

    manifest_path = tmp_path / "b7-fixtures-manifest.json"
    config = fixtures_mod.build_validated_config(
        api_url="http://127.0.0.1:8000",
        auth_url="http://127.0.0.1:8001",
        migrator_db_url=migrator_db_url,
        email="b7-alpha@example.com",
        password="B7-Synthetic-Pass-2026!",
        publishable_key="local-dev-publishable-key",
        manifest_path=manifest_path,
        env={},
    )

    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )

    try:
        async with (
            api_app.router.lifespan_context(api_app),
            httpx.AsyncClient(
                transport=api_transport, base_url="http://127.0.0.1:8000"
            ) as api_client,
            httpx.AsyncClient(
                transport=auth_transport, base_url="http://127.0.0.1:8001"
            ) as auth_client,
        ):
            # 1. Seed unrelated records on BOTH the same disposable account and a second account
            #    to prove repeated seeding and cleanup never truncate or touch unrelated data.
            alpha_sess = await fixtures_mod.authenticate_and_bootstrap(
                auth_client=auth_client,
                api_client=api_client,
                email="b7-alpha@example.com",
                password="B7-Synthetic-Pass-2026!",
                publishable_key="local-dev-publishable-key",
                device_id="phone-alpha-unrelated",
                device_label="Alpha Phone",
            )
            beta_sess = await fixtures_mod.authenticate_and_bootstrap(
                auth_client=auth_client,
                api_client=api_client,
                email="b7-unrelated-other@example.com",
                password="Other-Synthetic-Pass-2026!",
                publishable_key="local-dev-publishable-key",
                device_id="phone-other-user",
                device_label="Other User Phone",
            )

            now = datetime.now(UTC)
            unrelated_alpha_trip_id = uuid4()
            unrelated_beta_trip_id = uuid4()
            assert (
                await _post_cmd(
                    api_client,
                    alpha_sess.access_token,
                    op_id="unrelated-alpha-create",
                    command_type="trip.create",
                    entity_id=unrelated_alpha_trip_id,
                    now=now,
                    payload={
                        "title": "User Personal Kyoto Trip",
                        "destination_summary": "Kyoto Solo",
                        "base_currency": "JPY",
                        "expected_travelers": 1,
                    },
                )
            ).status_code == 201
            assert (
                await _post_cmd(
                    api_client,
                    beta_sess.access_token,
                    op_id="unrelated-beta-create",
                    command_type="trip.create",
                    entity_id=unrelated_beta_trip_id,
                    now=now,
                    payload={
                        "title": "Other Account Private Trip",
                        "destination_summary": "Seoul Solo",
                        "base_currency": "USD",
                        "expected_travelers": 1,
                    },
                )
            ).status_code == 201

            # 2. Run `seed` twice to prove repeatability without touching unrelated trips.
            seed1 = await fixtures_mod.seed_fixtures(
                config, api_transport=api_transport, auth_transport=auth_transport
            )
            assert seed1["replaced_previous_fixture_trip_ids"] == []
            assert seed1["sync_verification"]["snapshot_checksum_verified"] is True
            assert manifest_path.is_file()
            manifest_text = manifest_path.read_text(encoding="utf-8")
            assert "B7-Synthetic-Pass-2026!" not in manifest_text
            assert "eyJ" not in manifest_text

            seed2 = await fixtures_mod.seed_fixtures(
                config, api_transport=api_transport, auth_transport=auth_transport
            )
            assert len(seed2["replaced_previous_fixture_trip_ids"]) == 5
            assert seed2["sync_verification"]["snapshot_checksum_verified"] is True
            # 5 active fixtures + 1 unrelated trip on alpha.
            assert seed2["sync_verification"]["snapshot_active_trip_count"] == 6

            # 3. Verify `inspect` reports exact fixtures, bookings, schedule items & DST events.
            inspected = await fixtures_mod.inspect_fixtures(
                config, api_transport=api_transport, auth_transport=auth_transport
            )
            assert inspected["fixture_count"] == 5
            assert inspected["non_fixture_active_trip_count"] == 1
            assert inspected["snapshot_checksum_verified"] is True

            # Verify authenticated snapshot directly contains seeded bookings/items/materialized.
            alpha_headers = {"Authorization": f"Bearer {alpha_sess.access_token}"}
            snap = (
                await api_client.get(
                    "/api/v1/sync/snapshot?protocol_version=2", headers=alpha_headers
                )
            ).json()
            plans_by_id = {p["id"]: p for p in snap["trip_plans"]}

            refin_fx = seed2["fixtures"]["cat3_refinalize"]
            struct_fx = seed2["fixtures"]["cat3_structural"]
            cat4a_fx = seed2["fixtures"]["cat4_structural"]
            cat4b_fx = seed2["fixtures"]["cat4_materialization"]
            dst_ref_fx = seed2["fixtures"]["dst_reference"]

            refin_plan = plans_by_id[refin_fx["plan_id"]]
            assert [b["booking_id"] for b in refin_plan["bookings"]] == ["bk-osaka-hotel"]
            assert {i["item_id"] for i in refin_plan["schedule_items"]} == {
                "hb-item-osaka-kaiseki",
                "hb-item-tyo-arrival",
            }
            refin_mat = {ev["item_id"]: ev for ev in refin_plan["materialized_events"]}
            assert refin_mat["hb-item-tyo-arrival"]["time_basis"] == "FIXED_INSTANT"
            assert refin_mat["hb-item-tyo-arrival"]["utc_instant"] == "2026-10-10T01:00:00Z"
            assert refin_mat["hb-item-osaka-kaiseki"]["utc_instant"] == "2026-10-13T10:00:00Z"

            dst_ref_plan = plans_by_id[dst_ref_fx["plan_id"]]
            dst_mat = {ev["item_id"]: ev for ev in dst_ref_plan["materialized_events"]}
            tr_dst_ev = dst_mat[f"transit:{dst_ref_fx['transit_key']}"]
            assert tr_dst_ev["time_basis"] == "FIXED_INSTANT"
            assert tr_dst_ev["fold"] == 1
            assert tr_dst_ev["disambiguation"] == "LATER"
            assert tr_dst_ev["utc_instant"] == "2026-11-01T06:30:00Z"
            dt_dst_ev = dst_mat["day_trip:dt-hoboken"]
            assert dt_dst_ev["time_basis"] == "FIXED_LOCAL"
            assert dt_dst_ev["fold"] == 0
            assert dt_dst_ev["disambiguation"] == "EARLIER"
            assert dt_dst_ev["utc_instant"] == "2026-11-01T05:30:00Z"

            # 4. Category 3A: Re-finalization onto existing Tokyo -> Osaka plan with HardBooking.
            ret_resp = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat3a-return",
                command_type="trip.return_to_exploring",
                entity_id=refin_fx["trip_id"],
                base_version=3,
                now=now,
                payload={"new_route_id": str(uuid4()), "title": "Mirrored Tokyo -> Osaka"},
            )
            assert ret_resp.status_code == 200
            trip_ver_after_return = ret_resp.json()["version"]

            # Missing decisions -> 422 HARD_BOOKING_DECISION_REQUIRED.
            r_no_dec = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat3a-refin-nodec",
                command_type="trip.finalize_route",
                entity_id=refin_fx["trip_id"],
                base_version=trip_ver_after_return,
                now=now,
                payload={"candidate_route_id": refin_fx["replacement_route_id"]},
            )
            assert r_no_dec.status_code == 422
            assert "HARD_BOOKING_DECISION_REQUIRED" in r_no_dec.json().get("blocking_reasons", [])

            # CANCEL_OPERATION -> 422 with zero mutation.
            r_cancel = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat3a-refin-cancel",
                command_type="trip.finalize_route",
                entity_id=refin_fx["trip_id"],
                base_version=trip_ver_after_return,
                now=now,
                payload={
                    "candidate_route_id": refin_fx["replacement_route_id"],
                    "decisions": {
                        "hard_booking_actions": [
                            ["bk-osaka-hotel", "CANCEL_OPERATION"],
                            ["hb-item-osaka-kaiseki", "KEEP_IN_NEEDS_REVIEW"],
                        ]
                    },
                },
            )
            assert r_cancel.status_code == 422

            # Explicit KEEP_IN_NEEDS_REVIEW -> 200; both parked OPEN, Tokyo instant preserved.
            r_refin_ok = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat3a-refin-ok",
                command_type="trip.finalize_route",
                entity_id=refin_fx["trip_id"],
                base_version=trip_ver_after_return,
                now=now,
                payload={
                    "candidate_route_id": refin_fx["replacement_route_id"],
                    "decisions": {
                        "hard_booking_actions": [
                            ["bk-osaka-hotel", "KEEP_IN_NEEDS_REVIEW"],
                            ["hb-item-osaka-kaiseki", "KEEP_IN_NEEDS_REVIEW"],
                        ]
                    },
                },
            )
            assert r_refin_ok.status_code == 200
            refin_after = (
                await api_client.get(
                    f"/api/v1/trips/{refin_fx['trip_id']}/plan", headers=alpha_headers
                )
            ).json()
            nr_sources = {nr["source_id"] for nr in refin_after["needs_review"]}
            assert {"bk-osaka-hotel", "hb-item-osaka-kaiseki"}.issubset(nr_sources)
            assert any(
                ev["item_id"] == "hb-item-tyo-arrival"
                and ev["utc_instant"] == "2026-10-10T01:00:00Z"
                for ev in refin_after["materialized_events"]
            )

            # 5. Category 3B: Structural MoveTripLeg shifting leg-s-osa from Day 5-7 to Day 3-5,
            #    displacing Day 6 HardBooking + standalone HARD_BOOKING schedule item while
            #    preserving Day 1 Tokyo FIXED_INSTANT untouched.
            move_osa_cmd = {
                "type": "MoveTripLeg",
                "new_leg_order": ["leg-s-tyo", "leg-s-osa", "leg-s-kyo"],
            }
            r_prev_mv = await api_client.post(
                f"/api/v1/trips/{struct_fx['trip_id']}/structure/preview",
                json={"command": move_osa_cmd},
                headers=alpha_headers,
            )
            assert r_prev_mv.status_code == 200
            prev_mv = r_prev_mv.json()
            assert prev_mv["affected_hard_booking_ids"] == ["bk-struct-osaka-hotel"]
            assert prev_mv["affected_hard_booking_item_ids"] == ["hb-struct-osaka-dinner"]
            transit_actions = [[tk, "KEEP_IN_NEEDS_REVIEW"] for tk in struct_fx["transit_keys"]]

            # Invalid REATTACH_IF_VALID fails closed with 422.
            r_reattach_bad = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat3b-reattach-bad",
                command_type="plan.structure.apply",
                entity_id=struct_fx["plan_id"],
                base_version=struct_fx["plan_revision"],
                now=now,
                payload={
                    "command": move_osa_cmd,
                    "rule_set_version": prev_mv["rule_set_version"],
                    "preview_input_hash": prev_mv["preview_input_hash"],
                    "preview_token": prev_mv["preview_token"],
                    "decisions": {
                        "hard_booking_actions": [
                            ["bk-struct-osaka-hotel", "MOVE_TO_NEEDS_REVIEW"],
                            ["hb-struct-osaka-dinner", "REATTACH_IF_VALID"],
                        ],
                        "transit_data_actions": transit_actions,
                    },
                },
            )
            assert r_reattach_bad.status_code == 422
            assert "HARD_BOOKING_REATTACH_INVALID" in r_reattach_bad.json().get(
                "blocking_reasons", []
            )

            # Explicit MOVE_TO_NEEDS_REVIEW parks both OPEN and preserves Tokyo FIXED_INSTANT.
            r_mv_ok = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat3b-mv-ok",
                command_type="plan.structure.apply",
                entity_id=struct_fx["plan_id"],
                base_version=struct_fx["plan_revision"],
                now=now,
                payload={
                    "command": move_osa_cmd,
                    "rule_set_version": prev_mv["rule_set_version"],
                    "preview_input_hash": prev_mv["preview_input_hash"],
                    "preview_token": prev_mv["preview_token"],
                    "decisions": {
                        "hard_booking_actions": [
                            ["bk-struct-osaka-hotel", "MOVE_TO_NEEDS_REVIEW"],
                            ["hb-struct-osaka-dinner", "MOVE_TO_NEEDS_REVIEW"],
                        ],
                        "transit_data_actions": transit_actions,
                    },
                },
            )
            assert r_mv_ok.status_code == 200
            struct_after = (
                await api_client.get(
                    f"/api/v1/trips/{struct_fx['trip_id']}/plan", headers=alpha_headers
                )
            ).json()
            assert {"bk-struct-osaka-hotel", "hb-struct-osaka-dinner"}.issubset(
                {nr["source_id"] for nr in struct_after["needs_review"]}
            )
            assert any(
                ev["item_id"] == "hb-struct-tyo-flight"
                and ev["utc_instant"] == "2026-10-10T01:00:00Z"
                for ev in struct_after["materialized_events"]
            )

            # 6. Category 4: Online preview capture + competing host edits on BOTH trips ->
            #    genuine 409 REPREVIEW_REQUIRED on both structural and materialization flows.
            # 6A. Capture online structural preview on CAT4A (plan_revision = 1).
            cat4a_cmd = {
                "type": "InsertTripLeg",
                "insert_index": 2,
                "duration_strategy": "EXTEND_TRIP",
                "added_days": 2,
                "new_leg": {
                    "leg_key": "leg-sgn",
                    "city_code": "SGN",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                    "nights": 2,
                    "estimated_minor": "1900000",
                },
            }
            cat4a_prev = (
                await api_client.post(
                    f"/api/v1/trips/{cat4a_fx['trip_id']}/structure/preview",
                    json={"command": cat4a_cmd},
                    headers=alpha_headers,
                )
            ).json()
            assert cat4a_prev["base_plan_revision"] == 1

            # 6B. Verify BOTH spring-forward gap (2026-03-08) and fall-back fold (2026-11-01)
            #     on CAT4B, then capture resolved online preview for 2026-03-08 before offline.
            gap_prev_raw = (
                await api_client.post(
                    f"/api/v1/trips/{cat4b_fx['trip_id']}/dates/materialize/preview",
                    json={"trip_start_date": "2026-03-08"},
                    headers=alpha_headers,
                )
            ).json()
            assert gap_prev_raw["can_apply_directly"] is False
            assert gap_prev_raw["unresolved_dst_item_ids"] == ["day_trip:dt-brooklyn"]
            dt_gap_item = next(
                it for it in gap_prev_raw["items"] if it["item_id"] == "day_trip:dt-brooklyn"
            )
            assert dt_gap_item["dst_status"] == "NONEXISTENT_LOCAL_TIME"

            fold_prev_raw = (
                await api_client.post(
                    f"/api/v1/trips/{cat4b_fx['trip_id']}/dates/materialize/preview",
                    json={"trip_start_date": "2026-11-01"},
                    headers=alpha_headers,
                )
            ).json()
            assert fold_prev_raw["can_apply_directly"] is False
            assert fold_prev_raw["unresolved_dst_item_ids"] == [
                f"transit:{cat4b_fx['transit_key']}"
            ]

            gap_resolutions = {
                "day_trip:dt-brooklyn": {
                    "ambiguous_policy": "REJECT",
                    "nonexistent_policy": "NEXT_VALID",
                }
            }
            cat4b_prev = (
                await api_client.post(
                    f"/api/v1/trips/{cat4b_fx['trip_id']}/dates/materialize/preview",
                    json={"trip_start_date": "2026-03-08", "resolutions": gap_resolutions},
                    headers=alpha_headers,
                )
            ).json()
            assert cat4b_prev["can_apply_directly"] is True
            assert cat4b_prev["base_plan_revision"] == 3

            # Commit competing host edits on BOTH Category 4 trips from host-second-device.
            compete_out = await fixtures_mod.commit_competing_edits(
                config,
                target="both",
                api_transport=api_transport,
                auth_transport=auth_transport,
            )
            assert compete_out["updates"]["cat4_structural"]["plan_revision_after"] == 2
            assert compete_out["updates"]["cat4_materialization"]["plan_revision_after"] == 4

            # Stale structural apply on CAT4A -> genuine 409 REPREVIEW_REQUIRED.
            r_cat4a_409 = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat4a-stale",
                command_type="plan.structure.apply",
                entity_id=cat4a_fx["plan_id"],
                base_version=1,
                now=now,
                payload={
                    "command": cat4a_cmd,
                    "rule_set_version": cat4a_prev["rule_set_version"],
                    "preview_input_hash": cat4a_prev["preview_input_hash"],
                    "preview_token": cat4a_prev["preview_token"],
                },
            )
            assert r_cat4a_409.status_code == 409
            body_4a = r_cat4a_409.json()
            assert body_4a["code"] == "REPREVIEW_REQUIRED"
            assert body_4a["current_plan_revision"] == 2
            assert body_4a["impact_preview"]["base_plan_revision"] == 2

            # Re-apply on CAT4A using fresh server impact_preview -> converges to rev 3.
            r_cat4a_reapply = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat4a-reapply",
                command_type="plan.structure.apply",
                entity_id=cat4a_fx["plan_id"],
                base_version=2,
                now=now,
                payload={
                    "command": cat4a_cmd,
                    "rule_set_version": body_4a["impact_preview"]["rule_set_version"],
                    "preview_input_hash": body_4a["impact_preview"]["preview_input_hash"],
                    "preview_token": body_4a["impact_preview"]["preview_token"],
                },
            )
            assert r_cat4a_reapply.status_code == 200
            assert r_cat4a_reapply.json()["version"] == 3

            # Stale materialization apply on CAT4B -> genuine 409 REPREVIEW_REQUIRED.
            r_cat4b_409 = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat4b-stale",
                command_type="plan.dates.materialize",
                entity_id=cat4b_fx["plan_id"],
                base_version=3,
                now=now,
                payload={
                    "trip_start_date": "2026-03-08",
                    "rule_set_version": cat4b_prev["rule_set_version"],
                    "preview_input_hash": cat4b_prev["preview_input_hash"],
                    "preview_token": cat4b_prev["preview_token"],
                    "resolutions": gap_resolutions,
                },
            )
            assert r_cat4b_409.status_code == 409
            body_4b = r_cat4b_409.json()
            assert body_4b["code"] == "REPREVIEW_REQUIRED"
            assert body_4b["current_plan_revision"] == 4
            assert body_4b["impact_preview"]["base_plan_revision"] == 4

            # Re-apply on CAT4B using fresh server impact_preview -> converges to rev 5.
            r_cat4b_reapply = await _post_cmd(
                api_client,
                alpha_sess.access_token,
                op_id="b7fx-cat4b-reapply",
                command_type="plan.dates.materialize",
                entity_id=cat4b_fx["plan_id"],
                base_version=4,
                now=now,
                payload={
                    "trip_start_date": "2026-03-08",
                    "rule_set_version": body_4b["impact_preview"]["rule_set_version"],
                    "preview_input_hash": body_4b["impact_preview"]["preview_input_hash"],
                    "preview_token": body_4b["impact_preview"]["preview_token"],
                    "resolutions": gap_resolutions,
                },
            )
            assert r_cat4b_reapply.status_code == 200
            assert r_cat4b_reapply.json()["version"] == 5

            # 7. Cleanup strictly removes [B7-FIX-*] records and preserves unrelated trips/accounts.
            soft_clean = await fixtures_mod.cleanup_fixtures(
                config,
                hard_delete=False,
                api_transport=api_transport,
                auth_transport=auth_transport,
            )
            assert len(soft_clean["soft_deleted_fixture_trip_ids"]) == 5
            assert soft_clean["manifest_removed"] is True
            assert not manifest_path.exists()

            # Unrelated alpha trip & unrelated beta trip remain active via API.
            alpha_trips_after = (
                await api_client.get("/api/v1/trips", headers=alpha_headers)
            ).json()["items"]
            assert [t["id"] for t in alpha_trips_after] == [str(unrelated_alpha_trip_id)]

            beta_headers = {"Authorization": f"Bearer {beta_sess.access_token}"}
            beta_trips_after = (await api_client.get("/api/v1/trips", headers=beta_headers)).json()[
                "items"
            ]
            assert [t["id"] for t in beta_trips_after] == [str(unrelated_beta_trip_id)]

            # Hard-delete removes strictly [B7-FIX-*] rows (incl. replaced soft-deleted fixtures),
            # preserving both unrelated trips untouched in PostgreSQL.
            hard_clean = await fixtures_mod.cleanup_fixtures(
                config,
                hard_delete=True,
                api_transport=api_transport,
                auth_transport=auth_transport,
            )
            assert hard_clean["soft_deleted_fixture_trip_ids"] == []
            assert len(hard_clean["hard_deleted_fixture_trip_ids"]) == 10

            async with mig_engine.connect() as conn:
                remaining_titles = [
                    str(r[0])
                    for r in (
                        await conn.execute(text("SELECT title FROM public.trips ORDER BY title"))
                    ).all()
                ]
                assert remaining_titles == [
                    "Other Account Private Trip",
                    "User Personal Kyoto Trip",
                ]

            # Idempotent cleanup when 0 fixtures exist succeeds cleanly.
            noop_clean = await fixtures_mod.cleanup_fixtures(
                config,
                hard_delete=True,
                api_transport=api_transport,
                auth_transport=auth_transport,
            )
            assert noop_clean["soft_deleted_fixture_trip_ids"] == []
            assert noop_clean["hard_deleted_fixture_trip_ids"] == []
            assert noop_clean["api_db_binding"]["verified"] is True
    finally:
        await mig_engine.dispose()
        await _cleanup_all_tables(migrator_db_url)


async def test_b7_fixtures_rejects_mismatched_api_with_zero_api_mutations_and_cleans_probe(
    migrator_db_url: str,
) -> None:
    """Real PG17: mismatched loopback API fails closed with zero API mutations & 0 probe rows."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    fixtures_mod = _load_script_module("b7_fixtures_mismatch_pg", FIXTURES_SCRIPT)
    auth_mod = _load_script_module("dev_auth_stub_mismatch_pg", AUTH_STUB_SCRIPT)

    auth_app, _auth_state = auth_mod.create_dev_auth_stub_app(
        issuer="http://127.0.0.1:8001/auth/v1",
        publishable_key=fixtures_mod.DEFAULT_PUBLISHABLE_KEY,
    )
    auth_transport = httpx.ASGITransport(app=auth_app)

    recorded_api_requests: list[tuple[str, str]] = []

    def _other_db_api_handler(request: httpx.Request) -> httpx.Response:
        recorded_api_requests.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/health/ready":
            return httpx.Response(200, json={"status": "ready"})
        if request.method == "GET" and request.url.path == "/api/v1/account":
            # Simulates another local API wired to a different database (e.g. travel_partner).
            return httpx.Response(
                403,
                json={
                    "code": "FORBIDDEN",
                    "detail": "Account bootstrap is required before accessing this resource.",
                },
            )
        raise AssertionError(
            f"Mutating or unexpected request sent to mismatched API: "
            f"{request.method} {request.url.path}"
        )

    mismatched_api_transport = httpx.MockTransport(_other_db_api_handler)
    config = fixtures_mod.build_validated_config(
        api_url="http://127.0.0.1:8000",
        auth_url="http://127.0.0.1:8001",
        migrator_db_url=migrator_db_url,
        env={},
    )

    mig_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        for fn in (
            fixtures_mod.seed_fixtures,
            fixtures_mod.inspect_fixtures,
            fixtures_mod.commit_competing_edits,
            fixtures_mod.cleanup_fixtures,
        ):
            recorded_api_requests.clear()
            with pytest.raises(RuntimeError, match="API-to-database binding verification failed"):
                await fn(
                    config,
                    api_transport=mismatched_api_transport,
                    auth_transport=auth_transport,
                )
            # Zero POST/PUT/PATCH/DELETE mutations sent to api_url.
            assert recorded_api_requests == [
                ("GET", "/health/ready"),
                ("GET", "/api/v1/account"),
            ]

        # Real PostgreSQL 17 travel_partner_test has ZERO residual probe rows.
        async with mig_engine.connect() as conn:
            acct_cnt = (await conn.execute(text("SELECT COUNT(*) FROM public.accounts"))).scalar()
            sess_cnt = (
                await conn.execute(text("SELECT COUNT(*) FROM public.account_sessions"))
            ).scalar()
            assert acct_cnt == 0
            assert sess_cnt == 0
    finally:
        await mig_engine.dispose()
        await _cleanup_all_tables(migrator_db_url)
