"""Live non-production Supabase Auth (GoTrue) + FastAPI smoke runner for R1.0-B6.

Verifies the ordinary first-party Supabase Auth integration end-to-end without provisioning
cloud resources, modifying project settings, or leaking credentials/tokens into stdout or
reports:

  1. Asymmetric JWT signing & live JWKS discovery via production `JwksTokenVerifier`.
  2. Sign-up / email-confirmation behavior (optional dedicated disposable test address).
  3. Password sign-in (`POST /token?grant_type=password`).
  4. FastAPI `POST /api/v1/account/bootstrap` with genuine Supabase-issued access JWT.
  5. Refresh-token flow (`POST /token?grant_type=refresh_token`) preserving `session_id`.
  6. Current-session revocation (`POST /api/v1/account/sessions/current/revoke`) & local logout.
  7. Registered-session listing, global revocation (`revoke-all`), and global logout.
  8. Cross-session refresh rejection after global logout & `/api/v1/account/session-status`.
  9. Naturally-expired JWT verification on `/api/v1/account` & `/api/v1/account/session-status`
     (explicitly `NOT RUN` unless genuine `TP_SMOKE_EXPIRED_JWT` is supplied; never forging claims).
  10. Password recovery redirect configuration (`POST /recover?redirect_to=...`); native deep-link
      callback delivery stays explicitly `PENDING_NATIVE_RUNTIME` until exercised on Android.

Usage:
  uv --project backend run python backend/scripts/run_live_supabase_auth_smoke.py --check-prereqs
  uv --project backend run python backend/scripts/run_live_supabase_auth_smoke.py \
    --output .local/live-supabase-smoke.json
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import httpx
import jwt

from travel_partner.core.clock import SystemUtcClock
from travel_partner.platform.identity.jwks import JwksTokenVerifier

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SUPABASE_PUBLISHABLE_KEY_RE = re.compile(r"^sb_publishable_[A-Za-z0-9._-]{8,}$")
SUPABASE_SECRET_KEY_PREFIX_RE = re.compile(r"^sb_secret_", re.IGNORECASE)
JWT_SHAPE_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")
SENSITIVE_REDACTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    re.compile(r"\bsb_secret_[A-Za-z0-9._-]+\b", re.IGNORECASE),
    re.compile(r"\bsb_publishable_[A-Za-z0-9._-]+\b", re.IGNORECASE),
    re.compile(
        r"(access_token|refresh_token|token_hash|token)=[^&\s\"'<>#]+",
        re.IGNORECASE,
    ),
)

REQUIRED_ENV_VARS: tuple[str, ...] = (
    "TP_SMOKE_AUTH_BASE_URL",
    "TP_SMOKE_AUTH_PUBLISHABLE_KEY",
    "TP_SMOKE_TEST_EMAIL",
    "TP_SMOKE_TEST_PASSWORD",
)


@dataclass(frozen=True, slots=True)
class SmokeConfig:
    auth_base_url: str
    auth_publishable_key: str
    auth_issuer: str
    auth_jwks_url: str
    auth_audience: str
    auth_redirect_url: str
    test_email: str
    test_password: str
    signup_email: str | None = None
    signup_password: str | None = None
    backend_base_url: str | None = None
    expired_jwt: str | None = None
    observed_recovery_link: str | None = None
    allow_local_stub: bool = False
    timeout_seconds: float = 15.0
    recovery_delay_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    status: str  # "PASS" | "FAIL" | "NOT RUN" | "UNVERIFIED"
    detail: str
    transport: str  # "production_verifier_and_backend" | "direct_gotrue_http" | "mixed" | "none"


def redact_sensitive_text(raw: str) -> str:
    """Scrub tokens, keys, and Authorization headers before printing or writing reports."""
    cleaned = raw
    for pattern in SENSITIVE_REDACTION_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


def _decode_jwt_payload_unverified(token: str) -> dict[str, Any] | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    segment = parts[1]
    padded = segment + "=" * ((4 - len(segment) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(decoded.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def inspect_expired_jwt_claim(
    token: str,
    *,
    now_epoch: int | None = None,
    clock_skew_seconds: int = 30,
) -> tuple[bool, int | None, str]:
    """Verify that a supplied expired JWT genuinely has `exp` strictly past now + clock skew."""
    claims = _decode_jwt_payload_unverified(token)
    if claims is None:
        return (False, None, "TP_SMOKE_EXPIRED_JWT is not a structurally valid JWT.")
    raw_exp = claims.get("exp")
    if isinstance(raw_exp, bool) or not isinstance(raw_exp, (int, float)):
        return (False, None, "TP_SMOKE_EXPIRED_JWT is missing a numeric exp claim.")
    current = int(datetime.now(UTC).timestamp()) if now_epoch is None else now_epoch
    seconds_past_expiry = current - int(raw_exp)
    if seconds_past_expiry <= clock_skew_seconds:
        return (
            False,
            seconds_past_expiry,
            (
                f"TP_SMOKE_EXPIRED_JWT is not actually expired "
                f"(exp delta={seconds_past_expiry}s; requires > {clock_skew_seconds}s past expiry)."
            ),
        )
    return (True, seconds_past_expiry, f"exp is {seconds_past_expiry}s in the past")


def extract_recovery_redirect_target(observed_link: str) -> str | None:
    """Extract the redirect target from an emitted recovery email link without returning secrets.

    Rejects bare redirect-URL placeholders (e.g. `travelpartner://auth/callback`) that carry
    neither Supabase `/verify` token parameters nor post-redirect callback credentials.
    """
    trimmed = observed_link.strip()
    if not trimmed:
        return None
    parsed = urlparse(trimmed)
    if not parsed.scheme:
        return None
    query_params = parse_qs(parsed.query)
    redirect_values = query_params.get("redirect_to")
    if redirect_values and redirect_values[0].strip():
        has_verify_token = bool(query_params.get("token") or query_params.get("token_hash"))
        link_type = (query_params.get("type") or [""])[0].strip().lower()
        if not has_verify_token or (link_type and link_type != "recovery"):
            return None
        target = urlparse(redirect_values[0].strip())
        if not target.scheme:
            return None
        return f"{target.scheme}://{target.netloc}{target.path}".rstrip("/")

    fragment_params = parse_qs(parsed.fragment)
    has_callback_material = any(
        fragment_params.get(key) or query_params.get(key)
        for key in ("access_token", "token_hash", "code", "token")
    )
    if not has_callback_material:
        return None
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def validate_public_key_for_smoke(key: str, *, allow_local_stub: bool) -> None:
    """Reject privileged Supabase secret / service_role keys before making any request."""
    trimmed = key.strip()
    if not trimmed:
        raise ValueError("TP_SMOKE_AUTH_PUBLISHABLE_KEY must not be empty.")
    if SUPABASE_SECRET_KEY_PREFIX_RE.match(trimmed):
        raise ValueError("Privileged Supabase secret keys (sb_secret_*) are forbidden.")
    if "service_role" in trimmed.lower():
        raise ValueError("Privileged service_role keys are forbidden.")
    if JWT_SHAPE_RE.match(trimmed):
        payload = _decode_jwt_payload_unverified(trimmed)
        if payload is None or payload.get("role") != "anon":
            raise ValueError(
                "Legacy JWT API key must explicitly carry role='anon' (privileged roles rejected)."
            )
        return
    if SUPABASE_PUBLISHABLE_KEY_RE.match(trimmed):
        return
    if allow_local_stub:
        return
    raise ValueError(
        "TP_SMOKE_AUTH_PUBLISHABLE_KEY must be a public sb_publishable_* key or legacy anon JWT."
    )


def validate_auth_base_url(url: str, *, allow_local_stub: bool) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("TP_SMOKE_AUTH_BASE_URL must be a valid HTTP(S) URL.")
    if parsed.username or parsed.password:
        raise ValueError("TP_SMOKE_AUTH_BASE_URL must not embed credentials.")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and not (allow_local_stub and host in LOOPBACK_HOSTS):
        raise ValueError("TP_SMOKE_AUTH_BASE_URL must use HTTPS for live Supabase verification.")
    clean = url.strip().rstrip("/")
    if host.endswith(".supabase.co") and not parsed.path.rstrip("/").endswith("/auth/v1"):
        raise ValueError(
            "TP_SMOKE_AUTH_BASE_URL for *.supabase.co must include the '/auth/v1' path."
        )
    return clean


def parse_recovery_delay_seconds(raw_value: str | float | None) -> float:
    if raw_value is None:
        return 0.0
    if isinstance(raw_value, str):
        trimmed = raw_value.strip()
        if not trimmed:
            return 0.0
        try:
            delay = float(trimmed)
        except ValueError as exc:
            raise ValueError("TP_SMOKE_RECOVERY_DELAY_SECONDS must be a finite number.") from exc
    else:
        delay = float(raw_value)
    if not math.isfinite(delay) or delay < 0.0 or delay > 120.0:
        raise ValueError("TP_SMOKE_RECOVERY_DELAY_SECONDS must be between 0 and 120 seconds.")
    return delay


def _safe_gotrue_error_code(resp: httpx.Response) -> str | None:
    try:
        payload = resp.json() if resp.content else {}
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    raw = payload.get("error_code") or payload.get("error")
    if isinstance(raw, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", raw):
        return raw
    return None


def check_prerequisites(
    env: dict[str, str], *, allow_local_stub: bool = False
) -> tuple[bool, list[str], list[str]]:
    """Inspect environment variables without echoing any secret values."""
    missing: list[str] = []
    warnings: list[str] = []
    for var_name in REQUIRED_ENV_VARS:
        if not env.get(var_name, "").strip():
            missing.append(var_name)

    if not env.get("TP_SMOKE_BACKEND_BASE_URL", "").strip():
        warnings.append(
            "TP_SMOKE_BACKEND_BASE_URL not set: FastAPI checks require a running backend URL "
            "(or explicit in-process ASGI transport in tests)."
        )
    if not env.get("TP_SMOKE_SIGNUP_EMAIL", "").strip():
        warnings.append(
            "TP_SMOKE_SIGNUP_EMAIL / TP_SMOKE_SIGNUP_PASSWORD not set: "
            "signup check will be NOT RUN."
        )
    if not env.get("TP_SMOKE_EXPIRED_JWT", "").strip():
        warnings.append(
            "TP_SMOKE_EXPIRED_JWT not set: naturally-expired JWT sub-check on /session-status "
            "will be NOT RUN (claims are never forged)."
        )
    if not env.get("TP_SMOKE_OBSERVED_RECOVERY_LINK", "").strip():
        warnings.append(
            "TP_SMOKE_OBSERVED_RECOVERY_LINK not set: recovery redirect allowlist will report "
            "UNVERIFIED because HTTP 200 on /recover can silently fall back to SiteURL."
        )

    if not missing:
        try:
            validate_auth_base_url(env["TP_SMOKE_AUTH_BASE_URL"], allow_local_stub=allow_local_stub)
            validate_public_key_for_smoke(
                env["TP_SMOKE_AUTH_PUBLISHABLE_KEY"], allow_local_stub=allow_local_stub
            )
            parse_recovery_delay_seconds(env.get("TP_SMOKE_RECOVERY_DELAY_SECONDS"))
        except ValueError as exc:
            missing.append(f"INVALID_CONFIG: {exc}")

    return (len(missing) == 0, missing, warnings)


def load_config_from_env(env: dict[str, str], *, allow_local_stub: bool = False) -> SmokeConfig:
    ok, missing, _ = check_prerequisites(env, allow_local_stub=allow_local_stub)
    if not ok:
        raise ValueError(f"Missing or invalid live smoke prerequisites: {', '.join(missing)}")

    auth_base_url = validate_auth_base_url(
        env["TP_SMOKE_AUTH_BASE_URL"], allow_local_stub=allow_local_stub
    )
    publishable_key = env["TP_SMOKE_AUTH_PUBLISHABLE_KEY"].strip()
    validate_public_key_for_smoke(publishable_key, allow_local_stub=allow_local_stub)

    issuer = env.get("TP_SMOKE_AUTH_ISSUER", "").strip() or auth_base_url
    jwks_url = (
        env.get("TP_SMOKE_AUTH_JWKS_URL", "").strip() or f"{auth_base_url}/.well-known/jwks.json"
    )
    audience = env.get("TP_SMOKE_AUTH_AUDIENCE", "").strip() or "authenticated"
    redirect_url = (
        env.get("TP_SMOKE_AUTH_REDIRECT_URL", "").strip() or "travelpartner://auth/callback"
    )
    backend_url = env.get("TP_SMOKE_BACKEND_BASE_URL", "").strip() or None
    signup_email = env.get("TP_SMOKE_SIGNUP_EMAIL", "").strip() or None
    signup_password = env.get("TP_SMOKE_SIGNUP_PASSWORD", "").strip() or None
    expired_jwt = env.get("TP_SMOKE_EXPIRED_JWT", "").strip() or None
    observed_recovery_link = env.get("TP_SMOKE_OBSERVED_RECOVERY_LINK", "").strip() or None
    recovery_delay = parse_recovery_delay_seconds(env.get("TP_SMOKE_RECOVERY_DELAY_SECONDS"))

    return SmokeConfig(
        auth_base_url=auth_base_url,
        auth_publishable_key=publishable_key,
        auth_issuer=issuer,
        auth_jwks_url=jwks_url,
        auth_audience=audience,
        auth_redirect_url=redirect_url,
        test_email=env["TP_SMOKE_TEST_EMAIL"].strip(),
        test_password=env["TP_SMOKE_TEST_PASSWORD"],
        signup_email=signup_email,
        signup_password=signup_password,
        backend_base_url=backend_url.rstrip("/") if backend_url else None,
        expired_jwt=expired_jwt,
        observed_recovery_link=observed_recovery_link,
        allow_local_stub=allow_local_stub,
        recovery_delay_seconds=recovery_delay,
    )


def _gotrue_headers(publishable_key: str, bearer_token: str | None = None) -> dict[str, str]:
    headers = {
        "apikey": publishable_key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    return headers


def _fastapi_headers(bearer_token: str) -> dict[str, str]:
    # Strictly NEVER send the Supabase publishable apikey to FastAPI.
    return {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


async def run_smoke(
    config: SmokeConfig,
    *,
    auth_transport: httpx.AsyncBaseTransport | None = None,
    backend_transport: httpx.AsyncBaseTransport | None = None,
    recovery_link_observer: Callable[[], str | None] | None = None,
) -> dict[str, Any]:
    """Execute the complete live Supabase Auth + FastAPI smoke sequence."""
    started_at = datetime.now(UTC).isoformat()
    results: list[CheckResult] = []
    has_backend = bool(config.backend_base_url or backend_transport is not None)
    backend_base = config.backend_base_url or "http://testserver"

    async with (
        httpx.AsyncClient(
            base_url=config.auth_base_url,
            timeout=config.timeout_seconds,
            transport=auth_transport,
        ) as auth_client,
        httpx.AsyncClient(
            base_url=backend_base,
            timeout=config.timeout_seconds,
            transport=backend_transport,
        ) as backend_client,
    ):
        # 1. Optional Sign-Up / Email-Confirmation check on dedicated disposable test email
        if config.signup_email and config.signup_password:
            try:
                signup_resp = await auth_client.post(
                    f"/signup?redirect_to={quote(config.auth_redirect_url, safe='')}",
                    headers=_gotrue_headers(config.auth_publishable_key),
                    json={"email": config.signup_email, "password": config.signup_password},
                )
                if signup_resp.status_code in {200, 201}:
                    body = signup_resp.json()
                    has_session = bool(
                        body.get("access_token") or (body.get("session") or {}).get("access_token")
                    )
                    mode = "immediate_session" if has_session else "email_confirmation_pending"
                    results.append(
                        CheckResult(
                            name="signup_or_confirmation_behavior",
                            status="PASS",
                            detail=(
                                f"POST /signup returned HTTP {signup_resp.status_code} ({mode})."
                            ),
                            transport="direct_gotrue_http",
                        )
                    )
                else:
                    err_code = _safe_gotrue_error_code(signup_resp)
                    suffix = f" ({err_code})" if err_code else ""
                    results.append(
                        CheckResult(
                            name="signup_or_confirmation_behavior",
                            status="FAIL",
                            detail=(
                                f"POST /signup returned unexpected HTTP "
                                f"{signup_resp.status_code}{suffix}."
                            ),
                            transport="direct_gotrue_http",
                        )
                    )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="signup_or_confirmation_behavior",
                        status="FAIL",
                        detail=redact_sensitive_text(
                            f"POST /signup raised {type(exc).__name__}: {exc}"
                        ),
                        transport="direct_gotrue_http",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="signup_or_confirmation_behavior",
                    status="NOT RUN",
                    detail="TP_SMOKE_SIGNUP_EMAIL / TP_SMOKE_SIGNUP_PASSWORD not provided.",
                    transport="none",
                )
            )

        # 2. Password sign-in (Session 1)
        session1_access = ""
        session1_refresh = ""
        try:
            signin_resp = await auth_client.post(
                "/token?grant_type=password",
                headers=_gotrue_headers(config.auth_publishable_key),
                json={"email": config.test_email, "password": config.test_password},
            )
            if signin_resp.status_code == 200:
                payload = signin_resp.json()
                session1_access = str(payload.get("access_token") or "")
                session1_refresh = str(payload.get("refresh_token") or "")
                if session1_access and session1_refresh:
                    results.append(
                        CheckResult(
                            name="password_sign_in",
                            status="PASS",
                            detail=(
                                "POST /token?grant_type=password returned "
                                "access_token and refresh_token."
                            ),
                            transport="direct_gotrue_http",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            name="password_sign_in",
                            status="FAIL",
                            detail=(
                                "POST /token?grant_type=password omitted "
                                "access_token or refresh_token."
                            ),
                            transport="direct_gotrue_http",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        name="password_sign_in",
                        status="FAIL",
                        detail=(
                            "POST /token?grant_type=password returned "
                            f"HTTP {signin_resp.status_code}."
                        ),
                        transport="direct_gotrue_http",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    name="password_sign_in",
                    status="FAIL",
                    detail=redact_sensitive_text(f"Password sign-in failed: {type(exc).__name__}"),
                    transport="direct_gotrue_http",
                )
            )

        # 3. Asymmetric JWT signing & live JWKS verification via production JwksTokenVerifier
        session1_sid: str | None = None
        if session1_access:
            try:
                header = jwt.get_unverified_header(session1_access)
                alg = str(header.get("alg") or "")
                if alg not in {"ES256", "RS256"}:
                    raise ValueError(f"Expected asymmetric ES256/RS256 JWT, got alg={alg!r}.")

                jwks_client = httpx.AsyncClient(
                    timeout=config.timeout_seconds, transport=auth_transport
                )
                try:
                    verifier = JwksTokenVerifier(
                        issuer=config.auth_issuer,
                        audience=(config.auth_audience,),
                        jwks_url=config.auth_jwks_url,
                        algorithms=(alg,),
                        clock=SystemUtcClock(),
                        http_client=jwks_client,
                    )
                    principal = await verifier.verify(session1_access)
                    session1_sid = principal.session_id
                    if not session1_sid:
                        raise ValueError("Verified JWT missing signed session_id/sid claim.")
                    results.append(
                        CheckResult(
                            name="jwks_discovery_and_asymmetric_jwt_verification",
                            status="PASS",
                            detail=(
                                f"Production JwksTokenVerifier verified {alg} token via live JWKS "
                                f"(signed session_id present, role={principal.token_role!r})."
                            ),
                            transport="production_verifier_and_backend",
                        )
                    )
                finally:
                    await jwks_client.aclose()
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="jwks_discovery_and_asymmetric_jwt_verification",
                        status="FAIL",
                        detail=redact_sensitive_text(f"JWKS verification failed: {exc}"),
                        transport="production_verifier_and_backend",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="jwks_discovery_and_asymmetric_jwt_verification",
                    status="NOT RUN",
                    detail="Skipped because password_sign_in did not produce an access token.",
                    transport="none",
                )
            )

        # 4. FastAPI account bootstrap with genuine Supabase token
        bootstrapped_session1 = False
        if session1_access and has_backend:
            try:
                boot_resp = await backend_client.post(
                    "/api/v1/account/bootstrap",
                    headers=_fastapi_headers(session1_access),
                    json={
                        "device_id": f"smoke-dev-1-{uuid.uuid4().hex[:8]}",
                        "device_label": "R1.0-B6 Auth Smoke Device 1",
                    },
                )
                if boot_resp.status_code in {200, 201}:
                    boot_data = boot_resp.json()
                    bootstrapped_session1 = bool(
                        boot_data.get("account_id") and boot_data.get("current_session_id")
                    )
                    results.append(
                        CheckResult(
                            name="fastapi_account_bootstrap",
                            status="PASS" if bootstrapped_session1 else "FAIL",
                            detail=(
                                "POST /api/v1/account/bootstrap returned "
                                f"HTTP {boot_resp.status_code} "
                                f"(session_epoch={boot_data.get('session_epoch')})."
                            ),
                            transport="production_verifier_and_backend",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            name="fastapi_account_bootstrap",
                            status="FAIL",
                            detail=(
                                "POST /api/v1/account/bootstrap returned "
                                f"HTTP {boot_resp.status_code}."
                            ),
                            transport="production_verifier_and_backend",
                        )
                    )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="fastapi_account_bootstrap",
                        status="FAIL",
                        detail=redact_sensitive_text(f"Bootstrap failed: {type(exc).__name__}"),
                        transport="production_verifier_and_backend",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="fastapi_account_bootstrap",
                    status="NOT RUN",
                    detail="Requires password_sign_in token and TP_SMOKE_BACKEND_BASE_URL.",
                    transport="none",
                )
            )

        # 5. Refresh-token rotation preserving session_id
        rotated_access = ""
        if session1_refresh:
            try:
                ref_resp = await auth_client.post(
                    "/token?grant_type=refresh_token",
                    headers=_gotrue_headers(config.auth_publishable_key),
                    json={"refresh_token": session1_refresh},
                )
                if ref_resp.status_code == 200:
                    ref_body = ref_resp.json()
                    rotated_access = str(ref_body.get("access_token") or "")
                    rotated_refresh = str(ref_body.get("refresh_token") or "")
                    ref_claims = _decode_jwt_payload_unverified(rotated_access) or {}
                    ref_sid = ref_claims.get("session_id") or ref_claims.get("sid")
                    sid_preserved = session1_sid is None or ref_sid == session1_sid
                    if rotated_access and rotated_refresh and sid_preserved:
                        results.append(
                            CheckResult(
                                name="refresh_token_rotation",
                                status="PASS",
                                detail="Refresh rotated tokens while preserving signed session_id.",
                                transport="direct_gotrue_http",
                            )
                        )
                    else:
                        results.append(
                            CheckResult(
                                name="refresh_token_rotation",
                                status="FAIL",
                                detail=(
                                    "Refresh response invalid or session_id changed "
                                    f"(preserved={sid_preserved})."
                                ),
                                transport="direct_gotrue_http",
                            )
                        )
                else:
                    results.append(
                        CheckResult(
                            name="refresh_token_rotation",
                            status="FAIL",
                            detail=(
                                "POST /token?grant_type=refresh_token returned "
                                f"HTTP {ref_resp.status_code}."
                            ),
                            transport="direct_gotrue_http",
                        )
                    )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="refresh_token_rotation",
                        status="FAIL",
                        detail=redact_sensitive_text(f"Refresh failed: {type(exc).__name__}"),
                        transport="direct_gotrue_http",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="refresh_token_rotation",
                    status="NOT RUN",
                    detail="Skipped because password_sign_in did not return refresh_token.",
                    transport="none",
                )
            )

        # 6. Current-session revocation + local logout
        active_s1_token = rotated_access or session1_access
        if active_s1_token and has_backend and bootstrapped_session1:
            try:
                rev_resp = await backend_client.post(
                    "/api/v1/account/sessions/current/revoke",
                    headers=_fastapi_headers(active_s1_token),
                )
                after_rev = await backend_client.get(
                    "/api/v1/account",
                    headers=_fastapi_headers(active_s1_token),
                )
                logout_local = await auth_client.post(
                    "/logout?scope=local",
                    headers=_gotrue_headers(config.auth_publishable_key, active_s1_token),
                )
                after_code = (after_rev.json() if after_rev.content else {}).get("code")
                ok_local = (
                    rev_resp.status_code == 200
                    and after_rev.status_code == 401
                    and after_code == "SESSION_REVOKED"
                    and logout_local.status_code in {200, 204}
                )
                results.append(
                    CheckResult(
                        name="current_session_revocation_and_local_logout",
                        status="PASS" if ok_local else "FAIL",
                        detail=(
                            f"current/revoke={rev_resp.status_code}, "
                            f"post-revoke /account={after_rev.status_code} ({after_code}), "
                            f"logout?scope=local={logout_local.status_code}."
                        ),
                        transport="mixed",
                    )
                )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="current_session_revocation_and_local_logout",
                        status="FAIL",
                        detail=redact_sensitive_text(
                            f"Local logout check failed: {type(exc).__name__}"
                        ),
                        transport="mixed",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="current_session_revocation_and_local_logout",
                    status="NOT RUN",
                    detail="Requires bootstrapped Session 1 and backend access.",
                    transport="none",
                )
            )

        # 7. Two concurrent active sessions (Session 2 + Session 3) -> session list ->
        #    revoke-all & logout?scope=global from Session 2
        session2_access = ""
        session2_refresh = ""
        session3_access = ""
        session3_refresh = ""
        global_revoked_ok = False
        if has_backend and bootstrapped_session1:
            try:
                s2_resp = await auth_client.post(
                    "/token?grant_type=password",
                    headers=_gotrue_headers(config.auth_publishable_key),
                    json={"email": config.test_email, "password": config.test_password},
                )
                s3_resp = await auth_client.post(
                    "/token?grant_type=password",
                    headers=_gotrue_headers(config.auth_publishable_key),
                    json={"email": config.test_email, "password": config.test_password},
                )
                if s2_resp.status_code != 200 or s3_resp.status_code != 200:
                    raise RuntimeError(
                        f"Concurrent password sign-ins returned HTTP "
                        f"{s2_resp.status_code}/{s3_resp.status_code}"
                    )
                s2_body = s2_resp.json()
                s3_body = s3_resp.json()
                session2_access = str(s2_body.get("access_token") or "")
                session2_refresh = str(s2_body.get("refresh_token") or "")
                session3_access = str(s3_body.get("access_token") or "")
                session3_refresh = str(s3_body.get("refresh_token") or "")

                s2_claims = _decode_jwt_payload_unverified(session2_access) or {}
                s3_claims = _decode_jwt_payload_unverified(session3_access) or {}
                s2_sid = s2_claims.get("session_id") or s2_claims.get("sid")
                s3_sid = s3_claims.get("session_id") or s3_claims.get("sid")
                distinct_sessions = bool(s2_sid and s3_sid and s2_sid != s3_sid)

                b2 = await backend_client.post(
                    "/api/v1/account/bootstrap",
                    headers=_fastapi_headers(session2_access),
                    json={
                        "device_id": f"smoke-dev-2-{uuid.uuid4().hex[:8]}",
                        "device_label": "R1.0-B6 Auth Smoke Device 2",
                    },
                )
                b3 = await backend_client.post(
                    "/api/v1/account/bootstrap",
                    headers=_fastapi_headers(session3_access),
                    json={
                        "device_id": f"smoke-dev-3-{uuid.uuid4().hex[:8]}",
                        "device_label": "R1.0-B6 Auth Smoke Device 3",
                    },
                )
                sess_list = await backend_client.get(
                    "/api/v1/account/sessions",
                    headers=_fastapi_headers(session2_access),
                )
                active_sessions = [
                    s
                    for s in ((sess_list.json() if sess_list.content else {}).get("sessions") or [])
                    if isinstance(s, dict) and s.get("status") == "ACTIVE"
                ]
                rev_all = await backend_client.post(
                    "/api/v1/account/sessions/revoke-all",
                    headers=_fastapi_headers(session2_access),
                )
                logout_global = await auth_client.post(
                    "/logout?scope=global",
                    headers=_gotrue_headers(config.auth_publishable_key, session2_access),
                )
                global_revoked_ok = (
                    distinct_sessions
                    and b2.status_code in {200, 201}
                    and b3.status_code in {200, 201}
                    and sess_list.status_code == 200
                    and len(active_sessions) >= 2
                    and rev_all.status_code == 200
                    and logout_global.status_code in {200, 204}
                )
                rev_epoch = (rev_all.json() if rev_all.content else {}).get("session_epoch")
                results.append(
                    CheckResult(
                        name="global_revocation_and_global_logout",
                        status="PASS" if global_revoked_ok else "FAIL",
                        detail=(
                            f"distinct_sessions={distinct_sessions}, "
                            f"bootstrap2={b2.status_code}, bootstrap3={b3.status_code}, "
                            f"active_sessions={len(active_sessions)}, "
                            f"revoke-all={rev_all.status_code} (new_epoch={rev_epoch}), "
                            f"logout?scope=global={logout_global.status_code}."
                        ),
                        transport="mixed",
                    )
                )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="global_revocation_and_global_logout",
                        status="FAIL",
                        detail=redact_sensitive_text(f"Global logout check failed: {exc}"),
                        transport="mixed",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="global_revocation_and_global_logout",
                    status="NOT RUN",
                    detail="Requires bootstrapped session and backend access.",
                    transport="none",
                )
            )

        # 8. Cross-session refresh rejection (Session 3 & Session 2) + /session-status resolution
        if (
            global_revoked_ok
            and session2_refresh
            and session2_access
            and session3_refresh
            and session3_access
        ):
            try:
                rej_s3 = await auth_client.post(
                    "/token?grant_type=refresh_token",
                    headers=_gotrue_headers(config.auth_publishable_key),
                    json={"refresh_token": session3_refresh},
                )
                ss_s3 = await backend_client.post(
                    "/api/v1/account/session-status",
                    headers=_fastapi_headers(session3_access),
                )
                ss_s3_code = (ss_s3.json() if ss_s3.content else {}).get("code")

                rej_s2 = await auth_client.post(
                    "/token?grant_type=refresh_token",
                    headers=_gotrue_headers(config.auth_publishable_key),
                    json={"refresh_token": session2_refresh},
                )
                ss_s2 = await backend_client.post(
                    "/api/v1/account/session-status",
                    headers=_fastapi_headers(session2_access),
                )
                ss_s2_code = (ss_s2.json() if ss_s2.content else {}).get("code")

                revoked_flow_ok = (
                    rej_s3.status_code in {400, 401, 403}
                    and ss_s3.status_code == 401
                    and ss_s3_code == "SESSION_REVOKED"
                    and rej_s2.status_code in {400, 401, 403}
                    and ss_s2.status_code == 401
                    and ss_s2_code == "SESSION_REVOKED"
                )
                results.append(
                    CheckResult(
                        name="refresh_rejection_and_session_status_resolution",
                        status="PASS" if revoked_flow_ok else "FAIL",
                        detail=(
                            f"other-session(S3) refresh={rej_s3.status_code}, "
                            f"S3 /session-status={ss_s3.status_code} ({ss_s3_code}); "
                            f"caller(S2) refresh={rej_s2.status_code}, "
                            f"S2 /session-status={ss_s2.status_code} ({ss_s2_code})."
                        ),
                        transport="mixed",
                    )
                )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="refresh_rejection_and_session_status_resolution",
                        status="FAIL",
                        detail=redact_sensitive_text(
                            f"Refresh-rejection check failed: {type(exc).__name__}"
                        ),
                        transport="mixed",
                    )
                )
        else:
            results.append(
                CheckResult(
                    name="refresh_rejection_and_session_status_resolution",
                    status="NOT RUN",
                    detail="Requires completed global_revocation_and_global_logout check.",
                    transport="none",
                )
            )

        # 9. Naturally-expired JWT verification (explicit structural check so omitting
        #    TP_SMOKE_EXPIRED_JWT propagates NOT RUN -> PASS_WITH_UNVERIFIED / exit 3).
        if not has_backend:
            results.append(
                CheckResult(
                    name="expired_jwt_session_status_resolution",
                    status="NOT RUN",
                    detail="Requires backend access (TP_SMOKE_BACKEND_BASE_URL).",
                    transport="none",
                )
            )
        elif not config.expired_jwt:
            results.append(
                CheckResult(
                    name="expired_jwt_session_status_resolution",
                    status="NOT RUN",
                    detail=(
                        "TP_SMOKE_EXPIRED_JWT not provided; naturally-expired JWT verification "
                        "skipped (claims are never forged)."
                    ),
                    transport="none",
                )
            )
        else:
            try:
                is_genuinely_expired, _age, exp_msg = inspect_expired_jwt_claim(config.expired_jwt)
                if not is_genuinely_expired:
                    results.append(
                        CheckResult(
                            name="expired_jwt_session_status_resolution",
                            status="FAIL",
                            detail=exp_msg,
                            transport="production_verifier_and_backend",
                        )
                    )
                else:
                    exp_acct = await backend_client.get(
                        "/api/v1/account",
                        headers=_fastapi_headers(config.expired_jwt),
                    )
                    exp_acct_code = (exp_acct.json() if exp_acct.content else {}).get("code")
                    exp_ss = await backend_client.post(
                        "/api/v1/account/session-status",
                        headers=_fastapi_headers(config.expired_jwt),
                    )
                    exp_ss_body = exp_ss.json() if exp_ss.content else {}
                    exp_ss_code = exp_ss_body.get("code")
                    exp_ss_state = exp_ss_body.get("session_status")
                    # /api/v1/account MUST reject an expired token with UNAUTHENTICATED
                    # (distinguishing genuine expiry from an unexpired revoked token),
                    # while /session-status resolves EXPIRED_NOT_REVOKED or SESSION_REVOKED.
                    acct_rejected_as_expired = (
                        exp_acct.status_code == 401 and exp_acct_code == "UNAUTHENTICATED"
                    )
                    ss_resolved_expired = (
                        exp_ss.status_code == 200 and exp_ss_state == "EXPIRED_NOT_REVOKED"
                    ) or (exp_ss.status_code == 401 and exp_ss_code == "SESSION_REVOKED")
                    exp_ok = acct_rejected_as_expired and ss_resolved_expired
                    resolved_label = (
                        "EXPIRED_NOT_REVOKED"
                        if exp_ss.status_code == 200
                        else (exp_ss_code or "UNKNOWN")
                    )
                    results.append(
                        CheckResult(
                            name="expired_jwt_session_status_resolution",
                            status="PASS" if exp_ok else "FAIL",
                            detail=(
                                f"Genuine expired JWT ({exp_msg}): "
                                f"/account={exp_acct.status_code} ({exp_acct_code}), "
                                f"/session-status={exp_ss.status_code} ({resolved_label})."
                            ),
                            transport="production_verifier_and_backend",
                        )
                    )
            except Exception as exc:
                results.append(
                    CheckResult(
                        name="expired_jwt_session_status_resolution",
                        status="FAIL",
                        detail=redact_sensitive_text(
                            f"Expired-JWT verification failed: {type(exc).__name__}"
                        ),
                        transport="production_verifier_and_backend",
                    )
                )

        # 10. Recovery redirect configuration check:
        #    HTTP 200 on POST /recover proves request acceptance only; GoTrue silently falls back
        #    to SiteURL when redirect_to is not allowlisted. Mark PASS only when the emitted
        #    recovery link target is inspected and matches auth_redirect_url; otherwise UNVERIFIED.
        try:
            if config.recovery_delay_seconds > 0:
                await asyncio.sleep(config.recovery_delay_seconds)
            rec_resp = await auth_client.post(
                f"/recover?redirect_to={quote(config.auth_redirect_url, safe='')}",
                headers=_gotrue_headers(config.auth_publishable_key),
                json={"email": config.test_email},
            )
            if rec_resp.status_code in {200, 204}:
                observed_link = (
                    recovery_link_observer()
                    if recovery_link_observer is not None
                    else config.observed_recovery_link
                )
                expected_target = config.auth_redirect_url.strip().rstrip("/")
                if observed_link:
                    observed_target = extract_recovery_redirect_target(observed_link)
                    if observed_target == expected_target:
                        results.append(
                            CheckResult(
                                name="recovery_redirect_configuration",
                                status="PASS",
                                detail=(
                                    f"POST /recover returned HTTP {rec_resp.status_code} and "
                                    f"inspected recovery link target matched {expected_target}; "
                                    "native Android callback delivery remains "
                                    "PENDING_NATIVE_RUNTIME."
                                ),
                                transport="direct_gotrue_http",
                            )
                        )
                    else:
                        results.append(
                            CheckResult(
                                name="recovery_redirect_configuration",
                                status="FAIL",
                                detail=(
                                    f"POST /recover returned HTTP {rec_resp.status_code}, but "
                                    f"emitted link redirected to {observed_target!r} instead of "
                                    f"expected {expected_target!r} (likely SiteURL fallback)."
                                ),
                                transport="direct_gotrue_http",
                            )
                        )
                else:
                    results.append(
                        CheckResult(
                            name="recovery_redirect_configuration",
                            status="UNVERIFIED",
                            detail=(
                                f"POST /recover?redirect_to={expected_target} returned HTTP "
                                f"{rec_resp.status_code} (request accepted only). Supabase GoTrue "
                                "can silently fall back to SiteURL when redirect_to is not "
                                "allowlisted; inspect the emitted email link (or set "
                                "TP_SMOKE_OBSERVED_RECOVERY_LINK) to confirm redirect config. "
                                "Native Android callback delivery remains PENDING_NATIVE_RUNTIME."
                            ),
                            transport="direct_gotrue_http",
                        )
                    )
            else:
                err_code = _safe_gotrue_error_code(rec_resp)
                suffix = f" ({err_code})" if err_code else ""
                results.append(
                    CheckResult(
                        name="recovery_redirect_configuration",
                        status="FAIL",
                        detail=(
                            f"POST /recover returned unexpected HTTP "
                            f"{rec_resp.status_code}{suffix}."
                        ),
                        transport="direct_gotrue_http",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    name="recovery_redirect_configuration",
                    status="FAIL",
                    detail=redact_sensitive_text(f"Recovery check failed: {type(exc).__name__}"),
                    transport="direct_gotrue_http",
                )
            )

    failed = [r for r in results if r.status == "FAIL"]
    incomplete = [r for r in results if r.status in {"UNVERIFIED", "NOT RUN"}]
    overall_status = "FAIL" if failed else ("PASS_WITH_UNVERIFIED" if incomplete else "PASS")
    report: dict[str, Any] = {
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "target_mode": "local_stub_unit_test" if config.allow_local_stub else "live_supabase",
        "auth_base_url": config.auth_base_url,
        "auth_redirect_url": config.auth_redirect_url,
        "backend_mode": (
            "live_http_backend"
            if config.backend_base_url
            else ("in_process_fastapi_asgi" if backend_transport is not None else "none")
        ),
        "native_recovery_callback_delivery": "PENDING_NATIVE_RUNTIME",
        "overall_status": overall_status,
        "checks": [asdict(item) for item in results],
    }
    return report


def exit_code_for_report(report: dict[str, Any]) -> int:
    """Map smoke report status to CLI exit code (0=PASS, 3=PASS_WITH_UNVERIFIED, 1=FAIL)."""
    status = report.get("overall_status")
    if status == "PASS":
        return 0
    if status == "PASS_WITH_UNVERIFIED":
        return 3
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the R1.0-B6 live non-production Supabase Auth + FastAPI smoke suite."
    )
    parser.add_argument(
        "--check-prereqs",
        action="store_true",
        help="Validate required environment variables without making network requests.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path (under ignored .local/) to write the sanitized JSON report.",
    )
    parser.add_argument(
        "--allow-local-stub",
        action="store_true",
        help=(
            "Permit loopback HTTP URLs (strictly for local dev stub testing, "
            "never live cloud proof)."
        ),
    )
    parser.add_argument(
        "--recovery-delay-seconds",
        type=float,
        default=None,
        help=(
            "Optional pacing delay (0..120s) before POST /recover to avoid bursting "
            "rate-limited sandbox SMTP providers after Check #1 POST /signup."
        ),
    )
    args = parser.parse_args(argv)

    env = dict(os.environ)
    if args.recovery_delay_seconds is not None:
        env["TP_SMOKE_RECOVERY_DELAY_SECONDS"] = str(args.recovery_delay_seconds)
    ok, missing, warnings = check_prerequisites(env, allow_local_stub=args.allow_local_stub)

    if args.check_prereqs or not ok:
        summary = {
            "checked_at_utc": datetime.now(UTC).isoformat(),
            "prerequisites_ready": ok,
            "missing_or_invalid": missing,
            "optional_notes": warnings,
        }
        print(json.dumps(summary, indent=2))
        return 0 if ok else 2

    config = load_config_from_env(env, allow_local_stub=args.allow_local_stub)
    report = asyncio.run(run_smoke(config))
    serialized = redact_sensitive_text(json.dumps(report, indent=2))
    print(serialized)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")

    return exit_code_for_report(report)


if __name__ == "__main__":
    raise SystemExit(main())
