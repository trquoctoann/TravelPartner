# R1.2-B4 Mobile Runtime, Sync v3, Execution Adapter & Trusted Clock Contract

| Attribute | Value |
| --- | --- |
| Status | **Locked for R1.2-B4 Implementation** |
| Date | `2026-12-15` |
| Baseline | `611f2514b67c086d1b8388cfd72c8b44923cd0af` (`R1.2-B3` locally accepted; `B3-F1`–`B3-F5` closed) |
| Scope | `R1.2-B4` mobile local SQLCipher persistence (`schema 2 -> 3`), Sync v3 convergence/recovery, typed local execution & lifecycle adapters, durable pre-images, trusted boot-epoch clock anchoring, and offline effective trip state |
| Related Contracts | [ADR-002](adr/002-mobile-native-architecture-and-local-storage.md), [ADR-004](adr/004-sync-protocol-and-offline-engine.md), [ADR-005](adr/005-route-time-and-money-invariants.md), [ADR-006](adr/006-offline-security-and-private-vault-storage.md), [Sync v3 Contract](sync-v3-contract.md), [DUX-05 Handoff](ux/dux-05-implementation-handoff.md) |

> [!IMPORTANT]
> This contract locks the `R1.2-B4` mobile runtime boundary before application code changes. It introduces **zero** B5 UI screens/navigation/theme changes, **zero** B6 physical-device E2E scope, **zero** backend PostgreSQL schema changes, and **zero** SDK/dependency upgrades (`apps/mobile/package.json` remains locked at Expo `52.0.49` / React Native `0.76.9`).

---

## 1. Local SQLCipher Schema `2 -> 3` & Migration Contract

### 1.1. Version & Transaction Discipline
- `LOCAL_ACCOUNT_SCHEMA_VERSION = 3` (advanced from `2`).
- Every initialization and migration (`0 -> 3`, `1 -> 3`, `2 -> 3`) runs inside a **single keyed `BEGIN IMMEDIATE` transaction** through `ExpoSqlCipherAdapter` (`PRAGMA journal_mode = WAL`, `PRAGMA synchronous = FULL`, `PRAGMA foreign_keys = ON`, FIFO operation serialization, nested `SAVEPOINT`s).
- Any database with `PRAGMA user_version > 3` fails closed with an explicit upgrade error without mutating any table.
- Any failure mid-migration rolls back atomically, leaving `PRAGMA user_version` and every pre-existing table untouched so reopening retries cleanly.

### 1.2. Preserved & Extended Tables

