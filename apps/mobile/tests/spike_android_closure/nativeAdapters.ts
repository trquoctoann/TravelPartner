/**
 * Isolated Native Android Closure Adapters (`ARCH-01` + `OFFSEC-01` + `DOC-00`).
 *
 * Bridges the verified host prototypes to Expo SDK 52 native modules:
 * - `expo-secure-store` (Android Keystore / iOS Keychain) via `ExpoSecureStoreKeyVault`
 * - `expo-sqlite` compiled with `useSQLCipher: true` via `ExpoSqlCipherAdapter`
 * - `expo-file-system` per-account isolated encrypted cache & wipe journal via
 *   `ExpoEncryptedFileVault`
 * - Combined `NativeClosureWorkflowRunner` connecting `SyncStore`, `SyncCoordinator`,
 *   `ExpoSecureStoreKeyVault`, `ExpoSqlCipherAdapter`, and `ExpoEncryptedFileVault`.
 *
 * Strictly isolated under `apps/mobile/tests/spike_android_closure/` so zero spike code
 * enters the production Android bundle.
 */

import type { SecureStoreOptions } from "expo-secure-store";
import type { SQLiteDatabase } from "expo-sqlite";

import type { SpikeSqliteAdapter } from "../spike_arch_sync_01/sqliteTypes";
import { SyncCoordinator } from "../spike_arch_sync_01/syncCoordinator";
import { SyncStore, type VisibleTripView } from "../spike_arch_sync_01/syncStore";
import {
  type CrashPoint,
  type KeyVaultPort,
  OfflineSecurityError,
  type PendingWipeEntry,
  SimulatedCrashError,
  type WipeRecoveryReport,
  redactMobileLogPayload,
} from "../spike_offsec_doc_00/securityContracts";
import {
  base64ToBytes,
  bytesToBase64,
  bytesToHex,
  utf8ByteLength,
  utf8Decode,
  utf8Encode,
} from "./nativeSafePrimitives";

const KEY_VAULT_MAX_VALUE_BYTES = 512;
const SECURE_STORE_KEY_RE = /^[A-Za-z0-9._-]{1,128}$/;
const SQLCIPHER_RAW_HEX_KEY_RE = /^[0-9a-f]{64}$/i;
const KEY_INDEX_KEY_NAME = "tp.offsec.v1._key_index";
const DEVICE_ROOT_KEY_NAME = "tp.offsec.v1.device_root_key";
const WIPE_JOURNAL_FILENAME = "pending_wipe_journal.json";

export interface SecureStoreModulePort {
  readonly WHEN_UNLOCKED_THIS_DEVICE_ONLY: number;
  isAvailableAsync(): Promise<boolean>;
  getItemAsync(key: string, options?: SecureStoreOptions): Promise<string | null>;
  setItemAsync(key: string, value: string, options?: SecureStoreOptions): Promise<void>;
  deleteItemAsync(key: string, options?: SecureStoreOptions): Promise<void>;
}

export interface ExpoFileInfo {
  readonly exists: boolean;
  readonly isDirectory: boolean;
}

export interface ExpoFileSystemPort {
  readonly documentDirectory: string | null;
  getInfoAsync(fileUri: string): Promise<ExpoFileInfo>;
  makeDirectoryAsync(fileUri: string, options?: { intermediates?: boolean }): Promise<void>;
  readAsStringAsync(fileUri: string, options?: { encoding?: "utf8" | "base64" }): Promise<string>;
  writeAsStringAsync(
    fileUri: string,
    contents: string,
    options?: { encoding?: "utf8" | "base64" }
  ): Promise<void>;
  moveAsync(options: { from: string; to: string }): Promise<void>;
  deleteAsync(fileUri: string, options?: { idempotent?: boolean }): Promise<void>;
  readDirectoryAsync(fileUri: string): Promise<string[]>;
}

export type ExpoSqliteTransactionPort = Pick<
  SQLiteDatabase,
  "execAsync" | "getFirstAsync" | "getAllAsync" | "runAsync"
>;

export interface ExpoSqliteDatabasePort extends ExpoSqliteTransactionPort {
  closeAsync(): Promise<void>;
}

export type MaybePromise<T> = T | Promise<T>;

export interface AeadCipherPort {
  randomBytes(length: number): MaybePromise<Uint8Array>;
  sha256Hex(data: Uint8Array | string): string;
  encryptAes256Gcm(key: Uint8Array, plaintext: Uint8Array, aad: string): MaybePromise<Uint8Array>;
  decryptAes256Gcm(key: Uint8Array, envelope: Uint8Array, aad: string): MaybePromise<Uint8Array>;
}

const secureStoreQueues = new WeakMap<SecureStoreModulePort, Promise<void>>();

/**
 * Serializes all operations across a backing `SecureStoreModulePort` regardless of
 * `keychainService` aliases (e.g. default `undefined` vs Android's `"key_v1"` or iOS `"app"`),
 * ensuring separate wrappers targeting equivalent namespaces can never race or overwrite keys.
 */
function runSerializedForSecureStore<T>(
  secureStore: SecureStoreModulePort,
  fn: () => Promise<T>
): Promise<T> {
  const previous = secureStoreQueues.get(secureStore) ?? Promise.resolve();
  const next = previous.then(fn, fn);
  const settled = next.then(
    () => undefined,
    () => undefined
  );
  secureStoreQueues.set(secureStore, settled);
  void settled.finally(() => {
    if (secureStoreQueues.get(secureStore) === settled) {
      secureStoreQueues.delete(secureStore);
    }
  });
  return next;
}

/**
 * Native `expo-secure-store` KeyVaultPort implementation.
 *
 * Enforces:
 * - Android Keystore / iOS Keychain `WHEN_UNLOCKED_THIS_DEVICE_ONLY` accessibility.
 * - Strict `<= 512` byte payload ceiling (small key material only, never documents).
 * - Valid SecureStore key character set (`[A-Za-z0-9._-]`).
 * - Shared backing-module serialization across all wrapper instances (covering equivalent
 *   default/`"key_v1"`/`"app"` aliases), so concurrent `setItemIfAbsent` calls never overwrite
 *   an already-persisted key across `device_root_key`, `account_kek`, or `scope_dek`.
 */
export class ExpoSecureStoreKeyVault implements KeyVaultPort {
  readonly runtimeKind: "HARDWARE_KEYSTORE" | "HOST_SIMULATED_KEY_VAULT";
  readonly isHardwareBacked: boolean;

