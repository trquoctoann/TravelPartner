from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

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
from travel_partner.api.routes import (
    create_health_router,
    create_identity_router,
    create_metrics_router,
)
from travel_partner.bootstrap.config import (
    AppSettings,
    Environment,
    MapProvider,
    RoutingProvider,
    load_app_settings,
)
from travel_partner.core.auth import (
    Authorizer,
    TokenVerifier,
    UnconfiguredTokenVerifier,
)
from travel_partner.core.clock import Clock, SystemUtcClock
from travel_partner.core.ports import (
    BookingRefProtector,
    ReadinessChecker,
    UnwiredReadinessChecker,
)
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.core.storage import ObjectStorage
from travel_partner.modules.accounts.application.service import AccountsService
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountsUnitOfWorkFactory,
)
from travel_partner.modules.accounts.presentation.router import create_accounts_router
from travel_partner.modules.execution.application.service import ExecutionService
from travel_partner.modules.execution.infrastructure.repositories import (
    SqlAlchemyExecutionReadUnitOfWorkFactory,
)
from travel_partner.modules.execution.presentation.router import create_execution_router
from travel_partner.modules.exploration.application.service import ExplorationService
from travel_partner.modules.exploration.domain.entities import ROUTE_RULE_SET_VERSION
from travel_partner.modules.exploration.infrastructure.repositories import (
    SqlAlchemyExplorationReadUnitOfWorkFactory,
)
from travel_partner.modules.exploration.presentation.router import create_exploration_router
from travel_partner.modules.finance.application.service import FinanceService
from travel_partner.modules.finance.infrastructure.repositories import (
    SqlAlchemyFinanceReadUnitOfWorkFactory,
)
from travel_partner.modules.finance.presentation.router import create_finance_router
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.domain.execution_types import EXECUTION_RULE_SET_VERSION
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    TIME_RULE_SET_VERSION,
    TzProvider,
)
from travel_partner.modules.itinerary.infrastructure.repositories import (
    SqlAlchemyItineraryReadUnitOfWorkFactory,
)
from travel_partner.modules.itinerary.presentation.router import create_itinerary_router
from travel_partner.modules.places.application.ports import (
    PlaceSearchProvider,
    RoutingEstimatorProvider,
)
from travel_partner.modules.places.application.resilience import (
    AccountRateLimiter,
    DailyQuotaGuard,
    MapCircuitBreaker,
)
from travel_partner.modules.places.application.service import PlacesService
from travel_partner.modules.places.infrastructure.providers import (
    DisabledPlaceSearchAdapter,
    DisabledRoutingAdapter,
    GeoapifyPlaceSearchAdapter,
    GeoapifyRoutingAdapter,
    NominatimPlaceSearchAdapter,
    OpenRouteServiceRoutingAdapter,
    PhotonPlaceSearchAdapter,
)
from travel_partner.modules.places.infrastructure.repositories import (
    SqlAlchemyPlacesReadUnitOfWorkFactory,
)
from travel_partner.modules.places.presentation.router import create_places_router
from travel_partner.modules.sync.application.service import SyncService
from travel_partner.modules.sync.infrastructure.repositories import (
    SqlAlchemySyncIdempotencyCoordinator,
    SqlAlchemySyncUnitOfWorkFactory,
)
from travel_partner.modules.sync.presentation.router import create_sync_router
from travel_partner.modules.sync.presentation.schemas import SyncTripCommandPayload
from travel_partner.modules.trips.application.service import TripsService
from travel_partner.modules.trips.infrastructure.repositories import (
    SqlAlchemyTripsReadUnitOfWorkFactory,
)
from travel_partner.modules.trips.presentation.router import create_trips_router
from travel_partner.platform.crypto import AesGcmBookingRefProtector
from travel_partner.platform.database import (
    DatabaseReadinessChecker,
    create_async_db_engine,
    create_session_factory,
)
from travel_partner.platform.identity.jwks import JwksTokenVerifier
from travel_partner.platform.metrics import ApiMetrics
from travel_partner.platform.observability import (
    close_log_file_handlers,
    configure_logging,
    log_event,
)
from travel_partner.platform.schema_manifest import SchemaManifest, load_schema_manifest
from travel_partner.platform.storage.factory import build_object_storage

