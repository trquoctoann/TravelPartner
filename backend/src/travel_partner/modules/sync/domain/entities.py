from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from travel_partner.core.canonical_json import canonicalize_jcs, compute_sha256_hex
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.execution.domain.entities import StoredChecklistItem
from travel_partner.modules.exploration.domain.records import StoredCandidateRoute
from travel_partner.modules.finance.domain.records import StoredTripBudgetState
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredScheduleItem,
    StoredTripLodging,
    StoredTripPlan,
)
from travel_partner.modules.places.domain.entities import (
    StoredPlace,
    StoredTripWishlistItem,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    format_utc_iso,
)

SUPPORTED_SYNC_PROTOCOL_VERSIONS: frozenset[int] = frozenset({1, 2, 3})
MAX_OFFLINE_COMMAND_AGE_DAYS = 120
IDEMPOTENCY_RETENTION_DAYS = 180
IDEMPOTENCY_RESPONSE_RETENTION_DAYS = 180
DEFAULT_SYNC_CHANGES_LIMIT = 50
MAX_SYNC_CHANGES_LIMIT = 200

_CURSOR_RE = re.compile(r"^(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$")
_V2_CURSOR_RE = re.compile(r"^v2:(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$")
_V3_CURSOR_RE = re.compile(r"^v3:(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$")
_MAX_XID8 = (2**64) - 1
_MAX_INT64 = (2**63) - 1


class SyncCommandType(StrEnum):
    """Supported R1.0 (v1/v2) and R1.1-B2 (v2) authoritative sync write commands."""

    TRIP_CREATE = "trip.create"
    TRIP_UPDATE = "trip.update"
    TRIP_DELETE = "trip.delete"
    ROUTE_CREATE = "route.create"
    ROUTE_UPDATE_META = "route.update_meta"
    ROUTE_SET_ANCHOR = "route.set_anchor"
    ROUTE_STOP_UPDATE_DETAILS = "route.stop.update_details"
    ROUTE_TRANSIT_UPSERT = "route.transit.upsert"
    ROUTE_DAY_TRIP_UPSERT = "route.day_trip.upsert"
    ROUTE_COST_LINE_UPSERT = "route.cost_line.upsert"
    ROUTE_COST_LINE_REMOVE = "route.cost_line.remove"
    ROUTE_STRUCTURE_APPLY = "route.structure.apply"
    ROUTE_DELETE = "route.delete"
    TRIP_FINALIZE_ROUTE = "trip.finalize_route"
    TRIP_START_KNOWN_ROUTE = "trip.start_known_route"
    TRIP_RETURN_TO_EXPLORING = "trip.return_to_exploring"
    PLAN_STRUCTURE_APPLY = "plan.structure.apply"
    PLAN_DATES_MATERIALIZE = "plan.dates.materialize"
    PLAN_TRANSIT_SELECT_OPTION = "plan.transit.select_option"
    PLAN_BOUNDARY_TRANSIT_SET = "plan.boundary_transit.set"
    BUDGET_CONFIRM_INITIAL_BASELINE = "budget.confirm_initial_baseline"
    BUDGET_ESTIMATE_UPSERT = "budget.estimate.upsert"
    PLACE_CREATE_MANUAL = "place.create_manual"
    WISHLIST_UPSERT = "wishlist.upsert"
    WISHLIST_REMOVE = "wishlist.remove"
    WISHLIST_OVERRIDE_HOURS = "wishlist.override_hours"
    SCHEDULE_ITEM_CREATE = "schedule.item.create"
    SCHEDULE_ITEM_UPDATE = "schedule.item.update"
    SCHEDULE_ITEM_DELETE = "schedule.item.delete"
    SCHEDULE_ITEM_SET_STATUS = "schedule.item.set_status"
    SCHEDULE_ITEM_PIN_TOGGLE = "schedule.item.pin_toggle"
    SCHEDULE_RIPPLE_SHIFT_APPLY = "schedule.ripple_shift.apply"
    SCHEDULE_DISRUPTION_APPLY = "schedule.disruption.apply"
    SCHEDULE_TRANSPORT_SWITCH = "schedule.transport.switch"
    BOOKING_UPSERT = "booking.upsert"
    BOOKING_CANCEL = "booking.cancel"
    NEEDS_REVIEW_RESOLVE = "needs_review.resolve"
    LODGING_UPSERT = "lodging.upsert"
    LODGING_DELETE = "lodging.delete"
    CHECKLIST_ITEM_CREATE = "checklist.item.create"
    CHECKLIST_ITEM_UPDATE = "checklist.item.update"
    CHECKLIST_ITEM_SET_STATUS = "checklist.item.set_status"
    CHECKLIST_ITEM_DELETE = "checklist.item.delete"
    TRIP_ACTIVATE = "trip.activate"
    TRIP_COMPLETE = "trip.complete"
    TRIP_CANCEL = "trip.cancel"
    TRIP_ARCHIVE = "trip.archive"
    TRIP_RESTORE = "trip.restore"
    TRIP_UPDATE_BOUNDARIES = "trip.update_boundaries"
    TRIP_SETTINGS_UPDATE = "trip.settings.update"


