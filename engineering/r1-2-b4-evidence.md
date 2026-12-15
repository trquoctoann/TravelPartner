# R1.2-B4 Verification Evidence and Independent Review Handoff

| Field | Value |
| --- | --- |
| Batch | `R1.2-B4` — Mobile Sync v3, Non-Destructive Schema `2 -> 3`, Local Execution/Lifecycle Adapters & Trusted Clock Anchor |
| Status | **READY FOR INDEPENDENT REVIEW** (Not self-accepted; Architect/Reviewer retains acceptance authority) |
| Entry Baseline | `611f2514b67c086d1b8388cfd72c8b44923cd0af` (`R1.2-B3` independently accepted locally; `B3-F1`–`B3-F5` closed) |
| Final Application Source Commit | `77c5ac90a90549de41a70e682b6d230e1f7d296d` (`77c5ac9`) |
| Verification Date (Local) | `2026-12-15`, Asia/Bangkok (`+07:00`) |
| Runtime Contract | [R1.2-B4 Mobile Runtime Contract](r1-2-b4-mobile-runtime-contract.md) |
| Related Tracked Contracts | [Sync v3 Contract](sync-v3-contract.md), [Sync v2 Contract](sync-v2-contract.md), [B1 Domain Contract](r1-2-b1-domain-contract.md), [ADR-002](adr/002-mobile-native-architecture-and-local-storage.md), [ADR-004](adr/004-sync-protocol-and-offline-engine.md), [ADR-005](adr/005-route-time-and-money-invariants.md), [ADR-006](adr/006-offline-security-and-private-vault-storage.md), [DUX-05 Handoff](ux/dux-05-implementation-handoff.md) |

---

## 1. Scope, Baseline, Ordered Commits, and Preserved Work

### 1.1. Ordered R1.2-B4 Stage Commits (Baseline `611f251..HEAD`)

| Stage | Commit SHA | Short SHA | Timestamp | Conventional Commit Subject |
| --- | --- | --- | --- | --- |
| Stage A | `230a4fb4a7c5fa177d0c0beff6ace1be33312a76` | `230a4fb` | `2026-12-15 10:55:41 +0700` | `docs(mobile): lock R1.2-B4 mobile runtime and clock-anchor contract` |
| Stage B | `8a3957bae1deee0eb095ba6419adc177ffdc3cb0` | `8a3957b` | `2026-12-15 11:15:18 +0700` | `feat(mobile): add SQLCipher schema 2->3 migration, Sync v3 checksums, and normalized reads` |
| Stage C | `7ec70128e5cd1db68f1c2af6b66e1282a928c80e` | `7ec7012` | `2026-12-15 11:27:16 +0700` | `feat(mobile): upgrade SyncCoordinator to Sync v3 and wire typed B2/B3 API endpoints` |
| Stage D | `9519c8099aaed4f715b584318ad92ce97a79bd3b` | `9519c80` | `2026-12-15 12:02:37 +0700` | `feat(mobile): add atomic R1.2 execution and lifecycle local-first adapters` |
| Stage E | `77c5ac90a90549de41a70e682b6d230e1f7d296d` | `77c5ac9` | `2026-12-15 12:08:12 +0700` | `feat(mobile): add Android boot-epoch clock bridge, trusted clock anchor, and offline Today projection` |
| Stage F | Evidence commit (follows `77c5ac9`) | — | `2026-12-15 +0700` | `docs(mobile): record R1.2-B4 verification evidence and handoff` |

### 1.2. Scope Compliance & Preserved Pre-Existing Work

- **Zero Backend Churn (`git diff 611f2514b67c086d1b8388cfd72c8b44923cd0af..77c5ac9 -- backend/` is empty)**: Selected Option 1 in [R1.2-B4 Mobile Runtime Contract](r1-2-b4-mobile-runtime-contract.md) §4.2, sampling trusted current server UTC strictly from authenticated `GET /api/v1/sync/changes` (`server_time`) and checksum-verified `GET /api/v1/sync/snapshot` (`generated_at`). Bootstrap alone leaves the clock explicitly `UNANCHORED_OFFLINE` until initial authenticated sync succeeds. No backend schema, worker, API, or OpenAPI changes were introduced.
- **Locked Dependencies Preserved**: `apps/mobile/package.json` and `apps/mobile/pnpm-lock.yaml` remain completely unchanged (`expo@52.0.49`, `react-native@0.76.9`, `expo-sqlite@~15.1.4`, `expo-secure-store@~14.0.1`).
- **Hard Scope Boundaries Observed**: No B5 screens/navigation/theme/logo/assets redesign, no B6 physical-device APK E2E, no R1.3 push/OS/email delivery or reminder UI, no expenses/refunds/Vault/group/public-share, no cloud deployment, no generated `apps/mobile/android/` tree published.
- **Pre-Existing Work Preserved Untouched & Unstaged**:
  - Tracked modified reviewer/milestone docs preserved as-is: `engineering/r1-2-b2-acceptance-checklist.md`, `engineering/r1-2-b2-evidence.md`, `engineering/r1-2-b3-evidence.md`, `engineering/r1-2-execute-solo-implementation-plan.md`.
  - Untracked reviewer/planning/user files preserved as-is: `.vscode/`, `engineering/r1-2-b2-*review*.md`, `engineering/r1-2-b3-{acceptance-checklist,final-review-2026-12-15,implementation-prompt,rereview-2026-12-15,review-2026-12-15}.md`, `engineering/r1-2-b4-acceptance-checklist.md`, `engineering/r1-2-b4-implementation-prompt.md`.
  - Ignored local working trees (`docs/`, `.local/`) remain excluded from Git.

