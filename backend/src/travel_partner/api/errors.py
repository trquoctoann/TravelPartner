from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from travel_partner.core.errors import AppError, ErrorCode, validate_problem_extensions
from travel_partner.platform.observability import get_request_id

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_TYPE_PREFIX = "urn:travel-partner:problem:"
PROBLEM_INSTANCE_PREFIX = "urn:travel-partner:request:"

# Allowlist protocol headers preserved from HTTP exceptions without allowing media-type or
# request-ID spoofing.
_PRESERVED_PROTOCOL_HEADERS: frozenset[str] = frozenset(
    {"allow", "www-authenticate", "retry-after", "cache-control", "vary"}
)

_STATUS_BY_CODE: dict[ErrorCode, int] = {
    ErrorCode.INVALID_HOST: 400,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.SESSION_REVOKED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.REPREVIEW_REQUIRED: 409,
    ErrorCode.IDEMPOTENCY_MISMATCH: 409,
    ErrorCode.IDEMPOTENCY_IN_PROGRESS: 409,
    ErrorCode.SYNC_OPERATION_EXPIRED: 409,
    ErrorCode.QUOTA_EXCEEDED: 409,
    ErrorCode.SYNC_CURSOR_EXPIRED: 410,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.SYNC_PROTOCOL_UNSUPPORTED: 426,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.DEPENDENCY_UNAVAILABLE: 503,
    ErrorCode.PROVIDER_UNAVAILABLE: 503,
    ErrorCode.READINESS_UNWIRED: 503,
    ErrorCode.AUTH_NOT_CONFIGURED: 503,
}

_TITLE_BY_CODE: dict[ErrorCode, str] = {
    ErrorCode.INVALID_HOST: "Invalid Host",
    ErrorCode.UNAUTHENTICATED: "Authentication Required",
    ErrorCode.SESSION_REVOKED: "Session Revoked",
    ErrorCode.FORBIDDEN: "Forbidden",
    ErrorCode.NOT_FOUND: "Resource Not Found",
    ErrorCode.METHOD_NOT_ALLOWED: "Method Not Allowed",
    ErrorCode.VERSION_CONFLICT: "Version Conflict",
    ErrorCode.REPREVIEW_REQUIRED: "Preview Refresh Required",
    ErrorCode.IDEMPOTENCY_MISMATCH: "Idempotency Conflict",
    ErrorCode.IDEMPOTENCY_IN_PROGRESS: "Operation In Progress",
    ErrorCode.SYNC_OPERATION_EXPIRED: "Sync Operation Expired",
    ErrorCode.QUOTA_EXCEEDED: "Quota Exceeded",
    ErrorCode.SYNC_CURSOR_EXPIRED: "Sync Cursor Expired",
    ErrorCode.PAYLOAD_TOO_LARGE: "Payload Too Large",
    ErrorCode.VALIDATION_ERROR: "Validation Failed",
    ErrorCode.SYNC_PROTOCOL_UNSUPPORTED: "Sync Protocol Unsupported",
    ErrorCode.RATE_LIMITED: "Too Many Requests",
    ErrorCode.INTERNAL_ERROR: "Internal Server Error",
    ErrorCode.DEPENDENCY_UNAVAILABLE: "Service Unavailable",
    ErrorCode.PROVIDER_UNAVAILABLE: "Upstream Provider Unavailable",
    ErrorCode.READINESS_UNWIRED: "Readiness Checks Not Wired",
    ErrorCode.AUTH_NOT_CONFIGURED: "Authentication Not Configured",
}

