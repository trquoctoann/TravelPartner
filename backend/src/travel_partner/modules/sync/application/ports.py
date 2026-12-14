from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal
from travel_partner.core.ports import (
    IdempotencyExecutionResult,
    IdempotencyFingerprint,
    OutboxMessageInput,
)
from travel_partner.modules.accounts.application.ports import (
    AccountRepository,
    AccountSessionRepository,
)
from travel_partner.modules.execution.application.ports import ExecutionRepository
from travel_partner.modules.exploration.application.ports import ExplorationRepository
from travel_partner.modules.finance.application.ports import FinanceRepository
from travel_partner.modules.itinerary.application.ports import ItineraryRepository
from travel_partner.modules.places.application.ports import PlacesRepository
from travel_partner.modules.sync.domain.entities import (
    EntitlementEvent,
    SyncChange,
    SyncCursor,
)
from travel_partner.modules.trips.domain.entities import Trip, TripMembership


class DuplicateTripIdentifierError(Exception):
    """Raised when a trip UUID collides with a row hidden by RLS or created concurrently."""


@dataclass(frozen=True, slots=True)
class SyncIdempotentOutput:
    """Compact non-sensitive command ACK persisted inside idempotency_records."""

    response_payload: dict[str, Any]
    status_code: int = 200


class SyncDomainRepository(Protocol):
    """Domain & sync log persistence operations inside an active UoW (never commits)."""

    async def get_membership(
        self,
        *,
        scope_id: str,
        account_id: UUID,
    ) -> TripMembership | None: ...

    async def list_active_memberships(self, *, account_id: UUID) -> list[TripMembership]: ...

    async def get_trip_by_id(self, *, trip_id: UUID) -> Trip | None: ...

    async def get_trip_for_update(self, *, trip_id: UUID) -> Trip | None: ...

    async def list_visible_trips(self) -> list[Trip]: ...

    async def create_trip(self, trip: Trip) -> Trip: ...

    async def create_membership(self, membership: TripMembership) -> TripMembership: ...

    async def update_trip(self, trip: Trip) -> Trip: ...

    async def append_sync_change(
        self,
        *,
        scope_id: str,
        entity_type: str,
        entity_id: UUID,
        change_type: str,
        entity_version: int,
        origin_operation_id: str,
        payload_json: dict[str, Any],
        occurred_at: datetime,
    ) -> SyncChange: ...

    async def append_entitlement_event(
        self,
        *,
        target_account_id: UUID,
        scope_id: str,
        scope_version: int,
        key_epoch: int,
        status: str,
        occurred_at: datetime,
    ) -> EntitlementEvent: ...

    async def get_snapshot_xmin(self) -> int: ...

    async def get_min_retained_cursor(self) -> SyncCursor: ...

    async def list_entitlement_events_since(
        self,
        *,
        safe_xmin: int,
        after_cursor: SyncCursor,
    ) -> list[EntitlementEvent]: ...

    async def list_sync_changes_since(
        self,
        *,
        safe_xmin: int,
        after_cursor: SyncCursor,
        limit: int,
        entity_types: tuple[str, ...] | None = None,
    ) -> list[SyncChange]: ...

    async def get_sync_change_by_seq(self, *, change_seq: int) -> SyncChange | None: ...

    async def get_latest_safe_change_cursor(
        self,
        *,
        safe_xmin: int,
        entity_types: tuple[str, ...] | None = None,
    ) -> SyncCursor: ...

    async def get_latest_safe_control_cursor(self, *, safe_xmin: int) -> SyncCursor: ...


class SyncUnitOfWork(Protocol):
    """Transaction boundary exposing account/session checks, sync & R1.1 repos, and audit."""

    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

    @property
    def sync(self) -> SyncDomainRepository: ...

    @property
    def exploration(self) -> ExplorationRepository: ...

    @property
    def itinerary(self) -> ItineraryRepository: ...

    @property
    def finance(self) -> FinanceRepository: ...

    @property
    def places(self) -> PlacesRepository: ...

    @property
    def execution(self) -> ExecutionRepository: ...

    async def elevate_to_account(self, principal: Principal) -> None: ...

    async def enqueue_outbox(self, message: OutboxMessageInput) -> None: ...

    async def cancel_pending_outbox(
        self,
        *,
        aggregate_type: str,
        aggregate_id: str,
        dedup_prefix: str | None = None,
    ) -> int: ...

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
        operation_id: str | None = None,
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


class SyncUnitOfWorkFactory(Protocol):
    """Factory opening standard or REPEATABLE READ READ ONLY sync transactions."""

    def open_for_principal(self, principal: Principal) -> SyncUnitOfWork: ...

    def open_repeatable_read_for_principal(self, principal: Principal) -> SyncUnitOfWork: ...


type SyncIdempotentHandler = Callable[[SyncUnitOfWork], Awaitable[SyncIdempotentOutput]]


class SyncIdempotencyCoordinator(Protocol):
    """Port wrapping transactional idempotency execution (`retention_days=180`)."""

    async def execute(
        self,
        *,
        principal: Principal,
        authorizer: Authorizer,
        authorization_request: AuthorizationRequest,
        operation_id: str,
        device_id: str,
        fingerprint: IdempotencyFingerprint,
        retention_days: int,
        response_retention_days: int,
        handler: SyncIdempotentHandler,
    ) -> IdempotencyExecutionResult: ...
