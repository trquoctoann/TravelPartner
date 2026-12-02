# Sprint 0 Spike Plan: `ARCH-01` and `SYNC-01`

| Attribute | Value |
| --- | --- |
| Sprint / Gate | Sprint 0 — Gate A Technical Discovery (Max WIP: 2) |
| Active Spikes | `ARCH-01` (P0, timebox 1.0 day) & `SYNC-01` (P0, timebox 2.0 days) |
| Baseline | `BASE-READY` (`a384cc6`) + `AUTH-01` / `DATA-01` (`bdd1e3d`, `ADR-003`) accepted locally |
| Out of Scope | Full R1 business features, native SQLite encryption (`OFFSEC-01`, `ADR-006`), Route/Time/Money domain spikes (`ROUTE-01`/`TIME-01`/`MONEY-01`), Vault uploads (`DOC-00`), cloud provisioning, declaring `GATE-A-PASSED` |

## 1. Host Device Prerequisite Audit (`2026-12-02 08:32 +07:00`)

Before executing `ARCH-01`, the Windows host toolchain was inspected directly:

| Prerequisite | Observed Host State | Impact on `ARCH-01` / `SYNC-01` |
| --- | --- | --- |
| `JDK 17` (`java`, `javac`) | **Present** (`C:\Program Files\Java\jdk-17`) | Ready once Android SDK is installed. |
| `Node.js` & `pnpm` | **Present** (`Node v21.4.0`, `corepack` / `pnpm@9.15.4`) | Mobile TypeScript, Jest, and Android Metro/Hermes JS bundling run locally. |
| Android SDK / `adb` / `sdkmanager` / `gradle` | **NOT INSTALLED** (`ANDROID_HOME` & `ANDROID_SDK_ROOT` unset; `%LOCALAPPDATA%\Android\Sdk` absent; `adb` not in `PATH`) | Blocks local native Android APK build and USB deployment (`expo run:android`). |
| `eas` CLI / physical Android device | **NOT AVAILABLE** (`eas` not installed; no attached Android device) | **Physical-device exit criterion of `ARCH-01` is BLOCKED on this host.** |
| macOS / Xcode / iOS device | **NOT AVAILABLE** (Windows host) | iOS native verification remains deferred to macOS / EAS + physical iOS hardware. |
| Local PostgreSQL 17 / PostGIS 3.5 + Python 3.14 `sqlite3` | **Available** (Docker Desktop started strictly for verification and restored stopped afterward) | Enables full host E2E Walking Skeleton and 100% of `SYNC-01` server + real on-disk SQLite 3 fault proofs. |

**Scope honesty rule**: Host E2E tests and Metro/Hermes JS bundling do **not** satisfy `ARCH-01`'s physical-device exit criterion. `ARCH-01` will execute and verify every host-runnable Walking Skeleton layer (`Mobile TS client -> HTTP -> FastAPI -> tp_app RLS -> PostgreSQL 17 -> real SQLite 3 on disk -> offline reopen -> telemetry`), then explicitly stop at **`PARTIAL / BLOCKED ON PHYSICAL DEVICE`** with an actionable unblock plan — never falsely marking `ARCH-01` Done or `GATE-A-PASSED`.

## 2. Spike Questions

### `SYNC-01` (Timebox: 2.0 Days — `DEC-01` -> `ADR-004`)

1. **Custom minimal sync vs PowerSync (`DEC-01`)**: For R1 Solo offline-first (single primary device, up to 120-day offline queue, 180-day server idempotency ledger, `ADR-003` `tp_app` RLS, pet-project zero-AWS budget), should TravelPartner adopt a **custom minimal API command + cursor change-feed + entitlement control stream** or **PowerSync** for pull replication?
2. **Authoritative write ownership & local overlay**: How does the client separate `server_base` from `pending_operations` in SQLite so ACK, pull changes (`origin_operation_id`), and rebase of remaining pending operations apply in **one atomic SQLite transaction** without overwriting optimistic edits?
3. **Fault tolerance under real transport & crash hazards**: Does the protocol stay duplicate-free and data-safe across:
   - network timeout after server commit (retry same `operation_id`, cross-device dedup via `UNIQUE(actor_id, operation_id)`),
   - `pull-before-ACK` and `ACK-before-pull`,
   - out-of-order / dependent operations on the same entity,
   - concurrent edit `409 VERSION_CONFLICT` (preserving local draft + server snapshot without silent LWW or infinite retry),
   - explicit tombstone deletes,
   - expired cursor -> consistent snapshot (`snapshot_at_cursor`) into SQLite staging -> SHA-256 verification -> atomic swap while preserving `pending_operations` -> incremental catch-up,
   - `SIGKILL` / process crash mid-SQLite transaction (WAL recovery on reopen)?
