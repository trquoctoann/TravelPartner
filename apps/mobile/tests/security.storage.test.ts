import crypto from "node:crypto";
import nodeFs from "node:fs";
import path from "node:path";
import React from "react";
import { render, waitFor } from "@testing-library/react-native";
import type { SQLiteRunResult } from "expo-sqlite";
import { Text } from "react-native";

import { AppProviders, useAppRuntime } from "@/bootstrap/providers";
import type { TravelPartnerApiClient } from "@/platform/api/client";
import { LocalShellDatabase, type SqliteAdapter } from "@/platform/database/sqlite";
import {
  ExpoSqlCipherAdapter,
  type ExpoSqliteDatabasePort,
} from "@/platform/database/sqlcipherAdapter";
import { ControllableConnectivityMonitor } from "@/platform/network/connectivity";
import {
  type AeadCipherPort,
  type ExpoFileInfo,
  type ExpoFileSystemPort,
  OfflineSecurityError,
  redactMobileLogPayload,
  type SecureStoreModulePort,
} from "@/platform/security/contracts";
import {
  EncryptedAccountVault,
  joinUri,
  WIPE_JOURNAL_FILENAME,
} from "@/platform/security/encryptedVault";
import { ExpoSecureStoreKeyVault, KEY_VAULT_MAX_VALUE_BYTES } from "@/platform/security/keyVault";
import {
  AndroidNativeAeadCipher,
  inspectAndroidHardwareKeystore,
  type NativeTravelPartnerCryptoBridge,
} from "@/platform/security/nativeCrypto";
import {
  base64ToBytes,
  bytesToBase64,
  bytesToHex,
  formatUuidV4,
  sha256HexPure,
  utf8Decode,
  utf8Encode,
} from "@/platform/security/primitives";
import {
  AUTH_LOCK_MARKER_FILENAME,
  clearAuthLockMarker,
  engageProtectedDataLock,
  getAuthLockMarkerUri,
  persistAuthLockMarkerAtomically,
  readAuthLockMarkerFailClosed,
  runFailClosedBootstrap,
} from "@/platform/security/startupBootstrap";
import { InMemoryTokenStore, SecureTokenStore } from "@/platform/security/tokenStore";

class FakeSecureStoreModule implements SecureStoreModulePort {
  readonly WHEN_UNLOCKED_THIS_DEVICE_ONLY = 6;
  available = true;
  readonly entries = new Map<string, string>();
  readonly seenOptions: { op: string; key: string; keychainAccessible?: number }[] = [];
  readDelayMs = 0;

  async isAvailableAsync(): Promise<boolean> {
    return this.available;
  }

  async getItemAsync(
    key: string,
    options?: { keychainAccessible?: number }
  ): Promise<string | null> {
    this.seenOptions.push({ op: "get", key, keychainAccessible: options?.keychainAccessible });
    if (this.readDelayMs > 0) {
      await new Promise((r) => setTimeout(r, this.readDelayMs));
    }
    return this.entries.get(key) ?? null;
  }

  async setItemAsync(
    key: string,
    value: string,
    options?: { keychainAccessible?: number }
  ): Promise<void> {
    this.seenOptions.push({ op: "set", key, keychainAccessible: options?.keychainAccessible });
    this.entries.set(key, value);
  }

  async deleteItemAsync(
    key: string,
    options?: { keychainAccessible?: number }
  ): Promise<void> {
    this.seenOptions.push({ op: "del", key, keychainAccessible: options?.keychainAccessible });
    this.entries.delete(key);
  }
}

class InMemoryExpoFileSystem implements ExpoFileSystemPort {
  readonly documentDirectory = "file:///app-docs/";
  readonly files = new Map<string, string>();
  readonly dirs = new Set<string>(["file:///app-docs"]);
  readonly ops: string[] = [];

  private norm(uri: string): string {
    return uri.replace(/\/+$/, "");
  }

  async getInfoAsync(fileUri: string): Promise<ExpoFileInfo> {
    const key = this.norm(fileUri);
    if (this.files.has(key)) {
      return { exists: true, isDirectory: false };
    }
    if (this.dirs.has(key)) {
      return { exists: true, isDirectory: true };
    }
    return { exists: false, isDirectory: false };
  }

  async makeDirectoryAsync(fileUri: string): Promise<void> {
    this.dirs.add(this.norm(fileUri));
  }

  async readAsStringAsync(fileUri: string): Promise<string> {
    const key = this.norm(fileUri);
    const val = this.files.get(key);
    if (val === undefined) {
      throw new Error(`Missing file ${key}`);
    }
    return val;
  }

  async writeAsStringAsync(fileUri: string, contents: string): Promise<void> {
    const key = this.norm(fileUri);
    this.ops.push(`write:${key}`);
    this.files.set(key, contents);
  }

  async moveAsync(options: { from: string; to: string }): Promise<void> {
    const src = this.norm(options.from);
    const dst = this.norm(options.to);
    const val = this.files.get(src);
    if (val === undefined) {
      throw new Error(`Missing move source ${src}`);
    }
    this.ops.push(`move:${src}->${dst}`);
    this.files.delete(src);
    this.files.set(dst, val);
  }

