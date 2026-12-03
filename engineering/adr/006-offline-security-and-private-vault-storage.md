# ADR-006: Offline Security Boundary, Key Lifecycle, and Private Document Vault Storage (`OFFSEC-01` & `DOC-00`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-03` / `v0.3 (Proposed — All 8 Physical Android Hardware Security Checks Passed; Pending Technical Review)` |
| Status | **Proposed / Ready for Technical Review (`OFFSEC-01` & `DOC-00` host proofs passed at `9ced89d` / `b8659f7`, AND all 8 physical Android hardware checks `AC-HD-01`–`AC-HD-08` PASSED on Xiaomi Redmi Note 13 Pro+ 5G Android 16 / API 36; pending review sign-off before declaring `GATE-A-PASSED`)** |
| Owners | Security + Mobile + Backend + Tech Lead |
| Spikes / Evidence | `OFFSEC-01` & `DOC-00` — [Spike Plan & Threat Model](../spikes/offsec-01-doc-00-plan.md), [Host Verification Evidence](../spikes/offsec-01-doc-00-evidence.md), [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md) |
| Related | [ADR-002 (Draft / Blocked)](002-mobile-native-architecture-and-local-storage.md), [ADR-003](003-postgres-rls-and-data-access.md), [ADR-004](004-sync-protocol-and-offline-engine.md), [ADR-005](005-route-time-and-money-invariants.md) |

> [!IMPORTANT]
> **Physical Android Hardware Security Checks Passed (`2026-12-03`, Xiaomi Redmi Note 13 Pro+ 5G, Android `16` / `API 36`, `WIRELESS_ADB`) — Pending Technical Review**: All 8 physical-device security criteria (`AC-HD-01`–`AC-HD-08`) passed on real hardware with APK SHA-256 `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4` (KeyMint 2.0 hardware TEE `TRUSTED_ENVIRONMENT` verified via `KeyInfo`, native SQLCipher `4.6.0 community` with non-plaintext DB header `b1 5a b1 09 ...` and `0` plaintext leaks, encrypted `.enc` blobs with `0` leaks, multi-account isolation & `am force-stop` wipe recovery, `allowBackup="false"` + `data_extraction_rules`, `FLAG_SECURE` app-switcher blanking + screenshot blocking, live `DOC-00` Vault round-trip, and `0` leaks across `1,714` app-scoped `adb logcat` lines and `33` server JSON log lines). Final Gate A sign-off remains pending technical review alongside [ADR-002](002-mobile-native-architecture-and-local-storage.md) (where `AC-AD-08` accessibility remains open).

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

1. **Hardware TEE vs. StrongBox & Cloud Provider Mocks**: Physical Android verification on the Redmi Note 13 Pro+ 5G (`Android 16 / API 36`) confirmed hardware-backed KeyMint 2.0 TEE (`TRUSTED_ENVIRONMENT`, `isInsideSecureHardware=true`, `hasStrongBoxFeature=false`), native SQLCipher `4.6.0 community`, OS backup exclusion, and `FLAG_SECURE` on real hardware. Cloud storage adapters (`SupabaseObjectStorage` via `httpx.MockTransport` and `S3ObjectStorage` via boto3 stub) remain contract-tested on host only until `DOC-01` provisions live cloud buckets/IAM; iOS hardware Keychain/backup verification remains deferred to macOS/iOS hardware.
2. **Lost/stolen rooted or jailbroken devices**: On a rooted/jailbroken device or a device compromised while unlocked, an attacker with privileged OS memory/debugger access can inspect decrypted plaintext in RAM. Platform keystores and SQLCipher protect data at rest on non-compromised devices, not against runtime root compromise.
3. **Offline revocation window**: An offline device cannot receive a remote logout or document-revocation signal until it regains connectivity and communicates with the backend. Upon reconnect, epoch mismatch immediately fails closed (`403`) and triggers local cryptographic erasure + purge.
4. **Screenshots, screen capture, and user-initiated export**: Android `FLAG_SECURE` / iOS app-switcher blur mitigates incidental thumbnail leaks, but cannot stop external camera capture or copies exported outside TravelPartner by an authenticated user.
5. **Unscanned uploads in R1 feasibility (`ACCEPTED_UNSCANNED`)**: Without a malware-scanning service in Sprint 0, uploaded files carry `ACCEPTED_UNSCANNED` rather than `SAFE`. Strict MIME/magic-byte validation, `nosniff`, and opaque `attachment` disposition contain parser/rendering risk until `DOC-01` introduces the production upload/scanning pipeline before `R1.3`.

## 5. Physical Android Verification Status & Remaining Dependencies

