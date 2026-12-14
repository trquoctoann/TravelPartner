from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.api.strict_json import StrictJsonRoute
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.execution.application.service import ExecutionService
from travel_partner.modules.execution.presentation.schemas import (
    TripChecklistResponse,
    TripTodayResponse,
)


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_execution_service(request: Request) -> ExecutionService:
    service: ExecutionService | None = getattr(request.app.state, "execution_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Execution persistence service is unavailable.",
        )
    return service


def create_execution_router() -> APIRouter:
    """Create read-only Solo Checklist and Today projection routes."""
    router = APIRouter(prefix="/api/v1/trips", tags=["Execution"], route_class=StrictJsonRoute)

    @router.get(
        "/{trip_id}/checklist",
        operation_id="listTripChecklist",
        summary="List active manual checklist items for an owned Trip",
        description=(
            "Returns active trip-scoped manual checklist items decoupled from TripPlan "
            "structural revision locking."
        ),
        response_model=TripChecklistResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip was not found."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def list_trip_checklist(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ExecutionService, Depends(_get_execution_service)],
    ) -> TripChecklistResponse:
        result = await service.list_trip_checklist(principal, trip_id=trip_id)
        return TripChecklistResponse.from_result(result)

    @router.get(
        "/{trip_id}/today",
        operation_id="getTripToday",
        summary="Read non-mutating Today projection for an owned Trip",
        description=(
            "Returns UTC-ordered schedule items, active leg context, timezone dividers, and "
            "effective trip state evaluated strictly by UTC boundary instants without mutating "
            "or activating the trip."
        ),
        response_model=TripTodayResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip was not found."),
            422: _problem_response("Invalid trip_id or device_timezone."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def get_trip_today(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ExecutionService, Depends(_get_execution_service)],
        device_timezone: Annotated[str, Query(min_length=1, max_length=64)] = "UTC",
    ) -> TripTodayResponse:
        result = await service.get_trip_today(
            principal,
            trip_id=trip_id,
            device_timezone=device_timezone,
        )
        return TripTodayResponse.from_result(result)

    return router
