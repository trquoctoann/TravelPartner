/**
 * Encrypted trusted clock anchor, skew detection, boot-epoch recovery, and read-only offline
 * effective trip-state & Today projection service (`R1.2-B4` Stage E).
 *
 * Strictly Hermes-safe (zero `node:*`, zero `Buffer`, zero UI imports).
 * - Samples trusted current server UTC strictly from authenticated `GET /api/v1/sync/changes`
 *   (`server_time`) and checksum-verified `GET /api/v1/sync/snapshot` (`generated_at`).
 *   NEVER accepts replayed `applied_at`, historical entity timestamps, unauthenticated/error
 *   responses, or device wall clock.
 * - Delegates pure boundary transitions to `computeEffectiveTripStateTs` without ever mutating
 *   stored `Trip.status` or queuing sync writes on read.
 * - Enforces exact `> 15m` (`900_000 ms`) skew warning threshold (`== 15m` does NOT warn),
 *   zero cross-epoch monotonic subtraction on reboot/regression, `max(device_wall, last_server_time)`
 *   fallback floor, non-regressing offline per-trip progression keyed by exact source basis, and
 *   authoritative server reconnect correction.
 */

import {
  computeEffectiveTripStateTs,
  type EffectiveTripState,
  formatUtcIsoTs,
  parseStrictUtcIsoTs,
  utcMsToLocalWallPartsTs,
  validateIanaTimezoneTs,
} from "../../domain/time";
import { EARLY_ACTIVATION_WINDOW_HOURS, type ClockTrustSnapshot } from "../sync/offlineExecution";
import type {
  EffectiveProgressionState,
  PersistedClockAnchorRecord,
  SyncStore,
  VisibleEntityOverlay,
  VisibleTripView,
} from "../sync/syncStore";
import type { ClockSampleSource, RuntimeClockPort } from "./nativeClockBridge";

export const CLOCK_SKEW_WARNING_THRESHOLD_MS = 15 * 60 * 1_000; // 900_000 ms (strict > 15m)

export class ScopeAccessRevokedError extends Error {
  readonly code = "SCOPE_ACCESS_REVOKED";

  constructor(message: string) {
    super(`SCOPE_ACCESS_REVOKED: ${message}`);
    this.name = "ScopeAccessRevokedError";
  }
}

export type AuthoritativeServerTimeSource = "SYNC_CHANGES" | "SYNC_SNAPSHOT";
export type ClockSkewDirection = "AHEAD" | "BEHIND" | "IN_SYNC" | "UNKNOWN";

export interface TrustedClockEvaluation {
  readonly accountId: string;
  readonly anchorState: "ANCHORED" | "UNANCHORED_OFFLINE";
  readonly isTrustedNow: boolean;
  readonly effectiveNowUtcIso: string;
  readonly effectiveNowMs: number;
  readonly trustedNowUtcIso: string | null;
  readonly lastServerTimeUtc: string | null;
  readonly deviceWallUtcIso: string;
  readonly clockEpochId: string;
  readonly clockSource: ClockSampleSource;
  readonly hasNativeBootEpoch: boolean;
  readonly deviceClockSkewWarning: boolean;
  readonly backwardSkewWarning: boolean;
  readonly skewMs: number | null;
  readonly skewDirection: ClockSkewDirection;
  readonly unverifiedClockReason: "UNVERIFIED_OFFLINE_CLOCK" | null;
}

export interface OfflineEffectiveTripStateResult {
  readonly tripId: string;
  readonly storedTripState: string;
  readonly effectiveTripState: string;
  readonly evaluatedAtUtc: string;
  readonly clock: TrustedClockEvaluation;
  readonly progressionHeldOffline: boolean;
  readonly canManualActivateOffline: boolean;
  readonly manualActivateBlockedReason:
    | "UNVERIFIED_OFFLINE_CLOCK"
    | "ACTIVATION_WINDOW_NOT_OPEN"
    | "TRIP_ALREADY_ENDED"
    | "TRIP_START_REQUIRED"
    | "INVALID_STATE_TRANSITION"
    | null;
}

