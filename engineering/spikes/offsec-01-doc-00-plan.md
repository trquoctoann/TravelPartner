# Sprint 0 Spike Plan: `OFFSEC-01` and `DOC-00` (Host-Runnable Portions)

| Attribute | Value |
| --- | --- |
| Sprint / Gate | Sprint 0 — Gate A Technical Discovery (Max WIP: 2) |
| Active Spikes | `OFFSEC-01` (P0 / Gate A, timebox 1.0 day — host-runnable portions) & `DOC-00` (P0 / Gate A feasibility, timebox 0.5 day — host-runnable portions) |
| Baselines Accepted Locally | `BASE-READY` (`a384cc6`), `AUTH-01` + `DATA-01` (`bdd1e3d`, [ADR-003](../adr/003-postgres-rls-and-data-access.md)), `SYNC-01` (`383c111`, [ADR-004](../adr/004-sync-protocol-and-offline-engine.md)), `ROUTE-01` + `TIME-01` + `MONEY-01` (`009280f` / `7e1fbe5` / `8cfd08d`, [ADR-005](../adr/005-route-time-and-money-invariants.md)); `ARCH-01` host layer done (`383c111`) and physical-device closure plan ready ([plan](arch-01-physical-device-plan.md), [ADR-002 Draft/Blocked](../adr/002-mobile-native-architecture-and-local-storage.md)) |
| Target ADR | Working **Draft / Partial** `engineering/adr/006-offline-security-and-private-vault-storage.md` (`ADR-006` cannot be finalized or accepted until physical-device Android Keystore, native SQLCipher, and OS backup checks pass) |
| Out of Scope | Physical Android/iOS hardware checks (Android Keystore / iOS Keychain hardware backing, native SQLCipher binary encryption, `android:allowBackup="false"` / `data_extraction_rules.xml` / iOS backup exclusion, `FLAG_SECURE` app-switcher privacy), live cloud provisioning (Supabase / AWS S3 live buckets), `DOC-01` resumable upload / 150 MB trip quota / antivirus scanning pipeline, production `R1.0`–`R1.3` features, production `backend/src/` / `migrations/` / `contracts/openapi.json` / `apps/mobile/src/` / lockfile changes, declaring `GATE-A-PASSED` |

> [!CAUTION]
> **Strict Honesty Rule**: Host tests run AEAD (`AES-256-GCM`) cryptographic primitives, an in-process simulated keystore port (`HostSimulatedKeyVault`), real on-disk SQLite 3, and existing backend storage adapters with synthetic data. **Host tests cannot establish Android Keystore / iOS Keychain hardware-backed key storage, native SQLCipher binary encryption, or OS backup exclusion behavior.** Every hardware-dependent check is explicitly itemized in Section 3 and kept `BLOCKED / NOT RUN PENDING PHYSICAL DEVICE`.

## 1. R1 Security Threat Model (`OFFSEC-01` & `DOC-00`)

