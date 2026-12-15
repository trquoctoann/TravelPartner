from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal, Self, cast
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.exploration.domain.entities import (
    BookingTargetKind,
    BoundaryKind,
    OvernightKind,
    ScheduleFixity,
    ScheduleItemStatus,
    TransitStatus,
)
from travel_partner.modules.exploration.domain.records import (
    boundary_from_dict,
    boundary_to_dict,
    transit_options_from_json,
    transit_options_to_json,
)
from travel_partner.modules.itinerary.application.ports import (
    DuplicateBookingIdentifierError,
    DuplicateLodgingIdentifierError,
    DuplicateScheduleItemIdentifierError,
)
from travel_partner.modules.itinerary.domain.records import (
    MaterializedAmbiguousPolicy,
    MaterializedNonexistentPolicy,
    NeedsReviewResolutionStatus,
    NeedsReviewSourceKind,
    NormalizedBookingStatus,
    NormalizedTimeBasis,
    PlanSnapshotDiff,
    ScheduleExecutionStatus,
    ScheduleItemKind,
    StoredBooking,
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredMaterializedEvent,
    StoredNeedsReviewEntry,
    StoredScheduleItem,
    StoredTripBoundaryTransit,
    StoredTripLeg,
    StoredTripLodging,
    StoredTripPlan,
    bookings_to_json,
    deterministic_booking_uuid,
    deterministic_schedule_item_uuid,
    materialized_events_from_json,
    materialized_events_to_json,
    schedule_items_to_json,
)
from travel_partner.modules.itinerary.infrastructure.models import (
    BookingModel,
    DayTripDestinationModel,
    InterLegTransitModel,
    NeedsReviewEntryModel,
    ScheduleItemModel,
    TripBoundaryTransitModel,
    TripLegModel,
    TripLodgingModel,
    TripPlanModel,
)
from travel_partner.modules.places.infrastructure.models import PlaceModel
from travel_partner.modules.trips.infrastructure.repositories import SqlAlchemyTripReadRepository
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

if TYPE_CHECKING:
    from travel_partner.modules.places.infrastructure.repositories import SqlAlchemyPlacesRepository


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _parse_iso_time(raw: str | None) -> time | None:
    if not raw:
        return None
    text_val = raw.strip()
    if len(text_val) == 5:
        text_val = f"{text_val}:00"
    try:
        return time.fromisoformat(text_val)
    except ValueError:
        return None


def _parse_utc_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text_val = raw.strip()
    if text_val.endswith("Z"):
        text_val = text_val[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text_val)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _temporal_from_materialized_event(
    mat_ev: StoredMaterializedEvent,
    *,
    fallback_duration_minutes: int | None,
) -> dict[str, Any]:
    if mat_ev.time_basis not in ("FIXED_INSTANT", "FIXED_LOCAL"):
        return {
            "time_basis": "RELATIVE_DAY",
            "start_utc": None,
            "end_utc": None,
            "local_date": None,
            "local_time": _parse_iso_time(mat_ev.local_time),
            "iana_timezone": mat_ev.iana_timezone or None,
            "offset_seconds": None,
            "fold": None,
            "ambiguous_policy": None,
            "nonexistent_policy": None,
            "tzdb_version": None,
            "duration_minutes": fallback_duration_minutes,
        }
    start_utc = _parse_utc_dt(mat_ev.utc_instant)
    duration = (
        mat_ev.duration_minutes
        if mat_ev.duration_minutes is not None and 1 <= mat_ev.duration_minutes <= 20160
        else fallback_duration_minutes
    )
    end_utc = (
        start_utc + timedelta(minutes=duration)
        if start_utc is not None and duration is not None
        else start_utc
    )
    return {
        "time_basis": mat_ev.time_basis,
        "start_utc": start_utc,
        "end_utc": end_utc,
        "local_date": _parse_iso_date(mat_ev.local_date),
        "local_time": _parse_iso_time(mat_ev.local_time),
        "iana_timezone": mat_ev.iana_timezone or None,
        "offset_seconds": mat_ev.offset_at_confirmation_seconds,
        "fold": mat_ev.fold,
        "ambiguous_policy": mat_ev.disambiguation,
        "nonexistent_policy": mat_ev.nonexistent_policy,
        "tzdb_version": mat_ev.tzdb_version or None,
        "duration_minutes": duration,
    }


def _to_leg_entity(row: TripLegModel) -> StoredTripLeg:
    return StoredTripLeg(
        id=row.id,
        plan_id=row.plan_id,
        leg_key=row.leg_key,
        position=int(row.position),
        city_code=row.city_code,
        country_code=row.country_code,
        timezone=row.timezone,
        start_day=int(row.start_day),
        end_day=int(row.end_day),
        nights=int(row.nights),
        started=bool(row.started),
        estimated_minor=int(row.estimated_minor) if row.estimated_minor is not None else None,
        source_stop_key=row.source_stop_key,
        transport_settings_json=(
            dict(row.transport_settings_json) if row.transport_settings_json is not None else None
        ),
    )


def _to_inter_leg_transit_entity(row: InterLegTransitModel) -> StoredInterLegTransit:
    return StoredInterLegTransit(
        id=row.id,
        plan_id=row.plan_id,
        transit_key=row.transit_key,
        position=int(row.position),
        from_leg_key=row.from_leg_key,
        to_leg_key=row.to_leg_key,
        status=cast(TransitStatus, row.status),
        options=transit_options_from_json(list(row.options_json)),
        selected_option_id=row.selected_option_id,
        overnight_kind=cast(OvernightKind, row.overnight_kind),
        overnight_nights=int(row.overnight_nights),
        departure_day=int(row.departure_day) if row.departure_day is not None else None,
        departure_minute_of_day=(
            int(row.departure_minute_of_day) if row.departure_minute_of_day is not None else None
        ),
        started=bool(row.started),
        estimated_minor=int(row.estimated_minor) if row.estimated_minor is not None else None,
        estimated_duration_minutes=(
            int(row.estimated_duration_minutes)
            if row.estimated_duration_minutes is not None
            else None
        ),
        included_in_main_ticket=bool(row.included_in_main_ticket),
    )


def _to_boundary_transit_entity(row: TripBoundaryTransitModel) -> StoredTripBoundaryTransit:
    return StoredTripBoundaryTransit(
        id=row.id,
        plan_id=row.plan_id,
        boundary_key=row.boundary_key,
        boundary_kind=cast(BoundaryKind, row.boundary_kind),
        from_location_code=row.from_location_code,
        to_location_code=row.to_location_code,
        leg_key=row.leg_key,
        status=cast(TransitStatus, row.status),
        options=transit_options_from_json(list(row.options_json)),
        selected_option_id=row.selected_option_id,
        departure_day=int(row.departure_day) if row.departure_day is not None else None,
    )


def _to_day_trip_entity(row: DayTripDestinationModel) -> StoredDayTripDestination:
    return StoredDayTripDestination(
        id=row.id,
        plan_id=row.plan_id,
        day_trip_key=row.day_trip_key,
        base_leg_key=row.base_leg_key,
        city_code=row.city_code,
        country_code=row.country_code,
        scheduled_day=int(row.scheduled_day) if row.scheduled_day is not None else None,
        return_minute_of_day=(
            int(row.return_minute_of_day) if row.return_minute_of_day is not None else None
        ),
        place_ids=tuple(str(pid) for pid in row.place_ids_json),
        estimated_minor=int(row.estimated_minor) if row.estimated_minor is not None else None,
        notes=row.notes,
    )


def _to_needs_review_entity(row: NeedsReviewEntryModel) -> StoredNeedsReviewEntry:
    return StoredNeedsReviewEntry(
        id=row.id,
        plan_id=row.plan_id,
        entry_key=row.entry_key,
        source_kind=cast(NeedsReviewSourceKind, row.source_kind),
        source_id=row.source_id,
        reason=row.reason,
        original_target_id=row.original_target_id,
        resolution_status=cast(NeedsReviewResolutionStatus, row.resolution_status),
        resolved_at=row.resolved_at,
    )


