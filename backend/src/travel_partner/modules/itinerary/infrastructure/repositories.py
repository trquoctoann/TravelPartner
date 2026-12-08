from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Self, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.exploration.domain.entities import (
    BoundaryKind,
    OvernightKind,
    TransitStatus,
)
from travel_partner.modules.exploration.domain.records import (
    boundary_from_dict,
    boundary_to_dict,
    transit_options_from_json,
    transit_options_to_json,
)
from travel_partner.modules.itinerary.domain.records import (
    NeedsReviewResolutionStatus,
    NeedsReviewSourceKind,
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredNeedsReviewEntry,
    StoredTripBoundaryTransit,
    StoredTripLeg,
    StoredTripPlan,
    bookings_from_json,
    bookings_to_json,
    materialized_events_from_json,
    materialized_events_to_json,
    schedule_items_from_json,
    schedule_items_to_json,
)
from travel_partner.modules.itinerary.infrastructure.models import (
    DayTripDestinationModel,
    InterLegTransitModel,
    NeedsReviewEntryModel,
    TripBoundaryTransitModel,
    TripLegModel,
    TripPlanModel,
)
from travel_partner.modules.trips.infrastructure.repositories import SqlAlchemyTripReadRepository
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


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


class SqlAlchemyItineraryRepository:
    """SQLAlchemy repository for Planning/Active TripPlans inside caller's RLS-bound UoW."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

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
                    bookings=bookings_from_json(list(m.bookings_json)),
                    schedule_items=schedule_items_from_json(list(m.schedule_items_json)),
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

    async def get_plan_by_trip_id(self, *, trip_id: UUID) -> StoredTripPlan | None:
        row = (
            await self._session.scalars(
                select(TripPlanModel).where(TripPlanModel.trip_id == trip_id)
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
        existing = (
            await self._session.scalars(select(TripPlanModel).where(TripPlanModel.id == plan.id))
        ).one_or_none()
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
                    bookings_json=bookings_to_json(plan.bookings),
                    schedule_items_json=schedule_items_to_json(plan.schedule_items),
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
                    bookings_json=bookings_to_json(plan.bookings),
                    schedule_items_json=schedule_items_to_json(plan.schedule_items),
                    materialized_events_json=materialized_events_to_json(plan.materialized_events),
                    source_candidate_route_id=plan.source_candidate_route_id,
                    updated_at=plan.updated_at,
                )
            )
            await self._session.execute(upd)
            # Soft-retire prior active child rows (zero DELETE granted to tp_app).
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

        await self._session.flush()
        hydrated = await self.get_plan_by_id(plan_id=plan.id)
        if hydrated is None:
            raise RuntimeError("Failed to reload upserted trip_plans row.")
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
        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
        self._trips = SqlAlchemyTripReadRepository(self._uow.session)
        self._itinerary = SqlAlchemyItineraryRepository(self._uow.session)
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


class SqlAlchemyItineraryReadUnitOfWorkFactory:
    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def open_for_principal(self, principal: Principal) -> SqlAlchemyItineraryReadUnitOfWork:
        return SqlAlchemyItineraryReadUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
        )
