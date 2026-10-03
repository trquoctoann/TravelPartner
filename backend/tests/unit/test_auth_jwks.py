from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from travel_partner.core.auth import (
    AuthorizationRequest,
    DenyByDefaultAuthorizer,
    Principal,
    UnconfiguredTokenVerifier,
    require_authorized,
)
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.platform.identity.jwks import JwksTokenVerifier

ISSUER = "https://auth.travelpartner.example"
AUDIENCE = ("travel-partner-api",)
JWKS_URL = "https://auth.travelpartner.example/.well-known/jwks.json"


def _make_rsa_keypair(kid: str) -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private_key, jwk_dict


def _make_ec_keypair(kid: str) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = json.loads(ECAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return private_key, jwk_dict


def _sign_jwt(
    private_key: Any,
    *,
    alg: str,
    kid: str | None,
    claims: dict[str, Any],
    extra_headers: dict[str, Any] | None = None,
) -> str:
    headers: dict[str, Any] = {}
    if kid is not None:
        headers["kid"] = kid
    if extra_headers:
        headers.update(extra_headers)
    return jwt.encode(claims, private_key, algorithm=alg, headers=headers or None)


def _base_claims(now: datetime, **overrides: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "sub": "user-subject-001",
        "aud": AUDIENCE[0],
        "exp": int((now + timedelta(minutes=10)).timestamp()),
        "nbf": int(now.timestamp()),
        "scope": "trips:read vault:read",
        "jti": "tok-abc-123",
    }
    claims.update(overrides)
    return claims


async def test_verify_valid_rs256_and_es256_tokens_with_cache_hit() -> None:
    now = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    rsa_priv, rsa_jwk = _make_rsa_keypair("rsa-1")
    ec_priv, ec_jwk = _make_ec_keypair("ec-1")

    fetch_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        assert str(request.url) == JWKS_URL
        fetch_count += 1
        return httpx.Response(200, json={"keys": [rsa_jwk, ec_jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256", "RS256"),
        )
        rsa_token = _sign_jwt(rsa_priv, alg="RS256", kid="rsa-1", claims=_base_claims(now))
        ec_token = _sign_jwt(
            ec_priv,
            alg="ES256",
            kid="ec-1",
            claims=_base_claims(now, sub="user-ec-002", scope=None, scp=["profile:read"]),
        )

        p1 = await verifier.verify(rsa_token)
        p2 = await verifier.verify(ec_token)

    assert fetch_count == 1
    assert p1 == Principal(
        issuer=ISSUER,
        subject="user-subject-001",
        scopes=frozenset({"trips:read", "vault:read"}),
        token_id="tok-abc-123",
    )
    assert p1.external_identity == f"{ISSUER}|user-subject-001"
    assert p2.subject == "user-ec-002"
    assert p2.scopes == frozenset({"profile:read"})


async def test_rejects_invalid_algs_claims_and_header_injection() -> None:
    now = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    rsa_priv, rsa_jwk = _make_rsa_keypair("rsa-1")
    other_rsa_priv, _ = _make_rsa_keypair("rsa-1")
    ec_priv, ec_jwk = _make_ec_keypair("ec-1")

    requested_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, json={"keys": [rsa_jwk, ec_jwk]})

    def _unsigned_token(claims: dict[str, Any]) -> str:
        header_b64 = (
            base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": "rsa-1"}).encode())
            .rstrip(b"=")
            .decode()
        )
        payload_b64 = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
        return f"{header_b64}.{payload_b64}."

    bad_tokens = [
        _unsigned_token(_base_claims(now)),
        jwt.encode(
            _base_claims(now),
            "symmetric-secret-key-at-least-32-bytes!",
            algorithm="HS256",
            headers={"kid": "rsa-1"},
        ),
        # Valid ES256 signature rejected when verifier only allows RS256.
        _sign_jwt(ec_priv, alg="ES256", kid="ec-1", claims=_base_claims(now)),
        # Signed by another key claiming rsa-1 kid.
        _sign_jwt(other_rsa_priv, alg="RS256", kid="rsa-1", claims=_base_claims(now)),
        # Wrong issuer.
        _sign_jwt(
            rsa_priv,
            alg="RS256",
            kid="rsa-1",
            claims=_base_claims(now, iss="https://evil.example"),
        ),
        # Wrong audience.
        _sign_jwt(
            rsa_priv,
            alg="RS256",
            kid="rsa-1",
            claims=_base_claims(now, aud="other-service"),
        ),
        # Missing kid.
        _sign_jwt(rsa_priv, alg="RS256", kid=None, claims=_base_claims(now)),
        # Blank sub.
        _sign_jwt(rsa_priv, alg="RS256", kid="rsa-1", claims=_base_claims(now, sub="   ")),
        # Header-injected jku / x5u must never be fetched.
        _sign_jwt(
            rsa_priv,
            alg="RS256",
            kid="rsa-1",
            claims=_base_claims(now),
            extra_headers={"jku": "https://attacker.example/jwks.json"},
        ),
        _sign_jwt(
            rsa_priv,
            alg="RS256",
            kid="rsa-1",
            claims=_base_claims(now),
            extra_headers={"x5u": "https://attacker.example/cert.pem"},
        ),
    ]

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("RS256",),
        )
        for token in bad_tokens:
            with pytest.raises(AppError) as exc_info:
                await verifier.verify(token)
            assert exc_info.value.code == ErrorCode.UNAUTHENTICATED
            assert exc_info.value.headers is not None
            assert "Bearer" in exc_info.value.headers["WWW-Authenticate"]

    assert all(url == JWKS_URL for url in requested_urls)


async def test_exp_and_nbf_honors_configured_clock_skew() -> None:
    now = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, ec_jwk = _make_ec_keypair("ec-1")

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"keys": [ec_jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256",),
            clock_skew_seconds=30,
        )
        token = _sign_jwt(
            ec_priv,
            alg="ES256",
            kid="ec-1",
            claims=_base_claims(
                now,
                nbf=int((now + timedelta(seconds=25)).timestamp()),
                exp=int((now + timedelta(seconds=60)).timestamp()),
            ),
        )
        # nbf is 25s ahead, within 30s skew -> valid.
        principal = await verifier.verify(token)
        assert principal.subject == "user-subject-001"

        # nbf 35s ahead exceeds 30s skew -> rejected.
        too_early = _sign_jwt(
            ec_priv,
            alg="ES256",
            kid="ec-1",
            claims=_base_claims(now, nbf=int((now + timedelta(seconds=35)).timestamp())),
        )
        with pytest.raises(AppError) as early_exc:
            await verifier.verify(too_early)
        assert early_exc.value.code == ErrorCode.UNAUTHENTICATED

        # Advance 89s (29s past exp, within 30s skew) -> still accepted.
        clock.advance(timedelta(seconds=89))
        await verifier.verify(token)

        # Advance 2s more (31s past exp) -> expired.
        clock.advance(timedelta(seconds=2))
        with pytest.raises(AppError) as exp_exc:
            await verifier.verify(token)
        assert exp_exc.value.code == ErrorCode.UNAUTHENTICATED


async def test_jwks_key_rotation_and_unknown_kid_cooldown_bounds_refresh() -> None:
    now = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    k1_priv, k1_jwk = _make_ec_keypair("ec-1")
    k2_priv, k2_jwk = _make_ec_keypair("ec-2")

    current_keys: list[dict[str, Any]] = [k1_jwk]
    fetch_count = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        return httpx.Response(200, json={"keys": list(current_keys)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256",),
            jwks_ttl_seconds=300,
            jwks_refresh_cooldown_seconds=30,
        )
        t1 = _sign_jwt(k1_priv, alg="ES256", kid="ec-1", claims=_base_claims(now))
        await verifier.verify(t1)
        assert fetch_count == 1

        # Unknown kid storm within 30s cooldown must not trigger repeated JWKS fetches.
        unknown_token = _sign_jwt(k2_priv, alg="ES256", kid="unknown-kid", claims=_base_claims(now))
        for _ in range(5):
            with pytest.raises(AppError) as exc_info:
                await verifier.verify(unknown_token)
            assert exc_info.value.code == ErrorCode.UNAUTHENTICATED
        assert fetch_count == 1

        # Rotate JWKS to include ec-2 and advance past cooldown -> refreshes once and succeeds.
        current_keys.append(k2_jwk)
        clock.advance(timedelta(seconds=31))
        t2 = _sign_jwt(k2_priv, alg="ES256", kid="ec-2", claims=_base_claims(now))
        principal = await verifier.verify(t2)
        assert principal.subject == "user-subject-001"
        assert fetch_count == 2

        # Another unknown kid right after refresh is blocked by cooldown.
        with pytest.raises(AppError) as cooldown_exc:
            await verifier.verify(unknown_token)
        assert cooldown_exc.value.code == ErrorCode.UNAUTHENTICATED
        assert fetch_count == 2

        # Advancing past TTL refreshes cache cleanly.
        clock.advance(timedelta(seconds=301))
        t2_later = _sign_jwt(
            k2_priv,
            alg="ES256",
            kid="ec-2",
            claims=_base_claims(clock.now()),
        )
        await verifier.verify(t2_later)
        assert fetch_count == 3


async def test_jwks_provider_failure_maps_to_503_distinct_from_401() -> None:
    now = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, _ = _make_ec_keypair("ec-1")
    token = _sign_jwt(ec_priv, alg="ES256", kid="ec-1", claims=_base_claims(now))

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("JWKS upstream timeout", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_timeout_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256",),
        )
        with pytest.raises(AppError) as timeout_exc:
            await verifier.verify(token)
        assert timeout_exc.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
        assert JWKS_URL not in timeout_exc.value.detail

    def _error_500_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="internal secret upstream stack")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_error_500_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256",),
        )
        with pytest.raises(AppError) as status_exc:
            await verifier.verify(token)
        assert status_exc.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
        assert "internal secret" not in status_exc.value.detail


