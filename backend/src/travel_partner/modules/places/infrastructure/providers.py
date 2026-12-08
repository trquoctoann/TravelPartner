"""ADR-008 HTTP provider adapters for geocoding, place search, and road routing.

Implements strict adapter isolation:
- `GeoapifyPlaceSearchAdapter` & `GeoapifyRoutingAdapter` (free tier, 3,000 credits/day)
- `PhotonPlaceSearchAdapter` (zero-key local dev)
- `NominatimPlaceSearchAdapter` (zero-key local dev with 1 req/s pacing + custom User-Agent)
- `OpenRouteServiceRoutingAdapter` (swappable secondary road-routing adapter)
- `DisabledPlaceSearchAdapter` & `DisabledRoutingAdapter` (`none` offline/CI-safe defaults)

Security & reliability invariants:
- `4.0s` upstream timeout; at most `1` retry on transient connection reset for idempotent GETs.
- Raw `httpx` exceptions and request URLs (which may carry `apiKey=...`) are NEVER propagated or
  chained into `MapProviderError` (`raise ... from None`).
- Routing adapters extract strictly numeric `(distance_km, duration_minutes)` + provenance and
  discard all vendor route geometries.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import httpx

from travel_partner.core.clock import Clock
from travel_partner.modules.places.application.ports import (
    MapProviderError,
    MapProviderErrorReason,
)
from travel_partner.modules.places.domain.entities import (
    GeoPoint,
    PlaceCandidate,
    PlaceSourceType,
    RouteDurationEstimate,
    RoutingTransportMode,
)

DEFAULT_MAP_TIMEOUT_SECONDS = 4.0
DEFAULT_NOMINATIM_USER_AGENT = "TravelPartner/0.1 (local-dev; contact@travelpartner.invalid)"

_OSM_ATTRIBUTION = "© OpenStreetMap contributors"
_GEOAPIFY_ATTRIBUTION = "Powered by Geoapify | © OpenStreetMap contributors"
_PHOTON_ATTRIBUTION = "Search by Photon | © OpenStreetMap contributors"
_ORS_ATTRIBUTION = "© openrouteservice.org | © OpenStreetMap contributors"

_GEOAPIFY_MODE_MAP: dict[RoutingTransportMode, str] = {
    "CAR": "drive",
    "BUS": "bus",
    "WALK": "walk",
    "BIKE": "bicycle",
}
_ORS_PROFILE_MAP: dict[RoutingTransportMode, str] = {
    "CAR": "driving-car",
    "BUS": "driving-hgv",
    "WALK": "foot-walking",
    "BIKE": "cycling-regular",
}


def _parse_retry_after(headers: Mapping[str, str]) -> int | None:
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    cleaned = raw.strip()
    if cleaned.isdigit():
        val = int(cleaned)
        if val > 0:
            return min(val, 86_400)
    return None


def _clean_text(raw: object, *, max_len: int = 200, default: str = "") -> str:
    if not isinstance(raw, str):
        return default
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return default
    return cleaned[:max_len]


def _clean_country(raw: object) -> str:
    if isinstance(raw, str):
        code = raw.strip().upper()
        if len(code) == 2 and code.isalpha():
            return code
    return "XX"


def _parse_float(raw: object) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) else None
    if isinstance(raw, str):
        try:
            val = float(raw.strip())
        except ValueError:
            return None
        return val if math.isfinite(val) else None
    return None


async def _send_sanitized_get(
    http_client: httpx.AsyncClient,
    *,
    provider: str,
    url: str,
    params: Mapping[str, Any],
    headers: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_MAP_TIMEOUT_SECONDS,
) -> Any:
    """Execute idempotent GET with 4.0s timeout, <=1 connect-reset retry, and zero key leakage."""
    failure_reason: MapProviderErrorReason | None = None
    retry_after: int | None = None
    timeout = httpx.Timeout(timeout_seconds)

    for attempt in range(2):
        response: httpx.Response | None = None
        should_retry = False
        try:
            response = await http_client.get(
                url,
                params=params,
                headers=headers,
                timeout=timeout,
            )
        except httpx.TimeoutException:
            failure_reason = "timeout"
        except httpx.ConnectError, httpx.RemoteProtocolError:
            if attempt == 0:
                should_retry = True
            else:
                failure_reason = "network_error"
        except httpx.HTTPError:
            failure_reason = "network_error"

        if should_retry:
            continue
        if failure_reason is not None:
            break
        if response is None:
            failure_reason = "network_error"
            break

        if response.status_code == 429:
            failure_reason = "rate_limited"
            retry_after = _parse_retry_after(response.headers)
            break
        if response.status_code >= 500:
            failure_reason = "upstream_5xx"
            break
        if response.status_code >= 400:
            failure_reason = "invalid_response"
            break

        try:
            return response.json()
        except ValueError:
            failure_reason = "invalid_response"
            break

    # Raise outside `except` so Python never retains raw httpx.Request URLs in __context__.
    reason: MapProviderErrorReason = failure_reason or "network_error"
    raise MapProviderError(
        provider=provider,
        reason=reason,
        detail=f"Upstream map provider '{provider}' failed ({reason}).",
        retry_after_seconds=retry_after,
    ) from None


def _build_candidate(
    *,
    display_name: str,
    native_name: str | None,
    city: str,
    country_code: str,
    iana_timezone: str | None,
    address: str,
    category: str,
    latitude: float,
    longitude: float,
    source_type: PlaceSourceType,
    source_ref: str,
    attribution_text: str,
    observed_at_utc: datetime,
) -> PlaceCandidate | None:
    if not display_name or not source_ref:
        return None
    if not (-90.0 <= latitude <= 90.0) or not (-180.0 <= longitude <= 180.0):
        return None
    return PlaceCandidate(
        display_name=display_name,
        native_name=native_name if native_name and native_name != display_name else None,
        city=city or display_name,
        country_code=country_code,
        iana_timezone=iana_timezone,
        address=address,
        category=category or "general",
        latitude=latitude,
        longitude=longitude,
        source_type=source_type,
        source_ref=source_ref,
        attribution_text=attribution_text,
        observed_at_utc=observed_at_utc,
        expires_at_utc=None,
        opening_hours=None,
    )


class DisabledPlaceSearchAdapter:
    """Offline/CI-safe null adapter returning empty/disabled cleanly with zero network I/O."""

    @property
    def provider_name(self) -> str:
        return "none"

    @property
    def is_enabled(self) -> bool:
        return False

    @property
    def attribution_text(self) -> str:
        return ""

    async def search_places(
        self,
        query: str,
        *,
        near_lat: float | None = None,
        near_lon: float | None = None,
        country_bias: str | None = None,
        language: str | None = None,
        limit: int = 5,
    ) -> list[PlaceCandidate]:
        _ = (query, near_lat, near_lon, country_bias, language, limit)
        return []

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        language: str | None = None,
    ) -> PlaceCandidate | None:
        _ = (latitude, longitude, language)
        return None


class GeoapifyPlaceSearchAdapter:
    """Primary online geocoding/autocomplete adapter backed by Geoapify free tier."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        api_key: str,
        clock: Clock,
        timeout_seconds: float = DEFAULT_MAP_TIMEOUT_SECONDS,
        base_url: str = "https://api.geoapify.com/v1/geocode",
    ) -> None:
        self._http = http_client
        self._api_key = api_key
        self._clock = clock
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url.rstrip("/")

    @property
    def provider_name(self) -> str:
        return "geoapify"

    @property
    def is_enabled(self) -> bool:
        return True

    @property
    def attribution_text(self) -> str:
        return _GEOAPIFY_ATTRIBUTION

    def _parse_feature(self, feature: Any, *, now: datetime) -> PlaceCandidate | None:
        if not isinstance(feature, Mapping):
            return None
        props = feature.get("properties")
        if not isinstance(props, Mapping):
            return None
        lat = _parse_float(props.get("lat"))
        lon = _parse_float(props.get("lon"))
        if lat is None or lon is None:
            geom = feature.get("geometry")
            if isinstance(geom, Mapping):
                coords = geom.get("coordinates")
                if isinstance(coords, list) and len(coords) >= 2:
                    lon = _parse_float(coords[0])
                    lat = _parse_float(coords[1])
        if lat is None or lon is None:
            return None

        display_name = _clean_text(
            props.get("name") or props.get("address_line1") or props.get("formatted"),
            max_len=200,
        )
        city = _clean_text(
            props.get("city")
            or props.get("town")
            or props.get("village")
            or props.get("county")
            or props.get("state")
            or display_name,
            max_len=120,
        )
        address = _clean_text(props.get("formatted") or props.get("address_line2"), max_len=400)
        country_code = _clean_country(props.get("country_code"))
        tz_obj = props.get("timezone")
        tz_name: str | None = None
        if isinstance(tz_obj, Mapping):
            raw_tz = tz_obj.get("name")
            if isinstance(raw_tz, str) and raw_tz.strip():
                tz_name = raw_tz.strip()[:64]
        category = _clean_text(
            props.get("result_type") or props.get("category"),
            max_len=64,
            default="general",
        )
        raw_ref = props.get("place_id") or props.get("osm_id")
        source_ref = _clean_text(str(raw_ref) if raw_ref is not None else "", max_len=128)
        if not source_ref:
            source_ref = f"geoapify:{lat:.6f},{lon:.6f}"
        return _build_candidate(
            display_name=display_name,
            native_name=_clean_text(props.get("old_name") or "", max_len=200) or None,
            city=city,
            country_code=country_code,
            iana_timezone=tz_name,
            address=address,
            category=category,
            latitude=lat,
            longitude=lon,
            source_type="PROVIDER_GEOAPIFY",
            source_ref=source_ref,
            attribution_text=_GEOAPIFY_ATTRIBUTION,
            observed_at_utc=now,
        )

    async def search_places(
        self,
        query: str,
        *,
        near_lat: float | None = None,
        near_lon: float | None = None,
        country_bias: str | None = None,
        language: str | None = None,
        limit: int = 5,
    ) -> list[PlaceCandidate]:
        params: dict[str, Any] = {
            "text": query,
            "limit": limit,
            "format": "geojson",
            "apiKey": self._api_key,
        }
        if near_lat is not None and near_lon is not None:
            params["bias"] = f"proximity:{near_lon:.6f},{near_lat:.6f}"
        if country_bias:
            params["filter"] = f"countrycode:{country_bias.lower()}"
        if language:
            params["lang"] = language

        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=f"{self._base_url}/autocomplete",
            params=params,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, Mapping):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream map provider 'geoapify' returned unexpected payload.",
            )
        features = payload.get("features")
        if not isinstance(features, list):
            return []
        now = self._clock.now()
        results: list[PlaceCandidate] = []
        for feat in features:
            parsed = self._parse_feature(feat, now=now)
            if parsed is not None:
                results.append(parsed)
        return results[:limit]

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        language: str | None = None,
    ) -> PlaceCandidate | None:
        params: dict[str, Any] = {
            "lat": f"{latitude:.6f}",
            "lon": f"{longitude:.6f}",
            "format": "geojson",
            "apiKey": self._api_key,
        }
        if language:
            params["lang"] = language

        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=f"{self._base_url}/reverse",
            params=params,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, Mapping):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream map provider 'geoapify' returned unexpected payload.",
            )
        features = payload.get("features")
        if not isinstance(features, list) or not features:
            return None
        return self._parse_feature(features[0], now=self._clock.now())


