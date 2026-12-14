# Reliability Primitives Contracts (`FND-06`, `FND-07`, `FND-08`)

This document records the authoritative reliability contracts for the TravelPartner backend foundation before dependent persistence, idempotency, audit, and worker code is built.

## 1. Actor-Key Derivation (`actor_id`)

All idempotency scopes (`UNIQUE(actor_id, operation_id)`) and audit actor fields (`audit_events.actor_id`) use a server-derived canonical `actor_key`. Request bodies, headers, and `device_id` values are never trusted to choose `actor_id`.

| Actor Source | `actor_type` | Canonical `actor_id` Format | Invariants |
| --- | --- | --- | --- |
| Authenticated `Principal` with `internal_account_id` | `account` | `acct:<internal_account_id>` | Non-empty, no leading/trailing whitespace, no control characters, max 120 chars for the inner ID. Shared across all devices/sessions of the same internal account. |
| Authenticated `Principal` without `internal_account_id` | `external` | `ext:sha256:<hex>` where input is UTF-8 JSON array `[issuer, subject]` (`separators=(",", ":")`, `ensure_ascii=False`) | Bijective over arbitrary `(issuer, subject)` pairs (immune to delimiter collisions such as `\|` in `subject`), fixed 75-char length, avoids persisting raw IdP subjects that may resemble PII. |
| Internal worker / authorized maintenance action | `system` | `sys:<component>` | Reserved for non-user runtime/operator actors; cannot collide with `acct:` or `ext:` namespaces. |

Additional rules:

- `device_id` is stored only as optional origin metadata (`idempotency_records.device_id`, allowlisted audit metadata) and never participates in `actor_id`, the unique constraint, or the command fingerprint.
- Two distinct principals always derive distinct `actor_id` values and therefore have isolated `operation_id` namespaces.
- When an authenticated actor acts on behalf of another member (such as a Ghost Member in later feature slices), `audit_events.actor_id` records the acting principal's `actor_key` and `audit_events.on_behalf_of_actor_id` records the subject identifier.

## 2. Canonical Command Fingerprinting (`FND-06`)

Server-side fingerprinting is always recomputed by the server; client hashes are never trusted.

1. **Strict JSON parsing**: Raw JSON inputs are parsed rejecting duplicate object member names and non-finite constants (`NaN`, `Infinity`, `-Infinity`).
2. **Typed command validation**: Parsed payloads validate into command-specific typed DTOs that reject unknown fields (`extra="forbid"`), materialize schema defaults, apply schema-declared normalizations, and reject JSON floats for money/rate/integer fields (money minor amounts use canonical base-10 integer strings within signed 64-bit bounds; rates use exact context-independent decimal strings bounded to <= 64 input chars, <= 34 significant digits, <= 18 integer digits, <= 18 fractional digits, and exponents in `[-36, 36]`, never rounded by ambient decimal context).
3. **Semantic envelope**:
   - Includes `command_type`, `schema_version`, `rule_set_version` (string or `null`), and the normalized `payload` (including aggregate base version/business timestamps such as `effective_at`).
   - Excludes transport and telemetry metadata: `request_id`, `correlation_id`, `device_id`, `actor_id`, authorization headers/tokens, and client telemetry timestamps.
   - Lists preserve element order; collections declared as sets are sorted during normalization. Unicode user text is preserved verbatim.
4. **RFC 8785 (JCS) serialization & SHA-256**:
   - Object keys are sorted by **UTF-16 code units** (RFC 8785 Section 3.2.3).
   - No insignificant whitespace; UTF-8 unescaped Unicode except mandatory JSON string escapes; raw `float` values are rejected.
   - `payload_hash` = SHA-256 hex digest of canonical JSON of `payload`.
   - `fingerprint_hash` = SHA-256 hex digest of canonical JSON of `{command_type, schema_version, rule_set_version, payload}`.

## 3. Persisted State Transitions

### 3.1. `idempotency_records` (`FND-06`)

Unique key: `UNIQUE(actor_id, operation_id)`.
Retention: ledger entries retain deduplication fingerprints for at least **180 days** (`expires_at >= created_at + 180 days`), compatible with the 120-day offline operation window. Raw request bodies are never stored; only hashes and minimal, redacted response summaries are persisted.

