# Sync Protocol `v3` — Execution, Lifecycle & Maintenance Contract (`R1.2-B2` + `R1.2-B3`)

| Attribute | Value |
| --- | --- |
| Contract Version | `sync-protocol/v3` (`SUPPORTED_SYNC_PROTOCOL_VERSIONS = {1, 2, 3}`) |
| Status | **Locked for `R1.2-B2` + `R1.2-B3` Implementation** (extends [Sync `v2`](sync-v2-contract.md) and [ADR-004](adr/004-sync-protocol-and-offline-engine.md) without altering `v1` or `v2` wire behavior) |
| Authoritative Plan | [R1.2 Execute Solo Implementation Plan](r1-2-execute-solo-implementation-plan.md) (§3, §6, §6.1, §8, §9) |
| Pure Execution Domain | [R1.2-B1 Execution Domain Contract](r1-2-b1-domain-contract.md) (`execution-rules/v1`) |
| Lifecycle & Worker Rules | `lifecycle-rules/v1` (this document §7–§12) and [ADR-007](adr/007-transactional-outbox-and-background-jobs.md) |
| Reliability & Security Baselines | [Reliability Contracts](reliability-contracts.md), [ADR-003](adr/003-postgres-rls-and-data-access.md), [ADR-005](adr/005-route-time-and-money-invariants.md), [ADR-006](adr/006-offline-security-and-private-vault-storage.md), [ADR-007](adr/007-transactional-outbox-and-background-jobs.md) |
| Scope | `R1.2-B2` server execution persistence, normalized single-authority coordination, authoritative B2 commands/previews/reads, and `R1.2-B3` trip lifecycle/boundary/warning-settings commands, archive/trash restoration, lifecycle generations, worker handlers, and maintenance schedules over Sync `v3`. *(B4/B5 mobile runtime/UI and R1.3 notification delivery remain out of B3 scope.)* |

---

## 1. Protocol Negotiation & Preserved `v1`/`v2` Expand/Contract Compatibility

1. **Supported Versions**: `POST /api/v1/sync/commands`, `GET /api/v1/sync/changes`, and `GET /api/v1/sync/snapshot` accept `protocol_version` / `sync_protocol_version` in `{1, 2, 3}`. Any other integer (or boolean) fails closed with **`426 SYNC_PROTOCOL_UNSUPPORTED`** and `supported_versions: [1, 2, 3]`.
2. **Command Minimum Protocol Gating**:
   - **`v1` commands** (`trip.create`, `trip.update`, `trip.delete`): accepted on `protocol_version` in `{1, 2, 3}`.
   - **`v2` R1.1 commands** (`route.*`, `trip.finalize_route`, `trip.start_known_route`, `trip.return_to_exploring`, `plan.*`, `budget.*`, `place.*`, `wishlist.*`): accepted on `protocol_version` in `{2, 3}`; rejected on `1` with **`426 SYNC_PROTOCOL_UNSUPPORTED`** (`supported_versions: [2, 3]`).
   - **`v3` R1.2-B2 & R1.2-B3 commands** (`schedule.*`, `booking.*`, `needs_review.resolve`, `lodging.*`, `checklist.*` — 17 B2 commands in §4; plus `trip.activate`, `trip.complete`, `trip.cancel`, `trip.archive`, `trip.restore`, `trip.update_boundaries`, `trip.settings.update` — 7 B3 commands in §7; 24 `v3` commands total): accepted strictly on `protocol_version = 3`; rejected on `1` and `2` with **`426 SYNC_PROTOCOL_UNSUPPORTED`** (`supported_versions: [3]`).
3. **Preserved `v1` and `v2` Wire Semantics & Fingerprints**:
   - Existing `v1` and `v2` queued commands compute the exact prior RFC 8785 JCS fingerprint `(command_type, schema_version=str(sync_protocol_version), rule_set_version, canonical_payload)` so pre-upgrade pending operations replay without `409 IDEMPOTENCY_MISMATCH`.
   - `GET /api/v1/sync/changes?protocol_version=1` filters `entity_type IN ('trip')` with bare `<xid>:<seq>` cursors; `?protocol_version=2` filters `entity_type IN ('trip', 'candidate_route', 'trip_plan', 'trip_budget', 'place', 'wishlist_item')` with `v2:<xid>:<seq>` cursors.
   - `GET /api/v1/sync/snapshot?protocol_version=1` retains its 4-key checksum object and omits `v2`/`v3` collections; `?protocol_version=2` retains its locked 12-key checksum object (`protocol_version: 2`), omits `v3`-only collections (`null`), and reflects server-derived `trip_plans.{bookings_json, schedule_items_json}` projections generated transactionally from normalized `public.bookings` and `public.schedule_items`.

---

## 2. `v3` Cursor Format, Bounds & Silent-Skip Defense

1. **Domain Cursor Format (`protocol_version = 3`)**:
   - Canonical format: **`v3:<commit_xid>:<change_seq>`** matching `^v3:(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$`, with unsigned 64-bit `commit_xid <= 2^64 - 1` and signed 64-bit `change_seq <= 2^63 - 1`. Malformed strings, leading zeros, negative values, or overflowing integers fail with **`422 VALIDATION_ERROR`**.
   - **Initial Zero Cursor**: `"v3:0:0"` is canonical. On `protocol_version = 3`, `"0:0"` and `"v2:0:0"` are accepted strictly as initial zero `(0, 0)` (returning `"v3:0:0"` when no changes exist).
   - **Mandatory Silent-Skip Guard (`410 SYNC_CURSOR_EXPIRED`)**: Sending any **non-zero bare `v1` cursor** (`"<xid>:<seq>"` with `(xid, seq) > (0, 0)`) OR any **non-zero `v2` cursor** (`"v2:<xid>:<seq>"` with `(xid, seq) > (0, 0)`) to `GET /api/v1/sync/changes?protocol_version=3` **MUST fail closed with `410 SYNC_CURSOR_EXPIRED`** setting:
     - `resync_required: true`
     - `min_retained_cursor: "v3:<min_xid>:<min_seq>"`
     - `entitlement_events: [...]` (all safe pending control events strictly `< safe_xmin`)
     - `next_control_cursor: "<xid>:<control_seq>"`
   - **Cross-Version Rejection**: Sending a `v3:` cursor to `protocol_version = 1` or `protocol_version = 2` fails closed with **`422 VALIDATION_ERROR`**. Sending a `v2:` cursor to `protocol_version = 1` continues to fail with `422 VALIDATION_ERROR`.
2. **Protocol-Independent Control Cursor**:
   - `control_cursor`, `next_control_cursor`, and `latest_control_cursor` remain bare `"<commit_xid>:<control_seq>"` (`"0:0"` initially) across all protocol versions `{1, 2, 3}`.
3. **Commit-Safe `v3` Change Feed (`GET /api/v1/sync/changes?protocol_version=3`)**:
   - Executes in one `REPEATABLE READ, READ ONLY` transaction under `tp_app` + `DbActorContext`, filtering strictly `commit_xid < pg_snapshot_xmin(pg_current_snapshot())`.
   - Includes all 10 synced domain `entity_type` values:
     `('trip', 'candidate_route', 'trip_plan', 'trip_budget', 'place', 'wishlist_item', 'booking', 'schedule_item', 'trip_lodging', 'checklist_item')`.
   - Ordered strictly by `(commit_xid ASC, change_seq ASC)`. Multi-entity mutations from one command share the exact same `origin_operation_id` and `commit_xid`.

---

## 3. `v3` Consistent Full Snapshot & RFC 8785 JCS Checksum

`GET /api/v1/sync/snapshot?protocol_version=3` executes in one `REPEATABLE READ, READ ONLY` transaction under `tp_app` + `DbActorContext` anchored strictly below `safe_xmin = pg_snapshot_xmin(pg_current_snapshot())`:

- `protocol_version`: `3`
- `snapshot_cursor`: `"v3:<xid>:<seq>"` (`max(visible_safe_v3_cursor, effective_min_cursor)`)
- `latest_control_cursor`: `"<xid>:<control_seq>"`
- All `v2` collections preserved with deterministic ordering (`scope_id ASC` / `id ASC`):
  - `authorized_scopes`, `items`, `tombstones`, `candidate_routes`, `candidate_route_tombstones`, `trip_plans`, `trip_budgets`, `places`, `wishlist_items`, `wishlist_item_tombstones`
