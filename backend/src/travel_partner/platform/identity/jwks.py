from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from travel_partner.core.auth import BEARER_CHALLENGE_HEADERS, Principal
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode

_SUPPORTED_ALGORITHMS: frozenset[str] = frozenset({"ES256", "RS256"})
# Reject header-injected key references so verification only uses trusted configured JWKS URLs.
_FORBIDDEN_HEADER_FIELDS: frozenset[str] = frozenset({"jku", "x5u", "jwk", "x5c"})

type SigningPublicKey = rsa.RSAPublicKey | ec.EllipticCurvePublicKey


@dataclass(frozen=True, slots=True)
class _CachedJwkEntry:
    kid: str
    public_key: SigningPublicKey
    kty: str
    alg: str | None


def _unauthenticated() -> AppError:
    return AppError(
        code=ErrorCode.UNAUTHENTICATED,
        detail="Valid authentication credentials are required.",
        headers=BEARER_CHALLENGE_HEADERS,
    )


def _provider_unavailable() -> AppError:
    return AppError(
        code=ErrorCode.DEPENDENCY_UNAVAILABLE,
        detail="Identity provider keys are temporarily unavailable.",
    )


def _parse_jwk_entry(raw_key: Any) -> _CachedJwkEntry | None:
    if not isinstance(raw_key, dict):
        return None
    kid = raw_key.get("kid")
    kty = raw_key.get("kty")
    use = raw_key.get("use")
    alg = raw_key.get("alg")
    if not isinstance(kid, str) or not kid.strip() or not isinstance(kty, str):
        return None
    if use is not None and use != "sig":
        return None
    if alg is not None and (not isinstance(alg, str) or alg not in _SUPPORTED_ALGORITHMS):
        return None

    try:
        if kty == "RSA":
            rsa_key = RSAAlgorithm.from_jwk(raw_key)
            if not isinstance(rsa_key, rsa.RSAPublicKey):
                return None
            return _CachedJwkEntry(kid=kid, public_key=rsa_key, kty="RSA", alg=alg)
        if kty == "EC":
            if raw_key.get("crv") != "P-256":
                return None
            ec_key = ECAlgorithm.from_jwk(raw_key)
            if not isinstance(ec_key, ec.EllipticCurvePublicKey):
                return None
            return _CachedJwkEntry(kid=kid, public_key=ec_key, kty="EC", alg=alg)
    except Exception:
        return None
    return None


def _key_matches_algorithm(entry: _CachedJwkEntry, header_alg: str) -> bool:
    if entry.alg is not None and entry.alg != header_alg:
        return False
    if header_alg == "RS256":
        return entry.kty == "RSA" and isinstance(entry.public_key, rsa.RSAPublicKey)
    if header_alg == "ES256":
        return entry.kty == "EC" and isinstance(entry.public_key, ec.EllipticCurvePublicKey)
    return False


def _extract_scopes(claims: dict[str, Any]) -> frozenset[str]:
    collected: set[str] = set()
    raw_scope = claims.get("scope")
    if isinstance(raw_scope, str):
        for token in raw_scope.split():
            if token:
                collected.add(token)
    raw_scp = claims.get("scp")
    if isinstance(raw_scp, list):
        for item in raw_scp:
            if isinstance(item, str) and item.strip():
                collected.add(item.strip())
    return frozenset(collected)