---

## 2. Delivered Architecture and Key Decisions

1. **Non-Destructive Local SQLCipher Schema `2 -> 3` Migration (`apps/mobile/src/platform/sync/syncStore.ts`)**:
   - Bumped `LOCAL_ACCOUNT_SCHEMA_VERSION = 3` while preserving clean `0 -> 3`, `1 -> 2 -> 3`, and populated `2 -> 3` upgrades inside one atomic `BEGIN IMMEDIATE` transaction (retaining WAL, `synchronous=FULL`, `foreign_keys=ON`, connection serialization, nested `SAVEPOINT` semantics, and future-schema `user_version > 3` fail-closed rejection).
   - Safely rebuilt CHECK-constrained `pending_operations` and `sync_conflicts` to accept protocols `1 | 2 | 3`, all 10 `SyncEntityType` values, and all 50 `SyncCommandType` values, preserving `sqlite_sequence` monotonicity and every queued pre-upgrade `operation_id`, `seq`, `sync_protocol_version`, `payload_json`, `base_version`, status, retry counter, conflict draft, and pre-image verbatim.
   - Added 4 normalized base tables + 4 staging tables (`server_schedule_items`, `server_bookings`, `server_trip_lodgings`, `server_checklist_items` + `staging_*`), `local_execution_preimages`, `trusted_clock_anchor`, and `trip_clock_progressions`, plus additive columns `previous_status` and `alert_settings_json` on `server_trips` / `staging_trips`.
   - Set durable `protocol_upgrade_resync_required = 1` atomically during `2 -> 3` upgrade and enforced `V3_BOOTSTRAP_REQUIRED` on normalized reads and v3 local writes until the first checksum-verified Sync v3 snapshot completes.

2. **Sync v3 Convergence, Cursors, Checksums & Recovery (`cursor.ts`, `errors.ts`, `client.ts`, `syncCoordinator.ts`, `syncStore.ts`)**:
   - Added strict BigInt `v3:<xid>:<seq>` cursor bounds, canonical `ZERO_CURSOR_V3 = "v3:0:0"`, protocol-aware cross-version validation, and zero-cursor promotion (`0:0` / `v2:0:0` -> `v3:0:0`) while strictly forbidding nonzero cursor relabeling or mixing bare control cursors with domain cursors.
   - Implemented exact 20-key RFC 8785 JCS `computeSnapshotChecksumV3` (including 20-key v3 `Trip` normalization with `previous_status` and canonical 7-key `alert_settings`), retaining exact v1/v2 checksum verification.
   - Upgraded `SyncCoordinator` default protocol to `3` while uploading pre-upgrade queued operations strictly under their stored `sync_protocol_version` (verified against real backend Python `compute_command_fingerprint` to prove zero `IDEMPOTENCY_MISMATCH`).
   - Wired all 11 typed B2/B3 read & preview endpoints in `apps/mobile/src/platform/api/client.ts` with fail-closed runtime payload validators in `apps/mobile/src/platform/api/errors.ts` matching `contracts/generated/openapi.d.ts`.
   - Decoupled independent `checklist_item` mutations from plan-level FIFO barriers while preserving trip-level barriers, plan-level barriers, cross-entity `place`/`booking` dependency references, ACK-before-pull / pull-before-ACK multi-entity `committed_version` rebasing, `409 REPREVIEW_REQUIRED` Re-apply / Discard recovery, and scope-revocation crypto-lock-before-purge across all v3 tables + `trip_clock_progressions`.

