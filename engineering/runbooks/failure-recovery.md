# Failure Modes and Recovery Runbook (`FND-14`)

This runbook covers incident triage and safe recovery for each foundation failure mode across persistence, readiness, authentication, worker execution, idempotency, object storage, and observability.

## 1. Migration Failure and Schema Revision Mismatch

### Symptoms

- Alembic exits non-zero during `alembic upgrade head`.
- `GET /health/ready` returns HTTP `503` even though PostgreSQL is reachable (`schema_manifest` revision mismatch).

### Diagnosis

1. Check the active database revision using the isolated migrator role (from `backend/`):

```bash
export TP_DB_MIGRATOR_URL="postgresql+psycopg://tp_migrator:<password>@<host>:5432/<db>"
uv run --no-sync alembic current
```

2. Compare the revision against the build-packaged manifest in `backend/src/travel_partner/platform/schema_manifest.json` (`compatible_revisions` and `minimum_revision`).
3. Verify the failure reason:
   - Lock timeout / active blocking session on PostgreSQL.
   - Wrong role (`tp_app` and `tp_worker` cannot execute DDL; only `tp_migrator` owns `public` tables and worker `SECURITY DEFINER` functions).
   - Missing `tp_worker` role on an upgraded existing volume (Migration `20261209_0008` fails closed with PostgreSQL `42704` until `tp_worker` is bootstrapped via `python scripts/bootstrap_test_db.py --databases <db> --roles-only` or equivalent DBA role script).
   - Missing PostGIS extension or unbootstrapped database.

### Recovery

- **Do not** grant DDL privileges to `tp_app` or `tp_worker` and **do not** enable startup auto-migrations.
- **If Alembic failed mid-transaction**: PostgreSQL transactional DDL rolls back failed statements cleanly; resolve the lock/permission issue (or bootstrap missing `tp_worker`) and re-run `alembic upgrade head`.
- **If the DB revision is older than the new release manifest**: Complete `alembic upgrade head` before routing traffic to the new API/worker images.
- **Forward-only production repair vs fail-closed downgrade**: Never run destructive `alembic downgrade` in production. Migration `20261209_0008` includes an atomic fail-closed downgrade preflight that refuses downgrade whenever B0-only state exists (`CANCELLED` outbox/jobs, `DISCARDED` jobs, `trips.previous_status`, non-empty `trips.alert_settings_json`, or enabled/active `job_schedules`) rather than reviving or deleting work; Migrations `20261214_0010` and `20261215_0011` reversibly restore prior worker functions (and `0010` drops `tzdb_audit_checkpoints`) in isolated test cycles only. In production, pause affected schedules if needed, roll back the application/worker image, and prepare a forward-only corrective migration.

## 2. Readiness Failure and PostgreSQL Pool Exhaustion

### Symptoms

- `GET /health/live` returns `200`, while `GET /health/ready` returns `503` (`READINESS_UNWIRED` or `DEPENDENCY_UNAVAILABLE` without exposing internal DSN/SQL details).
- `db_pool_timeouts_total` increases or `db_pool_connections{state="checked_out"}` stays pinned at `TP_DB_POOL_SIZE + TP_DB_MAX_OVERFLOW`.

### Diagnosis

1. Distinguish configuration vs runtime failure:
   - `code="READINESS_UNWIRED"`: `TP_DATABASE_ENABLED=false` (expected only in local shell without DB).
   - `503 DEPENDENCY_UNAVAILABLE` with `TP_DATABASE_ENABLED=true`: PostgreSQL unreachable, exceeded `TP_READY_TIMEOUT_SECONDS` (default `2.0s`), `tp_app` auth failure, or schema revision mismatch.
2. Inspect sanitized API readiness logs (`{service="travel-partner-api"} | json | event=~"readiness\\..*"`, covering `readiness.db_timeout`, `readiness.db_failed`, `readiness.schema_missing`, and `readiness.schema_mismatch`) and Prometheus `db_pool_connections` / `db_pool_timeouts_total`.
3. Confirm no external HTTP/storage I/O is held inside an open `SqlAlchemyUnitOfWork` transaction.

