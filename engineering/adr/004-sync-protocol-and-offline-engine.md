# ADR-004: R1 Offline Sync Protocol, Local SQLite Engine, and Entitlement Control Stream (`DEC-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-02` / `v1.0` |
| Status | **Proposed / Locally Verified (`SYNC-01` PASS)** — ready for owner acceptance for R1 baseline; native SQLite encryption deferred to `OFFSEC-01` (`ADR-006`) |
| Owners | Backend + Mobile + Technical Architect |
| Spikes / Evidence | `SYNC-01`, `ARCH-01` (host layer) — [ARCH-01 & SYNC-01 Evidence Report](../spikes/arch-01-sync-01-evidence.md), [Spike Plan](../spikes/arch-01-sync-01-plan.md) |
| Related | `ADR-003`, `FND-06`, `FND-07`, `FND-08`, `FND-13`, `OFFSEC-01`, `DOC-00`, `ARCH-01` |

## 1. Context and Decision Drivers

TravelPartner targets **Solo offline-first** workflows in R1 (one primary mobile device per traveler, with occasional secondary-device access and up to **120 days** of offline queuing), backed by the Python 3.14 / FastAPI modular monolith and PostgreSQL 17 / PostGIS 3.5 with strict `tp_app` Row-Level Security (`ADR-003`).

Core architectural drivers for `DEC-01`:

- **Single authoritative write path**: All domain mutations — especially structural route edits (`N-1` transit invariants), `Hard Booking` protection, permissions, Vault metadata, and minor-unit finance — must execute through FastAPI commands to preserve business invariants, idempotency (`FND-06`), and append-only audit (`FND-07`). No entity may have two competing authoritative write paths.
- **Permission and RLS parity (`ADR-003`)**: Pull replication must enforce the exact same fail-closed `tp_app` PostgreSQL RLS boundaries as API commands, avoiding dual permission engines that drift across `Private`, `Selected`, and future R2 group/Ghost scopes.
- **Immediate revocation and cache purge**: When access to a scope is revoked while a device is offline, the device must receive a non-sensitive revocation signal on reconnect — even after domain RLS hides the revoked entity — and immediately lock the local scope key and purge protected server-origin cached rows.
- **Zero silent data loss or silent LWW**: Local SQLite must separate authoritative server state (`server_base`) from unconfirmed local mutations (`pending_operations`), survive transport timeouts, `pull-before-ACK`, `ACK-before-pull`, out-of-order / dependent operations, `409 VERSION_CONFLICT`, cursor compaction (`410`), and sudden OS process kill (`SIGKILL`) without silently discarding user drafts.
- **Zero-AWS pet-project budget and clean exit path**: R1 must run locally and in initial deployment without paid third-party sync infrastructure or lock-in, while preserving a clear migration path if R3 multi-writer collaboration ever justifies a specialized sync engine.

## 2. Options Evaluated Across Mandatory `SYNC-01` Criteria (`DEC-01`)

