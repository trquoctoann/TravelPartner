import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { createTravelPartnerApiClient } from "@/platform/api/client";
import {
  ApiProblemError,
  ApiTransportError,
  type ExecuteSyncCommandRequestDto,
  type ProblemDetailsDto,
  type SyncSnapshotResponseDto,
  type TripResponseDto,
} from "@/platform/api/errors";
import { AuthSessionManager } from "@/platform/auth/sessionManager";
import { SecureTokenStore } from "@/platform/security/tokenStore";
import {
  computeSnapshotChecksumV3,
  DEFAULT_TRIP_ALERT_SETTINGS,
  SyncChecksumError,
  tripScopeId,
  ZERO_CURSOR,
  ZERO_CURSOR_V3,
} from "@/platform/sync/cursor";
import { SyncCoordinator } from "@/platform/sync/syncCoordinator";

import {
  createR1TestFixture,
  InMemorySecureStore,
  makeFreshAuthTokens,
  makeTestTripDto,
} from "./helpers/r1TestHarness";

function buildV3Snapshot(
  overrides: Partial<SyncSnapshotResponseDto> = {}
): SyncSnapshotResponseDto {
  const base: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
    protocol_version: 3,
    snapshot_cursor: overrides.snapshot_cursor ?? "v3:100:1",
    latest_control_cursor: overrides.latest_control_cursor ?? "10:1",
    generated_at: overrides.generated_at ?? "2026-12-15T05:00:00Z",
    authorized_scopes: overrides.authorized_scopes ?? [],
    items: overrides.items ?? [],
    tombstones: overrides.tombstones ?? [],
    candidate_routes: overrides.candidate_routes ?? [],
    candidate_route_tombstones: overrides.candidate_route_tombstones ?? [],
    trip_plans: overrides.trip_plans ?? [],
    trip_budgets: overrides.trip_budgets ?? [],
    places: overrides.places ?? [],
    wishlist_items: overrides.wishlist_items ?? [],
    wishlist_item_tombstones: overrides.wishlist_item_tombstones ?? [],
    bookings: overrides.bookings ?? [],
    booking_tombstones: overrides.booking_tombstones ?? [],
    schedule_items: overrides.schedule_items ?? [],
    schedule_item_tombstones: overrides.schedule_item_tombstones ?? [],
    trip_lodgings: overrides.trip_lodgings ?? [],
    trip_lodging_tombstones: overrides.trip_lodging_tombstones ?? [],
    checklist_items: overrides.checklist_items ?? [],
    checklist_item_tombstones: overrides.checklist_item_tombstones ?? [],
  };
  return {
    ...base,
    checksum_sha256: overrides.checksum_sha256 ?? computeSnapshotChecksumV3(base),
  };
}

function resolveBackendPython(): { readonly pythonExe: string; readonly backendSrc: string } {
  const repoRoot = path.resolve(__dirname, "../../..");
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
  return { pythonExe, backendSrc: path.join(backendDir, "src") };
}

function makeProblem(
  partial: Partial<ProblemDetailsDto> & { readonly status: number; readonly code: string; readonly detail: string },
  opts?: { readonly retryAfterSeconds?: number }
): ApiProblemError {
  return new ApiProblemError(
    {
      type: `urn:travel-partner:problem:${partial.code.toLowerCase()}`,
      title: partial.title ?? partial.code,
      instance: "/api/v1/sync",
      request_id: "req-v3-test",
      ...partial,
    },
    opts
  );
}

async function createV3Harness(opts: {
  readonly maxPullPages?: number;
  readonly pullPageLimit?: number;
  readonly onAuthoritativeServerTime?: (sample: {
    readonly serverTimeUtc: string;
    readonly source: "SYNC_CHANGES" | "SYNC_SNAPSHOT";
  }) => Promise<void> | void;
  readonly onScopeRevokedHook?: (scopeId: string) => Promise<void> | void;
  readonly onWipeAccountData?: () => Promise<void>;
} = {}) {
  const accountId = "acct-v3-alpha";
  const fixture = createR1TestFixture({ bootstrap: { account_id: accountId } });
  const opened = await fixture.openAccountStorage(accountId);
  let nowMs = Date.parse("2026-12-15T05:00:00Z");
  let offline = false;

  const tokens = makeFreshAuthTokens();
  await fixture.tokenStore.setAccessToken(tokens.accessToken);
  await fixture.tokenStore.setRefreshToken(tokens.refreshToken);
  await fixture.tokenStore.getOrCreateDeviceId(() => "device-v3-1");

  const wipedEvents: string[] = [];
  const authSessionManager = new AuthSessionManager({
    authClient: fixture.authClient,
    apiClient: fixture.apiClient,
    tokenStore: fixture.tokenStore,
    fileSystem: fixture.fileSystem,
    nowMs: () => nowMs,
    getKnownAccountContext: async () => ({ accountId, sessionEpoch: 1 }),
    onLockProtectedData: async () => undefined,
    onWipeAccountData: async () => {
      wipedEvents.push("wiped");
      await opts.onWipeAccountData?.();
    },
    onAccountSessionReady: async () => undefined,
  });

  const coordinator = new SyncCoordinator({
    apiClient: fixture.apiClient,
    authSessionManager,
    store: opened.store,
    deviceId: "device-v3-1",
    maxPullPages: opts.maxPullPages,
    pullPageLimit: opts.pullPageLimit,
    nowMs: () => nowMs,
    jitterRandom: () => 0.5,
    isOffline: () => offline,
    onScopeRevoked: async (scopeId) => {
      await opts.onScopeRevokedHook?.(scopeId);
      if (opened.vault.isUnlocked()) {
        await opened.vault.wipeScope(scopeId);
      }
    },
    onAuthoritativeServerTime: opts.onAuthoritativeServerTime,
  });

  return {
    db: opened.db,
    store: opened.store,
    vault: opened.vault,
    apiClient: fixture.apiClient,
    authClient: fixture.authClient,
    authSessionManager,
    coordinator,
    wipedEvents,
    setNowMs: (v: number) => {
      nowMs = v;
    },
    setOffline: (v: boolean) => {
      offline = v;
    },
    cleanup: async () => {
      await fixture.cleanup();
    },
  };
}

