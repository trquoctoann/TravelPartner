from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from travel_partner.modules.trips.domain.entities import Trip, TripStatus

TripStatusLiteral = Literal[
    "EXPLORING",
    "PLANNING",
    "ACTIVE",
    "COMPLETED",
    "CANCELLED",
    "ARCHIVED",
]

_TRIP_STATUS_LITERAL_MAP: dict[TripStatus, TripStatusLiteral] = {
    TripStatus.EXPLORING: "EXPLORING",
    TripStatus.PLANNING: "PLANNING",
    TripStatus.ACTIVE: "ACTIVE",
    TripStatus.COMPLETED: "COMPLETED",
    TripStatus.CANCELLED: "CANCELLED",
    TripStatus.ARCHIVED: "ARCHIVED",
}


class TripResponse(BaseModel):
    """Canonical Solo Trip DTO returned by read paths and sync commands."""

    id: UUID = Field(description="Immutable canonical Trip UUID.")
    scope_id: str = Field(description="Immutable scope identifier formatted as 'trip:<uuid>'.")
    mode: Literal["SOLO"] = Field(description="Trip collaboration mode ('SOLO' in R1.0).")
    status: TripStatusLiteral = Field(description="Canonical Trip lifecycle state.")
    title: str = Field(description="Trimmed Unicode trip title.")
    destination_summary: str = Field(description="Trimmed Unicode destination summary.")
    notes: str = Field(description="Unicode trip notes.")
    base_currency: str = Field(description="ISO-4217 currency code from iso4217-subset/v1.")
    currency_registry_version: str = Field(description="Active ISO-4217 currency registry version.")
    expected_travelers: int = Field(ge=1, le=20, description="Budget-estimation traveler count.")
    start_timezone: str | None = Field(
        default=None,
        description="Optional canonical IANA timezone for trip start.",
    )
    end_timezone: str | None = Field(
        default=None,
        description="Optional canonical IANA timezone for trip end.",
    )
    start_at_utc: datetime | None = Field(
        default=None,
        description="Optional UTC start boundary instant.",
    )
    end_at_utc: datetime | None = Field(
        default=None,
        description="Optional UTC end boundary instant.",
    )
    version: int = Field(ge=1, description="Monotonic optimistic concurrency version.")
    deleted_at: datetime | None = Field(
        default=None,
        description="UTC tombstone timestamp when soft-deleted; null for active trips.",
    )
    created_at: datetime = Field(description="UTC timestamp when the trip was created.")
    updated_at: datetime = Field(description="UTC timestamp of the latest trip update.")

    @classmethod
    def from_domain(cls, trip: Trip) -> TripResponse:
        return cls(
            id=trip.id,
            scope_id=trip.scope_id,
            mode="SOLO",
            status=_TRIP_STATUS_LITERAL_MAP[trip.status],
            title=trip.title,
            destination_summary=trip.destination_summary,
            notes=trip.notes,
            base_currency=trip.base_currency,
            currency_registry_version=trip.currency_registry_version,
            expected_travelers=trip.expected_travelers,
            start_timezone=trip.start_timezone,
            end_timezone=trip.end_timezone,
            start_at_utc=trip.start_at_utc,
            end_at_utc=trip.end_at_utc,
            version=trip.version,
            deleted_at=trip.deleted_at,
            created_at=trip.created_at,
            updated_at=trip.updated_at,
        )


class TripListResponse(BaseModel):
    """Cursor-paginated list of caller-owned active Solo Trips."""

    items: list[TripResponse] = Field(
        description="Caller-owned non-deleted Solo Trips ordered by updated_at DESC, id ASC."
    )
    next_cursor: str | None = Field(
        default=None,
        description="Opaque pagination cursor for fetching the next page, if any.",
    )
    has_more: bool = Field(description="True when additional active trips remain after this page.")
