# `R1.1-B7-B` Physical Android Verification & Prototype Retirement Runbook

| Attribute | Value |
| --- | --- |
| Scope | Reproducible continuation procedure for the deferred device-dependent portion of **`R1.1-B7`** (`B7-B`), governed by [R1.1 Explore & Plan Implementation Plan](r1-1-explore-and-plan-implementation-plan.md) and tracked in [R1.1 Verification Evidence](r1-1-explore-and-plan-evidence.md) |
| Target Android Application | Production `com.travelpartner.mobile` (`arm64-v8a`, SQLCipher `4.6.0`, KeyMint/TEE `TravelPartnerCryptoModule`, `FLAG_SECURE`, `allowBackup="false"`, list-first `ADR-008` `v1.2` without MapLibre) |
| Recorded APK Build Commit | **`d468b1a`** (rebuilt cleanly `2026-12-09 13:53`–`14:00 +07:00` after accepted `B7-B` functional remediation commits `8f07b1b` and `88d0e57`; supersedes historical `0209fee` and `00c8dd4`) |
| Recorded Standalone-Offline APK | `.local/r1-1-b7-apk/app-debug-standalone-offline.apk` (`59,105,150` bytes, SHA-256 `713372796d3563c618ebe79ee2bad8297bcdd559e18181a48c91ef05015fd196`) |
| Recorded Standard Dev APK | `.local/r1-1-b7-apk/app-debug.apk` (`56,969,291` bytes, SHA-256 `4ac44713de28423dfb006b0017adc8aed43333bf25c29e90bd541b0e88c3cd52`) |
| Backend Schema Target | Alembic revision **`20261209_0007`** on isolated **`travel_partner_test`** (never touch `travel_partner` dev DB or any production DB) |
| Current Physical Verification State | **`R1.1 ACCEPTED LOCALLY AT 93fdc28 (2026-12-09)`** — Initial run on `52e5016` / APK `0209fee` passed Categories `2, 3, 5, 6, 8 [OEM max 1.45], 9` and reproduced `DEFECT-B7B-01`..`04`. Accepted fixes (`8f07b1b`, `88d0e57`) were rebuilt at `d468b1a`, passed targeted physical retesting across Categories `1, 2, 4, 5, 7, 8 [OEM max 1.45], 9A/9B` (reviewed at `3022f81` with zero functional blockers), and `spike_route_time_01` has been migrated (`23` tests verbatim to promoted production suites) and retired with post-retirement verification passing ([r1-1-explore-and-plan-evidence.md §6.5–§6.6](r1-1-explore-and-plan-evidence.md)). Final R1.1 acceptance is recorded in [evidence §6.7](r1-1-explore-and-plan-evidence.md#67-final-local-acceptance-record-2026-12-09), with platform deferrals retained; B0 implementation remains pending under its separate assignment |

> [!CAUTION]
> **Safety & Evidence Invariants**:
> 1. Never invent Wireless ADB IPs, ports, pairing codes, device serials, or execution timestamps.
> 2. Never commit secrets, `.env` files, APK binaries, SQLite dumps, or `logcat` captures to Git (store captures exclusively under gitignored `.local/r1-1-b7-e2e/`).
> 3. Never pass privileged Supabase keys (`sb_secret_*` or `service_role` JWTs) into `EXPO_PUBLIC_*`.
> 4. Always restore local Docker containers (`docker compose stop postgres`) and stop `adb` server (`adb kill-server`) after testing finishes.

---

## 1. Mandatory Pre-Test Build Provenance & Build-Drift Detection Gate

Before touching the device, confirm whether `HEAD` or mobile/contract source files have drifted from the recorded APK build commit **`d468b1a`**.

```powershell
Set-Location D:\Project\TravelPartner

# 1. Record current HEAD and tracked working-tree cleanliness (preserve untracked .vscode/)
$CURRENT_HEAD = git rev-parse HEAD
Write-Output "CURRENT_HEAD: $CURRENT_HEAD"
git status --short --untracked-files=no

# 2. Detect ANY code/config/contract drift since the recorded APK build commit d468b1a
$DRIFT = git diff --name-only d468b1a..HEAD -- `
  apps/mobile/app apps/mobile/src apps/mobile/plugins `
  apps/mobile/app.json apps/mobile/package.json apps/mobile/pnpm-lock.yaml `
  contracts/generated contracts/conformance
if ($DRIFT) {
  Write-Warning "BUILD DRIFT DETECTED in mobile/contract paths since d468b1a:"
  $DRIFT
  Write-Warning "You MUST rebuild both APKs cleanly before starting B7-B!"
} else {
  Write-Output "Zero mobile/contract drift since d468b1a; prebuilt APKs may be verified by SHA-256."
}

# 3. Verify host APK SHA-256 against recorded build-summary JSONs
Get-FileHash .local\r1-1-b7-apk\app-debug-standalone-offline.apk -Algorithm SHA256
Get-FileHash .local\r1-1-b7-apk\app-debug.apk -Algorithm SHA256
```

**Drift Rule**:
- If `$DRIFT` is non-empty, `git status --short --untracked-files=no` is non-empty, OR host SHA-256 differs from `713372796d3563c618ebe79ee2bad8297bcdd559e18181a48c91ef05015fd196`, **rebuild cleanly** before physical testing and record the new commit SHA and APK SHA-256 in [r1-1-explore-and-plan-evidence.md](r1-1-explore-and-plan-evidence.md):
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
   $env:TP_MAP_PROVIDER = "none"          # Accepted: none | photon | nominatim | geoapify (switch to "photon" for zero-key live search)
   $env:TP_ROUTING_PROVIDER = "none"      # Accepted: none | geoapify | ors ("none" activates deterministic Haversine fallback)
   $env:TP_LOG_FILE_PATH = "..\.local\r1-1-b7-e2e\fastapi-b7.jsonl"
   .\.venv\Scripts\travel-partner-api.exe
   Pop-Location
   ```
   *(How Haversine fallback is exercised: `RoutingProvider` in `backend/src/travel_partner/bootstrap/config.py` accepts strictly `none`, `geoapify`, or `ors`. Setting `TP_ROUTING_PROVIDER=none` wires `DisabledRoutingEstimator`, so `POST /api/v1/routing/estimate` with `allow_offline_fallback=true` routes through `estimate_haversine_route` and returns `provider_status = "FALLBACK_HAVERSINE"` / `source_type = "HAVERSINE_OFFLINE"`. Non-road modes `PLANE`, `FERRY`, and `TRAIN` always use calibrated Haversine estimation regardless of provider, and mobile offline mode computes the matching Haversine fallback locally.)*
4. **Install Standalone-Offline APK & Verify Readiness**:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/health/ready
   & $ADB -s $SERIAL install -r .local\r1-1-b7-apk\app-debug-standalone-offline.apk
   & $ADB -s $SERIAL logcat -c
   & $ADB -s $SERIAL shell am start -n com.travelpartner.mobile/.MainActivity
   ```

---

## 3. Reproducible Test Fixtures & Disposable Account Prerequisites

Use strictly synthetic non-PII test data (never real personal documents, emails, or credentials). All B7-B fixture commands (`seed`, `inspect`, `compete`, `cleanup`) fail closed unless targeting isolated local PostgreSQL `travel_partner_test` at Alembic revision `20261209_0007` plus loopback API (`127.0.0.1:8000`) and GoTrue stub (`127.0.0.1:8001`), **and** before issuing `POST /api/v1/account/bootstrap` or any mutating API call, `b7_fixtures.py` executes a strictly read-only ephemeral `GET /api/v1/account` probe proving the loopback API is actively backed by that exact verified `travel_partner_test` database (aborting with zero API mutations if pointed at any other DB).

### 3.1. Account & Bootstrap Prerequisites

- **Disposable Account (`Alpha`)**:
  - Email: `b7-alpha@example.com`
  - Synthetic password: `B7-Synthetic-Pass-2026!` *(local GoTrue stub only; never used in cloud/staging/prod)*
  - Publishable key header (`apikey`): `local-dev-publishable-key`
- **Important Session-Continuity Rule**: `backend/scripts/dev_supabase_auth_stub.py` stores users and its ES256 signing keypair in memory. Keep the **same** auth-stub process running across `b7_fixtures.py seed`, phone sign-in (`b7-alpha@example.com` / `B7-Synthetic-Pass-2026!`), `b7_fixtures.py inspect`, `b7_fixtures.py compete`, and `b7_fixtures.py cleanup` so every device resolves to the exact same `account_id`.
- **Bootstrap Behavior**: `b7_fixtures.py` automatically registers (or signs into) `b7-alpha@example.com` on `127.0.0.1:8001`, calls `POST /api/v1/account/bootstrap` (`device_id = "host-b7-fixture-seeder"`), creates fixtures via supported application commands (narrowly seeding `trip_plans.{bookings_json, schedule_items_json}` via `tp_migrator` only where R1.1 has no creation command, followed immediately by supported `plan.dates.materialize`), and verifies both `/api/v1/sync/changes?protocol_version=2` and JCS-verified `/api/v1/sync/snapshot?protocol_version=2` before returning.

### 3.2. Reusable Fixture Helper Commands (`backend/scripts/b7_fixtures.py`)

Run from `D:\Project\TravelPartner` after PostgreSQL (`travel_partner_test` at `20261209_0007`), `dev_supabase_auth_stub.py` (`:8001`), and `travel-partner-api` (`:8000`) are running:

```powershell
# 1. Seed (repeatable: replaces only active [B7-FIX-*] trips via supported trip.delete; unrelated trips stay untouched)
Push-Location backend
.\.venv\Scripts\python.exe scripts/b7_fixtures.py seed `
  --manifest ..\.local\r1-1-b7-e2e\fixtures.json
Pop-Location

# 2. Inspect current [B7-FIX-*] IDs, plan revisions, bookings, schedule items, Needs Review & materialized events
Push-Location backend
.\.venv\Scripts\python.exe scripts/b7_fixtures.py inspect
Pop-Location

# 3. Commit competing edits from host-second-device on BOTH Category 4 trips (after phone queues offline ops)
Push-Location backend
.\.venv\Scripts\python.exe scripts/b7_fixtures.py compete --target both
Pop-Location

# 4. Cleanup strictly [B7-FIX-*] fixture trips via supported trip.delete (preserves unrelated trips & accounts)
Push-Location backend
.\.venv\Scripts\python.exe scripts/b7_fixtures.py cleanup `
  --manifest ..\.local\r1-1-b7-e2e\fixtures.json
Pop-Location

# Optional post-session DB hygiene: hard-delete strictly [B7-FIX-*] rows for b7-alpha@example.com from travel_partner_test
# (never truncates tables and never touches unrelated trips, accounts, or travel_partner dev DB)
Push-Location backend
.\.venv\Scripts\python.exe scripts/b7_fixtures.py cleanup --hard-delete `
  --manifest ..\.local\r1-1-b7-e2e\fixtures.json
Pop-Location
```

### 3.3. Seeded & Manual Fixtures Summary

| Fixture / Key | Synthetic Title / Value | Seeded Records & Expected IDs | Purpose |
| --- | --- | --- | --- |
| Primary Account (`Alpha`) | `b7-alpha@example.com` / `B7-Synthetic-Pass-2026!` | Bootstrapped via `127.0.0.1:8001` + `POST /api/v1/account/bootstrap` | Primary Solo Owner across Categories 1–9 |
| Secondary Host Device | `device_id = "host-second-device"` (same `Alpha` account) | Driven by `b7_fixtures.py compete` | Triggers genuine competing server edits for Category 4 (`409 REPREVIEW_REQUIRED`) |
| Primary Manual Trip (Cat 1 & 5) | `Japan Autumn Loop` (`JPY`, `2` travelers) | Created interactively on-device | Multi-leg `Tokyo (3n) -> Kamakura (0n) -> Kyoto (2n)`, Day-Trip `Nikko`, `JP -> KR -> JP` re-entry, Cat 5 page-50 fault test |
| `cat3_refinalize` *(seeded)* | `[B7-FIX-CAT3-REFIN] Tokyo -> Osaka HardBooking Plan` (`JPY`, rev `3`) | Finalized `leg-s-tyo` (Day `1–4`) -> `leg-s-osa` (Day `4–6`), transit `ilt-tr-tyo-osa` (Day `4` `09:00`), active HardBooking **`bk-osaka-hotel`** (`leg-s-osa`, Day `4`), standalone `HARD_BOOKING` item **`hb-item-osaka-kaiseki`** (`leg-s-osa`, Day `4` `19:00–21:00`), preserved `FIXED_INSTANT` **`hb-item-tyo-arrival`** (`leg-s-tyo`, `2026-10-10T01:00:00Z`), plus pre-seeded replacement route **`Tokyo -> Kyoto Replacement`** | Category 2 exact-restore + Category 3A re-finalization HardBooking decisions (`RouteCompareScreen`) |
| `cat3_structural` *(seeded)* | `[B7-FIX-CAT3-STRUCT] Tokyo -> Kyoto -> Osaka HardItem Plan` (`JPY`, rev `4`) | Finalized `leg-s-tyo` (Day `1–3`) -> `leg-s-kyo` (Day `3–5`) -> `leg-s-osa` (Day `5–7`), transits `ilt-tr-tyo-kyo` & `ilt-tr-kyo-osa`, active HardBooking **`bk-struct-osaka-hotel`** (`leg-s-osa`, Day `6`), standalone `HARD_BOOKING` item **`hb-struct-osaka-dinner`** (`leg-s-osa`, Day `6` `19:00–21:00`), preserved `FIXED_INSTANT` **`hb-struct-tyo-flight`** (`leg-s-tyo`, `2026-10-10T01:00:00Z`) | Category 3B structural `MoveTripLeg` (`Move earlier` on `leg-s-osa`, shifting Day `5–7 -> 3–5`) & standalone `HARD_BOOKING` decisions (`StructurePreviewScreen`) |
| `cat4_structural` *(seeded)* | `[B7-FIX-CAT4A] Structural Conflict Trip` (`VND`, rev `1`) | Finalized `Hanoi (2n, leg-s-han) -> Da Nang (2n, leg-s-dad)` | Category 4 Trip 1 — structural `plan.structure.apply` `409 REPREVIEW_REQUIRED` |
| `cat4_materialization` *(seeded)* | `[B7-FIX-CAT4B] DST Materialization Conflict Trip` (`USD`, rev `3`, `America/New_York`) | Finalized `NYC (2n, leg-s-nyc) -> BOS (2n, leg-s-bos)`, `ilt-tr-nyc-bos` Day `1` `01:30` (`AMBIGUOUS_LOCAL_TIME` on `2026-11-01`), Day-Trip **`dt-brooklyn`** Day `1` `02:30` (`NONEXISTENT_LOCAL_TIME` on `2026-03-08`), unmaterialized (`RELATIVE_DAY`) | Category 4 Trip 2 — DST preview + offline apply + `409 REPREVIEW_REQUIRED` (`MaterializationConflictScreen`) |
| `dst_reference` *(seeded)* | `[B7-FIX-DST-REF] Materialized DST Reference Trip` (`USD`, rev `4`, `America/New_York`) | Already materialized on `2026-11-01`: `transit:ilt-tr-nyc-bos` (`FIXED_INSTANT`, `LATER`, `fold=1`, `2026-11-01T06:30:00Z`, `-18000`) & `day_trip:dt-hoboken` (`FIXED_LOCAL`, `EARLIER`, `fold=0`, `2026-11-01T05:30:00Z`, `-14400`) | Category 3C valid materialized DST-boundary reference verification |
| Vietnamese & Unicode Place Fixture | `Phố cổ Hội An` (`15.8771, 108.3287`), `Chợ Bến Thành` (`10.7725, 106.6980`), `京都市` (`35.0116, 135.7681`), duplicate probe **`Pho co Hoi An`** (similarity `1.0000 >= 0.72`) at `15.8774, 108.3289` (`39.63m <= 100.0m`) | Entered interactively on-device | Manual fallback, Unicode preservation, `100m` soft duplicate (`BR-03.5`), repeated-city Wishlist (Category 6) |

---

## 4. Physical Android E2E Verification Categories (All 9 Categories — Executed `2026-12-09`)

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
- **Evidence Capture (`FAIL` — Remediation Required)**:
  - Status: **`FAIL`** (`DEFECT-B7B-02` [P1] & `DEFECT-B7B-03` [P2])
  - Executed At (`+07:00`): `2026-12-09 09:23`–`09:47` | Device: `Xiaomi Redmi Note 13 Pro+ 5G` (`23090RA98G`, Android `16` / SDK `36`, APK `0209fee` SHA-256 `98cb3314...ce3024`)
  - Captures / `psql` Proof: `defect2_09_compare_blocked.xml` (UI-created `Route 1` permanently blocked on `MISSING_START_BOUNDARY`, `MISSING_END_BOUNDARY`, `INCOMPLETE_DAY_BUDGET_CONTEXTS`); `cat1_compare_top.xml` / `cat1_compare_bot2.xml` (seeded `Route A` `120000 JPY` incl. `overlap_lodging_minor=5000`, `0`-night `KAM`, `Route B` `JP` re-entry warning); `cat1_defect3_conflict_screen.xml` (stacked offline `finalize_route` -> `plan.transit.select_option` -> `AddDayTrip` hit spurious `409 REPREVIEW_REQUIRED` at `02:45:28.890Z`, recovered via Re-apply to PG `plan_revision = 3`, `opt-taxi` `12000 JPY`, `dt-dt-nikko` + `dt-nikko-2`, `initial_target_budget_minor = 120000`).

### Category 2 — Fresh Finalization and Re-Finalization onto an Existing Plan

- **Preconditions**: Use a trip with an existing synced `TripPlan` (`Tokyo -> Osaka`, `plan_revision = 1`, `InitialTargetBaseline = SET`).
- **Procedure**:
  1. Tap **Return to Exploring** -> confirm mirrored `CandidateRoute` appears linked to `source_plan_revision_id` while existing plan data is NOT moved to `Needs Review`.
  2. Re-finalize the **unmodified** mirrored route -> confirm idempotent restore (same `plan_revision`, zero spurious forecast bump).
  3. Return to Exploring again, modify `Osaka -> Kyoto`, and queue **Re-Finalization** offline -> verify **Trip Plan** reads and subsequent queued edits target the new projected `Kyoto` legs (never stale `Osaka` legs), `InitialTargetBaseline` stays immutable, and `forecast_revision` increments.
  4. Also verify **Start from Known Route (`EC-01.1`)** on a fresh trip: confirm `InitialTargetBaseline` displays `UNSET` (never `0`, zero synthetic `%` variance), then confirm initial baseline once (`UNSET -> SET`).
  5. Reconnect and confirm full server convergence.
- **Expected Outcome**: Idempotent exact restore, non-stale offline re-finalization reads/writes, immutable `InitialTargetBaseline`, and set-once `UNSET -> SET` shortcut behavior all converge cleanly.
- **Evidence Capture (`PASS`)**:
  - Status: **`PASS`**
  - Executed At (`+07:00`): `2026-12-09 08:53`–`09:46` | Captures / `psql` Proof: `cat2_01_exact_restore_plan.xml` (idempotent exact restore PG `plan_revision = 3`, `forecast_revision = 3`, `0` Needs Review); `cat2_17_budget_unset.xml` -> `cat2_18_budget_set.xml` (Known Route `UNSET -> SET`, PG `initial_target_budget_status = SET`, `initial_target_budget_minor = 50000`); `cat12_after_airplane_off.xml` (offline re-finalization `Tokyo -> Osaka` to `Tokyo -> Kyoto` + offline `AddDayTrip` on `leg-s-kyo` converged to PG `plan_revision = 3`, active legs `leg-s-tyo`/`leg-s-kyo`, immutable `initial_target_budget_minor = 84000`, `forecast_revision = 3`, `[OK] Synced`).

### Category 3 — HardBooking Decisions, Standalone Fixed Items & Materialized Cases

- **Fixture Setup & Verification**:
  1. Run fixture seeding (from repo root) and sync the phone (`Sync now` on `Trips`):
     ```powershell
     Push-Location backend
     .\.venv\Scripts\python.exe scripts/b7_fixtures.py seed --manifest ..\.local\r1-1-b7-e2e\fixtures.json
     .\.venv\Scripts\python.exe scripts/b7_fixtures.py inspect
     Pop-Location
     ```
  2. Confirm `inspect` prints `snapshot_checksum_verified: true` and all 5 `[B7-FIX-*]` trips appear on the phone with `Synced` badges.
- **Procedure**:
  1. **Part 3A — Re-Finalization onto Existing `Tokyo -> Osaka` Plan (`[B7-FIX-CAT3-REFIN]`, `RouteCompareScreen`)**:
     - Expected displaced IDs on `leg-s-osa`: active HardBooking **`bk-osaka-hotel`** (`target_kind = LEG`, Day `4`) AND standalone `HARD_BOOKING` schedule item **`hb-item-osaka-kaiseki`** (`booking_id = null`, Day `4` `19:00–21:00`). Unaffected `FIXED_INSTANT` item **`hb-item-tyo-arrival`** (`leg-s-tyo`, `2026-10-10T01:00:00Z`) must remain preserved.
     - Open `[B7-FIX-CAT3-REFIN]` -> **Trip plan & budget** -> tap **Return to exploring** -> open **Compare routes** (`RouteCompareScreen`) -> locate pre-seeded **`Tokyo -> Kyoto Replacement`**.
     - Confirm **HardBooking decisions required** lists both `bk-osaka-hotel` and `hb-item-osaka-kaiseki`, and **Finalize this route** stays disabled while undecided.
     - Tap **Cancel re-finalization** (`CANCEL_OPERATION`) on `bk-osaka-hotel` -> verify submission remains blocked (`"Re-finalization is blocked while any displaced HardBooking is set to Cancel."`), zero server/local mutation occurs, and both items stay `ACTIVE`/`SCHEDULED`.
     - Select **Move to Needs Review** (`KEEP_IN_NEEDS_REVIEW`) for **both** `bk-osaka-hotel` and `hb-item-osaka-kaiseki` -> tap **Finalize this route** -> sync -> verify **Items need review** banner appears (`2` open items), both records remain intact (never deleted), and `hb-item-tyo-arrival` keeps `2026-10-10T01:00:00Z` untouched.
  2. **Part 3B — Structural Reorder Shifting Downstream Leg with Standalone `HARD_BOOKING` Item (`[B7-FIX-CAT3-STRUCT]`, `StructurePreviewScreen`)**:
     - Expected affected IDs when moving `leg-s-osa` earlier (`[leg-s-tyo, leg-s-osa, leg-s-kyo]`, shifting `leg-s-osa` from Day `5–7` to Day `3–5`): active HardBooking **`bk-struct-osaka-hotel`** (`affected_hard_booking_ids`, Day `6` out of window), standalone `HARD_BOOKING` schedule item **`hb-struct-osaka-dinner`** (`affected_hard_booking_item_ids`, `booking_id = null`, Day `6` out of window), and broken transits **`ilt-tr-tyo-kyo`** & **`ilt-tr-kyo-osa`**. Unaffected `FIXED_INSTANT` item **`hb-struct-tyo-flight`** (`leg-s-tyo` Day `1`, `2026-10-10T01:00:00Z`) must remain preserved.
     - Open `[B7-FIX-CAT3-STRUCT]` -> **Trip plan & budget** -> on `3. OSA (JP) · Day 5–7`, tap **Move earlier (preview)** -> opens `StructurePreviewScreen`.
     - Verify **Affected HardBookings** renders both `bk-struct-osaka-hotel` and `hb-struct-osaka-dinner` with choices `Move To Needs Review` (`MOVE_TO_NEEDS_REVIEW`), `Reattach If Valid` (`REATTACH_IF_VALID`), and `Cancel Operation` (`CANCEL_OPERATION`), and **Displaced transits with user data** lists `ilt-tr-tyo-kyo` and `ilt-tr-kyo-osa`.
     - Test **`Cancel Operation`** -> tap **Confirm & apply change** -> verify clean cancellation with zero mutation.
     - Test fail-closed **`Reattach If Valid`** on `hb-struct-osaka-dinner` (keeping `bk-struct-osaka-hotel` on `Move To Needs Review` and both broken transits on `Keep In Needs Review`) -> tap **Confirm & apply change** -> verify fail-closed rejection (`HARD_BOOKING_REATTACH_INVALID`) because Day `6` falls outside shifted `leg-s-osa` Day `3–5`!
     - Switch both `bk-struct-osaka-hotel` and `hb-struct-osaka-dinner` to **`Move To Needs Review`** (and both broken transits to **`Keep In Needs Review`**) -> tap **Confirm & apply change** -> sync -> confirm `leg-s-osa` moves cleanly to Day `3–5` while both HardBooking/item details are preserved in `needs_review_entries` (`resolution_status = OPEN`) and `hb-struct-tyo-flight` keeps `2026-10-10T01:00:00Z` verbatim.
     - *(Note: as fixed in `11e6c35` and included in the rebuilt `0209fee` APKs, `RemoveTripLeg` and `RemoveDayTrip` also emit deduplicated `OPEN` `NeedsReviewEntry` rows (`nr-hb-item-<item_id>`) for affected standalone `HARD_BOOKING` schedule items in both Python and mobile TypeScript, so removing a leg or day-trip with a standalone `HARD_BOOKING` surfaces the same review banner as `MoveTripLeg`.)*
  3. **Part 3C — Valid Materialized Fixed-Instant & DST-Boundary Verification (`[B7-FIX-DST-REF]`)**:
     - Run `b7_fixtures.py inspect` (and open `[B7-FIX-DST-REF]` on-device) to confirm:
       - `cat3_refinalize` & `cat3_structural` retain `hb-item-tyo-arrival` / `hb-struct-tyo-flight` (`FIXED_INSTANT`, `2026-10-10T01:00:00Z`) and `OPEN` `needs_review` entries for the displaced Osaka records.
       - `[B7-FIX-DST-REF]` displays materialized calendar dates (`2026-11-01` `America/New_York`) with both `transit:ilt-tr-nyc-bos` (`FIXED_INSTANT`, `LATER`, `fold=1`, `2026-11-01T06:30:00Z`) and `day_trip:dt-hoboken` (`FIXED_LOCAL`, `EARLIER`, `fold=0`, `2026-11-01T05:30:00Z`).
- **Expected Outcome**: Zero silent deletion, shifting, or auto-parking of any `HardBooking` or standalone fixed item; invalid `REATTACH_IF_VALID` fails closed; explicit `KEEP_IN_NEEDS_REVIEW` / `MOVE_TO_NEEDS_REVIEW` decisions converge identically on mobile SQLCipher and PostgreSQL `trip_plans` / `needs_review_entries` while preserving unaffected `FIXED_INSTANT` UTC timestamps.
- **Evidence Capture (`PASS`)**:
  - Status: **`PASS`**
  - Executed At (`+07:00`): `2026-12-09 08:52`–`08:59` | Captures / `b7_fixtures.py inspect` Proof: `cat3a_11_compare_hb.xml`–`cat3a_14_after_refinalize.xml` (3A: `CANCEL_OPERATION` blocked; `KEEP_IN_NEEDS_REVIEW` converged to `plan_revision = 4`, immutable `104440 JPY`, `3` open `needs_review_entries`, preserved `hb-item-tyo-arrival` at `2026-10-10T01:00:00Z`); `cat3b_04`–`cat3b_13` (3B: `MoveTripLeg` blocked `CANCEL_OPERATION` & fail-closed `REATTACH_IF_VALID`, converged `MOVE_TO_NEEDS_REVIEW` to `plan_revision = 5` with `4` open entries; bonus `RemoveTripLeg(leg-s-tyo)` verified `11e6c35` fix at `plan_revision = 6` with `nr-hb-item-hb-struct-tyo-flight:SCHEDULE_ITEM:OPEN`); `cat3c_03`–`cat3c_05` + `cat3_post_inspect.json` (3C: `LATER fold=1` `2026-11-01T06:30:00Z`, `EARLIER fold=0` `2026-11-01T05:30:00Z`).

### Category 4 — `409 REPREVIEW_REQUIRED` Resolution & Draft Preservation (Structural + Materialization)

- **Preconditions**:
  - Fixtures seeded via `b7_fixtures.py seed` and synced to the phone (`Synced` badge on both independent conflict trips):
    - **Trip 1 (`[B7-FIX-CAT4A] Structural Conflict Trip`)**: finalized `Hanoi -> Da Nang` at **`plan_revision = 1`**.
    - **Trip 2 (`[B7-FIX-CAT4B] DST Materialization Conflict Trip`)**: finalized `New York -> Boston` (`America/New_York`) at **`plan_revision = 3`** with `ilt-tr-nyc-bos` (Day `1` `01:30`, fall-back fold on `2026-11-01`) and `dt-brooklyn` (Day `1` `02:30`, spring-forward gap on `2026-03-08`), currently unmaterialized (`RELATIVE_DAY`).
  - Confirm starting revisions via `.\.venv\Scripts\python.exe scripts/b7_fixtures.py inspect` (from `backend/`).
- **Procedure**:
  1. **Step 1 — Obtain & Resolve Materialization Preview ONLINE on Trip 2 (`[B7-FIX-CAT4B]`)**:
     - While **online**, open `[B7-FIX-CAT4B]` -> **Trip plan & budget** -> scroll to **Calendar date setup**.
     - Enter Trip start date **`2026-03-08`** and tap **Preview calendar dates** -> observe `day_trip:dt-brooklyn` flagged **`NONEXISTENT_LOCAL_TIME`** (`02:30` spring-forward gap in `America/New_York`), disabling **Apply calendar dates**. *(Optional pre-check: test `2026-11-01` first to confirm `transit:ilt-tr-nyc-bos` surfaces `AMBIGUOUS_LOCAL_TIME`, then enter `2026-03-08`.)*
     - Select **`Next Valid`** (`NEXT_VALID`) for `day_trip:dt-brooklyn` and tap **Re-preview with choices** **while still online** -> confirm signed preview refreshes cleanly (`can_apply_directly = true`, **Apply calendar dates** button enabled) and stays held in `TripPlanScreen` memory.
  2. **Step 2 — Go OFFLINE Without Losing That Preview & Queue `plan.dates.materialize`**:
     - **Do NOT navigate away from `TripPlanScreen`!** Enable **Airplane Mode** (or remove `adb reverse tcp:8000` on host so the phone is offline).
     - Tap **Apply calendar dates** -> confirm `plan.dates.materialize` (`base_version = 3`, signed preview + `NEXT_VALID` choice preserved) queues cleanly offline (`[...] Pending sync` badge, zero crash or lost preview).
  3. **Step 3 — While Still OFFLINE, Queue Structural Edit on Trip 1 (`[B7-FIX-CAT4A]`)**:
     - Navigate back to `Trips` -> open `[B7-FIX-CAT4A]` -> **Trip plan & budget**.
     - Under **Trip legs timeline**, enter City `SGN`, Country `VN`, Timezone `Asia/Ho_Chi_Minh`, Nights `2`, tap **Insert leg (preview)** -> confirm offline preview banner in `StructurePreviewScreen` -> tap **Confirm & apply change** -> queues `plan.structure.apply` (`base_version = 1`) offline (`[...] Pending sync`).
  4. **Step 4 — Commit Competing Host Changes on BOTH Trips (`host-second-device`)**:
     ```powershell
     Push-Location backend
     .\.venv\Scripts\python.exe scripts/b7_fixtures.py compete --target both
     Pop-Location
     ```
     Confirm output reports **both** trips advanced on PostgreSQL:
     - `[B7-FIX-CAT4A]`: `plan_revision 1 -> 2` (added `dt-host-hue-1` on `leg-s-dad`),
     - `[B7-FIX-CAT4B]`: `plan_revision 3 -> 4` (added `dt-host-cambridge-1` on `leg-s-bos`).
  5. **Step 5 — Reconnect Phone & Trigger Sync (`409 REPREVIEW_REQUIRED` on BOTH Trips)**:
     - Disable Airplane Mode (restore `adb reverse tcp:8000` / `tcp:8001` if removed) and tap **Sync now**.
     - Verify **both** `[B7-FIX-CAT4A]` and `[B7-FIX-CAT4B]` receive HTTP **`409 REPREVIEW_REQUIRED`** with fresh `server_bundle` and `impact_preview`, zero partial apply on PostgreSQL, `Conflict` badge precedence over any later `Pending sync` op on the same trip, and unaffected unrelated trips syncing independently.
  6. **Step 6 — Verify Re-Apply and Discard Outcomes Separately**:
     - **6A. Re-apply Outcome (on `[B7-FIX-CAT4A]` via `StructurePreviewScreen`, and/or `[B7-FIX-CAT4B]` via `MaterializationConflictScreen`)**:
       - Open `[B7-FIX-CAT4A]` -> tap **Review conflict** on the warning banner -> opens `StructurePreviewScreen` showing **Re-preview required (server changed)**, `Rev 2`, and the preserved `Insert leg SGN` draft.
       - Tap **Re-apply on latest revision** -> sync -> verify:
         - Re-queued `plan.structure.apply` submits against `base_version = 2` with the fresh `preview_token` / `preview_input_hash`,
         - Server converges to **`plan_revision = 3`** containing **both** host's `dt-host-hue-1` AND phone's inserted `SGN` leg,
         - Conflict row clears and badge returns to **`Synced`**.
       - *(If also verifying Re-apply on `MaterializationConflictScreen` for `[B7-FIX-CAT4B]`: note that the preserved `NEXT_VALID` choice is pre-selected; if you change a DST choice, tap **Re-preview with choices** online first to clear dirty state, then tap **Re-apply on latest revision** -> server converges `rev 4 -> 5` with `day_trip:dt-brooklyn` materialized at `2026-03-08T07:00:00Z`.)*
     - **6B. Discard Draft Outcome (on `[B7-FIX-CAT4B]` via `MaterializationConflictScreen`, and optionally on `[B7-FIX-CAT4A]` after re-seeding)**:
       - Open `[B7-FIX-CAT4B]` -> tap **Review conflict** -> opens `MaterializationConflictScreen` showing **Review Date Conflict**, `Rev 4`, and the preserved `2026-03-08` + `NEXT_VALID` draft choice.
       - Tap **Discard draft** -> verify:
         - Local conflicted pending operation and conflict record are deleted immediately,
         - Optimistic local overlay reverts cleanly to the authoritative server plan at **`plan_revision = 4`** (host's `dt-host-cambridge-1` intact, `materialized_events` empty / unmaterialized),
         - **Zero** server mutation occurs (`plan_revision` remains **`4`** in `b7_fixtures.py inspect` and PostgreSQL), and badge returns to **`Synced`**.
  7. **Step 7 — Scoped Fixture Cleanup (after Categories 3 & 4 finish)**:
     ```powershell
     Push-Location backend
     .\.venv\Scripts\python.exe scripts/b7_fixtures.py cleanup --manifest ..\.local\r1-1-b7-e2e\fixtures.json
     Pop-Location
     ```
     *(Sync phone afterward so tombstones remove `[B7-FIX-*]` trips cleanly while preserving `Japan Autumn Loop` and all other non-fixture trips.)*
- **Expected Outcome**: Both structural (`plan.structure.apply`) and materialization (`plan.dates.materialize`) paths genuinely hit `409 REPREVIEW_REQUIRED` with zero silent overwrite or lost draft intent; **Re-apply** converges cleanly to `R + 2` keeping both competing and re-applied changes, while **Discard draft** restores authoritative server state at `R + 1` with zero server mutation.
- **Evidence Capture (`PARTIAL / OPEN FINDING` — Conflict Subchecks Passed; `DEFECT-B7B-01` Open)**:
  - Status: **`PASS (Conflict Subchecks) — OPEN FINDING (`DEFECT-B7B-01` [P2])`** *(reconciliation & targeted physical retest required after connectivity-recovery fix and APK rebuild)*
  - Executed At (`+07:00`): `2026-12-09 09:00`–`09:13` | `CAT4A` (`Re-apply`) / `CAT4B` (`Discard`) Proof: `cat4_05`/`cat4_10`/`cat4_12` (online `AMBIGUOUS_LOCAL_TIME` & `NONEXISTENT_LOCAL_TIME` + `NEXT_VALID` re-preview); genuine Airplane Mode queued both trips; `b7_fixtures.py compete --target both` advanced `CAT4A` `1 -> 2` & `CAT4B` `3 -> 4`; reconnect hit 2x `409 REPREVIEW_REQUIRED` (`02:09:27.982Z`, `02:09:28.236Z`); `cat4_40_cat4a_synced.xml` (`CAT4A` Re-apply -> PG `plan_revision = 5`, both host `dt-host-hue-1` & phone `HAN -> DAD -> SGN` intact); `cat4_30_cat4b_discarded.xml` (`CAT4B` Discard -> PG `plan_revision = 4`, `0` server mutation); `cat4_15`–`cat4_17` & `defect_01_after_bg_fg.xml` (`DEFECT-B7B-01` stale cached offline state recovery failure proof).

### Category 5 — Partial Pull -> `410` Snapshot -> Deferred Replay -> Offline Edit Convergence

- **Why Deterministic Seeding & Fault Injection Are Required**: Production `SyncCoordinator` pulls pages of **`DEFAULT_PULL_PAGE_LIMIT = 50`** (`apps/mobile/src/platform/sync/syncCoordinator.ts`) and runs `pullOnce() -> pushPending() -> pullOnce()` in one cycle. A standalone `trip.finalize_route` emits only `3` `sync_changes` rows (`trip`, `trip_plan`, `trip_budget`), so without deterministic page-boundary seeding it fits on Page 1, and manually toggling Airplane Mode cannot reliably intercept `pushPending()` between snapshot catch-up and replay.
- **Deterministic Setup (Reusable Helper `backend/scripts/b7_fault_proxy.py`)**:
  1. Start FastAPI temporarily on loopback port **`127.0.0.1:8010`** (same env vars as §2.2 Terminal 3, changing only `$env:TP_HTTP_PORT = "8010"`), while keeping `adb reverse tcp:8000 tcp:8000` pointed at port `8000`.
  2. Launch the checked-in loopback fault-injection proxy (`backend/scripts/b7_fault_proxy.py`, refuses non-loopback listen/upstream hosts) in a separate terminal:
     ```powershell
     New-Item -ItemType Directory -Force .local\r1-1-b7-e2e | Out-Null
     Set-Content .local\r1-1-b7-e2e\proxy_phase.txt "PASSTHROUGH"
     Push-Location backend
     .\.venv\Scripts\python.exe scripts/b7_fault_proxy.py `
       --host 127.0.0.1 `
       --port 8000 `
       --upstream http://127.0.0.1:8010 `
       --phase-file ..\.local\r1-1-b7-e2e\proxy_phase.txt `
       --filler-count 48
     Pop-Location
     ```
     Verify proxy health and current phase via `Invoke-RestMethod http://127.0.0.1:8000/_proxy/state`.
  3. Supported deterministic phases (switch via `Set-Content .local\r1-1-b7-e2e\proxy_phase.txt "<PHASE>"` or `Invoke-RestMethod -Method Post http://127.0.0.1:8000/_proxy/phase -ContentType application/json -Body '{"phase":"<PHASE>"}'`):
     - `PASSTHROUGH`: forwards every request unmodified to upstream FastAPI (`127.0.0.1:8010`).
     - `SEED_AND_DROP_FINALIZE_ACK`: passes initial empty `GET /api/v1/sync/changes`, then upon receiving `POST /api/v1/sync/commands` for `trip.finalize_route`: (a) commits **`48` filler `sync_changes` rows** on an auxiliary trip (`B7 Page Boundary Filler`: `1` `trip.create` + `47` `trip.update` calls via `127.0.0.1:8010` using the caller's Bearer token), (b) forwards `trip.finalize_route` to `127.0.0.1:8010` (committing rows **#49 `trip`**, **#50 `trip_plan` rev 1**, and **#51 `trip_budget` v1** in one `xid8` transaction), (c) **immediately auto-arms `HOLD_PAGE_2`** (updating `--phase-file` so any automatic mobile retry cannot consume all 51 changes or clear the pending finalize op while the operator inspects SQL), and (d) returns HTTP `503` (`PROXY_INJECTED_LOST_ACK`).
     - `HOLD_PAGE_2`: passes the **first** `GET /api/v1/sync/changes` (`limit=50`, returning rows #1..#50 with `has_more = true`), returns HTTP `503` (`PROXY_INJECTED_PAGE2_HOLD`) on the **second** and subsequent `GET /api/v1/sync/changes` (Page 2), and holds `POST /api/v1/sync/commands` with HTTP `503` (`PROXY_INJECTED_LOST_ACK`) while `finalize_committed` is true so `pullOnce()` halts cleanly at the exact Page 1 / Page 2 split before `trip_budget` (#51) or `pushPending()` completes.
     - `ALLOW_410_AND_SNAPSHOT_HOLD_PUSH`: forwards `GET /api/v1/sync/changes` (`410` then post-snapshot `200` catch-up `changes: []`) and `GET /api/v1/sync/snapshot` (`200`), while returning HTTP `503` (`PROXY_INJECTED_DEFERRED_REPLAY_HOLD`) for `POST /api/v1/sync/commands` so deferred replay is held deterministically.
- **Procedure**:
  1. Start with `Japan Autumn Loop` synced at cursor `C0` (`EXPLORING`, Candidate Route A ready to finalize, `0` unpulled server changes). Record `C0` from Diagnostics or `sync_changes` max `(commit_xid, change_seq)`.
  2. Switch phase: `Set-Content .local\r1-1-b7-e2e\proxy_phase.txt "SEED_AND_DROP_FINALIZE_ACK"`, then tap **Finalize** on Candidate Route A on the phone.
  3. **Verify Page-Boundary Seeding (`_proxy/state` + PostgreSQL `travel_partner_test`)**:
     ```powershell
     Invoke-RestMethod http://127.0.0.1:8000/_proxy/state | ConvertTo-Json -Depth 4
     ```
     Confirm `filler_changes_seeded == 48`, `finalize_committed == true`, `auto_armed_pull_barrier == true`, and `phase == "HOLD_PAGE_2"` (automatically armed to prevent background client retries from pulling Page 2 during inspection), then verify in PostgreSQL:
     ```sql
     SELECT row_number() OVER (ORDER BY commit_xid, change_seq) AS pos,
            commit_xid::text, change_seq, entity_type, entity_version, origin_operation_id
     FROM public.sync_changes
     WHERE (commit_xid, change_seq) > ('<C0_XID>'::xid8, <C0_SEQ>)
     ORDER BY commit_xid, change_seq;
     ```
     Confirm **51** rows exist with `pos = 49` (`trip`), `pos = 50` (`trip_plan`, `entity_version = 1`), and `pos = 51` (`trip_budget`, `entity_version = 1`). Record `(X50, S50)` from row `pos = 50` and `S51` from row `pos = 51`.
  4. If the phone has not already automatically pulled Page 1, tap **Sync now** while the proxy is in `HOLD_PAGE_2` -> verify `GET /_proxy/state` records `passed_page_1_sync_changes` (`200`, `page1_next_cursor = v2:<X50>:<S50>`) followed by `held_page_2_sync_changes` (`503`).
  5. Advance `public.sync_watermarks` strictly past the Page 1 cursor `(X50, S50)` and strictly below `pg_snapshot_xmin(pg_current_snapshot())` as `tp_migrator` on isolated `travel_partner_test`:
     ```sql
     UPDATE public.sync_watermarks
     SET min_retained_xid = (SELECT commit_xid FROM public.sync_changes WHERE change_seq = <S51>),
         min_retained_seq = <S51>,
         updated_at = NOW()
     WHERE id = 1
       AND (SELECT commit_xid FROM public.sync_changes WHERE change_seq = <S51>)
           < pg_snapshot_xmin(pg_current_snapshot());
     ```
     Confirm `UPDATE 1` before continuing.
  6. Switch phase: `Set-Content .local\r1-1-b7-e2e\proxy_phase.txt "ALLOW_410_AND_SNAPSHOT_HOLD_PUSH"` and tap **Sync now** on the phone -> verify `GET /_proxy/state` records exact sequence: `GET /api/v1/sync/changes` -> **`410`**, `GET /api/v1/sync/snapshot` -> **`200`**, catch-up `GET /api/v1/sync/changes` -> **`200`**, followed by `POST /api/v1/sync/commands` -> **`503`** (`held_deferred_replay_push`).
  7. **Pre-Replay Assertions (Zero Double-Projection)**:
     - Open **Trip Plan** and **Budget** on-device while replay is held: confirm `TripPlan` displays committed revision `1` (NOT double-projected to revision `2`), `TripBudget` displays committed version `1` (NOT version `2`), and `trip.finalize_route` remains queued without duplicating legs or budget items.
     - While `POST /api/v1/sync/commands` is still held (or in Airplane Mode), queue a dependent offline edit (e.g., `AddDayTrip` on `leg-*` and/or `budget.estimate.upsert`).
  8. **Convergence Assertions**: Switch phase: `Set-Content .local\r1-1-b7-e2e\proxy_phase.txt "PASSTHROUGH"`, tap **Sync now**, and verify `GET /_proxy/state` + FastAPI logs show:
     - `trip.finalize_route` returns `200` with `replayed: true` (idempotent replay, zero duplicate server state),
     - Dependent offline edit uploads with exact `base_version = 1` and returns `200` (advancing plan/budget to version `2`), with **`0`** `409 VERSION_CONFLICT` and **`0`** `422` errors,
     - PostgreSQL `trip_plans` / `trip_budget_states` match the on-device UI (`Synced` badge).
  9. **Mandatory Cleanup**:
     ```powershell
     # 1. Soft-delete the auxiliary filler trip via the proxy cleanup endpoint (pass Alpha's Bearer token):
     Invoke-RestMethod -Method Post http://127.0.0.1:8000/_proxy/cleanup-filler `
       -Headers @{ Authorization = "Bearer <ALPHA_ACCESS_TOKEN>" }

     # 2. Reset sync_watermarks on isolated travel_partner_test:
     docker exec travel-partner-postgres psql -U tp_migrator -d travel_partner_test `
       -c "UPDATE public.sync_watermarks SET min_retained_xid = '0'::xid8, min_retained_seq = 0, updated_at = NOW() WHERE id = 1;"
     ```
     Then stop `b7_fault_proxy.py` (`Ctrl+C`), remove `.local\r1-1-b7-e2e\proxy_phase.txt`, and restart FastAPI directly on `127.0.0.1:8000` for subsequent categories.
- **Expected Outcome**: Committed lifecycle state is never double-projected across `partial pull -> 410 snapshot -> deferred replay`, and subsequent offline edits bind to the exact committed revision (`base_version = 1`) and converge cleanly.
- **Evidence Capture (`PASS`)**:
  - Status: **`PASS`**
  - Executed At (`+07:00`): `2026-12-09 09:47`–`09:53` | Proxy Sequence Log (`cat5_proxy_state_1..4.json`): `SEED_AND_DROP_FINALIZE_ACK` (`48` filler + `3` finalize = `51` rows after `C0=(43975,142)`, dropped ACK `503`, auto-armed `HOLD_PAGE_2`) -> `passed_page_1_sync_changes` (`200`, `v2:44075:192`) + `held_page_2_sync_changes` (`503`) -> `sync_watermarks` `(44075,193) < xmin 44080` -> `ALLOW_410_AND_SNAPSHOT_HOLD_PUSH` (`410` -> `200 snapshot` -> `200 catch-up` -> `503 held_deferred_replay_push`) -> pre-replay `cat5_10_plan_scroll_1.xml`/`cat5_12_add_daytrip_preview.xml` (`Rev 1`, `Forecast revision: r1`, `0` double-projection) -> queued `budget.estimate.upsert` + `AddDayTrip` -> `PASSTHROUGH` (`200`/`200`/`200`, `0` 409/422) | `psql` Proof: `plan_revision = 2`, `dt-nikko-1` on `leg-s-tyo`, `initial_target_budget_minor = 91000`, `forecast_revision = 3`, `version = 3`; `/_proxy/cleanup-filler` `deleted = true`, `sync_watermarks` reset to `(0, 0)`.

### Category 6 — Manual Place Entry, Provider Fallback, 100m Duplicates & Wishlist

- **Preconditions**: FastAPI started with `TP_MAP_PROVIDER=none` and `TP_ROUTING_PROVIDER=none` (confirming `FALLBACK_HAVERSINE` routing), then optionally with `TP_MAP_PROVIDER=photon` (zero-key).
- **Procedure**:
  1. Open **Add Place** while offline (and under `503`/`none` degraded banner) -> verify non-blocking manual fallback CTA; create `Phố cổ Hội An` (`15.8771, 108.3287`, `Unverified` private badge) and `京都市` (`35.0116, 135.7681`), verifying verbatim Vietnamese diacritics and Kanji preservation.
  2. Attempt adding **`Pho co Hoi An`** (diacritic-stripped equivalent; backend `compute_name_similarity` = **`1.0000 >= 0.72`**) — or **`Pho Co Hoi An - Central`** (similarity **`0.8500 >= 0.72`**) — at `15.8774, 108.3289` (`39.63m <= 100.0m`) -> verify the `100m` soft-duplicate modal appears offering `Use existing` vs `Create new anyway`. *(Note: a distinct English translation such as `Hoi An Old Town` scores `0.4286 < 0.72` unless seeded as `native_name`/alternate display name, and proximity alone intentionally does not trigger a duplicate warning.)* Also verify a matching name in a different city (`> 100m`) does NOT falsely collide.
  3. Open **Trip Wishlist** on a repeated-city trip (`Tokyo -> Kyoto -> Tokyo`) -> verify leg filtering by `leg_key`, shared city wishlist visibility across both `Tokyo` legs with independent per-leg scheduled status, **Expand Day-Trip search** toggle, priority toggle (`Must-go` / `Backup`), opening-hours note override, and item removal (`TOMBSTONE` after reconnect).
  4. Verify optional live search debounce (`>= 400ms`, `>= 3` chars) and attribution display when `TP_MAP_PROVIDER=photon` (or `geoapify` if local key available).
- **Expected Outcome**: Manual place creation and Wishlist work 100% offline with exact Unicode fidelity, accurate `100m` deduplication, and clean server sync.
- **Evidence Capture (`PASS`)**:
  - Status: **`PASS`**
  - Executed At (`+07:00`): `2026-12-09 09:54`–`10:15` | Captures / `psql` Proof: `cat6_routing_fallback.json` (`FALLBACK_HAVERSINE`, `449.71 km`, `460 min`); `cat6_13_add_place_degraded_none.xml` & `cat6_23_photon_live_search.xml` (degraded banner under `none` and live `photon` `503` + single debounced request); `cat6_24_hoian_dup_modal.xml` (`Phố cổ Hội An` `40 m away` vs `Pho co Hoi An`) & `cat6_18_duplicate_modal.xml` (`Chợ Bến Thành` `40 m away`, `Use existing place` created `0` duplicate place rows); `cat6_22_noncollision_saved.xml` (`>100m` `16.0544, 108.2022` saved without modal); `cat6_03`–`cat6_08d` (`TYO -> KYO -> TYO`, `Shared across legs: leg-s-tyo1, leg-s-tyo2`, `Expand Day-Trip search`, `京都市` Kanji, priority toggle, `09:00-17:00` override, removal tombstone); PG confirmed verbatim UTF-8 `Phố cổ Hội An` (`15.8771, 108.3287`), `京都市` (`35.0116, 135.7681`), `Chợ Bến Thành`.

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
- **Evidence Capture (`PARTIAL / OPEN FINDING` — Persistence Subchecks Passed; `DEFECT-B7B-04` Open)**:
  - Status: **`PASS (Persistence Subchecks) — OPEN FINDING (`DEFECT-B7B-04` [P3])`** *(zero data loss, zero key reprovisioning, zero duplicate writes across force-stop and genuine physical reboot; `DEFECT-B7B-04` [P3] allowed queueing `route.update_meta` on finalized `PLANNING` trip — reconciliation & targeted physical retest required after state-guard fix and APK rebuild)*
  - Executed At (`+07:00`): `2026-12-09 10:03`–`10:14` | `BOOT_COUNT`: **`97 -> 98`** | Captures / `psql` Proof: `cat7_02_after_fg.xml`; PG confirmed `Phố cổ Hội An` & `Toshogu Shrine` (`MUST_GO`) converged cleanly after genuine Airplane Mode `Force stop` + cold physical reboot with `156/156` unique `(actor_id, operation_id)` idempotency records.

### Category 8 — Physical Font Scaling & Accessibility Across All 9 `R1.1` Screens

> [!IMPORTANT]
> **Recorded Accessibility Scope & Font-Scale Distinction**:
> - **TalkBack Out of Scope**: Preserves the product owner's `2026-12-03` decision removing TalkBack from mobile requirements ([android-physical-closure-evidence.md](spikes/android-physical-closure-evidence.md)). Do not run or report TalkBack as a release gate.
> - **OEM Maximum vs. Native Physical `200%`**: Keep **OEM-maximum font-scale acceptance** (for example, Redmi Note 13 Pro+ 5G / Xiaomi HyperOS `font_scale = 1.45` = `145%` Display XXL) strictly distinct from **native physical `200%` (`font_scale = 2.0`) verification**. **Never claim the Redmi (or any device capped `< 2.0`) passed native `200%` based on host mocked `200%` Jest tests or its `145%` OEM maximum.** When testing on a `< 2.0`-capped device, record the exact observed `font_scale` for OEM-max hardware acceptance and keep native physical `200%` explicitly flagged as a carried-forward hardware check on `200%`-capable AOSP/Pixel Android 14–16 hardware.

- **Procedure**:
  1. Set system font scale to `2.0` (`200%`) via Android Settings -> Display / Font size — or to the device's highest selectable OEM maximum if the OS caps `< 2.0` (e.g., Xiaomi HyperOS `1.45` / `145%`) — and record the exact kernel setting:
     ```powershell
     & $ADB -s $SERIAL shell settings get system font_scale
     ```
  2. Trigger a **live** `font_scale` change while the app is open -> confirm `MainActivity.kt` `ReactHost.reload()` refreshes Fabric metrics cleanly with zero crash.
  3. Inspect all **9 `R1.1` screens** (`ExploreRoutesScreen`, `CandidateRouteEditorScreen`, `RouteCompareScreen`, `TripPlanScreen`, `StructurePreviewScreen`, `MaterializationConflictScreen`, `TransitComparatorScreen`, `TripWishlistScreen`, `AddPlaceScreen`) via screenshots and `uiautomator dump`:
     - Verify zero clipped/overlapping text, vertical scrolling reaches every CTA, non-color-only status badges (`Conflict`, `Sync failed`, `Pending sync`, `Synced`, `Incomplete estimate`, `UNSET`, `Needs Review`, `Unverified`), and `>= 48dp` interactive touch-target hit areas.
  4. Restore system `font_scale` to `1.0` after capture.
- **Expected Outcome**: All 9 screens remain legible, scrollable, and interactive with zero clipping or crash on live scale change at the observed physical `font_scale`, with OEM-max vs native physical `200%` disposition reported honestly.
- **Evidence Capture (`PASS` at HyperOS OEM Max `1.45`; Native Physical `200%` Carried-Forward)**:
  - Status: **`PASS (OEM-Max 1.45 Hardware)`** *(Native physical `200%` [`2.0`] strictly carried-forward on `200%`-capable AOSP/Pixel hardware; TalkBack out of scope)*
  - Executed At (`+07:00`): `2026-12-09 10:16`–`10:29` | Observed `font_scale`: **`1.45` (`145%`, HyperOS OEM Max; restored to `1.0` after capture)** | Captures: `cat8_real145_00_trips.xml` through `cat8_real145_09_mat_conflict.xml` (all 9 R1.1 screens + `TripsListScreen` audited at `480dpi`: `0` horizontal overflows, `0` targets `< 48dp` [`144px`], min button height `176px` [`58.7dp`], live `1.0 -> 1.45 -> 1.0` `ReactHost.reload()` zero crash, non-color-only badges confirmed).

### Category 9 — Native Security Checks, Protected-Screen Behavior & Logcat/Disk Secret Audit

- **Procedure**:
  1. **`FLAG_SECURE` & Backup Policy**:
     - Verify Recent Apps switcher renders TravelPartner blanked/black and OS screenshot capture is blocked across R1.1 screens (`TripPlan`, `ExploreRoutes`, `RouteCompare`).
     - Verify `dumpsys package com.travelpartner.mobile` confirms `allowBackup=false`, `dataExtractionRules`, `fullBackupContent`, and zero global `usesCleartextTraffic`.
  2. **Hardware Keystore & Encrypted SQLCipher Disk Audit (`run-as`)**:
     - Inspect app sandbox files via `& $ADB -s $SERIAL shell run-as com.travelpartner.mobile ls -la files/ databases/` -> verify SQLCipher DB header is **not** plaintext `"SQLite format 3"` and grep for synthetic strings (`Japan Autumn Loop`, `Phố cổ Hội An`, `b7-alpha@example.com`, JWT tokens) returns **`0` plaintext matches** on disk.
  3. **Scenario 9A — Remote Session Revocation -> Confirmed `SESSION_REVOKED` Full Local Wipe**:
     - **Important**: Remote revocation is **not** detected instantaneously while the phone is offline; detection occurs when the phone executes an online protected request or sync and receives HTTP `401 SESSION_REVOKED`.
     - From a **separate host session** (`device_id = "host-session-admin"`), sign in as `Alpha`, bootstrap the host session, list owned sessions via **`GET /api/v1/account/sessions`**, identify the **phone's** active session UUID (`is_current == false`, `status == "ACTIVE"`, matching the phone's `device_id`/`device_label`), and revoke it via **`POST /api/v1/account/sessions/{session_id}/revoke`**:
       ```powershell
       $API = "http://127.0.0.1:8000"
       $AUTH = "http://127.0.0.1:8001"
       $PUB_KEY = "local-dev-publishable-key"

       # 1. Authenticate separate host session on dev_supabase_auth_stub.py
       $hostAuth = Invoke-RestMethod -Method Post "$AUTH/auth/v1/token?grant_type=password" `
         -Headers @{ apikey = $PUB_KEY; "Content-Type" = "application/json" } `
         -Body '{"email":"b7-alpha@example.com","password":"B7-Synthetic-Pass-2026!"}'
       $hostHeaders = @{ Authorization = "Bearer $($hostAuth.access_token)"; "Content-Type" = "application/json" }

       # 2. Bootstrap separate host session
       Invoke-RestMethod -Method Post "$API/api/v1/account/bootstrap" -Headers $hostHeaders `
         -Body '{"display_name":"B7 Alpha Tester","preferred_currency":"JPY","home_timezone":"Asia/Tokyo","device_id":"host-session-admin","device_label":"Host Session Admin"}' | Out-Null

       # 3. List sessions and identify the phone's session UUID (is_current -eq $false, status -eq "ACTIVE")
       $sessions = (Invoke-RestMethod -Method Get "$API/api/v1/account/sessions" -Headers $hostHeaders).sessions
       $sessions | Format-Table id, device_id, device_label, status, is_current, last_seen_at
       $PHONE_SESSION_ID = "<COPY_PHONE_SESSION_UUID_FROM_TABLE>"

       # 4. Revoke ONLY the phone's session UUID
       Invoke-RestMethod -Method Post "$API/api/v1/account/sessions/$PHONE_SESSION_ID/revoke" -Headers $hostHeaders
       ```
     - **Trigger detection on the phone**: with the phone online, tap **Sync now** (or open **Account & Sessions**) to issue a protected request -> confirm server responds `401 SESSION_REVOKED`, `SessionManager` immediately locks protected UI, invokes `EncryptedAccountVault.wipeAccount("REMOTE_SESSION_REVOKED")` (full cryptographic wipe of local SQLCipher DB files and Hardware Keystore key material), clears tokens, and transitions to `SignInScreen` (`SIGNED_OUT`) displaying the `REVOKED_SESSION` notice with zero R1.1 Route/Plan/Place PII visible.
     - Verify via `& $ADB -s $SERIAL shell run-as com.travelpartner.mobile ls -la files/ databases/` that zero residual account SQLCipher DB or vault key files remain on disk after the wipe completes.
  4. **Scenario 9B — Expired but Unrevoked Offline Session (`REAUTH_REQUIRED_OFFLINE` -> `LOCKED_REAUTH_REQUIRED` with Encrypted Data Preserved)**:
     - **Account-Identity Continuity Rule**: Restarting `dev_supabase_auth_stub.py` clears all in-memory users, refresh tokens, and its ES256 signing key. **Never** restart the stub mid-scenario or attempt to sign in with the pre-restart `b7-alpha@example.com` user (sign-in will fail with `invalid_credentials`, and re-registering the same email would create a different `user_id`/`account_id`). Execute Scenario 9B cleanly **after** Scenario 9A completes (when the phone is already wiped and on `SignInScreen`):
       1. Stop `dev_supabase_auth_stub.py` in Terminal 2 and start a fresh short-TTL instance (`--access-token-ttl 30`):
          ```powershell
          Push-Location backend
          .\.venv\Scripts\python.exe scripts/dev_supabase_auth_stub.py --host 127.0.0.1 --port 8001 --access-token-ttl 30
          Pop-Location
          ```
          *(FastAPI's `JwksTokenVerifier` auto-refreshes the new ES256 `kid` from `/.well-known/jwks.json`; if you prefer a fresh API process too, restart `travel-partner-api` pointing at `travel_partner_test` before continuing.)*
       2. Register and bootstrap a **fresh disposable account dedicated to Scenario 9B** on this running short-TTL stub — **`b7-alpha-9b@example.com`** / `B7-Synthetic-Pass-2026!` — directly via the phone's **Sign up** screen (which calls `POST /auth/v1/signup` and `POST /api/v1/account/bootstrap`, establishing a clean `account_id`, `session_epoch = 1`, and `ACTIVE` session on `travel_partner_test`). **Keep this exact running short-TTL stub process and `b7-alpha-9b@example.com` account alive untouched through all of 9B-1, 9B-2, and 9B-3.**
     - **9B-1 (Still Offline)**: while signed in as `b7-alpha-9b@example.com`, enable **Airplane Mode**, create a local trip draft on the phone (e.g., `Scenario 9B Offline Draft`), and wait `> 30s` so the phone's `access_token` expires while its backend `account_sessions` row remains **`ACTIVE`** (NOT revoked!). Trigger sync -> confirm protected sync returns `REAUTH_REQUIRED_OFFLINE` (`"Sign in again when back online"` banner) while local encrypted SQLCipher data and the pending draft remain **readable and preserved**.
     - **9B-2 (Online Terminal Refresh Rejection Without Revocation)**: from a separate host PowerShell session signed into the **same** running short-TTL stub as the **same** `b7-alpha-9b@example.com`, invalidate ONLY the phone's refresh token at the GoTrue stub via `POST /auth/v1/logout?scope=others` (leaving the FastAPI `account_sessions` row **`ACTIVE`**, so `POST /api/v1/account/session-status` returns `200 EXPIRED_NOT_REVOKED`!):
       ```powershell
       $AUTH = "http://127.0.0.1:8001"
       $PUB_KEY = "local-dev-publishable-key"
       $host9b = Invoke-RestMethod -Method Post "$AUTH/auth/v1/token?grant_type=password" `
         -Headers @{ apikey = $PUB_KEY; "Content-Type" = "application/json" } `
         -Body '{"email":"b7-alpha-9b@example.com","password":"B7-Synthetic-Pass-2026!"}'
       Invoke-RestMethod -Method Post "$AUTH/auth/v1/logout?scope=others" `
         -Headers @{ apikey = $PUB_KEY; Authorization = "Bearer $($host9b.access_token)" }
       ```
       Re-enable connectivity on the phone and tap **Sync now** -> confirm `SessionManager` writes `auth_lock_marker.json`, deletes `refresh_token`, closes SQLCipher, and transitions `ProtectedRouteGate` to **`LOCKED_REAUTH_REQUIRED` (`LockedReauthScreen`)** with **zero cached PII visible on screen**, while `run-as` confirms the encrypted SQLCipher DB file remains **preserved on disk** (NOT wiped).
     - **9B-3 (Owner Re-Sign-In Unlock)**: on `LockedReauthScreen`, sign back in as the **same** `b7-alpha-9b@example.com` / `B7-Synthetic-Pass-2026!` against that **same** running short-TTL stub (matching the exact `account_id` and `session_epoch = 1`) -> confirm `UNLOCKED_PRESERVED_DRAFTS` unlocks the preserved SQLCipher DB and the pending offline draft (`Scenario 9B Offline Draft`) syncs cleanly.
     - *(Restore `dev_supabase_auth_stub.py` to default TTL afterward if continuing additional runs.)*
  5. **Zero-Leak `logcat` & Server Log Audit**:
     - Dump app-scoped logcat (`adb -s $SERIAL logcat -d --uid=<APP_UID> > .local\r1-1-b7-e2e\b7-app-logcat.txt`) and scan BOTH `b7-app-logcat.txt` and `.local\r1-1-b7-e2e\fastapi-b7.jsonl` for `Bearer `, `eyJ`, `B7-Synthetic-Pass-2026!`, `b7-alpha@example.com`, `b7-alpha-9b@example.com`, `Phố cổ Hội An`, and raw SQL/DSN strings -> must return **`0` matches**.
- **Expected Outcome**: `FLAG_SECURE` active, `allowBackup=false`, encrypted SQLCipher at rest, Scenario 9A confirmed `SESSION_REVOKED` executes full local data/key wipe upon online protected request/sync, Scenario 9B expired unrevoked offline session preserves readable offline drafts and locks cleanly (`LOCKED_REAUTH_REQUIRED`) preserving encrypted disk data across terminal refresh rejection until owner re-authentication, and `0` log/disk leaks.
- **Evidence Capture (`PASS`)**:
  - Status: **`PASS`**
  - Executed At (`+07:00`): `2026-12-09 10:15`–`10:36` | `9A` Wipe / `9B` Lock-Preserve Verified: `FLAG_SECURE` (`SECURE` flag active, OS screenshot blocked, Recent Apps blanked); manifest `allowBackup=false`, `dataExtractionRules`, `fullBackupContent`, `networkSecurityConfig`, `0` global `usesCleartextTraffic`; SQLCipher header `ed6e2895...` (`0` plaintext hits); **9A** (`cat9a_01_after_revoked_wipe.xml`, `cat9a_post_wipe_files.txt`: `401 SESSION_REVOKED`, `Session ended remotely`, `0` residual `tp_acct_*.db*` on disk); **9B** (`cat9b_05`/`cat9b_06`/`cat9b_09`: `--access-token-ttl 30`, `REAUTH_REQUIRED_OFFLINE` -> `logout?scope=others` `204` + `ACTIVE` session -> `POST /api/v1/account/session-status` `200` -> `LockedReauthScreen` `0` PII visible + `tp_acct_c61493007f1d1b2d.db` `217,088` bytes preserved + `auth_lock_marker.json` `164` bytes -> owner unlock synced `Scenario 9B Offline Draft` to PG) | `logcat` lines / leaks: **`3,318 / 0`** (`b7-app-logcat.txt`) | Server log lines / leaks: **`374 / 0`** (`fastapi-b7.jsonl`).

---

## 5. Prototype-Retirement Checklist (Execute ONLY After `B7-B` Physical Acceptance)

> [!IMPORTANT]
> **Retirement Completed (`2026-12-09`, `R1.1` Closure Batch)**: Authorized after review of the `d468b1a` physical Android retest (`3022f81`, zero functional blockers). All 23 remaining `ROUTE-01`/`TIME-01` prototype tests (including the 500-plan randomized property suite and all booking-decision, boundary-reattachment, and competing-reuse branches) were migrated verbatim into `backend/tests/unit/test_r1_1_route_domain.py` and `backend/tests/unit/test_r1_1_time_domain.py`, both `spike_route_time_01/` directories were deleted with zero remaining code/CI references, and post-retirement verification passed (`381` backend tests: `326` fast + `55` PostgreSQL 17 integration, `164` mobile tests, identical `d468b1a` Hermes bundle). `spike_money_01`, backend `spike_offsec_doc_00`, and `spike_job_01` remain intact through their respective `R1.3` / `R1.2` gates.

> **Historical pre-retirement checklist (§§5.1–5.2):** The directory inventory, counts and “Not yet duplicated” / “MUST migrate” actions below describe the state before retirement, not current work. Both route/time spike directories were retired at `b106dfb`, full property/booking branches were restored at `cd5eb36`, and R1.1 was accepted locally at `93fdc28`. Current coverage is 24 route + 11 time tests; see [evidence §§6.6–6.7](r1-1-explore-and-plan-evidence.md). Money/Vault prototypes remain active through R1.3; JOB-01 remains until the B0 production assertion map and required checks supersede it. This label resolves the nonblocking historical-checklist P3.

### 5.1. Historical Retention Policy Across Pre-Retirement Spike Directories

| Spike Directory | Files | Disposition | Gate |
| --- | --- | --- | --- |
| `backend/tests/unit/spike_route_time_01/` | `__init__.py`, `route_prototype.py`, `time_prototype.py`, `conformance_vectors_v1.json`, `test_route_01.py` (`22` tests), `test_time_01.py` (`10` tests) | **Retire ONLY after `B7-B` physical acceptance** (after verifying/migrating the 4 delta tests in §5.2 below) | `R1.1-B7-B` Sign-Off |
| `apps/mobile/tests/spike_route_time_01/` | `routeTimePreview.ts`, `routeTimeConformance.test.ts` (`4` tests) | **Retire ONLY after `B7-B` physical acceptance** | `R1.1-B7-B` Sign-Off |
| `backend/tests/unit/spike_money_01/` & `apps/mobile/tests/spike_money_01/` | `money_prototype.py`, `money_conformance_vectors_v1.json`, `test_money_01.py`, `moneyEngine.ts`, `moneyConformance.test.ts` | **KEEP** — `Expense`/`Refund` ledger persistence & UI ship in `R1.3` | `R1.3` Closure |
| `backend/tests/unit/spike_offsec_doc_00/` | `doc00_prototype.py`, `test_offsec_doc_00.py` | **KEEP** — Backend Vault upload/streaming/revocation ships in `R1.3` (`DOC-01`) | `R1.3` Closure |

### 5.2. Historical Pre-Retirement `spike_route_time_01` Coverage Mapping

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
