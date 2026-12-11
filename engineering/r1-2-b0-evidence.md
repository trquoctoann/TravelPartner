# `R1.2-B0` Execution Evidence: Worker & Lifecycle Foundation (`ADR-007` Candidate 1)

| Attribute | Value |
| --- | --- |
| Batch ID | **`R1.2-B0`** (`ADR-007 v1.0` Candidate 1 production worker & lifecycle foundation) |
| Authoritative Specs | [R1.2-B0 Implementation Prompt](r1-2-b0-implementation-prompt.md), [R1.2-B0 Acceptance Checklist](r1-2-b0-acceptance-checklist.md), [ADR-007 v1.0](adr/007-transactional-outbox-and-background-jobs.md), [R1.2 Execute Solo Plan](r1-2-execute-solo-implementation-plan.md) |
| Starting Baseline | `93fdc28afecf083021dcda9d99f6b444631fefd6` (`main`, R1.1 accepted locally; JOB-01 accepted locally at `28be72d`) |
| Execution Window (`+07:00`) | `2026-12-09 16:31:26+07:00` – `2026-12-11 10:52:00+07:00` *(includes `2026-12-11` P2 review-fix closure on `921fdc1`)* |
| Execution Environments | (1) Windows `win32` host (`Python 3.14.3` standard GIL, `uv`, local Docker `travel-partner-postgres` `postgis/postgis:17-3.5-alpine`); (2) Local native Linux Docker container (`ghcr.io/astral-sh/uv:0.10.9-python3.14-trixie-slim`, `platform linux`, fresh disposable `postgis/postgis:17-3.5-alpine`); (3) Remote GitHub Actions Linux CI (`ubuntu-latest`, `Backend CI Harness`) |
| Schema Revision | `20261209_0008` (packaged in `backend/src/travel_partner/platform/schema_manifest.json`; zero Alembic/ORM/manifest drift) |
| Implementation Disposition | **ACCEPTED LOCALLY at `05c6435` by independent review (2026-12-11)** — [review record](r1-2-b0-review-2026-12-11.md); R1.2-B1..B6 not started |

---

## 1. Ordered Commit Range & Scope Integrity

All commits continue the repository timeline using actual client timestamps (`+07:00`), explicit path staging, Conventional Commits, and zero history rewrites:

| Order | Commit | Timestamp (`+07:00`) | Stage / Summary |
| --- | --- | --- | --- |
| Baseline | `93fdc28` | `2026-12-09` (prior) | R1.1 local acceptance baseline (`main`) |
| Stage 0 | `e988eaf` | `2026-12-09 16:31:26 +0700` | `docs(engineering): record R1.1 acceptance, ADR-007 v1.0, and R1.2-B0 plan` (9 approved Architect planning documents) |
| Stage 1 | `f8a951d` | `2026-12-09 16:49:24 +0700` | `feat(worker-db): add tp_worker role, Migration 0008, and Candidate 1 SQL` |
| Stage 2 | `8530ec5` | `2026-12-09 17:10:54 +0700` | `feat(worker): add scheduler, generation helpers, heartbeat, and drain` |
| Stage 3 | `3421174` | `2026-12-09 17:21:59 +0700` | `feat(worker-ops): add audited DLQ CLI, standing metrics, alerts, and docs` |
| CI Align | `4470f67` | `2026-12-09 17:27:45 +0700` | `fix(ci): align b7_fixtures with manifest head and pass CI superuser DSN` |
| Stage 4a | `4830974` | `2026-12-09 17:37:51 +0700` | `test(worker): retire spike_job_01 after production B0 replacement` |
| Stage 4b | `f2a953e` | `2026-12-09 17:42:46 +0700` | `docs(engineering): add R1.2-B0 execution evidence for review` |
| Review Fix | `921fdc1` | `2026-12-11 10:46:58 +0700` | `fix(worker): clean up startup cancellation resources and align DLQ test clock` |
| Evidence | *(this commit)* | `2026-12-11` | `docs(engineering): update R1.2-B0 evidence after P2 review fixes` |

**Scope Boundaries Preserved:**
- Zero changes to `apps/mobile/` UI, navigation, visual design, or contracts (`node scripts/generate-api-types.mjs --check` and `python scripts/export_openapi.py --check` both confirm zero drift).
- Zero Migration `0009`, Sync `v3`, B1–B6 business endpoints/handlers, cloud provisioning/deployment, real notification sends, device/ADB work, or irreversible Trip/Account/Vault hard purge.
- All four initial business schedules in `public.job_schedules` remain `enabled = false`, and default `JobHandlerRegistry` remains empty until `R1.2-B3`.
- `backend/tests/integration/spike_job_01/` was retired at `4830974` only after all eight experiments and native Linux POSIX proofs passed on production code; Money (`backend/tests/unit/spike_money_01`, `apps/mobile/tests/spike_money_01`) and Vault (`backend/tests/unit/spike_offsec_doc_00`) prototypes remain untouched.
- Local folders (`docs/`, `.local/`) remain ignored and unpublished (`git ls-files docs .local` is empty); user-owned `.vscode/` remains preserved and untracked.

---