### Recovery

- Restore PostgreSQL connectivity or credential validity (`TP_DATABASE_URL`), verify `tp_app` can connect with `SELECT 1`, and confirm `GET /health/ready` returns `200` before returning the instance to load balancing.
- Never replace failing readiness checks with a fake `200 OK` or include external OCR/map/email providers in global readiness.

## 3. OIDC / JWKS Outage and Key Rotation Failure

### Symptoms

- `GET /api/v1/me` (or protected endpoints) returns `503 AUTH_NOT_CONFIGURED`, `401 UNAUTHENTICATED`, or `503 DEPENDENCY_UNAVAILABLE`.
- `provider_requests_total{provider="jwks",outcome=~"timeout|transient_error|error"}` increases (`timeout` for request timeouts, `transient_error` for network/HTTP 5xx errors, `error` for non-200 HTTP 4xx or malformed JWKS payloads).

### Diagnosis

1. `503 AUTH_NOT_CONFIGURED`: `TP_AUTH_ENABLED=false` (local shell default; rejected at startup in `staging`/`production`).
2. `503 DEPENDENCY_UNAVAILABLE`: JWKS fetch failed or is currently inside the failed-fetch backoff cooldown (`TP_AUTH_JWKS_REFRESH_COOLDOWN_SECONDS`, default `30s`).
3. `401 UNAUTHENTICATED` across valid tokens after an IdP signing-key rotation:
   - Verify the IdP JWKS endpoint publishes the new `kid` with an allowed asymmetric algorithm (`TP_AUTH_ALGORITHMS`, default `ES256,RS256`; symmetric `HS*` and `none` are always rejected).
   - Check `TP_AUTH_ISSUER`, `TP_AUTH_AUDIENCE`, and `TP_AUTH_CLOCK_SKEW_SECONDS` (default `30s`, max `60s`).
   - Note that unknown-`kid` forced refreshes are rate-limited by `TP_AUTH_JWKS_REFRESH_COOLDOWN_SECONDS` (default `30s`) to prevent JWKS hammering on forged tokens, while normal cache expiry is `TP_AUTH_JWKS_TTL_SECONDS` (default `300s`).
4. Confirm tokens and `Authorization` headers do not appear anywhere in logs or Problem Details responses.

### Recovery

- Auth is strictly **fail-closed**: never disable verification or wire a test fake verifier into runtime.
- Restore reachability to `TP_AUTH_JWKS_URL` or fix issuer/audience configuration; once reachable, `JwksTokenVerifier` automatically refreshes keys on the next TTL/cooldown window.

## 4. Worker Stall, Crash Recovery, and Audited DLQ Operations

### Symptoms

- `tp-worker-target-down`, `tp-worker-scheduler-stale`, `tp-worker-dispatcher-stale`, `tp-worker-runner-stale`, `tp-worker-dead-letter-new`, `tp-worker-dead-letter-persistent`, or `tp-worker-lifecycle-overdue` fires.
- `outbox_pending_messages`, `job_pending`, `job_dead_letter_count`, or `trip_lifecycle_overdue_count` grows while `worker_jobs_total` stalls.

### Diagnosis

1. Separate the three worker stages:
   - **Scheduler stalled**: `queue_last_successful_poll_timestamp_seconds{stage="scheduler"}` stops advancing or due `enabled = true` `job_schedules` rows fail to advance `next_run_at`.
   - **Dispatcher stalled**: Executable `outbox_messages` rows stay `PENDING` while `queue_last_successful_poll_timestamp_seconds{stage="dispatcher"}` stops advancing. Note that declared deferred R1.3 reminder and tzdb-review intents (`reminder.*`, `temporal.tzdb_upgrade.review_required`) are intentionally held in `outbox_messages` and tracked separately on `outbox_deferred_held_messages{event_type}` rather than `outbox_pending_messages`.
   - **Runner stalled**: `job_records` rows stay `PENDING` (due, `available_at <= now()`) or `LEASED` past `lease_expires_at` while `queue_last_successful_poll_timestamp_seconds{stage="runner"}` stops advancing. Future-scheduled jobs (`job_scheduled_future`, `available_at > now()`) are intentionally excluded from due age.
