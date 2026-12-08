"""Real PostgreSQL 17 + PostGIS 3.5 integration tests for R1.1-B4 (Migration 0007, Dedup, RLS)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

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
from travel_partner.modules.places.infrastructure.providers import (
    GeoapifyPlaceSearchAdapter,
    GeoapifyRoutingAdapter,
)
from travel_partner.modules.sync.domain.entities import compute_snapshot_checksum_v2
from travel_partner.platform.database import create_async_db_engine

pytestmark = pytest.mark.integration


async def test_migration_0007_two_x_reversibility_gist_index_and_zero_alembic_diff(
    migrator_db_url: str,
) -> None:
    """Migration 0007 upgrades, downgrades to 0006, and re-upgrades 2x with zero schema diff."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    for _ in range(2):
        down = _run_alembic(migrator_db_url, "downgrade", "20261208_0006")
        assert down.returncode == 0, down.stderr
        up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr

    check = _run_alembic(migrator_db_url, "check")
    assert check.returncode == 0, f"Unexpected autogenerate diff:\n{check.stdout}\n{check.stderr}"

    engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        async with engine.connect() as conn:
            gist_def = await conn.scalar(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE schemaname = 'public' "
                    "AND tablename = 'places' "
                    "AND indexname = 'ix_places_location_gist'"
                )
            )
            assert isinstance(gist_def, str)
            assert "USING gist" in gist_def

            rls_rows = (
                await conn.execute(
                    text(
                        "SELECT relname, relrowsecurity FROM pg_class "
                        "WHERE relname IN ('places', 'trip_wishlist_items') "
                        "AND relnamespace = 'public'::regnamespace "
                        "ORDER BY relname"
                    )
                )
            ).all()
            assert [(r[0], bool(r[1])) for r in rls_rows] == [
                ("places", True),
                ("trip_wishlist_items", True),
            ]
    finally:
        await engine.dispose()