export interface LocalTodayOrderedItem {
  readonly id: string;
  readonly itemKey: string;
  readonly title: string;
  readonly legKey: string | null;
  readonly dayIndex: number | null;
  readonly timeBasis: string;
  readonly startUtc: string | null;
  readonly endUtc: string | null;
  readonly localDate: string | null;
  readonly localTime: string | null;
  readonly ianaTimezone: string;
  readonly executionStatus: string;
  readonly planStatus: string;
  readonly fixity: string;
  readonly hasPendingSync: boolean;
}

export interface LocalTodayTimezoneDivider {
  readonly beforeItemId: string;
  readonly fromTimezone: string;
  readonly toTimezone: string;
}

export interface LocalTodayProjection {
  readonly tripId: string;
  readonly storedTripState: string;
  readonly effectiveTripState: string;
  readonly evaluatedAtUtc: string;
  readonly deviceTimezone: string;
  readonly clock: TrustedClockEvaluation;
  readonly activeLegKey: string | null;
  readonly orderedItems: readonly LocalTodayOrderedItem[];
  readonly timezoneDividers: readonly LocalTodayTimezoneDivider[];
  readonly pendingOverlayCount: number;
}

const PROGRESSION_RANK: Readonly<Record<EffectiveProgressionState, number>> = {
  PLANNING: 0,
  ACTIVE: 1,
  COMPLETED: 2,
};

function isEffectiveProgressionState(val: string): val is EffectiveProgressionState {
  return val === "PLANNING" || val === "ACTIVE" || val === "COMPLETED";
}

function normalizeUtcIsoTruncSeconds(ms: number): string {
  return formatUtcIsoTs(Math.floor(ms / 1_000) * 1_000);
}

function asRecord(val: unknown): Record<string, unknown> {
  if (val && typeof val === "object" && !Array.isArray(val)) {
    return val as Record<string, unknown>;
  }
  return {};
}

export class TrustedClockService {
  private readonly store: SyncStore;
  private readonly clockPort: RuntimeClockPort;
  private readonly accountId: string;
  private disposed = false;

  constructor(params: {
    readonly store: SyncStore;
    readonly clockPort: RuntimeClockPort;
    readonly accountId: string;
  }) {
    this.store = params.store;
    this.clockPort = params.clockPort;
    this.accountId = params.accountId;
  }

  /**
   * Marks this service instance disposed on account lock, logout, revocation, or switch so late
   * async sync/clock callbacks from a prior session can never write to storage (`B4-SEC-01`).
   */
  dispose(): void {
    this.disposed = true;
  }

  isDisposed(): boolean {
    return this.disposed;
  }

  /**
   * Records a validated current server UTC timestamp paired with the current monotonic clock
   * sample strictly from authenticated `SYNC_CHANGES` (`server_time`) or verified `SYNC_SNAPSHOT`
   * (`generated_at`). Never accepts replayed `applied_at` or device wall clock.
   */
  async recordAuthoritativeServerTime(params: {
    readonly serverTimeUtc: string;
    readonly source: AuthoritativeServerTimeSource;
  }): Promise<{ readonly updated: boolean; readonly reason?: string }> {
    if (this.disposed) {
      return { updated: false, reason: "CLOCK_SERVICE_DISPOSED" };
    }
    if (params.source !== "SYNC_CHANGES" && params.source !== "SYNC_SNAPSHOT") {
      throw new Error(
        `Untrusted clock anchor source '${String(params.source)}'; only SYNC_CHANGES and SYNC_SNAPSHOT are permitted.`
      );
    }

    const parsedServer = parseStrictUtcIsoTs(params.serverTimeUtc, "INVALID_SERVER_TIME_UTC");
    const sample = await this.clockPort.readSample();
    if (this.disposed) {
      return { updated: false, reason: "CLOCK_SERVICE_DISPOSED" };
    }

    const existing = await this.store.getTrustedClockAnchor();
    if (this.disposed) {
      return { updated: false, reason: "CLOCK_SERVICE_DISPOSED" };
    }

    // Out-of-order monotonic guard (`B4-CLOCK-01`): ignore delayed older server timestamps when
    // already anchored on a strictly newer server_time_utc!
    if (existing && existing.anchorState === "ANCHORED") {
      const existingServerMs = parseStrictUtcIsoTs(
        existing.serverTimeUtc,
        "INVALID_PERSISTED_SERVER_TIME"
      ).utc_ms;
      if (parsedServer.utc_ms < existingServerMs) {
        return { updated: false, reason: "OUT_OF_ORDER_OLDER_SERVER_TIME" };
      }
    }

    const nextRecord: PersistedClockAnchorRecord = {
      serverTimeUtc: parsedServer.utc_iso,
      monotonicMs: sample.monotonicMs,
      clockEpochId: sample.clockEpochId,
      wallClockAtAnchorUtc: normalizeUtcIsoTruncSeconds(sample.wallClockMs),
      anchorState: "ANCHORED",
      clockSource: sample.source,
      updatedAt: parsedServer.utc_iso,
    };
    if (this.disposed) {
      return { updated: false, reason: "CLOCK_SERVICE_DISPOSED" };
    }
    // Atomically save fresh authoritative server anchor and clear prior offline progression
    // latches in one transaction (`B4-CLOCK-04`).
    await this.store.saveTrustedClockAnchorAndClearProgressions(nextRecord);
    return { updated: true };
  }

