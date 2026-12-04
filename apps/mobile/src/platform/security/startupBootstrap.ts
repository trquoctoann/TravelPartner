/**
 * Crash-safe fail-closed startup bootstrap & write-ahead protected-data lock marker
 * (plan v1.5 §2.5 Step 1–3, §5.1 Step A–C, §5.4).
 *
 * Strict startup security invariants:
 * - Step A: `EncryptedAccountVault.recoverPendingWipes()` ALWAYS runs FIRST.
 * - Step B: App-private `auth_lock_marker.json` ALWAYS checked SECOND — BEFORE reopening
 *   SQLCipher or evaluating ordinary readable offline-expiry fallback. Any present OR
 *   corrupt/unparseable `auth_lock_marker.json` fails closed into `LOCKED_REAUTH_REQUIRED`,
 *   keeps SQLCipher closed (`VAULT_LOCKED`), idempotently completes `refresh_token` deletion,
 *   and preserves any expired `access_token` solely for `POST /api/v1/account/session-status`.
 * - Step C: Only when zero pending wipes AND zero `auth_lock_marker.json` exist may the app
 *   open protected SQLCipher storage.
 */

import * as FileSystem from "expo-file-system";

import {
  type ExpoFileInfo,
  type ExpoFileSystemPort,
  type KeyVaultPort,
  OfflineSecurityError,
  type WipeRecoveryReport,
} from "./contracts";
import { EncryptedAccountVault, joinUri } from "./encryptedVault";
import { isSessionTokenStore, type TokenStore } from "./tokenStore";

export const AUTH_LOCK_MARKER_FILENAME = "auth_lock_marker.json";
export const PENDING_CREDENTIAL_CLEANUP_FILENAME = "pending_credential_cleanup.json";

export interface AuthLockMarker {
  readonly state: "LOCKED_REAUTH_REQUIRED";
  readonly account_id: string;
  readonly session_epoch: number;
  readonly locked_at_utc: string;
}

export interface PendingCredentialCleanupMarker {
  readonly state: "PENDING_CREDENTIAL_CLEANUP";
  readonly reason: "LOGOUT" | "REMOTE_SESSION_REVOKED" | "ACCOUNT_SWITCH";
  readonly target_account_id: string | null;
  readonly recorded_at_utc: string;
}

export interface PendingCredentialCleanupReadResult {
  readonly pending: boolean;
  readonly marker: PendingCredentialCleanupMarker | null;
  readonly corrupt: boolean;
}

export interface AuthLockMarkerReadResult {
  readonly locked: boolean;
  readonly marker: AuthLockMarker | null;
  readonly corrupt: boolean;
}

export interface FailClosedStartupBootstrapResult {
  readonly status: "READY" | "LOCKED_REAUTH_REQUIRED";
  readonly recovery: WipeRecoveryReport;
  readonly lockMarker: AuthLockMarker | null;
  readonly lockMarkerCorrupt: boolean;
  readonly refreshTokenCleanupAttempted: boolean;
  readonly refreshTokenCleanupSucceeded: boolean;
  readonly hasExpiredAccessTokenForStatusCheck: boolean;
  readonly pendingCredentialCleanupAttempted?: boolean;
  readonly pendingCredentialCleanupSucceeded?: boolean;
}

const SAFE_ACCOUNT_ID_RE = /^[A-Za-z0-9_-]{1,128}$/;

export function getAuthLockMarkerUri(fileSystem: ExpoFileSystemPort): string {
  if (!fileSystem.documentDirectory) {
    throw new OfflineSecurityError(
      "KEY_UNAVAILABLE",
      "Expo FileSystem documentDirectory is unavailable."
    );
  }
  return joinUri(fileSystem.documentDirectory, "tp_vault", AUTH_LOCK_MARKER_FILENAME);
}

export function getPendingCredentialCleanupUri(fileSystem: ExpoFileSystemPort): string {
  if (!fileSystem.documentDirectory) {
    throw new OfflineSecurityError(
      "KEY_UNAVAILABLE",
      "Expo FileSystem documentDirectory is unavailable."
    );
  }
  return joinUri(fileSystem.documentDirectory, "tp_vault", PENDING_CREDENTIAL_CLEANUP_FILENAME);
}

