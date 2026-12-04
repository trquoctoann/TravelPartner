/**
 * Production R1.0 Mobile Auth Session Lifecycle Manager (plan v1.5 §2.5 & §5.4).
 *
 * Coordinates:
 * - Proactive (within 60s of `exp` while online) & reactive single-flight token refresh on
 *   `401 UNAUTHENTICATED` (strictly NEVER on `401 SESSION_REVOKED`)
 * - Lifecycle generation fencing & serialized state mutations so delayed async auth responses
 *   from a prior account/session can never overwrite tokens or trigger locks/wipes after
 *   logout or account switch
 * - Offline expiry / transient refresh failure preserving readable encrypted SQLCipher drafts
 * - Online terminal refresh rejection (including post-`logout?scope=global`) -> crash-safe
 *   write-ahead `auth_lock_marker.json` -> unconditional protected-data lock (`VAULT_LOCKED`,
 *   SQLCipher closed) -> immediate `POST /api/v1/account/session-status` revocation resolution
 * - Post-reauth `POST /api/v1/account/bootstrap` `(account_id, session_epoch)` 3-way resolution
 * - Immediate full cryptographic wipe on `401 SESSION_REVOKED` with durable
 *   `pending_credential_cleanup.json` fencing whenever `clearSessionTokens()` fails
 * - Explicit current-device logout (best-effort backend + GoTrue revoke + unconditional wipe)
 * - Global `revoke-all` (`AC-NFR-10`)
 */

import type { TravelPartnerApiClient } from "../api/client";
import {
  ApiProblemError,
  ApiTransportError,
  type BootstrapAccountRequestDto,
  type BootstrapAccountResponseDto,
  type RevokeAllSessionsResponseDto,
} from "../api/errors";
import type { ExpoFileSystemPort } from "../security/contracts";
import { base64ToBytes, bytesToHex, utf8Decode } from "../security/primitives";
import {
  type AuthLockMarker,
  clearAuthLockMarker,
  clearPendingCredentialCleanup,
  engageProtectedDataLock,
  persistPendingCredentialCleanupAtomically,
  readAuthLockMarkerFailClosed,
  readPendingCredentialCleanupFailClosed,
} from "../security/startupBootstrap";
import type { SessionTokenStore } from "../security/tokenStore";
import {
  AuthProviderError,
  type AuthProviderClient,
  type AuthSessionTokens,
} from "./authClient";

export const PROACTIVE_REFRESH_WINDOW_SECONDS = 60;

export type AccountWipeReason = "LOGOUT" | "REMOTE_SESSION_REVOKED" | "ACCOUNT_SWITCH";

export type RefreshSessionOutcome =
  | { readonly status: "REFRESHED"; readonly tokens: AuthSessionTokens }
  | { readonly status: "TRANSIENT_OFFLINE" }
  | { readonly status: "NO_REFRESH_TOKEN" }
  | { readonly status: "LOCKED_REAUTH_REQUIRED"; readonly retryStatusLater: boolean }
  | { readonly status: "WIPED_SESSION_REVOKED" }
  | { readonly status: "STALE_SESSION" };

export type LockedSessionResolution =
  | { readonly status: "WIPED_SESSION_REVOKED" }
  | { readonly status: "LOCKED_EXPIRED_NOT_REVOKED" }
  | { readonly status: "LOCKED_REAUTH_REQUIRED" }
  | { readonly status: "LOCKED_STATUS_RETRY_PENDING" }
  | { readonly status: "STALE_SESSION" };

export type AuthorizedApiCallOutcome<T> =
  | { readonly ok: true; readonly data: T }
  | { readonly ok: false; readonly outcome: "REAUTH_REQUIRED_OFFLINE" }
  | { readonly ok: false; readonly outcome: "LOCKED_REAUTH_REQUIRED" }
  | { readonly ok: false; readonly outcome: "WIPED_SESSION_REVOKED" }
  | { readonly ok: false; readonly outcome: "STALE_SESSION" };

export type PostReauthOutcomeKind =
  | "AUTHENTICATED"
  | "UNLOCKED_PRESERVED_DRAFTS"
  | "WIPED_EPOCH_ADVANCED"
  | "ACCOUNT_SWITCHED_AND_WIPED"
  | "WIPED_AND_REINITIALIZED";

export type RevokeAllOutcome =
  | { readonly status: "REVOKED_AND_WIPED"; readonly response: RevokeAllSessionsResponseDto }
  | { readonly status: "WIPED_SESSION_REVOKED" }
  | { readonly status: "LOCKED_REAUTH_REQUIRED" }
  | { readonly status: "REAUTH_REQUIRED_OFFLINE" }
  | { readonly status: "STALE_SESSION" };

export interface PostReauthBootstrapResult {
  readonly outcome: PostReauthOutcomeKind;
  readonly bootstrap: BootstrapAccountResponseDto;
}

export interface AuthSessionManagerOptions {
  readonly authClient: AuthProviderClient;
  readonly apiClient: TravelPartnerApiClient;
  readonly tokenStore: SessionTokenStore;
  readonly fileSystem: ExpoFileSystemPort;
  readonly isOffline?: () => boolean;
  readonly nowMs?: () => number;
  readonly generateNonceHex?: () => Promise<string> | string;
  readonly getKnownAccountContext: () => Promise<{
    readonly accountId: string;
    readonly sessionEpoch: number;
  } | null>;
  /**
   * Unconditionally zeroizes RAM keys (`vault.lock()`), closes SQLCipher, clears query caches,
   * and routes UI to LockedReauthScreen (zero cached Trip/Account PII visible).
   */
  readonly onLockProtectedData: (marker: AuthLockMarker | null) => Promise<void> | void;
  /**
   * Executes full cryptographic account wipe (`EncryptedAccountVault.wipeAccount(reason, { onCloseDb })`)
   * for `targetAccountId`.
   */
  readonly onWipeAccountData: (
    targetAccountId: string,
    reason: AccountWipeReason
  ) => Promise<void>;
  /**
   * Clears in-memory TanStack Query caches & resets UI auth state after full wipe completes.
   */
  readonly onAfterWipeCleared?: (reason: AccountWipeReason) => Promise<void> | void;
  /**
   * Opens or unlocks the target account's encrypted SQLCipher DB and persists `account_profile`.
   */
  readonly onAccountSessionReady?: (params: {
    readonly bootstrap: BootstrapAccountResponseDto;
    readonly outcome: PostReauthOutcomeKind;
  }) => Promise<void>;
}

