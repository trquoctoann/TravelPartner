import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import { RealSqliteBridgeAdapter } from "../spike_arch_sync_01/realSqliteAdapter";

const AES_GCM_ALGO = "aes-256-gcm";
const AES_KEY_BYTES = 32;
const AES_IV_BYTES = 12;
const AES_AUTH_TAG_BYTES = 16;
const ENVELOPE_VERSION = 0x01;
const KEY_VAULT_MAX_VALUE_BYTES = 512;

export type OfflineSecurityErrorCode =
  | "VAULT_LOCKED"
  | "KEY_UNAVAILABLE"
  | "KEY_VAULT_PAYLOAD_TOO_LARGE"
  | "WIPE_PENDING_ACCESS_DENIED"
  | "ACCOUNT_ISOLATION_VIOLATION"
  | "DECRYPTION_OR_INTEGRITY_FAILED"
  | "CACHE_ENTRY_NOT_FOUND"
  | "SESSION_REVOKED";

export class OfflineSecurityError extends Error {
  constructor(
    readonly code: OfflineSecurityErrorCode,
    message: string
  ) {
    super(message);
    this.name = "OfflineSecurityError";
  }
}

export type CrashPoint = "AFTER_JOURNAL" | "AFTER_KEY_DESTROY" | "MID_FILE_PURGE";

export class SimulatedCrashError extends Error {
  constructor(
    readonly crashPoint: CrashPoint,
    readonly wipeId: string
  ) {
    super(`Simulated process crash during wipe at phase ${crashPoint} (wipeId=${wipeId}).`);
    this.name = "SimulatedCrashError";
  }
}

/**
 * Port abstracting platform key storage (`expo-secure-store` backed by Android Keystore / iOS
 * Keychain on physical hardware). Only small key material may ever be stored here.
 */
export interface KeyVaultPort {
  readonly runtimeKind: "HOST_SIMULATED_KEY_VAULT" | "HARDWARE_KEYSTORE";
  readonly isHardwareBacked: boolean;
  getItem(key: string): Promise<string | null>;
  setItem(key: string, value: string): Promise<void>;
  /**
   * Atomically persists `value` only when `key` does not yet exist and returns the winning
   * persisted value so concurrent key provisioning never overwrites an existing key.
   */
  setItemIfAbsent(key: string, value: string): Promise<{ created: boolean; value: string }>;
  deleteItem(key: string): Promise<void>;
  listKeys(): Promise<string[]>;
}

function sha256Hex(input: string | Buffer): string {
  return crypto.createHash("sha256").update(input).digest("hex");
}