  private readonly storeOptions: SecureStoreOptions;

  constructor(
    private readonly secureStore: SecureStoreModulePort,
    options?: {
      readonly isHardwareBacked?: boolean;
      readonly keychainService?: string;
    }
  ) {
    this.isHardwareBacked = options?.isHardwareBacked ?? true;
    this.runtimeKind = this.isHardwareBacked ? "HARDWARE_KEYSTORE" : "HOST_SIMULATED_KEY_VAULT";
    this.storeOptions = {
      keychainAccessible: secureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
      ...(options?.keychainService ? { keychainService: options.keychainService } : {}),
    };
  }

  private runSerialized<T>(fn: () => Promise<T>): Promise<T> {
    return runSerializedForSecureStore(this.secureStore, fn);
  }

  private assertValidKey(key: string): void {
    if (!SECURE_STORE_KEY_RE.test(key) || key === KEY_INDEX_KEY_NAME) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "Key name violates SecureStore key naming policy."
      );
    }
  }

  private assertSmallKeyPayload(value: string): void {
    if (utf8ByteLength(value) > KEY_VAULT_MAX_VALUE_BYTES) {
      throw new OfflineSecurityError(
        "KEY_VAULT_PAYLOAD_TOO_LARGE",
        `SecureStore KeyVaultPort only stores small key material (<= ${KEY_VAULT_MAX_VALUE_BYTES} bytes).`
      );
    }
  }

  private async readIndexUnsafe(): Promise<string[]> {
    const raw = await this.secureStore.getItemAsync(KEY_INDEX_KEY_NAME, this.storeOptions);
    if (!raw) {
      return [];
    }
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === "string")
      : [];
  }

  private async writeIndexUnsafe(keys: readonly string[]): Promise<void> {
    const uniqueSorted = [...new Set(keys)].sort();
    await this.secureStore.setItemAsync(
      KEY_INDEX_KEY_NAME,
      JSON.stringify(uniqueSorted),
      this.storeOptions
    );
  }

  async assertHardwareAvailable(): Promise<boolean> {
    const available = await this.secureStore.isAvailableAsync();
    if (!available) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "OS SecureStore / Android Keystore is unavailable on this runtime."
      );
    }
    return true;
  }

  async getItem(key: string): Promise<string | null> {
    this.assertValidKey(key);
    return this.runSerialized(() => this.secureStore.getItemAsync(key, this.storeOptions));
  }

  async setItem(key: string, value: string): Promise<void> {
    this.assertValidKey(key);
    this.assertSmallKeyPayload(value);
    await this.runSerialized(async () => {
      await this.secureStore.setItemAsync(key, value, this.storeOptions);
      const index = await this.readIndexUnsafe();
      if (!index.includes(key)) {
        index.push(key);
        await this.writeIndexUnsafe(index);
      }
    });
  }

  async setItemIfAbsent(key: string, value: string): Promise<{ created: boolean; value: string }> {
    this.assertValidKey(key);
    this.assertSmallKeyPayload(value);
    return this.runSerialized(async () => {
      const existing = await this.secureStore.getItemAsync(key, this.storeOptions);
      if (existing !== null) {
        return { created: false, value: existing };
      }
      await this.secureStore.setItemAsync(key, value, this.storeOptions);
      const index = await this.readIndexUnsafe();
      if (!index.includes(key)) {
        index.push(key);
        await this.writeIndexUnsafe(index);
      }
      return { created: true, value };
    });
  }

  async deleteItem(key: string): Promise<void> {
    this.assertValidKey(key);
    await this.runSerialized(async () => {
      await this.secureStore.deleteItemAsync(key, this.storeOptions);
      const index = await this.readIndexUnsafe();
      const filtered = index.filter((k) => k !== key);
      if (filtered.length !== index.length) {
        await this.writeIndexUnsafe(filtered);
      }
    });
  }

  async listKeys(): Promise<string[]> {
    return this.runSerialized(async () => {
      const index = await this.readIndexUnsafe();
      return [...index].sort();
    });
  }
}

/**
 * Transaction-scoped handle passed to `ExpoSqlCipherAdapter.withTransactionAsync(async (tx) => ...)`.
 *
 * All statements on `tx` execute strictly on the already-keyed SQLCipher connection inside the
 * active `BEGIN IMMEDIATE` transaction. Nested `tx.withTransactionAsync(...)` calls use explicit
 * SQLite `SAVEPOINT`s on the same transaction, while independent concurrent calls on the outer
 * `ExpoSqlCipherAdapter` remain strictly serialized behind the active transaction.
 */
class ExpoSqlCipherTransactionHandle implements SpikeSqliteAdapter {
  private active = true;
  private nestedTxQueue: Promise<void> = Promise.resolve();

  constructor(
    private readonly db: ExpoSqliteDatabasePort,
    private readonly allocateSavepointName: () => string,
    private readonly isParentClosed: () => boolean
  ) {}

  invalidate(): void {
    this.active = false;
  }

  private assertActive(): void {
    if (!this.active || this.isParentClosed()) {
      throw new OfflineSecurityError(
        "VAULT_LOCKED",
        "SQLCipher transaction handle is no longer active."
      );
    }
  }

  private enqueueNestedTx<T>(fn: () => Promise<T>): Promise<T> {
    const next = this.nestedTxQueue.then(fn, fn);
    this.nestedTxQueue = next.then(
      () => undefined,
      () => undefined
    );
    return next;
  }

  async execAsync(source: string): Promise<void> {
    this.assertActive();
    await this.db.execAsync(source);
  }

  async getFirstAsync<T>(source: string, ...params: unknown[]): Promise<T | null> {
    this.assertActive();
    return this.db.getFirstAsync<T>(source, ...(params as []));
  }

  async getAllAsync<T>(source: string, ...params: unknown[]): Promise<T[]> {
    this.assertActive();
    return this.db.getAllAsync<T>(source, ...(params as []));
  }

  async runAsync(source: string, ...params: unknown[]): Promise<unknown> {
    this.assertActive();
    return this.db.runAsync(source, ...(params as []));
  }

