"""Pure-Python resilience controls for ADR-008 map, geocoding, and routing providers.

Implements:
- Non-PII deterministic SHA-256 cache keys (24h search/reverse TTL, 7d routing TTL)
- Per-provider circuit breaker (closed -> open on consecutive failures/429 -> half-open probe)
- Daily quota soft-cap guard (85% warning threshold, 95% circuit-open guard)
- Per-account sliding-window rate limiter (returns retry_after_seconds)
"""

from __future__ import annotations

import hashlib
import math
from collections import deque
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from travel_partner.core.canonical_json import canonicalize_jcs
from travel_partner.modules.places.domain.deduplication import fold_vietnamese_text
from travel_partner.modules.places.domain.entities import RoutingTransportMode

SEARCH_CACHE_TTL = timedelta(hours=24)
REVERSE_CACHE_TTL = timedelta(hours=24)
ROUTING_CACHE_TTL = timedelta(days=7)

DEFAULT_CIRCUIT_FAILURE_THRESHOLD = 3
DEFAULT_CIRCUIT_COOLDOWN_SECONDS = 60
DEFAULT_DAILY_QUOTA_LIMIT = 3000
DEFAULT_QUOTA_WARN_RATIO = 0.85
DEFAULT_QUOTA_OPEN_RATIO = 0.95
DEFAULT_RATE_LIMIT_MAX_REQUESTS = 30
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 60


def build_search_cache_key(
    *,
    provider: str,
    query: str,
    near_lat: float | None,
    near_lon: float | None,
    country_bias: str | None,
    language: str | None,
    limit: int,
) -> str:
    """Build strictly non-PII cache key for forward geocoding / place search."""
    payload = {
        "v": 1,
        "op": "search",
        "provider": provider.strip().lower(),
        "q": fold_vietnamese_text(query),
        "q_raw": " ".join(query.strip().lower().split()),
        "near_lat": f"{near_lat:.3f}" if near_lat is not None else None,
        "near_lon": f"{near_lon:.3f}" if near_lon is not None else None,
        "country": country_bias.strip().upper() if country_bias else None,
        "lang": language.strip().lower() if language else None,
        "limit": int(limit),
    }
    digest = hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()
    return f"search:{provider.strip().lower()}:{digest}"


def build_reverse_cache_key(
    *,
    provider: str,
    latitude: float,
    longitude: float,
    language: str | None,
) -> str:
    """Build strictly non-PII cache key for reverse geocoding (~1.1m grid rounding)."""
    payload = {
        "v": 1,
        "op": "reverse",
        "provider": provider.strip().lower(),
        "lat": f"{latitude:.5f}",
        "lon": f"{longitude:.5f}",
        "lang": language.strip().lower() if language else None,
    }
    digest = hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()
    return f"reverse:{provider.strip().lower()}:{digest}"


def build_route_cache_key(
    *,
    provider: str,
    origin_lat: float,
    origin_lon: float,
    destination_lat: float,
    destination_lon: float,
    mode: RoutingTransportMode,
) -> str:
    """Build strictly non-PII cache key for numeric route duration (~11m grid rounding)."""
    payload = {
        "v": 1,
        "op": "route",
        "provider": provider.strip().lower(),
        "o_lat": f"{origin_lat:.4f}",
        "o_lon": f"{origin_lon:.4f}",
        "d_lat": f"{destination_lat:.4f}",
        "d_lon": f"{destination_lon:.4f}",
        "mode": mode,
    }
    digest = hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()
    return f"route:{provider.strip().lower()}:{digest}"


CircuitState = Literal["CLOSED", "OPEN", "HALF_OPEN"]


@dataclass(frozen=True, slots=True)
class CircuitCheckResult:
    allowed: bool
    state: CircuitState
    retry_after_seconds: int | None = None


class MapCircuitBreaker:
    """In-process per-provider circuit breaker protecting against upstream outages/429 storms."""

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_CIRCUIT_FAILURE_THRESHOLD,
        cooldown_seconds: int = DEFAULT_CIRCUIT_COOLDOWN_SECONDS,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1.")
        if cooldown_seconds < 1:
            raise ValueError("cooldown_seconds must be >= 1.")
        self._failure_threshold = failure_threshold
        self._cooldown = timedelta(seconds=cooldown_seconds)
        self._consecutive_failures: dict[str, int] = {}
        self._opened_until: dict[str, datetime] = {}

    def check(self, provider: str, *, now: datetime) -> CircuitCheckResult:
        now_utc = now.astimezone(UTC)
        opened_until = self._opened_until.get(provider)
        if opened_until is None:
            return CircuitCheckResult(allowed=True, state="CLOSED")
        if now_utc < opened_until:
            remaining = max(1, math.ceil((opened_until - now_utc).total_seconds()))
            return CircuitCheckResult(
                allowed=False,
                state="OPEN",
                retry_after_seconds=remaining,
            )
        return CircuitCheckResult(allowed=True, state="HALF_OPEN")

    def record_success(self, provider: str) -> None:
        self._consecutive_failures[provider] = 0
        self._opened_until.pop(provider, None)

    def record_failure(
        self,
        provider: str,
        *,
        now: datetime,
        open_immediately: bool = False,
        retry_after_seconds: int | None = None,
    ) -> CircuitState:
        now_utc = now.astimezone(UTC)
        count = self._consecutive_failures.get(provider, 0) + 1
        self._consecutive_failures[provider] = count
        if open_immediately or count >= self._failure_threshold:
            cooldown = (
                timedelta(seconds=max(1, retry_after_seconds))
                if retry_after_seconds is not None and retry_after_seconds > 0
                else self._cooldown
            )
            self._opened_until[provider] = now_utc + cooldown
            return "OPEN"
        return "CLOSED"

    def reset(self, provider: str | None = None) -> None:
        if provider is None:
            self._consecutive_failures.clear()
            self._opened_until.clear()
        else:
            self._consecutive_failures.pop(provider, None)
            self._opened_until.pop(provider, None)


