from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from travel_partner.core.errors import AppError, ErrorCode

BEARER_CHALLENGE_HEADERS: dict[str, str] = {
    "WWW-Authenticate": 'Bearer realm="travel-partner"',
}


@dataclass(frozen=True, slots=True)
class Principal:
    """Verified caller identity extracted from a trusted authentication token."""

    issuer: str
    subject: str
    scopes: frozenset[str] = frozenset()
    token_id: str | None = None
    internal_account_id: str | None = None

    @property
    def external_identity(self) -> str:
        """Canonical external identity key combining trusted issuer and subject."""
        return f"{self.issuer}|{self.subject}"


class TokenVerifier(Protocol):
    """Port verifying a raw bearer JWT into a trusted Principal."""

    async def verify(self, token: str) -> Principal: ...


class UnconfiguredTokenVerifier:
    """Fail-closed verifier used when authentication is disabled in local development."""

    async def verify(self, token: str) -> Principal:
        _ = token
        raise AppError(
            code=ErrorCode.AUTH_NOT_CONFIGURED,
            detail="Authentication is not configured in this environment.",
        )


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """Action and resource scope evaluated by an Authorizer."""

    principal: Principal
    action: str
    resource_type: str
    resource_id: str | None = None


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
