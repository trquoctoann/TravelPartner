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
  TimeDomainErrorTs,
  utcMsToLocalWallPartsTs,
  validateIanaTimezoneTs,
} from "../../domain/time";
import { EARLY_ACTIVATION_WINDOW_HOURS, type ClockTrustSnapshot } from "../sync/offlineExecution";
import type {
  EffectiveProgressionState,
  PersistedClockAnchorRecord,
  SyncStore,
  V3ScopedReadResult,
  VisibleEntityOverlay,
  VisibleTripView,
} from "../sync/syncStore";
import type { ClockSampleSource, RuntimeClockPort } from "./nativeClockBridge";

export const CLOCK_SKEW_WARNING_THRESHOLD_MS = 15 * 60 * 1_000; // 900_000 ms (strict > 15m)

// Python's authenticated sync timestamps carry up to six fractional digits. The itinerary
// parser deliberately accepts whole-second instants, so adapt only this clock wire boundary.
// Parse calendar fields through that strict parser; never depend on Hermes Date.parse accepting
// microseconds. Keep exact microseconds for the stale-source guard and floor only clock math
// to the native elapsed-realtime port's millisecond precision.
function parseServerClockInstant(raw: string, errorCode: string): {
  readonly utc_ms: number;
  readonly utc_us: bigint;
  readonly utc_iso: string;
} {
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|\+00:00|-00:00)$/.exec(raw);
  if (!match || match[0] !== raw) {
    throw new TimeDomainErrorTs(errorCode, "Expected an authenticated UTC timestamp with at most six fractional digits.");
  }
  const whole = parseStrictUtcIsoTs(`${match[1]}Z`, errorCode);
  const fraction = match[2] ?? "";
  const micros = Number(fraction.padEnd(6, "0"));
  return {
    utc_ms: whole.utc_ms + Math.floor(micros / 1_000),
    utc_us: BigInt(whole.utc_ms) * 1_000n + BigInt(micros),
    utc_iso: fraction && micros !== 0 ? `${match[1]}.${fraction}Z` : whole.utc_iso,
  };
}

export class ScopeAccessRevokedError extends Error {
  readonly code = "SCOPE_ACCESS_REVOKED";

  constructor(message: string) {
    super(`SCOPE_ACCESS_REVOKED: ${message}`);
    this.name = "ScopeAccessRevokedError";
  }
}

export class StaleTripBasisError extends Error {
  readonly code = "STALE_TRIP_BASIS";

  constructor(message: string) {
    super(`STALE_TRIP_BASIS: ${message}`);
    this.name = "StaleTripBasisError";
  }
}

const MAX_TRIP_BASIS_RELOAD_ATTEMPTS = 4;

export interface EvaluatedTripSourceBasis {
  readonly tripId: string;
  readonly scopeId: string;
  readonly version: number;
  readonly status: string;
  readonly startAtUtc: string | null;
  readonly endAtUtc: string | null;
  readonly startTimezone: string | null;
  readonly endTimezone: string | null;
}

function extractEvaluatedTripSourceBasis(trip: VisibleTripView): EvaluatedTripSourceBasis {
  return {
    tripId: trip.id,
    scopeId: trip.scopeId,
    version: trip.version,
    status: trip.status,
    startAtUtc: trip.startAtUtc ?? null,
    endAtUtc: trip.endAtUtc ?? null,
    startTimezone: trip.startTimezone ?? null,
    endTimezone: trip.endTimezone ?? null,
  };
}

export function tripMatchesEvaluatedBasis(
  trip: VisibleTripView,
  basis: EvaluatedTripSourceBasis
): boolean {
  return (
    trip.id === basis.tripId &&
    trip.scopeId === basis.scopeId &&
    trip.deletedAt === null &&
    trip.version === basis.version &&
    trip.status === basis.status &&
    (trip.startAtUtc ?? null) === basis.startAtUtc &&
    (trip.endAtUtc ?? null) === basis.endAtUtc &&
    (trip.startTimezone ?? null) === basis.startTimezone &&
    (trip.endTimezone ?? null) === basis.endTimezone
  );
}