```text
(none)
  --[atomic INSERT ON CONFLICT DO NOTHING, lock_token=T1, lease_expires_at=now+TTL]--> IN_PROGRESS
IN_PROGRESS
  --[same UoW as domain + audit + outbox; fenced UPDATE WHERE status='IN_PROGRESS' AND lock_token=T1]--> COMPLETED
IN_PROGRESS
  --[handler/commit error before commit; fenced DELETE WHERE status='IN_PROGRESS' AND lock_token=T1]--> (removed)
IN_PROGRESS (lease_expires_at <= now, after hard process crash)
  --[same fingerprint; atomic UPDATE WHERE status='IN_PROGRESS' AND lease_expires_at <= now AND fingerprint_hash=F]--> IN_PROGRESS (lock_token=T2)
```

Terminal / replay invariants:

- `COMPLETED` is immutable. A fenced cleanup (`DELETE ... WHERE status='IN_PROGRESS' AND lock_token=T1`) can never remove a `COMPLETED` record.
- Reusing `(actor_id, operation_id)` with any difference in `command_type`, `schema_version`, `rule_set_version`, `payload_hash`, or `fingerprint_hash` returns HTTP `409 Conflict` with `code="IDEMPOTENCY_MISMATCH"` regardless of whether the existing record is `IN_PROGRESS` (active or expired) or `COMPLETED`.
- **Authorization on replay**: Current authentication and authorization (`Authorizer`) are always evaluated **before** reading or returning any persisted `COMPLETED` response. Revoked callers receive `403 FORBIDDEN` and never receive cached results.
- Persisted `response_payload` must contain only minimal, redacted result fields and must never embed tokens, credentials, or time-limited signed URLs.

### 3.2. In-Flight Duplicate & Retry Behavior (`FND-06`)

| Concurrent / Retry Case | Observed Ledger State | Server Response / Behavior |
| --- | --- | --- |
| Duplicate with **same** fingerprint while original is active | `IN_PROGRESS` and `lease_expires_at > now` | Does **not** execute handler a second time. Returns retryable HTTP `409 Conflict` with `code="IDEMPOTENCY_IN_PROGRESS"` and `Retry-After: 1` header. |
| Duplicate with **different** fingerprint while original is active or expired | `IN_PROGRESS` with mismatched fingerprint | Immediately returns HTTP `409 Conflict` with `code="IDEMPOTENCY_MISMATCH"`. |
| Original fails transiently or with a rolled-back domain error | UoW rolls back; cleanup removes `IN_PROGRESS` (fenced by `lock_token`) | Caller receives the failure; retrying the same `(actor_id, operation_id)` can execute cleanly. |
| Original process hard-crashes (`SIGKILL`) before commit | `IN_PROGRESS` remains until `lease_expires_at <= now` | Retries during lease get retryable `409 IDEMPOTENCY_IN_PROGRESS`; once `lease_expires_at <= now`, a retry with the same fingerprint atomically reclaims the row with a new `lock_token` (`T2`). |
| Stale original attempt resumes after lease reclaim | `lock_token` changed to `T2` or status is `COMPLETED` | Fenced `UPDATE ... WHERE status='IN_PROGRESS' AND lock_token=T1` updates `0` rows -> UoW rolls back completely (zero duplicate domain, audit, or outbox writes) and raises retryable `IDEMPOTENCY_IN_PROGRESS`. |
| Crash after commit (response lost on network) | `COMPLETED` committed atomically with domain + audit + outbox | Retry re-verifies auth/authorization and fingerprint, then returns the persisted canonical result without re-executing the command. |

### 3.3. `audit_events` (`FND-07`)

- **Append-only**: `audit_events` rows are inserted exclusively inside the enclosing command or operational `UnitOfWork` transaction (via `flush`, never `commit`). Rollback or cancellation produces zero orphan audit rows.
- Runtime DB role (`tp_app`) is granted `SELECT, INSERT` only and explicitly denied `UPDATE, DELETE, TRUNCATE` on `public.audit_events`.
- Metadata (`metadata_json`) passes through a strict field allowlist (`ALLOWED_AUDIT_METADATA_KEYS`) and bounded scalar/list value check so raw request payloads, tokens, signed URLs, passport/visa numbers, booking codes, and document contents are never persisted.

### 3.4. `outbox_messages` (`FND-08`, `R1.2-B0` / `ADR-007`)

Unique key: `UNIQUE(dedup_key)`. Composite index `ix_outbox_messages_aggregate(aggregate_type, aggregate_id)`.

