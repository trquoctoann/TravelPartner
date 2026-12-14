from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from travel_partner.modules.sync.domain.entities import (
    AffectedEntityAck,
    AuthorizedScopeState,
    EntitlementEvent,
    SyncChange,
    SyncChangeType,
    SyncCommandAck,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    project_trip_sync_payload,
)
from travel_partner.modules.trips.presentation.schemas import TripResponse

SyncCommandTypeLiteral = Literal[
    "trip.create",
    "trip.update",
    "trip.delete",
    "route.create",
    "route.update_meta",
    "route.set_anchor",
    "route.stop.update_details",
    "route.transit.upsert",
    "route.day_trip.upsert",
    "route.cost_line.upsert",
    "route.cost_line.remove",
    "route.structure.apply",
    "route.delete",
    "trip.finalize_route",
    "trip.start_known_route",
    "trip.return_to_exploring",
    "plan.structure.apply",
    "plan.dates.materialize",
    "plan.transit.select_option",
    "plan.boundary_transit.set",
    "budget.confirm_initial_baseline",
    "budget.estimate.upsert",
    "place.create_manual",
    "wishlist.upsert",
    "wishlist.remove",
    "wishlist.override_hours",
    "schedule.item.create",
    "schedule.item.update",
    "schedule.item.delete",
    "schedule.item.set_status",
    "schedule.item.pin_toggle",
    "schedule.ripple_shift.apply",
    "schedule.disruption.apply",
    "schedule.transport.switch",
    "booking.upsert",
    "booking.cancel",
    "needs_review.resolve",
    "lodging.upsert",
    "lodging.delete",
    "checklist.item.create",
    "checklist.item.update",
    "checklist.item.set_status",
    "checklist.item.delete",
    "trip.activate",
    "trip.complete",
    "trip.cancel",
    "trip.archive",
    "trip.restore",
    "trip.update_boundaries",
    "trip.settings.update",
]

SyncEntityTypeLiteral = Literal[
    "trip",
    "candidate_route",
    "trip_plan",
    "trip_budget",
    "place",
    "wishlist_item",
    "booking",
    "schedule_item",
    "trip_lodging",
    "checklist_item",
]


class SyncTripCommandPayload(BaseModel):
    """Strict command payload for trip.create / trip.update / trip.delete (extra='forbid')."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=160,
        description="Trimmed Unicode trip title.",
    )
    destination_summary: str | None = Field(
        default=None,
        min_length=1,
        max_length=160,
        description="Trimmed Unicode destination summary label.",
    )
    notes: str | None = Field(
        default=None,
        max_length=2000,
        description="Optional Unicode trip notes.",
    )
    base_currency: str | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Optional uppercase ISO-4217 currency code from iso4217-subset/v1.",
    )
    expected_travelers: StrictInt | None = Field(
        default=None,
        ge=1,
        le=20,
        description="Optional Solo budget traveler estimate (1..20).",
    )
    start_timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional canonical IANA start timezone.",
    )
    end_timezone: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Optional canonical IANA end timezone.",
    )
    start_at_utc: datetime | None = Field(
        default=None,
        description="Optional timezone-aware UTC start boundary instant.",
    )
    end_at_utc: datetime | None = Field(
        default=None,
        description="Optional timezone-aware UTC end boundary instant.",
    )


class SyncCommandPayload(SyncTripCommandPayload):
    """Top-level command payload envelope validated strictly per command_type at dispatch."""

    model_config = ConfigDict(extra="allow")


class ExecuteSyncCommandRequest(BaseModel):
    """Strict authoritative write command envelope for POST /api/v1/sync/commands (v1 & v2)."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(
        min_length=1,
        max_length=128,
        description="Client-generated unique operation ID scoped by (actor_id, operation_id).",
    )
    device_id: str = Field(
        min_length=1,
        max_length=128,
        description="Non-security client installation identifier recorded for audit metadata.",
    )
    sync_protocol_version: StrictInt = Field(
        ge=0,
        description="Client sync protocol version (1 for R1.0, 2 for R1.1, 3 for R1.2+).",
    )
    command_type: SyncCommandTypeLiteral = Field(
        description="Authoritative Solo Trip, CandidateRoute, Finalization, or Budget command type."
    )
    entity_id: UUID = Field(
        description="Primary target aggregate UUID (trip_id, route_id, or budget_id)."
    )
    base_version: StrictInt | None = Field(
        default=None,
        ge=0,
        description=(
            "Expected optimistic concurrency version (null/0 on create, >=1 on update/delete)."
        ),
    )
    client_created_at: datetime = Field(
        description=(
            "Timezone-aware UTC timestamp when client created this command (120d cutoff)."
        ),
    )
    payload: SyncCommandPayload = Field(
        default_factory=SyncCommandPayload,
        description=(
            "Strict command-specific payload validated per command_type (extra fields forbidden)."
        ),
    )