| # | Mandatory Criterion | Option A: Custom Minimal Sync (API Command Upload + Cursor Change Feed + Entitlement Control Stream) | Option B: PowerSync (Pull Replication) + FastAPI Command Upload |
| --- | --- | --- | --- |
| **1** | **Scope & membership / document RLS parity** | **Strong.** Pull feed and snapshot execute inside `SqlAlchemyUnitOfWork` under `tp_app` + `DbActorContext` (`ADR-003`), reusing exact PostgreSQL RLS policies directly with zero duplicated rule language. | **Higher drift risk.** PowerSync reads PostgreSQL via a replication/sync role and evaluates separate YAML Sync Rules rather than FastAPI `Authorizer` + `tp_app` RLS, creating dual-source permission maintenance for `Private` / `Selected` / R2 scopes. |
| **2** | **Access revocation & local cache purge** | **First-class.** Dedicated non-sensitive `entitlement_events` control stream (`scope_id`, `scope_version`, `key_epoch`, `status`) remains readable by `target_account_id` even after domain RLS hides the trip, executing key lock + cache purge BEFORE domain changes apply (including on `410` cursor expiry). | **Partial / requires custom side-channel.** Removing a user from a PowerSync bucket drops replicated rows on next sync, but does not provide a native `key_epoch` control stream for immediate cryptographic lock/purge coordination (`OFFSEC-01`), so a custom API revocation channel would still be needed. |
| **3** | **Custom command upload, idempotency & version conflict** | **Native fit.** Directly reuses foundation `IdempotencyService` (`UNIQUE(actor_id, operation_id)`, RFC 8785 JCS fingerprinting, `DbActorContext` RLS binding), optimistic `base_version` (`409 VERSION_CONFLICT` with `server_snapshot`), and `origin_operation_id` pull-before-ACK reconciliation. | **Duplicated stack.** Because domain writes must still go through FastAPI commands, the team still has to build and operate the full command upload, idempotency, and conflict stack while adding a client-side `ps_crud` upload queue translation layer. |
| **4** | **Local encryption & native build (`OFFSEC-01`)** | **Low friction.** Sits directly on top of the app's single `SqliteAdapter` seam (`apps/mobile/src/platform/database/sqlite.ts`), allowing `OFFSEC-01` to plug in encrypted SQLite / SQLCipher under Expo Prebuild without vendor native-extension lockstep. | **Extra native coupling.** Bundles `powersync-sqlite-core` native SQLite extensions alongside Expo native modules, adding build and SQLCipher compatibility constraints during `OFFSEC-01`. |
| **5** | **Tombstones, pagination & max trip bounds** | **Explicit & bounded.** Append-only `change_type='TOMBSTONE'` rows, DB-level `DELETE` denial on `tp_app`, bounded `limit` + `has_more` cursor pagination, and explicit server payload caps per page/trip. | **Managed buckets, extra tuning.** Bucket pagination is handled by PowerSync, but oversized trips or high churn require careful bucket partitioning and PostgreSQL replication-slot / WAL tuning. |
| **6** | **Cursor retention, full-resync/resume, compaction & 120-day offline** | **Deterministic.** Cleanly separates 120-day new-command cutoff (`409 SYNC_OPERATION_EXPIRED`) from 180-day server idempotency replay retention; returns `410 SYNC_CURSOR_EXPIRED` when compacted and runs `REPEATABLE READ` `snapshot_at_cursor` -> SQLite staging table -> RFC 8785 JCS SHA-256 verification -> atomic swap preserving pending operations -> incremental catch-up. | **Operational coupling.** Long-disconnected devices (up to 120 days) interact with replication history and bucket compaction inside the PowerSync service; recovery semantics depend on vendor internals rather than explicit SQLite staging swaps. |
| **7** | **Observability, retry, backup/restore & vendor exit** | **Zero vendor lock-in.** Uses existing structured JSON logs (`X-Request-ID`/`X-Correlation-ID`), Prometheus `http_requests_total`, `audit_events`, and a single PostgreSQL 17 backup/PITR domain with zero external sync state to resynchronize after restore. | **Added operational surface.** Introduces a separate stateful sync service (hosted or self-hosted with its own backing storage + replication slot) that must be coordinated during PostgreSQL PITR backup/restore and increases vendor exit effort. |
| **8** | **Cost & engineering effort (zero-AWS R1 baseline)** | **USD 0/month extra infra.** Runs on the existing FastAPI + PostgreSQL 17 stack; minimal protocol proven end-to-end within the 2-day `SYNC-01` timebox with zero new runtime dependencies. | **Ongoing SaaS cost or self-hosting burden.** Managed tiers introduce quotas/monthly spend beyond the pet-project baseline, while self-hosting adds a separate service + database to deploy and monitor for single-device R1 Solo. |

## 3. Decision

Adopt **Option A: Custom Minimal Sync (API Command Upload + Cursor Change Feed + Dedicated Entitlement/Revocation Control Stream + Consistent Staging Snapshot Resync)** as the R1 offline sync architecture (`DEC-01`).