function sameTripClockBasis(a: VisibleTripView, b: VisibleTripView): boolean {
  return (
    a.id === b.id &&
    a.scopeId === b.scopeId &&
    a.deletedAt === b.deletedAt &&
    a.version === b.version &&
    a.status === b.status &&
    (a.startAtUtc ?? null) === (b.startAtUtc ?? null) &&
    (a.endAtUtc ?? null) === (b.endAtUtc ?? null) &&
    (a.startTimezone ?? null) === (b.startTimezone ?? null) &&
    (a.endTimezone ?? null) === (b.endTimezone ?? null)
  );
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
  readonly basis: EvaluatedTripSourceBasis;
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
  readonly basis: EvaluatedTripSourceBasis;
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

    const parsedServer = parseServerClockInstant(params.serverTimeUtc, "INVALID_SERVER_TIME_UTC");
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
      const existingServer = parseServerClockInstant(
        existing.serverTimeUtc,
        "INVALID_PERSISTED_SERVER_TIME"
      );
      if (parsedServer.utc_us < existingServer.utc_us) {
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

    const anchorServerMs = parseServerClockInstant(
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

  private async assertActiveScope(scopeId: string, context: string): Promise<void> {
    if (this.disposed) {
      throw new ScopeAccessRevokedError(context);
    }
    const accessible = await this.store.isScopeAccessible(scopeId);
    if (this.disposed || !accessible) {
      throw new ScopeAccessRevokedError(context);
    }
  }

  /**
   * Read-only offline effective trip-state evaluator (`B4-TRIP-01`, `B4-CLOCK-03`, `B4-CLOCK-04`,
   * `B4-F6`, `B4-F7`, `B4-F8`). NEVER mutates stored `Trip.status`, NEVER queues sync writes on
   * read, fails closed without recreating purged metadata if the trip's scope is revoked/locked or
   * the clock service is disposed before or after any awaited read, and consumes `STALE_TRIP_BASIS`
   * / live source-basis drift on every return path by reloading and re-evaluating against the
   * authoritative live trip.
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

    let currentTrip: VisibleTripView = trip;

    for (let attempt = 0; attempt < MAX_TRIP_BASIS_RELOAD_ATTEMPTS; attempt += 1) {
      try {
        await this.assertActiveScope(
          currentTrip.scopeId,
          `Scope '${currentTrip.scopeId}' is revoked or locked; refusing to evaluate trip '${currentTrip.id}'.`
        );

        const clock = await this.evaluateClockNow();
        await this.assertActiveScope(
          currentTrip.scopeId,
          `Scope '${currentTrip.scopeId}' was revoked or session disposed during clock evaluation.`
        );

        // Non-progressing terminal / pre-plan statuses: verify live visibility AND exact material
        // source basis before returning so mid-read restoration/finalization/replacement is never
        // masked by a stale snapshot (`B4-F7`, `B4-F8`).
        if (
          currentTrip.status === "EXPLORING" ||
          currentTrip.status === "COMPLETED" ||
          currentTrip.status === "CANCELLED" ||
          currentTrip.status === "ARCHIVED"
        ) {
          const liveVisible = await this.store.getVisibleTrip(currentTrip.id);
          if (
            this.disposed ||
            !liveVisible ||
            liveVisible.scopeId !== currentTrip.scopeId ||
            liveVisible.deletedAt !== null
          ) {
            throw new ScopeAccessRevokedError(
              `Scope '${currentTrip.scopeId}' or trip '${currentTrip.id}' is no longer accessible.`
            );
          }
          await this.assertActiveScope(
            currentTrip.scopeId,
            `Scope '${currentTrip.scopeId}' or trip '${currentTrip.id}' is no longer accessible.`
          );
          if (!sameTripClockBasis(currentTrip, liveVisible)) {
            currentTrip = liveVisible;
            continue;
          }
          if (this.disposed) {
            throw new ScopeAccessRevokedError(
              `TrustedClockService disposed before returning effective state for trip '${currentTrip.id}'.`
            );
          }
          return {
            tripId: currentTrip.id,
            storedTripState: currentTrip.status,
            effectiveTripState: currentTrip.status,
            evaluatedAtUtc: clock.effectiveNowUtcIso,
            clock,
            basis: extractEvaluatedTripSourceBasis(currentTrip),
            progressionHeldOffline: false,
            canManualActivateOffline: false,
            manualActivateBlockedReason: "INVALID_STATE_TRANSITION",
          };
        }

        const storedState = currentTrip.status as EffectiveTripState;
        let rawEffective: EffectiveTripState = storedState;
        if (currentTrip.startAtUtc && currentTrip.endAtUtc) {
          rawEffective = computeEffectiveTripStateTs({
            stored_state: storedState,
            start_boundary_utc: currentTrip.startAtUtc,
            end_boundary_utc: currentTrip.endAtUtc,
            now_utc: clock.effectiveNowUtcIso,
            device_timezone: deviceTz,
          });
        } else if (currentTrip.startAtUtc && storedState === "PLANNING") {
          const startMs = parseStrictUtcIsoTs(currentTrip.startAtUtc, "INVALID_START_UTC").utc_ms;
          if (clock.effectiveNowMs >= startMs) {
            rawEffective = "ACTIVE";
          }
        } else if (currentTrip.endAtUtc && storedState === "ACTIVE") {
          const endMs = parseStrictUtcIsoTs(currentTrip.endAtUtc, "INVALID_END_UTC").utc_ms;
          if (clock.effectiveNowMs >= endMs) {
            rawEffective = "COMPLETED";
          }
        }

        // Per-trip monotonic offline progression latch keyed strictly by exact source basis
        // `(trip_version, stored_status, start_at_utc, end_at_utc)` (`B4-CLOCK-03`, `B4-CLOCK-04`),
        // guarded transactionally against revoked/purged scopes (`B4-F6`) and stale bases (`B4-F7`).
        let effectiveState: EffectiveTripState = rawEffective;
        let progressionHeldOffline = false;

        const existingProg = await this.store.getTripClockProgression(currentTrip.id);
        await this.assertActiveScope(
          currentTrip.scopeId,
          `Scope '${currentTrip.scopeId}' was revoked or session disposed before progression update.`
        );

        const basisMatches =
          existingProg !== null &&
          existingProg.basisTripVersion === currentTrip.version &&
          existingProg.basisStoredStatus === currentTrip.status &&
          existingProg.basisStartAtUtc === (currentTrip.startAtUtc ?? null) &&
          existingProg.basisEndAtUtc === (currentTrip.endAtUtc ?? null);

        if (
          basisMatches &&
          existingProg &&
          isEffectiveProgressionState(existingProg.highestEffectiveState) &&
          PROGRESSION_RANK[existingProg.highestEffectiveState] > PROGRESSION_RANK[rawEffective]
        ) {
          effectiveState = existingProg.highestEffectiveState;
          progressionHeldOffline = true;
        }

        if (
          !basisMatches ||
          !existingProg ||
          PROGRESSION_RANK[effectiveState] > PROGRESSION_RANK[existingProg.highestEffectiveState]
        ) {
          const saveResult = await this.store.saveTripClockProgression({
            tripId: currentTrip.id,
            scopeId: currentTrip.scopeId,
            highestEffectiveState: effectiveState,
            basisTripVersion: currentTrip.version,
            basisStoredStatus: currentTrip.status,
            basisStartAtUtc: currentTrip.startAtUtc ?? null,
            basisEndAtUtc: currentTrip.endAtUtc ?? null,
            basisEvaluatedAtUtc: clock.effectiveNowUtcIso,
            updatedAt: clock.effectiveNowUtcIso,
          });
          if (!saveResult.saved) {
            if (
              saveResult.reason === "SCOPE_REVOKED_OR_LOCKED" ||
              saveResult.reason === "TRIP_PURGED_OR_DELETED"
            ) {
              throw new ScopeAccessRevokedError(
                `Refused to persist clock progression for revoked or purged trip '${currentTrip.id}' (${saveResult.reason}).`
              );
            }
            // `STALE_TRIP_BASIS`: consume rejection as invalidation, reload live trip, and
            // re-evaluate consistently instead of returning obsolete status / Start eligibility (`B4-F7`).
            const refreshed = await this.store.getVisibleTrip(currentTrip.id);
            if (
              this.disposed ||
              !refreshed ||
              refreshed.scopeId !== currentTrip.scopeId ||
              refreshed.deletedAt !== null
            ) {
              throw new ScopeAccessRevokedError(
                `Trip '${currentTrip.id}' in scope '${currentTrip.scopeId}' became inaccessible after stale basis.`
              );
            }
            await this.assertActiveScope(
              currentTrip.scopeId,
              `Trip '${currentTrip.id}' in scope '${currentTrip.scopeId}' became inaccessible after stale basis.`
            );
            currentTrip = refreshed;
            continue;
          }
        }

        // Final fail-closed scope + exact material-basis verification across BOTH save and no-save
        // paths so concurrent cancellation/completion/boundary/version edits or disposal never
        // surface obsolete lifecycle state or Start eligibility (`B4-F6`, `B4-F7`, `B4-F8`).
        const liveVisible = await this.store.getVisibleTrip(currentTrip.id);
        if (
          this.disposed ||
          !liveVisible ||
          liveVisible.scopeId !== currentTrip.scopeId ||
          liveVisible.deletedAt !== null
        ) {
          throw new ScopeAccessRevokedError(
            `Trip '${currentTrip.id}' in scope '${currentTrip.scopeId}' was revoked or purged mid-evaluation.`
          );
        }
        await this.assertActiveScope(
          currentTrip.scopeId,
          `Trip '${currentTrip.id}' in scope '${currentTrip.scopeId}' was revoked or purged mid-evaluation.`
        );
        if (!sameTripClockBasis(currentTrip, liveVisible)) {
          currentTrip = liveVisible;
          continue;
        }

        // Evaluate manual offline `trip.activate` eligibility (`BR-ST10`)
        let canManualActivateOffline = false;
        let manualActivateBlockedReason: OfflineEffectiveTripStateResult["manualActivateBlockedReason"] =
          null;
        if (currentTrip.status !== "PLANNING") {
          manualActivateBlockedReason = "INVALID_STATE_TRANSITION";
        } else if (clock.anchorState !== "ANCHORED") {
          manualActivateBlockedReason = "UNVERIFIED_OFFLINE_CLOCK";
        } else if (!currentTrip.startAtUtc) {
          manualActivateBlockedReason = "TRIP_START_REQUIRED";
        } else {
          const startMs = parseStrictUtcIsoTs(currentTrip.startAtUtc, "INVALID_START_UTC").utc_ms;
          const earliestMs = startMs - EARLY_ACTIVATION_WINDOW_HOURS * 3_600_000;
          const endMs = currentTrip.endAtUtc
            ? parseStrictUtcIsoTs(currentTrip.endAtUtc, "INVALID_END_UTC").utc_ms
            : null;
          if (clock.effectiveNowMs < earliestMs) {
            manualActivateBlockedReason = "ACTIVATION_WINDOW_NOT_OPEN";
          } else if (endMs !== null && clock.effectiveNowMs >= endMs) {
            manualActivateBlockedReason = "TRIP_ALREADY_ENDED";
          } else {
            canManualActivateOffline = true;
          }
        }

        if (this.disposed) {
          throw new ScopeAccessRevokedError(
            `TrustedClockService disposed before returning effective state for trip '${currentTrip.id}'.`
          );
        }

        return {
          tripId: currentTrip.id,
          storedTripState: currentTrip.status,
          effectiveTripState: effectiveState,
          evaluatedAtUtc: clock.effectiveNowUtcIso,
          clock,
          basis: extractEvaluatedTripSourceBasis(currentTrip),
          progressionHeldOffline,
          canManualActivateOffline,
          manualActivateBlockedReason,
        };
      } catch (err) {
        if (err instanceof ScopeAccessRevokedError || err instanceof StaleTripBasisError) {
          throw err;
        }
        if (this.disposed) {
          throw new ScopeAccessRevokedError(
            `TrustedClockService disposed while evaluating effective state for trip '${currentTrip.id}'.`
          );
        }
        throw err;
      }
    }

    throw new StaleTripBasisError(
      `Trip '${trip.id}' source basis changed continuously across ${MAX_TRIP_BASIS_RELOAD_ATTEMPTS} evaluation attempts.`
    );
  }

  /**
   * Read-only local Today view projection (`B4-READ-01`, `B4-TRIP-01`, `B4-F7`, `B4-F8`).
   * Binds the entire Today projection (lifecycle state, active leg, timezone defaults, and
   * ordered items) to ONE verified material trip basis via a bounded convergence loop, never
   * combining an earlier `evaluateTripEffectiveState` result with a replacement post-evaluation
   * trip read and failing closed if disposed before or after any awaited read. Never mutates
   * local storage or queues sync commands.
   */
  async buildLocalTodayProjection(params: {
    readonly trip: VisibleTripView;
    readonly plan: VisibleEntityOverlay | null;
    readonly scheduleItems: readonly VisibleEntityOverlay[];
    readonly deviceTimezone?: string;
  }): Promise<LocalTodayProjection> {
    if (this.disposed) {
      throw new ScopeAccessRevokedError(
        "TrustedClockService is disposed; refusing to build Today projection."
      );
    }
    const deviceTz = params.deviceTimezone ?? "UTC";
    validateIanaTimezoneTs(deviceTz);

    let currentTrip: VisibleTripView = params.trip;
    let currentPlan: VisibleEntityOverlay | null = params.plan;
    let currentScheduleItems: readonly VisibleEntityOverlay[] = params.scheduleItems;

    for (let attempt = 0; attempt < MAX_TRIP_BASIS_RELOAD_ATTEMPTS; attempt += 1) {
      try {
        await this.assertActiveScope(
          currentTrip.scopeId,
          `Scope '${currentTrip.scopeId}' is revoked or locked; refusing to project Today for trip '${currentTrip.id}'.`
        );

        const eff = await this.evaluateTripEffectiveState(currentTrip, {
          deviceTimezone: deviceTz,
        });
        if (this.disposed) {
          throw new ScopeAccessRevokedError(
            `TrustedClockService disposed during Today projection for trip '${currentTrip.id}'.`
          );
        }
        const liveTrip = await this.store.getVisibleTrip(currentTrip.id);
        if (
          this.disposed ||
          !liveTrip ||
          liveTrip.scopeId !== currentTrip.scopeId ||
          liveTrip.deletedAt !== null
        ) {
          throw new ScopeAccessRevokedError(
            `Trip '${currentTrip.id}' in scope '${currentTrip.scopeId}' became inaccessible during Today projection.`
          );
        }
        await this.assertActiveScope(
          currentTrip.scopeId,
          `Trip '${currentTrip.id}' in scope '${currentTrip.scopeId}' became inaccessible during Today projection.`
        );
        if (!tripMatchesEvaluatedBasis(liveTrip, eff.basis)) {
          // Replacement trip observed AFTER inner evaluator finished and BEFORE Today's live read
          // (`B4-F7`): invalidate the stale `eff`, refresh live trip/plan/schedule overlays, and
          // re-evaluate so Today NEVER combines old lifecycle state with a newer trip basis.
          currentTrip = liveTrip;
          const [refreshedPlan, refreshedSched] = await Promise.all([
            this.store.getTripPlanForTrip(currentTrip.id),
            this.store.listScheduleItemsForTrip(currentTrip.id),
          ]);
          await this.assertActiveScope(
            currentTrip.scopeId,
            `Scope '${currentTrip.scopeId}' became inaccessible while reloading Today projection.`
          );
          currentPlan = refreshedPlan;
          if (refreshedSched.availability === "READY") {
            currentScheduleItems = refreshedSched.data;
          }
          continue;
        }

        const pendingOverlayCount = currentScheduleItems.filter(
          (s) => s.syncBadge === "Pending sync"
        ).length;

        const legs =
          currentPlan && Array.isArray(currentPlan.data.legs)
            ? currentPlan.data.legs.map((l) => asRecord(l))
            : [];
        const legTzByKey = new Map<string, string>();
        for (const lg of legs) {
          const k = String(lg.leg_key ?? lg.leg_id ?? "");
          if (k) {
            legTzByKey.set(k, typeof lg.timezone === "string" ? lg.timezone : "UTC");
          }
        }

        const sortable = currentScheduleItems
          .filter((s) => s.data.deleted_at === null || s.data.deleted_at === undefined)
          .map((entry) => {
            const d = entry.data;
            const legKey = typeof d.leg_key === "string" ? d.leg_key : null;
            const tz =
              typeof d.iana_timezone === "string" && d.iana_timezone.length > 0
                ? d.iana_timezone
                : (legKey ? legTzByKey.get(legKey) : undefined) ?? liveTrip.startTimezone ?? "UTC";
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
        let activeLegKey: string | null =
          legs.length > 0 ? String(legs[0]!.leg_key ?? "") || null : null;
        if (liveTrip.startAtUtc && legs.length > 0) {
          const startMs = parseStrictUtcIsoTs(liveTrip.startAtUtc, "INVALID_START_UTC").utc_ms;
          const startTz = liveTrip.startTimezone ?? "UTC";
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

        if (this.disposed) {
          throw new ScopeAccessRevokedError(
            `TrustedClockService disposed before returning Today projection for trip '${liveTrip.id}'.`
          );
        }

        return {
          tripId: liveTrip.id,
          storedTripState: eff.storedTripState,
          effectiveTripState: eff.effectiveTripState,
          evaluatedAtUtc: eff.evaluatedAtUtc,
          deviceTimezone: deviceTz,
          clock: eff.clock,
          basis: eff.basis,
          activeLegKey,
          orderedItems,
          timezoneDividers,
          pendingOverlayCount,
        };
      } catch (err) {
        if (err instanceof ScopeAccessRevokedError || err instanceof StaleTripBasisError) {
          throw err;
        }
        if (this.disposed) {
          throw new ScopeAccessRevokedError(
            `TrustedClockService disposed while projecting Today for trip '${currentTrip.id}'.`
          );
        }
        throw err;
      }
    }

    throw new StaleTripBasisError(
      `Trip '${params.trip.id}' source basis changed continuously across ${MAX_TRIP_BASIS_RELOAD_ATTEMPTS} Today projection attempts.`
    );
  }
}

/**
 * Provider-level wrapper (`providers.tsx:evaluateTripEffectiveStateLocalFirst`, `B4-F7`, `B4-F8`)
 * that binds trip reads, `TrustedClockService.evaluateTripEffectiveState`, post-evaluation basis
 * verification, and pure post-final-await session-attachment / clock-disposal guards with ZERO
 * awaited work between the final authority check and return.
 */
export async function loadConsistentTripEffectiveState(params: {
  readonly store: SyncStore;
  readonly clockService: TrustedClockService;
  readonly tripId: string;
  readonly deviceTimezone?: string;
  readonly isSessionAttached?: () => boolean;
}): Promise<OfflineEffectiveTripStateResult> {
  const assertSessionAttached = (context: string): void => {
    if (
      params.clockService.isDisposed() ||
      (params.isSessionAttached ? !params.isSessionAttached() : false)
    ) {
      throw new ScopeAccessRevokedError(context);
    }
  };

  for (let attempt = 0; attempt < MAX_TRIP_BASIS_RELOAD_ATTEMPTS; attempt += 1) {
    assertSessionAttached(
      "Runtime session detached or locked during effective-state evaluation."
    );
    try {
      const trip = await params.store.getVisibleTrip(params.tripId);
      assertSessionAttached(
        "Runtime session detached or locked after reading trip for effective-state evaluation."
      );
      if (!trip || trip.deletedAt !== null) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' was not found or is no longer accessible.`
        );
      }
      const preAccessible = await params.store.isScopeAccessible(trip.scopeId);
      assertSessionAttached(
        "Runtime session detached or locked after verifying initial effective-state scope."
      );
      if (!preAccessible) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' was not found or is no longer accessible.`
        );
      }

      const result = await params.clockService.evaluateTripEffectiveState(trip, {
        deviceTimezone: params.deviceTimezone,
      });
      assertSessionAttached(
        "Runtime session detached or locked before verifying effective-state result."
      );

      const postTrip = await params.store.getVisibleTrip(params.tripId);
      assertSessionAttached(
        "Runtime session detached or locked during final effective-state trip verification."
      );
      if (!postTrip || postTrip.deletedAt !== null) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' became inaccessible before returning effective-state result.`
        );
      }

      const postAccessible = await params.store.isScopeAccessible(postTrip.scopeId);
      // Pure synchronous guard after the very last await, with zero awaited work afterward (`B4-F8`).
      assertSessionAttached(
        "Runtime session detached or locked after final effective-state scope verification."
      );
      if (!postAccessible) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' became inaccessible before returning effective-state result.`
        );
      }
      if (!tripMatchesEvaluatedBasis(postTrip, result.basis)) {
        continue;
      }
      assertSessionAttached(
        "Runtime session detached or locked immediately before returning effective-state result."
      );
      return result;
    } catch (err) {
      if (err instanceof ScopeAccessRevokedError || err instanceof StaleTripBasisError) {
        throw err;
      }
      assertSessionAttached(
        "Runtime session detached or closed while evaluating effective trip state."
      );
      throw err;
    }
  }

  throw new StaleTripBasisError(
    `Trip '${params.tripId}' source basis changed continuously across ${MAX_TRIP_BASIS_RELOAD_ATTEMPTS} effective-state load attempts.`
  );
}

