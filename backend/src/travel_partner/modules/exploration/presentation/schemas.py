from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from travel_partner.modules.exploration.application.service import (
    CandidateRouteComparisonResult,
    CandidateRouteListResult,
    CandidateRouteStructurePreviewResult,
)
from travel_partner.modules.finance.domain.money import Money


def _dec(amount_minor: int, currency: str) -> str:
    return Money(amount_minor=amount_minor, currency=currency).to_decimal_str()


class RouteValidationSummaryResponse(BaseModel):
    is_structurally_valid: bool
    is_complete_for_standard_finalize: bool
    estimate_status: Literal["COMPLETE", "INCOMPLETE_ESTIMATE"]
    structural_errors: list[str]
    completeness_issues: list[str]
    distinct_countries: list[str]
    country_reentry_warnings: list[str]


class RouteCostBreakdownResponse(BaseModel):
    trip_currency: str
    destination_total_minor: str
    destination_total_amount: str
    internal_transit_total_minor: str
    internal_transit_total_amount: str
    country_visa_total_minor: str
    country_visa_total_amount: str
    trip_level_total_minor: str
    trip_level_total_amount: str
    group_total_minor: str
    group_total_amount: str
    per_person_minor: str
    per_person_amount: str
    per_person_per_day_minor: str
    per_person_per_day_amount: str
    included_in_main_ticket_line_ids: list[str]


class CandidateRouteResponse(BaseModel):
    """Full Exploring CandidateRoute with validation status and 4-level cost rollup."""

    id: UUID
    trip_id: UUID
    scope_id: str
    title: str
    notes: str
    is_anchor: bool
    total_days: int
    expected_travelers: int
    start_boundary: dict[str, Any] | None = None
    end_boundary: dict[str, Any] | None = None
    day_budget_contexts: list[list[Any]]
    displaced_transits_needs_review: list[dict[str, Any]]
    source_plan_revision_id: str | None = None
    main_stops: list[dict[str, Any]]
    transits: list[dict[str, Any]]
    day_trips: list[dict[str, Any]]
    cost_lines: list[dict[str, Any]]
    version: int
    created_at: datetime
    updated_at: datetime
    validation: RouteValidationSummaryResponse
    cost_rollup: RouteCostBreakdownResponse


class CandidateRouteListResponse(BaseModel):
    trip_id: UUID
    trip_currency: str
    currency_registry_version: str
    items: list[CandidateRouteResponse]

    @classmethod
    def from_result(cls, result: CandidateRouteListResult) -> CandidateRouteListResponse:
        ccy = result.trip.base_currency
        out_items: list[CandidateRouteResponse] = []
        for entry in result.items:
            dto = entry.route.to_sync_dto()
            r = entry.rollup
            v = entry.validation
            out_items.append(
                CandidateRouteResponse(
                    id=entry.route.id,
                    trip_id=entry.route.trip_id,
                    scope_id=entry.route.scope_id,
                    title=entry.route.title,
                    notes=entry.route.notes,
                    is_anchor=entry.route.is_anchor,
                    total_days=entry.route.total_days,
                    expected_travelers=entry.route.expected_travelers,
                    start_boundary=dto["start_boundary"],
                    end_boundary=dto["end_boundary"],
                    day_budget_contexts=dto["day_budget_contexts"],
                    displaced_transits_needs_review=dto["displaced_transits_needs_review"],
                    source_plan_revision_id=entry.route.source_plan_revision_id,
                    main_stops=dto["main_stops"],
                    transits=dto["transits"],
                    day_trips=dto["day_trips"],
                    cost_lines=dto["cost_lines"],
                    version=entry.route.version,
                    created_at=entry.route.created_at,
                    updated_at=entry.route.updated_at,
                    validation=RouteValidationSummaryResponse(
                        is_structurally_valid=v.is_structurally_valid,
                        is_complete_for_standard_finalize=v.is_complete_for_standard_finalize,
                        estimate_status=v.estimate_status,
                        structural_errors=list(v.structural_errors),
                        completeness_issues=list(v.completeness_issues),
                        distinct_countries=list(v.distinct_countries),
                        country_reentry_warnings=list(v.country_reentry_warnings),
                    ),
                    cost_rollup=RouteCostBreakdownResponse(
                        trip_currency=ccy,
                        destination_total_minor=str(r.destination_total_minor),
                        destination_total_amount=_dec(r.destination_total_minor, ccy),
                        internal_transit_total_minor=str(r.internal_transit_total_minor),
                        internal_transit_total_amount=_dec(r.internal_transit_total_minor, ccy),
                        country_visa_total_minor=str(r.country_visa_total_minor),
                        country_visa_total_amount=_dec(r.country_visa_total_minor, ccy),
                        trip_level_total_minor=str(r.trip_level_total_minor),
                        trip_level_total_amount=_dec(r.trip_level_total_minor, ccy),
                        group_total_minor=str(r.group_total_minor),
                        group_total_amount=_dec(r.group_total_minor, ccy),
                        per_person_minor=str(r.per_person_minor),
                        per_person_amount=_dec(r.per_person_minor, ccy),
                        per_person_per_day_minor=str(r.per_person_per_day_minor),
                        per_person_per_day_amount=_dec(r.per_person_per_day_minor, ccy),
                        included_in_main_ticket_line_ids=list(r.included_in_main_ticket_line_ids),
                    ),
                )
            )
        return cls(
            trip_id=result.trip.id,
            trip_currency=ccy,
            currency_registry_version=result.trip.currency_registry_version,
            items=out_items,
        )


