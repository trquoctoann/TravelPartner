"""Unit tests for the R1.0-B6 live Supabase Auth smoke runner (`run_live_supabase_auth_smoke.py`).

These tests validate prerequisite checks, privileged-key rejection, zero-secret report redaction,
genuine expired-token validation, cross-session global-logout enforcement, recovery redirect link
verification, and end-to-end execution against the loopback dev GoTrue parity stub + in-process
production FastAPI app. They are host unit tests only and do NOT substitute for live cloud proof.
"""

from __future__ import annotations

import base64
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from dev_supabase_auth_stub import (  # noqa: E402
    DEFAULT_PUBLISHABLE_KEY,
    DevAuthStubState,
    create_dev_auth_stub_app,
)
from run_live_supabase_auth_smoke import (  # noqa: E402
    SmokeConfig,
    check_prerequisites,
    exit_code_for_report,
    extract_recovery_redirect_target,
    inspect_expired_jwt_claim,
    parse_recovery_delay_seconds,
    redact_sensitive_text,
    run_smoke,
    validate_auth_base_url,
    validate_public_key_for_smoke,
)
from tests.api.test_accounts_api import (  # noqa: E402
    _InMemoryAccountsStore,
    _InMemoryAccountsUoWFactory,
)
from travel_partner.bootstrap.app import create_app  # noqa: E402
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings  # noqa: E402
from travel_partner.core.clock import SystemUtcClock  # noqa: E402
from travel_partner.modules.accounts.application.service import AccountsService  # noqa: E402
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer  # noqa: E402


def _make_fake_jwt_with_claims(claims: dict[str, Any]) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


@asynccontextmanager
async def _smoke_harness() -> AsyncIterator[
    tuple[str, DevAuthStubState, httpx.ASGITransport, httpx.ASGITransport]
]:
    issuer = "http://127.0.0.1:8001/auth/v1"
    stub_app, stub_state = create_dev_auth_stub_app(
        issuer=issuer, publishable_key=DEFAULT_PUBLISHABLE_KEY
    )
    auth_transport = httpx.ASGITransport(app=stub_app)

    async with httpx.AsyncClient(base_url=issuer, transport=auth_transport) as setup_client:
        created = await setup_client.post(
            "/signup",
            headers={"apikey": DEFAULT_PUBLISHABLE_KEY},
            json={"email": "smoke-primary@example.com", "password": "StrongSmokePassword!2026"},
        )
        assert created.status_code == 200

    clock = SystemUtcClock()
    store = _InMemoryAccountsStore()
    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(store),
        authorizer=R1PolicyAuthorizer(),
        clock=clock,
    )
    settings = load_app_settings(
        env_file=None,
        database_enabled=False,
        auth_enabled=True,
        auth_issuer=issuer,
        auth_jwks_url=f"{issuer}/.well-known/jwks.json",
        auth_audience=("authenticated",),
        auth_algorithms=(AuthAlgorithm.ES256,),
    )
    backend_app = create_app(
        settings=settings,
        clock=clock,
        accounts_service=accounts_service,
        http_client_factory=lambda _s: httpx.AsyncClient(transport=auth_transport),
    )

    async with backend_app.router.lifespan_context(backend_app):
        yield issuer, stub_state, auth_transport, httpx.ASGITransport(app=backend_app)