  /**
   * Evaluates current trusted or unanchored offline clock state without ever subtracting monotonic
   * counters across different epochs or regressing below `last_server_time_utc`.
   */
  async evaluateClockNow(): Promise<TrustedClockEvaluation> {
    const sample = await this.clockPort.readSample();
    const anchor = this.disposed ? null : await this.store.getTrustedClockAnchor();
    const deviceWallIso = normalizeUtcIsoTruncSeconds(sample.wallClockMs);

    if (!anchor) {
      return {
        accountId: this.accountId,
        anchorState: "UNANCHORED_OFFLINE",
        isTrustedNow: false,
        effectiveNowUtcIso: deviceWallIso,
        effectiveNowMs: sample.wallClockMs,
        trustedNowUtcIso: null,
        lastServerTimeUtc: null,
        deviceWallUtcIso: deviceWallIso,
        clockEpochId: sample.clockEpochId,
        clockSource: sample.source,
        hasNativeBootEpoch: sample.hasNativeBootEpoch,
        deviceClockSkewWarning: false,
        backwardSkewWarning: false,
        skewMs: null,
        skewDirection: "UNKNOWN",
        unverifiedClockReason: "UNVERIFIED_OFFLINE_CLOCK",
      };
    }

    const anchorServerMs = parseStrictUtcIsoTs(
      anchor.serverTimeUtc,
      "INVALID_PERSISTED_SERVER_TIME"
    ).utc_ms;
    const sameEpoch = sample.clockEpochId === anchor.clockEpochId;
    const monotonicNonDecreasing = sample.monotonicMs >= anchor.monotonicMs;

    if (anchor.anchorState === "ANCHORED" && sameEpoch && monotonicNonDecreasing) {
      const elapsedMs = sample.monotonicMs - anchor.monotonicMs;
      const trustedNowMs = Math.floor(anchorServerMs + elapsedMs);
      const trustedNowUtcIso = normalizeUtcIsoTruncSeconds(trustedNowMs);
      const skewMs = sample.wallClockMs - trustedNowMs;
      const absSkew = Math.abs(skewMs);
      const skewWarning = absSkew > CLOCK_SKEW_WARNING_THRESHOLD_MS;
      const backwardSkew = skewWarning && skewMs < 0;
      const skewDirection: ClockSkewDirection = skewWarning
        ? skewMs > 0
          ? "AHEAD"
          : "BEHIND"
        : "IN_SYNC";

      return {
        accountId: this.accountId,
        anchorState: "ANCHORED",
        isTrustedNow: true,
        effectiveNowUtcIso: trustedNowUtcIso,
        effectiveNowMs: trustedNowMs,
        trustedNowUtcIso,
        lastServerTimeUtc: anchor.serverTimeUtc,
        deviceWallUtcIso: deviceWallIso,
        clockEpochId: sample.clockEpochId,
        clockSource: sample.source,
        hasNativeBootEpoch: sample.hasNativeBootEpoch,
        deviceClockSkewWarning: skewWarning,
        backwardSkewWarning: backwardSkew,
        skewMs,
        skewDirection,
        unverifiedClockReason: null,
      };
    }

    // Epoch changed (reboot / process restart under fallback) OR monotonic counter decreased OR
    // already persisted UNANCHORED_OFFLINE: ZERO cross-epoch monotonic subtraction!
    if (anchor.anchorState === "ANCHORED" && !this.disposed) {
      await this.store.saveTrustedClockAnchor({
        ...anchor,
        anchorState: "UNANCHORED_OFFLINE",
        updatedAt: deviceWallIso,
      });
    }

    const fallbackNowMs = Math.max(sample.wallClockMs, anchorServerMs);
    const fallbackNowUtcIso = normalizeUtcIsoTruncSeconds(fallbackNowMs);
    const backwardSkewWarning = sample.wallClockMs < anchorServerMs;
    const skewMs = sample.wallClockMs - anchorServerMs;
    const skewDirection: ClockSkewDirection = backwardSkewWarning
      ? "BEHIND"
      : skewMs > CLOCK_SKEW_WARNING_THRESHOLD_MS
        ? "AHEAD"
        : "UNKNOWN";

    return {
      accountId: this.accountId,
      anchorState: "UNANCHORED_OFFLINE",
      isTrustedNow: false,
      effectiveNowUtcIso: fallbackNowUtcIso,
      effectiveNowMs: fallbackNowMs,
      trustedNowUtcIso: null,
      lastServerTimeUtc: anchor.serverTimeUtc,
      deviceWallUtcIso: deviceWallIso,
      clockEpochId: sample.clockEpochId,
      clockSource: sample.source,
      hasNativeBootEpoch: sample.hasNativeBootEpoch,
      deviceClockSkewWarning: backwardSkewWarning,
      backwardSkewWarning,
      skewMs,
      skewDirection,
      unverifiedClockReason: "UNVERIFIED_OFFLINE_CLOCK",
    };
  }

