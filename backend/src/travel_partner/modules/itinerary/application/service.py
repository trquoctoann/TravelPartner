from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal, require_authorized
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.service import (
    resolve_authenticated_account_session,
)
from travel_partner.modules.itinerary.application.ports import ItineraryReadUnitOfWorkFactory
from travel_partner.modules.itinerary.domain.records import StoredTripPlan
from travel_partner.modules.trips.domain.entities import MembershipStatus, Trip


@dataclass(frozen=True, slots=True)
class TripPlanReadResult:
    trip: Trip
    plan: StoredTripPlan


class ItineraryService:
    """Read-only application service for the active Planning/Active TripPlan."""

    def __init__(
        self,
        *,
        uow_factory: ItineraryReadUnitOfWorkFactory,
        authorizer: Authorizer,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer

    async def get_trip_plan(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> TripPlanReadResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="plan.read",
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
            plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
            if plan is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="No finalized plan exists for this trip yet.",
                )
        return TripPlanReadResult(trip=trip, plan=plan)
