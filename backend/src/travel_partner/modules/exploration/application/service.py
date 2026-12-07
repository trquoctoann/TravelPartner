from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal, require_authorized
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.service import (
    resolve_authenticated_account_session,
)
from travel_partner.modules.exploration.application.ports import ExplorationReadUnitOfWorkFactory
from travel_partner.modules.exploration.domain.entities import CandidateRouteValidation
from travel_partner.modules.exploration.domain.records import StoredCandidateRoute
from travel_partner.modules.finance.domain.budget import (
    RouteComparisonEntry,
    RouteCostRollupResult,
    compare_candidate_routes,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    format_utc_iso,
)


@dataclass(frozen=True, slots=True)
class CandidateRouteSummaryItem:
    route: StoredCandidateRoute
    validation: CandidateRouteValidation
    rollup: RouteCostRollupResult


@dataclass(frozen=True, slots=True)
class CandidateRouteListResult:
    trip: Trip
    items: tuple[CandidateRouteSummaryItem, ...]


@dataclass(frozen=True, slots=True)
class CandidateRouteComparisonRow:
    route: StoredCandidateRoute
    validation: CandidateRouteValidation
    comparison: RouteComparisonEntry
    fx_observed_dates_utc: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CandidateRouteComparisonResult:
    trip: Trip
    anchor_route_id: UUID | None
    entries: tuple[CandidateRouteComparisonRow, ...]


class ExplorationService:
    """Read-only application service for Exploring CandidateRoutes and Comparison Matrix."""

    def __init__(
        self,
        *,
        uow_factory: ExplorationReadUnitOfWorkFactory,
        authorizer: Authorizer,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer

    async def list_candidate_routes(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> CandidateRouteListResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="route.list",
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
            routes = await uow.exploration.list_routes_for_trip(trip_id=trip.id)

        items = tuple(
            CandidateRouteSummaryItem(
                route=route,
                validation=route.validate(trip_currency=trip.base_currency),
                rollup=route.rollup_cost(trip_currency=trip.base_currency),
            )
            for route in routes
        )
        return CandidateRouteListResult(trip=trip, items=items)

    async def compare_candidate_routes(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> CandidateRouteComparisonResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="route.compare",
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
            routes = await uow.exploration.list_routes_for_trip(trip_id=trip.id)

        if not routes:
            return CandidateRouteComparisonResult(trip=trip, anchor_route_id=None, entries=())

        anchor = next((r for r in routes if r.is_anchor), routes[0])
        others = [r for r in routes if r.id != anchor.id]
        route_by_id = {str(r.id): r for r in routes}

        compared = compare_candidate_routes(
            anchor.to_cost_input(trip_currency=trip.base_currency),
            [other.to_cost_input(trip_currency=trip.base_currency) for other in others],
        )

        rows: list[CandidateRouteComparisonRow] = []
        for entry in compared:
            route = route_by_id[entry.route_id]
            fx_dates = tuple(
                sorted(
                    {format_utc_iso(line.fx_snapshot.observed_at_utc) for line in route.cost_lines}
                )
            )
            rows.append(
                CandidateRouteComparisonRow(
                    route=route,
                    validation=route.validate(trip_currency=trip.base_currency),
                    comparison=entry,
                    fx_observed_dates_utc=fx_dates,
                )
            )
        return CandidateRouteComparisonResult(
            trip=trip,
            anchor_route_id=anchor.id,
            entries=tuple(rows),
        )