| Table | Change in Schema v3 | Notes / Invariants |
| --- | --- | --- |
| `account_profile`, `sync_meta`, `entitlement_scopes` | Preserved intact | Holds cursors, protocol metadata, auth/protocol states, validated current execution-engine `server_tzdb_version` (written strictly from authenticated engine responses, never from historical entity tags), and scope lock flags. |
| `server_trips`, `staging_snapshot_trips` | Add `previous_status TEXT NULL`, `alert_settings_json TEXT NULL` | Preserves all existing v1/v2 trip rows; v3 upserts store `previous_status` and canonical 7-key `alert_settings_json`. |
| `server_candidate_routes`, `server_trip_plans`, `server_trip_budgets`, `server_places`, `server_wishlist_items` (+ `staging_snapshot_*`) | Preserved intact | Existing R1.1 cache and staging tables remain untouched. |
| `server_schedule_items`, `staging_snapshot_schedule_items` | **New** | Normalized v3 authority for `ScheduleItem` (`id`, `plan_id`, `trip_id`, `scope_id`, `item_key`, `leg_key`, `day_trip_key`, `day_index`, `fixity`, `plan_status`, `execution_status`, `version`, `deleted_at`, `created_at`, `updated_at`, `payload_json`). |
| `server_bookings`, `staging_snapshot_bookings` | **New** | Normalized v3 authority for `Booking` (`id`, `plan_id`, `trip_id`, `scope_id`, `booking_key`, `is_hard_booking`, `target_kind`, `target_id`, `status`, `version`, `deleted_at`, `created_at`, `updated_at`, `payload_json`). Redacted confirmation refs only (`confirmation_ref_redacted`), never raw PNR in server cache. |
| `server_trip_lodgings`, `staging_snapshot_trip_lodgings` | **New** | Normalized v3 authority for `TripLodging` (`id`, `plan_id`, `trip_id`, `scope_id`, `leg_key`, `booking_id`, `version`, `deleted_at`, `created_at`, `updated_at`, `payload_json`). |
| `server_checklist_items`, `staging_snapshot_checklist_items` | **New** | Normalized v3 authority for manual `ChecklistItem` (`id`, `trip_id`, `scope_id`, `status`, `phase`, `due_date`, `linked_place_id`, `linked_booking_id`, `version`, `deleted_at`, `created_at`, `updated_at`, `payload_json`). |
| `pending_operations` | **Non-destructive CHECK rebuild** | Expands `sync_protocol_version IN (1, 2, 3)`, all 10 `entity_type` values, and all 50 `command_type` values (`26` v1/v2 + `17` B2 + `7` B3). Copies every existing v1/v2 row verbatim (`seq`, `operation_id`, `entity_type`, `entity_id`, `scope_id`, `command_type`, `sync_protocol_version`, `base_version`, `payload_json`, `client_created_at`, `status`, `error_code`, `error_detail`, `retry_count`) and preserves `sqlite_sequence` monotonicity. |
| `sync_conflicts` | **Non-destructive CHECK rebuild** | Expands `entity_type` CHECK to all 10 entity types while preserving every existing v1/v2 conflict row verbatim (`local_draft_json`, `server_snapshot_json`, `server_bundle_json`, `impact_preview_json`, `rule_set_version`, `blocking_reasons_json`, `server_version`, `resolution_status`, `created_at`). |
| `local_structure_preimages` | Preserved intact | Continues backing `route.structure.apply` and `plan.structure.apply` pre-images. |
| `local_execution_preimages` | **New** | Durable atomic pre-images, optimistic multi-entity overlay effects, and causal dependency metadata for v3 execution & lifecycle commands (`operation_id PRIMARY KEY`, `command_type`, `entity_type`, `entity_id`, `scope_id`, `base_revision`, `rule_set_version`, `preview_input_hash`, `pre_image_json`, `optimistic_effects_json`, `dependency_meta_json`, `created_at`). |
| `reconciled_pull_origins` | Preserved intact | Tracks pull-before-ACK multi-entity origins across paginated pulls and `410` snapshot recovery (`SNAPSHOT_AWAITING_REPLAY` sentinel preserved). |
| `trusted_clock_anchor` | **New** | Encrypted per-account trusted clock anchor (`id INTEGER PRIMARY KEY CHECK (id = 1)`, `server_time_utc`, `monotonic_ms`, `clock_epoch_id`, `wall_clock_at_anchor_utc`, `anchor_state`, `clock_source`, `updated_at`). |
| `trip_clock_progressions` | **New** | Encrypted per-trip monotonic effective-state progression (`trip_id PRIMARY KEY`, `scope_id`, `highest_effective_state`, `basis_trip_version`, `basis_stored_status`, `basis_start_at_utc`, `basis_end_at_utc`, `basis_evaluated_at_utc`, `updated_at`). |

### 1.3. Single-Authority Read Model & `V3_BOOTSTRAP_REQUIRED` Gating
- **Upgrade flag atomicity**: Migrating `2 -> 3` (or `1 -> 3`) writes `protocol_upgrade_resync_required = "1"` and retains `synced_protocol_version = "2"` (or `"1"`) inside the exact same transaction as `PRAGMA user_version = 3`. Clean initialization (`0 -> 3`) writes `synced_protocol_version = "3"` and `protocol_upgrade_resync_required = "0"`.
- **Availability gating**:
  - `SyncStore.getV3BootstrapStatus()` returns `{ state: "READY" | "V3_BOOTSTRAP_REQUIRED", syncedProtocolVersion, protocolUpgradeResyncRequired, cursor }`.
  - While `state === "V3_BOOTSTRAP_REQUIRED"`:
    - Existing R1.1 reads (`trips`, `candidate_routes`, `trip_plans`, `trip_budgets`, `places`, `wishlist_items`) remain readable and intact.
    - Existing queued v1/v2 `pending_operations` remain preserved verbatim.
    - All normalized R1.2 read adapters return an explicit typed envelope `{ availability: "V3_BOOTSTRAP_REQUIRED", ... }` rather than fabricating empty schedule/booking/lodging/checklist arrays.
    - All new R1.2 v3 mutation/preview/apply adapters fail closed with `V3BootstrapRequiredError` (`code: "V3_BOOTSTRAP_REQUIRED"`).
    - `SyncCoordinator` runs a verified `GET /api/v1/sync/snapshot?protocol_version=3` swap **before** polling `GET /api/v1/sync/changes?protocol_version=3` or uploading any `sync_protocol_version === 3` command.