  async withTransactionAsync<T>(fn: (tx: SpikeSqliteAdapter) => Promise<T>): Promise<T> {
    return this.enqueueNestedTx(async () => {
      this.assertActive();
      const spName = this.allocateSavepointName();
      await this.db.execAsync(`SAVEPOINT ${spName};`);
      const childHandle = new ExpoSqlCipherTransactionHandle(
        this.db,
        this.allocateSavepointName,
        () => !this.active || this.isParentClosed()
      );
      try {
        const value = await fn(childHandle);
        await this.db.execAsync(`RELEASE SAVEPOINT ${spName};`);
        return value;
      } catch (error) {
        try {
          await this.db.execAsync(`ROLLBACK TO SAVEPOINT ${spName};`);
          await this.db.execAsync(`RELEASE SAVEPOINT ${spName};`);
        } catch {
          // Preserve original failure if SQLite already rolled back or closed.
        }
        throw error;
      } finally {
        childHandle.invalidate();
      }
    });
  }

  async integrityCheck(): Promise<string> {
    this.assertActive();
    const row = await this.db.getFirstAsync<{ integrity_check?: string }>("PRAGMA integrity_check;");
    return row?.integrity_check ?? "unknown";
  }

  async simulateHardCrashMidTransaction(): Promise<void> {
    throw new Error(
      "OS-level SIGKILL simulation is executed via `adb shell am force-stop` on physical Android."
    );
  }

  async closeAsync(): Promise<void> {
    throw new OfflineSecurityError(
      "VAULT_LOCKED",
      "Cannot close database directly from a transaction handle."
    );
  }
}

/**
 * Native `expo-sqlite` + SQLCipher adapter implementing `SpikeSqliteAdapter` so verified
 * `SyncStore` and Vault metadata schemas run directly over an encrypted SQLCipher database.
 *
 * Uses a single SQLCipher-keyed connection serialized through a FIFO operation mutex (`opQueue`)
 * with explicit `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK` transactions rather than `expo-sqlite`'s
 * `withExclusiveTransactionAsync()` (which opens a fresh unkeyed `Transaction` connection before
 * running `BEGIN`, causing `SQLITE_NOTADB` under SQLCipher). Independent concurrent transactions
 * and top-level queries serialize strictly in FIFO order; only explicit `tx.withTransactionAsync`
 * calls create nested `SAVEPOINT`s.
 */
export class ExpoSqlCipherAdapter implements SpikeSqliteAdapter {
  private closed = false;
  private savepointSeq = 0;
  private opQueue: Promise<void> = Promise.resolve();

  private constructor(
    readonly dbName: string,
    private readonly db: ExpoSqliteDatabasePort,
    readonly cipherVersion: string | null
  ) {}

  static async openEncrypted(options: {
    readonly dbName: string;
    readonly rawKeyHex: string;
    readonly openDatabase: (dbName: string) => Promise<ExpoSqliteDatabasePort>;
    readonly verifyCipherVersion?: boolean;
  }): Promise<ExpoSqlCipherAdapter> {
    if (!SQLCIPHER_RAW_HEX_KEY_RE.test(options.rawKeyHex)) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "SQLCipher raw key must be exactly 64 hexadecimal characters (256-bit key)."
      );
    }

    const db = await options.openDatabase(options.dbName);
    try {
      // PRAGMA key MUST be the very first statement executed on an encrypted SQLCipher DB.
      await db.execAsync(`PRAGMA key = "x'${options.rawKeyHex.toLowerCase()}'";`);
      await db.execAsync("PRAGMA cipher_compatibility = 4;");
      let detectedCipherVersion: string | null = null;
      if (options.verifyCipherVersion) {
        const cipherRow = await db.getFirstAsync<{ cipher_version?: string }>(
          "PRAGMA cipher_version;"
        );
        if (!cipherRow?.cipher_version) {
          throw new OfflineSecurityError(
            "KEY_UNAVAILABLE",
            "Native SQLCipher runtime is not active (`PRAGMA cipher_version` returned empty)."
          );
        }
        detectedCipherVersion = cipherRow.cipher_version;
      }
      await db.execAsync("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON;");
      const check = await db.getFirstAsync<{ integrity_check?: string }>("PRAGMA integrity_check;");
      if (check?.integrity_check !== "ok") {
        throw new OfflineSecurityError(
          "DECRYPTION_OR_INTEGRITY_FAILED",
          "SQLCipher database failed integrity_check on open."
        );
      }
      return new ExpoSqlCipherAdapter(options.dbName, db, detectedCipherVersion);
    } catch (error) {
      await db.closeAsync();
      if (error instanceof OfflineSecurityError) {
        throw error;
      }
      // Never propagate raw SQL/PRAGMA text in case a driver echoes statements.
      throw new OfflineSecurityError(
        "DECRYPTION_OR_INTEGRITY_FAILED",
        "Failed to open or unlock encrypted SQLCipher database."
      );
    }
  }

  private assertOpen(): void {
    if (this.closed) {
      throw new OfflineSecurityError("VAULT_LOCKED", "Encrypted SQLCipher database is closed.");
    }
  }

  private enqueue<T>(fn: () => Promise<T>): Promise<T> {
    const next = this.opQueue.then(fn, fn);
    this.opQueue = next.then(
      () => undefined,
      () => undefined
    );
    return next;
  }

  async execAsync(source: string): Promise<void> {
    await this.enqueue(async () => {
      this.assertOpen();
      await this.db.execAsync(source);
    });
  }

  async getFirstAsync<T>(source: string, ...params: unknown[]): Promise<T | null> {
    return this.enqueue(async () => {
      this.assertOpen();
      return this.db.getFirstAsync<T>(source, ...(params as []));
    });
  }

  async getAllAsync<T>(source: string, ...params: unknown[]): Promise<T[]> {
    return this.enqueue(async () => {
      this.assertOpen();
      return this.db.getAllAsync<T>(source, ...(params as []));
    });
  }

  async runAsync(source: string, ...params: unknown[]): Promise<unknown> {
    return this.enqueue(async () => {
      this.assertOpen();
      return this.db.runAsync(source, ...(params as []));
    });
  }

  async withTransactionAsync<T>(fn: (tx: SpikeSqliteAdapter) => Promise<T>): Promise<T> {
    return this.enqueue(async () => {
      this.assertOpen();
      await this.db.execAsync("BEGIN IMMEDIATE;");
      const txHandle = new ExpoSqlCipherTransactionHandle(
        this.db,
        () => {
          this.savepointSeq += 1;
          return `tp_sp_${this.savepointSeq}`;
        },
        () => this.closed
      );
      try {
        const result = await fn(txHandle);
        await this.db.execAsync("COMMIT;");
        return result;
      } catch (error) {
        try {
          await this.db.execAsync("ROLLBACK;");
        } catch {
          // Preserve original failure if SQLite already rolled back.
        }
        throw error;
      } finally {
        txHandle.invalidate();
      }
    });
  }

  async integrityCheck(): Promise<string> {
    return this.enqueue(async () => {
      this.assertOpen();
      const row = await this.db.getFirstAsync<{ integrity_check?: string }>(
        "PRAGMA integrity_check;"
      );
      return row?.integrity_check ?? "unknown";
    });
  }

  async simulateHardCrashMidTransaction(): Promise<void> {
    throw new Error(
      "OS-level SIGKILL simulation is executed via `adb shell am force-stop` on physical Android."
    );
  }

  async closeAsync(): Promise<void> {
    await this.enqueue(async () => {
      if (!this.closed) {
        this.closed = true;
        await this.db.closeAsync();
      }
    });
  }
}

