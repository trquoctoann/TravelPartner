# Sprint 0 Evidence Report: `ARCH-01` and `SYNC-01`

- **Actual verification wall-clock window**: `2026-12-02 08:32–09:13 +07:00` (initial run), `2026-12-02 13:59–14:07 +07:00` (commit-order & 409/badge/runner hardening), and `2026-12-02 14:21–14:31 +07:00` (snapshot tombstone preservation & paginated pull hardening re-verification on Windows host `win32`, CPython `3.14.3` standard GIL, Node.js `v21.4.0` / Corepack `pnpm@9.15.4`, real on-disk SQLite 3 via CPython stdlib `sqlite3`, Docker Desktop Linux containers for PostgreSQL 17 / PostGIS 3.5)
- **Verified commits (`main`)**:
  - `033dd62` — Stage 1 spike plan (`engineering/spikes/arch-01-sync-01-plan.md`) and host device prerequisite audit
  - `b7fa5ea` — Stage 2 `IdempotencyService.execute(..., actor_context=...)` reusable seam + isolated backend & mobile `ARCH-01`/`SYNC-01` prototypes and initial fault-injection / live E2E suites
  - `9ea6e5a` — Initial `ADR-004` and evidence report
  - `0526550` — Commit-safe PostgreSQL `xid8` / `pg_snapshot_xmin` opaque composite cursors (`<xid>:<seq>`) + reversed-commit regression tests for domain changes, revocation control events, and snapshot catch-up; explicit HTTP `409` handling (`IDEMPOTENCY_IN_PROGRESS` retryable with `Retry-After` vs `IDEMPOTENCY_MISMATCH` terminal vs `VERSION_CONFLICT`); blocking `Sync failed` precedence across dependent follow-up edits/deletes; and `assert_no_unsafe_pg_env_overrides()` safeguard in `server_runner.py`
  - Snapshot tombstone & paginated pull hardening commit (this revision) — minimal non-sensitive `tombstones` preserved in `GET /_spike/sync/snapshot` and hashed in RFC 8785 JCS `checksum_sha256`; SQLite staging swap + strict tombstone monotonicity preventing older replayed `UPSERT`s from resurrecting deleted trips; explicit `PARTIAL_PULL` (`hasMore: true`) pagination contract in `SyncCoordinator.pullOnce()`; PostgreSQL snapshot tombstone catch-up test + 2,002-event real-SQLite paginated catch-up regression test
- **Authoritative decision record**: [ADR-004: R1 Offline Sync Protocol, Local SQLite Engine, and Entitlement Control Stream](../adr/004-sync-protocol-and-offline-engine.md)
- **Spike plan**: [ARCH-01 & SYNC-01 Spike Plan](arch-01-sync-01-plan.md)
- **Baseline retained**: Local `BASE-READY` (`a384cc6`, [evidence](../base-ready-evidence.md)) + `AUTH-01` & `DATA-01` (`bdd1e3d`, [ADR-003](../adr/003-postgres-rls-and-data-access.md), [evidence](auth-01-data-01-evidence.md))

## 1. Spike Verdicts and Gate A Status

| Item | Timebox | Verdict | Summary |
| --- | --- | --- | --- |
| **`SYNC-01`** (`DEC-01` -> `ADR-004`) | 2.0 days | **PASS (verified locally; ready for owner sign-off)** | All 8 mandatory Custom vs PowerSync criteria evaluated, full R1 per-command offline capability matrix authored, and every required server + real on-disk SQLite 3 fault-injection scenario proven (including `SIGKILL` WAL recovery, `410` staging snapshot swap, corrupt checksum abort, `409` draft preservation, `pull-before-ACK`, `ACK-before-pull`, 120d/180d boundary, and revoke-while-offline control-stream-first purge). |
| **`ARCH-01`** (Walking Skeleton) | 1.0 day | **PARTIAL — BLOCKED ON PHYSICAL DEVICE PREREQUISITES** | Every **host-runnable** Walking Skeleton layer passed end-to-end (`Mobile TS createTravelPartnerApiClient + SyncCoordinator -> real HTTP -> live Uvicorn FastAPI + JwksTokenVerifier + tp_app RLS -> PostgreSQL 17 -> real on-disk SQLite 3 -> live revoke-while-offline purge -> Prometheus /metrics + structured JSON logs with zero secret leaks -> API stop -> offline SQLite reopen`, plus Android Metro/Hermes JS bundle export). However, **native Expo Android Development Build and physical-device execution remain `NOT RUN / BLOCKED`** due to missing host Android SDK / `adb` / `eas` / attached physical Android hardware (and no macOS/Xcode for iOS). `ADR-002` is **not** finalized yet. |
| **`GATE-A-PASSED`** | — | **NOT PASSED** | Pending `ARCH-01` physical-device closure + `ADR-002`, `OFFSEC-01` + `ADR-006`, `ROUTE-01`/`TIME-01`/`MONEY-01` + `ADR-005`, and `DOC-00`. |