class CandidateRouteComparisonEntryResponse(BaseModel):
    route_id: UUID
    title: str
    is_anchor: bool
    total_days: int
    expected_travelers: int
    estimate_status: Literal["COMPLETE", "INCOMPLETE_ESTIMATE"]
    is_complete_for_standard_finalize: bool
    completeness_issues: list[str]
    distinct_countries: list[str]
    country_reentry_warnings: list[str]
    fx_observed_dates_utc: list[str]
    group_total_minor: str
    group_total_amount: str
    per_person_minor: str
    per_person_amount: str
    per_person_per_day_minor: str
    per_person_per_day_amount: str
    delta_vs_anchor_group_minor: str
    delta_vs_anchor_group_amount: str
    delta_vs_anchor_per_person_minor: str
    delta_vs_anchor_per_person_amount: str
    delta_vs_anchor_per_person_per_day_minor: str
    delta_vs_anchor_per_person_per_day_amount: str
    breakdown: RouteCostBreakdownResponse


class CandidateRouteComparisonResponse(BaseModel):
    """Side-by-side CandidateRoute Comparison Matrix vs Anchor."""

    trip_id: UUID
    trip_currency: str
    currency_registry_version: str
    anchor_route_id: UUID | None = Field(
        default=None,
        description="Anchor CandidateRoute UUID used as the comparison baseline.",
    )
    entries: list[CandidateRouteComparisonEntryResponse]

    @classmethod
    def from_result(
        cls, result: CandidateRouteComparisonResult
    ) -> CandidateRouteComparisonResponse:
        ccy = result.trip.base_currency
        entries: list[CandidateRouteComparisonEntryResponse] = []
        for row in result.entries:
            c = row.comparison
            r = c.rollup
            v = row.validation
            entries.append(
                CandidateRouteComparisonEntryResponse(
                    route_id=row.route.id,
                    title=row.route.title,
                    is_anchor=c.is_anchor,
                    total_days=row.route.total_days,
                    expected_travelers=row.route.expected_travelers,
                    estimate_status=v.estimate_status,
                    is_complete_for_standard_finalize=v.is_complete_for_standard_finalize,
                    completeness_issues=list(v.completeness_issues),
                    distinct_countries=list(v.distinct_countries),
                    country_reentry_warnings=list(v.country_reentry_warnings),
                    fx_observed_dates_utc=list(row.fx_observed_dates_utc),
                    group_total_minor=str(c.group_total_minor),
                    group_total_amount=_dec(c.group_total_minor, ccy),
                    per_person_minor=str(c.per_person_minor),
                    per_person_amount=_dec(c.per_person_minor, ccy),
                    per_person_per_day_minor=str(c.per_person_per_day_minor),
                    per_person_per_day_amount=_dec(c.per_person_per_day_minor, ccy),
                    delta_vs_anchor_group_minor=str(c.delta_vs_anchor_group_minor),
                    delta_vs_anchor_group_amount=_dec(c.delta_vs_anchor_group_minor, ccy),
                    delta_vs_anchor_per_person_minor=str(c.delta_vs_anchor_per_person_minor),
                    delta_vs_anchor_per_person_amount=_dec(c.delta_vs_anchor_per_person_minor, ccy),
                    delta_vs_anchor_per_person_per_day_minor=str(
                        c.delta_vs_anchor_per_person_per_day_minor
                    ),
                    delta_vs_anchor_per_person_per_day_amount=_dec(
                        c.delta_vs_anchor_per_person_per_day_minor, ccy
                    ),
                    breakdown=RouteCostBreakdownResponse(
                        trip_currency=ccy,
                        destination_total_minor=str(r.destination_total_minor),
                        destination_total_amount=_dec(r.destination_total_minor, ccy),
                        internal_transit_total_minor=str(r.internal_transit_total_minor),
                        internal_transit_total_amount=_dec(r.internal_transit_total_minor, ccy),
                        country_visa_total_minor=str(r.country_visa_total_minor),
                        country_visa_total_amount=_dec(r.country_visa_total_minor, ccy),
                        trip_level_total_minor=str(r.trip_level_total_minor),
                        trip_level_total_amount=_dec(r.trip_level_total_minor, ccy),
                        group_total_minor=str(r.group_total_minor),
                        group_total_amount=_dec(r.group_total_minor, ccy),
                        per_person_minor=str(r.per_person_minor),
                        per_person_amount=_dec(r.per_person_minor, ccy),
                        per_person_per_day_minor=str(r.per_person_per_day_minor),
                        per_person_per_day_amount=_dec(r.per_person_per_day_minor, ccy),
                        included_in_main_ticket_line_ids=list(r.included_in_main_ticket_line_ids),
                    ),
                )
            )
        return cls(
            trip_id=result.trip.id,
            trip_currency=ccy,
            currency_registry_version=result.trip.currency_registry_version,
            anchor_route_id=result.anchor_route_id,
            entries=entries,
        )