def test_prerequisite_privileged_key_expired_claim_and_recovery_link_guards() -> None:
    ok, missing, _ = check_prerequisites({})
    assert ok is False
    assert "TP_SMOKE_AUTH_BASE_URL" in missing
    assert "TP_SMOKE_AUTH_PUBLISHABLE_KEY" in missing
    assert "TP_SMOKE_TEST_EMAIL" in missing
    assert "TP_SMOKE_TEST_PASSWORD" in missing

    with pytest.raises(ValueError, match="sb_secret_"):
        validate_public_key_for_smoke("sb_secret_live_1234567890", allow_local_stub=False)

    with pytest.raises(ValueError, match="anon"):
        validate_public_key_for_smoke(
            _make_fake_jwt_with_claims({"role": "service_role"}), allow_local_stub=False
        )

    with pytest.raises(ValueError, match="HTTPS"):
        validate_auth_base_url("http://127.0.0.1:8001/auth/v1", allow_local_stub=False)

    with pytest.raises(ValueError, match="/auth/v1"):
        validate_auth_base_url("https://nonprod.supabase.co", allow_local_stub=False)

    assert parse_recovery_delay_seconds(None) == 0.0
    assert parse_recovery_delay_seconds("15") == 15.0
    for bad_delay in ("-1", "121", "nan", "inf", "abc"):
        with pytest.raises(ValueError, match="TP_SMOKE_RECOVERY_DELAY_SECONDS"):
            parse_recovery_delay_seconds(bad_delay)

    validate_public_key_for_smoke("sb_publishable_nonprod_abcdef1234", allow_local_stub=False)
    validate_public_key_for_smoke(
        _make_fake_jwt_with_claims({"role": "anon"}), allow_local_stub=False
    )
    assert (
        validate_auth_base_url("https://nonprod.supabase.co/auth/v1/", allow_local_stub=False)
        == "https://nonprod.supabase.co/auth/v1"
    )

    # Expired-claim inspector rejects future tokens and tokens within 30s clock skew
    now = 1_800_000_000
    is_exp_future, _, msg_future = inspect_expired_jwt_claim(
        _make_fake_jwt_with_claims({"exp": now + 3600}), now_epoch=now
    )
    assert is_exp_future is False
    assert "not actually expired" in msg_future

    is_exp_skew, _, _ = inspect_expired_jwt_claim(
        _make_fake_jwt_with_claims({"exp": now - 15}), now_epoch=now
    )
    assert is_exp_skew is False

    is_exp_past, age, _ = inspect_expired_jwt_claim(
        _make_fake_jwt_with_claims({"exp": now - 90}), now_epoch=now
    )
    assert is_exp_past is True
    assert age == 90

    # Recovery link parser extracts both verify?redirect_to=... and direct callback URIs
    assert (
        extract_recovery_redirect_target(
            "https://proj.supabase.co/auth/v1/verify?token=secret123&type=recovery"
            "&redirect_to=travelpartner%3A%2F%2Fauth%2Fcallback"
        )
        == "travelpartner://auth/callback"
    )
    assert (
        extract_recovery_redirect_target(
            "travelpartner://auth/callback#access_token=rec_secret_999&type=recovery"
        )
        == "travelpartner://auth/callback"
    )
    # Bare redirect URL placeholders and non-recovery / tokenless verify links MUST be rejected
    assert extract_recovery_redirect_target("travelpartner://auth/callback") is None
    assert (
        extract_recovery_redirect_target(
            "https://proj.supabase.co/auth/v1/verify?redirect_to=travelpartner%3A%2F%2Fauth%2Fcallback"
        )
        is None
    )
    assert (
        extract_recovery_redirect_target(
            "https://proj.supabase.co/auth/v1/verify?token=secret123&type=signup"
            "&redirect_to=travelpartner%3A%2F%2Fauth%2Fcallback"
        )
        is None
    )


def test_redaction_scrubs_jwts_bearer_headers_recovery_tokens_and_supabase_keys() -> None:
    sample = (
        f"Authorization: Bearer {_make_fake_jwt_with_claims({'role': 'authenticated'})} "
        "key=sb_publishable_abc12345678 secret=sb_secret_xyz98765432 "
        "travelpartner://auth/callback#access_token=rec_secret_abc&token_hash=th_123"
    )
    redacted = redact_sensitive_text(sample)
    assert "eyJ" not in redacted
    assert "sb_publishable_" not in redacted
    assert "sb_secret_" not in redacted
    assert "rec_secret_abc" not in redacted
    assert "th_123" not in redacted


@pytest.mark.asyncio
async def test_smoke_runner_passes_all_9_checks_with_global_logout_and_link_check() -> None:
    async with _smoke_harness() as (issuer, stub_state, auth_transport, backend_transport):
        primary_user = stub_state.users_by_email["smoke-primary@example.com"]
        stub_state.clock_offset_seconds = -120
        expired_jwt, _, _ = stub_state.mint_access_token(
            user=primary_user,
            session_id="expired-session-for-smoke-unit-test",
            ttl_seconds=60,
        )
        stub_state.clock_offset_seconds = 0

        config = SmokeConfig(
            auth_base_url=issuer,
            auth_publishable_key=DEFAULT_PUBLISHABLE_KEY,
            auth_issuer=issuer,
            auth_jwks_url=f"{issuer}/.well-known/jwks.json",
            auth_audience="authenticated",
            auth_redirect_url="travelpartner://auth/callback",
            test_email="smoke-primary@example.com",
            test_password="StrongSmokePassword!2026",
            signup_email="smoke-disposable@example.com",
            signup_password="StrongSmokePassword!2026",
            expired_jwt=expired_jwt,
            allow_local_stub=True,
        )

        report: dict[str, Any] = await run_smoke(
            config,
            auth_transport=auth_transport,
            backend_transport=backend_transport,
            recovery_link_observer=lambda: stub_state.last_recovery_callbacks.get(
                "smoke-primary@example.com"
            ),
        )

    assert report["overall_status"] == "PASS", json.dumps(report, indent=2)
    assert exit_code_for_report(report) == 0
    assert report["target_mode"] == "local_stub_unit_test"
    assert report["native_recovery_callback_delivery"] == "PENDING_NATIVE_RUNTIME"

    checks_by_name = {c["name"]: c for c in report["checks"]}
    assert len(checks_by_name) == 10
    for check_name, item in checks_by_name.items():
        assert item["status"] == "PASS", f"Check {check_name} did not pass: {item}"

    s8_detail = checks_by_name["refresh_rejection_and_session_status_resolution"]["detail"]
    assert "other-session(S3) refresh=400" in s8_detail
    s9_detail = checks_by_name["expired_jwt_session_status_resolution"]["detail"]
    assert "/account=401 (UNAUTHENTICATED)" in s9_detail
    assert "/session-status=401 (SESSION_REVOKED)" in s9_detail

    # Verify zero secret/token leakage anywhere in the serialized report
    raw_report = json.dumps(report)
    assert "StrongSmokePassword!2026" not in raw_report
    assert "eyJ" not in raw_report
    assert DEFAULT_PUBLISHABLE_KEY not in raw_report
    assert "access_token=" not in raw_report


