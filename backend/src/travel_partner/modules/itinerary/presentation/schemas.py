from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from travel_partner.modules.itinerary.application.service import (
    PlanDateMaterializationPreviewResult,
    PlanStructurePreviewResult,
    TripPlanReadResult,
)


class TripPlanResponse(BaseModel):
    """Active Planning/Active TripPlan with legs, N-1 transits, boundaries, and Needs Review."""

    id: UUID
    trip_id: UUID
    scope_id: str
    trip_state: str
    plan_revision: int
    plan_revision_id: str
    rule_set_version: str
    total_days: int
    expected_travelers: int
    start_boundary: dict[str, Any] | None = None
    end_boundary: dict[str, Any] | None = None
    day_budget_contexts: list[list[Any]]
    wishlist_place_ids: list[str]
    bookings: list[dict[str, Any]]
    schedule_items: list[dict[str, Any]]
    materialized_events: list[dict[str, Any]] = Field(default_factory=list)
    source_candidate_route_id: UUID | None = None
    legs: list[dict[str, Any]]
    inter_leg_transits: list[dict[str, Any]]
    boundary_transits: list[dict[str, Any]]
    day_trips: list[dict[str, Any]]
    needs_review: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_result(cls, result: TripPlanReadResult) -> TripPlanResponse:
        plan = result.plan
        dto = plan.to_sync_dto()
        return cls(
            id=plan.id,
            trip_id=plan.trip_id,
            scope_id=plan.scope_id,
            trip_state=result.trip.status.value,
            plan_revision=plan.plan_revision,
            plan_revision_id=plan.plan_revision_id,
            rule_set_version=plan.rule_set_version,
            total_days=plan.total_days,
            expected_travelers=plan.expected_travelers,
            start_boundary=dto["start_boundary"],
            end_boundary=dto["end_boundary"],
            day_budget_contexts=dto["day_budget_contexts"],
            wishlist_place_ids=dto["wishlist_place_ids"],
            bookings=dto["bookings"],
            schedule_items=dto["schedule_items"],
            materialized_events=dto["materialized_events"],
            source_candidate_route_id=plan.source_candidate_route_id,
            legs=dto["legs"],
            inter_leg_transits=dto["inter_leg_transits"],
            boundary_transits=dto["boundary_transits"],
            day_trips=dto["day_trips"],
            needs_review=dto["needs_review"],
            created_at=plan.created_at,
            updated_at=plan.updated_at,
        )


class PreviewPlanStructureRequest(BaseModel):
    """Strict Phase-1 structural preview request for Planning/Active TripPlans."""

    model_config = ConfigDict(extra="forbid")

    command: dict[str, Any] = Field(
        description=(
            "Typed TripPlan StructureCommand (InsertTripLeg, RemoveTripLeg, MoveTripLeg, "
            "AddDayTrip, ScheduleDayTrip, RemoveDayTrip, PromoteDayTripToTripLeg, "
            "DemoteTripLegToDayTrip, ApplyScheduleProposal, or FullDaySwap)."
        )
    )


class StructureImpactPreviewResponse(BaseModel):
    """Non-mutating Phase-1 impact preview for a TripPlan structural command."""

    command_type: str
    plan_id: UUID
    base_plan_revision: int
    rule_set_version: str
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    can_proceed_with_decisions: bool
    resulting_leg_count: int
    resulting_total_days: int
    blocking_reasons: list[str]
    affected_hard_booking_ids: list[str]
    affected_hard_booking_item_ids: list[str]
    affected_soft_booking_ids: list[str]
    broken_transits_with_data_ids: list[str]
    reusable_broken_transit_ids: list[str]
    orphaned_day_trip_ids: list[str]
    unscheduled_item_ids: list[str]
    preserved_hard_booking_ids_on_original_slot: list[str]
    red_conflict_item_ids: list[str]
    adjacent_merge_pairs: list[list[str]]
    boundaries_changed: list[str]
    visa_reentry_warnings: list[str]
    budget_forecast_revision_needed: bool

    @classmethod
    def from_result(cls, result: PlanStructurePreviewResult) -> StructureImpactPreviewResponse:
        return cls.model_validate(result.serialized)


class PreviewMaterializeDatesRequest(BaseModel):
    """Strict Phase-1 preview request for RELATIVE_DAY -> real calendar date materialization."""

    model_config = ConfigDict(extra="forbid")

    trip_start_date: str = Field(
        min_length=10,
        max_length=10,
        description="ISO calendar start date (YYYY-MM-DD) for Day 1 of the TripPlan.",
    )
    resolutions: dict[str, dict[str, str]] | None = Field(
        default=None,
        description=(
            "Optional DST resolution choices keyed by item_id "
            "({ambiguous_policy: REJECT|EARLIER|LATER, "
            "nonexistent_policy: REJECT|NEXT_VALID|SHIFT_FORWARD})."
        ),
    )


class MaterializationPreviewResponse(BaseModel):
    """Non-mutating Phase-1 TIME-01 date materialization preview with DST diagnostics."""

    plan_id: UUID
    base_plan_revision: int
    trip_start_date: str
    trip_end_date: str
    tzdb_version: str
    rule_set_version: str
    preview_hash: str
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    can_apply_directly: bool
    items: list[dict[str, Any]]
    out_of_range_item_ids: list[str]
    unresolved_dst_item_ids: list[str]
    hard_booking_conflict_ids: list[str]

    @classmethod
    def from_result(
        cls, result: PlanDateMaterializationPreviewResult
    ) -> MaterializationPreviewResponse:
        return cls.model_validate(result.serialized)