function isValidPendingCredentialCleanupMarker(
  value: unknown
): value is PendingCredentialCleanupMarker {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const c = value as Record<string, unknown>;
  if (c.state !== "PENDING_CREDENTIAL_CLEANUP") {
    return false;
  }
  if (
    c.reason !== "LOGOUT" &&
    c.reason !== "REMOTE_SESSION_REVOKED" &&
    c.reason !== "ACCOUNT_SWITCH"
  ) {
    return false;
  }
  if (
    c.target_account_id !== null &&
    (typeof c.target_account_id !== "string" ||
      !SAFE_ACCOUNT_ID_RE.test(c.target_account_id) ||
      c.target_account_id.startsWith("eyJ"))
  ) {
    return false;
  }
  if (
    typeof c.recorded_at_utc !== "string" ||
    c.recorded_at_utc.trim().length < 10 ||
    Number.isNaN(Date.parse(c.recorded_at_utc))
  ) {
    return false;
  }
  return Object.keys(c).length === 4;
}

/**
 * Atomically persists `pending_credential_cleanup.json` before `clearSessionTokens()` so
 * any SecureStore deletion failure or crash keeps access fail-closed and retries deletion
 * on startup until credentials are actually cleared.
 */
export async function persistPendingCredentialCleanupAtomically(params: {
  readonly fileSystem: ExpoFileSystemPort;
  readonly marker: PendingCredentialCleanupMarker;
  readonly nonceHex: string;
}): Promise<string> {
  if (!isValidPendingCredentialCleanupMarker(params.marker)) {
    throw new OfflineSecurityError(
      "VAULT_LOCKED",
      "Pending credential cleanup marker failed schema validation."
    );
  }
  if (!/^[A-Za-z0-9_-]{4,64}$/.test(params.nonceHex)) {
    throw new OfflineSecurityError("VAULT_LOCKED", "Invalid atomic staging nonce.");
  }
  if (!params.fileSystem.documentDirectory) {
    throw new OfflineSecurityError(
      "KEY_UNAVAILABLE",
      "Expo FileSystem documentDirectory is unavailable."
    );
  }
  const vaultRootUri = joinUri(params.fileSystem.documentDirectory, "tp_vault");
  const markerUri = joinUri(vaultRootUri, PENDING_CREDENTIAL_CLEANUP_FILENAME);
  const tmpUri = joinUri(
    vaultRootUri,
    `.${PENDING_CREDENTIAL_CLEANUP_FILENAME}.${params.nonceHex}.tmp`
  );
  await params.fileSystem.makeDirectoryAsync(vaultRootUri, { intermediates: true });
  const serialized = JSON.stringify(
    {
      state: params.marker.state,
      reason: params.marker.reason,
      target_account_id: params.marker.target_account_id,
      recorded_at_utc: params.marker.recorded_at_utc,
    },
    null,
    2
  );
  await params.fileSystem.writeAsStringAsync(tmpUri, serialized, { encoding: "utf8" });
  await params.fileSystem.moveAsync({ from: tmpUri, to: markerUri });
  return markerUri;
}

/**
 * Reads `pending_credential_cleanup.json` fail-closed: present OR corrupt => `pending: true`.
 */
export async function readPendingCredentialCleanupFailClosed(
  fileSystem: ExpoFileSystemPort
): Promise<PendingCredentialCleanupReadResult> {
  const markerUri = getPendingCredentialCleanupUri(fileSystem);
  const info = await fileSystem.getInfoAsync(markerUri);
  if (!info.exists) {
    return { pending: false, marker: null, corrupt: false };
  }
  if (info.isDirectory) {
    return { pending: true, marker: null, corrupt: true };
  }
  try {
    const raw = await fileSystem.readAsStringAsync(markerUri, { encoding: "utf8" });
    const parsed: unknown = JSON.parse(raw);
    if (!isValidPendingCredentialCleanupMarker(parsed)) {
      return { pending: true, marker: null, corrupt: true };
    }
    return { pending: true, marker: parsed, corrupt: false };
  } catch {
    return { pending: true, marker: null, corrupt: true };
  }
}

