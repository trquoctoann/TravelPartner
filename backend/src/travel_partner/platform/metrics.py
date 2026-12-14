from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections.abc import Collection, Iterable
from datetime import datetime
from typing import Any

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from travel_partner.core.errors import ErrorCode

HTTP_LATENCY_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.0,
    3.0,
    5.0,
    10.0,
)
PROVIDER_LATENCY_BUCKETS: tuple[float, ...] = (
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
)
WORKER_JOB_LATENCY_BUCKETS: tuple[float, ...] = (
    0.01,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
)

_ALLOWED_HTTP_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
_ALLOWED_COMPONENTS: frozenset[str] = frozenset(
    {"api", "auth", "database", "storage", "worker", "other"}
)
_ALLOWED_ERROR_CODES: frozenset[str] = frozenset(
    {code.value for code in ErrorCode}
    | {
        "STORAGE_ERROR",
        "DB_TIMEOUT",
        "DB_ERROR",
        "JWKS_UNAVAILABLE",
        "OTHER",
    }
)
_ALLOWED_DB_POOLS: frozenset[str] = frozenset({"runtime", "worker", "other"})
_ALLOWED_PROVIDERS: frozenset[str] = frozenset({"local", "supabase", "s3", "jwks", "other"})
_ALLOWED_PROVIDER_OPERATIONS: frozenset[str] = frozenset(
    {"put", "download", "stat", "delete", "sign_url", "fetch_jwks", "other"}
)
_ALLOWED_PROVIDER_OUTCOMES: frozenset[str] = frozenset(
    {
        "success",
        "existing",
        "not_found",
        "not_found_ok",
        "conflict",
        "transient_error",
        "timeout",
        "error",
        "other",
    }
)
_ALLOWED_WORKER_STAGES: frozenset[str] = frozenset({"dispatcher", "runner", "scheduler"})
_ALLOWED_WORKER_OUTCOMES: frozenset[str] = frozenset(
    {"success", "retry", "dead_letter", "lease_lost", "other"}
)
_ALLOWED_MAP_PROVIDERS: frozenset[str] = frozenset(
    {"geoapify", "photon", "nominatim", "ors", "haversine", "none", "other"}
)
_ALLOWED_MAP_OPERATIONS: frozenset[str] = frozenset({"search", "reverse", "route", "other"})
_ALLOWED_MAP_OUTCOMES: frozenset[str] = frozenset(
    {"success", "cache_hit", "fallback", "disabled", "error", "other"}
)
_ALLOWED_MAP_ERROR_REASONS: frozenset[str] = frozenset(
    {
        "timeout",
        "rate_limited",
        "upstream_5xx",
        "network_error",
        "invalid_response",
        "circuit_open",
        "quota_exhausted",
        "quota_warning",
        "account_rate_limited",
        "disabled",
        "other",
    }
)
_SAFE_TYPE_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_WORKER_METRICS_REQUEST_BYTES = 8192
_WORKER_METRICS_READ_TIMEOUT_SECONDS = 2.0


def normalize_http_method_label(raw_method: Any) -> str:
    """Normalize HTTP method into a bounded Prometheus label set with 'other' fallback."""
    if isinstance(raw_method, str):
        upper = raw_method.upper()
        if upper in _ALLOWED_HTTP_METHODS:
            return upper
    return "other"


def normalize_http_status_label(status_code: int) -> str:
    """Normalize HTTP status codes into bounded 3-digit string labels."""
    if (
        not isinstance(status_code, bool)
        and isinstance(status_code, int)
        and 100 <= status_code <= 599
    ):
        return str(status_code)
    return "unknown"


def _clamp_non_negative(value: float) -> float:
    if not math.isfinite(value) or value < 0.0:
        return 0.0
    return value


