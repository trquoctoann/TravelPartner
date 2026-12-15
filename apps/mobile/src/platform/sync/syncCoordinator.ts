/**
 * Production R1.0 Mobile Sync Coordinator (plan v1.5 §5.3–§5.4).
 *
 * Orchestrates:
 * - Single-flight `pullOnce() -> pushPending() -> pullOnce()` convergence cycles
 * - `PARTIAL_PULL` push pause until incremental pull drains completely (`ADR-004`)
 * - Full HTTP disposition matrix (`401 UNAUTHENTICATED` single-flight refresh, `401 SESSION_REVOKED`
 *   immediate wipe, `403`, `409 VERSION_CONFLICT` / `IDEMPOTENCY_IN_PROGRESS` / `SYNC_OPERATION_EXPIRED`
 *   / `IDEMPOTENCY_MISMATCH`, `410 SYNC_CURSOR_EXPIRED` + JCS snapshot swap, `426`, `429`/`5xx`/offline)
 * - Cryptographic-erasure-first scope revocation (`lockRevokedScopes` -> `onScopeRevoked` -> SQLite purge)
 * - Bounded exponential backoff with ±20% jitter (`2s..300s`) + `Retry-After` + instant connectivity reset
 * - Connectivity restoration & foreground resume trigger wiring (fail-closed when `auth_lock_marker.json`
 *   is present so SQLCipher is never queried while locked)
 */

import type { TravelPartnerApiClient } from "../api/client";
import {
  ApiProblemError,
  ApiTransportError,
  type EntitlementEventResponseDto,
  isTripPayload,
  type SyncCommandPayloadDto,
} from "../api/errors";
import type { AuthSessionManager, LockedSessionResolution } from "../auth/sessionManager";
import type { ConnectivityMonitor } from "../network/connectivity";
import {
  compareCursor,
  computeBackoffDelayMs,
  computeSnapshotChecksumForSnapshot,
  SyncChecksumError,
  ZERO_CURSOR,
  ZERO_CURSOR_V2,
  ZERO_CURSOR_V3,
} from "./cursor";
import type { SyncStore } from "./syncStore";

export type SyncTrigger = "manual" | "connectivity" | "foreground" | "backoff" | "mutation";

export type SyncOutcomeStatus =
  | "OK"
  | "PARTIAL_PULL"
  | "OFFLINE"
  | "RETRY_LATER"
  | "REAUTH_REQUIRED"
  | "LOCKED_REAUTH_REQUIRED"
  | "WIPED_SESSION_REVOKED"
  | "STALE_SESSION"
  | "UPGRADE_REQUIRED";

export interface PullOutcome {
  readonly status: SyncOutcomeStatus;
  readonly pulledChanges: number;
  readonly pagesFetched: number;
  readonly resyncedFromSnapshot: boolean;
  readonly revokedScopes: readonly string[];
  readonly hasMore: boolean;
  readonly retryAfterSeconds?: number;
}

export interface PushOutcome {
  readonly status: SyncOutcomeStatus;
  readonly pushedCount: number;
  readonly replayedCount: number;
  readonly conflictCount: number;
  readonly terminalFailureCount: number;
  readonly revokedScopes: readonly string[];
  readonly hasMore?: boolean;
  readonly retryAfterSeconds?: number;
}

export interface SyncCycleResult {
  readonly status: SyncOutcomeStatus;
  readonly pulledChanges: number;
  readonly pushedCount: number;
  readonly replayedCount: number;
  readonly conflictCount: number;
  readonly terminalFailureCount: number;
  readonly resyncedFromSnapshot: boolean;
  readonly revokedScopes: readonly string[];
  readonly hasMore: boolean;
  readonly retryAfterSeconds?: number;
}

export interface SyncOnceOptions {
  readonly force?: boolean;
  readonly trigger?: SyncTrigger;
}

export interface AppStatePort {
  addEventListener(
    type: "change",
    listener: (nextState: string) => void
  ): { remove(): void };
}

export interface AttachSyncTriggersOptions {
  readonly connectivityMonitor: ConnectivityMonitor;
  readonly appState?: AppStatePort;
  readonly onConnectivityResolved?: (isOffline: boolean) => void;
  readonly onCycleComplete?: (result: SyncCycleResult) => void;
  readonly onLockedStatusResolved?: (resolution: LockedSessionResolution) => void;
}