- Four new active `v3` entity collections (ordered strictly by `id ASC`) and four matching minimal tombstone collections (ordered strictly by `id ASC`, shape `{id, scope_id, version, deleted_at, updated_at}`):
  - `bookings`, `booking_tombstones`
  - `schedule_items`, `schedule_item_tombstones`
  - `trip_lodgings`, `trip_lodging_tombstones`
  - `checklist_items`, `checklist_item_tombstones`

### 3.1. Locked 20-Key `v3` JCS Checksum Object
`checksum_sha256` is the lowercase hex SHA-256 digest of RFC 8785 (JCS) canonical JSON over:
```json
{
  "authorized_scopes": [...],
  "booking_tombstones": [...],
  "bookings": [...],
  "candidate_route_tombstones": [...],
  "candidate_routes": [...],
  "checklist_item_tombstones": [...],
  "checklist_items": [...],
  "items": [...],
  "places": [...],
  "protocol_version": 3,
  "schedule_item_tombstones": [...],
  "schedule_items": [...],
  "snapshot_cursor": "v3:<xid>:<seq>",
  "tombstones": [...],
  "trip_budgets": [...],
  "trip_lodging_tombstones": [...],
  "trip_lodgings": [...],
  "trip_plans": [...],
  "wishlist_item_tombstones": [...],
  "wishlist_items": [...]
}
```

### 3.2. Golden `v3` Checksum Vectors
1. **Empty `v3` snapshot** (`snapshot_cursor = "v3:0:0"`, all 18 arrays `[]`, `protocol_version = 3`):
   - `checksum_sha256 = "7fcab19b1edcf08abbbb47672abc518376c686aa0b912f7b691fa0e0e648e83d"`
2. **Populated `v3` snapshot with Unicode title and tombstone** (`snapshot_cursor = "v3:42:7"`, `authorized_scopes = [{"key_epoch":1,"scope_id":"trip:00000000-0000-0000-0000-000000000001","scope_version":1}]`, `bookings = [{"booking_key":"bk-1","id":"00000000-0000-0000-0000-000000000010","status":"ACTIVE","version":1}]`, `schedule_items = [{"id":"00000000-0000-0000-0000-000000000020","item_key":"it-1","title":"Phở Bát Đàn — 東京","version":1}]`, `schedule_item_tombstones = [{"deleted_at":"2026-12-14T03:00:00Z","id":"00000000-0000-0000-0000-000000000021","scope_id":"trip:00000000-0000-0000-0000-000000000001","updated_at":"2026-12-14T03:00:00Z","version":2}]`, `trip_lodgings = [{"id":"00000000-0000-0000-0000-000000000030","leg_key":"leg-1","name":"Ryokan","version":1}]`, `checklist_items = [{"id":"00000000-0000-0000-0000-000000000040","status":"NOT_STARTED","title":"Check passport","version":1}]`, all remaining arrays `[]`):
   - `checksum_sha256 = "6698b7b92aab1b255e52aec2cf84399129465a49f6a933f7eb99fa9a1a5aae66"`

---

## 4. Authoritative `R1.2-B2` Sync Command Contract (`POST /api/v1/sync/commands`)

All 17 B2 commands require `sync_protocol_version = 3`, execute inside one `SqlAlchemyUnitOfWork` under `IdempotencyService` (`UNIQUE(actor_id, operation_id)`, 180-day retention, 120-day offline age cutoff), reject unknown payload fields (`extra='forbid'`), and distinguish `null`/omitted optional identifiers from invalid empty/whitespace/foreign strings (matching B1 F4 semantics).

### 4.1. Lock Ordering, Single Authority & Revision Coordination
- **Single Authority**: `public.bookings` and `public.schedule_items` are strictly authoritative for both `v2` and `v3` writers and all reads/previews. `trip_plans.{bookings_json, schedule_items_json}` are strictly server-derived `v2` projections refreshed in the same transaction.
- **Consistent Lock Order**: Every plan-coupled `v2` or `v3` writer acquires `SELECT ... FROM public.trips WHERE id = :trip_id FOR UPDATE` followed by `SELECT ... FROM public.trip_plans WHERE trip_id = :trip_id FOR UPDATE`.
- **Plan-Coupled vs Execution-Only Revision Rule**:
  - Structural/schedule/fixity/booking/lodging/preview-apply mutations increment `trip_plans.plan_revision` (invalidating older `v2` structural/materialization previews with `409 REPREVIEW_REQUIRED`), refresh `trip_plans.{bookings_json, schedule_items_json}`, and emit `trip_plan` alongside every mutated normalized row in `affected_entities` and `sync_changes`.
  - Pure execution-only status updates (`schedule.item.set_status`: `PLANNED <-> DONE | SKIPPED`) and warning-dismissal updates on an active item validate `schedule_items.version` and confirm the row and its `leg_key` remain active under the locked `trip_plan`, increment `schedule_items.version`, and emit `schedule_item` without forcing unnecessary `trip_plans.plan_revision` invalidation. Surviving rows preserve `execution_status`, `notes`, `dismissed_warnings_json`, and `segment_transport_json` across `v2` structural diffs.
  - Checklist commands lock only the target `checklist_items` row (after verifying active owned `Trip` without locking `trip_plans`), so unrelated checklist work never contends with or depends on resolving a `TripPlan` conflict.

### 4.2. Command Matrix (17 B2 Commands)

