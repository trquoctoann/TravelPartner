# R1.0 Walking Skeleton — Verification Evidence & Batch Sign-Off Log

- **Scope**: Rolling verification evidence for the **`R1.0 Walking Skeleton`** vertical slice (`R1.0-B0` through `R1.0-B6`), governed by [R1.0 Walking Skeleton Plan (v1.5)](r1-0-walking-skeleton-plan.md).
- **Host / Runtime Baseline**: Windows (`win32`), CPython `3.14.3` (standard GIL), Node.js `v22` / `pnpm@9.15.4`, PostgreSQL `17.11` / PostGIS `3.5` (`postgis/postgis:17-3.5-alpine`).
- **Accepted Baselines**: `BASE-READY` (`a384cc6`, [base-ready-evidence.md](base-ready-evidence.md)), Gate A / `R1.0-B0` (`765da7a`, [android-physical-closure-evidence.md](spikes/android-physical-closure-evidence.md)), and `ADR-002`–`ADR-006` (`Accepted`).

## 1. Batch Sign-Off Summary

| Batch | Scope | Accepted Commit (`main`) | Verdict | Date (`+07:00`) |
| --- | --- | --- | --- | --- |
| **`R1.0-B0`** | Gate A physical Android font-scale closure (`145%` HyperOS OEM max + RN 0.76 Fabric cache invalidation), `ADR-002`–`ADR-006` acceptance, plan `v1.5` sign-off | `765da7a` | **ACCEPTED** | `2026-12-04` |
| **`R1.0-B1`** | Backend auth/error RFC 9457 extensions, `TP_AUTH_SESSION_ID_CLAIMS`, `JwksTokenVerifier` signed `session_id`/`iat`/bounded `180d` expiry mode, migration `0003` (`accounts`, `account_sessions`, `tp_app` RLS), `modules/accounts/` (8 endpoints including `session-status`), `R1PolicyAuthorizer`, OpenAPI + TS contract sync | `0d6f1ff` | **ACCEPTED** | `2026-12-04` |
| **`R1.0-B2`** | Migration `0004` (`trips`, `trip_memberships`, `sync_changes`, `entitlement_events`, `sync_watermarks`), `modules/trips/` & `modules/sync/` endpoints, composite ownership FK + acyclic RLS DAG, `xid8` commit-safe sync & idempotency tests, OpenAPI sync | `c1aa530` | **ACCEPTED** | `2026-12-04` |
| **`R1.0-B3`** | Mobile contracts, ordinary Supabase Auth client, encrypted storage promotion, crash-safe `auth_lock_marker.json` startup enforcement, Android security hardening plugin, pre-bundle privileged-key guard | `93d1d33` | **ACCEPTED** | `2026-12-04` |
| **`R1.0-B4`** | Production mobile sync engine (`SyncStore`, `SyncCoordinator`), single-flight refresh with session-bound dispatch & lifecycle fencing, durable write-ahead lock + `session-status` resolution, upfront two-phase logout/revocation cleanup recovery, backoff, and fault tests | `9385bff` | **ACCEPTED** | `2026-12-04` |
| **`R1.0-B5`** | Native English R1.0 auth/Trip/session/conflict UI, `fontLayout.ts`, production runtime wiring, RNTL + mocked `200%` layout tests, real Expo Router recovery deep-link routing, and dev-only GoTrue/JWKS parity stub | `5d462b0` | **ACCEPTED** | `2026-12-04` |
| **`R1.0-B6`** | Production native Android APK build, device-independent verification, live Supabase Auth staging smoke, physical Android E2E, and post-E2E spike cleanup | *In progress (`d770f4a` host/APK + all 7 physical Android E2E categories **PASSED** `2026-12-07`; live Supabase smoke & spike retirement pending)* | **IN PROGRESS** | `2026-12-07` |

## 2. `R1.0-B1` Verification Evidence (`0d6f1ff`)

Technical code review passed with **zero actionable findings** in authentication, session revocation, authorization, migration/RLS design, or API contracts, and runtime PostgreSQL 17 integration verification closed the remaining check on unmodified commit **`0d6f1ff`**.

### 2.1. Executed Verification Matrix (`PASS`)

| Category | Exact Command | Working Directory | Actual Time (`+07:00`) | Observed Result | Status |
| --- | --- | --- | --- | --- | --- |
| Backend unit, API & architecture suite | `backend\.venv\Scripts\python.exe -m pytest tests -m "not integration" -q` | `backend/` | `2026-12-04 10:26` | `242 passed, 42 deselected in 12.05s` (accounts domain validators, `resolve_effective_scopes`, `R1PolicyAuthorizer`, Supabase ES256/RS256 JWKS claims & 180d bounded expiry, two-account/two-device HTTP anti-bypass, `session-status` expired-JWT matrix, same-second `revoke-all`, RFC 9457 & log redaction, AST module layer boundaries, operational handoff) | **PASS** |
| PostgreSQL `17.11` integration suite (`travel_partner_test`) | `docker compose -f docker-compose.yml up -d --wait postgres` then `backend\.venv\Scripts\python.exe -m pytest tests -m integration -v --tb=short` | repo root / `backend/` | `2026-12-04 10:45–10:47` | **`42 passed, 242 deselected in 42.29s`** on unmodified **`0d6f1ff`** against isolated `travel_partner_test` (`PostgreSQL 17.11`, `alembic_version = 20261204_0003`; `travel_partner` dev DB verified untouched before & after with only `alembic_version` and `spatial_ref_sys`; container stopped cleanly afterward) | **PASS** |
| Lint & formatting | `ruff check backend\src backend\tests backend\migrations backend\scripts` & `ruff format --check ...` | repo root | `2026-12-04 10:32` | `All checks passed!`, `123 files already formatted` | **PASS** |
| Cross-platform strict `mypy` | `mypy --platform linux src tests` & `mypy --platform win32 src tests` | `backend/` | `2026-12-04 10:32–10:33` | `Success: no issues found in 115 source files` (both Linux and Windows targets) | **PASS** |
| OpenAPI, TypeScript contract & repo hygiene | `python backend\scripts\export_openapi.py --check`, `node apps\mobile\scripts\generate-api-types.mjs --check`, `python backend\scripts\check_repo_hygiene.py` | repo root | `2026-12-04 10:26–10:29` | `OpenAPI contract is up to date`, `Generated TypeScript OpenAPI types are up to date`, `Repository hygiene guard passed.` | **PASS** |
| Mobile regression checks | `npm run typecheck`, `npm test`, `npm run check:bundle:android` | `apps/mobile/` | `2026-12-04 10:26–10:30` | `tsc --noEmit` (`0` errors), `11 suites / 72 passed`, Android Hermes bundle export succeeded (`1,196` modules, `3,575,368` bytes) | **PASS** |