@pytest.mark.asyncio
async def test_unexpired_token_fails_expired_jwt_subcheck() -> None:
    async with _smoke_harness() as (issuer, stub_state, auth_transport, backend_transport):
        primary_user = stub_state.users_by_email["smoke-primary@example.com"]
        unexpired_jwt, _, _ = stub_state.mint_access_token(
            user=primary_user,
            session_id="unexpired-session-should-fail",
            ttl_seconds=3600,
        )

        config = SmokeConfig(
            auth_base_url=issuer,
            auth_publishable_key=DEFAULT_PUBLISHABLE_KEY,
            auth_issuer=issuer,
            auth_jwks_url=f"{issuer}/.well-known/jwks.json",
            auth_audience="authenticated",
            auth_redirect_url="travelpartner://auth/callback",
            test_email="smoke-primary@example.com",
            test_password="StrongSmokePassword!2026",
            expired_jwt=unexpired_jwt,
            allow_local_stub=True,
        )

        report = await run_smoke(
            config,
            auth_transport=auth_transport,
            backend_transport=backend_transport,
            recovery_link_observer=lambda: stub_state.last_recovery_callbacks.get(
                "smoke-primary@example.com"
            ),
        )

    checks = {c["name"]: c for c in report["checks"]}
    assert report["overall_status"] == "FAIL"
    assert exit_code_for_report(report) == 1
    assert checks["expired_jwt_session_status_resolution"]["status"] == "FAIL"
    assert "not actually expired" in checks["expired_jwt_session_status_resolution"]["detail"]


@pytest.mark.asyncio
async def test_omitted_expired_jwt_propagates_pass_with_unverified_and_exit_3() -> None:
    async with _smoke_harness() as (issuer, stub_state, auth_transport, backend_transport):
        config = SmokeConfig(
            auth_base_url=issuer,
            auth_publishable_key=DEFAULT_PUBLISHABLE_KEY,
            auth_issuer=issuer,
            auth_jwks_url=f"{issuer}/.well-known/jwks.json",
            auth_audience="authenticated",
            auth_redirect_url="travelpartner://auth/callback",
            test_email="smoke-primary@example.com",
            test_password="StrongSmokePassword!2026",
            signup_email="smoke-disposable@example.com",
            signup_password="StrongSmokePassword!2026",
            expired_jwt=None,
            allow_local_stub=True,
        )

        report = await run_smoke(
            config,
            auth_transport=auth_transport,
            backend_transport=backend_transport,
            recovery_link_observer=lambda: stub_state.last_recovery_callbacks.get(
                "smoke-primary@example.com"
            ),
        )

    checks = {c["name"]: c for c in report["checks"]}
    assert checks["refresh_rejection_and_session_status_resolution"]["status"] == "PASS"
    assert checks["expired_jwt_session_status_resolution"]["status"] == "NOT RUN"
    assert checks["recovery_redirect_configuration"]["status"] == "PASS"
    assert report["overall_status"] == "PASS_WITH_UNVERIFIED"
    assert exit_code_for_report(report) == 3