V1_SYNC_COMMAND_TYPES: frozenset[SyncCommandType] = frozenset(
    {
        SyncCommandType.TRIP_CREATE,
        SyncCommandType.TRIP_UPDATE,
        SyncCommandType.TRIP_DELETE,
    }
)

B3_SYNC_COMMAND_TYPES: frozenset[SyncCommandType] = frozenset(
    {
        SyncCommandType.TRIP_ACTIVATE,
        SyncCommandType.TRIP_COMPLETE,
        SyncCommandType.TRIP_CANCEL,
        SyncCommandType.TRIP_ARCHIVE,
        SyncCommandType.TRIP_RESTORE,
        SyncCommandType.TRIP_UPDATE_BOUNDARIES,
        SyncCommandType.TRIP_SETTINGS_UPDATE,
    }
)

V3_SYNC_COMMAND_TYPES: frozenset[SyncCommandType] = (
    frozenset(
        {
            SyncCommandType.SCHEDULE_ITEM_CREATE,
            SyncCommandType.SCHEDULE_ITEM_UPDATE,
            SyncCommandType.SCHEDULE_ITEM_DELETE,
            SyncCommandType.SCHEDULE_ITEM_SET_STATUS,
            SyncCommandType.SCHEDULE_ITEM_PIN_TOGGLE,
            SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
            SyncCommandType.SCHEDULE_DISRUPTION_APPLY,
            SyncCommandType.SCHEDULE_TRANSPORT_SWITCH,
            SyncCommandType.BOOKING_UPSERT,
            SyncCommandType.BOOKING_CANCEL,
            SyncCommandType.NEEDS_REVIEW_RESOLVE,
            SyncCommandType.LODGING_UPSERT,
            SyncCommandType.LODGING_DELETE,
            SyncCommandType.CHECKLIST_ITEM_CREATE,
            SyncCommandType.CHECKLIST_ITEM_UPDATE,
            SyncCommandType.CHECKLIST_ITEM_SET_STATUS,
            SyncCommandType.CHECKLIST_ITEM_DELETE,
        }
    )
    | B3_SYNC_COMMAND_TYPES
)


class SyncChangeType(StrEnum):
    """Domain change event classification in public.sync_changes."""

    UPSERT = "UPSERT"
    TOMBSTONE = "TOMBSTONE"