### 2.2. Verified PostgreSQL `17.11` Integration Highlights (`R1.0-B1`)

- **`test_accounts_db.py` (3/3 PASS)**:
  - `test_migration_0003_2x_reversibility_ownership_rls_and_readiness`: 2x `20261204_0003 -> 20261025_0002 -> head` reversibility, `alembic check` zero autogenerate diff, `tableowner = 'tp_migrator'`, `relrowsecurity = true`, 6 `TO tp_app` RLS policies, `/health/ready` `200 OK`.
  - `test_tp_app_rls_isolation_terminal_revoked_update_and_privilege_denials`: unscoped `tp_app` sees `0` rows; cross-account isolation enforced; terminal `REVOKED` `UPDATE` RLS (`REVOKED -> ACTIVE` self-reactivation affects `0` rows); `tp_app` denied `DELETE`, `DISABLE ROW LEVEL SECURITY`, `DROP POLICY`, and `SET ROLE tp_migrator`; `CHECK` constraints enforced.
  - `test_live_postgres_api_concurrent_bootstrap_and_18_task_single_pool_rls`: 8-way concurrent first-login bootstrap race (`0` HTTP 500s, exactly `1` created row), 18-task `asyncio.gather` RLS isolation on single pooled connection (`pool_size=1, max_overflow=0`), `FOR UPDATE` optimistic concurrency + `409 VERSION_CONFLICT`, per-device revocation anti-bypass, expired-JWT `POST /api/v1/account/session-status`, global `revoke-all` + same-second race, and transactional zero-PII `audit_events`.
- **Foundation & existing integration suites (39/39 PASS)**: `test_db_uow_and_migrations.py` (`5/5`), `test_readiness_db.py` (`5/5`), `test_audit_db.py` (`1/1`), `test_driver_compatibility.py` (`2/2`), `test_idempotency_db.py` (`2/2`), `test_outbox_and_worker_db.py` (`6/6`), `test_worker_metrics_db.py` (`1/1`), `spike_auth_data_01` (`5/5`), and `spike_arch_sync_01` (`12/12`).

## 3. `R1.0-B2` Verification Evidence (`c1aa530`)

Technical review of all five B2 commits (`9e61b1e`, `ed44128`, `1fe960b`, `5e124ab`, `c1aa530`) passed with **zero actionable findings**, and the full fast and PostgreSQL `17.11` integration suites passed on unmodified `c1aa530`.

### 3.1. Executed Verification Matrix (`PASS`)

| Category | Exact Command | Working Directory | Actual Time (`+07:00`) | Observed Result | Status |
| --- | --- | --- | --- | --- | --- |
| Backend unit, API & architecture suite | `backend\.venv\Scripts\python.exe -m pytest tests -m "not integration" -q` | `backend/` | `2026-12-04 11:18` | **`248 passed`**, 46 deselected (`15.97s`) covering trip domain validators, `TripListCursor`, `SyncCursor`, JCS snapshot checksum parity, `R1PolicyAuthorizer` matrix, two-account HTTP isolation, `409`/`410`/`422`/`426`, 180d replay, 120d cutoff, revoked-before-replay, and zero-PII redaction | **PASS** |
| PostgreSQL `17.11` integration suite (`travel_partner_test`) | `docker compose -f docker-compose.yml up -d --wait postgres` then `backend\.venv\Scripts\python.exe -m pytest tests -m integration -v --tb=short` | repo root / `backend/` | `2026-12-04 11:21–11:22` | **`46 passed`**, 248 deselected (`53.59s`) against isolated `travel_partner_test` (`PostgreSQL 17.11`, `alembic_version = 20261204_0004`; `travel_partner` dev DB verified untouched before & after with only `alembic_version` and `spatial_ref_sys`; container stopped cleanly afterward) | **PASS** |
| Lint & formatting | `.venv\Scripts\python.exe -m ruff format --check ...` & `ruff check ...` | `backend/` | `2026-12-04 11:22` | `90 files already formatted`, `All checks passed!` | **PASS** |
| Cross-platform strict `mypy` | `.venv\Scripts\python.exe -m mypy --platform linux src tests` & `--platform win32 src tests` | `backend/` | `2026-12-04 11:23` | `Success: no issues found in 143 source files` (both Linux and Windows targets) | **PASS** |
| OpenAPI, TypeScript contract & repo hygiene | `export_openapi.py --check`, `generate-api-types.mjs --check`, `check_repo_hygiene.py`, `git diff --check` | repo root | `2026-12-04 11:22–11:24` | Zero OpenAPI or generated TypeScript drift; hygiene & diff checks passed | **PASS** |
| Mobile regression checks | `npm run typecheck`, `npm test`, `npm run check:bundle:android` | `apps/mobile/` | `2026-12-04 11:23–11:25` | `tsc --noEmit` (`0` errors), `11 suites / 72 passed`, Android Hermes bundle export succeeded (`1,196` modules, `3,575,369` bytes) | **PASS** |

### 3.2. Verified PostgreSQL `17.11` Integration Highlights (`R1.0-B2`)

