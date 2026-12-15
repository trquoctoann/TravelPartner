from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, time
from typing import Any
from uuid import UUID, uuid4

from travel_partner.modules.execution.application.ports import DuplicateChecklistIdentifierError
from travel_partner.modules.execution.domain.entities import StoredChecklistItem
from travel_partner.modules.exploration.application.ports import DuplicateRouteIdentifierError
from travel_partner.modules.exploration.domain.records import (
    StoredCandidateDayTrip,
    StoredCandidateRoute,
    StoredCandidateStop,
    StoredCandidateTransit,
    StoredRouteCostLine,
)
from travel_partner.modules.finance.domain.records import (
    StoredBudgetBookingCommitment,
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.application.ports import (
    DuplicateBookingIdentifierError,
    DuplicateLodgingIdentifierError,
    DuplicateScheduleItemIdentifierError,
)
from travel_partner.modules.itinerary.domain.records import (
    PlanSnapshotDiff,
    StoredBooking,
    StoredMaterializedEvent,
    StoredNeedsReviewEntry,
    StoredScheduleItem,
    StoredTripLodging,
    StoredTripPlan,
    deterministic_booking_uuid,
    deterministic_schedule_item_uuid,
)
from travel_partner.modules.places.application.ports import (
    DuplicatePlaceIdentifierError,
    DuplicateWishlistIdentifierError,
)
from travel_partner.modules.places.domain.deduplication import haversine_distance_meters
from travel_partner.modules.places.domain.entities import (
    StoredPlace,
    StoredTripWishlistItem,
)
from travel_partner.modules.trips.domain.entities import MembershipStatus, TripMembership


class InMemoryR11State:
    """In-memory backing tables for R1.1 Exploration, Itinerary, Finance, and Places API tests."""

    def __init__(self) -> None:
        self.routes: dict[UUID, StoredCandidateRoute] = {}
        self.plans: dict[UUID, StoredTripPlan] = {}
        self.fx_snapshots: dict[UUID, StoredFxRateSnapshot] = {}
        self.budgets: dict[UUID, StoredTripBudgetState] = {}
        self.forecast_history: dict[UUID, list[StoredForecastRevisionSnapshot]] = {}
        self.estimates: dict[UUID, list[StoredBudgetEstimateItem]] = {}
        self.booking_commitments: dict[UUID, list[StoredBudgetBookingCommitment]] = {}
        self.bookings: dict[UUID, StoredBooking] = {}
        self.schedule_items: dict[UUID, StoredScheduleItem] = {}
        self.trip_lodgings: dict[UUID, StoredTripLodging] = {}
        self.checklist_items: dict[UUID, StoredChecklistItem] = {}
        self.places: dict[UUID, StoredPlace] = {}
        self.wishlist_items: dict[UUID, StoredTripWishlistItem] = {}
        self.map_cache: dict[str, tuple[dict[str, Any], datetime]] = {}
        self.outbox_messages: list[dict[str, Any]] = []


class InMemoryExplorationRepo:
    """RLS-aware in-memory ExplorationRepository matching SqlAlchemyExplorationRepository."""

    def __init__(
        self,
        *,
        routes: dict[UUID, StoredCandidateRoute],
        memberships: dict[tuple[str, UUID], TripMembership],
        account_id_getter: Callable[[], UUID | None],
    ) -> None:
        self._routes = routes
        self._memberships = memberships
        self._account_id_getter = account_id_getter

    def _is_visible(self, route: StoredCandidateRoute) -> bool:
        acct = self._account_id_getter()
        if acct is None or route.owner_account_id != acct:
            return False
        mem = self._memberships.get((route.scope_id, acct))
        return mem is not None and mem.status == MembershipStatus.ACTIVE

    async def get_route_by_id(self, *, route_id: UUID) -> StoredCandidateRoute | None:
        route = self._routes.get(route_id)
        if route is None or not self._is_visible(route):
            return None
        return route

    async def list_routes_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredCandidateRoute]:
        rows = [
            r
            for r in self._routes.values()
            if r.trip_id == trip_id
            and self._is_visible(r)
            and (include_deleted or r.deleted_at is None)
        ]
        rows.sort(key=lambda r: (r.created_at, str(r.id)))
        return rows

    async def list_visible_routes(self) -> list[StoredCandidateRoute]:
        rows = [r for r in self._routes.values() if self._is_visible(r)]
        rows.sort(key=lambda r: str(r.id))
        return rows

    async def get_active_anchor_route(self, *, trip_id: UUID) -> StoredCandidateRoute | None:
        for r in self._routes.values():
            if (
                r.trip_id == trip_id
                and r.deleted_at is None
                and r.is_anchor
                and self._is_visible(r)
            ):
                return r
        return None

    async def create_route(self, route: StoredCandidateRoute) -> StoredCandidateRoute:
        if route.id in self._routes:
            raise DuplicateRouteIdentifierError(str(route.id))
        self._routes[route.id] = route
        return route

    async def update_route_header(self, route: StoredCandidateRoute) -> StoredCandidateRoute:
        existing = self._routes.get(route.id)
        if existing is None:
            self._routes[route.id] = route
            return route
        # Match SqlAlchemyExplorationRepository.update_route_header: update header columns
        # only while preserving already-mutated normalized child collections.
        updated = replace(
            existing,
            title=route.title,
            notes=route.notes,
            is_anchor=route.is_anchor,
            total_days=route.total_days,
            expected_travelers=route.expected_travelers,
            start_boundary=route.start_boundary,
            end_boundary=route.end_boundary,
            day_budget_contexts=route.day_budget_contexts,
            displaced_transits=route.displaced_transits,
            source_plan_revision_id=route.source_plan_revision_id,
            version=route.version,
            deleted_at=route.deleted_at,
            updated_at=route.updated_at,
        )
        self._routes[route.id] = updated
        return updated

    async def replace_route_snapshot(
        self,
        route: StoredCandidateRoute,
        *,
        retired_at: datetime,
    ) -> StoredCandidateRoute:
        _ = retired_at
        self._routes[route.id] = route
        return route

    async def update_stop_details(
        self,
        *,
        route_id: UUID,
        stop_key: str,
        nights: int,
        estimated_minor: int | None,
        overlap_lodging_minor: int,
        spend_tier: str | None,
        notes: str,
        updated_at: datetime,
    ) -> StoredCandidateStop | None:
        route = self._routes.get(route_id)
        if route is None or not self._is_visible(route):
            return None
        _ = updated_at
        updated_stop: StoredCandidateStop | None = None
        new_stops: list[StoredCandidateStop] = []
        for stop in route.main_stops:
            if stop.stop_key == stop_key:
                updated_stop = replace(
                    stop,
                    nights=nights,
                    estimated_minor=estimated_minor,
                    overlap_lodging_minor=overlap_lodging_minor,
                    spend_tier=spend_tier,
                    notes=notes,
                )
                new_stops.append(updated_stop)
            else:
                new_stops.append(stop)
        if updated_stop is None:
            return None
        self._routes[route_id] = replace(route, main_stops=tuple(new_stops))
        return updated_stop

    async def update_transit(
        self,
        *,
        route_id: UUID,
        transit: StoredCandidateTransit,
        updated_at: datetime,
    ) -> StoredCandidateTransit | None:
        route = self._routes.get(route_id)
        if route is None or not self._is_visible(route):
            return None
        _ = updated_at
        found: StoredCandidateTransit | None = None
        new_transits: list[StoredCandidateTransit] = []
        for tr in route.transits:
            if tr.transit_key == transit.transit_key:
                found = transit
                new_transits.append(found)
            else:
                new_transits.append(tr)
        if found is None:
            return None
        self._routes[route_id] = replace(route, transits=tuple(new_transits))
        return found

    async def upsert_day_trip(
        self,
        *,
        route_id: UUID,
        trip_id: UUID,
        scope_id: str,
        owner_account_id: UUID,
        day_trip: StoredCandidateDayTrip,
        now: datetime,
    ) -> StoredCandidateDayTrip:
        _ = (trip_id, scope_id, owner_account_id, now)
        route = self._routes[route_id]
        saved = day_trip
        others = [d for d in route.day_trips if d.day_trip_key != day_trip.day_trip_key]
        others.append(saved)
        others.sort(key=lambda d: d.day_trip_key)
        self._routes[route_id] = replace(route, day_trips=tuple(others))
        return saved

    async def upsert_cost_line(
        self,
        *,
        route_id: UUID,
        trip_id: UUID,
        scope_id: str,
        owner_account_id: UUID,
        line: StoredRouteCostLine,
        now: datetime,
    ) -> StoredRouteCostLine:
        _ = (trip_id, scope_id, owner_account_id, now)
        route = self._routes[route_id]
        saved = line
        others = [c for c in route.cost_lines if c.line_key != line.line_key]
        others.append(saved)
        others.sort(key=lambda c: c.line_key)
        self._routes[route_id] = replace(route, cost_lines=tuple(others))
        return saved

    async def soft_delete_cost_line(
        self,
        *,
        route_id: UUID,
        line_key: str,
        deleted_at: datetime,
    ) -> bool:
        _ = deleted_at
        route = self._routes.get(route_id)
        if route is None or not self._is_visible(route):
            return False
        kept = [c for c in route.cost_lines if c.line_key != line_key]
        if len(kept) == len(route.cost_lines):
            return False
        self._routes[route_id] = replace(route, cost_lines=tuple(kept))
        return True


