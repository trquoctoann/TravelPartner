# ADR-007: Transactional Outbox, Background Jobs & Notification Deduplication (`JOB-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-08` / `v0.3` *(Proposed — Isolated `JOB-01` Accepted Locally at `28be72d`; Production Promotion Pending)* |
| Status | **Proposed — Isolated `JOB-01` Accepted Locally (`28be72d`); Candidate 1 Approved as Technical Recommendation; Production Promotion Pending** *(All 8 isolated `JOB-01` experiments passed and were accepted locally; NOT YET PROMOTED to `Accepted` for production until `R1.1-B7-B` physical Android sign-off and `R1.2-B0` entry)* |
| Owners | Backend + Technical Architect + Operations |
| Spike Plan & Evidence | `JOB-01` — [JOB-01 Gap Analysis & Bounded Spike Plan](../spikes/job-01-plan.md), [JOB-01 Spike Execution Evidence](../spikes/job-01-evidence.md) |
| Related | [ADR-003 (Accepted)](003-postgres-rls-and-data-access.md), [ADR-004 (Accepted)](004-sync-protocol-and-offline-engine.md), [ADR-005 (Accepted)](005-route-time-and-money-invariants.md), [ADR-006 (Accepted)](006-offline-security-and-private-vault-storage.md), [Reliability Contracts](../reliability-contracts.md), [R1.2 Execute Solo Plan](../r1-2-execute-solo-implementation-plan.md) |

> [!IMPORTANT]
> **Epistemic Status — Proposed (Isolated `JOB-01` Accepted Locally; Production Promotion Pending)**:
> - **Isolated `JOB-01` Acceptance (`28be72d`)**: All 8 isolated `JOB-01` experiments (`EXP-JOB-01`–`EXP-JOB-08`) passed on real local PostgreSQL `17.11` (`travel_partner_test`) and were accepted locally at commit **`28be72d`** ([job-01-evidence.md](../spikes/job-01-evidence.md)), with zero production schema or code changes.
> - **Candidate 1 Recommendation Approved**: **Candidate 1** (`tp_worker` + 5 `tp_migrator`-owned `SECURITY DEFINER` SQL functions) is the approved technical recommendation.
> - **Production Promotion & `R1.2-B0` Pending**: This ADR remains **`Proposed`** (not yet promoted to production `Accepted`), and `R1.2-B0` production deliverables (Migration `0008`, `infra/postgres/init/01-roles.sql`, production worker extensions, alerts, and runbooks) remain unimplemented until `R1.1-B7-B` physical Android verification signs off.

---

## 1. Context and Decision Drivers

`R1.2 Execute Solo` (and subsequent `R1.3` / `R2` slices) introduces time-triggered and event-triggered background workloads on top of TravelPartner's PostgreSQL 17 modular monolith:

1. **Timezone-Exact Trip Lifecycle Auto-Transitions (`BR-ST02`, `BR-ST03`, `AC-ST02`)**: Automatically transition `PLANNING -> ACTIVE` at `start_at_utc` and `ACTIVE -> COMPLETED` at `end_at_utc` (invariant to server/device timezones), emit commit-safe `xid8` `sync_changes` rows, record immutable `audit_events`, and recover cleanly from multi-day worker outages without duplicate transitions.
2. **Maintenance & Temporal Integrity Jobs (`ADR-004`, `ADR-005`, `BR-ST07`)**: Periodic `sync_changes` compaction advancing `sync_watermarks` strictly below `pg_snapshot_xmin(pg_current_snapshot())`, retention pruning (`idempotency_records` `>= 180d`, `outbox_messages`, `job_records`), 30-day soft-deleted Trip/Account purge, and non-destructive `tzdb_version` upgrade audits (`audit_tzdb_upgrade`).
3. **Notification & Reminder Deduplication Seam (`BR-08.3`, `BR-08.6`, `BR-08.7`, `BR-08.9`, `AC-08.6`)**: Guarantee at-least-once background dispatch collapses to zero duplicate user notifications, cancels superseded reminders when schedules/checklists/trips change, never back-fires past milestones, and excludes PII from notification payloads (consumed by `R1.3` / `R2`).
4. **Strict Least-Privilege RLS & Zero-AWS Pet-Project Economics (`ADR-003`)**: Must run on the existing PostgreSQL 17 + Python `travel-partner-worker` stack at `$0/month` extra infrastructure cost with zero `BYPASSRLS` on `tp_app` and zero exposure of private Vault/account secrets to system sweepers.

