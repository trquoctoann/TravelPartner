# R1.0-B6 Physical Android E2E & Live Supabase Auth Verification Runbook

- **Scope**: Ready-to-run continuation procedure for the remaining device-dependent and live-cloud checks of **`R1.0-B6`** (`R1.0 Walking Skeleton`), governed by [R1.0 Walking Skeleton Plan (v1.5)](r1-0-walking-skeleton-plan.md) and tracked in [R1.0 Verification Evidence](r1-0-walking-skeleton-evidence.md).
- **Target Android Application**: Production `com.travelpartner.mobile` development APK built directly from `apps/mobile/app.json` (`expo-router/entry`, production routes/providers, and `apps/mobile/plugins/withAndroidSecurityHardening.cjs`) — **never** Expo Go and **never** the legacy `spike_android_closure` APK.
- **Safety Invariants**:
  - Never invent Wireless ADB IPs, ports, or pairing codes; always read them directly from the physical device's Wireless debugging screen.
  - Never commit secrets, `.env` files, APK binaries, or runtime captures to Git (use ignored `.local/` only).
  - Never pass privileged Supabase keys (`sb_secret_*` or `service_role` JWTs) into mobile env vars or the smoke runner.
  - Never forge or modify JWT claims to simulate expiration; capture a genuinely expired token or test against a naturally short-lived token.
  - Never run integration or E2E cleanup against an active production database, and stop local Docker containers and ADB server when finished.

---

## 1. Prerequisites & Prebuilt Production APKs

Device-independent B6 tooling builds two production `com.travelpartner.mobile` debug APKs into the gitignored folder `.local/r1-0-b6-apk/`:

| Artifact (gitignored `.local/r1-0-b6-apk/`) | Build Command (repo root) | Purpose |
| --- | --- | --- |
| `app-debug.apk` | `corepack pnpm --dir apps/mobile run build:android:debug` | Standard production Android dev APK (`com.travelpartner.mobile`, `arm64-v8a`, SQLCipher + `libcrypto.so` + `TravelPartnerCryptoModule`) for **Mode A** (USB/Wireless ADB reverse) and live debugging. |
| `app-debug-standalone-offline.apk` | `node apps/mobile/scripts/build-r1-android-apk.mjs --standalone-offline` | Standalone-offline production dev APK embedding `assets/index.android.bundle` with `getUseDeveloperSupport() = false` for **Mode B** (true Airplane Mode cold launch / force-stop / reboot with zero Metro bundler). |

Optional flags supported by `apps/mobile/scripts/build-r1-android-apk.mjs`:
- `--abi=arm64-v8a` (default) or `--abi=all` (multi-ABI build if testing on a non-arm64 device).
- `--standalone-offline` (embeds production Hermes bundle for zero-Metro Airplane Mode testing).
- `--keep-android` (retains ephemeral `apps/mobile/android/` for native inspection; delete manually before committing).
- `--overwrite-existing-android` (required explicitly if `apps/mobile/android/` already exists; by default the builder refuses to overwrite or delete pre-existing native work).

---

## 2. Physical Android Device Connection (Wireless ADB or USB)

> [!IMPORTANT]
> Replace every `<PLACEHOLDER>` below with live values displayed on the physical Android device (`Settings -> Developer options -> Wireless debugging`). Never reuse stale ports after a reboot or Wi-Fi reconnect.

### 2.1. Pair and Connect Over Wireless ADB (Android 11+)

```powershell
$ADB = "D:\Android\Sdk\platform-tools\adb.exe"

# 1. One-time pairing (only if this workstation is not yet paired with the device)
& $ADB pair <DEVICE_IP>:<PAIRING_PORT>
# Enter the 6-digit Wireless debugging pairing code when prompted.

# 2. Connect to the active Wireless debugging port shown on the phone
& $ADB connect <DEVICE_IP>:<CONNECT_PORT>

# 3. Verify exactly one expected device serial is online and capture it
& $ADB devices -l
$SERIAL = "<SELECTED_SERIAL>"

# 4. Confirm device metadata (model, Android version, API level, current font_scale, boot_count)
& $ADB -s $SERIAL shell getprop ro.product.model
& $ADB -s $SERIAL shell getprop ro.build.version.release
& $ADB -s $SERIAL shell getprop ro.build.version.sdk
& $ADB -s $SERIAL shell settings get system font_scale
& $ADB -s $SERIAL shell settings get global boot_count
```