/**
 * Extracts numeric `exp` claim (seconds since Unix epoch) from a JWT payload strictly for
 * deciding proactive refresh timing — never trusted for authorization or signature validity.
 */
export function decodeJwtExpEpochSec(token: string): number | null {
  const parts = token.trim().split(".");
  if (parts.length !== 3) {
    return null;
  }
  const payloadSeg = parts[1];
  if (!payloadSeg) {
    return null;
  }
  try {
    const normalized = payloadSeg.replace(/-/g, "+").replace(/_/g, "/");
    const padLen = (4 - (normalized.length % 4)) % 4;
    const raw = utf8Decode(base64ToBytes(normalized + "=".repeat(padLen)));
    const parsed: unknown = JSON.parse(raw);
    if (
      typeof parsed === "object" &&
      parsed !== null &&
      !Array.isArray(parsed) &&
      typeof (parsed as Record<string, unknown>).exp === "number" &&
      Number.isFinite((parsed as Record<string, unknown>).exp)
    ) {
      return Math.floor((parsed as Record<string, unknown>).exp as number);
    }
    return null;
  } catch {
    return null;
  }
}

function defaultNonceHex(): string {
  const bytes = new Uint8Array(8);
  const now = Date.now();
  for (let i = 0; i < 8; i += 1) {
    bytes[i] = ((now >>> (i * 4)) ^ Math.floor(Math.random() * 256)) & 0xff;
  }
  return bytesToHex(bytes);
}

export class AuthSessionManager {
  private readonly isOfflineFn: () => boolean;
  private readonly nowMsFn: () => number;
  private readonly nonceFn: () => Promise<string> | string;

  private lifecycleGeneration = 0;
  private lastWipedGeneration: number | null = null;
  private stateMutex: Promise<void> = Promise.resolve();

  private inFlightRefresh: {
    readonly generation: number;
    readonly promise: Promise<RefreshSessionOutcome>;
  } | null = null;
  private inFlightLockedResolution: {
    readonly generation: number;
    readonly promise: Promise<LockedSessionResolution>;
  } | null = null;
  private inFlightWipe: Promise<void> | null = null;

  constructor(private readonly options: AuthSessionManagerOptions) {
    this.isOfflineFn = options.isOffline ?? (() => false);
    this.nowMsFn = options.nowMs ?? (() => Date.now());
    this.nonceFn = options.generateNonceHex ?? defaultNonceHex;
  }

  private nowIso(): string {
    return new Date(this.nowMsFn()).toISOString();
  }

  private nowEpochSec(): number {
    return Math.floor(this.nowMsFn() / 1000);
  }

  /**
   * Advances the monotonic session lifecycle generation and detaches any prior in-flight
   * refresh or locked-status promise so stale async responses cannot cross account boundaries.
   */
  private advanceLifecycleGeneration(): number {
    this.lifecycleGeneration += 1;
    this.inFlightRefresh = null;
    this.inFlightLockedResolution = null;
    return this.lifecycleGeneration;
  }

  /**
   * FIFO critical section serializing local token/lock/wipe mutations so a delayed async
   * refresh can never interleave its writes with `completeSignInBootstrap()` or wipe.
   * Network calls always execute outside this mutex.
   */
  private withLifecycleMutex<T>(operation: () => Promise<T>): Promise<T> {
    const previous = this.stateMutex;
    let release!: () => void;
    this.stateMutex = new Promise<void>((resolve) => {
      release = resolve;
    });
    return previous
      .catch(() => undefined)
      .then(() => operation())
      .finally(() => {
        release();
      });
  }

  private staleOutcomeFor(capturedGen: number): "WIPED_SESSION_REVOKED" | "STALE_SESSION" {
    return this.lastWipedGeneration === capturedGen ? "WIPED_SESSION_REVOKED" : "STALE_SESSION";
  }

  /**
   * Returns true if a durable `auth_lock_marker.json` OR `pending_credential_cleanup.json`
   * (valid OR corrupt) is present on disk, meaning protected storage is blocked and callers
   * MUST NOT query encrypted local tables.
   */
  async isProtectedDataLocked(): Promise<boolean> {
    const [lockRead, cleanupRead] = await Promise.all([
      readAuthLockMarkerFailClosed(this.options.fileSystem),
      readPendingCredentialCleanupFailClosed(this.options.fileSystem),
    ]);
    return lockRead.locked || cleanupRead.pending;
  }

  /**
   * Single-flight token refresh with lifecycle-generation fencing, crash-safe write-ahead
   * protected-data lock, and immediate `POST /api/v1/account/session-status` resolution on
   * terminal refresh rejection.
   *
   * Strictly NEVER invoked on `401 SESSION_REVOKED`.
   */
  async refreshAccessToken(): Promise<RefreshSessionOutcome> {
    const capturedGen = this.lifecycleGeneration;
    if (this.inFlightRefresh && this.inFlightRefresh.generation === capturedGen) {
      return this.inFlightRefresh.promise;
    }
    const promise = this.executeSingleFlightRefresh(capturedGen).finally(() => {
      if (this.inFlightRefresh?.promise === promise) {
        this.inFlightRefresh = null;
      }
    });
    this.inFlightRefresh = { generation: capturedGen, promise };
    return promise;
  }