| Command Type | `entity_type` | `entity_id` | `base_version` | `rule_set_version` | Payload Summary (`extra='forbid'`) | `affected_entities` Emitted | Key Errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `schedule.item.create` | `schedule_item` | New `schedule_item` UUID | `null` or `0` | `execution-rules/v1` | `trip_id`, `plan_id?`, `item_key?`, `title`, `kind` (`SINGLE_PLACE`/`FREE_REST`/`COMPOSITE_TOUR`), `fixity` (`FLEXIBLE`/`PINNED`; `HARD_BOOKING` rejected — use `booking.upsert`), `leg_key`, `day_trip_key?`, `day_index`, `time_basis`, temporal fields (`start_utc`/`end_utc`, or `local_date`/`local_time`/`iana_timezone`/`ambiguous_policy`/`nonexistent_policy`, or `RELATIVE_DAY` `local_time`), `duration_minutes`, `place_id?`, `child_place_ids?`, `meals_included?`, `is_meal?`, `is_must_go?`, `indoor_suitable?`, `notes?`, `segment_transport?`, `allow_needs_review: bool = false`, `expected_versions.{plan_revision?}` | `schedule_item` (v1), `trip_plan` (rev+1) [+ `wishlist_item` reconciled from surviving active visits] | `409 VERSION_CONFLICT` (`server_bundle`), `422 SCHEDULE_ITEM_LIMIT_EXCEEDED` (`> 1000`), `422 HARD_BOOKING_PROTECTED`, `422 RED_CONFLICTS_REQUIRE_DECISION` (with `impact_preview` & Red codes unless `allow_needs_review=true`), `422 DAY_TRIP_UNSCHEDULED` / `DAY_TRIP_DAY_MISMATCH` / `DAY_TRIP_RETURN_WINDOW_EXCEEDED` |
| `schedule.item.update` | `schedule_item` | Existing `schedule_item` UUID | `item.version` (`>= 1`) | `execution-rules/v1` | Patchable fields (`title`, `kind`, `leg_key`, `day_trip_key`, `day_index`, `time_basis`, temporal fields, `duration_minutes`, `place_id`, `child_place_ids`, `meals_included`, `is_meal`, `is_must_go`, `indoor_suitable`, `notes`, `segment_transport`, `dismissed_warnings`), `allow_needs_review: bool = false`, `expected_versions.{plan_revision?}` | `schedule_item` (v+1) [+ `trip_plan` (rev+1) and reconciled `wishlist_item`(s) when any non-dismissal/non-notes structural/schedule field changes] | `409 VERSION_CONFLICT`, `422 HARD_BOOKING_PROTECTED`, `422 RED_CONFLICTS_REQUIRE_DECISION` (with `impact_preview` unless `allow_needs_review=true`), `422 DAY_TRIP_UNSCHEDULED` / `DAY_TRIP_DAY_MISMATCH` / `DAY_TRIP_RETURN_WINDOW_EXCEEDED` |
| `schedule.item.delete` | `schedule_item` | Existing `schedule_item` UUID | `item.version` (`>= 1`) | `execution-rules/v1` | `return_to_backup: bool = true`, `expected_versions.{plan_revision?}` | `schedule_item` (`TOMBSTONE`, v+1), `trip_plan` (rev+1) [+ `wishlist_item` reconciled against surviving active visits; returns to `UNSCHEDULED` (+ `BACKUP` when `return_to_backup=true`) only when no active visit remains on that leg, never deleting `Place`] | `409 VERSION_CONFLICT`, `422 HARD_BOOKING_PROTECTED` (must use `booking.cancel`) |
| `schedule.item.set_status` | `schedule_item` | Existing `schedule_item` UUID | `item.version` (`>= 1`) | `execution-rules/v1` | `execution_status` (`PLANNED`/`DONE`/`SKIPPED`), optional `return_to_backup: bool = false` (when `SKIPPED`) | `schedule_item` (v+1) [+ `wishlist_item` if `return_to_backup` on `SKIPPED`] | `409 VERSION_CONFLICT` (including if row was tombstoned/moved by `v2`) |
| `schedule.item.pin_toggle` | `schedule_item` | Existing `schedule_item` UUID | `item.version` (`>= 1`) | `execution-rules/v1` | `pinned: bool` (`FLEXIBLE <-> PINNED`), `expected_versions.{plan_revision?}` | `schedule_item` (v+1), `trip_plan` (rev+1) | `409 VERSION_CONFLICT`, `422 HARD_BOOKING_PROTECTED` |
| `schedule.ripple_shift.apply` | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | Submitted `rule_set_version` (`execution-rules/v1`) | `preview_input_hash`, `rule_set_version`, `request` (B1 `RippleShiftRequest` fields), `manual_travel_estimates?`, `manual_place_availabilities?`, `expected_versions.{trip_version?}` | `trip_plan` (rev+1) + every mutated `schedule_item` [+ updated `wishlist_item` on `BACKUP_RETURN`] | **`409 REPREVIEW_REQUIRED`** (with fresh authorized `impact_preview` & `server_bundle`), `422` (`DECISION_REQUIRED` / `UNRESOLVED_DST_TIME` / `DAY_TRIP_RETURN_WINDOW_EXCEEDED`) |
| `schedule.disruption.apply` | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | Submitted `rule_set_version` (`execution-rules/v1`) | `preview_input_hash`, `rule_set_version`, `request` (B1 `DisruptionRecoveryRequest` fields), `manual_travel_estimates?`, `manual_place_availabilities?`, `expected_versions.{trip_version?}` | `trip_plan` (rev+1) + every mutated `schedule_item` [+ updated `wishlist_item` on `BACKUP_RETURN`/`BACKUP_SWAP`] | **`409 REPREVIEW_REQUIRED`** (fresh `impact_preview` & `server_bundle`), `422` (`DECISION_REQUIRED` / `CROSS_SCOPE_REFERENCE` / `DAY_TRIP_RETURN_WINDOW_EXCEEDED`) |
| `schedule.transport.switch` | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | Submitted `rule_set_version` (`execution-rules/v1`) | `preview_input_hash`, `rule_set_version`, `request` (B1 `TransportSwitchRequest` fields), `manual_travel_estimates?`, `manual_place_availabilities?`, `expected_versions.{trip_version?, budget_version?}` | `trip_plan` (rev+1) + mutated `schedule_item`(s) [+ `booking` if detached to `NEEDS_REVIEW`] [+ `trip_budget` if budget impacted] | **`409 REPREVIEW_REQUIRED`** (fresh `impact_preview` & `server_bundle`), `422` (`HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED` / `DECISION_REQUIRED` / `DAY_TRIP_RETURN_WINDOW_EXCEEDED`) |
| `booking.upsert` | `booking` | `booking_id` (new or existing UUID) | `null`/`0` (create) or `booking.version` (`>= 1`, update) | `execution-rules/v1` | `trip_id`, `plan_id?`, `booking_key?`, `title`, `is_hard_booking` (default `true`), `target_kind`, `target_id`, `time_basis`, `scheduled_day?`, temporal fields (`start_utc`/`end_utc` or `local_date`/`local_time`/`iana_timezone` + DST policies, `duration_minutes?`), `check_in_buffer_minutes?`, `provider_name?`, `confirmation_ref?`, `source_amount_minor?`, `source_currency?`, `fx_snapshot?` (or `fx_snapshot_id?`), `linked_estimate_key?`, `free_cancellation_deadline_utc?`, `place_id?`, `notes?`, `expected_versions.{plan_revision?, budget_version?}` | `booking` (v1 or v+1), linked `HARD_BOOKING` `schedule_item` (when `is_hard_booking`), `trip_plan` (rev+1) [+ `trip_budget` when priced/committed] | `409 VERSION_CONFLICT` (`server_bundle`), `422 BOOKING_LINKED_TO_INCLUDED_TRANSIT`, `422 SCHEDULE_ITEM_LIMIT_EXCEEDED` |
| `booking.cancel` | `booking` | Existing `booking_id` | `booking.version` (`>= 1`) | `execution-rules/v1` | `reason?`, `remove_linked_schedule_items: bool = true`, `expected_versions.{plan_revision?, budget_version?}` | `booking` (`status='CANCELLED'`, v+1), tombstoned/updated linked `schedule_item`(s), `trip_plan` (rev+1) [+ `trip_budget` restoring estimate fallback] | `409 VERSION_CONFLICT` (`server_bundle`) |
| `needs_review.resolve` | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | `execution-rules/v1` | `entry_key`, `resolution_action` (`REATTACH`/`EDIT`/`MARK_CANCELLED`), `target_kind?`, `target_id?`, `scheduled_day?`, `booking_updates?`, `expected_versions.{booking_version?, budget_version?}` | `trip_plan` (rev+1) [+ updated `booking` / `schedule_item` / `trip_budget`] | `409 VERSION_CONFLICT`, `422 HARD_BOOKING_REATTACH_INVALID` |
| `lodging.upsert` | `trip_lodging` | `lodging_id` (new or existing UUID) | `null`/`0` (create) or `lodging.version` (`>= 1`, update) | `execution-rules/v1` | `trip_id`, `plan_id?`, `leg_key`, `name`, `address?`, `latitude?`, `longitude?`, `check_in_local_date`, `check_in_local_time?`, `check_out_local_date`, `check_out_local_time?`, `iana_timezone`, `occupants?`, `estimated_minor?`, `booking_id?`, `notes?` | `trip_lodging` (v1 or v+1) | `409 VERSION_CONFLICT`, `422` invalid dates/leg/coordinates |
| `lodging.delete` | `trip_lodging` | Existing `lodging_id` | `lodging.version` (`>= 1`) | `execution-rules/v1` | `{}` | `trip_lodging` (`TOMBSTONE`, v+1) | `409 VERSION_CONFLICT` |
| `checklist.item.create` | `checklist_item` | New `checklist_item` UUID | `null` or `0` | `execution-rules/v1` | `trip_id`, `title`, `phase?`, `due_date?` (`DATE_ONLY` `YYYY-MM-DD`), `notes?`, `linked_place_id?`, `linked_booking_id?` | `checklist_item` (v1) | `409 VERSION_CONFLICT`, `422` invalid fields/foreign link |
| `checklist.item.update` | `checklist_item` | Existing `checklist_item` UUID | `item.version` (`>= 1`) | `execution-rules/v1` | Patchable fields (`title`, `phase`, `due_date`, `notes`, `linked_place_id`, `linked_booking_id`) | `checklist_item` (v+1) | `409 VERSION_CONFLICT` |
| `checklist.item.set_status` | `checklist_item` | Existing `checklist_item` UUID | `item.version` (`>= 1`) | `execution-rules/v1` | `status` (`NOT_STARTED`/`IN_PROGRESS`/`DONE`/`SKIPPED`) | `checklist_item` (v+1) *(never creates a `Booking`)* | `409 VERSION_CONFLICT` |
| `checklist.item.delete` | `checklist_item` | Existing `checklist_item` UUID | `item.version` (`>= 1`) | `execution-rules/v1` | `{}` | `checklist_item` (`TOMBSTONE`, v+1) | `409 VERSION_CONFLICT` |