2. Probe worker private liveness & metrics (`GET http://127.0.0.1:9101/health/live`, `GET http://127.0.0.1:9101/metrics`) and inspect sanitized dead-letter metadata via the authorized CLI (`travel-partner-worker dlq list`) rather than querying raw `payload_json`.
3. Check `last_error_code`:
   - `UNKNOWN_HANDLER`: A job was enqueued for a `job_type` not registered in the running worker build (quarantined immediately to `DEAD_LETTER`, never marked `SUCCEEDED`). Verify the worker image includes the `R1.2-B3` production handlers (`trip.lifecycle.transition`, `trip.lifecycle.catchup_sweep`, `sync.changes.compact`, `temporal.tzdb_upgrade_audit`, `retention.purge_expired_operational_records`) and that no unexpected unknown executable event type was enqueued.
   - Transient failures: Retried with exponential backoff + `[0, 0.25)` jitter up to `TP_WORKER_MAX_ATTEMPTS` (default `8`), then moved to `DEAD_LETTER`.
   - Lease-loss cancellations (`LEASE_SUPERSEDED`, `HEARTBEAT_TIMEOUT`, `HEARTBEAT_ERROR`): Supervised lease heartbeat lost ownership and cancelled the active handler before finalizing DB state; confirm DB health and lease duration (`TP_WORKER_LEASE_SECONDS`).

### Recovery

- **Hard worker crash (`SIGKILL` / OOM) or graceful `SIGTERM` drain**: On `SIGTERM`/`SIGINT`, `travel-partner-worker` stops claiming new scheduler, dispatcher, or runner slots and drains at most the active execution slot before closing DB pools and the private metrics server. After an abrupt `SIGKILL`, no manual lock cleanup is required: once `lease_expires_at <= now()` (default `TP_WORKER_LEASE_SECONDS=60`), healthy workers reclaim due `LEASED` rows via `FOR UPDATE SKIP LOCKED` with a new `lease_token`, or the expired-lease reaper moves exhausted jobs (`attempt_count >= max_attempts`) to `DEAD_LETTER`. Any late stale worker renew/ACK/retry/DLQ with an old `lease_token` updates `0` rows and is safely ignored.
- **Audited DLQ Inspection, Replay, and Terminal Discard (`travel-partner-worker dlq`)**:
  1. Authenticate in a trusted operator shell provisioned with `TP_DATABASE_URL` (`tp_worker` role), `TP_WORKER_OPERATOR_ALLOWLIST`, and `TP_WORKER_OPERATOR_IDENTITY` (arbitrary `--operator-id` flags without a matching server-configured `TP_WORKER_OPERATOR_IDENTITY` and allowlist entry fail closed with `403 FORBIDDEN`; ordinary customer API scopes are always denied).
  2. List sanitized dead-letter job metadata (never outputs raw `payload_json` or secrets):
     ```bash
     travel-partner-worker dlq list --limit 50
     ```
  3. **Replay** after fixing the root cause and confirming handler idempotency (atomically resets `status='PENDING'`, clears `dead_lettered_at`/`resolved_at`, and inserts immutable `audit_events` with `action='worker.job.dead_letter_replayed'`, trusted operator identity `sys:operator:<id>`, and sanitized `--reason`):
     ```bash
     travel-partner-worker dlq replay <job_uuid> --reason "Fixed upstream timeout; handler idempotent"
     ```
  4. **Terminal discard** when a dead-lettered job is permanently obsolete or superseded (atomically sets `status='DISCARDED'`, sets `resolved_at`, retains `dead_lettered_at`, and inserts immutable `audit_events` with `action='worker.job.dead_letter_discarded'` and mandatory sanitized `--reason`):
     ```bash
     travel-partner-worker dlq discard <job_uuid> --reason "Superseded by newer aggregate state"
     ```
  5. Never run direct ad-hoc `UPDATE job_records SET status='PENDING'` or `DELETE FROM job_records` SQL in production; doing so bypasses `WorkerOperatorPolicyAuthorizer`, breaks the immutable audit trail, and violates `tp_worker` least-privilege invariants.
