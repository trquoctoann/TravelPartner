from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal, require_authorized
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.service import (
    resolve_authenticated_account_session,
)
from travel_partner.modules.finance.application.ports import FinanceReadUnitOfWorkFactory
from travel_partner.modules.finance.domain.budget import ThreeViewBudgetReport
from travel_partner.modules.finance.domain.records import StoredTripBudgetState
from travel_partner.modules.trips.domain.entities import MembershipStatus, Trip


@dataclass(frozen=True, slots=True)
class TripBudgetReadResult:
    trip: Trip
    budget: StoredTripBudgetState
    report: ThreeViewBudgetReport


class FinanceService:
    """Read-only application service for Three-View Trip Budget reporting (R1.1 slice)."""

    def __init__(
        self,
        *,
        uow_factory: FinanceReadUnitOfWorkFactory,
        authorizer: Authorizer,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer

    async def get_trip_budget(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> TripBudgetReadResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="budget.read",
                    resource_type="trip",
                    resource_id=str(trip_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            found = await uow.trips.get_active_by_id(
                owner_account_id=auth.account.id,
                trip_id=trip_id,
            )
            if found is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            trip, membership = found
            if (
                trip.deleted_at is not None
                or trip.owner_account_id != auth.account.id
                or membership.status != MembershipStatus.ACTIVE
            ):
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            budget = await uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)
            if budget is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="No budget state exists for this trip yet.",
                )
        return TripBudgetReadResult(
            trip=trip,
            budget=budget,
            report=budget.to_three_view_report(),
        )