  private async executeSingleFlightRefresh(capturedGen: number): Promise<RefreshSessionOutcome> {
    const snapshot = await this.withLifecycleMutex(async () => {
      if (this.lifecycleGeneration !== capturedGen) {
        return { kind: "STALE" as const };
      }
      if (await this.isProtectedDataLocked()) {
        return { kind: "LOCKED" as const };
      }
      const refreshToken = await this.options.tokenStore.getRefreshToken();
      if (!refreshToken) {
        return { kind: "NO_REFRESH_TOKEN" as const };
      }
      const activeAccountId = await this.options.tokenStore.getActiveAccountId();
      return { kind: "READY" as const, refreshToken, activeAccountId };
    });

    if (snapshot.kind === "STALE") {
      return { status: this.staleOutcomeFor(capturedGen) };
    }
    if (snapshot.kind === "LOCKED") {
      const resolution = await this.resolveLockedSessionStatus(capturedGen);
      if (resolution.status === "WIPED_SESSION_REVOKED") {
        return { status: "WIPED_SESSION_REVOKED" };
      }
      if (resolution.status === "STALE_SESSION") {
        return { status: this.staleOutcomeFor(capturedGen) };
      }
      return {
        status: "LOCKED_REAUTH_REQUIRED",
        retryStatusLater: resolution.status === "LOCKED_STATUS_RETRY_PENDING",
      };
    }
    if (snapshot.kind === "NO_REFRESH_TOKEN") {
      return { status: "NO_REFRESH_TOKEN" };
    }
    if (this.isOfflineFn()) {
      return { status: "TRANSIENT_OFFLINE" };
    }

    const { refreshToken, activeAccountId: capturedAccountId } = snapshot;

    try {
      const tokens = await this.options.authClient.refreshSession(refreshToken);

      // Commit rotated tokens ONLY inside mutex after re-verifying lifecycle generation,
      // active account boundary, and refresh_token identity.
      const committed = await this.withLifecycleMutex(async (): Promise<boolean> => {
        if (this.lifecycleGeneration !== capturedGen) {
          return false;
        }
        if (await this.isProtectedDataLocked()) {
          return false;
        }
        const currentAccountId = await this.options.tokenStore.getActiveAccountId();
        if (capturedAccountId !== null && currentAccountId !== capturedAccountId) {
          return false;
        }
        const currentRefreshToken = await this.options.tokenStore.getRefreshToken();
        if (currentRefreshToken !== refreshToken) {
          return false;
        }
        // Persist rotated refresh_token first so a crash before setAccessToken never loses it.
        await this.options.tokenStore.setRefreshToken(tokens.refreshToken);
        await this.options.tokenStore.setAccessToken(tokens.accessToken);
        return true;
      });

      if (!committed) {
        return { status: this.staleOutcomeFor(capturedGen) };
      }
      return { status: "REFRESHED", tokens };
    } catch (error) {
      if (this.lifecycleGeneration !== capturedGen) {
        return { status: this.staleOutcomeFor(capturedGen) };
      }
      if (error instanceof AuthProviderError) {
        if (error.isTerminalRefreshRejection) {
          return this.handleTerminalRefreshRejection(capturedGen, capturedAccountId, refreshToken);
        }
        if (error.isTransient || error.kind === "RATE_LIMITED") {
          return { status: "TRANSIENT_OFFLINE" };
        }
      }
      // Treat non-terminal unexpected transport errors as transient offline rather than
      // erroneously wiping offline user drafts.
      return { status: "TRANSIENT_OFFLINE" };
    }
  }

  /**
   * Step 1 + Step 2 of plan v1.5 §2.5 upon online terminal refresh rejection:
   * 1. Under lifecycle fence, atomically persist `auth_lock_marker.json` FIRST -> delete
   *    `refresh_token` -> unconditionally lock vault, close SQLCipher, clear caches, route to
   *    LockedReauthScreen.
   * 2. Immediately call `POST /api/v1/account/session-status` with the expired signed JWT.
   */
  private async handleTerminalRefreshRejection(
    capturedGen: number,
    capturedAccountId: string | null,
    capturedRefreshToken: string
  ): Promise<RefreshSessionOutcome> {
    const lockedByUs = await this.withLifecycleMutex(async (): Promise<boolean> => {
      if (this.lifecycleGeneration !== capturedGen) {
        return false;
      }
      const storedAccountId = await this.options.tokenStore.getActiveAccountId().catch(() => null);
      if (capturedAccountId !== null && storedAccountId !== capturedAccountId) {
        return false;
      }
      const currentRefreshToken = await this.options.tokenStore.getRefreshToken().catch(() => null);
      if (currentRefreshToken !== null && currentRefreshToken !== capturedRefreshToken) {
        return false;
      }

      const knownCtx = await this.options.getKnownAccountContext().catch(() => null);
      const candidateAccountId = knownCtx?.accountId ?? storedAccountId ?? "unknown";
      const safeAccountId =
        /^[A-Za-z0-9_-]{1,128}$/.test(candidateAccountId) && !candidateAccountId.startsWith("eyJ")
          ? candidateAccountId
          : "unknown";
      const safeEpoch =
        knownCtx && Number.isInteger(knownCtx.sessionEpoch) && knownCtx.sessionEpoch >= 1
          ? knownCtx.sessionEpoch
          : 1;
      const marker: AuthLockMarker = {
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: safeAccountId,
        session_epoch: safeEpoch,
        locked_at_utc: this.nowIso(),
      };
      const nonceHex = await this.nonceFn();

      try {
        await engageProtectedDataLock({
          fileSystem: this.options.fileSystem,
          tokenStore: this.options.tokenStore,
          marker,
          nonceHex,
          onAfterMarkerPersisted: () => this.options.onLockProtectedData(marker),
        });
      } catch {
        // If clearRefreshToken() rejected AFTER atomic marker persistence, `onLockProtectedData`
        // ALREADY executed in engageProtectedDataLock's finally block; check whether marker is on
        // disk and ensure in-memory lock ran even if marker persistence itself failed.
        const lockCheck = await readAuthLockMarkerFailClosed(this.options.fileSystem);
        if (!lockCheck.locked) {
          await this.options.onLockProtectedData(null);
        }
      }
      return true;
    });

    if (!lockedByUs || this.lifecycleGeneration !== capturedGen) {
      return { status: this.staleOutcomeFor(capturedGen) };
    }

    // Step 2: Resolve revocation immediately against FastAPI using the expired signed access_token.
    const resolution = await this.resolveLockedSessionStatus(capturedGen);
    if (resolution.status === "WIPED_SESSION_REVOKED") {
      return { status: "WIPED_SESSION_REVOKED" };
    }
    if (resolution.status === "STALE_SESSION") {
      return { status: this.staleOutcomeFor(capturedGen) };
    }
    return {
      status: "LOCKED_REAUTH_REQUIRED",
      retryStatusLater: resolution.status === "LOCKED_STATUS_RETRY_PENDING",
    };
  }

