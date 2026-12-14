from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings
from travel_partner.core.ports import ReadinessStatus

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "openapi.json"
EXPORT_SCRIPT = BACKEND_ROOT / "scripts" / "export_openapi.py"


class _StaticReadinessChecker:
    def __init__(self, status: ReadinessStatus) -> None:
        self._status = status

    async def check(self) -> ReadinessStatus:
        return self._status


class _ExplodingReadinessChecker:
    async def check(self) -> ReadinessStatus:
        raise RuntimeError(
            "connection failed for postgresql+psycopg://app:db-secret-999@internal-db:5432/travel"
        )


class _SlowReadinessChecker:
    async def check(self) -> ReadinessStatus:
        await asyncio.sleep(1.0)
        return ReadinessStatus(ready=True, code="READY", detail="Ready.")


async def test_liveness_returns_200_and_default_readiness_returns_503_unwired() -> None:
    app = create_app(load_app_settings(env_file=None))

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        live = await client.get("/health/live")
        live_wrong_method = await client.post("/health/live")
        ready = await client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert live.headers["x-request-id"]

    assert live_wrong_method.status_code == 405
    assert live_wrong_method.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert live_wrong_method.json()["code"] == "METHOD_NOT_ALLOWED"
    assert "GET" in live_wrong_method.headers.get("allow", "")

    assert ready.status_code == 503
    assert ready.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    ready_req_id = ready.headers["x-request-id"]
    assert ready.json() == {
        "type": "urn:travel-partner:problem:readiness-unwired",
        "title": "Readiness Checks Not Wired",
        "status": 503,
        "detail": "Database and schema readiness checks are not wired in this build.",
        "instance": f"urn:travel-partner:request:{ready_req_id}",
        "code": "READINESS_UNWIRED",
        "request_id": ready_req_id,
    }


async def test_readiness_with_test_doubles_handles_ready_failure_and_timeout_safely() -> None:
    ready_app = create_app(
        load_app_settings(env_file=None),
        readiness_checker=_StaticReadinessChecker(
            ReadinessStatus(ready=True, code="READY", detail="All dependencies ready.")
        ),
    )
    async with (
        ready_app.router.lifespan_context(ready_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ready_app),
            base_url="http://testserver",
        ) as client,
    ):
        response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}

    exploding_app = create_app(
        load_app_settings(env_file=None),
        readiness_checker=_ExplodingReadinessChecker(),
    )
    async with (
        exploding_app.router.lifespan_context(exploding_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=exploding_app),
            base_url="http://testserver",
        ) as client,
    ):
        live = await client.get("/health/live")
        ready = await client.get("/health/ready")

    assert live.status_code == 200
    assert ready.status_code == 503
    assert ready.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert ready.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "db-secret-999" not in ready.text
    assert "internal-db" not in ready.text

    timeout_app = create_app(
        load_app_settings(env_file=None, ready_timeout_seconds=0.05),
        readiness_checker=_SlowReadinessChecker(),
    )
    async with (
        timeout_app.router.lifespan_context(timeout_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=timeout_app),
            base_url="http://testserver",
        ) as client,
    ):
        timed_out = await client.get("/health/ready")
    assert timed_out.status_code == 503
    assert timed_out.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert timed_out.json()["detail"] == "Readiness check timed out."


