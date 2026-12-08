# `R1.1-B7-B` Physical Android Verification & Prototype Retirement Runbook

| Attribute | Value |
| --- | --- |
| Scope | Reproducible continuation procedure for the deferred device-dependent portion of **`R1.1-B7`** (`B7-B`), governed by [R1.1 Explore & Plan Implementation Plan](r1-1-explore-and-plan-implementation-plan.md) and tracked in [R1.1 Verification Evidence](r1-1-explore-and-plan-evidence.md) |
| Target Android Application | Production `com.travelpartner.mobile` (`arm64-v8a`, SQLCipher `4.6.0`, KeyMint/TEE `TravelPartnerCryptoModule`, `FLAG_SECURE`, `allowBackup="false"`, list-first `ADR-008` `v1.2` without MapLibre) |
| Recorded APK Build Commit | **`00c8dd4d09c85924a883c81c2caf80dff5f20fc1`** (zero diff in `apps/mobile/app/`, `apps/mobile/src/`, `apps/mobile/plugins/`, `apps/mobile/app.json`, `apps/mobile/package.json`, `backend/src/`, or `contracts/` vs locally accepted `R1.1-B6` `a74e39f`) |
| Recorded Standalone-Offline APK | `.local/r1-1-b7-apk/app-debug-standalone-offline.apk` (`59,084,594` bytes, SHA-256 `f7666bd4b17057fcb020e9d99ee512763c1460d1aec189be1feaf32649da5c99`) |
| Recorded Standard Dev APK | `.local/r1-1-b7-apk/app-debug.apk` (`56,969,291` bytes, SHA-256 `a7ab31a29cd57ffc359c9594e74f5a2aa838970de4e8b3077be4c512ab2d6eb4`) |
| Backend Schema Target | Alembic revision **`20261209_0007`** on isolated **`travel_partner_test`** (never touch `travel_partner` dev DB or any production DB) |
| Current Physical Verification State | **`PENDING_DEVICE`** — do **not** mark any category passed without executing it on real Android hardware |

> [!CAUTION]
> **Safety & Evidence Invariants**:
> 1. Never invent Wireless ADB IPs, ports, pairing codes, device serials, or execution timestamps.
> 2. Never commit secrets, `.env` files, APK binaries, SQLite dumps, or `logcat` captures to Git (store captures exclusively under gitignored `.local/r1-1-b7-e2e/`).
> 3. Never pass privileged Supabase keys (`sb_secret_*` or `service_role` JWTs) into `EXPO_PUBLIC_*`.
> 4. Always restore local Docker containers (`docker compose stop postgres`) and stop `adb` server (`adb kill-server`) after testing finishes.

---

## 1. Mandatory Pre-Test Build Provenance & Build-Drift Detection Gate

Before touching the device, confirm whether `HEAD` or mobile/contract source files have drifted from the recorded `B7-A` APK build commit **`00c8dd4`**.

```powershell
Set-Location D:\Project\TravelPartner

# 1. Record current HEAD and tracked working-tree cleanliness (preserve untracked .vscode/)
$CURRENT_HEAD = git rev-parse HEAD
Write-Output "CURRENT_HEAD: $CURRENT_HEAD"
git status --short --untracked-files=no

# 2. Detect ANY code/config/contract drift since the recorded APK build commit 00c8dd4
$DRIFT = git diff --name-only 00c8dd4..HEAD -- `
  apps/mobile/app apps/mobile/src apps/mobile/plugins `
  apps/mobile/app.json apps/mobile/package.json apps/mobile/pnpm-lock.yaml `
  contracts/generated contracts/conformance
if ($DRIFT) {
  Write-Warning "BUILD DRIFT DETECTED in mobile/contract paths since 00c8dd4:"
  $DRIFT
  Write-Warning "You MUST rebuild both APKs cleanly before starting B7-B!"
} else {
  Write-Output "Zero mobile/contract drift since 00c8dd4; prebuilt APKs may be verified by SHA-256."
}

