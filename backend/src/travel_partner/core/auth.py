from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from travel_partner.core.errors import AppError, ErrorCode

BEARER_CHALLENGE_HEADERS: dict[str, str] = {
    "WWW-Authenticate": 'Bearer realm="travel-partner"',
}
_SYSTEM_ACTOR_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,119}$")
_MAX_INTERNAL_ACCOUNT_ID_LENGTH = 120


class ActorType(StrEnum):
    """Canonical actor classification stored in audit and reliability ledgers."""

    ACCOUNT = "account"
    EXTERNAL = "external"
    SYSTEM = "system"


def _validate_canonical_identity_part(
    value: str,
    *,
    field_name: str,
    max_length: int | None,
) -> str:
    if not value or value != value.strip():
        raise ValueError(f"{field_name} must be a non-empty canonical string without outer spaces.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    if max_length is not None and len(value) > max_length:
        raise ValueError(f"{field_name} exceeds maximum length of {max_length} characters.")
    return value


def derive_external_identity_hash(issuer: str, subject: str) -> str:
    """Derive a collision-free `ext:sha256:<hex>` key from verified `(issuer, subject)`."""
    clean_issuer = _validate_canonical_identity_part(issuer, field_name="issuer", max_length=None)
    clean_subject = _validate_canonical_identity_part(
        subject, field_name="subject", max_length=None
    )
    encoded = json.dumps(
        [clean_issuer, clean_subject], separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return f"ext:sha256:{digest}"


def derive_external_session_hash(issuer: str, session_id: str) -> str:
    """Derive a collision-free `sid:sha256:<hex>` key from verified `(issuer, session_id)`."""
    clean_issuer = _validate_canonical_identity_part(issuer, field_name="issuer", max_length=None)
    clean_session_id = _validate_canonical_identity_part(
        session_id, field_name="session_id", max_length=None
    )
    encoded = json.dumps(
        [clean_issuer, clean_session_id], separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return f"sid:sha256:{digest}"


def derive_actor_identity(principal: Principal) -> tuple[str, ActorType]:
    """Derive a collision-free canonical `(actor_id, actor_type)` pair from a verified Principal.

    Uses `acct:<internal_account_id>` when an internal account mapping exists; otherwise hashes
    the JSON-encoded `[issuer, subject]` pair into `ext:sha256:<hex>` so arbitrary subject
    characters cannot collide and raw IdP subjects are not persisted directly.
    """
    if principal.internal_account_id is not None:
        account_id = _validate_canonical_identity_part(
            principal.internal_account_id,
            field_name="internal_account_id",
            max_length=_MAX_INTERNAL_ACCOUNT_ID_LENGTH,
        )
        return f"acct:{account_id}", ActorType.ACCOUNT

    return derive_external_identity_hash(principal.issuer, principal.subject), ActorType.EXTERNAL


def derive_actor_key(principal: Principal) -> str:
    """Return the canonical `actor_id` used for idempotency scope and audit attribution."""
    actor_id, _ = derive_actor_identity(principal)
    return actor_id


def derive_system_actor_key(component: str) -> str:
    """Return a namespaced system actor key (`sys:<component>`) for runtime/operator actions."""
    if not _SYSTEM_ACTOR_RE.fullmatch(component):
        raise ValueError(
            "System actor component must match lowercase identifier pattern "
            "'^[a-z0-9][a-z0-9._:-]{0,119}$'."
        )
    return f"sys:{component}"


@dataclass(frozen=True, slots=True)
class Principal:
    """Verified caller identity extracted from a trusted authentication token."""

    issuer: str
    subject: str
    scopes: frozenset[str] = frozenset()
    token_id: str | None = None
    internal_account_id: str | None = None
    issued_at: datetime | None = None
    session_id: str | None = None
    token_role: str | None = None

    @property
    def external_identity(self) -> str:
        """Canonical external identity key combining trusted issuer and subject."""
        return f"{self.issuer}|{self.subject}"

    @property
    def actor_key(self) -> str:
        """Server-derived canonical actor key for idempotency and audit isolation."""
        return derive_actor_key(self)


class TokenVerifier(Protocol):
    """Port verifying a raw bearer JWT into a trusted Principal."""

    async def verify(self, token: str) -> Principal: ...


@runtime_checkable
class ExpiredWindowTokenVerifier(TokenVerifier, Protocol):
    """Verifier supporting bounded expired-token verification strictly for session-status checks."""

    async def verify_allowing_expired(
        self,
        token: str,
        *,
        max_expired_seconds: int,
    ) -> Principal: ...


class UnconfiguredTokenVerifier:
    """Fail-closed verifier used when authentication is disabled in local development."""

    async def verify(
        self,
        token: str,
        *,
        allow_expired_within_seconds: int | None = None,
    ) -> Principal:
        _ = (token, allow_expired_within_seconds)
        raise AppError(
            code=ErrorCode.AUTH_NOT_CONFIGURED,
            detail="Authentication is not configured in this environment.",
        )

    async def verify_allowing_expired(
        self,
        token: str,
        *,
        max_expired_seconds: int,
    ) -> Principal:
        return await self.verify(
            token,
            allow_expired_within_seconds=max_expired_seconds,
        )


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """Action and resource scope evaluated by an Authorizer."""

    principal: Principal
    action: str
    resource_type: str
    resource_id: str | None = None
    owner_account_id: str | None = None


@dataclass(frozen=True, slots=True)
class AuthorizationDecision:
    allowed: bool
    reason: str


class Authorizer(Protocol):
    """Application authorization port enforcing deny-by-default access policies."""

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision: ...


class DenyByDefaultAuthorizer:
    """Runtime default authorizer that rejects all actions until explicit policies exist."""

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        _ = request
        return AuthorizationDecision(
            allowed=False,
            reason="Access denied by default policy.",
        )


async def require_authorized(
    authorizer: Authorizer,
    request: AuthorizationRequest,
) -> None:
    decision = await authorizer.authorize(request)
    if not decision.allowed:
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail="You do not have permission to perform this action.",
        )
