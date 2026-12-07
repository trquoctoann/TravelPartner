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
from travel_partner.modules.itinerary.domain.records import StoredTripPlan
from travel_partner.modules.trips.application.ports import TripReadRepository


class ItineraryRepository(Protocol):
    """Persistence port for Planning/Active TripPlan aggregates and normalized children."""

    async def get_plan_by_id(self, *, plan_id: UUID) -> StoredTripPlan | None: ...

    async def get_plan_by_trip_id(self, *, trip_id: UUID) -> StoredTripPlan | None: ...

    async def list_visible_plans(self) -> list[StoredTripPlan]: ...

    async def upsert_plan_snapshot(
        self,
        plan: StoredTripPlan,
        *,
        retired_at: datetime,
    ) -> StoredTripPlan: ...


class ItineraryReadUnitOfWork(Protocol):
    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

    @property
    def trips(self) -> TripReadRepository: ...

    @property
    def itinerary(self) -> ItineraryRepository: ...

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


class ItineraryReadUnitOfWorkFactory(Protocol):
    def open_for_principal(self, principal: Principal) -> ItineraryReadUnitOfWork: ...
