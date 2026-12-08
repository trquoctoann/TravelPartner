# Sync Protocol `v2` — Wire & Multi-Entity Contract (`R1.1-B2`–`R1.1-B5`)

| Attribute | Value |
| --- | --- |
| Contract Version | `sync-protocol/v2` (`SUPPORTED_SYNC_PROTOCOL_VERSIONS = {1, 2}`) |
| Status | **Locked for `R1.1-B2`–`R1.1-B5` Implementation** (extends accepted [ADR-004](adr/004-sync-protocol-and-offline-engine.md) without modifying `v1` wire behavior) |
| Authoritative Plan | [R1.1 Explore & Plan Implementation Plan](r1-1-explore-and-plan-implementation-plan.md) |
| Scope | `R1.1-B2` (Explore, Compare, Finalize, Budget), `R1.1-B3` (Structural Preview/Apply & Date Materialization), `R1.1-B4` (Places & Wishlist), `R1.1-B5` (Mobile SQLCipher `v1 -> v2` & `SyncCoordinator v2`) |

---

## 1. Protocol Negotiation & `v1` Expand/Contract Compatibility

1. **Supported Versions**: `POST /api/v1/sync/commands`, `GET /api/v1/sync/changes`, and `GET /api/v1/sync/snapshot` accept `protocol_version` / `sync_protocol_version` in `{1, 2}`. Any other integer fails closed with **`426 SYNC_PROTOCOL_UNSUPPORTED`** and `supported_versions: [1, 2]`.
2. **`v1` Strict Preservation**:
   - `POST /api/v1/sync/commands` with `sync_protocol_version = 1` accepts **only** R1.0 commands (`trip.create`, `trip.update`, `trip.delete`) and computes the exact R1.0 RFC 8785 JCS fingerprint `(command_type, schema_version="1", rule_set_version="iso4217-subset/v1", payload)` so unacknowledged R1.0 queued operations replay cleanly across app upgrades with zero `409 IDEMPOTENCY_MISMATCH`.
   - Submitting any R1.1 command (`route.*`, `trip.finalize_route`, `trip.start_known_route`, `trip.return_to_exploring`, `budget.*`, `plan.*`, `place.*`, `wishlist.*`) with `sync_protocol_version = 1` fails closed with **`426 SYNC_PROTOCOL_UNSUPPORTED`** (`supported_versions: [2]`).
   - `GET /api/v1/sync/changes?protocol_version=1` filters `public.sync_changes` strictly to `entity_type = 'trip'`, requires bare `<xid>:<seq>` cursors (`0:0` initially; rejects `v2:` cursors with `422 VALIDATION_ERROR`), and emits bare `<xid>:<seq>` `cursor` / `next_cursor`.
   - `GET /api/v1/sync/snapshot?protocol_version=1` returns only `trips` (`items`, `tombstones`), emits bare `<xid>:<seq>` `snapshot_cursor`, omits `v2`-only entity collections (`null`), and computes the byte-for-byte identical R1.0 JCS SHA-256 checksum over `{authorized_scopes, items, snapshot_cursor, tombstones}`.

---

## 2. `v2` Cursor Format & Silent-Skip Defense

1. **Domain Cursor Format (`protocol_version = 2`)**:
   - Canonical format: **`v2:<commit_xid>:<change_seq>`** matching `^v2:(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$`, with 64-bit unsigned `commit_xid <= 2^64 - 1` and signed 64-bit `change_seq <= 2^63 - 1`.
   - Initial empty cursor: `"v2:0:0"` (server also accepts `"0:0"` strictly as the initial zero cursor on `protocol_version = 2`, returning `"v2:0:0"` when empty).
   - **Mandatory Silent-Skip Guard**: Sending a **non-zero bare `v1` cursor** (`"<xid>:<seq>"` where `(xid, seq) > (0, 0)`) to `GET /api/v1/sync/changes?protocol_version=2` **MUST fail closed with `410 SYNC_CURSOR_EXPIRED`**, setting `resync_required: true`, `min_retained_cursor: "v2:<min_xid>:<min_seq>"`, and attaching all safe pending `entitlement_events` and `next_control_cursor` so access revocations are never delayed.
   - Because a `v1` client skips non-`'trip'` `sync_changes` rows while advancing its cursor to later `'trip'` commits, rejecting bare non-zero `v1` cursors guarantees an upgraded client can never silently miss earlier R1.1 entities (`candidate_route`, `trip_plan`, `trip_budget`, `place`, `wishlist_item`).
