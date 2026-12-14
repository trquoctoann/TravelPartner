# Sync Protocol `v3` — Execution Wire & Multi-Entity Contract (`R1.2-B2`)

| Attribute | Value |
| --- | --- |
| Contract Version | `sync-protocol/v3` (`SUPPORTED_SYNC_PROTOCOL_VERSIONS = {1, 2, 3}`) |
| Status | **Locked for `R1.2-B2` Implementation** (extends [Sync `v2`](sync-v2-contract.md) and [ADR-004](adr/004-sync-protocol-and-offline-engine.md) without altering `v1` or `v2` wire behavior) |
| Authoritative Plan | [R1.2 Execute Solo Implementation Plan](r1-2-execute-solo-implementation-plan.md) (§3, §6, §6.1, §8, §9) |
| Pure Execution Domain | [R1.2-B1 Execution Domain Contract](r1-2-b1-domain-contract.md) (`execution-rules/v1`) |
| Reliability & Security Baselines | [Reliability Contracts](reliability-contracts.md), [ADR-003](adr/003-postgres-rls-and-data-access.md), [ADR-005](adr/005-route-time-and-money-invariants.md), [ADR-006](adr/006-offline-security-and-private-vault-storage.md), [ADR-007](adr/007-transactional-outbox-and-background-jobs.md) |
| Scope | `R1.2-B2` server execution persistence, normalized single-authority coordination, authoritative B2 commands/previews/reads, and Sync `v3`. *(B3 lifecycle/worker commands and B4/B5 mobile runtime/UI remain out of B2 scope.)* |

---

## 1. Protocol Negotiation & Preserved `v1`/`v2` Expand/Contract Compatibility

1. **Supported Versions**: `POST /api/v1/sync/commands`, `GET /api/v1/sync/changes`, and `GET /api/v1/sync/snapshot` accept `protocol_version` / `sync_protocol_version` in `{1, 2, 3}`. Any other integer (or boolean) fails closed with **`426 SYNC_PROTOCOL_UNSUPPORTED`** and `supported_versions: [1, 2, 3]`.
2. **Command Minimum Protocol Gating**:
   - **`v1` commands** (`trip.create`, `trip.update`, `trip.delete`): accepted on `protocol_version` in `{1, 2, 3}`.
   - **`v2` R1.1 commands** (`route.*`, `trip.finalize_route`, `trip.start_known_route`, `trip.return_to_exploring`, `plan.*`, `budget.*`, `place.*`, `wishlist.*`): accepted on `protocol_version` in `{2, 3}`; rejected on `1` with **`426 SYNC_PROTOCOL_UNSUPPORTED`** (`supported_versions: [2, 3]`).
   - **`v3` R1.2-B2 commands** (`schedule.*`, `booking.*`, `needs_review.resolve`, `lodging.*`, `checklist.*` — 17 commands in §4): accepted strictly on `protocol_version = 3`; rejected on `1` and `2` with **`426 SYNC_PROTOCOL_UNSUPPORTED`** (`supported_versions: [3]`).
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
   - All four B0 `job_schedules` rows remain `enabled = false` throughout B2 (activation belongs to B3; delivery belongs to R1.3).
