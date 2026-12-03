# Sprint 0 Physical Android Closure Evidence: `ARCH-01`, `OFFSEC-01`, and `DOC-00`

| Attribute | Value |
| --- | --- |
| Date / Wall-Clock Window | `2026-12-03 14:39–16:09 +07:00` (Windows 11 company-managed host `win32`) |
| Accepted Host Baseline | `b8659f7` |
| Transport & Build Path | **`WIRELESS_ADB`** (Android 11+ TLS Wireless Debugging; USB prohibited on host) + **Local Embedded-JS Debuggable Internal APK** (`build-closure-apk.mjs`, Gradle `8.10.2`) |
| Physical Device Verified | **Xiaomi Redmi Note 13 Pro+ 5G** (`model: 23090RA98G`, `product: zircon_global`, `device: zircon`, `abi: arm64-v8a`) |
| Device OS / Build | **Android `16` (`API 36`)**, HyperOS `OS3.0.302.0.WNOMIXM` (`V816`), Display ID `BP2A.250605.031.A3`, Fingerprint `Redmi/zircon_global/zircon:16/BP2A.250605.031.A3/OS3.0.302.0.WNOMIXM:user/release-keys` |
| Isolated APK Artifact | `com.travelpartner.mobile` (`arm64-v8a`, `57,548,598` bytes, SHA-256 `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4`; embedded `assets/index.android.bundle` `1,080,344` bytes; `lib/arm64-v8a/libexpo-sqlite.so` `2,275,104` bytes) |
| Host Tooling | JDK `17.0.12 LTS` (`C:\Program Files\Java\jdk-17`), Android SDK `D:\Android\Sdk` (`platforms;android-35`, `build-tools;35.0.0` & `34.0.0`, `cmake;3.22.1`, `ndk;26.1.10909125`), ADB `1.0.41` (`37.0.3-16887417`), Node `v21.4.0`, Python `3.14.3`, Docker `29.9.3` |
| Data & Secret Hygiene | Strictly synthetic fixtures (`Kyoto Mode-A Isolation Trip`, `Sapporo Mode-B Airplane Trip`, `Synthetic Shared Closure Trip`, `SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, synthetic `%PDF-1.4`). Zero pairing codes, JWTs, grant tokens, or admin secrets committed. |
| Related ADRs | [ADR-002 (Draft — Ready for Review; AC-AD-08 Open)](../adr/002-mobile-native-architecture-and-local-storage.md), [ADR-006 (Proposed — Ready for Review)](../adr/006-offline-security-and-private-vault-storage.md) |
| Prior Evidence | [ARCH-01 Physical Plan](arch-01-physical-device-plan.md), [ARCH-01 Prior Blocked Evidence](arch-01-physical-device-evidence.md), [OFFSEC-01 & DOC-00 Host Evidence](offsec-01-doc-00-evidence.md) |
| Overall Closure Verdict | **PHYSICAL ANDROID EXECUTION COMPLETED ON REDMI NOTE 13 PRO+ 5G (`WIRELESS_ADB`): `OFFSEC-01` & `DOC-00` PASSED (`8/8`: `AC-HD-01`–`AC-HD-08`); `ARCH-01` CORE NATIVE, MODE A, & MODE B OFFLINE SYNC PASSED (`7/8`: `AC-AD-01`–`AC-AD-07`); `AC-AD-08` REMAINS `PARTIAL / OPEN` (`200%` font-scale clipping observed on Android 16; TalkBack `NOT RUN` by user opt-out). SUBMITTED FOR TECHNICAL REVIEW BEFORE DECLARING `GATE-A-PASSED`.** |

> [!IMPORTANT]
> **Strict Honesty & Scope Disclosure**:
> 1. All core functional, offline sync (both Mode A API isolation and Mode B genuine Airplane Mode / Wi-Fi-OFF), hardware TEE Keystore, native SQLCipher `4.6.0 community`, encrypted `.enc` cache, account isolation, interrupted-wipe recovery, backup exclusion, `FLAG_SECURE`, live `DOC-00`, and zero-leak log audits executed on the physical **Xiaomi Redmi Note 13 Pro+ 5G** (`Android 16 / API 36`).
> 2. **`AC-AD-08` is NOT marked passed**: while teardown passed cleanly and normal font scale rendered properly, **`200%` font-scale clipping** was observed on Android 16 in the isolated closure harness, and **TalkBack** was **`NOT RUN`** (explicitly skipped by user choice in this pass).
> 3. **Hardware Keystore capability nuance**: This device exposes `android.hardware.hardware_keystore=200` (KeyMint 2.0 **TEE**, `TRUSTED_ENVIRONMENT`) and does **not** have a dedicated StrongBox chip (`hasStrongBoxFeature=false`). Both the `AndroidKeyStore` probe key and `expo-secure-store`'s real backing key were verified inside secure hardware (`TRUSTED_ENVIRONMENT`, `isInsideSecureHardware=true`).
> 4. `ADR-002`, `ADR-006`, and `GATE-A-PASSED` remain subject to technical review sign-off.

## 1. Wireless ADB Pairing, Device Verification, and Preflight (`AC-AD-01`)

- Permitted local Android SDK tooling was installed outside the repository into `D:\Android\Sdk` (`cmdline-tools/latest`, `platform-tools` ADB `37.0.3-16887417`, `platforms;android-35`, `build-tools;35.0.0`, `cmake;3.22.1`, `ndk;26.1.10909125`).
- Wireless TLS debugging pairing succeeded (`adb pair 10.4.4.246:<PAIRING_PORT>`, code omitted from records); subsequent connections used the separate main Wireless debugging endpoints reported by the phone (`10.4.4.246:45071` -> `10.4.4.246:46825` -> `10.4.4.246:35905` across Airplane Mode cycles), with `-s <SELECTED_SERIAL>` on every command.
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
| `ro.product.cpu.abi` | `arm64-v8a` |
| `pm list features` (security/keystore) | `android.hardware.hardware_keystore=200`, `android.hardware.keystore.app_attest_key`, `android.hardware.security.model.compatible` (no StrongBox feature) |

## 2. Isolated Embedded-JS Debuggable APK Build & Installation (`AC-AD-02`)

Built via [build-closure-apk.mjs](../../apps/mobile/tests/spike_android_closure/build-closure-apk.mjs) applying [withAndroidClosureSecurity.cjs](../../apps/mobile/tests/spike_android_closure/withAndroidClosureSecurity.cjs) (`embedClosureApp: true`, `abiFilter: "arm64-v8a"`) on top of [ClosureHarnessApp.tsx](../../apps/mobile/tests/spike_android_closure/ClosureHarnessApp.tsx), [closureAppEntry.ts](../../apps/mobile/tests/spike_android_closure/closureAppEntry.ts), and [nativeAndroidCrypto.ts](../../apps/mobile/tests/spike_android_closure/nativeAndroidCrypto.ts), restoring `apps/mobile/package.json` and removing temporary `app.config.js` and `apps/mobile/android/` automatically:

- **APK SHA-256**: `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4` (`57,548,598` bytes)
- **Embedded JS**: `assets/index.android.bundle` (`1,080,344` bytes Hermes bytecode) + `getUseDeveloperSupport() = false` so cold launches work with Wi-Fi OFF, Airplane Mode ON, Wireless ADB disconnected, and zero Metro server
- **Compiled Native SQLCipher**: `lib/arm64-v8a/libexpo-sqlite.so` (`2,275,104` bytes; ELF symbols verified for `cipher_version`, `sqlcipher`, and OpenSSL libraries)
- **Built APK Manifest (`aapt2 dump xmltree`) & Live Device `dumpsys package`**:
  - `android:debuggable="true"` (`run-as com.travelpartner.mobile` UID `10429` verified)
  - `android:allowBackup="false"` (`ALLOW_BACKUP` absent in `dumpsys package` `pkgFlags=[ DEBUGGABLE HAS_CODE ALLOW_CLEAR_USER_DATA ]`)
  - `android:fullBackupContent="@xml/tp_backup_rules"`, `android:dataExtractionRules="@xml/tp_data_extraction_rules"`, `android:networkSecurityConfig="@xml/tp_debug_network_security_config"`
  - **Zero** global `android:usesCleartextTraffic` (scrubbed from Expo debug template manifest)
- **Real bug caught & fixed during physical run**: Initial launch (`1ac87e11...`) caught `KEY_VAULT_PAYLOAD_TOO_LARGE` because RS256 2048-bit JWTs (~650 B) were stored in `ExpoSecureStoreKeyVault` (which enforces `OFFSEC-01`'s `<= 512` B cap strictly for cryptographic keys). Separated Bearer JWT storage directly onto `expo-secure-store` (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`, matching production `SecureTokenStore`) while keeping `ExpoSecureStoreKeyVault` strictly for `<= 512` B cryptographic keys, and rebuilt (`6d465270...`).
- **Wireless installation note**: HyperOS Security Center rejected silent `adb install` (`INSTALL_FAILED_USER_RESTRICTED` despite `persist.security.adbinstall=1`); the verified APK was pushed wirelessly via `adb -s 10.4.4.246:45071 push` (`34.3 MB/s`) to `/sdcard/Download/tp-closure-debug.apk`, installed via Android Package Installer by the user, and the temporary Downloads file was immediately removed.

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

