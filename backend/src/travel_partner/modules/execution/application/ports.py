"""Application ports for Solo Execution checklist and read-only Today projections."""

from __future__ import annotations

from collections.abc import Mapping
from types import TracebackType
from typing import Any, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.application.ports import (
    AccountRepository,
    AccountSessionRepository,
)
from travel_partner.modules.execution.domain.entities import StoredChecklistItem
from travel_partner.modules.itinerary.application.ports import ItineraryRepository
from travel_partner.modules.places.application.ports import PlacesRepository
from travel_partner.modules.trips.application.ports import TripReadRepository


class DuplicateChecklistIdentifierError(Exception):
    """Raised when a checklist item UUID collides with an existing row."""


class ExecutionRepository(Protocol):
    """Persistence port for trip-scoped manual Solo Checklist items."""

    async def get_checklist_item_by_id(self, *, item_id: UUID) -> StoredChecklistItem | None: ...

    async def get_checklist_item_for_update(
        self, *, item_id: UUID
    ) -> StoredChecklistItem | None: ...

    async def list_checklist_items_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredChecklistItem]: ...

    async def list_visible_checklist_items(self) -> list[StoredChecklistItem]: ...

    async def create_checklist_item(self, item: StoredChecklistItem) -> StoredChecklistItem: ...

    async def update_checklist_item(self, item: StoredChecklistItem) -> StoredChecklistItem: ...


class ExecutionReadUnitOfWork(Protocol):
    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

    @property
    def trips(self) -> TripReadRepository: ...

    @property
    def itinerary(self) -> ItineraryRepository: ...

    @property
    def places(self) -> PlacesRepository: ...

    @property
    def execution(self) -> ExecutionRepository: ...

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


class ExecutionReadUnitOfWorkFactory(Protocol):
    def open_for_principal(self, principal: Principal) -> ExecutionReadUnitOfWork: ...
