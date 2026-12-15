import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  computeSnapshotChecksumV3,
  tripScopeId,
} from "@/platform/sync/cursor";
import {
  serializeContextCanonicalTs,
  validateExecutionContextTs,
} from "@/domain/schedule";
import {
  buildLocalExecutionContext,
  deterministicScheduleItemUuid,
  evaluateTripConflictsLocal,
  ExecutionAdapterError,
  previewDisruptionRecoveryLocal,
  previewRippleShiftLocal,
  previewTransportSwitchLocal,
  queueBookingCancelOffline,
  queueBookingUpsertOffline,
  queueDisruptionApplyOffline,
  queueLodgingUpsertOffline,
  queueNeedsReviewResolveOffline,
  queueRippleShiftApplyOffline,
  queueScheduleItemCreateOffline,
  queueScheduleItemSetStatusOffline,
  queueScheduleItemUpdateOffline,
  queueTransportSwitchOffline,
  queueTripRestoreOffline,
  queueTripSettingsUpdateOffline,
} from "@/platform/sync/offlineExecution";
import { SyncStore } from "@/platform/sync/syncStore";
import type { SyncSnapshotResponseDto } from "@/platform/api/errors";
import type { RuntimeClockPort } from "@/platform/time/nativeClockBridge";
import {
  loadConsistentTripEffectiveState,
  loadConsistentTripTodayProjection,
  ScopeAccessRevokedError,
  StaleTripBasisError,
  TrustedClockService,
} from "@/platform/time/trustedClock";

import {
  pendingOpToRealBackendStep,
  runRealBackendScenario,
  type RealBackendCommandStepResult,
  type RealBackendDebugContextStepResult,
  type RealBackendPreviewStepResult,
} from "./helpers/realBackendRoundTrip";
import { RealSqliteBridgeAdapter } from "./helpers/realSqliteAdapter";

const NOW_ISO = "2026-06-01T00:00:00Z";

// Multi-process real SQLite + real Python backend round trips can exceed Jest's 5s default under
// parallel CI worker contention (`pnpm test`).
jest.setTimeout(30_000);

function makeSimulatedClockPort(params: {
  readonly initialWallClockMs: number;
  readonly initialMonotonicMs: number;
  readonly initialEpochId: string;
}): RuntimeClockPort {
  return {
    async readSample() {
      return {
        wallClockMs: params.initialWallClockMs,
        monotonicMs: params.initialMonotonicMs,
        clockEpochId: params.initialEpochId,
        source: "ANDROID_BOOT_ELAPSED_REALTIME" as const,
        bootCount: 1,
        hasNativeBootEpoch: true,
      };
    },
  };
}

async function openFreshStoreFromSnapshot(
  snapshot: SyncSnapshotResponseDto,
  options?: { readonly preparedServerTzdbVersion?: string }
): Promise<{
  readonly dir: string;
  readonly db: RealSqliteBridgeAdapter;
  readonly store: SyncStore;
}> {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-reg-"));
  const db = await RealSqliteBridgeAdapter.open(path.join(dir, "account.db"));
  const store = new SyncStore(db);
  await store.initialize();
  await store.applySnapshotResync(snapshot);
  if (options?.preparedServerTzdbVersion) {
    await store.setServerTzdbVersion(options.preparedServerTzdbVersion);
  }
  return { dir, db, store };
}

function cleanupTempDir(dir: string): void {
  try {
    fs.rmSync(dir, { recursive: true, force: true });
  } catch {
    // Best-effort temp cleanup
  }
}

