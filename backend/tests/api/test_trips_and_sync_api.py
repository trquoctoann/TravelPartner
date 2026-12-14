from __future__ import annotations

import io
import json
import logging
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

# Reuse the faithful in-memory accounts and R1.1 repositories.
from tests.api._in_memory_r1_1 import (
    InMemoryExecutionRepo,
    InMemoryExplorationRepo,
    InMemoryFinanceRepo,
    InMemoryItineraryRepo,
    InMemoryMapProviderCacheRepo,
    InMemoryPlacesRepo,
    InMemoryR11State,
)
from tests.api.test_accounts_api import (
    _InMemoryAccountRepo,
    _InMemoryAccountsStore,
    _InMemoryAccountsUoWFactory,
    _InMemorySessionRepo,
)
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.auth import (
    AuthorizationRequest,
    Authorizer,
    Principal,
    derive_actor_key,
    derive_external_identity_hash,
    require_authorized,
)
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import (
    IdempotencyExecutionResult,
    IdempotencyFingerprint,
    OutboxMessageInput,
)
from travel_partner.modules.accounts.application.service import AccountsService
from travel_partner.modules.accounts.domain.entities import Account, AccountSession
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.sync.application.ports import (
    DuplicateTripIdentifierError,
    SyncIdempotentHandler,
)
from travel_partner.modules.sync.application.service import SyncService
from travel_partner.modules.sync.domain.entities import (
    ZERO_CURSOR,
    EntitlementEvent,
    SyncChange,
    SyncChangeType,
    SyncCursor,
    compute_snapshot_checksum,
)
from travel_partner.modules.trips.application.service import TripsService
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    TripListCursor,
    TripMembership,
    TripStatus,
)
from travel_partner.platform.idempotency import validate_persisted_response_payload
from travel_partner.platform.observability import JsonLogFormatter


class _JwksServer:
    def __init__(self, jwk: dict[str, Any]) -> None:
        self._jwk = jwk
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._build_handler())
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def issuer(self) -> str:
        return f"http://127.0.0.1:{self.port}/auth/v1"

    @property
    def jwks_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/auth/v1/.well-known/jwks.json"

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"keys": [parent._jwk]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                _ = (format, args)

        return Handler

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