  /**
   * Step 2 of plan v1.5 §2.5 (invoked immediately after terminal refresh rejection AND retried
   * on foreground/reconnect whenever locked with a retained expired `access_token` or pending
   * credential cleanup). Coalesced single-flight per lifecycle generation.
   */
  async resolveLockedSessionStatus(expectedGen?: number): Promise<LockedSessionResolution> {
    const capturedGen = expectedGen ?? this.lifecycleGeneration;
    if (this.lifecycleGeneration !== capturedGen) {
      return { status: this.staleOutcomeFor(capturedGen) };
    }
    if (
      this.inFlightLockedResolution &&
      this.inFlightLockedResolution.generation === capturedGen
    ) {
      return this.inFlightLockedResolution.promise;
    }
    const promise = this.executeLockedSessionStatusCheck(capturedGen).finally(() => {
      if (this.inFlightLockedResolution?.promise === promise) {
        this.inFlightLockedResolution = null;
      }
    });
    this.inFlightLockedResolution = { generation: capturedGen, promise };
    return promise;
  }

  private async executeLockedSessionStatusCheck(
    capturedGen: number
  ): Promise<LockedSessionResolution> {
    // 1. If a prior wipe left durable pending_credential_cleanup.json due to crash or SecureStore
    //    failure, recover BOTH data wipe and credential deletion before clearing markers.
    const cleanupOutcome = await this.withLifecycleMutex(
      async (): Promise<"NONE" | "COMPLETED" | "RETRY_PENDING" | "STALE"> => {
        if (this.lifecycleGeneration !== capturedGen) {
          return "STALE";
        }
        const pendingCleanup = await readPendingCredentialCleanupFailClosed(
          this.options.fileSystem
        );
        if (!pendingCleanup.pending) {
          return "NONE";
        }
        try {
          const reason = pendingCleanup.marker?.reason ?? "REMOTE_SESSION_REVOKED";
          const lockRead = await readAuthLockMarkerFailClosed(this.options.fileSystem);
          const activeAccountId = await this.options.tokenStore
            .getActiveAccountId()
            .catch(() => null);
          const targetIds = [
            ...new Set(
              [
                pendingCleanup.marker?.target_account_id ?? null,
                lockRead.marker && lockRead.marker.account_id !== "unknown"
                  ? lockRead.marker.account_id
                  : null,
                activeAccountId,
              ].filter((id): id is string => Boolean(id && id !== "unknown"))
            ),
          ];
          for (const targetId of targetIds) {
            await this.options.onWipeAccountData(targetId, reason);
          }
          await this.options.tokenStore.clearSessionTokens();
          await clearAuthLockMarker(this.options.fileSystem);
          await clearPendingCredentialCleanup(this.options.fileSystem);
          this.lastWipedGeneration = capturedGen;
          await this.options.onAfterWipeCleared?.(reason);
          return "COMPLETED";
        } catch {
          return "RETRY_PENDING";
        }
      }
    );

    if (cleanupOutcome === "STALE") {
      return { status: this.staleOutcomeFor(capturedGen) };
    }
    if (cleanupOutcome === "COMPLETED") {
      return { status: "WIPED_SESSION_REVOKED" };
    }
    if (cleanupOutcome === "RETRY_PENDING") {
      return { status: "LOCKED_STATUS_RETRY_PENDING" };
    }

    const tokenSnapshot = await this.withLifecycleMutex(async () => {
      if (this.lifecycleGeneration !== capturedGen) {
        return { kind: "STALE" as const };
      }
      const expiredAccessToken = await this.options.tokenStore.getAccessToken();
      const activeAccountId = await this.options.tokenStore.getActiveAccountId();
      return { kind: "OK" as const, expiredAccessToken, activeAccountId };
    });

    if (tokenSnapshot.kind === "STALE") {
      return { status: this.staleOutcomeFor(capturedGen) };
    }
    const { expiredAccessToken, activeAccountId: capturedAccountId } = tokenSnapshot;
    if (!expiredAccessToken) {
      return { status: "LOCKED_REAUTH_REQUIRED" };
    }
    if (this.isOfflineFn()) {
      return { status: "LOCKED_STATUS_RETRY_PENDING" };
    }

    try {
      await this.options.apiClient.checkAccountSessionStatus(expiredAccessToken);
      // 200 EXPIRED_NOT_REVOKED: delete expired access_token under lifecycle fence, stay locked
      // until owner signs back in (encrypted SQLCipher DB remains safely locked on disk).
      const clearResult = await this.withLifecycleMutex(
        async (): Promise<"CLEARED" | "STALE" | "RETRY"> => {
          if (this.lifecycleGeneration !== capturedGen) {
            return "STALE";
          }
          const currentAccess = await this.options.tokenStore.getAccessToken().catch(() => null);
          if (currentAccess !== expiredAccessToken) {
            return "STALE";
          }
          try {
            await this.options.tokenStore.clearAccessToken();
            return "CLEARED";
          } catch {
            return "RETRY";
          }
        }
      );
      if (clearResult === "STALE") {
        return { status: this.staleOutcomeFor(capturedGen) };
      }
      if (clearResult === "RETRY") {
        return { status: "LOCKED_STATUS_RETRY_PENDING" };
      }
      return { status: "LOCKED_EXPIRED_NOT_REVOKED" };
    } catch (error) {
      if (this.lifecycleGeneration !== capturedGen) {
        return { status: this.staleOutcomeFor(capturedGen) };
      }
      if (error instanceof ApiProblemError) {
        if (error.code === "SESSION_REVOKED") {
          // Confirmed revoked session / global revoke-all -> immediate full cryptographic wipe!
          try {
            const wiped = await this.executeFullAccountWipeInternal(
              "REMOTE_SESSION_REVOKED",
              capturedAccountId ?? undefined,
              capturedGen
            );
            return { status: wiped ? "WIPED_SESSION_REVOKED" : this.staleOutcomeFor(capturedGen) };
          } catch {
            // Credential deletion failed; pending_credential_cleanup.json + auth_lock_marker.json
            // remain durably on disk so access stays blocked and retries cleanup later.
            return { status: "LOCKED_STATUS_RETRY_PENDING" };
          }
        }
        if (error.status === 401 || error.status === 403) {
          // Non-revoked rejection (e.g., JWT expired > 180d or malformed): delete unusable token
          // under fence, stay fail-closed LOCKED for owner sign-in or explicit wipe.
          const cleared = await this.withLifecycleMutex(async (): Promise<boolean> => {
            if (this.lifecycleGeneration !== capturedGen) {
              return false;
            }
            const currentAccess = await this.options.tokenStore.getAccessToken().catch(() => null);
            if (currentAccess === expiredAccessToken) {
              await this.options.tokenStore.clearAccessToken().catch(() => undefined);
            }
            return true;
          });
          return { status: cleared ? "LOCKED_REAUTH_REQUIRED" : this.staleOutcomeFor(capturedGen) };
        }
        if (error.status >= 500) {
          // Transient backend outage: retain expired access_token solely to retry session-status.
          return { status: "LOCKED_STATUS_RETRY_PENDING" };
        }
      }
      if (error instanceof ApiTransportError) {
        return { status: "LOCKED_STATUS_RETRY_PENDING" };
      }
      return { status: "LOCKED_STATUS_RETRY_PENDING" };
    }
  }

