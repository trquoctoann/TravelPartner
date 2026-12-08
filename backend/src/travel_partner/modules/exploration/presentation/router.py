from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.api.strict_json import StrictJsonRoute
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.exploration.application.service import ExplorationService
from travel_partner.modules.exploration.presentation.schemas import (
    CandidateRouteComparisonResponse,
    CandidateRouteImpactPreviewResponse,
    CandidateRouteListResponse,
    PreviewCandidateRouteStructureRequest,
)


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_exploration_service(request: Request) -> ExplorationService:
    service: ExplorationService | None = getattr(request.app.state, "exploration_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Exploration persistence service is unavailable.",
        )
    return service


def create_exploration_router() -> APIRouter:
    """Create read-only Exploring CandidateRoute, Comparison Matrix, and Preview routes."""
    router = APIRouter(prefix="/api/v1/trips", tags=["Exploration"], route_class=StrictJsonRoute)

    @router.get(
        "/{trip_id}/routes",
        operation_id="listCandidateRoutes",
        summary="List caller-owned CandidateRoutes for a Trip",
        description=(
            "Returns active CandidateRoutes for an owned Trip with structural/completeness "
            "validation and 4-level cost rollups in the Trip's base_currency."
        ),
        response_model=CandidateRouteListResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip does not exist, was deleted, or is not owned by caller."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def list_candidate_routes(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ExplorationService, Depends(_get_exploration_service)],
    ) -> CandidateRouteListResponse:
        result = await service.list_candidate_routes(principal, trip_id=trip_id)
        return CandidateRouteListResponse.from_result(result)

    @router.get(
        "/{trip_id}/routes/comparison",
        operation_id="compareCandidateRoutes",
        summary="Compare active CandidateRoutes against the Trip Anchor route",
        description=(
            "Computes the side-by-side Comparison Matrix vs Anchor across Group, Per-Person, "
            "and Per-Person/Day totals with signed deltas, FX dates, re-entry warnings, and "
            "completeness status."
        ),
        response_model=CandidateRouteComparisonResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip does not exist, was deleted, or is not owned by caller."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def compare_candidate_routes(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ExplorationService, Depends(_get_exploration_service)],
    ) -> CandidateRouteComparisonResponse:
        result = await service.compare_candidate_routes(principal, trip_id=trip_id)
        return CandidateRouteComparisonResponse.from_result(result)

    @router.post(
        "/{trip_id}/routes/{route_id}/structure/preview",
        operation_id="previewCandidateRouteStructureChange",
        summary="Preview a structural edit on an Exploring CandidateRoute",
        description=(
            "Pure, non-mutating Phase-1 impact preview for CandidateRoute structural edits "
            "(INSERT_STOP, REMOVE_STOP, REORDER_STOPS, REMOVE_DAY_TRIP, MERGE_ADJACENT_STOPS) "
            "returning broken transits with user data, reuse slots, orphaned Day-Trips, adjacent "
            "merge pairs, re-entry warnings, and a server-signed preview_token."
        ),
        response_model=CandidateRouteImpactPreviewResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or CandidateRoute was not found."),
            422: _problem_response("Invalid command payload or trip is not in EXPLORING state."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def preview_candidate_route_structure_change_route(
        trip_id: UUID,
        route_id: UUID,
        payload: PreviewCandidateRouteStructureRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[ExplorationService, Depends(_get_exploration_service)],
    ) -> CandidateRouteImpactPreviewResponse:
        result = await service.preview_route_structure_change(
            principal,
            trip_id=trip_id,
            route_id=route_id,
            raw_command=payload.command,
        )
        return CandidateRouteImpactPreviewResponse.from_result(result)

    return router
