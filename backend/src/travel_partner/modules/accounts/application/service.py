from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from travel_partner.core.auth import (
    BEARER_CHALLENGE_HEADERS,
    AuthorizationRequest,
    Authorizer,
    Principal,
    derive_external_identity_hash,
    derive_external_session_hash,
    require_authorized,
)
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.ports import (
    AccountsUnitOfWork,
    AccountsUnitOfWorkFactory,
)
from travel_partner.modules.accounts.domain.entities import (
    Account,
    AccountSession,
    AccountStatus,
    AuthenticatedAccountSession,
    SessionStatus,
)
from travel_partner.modules.accounts.domain.validators import (
    DEFAULT_DEVICE_ID,
    DEFAULT_DEVICE_LABEL,
    DEFAULT_DISPLAY_NAME,
    DEFAULT_HOME_TIMEZONE,
    DEFAULT_PREFERRED_CURRENCY,
    DEFAULT_PREFERRED_LOCALE,
    validate_device_id,
    validate_device_label,
    validate_display_name,
    validate_iana_timezone,
    validate_preferred_currency,
    validate_preferred_locale,
)

SESSION_LAST_SEEN_THROTTLE = timedelta(minutes=5)


def _unauthenticated() -> AppError:
    return AppError(
        code=ErrorCode.UNAUTHENTICATED,
        detail="Valid authentication credentials are required.",
        headers=BEARER_CHALLENGE_HEADERS,
    )


def _session_revoked() -> AppError:
    return AppError(
        code=ErrorCode.SESSION_REVOKED,
        detail="This authentication session has been revoked.",
        headers=BEARER_CHALLENGE_HEADERS,
        extensions={"session_revoked": True},
    )


def _require_signed_session_claims(principal: Principal) -> tuple[str, datetime]:
    if principal.session_id is None or principal.issued_at is None:
        raise _unauthenticated()
    return principal.session_id, principal.issued_at


def _is_globally_revoked(account: Account, issued_at: datetime) -> bool:
    if account.session_revoked_before_utc is None:
        return False
    # Inclusive second-floor comparison closes same-second revoke-all races deterministically.
    return math.floor(issued_at.timestamp()) <= math.floor(
        account.session_revoked_before_utc.timestamp()
    )


@dataclass(frozen=True, slots=True)
class BootstrapAccountCommand:
    device_id: str | None = None
    device_label: str | None = None
    display_name: str | None = None
    preferred_locale: str | None = None
    preferred_currency: str | None = None
    home_timezone: str | None = None


@dataclass(frozen=True, slots=True)
class BootstrapAccountResult:
    account: Account
    current_session_id: UUID
    created: bool


@dataclass(frozen=True, slots=True)
class AccountProfileResult:
    account: Account
    current_session_id: UUID


@dataclass(frozen=True, slots=True)
class UpdateAccountCommand:
    expected_version: int
    display_name: str | None = None
    preferred_locale: str | None = None
    preferred_currency: str | None = None
    home_timezone: str | None = None


@dataclass(frozen=True, slots=True)
class AccountSessionView:
    session: AccountSession
    is_current: bool


@dataclass(frozen=True, slots=True)
class RevokeSessionResult:
    session_id: UUID
    status: SessionStatus
    revoked_at: datetime


@dataclass(frozen=True, slots=True)
class RevokeAllSessionsResult:
    session_epoch: int
    revoked_count: int
    revoked_before_utc: datetime


@dataclass(frozen=True, slots=True)
class SessionStatusResult:
    session_status: Literal["EXPIRED_NOT_REVOKED"]


