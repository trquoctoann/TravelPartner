"""Unit tests for Places domain, Vietnamese 100m deduplication, EWKB, routing, and resilience."""

from __future__ import annotations

import struct
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from travel_partner.bootstrap.config import (
    AuthAlgorithm,
    Environment,
    MapProvider,
    RoutingProvider,
    SettingsValidationError,
    StorageProvider,
    load_app_settings,
)
from travel_partner.modules.places.application.resilience import (
    AccountRateLimiter,
    DailyQuotaGuard,
    MapCircuitBreaker,
    build_reverse_cache_key,
    build_route_cache_key,
    build_search_cache_key,
)
from travel_partner.modules.places.domain.deduplication import (
    compute_name_similarity,
    find_duplicate_candidates,
    fold_vietnamese_text,
    haversine_distance_meters,
    normalize_city_key,
)
from travel_partner.modules.places.domain.entities import (
    GeoPoint,
    PlaceSourceType,
    StoredPlace,
    format_coordinate_canonical,
)
from travel_partner.modules.places.domain.locality import (
    localities_match,
    resolve_canonical_city_key,
)
from travel_partner.modules.places.domain.routing import estimate_haversine_route
from travel_partner.modules.places.infrastructure.geo import (
    decode_ewkb_point,
    encode_ewkb_point,
)


def _make_stored_place(
    *,
    display_name: str,
    native_name: str | None = None,
    city: str = "Hà Nội",
    latitude: float | None = 21.0245,
    longitude: float | None = 105.8542,
    source_type: PlaceSourceType = "MANUAL_USER",
    source_ref: str | None = None,
    deleted_at: datetime | None = None,
) -> StoredPlace:
    now = datetime(2026, 12, 9, 8, 0, tzinfo=UTC)
    return StoredPlace(
        id=uuid4(),
        owner_account_id=uuid4(),
        display_name=display_name,
        native_name=native_name,
        normalized_name=fold_vietnamese_text(display_name),
        city=city,
        city_key=normalize_city_key(city),
        country_code="VN",
        iana_timezone="Asia/Ho_Chi_Minh",
        address="",
        category="food",
        latitude=latitude,
        longitude=longitude,
        source_type=source_type,
        source_ref=source_ref,
        attribution_text="User-entered place (Unverified)",
        is_verified=source_type != "MANUAL_USER",
        opening_hours=None,
        observed_at_utc=now,
        expires_at_utc=None,
        notes="",
        version=1,
        deleted_at=deleted_at,
        created_at=now,
        updated_at=now,
    )


def test_vietnamese_folding_and_city_keys_preserve_cjk_and_strip_diacritics() -> None:
    assert fold_vietnamese_text("Phở Thìn Bờ Hồ") == "pho thin bo ho"
    assert fold_vietnamese_text("Đà Lạt") == "da lat"
    assert fold_vietnamese_text("Chợ Bến Thành") == "cho ben thanh"
    assert (
        fold_vietnamese_text("Basílica de la Sagrada Família") == "basilica de la sagrada familia"
    )
    assert fold_vietnamese_text("京都市") == "京都市"
    assert normalize_city_key("Đà Nẵng") == "da-nang"
    assert normalize_city_key("  Hồ Chí Minh  ") == "ho-chi-minh"
    assert normalize_city_key("京都市", country_code="JP") == "kyoto"
    assert normalize_city_key("宇治") == "宇治"

    # Canonical locality identity unifies IATA/route codes, provider names, and admin wrappers.
    assert resolve_canonical_city_key("TYO", country_code="JP") == "tokyo"
    assert resolve_canonical_city_key("Tokyo", country_code="JP") == "tokyo"
    assert resolve_canonical_city_key("Tokyo Metropolis", country_code="JP") == "tokyo"
    assert resolve_canonical_city_key("東京都", country_code="JP") == "tokyo"
    assert resolve_canonical_city_key("HAN", country_code="VN") == "hanoi"
    assert resolve_canonical_city_key("Thành phố Hà Nội", country_code="VN") == "hanoi"
    assert resolve_canonical_city_key("SGN", country_code="VN") == "ho-chi-minh"
    assert resolve_canonical_city_key("Ho Chi Minh City", country_code="VN") == "ho-chi-minh"
    assert resolve_canonical_city_key("Sài Gòn", country_code="VN") == "ho-chi-minh"
    assert localities_match("Tokyo", "JP", "TYO", "JP") is True
    assert localities_match("Hà Nội", "VN", "HAN", "VN") is True
    assert localities_match("京都市", "JP", "KYO", "JP") is True
    assert localities_match("Nikko", "JP", "TYO", "JP") is False
    assert localities_match("Paris", "FR", "Paris", "US") is False

    assert compute_name_similarity("Phở Thìn Bờ Hồ", "Pho Thin Bo Ho") == 1.0
    assert compute_name_similarity("Chợ Bến Thành", "Cho Ben Thanh Market") >= 0.85
    assert compute_name_similarity("Hồ Gươm", "Chợ Đồng Xuân") <= 0.5