- **Single authority after v3 bootstrap**: Once `synced_protocol_version >= 3` and `protocol_upgrade_resync_required === "0"`, `server_schedule_items`, `server_bookings`, `server_trip_lodgings`, and `server_checklist_items` combined with ordered unreconciled `pending_operations` / `local_execution_preimages` form the **sole local authority** for execution entities. Legacy embedded arrays inside `server_trip_plans.payload_json` never act as a competing source of truth.

---

## 2. Sync v3 Protocol, Queue Ordering & Recovery Contract

### 2.1. Cursors & RFC 8785 JCS Snapshot Checksum
- Domain cursors:
  - v1: `<xid>:<seq>` (`ZERO_CURSOR = "0:0"`)
  - v2: `v2:<xid>:<seq>` (`ZERO_CURSOR_V2 = "v2:0:0"`)
  - v3: `v3:<xid>:<seq>` (`ZERO_CURSOR_V3 = "v3:0:0"`)
- All tuple parsing uses 64-bit `BigInt` (`0 <= xid <= 2^64 - 1`, `0 <= seq <= 2^63 - 1`, rejecting leading zeros, negative integers, whitespace-padded or malformed strings).
- Any non-zero v1 (`<xid>:<seq>`) or non-zero v2 (`v2:<xid>:<seq>`) domain cursor on a v3 runtime triggers mandatory v3 full snapshot resync; clients **never** relabel a non-zero v2 cursor as `v3:`.
- Control cursor (`control_cursor` / `latest_control_cursor`) remains bare `<xid>:<seq>` independent of domain protocol version.
- `computeSnapshotChecksumV3` hashes the exact 20-key RFC 8785 JCS object defined in [Sync v3 Contract](sync-v3-contract.md) §3.1 (`protocol_version: 3`, `snapshot_cursor`, `authorized_scopes`, all 10 entity collections + 7 tombstone collections), normalizing every `Trip` in `items` to its exact 20-key v3 projection (`previous_status` + canonical 7-key `alert_settings`), while preserving exact 18-key v1/v2 checksum verification.

### 2.2. Multi-Entity Convergence, Barriers & Queue Ordering
- **Default protocol**: Upgraded `SyncCoordinator` defaults to `protocolVersion = 3`, while existing v1/v2 callers may explicitly configure `protocolVersion: 1 | 2`. Every queued command is dispatched with its own stored `sync_protocol_version` (`1`, `2`, or `3`), guaranteeing zero `IDEMPOTENCY_MISMATCH` on pre-upgrade v1/v2 replay.
- **ACK-before-pull & pull-before-ACK**:
  - `applyCommandAck` upserts every authorized entity in `affected_entities` (across all 10 entity types), deletes `local_structure_preimages`, `local_execution_preimages`, `reconciled_pull_origins`, and `pending_operations` for `operationId`, and rebases dependent `PENDING` operations strictly to each affected entity's `committed_version` (never mutating `base_version` on hash-bound preview commands).
  - `applyPullBatch` processes `entitlement_events` first, upserts/tombstones all 10 entity types monotonically (`version >= existing.version`, tombstone-safe), retains multi-entity `reconciled_pull_origins` across `has_more = true` pages and `410` snapshot swaps (`SNAPSHOT_AWAITING_REPLAY`), and rebases dependent ops without double-projecting already-reconciled targets.
