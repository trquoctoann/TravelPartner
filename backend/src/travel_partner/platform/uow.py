from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import (
    ActorType,
    Principal,
    derive_external_identity_hash,
    derive_system_actor_key,
)

_SET_ACTOR_CONTEXT_SQL = text(
    "SELECT "
    "set_config('app.actor_id', :actor_id, true), "
    "set_config('app.actor_type', :actor_type, true), "
    "set_config('app.account_id', :account_id, true), "
    "set_config('app.external_identity_hash', :external_identity_hash, true)"
)


def _require_safe_guc_value(value: str, *, field_name: str, max_length: int) -> str:
    if not value or value != value.strip() or len(value) > max_length:
        raise ValueError(f"{field_name} must be a non-empty canonical string (<= {max_length}).")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


@dataclass(frozen=True, slots=True)
class DbActorContext:
    """Validated server-derived actor scope bound transaction-locally for PostgreSQL RLS."""

    actor_id: str
    actor_type: ActorType
    account_id: UUID | None = None
    external_identity_hash: str | None = None

    def __post_init__(self) -> None:
        _require_safe_guc_value(self.actor_id, field_name="actor_id", max_length=128)
        if self.external_identity_hash is not None:
            _require_safe_guc_value(
                self.external_identity_hash,
                field_name="external_identity_hash",
                max_length=75,
            )
            if not self.external_identity_hash.startswith("ext:sha256:"):
                raise ValueError("external_identity_hash must use the 'ext:sha256:' prefix.")

        if self.actor_type == ActorType.ACCOUNT:
            if not isinstance(self.account_id, UUID):
                raise ValueError("account_id must be a UUID when actor_type is 'account'.")
            expected = f"acct:{self.account_id}"
            if self.actor_id != expected:
                raise ValueError("actor_id must match 'acct:<account_id>' for account contexts.")
        elif self.actor_type == ActorType.EXTERNAL:
            if self.account_id is not None:
                raise ValueError("account_id must be None when actor_type is 'external'.")
            if self.external_identity_hash is None or self.actor_id != self.external_identity_hash:
                raise ValueError("actor_id must equal external_identity_hash for external context.")
        elif self.actor_type == ActorType.SYSTEM:
            if self.account_id is not None or self.external_identity_hash is not None:
                raise ValueError("System actor context cannot carry account or external identity.")
            if not self.actor_id.startswith("sys:"):
                raise ValueError("System actor_id must use the 'sys:' prefix.")

    @classmethod
    def from_principal(cls, principal: Principal) -> DbActorContext:
        """Build a fail-closed DB actor context from a verified authentication Principal."""
        external_hash = derive_external_identity_hash(principal.issuer, principal.subject)
        if principal.internal_account_id is not None:
            account_uuid = UUID(principal.internal_account_id)
            return cls(
                actor_id=f"acct:{account_uuid}",
                actor_type=ActorType.ACCOUNT,
                account_id=account_uuid,
                external_identity_hash=external_hash,
            )
        return cls(
            actor_id=external_hash,
            actor_type=ActorType.EXTERNAL,
            account_id=None,
            external_identity_hash=external_hash,
        )

    @classmethod
    def system(cls, component: str) -> DbActorContext:
        """Build a non-user system actor context; intentionally leaves account_id unset."""
        return cls(
            actor_id=derive_system_actor_key(component),
            actor_type=ActorType.SYSTEM,
            account_id=None,
            external_identity_hash=None,
        )


async def bind_db_actor_context(session: AsyncSession, actor_context: DbActorContext) -> None:
    """Bind transaction-local PostgreSQL GUCs (`is_local=true`) for RLS inside an active tx."""
    if not session.in_transaction():
        raise RuntimeError(
            "Cannot bind transaction-local actor context outside an active database transaction."
        )
    await session.execute(
        _SET_ACTOR_CONTEXT_SQL,
        {
            "actor_id": actor_context.actor_id,
            "actor_type": actor_context.actor_type.value,
            "account_id": str(actor_context.account_id) if actor_context.account_id else "",
            "external_identity_hash": actor_context.external_identity_hash or "",
        },
    )


class SqlAlchemyUnitOfWork:
    """Explicit transaction boundary backed by an isolated SQLAlchemy AsyncSession per task."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        actor_context: DbActorContext | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._initial_actor_context = actor_context
        self._active_actor_context: DbActorContext | None = None
        self._session: AsyncSession | None = None
        self._committed = False

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("SqlAlchemyUnitOfWork is not active; enter it with 'async with'.")
        return self._session

    @property
    def actor_context(self) -> DbActorContext | None:
        return self._active_actor_context

    @property
    def is_committed(self) -> bool:
        return self._committed

    async def bind_actor_context(self, actor_context: DbActorContext) -> None:
        """Bind or elevate transaction-local actor GUCs within the active transaction."""
        await bind_db_actor_context(self.session, actor_context)
        self._active_actor_context = actor_context

    async def __aenter__(self) -> Self:
        if self._session is not None:
            raise RuntimeError("SqlAlchemyUnitOfWork cannot be re-entered while active.")
        session = self._session_factory()
        try:
            await session.begin()
            if self._initial_actor_context is not None:
                await bind_db_actor_context(session, self._initial_actor_context)
        except BaseException:
            try:
                if session.in_transaction():
                    await asyncio.shield(session.rollback())
            finally:
                await asyncio.shield(session.close())
            raise
        self._session = session
        self._active_actor_context = self._initial_actor_context
        self._committed = False
        return self

    async def commit(self) -> None:
        await self.session.commit()
        self._committed = True

    async def rollback(self) -> None:
        await self.session.rollback()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _ = (exc, tb)
        session = self._session
        if session is None:
            return
        try:
            # Always roll back on exception, cancellation, or uncommitted exit; never auto-commit.
            if exc_type is not None or not self._committed:
                await asyncio.shield(session.rollback())
        finally:
            try:
                await asyncio.shield(session.close())
            finally:
                self._session = None
                self._active_actor_context = None
                self._committed = False