### 4.3. Ordinary Write Enforcement, Day-Trip Bounds, Transport Budget Effects & Wishlist Reconciliation
- **Live Red-Conflict Enforcement & Scoped Review Clearing on Ordinary Schedule Writes (`BR-04.9`)**: `schedule.item.create` and non-execution-only `schedule.item.update` build the authoritative proposed B1 `ExecutionScheduleContext` and run `evaluate_schedule_conflicts` before persisting. Yellow warnings and unknown-data diagnostics (`MISSING_OPENING_HOURS`, `MISSING_TRAVEL_ESTIMATE`, `RELATIVE_DAY_UNMATERIALIZED`) never block ordinary writes. If Red findings affect the created/updated item (or introduce new Red errors), the write fails closed (`422 VALIDATION_ERROR` with `blocking_reasons`, `required_decisions`, `rule_set_version`, and live `impact_preview`) with zero partial changes unless the caller explicitly sets `allow_needs_review: true`, in which case the item persists with `plan_status = "NEEDS_REVIEW"`, an open `SCHEDULE_ITEM` conflict review entry (`item_review:<item_key>:<rev>`) is recorded on `trip_plan`, and the Red finding remains visible on `GET /conflicts`. Automatic `NEEDS_REVIEW -> SCHEDULED` clearing on `schedule.item.update` is strictly limited to items evaluated conflict-free in a valid active plan scope whose linked booking (if any) is `ACTIVE` with no open booking review entry and whose only open `SCHEDULE_ITEM` review entries are Red-conflict entries; metadata-only edits (such as renaming `title`) on parked, detached-booking, or structural `NEEDS_REVIEW` records preserve `NEEDS_REVIEW`, null/existing scope, booking state, and open structural/booking review entries until resolved via `needs_review.resolve`.
- **Day-Trip Exact-Day & Return-Window Validation (`BR-04.17`)**: Any schedule item, booking, `needs_review.resolve`, execution preview, or execution Apply (`schedule.ripple_shift.apply`, `schedule.disruption.apply`, `schedule.transport.switch`) referencing or mutating a `DayTripDestination` item requires an active `DayTripDestination` belonging to the mother leg with non-null `scheduled_day == day_index` (rejecting unscheduled or wrong-day DayTrips with `422 DAY_TRIP_UNSCHEDULED` / `DAY_TRIP_DAY_MISMATCH`) and enforces the Day-Trip's `return_minute_of_day` (and any same-day outgoing `InterLegTransit` departure cutoff) fail-closed. Ordinary writes and execution Apply reject overflows with `422 DAY_TRIP_RETURN_WINDOW_EXCEEDED` and zero partial writes (exact cutoff equality is permitted; exact `HH:MM:SS` and timezone/DST precision are preserved); execution previews mark overflowing proposals `can_apply = false` with `"DAY_TRIP_RETURN_WINDOW_EXCEEDED"` in `blocking_reason_codes` and `resulting_conflicts.red_errors`.
- **Transport Switch `BUDGET_COST_IMPACT` Persistence**: When `schedule.transport.switch` produces a `BUDGET_COST_IMPACT` effect with a known `new_cost_trip_minor` (never fabricating `0` when price is unknown), the server persists the updated transport estimate and append-only `ForecastRevisionSnapshot` through `update_forecast_estimates` in the same UoW transaction, bumping `trip_budgets.version` and emitting `trip_budget` in `affected_entities` & `sync_changes`. `InitialTargetBaseline` stays immutable, `ActualSpending` stays separate, unrelated estimates (`LODGING`, `SIGHTSEEING`) are never subtracted, and booked-detach switches preserve the detached booking's `CONFIRMED` commitment untouched (never auto-cancelling external bookings) while recording the replacement segment estimate.
- **Surviving-Visit Wishlist Reconciliation**: All schedule/booking/disruption mutations and `v2` structural retirements derive each affected `(place_id, leg_key)` assignment from the remaining active non-skipped `schedule_items` rows, keeping a leg `SCHEDULED` whenever another visit survives, reconciling old and new places/legs atomically with a single `wishlist_item` version bump, and applying `BACKUP` priority only when backup return was explicitly requested and no surviving visit remains on that leg.

### 4.4. HTTP Status & Replay Rules
- Fresh create commands (`schedule.item.create`, `booking.upsert` create, `lodging.upsert` create, `checklist.item.create`) return HTTP `201`; updates, deletes, status changes, apply commands, and **all replays (`replayed: true`)** return HTTP `200`.
- `idempotency_records.response_payload` persists strictly minimal non-PII structural receipts (`operation_id`, `entity_type`, `entity_id`, `trip_id`, `scope_id`, `version`, `change_seq`, `deleted_at`, `applied_at`, `affected_entities` metadata WITHOUT `snapshot`, `notes`, or `confirmation_ref`).
- On lost-ACK replay, the server re-verifies active session, account, and scope authorization before hydrating each `affected_entities[i].snapshot` from RLS-protected `sync_changes` at `change_seq` (falling back to live RLS entity read if compacted) while preserving the **exact original `committed_version`** for dependent-op rebasing.

---

## 5. Non-Mutating Preview & Read HTTP Surfaces (`R1.2-B2`)

All endpoints require active authenticated session + `trips:read` scope + active `Trip` ownership under `tp_app` RLS. Opening or listing any trip/today/schedule view **never** activates a trip.

- **Phase-1 Preview POST Endpoints** (non-mutating, strict JSON, rebuild B1 context from current authorized DB records + explicit valid manual overrides; return full B1 preview including `preview_input_hash`, `source_revisions`, `rule_set_version = "execution-rules/v1"`):
  - `POST /api/v1/trips/{trip_id}/schedule/ripple-shift/preview`
  - `POST /api/v1/trips/{trip_id}/schedule/disruption/preview`
  - `POST /api/v1/trips/{trip_id}/schedule/transport-switch/preview`
- **Read GET Endpoints**:
  - `GET /api/v1/trips/{trip_id}/schedule` (active normalized `schedule_items` + `plan_revision` + `source_revisions`)
  - `GET /api/v1/trips/{trip_id}/bookings` (active/cancelled normalized `bookings` + `needs_review` entries)
  - `GET /api/v1/trips/{trip_id}/lodgings` (active normalized `trip_lodgings`)
  - `GET /api/v1/trips/{trip_id}/checklist` (active `checklist_items`)
  - `GET /api/v1/trips/{trip_id}/conflicts` (live B1 `evaluate_schedule_conflicts` output over current authoritative DB state)
  - `GET /api/v1/trips/{trip_id}/today` (optional bounded read-only Today projection with UTC-ordered items, active leg context, timezone dividers, and effective trip state; zero writes)

### 5.1. Authoritative `SourceRevisions` Derivation
Reconstructed server-side inside reads, previews, and locked apply UoWs:
- `trip_version`: `trips.version`
- `plan_revision`: `trip_plans.plan_revision`
- `settings_revision`: derived deterministically as `1` (or `trips.version` once B3 `trip.settings.update` mutates `alert_settings_json`; in B2 derived consistently from `max(1, trip.version)` so any trip-level settings/boundary mutation invalidates stale previews cleanly)
- `item_revisions`: `{item.item_key: item.version}` for all active `public.schedule_items` of the plan (sorted by `item_key`)
- `booking_revisions`: `{bk.booking_key: bk.version}` for all active/needs-review `public.bookings` of the plan (sorted by `booking_key`)
- `availability_revision`: canonical SHA-256 prefix over sorted active owned `places` versions + `trip_wishlist_items` override versions (`"avail:<16-hex>"`, or `"avail:empty"`)
- `travel_estimates_revision`: canonical SHA-256 prefix over active `inter_leg_transits` + item `segment_transport_json` + supplied manual estimates (`"travel:<16-hex>"`, or `"travel:empty"`)

