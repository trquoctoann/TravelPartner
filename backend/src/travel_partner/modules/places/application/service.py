"""Application service for Place Search, Reverse Geocoding, Routing Estimate, and Trip Wishlist.

Enforces signed session checks, `R1PolicyAuthorizer` scopes (`places:read`), per-account rate
limiting, non-PII response caching, circuit breaking, daily quota guards, owner-scoped 100m
Vietnamese diacritic-insensitive duplicate hints, and deterministic offline Haversine fallback.
Zero DB connections are held open across external provider HTTP calls.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal, require_authorized
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.service import (
    resolve_authenticated_account_session,
)
from travel_partner.modules.places.application.ports import (
    MapMetricsObserver,
    MapProviderError,
    PlaceSearchProvider,
    PlacesReadUnitOfWork,
    PlacesReadUnitOfWorkFactory,
    RoutingEstimatorProvider,
)
from travel_partner.modules.places.application.resilience import (
    REVERSE_CACHE_TTL,
    ROUTING_CACHE_TTL,
    SEARCH_CACHE_TTL,
    AccountRateLimiter,
    DailyQuotaGuard,
    MapCircuitBreaker,
    build_reverse_cache_key,
    build_route_cache_key,
    build_search_cache_key,
)
from travel_partner.modules.places.domain.deduplication import (
    DUPLICATE_RADIUS_METERS,
    find_duplicate_candidates,
    normalize_city_key,
)
from travel_partner.modules.places.domain.entities import (
    ROAD_ROUTING_MODES,
    VALID_ROUTING_MODES,
    VALID_WISHLIST_PRIORITIES,
    DuplicateCandidate,
    GeoPoint,
    PlaceCandidate,
    PlaceSourceType,
    RouteDurationEstimate,
    RoutingSourceType,
    RoutingTransportMode,
    StoredPlace,
    StoredTripWishlistItem,
    WishlistPriority,
    validate_country_code,
    validate_place_name,
    validate_wgs84_coordinate,
)
from travel_partner.modules.places.domain.locality import (
    localities_match,
    resolve_canonical_city_key,
)
from travel_partner.modules.places.domain.routing import estimate_haversine_route
from travel_partner.modules.trips.domain.entities import MembershipStatus

ProviderStatusCode = Literal[
    "OK",
    "CACHED",
    "DISABLED",
    "FALLBACK_HAVERSINE",
    "CIRCUIT_OPEN",
    "QUOTA_EXHAUSTED",
    "UPSTREAM_RATE_LIMITED",
    "UPSTREAM_UNAVAILABLE",
]


@dataclass(frozen=True, slots=True)
class PlaceSearchItemResult:
    candidate: PlaceCandidate
    duplicate_matches: tuple[DuplicateCandidate, ...]


@dataclass(frozen=True, slots=True)
class PlaceSearchResult:
    items: tuple[PlaceSearchItemResult, ...]
    provider_status: ProviderStatusCode
    attribution_text: str
    cache_hit: bool
    manual_fallback_available: bool = True


@dataclass(frozen=True, slots=True)
class ReverseGeocodeResult:
    candidate: PlaceCandidate | None
    duplicate_matches: tuple[DuplicateCandidate, ...]
    provider_status: ProviderStatusCode
    attribution_text: str
    cache_hit: bool
    manual_fallback_available: bool = True


@dataclass(frozen=True, slots=True)
class RoutingEstimateResult:
    estimate: RouteDurationEstimate
    provider_status: ProviderStatusCode
    cache_hit: bool


@dataclass(frozen=True, slots=True)
class TripWishlistItemView:
    item: StoredTripWishlistItem
    place: StoredPlace
    effective_opening_hours: dict[str, Any] | None
    opening_hours_overridden: bool
    matching_leg_keys: tuple[str, ...]
    is_day_trip_expansion_match: bool


@dataclass(frozen=True, slots=True)
class TripWishlistListResult:
    trip_id: UUID
    items: tuple[TripWishlistItemView, ...]
    applied_city_key: str | None
    applied_leg_key: str | None
    expand_day_trip_cities: bool
    applied_priority: WishlistPriority | None


class _NoOpMetricsObserver:
    def observe_map_provider_request(
        self,
        *,
        provider: str,
        operation: str,
        outcome: str,
    ) -> None:
        _ = (provider, operation, outcome)

    def observe_map_provider_error(
        self,
        *,
        provider: str,
        operation: str,
        reason: str,
    ) -> None:
        _ = (provider, operation, reason)

    def observe_map_provider_cache_hit(
        self,
        *,
        provider: str,
        operation: str,
    ) -> None:
        _ = (provider, operation)


def _val_err(field: str, code: str, message: str) -> AppError:
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
    )


def _validate_language(raw: str | None, *, field: str) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    if len(cleaned) > 16 or not all(ch.isalnum() or ch in {"-", "_"} for ch in cleaned):
        raise _val_err(field, "string_pattern_mismatch", "Language tag must be a short BCP-47 tag.")
    return cleaned


def _candidate_from_cache(raw: dict[str, Any]) -> PlaceCandidate:
    obs_raw = raw["observed_at_utc"]
    exp_raw = raw.get("expires_at_utc")
    return PlaceCandidate(
        display_name=str(raw["display_name"]),
        native_name=str(raw["native_name"]) if raw.get("native_name") is not None else None,
        city=str(raw["city"]),
        country_code=str(raw["country_code"]),
        iana_timezone=str(raw["iana_timezone"]) if raw.get("iana_timezone") is not None else None,
        address=str(raw["address"]),
        category=str(raw["category"]),
        latitude=float(raw["latitude"]),
        longitude=float(raw["longitude"]),
        source_type=cast(PlaceSourceType, raw["source_type"]),
        source_ref=str(raw["source_ref"]),
        attribution_text=str(raw["attribution_text"]),
        observed_at_utc=datetime.fromisoformat(str(obs_raw)).astimezone(UTC),
        expires_at_utc=(
            datetime.fromisoformat(str(exp_raw)).astimezone(UTC) if exp_raw is not None else None
        ),
        opening_hours=(
            dict(raw["opening_hours"]) if isinstance(raw.get("opening_hours"), dict) else None
        ),
    )


def _route_from_cache(raw: dict[str, Any]) -> RouteDurationEstimate:
    obs_raw = raw["observed_at_utc"]
    exp_raw = raw.get("expires_at_utc")
    return RouteDurationEstimate(
        mode=cast(RoutingTransportMode, raw["mode"]),
        distance_km=float(raw["distance_km"]),
        duration_minutes=int(raw["duration_minutes"]),
        source_type=cast(RoutingSourceType, raw["source_type"]),
        source_ref=str(raw["source_ref"]),
        attribution_text=str(raw["attribution_text"]),
        observed_at_utc=datetime.fromisoformat(str(obs_raw)).astimezone(UTC),
        expires_at_utc=(
            datetime.fromisoformat(str(exp_raw)).astimezone(UTC) if exp_raw is not None else None
        ),
        is_fallback=bool(raw.get("is_fallback", False)),
    )


async def _find_owner_duplicates_for_candidate(
    uow: PlacesReadUnitOfWork,
    candidate: PlaceCandidate,
) -> tuple[DuplicateCandidate, ...]:
    exact = await uow.places.find_places_by_source(
        source_type=candidate.source_type,
        source_ref=candidate.source_ref,
    )
    nearby = await uow.places.find_nearby_places(
        latitude=candidate.latitude,
        longitude=candidate.longitude,
        radius_meters=DUPLICATE_RADIUS_METERS,
    )
    matches = find_duplicate_candidates(
        display_name=candidate.display_name,
        native_name=candidate.native_name,
        city=candidate.city,
        country_code=candidate.country_code,
        latitude=candidate.latitude,
        longitude=candidate.longitude,
        source_type=candidate.source_type,
        source_ref=candidate.source_ref,
        exact_provider_matches=exact,
        nearby_places=nearby,
    )
    return tuple(matches)


def _map_provider_error_to_status(reason: str) -> ProviderStatusCode:
    if reason == "rate_limited":
        return "UPSTREAM_RATE_LIMITED"
    return "UPSTREAM_UNAVAILABLE"


class PlacesService:
    """Orchestrates ADR-008 geocoding/routing proxies, dedup hints, and Trip Wishlist reads."""

    def __init__(
        self,
        *,
        uow_factory: PlacesReadUnitOfWorkFactory,
        authorizer: Authorizer,
        clock: Clock,
        place_provider: PlaceSearchProvider,
        routing_provider: RoutingEstimatorProvider,
        circuit_breaker: MapCircuitBreaker | None = None,
        quota_guard: DailyQuotaGuard | None = None,
        rate_limiter: AccountRateLimiter | None = None,
        metrics: MapMetricsObserver | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer
        self._clock = clock
        self._place_provider = place_provider
        self._routing_provider = routing_provider
        self._circuit = circuit_breaker if circuit_breaker is not None else MapCircuitBreaker()
        self._quota = quota_guard if quota_guard is not None else DailyQuotaGuard()
        self._rate_limiter = rate_limiter if rate_limiter is not None else AccountRateLimiter()
        self._metrics: MapMetricsObserver = (
            metrics if metrics is not None else _NoOpMetricsObserver()
        )

    def _enforce_account_rate_limit(
        self,
        *,
        account_id: UUID,
        provider: str,
        operation: str,
        now: datetime,
    ) -> None:
        decision = self._rate_limiter.check_and_record(str(account_id), now=now)
        if not decision.allowed:
            retry_after = decision.retry_after_seconds or 1
            self._metrics.observe_map_provider_error(
                provider=provider,
                operation=operation,
                reason="account_rate_limited",
            )
            raise AppError(
                code=ErrorCode.RATE_LIMITED,
                detail="Too many map or routing requests; retry shortly or enter details manually.",
                headers={"Retry-After": str(retry_after)},
                extensions={"retry_after_seconds": retry_after},
            )

    async def search_places(
        self,
        principal: Principal,
        *,
        query: str,
        near_lat: float | None = None,
        near_lon: float | None = None,
        country_bias: str | None = None,
        language: str | None = None,
        limit: int = 5,
    ) -> PlaceSearchResult:
        cleaned_query = validate_place_name(query, field="query.q", max_len=200)
        if len(cleaned_query) < 2:
            raise _val_err(
                "query.q",
                "string_too_short",
                "Search query must contain at least 2 characters.",
            )
        if (near_lat is None) != (near_lon is None):
            raise _val_err(
                "query.near_lat",
                "value_error",
                "Both near_lat and near_lon must be provided together.",
            )
        valid_lat = (
            validate_wgs84_coordinate(
                near_lat, field="query.near_lat", min_value=-90.0, max_value=90.0
            )
            if near_lat is not None
            else None
        )
        valid_lon = (
            validate_wgs84_coordinate(
                near_lon, field="query.near_lon", min_value=-180.0, max_value=180.0
            )
            if near_lon is not None
            else None
        )
        valid_country = (
            validate_country_code(country_bias, field="query.country_bias")
            if country_bias is not None and country_bias.strip()
            else None
        )
        valid_lang = _validate_language(language, field="query.language")
        if isinstance(limit, bool) or not (1 <= limit <= 10):
            raise _val_err("query.limit", "value_error", "Limit must be between 1 and 10.")

        now = self._clock.now()
        provider_name = self._place_provider.provider_name
        cache_key = build_search_cache_key(
            provider=provider_name,
            query=cleaned_query,
            near_lat=valid_lat,
            near_lon=valid_lon,
            country_bias=valid_country,
            language=valid_lang,
            limit=limit,
        )

        # Short DB transaction #1: verify session, authorize, check cache.
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="places.search",
                    resource_type="place",
                    resource_id=str(auth.account.id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            self._enforce_account_rate_limit(
                account_id=auth.account.id,
                provider=provider_name,
                operation="search",
                now=now,
            )
            if not self._place_provider.is_enabled:
                self._metrics.observe_map_provider_request(
                    provider=provider_name,
                    operation="search",
                    outcome="disabled",
                )
                return PlaceSearchResult(
                    items=(),
                    provider_status="DISABLED",
                    attribution_text="",
                    cache_hit=False,
                    manual_fallback_available=True,
                )

            cached = await uow.cache.get_fresh_entry(cache_key=cache_key, now=now)
            if cached is not None:
                self._metrics.observe_map_provider_cache_hit(
                    provider=provider_name,
                    operation="search",
                )
                self._metrics.observe_map_provider_request(
                    provider=provider_name,
                    operation="search",
                    outcome="cache_hit",
                )
                candidates = [_candidate_from_cache(row) for row in cached.get("candidates", ())]
                enriched_cached: list[PlaceSearchItemResult] = []
                for cand in candidates:
                    dups = await _find_owner_duplicates_for_candidate(uow, cand)
                    enriched_cached.append(
                        PlaceSearchItemResult(candidate=cand, duplicate_matches=dups)
                    )
                return PlaceSearchResult(
                    items=tuple(enriched_cached),
                    provider_status="CACHED",
                    attribution_text=str(
                        cached.get("attribution_text", self._place_provider.attribution_text)
                    ),
                    cache_hit=True,
                    manual_fallback_available=True,
                )

        # No DB connection held during circuit check, quota guard, or upstream HTTP call.
        cb = self._circuit.check(provider_name, now=now)
        if not cb.allowed:
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="search",
                reason="circuit_open",
            )
            raise AppError(
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail=(
                    "Place search provider is temporarily unavailable; "
                    "add the place manually or retry shortly."
                ),
                headers=(
                    {"Retry-After": str(cb.retry_after_seconds)}
                    if cb.retry_after_seconds is not None
                    else None
                ),
                extensions={
                    "provider_status": "CIRCUIT_OPEN",
                    "retry_after_seconds": cb.retry_after_seconds,
                },
            )

        quota = self._quota.check_and_consume(provider_name, now=now)
        if not quota.allowed:
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="search",
                reason="quota_exhausted",
            )
            raise AppError(
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail=(
                    "Place search daily quota protection is active; "
                    "add the place manually to continue."
                ),
                headers=(
                    {"Retry-After": str(quota.retry_after_seconds)}
                    if quota.retry_after_seconds is not None
                    else None
                ),
                extensions={
                    "provider_status": "QUOTA_EXHAUSTED",
                    "retry_after_seconds": quota.retry_after_seconds,
                },
            )
        if quota.status == "WARNING":
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="search",
                reason="quota_warning",
            )

        try:
            candidates = await self._place_provider.search_places(
                cleaned_query,
                near_lat=valid_lat,
                near_lon=valid_lon,
                country_bias=valid_country,
                language=valid_lang,
                limit=limit,
            )
        except MapProviderError as exc:
            self._circuit.record_failure(
                provider_name,
                now=now,
                open_immediately=exc.reason == "rate_limited",
                retry_after_seconds=exc.retry_after_seconds,
            )
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="search",
                reason=exc.reason,
            )
            self._metrics.observe_map_provider_request(
                provider=provider_name,
                operation="search",
                outcome="error",
            )
            raise AppError(
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail=(
                    "Place search provider could not complete the request; "
                    "add the place manually or retry shortly."
                ),
                headers=(
                    {"Retry-After": str(exc.retry_after_seconds)}
                    if exc.retry_after_seconds is not None
                    else None
                ),
                extensions={
                    "provider_status": _map_provider_error_to_status(exc.reason),
                    "retry_after_seconds": exc.retry_after_seconds,
                },
            ) from exc

        self._circuit.record_success(provider_name)
        self._metrics.observe_map_provider_request(
            provider=provider_name,
            operation="search",
            outcome="success",
        )

        # Short DB transaction #2: persist non-PII cache entry + compute caller-scoped dedup hints.
        attribution = (
            candidates[0].attribution_text if candidates else self._place_provider.attribution_text
        )
        cache_payload = {
            "attribution_text": attribution,
            "candidates": [cand.to_wire_dict() for cand in candidates],
        }
        async with self._uow_factory.open_for_principal(auth.principal) as uow2:
            await uow2.cache.put_entry(
                cache_key=cache_key,
                provider=provider_name,
                operation="search",
                payload_json=cache_payload,
                cached_at=now,
                expires_at=now + SEARCH_CACHE_TTL,
            )
            enriched: list[PlaceSearchItemResult] = []
            for cand in candidates:
                dups = await _find_owner_duplicates_for_candidate(uow2, cand)
                enriched.append(PlaceSearchItemResult(candidate=cand, duplicate_matches=dups))
            await uow2.commit()

        return PlaceSearchResult(
            items=tuple(enriched),
            provider_status="OK",
            attribution_text=attribution,
            cache_hit=False,
            manual_fallback_available=True,
        )

    async def reverse_geocode(
        self,
        principal: Principal,
        *,
        latitude: float,
        longitude: float,
        language: str | None = None,
    ) -> ReverseGeocodeResult:
        valid_lat = validate_wgs84_coordinate(
            latitude, field="body.latitude", min_value=-90.0, max_value=90.0
        )
        valid_lon = validate_wgs84_coordinate(
            longitude, field="body.longitude", min_value=-180.0, max_value=180.0
        )
        valid_lang = _validate_language(language, field="body.language")

        now = self._clock.now()
        provider_name = self._place_provider.provider_name
        cache_key = build_reverse_cache_key(
            provider=provider_name,
            latitude=valid_lat,
            longitude=valid_lon,
            language=valid_lang,
        )

        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="places.reverse",
                    resource_type="place",
                    resource_id=str(auth.account.id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            self._enforce_account_rate_limit(
                account_id=auth.account.id,
                provider=provider_name,
                operation="reverse",
                now=now,
            )
            if not self._place_provider.is_enabled:
                self._metrics.observe_map_provider_request(
                    provider=provider_name,
                    operation="reverse",
                    outcome="disabled",
                )
                return ReverseGeocodeResult(
                    candidate=None,
                    duplicate_matches=(),
                    provider_status="DISABLED",
                    attribution_text="",
                    cache_hit=False,
                    manual_fallback_available=True,
                )

            cached = await uow.cache.get_fresh_entry(cache_key=cache_key, now=now)
            if cached is not None:
                self._metrics.observe_map_provider_cache_hit(
                    provider=provider_name,
                    operation="reverse",
                )
                self._metrics.observe_map_provider_request(
                    provider=provider_name,
                    operation="reverse",
                    outcome="cache_hit",
                )
                raw_cand = cached.get("candidate")
                cand = _candidate_from_cache(raw_cand) if isinstance(raw_cand, dict) else None
                dups = (
                    await _find_owner_duplicates_for_candidate(uow, cand)
                    if cand is not None
                    else ()
                )
                return ReverseGeocodeResult(
                    candidate=cand,
                    duplicate_matches=dups,
                    provider_status="CACHED",
                    attribution_text=str(
                        cached.get("attribution_text", self._place_provider.attribution_text)
                    ),
                    cache_hit=True,
                    manual_fallback_available=True,
                )

        cb = self._circuit.check(provider_name, now=now)
        if not cb.allowed:
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="reverse",
                reason="circuit_open",
            )
            raise AppError(
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail=(
                    "Reverse geocoding provider is temporarily unavailable; "
                    "enter place details manually or retry shortly."
                ),
                headers=(
                    {"Retry-After": str(cb.retry_after_seconds)}
                    if cb.retry_after_seconds is not None
                    else None
                ),
                extensions={
                    "provider_status": "CIRCUIT_OPEN",
                    "retry_after_seconds": cb.retry_after_seconds,
                },
            )

        quota = self._quota.check_and_consume(provider_name, now=now)
        if not quota.allowed:
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="reverse",
                reason="quota_exhausted",
            )
            raise AppError(
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail=(
                    "Reverse geocoding daily quota protection is active; "
                    "enter place details manually to continue."
                ),
                headers=(
                    {"Retry-After": str(quota.retry_after_seconds)}
                    if quota.retry_after_seconds is not None
                    else None
                ),
                extensions={
                    "provider_status": "QUOTA_EXHAUSTED",
                    "retry_after_seconds": quota.retry_after_seconds,
                },
            )
        if quota.status == "WARNING":
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="reverse",
                reason="quota_warning",
            )

        try:
            cand = await self._place_provider.reverse_geocode(
                valid_lat,
                valid_lon,
                language=valid_lang,
            )
        except MapProviderError as exc:
            self._circuit.record_failure(
                provider_name,
                now=now,
                open_immediately=exc.reason == "rate_limited",
                retry_after_seconds=exc.retry_after_seconds,
            )
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="reverse",
                reason=exc.reason,
            )
            self._metrics.observe_map_provider_request(
                provider=provider_name,
                operation="reverse",
                outcome="error",
            )
            raise AppError(
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail=(
                    "Reverse geocoding provider could not complete the request; "
                    "enter place details manually or retry shortly."
                ),
                headers=(
                    {"Retry-After": str(exc.retry_after_seconds)}
                    if exc.retry_after_seconds is not None
                    else None
                ),
                extensions={
                    "provider_status": _map_provider_error_to_status(exc.reason),
                    "retry_after_seconds": exc.retry_after_seconds,
                },
            ) from exc

        self._circuit.record_success(provider_name)
        self._metrics.observe_map_provider_request(
            provider=provider_name,
            operation="reverse",
            outcome="success",
        )
        attribution = (
            cand.attribution_text if cand is not None else self._place_provider.attribution_text
        )
        cache_payload = {
            "attribution_text": attribution,
            "candidate": cand.to_wire_dict() if cand is not None else None,
        }
        async with self._uow_factory.open_for_principal(auth.principal) as uow2:
            await uow2.cache.put_entry(
                cache_key=cache_key,
                provider=provider_name,
                operation="reverse",
                payload_json=cache_payload,
                cached_at=now,
                expires_at=now + REVERSE_CACHE_TTL,
            )
            dups = (
                await _find_owner_duplicates_for_candidate(uow2, cand) if cand is not None else ()
            )
            await uow2.commit()

        return ReverseGeocodeResult(
            candidate=cand,
            duplicate_matches=dups,
            provider_status="OK",
            attribution_text=attribution,
            cache_hit=False,
            manual_fallback_available=True,
        )

    async def estimate_routing(
        self,
        principal: Principal,
        *,
        origin_latitude: float,
        origin_longitude: float,
        destination_latitude: float,
        destination_longitude: float,
        mode: str,
        allow_offline_fallback: bool = True,
    ) -> RoutingEstimateResult:
        o_lat = validate_wgs84_coordinate(
            origin_latitude, field="body.origin_latitude", min_value=-90.0, max_value=90.0
        )
        o_lon = validate_wgs84_coordinate(
            origin_longitude, field="body.origin_longitude", min_value=-180.0, max_value=180.0
        )
        d_lat = validate_wgs84_coordinate(
            destination_latitude,
            field="body.destination_latitude",
            min_value=-90.0,
            max_value=90.0,
        )
        d_lon = validate_wgs84_coordinate(
            destination_longitude,
            field="body.destination_longitude",
            min_value=-180.0,
            max_value=180.0,
        )
        mode_clean = mode.strip().upper()
        if mode_clean not in VALID_ROUTING_MODES:
            raise _val_err("body.mode", "literal_error", "Unsupported routing transport mode.")
        typed_mode = cast(RoutingTransportMode, mode_clean)

        now = self._clock.now()
        provider_name = self._routing_provider.provider_name
        cache_key = build_route_cache_key(
            provider=provider_name,
            origin_lat=o_lat,
            origin_lon=o_lon,
            destination_lat=d_lat,
            destination_lon=d_lon,
            mode=typed_mode,
        )

        def _fallback_or_raise(
            *,
            provider_status: ProviderStatusCode,
            retry_after_seconds: int | None,
        ) -> RoutingEstimateResult:
            if allow_offline_fallback:
                self._metrics.observe_map_provider_request(
                    provider=provider_name,
                    operation="route",
                    outcome="fallback",
                )
                return RoutingEstimateResult(
                    estimate=estimate_haversine_route(
                        origin_lat=o_lat,
                        origin_lon=o_lon,
                        destination_lat=d_lat,
                        destination_lon=d_lon,
                        mode=typed_mode,
                        observed_at_utc=now,
                        is_fallback=True,
                    ),
                    provider_status="FALLBACK_HAVERSINE",
                    cache_hit=False,
                )
            raise AppError(
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail=(
                    "Routing duration provider is unavailable; "
                    "use offline Haversine estimation or enter a manual duration."
                ),
                headers=(
                    {"Retry-After": str(retry_after_seconds)}
                    if retry_after_seconds is not None
                    else None
                ),
                extensions={
                    "provider_status": provider_status,
                    "retry_after_seconds": retry_after_seconds,
                },
            )

        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="routing.estimate",
                    resource_type="routing",
                    resource_id=str(auth.account.id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            self._enforce_account_rate_limit(
                account_id=auth.account.id,
                provider=provider_name,
                operation="route",
                now=now,
            )

            # Non-road modes (PLANE, FERRY, TRAIN) always use calibrated Haversine estimator.
            if typed_mode not in ROAD_ROUTING_MODES:
                self._metrics.observe_map_provider_request(
                    provider="haversine",
                    operation="route",
                    outcome="success",
                )
                return RoutingEstimateResult(
                    estimate=estimate_haversine_route(
                        origin_lat=o_lat,
                        origin_lon=o_lon,
                        destination_lat=d_lat,
                        destination_lon=d_lon,
                        mode=typed_mode,
                        observed_at_utc=now,
                        is_fallback=False,
                    ),
                    provider_status="OK",
                    cache_hit=False,
                )

            if not self._routing_provider.is_enabled:
                if not allow_offline_fallback:
                    self._metrics.observe_map_provider_error(
                        provider=provider_name,
                        operation="route",
                        reason="disabled",
                    )
                return _fallback_or_raise(
                    provider_status="DISABLED",
                    retry_after_seconds=None,
                )

            cached = await uow.cache.get_fresh_entry(cache_key=cache_key, now=now)
            if cached is not None:
                self._metrics.observe_map_provider_cache_hit(
                    provider=provider_name,
                    operation="route",
                )
                self._metrics.observe_map_provider_request(
                    provider=provider_name,
                    operation="route",
                    outcome="cache_hit",
                )
                return RoutingEstimateResult(
                    estimate=_route_from_cache(cached),
                    provider_status="CACHED",
                    cache_hit=True,
                )

        cb = self._circuit.check(provider_name, now=now)
        if not cb.allowed:
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="route",
                reason="circuit_open",
            )
            return _fallback_or_raise(
                provider_status="CIRCUIT_OPEN",
                retry_after_seconds=cb.retry_after_seconds,
            )

        quota = self._quota.check_and_consume(provider_name, now=now)
        if not quota.allowed:
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="route",
                reason="quota_exhausted",
            )
            return _fallback_or_raise(
                provider_status="QUOTA_EXHAUSTED",
                retry_after_seconds=quota.retry_after_seconds,
            )
        if quota.status == "WARNING":
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="route",
                reason="quota_warning",
            )

        try:
            estimate = await self._routing_provider.estimate_route(
                GeoPoint(latitude=o_lat, longitude=o_lon),
                GeoPoint(latitude=d_lat, longitude=d_lon),
                mode=typed_mode,
            )
        except MapProviderError as exc:
            self._circuit.record_failure(
                provider_name,
                now=now,
                open_immediately=exc.reason == "rate_limited",
                retry_after_seconds=exc.retry_after_seconds,
            )
            self._metrics.observe_map_provider_error(
                provider=provider_name,
                operation="route",
                reason=exc.reason,
            )
            self._metrics.observe_map_provider_request(
                provider=provider_name,
                operation="route",
                outcome="error",
            )
            return _fallback_or_raise(
                provider_status=_map_provider_error_to_status(exc.reason),
                retry_after_seconds=exc.retry_after_seconds,
            )

        if estimate is None:
            return _fallback_or_raise(
                provider_status="UPSTREAM_UNAVAILABLE",
                retry_after_seconds=None,
            )

        self._circuit.record_success(provider_name)
        self._metrics.observe_map_provider_request(
            provider=provider_name,
            operation="route",
            outcome="success",
        )
        # Store strictly numeric estimate + provenance in cache (zero raw vendor geometries).
        async with self._uow_factory.open_for_principal(auth.principal) as uow2:
            await uow2.cache.put_entry(
                cache_key=cache_key,
                provider=provider_name,
                operation="route",
                payload_json=estimate.to_wire_dict(),
                cached_at=now,
                expires_at=now + ROUTING_CACHE_TTL,
            )
            await uow2.commit()

        return RoutingEstimateResult(
            estimate=estimate,
            provider_status="OK",
            cache_hit=False,
        )

    async def list_trip_wishlist(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        city_key: str | None = None,
        leg_id: str | None = None,
        priority: str | None = None,
        expand_day_trip_cities: bool = False,
    ) -> TripWishlistListResult:
        normalized_city_filter: str | None = None
        if city_key is not None and city_key.strip():
            normalized_city_filter = normalize_city_key(city_key)
            if not normalized_city_filter:
                raise _val_err(
                    "query.city_key",
                    "value_error",
                    "city_key must contain at least one letter or digit.",
                )

        normalized_priority: WishlistPriority | None = None
        if priority is not None and priority.strip():
            p_upper = priority.strip().upper()
            if p_upper not in VALID_WISHLIST_PRIORITIES:
                raise _val_err(
                    "query.priority",
                    "literal_error",
                    "priority must be MUST_GO or BACKUP.",
                )
            normalized_priority = cast(WishlistPriority, p_upper)

        cleaned_leg_filter = leg_id.strip() if leg_id is not None and leg_id.strip() else None

        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="wishlist.list",
                    resource_type="trip",
                    resource_id=str(trip_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            found = await uow.trips.get_active_by_id(
                owner_account_id=auth.account.id,
                trip_id=trip_id,
            )
            if found is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            trip, membership = found
            if (
                trip.deleted_at is not None
                or trip.owner_account_id != auth.account.id
                or membership.status != MembershipStatus.ACTIVE
            ):
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
            raw_items = await uow.places.list_wishlist_items_for_trip(
                trip_id=trip.id,
                include_deleted=False,
            )
            places_by_id: dict[UUID, StoredPlace] = {}
            for item in raw_items:
                if item.place_id not in places_by_id:
                    found_place = await uow.places.get_place_by_id(place_id=item.place_id)
                    if found_place is not None and found_place.deleted_at is None:
                        places_by_id[item.place_id] = found_place

        # Resolve TripPlan leg + day-trip localities via canonical resolver (BR-03.1/3.2/AC-03.9).
        leg_localities: dict[str, tuple[str, str]] = {}
        day_trips_by_base_leg: dict[str, list[tuple[str, str, str]]] = {}
        resolved_leg_key: str | None = None
        target_leg_locality: tuple[str, str] | None = None
        resolved_day_trip_key: str | None = None
        target_day_trip_locality: tuple[str, str] | None = None
        if plan is not None:
            for leg in plan.legs:
                leg_localities[leg.leg_key] = (leg.city_code, leg.country_code)
                if cleaned_leg_filter is not None and (
                    str(leg.id) == cleaned_leg_filter or leg.leg_key == cleaned_leg_filter
                ):
                    resolved_leg_key = leg.leg_key
                    target_leg_locality = (leg.city_code, leg.country_code)
            for dt in plan.day_trips:
                day_trips_by_base_leg.setdefault(dt.base_leg_key, []).append(
                    (dt.day_trip_key, dt.city_code, dt.country_code)
                )
                if cleaned_leg_filter is not None and (
                    str(dt.id) == cleaned_leg_filter or dt.day_trip_key == cleaned_leg_filter
                ):
                    resolved_day_trip_key = dt.day_trip_key
                    target_day_trip_locality = (dt.city_code, dt.country_code)

        effective_leg_key = (
            resolved_leg_key
            if resolved_leg_key is not None
            else (
                resolved_day_trip_key if resolved_day_trip_key is not None else cleaned_leg_filter
            )
        )

        # Collect attached day-trip localities when filtering by city_key + expand_day_trip_cities.
        expanded_dt_localities_for_city: list[tuple[str, str]] = []
        if expand_day_trip_cities and normalized_city_filter is not None and plan is not None:
            for leg_key, (leg_city, leg_cc) in leg_localities.items():
                if (
                    resolve_canonical_city_key(leg_city, country_code=leg_cc)
                    == normalized_city_filter
                ):
                    for _dt_key, dt_city, dt_cc in day_trips_by_base_leg.get(leg_key, ()):
                        expanded_dt_localities_for_city.append((dt_city, dt_cc))

        views: list[TripWishlistItemView] = []
        for item in raw_items:
            place = places_by_id.get(item.place_id)
            if place is None:
                continue
            if normalized_priority is not None and item.priority != normalized_priority:
                continue

            canonical_place_city_key = resolve_canonical_city_key(
                place.city, country_code=place.country_code
            )
            matching_legs: list[str] = [
                leg_key
                for leg_key, (leg_city, leg_cc) in leg_localities.items()
                if localities_match(place.city, place.country_code, leg_city, leg_cc)
            ]

            is_dt_expansion_match = False

            if normalized_city_filter is not None:
                if canonical_place_city_key == normalized_city_filter:
                    pass
                elif expand_day_trip_cities and any(
                    localities_match(place.city, place.country_code, dt_city, dt_cc)
                    for dt_city, dt_cc in expanded_dt_localities_for_city
                ):
                    is_dt_expansion_match = True
                else:
                    continue

            if effective_leg_key is not None:
                if resolved_leg_key is not None and target_leg_locality is not None:
                    # Direct leg filter matches ONLY places belonging to that leg's locality.
                    if localities_match(
                        place.city,
                        place.country_code,
                        target_leg_locality[0],
                        target_leg_locality[1],
                    ):
                        pass
                    elif expand_day_trip_cities and any(
                        localities_match(place.city, place.country_code, dt_city, dt_cc)
                        for _dt_key, dt_city, dt_cc in day_trips_by_base_leg.get(
                            resolved_leg_key, ()
                        )
                    ):
                        is_dt_expansion_match = True
                    else:
                        continue
                elif resolved_day_trip_key is not None and target_day_trip_locality is not None:
                    if not localities_match(
                        place.city,
                        place.country_code,
                        target_day_trip_locality[0],
                        target_day_trip_locality[1],
                    ):
                        continue
                else:
                    # Unknown leg_id filter yields no matches rather than bypassing locality checks.
                    continue

            effective_hours = (
                dict(item.opening_hours_override)
                if item.opening_hours_override is not None
                else (dict(place.opening_hours) if place.opening_hours is not None else None)
            )
            views.append(
                TripWishlistItemView(
                    item=item,
                    place=place,
                    effective_opening_hours=effective_hours,
                    opening_hours_overridden=item.opening_hours_override is not None,
                    matching_leg_keys=tuple(matching_legs),
                    is_day_trip_expansion_match=is_dt_expansion_match,
                )
            )

        # Deterministic order: MUST_GO before BACKUP, direct before day-trip expansion, name/id.
        views.sort(
            key=lambda v: (
                0 if v.item.priority == "MUST_GO" else 1,
                1 if v.is_day_trip_expansion_match else 0,
                v.place.normalized_name,
                str(v.item.id),
            )
        )
        return TripWishlistListResult(
            trip_id=trip.id,
            items=tuple(views),
            applied_city_key=normalized_city_filter,
            applied_leg_key=effective_leg_key,
            expand_day_trip_cities=expand_day_trip_cities,
            applied_priority=normalized_priority,
        )