def test_three_step_100m_deduplication_rules() -> None:
    # Step 1: exact (source_type, source_ref) beats proximity.
    prov_existing = _make_stored_place(
        display_name="Ben Thanh Market",
        city="Ho Chi Minh City",
        latitude=10.7725,
        longitude=106.6980,
        source_type="PROVIDER_GEOAPIFY",
        source_ref="geoapify:place-123",
    )
    step1 = find_duplicate_candidates(
        display_name="Chợ Bến Thành",
        native_name=None,
        city="Hồ Chí Minh",
        latitude=10.7726,
        longitude=106.6981,
        source_type="PROVIDER_GEOAPIFY",
        source_ref="geoapify:place-123",
        exact_provider_matches=[prov_existing],
        nearby_places=[(prov_existing, 15.0)],
    )
    assert len(step1) == 1
    assert step1[0].match_reason == "EXACT_PROVIDER_ID"
    assert step1[0].place_id == prov_existing.id

    # Step 2: <= 100m + diacritic-insensitive fuzzy match; > 100m or different name skipped.
    near_same = _make_stored_place(
        display_name="Phở Thìn Bờ Hồ",
        latitude=21.0245,
        longitude=105.8542,
    )
    near_different = _make_stored_place(
        display_name="Nhà Hát Lớn Hà Nội",
        latitude=21.0246,
        longitude=105.8543,
    )
    far_same = _make_stored_place(
        display_name="Phở Thìn Bờ Hồ",
        latitude=21.0260,
        longitude=105.8542,
    )
    deleted_same = _make_stored_place(
        display_name="Phở Thìn Bờ Hồ",
        latitude=21.0245,
        longitude=105.8542,
        deleted_at=datetime(2026, 12, 9, 9, 0, tzinfo=UTC),
    )
    step2 = find_duplicate_candidates(
        display_name="Pho Thin Bo Ho",
        native_name=None,
        city="Hanoi",
        latitude=21.0248,
        longitude=105.8542,
        source_type="MANUAL_USER",
        source_ref=None,
        exact_provider_matches=[],
        nearby_places=[
            (near_same, 33.4),
            (near_different, 20.0),
            (far_same, 165.0),
            (deleted_same, 5.0),
        ],
    )
    assert [c.place_id for c in step2] == [near_same.id]
    assert step2[0].match_reason == "PROXIMITY_AND_NAME"
    assert step2[0].distance_meters == 33.4

    # Step 3: coordinate-free fallback matches same (city_key, normalized_name).
    no_coord_existing = _make_stored_place(
        display_name="Quán Bánh Căn Đà Lạt",
        city="Đà Lạt",
        latitude=None,
        longitude=None,
    )
    step3 = find_duplicate_candidates(
        display_name="Quan Banh Can Da Lat",
        native_name=None,
        city="Da Lat",
        latitude=None,
        longitude=None,
        source_type="MANUAL_USER",
        source_ref=None,
        exact_provider_matches=[],
        nearby_places=[],
        same_city_name_matches=[no_coord_existing],
    )
    assert [c.place_id for c in step3] == [no_coord_existing.id]
    assert step3[0].match_reason == "SAME_CITY_AND_NAME"
    assert step3[0].distance_meters is None


def test_haversine_routing_calibration_across_all_modes() -> None:
    now = datetime(2026, 12, 9, 8, 0, tzinfo=UTC)
    # Hanoi (21.0285, 105.8542) -> Da Nang (16.0544, 108.2022) (~606 km straight line).
    straight_km = haversine_distance_meters(21.0285, 105.8542, 16.0544, 108.2022) / 1000.0
    assert 600.0 <= straight_km <= 615.0

    car = estimate_haversine_route(
        origin_lat=21.0285,
        origin_lon=105.8542,
        destination_lat=16.0544,
        destination_lon=108.2022,
        mode="CAR",
        observed_at_utc=now,
    )
    plane = estimate_haversine_route(
        origin_lat=21.0285,
        origin_lon=105.8542,
        destination_lat=16.0544,
        destination_lon=108.2022,
        mode="PLANE",
        observed_at_utc=now,
        is_fallback=False,
    )
    train = estimate_haversine_route(
        origin_lat=21.0285,
        origin_lon=105.8542,
        destination_lat=16.0544,
        destination_lon=108.2022,
        mode="TRAIN",
        observed_at_utc=now,
        is_fallback=False,
    )
    assert car.source_type == "HAVERSINE_OFFLINE"
    assert car.is_fallback is True
    assert abs(car.distance_km - round(straight_km * 1.25, 2)) < 0.02
    assert abs(train.distance_km - round(straight_km * 1.15, 2)) < 0.02
    assert abs(plane.distance_km - round(straight_km, 2)) < 0.02
    assert plane.is_fallback is False
    assert plane.duration_minutes < train.duration_minutes < car.duration_minutes

    # Zero-distance walk still returns >= 1 minute.
    zero_walk = estimate_haversine_route(
        origin_lat=21.0285,
        origin_lon=105.8542,
        destination_lat=21.0285,
        destination_lon=105.8542,
        mode="WALK",
        observed_at_utc=now,
    )
    assert zero_walk.distance_km == 0.0
    assert zero_walk.duration_minutes == 1


