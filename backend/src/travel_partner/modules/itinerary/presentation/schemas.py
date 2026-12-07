from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from travel_partner.modules.itinerary.application.service import TripPlanReadResult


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
            source_candidate_route_id=plan.source_candidate_route_id,
            legs=dto["legs"],
            inter_leg_transits=dto["inter_leg_transits"],
            boundary_transits=dto["boundary_transits"],
            day_trips=dto["day_trips"],
            needs_review=dto["needs_review"],
            created_at=plan.created_at,
            updated_at=plan.updated_at,
        )