PowerSync (or another dedicated replication engine) is **explicitly deferred** and will only be re-evaluated in R3 (`SYNC-02` / `LOAD-01`) if multi-writer group collaboration introduces scale or real-time fan-out requirements that exceed cursor polling.

### 3.1. Authoritative Write Path and Server Sync Contract

1. **Command upload (`POST /api/v1/sync/commands` — prototyped as `/_spike/sync/commands`)**:
   - Every offline mutation carries `operation_id` (client UUIDv4/ULID), `device_id` (metadata only), `sync_protocol_version`, `command_type`, `entity_id`, `base_version`, `client_created_at` (UTC), and validated payload (`ConfigDict(extra="forbid")`).
   - Authentication verifies Bearer JWT via `JwksTokenVerifier`; authorization re-evaluates deny-by-default ownership/membership policy BEFORE idempotency replay (`FND-06`).
   - `IdempotencyService.execute(..., actor_context=DbActorContext.from_principal(...))` atomically binds transaction-local `tp_app` RLS GUCs (`ADR-003`), enforces `UNIQUE(actor_id, operation_id)` across devices, rejects mutated retries with `409 IDEMPOTENCY_MISMATCH`, and commits domain state + append-only change feed (`origin_operation_id`) + `audit_events` + `COMPLETED` idempotency row in one PostgreSQL transaction.
   - **Optimistic concurrency**: `trip.update` and `trip.delete` require `base_version >= 1` locked via `SELECT ... FOR UPDATE`. Version mismatches or edits against tombstoned entities abort the domain UoW, release the `IN_PROGRESS` lock, and return RFC 9457 `409 VERSION_CONFLICT` with `server_version` and `server_snapshot`.
   - **Explicit tombstones**: `tp_app` has no `DELETE` privilege on synced domain tables or change-feed tables. Deletes set `deleted_at`, increment `version`, and append `change_type = 'TOMBSTONE'`. Clients never infer deletion from omission during incremental pulls.
   - **120-day offline cutoff vs 180-day idempotency replay**: New unapplied commands with `server_now - client_created_at > 120 days` fail closed inside the handler with `409 SYNC_OPERATION_EXPIRED` (`max_offline_days: 120`) without mutating server state. Already-committed operations replayed within the 180-day idempotency retention window still deduplicate cleanly rather than executing twice.
     - *Implementation obligation for R1.0*: Because foundation `IdempotencyService.execute` defaults `response_retention_days=30` while retaining the fingerprint key for `180` days, R1 sync command endpoints must either pass `response_retention_days=180` for minimal sync ACK payloads or define deterministic pull-by-`origin_operation_id` replay fallback once response payloads exceed 30 days.
   - **Protocol version negotiation**: Every command, change-feed, and snapshot request includes `sync_protocol_version` / `protocol_version`. Production APIs must support current (`N`) and previous (`N-1`) protocol versions via expand/contract; unsupported versions return HTTP `426` (`code: "SYNC_PROTOCOL_UNSUPPORTED"`, `supported_versions`).