def test_ewkb_point_binary_roundtrip_and_strict_validation() -> None:
    for pt in (
        GeoPoint(latitude=10.7769, longitude=106.7009),
        GeoPoint(latitude=35.6762, longitude=139.6503),
        GeoPoint(latitude=-33.8688, longitude=151.2093),
        GeoPoint(latitude=0.0, longitude=0.0),
    ):
        encoded = encode_ewkb_point(pt)
        assert len(encoded) == 25
        decoded = decode_ewkb_point(encoded)
        assert decoded == pt
        assert decode_ewkb_point(memoryview(encoded)) == pt
        assert decode_ewkb_point(encoded.hex()) == pt

    # Big-endian EWKB Point SRID=4326 also decodes cleanly.
    be_bytes = struct.pack(">BII2d", 0, 0x20000001, 4326, 105.8542, 21.0285)
    assert decode_ewkb_point(be_bytes) == GeoPoint(latitude=21.0285, longitude=105.8542)

    # Reject corrupted lengths, wrong byte order, wrong geom type, wrong SRID, NaN, out-of-range.
    with pytest.raises(ValueError, match="length"):
        decode_ewkb_point(b"\x01\x02\x03")
    with pytest.raises(ValueError, match="byte order"):
        decode_ewkb_point(struct.pack("<BII2d", 2, 0x20000001, 4326, 105.0, 21.0))
    with pytest.raises(ValueError, match="geometry type"):
        decode_ewkb_point(struct.pack("<BII2d", 1, 0x20000002, 4326, 105.0, 21.0))
    with pytest.raises(ValueError, match="SRID"):
        decode_ewkb_point(struct.pack("<BII2d", 1, 0x20000001, 3857, 105.0, 21.0))
    with pytest.raises(ValueError, match="finite"):
        decode_ewkb_point(struct.pack("<BII2d", 1, 0x20000001, 4326, float("nan"), 21.0))
    with pytest.raises(ValueError, match="WGS-84"):
        decode_ewkb_point(struct.pack("<BII2d", 1, 0x20000001, 4326, 105.0, 95.0))

    assert format_coordinate_canonical(-0.0) == "0"
    assert format_coordinate_canonical(21.0285000) == "21.0285"
    assert format_coordinate_canonical(None) is None


