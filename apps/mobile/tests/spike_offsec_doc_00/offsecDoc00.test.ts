import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  type CrashPoint,
  EncryptedLocalVaultStore,
  HostSimulatedKeyVault,
  type KeyVaultPort,
  OfflineSecurityError,
  SimulatedCrashError,
  readPendingWipeJournal,
  recoverPendingWipes,
  redactMobileLogPayload,
  sanitizeMobileLogString,
  scanDirectoryForPlaintextLeaks,
} from "./offlineSecurityEngine";

const SYNTH_PASSPORT_NUMBER = "SYNTH-PASSPORT-998877";
const SYNTH_PNR_CODE = "SYNTH-PNR-AB12CD";
const SYNTH_QR_PAYLOAD = "SYNTH-QR-BOARDING-001";
const SYNTH_ORIGINAL_FILENAME = "passport-synth-998877.pdf";

const SYNTH_PDF_BYTES = Buffer.from(
  `%PDF-1.4\n% synthetic travel vault document\n1 0 obj << /Title (${SYNTH_PASSPORT_NUMBER}) /Subject (${SYNTH_PNR_CODE}) >> endobj\n%%EOF\n`,
  "utf-8"
);

const SYNTH_PNG_BYTES = Buffer.concat([
  Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
  Buffer.from(`SYNTH-PNG-${SYNTH_QR_PAYLOAD}-BOARDING-PASS`, "utf-8"),
]);