async def test_unconfigured_verifier_and_deny_by_default_authorizer() -> None:
    verifier = UnconfiguredTokenVerifier()
    with pytest.raises(AppError) as auth_exc:
        await verifier.verify("any-token")
    assert auth_exc.value.code == ErrorCode.AUTH_NOT_CONFIGURED

    authorizer = DenyByDefaultAuthorizer()
    request = AuthorizationRequest(
        principal=Principal(issuer=ISSUER, subject="user-1"),
        action="trip:read",
        resource_type="trip",
        resource_id="trip-123",
    )
    decision = await authorizer.authorize(request)
    assert decision.allowed is False

    with pytest.raises(AppError) as forbid_exc:
        await require_authorized(authorizer, request)
    assert forbid_exc.value.code == ErrorCode.FORBIDDEN


async def test_failed_cold_and_expired_jwks_fetches_apply_bounded_backoff() -> None:
    now = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, ec_jwk = _make_ec_keypair("ec-1")
    token = _sign_jwt(ec_priv, alg="ES256", kid="ec-1", claims=_base_claims(now))

    upstream_status = 500
    fetch_count = 0

    def _handler(_request: httpx.Request) -> httpx.Response:
        nonlocal fetch_count
        fetch_count += 1
        if upstream_status != 200:
            return httpx.Response(upstream_status, text="upstream failure")
        return httpx.Response(200, json={"keys": [ec_jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256",),
            jwks_ttl_seconds=300,
            jwks_refresh_cooldown_seconds=30,
        )

        # Cold cache outage: 5 requests at the same clock instant trigger only 1 upstream fetch.
        for _ in range(5):
            with pytest.raises(AppError) as exc_info:
                await verifier.verify(token)
            assert exc_info.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
        assert fetch_count == 1

        # After cooldown elapses and provider recovers, verification succeeds cleanly.
        upstream_status = 200
        clock.advance(timedelta(seconds=31))
        principal = await verifier.verify(token)
        assert principal.subject == "user-subject-001"
        assert fetch_count == 2

        # Expired cache outage: 5 requests at the same instant trigger only 1 retry fetch.
        upstream_status = 500
        clock.advance(timedelta(seconds=301))
        later_token = _sign_jwt(
            ec_priv,
            alg="ES256",
            kid="ec-1",
            claims=_base_claims(clock.now()),
        )
        for _ in range(5):
            with pytest.raises(AppError) as exc_info:
                await verifier.verify(later_token)
            assert exc_info.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
        assert fetch_count == 3


async def test_non_finite_and_overflowing_token_dates_fail_with_401() -> None:
    now = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, ec_jwk = _make_ec_keypair("ec-1")

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"keys": [ec_jwk]})

    bad_date_payloads = [
        _base_claims(now, exp=float("nan")),
        _base_claims(now, exp=float("inf")),
        _base_claims(now, exp=float("-inf")),
        _base_claims(now, nbf=float("nan")),
        _base_claims(now, nbf=float("inf")),
        _base_claims(now, exp=10**400),
        _base_claims(now, nbf=10**400),
        _base_claims(now, exp=True),
        _base_claims(now, nbf=False),
    ]

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256",),
        )
        for claims in bad_date_payloads:
            signed_token = _sign_jwt(ec_priv, alg="ES256", kid="ec-1", claims=claims)
            with pytest.raises(AppError) as exc_info:
                await verifier.verify(signed_token)
            assert exc_info.value.code == ErrorCode.UNAUTHENTICATED


async def test_whitespace_padded_subject_is_rejected_without_merging_identities() -> None:
    now = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, ec_jwk = _make_ec_keypair("ec-1")

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"keys": [ec_jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256",),
        )
        canonical = _sign_jwt(
            ec_priv,
            alg="ES256",
            kid="ec-1",
            claims=_base_claims(now, sub="subject-1"),
        )
        principal = await verifier.verify(canonical)
        assert principal.subject == "subject-1"

        for noncanonical_sub in (" subject-1 ", "subject-1 ", " subject-1", "\tsubject-1"):
            bad_token = _sign_jwt(
                ec_priv,
                alg="ES256",
                kid="ec-1",
                claims=_base_claims(now, sub=noncanonical_sub),
            )
            with pytest.raises(AppError) as exc_info:
                await verifier.verify(bad_token)
            assert exc_info.value.code == ErrorCode.UNAUTHENTICATED
