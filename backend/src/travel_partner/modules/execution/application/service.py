"""Read-only application service for Solo Checklist and Today projection (R1.2-B2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal, require_authorized
from travel_partner.core.clock import Clock, SystemUtcClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.application.service import (
    resolve_authenticated_account_session,
)
from travel_partner.modules.execution.application.ports import (
    ExecutionReadUnitOfWork,
    ExecutionReadUnitOfWorkFactory,
)
from travel_partner.modules.execution.domain.entities import StoredChecklistItem
from travel_partner.modules.itinerary.application.execution_adapter import (
    build_authoritative_execution_context,
    map_execution_domain_error,
)
from travel_partner.modules.itinerary.domain.execution_conflicts import resolve_execution_item
from travel_partner.modules.itinerary.domain.execution_types import ExecutionDomainError
from travel_partner.modules.itinerary.domain.records import StoredTripLeg, StoredTripPlan
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    FixedInstantEvent,
    TimeDomainError,
    TzProvider,
    compute_effective_trip_state,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    TripStatus,
    format_utc_iso,
)


@dataclass(frozen=True, slots=True)
class TripChecklistReadResult:
    trip: Trip
    items: tuple[StoredChecklistItem, ...]


@dataclass(frozen=True, slots=True)
class TripTodayReadResult:
    trip: Trip
    plan: StoredTripPlan | None
    stored_trip_state: str
    effective_trip_state: str
    evaluated_at_utc: datetime
    device_timezone: str
    tzdb_version: str
    active_leg: dict[str, Any] | None
    ordered_items: tuple[dict[str, Any], ...]
    timezone_dividers: tuple[dict[str, Any], ...]


class ExecutionService:
    """Strictly read-only application service for checklist reads and Today projections."""

    def __init__(
        self,
        *,
        uow_factory: ExecutionReadUnitOfWorkFactory,
        authorizer: Authorizer,
        clock: Clock | None = None,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer
        self._clock = clock if clock is not None else SystemUtcClock()
        self._tz_provider = tz_provider

    async def _load_authorized_trip(
        self,
        uow: ExecutionReadUnitOfWork,
        principal: Principal,
        *,
        trip_id: UUID,
        action: str,
    ) -> Trip:
        auth = await resolve_authenticated_account_session(uow, principal)
        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=auth.principal,
                action=action,
                resource_type="trip",
                resource_id=str(trip_id),
                owner_account_id=str(auth.account.id),
            ),
        )
        found = await uow.trips.get_active_by_id(
            owner_account_id=auth.account.id,
            trip_id=trip_id,
        )
        if found is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested trip was not found.",
            )
        trip, membership = found
        if (
            trip.deleted_at is not None
            or trip.owner_account_id != auth.account.id
            or membership.status != MembershipStatus.ACTIVE
        ):
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested trip was not found.",
            )
        return trip

    async def list_trip_checklist(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> TripChecklistReadResult:
        """Read active trip-scoped manual checklist items."""
        async with self._uow_factory.open_for_principal(principal) as uow:
            trip = await self._load_authorized_trip(
                uow, principal, trip_id=trip_id, action="checklist.read"
            )
            items = await uow.execution.list_checklist_items_for_trip(trip_id=trip.id)
        return TripChecklistReadResult(trip=trip, items=tuple(items))

    async def get_trip_today(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        device_timezone: str = "UTC",
    ) -> TripTodayReadResult:
        """Read-only Today projection with UTC ordering, leg context, and effective trip state.

        Strictly non-mutating: opening Today NEVER activates a trip or alters stored state.
        """
        try:
            _ = self._tz_provider.get_tzinfo(device_timezone)
        except TimeDomainError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=exc.message,
                validation_issues=(
                    {
                        "field": "query.device_timezone",
                        "code": "value_error",
                        "message": exc.message,
                    },
                ),
            ) from exc

        async with self._uow_factory.open_for_principal(principal) as uow:
            trip = await self._load_authorized_trip(
                uow, principal, trip_id=trip_id, action="today.read"
            )
            plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
            if plan is not None:
                items = await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
                bookings = await uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
                places = await uow.places.list_visible_places()
                wishlist = await uow.places.list_wishlist_items_for_trip(trip_id=trip.id)
            else:
                items = []
                bookings = []
                places = []
                wishlist = []

        now_utc = self._clock.now().astimezone(UTC)
        effective_state = self._compute_effective_state(
            trip=trip,
            now_utc=now_utc,
            device_timezone=device_timezone,
        )

        if plan is None:
            return TripTodayReadResult(
                trip=trip,
                plan=None,
                stored_trip_state=trip.status.value,
                effective_trip_state=effective_state,
                evaluated_at_utc=now_utc,
                device_timezone=device_timezone,
                tzdb_version=self._tz_provider.tzdb_version,
                active_leg=None,
                ordered_items=(),
                timezone_dividers=(),
            )

        try:
            ctx = build_authoritative_execution_context(
                trip=trip,
                plan=plan,
                bookings=bookings,
                schedule_items=items,
                places=places,
                wishlist_items=wishlist,
                device_timezone=device_timezone,
                tz_provider=self._tz_provider,
            )
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field="query.device_timezone") from exc

        booking_by_key = {bk.booking_id: bk for bk in ctx.bookings}
        stored_by_key = {it.item_key: it for it in items}
        timed_entries: list[tuple[datetime, str, dict[str, Any], str]] = []
        relative_entries: list[tuple[int, int, str, dict[str, Any]]] = []

        for b1_item in ctx.items:
            stored = stored_by_key.get(b1_item.item_id)
            if stored is None:
                continue
            dto = stored.to_sync_dto()
            try:
                resolved = resolve_execution_item(
                    b1_item,
                    booking_by_id=booking_by_key,
                    tz_provider=self._tz_provider,
                )
            except ExecutionDomainError:
                resolved = None

            if resolved is not None and resolved.start_utc is not None:
                dto["resolved_start_utc"] = resolved.start_utc_iso
                dto["resolved_end_utc"] = resolved.end_utc_iso
                timed_entries.append(
                    (resolved.start_utc, b1_item.item_id, dto, b1_item.iana_timezone)
                )
            else:
                dto["resolved_start_utc"] = None
                dto["resolved_end_utc"] = None
                relative_entries.append(
                    (
                        stored.day_index if stored.day_index is not None else 999,
                        stored.start_minute,
                        stored.item_key,
                        dto,
                    )
                )

        timed_entries.sort(key=lambda row: (row[0], row[1]))
        relative_entries.sort(key=lambda row: (row[0], row[1], row[2]))

        dividers: list[dict[str, Any]] = []
        prev_tz: str | None = None
        prev_item_key: str | None = None
        for idx, (_, item_key, _, item_tz) in enumerate(timed_entries):
            if prev_tz is not None and item_tz != prev_tz:
                dividers.append(
                    {
                        "before_index": idx,
                        "after_item_key": prev_item_key,
                        "before_item_key": item_key,
                        "from_timezone": prev_tz,
                        "to_timezone": item_tz,
                    }
                )
            prev_tz = item_tz
            prev_item_key = item_key

        ordered_dtos = tuple(
            [row[2] for row in timed_entries] + [row[3] for row in relative_entries]
        )

        active_leg = self._select_active_leg(
            plan=plan, timed_entries=timed_entries, now_utc=now_utc
        )
        return TripTodayReadResult(
            trip=trip,
            plan=plan,
            stored_trip_state=trip.status.value,
            effective_trip_state=effective_state,
            evaluated_at_utc=now_utc,
            device_timezone=device_timezone,
            tzdb_version=self._tz_provider.tzdb_version,
            active_leg=active_leg.to_sync_dto() if active_leg is not None else None,
            ordered_items=ordered_dtos,
            timezone_dividers=tuple(dividers),
        )

    def _compute_effective_state(
        self,
        *,
        trip: Trip,
        now_utc: datetime,
        device_timezone: str,
    ) -> str:
        if (
            trip.status in {TripStatus.PLANNING, TripStatus.ACTIVE, TripStatus.COMPLETED}
            and trip.start_at_utc is not None
            and trip.end_at_utc is not None
            and trip.end_at_utc > trip.start_at_utc
        ):
            start_tz = trip.start_timezone or "UTC"
            end_tz = trip.end_timezone or start_tz
            start_dt = trip.start_at_utc.astimezone(UTC)
            end_dt = trip.end_at_utc.astimezone(UTC)
            try:
                start_local = start_dt.astimezone(self._tz_provider.get_tzinfo(start_tz))
                end_local = end_dt.astimezone(self._tz_provider.get_tzinfo(end_tz))
                start_utcoff = start_local.utcoffset()
                end_utcoff = end_local.utcoffset()
                start_off = int(start_utcoff.total_seconds()) if start_utcoff is not None else 0
                end_off = int(end_utcoff.total_seconds()) if end_utcoff is not None else 0
                start_b = FixedInstantEvent(
                    event_id=f"trip:{trip.id}:start",
                    title="Trip Start",
                    utc_instant=start_dt,
                    iana_timezone=start_tz,
                    original_local_date=start_local.date(),
                    original_local_time=start_local.time().replace(microsecond=0),
                    offset_at_confirmation_seconds=start_off,
                    tzdb_version=self._tz_provider.tzdb_version,
                )
                end_b = FixedInstantEvent(
                    event_id=f"trip:{trip.id}:end",
                    title="Trip End",
                    utc_instant=end_dt,
                    iana_timezone=end_tz,
                    original_local_date=end_local.date(),
                    original_local_time=end_local.time().replace(microsecond=0),
                    offset_at_confirmation_seconds=end_off,
                    tzdb_version=self._tz_provider.tzdb_version,
                )
                stored_lit = cast(Literal["PLANNING", "ACTIVE", "COMPLETED"], trip.status.value)
                return compute_effective_trip_state(
                    stored_state=stored_lit,
                    start_boundary=start_b,
                    end_boundary=end_b,
                    now_utc=now_utc,
                    device_timezone=device_timezone,
                    tz_provider=self._tz_provider,
                )
            except TimeDomainError:
                return trip.status.value
        return trip.status.value

    def _select_active_leg(
        self,
        *,
        plan: StoredTripPlan,
        timed_entries: list[tuple[datetime, str, dict[str, Any], str]],
        now_utc: datetime,
    ) -> StoredTripLeg | None:
        if not plan.legs:
            return None
        legs_by_key = {lg.leg_key: lg for lg in plan.legs}
        for start_utc, _, dto, _ in timed_entries:
            if start_utc >= now_utc:
                leg_key = dto.get("leg_key")
                if isinstance(leg_key, str) and leg_key in legs_by_key:
                    return legs_by_key[leg_key]
        if timed_entries:
            last_leg_key = timed_entries[-1][2].get("leg_key")
            if isinstance(last_leg_key, str) and last_leg_key in legs_by_key:
                return legs_by_key[last_leg_key]
        return sorted(plan.legs, key=lambda lg: lg.position)[0]


def format_today_evaluated_at(dt: datetime) -> str:
    return format_utc_iso(dt)