export async function clearPendingCredentialCleanup(
  fileSystem: ExpoFileSystemPort
): Promise<void> {
  const markerUri = getPendingCredentialCleanupUri(fileSystem);
  await fileSystem.deleteAsync(markerUri, { idempotent: true });
}

function isValidAuthLockMarker(value: unknown): value is AuthLockMarker {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const c = value as Record<string, unknown>;
  if (c.state !== "LOCKED_REAUTH_REQUIRED") {
    return false;
  }
  if (
    typeof c.account_id !== "string" ||
    !SAFE_ACCOUNT_ID_RE.test(c.account_id) ||
    c.account_id.startsWith("eyJ")
  ) {
    return false;
  }
  if (
    typeof c.session_epoch !== "number" ||
    !Number.isInteger(c.session_epoch) ||
    c.session_epoch < 1
  ) {
    return false;
  }
  if (
    typeof c.locked_at_utc !== "string" ||
    c.locked_at_utc.trim().length < 10 ||
    Number.isNaN(Date.parse(c.locked_at_utc))
  ) {
    return false;
  }
  // Enforce zero unexpected keys (no tokens, notes, or PII ever persisted in lock marker).
  const keys = Object.keys(c);
  if (keys.length !== 4) {
    return false;
  }
  return true;
}

/**
 * Atomically persists `auth_lock_marker.json` via temp staging + rename (`moveAsync`).
 * Must ALWAYS complete BEFORE deleting tokens or running async vault/DB lock cleanup.
 */
export async function persistAuthLockMarkerAtomically(params: {
  readonly fileSystem: ExpoFileSystemPort;
  readonly marker: AuthLockMarker;
  readonly nonceHex: string;
}): Promise<string> {
  if (!isValidAuthLockMarker(params.marker)) {
    throw new OfflineSecurityError(
      "VAULT_LOCKED",
      "Auth lock marker failed schema validation before persistence."
    );
  }
  if (!/^[A-Za-z0-9_-]{4,64}$/.test(params.nonceHex)) {
    throw new OfflineSecurityError("VAULT_LOCKED", "Invalid atomic staging nonce.");
  }
  if (!params.fileSystem.documentDirectory) {
    throw new OfflineSecurityError(
      "KEY_UNAVAILABLE",
      "Expo FileSystem documentDirectory is unavailable."
    );
  }

  const vaultRootUri = joinUri(params.fileSystem.documentDirectory, "tp_vault");
  const markerUri = joinUri(vaultRootUri, AUTH_LOCK_MARKER_FILENAME);
  const tmpUri = joinUri(vaultRootUri, `.${AUTH_LOCK_MARKER_FILENAME}.${params.nonceHex}.tmp`);

  await params.fileSystem.makeDirectoryAsync(vaultRootUri, { intermediates: true });
  const serialized = JSON.stringify(
    {
      state: params.marker.state,
      account_id: params.marker.account_id,
      session_epoch: params.marker.session_epoch,
      locked_at_utc: params.marker.locked_at_utc,
    },
    null,
    2
  );
  await params.fileSystem.writeAsStringAsync(tmpUri, serialized, { encoding: "utf8" });
  await params.fileSystem.moveAsync({ from: tmpUri, to: markerUri });
  return markerUri;
}

/**
 * Enforces the crash-safe write-ahead lock transition upon online terminal refresh rejection:
 * 1. Atomically persists `auth_lock_marker.json` FIRST (`tmp -> moveAsync`).
 * 2. ONLY AFTER durable rename succeeds, deletes `refresh_token` from `tokenStore` (preserving
 *    the expired signed `access_token` solely for `POST /api/v1/account/session-status`) and
 *    executes `onAfterMarkerPersisted` (zeroizing RAM keys, closing SQLCipher, clearing caches).
 */
