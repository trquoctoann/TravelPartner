/**
 * Pure-stdlib Python real-backend round-trip test harness for `R1.2-B4` review regressions
 * (`B4-F1`–`B4-F6`).
 *
 * Mounts the REAL backend `SyncService`, `ItineraryService`, `R1PolicyAuthorizer`,
 * `PreviewTokenSigner`, `RedactingBookingRefProtector`, `TzProvider`, and `tests.api._in_memory_r1_1`
 * repositories with ZERO third-party Python packages so it runs identically on Windows `.venv` and
 * `ubuntu-latest` GitHub Actions CI (`python3`).
 *
 * Test-only (under `apps/mobile/tests/`, never imported by `apps/mobile/src/`).
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type {
  AffectedEntityAckResponseDto,
  SyncSnapshotResponseDto,
  TripResponseDto,
} from "@/platform/api/errors";
import type { PendingOperationRecord } from "@/platform/sync/syncStore";

export type BackendSeedScenario =
  | "tokyo_rich_execution"
  | "tokyo_historical_mixed_tzdb"
  | "relative_only_no_tzdb"
  | "completed_trip_execution"
  | "needs_review_booking";

export interface RealBackendCommandStep {
  readonly kind: "apply_command";
  readonly operation_id: string;
  readonly command_type: string;
  readonly entity_id: string;
  readonly base_version: number | null;
  readonly sync_protocol_version?: number;
  readonly client_created_at: string;
  readonly payload: Record<string, unknown>;
}

export interface RealBackendPreviewStep {
  readonly kind: "preview_ripple" | "preview_disruption" | "preview_transport";
  readonly trip_id: string;
  readonly request: Record<string, unknown>;
  readonly manual_travel_estimates?: ReadonlyArray<Record<string, unknown>>;
  readonly manual_place_availabilities?: ReadonlyArray<Record<string, unknown>>;
  readonly manual_opening_overrides?: ReadonlyArray<Record<string, unknown>>;
  readonly device_timezone?: string;
}

export interface RealBackendSnapshotStep {
  readonly kind: "snapshot_v3";
}

export interface RealBackendDebugContextStep {
  readonly kind: "debug_context";
  readonly trip_id: string;
}

export type RealBackendStep =
  | RealBackendCommandStep
  | RealBackendPreviewStep
  | RealBackendSnapshotStep
  | RealBackendDebugContextStep;

export interface RealBackendCommandStepResult {
  readonly kind: "apply_command";
  readonly ok: boolean;
  readonly status_code: number;
  readonly error_code: string | null;
  readonly detail: string | null;
  readonly blocking_reasons: readonly string[];
  readonly ack: {
    readonly operation_id: string;
    readonly entity_type: string;
    readonly entity_id: string;
    readonly committed_version: number;
    readonly server_trip: TripResponseDto;
    readonly affected_entities: readonly AffectedEntityAckResponseDto[];
  } | null;
}

export interface RealBackendPreviewStepResult {
  readonly kind: "preview_ripple" | "preview_disruption" | "preview_transport";
  readonly ok: boolean;
  readonly status_code: number;
  readonly error_code: string | null;
  readonly blocking_reasons: readonly string[];
  readonly preview: Record<string, unknown> | null;
  readonly preview_token: string | null;
  readonly tzdb_version: string | null;
}

export interface RealBackendSnapshotStepResult {
  readonly kind: "snapshot_v3";
  readonly snapshot: SyncSnapshotResponseDto;
}

export interface RealBackendDebugContextStepResult {
  readonly kind: "debug_context";
  readonly canonical_context: Record<string, unknown>;
}

export type RealBackendStepResult =
  | RealBackendCommandStepResult
  | RealBackendPreviewStepResult
  | RealBackendSnapshotStepResult
  | RealBackendDebugContextStepResult;

export interface RealBackendScenarioResponse {
  readonly ids: {
    readonly account_id: string;
    readonly trip_id: string;
    readonly plan_id: string;
    readonly budget_id: string;
    readonly place_sensoji_id: string;
    readonly place_backup_id: string;
    readonly wishlist_sensoji_id: string;
    readonly wishlist_backup_id: string;
    readonly item_morning_id: string;
    readonly item_midday_id: string;
    readonly item_instant_id: string;
    readonly item_day3_id: string;
    readonly item_relative_id: string;
    readonly booking_cancelled_id: string;
    readonly booking_nr_id: string;
  };
  readonly initial_snapshot: SyncSnapshotResponseDto;
  readonly step_results: readonly RealBackendStepResult[];
}

function resolveBackendPython(): {
  readonly pythonExe: string;
  readonly backendDir: string;
  readonly backendSrc: string;
} {
  const repoRoot = path.resolve(__dirname, "../../../..");
  const backendDir = path.join(repoRoot, "backend");
  const winPython = path.join(backendDir, ".venv", "Scripts", "python.exe");
  const posixPython = path.join(backendDir, ".venv", "bin", "python");
  const pythonExe = fs.existsSync(winPython)
    ? winPython
    : fs.existsSync(posixPython)
      ? posixPython
      : process.platform === "win32"
        ? "python"
        : "python3";
  return { pythonExe, backendDir, backendSrc: path.join(backendDir, "src") };
}

const PYTHON_REAL_BACKEND_RUNNER = `
import asyncio
import json
import sys
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timezone
from types import TracebackType
from typing import Any, Self
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from tests.api._in_memory_r1_1 import (
    InMemoryExecutionRepo,
    InMemoryExplorationRepo,
    InMemoryFinanceRepo,
    InMemoryItineraryRepo,
    InMemoryMapProviderCacheRepo,
    InMemoryPlacesRepo,
    InMemoryR11State,
)
from travel_partner.core.auth import (
    AuthorizationRequest,
    Authorizer,
    Principal,
    derive_actor_key,
    derive_external_identity_hash,
    derive_external_session_hash,
    require_authorized,
)
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import (
    IdempotencyExecutionResult,
    IdempotencyFingerprint,
    OutboxMessageInput,
    RedactingBookingRefProtector,
)
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.accounts.domain.entities import (
    Account,
    AccountSession,
    AccountStatus,
    SessionStatus,
)
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.finance.domain.money import CURRENCY_REGISTRY_VERSION
from travel_partner.modules.finance.domain.records import (
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.application.service import ItineraryService
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredNeedsReviewEntry,
    StoredScheduleItem,
    StoredTripLeg,
    StoredTripPlan,
    deterministic_schedule_item_uuid,
)
from travel_partner.modules.itinerary.domain.temporal import ZoneInfoTzProvider
from travel_partner.modules.places.domain.entities import (
    StoredPlace,
    StoredTripWishlistItem,
)
from travel_partner.modules.sync.application.ports import (
    DuplicateTripIdentifierError,
    SyncIdempotentHandler,
)
from travel_partner.modules.sync.application.service import (
    ExecuteSyncCommandInput,
    SyncService,
    SyncTripPayloadInput,
)
from travel_partner.modules.sync.domain.entities import (
    ZERO_CURSOR,
    EntitlementEvent,
    SyncChange,
    SyncChangeType,
    SyncCommandType,
    SyncCursor,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipRole,
    MembershipStatus,
    Trip,
    TripListCursor,
    TripMembership,
    TripMode,
    TripStatus,
    format_utc_iso,
    trip_scope_id,
)


class _PureAccountsStore:
    def __init__(self) -> None:
        self.accounts: dict[UUID, Account] = {}
        self.sessions: dict[UUID, AccountSession] = {}
        self.audit_events: list[dict[str, Any]] = []


class _PureAccountRepo:
    def __init__(self, accounts: dict[UUID, Account], ext_hash_getter: Any, account_id_getter: Any) -> None:
        self._accounts = accounts
        self._ext_hash_getter = ext_hash_getter
        self._account_id_getter = account_id_getter

    async def get_by_id(self, account_id: UUID) -> Account | None:
        return self._accounts.get(account_id)

    async def get_by_id_for_update(self, account_id: UUID) -> Account | None:
        return self._accounts.get(account_id)

    async def get_by_external_identity_hash(self, external_identity_hash: str) -> Account | None:
        for acct in self._accounts.values():
            if acct.external_identity_hash == external_identity_hash:
                return acct
        return None


class _PureSessionRepo:
    def __init__(self, sessions: dict[UUID, AccountSession], account_id_getter: Any) -> None:
        self._sessions = sessions
        self._account_id_getter = account_id_getter

    async def get_by_id(self, session_id: UUID) -> AccountSession | None:
        return self._sessions.get(session_id)

    async def get_by_id_for_account(
        self, *, account_id: UUID, session_id: UUID
    ) -> AccountSession | None:
        s = self._sessions.get(session_id)
        return s if s is not None and s.account_id == account_id else None

    async def get_by_external_hash(
        self, *, account_id: UUID, external_session_id_hash: str
    ) -> AccountSession | None:
        for s in self._sessions.values():
            if s.account_id == account_id and s.external_session_id_hash == external_session_id_hash:
                return s
        return None

    async def list_for_account(self, account_id: UUID) -> list[AccountSession]:
        return [s for s in self._sessions.values() if s.account_id == account_id]

    async def create_if_absent(self, session: AccountSession) -> AccountSession | None:
        if session.id in self._sessions:
            return None
        self._sessions[session.id] = session
        return session

    async def create_session(self, session: AccountSession) -> AccountSession:
        self._sessions[session.id] = session
        return session

    async def update_active_metadata(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
        device_id: str,
        device_label: str,
        last_seen_at: datetime,
        updated_at: datetime,
    ) -> AccountSession | None:
        _ = (account_id, device_id, device_label, last_seen_at, updated_at)
        return self._sessions.get(session_id)

    async def touch_last_seen(self, *, session_id: UUID, last_seen_at: datetime) -> None:
        _ = (session_id, last_seen_at)


class _PureSyncStore:
    def __init__(self, accounts_store: _PureAccountsStore) -> None:
        self.accounts_store = accounts_store
        self.trips: dict[UUID, Trip] = {}
        self.memberships: dict[tuple[str, UUID], TripMembership] = {}
        self.sync_changes: list[SyncChange] = []
        self.entitlement_events: list[EntitlementEvent] = []
        self.min_retained_cursor: SyncCursor = ZERO_CURSOR
        self.next_xid: int = 100
        self.next_change_seq: int = 0
        self.next_control_seq: int = 0
        self.idempotency: dict[tuple[str, str], dict[str, Any]] = {}
        self.r1_1 = InMemoryR11State()


class _PureSyncRepo:
    def __init__(
        self,
        *,
        trips: dict[UUID, Trip],
        memberships: dict[tuple[str, UUID], TripMembership],
        sync_changes: list[SyncChange],
        entitlement_events: list[EntitlementEvent],
        store: _PureSyncStore,
        tx_xid: int,
        account_id_getter: Any,
    ) -> None:
        self._trips = trips
        self._memberships = memberships
        self._sync_changes = sync_changes
        self._entitlement_events = entitlement_events
        self._store = store
        self._tx_xid = tx_xid
        self._account_id_getter = account_id_getter

    def _trip_visible(self, trip: Trip, acct_id: UUID | None) -> bool:
        if acct_id is None or trip.owner_account_id != acct_id:
            return False
        mem = self._memberships.get((trip.scope_id, acct_id))
        return not (mem is not None and mem.status == MembershipStatus.REVOKED)

    async def get_active_by_id(
        self, *, owner_account_id: UUID, trip_id: UUID
    ) -> tuple[Trip, TripMembership] | None:
        if self._account_id_getter() != owner_account_id:
            return None
        trip = self._trips.get(trip_id)
        if trip is None or trip.owner_account_id != owner_account_id or trip.deleted_at is not None:
            return None
        mem = self._memberships.get((trip.scope_id, owner_account_id))
        if mem is None or mem.status != MembershipStatus.ACTIVE:
            return None
        return trip, mem

    async def get_membership(self, *, scope_id: str, account_id: UUID) -> TripMembership | None:
        if self._account_id_getter() != account_id:
            return None
        return self._memberships.get((scope_id, account_id))

    async def list_active_memberships(self, *, account_id: UUID) -> list[TripMembership]:
        if self._account_id_getter() != account_id:
            return []
        found = [
            m
            for m in self._memberships.values()
            if m.account_id == account_id and m.status == MembershipStatus.ACTIVE
        ]
        found.sort(key=lambda m: m.scope_id)
        return found

    async def get_trip_by_id(self, *, trip_id: UUID) -> Trip | None:
        trip = self._trips.get(trip_id)
        if trip is None or not self._trip_visible(trip, self._account_id_getter()):
            return None
        return trip

    async def get_trip_for_update(self, *, trip_id: UUID) -> Trip | None:
        return await self.get_trip_by_id(trip_id=trip_id)

    async def list_visible_trips(self) -> list[Trip]:
        acct_id = self._account_id_getter()
        found = [t for t in self._trips.values() if self._trip_visible(t, acct_id)]
        found.sort(key=lambda t: str(t.id))
        return found

    async def create_trip(self, trip: Trip) -> Trip:
        if trip.id in self._trips:
            raise DuplicateTripIdentifierError("Duplicate trip UUID")
        self._trips[trip.id] = trip
        return trip

    async def create_membership(self, membership: TripMembership) -> TripMembership:
        self._memberships[(membership.scope_id, membership.account_id)] = membership
        return membership

    async def update_trip(self, trip: Trip) -> Trip:
        self._trips[trip.id] = trip
        return trip

    async def append_sync_change(
        self,
        *,
        scope_id: str,
        entity_type: str,
        entity_id: UUID,
        change_type: str,
        entity_version: int,
        origin_operation_id: str,
        payload_json: dict[str, Any],
        occurred_at: datetime,
    ) -> SyncChange:
        self._store.next_change_seq += 1
        ch = SyncChange(
            change_seq=self._store.next_change_seq,
            commit_xid=self._tx_xid,
            scope_id=scope_id,
            entity_type=entity_type,
            entity_id=entity_id,
            change_type=SyncChangeType(change_type),
            entity_version=entity_version,
            origin_operation_id=origin_operation_id,
            payload_json=dict(payload_json),
            occurred_at=occurred_at,
        )
        self._sync_changes.append(ch)
        return ch

    async def append_entitlement_event(
        self,
        *,
        target_account_id: UUID,
        scope_id: str,
        scope_version: int,
        key_epoch: int,
        status: str,
        occurred_at: datetime,
    ) -> EntitlementEvent:
        self._store.next_control_seq += 1
        ev = EntitlementEvent(
            control_seq=self._store.next_control_seq,
            commit_xid=self._tx_xid,
            target_account_id=target_account_id,
            scope_id=scope_id,
            scope_version=scope_version,
            key_epoch=key_epoch,
            status=MembershipStatus(status),
            occurred_at=occurred_at,
        )
        self._entitlement_events.append(ev)
        return ev

    async def get_snapshot_xmin(self) -> int:
        return self._store.next_xid + 1

    async def get_min_retained_cursor(self) -> SyncCursor:
        return self._store.min_retained_cursor

    async def list_entitlement_events_since(
        self, *, safe_xmin: int, after_cursor: SyncCursor
    ) -> list[EntitlementEvent]:
        acct_id = self._account_id_getter()
        rows = [
            ev
            for ev in self._entitlement_events
            if ev.target_account_id == acct_id
            and ev.commit_xid < safe_xmin
            and (ev.commit_xid, ev.control_seq) > (after_cursor.xid, after_cursor.seq)
        ]
        rows.sort(key=lambda ev: (ev.commit_xid, ev.control_seq))
        return rows

    async def list_sync_changes_since(
        self,
        *,
        safe_xmin: int,
        after_cursor: SyncCursor,
        limit: int,
        entity_types: tuple[str, ...] | None = None,
    ) -> list[SyncChange]:
        acct_id = self._account_id_getter()
        rows = [
            ch
            for ch in self._sync_changes
            if acct_id is not None
            and self._memberships.get((ch.scope_id, acct_id)) is not None
            and self._memberships[(ch.scope_id, acct_id)].status == MembershipStatus.ACTIVE
            and ch.commit_xid < safe_xmin
            and (ch.commit_xid, ch.change_seq) > (after_cursor.xid, after_cursor.seq)
            and (entity_types is None or ch.entity_type in entity_types)
        ]
        rows.sort(key=lambda ch: (ch.commit_xid, ch.change_seq))
        return rows[:limit]

    async def get_sync_change_by_seq(self, *, change_seq: int) -> SyncChange | None:
        for ch in self._sync_changes:
            if ch.change_seq == change_seq:
                return ch
        return None

    async def get_latest_safe_change_cursor(
        self, *, safe_xmin: int, entity_types: tuple[str, ...] | None = None
    ) -> SyncCursor:
        rows = await self.list_sync_changes_since(
            safe_xmin=safe_xmin, after_cursor=ZERO_CURSOR, limit=10_000, entity_types=entity_types
        )
        return SyncCursor(rows[-1].commit_xid, rows[-1].change_seq) if rows else ZERO_CURSOR

    async def get_latest_safe_control_cursor(self, *, safe_xmin: int) -> SyncCursor:
        rows = await self.list_entitlement_events_since(
            safe_xmin=safe_xmin, after_cursor=ZERO_CURSOR
        )
        return SyncCursor(rows[-1].commit_xid, rows[-1].control_seq) if rows else ZERO_CURSOR


class _PureSyncUoW:
    def __init__(self, store: _PureSyncStore, principal: Principal) -> None:
        self._store = store
        self._ext_hash = derive_external_identity_hash(principal.issuer, principal.subject)
        self._account_id = UUID(principal.internal_account_id) if principal.internal_account_id else None
        self._committed = False

    async def elevate_to_account(self, principal: Principal) -> None:
        assert principal.internal_account_id is not None
        self._account_id = UUID(principal.internal_account_id)

    async def enqueue_outbox(self, message: OutboxMessageInput) -> None:
        if any(m["dedup_key"] == message.dedup_key for m in self._staged_outbox):
            return
        self._staged_outbox.append({
            "event_type": message.event_type,
            "dedup_key": message.dedup_key,
            "aggregate_type": message.aggregate_type,
            "aggregate_id": message.aggregate_id,
            "payload": dict(message.payload),
            "status": "PENDING",
            "available_at": message.available_at,
            "operation_id": message.operation_id,
        })

    async def cancel_pending_outbox(
        self, *, aggregate_type: str, aggregate_id: str, dedup_prefix: str | None = None
    ) -> int:
        count = 0
        for row in self._staged_outbox:
            if (
                row["aggregate_type"] == aggregate_type
                and row["aggregate_id"] == aggregate_id
                and row["status"] == "PENDING"
                and (dedup_prefix is None or str(row["dedup_key"]).startswith(dedup_prefix))
            ):
                row["status"] = "CANCELLED"
                count += 1
        return count

    async def record_audit(self, **kwargs: Any) -> None:
        self._staged_audits.append(dict(kwargs))

    async def commit(self) -> None:
        self._store.accounts_store.accounts = dict(self._staged_accounts)
        self._store.accounts_store.sessions = dict(self._staged_sessions)
        self._store.trips = dict(self._staged_trips)
        self._store.memberships = dict(self._staged_memberships)
        self._store.sync_changes = list(self._staged_changes)
        self._store.entitlement_events = list(self._staged_events)
        self._store.r1_1.routes = dict(self._staged_routes)
        self._store.r1_1.plans = dict(self._staged_plans)
        self._store.r1_1.fx_snapshots = dict(self._staged_fx)
        self._store.r1_1.budgets = dict(self._staged_budgets)
        self._store.r1_1.forecast_history = {k: list(v) for k, v in self._staged_history.items()}
        self._store.r1_1.estimates = {k: list(v) for k, v in self._staged_estimates.items()}
        self._store.r1_1.booking_commitments = {k: list(v) for k, v in self._staged_commitments.items()}
        self._store.r1_1.bookings = dict(self._staged_bookings)
        self._store.r1_1.schedule_items = dict(self._staged_schedule_items)
        self._store.r1_1.trip_lodgings = dict(self._staged_lodgings)
        self._store.r1_1.checklist_items = dict(self._staged_checklist)
        self._store.r1_1.places = dict(self._staged_places)
        self._store.r1_1.wishlist_items = dict(self._staged_wishlist)
        self._store.r1_1.map_cache = dict(self._staged_map_cache)
        self._store.r1_1.outbox_messages = [dict(m) for m in self._staged_outbox]
        self._store.accounts_store.audit_events.extend(self._staged_audits)
        self._committed = True

    async def rollback(self) -> None:
        self._staged_audits.clear()

    async def __aenter__(self) -> Self:
        self._store.next_xid += 1
        tx_xid = self._store.next_xid
        self._staged_accounts = dict(self._store.accounts_store.accounts)
        self._staged_sessions = dict(self._store.accounts_store.sessions)
        self._staged_trips = dict(self._store.trips)
        self._staged_memberships = dict(self._store.memberships)
        self._staged_changes = list(self._store.sync_changes)
        self._staged_events = list(self._store.entitlement_events)
        self._staged_routes = dict(self._store.r1_1.routes)
        self._staged_plans = dict(self._store.r1_1.plans)
        self._staged_fx = dict(self._store.r1_1.fx_snapshots)
        self._staged_budgets = dict(self._store.r1_1.budgets)
        self._staged_history = {k: list(v) for k, v in self._store.r1_1.forecast_history.items()}
        self._staged_estimates = {k: list(v) for k, v in self._store.r1_1.estimates.items()}
        self._staged_commitments = {k: list(v) for k, v in self._store.r1_1.booking_commitments.items()}
        self._staged_bookings = dict(self._store.r1_1.bookings)
        self._staged_schedule_items = dict(self._store.r1_1.schedule_items)
        self._staged_lodgings = dict(self._store.r1_1.trip_lodgings)
        self._staged_checklist = dict(self._store.r1_1.checklist_items)
        self._staged_places = dict(self._store.r1_1.places)
        self._staged_wishlist = dict(self._store.r1_1.wishlist_items)
        self._staged_map_cache = dict(self._store.r1_1.map_cache)
        self._staged_outbox = [dict(m) for m in self._store.r1_1.outbox_messages]
        self._staged_audits: list[dict[str, Any]] = []
        self._committed = False
        self.accounts = _PureAccountRepo(self._staged_accounts, lambda: self._ext_hash, lambda: self._account_id)
        self.sessions = _PureSessionRepo(self._staged_sessions, lambda: self._account_id)
        self.sync = _PureSyncRepo(
            trips=self._staged_trips,
            memberships=self._staged_memberships,
            sync_changes=self._staged_changes,
            entitlement_events=self._staged_events,
            store=self._store,
            tx_xid=tx_xid,
            account_id_getter=lambda: self._account_id,
        )
        self.trips = self.sync
        self.exploration = InMemoryExplorationRepo(
            routes=self._staged_routes, memberships=self._staged_memberships, account_id_getter=lambda: self._account_id
        )
        self.itinerary = InMemoryItineraryRepo(
            plans=self._staged_plans,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
            bookings=self._staged_bookings,
            schedule_items=self._staged_schedule_items,
            trip_lodgings=self._staged_lodgings,
            places=self._staged_places,
        )
        self.finance = InMemoryFinanceRepo(
            fx_snapshots=self._staged_fx,
            budgets=self._staged_budgets,
            forecast_history=self._staged_history,
            estimates=self._staged_estimates,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
            booking_commitments=self._staged_commitments,
        )
        self.places = InMemoryPlacesRepo(
            places=self._staged_places,
            wishlist_items=self._staged_wishlist,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
        )
        self.execution = InMemoryExecutionRepo(
            checklist_items=self._staged_checklist,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
        )
        self.cache = InMemoryMapProviderCacheRepo(self._staged_map_cache)
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: TracebackType | None) -> None:
        if not self._committed:
            await self.rollback()


class _PureUoWFactory:
    def __init__(self, store: _PureSyncStore) -> None:
        self._store = store

    def open_for_principal(self, principal: Principal) -> _PureSyncUoW:
        return _PureSyncUoW(self._store, principal)

    def open_repeatable_read_for_principal(self, principal: Principal) -> _PureSyncUoW:
        return _PureSyncUoW(self._store, principal)


class _PureIdempotencyCoordinator:
    def __init__(self, store: _PureSyncStore, uow_factory: _PureUoWFactory) -> None:
        self._store = store
        self._uow_factory = uow_factory

    async def execute(
        self,
        *,
        principal: Principal,
        authorizer: Authorizer,
        authorization_request: AuthorizationRequest,
        operation_id: str,
        device_id: str,
        fingerprint: IdempotencyFingerprint,
        retention_days: int,
        response_retention_days: int,
        handler: SyncIdempotentHandler,
    ) -> IdempotencyExecutionResult:
        _ = (device_id, retention_days, response_retention_days)
        await require_authorized(authorizer, authorization_request)
        actor_id = derive_actor_key(principal)
        key = (actor_id, operation_id)
        existing = self._store.idempotency.get(key)
        if existing is not None:
            if existing["fingerprint"] != fingerprint:
                raise AppError(code=ErrorCode.IDEMPOTENCY_MISMATCH, detail="Idempotency mismatch.")
            return IdempotencyExecutionResult(
                operation_id=operation_id,
                actor_id=actor_id,
                status_code=int(existing["status_code"]),
                response_payload=dict(existing["response_payload"]),
                replayed=True,
                fingerprint=fingerprint,
            )
        async with self._uow_factory.open_for_principal(principal) as uow:
            out = await handler(uow)
            safe = dict(out.response_payload)
            await uow.commit()
        self._store.idempotency[key] = {
            "status": "COMPLETED",
            "fingerprint": fingerprint,
            "status_code": out.status_code,
            "response_payload": safe,
        }
        return IdempotencyExecutionResult(
            operation_id=operation_id,
            actor_id=actor_id,
            status_code=out.status_code,
            response_payload=safe,
            replayed=False,
            fingerprint=fingerprint,
        )


_ERROR_HTTP_STATUS = {
    ErrorCode.INVALID_HOST: 400,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.SESSION_REVOKED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.REPREVIEW_REQUIRED: 409,
    ErrorCode.IDEMPOTENCY_MISMATCH: 409,
    ErrorCode.IDEMPOTENCY_IN_PROGRESS: 409,
    ErrorCode.SYNC_OPERATION_EXPIRED: 409,
    ErrorCode.QUOTA_EXCEEDED: 409,
    ErrorCode.SYNC_CURSOR_EXPIRED: 410,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.SYNC_PROTOCOL_UNSUPPORTED: 426,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.INTERNAL_ERROR: 500,
    ErrorCode.DEPENDENCY_UNAVAILABLE: 503,
    ErrorCode.PROVIDER_UNAVAILABLE: 503,
    ErrorCode.READINESS_UNWIRED: 503,
    ErrorCode.AUTH_NOT_CONFIGURED: 503,
}


def _http_status_for_error(exc: AppError) -> int:
    if exc.status_code is not None:
        return int(exc.status_code)
    return _ERROR_HTTP_STATUS.get(exc.code, 500)


def _serialize_snapshot_v3(snap: Any) -> dict[str, Any]:
    return {
        "protocol_version": snap.protocol_version,
        "snapshot_cursor": snap.snapshot_cursor,
        "latest_control_cursor": snap.latest_control_cursor,
        "generated_at": format_utc_iso(snap.generated_at),
        "checksum_sha256": snap.checksum_sha256,
        "authorized_scopes": [
            {
                "scope_id": m.scope_id,
                "scope_version": m.scope_version,
                "key_epoch": m.key_epoch,
            }
            for m in snap.authorized_scopes
        ],
        "items": [t.to_v3_sync_dto() for t in snap.items],
        "tombstones": [
            {
                "id": str(t.id),
                "scope_id": t.scope_id,
                "version": t.version,
                "deleted_at": format_utc_iso(t.deleted_at) if t.deleted_at else None,
                "updated_at": format_utc_iso(t.updated_at),
            }
            for t in snap.tombstones
        ],
        "candidate_routes": [r.to_sync_dto() for r in snap.candidate_routes],
        "candidate_route_tombstones": [r.to_tombstone_dto() for r in snap.candidate_route_tombstones],
        "trip_plans": [p.to_sync_dto() for p in snap.trip_plans],
        "trip_budgets": [b.to_sync_dto() for b in snap.trip_budgets],
        "places": [p.to_sync_dto() for p in snap.places],
        "wishlist_items": [w.to_sync_dto() for w in snap.wishlist_items],
        "wishlist_item_tombstones": [w.to_tombstone_dto() for w in snap.wishlist_item_tombstones],
        "bookings": [b.to_sync_dto() for b in snap.bookings],
        "booking_tombstones": [b.to_tombstone_dto() for b in snap.booking_tombstones],
        "schedule_items": [s.to_sync_dto() for s in snap.schedule_items],
        "schedule_item_tombstones": [s.to_tombstone_dto() for s in snap.schedule_item_tombstones],
        "trip_lodgings": [lg.to_sync_dto() for lg in snap.trip_lodgings],
        "trip_lodging_tombstones": [lg.to_tombstone_dto() for lg in snap.trip_lodging_tombstones],
        "checklist_items": [c.to_sync_dto() for c in snap.checklist_items],
        "checklist_item_tombstones": [c.to_tombstone_dto() for c in snap.checklist_item_tombstones],
    }


def _parse_iso_utc(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC)


async def _main() -> None:
    inp = json.loads(sys.stdin.read())
    scenario = inp["scenario"]
    tzdb_ver = str(inp.get("tzdb_version") or "iana-2026f")
    now = _parse_iso_utc(inp.get("now_utc") or "2026-06-01T00:00:00Z")

    account_id = UUID("11111111-1111-4111-8111-111111111111")
    session_id = UUID("11111111-1111-4111-8111-111111111199")
    trip_id = UUID("22222222-2222-4222-8222-222222222222")
    plan_id = UUID("33333333-3333-4333-8333-333333333333")
    budget_id = UUID("44444444-4444-4444-8444-444444444444")
    place_sensoji_id = UUID("55555555-5555-4555-8555-555555555551")
    place_backup_id = UUID("55555555-5555-4555-8555-555555555552")
    wl_sensoji_id = UUID("66666666-6666-4666-8666-666666666661")
    wl_backup_id = UUID("66666666-6666-4666-8666-666666666662")
    item_morning_id = UUID("77777777-7777-4777-8777-777777777771")
    item_midday_id = UUID("77777777-7777-4777-8777-777777777772")
    item_instant_id = UUID("77777777-7777-4777-8777-777777777773")
    item_day3_id = UUID("77777777-7777-4777-8777-777777777775")
    item_relative_id = UUID("77777777-7777-4777-8777-777777777774")
    booking_cancelled_id = UUID("88888888-8888-4888-8888-888888888882")
    booking_nr_id = UUID("88888888-8888-4888-8888-888888888883")

    scope_id = trip_scope_id(trip_id)
    issuer = "https://auth.travelpartner.test"
    subject = "sub-b4-regression"
    ext_hash = derive_external_identity_hash(issuer, subject)

    accounts_store = _PureAccountsStore()
    accounts_store.accounts[account_id] = Account(
        id=account_id,
        issuer=issuer,
        external_subject=subject,
        external_identity_hash=ext_hash,
        display_name="B4 Tester",
        preferred_locale="en-US",
        preferred_currency="JPY",
        home_timezone="Asia/Tokyo",
        status=AccountStatus.ACTIVE,
        deletion_requested_at=None,
        session_epoch=1,
        session_revoked_before_utc=None,
        version=1,
        created_at=now,
        updated_at=now,
    )
    accounts_store.sessions[session_id] = AccountSession(
        id=session_id,
        account_id=account_id,
        external_session_id_hash=derive_external_session_hash(issuer, "ext-sess-1"),
        device_id="device-b4-regression",
        device_label="Test Device",
        status=SessionStatus.ACTIVE,
        last_seen_at=now,
        revoked_at=None,
        created_at=now,
        updated_at=now,
    )
    principal = Principal(
        issuer=issuer,
        subject=subject,
        session_id="ext-sess-1",
        scopes=frozenset({"sync", "trips"}),
        internal_account_id=str(account_id),
        issued_at=now,
        token_role="authenticated",
    )

    store = _PureSyncStore(accounts_store)
    trip_status = TripStatus.COMPLETED if scenario == "completed_trip_execution" else TripStatus.PLANNING
    trip = Trip(
        id=trip_id,
        owner_account_id=account_id,
        scope_id=scope_id,
        mode=TripMode.SOLO,
        status=trip_status,
        title="Tokyo B4 Real Round-Trip",
        destination_summary="Tokyo, Japan",
        notes="Real server state",
        base_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        expected_travelers=1,
        start_timezone="Asia/Tokyo",
        end_timezone="Asia/Tokyo",
        start_at_utc=_parse_iso_utc("2026-06-01T00:00:00Z"),
        end_at_utc=_parse_iso_utc("2026-06-05T14:00:00Z"),
        version=2,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    store.trips[trip_id] = trip
    store.memberships[(scope_id, account_id)] = TripMembership(
        scope_id=scope_id,
        account_id=account_id,
        trip_id=trip_id,
        role=MembershipRole.OWNER,
        status=MembershipStatus.ACTIVE,
        scope_version=1,
        key_epoch=1,
        created_at=now,
        updated_at=now,
    )

    leg_tokyo = StoredTripLeg(
        id=UUID("00000000-0000-4000-8000-000000000101"),
        plan_id=plan_id,
        leg_key="leg-tokyo",
        position=0,
        city_code="tokyo",
        country_code="JP",
        timezone="Asia/Tokyo",
        start_day=1,
        end_day=5,
        nights=4,
        started=False,
        estimated_minor=20000,
        source_stop_key="stop-tokyo",
        transport_settings_json=None,
    )
    dt_kamakura = StoredDayTripDestination(
        id=UUID("00000000-0000-4000-8000-000000000102"),
        plan_id=plan_id,
        day_trip_key="dt-kamakura",
        base_leg_key="leg-tokyo",
        city_code="kamakura",
        country_code="JP",
        scheduled_day=3,
        return_minute_of_day=1080,
        place_ids=(),
        estimated_minor=5000,
        notes="",
    )
    needs_review_entries: tuple[StoredNeedsReviewEntry, ...] = ()
    if scenario == "needs_review_booking":
        needs_review_entries = (
            StoredNeedsReviewEntry(
                id=UUID("00000000-0000-4000-8000-000000000199"),
                plan_id=plan_id,
                entry_key="nr-bk-detached",
                source_kind="HARD_BOOKING",
                source_id="bk-detached",
                reason="ROUTE_CHANGED",
                original_target_id="leg-tokyo",
                resolution_status="OPEN",
                resolved_at=None,
            ),
        )

    plan = StoredTripPlan(
        id=plan_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        plan_revision=3,
        plan_revision_id=f"{plan_id}-rev-3",
        rule_set_version="route-rules/v1",
        total_days=5,
        expected_travelers=1,
        start_boundary=None,
        end_boundary=None,
        day_budget_contexts=(),
        wishlist_place_ids=(str(place_sensoji_id), str(place_backup_id)),
        bookings=(),
        schedule_items=(),
        source_candidate_route_id=None,
        legs=(leg_tokyo,),
        inter_leg_transits=(),
        boundary_transits=(),
        day_trips=(dt_kamakura,),
        needs_review=needs_review_entries,
        materialized_events=(),
        created_at=now,
        updated_at=now,
    )
    store.r1_1.plans[plan_id] = plan

    fx_jpy = StoredFxRateSnapshot(
        id=UUID("44444444-4444-4444-8444-444444444401"),
        owner_account_id=account_id,
        trip_id=trip_id,
        scope_id=scope_id,
        snapshot_key="fx-jpy-1",
        base_currency="JPY",
        quote_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        rate="1",
        source_type="MANUAL_OVERRIDE",
        source_ref="same-currency",
        rounding_mode="ROUND_HALF_EVEN",
        observed_at_utc=now,
        created_at=now,
    )
    store.r1_1.fx_snapshots[fx_jpy.id] = fx_jpy

    est_activity = StoredBudgetEstimateItem(
        id=UUID("44444444-4444-4444-8444-444444444411"),
        budget_state_id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        estimate_key="est-activity",
        level="DESTINATION_MAIN_STOP",
        source_ref_id="leg-tokyo",
        category="SIGHTSEEING",
        unit_basis="GROUP_FLAT",
        unit_amount_minor=1500,
        days_applied=1,
        nights_applied=0,
        room_capacity=1,
        vehicle_capacity=1,
        trips_count=1,
        source_amount_minor=1500,
        source_currency="JPY",
        converted_trip_minor=1500,
        trip_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        fx_snapshot_id=fx_jpy.id,
        fx_snapshot=fx_jpy,
        included_in_main_ticket=False,
        country_code="JP",
        is_reentry_surcharge=False,
        is_active=True,
        notes="",
        created_at=now,
        updated_at=now,
    )
    est_transit = StoredBudgetEstimateItem(
        id=UUID("44444444-4444-4444-8444-444444444412"),
        budget_state_id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        estimate_key="est-local-transit",
        level="DESTINATION_MAIN_STOP",
        source_ref_id="leg-tokyo",
        category="LOCAL_TRANSIT",
        unit_basis="GROUP_FLAT",
        unit_amount_minor=3000,
        days_applied=1,
        nights_applied=0,
        room_capacity=1,
        vehicle_capacity=1,
        trips_count=1,
        source_amount_minor=3000,
        source_currency="JPY",
        converted_trip_minor=3000,
        trip_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        fx_snapshot_id=fx_jpy.id,
        fx_snapshot=fx_jpy,
        included_in_main_ticket=False,
        country_code="JP",
        is_reentry_surcharge=False,
        is_active=True,
        notes="",
        created_at=now,
        updated_at=now,
    )
    est_included = StoredBudgetEstimateItem(
        id=UUID("44444444-4444-4444-8444-444444444413"),
        budget_state_id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        estimate_key="est-included-transit",
        level="INTERNAL_TRANSIT",
        source_ref_id="tr-main",
        category="INTER_LEG_TRANSIT",
        unit_basis="GROUP_FLAT",
        unit_amount_minor=0,
        days_applied=1,
        nights_applied=0,
        room_capacity=1,
        vehicle_capacity=1,
        trips_count=1,
        source_amount_minor=0,
        source_currency="JPY",
        converted_trip_minor=0,
        trip_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        fx_snapshot_id=fx_jpy.id,
        fx_snapshot=fx_jpy,
        included_in_main_ticket=True,
        country_code="JP",
        is_reentry_surcharge=False,
        is_active=True,
        notes="",
        created_at=now,
        updated_at=now,
    )
    init_rev = StoredForecastRevisionSnapshot(
        id=UUID("44444444-4444-4444-8444-444444444421"),
        budget_state_id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        revision=1,
        recorded_at_utc=now,
        reason="INITIAL_FINALIZATION",
        forecast_total_minor=4500,
        unbooked_estimates_minor=4500,
        confirmed_bookings_minor=0,
        created_at=now,
    )
    budget = StoredTripBudgetState(
        id=budget_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        trip_currency="JPY",
        currency_registry_version=CURRENCY_REGISTRY_VERSION,
        initial_target_budget_status="SET",
        initial_target_budget_minor=50000,
        baseline_set_at_utc=now,
        baseline_source_revision=1,
        forecast_revision=1,
        estimates=(est_activity, est_transit, est_included),
        forecast_history=(init_rev,),
        booking_commitments=(),
        version=1,
        created_at=now,
        updated_at=now,
    )
    store.r1_1.budgets[budget_id] = budget
    store.r1_1.estimates[budget_id] = [est_activity, est_transit, est_included]
    store.r1_1.forecast_history[budget_id] = [init_rev]
    store.r1_1.booking_commitments[budget_id] = []

    place_sensoji = StoredPlace(
        id=place_sensoji_id,
        owner_account_id=account_id,
        display_name="Senso-ji Temple",
        native_name=None,
        normalized_name="senso-ji temple",
        city="Tokyo",
        city_key="tokyo",
        country_code="JP",
        iana_timezone="Asia/Tokyo",
        address="2-3-1 Asakusa, Taito City, Tokyo",
        category="attraction",
        latitude=35.7147651,
        longitude=139.7966553,
        source_type="MANUAL_USER",
        source_ref=None,
        attribution_text=None,
        is_verified=False,
        opening_hours={"weekly": {"tue": "06:00-17:00", "wed": "06:00-17:00"}},
        observed_at_utc=now,
        expires_at_utc=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
        requires_advance_booking=False,
        advance_booking_lead_days=None,
        suggested_duration_minutes=None,
        peak_hours=None,
    )
    place_backup = StoredPlace(
        id=place_backup_id,
        owner_account_id=account_id,
        display_name="Tokyo National Museum",
        native_name=None,
        normalized_name="tokyo national museum",
        city="Tokyo",
        city_key="tokyo",
        country_code="JP",
        iana_timezone="Asia/Tokyo",
        address="Ueno Park, Taito City, Tokyo",
        category="museum",
        latitude=35.7188351,
        longitude=139.7765215,
        source_type="MANUAL_USER",
        source_ref=None,
        attribution_text=None,
        is_verified=False,
        opening_hours={"is_24_7": True},
        observed_at_utc=now,
        expires_at_utc=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
        requires_advance_booking=False,
        advance_booking_lead_days=None,
        suggested_duration_minutes=None,
        peak_hours=None,
    )
    store.r1_1.places[place_sensoji_id] = place_sensoji
    store.r1_1.places[place_backup_id] = place_backup

    store.r1_1.wishlist_items[wl_sensoji_id] = StoredTripWishlistItem(
        id=wl_sensoji_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        place_id=place_sensoji_id,
        city_key="tokyo",
        priority="MUST_GO",
        leg_assignments=(("leg-tokyo", "SCHEDULED"),),
        opening_hours_override={
            "local_date": "2026-06-02",
            "reason": "extended_summer_hours",
            "is_closed": False,
            "windows": [{"start_minute": 360, "end_minute": 1140}],
        },
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    store.r1_1.wishlist_items[wl_backup_id] = StoredTripWishlistItem(
        id=wl_backup_id,
        trip_id=trip_id,
        scope_id=scope_id,
        owner_account_id=account_id,
        place_id=place_backup_id,
        city_key="tokyo",
        priority="BACKUP",
        leg_assignments=(("leg-tokyo", "UNSCHEDULED"),),
        opening_hours_override=None,
        notes="",
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )

    if scenario == "relative_only_no_tzdb":
        store.r1_1.schedule_items[item_relative_id] = StoredScheduleItem(
            id=item_relative_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            item_key="item-rel",
            sort_order=0,
            leg_key="leg-tokyo",
            day_trip_key=None,
            title="Unanchored Morning Walk",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            plan_status="SCHEDULED",
            execution_status="PLANNED",
            day_index=2,
            start_minute=600,
            end_minute=660,
            time_basis="RELATIVE_DAY",
            start_utc=None,
            end_utc=None,
            local_date=None,
            local_time=time(10, 0, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=None,
            fold=None,
            ambiguous_policy=None,
            nonexistent_policy=None,
            tzdb_version=None,
            duration_minutes=60,
            booking_id=None,
            booking_key=None,
            place_id=None,
            legacy_place_key=None,
            child_place_ids=(),
            participants=("owner",),
            meals_included=(),
            is_meal=False,
            is_must_go=False,
            indoor_suitable=True,
            dismissed_warnings=(),
            segment_transport=None,
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
    else:
        morning_tzdb = "iana-2025a" if scenario == "tokyo_historical_mixed_tzdb" else tzdb_ver
        midday_tzdb = "iana-2025b" if scenario == "tokyo_historical_mixed_tzdb" else tzdb_ver
        instant_tzdb = "iana-2025a" if scenario == "tokyo_historical_mixed_tzdb" else tzdb_ver
        day3_tzdb = "iana-2025a" if scenario == "tokyo_historical_mixed_tzdb" else tzdb_ver
        cancelled_bk_tzdb = "iana-2025a" if scenario == "tokyo_historical_mixed_tzdb" else tzdb_ver

        store.r1_1.schedule_items[item_morning_id] = StoredScheduleItem(
            id=item_morning_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            item_key="item-morning",
            sort_order=0,
            leg_key="leg-tokyo",
            day_trip_key=None,
            title="Senso-ji Morning Visit",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            plan_status="SCHEDULED",
            execution_status="PLANNED",
            day_index=2,
            start_minute=600,
            end_minute=660,
            time_basis="FIXED_LOCAL",
            start_utc=_parse_iso_utc("2026-06-02T01:00:00Z"),
            end_utc=_parse_iso_utc("2026-06-02T02:00:00Z"),
            local_date=date(2026, 6, 2),
            local_time=time(10, 0, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy="REJECT",
            nonexistent_policy="REJECT",
            tzdb_version=morning_tzdb,
            duration_minutes=60,
            booking_id=None,
            booking_key=None,
            place_id=place_sensoji_id,
            legacy_place_key=None,
            child_place_ids=(),
            participants=("owner",),
            meals_included=(),
            is_meal=False,
            is_must_go=True,
            indoor_suitable=False,
            dismissed_warnings=("fp-sample|PEAK_OVERLAP|rev-hash-1",),
            segment_transport=None,
            notes="Initial morning note",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        store.r1_1.schedule_items[item_midday_id] = StoredScheduleItem(
            id=item_midday_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            item_key="item-midday",
            sort_order=1,
            leg_key="leg-tokyo",
            day_trip_key=None,
            title="Asakusa Lunch",
            kind="SINGLE_PLACE",
            fixity="FLEXIBLE",
            plan_status="SCHEDULED",
            execution_status="PLANNED",
            day_index=2,
            start_minute=690,
            end_minute=750,
            time_basis="FIXED_LOCAL",
            start_utc=_parse_iso_utc("2026-06-02T02:30:00Z"),
            end_utc=_parse_iso_utc("2026-06-02T03:30:00Z"),
            local_date=date(2026, 6, 2),
            local_time=time(11, 30, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy="REJECT",
            nonexistent_policy="REJECT",
            tzdb_version=midday_tzdb,
            duration_minutes=60,
            booking_id=None,
            booking_key=None,
            place_id=None,
            legacy_place_key=None,
            child_place_ids=(),
            participants=("owner",),
            meals_included=(),
            is_meal=True,
            is_must_go=False,
            indoor_suitable=True,
            dismissed_warnings=(),
            segment_transport={
                "from_item_id": "item-morning",
                "mode": "PUBLIC_TRANSIT",
                "duration_minutes": 15,
                "cost_minor": "500",
                "cost_currency": "JPY",
                "source": "MANUAL_OVERRIDE",
            },
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        store.r1_1.schedule_items[item_instant_id] = StoredScheduleItem(
            id=item_instant_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            item_key="item-instant",
            sort_order=2,
            leg_key="leg-tokyo",
            day_trip_key=None,
            title="Fixed Express Boarding",
            kind="FREE_REST",
            fixity="PINNED",
            plan_status="SCHEDULED",
            execution_status="PLANNED",
            day_index=2,
            start_minute=960,
            end_minute=1020,
            time_basis="FIXED_INSTANT",
            start_utc=_parse_iso_utc("2026-06-02T07:00:00Z"),
            end_utc=_parse_iso_utc("2026-06-02T08:00:00Z"),
            local_date=date(2026, 6, 2),
            local_time=time(16, 0, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy=None,
            nonexistent_policy=None,
            tzdb_version=instant_tzdb,
            duration_minutes=60,
            booking_id=None,
            booking_key=None,
            place_id=None,
            legacy_place_key=None,
            child_place_ids=(),
            participants=("owner",),
            meals_included=(),
            is_meal=False,
            is_must_go=False,
            indoor_suitable=True,
            dismissed_warnings=(),
            segment_transport=None,
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        store.r1_1.schedule_items[item_day3_id] = StoredScheduleItem(
            id=item_day3_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            item_key="item-day3",
            sort_order=3,
            leg_key="leg-tokyo",
            day_trip_key=None,
            title="Day 3 Untouched Morning",
            kind="FREE_REST",
            fixity="FLEXIBLE",
            plan_status="SCHEDULED",
            execution_status="PLANNED",
            day_index=3,
            start_minute=540,
            end_minute=600,
            time_basis="FIXED_LOCAL",
            start_utc=_parse_iso_utc("2026-06-03T00:00:00Z"),
            end_utc=_parse_iso_utc("2026-06-03T01:00:00Z"),
            local_date=date(2026, 6, 3),
            local_time=time(9, 0, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy="REJECT",
            nonexistent_policy="REJECT",
            tzdb_version=day3_tzdb,
            duration_minutes=60,
            booking_id=None,
            booking_key=None,
            place_id=None,
            legacy_place_key=None,
            child_place_ids=(),
            participants=("owner",),
            meals_included=(),
            is_meal=False,
            is_must_go=False,
            indoor_suitable=True,
            dismissed_warnings=(),
            segment_transport=None,
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        # Include a CANCELLED booking to verify booking_revisions hash parity (B4-F1)!
        store.r1_1.bookings[booking_cancelled_id] = StoredBooking(
            id=booking_cancelled_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            booking_key="bk-old-cancelled",
            sort_order=0,
            title="Cancelled Old Ticket",
            is_hard_booking=True,
            target_kind="LEG",
            target_id="leg-tokyo",
            scheduled_day=2,
            status="CANCELLED",
            time_basis="FIXED_LOCAL",
            start_utc=_parse_iso_utc("2026-06-02T08:00:00Z"),
            end_utc=_parse_iso_utc("2026-06-02T09:00:00Z"),
            local_date=date(2026, 6, 2),
            local_time=time(17, 0, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy="REJECT",
            nonexistent_policy="REJECT",
            tzdb_version=cancelled_bk_tzdb,
            duration_minutes=60,
            check_in_buffer_minutes=0,
            provider_name="Old Provider",
            confirmation_ref_redacted="***0000",
            confirmation_ref_encrypted_or_redacted="***0000",
            source_amount_minor=None,
            source_currency=None,
            converted_trip_minor=None,
            trip_currency=None,
            fx_snapshot_id=None,
            linked_estimate_key=None,
            free_cancellation_deadline_utc=None,
            place_id=None,
            notes="",
            version=2,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )

    if scenario == "needs_review_booking":
        bk_nr = StoredBooking(
            id=booking_nr_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            booking_key="bk-detached",
            sort_order=1,
            title="Detached Tea Ceremony",
            is_hard_booking=True,
            target_kind="LEG",
            target_id="leg-tokyo",
            scheduled_day=2,
            status="NEEDS_REVIEW",
            time_basis="FIXED_LOCAL",
            start_utc=_parse_iso_utc("2026-06-02T06:00:00Z"),
            end_utc=_parse_iso_utc("2026-06-02T07:00:00Z"),
            local_date=date(2026, 6, 2),
            local_time=time(15, 0, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy="REJECT",
            nonexistent_policy="REJECT",
            tzdb_version=tzdb_ver,
            duration_minutes=60,
            check_in_buffer_minutes=15,
            provider_name="Kyoto Tea Co",
            confirmation_ref_redacted="***4321",
            confirmation_ref_encrypted_or_redacted="***4321",
            source_amount_minor=1200,
            source_currency="JPY",
            converted_trip_minor=1200,
            trip_currency="JPY",
            fx_snapshot_id=fx_jpy.id,
            linked_estimate_key="est-activity",
            free_cancellation_deadline_utc=None,
            place_id=None,
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        store.r1_1.bookings[booking_nr_id] = bk_nr
        from travel_partner.modules.finance.domain.records import StoredBudgetBookingCommitment
        nr_commit = StoredBudgetBookingCommitment(
            id=UUID("44444444-4444-4444-8444-444444444499"),
            budget_state_id=budget_id,
            booking_id=booking_nr_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            booking_key="bk-detached",
            status="CONFIRMED",
            source_amount_minor=1200,
            source_currency="JPY",
            converted_trip_minor=1200,
            trip_currency="JPY",
            currency_registry_version=CURRENCY_REGISTRY_VERSION,
            fx_snapshot_id=fx_jpy.id,
            fx_snapshot=fx_jpy,
            linked_estimate_key="est-activity",
            leg_key="leg-tokyo",
            country_code="JP",
            created_at=now,
            updated_at=now,
        )
        store.r1_1.booking_commitments[budget_id] = [nr_commit]
        store.r1_1.budgets[budget_id] = StoredTripBudgetState(
            id=budget.id,
            trip_id=budget.trip_id,
            scope_id=budget.scope_id,
            owner_account_id=budget.owner_account_id,
            trip_currency=budget.trip_currency,
            currency_registry_version=budget.currency_registry_version,
            initial_target_budget_status=budget.initial_target_budget_status,
            initial_target_budget_minor=budget.initial_target_budget_minor,
            baseline_set_at_utc=budget.baseline_set_at_utc,
            baseline_source_revision=budget.baseline_source_revision,
            forecast_revision=2,
            estimates=budget.estimates,
            forecast_history=budget.forecast_history,
            booking_commitments=(nr_commit,),
            version=2,
            created_at=budget.created_at,
            updated_at=now,
        )
        hb_nr_item_id = deterministic_schedule_item_uuid(plan_id, "hb:bk-detached")
        store.r1_1.schedule_items[hb_nr_item_id] = StoredScheduleItem(
            id=hb_nr_item_id,
            plan_id=plan_id,
            trip_id=trip_id,
            scope_id=scope_id,
            owner_account_id=account_id,
            item_key="hb:bk-detached",
            sort_order=3,
            leg_key="leg-tokyo",
            day_trip_key=None,
            title="Detached Tea Ceremony",
            kind="FREE_REST",
            fixity="HARD_BOOKING",
            plan_status="NEEDS_REVIEW",
            execution_status="PLANNED",
            day_index=2,
            start_minute=900,
            end_minute=960,
            time_basis="FIXED_LOCAL",
            start_utc=_parse_iso_utc("2026-06-02T06:00:00Z"),
            end_utc=_parse_iso_utc("2026-06-02T07:00:00Z"),
            local_date=date(2026, 6, 2),
            local_time=time(15, 0, 0),
            iana_timezone="Asia/Tokyo",
            offset_seconds=32400,
            fold=0,
            ambiguous_policy="REJECT",
            nonexistent_policy="REJECT",
            tzdb_version=tzdb_ver,
            duration_minutes=60,
            booking_id=booking_nr_id,
            booking_key="bk-detached",
            place_id=None,
            legacy_place_key=None,
            child_place_ids=(),
            participants=("owner",),
            meals_included=(),
            is_meal=False,
            is_must_go=False,
            indoor_suitable=None,
            dismissed_warnings=(),
            segment_transport=None,
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )

    tz_provider = ZoneInfoTzProvider(tzdb_version=tzdb_ver)
    clock = FixedClock(now)
    uow_factory = _PureUoWFactory(store)
    authorizer = R1PolicyAuthorizer()
    signer = PreviewTokenSigner.generate()
    protector = RedactingBookingRefProtector()

    sync_service = SyncService(
        uow_factory=uow_factory,
        idempotency_coordinator=_PureIdempotencyCoordinator(store, uow_factory),
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        booking_ref_protector=protector,
        tz_provider=tz_provider,
    )
    itinerary_service = ItineraryService(
        uow_factory=uow_factory,
        authorizer=authorizer,
        clock=clock,
        preview_token_signer=signer,
        tz_provider=tz_provider,
    )

    initial_snap = await sync_service.get_sync_snapshot(principal, protocol_version=3)
    step_results: list[dict[str, Any]] = []

    for step in inp.get("steps", []):
        kind = step["kind"]
        if kind == "snapshot_v3":
            snap = await sync_service.get_sync_snapshot(principal, protocol_version=3)
            step_results.append({"kind": "snapshot_v3", "snapshot": _serialize_snapshot_v3(snap)})
        elif kind == "debug_context":
            from travel_partner.modules.itinerary.application.execution_adapter import (
                build_authoritative_execution_context,
            )
            async with uow_factory.open_for_principal(principal) as uow:
                t_obj = store.trips[UUID(step["trip_id"])]
                p_obj = await uow.itinerary.get_plan_by_trip_id(trip_id=t_obj.id)
                assert p_obj is not None
                ctx_obj = build_authoritative_execution_context(
                    trip=t_obj,
                    plan=p_obj,
                    bookings=await uow.itinerary.list_bookings_for_plan(plan_id=p_obj.id),
                    schedule_items=await uow.itinerary.list_schedule_items_for_plan(plan_id=p_obj.id),
                    places=await uow.places.list_visible_places(),
                    wishlist_items=await uow.places.list_wishlist_items_for_trip(trip_id=t_obj.id),
                    tz_provider=tz_provider,
                )
            step_results.append({
                "kind": "debug_context",
                "canonical_context": ctx_obj.to_canonical_dict(tzdb_version=tz_provider.tzdb_version),
            })
        elif kind in ("preview_ripple", "preview_disruption", "preview_transport"):
            try:
                fn = (
                    itinerary_service.preview_ripple_shift
                    if kind == "preview_ripple"
                    else itinerary_service.preview_disruption_recovery
                    if kind == "preview_disruption"
                    else itinerary_service.preview_transport_switch
                )
                res = await fn(
                    principal,
                    trip_id=UUID(step["trip_id"]),
                    raw_request=step["request"],
                    raw_manual_travel_estimates=step.get("manual_travel_estimates"),
                    raw_manual_place_availabilities=step.get("manual_place_availabilities"),
                    raw_manual_opening_overrides=step.get("manual_opening_overrides"),
                    device_timezone=step.get("device_timezone") or "UTC",
                )
                step_results.append({
                    "kind": kind,
                    "ok": True,
                    "status_code": 200,
                    "error_code": None,
                    "blocking_reasons": [],
                    "preview": res.serialized,
                    "preview_token": res.signed_preview_token,
                    "tzdb_version": res.preview.tzdb_version,
                })
            except AppError as exc:
                ext = exc.extensions or {}
                step_results.append({
                    "kind": kind,
                    "ok": False,
                    "status_code": _http_status_for_error(exc),
                    "error_code": exc.code.value,
                    "blocking_reasons": list(ext.get("blocking_reasons") or []),
                    "preview": None,
                    "preview_token": None,
                    "tzdb_version": None,
                })
        elif kind == "apply_command":
            try:
                ack = await sync_service.execute_sync_command(
                    principal,
                    ExecuteSyncCommandInput(
                        operation_id=step["operation_id"],
                        device_id="device-b4-regression",
                        command_type=SyncCommandType(step["command_type"]),
                        entity_id=UUID(step["entity_id"]),
                        base_version=step.get("base_version"),
                        sync_protocol_version=int(step.get("sync_protocol_version") or 3),
                        client_created_at=_parse_iso_utc(step["client_created_at"]),
                        payload=SyncTripPayloadInput(),
                        raw_payload=step.get("payload") or {},
                    ),
                )
                server_trip_dto = store.trips[trip_id].to_v3_sync_dto()
                step_results.append({
                    "kind": "apply_command",
                    "ok": True,
                    "status_code": ack.status_code,
                    "error_code": None,
                    "detail": None,
                    "blocking_reasons": [],
                    "ack": {
                        "operation_id": ack.operation_id,
                        "entity_type": ack.entity_type,
                        "entity_id": str(ack.entity_id),
                        "committed_version": ack.version,
                        "server_trip": server_trip_dto,
                        "affected_entities": [
                            {
                                "entity_type": a.entity_type,
                                "entity_id": str(a.entity_id),
                                "scope_id": a.scope_id,
                                "committed_version": a.committed_version,
                                "change_seq": a.change_seq,
                                "deleted_at": format_utc_iso(a.deleted_at) if a.deleted_at else None,
                                "snapshot": a.snapshot,
                            }
                            for a in (ack.affected_entities or ())
                        ],
                    },
                })
            except AppError as exc:
                ext = exc.extensions or {}
                step_results.append({
                    "kind": "apply_command",
                    "ok": False,
                    "status_code": _http_status_for_error(exc),
                    "error_code": exc.code.value,
                    "detail": exc.detail,
                    "blocking_reasons": list(ext.get("blocking_reasons") or []),
                    "ack": None,
                })

    print(
        json.dumps(
            {
                "ids": {
                    "account_id": str(account_id),
                    "trip_id": str(trip_id),
                    "plan_id": str(plan_id),
                    "budget_id": str(budget_id),
                    "place_sensoji_id": str(place_sensoji_id),
                    "place_backup_id": str(place_backup_id),
                    "wishlist_sensoji_id": str(wl_sensoji_id),
                    "wishlist_backup_id": str(wl_backup_id),
                    "item_morning_id": str(item_morning_id),
                    "item_midday_id": str(item_midday_id),
                    "item_instant_id": str(item_instant_id),
                    "item_day3_id": str(item_day3_id),
                    "item_relative_id": str(item_relative_id),
                    "booking_cancelled_id": str(booking_cancelled_id),
                    "booking_nr_id": str(booking_nr_id),
                },
                "initial_snapshot": _serialize_snapshot_v3(initial_snap),
                "step_results": step_results,
            }
        )
    )


asyncio.run(_main())
`;

export function runRealBackendScenario(params: {
  readonly scenario: BackendSeedScenario;
  readonly tzdbVersion?: string;
  readonly nowUtc?: string;
  readonly steps?: readonly RealBackendStep[];
}): RealBackendScenarioResponse {
  const { pythonExe, backendDir, backendSrc } = resolveBackendPython();
  const pyPathParts = [backendSrc, backendDir];
  if (process.env.PYTHONPATH) {
    pyPathParts.push(process.env.PYTHONPATH);
  }
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-py-"));
  const scriptPath = path.join(tmpDir, "runner.py");
  fs.writeFileSync(scriptPath, PYTHON_REAL_BACKEND_RUNNER, "utf-8");
  try {
    const proc = spawnSync(pythonExe, [scriptPath], {
      input: JSON.stringify({
        scenario: params.scenario,
        tzdb_version: params.tzdbVersion ?? "iana-2026f",
        now_utc: params.nowUtc ?? "2026-06-01T00:00:00Z",
        steps: params.steps ?? [],
      }),
      encoding: "utf-8",
      env: {
        ...process.env,
        PYTHONPATH: pyPathParts.join(path.delimiter),
      },
    });
    if (proc.error) {
      throw new Error(`Failed to execute real backend scenario runner: ${proc.error.message}`);
    }
    if (proc.status !== 0) {
      throw new Error(
        `Real backend scenario runner exited with code ${proc.status}:\nSTDOUT: ${proc.stdout}\nSTDERR: ${proc.stderr}`
      );
    }
    return JSON.parse(proc.stdout.trim()) as RealBackendScenarioResponse;
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

export function pendingOpToRealBackendStep(
  op: PendingOperationRecord,
  baseVersionOverride?: number | null
): RealBackendCommandStep {
  return {
    kind: "apply_command",
    operation_id: op.operationId,
    command_type: op.commandType,
    entity_id: op.entityId,
    base_version: baseVersionOverride !== undefined ? baseVersionOverride : op.baseVersion,
    sync_protocol_version: op.syncProtocolVersion,
    client_created_at: op.clientCreatedAt,
    payload: JSON.parse(op.payloadJson) as Record<string, unknown>,
  };
}
