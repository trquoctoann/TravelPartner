from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.trips.application.service import (
    DEFAULT_TRIPS_LIST_LIMIT,
    MAX_TRIPS_LIST_LIMIT,
    TripsService,
)
from travel_partner.modules.trips.presentation.schemas import TripListResponse, TripResponse


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_trips_service(request: Request) -> TripsService:
    service: TripsService | None = getattr(request.app.state, "trips_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Trips persistence service is unavailable.",
        )
    return service


def create_trips_router() -> APIRouter:
    """Create read-only R1.0 Solo Trip routes (writes flow strictly via /api/v1/sync/commands)."""
    router = APIRouter(prefix="/api/v1/trips", tags=["Trips"])

    @router.get(
        "",
        operation_id="listTrips",
        summary="List caller-owned active Solo Trips",
        description=(
            "Returns a cursor-paginated list of the caller's non-deleted Solo Trips with active "
            "ownership membership, ordered by updated_at DESC, id ASC."
        ),
        response_model=TripListResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            422: _problem_response("Invalid limit or cursor query parameter."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def list_trips(
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[TripsService, Depends(_get_trips_service)],
        limit: int = Query(
            default=DEFAULT_TRIPS_LIST_LIMIT,
            ge=1,
            le=MAX_TRIPS_LIST_LIMIT,
            description="Maximum number of active trips to return (1..100).",
        ),
        cursor: str | None = Query(
            default=None,
            description="Opaque pagination cursor returned by a previous listTrips call.",
        ),
    ) -> TripListResponse:
        result = await service.list_trips(principal, limit=limit, cursor=cursor)
        return TripListResponse(
            items=[TripResponse.from_domain(trip) for trip in result.items],
            next_cursor=result.next_cursor,
            has_more=result.has_more,
        )

    @router.get(
        "/{trip_id}",
        operation_id="getTrip",
        summary="Read one owned active Solo Trip",
        description=(
            "Returns a single caller-owned non-deleted Solo Trip. Missing, soft-deleted, "
            "revoked, or cross-account trip UUIDs return 404 NOT_FOUND for RLS concealment."
        ),
        response_model=TripResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            404: _problem_response("Trip does not exist, was deleted, or is not owned by caller."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def get_trip(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[TripsService, Depends(_get_trips_service)],
    ) -> TripResponse:
        trip = await service.get_trip(principal, trip_id=trip_id)
        return TripResponse.from_domain(trip)

    return router
