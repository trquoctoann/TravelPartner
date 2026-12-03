# Sprint 0 Spike Closure Plan: `ARCH-01` Physical Android Device Verification

| Attribute | Value |
| --- | --- |
| Sprint / Gate | Sprint 0 — Gate A Technical Discovery (WIP: 1 — `ARCH-01` solo; `OFFSEC-01` + `DOC-00` queued after review acceptance) |
| Active Spike | `ARCH-01` physical Android closure (P0 / Gate A — host layer completed at `383c111`; physical-device layer open) |
| Baselines Accepted Locally | `BASE-READY` (`a384cc6`), `AUTH-01` + `DATA-01` (`bdd1e3d`, [ADR-003](../adr/003-postgres-rls-and-data-access.md)), `SYNC-01` (`383c111`, [ADR-004](../adr/004-sync-protocol-and-offline-engine.md)), `ROUTE-01` + `TIME-01` + `MONEY-01` (`009280f` / `7e1fbe5` / `8cfd08d`, [ADR-005](../adr/005-route-time-and-money-invariants.md)) |
| Target ADR | Working draft `engineering/adr/002-mobile-native-architecture-and-local-storage.md` (**cannot be finalized or accepted until physical Android checks actually pass**) |
| Prior Host Evidence | [ARCH-01 & SYNC-01 Plan](arch-01-sync-01-plan.md), [ARCH-01 & SYNC-01 Evidence](arch-01-sync-01-evidence.md) |
| Out of Scope | Production `R1.0`–`R1.3` business features, modifying production `backend/src/` / `backend/migrations/` / `contracts/openapi.json` / `apps/mobile/src/` / `apps/mobile/app/` / lockfiles, `OFFSEC-01` & `DOC-00` (queued after `ARCH-01` review acceptance), iOS native verification (Windows host), declaring `GATE-A-PASSED` |

> [!IMPORTANT]
> **Strict Honesty Rule**: Host Jest tests, Node/Python SQLite tests, and Metro/Hermes JS bundle export (`check:bundle:android`) **do not** satisfy `ARCH-01`'s physical-device exit criteria. Any native build, install, Keystore, `expo-sqlite` cold-restart, or TalkBack/Dynamic Type check that cannot execute on a physical Android device MUST be recorded explicitly as **`BLOCKED`** / **`NOT RUN`**.

## 1. Live Host Toolchain & Device Audit (`2026-12-03 09:10 +07:00`)

The Windows host (`win32`) was rechecked directly (outside sandbox restrictions for accurate host SDK and USB device visibility):

| Prerequisite | Observed Host State (`2026-12-03 09:10 +07:00`) | Status |
| --- | --- | --- |
| `JAVA_HOME` / `JDK 17` (`java`, `javac`, `keytool`) | `C:\Program Files\Java\jdk-17` — Java `17.0.12 LTS` (`2024-07-16`) present | **READY** |
| `Node.js` & Corepack `pnpm` | `Node v21.4.0`, `pnpm@9.15.4` | **READY** |
| Local Expo CLI & config (`apps/mobile/app.json`) | `expo@0.22.28`, `sdkVersion: "52.0.0"`, `android.package: "com.travelpartner.mobile"`, `scheme: "travelpartner"`, `newArchEnabled: true`, plugins `["expo-router", "expo-sqlite", "expo-secure-store"]` | **READY** |
| Local Docker / PostgreSQL 17 harness | `docker.exe` present (stopped); isolated `backend/tests/integration/spike_arch_sync_01/server_runner.py` supports `--port 8000` binding `127.0.0.1:8000` | **READY** |
| Android SDK (`ANDROID_HOME`, `ANDROID_SDK_ROOT`, `sdkmanager`, `build-tools`, `platforms/android-35`) | **MISSING** (`ANDROID_HOME` & `ANDROID_SDK_ROOT` empty; `%LOCALAPPDATA%\Android\Sdk`, `C:\Android\Sdk`, `C:\Program Files\Android\Android Studio`, `D:\Android\Sdk` absent; `sdkmanager`/`gradle` missing) | **BLOCKED** |
| Android Platform-Tools (`adb`) | **MISSING** (`adb` not in `PATH`; `%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe` absent) | **BLOCKED** |
| EAS CLI & cloud dev-build profile | **MISSING** (`eas` not installed; `apps/mobile/eas.json` absent; `expo-dev-client` not installed in `apps/mobile/package.json`) | **BLOCKED** |
| Physical Android USB device (`Get-PnpDevice`) | **NONE ATTACHED** (zero Android / ADB / MTP / WPD USB devices detected) | **BLOCKED** |
| Native Android project directory (`apps/mobile/android/`) | Absent (clean managed Expo workspace; generated on demand during isolated device run via `expo prebuild --platform android`) | **INFO** |
| macOS / Xcode / physical iOS device | Unavailable (Windows host) | **DEFERRED (iOS)** |

