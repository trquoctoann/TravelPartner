"""SQLAlchemy ORM models for `places`, `trip_wishlist_items`, and `map_provider_cache`."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from travel_partner.modules.places.domain.entities import GeoPoint
from travel_partner.modules.places.infrastructure.geo import EwkbPointType
from travel_partner.platform.models import Base


class PlaceModel(Base):
    """Account-owned Place snapshot (verified provider or private Unverified manual entry)."""

    __tablename__ = "places"
    __table_args__ = (
        UniqueConstraint("id", "owner_account_id", name="uq_places_id_owner"),
        CheckConstraint("btrim(display_name) <> ''", name="display_name_non_blank"),
        CheckConstraint("btrim(normalized_name) <> ''", name="normalized_name_non_blank"),
        CheckConstraint("btrim(city) <> ''", name="city_non_blank"),
        CheckConstraint("btrim(city_key) <> ''", name="city_key_non_blank"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="country_code_upper"),
        CheckConstraint("btrim(iana_timezone) <> ''", name="iana_timezone_non_blank"),
        CheckConstraint(
            "latitude IS NULL OR (latitude >= -90.0 AND latitude <= 90.0)",
            name="latitude_wgs84",
        ),
        CheckConstraint(
            "longitude IS NULL OR (longitude >= -180.0 AND longitude <= 180.0)",
            name="longitude_wgs84",
        ),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)",
            name="lat_lon_pair_consistent",
        ),
        CheckConstraint(
            "(latitude IS NULL) = (location IS NULL)",
            name="coords_location_consistent",
        ),
        CheckConstraint(
            "source_type IN ('PROVIDER_GEOAPIFY', 'PROVIDER_PHOTON', 'PROVIDER_NOMINATIM', "
            "'MANUAL_USER', 'MANUAL_OVERRIDE')",
            name="source_type_allowed",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "advance_booking_lead_days IS NULL OR advance_booking_lead_days BETWEEN 0 AND 365",
            name="advance_booking_lead_days_range",
        ),
        CheckConstraint(
            "suggested_duration_minutes IS NULL OR suggested_duration_minutes BETWEEN 5 AND 1440",
            name="suggested_duration_range",
        ),
        Index("ix_places_owner", "owner_account_id"),
        Index(
            "ix_places_owner_city",
            "owner_account_id",
            "city_key",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_places_owner_source",
            "owner_account_id",
            "source_type",
            "source_ref",
            postgresql_where=text("source_ref IS NOT NULL AND deleted_at IS NULL"),
        ),
        Index("ix_places_location_gist", "location", postgresql_using="gist"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    owner_account_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    native_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    normalized_name: Mapped[str] = mapped_column(String(240), nullable=False)
    city: Mapped[str] = mapped_column(String(120), nullable=False)
    city_key: Mapped[str] = mapped_column(String(160), nullable=False)
    country_code: Mapped[str] = mapped_column(String(2), nullable=False)
    iana_timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    address: Mapped[str] = mapped_column(
        String(400),
        nullable=False,
        server_default=text("''"),
    )
    category: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        server_default=text("'general'"),
    )
    latitude: Mapped[float | None] = mapped_column(Double(), nullable=True)
    longitude: Mapped[float | None] = mapped_column(Double(), nullable=True)
    location: Mapped[GeoPoint | None] = mapped_column(EwkbPointType(), nullable=True)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attribution_text: Mapped[str] = mapped_column(
        String(240),
        nullable=False,
        server_default=text("''"),
    )
    is_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    opening_hours_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=True,
    )
    requires_advance_booking: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    advance_booking_lead_days: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    suggested_duration_minutes: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    peak_hours_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=True,
    )
    observed_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    expires_at_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=text("''"),
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class TripWishlistItemModel(Base):
    """Trip-scoped wishlist entry linking a Trip to an owned Place across shared-city legs."""

    __tablename__ = "trip_wishlist_items"
    __table_args__ = (
        CheckConstraint("btrim(city_key) <> ''", name="city_key_non_blank"),
        CheckConstraint("priority IN ('MUST_GO', 'BACKUP')", name="priority_allowed"),
        CheckConstraint("version >= 1", name="version_positive"),
        ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_wishlist_items_trip_owner",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_trip_wishlist_items_trip_city",
            "trip_id",
            "city_key",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_trip_wishlist_items_active_trip_place",
            "trip_id",
            "place_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    trip_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    owner_account_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    place_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("places.id", ondelete="RESTRICT"),
        nullable=False,
    )
    city_key: Mapped[str] = mapped_column(String(160), nullable=False)
    priority: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'MUST_GO'"),
    )
    leg_assignments_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    opening_hours_override_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=True,
    )
    notes: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
        server_default=text("''"),
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class MapProviderCacheModel(Base):
    """Non-PII server-side TTL cache for geocoding and numeric routing provider responses."""

    __tablename__ = "map_provider_cache"
    __table_args__ = (
        CheckConstraint("btrim(cache_key) <> ''", name="cache_key_non_blank"),
        CheckConstraint("btrim(provider) <> ''", name="provider_non_blank"),
        CheckConstraint(
            "operation IN ('search', 'reverse', 'route')",
            name="operation_allowed",
        ),
        CheckConstraint("expires_at > cached_at", name="expires_after_cached"),
        Index("ix_map_provider_cache_expires", "expires_at"),
    )

    cache_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB(astext_type=Text()),
        nullable=False,
    )
    cached_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