export interface SyncCoordinatorOptions {
  readonly apiClient: TravelPartnerApiClient;
  readonly authSessionManager: AuthSessionManager;
  readonly store: SyncStore;
  readonly deviceId: string | (() => Promise<string>);
  readonly protocolVersion?: number;
  readonly pullPageLimit?: number;
  readonly maxPullPages?: number;
  readonly maxPushBatch?: number;
  readonly nowMs?: () => number;
  readonly jitterRandom?: () => number;
  readonly isOffline?: () => boolean;
  /**
   * Cryptographic-erasure-first hook executed STRICTLY BEFORE SQLite rows for a revoked scope
   * are purged (wired to `EncryptedAccountVault.wipeScope(scopeId)`).
   */
  readonly onScopeRevoked?: (scopeId: string) => Promise<void>;
  /**
   * Authoritative server-time sampling hook (`B4-CLOCK-02`, Option 1).
   * Invoked STRICTLY on validated authenticated `GET /api/v1/sync/changes` (`server_time`) and
   * checksum-verified `GET /api/v1/sync/snapshot` (`generated_at`) responses — NEVER on command
   * ACKs (`applied_at`), unauthenticated endpoints, or failed responses.
   */
  readonly onAuthoritativeServerTime?: (sample: {
    readonly serverTimeUtc: string;
    readonly source: "SYNC_CHANGES" | "SYNC_SNAPSHOT";
  }) => Promise<void> | void;
}

const DEFAULT_PROTOCOL_VERSION = 3;
const DEFAULT_PULL_PAGE_LIMIT = 50;
const DEFAULT_MAX_PULL_PAGES = 200;
const DEFAULT_MAX_PUSH_BATCH = 100;

function uniqueStrings(items: readonly string[]): string[] {
  return [...new Set(items)];
}

export class SyncCoordinator {
  private readonly protocolVersion: number;
  private readonly pullPageLimit: number;
  private readonly maxPullPages: number;
  private readonly maxPushBatch: number;
  private readonly nowMsFn: () => number;
  private readonly jitterRandomFn: () => number;
  private readonly isOfflineFn: () => boolean;

  private inFlightSync: Promise<SyncCycleResult> | null = null;
  private rerunForceRequested = false;

  constructor(private readonly options: SyncCoordinatorOptions) {
    this.protocolVersion = options.protocolVersion ?? DEFAULT_PROTOCOL_VERSION;
    this.pullPageLimit = options.pullPageLimit ?? DEFAULT_PULL_PAGE_LIMIT;
    this.maxPullPages = options.maxPullPages ?? DEFAULT_MAX_PULL_PAGES;
    this.maxPushBatch = options.maxPushBatch ?? DEFAULT_MAX_PUSH_BATCH;
    this.nowMsFn = options.nowMs ?? (() => Date.now());
    this.jitterRandomFn = options.jitterRandom ?? (() => Math.random());
    this.isOfflineFn = options.isOffline ?? (() => false);
  }

  private nowIso(): string {
    return new Date(this.nowMsFn()).toISOString();
  }

  private async resolveDeviceId(): Promise<string> {
    if (typeof this.options.deviceId === "function") {
      return this.options.deviceId();
    }
    return this.options.deviceId;
  }

  private async scheduleBackoff(retryAfterSeconds?: number): Promise<number> {
    const prev = await this.options.store.getBackoffState();
    const consecutiveFailures = prev.consecutiveFailures + 1;
    const delayMs = computeBackoffDelayMs({
      consecutiveFailures,
      retryAfterSeconds,
      jitterRandom: this.jitterRandomFn(),
    });
    const nextRetryAtMs = this.nowMsFn() + delayMs;
    await this.options.store.recordBackoff({ consecutiveFailures, nextRetryAtMs });
    return Math.max(1, Math.ceil(delayMs / 1_000));
  }

  private async scheduleRetryAfterOnly(retryAfterSeconds: number): Promise<number> {
    const clampedSeconds = Math.max(1, Math.ceil(retryAfterSeconds));
    const prev = await this.options.store.getBackoffState();
    const delayMs = computeBackoffDelayMs({
      consecutiveFailures: 0,
      retryAfterSeconds: clampedSeconds,
      jitterRandom: this.jitterRandomFn(),
    });
    await this.options.store.recordBackoff({
      consecutiveFailures: prev.consecutiveFailures,
      nextRetryAtMs: this.nowMsFn() + delayMs,
    });
    return Math.max(1, Math.ceil(delayMs / 1_000));
  }

  private async lockAndCryptographicallyEraseRevokedScopes(
    events: readonly EntitlementEventResponseDto[]
  ): Promise<string[]> {
    const revokedIds = await this.options.store.lockRevokedScopes(events);
    for (const scopeId of revokedIds) {
      await this.options.onScopeRevoked?.(scopeId);
    }
    return revokedIds;
  }

  private mapLockedResolutionStatus(
    resolution: LockedSessionResolution
  ): "WIPED_SESSION_REVOKED" | "STALE_SESSION" | "LOCKED_REAUTH_REQUIRED" {
    if (resolution.status === "WIPED_SESSION_REVOKED") {
      return "WIPED_SESSION_REVOKED";
    }
    if (resolution.status === "STALE_SESSION") {
      return "STALE_SESSION";
    }
    return "LOCKED_REAUTH_REQUIRED";
  }