## 2. Spike Questions & Technical Constraints

1. **Physical Android native build & runtime execution (`ADR-002`)**:
   - Does the managed Expo SDK 52 (`react-native 0.76.9`, `newArchEnabled: true`) app compile into a real Android debug APK (`com.travelpartner.mobile`) with native `expo-sqlite` (`~15.1.4`) and `expo-secure-store` (`~17.0.8`) modules and install cleanly onto a physical Android 11+ (`API >= 30`) device?
   - Does `apps/mobile/src/bootstrap/config.ts` (`http://127.0.0.1:8000`) work over `adb reverse tcp:8000 tcp:8000` in Android debug builds without weakening release cleartext HTTP protections?
2. **Real Android Keystore & native `expo-sqlite` cold-restart offline persistence**:
   - Does `SecureTokenStore` persist and retrieve a Bearer JWT via real Android Keystore (`expo-secure-store`) across app force-stop (`adb shell am force-stop com.travelpartner.mobile`) and cold relaunch without logging the raw token in `adb logcat`?
   - Does an isolated `ARCH-01` Walking Skeleton run on native `expo-sqlite` (bound to `SyncStore` / `SyncCoordinator` from `apps/mobile/tests/spike_arch_sync_01/` in an isolated spike build — never merged into production R1 UI before `GATE-A-PASSED`) survive true offline creation (Airplane Mode ON **and** `adb reverse --remove tcp:8000` with failed API connectivity and zero backend requests) -> force-stop -> cold restart (`Pending sync`) -> restore `adb reverse tcp:8000 tcp:8000` & reconnect -> FastAPI + PostgreSQL 17 (`tp_app` RLS) sync (`Synced`) -> remove `adb reverse --remove tcp:8000` & Airplane Mode ON -> force-stop -> cold restart offline read with zero backend requests?
3. **End-to-end telemetry, correlation, and accessibility baseline**:
   - Do structured JSON API logs and `/metrics` from `server_runner.py` record matching `X-Request-ID` / `X-Correlation-ID` headers from the physical Android device with zero leaked Bearer tokens in server logs or `adb logcat`?
   - Does the shell remain readable and operable on physical Android under TalkBack navigation and `200%` font scale (`maxFontSizeMultiplier={2}`)?

## 3. Isolation Boundary & Deliverable Scope

To keep the proof strictly isolated from production features and avoid polluting the production Android bundle or backend contracts:

- **Zero edits to production modules**: `backend/src/`, `backend/migrations/`, `contracts/openapi.json`, `backend/uv.lock`, `apps/mobile/src/`, `apps/mobile/app/`, `apps/mobile/package.json`, and `apps/mobile/pnpm-lock.yaml` remain untouched during preflight and planning.
- **Isolated preflight & evidence validation harness (`apps/mobile/tests/spike_arch_sync_01/`)**:
  - `androidDevicePreflight.ts`: Pure TypeScript module parsing `adb devices -l` (rejecting emulator-only runs, `unauthorized`, and `offline` entries), validating JDK `>= 17` and SDK/ADB/Expo prerequisites, and enforcing a fail-closed `validatePhysicalDeviceEvidenceRecord()` contract that refuses host-only or bundle-only closure claims.
  - `check-android-device-prereqs.mjs`: Standalone zero-dependency Node ESM CLI executing live host SDK, JDK, `adb`, USB PnP, and Expo config probes and outputting reproducible JSON evidence (exit code `2` under `--strict` when blocked).
  - `androidDevicePreflight.test.ts`: Jest unit test suite verifying every preflight classification branch and fail-closed physical-device evidence guard.
- **Isolated backend target**: Reuses existing `backend/tests/integration/spike_arch_sync_01/server_runner.py --port 8000` backed strictly by the isolated `travel_partner_test` PostgreSQL 17 database (`travel_partner` dev DB untouched).
- **When hardware is provisioned (device execution isolation)**: Perform `expo prebuild --platform android` and wire the disposable Walking Skeleton spike screen strictly on a temporary isolated spike branch (or gated spike entry outside `main` production routes) so no throwaway spike UI ships into production `R1.0`.

## 4. Reproducible Execution Procedure (Two Supported Build Paths)

### Path A — Local USB Android Debug Build (Recommended; Zero Cloud Account Required)

