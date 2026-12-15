from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import TYPE_CHECKING, Any, Protocol, Self
from uuid import UUID

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.application.ports import (
    AccountRepository,
    AccountSessionRepository,
)
from travel_partner.modules.itinerary.domain.records import (
    PlanSnapshotDiff,
    StoredBooking,
    StoredMaterializedEvent,
    StoredNeedsReviewEntry,
    StoredScheduleItem,
    StoredTripLodging,
    StoredTripPlan,
)
from travel_partner.modules.trips.application.ports import TripReadRepository

if TYPE_CHECKING:
    from travel_partner.modules.places.application.ports import PlacesRepository


class DuplicateBookingIdentifierError(Exception):
    """Raised when a booking UUID or active booking_key collides."""


class DuplicateScheduleItemIdentifierError(Exception):
    """Raised when a schedule item UUID or active item_key collides."""


class DuplicateLodgingIdentifierError(Exception):
    """Raised when a lodging UUID collides."""


class ItineraryRepository(Protocol):
    """Persistence port for Planning/Active TripPlan aggregates and normalized children."""

    async def get_plan_by_id(self, *, plan_id: UUID) -> StoredTripPlan | None: ...

    async def get_plan_by_id_for_update(self, *, plan_id: UUID) -> StoredTripPlan | None: ...

    async def get_plan_by_trip_id(self, *, trip_id: UUID) -> StoredTripPlan | None: ...

    async def get_plan_by_trip_id_for_update(self, *, trip_id: UUID) -> StoredTripPlan | None: ...

    async def list_visible_plans(self) -> list[StoredTripPlan]: ...

    async def upsert_plan_snapshot(
        self,
        plan: StoredTripPlan,
        *,
        retired_at: datetime,
    ) -> StoredTripPlan: ...

    async def upsert_plan_snapshot_with_diff(
        self,
        plan: StoredTripPlan,
        *,
        retired_at: datetime,
    ) -> PlanSnapshotDiff: ...

    async def get_booking_by_id(self, *, booking_id: UUID) -> StoredBooking | None: ...

    async def get_booking_for_update(self, *, booking_id: UUID) -> StoredBooking | None: ...

    async def get_active_booking_by_key(
        self, *, plan_id: UUID, booking_key: str
    ) -> StoredBooking | None: ...

    async def list_bookings_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredBooking]: ...

    async def list_visible_bookings(self) -> list[StoredBooking]: ...

    async def create_booking(self, booking: StoredBooking) -> StoredBooking: ...

    async def update_booking(self, booking: StoredBooking) -> StoredBooking: ...

    async def get_schedule_item_by_id(self, *, item_id: UUID) -> StoredScheduleItem | None: ...

    async def get_schedule_item_for_update(self, *, item_id: UUID) -> StoredScheduleItem | None: ...

    async def get_active_schedule_item_by_key(
        self, *, plan_id: UUID, item_key: str
    ) -> StoredScheduleItem | None: ...

    async def list_schedule_items_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredScheduleItem]: ...

    async def list_visible_schedule_items(self) -> list[StoredScheduleItem]: ...

    async def count_active_schedule_items_for_plan(self, *, plan_id: UUID) -> int: ...

    async def create_schedule_item(self, item: StoredScheduleItem) -> StoredScheduleItem: ...

    async def update_schedule_item(self, item: StoredScheduleItem) -> StoredScheduleItem: ...

    async def get_lodging_by_id(self, *, lodging_id: UUID) -> StoredTripLodging | None: ...

    async def get_lodging_for_update(self, *, lodging_id: UUID) -> StoredTripLodging | None: ...

    async def list_lodgings_for_plan(
        self, *, plan_id: UUID, include_deleted: bool = False
    ) -> list[StoredTripLodging]: ...

    async def list_visible_lodgings(self) -> list[StoredTripLodging]: ...

    async def create_lodging(self, lodging: StoredTripLodging) -> StoredTripLodging: ...

    async def update_lodging(self, lodging: StoredTripLodging) -> StoredTripLodging: ...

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
    ) -> StoredTripPlan: ...


class ItineraryReadUnitOfWork(Protocol):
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


class ItineraryReadUnitOfWorkFactory(Protocol):
    def open_for_principal(self, principal: Principal) -> ItineraryReadUnitOfWork: ...