- **Causal Ordering & Barrier Classes (`getNextUploadableOperation`)**:
  1. **Per-entity FIFO**: No operation uploads while an earlier op (`seq < candidate.seq`) on the same `(entity_type, entity_id)` exists in any status (`PENDING`, `CONFLICT`, `FAILED_TERMINAL`).
  2. **Trip-level lifecycle barriers** (`trip.create`, `trip.delete`, `trip.finalize_route`, `trip.start_known_route`, `trip.return_to_exploring`, `trip.activate`, `trip.complete`, `trip.cancel`, `trip.archive`, `trip.restore`, `trip.update_boundaries`): Wait for all earlier ops on `scope_id` and block all later ops on `scope_id` until resolved.
  3. **Plan-level execution barriers** (`plan.structure.apply`, `plan.dates.materialize`, `plan.transit.select_option`, `plan.boundary_transit.set`, `schedule.item.create`, `schedule.item.update`, `schedule.item.delete`, `schedule.item.pin_toggle`, `schedule.ripple_shift.apply`, `schedule.disruption.apply`, `schedule.transport.switch`, `booking.upsert`, `booking.cancel`, `needs_review.resolve`, `lodging.upsert`, `lodging.delete`, `trip.settings.update`): Serialize against other plan-coupled ops (`trip_plan`, `schedule_item`, `booking`, `trip_lodging`, `trip_budget`, `wishlist_item`, `trip`) on the same `scope_id`, while **never** blocking independent `checklist_item` commands or operations on unrelated trips.
  4. **Explicit cross-entity references**:
     - `wishlist.upsert`, `schedule.item.create`, `schedule.item.update`, `booking.upsert`, and `checklist.item.create`/`update` referencing a `place_id` / `linked_place_id` whose `place.create_manual` is still queued wait until that place commits.
     - `lodging.upsert` and `checklist.item.create`/`update` referencing a `booking_id` / `linked_booking_id` whose `booking.upsert` is still queued wait until that booking commits.
  5. **Hash-bound commands never silently rebased**: `route.structure.apply`, `plan.structure.apply`, `plan.dates.materialize`, `schedule.ripple_shift.apply`, `schedule.disruption.apply`, `schedule.transport.switch`, `trip.cancel`, `trip.update_boundaries`.

### 2.3. HTTP Disposition & Cryptographic Erasure Matrix
- Preserves full R1.0/R1.1 HTTP matrix:
  - `401 UNAUTHENTICATED` -> single-flight refresh; `REAUTH_REQUIRED` offline; `LOCKED_REAUTH_REQUIRED` on terminal refresh rejection (fail-closed `auth_lock_marker.json`, SQLCipher closed before UI).
  - `401 SESSION_REVOKED` -> immediate fail-closed account wipe.
  - `403` -> pull control stream first; wipe if revoked; otherwise mark terminal only when pull completes `OK` and op remains pending.
  - `409 IDEMPOTENCY_IN_PROGRESS` -> keep `PENDING`, honor `Retry-After`, return `RETRY_LATER`.
  - `409 REPREVIEW_REQUIRED` / `409 VERSION_CONFLICT` -> hydrate `server_bundle` / `server_snapshot` (including normalized `bookings`, `schedule_items`, `trip_lodgings`, `checklist_items`), preserve `local_draft_json`, `impact_preview_json`, `rule_set_version`, `blocking_reasons_json`, mark `CONFLICT`, and support atomic in-place Re-apply (new `operation_id`, preserved `seq`) and targeted Discard (reverting local pre-image without touching server rows or unrelated ops).
  - `409 SYNC_OPERATION_EXPIRED` / `409 IDEMPOTENCY_MISMATCH` / `400` / `404` / `422` -> `FAILED_TERMINAL` (`Sync failed`), preserving user draft.
  - `410 SYNC_CURSOR_EXPIRED` -> apply attached `entitlement_events` (crypto-erase first) before fetching verified v3 snapshot, preserving unconfirmed local creates/pending ops/pre-images.
  - `426 SYNC_PROTOCOL_UNSUPPORTED` -> `protocol_state = "UPGRADE_REQUIRED"`, pause sync without losing drafts.
  - `429` / `5xx` / transport error -> bounded exponential backoff (`2s..300s`, ±20% jitter, `Retry-After` floor).
  - `PARTIAL_PULL` -> pause `pushPending()` until incremental pull drains completely.
- **Crypto Lock-Before-Purge**: Revocation runs `lockRevokedScopes` (`key_locked = 1`) -> `onScopeRevoked(scopeId)` (destroys `scope_dek`) -> `purgeRevokedScopeInTx` deleting every trip-scoped row across all 9 trip-scoped `server_*` / `staging_snapshot_*` tables, `local_structure_preimages`, `local_execution_preimages`, `reconciled_pull_origins`, `sync_conflicts`, `pending_operations`, and `trip_clock_progressions`. Account wipe/logout/switch destroys the encrypted SQLCipher DB including `trusted_clock_anchor`.

---

## 3. Typed Mobile Execution & Lifecycle Adapter Contract (for B5)