class PhotonPlaceSearchAdapter:
    """Zero-key local development place search adapter backed by Komoot Photon (OSM)."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        clock: Clock,
        timeout_seconds: float = DEFAULT_MAP_TIMEOUT_SECONDS,
        base_url: str = "https://photon.komoot.io",
    ) -> None:
        self._http = http_client
        self._clock = clock
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url.rstrip("/")

    @property
    def provider_name(self) -> str:
        return "photon"

    @property
    def is_enabled(self) -> bool:
        return True

    @property
    def attribution_text(self) -> str:
        return _PHOTON_ATTRIBUTION

    def _parse_feature(self, feature: Any, *, now: datetime) -> PlaceCandidate | None:
        if not isinstance(feature, Mapping):
            return None
        geom = feature.get("geometry")
        props = feature.get("properties")
        if not isinstance(geom, Mapping) or not isinstance(props, Mapping):
            return None
        coords = geom.get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            return None
        lon = _parse_float(coords[0])
        lat = _parse_float(coords[1])
        if lat is None or lon is None:
            return None

        display_name = _clean_text(
            props.get("name") or props.get("street") or props.get("city"),
            max_len=200,
        )
        city = _clean_text(
            props.get("city") or props.get("county") or props.get("state") or display_name,
            max_len=120,
        )
        addr_parts = [
            _clean_text(props.get(part), max_len=120)
            for part in ("housenumber", "street", "district", "city", "state", "country")
        ]
        address = ", ".join(p for p in addr_parts if p)[:400]
        country_code = _clean_country(props.get("countrycode"))
        category = _clean_text(
            props.get("osm_value") or props.get("osm_key") or props.get("type"),
            max_len=64,
            default="general",
        )
        osm_type = _clean_text(props.get("osm_type"), max_len=8, default="N")
        osm_id = props.get("osm_id")
        source_ref = (
            f"osm:{osm_type}:{osm_id}" if osm_id is not None else f"photon:{lat:.6f},{lon:.6f}"
        )
        return _build_candidate(
            display_name=display_name,
            native_name=None,
            city=city,
            country_code=country_code,
            iana_timezone=None,
            address=address,
            category=category,
            latitude=lat,
            longitude=lon,
            source_type="PROVIDER_PHOTON",
            source_ref=source_ref,
            attribution_text=_PHOTON_ATTRIBUTION,
            observed_at_utc=now,
        )

    async def search_places(
        self,
        query: str,
        *,
        near_lat: float | None = None,
        near_lon: float | None = None,
        country_bias: str | None = None,
        language: str | None = None,
        limit: int = 5,
    ) -> list[PlaceCandidate]:
        _ = country_bias  # Photon does not support hard country filters; bias via proximity/lang.
        params: dict[str, Any] = {"q": query, "limit": limit}
        if near_lat is not None and near_lon is not None:
            params["lat"] = f"{near_lat:.6f}"
            params["lon"] = f"{near_lon:.6f}"
        if language and language in {"en", "de", "fr"}:
            params["lang"] = language

        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=f"{self._base_url}/api",
            params=params,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, Mapping):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream map provider 'photon' returned unexpected payload.",
            )
        features = payload.get("features")
        if not isinstance(features, list):
            return []
        now = self._clock.now()
        results: list[PlaceCandidate] = []
        for feat in features:
            parsed = self._parse_feature(feat, now=now)
            if parsed is not None:
                results.append(parsed)
        return results[:limit]

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        language: str | None = None,
    ) -> PlaceCandidate | None:
        params: dict[str, Any] = {
            "lat": f"{latitude:.6f}",
            "lon": f"{longitude:.6f}",
        }
        if language and language in {"en", "de", "fr"}:
            params["lang"] = language

        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=f"{self._base_url}/reverse",
            params=params,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, Mapping):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream map provider 'photon' returned unexpected payload.",
            )
        features = payload.get("features")
        if not isinstance(features, list) or not features:
            return None
        return self._parse_feature(features[0], now=self._clock.now())


class NominatimPlaceSearchAdapter:
    """Zero-key local dev adapter honoring Nominatim's strict 1 req/s + custom User-Agent policy."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        clock: Clock,
        user_agent: str = DEFAULT_NOMINATIM_USER_AGENT,
        min_interval_seconds: float = 1.0,
        timeout_seconds: float = DEFAULT_MAP_TIMEOUT_SECONDS,
        base_url: str = "https://nominatim.openstreetmap.org",
    ) -> None:
        self._http = http_client
        self._clock = clock
        self._user_agent = user_agent.strip() or DEFAULT_NOMINATIM_USER_AGENT
        self._min_interval_seconds = max(0.0, float(min_interval_seconds))
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url.rstrip("/")
        self._pace_lock = asyncio.Lock()
        self._last_request_monotonic: float | None = None

    @property
    def provider_name(self) -> str:
        return "nominatim"

    @property
    def is_enabled(self) -> bool:
        return True

    @property
    def attribution_text(self) -> str:
        return _OSM_ATTRIBUTION

    async def _pace_request(self) -> None:
        if self._min_interval_seconds <= 0.0:
            return
        async with self._pace_lock:
            now_mono = time.monotonic()
            if self._last_request_monotonic is not None:
                elapsed = now_mono - self._last_request_monotonic
                wait = self._min_interval_seconds - elapsed
                if wait > 0.0:
                    await asyncio.sleep(wait)
            self._last_request_monotonic = time.monotonic()

    def _parse_item(self, item: Any, *, now: datetime) -> PlaceCandidate | None:
        if not isinstance(item, Mapping):
            return None
        lat = _parse_float(item.get("lat"))
        lon = _parse_float(item.get("lon"))
        if lat is None or lon is None:
            return None
        addr = item.get("address")
        addr_map: Mapping[str, Any] = addr if isinstance(addr, Mapping) else {}
        display_name = _clean_text(
            item.get("name") or item.get("display_name"),
            max_len=200,
        )
        city = _clean_text(
            addr_map.get("city")
            or addr_map.get("town")
            or addr_map.get("village")
            or addr_map.get("state")
            or display_name,
            max_len=120,
        )
        address = _clean_text(item.get("display_name"), max_len=400)
        country_code = _clean_country(addr_map.get("country_code"))
        category = _clean_text(
            item.get("type") or item.get("class"),
            max_len=64,
            default="general",
        )
        place_id = item.get("place_id") or item.get("osm_id")
        source_ref = (
            f"nominatim:{place_id}" if place_id is not None else f"nominatim:{lat:.6f},{lon:.6f}"
        )
        return _build_candidate(
            display_name=display_name,
            native_name=None,
            city=city,
            country_code=country_code,
            iana_timezone=None,
            address=address,
            category=category,
            latitude=lat,
            longitude=lon,
            source_type="PROVIDER_NOMINATIM",
            source_ref=source_ref,
            attribution_text=_OSM_ATTRIBUTION,
            observed_at_utc=now,
        )

    async def search_places(
        self,
        query: str,
        *,
        near_lat: float | None = None,
        near_lon: float | None = None,
        country_bias: str | None = None,
        language: str | None = None,
        limit: int = 5,
    ) -> list[PlaceCandidate]:
        _ = (near_lat, near_lon)
        await self._pace_request()
        params: dict[str, Any] = {
            "q": query,
            "format": "jsonv2",
            "addressdetails": 1,
            "limit": limit,
        }
        if country_bias:
            params["countrycodes"] = country_bias.lower()
        headers = {"User-Agent": self._user_agent}
        if language:
            headers["Accept-Language"] = language

        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=f"{self._base_url}/search",
            params=params,
            headers=headers,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, list):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream map provider 'nominatim' returned unexpected payload.",
            )
        now = self._clock.now()
        results: list[PlaceCandidate] = []
        for item in payload:
            parsed = self._parse_item(item, now=now)
            if parsed is not None:
                results.append(parsed)
        return results[:limit]

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        language: str | None = None,
    ) -> PlaceCandidate | None:
        await self._pace_request()
        params: dict[str, Any] = {
            "lat": f"{latitude:.6f}",
            "lon": f"{longitude:.6f}",
            "format": "jsonv2",
            "addressdetails": 1,
        }
        headers = {"User-Agent": self._user_agent}
        if language:
            headers["Accept-Language"] = language

        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=f"{self._base_url}/reverse",
            params=params,
            headers=headers,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, Mapping):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream map provider 'nominatim' returned unexpected payload.",
            )
        if "error" in payload:
            return None
        return self._parse_item(payload, now=self._clock.now())