async def resolve_authenticated_account_session(
    uow: AccountsUnitOfWork,
    principal: Principal,
) -> AuthenticatedAccountSession:
    """Resolve and enforce ACTIVE account + ACTIVE signed session inside an open UoW.

    Fails closed:
    - Missing signed `session_id` or `issued_at` -> 401 UNAUTHENTICATED
    - Unbootstrapped account or session -> 403 FORBIDDEN
    - Non-ACTIVE account -> 403 FORBIDDEN
    - Globally revoked (`iat <= floor(session_revoked_before_utc)`) or `REVOKED` session ->
      401 SESSION_REVOKED (`session_revoked: true`)
    """
    session_id_claim, issued_at = _require_signed_session_claims(principal)
    ext_identity_hash = derive_external_identity_hash(principal.issuer, principal.subject)
    ext_session_hash = derive_external_session_hash(principal.issuer, session_id_claim)

    account = await uow.accounts.get_by_external_identity_hash(ext_identity_hash)
    if (
        account is None
        or account.issuer != principal.issuer
        or account.external_subject != principal.subject
    ):
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail="Account bootstrap is required before accessing this resource.",
        )

    mapped_principal = replace(principal, internal_account_id=str(account.id))
    await uow.elevate_to_account(mapped_principal)

    if account.status != AccountStatus.ACTIVE:
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail="This account is not active.",
        )

    if _is_globally_revoked(account, issued_at):
        raise _session_revoked()

    session = await uow.sessions.get_by_external_hash(
        account_id=account.id,
        external_session_id_hash=ext_session_hash,
    )
    if session is None:
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail="Account bootstrap is required for this session.",
        )
    if session.status != SessionStatus.ACTIVE:
        raise _session_revoked()

    return AuthenticatedAccountSession(
        principal=mapped_principal,
        account=account,
        session=session,
    )