  /**
   * Step 3 of plan v1.5 §2.5 (and standard online sign-in):
   * Bootstraps the freshly authenticated session against FastAPI BEFORE touching local locked
   * state, advances the session lifecycle generation to fence out any prior account's async
   * work, and enforces 3-way `(account_id, session_epoch)` verification.
   */
  async completeSignInBootstrap(params: {
    readonly tokens: AuthSessionTokens;
    readonly requestBody?: BootstrapAccountRequestDto;
  }): Promise<PostReauthBootstrapResult> {
    // 1. Validate new tokens and resolve canonical (account_id, session_epoch) on server FIRST.
    const bootstrap = await this.options.apiClient.bootstrapAccount(
      params.requestBody ?? {},
      params.tokens.accessToken
    );

    return this.withLifecycleMutex(async () => {
      // Fence out ALL in-flight async auth work from any prior session/account immediately.
      this.advanceLifecycleGeneration();
      this.lastWipedGeneration = null;

      // If a previous wipe left pending cleanup intent, complete BOTH data wipe and credential
      // deletion BEFORE writing new credentials (fail closed if either step fails).
      const pendingCleanup = await readPendingCredentialCleanupFailClosed(this.options.fileSystem);
      if (pendingCleanup.pending) {
        const reason = pendingCleanup.marker?.reason ?? "REMOTE_SESSION_REVOKED";
        const preLock = await readAuthLockMarkerFailClosed(this.options.fileSystem);
        const preAccountId = await this.options.tokenStore.getActiveAccountId().catch(() => null);
        const cleanupTargets = [
          ...new Set(
            [
              pendingCleanup.marker?.target_account_id ?? null,
              preLock.marker && preLock.marker.account_id !== "unknown"
                ? preLock.marker.account_id
                : null,
              preAccountId,
              ...(pendingCleanup.corrupt ? [bootstrap.account_id] : []),
            ].filter((id): id is string => Boolean(id && id !== "unknown"))
          ),
        ];
        for (const targetId of cleanupTargets) {
          await this.options.onWipeAccountData(targetId, reason);
        }
        await this.options.tokenStore.clearSessionTokens();
        await clearPendingCredentialCleanup(this.options.fileSystem);
      }

      const lockRead = await readAuthLockMarkerFailClosed(this.options.fileSystem);
      const priorAccountId = await this.options.tokenStore.getActiveAccountId();
      let outcome: PostReauthOutcomeKind = "AUTHENTICATED";

      if (lockRead.locked) {
        if (lockRead.corrupt || !lockRead.marker || lockRead.marker.account_id === "unknown") {
          // Corrupt or incomplete lock marker -> wipe both prior and target account fail-safe
          // because local DB epoch cannot be verified.
          const wipeTargets = [
            ...new Set(
              [priorAccountId, bootstrap.account_id].filter((v): v is string => Boolean(v))
            ),
          ];
          for (const targetId of wipeTargets) {
            await this.options.onWipeAccountData(targetId, "REMOTE_SESSION_REVOKED");
          }
          await clearAuthLockMarker(this.options.fileSystem);
          outcome = "WIPED_AND_REINITIALIZED";
        } else if (bootstrap.account_id !== lockRead.marker.account_id) {
          await this.options.onWipeAccountData(lockRead.marker.account_id, "ACCOUNT_SWITCH");
          if (priorAccountId && priorAccountId !== lockRead.marker.account_id) {
            await this.options.onWipeAccountData(priorAccountId, "ACCOUNT_SWITCH");
          }
          await clearAuthLockMarker(this.options.fileSystem);
          outcome = "ACCOUNT_SWITCHED_AND_WIPED";
        } else if (bootstrap.session_epoch !== lockRead.marker.session_epoch) {
          // Epoch changed while locked (e.g. global revoke-all) -> wipe stale local DB/vault!
          await this.options.onWipeAccountData(
            lockRead.marker.account_id,
            "REMOTE_SESSION_REVOKED"
          );
          await clearAuthLockMarker(this.options.fileSystem);
          outcome =
            bootstrap.session_epoch > lockRead.marker.session_epoch
              ? "WIPED_EPOCH_ADVANCED"
              : "WIPED_AND_REINITIALIZED";
        } else {
          // Exact matching (account_id, session_epoch) -> clear lock, unlock preserved DB!
          await clearAuthLockMarker(this.options.fileSystem);
          outcome = "UNLOCKED_PRESERVED_DRAFTS";
        }
      } else if (priorAccountId && priorAccountId !== bootstrap.account_id) {
        await this.options.onWipeAccountData(priorAccountId, "ACCOUNT_SWITCH");
        outcome = "ACCOUNT_SWITCHED_AND_WIPED";
      } else {
        const knownCtx = await this.options.getKnownAccountContext().catch(() => null);
        if (
          knownCtx &&
          knownCtx.accountId === bootstrap.account_id &&
          knownCtx.sessionEpoch !== bootstrap.session_epoch
        ) {
          // Global revoke-all occurred while device was offline-expired (REAUTH_REQUIRED).
          await this.options.onWipeAccountData(bootstrap.account_id, "REMOTE_SESSION_REVOKED");
          outcome =
            bootstrap.session_epoch > knownCtx.sessionEpoch
              ? "WIPED_EPOCH_ADVANCED"
              : "WIPED_AND_REINITIALIZED";
        }
      }

      await this.options.tokenStore.setRefreshToken(params.tokens.refreshToken);
      await this.options.tokenStore.setAccessToken(params.tokens.accessToken);
      await this.options.tokenStore.setActiveAccountId(bootstrap.account_id);

      await this.options.onAccountSessionReady?.({ bootstrap, outcome });
      return { outcome, bootstrap };
    });
  }

