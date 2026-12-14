from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from travel_partner.modules.itinerary.application.service import (
    ExecutionPreviewResult,
    PlanDateMaterializationPreviewResult,
    PlanStructurePreviewResult,
    TripBookingsReadResult,
    TripConflictsReadResult,
    TripLodgingsReadResult,
    TripPlanReadResult,
    TripScheduleReadResult,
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


class TripScheduleResponse(BaseModel):
    """Normalized active schedule items and authoritative SourceRevisions."""

    trip_id: UUID
    plan_id: UUID
    scope_id: str
    trip_state: str
    plan_revision: int
    source_revisions: dict[str, Any]
    items: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: TripScheduleReadResult) -> TripScheduleResponse:
        return cls(
            trip_id=result.trip.id,
            plan_id=result.plan.id,
            scope_id=result.plan.scope_id,
            trip_state=result.trip.status.value,
            plan_revision=result.plan.plan_revision,
            source_revisions=result.source_revisions.to_canonical_dict(),
            items=[it.to_sync_dto() for it in result.items],
        )


class TripBookingsResponse(BaseModel):
    """Normalized trip bookings (redacted confirmation refs only) and needs_review entries."""

    trip_id: UUID
    plan_id: UUID
    scope_id: str
    plan_revision: int
    bookings: list[dict[str, Any]]
    needs_review: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: TripBookingsReadResult) -> TripBookingsResponse:
        return cls(
            trip_id=result.trip.id,
            plan_id=result.plan.id,
            scope_id=result.plan.scope_id,
            plan_revision=result.plan.plan_revision,
            bookings=[bk.to_sync_dto() for bk in result.bookings],
            needs_review=[
                nr.to_sync_dto()
                for nr in sorted(result.plan.needs_review, key=lambda x: x.entry_key)
            ],
        )


class TripLodgingsResponse(BaseModel):
    """Normalized active trip lodgings anchored to TripLegs."""

    trip_id: UUID
    plan_id: UUID
    scope_id: str
    plan_revision: int
    lodgings: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: TripLodgingsReadResult) -> TripLodgingsResponse:
        return cls(
            trip_id=result.trip.id,
            plan_id=result.plan.id,
            scope_id=result.plan.scope_id,
            plan_revision=result.plan.plan_revision,
            lodgings=[lg.to_sync_dto() for lg in result.lodgings],
        )


class TripConflictsResponse(BaseModel):
    """Live B1 schedule conflict evaluation over current authoritative DB state."""

    trip_id: UUID
    plan_id: UUID
    plan_revision: int
    source_revisions: dict[str, Any]
    rule_set_version: str
    tzdb_version: str
    ordered_item_ids: list[str]
    red_errors: list[dict[str, Any]]
    yellow_warnings: list[dict[str, Any]]
    dismissed_warnings: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: TripConflictsReadResult) -> TripConflictsResponse:
        ev = result.evaluation.to_canonical_dict()
        return cls(
            trip_id=result.trip.id,
            plan_id=result.plan.id,
            plan_revision=result.plan.plan_revision,
            source_revisions=result.source_revisions.to_canonical_dict(),
            rule_set_version=ev["rule_set_version"],
            tzdb_version=ev["tzdb_version"],
            ordered_item_ids=ev["ordered_item_ids"],
            red_errors=ev["red_errors"],
            yellow_warnings=ev["yellow_warnings"],
            dismissed_warnings=ev["dismissed_warnings"],
            diagnostics=ev["diagnostics"],
        )


class ExecutionPreviewRequest(BaseModel):
    """Strict Phase-1 execution preview request wrapper (`extra='forbid'`)."""

    model_config = ConfigDict(extra="forbid")

    request: dict[str, Any] = Field(description="Typed B1 execution preview request payload.")
    manual_travel_estimates: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional explicit segment travel estimates.",
    )
    manual_place_availabilities: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional explicit place availability snapshots.",
    )
    manual_opening_overrides: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional trip-local place opening overrides.",
    )
    device_timezone: str = Field(
        default="UTC",
        min_length=1,
        max_length=64,
        description="Caller IANA timezone used solely for display validation.",
    )


class RippleShiftPreviewResponse(BaseModel):
    """Non-mutating Phase-1 Ripple Shift preview response."""

    operation: str
    rule_set_version: str
    tzdb_version: str
    trip_id: str
    plan_id: str
    source_revisions: dict[str, Any]
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    is_noop: bool
    can_apply: bool
    blocking_reason_codes: list[str]
    shifted_items: list[dict[str, Any]]
    protected_item_ids: list[str]
    unresolved_dst_item_ids: list[str]
    resulting_conflicts: dict[str, Any]
    proposed_effects: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: ExecutionPreviewResult) -> RippleShiftPreviewResponse:
        return cls.model_validate(result.serialized)


class DisruptionRecoveryPreviewResponse(BaseModel):
    """Non-mutating Phase-1 Disruption Recovery preview response."""

    operation: str
    rule_set_version: str
    tzdb_version: str
    trip_id: str
    plan_id: str
    source_revisions: dict[str, Any]
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    trigger: str
    can_apply: bool
    blocking_reason_codes: list[str]
    protected_item_ids: list[str]
    prioritized_must_go_item_ids: list[str]
    impacted_item_ids: list[str]
    backup_anchor_source: str
    backup_anchor_item_id: str | None = None
    backup_rankings: list[dict[str, Any]]
    suggestions: list[dict[str, Any]]
    unresolved_dst_item_ids: list[str]
    resulting_conflicts: dict[str, Any]
    proposed_effects: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: ExecutionPreviewResult) -> DisruptionRecoveryPreviewResponse:
        return cls.model_validate(result.serialized)


class TransportSwitchPreviewResponse(BaseModel):
    """Non-mutating Phase-1 Live Transport Switch preview response."""

    operation: str
    rule_set_version: str
    tzdb_version: str
    trip_id: str
    plan_id: str
    trip_currency: str
    source_revisions: dict[str, Any]
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    from_item_id: str
    to_item_id: str
    planned_mode: str
    new_mode: str
    planned_duration_minutes: int | None = None
    new_duration_minutes: int | None = None
    duration_delta_minutes: int | None = None
    planned_cost_trip_minor_str: str | None = None
    realtime_quote_trip_minor_str: str | None = None
    new_cost_trip_minor_str: str | None = None
    cost_delta_vs_planned_minor_str: str | None = None
    cost_delta_vs_realtime_quote_minor_str: str | None = None
    combined_ripple_eligible: bool
    requires_hard_booking_detach_confirmation: bool
    can_apply: bool
    blocking_reason_codes: list[str]
    shifted_items: list[dict[str, Any]]
    unresolved_dst_item_ids: list[str]
    resulting_conflicts: dict[str, Any]
    proposed_effects: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: ExecutionPreviewResult) -> TransportSwitchPreviewResponse:
        return cls.model_validate(result.serialized)