type HttpClientFactory = Callable[[AppSettings], httpx.AsyncClient]


@dataclass(slots=True)
class AppResources:
    """Process-scoped resources initialized and torn down by the FastAPI lifespan."""

    settings: AppSettings
    clock: Clock
    http_client: httpx.AsyncClient
    readiness_checker: ReadinessChecker
    token_verifier: TokenVerifier
    authorizer: Authorizer
    object_storage: ObjectStorage
    metrics: ApiMetrics
    db_engine: AsyncEngine | None = None
    session_factory: async_sessionmaker[AsyncSession] | None = None
    accounts_service: AccountsService | None = None
    trips_service: TripsService | None = None
    sync_service: SyncService | None = None
    exploration_service: ExplorationService | None = None
    itinerary_service: ItineraryService | None = None
    execution_service: ExecutionService | None = None
    finance_service: FinanceService | None = None
    places_service: PlacesService | None = None
    closed: bool = False


def _default_http_client_factory(settings: AppSettings) -> httpx.AsyncClient:
    timeout = httpx.Timeout(
        connect=settings.http_connect_timeout_seconds,
        read=settings.http_read_timeout_seconds,
        write=settings.http_read_timeout_seconds,
        pool=settings.http_connect_timeout_seconds,
    )
    return httpx.AsyncClient(timeout=timeout)


def _build_token_verifier(
    settings: AppSettings,
    *,
    http_client: httpx.AsyncClient,
    clock: Clock,
    metrics: ApiMetrics,
) -> TokenVerifier:
    if not settings.auth_enabled:
        return UnconfiguredTokenVerifier()

    # Validated by AppSettings whenever auth_enabled is True.
    if settings.auth_issuer is None or settings.auth_jwks_url is None:
        raise RuntimeError("Auth settings are incomplete despite TP_AUTH_ENABLED=true.")

    return JwksTokenVerifier(
        http_client=http_client,
        clock=clock,
        issuer=settings.auth_issuer,
        audience=settings.auth_audience,
        jwks_url=settings.auth_jwks_url,
        algorithms=[alg.value for alg in settings.auth_algorithms],
        session_id_claims=settings.auth_session_id_claims,
        jwks_ttl_seconds=settings.auth_jwks_ttl_seconds,
        jwks_refresh_cooldown_seconds=settings.auth_jwks_refresh_cooldown_seconds,
        clock_skew_seconds=settings.auth_clock_skew_seconds,
        fetch_timeout_seconds=settings.http_read_timeout_seconds,
        metric_observer=metrics.observe_provider_request,
    )


def _build_place_search_provider(
    settings: AppSettings,
    *,
    http_client: httpx.AsyncClient,
    clock: Clock,
) -> PlaceSearchProvider:
    if settings.map_provider == MapProvider.GEOAPIFY:
        if settings.geoapify_api_key is None:
            raise RuntimeError("TP_GEOAPIFY_API_KEY is missing despite TP_MAP_PROVIDER=geoapify.")
        return GeoapifyPlaceSearchAdapter(
            http_client=http_client,
            api_key=settings.geoapify_api_key.get_secret_value(),
            clock=clock,
            timeout_seconds=settings.map_provider_timeout_seconds,
        )
    if settings.map_provider == MapProvider.PHOTON:
        return PhotonPlaceSearchAdapter(
            http_client=http_client,
            clock=clock,
            timeout_seconds=settings.map_provider_timeout_seconds,
        )
    if settings.map_provider == MapProvider.NOMINATIM:
        return NominatimPlaceSearchAdapter(
            http_client=http_client,
            clock=clock,
            user_agent=settings.map_nominatim_user_agent,
            timeout_seconds=settings.map_provider_timeout_seconds,
        )
    return DisabledPlaceSearchAdapter()


