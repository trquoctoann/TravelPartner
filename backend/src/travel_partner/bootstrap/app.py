from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from travel_partner import __version__
from travel_partner.api.errors import register_exception_handlers
from travel_partner.api.middleware import RequestContextMiddleware
from travel_partner.bootstrap.config import AppSettings, Environment, load_app_settings
from travel_partner.core.clock import Clock, SystemUtcClock
from travel_partner.core.ports import ReadinessChecker, UnwiredReadinessChecker
from travel_partner.platform.observability import configure_logging, log_event

type HttpClientFactory = Callable[[AppSettings], httpx.AsyncClient]


@dataclass(slots=True)
class AppResources:
    """Process-scoped resources initialized and torn down by the FastAPI lifespan."""

    settings: AppSettings
    clock: Clock
    http_client: httpx.AsyncClient
    readiness_checker: ReadinessChecker
    closed: bool = False


def _default_http_client_factory(settings: AppSettings) -> httpx.AsyncClient:
    timeout = httpx.Timeout(
        connect=settings.http_connect_timeout_seconds,
        read=settings.http_read_timeout_seconds,
        write=settings.http_read_timeout_seconds,
        pool=settings.http_connect_timeout_seconds,
    )
    return httpx.AsyncClient(timeout=timeout)


def create_app(
    settings: AppSettings | None = None,
    *,
    clock: Clock | None = None,
    readiness_checker: ReadinessChecker | None = None,
    http_client_factory: HttpClientFactory | None = None,
) -> FastAPI:
    """Build the FastAPI application without triggering I/O or cloud calls at creation time."""
    resolved_settings = settings if settings is not None else load_app_settings()
    logger = configure_logging(
        level=resolved_settings.log_level.value,
        environment=resolved_settings.environment.value,
    )
    resolved_clock = clock if clock is not None else SystemUtcClock()
    resolved_checker = (
        readiness_checker if readiness_checker is not None else UnwiredReadinessChecker()
    )
    client_factory = (
        http_client_factory if http_client_factory is not None else _default_http_client_factory
    )

    expose_docs = resolved_settings.environment != Environment.PRODUCTION

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        http_client = client_factory(resolved_settings)
        resources = AppResources(
            settings=resolved_settings,
            clock=resolved_clock,
            http_client=http_client,
            readiness_checker=resolved_checker,
        )
        application.state.resources = resources
        log_event(
            logger,
            logging.INFO,
            "app.started",
            config_summary=resolved_settings.redacted_summary(),
        )
        try:
            yield
        finally:
            try:
                await resources.http_client.aclose()
            finally:
                resources.closed = True
                application.state.resources = None
                log_event(logger, logging.INFO, "app.stopped")

    app = FastAPI(
        title="TravelPartner API",
        version=__version__,
        description="TravelPartner backend foundation API.",
        docs_url="/docs" if expose_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if expose_docs else None,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.resources = None

    register_exception_handlers(app)

    if resolved_settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved_settings.cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Correlation-ID"],
            expose_headers=["X-Request-ID"],
        )

    app.add_middleware(
        RequestContextMiddleware,
        trusted_hosts=resolved_settings.trusted_hosts,
    )
    return app