  private emptyCycleResult(
    status: SyncOutcomeStatus,
    retryAfterSeconds?: number
  ): SyncCycleResult {
    return {
      status,
      pulledChanges: 0,
      pushedCount: 0,
      replayedCount: 0,
      conflictCount: 0,
      terminalFailureCount: 0,
      resyncedFromSnapshot: false,
      revokedScopes: [],
      hasMore: false,
      ...(retryAfterSeconds !== undefined ? { retryAfterSeconds } : {}),
    };
  }

  /**
   * Single-flight full convergence cycle: `pullOnce() -> pushPending() -> pullOnce()`.
   * Fail-closed when `auth_lock_marker.json` is present (never queries closed SQLCipher DB).
   */
  async syncOnce(options: SyncOnceOptions = {}): Promise<SyncCycleResult> {
    if (this.inFlightSync) {
      if (options.force) {
        this.rerunForceRequested = true;
      }
      return this.inFlightSync;
    }

    const run = this.runSingleFlightSync(options).finally(() => {
      if (this.inFlightSync === run) {
        this.inFlightSync = null;
      }
    });
    this.inFlightSync = run;
    return run;
  }

  private async runSingleFlightSync(initialOptions: SyncOnceOptions): Promise<SyncCycleResult> {
    let result = await this.executeSyncCycle(initialOptions);
    while (
      this.rerunForceRequested &&
      result.status !== "WIPED_SESSION_REVOKED" &&
      result.status !== "LOCKED_REAUTH_REQUIRED" &&
      result.status !== "STALE_SESSION" &&
      result.status !== "UPGRADE_REQUIRED"
    ) {
      this.rerunForceRequested = false;
      result = await this.executeSyncCycle({ force: true, trigger: "manual" });
    }
    this.rerunForceRequested = false;
    return result;
  }

  private async executeSyncCycle(options: SyncOnceOptions): Promise<SyncCycleResult> {
    // 1. Fail-closed lock check BEFORE touching SQLCipher!
    if (await this.options.authSessionManager.isProtectedDataLocked()) {
      const resolution = await this.options.authSessionManager.resolveLockedSessionStatus();
      return this.emptyCycleResult(this.mapLockedResolutionStatus(resolution));
    }

    if (this.isOfflineFn()) {
      return this.emptyCycleResult("OFFLINE");
    }

    if (options.force) {
      await this.options.store.resetBackoff();
    } else {
      const backoff = await this.options.store.getBackoffState();
      const now = this.nowMsFn();
      if (backoff.nextRetryAtMs !== null && backoff.nextRetryAtMs > now) {
        const remainingSec = Math.max(1, Math.ceil((backoff.nextRetryAtMs - now) / 1_000));
        return this.emptyCycleResult("RETRY_LATER", remainingSec);
      }
      const protocolState = await this.options.store.getProtocolState();
      if (protocolState === "UPGRADE_REQUIRED") {
        return this.emptyCycleResult("UPGRADE_REQUIRED");
      }
    }

    // 2. Phase 1: Pull incremental changes & control events first.
    const pull1 = await this.pullOnce();
    if (pull1.status !== "OK") {
      return {
        status: pull1.status,
        pulledChanges: pull1.pulledChanges,
        pushedCount: 0,
        replayedCount: 0,
        conflictCount: 0,
        terminalFailureCount: 0,
        resyncedFromSnapshot: pull1.resyncedFromSnapshot,
        revokedScopes: pull1.revokedScopes,
        hasMore: pull1.hasMore,
        ...(pull1.retryAfterSeconds !== undefined
          ? { retryAfterSeconds: pull1.retryAfterSeconds }
          : {}),
      };
    }

    // 3. Phase 2: Push pending local mutations in per-entity FIFO order.
    const push = await this.pushPending();
    if (push.status !== "OK") {
      return {
        status: push.status,
        pulledChanges: pull1.pulledChanges,
        pushedCount: push.pushedCount,
        replayedCount: push.replayedCount,
        conflictCount: push.conflictCount,
        terminalFailureCount: push.terminalFailureCount,
        resyncedFromSnapshot: pull1.resyncedFromSnapshot,
        revokedScopes: uniqueStrings([...pull1.revokedScopes, ...push.revokedScopes]),
        hasMore: Boolean(push.hasMore),
        ...(push.retryAfterSeconds !== undefined
          ? { retryAfterSeconds: push.retryAfterSeconds }
          : {}),
      };
    }

    // 4. Phase 3: Final catch-up pull to converge cursors & cross-device writes.
    const pull2 = await this.pullOnce();
    const combinedRevoked = uniqueStrings([
      ...pull1.revokedScopes,
      ...push.revokedScopes,
      ...pull2.revokedScopes,
    ]);

    if (pull2.status !== "OK") {
      return {
        status: pull2.status,
        pulledChanges: pull1.pulledChanges + pull2.pulledChanges,
        pushedCount: push.pushedCount,
        replayedCount: push.replayedCount,
        conflictCount: push.conflictCount,
        terminalFailureCount: push.terminalFailureCount,
        resyncedFromSnapshot: pull1.resyncedFromSnapshot || pull2.resyncedFromSnapshot,
        revokedScopes: combinedRevoked,
        hasMore: pull2.hasMore,
        ...(pull2.retryAfterSeconds !== undefined
          ? { retryAfterSeconds: pull2.retryAfterSeconds }
          : {}),
      };
    }

    // Full convergence succeeded -> clear backoff & persist sync metadata.
    await this.options.store.resetBackoff();
    await this.options.store.setLastSyncedAt(this.nowIso());
    await this.options.store.setAuthState("AUTHENTICATED");
    await this.options.store.setProtocolState("OK");

    return {
      status: "OK",
      pulledChanges: pull1.pulledChanges + pull2.pulledChanges,
      pushedCount: push.pushedCount,
      replayedCount: push.replayedCount,
      conflictCount: push.conflictCount,
      terminalFailureCount: push.terminalFailureCount,
      resyncedFromSnapshot: pull1.resyncedFromSnapshot || pull2.resyncedFromSnapshot,
      revokedScopes: combinedRevoked,
      hasMore: false,
    };
  }