All production read/write/preview/Apply/recovery adapters are exposed through `AppRuntimeContextValue` (`apps/mobile/src/bootstrap/providers.tsx`) backed by `SyncStore`, `offlineExecution.ts`, `SyncCoordinator`, and `TrustedClockService`, with strict account/scope checks and zero duplicate screen caches.

### 3.1. Authorized Local Read Adapters (Read-Only — Never Mutate Trip Status)
- `v3BootstrapStatus`: `{ state: "READY" | "V3_BOOTSTRAP_REQUIRED", syncedProtocolVersion, protocolUpgradeResyncRequired, cursor }`
- `loadTripScheduleItems(tripId)` -> `V3ScopedReadResult<readonly VisibleEntityOverlay<StoredScheduleItemDto>[]>`
- `loadTripBookings(tripId)` -> `V3ScopedReadResult<readonly VisibleEntityOverlay<StoredBookingDto>[]>`
- `loadTripLodgings(tripId)` -> `V3ScopedReadResult<readonly VisibleEntityOverlay<StoredTripLodgingDto>[]>`
- `loadTripChecklist(tripId)` -> `V3ScopedReadResult<readonly VisibleEntityOverlay<StoredChecklistItemDto>[]>`
- `evaluateTripConflictsLocal(tripId, options?)` -> `V3ScopedReadResult<LocalConflictEvaluation>` (reuses pure B1 `evaluateScheduleConflictsTs` with authoritative `Trip.alert_settings` and local overlays)
- `loadTripTodayLocal(tripId, options?)` -> `V3ScopedReadResult<LocalTodayProjection>` (combines `TrustedClockService` effective state + pure `computeEffectiveTripStateTs` + UTC-ordered items + active leg + timezone dividers; strictly read-only!)
- `listTripPendingChanges(tripId)` -> per-operation queue status (`Needs review` | `Waiting for an earlier change` | `Waiting to sync` | `Sync failed`) with operation ID, command type, affected entity, and dependency reason.

### 3.2. Authoritative Preview & Atomic Local-First Mutation Adapters (All 24 v3 Commands)
Every local-first mutation runs inside ONE serialized `BEGIN IMMEDIATE` SQLite transaction (`SyncStore.queueExecutionCommandAtomically`), loading the authoritative trip bundle (server bases + preceding overlays + `server_tzdb_version`) and executing all domain/preview-hash/state validations **inside `prepareInTx(tx)`** (threading `tx` through all `SyncStore` read helpers). Sequential non-structural pending edits on the same `(entity_type, entity_id)` defer `base_version = null` until ACK/discard rebasing binds the exact server `committed_version`, preventing lost concurrent local intent (`B4-F4`). Every adapter preserves exact `HH:MM:SS` seconds, `RELATIVE_DAY` null-UTC semantics, `DATE_ONLY` due dates, exact minor-unit strings, and never mutates `InitialTargetBaseline` or fabricates unknown prices/actual spending:
- **Authoritative Context & TZDB Parity (`B4-F1`)**: `buildLocalExecutionContext` never fabricates a hard-coded `tzdb_version` and never infers current execution-engine authority from historical per-record confirmation tags (`schedule_items`, `bookings`, `materialized_events`). Validated current execution-engine `server_tzdb_version` is persisted in `sync_meta` strictly from authenticated current-engine responses (`previewRippleShiftOnline`, `previewDisruptionRecoveryOnline`, `previewTransportSwitchOnline`, `previewMaterializeTripDatesOnline`, or explicit `setServerTzdbVersion`), and is never overwritten by historical entity tags during snapshot, pull, or ACK ingestion. If no validated current engine basis is available locally, hash-bound execution previews and applies fail closed with `SERVER_TZDB_BASIS_UNAVAILABLE`. Per-record historical confirmation tags remain preserved verbatim inside `ExecutionScheduleContext` while `context.tzdb_version` carries the current engine basis. Context assembly matches backend `execution_adapter.py` across `PlaceAvailability` (opening hours, coordinates, category, and forward-compatible `peak_hours`/`suggested_duration_minutes` when present on wire), `PlaceOpeningOverride`, string/object `dismissed_warnings`, `CANCELLED` booking revisions, `backup_candidates`, `segment_transport`, and JCS `availability_revision`/`travel_estimates_revision`.
- **Authoritative Local Temporal Projection (`B4-F2`)**: Local `schedule.item.create`/`update`, `booking.upsert`, and `needs_review.resolve` derive `start_utc`, `end_utc`, `offset_seconds`, `fold`, `start_minute`, `end_minute`, and `tzdb_version` via `resolveTemporalFieldsLocal` (matching `r1_2_b2_codec.py`). `projectMutatedB1ItemsToWire` resolves `FIXED_LOCAL` through `resolveExecutionItemTs` so shifted dated items always retain derived UTC, `FIXED_INSTANT` preserves confirmed instant authority, `RELATIVE_DAY` remains undated, and untouched items retain their original version.
- **Multi-Entity Booking & Needs-Review Effects (`B4-F3`)**: `booking.upsert`, `booking.cancel`, and `needs_review.resolve` atomically project linked `HARD_BOOKING` schedule items using deterministic RFC 4122 UUIDv5 (`deterministicScheduleItemUuid(planId, "hb:" + bookingKey)` via Hermes-safe `uuidV5Pure`), enforce the `<= 1,000` active item cap and `BOOKING_LINKED_TO_INCLUDED_TRANSIT` / `BOOKING_LINKED_ESTIMATE_MISSING` guards, reconcile wishlist leg assignments, redact confirmation refs (`NFR-32`), and recompute three-view `trip_budget` totals (`unbooked_estimates_minor`, `confirmed_bookings_minor`, `current_forecast_total_minor`, `forecast_revision`, `version`) without altering `initial_target_budget_*` or `actual_spending_total_*`.
- **Transactional Trip State / Action Guard Matrix (`B4-F5`)**: Enforced inside `prepareInTx(tx)`:
  - Schedule, Booking, Lodging, NeedsReview, and Execution Previews/Applies require `PLANNING | ACTIVE` (`TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE` on `EXPLORING`, `COMPLETED`, `CANCELLED`, `ARCHIVED`; `TRIP_DELETED` on trashed trips).
  - `trip.settings.update` requires `EXPLORING | PLANNING | ACTIVE` (`INVALID_STATE_TRANSITION` on terminal/archived trips; `TRIP_DELETED` on trashed trips).
  - `checklist.item.*` requires a non-deleted trip (`TRIP_DELETED` on trashed trips, matching backend `_load_active_trip_for_checklist`).
  - Lifecycle commands (`trip.activate`, `trip.complete`, `trip.cancel`, `trip.archive`, `trip.restore`, `trip.update_boundaries`) enforce B3 state-transition, 30-day trash, and archive-restore rules.
