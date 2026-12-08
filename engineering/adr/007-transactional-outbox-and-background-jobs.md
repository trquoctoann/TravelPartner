# ADR-007: Transactional Outbox, Background Jobs & Notification Deduplication (`JOB-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-08` / `v0.1` *(Initial Evidence-Qualified Draft)* |
| Status | **Draft — Pending `JOB-01` Spike Execution Evidence** *(RESERVED ADR-007 SLOT; NOT YET ACCEPTED; DO NOT CLAIM `JOB-01` HAS PASSED)* |
| Owners | Backend + Technical Architect + Operations |
| Spike Plan | `JOB-01` — [JOB-01 Gap Analysis & Bounded Spike Plan](../spikes/job-01-plan.md) *(evidence report `job-01-evidence.md` pending execution)* |
| Related | [ADR-003 (Accepted)](003-postgres-rls-and-data-access.md), [ADR-004 (Accepted)](004-sync-protocol-and-offline-engine.md), [ADR-005 (Accepted)](005-route-time-and-money-invariants.md), [ADR-006 (Accepted)](006-offline-security-and-private-vault-storage.md), [Reliability Contracts](../reliability-contracts.md), [R1.2 Execute Solo Plan](../r1-2-execute-solo-implementation-plan.md) |

> [!WARNING]
> **Epistemic Status — Draft Only (Unverified Decisions Explicitly Labeled)**:
> Foundation `FND-08` already verified the base `outbox_messages` + `job_records` + `FOR UPDATE SKIP LOCKED` lease-fenced runner (`backend/src/travel_partner/platform/outbox.py`). However, **`JOB-01` spike experiments (`EXP-JOB-01`–`EXP-JOB-08`) have NOT been executed yet**. Every proposed extension below marked **`[UNVERIFIED — PENDING JOB-01]`** requires real PostgreSQL 17 execution evidence before this ADR can be promoted to `Accepted` and before `R1.2` background-job implementation begins.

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
| **Option A — Extend Existing PostgreSQL 17 Transactional Outbox + `FOR UPDATE SKIP LOCKED` Worker (`FND-08`) with Periodic Sweeper, Lease Heartbeat & Scoped Worker RLS** | Reuses verified `outbox_messages`, `job_records`, `OutboxDispatcher`, `JobRunner`, `WorkerRuntime`, and `WorkerMetrics`; adds delayed-job cancellation/superseding, a leader-safe `job_schedules` periodic sweeper, automatic lease renewal heartbeat, audited DLQ CLI, and least-privilege cross-account worker DB access. | Polling latency (`~1–2s` configurable) is higher than in-memory brokers, and high-throughput fan-out (`> 1,000` jobs/s) would eventually warrant partitioning or a dedicated broker — completely acceptable for R1/R2 Solo & small-group workloads with atomic single-DB ACID transactions, single-DB backup/PITR, and `$0` extra infra. | **Proposed Direction** *(pending `JOB-01` proof)* |
| **Option B — Redis + Celery / ARQ / Dramatiq** | Adds Redis as a separate broker alongside PostgreSQL. | Loses single-transaction atomicity (still requires PostgreSQL `outbox_messages` to prevent dual-write loss!), adds Redis persistence/eviction failure modes, adds a second stateful store to backup/monitor, and duplicates already-built `FND-08` lease/DLQ machinery. | **Rejected for R1** |
| **Option C — Cloud Managed Queues / Schedulers (AWS SQS + EventBridge Scheduler / Cloud Tasks)** | Managed delayed delivery and retries. | Violates zero-AWS credit non-dependency and local-first zero-cloud parity; still requires transactional outbox in PostgreSQL for domain atomicity. | **Rejected for R1** |

---

## 3. Proposed Architectural Decisions (Explicitly Evidence-Qualified)

### 3.1. Two-Stage Outbox, Delayed Execution & Cancellation / Superseding `[UNVERIFIED — PENDING JOB-01]`

- **Retain Verified `FND-08` Base**: Keep `outbox_messages` (durable domain intent written inside domain `SqlAlchemyUnitOfWork`) separated from `job_records` (executable lease-fenced queue claimed via `FOR UPDATE SKIP LOCKED` with `lease_token` fencing and exponential backoff + `[0, 0.25)` crypto jitter).
- **Proposed State Expansion (Migration `0008`)**:
  - `outbox_messages.status`: `PENDING | DISPATCHED | CANCELLED` (with `cancelled_at` invariant).
  - `job_records.status`: `PENDING | LEASED | SUCCEEDED | DEAD_LETTER | CANCELLED | DISCARDED` (distinguishing automatic domain superseding `CANCELLED` from operator-audited poison-pill retirement `DISCARDED`).