2. **Commit-safe cursor change feed + dedicated entitlement control stream (`GET /api/v1/sync/changes`)**:
   - **Why raw identity sequence cursors are unsafe**: PostgreSQL `IDENTITY` / `SERIAL` values are allocated at `INSERT` time, not commit time. If Transaction A allocates `seq = 1` while Transaction B allocates and commits `seq = 2` first, a client advancing a raw integer cursor to `2` permanently skips `seq = 1` once A commits — risking lost domain edits or missed revocations.
   - **MVCC commit-safe `xid8` publication horizon**: Both `sync_changes` and `entitlement_events` store `commit_xid xid8 NOT NULL DEFAULT pg_current_xact_id()` indexed by `(commit_xid, seq)` and expose opaque composite cursors formatted as `"<xid>:<seq>"` (initial `"0:0"`).
   - Pulls execute inside a single `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` transaction under `tp_app` + `DbActorContext`, read `safe_xmin = pg_snapshot_xmin(pg_current_snapshot())`, and filter **strictly** `commit_xid < safe_xmin` AND `(commit_xid, seq) > (cursor_xid, cursor_seq)` ordered by `(commit_xid ASC, seq ASC)`. Because PostgreSQL guarantees no future transaction can commit with `xid8 < safe_xmin`, reversed concurrent commits are held back until earlier in-flight transactions finish and are never skipped.
   - Reads the **entitlement control stream** (scoped by RLS `target_account_id = app.account_id`) containing strictly non-sensitive metadata: `{control_seq, control_cursor, scope_id, scope_version, key_epoch, status ('ACTIVE' | 'REVOKED'), occurred_at}`.
   - Checks `cursor < min_retained_cursor` (server compaction watermark `(min_retained_xid, min_retained_seq)`, read-only for `tp_app`; compaction jobs MUST only advance strictly below `pg_snapshot_xmin(pg_current_snapshot())`). If expired, returns HTTP `410 GONE` (`code: "SYNC_CURSOR_EXPIRED"`, `resync_required: true`, `min_retained_cursor`) **while still attaching safe pending `entitlement_events` and `next_control_cursor`** so revocation is never delayed by cursor expiry.
   - Otherwise returns paginated `changes` (`limit` + `has_more`), each carrying `cursor`, `origin_operation_id`, `entity_version`, `change_type` (`UPSERT` or `TOMBSTONE`), and `payload`. Domain RLS ensures revoked scopes return zero domain rows.

3. **Consistent snapshot (`GET /api/v1/sync/snapshot`)**:
   - Executes inside a single `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY` transaction under `tp_app` + `DbActorContext`.
   - Anchors both `snapshot_cursor` (highest visible `(commit_xid, change_seq)` strictly below `safe_xmin`, bounded below by `min_retained_cursor` when `min_retained_xid < safe_xmin`) and `latest_control_cursor` (highest visible `(commit_xid, control_seq)` strictly below `safe_xmin`). Any earlier in-flight transaction that commits after the snapshot starts is guaranteed to arrive during incremental catch-up (`idempotent upsert` on already-present committed items, zero skipped changes or revocations).
   - Returns `snapshot_cursor`, `latest_control_cursor`, sorted `authorized_scopes` (`{scope_id, scope_version, key_epoch}`), active non-tombstoned `items`, and a deterministic `checksum_sha256` computed over RFC 8785 (JCS) canonical JSON of `{authorized_scopes, items, snapshot_cursor}`.

### 3.2. Client SQLite Engine and Atomic Reconciliation Rules

1. **Storage separation (`WAL` + `synchronous = FULL` + `foreign_keys = ON`)**:
   - `sync_meta`: opaque `<xid>:<seq>` `cursor` and `control_cursor` (compared as 64-bit `BigInt` tuples), `schema_version`, `auth_state`, `protocol_state`.
   - `entitlement_scopes`: `scope_id`, `scope_version`, `key_epoch`, `status`, `key_locked`.
   - `server_trips` (and future R1 domain base tables): authoritative last-confirmed server state.
   - `pending_operations`: FIFO device queue (`seq`, `operation_id`, `entity_id`, `scope_id`, `command_type`, `base_version`, `payload_json`, `client_created_at`, `status`, `error_code`, `error_detail`, `retry_count`).
   - `sync_conflicts`: preserves both `local_draft_json` and `server_snapshot_json` (`server_version`, timestamps, resolution state).
   - `staging_snapshot_trips`: isolated staging table used only during full snapshot resync.