  async deleteAsync(fileUri: string): Promise<void> {
    const key = this.norm(fileUri);
    this.ops.push(`delete:${key}`);
    this.files.delete(key);
    this.dirs.delete(key);
    const prefix = `${key}/`;
    for (const f of [...this.files.keys()]) {
      if (f.startsWith(prefix)) {
        this.files.delete(f);
      }
    }
    for (const d of [...this.dirs]) {
      if (d.startsWith(prefix)) {
        this.dirs.delete(d);
      }
    }
  }

  async readDirectoryAsync(fileUri: string): Promise<string[]> {
    const prefix = `${this.norm(fileUri)}/`;
    const out = new Set<string>();
    for (const key of this.files.keys()) {
      if (key.startsWith(prefix)) {
        const first = key.slice(prefix.length).split("/")[0];
        if (first) {
          out.add(first);
        }
      }
    }
    return [...out].sort();
  }
}

class NodeHostAeadCipher implements AeadCipherPort {
  randomBytes(length: number): Uint8Array {
    return new Uint8Array(crypto.randomBytes(length));
  }

  sha256Hex(data: Uint8Array | string): string {
    return sha256HexPure(data);
  }

  encryptAes256Gcm(key: Uint8Array, plaintext: Uint8Array, aad: string): Uint8Array {
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv("aes-256-gcm", key, iv);
    cipher.setAAD(Buffer.from(aad, "utf8"));
    const ct = Buffer.concat([cipher.update(plaintext), cipher.final()]);
    const tag = cipher.getAuthTag();
    return new Uint8Array(Buffer.concat([Buffer.from([0x01]), iv, tag, ct]));
  }

  decryptAes256Gcm(key: Uint8Array, envelope: Uint8Array, aad: string): Uint8Array {
    if (envelope.length < 29 || envelope[0] !== 0x01) {
      throw new OfflineSecurityError("DECRYPTION_OR_INTEGRITY_FAILED", "Malformed AEAD envelope.");
    }
    try {
      const iv = envelope.subarray(1, 13);
      const tag = envelope.subarray(13, 29);
      const ct = envelope.subarray(29);
      const decipher = crypto.createDecipheriv("aes-256-gcm", key, iv);
      decipher.setAAD(Buffer.from(aad, "utf8"));
      decipher.setAuthTag(tag);
      return new Uint8Array(Buffer.concat([decipher.update(ct), decipher.final()]));
    } catch {
      throw new OfflineSecurityError("DECRYPTION_OR_INTEGRITY_FAILED", "GCM auth failed.");
    }
  }
}

class FakeSqlCipherPort implements ExpoSqliteDatabasePort {
  readonly executed: string[] = [];
  cipherVersion: string | null = "4.6.1 community";
  integrityResult = "ok";
  closed = false;

  async execAsync(source: string): Promise<void> {
    this.executed.push(source);
  }

  async getFirstAsync<T>(source: string): Promise<T | null> {
    this.executed.push(source);
    if (source.includes("cipher_version")) {
      return (this.cipherVersion ? { cipher_version: this.cipherVersion } : {}) as T;
    }
    if (source.includes("integrity_check")) {
      return { integrity_check: this.integrityResult } as T;
    }
    return null;
  }

  async getAllAsync<T>(source: string): Promise<T[]> {
    this.executed.push(source);
    return [] as T[];
  }

  async runAsync(source: string): Promise<SQLiteRunResult> {
    this.executed.push(source);
    return { changes: 1, lastInsertRowId: 1 };
  }

  async closeAsync(): Promise<void> {
    this.closed = true;
  }
}

describe("SecureTokenStore (WHEN_UNLOCKED_THIS_DEVICE_ONLY)", () => {
  it("stores access_token, refresh_token, active_account_id, device_id with device-only accessibility", async () => {
    const mockStore = new FakeSecureStoreModule();
    const tokenStore = new SecureTokenStore(mockStore);

    await tokenStore.setAccessToken("eyJ.access.1");
    await tokenStore.setRefreshToken("rt-token-1");
    await tokenStore.setActiveAccountId("acct-uuid-1");
    const devId = await tokenStore.getOrCreateDeviceId(() => "device-uuid-1");

    expect(devId).toBe("device-uuid-1");
    expect(await tokenStore.getAccessToken()).toBe("eyJ.access.1");
    expect(await tokenStore.getRefreshToken()).toBe("rt-token-1");
    expect(await tokenStore.getActiveAccountId()).toBe("acct-uuid-1");
    expect(await tokenStore.getDeviceId()).toBe("device-uuid-1");
    expect(
      mockStore.seenOptions.every((o) => o.keychainAccessible === mockStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY)
    ).toBe(true);

    // clearSessionTokens preserves device_id while removing tokens and active_account_id.
    await tokenStore.clearSessionTokens();
    expect(await tokenStore.getAccessToken()).toBeNull();
    expect(await tokenStore.getRefreshToken()).toBeNull();
    expect(await tokenStore.getActiveAccountId()).toBeNull();
    expect(await tokenStore.getDeviceId()).toBe("device-uuid-1");

    // Oversized values (> 2048 B) fail closed.
    await expect(tokenStore.setAccessToken("a".repeat(2049))).rejects.toMatchObject({
      code: "KEY_VAULT_PAYLOAD_TOO_LARGE",
    });
  });
});