## 2. Delivered Production Behavior & Key Engineering Decisions

1. **Dedicated Least-Privilege `tp_worker` Role & Bootstrap (`B0-DB-01`, `B0-SEC-01`)**:
   - `infra/postgres/init/01-roles.sql` (fresh volumes) and `backend/scripts/bootstrap_test_db.py` (`--databases`, `--roles-only` for repeatable existing-volume bootstrap) provision `tp_worker` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS`) with **zero** role memberships and **zero** `ALTER DEFAULT PRIVILEGES`.
   - `docker-compose.yml` wires `api` strictly to `tp_app`, `worker` strictly to `tp_worker`, and `migrate` strictly to `tp_migrator`.
   - `WorkerSettings` (`backend/src/travel_partner/bootstrap/config.py`) and startup `validate_worker_database_role()` (`backend/src/travel_partner/platform/worker_db.py`) fail closed when configured with `tp_app`, `tp_migrator`, `postgres`, or any role carrying `rolsuper`/`rolbypassrls`/`rolcreaterole`/`rolcreatedb`. `AppSettings` correspondingly rejects `tp_worker`, `tp_migrator`, and `postgres`.
2. **Migration `20261209_0008` & Exact Five Candidate 1 SQL Functions (`B0-DB-02`, `B0-DB-03`, `B0-SEC-02`)**:
   - `backend/migrations/versions/20261209_0008_job01_worker_lifecycle_foundation.py` runs under non-`CREATEROLE` `tp_migrator`, failing closed (`42704`) if `tp_worker` has not been bootstrapped.
   - Expands `outbox_messages` (`CANCELLED`, `cancelled_at`, `ix_outbox_messages_aggregate`), `job_records` (`CANCELLED`, `DISCARDED`, `cancelled_at`, `resolved_at`, `ix_job_records_source_outbox`, mutually consistent state CHECK constraints), `trips` (`previous_status`, `alert_settings_json`, partial index `ix_trips_lifecycle_due`), and creates `job_schedules` (`ix_job_schedules_enabled_next_run`) with four `enabled = false` schedules.
   - Installs exactly five `tp_migrator`-owned `SECURITY DEFINER` functions (`SET search_path = pg_catalog, public`, schema-qualified `pg_catalog.*`/`public.*`, strict transaction-local `app.actor_type = 'system'`, `app.actor_id LIKE 'sys:%'`, empty `app.account_id`/`app.external_identity_hash`, `REVOKE ALL FROM PUBLIC, tp_app`, `GRANT EXECUTE TO tp_worker`):
     1. `worker_discover_due_trip_transitions(p_now, p_limit)` — single CTE snapshot returning up to `p_limit` (`0..500`) work items plus full-set `total_overdue_count` and `oldest_due_lag_seconds` before `LIMIT` (returning a single summary row with `trip_id IS NULL` for empty sets or `p_limit = 0`).
     2. `worker_apply_trip_lifecycle_transition(p_trip_id, p_expected_version, p_new_status, p_origin_op_id, p_now, p_actor_id)` — emits exact 18-key `Trip.to_sync_dto()` v1/v2 payload (omitting `owner_account_id`) and atomic `sync_changes` + system `audit_events`.
     3. `worker_compact_sync_changes(p_retention_cutoff)` — enforces `commit_xid < LEAST(pg_snapshot_xmin(pg_current_snapshot()), MIN(commit_xid) WHERE occurred_at >= p_retention_cutoff)`, preserving tombstones and live retention windows against out-of-order backdated rows.
     4. `worker_list_plans_for_tzdb_audit(p_current_tzdb_version, p_limit)` — read-only non-PII discovery of active non-deleted plans with outdated `tzdb_version`.
     5. `worker_purge_expired_operational_records(p_now, p_queue_retention_days, p_batch_limit)` — deletes strictly expired completed `idempotency_records` (preserving `>= 180d`), aged terminal `job_records`, and aged terminal `outbox_messages` only when unreferenced by any `job_records.source_outbox_id` FK.
   - `downgrade()` includes an atomic fail-closed preflight refusing downgrade whenever B0-only state exists (`CANCELLED` outbox/jobs, `DISCARDED` jobs, `trips.previous_status`, non-empty `trips.alert_settings_json`, or active/custom `job_schedules`).
3. **Production Queue, Generation Helpers, Periodic Scheduler, Supervised Heartbeat & Drain (`B0-JOB-02`..`04`, `B0-JOB-06`..`07`, `B0-OS-01`..`03`)**:
   - `backend/src/travel_partner/platform/outbox.py` binds `DbActorContext.system(...)` on worker transactions, adds `OutboxWriter.cancel_pending_for_aggregate(...)`, `build_lifecycle_dedup_key`, `build_notification_dedup_key`, `is_future_milestone`, `schedule_generation_matches`, `enqueue_job_in_session`, and `PeriodicJobScheduler` (`claim_due_schedules`, `commit_claimed_schedule`, `tick`).
   - `JobRunner.execute_claimed_job()` supervises an automatic lease-renewal heartbeat (`lease_seconds / 3`) with single-fire handler cancellation (`_cancel_handler_once`) and guaranteed joining of both `handler_task` and `hb_task` across lease loss, renewal error, renewal timeout, handler timeout, and outer cancellation (preserving `CancelledError` via `current_task.cancelling()`).
   - `WorkerRuntime` (`backend/src/travel_partner/bootstrap/worker.py`) and `install_worker_signal_handlers` (`backend/src/travel_partner/worker.py`) stop claiming new scheduler, dispatcher, or runner slots on POSIX `SIGTERM`/`SIGINT` (Windows `SIGBREAK`/`SIGINT`), draining at most the active execution slot and closing DB pools and the private metrics server.
4. **Fail-Closed Operator DLQ CLI, Standing Telemetry, Alerts & Runbooks (`B0-JOB-05`, `B0-JOB-08`)**:
   - `backend/src/travel_partner/platform/worker_operator.py` defines separate fail-closed `WorkerOperatorPolicyAuthorizer` (`worker.job.list`, `worker.job.replay`, `worker.job.discard`), environment-provisioned `TP_WORKER_OPERATOR_ALLOWLIST` (`NoDecode`) + `TP_WORKER_OPERATOR_IDENTITY` resolution (rejecting arbitrary `--operator-id` and ordinary customer `R1PolicyAuthorizer` scopes), sanitized `list_dead_letter_jobs` (no `payload_json`), and atomic audited `replay_dead_letter_job` (`worker.job.dead_letter_replayed`) and `discard_dead_letter_job` (`worker.job.dead_letter_discarded`) exposed via `travel-partner-worker dlq list|replay|discard`.
   - `WorkerMetrics` and `WorkerMetricsServer` (`backend/src/travel_partner/platform/metrics.py`) expose standing gauges (`job_dead_letter_count`, `job_leased_active`, `job_scheduled_future`, `trip_lifecycle_overdue_count`, `trip_lifecycle_transition_lag_seconds`), startup snapshot priming, and private loopback `GET`/`HEAD /health/live` (`200 {"status":"alive"}`, `Cache-Control: no-store`).
   - Added Grafana rules `tp-worker-target-down`, `tp-worker-scheduler-stale`, `tp-worker-dead-letter-persistent`, and `tp-worker-lifecycle-overdue` in `infra/observability/grafana/provisioning/alerting/alerts.yml` and aligned [reliability-contracts.md](reliability-contracts.md), [monitoring-and-alerts.md](runbooks/monitoring-and-alerts.md), [failure-recovery.md](runbooks/failure-recovery.md), and [operations-guide.md](operations-guide.md).

5. **Independent Review P2 Closures (`921fdc1`, `2026-12-11`)**:
   - **F1 (Startup-cancellation resource cleanup)**: Moved initial standing-metrics priming (`collect_worker_standing_snapshots`) inside the `try/finally` cleanup lifetime in `WorkerRuntime.lifespan()` (`backend/src/travel_partner/bootstrap/worker.py`) and tightened `metrics_server.start()` failure handling to `except BaseException:` with nested `metrics_server.close()` and `db_engine.dispose()`. Preserves `asyncio.CancelledError` propagation while guaranteeing listener closure, engine disposal, `resources.closed = True`, and `runtime.resources = None`. Added three regression tests in `backend/tests/unit/test_r1_2_b0_worker_config_and_bootstrap.py` covering mocked initial-collection cancellation, real loopback TCP port release + same-port re-entry, and `metrics_server.start()` cancellation.
   - **F2 (DLQ replay integration clock consistency)**: Anchored `test_b0_job05_real_dlq_cli_auth_audit_rollback_guards_and_standing_counts` (`backend/tests/integration/test_r1_2_b0_dlq_cli_and_metrics_db.py`) on a single captured real UTC baseline (`baseline_now = datetime.now(UTC)`) so the future `PENDING` guard job (`baseline_now + 1h`) stays strictly ahead of the real CLI subprocess's `SystemUtcClock` on any calendar date while preserving all real CLI, auth, audit-rollback, wrong-state/repeat, replay execution (`assert outcomes == ["succeeded"]`), terminal discard, and standing-count assertions plus asserting `pending_job_id` stays untouched (`PENDING`, `attempt_count == 0`).

---

## 3. Exact Verification Commands, Environments & Results

All results below are fresh executions against the fixed commit `921fdc1` (with Stage 1 existing-volume role bootstrap preserved as provenance for the live test volume).

### 3.1. Windows Host Verification (`win32`, Python `3.14.3`, `travel_partner_test` PostgreSQL `17.11`)

| Layer / Check | Exact Command (`cwd`) | Commit | Timestamp (`+07:00`) | Actual Outcome / Counts |
| --- | --- | --- | --- | --- |
| Existing-volume repeatable role bootstrap | `.\.venv\Scripts\python.exe scripts/bootstrap_test_db.py --databases travel_partner_test --roles-only` (`backend/`) | `f8a951d` | `2026-12-09 16:46+07:00` | **PASS** (`tp_worker` created on existing volume without touching `travel_partner`) |
| Ruff lint | `.\.venv\Scripts\ruff.exe check .` (`backend/`) | `921fdc1` | `2026-12-11 10:42+07:00` | **PASS** (`All checks passed!`, exit `0`) |
| Ruff format | `.\.venv\Scripts\ruff.exe format --check .` (`backend/`) | `921fdc1` | `2026-12-11 10:42+07:00` | **PASS** (`236 files already formatted`, exit `0`) |
| Strict mypy Linux target | `.\.venv\Scripts\mypy.exe --platform linux src tests scripts` (`backend/`) | `921fdc1` | `2026-12-11 10:42+07:00` | **PASS** (`Success: no issues found in 227 source files`, exit `0`) |
| Strict mypy Windows target | `.\.venv\Scripts\mypy.exe --platform win32 src tests scripts` (`backend/`) | `921fdc1` | `2026-12-11 10:42+07:00` | **PASS** (`Success: no issues found in 227 source files`, exit `0`) |
| F1 startup-cancellation regression suite | `.\.venv\Scripts\pytest.exe tests/unit/test_r1_2_b0_worker_config_and_bootstrap.py -v` (`backend/`) | `921fdc1` | `2026-12-11 10:42+07:00` | **PASS** (`8 passed in 0.55s`, including 3 new startup-cancellation regressions) |
| Full fast backend suite | `.\.venv\Scripts\pytest.exe tests -m "not integration" -q` (`backend/`) | `921fdc1` | `2026-12-11 10:43+07:00` | **PASS** (**`343 passed, 58 deselected in 39.50s`**) |
| Targeted F2 DLQ + metrics integration suite | `.\.venv\Scripts\pytest.exe tests/integration/test_r1_2_b0_dlq_cli_and_metrics_db.py -v` (`backend/`) | `921fdc1` | `2026-12-11 10:43+07:00` | **PASS** (`2 passed in 21.60s` on `2026-12-11`) |
| Full PostgreSQL 17 integration suite | `.\.venv\Scripts\pytest.exe tests -m integration -q` (`backend/`) | `921fdc1` | `2026-12-11 10:46+07:00` | **PASS** (**`58 passed, 343 deselected in 165.30s`**; `401` total backend tests) |
| Alembic autogenerate drift check | `$env:TP_DB_MIGRATOR_URL=...travel_partner_test; .\.venv\Scripts\alembic.exe check` (`backend/`) | `921fdc1` | `2026-12-11 10:46+07:00` | **PASS** (`No new upgrade operations detected.`, exit `0`) |
| OpenAPI drift check | `.\.venv\Scripts\python.exe scripts/export_openapi.py --check` (`backend/`) | `921fdc1` | `2026-12-11 10:46+07:00` | **PASS** (`OpenAPI contract is up to date`, exit `0`) |
| Mobile generated API types drift check | `node scripts/generate-api-types.mjs --check` (`apps/mobile/`) | `921fdc1` | `2026-12-11 10:46+07:00` | **PASS** (`Generated TypeScript OpenAPI types are up to date`, exit `0`) |
| Docker Compose configs (core / app / obs) | `docker compose config --quiet`; `docker compose --profile app config --quiet`; `docker compose -f docker-compose.yml -f docker-compose.observability.yml config --quiet` (repo root) | `3421174` *(compose unchanged)* | `2026-12-09 17:22+07:00` | **PASS** (all 3 exit `0`) |
| Prometheus config validation (pinned image) | `docker run --rm --entrypoint /bin/promtool -v "$PWD\infra\observability\prometheus:/etc/prometheus:ro" prom/prometheus:v3.2.1 check config /etc/prometheus/prometheus.yml` (repo root) | `3421174` *(alerts unchanged)* | `2026-12-09 17:23+07:00` | **PASS** (`SUCCESS: /etc/prometheus/prometheus.yml is valid prometheus config file syntax`) |
| Operational docs & alert alignment check | `.\.venv\Scripts\pytest.exe tests/unit/test_operational_handoff.py tests/unit/test_observability_config.py -v` (`backend/`) | `921fdc1` + evidence doc | `2026-12-11 10:51+07:00` | **PASS** (`7 passed`, zero broken links or local-only refs) |
| Repository hygiene guard | `.\backend\.venv\Scripts\python.exe backend/scripts/check_repo_hygiene.py` (repo root) | `921fdc1` + evidence doc | `2026-12-11 10:51+07:00` | **PASS** (`Repository hygiene guard passed.`, `git ls-files docs .local` empty) |

### 3.2. Local Native Linux Docker Verification (`platform linux`, fresh PostgreSQL 17 volumes)

| Layer / Check | Environment / Command | Commit | Timestamp (`+07:00`) | Actual Outcome / Counts |
| --- | --- | --- | --- | --- |
| Full containerized stack smoke (fresh volume + `01-roles.sql` + `tp_worker` + Docker `SIGTERM`) | `.\.venv\Scripts\python.exe scripts/verify_container_stack.py` (`backend/`, Linux Docker engine) | `921fdc1` | `2026-12-11 10:48+07:00` | **PASS** (`CONTAINER_STACK_VERIFIED_OK`: `IMAGE_HYGIENE_OK 3.14.3 ['20261209_0008']`, Alembic 2x idempotent, API `tp_app`, worker `tp_worker` `/health/live` + `/metrics`, Docker `SIGTERM` exit `0`, Alloy->Loki ingestion) |
| Native Linux POSIX `SIGTERM` + `SIGKILL` & full B0 unit + integration suite | Disposable Linux `ghcr.io/astral-sh/uv:0.10.9-python3.14-trixie-slim` (`--network container:<pg>`) + fresh disposable `postgis/postgis:17-3.5-alpine` (`01-roles.sql`): `uv run --no-sync pytest tests/unit/test_r1_2_b0_worker_config_and_bootstrap.py tests/integration/test_r1_2_b0_queue_scheduler_and_processes_db.py tests/integration/test_r1_2_b0_dlq_cli_and_metrics_db.py tests/integration/test_r1_2_b0_roles_migration_and_sql_db.py -v` | `921fdc1` | `2026-12-11 10:50+07:00` | **PASS** (**`19 passed in 47.79s`** on `platform linux -- Python 3.14.3`: 8 unit tests including all 3 F1 startup-cancellation regressions + 11 B0 PostgreSQL integration tests including native POSIX `signal.SIGTERM` single-slot drain exit `0` + 4 `PENDING`, native POSIX `SIGKILL`/reclaim, F2 real DLQ CLI replay/discard, fresh-volume role bootstrap, 2x populated reversibility, full privilege matrix, >500 overdue trips) |

### 3.3. Remote GitHub Actions Linux CI (`ubuntu-latest`)

| Workflow / Job | Commit | Run / Job Provenance | Status / Conclusion |
| --- | --- | --- | --- |
| **Backend CI Harness** (fixed commit — latest) | `921fdc1` | Run `48708357694` (`149725125780` `backend-checks`, `149725125728` `backend-db-integration`, `149725125389` `backend-container-and-security`) | **PASS** (all 3 Linux jobs `completed / success` at `2026-12-11T03:49:37Z` / `10:49:37+07:00`: Ruff, Linux+Win32 mypy, fast suite `343` tests, OpenAPI, Compose, promtool, alloy fmt, fresh Postgres 17 + full `pytest -m integration` `58` tests including Linux POSIX `SIGTERM` & `SIGKILL` and F2 DLQ replay/discard, `--no-cache` image build + `verify_container_stack.py` + Trivy config & secret scans) |
| **Repository Hygiene Guard** (`forbid-local-paths`) | `921fdc1` | Run `48708357810` (`149725125687`) | **PASS** (`completed / success` at `2026-12-11T03:47:06Z` / `10:47:06+07:00`) |
| **Backend CI Harness** (prior post-retirement baseline) | `4830974` | Run `48283117496` (`148230629860`, `148230629744`, `148230629205`) | **PASS** (all 3 Linux jobs `completed / success` at `2026-12-09T10:40:39Z` / `17:40:39+07:00`) |
| **Mobile Foundation CI** (`mobile-checks`, triggered solely by `.github/**` workflow path filter on `4470f67`) | `4470f67` | Run `48281365082` | **Unrelated pre-existing Jest flake**: `apps/mobile/tests/r1_1.fontlayout.200.test.tsx` (`waitFor` timeout waiting for `structure-preview-screen` under CPU contention; `apps/mobile/` was untouched throughout B0, `f8a951d` passed Mobile CI `48274724473`, and `node scripts/generate-api-types.mjs --check` passed on `921fdc1`) |

---

## 4. Complete Checklist & 8-Experiment Production Replacement Mapping

### 4.1. Role, Schema & Security Checklist Rows (`B0-DB-01`..`03`, `B0-SEC-01`..`02`)

| Checklist ID | Production Implementation | Production Verification Tests | Observed Proof |
| --- | --- | --- | --- |
| **`B0-DB-01`** | `infra/postgres/init/01-roles.sql`, `backend/scripts/bootstrap_test_db.py`, `docker-compose.yml`, `bootstrap/config.py`, `platform/worker_db.py` (`validate_worker_database_role`) | `tests/unit/test_r1_2_b0_worker_config_and_bootstrap.py`, `tests/integration/test_r1_2_b0_roles_migration_and_sql_db.py::test_b0_db01_role_bootstrap_attributes_membership_defaults_and_runtime_validation`, `tests/unit/test_container_and_ci_harness.py`, `scripts/verify_container_stack.py` | Fresh & existing-volume bootstrap create `tp_worker` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS`), `0` memberships, `0` `pg_default_acl` entries; `tp_migrator` remains non-`CREATEROLE`; wrong-role DSNs fail closed on both API and worker. |
| **`B0-DB-02`** | `migrations/versions/20261209_0008_job01_worker_lifecycle_foundation.py`, `platform/models.py`, `modules/trips/infrastructure/models.py` | `tests/integration/test_r1_2_b0_roles_migration_and_sql_db.py::test_b0_db02_db03_migration_0008_populated_reversibility_and_fail_closed_downgrade` | Positive & negative CHECKs on `outbox_messages`, `job_records`, `job_schedules`, `trips.previous_status`; partial indexes verified; exact 5 `tp_migrator`-owned `SECURITY DEFINER` `worker_*` functions; `tp_app` has `0` access to `job_schedules` or worker functions. |
| **`B0-DB-03`** | `migrations/versions/20261209_0008_job01_worker_lifecycle_foundation.py`, `platform/schema_manifest.json` | `tests/integration/test_r1_2_b0_roles_migration_and_sql_db.py::test_b0_db02_db03_migration_0008_populated_reversibility_and_fail_closed_downgrade`, `tests/integration/test_db_uow_and_migrations.py`, `alembic check` | Two populated `0007 -> 0008 -> 0007` cycles preserve domain/queue/audit/idempotency rows and `tp_app` privileges; atomic fail-closed downgrade refuses every B0-only state without mutating/deleting rows; `alembic check` = `0`, zero metadata/manifest drift. |
| **`B0-SEC-01`** | `01-roles.sql`, Migration `0008` REVOKE/GRANT allowlist | `tests/integration/test_r1_2_b0_roles_migration_and_sql_db.py::test_b0_sec01_sec02_privilege_matrix_spoofed_context_and_function_guards` | Actual `tp_worker` receives PostgreSQL `42501` on all private/direct domain tables (`places`, `account_sessions`, `accounts`, `trip_wishlist_items`, `trips`, `trip_plans`, `sync_changes`, `sync_watermarks`, `idempotency_records`) both unscoped AND after `SET LOCAL app.account_id = '<victim>'; SET LOCAL app.actor_type = 'account'`; `SET ROLE` denied; `tp_app` receives `42501` on all 5 worker functions & `job_schedules`; both roles denied `UPDATE`/`DELETE`/`TRUNCATE` on `audit_events`. |
| **`B0-SEC-02`** | Migration `0008` 5 `SECURITY DEFINER` PL/pgSQL functions | `tests/integration/test_r1_2_b0_roles_migration_and_sql_db.py::test_b0_sec01_sec02_privilege_matrix_spoofed_context_and_function_guards` | `proconfig` verifies `search_path=pg_catalog, public`; qualified `pg_catalog.*`/`public.*`; `CREATE TABLE` denied to `tp_worker` and `PUBLIC`; missing/non-system/non-empty-account/mismatched-audit-actor calls fail closed (`42501`); invalid limits/statuses/cutoffs fail closed (`22023`). |

### 4.2. JOB-01 Eight-Experiment Production Replacement Map (`B0-JOB-01`..`08`)

| Checklist / Source | Required Invariants & Assertions | Production Code / SQL Functions | Replacement Production Tests |
| --- | --- | --- | --- |
| **`B0-JOB-01` / `EXP-JOB-01`** | All 4 R1.2 operations via 5 production functions/adapters under `tp_worker`; 1 version/sync/system-audit effect per transition; exact 18-key `Trip.to_sync_dto()` parity; owner v2 pull visibility; full direct-domain, private-table, spoofed-context & `tp_app` denials | `platform/worker_db.py` + 5 Migration `0008` SQL functions | `tests/integration/test_r1_2_b0_roles_migration_and_sql_db.py::test_b0_job01_production_functions_and_adapters_end_to_end`, `test_b0_sec01_sec02_privilege_matrix_spoofed_context_and_function_guards` |
| **`B0-JOB-02` / `EXP-JOB-02`** | 20-job mixed workload (4 transient recover attempt 3, 3 permanent + 3 unknown DLQ in 1 attempt, 10 valid finish <=2 polls); bounded exponential jitter; zero HOL blocking; zero raw JWT/DSN in stored errors or logs; existing fencing/rollback preserved | `platform/outbox.py` (`OutboxDispatcher`, `JobRunner`, `compute_retry_delay_seconds`, `sanitize_error_summary`) | `tests/integration/test_r1_2_b0_queue_scheduler_and_processes_db.py::test_b0_job02_mixed_workload_retries_jitter_poison_pill_and_redaction`, `tests/unit/test_r1_2_b0_queue_and_heartbeat.py`, `tests/integration/test_outbox_and_worker_db.py` |
| **`B0-JOB-03` / `EXP-JOB-03`** | Same-gen dedup & durable `A (gen1) -> B (gen2) -> A (gen3)` for lifecycle and reminder helpers; gen1 already LEASED before gen3 supersedes (stale handler 0 effects, gen3 runs once at A); aggregate-wide default `dedup_prefix=None` cancels both intent kinds while preserving unrelated aggregates; past-milestone suppression (`BR-08.9`); atomic rollback on source-mutation failure | `platform/outbox.py` (`OutboxWriter.cancel_pending_for_aggregate`, `build_lifecycle_dedup_key`, `build_notification_dedup_key`, `is_future_milestone`, `schedule_generation_matches`) | `tests/integration/test_r1_2_b0_queue_scheduler_and_processes_db.py::test_b0_job03_generation_superseding_a_to_b_to_a_cancellation_and_rollback`, `tests/unit/test_r1_2_b0_queue_and_heartbeat.py` |
| **`B0-JOB-04` / `EXP-JOB-04`** | 500 future (+7d) + 20 due jobs: 0 early claims, all 20 due run without starvation; due-only `job_pending`/`job_oldest_due_age_seconds` + exact `500` `job_scheduled_future`; future-only queue produces `0.0` due age (no stale-due false alert) | `platform/outbox.py` (`JobRunner`, `collect_job_queue_snapshot`), `platform/metrics.py` (`job_scheduled_future`) | `tests/integration/test_r1_2_b0_queue_scheduler_and_processes_db.py::test_b0_job04_future_delayed_isolation_and_fairness_gauges` |
| **`B0-JOB-05` / `EXP-JOB-05`** | Real CLI path lists sanitized metadata (0 `payload_json`/secrets); unconfigured/unauthorized/fabricated CLI identity & ordinary app principals fail closed (`403`, 0 DB changes); authorized replay succeeds once (`worker.job.dead_letter_replayed`), discard terminal (`DISCARDED`, `dead_lettered_at` + `resolved_at`, `worker.job.dead_letter_discarded`); audit-failure rollback; wrong-state & repeat guards (`VERSION_CONFLICT`); standing DLQ count `2 -> 1 -> 0` | `platform/worker_operator.py` (`WorkerOperatorPolicyAuthorizer`, `resolve_cli_operator_principal`, `list_dead_letter_jobs`, `replay_dead_letter_job`, `discard_dead_letter_job`), `worker.py` (`dlq` CLI), `bootstrap/config.py` | `tests/integration/test_r1_2_b0_dlq_cli_and_metrics_db.py::test_b0_job05_real_dlq_cli_auth_audit_rollback_guards_and_standing_counts`, `tests/unit/test_r1_2_b0_operator_policy_and_metrics.py` |
| **`B0-JOB-06` / `EXP-JOB-06`** | Real OS worker processes executing production `WorkerRuntime`/`JobRunner`: handler `> 2x` lease (`2.8s` vs `1s`) with `>= 2` renewals; Worker 1 hard-killed & Worker 2 reclaims once with stale ACK/retry/DLQ/renew fenced; all 4 fault modes (lease loss, renewal exception, renewal timeout, outer cancellation) cancel **and join** owned tasks within `<= 1.0s` with `0` post-loss effects and preserved `CancelledError`; handler timeout & shutdown cleanup | `platform/outbox.py` (`JobRunner.execute_claimed_job`, `renew_lease`, `run_batch`), `bootstrap/worker.py`, `worker.py` | `tests/integration/test_r1_2_b0_queue_scheduler_and_processes_db.py::test_b0_job06_os02_multiprocess_heartbeat_sigkill_fault_modes_and_os_signal_drain` + `tests/integration/_b0_worker_process_harness.py` (passed on Windows host, local Linux Docker, and remote Linux CI) |
| **`B0-JOB-07` / `EXP-JOB-07`** | 2 concurrent `PeriodicJobScheduler` instances + 6-day outage (`A: PLANNING->ACTIVE`, `B: PLANNING->COMPLETED`, `C: ACTIVE->COMPLETED`, `D: EXPLORING` untouched; repeats/stale no-op; premature/deleted/revoked/terminal rejected); compaction safe `xmin` **and live-retention `xid8`** bounds with backdated out-of-order row, retained tombstones & live v2 sync cursor (`200 OK`); non-destructive tzdb audit; operational retention preserving `>= 180d` idempotency, active/DLQ jobs, audit, domain data, and FK-held outbox | `platform/outbox.py` (`PeriodicJobScheduler`), `platform/worker_db.py` + Migration `0008` functions, `modules/itinerary/domain/temporal.py` (`audit_tzdb_upgrade`) | `tests/integration/test_r1_2_b0_queue_scheduler_and_processes_db.py::test_b0_job07_os01_os03_scheduler_outage_compaction_tzdb_retention_and_b0_defaults` |
| **`B0-JOB-08` / `EXP-JOB-08`** | Live private `/metrics` & `/health/live`; standing DLQ/leased/future/overdue/lag survive restart; exact full-set lifecycle counts & lag beyond 500-item discovery cap (`510` overdue trips & empty set `0`); failed DB collection preserves gauges & poll timestamps; bounded label cardinality, 0 ID/PII/secret leaks, series `< 500`; Grafana alerts (`tp-worker-target-down`, `tp-worker-scheduler-stale`, `tp-worker-dead-letter-persistent`, `tp-worker-lifecycle-overdue`) validated with B3 activation status documented | `platform/metrics.py` (`WorkerMetrics`, `WorkerMetricsServer`), `platform/outbox.py` (`collect_*_snapshot`), `bootstrap/worker.py`, `infra/observability/grafana/provisioning/alerting/alerts.yml` | `tests/integration/test_r1_2_b0_dlq_cli_and_metrics_db.py::test_b0_job08_standing_metrics_over_500_trips_restart_persistence_and_failure_safety`, `tests/unit/test_r1_2_b0_operator_policy_and_metrics.py`, `tests/unit/test_observability_config.py`, `tests/unit/test_operational_handoff.py` |

### 4.3. Process & Platform Checklist Rows (`B0-OS-01`..`03`)

| Checklist ID | Required Proof | Verification Evidence |
| --- | --- | --- |
| **`B0-OS-01`** | Scheduler occurrence enqueue/advance and crash/reclaim fencing survive concurrent claims without duplicates; stop prevents new scheduler/dispatcher/runner slots; zero DB tuple lock held during handler I/O | `test_b0_job07_os01_os03_scheduler_outage_compaction_tzdb_retention_and_b0_defaults` (`pg_locks` tuple lock count `== 0`, crash/reclaim stale `commit_claimed_schedule` returns `False`, `stop_event` returns `0`) |
| **`B0-OS-02`** | Native Linux POSIX `SIGTERM` during multi-job batch drains only active slot & exits `0` with remaining pending and pools/server closed; startup-cancellation cleanup releases listener/engine/resources; Linux `SIGKILL`/reclaim & CI execution recorded | Verified on **real Linux** (`921fdc1`) in (1) local native Linux Docker (`platform linux -- Python 3.14.3`, `19 passed` including 3 F1 startup-cancellation regressions + POSIX `SIGTERM`/`SIGKILL`), (2) `verify_container_stack.py` (`docker stop -t 10` -> Linux `SIGTERM` exit `0`), and (3) remote GitHub Actions `ubuntu-latest` (`48708357694`, all 3 jobs `success`) |
| **`B0-OS-03`** | Initial 4 business schedules disabled (`enabled = false`) until `R1.2-B3`; empty default `JobHandlerRegistry`; zero `UNKNOWN_HANDLER` churn | `test_b0_db02_db03_...` and `test_b0_job07_os01_os03_...` prove default `WorkerRuntime.run_cycle()` enqueues `0` jobs and `0` `UNKNOWN_HANDLER` DLQ rows while keeping `scheduler` poll timestamp fresh |

---

## 5. Database & Local Service Safety Proof (BEFORE vs AFTER)

All destructive integration checks targeted strictly guarded, isolated `travel_partner_test` (and disposable smoke/POSIX Docker containers cleaned up in `finally:`).

| Checkpoint (`+07:00`) | Target | Observed State |
| --- | --- | --- |
| **BEFORE Docker state** (`16:45+07:00`) | Local containers | `travel-partner-postgres` (`postgis/postgis:17-3.5-alpine`): `Exited (0)`; `redis`: `Exited (0)` *(untouched throughout)* |
| **BEFORE roles** (`16:46+07:00`) | `pg_roles` (`tp_%`) | `tp_app|f|f|f|f|t`, `tp_migrator|f|f|f|f|t` (`tp_worker` absent prior to existing-volume bootstrap) |
| **BEFORE `travel_partner`** (`16:46+07:00`) | Dev DB *(must stay untouched)* | `alembic_version = 20261009_0001`; `public` relations = `alembic_version`, `geography_columns`, `geometry_columns`, `spatial_ref_sys` |
| **BEFORE `travel_partner_test`** (`16:46+07:00`) | Isolated test DB | `alembic_version = 20261209_0007`; `33` `public` relations |
| **AFTER roles** (`17:38+07:00`) | `pg_roles` (`tp_%`) | `tp_app|f|f|f|f|t`, `tp_migrator|f|f|f|f|t`, `tp_worker|f|f|f|f|t` |
| **AFTER `travel_partner` (review-fix run)** (`2026-12-11 10:46+07:00`) | Dev DB | `alembic_version = 20261009_0001`; `2` public base tables (`alembic_version`, `spatial_ref_sys`) — **100% untouched** |
| **AFTER `travel_partner_test` (review-fix run)** (`2026-12-11 10:46+07:00`) | Isolated test DB | `alembic_version = 20261209_0008`; `32` public base tables (`34` relations incl. PostGIS views); `0` `job_records`; `4` disabled `job_schedules`; exact `5` `worker_*` functions |
| **AFTER Docker state** (`2026-12-11 10:50+07:00`) | `docker compose stop postgres` + disposable cleanup | `travel-partner-postgres`: `Exited (0)`; `redis`: `Exited (0)` *(untouched)*; `0` leftover `*smoke*` or `*posix*` containers/volumes/networks |

---

## 6. Residual Gates & Next-Batch Boundaries

- **Independent Review of `R1.2-B0` — ACCEPTED LOCALLY (`05c6435`, 2026-12-11)**: The reviewer closed both P2 findings and all [B0 acceptance checks](r1-2-b0-acceptance-checklist.md). See the [independent review record](r1-2-b0-review-2026-12-11.md) for fresh reviewer results and verified remote CI. This disposition was added by the reviewer after verification, not self-accepted by the implementer.
- **Deferred to `R1.2-B1`–`R1.2-B6`**: Trip execution, manual lifecycle/settings APIs, source-mutation outbox/cancellation hooks, real recurring business handlers, and enabling `job_schedules` (`R1.2-B3`).
- **Deferred to `R1.3` / `DOC-01`**: Irreversible 30-day soft-deleted Trip/Account/Vault hard purge (with deletion tombstones) and reminder delivery/UI.
- **Unrelated Tracks**: Mobile UX redesign (`DUX-01`), Expo/RN/MapLibre/SQLCipher upgrades, and cloud deployment remain outside `R1.2-B0`.