def _read_pool_snapshot(engine: Any) -> tuple[int, int, int] | None:
    """Read in-memory SQLAlchemy pool gauges without opening connections or running SQL."""
    pool = getattr(engine, "pool", None)
    if pool is None:
        return None
    checkedin_fn = getattr(pool, "checkedin", None)
    checkedout_fn = getattr(pool, "checkedout", None)
    overflow_fn = getattr(pool, "overflow", None)
    if not (callable(checkedin_fn) and callable(checkedout_fn)):
        return None
    try:
        checked_in = max(0, int(checkedin_fn()))
        checked_out = max(0, int(checkedout_fn()))
        overflow = max(0, int(overflow_fn())) if callable(overflow_fn) else 0
    except Exception:
        return None
    return checked_in, checked_out, overflow


class ApiMetrics:
    """Per-app isolated Prometheus registry implementing the API observability contract."""

    def __init__(self) -> None:
        self._registry = CollectorRegistry(auto_describe=True)
        self.http_requests_total = Counter(
            "http_requests_total",
            "Total completed HTTP requests partitioned by method, route template, and status.",
            labelnames=("method", "route", "status_code"),
            registry=self._registry,
        )
        self.http_request_duration_seconds = Histogram(
            "http_request_duration_seconds",
            "HTTP request handling latency in seconds partitioned by method and route template.",
            labelnames=("method", "route"),
            buckets=HTTP_LATENCY_BUCKETS,
            registry=self._registry,
        )
        self.http_requests_in_progress = Gauge(
            "http_requests_in_progress",
            "Number of HTTP requests currently executing.",
            labelnames=("method", "route"),
            registry=self._registry,
        )
        self.application_errors_total = Counter(
            "application_errors_total",
            "Total classified application errors partitioned by component and error code.",
            labelnames=("component", "error_code"),
            registry=self._registry,
        )
        self.db_pool_connections = Gauge(
            "db_pool_connections",
            "In-process SQLAlchemy pool connection states (does not represent DB server totals).",
            labelnames=("state",),
            registry=self._registry,
        )
        self.db_pool_timeouts_total = Counter(
            "db_pool_timeouts_total",
            "Total database connection pool checkout or readiness timeouts.",
            labelnames=("pool",),
            registry=self._registry,
        )
        self.provider_requests_total = Counter(
            "provider_requests_total",
            "Total external/storage provider adapter operations by provider, operation, outcome.",
            labelnames=("provider", "operation", "outcome"),
            registry=self._registry,
        )
        self.provider_request_duration_seconds = Histogram(
            "provider_request_duration_seconds",
            "Duration of external/storage provider adapter operations in seconds.",
            labelnames=("provider", "operation"),
            buckets=PROVIDER_LATENCY_BUCKETS,
            registry=self._registry,
        )
        self.tp_map_provider_requests_total = Counter(
            "tp_map_provider_requests_total",
            "Total map, geocoding, and routing provider requests by provider, operation, outcome.",
            labelnames=("provider", "operation", "outcome"),
            registry=self._registry,
        )
        self.tp_map_provider_errors_total = Counter(
            "tp_map_provider_errors_total",
            "Total map, geocoding, and routing provider errors and guard events by reason.",
            labelnames=("provider", "operation", "reason"),
            registry=self._registry,
        )
        self.tp_map_provider_cache_hits_total = Counter(
            "tp_map_provider_cache_hits_total",
            "Total non-PII server-side cache hits for map, geocoding, and routing operations.",
            labelnames=("provider", "operation"),
            registry=self._registry,
        )

        # Initialize finite DB pool states to 0 so dashboards do not treat idle pools as missing.
        for state in ("checked_in", "checked_out", "overflow"):
            self.db_pool_connections.labels(state=state).set(0)

    @property
    def registry(self) -> CollectorRegistry:
        return self._registry

    def inc_http_in_progress(self, *, method: str, route: str) -> tuple[str, str]:
        method_label = normalize_http_method_label(method)
        route_label = route if route else "unmatched"
        self.http_requests_in_progress.labels(method=method_label, route=route_label).inc()
        return method_label, route_label

    def dec_http_in_progress(self, *, method_label: str, route_label: str) -> None:
        self.http_requests_in_progress.labels(method=method_label, route=route_label).dec()

    def observe_http_request(
        self,
        *,
        method: str,
        route: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        method_label = normalize_http_method_label(method)
        route_label = route if route else "unmatched"
        status_label = normalize_http_status_label(status_code)
        self.http_requests_total.labels(
            method=method_label,
            route=route_label,
            status_code=status_label,
        ).inc()
        self.http_request_duration_seconds.labels(
            method=method_label,
            route=route_label,
        ).observe(_clamp_non_negative(duration_seconds))

    def record_application_error(self, *, component: str, error_code: str) -> None:
        comp_label = component if component in _ALLOWED_COMPONENTS else "other"
        code_label = error_code if error_code in _ALLOWED_ERROR_CODES else "OTHER"
        self.application_errors_total.labels(
            component=comp_label,
            error_code=code_label,
        ).inc()

    def record_db_pool_timeout(self, *, pool: str = "runtime") -> None:
        pool_label = pool if pool in _ALLOWED_DB_POOLS else "other"
        self.db_pool_timeouts_total.labels(pool=pool_label).inc()

    def refresh_db_pool_snapshot(self, engine: Any | None) -> None:
        """Update in-memory DB pool gauges from SQLAlchemy pool properties without running SQL."""
        if engine is None:
            return
        snapshot = _read_pool_snapshot(engine)
        if snapshot is None:
            return
        checked_in, checked_out, overflow = snapshot
        self.db_pool_connections.labels(state="checked_in").set(checked_in)
        self.db_pool_connections.labels(state="checked_out").set(checked_out)
        self.db_pool_connections.labels(state="overflow").set(overflow)

    def observe_provider_request(
        self,
        provider: str,
        operation: str,
        outcome: str,
        duration_seconds: float,
    ) -> None:
        provider_label = provider if provider in _ALLOWED_PROVIDERS else "other"
        op_label = operation if operation in _ALLOWED_PROVIDER_OPERATIONS else "other"
        outcome_label = outcome if outcome in _ALLOWED_PROVIDER_OUTCOMES else "other"
        self.provider_requests_total.labels(
            provider=provider_label,
            operation=op_label,
            outcome=outcome_label,
        ).inc()
        self.provider_request_duration_seconds.labels(
            provider=provider_label,
            operation=op_label,
        ).observe(_clamp_non_negative(duration_seconds))

    def observe_map_provider_request(
        self,
        *,
        provider: str,
        operation: str,
        outcome: str,
    ) -> None:
        prov_label = provider if provider in _ALLOWED_MAP_PROVIDERS else "other"
        op_label = operation if operation in _ALLOWED_MAP_OPERATIONS else "other"
        out_label = outcome if outcome in _ALLOWED_MAP_OUTCOMES else "other"
        self.tp_map_provider_requests_total.labels(
            provider=prov_label,
            operation=op_label,
            outcome=out_label,
        ).inc()

    def observe_map_provider_error(
        self,
        *,
        provider: str,
        operation: str,
        reason: str,
    ) -> None:
        prov_label = provider if provider in _ALLOWED_MAP_PROVIDERS else "other"
        op_label = operation if operation in _ALLOWED_MAP_OPERATIONS else "other"
        reason_label = reason if reason in _ALLOWED_MAP_ERROR_REASONS else "other"
        self.tp_map_provider_errors_total.labels(
            provider=prov_label,
            operation=op_label,
            reason=reason_label,
        ).inc()

    def observe_map_provider_cache_hit(
        self,
        *,
        provider: str,
        operation: str,
    ) -> None:
        prov_label = provider if provider in _ALLOWED_MAP_PROVIDERS else "other"
        op_label = operation if operation in _ALLOWED_MAP_OPERATIONS else "other"
        self.tp_map_provider_cache_hits_total.labels(
            provider=prov_label,
            operation=op_label,
        ).inc()

    def render_prometheus(self) -> tuple[bytes, str]:
        return generate_latest(self._registry), CONTENT_TYPE_LATEST


class WorkerMetrics:
    """Per-worker isolated Prometheus registry for two-stage outbox/job observability."""

    def __init__(
        self,
        *,
        allowed_event_types: Collection[str] | None = None,
        allowed_job_types: Collection[str] | None = None,
        max_dynamic_types: int = 64,
    ) -> None:
        if max_dynamic_types < 1:
            raise ValueError("max_dynamic_types must be at least 1.")
        self._registry = CollectorRegistry(auto_describe=True)
        self._allowed_event_types: frozenset[str] | None = (
            frozenset(allowed_event_types) if allowed_event_types is not None else None
        )
        self._allowed_job_types: frozenset[str] | None = (
            frozenset(allowed_job_types) if allowed_job_types is not None else None
        )
        self._max_dynamic_types = max_dynamic_types
        self._seen_event_types: set[str] = (
            set(self._allowed_event_types) if self._allowed_event_types else set()
        )
        self._seen_job_types: set[str] = (
            set(self._allowed_job_types) if self._allowed_job_types else set()
        )

        self.outbox_pending_messages = Gauge(
            "outbox_pending_messages",
            "Count of due PENDING outbox messages waiting for dispatch.",
            labelnames=("event_type",),
            registry=self._registry,
        )
        self.outbox_oldest_undispatched_age_seconds = Gauge(
            "outbox_oldest_undispatched_age_seconds",
            "Age in seconds of the oldest due PENDING outbox message (0 only after clean poll).",
            labelnames=("event_type",),
            registry=self._registry,
        )
        self.outbox_deferred_held_messages = Gauge(
            "outbox_deferred_held_messages",
            "Standing count of durable PENDING outbox intents held for deferred R1.3 delivery.",
            labelnames=("event_type",),
            registry=self._registry,
        )
        self.job_pending = Gauge(
            "job_pending",
            "Count of due PENDING executable jobs (excluding future-scheduled jobs).",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_oldest_due_age_seconds = Gauge(
            "job_oldest_due_age_seconds",
            "Age in seconds of the oldest due PENDING executable job since available_at.",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_scheduled_future = Gauge(
            "job_scheduled_future",
            "Count of future-scheduled PENDING executable jobs (available_at > now).",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_leased_active = Gauge(
            "job_leased_active",
            "Standing count of currently LEASED background jobs.",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.job_dead_letter_count = Gauge(
            "job_dead_letter_count",
            "Standing count of unresolved DEAD_LETTER jobs (persists across worker restarts).",
            labelnames=("job_type",),
            registry=self._registry,
        )
        self.trip_lifecycle_overdue_count = Gauge(
            "trip_lifecycle_overdue_count",
            "Total eligible PLANNING/ACTIVE trips past their UTC lifecycle boundary.",
            registry=self._registry,
        )
        self.trip_lifecycle_transition_lag_seconds = Gauge(
            "trip_lifecycle_transition_lag_seconds",
            "Age in seconds of the oldest overdue trip lifecycle boundary across eligible trips.",
            registry=self._registry,
        )
        self.worker_jobs_total = Counter(
            "worker_jobs_total",
            "Total worker job attempts partitioned by job_type and bounded outcome.",
            labelnames=("job_type", "outcome"),
            registry=self._registry,
        )
        self.worker_job_duration_seconds = Histogram(
            "worker_job_duration_seconds",
            "Worker job execution duration per attempt in seconds.",
            labelnames=("job_type", "outcome"),
            buckets=WORKER_JOB_LATENCY_BUCKETS,
            registry=self._registry,
        )
        self.worker_last_heartbeat_timestamp_seconds = Gauge(
            "worker_last_heartbeat_timestamp_seconds",
            "Unix timestamp of the latest stage heartbeat (updates even when queue is idle).",
            labelnames=("stage",),
            registry=self._registry,
        )
        self.queue_last_successful_poll_timestamp_seconds = Gauge(
            "queue_last_successful_poll_timestamp_seconds",
            "Unix timestamp of the latest successful DB queue poll per worker stage.",
            labelnames=("stage",),
            registry=self._registry,
        )
        self.db_pool_connections = Gauge(
            "db_pool_connections",
            "In-process worker SQLAlchemy pool connection states.",
            labelnames=("state",),
            registry=self._registry,
        )
        self.db_pool_timeouts_total = Counter(
            "db_pool_timeouts_total",
            "Total worker database pool checkout timeouts.",
            labelnames=("pool",),
            registry=self._registry,
        )

        for state in ("checked_in", "checked_out", "overflow"):
            self.db_pool_connections.labels(state=state).set(0)

    @property
    def registry(self) -> CollectorRegistry:
        return self._registry

    def _normalize_type_label(
        self,
        raw_value: str,
        *,
        allowlist: frozenset[str] | None,
        seen: set[str],
    ) -> str:
        if not isinstance(raw_value, str) or not _SAFE_TYPE_LABEL_RE.fullmatch(raw_value):
            return "other"
        if allowlist is not None:
            return raw_value if raw_value in allowlist else "other"
        if raw_value in seen:
            return raw_value
        if len(seen) < self._max_dynamic_types:
            seen.add(raw_value)
            return raw_value
        return "other"

    def normalize_event_type(self, event_type: str) -> str:
        return self._normalize_type_label(
            event_type,
            allowlist=self._allowed_event_types,
            seen=self._seen_event_types,
        )

    def normalize_job_type(self, job_type: str) -> str:
        return self._normalize_type_label(
            job_type,
            allowlist=self._allowed_job_types,
            seen=self._seen_job_types,
        )

    def normalize_outcome(self, outcome: str) -> str:
        # Map internal runner 'succeeded' outcome to contract label 'success'.
        if outcome == "succeeded":
            return "success"
        return outcome if outcome in _ALLOWED_WORKER_OUTCOMES else "other"

    def record_stage_heartbeat(self, *, stage: str, timestamp: datetime) -> None:
        if stage not in _ALLOWED_WORKER_STAGES:
            raise ValueError(f"Unsupported worker stage: {stage!r}.")
        self.worker_last_heartbeat_timestamp_seconds.labels(stage=stage).set(timestamp.timestamp())

    def record_stage_successful_poll(self, *, stage: str, timestamp: datetime) -> None:
        if stage not in _ALLOWED_WORKER_STAGES:
            raise ValueError(f"Unsupported worker stage: {stage!r}.")
        ts = timestamp.timestamp()
        self.worker_last_heartbeat_timestamp_seconds.labels(stage=stage).set(ts)
        self.queue_last_successful_poll_timestamp_seconds.labels(stage=stage).set(ts)

    def record_job_attempt(
        self,
        *,
        job_type: str,
        outcome: str,
        duration_seconds: float | None = None,
    ) -> None:
        job_label = self.normalize_job_type(job_type)
        outcome_label = self.normalize_outcome(outcome)
        self.worker_jobs_total.labels(job_type=job_label, outcome=outcome_label).inc()
        if duration_seconds is not None:
            self.worker_job_duration_seconds.labels(
                job_type=job_label,
                outcome=outcome_label,
            ).observe(_clamp_non_negative(duration_seconds))

    def update_outbox_snapshot(
        self,
        rows: Iterable[tuple[str, int, datetime | None]],
        *,
        now: datetime,
        deferred_rows: Iterable[tuple[str, int]] | None = None,
    ) -> None:
        """Apply a successful outbox DB snapshot; never call this when polling failed."""
        counts: dict[str, int] = {}
        max_ages: dict[str, float] = {}
        deferred_counts: dict[str, int] = {}
        for event_type, raw_count, oldest_at in rows:
            label = self.normalize_event_type(event_type)
            counts[label] = counts.get(label, 0) + max(0, int(raw_count))
            age = (
                _clamp_non_negative((now - oldest_at).total_seconds())
                if oldest_at is not None
                else 0.0
            )
            max_ages[label] = max(max_ages.get(label, 0.0), age)

        if deferred_rows is not None:
            for event_type, raw_count in deferred_rows:
                label = self.normalize_event_type(event_type)
                deferred_counts[label] = deferred_counts.get(label, 0) + max(0, int(raw_count))

        # Ensure previously seen labels drop back to 0 only after a successful clean poll.
        self._seen_event_types.update(counts.keys())
        self._seen_event_types.update(deferred_counts.keys())
        for label in self._seen_event_types:
            self.outbox_pending_messages.labels(event_type=label).set(counts.get(label, 0))
            self.outbox_oldest_undispatched_age_seconds.labels(event_type=label).set(
                max_ages.get(label, 0.0)
            )
            if deferred_rows is not None:
                self.outbox_deferred_held_messages.labels(event_type=label).set(
                    deferred_counts.get(label, 0)
                )

    def update_job_snapshot(
        self,
        rows: Iterable[tuple[str, int, datetime | None]],
        *,
        now: datetime,
        future_rows: Iterable[tuple[str, int]] | None = None,
        leased_rows: Iterable[tuple[str, int]] | None = None,
        dead_letter_rows: Iterable[tuple[str, int]] | None = None,
    ) -> None:
        """Apply a successful job DB snapshot; never call this when polling failed."""
        counts: dict[str, int] = {}
        max_ages: dict[str, float] = {}
        future_counts: dict[str, int] = {}
        leased_counts: dict[str, int] = {}
        dlq_counts: dict[str, int] = {}
        for job_type, raw_count, oldest_at in rows:
            label = self.normalize_job_type(job_type)
            counts[label] = counts.get(label, 0) + max(0, int(raw_count))
            age = (
                _clamp_non_negative((now - oldest_at).total_seconds())
                if oldest_at is not None
                else 0.0
            )
            max_ages[label] = max(max_ages.get(label, 0.0), age)

        if future_rows is not None:
            for job_type, raw_count in future_rows:
                label = self.normalize_job_type(job_type)
                future_counts[label] = future_counts.get(label, 0) + max(0, int(raw_count))
        if leased_rows is not None:
            for job_type, raw_count in leased_rows:
                label = self.normalize_job_type(job_type)
                leased_counts[label] = leased_counts.get(label, 0) + max(0, int(raw_count))
        if dead_letter_rows is not None:
            for job_type, raw_count in dead_letter_rows:
                label = self.normalize_job_type(job_type)
                dlq_counts[label] = dlq_counts.get(label, 0) + max(0, int(raw_count))

        self._seen_job_types.update(counts.keys())
        self._seen_job_types.update(future_counts.keys())
        self._seen_job_types.update(leased_counts.keys())
        self._seen_job_types.update(dlq_counts.keys())
        for label in self._seen_job_types:
            self.job_pending.labels(job_type=label).set(counts.get(label, 0))
            self.job_oldest_due_age_seconds.labels(job_type=label).set(max_ages.get(label, 0.0))
            if future_rows is not None:
                self.job_scheduled_future.labels(job_type=label).set(future_counts.get(label, 0))
            if leased_rows is not None:
                self.job_leased_active.labels(job_type=label).set(leased_counts.get(label, 0))
            if dead_letter_rows is not None:
                self.job_dead_letter_count.labels(job_type=label).set(dlq_counts.get(label, 0))

    def update_trip_lifecycle_snapshot(
        self,
        *,
        overdue_count: int,
        oldest_due_lag_seconds: float,
    ) -> None:
        """Apply a successful full-set trip lifecycle overdue snapshot; never call on DB fail."""
        self.trip_lifecycle_overdue_count.set(max(0, int(overdue_count)))
        self.trip_lifecycle_transition_lag_seconds.set(_clamp_non_negative(oldest_due_lag_seconds))

    def refresh_db_pool_snapshot(self, engine: Any | None) -> None:
        if engine is None:
            return
        snapshot = _read_pool_snapshot(engine)
        if snapshot is None:
            return
        checked_in, checked_out, overflow = snapshot
        self.db_pool_connections.labels(state="checked_in").set(checked_in)
        self.db_pool_connections.labels(state="checked_out").set(checked_out)
        self.db_pool_connections.labels(state="overflow").set(overflow)

    def record_db_pool_timeout(self) -> None:
        self.db_pool_timeouts_total.labels(pool="worker").inc()

    def render_prometheus(self) -> tuple[bytes, str]:
        return generate_latest(self._registry), CONTENT_TYPE_LATEST


class WorkerMetricsServer:
    """Private loopback HTTP server serving GET/HEAD /metrics and /health/live in memory."""

    def __init__(
        self,
        *,
        metrics: WorkerMetrics,
        host: str = "127.0.0.1",
        port: int = 9101,
        db_engine: Any | None = None,
    ) -> None:
        if not host or not host.strip():
            raise ValueError("host must not be empty.")
        if isinstance(port, bool) or not isinstance(port, int) or not (0 <= port <= 65535):
            raise ValueError("port must be an integer within 0..65535.")
        self._metrics = metrics
        self._host = host.strip()
        self._port = port
        self._db_engine = db_engine
        self._server: asyncio.Server | None = None
        self._bound_port: int | None = None

    @property
    def bound_port(self) -> int | None:
        return self._bound_port

    async def start(self) -> None:
        if self._server is not None:
            return
        self._server = await asyncio.start_server(
            self._handle_connection,
            host=self._host,
            port=self._port,
        )
        sockets = self._server.sockets
        if sockets:
            sockname = sockets[0].getsockname()
            if isinstance(sockname, tuple) and len(sockname) >= 2:
                self._bound_port = int(sockname[1])

    async def close(self) -> None:
        server = self._server
        self._server = None
        self._bound_port = None
        if server is not None:
            server.close()
            await server.wait_closed()

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw = await self._read_http_head(reader)
            if not raw:
                return
            if b"\r\n\r\n" not in raw:
                await self._write_response(
                    writer,
                    status="431 Request Header Fields Too Large",
                    body=b"Request Header Fields Too Large\n",
                )
                return
            first_line = raw.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            parts = first_line.split(" ")
            if len(parts) != 3:
                await self._write_response(writer, status="400 Bad Request", body=b"Bad Request\n")
                return

            method, raw_target, version = parts
            if not version.startswith("HTTP/"):
                await self._write_response(writer, status="400 Bad Request", body=b"Bad Request\n")
                return

            path = raw_target.split("?", 1)[0]
            if path not in {"/metrics", "/health/live"}:
                await self._write_response(writer, status="404 Not Found", body=b"Not Found\n")
                return
            if method not in {"GET", "HEAD"}:
                await self._write_response(
                    writer,
                    status="405 Method Not Allowed",
                    body=b"Method Not Allowed\n",
                    extra_headers=("Allow: GET, HEAD",),
                )
                return

            if path == "/health/live":
                live_body = b'{"status":"alive"}\n'
                await self._write_response(
                    writer,
                    status="200 OK",
                    body=b"" if method == "HEAD" else live_body,
                    content_length=len(live_body),
                    content_type="application/json; charset=utf-8",
                )
                return

            # Refresh in-memory pool gauges only; never trigger DB queries on scrape.
            self._metrics.refresh_db_pool_snapshot(self._db_engine)
            payload, content_type = self._metrics.render_prometheus()
            await self._write_response(
                writer,
                status="200 OK",
                body=b"" if method == "HEAD" else payload,
                content_length=len(payload),
                content_type=content_type,
            )
        except TimeoutError:
            return
        except Exception:
            with contextlib.suppress(Exception):
                await self._write_response(
                    writer,
                    status="500 Internal Server Error",
                    body=b"Internal Server Error\n",
                )
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _read_http_head(self, reader: asyncio.StreamReader) -> bytes:
        buf = bytearray()
        async with asyncio.timeout(_WORKER_METRICS_READ_TIMEOUT_SECONDS):
            while b"\r\n\r\n" not in buf and len(buf) < _MAX_WORKER_METRICS_REQUEST_BYTES:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                buf.extend(chunk)
        return bytes(buf)

    async def _write_response(
        self,
        writer: asyncio.StreamWriter,
        *,
        status: str,
        body: bytes,
        content_length: int | None = None,
        content_type: str = "text/plain; charset=utf-8",
        extra_headers: tuple[str, ...] = (),
    ) -> None:
        length = len(body) if content_length is None else content_length
        headers = [
            f"HTTP/1.1 {status}",
            f"Content-Type: {content_type}",
            f"Content-Length: {length}",
            "Cache-Control: no-store",
            "Connection: close",
            *extra_headers,
        ]
        head_bytes = ("\r\n".join(headers) + "\r\n\r\n").encode("latin-1")
        writer.write(head_bytes)
        if body:
            writer.write(body)
        await writer.drain()