@pytest.mark.asyncio
async def test_local_logout_cannot_pass_cross_session_global_logout_check() -> None:
    class _DowngradeGlobalLogoutTransport(httpx.AsyncBaseTransport):
        def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
            self._inner = inner

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/logout") and request.url.query == b"scope=global":
                downgraded = httpx.Request(
                    method=request.method,
                    url=request.url.copy_with(query=b"scope=local"),
                    headers=request.headers,
                    content=request.content,
                )
                return await self._inner.handle_async_request(downgraded)
            return await self._inner.handle_async_request(request)

    async with _smoke_harness() as (issuer, stub_state, auth_transport, backend_transport):
        downgraded_auth = _DowngradeGlobalLogoutTransport(auth_transport)
        config = SmokeConfig(
            auth_base_url=issuer,
            auth_publishable_key=DEFAULT_PUBLISHABLE_KEY,
            auth_issuer=issuer,
            auth_jwks_url=f"{issuer}/.well-known/jwks.json",
            auth_audience="authenticated",
            auth_redirect_url="travelpartner://auth/callback",
            test_email="smoke-primary@example.com",
            test_password="StrongSmokePassword!2026",
            allow_local_stub=True,
        )

        report = await run_smoke(
            config,
            auth_transport=downgraded_auth,
            backend_transport=backend_transport,
            recovery_link_observer=lambda: stub_state.last_recovery_callbacks.get(
                "smoke-primary@example.com"
            ),
        )

    checks = {c["name"]: c for c in report["checks"]}
    assert report["overall_status"] == "FAIL"
    assert checks["refresh_rejection_and_session_status_resolution"]["status"] == "FAIL"
    assert (
        "other-session(S3) refresh=200"
        in checks["refresh_rejection_and_session_status_resolution"]["detail"]
    )


@pytest.mark.asyncio
async def test_recovery_redirect_is_unverified_without_link_and_fails_on_siteurl_fallback() -> None:
    async with _smoke_harness() as (issuer, _stub_state, auth_transport, backend_transport):
        config = SmokeConfig(
            auth_base_url=issuer,
            auth_publishable_key=DEFAULT_PUBLISHABLE_KEY,
            auth_issuer=issuer,
            auth_jwks_url=f"{issuer}/.well-known/jwks.json",
            auth_audience="authenticated",
            auth_redirect_url="travelpartner://auth/callback",
            test_email="smoke-primary@example.com",
            test_password="StrongSmokePassword!2026",
            signup_email="smoke-disposable@example.com",
            signup_password="StrongSmokePassword!2026",
            allow_local_stub=True,
        )

        # Case 1: HTTP 200 without link inspection MUST remain UNVERIFIED (never false PASS)
        report_unverified = await run_smoke(
            config,
            auth_transport=auth_transport,
            backend_transport=backend_transport,
        )
        checks_unverified = {c["name"]: c for c in report_unverified["checks"]}
        assert checks_unverified["recovery_redirect_configuration"]["status"] == "UNVERIFIED"
        assert report_unverified["overall_status"] == "PASS_WITH_UNVERIFIED"

        # Case 2: Observed link falling back to SiteURL MUST FAIL
        report_fallback = await run_smoke(
            config,
            auth_transport=auth_transport,
            backend_transport=backend_transport,
            recovery_link_observer=lambda: (
                "https://nonprod.supabase.co/auth/v1/verify?token=tok123&type=recovery"
                "&redirect_to=https%3A%2F%2Fsite-url-fallback.example%2F"
            ),
        )
        checks_fallback = {c["name"]: c for c in report_fallback["checks"]}
        assert checks_fallback["recovery_redirect_configuration"]["status"] == "FAIL"
        assert "SiteURL fallback" in checks_fallback["recovery_redirect_configuration"]["detail"]
        # Case 3: Bare placeholder URL (no verify token or callback credentials) MUST FAIL
        report_placeholder = await run_smoke(
            config,
            auth_transport=auth_transport,
            backend_transport=backend_transport,
            recovery_link_observer=lambda: "travelpartner://auth/callback",
        )
        checks_placeholder = {c["name"]: c for c in report_placeholder["checks"]}
        assert checks_placeholder["recovery_redirect_configuration"]["status"] == "FAIL"
        assert report_placeholder["overall_status"] == "FAIL"

        # Case 4: Recovery delay and sanitized GoTrue error_code on /recover 500
        class _FailingRecoverTransport(httpx.AsyncBaseTransport):
            def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
                self._inner = inner

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/recover"):
                    return httpx.Response(
                        500,
                        json={
                            "error_code": "unexpected_failure",
                            "msg": "Error sending recovery email",
                        },
                    )
                return await self._inner.handle_async_request(request)

        delayed_config = SmokeConfig(
            auth_base_url=issuer,
            auth_publishable_key=DEFAULT_PUBLISHABLE_KEY,
            auth_issuer=issuer,
            auth_jwks_url=f"{issuer}/.well-known/jwks.json",
            auth_audience="authenticated",
            auth_redirect_url="travelpartner://auth/callback",
            test_email="smoke-primary@example.com",
            test_password="StrongSmokePassword!2026",
            allow_local_stub=True,
            recovery_delay_seconds=0.01,
        )
        report_recover_500 = await run_smoke(
            delayed_config,
            auth_transport=_FailingRecoverTransport(auth_transport),
            backend_transport=backend_transport,
        )
        checks_500 = {c["name"]: c for c in report_recover_500["checks"]}
        assert checks_500["recovery_redirect_configuration"]["status"] == "FAIL"
        assert (
            "HTTP 500 (unexpected_failure)"
            in checks_500["recovery_redirect_configuration"]["detail"]
        )