```text
(none)
  --[inserted inside domain UoW transaction]--> PENDING
PENDING
  --[dispatcher SELECT ... FOR UPDATE SKIP LOCKED; idempotent job INSERT ON CONFLICT (dedup_key) DO NOTHING]--> DISPATCHED
PENDING
  --[same domain UoW OutboxWriter.cancel_pending_for_aggregate; sets cancelled_at]--> CANCELLED
```

- `outbox_messages` captures durable domain intent only; it is never updated as a retryable job execution queue.
- Dispatcher commit atomically inserts the executable `job_records` row (idempotently via `dedup_key`, preserving future `available_at`) and marks the outbox message `DISPATCHED`.
- Aggregate cancellation (`OutboxWriter.cancel_pending_for_aggregate`) runs strictly inside the caller's domain `UnitOfWork`, marking both matching `PENDING` outbox rows and linked `PENDING` `job_records` rows `CANCELLED` (setting `cancelled_at`) so cancellation and replacement enqueues commit or roll back atomically.
- Scheduled lifecycle and reminder intents use monotonic generation-scoped deduplication keys (`trip.lifecycle:<trip_id>:<target_status>:<boundary_utc_iso>:gen<N>` and `notify:<channel>:<recipient_account_id>:<source_entity_type>:<source_entity_id>:<milestone_kind>:<occurrence_utc_iso>:gen<N>`) and enforce the past-milestone guard (`occurrence_utc > now`).
- **Declared deferred R1.3 intent holds (`R1.2-B3`)**: Outbox event families whose delivery consumers belong to R1.3 (`reminder.booking.changed`, `reminder.booking.cancelled`, `reminder.checklist.scheduled`, `reminder.checklist.cancelled`, `reminder.trip.lifecycle.cancelled`, `temporal.tzdb_upgrade.review_required`) are held durably as `PENDING` in `outbox_messages` without dispatching fake successful handlers or creating `UNKNOWN_HANDLER` DLQ churn. They remain subject to transactional aggregate/trip cancellation (`OutboxWriter.cancel_pending_for_aggregate` / `OutboxWriter.cancel_pending_for_trip`) and are reported on the dedicated bounded gauge `outbox_deferred_held_messages{event_type}` rather than `outbox_pending_messages` / `outbox_oldest_undispatched_age_seconds`. Any unexpected executable event type outside this explicit hold set is still dispatched and quarantined to `DEAD_LETTER` (`UNKNOWN_HANDLER`) fail-closed.

### 3.5. `job_records` & `job_schedules` (`FND-08`, `R1.2-B0` / `ADR-007`)

Unique key: `UNIQUE(dedup_key)`. Optional foreign key `source_outbox_id -> outbox_messages.id` (indexed via partial index `ix_job_records_source_outbox`).
Database CHECK constraints enforce mutually consistent state timestamps: `lease_token`, `leased_by`, `leased_at`, and `lease_expires_at` are non-null iff `status = 'LEASED'`; `completed_at` iff `SUCCEEDED`; `cancelled_at` iff `CANCELLED`; `dead_lettered_at` on `DEAD_LETTER` and `DISCARDED`; and `resolved_at` iff `DISCARDED`.

```text
(none)
  --[dispatcher, scheduler, or enqueue; attempt_count=0]--> PENDING
PENDING (available_at <= now, attempt_count < max_attempts)
  --[worker claim FOR UPDATE SKIP LOCKED; attempt_count += 1, new lease_token=T, lease_expires_at=now+lease]--> LEASED
PENDING
  --[domain aggregate superseding via OutboxWriter.cancel_pending_for_aggregate; sets cancelled_at]--> CANCELLED
LEASED (lease_expires_at <= now, attempt_count < max_attempts)
  --[recovery claim FOR UPDATE SKIP LOCKED; attempt_count += 1, new lease_token=T2, lease_expires_at=now+lease]--> LEASED
LEASED (lease_expires_at <= now, attempt_count >= max_attempts)
  --[expired-lease reaper; fenced on status='LEASED' AND lease_expires_at <= now]--> DEAD_LETTER
LEASED
  --[handler succeeds outside DB tx; fenced UPDATE WHERE id=:id AND status='LEASED' AND lease_token=T]--> SUCCEEDED
LEASED
  --[retryable failure & attempt_count < max_attempts; fenced UPDATE with exponential backoff + jitter]--> PENDING
LEASED
  --[unknown handler OR permanent error OR attempt_count >= max_attempts; fenced UPDATE]--> DEAD_LETTER
DEAD_LETTER
  --[authorized operator replay via worker_operator; clears dead_lettered_at/resolved_at & writes audit_events]--> PENDING
DEAD_LETTER
  --[authorized operator discard via worker_operator; retains dead_lettered_at, sets resolved_at & writes audit_events]--> DISCARDED
```