describe("ExpoSecureStoreKeyVault", () => {
  it("serializes cross-alias concurrent setItemIfAbsent calls and enforces <= 512 B cap", async () => {
    const backing = new FakeSecureStoreModule();
    backing.readDelayMs = 15;
    const vaultA = new ExpoSecureStoreKeyVault(backing, { keychainService: "key_v1" });
    const vaultB = new ExpoSecureStoreKeyVault(backing);

    const [resA, resB] = await Promise.all([
      vaultA.setItemIfAbsent("tp.offsec.v1.device_root_key", "key-from-A"),
      vaultB.setItemIfAbsent("tp.offsec.v1.device_root_key", "key-from-B"),
    ]);

    expect(resA.value).toBe("key-from-A");
    expect(resB.value).toBe("key-from-A");
    expect([resA.created, resB.created]).toEqual([true, false]);

    await expect(
      vaultA.setItem("tp.offsec.v1.oversized", "x".repeat(KEY_VAULT_MAX_VALUE_BYTES + 1))
    ).rejects.toMatchObject({ code: "KEY_VAULT_PAYLOAD_TOO_LARGE" });

    await expect(vaultA.setItem("tp.offsec.v1._key_index", "[]")).rejects.toMatchObject({
      code: "KEY_UNAVAILABLE",
    });

    backing.available = false;
    await expect(vaultA.assertHardwareAvailable()).rejects.toMatchObject({
      code: "KEY_UNAVAILABLE",
    });
  });
});

describe("ExpoSqlCipherAdapter", () => {
  const validHexKey = "ab".repeat(32);

  it("executes exact SQLCipher PRAGMA sequence, fails closed on missing cipher or bad integrity, and serializes transactions", async () => {
    const port = new FakeSqlCipherPort();
    const adapter = await ExpoSqlCipherAdapter.openEncrypted({
      dbName: "tp_acct_1234.db",
      rawKeyHex: validHexKey,
      openDatabase: async () => port,
    });

    expect(adapter.cipherVersion).toBe("4.6.1 community");
    expect(port.executed.slice(0, 5)).toEqual([
      `PRAGMA key = "x'${validHexKey}'";`,
      "PRAGMA cipher_compatibility = 4;",
      "PRAGMA cipher_version;",
      "PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON;",
      "PRAGMA integrity_check;",
    ]);

    // Concurrent outer transactions serialize strictly FIFO; nested transaction uses SAVEPOINT.
    const trace: string[] = [];
    await Promise.all([
      adapter.withTransactionAsync(async (tx) => {
        trace.push("tx1-start");
        await expect(
          tx.withTransactionAsync(async (spTx) => {
            await spTx.runAsync("INSERT INTO t VALUES (1)");
            throw new Error("nested-fail");
          })
        ).rejects.toThrow("nested-fail");
        await tx.runAsync("INSERT INTO t VALUES (2)");
        trace.push("tx1-end");
      }),
      adapter.withTransactionAsync(async (tx) => {
        trace.push("tx2-start");
        await tx.runAsync("INSERT INTO t VALUES (3)");
        trace.push("tx2-end");
      }),
    ]);

    expect(trace).toEqual(["tx1-start", "tx1-end", "tx2-start", "tx2-end"]);
    expect(port.executed).toContain("BEGIN IMMEDIATE;");
    expect(port.executed).toContain("SAVEPOINT tp_sp_1;");
    expect(port.executed).toContain("ROLLBACK TO SAVEPOINT tp_sp_1;");
    expect(port.executed).toContain("RELEASE SAVEPOINT tp_sp_1;");
    expect(port.executed).toContain("COMMIT;");

    await adapter.closeAsync();
    expect(port.closed).toBe(true);
    await expect(adapter.execAsync("SELECT 1")).rejects.toMatchObject({ code: "VAULT_LOCKED" });

    // Empty PRAGMA cipher_version fails closed.
    const noCipherPort = new FakeSqlCipherPort();
    noCipherPort.cipherVersion = null;
    await expect(
      ExpoSqlCipherAdapter.openEncrypted({
        dbName: "tp_acct_nocipher.db",
        rawKeyHex: validHexKey,
        openDatabase: async () => noCipherPort,
      })
    ).rejects.toMatchObject({ code: "KEY_UNAVAILABLE" });
    expect(noCipherPort.closed).toBe(true);

    // Failed integrity_check fails closed without leaking raw key hex.
    const corruptPort = new FakeSqlCipherPort();
    corruptPort.integrityResult = "corrupt page";
    try {
      await ExpoSqlCipherAdapter.openEncrypted({
        dbName: "tp_acct_corrupt.db",
        rawKeyHex: validHexKey,
        openDatabase: async () => corruptPort,
      });
      throw new Error("Expected openEncrypted to fail");
    } catch (err) {
      expect(err).toBeInstanceOf(OfflineSecurityError);
      expect((err as OfflineSecurityError).code).toBe("DECRYPTION_OR_INTEGRITY_FAILED");
      expect((err as Error).message).not.toContain(validHexKey);
    }
    expect(corruptPort.closed).toBe(true);
  });
});