### 2.2. Reverse Local Parity Ports to the Physical Device

Production local-mode config defaults to `EXPO_PUBLIC_API_BASE_URL=http://127.0.0.1:8000` and `EXPO_PUBLIC_AUTH_BASE_URL=http://127.0.0.1:8001/auth/v1`. Tunnel both loopback ports cleanly over ADB:

```powershell
& $ADB -s $SERIAL reverse tcp:8000 tcp:8000
& $ADB -s $SERIAL reverse tcp:8001 tcp:8001
# Also reverse Metro port 8081 when using the standard dev APK (app-debug.apk):
& $ADB -s $SERIAL reverse tcp:8081 tcp:8081
& $ADB -s $SERIAL reverse --list
```

---

## 3. Local Parity Stack Startup (PostgreSQL 17 + GoTrue Stub + FastAPI)

Run the local backend parity stack on loopback (`127.0.0.1`) using isolated local databases (never touch staging/production):

### Terminal 1 — PostgreSQL 17 & Migrations (Isolated Local DB)

```powershell
# Start local PostgreSQL 17 + PostGIS 3.5
docker compose -f docker-compose.yml up -d --wait postgres

# Ensure isolated travel_partner_test DB exists and is migrated to head (20261204_0004)
# (Use travel_partner_test to keep the travel_partner dev DB schema untouched.)
Push-Location backend
$env:TP_DB_MIGRATOR_URL = "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner_test"
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\alembic.exe current
Pop-Location
```

### Terminal 2 — Dev-Only Local GoTrue / ES256 JWKS Parity Stub (`127.0.0.1:8001`)

```powershell
Push-Location backend
.\.venv\Scripts\python.exe scripts/dev_supabase_auth_stub.py --host 127.0.0.1 --port 8001
Pop-Location
```

*(For Scenario 4b — expired-token global-logout lock verification — you can optionally start the stub with a short natural access-token TTL such as `--access-token-ttl 30` so tokens expire naturally on the phone without forging JWT claims.)*

### Terminal 3 — Production FastAPI Backend (`127.0.0.1:8000`)

Use the `travel-partner-api` entry point rather than bare `uvicorn` on Windows so `psycopg` async runs on `SelectorEventLoop`:

```powershell
Push-Location backend
$env:TP_ENVIRONMENT = "local"
$env:TP_DATABASE_ENABLED = "true"
$env:TP_DATABASE_URL = "postgresql+psycopg://tp_app:tp_app_local_dev@127.0.0.1:5432/travel_partner_test"
$env:TP_AUTH_ENABLED = "true"
$env:TP_AUTH_ISSUER = "http://127.0.0.1:8001/auth/v1"
$env:TP_AUTH_JWKS_URL = "http://127.0.0.1:8001/auth/v1/.well-known/jwks.json"
$env:TP_AUTH_AUDIENCE = "authenticated"
$env:TP_AUTH_ALGORITHMS = "ES256"
$env:TP_HTTP_HOST = "127.0.0.1"
$env:TP_HTTP_PORT = "8000"
.\.venv\Scripts\travel-partner-api.exe
Pop-Location
```