- **Schedule (8 commands)**:
  - `queueScheduleItemCreateLocalFirst`, `queueScheduleItemUpdateLocalFirst`, `queueScheduleItemDeleteLocalFirst`, `queueScheduleItemSetStatusLocalFirst`, `queueScheduleItemPinToggleLocalFirst`
  - `previewRippleShiftLocal` / `previewRippleShiftOnline` + `queueRippleShiftApplyLocalFirst`
  - `previewDisruptionRecoveryLocal` / `previewDisruptionRecoveryOnline` + `queueDisruptionApplyLocalFirst`
  - `previewTransportSwitchLocal` / `previewTransportSwitchOnline` + `queueTransportSwitchLocalFirst`
- **Bookings, Needs Review & Lodgings (5 commands)**:
  - `queueBookingUpsertLocalFirst`, `queueBookingCancelLocalFirst`, `queueNeedsReviewResolveLocalFirst`
  - `queueLodgingUpsertLocalFirst`, `queueLodgingDeleteLocalFirst`
- **Checklist (4 commands — decoupled from plan barriers)**:
  - `queueChecklistItemCreateLocalFirst`, `queueChecklistItemUpdateLocalFirst`, `queueChecklistItemSetStatusLocalFirst`, `queueChecklistItemDeleteLocalFirst`
- **Trip Lifecycle, Boundaries & Settings (7 commands)**:
  - `queueTripActivateLocalFirst` (enforces 24h early-activation window & fails closed when offline clock is `UNANCHORED_OFFLINE`!), `queueTripCompleteLocalFirst`
  - `previewTripCancelLocal` / `previewTripCancelOnline` + `queueTripCancelLocalFirst`
  - `queueTripArchiveLocalFirst`, `queueTripRestoreLocalFirst` (`restore_kind: "ARCHIVE" | "TRASH"` explicit, 30-day trash check)
  - `previewTripBoundariesLocal` / `previewTripBoundariesOnline` + `queueTripBoundariesUpdateLocalFirst`
  - `queueTripSettingsUpdateLocalFirst`