# 3. Verify host APK SHA-256 against recorded B7-A build-summary JSONs
Get-FileHash .local\r1-1-b7-apk\app-debug-standalone-offline.apk -Algorithm SHA256
Get-FileHash .local\r1-1-b7-apk\app-debug.apk -Algorithm SHA256
```

**Drift Rule**:
- If `$DRIFT` is non-empty, `git status --short --untracked-files=no` is non-empty, OR host SHA-256 differs from `f7666bd4b17057fcb020e9d99ee512763c1460d1aec189be1feaf32649da5c99`, **rebuild cleanly** before physical testing and record the new commit SHA and APK SHA-256 in [r1-1-explore-and-plan-evidence.md](r1-1-explore-and-plan-evidence.md):
  ```powershell
  node apps/mobile/scripts/build-r1-android-apk.mjs --abi=arm64-v8a --output-dir=.local/r1-1-b7-apk
  node apps/mobile/scripts/build-r1-android-apk.mjs --abi=arm64-v8a --standalone-offline --output-dir=.local/r1-1-b7-apk
  ```
- After installing on the phone, verify the **on-device installed base APK SHA-256** matches the host APK SHA-256:
  ```powershell
  $BASE_APK = (& $ADB -s $SERIAL shell pm path com.travelpartner.mobile) -replace '^package:', ''
  & $ADB -s $SERIAL shell sha256sum $BASE_APK
  ```

---

## 2. Device Connection & Local Parity Stack Startup

### 2.1. Connect Physical Android Device (USB or Wireless ADB)

```powershell
$ADB = "D:\Android\Sdk\platform-tools\adb.exe"
# For Wireless ADB (Android 11+):
# & $ADB pair <DEVICE_IP>:<PAIRING_PORT>
# & $ADB connect <DEVICE_IP>:<CONNECT_PORT>
& $ADB devices -l
$SERIAL = "<SELECTED_SERIAL>"

# Capture device metadata for evidence
& $ADB -s $SERIAL shell getprop ro.product.model
& $ADB -s $SERIAL shell getprop ro.build.version.release
& $ADB -s $SERIAL shell getprop ro.build.version.sdk
& $ADB -s $SERIAL shell settings get system font_scale
& $ADB -s $SERIAL shell settings get global boot_count

# Reverse local parity ports (API :8000, GoTrue stub :8001)
& $ADB -s $SERIAL reverse tcp:8000 tcp:8000
& $ADB -s $SERIAL reverse tcp:8001 tcp:8001
& $ADB -s $SERIAL reverse --list
```

### 2.2. Start Isolated Local Stack (PostgreSQL 17 `20261209_0007` + Auth Stub + FastAPI)

1. **Terminal 1 — PostgreSQL 17 (`travel_partner_test` ONLY)**:
   ```powershell
   docker compose -f docker-compose.yml up -d --wait postgres
   Push-Location backend
   $env:TP_DB_MIGRATOR_URL = "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner_test"
   .\.venv\Scripts\alembic.exe upgrade head
   .\.venv\Scripts\alembic.exe current   # Must output: 20261209_0007 (head)
   Pop-Location
   ```
   *(Record `travel_partner` dev DB state before and after to verify it stays untouched at `20261009_0001`.)*
2. **Terminal 2 — Dev-Only GoTrue / ES256 JWKS Stub (`127.0.0.1:8001`)**:
   ```powershell
   Push-Location backend
   .\.venv\Scripts\python.exe scripts/dev_supabase_auth_stub.py --host 127.0.0.1 --port 8001
   Pop-Location
   ```
3. **Terminal 3 — Production FastAPI Backend (`127.0.0.1:8000`, `SelectorEventLoop` via `travel-partner-api`)**:
   ```powershell
   New-Item -ItemType Directory -Force .local\r1-1-b7-e2e | Out-Null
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
   $env:TP_MAP_PROVIDER = "none"          # Switch to "photon" for zero-key live search or "geoapify" when local key is supplied
   $env:TP_ROUTING_PROVIDER = "haversine" # Deterministic offline-safe routing baseline
   $env:TP_LOG_FILE_PATH = "..\.local\r1-1-b7-e2e\fastapi-b7.jsonl"
   .\.venv\Scripts\travel-partner-api.exe
   Pop-Location
   ```
4. **Install Standalone-Offline APK & Verify Readiness**:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/health/ready
   & $ADB -s $SERIAL install -r .local\r1-1-b7-apk\app-debug-standalone-offline.apk
   & $ADB -s $SERIAL logcat -c
   & $ADB -s $SERIAL shell am start -n com.travelpartner.mobile/.MainActivity
   ```

