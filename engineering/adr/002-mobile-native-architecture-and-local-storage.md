# ADR-002: Mobile Native Architecture, Local SQLite Repository, and Development Build (`ARCH-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-03` / `v0.2 (Draft — Blocked Pending Physical Android Device Closure)` |
| Status | **Draft / Blocked (`ARCH-01` host layer passed at `383c111`; isolated native Android closure harness built; physical Android execution `BLOCKED` pending Android SDK, `adb`, and physical device — DO NOT ACCEPT OR FINALIZE YET)** |
| Owners | Mobile + Tech Lead + QA |
| Spikes / Evidence | `ARCH-01` — [ARCH-01 & SYNC-01 Host Evidence](../spikes/arch-01-sync-01-evidence.md), [Physical Android Closure Plan](../spikes/arch-01-physical-device-plan.md), [ARCH-01 Prior Evidence](../spikes/arch-01-physical-device-evidence.md), [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md) |
| Related | [ADR-003](003-postgres-rls-and-data-access.md), [ADR-004](004-sync-protocol-and-offline-engine.md), [ADR-005](005-route-time-and-money-invariants.md), [ADR-006 (Draft / Partial)](006-offline-security-and-private-vault-storage.md) |

> [!CAUTION]
> **This ADR is a working draft and MUST NOT be accepted or treated as Gate A satisfied.** Live host rechecks (`2026-12-03 09:17 +07:00` and `2026-12-03 10:38 +07:00`) confirmed `ANDROID_SDK_MISSING`, `ADB_MISSING`, and `NO_PHYSICAL_ANDROID_DEVICE`. Host Jest suites, Expo config-plugin compilation, and Metro/Hermes JS bundle exports do **not** satisfy native physical-device verification (`AC-AD-01`–`AC-AD-08`).

## 1. Context and Decision Drivers

TravelPartner is mobile-first and must remain usable offline while traveling (`ASR-01`, `ASR-02`), requiring:

- **Native-capable offline storage & keystore**: Real on-device SQLite (migrating to encrypted SQLite / SQLCipher under `OFFSEC-01`) and OS-backed credential storage (`Android Keystore` / `iOS Keychain` via `expo-secure-store`), never browser `localStorage` or Expo Go sandbox assumptions.
- **API-only security boundary (`ADR-003`)**: Mobile clients talk exclusively to the FastAPI backend via typed OpenAPI contracts (`contracts/generated/openapi.d.ts`) and Bearer JWTs — zero direct PostgreSQL or object-storage write credentials in the app bundle.
- **Offline sync & preview parity (`ADR-004`, `ADR-005`)**: Local SQLite stores `server_base` + `pending_operations` + `entitlement_scopes`, while pure-TypeScript preview engines mirror backend Python domain rules (`ROUTE-01`, `TIME-01`, `MONEY-01`) against shared versioned JSON conformance fixtures.
- **Lean pet-project operability (`R-09`)**: Managed Expo config (`apps/mobile/app.json`) generates deterministic native projects (`expo prebuild`) for local USB debug builds or EAS internal development builds without maintaining hand-edited native templates in Sprint 0.

## 2. Options Considered

| Option | Summary | Trade-offs | Verdict |
| --- | --- | --- | --- |
| **Option A — React Native + Expo SDK 52 Native Development Build (`expo prebuild` / `expo run:android` or EAS internal APK)** | Managed `app.json` (`newArchEnabled: true`) with native `expo-router`, `expo-sqlite`, `expo-secure-store`, and SQLCipher/file-cache plugins added in `OFFSEC-01`/`DOC-00`. | Supports native SQLite/SQLCipher, OS Keystore, custom backup exclusion rules, and reproducible CI/local builds; requires Android SDK/JDK 17 or EAS + physical hardware for device validation. | **Proposed (pending physical Android verification)** |
| **Option B — Expo Go only** | Run JS inside the store Expo Go container. | Cannot load custom native security modules (`OFFSEC-01` SQLCipher / backup flags / custom Android manifest security settings) and cannot prove production native binary behavior. | **Rejected** |
| **Option C — PWA / Mobile Web** | Browser-based SPA with IndexedDB. | Fails `ASR-01` native-capable requirement, lacks Android Keystore / Keychain isolation, and suffers OS cache eviction under storage pressure during travel. | **Rejected** |
| **Option D — Bare React Native (no Expo config plugins)** | Hand-maintained `android/` and `ios/` native trees from Day 1. | Higher upgrade/maintenance cost for a solo pet project with no Gate A functional benefit over Expo CNG + prebuild. | **Rejected** |

## 3. Proposed Decision (Subject to Physical Android Verification)

