# ADR-006: Offline Security Boundary, Key Lifecycle, and Private Document Vault Storage (`OFFSEC-01` & `DOC-00`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-03` / `v0.2 (Draft / Partial — Host Proofs & Isolated Native Harness Passed; Physical Android Device Checks Blocked)` |
| Status | **Draft / Partial (`OFFSEC-01` & `DOC-00` host proofs passed at `9ced89d` and isolated native Android closure harness built; physical-device Android Keystore, native SQLCipher, backup exclusion, and `FLAG_SECURE` checks `BLOCKED / NOT RUN` — DO NOT ACCEPT OR FINALIZE YET)** |
| Owners | Security + Mobile + Backend + Tech Lead |
| Spikes / Evidence | `OFFSEC-01` & `DOC-00` — [Spike Plan & Threat Model](../spikes/offsec-01-doc-00-plan.md), [Host Verification Evidence](../spikes/offsec-01-doc-00-evidence.md), [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md) |
| Related | [ADR-002 (Draft / Blocked)](002-mobile-native-architecture-and-local-storage.md), [ADR-003](003-postgres-rls-and-data-access.md), [ADR-004](004-sync-protocol-and-offline-engine.md), [ADR-005](005-route-time-and-money-invariants.md) |

> [!CAUTION]
> **This ADR is a working Draft / Partial decision and MUST NOT be accepted or treated as closing Gate A.** Host-runnable prototypes (`9ced89d`) and the isolated native Android closure harness (`withAndroidClosureSecurity.cjs`, `ExpoSecureStoreKeyVault`, `ExpoSqlCipherAdapter`, `ExpoEncryptedFileVault`, `closure_server_runner.py`, and `combinedEvidenceValidator.ts`) proved the cryptographic envelope design, atomic key provisioning, account isolation, atomic wipe-journal recovery, private Vault authorization, short-lived download/signed-URL controls over reused foundation storage adapters, revocation, strict enum log redaction, and native Expo config-plugin generation using synthetic data. However, **live host recheck (`2026-12-03 10:38 +07:00`) confirmed `ANDROID_SDK_MISSING`, `ADB_MISSING`, and `NO_PHYSICAL_ANDROID_DEVICE`; host tests and config-plugin compilation cannot establish real Android Keystore / iOS Keychain hardware-backed storage, native SQLCipher binary database encryption, OS backup exclusion at runtime, `FLAG_SECURE` app-switcher behavior, or physical `adb logcat` output.** Final sign-off requires completing the physical-device checks (`AC-HD-01`–`AC-HD-08`) listed in Section 5 alongside [ADR-002](002-mobile-native-architecture-and-local-storage.md).

## 1. Context, Threat Model, and Decision Drivers

TravelPartner stores high-sensitivity travel documents (passports, visas, national IDs, insurance policies, boarding passes, and booking confirmation codes) and must allow travelers to inspect cached items offline (`MOD-05`, `NFR-09`, `NFR-10`, `NFR-11`, `NFR-32`, `AC-NFR-10`). The architecture must address eight threat classes (`TM-01`–`TM-08` in [offsec-01-doc-00-plan.md](../spikes/offsec-01-doc-00-plan.md)):

