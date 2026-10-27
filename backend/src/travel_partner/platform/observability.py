from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from travel_partner import __version__

_request_id_var: ContextVar[str | None] = ContextVar("travel_partner_request_id", default=None)
_correlation_id_var: ContextVar[str | None] = ContextVar(
    "travel_partner_correlation_id", default=None
)

ALLOWED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "event",
        "request_id",
        "correlation_id",
        "trace_id",
        "operation_id",
        "operation",
        "job_id",
        "job_type",
        "stage",
        "worker_id",
        "batch_count",
        "route",
        "method",
        "status_code",
        "duration_ms",
        "error_code",
        "exception_type",
        "provider",
        "attempt",
        "outcome",
        "config_summary",
    }
)

_SENSITIVE_LOG_VALUE_RE = re.compile(
    r"(?i)(?:bearer\s+\S+|"
    r"authorization\s*[:=]\s*\S+|"
    r"(?:set-)?cookie\s*[:=]\s*\S+|"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*|"
    r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@|"
    r"[?&](?:x-amz-signature|x-amz-credential|x-amz-security-token|token|sig|signature|apikey|"
    r"api_key|password|secret|access_token|refresh_token)=)"
)
_SENSITIVE_SUMMARY_KEY_TOKENS: tuple[str, ...] = (
    "secret",
    "password",
    "token",
    "cookie",
    "authorization",
    "credential",
    "dsn",
    "signed_url",
)
_QUIET_THIRD_PARTY_LOGGERS: tuple[str, ...] = (
    "boto3",
    "botocore",
    "urllib3",
    "httpx",
    "httpcore",
    "sqlalchemy.engine",
    "sqlalchemy.pool",
)
_MAX_LOG_STRING_LENGTH = 256


def sanitize_log_text(value: str, *, fallback: str = "redacted") -> str:
    """Strip control characters and replace strings containing credential or token patterns."""
    cleaned = " ".join(value.split())
    if not cleaned or _SENSITIVE_LOG_VALUE_RE.search(cleaned) is not None:
        return fallback
    if len(cleaned) > _MAX_LOG_STRING_LENGTH:
        return cleaned[: _MAX_LOG_STRING_LENGTH - 3] + "..."
    return cleaned


def _sanitize_structured_value(key: str, value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_log_text(value, fallback="redacted")
    if key == "config_summary" and isinstance(value, dict):
        safe_summary: dict[str, Any] = {}
        for sub_key, sub_val in value.items():
            sub_key_str = str(sub_key)
            lower_key = sub_key_str.lower()
            if (
                not lower_key.endswith("_configured")
                and any(token in lower_key for token in _SENSITIVE_SUMMARY_KEY_TOKENS)
                and not isinstance(sub_val, bool)
            ):
                safe_summary[sub_key_str] = "***REDACTED***"
            elif isinstance(sub_val, str):
                safe_summary[sub_key_str] = sanitize_log_text(sub_val, fallback="***REDACTED***")
            elif isinstance(sub_val, (bool, int, float)) or sub_val is None:
                safe_summary[sub_key_str] = sub_val
            elif isinstance(sub_val, list) and all(isinstance(item, str) for item in sub_val):
                safe_summary[sub_key_str] = [
                    sanitize_log_text(item, fallback="redacted") for item in sub_val
                ]
        return safe_summary
    if isinstance(value, (bool, int, float)):
        return value
    return sanitize_log_text(str(value), fallback="redacted")


@dataclass(frozen=True, slots=True)
class RequestContextTokens:
    request_id: Token[str | None]
    correlation_id: Token[str | None]


def bind_request_context(
    *,
    request_id: str,
    correlation_id: str | None = None,
) -> RequestContextTokens:
    """Bind per-request correlation identifiers into task-local contextvars."""
    return RequestContextTokens(
        request_id=_request_id_var.set(request_id),
        correlation_id=_correlation_id_var.set(correlation_id),
    )


def reset_request_context(tokens: RequestContextTokens) -> None:
    """Reset contextvars after request completion so concurrent tasks never leak state."""
    _request_id_var.reset(tokens.request_id)
    _correlation_id_var.reset(tokens.correlation_id)


def get_request_id() -> str | None:
    return _request_id_var.get()


def get_correlation_id() -> str | None:
    return _correlation_id_var.get()


class JsonLogFormatter(logging.Formatter):
    """Formats structured log records as single-line UTC JSON using allowlisted fields only."""

    def __init__(
        self,
        *,
        service: str,
        environment: str,
        release: str = __version__,
    ) -> None:
        super().__init__()
        self._service = service
        self._environment = environment
        self._release = release

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "service": self._service,
            "environment": self._environment,
            "release": self._release,
        }

        structured = getattr(record, "structured_fields", None)
        if isinstance(structured, dict):
            for key, value in structured.items():
                if key in ALLOWED_LOG_FIELDS and value is not None:
                    payload[key] = _sanitize_structured_value(key, value)

        if "event" not in payload:
            payload["event"] = sanitize_log_text(
                record.getMessage(),
                fallback="log.redacted",
            )

        req_id = _request_id_var.get()
        if req_id is not None and "request_id" not in payload:
            payload["request_id"] = req_id

        corr_id = _correlation_id_var.get()
        if corr_id is not None and "correlation_id" not in payload:
            payload["correlation_id"] = corr_id

        # Record only exception class name; never dump raw exception messages, stacks, or locals.
        if record.exc_info and record.exc_info[0] is not None and "exception_type" not in payload:
            payload["exception_type"] = record.exc_info[0].__name__

        return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def configure_logging(
    *,
    level: str,
    environment: str,
    service: str = "travel-partner-api",
    release: str = __version__,
) -> logging.Logger:
    """Attach a single allowlisted JSON handler and suppress noisy SDK/SQL debug loggers."""
    for third_party_name in _QUIET_THIRD_PARTY_LOGGERS:
        third_party_logger = logging.getLogger(third_party_name)
        if third_party_logger.level == logging.NOTSET or third_party_logger.level < logging.WARNING:
            third_party_logger.setLevel(logging.WARNING)

    logger = logging.getLogger("travel_partner")
    logger.setLevel(level)
    logger.propagate = False

    formatter = JsonLogFormatter(service=service, environment=environment, release=release)
    for handler in list(logger.handlers):
        if getattr(handler, "_travel_partner_json_handler", False):
            handler.setFormatter(formatter)
            return logger

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    stream_handler._travel_partner_json_handler = True  # type: ignore[attr-defined]
    logger.addHandler(stream_handler)
    return logger


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    **fields: Any,
) -> None:
    """Emit a structured JSON log event restricted to ALLOWED_LOG_FIELDS."""
    filtered: dict[str, Any] = {"event": event}
    for key, value in fields.items():
        if key in ALLOWED_LOG_FIELDS and value is not None:
            filtered[key] = value
    logger.log(level, event, extra={"structured_fields": filtered})
