from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.finance.application.service import FinanceService
from travel_partner.modules.finance.presentation.schemas import TripBudgetResponse


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_finance_service(request: Request) -> FinanceService:
    service: FinanceService | None = getattr(request.app.state, "finance_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Finance persistence service is unavailable.",
        )
    return service


def create_finance_router() -> APIRouter:
    """Create read-only Three-View Trip Budget routes (writes flow via /api/v1/sync/commands)."""
    router = APIRouter(prefix="/api/v1/trips", tags=["Budget"])

    @router.get(
        "/{trip_id}/budget",
        operation_id="getTripBudget",
        summary="Read Three-View Trip Budget report for an owned Trip",
        description=(
            "Returns InitialTargetBaseline (UNSET|SET), CurrentForecast (forecast_revision + "
            "BudgetEstimateItems + revision history), and ActualSpending (strictly 0 in R1.1)."
        ),
        response_model=TripBudgetResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session or missing trips:read scope."),
            404: _problem_response("Trip or TripBudgetState was not found."),
            422: _problem_response("Invalid trip_id UUID path parameter."),
            503: _problem_response("Authentication or persistence dependency is unavailable."),
        },
    )
    async def get_trip_budget(
        trip_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[FinanceService, Depends(_get_finance_service)],
    ) -> TripBudgetResponse:
        result = await service.get_trip_budget(principal, trip_id=trip_id)
        return TripBudgetResponse.from_result(result)

    return router
