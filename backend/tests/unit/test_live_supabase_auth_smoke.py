"""Unit tests for the R1.0-B6 live Supabase Auth smoke runner (`run_live_supabase_auth_smoke.py`).

These tests validate prerequisite checks, privileged-key rejection, zero-secret report redaction,
and end-to-end execution against the loopback dev GoTrue parity stub + in-process production
FastAPI app. They are host unit tests only and do NOT substitute for live cloud Supabase proof.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from dev_supabase_auth_stub import (  # noqa: E402
    DEFAULT_PUBLISHABLE_KEY,
    create_dev_auth_stub_app,
)
from run_live_supabase_auth_smoke import (  # noqa: E402
    SmokeConfig,
    check_prerequisites,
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


def _make_fake_jwt_with_role(role: str) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"role": role}).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


def test_prerequisite_and_privileged_key_guards() -> None:
    ok, missing, _ = check_prerequisites({})
    assert ok is False
    assert "TP_SMOKE_AUTH_BASE_URL" in missing
    assert "TP_SMOKE_AUTH_PUBLISHABLE_KEY" in missing
    assert "TP_SMOKE_TEST_EMAIL" in missing
    assert "TP_SMOKE_TEST_PASSWORD" in missing

    # Reject privileged Supabase keys & non-HTTPS live URLs
    with pytest.raises(ValueError, match="sb_secret_"):
        validate_public_key_for_smoke("sb_secret_live_1234567890", allow_local_stub=False)

    with pytest.raises(ValueError, match="anon"):
        validate_public_key_for_smoke(
            _make_fake_jwt_with_role("service_role"), allow_local_stub=False
        )

    with pytest.raises(ValueError, match="HTTPS"):
        validate_auth_base_url("http://127.0.0.1:8001/auth/v1", allow_local_stub=False)

    # Accept valid public publishable key, legacy anon JWT, and HTTPS URL
    validate_public_key_for_smoke("sb_publishable_nonprod_abcdef1234", allow_local_stub=False)
    validate_public_key_for_smoke(_make_fake_jwt_with_role("anon"), allow_local_stub=False)
    assert (
        validate_auth_base_url("https://nonprod.supabase.co/auth/v1/", allow_local_stub=False)
        == "https://nonprod.supabase.co/auth/v1"
    )


def test_redaction_scrubs_jwts_bearer_headers_and_supabase_keys() -> None:
    sample = (
        f"Authorization: Bearer {_make_fake_jwt_with_role('authenticated')} "
        "key=sb_publishable_abc12345678 secret=sb_secret_xyz98765432"
    )
    redacted = redact_sensitive_text(sample)
    assert "eyJ" not in redacted
    assert "sb_publishable_" not in redacted
    assert "sb_secret_" not in redacted


@pytest.mark.asyncio
async def test_smoke_runner_executes_all_9_checks_against_local_parity_stub_and_fastapi() -> None:
    issuer = "http://127.0.0.1:8001/auth/v1"
    stub_app, stub_state = create_dev_auth_stub_app(
        issuer=issuer, publishable_key=DEFAULT_PUBLISHABLE_KEY
    )
    auth_transport = httpx.ASGITransport(app=stub_app)

    # Pre-provision the designated test account on the local stub and obtain one naturally-expired
    # signed JWT (issued 120s in the past with a 60s TTL; no forged claims).
    async with httpx.AsyncClient(base_url=issuer, transport=auth_transport) as setup_client:
        created = await setup_client.post(
            "/signup",
            headers={"apikey": DEFAULT_PUBLISHABLE_KEY},
            json={"email": "smoke-primary@example.com", "password": "StrongSmokePassword!2026"},
        )
        assert created.status_code == 200

    primary_user = stub_state.users_by_email["smoke-primary@example.com"]
    stub_state.clock_offset_seconds = -120
    expired_jwt, _, _ = stub_state.mint_access_token(
        user=primary_user,
        session_id="expired-session-for-smoke-unit-test",
        ttl_seconds=60,
    )
    stub_state.clock_offset_seconds = 0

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
        backend_transport = httpx.ASGITransport(app=backend_app)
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
        )

    assert report["overall_status"] == "PASS", json.dumps(report, indent=2)
    assert report["target_mode"] == "local_stub_unit_test"
    assert report["native_recovery_callback_delivery"] == "PENDING_NATIVE_RUNTIME"

    checks_by_name = {c["name"]: c for c in report["checks"]}
    assert len(checks_by_name) == 9
    for check_name, item in checks_by_name.items():
        assert item["status"] == "PASS", f"Check {check_name} did not pass: {item}"
    assert (
        "Genuine expired JWT: /account=401"
        in checks_by_name["refresh_rejection_and_session_status_resolution"]["detail"]
    )

    # Verify zero secret/token leakage anywhere in the serialized report
    raw_report = json.dumps(report)
    assert "StrongSmokePassword!2026" not in raw_report
    assert "eyJ" not in raw_report
    assert DEFAULT_PUBLISHABLE_KEY not in raw_report