- **`test_trips_and_sync_db.py` (4/4 PASS)**:
  - `test_migration_0004_2x_reversibility_ownership_rls_and_readiness`: 2x `20261204_0004 -> 20261204_0003 -> head` reversibility (with RLS policy drop before table drop), `alembic check` zero autogenerate diff, `tableowner = 'tp_migrator'` on all 5 tables, `relrowsecurity = true` on all 4 RLS tables, 10 `TO tp_app` RLS policies, seeded watermark `(1, 0, 0)`, `/health/ready` `200 OK`.
  - `test_tp_app_rls_ownership_constraints_anti_self_grant_and_privilege_denials`: `INSERT INTO trips ... RETURNING` passes without `42501` or `42P17` recursion; direct `tp_app` anti-self-grant, scope-mix, foreign-account RLS, and forged entitlement attacks fail closed; terminal `REVOKED` membership self-reactivation affects `0` rows while `entitlement_events` delivers `REVOKED`; 12 least-privilege denials and `ck_trips_no_delete_while_active` enforced.
  - `test_sync_commands_atomic_writes_idempotency_180d_conflicts_and_revoked_replay`: atomic writes/rollbacks, 180-day zero-PII idempotency retention, day-150 replay after `preferred_currency` change, cross-account UUID collision (`409` opaque), `IDEMPOTENCY_IN_PROGRESS` (`409` + `Retry-After: 1`), `IDEMPOTENCY_MISMATCH`, `SYNC_OPERATION_EXPIRED` (>120d), `VERSION_CONFLICT`, `BR-ST07`, and revoked membership/session replay denial.
  - `test_xid8_reversed_commits_compaction_410_snapshot_jcs_and_single_pool_rls`: reversed concurrent `xid8` commit MVCC visibility (`pg_snapshot_xmin`), compaction `410 SYNC_CURSOR_EXPIRED` with attached `entitlement_events`, `REPEATABLE READ` snapshot JCS SHA-256 verification + tombstone non-resurrection across paginated catch-up, and 18-task `asyncio.gather` single-connection (`pool_size=1, max_overflow=0`) RLS isolation.
- **Prior foundation, B1, and spike integration suites (42/42 PASS)**: all existing suites remained green on `20261204_0004`.

## 4. `R1.0-B3` Verification Evidence (`93d1d33`)

Technical review of the B3 implementation (`7d6d9f0`–`3af5094`) and P2 security follow-up **`93d1d33`** passed with **zero actionable findings**.

### 4.1. Executed Verification Matrix (`PASS`)

| Category | Exact Command | Working Directory | Actual Time (`+07:00`) | Observed Result | Status |
| --- | --- | --- | --- | --- | --- |
| Mobile TypeScript strict check | `corepack pnpm run typecheck` | `apps/mobile/` | `2026-12-04 12:33` | `tsc --noEmit` (`0` errors) | **PASS** |
| Mobile Jest unit, storage, auth & plugin suite | `corepack pnpm test` | `apps/mobile/` | `2026-12-04 12:33` | **`14 suites passed, 96 tests passed`** (`12.44s`, zero `act(...)` warnings) covering `SupabaseAuthClient`, RFC 9457 extensions & R1.0 API client, build-time & runtime privileged Supabase key rejection (`sb_secret_*`, legacy base64url `service_role`/admin JWTs), `SecureTokenStore`, `ExpoSecureStoreKeyVault`, `ExpoSqlCipherAdapter`, `EncryptedAccountVault`, write-ahead `auth_lock_marker.json` + token-deletion-failure unconditional cleanup + corrupt-marker fail-closed `runFailClosedBootstrap()`, and `withAndroidSecurityHardening.cjs` | **PASS** |
| Negative build-time secret probe + Android Hermes bundle | `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY=sb_secret_... corepack pnpm run check:bundle:android` then clean `corepack pnpm run check:bundle:android` | `apps/mobile/` | `2026-12-04 12:33` | Privileged key exited **`1`** before Metro started; clean Android Hermes export passed (`1,207` modules, `3,710,058` bytes, zero `node:*` built-ins in production bundle) | **PASS** |
| Expo SDK 52 dependency check | `corepack pnpm run check:expo-deps` | `apps/mobile/` | `2026-12-04 12:32` | `expo install --check` -> `Dependencies are up to date` (`expo-file-system@~18.0.12`) | **PASS** |
| OpenAPI, TS drift, repo hygiene & operational handoff | `export_openapi.py --check`, `generate-api-types.mjs --check`, `check_repo_hygiene.py`, `pytest backend/tests/unit/test_operational_handoff.py -q`, `git diff --check` | repo root | `2026-12-04 12:32–12:34` | Zero contract drift, hygiene & diff checks passed, `3 passed` operational handoff checks (all 6 `EXPO_PUBLIC_*` vars synchronized with `engineering/operations-guide.md`) | **PASS** |

## 5. `R1.0-B4` Verification Evidence (`9385bff`)

Technical review of the B4 implementation (`586cdfc`–`d45711b`) and review-driven hardening (`1c83393`, `9385bff`) passed with **zero actionable findings**.

### 5.1. Executed Verification Matrix (`PASS`)