---

## 3. Reproducible Test Fixtures & Accounts

Use strictly synthetic non-PII test data (never real personal documents, emails, or credentials):

| Fixture | Synthetic Value | Purpose |
| --- | --- | --- |
| Primary Account (`Alpha`) | `b7-alpha@example.com` / synthetic password | Primary Solo Owner across Categories 1–9 |
| Secondary Device Simulator (Host `curl`/Python) | Same `Alpha` JWT via `dev_supabase_auth_stub.py`, `device_id = "host-second-device"` | Triggers genuine concurrent server edits for `409 REPREVIEW_REQUIRED` (Category 4) and `410` cursor compaction (Category 5) |
| Primary Trip | Title: `Japan Autumn Loop`, Base Currency: `JPY`, Travelers: `2` | Multi-leg route `Tokyo (3n) -> Kamakura (0n) -> Kyoto (2n)` + Day-Trip `Nikko` on `Tokyo` + `JP -> KR -> JP` re-entry variant |
| Re-Finalization Plan Fixture | Existing finalized `Tokyo -> Osaka` plan with active `HardBooking` on `Osaka` hotel + standalone fixed `HARD_BOOKING` item | Exercises re-finalization to `Tokyo -> Kyoto` and explicit `HardBooking` disposition (Categories 2 & 3) |
| Vietnamese & Unicode Place Fixture | `Phố cổ Hội An` (`15.8771, 108.3287`), `Chợ Bến Thành` (`10.7725, 106.6980`), `京都市` (`35.0116, 135.7681`), duplicate probe `Hoi An Old Town` within `45m` (`15.8774, 108.3289`) | Exercises manual fallback, Unicode preservation, `100m` soft duplicate, and repeated-city Wishlist (Category 6) |

---

## 4. Physical Android E2E Verification Categories (All 9 Categories — `PENDING_DEVICE`)

Record actual execution timestamps (`+07:00`), screenshots / `uiautomator dump` XML paths (under `.local/r1-1-b7-e2e/`), PostgreSQL row proofs, and pass/fail verdicts in the evidence fields for every category.

### Category 1 — Offline Explore -> Route Editing -> Comparison -> Finalization -> Plan Editing

- **Preconditions**: Signed in as `Alpha`, Trip `Japan Autumn Loop` (`EXPLORING`) created and synced (`Synced` badge).
- **Procedure**:
  1. Enable **Airplane Mode** (or remove `adb reverse tcp:8000` for Mode A first, then repeat key offline write in Airplane Mode).
  2. Open **Explore Routes** -> create Candidate Route A (`Tokyo 3n -> Kamakura 0n -> Kyoto 2n`, boundaries `SGN`/`SGN`, Day-Trip `Nikko` on `Tokyo`, stop + transit + overlap-lodging estimates) and set as Anchor.
  3. Create Candidate Route B (`Tokyo 2n -> Seoul 2n -> Kyoto 2n`, verifying `JP` country re-entry warning).
  4. Edit Route A in **Route Editor** (update stop details, add transit option, verify `N - 1` transit continuity and 0-night stop with zero missing-lodging warning).
  5. Open **Route Comparison Matrix** -> confirm Group, Per-Person, Per-Person/Day deltas (including `overlap_lodging_minor`), completeness status, and `JP` re-entry warning.
  6. Tap **Finalize** on Route A offline -> confirm immediate optimistic transition to **Trip Plan** (`TripLeg`s `leg-*`, `N - 1` transits, `SET` budget baseline matching route costs, `[...] Pending sync` badge).
  7. While still offline, add a Day-Trip (`AddDayTrip`), select a transit option in **Transit Comparator**, and confirm optimistic plan & budget updates.
  8. Disable Airplane Mode (restore tunnel), trigger sync, and verify full convergence on PostgreSQL (`candidate_routes`, `trip_plans`, `trip_legs`, `inter_leg_transits`, `day_trip_destinations`, `trip_budget_states`) with `Synced` badge and zero `422`/`409` errors.
