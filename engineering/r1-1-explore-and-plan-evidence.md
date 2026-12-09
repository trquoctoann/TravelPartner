# `R1.1 Explore & Plan` — Verification Evidence Report

| Attribute | Value |
| --- | --- |
| Overall Status | **R1.1-B6 accepted; B7 device-independent work completed or partially completed as evidenced; physical Android verification and final R1.1 sign-off pending.** |
| Implementation Plan | [R1.1 Explore & Plan Implementation Plan (`v1.3`)](r1-1-explore-and-plan-implementation-plan.md) |
| Sync Wire Contract | [Sync Protocol `v2` Contract](sync-v2-contract.md) |
| Map / Geocoding / Routing ADR | [ADR-008 (`v1.2`, Accepted for `R1.1` List-First; Interactive Native Map Deferred)](adr/008-map-geocoding-routing-and-fallback.md) |
| Physical Continuation Runbook | [R1.1-B7 Physical Android Verification & Prototype Retirement Runbook](r1-1-b7-runbook.md) |
| Accepted `R1.0` Predecessor | `ab72091` ([R1.0 Verification Evidence](r1-0-walking-skeleton-evidence.md)) |
| Locally Accepted `R1.1-B6` Commit | `a74e39f` (`2026-12-08T16:42:15+07:00`) |
| `R1.1-B7-A` APK Build Baseline Commit *(Historical)* | `00c8dd4` (`2026-12-08T16:59:11+07:00`, narrowly scoped `--output-dir` build-script support; zero diff in `apps/mobile/app/`, `apps/mobile/src/`, `apps/mobile/plugins/`, `backend/src/`, or `contracts/`) |
| Current `B7-B` APK Build Baseline Commit | **`0209fee`** (`2026-12-09T08:21:37`–`08:29:36+07:00`, rebuilt cleanly after `11e6c35` standalone `HARD_BOOKING` removal `NeedsReviewEntry` fix in Python & TypeScript and `0209fee` fixture-helper API-to-DB binding guard; see §3.7) |
| Schema Revision (`schema_manifest.json`) | `20261209_0007` (Migrations `0001`–`0007`) |
| `B7-A` Execution Window | `2026-12-08 16:52–17:06 +07:00` (Windows `win32` host, CPython `3.14.3`, PostgreSQL `17.11` / PostGIS `3.5`, Node/pnpm, JDK `17.0.12`, Android SDK `D:\Android\Sdk`) |
| Physical Android Verification (`B7-B`) | **`PENDING_DEVICE`** (0 physical Android devices attached at `2026-12-08T16:57:23+07:00`; APK compilation does **not** establish physical-device acceptance) |

---

## 1. Verified `R1.1` Milestone & Commit Ledger (`ab72091..00c8dd4`)

Each batch below reflects its reviewed acceptance state. **Never infer acceptance from code existence or commit messages alone**; historical locally accepted batch evidence is kept strictly distinct from newly executed `B7-A` checks in §2 and §3.