1. **Account/session takeover and remote logout (`TM-01`, `AC-NFR-10`)**: Revoking a session must immediately block backend access and instruct clients to cryptographically erase and purge local account caches.
2. **Cross-account IDOR across documents and storage keys (`TM-02`, `AC-05.8`)**: Ownership must derive exclusively from verified JWT principals through a deny-by-default authorizer wrapped around foundation `AuthorizedStorageService`, with zero existence or object-key oracle.
3. **Device loss and plaintext disk extraction (`TM-03`, `NFR-11`)**: Local SQLite records and cached Vault files must never store synthetic/real PII or raw document bytes in plaintext on disk, and platform keystores must store only small key material.
4. **Stale cache and crash mid-cleanup (`TM-04`, `NFR-09`)**: Logout or revocation interrupted by OS termination or power loss must fail closed on restart and finish wiping residual files automatically.
5. **Signed URL replay or intermediary caching (`TM-05`)**: Download access must be short-lived, non-cacheable by proxies/browsers, and immediately revocable for high-sensitivity documents.
6. **Sensitive-data log and error leakage (`TM-06`, `NFR-32`)**: Bearer JWTs, signed URL query tokens, grant tokens, passport numbers, PNRs, QR payloads, and original filenames must never appear in structured JSON logs, HTTP error payloads, or `repr()` output.
7. **Cross-account/cross-scope blob transplantation and path traversal (`TM-07`)**: Encrypted blobs must be bound via authenticated associated data (`AAD`) to account, scope, cache ID, key epoch, and SHA-256 digest; backend local storage must enforce opaque keys and symlink/junction containment.
8. **Oversized or MIME-spoofed uploads (`TM-08`, `AC-05.3`, `BR-05.10`)**: Uploads must enforce the `10 MB` cap, allowlisted MIME + magic-byte checks, SHA-256 verification, and honest scan state reporting (`ACCEPTED_UNSCANNED` until `DOC-01`).

## 2. Options Considered

| Decision Area | Options Considered | Selected Direction |
| --- | --- | --- |
| **Local key hierarchy & Vault cache** | **A.** Single device key shared across all accounts/trips.<br>**B.** Store entire documents inside `expo-secure-store`.<br>**C.** Three-tier key hierarchy (`device_root_key -> account_kek -> scope_dek(key_epoch)`) in `KeyVaultPort` (`<= 512` B entries) + `AES-256-GCM` with `AAD` for `.enc` blobs + native SQLCipher for the SQLite DB on physical devices. | **Option C** — Enables instant cryptographic erasure per scope or per account before file unlinking, keeps keystore entries tiny, prevents cross-account/cross-scope ciphertext swaps, and pairs with native SQLCipher on hardware. |
| **Private document download delivery** | **A.** Direct public or long-lived signed URLs for all categories.<br>**B.** Proxy-stream every file through FastAPI even on cloud object storage.<br>**C.** **Hybrid policy**: High-sensitivity documents (`PASSPORT`, `VISA`, `ID_CARD`, `INSURANCE`) and `LocalObjectStorage` use revocable epoch-bound authorized API streaming (`TTL <= 60s`); non-high-sensitivity documents on `SupabaseObjectStorage` / `S3ObjectStorage` may use short-TTL signed read URLs (`1..300s`, default `60s`) via `AuthorizedStorageService`. | **Option C** — Guarantees immediate revocation for identity/passport documents (unexpired stream grants fail immediately on document or session epoch bump) while keeping lower-sensitivity media offloadable on cloud object storage. |
| **R1 feasibility malware scan state** | **A.** Mark MIME-validated uploads `SAFE` without an antivirus engine.<br>**B.** Block all uploads until a dedicated ClamAV/managed AV pipeline is provisioned.<br>**C.** Mark validated uploads explicitly `ACCEPTED_UNSCANNED` (`<= 10 MB`, allowlisted MIME + magic bytes, `nosniff`, opaque `attachment` disposition) and defer full AV scanning + 150 MB trip quota + resumable uploads to `DOC-01`. | **Option C** — Preserves honesty (never falsely claiming `SAFE`), mitigates browser sniffing/execution via strict headers, and keeps Sprint 0 free of cloud provisioning. |

## 3. Architectural Decisions (Host-Verified; Pending Physical-Device Closure)

