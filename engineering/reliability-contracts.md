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

### 3.4. `outbox_messages` (`FND-08`)

Unique key: `UNIQUE(dedup_key)`.

```text
(none)
  --[inserted inside domain UoW transaction]--> PENDING
PENDING (available_at <= now)
  --[dispatcher SELECT ... FOR UPDATE SKIP LOCKED; idempotent job INSERT ON CONFLICT (dedup_key) DO NOTHING]--> DISPATCHED
```

- `outbox_messages` captures durable domain intent only; it is never updated as a retryable job execution queue.
- Dispatcher commit atomically inserts the executable `job_records` row (idempotently via `dedup_key`) and marks the outbox message `DISPATCHED`.

### 3.5. `job_records` (`FND-08`)

Unique key: `UNIQUE(dedup_key)`. Optional foreign key `source_outbox_id -> outbox_messages.id`.
Database CHECK constraints require `lease_token`, `leased_by`, and `lease_expires_at` to be non-null iff `status = 'LEASED'`.

```text
(none)
  --[dispatcher or enqueue, attempt_count=0]--> PENDING
PENDING (available_at <= now, attempt_count < max_attempts)
  --[worker claim FOR UPDATE SKIP LOCKED; attempt_count += 1, new lease_token=T, lease_expires_at=now+lease]--> LEASED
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
  --[authorized manual replay; same UoW writes audit_events row and resets status]--> PENDING
```

Worker execution invariants:

- Claim, heartbeat, ACK, retry, and dead-letter transitions each use short PostgreSQL transactions; no DB transaction or row lock is held while a handler runs or performs network I/O.
- Delivery is **at-least-once**; handlers must be idempotent using `dedup_key` or downstream idempotency keys.
- A stale worker whose lease expired and was reclaimed holds an obsolete `lease_token`; any late `SUCCEEDED`, `PENDING` retry, `DEAD_LETTER`, or heartbeat update matches `0` rows and is rejected without altering the newer attempt.
- Unknown `job_type` handlers are never marked `SUCCEEDED`; they are quarantined to `DEAD_LETTER` with `last_error_code="UNKNOWN_HANDLER"` and a safe redacted summary.
- Manual replay from `DEAD_LETTER` requires explicit `Authorizer` approval (`action="worker.job.replay"`, `resource_type="job"`) and records an `audit_events` entry in the same transaction.