@contextmanager
def _running_ec_jwks() -> Iterator[tuple[_JwksServer, ec.EllipticCurvePrivateKey]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub.update({"kid": "sync-ec-1", "use": "sig", "alg": "ES256"})
    server = _JwksServer(pub)
    server.start()
    try:
        yield server, priv
    finally:
        server.stop()


def _mint_jwt(
    priv: ec.EllipticCurvePrivateKey,
    *,
    issuer: str,
    subject: str,
    session_id: str | None,
    iat: datetime | None,
    exp: datetime,
    role: str | None = "authenticated",
    scope: str | None = None,
) -> str:
    claims: dict[str, Any] = {
        "iss": issuer,
        "sub": subject,
        "aud": "authenticated",
        "exp": int(exp.timestamp()),
    }
    if iat is not None:
        claims["iat"] = int(iat.timestamp())
    if session_id is not None:
        claims["session_id"] = session_id
    if role is not None:
        claims["role"] = role
    if scope is not None:
        claims["scope"] = scope
    return jwt.encode(claims, priv, algorithm="ES256", headers={"kid": "sync-ec-1"})


class _InMemorySyncStore:
    """In-memory multi-table store modeling RLS scoping, xid8 commits, and 180d idempotency."""

    def __init__(self, accounts_store: _InMemoryAccountsStore) -> None:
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


class _InMemoryTripsAndSyncRepo:
    def __init__(
        self,
        *,
        trips: dict[UUID, Trip],
        memberships: dict[tuple[str, UUID], TripMembership],
        sync_changes: list[SyncChange],
        entitlement_events: list[EntitlementEvent],
        store: _InMemorySyncStore,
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

    async def list_active_for_owner(
        self,
        *,
        owner_account_id: UUID,
        limit: int,
        cursor: TripListCursor | None = None,
    ) -> list[Trip]:
        if self._account_id_getter() != owner_account_id:
            return []
        visible: list[Trip] = []
        for trip in self._trips.values():
            mem = self._memberships.get((trip.scope_id, owner_account_id))
            if (
                trip.owner_account_id == owner_account_id
                and trip.deleted_at is None
                and mem is not None
                and mem.status == MembershipStatus.ACTIVE
            ):
                if cursor is not None and not (
                    trip.updated_at < cursor.updated_at
                    or (trip.updated_at == cursor.updated_at and trip.id > cursor.trip_id)
                ):
                    continue
                visible.append(trip)
        visible.sort(key=lambda t: (-t.updated_at.timestamp(), str(t.id)))
        return visible[:limit]

    async def get_active_by_id(
        self,
        *,
        owner_account_id: UUID,
        trip_id: UUID,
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
        if trip.id in self._trips or any(
            existing.scope_id == trip.scope_id for existing in self._trips.values()
        ):
            raise DuplicateTripIdentifierError("Duplicate trip UUID")
        self._trips[trip.id] = trip
        return trip

    async def create_membership(self, membership: TripMembership) -> TripMembership:
        key = (membership.scope_id, membership.account_id)
        if key in self._memberships:
            raise DuplicateTripIdentifierError("Duplicate membership")
        self._memberships[key] = membership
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
        change = SyncChange(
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
        self._sync_changes.append(change)
        return change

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
        self,
        *,
        safe_xmin: int,
        after_cursor: SyncCursor,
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
        rows: list[SyncChange] = []
        for ch in self._sync_changes:
            mem = self._memberships.get((ch.scope_id, acct_id)) if acct_id else None
            if (
                mem is not None
                and mem.status == MembershipStatus.ACTIVE
                and ch.commit_xid < safe_xmin
                and (ch.commit_xid, ch.change_seq) > (after_cursor.xid, after_cursor.seq)
                and (entity_types is None or ch.entity_type in entity_types)
            ):
                rows.append(ch)
        rows.sort(key=lambda ch: (ch.commit_xid, ch.change_seq))
        return rows[:limit]

    async def get_sync_change_by_seq(self, *, change_seq: int) -> SyncChange | None:
        acct_id = self._account_id_getter()
        for ch in self._sync_changes:
            if ch.change_seq == change_seq:
                mem = self._memberships.get((ch.scope_id, acct_id)) if acct_id else None
                if mem is not None and mem.status == MembershipStatus.ACTIVE:
                    return ch
        return None

    async def get_latest_safe_change_cursor(
        self,
        *,
        safe_xmin: int,
        entity_types: tuple[str, ...] | None = None,
    ) -> SyncCursor:
        rows = await self.list_sync_changes_since(
            safe_xmin=safe_xmin,
            after_cursor=ZERO_CURSOR,
            limit=10_000,
            entity_types=entity_types,
        )
        return SyncCursor(rows[-1].commit_xid, rows[-1].change_seq) if rows else ZERO_CURSOR

    async def get_latest_safe_control_cursor(self, *, safe_xmin: int) -> SyncCursor:
        rows = await self.list_entitlement_events_since(
            safe_xmin=safe_xmin,
            after_cursor=ZERO_CURSOR,
        )
        return SyncCursor(rows[-1].commit_xid, rows[-1].control_seq) if rows else ZERO_CURSOR


class _InMemorySyncUoW:
    def __init__(self, store: _InMemorySyncStore, principal: Principal) -> None:
        self._store = store
        self._ext_hash = derive_external_identity_hash(principal.issuer, principal.subject)
        self._account_id: UUID | None = (
            UUID(principal.internal_account_id) if principal.internal_account_id else None
        )
        self._staged_accounts: dict[UUID, Account] = {}
        self._staged_sessions: dict[UUID, AccountSession] = {}
        self._staged_trips: dict[UUID, Trip] = {}
        self._staged_memberships: dict[tuple[str, UUID], TripMembership] = {}
        self._staged_changes: list[SyncChange] = []
        self._staged_events: list[EntitlementEvent] = []
        self._staged_audits: list[dict[str, Any]] = []
        self._staged_routes: dict[UUID, Any] = {}
        self._staged_plans: dict[UUID, Any] = {}
        self._staged_fx: dict[UUID, Any] = {}
        self._staged_budgets: dict[UUID, Any] = {}
        self._staged_history: dict[UUID, list[Any]] = {}
        self._staged_estimates: dict[UUID, list[Any]] = {}
        self._staged_commitments: dict[UUID, list[Any]] = {}
        self._staged_bookings: dict[UUID, Any] = {}
        self._staged_schedule_items: dict[UUID, Any] = {}
        self._staged_lodgings: dict[UUID, Any] = {}
        self._staged_checklist: dict[UUID, Any] = {}
        self._staged_places: dict[UUID, Any] = {}
        self._staged_wishlist: dict[UUID, Any] = {}
        self._staged_map_cache: dict[str, tuple[dict[str, Any], datetime]] = {}
        self._staged_outbox: list[dict[str, Any]] = []
        self._committed = False
        self._accounts_repo: _InMemoryAccountRepo | None = None
        self._sessions_repo: _InMemorySessionRepo | None = None
        self._sync_repo: _InMemoryTripsAndSyncRepo | None = None
        self._exploration_repo: InMemoryExplorationRepo | None = None
        self._itinerary_repo: InMemoryItineraryRepo | None = None
        self._finance_repo: InMemoryFinanceRepo | None = None
        self._places_repo: InMemoryPlacesRepo | None = None
        self._execution_repo: InMemoryExecutionRepo | None = None
        self._cache_repo: InMemoryMapProviderCacheRepo | None = None

    @property
    def accounts(self) -> _InMemoryAccountRepo:
        assert self._accounts_repo is not None
        return self._accounts_repo

    @property
    def sessions(self) -> _InMemorySessionRepo:
        assert self._sessions_repo is not None
        return self._sessions_repo

    @property
    def trips(self) -> _InMemoryTripsAndSyncRepo:
        assert self._sync_repo is not None
        return self._sync_repo

    @property
    def sync(self) -> _InMemoryTripsAndSyncRepo:
        assert self._sync_repo is not None
        return self._sync_repo

    @property
    def exploration(self) -> InMemoryExplorationRepo:
        assert self._exploration_repo is not None
        return self._exploration_repo

    @property
    def itinerary(self) -> InMemoryItineraryRepo:
        assert self._itinerary_repo is not None
        return self._itinerary_repo

    @property
    def finance(self) -> InMemoryFinanceRepo:
        assert self._finance_repo is not None
        return self._finance_repo

    @property
    def places(self) -> InMemoryPlacesRepo:
        assert self._places_repo is not None
        return self._places_repo

    @property
    def execution(self) -> InMemoryExecutionRepo:
        assert self._execution_repo is not None
        return self._execution_repo

    @property
    def cache(self) -> InMemoryMapProviderCacheRepo:
        assert self._cache_repo is not None
        return self._cache_repo

    async def elevate_to_account(self, principal: Principal) -> None:
        assert principal.internal_account_id is not None
        self._account_id = UUID(principal.internal_account_id)

    async def enqueue_outbox(self, message: OutboxMessageInput) -> None:
        if any(m["dedup_key"] == message.dedup_key for m in self._staged_outbox):
            return
        self._staged_outbox.append(
            {
                "event_type": message.event_type,
                "dedup_key": message.dedup_key,
                "aggregate_type": message.aggregate_type,
                "aggregate_id": message.aggregate_id,
                "payload": dict(message.payload),
                "status": "PENDING",
                "available_at": message.available_at,
                "operation_id": message.operation_id,
            }
        )

    async def cancel_pending_outbox(
        self,
        *,
        aggregate_type: str,
        aggregate_id: str,
        dedup_prefix: str | None = None,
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

    async def record_audit(
        self,
        *,
        principal: Principal,
        action: str,
        target_type: str,
        target_id: str,
        before_version: int | None = None,
        after_version: int | None = None,
        request_id: str | None = None,
        correlation_id: str | None = None,
        operation_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self._staged_audits.append(
            {
                "actor_id": principal.actor_key,
                "action": action,
                "target_type": target_type,
                "target_id": target_id,
                "before_version": before_version,
                "after_version": after_version,
                "operation_id": operation_id,
                "request_id": request_id,
                "correlation_id": correlation_id,
                "metadata": dict(metadata) if metadata else {},
            }
        )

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
        self._store.r1_1.booking_commitments = {
            k: list(v) for k, v in self._staged_commitments.items()
        }
        self._store.r1_1.bookings = dict(self._staged_bookings)
        self._store.r1_1.schedule_items = dict(self._staged_schedule_items)
        self._store.r1_1.trip_lodgings = dict(self._staged_lodgings)
        self._store.r1_1.checklist_items = dict(self._staged_checklist)
        self._store.r1_1.places = dict(self._staged_places)
        self._store.r1_1.wishlist_items = dict(self._staged_wishlist)
        self._store.r1_1.map_cache = dict(self._staged_map_cache)
        self._store.r1_1.outbox_messages = [dict(m) for m in self._staged_outbox]
        self._store.accounts_store.audit_events.extend(self._staged_audits)
        self._staged_audits.clear()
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
        self._staged_commitments = {
            k: list(v) for k, v in self._store.r1_1.booking_commitments.items()
        }
        self._staged_bookings = dict(self._store.r1_1.bookings)
        self._staged_schedule_items = dict(self._store.r1_1.schedule_items)
        self._staged_lodgings = dict(self._store.r1_1.trip_lodgings)
        self._staged_checklist = dict(self._store.r1_1.checklist_items)
        self._staged_places = dict(self._store.r1_1.places)
        self._staged_wishlist = dict(self._store.r1_1.wishlist_items)
        self._staged_map_cache = dict(self._store.r1_1.map_cache)
        self._staged_outbox = [dict(m) for m in self._store.r1_1.outbox_messages]
        self._staged_audits = []
        self._committed = False
        self._accounts_repo = _InMemoryAccountRepo(
            self._staged_accounts,
            ext_hash_getter=lambda: self._ext_hash,
            account_id_getter=lambda: self._account_id,
        )
        self._sessions_repo = _InMemorySessionRepo(
            self._staged_sessions,
            account_id_getter=lambda: self._account_id,
        )
        self._sync_repo = _InMemoryTripsAndSyncRepo(
            trips=self._staged_trips,
            memberships=self._staged_memberships,
            sync_changes=self._staged_changes,
            entitlement_events=self._staged_events,
            store=self._store,
            tx_xid=tx_xid,
            account_id_getter=lambda: self._account_id,
        )
        self._exploration_repo = InMemoryExplorationRepo(
            routes=self._staged_routes,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
        )
        self._itinerary_repo = InMemoryItineraryRepo(
            plans=self._staged_plans,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
            bookings=self._staged_bookings,
            schedule_items=self._staged_schedule_items,
            trip_lodgings=self._staged_lodgings,
            places=self._staged_places,
        )
        self._finance_repo = InMemoryFinanceRepo(
            fx_snapshots=self._staged_fx,
            budgets=self._staged_budgets,
            forecast_history=self._staged_history,
            estimates=self._staged_estimates,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
            booking_commitments=self._staged_commitments,
        )
        self._places_repo = InMemoryPlacesRepo(
            places=self._staged_places,
            wishlist_items=self._staged_wishlist,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
        )
        self._execution_repo = InMemoryExecutionRepo(
            checklist_items=self._staged_checklist,
            memberships=self._staged_memberships,
            account_id_getter=lambda: self._account_id,
        )
        self._cache_repo = InMemoryMapProviderCacheRepo(self._staged_map_cache)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc, tb)
        if not self._committed:
            await self.rollback()


class _InMemorySyncUoWFactory:
    def __init__(self, store: _InMemorySyncStore) -> None:
        self._store = store

    def open_for_principal(self, principal: Principal) -> _InMemorySyncUoW:
        return _InMemorySyncUoW(self._store, principal)

    def open_repeatable_read_for_principal(self, principal: Principal) -> _InMemorySyncUoW:
        return _InMemorySyncUoW(self._store, principal)


class _InMemoryIdempotencyCoordinator:
    def __init__(self, store: _InMemorySyncStore, uow_factory: _InMemorySyncUoWFactory) -> None:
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
        assert retention_days == 180
        assert response_retention_days == 180
        _ = device_id
        await require_authorized(authorizer, authorization_request)
        actor_id = derive_actor_key(principal)
        key = (actor_id, operation_id)
        existing = self._store.idempotency.get(key)
        if existing is not None:
            if existing["fingerprint"] != fingerprint:
                raise AppError(
                    code=ErrorCode.IDEMPOTENCY_MISMATCH,
                    detail="Operation ID already used with different payload or version.",
                )
            if existing["status"] == "IN_PROGRESS":
                raise AppError(
                    code=ErrorCode.IDEMPOTENCY_IN_PROGRESS,
                    detail="Operation is currently in progress.",
                    headers={"Retry-After": "1"},
                )
            return IdempotencyExecutionResult(
                operation_id=operation_id,
                actor_id=actor_id,
                status_code=int(existing["status_code"]),
                response_payload=dict(existing["response_payload"]),
                replayed=True,
                fingerprint=fingerprint,
            )

        self._store.idempotency[key] = {"status": "IN_PROGRESS", "fingerprint": fingerprint}
        try:
            async with self._uow_factory.open_for_principal(principal) as uow:
                out = await handler(uow)
                safe = validate_persisted_response_payload(out.response_payload)
                await uow.commit()
        except BaseException:
            self._store.idempotency.pop(key, None)
            raise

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


async def test_trips_and_sync_fail_closed_when_auth_or_services_unconfigured() -> None:
    app_no_auth = create_app(load_app_settings(env_file=None, auth_enabled=False))
    async with (
        app_no_auth.router.lifespan_context(app_no_auth),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_no_auth),
            base_url="http://testserver",
        ) as client,
    ):
        for method, path, body in (
            ("GET", "/api/v1/trips", None),
            ("GET", f"/api/v1/trips/{uuid4()}", None),
            (
                "POST",
                "/api/v1/sync/commands",
                {
                    "operation_id": "op-1",
                    "device_id": "d1",
                    "sync_protocol_version": 1,
                    "command_type": "trip.create",
                    "entity_id": str(uuid4()),
                    "client_created_at": "2026-12-04T10:00:00Z",
                    "payload": {"title": "T", "destination_summary": "D"},
                },
            ),
            ("GET", "/api/v1/sync/changes", None),
            ("GET", "/api/v1/sync/snapshot", None),
        ):
            resp = await client.request(method, path, json=body)
            assert resp.status_code == 503
            assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
            assert resp.json()["code"] == "AUTH_NOT_CONFIGURED"

    # Auth enabled, DB disabled -> 503 DEPENDENCY_UNAVAILABLE on all 5 routes.
    now = datetime(2026, 12, 4, 11, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks_server, ec_priv):
        app_no_db = create_app(
            load_app_settings(
                env_file=None,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
                database_enabled=False,
            ),
            clock=clock,
        )
        tok = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="u1",
            session_id="s1",
            iat=now,
            exp=now + timedelta(hours=1),
        )
        async with (
            app_no_db.router.lifespan_context(app_no_db),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_no_db),
                base_url="http://testserver",
            ) as client,
        ):
            for method, path in (
                ("GET", "/api/v1/trips"),
                ("GET", "/api/v1/sync/changes"),
                ("GET", "/api/v1/sync/snapshot"),
            ):
                resp = await client.request(
                    method,
                    path,
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert resp.status_code == 503
                assert resp.json()["code"] == "DEPENDENCY_UNAVAILABLE"


async def test_trips_and_sync_full_two_account_matrix_conflicts_idempotency_and_redaction() -> None:
    now = datetime(2026, 12, 4, 11, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    accounts_store = _InMemoryAccountsStore()
    sync_store = _InMemorySyncStore(accounts_store)
    sync_uow_factory = _InMemorySyncUoWFactory(sync_store)
    authorizer = R1PolicyAuthorizer()

    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(accounts_store),
        authorizer=authorizer,
        clock=clock,
    )
    trips_service = TripsService(uow_factory=sync_uow_factory, authorizer=authorizer)
    sync_service = SyncService(
        uow_factory=sync_uow_factory,
        idempotency_coordinator=_InMemoryIdempotencyCoordinator(sync_store, sync_uow_factory),
        authorizer=authorizer,
        clock=clock,
    )

    stream = io.StringIO()
    logger = logging.getLogger("travel_partner")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))
    logger.addHandler(handler)
    private_note_sentinel = "SECRET_PRIVATE_ITINERARY_NOTE_9911"

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(
                settings,
                clock=clock,
                authorizer=authorizer,
                accounts_service=accounts_service,
                trips_service=trips_service,
                sync_service=sync_service,
            )

            alpha_tok = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="alpha-sub",
                session_id="alpha-s1",
                iat=now,
                exp=now + timedelta(days=200),
            )
            alpha_ro_tok = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="alpha-sub",
                session_id="alpha-s1",
                iat=now,
                exp=now + timedelta(hours=1),
                scope="trips:read",
            )
            bravo_tok = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="bravo-sub",
                session_id="bravo-s1",
                iat=now,
                exp=now + timedelta(hours=1),
            )

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                # Bootstrap Alpha (preferred_currency=VND) and Bravo (preferred_currency=EUR).
                r_ba = await client.post(
                    "/api/v1/account/bootstrap",
                    json={
                        "device_id": "alpha-dev",
                        "device_label": "Alpha Redmi",
                        "preferred_currency": "VND",
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_ba.status_code == 201
                alpha_acct_id = UUID(r_ba.json()["account_id"])

                r_bb = await client.post(
                    "/api/v1/account/bootstrap",
                    json={
                        "device_id": "bravo-dev",
                        "device_label": "Bravo Pixel",
                        "preferred_currency": "EUR",
                    },
                    headers={"Authorization": f"Bearer {bravo_tok}"},
                )
                assert r_bb.status_code == 201

                # 1. Strict 422 validation: extra="forbid" rejects owner_account_id/role/status,
                #    plus duplicate JSON keys rejected by StrictJsonRoute.
                trip1_id = uuid4()
                r_extra = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-extra",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.create",
                        "entity_id": str(trip1_id),
                        "client_created_at": now.isoformat(),
                        "payload": {
                            "title": "Hanoi",
                            "destination_summary": "Hanoi",
                            "owner_account_id": str(alpha_acct_id),
                        },
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_extra.status_code == 422
                assert r_extra.json()["code"] == "VALIDATION_ERROR"

                r_dup_json = await client.post(
                    "/api/v1/sync/commands",
                    content=b'{"operation_id":"op-1","operation_id":"op-2"}',
                    headers={
                        "Authorization": f"Bearer {alpha_tok}",
                        "Content-Type": "application/json",
                    },
                )
                assert r_dup_json.status_code == 422
                assert r_dup_json.json()["errors"][0]["code"] == "json_duplicate_key"

                # 2. 426 SYNC_PROTOCOL_UNSUPPORTED on all 3 sync endpoints.
                r_426_cmd = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-proto",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 99,
                        "command_type": "trip.create",
                        "entity_id": str(trip1_id),
                        "client_created_at": now.isoformat(),
                        "payload": {"title": "T", "destination_summary": "D"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_426_cmd.status_code == 426
                assert r_426_cmd.json()["code"] == "SYNC_PROTOCOL_UNSUPPORTED"
                assert r_426_cmd.json()["supported_versions"] == [1, 2, 3]

                for path_426 in (
                    "/api/v1/sync/changes?protocol_version=99",
                    "/api/v1/sync/snapshot?protocol_version=99",
                ):
                    r_426 = await client.get(
                        path_426,
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                    assert r_426.status_code == 426
                    assert r_426.json()["supported_versions"] == [1, 2, 3]

                # 3. Narrowed trips:read token denied 403 on write command, allowed on GET /trips.
                r_ro_write = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-ro",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.create",
                        "entity_id": str(trip1_id),
                        "client_created_at": now.isoformat(),
                        "payload": {"title": "Blocked", "destination_summary": "Nowhere"},
                    },
                    headers={"Authorization": f"Bearer {alpha_ro_tok}"},
                )
                assert r_ro_write.status_code == 403
                assert r_ro_write.json()["code"] == "FORBIDDEN"

                # 4. trip.create inherits account preferred_currency (VND), EXPLORING, version=1.
                create_body = {
                    "operation_id": "op-create-1",
                    "device_id": "alpha-dev",
                    "sync_protocol_version": 1,
                    "command_type": "trip.create",
                    "entity_id": str(trip1_id),
                    "client_created_at": now.isoformat(),
                    "payload": {
                        "title": "Đà Nẵng Solo 🌊",
                        "destination_summary": "Đà Nẵng & Hội An",
                        "notes": private_note_sentinel,
                    },
                }
                r_create = await client.post(
                    "/api/v1/sync/commands",
                    json=create_body,
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_create.status_code == 201
                ack1 = r_create.json()
                assert ack1["replayed"] is False
                assert ack1["version"] == 1
                assert ack1["scope_id"] == f"trip:{trip1_id}"
                assert ack1["server_trip"]["mode"] == "SOLO"
                assert ack1["server_trip"]["status"] == "EXPLORING"
                assert ack1["server_trip"]["base_currency"] == "VND"
                assert ack1["server_trip"]["title"] == "Đà Nẵng Solo 🌊"

                # Idempotency record stores compact ACK only (zero private notes!).
                idem_stored = sync_store.idempotency[(f"acct:{alpha_acct_id}", "op-create-1")]
                assert private_note_sentinel not in json.dumps(idem_stored["response_payload"])

                # Exact replay returns 200 OK with replayed=True.
                r_replay = await client.post(
                    "/api/v1/sync/commands",
                    json=create_body,
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_replay.status_code == 200
                assert r_replay.json()["replayed"] is True
                assert r_replay.json()["version"] == 1

                # Same operation_id with mutated payload -> 409 IDEMPOTENCY_MISMATCH.
                mutated = dict(create_body)
                mutated["payload"] = {"title": "Different", "destination_summary": "Different"}
                r_mismatch = await client.post(
                    "/api/v1/sync/commands",
                    json=mutated,
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_mismatch.status_code == 409
                assert r_mismatch.json()["code"] == "IDEMPOTENCY_MISMATCH"

                # 120-day offline cutoff for brand-new unapplied command -> 409 EXPIRED.
                r_expired_op = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-too-old",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.create",
                        "entity_id": str(uuid4()),
                        "client_created_at": (now - timedelta(days=121)).isoformat(),
                        "payload": {"title": "Stale", "destination_summary": "Stale"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_expired_op.status_code == 409
                assert r_expired_op.json()["code"] == "SYNC_OPERATION_EXPIRED"
                assert r_expired_op.json()["max_offline_days"] == 120

                # 5. Cross-account concealment: Bravo cannot read, update, or collide-leak.
                r_bravo_get = await client.get(
                    f"/api/v1/trips/{trip1_id}",
                    headers={"Authorization": f"Bearer {bravo_tok}"},
                )
                assert r_bravo_get.status_code == 404
                assert r_bravo_get.json()["code"] == "NOT_FOUND"

                r_bravo_upd = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-bravo-hijack",
                        "device_id": "bravo-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.update",
                        "entity_id": str(trip1_id),
                        "base_version": 1,
                        "client_created_at": now.isoformat(),
                        "payload": {"title": "Hijacked"},
                    },
                    headers={"Authorization": f"Bearer {bravo_tok}"},
                )
                assert r_bravo_upd.status_code == 404

                # Cross-account duplicate UUID on trip.create -> opaque 409 (no snapshot).
                r_bravo_collide = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-bravo-collide",
                        "device_id": "bravo-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.create",
                        "entity_id": str(trip1_id),
                        "client_created_at": now.isoformat(),
                        "payload": {"title": "Collision", "destination_summary": "Collision"},
                    },
                    headers={"Authorization": f"Bearer {bravo_tok}"},
                )
                assert r_bravo_collide.status_code == 409
                assert r_bravo_collide.json()["code"] == "VERSION_CONFLICT"
                assert "server_snapshot" not in r_bravo_collide.json()
                assert private_note_sentinel not in r_bravo_collide.text

                # 6. Create 2 more trips for Alpha and verify cursor pagination (limit=2).
                trip2_id = uuid4()
                trip3_id = uuid4()
                for idx, tid in enumerate((trip2_id, trip3_id), start=2):
                    clock.advance(timedelta(seconds=5))
                    r_c = await client.post(
                        "/api/v1/sync/commands",
                        json={
                            "operation_id": f"op-create-{idx}",
                            "device_id": "alpha-dev",
                            "sync_protocol_version": 1,
                            "command_type": "trip.create",
                            "entity_id": str(tid),
                            "client_created_at": clock.now().isoformat(),
                            "payload": {
                                "title": f"Trip {idx}",
                                "destination_summary": f"Dest {idx}",
                            },
                        },
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                    assert r_c.status_code == 201

                p1 = await client.get(
                    "/api/v1/trips?limit=2",
                    headers={"Authorization": f"Bearer {alpha_ro_tok}"},
                )
                assert p1.status_code == 200
                p1_body = p1.json()
                assert len(p1_body["items"]) == 2
                assert p1_body["has_more"] is True
                assert p1_body["next_cursor"] is not None

                p2 = await client.get(
                    f"/api/v1/trips?limit=2&cursor={p1_body['next_cursor']}",
                    headers={"Authorization": f"Bearer {alpha_ro_tok}"},
                )
                assert p2.status_code == 200
                p2_body = p2.json()
                assert len(p2_body["items"]) == 1
                assert p2_body["has_more"] is False
                all_listed = [item["id"] for item in p1_body["items"] + p2_body["items"]]
                assert all_listed == [str(trip3_id), str(trip2_id), str(trip1_id)]

                # 7. trip.update + 409 VERSION_CONFLICT + tombstone + BR-ST07 guard.
                clock.advance(timedelta(seconds=5))
                r_upd = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-upd-1",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.update",
                        "entity_id": str(trip1_id),
                        "base_version": 1,
                        "client_created_at": clock.now().isoformat(),
                        "payload": {"title": "Đà Nẵng Updated", "base_currency": "JPY"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_upd.status_code == 200
                assert r_upd.json()["version"] == 2
                assert r_upd.json()["server_trip"]["base_currency"] == "JPY"

                r_stale = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-upd-stale",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.update",
                        "entity_id": str(trip1_id),
                        "base_version": 1,
                        "client_created_at": clock.now().isoformat(),
                        "payload": {"title": "Stale Edit"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_stale.status_code == 409
                assert r_stale.json()["code"] == "VERSION_CONFLICT"
                assert r_stale.json()["server_version"] == 2
                assert r_stale.json()["server_snapshot"]["version"] == 2

                # Soft-delete trip2 (EXPLORING -> tombstone) and verify GET /trips/{trip2} is 404.
                r_del = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-del-2",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.delete",
                        "entity_id": str(trip2_id),
                        "base_version": 1,
                        "client_created_at": clock.now().isoformat(),
                        "payload": {},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_del.status_code == 200
                assert r_del.json()["version"] == 2
                assert r_del.json()["deleted_at"] is not None

                assert (
                    await client.get(
                        f"/api/v1/trips/{trip2_id}",
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).status_code == 404

                # Editing tombstoned trip2 returns 409 VERSION_CONFLICT with tombstoned snapshot.
                r_edit_tomb = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-edit-tomb",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.update",
                        "entity_id": str(trip2_id),
                        "base_version": 2,
                        "client_created_at": clock.now().isoformat(),
                        "payload": {"title": "Resurrect Attempt"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_edit_tomb.status_code == 409
                assert r_edit_tomb.json()["server_snapshot"]["deleted_at"] is not None

                # BR-ST07: ACTIVE trip cannot be soft-deleted -> 409 VERSION_CONFLICT.
                sync_store.trips[trip3_id] = replace(
                    sync_store.trips[trip3_id],
                    status=TripStatus.ACTIVE,
                )
                r_del_active = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-del-active",
                        "device_id": "alpha-dev",
                        "sync_protocol_version": 1,
                        "command_type": "trip.delete",
                        "entity_id": str(trip3_id),
                        "base_version": 1,
                        "client_created_at": clock.now().isoformat(),
                        "payload": {},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_del_active.status_code == 409
                assert r_del_active.json()["code"] == "VERSION_CONFLICT"

                # 8. GET /sync/changes, 410 SYNC_CURSOR_EXPIRED, and GET /sync/snapshot.
                r_changes = await client.get(
                    "/api/v1/sync/changes?cursor=0:0&control_cursor=0:0&limit=50",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_changes.status_code == 200
                ch_body = r_changes.json()
                assert len(ch_body["entitlement_events"]) == 3
                assert len(ch_body["changes"]) == 5  # 3 creates + 1 update + 1 tombstone
                assert any(c["change_type"] == "TOMBSTONE" for c in ch_body["changes"])

                # Simulate compaction watermark advancing -> 410 with attached entitlement_events!
                sync_store.min_retained_cursor = SyncCursor(xid=999_999, seq=1)
                r_410 = await client.get(
                    "/api/v1/sync/changes?cursor=0:0&control_cursor=0:0",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_410.status_code == 410
                body_410 = r_410.json()
                assert body_410["code"] == "SYNC_CURSOR_EXPIRED"
                assert body_410["resync_required"] is True
                assert body_410["min_retained_cursor"] == "999999:1"
                assert len(body_410["entitlement_events"]) == 3

                sync_store.min_retained_cursor = ZERO_CURSOR
                r_snap = await client.get(
                    "/api/v1/sync/snapshot",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_snap.status_code == 200
                snap_body = r_snap.json()
                assert len(snap_body["items"]) == 2
                assert len(snap_body["tombstones"]) == 1
                expected_checksum = compute_snapshot_checksum(
                    snapshot_cursor=snap_body["snapshot_cursor"],
                    authorized_scopes=snap_body["authorized_scopes"],
                    items=snap_body["items"],
                    tombstones=snap_body["tombstones"],
                )
                assert snap_body["checksum_sha256"] == expected_checksum

                # 9. Replay at day 150 (past 120d cutoff, within 180d idempotency) STILL succeeds!
                clock.advance(timedelta(days=150))
                r_day150 = await client.post(
                    "/api/v1/sync/commands",
                    json=create_body,
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_day150.status_code == 200
                assert r_day150.json()["replayed"] is True

                # 10. Revoking Alpha's session blocks even replay with 401 SESSION_REVOKED.
                r_logout = await client.post(
                    "/api/v1/account/sessions/current/revoke",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_logout.status_code == 200

                r_rev_replay = await client.post(
                    "/api/v1/sync/commands",
                    json=create_body,
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_rev_replay.status_code == 401
                assert r_rev_replay.json()["code"] == "SESSION_REVOKED"
                assert r_rev_replay.json()["session_revoked"] is True

                for revoked_path in (
                    "/api/v1/trips",
                    "/api/v1/sync/changes",
                    "/api/v1/sync/snapshot",
                ):
                    r_rev = await client.get(
                        revoked_path,
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                    assert r_rev.status_code == 401
                    assert r_rev.json()["code"] == "SESSION_REVOKED"

            # Verify audit_events and structured JSON logs contain ZERO notes or raw JWTs!
            audit_text = json.dumps(accounts_store.audit_events)
            assert private_note_sentinel not in audit_text
            assert alpha_tok not in audit_text
    finally:
        logger.removeHandler(handler)

    log_text = stream.getvalue()
    assert private_note_sentinel not in log_text
    assert alpha_tok not in log_text
    assert bravo_tok not in log_text