_SAFE_DETAIL_BY_STATUS: dict[int, tuple[ErrorCode, str]] = {
    400: (ErrorCode.VALIDATION_ERROR, "The request could not be processed."),
    401: (ErrorCode.UNAUTHENTICATED, "Valid authentication credentials are required."),
    403: (ErrorCode.FORBIDDEN, "You do not have permission to perform this action."),
    404: (ErrorCode.NOT_FOUND, "The requested resource was not found."),
    405: (ErrorCode.METHOD_NOT_ALLOWED, "This HTTP method is not allowed for this endpoint."),
    409: (ErrorCode.VERSION_CONFLICT, "The request conflicts with the current resource state."),
    413: (ErrorCode.PAYLOAD_TOO_LARGE, "The request payload exceeds the allowed size limit."),
    422: (ErrorCode.VALIDATION_ERROR, "Request validation failed."),
    429: (ErrorCode.RATE_LIMITED, "Rate limit exceeded; retry after the indicated delay."),
    503: (ErrorCode.DEPENDENCY_UNAVAILABLE, "A required service dependency is unavailable."),
}

# Static messages prevent raw rejected inputs, tokens, or secrets from echoing in responses.
_SAFE_VALIDATION_MESSAGES: dict[str, str] = {
    "missing": "Field is required.",
    "json_invalid": "Request body must be valid JSON.",
    "extra_forbidden": "Unexpected field is not permitted.",
    "string_type": "Value must be a string.",
    "string_too_short": "Value is shorter than the minimum allowed length.",
    "string_too_long": "Value exceeds the maximum allowed length.",
    "string_pattern_mismatch": "Value does not match the required format.",
    "int_type": "Value must be an integer.",
    "int_parsing": "Value must be a valid integer.",
    "int_from_float": "Value must be a whole integer.",
    "float_type": "Value must be a number.",
    "float_parsing": "Value must be a valid number.",
    "bool_type": "Value must be a boolean.",
    "bool_parsing": "Value must be a valid boolean.",
    "list_type": "Value must be a list.",
    "dict_type": "Value must be an object.",
    "enum": "Value is not an allowed option.",
    "literal_error": "Value is not an allowed option.",
    "greater_than": "Value is below the allowed minimum.",
    "greater_than_equal": "Value is below the allowed minimum.",
    "less_than": "Value exceeds the allowed maximum.",
    "less_than_equal": "Value exceeds the allowed maximum.",
    "uuid_parsing": "Value must be a valid UUID.",
    "date_parsing": "Value must be a valid date.",
    "datetime_parsing": "Value must be a valid timestamp.",
    "url_parsing": "Value must be a valid URL.",
    "value_error": "Value is invalid.",
}


class ValidationIssue(BaseModel):
    field: str = Field(description="Dot-delimited location of the invalid field.")
    code: str = Field(description="Stable validation error classification code.")
    message: str = Field(description="Sanitized validation message without rejected input values.")