| Category | Exact Command | Working Directory | Actual Time (`+07:00`) | Observed Result | Status |
| --- | --- | --- | --- | --- | --- |
| Mobile TypeScript strict check | `corepack pnpm run typecheck` | `apps/mobile/` | `2026-12-04 14:01` | `tsc --noEmit` (`0` errors) | **PASS** |
| Mobile Jest sync, auth & fault suite (default Windows env, `PYTHONUTF8` unset) | `corepack pnpm test` | `apps/mobile/` | `2026-12-04 14:01` | **`16 suites passed, 120 tests passed`** (`12.73s`) covering real SQLite 3 `SyncStore` (`user_version = 1`, cross-language Python/TS RFC 8785 JCS SHA-256 parity with Unicode/emoji, `ACK-before-pull` / `pull-before-ACK`, `ack.version` replay rebasing, blocking badge precedence `Conflict > Sync failed > Pending sync > Synced`, snapshot swap preserving unconfirmed offline creates), `AuthSessionManager` (session-bound dispatch, lifecycle generation fencing across account switches & delayed logout/`revoke-all`, global-logout expired-JWT lock -> simulated `SIGKILL` -> offline cold restart locked -> `session-status` `401 SESSION_REVOKED` wipe, upfront two-phase `pending_credential_cleanup.json` startup recovery), and `SyncCoordinator` (`401`/`403` deferred `RETRY_LATER` & `PARTIAL_PULL`/`409`/`410` cryptographic-erasure-first/`426`/backoff/triggers) | **PASS** |
| Android Hermes bundle & Expo SDK 52 checks | `corepack pnpm run check:expo-deps`, `corepack pnpm run check:bundle:android` | `apps/mobile/` | `2026-12-04 14:02` | `Dependencies are up to date`; Android Hermes export passed (`1,207` modules, `3,718,016` bytes, zero `node:*`/`Buffer` in `apps/mobile/src/`) | **PASS** |
| OpenAPI, TS drift, repo hygiene & operational handoff | `export_openapi.py --check`, `generate-api-types.mjs --check`, `check_repo_hygiene.py`, `pytest backend/tests/unit/test_operational_handoff.py -q`, `git diff --check` | repo root | `2026-12-04 14:00–14:02` | Zero contract drift, hygiene & diff checks passed, `3 passed` operational handoff checks | **PASS** |

## 6. `R1.0-B5` Verification Evidence (`5d462b0`)

Technical review of the B5 implementation (`79ae4b6`–`c19d634`) and review-driven hardening (`2124841`, `a6ae73f`, `5d462b0`) passed with **zero actionable findings**, accepting **`R1.0-B5`** at **`5d462b0`**.

> [!NOTE]
> The results below record the accepted `R1.0-B5` review baseline at `5d462b0` (separate from freshly executed `R1.0-B6` checks in §7). Host-side mocked `200%` RNTL tests verify layout/style invariants only and do **not** establish native Android Fabric `200%` glyph rendering.

### 6.1. Accepted `R1.0-B5` Review Verification Matrix (`PASS`)

| Category | Scope / Command | Observed Accepted Result (`5d462b0`) | Status |
| --- | --- | --- | --- |
| Mobile Jest RNTL, router & mocked `200%` suite | `corepack pnpm test` (`apps/mobile/`, default Windows env) | **`20 suites passed, 145 tests passed`** with **0 `act(...)` warnings** (strict `installActWarningGuard()` active across `r1.auth.ui.test.tsx`, `r1.trips.ui.test.tsx`, `r1.router.deeplink.test.tsx`, and `r1.fontlayout.200.test.tsx`; covers fail-closed revocation lock before cleanup, real `ExpoRoot` cold/warm `travelpartner://auth/callback` `+native-intent.ts` routing & recovery cancellation, dirty/post-submit/reload-invalidated `TripDetailScreen` edits, account-scoped cancellable `503` backoff retries, and mocked `200%` invariants across all 11 screens on `360dp` and `407dp`) | **PASS** *(accepted B5 review)* |
| Mobile TypeScript & generated-contract drift | `tsc --noEmit`, `export_openapi.py --check`, `generate-api-types.mjs --check`, `expo install --check` | Zero TypeScript errors; zero OpenAPI/TS contract drift; Expo SDK 52 dependencies up to date | **PASS** *(accepted B5 review)* |
| Android JS/Hermes bundle export | `corepack pnpm run check:bundle:android` | Succeeded (`1,243` modules, `3,984,904` bytes `.hbc`, zero `node:*`/`Buffer` in `apps/mobile/src/` and `apps/mobile/app/`) | **PASS** *(accepted B5 review)* |
| Backend GoTrue parity stub & non-integration checks | `pytest -m "not integration"`, `ruff`, Linux/Windows `mypy` (`2124841` / `5d462b0` unchanged backend), operational handoff, repo hygiene, `git diff --check` | `250 passed` backend fast tests (including dev GoTrue/JWKS parity stub outside `backend/src/` and `3 passed` operational handoff tests); Ruff, Linux+Windows `mypy`, hygiene, and diff checks passed | **PASS** *(accepted B5 review)* |

## 7. `R1.0-B6` Device-Independent Verification Evidence (`3e11d87`)

> [!IMPORTANT]
> **`R1.0-B6` and `R1.0 Walking Skeleton` are NOT complete.** Device-independent verification (`3e11d87` / `d770f4a`), rebuilt production native Android APKs (`3e11d87`), and **all 7 physical Android E2E acceptance categories (`2026-12-07`, Xiaomi Redmi Note 13 Pro+ 5G)** have **PASSED**, while **live non-production Supabase Auth verification (all 10 checks in §7.4)** remains explicitly **`NOT RUN`** (missing non-prod credentials) and **post-E2E legacy spike retirement** remains gated until full `R1.0-B6` sign-off. No legacy spikes (`spike_auth_data_01`, `spike_arch_sync_01`, `spike_android_closure`, `spike_offsec_doc_00`) have been retired.

Continuation procedure: [R1.0-B6 Physical Android E2E & Live Supabase Runbook](r1-0-b6-runbook.md).

### 7.1. Fresh Host Automated Verification Matrix (`3e11d87`, Clean Tracked Worktree)

