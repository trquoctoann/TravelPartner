from __future__ import annotations

import asyncio
import io
import json
import logging
from typing import Any

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.platform.observability import (
    JsonLogFormatter,
    get_correlation_id,
    get_request_id,
)


class _StrictProbePayload(BaseModel):
    """Test-only DTO used exclusively to exercise 422 validation redaction."""

    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=1)
    secret_code: str = Field(min_length=4)

    @field_validator("secret_code")
    @classmethod
    def _reject_marker(cls, value: str) -> str:
        # Simulate an unsafe validator message embedding raw input to verify redaction.
        if "FORBIDDEN" in value:
            raise ValueError(f"Rejected raw secret value: {value}")
        return value


def _attach_test_probe_routes(app: FastAPI) -> None:
    @app.post("/_test/validate")
    async def validate_probe(payload: _StrictProbePayload) -> dict[str, int]:
        return {"count": payload.count}

    @app.get("/_test/app-error")
    async def app_error_probe() -> dict[str, str]:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Resource version has changed.",
        )

    @app.get("/_test/crash")
    async def crash_probe() -> dict[str, str]:
        raise RuntimeError("SELECT * FROM credentials WHERE token='raw-sql-secret-token'")

    @app.get("/_test/auth-challenge")
    async def auth_challenge_probe() -> dict[str, str]:
        raise StarletteHTTPException(
            status_code=401,
            detail="Unauthorized",
            headers={"WWW-Authenticate": 'Bearer realm="travel-partner"'},
        )

    @app.get("/_test/retry-later")
    async def retry_later_probe() -> dict[str, str]:
        raise StarletteHTTPException(
            status_code=503,
            detail="Temporarily unavailable",
            headers={
                "Retry-After": "30",
                "X-Request-ID": "spoofed-header-id",
                "Content-Type": "text/plain",
            },
        )

    @app.get("/_test/context/{slot}")
    async def context_probe(slot: str) -> dict[str, str | None]:
        await asyncio.sleep(0.01)
        return {
            "slot": slot,
            "request_id": get_request_id(),
            "correlation_id": get_correlation_id(),
        }


def _capture_http_logs() -> tuple[io.StringIO, logging.Handler]:
    stream = io.StringIO()
    logger = logging.getLogger("travel_partner")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))
    logger.addHandler(handler)
    return stream, handler


async def test_404_returns_rfc9457_with_opaque_instance_and_safe_access_log() -> None:
    app = create_app(load_app_settings(env_file=None))
    stream, handler = _capture_http_logs()
    sensitive_query = "signed-url-sig-secret-999"
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            response = await client.get(
                f"/unknown/passport-9988?token={sensitive_query}",
                headers={"Authorization": "Bearer jwt-header-secret-777"},
            )
    finally:
        logging.getLogger("travel_partner").removeHandler(handler)

    assert response.status_code == 404
    assert response.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    request_id = response.headers["x-request-id"]
    assert request_id

    body = response.json()
    assert body == {
        "type": "urn:travel-partner:problem:not-found",
        "title": "Resource Not Found",
        "status": 404,
        "detail": "The requested resource was not found.",
        "instance": f"urn:travel-partner:request:{request_id}",
        "code": "NOT_FOUND",
        "request_id": request_id,
    }
    assert sensitive_query not in response.text
    assert "passport-9988" not in response.text

    log_output = stream.getvalue()
    assert sensitive_query not in log_output
    assert "passport-9988" not in log_output
    assert "jwt-header-secret-777" not in log_output
    http_events = [
        json.loads(line)
        for line in log_output.splitlines()
        if line.strip() and json.loads(line).get("event") == "http.request_completed"
    ]
    assert len(http_events) == 1
    assert http_events[0]["route"] == "unmatched"
    assert http_events[0]["status_code"] == 404
    assert http_events[0]["request_id"] == request_id
    assert http_events[0]["error_code"] == "NOT_FOUND"