## 2. Acceptance Criteria Traceability (`AC-AS-01`–`AC-AS-09`)

| ID | Criterion | Verdict | Verified Artifact / Evidence |
| --- | --- | --- | --- |
| `AC-AS-01` | Custom minimal sync vs PowerSync across all 8 mandatory criteria + R1 per-command capability matrix in `ADR-004` | **PASS** | [ADR-004 Sections 2 & 3.4](../adr/004-sync-protocol-and-offline-engine.md) |
| `AC-AS-02` | Server command upload (`IdempotencyService` + `DbActorContext` RLS + `409 VERSION_CONFLICT` snapshot + 120d cutoff vs 180d replay + protocol `426` + atomic domain/change/audit commit) | **PASS** | `backend/tests/integration/spike_arch_sync_01/test_sync_01_backend.py` (12/12 passed on PostgreSQL 17) |
| `AC-AS-03` | Commit-safe `xid8`/`pg_snapshot_xmin` cursor pagination, reversed-commit concurrency safety (domain stream, revocation stream, snapshot catch-up), explicit tombstones (including minimal non-sensitive `tombstones` in `GET /snapshot` + JCS checksum), `410 SYNC_CURSOR_EXPIRED`, `REPEATABLE READ` SHA-256 snapshot, and non-sensitive entitlement control stream reaching revoked accounts after RLS hides trip | **PASS** | `test_cursor_pagination_compaction_410_and_snapshot_checksum`, `test_revoke_while_offline_delivers_control_stream_and_hides_domain_data`, `test_reversed_concurrent_commits_never_skip_domain_changes`, `test_reversed_concurrent_commits_never_skip_revocation_control_events`, `test_reversed_concurrent_commits_never_skip_after_snapshot_catchup`, `test_snapshot_preserves_tombstone_version_across_paginated_catchup` |
| `AC-AS-04` | Client real-SQLite engine (`server_base + pending_operations`): offline create/reopen, retry dedup, `pull-before-ACK`, `ACK-before-pull`, dependent-op ordering/blocking, `409` draft+snapshot preservation, retryable `409 IDEMPOTENCY_IN_PROGRESS` (`Retry-After`), `Sync failed` badge precedence across dependent edits, tombstones + 2,002-event paginated snapshot catch-up non-resurrection (`PARTIAL_PULL` -> `OK`), `410` staging swap + corrupt-checksum abort preserving pending ops | **PASS** | `apps/mobile/tests/spike_arch_sync_01/sync.engine.test.ts` (11/11 real on-disk SQLite 3 tests passed) |
| `AC-AS-05` | Revoke-while-offline processes control stream BEFORE domain changes, locks local scope key (`key_locked=1`, `key_epoch=2`), purges `server_trips`, `sync_conflicts`, and unauthorized `pending_operations` | **PASS** | `sync.engine.test.ts` + live cross-process `walkingSkeleton.e2e.spec.ts` |
| `AC-AS-06` | Real OS `SIGKILL` (`TerminateProcess` on Windows) mid-SQLite `BEGIN IMMEDIATE` transaction recovers cleanly via WAL (`PRAGMA integrity_check == 'ok'`), rolling back uncommitted write while preserving prior committed ops | **PASS** | `sync.engine.test.ts` (`recovers real on-disk SQLite WAL cleanly after OS SIGKILL mid-transaction`) |
| `AC-AS-07` | Host Walking Skeleton E2E (`createTravelPartnerApiClient` + `SyncCoordinator` -> real HTTP -> live Uvicorn FastAPI + `JwksTokenVerifier` + `tp_app` RLS -> PostgreSQL 17 -> real SQLite 3 -> API stop -> offline read -> JSON telemetry & `/metrics` with zero JWT leaks; `server_runner` refuses `PGHOSTADDR`/`PGSERVICE`/`PGSERVICEFILE`) | **PASS (host layer)** | `walkingSkeleton.e2e.spec.ts` (`1 passed` in `1142 ms`), 15 structured JSON log lines, 13 distinct `request_id`s, matched `mob-arch01-*` correlation IDs, Prometheus `http_requests_total` verified, `0` leaked JWTs; `test_server_runner_rejects_unsafe_pg_env_overrides_before_db_access` passed |
| `AC-AS-08` | All mobile & backend CI checks pass; shared `travel_partner` dev DB untouched; isolated spike tables cleanly downgraded; Docker restored stopped | **PASS** | `DEV_DB_TABLES_BEFORE == DEV_DB_TABLES_AFTER == ['alembic_version', 'spatial_ref_sys']`; `TEST_DB_TABLES_AFTER` free of `spike_*`; `DOCKER_RESTORED_STOPPED_OK` |
| `AC-AS-09` | Physical-device gap for `ARCH-01` recorded honestly as `NOT RUN / BLOCKED ON DEVICE PREREQUISITES` with unblock plan; `GATE-A-PASSED` stays `NOT PASSED` | **PASS** | Sections 1, 4, and 5 below |