Verify readiness on the host before installing the APK:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/ready
Invoke-RestMethod http://127.0.0.1:8001/auth/v1/.well-known/jwks.json
```

---

## 4. Physical Android E2E Acceptance Checklist (All 7 Required Categories)

Install the standalone-offline production APK (recommended because it supports **both** online Mode A and zero-Metro Airplane Mode B without reinstalling):

```powershell
& $ADB -s $SERIAL install -r .local\r1-0-b6-apk\app-debug-standalone-offline.apk
# Fallback on Xiaomi HyperOS if the 10s on-device install dialog times out (INSTALL_FAILED_USER_RESTRICTED):
# & $ADB -s $SERIAL push .local\r1-0-b6-apk\app-debug-standalone-offline.apk /sdcard/Download/TravelPartner-R1.0-B6-standalone-offline.apk
# & $ADB -s $SERIAL shell sha256sum /sdcard/Download/TravelPartner-R1.0-B6-standalone-offline.apk
# Install manually via File Manager -> Downloads, then delete the temporary file during cleanup.
& $ADB -s $SERIAL logcat -c
& $ADB -s $SERIAL shell am start -n com.travelpartner.mobile/.MainActivity
```

*(If debugging with hot reload in Mode A first, install `.local\r1-0-b6-apk\app-debug.apk` and run `corepack pnpm --dir apps/mobile start --dev-client`, then switch to `app-debug-standalone-offline.apk` before Mode B Airplane Mode.)*

Execute and record evidence (timestamps, screenshots/UI dump, `psql` row counts, `logcat` audit) for every category below:

### Category 1 — Sign-Up / Sign-In / Bootstrap (`POST /api/v1/account/bootstrap`)

1. Open TravelPartner (`com.travelpartner.mobile`) and create a test account on **Sign Up** (e.g., `e2e-alpha@example.com`) or sign in with password.
2. Confirm `POST /api/v1/account/bootstrap` succeeds (`201`/`200`), `TripsList` loads, **Account & Devices** displays the profile (`session_epoch = 1`) and current active session, and **Diagnostics** displays `READY` security lock state + verified principal.
3. Verify the account and active session rows exist in PostgreSQL (`travel_partner_test`).

### Category 2 — Offline Trip Create / Edit / Delete & Reconnect Sync (Mode A & Mode B)

1. **Mode A (Network Cut with ADB Reverse Removed — Wireless ADB Stays Connected)**:
   - Remove API reverse tunnel: `& $ADB -s $SERIAL reverse --remove tcp:8000`.
   - Record backend request counter baseline (`delta = 0`).
   - Create a Solo Trip (e.g., `"Kyoto Autumn Test"` with Unicode notes), edit its notes, and verify the **Pending sync** badge appears immediately from local SQLCipher with zero backend requests.
   - Restore tunnel (`& $ADB -s $SERIAL reverse tcp:8000 tcp:8000`), trigger sync/foreground, and verify status transitions to **Synced** and the Trip row persists in PostgreSQL `public.trips`.
2. **Mode B (True Device Airplane Mode — Zero Metro Bundler, Manual On-Device Control for Wireless ADB)**:
   - Confirm `.local\r1-0-b6-apk\app-debug-standalone-offline.apk` is installed and at least one synced Trip is visible in `TripsList`.
   - Enable **Airplane Mode** on the physical Android device (Wi-Fi + cellular OFF). Note that Wireless ADB intentionally disconnects when Wi-Fi turns off; execute the offline steps directly on the phone without ADB:
     1. On the phone, open **Settings -> Apps -> TravelPartner -> Force stop** to terminate the process completely.
     2. Relaunch **TravelPartner** from the Android app launcher and confirm cold offline launch opens directly into `TripsList` showing existing Trips from SQLCipher with zero network or Metro errors.
     3. Create a second Solo Trip offline (`"Da Nang Offline Mode B"`), edit its notes, and delete a disposable Trip offline.
     4. On the phone, force-stop again (**Settings -> Apps -> TravelPartner -> Force stop**), relaunch from the app launcher while still in Airplane Mode, and confirm all pending mutations and **Pending sync** badges survive force-stop intact.
   - Disable **Airplane Mode** (re-enable Wi-Fi), open **Developer options -> Wireless debugging** to read the active port (Wireless debugging ports commonly change after Wi-Fi toggles), reconnect ADB, **re-list devices, and reassign `$SERIAL`** before re-establishing port forwarding and syncing:
     ```powershell
     & $ADB disconnect
     & $ADB connect <DEVICE_IP>:<NEW_CONNECT_PORT>
     & $ADB devices -l
     $SERIAL = "<SELECTED_SERIAL>"
     & $ADB -s $SERIAL reverse tcp:8000 tcp:8000
     & $ADB -s $SERIAL reverse tcp:8001 tcp:8001
     & $ADB -s $SERIAL reverse --list
     ```
   - Tap sync in TravelPartner and verify full server convergence in PostgreSQL (including tombstone deletion).

### Category 3 — Force-Stop, Cold Physical Device Reboot (`BOOT_COUNT + 1`), & Native Encrypted Reads

1. Record pre-reboot boot count:
   ```powershell
   & $ADB -s $SERIAL shell settings get global boot_count
   ```
2. Reboot the physical phone (`& $ADB -s $SERIAL reboot` or device power menu), unlock the device after boot, open **Developer options -> Wireless debugging** to read the post-reboot port, reconnect ADB, **re-list devices, reassign `$SERIAL`**, and verify `boot_count` incremented by `+1`:
   ```powershell
   & $ADB disconnect
   & $ADB connect <DEVICE_IP>:<NEW_CONNECT_PORT>
   & $ADB devices -l
   $SERIAL = "<SELECTED_SERIAL>"
   & $ADB -s $SERIAL shell settings get global boot_count
   ```
3. Before re-establishing `adb reverse tcp:8000`, launch `com.travelpartner.mobile` offline and confirm:
   - `TravelPartnerCryptoModule` unwraps the persisted SQLCipher master key (`createIfMissing: false`) and `expo-secure-store` restores tokens across cold reboot.
   - `TripsList` and `TripDetail` render encrypted local Trips cleanly with zero data loss and zero network dependency.
4. Once offline cold-reboot reads are verified, re-apply port forwarding using the refreshed `$SERIAL` before Category 4:
   ```powershell
   & $ADB -s $SERIAL reverse tcp:8000 tcp:8000
   & $ADB -s $SERIAL reverse tcp:8001 tcp:8001
   ```

### Category 4 — Per-Device & Global Session Revocation, Atomic Lock, & Wipe

1. **Per-Device Revocation (`401 SESSION_REVOKED`)**:
   - Sign in & bootstrap **Session B** from the host (`POST http://127.0.0.1:8001/auth/v1/token?grant_type=password` + `POST http://127.0.0.1:8000/api/v1/account/bootstrap` with `device_id="host-session-b"`). Open **Account & Devices** on the phone and revoke **Session B** — confirm Session B transitions to `REVOKED` (and verify a follow-up `GET /api/v1/account` using Session B's token returns `401 SESSION_REVOKED`) while the phone remains active.
   - Sign in & bootstrap a **fresh active Session C** from the host (new password login + `POST /api/v1/account/bootstrap` with `device_id="host-session-c"`), verify `GET /api/v1/account/sessions` with Session C returns `200`, then use **Session C's active bearer token** to revoke the phone's session (`POST /api/v1/account/sessions/{phone_session_id}/revoke`). Trigger a foreground sync on the phone and verify immediate `401 SESSION_REVOKED` -> full cryptographic wipe -> return to `SignIn` with zero cached Trips.
