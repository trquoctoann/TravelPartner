# ADR-002: Mobile Native Architecture, Local SQLite Repository, and Development Build (`ARCH-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-04` / `v1.0` |
| Status | **Accepted (R1 / Sprint 0 baseline)** — all 8 `ARCH-01` physical Android criteria (`AC-AD-01`–`AC-AD-08`) verified on Xiaomi Redmi Note 13 Pro+ 5G (`Android 16 / API 36`, `WIRELESS_ADB`); TalkBack removed from app scope by explicit product-owner decision (`2026-12-03`); iOS physical validation deferred to macOS/EAS + iOS hardware |
| Owners | Mobile + Tech Lead + QA |
| Spikes / Evidence | `ARCH-01` — [ARCH-01 & SYNC-01 Host Evidence](../spikes/arch-01-sync-01-evidence.md), [Physical Android Closure Plan](../spikes/arch-01-physical-device-plan.md), [ARCH-01 Prior Evidence](../spikes/arch-01-physical-device-evidence.md), [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md) |
| Related | [ADR-003 (Accepted)](003-postgres-rls-and-data-access.md), [ADR-004 (Accepted)](004-sync-protocol-and-offline-engine.md), [ADR-005 (Accepted)](005-route-time-and-money-invariants.md), [ADR-006 (Accepted)](006-offline-security-and-private-vault-storage.md) |

> [!IMPORTANT]
> **Physical Android Closure Verified (`2026-12-03` – `2026-12-04`, Xiaomi Redmi Note 13 Pro+ 5G, Android 16 / API 36, `WIRELESS_ADB`) — `GATE-A-PASSED`**: All 8 `ARCH-01` criteria (`AC-AD-01`–`AC-AD-08`) **PASSED** on real hardware across Pass 1 (`6d465270...`), Pass 2 (`a6fd2060...`), and Pass 4 (`9c0154822a5e5973c5cdb4bc3c7fb1f5416dbe8a2e753e3a097ed4f214c19b69`), covering KeyMint 2.0 TEE Keystore surviving `am force-stop` and cold device reboot (`BOOT_COUNT 93 -> 94`), native SQLCipher `4.6.0 community`, separated **Mode A** API isolation and **Mode B** genuine Airplane Mode / Wi-Fi-OFF offline sync (`delta = 0`), matched correlation IDs with `0` app-scoped JWT leaks, and **`AC-AD-08`** dynamic font scaling with zero clipping across both cold launches and live in-process Settings transitions (`1.45 -> 1.0 -> 1.45`, HyperOS Display Text Size XXL ceiling, corroborated by `uiautomator` bounds + `200%` host layout invariants; TalkBack removed by explicit product-owner decision `2026-12-03`).

## 1. Context and Decision Drivers

TravelPartner is mobile-first and must remain usable offline while traveling (`ASR-01`, `ASR-02`), requiring:

- **Native-capable offline storage & keystore**: Real on-device SQLite (migrating to encrypted SQLite / SQLCipher under `OFFSEC-01`) and OS-backed credential storage (`Android Keystore` / `iOS Keychain` via `expo-secure-store`), never browser `localStorage` or Expo Go sandbox assumptions.
- **API-only security boundary (`ADR-003`)**: Mobile clients talk exclusively to the FastAPI backend via typed OpenAPI contracts (`contracts/generated/openapi.d.ts`) and Bearer JWTs — zero direct PostgreSQL or object-storage write credentials in the app bundle.
- **Offline sync & preview parity (`ADR-004`, `ADR-005`)**: Local SQLite stores `server_base` + `pending_operations` + `entitlement_scopes`, while pure-TypeScript preview engines mirror backend Python domain rules (`ROUTE-01`, `TIME-01`, `MONEY-01`) against shared versioned JSON conformance fixtures.
- **Lean pet-project operability (`R-09`)**: Managed Expo config (`apps/mobile/app.json`) generates deterministic native projects (`expo prebuild`) for local USB debug builds or EAS internal development builds without maintaining hand-edited native templates in Sprint 0.

## 2. Options Considered

| Option | Summary | Trade-offs | Verdict |
| --- | --- | --- | --- |
| **Option A — React Native + Expo SDK 52 Native Development Build (`expo prebuild` / `expo run:android` or EAS internal APK)** | Managed `app.json` (`newArchEnabled: true`) with native `expo-router`, `expo-sqlite`, `expo-secure-store`, and SQLCipher/file-cache plugins added in `OFFSEC-01`/`DOC-00`. | Supports native SQLite/SQLCipher, OS Keystore, custom backup exclusion rules, and reproducible CI/local builds; requires Android SDK/JDK 17 or EAS + physical hardware for device validation. | **Accepted** |
| **Option B — Expo Go only** | Run JS inside the store Expo Go container. | Cannot load custom native security modules (`OFFSEC-01` SQLCipher / backup flags / custom Android manifest security settings) and cannot prove production native binary behavior. | **Rejected** |
| **Option C — PWA / Mobile Web** | Browser-based SPA with IndexedDB. | Fails `ASR-01` native-capable requirement, lacks Android Keystore / Keychain isolation, and suffers OS cache eviction under storage pressure during travel. | **Rejected** |
| **Option D — Bare React Native (no Expo config plugins)** | Hand-maintained `android/` and `ios/` native trees from Day 1. | Higher upgrade/maintenance cost for a solo pet project with no Gate A functional benefit over Expo CNG + prebuild. | **Rejected** |

## 3. Decision

