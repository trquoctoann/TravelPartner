# Sprint 0 Evidence Report: `ARCH-01` Physical Android Closure Execution

- **Actual verification wall-clock window**: `2026-12-03 09:09–09:18 +07:00` on Windows host `win32` (CPython `3.14.3`, Node.js `v21.4.0`, Corepack `pnpm@9.15.4`, JDK `17.0.12 LTS`, local `expo@0.22.28`)
- **Verified commits (`main`)**:
  - `de04990` — Stage 1 English closure plan (`engineering/spikes/arch-01-physical-device-plan.md`)
  - `7dab36c` — Stage 2 isolated preflight & physical-device evidence-guard harness (`apps/mobile/tests/spike_arch_sync_01/androidDevicePreflight.ts`, `check-android-device-prereqs.mjs`, `androidDevicePreflight.test.ts`)
  - Stage 3 execution evidence report and **Draft / Blocked** `ADR-002` (this revision)
- **Closure plan**: [ARCH-01 Physical Android Closure Plan](arch-01-physical-device-plan.md)
- **Draft ADR (BLOCKED — do not accept yet)**: [ADR-002: Mobile Native Architecture, Local SQLite Repository, and Development Build (Draft / Blocked)](../adr/002-mobile-native-architecture-and-local-storage.md)
- **Prior host evidence retained**: [ARCH-01 & SYNC-01 Evidence](arch-01-sync-01-evidence.md) (`383c111`), [MONEY-01 Evidence](money-01-evidence.md) (`8cfd08d`), [BASE-READY Evidence](../base-ready-evidence.md) (`a384cc6`)

> [!CAUTION]
> **`ARCH-01` physical Android closure is `BLOCKED ON PREREQUISITES` (`NOT PASSED`).** Host Jest tests (`52/52`) and Android Metro/Hermes JS bundle export (`a9fa0893586a31aa69cb685d09b2fbec`) are recorded strictly as host regression/isolation checks and **do not** pass any native Android build, install, Keystore, `expo-sqlite`, or TalkBack physical-device criterion. **`ADR-002` remains Draft / Blocked and `GATE-A-PASSED` remains NOT PASSED.**

## 1. Spike Verdict and Gate A Status

| Item | Verdict | Summary |
| --- | --- | --- |
| **`ARCH-01` Host Walking Skeleton** | **PASS (prior baseline `383c111`)** | Verified cross-process `Mobile TS -> HTTP -> FastAPI + JwksTokenVerifier + tp_app RLS -> PostgreSQL 17 -> real on-disk SQLite 3 -> offline reopen -> telemetry`. |
| **`ARCH-01` Physical Android Closure (`AC-AD-01`–`AC-AD-08`)** | **BLOCKED — NOT CLOSED** | Live preflight CLI (`check-android-device-prereqs.mjs --strict`) exited `2` with `ANDROID_SDK_MISSING`, `ADB_MISSING`, and `NO_PHYSICAL_ANDROID_DEVICE`; unsandboxed Windows `Get-PnpDevice` confirmed zero attached Android/ADB/MTP USB devices and absent `eas` CLI / `eas.json` / `expo-dev-client`. Native checks `AC-AD-02`–`AC-AD-08` were **NOT RUN**. |
| **`ADR-002`** | **DRAFT / BLOCKED (do not accept)** | Records mobile architecture decisions and physical-device exit gates; remains blocked from acceptance until `AC-AD-01`–`AC-AD-08` execute and pass on real Android hardware. |
| **`GATE-A-PASSED`** | **NOT PASSED** | Pending physical Android `ARCH-01` closure (`ADR-002`) plus `OFFSEC-01` and `DOC-00` (`ADR-006`). |

## 2. Physical-Device Acceptance Criteria Traceability (`AC-AD-01`–`AC-AD-08`)