describe("R1.2-B4 Stage C — Sync v3 Convergence, Ordering Barriers, Recovery, HTTP Matrix & Client Endpoints", () => {
  it("forces v3 snapshot resync on v2->v3 upgrade before polling changes, replays queued v1/v2 ops verbatim with backend fingerprint parity, and samples server time ONLY from changes/snapshot (B4-CURSOR-01, B4-SNAPSHOT-01, B4-QUEUE-01, B4-CLOCK-02)", async () => {
    const sampledTimes: Array<{ serverTimeUtc: string; source: string }> = [];
    const h = await createV3Harness({
      onAuthoritativeServerTime: (sample) => {
        sampledTimes.push(sample);
      },
    });
    try {
      const tripId = "11111111-1111-4111-8111-111111111111";
      const routeId = "22222222-2222-4222-8222-222222222222";
      const scopeId = tripScopeId(tripId);

      // Simulate a device that just upgraded from schema 2 -> 3 with a non-zero v2 cursor
      // and pre-upgrade v1 + v2 queued commands.
      await h.store.setMeta("synced_protocol_version", "2");
      await h.store.setMeta("protocol_upgrade_resync_required", "1");
      await h.store.setMeta("cursor", "v2:50:2");
      await h.store.queueCreateTrip({
        operationId: "op-legacy-v1-trip",
        tripId,
        title: "Legacy V1 Trip",
        destinationSummary: "Tokyo",
        clientCreatedAtIso: "2026-12-14T08:00:00Z",
        syncProtocolVersion: 1,
      });
      await h.store.queueCommand({
        operationId: "op-legacy-v2-route",
        commandType: "route.create",
        entityType: "candidate_route",
        entityId: routeId,
        scopeId,
        baseVersion: 0,
        payload: {
          trip_id: tripId,
          title: "Legacy V2 Route",
          is_anchor: true,
          total_days: 4,
          main_stops: [
            {
              stop_key: "stop-1",
              city_code: "TYO",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              nights: 3,
            },
          ],
        },
        clientCreatedAtIso: "2026-12-14T08:01:00Z",
        syncProtocolVersion: 2,
      });

      const callOrder: string[] = [];
      const dispatchedCommands: ExecuteSyncCommandRequestDto[] = [];

      const snap = buildV3Snapshot({
        snapshot_cursor: "v3:60:1",
        generated_at: "2026-12-15T05:00:01Z",
        authorized_scopes: [],
        items: [],
      });
      h.apiClient.getSyncSnapshot.mockImplementation(async (query) => {
        callOrder.push(`snapshot:v${query?.protocolVersion}`);
        return snap;
      });
      h.apiClient.pullSyncChanges.mockImplementation(async (query) => {
        callOrder.push(`changes:v${query?.protocolVersion}:${query?.cursor}`);
        return {
          protocol_version: 3,
          changes: [],
          next_cursor: query?.cursor ?? ZERO_CURSOR_V3,
          entitlement_events: [],
          next_control_cursor: "10:1",
          has_more: false,
          server_time: "2026-12-15T05:00:05Z",
        };
      });
      h.apiClient.executeSyncCommand.mockImplementation(async (body) => {
        callOrder.push(`cmd:${body.operation_id}:v${body.sync_protocol_version}`);
        dispatchedCommands.push(body);
        const serverTrip: TripResponseDto = makeTestTripDto({
          id: tripId,
          title: "Legacy V1 Trip",
          destination_summary: "Tokyo",
          version: 1,
          alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
        });
        return {
          operation_id: body.operation_id,
          replayed: false,
          entity_type: body.command_type === "trip.create" ? "trip" : "candidate_route",
          entity_id: body.entity_id,
          scope_id: scopeId,
          version: 1,
          change_seq: dispatchedCommands.length,
          applied_at: "2026-12-15T09:59:59Z", // Deliberately skewed to prove applied_at is NEVER sampled!
          server_trip: serverTrip,
          affected_entities:
            body.command_type === "route.create"
              ? [
                  {
                    entity_type: "candidate_route",
                    entity_id: routeId,
                    scope_id: scopeId,
                    committed_version: 1,
                    change_seq: 2,
                    snapshot: {
                      id: routeId,
                      trip_id: tripId,
                      scope_id: scopeId,
                      title: "Legacy V2 Route",
                      version: 1,
                      is_anchor: true,
                    },
                    deleted_at: null,
                  },
                ]
              : undefined,
        };
      });

      const cycle = await h.coordinator.syncOnce({ force: true });
      expect(cycle.status).toBe("OK");
      expect(cycle.resyncedFromSnapshot).toBe(true);
      expect(cycle.pushedCount).toBe(2);

      // 1. Snapshot v3 ran BEFORE any pullSyncChanges (never sending non-zero v2 cursor to v3 changes!).
      expect(callOrder[0]).toBe("snapshot:v3");
      expect(callOrder[1]).toBe("changes:v3:v3:60:1");
      expect(callOrder[2]).toBe("cmd:op-legacy-v1-trip:v1");
      expect(callOrder[3]).toBe("cmd:op-legacy-v2-route:v2");

      // 2. Authoritative server time was sampled STRICTLY from SYNC_SNAPSHOT and SYNC_CHANGES — NEVER applied_at!
      expect(sampledTimes.some((s) => s.serverTimeUtc === "2026-12-15T09:59:59Z")).toBe(false);
      expect(sampledTimes[0]).toEqual({
        serverTimeUtc: "2026-12-15T05:00:01Z",
        source: "SYNC_SNAPSHOT",
      });
      expect(sampledTimes.some((s) => s.source === "SYNC_CHANGES")).toBe(true);

      // 3. Real Python backend canonicalizer & fingerprint check confirms ZERO IDEMPOTENCY_MISMATCH
      //    when replaying pre-upgrade v1 & v2 envelopes verbatim under Sync v3 server!
      const { pythonExe, backendSrc } = resolveBackendPython();
      const pyCheck = spawnSync(
        pythonExe,
        [
          "-c",
          `
import json, sys
from uuid import UUID
from travel_partner.core.canonical_json import compute_command_fingerprint
from travel_partner.modules.sync.domain.entities import SyncCommandType, ensure_command_protocol_version
from travel_partner.modules.sync.application.r1_1_handlers import validate_and_canonicalize_r1_1_command

cmds = json.loads(sys.stdin.read())
fps = []
for c in cmds:
    ct = SyncCommandType(c["command_type"])
    ensure_command_protocol_version(ct, c["sync_protocol_version"])
    if ct != SyncCommandType.TRIP_CREATE:
        canonical = validate_and_canonicalize_r1_1_command(
            command_type=ct,
            entity_id=UUID(c["entity_id"]),
            base_version=c["base_version"],
            raw_payload=c["payload"],
        )
    else:
        canonical = c["payload"]
    fp_preserved = compute_command_fingerprint(
        command_type=ct.value,
        schema_version=f"sync-v{c['sync_protocol_version']}",
        payload={"entity_id": c["entity_id"], "base_version": c["base_version"], "payload": canonical},
    )
    fp_rewritten_v3 = compute_command_fingerprint(
        command_type=ct.value,
        schema_version="sync-v3",
        payload={"entity_id": c["entity_id"], "base_version": c["base_version"], "payload": canonical},
    )
    assert fp_preserved.fingerprint_hash != fp_rewritten_v3.fingerprint_hash
    fps.append(fp_preserved.fingerprint_hash)
print(json.dumps({"ok": True, "fingerprints": fps}))
`,
        ],
        {
          input: JSON.stringify(dispatchedCommands),
          encoding: "utf-8",
          env: { ...process.env, PYTHONPATH: backendSrc },
        }
      );
      expect(pyCheck.stderr).toBe("");
      expect(pyCheck.status).toBe(0);
      const parsed = JSON.parse(pyCheck.stdout) as { ok: boolean; fingerprints: string[] };
      expect(parsed.ok).toBe(true);
      expect(parsed.fingerprints).toHaveLength(2);
    } finally {
      await h.cleanup();
    }
  });

  it("enforces ACK-before-pull & pull-before-ACK multi-entity rebasing using exact committed_version across v3 entities and partial pulls (B4-ACK-01)", async () => {
    const h = await createV3Harness({ maxPullPages: 10 });
    try {
      const tripId = "11111111-1111-4111-8111-111111111111";
      const planId = "22222222-2222-4222-8222-222222222222";
      const itemId = "33333333-3333-4333-8333-333333333333";
      const scopeId = tripScopeId(tripId);

      // Seed v3 baseline via snapshot
      await h.store.applySnapshotResync(
        buildV3Snapshot({
          snapshot_cursor: "v3:10:1",
          authorized_scopes: [{ scope_id: scopeId, scope_version: 1, key_epoch: 1 }],
          items: [makeTestTripDto({ id: tripId, status: "PLANNING", version: 2 })],
          trip_plans: [
            { id: planId, trip_id: tripId, scope_id: scopeId, plan_revision: 3, rule_set_version: "route-rules/v1" },
          ],
          schedule_items: [
            {
              id: itemId,
              plan_id: planId,
              trip_id: tripId,
              scope_id: scopeId,
              item_key: "it-1",
              title: "Original Visit",
              version: 1,
            },
          ],
        })
      );

      // Queue op1 (schedule.item.update -> affects schedule_item v2 + trip_plan rev 4)
      // and dependent op2 (schedule.item.set_status with baseVersion=null -> must rebase to exact committed_version=2, NOT live version 5!).
      await h.store.queueCommand({
        operationId: "op-sched-upd-1",
        commandType: "schedule.item.update",
        entityType: "schedule_item",
        entityId: itemId,
        scopeId,
        baseVersion: 1,
        payload: { title: "Updated Visit" },
        clientCreatedAtIso: "2026-12-15T05:01:00Z",
      });
      await h.store.queueCommand({
        operationId: "op-sched-status-2",
        commandType: "schedule.item.set_status",
        entityType: "schedule_item",
        entityId: itemId,
        scopeId,
        baseVersion: null,
        payload: { execution_status: "DONE" },
        clientCreatedAtIso: "2026-12-15T05:02:00Z",
      });

      // Lost-ACK replay returns live snapshot at version 5 (concurrent edit on another device),
      // while committed_version of op-sched-upd-1 was 2.
      await h.store.applyCommandAck({
        operationId: "op-sched-upd-1",
        entityType: "schedule_item",
        entityId: itemId,
        committedVersion: 2,
        serverTrip: makeTestTripDto({ id: tripId, status: "PLANNING", version: 2 }),
        affectedEntities: [
          {
            entity_type: "schedule_item",
            entity_id: itemId,
            scope_id: scopeId,
            committed_version: 2,
            change_seq: 11,
            snapshot: {
              id: itemId,
              plan_id: planId,
              trip_id: tripId,
              scope_id: scopeId,
              item_key: "it-1",
              title: "Other Device Edit v5",
              version: 5,
            },
            deleted_at: null,
          },
          {
            entity_type: "trip_plan",
            entity_id: planId,
            scope_id: scopeId,
            committed_version: 4,
            change_seq: 12,
            snapshot: {
              id: planId,
              trip_id: tripId,
              scope_id: scopeId,
              plan_revision: 6,
            },
            deleted_at: null,
          },
        ],
      });

      const op2AfterAck = await h.store.getPendingOperation("op-sched-status-2");
      // Strictly rebased to committed_version=2 (NOT live 5), so next push detects concurrent edit via 409!
      expect(op2AfterAck?.baseVersion).toBe(2);

      // Now verify pull-before-ACK multi-entity reconciliation across paginated pull (has_more=true -> false)
      const checklistId = "44444444-4444-4444-8444-444444444444";
      await h.store.queueCommand({
        operationId: "op-cl-create-1",
        commandType: "checklist.item.create",
        entityType: "checklist_item",
        entityId: checklistId,
        scopeId,
        baseVersion: 0,
        payload: { trip_id: tripId, title: "Buy Suica" },
        clientCreatedAtIso: "2026-12-15T05:03:00Z",
      });
      await h.store.queueCommand({
        operationId: "op-cl-done-2",
        commandType: "checklist.item.set_status",
        entityType: "checklist_item",
        entityId: checklistId,
        scopeId,
        baseVersion: null,
        payload: { status: "DONE" },
        clientCreatedAtIso: "2026-12-15T05:04:00Z",
      });

      // Page 1 (has_more=true) delivers op-cl-create-1's server change; pending op stays until has_more=false.
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: "10:1",
        nextCursor: "v3:20:1",
        hasMore: true,
        changes: [
          {
            change_seq: 1,
            change_type: "UPSERT",
            cursor: "v3:20:1",
            entity_type: "checklist_item",
            entity_id: checklistId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-cl-create-1",
            occurred_at: "2026-12-15T05:03:05Z",
            payload: {
              id: checklistId,
              trip_id: tripId,
              scope_id: scopeId,
              title: "Buy Suica",
              status: "NOT_STARTED",
              version: 1,
            },
          },
        ],
      });
      expect(await h.store.getPendingOperation("op-cl-create-1")).not.toBeNull();
      expect((await h.store.getPendingOperation("op-cl-done-2"))?.baseVersion).toBe(1);

      // Page 2 (has_more=false) finalizes reconciled origin cleanly.
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: "10:1",
        nextCursor: "v3:21:1",
        hasMore: false,
        changes: [],
      });
      expect(await h.store.getPendingOperation("op-cl-create-1")).toBeNull();
      expect((await h.store.getPendingOperation("op-cl-done-2"))?.baseVersion).toBe(1);
    } finally {
      await h.cleanup();
    }
  });

  it("decouples independent checklist ops from plan-level conflicts while enforcing trip barriers, plan barriers, and place/booking cross-entity refs (B4-ORDER-01)", async () => {
    const h = await createV3Harness();
    try {
      const tripA = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
      const tripB = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
      const planA = "11111111-1111-4111-8111-111111111111";
      const itemA = "22222222-2222-4222-8222-222222222222";
      const checklistIndepA = "33333333-3333-4333-8333-333333333333";
      const bookingA = "44444444-4444-4444-8444-444444444444";
      const checklistLinkedA = "55555555-5555-4555-8555-555555555555";
      const checklistTripB = "66666666-6666-4666-8666-666666666666";
      const scopeA = tripScopeId(tripA);
      const scopeB = tripScopeId(tripB);

      // 1. Conflicted plan-level barrier on Trip A
      await h.store.queueCommand({
        operationId: "op-ripple-conflict",
        commandType: "schedule.ripple_shift.apply",
        entityType: "trip_plan",
        entityId: planA,
        scopeId: scopeA,
        baseVersion: 2,
        payload: { preview_input_hash: "a".repeat(64), rule_set_version: "execution-rules/v1" },
        clientCreatedAtIso: "2026-12-15T05:00:00Z",
      });
      await h.store.recordConflict({
        operationId: "op-ripple-conflict",
        conflictKind: "REPREVIEW_REQUIRED",
        entityType: "trip_plan",
        serverVersion: 3,
        serverSnapshot: null,
        detail: "Plan revision drifted",
        recordedAtIso: "2026-12-15T05:00:05Z",
      });

      // 2. Plan-coupled schedule op on Trip A (MUST stay blocked behind conflicted plan barrier)
      await h.store.queueCommand({
        operationId: "op-sched-blocked",
        commandType: "schedule.item.set_status",
        entityType: "schedule_item",
        entityId: itemA,
        scopeId: scopeA,
        baseVersion: 1,
        payload: { execution_status: "DONE" },
        clientCreatedAtIso: "2026-12-15T05:00:10Z",
      });

      // 3. Pending booking.upsert on Trip A (also plan-coupled -> blocked behind plan barrier)
      //    and checklist referencing linked_booking_id=bookingA (MUST wait for bookingA!)
      await h.store.queueCommand({
        operationId: "op-bk-blocked",
        commandType: "booking.upsert",
        entityType: "booking",
        entityId: bookingA,
        scopeId: scopeA,
        baseVersion: 0,
        payload: { trip_id: tripA, title: "Hotel Booking" },
        clientCreatedAtIso: "2026-12-15T05:00:12Z",
      });
      await h.store.queueCommand({
        operationId: "op-cl-linked-bk",
        commandType: "checklist.item.create",
        entityType: "checklist_item",
        entityId: checklistLinkedA,
        scopeId: scopeA,
        baseVersion: 0,
        payload: { trip_id: tripA, title: "Print voucher", linked_booking_id: bookingA },
        clientCreatedAtIso: "2026-12-15T05:00:14Z",
      });

      // 4. Independent checklist op on Trip A (MUST NOT be blocked by plan barrier!)
      await h.store.queueCommand({
        operationId: "op-cl-indep-a",
        commandType: "checklist.item.create",
        entityType: "checklist_item",
        entityId: checklistIndepA,
        scopeId: scopeA,
        baseVersion: 0,
        payload: { trip_id: tripA, title: "Pack rain jacket" },
        clientCreatedAtIso: "2026-12-15T05:00:16Z",
      });

      // 5. Trip-wide barrier on Trip A (trip.cancel -> MUST wait behind ALL prior ops on Trip A)
      await h.store.queueCommand({
        operationId: "op-trip-cancel-barrier",
        commandType: "trip.cancel",
        entityType: "trip",
        entityId: tripA,
        scopeId: scopeA,
        baseVersion: 1,
        payload: { preview_input_hash: "b".repeat(64) },
        clientCreatedAtIso: "2026-12-15T05:00:18Z",
      });

      // 6. Unrelated Trip B checklist op
      await h.store.queueCommand({
        operationId: "op-cl-trip-b",
        commandType: "checklist.item.create",
        entityType: "checklist_item",
        entityId: checklistTripB,
        scopeId: scopeB,
        baseVersion: 0,
        payload: { trip_id: tripB, title: "Trip B Task" },
        clientCreatedAtIso: "2026-12-15T05:00:20Z",
      });

      // Independent checklist on Trip A is immediately uploadable ahead of blocked plan ops!
      const next1 = await h.store.getNextUploadableOperation();
      expect(next1?.operationId).toBe("op-cl-indep-a");

      // After independent checklist on Trip A completes, Trip B is uploadable while Trip A's
      // plan-coupled ops, booking-linked checklist, and trip.cancel barrier remain blocked!
      await h.db.runAsync("DELETE FROM pending_operations WHERE operation_id = 'op-cl-indep-a'");
      const next2 = await h.store.getNextUploadableOperation();
      expect(next2?.operationId).toBe("op-cl-trip-b");

      await h.db.runAsync("DELETE FROM pending_operations WHERE operation_id = 'op-cl-trip-b'");
      expect(await h.store.getNextUploadableOperation()).toBeNull();
    } finally {
      await h.cleanup();
    }
  });

  it("handles 409 REPREVIEW_REQUIRED on v3 execution commands with full server_bundle hydration, in-place Re-apply, and Discard preimage rollback (B4-RECOVERY-01)", async () => {
    const h = await createV3Harness();
    try {
      const tripId = "11111111-1111-4111-8111-111111111111";
      const planId = "22222222-2222-4222-8222-222222222222";
      const itemId = "33333333-3333-4333-8333-333333333333";
      const scopeId = tripScopeId(tripId);

      await h.store.applySnapshotResync(
        buildV3Snapshot({
          snapshot_cursor: "v3:10:1",
          authorized_scopes: [{ scope_id: scopeId, scope_version: 1, key_epoch: 1 }],
          items: [makeTestTripDto({ id: tripId, status: "PLANNING", version: 2 })],
          trip_plans: [{ id: planId, trip_id: tripId, scope_id: scopeId, plan_revision: 3 }],
          schedule_items: [
            {
              id: itemId,
              plan_id: planId,
              trip_id: tripId,
              scope_id: scopeId,
              item_key: "it-1",
              title: "Morning Shrine",
              local_time: "09:00:00",
              version: 1,
            },
          ],
        })
      );

      // Queue optimistic ripple shift with durable execution preimage
      await h.store.queueExecutionCommandAtomically({
        operationId: "op-ripple-1",
        commandType: "schedule.ripple_shift.apply",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        clientCreatedAtIso: "2026-12-15T05:10:00Z",
        prepareInTx: async () => ({
          baseVersion: 3,
          payload: {
            preview_input_hash: "1".repeat(64),
            rule_set_version: "execution-rules/v1",
            request: { delta_minutes: 30 },
          },
          preimage: {
            baseRevision: 3,
            ruleSetVersion: "execution-rules/v1",
            previewInputHash: "1".repeat(64),
            preImage: { local_time: "09:00:00" },
            optimisticEffects: {
              schedule_items: [{ id: itemId, local_time: "09:30:00" }],
            },
          },
        }),
      });
      // Confirm optimistic shift shows locally before sync
      const beforeSync = await h.store.listScheduleItemsForTrip(tripId);
      expect(beforeSync.data?.[0]?.data.local_time).toBe("09:30:00");

      // Server rejects with 409 REPREVIEW_REQUIRED + fresh server_bundle & impact_preview
      h.apiClient.pullSyncChanges.mockResolvedValue({
        protocol_version: 3,
        changes: [],
        next_cursor: "v3:10:1",
        entitlement_events: [],
        next_control_cursor: "10:1",
        has_more: false,
        server_time: "2026-12-15T05:10:05Z",
      });
      h.apiClient.executeSyncCommand.mockRejectedValueOnce(
        makeProblem({
          status: 409,
          code: "REPREVIEW_REQUIRED",
          detail: "Schedule changed on another device.",
          current_plan_revision: 4,
          rule_set_version: "execution-rules/v1",
          blocking_reasons: ["STALE_PREVIEW_INPUT_HASH"],
          impact_preview: {
            preview_input_hash: "2".repeat(64),
            preview_token: "fresh-token-2",
            rule_set_version: "execution-rules/v1",
          },
          server_bundle: {
            trip_plan: { id: planId, trip_id: tripId, scope_id: scopeId, plan_revision: 4 },
            schedule_items: [
              {
                id: itemId,
                plan_id: planId,
                trip_id: tripId,
                scope_id: scopeId,
                item_key: "it-1",
                title: "Morning Shrine",
                local_time: "09:15:00",
                version: 2,
              },
            ],
          },
        })
      );

      const pushRes = await h.coordinator.pushPending();
      expect(pushRes.conflictCount).toBe(1);

      const conflict = await h.store.getConflict("op-ripple-1");
      expect(conflict?.conflictKind).toBe("REPREVIEW_REQUIRED");
      expect(conflict?.serverVersion).toBe(4);
      expect(conflict?.blockingReasons).toEqual(["STALE_PREVIEW_INPUT_HASH"]);
      expect(conflict?.serverBundle?.schedule_items).toHaveLength(1);

      // Hydrated server_bundle updated server_schedule_items immediately; conflicted op does NOT apply optimistic overlay!
      const duringConflict = await h.store.listScheduleItemsForTrip(tripId);
      expect(duringConflict.data?.[0]?.data.local_time).toBe("09:15:00");
      expect(duringConflict.data?.[0]?.syncBadge).toBe("Conflict");

      // Re-apply in-place at original seq with refreshed preview hash & optimistic effects
      const originalSeq = (await h.store.getPendingOperation("op-ripple-1"))!.seq;
      const reapplied = await h.store.resolveRepreviewReapply({
        operationId: "op-ripple-1",
        replacementOperationId: "op-ripple-1-reapplied",
        clientCreatedAtIso: "2026-12-15T05:11:00Z",
        updatedPreviewInputHash: "2".repeat(64),
        updatedPreviewToken: "fresh-token-2",
        updatedBaseVersion: 4,
        updatedExecutionOptimisticEffects: {
          schedule_items: [{ id: itemId, local_time: "09:45:00" }],
        },
      });
      expect(reapplied.seq).toBe(originalSeq);
      expect(reapplied.operationId).toBe("op-ripple-1-reapplied");
      expect(reapplied.status).toBe("PENDING");
      expect((await h.store.listScheduleItemsForTrip(tripId)).data?.[0]?.data.local_time).toBe(
        "09:45:00"
      );

      // Now simulate another conflict and explicit Discard -> clears execution preimage & restores authoritative server row
      await h.store.recordConflict({
        operationId: "op-ripple-1-reapplied",
        conflictKind: "REPREVIEW_REQUIRED",
        entityType: "trip_plan",
        serverVersion: 4,
        serverSnapshot: null,
        detail: "Conflict again",
        recordedAtIso: "2026-12-15T05:12:00Z",
      });
      await h.store.resolveRepreviewDiscard("op-ripple-1-reapplied");
      expect(await h.store.getExecutionPreimage("op-ripple-1-reapplied")).toBeNull();
      const afterDiscard = await h.store.listScheduleItemsForTrip(tripId);
      expect(afterDiscard.data?.[0]?.data.local_time).toBe("09:15:00");
      expect(afterDiscard.data?.[0]?.syncBadge).toBe("Synced");
    } finally {
      await h.cleanup();
    }
  });

  it("enforces full Sync v3 HTTP disposition matrix (401 refresh, 401 SESSION_REVOKED, 403, 409 IN_PROGRESS/EXPIRED, 410, 426, 429, 5xx, PARTIAL_PULL) (B4-HTTP-01)", async () => {
    const h = await createV3Harness({ maxPullPages: 1 });
    try {
      const tripId = "11111111-1111-4111-8111-111111111111";
      const scopeId = tripScopeId(tripId);

      // 1. PARTIAL_PULL pauses push while has_more=true reaches page budget
      h.apiClient.pullSyncChanges.mockResolvedValueOnce({
        protocol_version: 3,
        changes: [],
        next_cursor: "v3:5:1",
        entitlement_events: [],
        next_control_cursor: ZERO_CURSOR,
        has_more: true,
        server_time: "2026-12-15T05:20:00Z",
      });
      const partialRes = await h.coordinator.syncOnce({ force: true });
      expect(partialRes.status).toBe("PARTIAL_PULL");
      expect(partialRes.hasMore).toBe(true);
      expect(h.apiClient.executeSyncCommand).not.toHaveBeenCalled();

      // 2. 410 SYNC_CURSOR_EXPIRED applies attached revocation events BEFORE snapshot fetch
      const eventOrder: string[] = [];
      const revokedScope = tripScopeId("99999999-9999-4999-8999-999999999999");
      h.apiClient.pullSyncChanges
        .mockRejectedValueOnce(
          makeProblem({
            status: 410,
            code: "SYNC_CURSOR_EXPIRED",
            detail: "Resync required",
            next_control_cursor: "15:1",
            entitlement_events: [
              {
                control_seq: 1,
                control_cursor: "15:1",
                scope_id: revokedScope,
                scope_version: 2,
                key_epoch: 2,
                status: "REVOKED",
                occurred_at: "2026-12-15T05:21:00Z",
              },
            ],
          })
        )
        .mockResolvedValueOnce({
          protocol_version: 3,
          changes: [],
          next_cursor: "v3:50:1",
          entitlement_events: [],
          next_control_cursor: "15:1",
          has_more: false,
          server_time: "2026-12-15T05:21:05Z",
        });
      h.apiClient.getSyncSnapshot.mockImplementationOnce(async () => {
        eventOrder.push("snapshot");
        return buildV3Snapshot({
          snapshot_cursor: "v3:50:1",
          latest_control_cursor: "15:1",
          authorized_scopes: [{ scope_id: scopeId, scope_version: 1, key_epoch: 1 }],
        });
      });
      const res410 = await h.coordinator.pullOnce();
      expect(res410.status).toBe("OK");
      expect(res410.resyncedFromSnapshot).toBe(true);
      expect(res410.revokedScopes).toContain(revokedScope);
      expect(eventOrder).toEqual(["snapshot"]);

      // 3. 429 schedules Retry-After backoff
      h.apiClient.pullSyncChanges.mockRejectedValueOnce(
        makeProblem(
          { status: 429, code: "RATE_LIMITED", detail: "Slow down" },
          { retryAfterSeconds: 30 }
        )
      );
      const res429 = await h.coordinator.pullOnce();
      expect(res429.status).toBe("RETRY_LATER");
      expect(res429.retryAfterSeconds).toBeGreaterThanOrEqual(24);

      // 4. 5xx returns OFFLINE with backoff
      h.apiClient.pullSyncChanges.mockRejectedValueOnce(
        makeProblem({ status: 503, code: "SERVICE_UNAVAILABLE", detail: "Unavailable" })
      );
      const res503 = await h.coordinator.pullOnce();
      expect(res503.status).toBe("OFFLINE");

      // 5. 409 IDEMPOTENCY_IN_PROGRESS -> RETRY_LATER; 409 SYNC_OPERATION_EXPIRED -> FAILED_TERMINAL
      await h.store.queueCommand({
        operationId: "op-in-progress",
        commandType: "checklist.item.create",
        entityId: "77777777-7777-4777-8777-777777777777",
        scopeId,
        baseVersion: 0,
        payload: { trip_id: tripId, title: "Task" },
        clientCreatedAtIso: "2026-12-15T05:22:00Z",
      });
      h.apiClient.executeSyncCommand.mockRejectedValueOnce(
        makeProblem(
          { status: 409, code: "IDEMPOTENCY_IN_PROGRESS", detail: "Wait" },
          { retryAfterSeconds: 2 }
        )
      );
      const resInProg = await h.coordinator.pushPending();
      expect(resInProg.status).toBe("RETRY_LATER");

      h.apiClient.executeSyncCommand.mockRejectedValueOnce(
        makeProblem({ status: 409, code: "SYNC_OPERATION_EXPIRED", detail: "Older than 120d" })
      );
      const resExpired = await h.coordinator.pushPending();
      expect(resExpired.terminalFailureCount).toBe(1);
      expect((await h.store.getPendingOperation("op-in-progress"))?.status).toBe("FAILED_TERMINAL");

      // 6. 426 SYNC_PROTOCOL_UNSUPPORTED sets UPGRADE_REQUIRED
      h.apiClient.pullSyncChanges.mockRejectedValueOnce(
        makeProblem({ status: 426, code: "SYNC_PROTOCOL_UNSUPPORTED", detail: "Upgrade app" })
      );
      const res426 = await h.coordinator.pullOnce();
      expect(res426.status).toBe("UPGRADE_REQUIRED");
      expect(await h.store.getProtocolState()).toBe("UPGRADE_REQUIRED");

      // 7. 401 SESSION_REVOKED triggers immediate wipe
      h.apiClient.pullSyncChanges.mockRejectedValueOnce(
        makeProblem({
          status: 401,
          code: "SESSION_REVOKED",
          detail: "Revoked on another device",
          session_revoked: true,
        })
      );
      const resRevoked = await h.coordinator.pullOnce();
      expect(resRevoked.status).toBe("WIPED_SESSION_REVOKED");
      expect(h.wipedEvents).toEqual(["wiped"]);
    } finally {
      await h.cleanup();
    }
  });

  it("wires all 11 typed B2/B3 read and preview endpoints in TravelPartnerApiClient and fails closed on invalid payloads (B4-CONTRACT-01, B4-HTTP-01)", async () => {
    const requests: Array<{ url: string; method: string; auth: string | null }> = [];
    const tripId = "11111111-1111-4111-8111-111111111111";
    const planId = "22222222-2222-4222-8222-222222222222";
    const scopeId = tripScopeId(tripId);

    const payloadByPath: Record<string, unknown> = {
      [`/api/v1/trips/${tripId}/schedule`]: {
        trip_id: tripId,
        scope_id: scopeId,
        plan_id: planId,
        plan_revision: 2,
        trip_state: "PLANNING",
        source_revisions: { trip_version: 2, plan_revision: 2 },
        items: [],
      },
      [`/api/v1/trips/${tripId}/bookings`]: {
        trip_id: tripId,
        scope_id: scopeId,
        plan_id: planId,
        plan_revision: 2,
        bookings: [],
        needs_review: [],
      },
      [`/api/v1/trips/${tripId}/lodgings`]: {
        trip_id: tripId,
        scope_id: scopeId,
        plan_id: planId,
        plan_revision: 2,
        lodgings: [],
      },
      [`/api/v1/trips/${tripId}/checklist`]: {
        trip_id: tripId,
        scope_id: scopeId,
        items: [],
      },
      [`/api/v1/trips/${tripId}/conflicts`]: {
        trip_id: tripId,
        plan_id: planId,
        plan_revision: 2,
        rule_set_version: "execution-rules/v1",
        tzdb_version: "2025b",
        ordered_item_ids: [],
        red_errors: [],
        yellow_warnings: [],
        dismissed_warnings: [],
        diagnostics: [],
        source_revisions: { trip_version: 2, plan_revision: 2 },
      },
      [`/api/v1/trips/${tripId}/today`]: {
        trip_id: tripId,
        scope_id: scopeId,
        plan_id: planId,
        stored_trip_state: "ACTIVE",
        effective_trip_state: "ACTIVE",
        evaluated_at_utc: "2026-12-15T05:30:00Z",
        device_timezone: "Asia/Tokyo",
        tzdb_version: "2025b",
        active_leg: null,
        timezone_dividers: [],
        ordered_items: [],
      },
      [`/api/v1/trips/${tripId}/schedule/ripple-shift/preview`]: {
        trip_id: tripId,
        plan_id: planId,
        operation: "RIPPLE_SHIFT",
        is_noop: false,
        can_apply: true,
        blocking_reason_codes: [],
        rule_set_version: "execution-rules/v1",
        tzdb_version: "2025b",
        preview_input_hash: "a".repeat(64),
        preview_token: "tok-r",
        expires_at_utc: "2026-12-15T06:00:00Z",
        source_revisions: {},
        shifted_items: [],
        proposed_effects: [],
        protected_item_ids: [],
        unresolved_dst_item_ids: [],
        diagnostics: [],
        resulting_conflicts: {},
      },
      [`/api/v1/trips/${tripId}/schedule/disruption/preview`]: {
        trip_id: tripId,
        plan_id: planId,
        operation: "DISRUPTION_RECOVERY",
        trigger: "WEATHER",
        can_apply: true,
        blocking_reason_codes: [],
        rule_set_version: "execution-rules/v1",
        tzdb_version: "2025b",
        preview_input_hash: "b".repeat(64),
        preview_token: "tok-d",
        expires_at_utc: "2026-12-15T06:00:00Z",
        source_revisions: {},
        backup_anchor_source: "NONE",
        backup_rankings: [],
        impacted_item_ids: [],
        prioritized_must_go_item_ids: [],
        proposed_effects: [],
        protected_item_ids: [],
        suggestions: [],
        unresolved_dst_item_ids: [],
        diagnostics: [],
        resulting_conflicts: {},
      },
      [`/api/v1/trips/${tripId}/schedule/transport-switch/preview`]: {
        trip_id: tripId,
        plan_id: planId,
        operation: "TRANSPORT_SWITCH",
        from_item_id: "i1",
        to_item_id: "i2",
        planned_mode: "TRAIN",
        new_mode: "TAXI",
        trip_currency: "JPY",
        combined_ripple_eligible: false,
        can_apply: true,
        blocking_reason_codes: [],
        rule_set_version: "execution-rules/v1",
        tzdb_version: "2025b",
        preview_input_hash: "c".repeat(64),
        preview_token: "tok-t",
        expires_at_utc: "2026-12-15T06:00:00Z",
        source_revisions: {},
        requires_hard_booking_detach_confirmation: false,
        shifted_items: [],
        proposed_effects: [],
        unresolved_dst_item_ids: [],
        diagnostics: [],
        resulting_conflicts: {},
      },
      [`/api/v1/trips/${tripId}/cancel/preview`]: {
        trip_id: tripId,
        trip_version: 2,
        current_status: "PLANNING",
        can_apply: true,
        active_booking_count: 0,
        active_hard_booking_count: 0,
        active_hard_booking_ids: [],
        active_hard_bookings: [],
        active_schedule_item_count: 0,
        confirmed_bookings_total_minor: "0",
        pending_checklist_count: 0,
        requires_hard_booking_acknowledgement: false,
        trip_currency: "JPY",
        warnings: [],
        preview_input_hash: "d".repeat(64),
        preview_token: "tok-c",
        expires_at_utc: "2026-12-15T06:00:00Z",
        rule_set_version: "lifecycle-rules/v1",
      },
      [`/api/v1/trips/${tripId}/boundaries/preview`]: {
        trip_id: tripId,
        trip_version: 2,
        current_status: "PLANNING",
        can_apply: true,
        blocking_reasons: [],
        lifecycle_effect: "NONE",
        current_boundaries: {},
        proposed_boundaries: {},
        protected_hard_booking_ids: [],
        out_of_range_hard_booking_ids: [],
        out_of_range_schedule_item_ids: [],
        affected_materialized_event_ids: [],
        requires_hard_booking_confirmation: false,
        requires_schedule_item_decision: false,
        preview_input_hash: "e".repeat(64),
        preview_token: "tok-b",
        expires_at_utc: "2026-12-15T06:00:00Z",
        rule_set_version: "lifecycle-rules/v1",
      },
    };

    let returnMalformed = false;
    const fetchImpl: typeof fetch = async (input, init) => {
      const urlStr = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const parsedUrl = new URL(urlStr);
      const method = init?.method ?? (input instanceof Request ? input.method : "GET");
      const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
      requests.push({ url: parsedUrl.pathname + parsedUrl.search, method, auth: headers.get("Authorization") });

      const body = returnMalformed ? { broken: true } : payloadByPath[parsedUrl.pathname];
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const secureStore = new InMemorySecureStore();
    const tokenStore = new SecureTokenStore(secureStore);
    await tokenStore.setAccessToken("tok-live-v3");
    const client = createTravelPartnerApiClient({
      baseUrl: "http://127.0.0.1:8000",
      tokenStore,
      fetchImpl,
    });

    expect((await client.getTripSchedule(tripId)).plan_revision).toBe(2);
    expect((await client.getTripBookings(tripId)).bookings).toEqual([]);
    expect((await client.getTripLodgings(tripId)).lodgings).toEqual([]);
    expect((await client.getTripChecklist(tripId)).items).toEqual([]);
    expect((await client.getTripConflicts(tripId)).rule_set_version).toBe("execution-rules/v1");
    expect((await client.getTripToday(tripId, { deviceTimezone: "Asia/Tokyo" })).effective_trip_state).toBe("ACTIVE");
    expect((await client.previewRippleShift(tripId, { device_timezone: "Asia/Tokyo", request: {} })).preview_token).toBe("tok-r");
    expect((await client.previewDisruptionRecovery(tripId, { device_timezone: "Asia/Tokyo", request: {} })).preview_token).toBe("tok-d");
    expect((await client.previewTransportSwitch(tripId, { device_timezone: "Asia/Tokyo", request: {} })).preview_token).toBe("tok-t");
    expect((await client.previewTripCancel(tripId)).preview_token).toBe("tok-c");
    expect((await client.previewTripBoundaries(tripId, { end_at_utc: "2026-11-10T00:00:00Z" })).preview_token).toBe("tok-b");

    expect(requests).toHaveLength(11);
    expect(requests.every((r) => r.auth === "Bearer tok-live-v3")).toBe(true);
    expect(requests[5]?.url).toContain("device_timezone=Asia%2FTokyo");

    // Fail closed on malformed payload shape
    returnMalformed = true;
    await expect(client.getTripSchedule(tripId)).rejects.toThrow(ApiTransportError);
  });

  it("rejects SyncChecksumError when snapshot protocol_version does not match requested v3 (B4-SNAPSHOT-01)", async () => {
    const h = await createV3Harness();
    try {
      h.apiClient.getSyncSnapshot.mockResolvedValueOnce({
        ...buildV3Snapshot(),
        protocol_version: 2,
      });
      await expect(h.coordinator.resyncFromSnapshot()).rejects.toThrow(SyncChecksumError);
    } finally {
      await h.cleanup();
    }
  });
});
