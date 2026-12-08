from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.api.strict_json import StrictJsonRoute
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.presentation.schemas import (
    MaterializationPreviewResponse,
    PreviewMaterializeDatesRequest,
    PreviewPlanStructureRequest,
    StructureImpactPreviewResponse,
    TripPlanResponse,
)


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
    """Create read-only Planning/Active TripPlan, Structural Preview, and Date Preview routes."""
    router = APIRouter(prefix="/api/v1/trips", tags=["Itinerary"], route_class=StrictJsonRoute)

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

    @router.post(
        "/{trip_id}/structure/preview",
        operation_id="previewStructureChange",
        summary="Preview a structural edit on a Planning/Active TripPlan",
        description=(
            "Pure, non-mutating Phase-1 impact preview for any TripPlan structural command "
            "(InsertTripLeg, RemoveTripLeg, MoveTripLeg, AddDayTrip, ScheduleDayTrip, "
            "RemoveDayTrip, PromoteDayTripToTripLeg, ApplyScheduleProposal, FullDaySwap) "
            "returning HardBooking/transit/Day-Trip impacts, blocking reasons, and a "
            "server-signed preview_token."
        ),
        response_model=StructureImpactPreviewResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid/unsupported command or trip not in PLANNING/ACTIVE."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def preview_structure_change_route(
        trip_id: UUID,
        payload: PreviewPlanStructureRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> StructureImpactPreviewResponse:
        result = await service.preview_structure_change(
            principal,
            trip_id=trip_id,
            raw_command=payload.command,
        )
        return StructureImpactPreviewResponse.from_result(result)

    @router.post(
        "/{trip_id}/dates/materialize/preview",
        operation_id="previewMaterializeTripDates",
        summary="Preview RELATIVE_DAY -> FIXED_LOCAL/FIXED_INSTANT date materialization",
        description=(
            "Pure Phase-1 TIME-01 preview mapping TripPlan relative days onto real IANA calendar "
            "dates with DST gap/fold diagnostics, out-of-range checks, tzdb_version, JCS "
            "preview_hash, and a server-signed preview_token."
        ),
        response_model=MaterializationPreviewResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid date/resolutions or trip not in PLANNING/ACTIVE."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def preview_materialize_trip_dates_route(
        trip_id: UUID,
        payload: PreviewMaterializeDatesRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> MaterializationPreviewResponse:
        result = await service.preview_materialize_trip_dates(
            principal,
            trip_id=trip_id,
            raw_trip_start_date=payload.trip_start_date,
            raw_resolutions=payload.resolutions,
        )
        return MaterializationPreviewResponse.from_result(result)

    return router