- **Safe Schedule Pause, Rollback, and Maintenance Recovery (`R1.2-B3`)**:
  1. **Immediate single-schedule pause (audited, preserves `next_run_at`/leases)**:
     ```bash
     travel-partner-worker schedules list
     travel-partner-worker schedules pause <schedule_key> --reason "Pause during incident investigation"
     ```
     Supported canonical keys: `trip.lifecycle.catchup_sweep`, `sync.changes.compact`, `temporal.tzdb_upgrade_audit`, `retention.purge_expired_operational_records`.
  2. **Fleet-wide configuration rollback**: Set `TP_WORKER_ENABLED_SCHEDULES=none` (or omit the affected schedule key) and gracefully restart workers (`SIGTERM` drains the active slot cleanly). On startup, `sync_worker_schedules` reconciles `job_schedules.enabled` idempotently without resetting `next_run_at`, `last_run_at`, or active leases.
  3. **Maintenance job recovery**:
     - `trip.lifecycle.catchup_sweep`: Re-enable via config or `travel-partner-worker schedules enable trip.lifecycle.catchup_sweep --reason "..."`; bounded multi-page catch-up (`TP_WORKER_CATCHUP_PAGE_LIMIT`, continuation jobs) drains multi-day backlogs including direct `PLANNING -> COMPLETED` transitions safely.
     - `sync.changes.compact`: Compaction strictly respects both active snapshot `safe_xmin` and the minimum live-retention `xid8`; if compaction stalls due to a long-running snapshot transaction, clear the stalled reader and allow the next scheduled run (or replayed job) to advance `sync_watermarks`.
     - `temporal.tzdb_upgrade_audit`: Non-destructive; never mutates `trip_plans`. Step 3 holds canonical `FOR SHARE` locks (`trips` then `trip_plans`, sorted by `trip_id ASC`, migration `20261215_0011`) from recheck through checkpoint/outbox commit so concurrent user edits or trip cancellation/deletion serialize cleanly and never leave stale `PENDING` review intents; durable `(plan_id, plan_revision, audited_tzdb_version)` checkpoints in `tzdb_audit_checkpoints` ensure multi-page retries and restarts resume cleanly without duplicating `temporal.tzdb_upgrade.review_required` intents.
     - `retention.purge_expired_operational_records`: Purges only eligible expired operational rows in bounded batches while preserving `>=180d` idempotency, active/unresolved jobs, source-outbox FKs, domain data, and immutable `audit_events`. Never hard-purge Trips, Accounts, or Vault data from this job.

## 5. Idempotency Conflicts and Stuck `IN_PROGRESS` Leases

### Symptoms

- Clients receive HTTP `409 Conflict` with `code="IDEMPOTENCY_IN_PROGRESS"` (with `Retry-After` header) or `code="IDEMPOTENCY_MISMATCH"`.

### Diagnosis and Recovery

| Error Code | Cause | Operator / Client Action |
| --- | --- | --- |
| `409 IDEMPOTENCY_IN_PROGRESS` | Same `(actor_id, operation_id)` and matching fingerprint while original request is still executing or crashed before commit. | Safe to retry after `Retry-After`. If the original process hard-crashed, the row reclaims atomically with a new `lock_token` once `lease_expires_at <= now()`. |
| `409 IDEMPOTENCY_MISMATCH` | Same `(actor_id, operation_id)` reused with a different `command_type`, `schema_version`, `rule_set_version`, or canonical payload. | Client bug or invalid reuse — **do not delete the ledger row**. Client must generate a new `operation_id` for a distinct command. |
| `403 FORBIDDEN` on replay | Caller lost authorization since the original `COMPLETED` command. | Expected fail-closed behavior; authorization is always re-checked before returning persisted results. |

Do not manually delete `COMPLETED` `idempotency_records` rows before their 180-day retention expiry (`expires_at`), as doing so can allow offline retries (up to 120 days) to duplicate business effects.