class InMemoryItineraryRepo:
    """RLS-aware in-memory ItineraryRepository matching SqlAlchemyItineraryRepository."""

    def __init__(
        self,
        *,
        plans: dict[UUID, StoredTripPlan],
        memberships: dict[tuple[str, UUID], TripMembership],
        account_id_getter: Callable[[], UUID | None],
        bookings: dict[UUID, StoredBooking] | None = None,
        schedule_items: dict[UUID, StoredScheduleItem] | None = None,
        trip_lodgings: dict[UUID, StoredTripLodging] | None = None,
        places: dict[UUID, StoredPlace] | None = None,
    ) -> None:
        self._plans = plans
        self._memberships = memberships
        self._account_id_getter = account_id_getter
        self._bookings: dict[UUID, StoredBooking] = bookings if bookings is not None else {}
        self._items: dict[UUID, StoredScheduleItem] = (
            schedule_items if schedule_items is not None else {}
        )
        self._lodgings: dict[UUID, StoredTripLodging] = (
            trip_lodgings if trip_lodgings is not None else {}
        )
        self._places: dict[UUID, StoredPlace] = places if places is not None else {}

    def _is_visible_scope(self, owner_account_id: UUID, scope_id: str) -> bool:
        acct = self._account_id_getter()
        if acct is None or owner_account_id != acct:
            return False
        mem = self._memberships.get((scope_id, acct))
        return mem is not None and mem.status == MembershipStatus.ACTIVE

    def _is_visible(self, plan: StoredTripPlan) -> bool:
        return self._is_visible_scope(plan.owner_account_id, plan.scope_id)

    def _hydrate_plan(self, plan: StoredTripPlan) -> StoredTripPlan:
        plan_bks = sorted(
            (b for b in self._bookings.values() if b.plan_id == plan.id and b.deleted_at is None),
            key=lambda b: (b.sort_order, b.booking_key),
        )
        plan_items = sorted(
            (it for it in self._items.values() if it.plan_id == plan.id and it.deleted_at is None),
            key=lambda it: (it.sort_order, it.item_key),
        )
        bk_key_by_id = {
            b.id: b.booking_key for b in self._bookings.values() if b.plan_id == plan.id
        }
        if not plan_bks and not plan_items and (plan.bookings or plan.schedule_items):
            # Preserve direct in-memory test injections that set plan fields directly.
            return plan
        return replace(
            plan,
            bookings=tuple(
                b.to_booking_record() for b in plan_bks if b.status in ("ACTIVE", "NEEDS_REVIEW")
            ),
            schedule_items=tuple(
                it.to_schedule_item_record(
                    bk_key_by_id.get(it.booking_id) if it.booking_id is not None else None
                )
                for it in plan_items
            ),
        )

    async def get_plan_by_id(self, *, plan_id: UUID) -> StoredTripPlan | None:
        plan = self._plans.get(plan_id)
        if plan is None or not self._is_visible(plan):
            return None
        return self._hydrate_plan(plan)

    async def get_plan_by_id_for_update(self, *, plan_id: UUID) -> StoredTripPlan | None:
        return await self.get_plan_by_id(plan_id=plan_id)

    async def get_plan_by_trip_id(self, *, trip_id: UUID) -> StoredTripPlan | None:
        for plan in self._plans.values():
            if plan.trip_id == trip_id and self._is_visible(plan):
                return self._hydrate_plan(plan)
        return None

    async def get_plan_by_trip_id_for_update(self, *, trip_id: UUID) -> StoredTripPlan | None:
        return await self.get_plan_by_trip_id(trip_id=trip_id)

    async def list_visible_plans(self) -> list[StoredTripPlan]:
        rows = [self._hydrate_plan(p) for p in self._plans.values() if self._is_visible(p)]
        rows.sort(key=lambda p: str(p.id))
        return rows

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
        prior_plan = self._plans.get(plan.id)
        if prior_plan is not None:
            prior_leg_ts = {
                leg.leg_key: leg.transport_settings_json
                for leg in prior_plan.legs
                if leg.transport_settings_json is not None
            }
            if prior_leg_ts:
                plan = replace(
                    plan,
                    legs=tuple(
                        replace(leg, transport_settings_json=prior_leg_ts[leg.leg_key])
                        if leg.transport_settings_json is None and leg.leg_key in prior_leg_ts
                        else leg
                        for leg in plan.legs
                    ),
                )

        active_bks = {
            b.booking_key: b
            for b in self._bookings.values()
            if b.plan_id == plan.id and b.deleted_at is None
        }
        changed_bookings: list[StoredBooking] = []
        incoming_bk_keys = {b.booking_id for b in plan.bookings}
        for idx, bk in enumerate(plan.bookings):
            existing = active_bks.get(bk.booking_id)
            if existing is not None:
                mutated = (
                    existing.title != bk.title
                    or existing.is_hard_booking != bk.is_hard_booking
                    or existing.target_kind != bk.target_kind
                    or existing.target_id != bk.target_id
                    or existing.scheduled_day != bk.scheduled_day
                    or existing.status != bk.status
                )
                if mutated:
                    updated = replace(
                        existing,
                        title=bk.title,
                        is_hard_booking=bk.is_hard_booking,
                        target_kind=bk.target_kind,
                        target_id=bk.target_id,
                        scheduled_day=bk.scheduled_day,
                        status=bk.status,
                        sort_order=idx,
                        version=existing.version + 1,
                        updated_at=plan.updated_at,
                    )
                    self._bookings[updated.id] = updated
                    changed_bookings.append(updated)
                elif existing.sort_order != idx:
                    self._bookings[existing.id] = replace(existing, sort_order=idx)
            else:
                bk_id = deterministic_booking_uuid(plan.id, bk.booking_id)
                if bk_id in self._bookings:
                    bk_id = uuid4()
                created = StoredBooking(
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
                    time_basis="RELATIVE_DAY",
                    start_utc=None,
                    end_utc=None,
                    local_date=None,
                    local_time=None,
                    iana_timezone=None,
                    offset_seconds=None,
                    fold=None,
                    ambiguous_policy=None,
                    nonexistent_policy=None,
                    tzdb_version=None,
                    duration_minutes=None,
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
                self._bookings[created.id] = created
                changed_bookings.append(created)
        for key, existing in sorted(active_bks.items()):
            if existing.status == "CANCELLED":
                continue
            if key not in incoming_bk_keys:
                tomb = replace(
                    existing,
                    deleted_at=retired_at,
                    version=existing.version + 1,
                    updated_at=retired_at,
                )
                self._bookings[tomb.id] = tomb
                changed_bookings.append(tomb)

        bk_id_by_key = {
            b.booking_key: b.id
            for b in self._bookings.values()
            if b.plan_id == plan.id and b.deleted_at is None
        }
        active_items = {
            it.item_key: it
            for it in self._items.values()
            if it.plan_id == plan.id and it.deleted_at is None
        }
        changed_items: list[StoredScheduleItem] = []
        incoming_item_keys = {it.item_id for it in plan.schedule_items}
        for idx, it in enumerate(plan.schedule_items):
            resolved_bk_id = bk_id_by_key.get(it.booking_id) if it.booking_id is not None else None
            place_uuid: UUID | None = None
            legacy_place_key: str | None = None
            if it.place_id is not None:
                try:
                    parsed_p = UUID(it.place_id)
                except ValueError:
                    parsed_p = None
                if (
                    parsed_p is not None
                    and parsed_p in self._places
                    and self._places[parsed_p].owner_account_id == plan.owner_account_id
                ):
                    place_uuid = parsed_p
                else:
                    legacy_place_key = it.place_id
            existing_it = active_items.get(it.item_id)
            if existing_it is not None:
                mutated = (
                    existing_it.leg_key != it.leg_id
                    or existing_it.day_trip_key != it.day_trip_id
                    or existing_it.title != it.title
                    or existing_it.day_index != it.day_index
                    or existing_it.start_minute != it.start_minute
                    or existing_it.end_minute != it.end_minute
                    or existing_it.fixity != it.fixity
                    or existing_it.booking_id != resolved_bk_id
                    or existing_it.place_id != place_uuid
                    or existing_it.legacy_place_key != legacy_place_key
                    or existing_it.participants != it.participants
                    or existing_it.plan_status != it.status
                )
                if mutated:
                    updated_it = replace(
                        existing_it,
                        leg_key=it.leg_id,
                        day_trip_key=it.day_trip_id,
                        title=it.title,
                        day_index=it.day_index,
                        start_minute=it.start_minute,
                        end_minute=it.end_minute,
                        duration_minutes=max(1, it.end_minute - it.start_minute),
                        fixity=it.fixity,
                        booking_id=resolved_bk_id,
                        booking_key=it.booking_id,
                        place_id=place_uuid,
                        legacy_place_key=legacy_place_key,
                        participants=it.participants,
                        plan_status=it.status,
                        sort_order=idx,
                        version=existing_it.version + 1,
                        updated_at=plan.updated_at,
                    )
                    self._items[updated_it.id] = updated_it
                    changed_items.append(updated_it)
                elif existing_it.sort_order != idx:
                    self._items[existing_it.id] = replace(existing_it, sort_order=idx)
            else:
                it_id = deterministic_schedule_item_uuid(plan.id, it.item_id)
                if it_id in self._items:
                    it_id = uuid4()
                created_it = StoredScheduleItem(
                    id=it_id,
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
                    time_basis="RELATIVE_DAY",
                    start_utc=None,
                    end_utc=None,
                    local_date=None,
                    local_time=time(it.start_minute // 60, it.start_minute % 60, 0),
                    iana_timezone=None,
                    offset_seconds=None,
                    fold=None,
                    ambiguous_policy=None,
                    nonexistent_policy=None,
                    tzdb_version=None,
                    duration_minutes=max(1, it.end_minute - it.start_minute),
                    booking_id=resolved_bk_id,
                    booking_key=it.booking_id,
                    place_id=place_uuid,
                    legacy_place_key=legacy_place_key,
                    child_place_ids=(),
                    participants=it.participants,
                    meals_included=(),
                    is_meal=False,
                    is_must_go=False,
                    indoor_suitable=None,
                    dismissed_warnings=(),
                    segment_transport=None,
                    notes="",
                    version=1,
                    deleted_at=None,
                    created_at=plan.updated_at,
                    updated_at=plan.updated_at,
                )
                self._items[created_it.id] = created_it
                changed_items.append(created_it)
        for key, existing_it in sorted(active_items.items()):
            if key not in incoming_item_keys:
                tomb_it = replace(
                    existing_it,
                    deleted_at=retired_at,
                    version=existing_it.version + 1,
                    updated_at=retired_at,
                )
                self._items[tomb_it.id] = tomb_it
                changed_items.append(tomb_it)

        hydrated = self._hydrate_plan(plan)
        self._plans[plan.id] = hydrated
        return PlanSnapshotDiff(
            plan=hydrated,
            changed_bookings=tuple(changed_bookings),
            changed_schedule_items=tuple(changed_items),
        )

    async def get_booking_by_id(self, *, booking_id: UUID) -> StoredBooking | None:
        bk = self._bookings.get(booking_id)
        if bk is None or not self._is_visible_scope(bk.owner_account_id, bk.scope_id):
            return None
        return bk

    async def get_booking_for_update(self, *, booking_id: UUID) -> StoredBooking | None:
        return await self.get_booking_by_id(booking_id=booking_id)

    async def get_active_booking_by_key(
        self, *, plan_id: UUID, booking_key: str
    ) -> StoredBooking | None:
        for bk in self._bookings.values():
            if (
                bk.plan_id == plan_id
                and bk.booking_key == booking_key
                and bk.deleted_at is None
                and self._is_visible_scope(bk.owner_account_id, bk.scope_id)
            ):
                return bk
        return None

    async def list_bookings_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredBooking]:
        rows = [
            b
            for b in self._bookings.values()
            if b.plan_id == plan_id
            and self._is_visible_scope(b.owner_account_id, b.scope_id)
            and (include_deleted or b.deleted_at is None)
        ]
        rows.sort(key=lambda b: (b.sort_order, b.booking_key))
        return rows

    async def list_visible_bookings(self) -> list[StoredBooking]:
        rows = [
            b
            for b in self._bookings.values()
            if self._is_visible_scope(b.owner_account_id, b.scope_id)
        ]
        rows.sort(key=lambda b: str(b.id))
        return rows

    async def create_booking(self, booking: StoredBooking) -> StoredBooking:
        if booking.id in self._bookings:
            raise DuplicateBookingIdentifierError(str(booking.id))
        for existing in self._bookings.values():
            if (
                existing.plan_id == booking.plan_id
                and existing.booking_key == booking.booking_key
                and existing.deleted_at is None
            ):
                raise DuplicateBookingIdentifierError(booking.booking_key)
        self._bookings[booking.id] = booking
        return booking

    async def update_booking(self, booking: StoredBooking) -> StoredBooking:
        self._bookings[booking.id] = booking
        return booking

    async def get_schedule_item_by_id(self, *, item_id: UUID) -> StoredScheduleItem | None:
        it = self._items.get(item_id)
        if it is None or not self._is_visible_scope(it.owner_account_id, it.scope_id):
            return None
        return it

    async def get_schedule_item_for_update(self, *, item_id: UUID) -> StoredScheduleItem | None:
        return await self.get_schedule_item_by_id(item_id=item_id)

    async def get_active_schedule_item_by_key(
        self, *, plan_id: UUID, item_key: str
    ) -> StoredScheduleItem | None:
        for it in self._items.values():
            if (
                it.plan_id == plan_id
                and it.item_key == item_key
                and it.deleted_at is None
                and self._is_visible_scope(it.owner_account_id, it.scope_id)
            ):
                return it
        return None

    async def list_schedule_items_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredScheduleItem]:
        rows = [
            it
            for it in self._items.values()
            if it.plan_id == plan_id
            and self._is_visible_scope(it.owner_account_id, it.scope_id)
            and (include_deleted or it.deleted_at is None)
        ]
        rows.sort(key=lambda it: (it.sort_order, it.item_key))
        return rows

    async def list_visible_schedule_items(self) -> list[StoredScheduleItem]:
        rows = [
            it
            for it in self._items.values()
            if self._is_visible_scope(it.owner_account_id, it.scope_id)
        ]
        rows.sort(key=lambda it: str(it.id))
        return rows

    async def count_active_schedule_items_for_plan(self, *, plan_id: UUID) -> int:
        return sum(
            1
            for it in self._items.values()
            if it.plan_id == plan_id
            and it.deleted_at is None
            and self._is_visible_scope(it.owner_account_id, it.scope_id)
        )

    async def create_schedule_item(self, item: StoredScheduleItem) -> StoredScheduleItem:
        if item.id in self._items:
            raise DuplicateScheduleItemIdentifierError(str(item.id))
        for existing in self._items.values():
            if (
                existing.plan_id == item.plan_id
                and existing.item_key == item.item_key
                and existing.deleted_at is None
            ):
                raise DuplicateScheduleItemIdentifierError(item.item_key)
        self._items[item.id] = item
        return item

    async def update_schedule_item(self, item: StoredScheduleItem) -> StoredScheduleItem:
        self._items[item.id] = item
        return item

    async def get_lodging_by_id(self, *, lodging_id: UUID) -> StoredTripLodging | None:
        lg = self._lodgings.get(lodging_id)
        if lg is None or not self._is_visible_scope(lg.owner_account_id, lg.scope_id):
            return None
        return lg

    async def get_lodging_for_update(self, *, lodging_id: UUID) -> StoredTripLodging | None:
        return await self.get_lodging_by_id(lodging_id=lodging_id)

    async def list_lodgings_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredTripLodging]:
        rows = [
            lg
            for lg in self._lodgings.values()
            if lg.plan_id == plan_id
            and self._is_visible_scope(lg.owner_account_id, lg.scope_id)
            and (include_deleted or lg.deleted_at is None)
        ]
        rows.sort(key=lambda lg: (lg.check_in_local_date, str(lg.id)))
        return rows

    async def list_visible_lodgings(self) -> list[StoredTripLodging]:
        rows = [
            lg
            for lg in self._lodgings.values()
            if self._is_visible_scope(lg.owner_account_id, lg.scope_id)
        ]
        rows.sort(key=lambda lg: str(lg.id))
        return rows

    async def create_lodging(self, lodging: StoredTripLodging) -> StoredTripLodging:
        if lodging.id in self._lodgings:
            raise DuplicateLodgingIdentifierError(str(lodging.id))
        self._lodgings[lodging.id] = lodging
        return lodging

    async def update_lodging(self, lodging: StoredTripLodging) -> StoredTripLodging:
        self._lodgings[lodging.id] = lodging
        return lodging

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
        plan = self._plans[plan_id]
        next_nr = plan.needs_review
        if updated_needs_review is not None:
            nr_map = {nr.entry_key: nr for nr in plan.needs_review}
            for nr in updated_needs_review:
                nr_map[nr.entry_key] = nr
            next_nr = tuple(sorted(nr_map.values(), key=lambda x: x.entry_key))
        next_legs = plan.legs
        if updated_leg_transport_settings:
            updated_legs = []
            for leg in plan.legs:
                if leg.leg_key in updated_leg_transport_settings:
                    ts_val = updated_leg_transport_settings[leg.leg_key]
                    updated_legs.append(
                        replace(
                            leg,
                            transport_settings_json=(dict(ts_val) if ts_val is not None else None),
                        )
                    )
                else:
                    updated_legs.append(leg)
            next_legs = tuple(updated_legs)
        next_mat = (
            tuple(updated_materialized_events)
            if updated_materialized_events is not None
            else plan.materialized_events
        )
        bumped = replace(
            plan,
            plan_revision=new_plan_revision,
            plan_revision_id=new_plan_revision_id,
            needs_review=next_nr,
            legs=next_legs,
            materialized_events=next_mat,
            updated_at=updated_at,
        )
        hydrated = self._hydrate_plan(bumped)
        self._plans[plan_id] = hydrated
        return hydrated