2. **Overlay read model & blocking badge precedence**: UI always reads `server_base` overlaid with ordered `pending_operations` (excluding tombstones and revoked/locked scopes) and renders explicit English sync states with strict blocking precedence **`Conflict` > `Sync failed` > `Pending sync` > `Synced`**: a later dependent `PENDING` edit or delete must never hide an earlier blocking `Conflict` or `Sync failed` head operation on the same entity.
3. **Atomic `ACK-before-pull` and `pull-before-ACK`**:
   - **ACK**: Inside one SQLite transaction, upsert `server_base` only if `ack.version >= existing.version` (preventing stale ACKs from regressing pulled state and never re-populating a revoked scope), delete `operation_id` from `pending_operations`, and rebase the next dependent `PENDING` op on `entity_id` to `base_version = ack.version`.
   - **Pull**: Inside one SQLite transaction:
     1. Apply `entitlement_events` **FIRST**. Any `REVOKED` event marks `status='REVOKED', key_locked=1` and purges `server_base`, `staging_snapshot_*`, `sync_conflicts`, and unauthorized `pending_operations` for that `scope_id` (zero retention of private server-origin data after access loss).
     2. Apply domain `UPSERT` / `TOMBSTONE` changes for non-revoked scopes. Whenever `change.origin_operation_id` matches a row in `pending_operations` (`pull-before-ACK`), delete that op and rebase the next dependent `PENDING` op in the same transaction so optimistic follow-up edits are preserved intact.
     3. Advance `sync_meta.cursor` and `sync_meta.control_cursor` monotonically using 64-bit `(xid, seq)` tuple comparison.
4. **Dependent ordering and explicit HTTP `409` handling**:
   - At most one head `PENDING` op per entity is uploaded at a time in `seq ASC` order.
   - **`409 IDEMPOTENCY_IN_PROGRESS` (retryable contention)**: Keep the operation `PENDING` (never create a conflict record), increment `retry_count`, parse the `Retry-After` HTTP header, and exit the current push cycle with `RETRY_LATER` so the client backs off cleanly and retries the same `operation_id`.
   - **`409 VERSION_CONFLICT` / `409 REPREVIEW_REQUIRED`**: Transition to `CONFLICT`, save both local draft and server snapshot in `sync_conflicts`, update `server_base` to `server_snapshot`, and block downstream ops on that entity from uploading out of order (zero silent LWW, zero infinite retry).
   - **`409 SYNC_OPERATION_EXPIRED` (> 120 days), `409 IDEMPOTENCY_MISMATCH`, unrevoked `403 FORBIDDEN`, or unrecognized `409`**: Transition to `FAILED_TERMINAL` (`Sync failed`), block downstream ops on that entity, and preserve the user-authored draft for review/copy/resubmit.
5. **Expired-cursor atomic staging resync**:
   - Client verifies RFC 8785 canonical JSON SHA-256 `checksum_sha256` BEFORE mutating live tables; any checksum mismatch clears staging and aborts leaving live tables, `pending_operations`, and `cursor` intact.
   - On checksum pass, inside one SQLite transaction: populate staging, purge any previously server-authorized scope absent from `authorized_scopes` (while preserving brand-new offline-created `trip.create` scopes not yet on the server!), swap `server_base` from staging, clear staging, advance `cursor` + `control_cursor`, then run incremental `pullOnce()` catch-up.
6. **Offline expired JWT (`401`) and protocol upgrade (`426`)**:
   - `401 UNAUTHENTICATED` sets `auth_state = "REAUTH_REQUIRED"` and pauses push/pull while leaving prepared offline data and local drafts readable/intact until re-authentication.
   - `426 SYNC_PROTOCOL_UNSUPPORTED` sets `protocol_state = "UPGRADE_REQUIRED"` and pauses sync while preserving drafts for upgrade or local export.

### 3.3. Initial Conflict Resolution Policy