  /**
   * Produces the trust snapshot consumed by `queueTripActivateOffline` (`BR-ST10`).
   * Fails closed (`UNANCHORED_OFFLINE`) whenever the clock is not anchored in the current epoch.
   */
  async getClockTrustSnapshot(): Promise<ClockTrustSnapshot> {
    const evaluated = await this.evaluateClockNow();
    return {
      anchorState: evaluated.anchorState,
      trustedNowUtcIso: evaluated.effectiveNowUtcIso,
    };
  }

  /**
   * Read-only offline effective trip-state evaluator (`B4-TRIP-01`, `B4-CLOCK-03`, `B4-CLOCK-04`,
   * `B4-F6`). NEVER mutates stored `Trip.status`, NEVER queues sync writes on read, and fails
   * closed without recreating purged metadata if the trip's scope is revoked/locked or the clock
   * service is disposed mid-evaluation.
   */
  async evaluateTripEffectiveState(
    trip: VisibleTripView,
    options?: { readonly deviceTimezone?: string }
  ): Promise<OfflineEffectiveTripStateResult> {
    if (this.disposed) {
      throw new ScopeAccessRevokedError(
        "TrustedClockService is disposed; refusing to evaluate trip effective state."
      );
    }
    const deviceTz = options?.deviceTimezone ?? "UTC";
    validateIanaTimezoneTs(deviceTz);

    if (!(await this.store.isScopeAccessible(trip.scopeId))) {
      throw new ScopeAccessRevokedError(
        `Scope '${trip.scopeId}' is revoked or locked; refusing to evaluate trip '${trip.id}'.`
      );
    }

    const clock = await this.evaluateClockNow();
    if (this.disposed || !(await this.store.isScopeAccessible(trip.scopeId))) {
      throw new ScopeAccessRevokedError(
        `Scope '${trip.scopeId}' was revoked or session disposed during clock evaluation.`
      );
    }

    if (
      trip.status === "EXPLORING" ||
      trip.status === "COMPLETED" ||
      trip.status === "CANCELLED" ||
      trip.status === "ARCHIVED"
    ) {
      const liveVisible = await this.store.getVisibleTrip(trip.id);
      if (
        this.disposed ||
        !(await this.store.isScopeAccessible(trip.scopeId)) ||
        !liveVisible ||
        liveVisible.scopeId !== trip.scopeId
      ) {
        throw new ScopeAccessRevokedError(
          `Scope '${trip.scopeId}' or trip '${trip.id}' is no longer accessible.`
        );
      }
      return {
        tripId: trip.id,
        storedTripState: trip.status,
        effectiveTripState: trip.status,
        evaluatedAtUtc: clock.effectiveNowUtcIso,
        clock,
        progressionHeldOffline: false,
        canManualActivateOffline: false,
        manualActivateBlockedReason: "INVALID_STATE_TRANSITION",
      };
    }

    const storedState = trip.status as EffectiveTripState;
    let rawEffective: EffectiveTripState = storedState;
    if (trip.startAtUtc && trip.endAtUtc) {
      rawEffective = computeEffectiveTripStateTs({
        stored_state: storedState,
        start_boundary_utc: trip.startAtUtc,
        end_boundary_utc: trip.endAtUtc,
        now_utc: clock.effectiveNowUtcIso,
        device_timezone: deviceTz,
      });
    } else if (trip.startAtUtc && storedState === "PLANNING") {
      const startMs = parseStrictUtcIsoTs(trip.startAtUtc, "INVALID_START_UTC").utc_ms;
      if (clock.effectiveNowMs >= startMs) {
        rawEffective = "ACTIVE";
      }
    } else if (trip.endAtUtc && storedState === "ACTIVE") {
      const endMs = parseStrictUtcIsoTs(trip.endAtUtc, "INVALID_END_UTC").utc_ms;
      if (clock.effectiveNowMs >= endMs) {
        rawEffective = "COMPLETED";
      }
    }

    // Per-trip monotonic offline progression latch keyed strictly by exact source basis
    // `(trip_version, stored_status, start_at_utc, end_at_utc)` (`B4-CLOCK-03`, `B4-CLOCK-04`),
    // guarded transactionally against revoked/purged scopes (`B4-F6`).
    let effectiveState: EffectiveTripState = rawEffective;
    let progressionHeldOffline = false;

    const existingProg = await this.store.getTripClockProgression(trip.id);
    if (this.disposed || !(await this.store.isScopeAccessible(trip.scopeId))) {
      throw new ScopeAccessRevokedError(
        `Scope '${trip.scopeId}' was revoked or session disposed before progression update.`
      );
    }

    const basisMatches =
      existingProg !== null &&
      existingProg.basisTripVersion === trip.version &&
      existingProg.basisStoredStatus === trip.status &&
      existingProg.basisStartAtUtc === (trip.startAtUtc ?? null) &&
      existingProg.basisEndAtUtc === (trip.endAtUtc ?? null);

    if (
      basisMatches &&
      existingProg &&
      isEffectiveProgressionState(existingProg.highestEffectiveState) &&
      PROGRESSION_RANK[existingProg.highestEffectiveState] > PROGRESSION_RANK[rawEffective]
    ) {
      effectiveState = existingProg.highestEffectiveState;
      progressionHeldOffline = true;
    }

    let saveAttempted = false;
    if (
      !basisMatches ||
      !existingProg ||
      PROGRESSION_RANK[effectiveState] > PROGRESSION_RANK[existingProg.highestEffectiveState]
    ) {
      saveAttempted = true;
      const saveResult = await this.store.saveTripClockProgression({
        tripId: trip.id,
        scopeId: trip.scopeId,
        highestEffectiveState: effectiveState,
        basisTripVersion: trip.version,
        basisStoredStatus: trip.status,
        basisStartAtUtc: trip.startAtUtc ?? null,
        basisEndAtUtc: trip.endAtUtc ?? null,
        basisEvaluatedAtUtc: clock.effectiveNowUtcIso,
        updatedAt: clock.effectiveNowUtcIso,
      });
      if (
        !saveResult.saved &&
        (saveResult.reason === "SCOPE_REVOKED_OR_LOCKED" ||
          saveResult.reason === "TRIP_PURGED_OR_DELETED")
      ) {
        throw new ScopeAccessRevokedError(
          `Refused to persist clock progression for revoked or purged trip '${trip.id}' (${saveResult.reason}).`
        );
      }
    }

    // Final fail-closed re-check so late in-flight reads never surface protected trip data
    // after revocation, purge, or account lock/disposal (`B4-F6`).
    if (this.disposed || !(await this.store.isScopeAccessible(trip.scopeId))) {
      throw new ScopeAccessRevokedError(
        `Scope '${trip.scopeId}' became inaccessible before completing effective-state read.`
      );
    }
    if (!saveAttempted) {
      const liveVisible = await this.store.getVisibleTrip(trip.id);
      if (
        this.disposed ||
        !(await this.store.isScopeAccessible(trip.scopeId)) ||
        !liveVisible ||
        liveVisible.scopeId !== trip.scopeId
      ) {
        throw new ScopeAccessRevokedError(
          `Trip '${trip.id}' in scope '${trip.scopeId}' was revoked or purged mid-evaluation.`
        );
      }
    }

    // Evaluate manual offline `trip.activate` eligibility (`BR-ST10`)
    let canManualActivateOffline = false;
    let manualActivateBlockedReason: OfflineEffectiveTripStateResult["manualActivateBlockedReason"] =
      null;
    if (trip.status !== "PLANNING") {
      manualActivateBlockedReason = "INVALID_STATE_TRANSITION";
    } else if (clock.anchorState !== "ANCHORED") {
      manualActivateBlockedReason = "UNVERIFIED_OFFLINE_CLOCK";
    } else if (!trip.startAtUtc) {
      manualActivateBlockedReason = "TRIP_START_REQUIRED";
    } else {
      const startMs = parseStrictUtcIsoTs(trip.startAtUtc, "INVALID_START_UTC").utc_ms;
      const earliestMs = startMs - EARLY_ACTIVATION_WINDOW_HOURS * 3_600_000;
      const endMs = trip.endAtUtc
        ? parseStrictUtcIsoTs(trip.endAtUtc, "INVALID_END_UTC").utc_ms
        : null;
      if (clock.effectiveNowMs < earliestMs) {
        manualActivateBlockedReason = "ACTIVATION_WINDOW_NOT_OPEN";
      } else if (endMs !== null && clock.effectiveNowMs >= endMs) {
        manualActivateBlockedReason = "TRIP_ALREADY_ENDED";
      } else {
        canManualActivateOffline = true;
      }
    }

    return {
      tripId: trip.id,
      storedTripState: trip.status,
      effectiveTripState: effectiveState,
      evaluatedAtUtc: clock.effectiveNowUtcIso,
      clock,
      progressionHeldOffline,
      canManualActivateOffline,
      manualActivateBlockedReason,
    };
  }