function joinUri(baseUri: string, ...segments: string[]): string {
  const cleanBase = baseUri.replace(/\/+$/, "");
  const cleanSegs = segments.map((s) => s.replace(/^\/+|\/+$/g, "")).filter(Boolean);
  return [cleanBase, ...cleanSegs].join("/");
}

/**
 * Native `expo-file-system` encrypted Vault file storage + atomic wipe-journal boundary.
 * Mirrors the verified `OFFSEC-01` three-tier key hierarchy (`device_root_key -> account_kek ->
 * scope_dek(key_epoch)`), per-account isolated directories, atomic staging (`tmp/*.part -> moveAsync`),
 * cryptographic-erasure-first cleanup, and fail-closed `recoverPendingWipes()`.
 */
export class ExpoEncryptedFileVault {
  readonly vaultRootUri: string;
  readonly accountHash: string;
  readonly accountDirName: string;
  readonly accountRootUri: string;
  readonly cacheDirUri: string;
  readonly tmpDirUri: string;
  readonly dbFilename: string;

  private unlocked = false;
  private deviceRootKey: Uint8Array | null = null;
  private accountKek: Uint8Array | null = null;
  private readonly scopeDeks = new Map<string, Uint8Array>();

  constructor(
    private readonly fileSystem: ExpoFileSystemPort,
    readonly accountId: string,
    private readonly keyVault: KeyVaultPort,
    private readonly cipher: AeadCipherPort
  ) {
    if (!fileSystem.documentDirectory) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "Expo FileSystem documentDirectory is unavailable."
      );
    }
    this.vaultRootUri = joinUri(fileSystem.documentDirectory, "tp_vault");
    this.accountHash = cipher.sha256Hex(`acct|${accountId}`).slice(0, 16);
    this.accountDirName = `acct_${this.accountHash}`;
    this.accountRootUri = joinUri(this.vaultRootUri, "accounts", this.accountDirName);
    this.cacheDirUri = joinUri(this.accountRootUri, "cache");
    this.tmpDirUri = joinUri(this.accountRootUri, "tmp");
    this.dbFilename = `tp_acct_${this.accountHash}.db`;
  }

  private get journalUri(): string {
    return joinUri(this.vaultRootUri, WIPE_JOURNAL_FILENAME);
  }

  private scopeHashOf(scopeId: string): string {
    return this.cipher.sha256Hex(`scope|${this.accountId}|${scopeId}`);
  }

  private accountKekKeyName(): string {
    return `tp.offsec.v1.acct.${this.accountHash}.kek`;
  }

  private sqlCipherDbKeyName(): string {
    return `tp.offsec.v1.acct.${this.accountHash}.dbkey`;
  }

  private scopeDekKeyName(scopeHash: string, keyEpoch: number): string {
    return `tp.offsec.v1.acct.${this.accountHash}.scope.${scopeHash.slice(0, 16)}.e${keyEpoch}.dek`;
  }

  private async readJournal(): Promise<PendingWipeEntry[]> {
    const info = await this.fileSystem.getInfoAsync(this.journalUri);
    if (!info.exists) {
      return [];
    }
    const raw = await this.fileSystem.readAsStringAsync(this.journalUri, { encoding: "utf8" });
    const parsed = JSON.parse(raw) as { entries?: PendingWipeEntry[] };
    return parsed.entries ?? [];
  }

  private async writeJournal(entries: readonly PendingWipeEntry[]): Promise<void> {
    await this.fileSystem.makeDirectoryAsync(this.vaultRootUri, { intermediates: true });
    const tmpUri = joinUri(
      this.vaultRootUri,
      `.${WIPE_JOURNAL_FILENAME}.${bytesToHex(await this.cipher.randomBytes(6))}.tmp`
    );
    await this.fileSystem.writeAsStringAsync(
      tmpUri,
      JSON.stringify({ schemaVersion: 1, entries }, null, 2),
      { encoding: "utf8" }
    );
    await this.fileSystem.moveAsync({ from: tmpUri, to: this.journalUri });
  }

  private async hasPendingWipe(scopeId?: string): Promise<boolean> {
    const entries = await this.readJournal();
    const expectedScopeHash = scopeId !== undefined ? this.scopeHashOf(scopeId) : undefined;
    return entries.some(
      (entry) =>
        entry.accountHash === this.accountHash &&
        (entry.kind === "ACCOUNT_FULL" ||
          (entry.kind === "SCOPE_SELECTIVE" &&
            expectedScopeHash !== undefined &&
            entry.scopeHash === expectedScopeHash))
    );
  }

  async unlock(options?: { createIfMissing?: boolean }): Promise<void> {
    if (await this.hasPendingWipe()) {
      throw new OfflineSecurityError(
        "WIPE_PENDING_ACCESS_DENIED",
        "Account has an unfinished wipe journal entry; run recoverPendingWipes() first."
      );
    }

    const createIfMissing = options?.createIfMissing ?? true;
    const rootKey = await this.loadOrCreateRootKey(createIfMissing);
    const kek = await this.loadOrCreateAccountKek(rootKey, createIfMissing);

    await this.fileSystem.makeDirectoryAsync(this.cacheDirUri, { intermediates: true });
    await this.fileSystem.makeDirectoryAsync(this.tmpDirUri, { intermediates: true });

    this.deviceRootKey = rootKey;
    this.accountKek = kek;
    this.unlocked = true;
  }

  lock(): void {
    this.deviceRootKey?.fill(0);
    this.deviceRootKey = null;
    this.accountKek?.fill(0);
    this.accountKek = null;
    for (const dek of this.scopeDeks.values()) {
      dek.fill(0);
    }
    this.scopeDeks.clear();
    this.unlocked = false;
  }

  /**
   * Derives or retrieves the per-account 256-bit SQLCipher database key wrapped under `account_kek`
   * inside `KeyVaultPort`.
   */
  async getOrCreateSqlCipherKeyHex(createIfMissing = true): Promise<string> {
    if (!this.unlocked || !this.accountKek) {
      throw new OfflineSecurityError("VAULT_LOCKED", "Unlock vault before requesting DB key.");
    }
    const keyName = this.sqlCipherDbKeyName();
    const aad = `wrap-dbkey|v1|${this.accountId}`;
    const existing = await this.keyVault.getItem(keyName);
    if (existing !== null) {
      const raw = await this.cipher.decryptAes256Gcm(
        this.accountKek,
        base64ToBytes(existing),
        aad
      );
      const hex = bytesToHex(raw);
      raw.fill(0);
      return hex;
    }
    if (!createIfMissing) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "SQLCipher DB key is unavailable.");
    }
    const candidate = await this.cipher.randomBytes(32);
    const wrapped = await this.cipher.encryptAes256Gcm(this.accountKek, candidate, aad);
    candidate.fill(0);
    const stored = await this.keyVault.setItemIfAbsent(keyName, bytesToBase64(wrapped));
    const winning = await this.cipher.decryptAes256Gcm(
      this.accountKek,
      base64ToBytes(stored.value),
      aad
    );
    const hex = bytesToHex(winning);
    winning.fill(0);
    return hex;
  }

  private async loadOrCreateRootKey(createIfMissing: boolean): Promise<Uint8Array> {
    const existing = await this.keyVault.getItem(DEVICE_ROOT_KEY_NAME);
    if (existing !== null) {
      return base64ToBytes(existing);
    }
    if (!createIfMissing) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Device root key unavailable.");
    }
    const candidate = await this.cipher.randomBytes(32);
    const encoded = bytesToBase64(candidate);
    candidate.fill(0);
    const stored = await this.keyVault.setItemIfAbsent(DEVICE_ROOT_KEY_NAME, encoded);
    return base64ToBytes(stored.value);
  }

  private async loadOrCreateAccountKek(
    rootKey: Uint8Array,
    createIfMissing: boolean
  ): Promise<Uint8Array> {
    const keyName = this.accountKekKeyName();
    const aad = `wrap-kek|v1|${this.accountId}`;
    const existing = await this.keyVault.getItem(keyName);
    if (existing !== null) {
      return this.cipher.decryptAes256Gcm(rootKey, base64ToBytes(existing), aad);
    }
    if (!createIfMissing) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Account KEK unavailable.");
    }
    const candidate = await this.cipher.randomBytes(32);
    const wrapped = await this.cipher.encryptAes256Gcm(rootKey, candidate, aad);
    candidate.fill(0);
    const stored = await this.keyVault.setItemIfAbsent(keyName, bytesToBase64(wrapped));
    return this.cipher.decryptAes256Gcm(rootKey, base64ToBytes(stored.value), aad);
  }

  private async getOrCreateScopeDek(
    scopeId: string,
    keyEpoch: number,
    createIfMissing: boolean
  ): Promise<Uint8Array> {
    if (await this.hasPendingWipe(scopeId)) {
      throw new OfflineSecurityError(
        "WIPE_PENDING_ACCESS_DENIED",
        "Pending wipe blocks scope access."
      );
    }
    if (!this.unlocked || !this.accountKek) {
      throw new OfflineSecurityError("VAULT_LOCKED", "Vault is locked.");
    }
    const sHash = this.scopeHashOf(scopeId);
    const cacheKey = `${sHash}:${keyEpoch}`;
    const cached = this.scopeDeks.get(cacheKey);
    if (cached) {
      return cached;
    }

    const keyName = this.scopeDekKeyName(sHash, keyEpoch);
    const aad = `wrap-dek|v1|${this.accountId}|${scopeId}|${keyEpoch}`;
    const existing = await this.keyVault.getItem(keyName);
    if (existing !== null) {
      const unwrapped = await this.cipher.decryptAes256Gcm(
        this.accountKek,
        base64ToBytes(existing),
        aad
      );
      this.scopeDeks.set(cacheKey, unwrapped);
      return unwrapped;
    }
    if (!createIfMissing) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Scope DEK unavailable.");
    }
    const candidate = await this.cipher.randomBytes(32);
    const wrapped = await this.cipher.encryptAes256Gcm(this.accountKek, candidate, aad);
    candidate.fill(0);
    const stored = await this.keyVault.setItemIfAbsent(keyName, bytesToBase64(wrapped));
    const winning = await this.cipher.decryptAes256Gcm(
      this.accountKek,
      base64ToBytes(stored.value),
      aad
    );
    const alreadyCached = this.scopeDeks.get(cacheKey);
    if (alreadyCached !== undefined) {
      winning.fill(0);
      return alreadyCached;
    }
    this.scopeDeks.set(cacheKey, winning);
    return winning;
  }

  async writeEncryptedBlob(input: {
    readonly scopeId: string;
    readonly documentId: string;
    readonly keyEpoch?: number;
    readonly content: Uint8Array;
  }): Promise<{ readonly cacheId: string; readonly blobUri: string; readonly sha256: string }> {
    const keyEpoch = input.keyEpoch ?? 1;
    const dek = await this.getOrCreateScopeDek(input.scopeId, keyEpoch, true);
    const cacheId = bytesToHex(await this.cipher.randomBytes(16));
    const sha256 = this.cipher.sha256Hex(input.content);
    const aad = `vault-blob|v1|${this.accountId}|${input.scopeId}|${cacheId}|${keyEpoch}|${sha256}`;
    const encrypted = await this.cipher.encryptAes256Gcm(dek, input.content, aad);

    const stageUri = joinUri(this.tmpDirUri, `${cacheId}.part`);
    const finalUri = joinUri(this.cacheDirUri, `${cacheId}.enc`);
    await this.fileSystem.makeDirectoryAsync(this.tmpDirUri, { intermediates: true });
    await this.fileSystem.makeDirectoryAsync(this.cacheDirUri, { intermediates: true });
    await this.fileSystem.writeAsStringAsync(stageUri, bytesToBase64(encrypted), {
      encoding: "base64",
    });
    await this.fileSystem.moveAsync({ from: stageUri, to: finalUri });
    return { cacheId, blobUri: finalUri, sha256 };
  }

  async readEncryptedBlob(input: {
    readonly scopeId: string;
    readonly cacheId: string;
    readonly expectedSha256: string;
    readonly keyEpoch?: number;
  }): Promise<Uint8Array> {
    const keyEpoch = input.keyEpoch ?? 1;
    const dek = await this.getOrCreateScopeDek(input.scopeId, keyEpoch, false);
    const finalUri = joinUri(this.cacheDirUri, `${input.cacheId}.enc`);
    const info = await this.fileSystem.getInfoAsync(finalUri);
    if (!info.exists) {
      throw new OfflineSecurityError("CACHE_ENTRY_NOT_FOUND", "Encrypted cache blob not found.");
    }
    const rawB64 = await this.fileSystem.readAsStringAsync(finalUri, { encoding: "base64" });
    const aad = `vault-blob|v1|${this.accountId}|${input.scopeId}|${input.cacheId}|${keyEpoch}|${input.expectedSha256}`;
    const plaintext = await this.cipher.decryptAes256Gcm(dek, base64ToBytes(rawB64), aad);
    if (this.cipher.sha256Hex(plaintext) !== input.expectedSha256) {
      throw new OfflineSecurityError(
        "DECRYPTION_OR_INTEGRITY_FAILED",
        "Encrypted blob SHA-256 verification failed."
      );
    }
    return plaintext;
  }

  async wipeAccount(
    reason: "LOGOUT" | "REMOTE_SESSION_REVOKED",
    options?: { readonly crashAt?: CrashPoint; readonly onCloseDb?: () => Promise<void> }
  ): Promise<{ readonly wipeId: string; readonly keysDestroyed: number }> {
    const prefix = `tp.offsec.v1.acct.${this.accountHash}.`;
    const targetKeyNames = (await this.keyVault.listKeys()).filter((k) => k.startsWith(prefix));
    const cacheInfo = await this.fileSystem.getInfoAsync(this.cacheDirUri);
    const cacheFiles = cacheInfo.exists ? await this.fileSystem.readDirectoryAsync(this.cacheDirUri) : [];
    const targetBlobRelPaths = cacheFiles.sort().map((name) => `cache/${name}`);
    const wipeId = `wipe-native-${bytesToHex(await this.cipher.randomBytes(6))}`;

    const entry: PendingWipeEntry = {
      wipeId,
      accountHash: this.accountHash,
      accountDirName: this.accountDirName,
      kind: "ACCOUNT_FULL",
      reason,
      createdAtMs: Date.now(),
      phase: "JOURNALED",
      targetKeyNames,
      targetBlobRelPaths,
    };
    const entries = (await this.readJournal()).filter((e) => e.wipeId !== wipeId);
    entries.push(entry);
    await this.writeJournal(entries);

    if (options?.crashAt === "AFTER_JOURNAL") {
      this.lock();
      await options.onCloseDb?.();
      throw new SimulatedCrashError("AFTER_JOURNAL", wipeId);
    }

    // Cryptographic erasure FIRST.
    let keysDestroyed = 0;
    for (const keyName of targetKeyNames) {
      await this.keyVault.deleteItem(keyName);
      keysDestroyed += 1;
    }
    this.lock();

    entry.phase = "KEYS_DESTROYED";
    await this.writeJournal(entries);

    if (options?.crashAt === "AFTER_KEY_DESTROY") {
      await options.onCloseDb?.();
      throw new SimulatedCrashError("AFTER_KEY_DESTROY", wipeId);
    }

    await options?.onCloseDb?.();

    if (options?.crashAt === "MID_FILE_PURGE") {
      const firstRel = targetBlobRelPaths[0];
      if (firstRel) {
        await this.fileSystem.deleteAsync(joinUri(this.accountRootUri, firstRel), {
          idempotent: true,
        });
      }
      throw new SimulatedCrashError("MID_FILE_PURGE", wipeId);
    }

    await this.fileSystem.deleteAsync(this.accountRootUri, { idempotent: true });
    // Also remove Expo SQLite's database files (DB, WAL, SHM) after cryptographic key erasure.
    if (this.fileSystem.documentDirectory) {
      const sqliteBase = joinUri(this.fileSystem.documentDirectory, "SQLite", this.dbFilename);
      for (const suffix of ["", "-wal", "-shm"]) {
        await this.fileSystem.deleteAsync(`${sqliteBase}${suffix}`, { idempotent: true });
      }
    }
    await this.writeJournal(entries.filter((e) => e.wipeId !== wipeId));
    return { wipeId, keysDestroyed };
  }

  static async recoverPendingWipes(
    fileSystem: ExpoFileSystemPort,
    keyVault: KeyVaultPort
  ): Promise<WipeRecoveryReport> {
    if (!fileSystem.documentDirectory) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "Expo FileSystem documentDirectory is unavailable."
      );
    }
    const vaultRootUri = joinUri(fileSystem.documentDirectory, "tp_vault");
    const journalUri = joinUri(vaultRootUri, WIPE_JOURNAL_FILENAME);
    const info = await fileSystem.getInfoAsync(journalUri);
    if (!info.exists) {
      return { recoveredWipeIds: [], keysDeleted: 0, filesRemoved: 0, remainingPendingWipes: 0 };
    }

    const parsed = JSON.parse(
      await fileSystem.readAsStringAsync(journalUri, { encoding: "utf8" })
    ) as { entries?: PendingWipeEntry[] };
    const entries = [...(parsed.entries ?? [])];
    const remaining: PendingWipeEntry[] = [...entries];
    const recoveredWipeIds: string[] = [];
    let keysDeleted = 0;
    let filesRemoved = 0;

    const persistRemainingAtomically = async (): Promise<void> => {
      const tmpUri = joinUri(
        vaultRootUri,
        `.${WIPE_JOURNAL_FILENAME}.recover.${Date.now()}.tmp`
      );
      await fileSystem.writeAsStringAsync(
        tmpUri,
        JSON.stringify({ schemaVersion: 1, entries: remaining }, null, 2),
        { encoding: "utf8" }
      );
      await fileSystem.moveAsync({ from: tmpUri, to: journalUri });
    };

    for (const entry of entries) {
      const prefix = `tp.offsec.v1.acct.${entry.accountHash}.`;
      const allKeys = await keyVault.listKeys();
      const targetKeys = new Set<string>([
        ...entry.targetKeyNames,
        ...allKeys.filter((k) => k.startsWith(prefix)),
      ]);
      for (const k of targetKeys) {
        if ((await keyVault.getItem(k)) !== null) {
          await keyVault.deleteItem(k);
          keysDeleted += 1;
        }
      }

      const accountRootUri = joinUri(vaultRootUri, "accounts", entry.accountDirName);
      const acctInfo = await fileSystem.getInfoAsync(accountRootUri);
      if (acctInfo.exists) {
        await fileSystem.deleteAsync(accountRootUri, { idempotent: true });
        filesRemoved += Math.max(1, entry.targetBlobRelPaths.length);
      }

      // Also purge Expo SQLite DB, WAL, and SHM files for the wiped account.
      const sqliteBase = joinUri(
        fileSystem.documentDirectory,
        "SQLite",
        `tp_acct_${entry.accountHash}.db`
      );
      for (const suffix of ["", "-wal", "-shm"]) {
        const dbUri = `${sqliteBase}${suffix}`;
        const dbInfo = await fileSystem.getInfoAsync(dbUri);
        if (dbInfo.exists) {
          await fileSystem.deleteAsync(dbUri, { idempotent: true });
          filesRemoved += 1;
        }
      }

      const idx = remaining.findIndex((item) => item.wipeId === entry.wipeId);
      if (idx >= 0) {
        remaining.splice(idx, 1);
      }
      await persistRemainingAtomically();
      recoveredWipeIds.push(entry.wipeId);
    }

    return {
      recoveredWipeIds,
      keysDeleted,
      filesRemoved,
      remainingPendingWipes: remaining.length,
    };
  }
}