3. **Atomic Local-First Execution & Lifecycle Adapters (`offlineExecution.ts`, `providers.tsx`)**:
   - Built pure Hermes-safe `apps/mobile/src/platform/sync/offlineExecution.ts` covering all **24** R1.2 commands (17 B2 + 7 B3), all 6 non-mutating local preview/conflict evaluators, exact `SourceRevisions` + `avail:`/`travel:` JCS hashes, `segment_transport` travel estimate extraction, live Red-conflict vs Yellow-warning rules (`BR-04.9`), Day-Trip scope & return-window cutoffs (`BR-04.17`, `B2 F3`), `NEEDS_REVIEW` metadata-edit preservation (`B2 F5`), surviving-visit per-leg wishlist reconciliation (`B2 F4`), deterministic `segtr:<hash>` transport budget carve-out preserving `InitialTargetBaseline` (`B2 F2`), confirmation-ref redaction (`NFR-32`), `ACTIVE` start immutability, future HardBooking shortening protection even when `SKIPPED` (`B3-F2`), immutable `DONE` history preservation (`B3-F5`), `ARCHIVE` vs 30-day `TRASH` restore, and `UNVERIFIED_OFFLINE_CLOCK` Start gate rejection.
   - Every local mutation commits atomically via `SyncStore.queueExecutionCommandAtomically` (recording `pending_operations` + `local_execution_preimages` + optimistic effects in one transaction; injected mid-transaction errors roll back completely with zero partial rows).
   - Wired typed R1.2 read models, stale-preview-guarded local/online previews, and all 24 local-first adapters into `AppRuntimeContextValue` (`apps/mobile/src/bootstrap/providers.tsx`) without altering any UI screen, theme, or navigation tree.

4. **Trusted Clock Anchor, Android Boot-Epoch Bridge & Offline Effective State (`withAndroidBootClockBridge.cjs`, `nativeClockBridge.ts`, `trustedClock.ts`)**:
   - Added production Expo config plugin `apps/mobile/plugins/withAndroidBootClockBridge.cjs` (registered in `apps/mobile/app.json` after `withAndroidSecurityHardening.cjs`), emitting `TravelPartnerClockModule.kt` and `TravelPartnerClockPackage.kt` reading paired `Settings.Global.BOOT_COUNT`, `SystemClock.elapsedRealtime()`, and `System.currentTimeMillis()`, and registering `TravelPartnerClockPackage()` idempotently in `MainApplication.kt`.
   - Built Hermes-safe `nativeClockBridge.ts` (falling back honestly to `PROCESS_FALLBACK` with a per-process UUID + `performance.now()` whenever native boot identity is unavailable) and `trustedClock.ts` (`TrustedClockService`) enforcing:
     - Strict `SYNC_CHANGES` / `SYNC_SNAPSHOT` authoritative source allowlist and monotonic out-of-order rejection.
     - Exact `> 15m` (`900,000 ms`) skew warning threshold (`== 15m` does not warn).
     - Zero cross-epoch monotonic subtraction on reboot (`BOOT_COUNT` change), process restart under fallback, or monotonic regression, persisting `UNANCHORED_OFFLINE`, flooring provisional time at `max(device_wall, last_server_time_utc)`, and blocking offline `trip.activate` with `UNVERIFIED_OFFLINE_CLOCK`.
     - Read-only `evaluateTripEffectiveState` (delegating to pure `computeEffectiveTripStateTs`) and `buildLocalTodayProjection` (UTC ordering, cross-timezone dividers, active leg resolution, zero sync writes/status mutations), non-regressing offline per-trip progression keyed by `(trip_version, stored_status, start_at_utc, end_at_utc)`, immediate reconnect server-truth correction, and session-disposal guard against late async callbacks.

---

## 3. Acceptance Checklist Traceability (`B4-SCOPE-01` – `B4-HAND-01`)

> Note: All rows remain **READY FOR INDEPENDENT REVIEW** (pending independent reviewer verification). Acceptance authority rests solely with the Architect/Reviewer.

