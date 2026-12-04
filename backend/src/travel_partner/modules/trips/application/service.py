from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from travel_partner.core.auth import (
    AuthorizationRequest,
    Authorizer,
    Principal,
    require_authorized,
)
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.service import (
    resolve_authenticated_account_session,
)
from travel_partner.modules.trips.application.ports import TripsReadUnitOfWorkFactory
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    TripListCursor,
)

DEFAULT_TRIPS_LIST_LIMIT = 50
MAX_TRIPS_LIST_LIMIT = 100


@dataclass(frozen=True, slots=True)
class TripListResult:
    items: list[Trip]
    next_cursor: str | None
    has_more: bool


class TripsService:
    """Application read service for Solo Trips (writes flow via /api/v1/sync/commands)."""

    def __init__(
        self,
        *,
        uow_factory: TripsReadUnitOfWorkFactory,
        authorizer: Authorizer,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer

    async def list_trips(
        self,
        principal: Principal,
        *,
        limit: int = DEFAULT_TRIPS_LIST_LIMIT,
        cursor: str | None = None,
    ) -> TripListResult:
        if isinstance(limit, bool) or not (1 <= limit <= MAX_TRIPS_LIST_LIMIT):
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Request validation failed.",
                validation_issues=(
                    {
                        "field": "query.limit",
                        "code": "value_error",
                        "message": "Limit must be between 1 and 100.",
                    },
                ),
            )
        parsed_cursor = TripListCursor.decode(cursor) if cursor is not None else None

        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="trip.list",
                    resource_type="trip",
                    owner_account_id=str(auth.account.id),
                ),
            )
            rows = await uow.trips.list_active_for_owner(
                owner_account_id=auth.account.id,
                limit=limit + 1,
                cursor=parsed_cursor,
            )

        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = (
            TripListCursor(updated_at=page[-1].updated_at, trip_id=page[-1].id).encode()
            if has_more and page
            else None
        )
        return TripListResult(items=page, next_cursor=next_cursor, has_more=has_more)

    async def get_trip(self, principal: Principal, *, trip_id: UUID) -> Trip:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="trip.read",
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
            return trip
