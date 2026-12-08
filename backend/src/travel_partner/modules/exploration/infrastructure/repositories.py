from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Self, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import Principal
from travel_partner.modules.accounts.infrastructure.repositories import (
    SqlAlchemyAccountRepository,
    SqlAlchemyAccountSessionRepository,
)
from travel_partner.modules.exploration.application.ports import DuplicateRouteIdentifierError
from travel_partner.modules.exploration.domain.entities import OvernightKind, TransitStatus
from travel_partner.modules.exploration.domain.records import (
    StoredCandidateDayTrip,
    StoredCandidateRoute,
    StoredCandidateStop,
    StoredCandidateTransit,
    StoredRouteCostLine,
    boundary_from_dict,
    boundary_to_dict,
    displaced_transits_from_json,
    displaced_transits_to_json,
    transit_options_from_json,
    transit_options_to_json,
)
from travel_partner.modules.exploration.infrastructure.models import (
    CandidateDayTripModel,
    CandidateMainStopModel,
    CandidateRouteModel,
    CandidateTransitModel,
    RouteCostLineModel,
)
from travel_partner.modules.finance.domain.budget import CostCategory, CostLevel, UnitBasis
from travel_partner.modules.finance.domain.records import StoredFxRateSnapshot
from travel_partner.modules.finance.infrastructure.models import FxRateSnapshotModel
from travel_partner.modules.finance.infrastructure.repositories import to_fx_snapshot_entity
from travel_partner.modules.trips.infrastructure.repositories import SqlAlchemyTripReadRepository
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork


def _to_stop_entity(row: CandidateMainStopModel) -> StoredCandidateStop:
    return StoredCandidateStop(
        id=row.id,
        route_id=row.route_id,
        stop_key=row.stop_key,
        position=int(row.position),
        city_code=row.city_code,
        country_code=row.country_code,
        timezone=row.timezone,
        nights=int(row.nights),
        estimated_minor=int(row.estimated_minor) if row.estimated_minor is not None else None,
        overlap_lodging_minor=int(row.overlap_lodging_minor),
        spend_tier=row.spend_tier,
        notes=row.notes,
    )


def _to_transit_entity(row: CandidateTransitModel) -> StoredCandidateTransit:
    return StoredCandidateTransit(
        id=row.id,
        route_id=row.route_id,
        transit_key=row.transit_key,
        position=int(row.position),
        from_stop_key=row.from_stop_key,
        to_stop_key=row.to_stop_key,
        status=cast(TransitStatus, row.status),
        options=transit_options_from_json(list(row.options_json)),
        selected_option_id=row.selected_option_id,
        estimated_minor=int(row.estimated_minor) if row.estimated_minor is not None else None,
        estimated_duration_minutes=(
            int(row.estimated_duration_minutes)
            if row.estimated_duration_minutes is not None
            else None
        ),
        overnight_kind=cast(OvernightKind, row.overnight_kind),
        overnight_nights=int(row.overnight_nights),
        included_in_main_ticket=bool(row.included_in_main_ticket),
    )


def _to_day_trip_entity(row: CandidateDayTripModel) -> StoredCandidateDayTrip:
    return StoredCandidateDayTrip(
        id=row.id,
        route_id=row.route_id,
        day_trip_key=row.day_trip_key,
        base_stop_key=row.base_stop_key,
        city_code=row.city_code,
        country_code=row.country_code,
        estimated_minor=int(row.estimated_minor) if row.estimated_minor is not None else None,
        notes=row.notes,
    )