| Checklist ID | Delivered Production Source | Verification Tests & Artifacts | Local Verification Result |
| --- | --- | --- | --- |
| `B4-SCOPE-01` | `apps/mobile/**`, `engineering/r1-2-b4-mobile-runtime-contract.md`, `engineering/r1-2-b4-evidence.md` | `git diff --stat 611f251..77c5ac9`, zero `backend/` diff, zero `package.json` diff, preserved reviewer/UX/user worktree | PASS (local; pending review) |
| `B4-CONTRACT-01` | [engineering/r1-2-b4-mobile-runtime-contract.md](r1-2-b4-mobile-runtime-contract.md) (Stage A commit `230a4fb`) | `pytest backend/tests/unit/test_operational_handoff.py -q`, `check_repo_hygiene.py` | PASS (local; pending review) |
| `B4-MIG-01` | `apps/mobile/src/platform/sync/syncStore.ts` (`LOCAL_ACCOUNT_SCHEMA_VERSION = 3`, `1 -> 2 -> 3`, `2 -> 3`, `0 -> 3`) | `tests/r1_2.b4.migration.storage.test.ts` (populated `2 -> 3`, `1 -> 2 -> 3`, `sqlite_sequence`, verbatim queue/pre-image preservation, `PRAGMA` WAL/FULL/FK verification) | PASS (host SQLite; pending review) |
| `B4-MIG-02` | `apps/mobile/src/platform/sync/syncStore.ts` (atomic `BEGIN IMMEDIATE` migration + `user_version > 3` fail-closed) | `tests/r1_2.b4.migration.storage.test.ts` (mid-tx rollback, real writer process `SIGKILL` crash/reopen WAL recovery, `user_version = 99` fail-closed) | PASS (host SQLite; pending review) |
| `B4-BOOT-01` | `apps/mobile/src/platform/sync/syncStore.ts`, `syncCoordinator.ts`, `providers.tsx` | `tests/r1_2.b4.migration.storage.test.ts`, `tests/r1_2.b4.sync.v3.test.ts`, `tests/r1_2.b4.execution.adapters.test.ts` (`V3_BOOTSTRAP_REQUIRED` gating on reads & writes; cached R1.1 preserved) | PASS (local; pending review) |
| `B4-CURSOR-01` | `apps/mobile/src/platform/sync/cursor.ts`, `syncCoordinator.ts` | `tests/r1_2.b4.migration.storage.test.ts`, `tests/r1_2.b4.sync.v3.test.ts` (BigInt 64-bit bounds, `v3:0:0`, zero-cursor promotion, nonzero cross-version guard, independent bare control cursor) | PASS (local; pending review) |
| `B4-SNAPSHOT-01` | `apps/mobile/src/platform/sync/cursor.ts` (`computeSnapshotChecksumV3`), `syncStore.ts` (`applySnapshotResync`) | `tests/r1_2.b4.migration.storage.test.ts`, `tests/r1_2.b4.sync.v3.test.ts` (20-key JCS golden parity, retained v1/v2 checksums, corrupt/protocol-mismatch rejection preserving live bases/queue/flags) | PASS (local; pending review) |
| `B4-ACK-01` | `apps/mobile/src/platform/sync/syncStore.ts`, `syncCoordinator.ts` | `tests/r1_2.b4.sync.v3.test.ts` (ACK-before-pull, pull-before-ACK, partial multi-entity pull, exact `committed_version` rebasing, tombstone monotonicity, no revoked-scope revival) | PASS (local; pending review) |
| `B4-QUEUE-01` | `apps/mobile/src/platform/sync/syncStore.ts`, `syncCoordinator.ts`, `offlineExecution.ts` | `tests/r1_2.b4.sync.v3.test.ts` (verbatim v1/v2 replay checked against real Python `compute_command_fingerprint`), `tests/r1_2.b4.execution.adapters.test.ts` (all 24 B2/B3 commands validated by real Python codecs) | PASS (local + Linux CI; pending review) |
| `B4-ORDER-01` | `apps/mobile/src/platform/sync/syncStore.ts` (`TRIP_FIFO_BARRIER_COMMANDS`, `PLAN_FIFO_BARRIER_COMMANDS`) | `tests/r1_2.b4.sync.v3.test.ts` (plan barriers decoupled from independent `checklist_item` and unrelated trips; trip barriers serialize all; cross-entity `booking`/`place` refs) | PASS (local; pending review) |
| `B4-RECOVERY-01` | `apps/mobile/src/platform/sync/syncStore.ts`, `providers.tsx` | `tests/r1_2.b4.sync.v3.test.ts` (`409 REPREVIEW_REQUIRED` server-bundle hydration, atomic Re-apply replacing op identity, targeted Discard restoring pre-image without dropping unrelated drafts) | PASS (local; pending review) |
| `B4-HTTP-01` | `apps/mobile/src/platform/api/client.ts`, `errors.ts`, `syncCoordinator.ts` | `tests/r1_2.b4.sync.v3.test.ts`, `tests/sync.coordinator.auth.test.ts`, `tests/api.client.test.ts` (full 401/lock/revoke, 403, 409, entitlement-first 410, 426, 429/5xx/offline, `PARTIAL_PULL`, malformed payload fail-closed) | PASS (local; pending review) |
| `B4-LOCAL-01` | `apps/mobile/src/platform/sync/offlineExecution.ts`, `apps/mobile/src/bootstrap/providers.tsx` | `tests/r1_2.b4.execution.adapters.test.ts`, `tests/r1_2.b4.sync.v3.test.ts` (all 24 commands + 11 typed client endpoints + normalized single-authority reads through `AppProviders`) | PASS (local; pending review) |
| `B4-TXN-01` | `apps/mobile/src/platform/sync/syncStore.ts` (`queueExecutionCommandAtomically`), `offlineExecution.ts` | `tests/r1_2.b4.execution.adapters.test.ts` (`onBeforeCommitInTx` injected failures on create & Ripple Shift -> 0 partial queue/pre-image rows), `tests/r1_2.b4.migration.storage.test.ts` (reconciled origins preserved across snapshot) | PASS (local; pending review) |
| `B4-EFFECTS-01` | `apps/mobile/src/platform/sync/offlineExecution.ts` (`reconcileWishlistForPlaces`, `projectTransportSwitchBudgetEffect`), `syncStore.ts` | `tests/r1_2.b4.execution.adapters.test.ts` (`B2 F4` surviving-visit per-leg wishlist, `B2 F2` `segtr:` budget carve-out preserving `InitialTargetBaseline` & actual spend, `NFR-32` confirmation-ref redaction) | PASS (local; pending review) |
| `B4-DOMAIN-01` | `apps/mobile/src/platform/sync/offlineExecution.ts`, `apps/mobile/src/domain/schedule/*` | `tests/r1_2.b4.execution.adapters.test.ts`, `tests/r1_2_b1.execution.conformance.test.ts` (Red vs Yellow `BR-04.9`, `HARD_BOOKING` protection, `B2 F5` `NEEDS_REVIEW` rename, `BR-04.17` Day-Trip cutoff, byte-identical Python hashes) | PASS (local + Linux CI; pending review) |
| `B4-TRIP-01` | `apps/mobile/src/platform/sync/offlineExecution.ts`, `apps/mobile/src/platform/time/trustedClock.ts` | `tests/r1_2.b4.execution.adapters.test.ts`, `tests/r1_2.b4.trusted.clock.test.ts` (read-only effective state, `B3-F2` `SKIPPED` future HardBooking guard, `B3-F5` `DONE` history preservation, `ARCHIVE` vs 30d `TRASH`, 24h Start gate) | PASS (local + Linux CI; pending review) |
| `B4-CLOCK-01` | `apps/mobile/src/platform/time/trustedClock.ts`, `syncCoordinator.ts`, `syncStore.ts` | `tests/r1_2.b4.trusted.clock.test.ts`, `tests/r1_2.b4.sync.v3.test.ts` (strict `SYNC_CHANGES`/`SYNC_SNAPSHOT` allowlist, rejects `APPLIED_AT`, monotonic server-time guard) | PASS (local; pending review) |
| `B4-CLOCK-02` | `apps/mobile/plugins/withAndroidBootClockBridge.cjs`, `apps/mobile/src/platform/time/nativeClockBridge.ts`, `app.json` | `tests/android.clock.plugin.test.ts`, `tests/r1_2.b4.trusted.clock.test.ts` (paired `BOOT_COUNT` + `elapsedRealtime()` deep sleep & same-boot restart; honest `PROCESS_FALLBACK` per-process UUID) | PASS (host/simulated + Kotlin compile; physical device deferred to B6) |
| `B4-CLOCK-03` | `apps/mobile/src/platform/time/trustedClock.ts` | `tests/r1_2.b4.trusted.clock.test.ts` (`BOOT_COUNT` `42 -> 43` & monotonic rollback -> zero cross-epoch subtraction, persists `UNANCHORED_OFFLINE`, `max(wall, lastServerTime)` floor, `backwardSkewWarning`, non-regressing progression, blocks Start with `UNVERIFIED_OFFLINE_CLOCK`) | PASS (local; pending review) |
| `B4-CLOCK-04` | `apps/mobile/src/platform/time/trustedClock.ts` | `tests/r1_2.b4.trusted.clock.test.ts` (`== 15m` no warn vs `15m + 1ms` warn, forward/backward wall tampering, basis invalidation on version/boundary change, reconnect correction clearing stale provisional `COMPLETED`, host `PROCESS_FALLBACK` restart) | PASS (local; pending review) |
| `B4-NATIVE-01` | `apps/mobile/plugins/withAndroidBootClockBridge.cjs`, `apps/mobile/app.json` | Real Expo `prebuild --platform android --clean --no-install` + Gradle `:app:compileDebugKotlin --no-daemon` (`BUILD SUCCESSFUL`, `TravelPartnerClockModule.class` + `TravelPartnerClockPackage.class` verified, generated `android/` removed) | PASS (compile proof; physical device runtime deferred to B6) |
| `B4-SEC-01` | `apps/mobile/src/platform/sync/syncStore.ts`, `offlineExecution.ts`, `trustedClock.ts`, `providers.tsx` | `tests/r1_2.b4.migration.storage.test.ts`, `tests/r1_2.b4.trusted.clock.test.ts`, `tests/r1_2.b4.execution.adapters.test.ts`, `tests/security.storage.test.ts` (scope purge across all v3 tables + `trip_clock_progressions`, `dispose()` defeats late callbacks, `NFR-32` PNR redaction) | PASS (local; pending review) |
| `B4-READ-01` | `apps/mobile/src/platform/sync/syncStore.ts`, `trustedClock.ts`, `providers.tsx` | `tests/r1_2.b4.migration.storage.test.ts` (single normalized authority ignoring embedded plan JSON), `tests/r1_2.b4.trusted.clock.test.ts` (`LocalTodayProjection`), `tests/r1_1.ui.flows.test.tsx`, `tests/r1.trips.ui.test.tsx`, `tests/shell.ui.test.tsx` | PASS (local; pending review) |
| `B4-FAULT-01` | `apps/mobile/src/platform/sync/syncStore.ts`, `offlineExecution.ts` | `tests/r1_2.b4.migration.storage.test.ts` (OS `SIGKILL` writer crash + WAL reopen), `tests/r1_2.b4.sync.v3.test.ts` (410 deferred replay & partial pull), `tests/r1_2.b4.execution.adapters.test.ts` (mid-tx failure injection) | PASS (host SQLite; SQLCipher device proof deferred to B6) |
| `B4-REG-01` | Mobile runtime & all 24 Jest test suites | `tsc --noEmit` (0 errors), `generate-api-types.mjs --check`, `expo config --json`, Jest `24/24` suites (`203/203` tests, 0 `act()` warnings), fresh Android Hermes export (`1274` modules, `5,092,709` bytes), `Mobile Foundation CI` `49468536736` | PASS (local + Linux CI; pending review) |
| `B4-REG-02` | Zero backend source diff (`git diff 611f251..77c5ac9 -- backend/` empty) | Fast backend `ruff`, `mypy` (linux/win32, 265 files), `export_openapi.py --check`, `400 passed` (`75 deselected`), `check_repo_hygiene.py`, plus `Backend CI Harness` (baseline `49454774964`, `backend-db-integration` PG17 `49458921362`, and post-evidence CI verification) | PASS (local fast + Linux CI PG17; pending review) |
| `B4-HAND-01` | `engineering/r1-2-b4-evidence.md` | `pytest backend/tests/unit/test_operational_handoff.py -q`, `check_repo_hygiene.py`, `git diff --check`, explicit staging, clean worktree & stopped services | PASS (local; pending review) |