async def test_request_id_is_server_generated_and_correlation_id_is_validated() -> None:
    app = create_app(load_app_settings(env_file=None))
    _attach_test_probe_routes(app)
    stream, handler = _capture_http_logs()
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            r_valid = await client.get(
                "/_test/context/a",
                headers={
                    "X-Request-ID": "spoofed-client-request-id",
                    "X-Correlation-ID": "mobile-corr_01.ok",
                },
            )
            r_invalid = await client.get(
                "/_test/context/b",
                headers={
                    "X-Correlation-ID": "bad correlation with spaces & <script>",
                },
            )
    finally:
        logging.getLogger("travel_partner").removeHandler(handler)

    assert r_valid.status_code == 200
    valid_req_id = r_valid.headers["x-request-id"]
    assert valid_req_id != "spoofed-client-request-id"
    assert r_valid.json() == {
        "slot": "a",
        "request_id": valid_req_id,
        "correlation_id": "mobile-corr_01.ok",
    }

    assert r_invalid.status_code == 200
    assert r_invalid.json()["correlation_id"] is None
    assert "spoofed-client-request-id" not in stream.getvalue()
    assert "<script>" not in stream.getvalue()
    assert get_request_id() is None
    assert get_correlation_id() is None


async def test_concurrent_requests_isolate_request_and_correlation_context() -> None:
    app = create_app(load_app_settings(env_file=None))
    _attach_test_probe_routes(app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        responses = await asyncio.gather(
            client.get("/_test/context/one", headers={"X-Correlation-ID": "corr-one"}),
            client.get("/_test/context/two", headers={"X-Correlation-ID": "corr-two"}),
            client.get("/_test/context/three", headers={"X-Correlation-ID": "corr-three"}),
        )

    seen_request_ids: set[str] = set()
    for expected_slot, expected_corr, response in zip(
        ("one", "two", "three"),
        ("corr-one", "corr-two", "corr-three"),
        responses,
        strict=True,
    ):
        assert response.status_code == 200
        header_req_id = response.headers["x-request-id"]
        seen_request_ids.add(header_req_id)
        assert response.json() == {
            "slot": expected_slot,
            "request_id": header_req_id,
            "correlation_id": expected_corr,
        }
    assert len(seen_request_ids) == 3
    assert get_request_id() is None
    assert get_correlation_id() is None


async def test_validation_errors_redact_rejected_inputs_and_secrets() -> None:
    app = create_app(load_app_settings(env_file=None))
    _attach_test_probe_routes(app)
    stream, handler = _capture_http_logs()
    secret_booking = "FORBIDDEN-BOOKING-PNR-99812"
    secret_extra = "PASSPORT-SECRET-XYZ-777"
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            r_fields = await client.post(
                "/_test/validate",
                json={
                    "count": "not-an-int",
                    "secret_code": secret_booking,
                    "unexpected": secret_extra,
                },
            )
            r_bad_json = await client.post(
                "/_test/validate",
                content=f'{{"token": "{secret_extra}"',
                headers={"Content-Type": "application/json"},
            )
    finally:
        logging.getLogger("travel_partner").removeHandler(handler)

    for response in (r_fields, r_bad_json):
        assert response.status_code == 422
        assert response.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert secret_booking not in response.text
        assert secret_extra not in response.text
        assert "not-an-int" not in response.text

    body: dict[str, Any] = r_fields.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["type"] == "urn:travel-partner:problem:validation-error"
    assert body["request_id"] == r_fields.headers["x-request-id"]
    fields = {issue["field"] for issue in body["errors"]}
    assert "body.count" in fields
    assert "body.secret_code" in fields
    assert "body.unexpected" in fields
    for issue in body["errors"]:
        assert set(issue.keys()) == {"field", "code", "message"}

    assert secret_booking not in stream.getvalue()
    assert secret_extra not in stream.getvalue()


async def test_app_error_and_unhandled_exception_map_safely_to_rfc9457() -> None:
    app = create_app(load_app_settings(env_file=None))
    _attach_test_probe_routes(app)
    stream, handler = _capture_http_logs()
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://testserver",
            ) as client,
        ):
            r_app_err = await client.get("/_test/app-error")
            r_crash = await client.get("/_test/crash")
            r_method = await client.delete("/_test/app-error")
    finally:
        logging.getLogger("travel_partner").removeHandler(handler)

    assert r_app_err.status_code == 409
    assert r_app_err.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert r_app_err.json()["code"] == "VERSION_CONFLICT"
    assert r_app_err.json()["request_id"] == r_app_err.headers["x-request-id"]

    assert r_method.status_code == 405
    assert r_method.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert r_method.json()["code"] == "METHOD_NOT_ALLOWED"
    assert "GET" in r_method.headers.get("allow", "")

    assert r_crash.status_code == 500
    assert r_crash.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    crash_body = r_crash.json()
    assert crash_body["code"] == "INTERNAL_ERROR"
    assert crash_body["detail"] == "An unexpected error occurred."
    assert crash_body["request_id"] == r_crash.headers["x-request-id"]
    assert "raw-sql-secret-token" not in r_crash.text
    assert "SELECT *" not in r_crash.text

    log_output = stream.getvalue()
    assert "raw-sql-secret-token" not in log_output
    assert "SELECT *" not in log_output
    crash_logs = [
        json.loads(line)
        for line in log_output.splitlines()
        if line.strip() and json.loads(line).get("status_code") == 500
    ]
    assert len(crash_logs) == 1
    assert crash_logs[0]["error_code"] == "INTERNAL_ERROR"
    assert crash_logs[0]["exception_type"] == "RuntimeError"


