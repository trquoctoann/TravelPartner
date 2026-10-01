from __future__ import annotations

import base64
import io
import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.auth import AuthorizationRequest, DenyByDefaultAuthorizer, Principal
from travel_partner.core.clock import FixedClock
from travel_partner.platform.observability import JsonLogFormatter


class _ControlledJwksServer:
    """In-process HTTP server exposing a mutable JWKS document for controlled auth tests."""

    def __init__(self, initial_keys: list[dict[str, Any]]) -> None:
        self.keys: list[dict[str, Any]] = list(initial_keys)
        self.status_code: int = 200
        self.request_count: int = 0
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._build_handler())
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def issuer(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def jwks_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/.well-known/jwks.json"

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                with parent._lock:
                    parent.request_count += 1
                    code = parent.status_code
                    body = json.dumps({"keys": parent.keys}).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                _ = (format, args)

        return Handler

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


@contextmanager
def _running_jwks(initial_keys: list[dict[str, Any]]) -> Iterator[_ControlledJwksServer]:
    server = _ControlledJwksServer(initial_keys)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _make_rsa(kid: str) -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_jwk = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return priv, pub_jwk


def _make_ec(kid: str) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_jwk = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub_jwk.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return priv, pub_jwk


async def test_me_fails_closed_when_auth_is_disabled() -> None:
    app = create_app(load_app_settings(env_file=None, auth_enabled=False))

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        no_header = await client.get("/api/v1/me")
        with_header = await client.get(
            "/api/v1/me",
            headers={"Authorization": "Bearer fake-local-token-should-never-pass"},
        )

    for response in (no_header, with_header):
        assert response.status_code == 503
        assert response.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        assert response.json()["code"] == "AUTH_NOT_CONFIGURED"
        assert "fake-local-token" not in response.text


async def test_me_verifies_live_controlled_jwks_tokens_rotation_and_outage() -> None:
    now = datetime(2026, 10, 13, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    rsa_priv, rsa_jwk = _make_rsa("rsa-k1")
    ec_priv, ec_jwk = _make_ec("ec-k2")

    with _running_jwks([rsa_jwk]) as jwks_server:
        settings = load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=jwks_server.issuer,
            auth_audience=("travel-partner-api",),
            auth_jwks_url=jwks_server.jwks_url,
            auth_algorithms=(AuthAlgorithm.RS256, AuthAlgorithm.ES256),
            auth_jwks_ttl_seconds=300,
            auth_jwks_refresh_cooldown_seconds=30,
        )
        app = create_app(settings, clock=clock)

        stream = io.StringIO()
        logger = logging.getLogger("travel_partner")
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))
        logger.addHandler(handler)
        try:
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                # Default runtime authorizer must be deny-by-default.
                assert isinstance(app.state.authorizer, DenyByDefaultAuthorizer)
                decision = await app.state.authorizer.authorize(
                    AuthorizationRequest(
                        principal=Principal(issuer=jwks_server.issuer, subject="sub-1"),
                        action="trip:read",
                        resource_type="trip",
                    )
                )
                assert decision.allowed is False

                # Missing or malformed Authorization header returns 401 with WWW-Authenticate.
                r_missing = await client.get("/api/v1/me")
                assert r_missing.status_code == 401
                assert r_missing.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
                assert "Bearer" in r_missing.headers.get("www-authenticate", "")
                assert r_missing.json()["code"] == "UNAUTHENTICATED"

                r_basic = await client.get(
                    "/api/v1/me",
                    headers={"Authorization": "Basic dXNlcjpwYXNz"},
                )
                assert r_basic.status_code == 401
                assert "Bearer" in r_basic.headers.get("www-authenticate", "")

                # Valid RS256 token succeeds via controlled HTTP JWKS fetch.
                valid_token = jwt.encode(
                    {
                        "iss": jwks_server.issuer,
                        "sub": "ext-user-42",
                        "aud": "travel-partner-api",
                        "exp": int((now + timedelta(minutes=15)).timestamp()),
                        "scope": "vault:read trips:write",
                    },
                    rsa_priv,
                    algorithm="RS256",
                    headers={"kid": "rsa-k1"},
                )
                r_ok = await client.get(
                    "/api/v1/me",
                    headers={"Authorization": f"Bearer {valid_token}"},
                )
                assert r_ok.status_code == 200
                assert r_ok.json() == {
                    "issuer": jwks_server.issuer,
                    "subject": "ext-user-42",
                    "scopes": ["trips:write", "vault:read"],
                }
                assert r_ok.headers["x-request-id"]

                # Unsigned and wrong-issuer tokens fail with 401 and never echo raw token.
                header_b64 = (
                    base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": "rsa-k1"}).encode())
                    .rstrip(b"=")
                    .decode()
                )
                payload_b64 = (
                    base64.urlsafe_b64encode(
                        json.dumps(
                            {
                                "iss": jwks_server.issuer,
                                "sub": "forged",
                                "aud": "travel-partner-api",
                                "exp": int((now + timedelta(minutes=15)).timestamp()),
                            }
                        ).encode()
                    )
                    .rstrip(b"=")
                    .decode()
                )
                unsigned_jwt = f"{header_b64}.{payload_b64}."
                r_unsigned = await client.get(
                    "/api/v1/me",
                    headers={"Authorization": f"Bearer {unsigned_jwt}"},
                )
                assert r_unsigned.status_code == 401
                assert unsigned_jwt not in r_unsigned.text

                wrong_iss_jwt = jwt.encode(
                    {
                        "iss": "https://untrusted-issuer.example",
                        "sub": "ext-user-42",
                        "aud": "travel-partner-api",
                        "exp": int((now + timedelta(minutes=15)).timestamp()),
                    },
                    rsa_priv,
                    algorithm="RS256",
                    headers={"kid": "rsa-k1"},
                )
                r_wrong_iss = await client.get(
                    "/api/v1/me",
                    headers={"Authorization": f"Bearer {wrong_iss_jwt}"},
                )
                assert r_wrong_iss.status_code == 401
                assert wrong_iss_jwt not in r_wrong_iss.text

                # Key rotation: publish ec-k2, advance past cooldown -> verified 200.
                jwks_server.keys.append(ec_jwk)
                clock.advance(timedelta(seconds=31))
                rotated_token = jwt.encode(
                    {
                        "iss": jwks_server.issuer,
                        "sub": "ext-user-rotated",
                        "aud": "travel-partner-api",
                        "exp": int((clock.now() + timedelta(minutes=15)).timestamp()),
                    },
                    ec_priv,
                    algorithm="ES256",
                    headers={"kid": "ec-k2"},
                )
                r_rotated = await client.get(
                    "/api/v1/me",
                    headers={"Authorization": f"Bearer {rotated_token}"},
                )
                assert r_rotated.status_code == 200
                assert r_rotated.json()["subject"] == "ext-user-rotated"

                # JWKS outage on TTL expiry maps to 503 DEPENDENCY_UNAVAILABLE (not 401).
                jwks_server.status_code = 500
                clock.advance(timedelta(seconds=301))
                later_token = jwt.encode(
                    {
                        "iss": jwks_server.issuer,
                        "sub": "ext-user-rotated",
                        "aud": "travel-partner-api",
                        "exp": int((clock.now() + timedelta(minutes=15)).timestamp()),
                    },
                    ec_priv,
                    algorithm="ES256",
                    headers={"kid": "ec-k2"},
                )
                r_outage = await client.get(
                    "/api/v1/me",
                    headers={"Authorization": f"Bearer {later_token}"},
                )
                assert r_outage.status_code == 503
                assert r_outage.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
                assert r_outage.json()["code"] == "DEPENDENCY_UNAVAILABLE"
                assert jwks_server.jwks_url not in r_outage.text
        finally:
            logger.removeHandler(handler)

        log_output = stream.getvalue()
        assert valid_token not in log_output
        assert unsigned_jwt not in log_output
        assert wrong_iss_jwt not in log_output
        assert rotated_token not in log_output