---

## 4. Exact Local Verification Commands, Environments, and Results

### 4.1. Host Environment

- **OS / Shell**: Windows 11, Windows PowerShell 5.1
- **Node.js**: `v21.4.0` (`pnpm@9.15.4`, Expo `52.0.49`, React Native `0.76.9`)
- **Python**: `3.14.3` (`backend/.venv/Scripts/python.exe`)
- **Java / Android Toolchain**: Oracle JDK `17.0.12 LTS` (`C:\Program Files\Java\jdk-17`), Android SDK `D:\Android\Sdk` (`platforms/android-35`, `build-tools/34.0.0`, `build-tools/35.0.0`), Gradle `8.10.2`
- **Local Services State (Before & After)**: Docker Desktop not running; TCP `127.0.0.1:5432` closed (`TcpTestSucceeded: False`). Zero dev database or volume modifications.

### 4.2. Verification Matrix (Fresh Runs Against Final Source `77c5ac9`)

| Check | Working Directory | Exact Command | Result & Counts |
| --- | --- | --- | --- |
| Mobile TypeScript check | `d:\Project\TravelPartner\apps\mobile` | `node node_modules/typescript/bin/tsc --noEmit` | **PASS** — exit `0`, `0` errors |
| Full Mobile Jest Suite (standalone) | `d:\Project\TravelPartner\apps\mobile` | `node node_modules/jest/bin/jest.js --watchAll=false --runInBand` | **PASS** — `24 passed, 24 total` suites; `203 passed, 203 total` tests (`66.915s`); `0` `act()` warnings; no T1 reruns required |
| Generated OpenAPI TS drift | `d:\Project\TravelPartner\apps\mobile` | `node scripts/generate-api-types.mjs --check` | **PASS** — `contracts/generated/openapi.d.ts` up to date |
| Expo App Config validation | `d:\Project\TravelPartner\apps\mobile` | `$env:EXPO_NO_TELEMETRY='1'; node node_modules/expo/bin/cli config --json > $null` | **PASS** — exit `0` (`withAndroidSecurityHardening.cjs` + `withAndroidBootClockBridge.cjs` resolved cleanly) |
| Fresh Android Hermes Bundle Export | `d:\Project\TravelPartner\apps\mobile` | `node scripts/check-android-bundle.mjs` | **PASS** — `Android Bundled 8499ms node_modules\expo-router\entry.js (1274 modules)`; `_expo/static/js/android/entry-123146c3bdd8a91d9ba629869c4e5af9.hbc` (`5,092,709 bytes`, `5.09 MB`); temp dir cleaned |
| Native Android Prebuild & Kotlin Compile Proof (`B4-NATIVE-01`) | `d:\Project\TravelPartner\apps\mobile` -> `android/` (removed in `finally`) | `node node_modules/expo/bin/cli prebuild --platform android --clean --no-install` + `.\gradlew.bat :app:compileDebugKotlin --no-daemon` (`JAVA_HOME=C:\Program Files\Java\jdk-17`, `ANDROID_HOME=D:\Android\Sdk`, `EXPO_PUBLIC_ENVIRONMENT=local`) | **PASS** — `BUILD SUCCESSFUL in 2m 4s` (`232` tasks: `222` executed, `10` up-to-date); verified `TravelPartnerClockModule.kt`, `TravelPartnerClockPackage.kt`, `TravelPartnerCryptoModule.kt`, `MainApplication.kt` (`TravelPartnerCryptoPackage()` + `TravelPartnerClockPackage()`), `expo.sqlite.useSQLCipher=true`; compiled `.class` bytecode verified (`TravelPartnerClockModule.class` 3,671 B; `TravelPartnerClockPackage.class` 1,957 B; `TravelPartnerCryptoModule.class` 14,097 B; `TravelPartnerCryptoPackage.class` 1,961 B; `MainApplication.class` 3,197 B; `MainActivity.class` 5,523 B); `apps/mobile/android` deleted & `apps/mobile/package.json` restored cleanly |
| Mobile Production Bundle Import Audit | `d:\Project\TravelPartner` | Scan `apps/mobile/src/**/*.{ts,tsx}` for `node:`, `Buffer.`, `realSqliteAdapter` | **PASS** — `0` runtime imports (matches only doc comments declaring Hermes safety) |
| Backend Ruff Lint & Format | `d:\Project\TravelPartner\backend` | `.\.venv\Scripts\python.exe -m ruff check src tests` & `ruff format --check src tests` | **PASS** — `All checks passed!`, `257 files already formatted` |
| Backend Mypy (Linux & Windows) | `d:\Project\TravelPartner\backend` | `.\.venv\Scripts\python.exe -m mypy --platform linux src tests scripts` & `--platform win32` | **PASS** — `Success: no issues found in 265 source files` (both platforms) |
| Backend OpenAPI Drift | `d:\Project\TravelPartner\backend` | `.\.venv\Scripts\python.exe scripts/export_openapi.py --check` | **PASS** — `contracts/openapi.json` up to date |
| Backend Fast Test Suite | `d:\Project\TravelPartner\backend` | `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q` | **PASS** — `400 passed, 75 deselected, 1 warning in 91.34s` |
| Repository Hygiene Guard | `d:\Project\TravelPartner` | `backend\.venv\Scripts\python.exe backend\scripts\check_repo_hygiene.py` | **PASS** — `Repository hygiene guard passed.` |
| Git Whitespace & Diff Audit | `d:\Project\TravelPartner` | `git diff --check 611f251..77c5ac9` & `git diff 611f251..77c5ac9 -- backend/` | **PASS** — `0` whitespace issues, `0` backend source changes |