  /**
   * Read-only local Today view projection (`B4-READ-01`, `B4-TRIP-01`).
   * Orders schedule items deterministically by UTC instant (then local time / sort order), emits
   * cross-timezone dividers when consecutive items cross IANA timezones, and never mutates local
   * storage or queues sync commands.
   */
  async buildLocalTodayProjection(params: {
    readonly trip: VisibleTripView;
    readonly plan: VisibleEntityOverlay | null;
    readonly scheduleItems: readonly VisibleEntityOverlay[];
    readonly deviceTimezone?: string;
  }): Promise<LocalTodayProjection> {
    const deviceTz = params.deviceTimezone ?? "UTC";
    validateIanaTimezoneTs(deviceTz);

    const eff = await this.evaluateTripEffectiveState(params.trip, { deviceTimezone: deviceTz });
    const pendingOverlayCount = params.scheduleItems.filter(
      (s) => s.syncBadge === "Pending sync"
    ).length;

    const legs =
      params.plan && Array.isArray(params.plan.data.legs)
        ? params.plan.data.legs.map((l) => asRecord(l))
        : [];
    const legTzByKey = new Map<string, string>();
    for (const lg of legs) {
      const k = String(lg.leg_key ?? lg.leg_id ?? "");
      if (k) {
        legTzByKey.set(k, typeof lg.timezone === "string" ? lg.timezone : "UTC");
      }
    }

    const sortable = params.scheduleItems
      .filter((s) => s.data.deleted_at === null || s.data.deleted_at === undefined)
      .map((entry) => {
        const d = entry.data;
        const legKey = typeof d.leg_key === "string" ? d.leg_key : null;
        const tz =
          typeof d.iana_timezone === "string" && d.iana_timezone.length > 0
            ? d.iana_timezone
            : (legKey ? legTzByKey.get(legKey) : undefined) ?? params.trip.startTimezone ?? "UTC";
        const startUtc = typeof d.start_utc === "string" ? d.start_utc : null;
        const endUtc = typeof d.end_utc === "string" ? d.end_utc : null;
        const sortMs = startUtc
          ? parseStrictUtcIsoTs(startUtc, "INVALID_START_UTC").utc_ms
          : Number.MAX_SAFE_INTEGER;
        const dayIndex = typeof d.day_index === "number" ? d.day_index : null;
        const sortOrder = typeof d.sort_order === "number" ? d.sort_order : 0;
        const item: LocalTodayOrderedItem = {
          id: entry.id,
          itemKey: String(d.item_key ?? entry.id),
          title: String(d.title ?? ""),
          legKey,
          dayIndex,
          timeBasis: String(d.time_basis ?? "RELATIVE_DAY"),
          startUtc,
          endUtc,
          localDate: typeof d.local_date === "string" ? d.local_date : null,
          localTime: typeof d.local_time === "string" ? d.local_time : null,
          ianaTimezone: tz,
          executionStatus: String(d.execution_status ?? "PLANNED"),
          planStatus: String(d.plan_status ?? "SCHEDULED"),
          fixity: String(d.fixity ?? "FLEXIBLE"),
          hasPendingSync: entry.syncBadge === "Pending sync",
        };
        return { item, sortMs, sortOrder };
      })
      .sort((a, b) => {
        if (a.sortMs !== b.sortMs) {
          return a.sortMs - b.sortMs;
        }
        const da = a.item.dayIndex ?? Number.MAX_SAFE_INTEGER;
        const db = b.item.dayIndex ?? Number.MAX_SAFE_INTEGER;
        if (da !== db) {
          return da - db;
        }
        if (a.sortOrder !== b.sortOrder) {
          return a.sortOrder - b.sortOrder;
        }
        return a.item.itemKey.localeCompare(b.item.itemKey);
      });

    const orderedItems = sortable.map((s) => s.item);
    const timezoneDividers: LocalTodayTimezoneDivider[] = [];
    for (let i = 1; i < orderedItems.length; i += 1) {
      const prev = orderedItems[i - 1]!;
      const curr = orderedItems[i]!;
      if (prev.ianaTimezone !== curr.ianaTimezone) {
        timezoneDividers.push({
          beforeItemId: curr.id,
          fromTimezone: prev.ianaTimezone,
          toTimezone: curr.ianaTimezone,
        });
      }
    }

    // Derive active leg context by matching effectiveNowMs against trip start_at_utc + leg day ranges
    let activeLegKey: string | null = legs.length > 0 ? String(legs[0]!.leg_key ?? "") || null : null;
    if (params.trip.startAtUtc && legs.length > 0) {
      const startMs = parseStrictUtcIsoTs(params.trip.startAtUtc, "INVALID_START_UTC").utc_ms;
      const startTz = params.trip.startTimezone ?? "UTC";
      const startWall = utcMsToLocalWallPartsTs(startMs, startTz);
      const nowWall = utcMsToLocalWallPartsTs(eff.clock.effectiveNowMs, startTz);
      const startDayUtc = Date.UTC(startWall.year, startWall.month - 1, startWall.day);
      const nowDayUtc = Date.UTC(nowWall.year, nowWall.month - 1, nowWall.day);
      const currentDayIdx = Math.floor((nowDayUtc - startDayUtc) / 86_400_000) + 1;
      const matched = legs.find(
        (lg) =>
          typeof lg.start_day === "number" &&
          typeof lg.end_day === "number" &&
          currentDayIdx >= lg.start_day &&
          currentDayIdx <= lg.end_day
      );
      if (matched && typeof matched.leg_key === "string") {
        activeLegKey = matched.leg_key;
      }
    }

    return {
      tripId: params.trip.id,
      storedTripState: eff.storedTripState,
      effectiveTripState: eff.effectiveTripState,
      evaluatedAtUtc: eff.evaluatedAtUtc,
      deviceTimezone: deviceTz,
      clock: eff.clock,
      activeLegKey,
      orderedItems,
      timezoneDividers,
      pendingOverlayCount,
    };
  }
}