- **Stale Preview & Recovery**:
  - `assertFreshPreviewRevision` rejects stale async previews whenever live `(tripVersion, planRevision, previewInputHash)` drifted before Apply.
  - `resolveRepreviewReapplyLocalFirst` & `resolveRepreviewDiscardLocalFirst` support all preview-backed v2 and v3 commands cleanly.

---

## 4. Trusted Clock Anchoring, Android Boot-Epoch Bridge & Offline Effective State Contract

### 4.1. Pure Domain Boundary
- `computeEffectiveTripStateTs` in `apps/mobile/src/domain/time/index.ts` remains **100% pure** (zero ambient `Date.now()`, zero I/O, zero anchor persistence). All anchor storage, monotonic math, skew detection, boot-epoch detection, and progression tracking live in `apps/mobile/src/platform/time/trustedClock.ts`.

### 4.2. Authoritative Server Time Sampling Policy
- **Chosen Design (Option 1 — Zero Backend Churn)**:
  - Trusted current server UTC is sampled **strictly** from authenticated `GET /api/v1/sync/changes` (`server_time`) and authenticated `GET /api/v1/sync/snapshot` (`generated_at`) responses.
  - `POST /api/v1/account/bootstrap` does not carry a current-time field; after bootstrap alone (before the immediate initial authenticated sync returns `server_time` or `generated_at`), the clock state remains explicitly `UNANCHORED_OFFLINE`.
  - **Strictly forbidden sources**: replayed `POST /api/v1/sync/commands.applied_at`, historical entity timestamps (`account.updated_at`, `trip.updated_at`), unauthenticated or error responses, and local device wall clock (`Date.now()`).
  - **Monotonic server-time guard**: If an incoming server timestamp is earlier than an already-persisted anchored `server_time_utc` (e.g., out-of-order delayed response), it is ignored rather than regressing the anchor.

### 4.3. Runtime Clock Port & Android Native Boot-Epoch Bridge
- **Injected `RuntimeClockPort`**:
  - `readSample(): Promise<RuntimeClockSample>` returns `{ wallClockMs, monotonicMs, clockEpochId, source, bootCount }`.
- **Android Production Native Module (`TravelPartnerClockModule.kt` + `TravelPartnerClockPackage.kt`)**:
  - Emitted and registered in `MainApplication.kt` by Expo config plugin `apps/mobile/plugins/withAndroidBootClockBridge.cjs` (listed in `apps/mobile/app.json`).
  - Exposes `@ReactMethod fun readBootClockSample(promise: Promise)` reading paired `Settings.Global.getInt(contentResolver, Settings.Global.BOOT_COUNT, -1)` and `SystemClock.elapsedRealtime()` (deep-sleep-aware monotonic milliseconds) alongside `System.currentTimeMillis()` in one call, formatting `clockEpochId = "android-boot:<bootCount>"` when `bootCount >= 0`.
  - When native module or `BOOT_COUNT` is unavailable (host Jest, web, restricted runtime), falls back cleanly to a process-scoped UUID (`"process:<uuid>"`) paired with `performance.now()` (never fabricating a cross-process boot epoch).

### 4.4. Anchor Evaluation, Skew Threshold, Reboot Recovery & Reconnect Correction
- **Skew Threshold**: `CLOCK_SKEW_WARNING_THRESHOLD_MS = 900_000` (15 minutes). Warning triggers strictly at `|wallClockMs - trustedNowMs| > 900_000` (exact `15m` / `900_000 ms` does **not** warn; `15m + 1ms` warns).
- **Same-Boot Anchored Evaluation** (`anchorState === "ANCHORED"` AND `sample.clockEpochId === anchor.clockEpochId` AND `sample.monotonicMs >= anchor.monotonicMs`):
  - `trustedNowMs = anchorServerUtcMs + (sample.monotonicMs - anchor.monotonicMs)`.
  - Immune to device wall-clock forward/backward edits and timezone changes; advances accurately across Android deep sleep and same-boot app restarts.