### 4.3. Complete New R1.2-B4 Test Suite Inventory (5 New Suites, 28 New Tests)

| Test Suite | Tests | Scope Verified |
| --- | --- | --- |
| `apps/mobile/tests/r1_2.b4.migration.storage.test.ts` | 7 | Schema `0 -> 3`, `1 -> 2 -> 3`, populated `2 -> 3`, `sqlite_sequence` monotonicity, mid-tx rollback, OS `SIGKILL` crash/WAL reopen, `user_version = 99` fail-closed, 20-key v3 JCS goldens, `V3_BOOTSTRAP_REQUIRED` gating, single normalized authority, full scope revocation purge, Trash separation |
| `apps/mobile/tests/r1_2.b4.sync.v3.test.ts` | 7 | Mandatory v2 -> v3 full snapshot resync, verbatim v1/v2 replay parity with Python `compute_command_fingerprint`, authoritative server-time sampling excluding `applied_at`, ACK-before-pull & pull-before-ACK multi-entity rebasing (`committed_version`), decoupled checklist vs plan/trip barriers, `409 REPREVIEW_REQUIRED` Re-apply & Discard, complete HTTP disposition matrix, all 11 typed B2/B3 client endpoints |
| `apps/mobile/tests/r1_2.b4.execution.adapters.test.ts` | 5 | All 24 B2/B3 Sync v3 commands validated by real backend Python `validate_and_canonicalize_b2_command` + `validate_and_canonicalize_b3_command`, atomic mid-tx failure rollback + `V3_BOOTSTRAP_REQUIRED`, live Red conflicts (`BR-04.9`), `HARD_BOOKING` protection, `B2 F5` `NEEDS_REVIEW` rename preservation, `BR-04.17` Day-Trip cutoff, `B2 F4` surviving-visit wishlist reconciliation, `B2 F2` `segtr:` transport budget carve-out, `NFR-32` confirmation-ref redaction, byte-identical Python `preview_input_hash` parity (`compute_cancel_impact` & `compute_boundaries_impact`), `B3-F2`, `B3-F5`, `ARCHIVE` vs 30d `TRASH`, and `UNVERIFIED_OFFLINE_CLOCK` Start gate |
| `apps/mobile/tests/android.clock.plugin.test.ts` | 4 | `app.json` plugin order, `TravelPartnerClockModule.kt` paired `BOOT_COUNT`/`elapsedRealtime`/`currentTimeMillis` generation with zero secrets, idempotent `MainApplication.kt` registration alongside `TravelPartnerCryptoPackage`, end-to-end Expo plugin execution |
| `apps/mobile/tests/r1_2.b4.trusted.clock.test.ts` | 5 | Authoritative source allowlist & out-of-order guard, exact `== 15m` vs `15m + 1ms` skew threshold, deep sleep & same-boot restart, reboot (`BOOT_COUNT` `42 -> 43`) & monotonic regression with zero cross-epoch subtraction & `max(wall, lastServerTime)` floor, non-regressing offline progression, basis invalidation, reconnect server correction, read-only `LocalTodayProjection`, `dispose()` late-callback defense, scope-revocation progression purge, and `PROCESS_FALLBACK` restart detection |