def _to_cost_line_entity(
    row: RouteCostLineModel,
    fx_snapshot: StoredFxRateSnapshot,
) -> StoredRouteCostLine:
    return StoredRouteCostLine(
        id=row.id,
        route_id=row.route_id,
        line_key=row.line_key,
        level=cast(CostLevel, row.level),
        source_ref_id=row.source_ref_id,
        category=cast(CostCategory, row.category),
        unit_basis=cast(UnitBasis, row.unit_basis),
        unit_amount_minor=int(row.unit_amount_minor),
        unit_currency=row.unit_currency,
        currency_registry_version=row.currency_registry_version,
        fx_snapshot_id=row.fx_snapshot_id,
        fx_snapshot=fx_snapshot,
        days_applied=int(row.days_applied),
        nights_applied=int(row.nights_applied),
        room_capacity=int(row.room_capacity),
        vehicle_capacity=int(row.vehicle_capacity),
        trips_count=int(row.trips_count),
        included_in_main_ticket=bool(row.included_in_main_ticket),
        country_code=row.country_code,
        is_reentry_surcharge=bool(row.is_reentry_surcharge),
        notes=row.notes,
    )


class SqlAlchemyExplorationRepository:
    """SQLAlchemy repository for Exploring CandidateRoutes inside caller's RLS-bound UoW."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _hydrate_routes(
        self, models: Sequence[CandidateRouteModel]
    ) -> list[StoredCandidateRoute]:
        if not models:
            return []
        route_ids = [m.id for m in models]

        stops = (
            await self._session.scalars(
                select(CandidateMainStopModel)
                .where(
                    CandidateMainStopModel.route_id.in_(route_ids),
                    CandidateMainStopModel.deleted_at.is_(None),
                )
                .order_by(CandidateMainStopModel.position.asc())
            )
        ).all()
        transits = (
            await self._session.scalars(
                select(CandidateTransitModel)
                .where(
                    CandidateTransitModel.route_id.in_(route_ids),
                    CandidateTransitModel.deleted_at.is_(None),
                )
                .order_by(CandidateTransitModel.position.asc())
            )
        ).all()
        day_trips = (
            await self._session.scalars(
                select(CandidateDayTripModel)
                .where(
                    CandidateDayTripModel.route_id.in_(route_ids),
                    CandidateDayTripModel.deleted_at.is_(None),
                )
                .order_by(CandidateDayTripModel.day_trip_key.asc())
            )
        ).all()
        cost_lines = (
            await self._session.scalars(
                select(RouteCostLineModel)
                .where(
                    RouteCostLineModel.route_id.in_(route_ids),
                    RouteCostLineModel.deleted_at.is_(None),
                )
                .order_by(RouteCostLineModel.line_key.asc())
            )
        ).all()

        fx_ids = {line.fx_snapshot_id for line in cost_lines}
        fx_by_id: dict[UUID, StoredFxRateSnapshot] = {}
        if fx_ids:
            fx_rows = (
                await self._session.scalars(
                    select(FxRateSnapshotModel).where(FxRateSnapshotModel.id.in_(fx_ids))
                )
            ).all()
            fx_by_id = {row.id: to_fx_snapshot_entity(row) for row in fx_rows}

        stops_by_route: dict[UUID, list[StoredCandidateStop]] = {}
        for s in stops:
            stops_by_route.setdefault(s.route_id, []).append(_to_stop_entity(s))
        transits_by_route: dict[UUID, list[StoredCandidateTransit]] = {}
        for t in transits:
            transits_by_route.setdefault(t.route_id, []).append(_to_transit_entity(t))
        dts_by_route: dict[UUID, list[StoredCandidateDayTrip]] = {}
        for d in day_trips:
            dts_by_route.setdefault(d.route_id, []).append(_to_day_trip_entity(d))
        lines_by_route: dict[UUID, list[StoredRouteCostLine]] = {}
        for line in cost_lines:
            lines_by_route.setdefault(line.route_id, []).append(
                _to_cost_line_entity(line, fx_by_id[line.fx_snapshot_id])
            )

        result: list[StoredCandidateRoute] = []
        for m in models:
            day_contexts = tuple(
                (int(pair[0]), str(pair[1])) for pair in m.day_budget_contexts_json
            )
            result.append(
                StoredCandidateRoute(
                    id=m.id,
                    trip_id=m.trip_id,
                    scope_id=m.scope_id,
                    owner_account_id=m.owner_account_id,
                    title=m.title,
                    notes=m.notes,
                    is_anchor=bool(m.is_anchor),
                    total_days=int(m.total_days),
                    expected_travelers=int(m.expected_travelers),
                    start_boundary=boundary_from_dict(m.start_boundary_json),
                    end_boundary=boundary_from_dict(m.end_boundary_json),
                    day_budget_contexts=day_contexts,
                    displaced_transits=displaced_transits_from_json(
                        list(m.displaced_transits_json)
                    ),
                    source_plan_revision_id=m.source_plan_revision_id,
                    version=int(m.version),
                    deleted_at=m.deleted_at,
                    created_at=m.created_at,
                    updated_at=m.updated_at,
                    main_stops=tuple(stops_by_route.get(m.id, ())),
                    transits=tuple(transits_by_route.get(m.id, ())),
                    day_trips=tuple(dts_by_route.get(m.id, ())),
                    cost_lines=tuple(lines_by_route.get(m.id, ())),
                )
            )
        return result

    async def get_route_by_id(self, *, route_id: UUID) -> StoredCandidateRoute | None:
        row = (
            await self._session.scalars(
                select(CandidateRouteModel).where(CandidateRouteModel.id == route_id)
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_routes([row]))[0]

    async def list_routes_for_trip(
        self,
        *,
        trip_id: UUID,
        include_deleted: bool = False,
    ) -> list[StoredCandidateRoute]:
        stmt = select(CandidateRouteModel).where(CandidateRouteModel.trip_id == trip_id)
        if not include_deleted:
            stmt = stmt.where(CandidateRouteModel.deleted_at.is_(None))
        stmt = stmt.order_by(
            CandidateRouteModel.is_anchor.desc(),
            CandidateRouteModel.updated_at.desc(),
            CandidateRouteModel.id.asc(),
        )
        rows = (await self._session.scalars(stmt)).all()
        return await self._hydrate_routes(rows)

    async def list_visible_routes(self) -> list[StoredCandidateRoute]:
        rows = (
            await self._session.scalars(
                select(CandidateRouteModel).order_by(CandidateRouteModel.id.asc())
            )
        ).all()
        return await self._hydrate_routes(rows)

    async def get_active_anchor_route(self, *, trip_id: UUID) -> StoredCandidateRoute | None:
        row = (
            await self._session.scalars(
                select(CandidateRouteModel).where(
                    CandidateRouteModel.trip_id == trip_id,
                    CandidateRouteModel.is_anchor.is_(True),
                    CandidateRouteModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if row is None:
            return None
        return (await self._hydrate_routes([row]))[0]

    async def create_route(self, route: StoredCandidateRoute) -> StoredCandidateRoute:
        stmt = (
            pg_insert(CandidateRouteModel)
            .values(
                id=route.id,
                trip_id=route.trip_id,
                scope_id=route.scope_id,
                owner_account_id=route.owner_account_id,
                title=route.title,
                notes=route.notes,
                is_anchor=route.is_anchor,
                total_days=route.total_days,
                expected_travelers=route.expected_travelers,
                start_boundary_json=boundary_to_dict(route.start_boundary),
                end_boundary_json=boundary_to_dict(route.end_boundary),
                day_budget_contexts_json=[[d, sid] for d, sid in sorted(route.day_budget_contexts)],
                displaced_transits_json=displaced_transits_to_json(route.displaced_transits),
                source_plan_revision_id=route.source_plan_revision_id,
                version=route.version,
                deleted_at=route.deleted_at,
                created_at=route.created_at,
                updated_at=route.updated_at,
            )
            .returning(CandidateRouteModel)
        )
        try:
            await self._session.scalars(stmt)
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateRouteIdentifierError("Candidate route identifier conflict.") from exc

        for s in route.main_stops:
            self._session.add(
                CandidateMainStopModel(
                    id=s.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    stop_key=s.stop_key,
                    position=s.position,
                    city_code=s.city_code,
                    country_code=s.country_code,
                    timezone=s.timezone,
                    nights=s.nights,
                    estimated_minor=s.estimated_minor,
                    overlap_lodging_minor=s.overlap_lodging_minor,
                    spend_tier=s.spend_tier,
                    notes=s.notes,
                    deleted_at=None,
                    created_at=route.created_at,
                    updated_at=route.updated_at,
                )
            )
        for t in route.transits:
            self._session.add(
                CandidateTransitModel(
                    id=t.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    transit_key=t.transit_key,
                    position=t.position,
                    from_stop_key=t.from_stop_key,
                    to_stop_key=t.to_stop_key,
                    status=t.status,
                    options_json=transit_options_to_json(t.options),
                    selected_option_id=t.selected_option_id,
                    estimated_minor=t.estimated_minor,
                    estimated_duration_minutes=t.estimated_duration_minutes,
                    overnight_kind=t.overnight_kind,
                    overnight_nights=t.overnight_nights,
                    included_in_main_ticket=t.included_in_main_ticket,
                    deleted_at=None,
                    created_at=route.created_at,
                    updated_at=route.updated_at,
                )
            )
        for d in route.day_trips:
            self._session.add(
                CandidateDayTripModel(
                    id=d.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    day_trip_key=d.day_trip_key,
                    base_stop_key=d.base_stop_key,
                    city_code=d.city_code,
                    country_code=d.country_code,
                    estimated_minor=d.estimated_minor,
                    notes=d.notes,
                    deleted_at=None,
                    created_at=route.created_at,
                    updated_at=route.updated_at,
                )
            )
        for line in route.cost_lines:
            self._session.add(
                RouteCostLineModel(
                    id=line.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    line_key=line.line_key,
                    level=line.level,
                    source_ref_id=line.source_ref_id,
                    category=line.category,
                    unit_basis=line.unit_basis,
                    unit_amount_minor=line.unit_amount_minor,
                    unit_currency=line.unit_currency,
                    currency_registry_version=line.currency_registry_version,
                    fx_snapshot_id=line.fx_snapshot_id,
                    days_applied=line.days_applied,
                    nights_applied=line.nights_applied,
                    room_capacity=line.room_capacity,
                    vehicle_capacity=line.vehicle_capacity,
                    trips_count=line.trips_count,
                    included_in_main_ticket=line.included_in_main_ticket,
                    country_code=line.country_code,
                    is_reentry_surcharge=line.is_reentry_surcharge,
                    notes=line.notes,
                    deleted_at=None,
                    created_at=route.created_at,
                    updated_at=route.updated_at,
                )
            )
        await self._session.flush()
        hydrated = await self.get_route_by_id(route_id=route.id)
        if hydrated is None:
            raise RuntimeError("Failed to reload created candidate_routes row.")
        return hydrated

    async def update_route_header(self, route: StoredCandidateRoute) -> StoredCandidateRoute:
        stmt = (
            update(CandidateRouteModel)
            .where(CandidateRouteModel.id == route.id)
            .values(
                title=route.title,
                notes=route.notes,
                is_anchor=route.is_anchor,
                total_days=route.total_days,
                expected_travelers=route.expected_travelers,
                start_boundary_json=boundary_to_dict(route.start_boundary),
                end_boundary_json=boundary_to_dict(route.end_boundary),
                day_budget_contexts_json=[[d, sid] for d, sid in sorted(route.day_budget_contexts)],
                displaced_transits_json=displaced_transits_to_json(route.displaced_transits),
                source_plan_revision_id=route.source_plan_revision_id,
                version=route.version,
                deleted_at=route.deleted_at,
                updated_at=route.updated_at,
            )
            .returning(CandidateRouteModel)
        )
        (await self._session.scalars(stmt)).one()
        await self._session.flush()
        hydrated = await self.get_route_by_id(route_id=route.id)
        if hydrated is None:
            raise RuntimeError("Failed to reload updated candidate_routes row.")
        return hydrated

    async def replace_route_snapshot(
        self,
        route: StoredCandidateRoute,
        *,
        retired_at: datetime,
    ) -> StoredCandidateRoute:
        """Atomically replace a CandidateRoute's structural children via soft-retire (no DELETE)."""
        upd = (
            update(CandidateRouteModel)
            .where(CandidateRouteModel.id == route.id)
            .values(
                title=route.title,
                notes=route.notes,
                is_anchor=route.is_anchor,
                total_days=route.total_days,
                expected_travelers=route.expected_travelers,
                start_boundary_json=boundary_to_dict(route.start_boundary),
                end_boundary_json=boundary_to_dict(route.end_boundary),
                day_budget_contexts_json=[[d, sid] for d, sid in sorted(route.day_budget_contexts)],
                displaced_transits_json=displaced_transits_to_json(route.displaced_transits),
                source_plan_revision_id=route.source_plan_revision_id,
                version=route.version,
                deleted_at=route.deleted_at,
                updated_at=route.updated_at,
            )
        )
        await self._session.execute(upd)
        for child_model in (
            CandidateMainStopModel,
            CandidateTransitModel,
            CandidateDayTripModel,
            RouteCostLineModel,
        ):
            await self._session.execute(
                update(child_model)
                .where(
                    child_model.route_id == route.id,
                    child_model.deleted_at.is_(None),
                )
                .values(deleted_at=retired_at, updated_at=retired_at)
            )
        await self._session.flush()

        for s in route.main_stops:
            self._session.add(
                CandidateMainStopModel(
                    id=s.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    stop_key=s.stop_key,
                    position=s.position,
                    city_code=s.city_code,
                    country_code=s.country_code,
                    timezone=s.timezone,
                    nights=s.nights,
                    estimated_minor=s.estimated_minor,
                    overlap_lodging_minor=s.overlap_lodging_minor,
                    spend_tier=s.spend_tier,
                    notes=s.notes,
                    deleted_at=None,
                    created_at=route.updated_at,
                    updated_at=route.updated_at,
                )
            )
        for t in route.transits:
            self._session.add(
                CandidateTransitModel(
                    id=t.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    transit_key=t.transit_key,
                    position=t.position,
                    from_stop_key=t.from_stop_key,
                    to_stop_key=t.to_stop_key,
                    status=t.status,
                    options_json=transit_options_to_json(t.options),
                    selected_option_id=t.selected_option_id,
                    estimated_minor=t.estimated_minor,
                    estimated_duration_minutes=t.estimated_duration_minutes,
                    overnight_kind=t.overnight_kind,
                    overnight_nights=t.overnight_nights,
                    included_in_main_ticket=t.included_in_main_ticket,
                    deleted_at=None,
                    created_at=route.updated_at,
                    updated_at=route.updated_at,
                )
            )
        for d in route.day_trips:
            self._session.add(
                CandidateDayTripModel(
                    id=d.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    day_trip_key=d.day_trip_key,
                    base_stop_key=d.base_stop_key,
                    city_code=d.city_code,
                    country_code=d.country_code,
                    estimated_minor=d.estimated_minor,
                    notes=d.notes,
                    deleted_at=None,
                    created_at=route.updated_at,
                    updated_at=route.updated_at,
                )
            )
        for line in route.cost_lines:
            self._session.add(
                RouteCostLineModel(
                    id=line.id,
                    route_id=route.id,
                    trip_id=route.trip_id,
                    scope_id=route.scope_id,
                    owner_account_id=route.owner_account_id,
                    line_key=line.line_key,
                    level=line.level,
                    source_ref_id=line.source_ref_id,
                    category=line.category,
                    unit_basis=line.unit_basis,
                    unit_amount_minor=line.unit_amount_minor,
                    unit_currency=line.unit_currency,
                    currency_registry_version=line.currency_registry_version,
                    fx_snapshot_id=line.fx_snapshot_id,
                    days_applied=line.days_applied,
                    nights_applied=line.nights_applied,
                    room_capacity=line.room_capacity,
                    vehicle_capacity=line.vehicle_capacity,
                    trips_count=line.trips_count,
                    included_in_main_ticket=line.included_in_main_ticket,
                    country_code=line.country_code,
                    is_reentry_surcharge=line.is_reentry_surcharge,
                    notes=line.notes,
                    deleted_at=None,
                    created_at=route.updated_at,
                    updated_at=route.updated_at,
                )
            )
        await self._session.flush()
        hydrated = await self.get_route_by_id(route_id=route.id)
        if hydrated is None:
            raise RuntimeError("Failed to reload replaced candidate_routes row.")
        return hydrated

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
        stmt = (
            update(CandidateMainStopModel)
            .where(
                CandidateMainStopModel.route_id == route_id,
                CandidateMainStopModel.stop_key == stop_key,
                CandidateMainStopModel.deleted_at.is_(None),
            )
            .values(
                nights=nights,
                estimated_minor=estimated_minor,
                overlap_lodging_minor=overlap_lodging_minor,
                spend_tier=spend_tier,
                notes=notes,
                updated_at=updated_at,
            )
            .returning(CandidateMainStopModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_stop_entity(row) if row is not None else None

    async def update_transit(
        self,
        *,
        route_id: UUID,
        transit: StoredCandidateTransit,
        updated_at: datetime,
    ) -> StoredCandidateTransit | None:
        stmt = (
            update(CandidateTransitModel)
            .where(
                CandidateTransitModel.route_id == route_id,
                CandidateTransitModel.transit_key == transit.transit_key,
                CandidateTransitModel.deleted_at.is_(None),
            )
            .values(
                status=transit.status,
                options_json=transit_options_to_json(transit.options),
                selected_option_id=transit.selected_option_id,
                estimated_minor=transit.estimated_minor,
                estimated_duration_minutes=transit.estimated_duration_minutes,
                overnight_kind=transit.overnight_kind,
                overnight_nights=transit.overnight_nights,
                included_in_main_ticket=transit.included_in_main_ticket,
                updated_at=updated_at,
            )
            .returning(CandidateTransitModel)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return _to_transit_entity(row) if row is not None else None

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
        existing = (
            await self._session.scalars(
                select(CandidateDayTripModel).where(
                    CandidateDayTripModel.route_id == route_id,
                    CandidateDayTripModel.day_trip_key == day_trip.day_trip_key,
                    CandidateDayTripModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if existing is not None:
            stmt = (
                update(CandidateDayTripModel)
                .where(CandidateDayTripModel.id == existing.id)
                .values(
                    base_stop_key=day_trip.base_stop_key,
                    city_code=day_trip.city_code,
                    country_code=day_trip.country_code,
                    estimated_minor=day_trip.estimated_minor,
                    notes=day_trip.notes,
                    updated_at=now,
                )
                .returning(CandidateDayTripModel)
            )
            row = (await self._session.scalars(stmt)).one()
        else:
            ins = (
                pg_insert(CandidateDayTripModel)
                .values(
                    id=day_trip.id,
                    route_id=route_id,
                    trip_id=trip_id,
                    scope_id=scope_id,
                    owner_account_id=owner_account_id,
                    day_trip_key=day_trip.day_trip_key,
                    base_stop_key=day_trip.base_stop_key,
                    city_code=day_trip.city_code,
                    country_code=day_trip.country_code,
                    estimated_minor=day_trip.estimated_minor,
                    notes=day_trip.notes,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )
                .returning(CandidateDayTripModel)
            )
            row = (await self._session.scalars(ins)).one()
        await self._session.flush()
        return _to_day_trip_entity(row)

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
        existing = (
            await self._session.scalars(
                select(RouteCostLineModel).where(
                    RouteCostLineModel.route_id == route_id,
                    RouteCostLineModel.line_key == line.line_key,
                    RouteCostLineModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if existing is not None:
            stmt = (
                update(RouteCostLineModel)
                .where(RouteCostLineModel.id == existing.id)
                .values(
                    level=line.level,
                    source_ref_id=line.source_ref_id,
                    category=line.category,
                    unit_basis=line.unit_basis,
                    unit_amount_minor=line.unit_amount_minor,
                    unit_currency=line.unit_currency,
                    currency_registry_version=line.currency_registry_version,
                    fx_snapshot_id=line.fx_snapshot_id,
                    days_applied=line.days_applied,
                    nights_applied=line.nights_applied,
                    room_capacity=line.room_capacity,
                    vehicle_capacity=line.vehicle_capacity,
                    trips_count=line.trips_count,
                    included_in_main_ticket=line.included_in_main_ticket,
                    country_code=line.country_code,
                    is_reentry_surcharge=line.is_reentry_surcharge,
                    notes=line.notes,
                    updated_at=now,
                )
                .returning(RouteCostLineModel)
            )
            row = (await self._session.scalars(stmt)).one()
        else:
            ins = (
                pg_insert(RouteCostLineModel)
                .values(
                    id=line.id,
                    route_id=route_id,
                    trip_id=trip_id,
                    scope_id=scope_id,
                    owner_account_id=owner_account_id,
                    line_key=line.line_key,
                    level=line.level,
                    source_ref_id=line.source_ref_id,
                    category=line.category,
                    unit_basis=line.unit_basis,
                    unit_amount_minor=line.unit_amount_minor,
                    unit_currency=line.unit_currency,
                    currency_registry_version=line.currency_registry_version,
                    fx_snapshot_id=line.fx_snapshot_id,
                    days_applied=line.days_applied,
                    nights_applied=line.nights_applied,
                    room_capacity=line.room_capacity,
                    vehicle_capacity=line.vehicle_capacity,
                    trips_count=line.trips_count,
                    included_in_main_ticket=line.included_in_main_ticket,
                    country_code=line.country_code,
                    is_reentry_surcharge=line.is_reentry_surcharge,
                    notes=line.notes,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )
                .returning(RouteCostLineModel)
            )
            row = (await self._session.scalars(ins)).one()
        await self._session.flush()
        return _to_cost_line_entity(row, line.fx_snapshot)

    async def soft_delete_cost_line(
        self,
        *,
        route_id: UUID,
        line_key: str,
        deleted_at: datetime,
    ) -> bool:
        stmt = (
            update(RouteCostLineModel)
            .where(
                RouteCostLineModel.route_id == route_id,
                RouteCostLineModel.line_key == line_key,
                RouteCostLineModel.deleted_at.is_(None),
            )
            .values(deleted_at=deleted_at, updated_at=deleted_at)
            .returning(RouteCostLineModel.id)
        )
        row = (await self._session.scalars(stmt)).one_or_none()
        await self._session.flush()
        return row is not None


class SqlAlchemyExplorationReadUnitOfWork:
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
        self._exploration: SqlAlchemyExplorationRepository | None = None

    @property
    def accounts(self) -> SqlAlchemyAccountRepository:
        if self._accounts is None:
            raise RuntimeError("SqlAlchemyExplorationReadUnitOfWork is not active.")
        return self._accounts

    @property
    def sessions(self) -> SqlAlchemyAccountSessionRepository:
        if self._sessions is None:
            raise RuntimeError("SqlAlchemyExplorationReadUnitOfWork is not active.")
        return self._sessions

    @property
    def trips(self) -> SqlAlchemyTripReadRepository:
        if self._trips is None:
            raise RuntimeError("SqlAlchemyExplorationReadUnitOfWork is not active.")
        return self._trips

    @property
    def exploration(self) -> SqlAlchemyExplorationRepository:
        if self._exploration is None:
            raise RuntimeError("SqlAlchemyExplorationReadUnitOfWork is not active.")
        return self._exploration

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
        raise RuntimeError("ExplorationReadUnitOfWork is strictly read-only.")

    async def commit(self) -> None:
        await self._uow.commit()

    async def rollback(self) -> None:
        await self._uow.rollback()

    async def __aenter__(self) -> Self:
        await self._uow.__aenter__()
        self._accounts = SqlAlchemyAccountRepository(self._uow.session)
        self._sessions = SqlAlchemyAccountSessionRepository(self._uow.session)
        self._trips = SqlAlchemyTripReadRepository(self._uow.session)
        self._exploration = SqlAlchemyExplorationRepository(self._uow.session)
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
        self._exploration = None


class SqlAlchemyExplorationReadUnitOfWorkFactory:
    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def open_for_principal(self, principal: Principal) -> SqlAlchemyExplorationReadUnitOfWork:
        return SqlAlchemyExplorationReadUnitOfWork(
            session_factory=self._session_factory,
            principal=principal,
        )
