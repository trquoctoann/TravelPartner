import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { parseStrictUtcIsoTs } from "@/domain/time";

import type { SyncSnapshotResponseDto } from "@/platform/api/errors";
import {
  computeSnapshotChecksumV3,
  DEFAULT_TRIP_ALERT_SETTINGS,
  tripScopeId,
} from "@/platform/sync/cursor";
import { queueTripActivateOffline } from "@/platform/sync/offlineExecution";
import { SyncStore } from "@/platform/sync/syncStore";
import {
  createNativeRuntimeClockPort,
  type RuntimeClockPort,
  type RuntimeClockSample,
} from "@/platform/time/nativeClockBridge";
import {
  CLOCK_SKEW_WARNING_THRESHOLD_MS,
  TrustedClockService,
} from "@/platform/time/trustedClock";

import { RealSqliteBridgeAdapter } from "./helpers/realSqliteAdapter";

const ACCOUNT_ID = "11111111-1111-4111-8111-111111111111";
const TRIP_A_ID = "22222222-2222-4222-8222-222222222201";
const TRIP_B_ID = "22222222-2222-4222-8222-222222222202";
const PLAN_A_ID = "33333333-3333-4333-8333-333333333301";
const SCOPE_A = tripScopeId(TRIP_A_ID);
const SCOPE_B = tripScopeId(TRIP_B_ID);

class ControllableClockPort implements RuntimeClockPort {
  public sample: RuntimeClockSample;

  constructor(initial: RuntimeClockSample) {
    this.sample = initial;
  }

  async readSample(): Promise<RuntimeClockSample> {
    return { ...this.sample };
  }
}

