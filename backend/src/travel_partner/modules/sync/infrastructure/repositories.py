from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import TracebackType
from typing import Any, Self
from uuid import UUID

from sqlalchemy import bindparam, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal
from travel_partner.core.clock import Clock
from travel_partner.core.ports import (
    IdempotencyExecutionResult,
    IdempotencyFingerprint,
    OutboxMessageInput,
)
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.execution.infrastructure.repositories import (
    SqlAlchemyExecutionRepository,
)
from travel_partner.modules.exploration.infrastructure.repositories import (
    SqlAlchemyExplorationRepository,
)
from travel_partner.modules.finance.infrastructure.repositories import (
    SqlAlchemyFinanceRepository,
)
from travel_partner.modules.itinerary.infrastructure.repositories import (
    SqlAlchemyItineraryRepository,
)
from travel_partner.modules.places.infrastructure.repositories import (
    SqlAlchemyPlacesRepository,
)
from travel_partner.modules.sync.application.ports import (
    DuplicateTripIdentifierError,
    SyncIdempotentHandler,
)
from travel_partner.modules.sync.domain.entities import (
    ZERO_CURSOR,
    EntitlementEvent,
    SyncChange,
    SyncChangeType,
    SyncCursor,
)
from travel_partner.modules.sync.infrastructure.models import (
    EntitlementEventModel,
    SyncChangeModel,
    SyncWatermarkModel,
    Xid8Type,
)
from travel_partner.modules.trips.domain.entities import (
    DEFAULT_ALERT_SETTINGS,
    MembershipStatus,
    Trip,
    TripMembership,
    canonicalize_alert_settings,
)
from travel_partner.modules.trips.infrastructure.models import (
    TripMembershipModel,
    TripModel,
)
from travel_partner.modules.trips.infrastructure.repositories import (
    to_membership_entity,
    to_trip_entity,
)
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.idempotency import CommandExecutionOutput, IdempotencyService
from travel_partner.platform.outbox import OutboxWriter
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


def _to_sync_change_entity(model: SyncChangeModel) -> SyncChange:
    return SyncChange(
        change_seq=int(model.change_seq),
        commit_xid=int(model.commit_xid),
        scope_id=model.scope_id,
        entity_type=model.entity_type,
        entity_id=model.entity_id,
        change_type=SyncChangeType(model.change_type),
        entity_version=int(model.entity_version),
        origin_operation_id=model.origin_operation_id,
        payload_json=dict(model.payload_json),
        occurred_at=model.occurred_at,
    )


def _to_entitlement_event_entity(model: EntitlementEventModel) -> EntitlementEvent:
    return EntitlementEvent(
        control_seq=int(model.control_seq),
        commit_xid=int(model.commit_xid),
        target_account_id=model.target_account_id,
        scope_id=model.scope_id,
        scope_version=int(model.scope_version),
        key_epoch=int(model.key_epoch),
        status=MembershipStatus(model.status),
        occurred_at=model.occurred_at,
    )