describe("R1.2-B4 Independent Review Regressions (B4-F1..B4-F8)", () => {
  // -------------------------------------------------------------------------
  // B4-F1: Context, TZDB & Preview-Hash Parity vs Real Backend (200 Apply, No 409)
  // -------------------------------------------------------------------------
  it("B4-F1: local Ripple, Disruption, and Transport previews match real backend preview_input_hash across non-default tzdb_versions and Apply returns 200 (never 409)", async () => {
    for (const serverTzdb of ["iana-2026f", "iana-2099z"]) {
      const seed = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: serverTzdb,
        nowUtc: NOW_ISO,
      });
      const { dir, db, store } = await openFreshStoreFromSnapshot(seed.initial_snapshot);
      try {
        // Snapshot ingestion MUST NOT infer current engine basis from historical per-record tags!
        expect(await store.getServerTzdbVersion()).toBeNull();

        const rippleReq = {
          scope_leg_id: "leg-tokyo",
          scope_day_index: 2,
          anchor_item_id: "item-morning",
          delta_minutes: 15,
        };
        await expect(
          previewRippleShiftLocal({ store, tripId: seed.ids.trip_id, request: rippleReq })
        ).rejects.toMatchObject({ code: "SERVER_TZDB_BASIS_UNAVAILABLE" });

        // Once current validated server engine tzdb_version is persisted, full parity holds!
        await store.setServerTzdbVersion(serverTzdb);
        expect(await store.getServerTzdbVersion()).toBe(serverTzdb);
        const disruptionReq = {
          trigger: "PLACE_CLOSED" as const,
          scope_leg_id: "leg-tokyo",
          scope_day_index: 2,
          resume_after_utc: "2026-06-02T01:00:00Z",
          disrupted_item_id: "item-morning",
          decisions: {
            item_actions: {
              "item-morning": {
                action: "SWAP_WITH_BACKUP" as const,
                backup_place_id: seed.ids.place_backup_id,
              },
            },
          },
        };
        const transportReq = {
          from_item_id: "item-morning",
          to_item_id: "item-midday",
          planned_mode: "PUBLIC_TRANSIT" as const,
          new_mode: "TAXI" as const,
          new_duration_minutes: 10,
          new_cost_minor: "2500",
          new_cost_currency: "JPY",
        };

        // 1. Mobile local previews from real synced SQLite state
        const [localRipple, localDisruption, localTransport] = await Promise.all([
          previewRippleShiftLocal({ store, tripId: seed.ids.trip_id, request: rippleReq }),
          previewDisruptionRecoveryLocal({
            store,
            tripId: seed.ids.trip_id,
            request: disruptionReq,
          }),
          previewTransportSwitchLocal({ store, tripId: seed.ids.trip_id, request: transportReq }),
        ]);

        // 2. Real backend previews on the exact same server snapshot
        const serverPreviews = runRealBackendScenario({
          scenario: "tokyo_rich_execution",
          tzdbVersion: serverTzdb,
          nowUtc: NOW_ISO,
          steps: [
            { kind: "preview_ripple", trip_id: seed.ids.trip_id, request: rippleReq },
            { kind: "preview_disruption", trip_id: seed.ids.trip_id, request: disruptionReq },
            { kind: "preview_transport", trip_id: seed.ids.trip_id, request: transportReq },
            { kind: "debug_context", trip_id: seed.ids.trip_id },
          ],
        });
        const srvRipple = serverPreviews.step_results[0] as RealBackendPreviewStepResult;
        const srvDisruption = serverPreviews.step_results[1] as RealBackendPreviewStepResult;
        const srvTransport = serverPreviews.step_results[2] as RealBackendPreviewStepResult;
        const srvDebugCtx = serverPreviews.step_results[3] as RealBackendDebugContextStepResult;

        expect(srvRipple.ok).toBe(true);
        expect(srvDisruption.ok).toBe(true);
        expect(srvTransport.ok).toBe(true);

        const localTrip = (await store.getVisibleTrip(seed.ids.trip_id))!;
        const localPlan = (await store.getTripPlanForTrip(seed.ids.trip_id))!;
        const localCtx = buildLocalExecutionContext({
          trip: localTrip,
          plan: localPlan,
          scheduleItems: (await store.listScheduleItemsForTrip(seed.ids.trip_id)).data!,
          bookings: (await store.listBookingsForTrip(seed.ids.trip_id)).data!,
          places: await store.listPlaces(),
          wishlistItems: await store.listWishlistItemsForTrip(seed.ids.trip_id),
          persistedServerTzdbVersion: await store.getServerTzdbVersion(),
        });
        const validatedLocal = validateExecutionContextTs(localCtx);
        expect(
          serializeContextCanonicalTs(
            localCtx,
            validatedLocal.warning_settings,
            validatedLocal.tzdb_version
          )
        ).toEqual(srvDebugCtx.canonical_context);

        // Byte-for-byte source_revisions & hash parity across all three execution preview domains!
        expect(localRipple.source_revisions).toEqual(srvRipple.preview?.source_revisions);
        expect(localRipple.preview_input_hash).toBe(srvRipple.preview?.preview_input_hash);
        expect(localDisruption.preview_input_hash).toBe(srvDisruption.preview?.preview_input_hash);
        expect(localTransport.preview_input_hash).toBe(srvTransport.preview?.preview_input_hash);
        expect(localRipple.can_apply).toBe(true);
        expect(localDisruption.can_apply).toBe(true);
        expect(localTransport.can_apply).toBe(true);

        // 3. Queue each Apply locally (in separate clean stores) and upload exact mobile envelope -> real backend returns 200!
        const rippleQueued = await queueRippleShiftApplyOffline({
          store,
          operationId: `op-ripple-${serverTzdb}`,
          tripId: seed.ids.trip_id,
          request: rippleReq,
          expectedPreviewInputHash: localRipple.preview_input_hash,
          clientCreatedAtIso: NOW_ISO,
        });
        const applyRippleRes = runRealBackendScenario({
          scenario: "tokyo_rich_execution",
          tzdbVersion: serverTzdb,
          nowUtc: NOW_ISO,
          steps: [pendingOpToRealBackendStep(rippleQueued.operation)],
        });
        const rippleAck = applyRippleRes.step_results[0] as RealBackendCommandStepResult;
        expect(rippleAck.ok).toBe(true);
        expect(rippleAck.status_code).toBe(200);
        expect(rippleAck.error_code).toBeNull();
      } finally {
        await db.closeAsync();
        cleanupTempDir(dir);
      }
    }

    // Verify Disruption & Transport Apply envelopes also return 200 against real backend
    const seed2 = runRealBackendScenario({
      scenario: "tokyo_rich_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const { dir: dirD, db: dbD, store: storeD } = await openFreshStoreFromSnapshot(
      seed2.initial_snapshot,
      { preparedServerTzdbVersion: "iana-2026f" }
    );
    try {
      const disruptionReq = {
        trigger: "PLACE_CLOSED" as const,
        scope_leg_id: "leg-tokyo",
        scope_day_index: 2,
        resume_after_utc: "2026-06-02T01:00:00Z",
        disrupted_item_id: "item-morning",
        decisions: {
          item_actions: {
            "item-morning": {
              action: "SWAP_WITH_BACKUP" as const,
              backup_place_id: seed2.ids.place_backup_id,
            },
          },
        },
      };
      const queuedD = await queueDisruptionApplyOffline({
        store: storeD,
        operationId: "op-disrupt-real-200",
        tripId: seed2.ids.trip_id,
        request: disruptionReq,
        clientCreatedAtIso: NOW_ISO,
      });
      const resD = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(queuedD.operation)],
      });
      expect((resD.step_results[0] as RealBackendCommandStepResult).status_code).toBe(200);
    } finally {
      await dbD.closeAsync();
      cleanupTempDir(dirD);
    }

    const { dir: dirT, db: dbT, store: storeT } = await openFreshStoreFromSnapshot(
      seed2.initial_snapshot,
      { preparedServerTzdbVersion: "iana-2026f" }
    );
    try {
      const transportReq = {
        from_item_id: "item-morning",
        to_item_id: "item-midday",
        planned_mode: "PUBLIC_TRANSIT" as const,
        new_mode: "TAXI" as const,
        new_duration_minutes: 10,
        new_cost_minor: "2500",
        new_cost_currency: "JPY",
      };
      const queuedT = await queueTransportSwitchOffline({
        store: storeT,
        operationId: "op-transport-real-200",
        tripId: seed2.ids.trip_id,
        request: transportReq,
        clientCreatedAtIso: NOW_ISO,
      });
      const resT = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(queuedT.operation)],
      });
      expect((resT.step_results[0] as RealBackendCommandStepResult).status_code).toBe(200);
    } finally {
      await dbT.closeAsync();
      cleanupTempDir(dirT);
    }

    // Fail-closed check when snapshot has ONLY RELATIVE_DAY items and ZERO server tzdb_version!
    const relSeed = runRealBackendScenario({
      scenario: "relative_only_no_tzdb",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const { dir: dirR, db: dbR, store: storeR } = await openFreshStoreFromSnapshot(
      relSeed.initial_snapshot
    );
    try {
      expect(await storeR.getServerTzdbVersion()).toBeNull();
      const relReq = {
        scope_leg_id: "leg-tokyo",
        scope_day_index: 2,
        anchor_item_id: "item-rel",
        delta_minutes: 15,
      };
      let caught: unknown;
      try {
        await previewRippleShiftLocal({
          store: storeR,
          tripId: relSeed.ids.trip_id,
          request: relReq,
        });
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(ExecutionAdapterError);
      expect((caught as ExecutionAdapterError).code).toBe("SERVER_TZDB_BASIS_UNAVAILABLE");

      // Once authoritative server_tzdb_version is recorded (e.g. from online preview/sync), local preview matches server!
      await storeR.setServerTzdbVersion("iana-2026f");
      const localRelPrev = await previewRippleShiftLocal({
        store: storeR,
        tripId: relSeed.ids.trip_id,
        request: relReq,
      });
      const srvRelPrev = runRealBackendScenario({
        scenario: "relative_only_no_tzdb",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [{ kind: "preview_ripple", trip_id: relSeed.ids.trip_id, request: relReq }],
      }).step_results[0] as RealBackendPreviewStepResult;
      expect(localRelPrev.preview_input_hash).toBe(srvRelPrev.preview?.preview_input_hash);
    } finally {
      await dbR.closeAsync();
      cleanupTempDir(dirR);
    }
  });

  it("B4-F1 (historical & mixed tags): retained iana-2025a/iana-2025b confirmation provenance never overrides prepared current iana-2026f engine basis across snapshot, pull, ACK, Ripple, Disruption, and Transport Switch", async () => {
    const CURRENT_ENGINE_TZDB = "iana-2026f";
    const histSeed = runRealBackendScenario({
      scenario: "tokyo_historical_mixed_tzdb",
      tzdbVersion: CURRENT_ENGINE_TZDB,
      nowUtc: NOW_ISO,
    });

    const rippleReq = {
      scope_leg_id: "leg-tokyo",
      scope_day_index: 2,
      anchor_item_id: "item-morning",
      delta_minutes: 15,
    };
    const disruptionReq = {
      trigger: "PLACE_CLOSED" as const,
      scope_leg_id: "leg-tokyo",
      scope_day_index: 2,
      resume_after_utc: "2026-06-02T01:00:00Z",
      disrupted_item_id: "item-morning",
      decisions: {
        item_actions: {
          "item-morning": {
            action: "SWAP_WITH_BACKUP" as const,
            backup_place_id: histSeed.ids.place_backup_id,
          },
        },
      },
    };
    const transportReq = {
      from_item_id: "item-morning",
      to_item_id: "item-midday",
      planned_mode: "PUBLIC_TRANSIT" as const,
      new_mode: "TAXI" as const,
      new_duration_minutes: 10,
      new_cost_minor: "2500",
      new_cost_currency: "JPY",
    };

    const { dir, db, store } = await openFreshStoreFromSnapshot(histSeed.initial_snapshot);
    try {
      // 1. Unprepared snapshot with historical iana-2025a / iana-2025b dated records MUST NOT
      // infer current engine authority from historical entity tags — fails closed!
      expect(await store.getServerTzdbVersion()).toBeNull();
      await expect(
        previewRippleShiftLocal({ store, tripId: histSeed.ids.trip_id, request: rippleReq })
      ).rejects.toMatchObject({ code: "SERVER_TZDB_BASIS_UNAVAILABLE" });
      await expect(
        previewDisruptionRecoveryLocal({
          store,
          tripId: histSeed.ids.trip_id,
          request: disruptionReq,
        })
      ).rejects.toMatchObject({ code: "SERVER_TZDB_BASIS_UNAVAILABLE" });
      await expect(
        previewTransportSwitchLocal({ store, tripId: histSeed.ids.trip_id, request: transportReq })
      ).rejects.toMatchObject({ code: "SERVER_TZDB_BASIS_UNAVAILABLE" });

      // 2. Prepare validated current engine basis (iana-2026f), then ingest historical-tag
      // snapshot, pull batch, and ACK — prepared engine basis MUST stay iana-2026f!
      await store.setServerTzdbVersion(CURRENT_ENGINE_TZDB);
      expect(await store.getServerTzdbVersion()).toBe(CURRENT_ENGINE_TZDB);

      // Re-apply snapshot carrying iana-2025a/iana-2025b entities
      await store.applySnapshotResync(histSeed.initial_snapshot);
      expect(await store.getServerTzdbVersion()).toBe(CURRENT_ENGINE_TZDB);

      // Pull an entity carrying historical tag iana-2025a (does not alter item version/notes yet
      // on a fresh store — test on isolated store below too, and test pull here on item-day3!)
      const day3Snap = histSeed.initial_snapshot.schedule_items!.find(
        (s) => s.id === histSeed.ids.item_day3_id
      )!;
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: histSeed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 500,
            cursor: "v3:500:500",
            scope_id: tripScopeId(histSeed.ids.trip_id),
            entity_type: "schedule_item",
            entity_id: histSeed.ids.item_day3_id,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "remote-hist-pull",
            occurred_at: NOW_ISO,
            payload: { ...day3Snap, tzdb_version: "iana-2025a", version: 2 },
          },
        ],
        nextCursor: "v3:500:500",
      });
      expect(await store.getServerTzdbVersion()).toBe(CURRENT_ENGINE_TZDB);

      // ACK an operation whose affected_entity carries historical tag iana-2025a
      const notesEdit = await queueScheduleItemUpdateOffline({
        store,
        operationId: "op-f1-hist-ack",
        tripId: histSeed.ids.trip_id,
        itemId: histSeed.ids.item_day3_id,
        patch: { notes: "Retained provenance note" },
        clientCreatedAtIso: NOW_ISO,
      });
      await store.applyCommandAck({
        operationId: notesEdit.operation.operationId,
        serverTrip: histSeed.initial_snapshot.items[0]!,
        entityType: "schedule_item",
        entityId: histSeed.ids.item_day3_id,
        committedVersion: 3,
        affectedEntities: [
          {
            entity_type: "schedule_item",
            entity_id: histSeed.ids.item_day3_id,
            scope_id: tripScopeId(histSeed.ids.trip_id),
            committed_version: 3,
            change_seq: 501,
            deleted_at: null,
            snapshot: {
              ...day3Snap,
              notes: "Retained provenance note",
              tzdb_version: "iana-2025a",
              version: 3,
            },
          },
        ],
      });
      expect(await store.getServerTzdbVersion()).toBe(CURRENT_ENGINE_TZDB);
    } finally {
      await db.closeAsync();
      cleanupTempDir(dir);
    }

    // 3. Exact canonical context, preview_input_hash & 200 Apply parity across Ripple, Disruption,
    // and Transport Switch on mixed historical records (iana-2025a/iana-2025b) under iana-2026f engine!
    const srvPreviews = runRealBackendScenario({
      scenario: "tokyo_historical_mixed_tzdb",
      tzdbVersion: CURRENT_ENGINE_TZDB,
      nowUtc: NOW_ISO,
      steps: [
        { kind: "preview_ripple", trip_id: histSeed.ids.trip_id, request: rippleReq },
        { kind: "preview_disruption", trip_id: histSeed.ids.trip_id, request: disruptionReq },
        { kind: "preview_transport", trip_id: histSeed.ids.trip_id, request: transportReq },
        { kind: "debug_context", trip_id: histSeed.ids.trip_id },
      ],
    });
    const srvRipple = srvPreviews.step_results[0] as RealBackendPreviewStepResult;
    const srvDisruption = srvPreviews.step_results[1] as RealBackendPreviewStepResult;
    const srvTransport = srvPreviews.step_results[2] as RealBackendPreviewStepResult;
    const srvDebugCtx = srvPreviews.step_results[3] as RealBackendDebugContextStepResult;
    expect(srvRipple.ok).toBe(true);
    expect(srvDisruption.ok).toBe(true);
    expect(srvTransport.ok).toBe(true);

    // Ripple Apply round trip
    const { dir: dirHR, db: dbHR, store: storeHR } = await openFreshStoreFromSnapshot(
      histSeed.initial_snapshot,
      { preparedServerTzdbVersion: CURRENT_ENGINE_TZDB }
    );
    try {
      const localTrip = (await storeHR.getVisibleTrip(histSeed.ids.trip_id))!;
      const localPlan = (await storeHR.getTripPlanForTrip(histSeed.ids.trip_id))!;
      const localItems = (await storeHR.listScheduleItemsForTrip(histSeed.ids.trip_id)).data!;
      const localCtx = buildLocalExecutionContext({
        trip: localTrip,
        plan: localPlan,
        scheduleItems: localItems,
        bookings: (await storeHR.listBookingsForTrip(histSeed.ids.trip_id)).data!,
        places: await storeHR.listPlaces(),
        wishlistItems: await storeHR.listWishlistItemsForTrip(histSeed.ids.trip_id),
        persistedServerTzdbVersion: await storeHR.getServerTzdbVersion(),
      });
      // Context engine basis is iana-2026f while immutable per-record tags stay iana-2025a/iana-2025b!
      expect(localCtx.tzdb_version).toBe(CURRENT_ENGINE_TZDB);
      expect(localCtx.items.find((i) => i.item_id === "item-morning")?.tzdb_version).toBe("iana-2025a");
      expect(localCtx.items.find((i) => i.item_id === "item-midday")?.tzdb_version).toBe("iana-2025b");
      expect(localCtx.items.find((i) => i.item_id === "item-instant")?.tzdb_version).toBe("iana-2025a");

      const validatedLocal = validateExecutionContextTs(localCtx);
      expect(
        serializeContextCanonicalTs(
          localCtx,
          validatedLocal.warning_settings,
          validatedLocal.tzdb_version
        )
      ).toEqual(srvDebugCtx.canonical_context);

      const [localRipple, localDisruption, localTransport] = await Promise.all([
        previewRippleShiftLocal({ store: storeHR, tripId: histSeed.ids.trip_id, request: rippleReq }),
        previewDisruptionRecoveryLocal({
          store: storeHR,
          tripId: histSeed.ids.trip_id,
          request: disruptionReq,
        }),
        previewTransportSwitchLocal({
          store: storeHR,
          tripId: histSeed.ids.trip_id,
          request: transportReq,
        }),
      ]);
      expect(localRipple.preview_input_hash).toBe(srvRipple.preview?.preview_input_hash);
      expect(localDisruption.preview_input_hash).toBe(srvDisruption.preview?.preview_input_hash);
      expect(localTransport.preview_input_hash).toBe(srvTransport.preview?.preview_input_hash);

      const queuedR = await queueRippleShiftApplyOffline({
        store: storeHR,
        operationId: "op-f1-hist-ripple",
        tripId: histSeed.ids.trip_id,
        request: rippleReq,
        expectedPreviewInputHash: localRipple.preview_input_hash,
        clientCreatedAtIso: NOW_ISO,
      });
      const srvApplyR = runRealBackendScenario({
        scenario: "tokyo_historical_mixed_tzdb",
        tzdbVersion: CURRENT_ENGINE_TZDB,
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(queuedR.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvApplyR.ok).toBe(true);
      expect(srvApplyR.status_code).toBe(200);
    } finally {
      await dbHR.closeAsync();
      cleanupTempDir(dirHR);
    }

    // Disruption Apply round trip on mixed historical tags
    const { dir: dirHD, db: dbHD, store: storeHD } = await openFreshStoreFromSnapshot(
      histSeed.initial_snapshot,
      { preparedServerTzdbVersion: CURRENT_ENGINE_TZDB }
    );
    try {
      const queuedD = await queueDisruptionApplyOffline({
        store: storeHD,
        operationId: "op-f1-hist-disrupt",
        tripId: histSeed.ids.trip_id,
        request: disruptionReq,
        clientCreatedAtIso: NOW_ISO,
      });
      const srvApplyD = runRealBackendScenario({
        scenario: "tokyo_historical_mixed_tzdb",
        tzdbVersion: CURRENT_ENGINE_TZDB,
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(queuedD.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvApplyD.ok).toBe(true);
      expect(srvApplyD.status_code).toBe(200);
    } finally {
      await dbHD.closeAsync();
      cleanupTempDir(dirHD);
    }

    // Transport Switch Apply round trip on mixed historical tags
    const { dir: dirHT, db: dbHT, store: storeHT } = await openFreshStoreFromSnapshot(
      histSeed.initial_snapshot,
      { preparedServerTzdbVersion: CURRENT_ENGINE_TZDB }
    );
    try {
      const queuedT = await queueTransportSwitchOffline({
        store: storeHT,
        operationId: "op-f1-hist-transport",
        tripId: histSeed.ids.trip_id,
        request: transportReq,
        clientCreatedAtIso: NOW_ISO,
      });
      const srvApplyT = runRealBackendScenario({
        scenario: "tokyo_historical_mixed_tzdb",
        tzdbVersion: CURRENT_ENGINE_TZDB,
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(queuedT.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvApplyT.ok).toBe(true);
      expect(srvApplyT.status_code).toBe(200);
    } finally {
      await dbHT.closeAsync();
      cleanupTempDir(dirHT);
    }
  });

  // -------------------------------------------------------------------------
  // B4-F2: Temporal Derivation Parity on Create, Update & Ripple Shift + Today Ordering
  // -------------------------------------------------------------------------
  it("B4-F2: local FIXED_LOCAL create/update/Ripple derive authoritative UTC matching real backend and keep Today ordering accurate", async () => {
    const seed = runRealBackendScenario({
      scenario: "tokyo_rich_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });

    // Part A: Update 10:00:00 -> 14:00:00 JST must recompute start_utc to 05:00:00Z (not stale 01:00:00Z!)
    const { dir: dirU, db: dbU, store: storeU } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot,
      { preparedServerTzdbVersion: "iana-2026f" }
    );
    try {
      const updated = await queueScheduleItemUpdateOffline({
        store: storeU,
        operationId: "op-f2-update-1400",
        tripId: seed.ids.trip_id,
        itemId: seed.ids.item_morning_id,
        patch: { local_time: "14:00:00" },
        clientCreatedAtIso: NOW_ISO,
      });

      const localItems = (await storeU.listScheduleItemsForTrip(seed.ids.trip_id)).data!;
      const movedLocal = localItems.find((i) => i.id === seed.ids.item_morning_id)!;
      expect(movedLocal.data.local_time).toBe("14:00:00");
      expect(movedLocal.data.start_utc).toBe("2026-06-02T05:00:00Z");
      expect(movedLocal.data.end_utc).toBe("2026-06-02T06:00:00Z");
      expect(movedLocal.data.offset_seconds).toBe(32400);
      expect(movedLocal.data.fold).toBe(0);
      expect(movedLocal.data.start_minute).toBe(840);
      expect(movedLocal.data.end_minute).toBe(900);
      expect(movedLocal.data.tzdb_version).toBe("iana-2026f");

      // Today projection must now order item-midday (11:30 / 02:30Z) BEFORE moved item-morning (14:00 / 05:00Z)!
      const simPort = makeSimulatedClockPort({
        initialWallClockMs: Date.parse("2026-06-02T00:00:00Z"),
        initialMonotonicMs: 1_000,
        initialEpochId: "android-boot:1",
      });
      const clock = new TrustedClockService({
        store: storeU,
        clockPort: simPort,
        accountId: seed.ids.account_id,
      });
      await clock.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-02T00:00:00Z",
        source: "SYNC_CHANGES",
      });
      const trip = (await storeU.getVisibleTrip(seed.ids.trip_id))!;
      const plan = (await storeU.getTripPlanForTrip(seed.ids.trip_id))!;
      const today = await clock.buildLocalTodayProjection({
        trip,
        plan,
        scheduleItems: localItems,
      });
      expect(today.orderedItems.map((it) => it.itemKey)).toEqual([
        "item-midday",
        "item-morning",
        "item-instant",
        "item-day3",
      ]);

      // Upload exact mobile command to real backend and assert byte-identical temporal fields
      const srvRes = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(updated.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvRes.ok).toBe(true);
      expect(srvRes.status_code).toBe(200);
      const srvItem = srvRes.ack!.affected_entities.find(
        (e) => e.entity_type === "schedule_item" && e.entity_id === seed.ids.item_morning_id
      )!.snapshot;
      expect(movedLocal.data.start_utc).toBe(srvItem.start_utc);
      expect(movedLocal.data.end_utc).toBe(srvItem.end_utc);
      expect(movedLocal.data.local_date).toBe(srvItem.local_date);
      expect(movedLocal.data.local_time).toBe(srvItem.local_time);
      expect(movedLocal.data.offset_seconds).toBe(srvItem.offset_seconds);
      expect(movedLocal.data.fold).toBe(srvItem.fold);
      expect(movedLocal.data.start_minute).toBe(srvItem.start_minute);
      expect(movedLocal.data.end_minute).toBe(srvItem.end_minute);
      expect(movedLocal.data.tzdb_version).toBe(srvItem.tzdb_version);
    } finally {
      await dbU.closeAsync();
      cleanupTempDir(dirU);
    }

    // Part B: Ripple Shift +15m must preserve derived start_utc/end_utc on FIXED_LOCAL and leave untouched items at original version
    const { dir: dirR, db: dbR, store: storeR } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot,
      { preparedServerTzdbVersion: "iana-2026f" }
    );
    try {
      const rippleReq = {
        scope_leg_id: "leg-tokyo",
        scope_day_index: 2,
        anchor_item_id: "item-morning",
        delta_minutes: 15,
      };
      const rippleRes = await queueRippleShiftApplyOffline({
        store: storeR,
        operationId: "op-f2-ripple-15m",
        tripId: seed.ids.trip_id,
        request: rippleReq,
        clientCreatedAtIso: NOW_ISO,
      });
      const localItemsAfterRipple = (await storeR.listScheduleItemsForTrip(seed.ids.trip_id)).data!;
      const shiftedMorning = localItemsAfterRipple.find((i) => i.id === seed.ids.item_morning_id)!;
      const shiftedMidday = localItemsAfterRipple.find((i) => i.id === seed.ids.item_midday_id)!;
      const pinnedInstant = localItemsAfterRipple.find((i) => i.id === seed.ids.item_instant_id)!;
      const untouchedDay3 = localItemsAfterRipple.find((i) => i.id === seed.ids.item_day3_id)!;

      expect(shiftedMorning.data.local_time).toBe("10:15:00");
      expect(shiftedMorning.data.start_utc).toBe("2026-06-02T01:15:00Z");
      expect(shiftedMorning.data.end_utc).toBe("2026-06-02T02:15:00Z");
      expect(shiftedMorning.data.offset_seconds).toBe(32400);
      expect(shiftedMidday.data.local_time).toBe("11:45:00");
      expect(shiftedMidday.data.start_utc).toBe("2026-06-02T02:45:00Z");
      expect(shiftedMidday.data.end_utc).toBe("2026-06-02T03:45:00Z");
      // PINNED FIXED_INSTANT instant authority preserved & untouched Day-3 item stays at version 1!
      expect(pinnedInstant.data.start_utc).toBe("2026-06-02T07:00:00Z");
      expect(pinnedInstant.data.end_utc).toBe("2026-06-02T08:00:00Z");
      expect(untouchedDay3.version).toBe(1);

      // Compare every mutated item against REAL backend Ripple Shift execution
      const srvRipple = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(rippleRes.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvRipple.ok).toBe(true);
      expect(srvRipple.status_code).toBe(200);
      const affectedSchedule = srvRipple.ack!.affected_entities.filter(
        (e) => e.entity_type === "schedule_item"
      );
      expect(affectedSchedule.some((e) => e.entity_id === seed.ids.item_day3_id)).toBe(false);
      for (const eff of affectedSchedule) {
        const localMatch = localItemsAfterRipple.find((i) => i.id === eff.entity_id)!;
        expect(localMatch.data.start_utc).toBe(eff.snapshot.start_utc);
        expect(localMatch.data.end_utc).toBe(eff.snapshot.end_utc);
        expect(localMatch.data.local_date).toBe(eff.snapshot.local_date);
        expect(localMatch.data.local_time).toBe(eff.snapshot.local_time);
        expect(localMatch.data.offset_seconds).toBe(eff.snapshot.offset_seconds);
        expect(localMatch.data.fold).toBe(eff.snapshot.fold);
        expect(localMatch.version).toBe(eff.committed_version);
      }
    } finally {
      await dbR.closeAsync();
      cleanupTempDir(dirR);
    }

    // Part C: Local schedule.item.create for FIXED_LOCAL derives exact UTC and RELATIVE_DAY stays undated
    const { dir: dirC, db: dbC, store: storeC } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot,
      { preparedServerTzdbVersion: "iana-2026f" }
    );
    try {
      const newLocalId = "77777777-7777-4777-8777-777777777791";
      const created = await queueScheduleItemCreateOffline({
        store: storeC,
        operationId: "op-f2-create-local",
        tripId: seed.ids.trip_id,
        itemId: newLocalId,
        payload: {
          item_key: "item-early-coffee",
          title: "Early Coffee",
          kind: "FREE_REST",
          fixity: "FLEXIBLE",
          leg_key: "leg-tokyo",
          day_index: 2,
          time_basis: "FIXED_LOCAL",
          local_date: "2026-06-02",
          local_time: "08:30:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 30,
        },
        clientCreatedAtIso: NOW_ISO,
      });
      const localNew = (await storeC.getScheduleItem(newLocalId)).data!;
      expect(localNew.data.start_utc).toBe("2026-06-01T23:30:00Z");
      expect(localNew.data.end_utc).toBe("2026-06-02T00:00:00Z");
      expect(localNew.data.offset_seconds).toBe(32400);

      const srvCreate = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(created.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvCreate.status_code).toBe(201);
      const srvNewItem = srvCreate.ack!.affected_entities.find(
        (e) => e.entity_type === "schedule_item" && e.entity_id === newLocalId
      )!.snapshot;
      expect(localNew.data.start_utc).toBe(srvNewItem.start_utc);
      expect(localNew.data.end_utc).toBe(srvNewItem.end_utc);
    } finally {
      await dbC.closeAsync();
      cleanupTempDir(dirC);
    }
  });

  // -------------------------------------------------------------------------
  // B4-F3: Multi-Entity Booking Upsert, Cancel & NeedsReview Resolve Parity
  // -------------------------------------------------------------------------
  it("B4-F3: offline booking.upsert, booking.cancel, and needs_review.resolve project deterministic-UUIDv5 linked HARD_BOOKING schedule items and three-view budget effects matching real backend", async () => {
    const seed = runRealBackendScenario({
      scenario: "tokyo_rich_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const newBookingId = "88888888-8888-4888-8888-888888888891";

    // Part A: booking.upsert -> linked HARD_BOOKING schedule_item (exact UUIDv5!) + budget commitment replacing est-activity (1500 -> 1000)
    const { dir, db, store } = await openFreshStoreFromSnapshot(seed.initial_snapshot);
    try {
      const upsertRes = await queueBookingUpsertOffline({
        store,
        operationId: "op-f3-booking-create",
        tripId: seed.ids.trip_id,
        bookingId: newBookingId,
        payload: {
          booking_key: "bk-teamlab",
          title: "teamLab Planets Entry",
          is_hard_booking: true,
          target_kind: "LEG",
          target_id: "leg-tokyo",
          scheduled_day: 2,
          time_basis: "FIXED_LOCAL",
          local_date: "2026-06-02",
          local_time: "18:00:00",
          iana_timezone: "Asia/Tokyo",
          duration_minutes: 90,
          check_in_buffer_minutes: 15,
          provider_name: "teamLab",
          confirmation_ref: "SECRET-PNR-5678",
          source_amount_minor: "1000",
          source_currency: "JPY",
          linked_estimate_key: "est-activity",
          place_id: seed.ids.place_sensoji_id,
          notes: "Bring QR code",
        },
        clientCreatedAtIso: NOW_ISO,
      });

      const expectedHbId = deterministicScheduleItemUuid(seed.ids.plan_id, "hb:bk-teamlab");
      const localItems = (await store.listScheduleItemsForTrip(seed.ids.trip_id)).data!;
      const localLinked = localItems.find((i) => i.id === expectedHbId);
      expect(localLinked).toBeDefined();
      expect(localLinked?.data.item_key).toBe("hb:bk-teamlab");
      expect(localLinked?.data.fixity).toBe("HARD_BOOKING");
      expect(localLinked?.data.plan_status).toBe("SCHEDULED");
      expect(localLinked?.data.booking_id).toBe(newBookingId);
      expect(localLinked?.data.start_utc).toBe("2026-06-02T09:00:00Z");
      expect(localLinked?.data.end_utc).toBe("2026-06-02T10:30:00Z");

      // Budget: est-activity (1500) superseded by confirmed booking (1000); est-local-transit (3000) stays unbooked -> total 4000!
      const localBudget = (await store.getTripBudgetForTrip(seed.ids.trip_id))!;
      expect(localBudget.data.confirmed_bookings_minor).toBe("1000");
      expect(localBudget.data.unbooked_estimates_minor).toBe("3000");
      expect(localBudget.data.current_forecast_total_minor).toBe("4000");
      expect(localBudget.data.forecast_revision).toBe(2);
      expect(localBudget.version).toBe(2);
      // Baseline & actual spend strictly untouched!
      expect(localBudget.data.initial_target_budget_minor).toBe("50000");
      expect(localBudget.data.actual_spending_total_minor).toBe("0");

      // Confirm raw PNR never leaks into optimistic_effects or pre_image
      expect(JSON.stringify(upsertRes.preimage.optimisticEffects)).not.toContain("SECRET-PNR-5678");
      expect(upsertRes.preimage.optimisticEffects.bookings?.[0]?.confirmation_ref_redacted).toBe(
        "***5678"
      );

      // Upload exact mobile booking.upsert to REAL backend -> assert 201 & exact parity on EVERY affected entity!
      const srvCreate = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(upsertRes.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvCreate.ok).toBe(true);
      expect(srvCreate.status_code).toBe(201);

      const srvHbItem = srvCreate.ack!.affected_entities.find(
        (e) => e.entity_type === "schedule_item"
      )!;
      const srvBudget = srvCreate.ack!.affected_entities.find(
        (e) => e.entity_type === "trip_budget"
      )!;
      // Deterministic UUIDv5 matches Python backend byte-for-byte!
      expect(srvHbItem.entity_id).toBe(expectedHbId);
      expect(srvHbItem.snapshot.start_utc).toBe(localLinked?.data.start_utc);
      expect(srvHbItem.snapshot.end_utc).toBe(localLinked?.data.end_utc);
      expect(srvBudget.snapshot.confirmed_bookings_minor).toBe(
        localBudget.data.confirmed_bookings_minor
      );
      expect(srvBudget.snapshot.unbooked_estimates_minor).toBe(
        localBudget.data.unbooked_estimates_minor
      );
      expect(srvBudget.snapshot.current_forecast_total_minor).toBe(
        localBudget.data.current_forecast_total_minor
      );
      expect(srvBudget.snapshot.forecast_revision).toBe(localBudget.data.forecast_revision);
      expect(srvBudget.committed_version).toBe(localBudget.version);

      // Apply ACK locally and verify ZERO duplicate linked schedule_items after server convergence!
      await store.applyCommandAck({
        operationId: upsertRes.operation.operationId,
        serverTrip: srvCreate.ack!.server_trip,
        entityType: "booking",
        entityId: newBookingId,
        committedVersion: srvCreate.ack!.committed_version,
        affectedEntities: srvCreate.ack!.affected_entities,
      });
      const postAckItems = (await store.listScheduleItemsForTrip(seed.ids.trip_id)).data!;
      expect(postAckItems.filter((i) => i.data.item_key === "hb:bk-teamlab")).toHaveLength(1);

      // Now cancel booking offline (`removeLinkedScheduleItems: true`) -> restores est-activity (1500) fallback!
      const cancelRes = await queueBookingCancelOffline({
        store,
        operationId: "op-f3-booking-cancel",
        tripId: seed.ids.trip_id,
        bookingId: newBookingId,
        removeLinkedScheduleItems: true,
        clientCreatedAtIso: NOW_ISO,
      });
      const itemsAfterCancel = (await store.listScheduleItemsForTrip(seed.ids.trip_id)).data!;
      expect(itemsAfterCancel.find((i) => i.id === expectedHbId)).toBeUndefined();
      const budgetAfterCancel = (await store.getTripBudgetForTrip(seed.ids.trip_id))!;
      expect(budgetAfterCancel.data.confirmed_bookings_minor).toBe("0");
      expect(budgetAfterCancel.data.unbooked_estimates_minor).toBe("4500");
      expect(budgetAfterCancel.data.current_forecast_total_minor).toBe("4500");

      // Replay create + cancel on REAL backend and confirm exact parity!
      const srvCreateAndCancel = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [
          pendingOpToRealBackendStep(upsertRes.operation),
          pendingOpToRealBackendStep(cancelRes.operation),
        ],
      });
      const srvCancel = srvCreateAndCancel.step_results[1] as RealBackendCommandStepResult;
      expect(srvCancel.ok).toBe(true);
      expect(srvCancel.status_code).toBe(200);
      const srvCancelBudget = srvCancel.ack!.affected_entities.find(
        (e) => e.entity_type === "trip_budget"
      )!;
      expect(budgetAfterCancel.data.current_forecast_total_minor).toBe(
        srvCancelBudget.snapshot.current_forecast_total_minor
      );
      expect(budgetAfterCancel.data.unbooked_estimates_minor).toBe(
        srvCancelBudget.snapshot.unbooked_estimates_minor
      );
      expect(budgetAfterCancel.data.confirmed_bookings_minor).toBe(
        srvCancelBudget.snapshot.confirmed_bookings_minor
      );

      // Fail-closed guard: linking priced booking to included_in_main_ticket estimate throws & writes zero rows
      const pendingBeforeFail = (await store.listAllPendingOperations()).length;
      await expect(
        queueBookingUpsertOffline({
          store,
          operationId: "op-f3-included-fail",
          tripId: seed.ids.trip_id,
          bookingId: "88888888-8888-4888-8888-888888888899",
          payload: {
            booking_key: "bk-included-bad",
            title: "Duplicate Included Transit",
            is_hard_booking: true,
            target_kind: "LEG",
            target_id: "leg-tokyo",
            scheduled_day: 2,
            time_basis: "FIXED_LOCAL",
            local_date: "2026-06-02",
            local_time: "19:00:00",
            iana_timezone: "Asia/Tokyo",
            duration_minutes: 60,
            source_amount_minor: "500",
            source_currency: "JPY",
            linked_estimate_key: "est-included-transit",
          },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "BOOKING_LINKED_TO_INCLUDED_TRANSIT" });
      expect((await store.listAllPendingOperations()).length).toBe(pendingBeforeFail);
    } finally {
      await db.closeAsync();
      cleanupTempDir(dir);
    }

    // Part B: needs_review.resolve (MARK_CANCELLED) cancels booking, tombstones linked item & restores budget fallback
    const nrSeed = runRealBackendScenario({
      scenario: "needs_review_booking",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const { dir: dirNr, db: dbNr, store: storeNr } = await openFreshStoreFromSnapshot(
      nrSeed.initial_snapshot
    );
    try {
      const budgetBeforeNr = (await storeNr.getTripBudgetForTrip(nrSeed.ids.trip_id))!;
      expect(budgetBeforeNr.data.confirmed_bookings_minor).toBe("1200");
      expect(budgetBeforeNr.data.current_forecast_total_minor).toBe("4200");

      const resolveRes = await queueNeedsReviewResolveOffline({
        store: storeNr,
        operationId: "op-f3-nr-cancel",
        tripId: nrSeed.ids.trip_id,
        entryKey: "nr-bk-detached",
        resolutionAction: "MARK_CANCELLED",
        clientCreatedAtIso: NOW_ISO,
      });

      const bkAfterNr = (await storeNr.listBookingsForTrip(nrSeed.ids.trip_id)).data!.find(
        (b) => b.id === nrSeed.ids.booking_nr_id
      );
      expect(bkAfterNr?.data.status).toBe("CANCELLED");
      const hbNrId = deterministicScheduleItemUuid(nrSeed.ids.plan_id, "hb:bk-detached");
      expect(
        (await storeNr.listScheduleItemsForTrip(nrSeed.ids.trip_id)).data!.find(
          (i) => i.id === hbNrId
        )
      ).toBeUndefined();
      const budgetAfterNr = (await storeNr.getTripBudgetForTrip(nrSeed.ids.trip_id))!;
      expect(budgetAfterNr.data.confirmed_bookings_minor).toBe("0");
      expect(budgetAfterNr.data.unbooked_estimates_minor).toBe("4500");
      expect(budgetAfterNr.data.current_forecast_total_minor).toBe("4500");

      const srvNr = runRealBackendScenario({
        scenario: "needs_review_booking",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(resolveRes.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvNr.ok).toBe(true);
      expect(srvNr.status_code).toBe(200);
      const srvNrBudget = srvNr.ack!.affected_entities.find(
        (e) => e.entity_type === "trip_budget"
      )!;
      expect(budgetAfterNr.data.current_forecast_total_minor).toBe(
        srvNrBudget.snapshot.current_forecast_total_minor
      );
    } finally {
      await dbNr.closeAsync();
      cleanupTempDir(dirNr);
    }
  });

  // -------------------------------------------------------------------------
  // B4-F4: Deterministic Concurrency Gate — Serialized In-Tx Source Freshness
  // -------------------------------------------------------------------------
  it("B4-F4: concurrent schedule.item.update calls serialize inside BEGIN IMMEDIATE and preserve BOTH independent fields locally and on real backend", async () => {
    const seed = runRealBackendScenario({
      scenario: "tokyo_rich_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const { dir, db, store } = await openFreshStoreFromSnapshot(seed.initial_snapshot, {
      preparedServerTzdbVersion: "iana-2026f",
    });
    try {
      // Deterministic concurrency gate: pause inside the first transaction's prepareInTx hook
      // while launching the second concurrent queueScheduleItemUpdateOffline call!
      let releaseFirstCommit!: () => void;
      const firstEnteredTx = new Promise<void>((resolve) => {
        const origList = store.listScheduleItemsForTrip.bind(store);
        let calls = 0;
        store.listScheduleItemsForTrip = async (tripId, tx) => {
          calls += 1;
          const result = await origList(tripId, tx);
          if (calls === 1) {
            resolve();
            await new Promise<void>((r) => {
              releaseFirstCommit = r;
            });
          }
          return result;
        };
      });

      const p1 = queueScheduleItemUpdateOffline({
        store,
        operationId: "op-f4-notes",
        tripId: seed.ids.trip_id,
        itemId: seed.ids.item_morning_id,
        patch: { notes: "Keep this note" },
        clientCreatedAtIso: NOW_ISO,
      });

      // Wait until Call 1 is actively holding the BEGIN IMMEDIATE transaction
      await firstEnteredTx;

      // Launch Call 2 concurrently while Call 1 is mid-transaction!
      const p2 = queueScheduleItemUpdateOffline({
        store,
        operationId: "op-f4-title",
        tripId: seed.ids.trip_id,
        itemId: seed.ids.item_morning_id,
        patch: { title: "Updated Title" },
        clientCreatedAtIso: "2026-06-01T00:00:01Z",
      });

      // Allow Call 1 to commit; Call 2 must then enter BEGIN IMMEDIATE and read Call 1's overlay!
      releaseFirstCommit();

      const [res1, res2] = await Promise.all([p1, p2]);
      expect(res1.operation.baseVersion).toBe(1);
      // Call 2 defers base_version binding until Call 1 ACKs/discards so rebase is exact!
      expect(res2.operation.baseVersion).toBeNull();

      // Local visible overlay MUST retain BOTH "Keep this note" AND "Updated Title"!
      const visibleItem = (await store.getScheduleItem(seed.ids.item_morning_id)).data!;
      expect(visibleItem.data.notes).toBe("Keep this note");
      expect(visibleItem.data.title).toBe("Updated Title");

      // Upload Call 1 -> ACK (rebasing Call 2 to base_version=2) -> Upload Call 2 to REAL backend!
      const srvStep1 = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [pendingOpToRealBackendStep(res1.operation)],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvStep1.status_code).toBe(200);

      await store.applyCommandAck({
        operationId: res1.operation.operationId,
        serverTrip: srvStep1.ack!.server_trip,
        entityType: "schedule_item",
        entityId: seed.ids.item_morning_id,
        committedVersion: srvStep1.ack!.committed_version,
        affectedEntities: srvStep1.ack!.affected_entities,
      });

      const rebasedOp2 = (await store.getPendingOperation("op-f4-title"))!;
      expect(rebasedOp2.baseVersion).toBe(2);

      const srvBoth = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [
          pendingOpToRealBackendStep(res1.operation),
          pendingOpToRealBackendStep(rebasedOp2),
        ],
      });
      const srvStep2 = srvBoth.step_results[1] as RealBackendCommandStepResult;
      expect(srvStep2.ok).toBe(true);
      expect(srvStep2.status_code).toBe(200);
      const finalServerItem = srvStep2.ack!.affected_entities.find(
        (e) => e.entity_type === "schedule_item" && e.entity_id === seed.ids.item_morning_id
      )!.snapshot;
      expect(finalServerItem.notes).toBe("Keep this note");
      expect(finalServerItem.title).toBe("Updated Title");

      // Also verify concurrent stale-preview invalidation: a preview computed before a concurrent
      // schedule update commits MUST reject with PREVIEW_HASH_MISMATCH inside BEGIN IMMEDIATE!
      const staleRippleReq = {
        scope_leg_id: "leg-tokyo",
        scope_day_index: 2,
        anchor_item_id: "item-morning",
        delta_minutes: 15,
      };
      const preMutationPreview = await previewRippleShiftLocal({
        store,
        tripId: seed.ids.trip_id,
        request: staleRippleReq,
      });
      await queueScheduleItemUpdateOffline({
        store,
        operationId: "op-f4-interleave-bump",
        tripId: seed.ids.trip_id,
        itemId: seed.ids.item_midday_id,
        patch: { notes: "Interleaved edit invalidating ripple hash" },
        clientCreatedAtIso: "2026-06-01T00:00:02Z",
      });
      await expect(
        queueRippleShiftApplyOffline({
          store,
          operationId: "op-f4-stale-ripple",
          tripId: seed.ids.trip_id,
          request: staleRippleReq,
          expectedPreviewInputHash: preMutationPreview.preview_input_hash,
          clientCreatedAtIso: "2026-06-01T00:00:03Z",
        })
      ).rejects.toMatchObject({ code: "PREVIEW_HASH_MISMATCH" });
      expect(await store.getPendingOperation("op-f4-stale-ripple")).toBeNull();

      // Source-changing pull interleaving: a pull updates item-day3 to version 2 (and another pull
      // flips trip to COMPLETED) before queued edits enter BEGIN IMMEDIATE -> in-tx read sees fresh
      // server state and binds base_version=2 (never stale pre-pull version 1) or fails closed!
      const day3BeforePull = (await store.getScheduleItem(seed.ids.item_day3_id)).data!;
      expect(day3BeforePull.version).toBe(1);
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 101,
            cursor: "v3:201:101",
            scope_id: tripScopeId(seed.ids.trip_id),
            entity_type: "schedule_item",
            entity_id: seed.ids.item_day3_id,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "remote-other-device-op",
            occurred_at: "2026-06-01T00:01:00Z",
            payload: {
              ...day3BeforePull.data,
              title: "Server Renamed Day 3",
              version: 2,
            },
          },
        ],
        nextCursor: "v3:201:101",
      });
      const afterPullEdit = await queueScheduleItemUpdateOffline({
        store,
        operationId: "op-f4-after-pull",
        tripId: seed.ids.trip_id,
        itemId: seed.ids.item_day3_id,
        patch: { notes: "Post-pull local note" },
        clientCreatedAtIso: "2026-06-01T00:01:05Z",
      });
      expect(afterPullEdit.operation.status).toBe("PENDING");
      expect(afterPullEdit.operation.baseVersion).toBe(2);
      const day3AfterPullEdit = (await store.getScheduleItem(seed.ids.item_day3_id)).data!;
      expect(day3AfterPullEdit.data.title).toBe("Server Renamed Day 3");
      expect(day3AfterPullEdit.data.notes).toBe("Post-pull local note");

      // If pull transitions trip to COMPLETED, a subsequent schedule edit fails closed inside tx!
      const tripSnap = seed.initial_snapshot.items[0]!;
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 102,
            cursor: "v3:202:102",
            scope_id: tripScopeId(seed.ids.trip_id),
            entity_type: "trip",
            entity_id: seed.ids.trip_id,
            change_type: "UPSERT",
            entity_version: tripSnap.version + 1,
            origin_operation_id: "remote-complete-op",
            occurred_at: "2026-06-01T00:02:00Z",
            payload: {
              ...tripSnap,
              status: "COMPLETED",
              version: tripSnap.version + 1,
            },
          },
        ],
        nextCursor: "v3:202:102",
      });
      await expect(
        queueScheduleItemUpdateOffline({
          store,
          operationId: "op-f4-after-remote-complete",
          tripId: seed.ids.trip_id,
          itemId: seed.ids.item_day3_id,
          patch: { notes: "Blocked by remote COMPLETED pull" },
          clientCreatedAtIso: "2026-06-01T00:02:05Z",
        })
      ).rejects.toMatchObject({ code: "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE" });
      expect(await store.getPendingOperation("op-f4-after-remote-complete")).toBeNull();
    } finally {
      await db.closeAsync();
      cleanupTempDir(dir);
    }
  });

  // -------------------------------------------------------------------------
  // B4-F5: Terminal / Non-Mutable Trip State Guard Matrix Matching Real Backend
  // -------------------------------------------------------------------------
  it("B4-F5: COMPLETED, CANCELLED, ARCHIVED, EXPLORING, and TRASHED trips reject execution/settings mutations locally with zero writes, matching real backend 422", async () => {
    const completedSeed = runRealBackendScenario({
      scenario: "completed_trip_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const { dir, db, store } = await openFreshStoreFromSnapshot(completedSeed.initial_snapshot);
    try {
      const tripId = completedSeed.ids.trip_id;
      const itemId = completedSeed.ids.item_morning_id;

      // Every execution adapter & preview must reject COMPLETED with TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE
      await expect(
        queueScheduleItemUpdateOffline({
          store,
          operationId: "op-f5-completed-upd",
          tripId,
          itemId,
          patch: { notes: "Illegal edit on completed trip" },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE" });

      await expect(
        queueScheduleItemSetStatusOffline({
          store,
          operationId: "op-f5-completed-status",
          tripId,
          itemId,
          executionStatus: "DONE",
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE" });

      await expect(
        queueBookingUpsertOffline({
          store,
          operationId: "op-f5-completed-bk",
          tripId,
          bookingId: "88888888-8888-4888-8888-888888888897",
          payload: {
            booking_key: "bk-illegal",
            title: "Illegal Booking",
            is_hard_booking: true,
            target_kind: "LEG",
            target_id: "leg-tokyo",
            scheduled_day: 2,
            time_basis: "FIXED_LOCAL",
            local_date: "2026-06-02",
            local_time: "18:00:00",
            iana_timezone: "Asia/Tokyo",
            duration_minutes: 60,
          },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE" });

      await expect(
        queueLodgingUpsertOffline({
          store,
          operationId: "op-f5-completed-lg",
          tripId,
          lodgingId: "99999999-9999-4999-8999-999999999997",
          payload: {
            leg_key: "leg-tokyo",
            name: "Hotel",
            check_in_local_date: "2026-06-01",
            check_out_local_date: "2026-06-02",
            iana_timezone: "Asia/Tokyo",
          },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE" });

      await expect(
        evaluateTripConflictsLocal({ store, tripId })
      ).rejects.toMatchObject({ code: "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE" });

      await expect(
        queueTripSettingsUpdateOffline({
          store,
          operationId: "op-f5-completed-settings",
          tripId,
          patch: { long_travel_minutes: 60 },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toMatchObject({ code: "INVALID_STATE_TRANSITION" });

      // ZERO rows written to pending_operations or local_execution_preimages!
      expect(await store.listAllPendingOperations()).toHaveLength(0);
      expect(await store.listExecutionPreimagesForScope(tripScopeId(tripId))).toHaveLength(0);

      // Cross-check real backend also returns 422 TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE on COMPLETED trip
      const srvReject = runRealBackendScenario({
        scenario: "completed_trip_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
        steps: [
          {
            kind: "apply_command",
            operation_id: "op-f5-srv-check",
            command_type: "schedule.item.update",
            entity_id: itemId,
            base_version: 1,
            sync_protocol_version: 3,
            client_created_at: NOW_ISO,
            payload: { notes: "Illegal edit on completed trip" },
          },
        ],
      }).step_results[0] as RealBackendCommandStepResult;
      expect(srvReject.ok).toBe(false);
      expect(srvReject.status_code).toBe(422);
      expect(srvReject.blocking_reasons).toContain("TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE");

      // Also verify CANCELLED, ARCHIVED, EXPLORING, and TRASHED states fail closed locally
      for (const status of ["CANCELLED", "ARCHIVED", "EXPLORING"] as const) {
        await db.runAsync("UPDATE server_trips SET status = ? WHERE id = ?", status, tripId);
        await expect(
          queueScheduleItemUpdateOffline({
            store,
            operationId: `op-f5-${status}`,
            tripId,
            itemId,
            patch: { notes: "Illegal" },
            clientCreatedAtIso: NOW_ISO,
          })
        ).rejects.toMatchObject({ code: "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE" });
      }
      expect(await store.listAllPendingOperations()).toHaveLength(0);

      // TRASHED trip rejects schedule edits with TRIP_NOT_FOUND / TRIP_DELETED while lawful TRASH restore succeeds!
      await db.runAsync(
        "UPDATE server_trips SET status = 'PLANNING', deleted_at = ? WHERE id = ?",
        "2026-06-01T00:00:00Z",
        tripId
      );
      await expect(
        queueScheduleItemUpdateOffline({
          store,
          operationId: "op-f5-trashed",
          tripId,
          itemId,
          patch: { notes: "Illegal on trashed" },
          clientCreatedAtIso: NOW_ISO,
        })
      ).rejects.toBeInstanceOf(ExecutionAdapterError);
      expect(await store.listAllPendingOperations()).toHaveLength(0);

      const restoreRes = await queueTripRestoreOffline({
        store,
        operationId: "op-f5-restore-trash",
        tripId,
        restoreKind: "TRASH",
        nowUtcIso: "2026-06-05T00:00:00Z",
        clientCreatedAtIso: "2026-06-05T00:00:00Z",
      });
      expect(restoreRes.operation.commandType).toBe("trip.restore");
    } finally {
      await db.closeAsync();
      cleanupTempDir(dir);
    }
  });

  // -------------------------------------------------------------------------
  // B4-F6: Deterministic Revocation / Purge / Lock Race Cannot Recreate Progressions
  // -------------------------------------------------------------------------
  it("B4-F6: in-flight TrustedClockService.evaluateTripEffectiveState fails closed and never recreates purged trip_clock_progressions after revocation or account lock", async () => {
    const seed = runRealBackendScenario({
      scenario: "tokyo_rich_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const tripAId = seed.ids.trip_id;
    const scopeA = tripScopeId(tripAId);
    const tripBId = "22222222-2222-4222-8222-222222222299";
    const scopeB = tripScopeId(tripBId);

    // Add an unrelated Trip B into the snapshot so we verify scoped isolation during revocation
    const tripBDto = {
      ...seed.initial_snapshot.items[0]!,
      id: tripBId,
      scope_id: scopeB,
      title: "Kyoto Unaffected Trip",
    };
    const twoTripBase: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
      ...seed.initial_snapshot,
      authorized_scopes: [
        ...seed.initial_snapshot.authorized_scopes,
        { scope_id: scopeB, scope_version: 1, key_epoch: 1 },
      ],
      items: [...seed.initial_snapshot.items, tripBDto],
    };
    const twoTripSnapshot: SyncSnapshotResponseDto = {
      ...twoTripBase,
      checksum_sha256: computeSnapshotChecksumV3(twoTripBase),
    };

    // Part A: Mid-flight revocation via lockRevokedScopes + applyPullBatch purge
    const { dir, db, store } = await openFreshStoreFromSnapshot(twoTripSnapshot);
    try {
      const clockPort = makeSimulatedClockPort({
        initialWallClockMs: Date.parse("2026-06-02T00:00:00Z"),
        initialMonotonicMs: 5_000,
        initialEpochId: "android-boot:1",
      });
      const clockService = new TrustedClockService({
        store,
        clockPort,
        accountId: seed.ids.account_id,
      });
      await clockService.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-02T00:00:00Z",
        source: "SYNC_CHANGES",
      });

      const tripA = (await store.getVisibleTrip(tripAId))!;
      const tripB = (await store.getVisibleTrip(tripBId))!;

      // Seed Trip B progression first to confirm Trip B stays intact
      await clockService.evaluateTripEffectiveState(tripB);
      expect(await store.getTripClockProgression(tripBId)).not.toBeNull();

      // Deterministic interleaving: pause evaluateTripEffectiveState(tripA) right after
      // getTripClockProgression returns (exact seam reproduced in B4-F6 review!)
      let releaseAfterRevocation!: () => void;
      const origGetProg = store.getTripClockProgression.bind(store);
      const reachedSeam = new Promise<void>((resolve) => {
        store.getTripClockProgression = async (id, tx) => {
          const result = await origGetProg(id, tx);
          if (id === tripAId) {
            store.getTripClockProgression = origGetProg;
            resolve();
            await new Promise<void>((r) => {
              releaseAfterRevocation = r;
            });
          }
          return result;
        };
      });

      const inFlightRead = clockService.evaluateTripEffectiveState(tripA);
      await reachedSeam;

      // While inFlightRead is suspended, lock AND purge SCOPE_A via entitlement revocation!
      await store.lockRevokedScopes([
        {
          control_seq: 1,
          control_cursor: "200:1",
          scope_id: scopeA,
          scope_version: 2,
          key_epoch: 2,
          status: "REVOKED",
          occurred_at: "2026-06-02T00:01:00Z",
        },
      ]);
      await store.applyPullBatch({
        entitlementEvents: [
          {
            control_seq: 1,
            control_cursor: "200:1",
            scope_id: scopeA,
            scope_version: 2,
            key_epoch: 2,
            status: "REVOKED",
            occurred_at: "2026-06-02T00:01:00Z",
          },
        ],
        nextControlCursor: "200:1",
        changes: [],
        nextCursor: seed.initial_snapshot.snapshot_cursor,
      });

      const countRightAfterPurge = await db.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM trip_clock_progressions WHERE scope_id = ?",
        scopeA
      );
      expect(countRightAfterPurge?.cnt).toBe(0);

      // Resume the late in-flight read -> MUST fail closed and write ZERO progression rows!
      releaseAfterRevocation();
      await expect(inFlightRead).rejects.toBeInstanceOf(ScopeAccessRevokedError);

      const countAfterLateRead = await db.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM trip_clock_progressions WHERE scope_id = ?",
        scopeA
      );
      expect(countAfterLateRead?.cnt).toBe(0);

      // Direct late saveTripClockProgression call against revoked scope also refuses transactionally!
      const directSave = await store.saveTripClockProgression({
        tripId: tripAId,
        scopeId: scopeA,
        highestEffectiveState: "ACTIVE",
        basisTripVersion: tripA.version,
        basisStoredStatus: tripA.status,
        basisStartAtUtc: tripA.startAtUtc ?? null,
        basisEndAtUtc: tripA.endAtUtc ?? null,
        basisEvaluatedAtUtc: "2026-06-02T00:00:00Z",
        updatedAt: "2026-06-02T00:00:00Z",
      });
      expect(directSave).toEqual({ saved: false, reason: "SCOPE_REVOKED_OR_LOCKED" });
      expect(await store.getTripClockProgression(tripAId)).toBeNull();
      // Unaffected Trip B progression stays intact!
      expect(await store.getTripClockProgression(tripBId)).not.toBeNull();
    } finally {
      await db.closeAsync();
      cleanupTempDir(dir);
    }

    // Part B: Mid-flight account lock/dispose AND stale basis race
    const { dir: dirB, db: dbB, store: storeB } = await openFreshStoreFromSnapshot(twoTripSnapshot);
    try {
      const clockPort = makeSimulatedClockPort({
        initialWallClockMs: Date.parse("2026-06-02T00:00:00Z"),
        initialMonotonicMs: 5_000,
        initialEpochId: "android-boot:2",
      });
      const clockService = new TrustedClockService({
        store: storeB,
        clockPort,
        accountId: seed.ids.account_id,
      });
      await clockService.recordAuthoritativeServerTime({
        serverTimeUtc: "2026-06-02T00:00:00Z",
        source: "SYNC_CHANGES",
      });
      const tripA = (await storeB.getVisibleTrip(tripAId))!;

      let releaseAfterDispose!: () => void;
      const origGetProg = storeB.getTripClockProgression.bind(storeB);
      const reachedDisposeSeam = new Promise<void>((resolve) => {
        storeB.getTripClockProgression = async (id, tx) => {
          const result = await origGetProg(id, tx);
          storeB.getTripClockProgression = origGetProg;
          resolve();
          await new Promise<void>((r) => {
            releaseAfterDispose = r;
          });
          return result;
        };
      });

      const inFlightLocked = clockService.evaluateTripEffectiveState(tripA);
      await reachedDisposeSeam;
      clockService.dispose();
      releaseAfterDispose();
      await expect(inFlightLocked).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      expect(await storeB.getTripClockProgression(tripAId)).toBeNull();

      // Basis-replacement race: server advances trip version OR mutates boundaries -> stale progression refused!
      await dbB.runAsync(
        "UPDATE server_trips SET start_at_utc = ? WHERE id = ?",
        "2026-06-03T00:00:00Z",
        tripAId
      );
      const staleBoundarySave = await storeB.saveTripClockProgression({
        tripId: tripAId,
        scopeId: scopeA,
        highestEffectiveState: "ACTIVE",
        basisTripVersion: tripA.version,
        basisStoredStatus: "PLANNING",
        basisStartAtUtc: tripA.startAtUtc ?? null,
        basisEndAtUtc: tripA.endAtUtc ?? null,
        basisEvaluatedAtUtc: "2026-06-02T00:00:00Z",
        updatedAt: "2026-06-02T00:00:00Z",
      });
      expect(staleBoundarySave).toEqual({ saved: false, reason: "STALE_TRIP_BASIS" });
      expect(await storeB.getTripClockProgression(tripAId)).toBeNull();

      await dbB.runAsync("UPDATE server_trips SET version = 5 WHERE id = ?", tripAId);
      const staleBasisSave = await storeB.saveTripClockProgression({
        tripId: tripAId,
        scopeId: scopeA,
        highestEffectiveState: "ACTIVE",
        basisTripVersion: 2,
        basisStoredStatus: "PLANNING",
        basisStartAtUtc: "2026-06-03T00:00:00Z",
        basisEndAtUtc: tripA.endAtUtc ?? null,
        basisEvaluatedAtUtc: "2026-06-02T00:00:00Z",
        updatedAt: "2026-06-02T00:00:00Z",
      });
      expect(staleBasisSave).toEqual({ saved: false, reason: "STALE_TRIP_BASIS" });
      expect(await storeB.getTripClockProgression(tripAId)).toBeNull();

      // Seam 1: Revocation occurring mid-readSample() (before progression lookup) also fails closed!
      let releaseMidSample!: () => void;
      const reachedSampleSeam = new Promise<void>((resolve) => {
        const blockingPort = {
          async readSample() {
            resolve();
            await new Promise<void>((r) => {
              releaseMidSample = r;
            });
            return {
              wallClockMs: Date.parse("2026-06-02T00:00:00Z"),
              monotonicMs: 6_000,
              clockEpochId: "android-boot:2",
              source: "ANDROID_BOOT_ELAPSED_REALTIME" as const,
              bootCount: 2,
              hasNativeBootEpoch: true,
            };
          },
        };
        const freshClock = new TrustedClockService({
          store: storeB,
          clockPort: blockingPort,
          accountId: seed.ids.account_id,
        });
        void (async () => {
          const tripBNow = (await storeB.getVisibleTrip(tripBId))!;
          const p = freshClock.evaluateTripEffectiveState(tripBNow);
          (globalThis as Record<string, unknown>).__b4f6Seam1Promise = p;
        })();
      });
      await reachedSampleSeam;
      await storeB.lockRevokedScopes([
        {
          control_seq: 2,
          control_cursor: "201:2",
          scope_id: scopeB,
          scope_version: 2,
          key_epoch: 2,
          status: "REVOKED",
          occurred_at: "2026-06-02T00:02:00Z",
        },
      ]);
      await storeB.applyPullBatch({
        entitlementEvents: [
          {
            control_seq: 2,
            control_cursor: "201:2",
            scope_id: scopeB,
            scope_version: 2,
            key_epoch: 2,
            status: "REVOKED",
            occurred_at: "2026-06-02T00:02:00Z",
          },
        ],
        nextControlCursor: "201:2",
        changes: [],
        nextCursor: seed.initial_snapshot.snapshot_cursor,
      });
      releaseMidSample();
      const seam1Promise = (globalThis as Record<string, unknown>).__b4f6Seam1Promise as Promise<unknown>;
      delete (globalThis as Record<string, unknown>).__b4f6Seam1Promise;
      await expect(seam1Promise).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      const countScopeB = await dbB.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM trip_clock_progressions WHERE scope_id = ?",
        scopeB
      );
      expect(countScopeB?.cnt).toBe(0);
    } finally {
      await dbB.closeAsync();
      cleanupTempDir(dirB);
    }
  });

  // -------------------------------------------------------------------------
  // B4-F7: Stale Clock Basis Invalidation Across Save, No-Save & Terminal Paths
  // -------------------------------------------------------------------------
  it("B4-F7: evaluateTripEffectiveState consumes STALE_TRIP_BASIS and verifies live source basis across save, no-save, terminal, boundary-replacement, and rapid-churn paths", async () => {
    const seed = runRealBackendScenario({
      scenario: "tokyo_rich_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const tripId = seed.ids.trip_id;
    const scopeId = tripScopeId(tripId);
    const baseTripDto = seed.initial_snapshot.items[0]!;
    // Trip starts 2026-06-01T00:00:00Z -> evaluating at 2026-05-31T12:00:00Z is strictly inside
    // the lawful 24-hour early-activation window (canManualActivateOffline === true when PLANNING!).
    const INSIDE_WINDOW_ISO = "2026-05-31T12:00:00Z";
    const INSIDE_WINDOW_MS = Date.parse(INSIDE_WINDOW_ISO);

    // 1. Valid unchanged-source control: PLANNING within 24h window -> canManualActivateOffline=true
    const { dir: dirCtrl, db: dbCtrl, store: storeCtrl } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot
    );
    try {
      const clockCtrl = new TrustedClockService({
        store: storeCtrl,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 1_000,
          initialEpochId: "android-boot:70",
        }),
        accountId: seed.ids.account_id,
      });
      await clockCtrl.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      const trip = (await storeCtrl.getVisibleTrip(tripId))!;
      const resCtrl = await clockCtrl.evaluateTripEffectiveState(trip);
      expect(resCtrl.storedTripState).toBe("PLANNING");
      expect(resCtrl.effectiveTripState).toBe("PLANNING");
      expect(resCtrl.canManualActivateOffline).toBe(true);
      expect(resCtrl.manualActivateBlockedReason).toBeNull();
      expect((await storeCtrl.getTripClockProgression(tripId))?.basisTripVersion).toBe(trip.version);
    } finally {
      await dbCtrl.closeAsync();
      cleanupTempDir(dirCtrl);
    }

    // 2. Reviewer exact counterexample (save path): pause PLANNING read right after
    // getTripClockProgression, replace live trip with CANCELLED + version+1 -> 0 progression rows,
    // returns CANCELLED with canManualActivateOffline=false!
    const { dir: dirCancel, db: dbCancel, store: storeCancel } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot
    );
    try {
      const clockCancel = new TrustedClockService({
        store: storeCancel,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 2_000,
          initialEpochId: "android-boot:71",
        }),
        accountId: seed.ids.account_id,
      });
      await clockCancel.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      const capturedPlanning = (await storeCancel.getVisibleTrip(tripId))!;
      expect(capturedPlanning.status).toBe("PLANNING");

      let releaseAfterCancel!: () => void;
      const origGetProg = storeCancel.getTripClockProgression.bind(storeCancel);
      const reachedSeam = new Promise<void>((resolve) => {
        storeCancel.getTripClockProgression = async (id, tx) => {
          const out = await origGetProg(id, tx);
          storeCancel.getTripClockProgression = origGetProg;
          resolve();
          await new Promise<void>((r) => {
            releaseAfterCancel = r;
          });
          return out;
        };
      });

      const inFlight = clockCancel.evaluateTripEffectiveState(capturedPlanning);
      await reachedSeam;

      await storeCancel.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 701,
            cursor: "v3:701:701",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: baseTripDto.version + 1,
            origin_operation_id: "remote-cancel-op",
            occurred_at: INSIDE_WINDOW_ISO,
            payload: {
              ...baseTripDto,
              status: "CANCELLED",
              version: baseTripDto.version + 1,
            },
          },
        ],
        nextCursor: "v3:701:701",
      });

      releaseAfterCancel();
      const resAfterCancel = await inFlight;
      expect(resAfterCancel.storedTripState).toBe("CANCELLED");
      expect(resAfterCancel.effectiveTripState).toBe("CANCELLED");
      expect(resAfterCancel.canManualActivateOffline).toBe(false);
      expect(resAfterCancel.manualActivateBlockedReason).toBe("INVALID_STATE_TRANSITION");
      const progCount = await dbCancel.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM trip_clock_progressions WHERE trip_id = ?",
        tripId
      );
      expect(progCount?.cnt).toBe(0);
    } finally {
      await dbCancel.closeAsync();
      cleanupTempDir(dirCancel);
    }

    // 3. No-save path interleaving: matching progression already exists (save skipped), trip flips
    // to COMPLETED mid-read -> live basis check detects drift, reloads COMPLETED, blocks Start!
    const { dir: dirNoSave, db: dbNoSave, store: storeNoSave } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot
    );
    try {
      const clockNoSave = new TrustedClockService({
        store: storeNoSave,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 3_000,
          initialEpochId: "android-boot:72",
        }),
        accountId: seed.ids.account_id,
      });
      await clockNoSave.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      const planningTrip = (await storeNoSave.getVisibleTrip(tripId))!;
      // Prime progression so the second read takes the NO-SAVE path!
      const primed = await clockNoSave.evaluateTripEffectiveState(planningTrip);
      expect(primed.canManualActivateOffline).toBe(true);

      let releaseAfterComplete!: () => void;
      const origGetProg = storeNoSave.getTripClockProgression.bind(storeNoSave);
      const reachedNoSaveSeam = new Promise<void>((resolve) => {
        storeNoSave.getTripClockProgression = async (id, tx) => {
          const out = await origGetProg(id, tx);
          storeNoSave.getTripClockProgression = origGetProg;
          resolve();
          await new Promise<void>((r) => {
            releaseAfterComplete = r;
          });
          return out;
        };
      });

      const inFlightNoSave = clockNoSave.evaluateTripEffectiveState(planningTrip);
      await reachedNoSaveSeam;

      await storeNoSave.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 702,
            cursor: "v3:702:702",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: baseTripDto.version + 1,
            origin_operation_id: "remote-complete-op",
            occurred_at: INSIDE_WINDOW_ISO,
            payload: {
              ...baseTripDto,
              status: "COMPLETED",
              version: baseTripDto.version + 1,
            },
          },
        ],
        nextCursor: "v3:702:702",
      });

      releaseAfterComplete();
      const resNoSave = await inFlightNoSave;
      expect(resNoSave.storedTripState).toBe("COMPLETED");
      expect(resNoSave.effectiveTripState).toBe("COMPLETED");
      expect(resNoSave.canManualActivateOffline).toBe(false);
      expect(resNoSave.manualActivateBlockedReason).toBe("INVALID_STATE_TRANSITION");
    } finally {
      await dbNoSave.closeAsync();
      cleanupTempDir(dirNoSave);
    }

    // 4. Boundary/version replacement & terminal->restored re-evaluation + rapid-churn fail-closed
    const { dir: dirBound, db: dbBound, store: storeBound } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot
    );
    try {
      const clockBound = new TrustedClockService({
        store: storeBound,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 4_000,
          initialEpochId: "android-boot:73",
        }),
        accountId: seed.ids.account_id,
      });
      await clockBound.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      const planningTrip = (await storeBound.getVisibleTrip(tripId))!;

      // 4a. Terminal early-return path detects stale ARCHIVED capture when live trip is PLANNING!
      const staleArchivedCapture = { ...planningTrip, status: "ARCHIVED" as const };
      const resFromTerminal = await clockBound.evaluateTripEffectiveState(staleArchivedCapture);
      expect(resFromTerminal.storedTripState).toBe("PLANNING");
      expect(resFromTerminal.canManualActivateOffline).toBe(true);

      // 4b. Interleaved boundary postponement (start_at_utc moved +10 days at version+1) ->
      // consumes STALE_TRIP_BASIS, reloads fresh boundaries, blocks Start (ACTIVATION_WINDOW_NOT_OPEN),
      // and persists progression at the NEW version!
      let releaseAfterPostpone!: () => void;
      const origGetProg = storeBound.getTripClockProgression.bind(storeBound);
      const reachedPostponeSeam = new Promise<void>((resolve) => {
        storeBound.getTripClockProgression = async (id, tx) => {
          const out = await origGetProg(id, tx);
          storeBound.getTripClockProgression = origGetProg;
          resolve();
          await new Promise<void>((r) => {
            releaseAfterPostpone = r;
          });
          return out;
        };
      });
      const inFlightPostpone = clockBound.evaluateTripEffectiveState(planningTrip);
      await reachedPostponeSeam;

      await storeBound.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 703,
            cursor: "v3:703:703",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: baseTripDto.version + 1,
            origin_operation_id: "remote-postpone-op",
            occurred_at: INSIDE_WINDOW_ISO,
            payload: {
              ...baseTripDto,
              status: "PLANNING",
              start_at_utc: "2026-06-11T00:00:00Z",
              end_at_utc: "2026-06-15T14:00:00Z",
              version: baseTripDto.version + 1,
            },
          },
        ],
        nextCursor: "v3:703:703",
      });
      releaseAfterPostpone();
      const resPostponed = await inFlightPostpone;
      expect(resPostponed.storedTripState).toBe("PLANNING");
      expect(resPostponed.effectiveTripState).toBe("PLANNING");
      expect(resPostponed.canManualActivateOffline).toBe(false);
      expect(resPostponed.manualActivateBlockedReason).toBe("ACTIVATION_WINDOW_NOT_OPEN");
      expect((await storeBound.getTripClockProgression(tripId))?.basisTripVersion).toBe(
        baseTripDto.version + 1
      );

      // 4c. Continuous concurrent mutation exceeding bounded reload attempts fails closed with
      // StaleTripBasisError instead of ever returning obsolete state!
      const origGetVisible = storeBound.getVisibleTrip.bind(storeBound);
      let churnCounter = 100;
      storeBound.getVisibleTrip = async (id, tx) => {
        const live = await origGetVisible(id, tx);
        if (!live) {
          return live;
        }
        churnCounter += 1;
        return { ...live, version: churnCounter };
      };
      try {
        const latestTrip = (await origGetVisible(tripId))!;
        await expect(
          clockBound.evaluateTripEffectiveState(latestTrip)
        ).rejects.toBeInstanceOf(StaleTripBasisError);
      } finally {
        storeBound.getVisibleTrip = origGetVisible;
      }
    } finally {
      await dbBound.closeAsync();
      cleanupTempDir(dirBound);
    }
  });

  it("B4-F7 (Today projection & provider wrapper): binds Today lifecycle state, active leg, and timezone defaults to one verified basis across post-evaluation cancellation, completion, boundary postponement, provider reload, and unchanged-source controls", async () => {
    const seed = runRealBackendScenario({
      scenario: "tokyo_rich_execution",
      tzdbVersion: "iana-2026f",
      nowUtc: NOW_ISO,
    });
    const tripId = seed.ids.trip_id;
    const scopeId = tripScopeId(tripId);
    const baseTripDto = seed.initial_snapshot.items[0]!;
    const INSIDE_WINDOW_ISO = "2026-05-31T12:00:00Z";
    const INSIDE_WINDOW_MS = Date.parse(INSIDE_WINDOW_ISO);
    const DAY2_ACTIVE_ISO = "2026-06-02T00:00:00Z";
    const DAY2_ACTIVE_MS = Date.parse(DAY2_ACTIVE_ISO);

    // 1. Reviewer exact counterexample on buildLocalTodayProjection:
    // Let evaluateTripEffectiveState finish cleanly (PLANNING v2), hold continuation BEFORE Today's
    // post-evaluation getVisibleTrip, pull CANCELLED v3 -> Today MUST reload and return CANCELLED v3!
    const { dir: dirC, db: dbC, store: storeC } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot
    );
    try {
      const clockC = new TrustedClockService({
        store: storeC,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 10_000,
          initialEpochId: "android-boot:80",
        }),
        accountId: seed.ids.account_id,
      });
      await clockC.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      const tripV2 = (await storeC.getVisibleTrip(tripId))!;
      const plan = await storeC.getTripPlanForTrip(tripId);
      const schedItems = (await storeC.listScheduleItemsForTrip(tripId)).data!;

      let releaseAfterInnerEval!: () => void;
      const origEval = clockC.evaluateTripEffectiveState.bind(clockC);
      const reachedPostEvalSeam = new Promise<void>((resolve) => {
        clockC.evaluateTripEffectiveState = async (t, opts) => {
          const out = await origEval(t, opts);
          clockC.evaluateTripEffectiveState = origEval;
          resolve();
          await new Promise<void>((r) => {
            releaseAfterInnerEval = r;
          });
          return out;
        };
      });

      const inFlightToday = clockC.buildLocalTodayProjection({
        trip: tripV2,
        plan,
        scheduleItems: schedItems,
      });
      await reachedPostEvalSeam;

      await storeC.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 801,
            cursor: "v3:801:801",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: baseTripDto.version + 1,
            origin_operation_id: "remote-today-cancel",
            occurred_at: INSIDE_WINDOW_ISO,
            payload: {
              ...baseTripDto,
              status: "CANCELLED",
              version: baseTripDto.version + 1,
            },
          },
        ],
        nextCursor: "v3:801:801",
      });

      releaseAfterInnerEval();
      const todayAfterCancel = await inFlightToday;
      expect(todayAfterCancel.storedTripState).toBe("CANCELLED");
      expect(todayAfterCancel.effectiveTripState).toBe("CANCELLED");
      expect(todayAfterCancel.basis.status).toBe("CANCELLED");
      expect(todayAfterCancel.basis.version).toBe(baseTripDto.version + 1);
      // Zero illegal sync commands queued on read!
      expect(await storeC.listAllPendingOperations()).toHaveLength(0);
    } finally {
      await dbC.closeAsync();
      cleanupTempDir(dirC);
    }

    // 2. Post-evaluation COMPLETED transition on buildLocalTodayProjection
    const { dir: dirComp, db: dbComp, store: storeComp } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot
    );
    try {
      const clockComp = new TrustedClockService({
        store: storeComp,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 11_000,
          initialEpochId: "android-boot:81",
        }),
        accountId: seed.ids.account_id,
      });
      await clockComp.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      const tripV2 = (await storeComp.getVisibleTrip(tripId))!;
      const plan = await storeComp.getTripPlanForTrip(tripId);
      const schedItems = (await storeComp.listScheduleItemsForTrip(tripId)).data!;

      let releaseAfterEvalComp!: () => void;
      const origEval = clockComp.evaluateTripEffectiveState.bind(clockComp);
      const reachedSeam = new Promise<void>((resolve) => {
        clockComp.evaluateTripEffectiveState = async (t, opts) => {
          const out = await origEval(t, opts);
          clockComp.evaluateTripEffectiveState = origEval;
          resolve();
          await new Promise<void>((r) => {
            releaseAfterEvalComp = r;
          });
          return out;
        };
      });

      const inFlight = clockComp.buildLocalTodayProjection({
        trip: tripV2,
        plan,
        scheduleItems: schedItems,
      });
      await reachedSeam;

      await storeComp.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 802,
            cursor: "v3:802:802",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: baseTripDto.version + 1,
            origin_operation_id: "remote-today-complete",
            occurred_at: INSIDE_WINDOW_ISO,
            payload: {
              ...baseTripDto,
              status: "COMPLETED",
              version: baseTripDto.version + 1,
            },
          },
        ],
        nextCursor: "v3:802:802",
      });

      releaseAfterEvalComp();
      const todayAfterComp = await inFlight;
      expect(todayAfterComp.storedTripState).toBe("COMPLETED");
      expect(todayAfterComp.effectiveTripState).toBe("COMPLETED");
      expect(todayAfterComp.basis.version).toBe(baseTripDto.version + 1);
      expect(await storeComp.listAllPendingOperations()).toHaveLength(0);
    } finally {
      await dbComp.closeAsync();
      cleanupTempDir(dirComp);
    }

    // 3. Post-evaluation boundary postponement (ACTIVE -> PLANNING) + timezone update + unchanged control & valid offline progression
    const { dir: dirP, db: dbP, store: storeP } = await openFreshStoreFromSnapshot(
      seed.initial_snapshot
    );
    try {
      let currentWallMs = DAY2_ACTIVE_MS;
      let currentMonoMs = 20_000;
      const clockP = new TrustedClockService({
        store: storeP,
        clockPort: {
          async readSample() {
            return {
              wallClockMs: currentWallMs,
              monotonicMs: currentMonoMs,
              clockEpochId: "android-boot:82",
              source: "ANDROID_BOOT_ELAPSED_REALTIME" as const,
              bootCount: 82,
              hasNativeBootEpoch: true,
            };
          },
        },
        accountId: seed.ids.account_id,
      });
      await clockP.recordAuthoritativeServerTime({
        serverTimeUtc: DAY2_ACTIVE_ISO,
        source: "SYNC_CHANGES",
      });

      // 3a. Unchanged-source control: PLANNING trip past start_at_utc evaluates to ACTIVE and preserves
      // monotonic offline progression even if device wall clock is tampered backward!
      const unchangedToday = await loadConsistentTripTodayProjection({
        store: storeP,
        clockService: clockP,
        tripId,
      });
      expect(unchangedToday.availability).toBe("READY");
      expect(unchangedToday.data?.storedTripState).toBe("PLANNING");
      expect(unchangedToday.data?.effectiveTripState).toBe("ACTIVE");
      expect(unchangedToday.data?.basis.version).toBe(baseTripDto.version);
      expect(unchangedToday.data?.activeLegKey).toBe("leg-tokyo");

      // Backward wall tampering while anchored stays ACTIVE
      currentWallMs = INSIDE_WINDOW_MS;
      currentMonoMs = 25_000;
      const tamperedControl = await loadConsistentTripTodayProjection({
        store: storeP,
        clockService: clockP,
        tripId,
      });
      expect(tamperedControl.availability).toBe("READY");
      expect(tamperedControl.data?.effectiveTripState).toBe("ACTIVE");

      // 3b. Boundary postponement AFTER inner evaluator finishes (ACTIVE v2 -> postponed PLANNING v3)
      const tripV2 = (await storeP.getVisibleTrip(tripId))!;
      const plan = await storeP.getTripPlanForTrip(tripId);
      const schedItems = (await storeP.listScheduleItemsForTrip(tripId)).data!;

      let releasePostpone!: () => void;
      const origEval = clockP.evaluateTripEffectiveState.bind(clockP);
      const reachedPostpone = new Promise<void>((resolve) => {
        clockP.evaluateTripEffectiveState = async (t, opts) => {
          const out = await origEval(t, opts);
          clockP.evaluateTripEffectiveState = origEval;
          resolve();
          await new Promise<void>((r) => {
            releasePostpone = r;
          });
          return out;
        };
      });

      const inFlightPostpone = clockP.buildLocalTodayProjection({
        trip: tripV2,
        plan,
        scheduleItems: schedItems,
      });
      await reachedPostpone;

      await storeP.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 803,
            cursor: "v3:803:803",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: baseTripDto.version + 1,
            origin_operation_id: "remote-today-postpone",
            occurred_at: DAY2_ACTIVE_ISO,
            payload: {
              ...baseTripDto,
              status: "PLANNING",
              start_at_utc: "2026-06-06T00:00:00Z",
              end_at_utc: "2026-06-10T14:00:00Z",
              start_timezone: "Europe/Paris",
              version: baseTripDto.version + 1,
            },
          },
        ],
        nextCursor: "v3:803:803",
      });

      releasePostpone();
      const todayPostponed = await inFlightPostpone;
      expect(todayPostponed.storedTripState).toBe("PLANNING");
      expect(todayPostponed.effectiveTripState).toBe("PLANNING");
      expect(todayPostponed.basis.version).toBe(baseTripDto.version + 1);
      expect(todayPostponed.basis.startAtUtc).toBe("2026-06-06T00:00:00Z");
      expect(todayPostponed.basis.startTimezone).toBe("Europe/Paris");
      const progAfterPostpone = await storeP.getTripClockProgression(tripId);
      expect(progAfterPostpone?.basisTripVersion).toBe(baseTripDto.version + 1);
      expect(progAfterPostpone?.highestEffectiveState).toBe("PLANNING");

      // 4. Provider wrapper (loadConsistentTripTodayProjection) post-projection basis drift,
      // session detach fail-closed, and continuous churn StaleTripBasisError!
      let releaseProviderSeam!: () => void;
      const origBuild = clockP.buildLocalTodayProjection.bind(clockP);
      const reachedProviderSeam = new Promise<void>((resolve) => {
        clockP.buildLocalTodayProjection = async (p) => {
          const out = await origBuild(p);
          clockP.buildLocalTodayProjection = origBuild;
          resolve();
          await new Promise<void>((r) => {
            releaseProviderSeam = r;
          });
          return out;
        };
      });

      const inFlightProvider = loadConsistentTripTodayProjection({
        store: storeP,
        clockService: clockP,
        tripId,
      });
      await reachedProviderSeam;

      await storeP.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: seed.initial_snapshot.latest_control_cursor,
        changes: [
          {
            change_seq: 804,
            cursor: "v3:804:804",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: baseTripDto.version + 2,
            origin_operation_id: "remote-provider-cancel",
            occurred_at: DAY2_ACTIVE_ISO,
            payload: {
              ...baseTripDto,
              status: "CANCELLED",
              version: baseTripDto.version + 2,
            },
          },
        ],
        nextCursor: "v3:804:804",
      });

      releaseProviderSeam();
      const providerRes = await inFlightProvider;
      expect(providerRes.availability).toBe("READY");
      expect(providerRes.data?.storedTripState).toBe("CANCELLED");
      expect(providerRes.data?.effectiveTripState).toBe("CANCELLED");
      expect(providerRes.data?.basis.version).toBe(baseTripDto.version + 2);

      // Session detach fails closed with ScopeAccessRevokedError
      await expect(
        loadConsistentTripTodayProjection({
          store: storeP,
          clockService: clockP,
          tripId,
          isSessionAttached: () => false,
        })
      ).rejects.toBeInstanceOf(ScopeAccessRevokedError);

      // Continuous churn on buildLocalTodayProjection fails closed with StaleTripBasisError
      const origGetVisible = storeP.getVisibleTrip.bind(storeP);
      let churnVer = 500;
      storeP.getVisibleTrip = async (id, tx) => {
        const live = await origGetVisible(id, tx);
        if (!live) {
          return live;
        }
        churnVer += 1;
        return { ...live, version: churnVer };
      };
      try {
        await expect(
          loadConsistentTripTodayProjection({
            store: storeP,
            clockService: clockP,
            tripId,
          })
        ).rejects.toBeInstanceOf(StaleTripBasisError);
      } finally {
        storeP.getVisibleTrip = origGetVisible;
      }
      expect(await storeP.listAllPendingOperations()).toHaveLength(0);
    } finally {
      await dbP.closeAsync();
      cleanupTempDir(dirP);
    }
  });

  // -------------------------------------------------------------------------
  // B4-F8: Post-Final-Await Session Attachment / Disposal / DB-Closure Guards
  // -------------------------------------------------------------------------
  let sharedB4F8Seed: ReturnType<typeof runRealBackendScenario> | null = null;
  const getB4F8Seed = () => {
    if (!sharedB4F8Seed) {
      sharedB4F8Seed = runRealBackendScenario({
        scenario: "tokyo_rich_execution",
        tzdbVersion: "iana-2026f",
        nowUtc: NOW_ISO,
      });
    }
    return sharedB4F8Seed;
  };

  it("B4-F8 (Today projection loader): fails closed with ScopeAccessRevokedError on detach, clock disposal, and DB closure during final trip/scope reads, while unchanged-session control returns READY", async () => {
    const seed = getB4F8Seed();
    const tripId = seed.ids.trip_id;
    const baseTripDto = seed.initial_snapshot.items[0]!;
    const INSIDE_WINDOW_ISO = "2026-05-31T12:00:00Z";
    const INSIDE_WINDOW_MS = Date.parse(INSIDE_WINDOW_ISO);

    const openAnchoredFixture = async (epochSuffix: number) => {
      const fixture = await openFreshStoreFromSnapshot(seed.initial_snapshot);
      const clock = new TrustedClockService({
        store: fixture.store,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 10_000 + epochSuffix * 1_000,
          initialEpochId: `android-boot:${90 + epochSuffix}`,
        }),
        accountId: seed.ids.account_id,
      });
      await clock.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      return { ...fixture, clock };
    };

    // 1. Unchanged-session READY control + attachment-only flip (clock live, DB open) during final isScopeAccessible
    {
      const { dir, db, store, clock } = await openAnchoredFixture(1);
      try {
        const todayControl = await loadConsistentTripTodayProjection({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => true,
        });
        expect(todayControl.availability).toBe("READY");
        expect(todayControl.data?.storedTripState).toBe("PLANNING");
        expect(todayControl.data?.basis.version).toBe(baseTripDto.version);
        expect(todayControl.data?.orderedItems.length).toBeGreaterThan(0);

        let attachedToday = true;
        let afterProj = false;
        let releaseTodayAttach!: () => void;
        const origBuild = clock.buildLocalTodayProjection.bind(clock);
        const origScopeToday = store.isScopeAccessible.bind(store);
        clock.buildLocalTodayProjection = async (p) => {
          const res = await origBuild(p);
          afterProj = true;
          return res;
        };
        const hitTodayScope = new Promise<void>((resolve) => {
          store.isScopeAccessible = async (sid) => {
            const ok = await origScopeToday(sid);
            if (afterProj) {
              store.isScopeAccessible = origScopeToday;
              resolve();
              await new Promise<void>((r) => {
                releaseTodayAttach = r;
              });
            }
            return ok;
          };
        });
        const pendingTodayAttach = loadConsistentTripTodayProjection({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => attachedToday,
        });
        await hitTodayScope;
        attachedToday = false;
        releaseTodayAttach();
        await expect(pendingTodayAttach).rejects.toBeInstanceOf(ScopeAccessRevokedError);
        clock.buildLocalTodayProjection = origBuild;
        expect(await store.listAllPendingOperations()).toHaveLength(0);
      } finally {
        await db.closeAsync();
        cleanupTempDir(dir);
      }
    }

    // 2. Exact reviewer counterexample: Today loader final isScopeAccessible AFTER real SQLite
    // read returns true, followed by attached=false + clock.dispose() + actual await db.closeAsync()
    {
      const { dir, db, store, clock } = await openAnchoredFixture(2);
      let dbClosed = false;
      try {
        let attached = true;
        let afterProjection = false;
        let releaseFinalScope!: () => void;
        const origBuild = clock.buildLocalTodayProjection.bind(clock);
        const origScope = store.isScopeAccessible.bind(store);
        clock.buildLocalTodayProjection = async (p) => {
          const out = await origBuild(p);
          afterProjection = true;
          return out;
        };
        const hitFinalScope = new Promise<void>((resolve) => {
          store.isScopeAccessible = async (sid) => {
            const realResult = await origScope(sid);
            if (afterProjection) {
              expect(realResult).toBe(true);
              store.isScopeAccessible = origScope;
              resolve();
              await new Promise<void>((r) => {
                releaseFinalScope = r;
              });
            }
            return realResult;
          };
        });

        const inFlight = loadConsistentTripTodayProjection({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => attached,
        });
        await hitFinalScope;

        attached = false;
        clock.dispose();
        await db.closeAsync();
        dbClosed = true;

        releaseFinalScope();
        await expect(inFlight).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      } finally {
        if (!dbClosed) {
          await db.closeAsync();
        }
        cleanupTempDir(dir);
      }
    }

    // 3. Today loader final getVisibleTrip AFTER real SQLite read returns live trip, followed by
    // attached=false + clock.dispose() + actual await db.closeAsync()
    {
      const { dir, db, store, clock } = await openAnchoredFixture(3);
      let dbClosed = false;
      try {
        let attached = true;
        let afterProjection = false;
        let releaseFinalTrip!: () => void;
        const origBuild = clock.buildLocalTodayProjection.bind(clock);
        const origGetTrip = store.getVisibleTrip.bind(store);
        clock.buildLocalTodayProjection = async (p) => {
          const out = await origBuild(p);
          afterProjection = true;
          return out;
        };
        const hitFinalTrip = new Promise<void>((resolve) => {
          store.getVisibleTrip = async (id, tx) => {
            const realTrip = await origGetTrip(id, tx);
            if (afterProjection) {
              expect(realTrip?.id).toBe(tripId);
              store.getVisibleTrip = origGetTrip;
              resolve();
              await new Promise<void>((r) => {
                releaseFinalTrip = r;
              });
            }
            return realTrip;
          };
        });

        const inFlight = loadConsistentTripTodayProjection({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => attached,
        });
        await hitFinalTrip;

        attached = false;
        clock.dispose();
        await db.closeAsync();
        dbClosed = true;

        releaseFinalTrip();
        await expect(inFlight).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      } finally {
        if (!dbClosed) {
          await db.closeAsync();
        }
        cleanupTempDir(dir);
      }
    }

    // 4. Today loader DB already closed BEFORE final isScopeAccessible executes (opposite race order)
    {
      const { dir, db, store, clock } = await openAnchoredFixture(4);
      let dbClosed = false;
      try {
        let attached = true;
        let afterProjection = false;
        let releaseBeforeScope!: () => void;
        const origBuild = clock.buildLocalTodayProjection.bind(clock);
        const origScope = store.isScopeAccessible.bind(store);
        clock.buildLocalTodayProjection = async (p) => {
          const out = await origBuild(p);
          afterProjection = true;
          return out;
        };
        const hitBeforeScope = new Promise<void>((resolve) => {
          store.isScopeAccessible = async (sid) => {
            if (afterProjection) {
              store.isScopeAccessible = origScope;
              resolve();
              await new Promise<void>((r) => {
                releaseBeforeScope = r;
              });
            }
            return origScope(sid);
          };
        });

        const inFlight = loadConsistentTripTodayProjection({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => attached,
        });
        await hitBeforeScope;

        attached = false;
        clock.dispose();
        await db.closeAsync();
        dbClosed = true;

        releaseBeforeScope();
        await expect(inFlight).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      } finally {
        if (!dbClosed) {
          await db.closeAsync();
        }
        cleanupTempDir(dir);
      }
    }
  });

  it("B4-F8 (Effective-state loader & TrustedClockService): fails closed with ScopeAccessRevokedError on detach, clock disposal, and DB closure during final trip/scope reads, while preserving F7 reload and unchanged-session control", async () => {
    const seed = getB4F8Seed();
    const tripId = seed.ids.trip_id;
    const scopeId = tripScopeId(tripId);
    const baseTripDto = seed.initial_snapshot.items[0]!;
    const INSIDE_WINDOW_ISO = "2026-05-31T12:00:00Z";
    const INSIDE_WINDOW_MS = Date.parse(INSIDE_WINDOW_ISO);

    const openAnchoredFixture = async (epochSuffix: number) => {
      const fixture = await openFreshStoreFromSnapshot(seed.initial_snapshot);
      const clock = new TrustedClockService({
        store: fixture.store,
        clockPort: makeSimulatedClockPort({
          initialWallClockMs: INSIDE_WINDOW_MS,
          initialMonotonicMs: 20_000 + epochSuffix * 1_000,
          initialEpochId: `android-boot:${100 + epochSuffix}`,
        }),
        accountId: seed.ids.account_id,
      });
      await clock.recordAuthoritativeServerTime({
        serverTimeUtc: INSIDE_WINDOW_ISO,
        source: "SYNC_CHANGES",
      });
      return { ...fixture, clock };
    };

    // 1. Unchanged-session control, attachment-only flip, and F7 reload on loadConsistentTripEffectiveState
    {
      const { dir, db, store, clock } = await openAnchoredFixture(1);
      try {
        const effControl = await loadConsistentTripEffectiveState({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => true,
        });
        expect(effControl.storedTripState).toBe("PLANNING");
        expect(effControl.effectiveTripState).toBe("PLANNING");
        expect(effControl.canManualActivateOffline).toBe(true);
        expect(effControl.basis.version).toBe(baseTripDto.version);

        let attachedEff = true;
        let afterEval = false;
        let releaseEffAttach!: () => void;
        const origEval = clock.evaluateTripEffectiveState.bind(clock);
        const origScopeEff = store.isScopeAccessible.bind(store);
        clock.evaluateTripEffectiveState = async (t, opts) => {
          const res = await origEval(t, opts);
          afterEval = true;
          return res;
        };
        const hitEffScope = new Promise<void>((resolve) => {
          store.isScopeAccessible = async (sid) => {
            const ok = await origScopeEff(sid);
            if (afterEval) {
              store.isScopeAccessible = origScopeEff;
              resolve();
              await new Promise<void>((r) => {
                releaseEffAttach = r;
              });
            }
            return ok;
          };
        });
        const pendingEffAttach = loadConsistentTripEffectiveState({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => attachedEff,
        });
        await hitEffScope;
        attachedEff = false;
        releaseEffAttach();
        await expect(pendingEffAttach).rejects.toBeInstanceOf(ScopeAccessRevokedError);
        clock.evaluateTripEffectiveState = origEval;

        // Post-evaluation source replacement reload on loadConsistentTripEffectiveState (F7 preserved)
        let releaseEffReload!: () => void;
        const hitEffReload = new Promise<void>((resolve) => {
          clock.evaluateTripEffectiveState = async (t, opts) => {
            const res = await origEval(t, opts);
            clock.evaluateTripEffectiveState = origEval;
            resolve();
            await new Promise<void>((r) => {
              releaseEffReload = r;
            });
            return res;
          };
        });
        const pendingEffReload = loadConsistentTripEffectiveState({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => true,
        });
        await hitEffReload;
        await store.applyPullBatch({
          entitlementEvents: [],
          nextControlCursor: seed.initial_snapshot.latest_control_cursor,
          changes: [
            {
              change_seq: 901,
              cursor: "v3:901:901",
              scope_id: scopeId,
              entity_type: "trip",
              entity_id: tripId,
              change_type: "UPSERT",
              entity_version: baseTripDto.version + 1,
              origin_operation_id: "remote-eff-loader-cancel",
              occurred_at: INSIDE_WINDOW_ISO,
              payload: {
                ...baseTripDto,
                status: "CANCELLED",
                version: baseTripDto.version + 1,
              },
            },
          ],
          nextCursor: "v3:901:901",
        });
        releaseEffReload();
        const reloadedEff = await pendingEffReload;
        expect(reloadedEff.storedTripState).toBe("CANCELLED");
        expect(reloadedEff.effectiveTripState).toBe("CANCELLED");
        expect(reloadedEff.canManualActivateOffline).toBe(false);
        expect(reloadedEff.basis.version).toBe(baseTripDto.version + 1);
        expect(await store.listAllPendingOperations()).toHaveLength(0);
      } finally {
        await db.closeAsync();
        cleanupTempDir(dir);
      }
    }

    // 2. Effective-state loader final isScopeAccessible AFTER real SQLite read returns true,
    // followed by attached=false + clock.dispose() + actual await db.closeAsync()
    {
      const { dir, db, store, clock } = await openAnchoredFixture(2);
      let dbClosed = false;
      try {
        let attached = true;
        let afterEval = false;
        let releaseFinalScope!: () => void;
        const origEval = clock.evaluateTripEffectiveState.bind(clock);
        const origScope = store.isScopeAccessible.bind(store);
        clock.evaluateTripEffectiveState = async (t, opts) => {
          const out = await origEval(t, opts);
          afterEval = true;
          return out;
        };
        const hitFinalScope = new Promise<void>((resolve) => {
          store.isScopeAccessible = async (sid) => {
            const realResult = await origScope(sid);
            if (afterEval) {
              expect(realResult).toBe(true);
              store.isScopeAccessible = origScope;
              resolve();
              await new Promise<void>((r) => {
                releaseFinalScope = r;
              });
            }
            return realResult;
          };
        });

        const inFlight = loadConsistentTripEffectiveState({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => attached,
        });
        await hitFinalScope;

        attached = false;
        clock.dispose();
        await db.closeAsync();
        dbClosed = true;

        releaseFinalScope();
        await expect(inFlight).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      } finally {
        if (!dbClosed) {
          await db.closeAsync();
        }
        cleanupTempDir(dir);
      }
    }

    // 3. Effective-state loader final getVisibleTrip AFTER real SQLite read returns live trip,
    // followed by attached=false + clock.dispose() + actual await db.closeAsync()
    {
      const { dir, db, store, clock } = await openAnchoredFixture(3);
      let dbClosed = false;
      try {
        let attached = true;
        let afterEval = false;
        let releaseFinalTrip!: () => void;
        const origEval = clock.evaluateTripEffectiveState.bind(clock);
        const origGetTrip = store.getVisibleTrip.bind(store);
        clock.evaluateTripEffectiveState = async (t, opts) => {
          const out = await origEval(t, opts);
          afterEval = true;
          return out;
        };
        const hitFinalTrip = new Promise<void>((resolve) => {
          store.getVisibleTrip = async (id, tx) => {
            const realTrip = await origGetTrip(id, tx);
            if (afterEval) {
              expect(realTrip?.id).toBe(tripId);
              store.getVisibleTrip = origGetTrip;
              resolve();
              await new Promise<void>((r) => {
                releaseFinalTrip = r;
              });
            }
            return realTrip;
          };
        });

        const inFlight = loadConsistentTripEffectiveState({
          store,
          clockService: clock,
          tripId,
          isSessionAttached: () => attached,
        });
        await hitFinalTrip;

        attached = false;
        clock.dispose();
        await db.closeAsync();
        dbClosed = true;

        releaseFinalTrip();
        await expect(inFlight).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      } finally {
        if (!dbClosed) {
          await db.closeAsync();
        }
        cleanupTempDir(dir);
      }
    }

    // 4. Direct TrustedClockService.evaluateTripEffectiveState & buildLocalTodayProjection
    // disposal AFTER their own final isScopeAccessible SQLite read returned true
    {
      const { dir, db, store, clock } = await openAnchoredFixture(4);
      let dbClosed = false;
      try {
        const trip = (await store.getVisibleTrip(tripId))!;
        let sawFinalLiveTrip = false;
        let releaseDirectEval!: () => void;
        const origGetTrip = store.getVisibleTrip.bind(store);
        const origScope = store.isScopeAccessible.bind(store);
        store.getVisibleTrip = async (id, tx) => {
          const res = await origGetTrip(id, tx);
          sawFinalLiveTrip = true;
          return res;
        };
        const hitDirectEvalScope = new Promise<void>((resolve) => {
          store.isScopeAccessible = async (sid) => {
            const ok = await origScope(sid);
            if (sawFinalLiveTrip) {
              store.isScopeAccessible = origScope;
              resolve();
              await new Promise<void>((r) => {
                releaseDirectEval = r;
              });
            }
            return ok;
          };
        });
        const inFlightDirectEval = clock.evaluateTripEffectiveState(trip);
        await hitDirectEvalScope;
        clock.dispose();
        await db.closeAsync();
        dbClosed = true;
        releaseDirectEval();
        await expect(inFlightDirectEval).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      } finally {
        if (!dbClosed) {
          await db.closeAsync();
        }
        cleanupTempDir(dir);
      }
    }

    {
      const { dir, db, store, clock } = await openAnchoredFixture(5);
      let dbClosed = false;
      try {
        const trip = (await store.getVisibleTrip(tripId))!;
        const plan = await store.getTripPlanForTrip(tripId);
        const schedItems = (await store.listScheduleItemsForTrip(tripId)).data!;
        let afterInnerEval = false;
        let releaseDirectToday!: () => void;
        const origEval = clock.evaluateTripEffectiveState.bind(clock);
        const origScope = store.isScopeAccessible.bind(store);
        clock.evaluateTripEffectiveState = async (t, opts) => {
          const res = await origEval(t, opts);
          afterInnerEval = true;
          return res;
        };
        const hitDirectTodayScope = new Promise<void>((resolve) => {
          store.isScopeAccessible = async (sid) => {
            const ok = await origScope(sid);
            if (afterInnerEval) {
              store.isScopeAccessible = origScope;
              resolve();
              await new Promise<void>((r) => {
                releaseDirectToday = r;
              });
            }
            return ok;
          };
        });
        const inFlightDirectToday = clock.buildLocalTodayProjection({
          trip,
          plan,
          scheduleItems: schedItems,
        });
        await hitDirectTodayScope;
        clock.dispose();
        await db.closeAsync();
        dbClosed = true;
        releaseDirectToday();
        await expect(inFlightDirectToday).rejects.toBeInstanceOf(ScopeAccessRevokedError);
      } finally {
        if (!dbClosed) {
          await db.closeAsync();
        }
        cleanupTempDir(dir);
      }
    }
  });
});