- **Expected Outcome**: Zero network errors while offline; offline-projected `TripPlan` & `TripBudgetState` match server finalized topology and minor-unit amounts byte-for-byte after reconnect.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | Device Serial / Model: `____`
  - Captures / `psql` Proof: `____`

### Category 2 — Fresh Finalization and Re-Finalization onto an Existing Plan

- **Preconditions**: Use a trip with an existing synced `TripPlan` (`Tokyo -> Osaka`, `plan_revision = 1`, `InitialTargetBaseline = SET`).
- **Procedure**:
  1. Tap **Return to Exploring** -> confirm mirrored `CandidateRoute` appears linked to `source_plan_revision_id` while existing plan data is NOT moved to `Needs Review`.
  2. Re-finalize the **unmodified** mirrored route -> confirm idempotent restore (same `plan_revision`, zero spurious forecast bump).
  3. Return to Exploring again, modify `Osaka -> Kyoto`, and queue **Re-Finalization** offline -> verify **Trip Plan** reads and subsequent queued edits target the new projected `Kyoto` legs (never stale `Osaka` legs), `InitialTargetBaseline` stays immutable, and `forecast_revision` increments.
  4. Also verify **Start from Known Route (`EC-01.1`)** on a fresh trip: confirm `InitialTargetBaseline` displays `UNSET` (never `0`, zero synthetic `%` variance), then confirm initial baseline once (`UNSET -> SET`).
  5. Reconnect and confirm full server convergence.
- **Expected Outcome**: Idempotent exact restore, non-stale offline re-finalization reads/writes, immutable `InitialTargetBaseline`, and set-once `UNSET -> SET` shortcut behavior all converge cleanly.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | Captures / `psql` Proof: `____`

### Category 3 — HardBooking Decisions & Standalone Fixed Items

- **Preconditions**: Synced `TripPlan` containing (a) an active `HardBooking` on `Osaka` leg (`booked_day = 4`), (b) a standalone `HARD_BOOKING` schedule item on a shifted downstream leg, and (c) materialized `FIXED_INSTANT` events (`plan.dates.materialize`).
- **Procedure**:
  1. Attempt re-finalization (`Osaka -> Kyoto`) in **Route Compare** without choosing a disposition -> verify UI blocks submission and requires an explicit decision (`KEEP_IN_NEEDS_REVIEW` or `CANCEL_OPERATION`).
  2. Test `CANCEL_OPERATION` -> verify zero mutation and `HardBooking` remains `ACTIVE`.
  3. Test structural removal/reorder affecting the standalone `HARD_BOOKING` schedule item in **Structure Preview** -> verify standalone `affected_hard_booking_item_ids` appear in required decisions, invalid `REATTACH_IF_VALID` targets are rejected fail-closed, and explicit `KEEP_IN_NEEDS_REVIEW` parks the entry cleanly (`resolution_status = OPEN`) without deleting booking details or mutating unrelated fixed UTC instants.
  4. Reconnect and confirm `needs_review_entries` and `materialized_events_json` match server state.
- **Expected Outcome**: Zero silent deletion, shifting, or auto-parking of any `HardBooking` or standalone fixed item; server accepts exact mobile decisions.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | Captures / `psql` Proof: `____`

### Category 4 — `409 REPREVIEW_REQUIRED` Resolution & Draft Preservation

- **Preconditions**: Synced `TripPlan` at `plan_revision = R` on phone; `host-second-device` ready to advance server to `plan_revision = R + 1`.
- **Procedure**:
  1. Take phone offline; queue a structural edit (`plan.structure.apply`, e.g., insert/move leg) AND on a second trip queue `plan.dates.materialize` with a DST boundary item.
  2. From host (`host-second-device`), commit a competing structural mutation on the server advancing `plan_revision` to `R + 1`.
  3. Restore connectivity on phone and trigger sync -> observe server returning **`409 REPREVIEW_REQUIRED`** with fresh `server_bundle` and `impact_preview`, zero partial apply, and badge `Conflict` taking precedence over any later `Pending sync` op on the same trip (while an unrelated trip still syncs independently).
  4. Open **StructurePreviewScreen** / **MaterializationConflictScreen** -> verify preserved local user draft decisions, inspect updated server diff, test **Re-apply** (re-previewing against `R + 1` and converging to `R + 2`) on Trip 1 and **Discard draft** (restoring server state cleanly) on Trip 2.
