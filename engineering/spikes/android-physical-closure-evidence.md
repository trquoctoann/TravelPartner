# Sprint 0 Physical Android Closure Evidence: `ARCH-01`, `OFFSEC-01`, and `DOC-00`

| Attribute | Value |
| --- | --- |
| Date / Wall-Clock Window | `2026-12-03 14:39–16:48 +07:00` (Windows 11 company-managed host `win32`) |
| Accepted Host Baseline | `b8659f7` (with review follow-ups fixing P2 #1 fail-closed startup bootstrap and P2 #2 cold device-reboot proof) |
| Transport & Build Path | **`WIRELESS_ADB`** (Android 11+ TLS Wireless Debugging; USB prohibited on host) + **Local Embedded-JS Debuggable Internal APK** (`build-closure-apk.mjs`, Gradle `8.10.2`) |
| Physical Device Verified | **Xiaomi Redmi Note 13 Pro+ 5G** (`model: 23090RA98G`, `product: zircon_global`, `device: zircon`, `abi: arm64-v8a`, `1220x2712`, `480 dpi`) |
| Device OS / Build | **Android `16` (`API 36`)**, HyperOS `OS3.0.302.0.WNOMIXM` (`V816`), Display ID `BP2A.250605.031.A3`, Fingerprint `Redmi/zircon_global/zircon:16/BP2A.250605.031.A3/OS3.0.302.0.WNOMIXM:user/release-keys` |
| Isolated APK Artifacts | Pass 1 (Mode A/B + DOC-00 + disk/logcat audit): `57,548,598` B, SHA-256 `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4`.<br>Pass 2 (P2 #1 fail-closed corrupt-report recovery + P2 #2 `BOOT_COUNT` cold-reboot non-reprovisioning verification + `SafeAreaView` update): `57,553,574` B, SHA-256 `a6fd20607cd56abcf89afe2044500c65e895ca9e6499cbcbcc41e6b3a6b1a574`. |
| Host Tooling | JDK `17.0.12 LTS` (`C:\Program Files\Java\jdk-17`), Android SDK `D:\Android\Sdk` (`platforms;android-35`, `build-tools;35.0.0` & `34.0.0`, `cmake;3.22.1`, `ndk;26.1.10909125`), ADB `1.0.41` (`37.0.3-16887417`), Node `v21.4.0`, Python `3.14.3`, Docker `29.9.3` |
| Data & Secret Hygiene | Strictly synthetic fixtures (`Kyoto Mode-A Isolation Trip`, `Sapporo Mode-B Airplane Trip`, `Synthetic Shared Closure Trip`, `SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, synthetic `%PDF-1.4`). Zero pairing codes, JWTs, grant tokens, or admin secrets committed. |
| Related ADRs | [ADR-002 (Draft — Ready for Review; AC-AD-08 200% Font-Scale Open)](../adr/002-mobile-native-architecture-and-local-storage.md), [ADR-006 (Proposed — All 8 Hardware Checks Verified; Ready for Sign-Off)](../adr/006-offline-security-and-private-vault-storage.md) |
| Prior Evidence | [ARCH-01 Physical Plan](arch-01-physical-device-plan.md), [ARCH-01 Prior Blocked Evidence](arch-01-physical-device-evidence.md), [OFFSEC-01 & DOC-00 Host Evidence](offsec-01-doc-00-evidence.md) |
| Overall Closure Verdict | **PHYSICAL ANDROID EXECUTION VERIFIED ON REDMI NOTE 13 PRO+ 5G (`WIRELESS_ADB`): `OFFSEC-01` & `DOC-00` `8/8 PASSED` (`AC-HD-01`–`AC-HD-08`, INCLUDING COLD DEVICE REBOOT `BOOT_COUNT 93 -> 94` WITHOUT REPROVISIONING AND LIVE CORRUPT-REPORT WIPE RECOVERY); `ARCH-01` `7/8 PASSED` (`AC-AD-01`–`AC-AD-07`); `AC-AD-08` REMAINS `PARTIAL / OPEN` (TalkBack removed by explicit product-owner decision `2026-12-03`; teardown passed; `200%` font-scale clipping reappeared on HyperOS/Android 16). `GATE-A-PASSED` NOT YET DECLARED PENDING `AC-AD-08` `200%` FONT-SCALE RESOLUTION AND TECHNICAL REVIEW.** |

> [!IMPORTANT]
> **Strict Honesty & Scope Disclosure**:
> 1. **Both review P2 findings from `962d063 -> 9a66984` are resolved and proven on hardware**:
>    - **P2 #1 (corrupt diagnostic JSON vs wipe recovery)**: `runFailClosedClosureBootstrap()` ([closureStartupBootstrap.ts](../../apps/mobile/tests/spike_android_closure/closureStartupBootstrap.ts)) executes `ExpoEncryptedFileVault.recoverPendingWipes()` unconditionally **before** reading any diagnostic file, resets malformed diagnostic JSON cleanly in an isolated `try/catch`, and writes `closure_device_report.json` atomically (`tmp -> moveAsync`). Verified both in Jest and live on the Redmi Note 13 Pro+ 5G.
>    - **P2 #2 (`AC-HD-01` cold device reboot without reprovisioning)**: Verified live on the Redmi Note 13 Pro+ 5G across a genuine full device reboot (`Settings.Global.BOOT_COUNT` **`93 -> 94`**) — existing `device_root_key` fingerprint unchanged (`fe9ecf33de2e77c9c520ef3bf60c22ec39246acb5a89abea61f827bfabe6898f`), existing `AndroidKeyStore` probe & `expo-secure-store` TEE keys persisted, existing SQLCipher DB reopened via `createIfMissing: false` (`integrity_check = ok`, 2 `Synced (v1)` trips), and existing encrypted `.enc` cache blob decrypted via `createIfMissing: false` with SHA-256 match.
> 2. **`AC-AD-08` remains `PARTIAL / OPEN`**:
>    - **TalkBack**: Explicitly removed from `AC-AD-08` and mobile app requirements by product-owner decision on `2026-12-03`.
>    - **`200%` font scale**: Even after adopting `react-native-safe-area-context` (`SafeAreaProvider` + `SafeAreaView`, verified `122..2664` insets via `uiautomator`) and removing `ScrollView` `gap`, **`200%` font-scale clipping reappeared** on the Xiaomi Redmi Note 13 Pro+ 5G (`HyperOS V816` / `Android 16`; normal `1.0x` scale rendered cleanly). `AC-AD-08` is kept explicitly open rather than falsely marked passed.
> 3. **Hardware Keystore capability nuance**: This device exposes `android.hardware.hardware_keystore=200` (KeyMint 2.0 **TEE**, `TRUSTED_ENVIRONMENT`) and does **not** have a dedicated StrongBox chip (`hasStrongBoxFeature=false`). Both the `AndroidKeyStore` probe key and `expo-secure-store`'s real backing key were verified inside secure hardware (`TRUSTED_ENVIRONMENT`, `isInsideSecureHardware=true`).

## 1. Wireless ADB Pairing, Device Verification, and Preflight (`AC-AD-01`)

- Permitted local Android SDK tooling was installed outside the repository into `D:\Android\Sdk` (`cmdline-tools/latest`, `platform-tools` ADB `37.0.3-16887417`, `platforms;android-35`, `build-tools;35.0.0`, `cmake;3.22.1`, `ndk;26.1.10909125`).
- Wireless TLS debugging pairing succeeded (`adb pair 10.4.4.246:<PAIRING_PORT>`, code omitted from records); connections used the separate main Wireless debugging endpoints reported by the phone (`10.4.4.246:45071` -> `46825` -> `35905` in Pass 1; `10.4.4.246:43433` -> `36633` across the cold reboot in Pass 2), with `-s <SELECTED_SERIAL>` on every command.
- Live `node apps/mobile/tests/spike_android_closure/run-android-closure.mjs --strict` exited **`0`** (`overall_status: "READY_FOR_PHYSICAL_DEVICE"`, `transport: "WIRELESS_ADB"`, `blocking_codes: []`).

| Device Property (`adb -s <SERIAL> shell getprop`) | Observed Physical Value |
| --- | --- |
| `ro.product.manufacturer` | `Xiaomi` |
| `ro.product.marketname` / `ro.product.model` | `Redmi Note 13 Pro+ 5G` (`23090RA98G`) |
| `ro.product.device` / `ro.product.product` | `zircon` / `zircon_global` |
| `ro.build.version.release` / `ro.build.version.sdk` | Android `16` / API `36` |
| `ro.build.version.incremental` / `ro.miui.ui.version.name` | `OS3.0.302.0.WNOMIXM` / `V816` |
| `ro.build.display.id` | `BP2A.250605.031.A3` |
| `ro.build.fingerprint` | `Redmi/zircon_global/zircon:16/BP2A.250605.031.A3/OS3.0.302.0.WNOMIXM:user/release-keys` |
| `ro.product.cpu.abi` / Display | `arm64-v8a` / `1220x2712`, `480 dpi` |
| `pm list features` (security/keystore) | `android.hardware.hardware_keystore=200`, `android.hardware.keystore.app_attest_key`, `android.hardware.security.model.compatible` (no StrongBox feature) |

## 2. Isolated Embedded-JS Debuggable APK Builds & Installation (`AC-AD-02`)

Built via [build-closure-apk.mjs](../../apps/mobile/tests/spike_android_closure/build-closure-apk.mjs) applying [withAndroidClosureSecurity.cjs](../../apps/mobile/tests/spike_android_closure/withAndroidClosureSecurity.cjs) (`embedClosureApp: true`, `abiFilter: "arm64-v8a"`) on top of [ClosureHarnessApp.tsx](../../apps/mobile/tests/spike_android_closure/ClosureHarnessApp.tsx), [closureStartupBootstrap.ts](../../apps/mobile/tests/spike_android_closure/closureStartupBootstrap.ts), [closureAppEntry.ts](../../apps/mobile/tests/spike_android_closure/closureAppEntry.ts), and [nativeAndroidCrypto.ts](../../apps/mobile/tests/spike_android_closure/nativeAndroidCrypto.ts), automatically restoring `apps/mobile/package.json` and removing temporary `app.config.js` and `apps/mobile/android/`:

- **Pass 1 APK SHA-256**: `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4` (`57,548,598` bytes)
- **Pass 2 APK SHA-256** (P2 #1 + P2 #2 + `SafeAreaView` update): `a6fd20607cd56abcf89afe2044500c65e895ca9e6499cbcbcc41e6b3a6b1a574` (`57,553,574` bytes)
- **Embedded JS**: `assets/index.android.bundle` (`~1.08 MB` Hermes bytecode) + `getUseDeveloperSupport() = false` so cold launches work with Wi-Fi OFF, Airplane Mode ON, Wireless ADB disconnected, and zero Metro server
- **Compiled Native SQLCipher**: `lib/arm64-v8a/libexpo-sqlite.so` (`2,275,104` bytes; ELF symbols verified for `cipher_version`, `sqlcipher`, and OpenSSL libraries)
- **Built APK Manifest (`aapt2 dump xmltree`) & Live Device `dumpsys package`**:
  - `android:debuggable="true"` (`run-as com.travelpartner.mobile` verified)
  - `android:allowBackup="false"` (`ALLOW_BACKUP` absent in `dumpsys package` `pkgFlags=[ DEBUGGABLE HAS_CODE ALLOW_CLEAR_USER_DATA ]`)
  - `android:fullBackupContent="@xml/tp_backup_rules"`, `android:dataExtractionRules="@xml/tp_data_extraction_rules"`, `android:networkSecurityConfig="@xml/tp_debug_network_security_config"`
  - **Zero** global `android:usesCleartextTraffic`
- **Wireless installation note**: HyperOS Security Center rejected silent `adb install` (`INSTALL_FAILED_USER_RESTRICTED` despite `persist.security.adbinstall=1`); each verified APK was pushed wirelessly via `adb -s <SERIAL> push` to `/sdcard/Download/tp-closure-debug.apk`, installed via Android Package Installer by the user, and immediately deleted from Downloads.

## 3. Separated Offline Verification Evidence (`ARCH-01`: Mode A vs Mode B)

### Mode A — API Isolation While Wireless ADB Remained Connected (`10.4.4.246:45071`)

| Phase | Procedure & Isolation Proof | Observed Result |
| --- | --- | --- |
| **Online Sign-In (`AC-AD-03`)** | `adb reverse tcp:8000 tcp:8000` active; runtime seed piped via `run-as` stdin, stored in `expo-secure-store`, seed file immediately deleted (`runtime_seed_deleted: true`). | `GET /api/v1/me` `200` (`closure-alpha-91fa864c`, `mob-closure-me-39e2ca1b`); SQLCipher `4.6.0 community` opened (`integrity_check = ok`); persisted across `am force-stop` cold reopen. |
| **Mode A Offline Create & Cold Restart (`AC-AD-04`)** | `adb reverse --remove tcp:8000`; `adb reverse --list` confirmed empty (`tcp_8000_absent: true`). Backend `CLIENT_REQUEST_COUNT` before = `2`. Created `Kyoto Mode-A Isolation Trip` (`00000000-0000-4000-8000-aa3bdbd7bb70`), ran `am force-stop`, cold relaunched. | API probe returned **`OFFLINE`**; trip persisted across `am force-stop` as **`Pending sync (v0)`**; backend `CLIENT_REQUEST_COUNT` after = `2` (**`delta = 0`**). |
| **Mode A Online Sync (`AC-AD-05`)** | Restored `adb reverse tcp:8000 tcp:8000`; executed `sync_online`. | `sync_status: "OK"`; `Kyoto Mode-A Isolation Trip` transitioned to **`Synced (v1)`** and pulled `Synthetic Shared Closure Trip` (`Synced (v1)`); confirmed committed in PostgreSQL 17 `travel_partner_test` via `psql`. |
| **Mode A Offline Cold Read (`AC-AD-06`)** | Removed `adb reverse --remove tcp:8000` (`adb reverse --list` empty). Backend `CLIENT_REQUEST_COUNT` before = `11`. Ran `am force-stop` + cold launch. | Both synced trips read strictly offline from native SQLCipher; backend `CLIENT_REQUEST_COUNT` after = `11` (**`delta = 0`**). |

### Mode B — Genuine Offline Device Operation (Airplane Mode / Wi-Fi OFF, Embedded JS)

| Phase | Procedure & Isolation Proof | Observed Result |
| --- | --- | --- |
| **Mode B Offline Create & Cold Launch (`AC-AD-04`)** | Pre-Mode-B `CLIENT_REQUEST_COUNT = 11`, `tcp:8000` removed. User enabled **Airplane Mode ON / Wi-Fi OFF** (Wireless ADB disconnected), created two `Sapporo Mode-B Airplane Trip` entries (`00000000-0000-4000-8000-11f8b5c74f8a`, `00000000-0000-4000-8000-1b720687328e`), force-stopped the app, and cold-relaunched strictly offline from the embedded JS bundle (`launchCount` incremented to `14`). | Both trips persisted as **`Pending sync (v0)`** (`modeBOfflineProbeStatus: "OFFLINE"`). After Wi-Fi restored and Wireless ADB reconnected on `10.4.4.246:46825`, backend `CLIENT_REQUEST_COUNT` was still **`11`** (**`delta = 0`**). |
| **Mode B Online Sync (`AC-AD-05`)** | Restored `adb -s 10.4.4.246:46825 reverse tcp:8000 tcp:8000`; executed `sync_online`. | `sync_status: "OK"`; all 4 trips (including both `Sapporo Mode-B Airplane Trip` entries) transitioned to **`Synced (v1)`** and were verified committed in PostgreSQL 17 `public.spike_sync_trips` (`4` rows) under `tp_app` RLS. Post-sync `CLIENT_REQUEST_COUNT = 15`. |
| **Mode B Offline Cold Read (`AC-AD-06`)** | Removed `tcp:8000`. User enabled **Airplane Mode ON / Wi-Fi OFF** again (Wireless ADB disconnected), force-stopped the app, and cold-relaunched strictly offline (`launchCount 15 -> 17`). | All 4 trips remained visible as **`Synced (v1)`** strictly offline. After reconnecting Wireless ADB on `10.4.4.246:35905`, backend `CLIENT_REQUEST_COUNT` was still **`15`** (**`delta = 0`**). |

## 4. Pass 2 Hardware Proofs: Cold Device Reboot (`AC-HD-01`) & Corrupt-Report Wipe Recovery (P2 #1)

| Verification | Pre-State (`10.4.4.246:43433`) | Post-Event Observed Result (`10.4.4.246:36633`) | Verdict |
| --- | --- | --- | --- |
| **P2 #1: Corrupt Diagnostic JSON + Pending Wipe Recovery** | Account B interrupted wipe staged (`AFTER_KEY_DESTROY`, `pending_wipe_journal.json` present); truncated JSON `{"launchCount": 99, "trunc` injected into `files/closure_device_report.json`; `am force-stop` executed. | Cold launch executed `runFailClosedClosureBootstrap()` -> `recoverPendingWipes()` ran **first** (`wipe-native-20af211067dc`, `filesRemoved=2`, `remainingPendingWipes=0`), purged Account B DB & Vault dir (`accountB_db_purged=true`, `accountB_dir_purged=true`), and cleanly reset the corrupt diagnostic file (`diagnosticReportRecoveredFromCorruption=true`). | **PASS** |
| **P2 #2 / `AC-HD-01`: Cold Device Reboot Without Reprovisioning** | `Settings.Global.BOOT_COUNT = 93`; `deviceRootKeyFingerprintPre = fe9ecf33de2e77c9c520ef3bf60c22ec39246acb5a89abea61f827bfabe6898f`; native SQLCipher `tp_acct_84bb3e132a7c0528.db` (`4.6.0 community`, `16:37` mtime, 2 `Synced (v1)` trips); encrypted blob `675418173c3e004647d097084238ac7b.enc` (`sha256: d86eebf830552deea6586dad23fbcb443950d057cc93ad5142b1a38b08e8e94f`); `tcp:8000` removed. | User executed full phone **Restart / Reboot**, unlocked screen, opened app, and ran `reopen_cold` strictly with **`createIfMissing: false`**:<br>• OS `adb shell settings get global boot_count` = **`94`** (`preRebootBootCount: 93 -> postRebootBootCount: 94`, `bootCountIncremented: true`)<br>• `deviceRootKeyFingerprintPost` === `deviceRootKeyFingerprintPre` (`keysReopenedWithoutReprovisioning: true`)<br>• `probeKeyPersistedAcrossReboot: true` (`TRUSTED_ENVIRONMENT`), `secureStoreKeySecurityLevel: "TRUSTED_ENVIRONMENT"`, `secureStoreKeyInsideSecureHardware: true`<br>• `sqlcipherReopenedWithoutReprovisioning: true` (exact `16:37` DB reopened at `16:43`, `4.6.0 community`, `integrity_check = ok`, 2 `Synced (v1)` trips)<br>• `encryptedBlobDecryptedAfterReboot: true` (`675418173c3e004647d097084238ac7b.enc`, SHA-256 verified)<br>• Post-reboot logout/revocation wiped `3` keys + token (`postRevokeSyncStatus=403`, `postRevokeVaultStatus=403`); `0` app-scoped `logcat --uid=10247` secret leaks. | **PASS** |

## 5. Acceptance Matrices (`AC-AD-01`–`AC-AD-08` & `AC-HD-01`–`AC-HD-08`)

### `ARCH-01` Physical Android Functional Matrix

| ID | Criterion | Status | Observed Physical Evidence / Notes |
| --- | --- | --- | --- |
| `AC-AD-01` | Local preflight passes JDK 17+, Android SDK API 35, Build-Tools 35, `adb`, and >= 1 authorized physical Android device | **PASS** | `run-android-closure.mjs --strict` exit `0` (`WIRELESS_ADB`, Xiaomi Redmi Note 13 Pro+ 5G, Android 16 / API 36). |
| `AC-AD-02` | Isolated debuggable embedded-JS APK built with `withAndroidClosureSecurity.cjs` and installed on physical phone | **PASS** | Pass 1 SHA-256 `6d465270...` & Pass 2 SHA-256 `a6fd2060...`; embedded `assets/index.android.bundle`, compiled `libexpo-sqlite.so`, `run-as` verified. |
| `AC-AD-03` | Bearer JWT stored in real Android Keystore (`expo-secure-store`) authenticates `GET /api/v1/me` over `adb reverse tcp:8000` | **PASS** | `200` (`closure-alpha-91fa864c`, `mob-closure-me-39e2ca1b`), seed deleted, JWT & DB key survived `am force-stop` and cold reboot. |
| `AC-AD-04` | Offline Trip creation & cold restart verified under both Mode A (API isolation, `delta=0`) and Mode B (genuine Airplane Mode, `delta=0`) | **PASS** | Mode A `delta=0` (`2->2`, `Kyoto Mode-A Isolation Trip`); Mode B `delta=0` (`11->11`, 2 `Sapporo Mode-B Airplane Trip` entries persisted across force-stop). |
| `AC-AD-05` | Online sync commits offline Trips to PostgreSQL 17 (`tp_app` RLS) and transitions UI to `Synced` | **PASS** | Mode A & Mode B trips committed in `travel_partner_test` `public.spike_sync_trips` (`4` rows verified via `psql`), UI `Synced (v1)`. |
| `AC-AD-06` | Offline cold-restart read of synced Trips verified under both Mode A (`delta=0`) and Mode B (genuine Airplane Mode, `delta=0`) | **PASS** | Mode A `delta=0` (`11->11`); Mode B `delta=0` (`15->15`, `launchCount 15->17`, all 4 trips read `Synced (v1)`). |
| `AC-AD-07` | Server JSON logs + `/metrics` record matched correlation IDs with `0` JWT leaks in app-scoped `adb logcat` and server logs | **PASS** | Matched correlation IDs (`mob-closure-me-39e2ca1b`, `mob-sync-9faa64-2/4/6`, `mob-doc00-up-6ddd85`, `mob-sync-e6b464-2/4/5/7`) in `33` JSON server log lines + `/metrics`; `0` JWT leaks across `1,714` app-scoped `logcat --uid=10429` lines (Pass 1), app-scoped `logcat --uid=10247` (Pass 2), and server logs. |
| `AC-AD-08` | `200%` font-scale sanity pass and clean teardown *(TalkBack removed by explicit product-owner decision `2026-12-03`)* | **PARTIAL / OPEN** | **Teardown PASSED** (`adb reverse` cleared, server stopped, spike Alembic downgraded to `base`, `travel_partner` dev DB verified untouched, Docker stopped). **TalkBack**: **Removed by explicit product-owner decision (`2026-12-03`)**. **Open gap**: **`200%` font-scale clipping reappeared** on Xiaomi Redmi Note 13 Pro+ 5G (`HyperOS V816` / `Android 16`) even after `SafeAreaProvider`/`SafeAreaView` (`122..2664` insets confirmed) and `ScrollView` `gap` removal; normal `1.0x` scale displays cleanly. |

### `OFFSEC-01` & `DOC-00` Physical Android Hardware Security Matrix

| ID | Criterion | Status | Observed Physical Evidence |
| --- | --- | --- | --- |
| `AC-HD-01` | Hardware Android Keystore capability verified via `KeyInfo` and persists across **both `am force-stop` and cold device reboot** without reprovisioning | **PASS** | `hasHardwareKeystoreFeature=true` (`hardware_keystore=200` KeyMint 2.0), `hasStrongBoxFeature=false`; `KeyInfo.securityLevel="TRUSTED_ENVIRONMENT"` (`isInsideSecureHardware=true`) on BOTH probe key and `expo-secure-store` backing key; survived `am force-stop` AND full cold reboot (**`BOOT_COUNT 93 -> 94`**) reopening existing `device_root_key` (unchanged fingerprint `fe9ecf33...`), existing SQLCipher DB, and existing `.enc` blob strictly with `createIfMissing: false`. |
| `AC-HD-02` | Native SQLCipher `.db` header is not plaintext `"SQLite format 3"` and raw flash scan finds `0` synthetic secrets | **PASS** | `PRAGMA cipher_version = "4.6.0 community"`, `integrity_check = "ok"`; first 16 bytes of `files/SQLite/tp_acct_2e81665848037419.db` = `b1 5a b1 09 36 29 8d 17 b5 a3 80 95 12 f1 7e 13`; `0` plaintext matches across `.db` files. |
| `AC-HD-03` | Encrypted `.enc` Vault file cache contains `0` raw PDF/PNG magic bytes or synthetic PII | **PASS** | Inspected `.enc` blobs via `run-as`: `0` matches for `%PDF-1.4`, `SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, or `SYNTH-BRAVO-ISOLATION`. |
| `AC-HD-04` | Account isolation, interrupted-wipe crash recovery (including under corrupt diagnostic JSON) after real `am force-stop`, and logout/remote-session revocation cleanup | **PASS** | Distinct account dirs; cross-account `.enc` transplant rejected (`DECRYPTION_OR_INTEGRITY_FAILED`); interrupted wipe recovered cleanly after real `am force-stop` both with intact report (`wipe-native-0187bf7d556b`) and with deliberately truncated `closure_device_report.json` (`wipe-native-20af211067dc`); remote session revocation (`POST /_spike/v1/vault/sessions/revoke-all` `200`, post-revoke sync `403`, post-revoke Vault `403`) wiped keys, token, SQLCipher DB, and Vault dir cleanly. |
| `AC-HD-05` | Built APK manifest & live OS package flags enforce `allowBackup="false"`, `data_extraction_rules`, and zero global cleartext | **PASS** | Verified in both `aapt2 dump xmltree` (Pass 1 & Pass 2 APKs) and live Android 16 `dumpsys package`: `allowBackup=false`, `@xml/tp_backup_rules`, `@xml/tp_data_extraction_rules`, `@xml/tp_debug_network_security_config`, zero `usesCleartextTraffic`. |
| `AC-HD-06` | `FLAG_SECURE` hides app-switcher thumbnails and blocks screen capture | **PASS** | Verified both programmatically (`flagSecureEnabledOnWindow=true`) and visually on the Redmi Note 13 Pro+ 5G (Recent Apps preview blanked after ~1s; Android blocked screenshots). |
| `AC-HD-07` | Live `DOC-00` upload, cross-account IDOR `403`, short-lived grant download, encrypted cache, immediate revocation `403`, and local cache cleanup | **PASS** | Uploaded `doc-401fb1ced19144db` (`201`, `X-Original-Filename: passport.pdf`) -> Account B IDOR `403` -> grant `200` -> download `200` -> `.enc` cache SHA-256 parity `true` -> revoke `200` -> unexpired grant replay `403` -> local `.enc` cache deleted (`true`). |
| `AC-HD-08` | App-scoped `adb logcat` and backend JSON logs contain `0` JWTs, grant tokens, signed URLs, passport numbers, PNRs, or filenames | **PASS** | `0` app-scoped leaks across Pass 1 (`1,714` `logcat --uid=10429` lines), Pass 2 (`logcat --uid=10247`), and all `33` structured backend JSON log lines. |

## 6. Remaining Gaps (Open for Review)

1. **`AC-AD-08` `200%` Font-Scale Clipping on HyperOS / Android 16 (`OPEN`)**:
   - Even after adding `react-native-safe-area-context` (`SafeAreaProvider` + `SafeAreaView`, verified `122..2664` bounds via `uiautomator`) and removing `ScrollView` `gap`, `200%` font-scale clipping reappeared on the Xiaomi Redmi Note 13 Pro+ 5G (`HyperOS V816` / Android 16). Needs targeted diagnosis (e.g., Xiaomi `MiSans` bold text width measurement in React Native Fabric vs explicit `fontFamily: "sans-serif"` / `lineHeight` / wrapping on `200%` scale) or an explicit requirement disposition before declaring Gate A passed.
   - *(TalkBack verification was explicitly removed from `AC-AD-08` and mobile app requirements by product-owner decision on `2026-12-03`.)*
2. **StrongBox Hardware Attestation**: Redmi Note 13 Pro+ 5G provides KeyMint 2.0 Hardware TEE (`TRUSTED_ENVIRONMENT`), not StrongBox (`hasStrongBoxFeature=false`). Hardware TEE satisfies `OFFSEC-01` (`AC-HD-01`); StrongBox remains opportunistic on hardware that advertises `FEATURE_STRONGBOX_KEYSTORE`.
3. **iOS Physical-Device Verification**: Keychain, SQLCipher, `NSURLIsExcludedFromBackupKey`, and Dynamic Type remain deferred to macOS / EAS + physical iOS hardware.
4. **`DOC-01` Production Vault Pipeline**: Resumable uploads, 150 MB per-trip quota, cloud bucket IAM/ACLs, and malware scanner replacing `ACCEPTED_UNSCANNED` remain scheduled prior to `R1.3`.