1. **Provision Android SDK & Platform-Tools**:
   - Install Android Command-Line Tools (or Android Studio), set `ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk`, add `%ANDROID_HOME%\platform-tools` and `%ANDROID_HOME%\cmdline-tools\latest\bin` to `PATH`.
   - Install required SDK packages for Expo SDK 52 / RN 0.76:
     ```powershell
     sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0"
     ```
2. **Attach physical Android device (Android 11+ / API 30+)**:
   - Enable Developer Options + USB Debugging, connect via USB, accept RSA prompt, and verify preflight passes:
     ```powershell
     node apps/mobile/tests/spike_arch_sync_01/check-android-device-prereqs.mjs --strict
     ```
3. **Start isolated backend harness & reverse loopback port**:
   ```powershell
   docker compose -f infra/docker-compose.yml up -d --wait postgres
   uv --project backend run python backend/scripts/bootstrap_test_db.py
   uv --project backend run python backend/tests/integration/spike_arch_sync_01/server_runner.py --port 8000 --ready-file .local/arch01-device-ready.json
   adb -s <SERIAL> reverse tcp:8000 tcp:8000
   ```
4. **Build, install, and launch native Android debug APK on physical hardware**:
   ```powershell
   $env:EXPO_NO_TELEMETRY='1'
   $env:EXPO_PUBLIC_ENVIRONMENT='local'
   $env:EXPO_PUBLIC_API_BASE_URL='http://127.0.0.1:8000'
   corepack pnpm --dir apps/mobile exec expo prebuild --platform android --clean
   corepack pnpm --dir apps/mobile exec expo run:android --device <SERIAL>
   ```
5. **Run physical-device Walking Skeleton with strict offline isolation & capture evidence**:
   > [!WARNING]
   > **USB `adb reverse` loopback hazard**: Android Airplane Mode disables cellular/Wi-Fi radios but does **not** tear down USB `adb reverse tcp:8000 tcp:8000` loopback forwarding. Leaving `tcp:8000` forwarded during an "offline" phase allows `http://127.0.0.1:8000` to reach the host API over USB and produces invalid offline evidence. Always manage API forwarding (`tcp:8000`) separately from Metro (`tcp:8081`, when running a Metro debug build; never run `adb reverse --remove-all` if Metro `tcp:8081` is required, or run a release-like embedded JS bundle).

   - **Online sign-in (`AC-AD-03`)**: With `adb -s <SERIAL> reverse tcp:8000 tcp:8000` active, sign in via `SecureTokenStore` (`expo-secure-store`) and verify `GET /api/v1/me` against `server_runner.py`.
   - **Offline Phase 1 — Create & Cold Restart (`AC-AD-04`)**:
     ```powershell
     adb -s <SERIAL> reverse --remove tcp:8000
     adb -s <SERIAL> reverse --list   # Confirm tcp:8000 is absent (Metro tcp:8081 stays separate if used)
     ```
     Enable Airplane Mode, record current backend request count (`http_requests_total`), confirm API connectivity fails in-app (transport error / offline state), create the Trip locally (`Pending sync`), force-stop (`adb -s <SERIAL> shell am force-stop com.travelpartner.mobile`) and cold-relaunch, verify the Trip persists in native `expo-sqlite` with `Pending sync`, and confirm **zero** new backend requests occurred during the offline window.
   - **Online Phase — Sync (`AC-AD-05`)**:
     ```powershell
     adb -s <SERIAL> reverse tcp:8000 tcp:8000
     ```
     Disable Airplane Mode, sync the Trip (`POST /_spike/sync/commands`, `GET /_spike/sync/changes`), confirm `Synced` status in-app and committed row under `tp_app` RLS in PostgreSQL 17.
   - **Offline Phase 2 — Cold-Restart Offline Read (`AC-AD-06`)**:
     ```powershell
     adb -s <SERIAL> reverse --remove tcp:8000
     adb -s <SERIAL> reverse --list   # Confirm tcp:8000 is absent (keep Metro tcp:8081 separate if used)
     ```
     Enable Airplane Mode, record backend request count (or stop `server_runner.py`), verify failed API connectivity, force-stop (`adb -s <SERIAL> shell am force-stop com.travelpartner.mobile`) and cold-relaunch, verify the synced Trip reads strictly offline from native `expo-sqlite`, and confirm **zero** backend requests occurred during the offline window.
   - **Capture & teardown (`AC-AD-02`, `AC-AD-07`, `AC-AD-08`)**: Record `adb -s <SERIAL> shell getprop` device identity (`ro.product.manufacturer`, `ro.product.model`, `ro.build.version.release`, `ro.build.version.sdk`, `ro.build.fingerprint`), APK SHA-256 (`apps/mobile/android/app/build/outputs/apk/debug/app-debug.apk`), `adb logcat -d` token-redaction check (`0` raw JWTs), server JSON logs + `/metrics` matched correlation IDs, TalkBack + `200%` font-scale sanity pass, then clean generated `apps/mobile/android/` and stop Docker.