## 3. Actual Wall-Clock Verification Evidence (`2026-12-02 +07:00`)

| Check | Exact Command | Actual Time (`+07:00`) | Observed Output | Status |
| --- | --- | --- | --- | --- |
| Backend Ruff lint & format | `python -m ruff check src tests ../apps/mobile/tests/spike_arch_sync_01/sqlite_bridge.py` & `python -m ruff format --check --config pyproject.toml src tests ../apps/mobile/tests/spike_arch_sync_01/sqlite_bridge.py` | `2026-12-02 14:26` | `All checks passed!`, `83 files already formatted` | **PASS** |
| Backend cross-platform `mypy` | `python -m mypy --config-file pyproject.toml --platform linux src tests` & `--platform win32 src tests` | `2026-12-02 14:25–14:26` | `Success: no issues found in 82 source files` (both Linux and Windows targets) | **PASS** |
| Backend OpenAPI & repo hygiene | `python scripts/export_openapi.py --check` & `python scripts/check_repo_hygiene.py` | `2026-12-02 14:24 & 14:31` | `OpenAPI contract is up to date`, `Repository hygiene guard passed.` | **PASS** |
| Backend fast test suite | `python -m pytest -m "not integration" -q` | `2026-12-02 14:29` | `182 passed, 39 deselected in 9.51s` (includes `IdempotencyService.execute` `actor_context` guard + `server_runner` `PGHOSTADDR`/`PGSERVICE`/`PGSERVICEFILE` guard + operational handoff link/anchor tests) | **PASS** |
| PostgreSQL 17 / PostGIS 3.5 integration suite | `docker compose up -d --wait postgres`, `python scripts/bootstrap_test_db.py`, `python -m pytest -m integration -v` | `2026-12-02 14:30` | `39 passed, 182 deselected in 69.77s` (12 `SYNC-01` including 3 reversed-commit concurrency proofs + snapshot tombstone catch-up proof + 5 `AUTH-01`/`DATA-01` + 22 foundation DB tests against isolated `travel_partner_test`; includes zero-diff `alembic check` for `xid8` and full `downgrade -> upgrade`) | **PASS** |
| Mobile frozen-lockfile install | `corepack pnpm --dir apps/mobile install --frozen-lockfile` | `2026-12-02 08:57` | `Lockfile is up to date`, `Done in 2.5s` (`pnpm@9.15.4`) | **PASS** |
| Mobile Expo config, OpenAPI TS drift & `tsc` | `EXPO_NO_TELEMETRY=1 expo config --json`, `check:api-drift`, `typecheck` | `2026-12-02 14:22 & 14:28` | Expo config valid, generated TypeScript OpenAPI types up to date, `tsc --noEmit` exit `0` | **PASS** |
| Mobile Jest + real on-disk SQLite 3 fault suite | `corepack pnpm --dir apps/mobile test` | `2026-12-02 14:23` | `Test Suites: 5 passed, 5 total`; `Tests: 38 passed, 38 total` (27 foundation + 11 real-SQLite `SYNC-01` fault tests including 2,002-event paginated snapshot catch-up tombstone test; zero open-handle warnings) | **PASS** |
| Mobile Android Metro/Hermes JS bundle export | `corepack pnpm --dir apps/mobile run check:bundle:android` | `2026-12-02 14:29` | `1196 modules`, `_expo/static/js/android/entry-a9fa0893586a31aa69cb685d09b2fbec.hbc` (`3,575,368 bytes`), temp directory cleaned; spike prototype excluded from bundle | **PASS** |
| Live cross-process `ARCH-01` Host Walking Skeleton E2E | Isolated Uvicorn `server_runner.py` (`127.0.0.1:53822`, real RS256 JWKS + `tp_app` RLS + PostgreSQL 17) + `jest --testMatch=<rootDir>/tests/spike_arch_sync_01/walkingSkeleton.e2e.spec.ts` | `2026-12-02 14:30` | `1 passed` (`1142 ms`); `TELEMETRY_VERIFIED json_log_lines=15 distinct_request_ids=13 matched_correlations=['mob-arch01-me', 'mob-arch01-synca-2', 'mob-arch01-synca-4', 'mob-arch01-synca-6', 'mob-arch01-syncb-10', 'mob-arch01-syncb-2', 'mob-arch01-syncb-5', 'mob-arch01-syncb-7']`; Prometheus `http_requests_total` verified for `/api/v1/me`, `/_spike/sync/commands`, `/_spike/sync/changes`; `0` JWT leaks; API stopped and Account A Trip read strictly offline from SQLite | **PASS (host layer)** |
| Dev DB invariance & Docker cleanup | Post-run `pg_tables` diff on `travel_partner` & `travel_partner_test`, `docker compose stop postgres`, `docker desktop stop` | `2026-12-02 14:30` | `DEV_DB_TABLES_BEFORE == DEV_DB_TABLES_AFTER == ['alembic_version', 'spatial_ref_sys']`; `TEST_DB_TABLES_AFTER` contains zero `spike_*` tables; `DOCKER_RESTORED_STOPPED_OK` | **PASS** |

