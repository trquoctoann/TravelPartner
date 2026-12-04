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
from travel_partner.modules.trips.domain.entities import Trip, TripListCursor, TripMembership


class TripReadRepository(Protocol):
    """Read-only repository for caller-owned Solo Trips inside an active UoW."""

    async def list_active_for_owner(
        self,
        *,
        owner_account_id: UUID,
        limit: int,
        cursor: TripListCursor | None = None,
    ) -> list[Trip]: ...

    async def get_active_by_id(
        self,
        *,
        owner_account_id: UUID,
        trip_id: UUID,
    ) -> tuple[Trip, TripMembership] | None: ...


class TripsReadUnitOfWork(Protocol):
    """Read-only UoW supporting account/session verification, RLS elevation, and trip reads."""

    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

    @property
    def trips(self) -> TripReadRepository: ...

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


class TripsReadUnitOfWorkFactory(Protocol):
    """Factory opening an isolated read-only UoW bound to the caller's initial context."""

    def open_for_principal(self, principal: Principal) -> TripsReadUnitOfWork: ...
