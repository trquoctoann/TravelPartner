"""SQLAlchemy PostGIS repositories and Unit of Work for Places, Wishlist, and Cache."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from types import TracebackType
from typing import Any, Self, cast
from uuid import UUID

from sqlalchemy import delete, func, literal_column, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.itinerary.infrastructure.repositories import (
    SqlAlchemyItineraryRepository,
)
from travel_partner.modules.places.application.ports import (
    DuplicatePlaceIdentifierError,
    DuplicateWishlistIdentifierError,
)
from travel_partner.modules.places.domain.entities import (
    LegAssignmentStatus,
    PlaceSourceType,
    StoredPlace,
    StoredTripWishlistItem,
    WishlistPriority,
)
from travel_partner.modules.places.infrastructure.models import (
    MapProviderCacheModel,
    PlaceModel,
    TripWishlistItemModel,
)
from travel_partner.modules.trips.infrastructure.repositories import SqlAlchemyTripReadRepository
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


def _to_place_entity(row: PlaceModel) -> StoredPlace:
    return StoredPlace(
        id=row.id,
        owner_account_id=row.owner_account_id,
        display_name=row.display_name,
        native_name=row.native_name,
        normalized_name=row.normalized_name,
        city=row.city,
        city_key=row.city_key,
        country_code=row.country_code,
        iana_timezone=row.iana_timezone,
        address=row.address,
        category=row.category,
        latitude=float(row.latitude) if row.latitude is not None else None,
        longitude=float(row.longitude) if row.longitude is not None else None,
        source_type=cast(PlaceSourceType, row.source_type),
        source_ref=row.source_ref,
        attribution_text=row.attribution_text,
        is_verified=bool(row.is_verified),
        opening_hours=dict(row.opening_hours_json) if row.opening_hours_json is not None else None,
        observed_at_utc=row.observed_at_utc,
        expires_at_utc=row.expires_at_utc,
        notes=row.notes,
        version=int(row.version),
        deleted_at=row.deleted_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        requires_advance_booking=bool(row.requires_advance_booking),
        advance_booking_lead_days=(
            int(row.advance_booking_lead_days)
            if row.advance_booking_lead_days is not None
            else None
        ),
        suggested_duration_minutes=(
            int(row.suggested_duration_minutes)
            if row.suggested_duration_minutes is not None
            else None
        ),
        peak_hours=dict(row.peak_hours_json) if row.peak_hours_json is not None else None,
    )


def _to_wishlist_entity(row: TripWishlistItemModel) -> StoredTripWishlistItem:
    raw_assignments = dict(row.leg_assignments_json) if row.leg_assignments_json else {}
    assignments = tuple(
        sorted((str(k), cast(LegAssignmentStatus, str(v))) for k, v in raw_assignments.items())
    )
    return StoredTripWishlistItem(
        id=row.id,
        trip_id=row.trip_id,
        scope_id=row.scope_id,
        owner_account_id=row.owner_account_id,
        place_id=row.place_id,
        city_key=row.city_key,
        priority=cast(WishlistPriority, row.priority),
        leg_assignments=assignments,
        opening_hours_override=(
            dict(row.opening_hours_override_json)
            if row.opening_hours_override_json is not None
            else None
        ),
        notes=row.notes,
        version=int(row.version),
        deleted_at=row.deleted_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _bounding_degree_radius(latitude: float, radius_meters: float) -> float:
    """Safe WGS-84 degree envelope strictly containing `radius_meters` for GiST index filtering."""
    if abs(latitude) >= 85.0:
        return 1.0
    cos_lat = max(math.cos(math.radians(latitude)), 0.05)
    return max(0.005, (radius_meters / 111_000.0) / cos_lat * 1.5)


class SqlAlchemyPlacesRepository:
    """PostGIS-backed repository for owner-scoped `places` and `trip_wishlist_items`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_place_by_id(self, *, place_id: UUID) -> StoredPlace | None:
        row = (
            await self._session.scalars(select(PlaceModel).where(PlaceModel.id == place_id))
        ).one_or_none()
        return _to_place_entity(row) if row is not None else None

    async def list_visible_places(self) -> list[StoredPlace]:
        rows = (await self._session.scalars(select(PlaceModel).order_by(PlaceModel.id.asc()))).all()
        return [_to_place_entity(r) for r in rows]

    async def find_places_by_source(
        self,
        *,
        source_type: str,
        source_ref: str,
    ) -> list[StoredPlace]:
        rows = (
            await self._session.scalars(
                select(PlaceModel)
                .where(
                    PlaceModel.deleted_at.is_(None),
                    PlaceModel.source_type == source_type,
                    PlaceModel.source_ref == source_ref,
                )
                .order_by(PlaceModel.id.asc())
            )
        ).all()
        return [_to_place_entity(r) for r in rows]

    async def find_nearby_places(
        self,
        *,
        latitude: float,
        longitude: float,
        radius_meters: float,
    ) -> list[tuple[StoredPlace, float]]:
        """Query caller's active places within exact geodesic `radius_meters` via PostGIS."""
        deg_radius = _bounding_degree_radius(latitude, radius_meters)
        distance_expr = func.ST_Distance(
            literal_column("public.places.location::geography"),
            text("ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography").bindparams(
                lon=longitude,
                lat=latitude,
            ),
        ).label("distance_meters")
        filters: list[Any] = [
            PlaceModel.deleted_at.is_(None),
            PlaceModel.location.is_not(None),
        ]
        if abs(latitude) < 85.0 and abs(longitude) < 179.0:
            # Geometry GiST pre-filter (`ix_places_location_gist`) away from poles/antimeridian.
            filters.append(
                text(
                    "ST_DWithin("
                    "public.places.location, "
                    "ST_SetSRID(ST_MakePoint(:bbox_lon, :bbox_lat), 4326), "
                    ":deg_radius"
                    ")"
                ).bindparams(
                    bbox_lon=longitude,
                    bbox_lat=latitude,
                    deg_radius=deg_radius,
                )
            )
        filters.append(
            text(
                "ST_DWithin("
                "public.places.location::geography, "
                "ST_SetSRID(ST_MakePoint(:geo_lon, :geo_lat), 4326)::geography, "
                ":radius_meters"
                ")"
            ).bindparams(
                geo_lon=longitude,
                geo_lat=latitude,
                radius_meters=radius_meters,
            )
        )
        stmt = (
            select(PlaceModel, distance_expr)
            .where(*filters)
            .order_by(literal_column("distance_meters ASC"), PlaceModel.id.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [(_to_place_entity(row[0]), float(row[1])) for row in rows]

    async def find_places_by_city_key(self, *, city_key: str) -> list[StoredPlace]:
        rows = (
            await self._session.scalars(
                select(PlaceModel)
                .where(
                    PlaceModel.deleted_at.is_(None),
                    PlaceModel.city_key == city_key,
                )
                .order_by(PlaceModel.id.asc())
            )
        ).all()
        return [_to_place_entity(r) for r in rows]

    async def create_place(self, place: StoredPlace) -> StoredPlace:
        stmt = (
            pg_insert(PlaceModel)
            .values(
                id=place.id,
                owner_account_id=place.owner_account_id,
                display_name=place.display_name,
                native_name=place.native_name,
                normalized_name=place.normalized_name,
                city=place.city,
                city_key=place.city_key,
                country_code=place.country_code,
                iana_timezone=place.iana_timezone,
                address=place.address,
                category=place.category,
                latitude=place.latitude,
                longitude=place.longitude,
                location=place.point,
                source_type=place.source_type,
                source_ref=place.source_ref,
                attribution_text=place.attribution_text,
                is_verified=place.is_verified,
                opening_hours_json=(
                    dict(place.opening_hours) if place.opening_hours is not None else None
                ),
                requires_advance_booking=place.requires_advance_booking,
                advance_booking_lead_days=place.advance_booking_lead_days,
                suggested_duration_minutes=place.suggested_duration_minutes,
                peak_hours_json=(dict(place.peak_hours) if place.peak_hours is not None else None),
                observed_at_utc=place.observed_at_utc,
                expires_at_utc=place.expires_at_utc,
                notes=place.notes,
                version=place.version,
                deleted_at=place.deleted_at,
                created_at=place.created_at,
                updated_at=place.updated_at,
            )
            .returning(PlaceModel)
        )
        try:
            row = (await self._session.scalars(stmt)).one()
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicatePlaceIdentifierError("Place identifier conflict.") from exc
        return _to_place_entity(row)

    async def get_wishlist_item_by_id(
        self,
        *,
        wishlist_item_id: UUID,
    ) -> StoredTripWishlistItem | None:
        row = (
            await self._session.scalars(
                select(TripWishlistItemModel).where(TripWishlistItemModel.id == wishlist_item_id)
            )
        ).one_or_none()
        return _to_wishlist_entity(row) if row is not None else None

    async def get_active_wishlist_item_for_trip_place(
        self,
        *,
        trip_id: UUID,
        place_id: UUID,
    ) -> StoredTripWishlistItem | None:
        row = (
            await self._session.scalars(
                select(TripWishlistItemModel).where(
                    TripWishlistItemModel.trip_id == trip_id,
                    TripWishlistItemModel.place_id == place_id,
                    TripWishlistItemModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        return _to_wishlist_entity(row) if row is not None else None

    async def list_wishlist_items_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredTripWishlistItem]:
        stmt = select(TripWishlistItemModel).where(TripWishlistItemModel.trip_id == trip_id)
        if not include_deleted:
            stmt = stmt.where(TripWishlistItemModel.deleted_at.is_(None))
        stmt = stmt.order_by(TripWishlistItemModel.id.asc())
        rows = (await self._session.scalars(stmt)).all()
        return [_to_wishlist_entity(r) for r in rows]

    async def list_visible_wishlist_items(self) -> list[StoredTripWishlistItem]:
        rows = (
            await self._session.scalars(
                select(TripWishlistItemModel).order_by(TripWishlistItemModel.id.asc())
            )
        ).all()
        return [_to_wishlist_entity(r) for r in rows]

    async def create_wishlist_item(
        self,
        item: StoredTripWishlistItem,
    ) -> StoredTripWishlistItem:
        stmt = (
            pg_insert(TripWishlistItemModel)
            .values(
                id=item.id,
                trip_id=item.trip_id,
                scope_id=item.scope_id,
                owner_account_id=item.owner_account_id,
                place_id=item.place_id,
                city_key=item.city_key,
                priority=item.priority,
                leg_assignments_json=item.leg_assignments_dict(),
                opening_hours_override_json=(
                    dict(item.opening_hours_override)
                    if item.opening_hours_override is not None
                    else None
                ),
                notes=item.notes,
                version=item.version,
                deleted_at=item.deleted_at,
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
            .returning(TripWishlistItemModel)
        )
        try:
            row = (await self._session.scalars(stmt)).one()
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateWishlistIdentifierError("Wishlist item conflict.") from exc
        return _to_wishlist_entity(row)

    async def update_wishlist_item(
        self,
        item: StoredTripWishlistItem,
    ) -> StoredTripWishlistItem:
        stmt = (
            update(TripWishlistItemModel)
            .where(TripWishlistItemModel.id == item.id)
            .values(
                city_key=item.city_key,
                priority=item.priority,
                leg_assignments_json=item.leg_assignments_dict(),
                opening_hours_override_json=(
                    dict(item.opening_hours_override)
                    if item.opening_hours_override is not None
                    else None
                ),
                notes=item.notes,
                version=item.version,
                deleted_at=item.deleted_at,
                updated_at=item.updated_at,
            )
            .returning(TripWishlistItemModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_wishlist_entity(row)


class SqlAlchemyMapProviderCacheRepository:
    """Server-side non-PII TTL cache backed by `public.map_provider_cache`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_fresh_entry(
        self,
        *,
        cache_key: str,
        now: datetime,
    ) -> dict[str, Any] | None:
        row = (
            await self._session.scalars(
                select(MapProviderCacheModel).where(
                    MapProviderCacheModel.cache_key == cache_key,
                    MapProviderCacheModel.expires_at > now,
                )
            )
        ).one_or_none()
        return dict(row.payload_json) if row is not None else None

    async def put_entry(
        self,
        *,
        cache_key: str,
        provider: str,
        operation: str,
        payload_json: dict[str, Any],
        cached_at: datetime,
        expires_at: datetime,
    ) -> None:
        stmt = (
            pg_insert(MapProviderCacheModel)
            .values(
                cache_key=cache_key,
                provider=provider,
                operation=operation,
                payload_json=dict(payload_json),
                cached_at=cached_at,
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=[MapProviderCacheModel.cache_key],
                set_={
                    "provider": provider,
                    "operation": operation,
                    "payload_json": dict(payload_json),
                    "cached_at": cached_at,
                    "expires_at": expires_at,
                },
            )
        )
        await self._session.execute(stmt)
        await self._session.flush()

    async def purge_expired(self, *, now: datetime) -> int:
        deleted_keys = (
            await self._session.scalars(
                delete(MapProviderCacheModel)
                .where(MapProviderCacheModel.expires_at <= now)
                .returning(MapProviderCacheModel.cache_key)
            )
        ).all()
        await self._session.flush()
        return len(deleted_keys)


class SqlAlchemyPlacesReadUnitOfWork:
    """Short transaction boundary exposing Places, Wishlist, Itinerary, and Cache repositories."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        principal: Principal,
    ) -> None:
        self._uow = SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.from_principal(principal),
        )
        self._accounts: SqlAlchemyAccountRepository | None = None
        self._sessions: SqlAlchemyAccountSessionRepository | None = None
        self._trips: SqlAlchemyTripReadRepository | None = None
        self._itinerary: SqlAlchemyItineraryRepository | None = None
        self._places: SqlAlchemyPlacesRepository | None = None
        self._cache: SqlAlchemyMapProviderCacheRepository | None = None

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemyPlacesReadUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemyPlacesReadUnitOfWork is not active.")
        return self._sessions

    @property
    def trips(self) -> SqlAlchemyTripReadRepository:
        if self._trips is None:
            raise RuntimeError("SqlAlchemyPlacesReadUnitOfWork is not active.")
        return self._trips

    @property
    def itinerary(self) -> SqlAlchemyItineraryRepository:
        if self._itinerary is None:
            raise RuntimeError("SqlAlchemyPlacesReadUnitOfWork is not active.")
        return self._itinerary

    @property
    def places(self) -> SqlAlchemyPlacesRepository:
        if self._places is None:
            raise RuntimeError("SqlAlchemyPlacesReadUnitOfWork is not active.")
        return self._places

    @property
    def cache(self) -> SqlAlchemyMapProviderCacheRepository:
        if self._cache is None:
            raise RuntimeError("SqlAlchemyPlacesReadUnitOfWork is not active.")
        return self._cache

    async def elevate_to_account(self, principal: Principal) -> None:
        await self._uow.bind_actor_context(DbActorContext.from_principal(principal))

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
    ) -> None:
        _ = (
            principal,
            action,
            target_type,
            target_id,
            before_version,
            after_version,
            request_id,
            correlation_id,
            metadata,
        )
        raise RuntimeError("PlacesReadUnitOfWork does not record audit events.")

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
        self._trips = SqlAlchemyTripReadRepository(self._uow.session)
        self._itinerary = SqlAlchemyItineraryRepository(self._uow.session)
        self._places = SqlAlchemyPlacesRepository(self._uow.session)
        self._cache = SqlAlchemyMapProviderCacheRepository(self._uow.session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            await self._uow.__aexit__(exc_type, exc, tb)
        finally:
            self._accounts = None
            self._sessions = None
            self._trips = None
            self._itinerary = None
            self._places = None
            self._cache = None


class SqlAlchemyPlacesReadUnitOfWorkFactory:
    """Factory opening RLS-bound Places/Wishlist/Cache units of work."""

    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def open_for_principal(self, principal: Principal) -> SqlAlchemyPlacesReadUnitOfWork:
        return SqlAlchemyPlacesReadUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
        )