### 5.2. Temporal & Monetary Wire Encoding
- **Temporal**:
  - `FIXED_INSTANT`: `start_utc`, `end_utc` (canonical UTC ISO-8601 `...Z`), `iana_timezone`, optional `local_date`/`local_time` (`HH:MM:SS`), `offset_seconds`, `fold`, `tzdb_version`.
  - `FIXED_LOCAL`: `local_date` (`YYYY-MM-DD`), `local_time` (`HH:MM:SS`, preserving exact seconds), `iana_timezone`, `ambiguous_policy`, `nonexistent_policy`, `offset_seconds`, `fold`, `tzdb_version`, plus derived `start_utc`/`end_utc`.
  - `RELATIVE_DAY`: `day_index` (`1..90`), optional `local_time` (`HH:MM:SS`, preserving exact seconds), `iana_timezone`; strictly `local_date = null`, `start_utc = null`, `end_utc = null`.
  - `start_minute` / `end_minute` are derived convenience integers and never discard authoritative `local_time` seconds or UTC instants.
- **Monetary**: All minor-unit fields (`source_amount_minor`, `converted_trip_minor`, `estimated_minor`, cost deltas) serialize as **canonical base-10 integer strings** (or `null`), never JSON floats. Exchange rates serialize as canonical decimal strings.

---

## 6. Privacy, Confirmation Reference Protection & B2 Outbox Intents

1. **Booking Confirmation Reference Protection (`NFR-32`, `ADR-006`)**:
   - Raw confirmation references (`confirmation_ref`) are **never** stored in plaintext in `public.bookings`, `sync_changes`, `idempotency_records`, `audit_events`, `outbox_messages`, logs, or Prometheus metrics.
   - `public.bookings.confirmation_ref_redacted` stores only a deterministic non-sensitive display mask (`"***" + last_4` when length `>= 6`, `"***"` for lengths `1..5`, `null` when absent).
   - `public.bookings.confirmation_ref_encrypted_or_redacted` stores:
     - When `TP_BOOKING_REF_ENCRYPTION_KEY` (optional 32-byte key) is configured: `"enc:v1:<b64url(12B_iv || ciphertext || 16B_tag)>"` encrypted via `AES-256-GCM` with `AAD = "booking-ref|v1|<owner_account_id>|<trip_id>|<booking_id>"`.
     - When `TP_BOOKING_REF_ENCRYPTION_KEY` is not configured: strictly `"redacted:<confirmation_ref_redacted>"` (zero plaintext fallback).
   - Sync DTOs (`sync_changes`, `sync/snapshot`, `affected_entities`) expose only `confirmation_ref_redacted` (deterministic for JCS checksums; zero raw PNR).
2. **B2 Transactional Outbox Intents (`ADR-007`, No Worker Schedule Activation)**:
   - Emitted strictly inside the source domain `UnitOfWork` via `OutboxWriter` (`flush` only; failure rolls back the entire command). Zero PII or free-text titles/notes in outbox payloads.
   - **Source Generation Mapping**: `schedule_generation = entity.version` (strictly positive monotonic integer bumped on every update/cancel/status transition).
   - **Booking Mutations (`booking.upsert` / `booking.cancel`)**:
     - First calls `OutboxWriter.cancel_pending_for_aggregate(aggregate_type="booking", aggregate_id=str(booking.id))` to supersede prior pending intents/jobs.
     - On `booking.upsert` with `status == 'ACTIVE'`, if a future reminder milestone exists (`free_cancellation_deadline_utc > now` or `start_utc > now`), enqueues `event_type = "reminder.booking.changed"` with dedup key `build_notification_dedup_key(channel="local_hook", recipient_account_id=owner_id, source_entity_type="booking", source_entity_id=booking.id, milestone_kind=..., occurrence_utc=milestone_utc, schedule_generation=booking.version)`. Past milestones (`<= now`) are skipped cleanly (`is_future_milestone`).
     - On `booking.cancel`, cancels pending aggregate outbox/jobs and enqueues `event_type = "reminder.booking.cancelled"` with dedup key `notify:local_hook:<owner_id>:booking:<booking_id>:cancelled:<now_utc>:gen<booking.version>`.
   - **Checklist Mutations (`checklist.item.create` / `update` / `set_status` / `delete`)**:
     - On `update` (due-date change), `set_status` (`DONE` / `SKIPPED`), or `delete`: calls `OutboxWriter.cancel_pending_for_aggregate(aggregate_type="checklist_item", aggregate_id=str(item.id))`.
     - On `DONE` / `SKIPPED` / `delete`: enqueues `event_type = "reminder.checklist.cancelled"` with dedup key `notify:local_hook:<owner_id>:checklist_item:<item_id>:cancelled:<now_utc>:gen<item.version>`.
     - On `create` / `update` with `status IN ('NOT_STARTED', 'IN_PROGRESS')` and `due_date` whose UTC milestone (`YYYY-MM-DDT09:00:00Z`) satisfies `is_future_milestone(milestone_utc, now=now)`: enqueues `event_type = "reminder.checklist.scheduled"` with `schedule_generation = item.version`.
   - All four B0 `job_schedules` rows remain `enabled = false` at migration `0008` and are enabled by B3's configuration-controlled worker composition once production handlers are registered (see §11–§12; R1.3 notification delivery remains durably deferred).

---

## 7. `R1.2-B3` Trip Lifecycle, Boundary & Warning Settings Commands (`sync_protocol_version = 3`)

All 7 new B3 commands require `sync_protocol_version = 3` (rejected on `v1`/`v2` with `426 SYNC_PROTOCOL_UNSUPPORTED` and `supported_versions: [3]`), enforce active authenticated session + `trips:write` scope + active `OWNER` membership via `R1PolicyAuthorizer`, reject unknown payload keys (`extra='forbid'`), execute inside one `SqlAlchemyUnitOfWork` under `IdempotencyService`, and return HTTP `200` on fresh commit and replay (`replayed: true`).

### 7.1. Additive `Trip` `v3` Projection vs Preserved `v1`/`v2` Compatibility

| Surface / Protocol | Trip DTO Keys | Compatibility Rule |
| --- | --- | --- |
| `v1` & `v2` (`sync/snapshot`, `sync/changes`, `affected_entities` for `v1`/`v2` commands) | Exact locked **18 keys**: `id`, `scope_id`, `mode`, `status`, `title`, `destination_summary`, `notes`, `base_currency`, `currency_registry_version`, `expected_travelers`, `start_timezone`, `end_timezone`, `start_at_utc`, `end_at_utc`, `version`, `deleted_at`, `created_at`, `updated_at` | Unchanged bit-for-bit; `v1`/`v2` checksums, cursors, and original JCS operation fingerprints remain strictly compatible. |
| `v3` (`sync/snapshot?protocol_version=3`, `sync/changes?protocol_version=3`, `affected_entities` for `v3` commands, `GET /api/v1/trips`, `GET /api/v1/trips/{trip_id}`, `server_trip`) | Exact **20 keys**: the 18 keys above **plus** `previous_status` (`"COMPLETED" \| "CANCELLED" \| null`) and `alert_settings` (canonical 7-key `TripWarningSettings` object) | User sync commands and `worker_apply_trip_lifecycle_transition` emit identical 20-key `Trip` JSON into `sync_changes.payload_json`; `v1`/`v2` feeds strip the 2 `v3`-only keys on read. |

- Canonical `alert_settings` object (defaults applied whenever `trips.alert_settings_json` is `{}`):
  ```json
  {
    "backtracking_enabled": true,
    "continuous_density_enabled": true,
    "continuous_density_hours": 6,
    "long_travel_enabled": true,
    "long_travel_minutes": 90,
    "missing_meal_enabled": true,
    "peak_overlap_enabled": true
  }
  ```
- **Golden `v3` Snapshot Checksum Note**: `compute_snapshot_checksum_v3` remains the exact 20-key envelope defined in §3.1; empty and populated vectors in §3.2 (where `items = []`) are unchanged. For `v3` snapshots with non-empty `items`, each element of `items` hashes its exact 20-key `Trip` v3 representation (`previous_status` + `alert_settings` included), matching `GET /api/v1/sync/snapshot?protocol_version=3` byte-for-byte.