def _build_routing_provider(
    settings: AppSettings,
    *,
    http_client: httpx.AsyncClient,
    clock: Clock,
) -> RoutingEstimatorProvider:
    if settings.routing_provider == RoutingProvider.GEOAPIFY:
        if settings.geoapify_api_key is None:
            raise RuntimeError(
                "TP_GEOAPIFY_API_KEY is missing despite TP_ROUTING_PROVIDER=geoapify."
            )
        return GeoapifyRoutingAdapter(
            http_client=http_client,
            api_key=settings.geoapify_api_key.get_secret_value(),
            clock=clock,
            timeout_seconds=settings.map_provider_timeout_seconds,
        )
    if settings.routing_provider == RoutingProvider.ORS:
        if settings.ors_api_key is None:
            raise RuntimeError("TP_ORS_API_KEY is missing despite TP_ROUTING_PROVIDER=ors.")
        return OpenRouteServiceRoutingAdapter(
            http_client=http_client,
            api_key=settings.ors_api_key.get_secret_value(),
            clock=clock,
            timeout_seconds=settings.map_provider_timeout_seconds,
        )
    return DisabledRoutingAdapter()


def create_app(
    settings: AppSettings | None = None,
    *,
    clock: Clock | None = None,
    readiness_checker: ReadinessChecker | None = None,
    token_verifier: TokenVerifier | None = None,
    authorizer: Authorizer | None = None,
    accounts_service: AccountsService | None = None,
    trips_service: TripsService | None = None,
    sync_service: SyncService | None = None,
    exploration_service: ExplorationService | None = None,
    itinerary_service: ItineraryService | None = None,
    execution_service: ExecutionService | None = None,
    finance_service: FinanceService | None = None,
    places_service: PlacesService | None = None,
    place_provider: PlaceSearchProvider | None = None,
    routing_provider: RoutingEstimatorProvider | None = None,
    map_circuit_breaker: MapCircuitBreaker | None = None,
    map_quota_guard: DailyQuotaGuard | None = None,
    map_rate_limiter: AccountRateLimiter | None = None,
    object_storage: ObjectStorage | None = None,
    metrics: ApiMetrics | None = None,
    schema_manifest: SchemaManifest | None = None,
    http_client_factory: HttpClientFactory | None = None,
    preview_token_signer: PreviewTokenSigner | None = None,
    booking_ref_protector: BookingRefProtector | None = None,
    route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
    time_rule_set_version: str = TIME_RULE_SET_VERSION,
    execution_rule_set_version: str = EXECUTION_RULE_SET_VERSION,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> FastAPI:
    """Build the FastAPI application without triggering I/O or cloud calls at creation time."""
    resolved_settings = settings if settings is not None else load_app_settings()
    logger = configure_logging(
        level=resolved_settings.log_level.value,
        environment=resolved_settings.environment.value,
        log_file_path=resolved_settings.log_file_path,
        log_file_max_bytes=resolved_settings.log_file_max_bytes,
        log_file_backup_count=resolved_settings.log_file_backup_count,
    )
    resolved_clock = clock if clock is not None else SystemUtcClock()
    resolved_authorizer = authorizer if authorizer is not None else R1PolicyAuthorizer()
    resolved_preview_signer = (
        preview_token_signer if preview_token_signer is not None else PreviewTokenSigner.generate()
    )
    # Each FastAPI app owns an isolated CollectorRegistry to keep tests and instances independent.
    resolved_metrics = metrics if metrics is not None else ApiMetrics()
    client_factory = (
        http_client_factory if http_client_factory is not None else _default_http_client_factory
    )

    expose_docs = resolved_settings.environment != Environment.PRODUCTION

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        http_client = client_factory(resolved_settings)
        db_engine: AsyncEngine | None = None
        session_factory: async_sessionmaker[AsyncSession] | None = None

        try:
            if resolved_settings.database_enabled:
                if resolved_settings.database_url is None:
                    raise RuntimeError("TP_DATABASE_URL is missing despite TP_DATABASE_ENABLED.")
                db_engine = create_async_db_engine(
                    resolved_settings.database_url.get_secret_value(),
                    pool_size=resolved_settings.db_pool_size,
                    max_overflow=resolved_settings.db_max_overflow,
                    connect_timeout_seconds=resolved_settings.db_connect_timeout_seconds,
                )
                session_factory = create_session_factory(db_engine)

            if readiness_checker is not None:
                active_checker: ReadinessChecker = readiness_checker
            elif db_engine is not None:
                active_manifest = (
                    schema_manifest if schema_manifest is not None else load_schema_manifest()
                )
                active_checker = DatabaseReadinessChecker(
                    engine=db_engine,
                    compatible_revisions=active_manifest.compatible_revisions,
                    timeout_seconds=resolved_settings.ready_timeout_seconds,
                    on_pool_timeout=lambda: resolved_metrics.record_db_pool_timeout(pool="runtime"),
                )
            else:
                active_checker = UnwiredReadinessChecker()

            active_verifier = (
                token_verifier
                if token_verifier is not None
                else _build_token_verifier(
                    resolved_settings,
                    http_client=http_client,
                    clock=resolved_clock,
                    metrics=resolved_metrics,
                )
            )
            active_storage = (
                object_storage
                if object_storage is not None
                else build_object_storage(
                    resolved_settings,
                    http_client=http_client,
                    metric_observer=resolved_metrics.observe_provider_request,
                )
            )
            if accounts_service is not None:
                active_accounts_service: AccountsService | None = accounts_service
            elif session_factory is not None:
                active_accounts_service = AccountsService(
                    uow_factory=SqlAlchemyAccountsUnitOfWorkFactory(
                        session_factory=session_factory,
                        clock=resolved_clock,
                    ),
                    authorizer=resolved_authorizer,
                    clock=resolved_clock,
                )
            else:
                active_accounts_service = None

            if trips_service is not None:
                active_trips_service: TripsService | None = trips_service
            elif session_factory is not None:
                active_trips_service = TripsService(
                    uow_factory=SqlAlchemyTripsReadUnitOfWorkFactory(
                        session_factory=session_factory,
                    ),
                    authorizer=resolved_authorizer,
                )
            else:
                active_trips_service = None

            resolved_booking_ref_protector: BookingRefProtector = (
                booking_ref_protector
                if booking_ref_protector is not None
                else AesGcmBookingRefProtector.from_encoded_key(
                    resolved_settings.booking_ref_encryption_key.get_secret_value()
                    if resolved_settings.booking_ref_encryption_key is not None
                    else None
                )
            )

            if sync_service is not None:
                active_sync_service: SyncService | None = sync_service
            elif session_factory is not None:
                active_sync_service = SyncService(
                    uow_factory=SqlAlchemySyncUnitOfWorkFactory(
                        session_factory=session_factory,
                        clock=resolved_clock,
                    ),
                    idempotency_coordinator=SqlAlchemySyncIdempotencyCoordinator(
                        session_factory=session_factory,
                        clock=resolved_clock,
                    ),
                    authorizer=resolved_authorizer,
                    clock=resolved_clock,
                    preview_token_signer=resolved_preview_signer,
                    booking_ref_protector=resolved_booking_ref_protector,
                    route_rule_set_version=route_rule_set_version,
                    time_rule_set_version=time_rule_set_version,
                    execution_rule_set_version=execution_rule_set_version,
                    tz_provider=tz_provider,
                )
            else:
                active_sync_service = None

            if exploration_service is not None:
                active_exploration_service: ExplorationService | None = exploration_service
            elif session_factory is not None:
                active_exploration_service = ExplorationService(
                    uow_factory=SqlAlchemyExplorationReadUnitOfWorkFactory(
                        session_factory=session_factory,
                    ),
                    authorizer=resolved_authorizer,
                    clock=resolved_clock,
                    preview_token_signer=resolved_preview_signer,
                    route_rule_set_version=route_rule_set_version,
                )
            else:
                active_exploration_service = None

            if itinerary_service is not None:
                active_itinerary_service: ItineraryService | None = itinerary_service
            elif session_factory is not None:
                active_itinerary_service = ItineraryService(
                    uow_factory=SqlAlchemyItineraryReadUnitOfWorkFactory(
                        session_factory=session_factory,
                    ),
                    authorizer=resolved_authorizer,
                    clock=resolved_clock,
                    preview_token_signer=resolved_preview_signer,
                    route_rule_set_version=route_rule_set_version,
                    time_rule_set_version=time_rule_set_version,
                    execution_rule_set_version=execution_rule_set_version,
                    tz_provider=tz_provider,
                )
            else:
                active_itinerary_service = None

            if execution_service is not None:
                active_execution_service: ExecutionService | None = execution_service
            elif session_factory is not None:
                active_execution_service = ExecutionService(
                    uow_factory=SqlAlchemyExecutionReadUnitOfWorkFactory(
                        session_factory=session_factory,
                    ),
                    authorizer=resolved_authorizer,
                    clock=resolved_clock,
                    tz_provider=tz_provider,
                )
            else:
                active_execution_service = None

            if finance_service is not None:
                active_finance_service: FinanceService | None = finance_service
            elif session_factory is not None:
                active_finance_service = FinanceService(
                    uow_factory=SqlAlchemyFinanceReadUnitOfWorkFactory(
                        session_factory=session_factory,
                    ),
                    authorizer=resolved_authorizer,
                )
            else:
                active_finance_service = None

            if places_service is not None:
                active_places_service: PlacesService | None = places_service
            elif session_factory is not None:
                active_place_provider = (
                    place_provider
                    if place_provider is not None
                    else _build_place_search_provider(
                        resolved_settings,
                        http_client=http_client,
                        clock=resolved_clock,
                    )
                )
                active_routing_provider = (
                    routing_provider
                    if routing_provider is not None
                    else _build_routing_provider(
                        resolved_settings,
                        http_client=http_client,
                        clock=resolved_clock,
                    )
                )
                active_places_service = PlacesService(
                    uow_factory=SqlAlchemyPlacesReadUnitOfWorkFactory(
                        session_factory=session_factory,
                    ),
                    authorizer=resolved_authorizer,
                    clock=resolved_clock,
                    place_provider=active_place_provider,
                    routing_provider=active_routing_provider,
                    circuit_breaker=map_circuit_breaker,
                    quota_guard=(
                        map_quota_guard
                        if map_quota_guard is not None
                        else DailyQuotaGuard(
                            daily_limit=resolved_settings.map_provider_daily_quota_limit
                        )
                    ),
                    rate_limiter=(
                        map_rate_limiter
                        if map_rate_limiter is not None
                        else AccountRateLimiter(
                            max_requests=resolved_settings.map_provider_rate_limit_max_requests,
                            window_seconds=resolved_settings.map_provider_rate_limit_window_seconds,
                        )
                    ),
                    metrics=resolved_metrics,
                )
            else:
                active_places_service = None
        except Exception:
            if db_engine is not None:
                await db_engine.dispose()
            await http_client.aclose()
            raise

        resources = AppResources(
            settings=resolved_settings,
            clock=resolved_clock,
            http_client=http_client,
            readiness_checker=active_checker,
            token_verifier=active_verifier,
            authorizer=resolved_authorizer,
            object_storage=active_storage,
            metrics=resolved_metrics,
            db_engine=db_engine,
            session_factory=session_factory,
            accounts_service=active_accounts_service,
            trips_service=active_trips_service,
            sync_service=active_sync_service,
            exploration_service=active_exploration_service,
            itinerary_service=active_itinerary_service,
            execution_service=active_execution_service,
            finance_service=active_finance_service,
            places_service=active_places_service,
        )
        application.state.resources = resources
        application.state.readiness_checker = active_checker
        application.state.token_verifier = active_verifier
        application.state.authorizer = resolved_authorizer
        application.state.object_storage = active_storage
        application.state.session_factory = session_factory
        application.state.accounts_service = active_accounts_service
        application.state.trips_service = active_trips_service
        application.state.sync_service = active_sync_service
        application.state.exploration_service = active_exploration_service
        application.state.itinerary_service = active_itinerary_service
        application.state.execution_service = active_execution_service
        application.state.finance_service = active_finance_service
        application.state.places_service = active_places_service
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
                await resources.object_storage.close()
            finally:
                try:
                    if resources.db_engine is not None:
                        await resources.db_engine.dispose()
                finally:
                    try:
                        await resources.http_client.aclose()
                    finally:
                        resources.closed = True
                        application.state.resources = None
                        application.state.readiness_checker = None
                        application.state.token_verifier = None
                        application.state.authorizer = None
                        application.state.object_storage = None
                        application.state.session_factory = None
                        application.state.accounts_service = None
                        application.state.trips_service = None
                        application.state.sync_service = None
                        application.state.exploration_service = None
                        application.state.itinerary_service = None
                        application.state.execution_service = None
                        application.state.finance_service = None
                        application.state.places_service = None
                        log_event(logger, logging.INFO, "app.stopped")
                        if resolved_settings.log_file_path is not None:
                            close_log_file_handlers(resolved_settings.log_file_path)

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
    app.state.metrics = resolved_metrics
    app.state.resources = None
    app.state.readiness_checker = None
    app.state.token_verifier = None
    app.state.authorizer = None
    app.state.object_storage = None
    app.state.session_factory = None
    app.state.accounts_service = None
    app.state.trips_service = None
    app.state.sync_service = None
    app.state.exploration_service = None
    app.state.itinerary_service = None
    app.state.execution_service = None
    app.state.finance_service = None
    app.state.places_service = None

    register_exception_handlers(app)
    app.include_router(
        create_health_router(ready_timeout_seconds=resolved_settings.ready_timeout_seconds)
    )
    app.include_router(create_identity_router())
    app.include_router(create_accounts_router())
    app.include_router(create_trips_router())
    app.include_router(create_exploration_router())
    app.include_router(create_itinerary_router())
    app.include_router(create_execution_router())
    app.include_router(create_finance_router())
    app.include_router(create_places_router())
    app.include_router(create_sync_router())
    if resolved_settings.metrics_enabled:
        app.include_router(create_metrics_router())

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
        metrics=resolved_metrics,
    )

    _attach_problem_details_openapi(app)
    return app