class AccountsService:
    """Application use cases for account bootstrap, profile management, and trusted sessions."""

    def __init__(
        self,
        *,
        uow_factory: AccountsUnitOfWorkFactory,
        authorizer: Authorizer,
        clock: Clock,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer
        self._clock = clock

    async def bootstrap_account(
        self,
        principal: Principal,
        command: BootstrapAccountCommand,
        *,
        request_id: str | None = None,
        correlation_id: str | None = None,
    ) -> BootstrapAccountResult:
        session_id_claim, issued_at = _require_signed_session_claims(principal)
        validated_device_id = (
            validate_device_id(command.device_id) if command.device_id is not None else None
        )
        validated_device_label = (
            validate_device_label(command.device_label)
            if command.device_label is not None
            else None
        )
        validated_display_name = (
            validate_display_name(command.display_name)
            if command.display_name is not None
            else DEFAULT_DISPLAY_NAME
        )
        validated_locale = (
            validate_preferred_locale(command.preferred_locale)
            if command.preferred_locale is not None
            else DEFAULT_PREFERRED_LOCALE
        )
        validated_currency = (
            validate_preferred_currency(command.preferred_currency)
            if command.preferred_currency is not None
            else DEFAULT_PREFERRED_CURRENCY
        )
        validated_timezone = (
            validate_iana_timezone(command.home_timezone)
            if command.home_timezone is not None
            else DEFAULT_HOME_TIMEZONE
        )

        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=principal,
                action="account.bootstrap",
                resource_type="account",
            ),
        )

        ext_identity_hash = derive_external_identity_hash(principal.issuer, principal.subject)
        ext_session_hash = derive_external_session_hash(principal.issuer, session_id_claim)
        now = self._clock.now()

        async with self._uow_factory.open_for_principal(principal) as uow:
            account_created = False
            account = await uow.accounts.get_by_external_identity_hash(ext_identity_hash)
            if account is None:
                candidate = Account(
                    id=uuid4(),
                    issuer=principal.issuer,
                    external_subject=principal.subject,
                    external_identity_hash=ext_identity_hash,
                    display_name=validated_display_name,
                    preferred_locale=validated_locale,
                    preferred_currency=validated_currency,
                    home_timezone=validated_timezone,
                    status=AccountStatus.ACTIVE,
                    deletion_requested_at=None,
                    session_epoch=1,
                    session_revoked_before_utc=None,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
                inserted = await uow.accounts.create_if_absent(candidate)
                if inserted is not None:
                    account = inserted
                    account_created = True
                else:
                    account = await uow.accounts.get_by_external_identity_hash(ext_identity_hash)

            if (
                account is None
                or account.issuer != principal.issuer
                or account.external_subject != principal.subject
            ):
                raise AppError(
                    code=ErrorCode.FORBIDDEN,
                    detail="Unable to resolve account for verified identity.",
                )

            mapped_principal = replace(principal, internal_account_id=str(account.id))
            await uow.elevate_to_account(mapped_principal)

            if account.status != AccountStatus.ACTIVE:
                raise AppError(
                    code=ErrorCode.FORBIDDEN,
                    detail="This account is not active.",
                )

            if _is_globally_revoked(account, issued_at):
                raise _session_revoked()

            session = await uow.sessions.get_by_external_hash(
                account_id=account.id,
                external_session_id_hash=ext_session_hash,
            )
            if session is not None:
                if session.status != SessionStatus.ACTIVE:
                    raise _session_revoked()
                next_device_id = (
                    validated_device_id if validated_device_id is not None else session.device_id
                )
                next_device_label = (
                    validated_device_label
                    if validated_device_label is not None
                    else session.device_label
                )
                metadata_changed = (
                    next_device_id != session.device_id or next_device_label != session.device_label
                )
                last_seen_due = (now - session.last_seen_at) >= SESSION_LAST_SEEN_THROTTLE
                if metadata_changed or last_seen_due:
                    updated_session = await uow.sessions.update_active_metadata(
                        account_id=account.id,
                        session_id=session.id,
                        device_id=next_device_id,
                        device_label=next_device_label,
                        last_seen_at=now if last_seen_due else session.last_seen_at,
                        updated_at=now,
                    )
                    if updated_session is None:
                        raise _session_revoked()
                    session = updated_session
            else:
                candidate_session = AccountSession(
                    id=uuid4(),
                    account_id=account.id,
                    external_session_id_hash=ext_session_hash,
                    device_id=validated_device_id or DEFAULT_DEVICE_ID,
                    device_label=validated_device_label or DEFAULT_DEVICE_LABEL,
                    status=SessionStatus.ACTIVE,
                    last_seen_at=now,
                    revoked_at=None,
                    created_at=now,
                    updated_at=now,
                )
                inserted_session = await uow.sessions.create_if_absent(candidate_session)
                if inserted_session is not None:
                    session = inserted_session
                else:
                    session = await uow.sessions.get_by_external_hash(
                        account_id=account.id,
                        external_session_id_hash=ext_session_hash,
                    )
                    if session is None or session.status != SessionStatus.ACTIVE:
                        raise _session_revoked()

            if account_created:
                await uow.record_audit(
                    principal=mapped_principal,
                    action="ACCOUNT_BOOTSTRAPPED",
                    target_type="account",
                    target_id=str(account.id),
                    after_version=account.version,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    metadata={"device_id": session.device_id, "outcome": "created"},
                )

            await uow.commit()
            return BootstrapAccountResult(
                account=account,
                current_session_id=session.id,
                created=account_created,
            )

    async def check_session_status(self, principal: Principal) -> SessionStatusResult:
        """Read-only, zero-PII revocation check for locked clients holding an expired signed JWT."""
        session_id_claim, issued_at = _require_signed_session_claims(principal)
        ext_identity_hash = derive_external_identity_hash(principal.issuer, principal.subject)
        ext_session_hash = derive_external_session_hash(principal.issuer, session_id_claim)

        async with self._uow_factory.open_for_principal(principal) as uow:
            account = await uow.accounts.get_by_external_identity_hash(ext_identity_hash)
            if (
                account is None
                or account.issuer != principal.issuer
                or account.external_subject != principal.subject
            ):
                raise _session_revoked()

            if account.status != AccountStatus.ACTIVE:
                raise _session_revoked()

            if _is_globally_revoked(account, issued_at):
                raise _session_revoked()

            mapped_principal = replace(principal, internal_account_id=str(account.id))
            await uow.elevate_to_account(mapped_principal)

            session = await uow.sessions.get_by_external_hash(
                account_id=account.id,
                external_session_id_hash=ext_session_hash,
            )
            if session is None or session.status != SessionStatus.ACTIVE:
                raise _session_revoked()

        return SessionStatusResult(session_status="EXPIRED_NOT_REVOKED")

    async def get_current_account(self, principal: Principal) -> AccountProfileResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="account.read",
                    resource_type="account",
                    resource_id=str(auth.account.id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            return AccountProfileResult(
                account=auth.account,
                current_session_id=auth.session.id,
            )

    async def update_current_account(
        self,
        principal: Principal,
        command: UpdateAccountCommand,
        *,
        request_id: str | None = None,
        correlation_id: str | None = None,
    ) -> AccountProfileResult:
        validated_display_name = (
            validate_display_name(command.display_name)
            if command.display_name is not None
            else None
        )
        validated_locale = (
            validate_preferred_locale(command.preferred_locale)
            if command.preferred_locale is not None
            else None
        )
        validated_currency = (
            validate_preferred_currency(command.preferred_currency)
            if command.preferred_currency is not None
            else None
        )
        validated_timezone = (
            validate_iana_timezone(command.home_timezone)
            if command.home_timezone is not None
            else None
        )
        if (
            validated_display_name is None
            and validated_locale is None
            and validated_currency is None
            and validated_timezone is None
        ):
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Request validation failed.",
                validation_issues=(
                    {
                        "field": "body",
                        "code": "value_error",
                        "message": "At least one updatable profile field must be provided.",
                    },
                ),
            )

        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="account.update",
                    resource_type="account",
                    resource_id=str(auth.account.id),
                    owner_account_id=str(auth.account.id),
                ),
            )

            locked = await uow.accounts.get_by_id_for_update(auth.account.id)
            if locked is None or locked.status != AccountStatus.ACTIVE:
                raise AppError(
                    code=ErrorCode.FORBIDDEN,
                    detail="This account is not active.",
                )

            _, issued_at = _require_signed_session_claims(principal)
            if _is_globally_revoked(locked, issued_at):
                raise _session_revoked()

            if locked.version != command.expected_version:
                raise AppError(
                    code=ErrorCode.VERSION_CONFLICT,
                    detail="Account profile version does not match the current server version.",
                    extensions={
                        "server_version": locked.version,
                        "server_snapshot": locked.to_public_snapshot(),
                    },
                )

            next_display_name = (
                validated_display_name
                if validated_display_name is not None
                else locked.display_name
            )
            next_locale = (
                validated_locale if validated_locale is not None else locked.preferred_locale
            )
            next_currency = (
                validated_currency if validated_currency is not None else locked.preferred_currency
            )
            next_timezone = (
                validated_timezone if validated_timezone is not None else locked.home_timezone
            )

            changed_fields: list[str] = []
            if next_display_name != locked.display_name:
                changed_fields.append("display_name")
            if next_locale != locked.preferred_locale:
                changed_fields.append("preferred_locale")
            if next_currency != locked.preferred_currency:
                changed_fields.append("preferred_currency")
            if next_timezone != locked.home_timezone:
                changed_fields.append("home_timezone")

            now = self._clock.now()
            updated = await uow.accounts.update_profile(
                account_id=locked.id,
                expected_version=command.expected_version,
                display_name=next_display_name,
                preferred_locale=next_locale,
                preferred_currency=next_currency,
                home_timezone=next_timezone,
                updated_at=now,
            )
            if updated is None:
                latest = await uow.accounts.get_by_id_for_update(auth.account.id)
                extensions = (
                    {
                        "server_version": latest.version,
                        "server_snapshot": latest.to_public_snapshot(),
                    }
                    if latest is not None
                    else None
                )
                raise AppError(
                    code=ErrorCode.VERSION_CONFLICT,
                    detail="Account profile version does not match the current server version.",
                    extensions=extensions,
                )

            await uow.record_audit(
                principal=auth.principal,
                action="ACCOUNT_UPDATED",
                target_type="account",
                target_id=str(updated.id),
                before_version=locked.version,
                after_version=updated.version,
                request_id=request_id,
                correlation_id=correlation_id,
                metadata={"changed_fields": sorted(changed_fields), "outcome": "updated"},
            )
            await uow.commit()
            return AccountProfileResult(
                account=updated,
                current_session_id=auth.session.id,
            )

    async def list_account_sessions(self, principal: Principal) -> list[AccountSessionView]:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="account.sessions.list",
                    resource_type="account_session",
                    owner_account_id=str(auth.account.id),
                ),
            )
            sessions = await uow.sessions.list_for_account(auth.account.id)
            return [
                AccountSessionView(
                    session=item,
                    is_current=(item.id == auth.session.id),
                )
                for item in sessions
            ]

    async def revoke_current_session(
        self,
        principal: Principal,
        *,
        request_id: str | None = None,
        correlation_id: str | None = None,
    ) -> RevokeSessionResult:
        now = self._clock.now()
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="account.sessions.revoke",
                    resource_type="account_session",
                    resource_id=str(auth.session.id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            revoked = await uow.sessions.revoke_one(
                account_id=auth.account.id,
                session_id=auth.session.id,
                revoked_at=now,
            )
            if revoked is None or revoked.revoked_at is None:
                raise _session_revoked()

            await uow.record_audit(
                principal=auth.principal,
                action="LOGOUT",
                target_type="account_session",
                target_id=str(revoked.id),
                request_id=request_id,
                correlation_id=correlation_id,
                metadata={
                    "device_id": revoked.device_id,
                    "previous_status": SessionStatus.ACTIVE.value,
                    "new_status": SessionStatus.REVOKED.value,
                    "outcome": "revoked",
                },
            )
            await uow.commit()
            return RevokeSessionResult(
                session_id=revoked.id,
                status=revoked.status,
                revoked_at=revoked.revoked_at,
            )

    async def revoke_session(
        self,
        principal: Principal,
        *,
        session_id: UUID,
        request_id: str | None = None,
        correlation_id: str | None = None,
    ) -> RevokeSessionResult:
        now = self._clock.now()
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="account.sessions.revoke",
                    resource_type="account_session",
                    resource_id=str(session_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            target = await uow.sessions.get_by_id_for_account(
                account_id=auth.account.id,
                session_id=session_id,
            )
            if target is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested session was not found.",
                )

            if target.status == SessionStatus.REVOKED and target.revoked_at is not None:
                return RevokeSessionResult(
                    session_id=target.id,
                    status=target.status,
                    revoked_at=target.revoked_at,
                )

            revoked = await uow.sessions.revoke_one(
                account_id=auth.account.id,
                session_id=target.id,
                revoked_at=now,
            )
            if revoked is None or revoked.revoked_at is None:
                # Concurrent revoke transitioned the session to REVOKED first.
                refreshed = await uow.sessions.get_by_id_for_account(
                    account_id=auth.account.id,
                    session_id=target.id,
                )
                if refreshed is None or refreshed.revoked_at is None:
                    raise AppError(
                        code=ErrorCode.NOT_FOUND,
                        detail="The requested session was not found.",
                    )
                return RevokeSessionResult(
                    session_id=refreshed.id,
                    status=refreshed.status,
                    revoked_at=refreshed.revoked_at,
                )

            await uow.record_audit(
                principal=auth.principal,
                action="SESSION_REVOKED",
                target_type="account_session",
                target_id=str(revoked.id),
                request_id=request_id,
                correlation_id=correlation_id,
                metadata={
                    "device_id": revoked.device_id,
                    "previous_status": SessionStatus.ACTIVE.value,
                    "new_status": SessionStatus.REVOKED.value,
                    "outcome": "revoked",
                },
            )
            await uow.commit()
            return RevokeSessionResult(
                session_id=revoked.id,
                status=revoked.status,
                revoked_at=revoked.revoked_at,
            )

    async def revoke_all_sessions(
        self,
        principal: Principal,
        *,
        request_id: str | None = None,
        correlation_id: str | None = None,
    ) -> RevokeAllSessionsResult:
        now = self._clock.now()
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="account.sessions.revoke",
                    resource_type="account_session",
                    owner_account_id=str(auth.account.id),
                ),
            )
            locked = await uow.accounts.get_by_id_for_update(auth.account.id)
            if locked is None or locked.status != AccountStatus.ACTIVE:
                raise AppError(
                    code=ErrorCode.FORBIDDEN,
                    detail="This account is not active.",
                )
            _, issued_at = _require_signed_session_claims(principal)
            if _is_globally_revoked(locked, issued_at):
                raise _session_revoked()

            updated_account = await uow.accounts.bump_session_epoch(
                account_id=locked.id,
                revoked_before_utc=now,
                updated_at=now,
            )
            if updated_account is None or updated_account.session_revoked_before_utc is None:
                raise AppError(
                    code=ErrorCode.FORBIDDEN,
                    detail="This account is not active.",
                )

            revoked_count = await uow.sessions.revoke_all_active(
                account_id=locked.id,
                revoked_at=now,
            )
            await uow.record_audit(
                principal=auth.principal,
                action="REVOKE_ALL_SESSIONS",
                target_type="account",
                target_id=str(locked.id),
                request_id=request_id,
                correlation_id=correlation_id,
                metadata={"count": revoked_count, "outcome": "revoked"},
            )
            await uow.commit()
            return RevokeAllSessionsResult(
                session_epoch=updated_account.session_epoch,
                revoked_count=revoked_count,
                revoked_before_utc=updated_account.session_revoked_before_utc,
            )
