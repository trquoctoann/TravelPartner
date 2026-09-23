from __future__ import annotations

import logging
import re
import time
from typing import Any
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from travel_partner.api.errors import build_problem_response
from travel_partner.core.errors import ErrorCode
from travel_partner.platform.observability import (
    bind_request_context,
    log_event,
    reset_request_context,
)

_CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_STANDARD_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


def _get_header(scope: Scope, target_name: bytes) -> str | None:
    for name, value in scope.get("headers", ()):
        if isinstance(name, bytes) and isinstance(value, bytes) and name.lower() == target_name:
            try:
                return value.decode("latin-1").strip()
            except UnicodeDecodeError:
                return None
    return None


def _extract_valid_correlation_id(scope: Scope) -> str | None:
    raw = _get_header(scope, b"x-correlation-id")
    if raw is None or not _CORRELATION_ID_PATTERN.fullmatch(raw):
        return None
    return raw


def _normalize_host(raw_host: str | None) -> str | None:
    if not raw_host:
        return None
    candidate = raw_host.strip().lower()
    if not candidate:
        return None
    # Strip port for IPv6 bracketed literals ([::1]:8000) or standard host:port values.
    if candidate.startswith("["):
        end_bracket = candidate.find("]")
        if end_bracket == -1:
            return None
        return candidate[1:end_bracket]
    host, sep, _port = candidate.partition(":")
    return host if sep else candidate


def _normalize_method(raw_method: Any) -> str:
    if isinstance(raw_method, str):
        upper = raw_method.upper()
        if upper in _STANDARD_HTTP_METHODS:
            return upper
    return "OTHER"


def _resolve_route_template(scope: Scope) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path:
        return path
    return "unmatched"


class UnhandledExceptionMiddleware:
    """Convert unhandled route exceptions into RFC 9457 inside CORS middleware."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        response_started = False

        async def track_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self._app(scope, receive, track_send)
        except Exception as exc:
            state = scope.setdefault("state", {})
            request_id = state.get("request_id")
            if not isinstance(request_id, str) or not request_id:
                request_id = uuid4().hex
                state["request_id"] = request_id
            state["error_code"] = ErrorCode.INTERNAL_ERROR.value
            state["exception_type"] = type(exc).__name__
            if not response_started:
                response = build_problem_response(
                    code=ErrorCode.INTERNAL_ERROR,
                    detail="An unexpected error occurred.",
                    request_id=request_id,
                )
                await response(scope, receive, track_send)
            else:
                raise


class RequestContextMiddleware:
    """Pure ASGI middleware for server request IDs, host validation, and safe access logging."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        trusted_hosts: tuple[str, ...],
        logger: logging.Logger | None = None,
    ) -> None:
        self._app = app
        self._trusted_hosts = frozenset(host.lower() for host in trusted_hosts)
        self._logger = logger if logger is not None else logging.getLogger("travel_partner.http")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        # Always mint a server-owned request ID; never trust caller-supplied X-Request-ID.
        request_id = uuid4().hex
        correlation_id = _extract_valid_correlation_id(scope)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["correlation_id"] = correlation_id

        tokens = bind_request_context(request_id=request_id, correlation_id=correlation_id)
        started_at = time.perf_counter()
        status_code = 500
        response_started = False
        exception_type: str | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message["status"])
                raw_headers = list(message.get("headers", []))
                has_request_id = any(key.lower() == b"x-request-id" for key, _ in raw_headers)
                if not has_request_id:
                    raw_headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            host = _normalize_host(_get_header(scope, b"host"))
            if self._trusted_hosts and (host is None or host not in self._trusted_hosts):
                state["error_code"] = ErrorCode.INVALID_HOST.value
                response = build_problem_response(
                    code=ErrorCode.INVALID_HOST,
                    detail="Host header is not permitted.",
                    request_id=request_id,
                )
                await response(scope, receive, send_with_request_id)
                return

            await self._app(scope, receive, send_with_request_id)
        except Exception as exc:
            exception_type = type(exc).__name__
            state["error_code"] = ErrorCode.INTERNAL_ERROR.value
            if not response_started:
                response = build_problem_response(
                    code=ErrorCode.INTERNAL_ERROR,
                    detail="An unexpected error occurred.",
                    request_id=request_id,
                )
                await response(scope, receive, send_with_request_id)
            else:
                raise
        finally:
            duration_ms = round((time.perf_counter() - started_at) * 1000, 3)
            error_code = state.get("error_code")
            recorded_exc = state.get("exception_type")
            effective_exc_type = recorded_exc if isinstance(recorded_exc, str) else exception_type
            log_level = logging.ERROR if status_code >= 500 else logging.INFO
            log_event(
                self._logger,
                log_level,
                "http.request_completed",
                request_id=request_id,
                correlation_id=correlation_id,
                method=_normalize_method(scope.get("method")),
                route=_resolve_route_template(scope),
                status_code=status_code,
                duration_ms=duration_ms,
                error_code=error_code if isinstance(error_code, str) else None,
                exception_type=effective_exc_type,
            )
            reset_request_context(tokens)