class AffectedEntityAckResponse(BaseModel):
    """Per-entity committed version and snapshot in multi-entity SyncCommandResponse."""

    entity_type: SyncEntityTypeLiteral = Field(description="Mutated domain entity type.")
    entity_id: UUID = Field(description="Mutated domain entity UUID.")
    scope_id: str = Field(description="Canonical scope identifier ('trip:<uuid>').")
    committed_version: int = Field(
        ge=1,
        description="Exact committed version for dependent-op rebasing (preserved on replay).",
    )
    change_seq: int = Field(ge=1, description="Committed sync_changes identity sequence number.")
    deleted_at: datetime | None = Field(
        default=None,
        description="Tombstone timestamp if soft-deleted; null otherwise.",
    )
    snapshot: dict[str, Any] = Field(
        description="Canonical authoritative entity or tombstone snapshot."
    )

    @classmethod
    def from_domain(cls, item: AffectedEntityAck) -> AffectedEntityAckResponse:
        return cls(
            entity_type=cast(SyncEntityTypeLiteral, item.entity_type),
            entity_id=item.entity_id,
            scope_id=item.scope_id,
            committed_version=item.committed_version,
            change_seq=item.change_seq,
            deleted_at=item.deleted_at,
            snapshot=dict(item.snapshot),
        )


class SyncCommandResponse(BaseModel):
    """Authoritative ACK returned by POST /api/v1/sync/commands (v1 & v2)."""

    operation_id: str = Field(description="Confirmed operation identifier.")
    replayed: bool = Field(description="True when served from a committed idempotency record.")
    entity_type: SyncEntityTypeLiteral | None = Field(
        default=None,
        description="Primary mutated domain entity type (always populated by server).",
    )
    entity_id: UUID = Field(description="Primary affected entity UUID.")
    scope_id: str = Field(description="Canonical scope identifier ('trip:<uuid>').")
    version: int = Field(ge=1, description="Confirmed primary entity version for this operation.")
    change_seq: int = Field(ge=1, description="Highest committed sync_changes sequence number.")
    deleted_at: datetime | None = Field(
        default=None,
        description="Tombstone timestamp if primary entity was soft-deleted; null otherwise.",
    )
    server_trip: TripResponse = Field(
        description="Authoritative server Trip representation for the owning trip."
    )
    affected_entities: list[AffectedEntityAckResponse] | None = Field(
        default=None,
        description="Ordered list of every entity mutated atomically by this command (v2).",
    )
    applied_at: datetime = Field(description="UTC server timestamp when the command committed.")

    @classmethod
    def from_ack(cls, ack: SyncCommandAck) -> SyncCommandResponse:
        return cls(
            operation_id=ack.operation_id,
            replayed=ack.replayed,
            entity_type=cast(SyncEntityTypeLiteral, ack.entity_type),
            entity_id=ack.entity_id,
            scope_id=ack.scope_id,
            version=ack.version,
            change_seq=ack.change_seq,
            deleted_at=ack.deleted_at,
            server_trip=TripResponse.from_domain(ack.server_trip),
            affected_entities=[
                AffectedEntityAckResponse.from_domain(item) for item in ack.affected_entities
            ],
            applied_at=ack.applied_at,
        )