| Entity / Operation Class | Policy |
| --- | --- |
| Personal notes / independent scalar fields | Optimistic version check on server; R1 surfaces `409 VERSION_CONFLICT` with both local draft and server snapshot (optional non-overlapping field merge allowed only when explicitly modeled per field in later slices, never silent overwrite on same field). |
| Checklist completion | Per-item version check; repeating the same completion state is idempotent, while conflicting edits on the same item surface both sides for review (no ambiguous LWW). |
| New personal Expense | Client-generated UUID + `UNIQUE(actor_id, operation_id)` idempotency prevents double-charging across retries and devices. |
| Group Expense edit/delete (R2) | Online-only in R2; `409 VERSION_CONFLICT` returns impact without overwriting. |
| Structural Route / Leg / Day-Trip / Transit | Never auto-merged; optimistic version check + `409 VERSION_CONFLICT` / `409 REPREVIEW_REQUIRED` with server snapshot and refreshed Impact Preview. |
| `Hard Booking` | Never auto-merged or auto-deleted; always requires explicit user review. |
| Permissions / Membership / Vault Entitlement | Server authority wins immediately via control stream; local scope key locked and cached server-origin data purged. |
| File upload (Vault) | Online upload session + SHA-256 checksum + idempotent finalize (`Uploaded`/`Quarantined` -> policy scan). |

### 3.4. Mandatory R1 Per-Command Offline Capability Matrix

| Domain Group | Command / Action | Offline Read | Offline Write / Queue | Online Required? | Idempotency & Conflict Policy | Expiry / Revocation Handling |
| --- | --- | --- | --- | --- | --- | --- |
| **Auth & Session** | Sign in, initial token exchange, re-auth after expiry, remote logout, account deletion | Cached profile/entitlement status only (`REAUTH_REQUIRED` banner if expired) | **No** | **Yes** | Server-only auth/session lifecycle | Local prepared pack stays readable on expired JWT; remote revoke executes on next control-stream sync. |
| **Trip Root** | `trip.create`, `trip.update`, `trip.delete` (soft tombstone) | **Yes** (prepared/local trips) | **Yes** (client UUID, FIFO queue) | Sync only | `UNIQUE(actor_id, operation_id)`; `base_version` -> `409 VERSION_CONFLICT` with snapshot; explicit tombstone | > 120d -> `409 SYNC_OPERATION_EXPIRED` draft retained; scope revoke purges server-origin rows & ops. |
| **Candidate Route & Known-Route Shortcut** | `candidate_route.create/update/delete`, `StartPlanningFromKnownRoute`, `FinalizeCandidateRoute` | **Yes** | **Yes** (Solo offline; local domain validation enforces `N-1` transit & Day-Trip rules) | Sync only (for Solo R1) | `UNIQUE(actor_id, operation_id)`; structural commands never auto-merge -> `409 VERSION_CONFLICT` / `REPREVIEW_REQUIRED` | > 120d draft retained for review/resubmit; revoke purges scope. |
| **Planning Structure** | `leg.insert/move/delete`, `day_trip.add/promote/delete`, `transit.update_option/segment/waypoint`, `trip.materialize_dates` | **Yes** | **Yes** (local Impact Preview + recorded user intent + `base_version`) | Sync only (server recomputes authoritative Impact Preview on upload) | No auto-merge; server returns `409 REPREVIEW_REQUIRED` or `409 VERSION_CONFLICT` if server structure diverged | Blocked downstream ops preserved in conflict record; never silently rolled back. |
| **Itinerary & Activities** | `activity.create/update/reorder/delete`, personal notes | **Yes** | **Yes** | Sync only | `UNIQUE(actor_id, operation_id)`; version check; `Hard Booking` protected from silent overwrite | > 120d draft retained; revoke purges scope. |
| **Checklist** | `checklist_item.create/update/toggle/delete` | **Yes** | **Yes** | Sync only | Same-state toggle idempotent; conflicting edits on same item recorded in `sync_conflicts` | > 120d draft retained; revoke purges scope. |
| **Personal Expenses & Budget** | `expense.create/update/delete`, manual FX snapshot entry, budget forecast revision | **Yes** | **Yes** (minor-unit string amounts + explicit FX snapshot) | Sync only (live FX rate lookup is online-only; manual rate works offline) | Client UUID + idempotency prevents duplicate expense rows; version conflict preserved without auto-merge | > 120d draft retained; revoke purges scope. |
| **Vault (Manual Metadata & Local Staged Files)** | `vault_item.create_manual_metadata`, local file attach/stage before upload, offline read of pre-cached authorized files | **Yes** (only pre-downloaded & authorized files under `OFFSEC-01` encryption) | **Yes** (metadata queued; file bytes staged encrypted locally until online) | **Yes** for uncached file download & finalizing cloud object upload | Upload session + SHA-256 checksum + idempotent finalize; server-authoritative scan state | Revoke locks key and purges cached file bytes & protected metadata immediately on sync. |
| **Document Extraction & Reference Data** | AI/OCR extraction trigger, live provider refresh (weather/FX/transit/places) | Stale cached reference data with explicit stale TTL indicator | **No** (extraction drafts are online-generated) | **Yes** | Provider calls carry deterministic dedup keys & provenance (`observed_at`, `expires_at`) | Expired reference data displays stale badge; never mutated into confirmed facts silently. |
| **Local Reminders** | Schedule/snooze/dismiss device notifications for materialized dates | **Yes** | **Yes** (local OS notification sync + server state queue) | Sync only (tzdb updates audited on server) | Idempotent state update; server `tzdb_version` audit on sync | Revoke cancels local notifications for revoked scope. |
| **R2 / R3 Group Mutations** | Shared group expense edit/delete, shared route edit, membership role change | N/A in R1 (`OUT OF R1 SCOPE`) | **No** (blocked in R1; online-only in R2) | **Yes** | Server-authoritative membership/permission checks | Control stream propagates revocation immediately on reconnect. |