## 4. Acceptance Matrices (`AC-AD-01`–`AC-AD-08` & `AC-HD-01`–`AC-HD-08`)

### `ARCH-01` Physical Android Functional Matrix

| ID | Criterion | Status | Observed Physical Evidence / Notes |
| --- | --- | --- | --- |
| `AC-AD-01` | Local preflight passes JDK 17+, Android SDK API 35, Build-Tools 35, `adb`, and >= 1 authorized physical Android device | **PASS** | `run-android-closure.mjs --strict` exit `0` (`WIRELESS_ADB`, Xiaomi Redmi Note 13 Pro+ 5G, Android 16 / API 36). |
| `AC-AD-02` | Isolated debuggable embedded-JS APK built with `withAndroidClosureSecurity.cjs` and installed on physical phone | **PASS** | APK SHA-256 `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4`, `assets/index.android.bundle` `1,080,344` B, `libexpo-sqlite.so` `2,275,104` B, `run-as` UID `10429` verified. |
| `AC-AD-03` | Bearer JWT stored in real Android Keystore (`expo-secure-store`) authenticates `GET /api/v1/me` over `adb reverse tcp:8000` | **PASS** | `200` (`closure-alpha-91fa864c`, `mob-closure-me-39e2ca1b`), seed deleted, JWT & DB key survived `am force-stop`. |
| `AC-AD-04` | Offline Trip creation & cold restart verified under both Mode A (API isolation, `delta=0`) and Mode B (genuine Airplane Mode, `delta=0`) | **PASS** | Mode A `delta=0` (`2->2`, `Kyoto Mode-A Isolation Trip`); Mode B `delta=0` (`11->11`, 2 `Sapporo Mode-B Airplane Trip` entries persisted across force-stop). |
| `AC-AD-05` | Online sync commits offline Trips to PostgreSQL 17 (`tp_app` RLS) and transitions UI to `Synced` | **PASS** | Mode A & Mode B trips committed in `travel_partner_test` `public.spike_sync_trips` (`4` rows verified via `psql`), UI `Synced (v1)`. |
| `AC-AD-06` | Offline cold-restart read of synced Trips verified under both Mode A (`delta=0`) and Mode B (genuine Airplane Mode, `delta=0`) | **PASS** | Mode A `delta=0` (`11->11`); Mode B `delta=0` (`15->15`, `launchCount 15->17`, all 4 trips read `Synced (v1)`). |
| `AC-AD-07` | Server JSON logs + `/metrics` record matched correlation IDs with `0` JWT leaks in app-scoped `adb logcat` and server logs | **PASS** | Matched correlation IDs (`mob-closure-me-39e2ca1b`, `mob-sync-9faa64-2/4/6`, `mob-doc00-up-6ddd85`, `mob-sync-e6b464-2/4/5/7`) in `33` JSON server log lines + `/metrics`; `0` JWT leaks across `1,714` app-scoped `logcat --uid=10429` lines, full logcat, and server logs. |
| `AC-AD-08` | TalkBack navigation, `200%` font-scale sanity pass, and clean teardown | **PARTIAL / OPEN** | **Teardown PASSED** (`adb reverse` cleared, server stopped, spike Alembic downgraded to `base`, `travel_partner` dev DB verified untouched, Docker stopped). **Open gaps**: (1) **`200%` font-scale clipping** observed on Android 16 in the isolated closure harness (normal scale rendered cleanly); (2) **TalkBack** **`NOT RUN`** (user opted out in this pass). |

