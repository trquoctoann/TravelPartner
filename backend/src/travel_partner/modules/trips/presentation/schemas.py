from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from travel_partner.modules.trips.domain.entities import (
    Trip,
    TripStatus,
    canonicalize_alert_settings,
)

TripStatusLiteral = Literal[
    "EXPLORING",
    "PLANNING",
    "ACTIVE",
    "COMPLETED",
    "CANCELLED",
    "ARCHIVED",
]

TerminalTripStatusLiteral = Literal["COMPLETED", "CANCELLED"]

_TRIP_STATUS_LITERAL_MAP: dict[TripStatus, TripStatusLiteral] = {
    TripStatus.EXPLORING: "EXPLORING",
    TripStatus.PLANNING: "PLANNING",
    TripStatus.ACTIVE: "ACTIVE",
    TripStatus.COMPLETED: "COMPLETED",
    TripStatus.CANCELLED: "CANCELLED",
    TripStatus.ARCHIVED: "ARCHIVED",
}

_TERMINAL_STATUS_LITERAL_MAP: dict[TripStatus, TerminalTripStatusLiteral] = {
    TripStatus.COMPLETED: "COMPLETED",
    TripStatus.CANCELLED: "CANCELLED",
}


class TripWarningSettingsResponse(BaseModel):
    """Canonical 7-key TripWarningSettings DTO matching B1 execution rules."""

    long_travel_minutes: int = Field(ge=15, le=300)
    continuous_density_hours: int = Field(ge=2, le=12)
    peak_overlap_enabled: bool
    long_travel_enabled: bool
    backtracking_enabled: bool
    continuous_density_enabled: bool
    missing_meal_enabled: bool


class TripResponse(BaseModel):
    """Canonical Solo Trip DTO returned by read paths, sync commands, and snapshots."""

    id: UUID = Field(description="Immutable canonical Trip UUID.")
    scope_id: str = Field(description="Immutable scope identifier formatted as 'trip:<uuid>'.")
    mode: Literal["SOLO"] = Field(description="Trip collaboration mode ('SOLO' in R1.0).")
    status: TripStatusLiteral = Field(description="Canonical Trip lifecycle state.")
    previous_status: TerminalTripStatusLiteral | None = Field(
        default=None,
        description=(
            "Terminal status prior to ARCHIVED ('COMPLETED' or 'CANCELLED'; omitted on v1/v2)."
        ),
    )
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
    alert_settings: TripWarningSettingsResponse | None = Field(
        default=None,
        description="Canonical 7-key B1 TripWarningSettings (populated on v3 and Trip reads).",
    )
    version: int = Field(ge=1, description="Monotonic optimistic concurrency version.")
    deleted_at: datetime | None = Field(
        default=None,
        description="UTC tombstone timestamp when soft-deleted; null for active trips.",
    )
    created_at: datetime = Field(description="UTC timestamp when the trip was created.")
    updated_at: datetime = Field(description="UTC timestamp of the latest trip update.")

    @classmethod
    def from_domain(cls, trip: Trip, *, include_v3_fields: bool = True) -> TripResponse:
        base_kwargs = {
            "id": trip.id,
            "scope_id": trip.scope_id,
            "mode": "SOLO",
            "status": _TRIP_STATUS_LITERAL_MAP[trip.status],
            "title": trip.title,
            "destination_summary": trip.destination_summary,
            "notes": trip.notes,
            "base_currency": trip.base_currency,
            "currency_registry_version": trip.currency_registry_version,
            "expected_travelers": trip.expected_travelers,
            "start_timezone": trip.start_timezone,
            "end_timezone": trip.end_timezone,
            "start_at_utc": trip.start_at_utc,
            "end_at_utc": trip.end_at_utc,
            "version": trip.version,
            "deleted_at": trip.deleted_at,
            "created_at": trip.created_at,
            "updated_at": trip.updated_at,
        }
        if not include_v3_fields:
            return cls.model_validate(base_kwargs)
        clean_settings = canonicalize_alert_settings(trip.alert_settings)
        prev_lit: TerminalTripStatusLiteral | None = (
            _TERMINAL_STATUS_LITERAL_MAP.get(trip.previous_status)
            if trip.previous_status is not None
            else None
        )
        return cls.model_validate(
            {
                **base_kwargs,
                "previous_status": prev_lit,
                "alert_settings": TripWarningSettingsResponse(**clean_settings),
            }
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


class TripCancelPreviewRequest(BaseModel):
    """Strict empty body for POST /api/v1/trips/{trip_id}/cancel/preview."""

    model_config = ConfigDict(extra="forbid")


class CancelHardBookingSummaryResponse(BaseModel):
    """Redacted non-PII HardBooking summary included in trip cancellation preview."""

    booking_id: str
    booking_key: str
    title: str
    target_kind: str
    status: str
    start_utc: str | None = None
    end_utc: str | None = None
    free_cancellation_deadline_utc: str | None = None
    free_cancellation_expired: bool
    converted_trip_minor: str | None = None
    trip_currency: str | None = None


class TripCancelPreviewResponse(BaseModel):
    """Non-mutating authoritative cancellation impact preview with signed preview token."""

    trip_id: UUID
    trip_version: int = Field(ge=1)
    current_status: TripStatusLiteral
    rule_set_version: str
    active_booking_count: int = Field(ge=0)
    active_hard_booking_count: int = Field(ge=0)
    active_hard_booking_ids: list[str]
    active_hard_bookings: list[CancelHardBookingSummaryResponse]
    active_schedule_item_count: int = Field(ge=0)
    pending_checklist_count: int = Field(ge=0)
    confirmed_bookings_total_minor: str
    trip_currency: str
    requires_hard_booking_acknowledgement: bool
    warnings: list[str]
    can_apply: bool
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime


class TripBoundariesPreviewRequest(BaseModel):
    """Strict boundary update proposal for POST /api/v1/trips/{trip_id}/boundaries/preview."""

    model_config = ConfigDict(extra="forbid")

    start_at_utc: datetime | None = Field(
        default=None,
        description="Proposed timezone-aware UTC start boundary instant.",
    )
    end_at_utc: datetime | None = Field(
        default=None,
        description="Proposed timezone-aware UTC end boundary instant.",
    )
    start_timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Proposed canonical IANA start timezone.",
    )
    end_timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Proposed canonical IANA end timezone.",
    )


class TripBoundarySnapshotResponse(BaseModel):
    start_at_utc: str | None = None
    end_at_utc: str | None = None
    start_timezone: str | None = None
    end_timezone: str | None = None


class TripBoundariesPreviewResponse(BaseModel):
    """Non-mutating authoritative boundary impact and HardBooking protection preview."""

    trip_id: UUID
    trip_version: int = Field(ge=1)
    plan_id: UUID | None = None
    plan_revision: int | None = None
    current_status: TripStatusLiteral
    rule_set_version: str
    current_boundaries: TripBoundarySnapshotResponse
    proposed_boundaries: TripBoundarySnapshotResponse
    can_apply: bool
    blocking_reasons: list[str]
    protected_hard_booking_ids: list[str]
    out_of_range_hard_booking_ids: list[str]
    out_of_range_schedule_item_ids: list[str]
    affected_materialized_event_ids: list[str]
    requires_hard_booking_confirmation: bool
    requires_schedule_item_decision: bool
    lifecycle_effect: Literal[
        "NONE",
        "SCHEDULE_ACTIVE",
        "SCHEDULE_COMPLETED",
        "IMMEDIATE_CATCHUP_ACTIVE",
        "IMMEDIATE_CATCHUP_COMPLETED",
    ]
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
