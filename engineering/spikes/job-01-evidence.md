# `JOB-01` Spike Execution Evidence: Transactional Outbox, Background Worker & Lifecycle Reliability

| Attribute | Value |
| --- | --- |
| Spike ID / Priority | **`JOB-01`** (`P1` pre-`R1.2` engineering gate) |
| Spike Plan | [JOB-01 Gap Analysis & Bounded Spike Plan](job-01-plan.md) |
| Target ADR | [ADR-007: Transactional Outbox, Background Jobs & Notification Deduplication (`v1.0 — Accepted for Candidate 1 Production Design; B0 Unimplemented`)](../adr/007-transactional-outbox-and-background-jobs.md) |
| Execution Date / Window (`+07:00`) | `2026-12-08` (`19:24:51+07:00`–`19:27:26+07:00`) |
| Execution Environment | Local Docker `travel-partner-postgres` (`postgis/postgis:17-3.5-alpine` — PostgreSQL `17.11` / PostGIS `3.5`), strictly targeting isolated `travel_partner_test`; Windows `win32` host; Python `3.14.3` |
| Isolated Prototype Location | `backend/tests/integration/spike_job_01/` (`job01_prototype.py`, `_spike_worker_subprocess.py`, `test_job_01.py`) — zero changes to `backend/src/`, `backend/migrations/`, `schema_manifest.json`, or `contracts/openapi.json` |
| Overall Spike Verdict | **PASS (`8/8` experiments passed on real PostgreSQL 17; isolated `JOB-01` accepted locally at `28be72d` with Candidate 1 approved as technical recommendation; ADR-007 production design accepted on 2026-12-09; B0 deliverables remain pending)** |