class PreviewCandidateRouteStructureRequest(BaseModel):
    """Strict Phase-1 structural preview request for Exploring CandidateRoutes."""

    model_config = ConfigDict(extra="forbid")

    command: dict[str, Any] = Field(
        description=(
            "Typed CandidateStructureCommand object (CandidateInsertStop, CandidateRemoveStop, "
            "CandidateReorderStops, CandidateRemoveDayTrip, or CandidateMergeAdjacentStops)."
        )
    )


class CandidateRouteImpactPreviewResponse(BaseModel):
    """Non-mutating Phase-1 impact preview for an Exploring CandidateRoute structural edit."""

    command_type: str
    route_id: UUID
    base_route_revision: int
    rule_set_version: str
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    can_proceed_with_decisions: bool
    resulting_stop_count: int
    resulting_total_days: int
    blocking_reasons: list[str]
    broken_transits_with_data_ids: list[str]
    reusable_broken_transit_ids: list[str]
    orphaned_day_trip_ids: list[str]
    adjacent_merge_pairs: list[list[str]]
    country_reentry_warnings: list[str]
    resulting_estimate_status: Literal["COMPLETE", "INCOMPLETE_ESTIMATE"]

    @classmethod
    def from_result(
        cls, result: CandidateRouteStructurePreviewResult
    ) -> CandidateRouteImpactPreviewResponse:
        return cls.model_validate(result.serialized)