| ID | Criterion | Verdict | Observed Evidence / Blocker |
| --- | --- | --- | --- |
| `AC-AD-01` | Host preflight verifies JDK 17+, Android SDK Platform 35, Build-Tools 35.x, `adb`, Expo config, and >= 1 authorized physical Android device | **BLOCKED** | `node apps/mobile/tests/spike_arch_sync_01/check-android-device-prereqs.mjs --strict` exited `2`: `blocking_codes: ["ANDROID_SDK_MISSING", "ADB_MISSING", "NO_PHYSICAL_ANDROID_DEVICE"]`. JDK `17.0.12` and Expo config (`com.travelpartner.mobile`) are ready; Android SDK, `adb`, `eas`, and physical USB device are absent. |
| `AC-AD-02` | Native Android debug APK (`com.travelpartner.mobile`) built and installed on physical Android hardware | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01` (`ANDROID_SDK_MISSING`, `ADB_MISSING`, `NO_PHYSICAL_ANDROID_DEVICE`). Metro JS bundle export does **not** satisfy this check. |
| `AC-AD-03` | Real Android Keystore (`expo-secure-store`) Bearer JWT auth against `server_runner.py` over `adb reverse tcp:8000 tcp:8000` | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-04` | Remove API forwarding (`adb reverse --remove tcp:8000`, Metro `tcp:8081` separate), enable Airplane Mode, verify failed API connectivity & **0** backend requests, then offline Trip creation + `adb shell am force-stop com.travelpartner.mobile` + cold relaunch persists in native `expo-sqlite` (`Pending sync`) | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-05` | Disable Airplane Mode and restore `adb reverse tcp:8000 tcp:8000` -> online sync into PostgreSQL 17 under `tp_app` RLS -> `Synced` | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-06` | Remove API forwarding again (`adb reverse --remove tcp:8000`, Metro `tcp:8081` separate), enable Airplane Mode, verify failed API connectivity & **0** backend requests, then force-stop + cold relaunch reads synced Trip strictly offline from native `expo-sqlite` | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-07` | Server JSON logs + `/metrics` matched `X-Request-ID` / `X-Correlation-ID` + `0` JWT leaks in `adb logcat -d` and server logs | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |
| `AC-AD-08` | TalkBack navigation + `200%` font-scale sanity pass on physical Android + clean workspace/DB/Docker teardown | **NOT RUN (BLOCKED)** | Blocked by `AC-AD-01`. |

## 3. Reproducible Commands & Observed Outputs (`2026-12-03 +07:00`)

| Check | Scope | Exact Command | Actual Time (`+07:00`) | Observed Output | Status |
| --- | --- | --- | --- | --- | --- |
| Live host SDK, `adb`, JDK, EAS & USB PnP probe (unsandboxed) | Host prerequisite audit | PowerShell audit of `ANDROID_HOME`, `ANDROID_SDK_ROOT`, `JAVA_HOME`, `%LOCALAPPDATA%\Android\Sdk`, `C:\Android\Sdk`, `D:\Android\Sdk`, `adb`/`sdkmanager`/`gradle`/`eas`/`docker`, and `Get-PnpDevice -PresentOnly` | `2026-12-03 09:10` | `JAVA_HOME=C:\Program Files\Java\jdk-17` (`17.0.12 LTS`); `ANDROID_HOME=` (empty); `ANDROID_SDK_ROOT=` (empty); all SDK dirs `False`; `adb`, `sdkmanager`, `avdmanager`, `emulator`, `gradle`, `eas` all `<missing>`; `Get-PnpDevice` returned **0** Android/ADB/MTP USB devices | **BLOCKED (hardware/SDK absent)** |
| Expo public config inspection | Mobile config readiness | `$env:EXPO_NO_TELEMETRY='1'; corepack pnpm --dir apps/mobile exec expo config --type public --json` | `2026-12-03 09:12` | `sdkVersion: "52.0.0"`, `android.package: "com.travelpartner.mobile"`, `scheme: "travelpartner"`, `newArchEnabled: true`, `plugins: ["expo-router", "expo-sqlite", "expo-secure-store"]` | **PASS (config only)** |
| Live isolated physical-device preflight CLI (unsandboxed) | `AC-AD-01` live check | `node apps/mobile/tests/spike_arch_sync_01/check-android-device-prereqs.mjs --strict` | `2026-12-03 09:17` | `overall_status: "BLOCKED_ON_PREREQUISITES"`, `blocking_codes: ["ANDROID_SDK_MISSING", "ADB_MISSING", "NO_PHYSICAL_ANDROID_DEVICE"]`, `java_major_version: 17`, `expo_cli_version: "0.22.28"`, `has_android_native_dir: false`, `has_eas_json: false`, `has_expo_dev_client: false`, `authorized_physical_devices: []`, `EXIT_CODE=2` | **BLOCKED (expected fail-closed)** |
| Mobile `tsc`, OpenAPI TS drift & Jest (incl. 5 new preflight/guard tests) | Host regression & harness tests | `corepack pnpm --dir apps/mobile run typecheck; check:api-drift; test` | `2026-12-03 09:18` | `tsc --noEmit` exit `0`; OpenAPI TS types up to date; `Test Suites: 8 passed, 8 total`; `Tests: 52 passed, 52 total` in `12.463 s` (includes `androidDevicePreflight.test.ts` verifying emulator rejection and host/bundle-only evidence rejection) | **PASS (host only — NOT native proof)** |
| Android Metro/Hermes JS bundle export & repo hygiene | Bundle isolation check | `corepack pnpm --dir apps/mobile run check:bundle:android; uv --project backend run python backend/scripts/check_repo_hygiene.py` | `2026-12-03 09:18` | `1196 modules`, identical bundle hash `_expo/static/js/android/entry-a9fa0893586a31aa69cb685d09b2fbec.hbc` (`3,575,369 bytes` — confirming zero spike code entered production bundle); `Repository hygiene guard passed.` | **PASS (isolation only — NOT native proof)** |

## 4. Device & Build Details Record (Populated Only on Real Physical Execution)

| Field | Value |
| --- | --- |
| `execution_mode` | `NOT RUN — BLOCKED (no physical Android device attached)` |
| `device_serial` | `NOT RUN` |
| `ro.product.manufacturer` / `ro.product.model` | `NOT RUN` |
| `ro.build.version.release` / `ro.build.version.sdk` | `NOT RUN` |
| `ro.build.fingerprint` / `ro.product.cpu.abi` | `NOT RUN` |
| `application_id` | `com.travelpartner.mobile` (configured in `apps/mobile/app.json`; APK not built) |
| `apk_sha256` | `NOT RUN` |
| `expo_sdk` / `react_native` / `expo_sqlite` / `expo_secure_store` | `52.0.49` / `0.76.9` / `~15.1.4` / `~17.0.8` (locked in `apps/mobile/pnpm-lock.yaml`) |
| `api_forwarding_removed_during_offline_phases` / `offline_phase_backend_request_count` | `NOT RUN` |
| `logcat_jwt_leak_count` / `server_log_jwt_leak_count` | `NOT RUN` |
| `matched_correlation_ids` | `NOT RUN` |
| `talkback_verified` / `font_scale_200_verified` | `NOT RUN` |

## 5. Exact Unblock Checklist & Next Queue Discipline

1. **To close `ARCH-01` on physical Android hardware**:
   - Provision Android SDK (`platform-tools`, `platforms;android-35`, `build-tools;35.0.0`) with `ANDROID_HOME` configured (or `eas-cli` + isolated `eas.json`/`expo-dev-client` + `adb`), attach an Android 11+ (`API >= 30`) physical phone with USB Debugging authorized, verify `node apps/mobile/tests/spike_arch_sync_01/check-android-device-prereqs.mjs --strict` exits `0` (`READY_FOR_PHYSICAL_DEVICE`), execute [ARCH-01 Physical Android Closure Plan Section 4](arch-01-physical-device-plan.md#4-reproducible-execution-procedure-two-supported-build-paths), validate the captured record through `validatePhysicalDeviceEvidenceRecord()`, and promote `ADR-002` from Draft/Blocked to Proposed/Verified.
2. **Next Sprint 0 batch after review acceptance (WIP <= 2)**:
   - Proceed to **`OFFSEC-01`** + **`DOC-00`** (keeping `WIP <= 2`), executing all host/backend security, encryption-boundary, private object-storage authorization, signed-download, revocation, and log-redaction proofs cleanly while honestly marking physical-device Keystore / OS-backup / encrypted-cache checks `BLOCKED ON PHYSICAL DEVICE` until the same Android hardware becomes available.
3. **Retained baselines & untouched production boundary**:
   - Zero production files (`backend/src/`, `backend/migrations/`, `contracts/openapi.json`, `apps/mobile/src/`, `apps/mobile/app/`, `apps/mobile/package.json`, lockfiles) were modified; Docker remained stopped and `travel_partner` dev DB untouched. All prior `BASE-READY` `NOT RUN` items and Trivy advisories remain explicitly open.