export async function engageProtectedDataLock(params: {
  readonly fileSystem: ExpoFileSystemPort;
  readonly tokenStore: TokenStore;
  readonly marker: AuthLockMarker;
  readonly nonceHex: string;
  readonly onAfterMarkerPersisted?: () => Promise<void> | void;
}): Promise<{ readonly markerUri: string }> {
  // Step 1: Write-ahead durable lock marker FIRST.
  const markerUri = await persistAuthLockMarkerAtomically({
    fileSystem: params.fileSystem,
    marker: params.marker,
    nonceHex: params.nonceHex,
  });

  // Step 2: Token & memory/DB cleanup ONLY AFTER atomic marker rename succeeded.
  // Protected-data cleanup (key zeroization, SQLCipher close, cache clearing) MUST run
  // unconditionally even if SecureStore refresh_token deletion rejects.
  try {
    if (isSessionTokenStore(params.tokenStore)) {
      await params.tokenStore.clearRefreshToken();
    }
  } finally {
    await params.onAfterMarkerPersisted?.();
  }
  return { markerUri };
}

/**
 * Reads `auth_lock_marker.json` with strict fail-closed semantics:
 * - Absent file -> `{ locked: false, marker: null, corrupt: false }`.
 * - Present valid JSON matching `AuthLockMarker` -> `{ locked: true, marker, corrupt: false }`.
 * - Present corrupt/truncated/invalid file or directory -> `{ locked: true, marker: null, corrupt: true }`.
 *   NEVER deletes or ignores a corrupt lock marker!
 */
export async function readAuthLockMarkerFailClosed(
  fileSystem: ExpoFileSystemPort
): Promise<AuthLockMarkerReadResult> {
  const markerUri = getAuthLockMarkerUri(fileSystem);
  const info = await fileSystem.getInfoAsync(markerUri);
  if (!info.exists) {
    return { locked: false, marker: null, corrupt: false };
  }
  if (info.isDirectory) {
    return { locked: true, marker: null, corrupt: true };
  }
  try {
    const raw = await fileSystem.readAsStringAsync(markerUri, { encoding: "utf8" });
    const parsed: unknown = JSON.parse(raw);
    if (!isValidAuthLockMarker(parsed)) {
      return { locked: true, marker: null, corrupt: true };
    }
    return { locked: true, marker: parsed, corrupt: false };
  } catch {
    return { locked: true, marker: null, corrupt: true };
  }
}

/**
 * Deletes `auth_lock_marker.json` idempotently.
 * Call ONLY after full wipe completes OR fresh online `POST /api/v1/account/bootstrap`
 * confirms matching `(account_id, session_epoch)`.
 */
export async function clearAuthLockMarker(fileSystem: ExpoFileSystemPort): Promise<void> {
  const markerUri = getAuthLockMarkerUri(fileSystem);
  await fileSystem.deleteAsync(markerUri, { idempotent: true });
}

/**
 * Mandatory cold-launch fail-closed bootstrap sequence (`runFailClosedBootstrap()`):
 * - Step A: Execute `EncryptedAccountVault.recoverPendingWipes()` unconditionally.
 * - Step B: Check `auth_lock_marker.json` unconditionally BEFORE opening SQLCipher.
 *   If present OR corrupt, finish idempotent `refresh_token` deletion and return
 *   `LOCKED_REAUTH_REQUIRED` without invoking `openProtectedStorage`.
 * - Step C: Only when unlocked and clean, invoke `openProtectedStorage` (if supplied)
 *   and return `READY`.
 */