> [!IMPORTANT]
> **Gate Boundary (Read Before Proceeding)**:
> - **Isolated `JOB-01` Acceptance (`28be72d`)**: All 8 isolated `JOB-01` experiments (`EXP-JOB-01`–`EXP-JOB-08`) passed on real PostgreSQL 17 (`travel_partner_test`) and were accepted locally at commit **`28be72d`** (independent review passed `52` PostgreSQL integration tests and `12` proxy/architecture/operational tests).
> - **Candidate 1 Technical Recommendation**: Approved as the target worker database privilege model (`tp_worker` + 5 `tp_migrator`-owned `SECURITY DEFINER` SQL functions).
> - **ADR-007 Production Promotion (2026-12-09)**: **Accepted for Candidate 1 production design** in v1.0 following R1.1 acceptance at `93fdc28`. This decision adds no runtime evidence and does not complete B0.
> - **Unimplemented `R1.2-B0` Production Deliverables**: Migration `0008`, `infra/postgres/init/01-roles.sql`, production worker periodic sweeper / lease heartbeat / DLQ CLI / standing gauges, and operational alert/runbook updates are **not implemented** yet — do **not** mark `R1.2-B0` complete.
> - **R1.1 predecessor gate satisfied**: Physical verification/retest complete and R1.1 accepted locally at `93fdc28`; see [R1.1 evidence §6.7](../r1-1-explore-and-plan-evidence.md#67-final-local-acceptance-record-2026-12-09).

---

> **Historical execution record:** §§1–5 preserve the original spike environment, experiments, comparison and then-future promotion trigger. Current gate decisions are in the header and §6. No new experiments were run for the 2026-12-09 planning reconciliation.

## 1. Environment, Database Safety & Zero-Leakage Proof

All experiments ran strictly against isolated `travel_partner_test` and dropped every temporary spike table (`spike_job01_*`), `SECURITY DEFINER` function (`spike_job01_*`), `TO tp_worker_spike_c2` RLS policy, and temporary role (`tp_worker_spike`, `tp_worker_spike_c2`) inside `try / finally` blocks.

| Checkpoint (`+07:00`) | Target | Observed State |
| --- | --- | --- |
| **Initial Docker state** (`19:24:51+07:00`) | Local containers | `travel-partner-postgres`: `Exited (0)`; `redis`: `Exited (0)` *(untouched throughout)* |
| **BEFORE `travel_partner`** (`19:24:51+07:00`) | Dev DB *(MUST remain untouched)* | `alembic_version = 20261009_0001`; `public` tables = `alembic_version`, `spatial_ref_sys` (`2` rows) |
| **BEFORE `travel_partner_test`** (`19:24:51+07:00`) | Isolated test DB | `alembic_version = 20261209_0007`; `31` `public` tables; `tp_%` roles = `tp_app`, `tp_migrator` (`2` rows) |
| **Targeted Spike Run** (`19:24:55`–`19:25:29+07:00`) | `uv run pytest -m integration tests/integration/test_b7_fault_proxy_db.py tests/integration/spike_job_01/test_job_01.py -v --tb=short` | **PASS (`9 passed in 33.21s`)** — all `8/8` `EXP-JOB-01`–`EXP-JOB-08` + `1/1` `b7_fault_proxy_db` |
| **Full Postgres 17 Regression** (`19:25:29`–`19:27:25+07:00`) | `uv run pytest -m integration -v --tb=short` | **PASS (`52 passed, 297 deselected in 114.05s`)** — includes `test_schema_manifest_matches_reviewed_alembic_head` & `test_alembic_migration_from_clean_state_and_readonly_version_table` (zero metadata/manifest drift) |
| **AFTER `travel_partner`** (`19:27:26+07:00`) | Dev DB | `alembic_version = 20261009_0001`; `public` tables = `alembic_version`, `spatial_ref_sys` (`2` rows) — **100% untouched** |
| **AFTER `travel_partner_test`** (`19:27:26+07:00`) | Isolated test DB | `alembic_version = 20261209_0007`; `31` `public` tables; `0` `*spike*` tables; `0` `*spike*` functions; `0` `*spike*` policies; `tp_%` roles = `tp_app`, `tp_migrator` (`2` rows) — **zero leakage** |
| **Final Docker state** (`19:27:26+07:00`) | `docker compose -f docker-compose.yml stop postgres` | `travel-partner-postgres`: `Exited (0)`; `redis`: `Exited (0)` |

---

## 2. Experiment Results (`EXP-JOB-01`–`EXP-JOB-08`)

Every experiment was executed via `backend/tests/integration/spike_job_01/test_job_01.py` against real PostgreSQL `17.11` (`travel_partner_test`).

| Experiment | Pytest Case (`test_job_01.py`) | Gaps Verified | Key Observed Outcomes | Verdict |
| --- | --- | --- | --- | --- |
| **`EXP-JOB-01`** | `test_exp_job_01_worker_privileges_maintenance_ops_and_private_table_denial` | `GAP-01`, `GAP-02` | Provisioned `tp_worker_spike` (Candidate 1) and `tp_worker_spike_c2` (Candidate 2), both strictly `NOSUPERUSER`, `NOBYPASSRLS`, zero default privileges. Executed **all 4 scheduled R1.2 operations positively under BOTH Candidate 1 and Candidate 2** with `DbActorContext.system(...)`: (1) due `PLANNING -> ACTIVE` transitions visible in owners' authenticated `GET /api/v1/sync/changes?protocol_version=2` pulls with immutable system `audit_events` (`actor_type = 'system'`, `actor_id LIKE 'sys:%'`); (2) `sync_changes` `xid8` compaction enforcing **both `pg_snapshot_xmin` and `min_live_xid` retention bounds** (preserving aged `TOMBSTONE`s, ignoring out-of-order backdated rows committed after live history, and keeping fresh lifecycle cursors un-expired as verified by post-compaction `200 OK` `v2` sync pull); (3) non-destructive `tzdb_version` plan discovery (`iana-2025a` vs `iana-2026f`); (4) bounded operational retention purge deleting strictly expired `> 180d` `idempotency_records` and aged terminal outbox/job rows while preserving `< 180d` `idempotency_records`, `PENDING`/`DEAD_LETTER` jobs, and `audit_events`. Every unauthorized probe (`places`, `account_sessions`, `accounts`, `trip_wishlist_items`, `UPDATE`/`DELETE` on `audit_events`, plus direct `trips`/`trip_plans`/`sync_changes`/`idempotency_records` under Candidate 1 and `trips.notes`/`trip_plans.bookings_json`/`DELETE trips` under Candidate 2) failed closed with PostgreSQL `42501 insufficient_privilege` **both unscoped AND after explicitly running `SET LOCAL app.account_id = '<victim_uuid>'; SET LOCAL app.actor_type = 'account'`**. Verified `tp_app` receives `42501` attempting to execute **all 5** worker `SECURITY DEFINER` functions; `0` `BYPASSRLS` flags exist on `tp_app`, `tp_worker_spike`, or `tp_worker_spike_c2`. | **PASS** |
| **`EXP-JOB-02`** | `test_exp_job_02_retries_poison_pill_isolation_and_error_redaction` | `GAP-02`, `GAP-06` | Enqueued `20` mixed jobs (`4` transient recovering on attempt 3, `3` `PermanentJobError`, `3` `UNKNOWN_HANDLER`, `10` valid). All `10` valid jobs succeeded in poll cycle `1` with zero head-of-line blocking; permanent and unknown-handler jobs quarantined to `DEAD_LETTER` in `1` attempt; transient jobs recovered cleanly on attempt `3` after exponential backoff + `[0, 0.25)` jitter; `last_error_summary` redacted injected JWT (`Bearer eyJ...`) and DSN (`postgresql+psycopg://user:pass@...`) secrets (`0` leaks). | **PASS** |
| **`EXP-JOB-03`** | `test_exp_job_03_dedup_a_to_b_to_a_rescheduling_and_notification_seam` | `GAP-03`, `GAP-08` | Verified generation-aware deduplication keys for **both** trip lifecycle transitions and notification/reminder intents, with authoritative schedule generation persisted in PostgreSQL. Same-generation duplicate enqueues collapsed cleanly via `ON CONFLICT (dedup_key) DO NOTHING`. Exercised the **late-delivery race**: claimed both `gen1` jobs into `LEASED` state, durably rescheduled `A (gen1) -> B (gen2) -> A (gen3)` in PostgreSQL (cancelling pending `gen2` and enqueueing `gen3` at time `A`), resumed the already-claimed stale `gen1` handlers (DB-backed generation check rejected stale delivery with `0` side effects), and verified **only `gen3` delivered cleanly at time `A`** without silent suppression. Verified aggregate-scoped cancellation with default `dedup_prefix=None` cancelled **both** Trip A's lifecycle job and Reminder A's job while leaving unrelated Trip B's lifecycle job and Reminder B's job `PENDING` and executable. | **PASS** |
| **`EXP-JOB-04`** | `test_exp_job_04_delayed_future_execution_and_queue_fairness` | `GAP-03`, `GAP-07` | Seeded `500` future jobs (`available_at = now + 7d`) + `20` due jobs (`available_at = now - 5s`). `0` future jobs were claimed prematurely; all `20` due jobs executed cleanly; standing metrics reported `job_pending = 20 -> 0`, `job_oldest_due_age_seconds = 5.0 -> 0.0`, and `job_scheduled_future = 500` (`0` false-positive stale-queue alerts). | **PASS** |
| **`EXP-JOB-05`** | `test_exp_job_05_audited_dlq_inspection_replay_and_terminal_discard` | `GAP-06` | Quarantined `2` jobs to `DEAD_LETTER`. Unauthorized principal was rejected fail-closed with `403 FORBIDDEN` (`0` DB mutations). Authorized operator inspected sanitized DLQ metadata (`0` raw JWT/DSN values), replayed job `1` (ran once idempotently to `SUCCEEDED`), and terminally discarded job `2` (`DISCARDED`). Both operator mutations committed immutable `audit_events` rows (`worker.job.replayed`, `worker.job.discarded`) with operator identity and reason; `job_dead_letter_count` dropped `2 -> 1 -> 0`. | **PASS** |
| **`EXP-JOB-06`** | `test_exp_job_06_multiprocess_sigkill_lease_heartbeat_and_graceful_sigterm` | `GAP-05` | Spawned real OS subprocess workers (`_spike_worker_subprocess.py`) against `travel_partner_test`. (a) Long-running handler (`hold = 3.2s > 2x lease_seconds = 1.5s`) completed with `1` execution and `>= 2` automatic `renew_lease` heartbeats; (b) supervised heartbeat task cancelled in-flight handlers in `< 1.0s` with `0` post-loss side effects across **four** cancellation/fault modes: lease theft (`renew_lease -> False`), `renew_lease` exception (`RuntimeError`), `renew_lease` timeout (`TimeoutError`), and outer-caller cancellation of `execute_claimed` (cancelling & joining both `handler_task` and `hb_task` while preserving `CancelledError`); (c) OS `SIGKILL` (`proc.kill()`) of Worker 1 mid-job allowed Worker 2 to reclaim after lease expiry with `0` duplicate side effects (`attempt_count = 2`, `1` effect row); (d) real OS stop signal delivered to a separate worker subprocess during slot `1` of `5` queued jobs (`CTRL_BREAK_EVENT` / `SIGBREAK` on Windows host, bound to the same signal handler that binds `SIGTERM`/`SIGINT` on POSIX) exited cleanly (`code 0`) after completing strictly `1` slot, leaving `4` jobs `PENDING`. *(Native POSIX `SIGTERM` signal delivery will additionally execute on Linux CI during `R1.2-B0`.)* | **PASS** |
| **`EXP-JOB-07`** | `test_exp_job_07_outage_catchup_compaction_and_tzdb_upgrade_audit` | `GAP-04`, `GAP-01` | Verified negative boundary guard rejecting premature `PLANNING -> COMPLETED` when `start_at_utc <= now` while `end_at_utc > now` (`(False, 'PLANNING', 'PLANNING', 1, None)`, `0` `sync_changes`, `0` `audit_events`). Simulated a **6-day worker outage** (`Day 0 -> Day +6`) with `2` concurrent leader-safe `job_schedules` sweepers (`FOR UPDATE SKIP LOCKED`): Trip A (`PLANNING`, Bangkok `20:00 +07:00`) -> `ACTIVE` (`v2`), Trip B (`PLANNING`, 3-day trip whose start and end both elapsed) -> `COMPLETED` (`v2`, never stuck in `PLANNING`), Trip C (`ACTIVE`, ended Day 5) -> `COMPLETED` (`v2`), Trip D (`EXPLORING`, undated) untouched (`v1`). Exactly `1` of the `2` concurrent sweepers performed all `3` transitions (`0` duplicate versions or `sync_changes`), and a follow-up sweep produced `0` transitions. `xid8`-safe compaction deleted `1` aged `UPSERT` (`> 30d`), strictly preserved `1` aged `TOMBSTONE` + all `3` live Day-6 lifecycle `UPSERT`s (`4` rows remaining), and advanced `sync_watermarks` strictly below both `pg_snapshot_xmin` and the live retention window. Non-destructive `audit_tzdb_upgrade` evaluated `iana-2025a -> iana-2026f` while leaving stored `trip_plans.materialized_events_json` (`iana-2025a`) untouched. | **PASS** |
| **`EXP-JOB-08`** | `test_exp_job_08_standing_metrics_restart_persistence_and_cardinality` | `GAP-07` | Scraped live loopback `SpikeLoopbackMetricsServer` (`GET /metrics` & `GET /health/live`). Verified `200 OK` on `/health/live`, accurate standing gauges (`job_dead_letter_count`, `job_leased_active`, `job_scheduled_future`, `trip_lifecycle_overdue_count`, `trip_lifecycle_transition_lag_seconds`), persistence of unresolved DLQ counts across simulated worker restart (fresh metrics registry scraping DB), `0` high-cardinality ID labels (`trip_id`, `job_id`, `operation_id`, `account_id`), `0` raw secret leaks in worker logs, and total series well below `500` (global budget `< 10,000`). | **PASS** |

---

## 3. Empirical Comparison: Candidate 1 vs. Candidate 2 (`EXP-JOB-01`)

Both enforcement models were implemented and verified on live PostgreSQL 17 under `tp_worker_spike` (Candidate 1) and `tp_worker_spike_c2` (Candidate 2):

| Criterion | Candidate 1: `tp_worker` + 5 `tp_migrator`-Owned `SECURITY DEFINER` SQL Functions | Candidate 2: `tp_worker` + Allowlisted Column/Table Grants + `TO tp_worker` RLS |
| --- | --- | --- |
| **Private-table denial (`places`, `account_sessions`, `accounts`, `trip_wishlist_items`, `audit_events` tamper) — unscoped AND spoofed `app.account_id`** | **PASS (`42501 insufficient_privilege`)** | **PASS (`42501 insufficient_privilege`)** |
| **Direct table denial on domain/operational tables (`trips`, `trip_plans`, `sync_changes`, `sync_watermarks`, `idempotency_records`)** | **PASS (`42501` — zero direct table privileges at all)** | Direct DML granted on allowlisted columns/tables; depends on every worker SQL query staying bug-free within `WHERE` filters |
| **Atomicity of cross-account invariants (`trips` + `sync_changes` + `audit_events`; `sync_watermarks` + `sync_changes` compaction)** | **Enforced inside single audited SQL function** (impossible for worker Python code to forget `sync_changes` or `audit_events`, or bypass `app.actor_type = 'system'` check) | Must be enforced in Python across multiple statements; higher drift risk across future worker handlers |
| **Future `vault_*` / PII isolation safety** | **Zero default privileges + zero direct table grants**; new tables remain invisible by default | Zero default privileges; new tables remain invisible by default, though existing allowlisted tables remain directly queryable |
| **`tp_app` isolation** | `REVOKE ALL ON FUNCTION ... FROM PUBLIC, tp_app` -> verified `42501` across **all 5** worker functions | N/A (separate policies `TO tp_worker`) |
| **Migration & review maintenance cost** | 5 small, versioned PL/pgSQL functions (`SET search_path = pg_catalog, public`) owned by `tp_migrator` in Migration `0008` | Multiple column-level `GRANT` + `CREATE POLICY ... TO tp_worker` statements across 7 tables |

### Recommendation for Technical Review Sign-Off

**Recommend Candidate 1 (`tp_worker` + 5 `tp_migrator`-owned `SECURITY DEFINER` SQL functions)** for `ADR-007` acceptance and `R1.2-B0` promotion:
- It achieves the strongest defense-in-depth boundary: `tp_worker` has **zero direct table access** to any domain table (`trips`, `trip_plans`, `sync_changes`, `sync_watermarks`, `idempotency_records`) or private table (`places`, `account_sessions`, `accounts`, `trip_wishlist_items`, future `vault_*`), even under a spoofed `app.account_id` session variable.
- It guarantees by construction that every automated lifecycle transition emits an atomic `sync_changes` row and system `audit_events` row, and that compaction enforces both `pg_snapshot_xmin` and live-retention-window bounds.
- Irreversible 30-day soft-deleted Trip/Account cascade purge remains explicitly deferred to `R1.3` / `DOC-01` (`tp_worker` has zero `DELETE` capability on `trips` or `accounts` in `R1.2`).

---

## 4. Notable Live-Database Discovery During Execution

During initial live PostgreSQL 17 execution of `EXP-JOB-07`, inserting a backdated `occurred_at` row (`day0 - 60d`) **after** live Day-6 lifecycle transitions demonstrated an important `xid8` watermark edge case:
- A naive compactor filtering solely on `commit_xid < pg_snapshot_xmin(pg_current_snapshot())` and selecting the max `(commit_xid, change_seq)` among `occurred_at < p_retention_cutoff` would advance `min_retained_xid` past live rows whose `occurred_at >= p_retention_cutoff` if clock skew or backdated writes created out-of-order `occurred_at` relative to `commit_xid`.
- **Hardened Invariant Verified in `EXP-JOB-07`**: `worker_compact_sync_changes(p_retention_cutoff)` computes:
  `v_upper_xid := LEAST(pg_snapshot_xmin(pg_current_snapshot()), COALESCE((SELECT MIN(commit_xid) FROM public.sync_changes WHERE occurred_at >= p_retention_cutoff), pg_snapshot_xmin(pg_current_snapshot())))`
  and restricts both watermark advancement and `UPSERT` pruning strictly to `commit_xid < v_upper_xid AND occurred_at < p_retention_cutoff`. This invariant should be preserved verbatim when promoting `worker_compact_sync_changes` into Migration `0008` during `R1.2-B0`.

---

## 5. Prototype Isolation & Promotion / Retirement Disposition

- **Current Isolation**: All `JOB-01` prototype code lives solely in `backend/tests/integration/spike_job_01/`. Production `backend/src/`, `backend/migrations/`, `schema_manifest.json`, and `contracts/openapi.json` are completely untouched.
- **Promotion Trigger**: Only after (1) `R1.1-B7-B` physical Android verification signs off and (2) [ADR-007](../adr/007-transactional-outbox-and-background-jobs.md) is promoted from `Proposed` to `Accepted` for production, `R1.2-B0` will promote Candidate 1 into `infra/postgres/init/01-roles.sql`, Migration `0008`, `platform/outbox.py`, `worker.py`, `alerts.yml`, and the operational runbooks, and retire `backend/tests/integration/spike_job_01/` once production tests supersede it.

---

## 6. Local Review Acceptance Log (Appended — Historical Execution Evidence Above Unchanged)

| Milestone / Gate | Status | Recorded Basis |
| --- | --- | --- |
| **Isolated `JOB-01` Spike (`backend/tests/integration/spike_job_01/`)** | **Accepted Locally (`28be72d`)** | Independent review verified `52` PostgreSQL 17 integration tests and `12` proxy/architecture/operational tests with zero production schema or role drift. |
| **Worker Privilege Recommendation (`Candidate 1`)** | **Approved Technical Recommendation** | `tp_worker` (`NOSUPERUSER`, `NOBYPASSRLS`, zero default privileges) + 5 `tp_migrator`-owned `SECURITY DEFINER` SQL functions approved over Candidate 2. |
| **ADR-007 Production Promotion (`Proposed -> Accepted`)** | **Accepted for Candidate 1 production design (2026-12-09, v1.0)** | Prior R1.1 acceptance at `93fdc28` satisfies the predecessor gate; architecture decision recorded without new runtime execution. [B0 assignment](../r1-2-b0-implementation-prompt.md) / [checklist](../r1-2-b0-acceptance-checklist.md) prepared; production implementation/acceptance still pending. |
| **`R1.2-B0` Production Deliverables** | **Pending (Unimplemented)** | Production `01-roles.sql`, Migration `0008`, `platform/outbox.py` & `worker.py` extensions, `alerts.yml`, and operational runbooks are not yet implemented; `R1.2-B0` is **not** complete. |
| **R1.1 Predecessor** | **Accepted Locally (`93fdc28`)** | Prior reviewer decision recorded in R1.1 evidence §6.7; no repeat device gate or Foundation discovery. |
