from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from travel_partner.core.canonical_json import canonicalize_jcs, compute_sha256_hex
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    format_utc_iso,
)

SUPPORTED_SYNC_PROTOCOL_VERSIONS: frozenset[int] = frozenset({1})
MAX_OFFLINE_COMMAND_AGE_DAYS = 120
IDEMPOTENCY_RETENTION_DAYS = 180
IDEMPOTENCY_RESPONSE_RETENTION_DAYS = 180
DEFAULT_SYNC_CHANGES_LIMIT = 50
MAX_SYNC_CHANGES_LIMIT = 200

_CURSOR_RE = re.compile(r"^(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$")
_MAX_XID8 = (2**64) - 1
_MAX_INT64 = (2**63) - 1


class SyncCommandType(StrEnum):
    """Supported R1.0 Solo Trip sync write commands."""

    TRIP_CREATE = "trip.create"
    TRIP_UPDATE = "trip.update"
    TRIP_DELETE = "trip.delete"


class SyncChangeType(StrEnum):
    """Domain change event classification in public.sync_changes."""

    UPSERT = "UPSERT"
    TOMBSTONE = "TOMBSTONE"


@dataclass(frozen=True, order=True, slots=True)
class SyncCursor:
    """Commit-safe opaque composite cursor `(xid8, identity_seq)` formatted as `'<xid>:<seq>'`."""

    xid: int
    seq: int

    def format(self) -> str:
        return f"{self.xid}:{self.seq}"

    @classmethod
    def parse(cls, raw: str, *, field_name: str = "cursor") -> SyncCursor:
        match = _CURSOR_RE.fullmatch(raw.strip())
        if match is None:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Request validation failed.",
                validation_issues=(
                    {
                        "field": f"query.{field_name}",
                        "code": "string_pattern_mismatch",
                        "message": "Cursor must match canonical '<xid>:<seq>' format.",
                    },
                ),
            )
        xid = int(match.group(1))
        seq = int(match.group(2))
        if xid > _MAX_XID8 or seq > _MAX_INT64:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Request validation failed.",
                validation_issues=(
                    {
                        "field": f"query.{field_name}",
                        "code": "value_error",
                        "message": "Cursor value exceeds supported integer bounds.",
                    },
                ),
            )
        return cls(xid=xid, seq=seq)


ZERO_CURSOR = SyncCursor(xid=0, seq=0)


def ensure_supported_protocol_version(protocol_version: int) -> None:
    """Reject unsupported sync protocol versions with 426 SYNC_PROTOCOL_UNSUPPORTED."""
    if (
        isinstance(protocol_version, bool)
        or protocol_version not in SUPPORTED_SYNC_PROTOCOL_VERSIONS
    ):
        raise AppError(
            code=ErrorCode.SYNC_PROTOCOL_UNSUPPORTED,
            detail="Requested sync protocol version is not supported by this server.",
            extensions={"supported_versions": sorted(SUPPORTED_SYNC_PROTOCOL_VERSIONS)},
        )


@dataclass(frozen=True, slots=True)
class SyncChange:
    """Single immutable domain change event committed in public.sync_changes."""

    change_seq: int
    commit_xid: int
    scope_id: str
    entity_type: str
    entity_id: UUID
    change_type: SyncChangeType
    entity_version: int
    origin_operation_id: str
    payload_json: dict[str, Any]
    occurred_at: datetime

    @property
    def cursor(self) -> str:
        return SyncCursor(xid=self.commit_xid, seq=self.change_seq).format()

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "change_seq": self.change_seq,
            "cursor": self.cursor,
            "scope_id": self.scope_id,
            "entity_type": self.entity_type,
            "entity_id": str(self.entity_id),
            "change_type": self.change_type.value,
            "entity_version": self.entity_version,
            "origin_operation_id": self.origin_operation_id,
            "payload": dict(self.payload_json),
            "occurred_at": format_utc_iso(self.occurred_at),
        }


@dataclass(frozen=True, slots=True)
class EntitlementEvent:
    """Single non-sensitive control stream event from public.entitlement_events."""

    control_seq: int
    commit_xid: int
    target_account_id: UUID
    scope_id: str
    scope_version: int
    key_epoch: int
    status: MembershipStatus
    occurred_at: datetime

    @property
    def control_cursor(self) -> str:
        return SyncCursor(xid=self.commit_xid, seq=self.control_seq).format()

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "control_seq": self.control_seq,
            "control_cursor": self.control_cursor,
            "scope_id": self.scope_id,
            "scope_version": self.scope_version,
            "key_epoch": self.key_epoch,
            "status": self.status.value,
            "occurred_at": format_utc_iso(self.occurred_at),
        }


@dataclass(frozen=True, slots=True)
class AuthorizedScopeState:
    """Active scope entitlement descriptor included in consistent sync snapshots."""

    scope_id: str
    scope_version: int
    key_epoch: int

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "key_epoch": self.key_epoch,
            "scope_id": self.scope_id,
            "scope_version": self.scope_version,
        }


@dataclass(frozen=True, slots=True)
class SyncCommandAck:
    """Authoritative result returned by POST /api/v1/sync/commands."""

    operation_id: str
    replayed: bool
    status_code: int
    entity_id: UUID
    scope_id: str
    version: int
    change_seq: int
    deleted_at: datetime | None
    server_trip: Trip
    applied_at: datetime


@dataclass(frozen=True, slots=True)
class SyncChangesResult:
    """Commit-safe incremental change feed page returned by GET /api/v1/sync/changes."""

    protocol_version: int
    entitlement_events: list[EntitlementEvent]
    next_control_cursor: str
    changes: list[SyncChange]
    next_cursor: str
    has_more: bool
    server_time: datetime


@dataclass(frozen=True, slots=True)
class SyncSnapshotResult:
    """Consistent REPEATABLE READ full snapshot returned by GET /api/v1/sync/snapshot."""

    protocol_version: int
    snapshot_cursor: str
    latest_control_cursor: str
    authorized_scopes: list[AuthorizedScopeState]
    items: list[Trip]
    tombstones: list[Trip]
    checksum_sha256: str
    generated_at: datetime


def compute_snapshot_checksum(
    *,
    snapshot_cursor: str,
    authorized_scopes: list[dict[str, Any]],
    items: list[dict[str, Any]],
    tombstones: list[dict[str, Any]],
) -> str:
    """Compute canonical RFC 8785 (JCS) SHA-256 digest of a consistent snapshot payload."""
    canonical = canonicalize_jcs(
        {
            "authorized_scopes": authorized_scopes,
            "items": items,
            "snapshot_cursor": snapshot_cursor,
            "tombstones": tombstones,
        }
    )
    return compute_sha256_hex(canonical)