| Category | Exact Command | Working Directory | Actual Time (`+07:00`) | Observed Result | Status |
| --- | --- | --- | --- | --- | --- |
| Mobile TypeScript strict check | `corepack pnpm --dir apps/mobile run typecheck` | repo root | `2026-12-04 20:11` | `tsc --noEmit` (`0` errors) | **PASS** |
| Mobile Jest unit, sync, security, router & mocked `200%` suite (default Windows env, `PYTHONUTF8` unset) | `corepack pnpm --dir apps/mobile test` | repo root | `2026-12-04 20:11` | **`20 suites passed, 147 tests passed`** (`28.413s`, **0 `act(...)` warnings**; includes pre-existing `android/` preservation test in `android.security.plugin.test.ts` and Diagnostics Keystore UI + fallback tests in `shell.ui.test.tsx`; mocked `200%` checks guard layout/style invariants only, not native Fabric rendering) | **PASS** |
| OpenAPI -> TypeScript contract drift | `corepack pnpm --dir apps/mobile run check:api-drift` | repo root | `2026-12-04 20:11` | `Generated TypeScript OpenAPI types are up to date: contracts/generated/openapi.d.ts` | **PASS** |
| Expo SDK 52 dependency compatibility | `corepack pnpm --dir apps/mobile run check:expo-deps` | repo root | `2026-12-04 20:11` | `expo install --check` -> `Dependencies are up to date` | **PASS** |
| Android JS/Hermes bundle export | `corepack pnpm --dir apps/mobile run check:bundle:android` | repo root | `2026-12-04 20:12` | `entry-f1b30ce6c364aa194308b676b07b5e6d.hbc` (`1,243` modules, `3,989,041` bytes) | **PASS** |
| Backend unit, API, architecture, operational handoff & smoke-runner stub tests | `.\.venv\Scripts\python.exe -m pytest tests -m "not integration" -q` | `backend/` | `2026-12-04 20:22–20:23` | **`257 passed, 46 deselected`** (`19.41s`; includes `3 passed` operational handoff checks and `7 passed` host stub unit tests in `tests/unit/test_live_supabase_auth_smoke.py` covering all 10 checks + omitted-expiry `PASS_WITH_UNVERIFIED`/exit `3` + unexpired-JWT rejection + local-logout regression + SiteURL fallback & unverified `/recover` — host unit tests only, **not** live Supabase proof; mobile code & rebuilt APKs unchanged from `3e11d87`) | **PASS** |
| Backend lint & format | `.\.venv\Scripts\ruff.exe check src tests migrations scripts` & `ruff format --check ...` | `backend/` | `2026-12-04 20:22` | `All checks passed!`, `156 files already formatted` | **PASS** |
| Cross-platform strict `mypy` | `.\.venv\Scripts\mypy.exe --platform linux src tests scripts/dev_supabase_auth_stub.py scripts/run_live_supabase_auth_smoke.py` & `--platform win32 ...` | `backend/` | `2026-12-04 20:22` | `Success: no issues found in 147 source files` (both Linux and Windows targets) | **PASS** |
| Backend OpenAPI contract drift | `.\.venv\Scripts\python.exe scripts/export_openapi.py --check` | `backend/` | `2026-12-04 20:23` | `OpenAPI contract is up to date: contracts/openapi.json` | **PASS** |
| Isolated PostgreSQL `17.11` integration suite (`travel_partner_test`) | `docker compose -f docker-compose.yml up -d --wait postgres`, then `.\.venv\Scripts\python.exe -m pytest tests -m integration -v --tb=short`, then `docker compose -f docker-compose.yml stop postgres` | repo root / `backend/` | `2026-12-04 20:12–20:13` | **`46 passed, 256 deselected`** (`57.81s`, on `3e11d87`; `backend/src/` and `backend/migrations/` unchanged since `3e11d87`) on `PostgreSQL 17.11`; `travel_partner_test` finished at `alembic_version = 20261204_0004`; `travel_partner` dev DB verified untouched before & after (`alembic_version = 20261009_0001`, only `alembic_version` and `spatial_ref_sys`); `travel-partner-postgres` stopped cleanly back to `Exited (0)` | **PASS** |
| Repository hygiene, diff cleanliness & docs link/anchor checks | `backend\.venv\Scripts\python.exe backend\scripts\check_repo_hygiene.py`, `backend\.venv\Scripts\python.exe -m pytest backend\tests\unit\test_operational_handoff.py -q`, `git diff --check` | repo root | `2026-12-04 20:23` | Verified on final B6 commit (zero hygiene/diff violations, `3 passed` operational handoff checks) | **PASS** |

### 7.2. Production Native Android APK Build Verification (`com.travelpartner.mobile` on `3e11d87`)

Both production Android development APKs were rebuilt directly from unmodified `apps/mobile/app.json` (`expo-router/entry`, production routes/providers including the wired Diagnostics Keystore inspection card, and `apps/mobile/plugins/withAndroidSecurityHardening.cjs`) on clean committed revision **`3e11d8757d063c36c4e8c30316517187a3b7b8b9`** (`JDK 17`, Android SDK `D:\Android\Sdk`, `aapt2` `build-tools/35.0.0`, `arm64-v8a`), with ephemeral `apps/mobile/android/` and `apps/mobile/package.json` cleanly restored afterward:

| APK Mode | Build Command (repo root) | Actual Time (`+07:00`) | Output Path (gitignored) | Size (bytes) | SHA-256 | Verification Outcome |
| --- | --- | --- | --- | --- | --- | --- |
| **Standard Dev APK** (Mode A / Metro-capable) | `corepack pnpm --dir apps/mobile run build:android:debug` | `2026-12-04 20:02:56–20:06:44` | `.local/r1-0-b6-apk/app-debug.apk` | `56,969,291` | `02f880ad66afde270f7b55cd80c9075c6d8df8531f84cd24a4c22b4f76d52420` | **PASS** (`21/21` prebuild checks, `18/18` required APK/manifest/DEX checks; `21` DEX files; `has_embedded_js_bundle=false` as expected for Metro dev mode) |
| **Standalone-Offline Dev APK** (Mode B / Airplane Mode, zero Metro) | `node apps/mobile/scripts/build-r1-android-apk.mjs --standalone-offline` | `2026-12-04 20:06:46–20:10:59` | `.local/r1-0-b6-apk/app-debug-standalone-offline.apk` | `58,859,854` | `44b74baaaee776c39ed5e63aa18a54fe6d2c9069a596ba1689a8a52429139b51` | **PASS** (`21/21` prebuild checks, `19/19` required APK/manifest/DEX checks including embedded `assets/index.android.bundle`) |

