from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from travel_partner.modules.accounts.domain.entities import Account, AccountStatus, SessionStatus


class BootstrapAccountRequest(BaseModel):
    """Strict payload for idempotent sign-in account bootstrap and trusted session registration."""

    model_config = ConfigDict(extra="forbid")

    device_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Optional non-security client device installation identifier.",
    )
    device_label: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Optional non-security Unicode device display label.",
    )
    display_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Optional initial Unicode display name used only on first account creation.",
    )
    preferred_locale: str | None = Field(
        default=None,
        min_length=2,
        max_length=16,
        description="Optional initial UI locale ('en' in R1).",
    )
    preferred_currency: str | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Optional initial ISO-4217 currency code from iso4217-subset/v1.",
    )
    home_timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional initial canonical IANA timezone identifier.",
    )


class AccountProfileResponse(BaseModel):
    """Canonical profile representation for the authenticated account."""

    account_id: UUID = Field(description="Immutable server-generated canonical account UUID.")
    display_name: str = Field(description="Trimmed Unicode account display name.")
    preferred_locale: str = Field(description="Preferred UI locale.")
    preferred_currency: str = Field(description="Preferred ISO-4217 base currency code.")
    home_timezone: str = Field(description="Canonical IANA home timezone identifier.")
    status: Literal["ACTIVE", "DELETION_PENDING", "DELETED"] = Field(
        description="Current account lifecycle status."
    )
    session_epoch: int = Field(ge=1, description="Monotonic global revocation epoch.")
    current_session_id: UUID = Field(description="Server UUID of the caller's active session.")
    version: int = Field(ge=1, description="Optimistic concurrency version for profile updates.")
    created_at: datetime = Field(description="UTC timestamp when the account was created.")
    updated_at: datetime = Field(description="UTC timestamp of the latest account update.")

    @classmethod
    def from_domain(
        cls,
        *,
        account: Account,
        current_session_id: UUID,
    ) -> AccountProfileResponse:
        status_literal: Literal["ACTIVE", "DELETION_PENDING", "DELETED"]
        if account.status == AccountStatus.DELETION_PENDING:
            status_literal = "DELETION_PENDING"
        elif account.status == AccountStatus.DELETED:
            status_literal = "DELETED"
        else:
            status_literal = "ACTIVE"
        return cls(
            account_id=account.id,
            display_name=account.display_name,
            preferred_locale=account.preferred_locale,
            preferred_currency=account.preferred_currency,
            home_timezone=account.home_timezone,
            status=status_literal,
            session_epoch=account.session_epoch,
            current_session_id=current_session_id,
            version=account.version,
            created_at=account.created_at,
            updated_at=account.updated_at,
        )


class BootstrapAccountResponse(AccountProfileResponse):
    """Account profile plus creation indicator returned by POST /api/v1/account/bootstrap."""

    created: bool = Field(description="True when a new internal account row was provisioned.")

    @classmethod
    def from_bootstrap(
        cls,
        *,
        account: Account,
        current_session_id: UUID,
        created: bool,
    ) -> BootstrapAccountResponse:
        base = AccountProfileResponse.from_domain(
            account=account,
            current_session_id=current_session_id,
        )
        return cls(**base.model_dump(), created=created)


class UpdateAccountRequest(BaseModel):
    """Strict optimistic-concurrency patch payload for PATCH /api/v1/account."""

    model_config = ConfigDict(extra="forbid")

    expected_version: StrictInt = Field(
        ge=1,
        description="Expected current account profile version for optimistic concurrency.",
    )
    display_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Updated trimmed Unicode display name.",
    )
    preferred_locale: str | None = Field(
        default=None,
        min_length=2,
        max_length=16,
        description="Updated UI locale ('en' in R1).",
    )
    preferred_currency: str | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Updated ISO-4217 currency code from iso4217-subset/v1.",
    )
    home_timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Updated canonical IANA timezone identifier.",
    )

    @model_validator(mode="after")
    def _reject_explicit_nulls_and_empty_patch(self) -> UpdateAccountRequest:
        updatable = ("display_name", "preferred_locale", "preferred_currency", "home_timezone")
        provided = [name for name in updatable if name in self.model_fields_set]
        if not provided:
            raise ValueError("At least one updatable profile field must be provided.")
        for name in provided:
            if getattr(self, name) is None:
                raise ValueError(f"Field '{name}' cannot be null.")
        return self


class AccountSessionResponse(BaseModel):
    """Public view of one registered trusted account session (never exposes session hash)."""

    id: UUID = Field(description="Server UUID identifying this session.")
    device_id: str = Field(description="Non-security client device installation identifier.")
    device_label: str = Field(description="Non-security Unicode device display label.")
    status: Literal["ACTIVE", "REVOKED"] = Field(description="Current session status.")
    is_current: bool = Field(description="True if this row corresponds to the caller's JWT.")
    last_seen_at: datetime = Field(description="UTC timestamp when this session was last seen.")
    revoked_at: datetime | None = Field(
        default=None,
        description="UTC timestamp when this session was revoked, if applicable.",
    )
    created_at: datetime = Field(description="UTC timestamp when this session was created.")


class AccountSessionListResponse(BaseModel):
    """List of trusted sessions registered to the authenticated account."""

    sessions: list[AccountSessionResponse] = Field(
        description="Registered sessions ordered deterministically newest first."
    )


class RevokeSessionResponse(BaseModel):
    """Confirmation of a single-session revocation."""

    session_id: UUID = Field(description="Revoked session UUID.")
    status: Literal["REVOKED"] = Field(description="Terminal revoked session status.")
    revoked_at: datetime = Field(description="UTC timestamp when revocation took effect.")

    @classmethod
    def from_status(
        cls,
        *,
        session_id: UUID,
        status: SessionStatus,
        revoked_at: datetime,
    ) -> RevokeSessionResponse:
        if status != SessionStatus.REVOKED:
            raise ValueError("RevokeSessionResponse requires REVOKED session status.")
        return cls(session_id=session_id, status="REVOKED", revoked_at=revoked_at)


class RevokeAllSessionsResponse(BaseModel):
    """Confirmation of account-wide global session revocation."""

    session_epoch: int = Field(ge=1, description="New monotonic account session epoch.")
    revoked_count: int = Field(ge=0, description="Number of ACTIVE sessions transitioned.")
    revoked_before_utc: datetime = Field(
        description="UTC watermark at or before which all previously issued JWTs are revoked."
    )


class SessionStatusResponse(BaseModel):
    """Zero-PII response returned strictly when a signed expired JWT is not revoked."""

    session_status: Literal["EXPIRED_NOT_REVOKED"] = Field(
        description="Confirms the account and session remain ACTIVE despite token expiration."
    )