2. **Expired-Token Global-Logout Atomic Lock -> Force-Stop -> Offline Cold Restart -> Online Wipe**:
   - Sign in on the phone (with short natural access-token TTL on the local stub, e.g., `--access-token-ttl 30`) and create a private Trip.
   - Disconnect phone access to backend & auth via `& $ADB -s $SERIAL reverse --remove-all` (keeping Wireless ADB connected over Wi-Fi while blocking `127.0.0.1:8000` and `127.0.0.1:8001`) and wait until the phone's access token naturally expires (`> 30s`).
   - Sign in & bootstrap a **fresh active Session D** on the host (`device_id="host-session-d"`), then execute `POST /api/v1/account/sessions/revoke-all` AND `POST /auth/v1/logout?scope=global` using Session D's token.
   - Re-enable `tcp:8001` ONLY (`& $ADB -s $SERIAL reverse tcp:8001 tcp:8001`, keeping `tcp:8000` removed so `session-status` cannot yet complete), trigger foreground/sync on the phone -> refresh fails terminally (`400`/`401`) -> app atomically persists `auth_lock_marker.json`, locks UI (`LockedReauth`), and displays zero Trip/Account PII.
   - Immediately force-stop the app (`& $ADB -s $SERIAL shell am force-stop com.travelpartner.mobile`), remove `tcp:8001` (`& $ADB -s $SERIAL reverse --remove tcp:8001`), and cold-launch the app (`& $ADB -s $SERIAL shell am start -n com.travelpartner.mobile/.MainActivity`) -> verify `runFailClosedBootstrap()` lands strictly on **`LockedReauth`** without opening SQLCipher or displaying any cached Trip.
   - Restore `tcp:8000` (`& $ADB -s $SERIAL reverse tcp:8000 tcp:8000`) and retry/reconnect -> verify `POST /api/v1/account/session-status` returns `401 SESSION_REVOKED` -> full cryptographic wipe completes, `auth_lock_marker.json` is cleared, and app returns cleanly to `SignIn`.

