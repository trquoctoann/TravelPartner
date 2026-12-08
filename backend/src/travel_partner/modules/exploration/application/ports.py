from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.application.ports import (
    AccountRepository,
    AccountSessionRepository,
)
from travel_partner.modules.exploration.domain.records import (
    StoredCandidateDayTrip,
    StoredCandidateRoute,
    StoredCandidateStop,
    StoredCandidateTransit,
    StoredRouteCostLine,
)
from travel_partner.modules.trips.application.ports import TripReadRepository


class DuplicateRouteIdentifierError(Exception):
    """Raised when a candidate route UUID collides with an existing row."""


class ExplorationRepository(Protocol):
    """Persistence port for Exploring CandidateRoutes, stops, transits, day-trips, and costs."""

    async def get_route_by_id(self, *, route_id: UUID) -> StoredCandidateRoute | None: ...

    async def list_routes_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredCandidateRoute]: ...

    async def list_visible_routes(self) -> list[StoredCandidateRoute]: ...

    async def get_active_anchor_route(self, *, trip_id: UUID) -> StoredCandidateRoute | None: ...

    async def create_route(self, route: StoredCandidateRoute) -> StoredCandidateRoute: ...

    async def update_route_header(self, route: StoredCandidateRoute) -> StoredCandidateRoute: ...

    async def replace_route_snapshot(
        self,
        route: StoredCandidateRoute,
        *,
        retired_at: datetime,
    ) -> StoredCandidateRoute: ...

    async def update_stop_details(
        self,
        *,
        route_id: UUID,
        stop_key: str,
        nights: int,
        estimated_minor: int | None,
        overlap_lodging_minor: int,
        spend_tier: str | None,
        notes: str,
        updated_at: datetime,
    ) -> StoredCandidateStop | None: ...

    async def update_transit(
        self,
        *,
        route_id: UUID,
        transit: StoredCandidateTransit,
        updated_at: datetime,
    ) -> StoredCandidateTransit | None: ...

    async def upsert_day_trip(
        self,
        *,
        route_id: UUID,
        trip_id: UUID,
        scope_id: str,
        owner_account_id: UUID,
        day_trip: StoredCandidateDayTrip,
        now: datetime,
    ) -> StoredCandidateDayTrip: ...

    async def upsert_cost_line(
        self,
        *,
        route_id: UUID,
        trip_id: UUID,
        scope_id: str,
        owner_account_id: UUID,
        line: StoredRouteCostLine,
        now: datetime,
    ) -> StoredRouteCostLine: ...

    async def soft_delete_cost_line(
        self,
        *,
        route_id: UUID,
        line_key: str,
        deleted_at: datetime,
    ) -> bool: ...


class ExplorationReadUnitOfWork(Protocol):
    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

    @property
    def trips(self) -> TripReadRepository: ...

    @property
    def exploration(self) -> ExplorationRepository: ...

    async def elevate_to_account(self, principal: Principal) -> None: ...

    async def record_audit(
        self,
        *,
        principal: Principal,
        action: str,
        target_type: str,
        target_id: str,
        before_version: int | None = None,
        after_version: int | None = None,
        request_id: str | None = None,
        correlation_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...


class ExplorationReadUnitOfWorkFactory(Protocol):
    def open_for_principal(self, principal: Principal) -> ExplorationReadUnitOfWork: ...