### 3.1 Three-Tier Local Key Hierarchy & Account Isolation (`OFFSEC-01`)
- Platform key storage (`KeyVaultPort`, mapped to `expo-secure-store` on Android/iOS) stores **only small key material** (`<= 512` bytes per entry; never raw documents or SQLite files) and MUST provision keys atomically (`setItemIfAbsent` + in-flight single-flight coalescing across all three key levels) so concurrent first writes or parallel account initialization never overwrite an existing persisted key:
  - `device_root_key` (256-bit random key)
  - `account_kek` per account, wrapped with `device_root_key` via `AES-256-GCM` (`AAD = wrap-kek|v1|<accountId>`)
  - `scope_dek(accountId, scopeId, keyEpoch)` per trip/vault scope epoch, wrapped with `account_kek` via `AES-256-GCM` (`AAD = wrap-dek|v1|<accountId>|<scopeId>|<keyEpoch>`)
- Each account uses an isolated filesystem namespace (`accounts/acct_<sha256[:16]>/`) containing its own database (`vault_meta.db`), opaque encrypted cache blobs (`cache/<32-hex>.enc`), and atomic staging directory (`tmp/`).
- Every cached document blob is encrypted with `AES-256-GCM` (`[1B version][12B random IV][16B authTag][ciphertext]`) with `AAD = vault-blob|v1|<accountId>|<scopeId>|<cacheId>|<keyEpoch>|<sha256>` and written atomically via `tmp/*.part` + `fsync` + `rename`.
- Locking or closing the store zeroizes in-memory key buffers and fails closed (`VAULT_LOCKED`); missing keys fail closed (`KEY_UNAVAILABLE`). On physical devices, the SQLite database file itself must additionally use native SQLCipher full-file encryption so even SQLite headers and table DDL are unreadable at rest.

### 3.2 Atomic Wipe Journal & Cryptographic-Erasure-First Cleanup (`OFFSEC-01`)
- Every selective scope revocation, explicit logout, and remote session revocation (`AC-NFR-10`) executes a strict four-step sequence:
  1. Atomically record an entry in `pending_wipe_journal.json` (`phase = JOURNALED`).
  2. **Destroy keys first** in `KeyVaultPort` (`scope_dek` for selective revocation; `account_kek` + all `scope_dek`s for account wipe), zeroize in-memory buffers, and persist `phase = KEYS_DESTROYED`. Residual ciphertexts become immediately undecryptable even if the process dies before file deletion.
  3. Purge matching SQLite rows / close DB and delete `.enc` blobs, `vault_meta.db`, `-wal`, `-shm`, and `tmp/` files.
  4. Atomically remove the completed entry from `pending_wipe_journal.json`.
- Any read/open attempt while a matching journal entry exists fails closed with `WIPE_PENDING_ACCESS_DENIED`. On every app launch, `recoverPendingWipes()` runs idempotently to finish any wipe interrupted at `AFTER_JOURNAL`, `AFTER_KEY_DESTROY`, or `MID_FILE_PURGE`.

### 3.3 Private Vault Authorization & Foundation Storage Adapter Reuse (`DOC-00`)
- All document storage operations MUST pass through foundation `AuthorizedStorageService` backed by a deny-by-default `Authorizer` (`VaultObjectAuthorizer` pattern) and verified JWT `Principal` (`JwksTokenVerifier` / `get_current_principal`):
  - Caller identity is strictly `derive_actor_key(principal)`; client-supplied owner headers or body fields are ignored.
  - Unauthorized cross-account requests and unknown document IDs return identical generic `403 FORBIDDEN` Problem Details responses (no existence or object-key oracle).
  - High-sensitivity categories (`PASSPORT`, `VISA`, `ID_CARD`, `INSURANCE`) default server-side to `PRIVATE` (`BR-05.2`); unconfirmed `TRIP_SHARED` requests fail closed (`422`).
  - Uploads enforce `<= 10_000_000` bytes (`AC-05.3`), allowlisted MIME types (`application/pdf`, `image/jpeg`, `image/png`) verified against binary magic bytes (`BR-05.10`), server-verified SHA-256 digests, opaque non-PII storage keys (`v1/vault/<32-hex>`), and explicit `ACCEPTED_UNSCANNED` status.
