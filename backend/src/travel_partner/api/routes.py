from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import ReadinessChecker


class LivenessResponse(BaseModel):
    status: Literal["alive"] = Field(description="Process liveness indicator.")


class ReadinessResponse(BaseModel):
    status: Literal["ready"] = Field(description="Runtime dependency readiness indicator.")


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
            "Reports whether required runtime dependencies are ready. Returns HTTP 503 with "
            "READINESS_UNWIRED until database and schema checks are wired."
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