### Category 5 — Real Android Settings Font-Scale Changes & `FLAG_SECURE`

1. Capture current `font_scale` (`settings get system font_scale`), then test **both cold launch and live in-process Settings font-scale transitions** (e.g., `1.0 -> max OEM scale -> 1.0 -> max OEM scale`; record exact observed OS `font_scale`, e.g., `1.45` on Redmi HyperOS or `2.0` on a `200%`-capable ROM).
2. Inspect key screens (`SignIn`, `TripsList`, `CreateTrip`, `TripDetail`, `AccountSessions`, `LockedReauth`, `Diagnostics`) visually and via `uiautomator dump` for zero text clipping, zero overlap, and intact touch targets.
3. Verify `FLAG_SECURE` blocks screenshots/recents preview on protected screens (`adb exec-out screencap` returns blocked/blank frame or OS screenshot warning when app is foregrounded, and **Diagnostics** confirms `FLAG_SECURE enabled: true`).

### Category 6 — Hardware Keystore Inspection

1. Open **Diagnostics** inside the running `com.travelpartner.mobile` APK and inspect the **Hardware Keystore & window security** section (backed directly by `inspectAndroidHardwareKeystore()` -> `TravelPartnerCryptoModule.inspectHardwareKeystoreCapabilities()`):
   - Record `Probe security level` (`STRONGBOX` vs `TRUSTED_ENVIRONMENT` TEE vs `SOFTWARE`), `Inside secure hardware`, `Hardware Keystore feature`, `StrongBox feature`, `SecureStore key level` + alias count, `FLAG_SECURE enabled`, and `Android API / boot count`.
2. Record hardware capability honestly (if testing on Redmi Note 13 Pro+ 5G, KeyMint 2.0 TEE with `StrongBox feature: false` matches Gate A findings).

### Category 7 — Physical `logcat` & On-Disk Plaintext/Secret Leakage Audit

1. Inspect `logcat` captured during the entire E2E run for zero JWTs (`eyJ`), zero refresh tokens (`rt_dev_`), zero passwords, zero publishable/secret keys, and zero private Trip titles/notes:
   ```powershell
   & $ADB -s $SERIAL logcat -d > .local\r1-0-b6-apk\e2e-logcat.txt
   Select-String -Path .local\r1-0-b6-apk\e2e-logcat.txt -Pattern "eyJ[A-Za-z0-9_-]+\.|rt_dev_|sb_secret_|StrongSmokePassword|Kyoto Autumn Test|Da Nang Offline Mode B"
   ```
   *(Expected: **0 matches**.)*
2. Inspect on-disk app storage via `run-as com.travelpartner.mobile` **while signed in (before final wipe)** and again **after final wipe** using the zero-indentation PowerShell here-strings below (pure LF, zero PowerShell `$` expansion, zero suppressed errors; fails if zero `tp_acct_*.db` files exist or cannot be read):

#### Pre-wipe SQLCipher Disk Audit (Signed In, Before Revocation Wipe)

