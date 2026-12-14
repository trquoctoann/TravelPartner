from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.application.ports import (
    AccountRepository,
    AccountSessionRepository,
)
from travel_partner.modules.finance.domain.records import (
    StoredBudgetBookingCommitment,
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.trips.application.ports import TripReadRepository


class FinanceRepository(Protocol):
    """Persistence port for R1.1 FX snapshots, TripBudgetState, forecast history, and estimates."""

    async def get_fx_snapshot_by_id(self, *, snapshot_id: UUID) -> StoredFxRateSnapshot | None: ...

    async def get_fx_snapshot_by_key(
        self, *, trip_id: UUID, snapshot_key: str
    ) -> StoredFxRateSnapshot | None: ...

    async def list_fx_snapshots_for_trip(self, *, trip_id: UUID) -> list[StoredFxRateSnapshot]: ...

    async def create_fx_snapshot(self, snapshot: StoredFxRateSnapshot) -> StoredFxRateSnapshot: ...

    async def get_budget_state_by_id(self, *, budget_id: UUID) -> StoredTripBudgetState | None: ...

    async def get_budget_state_by_trip_id(
        self, *, trip_id: UUID
    ) -> StoredTripBudgetState | None: ...

    async def get_budget_state_by_trip_id_for_update(
        self, *, trip_id: UUID
    ) -> StoredTripBudgetState | None: ...

    async def list_visible_budget_states(self) -> list[StoredTripBudgetState]: ...

    async def create_budget_state(self, budget: StoredTripBudgetState) -> StoredTripBudgetState: ...

    async def update_budget_state(self, budget: StoredTripBudgetState) -> StoredTripBudgetState: ...

    async def append_forecast_revision(
        self, snapshot: StoredForecastRevisionSnapshot
    ) -> StoredForecastRevisionSnapshot: ...

    async def upsert_budget_estimate(
        self, item: StoredBudgetEstimateItem
    ) -> StoredBudgetEstimateItem: ...

    async def replace_budget_estimates(
        self,
        *,
        budget_state_id: UUID,
        items: Sequence[StoredBudgetEstimateItem],
        retired_at: datetime,
    ) -> list[StoredBudgetEstimateItem]: ...

    async def upsert_booking_commitment(
        self,
        commitment: StoredBudgetBookingCommitment,
    ) -> StoredBudgetBookingCommitment: ...


class FinanceReadUnitOfWork(Protocol):
    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

    @property
    def trips(self) -> TripReadRepository: ...

    @property
    def finance(self) -> FinanceRepository: ...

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


class FinanceReadUnitOfWorkFactory(Protocol):
    def open_for_principal(self, principal: Principal) -> FinanceReadUnitOfWork: ...