async def test_untrusted_host_returns_rfc9457_and_cors_allowlist_enforced() -> None:
    settings = load_app_settings(
        env_file=None,
        trusted_hosts=("allowed.local",),
        cors_origins=("http://localhost:8081",),
    )
    app = create_app(settings)
    _attach_test_probe_routes(app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://allowed.local",
        ) as client,
    ):
        r_bad_host = await client.get("/_test/context/x", headers={"Host": "evil.example"})
        r_cors_ok = await client.get(
            "/_test/context/x",
            headers={"Origin": "http://localhost:8081"},
        )
        r_cors_denied = await client.get(
            "/_test/context/x",
            headers={"Origin": "https://untrusted.example"},
        )

    assert r_bad_host.status_code == 400
    assert r_bad_host.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert r_bad_host.json()["code"] == "INVALID_HOST"
    assert r_bad_host.headers["x-request-id"] == r_bad_host.json()["request_id"]

    assert r_cors_ok.status_code == 200
    assert r_cors_ok.headers.get("access-control-allow-origin") == "http://localhost:8081"
    assert r_cors_denied.status_code == 200
    assert "access-control-allow-origin" not in r_cors_denied.headers


async def test_unhandled_500_preserves_cors_headers_for_allowed_origin_only() -> None:
    settings = load_app_settings(
        env_file=None,
        trusted_hosts=("allowed.local",),
        cors_origins=("http://localhost:8081",),
    )
    app = create_app(settings)
    _attach_test_probe_routes(app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://allowed.local",
        ) as client,
    ):
        allowed_500 = await client.get(
            "/_test/crash",
            headers={"Origin": "http://localhost:8081"},
        )
        denied_500 = await client.get(
            "/_test/crash",
            headers={"Origin": "https://untrusted.example"},
        )

    assert allowed_500.status_code == 500
    assert allowed_500.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert allowed_500.headers.get("access-control-allow-origin") == "http://localhost:8081"
    assert "X-Request-ID" in allowed_500.headers.get("access-control-expose-headers", "")
    assert allowed_500.json()["code"] == "INTERNAL_ERROR"
    assert allowed_500.json()["request_id"] == allowed_500.headers["x-request-id"]

    assert denied_500.status_code == 500
    assert denied_500.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert "access-control-allow-origin" not in denied_500.headers


async def test_http_exception_preserves_protocol_headers_without_header_spoofing() -> None:
    app = create_app(load_app_settings(env_file=None))
    _attach_test_probe_routes(app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        r_401 = await client.get("/_test/auth-challenge")
        r_503 = await client.get("/_test/retry-later")

    assert r_401.status_code == 401
    assert r_401.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert r_401.headers.get("www-authenticate") == 'Bearer realm="travel-partner"'
    assert r_401.json()["code"] == "UNAUTHENTICATED"

    assert r_503.status_code == 503
    assert r_503.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert r_503.headers.get("retry-after") == "30"
    assert r_503.headers["x-request-id"] != "spoofed-header-id"
    assert r_503.json()["request_id"] == r_503.headers["x-request-id"]