```powershell
# Discovers production per-account SQLCipher DBs (`tp_acct_*.db`), fails if none exist,
# verifies first 16 bytes are NOT plaintext "SQLite format 3" (53 51 4c 69 74 65 20 66 ...),
# and fails if any private Trip title appears in plaintext inside any discovered DB/WAL file.
$preWipeAudit = @'
set -eu
SEARCH_DIRS=""
for d in files databases; do
  if [ -d "$d" ]; then
    SEARCH_DIRS="$SEARCH_DIRS $d"
  fi
done
if [ -z "$SEARCH_DIRS" ]; then
  echo "AUDIT_ERROR: Neither files/ nor databases/ exists in app sandbox" >&2
  exit 2
fi
DB_FILES=$(find $SEARCH_DIRS -type f -name 'tp_acct_*.db*' | sort)
if [ -z "$DB_FILES" ]; then
  echo "AUDIT_ERROR: No tp_acct_*.db files discovered under app storage" >&2
  exit 2
fi
echo "=== DISCOVERED ACCOUNT DB FILES ==="
printf "%s\n" "$DB_FILES"
for f in $DB_FILES; do
  case "$f" in
    *.db)
      HEADER=$(od -An -tx1 -N 16 "$f" | tr -s " ")
      echo "HEADER $f => $HEADER"
      if echo "$HEADER" | grep -qi "53 51 4c 69 74 65 20 66"; then
        echo "AUDIT_FAIL: Plaintext SQLite header detected in $f" >&2
        exit 3
      fi
      ;;
  esac
  set +e
  grep -aF "Kyoto Autumn Test" "$f" >/dev/null
  rc1=$?
  grep -aF "Da Nang Offline Mode B" "$f" >/dev/null
  rc2=$?
  set -e
  if [ "$rc1" -eq 0 ] || [ "$rc2" -eq 0 ]; then
    echo "AUDIT_FAIL: Plaintext trip title found in $f" >&2
    exit 4
  fi
  if [ "$rc1" -gt 1 ] || [ "$rc2" -gt 1 ]; then
    echo "AUDIT_ERROR: Failed reading $f (rc1=$rc1 rc2=$rc2)" >&2
    exit 5
  fi
done
echo "PRE_WIPE_DISK_AUDIT=PASS"
'@
($preWipeAudit -replace "`r", "") | & $ADB -s $SERIAL shell run-as com.travelpartner.mobile sh
```

#### Post-wipe Disk Audit (After Revocation Wipe)

```powershell
$postWipeAudit = @'
set -eu
for d in files databases; do
  if [ -d "$d" ]; then
    REMAINING=$(find "$d" -type f -name 'tp_acct_*.db*')
    if [ -n "$REMAINING" ]; then
      echo "AUDIT_FAIL: Remaining account DB files after wipe: $REMAINING" >&2
      exit 6
    fi
  fi
done
echo "POST_WIPE_DISK_AUDIT=PASS"
'@
($postWipeAudit -replace "`r", "") | & $ADB -s $SERIAL shell run-as com.travelpartner.mobile sh
```

### Post-E2E Host & Device Cleanup

```powershell
& $ADB -s $SERIAL reverse --remove-all
& $ADB disconnect
& $ADB kill-server
docker compose -f docker-compose.yml stop postgres
```

---

## 5. Live Non-Production Supabase Auth + FastAPI Smoke Procedure

When a non-production Supabase project (asymmetric `ES256`/`RS256` JWT Signing Key enabled + redirect allowlist containing `travelpartner://auth/callback`) and dedicated disposable test credentials are available:

1. Store secrets **only** in your current shell session or an ignored file under `.local/` (never commit!).
2. Start local FastAPI (or point at your staging FastAPI URL) configured with `TP_AUTH_ISSUER` and `TP_AUTH_JWKS_URL` matching the non-production Supabase project.
3. Validate prerequisites without making network calls:
   ```powershell
   backend\.venv\Scripts\python.exe backend\scripts\run_live_supabase_auth_smoke.py --check-prereqs
   ```
4. Set required environment variables and run the live smoke suite:
   ```powershell
   $env:TP_SMOKE_AUTH_BASE_URL = "https://<NONPROD_PROJECT_REF>.supabase.co/auth/v1"
   $env:TP_SMOKE_AUTH_PUBLISHABLE_KEY = "sb_publishable_<NONPROD_KEY>"
   $env:TP_SMOKE_TEST_EMAIL = "<DESIGNATED_NONPROD_TEST_EMAIL>"
   $env:TP_SMOKE_TEST_PASSWORD = "<DESIGNATED_NONPROD_TEST_PASSWORD>"
   $env:TP_SMOKE_BACKEND_BASE_URL = "http://127.0.0.1:8000"   # or HTTPS staging backend URL
   # Optional:
   # $env:TP_SMOKE_SIGNUP_EMAIL = "<DISPOSABLE_SIGNUP_EMAIL>"
   # $env:TP_SMOKE_SIGNUP_PASSWORD = "<DISPOSABLE_SIGNUP_PASSWORD>"
   # $env:TP_SMOKE_EXPIRED_JWT = "<GENUINELY_EXPIRED_SUPABASE_ACCESS_JWT>"
   # $env:TP_SMOKE_OBSERVED_RECOVERY_LINK = "<CAPTURED_RECOVERY_EMAIL_LINK_FROM_TEST_MAILBOX>"

   backend\.venv\Scripts\python.exe backend\scripts\run_live_supabase_auth_smoke.py --output .local\live-supabase-smoke.json
   # For rate-limited sandbox SMTP providers (e.g. Mailtrap Free Sandbox), add pacing between
   # Check #1 (POST /signup) and Check #10 (POST /recover):
   # backend\.venv\Scripts\python.exe backend\scripts\run_live_supabase_auth_smoke.py --recovery-delay-seconds 15 --output .local\live-supabase-smoke.json
   ```