### 7.2. Complete Trip State / Action Matrix

Opening or reading a trip (`GET /api/v1/trips`, `GET /api/v1/trips/{trip_id}`, `/plan`, `/schedule`, `/conflicts`, `/today`, previews) **never** mutates trip status or activates a trip.

| Current Trip State | `trip.activate` | `trip.complete` | `trip.cancel` | `trip.archive` | `trip.restore` (`ARCHIVE`) | `trip.restore` (`TRASH`) | `trip.update_boundaries` | `trip.settings.update` | `trip.delete` (existing `v1`) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `EXPLORING` (active row) | Reject `422` (`INVALID_STATE_TRANSITION`) | Reject `422` | Allow -> `CANCELLED` (with preview + confirmation) | Reject `422` | Reject `422` (`RESTORE_KIND_MISMATCH`) | Reject `422` (`RESTORE_KIND_MISMATCH`) | Allow (`start`/`end`/`tz`) | Allow | Allow -> soft-deleted |
| `PLANNING` undated (`start` or `end` or `tz` missing) | Reject `422` (`TRIP_DATES_REQUIRED_FOR_ACTIVATION`) | Reject `422` | Allow -> `CANCELLED` | Reject `422` | Reject `422` | Reject `422` | Allow (`start`/`end`/`tz`) | Allow | Allow -> soft-deleted |
| `PLANNING` dated, `now < start - 24h` | Reject `422` (`ACTIVATION_WINDOW_NOT_OPEN`) | Reject `422` | Allow -> `CANCELLED` | Reject `422` | Reject `422` | Reject `422` | Allow (with preview/HardBooking check) | Allow | Allow -> soft-deleted |
| `PLANNING` dated, `start - 24h <= now < end` | **Allow** -> `ACTIVE` (exact 24h equality permitted) | Reject `422` | Allow -> `CANCELLED` | Reject `422` | Reject `422` | Reject `422` | Allow (with preview/HardBooking check) | Allow | Allow -> soft-deleted |
| `PLANNING` dated, `end <= now` (elapsed) | Reject `422` (`TRIP_END_ALREADY_ELAPSED`) | Reject `422` *(worker catch-up transitions directly to `COMPLETED`)* | Allow -> `CANCELLED` | Reject `422` | Reject `422` | Reject `422` | Allow (may extend `end` into future) | Allow | Allow -> soft-deleted |
| `ACTIVE` | Reject `422` (`INVALID_STATE_TRANSITION`) | **Allow** -> `COMPLETED` (`confirm_complete: true`) | Allow -> `CANCELLED` (with preview + HardBooking ack) | Reject `422` | Reject `422` | Reject `422` | **Start/start_tz immutable**; end extension allowed; shortening across future unhandled HardBooking **blocked (`422`)** | Allow | Reject `409` (`ACTIVE` trash guard preserved) |
| `COMPLETED` | Reject `422` (terminal) | Reject `422` | Reject `422` | **Allow** -> `ARCHIVED` (`previous_status = COMPLETED`) | Reject `422` | Reject `422` | Reject `422` | Reject `422` | Allow -> soft-deleted |
| `CANCELLED` | Reject `422` (terminal) | Reject `422` | Reject `422` | **Allow** -> `ARCHIVED` (`previous_status = CANCELLED`) | Reject `422` | Reject `422` | Reject `422` | Reject `422` | Allow -> soft-deleted |
| `ARCHIVED` (`deleted_at IS NULL`) | Reject `422` | Reject `422` | Reject `422` | Reject `422` | **Allow** -> `previous_status` (`COMPLETED` or `CANCELLED`; fail closed if `previous_status IS NULL`) | Reject `422` (`RESTORE_KIND_MISMATCH`) | Reject `422` | Reject `422` | Allow -> soft-deleted |
| Soft-deleted (`deleted_at IS NOT NULL`, `now < deleted_at + 30d`) | Reject `409` | Reject `409` | Reject `409` | Reject `409` | Reject `422` (`RESTORE_KIND_MISMATCH`) | **Allow** -> clears `deleted_at`, preserves `status`/`previous_status`, rehydrates children | Reject `409` | Reject `409` | Reject `409` |
| Soft-deleted (`now >= deleted_at + 30d`, incl. exact equality) | Reject `409` | Reject `409` | Reject `409` | Reject `409` | Reject `422` | Reject `422` (`TRASH_RETENTION_WINDOW_EXPIRED`) | Reject `409` | Reject `409` | Reject `409` |
| `REVOKED` membership or foreign account | Deny `403`/`404` | Deny `403`/`404` | Deny `403`/`404` | Deny `403`/`404` | Deny `403`/`404` | Deny `403`/`404` (never revives revoked entitlement) | Deny `403`/`404` | Deny `403`/`404` | Deny `403`/`404` |

### 7.3. Command Matrix (7 B3 Commands)

All 7 commands target `entity_type = "trip"`, `entity_id = trip_id`, `base_version = trip.version` (`>= 1`), and `rule_set_version = "lifecycle-rules/v1"` (bound into the RFC 8785 JCS idempotency fingerprint).

| Command Type | Payload (`extra='forbid'`) | `affected_entities` Emitted | Key Errors |
| --- | --- | --- | --- |
| `trip.activate` | `{}` *(no fields permitted; never rewrites planned boundaries)* | `trip` (`status = ACTIVE`, `v+1`) | `409 VERSION_CONFLICT`, `422 INVALID_STATE_TRANSITION`, `422 TRIP_DATES_REQUIRED_FOR_ACTIVATION`, `422 ACTIVATION_WINDOW_NOT_OPEN`, `422 TRIP_END_ALREADY_ELAPSED` |
| `trip.complete` | `confirm_complete: true` *(strict bool, must be `true`)* | `trip` (`status = COMPLETED`, `v+1`) | `409 VERSION_CONFLICT`, `422 INVALID_STATE_TRANSITION`, `422 CONFIRMATION_REQUIRED` |
| `trip.cancel` | `rule_set_version` (`"lifecycle-rules/v1"`), `preview_input_hash` (64-hex), `preview_token?` (optional signed server token), `confirm_cancel: true`, `acknowledge_active_hard_bookings: bool` (must be `true` whenever `active_hard_booking_count > 0`) | `trip` (`status = CANCELLED`, `v+1`) *(preserves all bookings, plans, schedules, places, and budgets read-only)* | **`409 REPREVIEW_REQUIRED`** (with fresh authorized `impact_preview`), `409 VERSION_CONFLICT`, `422 INVALID_STATE_TRANSITION`, `422 CONFIRMATION_REQUIRED` |
| `trip.archive` | `{}` | `trip` (`status = ARCHIVED`, `previous_status = prior_status`, `v+1`) | `409 VERSION_CONFLICT`, `422 INVALID_STATE_TRANSITION` |
| `trip.restore` | `restore_kind`: `"ARCHIVE" \| "TRASH"` *(required; never inferred)* | `ARCHIVE`: `trip` (`status = previous_status`, `previous_status = null`, `v+1`). `TRASH`: `trip` (`deleted_at = null`, preserved `status`/`previous_status`, `v+1`) **plus** `UPSERT` rehydration entries for retained non-deleted child entities (`candidate_route`, `trip_plan`, `trip_budget`, `wishlist_item`, `booking`, `schedule_item`, `trip_lodging`, `checklist_item`) at their preserved versions | `409 VERSION_CONFLICT`, `422 RESTORE_KIND_MISMATCH`, `422 MISSING_ARCHIVE_PREVIOUS_STATUS`, `422 TRASH_RETENTION_WINDOW_EXPIRED` |
| `trip.update_boundaries` | At least one of `start_at_utc?`, `end_at_utc?`, `start_timezone?`, `end_timezone?`; **plus** `rule_set_version` (`"lifecycle-rules/v1"`), `preview_input_hash` (64-hex), `preview_token?`, `confirm_hard_booking_impact: bool = false`, `out_of_range_schedule_decision?: "PARK_NEEDS_REVIEW"`, `expected_versions?: {plan_revision?}` | `trip` (`v+1`) *(plus `trip_plan`, affected `booking`/`schedule_item` parked into `NEEDS_REVIEW` with reconciled `wishlist_item` assignments and pruned stale non-HardBooking `materialized_events` when confirmed)* | **`409 REPREVIEW_REQUIRED`** (fresh `impact_preview`), `409 VERSION_CONFLICT`, `422 ACTIVE_TRIP_START_IMMUTABLE`, `422 ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING`, `422 ACTIVE_TRIP_END_IN_PAST`, `422 LODGING_OUTSIDE_TRIP_BOUNDARIES`, `422 HARD_BOOKING_CONFIRMATION_REQUIRED`, `422 SCHEDULE_IMPACT_DECISION_REQUIRED`, `422 INVALID_STATE_TRANSITION` |
| `trip.settings.update` | Either `reset_to_defaults: true` (forbidding simultaneous field overrides) OR at least one of `long_travel_minutes` (`15..300`), `continuous_density_hours` (`2..12`), `peak_overlap_enabled`, `long_travel_enabled`, `backtracking_enabled`, `continuous_density_enabled`, `missing_meal_enabled` (strict ints/bools; bool-as-int rejected) | `trip` (`alert_settings` updated canonically, `v+1`) | `409 VERSION_CONFLICT`, `422 INVALID_STATE_TRANSITION`, `422 VALIDATION_ERROR` |