function buildSnapshot(overrides?: {
  tripAOverrides?: Record<string, unknown>;
  tripBOverrides?: Record<string, unknown>;
}): SyncSnapshotResponseDto {
  const tripA = {
    id: TRIP_A_ID,
    scope_id: SCOPE_A,
    title: "Tokyo to Paris",
    destination_summary: "Tokyo & Paris",
    notes: "",
    base_currency: "JPY",
    currency_registry_version: "iso4217-v1",
    expected_travelers: 1,
    mode: "SOLO",
    status: "PLANNING",
    previous_status: null,
    start_at_utc: "2026-06-10T00:00:00Z",
    end_at_utc: "2026-06-15T00:00:00Z",
    start_timezone: "Asia/Tokyo",
    end_timezone: "Europe/Paris",
    alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
    version: 2,
    created_at: "2026-05-01T00:00:00Z",
    updated_at: "2026-06-01T00:00:00Z",
    deleted_at: null,
    ...(overrides?.tripAOverrides ?? {}),
  };
  const tripB = {
    id: TRIP_B_ID,
    scope_id: SCOPE_B,
    title: "Seoul Autumn",
    destination_summary: "Seoul",
    notes: "",
    base_currency: "KRW",
    currency_registry_version: "iso4217-v1",
    expected_travelers: 1,
    mode: "SOLO",
    status: "PLANNING",
    previous_status: null,
    start_at_utc: "2026-10-01T00:00:00Z",
    end_at_utc: "2026-10-05T00:00:00Z",
    start_timezone: "Asia/Seoul",
    end_timezone: "Asia/Seoul",
    alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
    version: 1,
    created_at: "2026-05-01T00:00:00Z",
    updated_at: "2026-06-01T00:00:00Z",
    deleted_at: null,
    ...(overrides?.tripBOverrides ?? {}),
  };

  const base = {
    protocol_version: 3 as const,
    snapshot_cursor: "v3:50:1",
    latest_control_cursor: "5:1",
    generated_at: "2026-06-09T12:00:00Z",
    authorized_scopes: [
      { scope_id: `account:${ACCOUNT_ID}`, key_epoch: 1, scope_version: 1 },
      { scope_id: SCOPE_A, key_epoch: 1, scope_version: 1 },
      { scope_id: SCOPE_B, key_epoch: 1, scope_version: 1 },
    ],
    items: [tripA, tripB],
    tombstones: [],
    candidate_routes: [],
    candidate_route_tombstones: [],
    trip_plans: [
      {
        id: PLAN_A_ID,
        trip_id: TRIP_A_ID,
        scope_id: SCOPE_A,
        source_candidate_route_id: null,
        active_route_label: "Main",
        plan_revision: 1,
        total_days: 6,
        legs: [
          {
            id: "00000000-0000-4000-8000-000000000301",
            leg_key: "leg-tyo",
            sort_order: 0,
            city_code: "tokyo",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 1,
            end_day: 3,
            nights: 2,
          },
          {
            id: "00000000-0000-4000-8000-000000000302",
            leg_key: "leg-par",
            sort_order: 1,
            city_code: "paris",
            country_code: "FR",
            timezone: "Europe/Paris",
            start_day: 4,
            end_day: 6,
            nights: 2,
          },
        ],
        inter_leg_transits: [],
        boundary_transits: [],
        day_trips: [],
        materialized_events: [],
        needs_review: [],
        created_at: "2026-05-01T00:00:00Z",
        updated_at: "2026-06-01T00:00:00Z",
        deleted_at: null,
      },
    ],
    trip_budgets: [],
    places: [],
    wishlist_items: [],
    wishlist_item_tombstones: [],
    bookings: [],
    booking_tombstones: [],
    schedule_items: [
      {
        id: "77777777-7777-4777-8777-777777777702",
        plan_id: PLAN_A_ID,
        trip_id: TRIP_A_ID,
        scope_id: SCOPE_A,
        item_key: "item-paris-evening",
        sort_order: 1,
        title: "Seine Dinner",
        kind: "SINGLE_PLACE",
        fixity: "FLEXIBLE",
        execution_status: "PLANNED",
        plan_status: "SCHEDULED",
        leg_key: "leg-par",
        day_index: 4,
        time_basis: "FIXED_INSTANT",
        start_utc: "2026-06-13T17:00:00Z",
        end_utc: "2026-06-13T18:30:00Z",
        local_date: "2026-06-13",
        local_time: "19:00:00",
        iana_timezone: "Europe/Paris",
        duration_minutes: 90,
        version: 1,
        deleted_at: null,
      },
      {
        id: "77777777-7777-4777-8777-777777777701",
        plan_id: PLAN_A_ID,
        trip_id: TRIP_A_ID,
        scope_id: SCOPE_A,
        item_key: "item-tokyo-morning",
        sort_order: 0,
        title: "Tsukiji Breakfast",
        kind: "SINGLE_PLACE",
        fixity: "FLEXIBLE",
        execution_status: "PLANNED",
        plan_status: "SCHEDULED",
        leg_key: "leg-tyo",
        day_index: 1,
        time_basis: "FIXED_INSTANT",
        start_utc: "2026-06-10T00:30:00Z",
        end_utc: "2026-06-10T01:30:00Z",
        local_date: "2026-06-10",
        local_time: "09:30:00",
        iana_timezone: "Asia/Tokyo",
        duration_minutes: 60,
        version: 1,
        deleted_at: null,
      },
    ],
    schedule_item_tombstones: [],
    trip_lodgings: [],
    trip_lodging_tombstones: [],
    checklist_items: [],
    checklist_item_tombstones: [],
  };
  const checksum_sha256 = computeSnapshotChecksumV3(
    base as unknown as Omit<SyncSnapshotResponseDto, "checksum_sha256">
  );
  return {
    ...(base as unknown as Omit<SyncSnapshotResponseDto, "checksum_sha256">),
    checksum_sha256,
  };
}