1. **Runtime & Native Modules**: Standardize on **React Native `0.76.9` / Expo SDK `52`** (`newArchEnabled: true`, Android application ID `com.travelpartner.mobile`, deep-link scheme `travelpartner`) with `expo-router`, `expo-sqlite` (via the `SqliteAdapter` repository boundary in `apps/mobile/src/platform/database/sqlite.ts` so `OFFSEC-01` encryption plugs in cleanly), `expo-secure-store` (`SecureTokenStore`), `@tanstack/react-query`, and `i18next` (`en` default with externalized strings).
2. **Loopback & Transport Security**: `apps/mobile/src/bootstrap/config.ts` strictly requires `https://` for `staging` and `production`, permitting `http://` **only** on local loopback (`127.0.0.1`, `localhost`, `::1`, `10.0.2.2`) when `EXPO_PUBLIC_ENVIRONMENT=local`. Physical Android development runs connect to the host API strictly via `adb reverse tcp:8000 tcp:8000` during online phases (debug builds only; never enabling global cleartext HTTP in release manifests) and explicitly tear down API forwarding (`adb reverse --remove tcp:8000`, keeping Metro `tcp:8081` separate) before offline verification so USB loopback cannot mask offline failures.
3. **Strict Physical-Device Closure Gate (`validatePhysicalDeviceEvidenceRecord`)**: `ADR-002` and `ARCH-01` may transition from **Draft / Blocked** to **Accepted** only after a physical Android 11+ (`API >= 30`, non-emulator) device passes all criteria `AC-AD-01`–`AC-AD-08` recorded in [ARCH-01 Physical Android Closure Plan](../spikes/arch-01-physical-device-plan.md), including APK SHA-256, `adb shell getprop` fingerprint, real Keystore JWT auth, true offline creation with `adb reverse --remove tcp:8000` + Airplane Mode + failed connectivity + `0` backend requests + `am force-stop` cold restart, PostgreSQL 17 RLS sync after restoring `adb reverse tcp:8000 tcp:8000`, true offline cold-restart read with `0` backend requests, zero JWT leaks in `adb logcat` / server logs, and TalkBack + `200%` font-scale verification.

## 4. Current Evidence & Blocking Gaps (`2026-12-03`)

- **Verified (host & isolated harness layer only — does NOT close `ADR-002`)**:
  - Cross-process host Walking Skeleton E2E (`383c111`), isolated native closure harness (`apps/mobile/tests/spike_android_closure/`: `withAndroidClosureSecurity.cjs`, `nativeSafePrimitives.ts`, `nativeAdapters.ts`, `nativeHarnessEntry.ts`, `check-closure-android-bundle.mjs`, `combinedEvidenceValidator.ts`, `run-android-closure.mjs`, `androidClosureHarness.test.ts`), unified backend closure server (`backend/tests/integration/spike_android_closure/closure_server_runner.py` with `/_spike/admin/request-count`), `70/70` mobile Jest tests (`10` suites), `233` backend fast tests, `tsc --noEmit`, `check:api-drift`, Expo config validation (`sdkVersion: 52.0.0`), isolated Android closure harness Metro bundle (`platform=android`, `0 node:*` built-ins), and unchanged production Android Metro/Hermes JS bundle (`1196 modules`, hash `a9fa0893586a31aa69cb685d09b2fbec`).
- **Blocked (required before accepting `ADR-002`)**:
  - Live `run-android-closure.mjs --strict` recheck exited `2` on `2026-12-03 10:38 +07:00`: **`ANDROID_SDK_MISSING`**, **`ADB_MISSING`**, **`NO_PHYSICAL_ANDROID_DEVICE`** (`eas` CLI / `eas.json` / `expo-dev-client` also absent; local Android USB build path selected).
  - Native APK build/install, Android Keystore, native `expo-sqlite` / SQLCipher cold restart, corrected `adb reverse --remove tcp:8000` offline verification, `adb logcat` redaction, and physical-device TalkBack / `200%` font-scale checks (`AC-AD-02`–`AC-AD-08`) remain **`NOT RUN — BLOCKED`** (see [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md)).
  - iOS physical-device validation remains deferred to macOS / EAS + physical iOS hardware.

## 5. Consequences & Rollback Path

- **Consequences**: Managed `app.json` stays clean and lightweight until device validation or `OFFSEC-01` adds native SQLCipher/backup config plugins; no throwaway `apps/mobile/android/` artifacts or spike UI routes pollute `main`.
- **Rollback path**: Because `apps/mobile/src/` keeps `SqliteAdapter`, `TokenStore`, and `createTravelPartnerApiClient` behind clean interfaces and no production `android/` tree is committed yet, switching native SQLite encryption libraries (`OFFSEC-01`) or moving from local Gradle to EAS internal builds carries minimal migration cost.