| Batch | Accepted / Executed Commit | Scope Delivered | Status |
| --- | --- | --- | --- |
| **`R1.1-B0`** | `34efbf6` *(after `605a8c8`, `6a1914a`)* | `R1.0` closure baseline, `MAP-01` discovery ([map-01-evidence.md](spikes/map-01-evidence.md)), `ADR-008` draft, `R1.1` implementation plan | **Accepted Locally (Historical)** |
| **`R1.1-B1`** | `5df64c2` *(after `0f644aa`, `636bc13`, `9074ac7`, `3161d7c`)* | Pure-domain promotion of `ROUTE-01`, `TIME-01`, `MONEY-01` into `backend/src/.../domain/` and Hermes-safe `apps/mobile/src/domain/` + shared `contracts/conformance/` fixtures | **Accepted Locally (Historical)** |
| **`R1.1-B2`** | `668e43c` *(after `6de0516`, `a7f71c9`, `22e586b`, `265284a`)* | Sync `v2` contract ([sync-v2-contract.md](sync-v2-contract.md)), Migration `20261207_0005`, backend Explore/Compare/Finalize/Known-Route/Return-to-Exploring/Budget baseline & forecast | **Accepted Locally (Historical)** |
| **`R1.1-B3`** | `53be68e` *(after `bf18abb`, `3855460`, `2d80db4`, `81781ca`)* | Migration `20261208_0006` (`materialized_events_json`), backend two-phase `PreviewStructureChange -> ApplyStructureChange` (`CandidateRoute` & `TripPlan`), `TIME-01` date materialization, `409 REPREVIEW_REQUIRED` | **Accepted Locally (Historical)** |
| **`R1.1-B4`** | `f052a57` *(after `abba32c`)* | Migration `20261209_0007` (`places` EWKB/GiST, `trip_wishlist_items`, `map_provider_cache`), 100m PostGIS Vietnamese-insensitive dedup, `ADR-008` provider adapters (`Geoapify`, `Photon`, `Nominatim`, `ORS`, `Haversine`, `Disabled`) | **Accepted Locally (Historical)** |
| **`R1.1-B5`** | `ed70ed8` *(after `5485039`, `f5b8433`)* | Mobile SQLCipher `v1 -> v2` non-destructive migration, `SyncCoordinator` `v2`, paginated origin reconciliation, `410` snapshot recovery, offline structural preview/repreview | **Accepted Locally (Historical)** |
| **`R1.1-B6`** | `a74e39f` *(after `05758ca`, `0d2788f`, `df04f6e`, `d14bbbe`, `666fa10`)* | Native list-first Explore, Route Editor, Compare, Plan, Structure Preview, Materialization Conflict, Transit Comparator, Wishlist, and Add Place screens with canonical backend payloads and committed-lifecycle snapshot recovery | **Accepted Locally (Historical)** |
| **`R1.1-B7-A`** | `00c8dd4` *(+ `11e6c35`, `0209fee` pre-physical fixes & APK rebuild)* | `ADR-008` `v1.2` native map deferral decision, fresh backend + real Postgres 17 + mobile + Hermes + Android debug/standalone-offline APK verification, executable Category 5 proxy & `B7-B` fixture tooling, standalone `HARD_BOOKING` removal review-entry fix, and `B7-B` physical runbook & prototype-retirement checklist | **Device-Independent Completed (Evidenced Below)** |
| **`R1.1-B7-B`** | *Pending* | Physical Android verification across all 9 categories ([r1-1-b7-runbook.md](r1-1-b7-runbook.md)), optional live provider smoke, and `spike_route_time_01` retirement | **`PENDING_DEVICE`** |

---

## 2. Historical Locally Accepted Review Evidence (Prior to `B7-A`)

The results below are **historical evidence** from prior batch acceptance reviews and are explicitly separated from freshly executed `B7-A` runs in §3:

- **`R1.1-B5` Local Acceptance (`ed70ed8`)**: `139` mobile tests across `17` suites, TypeScript, generated contracts, Android Hermes export, repository hygiene, diff checks, `10` architecture/operational tests, and targeted SQLite probes for snapshot rollback, replay ordering, and genuine cross-device conflict preservation.
- **`R1.1-B6` Local Acceptance (`a74e39f`)**: `156` mobile tests across `19` suites, TypeScript, generated-contract checks, Android Hermes export, repository hygiene, diff checks, and `10` architecture/operational tests. Physical Android end-to-end verification and final `R1.1` sign-off remained deferred to `R1.1-B7`.

---

## 3. Freshly Executed `R1.1-B7-A` Device-Independent Verification (`2026-12-08`)

### 3.1. Backend Static, Unit, API, OpenAPI, Architecture & Operational Checks (`a74e39f`)

Target environment: Windows `win32` host (`D:\Project\TravelPartner\backend`), locked CPython `3.14.3` (standard GIL enabled).

| Check | Execution Window (`+07:00`) | Command (from `backend/`) | Result |
| --- | --- | --- | --- |
| Python runtime & GIL check | `16:52:34` | `python -c "import sys; assert sys.version_info[:2] == (3, 14); assert sys._is_gil_enabled() is True"` | **PASS** (`3.14.3`, standard GIL) |
| Ruff lint | `16:52:34` | `ruff check src tests scripts migrations` | **PASS** (`All checks passed!`) |
| Ruff format | `16:52:34` | `ruff format --check src tests scripts migrations` | **PASS** (`225 files already formatted`) |
| Strict `mypy` (Linux target) | `16:52:34`–`16:52:50` | `mypy --platform linux src tests scripts` | **PASS** (`0` issues across `217` source files) |
| Strict `mypy` (Windows target) | `16:52:50`–`16:53:07` | `mypy --platform win32 src tests scripts` | **PASS** (`0` issues across `217` source files) |
| OpenAPI drift check | `16:53:07`–`16:53:10` | `python scripts/export_openapi.py --check` | **PASS** (`contracts/openapi.json` up to date) |
| Fast unit/API/architecture/ops suite | `16:53:10`–`16:53:48` | `pytest -m "not integration" -q` | **PASS** (**`295 passed`**, `43 deselected` in `36.66s`) |
| Architecture & operational handoff | `16:53:48`–`16:53:50` | `pytest tests/architecture tests/unit/test_operational_handoff.py -v` | **PASS** (**`10 passed`** in `1.33s`) |

### 3.2. Real PostgreSQL 17 / PostGIS 3.5 Integration Suite (`a74e39f`, Isolated `travel_partner_test`)