  /**
   * Executes an authenticated FastAPI operation with:
   * - Session-bound access token dispatch verified synchronously against `lifecycleGeneration`
   *   immediately before invoking `operation(boundAccessToken)` so a concurrent account switch
   *   during token reads can never dispatch Account A's payload with Account B's credentials
   * - Proactive single-flight refresh when online & within 60s of `exp`
   * - Immediate full wipe (zero refresh) on `401 SESSION_REVOKED`
   * - Single-flight reactive refresh & single retry on `401 UNAUTHENTICATED`
   */
  async executeAuthorizedApiCall<T>(
    operation: (boundAccessToken: string) => Promise<T>
  ): Promise<AuthorizedApiCallOutcome<T>> {
    const capturedGen = this.lifecycleGeneration;

    // Check if already locked / pending credential cleanup before issuing normal domain traffic.
    if (await this.isProtectedDataLocked()) {
      const res = await this.resolveLockedSessionStatus(capturedGen);
      if (res.status === "WIPED_SESSION_REVOKED") {
        return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
      }
      if (res.status === "STALE_SESSION") {
        return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
      }
      return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
    }

    const capturedAccountId = await this.options.tokenStore.getActiveAccountId();
    const initialToken = await this.options.tokenStore.getAccessToken();
    if (this.lifecycleGeneration !== capturedGen) {
      return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
    }
    if (!initialToken) {
      return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
    }

    let boundAccessToken = initialToken;
    const exp = decodeJwtExpEpochSec(initialToken);
    if (exp !== null && exp <= this.nowEpochSec() && this.isOfflineFn()) {
      return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
    }
    if (
      exp !== null &&
      exp - this.nowEpochSec() <= PROACTIVE_REFRESH_WINDOW_SECONDS &&
      !this.isOfflineFn()
    ) {
      const proactive = await this.refreshAccessToken();
      if (proactive.status === "WIPED_SESSION_REVOKED") {
        return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
      }
      if (proactive.status === "STALE_SESSION") {
        return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
      }
      if (proactive.status === "LOCKED_REAUTH_REQUIRED") {
        return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
      }
      if (proactive.status === "REFRESHED") {
        boundAccessToken = proactive.tokens.accessToken;
      } else if (
        (proactive.status === "TRANSIENT_OFFLINE" || proactive.status === "NO_REFRESH_TOKEN") &&
        exp <= this.nowEpochSec()
      ) {
        return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
      }
    }

    // Re-read token only if proactive refresh did not already hand us the rotated token;
    // then verify lifecycleGeneration & activeAccountId SYNCHRONOUSLY immediately before dispatch!
    const currentAccountId = await this.options.tokenStore.getActiveAccountId();
    const latestAccessToken = await this.options.tokenStore.getAccessToken();
    if (
      this.lifecycleGeneration !== capturedGen ||
      (capturedAccountId !== null && currentAccountId !== capturedAccountId)
    ) {
      return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
    }
    boundAccessToken = latestAccessToken ?? boundAccessToken;
    if (!boundAccessToken) {
      return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
    }

    const tokenUsedForAttempt = boundAccessToken;
    try {
      // Zero awaits between the synchronous lifecycle check above and invoking operation(boundToken).
      const data = await operation(tokenUsedForAttempt);
      if (this.lifecycleGeneration !== capturedGen) {
        return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
      }
      return { ok: true, data };
    } catch (error) {
      if (this.lifecycleGeneration !== capturedGen) {
        return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
      }
      if (!(error instanceof ApiProblemError) || error.status !== 401) {
        throw error;
      }

      // CRITICAL: 401 SESSION_REVOKED NEVER triggers token refresh -> immediate full wipe!
      if (error.code === "SESSION_REVOKED") {
        try {
          const wiped = await this.executeFullAccountWipeInternal(
            "REMOTE_SESSION_REVOKED",
            capturedAccountId ?? undefined,
            capturedGen
          );
          if (wiped) {
            return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
          }
          if (await this.isProtectedDataLocked()) {
            return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
          }
          return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
        } catch {
          return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
        }
      }

      // If another concurrent caller already initiated a revocation wipe or engaged the durable
      // protected-data lock while this request was in flight, converge fail-closed immediately.
      if (this.inFlightWipe) {
        await this.inFlightWipe.catch(() => undefined);
        return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
      }
      if (await this.isProtectedDataLocked()) {
        const res = await this.resolveLockedSessionStatus(capturedGen);
        if (res.status === "WIPED_SESSION_REVOKED") {
          return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
        }
        if (res.status === "STALE_SESSION") {
          return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
        }
        return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
      }

      // 401 UNAUTHENTICATED: check if another concurrent caller already rotated the access token
      // to avoid burning a duplicate refresh_token call.
      const post401AccountId = await this.options.tokenStore.getActiveAccountId();
      const latestToken = await this.options.tokenStore.getAccessToken();
      if (
        this.lifecycleGeneration !== capturedGen ||
        (capturedAccountId !== null && post401AccountId !== capturedAccountId)
      ) {
        return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
      }

      let retryAccessToken = latestToken;
      if (!latestToken || latestToken === tokenUsedForAttempt) {
        const refreshOutcome = await this.refreshAccessToken();
        if (refreshOutcome.status === "WIPED_SESSION_REVOKED") {
          return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
        }
        if (refreshOutcome.status === "STALE_SESSION") {
          return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
        }
        if (refreshOutcome.status === "LOCKED_REAUTH_REQUIRED") {
          return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
        }
        if (refreshOutcome.status !== "REFRESHED") {
          return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
        }
        retryAccessToken = refreshOutcome.tokens.accessToken;
      }

      if (this.lifecycleGeneration !== capturedGen) {
        return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
      }
      if (!retryAccessToken) {
        return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
      }

      // Retry the original request ONCE with the rotated session-bound access token.
      try {
        const retried = await operation(retryAccessToken);
        if (this.lifecycleGeneration !== capturedGen) {
          return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
        }
        return { ok: true, data: retried };
      } catch (retryError) {
        if (this.lifecycleGeneration !== capturedGen) {
          return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
        }
        if (retryError instanceof ApiProblemError && retryError.status === 401) {
          if (retryError.code === "SESSION_REVOKED") {
            try {
              const wiped = await this.executeFullAccountWipeInternal(
                "REMOTE_SESSION_REVOKED",
                capturedAccountId ?? undefined,
                capturedGen
              );
              if (wiped) {
                return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
              }
              if (await this.isProtectedDataLocked()) {
                return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
              }
              return { ok: false, outcome: this.staleOutcomeFor(capturedGen) };
            } catch {
              return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
            }
          }
          return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
        }
        throw retryError;
      }
    }
  }

