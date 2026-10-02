from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import ReadinessChecker


class LivenessResponse(BaseModel):
    status: Literal["alive"] = Field(description="Process liveness indicator.")


class ReadinessResponse(BaseModel):
    status: Literal["ready"] = Field(description="Runtime dependency readiness indicator.")


class CurrentPrincipalResponse(BaseModel):
    """Minimal verified identity claims exposed by the foundation auth boundary."""

    issuer: str = Field(description="Trusted token issuer.")
    subject: str = Field(description="Verified external subject identifier.")
    scopes: list[str] = Field(description="Sorted list of verified token scopes.")


def create_health_router(*, ready_timeout_seconds: float) -> APIRouter:
    """Create health endpoints with bounded readiness timeout and safe error handling."""
    router = APIRouter(tags=["Health"])

    @router.get(
        "/health/live",
        operation_id="getLiveness",
        summary="Check API process liveness",
        description="Reports whether the API process is alive without checking external services.",
        response_model=LivenessResponse,
    )
    async def get_liveness() -> LivenessResponse:
        return LivenessResponse(status="alive")

    @router.get(
        "/health/ready",
        operation_id="getReadiness",
        summary="Check API dependency readiness",
        description=(
            "Reports whether database connectivity and build-manifest schema revision checks "
            "pass within the bounded timeout. Returns HTTP 503 with READINESS_UNWIRED when "
            "database checks are disabled."
        ),
        response_model=ReadinessResponse,
        responses={
            503: {
                "description": "Readiness checks are unwired or a required dependency failed.",
                "model": ProblemDetails,
                "content": {PROBLEM_MEDIA_TYPE: {}},
            }
        },
    )
    async def get_readiness(request: Request) -> ReadinessResponse:
        checker: ReadinessChecker | None = getattr(request.app.state, "readiness_checker", None)
        if checker is None:
            raise AppError(
                code=ErrorCode.DEPENDENCY_UNAVAILABLE,
                detail="Application readiness checker is not initialized.",
            )

        try:
            status = await asyncio.wait_for(checker.check(), timeout=ready_timeout_seconds)
        except TimeoutError as exc:
            raise AppError(
                code=ErrorCode.DEPENDENCY_UNAVAILABLE,
                detail="Readiness check timed out.",
            ) from exc
        except Exception as exc:
            raise AppError(
                code=ErrorCode.DEPENDENCY_UNAVAILABLE,
                detail="Readiness check failed.",
            ) from exc

        if not status.ready:
            error_code = (
                ErrorCode.READINESS_UNWIRED
                if status.code == ErrorCode.READINESS_UNWIRED.value
                else ErrorCode.DEPENDENCY_UNAVAILABLE
            )
            raise AppError(code=error_code, detail=status.detail)

        return ReadinessResponse(status="ready")

    return router


def create_identity_router() -> APIRouter:
    """Create foundation identity verification endpoint protected by Bearer JWT verification."""
    router = APIRouter(prefix="/api/v1", tags=["Identity"])

    @router.get(
        "/me",
        operation_id="getCurrentPrincipal",
        summary="Return verified caller identity claims",
        description=(
            "Verifies the caller Bearer JWT against the trusted JWKS configuration and returns "
            "minimal identity claims without exposing account lifecycle or membership policies."
        ),
        response_model=CurrentPrincipalResponse,
        responses={
            401: {
                "description": "Missing, malformed, expired, or invalid Bearer token.",
                "model": ProblemDetails,
                "content": {PROBLEM_MEDIA_TYPE: {}},
            },
            503: {
                "description": (
                    "Authentication is not configured or the identity provider is unavailable."
                ),
                "model": ProblemDetails,
                "content": {PROBLEM_MEDIA_TYPE: {}},
            },
        },
    )
    async def get_me(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> CurrentPrincipalResponse:
        return CurrentPrincipalResponse(
            issuer=principal.issuer,
            subject=principal.subject,
            scopes=sorted(principal.scopes),
        )

    return router
