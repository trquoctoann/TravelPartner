from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status

from travel_partner.api.dependencies import (
    get_current_principal,
    get_expired_or_active_signed_principal,
)
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails, resolve_request_id
from travel_partner.api.strict_json import StrictJsonRoute
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.service import (
    AccountsService,
    BootstrapAccountCommand,
    UpdateAccountCommand,
)
from travel_partner.modules.accounts.domain.entities import SessionStatus
from travel_partner.modules.accounts.presentation.schemas import (
    AccountProfileResponse,
    AccountSessionListResponse,
    AccountSessionResponse,
    BootstrapAccountRequest,
    BootstrapAccountResponse,
    RevokeAllSessionsResponse,
    RevokeSessionResponse,
    SessionStatusResponse,
    UpdateAccountRequest,
)


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_accounts_service(request: Request) -> AccountsService:
    service: AccountsService | None = getattr(request.app.state, "accounts_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Account persistence service is unavailable.",
        )
    return service


def _get_correlation_id(request: Request) -> str | None:
    corr = getattr(request.state, "correlation_id", None)
    return corr if isinstance(corr, str) and corr else None


def create_accounts_router() -> APIRouter:
    """Create R1.0 account bootstrap, profile, and trusted session management routes."""
    router = APIRouter(
        prefix="/api/v1/account",
        tags=["Accounts"],
        route_class=StrictJsonRoute,
    )

    @router.post(
        "/bootstrap",
        operation_id="bootstrapAccount",
        summary="Resolve or provision internal account and trusted session",
        description=(
            "Idempotently resolves (issuer, subject) to an internal account and registers or "
            "refreshes the caller's trusted session bound strictly to the JWT's signed "
            "session_id/sid claim. Rejects revoked sessions with 401 SESSION_REVOKED."
        ),
        response_model=BootstrapAccountResponse,
        status_code=status.HTTP_200_OK,
        responses={
            201: {
                "description": "New internal account and trusted session provisioned.",
                "model": BootstrapAccountResponse,
            },
            401: _problem_response(
                "Missing/invalid Bearer token, missing signed session claim, or revoked session."
            ),
            403: _problem_response("Insufficient scopes or non-ACTIVE account."),
            422: _problem_response("Invalid JSON or request payload validation failure."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def bootstrap_account(
        request: Request,
        response: Response,
        payload: BootstrapAccountRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> BootstrapAccountResponse:
        result = await service.bootstrap_account(
            principal,
            BootstrapAccountCommand(
                device_id=payload.device_id,
                device_label=payload.device_label,
                display_name=payload.display_name,
                preferred_locale=payload.preferred_locale,
                preferred_currency=payload.preferred_currency,
                home_timezone=payload.home_timezone,
            ),
            request_id=resolve_request_id(request),
            correlation_id=_get_correlation_id(request),
        )
        if result.created:
            response.status_code = status.HTTP_201_CREATED
        return BootstrapAccountResponse.from_bootstrap(
            account=result.account,
            current_session_id=result.current_session_id,
            created=result.created,
        )

    @router.post(
        "/session-status",
        operation_id="checkAccountSessionStatus",
        summary="Check revocation status for an expired signed access token",
        description=(
            "Read-only, zero-PII endpoint verifying JWKS signature, issuer, audience, and signed "
            "session_id/iat (tolerating exp up to 180 days past expiry strictly on this route) to "
            "distinguish revoked sessions (401 SESSION_REVOKED) from natural expiry."
        ),
        response_model=SessionStatusResponse,
        responses={
            401: _problem_response(
                "Invalid/untrusted token or expired > 180d (UNAUTHENTICATED), or revoked/unknown "
                "session/account (SESSION_REVOKED)."
            ),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def check_session_status(
        principal: Annotated[Principal, Depends(get_expired_or_active_signed_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> SessionStatusResponse:
        result = await service.check_session_status(principal)
        return SessionStatusResponse(session_status=result.session_status)

    @router.get(
        "",
        operation_id="getCurrentAccount",
        summary="Return authenticated account profile",
        description=(
            "Returns the caller's canonical account profile, session_epoch, and current session "
            "UUID after verifying an ACTIVE account and ACTIVE signed session."
        ),
        response_model=AccountProfileResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def get_current_account(
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> AccountProfileResponse:
        result = await service.get_current_account(principal)
        return AccountProfileResponse.from_domain(
            account=result.account,
            current_session_id=result.current_session_id,
        )

    @router.patch(
        "",
        operation_id="updateCurrentAccount",
        summary="Update authenticated account profile",
        description=(
            "Updates display_name, preferred_currency, home_timezone, and/or preferred_locale "
            "using required expected_version optimistic concurrency."
        ),
        response_model=AccountProfileResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            409: _problem_response(
                "Version conflict with server_version and server_snapshot extensions."
            ),
            422: _problem_response("Invalid JSON or field validation error."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def update_current_account(
        request: Request,
        payload: UpdateAccountRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> AccountProfileResponse:
        result = await service.update_current_account(
            principal,
            UpdateAccountCommand(
                expected_version=payload.expected_version,
                display_name=payload.display_name,
                preferred_locale=payload.preferred_locale,
                preferred_currency=payload.preferred_currency,
                home_timezone=payload.home_timezone,
            ),
            request_id=resolve_request_id(request),
            correlation_id=_get_correlation_id(request),
        )
        return AccountProfileResponse.from_domain(
            account=result.account,
            current_session_id=result.current_session_id,
        )

    @router.get(
        "/sessions",
        operation_id="listAccountSessions",
        summary="List caller's trusted account sessions",
        description=(
            "Returns registered sessions for the caller's account without exposing internal "
            "external_session_id_hash values."
        ),
        response_model=AccountSessionListResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def list_account_sessions(
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> AccountSessionListResponse:
        items = await service.list_account_sessions(principal)
        sessions: list[AccountSessionResponse] = []
        for view in items:
            status_literal: Literal["ACTIVE", "REVOKED"] = (
                "REVOKED" if view.session.status == SessionStatus.REVOKED else "ACTIVE"
            )
            sessions.append(
                AccountSessionResponse(
                    id=view.session.id,
                    device_id=view.session.device_id,
                    device_label=view.session.device_label,
                    status=status_literal,
                    is_current=view.is_current,
                    last_seen_at=view.session.last_seen_at,
                    revoked_at=view.session.revoked_at,
                    created_at=view.session.created_at,
                )
            )
        return AccountSessionListResponse(sessions=sessions)

    @router.post(
        "/sessions/current/revoke",
        operation_id="revokeCurrentAccountSession",
        summary="Revoke the caller's current signed session (logout)",
        description=(
            "Marks the caller's currently authenticated signed session REVOKED and emits a "
            "transactional LOGOUT audit event."
        ),
        response_model=RevokeSessionResponse,
        responses={
            401: _problem_response("Unauthenticated or already revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def revoke_current_account_session(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> RevokeSessionResponse:
        result = await service.revoke_current_session(
            principal,
            request_id=resolve_request_id(request),
            correlation_id=_get_correlation_id(request),
        )
        return RevokeSessionResponse.from_status(
            session_id=result.session_id,
            status=result.status,
            revoked_at=result.revoked_at,
        )

    @router.post(
        "/sessions/revoke-all",
        operation_id="revokeAllAccountSessions",
        summary="Revoke all sessions for the authenticated account",
        description=(
            "Increments session_epoch, sets session_revoked_before_utc to the current server "
            "timestamp, marks all ACTIVE sessions REVOKED, and emits an audit event."
        ),
        response_model=RevokeAllSessionsResponse,
        responses={
            401: _problem_response("Unauthenticated or already revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def revoke_all_account_sessions(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> RevokeAllSessionsResponse:
        result = await service.revoke_all_sessions(
            principal,
            request_id=resolve_request_id(request),
            correlation_id=_get_correlation_id(request),
        )
        return RevokeAllSessionsResponse(
            session_epoch=result.session_epoch,
            revoked_count=result.revoked_count,
            revoked_before_utc=result.revoked_before_utc,
        )

    @router.post(
        "/sessions/{session_id}/revoke",
        operation_id="revokeAccountSession",
        summary="Revoke one owned account session by UUID",
        description=(
            "Marks the targeted owned session REVOKED and emits an audit event. Non-owned or "
            "missing session UUIDs return 404 NOT_FOUND for RLS concealment."
        ),
        response_model=RevokeSessionResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked caller session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            404: _problem_response("Session does not exist or is not owned by the caller."),
            422: _problem_response("Invalid session_id UUID path parameter."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def revoke_account_session(
        request: Request,
        session_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[AccountsService, Depends(_get_accounts_service)],
    ) -> RevokeSessionResponse:
        result = await service.revoke_session(
            principal,
            session_id=session_id,
            request_id=resolve_request_id(request),
            correlation_id=_get_correlation_id(request),
        )
        return RevokeSessionResponse.from_status(
            session_id=result.session_id,
            status=result.status,
            revoked_at=result.revoked_at,
        )

    return router