class SqlAlchemySyncDomainRepository:
    """SQLAlchemy repository for Solo Trips and sync protocol tables inside caller's UoW."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_membership(
        self,
        *,
        scope_id: str,
        account_id: UUID,
    ) -> TripMembership | None:
        row = (
            await self._session.scalars(
                select(TripMembershipModel).where(
                    TripMembershipModel.scope_id == scope_id,
                    TripMembershipModel.account_id == account_id,
                )
            )
        ).one_or_none()
        return to_membership_entity(row) if row is not None else None

    async def list_active_memberships(self, *, account_id: UUID) -> list[TripMembership]:
        rows = (
            await self._session.scalars(
                select(TripMembershipModel)
                .where(
                    TripMembershipModel.account_id == account_id,
                    TripMembershipModel.status == MembershipStatus.ACTIVE.value,
                )
                .order_by(TripMembershipModel.scope_id.asc())
            )
        ).all()
        return [to_membership_entity(row) for row in rows]

    async def get_trip_by_id(self, *, trip_id: UUID) -> Trip | None:
        row = (
            await self._session.scalars(select(TripModel).where(TripModel.id == trip_id))
        ).one_or_none()
        return to_trip_entity(row) if row is not None else None

    async def get_trip_for_update(self, *, trip_id: UUID) -> Trip | None:
        row = (
            await self._session.scalars(
                select(TripModel).where(TripModel.id == trip_id).with_for_update()
            )
        ).one_or_none()
        return to_trip_entity(row) if row is not None else None

    async def list_visible_trips(self) -> list[Trip]:
        rows = (await self._session.scalars(select(TripModel).order_by(TripModel.id.asc()))).all()
        return [to_trip_entity(row) for row in rows]

    async def create_trip(self, trip: Trip) -> Trip:
        stmt = (
            pg_insert(TripModel)
            .values(
                id=trip.id,
                owner_account_id=trip.owner_account_id,
                scope_id=trip.scope_id,
                mode=trip.mode.value,
                status=trip.status.value,
                previous_status=(
                    trip.previous_status.value if trip.previous_status is not None else None
                ),
                title=trip.title,
                destination_summary=trip.destination_summary,
                notes=trip.notes,
                base_currency=trip.base_currency,
                currency_registry_version=trip.currency_registry_version,
                expected_travelers=trip.expected_travelers,
                start_timezone=trip.start_timezone,
                end_timezone=trip.end_timezone,
                start_at_utc=trip.start_at_utc,
                end_at_utc=trip.end_at_utc,
                alert_settings_json=(
                    {}
                    if canonicalize_alert_settings(trip.alert_settings) == DEFAULT_ALERT_SETTINGS
                    else canonicalize_alert_settings(trip.alert_settings)
                ),
                version=trip.version,
                deleted_at=trip.deleted_at,
                created_at=trip.created_at,
                updated_at=trip.updated_at,
            )
            .returning(TripModel)
        )
        try:
            row = (await self._session.scalars(stmt)).one()
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateTripIdentifierError("Trip identifier conflict.") from exc
        return to_trip_entity(row)

    async def create_membership(self, membership: TripMembership) -> TripMembership:
        model = TripMembershipModel(
            scope_id=membership.scope_id,
            account_id=membership.account_id,
            trip_id=membership.trip_id,
            role=membership.role.value,
            status=membership.status.value,
            scope_version=membership.scope_version,
            key_epoch=membership.key_epoch,
            created_at=membership.created_at,
            updated_at=membership.updated_at,
        )
        try:
            self._session.add(model)
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateTripIdentifierError("Trip membership conflict.") from exc
        return to_membership_entity(model)

    async def update_trip(self, trip: Trip) -> Trip:
        stmt = (
            update(TripModel)
            .where(TripModel.id == trip.id)
            .values(
                status=trip.status.value,
                previous_status=(
                    trip.previous_status.value if trip.previous_status is not None else None
                ),
                title=trip.title,
                destination_summary=trip.destination_summary,
                notes=trip.notes,
                base_currency=trip.base_currency,
                expected_travelers=trip.expected_travelers,
                start_timezone=trip.start_timezone,
                end_timezone=trip.end_timezone,
                start_at_utc=trip.start_at_utc,
                end_at_utc=trip.end_at_utc,
                alert_settings_json=(
                    {}
                    if canonicalize_alert_settings(trip.alert_settings) == DEFAULT_ALERT_SETTINGS
                    else canonicalize_alert_settings(trip.alert_settings)
                ),
                version=trip.version,
                deleted_at=trip.deleted_at,
                updated_at=trip.updated_at,
            )
            .returning(TripModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return to_trip_entity(row)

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
    ) -> SyncChange:
        stmt = (
            pg_insert(SyncChangeModel)
            .values(
                scope_id=scope_id,
                entity_type=entity_type,
                entity_id=entity_id,
                change_type=change_type,
                entity_version=entity_version,
                origin_operation_id=origin_operation_id,
                payload_json=payload_json,
                occurred_at=occurred_at,
            )
            .returning(SyncChangeModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_sync_change_entity(row)

    async def append_entitlement_event(
        self,
        *,
        target_account_id: UUID,
        scope_id: str,
        scope_version: int,
        key_epoch: int,
        status: str,
        occurred_at: datetime,
    ) -> EntitlementEvent:
        stmt = (
            pg_insert(EntitlementEventModel)
            .values(
                target_account_id=target_account_id,
                scope_id=scope_id,
                scope_version=scope_version,
                key_epoch=key_epoch,
                status=status,
                occurred_at=occurred_at,
            )
            .returning(EntitlementEventModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_entitlement_event_entity(row)

    async def get_snapshot_xmin(self) -> int:
        raw = await self._session.scalar(
            text("SELECT pg_snapshot_xmin(pg_current_snapshot())::text")
        )
        if raw is None:
            raise RuntimeError("PostgreSQL did not return a snapshot xmin.")
        return int(raw)

    async def get_min_retained_cursor(self) -> SyncCursor:
        row = (
            await self._session.execute(
                select(
                    SyncWatermarkModel.min_retained_xid,
                    SyncWatermarkModel.min_retained_seq,
                ).where(SyncWatermarkModel.id == 1)
            )
        ).one_or_none()
        if row is None:
            return ZERO_CURSOR
        return SyncCursor(xid=int(row[0]), seq=int(row[1]))

    async def list_entitlement_events_since(
        self,
        *,
        safe_xmin: int,
        after_cursor: SyncCursor,
    ) -> list[EntitlementEvent]:
        safe_xmin_param = bindparam("safe_xmin", value=safe_xmin, type_=Xid8Type())
        ctrl_xid_param = bindparam("ctrl_xid", value=after_cursor.xid, type_=Xid8Type())
        rows = (
            await self._session.scalars(
                select(EntitlementEventModel)
                .where(
                    EntitlementEventModel.commit_xid < safe_xmin_param,
                    tuple_(
                        EntitlementEventModel.commit_xid,
                        EntitlementEventModel.control_seq,
                    )
                    > tuple_(ctrl_xid_param, after_cursor.seq),
                )
                .order_by(
                    EntitlementEventModel.commit_xid.asc(),
                    EntitlementEventModel.control_seq.asc(),
                )
            )
        ).all()
        return [_to_entitlement_event_entity(row) for row in rows]

    async def list_sync_changes_since(
        self,
        *,
        safe_xmin: int,
        after_cursor: SyncCursor,
        limit: int,
        entity_types: tuple[str, ...] | None = None,
    ) -> list[SyncChange]:
        safe_xmin_param = bindparam("safe_xmin", value=safe_xmin, type_=Xid8Type())
        cur_xid_param = bindparam("cur_xid", value=after_cursor.xid, type_=Xid8Type())
        stmt = select(SyncChangeModel).where(
            SyncChangeModel.commit_xid < safe_xmin_param,
            tuple_(
                SyncChangeModel.commit_xid,
                SyncChangeModel.change_seq,
            )
            > tuple_(cur_xid_param, after_cursor.seq),
        )
        if entity_types is not None:
            stmt = stmt.where(SyncChangeModel.entity_type.in_(entity_types))
        stmt = stmt.order_by(
            SyncChangeModel.commit_xid.asc(),
            SyncChangeModel.change_seq.asc(),
        ).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [_to_sync_change_entity(row) for row in rows]

    async def get_sync_change_by_seq(self, *, change_seq: int) -> SyncChange | None:
        row = (
            await self._session.scalars(
                select(SyncChangeModel).where(SyncChangeModel.change_seq == change_seq)
            )
        ).one_or_none()
        return _to_sync_change_entity(row) if row is not None else None

    async def get_latest_safe_change_cursor(
        self,
        *,
        safe_xmin: int,
        entity_types: tuple[str, ...] | None = None,
    ) -> SyncCursor:
        safe_xmin_param = bindparam("safe_xmin", value=safe_xmin, type_=Xid8Type())
        stmt = select(SyncChangeModel.commit_xid, SyncChangeModel.change_seq).where(
            SyncChangeModel.commit_xid < safe_xmin_param
        )
        if entity_types is not None:
            stmt = stmt.where(SyncChangeModel.entity_type.in_(entity_types))
        stmt = stmt.order_by(
            SyncChangeModel.commit_xid.desc(),
            SyncChangeModel.change_seq.desc(),
        ).limit(1)
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return ZERO_CURSOR
        return SyncCursor(xid=int(row[0]), seq=int(row[1]))

    async def get_latest_safe_control_cursor(self, *, safe_xmin: int) -> SyncCursor:
        safe_xmin_param = bindparam("safe_xmin", value=safe_xmin, type_=Xid8Type())
        row = (
            await self._session.execute(
                select(EntitlementEventModel.commit_xid, EntitlementEventModel.control_seq)
                .where(EntitlementEventModel.commit_xid < safe_xmin_param)
                .order_by(
                    EntitlementEventModel.commit_xid.desc(),
                    EntitlementEventModel.control_seq.desc(),
                )
                .limit(1)
            )
        ).one_or_none()
        if row is None:
            return ZERO_CURSOR
        return SyncCursor(xid=int(row[0]), seq=int(row[1]))


class _BorrowedSyncUnitOfWork:
    """Adapter exposing SyncUnitOfWork over an IdempotencyService-managed domain UoW."""

    def __init__(
        self,
        *,
        uow: SqlAlchemyUnitOfWork,
        audit_writer: AuditWriter,
        outbox_writer: OutboxWriter,
    ) -> None:
        self._uow = uow
        self._audit_writer = audit_writer
        self._outbox_writer = outbox_writer
        self._accounts = SqlAlchemyAccountRepository(uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(uow.session)
        self._sync = SqlAlchemySyncDomainRepository(uow.session)
        self._exploration = SqlAlchemyExplorationRepository(uow.session)
        self._itinerary = SqlAlchemyItineraryRepository(uow.session)
        self._finance = SqlAlchemyFinanceRepository(uow.session)
        self._places = SqlAlchemyPlacesRepository(uow.session)
        self._execution = SqlAlchemyExecutionRepository(uow.session)

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        return self._sessions

    @property
    def sync(self) -> SqlAlchemySyncDomainRepository:
        return self._sync

    @property
    def exploration(self) -> SqlAlchemyExplorationRepository:
        return self._exploration

    @property
    def itinerary(self) -> SqlAlchemyItineraryRepository:
        return self._itinerary

    @property
    def finance(self) -> SqlAlchemyFinanceRepository:
        return self._finance

    @property
    def places(self) -> SqlAlchemyPlacesRepository:
        return self._places

    @property
    def execution(self) -> SqlAlchemyExecutionRepository:
        return self._execution

    async def elevate_to_account(self, principal: Principal) -> None:
        await self._uow.bind_actor_context(DbActorContext.from_principal(principal))

    async def enqueue_outbox(self, message: OutboxMessageInput) -> None:
        await self._outbox_writer.enqueue(self._uow.session, message)

    async def cancel_pending_outbox(
        self,
        *,
        aggregate_type: str,
        aggregate_id: str,
        dedup_prefix: str | None = None,
    ) -> int:
        res = await self._outbox_writer.cancel_pending_for_aggregate(
            self._uow.session,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            dedup_prefix=dedup_prefix,
        )
        return res.cancelled_outbox_count + res.cancelled_job_count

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
    ) -> None:
        event = build_audit_event_for_principal(
            principal,
            action=action,
            target_type=target_type,
            target_id=target_id,
            before_version=before_version,
            after_version=after_version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata=metadata,
        )
        await self._audit_writer.record(self._uow.session, event)

    async def commit(self) -> None:
        raise RuntimeError("Idempotent sync handler must not commit domain UoW directly.")

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc, tb)


class SqlAlchemySyncUnitOfWork:
    """SQLAlchemy UoW supporting normal and REPEATABLE READ READ ONLY sync transactions."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        principal: Principal,
        audit_writer: AuditWriter,
        outbox_writer: OutboxWriter,
        repeatable_read_only: bool = False,
    ) -> None:
        self._repeatable_read_only = repeatable_read_only
        self._initial_actor_context = DbActorContext.from_principal(principal)
        self._uow = SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=None if repeatable_read_only else self._initial_actor_context,
        )
        self._audit_writer = audit_writer
        self._outbox_writer = outbox_writer
        self._accounts: SqlAlchemyAccountRepository | None = None
        self._sessions: SqlAlchemyAccountSessionRepository | None = None
        self._sync: SqlAlchemySyncDomainRepository | None = None
        self._exploration: SqlAlchemyExplorationRepository | None = None
        self._itinerary: SqlAlchemyItineraryRepository | None = None
        self._finance: SqlAlchemyFinanceRepository | None = None
        self._places: SqlAlchemyPlacesRepository | None = None
        self._execution: SqlAlchemyExecutionRepository | None = None

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._sessions

    @property
    def sync(self) -> SqlAlchemySyncDomainRepository:
        if self._sync is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._sync

    @property
    def exploration(self) -> SqlAlchemyExplorationRepository:
        if self._exploration is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._exploration

    @property
    def itinerary(self) -> SqlAlchemyItineraryRepository:
        if self._itinerary is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._itinerary

    @property
    def finance(self) -> SqlAlchemyFinanceRepository:
        if self._finance is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._finance

    @property
    def places(self) -> SqlAlchemyPlacesRepository:
        if self._places is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._places

    @property
    def execution(self) -> SqlAlchemyExecutionRepository:
        if self._execution is None:
            raise RuntimeError("SqlAlchemySyncUnitOfWork is not active.")
        return self._execution

    async def elevate_to_account(self, principal: Principal) -> None:
        await self._uow.bind_actor_context(DbActorContext.from_principal(principal))

    async def enqueue_outbox(self, message: OutboxMessageInput) -> None:
        if self._repeatable_read_only:
            raise RuntimeError("Cannot enqueue outbox messages inside a READ ONLY transaction.")
        await self._outbox_writer.enqueue(self._uow.session, message)

    async def cancel_pending_outbox(
        self,
        *,
        aggregate_type: str,
        aggregate_id: str,
        dedup_prefix: str | None = None,
    ) -> int:
        if self._repeatable_read_only:
            raise RuntimeError("Cannot cancel outbox messages inside a READ ONLY transaction.")
        res = await self._outbox_writer.cancel_pending_for_aggregate(
            self._uow.session,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            dedup_prefix=dedup_prefix,
        )
        return res.cancelled_outbox_count + res.cancelled_job_count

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
    ) -> None:
        if self._repeatable_read_only:
            raise RuntimeError("Cannot record audit events inside a READ ONLY transaction.")
        event = build_audit_event_for_principal(
            principal,
            action=action,
            target_type=target_type,
            target_id=target_id,
            before_version=before_version,
            after_version=after_version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata=metadata,
        )
        await self._audit_writer.record(self._uow.session, event)

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        await self._uow.__aenter__()
        try:
            if self._repeatable_read_only:
                # SET TRANSACTION ISOLATION LEVEL must execute before any query/set_config.
                await self._uow.session.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                await self._uow.bind_actor_context(self._initial_actor_context)
            self._accounts = SqlAlchemyAccountRepository(self._uow.session)
            self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
            self._sync = SqlAlchemySyncDomainRepository(self._uow.session)
            self._exploration = SqlAlchemyExplorationRepository(self._uow.session)
            self._itinerary = SqlAlchemyItineraryRepository(self._uow.session)
            self._finance = SqlAlchemyFinanceRepository(self._uow.session)
            self._places = SqlAlchemyPlacesRepository(self._uow.session)
            self._execution = SqlAlchemyExecutionRepository(self._uow.session)
        except BaseException:
            await self._uow.__aexit__(None, None, None)
            raise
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
            self._sync = None
            self._exploration = None
            self._itinerary = None
            self._finance = None
            self._places = None
            self._execution = None


