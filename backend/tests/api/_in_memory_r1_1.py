from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

from travel_partner.modules.exploration.application.ports import DuplicateRouteIdentifierError
from travel_partner.modules.exploration.domain.records import (
    StoredCandidateDayTrip,
    StoredCandidateRoute,
    StoredCandidateStop,
    StoredCandidateTransit,
    StoredRouteCostLine,
)
from travel_partner.modules.finance.domain.records import (
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.domain.records import StoredTripPlan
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
        self.places: dict[UUID, StoredPlace] = {}
        self.wishlist_items: dict[UUID, StoredTripWishlistItem] = {}
        self.map_cache: dict[str, tuple[dict[str, Any], datetime]] = {}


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
    ) -> None:
        self._plans = plans
        self._memberships = memberships
        self._account_id_getter = account_id_getter

    def _is_visible(self, plan: StoredTripPlan) -> bool:
        acct = self._account_id_getter()
        if acct is None or plan.owner_account_id != acct:
            return False
        mem = self._memberships.get((plan.scope_id, acct))
        return mem is not None and mem.status == MembershipStatus.ACTIVE

    async def get_plan_by_id(self, *, plan_id: UUID) -> StoredTripPlan | None:
        plan = self._plans.get(plan_id)
        if plan is None or not self._is_visible(plan):
            return None
        return plan

    async def get_plan_by_trip_id(self, *, trip_id: UUID) -> StoredTripPlan | None:
        for plan in self._plans.values():
            if plan.trip_id == trip_id and self._is_visible(plan):
                return plan
        return None

    async def list_visible_plans(self) -> list[StoredTripPlan]:
        rows = [p for p in self._plans.values() if self._is_visible(p)]
        rows.sort(key=lambda p: str(p.id))
        return rows

    async def upsert_plan_snapshot(
        self,
        plan: StoredTripPlan,
        *,
        retired_at: datetime,
    ) -> StoredTripPlan:
        _ = retired_at
        self._plans[plan.id] = plan
        return plan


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
    ) -> None:
        self._fx = fx_snapshots
        self._budgets = budgets
        self._history = forecast_history
        self._estimates = estimates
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
        return replace(budget, forecast_history=tuple(hist), estimates=tuple(ests))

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