describe("EncryptedAccountVault & recoverPendingWipes", () => {
  it("enforces key hierarchy, tamper detection, selective scope wipe, full wipe, and crash recovery", async () => {
    const fs = new InMemoryExpoFileSystem();
    const backing = new FakeSecureStoreModule();
    const keyVault = new ExpoSecureStoreKeyVault(backing, { isHardwareBacked: false });
    const cipher = new NodeHostAeadCipher();

    const vaultA = new EncryptedAccountVault(fs, "account-alpha-1", keyVault, cipher);
    const vaultB = new EncryptedAccountVault(fs, "account-bravo-2", keyVault, cipher);

    await vaultA.unlock();
    await vaultB.unlock();
    const dbKeyA = await vaultA.getOrCreateSqlCipherKeyHex(true);
    const dbKeyB = await vaultB.getOrCreateSqlCipherKeyHex(true);
    expect(dbKeyA).toMatch(/^[0-9a-f]{64}$/);
    expect(dbKeyB).toMatch(/^[0-9a-f]{64}$/);
    expect(dbKeyA).not.toBe(dbKeyB);

    const blob1 = await vaultA.writeEncryptedBlob({
      scopeId: "trip:t1",
      documentId: "doc-1",
      content: utf8Encode("Secret Tokyo itinerary — 京都"),
    });
    const blob2 = await vaultA.writeEncryptedBlob({
      scopeId: "trip:t2",
      documentId: "doc-2",
      content: utf8Encode("Secret Hanoi itinerary — Hà Nội"),
    });

    const plain1 = await vaultA.readEncryptedBlob({
      scopeId: "trip:t1",
      cacheId: blob1.cacheId,
      expectedSha256: blob1.sha256,
    });
    expect(utf8Decode(plain1)).toBe("Secret Tokyo itinerary — 京都");

    // Zero plaintext leaks anywhere in on-disk encrypted storage.
    for (const rawContent of fs.files.values()) {
      expect(rawContent).not.toContain("Secret Tokyo itinerary");
      expect(rawContent).not.toContain("Secret Hanoi itinerary");
    }

    // Cross-scope ciphertext transplantation MUST fail closed (AEAD AAD binds scopeId).
    await expect(
      vaultA.readEncryptedBlob({
        scopeId: "trip:t2",
        cacheId: blob1.cacheId,
        expectedSha256: blob1.sha256,
      })
    ).rejects.toMatchObject({ code: "DECRYPTION_OR_INTEGRITY_FAILED" });

    // Cross-account ciphertext transplantation MUST fail closed (AEAD AAD + per-account DEK).
    await vaultB.writeEncryptedBlob({
      scopeId: "trip:t1",
      documentId: "doc-b-seed",
      content: utf8Encode("Bravo own scope seed"),
    });
    const transplantedUri = joinUri(vaultB.cacheDirUri, `${blob1.cacheId}.enc`);
    const alphaRawCipher = await fs.readAsStringAsync(blob1.blobUri);
    await fs.writeAsStringAsync(transplantedUri, alphaRawCipher);
    await expect(
      vaultB.readEncryptedBlob({
        scopeId: "trip:t1",
        cacheId: blob1.cacheId,
        expectedSha256: blob1.sha256,
      })
    ).rejects.toMatchObject({ code: "DECRYPTION_OR_INTEGRITY_FAILED" });

    // Selective scope wipe destroys trip:t1 DEK & blob without affecting trip:t2.
    await vaultA.wipeScope("trip:t1", { targetCacheIds: [blob1.cacheId] });
    await expect(
      vaultA.readEncryptedBlob({
        scopeId: "trip:t1",
        cacheId: blob1.cacheId,
        expectedSha256: blob1.sha256,
      })
    ).rejects.toMatchObject({ code: "KEY_UNAVAILABLE" });
    const plain2 = await vaultA.readEncryptedBlob({
      scopeId: "trip:t2",
      cacheId: blob2.cacheId,
      expectedSha256: blob2.sha256,
    });
    expect(utf8Decode(plain2)).toBe("Secret Hanoi itinerary — Hà Nội");

    // Seed SQLite DB + WAL + SHM files for Alpha and perform full wipeAccount("REMOTE_SESSION_REVOKED").
    const sqliteBase = joinUri(fs.documentDirectory, "SQLite", vaultA.dbFilename);
    await fs.writeAsStringAsync(sqliteBase, "cipher-db");
    await fs.writeAsStringAsync(`${sqliteBase}-wal`, "cipher-wal");
    await fs.writeAsStringAsync(`${sqliteBase}-shm`, "cipher-shm");

    let dbClosed = false;
    const wipeRes = await vaultA.wipeAccount("REMOTE_SESSION_REVOKED", {
      onCloseDb: async () => {
        dbClosed = true;
      },
    });
    expect(dbClosed).toBe(true);
    expect(wipeRes.keysDestroyed).toBeGreaterThanOrEqual(3); // kek, dbkey, scope t2 dek
    expect(vaultA.isUnlocked()).toBe(false);
    expect((await fs.getInfoAsync(sqliteBase)).exists).toBe(false);
    expect((await fs.getInfoAsync(`${sqliteBase}-wal`)).exists).toBe(false);
    expect((await fs.getInfoAsync(`${sqliteBase}-shm`)).exists).toBe(false);
    expect((await fs.getInfoAsync(vaultA.accountRootUri)).exists).toBe(false);

    // Bravo remains completely intact!
    expect(await vaultB.getOrCreateSqlCipherKeyHex(false)).toBe(dbKeyB);

    // Simulate a crashed wipe journal left on disk for Bravo (before keys or files were deleted).
    const journalUri = joinUri(vaultB.vaultRootUri, WIPE_JOURNAL_FILENAME);
    await fs.writeAsStringAsync(
      journalUri,
      JSON.stringify({
        schemaVersion: 1,
        entries: [
          {
            wipeId: "wipe-crash-sim-1",
            accountHash: vaultB.accountHash,
            accountDirName: vaultB.accountDirName,
            kind: "ACCOUNT_FULL",
            reason: "ACCOUNT_SWITCH",
            createdAtMs: 1_765_000_000_000,
            phase: "JOURNALED",
            targetKeyNames: [],
            targetBlobRelPaths: [],
          },
        ],
      })
    );
    await expect(vaultB.unlock({ createIfMissing: false })).rejects.toMatchObject({
      code: "WIPE_PENDING_ACCESS_DENIED",
    });

    const report = await EncryptedAccountVault.recoverPendingWipes(fs, keyVault);
    expect(report.recoveredWipeIds).toEqual(["wipe-crash-sim-1"]);
    expect(report.keysDeleted).toBeGreaterThanOrEqual(2);
    expect(report.remainingPendingWipes).toBe(0);
    expect((await fs.getInfoAsync(vaultB.accountRootUri)).exists).toBe(false);

    // Corrupt wipe journal MUST fail closed.
    await fs.writeAsStringAsync(journalUri, "{truncated-corrupt-json");
    await expect(EncryptedAccountVault.recoverPendingWipes(fs, keyVault)).rejects.toMatchObject({
      code: "WIPE_PENDING_ACCESS_DENIED",
    });
  });
});