Target environment: Local Docker `travel-partner-postgres` (`postgis/postgis:17-3.5-alpine` — PostgreSQL `17.11` / PostGIS `3.5 USE_GEOS=1 USE_PROJ=1 USE_STATS=1`), strictly targeting isolated `travel_partner_test` via `tp_app` and `tp_migrator`.

- **Initial container state (`16:54:23+07:00`)**:
  - `travel-partner-postgres`: `Exited (0) 6 hours ago`
  - `redis`: `Exited (0) 5 days ago` *(untouched throughout)*
- **BEFORE inspection (`16:54:32+07:00`, after `docker compose up -d --wait postgres`)**:
  - `travel_partner` (development DB — MUST remain untouched): `alembic_version = 20261009_0001`, tables = `alembic_version` only (`n_live_tup = 0`; PostGIS `spatial_ref_sys` untouched).
  - `travel_partner_test` (isolated test DB): `alembic_version = 20261209_0007`, `30` tables (`accounts` through `trips`).
- **Execution (`16:54:33`–`16:55:58+07:00`)**:
  - Command: `pytest -m integration -v --tb=short` (from `backend/`, targeting `travel_partner_test`).
  - Result: **PASS** — **`43 passed, 295 deselected` in `83.34s`**, covering `0003`–`0007` 2x migration reversibility and zero Alembic metadata drift, `tp_app` acyclic RLS isolation & privilege denials, PostGIS `ST_DWithin(100m)` & Vietnamese diacritic-insensitive deduplication, `xid8` sync `v1`/`v2` concurrency & `410` cursor guard, two-phase `409 REPREVIEW_REQUIRED` & `TIME-01` persistence, idempotency races, append-only audit, readiness checks, and real 2-OS-process worker crash/lease recovery.
  - **Combined Backend Total**: **`338 passed` (`295` fast + `43` real PostgreSQL 17 integration)**.
- **AFTER inspection & resource restoration (`16:55:58`–`16:55:59+07:00`)**:
  - `travel_partner` (development DB): `alembic_version = 20261009_0001`, tables = `alembic_version` only (`n_live_tup = 0`) — **confirmed 100% untouched**.
  - `travel_partner_test` (isolated test DB): `alembic_version = 20261209_0007`.
  - Container restored via `docker compose -f docker-compose.yml stop postgres`: final `docker ps -a` confirmed `travel-partner-postgres` back in `Exited (0)` state (`redis` untouched in `Exited (0)`).

### 3.3. Mobile TypeScript, Contracts, Jest Suites, Hermes Bundle & Repo Hygiene

Target environment: Windows `win32` host (`apps/mobile`, `pnpm@9.15.4`, Expo `52.0.49`, React `18.3.1`, React Native `0.76.9`).

| Check | Commit | Execution Window (`+07:00`) | Command (repo root) | Result |
| --- | --- | --- | --- | --- |
| Expo config validation | `a74e39f` | `16:56:12`–`16:56:14` | `corepack pnpm --dir apps/mobile exec expo config --json > $null` | **PASS** (`EXIT=0`) |
| TypeScript check | `a74e39f` | `16:56:14`–`16:56:21` | `corepack pnpm --dir apps/mobile run typecheck` | **PASS** (`tsc --noEmit`, `0` errors) |
| Generated TS OpenAPI drift | `a74e39f` | `16:56:21`–`16:56:23` | `corepack pnpm --dir apps/mobile run check:api-drift` | **PASS** (`contracts/generated/openapi.d.ts` up to date) |
| Expo dependency check | `a74e39f` | `16:56:23`–`16:56:25` | `corepack pnpm --dir apps/mobile run check:expo-deps` | **PASS** (`Dependencies are up to date`) |
| Mobile Jest suite (baseline `a74e39f`) | `a74e39f` | `16:56:25`–`16:56:52` | `corepack pnpm --dir apps/mobile run test` | **PASS** (**`19 suites / 156 tests`**, `25.362s`, incl. UI flows, SQLite sync `v2` recovery, and mocked `200%` layout tests on `360dp`/`407dp`) |
| Android Hermes bundle export (`a74e39f`) | `a74e39f` | `16:56:52`–`16:57:02` | `corepack pnpm --dir apps/mobile run check:bundle:android` | **PASS** (`1266 modules`, `entry-4cf4a097299745b2aae570864d12f9b5.hbc`, `4,623,657` bytes) |
| Tracked `docs/` & `.local/` guard | `a74e39f` | `16:57:02` | `git ls-files docs .local` | **PASS** (`<empty>`) |
| Repo hygiene guard | `a74e39f` | `16:57:02`–`16:57:03` | `python backend/scripts/check_repo_hygiene.py` | **PASS** (`Repository hygiene guard passed.`) |
| Git whitespace / conflict check | `a74e39f` | `16:57:03` | `git diff --check` | **PASS** (`EXIT=0`) |
| Mobile verification after APK build-script `--output-dir` addition | `00c8dd4` | `16:58:06`–`16:58:52` | `typecheck`, `test`, `check:bundle:android`, `check_repo_hygiene.py` | **PASS** (**`19 suites / 157 tests`**, `24.318s`; byte-identical Hermes bundle `entry-4cf4a097299745b2aae570864d12f9b5.hbc`, `4,623,657` bytes; hygiene passed) |