1. **Runtime & Native Modules**: Standardize on **React Native `0.76.9` / Expo SDK `52`** (`newArchEnabled: true`, Android application ID `com.travelpartner.mobile`, deep-link scheme `travelpartner`) with `expo-router`, `expo-sqlite` (via the `SqliteAdapter` repository boundary in `apps/mobile/src/platform/database/sqlite.ts` so `OFFSEC-01` encryption plugs in cleanly), `expo-secure-store` (`SecureTokenStore`), `@tanstack/react-query`, and `i18next` (`en` default with externalized strings).
2. **Loopback & Transport Security**: `apps/mobile/src/bootstrap/config.ts` strictly requires `https://` for `staging` and `production`, permitting `http://` **only** on local loopback (`127.0.0.1`, `localhost`, `::1`, `10.0.2.2`) when `EXPO_PUBLIC_ENVIRONMENT=local`. Physical Android development runs connect over **Android 11+ TLS Wireless Debugging (`WIRELESS_ADB`)** (or USB where permitted) with `adb reverse tcp:8000 tcp:8000` during online phases (debug-only `networkSecurityConfig`, zero global `usesCleartextTraffic`), and separate **Mode A** (`adb reverse --remove tcp:8000` while wireless ADB remains connected) from **Mode B** (genuine Airplane Mode / Wi-Fi-OFF using an embedded-JS debuggable APK so cold launches succeed without Metro).
3. **Token vs Keystore Payload Separation (Hardware Finding)**: Physical Android execution verified that 2048-bit RS256 Bearer JWTs (~650 bytes) MUST remain on `SecureTokenStore` (`expo-secure-store`, `WHEN_UNLOCKED_THIS_DEVICE_ONLY`, up to Android's 2048 B limit) rather than `OFFSEC-01`'s `<= 512` B `KeyVaultPort` reserved strictly for cryptographic keys (`device_root_key`, `account_kek`, `scope_dek`, `sqlcipher_db_key`).
4. **Android 15/16 Edge-to-Edge & RN 0.76 Fabric Live Font-Scale Hardening (Hardware Finding)**: Production `R1.0` Android builds (`withAndroidSecurityHardening.cjs` in `R1.0-B3`) MUST enforce: (a) `react-native-safe-area-context` edge-to-edge insets, (b) explicit Android `fontFamily: "sans-serif"`, omitted fixed `lineHeight`, zero column-axis `flexShrink: 1`, and `\u200B` soft-break tokens (`fontLayout.ts`), and (c) `DisplayMetricsHolder.initDisplayMetrics(this)` + `ReactHost.reload("System fontScale changed")` in `MainActivity.kt` (`onCreate` and `onConfigurationChanged`) whenever process-wide `fontScale` changes, defeating React Native `0.76.9` Android Fabric's stale C++ `TextLayoutManager::textMeasureCache_` (`LayoutContext.fontSizeMultiplier = 1.0`) during live OS Settings transitions.

## 4. Verified Evidence & Deferred Scope (`2026-12-04`)

- **Verified on Physical Android (`Xiaomi Redmi Note 13 Pro+ 5G`, Android `16` / `API 36`, HyperOS `OS3.0.302.0.WNOMIXM`, `WIRELESS_ADB`)**:
  - **`AC-AD-01`–`AC-AD-08` PASSED** (see [Combined Physical Android Closure Evidence](../spikes/android-physical-closure-evidence.md)): strict preflight exit `0`, embedded-JS debuggable `arm64-v8a` APKs (Pass 1 `6d465270...`, Pass 2 `a6fd2060...`, Pass 4 `9c015482...`), `GET /api/v1/me` `200` via real KeyMint 2.0 TEE Keystore JWT surviving `am force-stop` and cold device reboot (`BOOT_COUNT 93 -> 94`), native SQLCipher `4.6.0 community`, **Mode A** API isolation (`delta = 0` on offline create & offline read), **Mode B** genuine Airplane Mode / Wi-Fi-OFF offline create (`2` trips, `delta = 0`) -> PostgreSQL 17 RLS sync (`4` rows confirmed via `psql`) -> genuine Airplane Mode cold read (`Synced (v1)`, `delta = 0`), matched server JSON correlation IDs + `/metrics`, `0` JWT leaks across `1,714` app-scoped `logcat` lines and `33` server JSON log lines, clean teardown, and **`AC-AD-08`** dynamic font scaling verified with **zero clipping** visually and via live `uiautomator` dumps across both cold launches and live in-process Settings transitions **`1.45 -> 1.0 -> 1.45`** (`launch #7`, HyperOS Display Text Size XXL ceiling `font_scale = 1.45`; `78px` status values vs prior stale `53px`), paired with `200%` (`fontScale = 2.0`, `maxFontSizeMultiplier = 2`) host RNTL/width verification on `360dp` and `407dp`. TalkBack screen-reader verification was explicitly removed from app scope by product-owner decision (`2026-12-03`).
- **Deferred Scope**:
  - **iOS physical-device validation** remains deferred to macOS / EAS + physical iOS hardware.

## 5. Consequences & Rollback Path

- **Consequences**: Managed `app.json` stays clean and lightweight until device validation or `OFFSEC-01` adds native SQLCipher/backup config plugins; no throwaway `apps/mobile/android/` artifacts or spike UI routes pollute `main`.
- **Rollback path**: Because `apps/mobile/src/` keeps `SqliteAdapter`, `TokenStore`, and `createTravelPartnerApiClient` behind clean interfaces and no production `android/` tree is committed yet, switching native SQLite encryption libraries (`OFFSEC-01`) or moving from local Gradle to EAS internal builds carries minimal migration cost.