- **Expected Outcome**: Zero silent overwrite, zero lost draft intent, clean convergence on both `Re-apply` and `Discard`.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | Captures / `psql` Proof: `____`

### Category 5 — Partial Pull -> `410` Snapshot -> Deferred Replay -> Offline Edit Convergence

- **Preconditions**: Synced trip with Candidate Route ready to finalize; ability to advance `sync_watermarks` on isolated `travel_partner_test` (`tp_migrator`) past the phone's stored cursor.
- **Procedure**:
  1. Trigger a multi-entity lifecycle operation (`trip.finalize_route` or `plan.transit.select_option`) whose server changes span pages (or simulate interrupted pull after page 1 caches the committed `trip_plan` while the pending operation remains for replay).
  2. Advance `public.sync_watermarks` (`min_retained_xid`, `min_retained_seq`) strictly below `pg_snapshot_xmin(pg_current_snapshot())` past the device's stored `v2` cursor so the next pull returns **`410 SYNC_CURSOR_EXPIRED`**.
  3. Let the phone fetch `GET /api/v1/sync/snapshot?protocol_version=2`, verify JCS SHA-256 checksum, and atomically swap staging tables while retaining unacknowledged pending ops and committed-lifecycle markers.
  4. Immediately cut network (**deferred replay** — before upload resumes), inspect the cached plan revision and budget version (confirming neither was double-incremented to revision `2`), and queue a dependent offline structural or budget edit.
  5. Restore connectivity -> confirm idempotent replay + dependent offline edit converge cleanly with zero `409 VERSION_CONFLICT` or `422` errors.
- **Expected Outcome**: Committed lifecycle state is never double-projected across `410` snapshot recovery, and offline follow-up edits bind to the exact committed server revision.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | Captures / `psql` Proof: `____`

### Category 6 — Manual Place Entry, Provider Fallback, 100m Duplicates & Wishlist

- **Preconditions**: FastAPI started with `TP_MAP_PROVIDER=none` (or offline/simulated `503`), then optionally with `TP_MAP_PROVIDER=photon` (zero-key).
- **Procedure**:
  1. Open **Add Place** while offline (and under `503`/`none` degraded banner) -> verify non-blocking manual fallback CTA; create `Phố cổ Hội An` (`15.8771, 108.3287`, `Unverified` private badge) and `京都市` (`35.0116, 135.7681`), verifying verbatim Vietnamese diacritics and Kanji preservation.
  2. Attempt adding `Hoi An Old Town` at `15.8774, 108.3289` (`~45m` away) -> verify `100m` soft-duplicate modal appears offering `Use existing` vs `Create new anyway`; verify a similarly named place in a different city (`> 100m`) does NOT falsely collide.
  3. Open **Trip Wishlist** on a repeated-city trip (`Tokyo -> Kyoto -> Tokyo`) -> verify leg filtering by `leg_key`, shared city wishlist visibility across both `Tokyo` legs with independent per-leg scheduled status, **Expand Day-Trip search** toggle, priority toggle (`Must-go` / `Backup`), opening-hours note override, and item removal (`TOMBSTONE` after reconnect).
  4. Verify optional live search debounce (`>= 400ms`, `>= 3` chars) and attribution display when `TP_MAP_PROVIDER=photon` (or `geoapify` if local key available).
- **Expected Outcome**: Manual place creation and Wishlist work 100% offline with exact Unicode fidelity, accurate `100m` deduplication, and clean server sync.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | Captures / `psql` Proof: `____`

### Category 7 — Process Termination, Cold Physical Reboot & Reconnect Convergence