Verified native security & packaging evidence inspected directly via `aapt2 dump badging`, `aapt2 dump xmltree`, `jar tf`, and DEX symbol scan on both APKs:
- **Package & SDK**: `package: name='com.travelpartner.mobile'`, `versionName='0.1.0'`, `compileSdkVersion='35'`, `minSdkVersion='24'`, `targetSdkVersion='34'`.
- **Backup & Network Hardening**: `android:allowBackup="false"`, `android:fullBackupContent="@xml/tp_backup_rules"`, `android:dataExtractionRules="@xml/tp_data_extraction_rules"`, `android:networkSecurityConfig="@xml/tp_network_security_config"`, zero `usesCleartextTraffic` attribute, and all three XML resources present in `res/xml/`.
- **Deep Link & Native Security Modules**: `android:scheme="travelpartner"` present in compiled manifest; `MainActivity.kt` verified with `FLAG_SECURE`, `DisplayMetricsHolder.initDisplayMetrics(this)`, and `reloadReactHostForFontScaleChange()`; DEX contains `TravelPartnerCryptoModule`, `TravelPartnerCryptoPackage`, `ExpoSecureStoreModule`, and `ExpoSQLiteModule` with **zero** legacy `ClosureCryptoModule`.
- **SQLCipher Native Binaries**: `expo.sqlite.useSQLCipher=true` verified in prebuild and both `lib/arm64-v8a/libexpo-sqlite.so` and OpenSSL `lib/arm64-v8a/libcrypto.so` packaged in the APK.

### 7.3. Android Emulator Verification Status

| Check | Status | Detail |
| --- | --- | --- |
| Local Android Emulator / AVD smoke | **NOT RUN** | No Android emulator binary or AVD is installed in `D:\Android\Sdk` (and `adb devices` reported `0` attached devices; ADB daemon stopped cleanly via `adb kill-server`). |

### 7.4. Live Non-Production Supabase Auth Verification Matrix

Prerequisite probe command (`2026-12-04 20:03:05+07:00`, revision `3e11d87`):
`backend\.venv\Scripts\python.exe backend\scripts\run_live_supabase_auth_smoke.py --check-prereqs` -> exited **`2`** (`prerequisites_ready: false`; zero `.env` files, zero `SUPABASE_*` / `TP_SMOKE_*` environment variables, and zero local Supabase config files present).

> [!NOTE]
> The 7 unit tests in `backend/tests/unit/test_live_supabase_auth_smoke.py` passed against the loopback `dev_supabase_auth_stub.py` + in-process FastAPI app to verify runner correctness, cross-session global-logout enforcement, genuine expired-JWT enforcement, omitted-expiry `PASS_WITH_UNVERIFIED` / exit `3` propagation, SiteURL fallback detection, and redaction only. They do **not** constitute live cloud Supabase verification.

| # | Live Supabase Auth Verification Check | Status | Missing Prerequisites / Notes |
| --- | --- | --- | --- |
| 1 | Sign-up / email-confirmation behavior (`POST /auth/v1/signup`) | **NOT RUN** | Requires non-prod `TP_SMOKE_AUTH_BASE_URL`, `TP_SMOKE_AUTH_PUBLISHABLE_KEY`, and disposable `TP_SMOKE_SIGNUP_EMAIL` / `TP_SMOKE_SIGNUP_PASSWORD`. |
| 2 | Password sign-in (`POST /auth/v1/token?grant_type=password`) | **NOT RUN** | Requires non-prod `TP_SMOKE_AUTH_BASE_URL`, `TP_SMOKE_AUTH_PUBLISHABLE_KEY`, `TP_SMOKE_TEST_EMAIL`, `TP_SMOKE_TEST_PASSWORD`. |
| 3 | Live JWKS discovery & asymmetric `ES256`/`RS256` JWT verification (`JwksTokenVerifier`) | **NOT RUN** | Requires non-prod Supabase project with asymmetric JWT Signing Keys enabled (`TP_SMOKE_AUTH_BASE_URL` + `/.well-known/jwks.json`). |
| 4 | FastAPI account bootstrap with genuine Supabase token (`POST /api/v1/account/bootstrap`) | **NOT RUN** | Requires live Supabase token + `TP_SMOKE_BACKEND_BASE_URL` configured against the same non-prod Supabase issuer/JWKS. |
| 5 | Refresh token rotation (`POST /auth/v1/token?grant_type=refresh_token`) | **NOT RUN** | Requires live non-prod Supabase credentials above. |
| 6 | Current-session revocation & local logout (`POST /api/v1/account/sessions/current/revoke` + `POST /auth/v1/logout?scope=local`) | **NOT RUN** | Requires live non-prod Supabase credentials + `TP_SMOKE_BACKEND_BASE_URL`. |
| 7 | Global revocation & global logout across concurrent active sessions (`POST /api/v1/account/sessions/revoke-all` + `POST /auth/v1/logout?scope=global`) | **NOT RUN** | Requires live non-prod Supabase credentials + `TP_SMOKE_BACKEND_BASE_URL`. |
| 8 | Cross-session post-global-logout refresh rejection & `POST /api/v1/account/session-status` (`401 SESSION_REVOKED`) | **NOT RUN** | Requires live non-prod Supabase credentials + `TP_SMOKE_BACKEND_BASE_URL`. |
| 9 | Naturally-expired JWT verification (`GET /api/v1/account` `401 UNAUTHENTICATED` + `POST /api/v1/account/session-status`) | **NOT RUN** | Requires genuine naturally-expired `TP_SMOKE_EXPIRED_JWT` (past `exp + 30s` skew; claims are never forged) + `TP_SMOKE_BACKEND_BASE_URL`. |
| 10 | Password recovery redirect configuration (`POST /auth/v1/recover?redirect_to=travelpartner://auth/callback`) | **NOT RUN** | Requires live non-prod Supabase project with `travelpartner://auth/callback` in Redirect URLs allowlist + inspected recovery link (`TP_SMOKE_OBSERVED_RECOVERY_LINK`, avoiding SiteURL fallback false positives); native Android callback delivery remains `PENDING_NATIVE_RUNTIME`. |