---

## 8. Non-Mutating Cancellation & Boundary Impact Previews (`R1.2-B3`)

Both endpoints require active authenticated session + `trips:read` scope + active `OWNER` membership under `tp_app` RLS, enforce strict JSON (`extra='forbid'`), perform zero database writes, and return an HMAC-SHA256 signed `preview_token` (`PreviewTokenKind`: `"trip_cancel"` or `"trip_boundaries"`, 15-minute TTL) alongside a deterministic RFC 8785 JCS `preview_input_hash`.

1. **`POST /api/v1/trips/{trip_id}/cancel/preview`** (request body `{}`):
   - Allowed for non-deleted `EXPLORING`, `PLANNING`, or `ACTIVE` trips; fails with `422 INVALID_STATE_TRANSITION` for terminal/archived trips and `404 NOT_FOUND` for missing/deleted/foreign trips.
   - Computes authoritative read-only impact: `trip_id`, `trip_version`, `current_status`, `rule_set_version`, `active_hard_booking_count`, `active_hard_booking_ids`, redacted `active_hard_bookings` (`booking_id`, `booking_key`, `title`, `target_kind`, `status`, `start_utc`, `end_utc`, `free_cancellation_deadline_utc`, `free_cancellation_expired`, `converted_trip_minor`, `trip_currency` — zero raw confirmation refs), `active_booking_count`, `active_schedule_item_count`, `pending_checklist_count`, `confirmed_bookings_total_minor`, `trip_currency`, `requires_hard_booking_acknowledgement`, `warnings`, `can_apply`, `preview_input_hash`, `preview_token`, `expires_at_utc`.
   - `preview_input_hash` binds `trip_id`, `trip_version`, `current_status`, `rule_set_version`, sorted active booking `(id, version, status, is_hard_booking, start_utc, free_cancellation_deadline_utc, converted_trip_minor)` tuples, `active_schedule_item_count`, and `pending_checklist_count`.
2. **`POST /api/v1/trips/{trip_id}/boundaries/preview`**:
   - Request body (`extra='forbid'`): at least one of `start_at_utc`, `end_at_utc`, `start_timezone`, `end_timezone`.
   - Allowed for non-deleted `EXPLORING`, `PLANNING`, or `ACTIVE` trips.
   - Evaluates:
     - `ACTIVE` start immutability (`start_at_utc` and `start_timezone` must equal current values).
     - Exact UTC second-precision boundary checks across **all** non-cancelled, non-deleted, uncompleted HardBookings (`bookings` where `is_hard_booking = true`, `schedule_items` where `fixity = 'HARD_BOOKING'`, `trip_lodgings` linked to an active HardBooking, and `materialized_events` fallback), **including parked/detached `NEEDS_REVIEW` HardBookings** (`day_index IS NULL` or `scheduled_day IS NULL`), cross-midnight and date-line spans, and exact timezones. Execution-only `schedule.item.set_status("SKIPPED" | "DONE")` on linked schedule items **never** exempts a future `ACTIVE` HardBooking from shortening protection (`ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING`); only explicit booking cancellation, rescheduling in-range, past completion (`<= now`), or settled final-leg morning checkout lifts the block.
     - Ordinary placed schedule items (`fixity != 'HARD_BOOKING'`) and non-HardBooking `materialized_events` falling outside `[new_start_at_utc, new_end_at_utc]` set `requires_schedule_item_decision = true`; Apply fails closed with `422 SCHEDULE_IMPACT_DECISION_REQUIRED` unless `out_of_range_schedule_decision = "PARK_NEEDS_REVIEW"` is supplied, which atomically parks affected ordinary items into `NEEDS_REVIEW` (`day_index = null`, preserving original temporal values), records open `NeedsReview` entries, reconciles linked wishlist leg assignments under B2 parity, removes stale non-HardBooking `materialized_events` (preserving HardBooking materialized provenance untouched), and bumps `plan_revision`. Completed execution history (`DONE` ordinary items and past `DONE` HardBookings) is immutable across preview, materialized-event classification, and locked Apply: it never triggers `requires_schedule_item_decision`, never enters `NEEDS_REVIEW`, and retains its `day_index`, `plan_status`, `version`, temporal data, and `materialized_events` provenance intact. Unlinked out-of-range `TripLodging` rows block fail-closed with `LODGING_OUTSIDE_TRIP_BOUNDARIES`.
     - **Settled Boundary & Final-Lodging Exceptions**:
       - `BOUNDARY_TRANSIT` (`START`) arrivals landing up to 24 hours before `new_start_at_utc` (early arrival into the first destination) are respected as valid start-boundary arrivals rather than falsely flagged as out-of-range.
       - Final-leg `TripLodging` stays (and their linked lodging HardBooking) whose check-in falls on or before the new final local day and whose checkout falls on the morning of `new_end_local_date + 1` up to `12:00:00` local time (or `<= new_end_at_utc`) are respected as settled final-night checkouts rather than falsely blocking valid end-day preservation.
     - Returns `trip_id`, `trip_version`, `plan_id`, `plan_revision`, `current_status`, `rule_set_version`, `current_boundaries`, `proposed_boundaries`, `can_apply`, `blocking_reasons`, `protected_hard_booking_ids`, `out_of_range_hard_booking_ids`, `out_of_range_schedule_item_ids`, `affected_materialized_event_ids`, `requires_hard_booking_confirmation`, `requires_schedule_item_decision`, `lifecycle_effect`, `preview_input_hash`, `preview_token`, `expires_at_utc`.
   - `preview_input_hash` binds `trip_id`, `trip_version`, `plan_revision`, `current_status`, `rule_set_version`, normalized `proposed_boundaries`, `blocking_reasons`, `protected_hard_booking_ids`, `out_of_range_hard_booking_ids`, `out_of_range_schedule_item_ids`, `affected_materialized_event_ids`, `requires_schedule_item_decision`, and sorted booking/lodging/item `(id, plan_status, execution_status, version)` revision tuples.
3. **Stale Apply (`409 REPREVIEW_REQUIRED`)**:
   - Inside locked Apply (`trip.cancel` or `trip.update_boundaries`), if `base_version != trip.version`, `preview_input_hash` drifted, `rule_set_version` changed, `expected_versions.plan_revision` drifted, or a supplied `preview_token` is expired/forged/mismatched, the server commits **zero writes** and raises `409 REPREVIEW_REQUIRED` carrying a freshly computed authorized `impact_preview`.

---

## 9. `TripWarningSettings` Enforcement & Preview Invalidation (`B3-SETTINGS-01`)