def _attach_problem_details_openapi(app: FastAPI) -> None:
    """Normalize RFC 9457 error responses to application/problem+json in deterministic OpenAPI."""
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

        if "SyncTripCommandPayload" not in schemas:
            trip_payload_schema = SyncTripCommandPayload.model_json_schema(
                ref_template="#/components/schemas/{model}"
            )
            defs = trip_payload_schema.pop("$defs", {})
            for def_name, def_schema in defs.items():
                schemas.setdefault(def_name, def_schema)
            # Match FastAPI's input OpenAPI rendering: omit `"default": null` so
            # nullable optional fields remain optional in generated TypeScript types.
            for prop_schema in trip_payload_schema.get("properties", {}).values():
                if isinstance(prop_schema, dict) and prop_schema.get("default") is None:
                    prop_schema.pop("default", None)
            schemas["SyncTripCommandPayload"] = trip_payload_schema

        for path_item in schema.get("paths", {}).values():
            if not isinstance(path_item, dict):
                continue
            for operation in path_item.values():
                if not isinstance(operation, dict):
                    continue
                responses = operation.get("responses", {})
                if not isinstance(responses, dict):
                    continue
                for response_obj in responses.values():
                    if not isinstance(response_obj, dict):
                        continue
                    content = response_obj.get("content", {})
                    if isinstance(content, dict) and PROBLEM_MEDIA_TYPE in content:
                        # Remove FastAPI's auto-added application/json entry on RFC 9457 responses.
                        content.pop("application/json", None)
                        content[PROBLEM_MEDIA_TYPE] = {
                            "schema": {"$ref": "#/components/schemas/ProblemDetails"}
                        }

        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]