- **Preconditions**: Standalone-offline APK (`app-debug-standalone-offline.apk`) installed; queued unconfirmed R1.1 edits exist in local SQLCipher (`Pending sync`).
- **Procedure**:
  1. Enable **Airplane Mode**, queue an offline route edit and wishlist edit, record `BOOT_COUNT` (`adb shell settings get global boot_count`), and force-stop the app:
     ```powershell
     & $ADB -s $SERIAL shell am force-stop com.travelpartner.mobile
     ```
  2. Cold-launch the app while still in Airplane Mode -> confirm Hardware Keystore unlocks SQLCipher with zero reprovisioning and all queued R1.1 drafts + `Pending sync` badges survive intact.
  3. Perform a **genuine physical device reboot** (`adb reboot` or hardware power cycle), wait for unlock, verify `BOOT_COUNT` incremented (`N -> N + 1`), launch in Airplane Mode -> confirm all local R1.1 data and pending ops remain intact.
  4. Re-enable connectivity, re-establish ADB reverse (`tcp:8000`, `tcp:8001`), sync -> confirm zero duplicate operations (`UNIQUE(actor_id, operation_id)`) and full PostgreSQL convergence.
- **Expected Outcome**: Zero data loss, zero key reprovisioning, zero duplicate writes across both `am force-stop` and full cold reboot.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | `BOOT_COUNT`: `____ -> ____` | Captures: `____`

### Category 8 — Physical `200%` Font Scaling & Accessibility Across All 9 `R1.1` Screens

- **Procedure**:
  1. Set system font scale to `2.0` (`200%`) via Android Settings -> Display / Font size (or verify OEM maximum if hardware caps `< 2.0`, e.g., Xiaomi HyperOS `1.45`; if capped `< 2.0`, record exact observed OEM max AND keep `200%`-capable AOSP/Pixel hardware verification flagged as a carried-forward hardware check):
     ```powershell
     & $ADB -s $SERIAL shell settings get system font_scale
     ```
  2. Trigger a **live** `font_scale` change while the app is open -> confirm `MainActivity.kt` `ReactHost.reload()` refreshes Fabric metrics cleanly with zero crash.
  3. Inspect all **9 `R1.1` screens** (`ExploreRoutesScreen`, `CandidateRouteEditorScreen`, `RouteCompareScreen`, `TripPlanScreen`, `StructurePreviewScreen`, `MaterializationConflictScreen`, `TransitComparatorScreen`, `TripWishlistScreen`, `AddPlaceScreen`) via screenshots and `uiautomator dump`:
     - Verify zero clipped/overlapping text, vertical scrolling reaches every CTA, non-color-only status badges (`Conflict`, `Sync failed`, `Pending sync`, `Synced`, `Incomplete estimate`, `UNSET`, `Needs Review`, `Unverified`), and TalkBack / touch-target accessibility (`>= 48dp` interactive hit areas).
  4. Restore system `font_scale` to `1.0` after capture.
- **Expected Outcome**: All 9 screens remain legible, scrollable, and interactive with zero clipping or crash on live scale change.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | Observed `font_scale`: `____` | Captures: `____`

### Category 9 — Native Security Checks, Protected-Screen Behavior & Logcat/Disk Secret Audit

- **Procedure**:
  1. **`FLAG_SECURE` & Backup Policy**:
     - Verify Recent Apps switcher renders TravelPartner blanked/black and OS screenshot capture is blocked across R1.1 screens (`TripPlan`, `ExploreRoutes`, `RouteCompare`).
     - Verify `dumpsys package com.travelpartner.mobile` confirms `allowBackup=false`, `dataExtractionRules`, `fullBackupContent`, and zero global `usesCleartextTraffic`.
  2. **Hardware Keystore & Encrypted SQLCipher Disk Audit (`run-as`)**:
     - Inspect app sandbox files via `& $ADB -s $SERIAL shell run-as com.travelpartner.mobile ls -la files/ databases/` -> verify SQLCipher DB header is **not** plaintext `"SQLite format 3"` and grep for synthetic strings (`Japan Autumn Loop`, `Phố cổ Hội An`, `b7-alpha@example.com`, JWT tokens) returns **`0` plaintext matches** on disk.
  3. **`ProtectedRouteGate` Fail-Closed Lock & Remote Session Revocation**:
     - Trigger remote revocation (`POST /api/v1/account/sessions/revoke` from host or offline expired-token logout) -> verify `ProtectedRouteGate` transitions immediately to `LOCKED_REAUTH_REQUIRED` with zero R1.1 Route/Plan/Place PII visible on screen and zero residual DB/key files after wipe completes.
  4. **Zero-Leak `logcat` & Server Log Audit**:
     - Dump app-scoped logcat (`adb -s $SERIAL logcat -d --uid=<APP_UID> > .local\r1-1-b7-e2e\b7-app-logcat.txt`) and scan BOTH `b7-app-logcat.txt` and `.local\r1-1-b7-e2e\fastapi-b7.jsonl` for `Bearer `, `eyJ`, `password`, `b7-alpha@example.com`, `Phố cổ Hội An`, and raw SQL/DSN strings -> must return **`0` matches**.