  /**
   * Serialized full cryptographic-erasure-first wipe.
   * Persists durable `pending_credential_cleanup.json` before `clearSessionTokens()`, keeps
   * `auth_lock_marker.json` and `pending_credential_cleanup.json` intact if credential deletion
   * fails, and rejects rather than reporting completion while credentials remain persisted.
   */
  async executeFullAccountWipe(
    reason: AccountWipeReason,
    targetAccountIdOverride?: string
  ): Promise<void> {
    await this.executeFullAccountWipeInternal(reason, targetAccountIdOverride, undefined);
  }

  private async executeFullAccountWipeInternal(
    reason: AccountWipeReason,
    targetAccountIdOverride: string | undefined,
    expectedGen: number | undefined
  ): Promise<boolean> {
    // Unconditional wipe (explicit logout / direct wipe) fences out in-flight async work immediately.
    if (expectedGen === undefined) {
      this.advanceLifecycleGeneration();
    } else if (this.lifecycleGeneration !== expectedGen) {
      return false;
    }

    let executed = false;
    const run = this.withLifecycleMutex(async () => {
      if (expectedGen !== undefined && this.lifecycleGeneration !== expectedGen) {
        executed = false;
        return;
      }
      if (expectedGen !== undefined) {
        this.advanceLifecycleGeneration();
      }

      await this.runFullWipeUnsafe(reason, targetAccountIdOverride);
      this.lastWipedGeneration = expectedGen ?? this.lifecycleGeneration;
      executed = true;
    }).finally(() => {
      if (this.inFlightWipe === run) {
        this.inFlightWipe = null;
      }
    });

    this.inFlightWipe = run;
    await run;
    return executed;
  }