export async function runFailClosedBootstrap(params: {
  readonly fileSystem: ExpoFileSystemPort;
  readonly keyVault: KeyVaultPort;
  readonly tokenStore: TokenStore;
  readonly onRecoverAccountWipe?: (
    accountId: string,
    reason: "LOGOUT" | "REMOTE_SESSION_REVOKED" | "ACCOUNT_SWITCH"
  ) => Promise<void>;
  readonly openProtectedStorage?: () => Promise<void>;
}): Promise<FailClosedStartupBootstrapResult> {
  // Step A: Pending wipes ALWAYS run FIRST.
  const recovery = await EncryptedAccountVault.recoverPendingWipes(
    params.fileSystem,
    params.keyVault
  );

  // Step A.5: Complete two-phase wipe + credential cleanup intent persisted BEFORE starting
  // destructive logout/revocation. Recovers BOTH data wipe and credential deletion before
  // clearing markers; if either fails, stays fail-closed LOCKED_REAUTH_REQUIRED.
  let pendingCredentialCleanupAttempted = false;
  let pendingCredentialCleanupSucceeded = false;
  const pendingCleanup = await readPendingCredentialCleanupFailClosed(params.fileSystem);
  if (pendingCleanup.pending) {
    pendingCredentialCleanupAttempted = true;
    try {
      const cleanupReason = pendingCleanup.marker?.reason ?? "REMOTE_SESSION_REVOKED";
      const lockSnapshot = await readAuthLockMarkerFailClosed(params.fileSystem);
      const activeAccountId = isSessionTokenStore(params.tokenStore)
        ? await params.tokenStore.getActiveAccountId().catch(() => null)
        : null;
      const targetAccountIds = [
        ...new Set(
          [
            pendingCleanup.marker?.target_account_id ?? null,
            lockSnapshot.marker && lockSnapshot.marker.account_id !== "unknown"
              ? lockSnapshot.marker.account_id
              : null,
            activeAccountId,
          ].filter((id): id is string => Boolean(id && id !== "unknown"))
        ),
      ];

      // Phase 1: Ensure all targeted account keys, vault dirs, and SQLite DB files are wiped.
      for (const accountId of targetAccountIds) {
        if (params.onRecoverAccountWipe) {
          await params.onRecoverAccountWipe(accountId, cleanupReason);
        }
        await EncryptedAccountVault.wipeAccountOffline(
          params.fileSystem,
          params.keyVault,
          accountId
        );
      }

      // If the cleanup marker itself was corrupt and no account ID could be read, sweep any
      // lingering account keys/vault directories fail-closed before deleting credentials.
      if (pendingCleanup.corrupt && targetAccountIds.length === 0) {
        const allAccountKeys = (await params.keyVault.listKeys()).filter((k) =>
          k.startsWith("tp.offsec.v1.acct.")
        );
        for (const keyName of allAccountKeys) {
          await params.keyVault.deleteItem(keyName);
        }
        if (params.fileSystem.documentDirectory) {
          await params.fileSystem.deleteAsync(
            joinUri(params.fileSystem.documentDirectory, "tp_vault", "accounts"),
            { idempotent: true }
          );
        }
      }

      // Phase 2: Delete all persisted session credentials.
      if (isSessionTokenStore(params.tokenStore)) {
        await params.tokenStore.clearSessionTokens();
      } else {
        await params.tokenStore.clearAccessToken();
      }

      // Commit ONLY after BOTH data wipe and credential deletion succeeded.
      pendingCredentialCleanupSucceeded = true;
      await clearAuthLockMarker(params.fileSystem);
      await clearPendingCredentialCleanup(params.fileSystem);
    } catch {
      pendingCredentialCleanupSucceeded = false;
      const lockSnapshot = await readAuthLockMarkerFailClosed(params.fileSystem);
      let hasExpiredAccessTokenForStatusCheck = false;
      try {
        hasExpiredAccessTokenForStatusCheck = Boolean(await params.tokenStore.getAccessToken());
      } catch {
        hasExpiredAccessTokenForStatusCheck = false;
      }
      return {
        status: "LOCKED_REAUTH_REQUIRED",
        recovery,
        lockMarker: lockSnapshot.marker,
        lockMarkerCorrupt: lockSnapshot.corrupt || pendingCleanup.corrupt,
        refreshTokenCleanupAttempted: true,
        refreshTokenCleanupSucceeded: false,
        hasExpiredAccessTokenForStatusCheck,
        pendingCredentialCleanupAttempted,
        pendingCredentialCleanupSucceeded,
      };
    }
  }

  // Step B: Durable auth lock marker ALWAYS checked SECOND — before opening SQLCipher.
  const lockRead = await readAuthLockMarkerFailClosed(params.fileSystem);
  if (lockRead.locked) {
    let refreshTokenCleanupAttempted = false;
    let refreshTokenCleanupSucceeded = false;
    if (isSessionTokenStore(params.tokenStore)) {
      refreshTokenCleanupAttempted = true;
      try {
        await params.tokenStore.clearRefreshToken();
        refreshTokenCleanupSucceeded = true;
      } catch {
        // Keep fail-closed LOCKED_REAUTH_REQUIRED even if SecureStore rejects transiently;
        // SQLCipher stays closed and cleanup retries on next launch or explicit wipe.
        refreshTokenCleanupSucceeded = false;
      }
    }
    let hasExpiredAccessTokenForStatusCheck = false;
    try {
      const remainingAccessToken = await params.tokenStore.getAccessToken();
      hasExpiredAccessTokenForStatusCheck = Boolean(remainingAccessToken);
    } catch {
      hasExpiredAccessTokenForStatusCheck = false;
    }
    return {
      status: "LOCKED_REAUTH_REQUIRED",
      recovery,
      lockMarker: lockRead.marker,
      lockMarkerCorrupt: lockRead.corrupt,
      refreshTokenCleanupAttempted,
      refreshTokenCleanupSucceeded,
      hasExpiredAccessTokenForStatusCheck,
    };
  }

  // Step C: Only when zero pending wipes AND zero lock marker exist may protected storage open.
  await params.openProtectedStorage?.();

  return {
    status: "READY",
    recovery,
    lockMarker: null,
    lockMarkerCorrupt: false,
    refreshTokenCleanupAttempted: false,
    refreshTokenCleanupSucceeded: false,
    hasExpiredAccessTokenForStatusCheck: false,
    ...(pendingCredentialCleanupAttempted
      ? {
          pendingCredentialCleanupAttempted,
          pendingCredentialCleanupSucceeded,
        }
      : {}),
  };
}