### 3.4. Production Android Debug APK Builds (`00c8dd4`, Local Toolchain)

> [!WARNING]
> **APK compilation and static inspection (`aapt2` / `jar` / DEX) are device-independent checks only.** They do **not** establish physical-device runtime acceptance, Hardware Keystore persistence across reboot, native `FLAG_SECURE` rendering, or physical font-scale readability — all of which remain **`PENDING_DEVICE`** in §6.

Target environment: Windows `win32` host, `D:\Android\Sdk` (`aapt2` `build-tools/35.0.0`), `JDK 17.0.12` (`C:\Program Files\Java\jdk-17`), Gradle `8.10.2`, ABI `arm64-v8a`, `EXPO_PUBLIC_ENVIRONMENT=local`. Both builds executed on clean committed `00c8dd4d09c85924a883c81c2caf80dff5f20fc1` (`tracked_worktree_clean: true`), preserving `.local/r1-0-b6-apk/` untouched and cleaning up ephemeral `apps/mobile/android/` afterward (`exists: False`).

| Artifact (gitignored `.local/r1-1-b7-apk/`) | Build Mode | Execution Window (`+07:00`) | Size (bytes) | SHA-256 | Automated Prebuild & APK Assertions |
| --- | --- | --- | --- | --- | --- |
| `app-debug.apk` | `standard_dev_debug_apk` | `16:59:27`–`17:02:19` | `56,969,291` | `a7ab31a29cd57ffc359c9594e74f5a2aa838970de4e8b3077be4c512ab2d6eb4` | **PASS** (`21/21` prebuild checks, `18/18` APK checks, `21` DEX files, `lib/arm64-v8a/libexpo-sqlite.so`, `lib/arm64-v8a/libcrypto.so`, `TravelPartnerCryptoModule`, `allowBackup=false`, `FLAG_SECURE`, `ReactHost.reload` on fontScale) |
| `app-debug-standalone-offline.apk` | `standalone_offline_debug_apk` | `17:02:20`–`17:05:44` | `59,084,594` | `f7666bd4b17057fcb020e9d99ee512763c1460d1aec189be1feaf32649da5c99` | **PASS** (`21/21` prebuild checks, `19/19` APK checks including `has_embedded_js_bundle: true`, `21` DEX files, zero `ClosureCryptoModule` spike symbols) |

### 3.5. Executable Category 5 Fault-Injection Proxy Local-Stack Validation (`2026-12-08`)

To close the `R1.1-B7-B` Category 5 tooling gap without requiring an operator to implement custom proxy code, `backend/scripts/b7_fault_proxy.py` provides a reusable, loopback-only fault-injection proxy (`PASSTHROUGH`, `SEED_AND_DROP_FINALIZE_ACK`, `HOLD_PAGE_2`, `ALLOW_410_AND_SNAPSHOT_HOLD_PUSH`) with live phase-file / `POST /_proxy/phase` switching, `GET /_proxy/state` observability (zero tokens/PII), and `POST /_proxy/cleanup-filler` cleanup as documented in [r1-1-b7-runbook.md](./r1-1-b7-runbook.md).

- **Unit validation (`2026-12-08T19:00+07:00`)**: `pytest tests/unit/test_b7_fault_proxy.py -v` — **PASS (`2 passed`)**, covering loopback host enforcement, automatic `HOLD_PAGE_2` pull/push barrier arming on finalize ACK drop (blocking pre-intervention client retries), phase transitions, `503` fault injection, and zero-token state sanitization.
- **Local-stack integration validation (`2026-12-08T19:01:35`–`19:04:20+07:00`)**: `pytest -m integration tests/integration/test_b7_fault_proxy_db.py -v` (also verified inside the full `52 passed` PostgreSQL 17 integration run on isolated `travel_partner_test`) — **PASS (`1 passed`)**, proving all four proxy phases against live FastAPI + ES256 JWKS + PostgreSQL 17: automatic 48-row filler seeding + `trip.finalize_route` upstream commit + `503` lost-ACK drop + immediate automatic `HOLD_PAGE_2` barrier arming (blocking early push retries and Page 2 pulls even before manual phase switch), exact `limit=50` Page 1 split at `trip_plan` revision `1`, `sync_watermarks` advance -> `410 SYNC_CURSOR_EXPIRED` -> `/api/v1/sync/snapshot` -> held replay `503`, `PASSTHROUGH` idempotent replay (`replayed=true`) + dependent `budget.estimate.upsert` at `v1 -> v2`, `/_proxy/cleanup-filler` deletion, and `TP_ROUTING_PROVIDER=none` `FALLBACK_HAVERSINE` behavior.
- Physical Android client execution against this proxy remains **`PENDING_DEVICE`** (Category 5 in §6).

