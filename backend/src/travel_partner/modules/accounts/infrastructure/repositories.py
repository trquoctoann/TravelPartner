from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import TracebackType
from typing import Any, Self
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.core.clock import Clock
from travel_partner.modules.accounts.domain.entities import (
    Account,
    AccountSession,
    AccountStatus,
    SessionStatus,
)
from travel_partner.modules.accounts.infrastructure.models import (
    AccountModel,
    AccountSessionModel,
)
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


def _to_account_entity(model: AccountModel) -> Account:
    return Account(
        id=model.id,
        issuer=model.issuer,
        external_subject=model.external_subject,
        external_identity_hash=model.external_identity_hash,
        display_name=model.display_name,
        preferred_locale=model.preferred_locale,
        preferred_currency=model.preferred_currency.strip(),
        home_timezone=model.home_timezone,
        status=AccountStatus(model.status),
        deletion_requested_at=model.deletion_requested_at,
        session_epoch=model.session_epoch,
        session_revoked_before_utc=model.session_revoked_before_utc,
        version=model.version,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _to_session_entity(model: AccountSessionModel) -> AccountSession:
    return AccountSession(
        id=model.id,
        account_id=model.account_id,
        external_session_id_hash=model.external_session_id_hash,
        device_id=model.device_id,
        device_label=model.device_label,
        status=SessionStatus(model.status),
        last_seen_at=model.last_seen_at,
        revoked_at=model.revoked_at,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


class SqlAlchemyAccountRepository:
    """SQLAlchemy repository for public.accounts operating inside the caller's UoW."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_external_identity_hash(
        self,
        external_identity_hash: str,
    ) -> Account | None:
        row = (
            await self._session.scalars(
                select(AccountModel).where(
                    AccountModel.external_identity_hash == external_identity_hash
                )
            )
        ).one_or_none()
        return _to_account_entity(row) if row is not None else None

    async def get_by_id_for_update(self, account_id: UUID) -> Account | None:
        row = (
            await self._session.scalars(
                select(AccountModel).where(AccountModel.id == account_id).with_for_update()
            )
        ).one_or_none()
        return _to_account_entity(row) if row is not None else None

    async def create_if_absent(self, account: Account) -> Account | None:
        stmt = (
            pg_insert(AccountModel)
            .values(
                id=account.id,
                issuer=account.issuer,
                external_subject=account.external_subject,
                external_identity_hash=account.external_identity_hash,
                display_name=account.display_name,
                preferred_locale=account.preferred_locale,
                preferred_currency=account.preferred_currency,
                home_timezone=account.home_timezone,
                status=account.status.value,
                deletion_requested_at=account.deletion_requested_at,
                session_epoch=account.session_epoch,
                session_revoked_before_utc=account.session_revoked_before_utc,
                version=account.version,
                created_at=account.created_at,
                updated_at=account.updated_at,
            )
            .on_conflict_do_nothing(index_elements=["external_identity_hash"])
            .returning(AccountModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_account_entity(row) if row is not None else None

    async def update_profile(
        self,
        *,
        account_id: UUID,
        expected_version: int,
        display_name: str,
        preferred_locale: str,
        preferred_currency: str,
        home_timezone: str,
        updated_at: datetime,
    ) -> Account | None:
        stmt = (
            update(AccountModel)
            .where(
                AccountModel.id == account_id,
                AccountModel.version == expected_version,
            )
            .values(
                display_name=display_name,
                preferred_locale=preferred_locale,
                preferred_currency=preferred_currency,
                home_timezone=home_timezone,
                version=AccountModel.version + 1,
                updated_at=updated_at,
            )
            .returning(AccountModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_account_entity(row) if row is not None else None

    async def bump_session_epoch(
        self,
        *,
        account_id: UUID,
        revoked_before_utc: datetime,
        updated_at: datetime,
    ) -> Account | None:
        stmt = (
            update(AccountModel)
            .where(AccountModel.id == account_id)
            .values(
                session_epoch=AccountModel.session_epoch + 1,
                session_revoked_before_utc=revoked_before_utc,
                updated_at=updated_at,
            )
            .returning(AccountModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_account_entity(row) if row is not None else None


class SqlAlchemyAccountSessionRepository:
    """SQLAlchemy repository for public.account_sessions operating inside the caller's UoW."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_external_hash(
        self,
        *,
        account_id: UUID,
        external_session_id_hash: str,
    ) -> AccountSession | None:
        row = (
            await self._session.scalars(
                select(AccountSessionModel).where(
                    AccountSessionModel.account_id == account_id,
                    AccountSessionModel.external_session_id_hash == external_session_id_hash,
                )
            )
        ).one_or_none()
        return _to_session_entity(row) if row is not None else None

    async def get_by_id_for_account(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
    ) -> AccountSession | None:
        row = (
            await self._session.scalars(
                select(AccountSessionModel).where(
                    AccountSessionModel.account_id == account_id,
                    AccountSessionModel.id == session_id,
                )
            )
        ).one_or_none()
        return _to_session_entity(row) if row is not None else None

    async def list_for_account(self, account_id: UUID) -> list[AccountSession]:
        rows = (
            await self._session.scalars(
                select(AccountSessionModel)
                .where(AccountSessionModel.account_id == account_id)
                .order_by(AccountSessionModel.created_at.desc(), AccountSessionModel.id.asc())
            )
        ).all()
        return [_to_session_entity(row) for row in rows]

    async def create_if_absent(self, session: AccountSession) -> AccountSession | None:
        stmt = (
            pg_insert(AccountSessionModel)
            .values(
                id=session.id,
                account_id=session.account_id,
                external_session_id_hash=session.external_session_id_hash,
                device_id=session.device_id,
                device_label=session.device_label,
                status=session.status.value,
                last_seen_at=session.last_seen_at,
                revoked_at=session.revoked_at,
                created_at=session.created_at,
                updated_at=session.updated_at,
            )
            .on_conflict_do_nothing(index_elements=["account_id", "external_session_id_hash"])
            .returning(AccountSessionModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_session_entity(row) if row is not None else None

    async def update_active_metadata(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
        device_id: str,
        device_label: str,
        last_seen_at: datetime,
        updated_at: datetime,
    ) -> AccountSession | None:
        stmt = (
            update(AccountSessionModel)
            .where(
                AccountSessionModel.account_id == account_id,
                AccountSessionModel.id == session_id,
                AccountSessionModel.status == SessionStatus.ACTIVE.value,
            )
            .values(
                device_id=device_id,
                device_label=device_label,
                last_seen_at=last_seen_at,
                updated_at=updated_at,
            )
            .returning(AccountSessionModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_session_entity(row) if row is not None else None

    async def revoke_one(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
        revoked_at: datetime,
    ) -> AccountSession | None:
        stmt = (
            update(AccountSessionModel)
            .where(
                AccountSessionModel.account_id == account_id,
                AccountSessionModel.id == session_id,
                AccountSessionModel.status == SessionStatus.ACTIVE.value,
            )
            .values(
                status=SessionStatus.REVOKED.value,
                revoked_at=revoked_at,
                updated_at=revoked_at,
            )
            .returning(AccountSessionModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_session_entity(row) if row is not None else None

    async def revoke_all_active(
        self,
        *,
        account_id: UUID,
        revoked_at: datetime,
    ) -> int:
        stmt = (
            update(AccountSessionModel)
            .where(
                AccountSessionModel.account_id == account_id,
                AccountSessionModel.status == SessionStatus.ACTIVE.value,
            )
            .values(
                status=SessionStatus.REVOKED.value,
                revoked_at=revoked_at,
                updated_at=revoked_at,
            )
            .returning(AccountSessionModel.id)
        )
        revoked_ids = (await self._session.scalars(stmt)).all()
        await self._session.flush()
        return len(revoked_ids)


class SqlAlchemyAccountsUnitOfWork:
    """SQLAlchemy UoW binding transaction-local RLS actor context and transactional audit writes."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        principal: Principal,
        audit_writer: AuditWriter,
    ) -> None:
        self._uow = SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.from_principal(principal),
        )
        self._audit_writer = audit_writer
        self._accounts: SqlAlchemyAccountRepository | None = None
        self._sessions: SqlAlchemyAccountSessionRepository | None = None

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemyAccountsUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemyAccountsUnitOfWork is not active.")
        return self._sessions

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
        event = build_audit_event_for_principal(
            principal,
            action=action,
            target_type=target_type,
            target_id=target_id,
            before_version=before_version,
            after_version=after_version,
            request_id=request_id,
            correlation_id=correlation_id,
            metadata=metadata,
        )
        await self._audit_writer.record(self._uow.session, event)

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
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


class SqlAlchemyAccountsUnitOfWorkFactory:
    """Factory creating isolated transaction-scoped UoWs for accounts use cases."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        clock: Clock,
    ) -> None:
        self._session_factory = session_factory
        self._audit_writer = AuditWriter(clock)

    def open_for_principal(self, principal: Principal) -> SqlAlchemyAccountsUnitOfWork:
        return SqlAlchemyAccountsUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
            audit_writer=self._audit_writer,
        )