function writeFileAtomically(filePath: string, data: string | Buffer): void {
  const dir = path.dirname(filePath);
  fs.mkdirSync(dir, { recursive: true });
  const tmpPath = path.join(
    dir,
    `.${path.basename(filePath)}.tmp.${crypto.randomBytes(8).toString("hex")}`
  );
  const fd = fs.openSync(tmpPath, "w", 0o600);
  try {
    if (typeof data === "string") {
      fs.writeSync(fd, data, undefined, "utf-8");
    } else {
      fs.writeSync(fd, data, 0, data.length, 0);
    }
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
  fs.renameSync(tmpPath, filePath);
}

function removeFileIfExists(filePath: string): boolean {
  if (!fs.existsSync(filePath)) {
    return false;
  }
  fs.rmSync(filePath, { force: true });
  return true;
}

function removeDirRecursiveIfExists(dirPath: string): number {
  if (!fs.existsSync(dirPath)) {
    return 0;
  }
  const filesRemoved = countFilesRecursive(dirPath);
  fs.rmSync(dirPath, { recursive: true, force: true });
  return filesRemoved;
}

function countFilesRecursive(dirPath: string): number {
  if (!fs.existsSync(dirPath)) {
    return 0;
  }
  let count = 0;
  for (const entry of fs.readdirSync(dirPath, { withFileTypes: true })) {
    const fullPath = path.join(dirPath, entry.name);
    if (entry.isDirectory()) {
      count += countFilesRecursive(fullPath);
    } else {
      count += 1;
    }
  }
  return count;
}

function encryptAead(key: Buffer, plaintext: Buffer, aad: string): Buffer {
  if (key.length !== AES_KEY_BYTES) {
    throw new OfflineSecurityError("KEY_UNAVAILABLE", "Invalid AES-256 key length.");
  }
  const iv = crypto.randomBytes(AES_IV_BYTES);
  const cipher = crypto.createCipheriv(AES_GCM_ALGO, key, iv);
  cipher.setAAD(Buffer.from(aad, "utf-8"));
  const encrypted = Buffer.concat([cipher.update(plaintext), cipher.final()]);
  const authTag = cipher.getAuthTag();
  return Buffer.concat([Buffer.from([ENVELOPE_VERSION]), iv, authTag, encrypted]);
}

function decryptAead(key: Buffer, envelope: Buffer, aad: string): Buffer {
  if (key.length !== AES_KEY_BYTES) {
    throw new OfflineSecurityError("KEY_UNAVAILABLE", "Invalid AES-256 key length.");
  }
  const minLength = 1 + AES_IV_BYTES + AES_AUTH_TAG_BYTES;
  if (envelope.length < minLength) {
    throw new OfflineSecurityError(
      "DECRYPTION_OR_INTEGRITY_FAILED",
      "Encrypted payload is truncated or malformed."
    );
  }
  const version = envelope[0];
  if (version !== ENVELOPE_VERSION) {
    throw new OfflineSecurityError(
      "DECRYPTION_OR_INTEGRITY_FAILED",
      `Unsupported encrypted envelope version: ${String(version)}.`
    );
  }
  const iv = envelope.subarray(1, 1 + AES_IV_BYTES);
  const authTag = envelope.subarray(1 + AES_IV_BYTES, minLength);
  const ciphertext = envelope.subarray(minLength);
  try {
    const decipher = crypto.createDecipheriv(AES_GCM_ALGO, key, iv);
    decipher.setAAD(Buffer.from(aad, "utf-8"));
    decipher.setAuthTag(authTag);
    return Buffer.concat([decipher.update(ciphertext), decipher.final()]);
  } catch {
    throw new OfflineSecurityError(
      "DECRYPTION_OR_INTEGRITY_FAILED",
      "AEAD authentication or key/AAD verification failed."
    );
  }
}

const storePathMutexQueues = new Map<string, Promise<void>>();
const inFlightKeyProvisions = new WeakMap<KeyVaultPort, Map<string, Promise<string>>>();

async function runSerializedForPath<T>(storePath: string, fn: () => Promise<T> | T): Promise<T> {
  const normalizedPath = path.resolve(storePath);
  const previous = storePathMutexQueues.get(normalizedPath) ?? Promise.resolve();
  let releaseCurrent: () => void = () => {};
  const current = new Promise<void>((resolve) => {
    releaseCurrent = resolve;
  });
  const chained = previous.then(() => current);
  storePathMutexQueues.set(normalizedPath, chained);

  await previous;
  try {
    return await fn();
  } finally {
    releaseCurrent();
    if (storePathMutexQueues.get(normalizedPath) === chained) {
      storePathMutexQueues.delete(normalizedPath);
    }
  }
}

async function provisionKeyOnce(
  keyVault: KeyVaultPort,
  keyName: string,
  buildCandidate: () => { encodedValue: string; zeroizeCandidate: () => void }
): Promise<{ created: boolean; value: string }> {
  let vaultFlights = inFlightKeyProvisions.get(keyVault);
  if (vaultFlights === undefined) {
    vaultFlights = new Map<string, Promise<string>>();
    inFlightKeyProvisions.set(keyVault, vaultFlights);
  }

  const existingFlight = vaultFlights.get(keyName);
  if (existingFlight !== undefined) {
    return { created: false, value: await existingFlight };
  }

  let createdByThisCall = false;
  const flight = (async (): Promise<string> => {
    const existing = await keyVault.getItem(keyName);
    if (existing !== null) {
      return existing;
    }
    const candidate = buildCandidate();
    try {
      const result = await keyVault.setItemIfAbsent(keyName, candidate.encodedValue);
      createdByThisCall = result.created;
      if (!result.created) {
        candidate.zeroizeCandidate();
      }
      return result.value;
    } catch (error) {
      candidate.zeroizeCandidate();
      throw error;
    }
  })();

  vaultFlights.set(keyName, flight);
  try {
    const winningValue = await flight;
    return { created: createdByThisCall, value: winningValue };
  } finally {
    if (vaultFlights.get(keyName) === flight) {
      vaultFlights.delete(keyName);
    }
  }
}

/**
 * Host-only persisted key vault simulation.
 *
 * IMPORTANT: This is NOT Android Keystore / StrongBox or iOS Keychain hardware protection.
 * It enforces the same small-key-only contract (`<= 512` bytes per entry) and persists across
 * simulated process restarts so key hierarchy, locking, and cryptographic erasure can be tested
 * deterministically on host.
 */
export class HostSimulatedKeyVault implements KeyVaultPort {
  readonly runtimeKind = "HOST_SIMULATED_KEY_VAULT" as const;
  readonly isHardwareBacked = false as const;

  private readonly storePath: string;

  constructor(storePath: string) {
    this.storePath = storePath;
  }

  private readAll(): Record<string, string> {
    if (!fs.existsSync(this.storePath)) {
      return {};
    }
    const raw = fs.readFileSync(this.storePath, "utf-8");
    return JSON.parse(raw) as Record<string, string>;
  }

  private writeAll(entries: Record<string, string>): void {
    writeFileAtomically(this.storePath, JSON.stringify(entries, null, 2));
  }

  private assertPayloadWithinLimit(value: string): void {
    if (Buffer.byteLength(value, "utf-8") > KEY_VAULT_MAX_VALUE_BYTES) {
      throw new OfflineSecurityError(
        "KEY_VAULT_PAYLOAD_TOO_LARGE",
        `KeyVaultPort only stores small key material (<= ${KEY_VAULT_MAX_VALUE_BYTES} bytes).`
      );
    }
  }

  async getItem(key: string): Promise<string | null> {
    return runSerializedForPath(this.storePath, () => {
      const entries = this.readAll();
      return entries[key] ?? null;
    });
  }

  async setItem(key: string, value: string): Promise<void> {
    this.assertPayloadWithinLimit(value);
    await runSerializedForPath(this.storePath, () => {
      const entries = this.readAll();
      entries[key] = value;
      this.writeAll(entries);
    });
  }

  async setItemIfAbsent(key: string, value: string): Promise<{ created: boolean; value: string }> {
    this.assertPayloadWithinLimit(value);
    return runSerializedForPath(this.storePath, () => {
      const entries = this.readAll();
      const existing = entries[key];
      if (existing !== undefined) {
        return { created: false, value: existing };
      }
      entries[key] = value;
      this.writeAll(entries);
      return { created: true, value };
    });
  }

  async deleteItem(key: string): Promise<void> {
    await runSerializedForPath(this.storePath, () => {
      const entries = this.readAll();
      if (Object.prototype.hasOwnProperty.call(entries, key)) {
        delete entries[key];
        this.writeAll(entries);
      }
    });
  }

  async listKeys(): Promise<string[]> {
    return runSerializedForPath(this.storePath, () => Object.keys(this.readAll()).sort());
  }
}

export type WipeScopeKind = "ACCOUNT_FULL" | "SCOPE_SELECTIVE";
export type WipeReason = "LOGOUT" | "REMOTE_SESSION_REVOKED" | "SCOPE_REVOKED";
export type WipePhase = "JOURNALED" | "KEYS_DESTROYED";

export interface PendingWipeEntry {
  readonly wipeId: string;
  readonly accountHash: string;
  readonly accountDirName: string;
  readonly kind: WipeScopeKind;
  readonly scopeHash?: string;
  readonly reason: WipeReason;
  readonly createdAtMs: number;
  phase: WipePhase;
  readonly targetKeyNames: string[];
  readonly targetBlobRelPaths: string[];
}

interface WipeJournalFile {
  readonly schemaVersion: 1;
  readonly entries: PendingWipeEntry[];
}

export interface WipeRecoveryReport {
  readonly recoveredWipeIds: string[];
  readonly keysDeleted: number;
  readonly filesRemoved: number;
  readonly remainingPendingWipes: number;
}

const DEVICE_ROOT_KEY_NAME = "tp.offsec.v1.device_root_key";
const WIPE_JOURNAL_FILENAME = "pending_wipe_journal.json";

function accountHashOf(accountId: string): string {
  return sha256Hex(`acct|${accountId}`).slice(0, 16);
}

function accountDirNameOf(accountId: string): string {
  return `acct_${accountHashOf(accountId)}`;
}

function scopeHashOf(accountId: string, scopeId: string): string {
  return sha256Hex(`scope|${accountId}|${scopeId}`);
}

function accountKekKeyName(accountHash: string): string {
  return `tp.offsec.v1.acct.${accountHash}.kek`;
}

function scopeDekPrefix(accountHash: string, scopeHash: string): string {
  return `tp.offsec.v1.acct.${accountHash}.scope.${scopeHash.slice(0, 16)}.`;
}

function scopeDekKeyName(accountHash: string, scopeHash: string, keyEpoch: number): string {
  return `${scopeDekPrefix(accountHash, scopeHash)}e${keyEpoch}.dek`;
}

function accountKeyPrefix(accountHash: string): string {
  return `tp.offsec.v1.acct.${accountHash}.`;
}

function journalPathOf(baseDir: string): string {
  return path.join(baseDir, WIPE_JOURNAL_FILENAME);
}

export function readPendingWipeJournal(baseDir: string): PendingWipeEntry[] {
  const jPath = journalPathOf(baseDir);
  if (!fs.existsSync(jPath)) {
    return [];
  }
  const parsed = JSON.parse(fs.readFileSync(jPath, "utf-8")) as WipeJournalFile;
  return parsed.entries ?? [];
}

function writePendingWipeJournal(baseDir: string, entries: PendingWipeEntry[]): void {
  const jPath = journalPathOf(baseDir);
  const payload: WipeJournalFile = { schemaVersion: 1, entries };
  writeFileAtomically(jPath, JSON.stringify(payload, null, 2));
}

function upsertPendingWipeEntry(baseDir: string, entry: PendingWipeEntry): void {
  const entries = readPendingWipeJournal(baseDir).filter((item) => item.wipeId !== entry.wipeId);
  entries.push(entry);
  writePendingWipeJournal(baseDir, entries);
}

function removePendingWipeEntry(baseDir: string, wipeId: string): void {
  const entries = readPendingWipeJournal(baseDir).filter((item) => item.wipeId !== wipeId);
  writePendingWipeJournal(baseDir, entries);
}

function hasPendingWipe(baseDir: string, accountId: string, scopeId?: string): boolean {
  const acctHash = accountHashOf(accountId);
  const expectedScopeHash = scopeId !== undefined ? scopeHashOf(accountId, scopeId) : undefined;
  for (const entry of readPendingWipeJournal(baseDir)) {
    if (entry.accountHash !== acctHash) {
      continue;
    }
    if (entry.kind === "ACCOUNT_FULL") {
      return true;
    }
    if (
      entry.kind === "SCOPE_SELECTIVE" &&
      expectedScopeHash !== undefined &&
      entry.scopeHash === expectedScopeHash
    ) {
      return true;
    }
  }
  return false;
}

/**
 * Startup sweeper that finishes any interrupted logout, remote revocation, or selective scope
 * wipe recorded in `pending_wipe_journal.json`. Safe and idempotent to call repeatedly.
 */
export async function recoverPendingWipes(
  baseDir: string,
  keyVault: KeyVaultPort
): Promise<WipeRecoveryReport> {
  const entries = readPendingWipeJournal(baseDir);
  const recoveredWipeIds: string[] = [];
  let keysDeleted = 0;
  let filesRemoved = 0;

  for (const entry of entries) {
    // 1. Ensure cryptographic erasure is complete first (keys destroyed before file removal).
    const existingKeys = await keyVault.listKeys();
    const keysToDelete = new Set<string>(entry.targetKeyNames);
    if (entry.kind === "ACCOUNT_FULL") {
      const prefix = accountKeyPrefix(entry.accountHash);
      for (const k of existingKeys) {
        if (k.startsWith(prefix)) {
          keysToDelete.add(k);
        }
      }
    } else if (entry.scopeHash) {
      const prefix = scopeDekPrefix(entry.accountHash, entry.scopeHash);
      for (const k of existingKeys) {
        if (k.startsWith(prefix)) {
          keysToDelete.add(k);
        }
      }
    }

    for (const keyName of keysToDelete) {
      if ((await keyVault.getItem(keyName)) !== null) {
        await keyVault.deleteItem(keyName);
        keysDeleted += 1;
      }
    }

    if (entry.phase !== "KEYS_DESTROYED") {
      entry.phase = "KEYS_DESTROYED";
      upsertPendingWipeEntry(baseDir, entry);
    }

    // 2. Purge residual files and SQLite rows.
    const accountRoot = path.join(baseDir, "accounts", entry.accountDirName);
    if (entry.kind === "ACCOUNT_FULL") {
      filesRemoved += removeDirRecursiveIfExists(accountRoot);
    } else {
      const dbPath = path.join(accountRoot, "vault_meta.db");
      if (fs.existsSync(dbPath) && entry.scopeHash) {
        const db = await RealSqliteBridgeAdapter.open(dbPath);
        try {
          await db.withTransactionAsync(async () => {
            await db.runAsync("DELETE FROM encrypted_records WHERE scope_hash = ?", entry.scopeHash);
            await db.runAsync(
              "DELETE FROM encrypted_cache_index WHERE scope_hash = ?",
              entry.scopeHash
            );
          });
        } finally {
          await db.closeAsync();
        }
      }

      for (const relPath of entry.targetBlobRelPaths) {
        const absPath = path.join(accountRoot, relPath);
        if (removeFileIfExists(absPath)) {
          filesRemoved += 1;
        }
      }
      filesRemoved += removeDirRecursiveIfExists(path.join(accountRoot, "tmp"));
    }

    removePendingWipeEntry(baseDir, entry.wipeId);
    recoveredWipeIds.push(entry.wipeId);
  }

  return {
    recoveredWipeIds,
    keysDeleted,
    filesRemoved,
    remainingPendingWipes: readPendingWipeJournal(baseDir).length,
  };
}

export interface CachedDocumentInput {
  readonly scopeId: string;
  readonly documentId: string;
  readonly mimeType: string;
  readonly originalFilename: string;
  readonly sensitivity: "PRIVATE" | "TRIP_SHARED";
  readonly content: Buffer;
}

export interface CachedDocumentHandle {
  readonly cacheId: string;
  readonly documentId: string;
  readonly keyEpoch: number;
  readonly sha256: string;
  readonly blobPath: string;
}

export interface DecryptedCachedDocument {
  readonly cacheId: string;
  readonly documentId: string;
  readonly scopeId: string;
  readonly keyEpoch: number;
  readonly mimeType: string;
  readonly originalFilename: string;
  readonly sensitivity: "PRIVATE" | "TRIP_SHARED";
  readonly sha256: string;
  readonly content: Buffer;
}

interface EncryptedRecordRow {
  readonly record_id: string;
  readonly scope_hash: string;
  readonly key_epoch: number;
  readonly record_type: string;
  readonly ciphertext_b64: string;
  readonly updated_at_ms: number;
}

interface EncryptedCacheRow {
  readonly cache_id: string;
  readonly document_id: string;
  readonly scope_hash: string;
  readonly key_epoch: number;
  readonly ciphertext_meta_b64: string;
  readonly blob_rel_path: string;
  readonly sha256: string;
  readonly created_at_ms: number;
}

interface EncryptedCacheMetadata {
  readonly scopeId: string;
  readonly mimeType: string;
  readonly originalFilename: string;
  readonly byteSize: number;
  readonly sha256: string;
  readonly sensitivity: "PRIVATE" | "TRIP_SHARED";
}

/**
 * Isolated host prototype of the mobile offline security & encrypted Vault cache boundary.
 *
 * Uses application-layer `AES-256-GCM` envelope encryption with three-tier keys
 * (`device_root_key -> account_kek -> scope_dek(key_epoch)`) over a real on-disk SQLite 3
 * database and opaque encrypted cache blobs. Native SQLCipher full-file encryption and Android
 * Keystore / iOS Keychain hardware storage remain physical-device checks tracked in ADR-006.
 */
export class EncryptedLocalVaultStore {
  readonly accountHash: string;
  readonly accountDirName: string;
  readonly accountRoot: string;
  readonly dbPath: string;
  readonly cacheDir: string;
  readonly tmpDir: string;

  private db: RealSqliteBridgeAdapter | null = null;
  private unlocked = false;
  private unlockInFlight: Promise<void> | null = null;
  private sessionEpoch: number;
  private deviceRootKey: Buffer | null = null;
  private accountKek: Buffer | null = null;
  private readonly scopeDekCache = new Map<string, Buffer>();
  private readonly scopeActiveEpoch = new Map<string, number>();

  constructor(
    private readonly baseDir: string,
    readonly accountId: string,
    private readonly keyVault: KeyVaultPort,
    initialSessionEpoch = 1
  ) {
    this.accountHash = accountHashOf(accountId);
    this.accountDirName = accountDirNameOf(accountId);
    this.accountRoot = path.join(baseDir, "accounts", this.accountDirName);
    this.dbPath = path.join(this.accountRoot, "vault_meta.db");
    this.cacheDir = path.join(this.accountRoot, "cache");
    this.tmpDir = path.join(this.accountRoot, "tmp");
    this.sessionEpoch = initialSessionEpoch;
  }

  get isUnlocked(): boolean {
    return this.unlocked;
  }

  get currentSessionEpoch(): number {
    return this.sessionEpoch;
  }

  async openAndUnlock(options?: { createIfMissing?: boolean }): Promise<void> {
    if (this.unlockInFlight !== null) {
      await this.unlockInFlight;
      return;
    }

    const runUnlock = async (): Promise<void> => {
      if (hasPendingWipe(this.baseDir, this.accountId)) {
        throw new OfflineSecurityError(
          "WIPE_PENDING_ACCESS_DENIED",
          "Account has an unfinished wipe journal entry; run recoverPendingWipes() before access."
        );
      }

      const createIfMissing = options?.createIfMissing ?? true;
      const rootKey = await this.loadOrCreateDeviceRootKey(createIfMissing);
      const kek = await this.loadOrCreateAccountKek(rootKey, createIfMissing);

      fs.mkdirSync(this.cacheDir, { recursive: true });
      fs.mkdirSync(this.tmpDir, { recursive: true });

      if (this.db === null) {
        this.db = await runSerializedForPath(this.dbPath, async () => {
          const opened = await RealSqliteBridgeAdapter.open(this.dbPath);
          await this.initializeSchema(opened);
          return opened;
        });
      }

      this.deviceRootKey = rootKey;
      this.accountKek = kek;
      this.unlocked = true;
    };

    const promise = runUnlock();
    this.unlockInFlight = promise;
    try {
      await promise;
    } finally {
      if (this.unlockInFlight === promise) {
        this.unlockInFlight = null;
      }
    }
  }

  lock(): void {
    this.zeroizeInMemoryKeys();
    this.unlocked = false;
  }

  async close(): Promise<void> {
    this.lock();
    if (this.db !== null) {
      await this.db.closeAsync();
      this.db = null;
    }
  }

  private zeroizeInMemoryKeys(): void {
    if (this.deviceRootKey !== null) {
      this.deviceRootKey.fill(0);
      this.deviceRootKey = null;
    }
    if (this.accountKek !== null) {
      this.accountKek.fill(0);
      this.accountKek = null;
    }
    for (const dek of this.scopeDekCache.values()) {
      dek.fill(0);
    }
    this.scopeDekCache.clear();
  }

  private async initializeSchema(db: RealSqliteBridgeAdapter): Promise<void> {
    await db.execAsync(`
      PRAGMA journal_mode = WAL;
      PRAGMA foreign_keys = ON;
      CREATE TABLE IF NOT EXISTS encrypted_records (
        record_id TEXT PRIMARY KEY,
        scope_hash TEXT NOT NULL,
        key_epoch INTEGER NOT NULL,
        record_type TEXT NOT NULL,
        ciphertext_b64 TEXT NOT NULL,
        updated_at_ms INTEGER NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_encrypted_records_scope
        ON encrypted_records (scope_hash, key_epoch);
      CREATE TABLE IF NOT EXISTS encrypted_cache_index (
        cache_id TEXT PRIMARY KEY,
        document_id TEXT NOT NULL,
        scope_hash TEXT NOT NULL,
        key_epoch INTEGER NOT NULL,
        ciphertext_meta_b64 TEXT NOT NULL,
        blob_rel_path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        created_at_ms INTEGER NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_encrypted_cache_scope
        ON encrypted_cache_index (scope_hash, key_epoch);
    `);
  }

  private assertReadable(scopeId?: string): { db: RealSqliteBridgeAdapter; kek: Buffer } {
    if (hasPendingWipe(this.baseDir, this.accountId, scopeId)) {
      throw new OfflineSecurityError(
        "WIPE_PENDING_ACCESS_DENIED",
        "Access denied because a pending wipe journal entry exists for this account or scope."
      );
    }
    if (!this.unlocked || this.accountKek === null || this.db === null) {
      throw new OfflineSecurityError(
        "VAULT_LOCKED",
        "Local encrypted vault is locked; unlock before reading or writing."
      );
    }
    return { db: this.db, kek: this.accountKek };
  }

  private async loadOrCreateDeviceRootKey(createIfMissing: boolean): Promise<Buffer> {
    const existingB64 = await this.keyVault.getItem(DEVICE_ROOT_KEY_NAME);
    if (existingB64 !== null) {
      const decoded = Buffer.from(existingB64, "base64");
      if (decoded.length !== AES_KEY_BYTES) {
        throw new OfflineSecurityError("KEY_UNAVAILABLE", "Corrupt device root key length.");
      }
      return decoded;
    }
    if (!createIfMissing) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Device root key is not provisioned.");
    }
    const provisioned = await provisionKeyOnce(this.keyVault, DEVICE_ROOT_KEY_NAME, () => {
      const freshKey = crypto.randomBytes(AES_KEY_BYTES);
      return {
        encodedValue: freshKey.toString("base64"),
        zeroizeCandidate: () => {
          freshKey.fill(0);
        },
      };
    });
    const decoded = Buffer.from(provisioned.value, "base64");
    if (decoded.length !== AES_KEY_BYTES) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Corrupt device root key length.");
    }
    return decoded;
  }

  private async loadOrCreateAccountKek(
    deviceRootKey: Buffer,
    createIfMissing: boolean
  ): Promise<Buffer> {
    const keyName = accountKekKeyName(this.accountHash);
    const aad = `wrap-kek|v1|${this.accountId}`;
    const wrappedB64 = await this.keyVault.getItem(keyName);
    if (wrappedB64 !== null) {
      return decryptAead(deviceRootKey, Buffer.from(wrappedB64, "base64"), aad);
    }
    if (!createIfMissing) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "Account KEK is unavailable (missing or destroyed)."
      );
    }
    const provisioned = await provisionKeyOnce(this.keyVault, keyName, () => {
      const freshKek = crypto.randomBytes(AES_KEY_BYTES);
      const wrapped = encryptAead(deviceRootKey, freshKek, aad);
      freshKek.fill(0);
      return {
        encodedValue: wrapped.toString("base64"),
        zeroizeCandidate: () => {
          wrapped.fill(0);
        },
      };
    });
    return decryptAead(deviceRootKey, Buffer.from(provisioned.value, "base64"), aad);
  }

  private async getOrCreateScopeDek(
    scopeId: string,
    keyEpoch: number,
    createIfMissing: boolean
  ): Promise<Buffer> {
    const { kek } = this.assertReadable(scopeId);
    const sHash = scopeHashOf(this.accountId, scopeId);
    const cacheKey = `${sHash}:${keyEpoch}`;
    const cached = this.scopeDekCache.get(cacheKey);
    if (cached !== undefined) {
      return cached;
    }

    const keyName = scopeDekKeyName(this.accountHash, sHash, keyEpoch);
    const aad = `wrap-dek|v1|${this.accountId}|${scopeId}|${keyEpoch}`;
    const wrappedB64 = await this.keyVault.getItem(keyName);
    if (wrappedB64 !== null) {
      const unwrapped = decryptAead(kek, Buffer.from(wrappedB64, "base64"), aad);
      this.assertReadable(scopeId);
      const alreadyCached = this.scopeDekCache.get(cacheKey);
      if (alreadyCached !== undefined) {
        unwrapped.fill(0);
        return alreadyCached;
      }
      this.scopeDekCache.set(cacheKey, unwrapped);
      return unwrapped;
    }
    if (!createIfMissing) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        `Scope DEK unavailable for scope epoch ${keyEpoch}.`
      );
    }

    const provisioned = await provisionKeyOnce(this.keyVault, keyName, () => {
      const freshDek = crypto.randomBytes(AES_KEY_BYTES);
      const wrapped = encryptAead(kek, freshDek, aad);
      freshDek.fill(0);
      return {
        encodedValue: wrapped.toString("base64"),
        zeroizeCandidate: () => {
          wrapped.fill(0);
        },
      };
    });

    // Re-check lock/wipe state after async key provisioning before unwrapping or caching.
    const { kek: activeKek } = this.assertReadable(scopeId);
    const winningDek = decryptAead(activeKek, Buffer.from(provisioned.value, "base64"), aad);
    const alreadyCached = this.scopeDekCache.get(cacheKey);
    if (alreadyCached !== undefined) {
      winningDek.fill(0);
      return alreadyCached;
    }
    this.scopeDekCache.set(cacheKey, winningDek);
    return winningDek;
  }

  private currentEpochForScope(scopeId: string): number {
    return this.scopeActiveEpoch.get(scopeId) ?? 1;
  }

  async putEncryptedRecord(
    scopeId: string,
    recordId: string,
    recordType: string,
    payload: Record<string, unknown>
  ): Promise<{ recordId: string; keyEpoch: number }> {
    const { db } = this.assertReadable(scopeId);
    const keyEpoch = this.currentEpochForScope(scopeId);
    const dek = await this.getOrCreateScopeDek(scopeId, keyEpoch, true);
    const sHash = scopeHashOf(this.accountId, scopeId);
    const aad = `db-row|v1|${this.accountId}|${scopeId}|${recordId}|${keyEpoch}`;
    const plaintext = Buffer.from(JSON.stringify(payload), "utf-8");
    const ciphertext = encryptAead(dek, plaintext, aad);

    await db.runAsync(
      `INSERT INTO encrypted_records (record_id, scope_hash, key_epoch, record_type, ciphertext_b64, updated_at_ms)
       VALUES (?, ?, ?, ?, ?, ?)
       ON CONFLICT(record_id) DO UPDATE SET
         scope_hash = excluded.scope_hash,
         key_epoch = excluded.key_epoch,
         record_type = excluded.record_type,
         ciphertext_b64 = excluded.ciphertext_b64,
         updated_at_ms = excluded.updated_at_ms`,
      recordId,
      sHash,
      keyEpoch,
      recordType,
      ciphertext.toString("base64"),
      Date.now()
    );
    return { recordId, keyEpoch };
  }

  async readEncryptedRecord<T extends Record<string, unknown>>(
    scopeId: string,
    recordId: string
  ): Promise<T | null> {
    const { db } = this.assertReadable(scopeId);
    const sHash = scopeHashOf(this.accountId, scopeId);
    const row = await db.getFirstAsync<EncryptedRecordRow>(
      "SELECT * FROM encrypted_records WHERE record_id = ? AND scope_hash = ?",
      recordId,
      sHash
    );
    if (row === null) {
      return null;
    }
    const dek = await this.getOrCreateScopeDek(scopeId, row.key_epoch, false);
    const aad = `db-row|v1|${this.accountId}|${scopeId}|${row.record_id}|${row.key_epoch}`;
    const plaintext = decryptAead(dek, Buffer.from(row.ciphertext_b64, "base64"), aad);
    return JSON.parse(plaintext.toString("utf-8")) as T;
  }

  async cacheEncryptedDocument(input: CachedDocumentInput): Promise<CachedDocumentHandle> {
    const { db } = this.assertReadable(input.scopeId);
    const keyEpoch = this.currentEpochForScope(input.scopeId);
    const dek = await this.getOrCreateScopeDek(input.scopeId, keyEpoch, true);
    const sHash = scopeHashOf(this.accountId, input.scopeId);
    const cacheId = crypto.randomBytes(16).toString("hex");
    const digest = sha256Hex(input.content);
    const blobRelPath = path.join("cache", `${cacheId}.enc`);
    const blobAbsPath = path.join(this.accountRoot, blobRelPath);

    const blobAad = `vault-blob|v1|${this.accountId}|${input.scopeId}|${cacheId}|${keyEpoch}|${digest}`;
    const encryptedBlob = encryptAead(dek, input.content, blobAad);

    // Stage into account tmp directory and rename atomically into encrypted cache directory.
    fs.mkdirSync(this.tmpDir, { recursive: true });
    fs.mkdirSync(this.cacheDir, { recursive: true });
    const stagePath = path.join(this.tmpDir, `${cacheId}.${crypto.randomBytes(4).toString("hex")}.part`);
    const fd = fs.openSync(stagePath, "w", 0o600);
    try {
      fs.writeSync(fd, encryptedBlob, 0, encryptedBlob.length, 0);
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    fs.renameSync(stagePath, blobAbsPath);

    const meta: EncryptedCacheMetadata = {
      scopeId: input.scopeId,
      mimeType: input.mimeType,
      originalFilename: input.originalFilename,
      byteSize: input.content.length,
      sha256: digest,
      sensitivity: input.sensitivity,
    };
    const metaAad = `cache-meta|v1|${this.accountId}|${input.scopeId}|${cacheId}|${keyEpoch}`;
    const encryptedMeta = encryptAead(dek, Buffer.from(JSON.stringify(meta), "utf-8"), metaAad);

    await db.runAsync(
      `INSERT INTO encrypted_cache_index
        (cache_id, document_id, scope_hash, key_epoch, ciphertext_meta_b64, blob_rel_path, sha256, created_at_ms)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      cacheId,
      input.documentId,
      sHash,
      keyEpoch,
      encryptedMeta.toString("base64"),
      blobRelPath,
      digest,
      Date.now()
    );

    return {
      cacheId,
      documentId: input.documentId,
      keyEpoch,
      sha256: digest,
      blobPath: blobAbsPath,
    };
  }

  async readCachedDocument(scopeId: string, cacheId: string): Promise<DecryptedCachedDocument> {
    const { db } = this.assertReadable(scopeId);
    const sHash = scopeHashOf(this.accountId, scopeId);
    const row = await db.getFirstAsync<EncryptedCacheRow>(
      "SELECT * FROM encrypted_cache_index WHERE cache_id = ? AND scope_hash = ?",
      cacheId,
      sHash
    );
    if (row === null) {
      throw new OfflineSecurityError(
        "CACHE_ENTRY_NOT_FOUND",
        "Requested encrypted cache entry does not exist for this account and scope."
      );
    }

    const dek = await this.getOrCreateScopeDek(scopeId, row.key_epoch, false);
    const metaAad = `cache-meta|v1|${this.accountId}|${scopeId}|${row.cache_id}|${row.key_epoch}`;
    const metaPlain = decryptAead(dek, Buffer.from(row.ciphertext_meta_b64, "base64"), metaAad);
    const meta = JSON.parse(metaPlain.toString("utf-8")) as EncryptedCacheMetadata;
    if (meta.scopeId !== scopeId) {
      throw new OfflineSecurityError(
        "ACCOUNT_ISOLATION_VIOLATION",
        "Decrypted cache metadata scope does not match requested scope."
      );
    }

    const blobAbsPath = path.join(this.accountRoot, row.blob_rel_path);
    if (!fs.existsSync(blobAbsPath)) {
      throw new OfflineSecurityError("CACHE_ENTRY_NOT_FOUND", "Encrypted cache blob is missing.");
    }
    const encryptedBlob = fs.readFileSync(blobAbsPath);
    const blobAad = `vault-blob|v1|${this.accountId}|${scopeId}|${row.cache_id}|${row.key_epoch}|${row.sha256}`;
    const plaintext = decryptAead(dek, encryptedBlob, blobAad);
    const actualSha256 = sha256Hex(plaintext);
    if (actualSha256 !== row.sha256 || actualSha256 !== meta.sha256) {
      throw new OfflineSecurityError(
        "DECRYPTION_OR_INTEGRITY_FAILED",
        "Decrypted document checksum failed SHA-256 verification."
      );
    }

    return {
      cacheId: row.cache_id,
      documentId: row.document_id,
      scopeId,
      keyEpoch: row.key_epoch,
      mimeType: meta.mimeType,
      originalFilename: meta.originalFilename,
      sensitivity: meta.sensitivity,
      sha256: actualSha256,
      content: plaintext,
    };
  }

  /**
   * Selectively revokes a single scope (e.g., removed from trip / rotated scope key epoch):
   * writes atomic wipe journal -> destroys scope DEKs FIRST -> deletes rows & blobs -> clears journal.
   */
  async revokeScope(
    scopeId: string,
    options?: { crashAt?: CrashPoint; nextKeyEpoch?: number }
  ): Promise<{ wipeId: string; keysDestroyed: number; blobsRemoved: number }> {
    const { db } = this.assertReadable();
    const sHash = scopeHashOf(this.accountId, scopeId);
    const rows = await db.getAllAsync<{ blob_rel_path: string }>(
      "SELECT blob_rel_path FROM encrypted_cache_index WHERE scope_hash = ?",
      sHash
    );
    const targetBlobRelPaths = rows.map((r) => r.blob_rel_path);
    const allKeys = await this.keyVault.listKeys();
    const prefix = scopeDekPrefix(this.accountHash, sHash);
    const targetKeyNames = allKeys.filter((k) => k.startsWith(prefix));
    const wipeId = `wipe-scope-${crypto.randomBytes(8).toString("hex")}`;

    const entry: PendingWipeEntry = {
      wipeId,
      accountHash: this.accountHash,
      accountDirName: this.accountDirName,
      kind: "SCOPE_SELECTIVE",
      scopeHash: sHash,
      reason: "SCOPE_REVOKED",
      createdAtMs: Date.now(),
      phase: "JOURNALED",
      targetKeyNames,
      targetBlobRelPaths,
    };
    upsertPendingWipeEntry(this.baseDir, entry);

    if (options?.crashAt === "AFTER_JOURNAL") {
      await this.close();
      throw new SimulatedCrashError("AFTER_JOURNAL", wipeId);
    }

    // Cryptographic erasure FIRST.
    let keysDestroyed = 0;
    for (const keyName of targetKeyNames) {
      await this.keyVault.deleteItem(keyName);
      keysDestroyed += 1;
    }
    for (const [cacheKey, dek] of [...this.scopeDekCache.entries()]) {
      if (cacheKey.startsWith(`${sHash}:`)) {
        dek.fill(0);
        this.scopeDekCache.delete(cacheKey);
      }
    }

    entry.phase = "KEYS_DESTROYED";
    upsertPendingWipeEntry(this.baseDir, entry);

    if (options?.crashAt === "AFTER_KEY_DESTROY") {
      await this.close();
      throw new SimulatedCrashError("AFTER_KEY_DESTROY", wipeId);
    }

    // Purge SQLite rows and encrypted blobs.
    let blobsRemoved = 0;
    if (options?.crashAt === "MID_FILE_PURGE") {
      const firstBlob = targetBlobRelPaths[0];
      if (firstBlob !== undefined) {
        removeFileIfExists(path.join(this.accountRoot, firstBlob));
      }
      await this.close();
      throw new SimulatedCrashError("MID_FILE_PURGE", wipeId);
    }

    await db.withTransactionAsync(async () => {
      await db.runAsync("DELETE FROM encrypted_records WHERE scope_hash = ?", sHash);
      await db.runAsync("DELETE FROM encrypted_cache_index WHERE scope_hash = ?", sHash);
    });

    for (const relPath of targetBlobRelPaths) {
      if (removeFileIfExists(path.join(this.accountRoot, relPath))) {
        blobsRemoved += 1;
      }
    }
    removeDirRecursiveIfExists(this.tmpDir);

    const nextEpoch = options?.nextKeyEpoch ?? this.currentEpochForScope(scopeId) + 1;
    this.scopeActiveEpoch.set(scopeId, nextEpoch);
    removePendingWipeEntry(this.baseDir, wipeId);

    return { wipeId, keysDestroyed, blobsRemoved };
  }

  /**
   * Full account wipe triggered by explicit logout or remote session revocation (`AC-NFR-10`).
   * Writes atomic pending-wipe journal -> destroys account KEK + all scope DEKs FIRST -> closes
   * SQLite and purges DB/WAL/SHM/cache/temp directory -> removes journal entry.
   */
  async wipeAccount(
    reason: "LOGOUT" | "REMOTE_SESSION_REVOKED",
    options?: { crashAt?: CrashPoint }
  ): Promise<{ wipeId: string; keysDestroyed: number; filesRemoved: number }> {
    const allKeys = await this.keyVault.listKeys();
    const prefix = accountKeyPrefix(this.accountHash);
    const targetKeyNames = allKeys.filter((k) => k.startsWith(prefix));
    const targetBlobRelPaths = fs.existsSync(this.cacheDir)
      ? fs
          .readdirSync(this.cacheDir)
          .sort()
          .map((name) => path.join("cache", name))
      : [];

    const wipeId = `wipe-acct-${crypto.randomBytes(8).toString("hex")}`;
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
    upsertPendingWipeEntry(this.baseDir, entry);

    if (options?.crashAt === "AFTER_JOURNAL") {
      await this.close();
      throw new SimulatedCrashError("AFTER_JOURNAL", wipeId);
    }

    // Cryptographic erasure FIRST: destroy KEK + all scope DEKs before touching filesystem files.
    let keysDestroyed = 0;
    for (const keyName of targetKeyNames) {
      await this.keyVault.deleteItem(keyName);
      keysDestroyed += 1;
    }
    this.zeroizeInMemoryKeys();
    this.unlocked = false;

    entry.phase = "KEYS_DESTROYED";
    upsertPendingWipeEntry(this.baseDir, entry);

    if (options?.crashAt === "AFTER_KEY_DESTROY") {
      await this.close();
      throw new SimulatedCrashError("AFTER_KEY_DESTROY", wipeId);
    }

    // Release SQLite file handles before unlinking DB/WAL/SHM/cache blobs.
    await this.close();

    if (options?.crashAt === "MID_FILE_PURGE") {
      const firstBlob = targetBlobRelPaths[0];
      if (firstBlob !== undefined) {
        removeFileIfExists(path.join(this.accountRoot, firstBlob));
      }
      throw new SimulatedCrashError("MID_FILE_PURGE", wipeId);
    }

    const filesRemoved = removeDirRecursiveIfExists(this.accountRoot);
    removePendingWipeEntry(this.baseDir, wipeId);

    return { wipeId, keysDestroyed, filesRemoved };
  }

  /**
   * Synchronizes observed server session epoch; if the server revoked the session (epoch moved
   * ahead or explicit `revoked: true`), triggers immediate fail-closed full account wipe.
   */
  async enforceServerSessionState(serverState: {
    sessionEpoch: number;
    revoked: boolean;
  }): Promise<"ACTIVE" | "WIPED_ON_REVOCATION"> {
    if (serverState.revoked || serverState.sessionEpoch > this.sessionEpoch) {
      await this.wipeAccount("REMOTE_SESSION_REVOKED");
      this.sessionEpoch = Math.max(this.sessionEpoch + 1, serverState.sessionEpoch);
      return "WIPED_ON_REVOCATION";
    }
    return "ACTIVE";
  }
}

/**
 * Recursively walks every file under `rootDir` and returns any file paths whose raw byte contents
 * contain any of the forbidden plaintext strings (case-sensitive UTF-8 or UTF-16LE).
 */
export function scanDirectoryForPlaintextLeaks(
  rootDir: string,
  forbiddenPlaintexts: readonly string[]
): Array<{ filePath: string; matchedSecret: string }> {
  const findings: Array<{ filePath: string; matchedSecret: string }> = [];
  if (!fs.existsSync(rootDir)) {
    return findings;
  }

  const walk = (dir: string): void => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const fullPath = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(fullPath);
      } else {
        const raw = fs.readFileSync(fullPath);
        for (const secret of forbiddenPlaintexts) {
          if (
            raw.includes(Buffer.from(secret, "utf-8")) ||
            raw.includes(Buffer.from(secret, "utf16le"))
          ) {
            findings.push({ filePath: fullPath, matchedSecret: secret });
          }
        }
      }
    }
  };

  walk(rootDir);
  return findings;
}

const MOBILE_SENSITIVE_VALUE_PATTERNS: readonly RegExp[] = [
  /Bearer\s+[A-Za-z0-9\-._~+/]+=*/gi,
  /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g,
  /https?:\/\/[^\s?]+\?[^\s]*(?:token|sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token|apikey|api_key|secret)=[^\s]*/gi,
  /((?:token|sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token|apikey|api_key|secret|password|grant|auth)=)[^&\s]+/gi,
  /\bSYNTH-(?:PASSPORT|PNR|QR|DOC)-[A-Za-z0-9-]+\b/gi,
  // Realistic travel document IDs (passport, visa, national ID, insurance policy numbers).
  /\b((?:passport|visa|id[\s_-]?card|national[\s_-]?id|policy)(?:[\s_-]*(?:no\.?|num(?:ber)?))?(?:\s*[:=#]\s*|\s+))[A-Z0-9][A-Z0-9-]{4,19}\b/gi,
  // Realistic booking / PNR / record locator / confirmation codes.
  /\b((?:pnr(?:[\s_-]*(?:code|num(?:ber)?))?|booking(?:[\s_-]*(?:code|ref(?:erence)?))?|confirmation(?:[\s_-]*(?:code|num(?:ber)?))?|record[\s_-]+locator)(?:\s*[:=#]\s*|\s+))[A-Z0-9]{5,10}\b/gi,
  // QR / barcode / ICAO MRZ payloads.
  /\b((?:qr(?:[\s_-]*(?:payload|code|data))?|barcode|mrz)\s*[:=#]\s*)[^\s,;]+/gi,
  /\bP<[A-Z]{3}[A-Z<]{6,}\b/g,
  // Document, image, encrypted blob, and local database filenames or filesystem paths.
  /(?:[A-Za-z]:\\|\/(?:Users|home|var|data|storage|tmp)\/)[^\s,;]+/g,
  /\b(file(?:name)?(?:\s*[:=#]\s*|\s+))[^,;\n]{1,120}\.(?:pdf|png|jpe?g|webp|heic|enc|db(?:-wal|-shm)?)\b/gi,
  /\b[A-Za-z0-9._-]{1,120}\.(?:pdf|png|jpe?g|webp|heic|enc|db(?:-wal|-shm)?)\b/gi,
];

/**
 * Strict allowlist of safe structured mobile telemetry fields (mirrors backend JsonLogFormatter
 * `ALLOWED_LOG_FIELDS`). Arbitrary free-text fields (`detail`, `message`, `error`, `body`,
 * `originalFilename`, `passportNumber`, `pnr`, `signedUrl`, etc.) are dropped by default, and
 * every allowlisted string field is restricted to a closed enum or strict identifier grammar.
 */
export const ALLOWED_MOBILE_LOG_FIELDS: ReadonlySet<string> = new Set([
  "event",
  "route",
  "method",
  "statusCode",
  "status_code",
  "errorCode",
  "error_code",
  "requestId",
  "request_id",
  "correlationId",
  "correlation_id",
  "durationMs",
  "duration_ms",
  "retryCount",
  "retry_count",
  "count",
  "platform",
  "appVersion",
  "app_version",
  "environment",
  "wipePhase",
  "wipe_phase",
  "reason",
  "documentCategory",
  "document_category",
  "storageProvider",
  "storage_provider",
]);

export const ALLOWED_MOBILE_DIAGNOSTIC_REASONS: ReadonlySet<string> = new Set([
  "LOGOUT",
  "REMOTE_SESSION_REVOKED",
  "SCOPE_REVOKED",
  "VAULT_LOCKED",
  "KEY_UNAVAILABLE",
  "WIPE_PENDING",
  "OFFLINE_CACHE_MISS",
  "AUTH_EXPIRED",
  "NETWORK_UNAVAILABLE",
  "INTEGRITY_FAILED",
  "PERMISSION_DENIED",
]);

const ALLOWED_HTTP_METHODS: ReadonlySet<string> = new Set([
  "GET",
  "POST",
  "PUT",
  "PATCH",
  "DELETE",
  "HEAD",
  "OPTIONS",
]);

const ALLOWED_PLATFORMS: ReadonlySet<string> = new Set(["android", "ios", "host", "web"]);
const ALLOWED_ENVIRONMENTS: ReadonlySet<string> = new Set([
  "local",
  "development",
  "staging",
  "production",
]);
const ALLOWED_WIPE_PHASES: ReadonlySet<string> = new Set([
  "JOURNALED",
  "KEYS_DESTROYED",
  "FILES_PURGED",
  "RECOVERED",
]);
const ALLOWED_DOCUMENT_CATEGORIES: ReadonlySet<string> = new Set([
  "PASSPORT",
  "VISA",
  "ID_CARD",
  "INSURANCE",
  "BOARDING_PASS",
  "HOTEL_VOUCHER",
  "TICKET",
  "OTHER",
]);
const ALLOWED_STORAGE_PROVIDERS: ReadonlySet<string> = new Set(["local", "supabase", "s3"]);
const NUMERIC_MOBILE_LOG_FIELDS: ReadonlySet<string> = new Set([
  "statusCode",
  "status_code",
  "durationMs",
  "duration_ms",
  "retryCount",
  "retry_count",
  "count",
]);

const SAFE_EVENT_NAME_RE = /^[a-z][a-z0-9._-]{1,79}$/;
const SAFE_ERROR_CODE_RE = /^[A-Z][A-Z0-9_]{1,63}$/;
const SAFE_OPAQUE_ID_RE = /^[A-Za-z0-9_-]{4,64}$/;
const SAFE_APP_VERSION_RE = /^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,24})?$/;
const SAFE_ROUTE_TEMPLATE_RE = /^\/[A-Za-z0-9_./{}-]{0,160}$/;

export function sanitizeMobileLogString(value: string): string {
  let sanitized = value;
  for (const pattern of MOBILE_SENSITIVE_VALUE_PATTERNS) {
    sanitized = sanitized.replace(pattern, (...args: unknown[]) => {
      const capturedPrefix = typeof args[1] === "string" ? args[1] : undefined;
      return capturedPrefix !== undefined ? `${capturedPrefix}[REDACTED]` : "[REDACTED]";
    });
  }
  return sanitized;
}

function sanitizeRouteTemplate(route: string): string {
  const withoutQuery = route.split("?")[0]?.split("#")[0] ?? "";
  const scrubbed = sanitizeMobileLogString(withoutQuery);
  if (!SAFE_ROUTE_TEMPLATE_RE.test(scrubbed) || scrubbed.includes("[REDACTED]")) {
    return "/[REDACTED]";
  }
  return scrubbed;
}

function validateAllowlistedStringField(key: string, value: string): string | null {
  switch (key) {
    case "event":
      return SAFE_EVENT_NAME_RE.test(value) && sanitizeMobileLogString(value) === value
        ? value
        : null;
    case "route":
      return sanitizeRouteTemplate(value);
    case "method":
      return ALLOWED_HTTP_METHODS.has(value) ? value : null;
    case "errorCode":
    case "error_code":
      return SAFE_ERROR_CODE_RE.test(value) ? value : null;
    case "requestId":
    case "request_id":
    case "correlationId":
    case "correlation_id":
      return SAFE_OPAQUE_ID_RE.test(value) &&
        !value.startsWith("eyJ") &&
        sanitizeMobileLogString(value) === value
        ? value
        : null;
    case "platform":
      return ALLOWED_PLATFORMS.has(value) ? value : null;
    case "appVersion":
    case "app_version":
      return SAFE_APP_VERSION_RE.test(value) ? value : null;
    case "environment":
      return ALLOWED_ENVIRONMENTS.has(value) ? value : null;
    case "wipePhase":
    case "wipe_phase":
      return ALLOWED_WIPE_PHASES.has(value) ? value : null;
    case "reason":
      return ALLOWED_MOBILE_DIAGNOSTIC_REASONS.has(value) ? value : null;
    case "documentCategory":
    case "document_category":
      return ALLOWED_DOCUMENT_CATEGORIES.has(value) ? value : null;
    case "storageProvider":
    case "storage_provider":
      return ALLOWED_STORAGE_PROVIDERS.has(value) ? value : null;
    default:
      return null;
  }
}

/**
 * Emits a strict allowlisted mobile diagnostic payload safe for logging and crash telemetry.
 * Non-allowlisted keys and arbitrary free-text values (including non-enum `reason` strings) are
 * dropped completely so realistic document secrets cannot leak through unstructured text.
 */
export function redactMobileLogPayload(payload: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(payload)) {
    if (!ALLOWED_MOBILE_LOG_FIELDS.has(key) || value === null || value === undefined) {
      continue;
    }
    if (NUMERIC_MOBILE_LOG_FIELDS.has(key)) {
      if (typeof value === "number" && Number.isFinite(value)) {
        out[key] = value;
      }
      continue;
    }
    if (typeof value === "string") {
      const validated = validateAllowlistedStringField(key, value);
      if (validated !== null) {
        out[key] = validated;
      }
    }
  }
  return out;
}