describe("R1.2-B4 Stage E — Trusted Clock Anchor, Skew, Boot-Epoch & Offline Effective State", () => {
  const tempDirs: string[] = [];

  async function createFixture(initialSample: RuntimeClockSample) {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-stage-e-"));
    tempDirs.push(dir);
    const dbPath = path.join(dir, "account.db");
    const db = await RealSqliteBridgeAdapter.open(dbPath);
    const store = new SyncStore(db);
    await store.initialize();
    await store.applySnapshotResync(buildSnapshot());
    const clockPort = new ControllableClockPort(initialSample);
    const clock = new TrustedClockService({ store, clockPort, accountId: ACCOUNT_ID });
    return { dir, dbPath, db, store, clockPort, clock };
  }

  afterEach(() => {
    for (const dir of tempDirs.splice(0, tempDirs.length)) {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("B6-F1: anchors real fractional server time durably without losing skew precision or exact source ordering", async () => {
    const baseMs = Date.parse("2026-12-17T01:42:11.824Z");
    const { db, dbPath, store, clockPort, clock } = await createFixture({
      wallClockMs: baseMs, monotonicMs: 100_000, clockEpochId: "android-boot:99",
      source: "ANDROID_BOOT_ELAPSED_REALTIME", bootCount: 99, hasNativeBootEpoch: true,
    });
    try {
      expect(await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-12-17T01:42:11.824752Z", source: "SYNC_CHANGES",
      })).toEqual({ updated: true });
      expect(await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-12-17T01:42:11.824751Z", source: "SYNC_SNAPSHOT",
      })).toEqual({ updated: false, reason: "OUT_OF_ORDER_OLDER_SERVER_TIME" });
      expect(await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-12-17T01:42:11.824753Z", source: "SYNC_SNAPSHOT",
      })).toEqual({ updated: true });
      expect((await store.getTrustedClockAnchor())?.serverTimeUtc).toBe("2026-12-17T01:42:11.824753Z");
      clockPort.sample = { ...clockPort.sample, monotonicMs: 101_250,
        wallClockMs: baseMs + 1_250 + CLOCK_SKEW_WARNING_THRESHOLD_MS };
      const atThreshold = await clock.evaluateClockNow();
      expect(atThreshold.effectiveNowMs).toBe(baseMs + 1_250);
      expect(atThreshold.deviceClockSkewWarning).toBe(false);
      clockPort.sample = { ...clockPort.sample, wallClockMs: clockPort.sample.wallClockMs + 1 };
      expect((await clock.evaluateClockNow()).deviceClockSkewWarning).toBe(true);
      await db.closeAsync();
      const reopened = await RealSqliteBridgeAdapter.open(dbPath);
      try {
        const reopenedStore = new SyncStore(reopened);
        await reopenedStore.initialize();
        const resumed = new TrustedClockService({ store: reopenedStore, clockPort, accountId: ACCOUNT_ID });
        expect((await resumed.evaluateClockNow()).effectiveNowMs).toBe(baseMs + 1_250);
        expect((await reopenedStore.getTrustedClockAnchor())?.serverTimeUtc).toBe("2026-12-17T01:42:11.824753Z");
      } finally { await reopened.closeAsync(); }
    } finally { await db.closeAsync(); }
  });

  it("B6-F1: validates fractional clock wire values without relaxing itinerary UTC or trusted-source guards", async () => {
    const { db, store, clock } = await createFixture({
      wallClockMs: Date.parse("2026-12-17T01:42:11Z"), monotonicMs: 100_000,
      clockEpochId: "android-boot:99", source: "ANDROID_BOOT_ELAPSED_REALTIME",
      bootCount: 99, hasNativeBootEpoch: true,
    });
    try {
      for (const timestamp of ["2026-12-17T01:42:11.1Z", "2026-12-17T01:42:12.125+00:00", "2026-12-17T01:42:13.999999Z"]) {
        expect((await clock.recordAuthoritativeServerTime({ serverTimeUtc: timestamp, source: "SYNC_CHANGES" })).updated).toBe(true);
      }
      const before = await store.getTrustedClockAnchor();
      for (const timestamp of ["2026-12-17T01:42:14.1234567Z", "2026-12-17T01:42:14.Z", "2026-12-17T01:42:14.1+07:00", "2026-02-30T01:42:14.1Z", "2026-12-17T01:42:60.1Z", "2026-12-17T01:42:14.1Z\n"]) {
        await expect(clock.recordAuthoritativeServerTime({ serverTimeUtc: timestamp, source: "SYNC_CHANGES" })).rejects.toThrow();
        expect(await store.getTrustedClockAnchor()).toEqual(before);
      }
      await expect(clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-12-17T01:42:15.123456Z", source: "APPLIED_AT" as "SYNC_CHANGES",
      })).rejects.toThrow("Untrusted clock anchor source");
      expect(await store.getTrustedClockAnchor()).toEqual(before);
      expect(() => parseStrictUtcIsoTs("2026-12-17T01:42:11.824752Z")).toThrow();
    } finally { await db.closeAsync(); }
  });

  it("enforces strict authoritative source policy, monotonic server-time guard, and exact >15m skew threshold", async () => {
    const baseWall = Date.parse("2026-06-09T12:00:00Z");
    const { db, clockPort, clock } = await createFixture({
      wallClockMs: baseWall,
      monotonicMs: 100_000,
      clockEpochId: "android-boot:12",
      source: "ANDROID_BOOT_ELAPSED_REALTIME",
      bootCount: 12,
      hasNativeBootEpoch: true,
    });

    try {
      // 1. Before any authenticated sync anchor -> UNANCHORED_OFFLINE
      const before = await clock.evaluateClockNow();
      expect(before.anchorState).toBe("UNANCHORED_OFFLINE");
      expect(before.isTrustedNow).toBe(false);
      expect(before.trustedNowUtcIso).toBeNull();
      expect(before.unverifiedClockReason).toBe("UNVERIFIED_OFFLINE_CLOCK");

      // 2. Reject untrusted source (e.g. replayed applied_at or bootstrap)
      await expect(
        clock.recordAuthoritativeServerTime({
          serverTimeUtc: "2026-06-09T12:00:00Z",
          source: "APPLIED_AT" as unknown as "SYNC_CHANGES",
        })
      ).rejects.toThrow("Untrusted clock anchor source");

      // 3. Anchor via authenticated SYNC_CHANGES
      const anchored = await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-09T12:00:00Z",
        source: "SYNC_CHANGES",
      });
      expect(anchored.updated).toBe(true);

      // 4. Out-of-order delayed older server timestamp is ignored (never regresses anchor!)
      const staleRes = await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-09T11:55:00Z",
        source: "SYNC_SNAPSHOT",
      });
      expect(staleRes.updated).toBe(false);
      expect(staleRes.reason).toBe("OUT_OF_ORDER_OLDER_SERVER_TIME");

      // 5. Exact 15m (900_000 ms) skew ahead AND behind -> NO warning!
      clockPort.sample = {
        ...clockPort.sample,
        monotonicMs: 160_000, // +60s elapsed -> trustedNow = 12:01:00Z
        wallClockMs: Date.parse("2026-06-09T12:01:00Z") + CLOCK_SKEW_WARNING_THRESHOLD_MS,
      };
      const eqAhead = await clock.evaluateClockNow();
      expect(eqAhead.anchorState).toBe("ANCHORED");
      expect(eqAhead.trustedNowUtcIso).toBe("2026-06-09T12:01:00Z");
      expect(eqAhead.deviceClockSkewWarning).toBe(false);
      expect(eqAhead.skewDirection).toBe("IN_SYNC");

      clockPort.sample = {
        ...clockPort.sample,
        wallClockMs: Date.parse("2026-06-09T12:01:00Z") - CLOCK_SKEW_WARNING_THRESHOLD_MS,
      };
      const eqBehind = await clock.evaluateClockNow();
      expect(eqBehind.deviceClockSkewWarning).toBe(false);
      expect(eqBehind.backwardSkewWarning).toBe(false);

      // 6. 15m + 1ms (900_001 ms) skew ahead AND behind -> WARNS while trustedNow stays immune!
      clockPort.sample = {
        ...clockPort.sample,
        wallClockMs: Date.parse("2026-06-09T12:01:00Z") + CLOCK_SKEW_WARNING_THRESHOLD_MS + 1,
      };
      const overAhead = await clock.evaluateClockNow();
      expect(overAhead.deviceClockSkewWarning).toBe(true);
      expect(overAhead.skewDirection).toBe("AHEAD");
      expect(overAhead.trustedNowUtcIso).toBe("2026-06-09T12:01:00Z");

      clockPort.sample = {
        ...clockPort.sample,
        wallClockMs: Date.parse("2026-06-09T12:01:00Z") - CLOCK_SKEW_WARNING_THRESHOLD_MS - 1,
      };
      const overBehind = await clock.evaluateClockNow();
      expect(overBehind.deviceClockSkewWarning).toBe(true);
      expect(overBehind.backwardSkewWarning).toBe(true);
      expect(overBehind.skewDirection).toBe("BEHIND");
      expect(overBehind.trustedNowUtcIso).toBe("2026-06-09T12:01:00Z");
    } finally {
      await db.closeAsync();
    }
  });

  it("advances accurately across deep sleep & same-boot restart, then fails closed with zero cross-epoch subtraction on reboot or monotonic regression", async () => {
    const { dbPath, db, store, clockPort, clock } = await createFixture({
      wallClockMs: Date.parse("2026-06-09T20:00:00Z"),
      monotonicMs: 500_000,
      clockEpochId: "android-boot:42",
      source: "ANDROID_BOOT_ELAPSED_REALTIME",
      bootCount: 42,
      hasNativeBootEpoch: true,
    });

    await clock.recordAuthoritativeServerTime({
      serverTimeUtc: "2026-06-09T20:00:00Z",
      source: "SYNC_SNAPSHOT",
    });
    // Close DB and reopen in same boot after 4h deep sleep (elapsedRealtime += 4h, wall tampered -6h)
    await db.closeAsync();

    const db2 = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const store2 = new SyncStore(db2);
      await store2.initialize();
      const clockPort2 = new ControllableClockPort({
        wallClockMs: Date.parse("2026-06-09T18:00:00Z"), // tampered -6h behind real 00:00Z
        monotonicMs: 500_000 + 4 * 3_600_000, // deep sleep 4h in same boot 42
        clockEpochId: "android-boot:42",
        source: "ANDROID_BOOT_ELAPSED_REALTIME",
        bootCount: 42,
        hasNativeBootEpoch: true,
      });
      const clock2 = new TrustedClockService({ store: store2, clockPort: clockPort2, accountId: ACCOUNT_ID });

      const afterSleep = await clock2.evaluateClockNow();
      expect(afterSleep.anchorState).toBe("ANCHORED");
      expect(afterSleep.trustedNowUtcIso).toBe("2026-06-10T00:00:00Z");
      expect(afterSleep.deviceClockSkewWarning).toBe(true);
      expect(afterSleep.skewDirection).toBe("BEHIND");

      // Exact boundary equality: 2026-06-10T00:00:00Z >= start_at_utc -> effective state ACTIVE!
      // Verify read-only: stored Trip.status stays PLANNING and pending_operations stays 0!
      const tripA = (await store2.listVisibleTrips()).find((t) => t.id === TRIP_A_ID)!;
      const effAtStart = await clock2.evaluateTripEffectiveState(tripA, {
        deviceTimezone: "America/Los_Angeles", // device timezone change must NOT alter UTC state!
      });
      expect(effAtStart.storedTripState).toBe("PLANNING");
      expect(effAtStart.effectiveTripState).toBe("ACTIVE");
      expect(await store2.listTripPendingChanges(TRIP_A_ID)).toHaveLength(0);

      // Now simulate Android REBOOT: BOOT_COUNT 42 -> 43, elapsedRealtime resets to 12_000 (< 500_000),
      // and user sets device wall clock backward to 2026-06-08T00:00:00Z!
      clockPort2.sample = {
        wallClockMs: Date.parse("2026-06-08T00:00:00Z"),
        monotonicMs: 12_000,
        clockEpochId: "android-boot:43",
        source: "ANDROID_BOOT_ELAPSED_REALTIME",
        bootCount: 43,
        hasNativeBootEpoch: true,
      };
      const afterReboot = await clock2.evaluateClockNow();
      expect(afterReboot.anchorState).toBe("UNANCHORED_OFFLINE");
      expect(afterReboot.isTrustedNow).toBe(false);
      expect(afterReboot.trustedNowUtcIso).toBeNull();
      expect(afterReboot.unverifiedClockReason).toBe("UNVERIFIED_OFFLINE_CLOCK");
      // ZERO cross-epoch subtraction: floor clamped to last_server_time_utc (2026-06-09T20:00:00Z)!
      expect(afterReboot.effectiveNowUtcIso).toBe("2026-06-09T20:00:00Z");
      expect(afterReboot.backwardSkewWarning).toBe(true);
      expect(afterReboot.deviceClockSkewWarning).toBe(true);

      // Persisted anchor must now be UNANCHORED_OFFLINE in SQLite!
      const persisted = await store2.getTrustedClockAnchor();
      expect(persisted?.anchorState).toBe("UNANCHORED_OFFLINE");

      // Effective trip state must NOT regress backward from ACTIVE to PLANNING offline!
      const effAfterReboot = await clock2.evaluateTripEffectiveState(tripA);
      expect(effAfterReboot.effectiveTripState).toBe("ACTIVE");
      expect(effAfterReboot.progressionHeldOffline).toBe(true);
      expect(effAfterReboot.canManualActivateOffline).toBe(false);
      expect(effAfterReboot.manualActivateBlockedReason).toBe("UNVERIFIED_OFFLINE_CLOCK");

      // Unrelated Trip B remains strictly PLANNING (no cross-trip leakage!)
      const tripB = (await store2.listVisibleTrips()).find((t) => t.id === TRIP_B_ID)!;
      const effTripB = await clock2.evaluateTripEffectiveState(tripB);
      expect(effTripB.effectiveTripState).toBe("PLANNING");

      // Offline manual Start fails closed with UNVERIFIED_OFFLINE_CLOCK via live trust snapshot!
      await expect(
        queueTripActivateOffline({
          store: store2,
          operationId: "op-act-reboot-blocked",
          tripId: TRIP_A_ID,
          clock: await clock2.getClockTrustSnapshot(),
          clientCreatedAtIso: "2026-06-09T20:00:00Z",
        })
      ).rejects.toMatchObject({ code: "UNVERIFIED_OFFLINE_CLOCK" });
    } finally {
      await db2.closeAsync();
    }
  });

  it("corrects provisional unanchored offline state upon reconnect, invalidates progression on basis change, and builds read-only Today projection", async () => {
    const { db, store, clockPort, clock } = await createFixture({
      wallClockMs: Date.parse("2026-06-09T12:00:00Z"),
      monotonicMs: 200_000,
      clockEpochId: "android-boot:1",
      source: "ANDROID_BOOT_ELAPSED_REALTIME",
      bootCount: 1,
      hasNativeBootEpoch: true,
    });

    try {
      await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-09T12:00:00Z",
        source: "SYNC_CHANGES",
      });

      // Reboot + user sets device wall clock +10 days ahead (2026-06-19) while offline!
      clockPort.sample = {
        wallClockMs: Date.parse("2026-06-19T12:00:00Z"),
        monotonicMs: 10_000,
        clockEpochId: "android-boot:2",
        source: "ANDROID_BOOT_ELAPSED_REALTIME",
        bootCount: 2,
        hasNativeBootEpoch: true,
      };
      const tripA = (await store.listVisibleTrips()).find((t) => t.id === TRIP_A_ID)!;
      const tamperedOffline = await clock.evaluateTripEffectiveState(tripA);
      expect(tamperedOffline.clock.anchorState).toBe("UNANCHORED_OFFLINE");
      expect(tamperedOffline.effectiveTripState).toBe("COMPLETED");

      // Reconnect: authenticated SYNC_CHANGES delivers real server_time (still 2026-06-09T14:00:00Z!)
      // Re-anchoring clears stale unverified progressions -> authoritative server truth wins!
      await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-09T14:00:00Z",
        source: "SYNC_CHANGES",
      });
      const corrected = await clock.evaluateTripEffectiveState(tripA);
      expect(corrected.clock.anchorState).toBe("ANCHORED");
      expect(corrected.effectiveTripState).toBe("PLANNING");
      expect(corrected.progressionHeldOffline).toBe(false);
      // Within 24h of start_at_utc (2026-06-10T00:00:00Z) with ANCHORED clock -> manual Start allowed!
      expect(corrected.canManualActivateOffline).toBe(true);
      expect(corrected.manualActivateBlockedReason).toBeNull();

      // Monotonic regression within SAME epoch also transitions fail-closed to UNANCHORED_OFFLINE
      clockPort.sample = {
        ...clockPort.sample,
        monotonicMs: 5_000, // decreased from 10_000!
      };
      const regressed = await clock.evaluateClockNow();
      expect(regressed.anchorState).toBe("UNANCHORED_OFFLINE");
      expect(regressed.isTrustedNow).toBe(false);

      // Re-anchor and test read-only LocalTodayProjection (UTC ordering + timezone divider + activeLegKey)
      clockPort.sample = {
        wallClockMs: Date.parse("2026-06-13T10:00:00Z"),
        monotonicMs: 50_000,
        clockEpochId: "android-boot:2",
        source: "ANDROID_BOOT_ELAPSED_REALTIME",
        bootCount: 2,
        hasNativeBootEpoch: true,
      };
      await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-13T10:00:00Z",
        source: "SYNC_CHANGES",
      });
      const plan = await store.getTripPlanForTrip(TRIP_A_ID);
      const schedRes = await store.listScheduleItemsForTrip(TRIP_A_ID);
      expect(schedRes.availability).toBe("READY");
      const today = await clock.buildLocalTodayProjection({
        trip: tripA,
        plan,
        scheduleItems: schedRes.data!,
        deviceTimezone: "Asia/Ho_Chi_Minh",
      });
      expect(today.storedTripState).toBe("PLANNING");
      expect(today.effectiveTripState).toBe("ACTIVE");
      expect(today.activeLegKey).toBe("leg-par"); // Day 4 of trip (June 10 -> June 13)
      // Ordered strictly by UTC instant: Tokyo (June 10) before Paris (June 13), despite reverse snapshot order!
      expect(today.orderedItems.map((i) => i.itemKey)).toEqual([
        "item-tokyo-morning",
        "item-paris-evening",
      ]);
      expect(today.timezoneDividers).toEqual([
        {
          beforeItemId: "77777777-7777-4777-8777-777777777702",
          fromTimezone: "Asia/Tokyo",
          toTimezone: "Europe/Paris",
        },
      ]);
      // Zero sync writes or trip mutations performed by Today projection!
      expect(await store.listTripPendingChanges(TRIP_A_ID)).toHaveLength(0);

      // Dispose clock service (lock/logout/account switch): late async server-time callback cannot write!
      clock.dispose();
      const lateWrite = await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-14T00:00:00Z",
        source: "SYNC_CHANGES",
      });
      expect(lateWrite).toEqual({ updated: false, reason: "CLOCK_SERVICE_DISPOSED" });
      const anchorAfterDispose = await store.getTrustedClockAnchor();
      expect(anchorAfterDispose?.serverTimeUtc).toBe("2026-06-13T10:00:00Z");
    } finally {
      await db.closeAsync();
    }
  });

  it("uses native Android TravelPartnerClock when available and falls back honestly to per-process UUID when unavailable", async () => {
    // 1. Native Android module returning valid BOOT_COUNT + elapsedRealtime
    const androidPort = createNativeRuntimeClockPort({
      platformOsOverride: "android",
      nativeModuleOverride: {
        async readBootClockSample() {
          return {
            bootCount: 7,
            clockEpochId: "android-boot:7",
            monotonicMs: 987_654,
            wallClockMs: Date.parse("2026-06-10T01:02:03Z"),
            source: "ANDROID_BOOT_ELAPSED_REALTIME",
          };
        },
      },
    });
    const androidSample = await androidPort.readSample();
    expect(androidSample.source).toBe("ANDROID_BOOT_ELAPSED_REALTIME");
    expect(androidSample.hasNativeBootEpoch).toBe(true);
    expect(androidSample.bootCount).toBe(7);
    expect(androidSample.clockEpochId).toBe("android-boot:7");
    expect(androidSample.monotonicMs).toBe(987_654);

    // 2. Restricted Android ROM returning bootCount = null -> honest PROCESS_FALLBACK!
    const restrictedPort = createNativeRuntimeClockPort({
      platformOsOverride: "android",
      nativeModuleOverride: {
        async readBootClockSample() {
          return {
            bootCount: null,
            clockEpochId: null,
            monotonicMs: 500_000,
            wallClockMs: Date.now(),
            source: "ANDROID_ELAPSED_REALTIME_NO_BOOT_COUNT",
          };
        },
      },
    });
    const restrictedSample = await restrictedPort.readSample();
    expect(restrictedSample.source).toBe("PROCESS_FALLBACK");
    expect(restrictedSample.hasNativeBootEpoch).toBe(false);
    expect(restrictedSample.bootCount).toBeNull();
    expect(restrictedSample.clockEpochId).toMatch(/^process:/);

    // 3. Separate process instance mints a distinct process epoch UUID (so host restart detects epoch change!)
    const restartedProcessPort = createNativeRuntimeClockPort({
      platformOsOverride: "android",
      nativeModuleOverride: null,
    });
    const restartedSample = await restartedProcessPort.readSample();
    expect(restartedSample.source).toBe("PROCESS_FALLBACK");
    expect(restartedSample.clockEpochId).toMatch(/^process:/);
    expect(restartedSample.clockEpochId).not.toBe(restrictedSample.clockEpochId);
  });

  it("invalidates stale trip progression on basis change, detects host restart under PROCESS_FALLBACK, and purges revoked scope progressions", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-stage-e-basis-"));
    tempDirs.push(dir);
    const dbPath = path.join(dir, "account.db");

    // Process 1: PROCESS_FALLBACK anchors cleanly and advances Trip A to ACTIVE at version 2
    const db1 = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const store1 = new SyncStore(db1);
      await store1.initialize();
      await store1.applySnapshotResync(buildSnapshot());
      const port1 = createNativeRuntimeClockPort({
        platformOsOverride: "ios",
        nativeModuleOverride: null,
        processEpochId: "process:proc-launch-1",
      });
      const clock1 = new TrustedClockService({ store: store1, clockPort: port1, accountId: ACCOUNT_ID });
      await clock1.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-11T00:00:00Z",
        source: "SYNC_CHANGES",
      });
      const tripA = (await store1.listVisibleTrips()).find((t) => t.id === TRIP_A_ID)!;
      const eff1 = await clock1.evaluateTripEffectiveState(tripA);
      expect(eff1.clock.anchorState).toBe("ANCHORED");
      expect(eff1.effectiveTripState).toBe("ACTIVE");

      // Basis change (e.g. server postponed Trip A start_at_utc to 2026-06-20 at version 3)
      // persisted via Sync pull MUST immediately invalidate the stale ACTIVE latch without cross-basis leakage!
      const baseTripADto = buildSnapshot().items[0]!;
      await store1.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: "10:1",
        changes: [
          {
            change_seq: 51,
            cursor: "v3:51:51",
            scope_id: SCOPE_A,
            entity_type: "trip",
            entity_id: TRIP_A_ID,
            change_type: "UPSERT",
            entity_version: 3,
            origin_operation_id: "op-server-postpone-v3",
            occurred_at: "2026-06-11T00:05:00Z",
            payload: {
              ...baseTripADto,
              version: 3,
              start_at_utc: "2026-06-20T00:00:00Z",
              end_at_utc: "2026-06-25T00:00:00Z",
            },
          },
        ],
        nextCursor: "v3:51:51",
      });
      const postponedTripA = (await store1.getVisibleTrip(TRIP_A_ID))!;
      expect(postponedTripA.version).toBe(3);
      const effAfterBasisChange = await clock1.evaluateTripEffectiveState(postponedTripA);
      expect(effAfterBasisChange.effectiveTripState).toBe("PLANNING");
      expect(effAfterBasisChange.progressionHeldOffline).toBe(false);
      expect((await store1.getTripClockProgression(TRIP_A_ID))?.basisTripVersion).toBe(3);

      // Seed Trip B progression too, then revoke Trip A's scope via snapshot and verify Trip A's
      // progression row is purged while Trip B's remains intact!
      const tripB = (await store1.listVisibleTrips()).find((t) => t.id === TRIP_B_ID)!;
      await clock1.evaluateTripEffectiveState(tripB);
      expect(await store1.getTripClockProgression(TRIP_A_ID)).not.toBeNull();
      expect(await store1.getTripClockProgression(TRIP_B_ID)).not.toBeNull();

      // Revoke SCOPE_A via authoritative snapshot omitting SCOPE_A
      const revokedBase = {
        ...buildSnapshot(),
        snapshot_cursor: "v3:60:1",
        authorized_scopes: [
          { scope_id: `account:${ACCOUNT_ID}`, key_epoch: 1, scope_version: 1 },
          { scope_id: SCOPE_B, key_epoch: 1, scope_version: 1 },
        ],
        items: [buildSnapshot().items[1]!],
        trip_plans: [],
        schedule_items: [],
      };
      const { checksum_sha256: _ignored, ...revokedPayload } = revokedBase;
      await store1.applySnapshotResync({
        ...revokedPayload,
        checksum_sha256: computeSnapshotChecksumV3(revokedPayload),
      });
      expect(await store1.getTripClockProgression(TRIP_A_ID)).toBeNull();
      expect(await store1.getTripClockProgression(TRIP_B_ID)).not.toBeNull();
    } finally {
      await db1.closeAsync();
    }

    // Process 2 (reopened on disk with new processEpochId): detects PROCESS_FALLBACK restart -> UNANCHORED_OFFLINE!
    const db2 = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const store2 = new SyncStore(db2);
      await store2.initialize();
      const port2 = createNativeRuntimeClockPort({
        platformOsOverride: "ios",
        nativeModuleOverride: null,
        processEpochId: "process:proc-launch-2",
      });
      const clock2 = new TrustedClockService({ store: store2, clockPort: port2, accountId: ACCOUNT_ID });
      const eval2 = await clock2.evaluateClockNow();
      expect(eval2.anchorState).toBe("UNANCHORED_OFFLINE");
      expect(eval2.clockSource).toBe("PROCESS_FALLBACK");
      expect(eval2.hasNativeBootEpoch).toBe(false);
      expect(eval2.isTrustedNow).toBe(false);
      expect(eval2.unverifiedClockReason).toBe("UNVERIFIED_OFFLINE_CLOCK");
    } finally {
      await db2.closeAsync();
    }
  });
});