class EntitlementEventResponse(BaseModel):
    """Non-sensitive control-stream event describing scope grant or revocation."""

    control_seq: int = Field(ge=1, description="Monotonic entitlement_events sequence number.")
    control_cursor: str = Field(description="Composite '<commit_xid>:<control_seq>' cursor.")
    scope_id: str = Field(description="Affected trip scope identifier.")
    scope_version: int = Field(ge=1, description="Monotonic entitlement version.")
    key_epoch: int = Field(ge=1, description="Monotonic local encryption key epoch.")
    status: Literal["ACTIVE", "REVOKED"] = Field(description="Entitlement status.")
    occurred_at: datetime = Field(description="UTC timestamp when the control event occurred.")

    @classmethod
    def from_domain(cls, event: EntitlementEvent) -> EntitlementEventResponse:
        status_literal: Literal["ACTIVE", "REVOKED"] = (
            "REVOKED" if event.status == MembershipStatus.REVOKED else "ACTIVE"
        )
        return cls(
            control_seq=event.control_seq,
            control_cursor=event.control_cursor,
            scope_id=event.scope_id,
            scope_version=event.scope_version,
            key_epoch=event.key_epoch,
            status=status_literal,
            occurred_at=event.occurred_at,
        )


class SyncChangeResponse(BaseModel):
    """Single committed domain change event from the commit-safe xid8 feed."""

    change_seq: int = Field(ge=1, description="Monotonic sync_changes sequence number.")
    cursor: str = Field(
        description="Composite '<commit_xid>:<change_seq>' (v1) or 'v2:<xid>:<seq>' (v2) cursor."
    )
    scope_id: str = Field(description="Trip scope identifier.")
    entity_type: SyncEntityTypeLiteral = Field(description="Changed domain entity type.")
    entity_id: UUID = Field(description="Changed entity UUID.")
    change_type: Literal["UPSERT", "TOMBSTONE"] = Field(description="UPSERT or TOMBSTONE.")
    entity_version: int = Field(ge=1, description="Committed entity version.")
    origin_operation_id: str = Field(description="Originating operation_id for ACK deduplication.")
    payload: dict[str, Any] = Field(description="Canonical entity or tombstone payload.")
    occurred_at: datetime = Field(description="UTC server commit timestamp.")

    @classmethod
    def from_domain(
        cls,
        change: SyncChange,
        *,
        protocol_version: int = 1,
    ) -> SyncChangeResponse:
        change_literal: Literal["UPSERT", "TOMBSTONE"] = (
            "TOMBSTONE" if change.change_type == SyncChangeType.TOMBSTONE else "UPSERT"
        )
        raw_payload = dict(change.payload_json)
        if change.entity_type == "trip" and change.change_type == SyncChangeType.UPSERT:
            raw_payload = project_trip_sync_payload(raw_payload, protocol_version=protocol_version)
        return cls(
            change_seq=change.change_seq,
            cursor=change.cursor_for_protocol(protocol_version),
            scope_id=change.scope_id,
            entity_type=cast(SyncEntityTypeLiteral, change.entity_type),
            entity_id=change.entity_id,
            change_type=change_literal,
            entity_version=change.entity_version,
            origin_operation_id=change.origin_operation_id,
            payload=raw_payload,
            occurred_at=change.occurred_at,
        )


class SyncChangesResponse(BaseModel):
    """Commit-safe incremental change feed page returned by GET /api/v1/sync/changes."""

    protocol_version: int = Field(ge=1, description="Active sync protocol version.")
    entitlement_events: list[EntitlementEventResponse] = Field(
        description="Control-stream entitlement events since control_cursor."
    )
    next_control_cursor: str = Field(description="Next control_cursor to persist atomically.")
    changes: list[SyncChangeResponse] = Field(
        description="Committed domain changes strictly below pg_snapshot_xmin."
    )
    next_cursor: str = Field(description="Next domain change cursor to persist atomically.")
    has_more: bool = Field(description="True when additional committed changes remain.")
    server_time: datetime = Field(description="Current UTC server clock timestamp.")