2. **Control Cursor Format (`v1` & `v2`)**:
   - `control_cursor`, `next_control_cursor`, and `latest_control_cursor` remain protocol-agnostic `"<commit_xid>:<control_seq>"` (`"0:0"` initially) because `public.entitlement_events` carries scope grants/revocations uniformly across all protocol versions.
3. **Commit-Safe Visibility (`ADR-004`)**:
   - Both `GET /api/v1/sync/changes?protocol_version=2` and `GET /api/v1/sync/snapshot?protocol_version=2` execute inside one `REPEATABLE READ, READ ONLY` transaction under `tp_app` + `DbActorContext`, filtering strictly `commit_xid < pg_snapshot_xmin(pg_current_snapshot())`.
   - `sync_changes` rows for `v2` include `entity_type IN ('trip', 'candidate_route', 'trip_plan', 'trip_budget', 'place', 'wishlist_item')`.

---

## 3. Authoritative Multi-Entity Command Contract (`POST /api/v1/sync/commands`)

All writes execute inside one `SqlAlchemyUnitOfWork` under `IdempotencyService` (`UNIQUE(actor_id, operation_id)`, `180`-day retention, `120`-day offline command cutoff) acquiring **`SELECT ... FROM public.trips WHERE id = :trip_id FOR UPDATE`** to serialize aggregate-level route, plan, and budget transitions without deadlocks.

### 3.1. Target Entity, Base Version & Additional Optimistic Guards

| Command Class (`R1.1-B2`) | `entity_type` | Primary `entity_id` | `base_version` | Additional `payload.expected_versions` Guards | `sync_changes` Rows Emitted (Shared `origin_operation_id` & `commit_xid`) |
| --- | --- | --- | --- | --- | --- |
| `trip.create` | `trip` | `trip_id` (new UUID) | `null` or `0` | None | `trip` (`UPSERT`, v1) |
| `trip.update` / `trip.delete` | `trip` | `trip_id` | `trip.version` (`>= 1`) | None | `trip` (`UPSERT` / `TOMBSTONE`) |
| `route.create` | `candidate_route` | `route_id` (new UUID) | `null` or `0` | None (`trip_id` in payload) | `candidate_route` (`UPSERT`, v1) [+ previous anchor `candidate_route` if `is_anchor=true` replaces an existing anchor] |
| `route.update_meta`, `route.stop.update_details`, `route.transit.upsert`, `route.day_trip.upsert`, `route.cost_line.upsert`, `route.cost_line.remove` | `candidate_route` | `route_id` | `route.version` (`>= 1`) | None | `candidate_route` (`UPSERT`) |
| `route.set_anchor` | `candidate_route` | `route_id` | `route.version` (`>= 1`) | None | Previous anchor `candidate_route` (`UPSERT`, if changed) + target `candidate_route` (`UPSERT`) |
| `route.cost_line.upsert`, `route.cost_line.remove`, `route.delete` | `candidate_route` | `route_id` | `route.version` (`>= 1`) | None | `candidate_route` (`UPSERT` / `TOMBSTONE`) |
| `route.structure.apply` (`R1.1-B3`) | `candidate_route` | `route_id` | `route.version` (`>= 1`) | `rule_set_version`, `preview_input_hash`, optional server-signed `preview_token` (`409 REPREVIEW_REQUIRED`) | `candidate_route` (`UPSERT`) |
| `trip.finalize_route` | `trip` | `trip_id` | `trip.version` (`>= 1`) | `candidate_route_version?`, `plan_revision?`, `budget_version?` | `trip` (`UPSERT`), `trip_plan` (`UPSERT`, unless exact restore leaves revision unchanged), `trip_budget` (`UPSERT`, unless exact restore leaves budget unchanged) |
| `trip.start_known_route` | `trip` | `trip_id` | `trip.version` (`>= 1`) | `candidate_route_version?` | `trip` (`UPSERT`), `trip_plan` (`UPSERT`, rev 1), `trip_budget` (`UPSERT`, v1, `UNSET`) |
| `trip.return_to_exploring` | `trip` | `trip_id` | `trip.version` (`>= 1`) | `plan_revision?` | `trip` (`UPSERT`), mirrored `candidate_route` (`UPSERT`, v1) |
| `plan.structure.apply` (`R1.1-B3`) | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | `rule_set_version`, `preview_input_hash`, optional server-signed `preview_token` (`409 REPREVIEW_REQUIRED`), `expected_versions.{trip_version?, budget_version?}` | `trip_plan` (`UPSERT`), `trip_budget` (`UPSERT` when `budget_forecast_revision_needed`), `trip` (`UPSERT` when materialized trip duration changes) |
| `plan.dates.materialize` (`R1.1-B3`) | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | `rule_set_version` (`time-rules/v1`), `preview_input_hash`, optional server-signed `preview_token` (`409 REPREVIEW_REQUIRED`), `expected_versions.{trip_version?, budget_version?}` | `trip_plan` (`UPSERT`), `trip` (`UPSERT`), `trip_budget` (`UPSERT` if present) |
| `plan.transit.select_option` (`R1.1-B3`) | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | `expected_versions.budget_version?` | `trip_plan` (`UPSERT`) [+ `trip_budget` (`UPSERT`) when transit estimate changes] |
| `plan.boundary_transit.set` (`R1.1-B3`) | `trip_plan` | `plan_id` | `plan.plan_revision` (`>= 1`) | None | `trip_plan` (`UPSERT`) |
| `budget.confirm_initial_baseline` | `trip_budget` | `budget_id` | `budget.version` (`>= 1`) | None | `trip_budget` (`UPSERT`) |
| `budget.estimate.upsert` | `trip_budget` | `budget_id` | `budget.version` (`>= 1`) | None | `trip_budget` (`UPSERT`) |
| `place.create_manual` (`R1.1-B4`) | `place` | `place_id` (new UUID) | `null` or `0` | `trip_id` in payload + optional `confirm_duplicate_override: bool` (3-step `100m` duplicate check) | `place` (`UPSERT`, v1, private `Unverified`) |
| `wishlist.upsert` (`R1.1-B4`) | `wishlist_item` | `wishlist_item_id` | `null`/`0` (create) or `item.version` (`>= 1`, update) | Optional atomic `place_snapshot` + `confirm_duplicate_override` on create | `[place (UPSERT, if inline snapshot)], wishlist_item (UPSERT)` |
| `wishlist.override_hours` (`R1.1-B4`) | `wishlist_item` | `wishlist_item_id` | `item.version` (`>= 1`) | None | `wishlist_item` (`UPSERT`) |
| `wishlist.remove` (`R1.1-B4`) | `wishlist_item` | `wishlist_item_id` | `item.version` (`>= 1`) | None | `wishlist_item` (`TOMBSTONE`) |