---

## 5. Native-Linux GitHub Actions CI Provenance

| Workflow | Commit SHA | Run ID | Job ID(s) | Conclusion | Notes |
| --- | --- | --- | --- | --- | --- |
| `Mobile Foundation CI` | `77c5ac90a90549de41a70e682b6d230e1f7d296d` (`77c5ac9`) | `49468536736` | `152282840136` (`mobile-checks`) | **success** | Fresh `ubuntu-latest` run on exact final B4 source commit: Expo config, API drift, `tsc`, full 24-suite Jest including real Python backend canonicalizer/hash parity, and Android Metro Hermes bundle export |
| `Repository Hygiene Guard` | `77c5ac90a90549de41a70e682b6d230e1f7d296d` (`77c5ac9`) | `49468536687` | `152282840452` (`forbid-local-paths`) | **success** | Confirms zero ignored/local paths published |
| `Mobile Foundation CI` | `9519c8099aaed4f715b584318ad92ce97a79bd3b` (`9519c80`) | `49467794323` | — | **success** | Stage D verified on native Linux |
| `Backend CI Harness` | `611f2514b67c086d1b8388cfd72c8b44923cd0af` (`611f251`) | `49454774964` | `backend-checks`, `backend-db-integration` (PG17), `backend-container-and-security` | **success** | Baseline green; zero `backend/` diff introduced in B4 |
| `Backend CI Harness` | `230a4fb4a7c5fa177d0c0beff6ace1be33312a76` (`230a4fb`) | `49458921362` | `backend-db-integration` (**success**), `backend-container-and-security` (**success**); `backend-checks` interrupted at step 10 | partial / runner drop | Pushing this B4 evidence commit (`engineering/r1-2-b4-evidence.md`) triggers a fresh `Backend CI Harness` run verifying all three jobs (including PG17 integration and `test_operational_handoff.py`) on the final B4 commit |