- **Revision-Scoped Deduplication & Stale-Intent Guard**:
  - Scheduled boundary jobs use monotonic keys incorporating aggregate version or boundary epoch (e.g., `trip.lifecycle:<trip_id>:<target_status>:<boundary_utc_iso>:<trip_version>`), so moving a trip's dates away and later back never collides with a prior `CANCELLED`/`SUCCEEDED` key.
  - When a Trip's boundaries change (`BR-ST08`), returns to `Exploring` (`BR-ST04`), or is `CANCELLED` (`BR-ST05`), the same domain UoW marks prior `PENDING` boundary jobs `CANCELLED` AND enqueues the replacement intent.
  - As defense-in-depth, every lifecycle handler locks the target `Trip` row (`SELECT ... FOR UPDATE`) and re-evaluates `compute_effective_trip_state(stored_state, start_boundary, end_boundary, now_utc)` before mutating — any stale or already-applied intent commits cleanly as an idempotent no-op.

### 3.2. Least-Privilege Worker DB Access Under `ADR-003` RLS `[UNVERIFIED — PENDING JOB-01]`

`tp_app` enforces fail-closed `app.account_id` RLS and intentionally sees `0` rows when `DbActorContext.system()` runs (`app.account_id = ""`). Two least-privilege candidates will be tested and decided in `EXP-JOB-01`:

- **Candidate 1 (Preferred — Scoped `SECURITY DEFINER` Discovery + Per-Account `DbActorContext`)**:
  - Worker stays on a non-`BYPASSRLS` role (`tp_app` or dedicated `tp_worker` without DDL).
  - A narrow, `tp_migrator`-owned `SECURITY DEFINER` function (`SET search_path = pg_catalog, public`) returns **strictly non-PII discovery tuples** `(trip_id, owner_account_id)` for due transitions (`WHERE status IN ('PLANNING','ACTIVE') AND deleted_at IS NULL AND ((status='PLANNING' AND start_at_utc <= now()) OR (status='ACTIVE' AND end_at_utc <= now())) LIMIT :batch`).
  - For each discovered `(trip_id, owner_account_id)`, the worker opens a short per-trip `SqlAlchemyUnitOfWork` with `DbActorContext(account_id=owner_account_id)` under normal `tp_app` RLS, locks the single `trips` row `FOR UPDATE`, applies the validated state transition, emits `sync_changes` (`origin_operation_id = 'sys:trip.lifecycle:...'`), and writes an immutable `audit_events` row (`actor_type = 'system'`, `actor_id = 'sys:trip_lifecycle_worker'`).
  - Compaction calls a separate `SECURITY DEFINER` function that validates `new_min_xid < pg_snapshot_xmin(pg_current_snapshot())` and preserves tombstone retention before updating `sync_watermarks`.
- **Candidate 2 (Dedicated `tp_worker` Role with Explicit `TO tp_worker` RLS Policies)**:
  - Provisions a third non-superuser, non-DDL role `tp_worker` granted narrow `SELECT/UPDATE` on `trips` (status/version only), `INSERT` on `sync_changes` & `audit_events`, and `UPDATE` on `sync_watermarks`, while explicitly denied access to `places`, `account_sessions`, and future `vault_*` tables.
- **Decision Gate**: `EXP-JOB-01` must verify security boundaries, migration complexity, and testability of Candidate 1 vs Candidate 2 before selecting one in `ADR-007` `v1.0`.

### 3.3. Periodic Sweeper & Outage Catch-Up Coordination `[UNVERIFIED — PENDING JOB-01]`

- Add a lightweight `public.job_schedules` table (`schedule_key UNIQUE`, `job_type`, `interval_seconds`, `next_run_at`, `lease_token`, `lease_expires_at`, `enabled`) polled by a third worker stage (`scheduler`) using `FOR UPDATE SKIP LOCKED` (zero external cron daemon required; multi-replica safe).
- Initial R1.2 periodic schedules:
  1. `trip.lifecycle.catchup_sweep` (every `60s`): discovers due `PLANNING -> ACTIVE` and `ACTIVE -> COMPLETED` transitions (handling multi-day outages where a trip transitions directly `PLANNING -> COMPLETED` with complete auditability).
  2. `sync.changes.compact` (daily): advances `sync_watermarks` strictly `< pg_snapshot_xmin(pg_current_snapshot())` while keeping tombstone retention `>=` change-feed retention (`ADR-004`).
  3. `temporal.tzdb_upgrade_audit` (on startup / daily when `tzdata.IANA_VERSION` changes): runs `audit_tzdb_upgrade` non-destructively (`ADR-005`).
  4. `retention.purge_expired` (daily): prunes expired `idempotency_records` (`> 180d`), aged `DISPATCHED`/`SUCCEEDED` rows, and 30-day soft-deleted trips/accounts (`BR-ST07`, `BR-ACC04`).

### 3.4. Automatic Lease Heartbeat & Graceful `SIGTERM` Draining `[UNVERIFIED — PENDING JOB-01]`

