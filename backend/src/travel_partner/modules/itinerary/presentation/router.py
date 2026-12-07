from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.presentation.schemas import TripPlanResponse


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_itinerary_service(request: Request) -> ItineraryService:
    service: ItineraryService | None = getattr(request.app.state, "itinerary_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Itinerary persistence service is unavailable.",
        )
    return service


def create_itinerary_router() -> APIRouter:
    """Create read-only Planning/Active TripPlan routes."""
    router = APIRouter(prefix="/api/v1/trips", tags=["Itinerary"])

    @router.get(
        "/{trip_id}/plan",
        operation_id="getTripPlan",
        summary="Read active finalized TripPlan for an owned Trip",
        description=(
            "Returns the active structured TripPlan including ordered TripLegs, N-1 "
            "InterLegTransits, TripBoundaryTransits, DayTripDestinations, and NeedsReviewEntries."
        ),
        response_model=TripPlanResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def get_trip_plan(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> TripPlanResponse:
        result = await service.get_trip_plan(principal, trip_id=trip_id)
        return TripPlanResponse.from_result(result)

    return router
