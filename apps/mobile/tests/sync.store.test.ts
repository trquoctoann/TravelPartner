import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type {
  SyncChangeResponseDto,
  SyncSnapshotResponseDto,
  TripResponseDto,
} from "@/platform/api/errors";
import {
  BACKOFF_MAX_MS,
  canonicalizeJson,
  compareCursor,
  computeBackoffDelayMs,
  computeSnapshotChecksum,
  isValidCursor,
  parseCursorTuple,
  SyncChecksumError,
  tripScopeId,
  ZERO_CURSOR,
} from "@/platform/sync/cursor";
import { LOCAL_ACCOUNT_SCHEMA_VERSION, SyncStore } from "@/platform/sync/syncStore";

import { RealSqliteBridgeAdapter } from "./helpers/realSqliteAdapter";

function makeTripDto(overrides: Partial<TripResponseDto> = {}): TripResponseDto {
  const id = overrides.id ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    scope_id: overrides.scope_id ?? tripScopeId(id),
    mode: "SOLO",
    status: "EXPLORING",
    title: "Kyoto Autumn Trip",
    destination_summary: "Kyoto, Japan",
    notes: "Bring rail pass",
    base_currency: "JPY",
    currency_registry_version: "iso4217-subset/v1",
    expected_travelers: 1,
    start_timezone: "Asia/Tokyo",
    end_timezone: "Asia/Tokyo",
    start_at_utc: "2026-11-01T00:00:00Z",
    end_at_utc: "2026-11-10T00:00:00Z",
    version: 1,
    deleted_at: null,
    created_at: "2026-12-04T09:00:00Z",
    updated_at: "2026-12-04T09:00:00Z",
    ...overrides,
  };
}

