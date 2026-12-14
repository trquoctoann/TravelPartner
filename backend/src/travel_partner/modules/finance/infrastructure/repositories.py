from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from types import TracebackType
from typing import Any, Self, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.finance.domain.budget import (
    BaselineStatus,
    CostCategory,
    CostLevel,
    UnitBasis,
)
from travel_partner.modules.finance.domain.budget import (
    BookingStatus as FinanceBookingStatus,
)
from travel_partner.modules.finance.domain.money import (
    FxSourceType,
    RoundingMode,
    format_canonical_unsigned_decimal,
    parse_unsigned_decimal,
)
from travel_partner.modules.finance.domain.records import (
    StoredBudgetBookingCommitment,
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.finance.infrastructure.models import (
    BudgetBookingCommitmentModel,
    BudgetEstimateItemModel,
    ForecastRevisionSnapshotModel,
    FxRateSnapshotModel,
    TripBudgetStateModel,
)
from travel_partner.modules.trips.infrastructure.repositories import SqlAlchemyTripReadRepository
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


def _canonical_rate_from_decimal(rate_val: Decimal) -> str:
    raw = format(rate_val, "f")
    scaled, scale = parse_unsigned_decimal(raw, error_code="INVALID_FX_RATE")
    return format_canonical_unsigned_decimal(scaled, scale)


def to_fx_snapshot_entity(model: FxRateSnapshotModel) -> StoredFxRateSnapshot:
    return StoredFxRateSnapshot(
        id=model.id,
        snapshot_key=model.snapshot_key,
        trip_id=model.trip_id,
        scope_id=model.scope_id,
        owner_account_id=model.owner_account_id,
        base_currency=model.base_currency,
        quote_currency=model.quote_currency,
        currency_registry_version=model.currency_registry_version,
        rate=_canonical_rate_from_decimal(model.rate),
        source_type=cast(FxSourceType, model.source_type),
        source_ref=model.source_ref,
        rounding_mode=cast(RoundingMode, model.rounding_mode),
        observed_at_utc=model.observed_at_utc,
        created_at=model.created_at,
    )


def _to_forecast_revision_entity(
    model: ForecastRevisionSnapshotModel,
) -> StoredForecastRevisionSnapshot:
    return StoredForecastRevisionSnapshot(
        id=model.id,
        budget_state_id=model.budget_state_id,
        trip_id=model.trip_id,
        scope_id=model.scope_id,
        owner_account_id=model.owner_account_id,
        revision=int(model.revision),
        recorded_at_utc=model.recorded_at_utc,
        reason=model.reason,
        forecast_total_minor=int(model.forecast_total_minor),
        unbooked_estimates_minor=int(model.unbooked_estimates_minor),
        confirmed_bookings_minor=int(model.confirmed_bookings_minor),
        created_at=model.created_at,
    )


def _to_budget_estimate_entity(
    model: BudgetEstimateItemModel,
    fx_snapshot: StoredFxRateSnapshot,
) -> StoredBudgetEstimateItem:
    return StoredBudgetEstimateItem(
        id=model.id,
        budget_state_id=model.budget_state_id,
        trip_id=model.trip_id,
        scope_id=model.scope_id,
        owner_account_id=model.owner_account_id,
        estimate_key=model.estimate_key,
        level=cast(CostLevel, model.level),
        source_ref_id=model.source_ref_id,
        category=cast(CostCategory, model.category),
        unit_basis=cast(UnitBasis, model.unit_basis),
        unit_amount_minor=int(model.unit_amount_minor),
        days_applied=int(model.days_applied),
        nights_applied=int(model.nights_applied),
        room_capacity=int(model.room_capacity),
        vehicle_capacity=int(model.vehicle_capacity),
        trips_count=int(model.trips_count),
        source_amount_minor=int(model.source_amount_minor),
        source_currency=model.source_currency,
        converted_trip_minor=int(model.converted_trip_minor),
        trip_currency=model.trip_currency,
        currency_registry_version=model.currency_registry_version,
        fx_snapshot_id=model.fx_snapshot_id,
        fx_snapshot=fx_snapshot,
        included_in_main_ticket=bool(model.included_in_main_ticket),
        country_code=model.country_code,
        is_reentry_surcharge=bool(model.is_reentry_surcharge),
        is_active=bool(model.is_active),
        notes=model.notes,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _to_booking_commitment_entity(
    model: BudgetBookingCommitmentModel,
    fx_snapshot: StoredFxRateSnapshot,
) -> StoredBudgetBookingCommitment:
    return StoredBudgetBookingCommitment(
        id=model.id,
        budget_state_id=model.budget_state_id,
        booking_id=model.booking_id,
        trip_id=model.trip_id,
        scope_id=model.scope_id,
        owner_account_id=model.owner_account_id,
        booking_key=model.booking_key,
        status=cast(FinanceBookingStatus, model.status),
        source_amount_minor=int(model.source_amount_minor),
        source_currency=model.source_currency,
        converted_trip_minor=int(model.converted_trip_minor),
        trip_currency=model.trip_currency,
        currency_registry_version=model.currency_registry_version,
        fx_snapshot_id=model.fx_snapshot_id,
        fx_snapshot=fx_snapshot,
        linked_estimate_key=model.linked_estimate_key,
        leg_key=model.leg_key,
        country_code=model.country_code,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


class SqlAlchemyFinanceRepository:
    """SQLAlchemy repository for R1.1 Finance tables inside an active RLS-bound UoW."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_fx_snapshot_by_id(self, *, snapshot_id: UUID) -> StoredFxRateSnapshot | None:
        row = (
            await self._session.scalars(
                select(FxRateSnapshotModel).where(FxRateSnapshotModel.id == snapshot_id)
            )
        ).one_or_none()
        return to_fx_snapshot_entity(row) if row is not None else None

    async def get_fx_snapshot_by_key(
        self, *, trip_id: UUID, snapshot_key: str
    ) -> StoredFxRateSnapshot | None:
        row = (
            await self._session.scalars(
                select(FxRateSnapshotModel).where(
                    FxRateSnapshotModel.trip_id == trip_id,
                    FxRateSnapshotModel.snapshot_key == snapshot_key,
                )
            )
        ).one_or_none()
        return to_fx_snapshot_entity(row) if row is not None else None

    async def list_fx_snapshots_for_trip(self, *, trip_id: UUID) -> list[StoredFxRateSnapshot]:
        rows = (
            await self._session.scalars(
                select(FxRateSnapshotModel)
                .where(FxRateSnapshotModel.trip_id == trip_id)
                .order_by(FxRateSnapshotModel.observed_at_utc.asc(), FxRateSnapshotModel.id.asc())
            )
        ).all()
        return [to_fx_snapshot_entity(row) for row in rows]

    async def create_fx_snapshot(self, snapshot: StoredFxRateSnapshot) -> StoredFxRateSnapshot:
        stmt = (
            pg_insert(FxRateSnapshotModel)
            .values(
                id=snapshot.id,
                snapshot_key=snapshot.snapshot_key,
                trip_id=snapshot.trip_id,
                scope_id=snapshot.scope_id,
                owner_account_id=snapshot.owner_account_id,
                base_currency=snapshot.base_currency,
                quote_currency=snapshot.quote_currency,
                currency_registry_version=snapshot.currency_registry_version,
                rate=Decimal(snapshot.rate),
                source_type=snapshot.source_type,
                source_ref=snapshot.source_ref,
                rounding_mode=snapshot.rounding_mode,
                observed_at_utc=snapshot.observed_at_utc,
                created_at=snapshot.created_at,
            )
            .returning(FxRateSnapshotModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return to_fx_snapshot_entity(row)

    async def _hydrate_budgets(
        self, models: Sequence[TripBudgetStateModel]
    ) -> list[StoredTripBudgetState]:
        if not models:
            return []
        budget_ids = [m.id for m in models]

        history_rows = (
            await self._session.scalars(
                select(ForecastRevisionSnapshotModel)
                .where(ForecastRevisionSnapshotModel.budget_state_id.in_(budget_ids))
                .order_by(ForecastRevisionSnapshotModel.revision.asc())
            )
        ).all()
        estimate_rows = (
            await self._session.scalars(
                select(BudgetEstimateItemModel)
                .where(
                    BudgetEstimateItemModel.budget_state_id.in_(budget_ids),
                    BudgetEstimateItemModel.deleted_at.is_(None),
                )
                .order_by(BudgetEstimateItemModel.estimate_key.asc())
            )
        ).all()
        commitment_rows = (
            await self._session.scalars(
                select(BudgetBookingCommitmentModel)
                .where(
                    BudgetBookingCommitmentModel.budget_state_id.in_(budget_ids),
                    BudgetBookingCommitmentModel.deleted_at.is_(None),
                )
                .order_by(BudgetBookingCommitmentModel.booking_key.asc())
            )
        ).all()

        fx_ids = {row.fx_snapshot_id for row in estimate_rows} | {
            row.fx_snapshot_id for row in commitment_rows
        }
        fx_by_id: dict[UUID, StoredFxRateSnapshot] = {}
        if fx_ids:
            fx_rows = (
                await self._session.scalars(
                    select(FxRateSnapshotModel).where(FxRateSnapshotModel.id.in_(fx_ids))
                )
            ).all()
            fx_by_id = {row.id: to_fx_snapshot_entity(row) for row in fx_rows}

        history_by_budget: dict[UUID, list[StoredForecastRevisionSnapshot]] = {}
        for h in history_rows:
            history_by_budget.setdefault(h.budget_state_id, []).append(
                _to_forecast_revision_entity(h)
            )
        estimates_by_budget: dict[UUID, list[StoredBudgetEstimateItem]] = {}
        for est in estimate_rows:
            estimates_by_budget.setdefault(est.budget_state_id, []).append(
                _to_budget_estimate_entity(est, fx_by_id[est.fx_snapshot_id])
            )
        commitments_by_budget: dict[UUID, list[StoredBudgetBookingCommitment]] = {}
        for cm in commitment_rows:
            commitments_by_budget.setdefault(cm.budget_state_id, []).append(
                _to_booking_commitment_entity(cm, fx_by_id[cm.fx_snapshot_id])
            )

        result: list[StoredTripBudgetState] = []
        for m in models:
            result.append(
                StoredTripBudgetState(
                    id=m.id,
                    trip_id=m.trip_id,
                    scope_id=m.scope_id,
                    owner_account_id=m.owner_account_id,
                    trip_currency=m.trip_currency,
                    currency_registry_version=m.currency_registry_version,
                    initial_target_budget_status=cast(
                        BaselineStatus, m.initial_target_budget_status
                    ),
                    initial_target_budget_minor=(
                        int(m.initial_target_budget_minor)
                        if m.initial_target_budget_minor is not None
                        else None
                    ),
                    baseline_set_at_utc=m.baseline_set_at_utc,
                    baseline_source_revision=(
                        int(m.baseline_source_revision)
                        if m.baseline_source_revision is not None
                        else None
                    ),
                    forecast_revision=int(m.forecast_revision),
                    version=int(m.version),
                    created_at=m.created_at,
                    updated_at=m.updated_at,
                    estimates=tuple(estimates_by_budget.get(m.id, ())),
                    forecast_history=tuple(history_by_budget.get(m.id, ())),
                    booking_commitments=tuple(commitments_by_budget.get(m.id, ())),
                )
            )
        return result

    async def get_budget_state_by_id(self, *, budget_id: UUID) -> StoredTripBudgetState | None:
        row = (
            await self._session.scalars(
                select(TripBudgetStateModel).where(TripBudgetStateModel.id == budget_id)
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_budgets([row]))[0]

    async def get_budget_state_by_trip_id(self, *, trip_id: UUID) -> StoredTripBudgetState | None:
        row = (
            await self._session.scalars(
                select(TripBudgetStateModel).where(TripBudgetStateModel.trip_id == trip_id)
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_budgets([row]))[0]

    async def get_budget_state_by_trip_id_for_update(
        self, *, trip_id: UUID
    ) -> StoredTripBudgetState | None:
        row = (
            await self._session.scalars(
                select(TripBudgetStateModel)
                .where(TripBudgetStateModel.trip_id == trip_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_budgets([row]))[0]

    async def list_visible_budget_states(self) -> list[StoredTripBudgetState]:
        rows = (
            await self._session.scalars(
                select(TripBudgetStateModel).order_by(TripBudgetStateModel.id.asc())
            )
        ).all()
        return await self._hydrate_budgets(rows)

    async def create_budget_state(self, budget: StoredTripBudgetState) -> StoredTripBudgetState:
        stmt = (
            pg_insert(TripBudgetStateModel)
            .values(
                id=budget.id,
                trip_id=budget.trip_id,
                scope_id=budget.scope_id,
                owner_account_id=budget.owner_account_id,
                trip_currency=budget.trip_currency,
                currency_registry_version=budget.currency_registry_version,
                initial_target_budget_status=budget.initial_target_budget_status,
                initial_target_budget_minor=budget.initial_target_budget_minor,
                baseline_set_at_utc=budget.baseline_set_at_utc,
                baseline_source_revision=budget.baseline_source_revision,
                forecast_revision=budget.forecast_revision,
                version=budget.version,
                created_at=budget.created_at,
                updated_at=budget.updated_at,
            )
            .returning(TripBudgetStateModel)
        )
        await self._session.scalars(stmt)
        await self._session.flush()
        for snap in budget.forecast_history:
            await self.append_forecast_revision(snap)
        for item in budget.estimates:
            await self.upsert_budget_estimate(item)
        hydrated = await self.get_budget_state_by_id(budget_id=budget.id)
        if hydrated is None:
            raise RuntimeError("Failed to reload created trip_budget_states row.")
        return hydrated

    async def update_budget_state(self, budget: StoredTripBudgetState) -> StoredTripBudgetState:
        stmt = (
            update(TripBudgetStateModel)
            .where(TripBudgetStateModel.id == budget.id)
            .values(
                initial_target_budget_status=budget.initial_target_budget_status,
                initial_target_budget_minor=budget.initial_target_budget_minor,
                baseline_set_at_utc=budget.baseline_set_at_utc,
                baseline_source_revision=budget.baseline_source_revision,
                forecast_revision=budget.forecast_revision,
                version=budget.version,
                updated_at=budget.updated_at,
            )
            .returning(TripBudgetStateModel)
        )
        (await self._session.scalars(stmt)).one()
        await self._session.flush()
        hydrated = await self.get_budget_state_by_id(budget_id=budget.id)
        if hydrated is None:
            raise RuntimeError("Failed to reload updated trip_budget_states row.")
        return hydrated

    async def append_forecast_revision(
        self, snapshot: StoredForecastRevisionSnapshot
    ) -> StoredForecastRevisionSnapshot:
        stmt = (
            pg_insert(ForecastRevisionSnapshotModel)
            .values(
                id=snapshot.id,
                budget_state_id=snapshot.budget_state_id,
                trip_id=snapshot.trip_id,
                scope_id=snapshot.scope_id,
                owner_account_id=snapshot.owner_account_id,
                revision=snapshot.revision,
                recorded_at_utc=snapshot.recorded_at_utc,
                reason=snapshot.reason,
                forecast_total_minor=snapshot.forecast_total_minor,
                unbooked_estimates_minor=snapshot.unbooked_estimates_minor,
                confirmed_bookings_minor=snapshot.confirmed_bookings_minor,
                created_at=snapshot.created_at,
            )
            .returning(ForecastRevisionSnapshotModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_forecast_revision_entity(row)

    async def upsert_budget_estimate(
        self, item: StoredBudgetEstimateItem
    ) -> StoredBudgetEstimateItem:
        existing = (
            await self._session.scalars(
                select(BudgetEstimateItemModel).where(
                    BudgetEstimateItemModel.budget_state_id == item.budget_state_id,
                    BudgetEstimateItemModel.estimate_key == item.estimate_key,
                    BudgetEstimateItemModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if existing is not None:
            stmt = (
                update(BudgetEstimateItemModel)
                .where(BudgetEstimateItemModel.id == existing.id)
                .values(
                    level=item.level,
                    source_ref_id=item.source_ref_id,
                    category=item.category,
                    unit_basis=item.unit_basis,
                    unit_amount_minor=item.unit_amount_minor,
                    days_applied=item.days_applied,
                    nights_applied=item.nights_applied,
                    room_capacity=item.room_capacity,
                    vehicle_capacity=item.vehicle_capacity,
                    trips_count=item.trips_count,
                    source_amount_minor=item.source_amount_minor,
                    source_currency=item.source_currency,
                    converted_trip_minor=item.converted_trip_minor,
                    trip_currency=item.trip_currency,
                    currency_registry_version=item.currency_registry_version,
                    fx_snapshot_id=item.fx_snapshot_id,
                    included_in_main_ticket=item.included_in_main_ticket,
                    country_code=item.country_code,
                    is_reentry_surcharge=item.is_reentry_surcharge,
                    is_active=item.is_active,
                    notes=item.notes,
                    updated_at=item.updated_at,
                )
                .returning(BudgetEstimateItemModel)
            )
            row = (await self._session.scalars(stmt)).one()
        else:
            ins = (
                pg_insert(BudgetEstimateItemModel)
                .values(
                    id=item.id,
                    budget_state_id=item.budget_state_id,
                    trip_id=item.trip_id,
                    scope_id=item.scope_id,
                    owner_account_id=item.owner_account_id,
                    estimate_key=item.estimate_key,
                    level=item.level,
                    source_ref_id=item.source_ref_id,
                    category=item.category,
                    unit_basis=item.unit_basis,
                    unit_amount_minor=item.unit_amount_minor,
                    days_applied=item.days_applied,
                    nights_applied=item.nights_applied,
                    room_capacity=item.room_capacity,
                    vehicle_capacity=item.vehicle_capacity,
                    trips_count=item.trips_count,
                    source_amount_minor=item.source_amount_minor,
                    source_currency=item.source_currency,
                    converted_trip_minor=item.converted_trip_minor,
                    trip_currency=item.trip_currency,
                    currency_registry_version=item.currency_registry_version,
                    fx_snapshot_id=item.fx_snapshot_id,
                    included_in_main_ticket=item.included_in_main_ticket,
                    country_code=item.country_code,
                    is_reentry_surcharge=item.is_reentry_surcharge,
                    is_active=item.is_active,
                    notes=item.notes,
                    deleted_at=None,
                    created_at=item.created_at,
                    updated_at=item.updated_at,
                )
                .returning(BudgetEstimateItemModel)
            )
            row = (await self._session.scalars(ins)).one()
        await self._session.flush()
        return _to_budget_estimate_entity(row, item.fx_snapshot)

    async def replace_budget_estimates(
        self,
        *,
        budget_state_id: UUID,
        items: Sequence[StoredBudgetEstimateItem],
        retired_at: datetime,
    ) -> list[StoredBudgetEstimateItem]:
        await self._session.execute(
            update(BudgetEstimateItemModel)
            .where(
                BudgetEstimateItemModel.budget_state_id == budget_state_id,
                BudgetEstimateItemModel.deleted_at.is_(None),
            )
            .values(deleted_at=retired_at, updated_at=retired_at)
        )
        await self._session.flush()
        created: list[StoredBudgetEstimateItem] = []
        for item in items:
            created.append(await self.upsert_budget_estimate(item))
        return created

    async def upsert_booking_commitment(
        self,
        commitment: StoredBudgetBookingCommitment,
    ) -> StoredBudgetBookingCommitment:
        existing = (
            await self._session.scalars(
                select(BudgetBookingCommitmentModel).where(
                    BudgetBookingCommitmentModel.budget_state_id == commitment.budget_state_id,
                    BudgetBookingCommitmentModel.booking_id == commitment.booking_id,
                    BudgetBookingCommitmentModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if existing is not None:
            stmt = (
                update(BudgetBookingCommitmentModel)
                .where(BudgetBookingCommitmentModel.id == existing.id)
                .values(
                    booking_key=commitment.booking_key,
                    status=commitment.status,
                    source_amount_minor=commitment.source_amount_minor,
                    source_currency=commitment.source_currency,
                    converted_trip_minor=commitment.converted_trip_minor,
                    trip_currency=commitment.trip_currency,
                    currency_registry_version=commitment.currency_registry_version,
                    fx_snapshot_id=commitment.fx_snapshot_id,
                    linked_estimate_key=commitment.linked_estimate_key,
                    leg_key=commitment.leg_key,
                    country_code=commitment.country_code,
                    updated_at=commitment.updated_at,
                )
                .returning(BudgetBookingCommitmentModel)
            )
            row = (await self._session.scalars(stmt)).one()
        else:
            ins = (
                pg_insert(BudgetBookingCommitmentModel)
                .values(
                    id=commitment.id,
                    budget_state_id=commitment.budget_state_id,
                    booking_id=commitment.booking_id,
                    trip_id=commitment.trip_id,
                    scope_id=commitment.scope_id,
                    owner_account_id=commitment.owner_account_id,
                    booking_key=commitment.booking_key,
                    status=commitment.status,
                    source_amount_minor=commitment.source_amount_minor,
                    source_currency=commitment.source_currency,
                    converted_trip_minor=commitment.converted_trip_minor,
                    trip_currency=commitment.trip_currency,
                    currency_registry_version=commitment.currency_registry_version,
                    fx_snapshot_id=commitment.fx_snapshot_id,
                    linked_estimate_key=commitment.linked_estimate_key,
                    leg_key=commitment.leg_key,
                    country_code=commitment.country_code,
                    deleted_at=None,
                    created_at=commitment.created_at,
                    updated_at=commitment.updated_at,
                )
                .returning(BudgetBookingCommitmentModel)
            )
            row = (await self._session.scalars(ins)).one()
        await self._session.flush()
        return _to_booking_commitment_entity(row, commitment.fx_snapshot)


class SqlAlchemyFinanceReadUnitOfWork:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        principal: Principal,
    ) -> None:
        self._uow = SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.from_principal(principal),
        )
        self._accounts: SqlAlchemyAccountRepository | None = None
        self._sessions: SqlAlchemyAccountSessionRepository | None = None
        self._trips: SqlAlchemyTripReadRepository | None = None
        self._finance: SqlAlchemyFinanceRepository | None = None

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemyFinanceReadUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemyFinanceReadUnitOfWork is not active.")
        return self._sessions

    @property
    def trips(self) -> SqlAlchemyTripReadRepository:
        if self._trips is None:
            raise RuntimeError("SqlAlchemyFinanceReadUnitOfWork is not active.")
        return self._trips

    @property
    def finance(self) -> SqlAlchemyFinanceRepository:
        if self._finance is None:
            raise RuntimeError("SqlAlchemyFinanceReadUnitOfWork is not active.")
        return self._finance

    async def elevate_to_account(self, principal: Principal) -> None:
        await self._uow.bind_actor_context(DbActorContext.from_principal(principal))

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
    ) -> None:
        _ = (
            principal,
            action,
            target_type,
            target_id,
            before_version,
            after_version,
            request_id,
            correlation_id,
            metadata,
        )
        raise RuntimeError("FinanceReadUnitOfWork is strictly read-only.")

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
        self._trips = SqlAlchemyTripReadRepository(self._uow.session)
        self._finance = SqlAlchemyFinanceRepository(self._uow.session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._uow.__aexit__(exc_type, exc, tb)
        self._accounts = None
        self._sessions = None
        self._trips = None
        self._finance = None


class SqlAlchemyFinanceReadUnitOfWorkFactory:
    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def open_for_principal(self, principal: Principal) -> SqlAlchemyFinanceReadUnitOfWork:
        return SqlAlchemyFinanceReadUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
        )
