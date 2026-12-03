from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from tests.integration.spike_android_closure.closure_server_runner import (
    attach_closure_vault_and_telemetry,
    validate_closure_database_targets,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings
from travel_partner.core.clock import FixedClock
from travel_partner.platform.identity.jwks import JwksTokenVerifier

ISSUER = "https://auth.closure-wiring.travelpartner.test"
AUDIENCE = ("travel-partner-api",)
JWKS_URL = "https://auth.closure-wiring.travelpartner.test/.well-known/jwks.json"

_RSA_PRIV = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_RSA_JWK: dict[str, Any] = {
    **json.loads(RSAAlgorithm.to_jwk(_RSA_PRIV.public_key())),
    "kid": "closure-wiring-1",
    "use": "sig",
    "alg": "RS256",
}


def test_closure_database_guard_rejects_dev_database_name() -> None:
    with pytest.raises(ValueError, match="travel_partner_test"):
        validate_closure_database_targets(
            "postgresql+psycopg://tp_app:secret@127.0.0.1:5432/travel_partner",
            "postgresql+psycopg://tp_migrator:secret@127.0.0.1:5432/travel_partner_test",
        )


async def test_closure_server_mounts_vault_and_tracks_non_admin_request_count(
    tmp_path: Path,
) -> None:
    clock = FixedClock(datetime(2026, 12, 3, 3, 30, tzinfo=UTC))
    jwks_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"keys": [_RSA_JWK]}))
    )
    verifier = JwksTokenVerifier(
        http_client=jwks_http,
        clock=clock,
        issuer=ISSUER,
        audience=AUDIENCE,
        jwks_url=JWKS_URL,
        algorithms=("RS256",),
    )
    settings = load_app_settings(
        env_file=None,
        database_enabled=False,
        auth_enabled=False,
        allowed_hosts=["testserver", "localhost"],
    )
    app = create_app(
        settings=settings,
        token_verifier=verifier,
        http_client_factory=lambda _s: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(404))
        ),
    )
    admin_secret = "closure-admin-secret-01"
    attach_closure_vault_and_telemetry(
        app,
        storage_root=tmp_path / "closure-vault",
        clock=clock,
        admin_secret=admin_secret,
        logger=logging.getLogger("travel_partner.closure.wiring"),
    )

    now = clock.now()
    token_a = jwt.encode(
        {
            "iss": ISSUER,
            "sub": "closure-user-a",
            "aud": AUDIENCE[0],
            "jti": "jti-closure-a",
            "nbf": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
            "scope": "vault:read vault:write",
        },
        _RSA_PRIV,
        algorithm="RS256",
        headers={"kid": "closure-wiring-1"},
    )

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            # Admin endpoint rejects missing/wrong secret and does not increment client counter.
            denied_admin = await client.get("/_spike/admin/request-count")
            assert denied_admin.status_code == 403
            before = await client.get(
                "/_spike/admin/request-count",
                headers={"X-Spike-Admin": admin_secret},
            )
            assert before.status_code == 200
            assert before.json()["client_request_count"] == 0

            # Client API requests (/api/v1/me and Vault upload) increment counter accurately.
            me_res = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {token_a}"})
            assert me_res.status_code == 200

            pdf_bytes = b"%PDF-1.4\n% SYNTH-CLOSURE-PDF\n%%EOF\n"
            up_res = await client.post(
                "/_spike/v1/vault/documents",
                content=pdf_bytes,
                headers={
                    "Authorization": f"Bearer {token_a}",
                    "Content-Type": "application/pdf",
                    "X-Trip-Id": "trip-closure-01",
                    "X-Document-Category": "PASSPORT",
                },
            )
            assert up_res.status_code == 201

            after = await client.get(
                "/_spike/admin/request-count",
                headers={"X-Spike-Admin": admin_secret},
            )
            assert after.status_code == 200
            assert after.json()["client_request_count"] == 2
    finally:
        await jwks_http.aclose()