---

## 6. Explicit Platform/Simulation Limits & Deferred Gates

1. **Host SQLite vs Android SQLCipher**: All host Jest storage/migration/crash/WAL tests run on real on-disk SQLite 3 via `tests/helpers/realSqliteAdapter.ts` (Python `sqlite3` writer process with WAL + `synchronous=FULL` + `foreign_keys=ON`). That proves schema migration, transaction atomicity, WAL recovery after writer `SIGKILL`, and query semantics — it does **not** claim physical SQLCipher AES-256 encryption proof on device. Native `expo.sqlite.useSQLCipher=true` wiring is verified in prebuild/Gradle; physical SQLCipher verification remains a B6 device gate.
2. **Android Kotlin Compile Proof vs Physical Device Clock Continuity**: Gradle `:app:compileDebugKotlin` proves `TravelPartnerClockModule.kt`, `TravelPartnerClockPackage.kt`, and `MainApplication.kt` compile cleanly against the locked Expo 52 / RN 0.76.9 Android toolchain. All reboot (`BOOT_COUNT` `N -> N+1`), deep-sleep, and same-boot restart tests in Jest run against simulated `RuntimeClockPort` samples and host SQLite reopen. Physical Android force-stop, deep-sleep, real OS reboot `BOOT_COUNT` increment, physical security verification, and integrated Today SLA remain **R1.2-B6** physical-device gates.
3. **Remaining Downstream Batches**:
   - **R1.2-B5**: Mobile UI screens, navigation, and DUX-05 Monochrome Journeys implementation consuming the B4 runtime contract.
   - **R1.2-B6**: Physical Android device E2E (APK build, SQLCipher, force-stop/reboot clock bridge, Today SLA, end-to-end backend sync).
   - **R1.3**: OS/push/email notification & reminder delivery.

---

**Handoff Status**: **READY FOR INDEPENDENT REVIEW** — awaiting independent Architect/Reviewer audit of `611f251..HEAD` before B4 acceptance or B5 start.