describe("Crash-safe write-ahead auth_lock_marker.json & runFailClosedBootstrap", () => {
  it("persists auth_lock_marker.json atomically BEFORE refresh_token deletion and survives interrupted cleanup", async () => {
    const fs = new InMemoryExpoFileSystem();
    const backing = new FakeSecureStoreModule();
    const keyVault = new ExpoSecureStoreKeyVault(backing, { isHardwareBacked: false });
    const tokenStore = new InMemoryTokenStore("eyJ.expired.signed.jwt", {
      refreshToken: "rt-live-before-lock",
      activeAccountId: "acct-uuid-42",
    });

    const order: string[] = [];
    const origMove = fs.moveAsync.bind(fs);
    fs.moveAsync = async (opts) => {
      await origMove(opts);
      order.push("marker-renamed");
    };
    const origClearRt = tokenStore.clearRefreshToken.bind(tokenStore);
    tokenStore.clearRefreshToken = async () => {
      order.push("clear-refresh-token");
      await origClearRt();
    };

    await engageProtectedDataLock({
      fileSystem: fs,
      tokenStore,
      nonceHex: "a1b2c3d4",
      marker: {
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: "acct-uuid-42",
        session_epoch: 3,
        locked_at_utc: "2026-12-04T10:30:00Z",
      },
      onAfterMarkerPersisted: () => {
        order.push("vault-lock-and-db-close");
      },
    });

    // Strict write-ahead ordering proof: durable rename MUST precede token deletion & DB close.
    expect(order).toEqual(["marker-renamed", "clear-refresh-token", "vault-lock-and-db-close"]);
    expect(await tokenStore.getRefreshToken()).toBeNull();
    // Expired access_token is intentionally preserved for POST /api/v1/account/session-status.
    expect(await tokenStore.getAccessToken()).toBe("eyJ.expired.signed.jwt");

    // Simulate OS force-stop AFTER atomic marker rename BEFORE clearRefreshToken/DB close!
    const interruptedTokenStore = new InMemoryTokenStore("eyJ.expired.signed.jwt", {
      refreshToken: "rt-lingering-from-crash",
      activeAccountId: "acct-uuid-42",
    });
    const openSqlCipherSpy = jest.fn(async () => undefined);

    const coldRestart = await runFailClosedBootstrap({
      fileSystem: fs,
      keyVault,
      tokenStore: interruptedTokenStore,
      openProtectedStorage: openSqlCipherSpy,
    });

    expect(coldRestart.status).toBe("LOCKED_REAUTH_REQUIRED");
    expect(coldRestart.lockMarkerCorrupt).toBe(false);
    expect(coldRestart.lockMarker).toEqual({
      state: "LOCKED_REAUTH_REQUIRED",
      account_id: "acct-uuid-42",
      session_epoch: 3,
      locked_at_utc: "2026-12-04T10:30:00Z",
    });
    expect(coldRestart.refreshTokenCleanupAttempted).toBe(true);
    expect(coldRestart.hasExpiredAccessTokenForStatusCheck).toBe(true);
    // CRITICAL: SQLCipher MUST NEVER be opened while locked!
    expect(openSqlCipherSpy).not.toHaveBeenCalled();
    // Interrupted refresh_token cleanup finished idempotently on restart.
    expect(await interruptedTokenStore.getRefreshToken()).toBeNull();
    expect(await interruptedTokenStore.getAccessToken()).toBe("eyJ.expired.signed.jwt");

    // Clearing marker allows next cold start to open protected storage cleanly.
    await clearAuthLockMarker(fs);
    const unlockedRestart = await runFailClosedBootstrap({
      fileSystem: fs,
      keyVault,
      tokenStore: interruptedTokenStore,
      openProtectedStorage: openSqlCipherSpy,
    });
    expect(unlockedRestart.status).toBe("READY");
    expect(openSqlCipherSpy).toHaveBeenCalledTimes(1);
  });

  it("fails closed on corrupt/truncated/tampered auth_lock_marker.json and runs pending wipes first", async () => {
    const fs = new InMemoryExpoFileSystem();
    const backing = new FakeSecureStoreModule();
    const keyVault = new ExpoSecureStoreKeyVault(backing, { isHardwareBacked: false });
    const cipher = new NodeHostAeadCipher();
    const vault = new EncryptedAccountVault(fs, "acct-corrupt-1", keyVault, cipher);
    await vault.unlock();
    await vault.getOrCreateSqlCipherKeyHex(true);

    // Seed BOTH a pending wipe journal AND a corrupt auth_lock_marker.json.
    await fs.writeAsStringAsync(
      joinUri(vault.vaultRootUri, WIPE_JOURNAL_FILENAME),
      JSON.stringify({
        schemaVersion: 1,
        entries: [
          {
            wipeId: "wipe-before-lock-1",
            accountHash: vault.accountHash,
            accountDirName: vault.accountDirName,
            kind: "ACCOUNT_FULL",
            reason: "LOGOUT",
            createdAtMs: 1_765_000_000_000,
            phase: "JOURNALED",
            targetKeyNames: [],
            targetBlobRelPaths: [],
          },
        ],
      })
    );
    const markerUri = getAuthLockMarkerUri(fs);
    await fs.writeAsStringAsync(markerUri, '{"state":"LOCKED_REAUTH_REQUIRED", truncated');

    const tokenStore = new InMemoryTokenStore("eyJ.expired", { refreshToken: "rt-leftover" });
    const openSpy = jest.fn(async () => undefined);

    const boot = await runFailClosedBootstrap({
      fileSystem: fs,
      keyVault,
      tokenStore,
      openProtectedStorage: openSpy,
    });

    // Step A recovered pending wipe FIRST; Step B failed closed on corrupt lock marker!
    expect(boot.recovery.recoveredWipeIds).toEqual(["wipe-before-lock-1"]);
    expect(boot.status).toBe("LOCKED_REAUTH_REQUIRED");
    expect(boot.lockMarkerCorrupt).toBe(true);
    expect(boot.lockMarker).toBeNull();
    expect(openSpy).not.toHaveBeenCalled();
    expect(await tokenStore.getRefreshToken()).toBeNull();
    // Corrupt marker MUST stay on disk (never silently deleted by startup read).
    expect((await fs.getInfoAsync(markerUri)).exists).toBe(true);
    expect((await readAuthLockMarkerFailClosed(fs)).corrupt).toBe(true);

    // Extra unexpected field in marker is rejected by persistence validator & fail-closed reader.
    await fs.writeAsStringAsync(
      markerUri,
      JSON.stringify({
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: "acct-1",
        session_epoch: 1,
        locked_at_utc: "2026-12-04T10:30:00Z",
        leaked_token: "eyJ.nope.1",
      })
    );
    expect((await readAuthLockMarkerFailClosed(fs)).corrupt).toBe(true);
    expect(markerUri.endsWith(AUTH_LOCK_MARKER_FILENAME)).toBe(true);
  });

  it("wires runFailClosedBootstrap into AppProviders and blocks DB open when lock marker exists", async () => {
    const fs = new InMemoryExpoFileSystem();
    const backing = new FakeSecureStoreModule();
    const keyVault = new ExpoSecureStoreKeyVault(backing, { isHardwareBacked: false });
    const tokenStore = new InMemoryTokenStore("eyJ.expired", { refreshToken: "rt-stale" });

    await persistAuthLockMarkerAtomically({
      fileSystem: fs,
      nonceHex: "deadbeef",
      marker: {
        state: "LOCKED_REAUTH_REQUIRED",
        account_id: "acct-locked-ui",
        session_epoch: 2,
        locked_at_utc: "2026-12-04T11:00:00Z",
      },
    });

    const openDbSpy = jest.fn(async (): Promise<SqliteAdapter> => ({
      execAsync: async () => undefined,
      getFirstAsync: async <T,>() => ({ user_version: 1 }) as T,
      runAsync: async () => ({ changes: 1 }),
      closeAsync: async () => undefined,
    }));
    const localDb = new LocalShellDatabase(openDbSpy);
    const noopApi = {} as TravelPartnerApiClient;

    function Probe(): React.JSX.Element {
      const { authLockState, securityBootstrap } = useAppRuntime();
      return React.createElement(
        Text,
        { testID: "boot-probe" },
        `${authLockState}|${securityBootstrap?.lockMarker?.account_id ?? "none"}`
      );
    }

    const view = render(
      React.createElement(
        AppProviders,
        {
          config: {
            environment: "local",
            apiBaseUrl: "http://127.0.0.1:8000",
            authBaseUrl: "http://127.0.0.1:8001/auth/v1",
            authPublishableKey: "local-dev-publishable-key",
            authRedirectUrl: "travelpartner://auth/callback",
            requestTimeoutMs: 2000,
          },
          apiClient: noopApi,
          tokenStore,
          keyVault,
          fileSystem: fs,
          localDb,
          connectivityMonitor: new ControllableConnectivityMonitor(true),
          children: React.createElement(Probe),
        }
      )
    );

    await waitFor(() => {
      expect(view.getByTestId("boot-probe").props.children).toBe(
        "LOCKED_REAUTH_REQUIRED|acct-locked-ui"
      );
    });
    expect(openDbSpy).not.toHaveBeenCalled();
    expect(await tokenStore.getRefreshToken()).toBeNull();
    view.unmount();
  });

  it("still executes vault/DB/cache cleanup when clearRefreshToken() rejects during engageProtectedDataLock and stays fail-closed on restart", async () => {
    const fs = new InMemoryExpoFileSystem();
    const backing = new FakeSecureStoreModule();
    const keyVault = new ExpoSecureStoreKeyVault(backing, { isHardwareBacked: false });
    const cipher = new NodeHostAeadCipher();
    const vault = new EncryptedAccountVault(fs, "acct-cleanup-fail-1", keyVault, cipher);
    await vault.unlock();
    const dbKeyHex = await vault.getOrCreateSqlCipherKeyHex(true);

    const sqlCipherPort = new FakeSqlCipherPort();
    const sqlCipher = await ExpoSqlCipherAdapter.openEncrypted({
      dbName: vault.dbFilename,
      rawKeyHex: dbKeyHex,
      openDatabase: async () => sqlCipherPort,
    });

    const tokenStore = new InMemoryTokenStore("eyJ.expired.signed.jwt", {
      refreshToken: "rt-stuck-in-keystore",
      activeAccountId: "acct-cleanup-fail-1",
    });
    tokenStore.clearRefreshToken = jest.fn(async () => {
      throw new Error("Android Keystore delete failed");
    });

    let queryCacheCleared = false;
    await expect(
      engageProtectedDataLock({
        fileSystem: fs,
        tokenStore,
        nonceHex: "f00dbabe",
        marker: {
          state: "LOCKED_REAUTH_REQUIRED",
          account_id: "acct-cleanup-fail-1",
          session_epoch: 4,
          locked_at_utc: "2026-12-04T12:15:00Z",
        },
        onAfterMarkerPersisted: async () => {
          vault.lock();
          await sqlCipher.closeAsync();
          queryCacheCleared = true;
        },
      })
    ).rejects.toThrow("Android Keystore delete failed");

    // 1. Durable lock marker was written first.
    const lockRead = await readAuthLockMarkerFailClosed(fs);
    expect(lockRead.locked).toBe(true);
    expect(lockRead.marker?.account_id).toBe("acct-cleanup-fail-1");

    // 2. Protected-data cleanup STILL ran completely despite clearRefreshToken() rejection!
    expect(vault.isUnlocked()).toBe(false);
    expect(sqlCipher.isClosed()).toBe(true);
    expect(sqlCipherPort.closed).toBe(true);
    expect(queryCacheCleared).toBe(true);
    await expect(sqlCipher.execAsync("SELECT 1")).rejects.toMatchObject({ code: "VAULT_LOCKED" });

    // 3. Even if clearRefreshToken() rejects again on next cold launch, runFailClosedBootstrap()
    //    stays fail-closed in LOCKED_REAUTH_REQUIRED and NEVER opens SQLCipher!
    const openSpy = jest.fn(async () => undefined);
    const failedCleanupBoot = await runFailClosedBootstrap({
      fileSystem: fs,
      keyVault,
      tokenStore,
      openProtectedStorage: openSpy,
    });
    expect(failedCleanupBoot.status).toBe("LOCKED_REAUTH_REQUIRED");
    expect(failedCleanupBoot.refreshTokenCleanupAttempted).toBe(true);
    expect(failedCleanupBoot.refreshTokenCleanupSucceeded).toBe(false);
    expect(failedCleanupBoot.hasExpiredAccessTokenForStatusCheck).toBe(true);
    expect(openSpy).not.toHaveBeenCalled();

    // 4. Once Keystore recovers, next cold start finishes deleting refresh_token while staying locked.
    const recoveredTokenStore = new InMemoryTokenStore("eyJ.expired.signed.jwt", {
      refreshToken: "rt-stuck-in-keystore",
    });
    const recoveredBoot = await runFailClosedBootstrap({
      fileSystem: fs,
      keyVault,
      tokenStore: recoveredTokenStore,
      openProtectedStorage: openSpy,
    });
    expect(recoveredBoot.status).toBe("LOCKED_REAUTH_REQUIRED");
    expect(recoveredBoot.refreshTokenCleanupSucceeded).toBe(true);
    expect(await recoveredTokenStore.getRefreshToken()).toBeNull();
    expect(openSpy).not.toHaveBeenCalled();
  });
});

