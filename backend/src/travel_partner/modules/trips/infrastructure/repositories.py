from __future__ import annotations

from collections.abc import Mapping
from types import TracebackType
from typing import Any, Self
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipRole,
    MembershipStatus,
    Trip,
    TripListCursor,
    TripMembership,
    TripMode,
    TripStatus,
    canonicalize_alert_settings,
)
from travel_partner.modules.trips.infrastructure.models import (
    TripMembershipModel,
    TripModel,
)
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


def to_trip_entity(model: TripModel) -> Trip:
    return Trip(
        id=model.id,
        owner_account_id=model.owner_account_id,
        scope_id=model.scope_id,
        mode=TripMode(model.mode),
        status=TripStatus(model.status),
        previous_status=(
            TripStatus(model.previous_status) if model.previous_status is not None else None
        ),
        title=model.title,
        destination_summary=model.destination_summary,
        notes=model.notes,
        base_currency=model.base_currency.strip(),
        currency_registry_version=model.currency_registry_version,
        expected_travelers=int(model.expected_travelers),
        start_timezone=model.start_timezone,
        end_timezone=model.end_timezone,
        start_at_utc=model.start_at_utc,
        end_at_utc=model.end_at_utc,
        alert_settings=canonicalize_alert_settings(
            model.alert_settings_json if isinstance(model.alert_settings_json, Mapping) else None
        ),
        version=int(model.version),
        deleted_at=model.deleted_at,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def to_membership_entity(model: TripMembershipModel) -> TripMembership:
    return TripMembership(
        scope_id=model.scope_id,
        account_id=model.account_id,
        trip_id=model.trip_id,
        role=MembershipRole(model.role),
        status=MembershipStatus(model.status),
        scope_version=int(model.scope_version),
        key_epoch=int(model.key_epoch),
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


class SqlAlchemyTripReadRepository:
    """SQLAlchemy read-only repository enforcing owner + ACTIVE membership under tp_app RLS."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_active_for_owner(
        self,
        *,
        owner_account_id: UUID,
        limit: int,
        cursor: TripListCursor | None = None,
    ) -> list[Trip]:
        stmt = (
            select(TripModel)
            .join(
                TripMembershipModel,
                and_(
                    TripMembershipModel.trip_id == TripModel.id,
                    TripMembershipModel.scope_id == TripModel.scope_id,
                    TripMembershipModel.account_id == TripModel.owner_account_id,
                ),
            )
            .where(
                TripModel.owner_account_id == owner_account_id,
                TripModel.deleted_at.is_(None),
                TripMembershipModel.account_id == owner_account_id,
                TripMembershipModel.status == MembershipStatus.ACTIVE.value,
            )
        )
        if cursor is not None:
            stmt = stmt.where(
                or_(
                    TripModel.updated_at < cursor.updated_at,
                    and_(
                        TripModel.updated_at == cursor.updated_at,
                        TripModel.id > cursor.trip_id,
                    ),
                )
            )
        stmt = stmt.order_by(TripModel.updated_at.desc(), TripModel.id.asc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_trip_entity(row) for row in rows]

    async def get_active_by_id(
        self,
        *,
        owner_account_id: UUID,
        trip_id: UUID,
    ) -> tuple[Trip, TripMembership] | None:
        row = (
            await self._session.execute(
                select(TripModel, TripMembershipModel)
                .join(
                    TripMembershipModel,
                    and_(
                        TripMembershipModel.trip_id == TripModel.id,
                        TripMembershipModel.scope_id == TripModel.scope_id,
                        TripMembershipModel.account_id == TripModel.owner_account_id,
                    ),
                )
                .where(
                    TripModel.id == trip_id,
                    TripModel.owner_account_id == owner_account_id,
                    TripModel.deleted_at.is_(None),
                    TripMembershipModel.account_id == owner_account_id,
                    TripMembershipModel.status == MembershipStatus.ACTIVE.value,
                )
            )
        ).one_or_none()
        if row is None:
            return None
        return to_trip_entity(row[0]), to_membership_entity(row[1])


class SqlAlchemyTripsReadUnitOfWork:
    """Read-only SQLAlchemy UoW binding transaction-local RLS context for trip reads."""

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

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemyTripsReadUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemyTripsReadUnitOfWork is not active.")
        return self._sessions

    @property
    def trips(self) -> SqlAlchemyTripReadRepository:
        if self._trips is None:
            raise RuntimeError("SqlAlchemyTripsReadUnitOfWork is not active.")
        return self._trips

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
        raise RuntimeError("TripsReadUnitOfWork is strictly read-only.")

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
        self._trips = SqlAlchemyTripReadRepository(self._uow.session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            await self._uow.__aexit__(exc_type, exc, tb)
        finally:
            self._accounts = None
            self._sessions = None
            self._trips = None


class SqlAlchemyTripsReadUnitOfWorkFactory:
    """Factory creating isolated read-only UoWs for Solo Trip queries."""

    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def open_for_principal(self, principal: Principal) -> SqlAlchemyTripsReadUnitOfWork:
        return SqlAlchemyTripsReadUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
        )