### 3.6. Reproducible `B7-B` Fixture-Helper Validation & Pre-Session Readiness (`2026-12-08`)

To make `R1.1-B7-B` Categories 3, 4, and 9 executable end-to-end from documented prerequisites without manual DB edits or unverified fixtures, `backend/scripts/b7_fixtures.py` provides a fail-closed loopback helper (`seed`, `inspect`, `compete`, `cleanup`) strictly targeting isolated local `travel_partner_test` at schema `20261209_0007` using disposable account `b7-alpha@example.com` bootstrapped through `backend/scripts/dev_supabase_auth_stub.py` ([r1-1-b7-runbook.md](./r1-1-b7-runbook.md) §3).

- **Build-Drift & APK Reuse Verification (`2026-12-08`)**:
  - `git diff --name-only a74e39f..HEAD -- backend/src backend/migrations apps/mobile/src apps/mobile/app apps/mobile/plugins apps/mobile/app.json apps/mobile/package.json contracts` returned empty (`0` production/contract/mobile changes since `a74e39f` and `00c8dd4`).
  - Host APK SHA-256 verification on `.local/r1-1-b7-apk/` matched `00c8dd4` byte-for-byte:
    - `app-debug-standalone-offline.apk` (`59,084,594` bytes): `f7666bd4b17057fcb020e9d99ee512763c1460d1aec189be1feaf32649da5c99`
    - `app-debug.apk` (`56,969,291` bytes): `a7ab31a29cd57ffc359c9594e74f5a2aa838970de4e8b3077be4c512ab2d6eb4`
- **Targeted Fixture Integration Run (`2026-12-08T20:09:45`–`20:09:57+07:00`)**: `pytest -m integration tests/integration/test_b7_fixtures_db.py -v --tb=short` — **PASS (`1 passed in 11.42s`)**, exercising real PostgreSQL `17.11`, real FastAPI `create_app`, and real `dev_supabase_auth_stub.py`: repeatable `seed` (x2), authenticated `/api/v1/sync/changes?protocol_version=2` and JCS-verified `/api/v1/sync/snapshot?protocol_version=2` visibility of seeded `bookings`, `schedule_items`, and `materialized_events`, Category 3A re-finalization HardBooking decisions (`422` missing/cancel -> `200` `KEEP_IN_NEEDS_REVIEW`), Category 3B shifted-leg `MoveTripLeg` standalone `HARD_BOOKING` item decisions (`422 HARD_BOOKING_REATTACH_INVALID` -> `200` `MOVE_TO_NEEDS_REVIEW`), Category 4 DST spring-forward gap (`2026-03-08 02:30` `NONEXISTENT_LOCAL_TIME`) & fall-back fold (`2026-11-01 01:30` `AMBIGUOUS_LOCAL_TIME`), `compete` + genuine `409 REPREVIEW_REQUIRED` and Re-apply convergence on **both** Category 4 trips, and scoped soft + `--hard-delete` `cleanup` preserving unrelated trips on both the same account and a second account.
- **Static, Unit, Architecture, OpenAPI & Hygiene Checks (`2026-12-08T20:13:06`–`20:14:13+07:00`)**: `ruff check` (`All checks passed!`), `ruff format --check` (`235 files already formatted`), `mypy --platform linux` & `--platform win32` (`0` issues across `227` source files), `export_openapi.py --check` (up to date), `pytest -m "not integration" -q` (**`329 passed`**, `53 deselected` in `34.11s`), `tests/architecture` + `test_operational_handoff.py` + `test_b7_fault_proxy.py` + `test_b7_fixtures.py` (**`44 passed`** in `1.95s`, including `32` fixture safety-guard unit tests), `check_repo_hygiene.py` passed, `git ls-files docs .local` empty, `git diff --check` clean.
- **Full PostgreSQL 17 Regression (`2026-12-08T20:10:25`–`20:12:28+07:00`)**: `pytest -m integration -v --tb=short` — **PASS (`53 passed, 329 deselected in 121.36s`)**. BEFORE (`20:07:04+07:00`) and AFTER (`20:12:28+07:00`) checks confirmed `travel_partner` dev DB stayed untouched at `20261009_0001` (`alembic_version`, `spatial_ref_sys`), `travel_partner_test` stayed at `20261209_0007` (`31` tables, `0` remaining trips, `tp_app` + `tp_migrator`), and `travel-partner-postgres` was restored to `Exited (0)` at `20:12:30+07:00` (`redis` untouched in `Exited (0)`).
- **Baseline Production Defect Observed During Preparation (Historical Note on `28be72d` / `00c8dd4` — Resolved in §3.7 at `11e6c35` / `0209fee`)**:
  - On `RemoveTripLeg` (removed leg or reassigned day-trip) and `RemoveDayTrip`, `backend/src/travel_partner/modules/itinerary/domain/structure.py` (`L2232`–`L2244`, `L2308`–`L2311`) and the TS mirror `apps/mobile/src/domain/route/index.ts` (`L3525`–`L3543`, `L3602`–`L3606`) properly enforce the Owner's explicit `MOVE_TO_NEEDS_REVIEW` decision and set standalone `HARD_BOOKING` `schedule_items.status = "NEEDS_REVIEW"`, **but omit appending a `NeedsReviewEntry` (`source_kind = "SCHEDULE_ITEM"`) row to `plan.needs_review`** (unlike shifted-leg `MoveTripLeg` at `structure.py:2543-2556` and re-finalization at `finalization.py:787-796`, both of which emit `NeedsReviewEntry` rows). Production code was intentionally left untouched during the `2026-12-08` preparation pass to preserve `00c8dd4`; following review authorization, this defect was fixed in both Python and TypeScript at `11e6c35` and both APKs were rebuilt at `0209fee` (§3.7).
