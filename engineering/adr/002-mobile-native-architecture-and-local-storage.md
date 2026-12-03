# ADR-002: Mobile Native Architecture, Local SQLite Repository, and Development Build (`ARCH-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-03` / `v0.4 (Draft — Physical Android Core, Mode A/B Offline Sync, and Cold Reboot Verified; AC-AD-08 200% Font-Scale Clipping Open)` |
| Status | **Draft / Pending AC-AD-08 200% Font-Scale Resolution (Core `ARCH-01` `AC-AD-01`–`AC-AD-07` verified on physical Xiaomi Redmi Note 13 Pro+ 5G over `WIRELESS_ADB`; TalkBack removed from `AC-AD-08` by explicit product-owner decision `2026-12-03`; `200%` font-scale clipping on HyperOS/Android 16 remains OPEN — DO NOT DECLARE `GATE-A-PASSED` YET)** |
| Owners | Mobile + Tech Lead + QA |
| Spikes / Evidence | `ARCH-01` — [ARCH-01 & SYNC-01 Host Evidence](../spikes/arch-01-sync-01-evidence.md), [Physical Android Closure Plan](../spikes/arch-01-physical-device-plan.md), [ARCH-01 Prior Evidence](../spikes/arch-01-physical-device-evidence.md), [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md) |
| Related | [ADR-003](003-postgres-rls-and-data-access.md), [ADR-004](004-sync-protocol-and-offline-engine.md), [ADR-005](005-route-time-and-money-invariants.md), [ADR-006 (Draft / Partial)](006-offline-security-and-private-vault-storage.md) |

> [!IMPORTANT]
> **Physical Android Execution Completed (`2026-12-03`, Xiaomi Redmi Note 13 Pro+ 5G, Android 16 / API 36, `WIRELESS_ADB`) — Pending `AC-AD-08` `200%` Font-Scale Resolution**: `AC-AD-01`–`AC-AD-07` **PASSED** on real hardware (Pass 1 APK SHA-256 `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4` and Pass 2 APK SHA-256 `a6fd20607cd56abcf89afe2044500c65e895ca9e6499cbcbcc41e6b3a6b1a574`, real KeyMint 2.0 TEE Keystore surviving `am force-stop` and cold device reboot `BOOT_COUNT 93 -> 94`, native SQLCipher `4.6.0 community`, both **Mode A** API isolation and **Mode B** genuine Airplane Mode / Wi-Fi-OFF offline create -> force-stop cold launch -> PostgreSQL 17 RLS sync -> offline cold read with `0` offline backend requests, matched correlation IDs, and `0` app-scoped JWT leaks). On **`AC-AD-08`**: clean teardown passed and **TalkBack was explicitly removed from `AC-AD-08` and app scope by product-owner decision (`2026-12-03`)**, but **`200%` font-scale clipping reappeared** on HyperOS/Android 16 and remains **OPEN** prior to declaring `GATE-A-PASSED`.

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
2. **Loopback & Transport Security**: `apps/mobile/src/bootstrap/config.ts` strictly requires `https://` for `staging` and `production`, permitting `http://` **only** on local loopback (`127.0.0.1`, `localhost`, `::1`, `10.0.2.2`) when `EXPO_PUBLIC_ENVIRONMENT=local`. Physical Android development runs connect over **Android 11+ TLS Wireless Debugging (`WIRELESS_ADB`)** (or USB where permitted) with `adb reverse tcp:8000 tcp:8000` during online phases (debug-only `networkSecurityConfig`, zero global `usesCleartextTraffic`), and separate **Mode A** (`adb reverse --remove tcp:8000` while wireless ADB remains connected) from **Mode B** (genuine Airplane Mode / Wi-Fi-OFF using an embedded-JS debuggable APK so cold launches succeed without Metro).
3. **Token vs Keystore Payload Separation (Hardware Finding)**: Physical Android execution verified that 2048-bit RS256 Bearer JWTs (~650 bytes) MUST remain on `SecureTokenStore` (`expo-secure-store`, `WHEN_UNLOCKED_THIS_DEVICE_ONLY`, up to Android's 2048 B limit) rather than `OFFSEC-01`'s `<= 512` B `KeyVaultPort` reserved strictly for cryptographic keys (`device_root_key`, `account_kek`, `scope_dek`, `sqlcipher_db_key`).
4. **Physical-Device Closure Gate & Android 16 Edge-to-Edge**: `ADR-002` and `ARCH-01` require `validateCombinedAndroidClosureEvidence()` evidence across `AC-AD-01`–`AC-AD-08`. Production `R1.0` screens MUST enforce `react-native-safe-area-context` edge-to-edge insets and `200%` font-scale non-clipping layout on Android 15/16 (`API 35+`).

## 4. Current Evidence & Remaining Gaps (`2026-12-03`)

- **Verified on Physical Android (`Xiaomi Redmi Note 13 Pro+ 5G`, Android `16` / `API 36`, HyperOS `OS3.0.302.0.WNOMIXM`, `WIRELESS_ADB`)**:
  - **`AC-AD-01`–`AC-AD-07` PASSED** (see [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md)): strict preflight exit `0`, embedded-JS debuggable `arm64-v8a` APK (`6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4`), `GET /api/v1/me` `200` via real KeyMint 2.0 TEE Keystore JWT surviving `am force-stop`, native SQLCipher `4.6.0 community`, **Mode A** API isolation (`delta = 0` on offline create & offline read), **Mode B** genuine Airplane Mode / Wi-Fi-OFF offline create (`2` trips, `delta = 0`) -> PostgreSQL 17 RLS sync (`4` rows confirmed via `psql`) -> genuine Airplane Mode cold read (`Synced (v1)`, `delta = 0`), matched server JSON correlation IDs + `/metrics`, and `0` JWT leaks across `1,714` app-scoped `logcat` lines and `33` server JSON log lines.
- **Open / Deferred Gaps (for Technical Review)**:
  - **`AC-AD-08` (`PARTIAL / OPEN` — Font-Layout Fix Prepared on Host; Physical Re-Verification `PENDING`)**: Clean teardown passed and **TalkBack was explicitly removed from `AC-AD-08` and app scope by product-owner decision (`2026-12-03`)**. On Pass 2, `200%` font-scale clipping reappeared on HyperOS/Android 16; a targeted Fabric/HyperOS font-layout correction (`closureFontLayout.ts` + `ClosureHarnessApp.tsx` — explicit Android `sans-serif`, zero vertical `flexShrink: 1`, omitted fixed `lineHeight`, soft-break tokens, stacked status fields, and `(fontScale, width)`-keyed `ScrollView`) is now prepared and verified on host (`closureHarnessLayout.test.tsx` + Metro Android bundle), with **physical-device APK rebuild & visual `200%` verification explicitly `PENDING`** until the phone is available. Gate A remains **OPEN**.
  - **iOS physical-device validation** remains deferred to macOS / EAS + physical iOS hardware.

## 5. Consequences & Rollback Path

- **Consequences**: Managed `app.json` stays clean and lightweight until device validation or `OFFSEC-01` adds native SQLCipher/backup config plugins; no throwaway `apps/mobile/android/` artifacts or spike UI routes pollute `main`.
- **Rollback path**: Because `apps/mobile/src/` keeps `SqliteAdapter`, `TokenStore`, and `createTravelPartnerApiClient` behind clean interfaces and no production `android/` tree is committed yet, switching native SQLite encryption libraries (`OFFSEC-01`) or moving from local Gradle to EAS internal builds carries minimal migration cost.