  /**
   * Paginated commit-safe `xid8` pull (`GET /api/v1/sync/changes`) with `410 SYNC_CURSOR_EXPIRED`
   * snapshot recovery and cryptographic-erasure-first revocation ordering.
   */
  async pullOnce(): Promise<PullOutcome> {
    if (await this.options.authSessionManager.isProtectedDataLocked()) {
      const resolution = await this.options.authSessionManager.resolveLockedSessionStatus();
      return {
        status: this.mapLockedResolutionStatus(resolution),
        pulledChanges: 0,
        pagesFetched: 0,
        resyncedFromSnapshot: false,
        revokedScopes: [],
        hasMore: false,
      };
    }

    let pulledChanges = 0;
    let pagesFetched = 0;
    let resyncedFromSnapshot = false;
    const revokedScopes: string[] = [];

    while (pagesFetched < this.maxPullPages) {
      if (this.isOfflineFn()) {
        return {
          status: "OFFLINE",
          pulledChanges,
          pagesFetched,
          resyncedFromSnapshot,
          revokedScopes: uniqueStrings(revokedScopes),
          hasMore: false,
        };
      }

      if (
        !resyncedFromSnapshot &&
        (await this.options.store.requiresProtocolUpgradeResync(this.protocolVersion))
      ) {
        // Mandatory v1 -> v2 upgrade snapshot resync: never poll changes?protocol_version=2
        // with a stale bare v1 cursor (prevents silent skipping of R1.1 entities).
        const snapOutcome = await this.resyncFromSnapshot();
        revokedScopes.push(...snapOutcome.revokedScopes);
        if (snapOutcome.status !== "OK") {
          return {
            status: snapOutcome.status,
            pulledChanges,
            pagesFetched,
            resyncedFromSnapshot,
            revokedScopes: uniqueStrings(revokedScopes),
            hasMore: false,
            ...(snapOutcome.retryAfterSeconds !== undefined
              ? { retryAfterSeconds: snapOutcome.retryAfterSeconds }
              : {}),
          };
        }
        resyncedFromSnapshot = true;
        continue;
      }

      const rawCursor = await this.options.store.getCursor();
      const cursor =
        this.protocolVersion >= 3 && (rawCursor === ZERO_CURSOR || rawCursor === ZERO_CURSOR_V2)
          ? ZERO_CURSOR_V3
          : this.protocolVersion === 2 && rawCursor === ZERO_CURSOR
            ? ZERO_CURSOR_V2
            : rawCursor;
      const controlCursor = await this.options.store.getControlCursor();

      try {
        const authOutcome = await this.options.authSessionManager.executeAuthorizedApiCall(
          (accessToken) =>
            this.options.apiClient.pullSyncChanges(
              {
                cursor,
                controlCursor,
                limit: this.pullPageLimit,
                protocolVersion: this.protocolVersion,
              },
              accessToken
            )
        );

        if (!authOutcome.ok) {
          if (authOutcome.outcome === "REAUTH_REQUIRED_OFFLINE") {
            await this.options.store.setAuthState("REAUTH_REQUIRED");
            return {
              status: "REAUTH_REQUIRED",
              pulledChanges,
              pagesFetched,
              resyncedFromSnapshot,
              revokedScopes: uniqueStrings(revokedScopes),
              hasMore: false,
            };
          }
          return {
            status: authOutcome.outcome,
            pulledChanges,
            pagesFetched,
            resyncedFromSnapshot,
            revokedScopes: uniqueStrings(revokedScopes),
            hasMore: false,
          };
        }

        const body = authOutcome.data;
        if (body.has_more && compareCursor(body.next_cursor, cursor) <= 0) {
          throw new Error(
            `Sync protocol error: server returned has_more=true without advancing next_cursor (${cursor} -> ${body.next_cursor}).`
          );
        }

        // Cryptographic-erasure-first revocation order:
        // 1. Lock revoked scopes (`key_locked = 1`)
        // 2. Destroy `scope_dek` via wipe journal (`onScopeRevoked`)
        // 3. Atomically purge revoked SQLite rows, apply domain changes, advance cursors
        const erasedScopes = await this.lockAndCryptographicallyEraseRevokedScopes(
          body.entitlement_events
        );
        revokedScopes.push(...erasedScopes);

        const applied = await this.options.store.applyPullBatch({
          entitlementEvents: body.entitlement_events,
          nextControlCursor: body.next_control_cursor,
          changes: body.changes,
          nextCursor: body.next_cursor,
          hasMore: body.has_more,
        });
        revokedScopes.push(...applied.revokedScopeIds);

        if (typeof body.server_time === "string" && body.server_time.length > 0) {
          await this.options.onAuthoritativeServerTime?.({
            serverTimeUtc: body.server_time,
            source: "SYNC_CHANGES",
          });
        }

        pulledChanges += body.changes.length;
        pagesFetched += 1;

        if (!body.has_more) {
          return {
            status: "OK",
            pulledChanges,
            pagesFetched,
            resyncedFromSnapshot,
            revokedScopes: uniqueStrings(revokedScopes),
            hasMore: false,
          };
        }
      } catch (error) {
        if (error instanceof ApiTransportError) {
          const retryAfterSeconds = await this.scheduleBackoff();
          return {
            status: "OFFLINE",
            pulledChanges,
            pagesFetched,
            resyncedFromSnapshot,
            revokedScopes: uniqueStrings(revokedScopes),
            hasMore: false,
            retryAfterSeconds,
          };
        }

        if (error instanceof ApiProblemError) {
          if (error.status === 426 || error.code === "SYNC_PROTOCOL_UNSUPPORTED") {
            await this.options.store.setProtocolState("UPGRADE_REQUIRED");
            return {
              status: "UPGRADE_REQUIRED",
              pulledChanges,
              pagesFetched,
              resyncedFromSnapshot,
              revokedScopes: uniqueStrings(revokedScopes),
              hasMore: false,
            };
          }

          if (error.status === 410 || error.code === "SYNC_CURSOR_EXPIRED") {
            // Apply attached revocation/entitlement control events FIRST before snapshot fetch!
            const attachedEvents = error.entitlementEvents ?? [];
            if (attachedEvents.length > 0) {
              const erased = await this.lockAndCryptographicallyEraseRevokedScopes(attachedEvents);
              revokedScopes.push(...erased);
              const purged = await this.options.store.applyEntitlementControlEvents(
                attachedEvents,
                error.nextControlCursor ?? controlCursor
              );
              revokedScopes.push(...purged);
            } else if (error.nextControlCursor) {
              await this.options.store.applyEntitlementControlEvents([], error.nextControlCursor);
            }

            if (resyncedFromSnapshot) {
              const retryAfterSeconds = await this.scheduleBackoff();
              return {
                status: "RETRY_LATER",
                pulledChanges,
                pagesFetched,
                resyncedFromSnapshot,
                revokedScopes: uniqueStrings(revokedScopes),
                hasMore: false,
                retryAfterSeconds,
              };
            }

            const snapOutcome = await this.resyncFromSnapshot();
            revokedScopes.push(...snapOutcome.revokedScopes);
            if (snapOutcome.status !== "OK") {
              return {
                status: snapOutcome.status,
                pulledChanges,
                pagesFetched,
                resyncedFromSnapshot,
                revokedScopes: uniqueStrings(revokedScopes),
                hasMore: false,
                ...(snapOutcome.retryAfterSeconds !== undefined
                  ? { retryAfterSeconds: snapOutcome.retryAfterSeconds }
                  : {}),
              };
            }
            resyncedFromSnapshot = true;
            continue;
          }

          if (error.status === 429 || error.status >= 500) {
            const retryAfterSeconds = await this.scheduleBackoff(error.retryAfterSeconds);
            return {
              status: error.status === 429 ? "RETRY_LATER" : "OFFLINE",
              pulledChanges,
              pagesFetched,
              resyncedFromSnapshot,
              revokedScopes: uniqueStrings(revokedScopes),
              hasMore: false,
              retryAfterSeconds,
            };
          }
        }

        throw error;
      }
    }

    // Page budget reached while `has_more` is still true -> pause push until catch-up finishes.
    return {
      status: "PARTIAL_PULL",
      pulledChanges,
      pagesFetched,
      resyncedFromSnapshot,
      revokedScopes: uniqueStrings(revokedScopes),
      hasMore: true,
    };
  }