4. **Revoke-while-offline & control stream priority**: Can a dedicated **entitlement / revocation control stream** (carrying zero sensitive domain payloads: `{scope_id, scope_version, key_epoch, status}`) reach a revoked device even after domain RLS filters out the trip, triggering immediate local key lock and cache purge BEFORE domain changes apply?
5. **Offline boundaries & per-command R1 capability matrix**: How are expired JWTs offline, operations exceeding `120-day` max offline age, and unsupported `sync_protocol_version` handled without corrupting local drafts, and what is the exact per-command offline capability matrix for R1?

### `ARCH-01` (Timebox: 1.0 Day — Host-Verifiable Walking Skeleton + Device Replan)

1. **Cross-process Walking Skeleton (`Mobile TS -> FastAPI -> PostgreSQL -> SQLite -> Telemetry`)**: Does the actual TypeScript mobile client authenticate via Bearer JWT (`JwksTokenVerifier`), push a Trip creation through FastAPI into PostgreSQL 17 under `tp_app` RLS (`ADR-003`), persist into real on-disk SQLite 3, reopen and read the Trip cleanly after the API server is stopped (true offline read), and emit allowlisted JSON telemetry + Prometheus metrics with matching `X-Request-ID`/`X-Correlation-ID` and zero secret leakage?
2. **Android bundle & CI readiness**: Does the mobile project still pass frozen-lockfile install, Expo config validation, OpenAPI TypeScript drift check, `tsc --noEmit`, Jest/RNTL, and Android Metro/Hermes JS bundling?
3. **Physical-device gap & replan**: What exact hardware/SDK steps are required to close `ARCH-01` on a real Android device and keep `ADR-002` evidence-backed?

## 3. Minimal Prototype Scope and Isolation Boundary

To keep production `contracts/openapi.json`, production `alembic_version`, `apps/mobile/src/` runtime bundle, and the shared `travel_partner` dev database completely clean until `ADR-004` is accepted:

- **Backend disposable spike prototype (`backend/tests/integration/spike_arch_sync_01/`)**:
  - Isolated Alembic migration (`alembic_version_spike_arch_sync_01`) under `tp_migrator` on `travel_partner_test` creating `spike_sync_trips`, `spike_sync_changes`, and `spike_entitlement_events` (all with `ENABLE ROW LEVEL SECURITY` scoped to `tp_app` — except `spike_entitlement_events` which remains readable by the revoked principal's own `account_id` via `target_account_id` RLS so revocation events still arrive after trip access is removed!).
  - Reuses foundation `create_app`, `JwksTokenVerifier`, `SqlAlchemyUnitOfWork`, `DbActorContext`, `IdempotencyService`, `AuditWriter`, and `ApiMetrics`.
  - Test-only FastAPI sync router (`POST /_spike/sync/commands`, `GET /_spike/sync/changes`, `GET /_spike/sync/snapshot`) plus a runnable local Uvicorn harness for cross-process E2E verification from TypeScript.
- **Mobile disposable spike prototype (`apps/mobile/tests/spike_arch_sync_01/`)**:
  - Pure TypeScript `SyncStore` (SQLite schema + atomic transactions: `sync_meta`, `server_trips`, `pending_operations`, `sync_conflicts`, `entitlement_scopes`, `staging_snapshot_trips`) and `SyncCoordinator` (push, pull, rebase, conflict recording, control-stream-first revocation purge, atomic staging full resync).
  - Test-only `RealSqliteBridgeAdapter` driving CPython 3.14's real C `sqlite3` engine on an actual disk `.db` file (WAL mode, real `FOREIGN KEY`/`UNIQUE`/`CHECK`, real `SIGKILL` crash-mid-transaction recovery!) — zero mocked SQL and zero new npm dependencies!

## 4. Acceptance Criteria

| ID | Criterion | Verification Method |
| --- | --- | --- |
| `AC-AS-01` | Two-option architectural evaluation (**Custom minimal sync** vs **PowerSync**) covering all 8 mandatory criteria in `ADR-004` (permissions/RLS parity, revocation/cache purge, command idempotency/conflicts, encryption/native, tombstones/limits, cursor/resync/120d offline, observability/exit, cost/effort) plus R1 per-command capability matrix. | `engineering/adr/004-sync-protocol-and-offline-engine.md` |
| `AC-AS-02` | Server command upload reuses `IdempotencyService` (`UNIQUE(actor_id, operation_id)`), `DbActorContext` + `tp_app` RLS, optimistic `base_version` (`409 VERSION_CONFLICT` with snapshot), 120-day age enforcement, protocol version check, and atomic domain + change-feed + audit commit. | PostgreSQL 17 integration tests (`backend/tests/integration/spike_arch_sync_01/`). |
| `AC-AS-03` | Server change feed supports cursor pagination, explicit tombstones, `410 SYNC_CURSOR_EXPIRED` when compacted, consistent `snapshot_at_cursor` with SHA-256 checksum, and a non-sensitive entitlement/revocation control stream that reaches revoked accounts even after domain RLS hides the trip. | PostgreSQL 17 integration tests (`backend/tests/integration/spike_arch_sync_01/`). |
| `AC-AS-04` | Client SQLite engine (`server_base` + `pending_operations` overlay) proves: offline create/reopen, duplicate/retry idempotency, `pull-before-ACK`, `ACK-before-pull`, dependent operation ordering/blocking, `409 VERSION_CONFLICT` draft preservation, tombstone delete, and expired-cursor atomic staging resync (including checksum failure abort) while preserving pending ops. | Mobile Jest + real on-disk SQLite 3 (`apps/mobile/tests/spike_arch_sync_01/`). |
| `AC-AS-05` | Revoke-while-offline processes entitlement control stream BEFORE domain changes, locks local scope key, purges protected server-origin cached rows (never retaining private server data for an unauthorized draft), and updates authorized scope manifest. | Mobile Jest + live cross-process E2E test. |
| `AC-AS-06` | Hard kill (`SIGKILL`) of SQLite worker mid-transaction leaves real on-disk `.db` cleanly recoverable via SQLite WAL without corrupting committed state or losing prior pending operations. | Real process kill + reopen test in `apps/mobile/tests/spike_arch_sync_01/`. |
| `AC-AS-07` | Host Walking Skeleton (`ARCH-01` host layer): real TypeScript mobile client -> real HTTP -> live FastAPI (`JwksTokenVerifier` + `tp_app` RLS) -> real PostgreSQL 17 -> real on-disk SQLite 3 -> stop API server -> reopen SQLite offline -> read Trip -> verify structured JSON logs & Prometheus metrics without leaked tokens. | Cross-process E2E verification run against live FastAPI + PostgreSQL 17. |
| `AC-AS-08` | Mobile CI checks (`pnpm install --frozen-lockfile`, `expo config`, `check:api-drift`, `typecheck`, `pnpm test`, `check:bundle:android`) and backend CI checks (`ruff`, `mypy linux+win32`, `export_openapi --check`, `check_repo_hygiene`, fast + DB integration tests) pass; shared `travel_partner` dev DB untouched; Docker restored stopped. | Full local verification suite. |
| `AC-AS-09` | Physical-device gap for `ARCH-01` is explicitly recorded as **`NOT RUN / BLOCKED ON DEVICE PREREQUISITES`** (never faked), with a clear unblock checklist; `GATE-A-PASSED` remains `NOT PASSED`. | `engineering/spikes/arch-01-sync-01-evidence.md` |