/**
 * Production adapter wrapping Expo SDK 52 `expo-file-system` onto `ExpoFileSystemPort`.
 */
export function createExpoFileSystemAdapter(): ExpoFileSystemPort {
  return {
    get documentDirectory(): string | null {
      return FileSystem.documentDirectory;
    },
    async getInfoAsync(fileUri: string): Promise<ExpoFileInfo> {
      const info = await FileSystem.getInfoAsync(fileUri);
      return {
        exists: info.exists,
        isDirectory: Boolean(info.isDirectory),
      };
    },
    async makeDirectoryAsync(
      fileUri: string,
      options?: { intermediates?: boolean }
    ): Promise<void> {
      await FileSystem.makeDirectoryAsync(fileUri, options);
    },
    async readAsStringAsync(
      fileUri: string,
      options?: { encoding?: "utf8" | "base64" }
    ): Promise<string> {
      return FileSystem.readAsStringAsync(fileUri, {
        encoding:
          options?.encoding === "base64"
            ? FileSystem.EncodingType.Base64
            : FileSystem.EncodingType.UTF8,
      });
    },
    async writeAsStringAsync(
      fileUri: string,
      contents: string,
      options?: { encoding?: "utf8" | "base64" }
    ): Promise<void> {
      await FileSystem.writeAsStringAsync(fileUri, contents, {
        encoding:
          options?.encoding === "base64"
            ? FileSystem.EncodingType.Base64
            : FileSystem.EncodingType.UTF8,
      });
    },
    async moveAsync(options: { from: string; to: string }): Promise<void> {
      await FileSystem.moveAsync(options);
    },
    async deleteAsync(fileUri: string, options?: { idempotent?: boolean }): Promise<void> {
      await FileSystem.deleteAsync(fileUri, options);
    },
    async readDirectoryAsync(fileUri: string): Promise<string[]> {
      return FileSystem.readDirectoryAsync(fileUri);
    },
  };
}