- Physical Android client verification across Categories 1–9 remains **`PENDING_DEVICE`** (§6).

### 3.7. Pre-Physical Remediation (`11e6c35`, `0209fee`) & Rebuilt Android APK Baseline (`2026-12-08` / `2026-12-09`)

Following review of `f9adf73` / `79f4d2b`, three preparation items were resolved and re-verified end-to-end before physical device testing:
1. **Standalone `HARD_BOOKING` Removal Review Entries (`11e6c35`)**: Fixed both `backend/src/travel_partner/modules/itinerary/domain/structure.py` and `apps/mobile/src/domain/route/index.ts` so `RemoveTripLeg` (removed leg, removed orphaned day-trip, or reassigned orphaned day-trip) and `RemoveDayTrip` emit deduplicated `NeedsReviewEntry` rows (`entry_id = "nr-hb-item-<item_id>"`, `source_kind = "SCHEDULE_ITEM"`, `reason = "STRUCTURAL_ROUTE_CHANGE"`, `resolution_status = "OPEN"`), with regression coverage across Python unit, real PostgreSQL 17 integration (including idempotent replay), TypeScript domain conformance, and mobile SQLite offline apply + lost-ACK replay convergence.
2. **Fixture-Helper API-to-Verified-DB Binding Guard (`0209fee`)**: Added `verify_api_bound_to_verified_database` to `backend/scripts/b7_fixtures.py` across all four subcommands (`seed`, `inspect`, `compete`, `cleanup`), sending strictly read-only `GET /health/ready` and `GET /api/v1/account` against an ephemeral probe inserted directly into verified `travel_partner_test` and always deleted in `finally`, aborting with zero API mutations if the loopback API points to another database (verified in both unit tests and real PostgreSQL 17 integration tests).
3. **Scenario 9B Identity Continuity**: Updated [r1-1-b7-runbook.md](./r1-1-b7-runbook.md) Scenario 9B to register and bootstrap a fresh disposable account (`b7-alpha-9b@example.com`) after starting the short-TTL stub (`--access-token-ttl 30`) and keep that exact account and running stub process untouched through draft creation, offline expiry (`9B-1`), host `POST /auth/v1/logout?scope=others` lock (`9B-2`), and owner unlock (`9B-3`).

**Fresh Validation Results (`11e6c35` / `0209fee`)**:

| Check | Execution Window (`+07:00`) | Target / Scope | Result |
| --- | --- | --- | --- |
| Backend static & OpenAPI | `2026-12-08 20:47`–`20:48` & `2026-12-09 08:20`–`08:21` | `ruff check .`, `ruff format --check .` (`235` files), `mypy --platform linux` & `--platform win32` (`src tests scripts`, `227` files), `export_openapi.py --check`, `check_repo_hygiene.py`, `git diff --check` | **PASS** (`0` issues) |
| Backend fast unit/API/arch/ops suite | `2026-12-08 20:48` (`37.11s`) | `pytest -m "not integration" -q` (incl. `37` unit tests in `test_b7_fixtures.py` & `15` route/structure tests) | **PASS** (**`335 passed`**, `55` integration deselected) |
| Mobile TypeScript, OpenAPI drift, Expo deps, Jest & Hermes bundle | `2026-12-08 20:48`–`20:50` (`69s`) | `typecheck`, `check:api-drift`, `check:expo-deps`, `test`, `check:bundle:android` | **PASS** (**`19 suites / 159 tests`** in `26.919s`; Hermes bundle `entry-b1a0abfb565986a052bf93beeaf257ba.hbc`, `4,625,204` bytes, `1266` modules) |
| Full Real PostgreSQL 17 integration suite | `2026-12-09 08:17:47`–`08:20:11` (`140.07s`) | `pytest -m integration -v --tb=short` on isolated `travel_partner_test` (incl. new `RemoveDayTrip`/`RemoveTripLeg` standalone HardBooking replay test and real PG17 mismatched-API zero-mutation test) | **PASS** (**`55 passed`**, `335` deselected; combined backend total **`390 passed`**) |
| Database & Docker safety restoration | `2026-12-09 08:17:47` (BEFORE) & `08:20:11` (AFTER) | `travel_partner` dev DB & `travel_partner_test` + Docker `travel-partner-postgres` | **PASS** (`travel_partner` untouched at `20261009_0001`; `travel_partner_test` at `20261209_0007` with `0` accounts/sessions/trips & `0` spike roles; `travel-partner-postgres` stopped to `Exited (0)`) |

**Rebuilt Production Android Debug APKs (`0209fee197e8acb66297bc19c8ad21710811e36c`, `tracked_worktree_clean: true`, `arm64-v8a`)**:

| Artifact (gitignored `.local/r1-1-b7-apk/`) | Build Mode | Execution Window (`+07:00`) | Size (bytes) | SHA-256 | Automated Prebuild & APK Assertions |
| --- | --- | --- | --- | --- | --- |
| `app-debug.apk` | `standard_dev_debug_apk` | `2026-12-09 08:21:37`–`08:25:06` | `56,969,291` | `c896f9fb119ba82714a725a94e017a6384d0b3b8655df0e53ecd18519d39dd94` | **PASS** (`21/21` prebuild checks, `18/18` APK checks, `21` DEX files, ephemeral `apps/mobile/android/` cleaned) |
| `app-debug-standalone-offline.apk` | `standalone_offline_debug_apk` | `2026-12-09 08:25:07`–`08:29:35` | `59,084,962` | `98cb3314ad73c48b317ecc85021759630fbb31086f0a2fbed8d486521cce3024` | **PASS** (`21/21` prebuild checks, `19/19` APK checks including `has_embedded_js_bundle: true`, `21` DEX files, ephemeral `apps/mobile/android/` cleaned) |

- Historical `00c8dd4` APK hashes in §3.4 are superseded by `0209fee` above for physical `B7-B` execution; physical Android verification across Categories 1–9 remains **`PENDING_DEVICE`**, and isolated `JOB-01` local acceptance (`28be72d`) remains unchanged.

---

## 4. Native Map Decision Recorded (`ADR-008` `v1.2`)