export interface NativeClosureWorkflowResult {
  readonly signedInSubject: string;
  readonly offlineTripId: string;
  readonly badgeAfterOfflineRestart: string;
  readonly badgeAfterOnlineSync: string;
  readonly offlineReadAfterSecondRestartTitle: string;
  readonly vaultDocumentId: string;
  readonly vaultRevokeInvalidatedGrant: boolean;
  readonly redactedTelemetryEvents: readonly Record<string, unknown>[];
}

/**
 * Orchestrates the combined ARCH-01 + OFFSEC-01 + DOC-00 closure scenario against native
 * SecureStore, SQLCipher, and Expo FileSystem ports (executable on physical Android and
 * host-testable against real SQLite + in-process ports).
 */
export async function runNativeClosureWorkflow(params: {
  readonly baseUrl: string;
  readonly accountId: string;
  readonly accessToken: string;
  readonly otherAccountToken: string;
  readonly syntheticPdfBytes: Uint8Array;
  readonly keyVault: ExpoSecureStoreKeyVault;
  readonly fileSystem: ExpoFileSystemPort;
  readonly cipher: AeadCipherPort;
  readonly openSqlCipherDb: (dbName: string, rawKeyHex: string) => Promise<SpikeSqliteAdapter>;
  readonly fetchImpl: typeof fetch;
  readonly setApiReachable: (reachable: boolean) => Promise<void>;
}): Promise<NativeClosureWorkflowResult> {
  const telemetry: Record<string, unknown>[] = [];
  const emitLog = (payload: Record<string, unknown>): void => {
    telemetry.push(redactMobileLogPayload(payload));
  };

  // 1. Hardware keystore token & vault key provisioning + /api/v1/me sign-in check.
  await params.keyVault.assertHardwareAvailable();
  await params.keyVault.setItem("tp.auth.access_token", params.accessToken);
  const fileVault = new ExpoEncryptedFileVault(
    params.fileSystem,
    params.accountId,
    params.keyVault,
    params.cipher
  );
  await fileVault.unlock({ createIfMissing: true });
  const dbKeyHex = await fileVault.getOrCreateSqlCipherKeyHex(true);

  await params.setApiReachable(true);
  const meRes = await params.fetchImpl(`${params.baseUrl}/api/v1/me`, {
    headers: { Authorization: `Bearer ${params.accessToken}` },
  });
  if (!meRes.ok) {
    throw new Error(`Sign-in /api/v1/me failed with status ${meRes.status}`);
  }
  const meBody = (await meRes.json()) as { subject: string };
  emitLog({
    event: "closure_signin_ok",
    route: "/api/v1/me",
    method: "GET",
    statusCode: meRes.status,
    platform: "android",
  });

  // 2. Offline Phase 1: remove API connectivity -> create Trip locally -> cold restart #1.
  await params.setApiReachable(false);
  let offlineTripId = "";
  {
    const db1 = await params.openSqlCipherDb(fileVault.dbFilename, dbKeyHex);
    try {
      const store1 = new SyncStore(db1);
      await store1.initialize();
      const coordinator1 = new SyncCoordinator({
        baseUrl: params.baseUrl,
        store: store1,
        deviceId: "android-closure-dev-1",
        getAccessToken: () => params.keyVault.getItem("tp.auth.access_token"),
        fetchImpl: params.fetchImpl,
      });
      const offlineTripIdCandidate = `00000000-0000-4000-8000-${bytesToHex(
        await params.cipher.randomBytes(6)
      )}`;
      await store1.queueCreateTrip({
        operationId: `closure-op-${bytesToHex(await params.cipher.randomBytes(8))}`,
        tripId: offlineTripIdCandidate,
        title: "Kyoto Offline Closure Trip",
        destination: "Kyoto, JP",
        notes: "Created with API isolated offline",
        clientCreatedAtIso: new Date().toISOString(),
      });
      offlineTripId = offlineTripIdCandidate;
      const offlineSync = await coordinator1.syncOnce();
      if (offlineSync.status !== "OFFLINE") {
        throw new Error(`Expected OFFLINE status during Offline Phase 1, got ${offlineSync.status}`);
      }
    } finally {
      await db1.closeAsync();
    }
  }

  // Cold restart #1 (reopen encrypted DB using key retrieved from SecureStore).
  fileVault.lock();
  await fileVault.unlock({ createIfMissing: false });
  const restartedKeyHex = await fileVault.getOrCreateSqlCipherKeyHex(false);
  let badgeAfterOfflineRestart = "";
  let badgeAfterOnlineSync = "";
  let vaultDocumentId = "";
  let vaultRevokeInvalidatedGrant = false;

  {
    const db2 = await params.openSqlCipherDb(fileVault.dbFilename, restartedKeyHex);
    try {
      const store2 = new SyncStore(db2);
      await store2.initialize();
      const tripsBeforeSync: VisibleTripView[] = await store2.listVisibleTrips();
      const pendingTrip = tripsBeforeSync.find((t) => t.id === offlineTripId);
      if (!pendingTrip) {
        throw new Error("Offline Trip missing after Cold Restart #1.");
      }
      badgeAfterOfflineRestart = pendingTrip.syncBadge;

      // 3. Online Phase: restore API connectivity -> sync Trip -> verify DOC-00 Vault round-trip.
      await params.setApiReachable(true);
      const coordinator2 = new SyncCoordinator({
        baseUrl: params.baseUrl,
        store: store2,
        deviceId: "android-closure-dev-1",
        getAccessToken: () => params.keyVault.getItem("tp.auth.access_token"),
        fetchImpl: params.fetchImpl,
      });
      const synced = await coordinator2.syncOnce();
      if (synced.status !== "OK") {
        throw new Error(`Expected OK online sync, got ${synced.status}`);
      }
      const syncedTrip = (await store2.listVisibleTrips()).find((t) => t.id === offlineTripId);
      if (!syncedTrip) {
        throw new Error("Synced Trip missing after online sync.");
      }
      badgeAfterOnlineSync = syncedTrip.syncBadge;

      // DOC-00 private passport upload -> short-lived grant -> download -> encrypted file cache ->
      // cross-account IDOR 403 -> immediate revocation + local cryptographic wipe.
      const sha256 = params.cipher.sha256Hex(params.syntheticPdfBytes);
      const uploadBody = params.syntheticPdfBytes.slice().buffer;
      const uploadRes = await params.fetchImpl(`${params.baseUrl}/_spike/v1/vault/documents`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${params.accessToken}`,
          "Content-Type": "application/pdf",
          "X-Trip-Id": offlineTripId,
          "X-Document-Category": "PASSPORT",
          "X-Content-SHA256": sha256,
        },
        body: uploadBody,
      });
      if (uploadRes.status !== 201) {
        throw new Error(`Vault upload failed with status ${uploadRes.status}`);
      }
      const uploaded = (await uploadRes.json()) as { document_id: string };
      vaultDocumentId = uploaded.document_id;

      // Cross-account IDOR must fail closed with 403.
      const idorRes = await params.fetchImpl(
        `${params.baseUrl}/_spike/v1/vault/documents/${vaultDocumentId}`,
        { headers: { Authorization: `Bearer ${params.otherAccountToken}` } }
      );
      if (idorRes.status !== 403) {
        throw new Error(`Expected cross-account IDOR 403, got ${idorRes.status}`);
      }

      const grantRes = await params.fetchImpl(
        `${params.baseUrl}/_spike/v1/vault/documents/${vaultDocumentId}/access-grant?ttl_seconds=60`,
        {
          method: "POST",
          headers: { Authorization: `Bearer ${params.accessToken}` },
        }
      );
      const { grant_token: grantToken } = (await grantRes.json()) as { grant_token: string };

      const dlRes = await params.fetchImpl(
        `${params.baseUrl}/_spike/v1/vault/documents/${vaultDocumentId}/download`,
        {
          headers: {
            Authorization: `Bearer ${params.accessToken}`,
            "X-Vault-Grant": grantToken,
          },
        }
      );
      if (dlRes.status !== 200) {
        throw new Error(`Vault download failed with status ${dlRes.status}`);
      }
      const downloadedBytes = new Uint8Array(await dlRes.arrayBuffer());
      const cached = await fileVault.writeEncryptedBlob({
        scopeId: `trip:${offlineTripId}`,
        documentId: vaultDocumentId,
        content: downloadedBytes,
      });
      const verifiedRead = await fileVault.readEncryptedBlob({
        scopeId: `trip:${offlineTripId}`,
        cacheId: cached.cacheId,
        expectedSha256: cached.sha256,
      });
      if (utf8Decode(verifiedRead) !== utf8Decode(params.syntheticPdfBytes)) {
        throw new Error("Decrypted cached passport bytes mismatch.");
      }

      // Revoke document and prove unexpired grant immediately returns 403.
      const revokeRes = await params.fetchImpl(
        `${params.baseUrl}/_spike/v1/vault/documents/${vaultDocumentId}/revoke?purge_object=true`,
        {
          method: "POST",
          headers: { Authorization: `Bearer ${params.accessToken}` },
        }
      );
      if (revokeRes.status !== 200) {
        throw new Error(`Vault revoke failed with status ${revokeRes.status}`);
      }
      const replayRes = await params.fetchImpl(
        `${params.baseUrl}/_spike/v1/vault/documents/${vaultDocumentId}/download`,
        {
          headers: {
            Authorization: `Bearer ${params.accessToken}`,
            "X-Vault-Grant": grantToken,
          },
        }
      );
      vaultRevokeInvalidatedGrant = replayRes.status === 403;
      emitLog({
        event: "closure_vault_revoked",
        route: "/_spike/v1/vault/documents/{document_id}/revoke",
        method: "POST",
        statusCode: revokeRes.status,
        reason: "SCOPE_REVOKED",
      });
    } finally {
      await db2.closeAsync();
    }
  }

  // 4. Offline Phase 2: remove API connectivity -> cold restart #2 -> read synced Trip offline.
  await params.setApiReachable(false);
  fileVault.lock();
  await fileVault.unlock({ createIfMissing: false });
  const keyHex3 = await fileVault.getOrCreateSqlCipherKeyHex(false);
  let offlineReadAfterSecondRestartTitle = "";
  {
    const db3 = await params.openSqlCipherDb(fileVault.dbFilename, keyHex3);
    try {
      const store3 = new SyncStore(db3);
      await store3.initialize();
      const tripOffline = (await store3.listVisibleTrips()).find((t) => t.id === offlineTripId);
      if (!tripOffline || tripOffline.syncBadge !== "Synced") {
        throw new Error("Synced Trip not readable offline after Cold Restart #2.");
      }
      offlineReadAfterSecondRestartTitle = tripOffline.title;
    } finally {
      await db3.closeAsync();
    }
  }

  // Final cleanup of account keys & encrypted cache.
  await fileVault.wipeAccount("LOGOUT");
  await params.keyVault.deleteItem("tp.auth.access_token");

  return {
    signedInSubject: meBody.subject,
    offlineTripId,
    badgeAfterOfflineRestart,
    badgeAfterOnlineSync,
    offlineReadAfterSecondRestartTitle,
    vaultDocumentId,
    vaultRevokeInvalidatedGrant,
    redactedTelemetryEvents: telemetry,
  };
}

export { utf8Encode as utf8Bytes, utf8Decode as utf8String };
