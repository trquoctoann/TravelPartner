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
| **`R1.0-B6`** | Production native Android APK build, device-independent verification, live Supabase Auth staging smoke, physical Android E2E, and post-E2E spike cleanup | *In progress (device-independent prep; physical & live Supabase pending)* | **IN PROGRESS** | `2026-12-04` |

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

## 7. Open Deferred Items Carried Forward

| Item | Status | Target Batch / Gate |
| --- | --- | --- |
| Live Supabase Auth staging verification (`ES256`/`RS256` live JWKS + GoTrue REST endpoints) | **NOT RUN** (local unit/JWKS verified only) | `R1.0-B6` (before staging promotion) |
| Native `200%` (`font_scale = 2.0`) physical Android Fabric font-scale verification | **DEFERRED HARDWARE CHECK** (`145%` HyperOS OEM max verified on Redmi Note 13 Pro+ 5G in Gate A) | `200%`-capable Android 14–16 hardware prior to general release |
| iOS physical-device verification (Keychain, SQLCipher, Dynamic Type) | **NOT RUN** | macOS / EAS + physical iOS hardware |
