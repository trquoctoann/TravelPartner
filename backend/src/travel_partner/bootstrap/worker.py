from __future__ import annotations

import asyncio
import logging
import os
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from travel_partner.bootstrap.config import WorkerSettings, load_worker_settings
from travel_partner.bootstrap.worker_handlers import register_production_worker_handlers
from travel_partner.core.clock import Clock, SystemUtcClock
from travel_partner.modules.itinerary.domain.temporal import DEFAULT_TZ_PROVIDER, TzProvider
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.metrics import WorkerMetrics, WorkerMetricsServer
from travel_partner.platform.observability import (
    close_log_file_handlers,
    configure_logging,
    log_event,
)
from travel_partner.platform.outbox import (
    DEFERRED_OUTBOX_EVENT_TYPES,
    JobHandlerRegistry,
    JobRunner,
    OutboxDispatcher,
    PeriodicJobScheduler,
    collect_trip_lifecycle_snapshot,
    collect_worker_standing_snapshots,
    sync_worker_schedules,
)
from travel_partner.platform.worker_db import validate_worker_database_role


def default_worker_id() -> str:
    host = socket.gethostname()[:32] or "host"
    return f"worker-{host}-{os.getpid()}-{uuid4().hex[:8]}"


@dataclass(slots=True)
class WorkerResources:
    """Process-scoped resources initialized and torn down by WorkerRuntime.lifespan()."""

    settings: WorkerSettings
    clock: Clock
    worker_id: str
    registry: JobHandlerRegistry
    metrics: WorkerMetrics
    db_engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    scheduler: PeriodicJobScheduler
    dispatcher: OutboxDispatcher
    runner: JobRunner
    metrics_server: WorkerMetricsServer | None = None
    closed: bool = False


