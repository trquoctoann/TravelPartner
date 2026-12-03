# Sprint 0 Physical Android Closure Evidence: `ARCH-01`, `OFFSEC-01`, and `DOC-00`

| Attribute | Value |
| --- | --- |
| Date / Wall-Clock Window | `2026-12-03 10:25–10:42 +07:00` (Windows 11 host `win32`) |
| Build Path Selected | **Local Android USB Build Path** (`expo prebuild` + `expo run:android` / Gradle; zero cloud EAS dependency) |
| Closure Scope | Combined physical Android hardware verification for **`ARCH-01`**, **`OFFSEC-01`**, and **`DOC-00`** |
| Host Tooling Snapshot | JDK `17.0.12 LTS` (`C:\Program Files\Java\jdk-17`), Node.js `v21.4.0`, Python `3.14.3`, local `expo@0.22.28`, `expo-sqlite@~15.1.4`, `expo-secure-store@~14.0.1`, `expo-file-system`, `docker.exe` |
| Data Hygiene | Strictly synthetic fixtures (`Kyoto Offline Closure Trip`, `SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, minimal synthetic `%PDF-1.4`) |
| Related ADRs | [ADR-002 (Draft / Blocked)](../adr/002-mobile-native-architecture-and-local-storage.md), [ADR-006 (Draft / Partial — Blocked Pending Physical Device)](../adr/006-offline-security-and-private-vault-storage.md) |
| Prior Host Evidence | [ARCH-01 Physical Plan](arch-01-physical-device-plan.md), [ARCH-01 Prior Evidence](arch-01-physical-device-evidence.md), [OFFSEC-01 & DOC-00 Evidence](offsec-01-doc-00-evidence.md) |
| Overall Closure Verdict | **HOST HARNESS & CONFIG PLUGIN VERIFIED; PHYSICAL ANDROID EXECUTION `BLOCKED ON PREREQUISITES` (`ANDROID_SDK_MISSING`, `ADB_MISSING`, `NO_PHYSICAL_ANDROID_DEVICE`); `ADR-002`, `ADR-006`, AND `GATE-A-PASSED` REMAIN NOT ACCEPTED / NOT PASSED** |

> [!CAUTION]
> **Strict Honesty Rule**: Live host rechecks (`2026-12-03 10:29 +07:00` and `10:38 +07:00`, executed outside sandbox restrictions for accurate host SDK and USB device visibility) confirmed **`ANDROID_SDK_MISSING`**, **`ADB_MISSING`**, and **`NO_PHYSICAL_ANDROID_DEVICE`** (`run-android-closure.mjs --strict` exited `2`). The isolated native Android harness (`withAndroidClosureSecurity.cjs`, `ExpoSecureStoreKeyVault`, `ExpoSqlCipherAdapter`, `ExpoEncryptedFileVault`, `NativeClosureOrchestrator`, `closure_server_runner.py`, and `combinedEvidenceValidator.ts`) was built and verified on host, **but host tests, Expo config-plugin compilation, and Metro/Hermes JS bundle export do NOT satisfy physical Android hardware execution.** All 16 physical-device criteria (`AC-AD-01`–`AC-AD-08` and `AC-HD-01`–`AC-HD-08`) remain **`BLOCKED / NOT RUN`**.

## 1. Live Environment Recheck (`2026-12-03 10:29–10:38 +07:00`)

| Prerequisite | Observed Live Host State (Unsandboxed) | Status |
| --- | --- | --- |
| `JAVA_HOME` / JDK 17 | `C:\Program Files\Java\jdk-17` — Java `17.0.12 LTS` (`java.exe`, `javac.exe`) | **READY** |
| Node.js / Expo CLI / Native Expo Modules | Node `v21.4.0`, `expo@0.22.28`, `expo-sqlite@~15.1.4` (supports `useSQLCipher: true`), `expo-secure-store@~14.0.1`, `expo-file-system`, `expo/config-plugins` | **READY** |
| Docker Desktop (`postgres:17`) | `docker.exe` present (kept stopped; `travel_partner` dev DB untouched) | **READY** |
| Android SDK (`ANDROID_HOME`, `ANDROID_SDK_ROOT`, `platforms/android-35`, `build-tools/35.x`, `sdkmanager`) | **MISSING** (`ANDROID_HOME=` empty, `ANDROID_SDK_ROOT=` empty, `%LOCALAPPDATA%\Android\Sdk`, `C:\Android\Sdk`, `D:\Android\Sdk`, and `Android Studio` all absent) | **BLOCKED (`ANDROID_SDK_MISSING`)** |
| Android Platform-Tools (`adb`) | **MISSING** (`adb` absent from `PATH` and all standard SDK locations) | **BLOCKED (`ADB_MISSING`)** |
| Physical Android Device (`Get-PnpDevice -PresentOnly`) | **NONE ATTACHED** (`0` Android / ADB / MTP / WPD USB devices detected) | **BLOCKED (`NO_PHYSICAL_ANDROID_DEVICE`)** |

## 2. Isolated Native Android Closure Harness Built

All harness artifacts remain strictly isolated under test directories with zero modifications to production runtime code (`backend/src/`, `backend/migrations/`, `contracts/openapi.json`, `apps/mobile/src/`, `apps/mobile/app/`, `apps/mobile/app.json`, `apps/mobile/package.json`, lockfiles):

- **Isolated Android Security Expo Config Plugin**: [withAndroidClosureSecurity.cjs](../../apps/mobile/tests/spike_android_closure/withAndroidClosureSecurity.cjs)
  - Sets `expo.sqlite.useSQLCipher=true` in `android/gradle.properties` for native SQLCipher compilation.
  - Sets `android:allowBackup="false"`, `android:fullBackupContent="@xml/tp_backup_rules"`, and `android:dataExtractionRules="@xml/tp_data_extraction_rules"` (excluding `root`, `file`, `database`, `sharedpref`, `external` across both `<cloud-backup>` and `<device-transfer>`), removing any global `android:usesCleartextTraffic="true"`.
  - Attaches debug-only `android:networkSecurityConfig="@xml/tp_debug_network_security_config"` (`cleartextTrafficPermitted="false"` base policy, allowing `127.0.0.1` / `localhost` loopback only in debug builds; omitted when `allowDebugLoopbackCleartext: false`).
  - Injects `window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)` into `MainActivity.kt` for app-switcher preview and screen-capture protection.
- **Native Module Bridge Adapters, Pure-TS Shared Primitives & Workflow Runner**: [nativeAdapters.ts](../../apps/mobile/tests/spike_android_closure/nativeAdapters.ts), [nativeSafePrimitives.ts](../../apps/mobile/tests/spike_android_closure/nativeSafePrimitives.ts), [securityContracts.ts](../../apps/mobile/tests/spike_offsec_doc_00/securityContracts.ts), [sqliteTypes.ts](../../apps/mobile/tests/spike_arch_sync_01/sqliteTypes.ts)
  - Zero `node:*` built-in imports or `Buffer` globals across the native closure graph (verified directly via Metro `platform=android` bundling in [check-closure-android-bundle.mjs](../../apps/mobile/tests/spike_android_closure/check-closure-android-bundle.mjs) targeting [nativeHarnessEntry.ts](../../apps/mobile/tests/spike_android_closure/nativeHarnessEntry.ts)).
  - `ExpoSecureStoreKeyVault`: bridges verified `KeyVaultPort` to `expo-secure-store` (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`, `<= 512` B limit, single shared backing-module serialization queue across all wrappers and equivalent default/`"key_v1"`/`"app"` aliases for atomic `setItemIfAbsent`).
  - `ExpoSqlCipherAdapter`: bridges verified `SyncStore` (`SpikeSqliteAdapter`) to `expo-sqlite` SQLCipher (`PRAGMA key = "x'<64-hex>'"` executed first with strict 64-hex validation, `PRAGMA cipher_compatibility = 4`, WAL mode, serialized FIFO single-connection `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK` transactions with explicit transaction-scoped `tx` handle — avoiding `expo-sqlite`'s unkeyed `withExclusiveTransactionAsync` secondary connection and preventing concurrent independent transactions from nesting into active transactions — plus explicit `tx.withTransactionAsync` `SAVEPOINT` rollback, `PRAGMA integrity_check`, and zero key leakage in errors).
  - `ExpoEncryptedFileVault`: bridges verified `OFFSEC-01` per-account isolated encrypted cache & atomic wipe journal (`tmp/*.part -> moveAsync -> cache/*.enc`, cryptographic erasure first, DB/WAL/SHM purge under `SQLite/tp_acct_<hash>.db*`, and idempotent per-entry atomic `recoverPendingWipes()`).
  - `runNativeClosureWorkflow`: connects `SyncStore`, `SyncCoordinator`, `ExpoSecureStoreKeyVault`, `ExpoSqlCipherAdapter`, `ExpoEncryptedFileVault`, and `redactMobileLogPayload` for the full `ARCH-01` + `OFFSEC-01` + `DOC-00` sequence.
- **Unified Closure Backend Server**: [closure_server_runner.py](../../backend/tests/integration/spike_android_closure/closure_server_runner.py)
  - Composes `ARCH-01` (`create_spike_sync_router` over `travel_partner_test` PostgreSQL 17 `tp_app` RLS) + `DOC-00` (`create_spike_vault_router` over foundation `AuthorizedStorageService` + `LocalObjectStorage`) + `CombinedClosureAuthorizer` (enforcing `SessionRegistry.is_principal_active` across both sync and Vault actions before delegation, keyed consistently by external identity hash) + admin-protected `GET /_spike/admin/request-count` so both offline phases prove `delta == 0` backend requests deterministically.
- **Fail-Closed Combined Evidence Validator & CLI Runner**:
  - [combinedEvidenceValidator.ts](../../apps/mobile/tests/spike_android_closure/combinedEvidenceValidator.ts): rejects `HOST_JEST_ONLY`, `ANDROID_EMULATOR`, `METRO_BUNDLE_EXPORT_ONLY`, and `PREBUILD_CONFIG_ONLY`, and requires every `AC-AD-01`–`AC-AD-08` and `AC-HD-01`–`AC-HD-08` physical-device check.
  - [run-android-closure.mjs](../../apps/mobile/tests/spike_android_closure/run-android-closure.mjs): reproducible local-build preflight & step plan CLI (exits `2` under `--strict` when blocked).

## 3. Physical-Device Verification Matrix (`AC-AD-01`–`AC-AD-08` & `AC-HD-01`–`AC-HD-08`)

### `ARCH-01` Physical Android Functional Closure

| ID | Criterion | Physical Status | Blocker / Notes |
| --- | --- | --- | --- |
| `AC-AD-01` | Local preflight passes JDK 17+, Android SDK Platform 35, Build-Tools 35.x, `adb`, and >= 1 authorized physical (non-emulator) Android device | **BLOCKED** | `run-android-closure.mjs --strict` exited `2` (`ANDROID_SDK_MISSING`, `ADB_MISSING`, `NO_PHYSICAL_ANDROID_DEVICE`). |
| `AC-AD-02` | Isolated native Android debug APK (`com.travelpartner.mobile`) compiled with `withAndroidClosureSecurity.cjs` and installed via USB | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. Config-plugin host compilation passed, but Gradle APK build and device install did not run. |
| `AC-AD-03` | Sign-in Bearer JWT stored in real Android Keystore (`expo-secure-store`) authenticates `GET /api/v1/me` over `adb reverse tcp:8000 tcp:8000` | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-04` | **Offline Phase 1 (corrected API isolation)**: `adb reverse --remove tcp:8000` (Metro `tcp:8081` kept separate), `adb reverse --list` confirms `tcp:8000` absent, Airplane Mode ON, failed API check + `/_spike/admin/request-count` delta `=== 0`, create Trip offline -> `am force-stop` -> cold restart retains `Pending sync` in native SQLCipher DB | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-05` | **Online Sync**: disable Airplane Mode, restore `adb reverse tcp:8000 tcp:8000`, sync Trip to PostgreSQL 17 (`tp_app` RLS) -> `Synced` | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-06` | **Offline Phase 2 (corrected API isolation)**: `adb reverse --remove tcp:8000`, Airplane Mode ON, `/_spike/admin/request-count` delta `=== 0`, `am force-stop` -> cold restart reads synced Trip strictly offline from native SQLCipher DB | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-07` | Server JSON logs + `/metrics` record matched correlation IDs with `0` JWT leaks in `adb logcat -d` and server logs | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-08` | TalkBack navigation and `200%` font-scale sanity pass on physical Android + clean workspace/Docker teardown | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |

### `OFFSEC-01` & `DOC-00` Physical Android Hardware Security Closure

| ID | Criterion | Physical Status | Blocker / Notes |
| --- | --- | --- | --- |
| `AC-HD-01` | Hardware Android Keystore (`expo-secure-store`) protects wrapped root/account/DB keys across `am force-stop` and device reboot | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. Host `ExpoSecureStoreKeyVault` contract verified only. |
| `AC-HD-02` | Native SQLCipher binary `.db` pulled via `adb run-as` does **not** begin with plaintext `"SQLite format 3"` and contains `0` synthetic secrets across `.db` + `.db-wal` | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. `withAndroidClosureSecurity.cjs` (`expo.sqlite.useSQLCipher=true`) and `ExpoSqlCipherAdapter` (`PRAGMA key` first) verified on host only. |
| `AC-HD-03` | Encrypted `.enc` Vault file cache on physical device contains `0` raw PDF/PNG magic bytes or synthetic PII | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-HD-04` | Multi-account isolation, logout/remote-session revocation cleanup, and real `am force-stop` interrupted-wipe recovery purge keys, `.enc` blobs, and `SQLite/tp_acct_*.db*` cleanly on physical flash storage | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-HD-05` | Built APK manifest confirms `android:allowBackup="false"`, `tp_backup_rules.xml`, `tp_data_extraction_rules.xml`, and zero global `usesCleartextTraffic="true"` | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. Generated XML/manifest from `@expo/config-plugins` verified on host only. |
| `AC-HD-06` | App-switcher / screen privacy (`FLAG_SECURE`) hides sensitive Vault previews in Android recent-apps overview | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. `MainActivity.kt` `FLAG_SECURE` injection verified on host only. |
| `AC-HD-07` | Live `DOC-00` private document flow on physical Android against `closure_server_runner.py` (upload synthetic passport -> cross-account IDOR `403` -> short-lived `X-Vault-Grant` download -> encrypted cache -> immediate revocation `403` + local wipe) | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-HD-08` | `adb logcat -d` and backend JSON logs contain `0` JWTs, signed URLs, grant tokens, passport numbers, PNRs, QR payloads, or filenames | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |

## 4. Reproducible Host & Preflight Commands Executed (`2026-12-03 +07:00`)

| Check | Exact Command | Observed Result |
| --- | --- | --- |
| Live host SDK/ADB/JDK/USB audit (unsandboxed) | PowerShell probe of `ANDROID_HOME`, `ANDROID_SDK_ROOT`, `%LOCALAPPDATA%\Android\Sdk`, `C:\Android\Sdk`, `D:\Android\Sdk`, `java`, `adb`, `sdkmanager`, `Get-PnpDevice -PresentOnly` | **BLOCKED** — JDK `17.0.12 LTS` present; all Android SDK dirs `False`; `adb`/`sdkmanager` absent; `0` Android/ADB/MTP USB devices |
| Live unified closure runner (unsandboxed) | `node apps/mobile/tests/spike_android_closure/run-android-closure.mjs --strict` | **BLOCKED (expected fail-closed)** — `execution_status: "BLOCKED_ON_PREREQUISITES"`, `blocking_codes: ["ANDROID_SDK_MISSING", "ADB_MISSING", "NO_PHYSICAL_ANDROID_DEVICE"]`, `EXIT_CODE=2` |
| Isolated native harness & config-plugin tests (host only) | `Set-Location apps\mobile; .\node_modules\.bin\jest.cmd tests/spike_android_closure/androidClosureHarness.test.ts --runInBand` | **PASS (host only — NOT physical device proof)** — `1 suite, 5 passed` (config plugin XML/Gradle/MainActivity compilation in debug & release modes, cross-alias default/`"key_v1"` `ExpoSecureStoreKeyVault` serialization, keyed single-connection `ExpoSqlCipherAdapter` `BEGIN IMMEDIATE` + concurrent independent transaction isolation + nested `SAVEPOINT` + stale `tx` rejection, pure-TS `nativeSafePrimitives` parity, `ExpoEncryptedFileVault` + `SQLite/tp_acct_*.db*` crash recovery, combined `ARCH-01`/`OFFSEC-01`/`DOC-00` workflow over `ExpoSqlCipherAdapter` + real SQLite, fail-closed combined evidence validator) |
| Isolated Android closure harness Metro bundle check | `node apps/mobile/tests/spike_android_closure/check-closure-android-bundle.mjs` | **PASS (Android JS bundling only — NOT physical APK/device proof)** — `platform=android`, `dev=false`, `205018 bytes`, `0 node:* built-ins`, all native closure exports present |
| Unified closure backend wiring tests (host only) | `.\backend\.venv\Scripts\pytest.exe -c backend/pyproject.toml backend/tests/unit/test_android_closure_wiring.py -v` | **PASS (host only)** — `3 passed` (`travel_partner` dev DB guard, Vault & `/_spike/admin/request-count` non-admin counter, and `CombinedClosureAuthorizer` denying all sync & Vault actions after session revocation) |
| Full backend regression, lint, cross-platform mypy, OpenAPI & hygiene | `ruff check`, `ruff format --check`, `mypy --platform linux`, `mypy --platform win32`, `pytest -m "not integration" -q`, `export_openapi.py --check`, `check_repo_hygiene.py` | **PASS (host regression)** — `96 files` lint/format/mypy clean; `233 passed, 39 deselected`; OpenAPI & hygiene passed |
| Full mobile regression, typecheck, API drift & Android bundle isolation | `tsc --noEmit`, `generate-api-types.mjs --check`, `jest --runInBand`, `check-android-bundle.mjs` | **PASS (host regression / isolation only)** — `tsc` exit `0`, `10 suites passed, 70 passed`, unchanged production Android bundle (`1196 modules`, `entry-a9fa0893586a31aa69cb685d09b2fbec.hbc`) |

## 5. Exact Local Android Unblock Procedure

Once Android Command-Line Tools / SDK (`platform-tools`, `platforms;android-35`, `build-tools;35.0.0`, `ANDROID_HOME`) are installed and an Android 11+ (`API >= 30`) physical phone is attached with USB Debugging authorized:

1. Confirm preflight turns green (`EXIT_CODE=0`):
   ```powershell
   node apps/mobile/tests/spike_android_closure/run-android-closure.mjs --strict
   ```
2. Start the isolated PostgreSQL 17 test DB and unified `ARCH-01` + `DOC-00` closure server (never touching `travel_partner` dev DB):
   ```powershell
   docker compose -f infra/docker-compose.yml up -d --wait postgres
   uv --project backend run python backend/scripts/bootstrap_test_db.py
   uv --project backend run python backend/tests/integration/spike_android_closure/closure_server_runner.py --port 8000 --ready-file .local/android-closure-ready.json
   ```
3. On a disposable spike branch, register `./tests/spike_android_closure/withAndroidClosureSecurity.cjs`, build and install the local debug APK (`expo prebuild --platform android --clean` and `expo run:android --device <SERIAL>`), execute the 6 steps output by `run-android-closure.mjs` (enforcing `adb -s <SERIAL> reverse --remove tcp:8000` + `adb -s <SERIAL> reverse --list` + `/_spike/admin/request-count` delta `=== 0` during BOTH offline phases while keeping Metro `tcp:8081` separate), validate the populated physical evidence JSON with `validateCombinedAndroidClosureEvidence()`, update `ADR-002` and `ADR-006`, and submit for Gate A review.

## 6. Remaining Gaps (Open)

- **Physical Android SDK, `adb`, and USB device** (`AC-AD-01`–`AC-AD-08`, `AC-HD-01`–`AC-HD-08`) — blocking `ADR-002`, `ADR-006`, and `GATE-A-PASSED`.
- **iOS physical-device verification** (Keychain, SQLCipher, `NSURLIsExcludedFromBackupKey`, VoiceOver/Dynamic Type) — deferred to macOS / EAS + physical iOS hardware.
- **`DOC-01` production Vault pipeline** (resumable uploads, 150 MB per-trip quota, live cloud bucket provisioning/ACLs, malware scanner replacing `ACCEPTED_UNSCANNED`) — scheduled prior to `R1.3`.
