"""Fast API tests for R1.1-B4 Places, 100m Dedup, ADR-008 Adapters, and Shared City Wishlist."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx

from tests.api.test_accounts_api import _InMemoryAccountsStore, _InMemoryAccountsUoWFactory
from tests.api.test_r1_1_explore_plan_budget_api import _make_token, _post_cmd
from tests.api.test_trips_and_sync_api import (
    _InMemoryIdempotencyCoordinator,
    _InMemorySyncStore,
    _InMemorySyncUoWFactory,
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
from travel_partner.modules.places.application.ports import (
    PlaceSearchProvider,
    RoutingEstimatorProvider,
)
from travel_partner.modules.places.application.resilience import (
    AccountRateLimiter,
    DailyQuotaGuard,
    MapCircuitBreaker,
)
from travel_partner.modules.places.application.service import PlacesService
from travel_partner.modules.places.infrastructure.providers import (
    DisabledPlaceSearchAdapter,
    DisabledRoutingAdapter,
    GeoapifyPlaceSearchAdapter,
    GeoapifyRoutingAdapter,
    NominatimPlaceSearchAdapter,
    OpenRouteServiceRoutingAdapter,
    PhotonPlaceSearchAdapter,
)
from travel_partner.modules.sync.application.service import SyncService
from travel_partner.modules.sync.domain.entities import compute_snapshot_checksum_v2
from travel_partner.modules.trips.application.service import TripsService
from travel_partner.platform.metrics import ApiMetrics


async def _bootstrap(
    client: httpx.AsyncClient,
    token: str,
    *,
    device_id: str,
) -> None:
    resp = await client.post(
        "/api/v1/account/bootstrap",
        json={
            "display_name": "Traveler",
            "preferred_locale": "en",
            "preferred_currency": "VND",
            "home_timezone": "Asia/Ho_Chi_Minh",
            "device_id": device_id,
            "device_label": "Test Device",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code in {200, 201}, resp.text


def _build_b4_app(
    *,
    issuer: str,
    jwks_url: str,
    clock: FixedClock,
    place_provider: PlaceSearchProvider | None = None,
    routing_provider: RoutingEstimatorProvider | None = None,
    circuit_breaker: MapCircuitBreaker | None = None,
    quota_guard: DailyQuotaGuard | None = None,
    rate_limiter: AccountRateLimiter | None = None,
) -> tuple[Any, _InMemorySyncStore, ApiMetrics]:
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()
    metrics = ApiMetrics()

    places_service = PlacesService(
        uow_factory=uow_factory,
        authorizer=authorizer,
        clock=clock,
        place_provider=(
            place_provider if place_provider is not None else DisabledPlaceSearchAdapter()
        ),
        routing_provider=(
            routing_provider if routing_provider is not None else DisabledRoutingAdapter()
        ),
        circuit_breaker=circuit_breaker,
        quota_guard=quota_guard,
        rate_limiter=rate_limiter,
        metrics=metrics,
    )
    settings = load_app_settings(
        env_file=None,
        auth_enabled=True,
        auth_issuer=issuer,
        auth_audience=("authenticated",),
        auth_jwks_url=jwks_url,
        auth_algorithms=(AuthAlgorithm.ES256,),
    )
    app = create_app(
        settings,
        clock=clock,
        accounts_service=AccountsService(
            uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
            authorizer=authorizer,
            clock=clock,
        ),
        trips_service=TripsService(uow_factory=uow_factory, authorizer=authorizer),
        sync_service=SyncService(
            uow_factory=uow_factory,
            idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, uow_factory),
            authorizer=authorizer,
            clock=clock,
        ),
        exploration_service=ExplorationService(uow_factory=uow_factory, authorizer=authorizer),
        itinerary_service=ItineraryService(uow_factory=uow_factory, authorizer=authorizer),
        finance_service=FinanceService(uow_factory=uow_factory, authorizer=authorizer),
        places_service=places_service,
        metrics=metrics,
    )
    return app, sync_store, metrics


async def test_geoapify_photon_nominatim_and_ors_adapters_with_cache_and_metrics() -> None:
    now = datetime(2026, 12, 9, 9, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    geoapify_calls = {"search": 0, "reverse": 0, "route": 0}
    secret_key = "geoapify-live-secret-do-not-leak-999"

    def _geoapify_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("apiKey") == secret_key
        if request.url.path.endswith("/autocomplete"):
            geoapify_calls["search"] += 1
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "properties": {
                                "place_id": "geo-hanoi-pho-thin",
                                "name": "Phở Thìn Bờ Hồ",
                                "city": "Hà Nội",
                                "country_code": "vn",
                                "formatted": "61 Đinh Tiên Hoàng, Hoàn Kiếm, Hà Nội",
                                "result_type": "catering.restaurant",
                                "lat": 21.0285,
                                "lon": 105.8542,
                                "timezone": {"name": "Asia/Ho_Chi_Minh"},
                            }
                        }
                    ]
                },
            )
        if request.url.path.endswith("/reverse"):
            geoapify_calls["reverse"] += 1
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "properties": {
                                "place_id": "geo-hanoi-reverse-1",
                                "name": "Hồ Hoàn Kiếm",
                                "city": "Hà Nội",
                                "country_code": "vn",
                                "formatted": "Hoàn Kiếm, Hà Nội, Việt Nam",
                                "result_type": "tourism.attraction",
                                "lat": 21.0287,
                                "lon": 105.8523,
                                "timezone": {"name": "Asia/Ho_Chi_Minh"},
                            }
                        }
                    ]
                },
            )
        geoapify_calls["route"] += 1
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "geometry": {"type": "LineString", "coordinates": [[105.85, 21.02]]},
                        "properties": {"distance": 145_200, "time": 7_810},
                    }
                ]
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_geoapify_handler))
    try:
        with _running_ec_jwks() as (jwks, priv):
            app, _store, _metrics = _build_b4_app(
                issuer=jwks.issuer,
                jwks_url=jwks.jwks_url,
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
            tok = _make_token(
                priv, issuer=jwks.issuer, sub="b4-user-1", now=now, session_id="sess-b4-1"
            )
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap(client, tok, device_id="dev-b4-1")

                # 1. Place search hits Geoapify, returns Vietnamese Unicode + attribution.
                s1 = await client.get(
                    "/api/v1/places/search",
                    params={
                        "q": "Phở Thìn",
                        "near_lat": 21.0285,
                        "near_lon": 105.8542,
                        "country_bias": "VN",
                        "language": "vi",
                        "limit": 5,
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert s1.status_code == 200, s1.text
                b1 = s1.json()
                assert b1["provider_status"] == "OK"
                assert b1["cache_hit"] is False
                assert b1["manual_fallback_available"] is True
                assert "Geoapify" in b1["attribution_text"]
                assert len(b1["items"]) == 1
                assert b1["items"][0]["candidate"]["display_name"] == "Phở Thìn Bờ Hồ"
                assert b1["items"][0]["candidate"]["iana_timezone"] == "Asia/Ho_Chi_Minh"
                assert geoapify_calls["search"] == 1

                # 2. Second equivalent search hits 24h non-PII cache (zero upstream call).
                s2 = await client.get(
                    "/api/v1/places/search",
                    params={
                        "q": "  phở thìn  ",
                        "near_lat": 21.02851,
                        "near_lon": 105.85421,
                        "country_bias": "vn",
                        "language": "VI",
                        "limit": 5,
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert s2.status_code == 200
                assert s2.json()["provider_status"] == "CACHED"
                assert s2.json()["cache_hit"] is True
                assert geoapify_calls["search"] == 1

                # 3. Reverse geocode + cache hit.
                r1 = await client.post(
                    "/api/v1/places/reverse",
                    json={"latitude": 21.0287, "longitude": 105.8523, "language": "vi"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r1.status_code == 200, r1.text
                assert r1.json()["candidate"]["display_name"] == "Hồ Hoàn Kiếm"
                assert r1.json()["cache_hit"] is False
                r2 = await client.post(
                    "/api/v1/places/reverse",
                    json={"latitude": 21.028701, "longitude": 105.852301, "language": "vi"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r2.status_code == 200
                assert r2.json()["cache_hit"] is True
                assert geoapify_calls["reverse"] == 1

                # 4. Road routing returns numeric distance_km + duration_minutes (no geometry).
                rt1 = await client.post(
                    "/api/v1/routing/estimate",
                    json={
                        "origin_latitude": 21.0285,
                        "origin_longitude": 105.8542,
                        "destination_latitude": 20.8449,
                        "destination_longitude": 106.6881,
                        "mode": "CAR",
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert rt1.status_code == 200, rt1.text
                est = rt1.json()["estimate"]
                assert est["distance_km"] == 145.2
                assert est["duration_minutes"] == 131
                assert est["source_type"] == "PROVIDER_GEOAPIFY"
                assert est["is_fallback"] is False
                assert "geometry" not in est
                assert "coordinates" not in rt1.text

                # Second routing call hits 7d cache.
                rt2 = await client.post(
                    "/api/v1/routing/estimate",
                    json={
                        "origin_latitude": 21.02851,
                        "origin_longitude": 105.85421,
                        "destination_latitude": 20.84491,
                        "destination_longitude": 106.68811,
                        "mode": "CAR",
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert rt2.status_code == 200
                assert rt2.json()["cache_hit"] is True
                assert geoapify_calls["route"] == 1

                # Non-road mode (PLANE) uses calibrated Haversine without hitting road routing API.
                plane = await client.post(
                    "/api/v1/routing/estimate",
                    json={
                        "origin_latitude": 21.0285,
                        "origin_longitude": 105.8542,
                        "destination_latitude": 10.7769,
                        "destination_longitude": 106.7009,
                        "mode": "PLANE",
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert plane.status_code == 200
                assert plane.json()["estimate"]["source_type"] == "HAVERSINE_OFFLINE"
                assert plane.json()["estimate"]["is_fallback"] is False
                assert geoapify_calls["route"] == 1

                # Prometheus metrics include all three ADR-008 map provider counters.
                metrics_resp = await client.get("/metrics")
                assert metrics_resp.status_code == 200
                body = metrics_resp.text
                assert "tp_map_provider_requests_total" in body
                assert "tp_map_provider_cache_hits_total" in body
                assert secret_key not in body
    finally:
        await mock_http.aclose()

    # Verify Photon, Nominatim (User-Agent + retry on connect reset), and ORS adapters directly.
    seen_ua: list[str] = []
    nom_attempts = {"count": 0}

    def _aux_handler(request: httpx.Request) -> httpx.Response:
        if "photon.komoot.io" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "geometry": {"coordinates": [135.7681, 35.0116]},
                            "properties": {
                                "name": "京都市",
                                "city": "京都市",
                                "countrycode": "jp",
                                "osm_type": "R",
                                "osm_id": 357794,
                            },
                        }
                    ]
                },
            )
        if "nominatim.openstreetmap.org" in str(request.url):
            seen_ua.append(request.headers.get("user-agent", ""))
            nom_attempts["count"] += 1
            if nom_attempts["count"] == 1:
                raise httpx.ConnectError("transient reset")
            return httpx.Response(
                200,
                json=[
                    {
                        "place_id": 9988,
                        "name": "Chợ Bến Thành",
                        "display_name": "Chợ Bến Thành, Quận 1, TP.HCM",
                        "lat": "10.7725",
                        "lon": "106.6980",
                        "type": "marketplace",
                        "address": {"city": "Hồ Chí Minh", "country_code": "vn"},
                    }
                ],
            )
        # OpenRouteService directions
        assert request.headers.get("authorization") == "ors-secret-token"
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "properties": {"summary": {"distance": 24_500.0, "duration": 1_850.0}},
                    }
                ]
            },
        )

    aux_http = httpx.AsyncClient(transport=httpx.MockTransport(_aux_handler))
    try:
        photon = PhotonPlaceSearchAdapter(http_client=aux_http, clock=clock)
        p_res = await photon.search_places("京都市")
        assert len(p_res) == 1
        assert p_res[0].display_name == "京都市"
        assert p_res[0].source_type == "PROVIDER_PHOTON"

        nom = NominatimPlaceSearchAdapter(
            http_client=aux_http,
            clock=clock,
            user_agent="TravelPartnerTest/1.0",
            min_interval_seconds=0.0,
        )
        n_res = await nom.search_places("Chợ Bến Thành")
        assert nom_attempts["count"] == 2  # Retried once on ConnectError!
        assert seen_ua == ["TravelPartnerTest/1.0", "TravelPartnerTest/1.0"]
        assert n_res[0].source_type == "PROVIDER_NOMINATIM"

        ors = OpenRouteServiceRoutingAdapter(
            http_client=aux_http, api_key="ors-secret-token", clock=clock
        )
        from travel_partner.modules.places.domain.entities import GeoPoint

        o_res = await ors.estimate_route(
            GeoPoint(10.77, 106.69), GeoPoint(10.82, 106.62), mode="CAR"
        )
        assert o_res is not None
        assert o_res.source_type == "PROVIDER_ORS"
        assert o_res.distance_km == 24.5
        assert o_res.duration_minutes == 31
    finally:
        await aux_http.aclose()


async def test_provider_429_5xx_timeout_circuit_breaker_fallback_and_zero_key_leakage() -> None:
    now = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    secret_key = "geoapify-ultra-secret-token-777"
    mode_state: dict[str, Any] = {"behavior": "429", "calls": 0}

    def _failing_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        mode_state["calls"] += 1
        if mode_state["behavior"] == "429":
            return httpx.Response(
                429,
                headers={"Retry-After": "45"},
                json={"message": f"rate limited for {secret_key}"},
            )
        if mode_state["behavior"] == "500":
            return httpx.Response(503, text=f"upstream boom {secret_key}")
        raise httpx.ReadTimeout(f"timeout reaching https://api.geoapify.com?apiKey={secret_key}")

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_failing_handler))
    try:
        with _running_ec_jwks() as (jwks, priv):
            cb = MapCircuitBreaker(failure_threshold=2, cooldown_seconds=60)
            app, _store, _metrics = _build_b4_app(
                issuer=jwks.issuer,
                jwks_url=jwks.jwks_url,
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
                circuit_breaker=cb,
                rate_limiter=AccountRateLimiter(max_requests=20, window_seconds=60),
            )
            tok = _make_token(
                priv, issuer=jwks.issuer, sub="b4-cb-user", now=now, session_id="sess-b4-cb"
            )
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap(client, tok, device_id="dev-b4-cb")

                # 1. Upstream 429 opens circuit, returns 503 PROVIDER_UNAVAILABLE, leaks nothing.
                r_429 = await client.get(
                    "/api/v1/places/search",
                    params={"q": "Da Nang"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_429.status_code == 503
                assert r_429.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
                assert r_429.headers.get("retry-after") == "45"
                assert r_429.json()["code"] == "PROVIDER_UNAVAILABLE"
                assert r_429.json()["provider_status"] == "UPSTREAM_RATE_LIMITED"
                assert r_429.json()["retry_after_seconds"] == 45
                assert secret_key not in r_429.text
                assert "api.geoapify.com" not in r_429.text
                assert mode_state["calls"] == 1

                # 2. Next call short-circuits via CIRCUIT_OPEN without hitting upstream transport!
                r_open = await client.get(
                    "/api/v1/places/search",
                    params={"q": "Hoi An"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_open.status_code == 503
                assert r_open.json()["provider_status"] == "CIRCUIT_OPEN"
                assert mode_state["calls"] == 1  # Zero extra upstream HTTP call!

                # 3. Routing while circuit is open degrades automatically to HAVERSINE_OFFLINE!
                r_fb = await client.post(
                    "/api/v1/routing/estimate",
                    json={
                        "origin_latitude": 16.0544,
                        "origin_longitude": 108.2022,
                        "destination_latitude": 15.8801,
                        "destination_longitude": 108.3380,
                        "mode": "CAR",
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_fb.status_code == 200
                assert r_fb.json()["provider_status"] == "FALLBACK_HAVERSINE"
                assert r_fb.json()["estimate"]["source_type"] == "HAVERSINE_OFFLINE"
                assert r_fb.json()["estimate"]["is_fallback"] is True
                assert mode_state["calls"] == 1

                # 4. With allow_offline_fallback=False, routing returns 503 PROVIDER_UNAVAILABLE.
                r_strict = await client.post(
                    "/api/v1/routing/estimate",
                    json={
                        "origin_latitude": 16.0544,
                        "origin_longitude": 108.2022,
                        "destination_latitude": 15.8801,
                        "destination_longitude": 108.3380,
                        "mode": "CAR",
                        "allow_offline_fallback": False,
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_strict.status_code == 503
                assert r_strict.json()["code"] == "PROVIDER_UNAVAILABLE"

                # 5. Reset circuit and test 5xx + timeout with zero key leakage.
                cb.reset()
                mode_state["behavior"] = "500"
                r_500 = await client.post(
                    "/api/v1/places/reverse",
                    json={"latitude": 16.0544, "longitude": 108.2022},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_500.status_code == 503
                assert r_500.json()["provider_status"] == "UPSTREAM_UNAVAILABLE"
                assert secret_key not in r_500.text

                mode_state["behavior"] = "timeout"
                r_to = await client.post(
                    "/api/v1/places/reverse",
                    json={"latitude": 16.0544, "longitude": 108.2022},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_to.status_code == 503
                assert secret_key not in r_to.text
                assert "api.geoapify.com" not in r_to.text

                # Prometheus error counter tracks upstream errors & circuit_open.
                m_text = (await client.get("/metrics")).text
                assert "tp_map_provider_errors_total" in m_text
                assert 'reason="circuit_open"' in m_text
                assert 'reason="timeout"' in m_text
    finally:
        await mock_http.aclose()


async def test_disabled_provider_rate_limit_and_places_scope_enforcement() -> None:
    now = datetime(2026, 12, 9, 11, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks, priv):
        app, _store, _metrics = _build_b4_app(
            issuer=jwks.issuer,
            jwks_url=jwks.jwks_url,
            clock=clock,
            place_provider=DisabledPlaceSearchAdapter(),
            routing_provider=DisabledRoutingAdapter(),
            rate_limiter=AccountRateLimiter(max_requests=2, window_seconds=60),
        )
        full_tok = _make_token(
            priv, issuer=jwks.issuer, sub="b4-scope-u", now=now, session_id="sess-scope-1"
        )
        trips_only_tok = _make_token(
            priv,
            issuer=jwks.issuer,
            sub="b4-scope-u",
            now=now,
            session_id="sess-scope-1",
            scope="trips:read trips:write",
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            await _bootstrap(client, full_tok, device_id="dev-scope-1")
            trip_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    full_tok,
                    op_id="op-sc-trip",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={"title": "Scope Trip", "destination_summary": "Tokyo"},
                )
            ).status_code == 201

            # Token lacking places:read / places:write fails closed with 403 FORBIDDEN.
            assert (
                await client.get(
                    "/api/v1/places/search",
                    params={"q": "Tokyo"},
                    headers={"Authorization": f"Bearer {trips_only_tok}"},
                )
            ).status_code == 403
            assert (
                await client.get(
                    f"/api/v1/trips/{trip_id}/wishlist",
                    headers={"Authorization": f"Bearer {trips_only_tok}"},
                )
            ).status_code == 403
            assert (
                await _post_cmd(
                    client,
                    trips_only_tok,
                    op_id="op-sc-place-denied",
                    command_type="place.create_manual",
                    entity_id=uuid4(),
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "display_name": "Ichiran Shibuya",
                        "city": "Tokyo",
                        "country_code": "JP",
                    },
                )
            ).status_code == 403

            # Disabled provider returns 200 with DISABLED + manual_fallback_available=True.
            r1 = await client.get(
                "/api/v1/places/search",
                params={"q": "Tokyo"},
                headers={"Authorization": f"Bearer {full_tok}"},
            )
            assert r1.status_code == 200
            assert r1.json()["provider_status"] == "DISABLED"
            assert r1.json()["manual_fallback_available"] is True
            assert r1.json()["items"] == []

            # Second request consumes 2/2 rate limit; third returns 429 RATE_LIMITED.
            r2 = await client.post(
                "/api/v1/places/reverse",
                json={"latitude": 35.6762, "longitude": 139.6503},
                headers={"Authorization": f"Bearer {full_tok}"},
            )
            assert r2.status_code == 200
            assert r2.json()["provider_status"] == "DISABLED"

            r3 = await client.get(
                "/api/v1/places/search",
                params={"q": "Kyoto"},
                headers={"Authorization": f"Bearer {full_tok}"},
            )
            assert r3.status_code == 429
            assert r3.json()["code"] == "RATE_LIMITED"
            assert r3.headers.get("retry-after") is not None


async def test_disabled_routing_provider_honors_allow_offline_fallback_policy() -> None:
    """P2 #3 regression: disabled routing returns 503 when allow_offline_fallback=false."""
    now = datetime(2026, 12, 9, 11, 30, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks, priv):
        app, _store, _metrics = _build_b4_app(
            issuer=jwks.issuer,
            jwks_url=jwks.jwks_url,
            clock=clock,
            place_provider=DisabledPlaceSearchAdapter(),
            routing_provider=DisabledRoutingAdapter(),
        )
        tok = _make_token(
            priv, issuer=jwks.issuer, sub="b4-disabled-rt", now=now, session_id="sess-dis-rt"
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            await _bootstrap(client, tok, device_id="dev-dis-rt")

            # Road mode CAR + allow_offline_fallback=True (default) -> 200 FALLBACK_HAVERSINE.
            ok_fb = await client.post(
                "/api/v1/routing/estimate",
                json={
                    "origin_latitude": 35.6812,
                    "origin_longitude": 139.7671,
                    "destination_latitude": 35.6586,
                    "destination_longitude": 139.7454,
                    "mode": "CAR",
                },
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert ok_fb.status_code == 200
            assert ok_fb.json()["provider_status"] == "FALLBACK_HAVERSINE"
            assert ok_fb.json()["estimate"]["source_type"] == "HAVERSINE_OFFLINE"
            assert ok_fb.json()["estimate"]["is_fallback"] is True

            # Road mode CAR + allow_offline_fallback=False -> 503 PROVIDER_UNAVAILABLE (DISABLED).
            strict_err = await client.post(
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
            assert strict_err.status_code == 503, strict_err.text
            assert strict_err.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
            assert strict_err.json()["code"] == "PROVIDER_UNAVAILABLE"
            assert strict_err.json()["provider_status"] == "DISABLED"

            # Non-road mode PLANE always uses calibrated Haversine natively (even with false).
            plane_ok = await client.post(
                "/api/v1/routing/estimate",
                json={
                    "origin_latitude": 35.6812,
                    "origin_longitude": 139.7671,
                    "destination_latitude": 21.0285,
                    "destination_longitude": 105.8542,
                    "mode": "PLANE",
                    "allow_offline_fallback": False,
                },
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert plane_ok.status_code == 200
            assert plane_ok.json()["provider_status"] == "OK"
            assert plane_ok.json()["estimate"]["is_fallback"] is False

            m_text = (await client.get("/metrics")).text
            assert 'reason="disabled"' in m_text


async def test_route_code_city_identity_timezone_inheritance_and_ac03_9_assignment_validation() -> (
    None
):
    """P2 #1 & #2 regressions: TYO<->Tokyo locality matching, TZ inheritance, and AC-03.9."""
    now = datetime(2026, 12, 9, 12, 30, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks, priv):
        app, _store, _metrics = _build_b4_app(
            issuer=jwks.issuer,
            jwks_url=jwks.jwks_url,
            clock=clock,
        )
        tok = _make_token(
            priv, issuer=jwks.issuer, sub="b4-tyo-user", now=now, session_id="sess-tyo-1"
        )
        trip_id = uuid4()
        route_id = uuid4()
        tokyo_tower_id = uuid4()
        nikko_place_id = uuid4()
        wl_tokyo_id = uuid4()
        wl_nikko_id = uuid4()

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            await _bootstrap(client, tok, device_id="dev-tyo-1")

            # Create Trip WITHOUT start_timezone so UTC would be assigned if leg lookup failed!
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-tyo-trip",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={"title": "Tokyo Only", "destination_summary": "TYO"},
                )
            ).status_code == 201

            # Create Tokyo-only route using IATA route code `TYO` (no Day-Trips).
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-tyo-route",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "TYO Solo",
                        "total_days": 4,
                        "expected_travelers": 1,
                        "main_stops": [
                            {
                                "stop_key": "s-tyo",
                                "city_code": "TYO",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 3,
                                "estimated_minor": "30000",
                            }
                        ],
                        "transits": [],
                    },
                )
            ).status_code == 201

            # Exploring (before TripPlan): assigning to a leg is rejected; unscheduled is allowed.
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-tyo-place-exp",
                    command_type="place.create_manual",
                    entity_id=tokyo_tower_id,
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
            ).status_code == 201
            # Inherited Asia/Tokyo from the Exploring `TYO` stop (not UTC!).
            exp_snap = (
                await client.get(
                    "/api/v1/sync/snapshot",
                    params={"protocol_version": 2},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            tower_dto = next(p for p in exp_snap["places"] if p["id"] == str(tokyo_tower_id))
            assert tower_dto["iana_timezone"] == "Asia/Tokyo"
            assert tower_dto["city_key"] == "tokyo"

            pre_plan_assign = await _post_cmd(
                client,
                tok,
                op_id="op-pre-plan-assign",
                command_type="wishlist.upsert",
                entity_id=wl_tokyo_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(tokyo_tower_id),
                    "leg_assignments": {"leg-1": "SCHEDULED"},
                },
            )
            assert pre_plan_assign.status_code == 422
            assert "TRIP_PLAN_REQUIRED_FOR_ASSIGNMENT" in pre_plan_assign.json()["blocking_reasons"]

            # Finalize via known-route shortcut -> creates TYO TripLeg with no Day-Trips.
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-tyo-start",
                    command_type="trip.start_known_route",
                    entity_id=trip_id,
                    base_version=1,
                    now=now,
                    payload={"candidate_route_id": str(route_id)},
                )
            ).status_code == 200
            plan_data = (
                await client.get(
                    f"/api/v1/trips/{trip_id}/plan",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            tyo_leg_key = plan_data["legs"][0]["leg_key"]

            # Create second Tokyo place after plan exists (no explicit TZ -> inherits Asia/Tokyo!).
            shibuya_id = uuid4()
            shibuya_res = await _post_cmd(
                client,
                tok,
                op_id="op-shibuya",
                command_type="place.create_manual",
                entity_id=shibuya_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "display_name": "Shibuya Sky",
                    "city": "Tokyo Metropolis",
                    "country_code": "JP",
                },
            )
            assert shibuya_res.status_code == 201
            assert (
                shibuya_res.json()["affected_entities"][0]["snapshot"]["iana_timezone"]
                == "Asia/Tokyo"
            )

            # Tokyo Tower (city="Tokyo") assigned SCHEDULED to `TYO` leg succeeds & filters by leg!
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-wl-tower",
                    command_type="wishlist.upsert",
                    entity_id=wl_tokyo_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "place_id": str(tokyo_tower_id),
                        "priority": "MUST_GO",
                        "leg_assignments": {tyo_leg_key: "SCHEDULED"},
                    },
                )
            ).status_code == 201

            by_leg = await client.get(
                f"/api/v1/trips/{trip_id}/wishlist",
                params={"leg_id": tyo_leg_key},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert by_leg.status_code == 200
            assert [i["place_id"] for i in by_leg.json()["items"]] == [str(tokyo_tower_id)]
            assert by_leg.json()["items"][0]["matching_leg_keys"] == [tyo_leg_key]

            for city_q in ("TYO", "Tokyo", "東京都"):
                by_city = await client.get(
                    f"/api/v1/trips/{trip_id}/wishlist",
                    params={"city_key": city_q},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert [i["place_id"] for i in by_city.json()["items"]] == [str(tokyo_tower_id)]

            # P2 #2 (AC-03.9): Nikko place CANNOT be assigned SCHEDULED (or UNSCHEDULED) to TYO leg!
            assert (
                await _post_cmd(
                    client,
                    tok,
                    op_id="op-nikko-place",
                    command_type="place.create_manual",
                    entity_id=nikko_place_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "display_name": "Toshogu Shrine",
                        "city": "Nikko",
                        "country_code": "JP",
                    },
                )
            ).status_code == 201

            bad_sched = await _post_cmd(
                client,
                tok,
                op_id="op-nikko-bad-sched",
                command_type="wishlist.upsert",
                entity_id=wl_nikko_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(nikko_place_id),
                    "leg_assignments": {tyo_leg_key: "SCHEDULED"},
                },
            )
            assert bad_sched.status_code == 422
            assert "DAY_TRIP_DESTINATION_REQUIRED" in bad_sched.json()["blocking_reasons"]

            bad_unsched_leg = await _post_cmd(
                client,
                tok,
                op_id="op-nikko-bad-unsched",
                command_type="wishlist.upsert",
                entity_id=wl_nikko_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(nikko_place_id),
                    "leg_assignments": {tyo_leg_key: "UNSCHEDULED"},
                },
            )
            assert bad_unsched_leg.status_code == 422
            assert "ASSIGNMENT_CITY_MISMATCH" in bad_unsched_leg.json()["blocking_reasons"]

            bad_unknown = await _post_cmd(
                client,
                tok,
                op_id="op-nikko-bad-unknown",
                command_type="wishlist.upsert",
                entity_id=wl_nikko_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(nikko_place_id),
                    "leg_assignments": {"does-not-exist": "SCHEDULED"},
                },
            )
            assert bad_unknown.status_code == 422
            assert "UNKNOWN_ASSIGNMENT_TARGET" in bad_unknown.json()["blocking_reasons"]

            # Unscheduled wishlist candidate (empty leg_assignments) IS allowed!
            ok_candidate = await _post_cmd(
                client,
                tok,
                op_id="op-nikko-unscheduled",
                command_type="wishlist.upsert",
                entity_id=wl_nikko_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(nikko_place_id),
                    "priority": "BACKUP",
                },
            )
            assert ok_candidate.status_code == 201

            # Update trying to schedule Nikko onto TYO leg is ALSO blocked!
            bad_update = await _post_cmd(
                client,
                tok,
                op_id="op-nikko-bad-upd",
                command_type="wishlist.upsert",
                entity_id=wl_nikko_id,
                base_version=1,
                now=now,
                payload={"leg_assignments": {tyo_leg_key: "SCHEDULED"}},
            )
            assert bad_update.status_code == 422
            assert "DAY_TRIP_DESTINATION_REQUIRED" in bad_update.json()["blocking_reasons"]

            # Unfiltered wishlist has both; leg-filtered TYO wishlist shows ONLY Tokyo Tower.
            unfiltered = await client.get(
                f"/api/v1/trips/{trip_id}/wishlist",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert {i["place_id"] for i in unfiltered.json()["items"]} == {
                str(tokyo_tower_id),
                str(nikko_place_id),
            }
            filtered_tyo = await client.get(
                f"/api/v1/trips/{trip_id}/wishlist",
                params={"leg_id": tyo_leg_key},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert [i["place_id"] for i in filtered_tyo.json()["items"]] == [str(tokyo_tower_id)]

            # Even with inline place_snapshot, invalid assignment rolls back without creating Place!
            orphan_place_id = uuid4()
            bad_inline = await _post_cmd(
                client,
                tok,
                op_id="op-bad-inline-snap",
                command_type="wishlist.upsert",
                entity_id=uuid4(),
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(orphan_place_id),
                    "leg_assignments": {tyo_leg_key: "SCHEDULED"},
                    "place_snapshot": {
                        "display_name": "Kegon Falls",
                        "city": "Nikko",
                        "country_code": "JP",
                        "latitude": 36.7380,
                        "longitude": 139.5019,
                        "source_type": "PROVIDER_GEOAPIFY",
                        "source_ref": "geo:kegon-falls",
                        "attribution_text": "Powered by Geoapify | © OpenStreetMap contributors",
                    },
                },
            )
            assert bad_inline.status_code == 422
            assert "DAY_TRIP_DESTINATION_REQUIRED" in bad_inline.json()["blocking_reasons"]
            after_snap = (
                await client.get(
                    "/api/v1/sync/snapshot",
                    params={"protocol_version": 2},
                    headers={"Authorization": f"Bearer {tok}"},
                )
            ).json()
            assert all(p["id"] != str(orphan_place_id) for p in after_snap["places"])


async def test_manual_place_100m_dedup_shared_city_wishlist_day_trip_expansion_and_sync_v2() -> (
    None
):
    now = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks, priv):
        app, store, _metrics = _build_b4_app(
            issuer=jwks.issuer,
            jwks_url=jwks.jwks_url,
            clock=clock,
        )
        tok_a = _make_token(
            priv, issuer=jwks.issuer, sub="b4-owner-a", now=now, session_id="sess-a"
        )
        tok_b = _make_token(
            priv, issuer=jwks.issuer, sub="b4-owner-b", now=now, session_id="sess-b"
        )
        trip_id = uuid4()
        route_id = uuid4()
        place_manual_id = uuid4()
        place_dup_override_id = uuid4()
        place_provider_id = uuid4()
        place_nikko_id = uuid4()
        wl_tyo_1_id = uuid4()
        wl_tyo_2_id = uuid4()
        wl_nikko_id = uuid4()

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            await _bootstrap(client, tok_a, device_id="dev-a")
            await _bootstrap(client, tok_b, device_id="dev-b")

            # Create Trip and finalize repeated-city route: Tokyo (Leg 1) -> Kyoto -> Tokyo (3)
            # with a Day-Trip to Nikko attached to Tokyo Leg 1!
            assert (
                await _post_cmd(
                    client,
                    tok_a,
                    op_id="op-trip",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    payload={
                        "title": "Japan Repeated Cities",
                        "destination_summary": "Tokyo-Kyoto-Tokyo",
                        "base_currency": "JPY",
                        "start_timezone": "Asia/Tokyo",
                    },
                )
            ).status_code == 201

            assert (
                await _post_cmd(
                    client,
                    tok_a,
                    op_id="op-route",
                    command_type="route.create",
                    entity_id=route_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Classic Loop",
                        "total_days": 7,
                        "expected_travelers": 2,
                        "main_stops": [
                            {
                                "stop_key": "s-tyo-1",
                                "city_code": "Tokyo",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 2,
                                "estimated_minor": "20000",
                            },
                            {
                                "stop_key": "s-kyo",
                                "city_code": "Kyoto",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 2,
                                "estimated_minor": "20000",
                            },
                            {
                                "stop_key": "s-tyo-2",
                                "city_code": "Tokyo",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 2,
                                "estimated_minor": "20000",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "tr-1",
                                "from_stop_key": "s-tyo-1",
                                "to_stop_key": "s-kyo",
                                "estimated_minor": "14000",
                            },
                            {
                                "transit_key": "tr-2",
                                "from_stop_key": "s-kyo",
                                "to_stop_key": "s-tyo-2",
                                "estimated_minor": "14000",
                            },
                        ],
                        "day_trips": [
                            {
                                "day_trip_key": "dt-nikko",
                                "base_stop_key": "s-tyo-1",
                                "city_code": "Nikko",
                                "country_code": "JP",
                                "estimated_minor": "6000",
                            }
                        ],
                    },
                )
            ).status_code == 201

            fin = await _post_cmd(
                client,
                tok_a,
                op_id="op-fin",
                command_type="trip.start_known_route",
                entity_id=trip_id,
                base_version=1,
                now=now,
                payload={"candidate_route_id": str(route_id)},
            )
            assert fin.status_code == 200, fin.text

            plan_resp = await client.get(
                f"/api/v1/trips/{trip_id}/plan",
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert plan_resp.status_code == 200
            legs = plan_resp.json()["legs"]
            tyo_leg_1_key = legs[0]["leg_key"]
            tyo_leg_3_key = legs[2]["leg_key"]
            nikko_dt_key = plan_resp.json()["day_trips"][0]["day_trip_key"]

            # 1. Protocol v1 rejects place.create_manual with 426 SYNC_PROTOCOL_UNSUPPORTED.
            v1_rej = await _post_cmd(
                client,
                tok_a,
                op_id="op-v1-reject",
                command_type="place.create_manual",
                entity_id=place_manual_id,
                now=now,
                protocol_version=1,
                payload={
                    "trip_id": str(trip_id),
                    "display_name": "Phở Thìn Tokyo",
                    "city": "Tokyo",
                    "country_code": "JP",
                },
            )
            assert v1_rej.status_code == 426
            assert v1_rej.json()["code"] == "SYNC_PROTOCOL_UNSUPPORTED"

            # 2. Half-coordinates rejected with 422 VALIDATION_ERROR.
            half_coord = await _post_cmd(
                client,
                tok_a,
                op_id="op-half-coord",
                command_type="place.create_manual",
                entity_id=place_manual_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "display_name": "Bad Pin",
                    "city": "Tokyo",
                    "country_code": "JP",
                    "latitude": 35.6762,
                },
            )
            assert half_coord.status_code == 422

            # 3. Create manual Unverified place inheriting Asia/Tokyo timezone from Tokyo leg.
            p_create = await _post_cmd(
                client,
                tok_a,
                op_id="op-place-1",
                command_type="place.create_manual",
                entity_id=place_manual_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "display_name": "Phở Thìn Tokyo",
                    "native_name": "フォーティン東京",
                    "city": "Tokyo",
                    "country_code": "JP",
                    "latitude": 35.7295,
                    "longitude": 139.7109,
                    "opening_hours": {"weekly": {"mon": "11:00-21:00"}},
                    "notes": "Cash only",
                },
            )
            assert p_create.status_code == 201, p_create.text
            p_ack = p_create.json()
            assert p_ack["entity_type"] == "place"
            p_snap = p_ack["affected_entities"][0]["snapshot"]
            assert p_snap["is_verified"] is False
            assert p_snap["source_type"] == "MANUAL_USER"
            assert p_snap["iana_timezone"] == "Asia/Tokyo"
            assert p_snap["normalized_name"] == "pho thin tokyo"

            # 4. Idempotent replay returns 200, replayed=True, and zero PII in idempotency store.
            p_replay = await _post_cmd(
                client,
                tok_a,
                op_id="op-place-1",
                command_type="place.create_manual",
                entity_id=place_manual_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "display_name": "Phở Thìn Tokyo",
                    "native_name": "フォーティン東京",
                    "city": "Tokyo",
                    "country_code": "JP",
                    "latitude": 35.7295,
                    "longitude": 139.7109,
                    "opening_hours": {"weekly": {"mon": "11:00-21:00"}},
                    "notes": "Cash only",
                },
            )
            assert p_replay.status_code == 200
            assert p_replay.json()["replayed"] is True
            assert p_replay.json()["affected_entities"][0]["snapshot"]["notes"] == "Cash only"
            for rec in store.idempotency.values():
                assert "Cash only" not in str(rec["response_payload"])

            # 5. 100m dedup gate blocks diacritic-stripped duplicate ~35m away unless confirmed.
            dup_block = await _post_cmd(
                client,
                tok_a,
                op_id="op-place-dup-block",
                command_type="place.create_manual",
                entity_id=place_dup_override_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "display_name": "Pho Thin Tokyo",
                    "city": "Tokyo",
                    "country_code": "JP",
                    "latitude": 35.7298,
                    "longitude": 139.7109,
                },
            )
            assert dup_block.status_code == 422
            dup_body = dup_block.json()
            assert "DUPLICATE_PLACE_DETECTED" in dup_body["blocking_reasons"]
            assert len(dup_body["duplicate_candidates"]) == 1
            assert dup_body["duplicate_candidates"][0]["place_id"] == str(place_manual_id)
            assert dup_body["duplicate_candidates"][0]["match_reason"] == "PROXIMITY_AND_NAME"

            # Explicit override creates it anyway.
            dup_ok = await _post_cmd(
                client,
                tok_a,
                op_id="op-place-dup-ok",
                command_type="place.create_manual",
                entity_id=place_dup_override_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "display_name": "Pho Thin Tokyo",
                    "city": "Tokyo",
                    "country_code": "JP",
                    "latitude": 35.7298,
                    "longitude": 139.7109,
                    "confirm_duplicate_override": True,
                },
            )
            assert dup_ok.status_code == 201

            # 6. Cross-account isolation: User B cannot view User A wishlist or link A's place.
            assert (
                await client.get(
                    f"/api/v1/trips/{trip_id}/wishlist",
                    headers={"Authorization": f"Bearer {tok_b}"},
                )
            ).status_code == 404
            b_trip_id = uuid4()
            assert (
                await _post_cmd(
                    client,
                    tok_b,
                    op_id="op-b-trip",
                    command_type="trip.create",
                    entity_id=b_trip_id,
                    now=now,
                    payload={"title": "User B Trip", "destination_summary": "Tokyo"},
                )
            ).status_code == 201
            b_steal = await _post_cmd(
                client,
                tok_b,
                op_id="op-b-steal",
                command_type="wishlist.upsert",
                entity_id=uuid4(),
                now=now,
                payload={"trip_id": str(b_trip_id), "place_id": str(place_manual_id)},
            )
            assert b_steal.status_code == 404

            # User B creating same name at same coords has ZERO duplicate leakage from User A.
            b_manual = await _post_cmd(
                client,
                tok_b,
                op_id="op-b-manual",
                command_type="place.create_manual",
                entity_id=uuid4(),
                now=now,
                payload={
                    "trip_id": str(b_trip_id),
                    "display_name": "Phở Thìn Tokyo",
                    "city": "Tokyo",
                    "country_code": "JP",
                    "latitude": 35.7295,
                    "longitude": 139.7109,
                },
            )
            assert b_manual.status_code == 201

            # 7. Wishlist upsert referencing existing manual place + atomic provider place_snapshot!
            wl1 = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-1",
                command_type="wishlist.upsert",
                entity_id=wl_tyo_1_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(place_manual_id),
                    "priority": "MUST_GO",
                    "leg_assignments": {tyo_leg_1_key: "SCHEDULED", tyo_leg_3_key: "UNSCHEDULED"},
                    "notes": "Dinner on arrival",
                },
            )
            assert wl1.status_code == 201, wl1.text

            # Adding the same (trip_id, place_id) under a second wishlist ID returns 409 conflict.
            wl1_dup_pair = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-1-dup-pair",
                command_type="wishlist.upsert",
                entity_id=uuid4(),
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(place_manual_id),
                    "priority": "BACKUP",
                },
            )
            assert wl1_dup_pair.status_code == 409
            assert wl1_dup_pair.json()["code"] == "VERSION_CONFLICT"
            assert wl1_dup_pair.json()["conflict_entity_id"] == str(wl_tyo_1_id)

            wl2 = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-2",
                command_type="wishlist.upsert",
                entity_id=wl_tyo_2_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(place_provider_id),
                    "priority": "BACKUP",
                    "place_snapshot": {
                        "display_name": "Senso-ji Temple",
                        "native_name": "浅草寺",
                        "city": "Tokyo",
                        "country_code": "JP",
                        "iana_timezone": "Asia/Tokyo",
                        "address": "2-3-1 Asakusa, Taito City, Tokyo",
                        "category": "temple",
                        "latitude": 35.7148,
                        "longitude": 139.7967,
                        "source_type": "PROVIDER_GEOAPIFY",
                        "source_ref": "geo:sensoji",
                        "attribution_text": "Powered by Geoapify | © OpenStreetMap contributors",
                    },
                },
            )
            assert wl2.status_code == 201, wl2.text
            assert [e["entity_type"] for e in wl2.json()["affected_entities"]] == [
                "place",
                "wishlist_item",
            ]

            # Add a Nikko place (Day-Trip city attached to Tokyo Leg 1) assigned to `dt-nikko`!
            wl_nikko = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-nikko",
                command_type="wishlist.upsert",
                entity_id=wl_nikko_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "place_id": str(place_nikko_id),
                    "priority": "MUST_GO",
                    "leg_assignments": {nikko_dt_key: "SCHEDULED"},
                    "place_snapshot": {
                        "display_name": "Toshogu Shrine",
                        "native_name": "日光東照宮",
                        "city": "Nikko",
                        "country_code": "JP",
                        "iana_timezone": "Asia/Tokyo",
                        "address": "2301 Sannai, Nikko, Tochigi",
                        "category": "shrine",
                        "latitude": 36.7581,
                        "longitude": 139.5989,
                        "source_type": "PROVIDER_GEOAPIFY",
                        "source_ref": "geo:toshogu",
                        "attribution_text": "Powered by Geoapify | © OpenStreetMap contributors",
                    },
                },
            )
            assert wl_nikko.status_code == 201, wl_nikko.text

            # Scheduling Nikko directly onto Tokyo Leg 1 is rejected even when dt-nikko exists!
            nikko_on_tyo = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-nikko-on-tyo",
                command_type="wishlist.upsert",
                entity_id=wl_nikko_id,
                base_version=1,
                now=now,
                payload={"leg_assignments": {tyo_leg_1_key: "SCHEDULED"}},
            )
            assert nikko_on_tyo.status_code == 422
            assert "DAY_TRIP_DESTINATION_REQUIRED" in nikko_on_tyo.json()["blocking_reasons"]

            # 8. Shared city wishlist across repeated Tokyo legs + expand_day_trip_cities toggle.
            list_leg1 = await client.get(
                f"/api/v1/trips/{trip_id}/wishlist",
                params={"leg_id": tyo_leg_1_key},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert list_leg1.status_code == 200
            items_leg1 = list_leg1.json()["items"]
            assert [i["id"] for i in items_leg1] == [str(wl_tyo_1_id), str(wl_tyo_2_id)]
            # Both repeated Tokyo legs appear in matching_leg_keys!
            assert items_leg1[0]["matching_leg_keys"] == [tyo_leg_1_key, tyo_leg_3_key]

            # With expand_day_trip_cities=true on Tokyo Leg 1, Nikko shrine is included and flagged!
            list_exp = await client.get(
                f"/api/v1/trips/{trip_id}/wishlist",
                params={"leg_id": tyo_leg_1_key, "expand_day_trip_cities": "true"},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert list_exp.status_code == 200
            exp_items = list_exp.json()["items"]
            assert len(exp_items) == 3
            nikko_view = next(i for i in exp_items if i["id"] == str(wl_nikko_id))
            assert nikko_view["is_day_trip_expansion_match"] is True

            # Priority filter MUST_GO excludes Senso-ji BACKUP.
            must_only = await client.get(
                f"/api/v1/trips/{trip_id}/wishlist",
                params={"city_key": "Tokyo", "priority": "MUST_GO"},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert [i["id"] for i in must_only.json()["items"]] == [str(wl_tyo_1_id)]

            # 9. wishlist.override_hours overrides and then clears back to place opening_hours.
            ov1 = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-ov1",
                command_type="wishlist.override_hours",
                entity_id=wl_tyo_1_id,
                base_version=1,
                now=now,
                payload={"opening_hours_override": {"note": "Holiday hours 12:00-18:00"}},
            )
            assert ov1.status_code == 200
            assert ov1.json()["version"] == 2

            # Stale version fails with 409 VERSION_CONFLICT.
            stale = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-stale",
                command_type="wishlist.override_hours",
                entity_id=wl_tyo_1_id,
                base_version=1,
                now=now,
                payload={"opening_hours_override": None},
            )
            assert stale.status_code == 409
            assert stale.json()["code"] == "VERSION_CONFLICT"
            assert stale.json()["server_version"] == 2

            # Clear override restores default Place opening_hours.
            ov_clear = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-ov-clear",
                command_type="wishlist.override_hours",
                entity_id=wl_tyo_1_id,
                base_version=2,
                now=now,
                payload={"opening_hours_override": None},
            )
            assert ov_clear.status_code == 200
            check_wl = await client.get(
                f"/api/v1/trips/{trip_id}/wishlist",
                params={"city_key": "Tokyo", "priority": "MUST_GO"},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert check_wl.json()["items"][0]["opening_hours_overridden"] is False
            assert check_wl.json()["items"][0]["effective_opening_hours"] == {
                "weekly": {"mon": "11:00-21:00"}
            }

            # 10. wishlist.remove soft-deletes and emits tombstone into sync v2 snapshot.
            rem = await _post_cmd(
                client,
                tok_a,
                op_id="op-wl-rem",
                command_type="wishlist.remove",
                entity_id=wl_tyo_2_id,
                base_version=1,
                now=now,
                payload={},
            )
            assert rem.status_code == 200
            assert rem.json()["deleted_at"] is not None

            # Verify sync/snapshot?protocol_version=2 includes places, wishlist_items, tombstones,
            # and matches compute_snapshot_checksum_v2 byte-for-byte!
            snap_resp = await client.get(
                "/api/v1/sync/snapshot",
                params={"protocol_version": 2},
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert snap_resp.status_code == 200
            snap = snap_resp.json()
            assert len(snap["places"]) == 4
            assert len(snap["wishlist_items"]) == 2
            assert [t["id"] for t in snap["wishlist_item_tombstones"]] == [str(wl_tyo_2_id)]

            expected_digest = compute_snapshot_checksum_v2(
                snapshot_cursor=snap["snapshot_cursor"],
                authorized_scopes=snap["authorized_scopes"],
                items=snap["items"],
                tombstones=snap["tombstones"],
                candidate_routes=snap["candidate_routes"],
                candidate_route_tombstones=snap["candidate_route_tombstones"],
                trip_plans=snap["trip_plans"],
                trip_budgets=snap["trip_budgets"],
                places=snap["places"],
                wishlist_items=snap["wishlist_items"],
                wishlist_item_tombstones=snap["wishlist_item_tombstones"],
            )
            assert snap["checksum_sha256"] == expected_digest
