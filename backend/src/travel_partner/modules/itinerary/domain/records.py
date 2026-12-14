"""Pure-Python persisted aggregate records and canonical v2 sync DTOs for R1.1 Itinerary."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Literal
from uuid import UUID, uuid5

from travel_partner.modules.exploration.domain.entities import (
    BookingStatus,
    BookingTargetKind,
    BoundaryKind,
    BoundaryPoint,
    BudgetBaselineStatus,
    OvernightKind,
    ScheduleFixity,
    ScheduleItemStatus,
    TransitOption,
    TransitStatus,
    TripState,
)
from travel_partner.modules.exploration.domain.records import (
    boundary_to_dict,
    transit_options_to_json,
)
from travel_partner.modules.itinerary.domain.entities import (
    BookingRecord,
    DayTripDestination,
    InterLegTransit,
    NeedsReviewEntry,
    ScheduleItemRecord,
    TripBoundaryTransit,
    TripLeg,
    TripPlan,
)
from travel_partner.modules.trips.domain.entities import format_utc_iso

NeedsReviewSourceKind = Literal["HARD_BOOKING", "BOOKING", "TRANSIT", "DAY_TRIP", "SCHEDULE_ITEM"]
NeedsReviewResolutionStatus = Literal["OPEN", "RESOLVED"]
MaterializedTimeBasis = Literal["FIXED_INSTANT", "FIXED_LOCAL", "CALENDAR_DATE_ONLY"]
MaterializedAmbiguousPolicy = Literal["REJECT", "EARLIER", "LATER"]
MaterializedNonexistentPolicy = Literal["REJECT", "NEXT_VALID", "SHIFT_FORWARD"]
NormalizedBookingStatus = Literal["ACTIVE", "NEEDS_REVIEW", "CANCELLED"]
NormalizedTimeBasis = Literal["FIXED_INSTANT", "FIXED_LOCAL", "RELATIVE_DAY"]
ScheduleItemKind = Literal["SINGLE_PLACE", "FREE_REST", "COMPOSITE_TOUR"]
ScheduleExecutionStatus = Literal["PLANNED", "DONE", "SKIPPED"]

EXECUTION_BACKFILL_UUID_NAMESPACE = UUID("6b8b4567-327b-5c9e-a731-1f8e2c9a4b01")


def _format_time_canonical(value: time) -> str:
    return value.strftime("%H:%M:%S")


def _format_coord_canonical(value: float | None) -> str | None:
    if value is None:
        return None
    if not math.isfinite(value):
        raise ValueError("Coordinate must be finite.")
    formatted = f"{value:.7f}".rstrip("0").rstrip(".")
    if formatted in {"", "-0"}:
        return "0"
    return formatted


def deterministic_booking_uuid(plan_id: UUID, booking_key: str) -> UUID:
    """Deterministic UUIDv5 for a normalized booking derived from `(plan_id, booking_key)`."""
    return uuid5(EXECUTION_BACKFILL_UUID_NAMESPACE, f"booking:{plan_id}:{booking_key}")


def deterministic_schedule_item_uuid(plan_id: UUID, item_key: str) -> UUID:
    """Deterministic UUIDv5 for a normalized schedule item derived from `(plan_id, item_key)`."""
    return uuid5(EXECUTION_BACKFILL_UUID_NAMESPACE, f"schedule_item:{plan_id}:{item_key}")


@dataclass(frozen=True, slots=True)
class StoredMaterializedEvent:
    """Lossless persisted TIME-01 materialized temporal record for a TripPlan item."""

    item_id: str
    title: str
    time_basis: MaterializedTimeBasis
    day_index: int | None
    local_date: str
    local_time: str | None
    iana_timezone: str
    utc_instant: str | None
    offset_at_confirmation_seconds: int | None
    fold: Literal[0, 1] | None
    disambiguation: MaterializedAmbiguousPolicy | None
    nonexistent_policy: MaterializedNonexistentPolicy | None
    duration_minutes: int | None
    is_hard_booking: bool
    tzdb_version: str


def materialized_events_to_json(
    events: tuple[StoredMaterializedEvent, ...],
) -> list[dict[str, Any]]:
    ordered = sorted(events, key=lambda ev: ev.item_id)
    return [
        {
            "item_id": ev.item_id,
            "title": ev.title,
            "time_basis": ev.time_basis,
            "day_index": ev.day_index,
            "local_date": ev.local_date,
            "local_time": ev.local_time,
            "iana_timezone": ev.iana_timezone,
            "utc_instant": ev.utc_instant,
            "offset_at_confirmation_seconds": ev.offset_at_confirmation_seconds,
            "fold": ev.fold,
            "disambiguation": ev.disambiguation,
            "nonexistent_policy": ev.nonexistent_policy,
            "duration_minutes": ev.duration_minutes,
            "is_hard_booking": ev.is_hard_booking,
            "tzdb_version": ev.tzdb_version,
        }
        for ev in ordered
    ]


def materialized_events_from_json(
    raw_list: list[dict[str, Any]],
) -> tuple[StoredMaterializedEvent, ...]:
    result: list[StoredMaterializedEvent] = []
    for raw in raw_list:
        basis_raw = str(raw.get("time_basis", "FIXED_LOCAL"))
        basis: MaterializedTimeBasis = (
            "FIXED_INSTANT"
            if basis_raw == "FIXED_INSTANT"
            else ("CALENDAR_DATE_ONLY" if basis_raw == "CALENDAR_DATE_ONLY" else "FIXED_LOCAL")
        )
        fold_raw = raw.get("fold")
        fold_val: Literal[0, 1] | None = 0 if fold_raw == 0 else (1 if fold_raw == 1 else None)
        dis_raw = raw.get("disambiguation")
        dis_val: MaterializedAmbiguousPolicy | None = (
            "EARLIER"
            if dis_raw == "EARLIER"
            else ("LATER" if dis_raw == "LATER" else ("REJECT" if dis_raw == "REJECT" else None))
        )
        nonex_raw = raw.get("nonexistent_policy")
        nonex_val: MaterializedNonexistentPolicy | None = (
            "NEXT_VALID"
            if nonex_raw == "NEXT_VALID"
            else (
                "SHIFT_FORWARD"
                if nonex_raw == "SHIFT_FORWARD"
                else ("REJECT" if nonex_raw == "REJECT" else None)
            )
        )
        off_raw = raw.get("offset_at_confirmation_seconds")
        dur_raw = raw.get("duration_minutes")
        day_raw = raw.get("day_index")
        result.append(
            StoredMaterializedEvent(
                item_id=str(raw["item_id"]),
                title=str(raw["title"]),
                time_basis=basis,
                day_index=int(day_raw) if day_raw is not None else None,
                local_date=str(raw["local_date"]),
                local_time=(str(raw["local_time"]) if raw.get("local_time") is not None else None),
                iana_timezone=str(raw["iana_timezone"]),
                utc_instant=(
                    str(raw["utc_instant"]) if raw.get("utc_instant") is not None else None
                ),
                offset_at_confirmation_seconds=(int(off_raw) if off_raw is not None else None),
                fold=fold_val,
                disambiguation=dis_val,
                nonexistent_policy=nonex_val,
                duration_minutes=int(dur_raw) if dur_raw is not None else None,
                is_hard_booking=bool(raw.get("is_hard_booking", False)),
                tzdb_version=str(raw["tzdb_version"]),
            )
        )
    return tuple(sorted(result, key=lambda ev: ev.item_id))


def bookings_to_json(bookings: tuple[BookingRecord, ...]) -> list[dict[str, Any]]:
    return [
        {
            "booking_id": bk.booking_id,
            "title": bk.title,
            "is_hard_booking": bk.is_hard_booking,
            "target_kind": bk.target_kind,
            "target_id": bk.target_id,
            "scheduled_day": bk.scheduled_day,
            "status": bk.status,
        }
        for bk in bookings
    ]


def bookings_from_json(raw_list: list[dict[str, Any]]) -> tuple[BookingRecord, ...]:
    result: list[BookingRecord] = []
    for raw in raw_list:
        tk_raw = str(raw["target_kind"])
        tk: BookingTargetKind = (
            "TRANSIT"
            if tk_raw == "TRANSIT"
            else (
                "BOUNDARY_TRANSIT"
                if tk_raw == "BOUNDARY_TRANSIT"
                else ("DAY_TRIP" if tk_raw == "DAY_TRIP" else "LEG")
            )
        )
        st_raw = str(raw.get("status", "ACTIVE"))
        st: BookingStatus = "NEEDS_REVIEW" if st_raw == "NEEDS_REVIEW" else "ACTIVE"
        day_raw = raw.get("scheduled_day")
        result.append(
            BookingRecord(
                booking_id=str(raw["booking_id"]),
                title=str(raw["title"]),
                is_hard_booking=bool(raw["is_hard_booking"]),
                target_kind=tk,
                target_id=str(raw["target_id"]),
                scheduled_day=int(day_raw) if day_raw is not None else None,
                status=st,
            )
        )
    return tuple(result)


def schedule_items_to_json(items: tuple[ScheduleItemRecord, ...]) -> list[dict[str, Any]]:
    return [
        {
            "item_id": it.item_id,
            "leg_id": it.leg_id,
            "day_trip_id": it.day_trip_id,
            "title": it.title,
            "day_index": it.day_index,
            "start_minute": it.start_minute,
            "end_minute": it.end_minute,
            "fixity": it.fixity,
            "booking_id": it.booking_id,
            "place_id": it.place_id,
            "participants": list(it.participants),
            "status": it.status,
        }
        for it in items
    ]


def schedule_items_from_json(raw_list: list[dict[str, Any]]) -> tuple[ScheduleItemRecord, ...]:
    result: list[ScheduleItemRecord] = []
    for raw in raw_list:
        fx_raw = str(raw.get("fixity", "FLEXIBLE"))
        fixity: ScheduleFixity = (
            "HARD_BOOKING"
            if fx_raw == "HARD_BOOKING"
            else ("PINNED" if fx_raw == "PINNED" else "FLEXIBLE")
        )
        st_raw = str(raw.get("status", "SCHEDULED"))
        st: ScheduleItemStatus = (
            "NEEDS_REVIEW"
            if st_raw == "NEEDS_REVIEW"
            else ("UNSCHEDULED" if st_raw == "UNSCHEDULED" else "SCHEDULED")
        )
        day_raw = raw.get("day_index")
        result.append(
            ScheduleItemRecord(
                item_id=str(raw["item_id"]),
                leg_id=str(raw["leg_id"]) if raw.get("leg_id") is not None else None,
                day_trip_id=(
                    str(raw["day_trip_id"]) if raw.get("day_trip_id") is not None else None
                ),
                title=str(raw["title"]),
                day_index=int(day_raw) if day_raw is not None else None,
                start_minute=int(raw["start_minute"]),
                end_minute=int(raw["end_minute"]),
                fixity=fixity,
                booking_id=(str(raw["booking_id"]) if raw.get("booking_id") is not None else None),
                place_id=str(raw["place_id"]) if raw.get("place_id") is not None else None,
                participants=tuple(str(p) for p in raw.get("participants", ["owner"])),
                status=st,
            )
        )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class StoredTripLeg:
    id: UUID
    plan_id: UUID
    leg_key: str
    position: int
    city_code: str
    country_code: str
    timezone: str
    start_day: int
    end_day: int
    nights: int
    started: bool
    estimated_minor: int | None
    source_stop_key: str | None
    transport_settings_json: dict[str, Any] | None = None

    def to_domain(self) -> TripLeg:
        return TripLeg(
            leg_id=self.leg_key,
            city_code=self.city_code,
            country_code=self.country_code,
            timezone=self.timezone,
            start_day=self.start_day,
            end_day=self.end_day,
            nights=self.nights,
            started=self.started,
            estimated_minor=self.estimated_minor,
            source_stop_id=self.source_stop_key,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "leg_key": self.leg_key,
            "position": self.position,
            "city_code": self.city_code,
            "country_code": self.country_code,
            "timezone": self.timezone,
            "start_day": self.start_day,
            "end_day": self.end_day,
            "nights": self.nights,
            "requires_lodging": self.nights > 0,
            "started": self.started,
            "estimated_minor": (
                str(self.estimated_minor) if self.estimated_minor is not None else None
            ),
            "source_stop_key": self.source_stop_key,
        }


@dataclass(frozen=True, slots=True)
class StoredInterLegTransit:
    id: UUID
    plan_id: UUID
    transit_key: str
    position: int
    from_leg_key: str
    to_leg_key: str
    status: TransitStatus
    options: tuple[TransitOption, ...]
    selected_option_id: str | None
    overnight_kind: OvernightKind
    overnight_nights: int
    departure_day: int | None
    departure_minute_of_day: int | None
    started: bool
    estimated_minor: int | None
    estimated_duration_minutes: int | None
    included_in_main_ticket: bool

    def to_domain(self) -> InterLegTransit:
        return InterLegTransit(
            transit_id=self.transit_key,
            from_leg_id=self.from_leg_key,
            to_leg_id=self.to_leg_key,
            status=self.status,
            options=self.options,
            selected_option_id=self.selected_option_id,
            overnight_kind=self.overnight_kind,
            overnight_nights=self.overnight_nights,
            departure_day=self.departure_day,
            departure_minute_of_day=self.departure_minute_of_day,
            started=self.started,
            estimated_minor=self.estimated_minor,
            estimated_duration_minutes=self.estimated_duration_minutes,
            included_in_main_ticket=self.included_in_main_ticket,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "transit_key": self.transit_key,
            "position": self.position,
            "from_leg_key": self.from_leg_key,
            "to_leg_key": self.to_leg_key,
            "status": self.status,
            "options": transit_options_to_json(self.options),
            "selected_option_id": self.selected_option_id,
            "overnight_kind": self.overnight_kind,
            "overnight_nights": self.overnight_nights,
            "departure_day": self.departure_day,
            "departure_minute_of_day": self.departure_minute_of_day,
            "started": self.started,
            "estimated_minor": (
                str(self.estimated_minor) if self.estimated_minor is not None else None
            ),
            "estimated_duration_minutes": self.estimated_duration_minutes,
            "included_in_main_ticket": self.included_in_main_ticket,
        }


@dataclass(frozen=True, slots=True)
class StoredTripBoundaryTransit:
    id: UUID
    plan_id: UUID
    boundary_key: str
    boundary_kind: BoundaryKind
    from_location_code: str
    to_location_code: str
    leg_key: str
    status: TransitStatus
    options: tuple[TransitOption, ...]
    selected_option_id: str | None
    departure_day: int | None

    def to_domain(self) -> TripBoundaryTransit:
        return TripBoundaryTransit(
            boundary_transit_id=self.boundary_key,
            boundary_kind=self.boundary_kind,
            from_location_code=self.from_location_code,
            to_location_code=self.to_location_code,
            leg_id=self.leg_key,
            status=self.status,
            departure_day=self.departure_day,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "boundary_key": self.boundary_key,
            "boundary_kind": self.boundary_kind,
            "from_location_code": self.from_location_code,
            "to_location_code": self.to_location_code,
            "leg_key": self.leg_key,
            "status": self.status,
            "options": transit_options_to_json(self.options),
            "selected_option_id": self.selected_option_id,
            "departure_day": self.departure_day,
        }


@dataclass(frozen=True, slots=True)
class StoredDayTripDestination:
    id: UUID
    plan_id: UUID
    day_trip_key: str
    base_leg_key: str
    city_code: str
    country_code: str
    scheduled_day: int | None
    return_minute_of_day: int | None
    place_ids: tuple[str, ...]
    estimated_minor: int | None
    notes: str

    def to_domain(self) -> DayTripDestination:
        return DayTripDestination(
            day_trip_id=self.day_trip_key,
            base_leg_id=self.base_leg_key,
            city_code=self.city_code,
            country_code=self.country_code,
            scheduled_day=self.scheduled_day,
            return_minute_of_day=self.return_minute_of_day,
            place_ids=self.place_ids,
            estimated_minor=self.estimated_minor,
            notes=self.notes,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "day_trip_key": self.day_trip_key,
            "base_leg_key": self.base_leg_key,
            "city_code": self.city_code,
            "country_code": self.country_code,
            "scheduled_day": self.scheduled_day,
            "return_minute_of_day": self.return_minute_of_day,
            "place_ids": list(self.place_ids),
            "estimated_minor": (
                str(self.estimated_minor) if self.estimated_minor is not None else None
            ),
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class StoredNeedsReviewEntry:
    id: UUID
    plan_id: UUID
    entry_key: str
    source_kind: NeedsReviewSourceKind
    source_id: str
    reason: str
    original_target_id: str
    resolution_status: NeedsReviewResolutionStatus
    resolved_at: datetime | None

    def to_domain(self) -> NeedsReviewEntry:
        return NeedsReviewEntry(
            entry_id=self.entry_key,
            source_kind=self.source_kind,
            source_id=self.source_id,
            reason=self.reason,
            original_target_id=self.original_target_id,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "entry_key": self.entry_key,
            "source_kind": self.source_kind,
            "source_id": self.source_id,
            "reason": self.reason,
            "original_target_id": self.original_target_id,
            "resolution_status": self.resolution_status,
            "resolved_at": (
                format_utc_iso(self.resolved_at) if self.resolved_at is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class StoredTripPlan:
    """Persisted structured TripPlan aggregate root."""

    id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    plan_revision: int
    plan_revision_id: str
    rule_set_version: str
    total_days: int
    expected_travelers: int
    start_boundary: BoundaryPoint | None
    end_boundary: BoundaryPoint | None
    day_budget_contexts: tuple[tuple[int, str], ...]
    wishlist_place_ids: tuple[str, ...]
    bookings: tuple[BookingRecord, ...]
    schedule_items: tuple[ScheduleItemRecord, ...]
    source_candidate_route_id: UUID | None
    created_at: datetime
    updated_at: datetime
    legs: tuple[StoredTripLeg, ...] = ()
    inter_leg_transits: tuple[StoredInterLegTransit, ...] = ()
    boundary_transits: tuple[StoredTripBoundaryTransit, ...] = ()
    day_trips: tuple[StoredDayTripDestination, ...] = ()
    needs_review: tuple[StoredNeedsReviewEntry, ...] = ()
    materialized_events: tuple[StoredMaterializedEvent, ...] = ()

    def to_domain(
        self,
        *,
        trip_state: TripState = "PLANNING",
        baseline_status: BudgetBaselineStatus = "UNSET",
        baseline_minor: int | None = None,
        forecast_revision: int = 1,
    ) -> TripPlan:
        return TripPlan(
            plan_id=str(self.id),
            plan_revision=self.plan_revision,
            plan_revision_id=self.plan_revision_id,
            trip_state=trip_state,
            total_days=self.total_days,
            expected_travelers=self.expected_travelers,
            legs=tuple(leg.to_domain() for leg in sorted(self.legs, key=lambda x: x.position)),
            inter_leg_transits=tuple(
                tr.to_domain() for tr in sorted(self.inter_leg_transits, key=lambda x: x.position)
            ),
            boundary_transits=tuple(
                bt.to_domain()
                for bt in sorted(self.boundary_transits, key=lambda x: x.boundary_kind)
            ),
            day_trips=tuple(
                dt.to_domain() for dt in sorted(self.day_trips, key=lambda x: x.day_trip_key)
            ),
            bookings=self.bookings,
            schedule_items=self.schedule_items,
            wishlist_place_ids=self.wishlist_place_ids,
            needs_review=tuple(
                nr.to_domain() for nr in sorted(self.needs_review, key=lambda x: x.entry_key)
            ),
            start_boundary=self.start_boundary,
            end_boundary=self.end_boundary,
            initial_target_budget_status=baseline_status,
            initial_target_budget_minor=baseline_minor,
            forecast_revision=forecast_revision,
            source_candidate_route_id=(
                str(self.source_candidate_route_id)
                if self.source_candidate_route_id is not None
                else None
            ),
            day_budget_contexts=tuple(sorted(self.day_budget_contexts)),
        )

    def to_sync_dto(self) -> dict[str, Any]:
        ordered_legs = sorted(self.legs, key=lambda x: x.position)
        ordered_transits = sorted(self.inter_leg_transits, key=lambda x: x.position)
        ordered_boundaries = sorted(self.boundary_transits, key=lambda x: x.boundary_kind)
        ordered_dts = sorted(self.day_trips, key=lambda x: x.day_trip_key)
        ordered_nr = sorted(self.needs_review, key=lambda x: x.entry_key)
        return {
            "id": str(self.id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "plan_revision": self.plan_revision,
            "plan_revision_id": self.plan_revision_id,
            "rule_set_version": self.rule_set_version,
            "total_days": self.total_days,
            "expected_travelers": self.expected_travelers,
            "start_boundary": boundary_to_dict(self.start_boundary),
            "end_boundary": boundary_to_dict(self.end_boundary),
            "day_budget_contexts": [[d, sid] for d, sid in sorted(self.day_budget_contexts)],
            "wishlist_place_ids": list(self.wishlist_place_ids),
            "bookings": bookings_to_json(self.bookings),
            "schedule_items": schedule_items_to_json(self.schedule_items),
            "materialized_events": materialized_events_to_json(self.materialized_events),
            "source_candidate_route_id": (
                str(self.source_candidate_route_id)
                if self.source_candidate_route_id is not None
                else None
            ),
            "legs": [leg.to_sync_dto() for leg in ordered_legs],
            "inter_leg_transits": [tr.to_sync_dto() for tr in ordered_transits],
            "boundary_transits": [bt.to_sync_dto() for bt in ordered_boundaries],
            "day_trips": [dt.to_sync_dto() for dt in ordered_dts],
            "needs_review": [nr.to_sync_dto() for nr in ordered_nr],
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class StoredBooking:
    """Authoritative normalized Booking record (single source of truth for v2 & v3)."""

    id: UUID
    plan_id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    booking_key: str
    sort_order: int
    title: str
    is_hard_booking: bool
    target_kind: BookingTargetKind
    target_id: str
    scheduled_day: int | None
    status: NormalizedBookingStatus
    time_basis: NormalizedTimeBasis
    start_utc: datetime | None
    end_utc: datetime | None
    local_date: date | None
    local_time: time | None
    iana_timezone: str | None
    offset_seconds: int | None
    fold: Literal[0, 1] | None
    ambiguous_policy: MaterializedAmbiguousPolicy | None
    nonexistent_policy: MaterializedNonexistentPolicy | None
    tzdb_version: str | None
    duration_minutes: int | None
    check_in_buffer_minutes: int
    provider_name: str
    confirmation_ref_redacted: str | None
    confirmation_ref_encrypted_or_redacted: str | None
    source_amount_minor: int | None
    source_currency: str | None
    converted_trip_minor: int | None
    trip_currency: str | None
    fx_snapshot_id: UUID | None
    linked_estimate_key: str | None
    free_cancellation_deadline_utc: datetime | None
    place_id: UUID | None
    notes: str
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def to_booking_record(self) -> BookingRecord:
        v2_status: BookingStatus = "NEEDS_REVIEW" if self.status == "NEEDS_REVIEW" else "ACTIVE"
        return BookingRecord(
            booking_id=self.booking_key,
            title=self.title,
            is_hard_booking=self.is_hard_booking,
            target_kind=self.target_kind,
            target_id=self.target_id,
            scheduled_day=self.scheduled_day,
            status=v2_status,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "plan_id": str(self.plan_id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "booking_key": self.booking_key,
            "title": self.title,
            "is_hard_booking": self.is_hard_booking,
            "target_kind": self.target_kind,
            "target_id": self.target_id,
            "scheduled_day": self.scheduled_day,
            "status": self.status,
            "time_basis": self.time_basis,
            "start_utc": format_utc_iso(self.start_utc) if self.start_utc is not None else None,
            "end_utc": format_utc_iso(self.end_utc) if self.end_utc is not None else None,
            "local_date": self.local_date.isoformat() if self.local_date is not None else None,
            "local_time": (
                _format_time_canonical(self.local_time) if self.local_time is not None else None
            ),
            "iana_timezone": self.iana_timezone,
            "offset_seconds": self.offset_seconds,
            "fold": self.fold,
            "ambiguous_policy": self.ambiguous_policy,
            "nonexistent_policy": self.nonexistent_policy,
            "tzdb_version": self.tzdb_version,
            "duration_minutes": self.duration_minutes,
            "check_in_buffer_minutes": self.check_in_buffer_minutes,
            "provider_name": self.provider_name,
            "confirmation_ref_redacted": self.confirmation_ref_redacted,
            "source_amount_minor": (
                str(self.source_amount_minor) if self.source_amount_minor is not None else None
            ),
            "source_currency": self.source_currency,
            "converted_trip_minor": (
                str(self.converted_trip_minor) if self.converted_trip_minor is not None else None
            ),
            "trip_currency": self.trip_currency,
            "fx_snapshot_id": (
                str(self.fx_snapshot_id) if self.fx_snapshot_id is not None else None
            ),
            "linked_estimate_key": self.linked_estimate_key,
            "free_cancellation_deadline_utc": (
                format_utc_iso(self.free_cancellation_deadline_utc)
                if self.free_cancellation_deadline_utc is not None
                else None
            ),
            "place_id": str(self.place_id) if self.place_id is not None else None,
            "notes": self.notes,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "updated_at": format_utc_iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class StoredScheduleItem:
    """Authoritative normalized ScheduleItem record (single source of truth for v2 & v3)."""

    id: UUID
    plan_id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    item_key: str
    sort_order: int
    leg_key: str | None
    day_trip_key: str | None
    title: str
    kind: ScheduleItemKind
    fixity: ScheduleFixity
    plan_status: ScheduleItemStatus
    execution_status: ScheduleExecutionStatus
    day_index: int | None
    start_minute: int
    end_minute: int
    time_basis: NormalizedTimeBasis
    start_utc: datetime | None
    end_utc: datetime | None
    local_date: date | None
    local_time: time | None
    iana_timezone: str | None
    offset_seconds: int | None
    fold: Literal[0, 1] | None
    ambiguous_policy: MaterializedAmbiguousPolicy | None
    nonexistent_policy: MaterializedNonexistentPolicy | None
    tzdb_version: str | None
    duration_minutes: int
    booking_id: UUID | None
    booking_key: str | None
    place_id: UUID | None
    legacy_place_key: str | None
    child_place_ids: tuple[str, ...]
    participants: tuple[str, ...]
    meals_included: tuple[str, ...]
    is_meal: bool
    is_must_go: bool
    indoor_suitable: bool | None
    dismissed_warnings: tuple[str, ...]
    segment_transport: dict[str, Any] | None
    notes: str
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @property
    def effective_place_ref(self) -> str | None:
        if self.place_id is not None:
            return str(self.place_id)
        return self.legacy_place_key

    def to_schedule_item_record(self, booking_key: str | None = None) -> ScheduleItemRecord:
        resolved_bk = booking_key if booking_key is not None else self.booking_key
        return ScheduleItemRecord(
            item_id=self.item_key,
            leg_id=self.leg_key,
            day_trip_id=self.day_trip_key,
            title=self.title,
            day_index=self.day_index,
            start_minute=self.start_minute,
            end_minute=self.end_minute,
            fixity=self.fixity,
            booking_id=resolved_bk,
            place_id=self.effective_place_ref,
            participants=self.participants,
            status=self.plan_status,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "plan_id": str(self.plan_id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "item_key": self.item_key,
            "leg_key": self.leg_key,
            "day_trip_key": self.day_trip_key,
            "title": self.title,
            "kind": self.kind,
            "fixity": self.fixity,
            "plan_status": self.plan_status,
            "execution_status": self.execution_status,
            "day_index": self.day_index,
            "start_minute": self.start_minute,
            "end_minute": self.end_minute,
            "time_basis": self.time_basis,
            "start_utc": format_utc_iso(self.start_utc) if self.start_utc is not None else None,
            "end_utc": format_utc_iso(self.end_utc) if self.end_utc is not None else None,
            "local_date": self.local_date.isoformat() if self.local_date is not None else None,
            "local_time": (
                _format_time_canonical(self.local_time) if self.local_time is not None else None
            ),
            "iana_timezone": self.iana_timezone,
            "offset_seconds": self.offset_seconds,
            "fold": self.fold,
            "ambiguous_policy": self.ambiguous_policy,
            "nonexistent_policy": self.nonexistent_policy,
            "tzdb_version": self.tzdb_version,
            "duration_minutes": self.duration_minutes,
            "booking_id": str(self.booking_id) if self.booking_id is not None else None,
            "booking_key": self.booking_key,
            "place_id": str(self.place_id) if self.place_id is not None else None,
            "legacy_place_key": self.legacy_place_key,
            "child_place_ids": list(self.child_place_ids),
            "participants": list(self.participants),
            "meals_included": list(self.meals_included),
            "is_meal": self.is_meal,
            "is_must_go": self.is_must_go,
            "indoor_suitable": self.indoor_suitable,
            "dismissed_warnings": list(self.dismissed_warnings),
            "segment_transport": (
                dict(self.segment_transport) if self.segment_transport is not None else None
            ),
            "notes": self.notes,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "updated_at": format_utc_iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class StoredTripLodging:
    """Persisted trip-scoped lodging stay anchored to a TripLeg."""

    id: UUID
    plan_id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    leg_key: str
    name: str
    address: str
    latitude: float | None
    longitude: float | None
    check_in_local_date: date
    check_in_local_time: time | None
    check_out_local_date: date
    check_out_local_time: time | None
    iana_timezone: str
    occupants: int
    estimated_minor: int | None
    booking_id: UUID | None
    notes: str
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "plan_id": str(self.plan_id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "leg_key": self.leg_key,
            "name": self.name,
            "address": self.address,
            "latitude": _format_coord_canonical(self.latitude),
            "longitude": _format_coord_canonical(self.longitude),
            "check_in_local_date": self.check_in_local_date.isoformat(),
            "check_in_local_time": (
                _format_time_canonical(self.check_in_local_time)
                if self.check_in_local_time is not None
                else None
            ),
            "check_out_local_date": self.check_out_local_date.isoformat(),
            "check_out_local_time": (
                _format_time_canonical(self.check_out_local_time)
                if self.check_out_local_time is not None
                else None
            ),
            "iana_timezone": self.iana_timezone,
            "occupants": self.occupants,
            "estimated_minor": (
                str(self.estimated_minor) if self.estimated_minor is not None else None
            ),
            "booking_id": str(self.booking_id) if self.booking_id is not None else None,
            "notes": self.notes,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "updated_at": format_utc_iso(self.updated_at),
        }


@dataclass(frozen=True, slots=True)
class PlanSnapshotDiff:
    """Result of syncing a v2 TripPlan snapshot into authoritative normalized tables."""

    plan: StoredTripPlan
    changed_bookings: tuple[StoredBooking, ...]
    changed_schedule_items: tuple[StoredScheduleItem, ...]