class InMemoryExecutionRepo:
    """RLS-aware in-memory ExecutionRepository matching SqlAlchemyExecutionRepository."""

    def __init__(
        self,
        *,
        checklist_items: dict[UUID, StoredChecklistItem],
        memberships: dict[tuple[str, UUID], TripMembership],
        account_id_getter: Callable[[], UUID | None],
    ) -> None:
        self._items = checklist_items
        self._memberships = memberships
        self._account_id_getter = account_id_getter

    def _is_visible(self, item: StoredChecklistItem) -> bool:
        acct = self._account_id_getter()
        if acct is None or item.owner_account_id != acct:
            return False
        mem = self._memberships.get((item.scope_id, acct))
        return mem is not None and mem.status == MembershipStatus.ACTIVE

    async def get_checklist_item_by_id(self, *, item_id: UUID) -> StoredChecklistItem | None:
        item = self._items.get(item_id)
        if item is None or not self._is_visible(item):
            return None
        return item

    async def get_checklist_item_for_update(self, *, item_id: UUID) -> StoredChecklistItem | None:
        return await self.get_checklist_item_by_id(item_id=item_id)

    async def list_checklist_items_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredChecklistItem]:
        rows = [
            it
            for it in self._items.values()
            if it.trip_id == trip_id
            and self._is_visible(it)
            and (include_deleted or it.deleted_at is None)
        ]
        rows.sort(key=lambda it: str(it.id))
        return rows

    async def list_visible_checklist_items(self) -> list[StoredChecklistItem]:
        rows = [it for it in self._items.values() if self._is_visible(it)]
        rows.sort(key=lambda it: str(it.id))
        return rows

    async def create_checklist_item(self, item: StoredChecklistItem) -> StoredChecklistItem:
        if item.id in self._items:
            raise DuplicateChecklistIdentifierError(str(item.id))
        self._items[item.id] = item
        return item

    async def update_checklist_item(self, item: StoredChecklistItem) -> StoredChecklistItem:
        self._items[item.id] = item
        return item