## 4. `ARCH-01` Physical-Device Gap and Actionable Unblock Replan

### 4.1. Observed Host Blockers (`2026-12-02 08:32 +07:00`)

| Prerequisite | Observed Host State | Status |
| --- | --- | --- |
| `JDK 17` | Present (`C:\Program Files\Java\jdk-17`) | Ready |
| `Node.js` / `pnpm@9.15.4` | Present (`Node v21.4.0` + Corepack `pnpm@9.15.4`) | Ready |
| Android SDK (`ANDROID_HOME` / `ANDROID_SDK_ROOT`, `sdkmanager`, `adb`, `gradle`) | **Absent** (`ANDROID_HOME` unset; `%LOCALAPPDATA%\Android\Sdk` missing; `adb` not installed) | **BLOCKING** |
| `eas` CLI & physical Android test device | **Absent** (no `eas` CLI; no physical Android device attached) | **BLOCKING** |
| macOS / Xcode / physical iOS device | **Absent** (Windows host) | **DEFERRED (iOS / EAS)** |

### 4.2. Actionable Unblock Checklist to Close `ARCH-01` (and `ADR-002`)

To close the remaining physical-device exit criterion of `ARCH-01` (and feed `OFFSEC-01` on real hardware):

1. **Provision Android build tooling (local or EAS)**:
   - *Local option*: Install Android Studio / Android Command-Line Tools (SDK Platform 35, Build-Tools 35.x, Platform-Tools with `adb`), set `ANDROID_HOME` and add `platform-tools` to `PATH`.
   - *Cloud build option*: Install `eas-cli`, sign in, and configure an Android internal `development` profile in `apps/mobile/eas.json`.