  /**
   * Fetches consistent snapshot (`GET /api/v1/sync/snapshot`), verifies RFC 8785 JCS SHA-256
   * checksum strictly before touching live tables, cryptographically erases any revoked scopes
   * missing from `authorized_scopes` FIRST, and atomically swaps via `staging_snapshot_trips`.
   */
  async resyncFromSnapshot(): Promise<{
    readonly status: SyncOutcomeStatus;
    readonly revokedScopes: readonly string[];
    readonly retryAfterSeconds?: number;
  }> {
    try {
      const authOutcome = await this.options.authSessionManager.executeAuthorizedApiCall(
        (accessToken) =>
          this.options.apiClient.getSyncSnapshot(
            { protocolVersion: this.protocolVersion },
            accessToken
          )
      );

      if (!authOutcome.ok) {
        if (authOutcome.outcome === "REAUTH_REQUIRED_OFFLINE") {
          await this.options.store.setAuthState("REAUTH_REQUIRED");
          return { status: "REAUTH_REQUIRED", revokedScopes: [] };
        }
        return { status: authOutcome.outcome, revokedScopes: [] };
      }

      const snapshot = authOutcome.data;
      if (snapshot.protocol_version !== this.protocolVersion) {
        throw new SyncChecksumError(
          `Snapshot protocol_version mismatch: requested ${this.protocolVersion}, received ${snapshot.protocol_version}.`
        );
      }
      // Verify RFC 8785 JCS checksum BEFORE locking/erasing any scopes or touching SQLite tables!
      let computed: string;
      try {
        computed = computeSnapshotChecksumForSnapshot(snapshot);
      } catch (canonError) {
        throw new SyncChecksumError(
          `Snapshot canonicalization failed: ${
            canonError instanceof Error ? canonError.message : String(canonError)
          }`
        );
      }
      if (computed !== snapshot.checksum_sha256) {
        throw new SyncChecksumError(
          `Snapshot checksum mismatch: expected ${snapshot.checksum_sha256}, computed ${computed}`
        );
      }

      // Cryptographic-erasure-first for any server-known active scopes omitted from authorized_scopes.
      const authorizedSet = new Set(snapshot.authorized_scopes.map((s) => s.scope_id));
      const missingScopes = await this.options.store.findActiveScopesMissingFrom(authorizedSet);
      const preRevokedIds: string[] = [];
      if (missingScopes.length > 0) {
        const syntheticRevocations: EntitlementEventResponseDto[] = missingScopes.map((scope) => ({
          control_seq: 0,
          control_cursor: snapshot.latest_control_cursor,
          scope_id: scope.scope_id,
          scope_version: scope.scope_version + 1,
          key_epoch: scope.key_epoch + 1,
          status: "REVOKED",
          occurred_at: snapshot.generated_at,
        }));
        const erased = await this.lockAndCryptographicallyEraseRevokedScopes(syntheticRevocations);
        preRevokedIds.push(...erased);
      }

      const applied = await this.options.store.applySnapshotResync(snapshot);
      for (const scopeId of applied.newlyRevokedScopeIds) {
        if (!preRevokedIds.includes(scopeId)) {
          await this.options.onScopeRevoked?.(scopeId);
        }
      }

      if (typeof snapshot.generated_at === "string" && snapshot.generated_at.length > 0) {
        await this.options.onAuthoritativeServerTime?.({
          serverTimeUtc: snapshot.generated_at,
          source: "SYNC_SNAPSHOT",
        });
      }

      return {
        status: "OK",
        revokedScopes: uniqueStrings([...preRevokedIds, ...applied.newlyRevokedScopeIds]),
      };
    } catch (error) {
      if (error instanceof SyncChecksumError) {
        throw error;
      }
      if (error instanceof ApiTransportError) {
        const retryAfterSeconds = await this.scheduleBackoff();
        return { status: "OFFLINE", revokedScopes: [], retryAfterSeconds };
      }
      if (error instanceof ApiProblemError) {
        if (error.status === 426 || error.code === "SYNC_PROTOCOL_UNSUPPORTED") {
          await this.options.store.setProtocolState("UPGRADE_REQUIRED");
          return { status: "UPGRADE_REQUIRED", revokedScopes: [] };
        }
        if (error.status === 429 || error.status >= 500) {
          const retryAfterSeconds = await this.scheduleBackoff(error.retryAfterSeconds);
          return {
            status: error.status === 429 ? "RETRY_LATER" : "OFFLINE",
            revokedScopes: [],
            retryAfterSeconds,
          };
        }
      }
      throw error;
    }
  }

