from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from travel_partner.api.errors import build_problem_details
from travel_partner.bootstrap.config import SettingsValidationError, load_app_settings
from travel_partner.core.auth import (
    AuthorizationRequest,
    DenyByDefaultAuthorizer,
    Principal,
    derive_external_identity_hash,
    derive_external_session_hash,
)
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.domain.policies import (
    R1_DOMAIN_SCOPES,
    R1PolicyAuthorizer,
    resolve_effective_scopes,
)
from travel_partner.modules.accounts.domain.validators import (
    SUPPORTED_CURRENCIES_V1,
    validate_device_id,
    validate_device_label,
    validate_display_name,
    validate_iana_timezone,
    validate_preferred_currency,
    validate_preferred_locale,
)
from travel_partner.platform.identity.jwks import JwksTokenVerifier

ISSUER = "https://project.supabase.co/auth/v1"
AUDIENCE = ("authenticated",)
JWKS_URL = "https://project.supabase.co/auth/v1/.well-known/jwks.json"


def _make_ec_keypair(kid: str) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_dict = json.loads(ECAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return private_key, jwk_dict


def _make_rsa_keypair(kid: str) -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private_key, jwk_dict


def test_account_domain_validators_enforce_unicode_currency_iana_tz_and_locale() -> None:
    assert validate_display_name("  Nguyễn Minh Tuấn ✈️  ") == "Nguyễn Minh Tuấn ✈️"
    assert validate_device_label("  Redmi Note 13 Pro+ 東京  ") == "Redmi Note 13 Pro+ 東京"
    assert validate_device_id("android-redmi_13:v1.0") == "android-redmi_13:v1.0"
    assert validate_preferred_locale("en") == "en"

    for currency in sorted(SUPPORTED_CURRENCIES_V1):
        assert validate_preferred_currency(currency) == currency

    for tz in ("UTC", "Asia/Ho_Chi_Minh", "Asia/Tokyo", "America/New_York", "Europe/London"):
        assert validate_iana_timezone(tz) == tz

    for bad_name in ("", "   ", "a" * 121, "bad\nname", "bad\x00name"):
        with pytest.raises(AppError) as exc_info:
            validate_display_name(bad_name)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    for bad_label in ("", "   ", "b" * 121, "tab\tlabel"):
        with pytest.raises(AppError) as exc_info:
            validate_device_label(bad_label)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    for bad_device in ("", "has space", "a" * 129, "bad/slash"):
        with pytest.raises(AppError) as exc_info:
            validate_device_id(bad_device)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    for bad_currency in ("usd", "ZZZ", "BTC", "US", ""):
        with pytest.raises(AppError) as exc_info:
            validate_preferred_currency(bad_currency)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    for bad_tz in ("UTC+7", "+07:00", "EST", "PST", "GMT", "Etc/GMT+7", "Asia/Ho_Chi_Minh ", ""):
        with pytest.raises(AppError) as exc_info:
            validate_iana_timezone(bad_tz)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    for bad_locale in ("vi", "en-US", "EN", ""):
        with pytest.raises(AppError) as exc_info:
            validate_preferred_locale(bad_locale)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


def test_derive_external_session_hash_format_and_domain_separation() -> None:
    sid_hash = derive_external_session_hash(ISSUER, "sess-uuid-123")
    id_hash = derive_external_identity_hash(ISSUER, "sess-uuid-123")
    assert re.fullmatch(r"^sid:sha256:[0-9a-f]{64}$", sid_hash)
    assert len(sid_hash) == 75
    assert sid_hash != id_hash
    assert sid_hash != derive_external_session_hash(
        "https://other.example/auth/v1", "sess-uuid-123"
    )

    with pytest.raises(ValueError, match="session_id"):
        derive_external_session_hash(ISSUER, " padded ")
    with pytest.raises(ValueError, match="session_id"):
        derive_external_session_hash(ISSUER, "bad\nsid")


def test_resolve_effective_scopes_policy_matrix() -> None:
    # Rule 1: Explicit R1 domain scopes win strictly even alongside authenticated/openid.
    narrowed = Principal(
        issuer=ISSUER,
        subject="sub-1",
        scopes=frozenset({"trips:read", "openid"}),
        token_role="authenticated",
    )
    assert resolve_effective_scopes(narrowed) == frozenset({"trips:read"})

    # Rule 2a: Ordinary Supabase Auth user JWT (role="authenticated", no explicit R1 scopes).
    supa_user = Principal(
        issuer=ISSUER,
        subject="sub-2",
        scopes=frozenset(),
        token_role="authenticated",
    )
    assert resolve_effective_scopes(supa_user) == R1_DOMAIN_SCOPES

    # Rule 2b: Portable OIDC user JWT with openid scope.
    oidc_user = Principal(
        issuer=ISSUER,
        subject="sub-3",
        scopes=frozenset({"openid", "profile"}),
        token_role=None,
    )
    assert resolve_effective_scopes(oidc_user) == R1_DOMAIN_SCOPES

    # Rule 3: Fail closed for empty scopes, anon role, or unrecognized scopes.
    for denied in (
        Principal(issuer=ISSUER, subject="anon-1", scopes=frozenset(), token_role="anon"),
        Principal(issuer=ISSUER, subject="empty-1", scopes=frozenset(), token_role=None),
        Principal(issuer=ISSUER, subject="m2m-1", scopes=frozenset({"metrics:read"})),
    ):
        assert resolve_effective_scopes(denied) == frozenset()


async def test_r1_policy_authorizer_enforces_scopes_ownership_and_deny_by_default() -> None:
    authorizer = R1PolicyAuthorizer()
    assert isinstance(authorizer, DenyByDefaultAuthorizer)

    owner_id = "11111111-1111-4111-8111-111111111111"
    other_id = "22222222-2222-4222-8222-222222222222"

    owner = Principal(
        issuer=ISSUER,
        subject="sub-owner",
        token_role="authenticated",
        internal_account_id=owner_id,
    )
    read_only = Principal(
        issuer=ISSUER,
        subject="sub-ro",
        scopes=frozenset({"account:read"}),
        token_role="authenticated",
        internal_account_id=owner_id,
    )
    anon = Principal(issuer=ISSUER, subject="sub-anon", token_role="anon")

    assert (
        await authorizer.authorize(
            AuthorizationRequest(
                principal=owner, action="account.bootstrap", resource_type="account"
            )
        )
    ).allowed is True
    assert (
        await authorizer.authorize(
            AuthorizationRequest(
                principal=owner,
                action="account.read",
                resource_type="account",
                owner_account_id=owner_id,
            )
        )
    ).allowed is True
    assert (
        await authorizer.authorize(
            AuthorizationRequest(
                principal=owner,
                action="account.read",
                resource_type="account",
                owner_account_id=other_id,
            )
        )
    ).allowed is False
    assert (
        await authorizer.authorize(
            AuthorizationRequest(
                principal=read_only,
                action="account.update",
                resource_type="account",
                owner_account_id=owner_id,
            )
        )
    ).allowed is False
    assert (
        await authorizer.authorize(
            AuthorizationRequest(
                principal=anon, action="account.bootstrap", resource_type="account"
            )
        )
    ).allowed is False
    assert (
        await authorizer.authorize(
            AuthorizationRequest(
                principal=owner,
                action="unregistered.action",
                resource_type="unknown",
                owner_account_id=owner_id,
            )
        )
    ).allowed is False


async def test_jwks_verifier_extracts_supabase_claims_and_enforces_bounded_expiry() -> None:
    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, ec_jwk = _make_ec_keypair("supa-es256")
    rsa_priv, rsa_jwk = _make_rsa_keypair("supa-rs256")
    rogue_priv, _ = _make_ec_keypair("rogue-key")

    def _handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == JWKS_URL
        return httpx.Response(200, json={"keys": [ec_jwk, rsa_jwk]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        verifier = JwksTokenVerifier(
            http_client=client,
            clock=clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("ES256", "RS256"),
            session_id_claims=("session_id", "sid"),
        )

        # Ordinary Supabase Auth ES256 JWT carrying session_id, iat, and role="authenticated".
        iat_dt = now - timedelta(minutes=5)
        supa_jwt = jwt.encode(
            {
                "iss": ISSUER,
                "sub": "user-uuid-alpha",
                "aud": "authenticated",
                "role": "authenticated",
                "session_id": "supa-sess-001",
                "iat": int(iat_dt.timestamp()),
                "exp": int((now + timedelta(minutes=55)).timestamp()),
            },
            ec_priv,
            algorithm="ES256",
            headers={"kid": "supa-es256"},
        )
        p_supa = await verifier.verify(supa_jwt)
        assert p_supa.session_id == "supa-sess-001"
        assert p_supa.issued_at == iat_dt
        assert p_supa.token_role == "authenticated"

        # Portable RS256 OIDC JWT using fallback `sid` claim.
        oidc_jwt = jwt.encode(
            {
                "iss": ISSUER,
                "sub": "user-uuid-bravo",
                "aud": "authenticated",
                "scope": "openid",
                "sid": "oidc-sid-002",
                "iat": int(iat_dt.timestamp()),
                "exp": int((now + timedelta(minutes=10)).timestamp()),
            },
            rsa_priv,
            algorithm="RS256",
            headers={"kid": "supa-rs256"},
        )
        p_oidc = await verifier.verify(oidc_jwt)
        assert p_oidc.session_id == "oidc-sid-002"
        assert p_oidc.issued_at == iat_dt
        assert p_oidc.token_role is None

        # Explicitly present malformed primary `session_id` must not silently fall back to `sid`.
        malformed_sid_jwt = jwt.encode(
            {
                "iss": ISSUER,
                "sub": "user-uuid-charlie",
                "aud": "authenticated",
                "session_id": "  padded  ",
                "sid": "fallback-should-not-win",
                "iat": int(iat_dt.timestamp()),
                "exp": int((now + timedelta(minutes=10)).timestamp()),
            },
            ec_priv,
            algorithm="ES256",
            headers={"kid": "supa-es256"},
        )
        p_malformed = await verifier.verify(malformed_sid_jwt)
        assert p_malformed.session_id is None

        # Expired signed JWT (10 days ago): rejected by normal verify(), accepted within 180d grace.
        expired_10d = jwt.encode(
            {
                "iss": ISSUER,
                "sub": "user-uuid-alpha",
                "aud": "authenticated",
                "role": "authenticated",
                "session_id": "supa-sess-001",
                "iat": int((now - timedelta(days=10, hours=1)).timestamp()),
                "exp": int((now - timedelta(days=10)).timestamp()),
            },
            ec_priv,
            algorithm="ES256",
            headers={"kid": "supa-es256"},
        )
        with pytest.raises(AppError) as exc_normal:
            await verifier.verify(expired_10d)
        assert exc_normal.value.code == ErrorCode.UNAUTHENTICATED

        p_expired_ok = await verifier.verify(
            expired_10d,
            allow_expired_within_seconds=180 * 86400,
        )
        assert p_expired_ok.subject == "user-uuid-alpha"
        assert p_expired_ok.session_id == "supa-sess-001"

        # Expired > 180 days + clock skew: rejected even with 180d grace window.
        expired_181d = jwt.encode(
            {
                "iss": ISSUER,
                "sub": "user-uuid-alpha",
                "aud": "authenticated",
                "session_id": "supa-sess-001",
                "iat": int((now - timedelta(days=182)).timestamp()),
                "exp": int((now - timedelta(days=181)).timestamp()),
            },
            ec_priv,
            algorithm="ES256",
            headers={"kid": "supa-es256"},
        )
        with pytest.raises(AppError) as exc_too_old:
            await verifier.verify_allowing_expired(
                expired_181d,
                max_expired_seconds=180 * 86400,
            )
        assert exc_too_old.value.code == ErrorCode.UNAUTHENTICATED

        # Tampered signature on an expired token MUST still fail closed with UNAUTHENTICATED.
        tampered_expired = jwt.encode(
            {
                "iss": ISSUER,
                "sub": "user-uuid-alpha",
                "aud": "authenticated",
                "session_id": "supa-sess-001",
                "iat": int((now - timedelta(hours=2)).timestamp()),
                "exp": int((now - timedelta(hours=1)).timestamp()),
            },
            rogue_priv,
            algorithm="ES256",
            headers={"kid": "supa-es256"},
        )
        with pytest.raises(AppError) as exc_tampered:
            await verifier.verify_allowing_expired(
                tampered_expired,
                max_expired_seconds=180 * 86400,
            )
        assert exc_tampered.value.code == ErrorCode.UNAUTHENTICATED

        with pytest.raises(ValueError, match="non-negative integer"):
            await verifier.verify(supa_jwt, allow_expired_within_seconds=-1)


def test_auth_session_id_claims_settings_and_problem_extensions_allowlist() -> None:
    default_settings = load_app_settings(env_file=None)
    assert default_settings.auth_session_id_claims == ("session_id", "sid")
    assert default_settings.redacted_summary()["auth_session_id_claims"] == ["session_id", "sid"]

    custom = load_app_settings(env_file=None, auth_session_id_claims="sid,custom_sid")
    assert custom.auth_session_id_claims == ("sid", "custom_sid")

    with pytest.raises(SettingsValidationError, match="TP_AUTH_SESSION_ID_CLAIMS"):
        load_app_settings(env_file=None, auth_session_id_claims=())

    with pytest.raises(SettingsValidationError, match="TP_AUTH_SESSION_ID_CLAIMS"):
        load_app_settings(env_file=None, auth_session_id_claims=("bad claim",))

    # Disallowed RFC 9457 extension keys fail closed loudly.
    with pytest.raises(ValueError, match="Unsupported RFC 9457 problem extension"):
        AppError(
            code=ErrorCode.SESSION_REVOKED,
            detail="Revoked.",
            extensions={"raw_jwt": "eyJ.secret.sig"},
        )

    problem = build_problem_details(
        code=ErrorCode.SESSION_REVOKED,
        detail="This authentication session has been revoked.",
        request_id="req-1",
        extensions={"session_revoked": True},
    )
    assert problem.status == 401
    assert problem.model_dump(mode="json", exclude_none=True)["session_revoked"] is True

    sync_410 = build_problem_details(
        code=ErrorCode.SYNC_CURSOR_EXPIRED,
        detail="Sync cursor expired.",
        request_id="req-2",
        extensions={
            "min_retained_cursor": "10:5",
            "resync_required": True,
            "entitlement_events": [],
            "next_control_cursor": "10:1",
        },
    )
    assert sync_410.status == 410
    assert sync_410.resync_required is True

    sync_426 = build_problem_details(
        code=ErrorCode.SYNC_PROTOCOL_UNSUPPORTED,
        detail="Upgrade required.",
        request_id="req-3",
        extensions={"supported_versions": [1]},
    )
    assert sync_426.status == 426
    assert sync_426.supported_versions == [1]
