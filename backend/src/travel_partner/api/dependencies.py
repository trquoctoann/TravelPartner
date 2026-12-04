from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from travel_partner.core.auth import (
    BEARER_CHALLENGE_HEADERS,
    Authorizer,
    DenyByDefaultAuthorizer,
    ExpiredWindowTokenVerifier,
    Principal,
    TokenVerifier,
    UnconfiguredTokenVerifier,
)
from travel_partner.core.errors import AppError, ErrorCode

SESSION_STATUS_MAX_EXPIRED_SECONDS = 180 * 86400

bearer_security = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="OIDC Bearer JWT verified against trusted JWKS configuration.",
)


def _extract_verifier_and_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
) -> tuple[TokenVerifier, str]:
    verifier: TokenVerifier | None = getattr(request.app.state, "token_verifier", None)
    if verifier is None or isinstance(verifier, UnconfiguredTokenVerifier):
        raise AppError(
            code=ErrorCode.AUTH_NOT_CONFIGURED,
            detail="Authentication is not configured in this environment.",
        )

    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError(
            code=ErrorCode.UNAUTHENTICATED,
            detail="Valid authentication credentials are required.",
            headers=BEARER_CHALLENGE_HEADERS,
        )

    token = credentials.credentials.strip()
    if not token or any(ch.isspace() for ch in token):
        raise AppError(
            code=ErrorCode.UNAUTHENTICATED,
            detail="Valid authentication credentials are required.",
            headers=BEARER_CHALLENGE_HEADERS,
        )

    return verifier, token


async def get_current_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_security)],
) -> Principal:
    """Verify the Bearer token via the configured TokenVerifier, failing closed if unconfigured."""
    verifier, token = _extract_verifier_and_token(request, credentials)
    return await verifier.verify(token)


async def get_expired_or_active_signed_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_security)],
) -> Principal:
    """Verify a signed Bearer JWT tolerating expiry up to 180 days strictly for session-status."""
    verifier, token = _extract_verifier_and_token(request, credentials)
    if isinstance(verifier, ExpiredWindowTokenVerifier):
        return await verifier.verify_allowing_expired(
            token,
            max_expired_seconds=SESSION_STATUS_MAX_EXPIRED_SECONDS,
        )
    raise AppError(
        code=ErrorCode.UNAUTHENTICATED,
        detail="Valid authentication credentials are required.",
        headers=BEARER_CHALLENGE_HEADERS,
    )


def get_authorizer(request: Request) -> Authorizer:
    """Return the process Authorizer, defaulting to deny-by-default if uninitialized."""
    authorizer: Authorizer | None = getattr(request.app.state, "authorizer", None)
    if authorizer is None:
        return DenyByDefaultAuthorizer()
    return authorizer