class ProblemDetails(BaseModel):
    """RFC 9457 Problem Details envelope with TravelPartner extensions."""

    type: str = Field(description="Stable URI identifying the problem type.")
    title: str = Field(description="Short human-readable summary of the problem type.")
    status: int = Field(description="HTTP status code for this occurrence.")
    detail: str = Field(description="Safe, redacted explanation specific to this occurrence.")
    instance: str = Field(description="Opaque occurrence reference bound to the request ID.")
    code: str = Field(description="Stable machine-readable TravelPartner error code.")
    request_id: str = Field(description="Server-generated request identifier.")
    errors: list[ValidationIssue] | None = Field(
        default=None,
        description="Sanitized validation issues when status is 422.",
    )
    session_revoked: bool | None = Field(
        default=None,
        description="True when the caller's signed session has been revoked.",
    )
    server_version: int | None = Field(
        default=None,
        description="Authoritative server entity version when status is 409 VERSION_CONFLICT.",
    )
    server_snapshot: dict[str, Any] | None = Field(
        default=None,
        description="Authoritative non-sensitive server snapshot on 409 VERSION_CONFLICT.",
    )
    max_offline_days: int | None = Field(
        default=None,
        description="Maximum offline command age in days when 409 SYNC_OPERATION_EXPIRED.",
    )
    min_retained_cursor: str | None = Field(
        default=None,
        description="Oldest retained sync cursor when 410 SYNC_CURSOR_EXPIRED.",
    )
    resync_required: bool | None = Field(
        default=None,
        description="True when the client must run a full snapshot resync.",
    )
    entitlement_events: list[dict[str, Any]] | None = Field(
        default=None,
        description="Non-sensitive scope entitlement control events attached to 410 responses.",
    )
    next_control_cursor: str | None = Field(
        default=None,
        description="Next entitlement control cursor attached to 410 responses.",
    )
    supported_versions: list[int] | None = Field(
        default=None,
        description="Supported sync protocol versions when 426 SYNC_PROTOCOL_UNSUPPORTED.",
    )
    rule_set_version: str | None = Field(
        default=None,
        description="Authoritative domain rule-set version for structural preview/apply.",
    )
    current_plan_revision: int | None = Field(
        default=None,
        description="Current authoritative TripPlan revision on structural drift.",
    )
    current_route_revision: int | None = Field(
        default=None,
        description="Current authoritative CandidateRoute revision on structural drift.",
    )
    conflict_entity_type: str | None = Field(
        default=None,
        description="Entity type that triggered a 409 VERSION_CONFLICT or REPREVIEW_REQUIRED.",
    )
    conflict_entity_id: str | None = Field(
        default=None,
        description="Entity UUID that triggered a 409 conflict.",
    )
    server_bundle: dict[str, Any] | None = Field(
        default=None,
        description="Authoritative multi-entity server bundle returned on multi-entity 409.",
    )
    impact_preview: dict[str, Any] | None = Field(
        default=None,
        description="Fresh server structural impact preview returned on 409 REPREVIEW_REQUIRED.",
    )
    blocking_reasons: list[str] | None = Field(
        default=None,
        description="Machine-readable domain invariant or completeness blocking reason codes.",
    )
    required_decisions: list[str] | None = Field(
        default=None,
        description="Entity or HardBooking identifiers requiring explicit Owner disposition.",
    )
    duplicate_candidates: list[dict[str, Any]] | None = Field(
        default=None,
        description="Potential nearby duplicate places returned on soft-duplicate check.",
    )
    provider_status: str | None = Field(
        default=None,
        description="Degraded upstream provider state for graceful fallback messaging.",
    )
    retry_after_seconds: int | None = Field(
        default=None,
        description="Suggested retry delay in seconds for transient contention or throttling.",
    )


def problem_type_uri(code: ErrorCode | str) -> str:
    slug = str(code).lower().replace("_", "-")
    return f"{PROBLEM_TYPE_PREFIX}{slug}"


def resolve_request_id(request: Request) -> str:
    state_id = getattr(request.state, "request_id", None)
    if isinstance(state_id, str) and state_id:
        return state_id
    ctx_id = get_request_id()
    if ctx_id:
        return ctx_id
    generated = uuid4().hex
    request.state.request_id = generated
    return generated


def build_problem_details(
    *,
    code: ErrorCode,
    detail: str,
    request_id: str,
    status_code: int | None = None,
    title: str | None = None,
    errors: list[ValidationIssue] | None = None,
    extensions: Mapping[str, Any] | None = None,
) -> ProblemDetails:
    resolved_status = status_code if status_code is not None else _STATUS_BY_CODE[code]
    resolved_title = title if title is not None else _TITLE_BY_CODE[code]
    validated_extensions = validate_problem_extensions(extensions) or {}
    return ProblemDetails(
        type=problem_type_uri(code),
        title=resolved_title,
        status=resolved_status,
        detail=detail,
        instance=f"{PROBLEM_INSTANCE_PREFIX}{request_id}",
        code=code.value,
        request_id=request_id,
        errors=errors,
        **validated_extensions,
    )


def _filter_protocol_headers(raw_headers: Mapping[str, str] | None) -> dict[str, str]:
    if not raw_headers:
        return {}
    return {
        name: value
        for name, value in raw_headers.items()
        if name.lower() in _PRESERVED_PROTOCOL_HEADERS
    }


