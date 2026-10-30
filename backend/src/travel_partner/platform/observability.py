from __future__ import annotations

import contextlib
import io
import json
import logging
import re
import sys
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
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


class SafeJsonStreamHandler(logging.StreamHandler[Any]):
    """Stream handler that never dumps raw record messages, args, or tracebacks on stderr."""

    def handleError(self, record: logging.LogRecord) -> None:
        # Suppress default logging.Handler.handleError which prints raw record.msg/args to stderr.
        _ = record


class SafeRotatingJsonFileHandler(RotatingFileHandler):
    """Delay-opened rotating JSONL file handler resilient to disk-full or lock errors."""

    def __init__(
        self,
        file_path: Path,
        *,
        max_bytes: int,
        backup_count: int,
    ) -> None:
        self.file_path = file_path.expanduser().resolve()
        super().__init__(
            str(self.file_path),
            mode="a",
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
            delay=True,
        )

    def _open(self) -> io.TextIOWrapper:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        # Always write POSIX LF line endings so Loki/Grafana `| json` parses cleanly on Windows.
        return open(
            self.baseFilename,
            "a",
            encoding=self.encoding,
            errors=self.errors,
            newline="\n",
        )

    def _close_stream_safely(self) -> None:
        with contextlib.suppress(OSError):
            if self.stream is not None:
                self.stream.close()
        self.stream = None

    def handleError(self, record: logging.LogRecord) -> None:
        # Base RotatingFileHandler.emit catches I/O failures and calls handleError(); never invoke
        # logging.Handler.handleError because it dumps raw unredacted record.msg/args to stderr.
        _ = record
        self._close_stream_safely()

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except OSError:
            # Never crash API requests or worker jobs when disk is full or rotation contends.
            self._close_stream_safely()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            super().emit(record)
            if self.stream is not None:
                self.flush()
        except OSError:
            self._close_stream_safely()


def close_log_file_handlers(target_path: Path | None = None) -> None:
    """Flush, close, and detach JSONL file handlers managed by configure_logging."""
    logger = logging.getLogger("travel_partner")
    resolved_target = target_path.expanduser().resolve() if target_path is not None else None
    for handler in list(logger.handlers):
        if not getattr(handler, "_travel_partner_file_handler", False):
            continue
        if (
            resolved_target is not None
            and isinstance(handler, SafeRotatingJsonFileHandler)
            and handler.file_path != resolved_target
        ):
            continue
        with contextlib.suppress(OSError):
            handler.flush()
        with contextlib.suppress(OSError):
            handler.close()
        logger.removeHandler(handler)


def configure_logging(
    *,
    level: str,
    environment: str,
    service: str = "travel-partner-api",
    release: str = __version__,
    log_file_path: Path | None = None,
    log_file_max_bytes: int = 10_000_000,
    log_file_backup_count: int = 3,
) -> logging.Logger:
    """Attach allowlisted JSON stdout and optional rotating JSONL file handlers."""
    for third_party_name in _QUIET_THIRD_PARTY_LOGGERS:
        third_party_logger = logging.getLogger(third_party_name)
        if third_party_logger.level == logging.NOTSET or third_party_logger.level < logging.WARNING:
            third_party_logger.setLevel(logging.WARNING)

    logger = logging.getLogger("travel_partner")
    logger.setLevel(level)
    logger.propagate = False

    formatter = JsonLogFormatter(service=service, environment=environment, release=release)

    stdout_found = False
    for handler in list(logger.handlers):
        if getattr(handler, "_travel_partner_json_handler", False):
            handler.setFormatter(formatter)
            stdout_found = True

    if not stdout_found:
        stream_handler = SafeJsonStreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        stream_handler._travel_partner_json_handler = True  # type: ignore[attr-defined]
        logger.addHandler(stream_handler)

    # Synchronize optional rotating JSONL file sink cleanly without leaking handles.
    resolved_file = log_file_path.expanduser().resolve() if log_file_path is not None else None
    existing_file_handler: SafeRotatingJsonFileHandler | None = None
    for handler in list(logger.handlers):
        if not getattr(handler, "_travel_partner_file_handler", False):
            continue
        if (
            resolved_file is not None
            and isinstance(handler, SafeRotatingJsonFileHandler)
            and handler.file_path == resolved_file
            and handler.maxBytes == log_file_max_bytes
            and handler.backupCount == log_file_backup_count
        ):
            handler.setFormatter(formatter)
            existing_file_handler = handler
        else:
            with contextlib.suppress(OSError):
                handler.flush()
            with contextlib.suppress(OSError):
                handler.close()
            logger.removeHandler(handler)

    if resolved_file is not None and existing_file_handler is None:
        file_handler = SafeRotatingJsonFileHandler(
            resolved_file,
            max_bytes=log_file_max_bytes,
            backup_count=log_file_backup_count,
        )
        file_handler.setFormatter(formatter)
        file_handler._travel_partner_file_handler = True  # type: ignore[attr-defined]
        logger.addHandler(file_handler)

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