def test_resilience_cache_keys_circuit_breaker_quota_and_rate_limiter() -> None:
    # Non-PII cache keys normalize case/whitespace/diacritics and coordinate grid rounding.
    k1 = build_search_cache_key(
        provider="geoapify",
        query="  Phở Thìn  ",
        near_lat=21.02451,
        near_lon=105.85421,
        country_bias="vn",
        language="VI",
        limit=5,
    )
    k2 = build_search_cache_key(
        provider="GEOAPIFY",
        query="phở thìn",
        near_lat=21.02454,
        near_lon=105.85424,
        country_bias="VN",
        language="vi",
        limit=5,
    )
    assert k1 == k2
    assert k1.startswith("search:geoapify:")

    rk1 = build_reverse_cache_key(
        provider="geoapify", latitude=21.024501, longitude=105.854201, language="en"
    )
    rk2 = build_reverse_cache_key(
        provider="geoapify", latitude=21.024504, longitude=105.854204, language="EN"
    )
    assert rk1 == rk2

    rt1 = build_route_cache_key(
        provider="geoapify",
        origin_lat=21.02851,
        origin_lon=105.85421,
        destination_lat=16.05441,
        destination_lon=108.20221,
        mode="CAR",
    )
    rt2 = build_route_cache_key(
        provider="geoapify",
        origin_lat=21.02849,
        origin_lon=105.85419,
        destination_lat=16.05439,
        destination_lon=108.20219,
        mode="CAR",
    )
    assert rt1 == rt2

    # Circuit breaker opens at threshold, waits cooldown, half-opens, and closes on success.
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    cb = MapCircuitBreaker(failure_threshold=2, cooldown_seconds=30)
    assert cb.check("geoapify", now=t0).state == "CLOSED"
    assert cb.record_failure("geoapify", now=t0) == "CLOSED"
    assert cb.record_failure("geoapify", now=t0) == "OPEN"
    opened = cb.check("geoapify", now=t0 + timedelta(seconds=10))
    assert opened.allowed is False
    assert opened.state == "OPEN"
    assert opened.retry_after_seconds == 20
    half_open = cb.check("geoapify", now=t0 + timedelta(seconds=31))
    assert half_open.allowed is True
    assert half_open.state == "HALF_OPEN"
    cb.record_success("geoapify")
    assert cb.check("geoapify", now=t0 + timedelta(seconds=32)).state == "CLOSED"

    # Daily quota guard: 85% warning, 95% open, resets next UTC midnight.
    quota = DailyQuotaGuard(daily_limit=20, warn_ratio=0.85, open_ratio=0.95)
    for _ in range(16):
        dec = quota.check_and_consume("geoapify", now=t0)
        assert dec.allowed is True and dec.status == "OK"
    for _ in range(3):
        dec = quota.check_and_consume("geoapify", now=t0)
        assert dec.allowed is True and dec.status == "WARNING"
    blocked = quota.check_and_consume("geoapify", now=t0)
    assert blocked.allowed is False
    assert blocked.status == "OPEN"
    assert blocked.retry_after_seconds is not None and blocked.retry_after_seconds > 0
    next_day = quota.check_and_consume("geoapify", now=t0 + timedelta(days=1))
    assert next_day.allowed is True and next_day.status == "OK"

    # Per-account sliding-window rate limiter.
    rl = AccountRateLimiter(max_requests=2, window_seconds=10)
    assert rl.check_and_record("acct-1", now=t0).allowed is True
    assert rl.check_and_record("acct-1", now=t0 + timedelta(seconds=2)).allowed is True
    denied = rl.check_and_record("acct-1", now=t0 + timedelta(seconds=4))
    assert denied.allowed is False
    assert denied.retry_after_seconds == 6
    assert rl.check_and_record("acct-2", now=t0 + timedelta(seconds=4)).allowed is True
    assert rl.check_and_record("acct-1", now=t0 + timedelta(seconds=11)).allowed is True


def test_map_provider_settings_validation_and_secret_redaction() -> None:
    local_default = load_app_settings(env_file=None)
    assert local_default.map_provider == MapProvider.NONE
    assert local_default.routing_provider == RoutingProvider.NONE
    assert local_default.geoapify_api_key is None
    assert local_default.ors_api_key is None
    assert local_default.redacted_summary()["map_provider"] == "none"
    assert local_default.redacted_summary()["geoapify_api_key_configured"] is False

    # Geoapify requires API key; ORS requires API key.
    with pytest.raises(SettingsValidationError, match="TP_GEOAPIFY_API_KEY"):
        load_app_settings(env_file=None, map_provider=MapProvider.GEOAPIFY)
    with pytest.raises(SettingsValidationError, match="TP_ORS_API_KEY"):
        load_app_settings(env_file=None, routing_provider=RoutingProvider.ORS)

    # Configured secret never leaks in redacted_summary.
    with_keys = load_app_settings(
        env_file=None,
        map_provider=MapProvider.GEOAPIFY,
        routing_provider=RoutingProvider.ORS,
        geoapify_api_key="geoapify-secret-xyz",
        ors_api_key="ors-secret-abc",
    )
    summary = str(with_keys.redacted_summary())
    assert "geoapify-secret-xyz" not in summary
    assert "ors-secret-abc" not in summary
    assert with_keys.redacted_summary()["geoapify_api_key_configured"] is True
    assert with_keys.redacted_summary()["ors_api_key_configured"] is True

    # Photon and Nominatim are forbidden in staging/production (ADR-008 Option E).
    for forbidden in (MapProvider.PHOTON, MapProvider.NOMINATIM):
        with pytest.raises(SettingsValidationError, match="TP_MAP_PROVIDER"):
            load_app_settings(
                env_file=None,
                environment=Environment.PRODUCTION,
                trusted_hosts=("api.travelpartner.example",),
                database_enabled=True,
                database_url="postgresql+psycopg://app:secret@db.internal:5432/travel",
                auth_enabled=True,
                auth_issuer="https://auth.example.com",
                auth_audience=("authenticated",),
                auth_jwks_url="https://auth.example.com/.well-known/jwks.json",
                auth_algorithms=(AuthAlgorithm.ES256,),
                storage_provider=StorageProvider.SUPABASE,
                supabase_url="https://proj.supabase.co",
                supabase_storage_bucket="vault",
                supabase_storage_key="supa-secret",
                map_provider=forbidden,
            )