## 6. Object Storage Outage and Suspected Private Exposure

### Symptoms

- Upload/head/download/signed-URL calls fail with `ObjectStorage` errors (`StorageTransientError`, `StorageConflictError`, `StorageIntegrityError`, `StorageTooLargeError`, `StoragePermissionDeniedError`, `StorageNotFoundError`, or `StorageUnsupportedCapabilityError`).
- Suspected accidental exposure of a private object or signed download URL.

### Outage Triage and Recovery

1. Check `provider_requests_total{provider=~"local|supabase|s3",outcome=~"transient_error|error|conflict|not_found"}` and Loki logs for `provider` + `outcome` / `exception_type` (response bodies and signed URLs are redacted).
2. **Never silently fall back** from `supabase` or `s3` to `local`. Keep errors explicit so clients retry cleanly.
3. For `local` storage only: verify disk space and write permissions on `TP_STORAGE_LOCAL_ROOT` (`tp_objects_data` in Compose). Failed uploads write into isolated staging temp files and are never promoted until byte size and SHA-256 match.
4. For `supabase` / `s3`: verify bucket existence, IAM role / service key validity, KMS key policy (if `TP_S3_SSE=aws:kms`), and private bucket policy.

### Suspected Exposure Response

1. **Understand signed-URL limits**: Presigned download URLs cannot be individually revoked once minted (and an in-flight download can continue past expiry). Mitigation relies on short TTL (`TP_STORAGE_SIGNED_URL_TTL_SECONDS`, `60`–`300s`) and authorized streaming for highly sensitive documents in future Vault slices.
2. Immediately revoke the compromised principal's session/permissions and audit `audit_events` for access history.
3. If credentials (Supabase storage key or IAM session) may have leaked, rotate credentials immediately per [Operational Guide — Secret Rotation](../operations-guide.md#7-secret-and-credential-rotation-hygiene) and verify bucket public-access blocks remain enforced.
4. Confirm no signed URLs, query signatures, or tokens leaked into logs (`Loki`, local JSONL files) or error payloads.

## 7. Loki, Alloy, or Log-File Failure

### Symptoms

- `tp-telemetry-target-down` fires, logs stop appearing in Grafana/Loki, or local log volume approaches capacity.

### Diagnosis and Recovery

1. **Verify app safety**: API and worker request paths never block synchronously on Loki HTTP push. If local JSONL file rotation fails (`OSError` / disk full), `RedactingRotatingFileHandler.handleError()` suppresses raw unsanitized log arguments on `stderr` so credentials cannot leak on failure.
2. **Verify authoritative audit**: Business/operational audit events live in PostgreSQL `audit_events`, completely independent of Loki availability.
3. Restore Loki/Alloy availability and disk headroom (see [Monitoring and Alerts Runbook — Telemetry Disk Pressure](monitoring-and-alerts.md#telemetry-disk-pressure)). Alloy resumes file tailing from persisted positions in `tp_alloy_data`.

## 8. Coordinated Backup and Restore Baseline (Pre-R1 Requirement)

Foundation currently provides local persistent Docker volumes (`tp_postgres_data`, `tp_objects_data`) and schema/tombstone seams, **not automated production backups**. Before Gate D (R1 Release), establish and rehearse a coordinated restore drill covering:

1. **Coordinated restore**: Restore PostgreSQL and private ObjectStorage together with matching configuration/encryption keys and verify `alembic current` matches `schema_manifest.json`.
2. **Deletion ledger & orphan reconciliation**: Apply deletion tombstones after restoring an older snapshot so purged accounts, trips, or Vault files cannot be resurrected, and reconcile orphan storage objects against database locators.
3. **Observability separation**: Treat Grafana/Prometheus/Loki data as ephemeral operational telemetry backed by Git-provisioned configs — never as a backup of product data.

Related operational documents:

- [Operational Guide](../operations-guide.md)
- [Monitoring and Alerts Runbook](monitoring-and-alerts.md)
- [Reliability Primitives Contracts](../reliability-contracts.md)
- [BASE-READY Evidence and Gate A Handoff](../base-ready-evidence.md)