QuotaStatus = Literal["OK", "WARNING", "OPEN"]


@dataclass(frozen=True, slots=True)
class QuotaDecision:
    allowed: bool
    status: QuotaStatus
    used_today: int
    daily_limit: int
    retry_after_seconds: int | None = None


class DailyQuotaGuard:
    """UTC daily quota guard enforcing ADR-008 85% warning / 95% circuit-open caps."""

    def __init__(
        self,
        *,
        daily_limit: int = DEFAULT_DAILY_QUOTA_LIMIT,
        warn_ratio: float = DEFAULT_QUOTA_WARN_RATIO,
        open_ratio: float = DEFAULT_QUOTA_OPEN_RATIO,
    ) -> None:
        if daily_limit < 1:
            raise ValueError("daily_limit must be >= 1.")
        if not (0.0 < warn_ratio < open_ratio <= 1.0):
            raise ValueError("Expected 0 < warn_ratio < open_ratio <= 1.0.")
        self._daily_limit = daily_limit
        self._warn_threshold = max(1, math.floor(daily_limit * warn_ratio))
        self._open_threshold = max(self._warn_threshold, math.ceil(daily_limit * open_ratio))
        self._day_counts: dict[tuple[str, date], int] = {}

    def check_and_consume(
        self,
        provider: str,
        *,
        now: datetime,
        cost: int = 1,
    ) -> QuotaDecision:
        now_utc = now.astimezone(UTC)
        today = now_utc.date()
        # Prune older UTC dates to keep memory bounded across long process lifetimes.
        stale_keys = [k for k in self._day_counts if k[1] < today]
        for k in stale_keys:
            self._day_counts.pop(k, None)

        key = (provider, today)
        used = self._day_counts.get(key, 0)
        if used >= self._open_threshold:
            next_midnight = datetime(today.year, today.month, today.day, tzinfo=UTC) + timedelta(
                days=1
            )
            retry_after = max(1, math.ceil((next_midnight - now_utc).total_seconds()))
            return QuotaDecision(
                allowed=False,
                status="OPEN",
                used_today=used,
                daily_limit=self._daily_limit,
                retry_after_seconds=retry_after,
            )

        next_used = used + max(1, cost)
        self._day_counts[key] = next_used
        status: QuotaStatus = "WARNING" if next_used >= self._warn_threshold else "OK"
        return QuotaDecision(
            allowed=True,
            status=status,
            used_today=next_used,
            daily_limit=self._daily_limit,
        )

    def current_usage(self, provider: str, *, now: datetime) -> int:
        return self._day_counts.get((provider, now.astimezone(UTC).date()), 0)


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    remaining: int
    retry_after_seconds: int | None = None


class AccountRateLimiter:
    """In-process per-account sliding-window rate limiter for map/routing endpoints."""

    def __init__(
        self,
        *,
        max_requests: int = DEFAULT_RATE_LIMIT_MAX_REQUESTS,
        window_seconds: int = DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1.")
        if window_seconds < 1:
            raise ValueError("window_seconds must be >= 1.")
        self._max_requests = max_requests
        self._window = timedelta(seconds=window_seconds)
        self._buckets: dict[str, deque[datetime]] = {}

    def check_and_record(self, account_id: str, *, now: datetime) -> RateLimitDecision:
        now_utc = now.astimezone(UTC)
        cutoff = now_utc - self._window
        bucket = self._buckets.get(account_id)
        if bucket is None:
            bucket = deque()
            self._buckets[account_id] = bucket
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self._max_requests:
            oldest = bucket[0]
            retry_after = max(1, math.ceil(((oldest + self._window) - now_utc).total_seconds()))
            return RateLimitDecision(
                allowed=False,
                remaining=0,
                retry_after_seconds=retry_after,
            )
        bucket.append(now_utc)
        return RateLimitDecision(
            allowed=True,
            remaining=max(0, self._max_requests - len(bucket)),
        )