### Path B — EAS Internal Development Build (Alternative Without Local Gradle Build)

1. Install `eas-cli` (`npm i -g eas-cli`), add `expo-dev-client` + `apps/mobile/eas.json` (`development` internal APK profile) on an isolated spike branch, build via `eas build --profile development --platform android`, install the resulting APK onto a physical Android device via `adb install -r <apk>`, and execute Steps 3 and 5 above.

## 5. Physical-Device Acceptance Criteria (`AC-AD-01`–`AC-AD-08`)

| ID | Criterion | Verification Method |
| --- | --- | --- |
| `AC-AD-01` | Host preflight verifies JDK 17+, Android SDK Platform 35, Build-Tools 35.x, `adb`, Expo config, and at least one **authorized physical** (non-emulator) Android device (`adb devices -l`). | `node apps/mobile/tests/spike_arch_sync_01/check-android-device-prereqs.mjs --strict` |
| `AC-AD-02` | Native Android APK (`com.travelpartner.mobile`) compiles and installs cleanly on the physical Android device (recording APK SHA-256, build tool versions, and device `getprop` fingerprint). | `expo run:android --device <SERIAL>` (or EAS APK + `adb install -r`) |
| `AC-AD-03` | Bearer JWT stored via real Android Keystore (`expo-secure-store`) authenticates `GET /api/v1/me` against `server_runner.py` over `adb reverse tcp:8000 tcp:8000` (`JwksTokenVerifier` + `tp_app` RLS). | Live device run + server JSON logs |
| `AC-AD-04` | Before offline creation, API forwarding is removed (`adb reverse --remove tcp:8000`, keeping Metro `tcp:8081` separate), Airplane Mode is enabled, API unreachability is confirmed with **0** backend requests, and the locally created Trip persists in native `expo-sqlite` across `adb shell am force-stop com.travelpartner.mobile` + cold relaunch with `Pending sync`. | Live device run + `adb reverse --list` + backend request-count delta `0` + cold-restart check |
| `AC-AD-05` | Disabling Airplane Mode and restoring `adb reverse tcp:8000 tcp:8000` syncs the Trip (`POST /_spike/sync/commands`, `GET /_spike/sync/changes`) into PostgreSQL 17 under `tp_app` RLS and transitions the device UI to `Synced`. | Live device run + PostgreSQL 17 query |
| `AC-AD-06` | Removing API forwarding again (`adb reverse --remove tcp:8000`, keeping Metro `tcp:8081` separate), re-enabling Airplane Mode, verifying failed API connectivity and **0** backend requests, then force-stopping + cold-relaunching reads the synced Trip strictly offline from native `expo-sqlite`. | Live device run + `adb reverse --list` + backend request-count delta `0` |
| `AC-AD-07` | Structured JSON server logs and `/metrics` show matched `X-Request-ID` / `X-Correlation-ID` headers; `adb logcat -d` and server logs contain `0` raw Bearer JWT substrings. | Log/metric capture + redaction grep |
| `AC-AD-08` | TalkBack navigation and `200%` Android font-scale sanity pass completed on-device; isolated `apps/mobile/android/` cleaned, `travel_partner` dev DB untouched, Docker restored stopped. | Device accessibility checklist + DB/Docker teardown check |

## 6. Execution & Reporting Discipline

1. Execute `check-android-device-prereqs.mjs` and all isolated host preflight tests (`androidDevicePreflight.test.ts`, backend/mobile CI checks).
2. If `AC-AD-01` returns **`READY_FOR_PHYSICAL_DEVICE`**, proceed immediately through `AC-AD-02`–`AC-AD-08` and finalize `ADR-002`.
3. If `AC-AD-01` returns **`BLOCKED_ON_PREREQUISITES`** (as observed in Section 1), do **not** fake or substitute any native check; record every observed command/output and exact blocked criteria in `engineering/spikes/arch-01-physical-device-evidence.md`, author a clearly marked **Draft / Blocked** `engineering/adr/002-mobile-native-architecture-and-local-storage.md`, keep `GATE-A-PASSED` **NOT PASSED**, and stop for review acceptance before starting `OFFSEC-01` + `DOC-00`.
