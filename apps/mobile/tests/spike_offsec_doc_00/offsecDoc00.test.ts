import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  type CrashPoint,
  EncryptedLocalVaultStore,
  HostSimulatedKeyVault,
  OfflineSecurityError,
  SimulatedCrashError,
  readPendingWipeJournal,
  recoverPendingWipes,
  redactMobileLogPayload,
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

  it("AC-DC-05 (mobile): redacts Bearer JWTs, signed URLs, passport numbers, PNRs, QR payloads, and filenames from mobile logs", () => {
    const fakeJwt = `eyJhbGciOiJSUzI1NiJ9.${crypto.randomBytes(12).toString("base64url")}.${crypto.randomBytes(12).toString("base64url")}`;
    const signedUrl =
      "https://vault.s3.amazonaws.com/v1/vault/abc123?X-Amz-Expires=60&X-Amz-Signature=super-secret-sig-value";

    const rawPayload = {
      event: "vault_download_failed",
      route: "/_spike/v1/vault/documents/{document_id}/download",
      authorization: `Bearer ${fakeJwt}`,
      signedUrl,
      passportNumber: SYNTH_PASSPORT_NUMBER,
      bookingCode: SYNTH_PNR_CODE,
      qrPayload: SYNTH_QR_PAYLOAD,
      originalFilename: SYNTH_ORIGINAL_FILENAME,
      detail: `Failed fetching ${signedUrl} with Bearer ${fakeJwt} for ${SYNTH_PASSPORT_NUMBER} (${SYNTH_PNR_CODE} / ${SYNTH_QR_PAYLOAD})`,
      nested: {
        tokenQuery: "/object/sign/vault/key?token=ephemeral-secret-token&other=1",
        safeCount: 2,
      },
    };

    const redacted = redactMobileLogPayload(rawPayload);
    const serialized = JSON.stringify(redacted);

    expect(serialized).not.toContain(fakeJwt);
    expect(serialized).not.toContain("super-secret-sig-value");
    expect(serialized).not.toContain("ephemeral-secret-token");
    expect(serialized).not.toContain(SYNTH_PASSPORT_NUMBER);
    expect(serialized).not.toContain(SYNTH_PNR_CODE);
    expect(serialized).not.toContain(SYNTH_QR_PAYLOAD);
    expect(serialized).not.toContain(SYNTH_ORIGINAL_FILENAME);
    expect(redacted.event).toBe("vault_download_failed");
    expect((redacted.nested as { safeCount: number }).safeCount).toBe(2);
  });
});