/**
 * Provider-level wrapper (`providers.tsx:loadTripTodayLocalFirst`, `B4-F7`, `B4-F8`) that binds
 * trip/plan/schedule reads, `TrustedClockService.buildLocalTodayProjection`, post-projection basis
 * verification, and pure post-final-await session-attachment / clock-disposal guards with ZERO
 * awaited work between the final authority check and return.
 */
export async function loadConsistentTripTodayProjection(params: {
  readonly store: SyncStore;
  readonly clockService: TrustedClockService;
  readonly tripId: string;
  readonly deviceTimezone?: string;
  readonly isSessionAttached?: () => boolean;
}): Promise<V3ScopedReadResult<LocalTodayProjection>> {
  const assertSessionAttached = (context: string): void => {
    if (
      params.clockService.isDisposed() ||
      (params.isSessionAttached ? !params.isSessionAttached() : false)
    ) {
      throw new ScopeAccessRevokedError(context);
    }
  };

  for (let attempt = 0; attempt < MAX_TRIP_BASIS_RELOAD_ATTEMPTS; attempt += 1) {
    assertSessionAttached("Runtime session detached or locked during Today projection load.");
    try {
      const [trip, plan, schedRes] = await Promise.all([
        params.store.getVisibleTrip(params.tripId),
        params.store.getTripPlanForTrip(params.tripId),
        params.store.listScheduleItemsForTrip(params.tripId),
      ]);
      assertSessionAttached("Runtime session detached or locked after reading Today inputs.");
      if (schedRes.availability !== "READY") {
        return schedRes;
      }
      if (!trip || trip.deletedAt !== null) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' was not found or is no longer accessible.`
        );
      }
      const preAccessible = await params.store.isScopeAccessible(trip.scopeId);
      assertSessionAttached(
        "Runtime session detached or locked after verifying initial Today scope."
      );
      if (!preAccessible) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' was not found or is no longer accessible.`
        );
      }

      const projection = await params.clockService.buildLocalTodayProjection({
        trip,
        plan,
        scheduleItems: schedRes.data,
        deviceTimezone: params.deviceTimezone,
      });
      assertSessionAttached(
        "Runtime session detached or locked before verifying Today projection."
      );

      const postTrip = await params.store.getVisibleTrip(params.tripId);
      assertSessionAttached(
        "Runtime session detached or locked during final Today trip verification."
      );
      if (!postTrip || postTrip.deletedAt !== null) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' became inaccessible before returning Today projection.`
        );
      }

      const postAccessible = await params.store.isScopeAccessible(postTrip.scopeId);
      // Pure synchronous guard after the very last await, with zero awaited work afterward (`B4-F8`).
      assertSessionAttached(
        "Runtime session detached or locked after final Today scope verification."
      );
      if (!postAccessible) {
        throw new ScopeAccessRevokedError(
          `Trip '${params.tripId}' became inaccessible before returning Today projection.`
        );
      }
      if (!tripMatchesEvaluatedBasis(postTrip, projection.basis)) {
        continue;
      }
      assertSessionAttached(
        "Runtime session detached or locked immediately before returning Today projection."
      );
      return { availability: "READY", data: projection };
    } catch (err) {
      if (err instanceof ScopeAccessRevokedError || err instanceof StaleTripBasisError) {
        throw err;
      }
      assertSessionAttached(
        "Runtime session detached or closed while loading Today projection."
      );
      throw err;
    }
  }

  throw new StaleTripBasisError(
    `Trip '${params.tripId}' source basis changed continuously across ${MAX_TRIP_BASIS_RELOAD_ATTEMPTS} Today load attempts.`
  );
}
