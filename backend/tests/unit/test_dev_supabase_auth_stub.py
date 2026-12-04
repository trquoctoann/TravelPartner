"""Unit tests for dev_supabase_auth_stub.py GoTrue & JwksTokenVerifier parity."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from travel_partner.core.clock import SystemUtcClock
from travel_partner.platform.identity.jwks import JwksTokenVerifier

_STUB_PATH = Path(__file__).resolve().parents[2] / "scripts" / "dev_supabase_auth_stub.py"


def _load_stub_module() -> Any:
    spec = importlib.util.spec_from_file_location("dev_supabase_auth_stub", _STUB_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_dev_auth_stub_enforces_loopback_only_host() -> None:
    stub = _load_stub_module()
    assert stub.assert_loopback_host("127.0.0.1") == "127.0.0.1"
    assert stub.assert_loopback_host("localhost") == "localhost"
    with pytest.raises(ValueError, match="loopback"):
        stub.assert_loopback_host("0.0.0.0")  # noqa: S104
    with pytest.raises(ValueError, match="loopback"):
        stub.assert_loopback_host("192.168.1.10")


async def test_dev_auth_stub_gotrue_flows_and_production_jwks_verifier_parity() -> None:
    stub = _load_stub_module()
    app, state = stub.create_dev_auth_stub_app(
        issuer="http://127.0.0.1:8001/auth/v1",
        publishable_key="local-dev-publishable-key",
    )
    client = TestClient(app)
    headers = {"apikey": "local-dev-publishable-key"}

    # 1. Missing or wrong apikey is rejected fail-closed.
    assert (
        client.post(
            "/auth/v1/signup",
            json={"email": "a@example.com", "password": "Password123!"},
        ).status_code
        == 401
    )

    # 2. Sign-up mints real ES256 JWT + refresh_token; weak password & duplicates rejected with 422.
    weak = client.post(
        "/auth/v1/signup",
        headers=headers,
        json={"email": "traveler@example.com", "password": "short"},
    )
    assert weak.status_code == 422
    assert weak.json()["error_code"] == "weak_password"

    signup = client.post(
        "/auth/v1/signup?redirect_to=travelpartner%3A%2F%2Fauth%2Fcallback",
        headers=headers,
        json={"email": "Traveler@Example.com", "password": "StrongPassword!123"},
    )
    assert signup.status_code == 200
    s1 = signup.json()
    assert s1["token_type"] == "bearer"
    assert s1["user"]["email"] == "traveler@example.com"

    dup = client.post(
        "/auth/v1/signup",
        headers=headers,
        json={"email": "traveler@example.com", "password": "StrongPassword!123"},
    )
    assert dup.status_code == 422
    assert dup.json()["error_code"] == "user_already_exists"

    # 3. Verify live JWKS discovery + ES256 JWT directly with production JwksTokenVerifier!
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8001") as http:
        live_verifier = JwksTokenVerifier(
            http_client=http,
            clock=SystemUtcClock(),
            issuer="http://127.0.0.1:8001/auth/v1",
            audience=("authenticated",),
            jwks_url="http://127.0.0.1:8001/auth/v1/.well-known/jwks.json",
            algorithms=("ES256", "RS256"),
        )
        principal1 = await live_verifier.verify(s1["access_token"])
        assert principal1.subject == s1["user"]["id"]
        assert principal1.token_role == "authenticated"
        assert principal1.session_id is not None
        assert principal1.issued_at is not None

        # 4. Refresh rotates refresh_token while preserving the same signed session_id,
        #    and rejects replay of the already-used refresh token!
        refreshed = client.post(
            "/auth/v1/token?grant_type=refresh_token",
            headers=headers,
            json={"refresh_token": s1["refresh_token"]},
        )
        assert refreshed.status_code == 200
        s1_rotated = refreshed.json()
        principal1_rot = await live_verifier.verify(s1_rotated["access_token"])
        assert principal1_rot.session_id == principal1.session_id

        reused = client.post(
            "/auth/v1/token?grant_type=refresh_token",
            headers=headers,
            json={"refresh_token": s1["refresh_token"]},
        )
        assert reused.status_code == 400
        assert reused.json()["error_code"] == "refresh_token_already_used"

        # 5. Second device sign-in mints a distinct session_id; global logout revokes BOTH devices!
        device2 = client.post(
            "/auth/v1/token?grant_type=password",
            headers=headers,
            json={"email": "traveler@example.com", "password": "StrongPassword!123"},
        )
        assert device2.status_code == 200
        s2 = device2.json()
        principal2 = await live_verifier.verify(s2["access_token"])
        assert principal2.session_id != principal1.session_id

    logout_global = client.post(
        "/auth/v1/logout?scope=global",
        headers={**headers, "Authorization": f"Bearer {s1_rotated['access_token']}"},
    )
    assert logout_global.status_code == 204

    device2_refresh_after_global = client.post(
        "/auth/v1/token?grant_type=refresh_token",
        headers=headers,
        json={"refresh_token": s2["refresh_token"]},
    )
    assert device2_refresh_after_global.status_code == 400
    assert device2_refresh_after_global.json()["error_code"] == "session_not_found"

    # 6. Password recovery + PUT /auth/v1/user updates password cleanly.
    rec = client.post(
        "/auth/v1/recover?redirect_to=travelpartner%3A%2F%2Fauth%2Fcallback",
        headers=headers,
        json={"email": "traveler@example.com"},
    )
    assert rec.status_code == 200
    callback_url = state.last_recovery_callbacks["traveler@example.com"]
    assert callback_url.startswith("travelpartner://auth/callback#access_token=")
    rec_token = callback_url.split("access_token=", 1)[1].split("&", 1)[0]

    upd = client.put(
        "/auth/v1/user",
        headers={**headers, "Authorization": f"Bearer {rec_token}"},
        json={"password": "NewStrongPassword!456"},
    )
    assert upd.status_code == 200
    assert (
        client.post(
            "/auth/v1/token?grant_type=password",
            headers=headers,
            json={"email": "traveler@example.com", "password": "StrongPassword!123"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/auth/v1/token?grant_type=password",
            headers=headers,
            json={"email": "traveler@example.com", "password": "NewStrongPassword!456"},
        ).status_code
        == 200
    )