## 4. Consequences

### Positive

- **Zero RLS/permission drift**: One PostgreSQL `tp_app` RLS source of truth (`ADR-003`) governs both API mutations and sync pulls/snapshots.
- **Proven fault resilience**: Every required `SYNC-01` transport, ordering, compaction, revocation, and OS-crash hazard passed against real PostgreSQL 17 and real on-disk SQLite 3.
- **Zero new runtime dependencies or paid services**: Keeps `backend/uv.lock`, `apps/mobile/pnpm-lock.yaml`, and `contracts/openapi.json` clean and self-hostable on local Docker / low-cost hosting.

### Trade-offs and Operational Obligations

- **Server change-feed compaction & short transactions**: R1 must implement a scheduled compaction job advancing `(min_retained_xid, min_retained_seq)` strictly below `pg_snapshot_xmin(pg_current_snapshot())` while keeping enough history (e.g., 30–120 days based on storage budget) so normal active devices rarely trigger full snapshot resyncs. Because `commit_xid < pg_snapshot_xmin(pg_current_snapshot())` holds back newer commits while any earlier write transaction remains open, API and worker write transactions must remain short (never holding PostgreSQL transactions open across external HTTP/storage calls, matching `FND-08`).
- **Local encrypted storage prerequisite (`OFFSEC-01`)**: `ADR-004` proves the SQLite sync schema and WAL crash recovery, NOT at-rest SQLite encryption. No production Trip/Vault data may be persisted to unencrypted SQLite on physical devices until `OFFSEC-01` (`ADR-006`) wires encrypted SQLite and protected cache key wrapping beneath `SqliteAdapter`.
- **Conflict UX obligation**: Mobile R1 slices must implement clear English conflict inspection and resolution screens (`Keep mine`, `Keep server`, `Copy/Export draft`) backed by `sync_conflicts` rather than silently dismissing failed operations.
- **Idempotency response payload retention**: Sync command endpoints must align `response_retention_days` (or pull-by-`origin_operation_id` replay fallback) with the 120-day offline queue horizon.

## 5. Evidence and Prototype Disposition

