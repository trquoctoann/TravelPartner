"""SQLAlchemy repositories and read UoW for Solo Execution (`checklist_items`)."""

from __future__ import annotations

from collections.abc import Mapping
from types import TracebackType
from typing import Any, Self, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.execution.application.ports import DuplicateChecklistIdentifierError
from travel_partner.modules.execution.domain.entities import (
    ChecklistPhase,
    ChecklistStatus,
    StoredChecklistItem,
)
from travel_partner.modules.execution.infrastructure.models import ChecklistItemModel
from travel_partner.modules.itinerary.infrastructure.repositories import (
    SqlAlchemyItineraryRepository,
)
from travel_partner.modules.places.infrastructure.repositories import (
    SqlAlchemyPlacesRepository,
)
from travel_partner.modules.trips.infrastructure.repositories import SqlAlchemyTripReadRepository
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


def _to_checklist_entity(row: ChecklistItemModel) -> StoredChecklistItem:
    return StoredChecklistItem(
        id=row.id,
        trip_id=row.trip_id,
        scope_id=row.scope_id,
        owner_account_id=row.owner_account_id,
        title=row.title,
        status=cast(ChecklistStatus, row.status),
        phase=cast(ChecklistPhase, row.phase),
        due_date=row.due_date,
        notes=row.notes,
        linked_place_id=row.linked_place_id,
        linked_booking_id=row.linked_booking_id,
        version=int(row.version),
        deleted_at=row.deleted_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlAlchemyExecutionRepository:
    """SQLAlchemy repository for trip-scoped manual Solo Checklist items under RLS."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_checklist_item_by_id(self, *, item_id: UUID) -> StoredChecklistItem | None:
        row = (
            await self._session.scalars(
                select(ChecklistItemModel).where(ChecklistItemModel.id == item_id)
            )
        ).one_or_none()
        return _to_checklist_entity(row) if row is not None else None

    async def get_checklist_item_for_update(self, *, item_id: UUID) -> StoredChecklistItem | None:
        row = (
            await self._session.scalars(
                select(ChecklistItemModel).where(ChecklistItemModel.id == item_id).with_for_update()
            )
        ).one_or_none()
        return _to_checklist_entity(row) if row is not None else None

    async def list_checklist_items_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredChecklistItem]:
        stmt = select(ChecklistItemModel).where(ChecklistItemModel.trip_id == trip_id)
        if not include_deleted:
            stmt = stmt.where(ChecklistItemModel.deleted_at.is_(None))
        stmt = stmt.order_by(ChecklistItemModel.id.asc())
        rows = (await self._session.scalars(stmt)).all()
        return [_to_checklist_entity(r) for r in rows]

    async def list_visible_checklist_items(self) -> list[StoredChecklistItem]:
        rows = (
            await self._session.scalars(
                select(ChecklistItemModel).order_by(ChecklistItemModel.id.asc())
            )
        ).all()
        return [_to_checklist_entity(r) for r in rows]

    async def create_checklist_item(self, item: StoredChecklistItem) -> StoredChecklistItem:
        stmt = (
            pg_insert(ChecklistItemModel)
            .values(
                id=item.id,
                trip_id=item.trip_id,
                scope_id=item.scope_id,
                owner_account_id=item.owner_account_id,
                title=item.title,
                status=item.status,
                phase=item.phase,
                due_date=item.due_date,
                notes=item.notes,
                linked_place_id=item.linked_place_id,
                linked_booking_id=item.linked_booking_id,
                version=item.version,
                deleted_at=item.deleted_at,
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
            .returning(ChecklistItemModel)
        )
        try:
            row = (await self._session.scalars(stmt)).one()
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateChecklistIdentifierError("Checklist item identifier conflict.") from exc
        return _to_checklist_entity(row)

    async def update_checklist_item(self, item: StoredChecklistItem) -> StoredChecklistItem:
        stmt = (
            update(ChecklistItemModel)
            .where(ChecklistItemModel.id == item.id)
            .values(
                title=item.title,
                status=item.status,
                phase=item.phase,
                due_date=item.due_date,
                notes=item.notes,
                linked_place_id=item.linked_place_id,
                linked_booking_id=item.linked_booking_id,
                version=item.version,
                deleted_at=item.deleted_at,
                updated_at=item.updated_at,
            )
            .returning(ChecklistItemModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_checklist_entity(row)


class SqlAlchemyExecutionReadUnitOfWork:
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
        self._itinerary: SqlAlchemyItineraryRepository | None = None
        self._places: SqlAlchemyPlacesRepository | None = None
        self._execution: SqlAlchemyExecutionRepository | None = None

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemyExecutionReadUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemyExecutionReadUnitOfWork is not active.")
        return self._sessions

    @property
    def trips(self) -> SqlAlchemyTripReadRepository:
        if self._trips is None:
            raise RuntimeError("SqlAlchemyExecutionReadUnitOfWork is not active.")
        return self._trips

    @property
    def itinerary(self) -> SqlAlchemyItineraryRepository:
        if self._itinerary is None:
            raise RuntimeError("SqlAlchemyExecutionReadUnitOfWork is not active.")
        return self._itinerary

    @property
    def places(self) -> SqlAlchemyPlacesRepository:
        if self._places is None:
            raise RuntimeError("SqlAlchemyExecutionReadUnitOfWork is not active.")
        return self._places

    @property
    def execution(self) -> SqlAlchemyExecutionRepository:
        if self._execution is None:
            raise RuntimeError("SqlAlchemyExecutionReadUnitOfWork is not active.")
        return self._execution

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
        raise RuntimeError("ExecutionReadUnitOfWork is strictly read-only.")

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
        self._trips = SqlAlchemyTripReadRepository(self._uow.session)
        self._itinerary = SqlAlchemyItineraryRepository(self._uow.session)
        self._places = SqlAlchemyPlacesRepository(self._uow.session)
        self._execution = SqlAlchemyExecutionRepository(self._uow.session)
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
        self._itinerary = None
        self._places = None
        self._execution = None


class SqlAlchemyExecutionReadUnitOfWorkFactory:
    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def open_for_principal(self, principal: Principal) -> SqlAlchemyExecutionReadUnitOfWork:
        return SqlAlchemyExecutionReadUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
        )