def _parse_numeric_claim(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        numeric = float(value)
    except OverflowError:
        return None
    if not math.isfinite(numeric):
        return None
    return numeric


class JwksTokenVerifier:
    """Verifies asymmetric bearer JWTs against a trusted JWKS URL with TTL and bounded rotation."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        clock: Clock,
        issuer: str,
        audience: Sequence[str],
        jwks_url: str,
        algorithms: Sequence[str],
        jwks_ttl_seconds: int = 300,
        jwks_refresh_cooldown_seconds: int = 30,
        clock_skew_seconds: int = 30,
        fetch_timeout_seconds: float = 5.0,
        metric_observer: Callable[[str, str, str, float], None] | None = None,
    ) -> None:
        if not issuer.strip():
            raise ValueError("issuer must not be empty.")
        resolved_audience = tuple(aud.strip() for aud in audience if aud.strip())
        if not resolved_audience:
            raise ValueError("audience must not be empty.")
        if not jwks_url.strip():
            raise ValueError("jwks_url must not be empty.")
        resolved_algorithms = tuple(algorithms)
        if not resolved_algorithms or any(
            alg not in _SUPPORTED_ALGORITHMS for alg in resolved_algorithms
        ):
            raise ValueError("algorithms must be a non-empty subset of ES256 and RS256.")
        if jwks_ttl_seconds < 1:
            raise ValueError("jwks_ttl_seconds must be positive.")
        if jwks_refresh_cooldown_seconds < 1:
            raise ValueError("jwks_refresh_cooldown_seconds must be positive.")
        if not 0 <= clock_skew_seconds <= 60:
            raise ValueError("clock_skew_seconds must be between 0 and 60.")
        if fetch_timeout_seconds <= 0:
            raise ValueError("fetch_timeout_seconds must be positive.")

        self._http_client = http_client
        self._clock = clock
        self._issuer = issuer
        self._audience = resolved_audience
        self._jwks_url = jwks_url
        self._algorithms = frozenset(resolved_algorithms)
        self._jwks_ttl = timedelta(seconds=jwks_ttl_seconds)
        self._refresh_cooldown = timedelta(seconds=jwks_refresh_cooldown_seconds)
        self._clock_skew_seconds = clock_skew_seconds
        self._fetch_timeout_seconds = fetch_timeout_seconds
        self._metric_observer = metric_observer

        self._lock = asyncio.Lock()
        self._keys_by_kid: dict[str, _CachedJwkEntry] = {}
        self._fetched_at: datetime | None = None
        self._last_refresh_attempt_at: datetime | None = None
        self._last_failed_fetch_at: datetime | None = None

    async def verify(self, token: str) -> Principal:
        cleaned = token.strip()
        if not cleaned:
            raise _unauthenticated()

        try:
            header = jwt.get_unverified_header(cleaned)
        except jwt.PyJWTError as exc:
            raise _unauthenticated() from exc

        if any(field in header for field in _FORBIDDEN_HEADER_FIELDS):
            raise _unauthenticated()

        header_alg = header.get("alg")
        if not isinstance(header_alg, str) or header_alg not in self._algorithms:
            raise _unauthenticated()

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise _unauthenticated()

        jwk_entry = await self._resolve_key(kid)
        if jwk_entry is None or not _key_matches_algorithm(jwk_entry, header_alg):
            raise _unauthenticated()

        try:
            claims = jwt.decode(
                cleaned,
                key=jwk_entry.public_key,
                algorithms=[header_alg],
                issuer=self._issuer,
                audience=list(self._audience),
                options={
                    "require": ["exp", "sub", "iss", "aud"],
                    "verify_signature": True,
                    "verify_iss": True,
                    "verify_aud": True,
                    # Validate exp/nbf against the injected Clock for deterministic time semantics.
                    "verify_exp": False,
                    "verify_nbf": False,
                },
            )
        except jwt.PyJWTError as exc:
            raise _unauthenticated() from exc

        now_ts = self._clock.now().timestamp()
        exp_ts = _parse_numeric_claim(claims.get("exp"))
        if (
            exp_ts is None
            or not math.isfinite(exp_ts + self._clock_skew_seconds)
            or now_ts > exp_ts + self._clock_skew_seconds
        ):
            raise _unauthenticated()

        if "nbf" in claims:
            nbf_ts = _parse_numeric_claim(claims.get("nbf"))
            if (
                nbf_ts is None
                or not math.isfinite(nbf_ts)
                or now_ts + self._clock_skew_seconds < nbf_ts
            ):
                raise _unauthenticated()

        subject = claims.get("sub")
        issuer = claims.get("iss")
        # Reject whitespace-padded subjects instead of trimming so distinct identities never merge.
        if (
            not isinstance(subject, str)
            or not subject
            or subject != subject.strip()
            or issuer != self._issuer
        ):
            raise _unauthenticated()

        raw_jti = claims.get("jti")
        token_id = (
            raw_jti if isinstance(raw_jti, str) and raw_jti and raw_jti == raw_jti.strip() else None
        )

        return Principal(
            issuer=self._issuer,
            subject=subject,
            scopes=_extract_scopes(claims),
            token_id=token_id,
        )

    async def _resolve_key(self, kid: str) -> _CachedJwkEntry | None:
        async with self._lock:
            now = self._clock.now()
            cache_expired = self._fetched_at is None or (now - self._fetched_at) >= self._jwks_ttl
            if cache_expired:
                # Apply bounded backoff after failed cold/expired fetches to prevent amplification.
                if (
                    self._last_failed_fetch_at is not None
                    and (now - self._last_failed_fetch_at) < self._refresh_cooldown
                ):
                    raise _provider_unavailable()
                await self._fetch_jwks(now)
                return self._keys_by_kid.get(kid)

            cached = self._keys_by_kid.get(kid)
            if cached is not None:
                return cached

            # Unknown kid against a fresh cache triggers at most one refresh per cooldown window.
            cooldown_elapsed = (
                self._last_refresh_attempt_at is None
                or (now - self._last_refresh_attempt_at) >= self._refresh_cooldown
            )
            if cooldown_elapsed:
                await self._fetch_jwks(now)
                return self._keys_by_kid.get(kid)

            return None

    async def _fetch_jwks(self, now: datetime) -> None:
        self._last_refresh_attempt_at = now
        started = time.perf_counter()
        outcome = "error"
        try:
            try:
                response = await self._http_client.get(
                    self._jwks_url,
                    timeout=self._fetch_timeout_seconds,
                )
            except httpx.TimeoutException, TimeoutError:
                self._last_failed_fetch_at = now
                outcome = "timeout"
                raise _provider_unavailable() from None
            except httpx.HTTPError:
                self._last_failed_fetch_at = now
                outcome = "transient_error"
                raise _provider_unavailable() from None

            if response.status_code != 200:
                self._last_failed_fetch_at = now
                outcome = "transient_error" if response.status_code >= 500 else "error"
                raise _provider_unavailable()

            try:
                payload = response.json()
            except ValueError:
                self._last_failed_fetch_at = now
                outcome = "error"
                raise _provider_unavailable() from None

            if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
                self._last_failed_fetch_at = now
                outcome = "error"
                raise _provider_unavailable()

            parsed_keys: dict[str, _CachedJwkEntry] = {}
            for raw_key in payload["keys"]:
                entry = _parse_jwk_entry(raw_key)
                if entry is not None:
                    parsed_keys[entry.kid] = entry

            self._keys_by_kid = parsed_keys
            self._fetched_at = now
            self._last_failed_fetch_at = None
            outcome = "success"
        finally:
            if self._metric_observer is not None:
                self._metric_observer(
                    "jwks",
                    "fetch_jwks",
                    outcome,
                    max(0.0, time.perf_counter() - started),
                )