class InMemoryFinanceRepo:
    """RLS-aware in-memory FinanceRepository matching SqlAlchemyFinanceRepository."""

    def __init__(
        self,
        *,
        fx_snapshots: dict[UUID, StoredFxRateSnapshot],
        budgets: dict[UUID, StoredTripBudgetState],
        forecast_history: dict[UUID, list[StoredForecastRevisionSnapshot]],
        estimates: dict[UUID, list[StoredBudgetEstimateItem]],
        memberships: dict[tuple[str, UUID], TripMembership],
        account_id_getter: Callable[[], UUID | None],
        booking_commitments: dict[UUID, list[StoredBudgetBookingCommitment]] | None = None,
    ) -> None:
        self._fx = fx_snapshots
        self._budgets = budgets
        self._history = forecast_history
        self._estimates = estimates
        self._commitments: dict[UUID, list[StoredBudgetBookingCommitment]] = (
            booking_commitments if booking_commitments is not None else {}
        )
        self._memberships = memberships
        self._account_id_getter = account_id_getter

    def _is_visible_scope(self, owner_account_id: UUID, scope_id: str) -> bool:
        acct = self._account_id_getter()
        if acct is None or owner_account_id != acct:
            return False
        mem = self._memberships.get((scope_id, acct))
        return mem is not None and mem.status == MembershipStatus.ACTIVE

    def _hydrate(self, budget: StoredTripBudgetState) -> StoredTripBudgetState:
        hist = sorted(self._history.get(budget.id, []), key=lambda r: r.revision)
        ests = sorted(self._estimates.get(budget.id, []), key=lambda e: e.estimate_key)
        cms = sorted(self._commitments.get(budget.id, []), key=lambda c: c.booking_key)
        return replace(
            budget,
            forecast_history=tuple(hist),
            estimates=tuple(ests),
            booking_commitments=tuple(cms),
        )

    async def get_fx_snapshot_by_id(self, *, snapshot_id: UUID) -> StoredFxRateSnapshot | None:
        snap = self._fx.get(snapshot_id)
        if snap is None or not self._is_visible_scope(snap.owner_account_id, snap.scope_id):
            return None
        return snap

    async def get_fx_snapshot_by_key(
        self, *, trip_id: UUID, snapshot_key: str
    ) -> StoredFxRateSnapshot | None:
        for snap in self._fx.values():
            if (
                snap.trip_id == trip_id
                and snap.snapshot_key == snapshot_key
                and self._is_visible_scope(snap.owner_account_id, snap.scope_id)
            ):
                return snap
        return None

    async def list_fx_snapshots_for_trip(self, *, trip_id: UUID) -> list[StoredFxRateSnapshot]:
        rows = [
            s
            for s in self._fx.values()
            if s.trip_id == trip_id and self._is_visible_scope(s.owner_account_id, s.scope_id)
        ]
        rows.sort(key=lambda s: (s.observed_at_utc, s.snapshot_key))
        return rows

    async def create_fx_snapshot(self, snapshot: StoredFxRateSnapshot) -> StoredFxRateSnapshot:
        self._fx[snapshot.id] = snapshot
        return snapshot

    async def get_budget_state_by_id(self, *, budget_id: UUID) -> StoredTripBudgetState | None:
        budget = self._budgets.get(budget_id)
        if budget is None or not self._is_visible_scope(budget.owner_account_id, budget.scope_id):
            return None
        return self._hydrate(budget)

    async def get_budget_state_by_trip_id(self, *, trip_id: UUID) -> StoredTripBudgetState | None:
        for budget in self._budgets.values():
            if budget.trip_id == trip_id and self._is_visible_scope(
                budget.owner_account_id, budget.scope_id
            ):
                return self._hydrate(budget)
        return None

    async def get_budget_state_by_trip_id_for_update(
        self, *, trip_id: UUID
    ) -> StoredTripBudgetState | None:
        return await self.get_budget_state_by_trip_id(trip_id=trip_id)

    async def list_visible_budget_states(self) -> list[StoredTripBudgetState]:
        rows = [
            self._hydrate(b)
            for b in self._budgets.values()
            if self._is_visible_scope(b.owner_account_id, b.scope_id)
        ]
        rows.sort(key=lambda b: str(b.id))
        return rows

    async def create_budget_state(self, budget: StoredTripBudgetState) -> StoredTripBudgetState:
        self._budgets[budget.id] = replace(budget, forecast_history=(), estimates=())
        self._history[budget.id] = list(budget.forecast_history)
        self._estimates[budget.id] = list(budget.estimates)
        return self._hydrate(self._budgets[budget.id])

    async def update_budget_state(self, budget: StoredTripBudgetState) -> StoredTripBudgetState:
        self._budgets[budget.id] = replace(budget, forecast_history=(), estimates=())
        return self._hydrate(self._budgets[budget.id])

    async def append_forecast_revision(
        self, snapshot: StoredForecastRevisionSnapshot
    ) -> StoredForecastRevisionSnapshot:
        self._history.setdefault(snapshot.budget_state_id, []).append(snapshot)
        return snapshot

    async def upsert_budget_estimate(
        self, item: StoredBudgetEstimateItem
    ) -> StoredBudgetEstimateItem:
        existing = self._estimates.setdefault(item.budget_state_id, [])
        filtered = [e for e in existing if e.estimate_key != item.estimate_key]
        filtered.append(item)
        self._estimates[item.budget_state_id] = filtered
        return item

    async def replace_budget_estimates(
        self,
        *,
        budget_state_id: UUID,
        items: Sequence[StoredBudgetEstimateItem],
        retired_at: datetime,
    ) -> list[StoredBudgetEstimateItem]:
        _ = retired_at
        self._estimates[budget_state_id] = list(items)
        return list(items)

    async def upsert_booking_commitment(
        self,
        commitment: StoredBudgetBookingCommitment,
    ) -> StoredBudgetBookingCommitment:
        existing = self._commitments.setdefault(commitment.budget_state_id, [])
        filtered = [c for c in existing if c.booking_id != commitment.booking_id]
        filtered.append(commitment)
        self._commitments[commitment.budget_state_id] = filtered
        return commitment