class SqlAlchemySyncUnitOfWorkFactory:
    """Factory creating isolated transaction-scoped UoWs for sync operations."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        clock: Clock,
    ) -> None:
        self._session_factory = session_factory
        self._audit_writer = AuditWriter(clock)
        self._outbox_writer = OutboxWriter(clock)

    def open_for_principal(self, principal: Principal) -> SqlAlchemySyncUnitOfWork:
        return SqlAlchemySyncUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
            audit_writer=self._audit_writer,
            outbox_writer=self._outbox_writer,
            repeatable_read_only=False,
        )

    def open_repeatable_read_for_principal(self, principal: Principal) -> SqlAlchemySyncUnitOfWork:
        return SqlAlchemySyncUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
            audit_writer=self._audit_writer,
            outbox_writer=self._outbox_writer,
            repeatable_read_only=True,
        )


class SqlAlchemySyncIdempotencyCoordinator:
    """Bridges SyncService to platform IdempotencyService with 180-day response retention."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        clock: Clock,
    ) -> None:
        self._service = IdempotencyService(session_factory=session_factory, clock=clock)
        self._audit_writer = AuditWriter(clock)
        self._outbox_writer = OutboxWriter(clock)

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
    ) -> IdempotencyExecutionResult:
        actor_ctx = DbActorContext.from_principal(principal)

        async def _wrapped(domain_uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
            adapted = _BorrowedSyncUnitOfWork(
                uow=domain_uow,
                audit_writer=self._audit_writer,
                outbox_writer=self._outbox_writer,
            )
            out = await handler(adapted)
            return CommandExecutionOutput(
                response_payload=out.response_payload,
                status_code=out.status_code,
            )

        return await self._service.execute(
            principal=principal,
            authorizer=authorizer,
            authorization_request=authorization_request,
            operation_id=operation_id,
            device_id=device_id,
            actor_context=actor_ctx,
            fingerprint=fingerprint,
            retention_days=retention_days,
            response_retention_days=response_retention_days,
            handler=_wrapped,
        )
