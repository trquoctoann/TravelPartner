"""Pure-Python persisted aggregate records and canonical v2 sync DTOs for R1.1 Exploration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from travel_partner.modules.exploration.domain.entities import (
    BoundaryPoint,
    CandidateDayTrip,
    CandidateMainStop,
    CandidateRoute,
    CandidateRouteValidation,
    CandidateTransit,
    DisplacedCandidateTransit,
    OvernightKind,
    PricingBasis,
    TransitOption,
    TransitSegment,
    TransitStatus,
    TransitWaypoint,
    validate_candidate_route,
)
from travel_partner.modules.finance.domain.budget import (
    CandidateRouteCostInput,
    CostCategory,
    CostLevel,
    RouteCostLineInput,
    RouteCostRollupResult,
    UnitBasis,
    rollup_candidate_route_cost,
)
from travel_partner.modules.finance.domain.money import (
    CURRENCY_REGISTRY_VERSION,
    FxRateSnapshot,
    Money,
)
from travel_partner.modules.finance.domain.records import StoredFxRateSnapshot
from travel_partner.modules.trips.domain.entities import format_utc_iso


def boundary_to_dict(boundary: BoundaryPoint | None) -> dict[str, Any] | None:
    if boundary is None:
        return None
    return {
        "location_code": boundary.location_code,
        "country_code": boundary.country_code,
        "timezone": boundary.timezone,
    }


def boundary_from_dict(raw: dict[str, Any] | None) -> BoundaryPoint | None:
    if raw is None:
        return None
    return BoundaryPoint(
        location_code=str(raw["location_code"]),
        country_code=str(raw["country_code"]),
        timezone=str(raw["timezone"]),
    )


def transit_options_to_json(options: tuple[TransitOption, ...]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for opt in options:
        result.append(
            {
                "option_id": opt.option_id,
                "mode": opt.mode,
                "label": opt.label,
                "door_to_door_buffer_minutes": opt.door_to_door_buffer_minutes,
                "overnight_kind": opt.overnight_kind,
                "overnight_nights": opt.overnight_nights,
                "included_in_main_ticket": opt.included_in_main_ticket,
                "estimated_minor": (
                    str(opt.estimated_minor) if opt.estimated_minor is not None else None
                ),
                "pricing_basis": opt.pricing_basis,
                "vehicle_capacity": opt.vehicle_capacity,
                "participant_ids": list(opt.participant_ids),
                "segments": [
                    {
                        "segment_id": seg.segment_id,
                        "origin_code": seg.origin_code,
                        "destination_code": seg.destination_code,
                        "mode": seg.mode,
                        "duration_minutes": seg.duration_minutes,
                        "waypoints": [
                            {
                                "waypoint_id": wp.waypoint_id,
                                "city_code": wp.city_code,
                                "country_code": wp.country_code,
                                "layover_minutes": wp.layover_minutes,
                                "transit_hotel_night": wp.transit_hotel_night,
                            }
                            for wp in seg.waypoints
                        ],
                    }
                    for seg in opt.segments
                ],
            }
        )
    return result


def transit_options_from_json(raw_list: list[dict[str, Any]]) -> tuple[TransitOption, ...]:
    options: list[TransitOption] = []
    for raw in raw_list:
        segments: list[TransitSegment] = []
        for raw_seg in raw.get("segments", []):
            waypoints = tuple(
                TransitWaypoint(
                    waypoint_id=str(wp["waypoint_id"]),
                    city_code=str(wp["city_code"]),
                    country_code=str(wp["country_code"]),
                    layover_minutes=int(wp.get("layover_minutes", 0)),
                    transit_hotel_night=bool(wp.get("transit_hotel_night", False)),
                )
                for wp in raw_seg.get("waypoints", [])
            )
            segments.append(
                TransitSegment(
                    segment_id=str(raw_seg["segment_id"]),
                    origin_code=str(raw_seg["origin_code"]),
                    destination_code=str(raw_seg["destination_code"]),
                    mode=str(raw_seg["mode"]),
                    duration_minutes=int(raw_seg["duration_minutes"]),
                    waypoints=waypoints,
                )
            )
        est_raw = raw.get("estimated_minor")
        est_minor = int(est_raw) if est_raw is not None else None
        pb_raw = str(raw.get("pricing_basis", "PER_PERSON"))
        pricing_basis: PricingBasis = "PER_VEHICLE" if pb_raw == "PER_VEHICLE" else "PER_PERSON"
        ok_raw = str(raw.get("overnight_kind", "NONE"))
        overnight_kind: OvernightKind = (
            "ON_TRANSPORT"
            if ok_raw == "ON_TRANSPORT"
            else ("TRANSIT_LODGING" if ok_raw == "TRANSIT_LODGING" else "NONE")
        )
        vc_raw = raw.get("vehicle_capacity")
        options.append(
            TransitOption(
                option_id=str(raw["option_id"]),
                label=str(raw["label"]),
                mode=str(raw["mode"]),
                segments=tuple(segments),
                door_to_door_buffer_minutes=int(raw.get("door_to_door_buffer_minutes", 0)),
                overnight_kind=overnight_kind,
                overnight_nights=int(raw.get("overnight_nights", 0)),
                included_in_main_ticket=bool(raw.get("included_in_main_ticket", False)),
                estimated_minor=est_minor,
                pricing_basis=pricing_basis,
                vehicle_capacity=int(vc_raw) if vc_raw is not None else None,
                participant_ids=tuple(str(pid) for pid in raw.get("participant_ids", [])),
            )
        )
    return tuple(options)


def displaced_transits_to_json(
    items: tuple[DisplacedCandidateTransit, ...],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for entry in items:
        tr = entry.original_transit
        result.append(
            {
                "entry_id": entry.entry_id,
                "original_from_city_code": entry.original_from_city_code,
                "original_to_city_code": entry.original_to_city_code,
                "reason": entry.reason,
                "original_transit": {
                    "transit_id": tr.transit_id,
                    "from_stop_id": tr.from_stop_id,
                    "to_stop_id": tr.to_stop_id,
                    "status": tr.status,
                    "options": transit_options_to_json(tr.options),
                    "selected_option_id": tr.selected_option_id,
                    "estimated_minor": (
                        str(tr.estimated_minor) if tr.estimated_minor is not None else None
                    ),
                    "estimated_duration_minutes": tr.estimated_duration_minutes,
                    "overnight_kind": tr.overnight_kind,
                    "overnight_nights": tr.overnight_nights,
                    "included_in_main_ticket": tr.included_in_main_ticket,
                },
            }
        )
    return result


def displaced_transits_from_json(
    raw_list: list[dict[str, Any]],
) -> tuple[DisplacedCandidateTransit, ...]:
    result: list[DisplacedCandidateTransit] = []
    for raw in raw_list:
        tr_raw = raw["original_transit"]
        status_raw = str(tr_raw.get("status", "UNSPECIFIED"))
        status_val: TransitStatus = "SPECIFIED" if status_raw == "SPECIFIED" else "UNSPECIFIED"
        ok_raw = str(tr_raw.get("overnight_kind", "NONE"))
        ok_val: OvernightKind = (
            "ON_TRANSPORT"
            if ok_raw == "ON_TRANSPORT"
            else ("TRANSIT_LODGING" if ok_raw == "TRANSIT_LODGING" else "NONE")
        )
        est_raw = tr_raw.get("estimated_minor")
        dur_raw = tr_raw.get("estimated_duration_minutes")
        result.append(
            DisplacedCandidateTransit(
                entry_id=str(raw["entry_id"]),
                original_transit=CandidateTransit(
                    transit_id=str(tr_raw["transit_id"]),
                    from_stop_id=str(tr_raw["from_stop_id"]),
                    to_stop_id=str(tr_raw["to_stop_id"]),
                    status=status_val,
                    options=transit_options_from_json(list(tr_raw.get("options", []))),
                    selected_option_id=(
                        str(tr_raw["selected_option_id"])
                        if tr_raw.get("selected_option_id") is not None
                        else None
                    ),
                    estimated_minor=int(est_raw) if est_raw is not None else None,
                    estimated_duration_minutes=int(dur_raw) if dur_raw is not None else None,
                    overnight_kind=ok_val,
                    overnight_nights=int(tr_raw.get("overnight_nights", 0)),
                    included_in_main_ticket=bool(tr_raw.get("included_in_main_ticket", False)),
                ),
                original_from_city_code=str(raw["original_from_city_code"]),
                original_to_city_code=str(raw["original_to_city_code"]),
                reason=str(raw.get("reason", "DISPLACED_BY_STRUCTURE_CHANGE")),
            )
        )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class StoredCandidateStop:
    id: UUID
    route_id: UUID
    stop_key: str
    position: int
    city_code: str
    country_code: str
    timezone: str
    nights: int
    estimated_minor: int | None
    overlap_lodging_minor: int
    spend_tier: str | None
    notes: str

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "stop_key": self.stop_key,
            "position": self.position,
            "city_code": self.city_code,
            "country_code": self.country_code,
            "timezone": self.timezone,
            "nights": self.nights,
            "estimated_minor": (
                str(self.estimated_minor) if self.estimated_minor is not None else None
            ),
            "overlap_lodging_minor": str(self.overlap_lodging_minor),
            "spend_tier": self.spend_tier,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class StoredCandidateTransit:
    id: UUID
    route_id: UUID
    transit_key: str
    position: int
    from_stop_key: str
    to_stop_key: str
    status: TransitStatus
    options: tuple[TransitOption, ...]
    selected_option_id: str | None
    estimated_minor: int | None
    estimated_duration_minutes: int | None
    overnight_kind: OvernightKind
    overnight_nights: int
    included_in_main_ticket: bool

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "transit_key": self.transit_key,
            "position": self.position,
            "from_stop_key": self.from_stop_key,
            "to_stop_key": self.to_stop_key,
            "status": self.status,
            "options": transit_options_to_json(self.options),
            "selected_option_id": self.selected_option_id,
            "estimated_minor": (
                str(self.estimated_minor) if self.estimated_minor is not None else None
            ),
            "estimated_duration_minutes": self.estimated_duration_minutes,
            "overnight_kind": self.overnight_kind,
            "overnight_nights": self.overnight_nights,
            "included_in_main_ticket": self.included_in_main_ticket,
        }


@dataclass(frozen=True, slots=True)
class StoredCandidateDayTrip:
    id: UUID
    route_id: UUID
    day_trip_key: str
    base_stop_key: str
    city_code: str
    country_code: str
    estimated_minor: int | None
    notes: str

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "day_trip_key": self.day_trip_key,
            "base_stop_key": self.base_stop_key,
            "city_code": self.city_code,
            "country_code": self.country_code,
            "estimated_minor": (
                str(self.estimated_minor) if self.estimated_minor is not None else None
            ),
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class StoredRouteCostLine:
    id: UUID
    route_id: UUID
    line_key: str
    level: CostLevel
    source_ref_id: str
    category: CostCategory
    unit_basis: UnitBasis
    unit_amount_minor: int
    unit_currency: str
    currency_registry_version: str
    fx_snapshot_id: UUID
    fx_snapshot: StoredFxRateSnapshot
    days_applied: int
    nights_applied: int
    room_capacity: int
    vehicle_capacity: int
    trips_count: int
    included_in_main_ticket: bool
    country_code: str | None
    is_reentry_surcharge: bool
    notes: str

    def to_domain_input(self) -> RouteCostLineInput:
        return RouteCostLineInput(
            line_id=self.line_key,
            level=self.level,
            source_ref_id=self.source_ref_id,
            category=self.category,
            unit_basis=self.unit_basis,
            unit_amount=Money(
                amount_minor=self.unit_amount_minor,
                currency=self.unit_currency,
                currency_registry_version=self.currency_registry_version,
            ),
            fx_snapshot=self.fx_snapshot.to_domain(),
            days_applied=self.days_applied,
            nights_applied=self.nights_applied,
            room_capacity=self.room_capacity,
            vehicle_capacity=self.vehicle_capacity,
            trips_count=self.trips_count,
            included_in_main_ticket=self.included_in_main_ticket,
            country_code=self.country_code,
            is_reentry_surcharge=self.is_reentry_surcharge,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "line_key": self.line_key,
            "level": self.level,
            "source_ref_id": self.source_ref_id,
            "category": self.category,
            "unit_basis": self.unit_basis,
            "unit_amount_minor": str(self.unit_amount_minor),
            "unit_currency": self.unit_currency,
            "currency_registry_version": self.currency_registry_version,
            "fx_snapshot_id": str(self.fx_snapshot_id),
            "fx_snapshot": self.fx_snapshot.to_sync_dto(),
            "days_applied": self.days_applied,
            "nights_applied": self.nights_applied,
            "room_capacity": self.room_capacity,
            "vehicle_capacity": self.vehicle_capacity,
            "trips_count": self.trips_count,
            "included_in_main_ticket": self.included_in_main_ticket,
            "country_code": self.country_code,
            "is_reentry_surcharge": self.is_reentry_surcharge,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class StoredCandidateRoute:
    """Persisted Exploring CandidateRoute aggregate root with normalized children."""

    id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    title: str
    notes: str
    is_anchor: bool
    total_days: int
    expected_travelers: int
    start_boundary: BoundaryPoint | None
    end_boundary: BoundaryPoint | None
    day_budget_contexts: tuple[tuple[int, str], ...]
    displaced_transits: tuple[DisplacedCandidateTransit, ...]
    source_plan_revision_id: str | None
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    main_stops: tuple[StoredCandidateStop, ...] = ()
    transits: tuple[StoredCandidateTransit, ...] = ()
    day_trips: tuple[StoredCandidateDayTrip, ...] = ()
    cost_lines: tuple[StoredRouteCostLine, ...] = ()

    def explicit_covered_scopes(self) -> tuple[set[str], set[str], set[str], set[str]]:
        """Return (stops, overlaps, transits, day_trips) explicitly covered by cost_lines."""
        covered_stops: set[str] = set()
        covered_overlaps: set[str] = set()
        covered_transits: set[str] = set()
        covered_day_trips: set[str] = set()
        for line in self.cost_lines:
            if line.level == "DESTINATION_MAIN_STOP":
                if line.category == "OVERLAP_LODGING":
                    covered_overlaps.add(line.source_ref_id)
                else:
                    covered_stops.add(line.source_ref_id)
            elif line.level == "INTERNAL_TRANSIT":
                covered_transits.add(line.source_ref_id)
            elif line.level == "DESTINATION_DAY_TRIP":
                covered_day_trips.add(line.source_ref_id)
        return covered_stops, covered_overlaps, covered_transits, covered_day_trips

    def to_cost_input(self, *, trip_currency: str) -> CandidateRouteCostInput:
        """Build 4-level CandidateRouteCostInput preserving uncovered aggregate estimates."""
        ordered_lines = sorted(self.cost_lines, key=lambda line: line.line_key)
        lines: list[RouteCostLineInput] = [line.to_domain_input() for line in ordered_lines]
        used_ids: set[str] = {line.line_key for line in ordered_lines}

        def _alloc_synth_id(base: str) -> str:
            candidate = base
            suffix = 1
            while candidate in used_ids:
                suffix += 1
                candidate = f"{base}-{suffix}"
            used_ids.add(candidate)
            return candidate

        covered_stops, covered_overlaps, covered_transits, covered_day_trips = (
            self.explicit_covered_scopes()
        )
        identity_fx = FxRateSnapshot.identity(
            trip_currency,
            observed_at_utc=format_utc_iso(self.updated_at),
            snapshot_id=f"fx-identity-{trip_currency.lower()}",
        )
        for stop in sorted(self.main_stops, key=lambda s: s.position):
            if stop.estimated_minor is not None and stop.stop_key not in covered_stops:
                lines.append(
                    RouteCostLineInput(
                        line_id=_alloc_synth_id(f"__agg_stop_{stop.stop_key}"),
                        level="DESTINATION_MAIN_STOP",
                        source_ref_id=stop.stop_key,
                        category="LODGING",
                        unit_basis="GROUP_FLAT",
                        unit_amount=Money(
                            amount_minor=stop.estimated_minor,
                            currency=trip_currency,
                            currency_registry_version=CURRENCY_REGISTRY_VERSION,
                        ),
                        fx_snapshot=identity_fx,
                    )
                )
            if stop.overlap_lodging_minor > 0 and stop.stop_key not in covered_overlaps:
                lines.append(
                    RouteCostLineInput(
                        line_id=_alloc_synth_id(f"__agg_overlap_{stop.stop_key}"),
                        level="DESTINATION_MAIN_STOP",
                        source_ref_id=stop.stop_key,
                        category="OVERLAP_LODGING",
                        unit_basis="GROUP_FLAT",
                        unit_amount=Money(
                            amount_minor=stop.overlap_lodging_minor,
                            currency=trip_currency,
                            currency_registry_version=CURRENCY_REGISTRY_VERSION,
                        ),
                        fx_snapshot=identity_fx,
                    )
                )
        for tr in sorted(self.transits, key=lambda t: t.position):
            if (
                tr.estimated_minor is not None or tr.included_in_main_ticket
            ) and tr.transit_key not in covered_transits:
                lines.append(
                    RouteCostLineInput(
                        line_id=_alloc_synth_id(f"__agg_transit_{tr.transit_key}"),
                        level="INTERNAL_TRANSIT",
                        source_ref_id=tr.transit_key,
                        category="INTER_LEG_TRANSIT",
                        unit_basis="GROUP_FLAT",
                        unit_amount=Money(
                            amount_minor=0
                            if tr.included_in_main_ticket
                            else (tr.estimated_minor or 0),
                            currency=trip_currency,
                            currency_registry_version=CURRENCY_REGISTRY_VERSION,
                        ),
                        fx_snapshot=identity_fx,
                        included_in_main_ticket=tr.included_in_main_ticket,
                    )
                )
        for dt in sorted(self.day_trips, key=lambda d: d.day_trip_key):
            if dt.estimated_minor is not None and dt.day_trip_key not in covered_day_trips:
                lines.append(
                    RouteCostLineInput(
                        line_id=_alloc_synth_id(f"__agg_daytrip_{dt.day_trip_key}"),
                        level="DESTINATION_DAY_TRIP",
                        source_ref_id=dt.day_trip_key,
                        category="SIGHTSEEING",
                        unit_basis="GROUP_FLAT",
                        unit_amount=Money(
                            amount_minor=dt.estimated_minor,
                            currency=trip_currency,
                            currency_registry_version=CURRENCY_REGISTRY_VERSION,
                        ),
                        fx_snapshot=identity_fx,
                    )
                )
        return CandidateRouteCostInput(
            route_id=str(self.id),
            trip_currency=trip_currency,
            travelers=self.expected_travelers,
            total_days=self.total_days,
            lines=tuple(lines),
        )

    def rollup_cost(self, *, trip_currency: str) -> RouteCostRollupResult:
        return rollup_candidate_route_cost(self.to_cost_input(trip_currency=trip_currency))

    def to_domain(self, *, trip_currency: str | None = None) -> CandidateRoute:
        """Convert to CandidateRoute domain aggregate, honoring explicit cost-line overrides."""
        stop_line_totals: dict[str, int] = {}
        transit_line_totals: dict[str, int] = {}
        transit_line_included: set[str] = set()
        day_trip_line_totals: dict[str, int] = {}

        if self.cost_lines and trip_currency is not None:
            ordered_lines = sorted(self.cost_lines, key=lambda line: line.line_key)
            explicit_rollup = rollup_candidate_route_cost(
                CandidateRouteCostInput(
                    route_id=str(self.id),
                    trip_currency=trip_currency,
                    travelers=self.expected_travelers,
                    total_days=self.total_days,
                    lines=tuple(line.to_domain_input() for line in ordered_lines),
                )
            )
            for rolled in explicit_rollup.lines:
                if rolled.level == "DESTINATION_MAIN_STOP" and rolled.category != "OVERLAP_LODGING":
                    stop_line_totals[rolled.source_ref_id] = (
                        stop_line_totals.get(rolled.source_ref_id, 0)
                        + rolled.converted_trip_total.amount_minor
                    )
                elif rolled.level == "INTERNAL_TRANSIT":
                    if rolled.included_in_main_ticket:
                        transit_line_included.add(rolled.source_ref_id)
                    else:
                        transit_line_totals[rolled.source_ref_id] = (
                            transit_line_totals.get(rolled.source_ref_id, 0)
                            + rolled.converted_trip_total.amount_minor
                        )
                elif rolled.level == "DESTINATION_DAY_TRIP":
                    day_trip_line_totals[rolled.source_ref_id] = (
                        day_trip_line_totals.get(rolled.source_ref_id, 0)
                        + rolled.converted_trip_total.amount_minor
                    )

        ordered_stops = sorted(self.main_stops, key=lambda s: s.position)
        ordered_transits = sorted(self.transits, key=lambda t: t.position)
        ordered_dts = sorted(self.day_trips, key=lambda d: d.day_trip_key)

        return CandidateRoute(
            route_id=str(self.id),
            route_revision=self.version,
            total_days=self.total_days,
            expected_travelers=self.expected_travelers,
            main_stops=tuple(
                CandidateMainStop(
                    stop_id=s.stop_key,
                    city_code=s.city_code,
                    country_code=s.country_code,
                    timezone=s.timezone,
                    nights=s.nights,
                    estimated_minor=stop_line_totals.get(s.stop_key, s.estimated_minor),
                    overlap_lodging_minor=s.overlap_lodging_minor,
                )
                for s in ordered_stops
            ),
            transits=tuple(
                CandidateTransit(
                    transit_id=t.transit_key,
                    from_stop_id=t.from_stop_key,
                    to_stop_id=t.to_stop_key,
                    status=t.status,
                    options=t.options,
                    selected_option_id=t.selected_option_id,
                    estimated_minor=(
                        0
                        if t.transit_key in transit_line_included
                        else transit_line_totals.get(t.transit_key, t.estimated_minor)
                    ),
                    estimated_duration_minutes=t.estimated_duration_minutes,
                    overnight_kind=t.overnight_kind,
                    overnight_nights=t.overnight_nights,
                    included_in_main_ticket=(
                        t.transit_key in transit_line_included
                        if (
                            t.transit_key in transit_line_included
                            or t.transit_key in transit_line_totals
                        )
                        else t.included_in_main_ticket
                    ),
                )
                for t in ordered_transits
            ),
            day_trips=tuple(
                CandidateDayTrip(
                    day_trip_id=d.day_trip_key,
                    base_stop_id=d.base_stop_key,
                    city_code=d.city_code,
                    country_code=d.country_code,
                    estimated_minor=day_trip_line_totals.get(d.day_trip_key, d.estimated_minor),
                    notes=d.notes,
                )
                for d in ordered_dts
            ),
            day_budget_contexts=tuple(sorted(self.day_budget_contexts)),
            start_boundary=self.start_boundary,
            end_boundary=self.end_boundary,
            source_plan_revision_id=self.source_plan_revision_id,
            displaced_transits_needs_review=self.displaced_transits,
        )

    def validate(self, *, trip_currency: str | None = None) -> CandidateRouteValidation:
        return validate_candidate_route(self.to_domain(trip_currency=trip_currency))

    def to_sync_dto(self) -> dict[str, Any]:
        ordered_stops = sorted(self.main_stops, key=lambda s: s.position)
        ordered_transits = sorted(self.transits, key=lambda t: t.position)
        ordered_dts = sorted(self.day_trips, key=lambda d: d.day_trip_key)
        ordered_lines = sorted(self.cost_lines, key=lambda line: line.line_key)
        return {
            "id": str(self.id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "title": self.title,
            "notes": self.notes,
            "is_anchor": self.is_anchor,
            "total_days": self.total_days,
            "expected_travelers": self.expected_travelers,
            "start_boundary": boundary_to_dict(self.start_boundary),
            "end_boundary": boundary_to_dict(self.end_boundary),
            "day_budget_contexts": [[d, sid] for d, sid in sorted(self.day_budget_contexts)],
            "displaced_transits_needs_review": displaced_transits_to_json(self.displaced_transits),
            "source_plan_revision_id": self.source_plan_revision_id,
            "main_stops": [s.to_sync_dto() for s in ordered_stops],
            "transits": [t.to_sync_dto() for t in ordered_transits],
            "day_trips": [d.to_sync_dto() for d in ordered_dts],
            "cost_lines": [line.to_sync_dto() for line in ordered_lines],
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        if self.deleted_at is None:
            raise ValueError("Cannot serialize an active candidate route as a tombstone.")
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "version": self.version,
            "deleted_at": format_utc_iso(self.deleted_at),
            "updated_at": format_utc_iso(self.updated_at),
        }