- **Unanchored / Boot-Epoch Changed / Monotonic Rollback Evaluation**:
  - Triggered when no anchor exists, `anchorState === "UNANCHORED_OFFLINE"`, `sample.clockEpochId !== anchor.clockEpochId` (`BOOT_COUNT` incremented `N -> N+1` or process restart under fallback), or `sample.monotonicMs < anchor.monotonicMs`.
  - **Zero cross-epoch subtraction**: Never subtracts monotonic values from different epochs.
  - Persists `anchor_state = "UNANCHORED_OFFLINE"` on existing anchors.
  - Computes safe fallback display clock `fallbackNowMs = Math.max(sample.wallClockMs, lastServerTimeMs)` (never regressing below `last_server_time_utc`), sets `backwardSkewWarning = sample.wallClockMs < lastServerTimeMs`, sets `isTrustedNow = false` and `unverifiedClockReason = "UNVERIFIED_OFFLINE_CLOCK"`.
  - `BR-ST10` / manual `trip.activate` start-gate checks fail closed with `UNVERIFIED_OFFLINE_CLOCK` when offline without a trusted anchor.
- **Effective Trip State, Non-Regressing Offline Progression, Transactional Revocation & Stale-Basis Revalidation (`B4-F6`, `B4-F7`)**:
  - Read-only evaluation invokes pure `computeEffectiveTripStateTs` using `effectiveNowUtc` (`trustedNowUtc` when anchored, `fallbackNowUtc` when unanchored) and never mutates stored `Trip.status` or queues sync writes.
  - Per-trip `trip_clock_progressions` tracks `highest_effective_state` (`PLANNING < ACTIVE < COMPLETED`) bound to `(basis_trip_version, basis_stored_status, basis_start_at_utc, basis_end_at_utc)`.
  - `TrustedClockService.evaluateTripEffectiveState` re-checks service disposal, `isScopeAccessible(trip.scopeId)`, and exact live trip basis (`id`, `scopeId`, `deletedAt`, `version`, `status`, `startAtUtc`, `endAtUtc`) across every `await` seam and every return path (terminal/non-progressing, no-save, and post-save).
  - If revoked, purged, or disposed mid-flight, evaluation fails closed with `ScopeAccessRevokedError` and writes zero progression rows.
  - If `saveTripClockProgression` returns `STALE_TRIP_BASIS` or live source-basis drift is detected on any return path (e.g., mid-read `CANCELLED`, `COMPLETED`, `ARCHIVED -> PLANNING`, or version/boundary update), evaluation consumes the invalidation, reloads the live trip, and re-evaluates cleanly (up to a bounded retry limit, after which it fails closed with `StaleTripBasisError` rather than returning obsolete lifecycle state or Start eligibility). Both `OfflineEffectiveTripStateResult` and `LocalTodayProjection` carry the exact `EvaluatedTripSourceBasis` (`tripId`, `scopeId`, `version`, `status`, `startAtUtc`, `endAtUtc`, `startTimezone`, `endTimezone`); `buildLocalTodayProjection`, `providers.tsx:loadTripTodayLocalFirst` (`loadConsistentTripTodayProjection`), and `providers.tsx:evaluateTripEffectiveStateLocalFirst` (`loadConsistentTripEffectiveState`) validate `tripMatchesEvaluatedBasis` after inner evaluation/projection, reload cleanly on source drift, and enforce a pure synchronous runtime-attachment and clock-disposal guard **after** the final awaited trip and scope reads with zero further awaited work before returning protected data (`ScopeAccessRevokedError` on detach, disposal, or teardown closure; `StaleTripBasisError` on bounded churn exhaustion).
  - `SyncStore.saveTripClockProgression` re-validates active unlocked `entitlement_scopes` (`status = 'ACTIVE' AND key_locked = 0`) and exact live visible trip identity/basis (`scopeId`, `deletedAt === null`, `version`, `status`, `startAtUtc`, `endAtUtc`) inside the same `BEGIN IMMEDIATE` write transaction (`SCOPE_REVOKED_OR_LOCKED` / `TRIP_PURGED_OR_DELETED` / `STALE_TRIP_BASIS`), preserving crypto-lock-before-purge ordering with zero revoked-scope metadata recreation.
  - While offline on the same basis, effective state never regresses backward even across reboot or backward wall-clock tampering.
  - On reconnect, an authenticated `sync/changes` or `sync/snapshot` response atomically refreshes `trusted_clock_anchor` back to `ANCHORED` and clears stale unverified progressions (`saveTrustedClockAnchorAndClearProgressions`) so authoritative server truth wins immediately (e.g., correcting a fake forward device-clock jump during `UNANCHORED_OFFLINE`).
