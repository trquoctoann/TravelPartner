"""FastAPI routes for Places search, reverse geocoding, routing estimate, and Trip Wishlist."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.api.strict_json import StrictJsonRoute
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.places.application.service import PlacesService
from travel_partner.modules.places.presentation.schemas import (
    PlaceSearchResponse,
    ReverseGeocodeRequest,
    ReverseGeocodeResponse,
    RoutingEstimateRequest,
    RoutingEstimateResponse,
    TripWishlistListResponse,
)


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_places_service(request: Request) -> PlacesService:
    service: PlacesService | None = getattr(request.app.state, "places_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Places service is unavailable.",
        )
    return service


def create_places_router() -> APIRouter:
    """Create ADR-008 geocoding/routing proxy routes and Trip Wishlist read route."""
    router = APIRouter(
        prefix="/api/v1",
        tags=["Places"],
        route_class=StrictJsonRoute,
    )

    @router.get(
        "/places/search",
        operation_id="searchPlaces",
        summary="Search places via ADR-008 provider with 100m owner-scoped duplicate hints",
        description=(
            "Proxies place search through the configured PlaceSearchProvider with non-PII "
            "24h caching, per-account rate limiting, circuit breaking, and owner-scoped 100m "
            "Vietnamese diacritic-insensitive duplicate hints. Never exposes vendor API keys."
        ),
        response_model=PlaceSearchResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing places:read scope."),
            422: _problem_response("Invalid search query or coordinate bias parameters."),
            429: _problem_response("Per-account map search rate limit exceeded."),
            503: _problem_response("Upstream map provider unavailable or circuit breaker open."),
        },
    )
    async def search_places(
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[PlacesService, Depends(_get_places_service)],
        q: str = Query(
            min_length=2,
            max_length=200,
            description="Unicode place search query (recommended client debounce >= 400ms).",
        ),
        near_lat: float | None = Query(
            default=None,
            ge=-90.0,
            le=90.0,
            description="Optional proximity bias WGS-84 latitude (paired with near_lon).",
        ),
        near_lon: float | None = Query(
            default=None,
            ge=-180.0,
            le=180.0,
            description="Optional proximity bias WGS-84 longitude (paired with near_lat).",
        ),
        country_bias: str | None = Query(
            default=None,
            min_length=2,
            max_length=2,
            description="Optional ISO-2 country filter/bias code (e.g., VN, JP).",
        ),
        language: str | None = Query(
            default=None,
            min_length=1,
            max_length=16,
            description="Optional preferred language tag (e.g., en, vi, ja).",
        ),
        limit: int = Query(
            default=5,
            ge=1,
            le=10,
            description="Maximum number of suggestions to return (1..10).",
        ),
    ) -> PlaceSearchResponse:
        res = await service.search_places(
            principal,
            query=q,
            near_lat=near_lat,
            near_lon=near_lon,
            country_bias=country_bias,
            language=language,
            limit=limit,
        )
        return PlaceSearchResponse.from_result(res)

    @router.post(
        "/places/reverse",
        operation_id="reverseGeocodePlace",
        summary="Reverse-geocode WGS-84 pin coordinates with 100m owner-scoped duplicate hints",
        description=(
            "Proxies reverse geocoding through the configured PlaceSearchProvider with non-PII "
            "24h caching, circuit breaking, and owner-scoped 100m duplicate hints."
        ),
        response_model=ReverseGeocodeResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing places:read scope."),
            422: _problem_response("Invalid JSON or WGS-84 coordinate bounds."),
            429: _problem_response("Per-account reverse geocoding rate limit exceeded."),
            503: _problem_response("Upstream map provider unavailable or circuit breaker open."),
        },
    )
    async def reverse_geocode_place(
        body: ReverseGeocodeRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[PlacesService, Depends(_get_places_service)],
    ) -> ReverseGeocodeResponse:
        res = await service.reverse_geocode(
            principal,
            latitude=body.latitude,
            longitude=body.longitude,
            language=body.language,
        )
        return ReverseGeocodeResponse.from_result(res)

    @router.post(
        "/routing/estimate",
        operation_id="estimateTransitDuration",
        summary="Estimate transit distance and duration via ADR-008 provider or Haversine fallback",
        description=(
            "Computes numeric travel distance (km) and duration (minutes) using the configured "
            "RoutingEstimatorProvider for road/walk modes with automatic deterministic "
            "HAVERSINE_OFFLINE fallback on outage, disabled provider, or non-road modes."
        ),
        response_model=RoutingEstimateResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing places:read scope."),
            422: _problem_response("Invalid JSON, coordinate bounds, or transport mode."),
            429: _problem_response("Per-account routing estimation rate limit exceeded."),
            503: _problem_response(
                "Upstream routing provider unavailable when allow_offline_fallback is false."
            ),
        },
    )
    async def estimate_transit_duration(
        body: RoutingEstimateRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[PlacesService, Depends(_get_places_service)],
    ) -> RoutingEstimateResponse:
        res = await service.estimate_routing(
            principal,
            origin_latitude=body.origin_latitude,
            origin_longitude=body.origin_longitude,
            destination_latitude=body.destination_latitude,
            destination_longitude=body.destination_longitude,
            mode=body.mode,
            allow_offline_fallback=body.allow_offline_fallback,
        )
        return RoutingEstimateResponse.from_result(res)

    @router.get(
        "/trips/{trip_id}/wishlist",
        operation_id="listTripWishlist",
        summary="List Trip Wishlist items with city, leg, Day-Trip expansion, and priority filters",
        description=(
            "Returns active Trip Wishlist items enriched with owned Place metadata, provenance, "
            "shared repeated-city TripLeg matches, and effective opening hours."
        ),
        response_model=TripWishlistListResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing places:read scope."),
            404: _problem_response("Trip does not exist or is not owned by the caller."),
            422: _problem_response("Invalid trip_id UUID or query filter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def list_trip_wishlist(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[PlacesService, Depends(_get_places_service)],
        city_key: str | None = Query(
            default=None,
            min_length=1,
            max_length=160,
            description="Optional city name or normalized city slug filter.",
        ),
        leg_id: str | None = Query(
            default=None,
            min_length=1,
            max_length=128,
            description="Optional TripLeg UUID or leg_key filter (shared across same-city legs).",
        ),
        priority: str | None = Query(
            default=None,
            min_length=1,
            max_length=16,
            description="Optional priority filter: MUST_GO or BACKUP.",
        ),
        expand_day_trip_cities: bool = Query(
            default=False,
            description="When true, also include wishlist places in attached Day-Trip cities.",
        ),
    ) -> TripWishlistListResponse:
        res = await service.list_trip_wishlist(
            principal,
            trip_id=trip_id,
            city_key=city_key,
            leg_id=leg_id,
            priority=priority,
            expand_day_trip_cities=expand_day_trip_cities,
        )
        return TripWishlistListResponse.from_result(res)

    return router
