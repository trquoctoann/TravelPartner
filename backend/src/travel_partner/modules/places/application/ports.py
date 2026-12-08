"""Application ports for Places, Trip Wishlist, Geocoding, Routing, and Cache.

Strictly pure Python (zero FastAPI, Pydantic, SQLAlchemy, httpx, or vendor SDK imports).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import TracebackType
from typing import Any, Literal, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.application.ports import (
    AccountRepository,
    AccountSessionRepository,
)
from travel_partner.modules.itinerary.application.ports import ItineraryRepository
from travel_partner.modules.places.domain.entities import (
    GeoPoint,
    PlaceCandidate,
    RouteDurationEstimate,
    RoutingTransportMode,
    StoredPlace,
    StoredTripWishlistItem,
)
from travel_partner.modules.trips.application.ports import TripReadRepository

MapProviderErrorReason = Literal[
    "timeout",
    "rate_limited",
    "upstream_5xx",
    "network_error",
    "invalid_response",
    "disabled",
]


class DuplicatePlaceIdentifierError(Exception):
    """Raised when a place UUID collides with an existing or RLS-hidden row."""


class DuplicateWishlistIdentifierError(Exception):
    """Raised when a wishlist item UUID or active (trip_id, place_id) collides."""


class MapProviderError(Exception):
    """Sanitized upstream geocoding or routing adapter failure (zero URLs or API keys)."""

    def __init__(
        self,
        *,
        provider: str,
        reason: MapProviderErrorReason,
        detail: str,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.provider = provider
        self.reason = reason
        self.detail = detail
        self.retry_after_seconds = retry_after_seconds


class PlaceSearchProvider(Protocol):
    """ADR-008 port isolating geocoding & place search providers from domain/application."""

    @property
    def provider_name(self) -> str: ...

    @property
    def is_enabled(self) -> bool: ...

    @property
    def attribution_text(self) -> str: ...

    async def search_places(
        self,
        query: str,
        *,
        near_lat: float | None = None,
        near_lon: float | None = None,
        country_bias: str | None = None,
        language: str | None = None,
        limit: int = 5,
    ) -> list[PlaceCandidate]: ...

    async def reverse_geocode(
        self,
        latitude: float,
        longitude: float,
        *,
        language: str | None = None,
    ) -> PlaceCandidate | None: ...


class RoutingEstimatorProvider(Protocol):
    """ADR-008 port isolating road/walk routing duration estimators."""

    @property
    def provider_name(self) -> str: ...

    @property
    def is_enabled(self) -> bool: ...

    async def estimate_route(
        self,
        origin: GeoPoint,
        destination: GeoPoint,
        *,
        mode: RoutingTransportMode,
    ) -> RouteDurationEstimate | None: ...


class MapMetricsObserver(Protocol):
    """Observability callback port matching ADR-008 Prometheus map metrics."""

    def observe_map_provider_request(
        self,
        *,
        provider: str,
        operation: str,
        outcome: str,
    ) -> None: ...

    def observe_map_provider_error(
        self,
        *,
        provider: str,
        operation: str,
        reason: str,
    ) -> None: ...

    def observe_map_provider_cache_hit(
        self,
        *,
        provider: str,
        operation: str,
    ) -> None: ...


class MapProviderCacheRepository(Protocol):
    """Server-side non-PII TTL cache backed by `public.map_provider_cache`."""

    async def get_fresh_entry(
        self,
        *,
        cache_key: str,
        now: datetime,
    ) -> dict[str, Any] | None: ...

    async def put_entry(
        self,
        *,
        cache_key: str,
        provider: str,
        operation: str,
        payload_json: dict[str, Any],
        cached_at: datetime,
        expires_at: datetime,
    ) -> None: ...


class PlacesRepository(Protocol):
    """Persistence port for account-scoped Places and Trip-scoped Wishlist items."""

    async def get_place_by_id(self, *, place_id: UUID) -> StoredPlace | None: ...

    async def list_visible_places(self) -> list[StoredPlace]: ...

    async def find_places_by_source(
        self,
        *,
        source_type: str,
        source_ref: str,
    ) -> list[StoredPlace]: ...

    async def find_nearby_places(
        self,
        *,
        latitude: float,
        longitude: float,
        radius_meters: float,
    ) -> list[tuple[StoredPlace, float]]: ...

    async def find_places_by_city_key(self, *, city_key: str) -> list[StoredPlace]: ...

    async def create_place(self, place: StoredPlace) -> StoredPlace: ...

    async def get_wishlist_item_by_id(
        self,
        *,
        wishlist_item_id: UUID,
    ) -> StoredTripWishlistItem | None: ...

    async def get_active_wishlist_item_for_trip_place(
        self,
        *,
        trip_id: UUID,
        place_id: UUID,
    ) -> StoredTripWishlistItem | None: ...

    async def list_wishlist_items_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredTripWishlistItem]: ...

    async def list_visible_wishlist_items(self) -> list[StoredTripWishlistItem]: ...

    async def create_wishlist_item(
        self,
        item: StoredTripWishlistItem,
    ) -> StoredTripWishlistItem: ...

    async def update_wishlist_item(
        self,
        item: StoredTripWishlistItem,
    ) -> StoredTripWishlistItem: ...


class PlacesReadUnitOfWork(Protocol):
    """Short transaction boundary for places/wishlist reads, dedup queries, and cache I/O."""

    @property
    def accounts(self) -> AccountRepository: ...

    @property
    def sessions(self) -> AccountSessionRepository: ...

    @property
    def trips(self) -> TripReadRepository: ...

    @property
    def itinerary(self) -> ItineraryRepository: ...

    @property
    def places(self) -> PlacesRepository: ...

    @property
    def cache(self) -> MapProviderCacheRepository: ...

    async def elevate_to_account(self, principal: Principal) -> None: ...

    async def record_audit(
        self,
        *,
        principal: Principal,
        action: str,
        target_type: str,
        target_id: str,
        before_version: int | None = None,
        after_version: int | None = None,
        request_id: str | None = None,
        correlation_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...


class PlacesReadUnitOfWorkFactory(Protocol):
    """Factory opening RLS-bound UoWs for Places/Wishlist API operations."""

    def open_for_principal(self, principal: Principal) -> PlacesReadUnitOfWork: ...
