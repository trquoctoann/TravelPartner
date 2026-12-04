from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.domain.entities import Account, AccountSession


class AccountRepository(Protocol):
    """Persistence port for internal accounts inside an active UnitOfWork."""

    async def get_by_external_identity_hash(
        self,
        external_identity_hash: str,
    ) -> Account | None: ...

    async def get_by_id_for_update(self, account_id: UUID) -> Account | None: ...

    async def create_if_absent(self, account: Account) -> Account | None: ...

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
    ) -> Account | None: ...

    async def bump_session_epoch(
        self,
        *,
        account_id: UUID,
        revoked_before_utc: datetime,
        updated_at: datetime,
    ) -> Account | None: ...


class AccountSessionRepository(Protocol):
    """Persistence port for trusted account sessions inside an active UnitOfWork."""

    async def get_by_external_hash(
        self,
        *,
        account_id: UUID,
        external_session_id_hash: str,
    ) -> AccountSession | None: ...

    async def get_by_id_for_account(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
    ) -> AccountSession | None: ...

    async def list_for_account(self, account_id: UUID) -> list[AccountSession]: ...

    async def create_if_absent(self, session: AccountSession) -> AccountSession | None: ...

    async def update_active_metadata(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
        device_id: str,
        device_label: str,
        last_seen_at: datetime,
        updated_at: datetime,
    ) -> AccountSession | None: ...

    async def revoke_one(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
        revoked_at: datetime,
    ) -> AccountSession | None: ...

    async def revoke_all_active(
        self,
        *,
        account_id: UUID,
        revoked_at: datetime,
    ) -> int: ...


class AccountsUnitOfWork(Protocol):
    """Transaction boundary exposing account/session repos, RLS elevation, and audit writing."""

    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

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


class AccountsUnitOfWorkFactory(Protocol):
    """Factory opening an isolated AccountsUnitOfWork bound to the caller's initial context."""

    def open_for_principal(self, principal: Principal) -> AccountsUnitOfWork: ...