@dataclass(frozen=True, order=True, slots=True)
class SyncCursor:
    """Commit-safe opaque composite cursor `(xid8, identity_seq)` for v1 and v2 sync feeds."""

    xid: int
    seq: int

    def format(self) -> str:
        return f"{self.xid}:{self.seq}"

    def format_for_protocol(self, protocol_version: int) -> str:
        if protocol_version >= 3:
            return f"v3:{self.xid}:{self.seq}"
        if protocol_version == 2:
            return f"v2:{self.xid}:{self.seq}"
        return self.format()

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
        return cls._from_groups(match.group(1), match.group(2), field_name=field_name)

    @classmethod
    def parse_for_protocol(
        cls,
        raw: str,
        *,
        protocol_version: int,
        field_name: str = "cursor",
    ) -> tuple[SyncCursor, bool]:
        """Parse a domain cursor for v1/v2/v3, returning `(cursor, is_foreign_upgrade_cursor)`.

        - `protocol_version == 1`: accepts strictly `<xid>:<seq>` (rejects `v2:`/`v3:` with 422).
        - `protocol_version == 2`: accepts `v2:<xid>:<seq>` or initial `0:0`; rejects `v3:` with
          422; flags non-zero bare `<xid>:<seq>` so callers fail closed with 410 resync.
        - `protocol_version == 3`: accepts `v3:<xid>:<seq>` or initial `0:0` / `v2:0:0`; flags
          any non-zero bare `<xid>:<seq>` or non-zero `v2:<xid>:<seq>` so callers fail closed with
          410 SYNC_CURSOR_EXPIRED instead of silently skipping R1.2 entities.
        """
        cleaned = raw.strip()
        if protocol_version == 1:
            return cls.parse(cleaned, field_name=field_name), False

        if protocol_version == 2:
            v2_match = _V2_CURSOR_RE.fullmatch(cleaned)
            if v2_match is not None:
                return (
                    cls._from_groups(v2_match.group(1), v2_match.group(2), field_name=field_name),
                    False,
                )

            bare_match = _CURSOR_RE.fullmatch(cleaned)
            if bare_match is not None:
                parsed = cls._from_groups(
                    bare_match.group(1), bare_match.group(2), field_name=field_name
                )
                if parsed == ZERO_CURSOR:
                    return ZERO_CURSOR, False
                return parsed, True

            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Request validation failed.",
                validation_issues=(
                    {
                        "field": f"query.{field_name}",
                        "code": "string_pattern_mismatch",
                        "message": "Cursor must match canonical 'v2:<xid>:<seq>' format.",
                    },
                ),
            )

        # protocol_version >= 3
        v3_match = _V3_CURSOR_RE.fullmatch(cleaned)
        if v3_match is not None:
            return (
                cls._from_groups(v3_match.group(1), v3_match.group(2), field_name=field_name),
                False,
            )

        v2_upgrade_match = _V2_CURSOR_RE.fullmatch(cleaned)
        if v2_upgrade_match is not None:
            parsed_v2 = cls._from_groups(
                v2_upgrade_match.group(1), v2_upgrade_match.group(2), field_name=field_name
            )
            if parsed_v2 == ZERO_CURSOR:
                return ZERO_CURSOR, False
            return parsed_v2, True

        bare_upgrade_match = _CURSOR_RE.fullmatch(cleaned)
        if bare_upgrade_match is not None:
            parsed_bare = cls._from_groups(
                bare_upgrade_match.group(1), bare_upgrade_match.group(2), field_name=field_name
            )
            if parsed_bare == ZERO_CURSOR:
                return ZERO_CURSOR, False
            return parsed_bare, True

        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail="Request validation failed.",
            validation_issues=(
                {
                    "field": f"query.{field_name}",
                    "code": "string_pattern_mismatch",
                    "message": "Cursor must match canonical 'v3:<xid>:<seq>' format.",
                },
            ),
        )

    @classmethod
    def _from_groups(cls, xid_str: str, seq_str: str, *, field_name: str) -> SyncCursor:
        xid = int(xid_str)
        seq = int(seq_str)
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