class WorkerRuntime:
    """Composition root for the standalone background worker process (pure at construction)."""

    def __init__(
        self,
        settings: WorkerSettings,
        *,
        clock: Clock | None = None,
        registry: JobHandlerRegistry | None = None,
        metrics: WorkerMetrics | None = None,
        metrics_server_port_override: int | None = None,
        worker_id: str | None = None,
        handler_timeout_seconds: float | None = None,
        enable_heartbeat: bool = True,
        heartbeat_interval_seconds: float | None = None,
        heartbeat_timeout_seconds: float | None = None,
        scheduler_lease_seconds: int | float = 30,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
        register_default_handlers: bool | None = None,
        sync_schedules_on_startup: bool | None = None,
    ) -> None:
        self._settings = settings
        self._clock = clock if clock is not None else SystemUtcClock()
        self._custom_registry_supplied = registry is not None
        self._registry = registry if registry is not None else JobHandlerRegistry()
        self._tz_provider = tz_provider
        self._register_default_handlers = (
            register_default_handlers
            if register_default_handlers is not None
            else (not self._custom_registry_supplied)
        )
        self._sync_schedules_on_startup = (
            sync_schedules_on_startup
            if sync_schedules_on_startup is not None
            else (not self._custom_registry_supplied)
        )
        self._metrics = metrics if metrics is not None else WorkerMetrics()
        self._metrics_server_port_override = metrics_server_port_override
        self._worker_id = worker_id if worker_id is not None else default_worker_id()
        self._handler_timeout_seconds = handler_timeout_seconds
        self._enable_heartbeat = enable_heartbeat
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._heartbeat_timeout_seconds = heartbeat_timeout_seconds
        self._scheduler_lease_seconds = scheduler_lease_seconds
        self._logger = configure_logging(
            level=settings.log_level.value,
            environment=settings.environment.value,
            service="travel-partner-worker",
            log_file_path=settings.log_file_path,
            log_file_max_bytes=settings.log_file_max_bytes,
            log_file_backup_count=settings.log_file_backup_count,
        )
        self._resources: WorkerResources | None = None

    @property
    def settings(self) -> WorkerSettings:
        return self._settings

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def metrics(self) -> WorkerMetrics:
        return self._metrics

    @property
    def resources(self) -> WorkerResources | None:
        return self._resources

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[WorkerResources]:
        """Initialize DB pool, dispatcher, job runner, and optional private metrics server."""
        if not self._settings.database_enabled or self._settings.database_url is None:
            raise RuntimeError(
                "Worker requires TP_DATABASE_ENABLED=true and a configured TP_DATABASE_URL."
            )

        db_engine = create_async_db_engine(
            self._settings.database_url.get_secret_value(),
            pool_size=self._settings.db_pool_size,
            max_overflow=self._settings.db_max_overflow,
            connect_timeout_seconds=self._settings.db_connect_timeout_seconds,
        )
        try:
            await validate_worker_database_role(
                db_engine,
                expected_role=self._settings.worker_db_role,
            )
        except BaseException:
            await db_engine.dispose()
            raise
        session_factory = create_session_factory(db_engine)
        # Register production handlers BEFORE enabling/syncing recurring schedules so zero jobs
        # can ever be dispatched before their real handler is registered.
        active_registry = self._registry
        if self._register_default_handlers:
            if not self._custom_registry_supplied:
                active_registry = JobHandlerRegistry()
            register_production_worker_handlers(
                active_registry,
                session_factory=session_factory,
                clock=self._clock,
                settings=self._settings,
                tz_provider=self._tz_provider,
            )

        if self._sync_schedules_on_startup:
            try:
                await sync_worker_schedules(
                    session_factory,
                    enabled_schedules=self._settings.worker_enabled_schedules,
                    clock=self._clock,
                )
            except BaseException:
                await db_engine.dispose()
                raise

        scheduler = PeriodicJobScheduler(
            session_factory,
            clock=self._clock,
            worker_id=self._worker_id,
            batch_size=self._settings.worker_batch_size,
            lease_seconds=self._scheduler_lease_seconds,
            default_max_attempts=self._settings.worker_max_attempts,
            metrics=self._metrics,
        )
        dispatcher = OutboxDispatcher(
            session_factory,
            clock=self._clock,
            worker_id=self._worker_id,
            batch_size=self._settings.worker_batch_size,
            default_max_attempts=self._settings.worker_max_attempts,
            deferred_event_types=DEFERRED_OUTBOX_EVENT_TYPES,
            metrics=self._metrics,
        )
        runner = JobRunner(
            session_factory,
            registry=active_registry,
            clock=self._clock,
            worker_id=self._worker_id,
            batch_size=self._settings.worker_batch_size,
            lease_seconds=self._settings.worker_lease_seconds,
            backoff_base_seconds=self._settings.worker_backoff_base_seconds,
            backoff_max_seconds=self._settings.worker_backoff_max_seconds,
            handler_timeout_seconds=self._handler_timeout_seconds,
            enable_heartbeat=self._enable_heartbeat,
            heartbeat_interval_seconds=self._heartbeat_interval_seconds,
            heartbeat_timeout_seconds=self._heartbeat_timeout_seconds,
            metrics=self._metrics,
        )

        metrics_server: WorkerMetricsServer | None = None
        effective_metrics_port = (
            self._metrics_server_port_override
            if self._metrics_server_port_override is not None
            else self._settings.worker_metrics_port
        )
        try:
            if self._settings.metrics_enabled and effective_metrics_port is not None:
                metrics_server = WorkerMetricsServer(
                    metrics=self._metrics,
                    host=self._settings.worker_metrics_host,
                    port=effective_metrics_port,
                    db_engine=db_engine,
                )
                await metrics_server.start()
        except BaseException:
            try:
                if metrics_server is not None:
                    await metrics_server.close()
            finally:
                await db_engine.dispose()
            raise

        resources = WorkerResources(
            settings=self._settings,
            clock=self._clock,
            worker_id=self._worker_id,
            registry=active_registry,
            metrics=self._metrics,
            db_engine=db_engine,
            session_factory=session_factory,
            scheduler=scheduler,
            dispatcher=dispatcher,
            runner=runner,
            metrics_server=metrics_server,
        )
        self._resources = resources
        try:
            # Prime standing gauges immediately on startup so unresolved DLQ/overdue counts survive
            # worker restarts before the first poll sleep; swallow transient errors safely.
            try:
                await collect_worker_standing_snapshots(
                    session_factory,
                    clock=self._clock,
                    metrics=self._metrics,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log_event(
                    self._logger,
                    logging.WARNING,
                    "worker.initial_metrics_snapshot_failed",
                    stage="runner",
                    worker_id=self._worker_id,
                    outcome="error",
                    exception_type=type(exc).__name__,
                )
            log_event(
                self._logger,
                logging.INFO,
                "worker.started",
                worker_id=self._worker_id,
                config_summary=self._settings.redacted_summary(),
            )
            yield resources
        finally:
            try:
                if metrics_server is not None:
                    await metrics_server.close()
            finally:
                try:
                    await db_engine.dispose()
                finally:
                    resources.closed = True
                    self._resources = None
                    log_event(
                        self._logger,
                        logging.INFO,
                        "worker.stopped",
                        worker_id=self._worker_id,
                    )
                    if self._settings.log_file_path is not None:
                        close_log_file_handlers(self._settings.log_file_path)

    async def run_cycle(
        self,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> tuple[int, list[str]]:
        """Execute one scheduler tick, dispatcher batch, and runner batch in active lifespan."""
        resources = self._resources
        if resources is None:
            raise RuntimeError(
                "WorkerRuntime is not active; enter it with 'async with lifespan()'."
            )
        if stop_event is not None and stop_event.is_set():
            return 0, []
        await resources.scheduler.tick(stop_event=stop_event)
        dispatched = await resources.dispatcher.dispatch_batch(stop_event=stop_event)
        outcomes = await resources.runner.run_batch(stop_event=stop_event)
        if not (stop_event is not None and stop_event.is_set()):
            await collect_trip_lifecycle_snapshot(
                resources.session_factory,
                clock=self._clock,
                metrics=self._metrics,
            )
        return dispatched, outcomes

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Continuously poll scheduler, outbox, and job queues with graceful drain on stop."""
        stop = stop_event if stop_event is not None else asyncio.Event()
        async with self.lifespan() as resources:
            while not stop.is_set():
                scheduled = 0
                dispatched = 0
                outcomes: list[str] = []

                if not stop.is_set():
                    try:
                        scheduled = await resources.scheduler.tick(stop_event=stop)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log_event(
                            self._logger,
                            logging.ERROR,
                            "worker.poll_failed",
                            stage="scheduler",
                            worker_id=self._worker_id,
                            outcome="error",
                            exception_type=type(exc).__name__,
                        )

                if not stop.is_set():
                    try:
                        dispatched = await resources.dispatcher.dispatch_batch(stop_event=stop)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log_event(
                            self._logger,
                            logging.ERROR,
                            "worker.poll_failed",
                            stage="dispatcher",
                            worker_id=self._worker_id,
                            outcome="error",
                            exception_type=type(exc).__name__,
                        )

                if not stop.is_set():
                    try:
                        outcomes = await resources.runner.run_batch(stop_event=stop)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log_event(
                            self._logger,
                            logging.ERROR,
                            "worker.poll_failed",
                            stage="runner",
                            worker_id=self._worker_id,
                            outcome="error",
                            exception_type=type(exc).__name__,
                        )

                if not stop.is_set():
                    try:
                        await collect_trip_lifecycle_snapshot(
                            resources.session_factory,
                            clock=self._clock,
                            metrics=self._metrics,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log_event(
                            self._logger,
                            logging.ERROR,
                            "worker.poll_failed",
                            stage="scheduler",
                            worker_id=self._worker_id,
                            outcome="error",
                            exception_type=type(exc).__name__,
                        )

                if stop.is_set():
                    break

                # Immediately poll again when work was found; otherwise wait for poll interval.
                if scheduled == 0 and dispatched == 0 and not outcomes:
                    try:
                        await asyncio.wait_for(
                            stop.wait(),
                            timeout=self._settings.worker_poll_seconds,
                        )
                    except TimeoutError:
                        continue


def create_worker_runtime(
    settings: WorkerSettings | None = None,
    *,
    clock: Clock | None = None,
    registry: JobHandlerRegistry | None = None,
    metrics: WorkerMetrics | None = None,
    metrics_server_port_override: int | None = None,
    worker_id: str | None = None,
    handler_timeout_seconds: float | None = None,
    enable_heartbeat: bool = True,
    heartbeat_interval_seconds: float | None = None,
    heartbeat_timeout_seconds: float | None = None,
    scheduler_lease_seconds: int | float = 30,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    register_default_handlers: bool | None = None,
    sync_schedules_on_startup: bool | None = None,
) -> WorkerRuntime:
    """Build WorkerRuntime without opening database connections or running I/O on construction."""
    resolved = settings if settings is not None else load_worker_settings()
    return WorkerRuntime(
        resolved,
        clock=clock,
        registry=registry,
        metrics=metrics,
        metrics_server_port_override=metrics_server_port_override,
        worker_id=worker_id,
        handler_timeout_seconds=handler_timeout_seconds,
        enable_heartbeat=enable_heartbeat,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        heartbeat_timeout_seconds=heartbeat_timeout_seconds,
        scheduler_lease_seconds=scheduler_lease_seconds,
        tz_provider=tz_provider,
        register_default_handlers=register_default_handlers,
        sync_schedules_on_startup=sync_schedules_on_startup,
    )