describe("AndroidNativeAeadCipher (TravelPartnerCrypto), primitives & log redaction", () => {
  it("delegates to TravelPartnerCrypto bridge, fails closed when absent, and redacts mobile telemetry", async () => {
    const hostCipher = new NodeHostAeadCipher();
    const bridge: NativeTravelPartnerCryptoBridge = {
      randomBytesBase64: async (len) => bytesToBase64(hostCipher.randomBytes(len)),
      encryptAes256GcmBase64: async (k, p, aad) =>
        bytesToBase64(hostCipher.encryptAes256Gcm(base64ToBytes(k), base64ToBytes(p), aad)),
      decryptAes256GcmBase64: async (k, e, aad) =>
        bytesToBase64(hostCipher.decryptAes256Gcm(base64ToBytes(k), base64ToBytes(e), aad)),
      inspectHardwareKeystoreCapabilities: async () => ({
        apiLevel: 35,
        deviceBootCount: 10,
        hasHardwareKeystoreFeature: true,
        hasStrongBoxFeature: true,
        probeKeyAlias: "tp.security.v1.hw_probe_key",
        probeKeyExistedBeforeCall: false,
        probeSecurityLevel: "STRONGBOX",
        probeInsideSecureHardware: true,
        secureStoreKeyAliasCount: 1,
        secureStoreKeySecurityLevel: "TRUSTED_ENVIRONMENT",
        secureStoreKeyInsideSecureHardware: true,
        flagSecureEnabledOnWindow: true,
      }),
    };

    const nativeCipher = new AndroidNativeAeadCipher(bridge);
    const key = await nativeCipher.randomBytes(32);
    const env = await nativeCipher.encryptAes256Gcm(key, utf8Encode("hello"), "aad-1");
    const dec = await nativeCipher.decryptAes256Gcm(key, env, "aad-1");
    expect(utf8Decode(dec)).toBe("hello");
    await expect(nativeCipher.decryptAes256Gcm(key, env, "wrong-aad")).rejects.toMatchObject({
      code: "DECRYPTION_OR_INTEGRITY_FAILED",
    });

    const hw = await inspectAndroidHardwareKeystore(bridge);
    expect(hw.probeKeyAlias).toBe("tp.security.v1.hw_probe_key");
    expect(hw.flagSecureEnabledOnWindow).toBe(true);

    // Without native module present on host runtime, fails closed with KEY_UNAVAILABLE.
    await expect(new AndroidNativeAeadCipher().randomBytes(16)).rejects.toMatchObject({
      code: "KEY_UNAVAILABLE",
    });

    const uuid = formatUuidV4(hostCipher.randomBytes(16));
    expect(uuid).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
    );

    const scrubbed = redactMobileLogPayload({
      event: "auth.lock_engaged",
      reason: "AUTH_LOCKED",
      statusCode: 401,
      token: "eyJ.secret.jwt",
      notes: "private trip note",
    });
    expect(scrubbed).toEqual({
      event: "auth.lock_engaged",
      reason: "AUTH_LOCKED",
      statusCode: 401,
    });
  });

  it("verifies pure-TS primitives parity against Node crypto/Buffer with zero node:* or Buffer leaks in src/ and app/", () => {
    const samples = [
      "",
      "abc",
      "The quick brown fox jumps over the lazy dog",
      "Tiếng Việt — 東京 — ✈️".repeat(12),
      "x".repeat(256),
    ];
    for (const sample of samples) {
      const expectedSha = crypto.createHash("sha256").update(sample, "utf-8").digest("hex");
      expect(sha256HexPure(sample)).toBe(expectedSha);

      const encodedBytes = utf8Encode(sample);
      expect(Buffer.from(encodedBytes).equals(Buffer.from(sample, "utf-8"))).toBe(true);
      expect(utf8Decode(encodedBytes)).toBe(sample);
      expect(bytesToHex(encodedBytes)).toBe(Buffer.from(sample, "utf-8").toString("hex"));

      const b64 = bytesToBase64(encodedBytes);
      expect(b64).toBe(Buffer.from(sample, "utf-8").toString("base64"));
      expect(Buffer.from(base64ToBytes(b64)).equals(Buffer.from(sample, "utf-8"))).toBe(true);
    }

    const mobileRoot = path.resolve(__dirname, "..");
    const productionDirs = [path.join(mobileRoot, "src"), path.join(mobileRoot, "app")];
    const collectTsFiles = (dir: string): string[] => {
      const entries = nodeFs.readdirSync(dir, { withFileTypes: true });
      const out: string[] = [];
      for (const entry of entries) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          out.push(...collectTsFiles(full));
        } else if (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) {
          out.push(full);
        }
      }
      return out;
    };

    const sourceFiles = productionDirs.flatMap(collectTsFiles);
    expect(sourceFiles.length).toBeGreaterThan(20);
    for (const filePath of sourceFiles) {
      const src = nodeFs.readFileSync(filePath, "utf-8");
      expect(src).not.toMatch(/["']node:[^"']+["']/);
      expect(src).not.toMatch(/\bBuffer\./);
    }
  });
});