- **Expected Outcome**: `FLAG_SECURE` active, `allowBackup=false`, encrypted SQLCipher at rest, fail-closed `ProtectedRouteGate`, clean cryptographic wipe, and `0` log/disk leaks.
- **Evidence Capture (`PENDING_DEVICE`)**:
  - Status: `PENDING_DEVICE`
  - Executed At (`+07:00`): `____` | `logcat` lines scanned / leaks: `____ / ____` | Server log lines / leaks: `____ / ____`

---

## 5. Prototype-Retirement Checklist (Execute ONLY After `B7-B` Physical Acceptance)

> [!IMPORTANT]
> **Hard Retirement Gate**: Do **NOT** delete `spike_route_time_01` until Categories 1–9 above pass on physical Android and `R1.1` sign-off is approved. Keep `spike_money_01` and backend `spike_offsec_doc_00` intact through their existing **`R1.3`** gates.

### 5.1. Retention Policy Across Active Spike Directories

| Spike Directory | Files | Disposition | Gate |
| --- | --- | --- | --- |
| `backend/tests/unit/spike_route_time_01/` | `__init__.py`, `route_prototype.py`, `time_prototype.py`, `conformance_vectors_v1.json`, `test_route_01.py` (`22` tests), `test_time_01.py` (`10` tests) | **Retire ONLY after `B7-B` physical acceptance** (after verifying/migrating the 4 delta tests in §5.2 below) | `R1.1-B7-B` Sign-Off |
| `apps/mobile/tests/spike_route_time_01/` | `routeTimePreview.ts`, `routeTimeConformance.test.ts` (`4` tests) | **Retire ONLY after `B7-B` physical acceptance** | `R1.1-B7-B` Sign-Off |
| `backend/tests/unit/spike_money_01/` & `apps/mobile/tests/spike_money_01/` | `money_prototype.py`, `money_conformance_vectors_v1.json`, `test_money_01.py`, `moneyEngine.ts`, `moneyConformance.test.ts` | **KEEP** — `Expense`/`Refund` ledger persistence & UI ship in `R1.3` | `R1.3` Closure |
| `backend/tests/unit/spike_offsec_doc_00/` | `doc00_prototype.py`, `test_offsec_doc_00.py` | **KEEP** — Backend Vault upload/streaming/revocation ships in `R1.3` (`DOC-01`) | `R1.3` Closure |

### 5.2. `spike_route_time_01` Coverage Mapping to Promoted Production Tests

Before removing `spike_route_time_01`, confirm every invariant below is covered in production suites and **migrate the 4 explicitly marked delta tests** so zero regression coverage is lost:

| Spike Test / Capability | Promoted Production Coverage | Retirement Action Required |
| --- | --- | --- |
| `test_route_01.py`: `test_route_prototype_has_zero_framework_imports` | `backend/tests/architecture/test_layer_boundaries.py` (`test_module_domain_and_application_layers_have_no_framework_or_outer_imports`) | Covered — no migration needed |
| `test_route_01.py`: `N-1`, 0-night, Day-Trip, Waypoint, overnight completeness, multi-city ticket, country re-entry, Known-Route `UNSET`, Planning<->Exploring roundtrip, CandidateRoute edits, Preview purity, `RepreviewRequired`, HardBooking protection, Day-Trip promotion split, transit reuse, same-city merge, shifted downstream bookings, non-truncating duration, boundary movement windows, 500-sequence property invariants, conformance vectors (`20` tests) | `backend/tests/unit/test_r1_1_route_domain.py` (`7` consolidated tests incl. 500-sequence property suite + shared `contracts/conformance/route-time-conformance-v1.json`), `backend/tests/integration/test_r1_1_explore_plan_budget_db.py`, `backend/tests/integration/test_r1_1_structure_and_dates_db.py` | **Audit & verify** edge-case parity for competing partial overnight transit-reuse DP (`test_preview_surfaces_competing_and_partial_overnight_transit_reuse_impacts`) and `RemoveTripLeg` `PROMOTE_TO_LEG` booking reattachment before deleting `test_route_01.py` |
| `test_route_01.py`: `test_active_state_lock_and_hard_booking_immutability_in_proposals_and_swap` | Partially in `test_r1_1_route_domain.py`; `ApplyScheduleProposal` / `FullDaySwap` UI/API lands in `R1.2` | **Migrate test into `test_r1_1_route_domain.py`** (verifying promoted `modules/itinerary/domain/structure.py` directly) prior to deletion |
| `test_time_01.py`: `test_time_prototype_has_zero_framework_imports`, 6 temporal types, DST gap/fold, dateline crossings, device-zone invariance, materialization preview/apply, `tzdb` upgrade audit, conformance vectors (`6` tests) | `backend/tests/unit/test_r1_1_time_domain.py` (`4` tests) + `contracts/conformance/route-time-conformance-v1.json` + `backend/tests/architecture/test_layer_boundaries.py` | Covered — no migration needed |
| `test_time_01.py`: `test_detect_runtime_tzdb_version_cross_platform`, `test_property_randomized_timezone_roundtrip_and_dst_transition_sweeps` (`1,000` round-trips + `14,400` DST minute probes), `test_materialization_repreview_required_on_basis_duration_or_hard_booking_change`, `test_materialization_rejects_relative_items_outside_trip_days` (`4` tests) | Not yet duplicated verbatim inside `backend/tests/unit/test_r1_1_time_domain.py` | **MUST migrate all 4 tests into `backend/tests/unit/test_r1_1_time_domain.py`** in the retirement PR before deleting `spike_route_time_01` |
| `apps/mobile/tests/spike_route_time_01/routeTimeConformance.test.ts` (`4` tests: JCS hash, ROUTE-01 validation, TIME-01 DST probes, dateline crossings) | `apps/mobile/tests/r1_1.domain.conformance.test.ts` (`11` tests covering promoted `src/domain/{route,time,money}/` against `contracts/conformance/`), `apps/mobile/tests/r1_1.sync.v2.test.ts` (`17` tests), `apps/mobile/tests/r1_1.ui.flows.test.tsx` (`12` tests) | Covered — verify zero imports referencing `spike_route_time_01` before deletion |

### 5.3. Post-Retirement Verification Steps (Run in the `B7-B` Closure PR)

1. Confirm zero remaining references to `spike_route_time_01` in `backend/src/`, `apps/mobile/src/`, `apps/mobile/app/`, and CI workflows (update historical references in `engineering/adr/005-route-time-and-money-invariants.md` only as a retirement disposition note — never rewrite historical evidence).
2. Delete `backend/tests/unit/spike_route_time_01/` and `apps/mobile/tests/spike_route_time_01/`.
3. Re-run full backend checks (`ruff`, Linux+Windows `mypy`, `export_openapi.py --check`, fast + PostgreSQL 17 integration `pytest`), full mobile checks (`typecheck`, `check:api-drift`, `test`, `check:bundle:android`), `check_repo_hygiene.py`, and `git diff --check`.
4. Update [r1-1-explore-and-plan-evidence.md](r1-1-explore-and-plan-evidence.md) and [r1-1-explore-and-plan-implementation-plan.md](r1-1-explore-and-plan-implementation-plan.md) with physical Android evidence and final `R1.1` sign-off.
