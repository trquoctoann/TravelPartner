# Sprint 0 Evidence Report: `OFFSEC-01` and `DOC-00` (Host-Runnable Portions)

| Attribute | Value |
| --- | --- |
| Date | `2026-12-03` (`+07:00`) |
| Prototype Commit | `90c1ec1` + follow-up review fix commit (atomic key provisioning, allowlisted mobile redaction, uniform download `403`) |
| Plan Reference | [OFFSEC-01 & DOC-00 Spike Plan](offsec-01-doc-00-plan.md) |
| Target ADR | [ADR-006 (Draft / Partial Pending Physical Device)](../adr/006-offline-security-and-private-vault-storage.md) |
| Host Environment | Windows 11, Python `3.14.3` (`backend/.venv`), Node.js `v21.4.0`, Jest `29.7.0`, Expo SDK `52` |
| Data Hygiene | Strictly synthetic fixtures (`SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, `SYNTH-QR-BOARDING-001`, realistic synthetic passport/PNR/filename redaction probes, minimal synthetic `%PDF-1.4` and PNG bytes) |
| Overall Verdict | **Host-Runnable Portions PASSED (`13/13` mobile `OFFSEC-01` tests, `5/5` backend `DOC-00` tests); Physical-Device Hardware Checks `BLOCKED / NOT RUN PENDING PHYSICAL DEVICE`; `ADR-006` remains Draft / Partial and `GATE-A-PASSED` is NOT PASSED** |

> [!CAUTION]
> **Strict Honesty Statement**: Host-runnable tests prove the three-tier `AES-256-GCM` envelope key lifecycle, multi-account isolation, fail-closed restart/lock behavior, atomic wipe-journal crash recovery, private Vault authorization, short-lived download/signed-URL enforcement across reused foundation storage adapters, immediate revocation, and log redaction. **Host tests do NOT establish Android Keystore / iOS Keychain hardware-backed key storage, native SQLCipher binary database encryption, OS backup exclusion (`android:allowBackup="false"` / `data_extraction_rules.xml` / `NSURLIsExcludedFromBackupKey`), `FLAG_SECURE`, or physical `adb logcat` behavior.** All hardware-dependent checks remain `BLOCKED / NOT RUN PENDING PHYSICAL DEVICE` in Section 4.

## 1. Acceptance Criteria Traceability (Host-Runnable Subset)

### `OFFSEC-01` — Mobile Offline Security & Encrypted Vault Boundary

| ID | Status | Prototype & Verification Evidence |
| --- | --- | --- |
| `AC-OS-01` | **PASS (host)** | `apps/mobile/tests/spike_offsec_doc_00/offlineSecurityEngine.ts` *(promoted to `apps/mobile/src/platform/security/` and retired after `R1.0-B6`)* + `offsecDoc00.test.ts` — Verified `device_root_key -> account_kek -> scope_dek(key_epoch)` hierarchy, atomic `setItemIfAbsent` + in-flight coalescing across all three key levels under async-delayed concurrent first writes and parallel account initialization (zero overwritten keys or unreadable records after cold reopen), `HostSimulatedKeyVault` `<= 512` B small-key-only limit (`KEY_VAULT_PAYLOAD_TOO_LARGE`), explicit `isHardwareBacked === false` tagging, `AES-256-GCM` + `AAD` encryption of SQLite rows and opaque `<hex>.enc` blobs, single-byte tamper rejection, and raw-disk scan returning **0** plaintext matches. |
| `AC-OS-02` | **PASS (host)** | `offsecDoc00.test.ts` — Verified separate per-account directories (`acct_<hash>`), separate SQLite DBs and KEKs/DEKs, cross-account lookup denial (`CACHE_ENTRY_NOT_FOUND`), and cross-account plus cross-scope raw `.enc` ciphertext transplantation rejection (`DECRYPTION_OR_INTEGRITY_FAILED` via AAD + key mismatch). |
| `AC-OS-03` | **PASS (host)** | `offsecDoc00.test.ts` — Verified clean close and fresh instance reopen: locked instance fails closed (`VAULT_LOCKED`), `openAndUnlock({ createIfMissing: false })` restores verified SQLite records and Vault `.enc` blobs with SHA-256 verification, `lock()` zeroizes in-memory key buffers and blocks reads immediately, and missing account KEK fails closed (`KEY_UNAVAILABLE`). |
| `AC-OS-04` | **PASS (host)** | `offsecDoc00.test.ts` — Verified selective scope revocation (`revokeScope`) destroys the revoked scope DEK first (cryptographic erasure), purges revoked SQLite rows and `.enc` blobs, and leaves sibling scopes (`trip-active-02`) intact and readable. |
| `AC-OS-05` | **PASS (host)** | `offsecDoc00.test.ts` — Verified both remote session revocation (`enforceServerSessionState({ sessionEpoch: 2, revoked: true })`, `AC-NFR-10`) and explicit logout (`wipeAccount("LOGOUT")`) destroy Account A's KEK and all scope DEKs, purge Account A's directory (`vault_meta.db`, WAL/SHM, `cache/*.enc`, `tmp/`), reject reopening Account A (`KEY_UNAVAILABLE`), and preserve Account B intact on the same device. |
| `AC-OS-06` | **PASS (host)** | `offsecDoc00.test.ts` — Verified atomic `pending_wipe_journal.json` durability across all 3 simulated crash points (`AFTER_JOURNAL`, `AFTER_KEY_DESTROY`, `MID_FILE_PURGE`) for both full-account wipe and selective scope revocation (6 parameterized test cases): reads fail closed before recovery (`WIPE_PENDING_ACCESS_DENIED`), keys are already destroyed at `AFTER_KEY_DESTROY` / `MID_FILE_PURGE`, and idempotent startup `recoverPendingWipes()` purges all residual keys/rows/files (`remainingPendingWipes === 0`) without disturbing other accounts or sibling scopes. |

### `DOC-00` — Private Document Vault Storage & Authorization Boundary

| ID | Status | Prototype & Verification Evidence |
| --- | --- | --- |
| `AC-DC-01` | **PASS (host)** | [doc00_prototype.py](../../backend/tests/unit/spike_offsec_doc_00/doc00_prototype.py) + [test_offsec_doc_00.py](../../backend/tests/unit/spike_offsec_doc_00/test_offsec_doc_00.py) — Verified server-side default `PRIVATE` for all four high-sensitivity categories (`PASSPORT`, `VISA`, `ID_CARD`, `INSURANCE`, `BR-05.2`), rejection of unconfirmed `TRIP_SHARED` override (`422`), server-derived JWT ownership ignoring spoofed `X-Owner-Account-Id` headers, opaque non-PII `v1/vault/<hex>` storage keys, `> 10 MB` rejection (`413 PAYLOAD_TOO_LARGE`, `AC-05.3`), MIME allowlist + magic-byte mismatch rejection (`422`, `BR-05.10`), and explicit `ACCEPTED_UNSCANNED` status via real `AuthorizedStorageService` + `LocalObjectStorage`. |
| `AC-DC-02` | **PASS (host)** | [test_offsec_doc_00.py](../../backend/tests/unit/spike_offsec_doc_00/test_offsec_doc_00.py) — Verified unauthenticated denial (`401`), Account B IDOR denial (`403 FORBIDDEN`) across metadata read, access-grant issuance, download (missing, invalid, and stolen `grant_token`), signed-URL issuance, and revocation, zero existence oracle (ownership authorized first so existing vs. unknown document IDs return byte-identical `FORBIDDEN` code and detail on every endpoint including `/download` with invalid grant), and direct `AuthorizedStorageService` calls (`download`, `stat`, `create_signed_read_url`, `delete`) failing closed via `VaultObjectAuthorizer`. |
| `AC-DC-03` | **PASS (host)** | [test_offsec_doc_00.py](../../backend/tests/unit/spike_offsec_doc_00/test_offsec_doc_00.py) — Verified revocable authorized stream grants (`<= 60s` for high-sensitivity docs, rejecting `120s` with `422`), deterministic clock-advance expiry rejection (`403`), strict download headers (`Cache-Control: private, no-store, max-age=0`, `Pragma: no-cache`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, opaque `Content-Disposition: attachment; filename="document.bin"`, `X-Content-SHA256`), high-sensitivity signed-URL denial even on S3 (`403`), `LocalObjectStorage` signed-URL unsupported handling (`422`), and real `SupabaseObjectStorage` (`httpx.MockTransport`) + `S3ObjectStorage` (in-memory boto3 stub) short-TTL signed URL issuance (`<= 300s`, rejecting `301s`). |
| `AC-DC-04` | **PASS (host)** | [test_offsec_doc_00.py](../../backend/tests/unit/spike_offsec_doc_00/test_offsec_doc_00.py) — Verified immediate invalidation of unexpired download grants (`403`) on document revocation (`access_epoch` increment + optional `AuthorizedStorageService.delete` purge) AND on remote session revocation (`session_epoch` bump invalidating active tokens, previously unseen pre-revocation tokens, and unexpired grants while leaving Account B active), paired with `ClientEncryptedVaultCache` AES-GCM cryptographic erasure + blob unlink. |
| `AC-DC-05` | **PASS (host)** | [test_offsec_doc_00.py](../../backend/tests/unit/spike_offsec_doc_00/test_offsec_doc_00.py) + `offsecDoc00.test.ts` — Captured every JSON log line from both Vault routes and FastAPI `travel_partner` HTTP/error middleware formatted through foundation `JsonLogFormatter` (including deliberate sensitive-extra injection and error paths), checked `sanitize_log_text` and `SignedAccessUrl.__repr__`, and verified strict allowlist-and-enum mobile `redactMobileLogPayload` (`ALLOWED_MOBILE_LOG_FIELDS` + `ALLOWED_MOBILE_DIAGNOSTIC_REASONS`, dropping non-allowlisted keys and arbitrary free-text `reason`/`detail`/`message` values) plus `sanitizeMobileLogString` against realistic passport (`B1234567`), `passport_number=B1234567`, PNR (`AB12CD`), visa, QR/MRZ, filename (`passport.pdf`), JWT, and signed URL probes with **0** leaks. |
| `AC-DC-06` | **PASS (host)** | Verified full backend and mobile regression suites, lint/format, cross-platform `mypy`, OpenAPI contract drift checks, repository hygiene guard, and byte-identical Android JS bundle (`a9fa0893586a31aa69cb685d09b2fbec`), with `ADR-006` retained **Draft / Partial Pending Physical Device**. |

## 2. Reproducible Verification Commands & Actual Results (`2026-12-03`)

| Check | Exact Command | Observed Result |
| --- | --- | --- |
| Mobile `OFFSEC-01` targeted suite | `Set-Location apps\mobile; .\node_modules\.bin\jest.cmd tests/spike_offsec_doc_00/offsecDoc00.test.ts --runInBand` | **PASS** — `1 suite, 13 passed` (`8.113s`) |
| Backend `DOC-00` targeted suite | `.\backend\.venv\Scripts\pytest.exe -c backend/pyproject.toml backend/tests/unit/spike_offsec_doc_00/test_offsec_doc_00.py -v` | **PASS** — `5 passed` (`1.68s`) |
| Backend Ruff lint & format | `.\backend\.venv\Scripts\ruff.exe check backend/src backend/tests` & `ruff.exe format --check backend/src backend/tests` | **PASS** — `All checks passed!`, `93 files already formatted` |
| Backend cross-platform `mypy` | `.\backend\.venv\Scripts\mypy.exe --config-file backend/pyproject.toml --platform linux backend/src backend/tests` & `--platform win32` | **PASS** — `Success: no issues found in 93 source files` (both Linux and Windows) |
| Full backend fast test suite | `.\backend\.venv\Scripts\pytest.exe -c backend/pyproject.toml backend/tests -m "not integration" -q` | **PASS** — `230 passed, 39 deselected in 11.58s` |
| OpenAPI contract drift check | `.\backend\.venv\Scripts\python.exe backend/scripts/export_openapi.py --check` | **PASS** — `OpenAPI contract is up to date: contracts/openapi.json` |
| Repository hygiene guard | `.\backend\.venv\Scripts\python.exe backend/scripts/check_repo_hygiene.py` | **PASS** — `Repository hygiene guard passed.` |
| Mobile TypeScript strict check | `Set-Location apps\mobile; .\node_modules\.bin\tsc.cmd --noEmit` | **PASS** — exit `0` (`strict: true`, `noUncheckedIndexedAccess: true`) |
| Mobile OpenAPI type drift check | `Set-Location apps\mobile; node scripts/generate-api-types.mjs --check` | **PASS** — `Generated TypeScript OpenAPI types are up to date` |
| Full mobile Jest suite | `Set-Location apps\mobile; .\node_modules\.bin\jest.cmd --runInBand` | **PASS** — `9 suites passed, 65 passed` |
| Android JS bundle isolation check | `Set-Location apps\mobile; node scripts/check-android-bundle.mjs` | **PASS** — `1196 modules`, unchanged hash `entry-a9fa0893586a31aa69cb685d09b2fbec.hbc` (`3575368 bytes`) |

## 3. Isolation & Zero-Pollution Verification

- **Production code untouched**: Zero modifications to `backend/src/`, `backend/migrations/`, `contracts/openapi.json`, `contracts/generated/openapi.d.ts`, `backend/uv.lock`, `apps/mobile/src/`, `apps/mobile/app/`, `apps/mobile/package.json`, or `apps/mobile/pnpm-lock.yaml`.
- **Bundle integrity unchanged**: `check-android-bundle.mjs` produced the exact baseline module count (`1196`) and Hermes bytecode hash (`a9fa0893586a31aa69cb685d09b2fbec`, `3575368 bytes`).
- **Cloud & DB isolation**: Zero live Supabase/AWS S3 cloud provisioning; PostgreSQL Docker container was not started or mutated; all tests ran deterministically on host with synthetic fixtures and reused foundation adapters (`AuthorizedStorageService`, `LocalObjectStorage`, `SupabaseObjectStorage` via `httpx.MockTransport`, `S3ObjectStorage` via in-memory stub client).

## 4. Remaining Physical-Device & Follow-Up Checks (`BLOCKED / NOT RUN`)

These checks **cannot** be satisfied by host tests and remain open until physical Android (and later iOS) device validation executes alongside `ARCH-01` physical closure:

| Hardware / Follow-Up Check | Current Status | Required Closure Evidence |
| --- | --- | --- |
| **Android Keystore / StrongBox & iOS Keychain hardware-backed key storage** | `BLOCKED — NO PHYSICAL DEVICE` | Verify `expo-secure-store` stores wrapped key material inside real hardware-backed Android Keystore / iOS Keychain across force-stop and device reboot. |
| **Native SQLCipher full-file database encryption** | `BLOCKED — NO PHYSICAL DEVICE` | Build native dev APK with SQLCipher (`expo-sqlite` encryption plugin), pull `.db` via `adb run-as`, confirm binary header is not plaintext `"SQLite format 3"` and strings scan yields `0` leaks across DB + WAL. |
| **OS backup exclusion (`allowBackup="false"`, `data_extraction_rules.xml`, iOS `NSURLIsExcludedFromBackupKey`)** | `BLOCKED — NO PHYSICAL DEVICE` | Inspect built Android manifest/XML rules and verify OS backup/Auto Backup/iCloud backup excludes SQLCipher DB, encrypted Vault cache, and keystore entries. |
| **App-switcher / screen privacy (`FLAG_SECURE` / snapshot blur)** | `BLOCKED — NO PHYSICAL DEVICE` | Verify sensitive Vault screens prevent OS task-switcher thumbnail leaks on physical hardware. |
| **Real OS `SIGKILL` / `am force-stop` wipe recovery & physical `adb logcat` scan** | `BLOCKED — NO PHYSICAL DEVICE` | Verify `recoverPendingWipes()` cleans leftover files on physical flash storage after OS kill and `adb logcat` contains `0` JWTs, signed URLs, or synthetic document secrets. |
| **Gate A physical Android closure (`ARCH-01` / `ADR-002`)** | `BLOCKED — ANDROID SDK / ADB / DEVICE MISSING` | Complete [ARCH-01 Physical Android Closure Plan](arch-01-physical-device-plan.md) before accepting `ADR-002`, finalizing `ADR-006`, or declaring `GATE-A-PASSED`. |
| **`DOC-01` production Vault pipeline (pre-`R1.3`)** | `DEFERRED BY ROADMAP` | Resumable upload protocol, 150 MB per-trip quota reservation, live cloud storage bucket provisioning/ACLs, and malware scanning strategy replacing `ACCEPTED_UNSCANNED`. |