describe("Production sync cursors, JCS checksum parity, and backoff", () => {
  it("validates and compares commit-safe xid8:seq cursors including uint64/int64 bounds", () => {
    expect(isValidCursor(ZERO_CURSOR)).toBe(true);
    expect(isValidCursor("18446744073709551615:9223372036854775807")).toBe(true);
    expect(isValidCursor("18446744073709551616:1")).toBe(false); // > uint64 max
    expect(isValidCursor("1:9223372036854775808")).toBe(false); // > int64 max
    expect(isValidCursor("01:1")).toBe(false);
    expect(isValidCursor("-1:1")).toBe(false);
    expect(isValidCursor("abc")).toBe(false);

    expect(parseCursorTuple("42:100")).toEqual([42n, 100n]);
    expect(compareCursor("0:0", "1:0")).toBe(-1);
    expect(compareCursor("10:2", "10:10")).toBe(-1);
    expect(compareCursor("10:10", "10:10")).toBe(0);
    expect(compareCursor("11:1", "10:999")).toBe(1);
    expect(() => parseCursorTuple("bad:cursor")).toThrow("Invalid sync cursor");
  });

  it("matches FastAPI compute_snapshot_checksum byte-for-byte with Unicode and emoji", () => {
    // Golden SHA-256 generated directly by backend travel_partner.modules.sync.domain.entities.compute_snapshot_checksum
    const expectedBackendDigest =
      "99e05bfe5ca14386381a7d0ceaa04cc9d0d9f3dc7f8506139f325f77e8511803";

    const digest = computeSnapshotChecksum({
      snapshot_cursor: "9001:42",
      authorized_scopes: [
        {
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          scope_version: 1,
          key_epoch: 1,
        },
      ],
      items: [
        {
          id: "11111111-1111-4111-8111-111111111111",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          mode: "SOLO",
          status: "EXPLORING",
          title: "Chuyến đi Đà Lạt 🏔️",
          destination_summary: "Đà Lạt, Việt Nam",
          notes: "Cà phê sáng & 東京",
          base_currency: "VND",
          currency_registry_version: "iso4217-subset/v1",
          expected_travelers: 2,
          start_timezone: "Asia/Ho_Chi_Minh",
          end_timezone: undefined, // Must normalize to null identically to Python None
          start_at_utc: "2026-12-20T01:00:00Z",
          end_at_utc: null,
          version: 3,
          deleted_at: undefined,
          created_at: "2026-12-04T09:00:00Z",
          updated_at: "2026-12-04T10:30:00Z",
        },
      ],
      tombstones: [
        {
          id: "22222222-2222-4222-8222-222222222222",
          scope_id: "trip:22222222-2222-4222-8222-222222222222",
          version: 4,
          deleted_at: "2026-12-04T11:00:00Z",
          updated_at: "2026-12-04T11:00:00Z",
        },
      ],
    });

    expect(digest).toBe(expectedBackendDigest);
    expect(() => canonicalizeJson({ x: 1.5 })).toThrow("Non-integer numbers");
  });

  it("computes bounded exponential backoff (2s..300s) with ±20% jitter and Retry-After floor", () => {
    // Midpoint jitter (0.5 -> multiplier 1.0): 2s, 4s, 8s, 16s, 32s, 64s, 128s, 256s, 300s cap
    expect(computeBackoffDelayMs({ consecutiveFailures: 1, jitterRandom: 0.5 })).toBe(2_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 2, jitterRandom: 0.5 })).toBe(4_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 3, jitterRandom: 0.5 })).toBe(8_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 4, jitterRandom: 0.5 })).toBe(16_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 5, jitterRandom: 0.5 })).toBe(32_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 6, jitterRandom: 0.5 })).toBe(64_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 7, jitterRandom: 0.5 })).toBe(128_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 8, jitterRandom: 0.5 })).toBe(256_000);
    expect(computeBackoffDelayMs({ consecutiveFailures: 12, jitterRandom: 1.0 })).toBe(
      BACKOFF_MAX_MS
    );

    // ±20% jitter boundaries on failure 1 (2000ms -> 1600ms .. 2400ms)
    expect(computeBackoffDelayMs({ consecutiveFailures: 1, jitterRandom: 0.0 })).toBe(1_600);
    expect(computeBackoffDelayMs({ consecutiveFailures: 1, jitterRandom: 1.0 })).toBe(2_400);

    // Retry-After floor overrides smaller backoff and respects cap
    expect(
      computeBackoffDelayMs({ consecutiveFailures: 1, retryAfterSeconds: 10, jitterRandom: 0.0 })
    ).toBe(10_000);
    expect(
      computeBackoffDelayMs({ consecutiveFailures: 0, retryAfterSeconds: 0, jitterRandom: 0.5 })
    ).toBe(1_000);
    expect(
      computeBackoffDelayMs({ consecutiveFailures: 0, retryAfterSeconds: 999, jitterRandom: 0.5 })
    ).toBe(BACKOFF_MAX_MS);
  });
});