---

## 2. Options Considered

| Option | Summary | Key Trade-offs | Current Assessment |
| --- | --- | --- | --- |
| **Option A — Extend Existing PostgreSQL 17 Transactional Outbox + `FOR UPDATE SKIP LOCKED` Worker (`FND-08`) with Periodic Sweeper, Lease Heartbeat & Scoped Worker RLS** | Reuses verified `outbox_messages`, `job_records`, `OutboxDispatcher`, `JobRunner`, `WorkerRuntime`, and `WorkerMetrics`; adds delayed-job cancellation/superseding, a leader-safe `job_schedules` periodic sweeper, automatic lease renewal heartbeat, audited DLQ CLI, and least-privilege cross-account worker DB access. | Polling latency (`~1–2s` configurable) is higher than in-memory brokers, and high-throughput fan-out (`> 1,000` jobs/s) would eventually warrant partitioning or a dedicated broker — completely acceptable for R1/R2 Solo & small-group workloads with atomic single-DB ACID transactions, single-DB backup/PITR, and `$0` extra infra. | **Approved Technical Recommendation (`JOB-01` `28be72d`); Production Promotion Pending** |
| **Option B — Redis + Celery / ARQ / Dramatiq** | Adds Redis as a separate broker alongside PostgreSQL. | Loses single-transaction atomicity (still requires PostgreSQL `outbox_messages` to prevent dual-write loss!), adds Redis persistence/eviction failure modes, adds a second stateful store to backup/monitor, and duplicates already-built `FND-08` lease/DLQ machinery. | **Rejected for R1** |
| **Option C — Cloud Managed Queues / Schedulers (AWS SQS + EventBridge Scheduler / Cloud Tasks)** | Managed delayed delivery and retries. | Violates zero-AWS credit non-dependency and local-first zero-cloud parity; still requires transactional outbox in PostgreSQL for domain atomicity. | **Rejected for R1** |

---

## 3. Proposed Architectural Decisions (Evidenced in Isolated `JOB-01`; Pending Production Sign-Off)

### 3.1. Two-Stage Outbox, Delayed Execution & Cancellation / Superseding `[VERIFIED IN ISOLATED JOB-01 — PENDING PRODUCTION SIGN-OFF]`

- **Retain Verified `FND-08` Base**: Keep `outbox_messages` (durable domain intent written inside domain `SqlAlchemyUnitOfWork`) separated from `job_records` (executable lease-fenced queue claimed via `FOR UPDATE SKIP LOCKED` with `lease_token` fencing and exponential backoff + `[0, 0.25)` crypto jitter).
- **Proposed State Expansion (Migration `0008`)**:
  - `outbox_messages.status`: `PENDING | DISPATCHED | CANCELLED` (with `cancelled_at` invariant).
  - `job_records.status`: `PENDING | LEASED | SUCCEEDED | DEAD_LETTER | CANCELLED | DISCARDED` (distinguishing automatic domain superseding `CANCELLED` from operator-audited poison-pill retirement `DISCARDED`).
- **Revision-Scoped Deduplication & Stale-Intent Guard**:
  - Scheduled boundary jobs use monotonic keys incorporating aggregate version or boundary epoch (e.g., `trip.lifecycle:<trip_id>:<target_status>:<boundary_utc_iso>:<trip_version>`), so moving a trip's dates away and later back never collides with a prior `CANCELLED`/`SUCCEEDED` key.
  - When a Trip's boundaries change (`BR-ST08`), returns to `Exploring` (`BR-ST04`), or is `CANCELLED` (`BR-ST05`), the same domain UoW marks prior `PENDING` boundary jobs `CANCELLED` AND enqueues the replacement intent.
  - As defense-in-depth, every lifecycle handler locks the target `Trip` row (`SELECT ... FOR UPDATE`) and re-evaluates `compute_effective_trip_state(stored_state, start_boundary, end_boundary, now_utc)` before mutating — any stale or already-applied intent commits cleanly as an idempotent no-op.