### 7.5. Physical Android Device E2E Verification Matrix (`PASS` — `2026-12-07`)

Executed against the isolated local parity stack (`PostgreSQL 17.11` on `travel_partner_test` at migration `20261204_0004`, `backend/scripts/dev_supabase_auth_stub.py` on `127.0.0.1:8001`, production `travel-partner-api` on `127.0.0.1:8000`) over **Wireless ADB only** (zero USB connection), with `travel_partner` dev DB verified untouched before and after (`alembic_version = 20261009_0001`), phone settings restored (`font_scale = 1.0`), temporary pushed APK deleted, and all local services stopped cleanly afterward.

- **Source & Artifact Provenance**: Verified repo baseline **`d770f4a`** (`tracked_worktree_clean = true`; zero changes under `apps/mobile/` since **`3e11d87`**); installed production standalone-offline APK `.local/r1-0-b6-apk/app-debug-standalone-offline.apk` (`com.travelpartner.mobile`, `58,859,854` bytes, host and on-device SHA-256 `44b74baaaee776c39ed5e63aa18a54fe6d2c9069a596ba1689a8a52429139b51`, zero Metro bundler).
- **Physical Device Metadata**: Xiaomi **Redmi Note 13 Pro+ 5G** (`model = 23090RA98G`, `product = zircon_global`), **Android 16 (`API 36`)**, HyperOS **`OS3.0.303.0.WNOMIXM`**, `arm64-v8a`, `1220x2712 @ 480dpi` (`407dp` width), initial `font_scale = 1.0`, `boot_count: 96 -> 97`, Wireless ADB serial refreshed after Airplane Mode and after cold reboot.
- **Local Raw Evidence Directory (gitignored)**: `.local/r1-0-b6-e2e/` (`launch.xml`, `diagnostics.xml`, `flag_secure_probe.png`, `mode_a_*.xml`, `font_*.xml`, `mode_b_*.xml`, `post_reboot_*.xml`, `cat4a_*.xml`, `cat4b_*.xml`, `fastapi.jsonl`, `fastapi-cat4b.jsonl`, `e2e-logcat-part1-prereboot.txt`, `e2e-logcat-part2-postreboot.txt`).