async def test_postgis_100m_dedup_ewkb_and_tp_app_private_unverified_rls_isolation(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Verify PostGIS ST_DWithin(100m), EWKB round-trip, private Unverified RLS, and grants."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 9, 13, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    upstream_calls = {"search": 0}
    secret_key = "pg-geoapify-secret-555"

    def _geoapify_mock(request: httpx.Request) -> httpx.Response:
        upstream_calls["search"] += 1
        assert request.url.params.get("apiKey") == secret_key
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "properties": {
                            "place_id": "geo-pg-hanoi-pho",
                            "name": "Phở Thìn Bờ Hồ",
                            "city": "Hà Nội",
                            "country_code": "vn",
                            "formatted": "61 Đinh Tiên Hoàng, Hoàn Kiếm, Hà Nội",
                            "result_type": "catering.restaurant",
                            "lat": 21.02452,
                            "lon": 105.85422,
                            "timezone": {"name": "Asia/Ho_Chi_Minh"},
                        }
                    }
                ]
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_geoapify_mock))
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
            app = create_app(
                settings,
                clock=clock,
                place_provider=GeoapifyPlaceSearchAdapter(
                    http_client=mock_http,
                    api_key=secret_key,
                    clock=clock,
                ),
                routing_provider=GeoapifyRoutingAdapter(
                    http_client=mock_http,
                    api_key=secret_key,
                    clock=clock,
                ),
            )
            tok_a = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b4-user-a",
                session_id="sess-pg-b4-a",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            tok_b = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b4-user-b",
                session_id="sess-pg-b4-b",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            trip_a = uuid4()
            trip_b = uuid4()
            place_a1 = uuid4()
            place_a_far = uuid4()
            place_a_override = uuid4()
            place_provider_id = uuid4()
            wl_a1 = uuid4()
            wl_a2 = uuid4()

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client,
                    token=tok_a,
                    device_id="dev-pg-b4-a",
                    display_name="Owner A",
                    preferred_currency="VND",
                )
                await _bootstrap_user(
                    client,
                    token=tok_b,
                    device_id="dev-pg-b4-b",
                    display_name="Owner B",
                    preferred_currency="VND",
                )
                assert (
                    await _post_cmd(
                        client,
                        tok_a,
                        op_id="pg-b4-trip-a",
                        command_type="trip.create",
                        entity_id=trip_a,
                        now=now,
                        payload={
                            "title": "Hanoi Food Tour",
                            "destination_summary": "Hà Nội",
                            "start_timezone": "Asia/Ho_Chi_Minh",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok_b,
                        op_id="pg-b4-trip-b",
                        command_type="trip.create",
                        entity_id=trip_b,
                        now=now,
                        payload={
                            "title": "User B Hanoi",
                            "destination_summary": "Hà Nội",
                            "start_timezone": "Asia/Ho_Chi_Minh",
                        },
                    )
                ).status_code == 201

                # 1. Owner A creates private Unverified manual place (binary EWKB Point, 4326).
                p1 = await _post_cmd(
                    client,
                    tok_a,
                    op_id="pg-b4-p1",
                    command_type="place.create_manual",
                    entity_id=place_a1,
                    now=now,
                    payload={
                        "trip_id": str(trip_a),
                        "display_name": "Phở Thìn Bờ Hồ",
                        "city": "Hà Nội",
                        "country_code": "VN",
                        "latitude": 21.024500,
                        "longitude": 105.854200,
                    },
                )
                assert p1.status_code == 201, p1.text

                # 2. ~44.5m away with diacritics stripped -> PostGIS ST_DWithin blocks with 422.
                p_dup = await _post_cmd(
                    client,
                    tok_a,
                    op_id="pg-b4-pdup",
                    command_type="place.create_manual",
                    entity_id=place_a_override,
                    now=now,
                    payload={
                        "trip_id": str(trip_a),
                        "display_name": "Pho Thin Bo Ho",
                        "city": "Ha Noi",
                        "country_code": "VN",
                        "latitude": 21.024900,
                        "longitude": 105.854200,
                    },
                )
                assert p_dup.status_code == 422, p_dup.text
                assert "DUPLICATE_PLACE_DETECTED" in p_dup.json()["blocking_reasons"]
                cand = p_dup.json()["duplicate_candidates"][0]
                assert cand["place_id"] == str(place_a1)
                assert 40.0 <= cand["distance_meters"] <= 50.0

                # 3. ~160m away -> outside PostGIS ST_DWithin(100m), succeeds cleanly!
                p_far = await _post_cmd(
                    client,
                    tok_a,
                    op_id="pg-b4-pfar",
                    command_type="place.create_manual",
                    entity_id=place_a_far,
                    now=now,
                    payload={
                        "trip_id": str(trip_a),
                        "display_name": "Pho Thin Bo Ho",
                        "city": "Ha Noi",
                        "country_code": "VN",
                        "latitude": 21.025950,
                        "longitude": 105.854200,
                    },
                )
                assert p_far.status_code == 201, p_far.text

                # 4. Explicit override at 44.5m succeeds.
                p_ov = await _post_cmd(
                    client,
                    tok_a,
                    op_id="pg-b4-pov",
                    command_type="place.create_manual",
                    entity_id=place_a_override,
                    now=now,
                    payload={
                        "trip_id": str(trip_a),
                        "display_name": "Pho Thin Bo Ho",
                        "city": "Ha Noi",
                        "country_code": "VN",
                        "latitude": 21.024900,
                        "longitude": 105.854200,
                        "confirm_duplicate_override": True,
                    },
                )
                assert p_ov.status_code == 201, p_ov.text

                # 5. User B cannot see User A's private Unverified place in search or wishlist.
                # Search hits Geoapify once, persists to real public.map_provider_cache, and flags
                # Owner A's duplicate (< 10m away) ONLY for Owner A!
                sa = await client.get(
                    "/api/v1/places/search",
                    params={"q": "Phở Thìn", "near_lat": 21.0245, "near_lon": 105.8542},
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert sa.status_code == 200, sa.text
                assert sa.json()["cache_hit"] is False
                assert len(sa.json()["items"][0]["duplicate_matches"]) >= 1
                assert upstream_calls["search"] == 1

                # Owner B runs same search -> hits non-PII Postgres cache (zero 2nd HTTP call!)
                # AND sees ZERO duplicate_matches from Owner A's private Unverified places!
                sb = await client.get(
                    "/api/v1/places/search",
                    params={"q": "Phở Thìn", "near_lat": 21.0245, "near_lon": 105.8542},
                    headers={"Authorization": f"Bearer {tok_b}"},
                )
                assert sb.status_code == 200, sb.text
                assert sb.json()["cache_hit"] is True
                assert sb.json()["items"][0]["duplicate_matches"] == []
                assert upstream_calls["search"] == 1

                # Owner B trying to attach Owner A's place_id gets 404 NOT_FOUND under tp_app RLS.
                b_steal = await _post_cmd(
                    client,
                    tok_b,
                    op_id="pg-b4-b-steal",
                    command_type="wishlist.upsert",
                    entity_id=uuid4(),
                    now=now,
                    payload={"trip_id": str(trip_b), "place_id": str(place_a1)},
                )
                assert b_steal.status_code == 404

                # Owner B creating a manual place at exact same coords succeeds (zero leak).
                b_same = await _post_cmd(
                    client,
                    tok_b,
                    op_id="pg-b4-b-same",
                    command_type="place.create_manual",
                    entity_id=uuid4(),
                    now=now,
                    payload={
                        "trip_id": str(trip_b),
                        "display_name": "Phở Thìn Bờ Hồ",
                        "city": "Hà Nội",
                        "country_code": "VN",
                        "latitude": 21.024500,
                        "longitude": 105.854200,
                    },
                )
                assert b_same.status_code == 201

                # 6. Owner A adds wishlist items, overrides hours, removes one, checks v2 JCS.
                assert (
                    await _post_cmd(
                        client,
                        tok_a,
                        op_id="pg-b4-wl1",
                        command_type="wishlist.upsert",
                        entity_id=wl_a1,
                        now=now,
                        payload={
                            "trip_id": str(trip_a),
                            "place_id": str(place_a1),
                            "priority": "MUST_GO",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok_a,
                        op_id="pg-b4-wl2",
                        command_type="wishlist.upsert",
                        entity_id=wl_a2,
                        now=now,
                        payload={
                            "trip_id": str(trip_a),
                            "place_id": str(place_provider_id),
                            "priority": "BACKUP",
                            "place_snapshot": {
                                "display_name": "Hoan Kiem Lake",
                                "city": "Hà Nội",
                                "country_code": "VN",
                                "iana_timezone": "Asia/Ho_Chi_Minh",
                                "latitude": 21.0287,
                                "longitude": 105.8523,
                                "source_type": "PROVIDER_GEOAPIFY",
                                "source_ref": "geo:hoan-kiem",
                                "attribution_text": (
                                    "Powered by Geoapify | © OpenStreetMap contributors"
                                ),
                            },
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok_a,
                        op_id="pg-b4-wl1-ov",
                        command_type="wishlist.override_hours",
                        entity_id=wl_a1,
                        base_version=1,
                        now=now,
                        payload={"opening_hours_override": {"is_24_7": True}},
                    )
                ).status_code == 200
                assert (
                    await _post_cmd(
                        client,
                        tok_a,
                        op_id="pg-b4-wl2-rm",
                        command_type="wishlist.remove",
                        entity_id=wl_a2,
                        base_version=1,
                        now=now,
                        payload={},
                    )
                ).status_code == 200

                snap_a = (
                    await client.get(
                        "/api/v1/sync/snapshot",
                        params={"protocol_version": 2},
                        headers={"Authorization": f"Bearer {tok_a}"},
                    )
                ).json()
                assert len(snap_a["places"]) == 4
                assert [w["id"] for w in snap_a["wishlist_items"]] == [str(wl_a1)]
                assert [t["id"] for t in snap_a["wishlist_item_tombstones"]] == [str(wl_a2)]
                assert snap_a["checksum_sha256"] == compute_snapshot_checksum_v2(
                    snapshot_cursor=snap_a["snapshot_cursor"],
                    authorized_scopes=snap_a["authorized_scopes"],
                    items=snap_a["items"],
                    tombstones=snap_a["tombstones"],
                    candidate_routes=snap_a["candidate_routes"],
                    candidate_route_tombstones=snap_a["candidate_route_tombstones"],
                    trip_plans=snap_a["trip_plans"],
                    trip_budgets=snap_a["trip_budgets"],
                    places=snap_a["places"],
                    wishlist_items=snap_a["wishlist_items"],
                    wishlist_item_tombstones=snap_a["wishlist_item_tombstones"],
                )

                changes_a = (
                    await client.get(
                        "/api/v1/sync/changes",
                        params={"protocol_version": 2, "cursor": "v2:0:0"},
                        headers={"Authorization": f"Bearer {tok_a}"},
                    )
                ).json()
                entity_types_seen = {ch["entity_type"] for ch in changes_a["changes"]}
                assert {"trip", "place", "wishlist_item"} <= entity_types_seen

        # 7. Verify direct tp_app DB fail-closed RLS and least-privilege grants.
        app_engine = create_async_db_engine(
            app_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
        )
        try:
            async with app_engine.connect() as conn:
                # Unset app.account_id sees 0 rows in RLS-protected places & wishlist tables.
                assert await conn.scalar(text("SELECT count(*) FROM public.places")) == 0
                assert (
                    await conn.scalar(text("SELECT count(*) FROM public.trip_wishlist_items")) == 0
                )
                # Non-PII map_provider_cache is readable and cached entry exists.
                assert (
                    await conn.scalar(text("SELECT count(*) FROM public.map_provider_cache")) >= 1
                )

            # DELETE is strictly denied on places and trip_wishlist_items for tp_app.
            for protected in ("places", "trip_wishlist_items"):
                with pytest.raises(ProgrammingError) as exc_info:
                    async with app_engine.begin() as conn:
                        await conn.execute(text(f"DELETE FROM public.{protected}"))  # noqa: S608
                assert isinstance(exc_info.value.orig, psycopg.errors.InsufficientPrivilege)

            # DELETE is permitted on non-PII map_provider_cache for TTL pruning.
            async with app_engine.begin() as conn:
                await conn.execute(text("DELETE FROM public.map_provider_cache"))
        finally:
            await app_engine.dispose()
    finally:
        await mock_http.aclose()
        await _cleanup_all_tables(migrator_db_url)


async def test_postgres_tyo_locality_matching_ac03_9_and_disabled_routing_policy(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Real PostgreSQL 17 regression for TYO<->Tokyo, AC-03.9 validation, and disabled routing."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 9, 14, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            # Default map/routing providers are `none` (Disabled).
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
            app = create_app(settings, clock=clock)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b4-p2-user",
                session_id="sess-pg-b4-p2",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            trip_id = uuid4()
            route_id = uuid4()
            tower_id = uuid4()
            nikko_id = uuid4()
            wl_tower_id = uuid4()
            wl_nikko_id = uuid4()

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
                    device_id="dev-pg-b4-p2",
                    display_name="P2 Verifier",
                    preferred_currency="JPY",
                )
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-p2-trip",
                        command_type="trip.create",
                        entity_id=trip_id,
                        now=now,
                        payload={"title": "TYO Plan", "destination_summary": "TYO"},
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-p2-route",
                        command_type="route.create",
                        entity_id=route_id,
                        now=now,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "TYO Only",
                            "total_days": 3,
                            "expected_travelers": 1,
                            "main_stops": [
                                {
                                    "stop_key": "s-tyo",
                                    "city_code": "TYO",
                                    "country_code": "JP",
                                    "timezone": "Asia/Tokyo",
                                    "nights": 2,
                                    "estimated_minor": "25000",
                                }
                            ],
                            "transits": [],
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-p2-start",
                        command_type="trip.start_known_route",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        payload={"candidate_route_id": str(route_id)},
                    )
                ).status_code == 200
                plan = (
                    await client.get(
                        f"/api/v1/trips/{trip_id}/plan",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()
                tyo_leg_key = plan["legs"][0]["leg_key"]

                # P2 #1: Tokyo Tower (city="Tokyo") inherits Asia/Tokyo from TYO leg & filters.
                tower_cmd = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-p2-tower",
                    command_type="place.create_manual",
                    entity_id=tower_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "display_name": "Tokyo Tower",
                        "city": "Tokyo",
                        "country_code": "JP",
                        "latitude": 35.6586,
                        "longitude": 139.7454,
                    },
                )
                assert tower_cmd.status_code == 201, tower_cmd.text
                assert (
                    tower_cmd.json()["affected_entities"][0]["snapshot"]["iana_timezone"]
                    == "Asia/Tokyo"
                )
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-p2-wl-tower",
                        command_type="wishlist.upsert",
                        entity_id=wl_tower_id,
                        now=now,
                        payload={
                            "trip_id": str(trip_id),
                            "place_id": str(tower_id),
                            "leg_assignments": {tyo_leg_key: "SCHEDULED"},
                        },
                    )
                ).status_code == 201

                leg_wl = await client.get(
                    f"/api/v1/trips/{trip_id}/wishlist",
                    params={"leg_id": tyo_leg_key},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert leg_wl.status_code == 200
                assert [i["place_id"] for i in leg_wl.json()["items"]] == [str(tower_id)]

                # P2 #2: Nikko Place rejected when scheduled onto TYO leg; allowed unscheduled.
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-p2-nikko",
                        command_type="place.create_manual",
                        entity_id=nikko_id,
                        now=now,
                        payload={
                            "trip_id": str(trip_id),
                            "display_name": "Toshogu Shrine",
                            "city": "Nikko",
                            "country_code": "JP",
                        },
                    )
                ).status_code == 201
                nikko_bad = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-p2-nikko-bad",
                    command_type="wishlist.upsert",
                    entity_id=wl_nikko_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "place_id": str(nikko_id),
                        "leg_assignments": {tyo_leg_key: "SCHEDULED"},
                    },
                )
                assert nikko_bad.status_code == 422
                assert "DAY_TRIP_DESTINATION_REQUIRED" in nikko_bad.json()["blocking_reasons"]
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-p2-nikko-ok",
                        command_type="wishlist.upsert",
                        entity_id=wl_nikko_id,
                        now=now,
                        payload={"trip_id": str(trip_id), "place_id": str(nikko_id)},
                    )
                ).status_code == 201

                # P2 #3: Disabled routing provider + CAR + allow_offline_fallback=false -> 503.
                dis_strict = await client.post(
                    "/api/v1/routing/estimate",
                    json={
                        "origin_latitude": 35.6812,
                        "origin_longitude": 139.7671,
                        "destination_latitude": 35.6586,
                        "destination_longitude": 139.7454,
                        "mode": "CAR",
                        "allow_offline_fallback": False,
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert dis_strict.status_code == 503
                assert dis_strict.json()["code"] == "PROVIDER_UNAVAILABLE"
                assert dis_strict.json()["provider_status"] == "DISABLED"
    finally:
        await _cleanup_all_tables(migrator_db_url)
