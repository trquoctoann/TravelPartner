from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.api.strict_json import StrictJsonRoute
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.presentation.schemas import (
    DisruptionRecoveryPreviewResponse,
    ExecutionPreviewRequest,
    MaterializationPreviewResponse,
    PreviewMaterializeDatesRequest,
    PreviewPlanStructureRequest,
    RippleShiftPreviewResponse,
    StructureImpactPreviewResponse,
    TransportSwitchPreviewResponse,
    TripBookingsResponse,
    TripConflictsResponse,
    TripLodgingsResponse,
    TripPlanResponse,
    TripScheduleResponse,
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

    @router.get(
        "/{trip_id}/schedule",
        operation_id="getTripSchedule",
        summary="Read normalized active schedule items for an owned Trip",
        description=(
            "Returns active normalized schedule_items alongside authoritative plan_revision "
            "and SourceRevisions without activating or mutating the trip."
        ),
        response_model=TripScheduleResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def get_trip_schedule(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> TripScheduleResponse:
        result = await service.get_trip_schedule(principal, trip_id=trip_id)
        return TripScheduleResponse.from_result(result)

    @router.get(
        "/{trip_id}/bookings",
        operation_id="getTripBookings",
        summary="Read normalized bookings and needs-review entries for an owned Trip",
        description=(
            "Returns active/needs-review/cancelled normalized bookings (redacted confirmation "
            "references only, never raw PNR) and TripPlan needs_review entries."
        ),
        response_model=TripBookingsResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def get_trip_bookings(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> TripBookingsResponse:
        result = await service.get_trip_bookings(principal, trip_id=trip_id)
        return TripBookingsResponse.from_result(result)

    @router.get(
        "/{trip_id}/lodgings",
        operation_id="getTripLodgings",
        summary="Read normalized active trip lodgings for an owned Trip",
        description="Returns active normalized trip_lodgings anchored to TripLegs.",
        response_model=TripLodgingsResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def get_trip_lodgings(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> TripLodgingsResponse:
        result = await service.get_trip_lodgings(principal, trip_id=trip_id)
        return TripLodgingsResponse.from_result(result)

    @router.get(
        "/{trip_id}/conflicts",
        operation_id="getTripConflicts",
        summary="Evaluate live B1 schedule conflicts for an owned Trip",
        description=(
            "Evaluates deterministic Red errors, Yellow warnings, dismissed warnings, and "
            "explicit unknown-data diagnostics over current authoritative DB state."
        ),
        response_model=TripConflictsResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid trip_id or device_timezone."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def get_trip_conflicts(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
        device_timezone: Annotated[str, Query(min_length=1, max_length=64)] = "UTC",
    ) -> TripConflictsResponse:
        result = await service.get_trip_conflicts(
            principal,
            trip_id=trip_id,
            device_timezone=device_timezone,
        )
        return TripConflictsResponse.from_result(result)

    @router.post(
        "/{trip_id}/schedule/ripple-shift/preview",
        operation_id="previewRippleShift",
        summary="Preview a Ripple Shift over scoped flexible schedule items",
        description=(
            "Pure, non-mutating Phase-1 Ripple Shift preview returning shifted item deltas, "
            "protected items, resulting conflicts, preview_input_hash, and signed preview_token."
        ),
        response_model=RippleShiftPreviewResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid preview payload or trip not in PLANNING/ACTIVE."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def preview_ripple_shift_route(
        trip_id: UUID,
        payload: ExecutionPreviewRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> RippleShiftPreviewResponse:
        result = await service.preview_ripple_shift(
            principal,
            trip_id=trip_id,
            raw_request=payload.request,
            raw_manual_travel_estimates=payload.manual_travel_estimates,
            raw_manual_place_availabilities=payload.manual_place_availabilities,
            raw_manual_opening_overrides=payload.manual_opening_overrides,
            device_timezone=payload.device_timezone,
        )
        return RippleShiftPreviewResponse.from_result(result)

    @router.post(
        "/{trip_id}/schedule/disruption/preview",
        operation_id="previewDisruptionRecovery",
        summary="Preview a manual Disruption Recovery over scoped flexible items",
        description=(
            "Pure, non-mutating Phase-1 Disruption Recovery preview returning ranked Backup "
            "candidates, suggestions, conflicts, preview_input_hash, and signed preview_token."
        ),
        response_model=DisruptionRecoveryPreviewResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid preview payload or trip not in PLANNING/ACTIVE."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def preview_disruption_recovery_route(
        trip_id: UUID,
        payload: ExecutionPreviewRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> DisruptionRecoveryPreviewResponse:
        result = await service.preview_disruption_recovery(
            principal,
            trip_id=trip_id,
            raw_request=payload.request,
            raw_manual_travel_estimates=payload.manual_travel_estimates,
            raw_manual_place_availabilities=payload.manual_place_availabilities,
            raw_manual_opening_overrides=payload.manual_opening_overrides,
            device_timezone=payload.device_timezone,
        )
        return DisruptionRecoveryPreviewResponse.from_result(result)

    @router.post(
        "/{trip_id}/schedule/transport-switch/preview",
        operation_id="previewTransportSwitch",
        summary="Preview a Live Transport Switch with duration/cost deltas and conflicts",
        description=(
            "Pure, non-mutating Phase-1 Live Transport Switch preview returning exact minor-unit "
            "cost deltas, HardBooking detach guard, conflicts, preview_input_hash, and token."
        ),
        response_model=TransportSwitchPreviewResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or finalized TripPlan was not found."),
            422: _problem_response("Invalid preview payload or trip not in PLANNING/ACTIVE."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def preview_transport_switch_route(
        trip_id: UUID,
        payload: ExecutionPreviewRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ItineraryService, Depends(_get_itinerary_service)],
    ) -> TransportSwitchPreviewResponse:
        result = await service.preview_transport_switch(
            principal,
            trip_id=trip_id,
            raw_request=payload.request,
            raw_manual_travel_estimates=payload.manual_travel_estimates,
            raw_manual_place_availabilities=payload.manual_place_availabilities,
            raw_manual_opening_overrides=payload.manual_opening_overrides,
            device_timezone=payload.device_timezone,
        )
        return TransportSwitchPreviewResponse.from_result(result)

    return router