### 3.2. Least-Privilege Worker Credential, `DbActorContext` & RLS Strategy `[ISOLATED JOB-01 ACCEPTED (28be72d) — CANDIDATE 1 APPROVED RECOMMENDATION; PRODUCTION PROMOTION PENDING]`

`DbActorContext` (`backend/src/travel_partner/platform/uow.py:67-71`) explicitly enforces separation between user and system identities (`ActorType.SYSTEM` rejects any non-null `account_id` and requires `actor_id` with prefix `sys:`). Furthermore, running the worker as `tp_app` with an account-scoped `DbActorContext` would grant access to every table readable by `tp_app` under that account (`places`, `account_sessions`, `trip_wishlist_items`, and future `vault_*`), violating private-table isolation.

Therefore, `ADR-007` mandates a **dedicated third PostgreSQL runtime role `tp_worker`** (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS`, configured via its own worker DB credential — never `tp_app` and never `tp_migrator`) with **zero `ALTER DEFAULT PRIVILEGES` catch-all grants** and **zero table grants on private/auth/Vault tables** (`places`, `account_sessions`, `accounts`, `trip_wishlist_items`, or future `vault_*`). Every worker transaction binds strictly **`DbActorContext.system(component="<worker_component>")`** (`app.actor_type = 'system'`, `app.actor_id = 'sys:<component>'`, `app.account_id = ''`) and records `audit_events` with `actor_type = 'system'` and `actor_id = 'sys:<component>'`.

Two allowlist-only database enforcement models for `tp_worker` will be empirically benchmarked and negative-tested in `EXP-JOB-01`:

- **Candidate 1 (Preferred — `tp_worker` + `tp_migrator`-Owned Narrow `SECURITY DEFINER` SQL Functions Covering All 4 Scheduled Jobs)**:
  - `tp_worker` holds explicit table DML **only** on queue/schedule/audit tables (`SELECT, INSERT, UPDATE` on `outbox_messages`, `job_records`, `job_schedules`; append-only `SELECT, INSERT` on `audit_events`; `SELECT` on `alembic_version`) and **zero direct table privileges** on `trips`, `trip_plans`, `sync_changes`, `sync_watermarks`, `idempotency_records`, `places`, `account_sessions`, `accounts`, `trip_wishlist_items`, or future `vault_*`.
  - `tp_worker` holds `EXECUTE` **only** on 5 narrowly scoped, `tp_migrator`-owned `SECURITY DEFINER` functions (`SET search_path = pg_catalog, public`; `REVOKE ALL ON FUNCTION ... FROM PUBLIC, tp_app`; each verifying `current_setting('app.actor_type', true) = 'system'` and `current_setting('app.actor_id', true) LIKE 'sys:%'`):
    1. `worker_discover_due_trip_transitions(p_now timestamptz, p_limit int)` — returns strictly non-PII tuples `(trip_id, owner_account_id, scope_id, status, start_at_utc, end_at_utc, version)` for active, non-deleted trips whose boundary elapsed.
    2. `worker_apply_trip_lifecycle_transition(p_trip_id uuid, p_expected_version int, p_new_status text, p_origin_op_id text, p_now timestamptz, p_actor_id text)` — locks `public.trips FOR UPDATE`, re-verifies non-deleted active ownership and valid transition (`PLANNING -> ACTIVE`, `ACTIVE -> COMPLETED`, or outage catch-up `PLANNING -> COMPLETED`), increments `trips.version`, appends `sync_changes` (`entity_type = 'trip'`, `origin_operation_id = p_origin_op_id`), and inserts an immutable `audit_events` row (`actor_type = 'system'`, `actor_id = p_actor_id`) atomically.
    3. `worker_compact_sync_changes(p_retention_cutoff timestamptz)` — validates `new_min_xid < LEAST(pg_snapshot_xmin(pg_current_snapshot()), MIN(commit_xid) WHERE occurred_at >= p_retention_cutoff)` (protecting live retention-window rows against clock skew, as discovered and verified in `EXP-JOB-07`), enforces the `ADR-004` tombstone retention invariant, and advances `sync_watermarks`.
    4. `worker_list_plans_for_tzdb_audit(p_current_tzdb_version text, p_limit int)` — read-only discovery returning strictly `(plan_id, trip_id, scope_id, plan_revision, materialized_events_json)` for active non-deleted plans containing materialized temporal events whose recorded `tzdb_version <> p_current_tzdb_version` (zero titles, notes, bookings PII, or places; non-mutating, followed by system `audit_events` + outbox notification intent when findings exist).
    5. `worker_purge_expired_operational_records(p_now timestamptz, p_queue_retention_days int, p_batch_limit int)` — bounded operational retention deletion strictly limited to:
       - `public.idempotency_records WHERE expires_at < p_now` (preserving the `>= 180 days` DB CHECK constraint),
       - `public.outbox_messages WHERE status IN ('DISPATCHED', 'CANCELLED') AND COALESCE(dispatched_at, cancelled_at) < p_now - make_interval(days => p_queue_retention_days)`, and
       - `public.job_records WHERE status IN ('SUCCEEDED', 'CANCELLED', 'DISCARDED') AND updated_at < p_now - make_interval(days => p_queue_retention_days)`.
       - Never deletes `PENDING`/`LEASED`/`DEAD_LETTER` jobs, never deletes `< 180d` `idempotency_records`, and never updates or deletes `audit_events`.
- **Candidate 2 (`tp_worker` + Explicit Allowlisted Column/Table Grants & `TO tp_worker` RLS Policies Covering All 4 Scheduled Jobs)**:
  - `tp_worker` receives explicit allowlisted grants and narrow `TO tp_worker` RLS policies **only** on: `trips` (column-scoped lifecycle columns excluding `notes`), `sync_changes` (`SELECT, INSERT, DELETE` for emission & compaction), `sync_watermarks` (`SELECT, UPDATE`), `trip_plans` (column-scoped read-only `SELECT (id, trip_id, scope_id, plan_revision, materialized_events_json)` for `tzdb` audit), and operational purge tables `idempotency_records` (`SELECT, DELETE`), `outbox_messages` (`SELECT, INSERT, UPDATE, DELETE`), and `job_records` (`SELECT, INSERT, UPDATE, DELETE`), plus append-only `SELECT, INSERT` on `audit_events` (`REVOKE UPDATE, DELETE, TRUNCATE`). Retains explicit **`REVOKE ALL` (zero privileges)** on `places`, `account_sessions`, `accounts`, `trip_wishlist_items`, and future `vault_*`.
- **Explicit Deferral of Hard Trip/Account Cascade Purge to `R1.3` / `DOC-01`**:
  - Irreversible 30-day hard deletion of soft-deleted `trips` and `accounts` (`BR-ST07`, `BR-ACC04`) must coordinate private Vault object deletion (`AuthorizedStorageService`, `DOC-01`) and durable deletion tombstones (`failure-recovery.md` §8) so restoring an older backup cannot resurrect purged objects. Therefore, `tp_worker` holds **zero `DELETE` privileges on `trips`, `accounts`, or domain child tables in `R1.2`**; irreversible Trip/Account hard-purge is explicitly deferred to **`R1.3` / `DOC-01`** while `R1.2` manages 30-day soft-delete trash/restore state.
- **Mandatory Negative-Test & Maintenance Execution Gate (`EXP-JOB-01` & `EXP-JOB-07`)**: Under whichever candidate is selected, `JOB-01` must prove: (a) `tp_worker` executes all 4 `R1.2` scheduled operations (`trip.lifecycle`, `sync.changes.compact`, `temporal.tzdb_upgrade_audit`, and `retention.purge_expired_operational_records` while preserving non-expired `< 180d` idempotency rows and `PENDING`/`DEAD_LETTER` jobs), (b) `tp_worker` receives PostgreSQL `42501 insufficient_privilege` when querying private tables (`places`, `account_sessions`, `accounts`, `trip_wishlist_items` — plus direct `trips`/`trip_plans`/`sync_changes`/`idempotency_records` under Candidate 1 — and `UPDATE`/`DELETE` on `audit_events`) **both unscoped AND after explicitly setting `SET LOCAL app.account_id = '<victim_account_uuid>'; SET LOCAL app.actor_type = 'account'`**, and (c) `tp_app` has `0` `EXECUTE` grants on worker `SECURITY DEFINER` functions and `0` `BYPASSRLS` attributes.

### 3.3. Periodic Sweeper & Outage Catch-Up Coordination `[VERIFIED IN ISOLATED JOB-01 — PENDING PRODUCTION SIGN-OFF]`

- Add a lightweight `public.job_schedules` table (`schedule_key UNIQUE`, `job_type`, `interval_seconds`, `next_run_at`, `lease_token`, `lease_expires_at`, `enabled`) polled by a third worker stage (`scheduler`) using `FOR UPDATE SKIP LOCKED` (zero external cron daemon required; multi-replica safe).
- Initial R1.2 periodic schedules:
  1. `trip.lifecycle.catchup_sweep` (every `60s`): discovers due `PLANNING -> ACTIVE` and `ACTIVE -> COMPLETED` transitions (handling multi-day outages where a trip transitions directly `PLANNING -> COMPLETED` with complete auditability).
  2. `sync.changes.compact` (daily): advances `sync_watermarks` strictly `< pg_snapshot_xmin(pg_current_snapshot())` while keeping tombstone retention `>=` change-feed retention (`ADR-004`).
  3. `temporal.tzdb_upgrade_audit` (on startup / daily when `tzdata.IANA_VERSION` changes): discovers outdated plans via `worker_list_plans_for_tzdb_audit` (or Candidate 2 column-scoped read) and runs `audit_tzdb_upgrade` non-destructively (`ADR-005`).
  4. `retention.purge_expired_operational_records` (daily): bounded operational pruning via `worker_purge_expired_operational_records` (or Candidate 2 scoped deletes) for expired `idempotency_records` (`expires_at < now()`, preserving `>= 180d`) and aged terminal `DISPATCHED`/`CANCELLED` `outbox_messages` & `SUCCEEDED`/`CANCELLED`/`DISCARDED` `job_records`. *(Irreversible 30-day soft-deleted Trip/Account cascade purge is explicitly deferred to `R1.3` / `DOC-01` where coordinated Vault object deletion and tombstones are introduced.)*

### 3.4. Automatic Lease Heartbeat & Graceful `SIGTERM` Draining `[VERIFIED IN ISOLATED JOB-01 — PENDING PRODUCTION SIGN-OFF]`

- Long-running handlers opt in (or `JobRunner.execute_claimed_job()` automatically runs a supervised heartbeat coroutine every `lease_seconds / 3`) calling `JobRunner.renew_lease(job_id, lease_token)`.
- If `renew_lease()` returns `False` (lease lost/fenced), the heartbeat immediately cancels the active handler task to minimize wasted work and duplicate side effects.
- `JobRunner.run_batch()` accepts `stop_event: asyncio.Event | None` and exits cleanly between execution slots when `SIGTERM`/`SIGINT` arrives so container restarts drain gracefully without starting new slots.

### 3.5. Notification & Reminder Deduplication Seam (`R1.3` / `R2` Contract) `[VERIFIED IN ISOLATED JOB-01 — R1.3/R2 DELIVERY CONTRACT]`

- **Generation-Aware Deterministic Deduplication Key (`BR-08.7`, `AC-08.6`)**:
  `notify:<channel>:<recipient_account_id>:<source_entity_type>:<source_entity_id>:<milestone_kind>:<occurrence_utc_iso>:gen<schedule_generation>`
  - `schedule_generation` is a monotonic positive integer derived from the source aggregate's authoritative version or explicit `reminder_schedule_generation` counter incremented on every schedule/date/deadline edit.
  - **Rescheduling (`A -> B -> A`) Safety**: Because `OutboxWriter.enqueue()` uses append-only `INSERT ... ON CONFLICT (dedup_key) DO NOTHING`, omitting a generation discriminator would cause moving a milestone from `A` (`gen1`) -> `B` (`gen2`, cancelling `gen1`) -> back to `A` (`gen3`) to collide silently with the `CANCELLED` `gen1` row and suppress the replacement notification. Including `:gen<schedule_generation>` ensures:
    1. Duplicate retries of the **same** source mutation carry the identical `:gen<N>` and still deduplicate cleanly (`0` double notifications),
    2. Returning to a previously cancelled timestamp `A` emits a fresh `:gen3` row without mutating or deleting historical `CANCELLED` outbox/job rows, and
    3. Any stale in-flight handler verifies `current_source_generation == payload.schedule_generation` before delivery so superseded generations always no-op safely.
- **Mutation & Cancellation Rules (`BR-08.3`, `BR-08.9`, `AC-08.2`, `AC-08.3`)**:
  - Any edit to a trip boundary, checklist due date/completion, or booking time marks prior `PENDING` outbox/job rows `CANCELLED` in the same domain UoW and schedules only strictly future milestones (`occurrence_utc > server_now`, zero back-firing of past `T-30`/`T-7` milestones).
- **Zero-PII Payload Rule (`BR-08.6`, `NFR-32`)**:
  - Outbox/job notification payloads carry only opaque IDs, `schedule_generation`, milestone kind, and safe localized template keys — never passport numbers, confirmation codes, personal notes, or sensitive filenames.

### 3.6. Operational DLQ Tooling & Standing Visibility `[VERIFIED IN ISOLATED JOB-01 — PENDING PRODUCTION SIGN-OFF]`

- Register `("worker.job.replay", "job")` and `("worker.job.discard", "job")` in an explicit operator authorization policy and expose a sanitized CLI (`travel-partner-worker dlq list|replay|discard`) writing mandatory `audit_events` rows.
- Add standing `WorkerMetrics` gauges (`job_dead_letter_count`, `job_leased_active`, `job_scheduled_future`, `trip_lifecycle_overdue_count`, `trip_lifecycle_transition_lag_seconds`), a dedicated loopback `/health/live` handler on `WorkerMetricsServer`, and Grafana alerts for `tp-worker-target-down`, persistent `job_dead_letter_count > 0`, and `trip_lifecycle_overdue_count > 0`.

---

## 4. Verification Evidence & Production Acceptance Checklist (`ADR-007`)

All 8 isolated `JOB-01` experiments have been executed and passed against local PostgreSQL `17.11` (`travel_partner_test`) in [engineering/spikes/job-01-evidence.md](../spikes/job-01-evidence.md). Promotion of this ADR to `Accepted` remains gated on technical review sign-off and `R1.1-B7-B` completion:

- [x] **Worker Credential, `DbActorContext.system`, Maintenance Jobs & Private-Table Denial (`EXP-JOB-01`)**: Dedicated `tp_worker` role under **both** Candidate 1 (5 `tp_migrator`-owned `SECURITY DEFINER` SQL functions — **recommended**) and Candidate 2 (allowlisted column/table grants + `TO tp_worker` RLS) empirically verified across all 4 R1.2 scheduled jobs, including `42501 insufficient_privilege` negative tests **both unscoped and with `SET LOCAL app.account_id = '<victim_uuid>'`** plus `tp_app` `42501` denial across **all 5** worker functions and `0` `BYPASSRLS` grants.
- [x] **Retry, Backoff & Poison-Pill Non-Blocking (`EXP-JOB-02`)**: Verified under 20-job mixed failure workload with sanitized error summaries (`0` credential/PII leaks).
- [x] **Reschedule Superseding (`A -> B -> A`), Cancellation & Generation-Aware Notification Dedup (`EXP-JOB-03`)**: Verified across `A -> B -> A` date/deadline shifts for **both** trip lifecycle boundary jobs and `:gen<schedule_generation>` notification/reminder intents (including claiming `gen1`, durably rescheduling to `gen3` in PostgreSQL, verifying the DB-backed generation check stops stale `gen1` with `0` side effects, and proving `gen3` at time `A` is not suppressed), aggregate-scoped `dedup_prefix=None` cancellation of Trip + Reminder intents without affecting unrelated aggregates, and duplicate same-generation retries.
- [x] **Delayed Future Job Isolation (`EXP-JOB-04`)**: Verified with `500` future jobs + `20` due jobs causing zero starvation and zero false-positive stale-queue alerts.
- [x] **Audited DLQ CLI Replay & Terminal Discard (`EXP-JOB-05`)**: Verified fail-closed unauthorized rejection (`403`) + atomic `audit_events` recording on replay and `DISCARDED` terminal retirement.
- [x] **Multi-Process `SIGKILL` + Supervised Heartbeat + OS Signal Drain (`EXP-JOB-06`)**: Verified across real OS worker subprocesses with handler duration `> 2x lease_seconds` (`>= 2` renewals), `< 1s` handler cancellation & join with `0` post-loss side effects on lease theft / renewal exception / renewal timeout / outer-caller cancellation, abrupt `SIGKILL` recovery with `0` duplicate side effects, and real OS stop-signal single-slot drain (`CTRL_BREAK_EVENT` / `SIGBREAK` on Windows host wired to the same signal handler that binds `SIGTERM`/`SIGINT`; native POSIX `SIGTERM` delivery runs on Linux CI in `R1.2-B0`).
- [x] **Multi-Day Outage Lifecycle Catch-Up, Boundary Guard, `xid8` Compaction & `tzdb` Audit (`EXP-JOB-07`)**: Verified negative rejection of premature `PLANNING -> COMPLETED` before `end_at_utc`, 6-day outage (`PLANNING -> ACTIVE`, direct `PLANNING -> COMPLETED`, `ACTIVE -> COMPLETED`, `EXPLORING` untouched), concurrent sweepers (`0` duplicates), `sync_watermarks < LEAST(safe_xmin, min_live_xid)` compaction preserving tombstones & live rows, and non-destructive `audit_tzdb_upgrade`.
- [x] **Standing Gauges, Alerts & Cardinality Budget (`EXP-JOB-08`)**: Verified across live loopback `/metrics` & `/health/live`, restart DLQ persistence, `0` high-cardinality ID labels, and `0` log secret leaks.
- [x] **Isolated `JOB-01` Local Review & Candidate 1 Recommendation (`28be72d`)**: Independent review accepted isolated `JOB-01` at `28be72d` (`52` PostgreSQL integration tests + `12` proxy/architecture/operational tests) and approved **Candidate 1** (`tp_worker` + 5 `tp_migrator`-owned `SECURITY DEFINER` SQL functions) as the technical recommendation.
- [ ] **`ADR-007` Production Promotion & `R1.1-B7-B` Entry Gate (`Pending`)**: Formal production promotion of `ADR-007` from `Proposed` to `Accepted` after `R1.1-B7-B` physical Android sign-off, followed by `R1.2-B0` production implementation (Migration `0008`, `infra/postgres/init/01-roles.sql`, worker runtime extensions, runbooks, and alerts — all currently unimplemented).

---

## 5. Rollback & Exit Path

Because `JOB-01` extends the existing PostgreSQL 17 `outbox_messages` / `job_records` schema behind the provider-neutral `OutboxWriter` and `JobHandler` ports (`core/ports.py`), migrating high-volume asynchronous execution to a dedicated broker (e.g., Redis Streams, NATS JetStream, or SQS) in a future commercial scale phase requires swapping only the dispatcher/runner transport layer while preserving transactional outbox writes, handler idempotency keys, and `audit_events` unchanged.
