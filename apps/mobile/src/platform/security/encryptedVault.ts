/**
 * Production per-account encrypted storage vault & cryptographic-erasure wipe journal
 * (promoted from ADR-006 / OFFSEC-01).
 *
 * Enforces:
 * - Three-tier key hierarchy (`device_root_key -> account_kek -> sqlcipher_db_key & scope_dek(epoch)`)
 * - Per-account isolated directories (`tp_vault/accounts/acct_<hash>/`) & DB filename (`tp_acct_<hash>.db`)
 * - Atomic encrypted blob staging (`tmp/<id>.part` -> `moveAsync` -> `cache/<id>.enc`)
 * - Cryptographic-erasure-first `wipeAccount()` (`LOGOUT`, `REMOTE_SESSION_REVOKED`, `ACCOUNT_SWITCH`)
 *   and selective `wipeScope()` (`SCOPE_REVOKED`)
 * - Fail-closed `recoverPendingWipes()` (refusing to unlock when wipe journal is corrupt)
 */

import {
  type AeadCipherPort,
  type ExpoFileSystemPort,
  type KeyVaultPort,
  OfflineSecurityError,
  type PendingWipeEntry,
  type WipeRecoveryReport,
} from "./contracts";
import { base64ToBytes, bytesToBase64, bytesToHex, sha256HexPure } from "./primitives";

export const DEVICE_ROOT_KEY_NAME = "tp.offsec.v1.device_root_key";
export const WIPE_JOURNAL_FILENAME = "pending_wipe_journal.json";

export function joinUri(baseUri: string, ...segments: string[]): string {
  const cleanBase = baseUri.replace(/\/+$/, "");
  const cleanSegs = segments.map((s) => s.replace(/^\/+|\/+$/g, "")).filter(Boolean);
  return [cleanBase, ...cleanSegs].join("/");
}

function isPendingWipeEntry(value: unknown): value is PendingWipeEntry {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const c = value as Record<string, unknown>;
  return (
    typeof c.wipeId === "string" &&
    c.wipeId.length > 0 &&
    typeof c.accountHash === "string" &&
    /^[0-9a-f]{16}$/i.test(c.accountHash) &&
    typeof c.accountDirName === "string" &&
    c.accountDirName === `acct_${c.accountHash}` &&
    (c.kind === "ACCOUNT_FULL" || c.kind === "SCOPE_SELECTIVE") &&
    (c.phase === "JOURNALED" || c.phase === "KEYS_DESTROYED") &&
    Array.isArray(c.targetKeyNames) &&
    c.targetKeyNames.every((k) => typeof k === "string") &&
    Array.isArray(c.targetBlobRelPaths) &&
    c.targetBlobRelPaths.every((p) => typeof p === "string")
  );
}

async function readWipeJournalFailClosed(
  fileSystem: ExpoFileSystemPort,
  journalUri: string
): Promise<PendingWipeEntry[]> {
  const info = await fileSystem.getInfoAsync(journalUri);
  if (!info.exists) {
    return [];
  }
  if (info.isDirectory) {
    throw new OfflineSecurityError(
      "WIPE_PENDING_ACCESS_DENIED",
      "Pending wipe journal path is corrupt (expected file, found directory)."
    );
  }
  try {
    const raw = await fileSystem.readAsStringAsync(journalUri, { encoding: "utf8" });
    const parsed: unknown = JSON.parse(raw);
    if (
      typeof parsed !== "object" ||
      parsed === null ||
      Array.isArray(parsed) ||
      !Array.isArray((parsed as { entries?: unknown }).entries)
    ) {
      throw new Error("Invalid wipe journal root.");
    }
    const entries = (parsed as { entries: unknown[] }).entries;
    if (!entries.every(isPendingWipeEntry)) {
      throw new Error("Invalid wipe journal entry.");
    }
    return entries.map((entry) => ({
      ...entry,
      targetKeyNames: [...entry.targetKeyNames],
      targetBlobRelPaths: [...entry.targetBlobRelPaths],
    }));
  } catch (error) {
    if (error instanceof OfflineSecurityError) {
      throw error;
    }
    throw new OfflineSecurityError(
      "WIPE_PENDING_ACCESS_DENIED",
      "Pending wipe journal is corrupt; refusing to unlock protected storage."
    );
  }
}

