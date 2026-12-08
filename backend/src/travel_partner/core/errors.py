from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """Stable machine-readable error codes shared across layers."""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    SESSION_REVOKED = "SESSION_REVOKED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    REPREVIEW_REQUIRED = "REPREVIEW_REQUIRED"
    IDEMPOTENCY_MISMATCH = "IDEMPOTENCY_MISMATCH"
    IDEMPOTENCY_IN_PROGRESS = "IDEMPOTENCY_IN_PROGRESS"
    SYNC_OPERATION_EXPIRED = "SYNC_OPERATION_EXPIRED"
    SYNC_CURSOR_EXPIRED = "SYNC_CURSOR_EXPIRED"
    SYNC_PROTOCOL_UNSUPPORTED = "SYNC_PROTOCOL_UNSUPPORTED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    RATE_LIMITED = "RATE_LIMITED"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    READINESS_UNWIRED = "READINESS_UNWIRED"
    AUTH_NOT_CONFIGURED = "AUTH_NOT_CONFIGURED"
    INVALID_HOST = "INVALID_HOST"
    INTERNAL_ERROR = "INTERNAL_ERROR"


# Strict allowlist of non-sensitive RFC 9457 extension members emitted by the API layer.
ALLOWED_PROBLEM_EXTENSION_KEYS: frozenset[str] = frozenset(
    {
        "session_revoked",
        "server_version",
        "server_snapshot",
        "max_offline_days",
        "min_retained_cursor",
        "resync_required",
        "entitlement_events",
        "next_control_cursor",
        "supported_versions",
        "rule_set_version",
        "current_plan_revision",
        "current_route_revision",
        "conflict_entity_type",
        "conflict_entity_id",
        "server_bundle",
        "impact_preview",
        "blocking_reasons",
        "required_decisions",
        "duplicate_candidates",
        "provider_status",
        "retry_after_seconds",
    }
)


def validate_problem_extensions(
    extensions: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Validate and copy allowlisted RFC 9457 extension members, failing closed on unknown keys."""
    if not extensions:
        return None
    unknown = sorted(key for key in extensions if key not in ALLOWED_PROBLEM_EXTENSION_KEYS)
    if unknown:
        raise ValueError(f"Unsupported RFC 9457 problem extension key(s): {', '.join(unknown)}.")
    return {key: value for key, value in extensions.items() if value is not None} or None


class AppError(Exception):
    """Base application error carrying a safe client-facing message and stable code."""

    def __init__(
        self,
        *,
        code: ErrorCode,
        detail: str,
        title: str | None = None,
        status_code: int | None = None,
        headers: Mapping[str, str] | None = None,
        extensions: Mapping[str, Any] | None = None,
        validation_issues: Sequence[Mapping[str, str]] | None = None,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.title = title
        self.status_code = status_code
        self.headers = dict(headers) if headers is not None else None
        self.extensions = validate_problem_extensions(extensions)
        self.validation_issues = (
            tuple(dict(issue) for issue in validation_issues)
            if validation_issues is not None
            else None
        )
