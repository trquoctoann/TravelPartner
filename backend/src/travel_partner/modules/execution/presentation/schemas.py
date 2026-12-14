from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from travel_partner.modules.execution.application.service import (
    TripChecklistReadResult,
    TripTodayReadResult,
)


class TripChecklistResponse(BaseModel):
    """Active manual Solo Checklist items for an owned Trip."""

    trip_id: UUID
    scope_id: str
    items: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: TripChecklistReadResult) -> TripChecklistResponse:
        return cls(
            trip_id=result.trip.id,
            scope_id=result.trip.scope_id,
            items=[it.to_sync_dto() for it in result.items],
        )


class TripTodayResponse(BaseModel):
    """Read-only Today projection with UTC-ordered items, leg context, and effective state."""

    trip_id: UUID
    plan_id: UUID | None = None
    scope_id: str
    stored_trip_state: str
    effective_trip_state: str
    evaluated_at_utc: datetime
    device_timezone: str
    tzdb_version: str
    active_leg: dict[str, Any] | None = None
    ordered_items: list[dict[str, Any]]
    timezone_dividers: list[dict[str, Any]]

    @classmethod
    def from_result(cls, result: TripTodayReadResult) -> TripTodayResponse:
        return cls(
            trip_id=result.trip.id,
            plan_id=result.plan.id if result.plan is not None else None,
            scope_id=result.trip.scope_id,
            stored_trip_state=result.stored_trip_state,
            effective_trip_state=result.effective_trip_state,
            evaluated_at_utc=result.evaluated_at_utc,
            device_timezone=result.device_timezone,
            tzdb_version=result.tzdb_version,
            active_leg=result.active_leg,
            ordered_items=list(result.ordered_items),
            timezone_dividers=list(result.timezone_dividers),
        )
