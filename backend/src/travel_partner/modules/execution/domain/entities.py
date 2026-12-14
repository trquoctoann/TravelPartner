"""Pure-Python domain entities and canonical v3 sync DTOs for Solo Checklist items."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from travel_partner.modules.trips.domain.entities import format_utc_iso

ChecklistStatus = Literal["NOT_STARTED", "IN_PROGRESS", "DONE", "SKIPPED"]
ChecklistPhase = Literal["PRE_TRIP", "PACKING", "DOCUMENTS", "BOOKING", "ON_TRIP", "OTHER"]

VALID_CHECKLIST_STATUSES: frozenset[str] = frozenset(
    {"NOT_STARTED", "IN_PROGRESS", "DONE", "SKIPPED"}
)
VALID_CHECKLIST_PHASES: frozenset[str] = frozenset(
    {"PRE_TRIP", "PACKING", "DOCUMENTS", "BOOKING", "ON_TRIP", "OTHER"}
)


@dataclass(frozen=True, slots=True)
class StoredChecklistItem:
    """Persisted manual Solo Checklist item decoupled from heavy TripPlan structural locks."""

    id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    title: str
    status: ChecklistStatus
    phase: ChecklistPhase
    due_date: date | None
    notes: str
    linked_place_id: UUID | None
    linked_booking_id: UUID | None
    version: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "title": self.title,
            "status": self.status,
            "phase": self.phase,
            "due_date": self.due_date.isoformat() if self.due_date is not None else None,
            "notes": self.notes,
            "linked_place_id": (
                str(self.linked_place_id) if self.linked_place_id is not None else None
            ),
            "linked_booking_id": (
                str(self.linked_booking_id) if self.linked_booking_id is not None else None
            ),
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }

    def to_tombstone_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "scope_id": self.scope_id,
            "version": self.version,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
            "updated_at": format_utc_iso(self.updated_at),
        }