2. **Attach at least one physical Android device** (Android 11+ recommended): enable Developer Options + USB Debugging and confirm `adb devices` shows `device`.
3. **Build and install Expo Development Build** (`npx expo prebuild --platform android` + `npx expo run:android` or install EAS development APK) targeting the host API over `adb reverse tcp:8000 tcp:8000` (or LAN loopback proxy with valid local JWKS).
4. **Execute physical-device Walking Skeleton checklist**:
   - Sign in with test Bearer token stored in real Android Keystore (`expo-secure-store`).
   - Create Trip offline (airplane mode on) -> force-close & cold-restart app -> verify Trip persists in native `expo-sqlite` with `Pending sync`.
   - Re-enable network -> verify sync to FastAPI + PostgreSQL 17 under `tp_app` RLS -> verify `Synced`, matching `X-Correlation-ID` in structured API logs, and zero raw token leaks.
   - Re-enable airplane mode -> cold-restart app -> verify Trip reads offline cleanly.
   - Run a baseline TalkBack & Dynamic Type sanity pass on the shell/Trip screen.
5. **Record physical-device evidence** (device model, Android OS version, build ID, log excerpt) and finalize `ADR-002` + close `ARCH-01`.

### 4.3. Explicit Sprint 0 Replan (Non-Blocked Parallel Path)

Because physical Android hardware / SDK provisioning is external to the current host, do **not** stall Sprint 0 Discovery:

1. **Immediate next Sprint 0 work (max WIP 2, zero hardware blocker)**: Execute **`ROUTE-01`, `TIME-01`, and `MONEY-01`** pure domain invariant & property-test spikes (in batches of max WIP 2, e.g., `ROUTE-01` + `TIME-01`, then `MONEY-01` -> **`ADR-005`**).
2. **Hardware-gated Sprint 0 work (queued for physical Android device)**:
   - Close `ARCH-01` physical-device exit criterion (`ADR-002`).
   - Execute `OFFSEC-01` (encrypted SQLite / SQLCipher + OS Keystore key wrapping + protected file cache purge + backup exclusion) and `DOC-00` (private storage access + short-TTL download + cache key revoke) on the same physical Android device -> **`ADR-006`**.
3. **Strict Gate A discipline**: Do **not** declare `GATE-A-PASSED`, start full R1 business feature slices, provision cloud resources, or deploy until all P0 spikes (`ARCH-01` device closure, `OFFSEC-01`, `ROUTE-01`, `TIME-01`, `MONEY-01`, `DOC-00`) pass and `ADR-002`–`ADR-006` are accepted.

## 5. Retained `BASE-READY` `NOT RUN` Items and Advisory Risks

All prior `BASE-READY` (`a384cc6`) and `AUTH-01`/`DATA-01` (`bdd1e3d`) caveats remain explicitly retained:

- **Live cloud object storage (`FND-10`)**: `SupabaseObjectStorage` and `S3ObjectStorage` remain **Local/contract verified; cloud provider live unverified** (no live Supabase credentials, AWS credentials, AWS billing/credit verification, or cloud provisioning performed).
- **Remote GitHub Actions CI**: Local equivalents ran and passed; remote workflow readback on GitHub `main` (`repo-guard.yml`, `backend-ci.yml`, `mobile-ci.yml`) remains `NOT RUN (by local agent)`.
- **Physical mobile devices & accessibility (`FND-13`, `ARCH-01`, `OFFSEC-01`)**: Physical Android/iOS builds, native `expo-sqlite` / encrypted SQLite (`OFFSEC-01`), TalkBack, VoiceOver, and Dynamic Type remain **`NOT RUN / BLOCKED ON DEVICE PREREQUISITES`**.
- **Trivy advisory vulnerabilities (`FND-12` / `BASE-READY`)**: Retained open advisory from `2026-12-01` (`79` OS CVEs in pinned `debian 13.4` base digest + `2` HIGH / `0` CRITICAL Python CVEs in `cryptography==48.0.1`: `CVE-2026-69247`, `CVE-2026-69249`), tracked for a dedicated tested security-patch PR prior to staging/production.
- **Production observability hardening & backup/restore drill**: TLS ingress, Loki auth gateway, external Grafana auth/contact points, `LOAD-01` sizing benchmark, and coordinated PostgreSQL + ObjectStorage PITR restore drill remain pending pre-release gates.