class AuthorizedScopeResponse(BaseModel):
    """Active scope entitlement descriptor included in consistent full snapshots."""

    scope_id: str = Field(description="Active trip scope identifier.")
    scope_version: int = Field(ge=1, description="Current entitlement scope version.")
    key_epoch: int = Field(ge=1, description="Current local encryption key epoch.")

    @classmethod
    def from_domain(cls, scope: AuthorizedScopeState) -> AuthorizedScopeResponse:
        return cls(
            scope_id=scope.scope_id,
            scope_version=scope.scope_version,
            key_epoch=scope.key_epoch,
        )


class TripTombstoneResponse(BaseModel):
    """Minimal deletion marker preserving tombstone version in consistent full snapshots."""

    id: UUID = Field(description="Deleted entity UUID.")
    scope_id: str = Field(description="Canonical scope identifier.")
    version: int = Field(ge=1, description="Tombstone entity version.")
    deleted_at: datetime = Field(description="UTC soft-delete timestamp.")
    updated_at: datetime = Field(description="UTC update timestamp.")


class SyncSnapshotResponse(BaseModel):
    """Consistent REPEATABLE READ full snapshot with RFC 8785 JCS SHA-256 integrity checksum."""

    protocol_version: int = Field(ge=1, description="Active sync protocol version (1, 2, or 3).")
    snapshot_cursor: str = Field(
        description=(
            "Safe anchor cursor ('<xid>:<seq>' for v1, 'v2:<xid>:<seq>' for v2, "
            "'v3:<xid>:<seq>' for v3)."
        )
    )
    latest_control_cursor: str = Field(
        description="Safe control_cursor anchor for control catch-up."
    )
    authorized_scopes: list[AuthorizedScopeResponse] = Field(
        description="Caller's active authorized trip scopes ordered by scope_id."
    )
    items: list[TripResponse] = Field(
        description="Caller's active non-deleted Solo Trips ordered by id."
    )
    tombstones: list[TripTombstoneResponse] = Field(
        description="Minimal Trip deletion markers preserving tombstone versions."
    )
    candidate_routes: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active CandidateRoutes ordered by id (populated when protocol_version >= 2).",
    )
    candidate_route_tombstones: list[TripTombstoneResponse] | None = Field(
        default=None,
        description="Minimal CandidateRoute tombstones (populated when protocol_version >= 2).",
    )
    trip_plans: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active TripPlans ordered by id (populated when protocol_version >= 2).",
    )
    trip_budgets: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active TripBudgetStates ordered by id (populated when protocol_version >= 2).",
    )
    places: list[dict[str, Any]] | None = Field(
        default=None,
        description="Caller's active owned Places ordered by id (protocol_version >= 2).",
    )
    wishlist_items: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active TripWishlistItems ordered by id (protocol_version >= 2).",
    )
    wishlist_item_tombstones: list[TripTombstoneResponse] | None = Field(
        default=None,
        description="Minimal TripWishlistItem tombstones (populated when protocol_version >= 2).",
    )
    bookings: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active/cancelled normalized Bookings ordered by id (protocol_version >= 3).",
    )
    booking_tombstones: list[TripTombstoneResponse] | None = Field(
        default=None,
        description="Minimal Booking tombstones (populated when protocol_version >= 3).",
    )
    schedule_items: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active normalized ScheduleItems ordered by id (protocol_version >= 3).",
    )
    schedule_item_tombstones: list[TripTombstoneResponse] | None = Field(
        default=None,
        description="Minimal ScheduleItem tombstones (populated when protocol_version >= 3).",
    )
    trip_lodgings: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active normalized TripLodgings ordered by id (protocol_version >= 3).",
    )
    trip_lodging_tombstones: list[TripTombstoneResponse] | None = Field(
        default=None,
        description="Minimal TripLodging tombstones (populated when protocol_version >= 3).",
    )
    checklist_items: list[dict[str, Any]] | None = Field(
        default=None,
        description="Active manual ChecklistItems ordered by id (protocol_version >= 3).",
    )
    checklist_item_tombstones: list[TripTombstoneResponse] | None = Field(
        default=None,
        description="Minimal ChecklistItem tombstones (populated when protocol_version >= 3).",
    )
    checksum_sha256: str = Field(
        description="Lowercase hex RFC 8785 JCS SHA-256 digest of snapshot contents."
    )
    generated_at: datetime = Field(description="UTC timestamp when the snapshot was generated.")