def _to_booking_entity(row: BookingModel) -> StoredBooking:
    fold_val: Literal[0, 1] | None = 0 if row.fold == 0 else (1 if row.fold == 1 else None)
    return StoredBooking(
        id=row.id,
        plan_id=row.plan_id,
        trip_id=row.trip_id,
        scope_id=row.scope_id,
        owner_account_id=row.owner_account_id,
        booking_key=row.booking_key,
        sort_order=int(row.sort_order),
        title=row.title,
        is_hard_booking=bool(row.is_hard_booking),
        target_kind=cast(BookingTargetKind, row.target_kind),
        target_id=row.target_id,
        scheduled_day=int(row.scheduled_day) if row.scheduled_day is not None else None,
        status=cast(NormalizedBookingStatus, row.status),
        time_basis=cast(NormalizedTimeBasis, row.time_basis),
        start_utc=row.start_utc,
        end_utc=row.end_utc,
        local_date=row.local_date,
        local_time=row.local_time,
        iana_timezone=row.iana_timezone,
        offset_seconds=int(row.offset_seconds) if row.offset_seconds is not None else None,
        fold=fold_val,
        ambiguous_policy=(
            cast(MaterializedAmbiguousPolicy, row.ambiguous_policy)
            if row.ambiguous_policy is not None
            else None
        ),
        nonexistent_policy=(
            cast(MaterializedNonexistentPolicy, row.nonexistent_policy)
            if row.nonexistent_policy is not None
            else None
        ),
        tzdb_version=row.tzdb_version,
        duration_minutes=(int(row.duration_minutes) if row.duration_minutes is not None else None),
        check_in_buffer_minutes=int(row.check_in_buffer_minutes),
        provider_name=row.provider_name,
        confirmation_ref_redacted=row.confirmation_ref_redacted,
        confirmation_ref_encrypted_or_redacted=row.confirmation_ref_encrypted_or_redacted,
        source_amount_minor=(
            int(row.source_amount_minor) if row.source_amount_minor is not None else None
        ),
        source_currency=row.source_currency,
        converted_trip_minor=(
            int(row.converted_trip_minor) if row.converted_trip_minor is not None else None
        ),
        trip_currency=row.trip_currency,
        fx_snapshot_id=row.fx_snapshot_id,
        linked_estimate_key=row.linked_estimate_key,
        free_cancellation_deadline_utc=row.free_cancellation_deadline_utc,
        place_id=row.place_id,
        notes=row.notes,
        version=int(row.version),
        deleted_at=row.deleted_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_schedule_item_entity(
    row: ScheduleItemModel,
    *,
    booking_key: str | None = None,
) -> StoredScheduleItem:
    fold_val: Literal[0, 1] | None = 0 if row.fold == 0 else (1 if row.fold == 1 else None)
    return StoredScheduleItem(
        id=row.id,
        plan_id=row.plan_id,
        trip_id=row.trip_id,
        scope_id=row.scope_id,
        owner_account_id=row.owner_account_id,
        item_key=row.item_key,
        sort_order=int(row.sort_order),
        leg_key=row.leg_key,
        day_trip_key=row.day_trip_key,
        title=row.title,
        kind=cast(ScheduleItemKind, row.kind),
        fixity=cast(ScheduleFixity, row.fixity),
        plan_status=cast(ScheduleItemStatus, row.plan_status),
        execution_status=cast(ScheduleExecutionStatus, row.execution_status),
        day_index=int(row.day_index) if row.day_index is not None else None,
        start_minute=int(row.start_minute),
        end_minute=int(row.end_minute),
        time_basis=cast(NormalizedTimeBasis, row.time_basis),
        start_utc=row.start_utc,
        end_utc=row.end_utc,
        local_date=row.local_date,
        local_time=row.local_time,
        iana_timezone=row.iana_timezone,
        offset_seconds=int(row.offset_seconds) if row.offset_seconds is not None else None,
        fold=fold_val,
        ambiguous_policy=(
            cast(MaterializedAmbiguousPolicy, row.ambiguous_policy)
            if row.ambiguous_policy is not None
            else None
        ),
        nonexistent_policy=(
            cast(MaterializedNonexistentPolicy, row.nonexistent_policy)
            if row.nonexistent_policy is not None
            else None
        ),
        tzdb_version=row.tzdb_version,
        duration_minutes=int(row.duration_minutes),
        booking_id=row.booking_id,
        booking_key=booking_key,
        place_id=row.place_id,
        legacy_place_key=row.legacy_place_key,
        child_place_ids=tuple(str(pid) for pid in row.child_place_ids_json),
        participants=tuple(str(p) for p in row.participants_json),
        meals_included=tuple(str(m) for m in row.meals_included_json),
        is_meal=bool(row.is_meal),
        is_must_go=bool(row.is_must_go),
        indoor_suitable=row.indoor_suitable,
        dismissed_warnings=tuple(str(w) for w in row.dismissed_warnings_json),
        segment_transport=(
            dict(row.segment_transport_json) if row.segment_transport_json is not None else None
        ),
        notes=row.notes,
        version=int(row.version),
        deleted_at=row.deleted_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_lodging_entity(row: TripLodgingModel) -> StoredTripLodging:
    return StoredTripLodging(
        id=row.id,
        plan_id=row.plan_id,
        trip_id=row.trip_id,
        scope_id=row.scope_id,
        owner_account_id=row.owner_account_id,
        leg_key=row.leg_key,
        name=row.name,
        address=row.address,
        latitude=float(row.latitude) if row.latitude is not None else None,
        longitude=float(row.longitude) if row.longitude is not None else None,
        check_in_local_date=row.check_in_local_date,
        check_in_local_time=row.check_in_local_time,
        check_out_local_date=row.check_out_local_date,
        check_out_local_time=row.check_out_local_time,
        iana_timezone=row.iana_timezone,
        occupants=int(row.occupants),
        estimated_minor=int(row.estimated_minor) if row.estimated_minor is not None else None,
        booking_id=row.booking_id,
        notes=row.notes,
        version=int(row.version),
        deleted_at=row.deleted_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlAlchemyItineraryRepository:
    """SQLAlchemy repository for Planning/Active TripPlans & normalized execution tables."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _booking_key_map_for_ids(self, booking_ids: set[UUID]) -> dict[UUID, str]:
        if not booking_ids:
            return {}
        rows = (
            await self._session.execute(
                select(BookingModel.id, BookingModel.booking_key).where(
                    BookingModel.id.in_(booking_ids)
                )
            )
        ).all()
        return {row[0]: str(row[1]) for row in rows}

    async def _sync_derived_plan_json_projections(self, *, plan_id: UUID) -> None:
        """Regenerate read-only v2 compatibility JSON columns from authoritative normalized rows."""
        active_bookings = (
            await self._session.scalars(
                select(BookingModel)
                .where(
                    BookingModel.plan_id == plan_id,
                    BookingModel.deleted_at.is_(None),
                    BookingModel.status.in_(("ACTIVE", "NEEDS_REVIEW")),
                )
                .order_by(BookingModel.sort_order.asc(), BookingModel.booking_key.asc())
            )
        ).all()
        bk_key_by_id = {b.id: b.booking_key for b in active_bookings}

        active_items = (
            await self._session.scalars(
                select(ScheduleItemModel)
                .where(
                    ScheduleItemModel.plan_id == plan_id,
                    ScheduleItemModel.deleted_at.is_(None),
                )
                .order_by(ScheduleItemModel.sort_order.asc(), ScheduleItemModel.item_key.asc())
            )
        ).all()
        missing_bk_ids = {
            it.booking_id
            for it in active_items
            if it.booking_id is not None and it.booking_id not in bk_key_by_id
        }
        if missing_bk_ids:
            bk_key_by_id.update(await self._booking_key_map_for_ids(missing_bk_ids))

        booking_records = tuple(_to_booking_entity(b).to_booking_record() for b in active_bookings)
        item_records = tuple(
            _to_schedule_item_entity(
                it,
                booking_key=bk_key_by_id.get(it.booking_id) if it.booking_id is not None else None,
            ).to_schedule_item_record()
            for it in active_items
        )
        await self._session.execute(
            update(TripPlanModel)
            .where(TripPlanModel.id == plan_id)
            .values(
                bookings_json=bookings_to_json(booking_records),
                schedule_items_json=schedule_items_to_json(item_records),
            )
        )
        await self._session.flush()

    async def _hydrate_plans(self, models: Sequence[TripPlanModel]) -> list[StoredTripPlan]:
        if not models:
            return []
        plan_ids = [m.id for m in models]

        legs = (
            await self._session.scalars(
                select(TripLegModel)
                .where(TripLegModel.plan_id.in_(plan_ids), TripLegModel.deleted_at.is_(None))
                .order_by(TripLegModel.position.asc())
            )
        ).all()
        transits = (
            await self._session.scalars(
                select(InterLegTransitModel)
                .where(
                    InterLegTransitModel.plan_id.in_(plan_ids),
                    InterLegTransitModel.deleted_at.is_(None),
                )
                .order_by(InterLegTransitModel.position.asc())
            )
        ).all()
        boundaries = (
            await self._session.scalars(
                select(TripBoundaryTransitModel)
                .where(
                    TripBoundaryTransitModel.plan_id.in_(plan_ids),
                    TripBoundaryTransitModel.deleted_at.is_(None),
                )
                .order_by(TripBoundaryTransitModel.boundary_kind.asc())
            )
        ).all()
        day_trips = (
            await self._session.scalars(
                select(DayTripDestinationModel)
                .where(
                    DayTripDestinationModel.plan_id.in_(plan_ids),
                    DayTripDestinationModel.deleted_at.is_(None),
                )
                .order_by(DayTripDestinationModel.day_trip_key.asc())
            )
        ).all()
        needs_review = (
            await self._session.scalars(
                select(NeedsReviewEntryModel)
                .where(NeedsReviewEntryModel.plan_id.in_(plan_ids))
                .order_by(NeedsReviewEntryModel.entry_key.asc())
            )
        ).all()
        # Single authority: always hydrate bookings and schedule_items from normalized tables.
        booking_rows = (
            await self._session.scalars(
                select(BookingModel)
                .where(
                    BookingModel.plan_id.in_(plan_ids),
                    BookingModel.deleted_at.is_(None),
                )
                .order_by(BookingModel.sort_order.asc(), BookingModel.booking_key.asc())
            )
        ).all()
        item_rows = (
            await self._session.scalars(
                select(ScheduleItemModel)
                .where(
                    ScheduleItemModel.plan_id.in_(plan_ids),
                    ScheduleItemModel.deleted_at.is_(None),
                )
                .order_by(ScheduleItemModel.sort_order.asc(), ScheduleItemModel.item_key.asc())
            )
        ).all()

        bk_key_by_id: dict[UUID, str] = {b.id: b.booking_key for b in booking_rows}
        extra_bk_ids = {
            it.booking_id
            for it in item_rows
            if it.booking_id is not None and it.booking_id not in bk_key_by_id
        }
        if extra_bk_ids:
            bk_key_by_id.update(await self._booking_key_map_for_ids(extra_bk_ids))

        legs_by_plan: dict[UUID, list[StoredTripLeg]] = {}
        for leg in legs:
            legs_by_plan.setdefault(leg.plan_id, []).append(_to_leg_entity(leg))
        transits_by_plan: dict[UUID, list[StoredInterLegTransit]] = {}
        for tr in transits:
            transits_by_plan.setdefault(tr.plan_id, []).append(_to_inter_leg_transit_entity(tr))
        boundaries_by_plan: dict[UUID, list[StoredTripBoundaryTransit]] = {}
        for bt in boundaries:
            boundaries_by_plan.setdefault(bt.plan_id, []).append(_to_boundary_transit_entity(bt))
        dts_by_plan: dict[UUID, list[StoredDayTripDestination]] = {}
        for dt in day_trips:
            dts_by_plan.setdefault(dt.plan_id, []).append(_to_day_trip_entity(dt))
        nr_by_plan: dict[UUID, list[StoredNeedsReviewEntry]] = {}
        for nr in needs_review:
            nr_by_plan.setdefault(nr.plan_id, []).append(_to_needs_review_entity(nr))
        bookings_by_plan: dict[UUID, list[StoredBooking]] = {}
        for bk in booking_rows:
            if bk.status in ("ACTIVE", "NEEDS_REVIEW"):
                bookings_by_plan.setdefault(bk.plan_id, []).append(_to_booking_entity(bk))
        items_by_plan: dict[UUID, list[StoredScheduleItem]] = {}
        for it in item_rows:
            items_by_plan.setdefault(it.plan_id, []).append(
                _to_schedule_item_entity(
                    it,
                    booking_key=(
                        bk_key_by_id.get(it.booking_id) if it.booking_id is not None else None
                    ),
                )
            )

        result: list[StoredTripPlan] = []
        for m in models:
            day_contexts = tuple(
                (int(pair[0]), str(pair[1])) for pair in m.day_budget_contexts_json
            )
            result.append(
                StoredTripPlan(
                    id=m.id,
                    trip_id=m.trip_id,
                    scope_id=m.scope_id,
                    owner_account_id=m.owner_account_id,
                    plan_revision=int(m.plan_revision),
                    plan_revision_id=m.plan_revision_id,
                    rule_set_version=m.rule_set_version,
                    total_days=int(m.total_days),
                    expected_travelers=int(m.expected_travelers),
                    start_boundary=boundary_from_dict(m.start_boundary_json),
                    end_boundary=boundary_from_dict(m.end_boundary_json),
                    day_budget_contexts=day_contexts,
                    wishlist_place_ids=tuple(str(pid) for pid in m.wishlist_place_ids_json),
                    bookings=tuple(bk.to_booking_record() for bk in bookings_by_plan.get(m.id, ())),
                    schedule_items=tuple(
                        it.to_schedule_item_record() for it in items_by_plan.get(m.id, ())
                    ),
                    source_candidate_route_id=m.source_candidate_route_id,
                    created_at=m.created_at,
                    updated_at=m.updated_at,
                    legs=tuple(legs_by_plan.get(m.id, ())),
                    inter_leg_transits=tuple(transits_by_plan.get(m.id, ())),
                    boundary_transits=tuple(boundaries_by_plan.get(m.id, ())),
                    day_trips=tuple(dts_by_plan.get(m.id, ())),
                    needs_review=tuple(nr_by_plan.get(m.id, ())),
                    materialized_events=materialized_events_from_json(
                        list(m.materialized_events_json)
                    ),
                )
            )
        return result

    async def get_plan_by_id(self, *, plan_id: UUID) -> StoredTripPlan | None:
        row = (
            await self._session.scalars(select(TripPlanModel).where(TripPlanModel.id == plan_id))
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_plans([row]))[0]

    async def get_plan_by_id_for_update(self, *, plan_id: UUID) -> StoredTripPlan | None:
        row = (
            await self._session.scalars(
                select(TripPlanModel).where(TripPlanModel.id == plan_id).with_for_update()
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_plans([row]))[0]

    async def get_plan_by_trip_id(self, *, trip_id: UUID) -> StoredTripPlan | None:
        row = (
            await self._session.scalars(
                select(TripPlanModel).where(TripPlanModel.trip_id == trip_id)
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_plans([row]))[0]

    async def get_plan_by_trip_id_for_update(self, *, trip_id: UUID) -> StoredTripPlan | None:
        row = (
            await self._session.scalars(
                select(TripPlanModel).where(TripPlanModel.trip_id == trip_id).with_for_update()
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_plans([row]))[0]

    async def list_visible_plans(self) -> list[StoredTripPlan]:
        rows = (
            await self._session.scalars(select(TripPlanModel).order_by(TripPlanModel.id.asc()))
        ).all()
        return await self._hydrate_plans(rows)

    async def upsert_plan_snapshot(
        self,
        plan: StoredTripPlan,
        *,
        retired_at: datetime,
    ) -> StoredTripPlan:
        diff = await self.upsert_plan_snapshot_with_diff(plan, retired_at=retired_at)
        return diff.plan

    async def upsert_plan_snapshot_with_diff(
        self,
        plan: StoredTripPlan,
        *,
        retired_at: datetime,
    ) -> PlanSnapshotDiff:
        existing = (
            await self._session.scalars(select(TripPlanModel).where(TripPlanModel.id == plan.id))
        ).one_or_none()

        prior_leg_transport_by_key: dict[str, dict[str, Any] | None] = {}
        if existing is None:
            ins = (
                pg_insert(TripPlanModel)
                .values(
                    id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    plan_revision=plan.plan_revision,
                    plan_revision_id=plan.plan_revision_id,
                    rule_set_version=plan.rule_set_version,
                    total_days=plan.total_days,
                    expected_travelers=plan.expected_travelers,
                    start_boundary_json=boundary_to_dict(plan.start_boundary),
                    end_boundary_json=boundary_to_dict(plan.end_boundary),
                    day_budget_contexts_json=[
                        [d, sid] for d, sid in sorted(plan.day_budget_contexts)
                    ],
                    wishlist_place_ids_json=list(plan.wishlist_place_ids),
                    bookings_json=[],
                    schedule_items_json=[],
                    materialized_events_json=materialized_events_to_json(plan.materialized_events),
                    source_candidate_route_id=plan.source_candidate_route_id,
                    created_at=plan.created_at,
                    updated_at=plan.updated_at,
                )
                .returning(TripPlanModel)
            )
            await self._session.scalars(ins)
            await self._session.flush()
        else:
            existing_legs = (
                await self._session.scalars(
                    select(TripLegModel).where(
                        TripLegModel.plan_id == plan.id,
                        TripLegModel.deleted_at.is_(None),
                    )
                )
            ).all()
            for prior_leg in existing_legs:
                if prior_leg.transport_settings_json is not None:
                    prior_leg_transport_by_key[prior_leg.leg_key] = dict(
                        prior_leg.transport_settings_json
                    )
            upd = (
                update(TripPlanModel)
                .where(TripPlanModel.id == plan.id)
                .values(
                    plan_revision=plan.plan_revision,
                    plan_revision_id=plan.plan_revision_id,
                    rule_set_version=plan.rule_set_version,
                    total_days=plan.total_days,
                    expected_travelers=plan.expected_travelers,
                    start_boundary_json=boundary_to_dict(plan.start_boundary),
                    end_boundary_json=boundary_to_dict(plan.end_boundary),
                    day_budget_contexts_json=[
                        [d, sid] for d, sid in sorted(plan.day_budget_contexts)
                    ],
                    wishlist_place_ids_json=list(plan.wishlist_place_ids),
                    materialized_events_json=materialized_events_to_json(plan.materialized_events),
                    source_candidate_route_id=plan.source_candidate_route_id,
                    updated_at=plan.updated_at,
                )
            )
            await self._session.execute(upd)
            for child_model in (
                TripLegModel,
                InterLegTransitModel,
                TripBoundaryTransitModel,
                DayTripDestinationModel,
            ):
                await self._session.execute(
                    update(child_model)
                    .where(
                        child_model.plan_id == plan.id,
                        child_model.deleted_at.is_(None),
                    )
                    .values(deleted_at=retired_at, updated_at=retired_at)
                )
            await self._session.flush()

        for leg in plan.legs:
            preserved_transport = (
                dict(leg.transport_settings_json)
                if leg.transport_settings_json is not None
                else prior_leg_transport_by_key.get(leg.leg_key)
            )
            self._session.add(
                TripLegModel(
                    id=leg.id,
                    plan_id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    leg_key=leg.leg_key,
                    position=leg.position,
                    city_code=leg.city_code,
                    country_code=leg.country_code,
                    timezone=leg.timezone,
                    start_day=leg.start_day,
                    end_day=leg.end_day,
                    nights=leg.nights,
                    started=leg.started,
                    estimated_minor=leg.estimated_minor,
                    source_stop_key=leg.source_stop_key,
                    transport_settings_json=preserved_transport,
                    deleted_at=None,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
            )
        for tr in plan.inter_leg_transits:
            self._session.add(
                InterLegTransitModel(
                    id=tr.id,
                    plan_id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    transit_key=tr.transit_key,
                    position=tr.position,
                    from_leg_key=tr.from_leg_key,
                    to_leg_key=tr.to_leg_key,
                    status=tr.status,
                    options_json=transit_options_to_json(tr.options),
                    selected_option_id=tr.selected_option_id,
                    overnight_kind=tr.overnight_kind,
                    overnight_nights=tr.overnight_nights,
                    departure_day=tr.departure_day,
                    departure_minute_of_day=tr.departure_minute_of_day,
                    started=tr.started,
                    estimated_minor=tr.estimated_minor,
                    estimated_duration_minutes=tr.estimated_duration_minutes,
                    included_in_main_ticket=tr.included_in_main_ticket,
                    deleted_at=None,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
            )
        for bt in plan.boundary_transits:
            self._session.add(
                TripBoundaryTransitModel(
                    id=bt.id,
                    plan_id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    boundary_key=bt.boundary_key,
                    boundary_kind=bt.boundary_kind,
                    from_location_code=bt.from_location_code,
                    to_location_code=bt.to_location_code,
                    leg_key=bt.leg_key,
                    status=bt.status,
                    options_json=transit_options_to_json(bt.options),
                    selected_option_id=bt.selected_option_id,
                    departure_day=bt.departure_day,
                    deleted_at=None,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
            )
        for dt in plan.day_trips:
            self._session.add(
                DayTripDestinationModel(
                    id=dt.id,
                    plan_id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    day_trip_key=dt.day_trip_key,
                    base_leg_key=dt.base_leg_key,
                    city_code=dt.city_code,
                    country_code=dt.country_code,
                    scheduled_day=dt.scheduled_day,
                    return_minute_of_day=dt.return_minute_of_day,
                    place_ids_json=list(dt.place_ids),
                    estimated_minor=dt.estimated_minor,
                    notes=dt.notes,
                    deleted_at=None,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
            )
        for nr in plan.needs_review:
            nr_stmt = (
                pg_insert(NeedsReviewEntryModel)
                .values(
                    id=nr.id,
                    plan_id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    entry_key=nr.entry_key,
                    source_kind=nr.source_kind,
                    source_id=nr.source_id,
                    reason=nr.reason,
                    original_target_id=nr.original_target_id,
                    resolution_status=nr.resolution_status,
                    resolved_at=nr.resolved_at,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
                .on_conflict_do_update(
                    constraint="uq_needs_review_entries_plan_key",
                    set_={
                        "reason": nr.reason,
                        "original_target_id": nr.original_target_id,
                        "resolution_status": nr.resolution_status,
                        "resolved_at": nr.resolved_at,
                        "updated_at": plan.updated_at,
                    },
                )
            )
            await self._session.execute(nr_stmt)

        # Stable-key diff into authoritative public.bookings and public.schedule_items.
        mat_by_key = {ev.item_id: ev for ev in plan.materialized_events}
        changed_bookings = await self._diff_plan_bookings(
            plan=plan,
            mat_by_key=mat_by_key,
            retired_at=retired_at,
        )
        changed_items = await self._diff_plan_schedule_items(
            plan=plan,
            mat_by_key=mat_by_key,
            retired_at=retired_at,
        )

        await self._session.flush()
        await self._sync_derived_plan_json_projections(plan_id=plan.id)
        hydrated = await self.get_plan_by_id(plan_id=plan.id)
        if hydrated is None:
            raise RuntimeError("Failed to reload upserted trip_plans row.")
        return PlanSnapshotDiff(
            plan=hydrated,
            changed_bookings=tuple(changed_bookings),
            changed_schedule_items=tuple(changed_items),
        )

    async def _diff_plan_bookings(
        self,
        *,
        plan: StoredTripPlan,
        mat_by_key: Mapping[str, StoredMaterializedEvent],
        retired_at: datetime,
    ) -> list[StoredBooking]:
        all_rows = (
            await self._session.scalars(select(BookingModel).where(BookingModel.plan_id == plan.id))
        ).all()
        used_ids = {r.id for r in all_rows}
        active_by_key = {r.booking_key: r for r in all_rows if r.deleted_at is None}
        incoming_keys = {bk.booking_id for bk in plan.bookings}
        changed: list[StoredBooking] = []

        for idx, bk in enumerate(plan.bookings):
            existing = active_by_key.get(bk.booking_id)
            mat_ev = mat_by_key.get(bk.booking_id)
            temporal = (
                _temporal_from_materialized_event(mat_ev, fallback_duration_minutes=None)
                if mat_ev is not None
                else None
            )
            if existing is not None:
                mutated = (
                    existing.title != bk.title
                    or bool(existing.is_hard_booking) != bk.is_hard_booking
                    or existing.target_kind != bk.target_kind
                    or existing.target_id != bk.target_id
                    or existing.scheduled_day != bk.scheduled_day
                    or existing.status != bk.status
                )
                if temporal is not None and (
                    existing.time_basis != temporal["time_basis"]
                    or existing.start_utc != temporal["start_utc"]
                    or existing.end_utc != temporal["end_utc"]
                    or existing.local_date != temporal["local_date"]
                    or existing.local_time != temporal["local_time"]
                    or existing.iana_timezone != temporal["iana_timezone"]
                    or existing.offset_seconds != temporal["offset_seconds"]
                    or existing.fold != temporal["fold"]
                    or existing.ambiguous_policy != temporal["ambiguous_policy"]
                    or existing.nonexistent_policy != temporal["nonexistent_policy"]
                    or existing.tzdb_version != temporal["tzdb_version"]
                ):
                    mutated = True

                if mutated:
                    existing.title = bk.title
                    existing.is_hard_booking = bk.is_hard_booking
                    existing.target_kind = bk.target_kind
                    existing.target_id = bk.target_id
                    existing.scheduled_day = bk.scheduled_day
                    existing.status = bk.status
                    existing.sort_order = idx
                    if temporal is not None:
                        existing.time_basis = temporal["time_basis"]
                        existing.start_utc = temporal["start_utc"]
                        existing.end_utc = temporal["end_utc"]
                        existing.local_date = temporal["local_date"]
                        existing.local_time = temporal["local_time"]
                        existing.iana_timezone = temporal["iana_timezone"]
                        existing.offset_seconds = temporal["offset_seconds"]
                        existing.fold = temporal["fold"]
                        existing.ambiguous_policy = temporal["ambiguous_policy"]
                        existing.nonexistent_policy = temporal["nonexistent_policy"]
                        existing.tzdb_version = temporal["tzdb_version"]
                        if temporal["duration_minutes"] is not None:
                            existing.duration_minutes = temporal["duration_minutes"]
                    existing.version = int(existing.version) + 1
                    existing.updated_at = plan.updated_at
                    changed.append(_to_booking_entity(existing))
                elif int(existing.sort_order) != idx:
                    existing.sort_order = idx
            else:
                bk_id = deterministic_booking_uuid(plan.id, bk.booking_id)
                if bk_id in used_ids:
                    bk_id = uuid4()
                used_ids.add(bk_id)
                new_model = BookingModel(
                    id=bk_id,
                    plan_id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    booking_key=bk.booking_id,
                    sort_order=idx,
                    title=bk.title,
                    is_hard_booking=bk.is_hard_booking,
                    target_kind=bk.target_kind,
                    target_id=bk.target_id,
                    scheduled_day=bk.scheduled_day,
                    status=bk.status,
                    time_basis=temporal["time_basis"] if temporal is not None else "RELATIVE_DAY",
                    start_utc=temporal["start_utc"] if temporal is not None else None,
                    end_utc=temporal["end_utc"] if temporal is not None else None,
                    local_date=temporal["local_date"] if temporal is not None else None,
                    local_time=temporal["local_time"] if temporal is not None else None,
                    iana_timezone=temporal["iana_timezone"] if temporal is not None else None,
                    offset_seconds=temporal["offset_seconds"] if temporal is not None else None,
                    fold=temporal["fold"] if temporal is not None else None,
                    ambiguous_policy=(
                        temporal["ambiguous_policy"] if temporal is not None else None
                    ),
                    nonexistent_policy=(
                        temporal["nonexistent_policy"] if temporal is not None else None
                    ),
                    tzdb_version=temporal["tzdb_version"] if temporal is not None else None,
                    duration_minutes=(
                        temporal["duration_minutes"] if temporal is not None else None
                    ),
                    check_in_buffer_minutes=0,
                    provider_name="",
                    confirmation_ref_redacted=None,
                    confirmation_ref_encrypted_or_redacted=None,
                    source_amount_minor=None,
                    source_currency=None,
                    converted_trip_minor=None,
                    trip_currency=None,
                    fx_snapshot_id=None,
                    linked_estimate_key=None,
                    free_cancellation_deadline_utc=None,
                    place_id=None,
                    notes="",
                    version=1,
                    deleted_at=None,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
                self._session.add(new_model)
                changed.append(_to_booking_entity(new_model))

        for key, existing in sorted(active_by_key.items()):
            if existing.status == "CANCELLED":
                continue
            if key not in incoming_keys:
                existing.deleted_at = retired_at
                existing.version = int(existing.version) + 1
                existing.updated_at = retired_at
                changed.append(_to_booking_entity(existing))

        await self._session.flush()
        return changed

    async def _diff_plan_schedule_items(
        self,
        *,
        plan: StoredTripPlan,
        mat_by_key: Mapping[str, StoredMaterializedEvent],
        retired_at: datetime,
    ) -> list[StoredScheduleItem]:
        active_bks = (
            await self._session.scalars(
                select(BookingModel).where(
                    BookingModel.plan_id == plan.id,
                    BookingModel.deleted_at.is_(None),
                )
            )
        ).all()
        bk_id_by_key = {b.booking_key: b.id for b in active_bks}
        bk_key_by_id = {b.id: b.booking_key for b in active_bks}

        candidate_place_uuids: set[UUID] = set()
        for it in plan.schedule_items:
            if it.place_id is not None:
                with contextlib.suppress(ValueError):
                    candidate_place_uuids.add(UUID(it.place_id))
        owned_place_ids: set[UUID] = set()
        if candidate_place_uuids:
            owned_rows = (
                await self._session.scalars(
                    select(PlaceModel.id).where(
                        PlaceModel.id.in_(candidate_place_uuids),
                        PlaceModel.owner_account_id == plan.owner_account_id,
                    )
                )
            ).all()
            owned_place_ids = set(owned_rows)

        all_item_rows = (
            await self._session.scalars(
                select(ScheduleItemModel).where(ScheduleItemModel.plan_id == plan.id)
            )
        ).all()
        used_item_ids = {r.id for r in all_item_rows}
        active_by_key = {r.item_key: r for r in all_item_rows if r.deleted_at is None}
        incoming_keys = {it.item_id for it in plan.schedule_items}
        changed: list[StoredScheduleItem] = []

        for idx, it in enumerate(plan.schedule_items):
            resolved_bk_id = bk_id_by_key.get(it.booking_id) if it.booking_id is not None else None
            place_uuid: UUID | None = None
            legacy_place_key: str | None = None
            if it.place_id is not None:
                try:
                    parsed_place = UUID(it.place_id)
                except ValueError:
                    parsed_place = None
                if parsed_place is not None and parsed_place in owned_place_ids:
                    place_uuid = parsed_place
                else:
                    legacy_place_key = it.place_id

            derived_duration = max(1, it.end_minute - it.start_minute)
            mat_ev = mat_by_key.get(it.item_id)
            temporal = (
                _temporal_from_materialized_event(
                    mat_ev, fallback_duration_minutes=derived_duration
                )
                if mat_ev is not None
                else None
            )
            existing = active_by_key.get(it.item_id)
            participants_list = list(it.participants)
            if existing is not None:
                mutated = (
                    existing.leg_key != it.leg_id
                    or existing.day_trip_key != it.day_trip_id
                    or existing.title != it.title
                    or existing.day_index != it.day_index
                    or int(existing.start_minute) != it.start_minute
                    or int(existing.end_minute) != it.end_minute
                    or existing.fixity != it.fixity
                    or existing.booking_id != resolved_bk_id
                    or existing.place_id != place_uuid
                    or existing.legacy_place_key != legacy_place_key
                    or list(existing.participants_json) != participants_list
                    or existing.plan_status != it.status
                )
                if temporal is not None and (
                    existing.time_basis != temporal["time_basis"]
                    or existing.start_utc != temporal["start_utc"]
                    or existing.end_utc != temporal["end_utc"]
                    or existing.local_date != temporal["local_date"]
                    or existing.local_time != temporal["local_time"]
                    or existing.iana_timezone != temporal["iana_timezone"]
                    or existing.offset_seconds != temporal["offset_seconds"]
                    or existing.fold != temporal["fold"]
                    or existing.ambiguous_policy != temporal["ambiguous_policy"]
                    or existing.nonexistent_policy != temporal["nonexistent_policy"]
                    or existing.tzdb_version != temporal["tzdb_version"]
                ):
                    mutated = True

                if mutated:
                    minute_changed = (
                        int(existing.start_minute) != it.start_minute
                        or int(existing.end_minute) != it.end_minute
                    )
                    existing.leg_key = it.leg_id
                    existing.day_trip_key = it.day_trip_id
                    existing.title = it.title
                    existing.day_index = it.day_index
                    existing.start_minute = it.start_minute
                    existing.end_minute = it.end_minute
                    existing.fixity = it.fixity
                    existing.booking_id = resolved_bk_id
                    existing.place_id = place_uuid
                    existing.legacy_place_key = legacy_place_key
                    existing.participants_json = participants_list
                    existing.plan_status = it.status
                    existing.sort_order = idx
                    if temporal is not None:
                        existing.time_basis = temporal["time_basis"]
                        existing.start_utc = temporal["start_utc"]
                        existing.end_utc = temporal["end_utc"]
                        existing.local_date = temporal["local_date"]
                        existing.local_time = temporal["local_time"] or time(
                            it.start_minute // 60, it.start_minute % 60, 0
                        )
                        existing.iana_timezone = temporal["iana_timezone"]
                        existing.offset_seconds = temporal["offset_seconds"]
                        existing.fold = temporal["fold"]
                        existing.ambiguous_policy = temporal["ambiguous_policy"]
                        existing.nonexistent_policy = temporal["nonexistent_policy"]
                        existing.tzdb_version = temporal["tzdb_version"]
                        existing.duration_minutes = temporal["duration_minutes"] or derived_duration
                    elif minute_changed:
                        preserved_sec = existing.local_time.second if existing.local_time else 0
                        existing.local_time = time(
                            it.start_minute // 60, it.start_minute % 60, preserved_sec
                        )
                        existing.duration_minutes = derived_duration
                    # Preserve R1.2-only execution metadata (execution_status, notes,
                    # dismissed_warnings_json, segment_transport_json, kind, etc.).
                    existing.version = int(existing.version) + 1
                    existing.updated_at = plan.updated_at
                    changed.append(
                        _to_schedule_item_entity(
                            existing,
                            booking_key=(
                                bk_key_by_id.get(resolved_bk_id)
                                if resolved_bk_id is not None
                                else None
                            ),
                        )
                    )
                elif int(existing.sort_order) != idx:
                    existing.sort_order = idx
            else:
                item_id = deterministic_schedule_item_uuid(plan.id, it.item_id)
                if item_id in used_item_ids:
                    item_id = uuid4()
                used_item_ids.add(item_id)
                local_t = (
                    temporal["local_time"]
                    if temporal is not None and temporal["local_time"] is not None
                    else time(it.start_minute // 60, it.start_minute % 60, 0)
                )
                new_item = ScheduleItemModel(
                    id=item_id,
                    plan_id=plan.id,
                    trip_id=plan.trip_id,
                    scope_id=plan.scope_id,
                    owner_account_id=plan.owner_account_id,
                    item_key=it.item_id,
                    sort_order=idx,
                    leg_key=it.leg_id,
                    day_trip_key=it.day_trip_id,
                    title=it.title,
                    kind="SINGLE_PLACE",
                    fixity=it.fixity,
                    plan_status=it.status,
                    execution_status="PLANNED",
                    day_index=it.day_index,
                    start_minute=it.start_minute,
                    end_minute=it.end_minute,
                    time_basis=temporal["time_basis"] if temporal is not None else "RELATIVE_DAY",
                    start_utc=temporal["start_utc"] if temporal is not None else None,
                    end_utc=temporal["end_utc"] if temporal is not None else None,
                    local_date=temporal["local_date"] if temporal is not None else None,
                    local_time=local_t,
                    iana_timezone=temporal["iana_timezone"] if temporal is not None else None,
                    offset_seconds=temporal["offset_seconds"] if temporal is not None else None,
                    fold=temporal["fold"] if temporal is not None else None,
                    ambiguous_policy=(
                        temporal["ambiguous_policy"] if temporal is not None else None
                    ),
                    nonexistent_policy=(
                        temporal["nonexistent_policy"] if temporal is not None else None
                    ),
                    tzdb_version=temporal["tzdb_version"] if temporal is not None else None,
                    duration_minutes=(
                        temporal["duration_minutes"]
                        if temporal is not None and temporal["duration_minutes"] is not None
                        else derived_duration
                    ),
                    booking_id=resolved_bk_id,
                    place_id=place_uuid,
                    legacy_place_key=legacy_place_key,
                    child_place_ids_json=[],
                    participants_json=participants_list,
                    meals_included_json=[],
                    is_meal=False,
                    is_must_go=False,
                    indoor_suitable=None,
                    dismissed_warnings_json=[],
                    segment_transport_json=None,
                    notes="",
                    version=1,
                    deleted_at=None,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
                self._session.add(new_item)
                changed.append(
                    _to_schedule_item_entity(
                        new_item,
                        booking_key=(
                            bk_key_by_id.get(resolved_bk_id) if resolved_bk_id is not None else None
                        ),
                    )
                )

        for key, existing in sorted(active_by_key.items()):
            if key not in incoming_keys:
                existing.deleted_at = retired_at
                existing.version = int(existing.version) + 1
                existing.updated_at = retired_at
                changed.append(
                    _to_schedule_item_entity(
                        existing,
                        booking_key=(
                            bk_key_by_id.get(existing.booking_id)
                            if existing.booking_id is not None
                            else None
                        ),
                    )
                )

        await self._session.flush()
        return changed

    # --- Normalized Booking CRUD ---

    async def get_booking_by_id(self, *, booking_id: UUID) -> StoredBooking | None:
        row = (
            await self._session.scalars(select(BookingModel).where(BookingModel.id == booking_id))
        ).one_or_none()
        return _to_booking_entity(row) if row is not None else None

    async def get_booking_for_update(self, *, booking_id: UUID) -> StoredBooking | None:
        row = (
            await self._session.scalars(
                select(BookingModel).where(BookingModel.id == booking_id).with_for_update()
            )
        ).one_or_none()
        return _to_booking_entity(row) if row is not None else None

    async def get_active_booking_by_key(
        self, *, plan_id: UUID, booking_key: str
    ) -> StoredBooking | None:
        row = (
            await self._session.scalars(
                select(BookingModel).where(
                    BookingModel.plan_id == plan_id,
                    BookingModel.booking_key == booking_key,
                    BookingModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        return _to_booking_entity(row) if row is not None else None

    async def list_bookings_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredBooking]:
        stmt = select(BookingModel).where(BookingModel.plan_id == plan_id)
        if not include_deleted:
            stmt = stmt.where(BookingModel.deleted_at.is_(None))
        stmt = stmt.order_by(BookingModel.sort_order.asc(), BookingModel.booking_key.asc())
        rows = (await self._session.scalars(stmt)).all()
        return [_to_booking_entity(r) for r in rows]

    async def list_visible_bookings(self) -> list[StoredBooking]:
        rows = (
            await self._session.scalars(select(BookingModel).order_by(BookingModel.id.asc()))
        ).all()
        return [_to_booking_entity(r) for r in rows]

    async def create_booking(self, booking: StoredBooking) -> StoredBooking:
        stmt = (
            pg_insert(BookingModel)
            .values(
                id=booking.id,
                plan_id=booking.plan_id,
                trip_id=booking.trip_id,
                scope_id=booking.scope_id,
                owner_account_id=booking.owner_account_id,
                booking_key=booking.booking_key,
                sort_order=booking.sort_order,
                title=booking.title,
                is_hard_booking=booking.is_hard_booking,
                target_kind=booking.target_kind,
                target_id=booking.target_id,
                scheduled_day=booking.scheduled_day,
                status=booking.status,
                time_basis=booking.time_basis,
                start_utc=booking.start_utc,
                end_utc=booking.end_utc,
                local_date=booking.local_date,
                local_time=booking.local_time,
                iana_timezone=booking.iana_timezone,
                offset_seconds=booking.offset_seconds,
                fold=booking.fold,
                ambiguous_policy=booking.ambiguous_policy,
                nonexistent_policy=booking.nonexistent_policy,
                tzdb_version=booking.tzdb_version,
                duration_minutes=booking.duration_minutes,
                check_in_buffer_minutes=booking.check_in_buffer_minutes,
                provider_name=booking.provider_name,
                confirmation_ref_redacted=booking.confirmation_ref_redacted,
                confirmation_ref_encrypted_or_redacted=(
                    booking.confirmation_ref_encrypted_or_redacted
                ),
                source_amount_minor=booking.source_amount_minor,
                source_currency=booking.source_currency,
                converted_trip_minor=booking.converted_trip_minor,
                trip_currency=booking.trip_currency,
                fx_snapshot_id=booking.fx_snapshot_id,
                linked_estimate_key=booking.linked_estimate_key,
                free_cancellation_deadline_utc=booking.free_cancellation_deadline_utc,
                place_id=booking.place_id,
                notes=booking.notes,
                version=booking.version,
                deleted_at=booking.deleted_at,
                created_at=booking.created_at,
                updated_at=booking.updated_at,
            )
            .returning(BookingModel)
        )
        try:
            row = (await self._session.scalars(stmt)).one()
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateBookingIdentifierError("Booking identifier conflict.") from exc
        return _to_booking_entity(row)

    async def update_booking(self, booking: StoredBooking) -> StoredBooking:
        stmt = (
            update(BookingModel)
            .where(BookingModel.id == booking.id)
            .values(
                sort_order=booking.sort_order,
                title=booking.title,
                is_hard_booking=booking.is_hard_booking,
                target_kind=booking.target_kind,
                target_id=booking.target_id,
                scheduled_day=booking.scheduled_day,
                status=booking.status,
                time_basis=booking.time_basis,
                start_utc=booking.start_utc,
                end_utc=booking.end_utc,
                local_date=booking.local_date,
                local_time=booking.local_time,
                iana_timezone=booking.iana_timezone,
                offset_seconds=booking.offset_seconds,
                fold=booking.fold,
                ambiguous_policy=booking.ambiguous_policy,
                nonexistent_policy=booking.nonexistent_policy,
                tzdb_version=booking.tzdb_version,
                duration_minutes=booking.duration_minutes,
                check_in_buffer_minutes=booking.check_in_buffer_minutes,
                provider_name=booking.provider_name,
                confirmation_ref_redacted=booking.confirmation_ref_redacted,
                confirmation_ref_encrypted_or_redacted=(
                    booking.confirmation_ref_encrypted_or_redacted
                ),
                source_amount_minor=booking.source_amount_minor,
                source_currency=booking.source_currency,
                converted_trip_minor=booking.converted_trip_minor,
                trip_currency=booking.trip_currency,
                fx_snapshot_id=booking.fx_snapshot_id,
                linked_estimate_key=booking.linked_estimate_key,
                free_cancellation_deadline_utc=booking.free_cancellation_deadline_utc,
                place_id=booking.place_id,
                notes=booking.notes,
                version=booking.version,
                deleted_at=booking.deleted_at,
                updated_at=booking.updated_at,
            )
            .returning(BookingModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_booking_entity(row)

    # --- Normalized ScheduleItem CRUD ---

    async def get_schedule_item_by_id(self, *, item_id: UUID) -> StoredScheduleItem | None:
        row = (
            await self._session.scalars(
                select(ScheduleItemModel).where(ScheduleItemModel.id == item_id)
            )
        ).one_or_none()
        if row is None:
            return None
        bk_key = (
            (await self._booking_key_map_for_ids({row.booking_id})).get(row.booking_id)
            if row.booking_id is not None
            else None
        )
        return _to_schedule_item_entity(row, booking_key=bk_key)

    async def get_schedule_item_for_update(self, *, item_id: UUID) -> StoredScheduleItem | None:
        row = (
            await self._session.scalars(
                select(ScheduleItemModel).where(ScheduleItemModel.id == item_id).with_for_update()
            )
        ).one_or_none()
        if row is None:
            return None
        bk_key = (
            (await self._booking_key_map_for_ids({row.booking_id})).get(row.booking_id)
            if row.booking_id is not None
            else None
        )
        return _to_schedule_item_entity(row, booking_key=bk_key)

    async def get_active_schedule_item_by_key(
        self, *, plan_id: UUID, item_key: str
    ) -> StoredScheduleItem | None:
        row = (
            await self._session.scalars(
                select(ScheduleItemModel).where(
                    ScheduleItemModel.plan_id == plan_id,
                    ScheduleItemModel.item_key == item_key,
                    ScheduleItemModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if row is None:
            return None
        bk_key = (
            (await self._booking_key_map_for_ids({row.booking_id})).get(row.booking_id)
            if row.booking_id is not None
            else None
        )
        return _to_schedule_item_entity(row, booking_key=bk_key)

    async def list_schedule_items_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredScheduleItem]:
        stmt = select(ScheduleItemModel).where(ScheduleItemModel.plan_id == plan_id)
        if not include_deleted:
            stmt = stmt.where(ScheduleItemModel.deleted_at.is_(None))
        stmt = stmt.order_by(ScheduleItemModel.sort_order.asc(), ScheduleItemModel.item_key.asc())
        rows = (await self._session.scalars(stmt)).all()
        bk_ids = {r.booking_id for r in rows if r.booking_id is not None}
        bk_map = await self._booking_key_map_for_ids(bk_ids)
        return [
            _to_schedule_item_entity(
                r, booking_key=bk_map.get(r.booking_id) if r.booking_id is not None else None
            )
            for r in rows
        ]

    async def list_visible_schedule_items(self) -> list[StoredScheduleItem]:
        rows = (
            await self._session.scalars(
                select(ScheduleItemModel).order_by(ScheduleItemModel.id.asc())
            )
        ).all()
        bk_ids = {r.booking_id for r in rows if r.booking_id is not None}
        bk_map = await self._booking_key_map_for_ids(bk_ids)
        return [
            _to_schedule_item_entity(
                r, booking_key=bk_map.get(r.booking_id) if r.booking_id is not None else None
            )
            for r in rows
        ]

    async def count_active_schedule_items_for_plan(self, *, plan_id: UUID) -> int:
        cnt = await self._session.scalar(
            select(func.count(ScheduleItemModel.id)).where(
                ScheduleItemModel.plan_id == plan_id,
                ScheduleItemModel.deleted_at.is_(None),
            )
        )
        return int(cnt or 0)

    async def create_schedule_item(self, item: StoredScheduleItem) -> StoredScheduleItem:
        stmt = (
            pg_insert(ScheduleItemModel)
            .values(
                id=item.id,
                plan_id=item.plan_id,
                trip_id=item.trip_id,
                scope_id=item.scope_id,
                owner_account_id=item.owner_account_id,
                item_key=item.item_key,
                sort_order=item.sort_order,
                leg_key=item.leg_key,
                day_trip_key=item.day_trip_key,
                title=item.title,
                kind=item.kind,
                fixity=item.fixity,
                plan_status=item.plan_status,
                execution_status=item.execution_status,
                day_index=item.day_index,
                start_minute=item.start_minute,
                end_minute=item.end_minute,
                time_basis=item.time_basis,
                start_utc=item.start_utc,
                end_utc=item.end_utc,
                local_date=item.local_date,
                local_time=item.local_time,
                iana_timezone=item.iana_timezone,
                offset_seconds=item.offset_seconds,
                fold=item.fold,
                ambiguous_policy=item.ambiguous_policy,
                nonexistent_policy=item.nonexistent_policy,
                tzdb_version=item.tzdb_version,
                duration_minutes=item.duration_minutes,
                booking_id=item.booking_id,
                place_id=item.place_id,
                legacy_place_key=item.legacy_place_key,
                child_place_ids_json=list(item.child_place_ids),
                participants_json=list(item.participants),
                meals_included_json=list(item.meals_included),
                is_meal=item.is_meal,
                is_must_go=item.is_must_go,
                indoor_suitable=item.indoor_suitable,
                dismissed_warnings_json=list(item.dismissed_warnings),
                segment_transport_json=(
                    dict(item.segment_transport) if item.segment_transport is not None else None
                ),
                notes=item.notes,
                version=item.version,
                deleted_at=item.deleted_at,
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
            .returning(ScheduleItemModel)
        )
        try:
            row = (await self._session.scalars(stmt)).one()
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateScheduleItemIdentifierError(
                "Schedule item identifier conflict."
            ) from exc
        return _to_schedule_item_entity(row, booking_key=item.booking_key)

    async def update_schedule_item(self, item: StoredScheduleItem) -> StoredScheduleItem:
        stmt = (
            update(ScheduleItemModel)
            .where(ScheduleItemModel.id == item.id)
            .values(
                sort_order=item.sort_order,
                leg_key=item.leg_key,
                day_trip_key=item.day_trip_key,
                title=item.title,
                kind=item.kind,
                fixity=item.fixity,
                plan_status=item.plan_status,
                execution_status=item.execution_status,
                day_index=item.day_index,
                start_minute=item.start_minute,
                end_minute=item.end_minute,
                time_basis=item.time_basis,
                start_utc=item.start_utc,
                end_utc=item.end_utc,
                local_date=item.local_date,
                local_time=item.local_time,
                iana_timezone=item.iana_timezone,
                offset_seconds=item.offset_seconds,
                fold=item.fold,
                ambiguous_policy=item.ambiguous_policy,
                nonexistent_policy=item.nonexistent_policy,
                tzdb_version=item.tzdb_version,
                duration_minutes=item.duration_minutes,
                booking_id=item.booking_id,
                place_id=item.place_id,
                legacy_place_key=item.legacy_place_key,
                child_place_ids_json=list(item.child_place_ids),
                participants_json=list(item.participants),
                meals_included_json=list(item.meals_included),
                is_meal=item.is_meal,
                is_must_go=item.is_must_go,
                indoor_suitable=item.indoor_suitable,
                dismissed_warnings_json=list(item.dismissed_warnings),
                segment_transport_json=(
                    dict(item.segment_transport) if item.segment_transport is not None else None
                ),
                notes=item.notes,
                version=item.version,
                deleted_at=item.deleted_at,
                updated_at=item.updated_at,
            )
            .returning(ScheduleItemModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_schedule_item_entity(row, booking_key=item.booking_key)

    # --- Normalized TripLodging CRUD ---

    async def get_lodging_by_id(self, *, lodging_id: UUID) -> StoredTripLodging | None:
        row = (
            await self._session.scalars(
                select(TripLodgingModel).where(TripLodgingModel.id == lodging_id)
            )
        ).one_or_none()
        return _to_lodging_entity(row) if row is not None else None

    async def get_lodging_for_update(self, *, lodging_id: UUID) -> StoredTripLodging | None:
        row = (
            await self._session.scalars(
                select(TripLodgingModel).where(TripLodgingModel.id == lodging_id).with_for_update()
            )
        ).one_or_none()
        return _to_lodging_entity(row) if row is not None else None

    async def list_lodgings_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredTripLodging]:
        stmt = select(TripLodgingModel).where(TripLodgingModel.plan_id == plan_id)
        if not include_deleted:
            stmt = stmt.where(TripLodgingModel.deleted_at.is_(None))
        stmt = stmt.order_by(TripLodgingModel.check_in_local_date.asc(), TripLodgingModel.id.asc())
        rows = (await self._session.scalars(stmt)).all()
        return [_to_lodging_entity(r) for r in rows]

    async def list_visible_lodgings(self) -> list[StoredTripLodging]:
        rows = (
            await self._session.scalars(
                select(TripLodgingModel).order_by(TripLodgingModel.id.asc())
            )
        ).all()
        return [_to_lodging_entity(r) for r in rows]

    async def create_lodging(self, lodging: StoredTripLodging) -> StoredTripLodging:
        stmt = (
            pg_insert(TripLodgingModel)
            .values(
                id=lodging.id,
                plan_id=lodging.plan_id,
                trip_id=lodging.trip_id,
                scope_id=lodging.scope_id,
                owner_account_id=lodging.owner_account_id,
                leg_key=lodging.leg_key,
                name=lodging.name,
                address=lodging.address,
                latitude=lodging.latitude,
                longitude=lodging.longitude,
                check_in_local_date=lodging.check_in_local_date,
                check_in_local_time=lodging.check_in_local_time,
                check_out_local_date=lodging.check_out_local_date,
                check_out_local_time=lodging.check_out_local_time,
                iana_timezone=lodging.iana_timezone,
                occupants=lodging.occupants,
                estimated_minor=lodging.estimated_minor,
                booking_id=lodging.booking_id,
                notes=lodging.notes,
                version=lodging.version,
                deleted_at=lodging.deleted_at,
                created_at=lodging.created_at,
                updated_at=lodging.updated_at,
            )
            .returning(TripLodgingModel)
        )
        try:
            row = (await self._session.scalars(stmt)).one()
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateLodgingIdentifierError("Lodging identifier conflict.") from exc
        return _to_lodging_entity(row)

    async def update_lodging(self, lodging: StoredTripLodging) -> StoredTripLodging:
        stmt = (
            update(TripLodgingModel)
            .where(TripLodgingModel.id == lodging.id)
            .values(
                leg_key=lodging.leg_key,
                name=lodging.name,
                address=lodging.address,
                latitude=lodging.latitude,
                longitude=lodging.longitude,
                check_in_local_date=lodging.check_in_local_date,
                check_in_local_time=lodging.check_in_local_time,
                check_out_local_date=lodging.check_out_local_date,
                check_out_local_time=lodging.check_out_local_time,
                iana_timezone=lodging.iana_timezone,
                occupants=lodging.occupants,
                estimated_minor=lodging.estimated_minor,
                booking_id=lodging.booking_id,
                notes=lodging.notes,
                version=lodging.version,
                deleted_at=lodging.deleted_at,
                updated_at=lodging.updated_at,
            )
            .returning(TripLodgingModel)
        )
        row = (await self._session.scalars(stmt)).one()
        await self._session.flush()
        return _to_lodging_entity(row)

    async def refresh_plan_projections_and_bump_revision(
        self,
        *,
        plan_id: UUID,
        new_plan_revision: int,
        new_plan_revision_id: str,
        updated_at: datetime,
        updated_needs_review: Sequence[StoredNeedsReviewEntry] | None = None,
        updated_leg_transport_settings: Mapping[str, dict[str, Any] | None] | None = None,
        updated_materialized_events: Sequence[StoredMaterializedEvent] | None = None,
    ) -> StoredTripPlan:
        plan_row = (
            await self._session.scalars(select(TripPlanModel).where(TripPlanModel.id == plan_id))
        ).one()
        if updated_needs_review is not None:
            for nr in updated_needs_review:
                nr_stmt = (
                    pg_insert(NeedsReviewEntryModel)
                    .values(
                        id=nr.id,
                        plan_id=plan_id,
                        trip_id=plan_row.trip_id,
                        scope_id=plan_row.scope_id,
                        owner_account_id=plan_row.owner_account_id,
                        entry_key=nr.entry_key,
                        source_kind=nr.source_kind,
                        source_id=nr.source_id,
                        reason=nr.reason,
                        original_target_id=nr.original_target_id,
                        resolution_status=nr.resolution_status,
                        resolved_at=nr.resolved_at,
                        created_at=updated_at,
                        updated_at=updated_at,
                    )
                    .on_conflict_do_update(
                        constraint="uq_needs_review_entries_plan_key",
                        set_={
                            "reason": nr.reason,
                            "original_target_id": nr.original_target_id,
                            "resolution_status": nr.resolution_status,
                            "resolved_at": nr.resolved_at,
                            "updated_at": updated_at,
                        },
                    )
                )
                await self._session.execute(nr_stmt)
        if updated_leg_transport_settings:
            for leg_key, settings_val in updated_leg_transport_settings.items():
                await self._session.execute(
                    update(TripLegModel)
                    .where(
                        TripLegModel.plan_id == plan_id,
                        TripLegModel.leg_key == leg_key,
                        TripLegModel.deleted_at.is_(None),
                    )
                    .values(
                        transport_settings_json=(
                            dict(settings_val) if settings_val is not None else None
                        ),
                        updated_at=updated_at,
                    )
                )
        plan_values: dict[str, Any] = {
            "plan_revision": new_plan_revision,
            "plan_revision_id": new_plan_revision_id,
            "updated_at": updated_at,
        }
        if updated_materialized_events is not None:
            plan_values["materialized_events_json"] = materialized_events_to_json(
                tuple(updated_materialized_events)
            )
        await self._session.execute(
            update(TripPlanModel).where(TripPlanModel.id == plan_id).values(**plan_values)
        )
        await self._session.flush()
        await self._sync_derived_plan_json_projections(plan_id=plan_id)
        hydrated = await self.get_plan_by_id(plan_id=plan_id)
        if hydrated is None:
            raise RuntimeError("Failed to reload refreshed trip_plans row.")
        return hydrated


class SqlAlchemyItineraryReadUnitOfWork:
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

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemyItineraryReadUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemyItineraryReadUnitOfWork is not active.")
        return self._sessions

    @property
    def trips(self) -> SqlAlchemyTripReadRepository:
        if self._trips is None:
            raise RuntimeError("SqlAlchemyItineraryReadUnitOfWork is not active.")
        return self._trips

    @property
    def itinerary(self) -> SqlAlchemyItineraryRepository:
        if self._itinerary is None:
            raise RuntimeError("SqlAlchemyItineraryReadUnitOfWork is not active.")
        return self._itinerary

    @property
    def places(self) -> SqlAlchemyPlacesRepository:
        if self._places is None:
            raise RuntimeError("SqlAlchemyItineraryReadUnitOfWork is not active.")
        return self._places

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
        raise RuntimeError("ItineraryReadUnitOfWork is strictly read-only.")

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        from travel_partner.modules.places.infrastructure.repositories import (
            SqlAlchemyPlacesRepository,
        )

        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
        self._trips = SqlAlchemyTripReadRepository(self._uow.session)
        self._itinerary = SqlAlchemyItineraryRepository(self._uow.session)
        self._places = SqlAlchemyPlacesRepository(self._uow.session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._uow.__aexit__(exc_type, exc, tb)
        self._accounts = None
        self._sessions = None
        self._trips = None
        self._itinerary = None
        self._places = None


class SqlAlchemyItineraryReadUnitOfWorkFactory:
    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def open_for_principal(self, principal: Principal) -> SqlAlchemyItineraryReadUnitOfWork:
        return SqlAlchemyItineraryReadUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
        )
