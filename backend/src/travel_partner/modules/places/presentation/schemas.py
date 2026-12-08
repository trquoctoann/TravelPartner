"""Strict Pydantic request/response schemas for Places, Routing, and Trip Wishlist endpoints."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from travel_partner.modules.places.application.service import (
    PlaceSearchItemResult,
    PlaceSearchResult,
    ProviderStatusCode,
    ReverseGeocodeResult,
    RoutingEstimateResult,
    TripWishlistItemView,
    TripWishlistListResult,
)
from travel_partner.modules.places.domain.entities import (
    DuplicateCandidate,
    DuplicateMatchReason,
    LegAssignmentStatus,
    PlaceCandidate,
    PlaceSourceType,
    RouteDurationEstimate,
    RoutingSourceType,
    RoutingTransportMode,
    StoredPlace,
    WishlistPriority,
)


def _reject_bool_or_str_float(value: Any) -> Any:
    if isinstance(value, (bool, str)):
        raise ValueError("Coordinate must be a finite JSON number.")
    if isinstance(value, (int, float)) and not math.isfinite(float(value)):
        raise ValueError("Coordinate must be finite.")
    return value


class ReverseGeocodeRequest(BaseModel):
    """Strict request payload for POST /api/v1/places/reverse."""

    model_config = ConfigDict(extra="forbid")

    latitude: float = Field(ge=-90.0, le=90.0, description="WGS-84 latitude in degrees (-90..90).")
    longitude: float = Field(
        ge=-180.0, le=180.0, description="WGS-84 longitude in degrees (-180..180)."
    )
    language: str | None = Field(
        default=None,
        min_length=1,
        max_length=16,
        description="Optional short BCP-47 preferred language tag (e.g., en, vi, ja).",
    )

    @field_validator("latitude", "longitude", mode="before")
    @classmethod
    def _validate_numeric_coord(cls, value: Any) -> Any:
        return _reject_bool_or_str_float(value)


class RoutingEstimateRequest(BaseModel):
    """Strict request payload for POST /api/v1/routing/estimate."""

    model_config = ConfigDict(extra="forbid")

    origin_latitude: float = Field(ge=-90.0, le=90.0, description="Origin WGS-84 latitude.")
    origin_longitude: float = Field(ge=-180.0, le=180.0, description="Origin WGS-84 longitude.")
    destination_latitude: float = Field(
        ge=-90.0, le=90.0, description="Destination WGS-84 latitude."
    )
    destination_longitude: float = Field(
        ge=-180.0, le=180.0, description="Destination WGS-84 longitude."
    )
    mode: RoutingTransportMode = Field(
        description="Transport mode (CAR, BUS, TRAIN, PLANE, FERRY, WALK, BIKE)."
    )
    allow_offline_fallback: StrictBool = Field(
        default=True,
        description=(
            "When true (default), degrade gracefully to deterministic HAVERSINE_OFFLINE "
            "estimation if the online routing provider is disabled, rate-limited, or unavailable."
        ),
    )

    @field_validator(
        "origin_latitude",
        "origin_longitude",
        "destination_latitude",
        "destination_longitude",
        mode="before",
    )
    @classmethod
    def _validate_numeric_coord(cls, value: Any) -> Any:
        return _reject_bool_or_str_float(value)


class DuplicateCandidateResponse(BaseModel):
    """Potential nearby/matching saved place from caller-scoped 3-step 100m deduplication."""

    place_id: UUID = Field(description="Existing owner-scoped Place UUID.")
    display_name: str = Field(description="Saved place display name.")
    native_name: str | None = Field(default=None, description="Optional saved native-script name.")
    city: str = Field(description="Saved place city name.")
    country_code: str = Field(description="ISO-2 uppercase country code.")
    latitude: float | None = Field(default=None, description="Saved WGS-84 latitude if present.")
    longitude: float | None = Field(default=None, description="Saved WGS-84 longitude if present.")
    source_type: PlaceSourceType = Field(description="Saved place provenance source_type.")
    is_verified: bool = Field(description="False for private Unverified manual places.")
    distance_meters: float | None = Field(
        default=None,
        description="Geodesic distance in meters (null for coordinate-free matches).",
    )
    name_similarity: float = Field(
        description="Case- and Vietnamese-diacritic-insensitive fuzzy similarity in [0, 1]."
    )
    match_reason: DuplicateMatchReason = Field(
        description="EXACT_PROVIDER_ID, PROXIMITY_AND_NAME, or SAME_CITY_AND_NAME."
    )

    @classmethod
    def from_domain(cls, cand: DuplicateCandidate) -> DuplicateCandidateResponse:
        return cls(
            place_id=cand.place_id,
            display_name=cand.display_name,
            native_name=cand.native_name,
            city=cand.city,
            country_code=cand.country_code,
            latitude=cand.latitude,
            longitude=cand.longitude,
            source_type=cand.source_type,
            is_verified=cand.is_verified,
            distance_meters=(
                round(cand.distance_meters, 2) if cand.distance_meters is not None else None
            ),
            name_similarity=round(cand.name_similarity, 4),
            match_reason=cand.match_reason,
        )


class PlaceCandidateResponse(BaseModel):
    """Standardized provider geocoding/search result (not persisted until user selects it)."""

    display_name: str = Field(description="Canonical Unicode place name.")
    native_name: str | None = Field(default=None, description="Optional native-script place name.")
    city: str = Field(description="Resolved city or locality label.")
    country_code: str = Field(description="ISO-2 uppercase country code.")
    iana_timezone: str | None = Field(
        default=None, description="Optional canonical IANA timezone if supplied by provider."
    )
    address: str = Field(description="Formatted street/locality address.")
    category: str = Field(description="Place category label.")
    latitude: float = Field(description="WGS-84 latitude.")
    longitude: float = Field(description="WGS-84 longitude.")
    source_type: PlaceSourceType = Field(description="ADR-008 provenance source_type.")
    source_ref: str = Field(description="Opaque provider/OSM identifier.")
    attribution_text: str = Field(description="Required visible provider/OSM attribution text.")
    observed_at_utc: datetime = Field(description="UTC timestamp when result was fetched.")
    expires_at_utc: datetime | None = Field(
        default=None, description="Optional upstream freshness expiry timestamp."
    )
    opening_hours: dict[str, Any] | None = Field(
        default=None, description="Optional structured opening hours metadata."
    )

    @classmethod
    def from_domain(cls, cand: PlaceCandidate) -> PlaceCandidateResponse:
        return cls(
            display_name=cand.display_name,
            native_name=cand.native_name,
            city=cand.city,
            country_code=cand.country_code,
            iana_timezone=cand.iana_timezone,
            address=cand.address,
            category=cand.category,
            latitude=cand.latitude,
            longitude=cand.longitude,
            source_type=cand.source_type,
            source_ref=cand.source_ref,
            attribution_text=cand.attribution_text,
            observed_at_utc=cand.observed_at_utc,
            expires_at_utc=cand.expires_at_utc,
            opening_hours=dict(cand.opening_hours) if cand.opening_hours is not None else None,
        )


class PlaceSearchItemResponse(BaseModel):
    """Single search suggestion paired with caller-scoped 100m duplicate hints."""

    candidate: PlaceCandidateResponse = Field(description="Standardized provider place candidate.")
    duplicate_matches: list[DuplicateCandidateResponse] = Field(
        description="Caller's own saved places matching by provider ID or <= 100m + fuzzy name."
    )

    @classmethod
    def from_result(cls, item: PlaceSearchItemResult) -> PlaceSearchItemResponse:
        return cls(
            candidate=PlaceCandidateResponse.from_domain(item.candidate),
            duplicate_matches=[
                DuplicateCandidateResponse.from_domain(m) for m in item.duplicate_matches
            ],
        )


class PlaceSearchResponse(BaseModel):
    """Response envelope for GET /api/v1/places/search."""

    items: list[PlaceSearchItemResponse] = Field(
        description="Top geocoding suggestions enriched with owner-scoped duplicate hints."
    )
    provider_status: ProviderStatusCode = Field(
        description="Provider status (OK, CACHED, or DISABLED)."
    )
    attribution_text: str = Field(description="Visible provider/OSM attribution string.")
    cache_hit: bool = Field(description="True when served from server-side non-PII TTL cache.")
    manual_fallback_available: bool = Field(
        default=True,
        description="Always true: manual place entry is always available even offline/outage.",
    )

    @classmethod
    def from_result(cls, res: PlaceSearchResult) -> PlaceSearchResponse:
        return cls(
            items=[PlaceSearchItemResponse.from_result(item) for item in res.items],
            provider_status=res.provider_status,
            attribution_text=res.attribution_text,
            cache_hit=res.cache_hit,
            manual_fallback_available=res.manual_fallback_available,
        )


class ReverseGeocodeResponse(BaseModel):
    """Response envelope for POST /api/v1/places/reverse."""

    candidate: PlaceCandidateResponse | None = Field(
        default=None,
        description="Resolved place candidate at pin coordinates, or null if none/disabled.",
    )
    duplicate_matches: list[DuplicateCandidateResponse] = Field(
        description="Caller's own saved places matching by provider ID or <= 100m + fuzzy name."
    )
    provider_status: ProviderStatusCode = Field(
        description="Provider status (OK, CACHED, or DISABLED)."
    )
    attribution_text: str = Field(description="Visible provider/OSM attribution string.")
    cache_hit: bool = Field(description="True when served from server-side non-PII TTL cache.")
    manual_fallback_available: bool = Field(
        default=True,
        description="Always true: manual place entry is always available.",
    )

    @classmethod
    def from_result(cls, res: ReverseGeocodeResult) -> ReverseGeocodeResponse:
        return cls(
            candidate=(
                PlaceCandidateResponse.from_domain(res.candidate)
                if res.candidate is not None
                else None
            ),
            duplicate_matches=[
                DuplicateCandidateResponse.from_domain(m) for m in res.duplicate_matches
            ],
            provider_status=res.provider_status,
            attribution_text=res.attribution_text,
            cache_hit=res.cache_hit,
            manual_fallback_available=res.manual_fallback_available,
        )


class RouteDurationEstimateResponse(BaseModel):
    """Numeric distance & travel duration estimate with ADR-008 provenance (zero geometries)."""

    mode: RoutingTransportMode = Field(description="Evaluated transport mode.")
    distance_km: float = Field(ge=0.0, description="Estimated travel distance in kilometers.")
    duration_minutes: int = Field(ge=1, description="Estimated travel duration in minutes.")
    source_type: RoutingSourceType = Field(description="ADR-008 routing provenance source_type.")
    source_ref: str = Field(description="Opaque routing profile/estimator reference.")
    attribution_text: str = Field(description="Visible routing attribution or offline label.")
    observed_at_utc: datetime = Field(description="UTC timestamp when estimate was computed.")
    expires_at_utc: datetime | None = Field(default=None, description="Optional expiry timestamp.")
    is_fallback: bool = Field(
        description="True when degraded from online routing to offline Haversine."
    )

    @classmethod
    def from_domain(cls, est: RouteDurationEstimate) -> RouteDurationEstimateResponse:
        return cls(
            mode=est.mode,
            distance_km=round(est.distance_km, 2),
            duration_minutes=est.duration_minutes,
            source_type=est.source_type,
            source_ref=est.source_ref,
            attribution_text=est.attribution_text,
            observed_at_utc=est.observed_at_utc,
            expires_at_utc=est.expires_at_utc,
            is_fallback=est.is_fallback,
        )


class RoutingEstimateResponse(BaseModel):
    """Response envelope for POST /api/v1/routing/estimate."""

    estimate: RouteDurationEstimateResponse = Field(
        description="Numeric travel distance/duration estimate."
    )
    provider_status: ProviderStatusCode = Field(
        description="Provider status (OK, CACHED, or FALLBACK_HAVERSINE)."
    )
    cache_hit: bool = Field(description="True when served from server-side non-PII TTL cache.")

    @classmethod
    def from_result(cls, res: RoutingEstimateResult) -> RoutingEstimateResponse:
        return cls(
            estimate=RouteDurationEstimateResponse.from_domain(res.estimate),
            provider_status=res.provider_status,
            cache_hit=res.cache_hit,
        )


class StoredPlaceResponse(BaseModel):
    """Persisted account-owned Place snapshot resolved inside Trip Wishlist responses."""

    id: UUID = Field(description="Place UUID.")
    display_name: str = Field(description="Canonical Unicode display name.")
    native_name: str | None = Field(default=None, description="Optional native-script name.")
    normalized_name: str = Field(description="Vietnamese-diacritic-folded search/dedup key.")
    city: str = Field(description="City or locality name.")
    city_key: str = Field(description="Canonical city slug shared across repeated-city legs.")
    country_code: str = Field(description="ISO-2 uppercase country code.")
    iana_timezone: str = Field(description="Canonical IANA timezone identifier.")
    address: str = Field(description="Formatted address.")
    category: str = Field(description="Place category label.")
    latitude: float | None = Field(default=None, description="Optional WGS-84 latitude.")
    longitude: float | None = Field(default=None, description="Optional WGS-84 longitude.")
    source_type: PlaceSourceType = Field(description="ADR-008 provenance source_type.")
    source_ref: str | None = Field(default=None, description="Opaque provider/OSM ID if verified.")
    attribution_text: str = Field(description="Visible attribution text.")
    is_verified: bool = Field(description="False for private Unverified manual places.")
    opening_hours: dict[str, Any] | None = Field(
        default=None, description="Default place opening hours metadata."
    )
    observed_at_utc: datetime = Field(description="UTC observation timestamp.")
    expires_at_utc: datetime | None = Field(default=None, description="Optional expiry timestamp.")
    notes: str = Field(description="Private owner place notes.")
    version: int = Field(ge=1, description="Place record version.")

    @classmethod
    def from_domain(cls, place: StoredPlace) -> StoredPlaceResponse:
        return cls(
            id=place.id,
            display_name=place.display_name,
            native_name=place.native_name,
            normalized_name=place.normalized_name,
            city=place.city,
            city_key=place.city_key,
            country_code=place.country_code,
            iana_timezone=place.iana_timezone,
            address=place.address,
            category=place.category,
            latitude=place.latitude,
            longitude=place.longitude,
            source_type=place.source_type,
            source_ref=place.source_ref,
            attribution_text=place.attribution_text,
            is_verified=place.is_verified,
            opening_hours=(dict(place.opening_hours) if place.opening_hours is not None else None),
            observed_at_utc=place.observed_at_utc,
            expires_at_utc=place.expires_at_utc,
            notes=place.notes,
            version=place.version,
        )


class TripWishlistItemResponse(BaseModel):
    """Trip Wishlist entry enriched with resolved Place, shared leg matches, and opening hours."""

    id: UUID = Field(description="Wishlist item UUID.")
    trip_id: UUID = Field(description="Owning Trip UUID.")
    place_id: UUID = Field(description="Linked owned Place UUID.")
    city_key: str = Field(description="Canonical shared city key across repeated-city legs.")
    priority: WishlistPriority = Field(description="MUST_GO or BACKUP.")
    leg_assignments: dict[str, LegAssignmentStatus] = Field(
        description="Per-leg status mapping (leg_key -> UNSCHEDULED | SCHEDULED | SKIPPED)."
    )
    matching_leg_keys: list[str] = Field(
        description="All active TripPlan leg keys sharing this city or explicitly assigned."
    )
    opening_hours_override: dict[str, Any] | None = Field(
        default=None,
        description="Optional trip-specific opening hours override (null inherits Place hours).",
    )
    effective_opening_hours: dict[str, Any] | None = Field(
        default=None,
        description="Resolved opening hours (override if set, else Place opening_hours).",
    )
    opening_hours_overridden: bool = Field(
        description="True when a trip-specific opening hours override is active."
    )
    is_day_trip_expansion_match: bool = Field(
        description="True when included via expand_day_trip_cities=true."
    )
    notes: str = Field(description="Trip-specific wishlist notes.")
    version: int = Field(ge=1, description="Optimistic concurrency version.")
    created_at: datetime = Field(description="UTC creation timestamp.")
    updated_at: datetime = Field(description="UTC last update timestamp.")
    place: StoredPlaceResponse = Field(description="Resolved owned Place metadata and provenance.")

    @classmethod
    def from_view(cls, view: TripWishlistItemView) -> TripWishlistItemResponse:
        return cls(
            id=view.item.id,
            trip_id=view.item.trip_id,
            place_id=view.item.place_id,
            city_key=view.item.city_key,
            priority=view.item.priority,
            leg_assignments=view.item.leg_assignments_dict(),
            matching_leg_keys=list(view.matching_leg_keys),
            opening_hours_override=(
                dict(view.item.opening_hours_override)
                if view.item.opening_hours_override is not None
                else None
            ),
            effective_opening_hours=(
                dict(view.effective_opening_hours)
                if view.effective_opening_hours is not None
                else None
            ),
            opening_hours_overridden=view.opening_hours_overridden,
            is_day_trip_expansion_match=view.is_day_trip_expansion_match,
            notes=view.item.notes,
            version=view.item.version,
            created_at=view.item.created_at,
            updated_at=view.item.updated_at,
            place=StoredPlaceResponse.from_domain(view.place),
        )


class TripWishlistListResponse(BaseModel):
    """Response envelope for GET /api/v1/trips/{trip_id}/wishlist."""

    trip_id: UUID = Field(description="Owning Trip UUID.")
    items: list[TripWishlistItemResponse] = Field(
        description="Filtered active Trip Wishlist items ordered by priority and name."
    )
    applied_city_key: str | None = Field(
        default=None, description="Normalized city_key filter applied, if any."
    )
    applied_leg_key: str | None = Field(
        default=None, description="Resolved TripLeg key filter applied, if any."
    )
    expand_day_trip_cities: bool = Field(
        description="Whether attached Day-Trip cities were included in filtering."
    )
    applied_priority: Literal["MUST_GO", "BACKUP"] | None = Field(
        default=None, description="Priority filter applied, if any."
    )

    @classmethod
    def from_result(cls, res: TripWishlistListResult) -> TripWishlistListResponse:
        return cls(
            trip_id=res.trip_id,
            items=[TripWishlistItemResponse.from_view(v) for v in res.items],
            applied_city_key=res.applied_city_key,
            applied_leg_key=res.applied_leg_key,
            expand_day_trip_cities=res.expand_day_trip_cities,
            applied_priority=res.applied_priority,
        )