### 3.2. `SyncCommandResponse` (`v1`-Compatible + Multi-Entity `affected_entities`)

`POST /api/v1/sync/commands` returns HTTP `201` on fresh create (`trip.create`, `route.create`, `place.create_manual`, `wishlist.upsert` create) and `200` on updates, deletes, lifecycle transitions, and all idempotent replays (`replayed: true`):

- Existing `v1` top-level fields (always populated): `operation_id`, `replayed`, `entity_id`, `scope_id`, `version` (primary entity's committed version), `change_seq` (highest committed `sync_changes.change_seq` emitted by this op), `deleted_at`, `server_trip` (owning `TripResponse`), `applied_at`.
- Additive `v2` top-level fields:
  - `entity_type`: `"trip" | "candidate_route" | "trip_plan" | "trip_budget" | "place" | "wishlist_item"` (primary target entity type; `"trip"` for all R1.0 commands).
  - `affected_entities`: ordered list of `{entity_type, entity_id, scope_id, committed_version, change_seq, deleted_at, snapshot}` covering every domain aggregate mutated by the command.
- **Zero-PII Idempotency Storage & Replay Rule**:
  - `idempotency_records.response_payload` persists **only** non-sensitive structural metadata (`operation_id`, `entity_type`, `entity_id`, `trip_id`, `scope_id`, `version`, `change_seq`, `deleted_at`, `applied_at`, and `affected_entities` WITHOUT `snapshot` text/notes).
  - On lost-ACK replay, the server re-verifies active session & scope ownership under `tp_app` RLS, hydrates each `affected_entities[i].snapshot` from the RLS-protected `sync_changes` row at `change_seq` (falling back to live RLS entity read if compacted), and preserves the **exact persisted `committed_version`** so clients rebase dependent queued operations strictly to the replayed operation's committed version (never a newer intervening version).

### 3.3. Conflict & Validation RFC 9457 Extensions

Allowlisted in `core/errors.py` (`ALLOWED_PROBLEM_EXTENSION_KEYS`) and `ProblemDetails`:

- **Single-entity `409 VERSION_CONFLICT`**: attaches `conflict_entity_type`, `conflict_entity_id`, `server_version`, `server_snapshot`.
- **Multi-entity `409 VERSION_CONFLICT`** (`trip.finalize_route`, `trip.start_known_route`, `trip.return_to_exploring`): attaches `conflict_entity_type`, `conflict_entity_id`, `server_version`, `server_snapshot` (the conflicting entity), AND **`server_bundle`** (`{trip, candidate_route, trip_plan, trip_budget}`) so mobile clients reconcile all coupled aggregates atomically without state tearing.
- **Domain gate `422 VALIDATION_ERROR`** (completeness gate, `HardBooking` disposition required/protected, `BASELINE_ALREADY_SET`, `<= 30` legs / `<= 90` days): attaches `blocking_reasons` and (when applicable) `required_decisions`.
- **Reserved `R1.1-B3` / `R1.1-B4` allowlist keys**: `rule_set_version`, `current_plan_revision`, `current_route_revision`, `impact_preview`, `duplicate_candidates`, `provider_status`, `retry_after_seconds`.

---

## 4. `v2` Consistent Full Snapshot (`GET /api/v1/sync/snapshot?protocol_version=2`)

Executes in one `REPEATABLE READ, READ ONLY` transaction under `tp_app` + `DbActorContext` anchored strictly below `safe_xmin = pg_snapshot_xmin(pg_current_snapshot())`:

- `protocol_version`: `2`
- `snapshot_cursor`: `"v2:<xid>:<seq>"` (`max(latest_safe_change_cursor, effective_min_cursor)`)
- `latest_control_cursor`: `"<xid>:<control_seq>"`
- `authorized_scopes`: sorted by `scope_id ASC`
- `items`: active `Trip` DTOs sorted by `id ASC`
- `tombstones`: minimal deleted `Trip` markers (`{id, scope_id, version, deleted_at, updated_at}`) sorted by `id ASC`
- `candidate_routes`: active `CandidateRoute` sync DTOs sorted by `id ASC`
- `candidate_route_tombstones`: minimal deleted `CandidateRoute` markers (`{id, scope_id, version, deleted_at, updated_at}`) sorted by `id ASC`
- `trip_plans`: active `TripPlan` sync DTOs sorted by `id ASC`
- `trip_budgets`: active `TripBudgetState` sync DTOs sorted by `id ASC`
- `places`: caller's active owned `Place` sync DTOs sorted by `id ASC` (coordinates formatted as canonical decimal strings for deterministic JCS)
- `wishlist_items`: active `TripWishlistItem` sync DTOs sorted by `id ASC`
- `wishlist_item_tombstones`: minimal deleted `TripWishlistItem` markers (`{id, scope_id, version, deleted_at, updated_at}`) sorted by `id ASC`
- `checksum_sha256`: lowercase hex SHA-256 over RFC 8785 (JCS) canonical JSON of:
  ```json
  {
    "authorized_scopes": [...],
    "candidate_route_tombstones": [...],
    "candidate_routes": [...],
    "items": [...],
    "places": [...],
    "protocol_version": 2,
    "snapshot_cursor": "v2:<xid>:<seq>",
    "tombstones": [...],
    "trip_budgets": [...],
    "trip_plans": [...],
    "wishlist_item_tombstones": [...],
    "wishlist_items": [...]
  }
  ```
- **Exact Money Wire Rule**: Every monetary minor-unit amount in `v2` sync DTOs (`estimated_minor`, `overlap_lodging_minor`, `unit_amount_minor`, `source_amount_minor`, `converted_trip_minor`, `initial_target_budget_minor`, `forecast_total_minor`, etc.) is serialized as a **canonical base-10 integer string** (or `null`) and FX rates as **canonical decimal strings** — zero JSON floats and zero `2^53` precision loss in JavaScript/Hermes!

---

## 5. Mobile Client `v1 -> v2` Upgrade & Rebasing Obligations (`R1.1-B5`)

1. Local SQLCipher `v1 -> v2` migration adds `pending_operations.sync_protocol_version INTEGER NOT NULL DEFAULT 1` (preserving `1` on pre-existing R1.0 ops, writing `2` on new R1.1 ops) and sets `sync_meta.protocol_upgrade_resync_required = "1"`.
2. On first R1.1 sync, `SyncCoordinator` runs `GET /api/v1/sync/snapshot?protocol_version=2` before polling `GET /api/v1/sync/changes?protocol_version=2`, verifies `checksum_sha256`, swaps staging tables atomically while preserving all unconfirmed `pending_operations`, and stores the returned `v2:<xid>:<seq>` cursor.
3. On `SyncCommandResponse` ACK (fresh or replayed), `SyncCoordinator` updates each local `server_*` table from `affected_entities` (monotonic `committed_version`) and rebases only the next dependent `PENDING` operation targeting each `(entity_type, entity_id)` to that entity's `committed_version`.