All 8 physical Android hardware checks (`AC-HD-01`–`AC-HD-08`) passed on the **Xiaomi Redmi Note 13 Pro+ 5G** (`Android 16 / API 36`, `WIRELESS_ADB`, APK SHA-256 `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4`, full evidence in [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md)):

- [x] **Android Hardware Keystore (`AC-HD-01`)**: Verified KeyMint 2.0 TEE (`TRUSTED_ENVIRONMENT`, `isInsideSecureHardware=true`, `hasStrongBoxFeature=false`) via `KeyInfo.getSecurityLevel()` for BOTH the `AndroidKeyStore` probe key (surviving `am force-stop`) and `expo-secure-store`'s real backing key (`secureStoreKeyAliasCount=1`). *(iOS Keychain deferred to macOS/iOS hardware.)*
- [x] **Native SQLCipher encryption (`AC-HD-02`)**: Verified compiled `lib/arm64-v8a/libexpo-sqlite.so`, `PRAGMA cipher_version = "4.6.0 community"`, `integrity_check = "ok"`, raw 16-byte DB header `b1 5a b1 09 36 29 8d 17 b5 a3 80 95 12 f1 7e 13` (not plaintext `"SQLite format 3"`), and `0` synthetic plaintext leaks across `.db` files via `adb run-as`.
- [x] **Encrypted `.enc` cache, account isolation, logout/revocation, and OS-kill wipe recovery (`AC-HD-03`, `AC-HD-04`)**: Verified `0` plaintext leaks in `.enc` blobs, distinct per-account directories, cross-account transplant rejection (`DECRYPTION_OR_INTEGRITY_FAILED`), automatic `recoverPendingWipes()` after real `am force-stop` purging Account B's DB and directory while preserving Account A, and remote session revocation (`POST /_spike/v1/vault/sessions/revoke-all` `200`, post-revoke sync `403`, post-revoke Vault `403`) wiping `4` Account A keys, Keystore token, SQLCipher DB, and Vault dir (`files/SQLite=[]`, `files/tp_vault/accounts=[]`).
- [x] **OS backup exclusion & network policy (`AC-HD-05`)**: Verified in both built APK `aapt2 dump xmltree` and live Android 16 `dumpsys package` (`allowBackup=false`, `@xml/tp_backup_rules`, `@xml/tp_data_extraction_rules`, `@xml/tp_debug_network_security_config`, zero global `usesCleartextTraffic`). *(iOS `NSURLIsExcludedFromBackupKey` deferred to iOS pass.)*
- [x] **App-switcher privacy (`AC-HD-06`)**: Verified `MainActivity` `FLAG_SECURE` both programmatically (`flagSecureEnabledOnWindow=true`) and visually on the Redmi Note 13 Pro+ 5G (Recent Apps blanked after ~1s; screenshots blocked).
- [x] **Live `DOC-00` flow & zero-leak audit (`AC-HD-07`, `AC-HD-08`)**: Verified synthetic passport upload (`201`, `X-Original-Filename: passport.pdf`), cross-account IDOR `403`, short-lived `X-Vault-Grant` download (`200`), encrypted `.enc` cache parity, immediate revocation (`200`) + unexpired grant replay `403`, local cache cleanup, and `0` secret leaks across `1,714` app-scoped `adb logcat --uid=10429` lines, full logcat, and `33` structured backend JSON log lines.
- [ ] **Technical review & pre-`R1.3` dependencies**: Technical review sign-off on `ADR-006` and [ADR-002](002-mobile-native-architecture-and-local-storage.md) (including disposition of open `AC-AD-08` accessibility items) prior to declaring Gate A passed; `DOC-01` (resumable uploads, 150 MB per-trip quota, live cloud bucket IAM/ACLs, malware scanning) prior to `R1.3`.

## 6. Consequences and Rollback Path

- **Consequences**: Production `R1.0`–`R1.3` mobile storage (`apps/mobile/src/platform/database/sqlite.ts` and `SecureTokenStore`) and backend Vault modules inherit a verified, fail-closed key hierarchy, wipe-journal state machine, and `AuthorizedStorageService` authorization contract with zero throwaway production code or lockfile churn in Sprint 0.
- **Rollback path**: Because `OFFSEC-01` and `DOC-00` remain isolated under `apps/mobile/tests/spike_offsec_doc_00/` and `backend/tests/unit/spike_offsec_doc_00/`, switching native SQLCipher packages, adjusting signed-URL vs. streaming categories, or migrating between `LocalObjectStorage`, `SupabaseObjectStorage`, and `S3ObjectStorage` requires zero schema migrations or breaking OpenAPI contract changes.