def build_problem_response(
    *,
    code: ErrorCode,
    detail: str,
    request_id: str,
    status_code: int | None = None,
    title: str | None = None,
    errors: list[ValidationIssue] | None = None,
    extensions: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    problem = build_problem_details(
        code=code,
        detail=detail,
        request_id=request_id,
        status_code=status_code,
        title=title,
        errors=errors,
        extensions=extensions,
    )
    response_headers = _filter_protocol_headers(headers)
    response_headers["X-Request-ID"] = request_id
    return JSONResponse(
        status_code=problem.status,
        content=problem.model_dump(mode="json", exclude_none=True),
        media_type=PROBLEM_MEDIA_TYPE,
        headers=response_headers,
    )


def sanitize_validation_errors(raw_errors: Sequence[Any]) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for raw in raw_errors:
        if not isinstance(raw, dict):
            issues.append(
                ValidationIssue(
                    field="request",
                    code="invalid_value",
                    message="Invalid value.",
                )
            )
            continue
        loc = raw.get("loc", ())
        if isinstance(loc, (list, tuple)) and loc:
            field_path = ".".join(str(part) for part in loc)
        else:
            field_path = "request"
        error_type = str(raw.get("type", "invalid_value"))
        safe_message = _SAFE_VALIDATION_MESSAGES.get(error_type, "Invalid value.")
        issues.append(ValidationIssue(field=field_path, code=error_type, message=safe_message))
    return issues


def _record_error_code(request: Request, code: ErrorCode) -> None:
    request.state.error_code = code.value


def register_exception_handlers(app: FastAPI) -> None:
    """Attach RFC 9457 exception handlers to the FastAPI application."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        request_id = resolve_request_id(request)
        _record_error_code(request, exc.code)
        issues = (
            [
                ValidationIssue(
                    field=str(issue.get("field", "request")),
                    code=str(issue.get("code", "invalid_value")),
                    message=str(issue.get("message", "Invalid value.")),
                )
                for issue in exc.validation_issues
            ]
            if exc.validation_issues
            else None
        )
        return build_problem_response(
            code=exc.code,
            detail=exc.detail,
            request_id=request_id,
            status_code=exc.status_code,
            title=exc.title,
            errors=issues,
            extensions=exc.extensions,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        request_id = resolve_request_id(request)
        _record_error_code(request, ErrorCode.VALIDATION_ERROR)
        return build_problem_response(
            code=ErrorCode.VALIDATION_ERROR,
            detail="Request validation failed.",
            request_id=request_id,
            errors=sanitize_validation_errors(exc.errors()),
        )

    @app.exception_handler(ResponseValidationError)
    async def handle_response_validation_error(
        request: Request,
        exc: ResponseValidationError,
    ) -> JSONResponse:
        _ = exc
        request_id = resolve_request_id(request)
        _record_error_code(request, ErrorCode.INTERNAL_ERROR)
        return build_problem_response(
            code=ErrorCode.INTERNAL_ERROR,
            detail="An unexpected error occurred.",
            request_id=request_id,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        request_id = resolve_request_id(request)
        mapped = _SAFE_DETAIL_BY_STATUS.get(exc.status_code)
        if mapped is not None:
            code, detail = mapped
            status_code = exc.status_code
        elif exc.status_code >= 500:
            code = ErrorCode.INTERNAL_ERROR
            detail = "An unexpected error occurred."
            status_code = exc.status_code
        else:
            code = ErrorCode.VALIDATION_ERROR
            detail = "The request could not be processed."
            status_code = exc.status_code
        _record_error_code(request, code)
        return build_problem_response(
            code=code,
            detail=detail,
            request_id=request_id,
            status_code=status_code,
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        _ = exc
        request_id = resolve_request_id(request)
        _record_error_code(request, ErrorCode.INTERNAL_ERROR)
        return build_problem_response(
            code=ErrorCode.INTERNAL_ERROR,
            detail="An unexpected error occurred.",
            request_id=request_id,
        )