Verified on **`2026-12-02`** against real PostgreSQL 17 / PostGIS 3.5 (`travel_partner_test`), live Uvicorn FastAPI + `JwksTokenVerifier`, and real on-disk SQLite 3 (`WAL`, `synchronous=FULL`, `foreign_keys=ON`, OS `SIGKILL` recovery) — full reproducible details in [ARCH-01 & SYNC-01 Evidence Report](../spikes/arch-01-sync-01-evidence.md):

- **182** backend fast tests + **38** real PostgreSQL 17 integration tests (**11** `SYNC-01` server tests including reversed-commit concurrency proofs for domain changes, revocation control events, and snapshot catch-up + **5** `AUTH-01`/`DATA-01` tests + **22** foundation DB tests) passed.
- **37** mobile Jest tests (**10** real on-disk SQLite 3 fault-injection tests including `409 IDEMPOTENCY_IN_PROGRESS`/`Retry-After`, `IDEMPOTENCY_MISMATCH`, and `Sync failed` precedence across dependent edits/deletes + **27** foundation mobile tests) + **1** live cross-process `ARCH-01` host Walking Skeleton E2E passed.

| Artifact | Location | Disposition | Rationale |
| --- | --- | --- | --- |
| Optional `actor_context: DbActorContext \| None = None` parameter + fail-closed actor-key validation in `IdempotencyService.execute` | `backend/src/travel_partner/platform/idempotency.py`, `backend/tests/unit/test_db_actor_context.py` | **Promoted to production platform** | Domain-agnostic, backward-compatible reusable seam binding `ADR-003` transaction-local RLS atomically inside idempotent commands with zero OpenAPI or production schema impact. |
| Isolated backend sync prototype (`spike_sync_*` tables, `alembic_version_spike_arch_sync_01`, `/_spike/sync/*` router, `server_runner.py`, DB integration suite) | `backend/tests/integration/spike_arch_sync_01/` | **Kept strictly test-isolated (disposable)** | Preserves reproducible `SYNC-01` server proof without polluting production `contracts/openapi.json`, production `alembic_version`, or the shared `travel_partner` dev DB. Retire once `R1.0` sync endpoints and Trip migrations ship. |
| Isolated mobile sync prototype (`RealSqliteBridgeAdapter`, `sqlite_bridge.py`, `SyncStore`, `SyncCoordinator`, fault suite, `walkingSkeleton.e2e.spec.ts`) | `apps/mobile/tests/spike_arch_sync_01/` | **Kept strictly test-isolated (disposable)** | Excluded from the Android Metro/Hermes production bundle (`app/` + `src/` only) while keeping all 8 real-SQLite fault proofs active in CI. Promote refined production implementations into `apps/mobile/src/platform/sync/` during `R1.0` once `OFFSEC-01` encrypted SQLite is accepted. |

## 6. Implications for Remaining Gate A Spikes and Rollback Path

- **`ARCH-01` (Physical-Device Closure)**: Reuse this sync contract for the physical Android Development Build proof once Android SDK / `adb` or EAS + physical Android hardware are available (`ADR-002` remains pending physical-device evidence).
- **`OFFSEC-01` (`ADR-006`)**: Plug OS-keystore-backed encrypted SQLite beneath `SqliteAdapter` and wire `entitlement_scopes.key_epoch` / `key_locked` directly to protected Vault cache key destruction on revocation or remote logout.
- **`ROUTE-01`, `TIME-01`, `MONEY-01` (`ADR-005`)**: Pure domain command validators and deterministic Impact Preview calculators can execute identically on FastAPI (authoritative) and mobile TypeScript (local optimistic preview) on top of this command/sync envelope without hardware blockers.
- **Rollback / Exit Path**: Because the wire contract (`commands`, `changes`, `snapshot`, `entitlement_events`) is versioned (`sync_protocol_version`) and strictly separated from local SQLite tables behind `SyncStore` and `SqliteAdapter`, replacing the pull transport in R3 (e.g., evaluating PowerSync or WebSocket delta streams for multi-writer groups) requires zero change to FastAPI command ownership, `IdempotencyService`, or PostgreSQL `tp_app` RLS.