export class EncryptedAccountVault {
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
    if (!accountId.trim()) {
      throw new OfflineSecurityError(
        "ACCOUNT_ISOLATION_VIOLATION",
        "Account identifier must not be empty."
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

  isUnlocked(): boolean {
    return this.unlocked;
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

  private scopeKeyPrefix(scopeHash: string): string {
    return `tp.offsec.v1.acct.${this.accountHash}.scope.${scopeHash.slice(0, 16)}.`;
  }

  private async readJournal(): Promise<PendingWipeEntry[]> {
    return readWipeJournalFailClosed(this.fileSystem, this.journalUri);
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

  async unlock(options?: { readonly createIfMissing?: boolean }): Promise<void> {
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

  /**
   * Selective single-scope cryptographic erasure (R2-ready seam per plan v1.5 §5.4).
   * Destroys only the revoked scope's DEK keys and targeted encrypted cache blobs without
   * affecting other scopes owned by this account.
   */
  async wipeScope(
    scopeId: string,
    options?: {
      readonly targetCacheIds?: readonly string[];
      readonly onAfterKeysDestroyed?: () => Promise<void>;
    }
  ): Promise<{ readonly wipeId: string; readonly keysDestroyed: number }> {
    const sHash = this.scopeHashOf(scopeId);
    const scopePrefix = this.scopeKeyPrefix(sHash);
    const targetKeyNames = (await this.keyVault.listKeys()).filter((k) =>
      k.startsWith(scopePrefix)
    );
    const targetBlobRelPaths = (options?.targetCacheIds ?? []).map((id) => `cache/${id}.enc`);
    const wipeId = `wipe-scope-${bytesToHex(await this.cipher.randomBytes(6))}`;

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

    const entries = (await this.readJournal()).filter((e) => e.wipeId !== wipeId);
    entries.push(entry);
    await this.writeJournal(entries);

    // Cryptographic erasure FIRST: destroy scope DEKs & zeroize RAM copies.
    let keysDestroyed = 0;
    for (const keyName of targetKeyNames) {
      await this.keyVault.deleteItem(keyName);
      keysDestroyed += 1;
    }
    for (const [cacheKey, dek] of [...this.scopeDeks.entries()]) {
      if (cacheKey.startsWith(`${sHash}:`)) {
        dek.fill(0);
        this.scopeDeks.delete(cacheKey);
      }
    }

    entry.phase = "KEYS_DESTROYED";
    await this.writeJournal(entries);

    await options?.onAfterKeysDestroyed?.();

    for (const relPath of targetBlobRelPaths) {
      await this.fileSystem.deleteAsync(joinUri(this.accountRootUri, relPath), {
        idempotent: true,
      });
    }

    await this.writeJournal(entries.filter((e) => e.wipeId !== wipeId));
    return { wipeId, keysDestroyed };
  }

  /**
   * Full cryptographic-erasure-first account wipe (`LOGOUT`, `REMOTE_SESSION_REVOKED`,
   * `ACCOUNT_SWITCH`). Journals intent -> destroys all account Keystore keys & zeroizes RAM ->
   * marks `KEYS_DESTROYED` -> closes SQLCipher -> deletes account dir & SQLite DB/WAL/SHM ->
   * clears journal entry.
   */
  async wipeAccount(
    reason: "LOGOUT" | "REMOTE_SESSION_REVOKED" | "ACCOUNT_SWITCH",
    options?: {
      readonly onCloseDb?: () => Promise<void>;
    }
  ): Promise<{ readonly wipeId: string; readonly keysDestroyed: number }> {
    const prefix = `tp.offsec.v1.acct.${this.accountHash}.`;
    const targetKeyNames = [
      ...new Set([
        this.accountKekKeyName(),
        this.sqlCipherDbKeyName(),
        ...(await this.keyVault.listKeys()).filter((k) => k.startsWith(prefix)),
      ]),
    ].sort();
    const cacheInfo = await this.fileSystem.getInfoAsync(this.cacheDirUri);
    const cacheFiles = cacheInfo.exists
      ? await this.fileSystem.readDirectoryAsync(this.cacheDirUri)
      : [];
    const targetBlobRelPaths = cacheFiles.sort().map((name) => `cache/${name}`);
    const wipeId = `wipe-acct-${bytesToHex(await this.cipher.randomBytes(6))}`;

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

    // Cryptographic erasure FIRST.
    let keysDestroyed = 0;
    for (const keyName of targetKeyNames) {
      await this.keyVault.deleteItem(keyName);
      keysDestroyed += 1;
    }
    this.lock();

    entry.phase = "KEYS_DESTROYED";
    await this.writeJournal(entries);

    await options?.onCloseDb?.();

    await this.fileSystem.deleteAsync(this.accountRootUri, { idempotent: true });
    if (this.fileSystem.documentDirectory) {
      const sqliteBase = joinUri(this.fileSystem.documentDirectory, "SQLite", this.dbFilename);
      for (const suffix of ["", "-wal", "-shm"]) {
        await this.fileSystem.deleteAsync(`${sqliteBase}${suffix}`, { idempotent: true });
      }
    }
    await this.writeJournal(entries.filter((e) => e.wipeId !== wipeId));
    return { wipeId, keysDestroyed };
  }

  /**
   * Cold-start offline cryptographic-erasure-first wipe for a known `accountId` (used by
   * `runFailClosedBootstrap()` when recovering an interrupted logout/revocation whose
   * `pending_credential_cleanup.json` was persisted before account wiping finished).
   */
  static async wipeAccountOffline(
    fileSystem: ExpoFileSystemPort,
    keyVault: KeyVaultPort,
    accountId: string
  ): Promise<{ readonly keysDeleted: number; readonly filesRemoved: number }> {
    if (!fileSystem.documentDirectory) {
      throw new OfflineSecurityError(
        "KEY_UNAVAILABLE",
        "Expo FileSystem documentDirectory is unavailable."
      );
    }
    const accountHash = sha256HexPure(`acct|${accountId}`).slice(0, 16);
    const prefix = `tp.offsec.v1.acct.${accountHash}.`;
    const targetKeyNames = [
      ...new Set([
        `tp.offsec.v1.acct.${accountHash}.kek`,
        `tp.offsec.v1.acct.${accountHash}.dbkey`,
        ...(await keyVault.listKeys()).filter((k) => k.startsWith(prefix)),
      ]),
    ].sort();

    let keysDeleted = 0;
    for (const keyName of targetKeyNames) {
      await keyVault.deleteItem(keyName);
      keysDeleted += 1;
    }

    let filesRemoved = 0;
    const accountRootUri = joinUri(
      fileSystem.documentDirectory,
      "tp_vault",
      "accounts",
      `acct_${accountHash}`
    );
    const rootInfo = await fileSystem.getInfoAsync(accountRootUri);
    await fileSystem.deleteAsync(accountRootUri, { idempotent: true });
    if (rootInfo.exists) {
      filesRemoved += 1;
    }
    const sqliteBase = joinUri(
      fileSystem.documentDirectory,
      "SQLite",
      `tp_acct_${accountHash}.db`
    );
    for (const suffix of ["", "-wal", "-shm"]) {
      const target = `${sqliteBase}${suffix}`;
      const info = await fileSystem.getInfoAsync(target);
      await fileSystem.deleteAsync(target, { idempotent: true });
      if (info.exists) {
        filesRemoved += 1;
      }
    }
    return { keysDeleted, filesRemoved };
  }

  /**
   * Unconditionally completes any unfinished wipe entries from a prior crashed/force-stopped
   * process. Fails closed if `pending_wipe_journal.json` is corrupt.
   */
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
    const entries = await readWipeJournalFailClosed(fileSystem, journalUri);
    if (entries.length === 0) {
      return { recoveredWipeIds: [], keysDeleted: 0, filesRemoved: 0, remainingPendingWipes: 0 };
    }

    const remaining: PendingWipeEntry[] = [...entries];
    const recoveredWipeIds: string[] = [];
    let keysDeleted = 0;
    let filesRemoved = 0;

    let recoveryStep = 0;
    const persistRemainingAtomically = async (): Promise<void> => {
      recoveryStep += 1;
      const tmpUri = joinUri(
        vaultRootUri,
        `.${WIPE_JOURNAL_FILENAME}.recover.${Date.now()}.${recoveryStep}.tmp`
      );
      await fileSystem.writeAsStringAsync(
        tmpUri,
        JSON.stringify({ schemaVersion: 1, entries: remaining }, null, 2),
        { encoding: "utf8" }
      );
      await fileSystem.moveAsync({ from: tmpUri, to: journalUri });
    };

    for (const entry of entries) {
      const allKeys = await keyVault.listKeys();
      const targetKeys = new Set<string>(entry.targetKeyNames);
      if (entry.kind === "ACCOUNT_FULL") {
        const acctPrefix = `tp.offsec.v1.acct.${entry.accountHash}.`;
        targetKeys.add(`${acctPrefix}kek`);
        targetKeys.add(`${acctPrefix}dbkey`);
        for (const key of allKeys) {
          if (key.startsWith(acctPrefix)) {
            targetKeys.add(key);
          }
        }
      } else if (entry.kind === "SCOPE_SELECTIVE" && entry.scopeHash) {
        const scopePrefix = `tp.offsec.v1.acct.${entry.accountHash}.scope.${entry.scopeHash.slice(0, 16)}.`;
        for (const key of allKeys) {
          if (key.startsWith(scopePrefix)) {
            targetKeys.add(key);
          }
        }
      }

      for (const key of targetKeys) {
        if ((await keyVault.getItem(key)) !== null) {
          await keyVault.deleteItem(key);
          keysDeleted += 1;
        }
      }

      const accountRootUri = joinUri(vaultRootUri, "accounts", entry.accountDirName);
      if (entry.kind === "ACCOUNT_FULL") {
        const acctInfo = await fileSystem.getInfoAsync(accountRootUri);
        if (acctInfo.exists) {
          await fileSystem.deleteAsync(accountRootUri, { idempotent: true });
          filesRemoved += Math.max(1, entry.targetBlobRelPaths.length);
        }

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
      } else {
        for (const relPath of entry.targetBlobRelPaths) {
          const blobUri = joinUri(accountRootUri, relPath);
          const blobInfo = await fileSystem.getInfoAsync(blobUri);
          if (blobInfo.exists) {
            await fileSystem.deleteAsync(blobUri, { idempotent: true });
            filesRemoved += 1;
          }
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