  /**
   * Pushes local `pending_operations` in per-entity FIFO `seq ASC` order through
   * `POST /api/v1/sync/commands` (the single authoritative write path per `ADR-004`).
   */
  async pushPending(): Promise<PushOutcome> {
    if (await this.options.authSessionManager.isProtectedDataLocked()) {
      const resolution = await this.options.authSessionManager.resolveLockedSessionStatus();
      return {
        status: this.mapLockedResolutionStatus(resolution),
        pushedCount: 0,
        replayedCount: 0,
        conflictCount: 0,
        terminalFailureCount: 0,
        revokedScopes: [],
      };
    }

    let pushedCount = 0;
    let replayedCount = 0;
    let conflictCount = 0;
    let terminalFailureCount = 0;
    const revokedScopes: string[] = [];
    const deviceId = await this.resolveDeviceId();

    for (let i = 0; i < this.maxPushBatch; i += 1) {
      if (this.isOfflineFn()) {
        return {
          status: "OFFLINE",
          pushedCount,
          replayedCount,
          conflictCount,
          terminalFailureCount,
          revokedScopes: uniqueStrings(revokedScopes),
        };
      }

      const nextOp = await this.options.store.getNextUploadableOperation();
      if (!nextOp) {
        break;
      }

      const parsedPayload = JSON.parse(nextOp.payloadJson) as SyncCommandPayloadDto;

      try {
        const authOutcome = await this.options.authSessionManager.executeAuthorizedApiCall(
          (accessToken) =>
            this.options.apiClient.executeSyncCommand(
              {
                operation_id: nextOp.operationId,
                command_type: nextOp.commandType,
                entity_id: nextOp.entityId,
                base_version: nextOp.baseVersion,
                payload: parsedPayload,
                client_created_at: nextOp.clientCreatedAt,
                device_id: deviceId,
                // Always dispatch each queued op with its own stored protocol version so
                // pre-upgrade R1.0 ops replay verbatim at v1 with zero IDEMPOTENCY_MISMATCH.
                sync_protocol_version: nextOp.syncProtocolVersion,
              },
              accessToken
            )
        );

        if (!authOutcome.ok) {
          if (authOutcome.outcome === "REAUTH_REQUIRED_OFFLINE") {
            await this.options.store.setAuthState("REAUTH_REQUIRED");
            return {
              status: "REAUTH_REQUIRED",
              pushedCount,
              replayedCount,
              conflictCount,
              terminalFailureCount,
              revokedScopes: uniqueStrings(revokedScopes),
            };
          }
          return {
            status: authOutcome.outcome,
            pushedCount,
            replayedCount,
            conflictCount,
            terminalFailureCount,
            revokedScopes: uniqueStrings(revokedScopes),
          };
        }

        const ack = authOutcome.data;
        await this.options.store.applyCommandAck({
          operationId: ack.operation_id,
          entityType: ack.entity_type,
          entityId: ack.entity_id,
          committedVersion: ack.version,
          serverTrip: ack.server_trip,
          affectedEntities: ack.affected_entities,
        });
        pushedCount += 1;
        if (ack.replayed) {
          replayedCount += 1;
        }
      } catch (error) {
        if (error instanceof ApiTransportError) {
          await this.options.store.incrementRetryCount(nextOp.operationId);
          const retryAfterSeconds = await this.scheduleBackoff();
          return {
            status: "OFFLINE",
            pushedCount,
            replayedCount,
            conflictCount,
            terminalFailureCount,
            revokedScopes: uniqueStrings(revokedScopes),
            retryAfterSeconds,
          };
        }

        if (error instanceof ApiProblemError) {
          if (error.status === 426 || error.code === "SYNC_PROTOCOL_UNSUPPORTED") {
            await this.options.store.setProtocolState("UPGRADE_REQUIRED");
            return {
              status: "UPGRADE_REQUIRED",
              pushedCount,
              replayedCount,
              conflictCount,
              terminalFailureCount,
              revokedScopes: uniqueStrings(revokedScopes),
            };
          }

          if (error.status === 429 || error.status >= 500) {
            await this.options.store.incrementRetryCount(nextOp.operationId);
            const retryAfterSeconds = await this.scheduleBackoff(error.retryAfterSeconds);
            return {
              status: error.status === 429 ? "RETRY_LATER" : "OFFLINE",
              pushedCount,
              replayedCount,
              conflictCount,
              terminalFailureCount,
              revokedScopes: uniqueStrings(revokedScopes),
              retryAfterSeconds,
            };
          }

          if (error.status === 409) {
            if (error.code === "IDEMPOTENCY_IN_PROGRESS") {
              await this.options.store.incrementRetryCount(nextOp.operationId);
              const retryAfterSeconds = await this.scheduleRetryAfterOnly(
                Math.max(1, error.retryAfterSeconds ?? 1)
              );
              return {
                status: "RETRY_LATER",
                pushedCount,
                replayedCount,
                conflictCount,
                terminalFailureCount,
                revokedScopes: uniqueStrings(revokedScopes),
                retryAfterSeconds,
              };
            }

            if (error.code === "REPREVIEW_REQUIRED") {
              const serverVersion =
                error.currentPlanRevision ??
                error.currentRouteRevision ??
                error.serverVersion ??
                null;
              await this.options.store.recordConflict({
                operationId: nextOp.operationId,
                conflictKind: "REPREVIEW_REQUIRED",
                entityType: error.conflictEntityType ?? nextOp.entityType,
                serverVersion,
                serverSnapshot: error.serverSnapshot ?? null,
                serverBundle: error.serverBundle ?? null,
                impactPreview: error.impactPreview ?? null,
                ruleSetVersion: error.ruleSetVersion ?? null,
                blockingReasons: error.blockingReasons ?? null,
                detail: error.detail,
                recordedAtIso: this.nowIso(),
              });
              conflictCount += 1;
              continue;
            }

            if (error.code === "VERSION_CONFLICT") {
              const serverSnapshot = error.serverSnapshot ?? null;
              const tripSnap = isTripPayload(serverSnapshot) ? serverSnapshot : null;
              await this.options.store.recordConflict({
                operationId: nextOp.operationId,
                conflictKind: "VERSION_CONFLICT",
                entityType: error.conflictEntityType ?? nextOp.entityType,
                serverVersion: error.serverVersion ?? tripSnap?.version ?? null,
                serverSnapshot,
                serverBundle: error.serverBundle ?? null,
                detail: error.detail,
                recordedAtIso: this.nowIso(),
              });
              conflictCount += 1;
              continue;
            }

            // SYNC_OPERATION_EXPIRED (>120d), IDEMPOTENCY_MISMATCH, or other terminal 409
            await this.options.store.markOperationFailedTerminal({
              operationId: nextOp.operationId,
              errorCode: error.code,
              errorDetail: error.detail,
            });
            terminalFailureCount += 1;
            continue;
          }

          if (error.status === 403) {
            // Pull control stream first to process any scope revocation & wipe revoked scope.
            // If reconciliation did not complete cleanly (including RETRY_LATER or PARTIAL_PULL),
            // preserve the pending command and propagate the deferred outcome.
            const pullResult = await this.pullOnce();
            revokedScopes.push(...pullResult.revokedScopes);
            if (pullResult.status !== "OK") {
              return {
                status: pullResult.status,
                pushedCount,
                replayedCount,
                conflictCount,
                terminalFailureCount,
                revokedScopes: uniqueStrings(revokedScopes),
                ...(pullResult.hasMore ? { hasMore: true } : {}),
                ...(pullResult.retryAfterSeconds !== undefined
                  ? { retryAfterSeconds: pullResult.retryAfterSeconds }
                  : {}),
              };
            }
            const remaining = await this.options.store.getPendingOperation(nextOp.operationId);
            if (remaining && remaining.status === "PENDING") {
              await this.options.store.markOperationFailedTerminal({
                operationId: nextOp.operationId,
                errorCode: error.code,
                errorDetail: error.detail,
              });
              terminalFailureCount += 1;
            }
            continue;
          }

          if (error.status === 404 || error.status === 422 || error.status === 400) {
            await this.options.store.markOperationFailedTerminal({
              operationId: nextOp.operationId,
              errorCode: error.code,
              errorDetail: error.detail,
            });
            terminalFailureCount += 1;
            continue;
          }
        }

        throw error;
      }
    }

    return {
      status: "OK",
      pushedCount,
      replayedCount,
      conflictCount,
      terminalFailureCount,
      revokedScopes: uniqueStrings(revokedScopes),
    };
  }