class InMemoryPlacesRepo:
    """RLS-aware in-memory PlacesRepository matching SqlAlchemyPlacesRepository."""

    def __init__(
        self,
        *,
        places: dict[UUID, StoredPlace],
        wishlist_items: dict[UUID, StoredTripWishlistItem],
        memberships: dict[tuple[str, UUID], TripMembership],
        account_id_getter: Callable[[], UUID | None],
    ) -> None:
        self._places = places
        self._wishlist = wishlist_items
        self._memberships = memberships
        self._account_id_getter = account_id_getter

    def _is_place_visible(self, place: StoredPlace) -> bool:
        acct = self._account_id_getter()
        return acct is not None and place.owner_account_id == acct

    def _is_wishlist_visible(self, item: StoredTripWishlistItem) -> bool:
        acct = self._account_id_getter()
        if acct is None or item.owner_account_id != acct:
            return False
        mem = self._memberships.get((item.scope_id, acct))
        return mem is not None and mem.status == MembershipStatus.ACTIVE

    async def get_place_by_id(self, *, place_id: UUID) -> StoredPlace | None:
        place = self._places.get(place_id)
        if place is None or not self._is_place_visible(place):
            return None
        return place

    async def list_visible_places(self) -> list[StoredPlace]:
        rows = [p for p in self._places.values() if self._is_place_visible(p)]
        rows.sort(key=lambda p: str(p.id))
        return rows

    async def find_places_by_source(
        self,
        *,
        source_type: str,
        source_ref: str,
    ) -> list[StoredPlace]:
        rows = [
            p
            for p in self._places.values()
            if self._is_place_visible(p)
            and p.deleted_at is None
            and p.source_type == source_type
            and p.source_ref == source_ref
        ]
        rows.sort(key=lambda p: str(p.id))
        return rows

    async def find_nearby_places(
        self,
        *,
        latitude: float,
        longitude: float,
        radius_meters: float,
    ) -> list[tuple[StoredPlace, float]]:
        matches: list[tuple[StoredPlace, float]] = []
        for p in self._places.values():
            if (
                not self._is_place_visible(p)
                or p.deleted_at is not None
                or p.latitude is None
                or p.longitude is None
            ):
                continue
            dist = haversine_distance_meters(latitude, longitude, p.latitude, p.longitude)
            if dist <= radius_meters + 1e-6:
                matches.append((p, dist))
        matches.sort(key=lambda pair: (pair[1], str(pair[0].id)))
        return matches

    async def find_places_by_city_key(self, *, city_key: str) -> list[StoredPlace]:
        rows = [
            p
            for p in self._places.values()
            if self._is_place_visible(p) and p.deleted_at is None and p.city_key == city_key
        ]
        rows.sort(key=lambda p: str(p.id))
        return rows

    async def create_place(self, place: StoredPlace) -> StoredPlace:
        if place.id in self._places:
            raise DuplicatePlaceIdentifierError(str(place.id))
        self._places[place.id] = place
        return place

    async def get_wishlist_item_by_id(
        self,
        *,
        wishlist_item_id: UUID,
    ) -> StoredTripWishlistItem | None:
        item = self._wishlist.get(wishlist_item_id)
        if item is None or not self._is_wishlist_visible(item):
            return None
        return item

    async def get_active_wishlist_item_for_trip_place(
        self,
        *,
        trip_id: UUID,
        place_id: UUID,
    ) -> StoredTripWishlistItem | None:
        for item in self._wishlist.values():
            if (
                self._is_wishlist_visible(item)
                and item.trip_id == trip_id
                and item.place_id == place_id
                and item.deleted_at is None
            ):
                return item
        return None

    async def list_wishlist_items_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredTripWishlistItem]:
        rows = [
            item
            for item in self._wishlist.values()
            if self._is_wishlist_visible(item)
            and item.trip_id == trip_id
            and (include_deleted or item.deleted_at is None)
        ]
        rows.sort(key=lambda i: str(i.id))
        return rows

    async def list_visible_wishlist_items(self) -> list[StoredTripWishlistItem]:
        rows = [i for i in self._wishlist.values() if self._is_wishlist_visible(i)]
        rows.sort(key=lambda i: str(i.id))
        return rows

    async def create_wishlist_item(
        self,
        item: StoredTripWishlistItem,
    ) -> StoredTripWishlistItem:
        if item.id in self._wishlist:
            raise DuplicateWishlistIdentifierError(str(item.id))
        for existing in self._wishlist.values():
            if (
                existing.trip_id == item.trip_id
                and existing.place_id == item.place_id
                and existing.deleted_at is None
            ):
                raise DuplicateWishlistIdentifierError("Active (trip_id, place_id) duplicate.")
        self._wishlist[item.id] = item
        return item

    async def update_wishlist_item(
        self,
        item: StoredTripWishlistItem,
    ) -> StoredTripWishlistItem:
        self._wishlist[item.id] = item
        return item


class InMemoryMapProviderCacheRepo:
    """In-memory non-PII map provider TTL cache for fast API tests."""

    def __init__(self, cache: dict[str, tuple[dict[str, Any], datetime]]) -> None:
        self._cache = cache

    async def get_fresh_entry(
        self,
        *,
        cache_key: str,
        now: datetime,
    ) -> dict[str, Any] | None:
        hit = self._cache.get(cache_key)
        if hit is None:
            return None
        payload, expires_at = hit
        if expires_at <= now:
            return None
        return dict(payload)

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
        _ = (provider, operation, cached_at)
        self._cache[cache_key] = (dict(payload_json), expires_at)