function makeTempWorkspace(prefix: string): string {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

async function expectSecurityError(
  fn: () => Promise<unknown>,
  expectedCode: OfflineSecurityError["code"]
): Promise<void> {
  try {
    await fn();
    throw new Error(`Expected OfflineSecurityError(${expectedCode}) but call succeeded.`);
  } catch (err) {
    expect(err).toBeInstanceOf(OfflineSecurityError);
    expect((err as OfflineSecurityError).code).toBe(expectedCode);
  }
}

function delayMs(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Wraps a KeyVaultPort with explicit async IPC latency to deterministically expose non-atomic
 * concurrent read-then-write races during key provisioning.
 */
class DelayedKeyVaultWrapper implements KeyVaultPort {
  readonly runtimeKind = "HOST_SIMULATED_KEY_VAULT" as const;
  readonly isHardwareBacked = false as const;

  constructor(
    private readonly inner: KeyVaultPort,
    private readonly readDelayMs: number,
    private readonly writeDelayMs: number
  ) {}

  async getItem(key: string): Promise<string | null> {
    await delayMs(this.readDelayMs);
    return this.inner.getItem(key);
  }

  async setItem(key: string, value: string): Promise<void> {
    await delayMs(this.writeDelayMs);
    await this.inner.setItem(key, value);
  }

  async setItemIfAbsent(key: string, value: string): Promise<{ created: boolean; value: string }> {
    await delayMs(this.writeDelayMs);
    return this.inner.setItemIfAbsent(key, value);
  }

  async deleteItem(key: string): Promise<void> {
    await this.inner.deleteItem(key);
  }

  async listKeys(): Promise<string[]> {
    return this.inner.listKeys();
  }
}

describe("OFFSEC-01 host-runnable offline security & encrypted vault boundary", () => {
  const tempDirs: string[] = [];

  function createWorkspace(): { baseDir: string; keyVault: HostSimulatedKeyVault } {
    const baseDir = makeTempWorkspace("tp-offsec-01-");
    tempDirs.push(baseDir);
    const keyVault = new HostSimulatedKeyVault(path.join(baseDir, "keystore.sim.json"));
    return { baseDir, keyVault };
  }

  afterEach(() => {
    while (tempDirs.length > 0) {
      const dir = tempDirs.pop();
      if (dir && fs.existsSync(dir)) {
        fs.rmSync(dir, { recursive: true, force: true });
      }
    }
  });

  it("AC-OS-01: enforces three-tier key hierarchy, small-key-only keystore, AEAD encryption, and zero plaintext on disk", async () => {
    const { baseDir, keyVault } = createWorkspace();
    expect(keyVault.runtimeKind).toBe("HOST_SIMULATED_KEY_VAULT");
    expect(keyVault.isHardwareBacked).toBe(false);

    // KeyVaultPort must reject storing document-sized payloads (key material only).
    await expectSecurityError(
      () => keyVault.setItem("bad-doc-key", "X".repeat(1024)),
      "KEY_VAULT_PAYLOAD_TOO_LARGE"
    );

    const store = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
    await store.openAndUnlock();
    try {
      await store.putEncryptedRecord("trip-kyoto-01", "rec-doc-meta-1", "VAULT_DOC_META", {
        passportNumber: SYNTH_PASSPORT_NUMBER,
        bookingCode: SYNTH_PNR_CODE,
        originalFilename: SYNTH_ORIGINAL_FILENAME,
      });

      const handle = await store.cacheEncryptedDocument({
        scopeId: "trip-kyoto-01",
        documentId: "doc-passport-001",
        mimeType: "application/pdf",
        originalFilename: SYNTH_ORIGINAL_FILENAME,
        sensitivity: "PRIVATE",
        content: SYNTH_PDF_BYTES,
      });

      // Verify three-tier key hierarchy entries exist in KeyVaultPort.
      const storedKeys = await keyVault.listKeys();
      expect(storedKeys).toContain("tp.offsec.v1.device_root_key");
      expect(storedKeys.some((k) => k.endsWith(".kek"))).toBe(true);
      expect(storedKeys.some((k) => k.endsWith(".e1.dek"))).toBe(true);

      // Verify encrypted blob file uses opaque name and does not contain raw PDF header/PII.
      expect(path.basename(handle.blobPath)).toMatch(/^[0-9a-f]{32}\.enc$/);
      expect(fs.existsSync(handle.blobPath)).toBe(true);
      const rawBlob = fs.readFileSync(handle.blobPath);
      expect(rawBlob.includes(Buffer.from("%PDF-1.4", "utf-8"))).toBe(false);

      // Scan every file under baseDir (.db, .db-wal, .enc, keystore.sim.json, journal) for leaks.
      expect(fs.existsSync(store.dbPath)).toBe(true);
      const leaks = scanDirectoryForPlaintextLeaks(baseDir, [
        SYNTH_PASSPORT_NUMBER,
        SYNTH_PNR_CODE,
        SYNTH_QR_PAYLOAD,
        SYNTH_ORIGINAL_FILENAME,
        "trip-kyoto-01",
        "acct-alpha-001",
      ]);
      expect(leaks).toEqual([]);

      // Decrypted round-trip matches exact synthetic bytes and metadata.
      const decrypted = await store.readCachedDocument("trip-kyoto-01", handle.cacheId);
      expect(decrypted.content.equals(SYNTH_PDF_BYTES)).toBe(true);
      expect(decrypted.originalFilename).toBe(SYNTH_ORIGINAL_FILENAME);
      expect(decrypted.sha256).toBe(handle.sha256);

      // Flipping a single ciphertext byte on disk fails AEAD authentication immediately.
      const tampered = Buffer.from(rawBlob);
      const lastIndex = tampered.length - 1;
      tampered[lastIndex] = (tampered[lastIndex] ?? 0) ^ 0xff;
      fs.writeFileSync(handle.blobPath, tampered);
      await expectSecurityError(
        () => store.readCachedDocument("trip-kyoto-01", handle.cacheId),
        "DECRYPTION_OR_INTEGRITY_FAILED"
      );
      fs.writeFileSync(handle.blobPath, rawBlob);
    } finally {
      await store.close();
    }
  });

  it("AC-OS-02: enforces strict multi-account isolation and rejects cross-account/cross-scope ciphertext transplantation", async () => {
    const { baseDir, keyVault } = createWorkspace();
    const storeA = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
    const storeB = new EncryptedLocalVaultStore(baseDir, "acct-bravo-002", keyVault);

    await storeA.openAndUnlock();
    await storeB.openAndUnlock();
    try {
      expect(storeA.accountRoot).not.toBe(storeB.accountRoot);
      expect(storeA.dbPath).not.toBe(storeB.dbPath);

      const docA1 = await storeA.cacheEncryptedDocument({
        scopeId: "trip-shared-name",
        documentId: "doc-a-1",
        mimeType: "application/pdf",
        originalFilename: SYNTH_ORIGINAL_FILENAME,
        sensitivity: "PRIVATE",
        content: SYNTH_PDF_BYTES,
      });
      const docA2 = await storeA.cacheEncryptedDocument({
        scopeId: "trip-other-scope",
        documentId: "doc-a-2",
        mimeType: "image/png",
        originalFilename: "boarding-pass.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });
      const docB1 = await storeB.cacheEncryptedDocument({
        scopeId: "trip-shared-name",
        documentId: "doc-b-1",
        mimeType: "image/png",
        originalFilename: "bravo-pass.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });

      // Account B cannot look up Account A's cacheId.
      await expectSecurityError(
        () => storeB.readCachedDocument("trip-shared-name", docA1.cacheId),
        "CACHE_ENTRY_NOT_FOUND"
      );

      // Transplant Account A's encrypted .enc blob onto Account B's blob path -> AAD/key mismatch.
      const originalBlobB = fs.readFileSync(docB1.blobPath);
      fs.copyFileSync(docA1.blobPath, docB1.blobPath);
      await expectSecurityError(
        () => storeB.readCachedDocument("trip-shared-name", docB1.cacheId),
        "DECRYPTION_OR_INTEGRITY_FAILED"
      );
      fs.writeFileSync(docB1.blobPath, originalBlobB);

      // Transplant ciphertext across two scopes inside Account A -> scope DEK & AAD mismatch.
      const originalBlobA2 = fs.readFileSync(docA2.blobPath);
      fs.copyFileSync(docA1.blobPath, docA2.blobPath);
      await expectSecurityError(
        () => storeA.readCachedDocument("trip-other-scope", docA2.cacheId),
        "DECRYPTION_OR_INTEGRITY_FAILED"
      );
      fs.writeFileSync(docA2.blobPath, originalBlobA2);

      // Restore original blobs and confirm legitimate reads still succeed.
      const restoredB = await storeB.readCachedDocument("trip-shared-name", docB1.cacheId);
      expect(restoredB.content.equals(SYNTH_PNG_BYTES)).toBe(true);
    } finally {
      await storeA.close();
      await storeB.close();
    }
  });

  it("AC-OS-03: preserves encrypted data across cold restart and fails closed when locked or missing keys", async () => {
    const { baseDir, keyVault } = createWorkspace();
    let cacheId = "";

    const firstInstance = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
    await firstInstance.openAndUnlock();
    try {
      await firstInstance.putEncryptedRecord("trip-osaka-01", "rec-1", "TRIP_NOTE", {
        pnr: SYNTH_PNR_CODE,
        note: "Synthetic itinerary check-in note",
      });
      const cached = await firstInstance.cacheEncryptedDocument({
        scopeId: "trip-osaka-01",
        documentId: "doc-osaka-passport",
        mimeType: "application/pdf",
        originalFilename: SYNTH_ORIGINAL_FILENAME,
        sensitivity: "PRIVATE",
        content: SYNTH_PDF_BYTES,
      });
      cacheId = cached.cacheId;
    } finally {
      await firstInstance.close();
    }

    // Fresh store instance (simulating cold app restart) fails closed while locked.
    const restarted = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
    await expectSecurityError(
      () => restarted.readCachedDocument("trip-osaka-01", cacheId),
      "VAULT_LOCKED"
    );

    // Unlock without creating new keys -> decrypts verified SQLite record & Vault blob.
    await restarted.openAndUnlock({ createIfMissing: false });
    try {
      const record = await restarted.readEncryptedRecord<{ pnr: string }>(
        "trip-osaka-01",
        "rec-1"
      );
      expect(record?.pnr).toBe(SYNTH_PNR_CODE);

      const doc = await restarted.readCachedDocument("trip-osaka-01", cacheId);
      expect(doc.content.equals(SYNTH_PDF_BYTES)).toBe(true);

      // Locking zeroes in-memory keys and fails closed immediately.
      restarted.lock();
      await expectSecurityError(
        () => restarted.readEncryptedRecord("trip-osaka-01", "rec-1"),
        "VAULT_LOCKED"
      );
    } finally {
      await restarted.close();
    }

      // Missing account KEK fails closed on unlock when createIfMissing=false.
    const kekKey = (await keyVault.listKeys()).find((k) => k.endsWith(".kek"));
    expect(kekKey).toBeDefined();
    if (kekKey) {
      await keyVault.deleteItem(kekKey);
    }
    const missingKeyInstance = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
    await expectSecurityError(
      () => missingKeyInstance.openAndUnlock({ createIfMissing: false }),
      "KEY_UNAVAILABLE"
    );
  });

  it("AC-OS-01/03 (concurrency): atomic key provisioning prevents data loss under concurrent first writes and parallel account init", async () => {
    const { baseDir } = createWorkspace();
    const keystorePath = path.join(baseDir, "keystore.sim.json");

    // Use two distinct KeyVault wrappers with asymmetric async delays pointing to the same file
    // so both in-process coalescing and atomic setItemIfAbsent persistence are exercised.
    const vaultA = new DelayedKeyVaultWrapper(new HostSimulatedKeyVault(keystorePath), 15, 25);
    const vaultB = new DelayedKeyVaultWrapper(new HostSimulatedKeyVault(keystorePath), 10, 5);

    const storeA = new EncryptedLocalVaultStore(baseDir, "acct-race-alpha", vaultA);
    const storeB = new EncryptedLocalVaultStore(baseDir, "acct-race-bravo", vaultB);

    let docA1CacheId = "";
    let docA2CacheId = "";
    let docB1CacheId = "";
    try {
      // 1. Parallel initialization of two accounts on an empty keystore must converge on ONE root key.
      await Promise.all([storeA.openAndUnlock(), storeB.openAndUnlock()]);

      // 2. Concurrent first writes to the same brand-new scope on storeA must converge on ONE scope DEK.
      const [, , docA1, docA2] = await Promise.all([
        storeA.putEncryptedRecord("trip-concurrent", "rec-1", "TRIP_NOTE", {
          pnr: "AB12CD",
          seq: 1,
        }),
        storeA.putEncryptedRecord("trip-concurrent", "rec-2", "TRIP_NOTE", {
          pnr: "EF34GH",
          seq: 2,
        }),
        storeA.cacheEncryptedDocument({
          scopeId: "trip-concurrent",
          documentId: "doc-race-1",
          mimeType: "application/pdf",
          originalFilename: "race-1.pdf",
          sensitivity: "PRIVATE",
          content: SYNTH_PDF_BYTES,
        }),
        storeA.cacheEncryptedDocument({
          scopeId: "trip-concurrent",
          documentId: "doc-race-2",
          mimeType: "image/png",
          originalFilename: "race-2.png",
          sensitivity: "PRIVATE",
          content: SYNTH_PNG_BYTES,
        }),
      ]);
      docA1CacheId = docA1.cacheId;
      docA2CacheId = docA2.cacheId;

      const docB1 = await storeB.cacheEncryptedDocument({
        scopeId: "trip-bravo",
        documentId: "doc-b-race",
        mimeType: "image/png",
        originalFilename: "bravo-race.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });
      docB1CacheId = docB1.cacheId;
    } finally {
      await storeA.close();
      await storeB.close();
    }

    // 3. Cold reopen with fresh instances (createIfMissing=false) must decrypt EVERY concurrent item.
    const freshVault = new HostSimulatedKeyVault(keystorePath);
    const reopenedA = new EncryptedLocalVaultStore(baseDir, "acct-race-alpha", freshVault);
    const reopenedB = new EncryptedLocalVaultStore(baseDir, "acct-race-bravo", freshVault);
    try {
      await Promise.all([
        reopenedA.openAndUnlock({ createIfMissing: false }),
        reopenedB.openAndUnlock({ createIfMissing: false }),
      ]);
      const r1 = await reopenedA.readEncryptedRecord<{ pnr: string; seq: number }>(
        "trip-concurrent",
        "rec-1"
      );
      const r2 = await reopenedA.readEncryptedRecord<{ pnr: string; seq: number }>(
        "trip-concurrent",
        "rec-2"
      );
      expect(r1).toEqual({ pnr: "AB12CD", seq: 1 });
      expect(r2).toEqual({ pnr: "EF34GH", seq: 2 });

      const c1 = await reopenedA.readCachedDocument("trip-concurrent", docA1CacheId);
      const c2 = await reopenedA.readCachedDocument("trip-concurrent", docA2CacheId);
      expect(c1.content.equals(SYNTH_PDF_BYTES)).toBe(true);
      expect(c2.content.equals(SYNTH_PNG_BYTES)).toBe(true);

      const cb1 = await reopenedB.readCachedDocument("trip-bravo", docB1CacheId);
      expect(cb1.content.equals(SYNTH_PNG_BYTES)).toBe(true);
    } finally {
      await reopenedA.close();
      await reopenedB.close();
    }

    // 4. Parallel openAndUnlock calls for the SAME account on fresh keystore converge on ONE account KEK.
    const { baseDir: sameAcctDir } = createWorkspace();
    const sameAcctKs = path.join(sameAcctDir, "keystore.sim.json");
    const sameV1 = new DelayedKeyVaultWrapper(new HostSimulatedKeyVault(sameAcctKs), 15, 20);
    const sameV2 = new DelayedKeyVaultWrapper(new HostSimulatedKeyVault(sameAcctKs), 10, 5);
    const inst1 = new EncryptedLocalVaultStore(sameAcctDir, "acct-same-race", sameV1);
    const inst2 = new EncryptedLocalVaultStore(sameAcctDir, "acct-same-race", sameV2);
    try {
      await Promise.all([inst1.openAndUnlock(), inst2.openAndUnlock()]);
      await inst1.putEncryptedRecord("trip-same", "rec-same-1", "TRIP_NOTE", { ok: true });
      await inst2.putEncryptedRecord("trip-same", "rec-same-2", "TRIP_NOTE", { ok: true });
    } finally {
      await inst1.close();
      await inst2.close();
    }

    const instVerify = new EncryptedLocalVaultStore(
      sameAcctDir,
      "acct-same-race",
      new HostSimulatedKeyVault(sameAcctKs)
    );
    try {
      await instVerify.openAndUnlock({ createIfMissing: false });
      expect(
        await instVerify.readEncryptedRecord<{ ok: boolean }>("trip-same", "rec-same-1")
      ).toEqual({ ok: true });
      expect(
        await instVerify.readEncryptedRecord<{ ok: boolean }>("trip-same", "rec-same-2")
      ).toEqual({ ok: true });
    } finally {
      await instVerify.close();
    }
  });

  it("AC-OS-04: selective scope revocation destroys scope DEK first, purges revoked blobs/rows, and preserves other scopes", async () => {
    const { baseDir, keyVault } = createWorkspace();
    const store = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
    await store.openAndUnlock();
    try {
      await store.putEncryptedRecord("trip-revoked-01", "rec-rev", "VAULT_DOC_META", {
        passportNumber: SYNTH_PASSPORT_NUMBER,
      });
      await store.putEncryptedRecord("trip-active-02", "rec-keep", "VAULT_DOC_META", {
        bookingCode: SYNTH_PNR_CODE,
      });

      const revokedDoc = await store.cacheEncryptedDocument({
        scopeId: "trip-revoked-01",
        documentId: "doc-rev-1",
        mimeType: "application/pdf",
        originalFilename: SYNTH_ORIGINAL_FILENAME,
        sensitivity: "PRIVATE",
        content: SYNTH_PDF_BYTES,
      });
      const activeDoc = await store.cacheEncryptedDocument({
        scopeId: "trip-active-02",
        documentId: "doc-keep-1",
        mimeType: "image/png",
        originalFilename: "boarding-keep.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });

      const keysBefore = await keyVault.listKeys();
      const backupCiphertext = fs.readFileSync(revokedDoc.blobPath);
      const result = await store.revokeScope("trip-revoked-01");
      expect(result.keysDestroyed).toBe(1);
      expect(result.blobsRemoved).toBe(1);

      // Revoked scope DEK is gone and blob file is unlinked (even restoring ciphertext cannot decrypt).
      const keysAfter = await keyVault.listKeys();
      expect(keysAfter.length).toBe(keysBefore.length - 1);
      expect(fs.existsSync(revokedDoc.blobPath)).toBe(false);
      expect(backupCiphertext.length).toBeGreaterThan(32);
      expect(await store.readEncryptedRecord("trip-revoked-01", "rec-rev")).toBeNull();
      await expectSecurityError(
        () => store.readCachedDocument("trip-revoked-01", revokedDoc.cacheId),
        "CACHE_ENTRY_NOT_FOUND"
      );

      // Unaffected scope remains 100% readable.
      const keptRecord = await store.readEncryptedRecord<{ bookingCode: string }>(
        "trip-active-02",
        "rec-keep"
      );
      expect(keptRecord?.bookingCode).toBe(SYNTH_PNR_CODE);
      const keptDoc = await store.readCachedDocument("trip-active-02", activeDoc.cacheId);
      expect(keptDoc.content.equals(SYNTH_PNG_BYTES)).toBe(true);
    } finally {
      await store.close();
    }
  });

  it("AC-OS-05: full logout and remote session revocation purge Account A keys/DB/cache while keeping Account B intact", async () => {
    const { baseDir, keyVault } = createWorkspace();
    const storeA = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault, 1);
    const storeB = new EncryptedLocalVaultStore(baseDir, "acct-bravo-002", keyVault, 1);

    await storeA.openAndUnlock();
    await storeB.openAndUnlock();
    try {
      await storeA.putEncryptedRecord("trip-a", "rec-a", "VAULT_DOC_META", {
        passportNumber: SYNTH_PASSPORT_NUMBER,
      });
      await storeA.cacheEncryptedDocument({
        scopeId: "trip-a",
        documentId: "doc-a-1",
        mimeType: "application/pdf",
        originalFilename: SYNTH_ORIGINAL_FILENAME,
        sensitivity: "PRIVATE",
        content: SYNTH_PDF_BYTES,
      });

      const docB = await storeB.cacheEncryptedDocument({
        scopeId: "trip-b",
        documentId: "doc-b-1",
        mimeType: "image/png",
        originalFilename: "bravo-boarding.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });

      // Remote session revocation (server bumped session epoch to 2 and marked revoked=true).
      const action = await storeA.enforceServerSessionState({ sessionEpoch: 2, revoked: true });
      expect(action).toBe("WIPED_ON_REVOCATION");

      // Account A directory, DB, WAL/SHM, cache, and all Account A keys are completely purged.
      expect(fs.existsSync(storeA.accountRoot)).toBe(false);
      const remainingKeys = await keyVault.listKeys();
      expect(remainingKeys.some((k) => k.includes(storeA.accountHash))).toBe(false);
      expect(readPendingWipeJournal(baseDir)).toEqual([]);

      // Reopening Account A without re-provisioning fails closed.
      const reopenA = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
      await expectSecurityError(
        () => reopenA.openAndUnlock({ createIfMissing: false }),
        "KEY_UNAVAILABLE"
      );

      // Account B remains intact and readable.
      const readB = await storeB.readCachedDocument("trip-b", docB.cacheId);
      expect(readB.content.equals(SYNTH_PNG_BYTES)).toBe(true);

      // Explicit logout on Account B also wipes cleanly.
      const logoutB = await storeB.wipeAccount("LOGOUT");
      expect(logoutB.keysDestroyed).toBeGreaterThanOrEqual(2);
      expect(logoutB.filesRemoved).toBeGreaterThanOrEqual(2);
      expect(fs.existsSync(storeB.accountRoot)).toBe(false);
      expect((await keyVault.listKeys()).some((k) => k.includes(storeB.accountHash))).toBe(false);
    } finally {
      await storeA.close();
      await storeB.close();
    }
  });

  it.each<CrashPoint>(["AFTER_JOURNAL", "AFTER_KEY_DESTROY", "MID_FILE_PURGE"])(
    "AC-OS-06: interrupted full-account wipe at %s fails closed before recovery and purges completely on startup recovery",
    async (crashPoint) => {
      const { baseDir, keyVault } = createWorkspace();
      const storeA = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
      const storeB = new EncryptedLocalVaultStore(baseDir, "acct-bravo-002", keyVault);

      await storeA.openAndUnlock();
      await storeB.openAndUnlock();
      const docB = await storeB.cacheEncryptedDocument({
        scopeId: "trip-b",
        documentId: "doc-b-safe",
        mimeType: "image/png",
        originalFilename: "safe.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });

      await storeA.cacheEncryptedDocument({
        scopeId: "trip-a",
        documentId: "doc-a-1",
        mimeType: "application/pdf",
        originalFilename: SYNTH_ORIGINAL_FILENAME,
        sensitivity: "PRIVATE",
        content: SYNTH_PDF_BYTES,
      });
      await storeA.cacheEncryptedDocument({
        scopeId: "trip-a",
        documentId: "doc-a-2",
        mimeType: "image/png",
        originalFilename: "ticket-2.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });

      // Trigger simulated crash during wipeAccount.
      await expect(storeA.wipeAccount("LOGOUT", { crashAt: crashPoint })).rejects.toThrow(
        SimulatedCrashError
      );

      // Pending wipe journal entry MUST be durably recorded on disk.
      const pending = readPendingWipeJournal(baseDir);
      expect(pending).toHaveLength(1);
      expect(pending[0]?.accountHash).toBe(storeA.accountHash);

      if (crashPoint === "AFTER_KEY_DESTROY" || crashPoint === "MID_FILE_PURGE") {
        // Keys were destroyed BEFORE file deletion even though residual files remain on disk.
        expect((await keyVault.listKeys()).some((k) => k.includes(storeA.accountHash))).toBe(false);
        expect(fs.existsSync(storeA.accountRoot)).toBe(true);
      }

      // Fresh instance attempting to access Account A BEFORE recovery MUST fail closed.
      const blockedReopen = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
      await expectSecurityError(
        () => blockedReopen.openAndUnlock({ createIfMissing: false }),
        "WIPE_PENDING_ACCESS_DENIED"
      );

      // Startup sweeper completes unfinished wipe cleanly and idempotently.
      const report = await recoverPendingWipes(baseDir, keyVault);
      expect(report.recoveredWipeIds).toHaveLength(1);
      expect(report.remainingPendingWipes).toBe(0);
      expect(report.filesRemoved).toBeGreaterThanOrEqual(2);
      expect(fs.existsSync(storeA.accountRoot)).toBe(false);
      expect((await keyVault.listKeys()).some((k) => k.includes(storeA.accountHash))).toBe(false);

      // Second recovery call is a clean no-op.
      const secondReport = await recoverPendingWipes(baseDir, keyVault);
      expect(secondReport.recoveredWipeIds).toEqual([]);
      expect(secondReport.remainingPendingWipes).toBe(0);

      // Account B remains unaffected throughout crash & recovery.
      const verifiedB = await storeB.readCachedDocument("trip-b", docB.cacheId);
      expect(verifiedB.content.equals(SYNTH_PNG_BYTES)).toBe(true);
      await storeB.close();
    }
  );

  it.each<CrashPoint>(["AFTER_JOURNAL", "AFTER_KEY_DESTROY", "MID_FILE_PURGE"])(
    "AC-OS-06: interrupted selective scope revocation at %s blocks revoked scope before recovery and finishes cleanup while preserving sibling scope",
    async (crashPoint) => {
      const { baseDir, keyVault } = createWorkspace();
      const store = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
      await store.openAndUnlock();

      const rev1 = await store.cacheEncryptedDocument({
        scopeId: "trip-rev",
        documentId: "doc-rev-1",
        mimeType: "application/pdf",
        originalFilename: SYNTH_ORIGINAL_FILENAME,
        sensitivity: "PRIVATE",
        content: SYNTH_PDF_BYTES,
      });
      const rev2 = await store.cacheEncryptedDocument({
        scopeId: "trip-rev",
        documentId: "doc-rev-2",
        mimeType: "image/png",
        originalFilename: "rev-2.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });
      const kept = await store.cacheEncryptedDocument({
        scopeId: "trip-keep",
        documentId: "doc-keep-1",
        mimeType: "image/png",
        originalFilename: "keep-1.png",
        sensitivity: "PRIVATE",
        content: SYNTH_PNG_BYTES,
      });

      await expect(store.revokeScope("trip-rev", { crashAt: crashPoint })).rejects.toThrow(
        SimulatedCrashError
      );

      // Before recovery, attempting to read revoked scope fails closed with WIPE_PENDING_ACCESS_DENIED.
      const restarted = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
      await restarted.openAndUnlock({ createIfMissing: false });
      await expectSecurityError(
        () => restarted.readCachedDocument("trip-rev", rev2.cacheId),
        "WIPE_PENDING_ACCESS_DENIED"
      );
      await restarted.close();

      // Startup recovery completes selective scope purge cleanly.
      const report = await recoverPendingWipes(baseDir, keyVault);
      expect(report.recoveredWipeIds).toHaveLength(1);
      expect(report.remainingPendingWipes).toBe(0);
      expect(fs.existsSync(rev1.blobPath)).toBe(false);
      expect(fs.existsSync(rev2.blobPath)).toBe(false);

      // Sibling scope stays intact and decrypts cleanly after recovery.
      const afterRecovery = new EncryptedLocalVaultStore(baseDir, "acct-alpha-001", keyVault);
      await afterRecovery.openAndUnlock({ createIfMissing: false });
      try {
        await expectSecurityError(
          () => afterRecovery.readCachedDocument("trip-rev", rev1.cacheId),
          "CACHE_ENTRY_NOT_FOUND"
        );
        const keptDoc = await afterRecovery.readCachedDocument("trip-keep", kept.cacheId);
        expect(keptDoc.content.equals(SYNTH_PNG_BYTES)).toBe(true);
      } finally {
        await afterRecovery.close();
      }
    }
  );

  it("AC-DC-05 (mobile): enforces allowlisted telemetry fields and scrubs realistic passport, PNR, filename, JWT, and signed URL secrets", () => {
    const fakeJwt = `eyJhbGciOiJSUzI1NiJ9.${crypto.randomBytes(12).toString("base64url")}.${crypto.randomBytes(12).toString("base64url")}`;
    const signedUrl =
      "https://vault.s3.amazonaws.com/v1/vault/abc123?X-Amz-Expires=60&X-Amz-Signature=super-secret-sig-value";

    const rawPayload = {
      event: "vault_download_failed",
      route: "/_spike/v1/vault/documents/{document_id}/download",
      errorCode: "FORBIDDEN",
      count: 2,
      // Non-allowlisted structured and free-text fields MUST be dropped completely.
      authorization: `Bearer ${fakeJwt}`,
      signedUrl,
      passportNumber: SYNTH_PASSPORT_NUMBER,
      bookingCode: SYNTH_PNR_CODE,
      qrPayload: SYNTH_QR_PAYLOAD,
      originalFilename: SYNTH_ORIGINAL_FILENAME,
      detail: "Passport B1234567, PNR AB12CD, file passport.pdf",
      message: `Visa #JP884422 booking ref: 7K9M2P failed fetching ${signedUrl} with Bearer ${fakeJwt}`,
      nested: {
        tokenQuery: "/object/sign/vault/key?token=ephemeral-secret-token&other=1",
        realisticSecret: "Passport B1234567",
      },
    };

    const redacted = redactMobileLogPayload(rawPayload);
    const serialized = JSON.stringify(redacted);

    // Safe allowlisted fields remain intact; free-text & sensitive fields are dropped.
    expect(redacted).toEqual({
      event: "vault_download_failed",
      route: "/_spike/v1/vault/documents/{document_id}/download",
      errorCode: "FORBIDDEN",
      count: 2,
    });
    for (const forbidden of [
      fakeJwt,
      "super-secret-sig-value",
      "ephemeral-secret-token",
      SYNTH_PASSPORT_NUMBER,
      SYNTH_PNR_CODE,
      SYNTH_QR_PAYLOAD,
      SYNTH_ORIGINAL_FILENAME,
      "B1234567",
      "AB12CD",
      "passport.pdf",
      "JP884422",
      "7K9M2P",
    ]) {
      expect(serialized).not.toContain(forbidden);
    }

    // Approved diagnostic reason codes pass; arbitrary free-text in `reason` or any other
    // allowlisted field (including `passport_number=B1234567 booking_code=AB12CD`) MUST be dropped.
    const approvedReason = redactMobileLogPayload({
      event: "vault_wipe_completed",
      reason: "REMOTE_SESSION_REVOKED",
      wipePhase: "RECOVERED",
      platform: "android",
    });
    expect(approvedReason).toEqual({
      event: "vault_wipe_completed",
      reason: "REMOTE_SESSION_REVOKED",
      wipePhase: "RECOVERED",
      platform: "android",
    });

    const smuggled = redactMobileLogPayload({
      event: "vault_error",
      route: "/_spike/v1/vault/documents/passport.pdf?token=secret-token-123",
      reason: "passport_number=B1234567 booking_code=AB12CD",
      errorCode: "Passport B1234567",
      requestId: "passport_number=B1234567",
    });
    expect(smuggled).toEqual({
      event: "vault_error",
      route: "/[REDACTED]",
    });
    expect(smuggled.reason).toBeUndefined();
    expect(JSON.stringify(smuggled)).not.toContain("B1234567");
    expect(JSON.stringify(smuggled)).not.toContain("AB12CD");
    expect(JSON.stringify(smuggled)).not.toContain("passport.pdf");
    expect(JSON.stringify(smuggled)).not.toContain("secret-token-123");

    const smuggledProseReason = redactMobileLogPayload({
      event: "vault_error",
      reason: "Passport B1234567, PNR AB12CD, file passport.pdf",
    });
    expect(smuggledProseReason).toEqual({ event: "vault_error" });

    // Direct string sanitizer also scrubs underscore-delimited key=value pairs and realistic secrets.
    const sanitizedText = sanitizeMobileLogString(
      `passport_number=B1234567 booking_code=AB12CD pnr_code=XY98Z1 qr_payload=M1DOE/JANE_EAB12CD, ` +
        `Passport C9988776, PNR CD34EF, file passport.pdf, Visa #JP884422, booking ref: 7K9M2P, ` +
        `P<VTNDOE<<JANE<<<<<<<<<<<<, C:\\Users\\Admin\\passport.pdf, ${signedUrl}, Bearer ${fakeJwt}`
    );
    for (const forbidden of [
      "B1234567",
      "AB12CD",
      "XY98Z1",
      "C9988776",
      "CD34EF",
      "passport.pdf",
      "JP884422",
      "7K9M2P",
      "M1DOE/JANE_EAB12CD",
      "P<VTNDOE<<JANE",
      "C:\\Users\\Admin",
      "super-secret-sig-value",
      fakeJwt,
    ]) {
      expect(sanitizedText).not.toContain(forbidden);
    }
  });
});