Worker execution, scheduling, and privilege invariants (`ADR-007` Candidate 1):

- **Least-privilege worker role (`tp_worker`)**: The worker connects exclusively as dedicated role `tp_worker` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS`, zero default privileges), holding table DML only on `outbox_messages`, `job_records`, `job_schedules`, append-only `SELECT, INSERT` on `audit_events` and `tzdb_audit_checkpoints` (Migration `20261214_0010`), and `SELECT` on `alembic_version`. Cross-account lifecycle, compaction, tzdb audit, and operational retention run strictly through the exact five `tp_migrator`-owned narrow `SECURITY DEFINER` SQL functions requiring transaction-local `DbActorContext.system(...)` with empty account scope.
- **Leader-safe periodic scheduler & B3 production enablement (`job_schedules`)**: `PeriodicJobScheduler` claims due `enabled = true` schedules via `FOR UPDATE SKIP LOCKED` with fenced `(lease_token, lease_expires_at)`, atomically enqueues one occurrence job (`ON CONFLICT (dedup_key) DO NOTHING`), and advances `next_run_at = now + interval_seconds` so multi-day outages emit current catch-up work without unbounded backlog. In `R1.2-B3`, default worker startup (`WorkerRuntime.lifespan()`) registers all five real production handlers (`trip.lifecycle.transition`, `trip.lifecycle.catchup_sweep`, `sync.changes.compact`, `temporal.tzdb_upgrade_audit`, `retention.purge_expired_operational_records`) **before** idempotently reconciling `job_schedules.enabled` against `TP_WORKER_ENABLED_SCHEDULES` (preserving existing `next_run_at`, `last_run_at`, and active leases across restarts). Setting `TP_WORKER_ENABLED_SCHEDULES=none` or using the audited `travel-partner-worker schedules pause` CLI provides clean runtime pause/rollback.
- **Supervised heartbeat & graceful drain**: `JobRunner.execute_claimed_job()` automatically renews active leases every `lease_seconds / 3` (fenced by `lease_token`). Lease loss (`renew_lease -> False`), renewal error, renewal timeout, handler timeout, or outer cancellation cancels and joins both handler and heartbeat tasks cleanly before returning. On `SIGTERM`/`SIGINT` (`SIGBREAK` on Windows), `WorkerRuntime` stops claiming new scheduler, dispatcher, or runner slots, drains at most the active slot, and disposes pools and the metrics server.
- **No DB locks over I/O**: Claim, heartbeat, ACK, retry, dead-letter, and schedule commits each use short transactions; no DB transaction or row lock is held while a handler runs or performs network I/O.
- **Delivery & fencing**: Delivery is **at-least-once**; handlers must be idempotent using `dedup_key`, aggregate version, or downstream idempotency keys. Stale workers holding an obsolete `lease_token` match `0` rows on renew/ACK/retry/DLQ and are rejected without altering newer attempts.
- **Fail-closed unknown handlers**: Unknown `job_type` handlers are never marked `SUCCEEDED`; they are quarantined to `DEAD_LETTER` with `last_error_code="UNKNOWN_HANDLER"` and a sanitized summary.
- **Separate operator authorization boundary**: DLQ CLI inspection (`worker.job.list`), replay (`worker.job.replay`), terminal discard (`worker.job.discard`), and recurring schedule controls (`worker.schedule.list`, `worker.schedule.manage`) require `WorkerOperatorPolicyAuthorizer` backed by `TP_WORKER_OPERATOR_ALLOWLIST` and environment-provisioned `TP_WORKER_OPERATOR_IDENTITY` (ordinary customer `R1PolicyAuthorizer` scopes and arbitrary CLI `--operator-id` values fail closed with `403 FORBIDDEN`). Mutations atomically write immutable `audit_events` (`worker.job.dead_letter_replayed`, `worker.job.dead_letter_discarded`, `worker.schedule.enabled`, `worker.schedule.paused`) with trusted operator identity and mandatory sanitized reason.