def ensure_command_protocol_version(
    command_type: SyncCommandType,
    protocol_version: int,
) -> None:
    """Reject commands submitted below their required sync protocol version with 426."""
    ensure_supported_protocol_version(protocol_version)
    if command_type in V3_SYNC_COMMAND_TYPES and protocol_version < 3:
        raise AppError(
            code=ErrorCode.SYNC_PROTOCOL_UNSUPPORTED,
            detail=(f"Command '{command_type.value}' requires sync protocol version 3."),
            extensions={"supported_versions": [3]},
        )
    if protocol_version == 1 and command_type not in V1_SYNC_COMMAND_TYPES:
        raise AppError(
            code=ErrorCode.SYNC_PROTOCOL_UNSUPPORTED,
            detail=(f"Command '{command_type.value}' requires sync protocol version 2 or higher."),
            extensions={
                "supported_versions": [
                    v for v in sorted(SUPPORTED_SYNC_PROTOCOL_VERSIONS) if v >= 2
                ]
            },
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

    def cursor_for_protocol(self, protocol_version: int) -> str:
        return SyncCursor(xid=self.commit_xid, seq=self.change_seq).format_for_protocol(
            protocol_version
        )

    def to_wire_dict(self, *, protocol_version: int = 1) -> dict[str, Any]:
        return {
            "change_seq": self.change_seq,
            "cursor": self.cursor_for_protocol(protocol_version),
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
class AffectedEntityAck:
    """Per-entity committed version and snapshot returned inside multi-entity SyncCommandAck."""

    entity_type: str
    entity_id: UUID
    scope_id: str
    committed_version: int
    change_seq: int
    deleted_at: datetime | None
    snapshot: dict[str, Any]

    def to_idempotency_metadata(self) -> dict[str, Any]:
        """Minimal non-PII metadata persisted inside idempotency_records."""
        return {
            "entity_type": self.entity_type,
            "entity_id": str(self.entity_id),
            "scope_id": self.scope_id,
            "committed_version": self.committed_version,
            "change_seq": self.change_seq,
            "deleted_at": (
                format_utc_iso(self.deleted_at) if self.deleted_at is not None else None
            ),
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
    entity_type: str = "trip"
    affected_entities: tuple[AffectedEntityAck, ...] = ()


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
    candidate_routes: list[StoredCandidateRoute] | None = None
    candidate_route_tombstones: list[StoredCandidateRoute] | None = None
    trip_plans: list[StoredTripPlan] | None = None
    trip_budgets: list[StoredTripBudgetState] | None = None
    places: list[StoredPlace] | None = None
    wishlist_items: list[StoredTripWishlistItem] | None = None
    wishlist_item_tombstones: list[StoredTripWishlistItem] | None = None
    bookings: list[StoredBooking] | None = None
    booking_tombstones: list[StoredBooking] | None = None
    schedule_items: list[StoredScheduleItem] | None = None
    schedule_item_tombstones: list[StoredScheduleItem] | None = None
    trip_lodgings: list[StoredTripLodging] | None = None
    trip_lodging_tombstones: list[StoredTripLodging] | None = None
    checklist_items: list[StoredChecklistItem] | None = None
    checklist_item_tombstones: list[StoredChecklistItem] | None = None


def compute_snapshot_checksum(
    *,
    snapshot_cursor: str,
    authorized_scopes: list[dict[str, Any]],
    items: list[dict[str, Any]],
    tombstones: list[dict[str, Any]],
) -> str:
    """Compute canonical RFC 8785 (JCS) SHA-256 digest of a v1 consistent snapshot payload."""
    canonical = canonicalize_jcs(
        {
            "authorized_scopes": authorized_scopes,
            "items": items,
            "snapshot_cursor": snapshot_cursor,
            "tombstones": tombstones,
        }
    )
    return compute_sha256_hex(canonical)


def compute_snapshot_checksum_v2(
    *,
    snapshot_cursor: str,
    authorized_scopes: list[dict[str, Any]],
    items: list[dict[str, Any]],
    tombstones: list[dict[str, Any]],
    candidate_routes: list[dict[str, Any]],
    candidate_route_tombstones: list[dict[str, Any]],
    trip_plans: list[dict[str, Any]],
    trip_budgets: list[dict[str, Any]],
    places: list[dict[str, Any]] | None = None,
    wishlist_items: list[dict[str, Any]] | None = None,
    wishlist_item_tombstones: list[dict[str, Any]] | None = None,
) -> str:
    """Compute canonical RFC 8785 (JCS) SHA-256 digest of a v2 consistent snapshot payload."""
    canonical = canonicalize_jcs(
        {
            "authorized_scopes": authorized_scopes,
            "candidate_route_tombstones": candidate_route_tombstones,
            "candidate_routes": candidate_routes,
            "items": items,
            "places": places if places is not None else [],
            "protocol_version": 2,
            "snapshot_cursor": snapshot_cursor,
            "tombstones": tombstones,
            "trip_budgets": trip_budgets,
            "trip_plans": trip_plans,
            "wishlist_item_tombstones": (
                wishlist_item_tombstones if wishlist_item_tombstones is not None else []
            ),
            "wishlist_items": wishlist_items if wishlist_items is not None else [],
        }
    )
    return compute_sha256_hex(canonical)


def compute_snapshot_checksum_v3(
    *,
    snapshot_cursor: str,
    authorized_scopes: list[dict[str, Any]],
    items: list[dict[str, Any]],
    tombstones: list[dict[str, Any]],
    candidate_routes: list[dict[str, Any]],
    candidate_route_tombstones: list[dict[str, Any]],
    trip_plans: list[dict[str, Any]],
    trip_budgets: list[dict[str, Any]],
    places: list[dict[str, Any]],
    wishlist_items: list[dict[str, Any]],
    wishlist_item_tombstones: list[dict[str, Any]],
    bookings: list[dict[str, Any]],
    booking_tombstones: list[dict[str, Any]],
    schedule_items: list[dict[str, Any]],
    schedule_item_tombstones: list[dict[str, Any]],
    trip_lodgings: list[dict[str, Any]],
    trip_lodging_tombstones: list[dict[str, Any]],
    checklist_items: list[dict[str, Any]],
    checklist_item_tombstones: list[dict[str, Any]],
) -> str:
    """Compute canonical 20-key RFC 8785 (JCS) SHA-256 digest of a v3 consistent snapshot."""
    canonical = canonicalize_jcs(
        {
            "authorized_scopes": authorized_scopes,
            "booking_tombstones": booking_tombstones,
            "bookings": bookings,
            "candidate_route_tombstones": candidate_route_tombstones,
            "candidate_routes": candidate_routes,
            "checklist_item_tombstones": checklist_item_tombstones,
            "checklist_items": checklist_items,
            "items": items,
            "places": places,
            "protocol_version": 3,
            "schedule_item_tombstones": schedule_item_tombstones,
            "schedule_items": schedule_items,
            "snapshot_cursor": snapshot_cursor,
            "tombstones": tombstones,
            "trip_budgets": trip_budgets,
            "trip_lodging_tombstones": trip_lodging_tombstones,
            "trip_lodgings": trip_lodgings,
            "trip_plans": trip_plans,
            "wishlist_item_tombstones": wishlist_item_tombstones,
            "wishlist_items": wishlist_items,
        }
    )
    return compute_sha256_hex(canonical)
