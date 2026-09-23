from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from travel_partner import __version__
from travel_partner.api.errors import (
    PROBLEM_MEDIA_TYPE,
    ProblemDetails,
    register_exception_handlers,
)
from travel_partner.api.middleware import (
    RequestContextMiddleware,
    UnhandledExceptionMiddleware,
)
from travel_partner.api.routes import create_health_router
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
        application.state.readiness_checker = resolved_checker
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
                application.state.readiness_checker = None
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
    app.state.readiness_checker = None

    register_exception_handlers(app)
    app.include_router(
        create_health_router(ready_timeout_seconds=resolved_settings.ready_timeout_seconds)
    )

    # Starlette wraps middleware in reverse registration order:
    # RequestContextMiddleware (outer) -> CORSMiddleware -> UnhandledExceptionMiddleware (inner).
    app.add_middleware(UnhandledExceptionMiddleware)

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

    _attach_problem_details_openapi(app)
    return app


def _attach_problem_details_openapi(app: FastAPI) -> None:
    """Normalize 503 problem responses to application/problem+json in deterministic OpenAPI."""
    original_openapi = app.openapi

    def custom_openapi() -> dict[str, object]:
        if app.openapi_schema is not None:
            return app.openapi_schema

        schema = original_openapi()
        components = schema.setdefault("components", {})
        schemas = components.setdefault("schemas", {})
        if "ProblemDetails" not in schemas:
            problem_schema = ProblemDetails.model_json_schema(
                ref_template="#/components/schemas/{model}"
            )
            defs = problem_schema.pop("$defs", {})
            for def_name, def_schema in defs.items():
                schemas.setdefault(def_name, def_schema)
            schemas["ProblemDetails"] = problem_schema

        for path_item in schema.get("paths", {}).values():
            if not isinstance(path_item, dict):
                continue
            for operation in path_item.values():
                if not isinstance(operation, dict):
                    continue
                responses = operation.get("responses", {})
                if not isinstance(responses, dict):
                    continue
                problem_resp = responses.get("503")
                if isinstance(problem_resp, dict):
                    content = problem_resp.get("content", {})
                    if isinstance(content, dict) and PROBLEM_MEDIA_TYPE in content:
                        # Remove FastAPI's auto-added application/json entry on RFC 9457 responses.
                        content.pop("application/json", None)
                        content[PROBLEM_MEDIA_TYPE] = {
                            "schema": {"$ref": "#/components/schemas/ProblemDetails"}
                        }

        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]