- Long-running handlers opt in (or `JobRunner.execute_claimed_job()` automatically runs a supervised heartbeat coroutine every `lease_seconds / 3`) calling `JobRunner.renew_lease(job_id, lease_token)`.
- If `renew_lease()` returns `False` (lease lost/fenced), the heartbeat immediately cancels the active handler task to minimize wasted work and duplicate side effects.
- `JobRunner.run_batch()` accepts `stop_event: asyncio.Event | None` and exits cleanly between execution slots when `SIGTERM`/`SIGINT` arrives so container restarts drain gracefully without starting new slots.

### 3.5. Notification & Reminder Deduplication Seam (`R1.3` / `R2` Contract) `[UNVERIFIED — DESIGN CONTRACT]`

- **Deterministic Deduplication Key (`BR-08.7`, `AC-08.6`)**:
  `notify:<channel>:<recipient_account_id>:<source_entity_type>:<source_entity_id>:<milestone_kind>:<occurrence_utc_iso>`
- **Mutation & Cancellation Rules (`BR-08.3`, `BR-08.9`, `AC-08.2`, `AC-08.3`)**:
  - Any edit to a trip boundary, checklist due date/completion, or booking time cancels pending superseded notification jobs in the same domain UoW and schedules only strictly future milestones (`occurrence_utc > server_now`, zero back-firing of past `T-30`/`T-7` milestones).
- **Zero-PII Payload Rule (`BR-08.6`, `NFR-32`)**:
  - Outbox/job notification payloads carry only opaque IDs, milestone kind, and safe localized template keys — never passport numbers, confirmation codes, personal notes, or sensitive filenames.

### 3.6. Operational DLQ Tooling & Standing Visibility `[UNVERIFIED — PENDING JOB-01]`

- Register `("worker.job.replay", "job")` and `("worker.job.discard", "job")` in an explicit operator authorization policy and expose a sanitized CLI (`travel-partner-worker dlq list|replay|discard`) writing mandatory `audit_events` rows.
- Add standing `WorkerMetrics` gauges (`job_dead_letter_count`, `job_leased_active`, `job_scheduled_future`, `trip_lifecycle_overdue_count`, `trip_lifecycle_transition_lag_seconds`), a dedicated loopback `/health/live` handler on `WorkerMetricsServer`, and Grafana alerts for `tp-worker-target-down`, persistent `job_dead_letter_count > 0`, and `trip_lifecycle_overdue_count > 0`.

---

## 4. Unverified Decisions & Missing Evidence Checklist (Required to Accept `ADR-007`)

Do **not** change this ADR's status to `Accepted` until every item below is backed by observed local PostgreSQL 17 execution evidence in `engineering/spikes/job-01-evidence.md`:

- [ ] **Worker DB RLS Mechanism (`EXP-JOB-01`)**: Candidate 1 (`SECURITY DEFINER` discovery + per-account `DbActorContext`) vs Candidate 2 (`tp_worker` role) empirically benchmarked and negative-tested against private table access.
- [ ] **Retry, Backoff & Poison-Pill Non-Blocking (`EXP-JOB-02`)**: Verified under mixed failure workload with sanitized error summaries (`0` credential/PII leaks).
- [ ] **Reschedule Superseding, Cancellation & Notification Dedup Key (`EXP-JOB-03`)**: Verified across repeated Trip date shifts, `CancelTrip`, and duplicate notification intents.
- [ ] **Delayed Future Job Isolation (`EXP-JOB-04`)**: Verified with `500` future jobs + `20` due jobs causing zero starvation and zero false-positive stale-queue alerts.
- [ ] **Audited DLQ CLI Replay & Terminal Discard (`EXP-JOB-05`)**: Verified fail-closed unauthorized rejection + atomic `audit_events` recording on replay and discard.
- [ ] **Multi-Process `SIGKILL` + Lease Heartbeat + `SIGTERM` Drain (`EXP-JOB-06`)**: Verified across 2 real OS worker processes with handler duration `> 2x lease_seconds` and abrupt termination.
- [ ] **Multi-Day Outage Lifecycle Catch-Up & `xid8` Compaction (`EXP-JOB-07`)**: Verified across timezone/DST boundaries, direct `PLANNING -> COMPLETED` outage recovery, concurrent sweepers, and `sync_watermarks < safe_xmin`.
- [ ] **Standing Gauges, Alerts & Cardinality Budget (`EXP-JOB-08`)**: Verified across live `/metrics` scrape, worker restart persistence, and `0` high-cardinality ID labels.

---

## 5. Rollback & Exit Path

Because `JOB-01` extends the existing PostgreSQL 17 `outbox_messages` / `job_records` schema behind the provider-neutral `OutboxWriter` and `JobHandler` ports (`core/ports.py`), migrating high-volume asynchronous execution to a dedicated broker (e.g., Redis Streams, NATS JetStream, or SQS) in a future commercial scale phase requires swapping only the dispatcher/runner transport layer while preserving transactional outbox writes, handler idempotency keys, and `audit_events` unchanged.