describe("SyncStore (real on-disk SQLite 3)", () => {
  let tmpDir: string;
  let db: RealSqliteBridgeAdapter;
  let store: SyncStore;

  beforeEach(async () => {
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-store-"));
    db = await RealSqliteBridgeAdapter.open(path.join(tmpDir, "account.db"));
    store = new SyncStore(db);
    const version = await store.initialize();
    expect(version).toBe(LOCAL_ACCOUNT_SCHEMA_VERSION);
  });

  afterEach(async () => {
    await db.closeAsync();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("persists account_profile and sync_meta cleanly across queries", async () => {
    await store.saveAccountProfile({
      account_id: "acct-1",
      display_name: "Nguyễn Minh",
      preferred_locale: "vi-VN",
      preferred_currency: "VND",
      home_timezone: "Asia/Ho_Chi_Minh",
      status: "ACTIVE",
      session_epoch: 2,
      current_session_id: "sess-1",
      version: 3,
      created_at: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-04T09:00:00Z",
      created: false,
    });

    const profile = await store.getAccountProfile();
    expect(profile).toEqual({
      accountId: "acct-1",
      displayName: "Nguyễn Minh",
      preferredLocale: "vi-VN",
      preferredCurrency: "VND",
      homeTimezone: "Asia/Ho_Chi_Minh",
      sessionEpoch: 2,
      currentSessionId: "sess-1",
      version: 3,
      updatedAt: "2026-12-04T09:00:00Z",
    });

    await store.setAuthState("REAUTH_REQUIRED");
    await store.setProtocolState("UPGRADE_REQUIRED");
    await store.setLastSyncedAt("2026-12-04T10:00:00Z");
    await store.recordBackoff({ consecutiveFailures: 3, nextRetryAtMs: 1_765_000_000_000 });

    expect(await store.getAuthState()).toBe("REAUTH_REQUIRED");
    expect(await store.getProtocolState()).toBe("UPGRADE_REQUIRED");
    expect(await store.getLastSyncedAt()).toBe("2026-12-04T10:00:00Z");
    expect(await store.getBackoffState()).toEqual({
      consecutiveFailures: 3,
      nextRetryAtMs: 1_765_000_000_000,
    });

    await store.resetBackoff();
    expect(await store.getBackoffState()).toEqual({
      consecutiveFailures: 0,
      nextRetryAtMs: null,
    });
    expect(await db.integrityCheck()).toBe("ok");
  });

  it("handles ACK-before-pull, pull-before-ACK, and dependent base_version rebasing atomically", async () => {
    const tripId = "11111111-1111-4111-8111-111111111111";

    // Queue create -> update -> update offline before any server confirmation
    await store.queueCreateTrip({
      operationId: "op-create-1",
      tripId,
      title: "Hội An Escape",
      destinationSummary: "Hội An, Việt Nam",
      notes: "Draft 1",
      baseCurrency: "VND",
      expectedTravelers: 2,
      clientCreatedAtIso: "2026-12-04T10:00:00Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-update-2",
      tripId,
      patch: { title: "Hội An Lantern Week", notes: "Draft 2" },
      clientCreatedAtIso: "2026-12-04T10:01:00Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-update-3",
      tripId,
      patch: { notes: "Draft 3 final" },
      clientCreatedAtIso: "2026-12-04T10:02:00Z",
    });

    // Live overlay shows latest pending edits + Pending sync badge (never Synced optimistically)
    const beforeSync = await store.getVisibleTrip(tripId);
    expect(beforeSync).toMatchObject({
      title: "Hội An Lantern Week",
      destinationSummary: "Hội An, Việt Nam",
      notes: "Draft 3 final",
      syncBadge: "Pending sync",
      pendingCount: 3,
    });

    // Dependent updates start with baseVersion = null until head commits
    const opsInitial = await store.listAllPendingOperations();
    expect(opsInitial.map((o) => [o.operationId, o.baseVersion])).toEqual([
      ["op-create-1", 0],
      ["op-update-2", null],
      ["op-update-3", null],
    ]);

    // 1. ACK-before-pull for op-create-1 -> commits v1 and rebases op-update-2 to base_version=1
    await store.applyCommandAck({
      operationId: "op-create-1",
      serverTrip: makeTripDto({
        id: tripId,
        title: "Hội An Escape",
        destination_summary: "Hội An, Việt Nam",
        notes: "Draft 1",
        base_currency: "VND",
        expected_travelers: 2,
        version: 1,
        updated_at: "2026-12-04T10:00:05Z",
      }),
    });

    const opsAfterAck = await store.listAllPendingOperations();
    expect(opsAfterAck.map((o) => [o.operationId, o.baseVersion])).toEqual([
      ["op-update-2", 1],
      ["op-update-3", null],
    ]);

    // 2. Pull-before-ACK for op-update-2 (origin_operation_id matches!) -> removes op-update-2 & rebases op-update-3 to v2
    const pullChange: SyncChangeResponseDto = {
      change_seq: 2,
      cursor: "50:2",
      scope_id: tripScopeId(tripId),
      entity_type: "trip",
      entity_id: tripId,
      change_type: "UPSERT",
      entity_version: 2,
      origin_operation_id: "op-update-2",
      payload: makeTripDto({
        id: tripId,
        title: "Hội An Lantern Week",
        destination_summary: "Hội An, Việt Nam",
        notes: "Draft 2",
        base_currency: "VND",
        expected_travelers: 2,
        version: 2,
        updated_at: "2026-12-04T10:01:05Z",
      }),
      occurred_at: "2026-12-04T10:01:05Z",
    };

    await store.applyPullBatch({
      entitlementEvents: [],
      nextControlCursor: ZERO_CURSOR,
      changes: [pullChange],
      nextCursor: "50:2",
    });

    const opsAfterPullBeforeAck = await store.listAllPendingOperations();
    expect(opsAfterPullBeforeAck.map((o) => [o.operationId, o.baseVersion])).toEqual([
      ["op-update-3", 2],
    ]);
    expect(await store.getCursor()).toBe("50:2");

    // 3. Final ACK commits op-update-3 -> badge becomes Synced
    await store.applyCommandAck({
      operationId: "op-update-3",
      serverTrip: makeTripDto({
        id: tripId,
        title: "Hội An Lantern Week",
        destination_summary: "Hội An, Việt Nam",
        notes: "Draft 3 final",
        base_currency: "VND",
        expected_travelers: 2,
        version: 3,
        updated_at: "2026-12-04T10:02:05Z",
      }),
    });

    const synced = await store.getVisibleTrip(tripId);
    expect(synced).toMatchObject({
      title: "Hội An Lantern Week",
      notes: "Draft 3 final",
      version: 3,
      syncBadge: "Synced",
      pendingCount: 0,
    });
  });

  it("enforces blocking badge precedence (Conflict > Sync failed > Pending sync > Synced) and conflict resolution", async () => {
    const tripA = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
    const tripB = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";

    // Seed both trips on server
    await store.applyCommandAck({
      operationId: "seed-a",
      serverTrip: makeTripDto({ id: tripA, title: "Trip A v1", version: 1 }),
    });
    await store.applyCommandAck({
      operationId: "seed-b",
      serverTrip: makeTripDto({ id: tripB, title: "Trip B v1", version: 1 }),
    });

    // Queue 2 edits on Trip A and 1 edit on Trip B
    await store.queueUpdateTrip({
      operationId: "op-a-1",
      tripId: tripA,
      patch: { title: "Trip A Local Conflict" },
      clientCreatedAtIso: "2026-12-04T10:10:00Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-a-2",
      tripId: tripA,
      patch: { notes: "Trip A Downstream Pending" },
      clientCreatedAtIso: "2026-12-04T10:11:00Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-b-1",
      tripId: tripB,
      patch: { title: "Trip B Terminal Failure" },
      clientCreatedAtIso: "2026-12-04T10:12:00Z",
    });

    // Record conflict on op-a-1 and terminal failure on op-b-1
    const serverTripAv2 = makeTripDto({
      id: tripA,
      title: "Trip A Server v2",
      version: 2,
      updated_at: "2026-12-04T10:09:00Z",
    });
    await store.recordConflict({
      operationId: "op-a-1",
      serverVersion: 2,
      serverSnapshot: serverTripAv2,
      detail: "Version mismatch: expected 1, server is 2.",
      recordedAtIso: "2026-12-04T10:15:00Z",
    });
    await store.markOperationFailedTerminal({
      operationId: "op-b-1",
      errorCode: "SYNC_OPERATION_EXPIRED",
      errorDetail: "Operation exceeded 120-day offline window.",
    });

    // Neither op-a-2 (blocked behind conflicted op-a-1) nor op-b-1 (FAILED_TERMINAL) is uploadable
    expect(await store.getNextUploadableOperation()).toBeNull();

    // Unrelated Trip C remains uploadable while A & B are blocked
    const tripC = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
    await store.queueCreateTrip({
      operationId: "op-c-1",
      tripId: tripC,
      title: "Trip C Independent",
      destinationSummary: "Sapa",
      clientCreatedAtIso: "2026-12-04T10:16:00Z",
    });
    expect((await store.getNextUploadableOperation())?.operationId).toBe("op-c-1");

    // Verify badge precedence: Conflict > Sync failed > Pending sync
    const viewA = await store.getVisibleTrip(tripA);
    const viewB = await store.getVisibleTrip(tripB);
    const viewC = await store.getVisibleTrip(tripC);
    expect(viewA?.syncBadge).toBe("Conflict");
    expect(viewA?.hasConflict).toBe(true);
    expect(viewB?.syncBadge).toBe("Sync failed");
    expect(viewB?.hasTerminalFailure).toBe(true);
    expect(viewC?.syncBadge).toBe("Pending sync");

    // Also test Conflict > Sync failed when both exist on same entity
    await store.markOperationFailedTerminal({
      operationId: "op-a-2",
      errorCode: "IDEMPOTENCY_MISMATCH",
      errorDetail: "Mismatch",
    });
    expect((await store.getVisibleTrip(tripA))?.syncBadge).toBe("Conflict");

    // Resolve Trip A conflict with KeepLocalAsNewEdit -> replaces op-a-1 in-place at head seq with baseVersion=2
    await store.resolveConflictKeepLocalAsNewEdit({
      operationId: "op-a-1",
      replacementOperationId: "op-a-1-retry",
      clientCreatedAtIso: "2026-12-04T10:20:00Z",
      updatedPayload: { title: "Trip A Merged Title" },
    });

    expect(await store.listConflicts()).toHaveLength(0);
    expect(await store.listConflicts({ includeResolved: true })).toHaveLength(1);
    const rebasedHead = await store.getPendingOperation("op-a-1-retry");
    expect(rebasedHead).toMatchObject({
      status: "PENDING",
      baseVersion: 2,
    });

    // Also verify resolveConflictKeepServer deletes conflicted op and rebases downstream PENDING op
    const tripD = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
    await store.applyCommandAck({
      operationId: "seed-d",
      serverTrip: makeTripDto({ id: tripD, version: 1 }),
    });
    await store.queueUpdateTrip({
      operationId: "op-d-1",
      tripId: tripD,
      patch: { title: "Stale edit" },
      clientCreatedAtIso: "2026-12-04T10:21:00Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-d-2",
      tripId: tripD,
      patch: { notes: "Keep this downstream edit" },
      clientCreatedAtIso: "2026-12-04T10:22:00Z",
    });
    await store.recordConflict({
      operationId: "op-d-1",
      serverVersion: 5,
      serverSnapshot: makeTripDto({ id: tripD, title: "Server v5", version: 5 }),
      detail: "Stale",
      recordedAtIso: "2026-12-04T10:23:00Z",
    });
    await store.resolveConflictKeepServer("op-d-1");
    expect(await store.getPendingOperation("op-d-1")).toBeNull();
    expect((await store.getPendingOperation("op-d-2"))?.baseVersion).toBe(5);
  });

  it("prevents tombstone resurrection, aborts bad snapshot checksums, and preserves offline creates on snapshot swap", async () => {
    const serverKeepId = "11111111-1111-4111-8111-111111111111";
    const serverRevokedId = "22222222-2222-4222-8222-222222222222";
    const tombstonedId = "33333333-3333-4333-8333-333333333333";
    const offlineNewId = "44444444-4444-4444-8444-444444444444";

    // Seed two server-known trips + pending update on revoked trip + unconfirmed offline create
    await store.applyCommandAck({
      operationId: "seed-keep",
      serverTrip: makeTripDto({ id: serverKeepId, title: "Old Keep", version: 1 }),
    });
    await store.applyCommandAck({
      operationId: "seed-revoked",
      serverTrip: makeTripDto({ id: serverRevokedId, title: "Revoked Trip", version: 1 }),
    });
    await store.queueUpdateTrip({
      operationId: "op-revoked-draft",
      tripId: serverRevokedId,
      patch: { notes: "Must be purged when scope revoked" },
      clientCreatedAtIso: "2026-12-04T11:00:00Z",
    });
    await store.queueCreateTrip({
      operationId: "op-offline-new",
      tripId: offlineNewId,
      title: "Brand New Offline Trip",
      destinationSummary: "Phú Quốc",
      clientCreatedAtIso: "2026-12-04T11:05:00Z",
    });

    // 1. Corrupt snapshot checksum MUST abort before mutating server_trips or cursor
    const badSnapshot: SyncSnapshotResponseDto = {
      protocol_version: 1,
      snapshot_cursor: "99:10",
      latest_control_cursor: "99:1",
      authorized_scopes: [
        { scope_id: tripScopeId(serverKeepId), scope_version: 2, key_epoch: 1 },
      ],
      items: [makeTripDto({ id: serverKeepId, title: "New Keep v4", version: 4 })],
      tombstones: [],
      checksum_sha256: "0".repeat(64),
      generated_at: "2026-12-04T11:10:00Z",
    };

    await expect(store.applySnapshotResync(badSnapshot)).rejects.toThrow(SyncChecksumError);
    expect(await store.getCursor()).toBe(ZERO_CURSOR);
    expect((await store.getVisibleTrip(serverKeepId))?.title).toBe("Old Keep");

    // 2. Valid snapshot atomically swaps server_trips, purges revoked server-known scope,
    //    inserts tombstone, AND preserves unconfirmed offline trip.create!
    const validBase = {
      protocol_version: 1,
      snapshot_cursor: "99:10",
      latest_control_cursor: "99:2",
      authorized_scopes: [
        { scope_id: tripScopeId(serverKeepId), scope_version: 2, key_epoch: 1 },
        { scope_id: tripScopeId(tombstonedId), scope_version: 1, key_epoch: 1 },
      ],
      items: [makeTripDto({ id: serverKeepId, title: "New Keep v4", version: 4 })],
      tombstones: [
        {
          id: tombstonedId,
          scope_id: tripScopeId(tombstonedId),
          version: 3,
          deleted_at: "2026-12-04T11:08:00Z",
          updated_at: "2026-12-04T11:08:00Z",
        },
      ],
      generated_at: "2026-12-04T11:10:00Z",
    };
    const validSnapshot: SyncSnapshotResponseDto = {
      ...validBase,
      checksum_sha256: computeSnapshotChecksum(validBase),
    };

    const { newlyRevokedScopeIds } = await store.applySnapshotResync(validSnapshot);
    expect(newlyRevokedScopeIds).toEqual([tripScopeId(serverRevokedId)]);
    expect(await store.getCursor()).toBe("99:10");
    expect(await store.getControlCursor()).toBe("99:2");

    // Revoked trip & its pending draft are completely purged
    expect(await store.getVisibleTrip(serverRevokedId)).toBeNull();
    expect(await store.getPendingOperation("op-revoked-draft")).toBeNull();

    // Unconfirmed offline trip.create is strictly preserved!
    expect(await store.getPendingOperation("op-offline-new")).not.toBeNull();
    expect((await store.getVisibleTrip(offlineNewId))?.title).toBe("Brand New Offline Trip");

    // Tombstone is hidden from visible trips AND resists equal/older non-tombstone replay
    expect(await store.getVisibleTrip(tombstonedId)).toBeNull();
    await store.applyPullBatch({
      entitlementEvents: [],
      nextControlCursor: "99:2",
      changes: [
        {
          change_seq: 11,
          cursor: "100:11",
          scope_id: tripScopeId(tombstonedId),
          entity_type: "trip",
          entity_id: tombstonedId,
          change_type: "UPSERT",
          entity_version: 3, // equal to tombstone version -> MUST NOT resurrect!
          origin_operation_id: "stale-replay-op",
          payload: makeTripDto({
            id: tombstonedId,
            title: "Zombie Trip",
            version: 3,
            deleted_at: null,
          }),
          occurred_at: "2026-12-04T11:07:00Z",
        },
      ],
      nextCursor: "100:11",
    });
    expect(await store.getVisibleTrip(tombstonedId)).toBeNull();
    expect(await db.integrityCheck()).toBe("ok");
  });

  it("hides revoked scopes immediately on lockRevokedScopes before SQLite row deletion", async () => {
    const tripId = "55555555-5555-4555-8555-555555555555";
    await store.applyCommandAck({
      operationId: "seed-5",
      serverTrip: makeTripDto({ id: tripId, title: "Secret Trip", version: 1 }),
    });
    expect(await store.getVisibleTrip(tripId)).not.toBeNull();

    const locked = await store.lockRevokedScopes([
      {
        control_seq: 1,
        control_cursor: "10:1",
        scope_id: tripScopeId(tripId),
        scope_version: 2,
        key_epoch: 2,
        status: "REVOKED",
        occurred_at: "2026-12-04T12:00:00Z",
      },
    ]);
    expect(locked).toEqual([tripScopeId(tripId)]);
    // Even while raw row still exists pre-purge, UI read model fails closed!
    expect(await store.getVisibleTrip(tripId)).toBeNull();
    expect(await store.listRawServerTrips()).toHaveLength(1);
  });

  it("rebases dependent ops using committedVersion rather than newer server_trip.version on replay ACK", async () => {
    const tripId = "66666666-6666-4666-8666-666666666666";
    await store.applyCommandAck({
      operationId: "seed-6",
      committedVersion: 1,
      serverTrip: makeTripDto({ id: tripId, title: "Original v1", version: 1 }),
    });

    await store.queueUpdateTrip({
      operationId: "op-lost-ack",
      tripId,
      patch: { title: "Device 1 Edit v2" },
      clientCreatedAtIso: "2026-12-04T12:00:00Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-dependent",
      tripId,
      patch: { notes: "Device 1 Dependent Edit" },
      clientCreatedAtIso: "2026-12-04T12:01:00Z",
    });

    // Backend replays op-lost-ack (committedVersion = 2) while server_trip is already v3 from Device 2!
    await store.applyCommandAck({
      operationId: "op-lost-ack",
      committedVersion: 2,
      serverTrip: makeTripDto({
        id: tripId,
        title: "Device 2 Intervening Edit v3",
        version: 3,
        updated_at: "2026-12-04T12:02:00Z",
      }),
    });

    // Latest server state (v3) is retained in server_trips, while dependent op rebases to v2 (NOT v3!)
    const rawTrips = await store.listRawServerTrips();
    expect(rawTrips.find((t) => t.id === tripId)).toMatchObject({
      title: "Device 2 Intervening Edit v3",
      version: 3,
    });
    const dependent = await store.getPendingOperation("op-dependent");
    expect(dependent?.baseVersion).toBe(2);
  });

  it("recovers real on-disk SQLite WAL cleanly after OS SIGKILL mid-transaction without losing prior pending ops", async () => {
    const dbPath = db.dbPath;
    const committedTripId = "88888888-8888-4888-8888-888888888888";
    await store.queueCreateTrip({
      operationId: "op-before-crash",
      tripId: committedTripId,
      title: "Committed Before Crash",
      destinationSummary: "Dalat",
      notes: "Safe in WAL",
      baseCurrency: "VND",
      expectedTravelers: 1,
      startTimezone: "Asia/Ho_Chi_Minh",
      endTimezone: "Asia/Ho_Chi_Minh",
      clientCreatedAtIso: "2026-12-07T03:00:00Z",
    });

    // Write an uncommitted pending op inside BEGIN IMMEDIATE and hard-kill the SQLite OS process.
    await db.simulateHardCrashMidTransaction(
      "INSERT INTO pending_operations " +
        "(operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
        "VALUES (?, ?, ?, 'trip.create', NULL, ?, ?, 'PENDING')",
      "op-uncommitted-crash",
      "99999999-9999-4999-8999-999999999999",
      "trip:99999999-9999-4999-8999-999999999999",
      JSON.stringify({ title: "Half Written", destination_summary: "Nowhere" }),
      "2026-12-07T03:01:00Z"
    );

    // Reopen the exact same on-disk .db file with a fresh SQLite process and verify WAL recovery.
    db = await RealSqliteBridgeAdapter.open(dbPath);
    expect(await db.integrityCheck()).toBe("ok");

    const recoveredStore = new SyncStore(db);
    const pending = await recoveredStore.listAllPendingOperations();
    expect(pending.map((op) => op.operationId)).toEqual(["op-before-crash"]);
    expect((await recoveredStore.listVisibleTrips()).map((t) => t.title)).toEqual([
      "Committed Before Crash",
    ]);
  });
});
