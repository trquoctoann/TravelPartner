from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from travel_partner.modules.sync.domain.entities import (
    AuthorizedScopeState,
    EntitlementEvent,
    SyncChange,
    SyncChangeType,
    SyncCommandAck,
)
from travel_partner.modules.trips.domain.entities import MembershipStatus
from travel_partner.modules.trips.presentation.schemas import TripResponse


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


class ExecuteSyncCommandRequest(BaseModel):
    """Strict authoritative write command envelope for POST /api/v1/sync/commands."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(
        min_length=1,
        max_length=128,
        description=("Client-generated unique operation ID scoped by (actor_id, operation_id)."),
    )
    device_id: str = Field(
        min_length=1,
        max_length=128,
        description="Non-security client installation identifier recorded for audit metadata.",
    )
    sync_protocol_version: StrictInt = Field(
        ge=0,
        description="Client sync protocol version (1 in R1.0).",
    )
    command_type: Literal["trip.create", "trip.update", "trip.delete"] = Field(
        description="Authoritative R1.0 Solo Trip command type."
    )
    entity_id: UUID = Field(
        description="Client-generated UUIDv4 (on create) or existing Trip UUID."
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
    payload: SyncTripCommandPayload = Field(
        default_factory=SyncTripCommandPayload,
        description="Strict command-specific payload (empty object for trip.delete).",
    )


class SyncCommandResponse(BaseModel):
    """Authoritative ACK returned by POST /api/v1/sync/commands."""

    operation_id: str = Field(description="Confirmed operation identifier.")
    replayed: bool = Field(description="True when served from a committed idempotency record.")
    entity_id: UUID = Field(description="Affected Trip UUID.")
    scope_id: str = Field(description="Canonical scope identifier ('trip:<uuid>').")
    version: int = Field(ge=1, description="Confirmed Trip version for this operation.")
    change_seq: int = Field(ge=1, description="Committed sync_changes identity sequence number.")
    deleted_at: datetime | None = Field(
        default=None,
        description="Tombstone timestamp if soft-deleted; null otherwise.",
    )
    server_trip: TripResponse = Field(description="Authoritative server Trip representation.")
    applied_at: datetime = Field(description="UTC server timestamp when the command committed.")

    @classmethod
    def from_ack(cls, ack: SyncCommandAck) -> SyncCommandResponse:
        return cls(
            operation_id=ack.operation_id,
            replayed=ack.replayed,
            entity_id=ack.entity_id,
            scope_id=ack.scope_id,
            version=ack.version,
            change_seq=ack.change_seq,
            deleted_at=ack.deleted_at,
            server_trip=TripResponse.from_domain(ack.server_trip),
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
    cursor: str = Field(description="Composite '<commit_xid>:<change_seq>' cursor.")
    scope_id: str = Field(description="Trip scope identifier.")
    entity_type: Literal["trip"] = Field(description="Changed domain entity type.")
    entity_id: UUID = Field(description="Changed entity UUID.")
    change_type: Literal["UPSERT", "TOMBSTONE"] = Field(description="UPSERT or TOMBSTONE.")
    entity_version: int = Field(ge=1, description="Committed entity version.")
    origin_operation_id: str = Field(description="Originating operation_id for ACK deduplication.")
    payload: dict[str, Any] = Field(description="Canonical entity or tombstone payload.")
    occurred_at: datetime = Field(description="UTC server commit timestamp.")

    @classmethod
    def from_domain(cls, change: SyncChange) -> SyncChangeResponse:
        change_literal: Literal["UPSERT", "TOMBSTONE"] = (
            "TOMBSTONE" if change.change_type == SyncChangeType.TOMBSTONE else "UPSERT"
        )
        return cls(
            change_seq=change.change_seq,
            cursor=change.cursor,
            scope_id=change.scope_id,
            entity_type="trip",
            entity_id=change.entity_id,
            change_type=change_literal,
            entity_version=change.entity_version,
            origin_operation_id=change.origin_operation_id,
            payload=dict(change.payload_json),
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

    id: UUID = Field(description="Deleted Trip UUID.")
    scope_id: str = Field(description="Canonical scope identifier.")
    version: int = Field(ge=1, description="Tombstone entity version.")
    deleted_at: datetime = Field(description="UTC soft-delete timestamp.")
    updated_at: datetime = Field(description="UTC update timestamp.")


class SyncSnapshotResponse(BaseModel):
    """Consistent REPEATABLE READ full snapshot with RFC 8785 JCS SHA-256 integrity checksum."""

    protocol_version: int = Field(ge=1, description="Active sync protocol version.")
    snapshot_cursor: str = Field(
        description="Safe xid8:seq anchor cursor for incremental catch-up."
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
        description="Minimal deletion markers preserving tombstone versions."
    )
    checksum_sha256: str = Field(
        description="Lowercase hex RFC 8785 JCS SHA-256 digest of snapshot contents."
    )
    generated_at: datetime = Field(description="UTC timestamp when the snapshot was generated.")