| # | Physical Android E2E Acceptance Category | Actual Time (`+07:00`) | Observed Sanitized Evidence | Status |
| --- | --- | --- | --- | --- |
| 1 | Production APK sign-up, sign-in & `POST /api/v1/account/bootstrap` | `2026-12-07 08:15–08:17` | Cold launch directly to `SignIn` without Metro; synthetic account `e2e-alpha@example.com` signed up -> `POST /api/v1/account/bootstrap` returned `201 Created` (`68.96ms`), creating `public.accounts` (`ACTIVE`, `session_epoch=1`) and `public.account_sessions` (`ACTIVE`, `Android Device`) in `travel_partner_test`; `Diagnostics` confirmed `Security lock state: READY` and verified identity via `/api/v1/me` (`200`). | **PASS** |
| 2 | Offline Trip create/edit/delete & reconnect sync in **Mode A** (tunnel cut) and **Mode B** (true Airplane Mode, zero Metro) | `2026-12-07 08:18–08:30` | **Mode A (`tcp:8000` removed)**: Created `Kyôt Autumn Tét` (Unicode), edited notes offline, and created `DeleteMe Trip` with `delta = 0` backend requests (`7 -> 7`), both displaying `[...] Pending sync`; restored `tcp:8000` -> synced to `[OK] Synced` and persisted in PostgreSQL (`Kyôt Autumn Tét` `version=2`, `DeleteMe Trip` `version=1`). **Mode B (Airplane Mode ON, Wi-Fi/cellular OFF, manual on-device steps)**: Force-stopped via Settings & cold-launched offline (both trips loaded), created/edited `Da Nang Mode B` (`Pending sync`), deleted `DeleteMe Trip`, force-stopped & cold-launched again in Airplane Mode (mutations persisted), disabled Airplane Mode & refreshed Wireless ADB serial -> confirmed `delta = 0` backend requests (`26 -> 26`), re-applied reverse tunnels & synced -> `Da Nang Mode B` synced to PostgreSQL and `DeleteMe Trip` tombstoned (`version=2`, `deleted_at` populated). | **PASS** |
| 3 | Force-stop, actual cold physical device reboot (`BOOT_COUNT + 1`), and native encrypted SQLCipher / Keystore reads | `2026-12-07 08:31–08:33` | Triggered real `adb reboot`; unlocked post-reboot, refreshed Wireless ADB serial, verified `boot_count` incremented **`96 -> 97`** (`BOOT_COUNT + 1`) with `adb reverse --list` empty; cold-launched `com.travelpartner.mobile` offline -> decrypted `Da Nang Mode B` (including notes) and `Kyôt Autumn Tét` cleanly via `TravelPartnerCryptoModule` + `expo-secure-store` + SQLCipher with `delta = 0` backend requests (`30 -> 30`). | **PASS** |
| 4 | Per-device & global revocation, `SESSION_REVOKED` wipe, and expired-token global-logout atomic lock -> force-stop -> offline cold restart `LockedReauth` -> online `session-status` wipe | `2026-12-07 08:34–08:38` | **4a (Per-device)**: Bootstrapped Host Session B, revoked Session B from phone's `Account & Devices` -> Session B hit `401 SESSION_REVOKED` while phone remained active; bootstrapped fresh active Host Session C, revoked phone session (`200`) -> phone sync hit `401 SESSION_REVOKED`, wiped storage (`POST_WIPE_DISK_AUDIT_4A=PASS`), and returned to `SignIn` (`Session ended remotely`). **4b (Natural expired JWT + global logout)**: Signed in on 25s natural TTL stub, created `Vault Lock Trip`, cut all tunnels and waited 60s for genuine natural expiry, bootstrapped Host Session D -> `revoke-all` (`200`, `session_epoch=2`) + `logout?scope=global` (`204`); re-enabled `tcp:8001` only -> sync failed refresh terminally, atomically wrote `files/tp_vault/auth_lock_marker.json` (`164` B, `0600`), and locked onto `Protected data is locked` (`LockedReauth`, zero Trip/Account PII); ran `am force-stop`, removed all tunnels (100% offline), cold-launched -> landed strictly on `LockedReauth` without reopening SQLCipher; restored `tcp:8000` & tapped `Check session status` -> FastAPI logged `POST /api/v1/account/session-status` `401 SESSION_REVOKED` (`9.07ms`), wiped DB + marker (`POST_WIPE_DISK_AND_MARKER_AUDIT_4B=PASS`), and returned cleanly to `SignIn`. | **PASS** |
| 5 | Real Android Settings font-scale changes (cold launch & live Settings transitions up to OEM max) & `FLAG_SECURE` verification | `2026-12-07 08:15 & 08:24–08:25` | **`FLAG_SECURE`**: Verified `SECURE` window flag in `dumpsys window windows` on `MainActivity` and `0` non-black pixels across rows `200..2500` in `screencap` (`19,136`-byte blacked-out PNG). **Font scale**: Verified zero clipping/overflow across live in-process transitions (`1.0 -> 1.45 -> 1.0`, confirming `MainActivity.kt` `DisplayMetricsHolder` + `ReactHost.reload`) and cold launch at HyperOS's OEM XXL maximum **`1.45`** (`mFullConfiguration = 1.45`) across `TripsList`, `Account & Devices`, and `Diagnostics` (`FONT_SCALE_145_TOTAL_CLIPPED=0`), then restored `font_scale = 1.0`. *(Native physical `200%` Fabric rendering remains honestly deferred to `200%`-capable hardware.)* | **PASS** *(OEM max `1.45`)* |
| 6 | Keystore hardware-backed security level verification (`TravelPartnerCryptoModule`: StrongBox vs Hardware TEE) | `2026-12-07 08:17` | Verified live via **Diagnostics -> Hardware Keystore & window security** (`inspectAndroidHardwareKeystore()` -> `TravelPartnerCryptoModule.inspectHardwareKeystoreCapabilities()`): `Probe security level: TRUSTED_ENVIRONMENT`, `Inside secure hardware: true`, `Hardware Keystore feature: true`, `StrongBox feature: false`, `SecureStore key level: TRUSTED_ENVIRONMENT (hw=true)`, `SecureStore key aliases: 1`, `FLAG_SECURE enabled: true`, `API 36 / boot 96`. | **PASS** *(Hardware TEE; StrongBox absent on Redmi)* |
| 7 | Physical `logcat` & on-disk `.db` plaintext/secret leakage audit (`0` leaks, encrypted SQLCipher header, post-wipe deletion) | `2026-12-07 08:23, 08:30, 08:35, 08:38–08:39` | **On-disk pre-wipe**: Discovered `files/SQLite/tp_acct_1426236496541197.db` (+ `-shm`, `-wal`), header bytes `de d5 72 de 2c 23 fd ff d4 cd bc 41 a1 bb 3e 02` (not plaintext `"SQLite format 3"`), `0` plaintext matches across `.db`/`.db-shm`/`.db-wal` in Mode A & Mode B (`PRE_WIPE_DISK_AUDIT=PASS`, `MODE_B_DISK_AUDIT=PASS`). **On-disk post-wipe**: `0` `tp_acct_*.db*` and `0` `auth_lock_marker.json` remaining after 4a & 4b wipes. **`logcat` + FastAPI logs**: Audited `33.77 MB` pre-reboot + `35.22 MB` post-reboot full device `logcat` plus `fastapi.jsonl` and `fastapi-cat4b.jsonl` -> **`TOTAL_LEAK_HITS=0`** (zero JWTs, refresh tokens, API keys, passwords, `PRAGMA key`, or private Trip titles/notes). | **PASS** |

## 8. Open Deferred Items Carried Forward

| Item | Status | Target Batch / Gate |
| --- | --- | --- |
| Live non-production Supabase Auth verification (all 10 checks in §7.4) | **NOT RUN** (awaiting non-prod project URL, publishable key, and test credentials) | `R1.0-B6` (required before staging promotion and `R1.0-B6` completion) |
| Post-E2E legacy spike retirement (`spike_auth_data_01`, `spike_arch_sync_01`, `spike_android_closure`, `spike_offsec_doc_00`) | **PENDING GATE** (retained intentionally until full `R1.0-B6` acceptance including live Supabase Auth verification) | `R1.0-B6` final cleanup commit |
| Native `200%` (`font_scale = 2.0`) physical Android Fabric font-scale verification | **DEFERRED HARDWARE CHECK** (`145%` HyperOS OEM max verified on Redmi Note 13 Pro+ 5G in Gate A & B6; host RNTL `200%` tests check layout/style invariants only) | `200%`-capable Android 14–16 hardware prior to general release |
| StrongBox hardware keystore attestation | **DEFERRED HARDWARE CHECK** (KeyMint 2.0 Hardware TEE verified on Redmi Note 13 Pro+ 5G in Gate A & B6; `hasStrongBoxFeature=false`) | StrongBox-capable Android hardware when available |
| iOS physical-device verification (Keychain, SQLCipher, Dynamic Type) | **NOT RUN** | macOS / EAS + physical iOS hardware |