def test_openapi_export_is_deterministic_offline_and_matches_committed_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pollute environment including malformed values to prove full isolation from env vars.
    monkeypatch.setenv("TP_ENVIRONMENT", "production")
    monkeypatch.setenv("TP_DATABASE_ENABLED", "true")
    monkeypatch.setenv("TP_STORAGE_PROVIDER", "s3")
    monkeypatch.setenv("TP_HTTP_PORT", "not-a-port")
    monkeypatch.setenv("TP_DB_POOL_SIZE", "invalid")

    out_a = tmp_path / "openapi-a.json"
    out_b = tmp_path / "openapi-b.json"

    for target in (out_a, out_b):
        result = subprocess.run(  # noqa: S603
            [sys.executable, str(EXPORT_SCRIPT), "--output", str(target)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    text_a = out_a.read_text(encoding="utf-8")
    text_b = out_b.read_text(encoding="utf-8")
    assert text_a == text_b

    schema = json.loads(text_a)
    assert set(schema["paths"].keys()) == {
        "/health/live",
        "/health/ready",
        "/api/v1/me",
        "/api/v1/account",
        "/api/v1/account/bootstrap",
        "/api/v1/account/session-status",
        "/api/v1/account/sessions",
        "/api/v1/account/sessions/current/revoke",
        "/api/v1/account/sessions/revoke-all",
        "/api/v1/account/sessions/{session_id}/revoke",
        "/api/v1/trips",
        "/api/v1/trips/{trip_id}",
        "/api/v1/trips/{trip_id}/cancel/preview",
        "/api/v1/trips/{trip_id}/boundaries/preview",
        "/api/v1/trips/{trip_id}/routes",
        "/api/v1/trips/{trip_id}/routes/comparison",
        "/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview",
        "/api/v1/trips/{trip_id}/plan",
        "/api/v1/trips/{trip_id}/structure/preview",
        "/api/v1/trips/{trip_id}/dates/materialize/preview",
        "/api/v1/trips/{trip_id}/schedule",
        "/api/v1/trips/{trip_id}/bookings",
        "/api/v1/trips/{trip_id}/lodgings",
        "/api/v1/trips/{trip_id}/conflicts",
        "/api/v1/trips/{trip_id}/checklist",
        "/api/v1/trips/{trip_id}/today",
        "/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
        "/api/v1/trips/{trip_id}/schedule/disruption/preview",
        "/api/v1/trips/{trip_id}/schedule/transport-switch/preview",
        "/api/v1/trips/{trip_id}/budget",
        "/api/v1/trips/{trip_id}/wishlist",
        "/api/v1/places/search",
        "/api/v1/places/reverse",
        "/api/v1/routing/estimate",
        "/api/v1/sync/commands",
        "/api/v1/sync/changes",
        "/api/v1/sync/snapshot",
    }
    assert schema["paths"]["/health/live"]["get"]["operationId"] == "getLiveness"
    assert schema["paths"]["/health/ready"]["get"]["operationId"] == "getReadiness"
    assert schema["paths"]["/api/v1/me"]["get"]["operationId"] == "getCurrentPrincipal"
    assert schema["paths"]["/api/v1/account"]["get"]["operationId"] == "getCurrentAccount"
    assert schema["paths"]["/api/v1/account"]["patch"]["operationId"] == "updateCurrentAccount"
    assert schema["paths"]["/api/v1/account/bootstrap"]["post"]["operationId"] == "bootstrapAccount"
    assert (
        schema["paths"]["/api/v1/account/session-status"]["post"]["operationId"]
        == "checkAccountSessionStatus"
    )
    assert (
        schema["paths"]["/api/v1/account/sessions"]["get"]["operationId"] == "listAccountSessions"
    )
    assert (
        schema["paths"]["/api/v1/account/sessions/current/revoke"]["post"]["operationId"]
        == "revokeCurrentAccountSession"
    )
    assert (
        schema["paths"]["/api/v1/account/sessions/revoke-all"]["post"]["operationId"]
        == "revokeAllAccountSessions"
    )
    assert (
        schema["paths"]["/api/v1/account/sessions/{session_id}/revoke"]["post"]["operationId"]
        == "revokeAccountSession"
    )
    assert schema["paths"]["/api/v1/trips"]["get"]["operationId"] == "listTrips"
    assert schema["paths"]["/api/v1/trips/{trip_id}"]["get"]["operationId"] == "getTrip"
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/cancel/preview"]["post"]["operationId"]
        == "previewTripCancel"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/boundaries/preview"]["post"]["operationId"]
        == "previewTripBoundaries"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/routes"]["get"]["operationId"]
        == "listCandidateRoutes"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/routes/comparison"]["get"]["operationId"]
        == "compareCandidateRoutes"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview"]["post"][
            "operationId"
        ]
        == "previewCandidateRouteStructureChange"
    )
    assert schema["paths"]["/api/v1/trips/{trip_id}/plan"]["get"]["operationId"] == "getTripPlan"
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/structure/preview"]["post"]["operationId"]
        == "previewStructureChange"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/dates/materialize/preview"]["post"]["operationId"]
        == "previewMaterializeTripDates"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/schedule"]["get"]["operationId"]
        == "getTripSchedule"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/bookings"]["get"]["operationId"]
        == "getTripBookings"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/lodgings"]["get"]["operationId"]
        == "getTripLodgings"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/conflicts"]["get"]["operationId"]
        == "getTripConflicts"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/checklist"]["get"]["operationId"]
        == "listTripChecklist"
    )
    assert schema["paths"]["/api/v1/trips/{trip_id}/today"]["get"]["operationId"] == "getTripToday"
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/schedule/ripple-shift/preview"]["post"][
            "operationId"
        ]
        == "previewRippleShift"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/schedule/disruption/preview"]["post"][
            "operationId"
        ]
        == "previewDisruptionRecovery"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/schedule/transport-switch/preview"]["post"][
            "operationId"
        ]
        == "previewTransportSwitch"
    )
    assert (
        schema["paths"]["/api/v1/trips/{trip_id}/budget"]["get"]["operationId"] == "getTripBudget"
    )
    assert schema["paths"]["/api/v1/sync/commands"]["post"]["operationId"] == "executeSyncCommand"
    assert schema["paths"]["/api/v1/sync/changes"]["get"]["operationId"] == "pullSyncChanges"
    assert schema["paths"]["/api/v1/sync/snapshot"]["get"]["operationId"] == "getSyncSnapshot"
    # Single authoritative write path: /api/v1/trips exposes read-only GET routes only.
    assert set(schema["paths"]["/api/v1/trips"].keys()) == {"get"}
    assert set(schema["paths"]["/api/v1/trips/{trip_id}"].keys()) == {"get"}
    ready_503 = schema["paths"]["/health/ready"]["get"]["responses"]["503"]["content"]
    assert list(ready_503.keys()) == [PROBLEM_MEDIA_TYPE]
    me_401 = schema["paths"]["/api/v1/me"]["get"]["responses"]["401"]["content"]
    me_503 = schema["paths"]["/api/v1/me"]["get"]["responses"]["503"]["content"]
    assert list(me_401.keys()) == [PROBLEM_MEDIA_TYPE]
    assert list(me_503.keys()) == [PROBLEM_MEDIA_TYPE]
    for path_key in (
        "/api/v1/account",
        "/api/v1/account/bootstrap",
        "/api/v1/account/session-status",
        "/api/v1/account/sessions",
        "/api/v1/account/sessions/current/revoke",
        "/api/v1/account/sessions/revoke-all",
        "/api/v1/account/sessions/{session_id}/revoke",
        "/api/v1/trips",
        "/api/v1/trips/{trip_id}",
        "/api/v1/trips/{trip_id}/cancel/preview",
        "/api/v1/trips/{trip_id}/boundaries/preview",
        "/api/v1/sync/commands",
        "/api/v1/sync/changes",
        "/api/v1/sync/snapshot",
    ):
        for op in schema["paths"][path_key].values():
            for status_key, resp_obj in op["responses"].items():
                if int(status_key) >= 400:
                    assert list(resp_obj["content"].keys()) == [PROBLEM_MEDIA_TYPE]
    assert "BearerAuth" in schema["components"]["securitySchemes"]
    assert "CurrentPrincipalResponse" in schema["components"]["schemas"]
    assert "ProblemDetails" in schema["components"]["schemas"]
    assert "ValidationIssue" in schema["components"]["schemas"]
    problem_props = set(schema["components"]["schemas"]["ProblemDetails"]["properties"].keys())
    assert {
        "session_revoked",
        "server_version",
        "server_snapshot",
        "max_offline_days",
        "min_retained_cursor",
        "resync_required",
        "entitlement_events",
        "next_control_cursor",
        "supported_versions",
    }.issubset(problem_props)

    check_result = subprocess.run(  # noqa: S603
        [sys.executable, str(EXPORT_SCRIPT), "--check", "--output", str(CONTRACT_PATH)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert check_result.returncode == 0, check_result.stderr
