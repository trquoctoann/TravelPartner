from __future__ import annotations

import json
import logging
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
        "operation_id",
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
                    payload[key] = value

        if "event" not in payload:
            payload["event"] = record.getMessage()

        req_id = _request_id_var.get()
        if req_id is not None and "request_id" not in payload:
            payload["request_id"] = req_id

        corr_id = _correlation_id_var.get()
        if corr_id is not None and "correlation_id" not in payload:
            payload["correlation_id"] = corr_id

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
    """Attach a single allowlisted JSON handler to the package logger."""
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