class DisabledRoutingAdapter:
    """Offline/CI-safe null routing adapter delegating cleanly to Haversine fallback."""

    @property
    def provider_name(self) -> str:
        return "none"

    @property
    def is_enabled(self) -> bool:
        return False

    async def estimate_route(
        self,
        origin: GeoPoint,
        destination: GeoPoint,
        *,
        mode: RoutingTransportMode,
    ) -> RouteDurationEstimate | None:
        _ = (origin, destination, mode)
        return None


class GeoapifyRoutingAdapter:
    """Primary online road-routing duration estimator (extracts numeric metrics only)."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        api_key: str,
        clock: Clock,
        timeout_seconds: float = DEFAULT_MAP_TIMEOUT_SECONDS,
        base_url: str = "https://api.geoapify.com/v1/routing",
    ) -> None:
        self._http = http_client
        self._api_key = api_key
        self._clock = clock
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url.rstrip("/")

    @property
    def provider_name(self) -> str:
        return "geoapify"

    @property
    def is_enabled(self) -> bool:
        return True

    async def estimate_route(
        self,
        origin: GeoPoint,
        destination: GeoPoint,
        *,
        mode: RoutingTransportMode,
    ) -> RouteDurationEstimate | None:
        geoapify_mode = _GEOAPIFY_MODE_MAP.get(mode)
        if geoapify_mode is None:
            return None
        params: dict[str, Any] = {
            "waypoints": (
                f"{origin.latitude:.6f},{origin.longitude:.6f}|"
                f"{destination.latitude:.6f},{destination.longitude:.6f}"
            ),
            "mode": geoapify_mode,
            "apiKey": self._api_key,
        }
        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=self._base_url,
            params=params,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, Mapping):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream routing provider 'geoapify' returned unexpected payload.",
            )
        features = payload.get("features")
        if not isinstance(features, list) or not features:
            return None
        first = features[0]
        props = first.get("properties") if isinstance(first, Mapping) else None
        if not isinstance(props, Mapping):
            return None
        dist_m = _parse_float(props.get("distance"))
        time_s = _parse_float(props.get("time"))
        if dist_m is None or time_s is None or dist_m < 0.0 or time_s < 0.0:
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream routing provider 'geoapify' omitted distance/time metrics.",
            )
        return RouteDurationEstimate(
            mode=mode,
            distance_km=round(dist_m / 1000.0, 2),
            duration_minutes=max(1, math.ceil(time_s / 60.0)),
            source_type="PROVIDER_GEOAPIFY",
            source_ref=f"geoapify:{geoapify_mode}",
            attribution_text=_GEOAPIFY_ATTRIBUTION,
            observed_at_utc=self._clock.now(),
            expires_at_utc=None,
            is_fallback=False,
        )


class OpenRouteServiceRoutingAdapter:
    """Swappable secondary online road-routing estimator (extracts numeric metrics only)."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        api_key: str,
        clock: Clock,
        timeout_seconds: float = DEFAULT_MAP_TIMEOUT_SECONDS,
        base_url: str = "https://api.openrouteservice.org/v2/directions",
    ) -> None:
        self._http = http_client
        self._api_key = api_key
        self._clock = clock
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url.rstrip("/")

    @property
    def provider_name(self) -> str:
        return "ors"

    @property
    def is_enabled(self) -> bool:
        return True

    async def estimate_route(
        self,
        origin: GeoPoint,
        destination: GeoPoint,
        *,
        mode: RoutingTransportMode,
    ) -> RouteDurationEstimate | None:
        profile = _ORS_PROFILE_MAP.get(mode)
        if profile is None:
            return None
        params: dict[str, Any] = {
            "start": f"{origin.longitude:.6f},{origin.latitude:.6f}",
            "end": f"{destination.longitude:.6f},{destination.latitude:.6f}",
        }
        headers = {"Authorization": self._api_key}
        payload = await _send_sanitized_get(
            self._http,
            provider=self.provider_name,
            url=f"{self._base_url}/{profile}",
            params=params,
            headers=headers,
            timeout_seconds=self._timeout_seconds,
        )
        if not isinstance(payload, Mapping):
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream routing provider 'ors' returned unexpected payload.",
            )
        features = payload.get("features")
        if not isinstance(features, list) or not features:
            return None
        first = features[0]
        props = first.get("properties") if isinstance(first, Mapping) else None
        summary = props.get("summary") if isinstance(props, Mapping) else None
        if not isinstance(summary, Mapping):
            return None
        dist_m = _parse_float(summary.get("distance"))
        time_s = _parse_float(summary.get("duration"))
        if dist_m is None or time_s is None or dist_m < 0.0 or time_s < 0.0:
            raise MapProviderError(
                provider=self.provider_name,
                reason="invalid_response",
                detail="Upstream routing provider 'ors' omitted distance/duration summary.",
            )
        return RouteDurationEstimate(
            mode=mode,
            distance_km=round(dist_m / 1000.0, 2),
            duration_minutes=max(1, math.ceil(time_s / 60.0)),
            source_type="PROVIDER_ORS",
            source_ref=f"ors:{profile}",
            attribution_text=_ORS_ATTRIBUTION,
            observed_at_utc=self._clock.now(),
            expires_at_utc=None,
            is_fallback=False,
        )