### `OFFSEC-01` & `DOC-00` Physical Android Hardware Security Matrix

| ID | Criterion | Status | Observed Physical Evidence |
| --- | --- | --- | --- |
| `AC-HD-01` | Hardware Android Keystore capability verified via `KeyInfo` (distinguished from `SecureStore.isAvailableAsync()`) and persists across `am force-stop` | **PASS** | `hasHardwareKeystoreFeature=true` (`hardware_keystore=200` KeyMint 2.0), `hasStrongBoxFeature=false`; `KeyInfo.securityLevel="TRUSTED_ENVIRONMENT"` (`isInsideSecureHardware=true`) on BOTH probe key (`probeKeyExistedBeforeCall=true` across `am force-stop`) and `expo-secure-store` backing key (`secureStoreKeyAliasCount=1`, `secureStoreKeySecurityLevel="TRUSTED_ENVIRONMENT"`). |
| `AC-HD-02` | Native SQLCipher `.db` header is not plaintext `"SQLite format 3"` and raw flash scan finds `0` synthetic secrets | **PASS** | `PRAGMA cipher_version = "4.6.0 community"`, `integrity_check = "ok"`; first 16 bytes of `files/SQLite/tp_acct_2e81665848037419.db` = `b1 5a b1 09 36 29 8d 17 b5 a3 80 95 12 f1 7e 13`; `0` plaintext matches across both Account A & B `.db` files. |
| `AC-HD-03` | Encrypted `.enc` Vault file cache contains `0` raw PDF/PNG magic bytes or synthetic PII | **PASS** | Inspected `bf53acbb032e2d0ab5eaf28728e0fd30.enc` and `9eb0a6fdc3a51269942288b28e1a94bf.enc` via `run-as`: `0` matches for `%PDF-1.4`, `SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, or `SYNTH-BRAVO-ISOLATION`. |
| `AC-HD-04` | Account isolation, interrupted-wipe crash recovery after real `am force-stop`, and logout/remote-session revocation cleanup | **PASS** | Distinct account dirs (`acct_2e81665848037419` vs `acct_b61b7c28c7868a7a`); cross-account `.enc` transplant rejected (`DECRYPTION_OR_INTEGRITY_FAILED`); Account B interrupted wipe (`AFTER_KEY_DESTROY` + `WIPE_PENDING_ACCESS_DENIED`) recovered automatically on cold launch after real `am force-stop` (`wipe-native-0187bf7d556b`, `filesRemoved=2`, `remainingPendingWipes=0`, Account B DB & dir purged, Account A intact); Step 10 remote session revocation (`POST /_spike/v1/vault/sessions/revoke-all` `200`, post-revoke sync `403`, post-revoke Vault `403`) destroyed `4` Account A keys, deleted Keystore token (`true`), and left `files/SQLite=[]` and `files/tp_vault/accounts=[]`. |
| `AC-HD-05` | Built APK manifest & live OS package flags enforce `allowBackup="false"`, `data_extraction_rules`, and zero global cleartext | **PASS** | Verified in both `aapt2 dump xmltree` and live Android 16 `dumpsys package`: `allowBackup=false`, `@xml/tp_backup_rules`, `@xml/tp_data_extraction_rules`, `@xml/tp_debug_network_security_config`, zero `usesCleartextTraffic`. |
| `AC-HD-06` | `FLAG_SECURE` hides app-switcher thumbnails and blocks screen capture | **PASS** | Verified both programmatically (`flagSecureEnabledOnWindow=true`) and visually on the Redmi Note 13 Pro+ 5G (Recent Apps preview blanked after ~1s; Android blocked screenshots). |
| `AC-HD-07` | Live `DOC-00` upload, cross-account IDOR `403`, short-lived grant download, encrypted cache, immediate revocation `403`, and local cache cleanup | **PASS** | Uploaded `doc-401fb1ced19144db` (`201`, `X-Original-Filename: passport.pdf`) -> Account B IDOR `403` -> grant `200` -> download `200` -> `.enc` cache SHA-256 parity `true` -> revoke `200` -> unexpired grant replay `403` -> local `.enc` cache deleted (`true`). |
| `AC-HD-08` | App-scoped `adb logcat` and backend JSON logs contain `0` JWTs, grant tokens, signed URLs, passport numbers, PNRs, or filenames | **PASS** | `0` leaks across `1,714` app-scoped `logcat --uid=10429` lines, full logcat, and all `33` structured backend JSON log lines (including zero `passport.pdf`, `SYNTH-PASSPORT-998877`, `SYNTH-PNR-AB12CD`, JWT headers/signatures, or `X-Vault-Grant`). |

## 5. Reproducible Commands Executed (`2026-12-03 +07:00`)

| Step | Exact Reproducible Command | Result |
| --- | --- | --- |
| Wireless pairing & connect | `adb pair 10.4.4.246:<PAIRING_PORT>` (ephemeral code omitted); `adb connect 10.4.4.246:45071`; `adb devices -l` | **PASS** — `10.4.4.246:45071 device product:zircon_global model:23090RA98G` (`WIRELESS_ADB`) |
| Strict preflight | `node apps/mobile/tests/spike_android_closure/run-android-closure.mjs --strict` | **PASS** — exit `0`, `READY_FOR_PHYSICAL_DEVICE` |
| Isolated APK build | `node apps/mobile/tests/spike_android_closure/build-closure-apk.mjs` | **PASS** — `57,548,598` B, SHA-256 `6d465270d8cdf177c3bf3ae5ad1be66c18c9d6cfe7539aa39f134c247e098af4`, all 11 binary/manifest assertions passed |
| Postgres 17 + closure server | `docker compose -f docker-compose.yml up -d --wait postgres`; `bootstrap_test_db.py`; foundation & spike Alembic upgrades on `travel_partner_test`; `closure_server_runner.py --port 8000` | **PASS** — healthy isolated `travel_partner_test`, `travel_partner` untouched |
| Device suite (Mode A + Mode B + OFFSEC-01 + DOC-00) | Wireless APK install + Mode A (`reverse --remove tcp:8000`, `am force-stop`), Mode B (Airplane Mode / Wi-Fi OFF), `run-as` binary header & plaintext scans, Step 10 session revocation & wipe, `logcat --uid=10429` & JSON server log audits | **PASS** (`AC-AD-01`–`AC-AD-07`, `AC-HD-01`–`AC-HD-08`); **`AC-AD-08` PARTIAL / OPEN** (200% clipping; TalkBack `NOT RUN`) |
| Teardown | `adb -s 10.4.4.246:35905 reverse --remove tcp:8000`; spike Alembic `downgrade base`; `psql -d travel_partner -c "\dt public.*"`; `docker compose -f docker-compose.yml down` | **PASS** — clean teardown, `travel_partner` dev DB untouched |

## 6. Remaining Gaps (Open for Review)

1. **`AC-AD-08` Accessibility on Physical Android (`OPEN`)**:
   - `200%` font-scale clipping was observed on Android 16 (`API 36`) in the isolated closure harness (Android 16 edge-to-edge insets + large-font layout wrapping must be validated on the production `FoundationShellScreen` / R1 screens with `react-native-safe-area-context` before R1 release).
   - **TalkBack** navigation check was **`NOT RUN`** (user declined in this pass).
2. **StrongBox Hardware Attestation**: Redmi Note 13 Pro+ 5G provides KeyMint 2.0 Hardware TEE (`TRUSTED_ENVIRONMENT`), not StrongBox (`hasStrongBoxFeature=false`). Hardware TEE satisfies `OFFSEC-01` (`AC-HD-01`); StrongBox remains opportunistic on devices that advertise `FEATURE_STRONGBOX_KEYSTORE`.
3. **iOS Physical-Device Verification**: Keychain, SQLCipher, `NSURLIsExcludedFromBackupKey`, VoiceOver, and Dynamic Type remain deferred to macOS / EAS + physical iOS hardware.
4. **`DOC-01` Production Vault Pipeline**: Resumable uploads, 150 MB per-trip quota, cloud bucket IAM/ACLs, and malware scanner replacing `ACCEPTED_UNSCANNED` remain scheduled prior to `R1.3`.