5. Record the sanitized output from `.local/live-supabase-smoke.json` in `engineering/r1-0-walking-skeleton-evidence.md`. Note that `TP_SMOKE_AUTH_BASE_URL` for `*.supabase.co` must include `/auth/v1`, and `TP_SMOKE_OBSERVED_RECOVERY_LINK` must be an actual emitted recovery link (bare redirect URL placeholders are rejected). Exit codes: `0 = PASS` (all 10 checks verified, including genuine `TP_SMOKE_EXPIRED_JWT` and `TP_SMOKE_OBSERVED_RECOVERY_LINK`), `3 = PASS_WITH_UNVERIFIED` (zero failures, one or more checks `UNVERIFIED` or `NOT RUN`, e.g., when `TP_SMOKE_EXPIRED_JWT` or `TP_SMOKE_OBSERVED_RECOVERY_LINK` is omitted), `2 = missing/invalid prerequisites`, `1 = FAIL`. Native Android callback delivery for `travelpartner://auth/callback` remains **`PENDING_NATIVE_RUNTIME`** until verified on a physical Android device.

---

## 6. Post-E2E Spike Retirement Plan & Dependency Gate

> [!NOTE]
> **Retirement Completed (`b76566a`, `2026-12-07`)**: Executed after both physical Android E2E (`8d02d90`) and live non-production Supabase Auth (`f8af89b` / `a73a918`) acceptance. All four R1.0-superseded legacy spike suites below have been retired while preserving historical Gate A evidence under `engineering/spikes/` and future-slice prototypes (`spike_route_time_01`, `spike_money_01`, and backend `DOC-01` `spike_offsec_doc_00`).

| Legacy Spike | Retired Locations (`b76566a`) | Replacement Verified in Production |
| --- | --- | --- |
| `spike_auth_data_01` | `backend/tests/integration/spike_auth_data_01/`, spike-only Alembic branch helpers | `backend/src/travel_partner/modules/accounts/`, `backend/migrations/versions/0003_*`, `backend/tests/integration/test_accounts_db.py` |
| `spike_arch_sync_01` | `backend/tests/integration/spike_arch_sync_01/`, `apps/mobile/tests/spike_arch_sync_01/` (`RealSqliteBridgeAdapter` + `sqlite_bridge.py` promoted to `apps/mobile/tests/helpers/`; `SIGKILL` WAL recovery, `conftest` PG guards, and `xid8` reversed-revocation + open-tx snapshot catch-up tests migrated in `b76566a`/`4ceec22`) | `backend/src/travel_partner/modules/sync/`, `backend/migrations/versions/0004_*`, `backend/tests/integration/test_trips_and_sync_db.py`, `apps/mobile/src/platform/sync/` |
| `spike_android_closure` | `apps/mobile/tests/spike_android_closure/`, `backend/tests/integration/spike_android_closure/`, `backend/tests/unit/test_android_closure_wiring.py` | `apps/mobile/plugins/withAndroidSecurityHardening.cjs`, `apps/mobile/scripts/build-r1-android-apk.mjs`, `apps/mobile/src/shared/ui/fontLayout.ts`, `apps/mobile/app/` |
| `spike_offsec_doc_00` (mobile) | `apps/mobile/tests/spike_offsec_doc_00/` (cross-account/cross-scope ciphertext transplantation & `primitives.ts` parity migrated to `apps/mobile/tests/security.storage.test.ts`; backend `DOC-01` prototype retained for `R1.3`) | `apps/mobile/src/platform/security/`, `apps/mobile/tests/security.storage.test.ts` |

*(Historical closure records in `engineering/spikes/` — including `android-physical-closure-evidence.md` and `arch-01-physical-device-plan.md` — remain preserved permanently as audit evidence for `GATE-A-PASSED`.)*
