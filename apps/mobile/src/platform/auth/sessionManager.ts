/**
 * Production R1.0 Mobile Auth Session Lifecycle Manager (plan v1.5 §2.5 & §5.4).
 *
 * Coordinates:
 * - Proactive (within 60s of `exp` while online) & reactive single-flight token refresh on
 *   `401 UNAUTHENTICATED` (strictly NEVER on `401 SESSION_REVOKED`)
 * - Offline expiry / transient refresh failure preserving readable encrypted SQLCipher drafts
 * - Online terminal refresh rejection (including post-`logout?scope=global`) -> crash-safe
 *   write-ahead `auth_lock_marker.json` -> unconditional protected-data lock (`VAULT_LOCKED`,
 *   SQLCipher closed) -> immediate `POST /api/v1/account/session-status` revocation resolution
 * - Post-reauth `POST /api/v1/account/bootstrap` `(account_id, session_epoch)` 3-way resolution
 * - Immediate full cryptographic wipe on `401 SESSION_REVOKED`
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
  engageProtectedDataLock,
  readAuthLockMarkerFailClosed,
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
  | { readonly status: "WIPED_SESSION_REVOKED" };

export type LockedSessionResolution =
  | { readonly status: "WIPED_SESSION_REVOKED" }
  | { readonly status: "LOCKED_EXPIRED_NOT_REVOKED" }
  | { readonly status: "LOCKED_REAUTH_REQUIRED" }
  | { readonly status: "LOCKED_STATUS_RETRY_PENDING" };

export type AuthorizedApiCallOutcome<T> =
  | { readonly ok: true; readonly data: T }
  | { readonly ok: false; readonly outcome: "REAUTH_REQUIRED_OFFLINE" }
  | { readonly ok: false; readonly outcome: "LOCKED_REAUTH_REQUIRED" }
  | { readonly ok: false; readonly outcome: "WIPED_SESSION_REVOKED" };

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
  | { readonly status: "REAUTH_REQUIRED_OFFLINE" };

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

  private inFlightRefresh: Promise<RefreshSessionOutcome> | null = null;
  private inFlightLockedResolution: Promise<LockedSessionResolution> | null = null;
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
   * Returns true if a durable `auth_lock_marker.json` (valid OR corrupt) is present on disk,
   * meaning SQLCipher is closed and callers MUST NOT query encrypted local tables.
   */
  async isProtectedDataLocked(): Promise<boolean> {
    const lockRead = await readAuthLockMarkerFailClosed(this.options.fileSystem);
    return lockRead.locked;
  }

  /**
   * Single-flight token refresh with crash-safe write-ahead protected-data lock and immediate
   * `POST /api/v1/account/session-status` resolution on terminal refresh rejection.
   *
   * Strictly NEVER invoked on `401 SESSION_REVOKED`.
   */
  async refreshAccessToken(): Promise<RefreshSessionOutcome> {
    if (this.inFlightRefresh) {
      return this.inFlightRefresh;
    }
    const run = this.executeSingleFlightRefresh().finally(() => {
      if (this.inFlightRefresh === run) {
        this.inFlightRefresh = null;
      }
    });
    this.inFlightRefresh = run;
    return run;
  }

  private async executeSingleFlightRefresh(): Promise<RefreshSessionOutcome> {
    const lockRead = await readAuthLockMarkerFailClosed(this.options.fileSystem);
    if (lockRead.locked) {
      const resolution = await this.resolveLockedSessionStatus();
      if (resolution.status === "WIPED_SESSION_REVOKED") {
        return { status: "WIPED_SESSION_REVOKED" };
      }
      return {
        status: "LOCKED_REAUTH_REQUIRED",
        retryStatusLater: resolution.status === "LOCKED_STATUS_RETRY_PENDING",
      };
    }

    const refreshToken = await this.options.tokenStore.getRefreshToken();
    if (!refreshToken) {
      return { status: "NO_REFRESH_TOKEN" };
    }
    if (this.isOfflineFn()) {
      return { status: "TRANSIENT_OFFLINE" };
    }

    try {
      const tokens = await this.options.authClient.refreshSession(refreshToken);
      // Persist rotated refresh_token first so a crash before setAccessToken never loses it.
      await this.options.tokenStore.setRefreshToken(tokens.refreshToken);
      await this.options.tokenStore.setAccessToken(tokens.accessToken);
      return { status: "REFRESHED", tokens };
    } catch (error) {
      if (error instanceof AuthProviderError) {
        if (error.isTerminalRefreshRejection) {
          return this.handleTerminalRefreshRejection();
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
   * 1. Atomically persist `auth_lock_marker.json` FIRST -> delete `refresh_token` ->
   *    unconditionally lock vault, close SQLCipher, clear caches, route to LockedReauthScreen.
   * 2. Immediately call `POST /api/v1/account/session-status` with the expired signed JWT.
   */
  private async handleTerminalRefreshRejection(): Promise<RefreshSessionOutcome> {
    const knownCtx = await this.options.getKnownAccountContext().catch(() => null);
    const storedAccountId = await this.options.tokenStore.getActiveAccountId().catch(() => null);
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

    // Step 2: Resolve revocation immediately against FastAPI using the expired signed access_token.
    const resolution = await this.resolveLockedSessionStatus();
    if (resolution.status === "WIPED_SESSION_REVOKED") {
      return { status: "WIPED_SESSION_REVOKED" };
    }
    return {
      status: "LOCKED_REAUTH_REQUIRED",
      retryStatusLater: resolution.status === "LOCKED_STATUS_RETRY_PENDING",
    };
  }

  /**
   * Step 2 of plan v1.5 §2.5 (invoked immediately after terminal refresh rejection AND retried
   * on foreground/reconnect whenever locked with a retained expired `access_token`).
   * Coalesced single-flight so concurrent reconnect/foreground events never race.
   */
  async resolveLockedSessionStatus(): Promise<LockedSessionResolution> {
    if (this.inFlightLockedResolution) {
      return this.inFlightLockedResolution;
    }
    const run = this.executeLockedSessionStatusCheck().finally(() => {
      if (this.inFlightLockedResolution === run) {
        this.inFlightLockedResolution = null;
      }
    });
    this.inFlightLockedResolution = run;
    return run;
  }

  private async executeLockedSessionStatusCheck(): Promise<LockedSessionResolution> {
    const expiredAccessToken = await this.options.tokenStore.getAccessToken();
    if (!expiredAccessToken) {
      return { status: "LOCKED_REAUTH_REQUIRED" };
    }
    if (this.isOfflineFn()) {
      return { status: "LOCKED_STATUS_RETRY_PENDING" };
    }

    try {
      await this.options.apiClient.checkAccountSessionStatus(expiredAccessToken);
      // 200 EXPIRED_NOT_REVOKED: delete expired access_token, stay fail-closed LOCKED until owner
      // signs back in (encrypted SQLCipher DB remains safely locked on disk).
      await this.options.tokenStore.clearAccessToken();
      return { status: "LOCKED_EXPIRED_NOT_REVOKED" };
    } catch (error) {
      if (error instanceof ApiProblemError) {
        if (error.code === "SESSION_REVOKED") {
          // Confirmed revoked session / global revoke-all -> immediate full cryptographic wipe!
          await this.options.tokenStore.clearAccessToken().catch(() => undefined);
          await this.executeFullAccountWipe("REMOTE_SESSION_REVOKED");
          return { status: "WIPED_SESSION_REVOKED" };
        }
        if (error.status === 401 || error.status === 403) {
          // Non-revoked rejection (e.g., JWT expired > 180d or malformed): delete unusable token,
          // stay fail-closed LOCKED for owner sign-in or explicit wipe.
          await this.options.tokenStore.clearAccessToken().catch(() => undefined);
          return { status: "LOCKED_REAUTH_REQUIRED" };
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
   * state, then enforces 3-way `(account_id, session_epoch)` verification against any durable
   * `auth_lock_marker.json` or prior active account.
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

    const lockRead = await readAuthLockMarkerFailClosed(this.options.fileSystem);
    const priorAccountId = await this.options.tokenStore.getActiveAccountId();
    let outcome: PostReauthOutcomeKind = "AUTHENTICATED";

    if (lockRead.locked) {
      if (lockRead.corrupt || !lockRead.marker || lockRead.marker.account_id === "unknown") {
        // Corrupt or incomplete lock marker -> wipe both prior and target account fail-safe
        // because local DB epoch cannot be verified.
        const wipeTargets = [
          ...new Set([priorAccountId, bootstrap.account_id].filter((v): v is string => Boolean(v))),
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
        // Exact matching (account_id, session_epoch) -> clear lock, unlock preserved encrypted DB!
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

    await this.options.tokenStore.setAccessToken(params.tokens.accessToken);
    await this.options.tokenStore.setRefreshToken(params.tokens.refreshToken);
    await this.options.tokenStore.setActiveAccountId(bootstrap.account_id);

    await this.options.onAccountSessionReady?.({ bootstrap, outcome });
    return { outcome, bootstrap };
  }

  /**
   * Executes an authenticated FastAPI operation with:
   * - Proactive single-flight refresh when online & within 60s of `exp`
   * - Immediate full wipe (zero refresh) on `401 SESSION_REVOKED`
   * - Single-flight reactive refresh & single retry on `401 UNAUTHENTICATED`
   */
  async executeAuthorizedApiCall<T>(
    operation: () => Promise<T>
  ): Promise<AuthorizedApiCallOutcome<T>> {
    // Check if already locked on disk before issuing normal domain API traffic.
    const preLock = await readAuthLockMarkerFailClosed(this.options.fileSystem);
    if (preLock.locked) {
      const res = await this.resolveLockedSessionStatus();
      return {
        ok: false,
        outcome:
          res.status === "WIPED_SESSION_REVOKED"
            ? "WIPED_SESSION_REVOKED"
            : "LOCKED_REAUTH_REQUIRED",
      };
    }

    // Proactive refresh when online and access_token is expired or within 60s of expiry.
    const initialToken = await this.options.tokenStore.getAccessToken();
    if (!initialToken) {
      return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
    }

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
      if (proactive.status === "LOCKED_REAUTH_REQUIRED") {
        return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
      }
      if (proactive.status === "TRANSIENT_OFFLINE" || proactive.status === "NO_REFRESH_TOKEN") {
        if (exp <= this.nowEpochSec()) {
          return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
        }
      }
    }

    const tokenUsedForAttempt = await this.options.tokenStore.getAccessToken();
    try {
      const data = await operation();
      return { ok: true, data };
    } catch (error) {
      if (!(error instanceof ApiProblemError) || error.status !== 401) {
        throw error;
      }

      // CRITICAL: 401 SESSION_REVOKED NEVER triggers token refresh -> immediate full wipe!
      if (error.code === "SESSION_REVOKED") {
        await this.executeFullAccountWipe("REMOTE_SESSION_REVOKED");
        return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
      }

      // If another concurrent caller already initiated a revocation wipe or engaged the durable
      // protected-data lock while this request was in flight, converge fail-closed immediately.
      if (this.inFlightWipe) {
        await this.inFlightWipe;
        return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
      }
      const postErrorLock = await readAuthLockMarkerFailClosed(this.options.fileSystem);
      if (postErrorLock.locked) {
        const res = await this.resolveLockedSessionStatus();
        return {
          ok: false,
          outcome:
            res.status === "WIPED_SESSION_REVOKED"
              ? "WIPED_SESSION_REVOKED"
              : "LOCKED_REAUTH_REQUIRED",
        };
      }

      // 401 UNAUTHENTICATED: check if another concurrent caller already rotated the access token
      // to avoid burning a duplicate refresh_token call.
      const latestToken = await this.options.tokenStore.getAccessToken();
      if (!latestToken || latestToken === tokenUsedForAttempt) {
        const refreshOutcome = await this.refreshAccessToken();
        if (refreshOutcome.status === "WIPED_SESSION_REVOKED") {
          return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
        }
        if (refreshOutcome.status === "LOCKED_REAUTH_REQUIRED") {
          return { ok: false, outcome: "LOCKED_REAUTH_REQUIRED" };
        }
        if (refreshOutcome.status !== "REFRESHED") {
          return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
        }
      }

      // Retry the original request ONCE with the rotated access token.
      try {
        const retried = await operation();
        return { ok: true, data: retried };
      } catch (retryError) {
        if (retryError instanceof ApiProblemError && retryError.status === 401) {
          if (retryError.code === "SESSION_REVOKED") {
            await this.executeFullAccountWipe("REMOTE_SESSION_REVOKED");
            return { ok: false, outcome: "WIPED_SESSION_REVOKED" };
          }
          return { ok: false, outcome: "REAUTH_REQUIRED_OFFLINE" };
        }
        throw retryError;
      }
    }
  }

  /**
   * Serialized full cryptographic-erasure-first wipe.
   * Only deletes `auth_lock_marker.json` AFTER `onWipeAccountData` succeeds.
   */
  async executeFullAccountWipe(
    reason: AccountWipeReason,
    targetAccountIdOverride?: string
  ): Promise<void> {
    if (this.inFlightWipe) {
      return this.inFlightWipe;
    }
    const run = this.runFullWipeUnsafe(reason, targetAccountIdOverride).finally(() => {
      if (this.inFlightWipe === run) {
        this.inFlightWipe = null;
      }
    });
    this.inFlightWipe = run;
    return run;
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
      targetAccountIdOverride ?? markerAccountId ?? activeAccountId ?? knownCtx?.accountId;

    if (targetAccountId) {
      await this.options.onWipeAccountData(targetAccountId, reason);
    }

    await this.options.tokenStore.clearSessionTokens().catch(() => undefined);
    await clearAuthLockMarker(this.options.fileSystem);
    await this.options.onAfterWipeCleared?.(reason);
  }

  /**
   * Explicit current-device logout (and "Wipe Local Data & Sign Out" from LockedReauthScreen):
   * best-effort FastAPI `current/revoke` + best-effort Supabase Auth `logout?scope=local`,
   * followed UNCONDITIONALLY by full cryptographic local wipe (even when offline).
   */
  async logoutCurrentDevice(): Promise<void> {
    const accessToken = await this.options.tokenStore.getAccessToken().catch(() => null);
    if (accessToken && !this.isOfflineFn()) {
      await this.options.apiClient.revokeCurrentAccountSession().catch(() => undefined);
      await this.options.authClient
        .signOut({ accessToken, scope: "local" })
        .catch(() => undefined);
    }
    await this.executeFullAccountWipe("LOGOUT");
  }

  /**
   * Account-wide global revocation (`AC-NFR-10`):
   * calls FastAPI `POST /api/v1/account/sessions/revoke-all` (through single-flight refresh if
   * access token is near expiry), best-effort calls Supabase Auth `POST /logout?scope=global`,
   * then unconditionally executes local `LOGOUT` wipe.
   */
  async revokeAllSessionsAndLogout(): Promise<RevokeAllOutcome> {
    const authResult = await this.executeAuthorizedApiCall(() =>
      this.options.apiClient.revokeAllAccountSessions()
    );
    if (!authResult.ok) {
      return { status: authResult.outcome };
    }
    const accessToken = await this.options.tokenStore.getAccessToken().catch(() => null);
    if (accessToken) {
      await this.options.authClient
        .signOut({ accessToken, scope: "global" })
        .catch(() => undefined);
    }
    await this.executeFullAccountWipe("LOGOUT");
    return { status: "REVOKED_AND_WIPED", response: authResult.data };
  }
}