- Persisted canonically in `public.trips.alert_settings_json` (7 keys: `long_travel_minutes` `15..300`, `continuous_density_hours` `2..12`, `peak_overlap_enabled`, `long_travel_enabled`, `backtracking_enabled`, `continuous_density_enabled`, `missing_meal_enabled`).
- Every authoritative B1 adapter (`build_authoritative_execution_context` used by `GET /conflicts`, `schedule.item.create`, `schedule.item.update`, and Ripple Shift / Disruption Recovery / Transport Switch previews and Applies) reads `trip.alert_settings` directly when no explicit override is passed.
- Because `trip.settings.update` bumps `trips.version` and `SourceRevisions.settings_revision = max(1, trip.version)` (and `warning_settings` is hashed into B1's `preview_input_hash`), any material warning-settings edit immediately invalidates previously issued Ripple/Disruption/TransportSwitch previews with `409 REPREVIEW_REQUIRED`.
- Red conflict findings remain non-dismissible and strictly enforced regardless of Yellow warning switches.

---

## 10. Durable Lifecycle Generation Authority & Transactional Hooks (`B3-GEN-01`, `B3-RACE-01`)

- **Single Generation Authority**: `public.trips.version` (`INTEGER >= 1`, monotonic per-Trip row version verified inside `worker_apply_trip_lifecycle_transition` under `SELECT ... FOR UPDATE`).
- **Dedup Key Grammar**: `trip.lifecycle:<trip_id>:<target_status>:<boundary_utc_iso>:gen<trips.version>` (built via `build_lifecycle_dedup_key`).
- **Source-Mutation Coverage**: Every accepted mutation touching a `Trip` (`trip.create`, `trip.update`, `trip.delete`, `trip.finalize_route`, `trip.start_known_route`, `trip.return_to_exploring`, `plan.dates.materialize`, `plan.structure.apply` when `end_at_utc` shifts, `trip.activate`, `trip.complete`, `trip.cancel`, `trip.archive`, `trip.restore`, `trip.update_boundaries`, `trip.settings.update`) runs `reconcile_trip_lifecycle_outbox` inside the **exact same UoW transaction**:
  1. Cancels prior pending `trip.lifecycle:<trip_id>:` outbox rows and undispatched/pending jobs for `("trip", str(trip.id))`.
  2. If `trip.deleted_at IS NULL` and `trip.status == PLANNING` with concrete `start_at_utc` (and `end_at_utc`):
     - If `end_at_utc is not None and end_at_utc <= now`: schedules immediate `COMPLETED` transition (`available_at = now`, `boundary_utc = end_at_utc`, `gen = trip.version`).
     - Else: schedules `ACTIVE` transition (`available_at = max(start_at_utc, now)`, `boundary_utc = start_at_utc`, `gen = trip.version`).
  3. If `trip.deleted_at IS NULL` and `trip.status == ACTIVE` with concrete `end_at_utc`:
     - Schedules `COMPLETED` transition (`available_at = max(end_at_utc, now)`, `boundary_utc = end_at_utc`, `gen = trip.version`).
  4. If `trip.deleted_at IS NOT NULL` or `trip.status in (COMPLETED, CANCELLED, ARCHIVED)` (terminal/trashed):
     - Atomically suppresses (cancels) ALL pending `trip.lifecycle:` and deferred `reminder.` / `tzdb.audit:` outbox/job rows scoped strictly to `trip_id` (`aggregate_type = 'trip' AND aggregate_id = :tid` OR `payload_json->>'trip_id' = :tid`), never affecting unrelated trips.
  5. On `trip.restore` (`TRASH`): schedules ONLY genuinely future, currently valid milestones (`is_future_milestone(m, now=now)`) for lifecycle and retained active bookings/checklists; expired reminders are never replayed. Restored booking/checklist reminders cancel any stale pending aggregate rows first and enqueue under the disjoint `channel = "local_hook_restore"` namespace with `schedule_generation = trip.version` (monotonic across repeat delete/restore cycles, zero collision with ordinary child-version writes in `channel = "local_hook"` even when a restored child is later edited back to an earlier due date/timestamp).
- **Worker `PLANNING -> ACTIVE` Atomic Replacement**: When the worker executes `worker_apply_trip_lifecycle_transition(..., new_status='ACTIVE')`, the SQL function returns `next_end_at_utc` directly from the locked `trips` row. Within the **same** `tp_worker` transaction, the lifecycle handler cancels any stale pending `trip.lifecycle:<trip_id>:` rows and enqueues the replacement `COMPLETED` intent (`gen = new_version`, `available_at = max(next_end_at_utc, now)`). When transitioning to `COMPLETED`, the same transaction cancels all remaining pending `trip.lifecycle:` and `reminder.` outbox/job rows scoped to `trip_id`.

---

## 11. Deferred `R1.3` Outbox Intent Families & Fail-Closed Unknown Job Handling (`B3-DEFERRED-01`)

- Declared R1.3 notification/reminder intent families whose delivery consumers ship in R1.3 are explicitly enumerated in `DEFERRED_OUTBOX_EVENT_TYPES`:
  - `reminder.booking.changed`
  - `reminder.booking.cancelled`
  - `reminder.checklist.scheduled`
  - `reminder.checklist.cancelled`
  - `reminder.trip.lifecycle.cancelled`
  - `temporal.tzdb_upgrade.review_required`
- `OutboxDispatcher` excludes **strictly** `DEFERRED_OUTBOX_EVENT_TYPES` from executable `job_records` dispatch, holding them durably as `outbox_messages.status = 'PENDING'` where source-mutation cancellation (`cancel_pending_for_aggregate` / `cancel_pending_for_trip`) still supersedes them cleanly and operational retention never purges them (`status = 'PENDING'`).
- Standing observability tracks held intents on a dedicated bounded gauge `outbox_deferred_held_messages{event_type}` while excluding declared held intents from `outbox_oldest_undispatched_age_seconds` / `tp-worker-dispatcher-stale` alerts.
- Any **undeclared** executable `event_type` / `job_type` still dispatches normally and dead-letters fail-closed with `UNKNOWN_HANDLER`.

---

## 12. Enabled Production Worker Handlers & Four Maintenance Schedules (`B3-WORKER-01`..`B3-TZDB-01`)

Default `create_worker_runtime` (`bootstrap/worker.py`) registers all 5 production handlers before reconciling `job_schedules` according to `WorkerSettings.worker_enabled_schedules` (defaulting to all 4 maintenance schedules; idempotent reconciliation preserves existing `next_run_at`, `last_run_at`, and lease columns and supports config or CLI pause/rollback):

| Job / Schedule Key | Cadence | Candidate 1 SQL Entry Point | Responsibility |
| --- | --- | --- | --- |
| `trip.lifecycle.transition` | Outbox-driven | `worker_apply_trip_lifecycle_transition` | Guarded single-trip boundary transition (`PLANNING -> ACTIVE`, `ACTIVE -> COMPLETED`, or outage direct `PLANNING -> COMPLETED`) + atomic follow-up `COMPLETED` enqueue / terminal reminder suppression |
| `trip.lifecycle.catchup_sweep` | `60s` | `worker_discover_due_trip_transitions`, `worker_apply_trip_lifecycle_transition` | Bounded multi-page fair catch-up (`>limit` continuation without starving later trips) |
| `sync.changes.compact` | `86400s` | `worker_compact_sync_changes` | Dual-bounded `safe_xmin` + live-retention-xid compaction preserving tombstones and `v1`/`v2`/`v3` recovery |
| `temporal.tzdb_upgrade_audit` | `86400s` | `worker_list_plans_for_tzdb_audit` + `tzdb_audit_checkpoints` | Non-destructive pure `audit_tzdb_upgrade`, canonical `FOR SHARE` row locking (`trips` -> `trip_plans` in ascending `trip_id` order from migration `20261215_0011`) during Step 3 commit to serialize against concurrent user mutations & lifecycle transitions, durable `(plan_id, plan_revision, audited_tzdb_version)` completion checkpoints (including no-finding runs), multi-page progress, safe audit + deferred `temporal.tzdb_upgrade.review_required` intents |
| `retention.purge_expired_operational_records` | `86400s` | `worker_purge_expired_operational_records` | Bounded operational purge preserving `>=180d` idempotency, active/DLQ jobs, source-outbox FKs, domain data, and audit history |