- **Decision**: Keep `R1.1` **list-first** using the implemented coordinate, geocoding, reverse-geocoding, 100m PostGIS/SQLCipher deduplication, and Haversine/online routing capabilities. Explicitly **defer interactive native MapLibre rendering** (`@maplibre/maplibre-react-native >= 11.5.2`) to a dedicated post-`R1.1` **Expo SDK `>= 54` / React `>= 19.1` / React Native `>= 0.80` upgrade and compatibility batch**.
- **Scope Preserved**: Zero MapLibre dependencies added to `apps/mobile/package.json`; Expo `52.0.49` / React `18.3.1` / RN `0.76.9` baseline unchanged; native-map compatibility is explicitly **unverified** and must satisfy all 6 future acceptance criteria in [ADR-008 §3.4](adr/008-map-geocoding-routing-and-fallback.md#34-mandatory-acceptance-criteria-for-the-future-interactive-native-map-batch).

---

## 5. `NOT_RUN` & Optional Environmental Checks

| Check | Status | Exact Missing Prerequisite / Reason |
| --- | --- | --- |
| Optional live Geoapify / OpenRouteService provider smoke | **`NOT_RUN` (Optional)** | No local provider credentials or `backend/.env` configured (`TP_MAP_PROVIDER`, `TP_GEOAPIFY_API_KEY`, `TP_ROUTING_PROVIDER`, `TP_ORS_API_KEY`, `TP_PHOTON_BASE_URL`, `TP_NOMINATIM_BASE_URL` all unset). No accounts registered or paid services provisioned. All adapters remain contract-tested offline in unit/API/integration suites. |
| Local Android Emulator UI run | **`NOT_RUN`** | `D:\Android\Sdk\emulator\emulator.exe` is not installed on this workstation (no toolchain installed outside authorized procedures; an emulator also does not satisfy physical-device acceptance). |
| ADB physical device attachment | **`NOT_RUN`** | `D:\Android\Sdk\platform-tools\adb.exe devices -l` returned `0` attached devices at `2026-12-08T16:57:23+07:00` (`adb` server stopped afterward to restore prior host state). |

---

## 6. `R1.1-B7-B` Physical Android Verification Matrix (`PENDING_DEVICE`)

All 9 physical-device categories and post-acceptance `spike_route_time_01` prototype retirement remain **`PENDING_DEVICE`** until executed on a real Android phone following [r1-1-b7-runbook.md](r1-1-b7-runbook.md).

| # | Physical Verification Category | Status | Target Evidence Artifact |
| --- | --- | --- | --- |
| 1 | Offline Explore -> route editing -> comparison -> finalization -> Plan editing | **`PENDING_DEVICE`** | Runbook Category 1 (`PENDING_DEVICE`) |
| 2 | Fresh finalization and re-finalization onto an existing plan | **`PENDING_DEVICE`** | Runbook Category 2 (`PENDING_DEVICE`) |
| 3 | HardBooking decisions (`KEEP_IN_NEEDS_REVIEW` / `MOVE_TO_NEEDS_REVIEW` / `REATTACH_IF_VALID` / `CANCEL_OPERATION`), standalone fixed items & materialized DST cases | **`PENDING_DEVICE`** | Runbook Category 3 (`PENDING_DEVICE`) |
| 4 | `409 REPREVIEW_REQUIRED` resolution (`StructurePreview` & `MaterializationConflict`) & draft preservation (`Re-apply` & `Discard`) | **`PENDING_DEVICE`** | Runbook Category 4 (`PENDING_DEVICE`) |
| 5 | Partial pull -> `410` snapshot -> deferred replay -> offline edit convergence | **`PENDING_DEVICE`** | Runbook Category 5 (`PENDING_DEVICE`) |
| 6 | Manual Place entry, provider fallback, 100m duplicates, and Wishlist | **`PENDING_DEVICE`** | Runbook Category 6 (`PENDING_DEVICE`) |
| 7 | Process termination (`am force-stop`), cold physical reboot (`BOOT_COUNT + 1`), and reconnect convergence | **`PENDING_DEVICE`** | Runbook Category 7 (`PENDING_DEVICE`) |
| 8 | Physical font scaling (OEM max strictly distinct from native physical `200%`; TalkBack out of scope per `2026-12-03` decision) & touch-target/badge accessibility across all 9 R1.1 screens | **`PENDING_DEVICE`** | Runbook Category 8 (`PENDING_DEVICE`) |
| 9 | Native security (`FLAG_SECURE`, `ProtectedRouteGate`, Keystore, encrypted SQLCipher disk audit, `SESSION_REVOKED` wipe vs expired unrevoked lock-preserve, zero-leak `logcat`) | **`PENDING_DEVICE`** | Runbook Category 9 (`PENDING_DEVICE`) |
| 10 | `spike_route_time_01` prototype retirement (retaining `spike_money_01` & backend `spike_offsec_doc_00` until `R1.3`) | **`PENDING_DEVICE`** *(Blocked on #1–#9)* | Runbook §5 Retirement Checklist |

---

## 7. Carried-Forward `R1.0` & Platform Deferrals (Unchanged)

| Item | Status | Target Gate |
| --- | --- | --- |
| Interactive native MapLibre rendering (`@maplibre/maplibre-react-native >= 11.5.2`) | **DEFERRED (`ADR-008` `v1.2`)** | Dedicated post-`R1.1` Expo SDK `>= 54` / RN `>= 0.80` upgrade and compatibility batch |
| Native Android recovery callback delivery from a live Supabase Cloud email (`travelpartner://auth/callback`) | **PENDING_NATIVE_RUNTIME** | Staging Android build on physical hardware (prior to staging/beta sign-off) |
| Native `200%` (`font_scale = 2.0`) physical Android Fabric font-scale verification | **DEFERRED HARDWARE CHECK** *(if physical test device caps at OEM max `< 2.0`)* | `200%`-capable Android 14–16 hardware (e.g., AOSP/Pixel) prior to GA |
| StrongBox hardware keystore attestation | **DEFERRED HARDWARE CHECK** | StrongBox-capable Android hardware when available (opportunistic) |
| iOS physical-device verification (Keychain, SQLCipher, `NSURLIsExcludedFromBackupKey`, Dynamic Type) | **NOT_RUN** | macOS / EAS build + physical iOS hardware prior to iOS release |