- Storage provider portability is preserved through existing foundation adapters: `LocalObjectStorage` (local dev, `supports_signed_urls=False`, symlink/junction containment), `SupabaseObjectStorage` (`x-upsert: false`, `1..300s` signed URLs), and `S3ObjectStorage` (`IfNoneMatch: *`, `SSE=AES256/aws:kms`, `1..300s` presigned URLs).

### 3.4 Short-Lived Download Access, Immediate Revocation, and Log Redaction (`DOC-00`)
- **Revocable Authorized Streaming (High-Sensitivity & Local Storage)**: High-sensitivity documents (`PASSPORT`, `VISA`, `ID_CARD`, `INSURANCE`) and `LocalObjectStorage` forbid unrevocable direct provider signed URLs and require a short-lived HMAC-signed stream grant (`TTL <= 60s`) bound to `(document_id, owner_account_id, doc.access_epoch, session_epoch, exp)` passed in header `X-Vault-Grant` (never URL query strings). Every streamed download sets:
  - `Cache-Control: private, no-store, max-age=0`
  - `Pragma: no-cache`
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: no-referrer`
  - `Content-Disposition: attachment; filename="document.bin"` (opaque; never echoes original filename)
  - `X-Content-SHA256: <verified_sha256>`
- **Immediate Revocation**: Revoking a document increments `access_epoch` (and optionally deletes the backing object via `AuthorizedStorageService.delete`); revoking sessions increments `session_epoch` and invalidates all active and previously unseen pre-revocation tokens for that account. Both immediately invalidate even unexpired download grants (`403`) without affecting other accounts.
- **Log Redaction**: Backend logs MUST emit exclusively through foundation `JsonLogFormatter` (`ALLOWED_LOG_FIELDS`) + `sanitize_log_text` using route templates (never raw object keys, original filenames, JWTs, signed URLs, or document content). `SignedAccessUrl` omits the URL from `repr()`. Mobile diagnostics MUST enforce strict allowlisted fields and closed enum/grammar validators (`ALLOWED_MOBILE_LOG_FIELDS` + `ALLOWED_MOBILE_DIAGNOSTIC_REASONS` via `redactMobileLogPayload`, dropping unstructured free-text fields and non-enum `reason` values by default) paired with pattern scrubbing (`sanitizeMobileLogString`) for Bearer tokens, JWTs, signed URLs, realistic passport/visa/PNR/QR/MRZ identifiers, and document filenames/paths.

## 4. Accepted Limitations and Explicit Security Boundaries

1. **Host simulation vs. real hardware**: Host verification at `90c1ec1` used `HostSimulatedKeyVault` (`isHardwareBacked = false`), application-layer AEAD over standard SQLite 3, `httpx.MockTransport` for `SupabaseObjectStorage`, and an in-memory boto3 stub for `S3ObjectStorage`. These prove protocol/cryptographic logic and adapter contracts, **not** hardware TEE/Keystore security, native SQLCipher binary encryption, OS backup exclusion, or live cloud IAM/bucket policies.
2. **Lost/stolen rooted or jailbroken devices**: On a rooted/jailbroken device or a device compromised while unlocked, an attacker with privileged OS memory/debugger access can inspect decrypted plaintext in RAM. Platform keystores and SQLCipher protect data at rest on non-compromised devices, not against runtime root compromise.
3. **Offline revocation window**: An offline device cannot receive a remote logout or document-revocation signal until it regains connectivity and communicates with the backend. Upon reconnect, epoch mismatch immediately fails closed (`403`) and triggers local cryptographic erasure + purge.
4. **Screenshots, screen capture, and user-initiated export**: Android `FLAG_SECURE` / iOS app-switcher blur mitigates incidental thumbnail leaks, but cannot stop external camera capture or copies exported outside TravelPartner by an authenticated user.
5. **Unscanned uploads in R1 feasibility (`ACCEPTED_UNSCANNED`)**: Without a malware-scanning service in Sprint 0, uploaded files carry `ACCEPTED_UNSCANNED` rather than `SAFE`. Strict MIME/magic-byte validation, `nosniff`, and opaque `attachment` disposition contain parser/rendering risk until `DOC-01` introduces the production upload/scanning pipeline before `R1.3`.

## 5. Remaining Checks Required Before Finalizing `ADR-006`

`ADR-006` may transition from **Draft / Partial** to **Accepted** only after every item below passes with reproducible device evidence validated through `validateCombinedAndroidClosureEvidence()` (tracked in [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md) and [ARCH-01 Physical Android Closure Plan](../spikes/arch-01-physical-device-plan.md)):

- [ ] **Android Keystore / StrongBox (`AC-HD-01`, and later iOS Keychain)**: Verify `ExpoSecureStoreKeyVault` (`expo-secure-store`, `WHEN_UNLOCKED_THIS_DEVICE_ONLY`) stores wrapped root/account/DB keys in hardware-backed storage across `am force-stop` and cold reboot on physical hardware.
- [ ] **Native SQLCipher encryption (`AC-HD-02`)**: Build native development APK with `withAndroidClosureSecurity.cjs` (`expo.sqlite.useSQLCipher=true`), inspect pulled `SQLite/tp_acct_*.db` and `-wal` files via `adb run-as`, confirm binary header is not plaintext `"SQLite format 3"` and raw string scans find `0` synthetic secrets.
- [ ] **Encrypted `.enc` cache, account isolation, and OS-kill wipe recovery (`AC-HD-03`, `AC-HD-04`)**: Verify `ExpoEncryptedFileVault` `.enc` blobs contain `0` raw PDF/PNG/PII bytes, multi-account isolation holds on device, and `recoverPendingWipes()` purges `.enc` blobs and `SQLite/tp_acct_*.db*` after real `adb shell am force-stop` on physical flash storage.
- [ ] **OS backup exclusion & network policy (`AC-HD-05`)**: Verify built APK manifest enforces `android:allowBackup="false"`, `tp_backup_rules.xml`, `tp_data_extraction_rules.xml` (excluding cloud backup and device transfer), and no global `usesCleartextTraffic="true"` (and iOS `NSURLIsExcludedFromBackupKey` when iOS device pass runs).
- [ ] **App-switcher privacy (`AC-HD-06`)**: Verify `MainActivity` `FLAG_SECURE` suppresses OS task-switcher thumbnails on physical Android.
- [ ] **Live `DOC-00` flow & `adb logcat` zero-leak audit (`AC-HD-07`, `AC-HD-08`)**: Run live synthetic Vault upload, cross-account IDOR `403`, short-lived `X-Vault-Grant` download, encrypted cache, and immediate revocation against `closure_server_runner.py`, and confirm `adb logcat -d` plus server JSON logs record `0` JWTs, signed URLs, grant tokens, passport numbers, PNRs, QR payloads, or filenames.
- [ ] **Gate A & pre-`R1.3` dependencies**: Complete `ARCH-01` physical Android closure ([ADR-002](002-mobile-native-architecture-and-local-storage.md)) to close Gate A; complete `DOC-01` (resumable uploads, 150 MB per-trip quota, live bucket IAM/ACL verification, and malware scanning decision) prior to `R1.3` Vault implementation.

## 6. Consequences and Rollback Path

- **Consequences**: Production `R1.0`–`R1.3` mobile storage (`apps/mobile/src/platform/database/sqlite.ts` and `SecureTokenStore`) and backend Vault modules inherit a verified, fail-closed key hierarchy, wipe-journal state machine, and `AuthorizedStorageService` authorization contract with zero throwaway production code or lockfile churn in Sprint 0.
- **Rollback path**: Because `OFFSEC-01` and `DOC-00` remain isolated under `apps/mobile/tests/spike_offsec_doc_00/` and `backend/tests/unit/spike_offsec_doc_00/`, switching native SQLCipher packages, adjusting signed-URL vs. streaming categories, or migrating between `LocalObjectStorage`, `SupabaseObjectStorage`, and `S3ObjectStorage` requires zero schema migrations or breaking OpenAPI contract changes.
