"""Real PostgreSQL 17 + FastAPI + ES256 JWKS integration proof for `scripts/b7_fault_proxy.py`."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from travel_partner.platform.database import create_async_db_engine

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
PROXY_SCRIPT = REPO_ROOT / "backend" / "scripts" / "b7_fault_proxy.py"


def _load_proxy_module() -> Any:
    spec = importlib.util.spec_from_file_location("b7_fault_proxy_int", PROXY_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["b7_fault_proxy_int"] = module
    spec.loader.exec_module(module)
    return module


async def test_b7_fault_proxy_end_to_end_against_real_fastapi_and_postgres_17(
    app_db_url: str,
    migrator_db_url: str,
    tmp_path: Path,
) -> None:
    """Validate all 4 Category 5 proxy phases, 48-row page-50 split, 410 hold, replay & cleanup."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)
    proxy_mod = _load_proxy_module()

    now = datetime(2026, 12, 8, 18, 15, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    phase_file = tmp_path / "proxy_phase.txt"
    phase_file.write_text("PASSTHROUGH\n", encoding="utf-8")

    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )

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
                map_provider="none",
                routing_provider="none",
            )
            upstream_app = create_app(settings, clock=clock)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="b7-proxy-e2e-user",
                session_id="sess-b7-proxy",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            auth_headers = {"Authorization": f"Bearer {tok}"}

            trip_id = uuid4()
            route_id = uuid4()
            plan_id = uuid4()
            budget_id = uuid4()

            async with upstream_app.router.lifespan_context(upstream_app):
                proxy_app, proxy_state = proxy_mod.create_fault_proxy_app(
                    upstream_url="http://127.0.0.1:8010",
                    phase_file=phase_file,
                    filler_count=48,
                    upstream_transport=httpx.ASGITransport(app=upstream_app),
                )
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=proxy_app),
                    base_url="http://127.0.0.1:8000",
                ) as client:
                    await _bootstrap_user(
                        client,
                        token=tok,
                        device_id="b7-proxy-phone",
                        display_name="B7 Proxy User",
                        preferred_currency="JPY",
                    )

                    # Seed baseline Exploring trip + complete CandidateRoute at cursor C0.
                    assert (
                        await _post_cmd(
                            client,
                            tok,
                            op_id="b7p-trip-create",
                            command_type="trip.create",
                            entity_id=trip_id,
                            now=now,
                            payload={
                                "title": "Japan Autumn Loop",
                                "destination_summary": "Tokyo -> Kyoto",
                                "base_currency": "JPY",
                                "expected_travelers": 2,
                            },
                        )
                    ).status_code == 201

                    assert (
                        await _post_cmd(
                            client,
                            tok,
                            op_id="b7p-route-create",
                            command_type="route.create",
                            entity_id=route_id,
                            now=now,
                            payload={
                                "trip_id": str(trip_id),
                                "title": "Route A",
                                "total_days": 4,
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
                                        "stop_key": "s-tyo",
                                        "city_code": "TYO",
                                        "country_code": "JP",
                                        "timezone": "Asia/Tokyo",
                                        "nights": 2,
                                        "estimated_minor": "30000",
                                    },
                                    {
                                        "stop_key": "s-kyo",
                                        "city_code": "KYO",
                                        "country_code": "JP",
                                        "timezone": "Asia/Tokyo",
                                        "nights": 1,
                                        "estimated_minor": "20000",
                                    },
                                ],
                                "transits": [
                                    {
                                        "transit_key": "t-1",
                                        "from_stop_key": "s-tyo",
                                        "to_stop_key": "s-kyo",
                                        "status": "SPECIFIED",
                                        "estimated_minor": "14000",
                                        "estimated_duration_minutes": 140,
                                    }
                                ],
                                "day_budget_contexts": [
                                    [1, "s-tyo"],
                                    [2, "s-tyo"],
                                    [3, "s-kyo"],
                                    [4, "s-kyo"],
                                ],
                            },
                        )
                    ).status_code == 201

                    # Capture baseline cursor C0.
                    r_c0 = await client.get(
                        "/api/v1/sync/changes?protocol_version=2&cursor=v2:0:0&limit=50",
                        headers=auth_headers,
                    )
                    assert r_c0.status_code == 200
                    c0_cursor = r_c0.json()["next_cursor"]
                    assert r_c0.json()["has_more"] is False

                    # Phase 1: SEED_AND_DROP_FINALIZE_ACK -> seeds 48 filler changes + commits
                    # finalize (#49 trip, #50 trip_plan, #51 trip_budget) + returns 503 lost ACK.
                    phase_file.write_text("SEED_AND_DROP_FINALIZE_ACK\n", encoding="utf-8")
                    finalize_op_id = "b7p-finalize-1"
                    finalize_payload = {
                        "candidate_route_id": str(route_id),
                        "plan_id": str(plan_id),
                        "budget_id": str(budget_id),
                        "expected_versions": {"candidate_route_version": 1},
                    }
                    r_fin = await _post_cmd(
                        client,
                        tok,
                        op_id=finalize_op_id,
                        command_type="trip.finalize_route",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        payload=finalize_payload,
                    )
                    assert r_fin.status_code == 503
                    assert r_fin.json()["code"] == "PROXY_INJECTED_LOST_ACK"
                    assert proxy_state.filler_changes_seeded == 48
                    assert proxy_state.finalize_committed is True
                    assert proxy_state.auto_armed_pull_barrier is True
                    assert proxy_state.phase == "HOLD_PAGE_2"
                    assert phase_file.read_text(encoding="utf-8").strip() == "HOLD_PAGE_2"

                    # Automatic client retry BEFORE any manual operator phase switch:
                    # Push retry is held (503), Page 1 (limit=50) ends on trip_plan (#50) with
                    # has_more=true, and Page 2 is immediately blocked with 503.
                    r_early_push = await _post_cmd(
                        client,
                        tok,
                        op_id=finalize_op_id,
                        command_type="trip.finalize_route",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        payload=finalize_payload,
                    )
                    assert r_early_push.status_code == 503
                    assert r_early_push.json()["code"] == "PROXY_INJECTED_LOST_ACK"

                    r_p1 = await client.get(
                        f"/api/v1/sync/changes?protocol_version=2&cursor={c0_cursor}&limit=50",
                        headers=auth_headers,
                    )
                    assert r_p1.status_code == 200
                    p1_data = r_p1.json()
                    assert len(p1_data["changes"]) == 50
                    assert p1_data["has_more"] is True
                    assert p1_data["changes"][-2]["entity_type"] == "trip"
                    assert p1_data["changes"][-1]["entity_type"] == "trip_plan"
                    assert p1_data["changes"][-1]["entity_version"] == 1
                    p1_next_cursor = p1_data["next_cursor"]

                    r_p2 = await client.get(
                        f"/api/v1/sync/changes?protocol_version=2&cursor={p1_next_cursor}&limit=50",
                        headers=auth_headers,
                    )
                    assert r_p2.status_code == 503
                    assert r_p2.json()["code"] == "PROXY_INJECTED_PAGE2_HOLD"

                    # Redundant manual switch to HOLD_PAGE_2 keeps Page 2 barrier locked.
                    phase_file.write_text("HOLD_PAGE_2\n", encoding="utf-8")
                    r_p2_retry = await client.get(
                        f"/api/v1/sync/changes?protocol_version=2&cursor={p1_next_cursor}&limit=50",
                        headers=auth_headers,
                    )
                    assert r_p2_retry.status_code == 503
                    assert r_p2_retry.json()["code"] == "PROXY_INJECTED_PAGE2_HOLD"

                    # Advance watermark strictly past Page 1 cursor (to change #51 trip_budget).
                    async with mig_engine.begin() as conn:
                        s51_row = (
                            await conn.execute(
                                text(
                                    "SELECT commit_xid::text, change_seq "
                                    "FROM public.sync_changes "
                                    "WHERE origin_operation_id = :op "
                                    "  AND entity_type = 'trip_budget'"
                                ),
                                {"op": finalize_op_id},
                            )
                        ).one()
                        s51_seq = int(s51_row[1])
                        upd = await conn.execute(
                            text(
                                "UPDATE public.sync_watermarks "
                                "SET min_retained_xid = ("
                                "  SELECT commit_xid FROM public.sync_changes WHERE change_seq = :s"
                                "), min_retained_seq = :s, updated_at = NOW() "
                                "WHERE id = 1 "
                                "  AND (SELECT commit_xid FROM public.sync_changes "
                                "       WHERE change_seq = :s) "
                                "      < pg_snapshot_xmin(pg_current_snapshot())"
                            ),
                            {"s": s51_seq},
                        )
                        assert upd.rowcount == 1

                    # Phase 3: ALLOW_410_AND_SNAPSHOT_HOLD_PUSH -> 410 -> snapshot 200 ->
                    # catch-up 200 (empty) -> deferred replay POST held with 503.
                    phase_file.write_text("ALLOW_410_AND_SNAPSHOT_HOLD_PUSH\n", encoding="utf-8")
                    r_410 = await client.get(
                        f"/api/v1/sync/changes?protocol_version=2&cursor={p1_next_cursor}&limit=50",
                        headers=auth_headers,
                    )
                    assert r_410.status_code == 410
                    assert r_410.json()["code"] == "SYNC_CURSOR_EXPIRED"

                    r_snap = await client.get(
                        "/api/v1/sync/snapshot?protocol_version=2",
                        headers=auth_headers,
                    )
                    assert r_snap.status_code == 200
                    snap = r_snap.json()
                    assert len(snap["trip_plans"]) == 1
                    assert snap["trip_plans"][0]["plan_revision"] == 1
                    assert len(snap["trip_budgets"]) == 1
                    assert snap["trip_budgets"][0]["version"] == 1

                    r_catchup = await client.get(
                        f"/api/v1/sync/changes?protocol_version=2"
                        f"&cursor={snap['snapshot_cursor']}&limit=50",
                        headers=auth_headers,
                    )
                    assert r_catchup.status_code == 200
                    assert r_catchup.json()["changes"] == []

                    r_held_replay = await _post_cmd(
                        client,
                        tok,
                        op_id=finalize_op_id,
                        command_type="trip.finalize_route",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        payload=finalize_payload,
                    )
                    assert r_held_replay.status_code == 503
                    assert r_held_replay.json()["code"] == "PROXY_INJECTED_DEFERRED_REPLAY_HOLD"

                    # Phase 4: PASSTHROUGH -> idempotent replay 200 + dependent budget edit at v1.
                    phase_file.write_text("PASSTHROUGH\n", encoding="utf-8")
                    r_replay = await _post_cmd(
                        client,
                        tok,
                        op_id=finalize_op_id,
                        command_type="trip.finalize_route",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        payload=finalize_payload,
                    )
                    assert r_replay.status_code == 200
                    assert r_replay.json()["replayed"] is True

                    r_dep = await _post_cmd(
                        client,
                        tok,
                        op_id="b7p-dep-budget-edit",
                        command_type="budget.estimate.upsert",
                        entity_id=budget_id,
                        base_version=1,
                        now=now,
                        payload={
                            "estimate_key": "est-meals",
                            "level": "TRIP_LEVEL",
                            "source_ref_id": str(trip_id),
                            "category": "FOOD",
                            "source_amount_minor": "12000",
                            "source_currency": "JPY",
                            "fx_snapshot": {
                                "snapshot_key": "fx-b7p-jpy-id",
                                "base_currency": "JPY",
                                "quote_currency": "JPY",
                                "rate": "1",
                                "source_type": "PROVIDER_REFERENCE",
                                "source_ref": "identity",
                                "observed_at_utc": now.isoformat(),
                            },
                            "reason": "B7_DEP_EDIT",
                        },
                    )
                    assert r_dep.status_code == 200, r_dep.text
                    assert r_dep.json()["version"] == 2

                    # Cleanup filler trip cleanly via proxy helper endpoint.
                    r_clean = await client.post("/_proxy/cleanup-filler", headers=auth_headers)
                    assert r_clean.status_code == 200
                    assert r_clean.json()["deleted"] is True

                    # Also prove TP_ROUTING_PROVIDER=none returns FALLBACK_HAVERSINE cleanly.
                    r_route = await client.post(
                        "/api/v1/routing/estimate",
                        json={
                            "origin_latitude": 35.6812,
                            "origin_longitude": 139.7671,
                            "destination_latitude": 34.9858,
                            "destination_longitude": 135.7588,
                            "mode": "CAR",
                            "allow_offline_fallback": True,
                        },
                        headers=auth_headers,
                    )
                    assert r_route.status_code == 200, r_route.text
                    assert r_route.json()["provider_status"] == "FALLBACK_HAVERSINE"
    finally:
        await _cleanup_all_tables(migrator_db_url)
        await mig_engine.dispose()