  private async runFullWipeUnsafe(
    reason: AccountWipeReason,
    targetAccountIdOverride?: string
  ): Promise<void> {
    const lockRead = await readAuthLockMarkerFailClosed(this.options.fileSystem);
    const knownCtx = await this.options.getKnownAccountContext().catch(() => null);
    const activeAccountId = await this.options.tokenStore
      .getActiveAccountId()
      .catch(() => null);
    const markerAccountId =
      lockRead.marker && lockRead.marker.account_id !== "unknown"
        ? lockRead.marker.account_id
        : null;
    const targetAccountId =
      targetAccountIdOverride ?? markerAccountId ?? activeAccountId ?? knownCtx?.accountId ?? null;
    const safeTargetAccountId =
      targetAccountId &&
      /^[A-Za-z0-9_-]{1,128}$/.test(targetAccountId) &&
      !targetAccountId.startsWith("eyJ")
        ? targetAccountId
        : null;

    // Write-ahead durable cleanup intent BEFORE starting data wipe OR credential deletion so
    // an interruption at ANY point (before wipe, after wipe clears its journal, or during token
    // deletion) recovers BOTH phases on startup before clearing the intent.
    const nonceHex = await this.nonceFn();
    await persistPendingCredentialCleanupAtomically({
      fileSystem: this.options.fileSystem,
      marker: {
        state: "PENDING_CREDENTIAL_CLEANUP",
        reason,
        target_account_id: safeTargetAccountId,
        recorded_at_utc: this.nowIso(),
      },
      nonceHex,
    });

    if (targetAccountId) {
      await this.options.onWipeAccountData(targetAccountId, reason);
    }

    // Do NOT swallow credential deletion errors: retain durable cleanup & lock markers and
    // propagate failure so callers never report logout/wipe complete while tokens persist.
    await this.options.tokenStore.clearSessionTokens();

    await clearAuthLockMarker(this.options.fileSystem);
    await clearPendingCredentialCleanup(this.options.fileSystem);
    await this.options.onAfterWipeCleared?.(reason);
  }

  /**
   * Explicit current-device logout (and "Wipe Local Data & Sign Out" from LockedReauthScreen):
   * captures initiating `(logoutGen, targetAccountId, accessToken)` atomically before remote
   * calls, performs best-effort FastAPI `current/revoke` + Supabase Auth `logout?scope=local`
   * bound to that token, and fences destructive local wipe to `logoutGen` so a delayed logout
   * resuming after another account signs in can never wipe the new account.
   */
  async logoutCurrentDevice(): Promise<void> {
    const captured = await this.withLifecycleMutex(async () => {
      const logoutGen = this.advanceLifecycleGeneration();
      const accessToken = await this.options.tokenStore.getAccessToken().catch(() => null);
      const lockRead = await readAuthLockMarkerFailClosed(this.options.fileSystem);
      const knownCtx = await this.options.getKnownAccountContext().catch(() => null);
      const activeAccountId = await this.options.tokenStore
        .getActiveAccountId()
        .catch(() => null);
      const markerAccountId =
        lockRead.marker && lockRead.marker.account_id !== "unknown"
          ? lockRead.marker.account_id
          : null;
      const targetAccountId =
        markerAccountId ?? activeAccountId ?? knownCtx?.accountId ?? undefined;
      return { logoutGen, accessToken, targetAccountId };
    });

    if (captured.accessToken && !this.isOfflineFn()) {
      await this.options.apiClient
        .revokeCurrentAccountSession(captured.accessToken)
        .catch(() => undefined);
      if (this.lifecycleGeneration !== captured.logoutGen) {
        return;
      }
      await this.options.authClient
        .signOut({ accessToken: captured.accessToken, scope: "local" })
        .catch(() => undefined);
    }

    await this.executeFullAccountWipeInternal(
      "LOGOUT",
      captured.targetAccountId,
      captured.logoutGen
    );
  }

  /**
   * Account-wide global revocation (`AC-NFR-10`):
   * calls FastAPI `POST /api/v1/account/sessions/revoke-all` (with session-bound credentials),
   * fences destructive local wipe to the initiating account/generation through remote `logout?scope=global`,
   * then unconditionally wipes only if still on the initiating lifecycle generation.
   */
  async revokeAllSessionsAndLogout(): Promise<RevokeAllOutcome> {
    const startGen = this.lifecycleGeneration;
    const authResult = await this.executeAuthorizedApiCall((boundAccessToken) =>
      this.options.apiClient.revokeAllAccountSessions(boundAccessToken)
    );
    if (!authResult.ok) {
      return { status: authResult.outcome };
    }

    const captured = await this.withLifecycleMutex(async () => {
      if (this.lifecycleGeneration !== startGen) {
        return { kind: "STALE" as const };
      }
      const logoutGen = this.advanceLifecycleGeneration();
      const accessToken = await this.options.tokenStore.getAccessToken().catch(() => null);
      const activeAccountId = await this.options.tokenStore
        .getActiveAccountId()
        .catch(() => null);
      const knownCtx = await this.options.getKnownAccountContext().catch(() => null);
      const targetAccountId = activeAccountId ?? knownCtx?.accountId ?? undefined;
      return { kind: "OK" as const, logoutGen, accessToken, targetAccountId };
    });

    if (captured.kind === "STALE") {
      return { status: this.staleOutcomeFor(startGen) };
    }

    if (captured.accessToken) {
      await this.options.authClient
        .signOut({ accessToken: captured.accessToken, scope: "global" })
        .catch(() => undefined);
    }

    const wiped = await this.executeFullAccountWipeInternal(
      "LOGOUT",
      captured.targetAccountId,
      captured.logoutGen
    );
    if (!wiped) {
      return { status: "STALE_SESSION" };
    }
    return { status: "REVOKED_AND_WIPED", response: authResult.data };
  }
}