All prototype tests use strictly synthetic data (`SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, `SYNTH-QR-BOARDING-001`, minimal synthetic `%PDF-1.4` and PNG byte fixtures).

| Threat ID | Threat Scenario | Primary Assets at Risk | Mitigations Verified in Host Prototypes | Residual Limitations / Hardware Gate |
| --- | --- | --- | --- | --- |
| `TM-01` | **Account / session takeover & remote device logout (`AC-NFR-10`)** | Access/refresh tokens, offline trip & Vault cache | Session epoch tracking on server + client; remote logout invalidates session epoch, rejects further downloads/sync (`403`), destroys local account KEK + scope DEKs, and purges local DB & encrypted cache. | An offline device cannot receive revocation until its next network sync; communicates revocation window honestly. |
| `TM-02` | **Cross-account IDOR across documents, versions, and storage keys (`AC-05.8`, `NFR-10`)** | Private passports, visas, tickets, booking codes | Deny-by-default `Authorizer` wired into foundation `AuthorizedStorageService`; ownership derived strictly from verified JWT `Principal` (never client-supplied owner/role headers); opaque UUID-hex object keys containing zero PII; generic `403` errors without existence/key leakage. | Production PostgreSQL RLS (`ADR-003`) adds DB-layer defense-in-depth in `R1.3`. |
| `TM-03` | **Lost, stolen, or rooted/jailbroken device & plaintext disk extraction (`NFR-11`)** | Cached Vault documents, SQLite rows, WAL/temp files | Three-tier envelope key hierarchy (`device_root_key -> account_kek -> scope_dek(key_epoch)`), `AES-256-GCM` with authenticated associated data (`AAD`) binding `account_id \| scope_id \| cache_id \| key_epoch \| sha256`, zero plaintext substrings in SQLite/WAL/cache blobs on disk, atomic staging writes. | **Physical hardware required**: real Android Keystore/TEE, native SQLCipher, OS backup exclusion (`allowBackup="false"` / `NSURLIsExcludedFromBackupKey`), and rooted/jailbroken devices or OS screenshots/exports remain an accepted physical-device boundary documented in `ADR-006`. |
| `TM-04` | **Stale offline cache & interrupted cleanup / crash mid-wipe (`NFR-09`, `AC-NFR-10`)** | Previously downloaded Vault files & DB rows after logout or revocation | Durable atomic `pending_wipe_journal.json` written **before** key erasure/unlinking; cryptographic key erasure runs **before** file deletion (making residual ciphertexts immediately undecryptable); startup `recoverPendingWipes()` blocks reads fail-closed (`WIPE_PENDING_ACCESS_DENIED`) and completes deletion of leftover `.enc`/DB/WAL/SHM/temp files after crash at any phase. | Real OS `SIGKILL`/battery-loss behavior on physical Android flash storage requires on-device verification. |
| `TM-05` | **Signed URL leakage, replay, or intermediary caching** | Private document download URLs & short-lived access grants | Short-lived download access (`TTL <= 60s` default, hard cap `<= 300s`); `SignedAccessUrl` excludes URL from `repr()`; HTTP responses enforce `Cache-Control: private, no-store, max-age=0`, `Pragma: no-cache`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and opaque `Content-Disposition`; high-sensitivity documents (Passport/Visa/ID/Insurance) and `LocalObjectStorage` use authorized API streaming with epoch-checked grants so revocation invalidates even unexpired grants immediately. | Cloud provider signed-URL enforcement (`SupabaseObjectStorage` / `S3ObjectStorage`) verified via contract stubs locally; live cloud buckets remain outside Gate A. |
| `TM-06` | **Sensitive-data leakage in logs, errors, or analytics (`NFR-11`, `NFR-32`)** | Bearer JWTs, signed URL query tokens, passport numbers, PNR booking codes, QR payloads, original filenames | Server logs strictly pass through foundation `JsonLogFormatter` (`ALLOWED_LOG_FIELDS` allowlist) + `sanitize_log_text`; mobile diagnostics pass through `redactMobileLogPayload`; route templates never embed document secrets or filenames; automated tests assert `0` leaks across all emitted JSON logs and error payloads. | Physical Android `adb logcat`, crash-reporter breadcrumbs, and lock-screen notification payloads require physical-device validation. |
| `TM-07` | **Cross-account / cross-scope ciphertext transplantation & path traversal** | Multi-account shared device isolation | Distinct per-account directories, distinct account KEKs & scope DEKs, AEAD `AAD` binding preventing blob swaps across accounts/scopes/epochs, and foundation `LocalObjectStorage` symlink/junction containment + opaque key validation. | Verified on host; re-verified under native Android app sandbox in device pass. |
| `TM-08` | **Oversized (`> 10 MB`) or MIME-spoofed uploads (`AC-05.3`, `BR-05.10`)** | Storage quota integrity & parser safety | Fail-closed `<= 10 MB` cap, allowlisted MIME types (`application/pdf`, `image/jpeg`, `image/png`) verified against file magic bytes + SHA-256 checksum, and explicit `ACCEPTED_UNSCANNED` status (never falsely claiming `SAFE` without malware scanning). | Full resumable upload, 150 MB per-trip quota reservation, and antivirus scanner decision belong to `DOC-01` (pre-`R1.3`). |

## 2. Dependencies & Reused Foundation Adapters

Zero new Python or npm dependencies are added (`backend/uv.lock` and `apps/mobile/pnpm-lock.yaml` remain untouched):

- **Backend reused foundation components**:
  - `AuthorizedStorageService` (`backend/src/travel_partner/platform/storage/service.py`)
  - `LocalObjectStorage` (`backend/src/travel_partner/platform/storage/local.py`)
  - `SupabaseObjectStorage` (`backend/src/travel_partner/platform/storage/supabase.py`, tested over `httpx.MockTransport`)
  - `S3ObjectStorage` (`backend/src/travel_partner/platform/storage/s3.py`, tested over an in-memory boto3 stub client)
  - `InMemoryLogicalKeyRegistry`, `ObjectLocator`, `SignedAccessUrl`, `StorageProviderKind` (`backend/src/travel_partner/core/storage.py`)
  - `create_app`, `JwksTokenVerifier`, `Principal`, `Authorizer`, `require_authorized` (`travel_partner.bootstrap.app`, `travel_partner.core.auth`)
  - `JsonLogFormatter`, `configure_logging`, `log_event`, `sanitize_log_text` (`travel_partner.platform.observability`)
  - `cryptography.hazmat.primitives.ciphers.aead.AESGCM` (already installed in `backend/.venv`)
- **Mobile isolated test runtime**:
  - Node.js `v21.4.0` stdlib `node:crypto` (`aes-256-gcm`), `node:fs`, `node:path`
  - Existing isolated real on-disk SQLite 3 test bridge (`apps/mobile/tests/spike_arch_sync_01/realSqliteAdapter.ts`)

## 3. Host-Runnable vs. Physical-Hardware Verification Split

| Check Category | Host-Runnable in This Batch? | Hardware-Required Follow-Up (`ARCH-01` Device / `OFFSEC-01` + `DOC-00` Closure) |
| --- | --- | --- |
| Three-tier envelope key hierarchy, `AES-256-GCM` + `AAD` binding, zero plaintext on disk | **YES (host prototype)** | Re-verify with real native SQLCipher binary `.db` inspection on physical Android. |
| Account isolation (separate namespaces/KEKs, cross-account decrypt denial, blob transplant rejection) | **YES (host prototype)** | Re-verify under Android app sandbox + multi-account switch on physical device. |
| Restart behavior (cold reopen, locked fail-closed, unlocked decrypt) | **YES (host prototype)** | Re-verify across `adb shell am force-stop` and OS cold boot with real Android Keystore unlock. |
| Logout, remote session revoke, selective scope revoke, & interrupted-cleanup journal recovery | **YES (host prototype)** | Re-verify wipe completion after OS kill on physical device flash storage. |
| Private document authorization, cross-account IDOR `403`, opaque keys, short-TTL downloads/signed URLs, immediate revocation, & log redaction | **YES (host backend + adapter suite)** | Re-verify live signed/streamed download -> encrypted device cache -> revoke + `adb logcat` redaction on physical Android. |
| **Android Keystore / StrongBox & iOS Keychain hardware-backed key storage** | **NO — REQUIRES PHYSICAL HARDWARE** | Verify `expo-secure-store` backed by real Android Keystore / iOS Keychain on physical device. |
| **Native SQLCipher database encryption** | **NO — REQUIRES PHYSICAL HARDWARE** | Build dev APK with native SQLCipher plugin (`expo-sqlite`), pull `.db` via `adb run-as`, confirm binary header is not plaintext `"SQLite format 3"`. |
| **OS backup exclusion & app-switcher privacy** | **NO — REQUIRES PHYSICAL HARDWARE** | Verify `android:allowBackup="false"`, `data_extraction_rules.xml`, iOS `NSURLIsExcludedFromBackupKey`, and `FLAG_SECURE` / snapshot blur on physical device. |

## 4. Minimal Prototype Isolation Boundary

- **Mobile isolated `OFFSEC-01` prototype & Jest suite (`apps/mobile/tests/spike_offsec_doc_00/`)**:
  - `offlineSecurityEngine.ts`: `KeyVaultPort`, `HostSimulatedKeyVault`, `EncryptedLocalVaultStore` (three-tier envelope keys, `AES-256-GCM` + `AAD`, real SQLite 3 metadata table, encrypted `.enc` cache blobs, atomic `pending_wipe_journal.json`, crash-injection hooks, startup `recoverPendingWipes()`), and `redactMobileLogPayload()`.
  - `offsecDoc00.test.ts`: Jest suite proving account isolation, zero plaintext on disk, restart behavior, selective scope revocation, full logout/session revoke, interrupted-cleanup recovery across all 3 crash phases, and mobile log redaction.
- **Backend isolated `DOC-00` prototype & pytest suite (`backend/tests/unit/spike_offsec_doc_00/`)**:
  - `doc00_prototype.py`: Isolated FastAPI Vault router, deny-by-default `VaultObjectAuthorizer` plugged into foundation `AuthorizedStorageService`, default-private policy (`BR-05.2`), MIME/magic/`<= 10 MB` validation (`ACCEPTED_UNSCANNED`), short-lived epoch-bound stream grants (`LocalObjectStorage` & `HIGH_SENSITIVITY`), short-TTL signed URLs (`SupabaseObjectStorage` & `S3ObjectStorage`), and AEAD client cache helper for full end-to-end round-trip verification.
  - `test_offsec_doc_00.py`: Pytest suite verifying all `AC-DC-01`–`AC-DC-06` criteria against real `AuthorizedStorageService`, `LocalObjectStorage`, `SupabaseObjectStorage` (`httpx.MockTransport`), `S3ObjectStorage` (stub boto3 client), `create_app`, `JwksTokenVerifier`, and `JsonLogFormatter`.

## 5. Acceptance Criteria

### `OFFSEC-01` (Host-Runnable Subset)

| ID | Criterion | Verification Method |
| --- | --- | --- |
| `AC-OS-01` | Three-tier key hierarchy (`device_root_key -> account_kek -> scope_dek(key_epoch)`) stores only small key material in `KeyVaultPort`, encrypts local SQLite records and Vault cache blobs with `AES-256-GCM` + `AAD`, and leaves **0** synthetic plaintext substrings across all on-disk files (`.db`, `.db-wal`, `.enc`, journal). | `apps/mobile/tests/spike_offsec_doc_00/offsecDoc00.test.ts` |
| `AC-OS-02` | Multi-account isolation enforces distinct per-account directories, KEKs, and AAD bindings: Account B cannot read or decrypt Account A's records/blobs even under raw ciphertext file transplantation across accounts or scopes. | `offsecDoc00.test.ts` |
| `AC-OS-03` | Restart behavior preserves encrypted records across clean close + fresh instance reopen, fails closed (`VAULT_LOCKED` / `KEY_UNAVAILABLE`) when locked or missing keys, and decrypts verified bytes once unlocked. | `offsecDoc00.test.ts` |
| `AC-OS-04` | Selective scope revocation (`REVOKED` / `key_epoch` bump) destroys the revoked scope DEK first (immediate cryptographic erasure) and purges its cached blobs & DB rows while keeping unaffected scopes readable. | `offsecDoc00.test.ts` |
| `AC-OS-05` | Full logout and remote session revocation (`AC-NFR-10`) destroy the account KEK + scope DEKs and purge all account DB, WAL/SHM, encrypted cache blobs, and temp files while preserving other accounts on the same device. | `offsecDoc00.test.ts` |
| `AC-OS-06` | Interrupted-cleanup recovery writes an atomic `pending_wipe_journal.json` before wiping; simulated crashes at `AFTER_JOURNAL`, `AFTER_KEY_DESTROY`, and `MID_FILE_PURGE` fail closed on any read (`WIPE_PENDING_ACCESS_DENIED`) and complete full residue cleanup automatically on next startup (`recoverPendingWipes()`). | `offsecDoc00.test.ts` |

### `DOC-00` (Host-Runnable Subset)

| ID | Criterion | Verification Method |
| --- | --- | --- |
| `AC-DC-01` | Private document upload enforces server-side default `PRIVATE` for Passport/Visa/ID/Insurance (`BR-05.2`), opaque non-PII object keys, `<= 10 MB` cap (`AC-05.3`), MIME + magic-byte + SHA-256 verification (`BR-05.10`), and explicit `ACCEPTED_UNSCANNED` state via foundation `AuthorizedStorageService` + `LocalObjectStorage`. | `backend/tests/unit/spike_offsec_doc_00/test_offsec_doc_00.py` |
| `AC-DC-02` | Cross-account access denial (IDOR): Account B attempting metadata read, download-grant issuance, stream download, signed URL issuance, or deletion of Account A's document or underlying storage key fails closed (`403 FORBIDDEN`) via `VaultObjectAuthorizer` without leaking existence or object keys. | `test_offsec_doc_00.py` |
| `AC-DC-03` | Short-lived download access enforces strict TTL bounds (`<= 60s` high-sensitivity stream grant; `1..300s` signed URL cap), rejects expired grants (`403`), sets `Cache-Control: private, no-store, max-age=0`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and opaque `Content-Disposition`, and reuses real `SupabaseObjectStorage` & `S3ObjectStorage` adapters cleanly. | `test_offsec_doc_00.py` |
| `AC-DC-04` | Document revocation and remote session revocation immediately invalidate even unexpired download grants (`403`) on the backend and trigger cryptographic erasure + encrypted cache wipe on the client store. | `test_offsec_doc_00.py` |
| `AC-DC-05` | Sensitive-data log redaction verifies `0` leaks of Bearer JWTs, signed URLs/query tokens, synthetic passport numbers, booking PNR codes, QR payloads, original filenames, or raw document bytes across all `JsonLogFormatter` JSON logs, HTTP error payloads, `SignedAccessUrl.__repr__`, and mobile `redactMobileLogPayload()` output. | `test_offsec_doc_00.py`, `offsecDoc00.test.ts` |
| `AC-DC-06` | All backend (`ruff`, `mypy linux+win32`, `pytest -m "not integration"`, `export_openapi --check`, `check_repo_hygiene`) and mobile (`typecheck`, `check:api-drift`, `pnpm test`, `check:bundle:android`) gates pass with zero production code, contract, lockfile, or Android bundle pollution, and `ADR-006` stays clearly marked **Draft / Partial Pending Physical Device**. | Full Stage 2 & Stage 3 verification |

## 6. Verification Plan

1. **Stage 1 (Plan)**: Commit `engineering/spikes/offsec-01-doc-00-plan.md` after verifying `test_operational_handoff.py` and `check_repo_hygiene.py`; push to `origin/main`.
2. **Stage 2 (Isolated Prototypes & Verification Suites)**:
   - Implement `apps/mobile/tests/spike_offsec_doc_00/` (`OFFSEC-01`) and `backend/tests/unit/spike_offsec_doc_00/` (`DOC-00`).
   - Run Ruff lint/format, `mypy --platform linux` & `--platform win32`, full backend fast tests (`pytest -m "not integration"`), `export_openapi.py --check`, `check_repo_hygiene.py`, mobile `typecheck`, `check:api-drift`, `pnpm test`, and `check:bundle:android` (confirming unchanged production bundle hash `a9fa0893586a31aa69cb685d09b2fbec`).
   - Commit Stage 2 and push to `origin/main`.
3. **Stage 3 (Evidence Report & Draft `ADR-006`)**:
   - Write `engineering/spikes/offsec-01-doc-00-evidence.md` with actual wall-clock command outputs, traceability, and explicit physical-device gaps.
   - Write **Draft / Partial** `engineering/adr/006-offline-security-and-private-vault-storage.md` with architectural decisions, accepted limitations (rooted/jailbroken devices, offline revocation window, screenshot/export limits, `AcceptedUnscanned` policy pending `DOC-01`), and remaining physical-device checks.
   - Re-verify `test_operational_handoff.py` and `check_repo_hygiene.py`, commit Stage 3, and push to `origin/main`.