  /**
   * Wires automatic sync & locked-session revocation resolution to connectivity restoration
   * and app foreground transitions. Returns a clean `detach()` unsubscribe function.
   */
  attachSyncTriggers(triggerOptions: AttachSyncTriggersOptions): { detach(): void } {
    let detached = false;

    const handleTrigger = async (force: boolean, trigger: SyncTrigger): Promise<void> => {
      if (detached) {
        return;
      }
      const wasOffline = this.isOfflineFn();
      const offlineNow = await triggerOptions.connectivityMonitor.isCurrentlyOffline();
      if (detached) {
        return;
      }
      // Update cached offline state before checking `isOfflineFn()` so a missed native
      // connectivity event cannot trap foreground recovery in a stale offline state.
      triggerOptions.onConnectivityResolved?.(offlineNow);
      if (offlineNow || this.isOfflineFn()) {
        return;
      }
      if (await this.options.authSessionManager.isProtectedDataLocked()) {
        const resolution = await this.options.authSessionManager.resolveLockedSessionStatus();
        if (!detached) {
          triggerOptions.onLockedStatusResolved?.(resolution);
        }
        return;
      }
      const effectiveForce = force || wasOffline;
      const effectiveTrigger: SyncTrigger =
        wasOffline && trigger === "foreground" ? "connectivity" : trigger;
      const result = await this.syncOnce({ force: effectiveForce, trigger: effectiveTrigger });
      if (!detached) {
        triggerOptions.onCycleComplete?.(result);
      }
    };

    const unsubscribeConnectivity = triggerOptions.connectivityMonitor.subscribe((isOffline) => {
      if (!isOffline) {
        void handleTrigger(true, "connectivity").catch(() => undefined);
      }
    });

    const appStateSubscription = triggerOptions.appState?.addEventListener(
      "change",
      (nextState) => {
        if (nextState === "active") {
          void handleTrigger(false, "foreground").catch(() => undefined);
        }
      }
    );

    return {
      detach: () => {
        detached = true;
        unsubscribeConnectivity();
        appStateSubscription?.remove();
      },
    };
  }
}
