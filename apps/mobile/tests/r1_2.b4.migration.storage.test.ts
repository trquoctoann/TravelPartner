import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type {
  SyncSnapshotResponseDto,
  TripResponseDto,
} from "@/platform/api/errors";
import {
  compareCursor,
  computeSnapshotChecksumForSnapshot,
  computeSnapshotChecksumV2,
  computeSnapshotChecksumV3,
  DEFAULT_TRIP_ALERT_SETTINGS,
  isNonZeroPreV3Cursor,
  isValidCursor,
  isValidCursorForProtocol,
  isValidV3Cursor,
  parseCursorTuple,
  SyncChecksumError,
  tripScopeId,
  ZERO_CURSOR,
  ZERO_CURSOR_V2,
  ZERO_CURSOR_V3,
} from "@/platform/sync/cursor";
import {
  LOCAL_ACCOUNT_SCHEMA_VERSION,
  SyncStore,
  V3BootstrapRequiredError,
} from "@/platform/sync/syncStore";

import { RealSqliteBridgeAdapter } from "./helpers/realSqliteAdapter";

const R1_0_SCHEMA_V1_STATEMENTS: readonly string[] = [
  `CREATE TABLE IF NOT EXISTS account_profile (
    account_id TEXT PRIMARY KEY NOT NULL,
    display_name TEXT NOT NULL,
    preferred_locale TEXT NOT NULL,
    preferred_currency TEXT NOT NULL,
    home_timezone TEXT NOT NULL,
    session_epoch INTEGER NOT NULL CHECK (session_epoch >= 1),
    current_session_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    updated_at TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS entitlement_scopes (
    scope_id TEXT PRIMARY KEY NOT NULL,
    scope_version INTEGER NOT NULL,
    key_epoch INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'REVOKED')),
    key_locked INTEGER NOT NULL DEFAULT 0 CHECK (key_locked IN (0, 1)),
    updated_at TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS server_trips (
    id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'SOLO' CHECK (mode = 'SOLO'),
    status TEXT NOT NULL DEFAULT 'EXPLORING',
    title TEXT NOT NULL,
    destination_summary TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    base_currency TEXT NOT NULL DEFAULT 'USD',
    currency_registry_version TEXT NOT NULL DEFAULT 'iso4217-subset/v1',
    expected_travelers INTEGER NOT NULL DEFAULT 1,
    start_timezone TEXT NULL,
    end_timezone TEXT NULL,
    start_at_utc TEXT NULL,
    end_at_utc TEXT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS staging_snapshot_trips (
    id TEXT PRIMARY KEY NOT NULL,
    scope_id TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'SOLO' CHECK (mode = 'SOLO'),
    status TEXT NOT NULL DEFAULT 'EXPLORING',
    title TEXT NOT NULL,
    destination_summary TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    base_currency TEXT NOT NULL DEFAULT 'USD',
    currency_registry_version TEXT NOT NULL DEFAULT 'iso4217-subset/v1',
    expected_travelers INTEGER NOT NULL DEFAULT 1,
    start_timezone TEXT NULL,
    end_timezone TEXT NULL,
    start_at_utc TEXT NULL,
    end_at_utc TEXT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS pending_operations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    entity_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    command_type TEXT NOT NULL CHECK (command_type IN ('trip.create', 'trip.update', 'trip.delete')),
    base_version INTEGER NULL,
    payload_json TEXT NOT NULL,
    client_created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFLICT', 'FAILED_TERMINAL')),
    error_code TEXT NULL,
    error_detail TEXT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0
  )`,
  `CREATE TABLE IF NOT EXISTS sync_conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    entity_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    local_draft_json TEXT NOT NULL,
    server_snapshot_json TEXT NULL,
    server_version INTEGER NULL,
    resolution_status TEXT NOT NULL DEFAULT 'OPEN' CHECK (resolution_status IN ('OPEN', 'RESOLVED', 'DISCARDED')),
    created_at TEXT NOT NULL
  )`,
  `PRAGMA user_version = 1`,
];

const V2_ENTITY_CHECK =
  "'trip', 'candidate_route', 'trip_plan', 'trip_budget', 'place', 'wishlist_item'";
const V2_COMMAND_CHECK = [
  "trip.create",
  "trip.update",
  "trip.delete",
  "route.create",
  "route.update_meta",
  "route.set_anchor",
  "route.stop.update_details",
  "route.transit.upsert",
  "route.day_trip.upsert",
  "route.cost_line.upsert",
  "route.cost_line.remove",
  "route.structure.apply",
  "route.delete",
  "trip.finalize_route",
  "trip.start_known_route",
  "trip.return_to_exploring",
  "plan.structure.apply",
  "plan.dates.materialize",
  "plan.transit.select_option",
  "plan.boundary_transit.set",
  "budget.confirm_initial_baseline",
  "budget.estimate.upsert",
  "place.create_manual",
  "wishlist.upsert",
  "wishlist.remove",
  "wishlist.override_hours",
]
  .map((c) => `'${c}'`)
  .join(", ");

const R1_1_SCHEMA_V2_STATEMENTS: readonly string[] = [
  ...R1_0_SCHEMA_V1_STATEMENTS.slice(0, 5),
  `CREATE TABLE IF NOT EXISTS pending_operations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    entity_type TEXT NOT NULL DEFAULT 'trip' CHECK (entity_type IN (${V2_ENTITY_CHECK})),
    entity_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    command_type TEXT NOT NULL CHECK (command_type IN (${V2_COMMAND_CHECK})),
    sync_protocol_version INTEGER NOT NULL DEFAULT 1 CHECK (sync_protocol_version IN (1, 2)),
    base_version INTEGER NULL,
    payload_json TEXT NOT NULL,
    client_created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFLICT', 'FAILED_TERMINAL')),
    error_code TEXT NULL,
    error_detail TEXT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0
  )`,
  `CREATE INDEX IF NOT EXISTS idx_pending_ops_entity_seq
    ON pending_operations (entity_type, entity_id, seq)`,
  `CREATE INDEX IF NOT EXISTS idx_pending_ops_scope_seq
    ON pending_operations (scope_id, seq)`,
  `CREATE TABLE IF NOT EXISTS sync_conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    conflict_kind TEXT NOT NULL DEFAULT 'VERSION_CONFLICT' CHECK (conflict_kind IN ('VERSION_CONFLICT', 'REPREVIEW_REQUIRED')),
    entity_type TEXT NOT NULL DEFAULT 'trip' CHECK (entity_type IN (${V2_ENTITY_CHECK})),
    entity_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    local_draft_json TEXT NOT NULL,
    server_snapshot_json TEXT NULL,
    server_bundle_json TEXT NULL,
    impact_preview_json TEXT NULL,
    rule_set_version TEXT NULL,
    blocking_reasons_json TEXT NULL,
    server_version INTEGER NULL,
    resolution_status TEXT NOT NULL DEFAULT 'OPEN' CHECK (resolution_status IN ('OPEN', 'RESOLVED', 'DISCARDED')),
    created_at TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS server_candidate_routes (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    title TEXT NOT NULL,
    is_anchor INTEGER NOT NULL DEFAULT 0 CHECK (is_anchor IN (0, 1)),
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS staging_snapshot_candidate_routes (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    title TEXT NOT NULL,
    is_anchor INTEGER NOT NULL DEFAULT 0 CHECK (is_anchor IN (0, 1)),
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS server_trip_plans (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    plan_revision INTEGER NOT NULL CHECK (plan_revision >= 1),
    rule_set_version TEXT NOT NULL DEFAULT 'route-rules/v1',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS staging_snapshot_trip_plans (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    plan_revision INTEGER NOT NULL CHECK (plan_revision >= 1),
    rule_set_version TEXT NOT NULL DEFAULT 'route-rules/v1',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS server_trip_budgets (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    initial_target_budget_status TEXT NOT NULL DEFAULT 'UNSET',
    forecast_revision INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL CHECK (version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS staging_snapshot_trip_budgets (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    initial_target_budget_status TEXT NOT NULL DEFAULT 'UNSET',
    forecast_revision INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL CHECK (version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS server_places (
    id TEXT PRIMARY KEY NOT NULL,
    display_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    city TEXT NOT NULL DEFAULT '',
    city_key TEXT NOT NULL DEFAULT '',
    country_code TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'MANUAL_USER',
    is_verified INTEGER NOT NULL DEFAULT 0 CHECK (is_verified IN (0, 1)),
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS staging_snapshot_places (
    id TEXT PRIMARY KEY NOT NULL,
    display_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    city TEXT NOT NULL DEFAULT '',
    city_key TEXT NOT NULL DEFAULT '',
    country_code TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT 'MANUAL_USER',
    is_verified INTEGER NOT NULL DEFAULT 0 CHECK (is_verified IN (0, 1)),
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS server_wishlist_items (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    place_id TEXT NULL,
    city_key TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'BACKUP',
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS staging_snapshot_wishlist_items (
    id TEXT PRIMARY KEY NOT NULL,
    trip_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    place_id TEXT NULL,
    city_key TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT 'BACKUP',
    version INTEGER NOT NULL CHECK (version >= 1),
    deleted_at TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS local_structure_preimages (
    operation_id TEXT PRIMARY KEY NOT NULL,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('candidate_route', 'trip_plan')),
    entity_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    base_revision INTEGER NOT NULL CHECK (base_revision >= 1),
    rule_set_version TEXT NOT NULL,
    preview_input_hash TEXT NOT NULL,
    pre_image_json TEXT NOT NULL,
    optimistic_image_json TEXT NOT NULL,
    created_at TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS reconciled_pull_origins (
    operation_id TEXT PRIMARY KEY NOT NULL,
    seq INTEGER NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    command_type TEXT NOT NULL,
    sync_protocol_version INTEGER NOT NULL,
    base_version INTEGER NULL,
    payload_json TEXT NOT NULL,
    client_created_at TEXT NOT NULL,
    commit_xid TEXT NOT NULL,
    reconciled_targets_json TEXT NOT NULL DEFAULT '{}',
    reconciled_at TEXT NOT NULL
  )`,
  `PRAGMA user_version = 2`,
];

function makeTempDbPath(prefix: string): { readonly dir: string; readonly dbPath: string } {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), `tp-b4-${prefix}-`));
  return { dir, dbPath: path.join(dir, "account.sqlite") };
}

function makeTripDto(overrides: Partial<TripResponseDto> = {}): TripResponseDto {
  const id = overrides.id ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    scope_id: overrides.scope_id ?? tripScopeId(id),
    mode: "SOLO",
    status: "PLANNING",
    previous_status: null,
    alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS },
    title: "Kyoto Autumn Solo",
    destination_summary: "Kyoto & Osaka, Japan",
    notes: "Carry ICOCA card",
    base_currency: "JPY",
    currency_registry_version: "iso4217-subset/v1",
    expected_travelers: 1,
    start_timezone: "Asia/Tokyo",
    end_timezone: "Asia/Tokyo",
    start_at_utc: "2026-11-01T00:00:00Z",
    end_at_utc: "2026-11-08T14:59:59Z",
    version: 3,
    deleted_at: null,
    created_at: "2026-12-01T09:00:00Z",
    updated_at: "2026-12-10T09:00:00Z",
    ...overrides,
  };
}

function buildV3Snapshot(
  overrides: Partial<SyncSnapshotResponseDto> = {}
): SyncSnapshotResponseDto {
  const base: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
    protocol_version: 3,
    snapshot_cursor: overrides.snapshot_cursor ?? "v3:100:1",
    latest_control_cursor: overrides.latest_control_cursor ?? "10:1",
    generated_at: overrides.generated_at ?? "2026-12-15T04:00:00Z",
    authorized_scopes: overrides.authorized_scopes ?? [],
    items: overrides.items ?? [],
    tombstones: overrides.tombstones ?? [],
    candidate_routes: overrides.candidate_routes ?? [],
    candidate_route_tombstones: overrides.candidate_route_tombstones ?? [],
    trip_plans: overrides.trip_plans ?? [],
    trip_budgets: overrides.trip_budgets ?? [],
    places: overrides.places ?? [],
    wishlist_items: overrides.wishlist_items ?? [],
    wishlist_item_tombstones: overrides.wishlist_item_tombstones ?? [],
    bookings: overrides.bookings ?? [],
    booking_tombstones: overrides.booking_tombstones ?? [],
    schedule_items: overrides.schedule_items ?? [],
    schedule_item_tombstones: overrides.schedule_item_tombstones ?? [],
    trip_lodgings: overrides.trip_lodgings ?? [],
    trip_lodging_tombstones: overrides.trip_lodging_tombstones ?? [],
    checklist_items: overrides.checklist_items ?? [],
    checklist_item_tombstones: overrides.checklist_item_tombstones ?? [],
  };
  return {
    ...base,
    checksum_sha256: overrides.checksum_sha256 ?? computeSnapshotChecksumV3(base),
  };
}

function buildV2Snapshot(
  overrides: Partial<SyncSnapshotResponseDto> = {}
): SyncSnapshotResponseDto {
  const base: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
    protocol_version: 2,
    snapshot_cursor: overrides.snapshot_cursor ?? "v2:50:1",
    latest_control_cursor: overrides.latest_control_cursor ?? "5:1",
    generated_at: overrides.generated_at ?? "2026-12-15T03:00:00Z",
    authorized_scopes: overrides.authorized_scopes ?? [],
    items: overrides.items ?? [],
    tombstones: overrides.tombstones ?? [],
    candidate_routes: overrides.candidate_routes ?? [],
    candidate_route_tombstones: overrides.candidate_route_tombstones ?? [],
    trip_plans: overrides.trip_plans ?? [],
    trip_budgets: overrides.trip_budgets ?? [],
    places: overrides.places ?? [],
    wishlist_items: overrides.wishlist_items ?? [],
    wishlist_item_tombstones: overrides.wishlist_item_tombstones ?? [],
  };
  return {
    ...base,
    checksum_sha256: overrides.checksum_sha256 ?? computeSnapshotChecksumV2(base),
  };
}

async function seedPopulatedV2Database(db: RealSqliteBridgeAdapter): Promise<{
  readonly tripId: string;
  readonly planId: string;
  readonly routeId: string;
  readonly budgetId: string;
  readonly placeId: string;
  readonly wishlistId: string;
  readonly scopeId: string;
}> {
  const tripId = "11111111-1111-4111-8111-111111111111";
  const planId = "22222222-2222-4222-8222-222222222222";
  const routeId = "33333333-3333-4333-8333-333333333333";
  const budgetId = "44444444-4444-4444-8444-444444444444";
  const placeId = "55555555-5555-4555-8555-555555555555";
  const wishlistId = "66666666-6666-4666-8666-666666666666";
  const scopeId = tripScopeId(tripId);

  await db.withTransactionAsync(async (tx) => {
    for (const stmt of R1_1_SCHEMA_V2_STATEMENTS) {
      await tx.runAsync(stmt);
    }
    await tx.runAsync(
      "INSERT INTO account_profile (account_id, display_name, preferred_locale, preferred_currency, home_timezone, session_epoch, current_session_id, version, updated_at) " +
        "VALUES ('acct-1', 'Tester', 'en-US', 'JPY', 'Asia/Tokyo', 2, 'sess-1', 1, '2026-12-10T00:00:00Z')"
    );
    await tx.runAsync(
      "INSERT INTO sync_meta (key, value) VALUES ('synced_protocol_version', '2'), " +
        "('protocol_upgrade_resync_required', '0'), ('cursor', 'v2:88:4'), ('control_cursor', '9:1')"
    );
    await tx.runAsync(
      "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
        "VALUES (?, 2, 1, 'ACTIVE', 0, '2026-12-10T00:00:00Z')",
      scopeId
    );
    await tx.runAsync(
      "INSERT INTO server_trips (id, scope_id, mode, status, title, destination_summary, notes, base_currency, currency_registry_version, expected_travelers, start_timezone, end_timezone, start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at) " +
        "VALUES (?, ?, 'SOLO', 'PLANNING', 'Kyoto Autumn', 'Kyoto', 'Legacy notes', 'JPY', 'iso4217-subset/v1', 1, 'Asia/Tokyo', 'Asia/Tokyo', '2026-11-01T00:00:00Z', '2026-11-05T14:59:59Z', 3, NULL, '2026-12-01T00:00:00Z', '2026-12-10T00:00:00Z')",
      tripId,
      scopeId
    );
    await tx.runAsync(
      "INSERT INTO server_candidate_routes (id, trip_id, scope_id, title, is_anchor, version, deleted_at, created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, 'Anchor Route', 1, 2, NULL, '2026-12-01T00:00:00Z', '2026-12-10T00:00:00Z', ?)",
      routeId,
      tripId,
      scopeId,
      JSON.stringify({ id: routeId, trip_id: tripId, scope_id: scopeId, title: "Anchor Route", version: 2, is_anchor: true })
    );
    // Deliberately embed legacy `schedule_items` & `bookings` inside `server_trip_plans`
    // to prove B4 single-normalized-authority reads NEVER fall back to them.
    await tx.runAsync(
      "INSERT INTO server_trip_plans (id, trip_id, scope_id, plan_revision, rule_set_version, created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, 4, 'route-rules/v1', '2026-12-01T00:00:00Z', '2026-12-10T00:00:00Z', ?)",
      planId,
      tripId,
      scopeId,
      JSON.stringify({
        id: planId,
        trip_id: tripId,
        scope_id: scopeId,
        plan_revision: 4,
        rule_set_version: "route-rules/v1",
        total_days: 5,
        legs: [{ leg_key: "leg-1", city_code: "KIX", start_day: 1, end_day: 5, nights: 4 }],
        schedule_items: [{ item_id: "legacy-embedded-item", title: "Legacy Embedded Item" }],
        bookings: [{ booking_id: "legacy-embedded-booking", title: "Legacy Embedded Booking" }],
      })
    );
    await tx.runAsync(
      "INSERT INTO server_trip_budgets (id, trip_id, scope_id, initial_target_budget_status, forecast_revision, version, created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, 'SET', 2, 2, '2026-12-01T00:00:00Z', '2026-12-10T00:00:00Z', ?)",
      budgetId,
      tripId,
      scopeId,
      JSON.stringify({
        id: budgetId,
        trip_id: tripId,
        scope_id: scopeId,
        version: 2,
        trip_currency: "JPY",
        initial_target_budget_status: "SET",
        initial_target_budget_minor: "150000",
        forecast_revision: 2,
        current_forecast_total_minor: "120000",
        estimates: [],
      })
    );
    await tx.runAsync(
      "INSERT INTO server_places (id, display_name, normalized_name, city, city_key, country_code, source_type, is_verified, version, deleted_at, created_at, updated_at, payload_json) " +
        "VALUES (?, 'Kiyomizu-dera', 'kiyomizu-dera', 'Kyoto', 'kyoto', 'JP', 'MANUAL_USER', 0, 1, NULL, '2026-12-01T00:00:00Z', '2026-12-10T00:00:00Z', ?)",
      placeId,
      JSON.stringify({ id: placeId, display_name: "Kiyomizu-dera", version: 1 })
    );
    await tx.runAsync(
      "INSERT INTO server_wishlist_items (id, trip_id, scope_id, place_id, city_key, priority, version, deleted_at, created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, ?, 'kyoto', 'MUST_GO', 1, NULL, '2026-12-01T00:00:00Z', '2026-12-10T00:00:00Z', ?)",
      wishlistId,
      tripId,
      scopeId,
      placeId,
      JSON.stringify({ id: wishlistId, trip_id: tripId, scope_id: scopeId, place_id: placeId, priority: "MUST_GO", version: 1 })
    );

    // Queue a v1 op, a v2 op, and a high-water deleted op (seq=15) to verify sqlite_sequence monotonicity.
    await tx.runAsync(
      "INSERT INTO pending_operations (seq, operation_id, entity_type, entity_id, scope_id, command_type, sync_protocol_version, base_version, payload_json, client_created_at, status, retry_count) " +
        "VALUES (3, 'op-v1-legacy', 'trip', ?, ?, 'trip.update', 1, 3, ?, '2026-12-10T01:00:00Z', 'PENDING', 1)",
      tripId,
      scopeId,
      JSON.stringify({ notes: "Updated offline on v1" })
    );
    await tx.runAsync(
      "INSERT INTO pending_operations (seq, operation_id, entity_type, entity_id, scope_id, command_type, sync_protocol_version, base_version, payload_json, client_created_at, status, retry_count) " +
        "VALUES (7, 'op-v2-plan', 'trip_plan', ?, ?, 'plan.structure.apply', 2, 4, ?, '2026-12-10T02:00:00Z', 'CONFLICT', 2)",
      planId,
      scopeId,
      JSON.stringify({ command: { action: "UPDATE_LEG_NIGHTS" }, preview_input_hash: "a".repeat(64) })
    );
    await tx.runAsync(
      "INSERT INTO pending_operations (seq, operation_id, entity_type, entity_id, scope_id, command_type, sync_protocol_version, base_version, payload_json, client_created_at, status, retry_count) " +
        "VALUES (15, 'op-deleted-highwater', 'trip', ?, ?, 'trip.update', 2, 3, '{}', '2026-12-10T02:30:00Z', 'PENDING', 0)",
      tripId,
      scopeId
    );
    await tx.runAsync("DELETE FROM pending_operations WHERE operation_id = 'op-deleted-highwater'");

    await tx.runAsync(
      "INSERT INTO sync_conflicts (id, operation_id, conflict_kind, entity_type, entity_id, scope_id, local_draft_json, server_snapshot_json, server_bundle_json, impact_preview_json, rule_set_version, blocking_reasons_json, server_version, resolution_status, created_at) " +
        "VALUES (11, 'op-v2-plan', 'REPREVIEW_REQUIRED', 'trip_plan', ?, ?, ?, NULL, NULL, NULL, 'route-rules/v1', '[\"STALE_PREVIEW\"]', 5, 'OPEN', '2026-12-10T03:00:00Z')",
      planId,
      scopeId,
      JSON.stringify({ command: { action: "UPDATE_LEG_NIGHTS" } })
    );
    await tx.runAsync(
      "INSERT INTO sync_conflicts (id, operation_id, conflict_kind, entity_type, entity_id, scope_id, local_draft_json, server_version, resolution_status, created_at) " +
        "VALUES (20, 'conflict-deleted-highwater', 'VERSION_CONFLICT', 'trip', ?, ?, '{}', 3, 'DISCARDED', '2026-12-10T03:10:00Z')",
      tripId,
      scopeId
    );
    await tx.runAsync("DELETE FROM sync_conflicts WHERE operation_id = 'conflict-deleted-highwater'");

    await tx.runAsync(
      "INSERT INTO local_structure_preimages (operation_id, entity_type, entity_id, scope_id, base_revision, rule_set_version, preview_input_hash, pre_image_json, optimistic_image_json, created_at) " +
        "VALUES ('op-v2-plan', 'trip_plan', ?, ?, 4, 'route-rules/v1', ?, ?, ?, '2026-12-10T02:00:00Z')",
      planId,
      scopeId,
      "a".repeat(64),
      JSON.stringify({ id: planId, plan_revision: 4 }),
      JSON.stringify({ id: planId, plan_revision: 5 })
    );
    await tx.runAsync(
      "INSERT INTO reconciled_pull_origins (operation_id, seq, entity_type, entity_id, scope_id, command_type, sync_protocol_version, base_version, payload_json, client_created_at, commit_xid, reconciled_targets_json, reconciled_at) " +
        "VALUES ('op-origin-1', 2, 'trip', ?, ?, 'trip.update', 2, 2, '{}', '2026-12-09T00:00:00Z', '88', '{\"trip:11111111-1111-4111-8111-111111111111\":3}', '2026-12-10T00:00:00Z')",
      tripId,
      scopeId
    );
  });

  return { tripId, planId, routeId, budgetId, placeId, wishlistId, scopeId };
}

describe("R1.2-B4 Stage B — v3 Cursors, Locked Golden Checksums, Schema 2->3 Migration, Bootstrap Gating & Revocation", () => {
  it("matches locked Sync v3 golden 20-key RFC 8785 JCS SHA-256 checksum vectors and validates v3 cursors (B4-CURSOR-01, B4-SNAPSHOT-01)", () => {
    // Golden vector 1: Empty v3 snapshot (engineering/sync-v3-contract.md §3.2)
    const emptyDigest = computeSnapshotChecksumV3({
      snapshot_cursor: ZERO_CURSOR_V3,
      authorized_scopes: [],
      items: [],
      tombstones: [],
      candidate_routes: [],
      candidate_route_tombstones: [],
      trip_plans: [],
      trip_budgets: [],
      places: [],
      wishlist_items: [],
      wishlist_item_tombstones: [],
      bookings: [],
      booking_tombstones: [],
      schedule_items: [],
      schedule_item_tombstones: [],
      trip_lodgings: [],
      trip_lodging_tombstones: [],
      checklist_items: [],
      checklist_item_tombstones: [],
    });
    expect(emptyDigest).toBe(
      "7fcab19b1edcf08abbbb47672abc518376c686aa0b912f7b691fa0e0e648e83d"
    );

    // Golden vector 2: Populated v3 snapshot with Unicode Vietnamese/Japanese title and tombstone
    const populatedDigest = computeSnapshotChecksumV3({
      snapshot_cursor: "v3:42:7",
      authorized_scopes: [
        {
          key_epoch: 1,
          scope_id: "trip:00000000-0000-0000-0000-000000000001",
          scope_version: 1,
        },
      ],
      items: [],
      tombstones: [],
      candidate_routes: [],
      candidate_route_tombstones: [],
      trip_plans: [],
      trip_budgets: [],
      places: [],
      wishlist_items: [],
      wishlist_item_tombstones: [],
      bookings: [
        {
          booking_key: "bk-1",
          id: "00000000-0000-0000-0000-000000000010",
          status: "ACTIVE",
          version: 1,
        },
      ],
      booking_tombstones: [],
      schedule_items: [
        {
          id: "00000000-0000-0000-0000-000000000020",
          item_key: "it-1",
          title: "Phở Bát Đàn — 東京",
          version: 1,
        },
      ],
      schedule_item_tombstones: [
        {
          deleted_at: "2026-12-14T03:00:00Z",
          id: "00000000-0000-0000-0000-000000000021",
          scope_id: "trip:00000000-0000-0000-0000-000000000001",
          updated_at: "2026-12-14T03:00:00Z",
          version: 2,
        },
      ],
      trip_lodgings: [
        {
          id: "00000000-0000-0000-0000-000000000030",
          leg_key: "leg-1",
          name: "Ryokan",
          version: 1,
        },
      ],
      trip_lodging_tombstones: [],
      checklist_items: [
        {
          id: "00000000-0000-0000-0000-000000000040",
          status: "NOT_STARTED",
          title: "Check passport",
          version: 1,
        },
      ],
      checklist_item_tombstones: [],
    });
    expect(populatedDigest).toBe(
      "6698b7b92aab1b255e52aec2cf84399129465a49f6a933f7eb99fa9a1a5aae66"
    );

    // Unsupported protocol version fails closed with SyncChecksumError
    expect(() =>
      computeSnapshotChecksumForSnapshot({
        ...buildV3Snapshot(),
        protocol_version: 99,
      })
    ).toThrow(SyncChecksumError);

    // v3 cursor 64-bit BigInt bounds & protocol discrimination
    expect(isValidV3Cursor(ZERO_CURSOR_V3)).toBe(true);
    expect(isValidV3Cursor("v3:18446744073709551615:9223372036854775807")).toBe(true);
    expect(isValidV3Cursor("v3:18446744073709551616:1")).toBe(false);
    expect(isValidV3Cursor("v3:1:9223372036854775808")).toBe(false);
    expect(isValidV3Cursor("v2:10:1")).toBe(false);
    expect(isValidCursor("v3:18446744073709551615:9223372036854775807")).toBe(true);
    expect(parseCursorTuple("v3:18446744073709551615:42")).toEqual([
      18446744073709551615n,
      42n,
    ]);
    expect(compareCursor("v3:10:2", "v3:10:1")).toBe(1);
    expect(compareCursor("v3:18446744073709551615:2", "v3:18446744073709551615:1")).toBe(1);

    expect(isValidCursorForProtocol("v3:10:1", 3)).toBe(true);
    expect(isValidCursorForProtocol("v3:10:1", 2)).toBe(false);
    expect(isValidCursorForProtocol("v3:10:1", 1)).toBe(false);
    expect(isValidCursorForProtocol("v2:10:1", 3)).toBe(false);
    expect(isValidCursorForProtocol("10:1", 3)).toBe(false);

    expect(isNonZeroPreV3Cursor(ZERO_CURSOR)).toBe(false);
    expect(isNonZeroPreV3Cursor(ZERO_CURSOR_V2)).toBe(false);
    expect(isNonZeroPreV3Cursor(ZERO_CURSOR_V3)).toBe(false);
    expect(isNonZeroPreV3Cursor("10:1")).toBe(true);
    expect(isNonZeroPreV3Cursor("v2:10:1")).toBe(true);
    expect(isNonZeroPreV3Cursor("v3:10:1")).toBe(false);
  });

  it("initializes fresh local SQLite DB at schema version 3 with READY v3 status (B4-MIG-01)", async () => {
    const { dir, dbPath } = makeTempDbPath("fresh-v3");
    const db = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const store = new SyncStore(db);
      expect(await store.initialize()).toBe(LOCAL_ACCOUNT_SCHEMA_VERSION);
      expect(LOCAL_ACCOUNT_SCHEMA_VERSION).toBe(3);
      expect(await store.getSchemaVersion()).toBe(3);
      expect(await store.initialize()).toBe(3); // idempotent

      const v3Status = await store.getV3BootstrapStatus();
      expect(v3Status).toEqual({
        state: "READY",
        syncedProtocolVersion: 3,
        protocolUpgradeResyncRequired: false,
        cursor: ZERO_CURSOR,
      });

      const tables = await db.getAllAsync<{ name: string }>(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name ASC"
      );
      const tableNames = new Set(tables.map((t) => t.name));
      for (const expectedTable of [
        "server_schedule_items",
        "staging_snapshot_schedule_items",
        "server_bookings",
        "staging_snapshot_bookings",
        "server_trip_lodgings",
        "staging_snapshot_trip_lodgings",
        "server_checklist_items",
        "staging_snapshot_checklist_items",
        "local_execution_preimages",
        "trusted_clock_anchor",
        "trip_clock_progressions",
      ]) {
        expect(tableNames.has(expectedTable)).toBe(true);
      }
    } finally {
      await db.closeAsync();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("migrates populated schema 2 -> 3 non-destructively, preserves sqlite_sequence monotonicity, enforces V3_BOOTSTRAP_REQUIRED, and clears only on verified v3 snapshot (B4-MIG-01, B4-BOOT-01)", async () => {
    const { dir, dbPath } = makeTempDbPath("v2-to-v3");
    const db = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const seeded = await seedPopulatedV2Database(db);
      const store = new SyncStore(db);

      expect(await store.getSchemaVersion()).toBe(2);
      expect(await store.initialize()).toBe(3);
      expect(await store.getSchemaVersion()).toBe(3);
      expect(await store.initialize()).toBe(3); // idempotent

      // 1. All pre-existing v1/v2 pending ops, conflicts, preimages, reconciled origins, and server rows preserved verbatim.
      const pendingOps = await store.listAllPendingOperations();
      expect(pendingOps).toHaveLength(2);
      expect(pendingOps[0]).toMatchObject({
        seq: 3,
        operationId: "op-v1-legacy",
        entityType: "trip",
        commandType: "trip.update",
        syncProtocolVersion: 1,
        baseVersion: 3,
        status: "PENDING",
        retryCount: 1,
      });
      expect(pendingOps[1]).toMatchObject({
        seq: 7,
        operationId: "op-v2-plan",
        entityType: "trip_plan",
        commandType: "plan.structure.apply",
        syncProtocolVersion: 2,
        baseVersion: 4,
        status: "CONFLICT",
        retryCount: 2,
      });

      const conflicts = await store.listConflicts();
      expect(conflicts).toHaveLength(1);
      expect(conflicts[0]).toMatchObject({
        id: 11,
        operationId: "op-v2-plan",
        conflictKind: "REPREVIEW_REQUIRED",
        serverVersion: 5,
      });

      const preimage = await store.getStructurePreimage("op-v2-plan");
      expect(preimage).not.toBeNull();
      expect(preimage?.previewInputHash).toBe("a".repeat(64));

      const originRow = await db.getFirstAsync<{ operation_id: string }>(
        "SELECT operation_id FROM reconciled_pull_origins WHERE operation_id = 'op-origin-1'"
      );
      expect(originRow?.operation_id).toBe("op-origin-1");

      // 2. sqlite_sequence monotonicity preserved (> 15 for pending_operations, >= 20 for sync_conflicts).
      const seqRows = await db.getAllAsync<{ name: string; seq: number }>(
        "SELECT name, seq FROM sqlite_sequence WHERE name IN ('pending_operations', 'sync_conflicts')"
      );
      const seqMap = new Map(seqRows.map((r) => [r.name, r.seq]));
      expect(seqMap.get("pending_operations")).toBe(15);
      expect(seqMap.get("sync_conflicts")).toBe(20);

      // Queuing a new v2 operation allocates seq > 15 (never reuses deleted seq numbers).
      const nextV2Op = await store.queueUpdateTrip({
        operationId: "op-v2-after-mig",
        tripId: seeded.tripId,
        patch: { notes: "Post-migration v2 edit" },
        clientCreatedAtIso: "2026-12-15T04:01:00Z",
      });
      expect(nextV2Op.seq).toBe(16);

      // 3. Protocol upgrade bootstrap gate: V3_BOOTSTRAP_REQUIRED is active while R1.1 reads stay intact.
      expect(await store.requiresProtocolUpgradeResync(3)).toBe(true);
      expect(await store.getV3BootstrapStatus()).toEqual({
        state: "V3_BOOTSTRAP_REQUIRED",
        syncedProtocolVersion: 2,
        protocolUpgradeResyncRequired: true,
        cursor: "v2:88:4",
      });

      // R1.1 reads still work on migrated data.
      const visibleTrips = await store.listVisibleTrips();
      expect(visibleTrips).toHaveLength(1);
      expect(visibleTrips[0]?.id).toBe(seeded.tripId);
      expect(await store.getTripPlanForTrip(seeded.tripId)).not.toBeNull();
      expect(await store.getTripBudgetForTrip(seeded.tripId)).not.toBeNull();
      expect(await store.listCandidateRoutesForTrip(seeded.tripId)).toHaveLength(1);
      expect(await store.listWishlistItemsForTrip(seeded.tripId)).toHaveLength(1);

      // Normalized v3 reads explicitly report V3_BOOTSTRAP_REQUIRED (never empty [] and never reading legacy embedded plan JSON).
      expect(await store.listScheduleItemsForTrip(seeded.tripId)).toEqual({
        availability: "V3_BOOTSTRAP_REQUIRED",
        data: null,
      });
      expect(await store.listBookingsForTrip(seeded.tripId)).toEqual({
        availability: "V3_BOOTSTRAP_REQUIRED",
        data: null,
      });
      expect(await store.listTripLodgingsForTrip(seeded.tripId)).toEqual({
        availability: "V3_BOOTSTRAP_REQUIRED",
        data: null,
      });
      expect(await store.listChecklistItemsForTrip(seeded.tripId)).toEqual({
        availability: "V3_BOOTSTRAP_REQUIRED",
        data: null,
      });

      // Queuing any v3 command fails closed with V3BootstrapRequiredError until v3 snapshot succeeds.
      await expect(
        store.queueCommand({
          operationId: "op-v3-blocked",
          commandType: "checklist.item.create",
          entityId: "77777777-7777-4777-8777-777777777777",
          scopeId: seeded.scopeId,
          baseVersion: 0,
          payload: { trip_id: seeded.tripId, title: "Pack adapter" },
          clientCreatedAtIso: "2026-12-15T04:02:00Z",
        })
      ).rejects.toThrow(V3BootstrapRequiredError);

      // Applying a protocol_version=2 snapshot does NOT clear V3_BOOTSTRAP_REQUIRED!
      const v2Snap = buildV2Snapshot({
        snapshot_cursor: "v2:95:1",
        authorized_scopes: [{ scope_id: seeded.scopeId, scope_version: 2, key_epoch: 1 }],
        items: [makeTripDto({ id: seeded.tripId })],
      });
      await store.applySnapshotResync(v2Snap);
      expect(await store.getV3BootstrapStatus()).toMatchObject({
        state: "V3_BOOTSTRAP_REQUIRED",
        syncedProtocolVersion: 2,
      });
      expect(await store.listScheduleItemsForTrip(seeded.tripId)).toEqual({
        availability: "V3_BOOTSTRAP_REQUIRED",
        data: null,
      });

      // Corrupted v3 snapshot checksum fails closed without touching live tables or leaving staging rows.
      const badV3Snap = buildV3Snapshot({
        snapshot_cursor: "v3:120:1",
        authorized_scopes: [{ scope_id: seeded.scopeId, scope_version: 2, key_epoch: 1 }],
        items: [makeTripDto({ id: seeded.tripId })],
        checksum_sha256: "0".repeat(64),
      });
      await expect(store.applySnapshotResync(badV3Snap)).rejects.toThrow(SyncChecksumError);
      expect(await store.getV3BootstrapStatus()).toMatchObject({
        state: "V3_BOOTSTRAP_REQUIRED",
      });
      const stagingCount = await db.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM staging_snapshot_schedule_items"
      );
      expect(stagingCount?.cnt).toBe(0);

      // Verified v3 snapshot atomically populates normalized tables and clears V3_BOOTSTRAP_REQUIRED.
      const normalizedItemId = "88888888-8888-4888-8888-888888888888";
      const normalizedBookingId = "99999999-9999-4999-8999-999999999999";
      const validV3Snap = buildV3Snapshot({
        snapshot_cursor: "v3:120:5",
        authorized_scopes: [{ scope_id: seeded.scopeId, scope_version: 3, key_epoch: 1 }],
        items: [
          makeTripDto({
            id: seeded.tripId,
            previous_status: null,
            alert_settings: { ...DEFAULT_TRIP_ALERT_SETTINGS, long_travel_minutes: 75 },
          }),
        ],
        trip_plans: [
          {
            id: seeded.planId,
            trip_id: seeded.tripId,
            scope_id: seeded.scopeId,
            plan_revision: 5,
            rule_set_version: "route-rules/v1",
            schedule_items: [{ item_id: "stale-embedded-never-read", title: "Stale Embedded" }],
            bookings: [{ booking_id: "stale-embedded-bk", title: "Stale Embedded Booking" }],
          },
        ],
        schedule_items: [
          {
            id: normalizedItemId,
            plan_id: seeded.planId,
            trip_id: seeded.tripId,
            scope_id: seeded.scopeId,
            item_key: "it-1",
            leg_key: "leg-1",
            day_index: 1,
            title: "Fushimi Inari Dawn Walk",
            fixity: "FLEXIBLE",
            plan_status: "SCHEDULED",
            execution_status: "PLANNED",
            version: 2,
          },
        ],
        bookings: [
          {
            id: normalizedBookingId,
            plan_id: seeded.planId,
            trip_id: seeded.tripId,
            scope_id: seeded.scopeId,
            booking_key: "bk-1",
            title: "Shinkansen Nozomi",
            is_hard_booking: true,
            target_kind: "TRANSIT",
            target_id: "tr-1",
            status: "ACTIVE",
            confirmation_ref_redacted: "***7890",
            version: 1,
          },
        ],
      });
      await store.applySnapshotResync(validV3Snap);

      expect(await store.getV3BootstrapStatus()).toEqual({
        state: "READY",
        syncedProtocolVersion: 3,
        protocolUpgradeResyncRequired: false,
        cursor: "v3:120:5",
      });

      // Single Normalized Authority: schedule/booking reads come STRICTLY from server_schedule_items / server_bookings.
      const schedRes = await store.listScheduleItemsForTrip(seeded.tripId);
      expect(schedRes.availability).toBe("READY");
      expect(schedRes.data).toHaveLength(1);
      expect(schedRes.data?.[0]?.id).toBe(normalizedItemId);
      expect(schedRes.data?.[0]?.data.title).toBe("Fushimi Inari Dawn Walk");

      const bkRes = await store.listBookingsForTrip(seeded.tripId);
      expect(bkRes.availability).toBe("READY");
      expect(bkRes.data).toHaveLength(1);
      expect(bkRes.data?.[0]?.id).toBe(normalizedBookingId);
      expect(bkRes.data?.[0]?.data.confirmation_ref_redacted).toBe("***7890");

      const tripAfterSnap = await store.getVisibleTrip(seeded.tripId);
      expect(tripAfterSnap?.alertSettings?.long_travel_minutes).toBe(75);

      // Pre-upgrade queued v1/v2 operations AND the incomplete pull origin (retained for replay
      // after 2->3 snapshot upgrade) are preserved cleanly after v3 snapshot resync!
      const opsAfterSnap = await store.listAllPendingOperations();
      expect(opsAfterSnap.map((o) => o.operationId)).toEqual([
        "op-origin-1",
        "op-v1-legacy",
        "op-v2-plan",
        "op-v2-after-mig",
      ]);
    } finally {
      await db.closeAsync();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("atomically migrates R1.0 schema 1 -> 2 -> 3 preserving all R1.0 queued commands and conflicts (B4-MIG-01)", async () => {
    const { dir, dbPath } = makeTempDbPath("v1-to-v3");
    const db = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const tripId = "11111111-1111-4111-8111-111111111111";
      const scopeId = tripScopeId(tripId);
      await db.withTransactionAsync(async (tx) => {
        for (const stmt of R1_0_SCHEMA_V1_STATEMENTS) {
          await tx.runAsync(stmt);
        }
        await tx.runAsync("INSERT INTO sync_meta (key, value) VALUES ('cursor', '42:3')");
        await tx.runAsync(
          "INSERT INTO pending_operations (seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
            "VALUES (5, 'op-r10-create', ?, ?, 'trip.create', 0, ?, '2026-12-01T00:00:00Z', 'PENDING')",
          tripId,
          scopeId,
          JSON.stringify({ title: "R1.0 Offline Trip", destination_summary: "Hanoi" })
        );
      });

      const store = new SyncStore(db);
      expect(await store.initialize()).toBe(3);
      expect(await store.getSchemaVersion()).toBe(3);
      expect(await store.getV3BootstrapStatus()).toEqual({
        state: "V3_BOOTSTRAP_REQUIRED",
        syncedProtocolVersion: 1,
        protocolUpgradeResyncRequired: true,
        cursor: "42:3",
      });
      const ops = await store.listAllPendingOperations();
      expect(ops).toHaveLength(1);
      expect(ops[0]).toMatchObject({
        seq: 5,
        operationId: "op-r10-create",
        entityType: "trip",
        syncProtocolVersion: 1,
        commandType: "trip.create",
      });
    } finally {
      await db.closeAsync();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("rolls back cleanly on mid-migration failure, survives hard OS SIGKILL crash, and fails closed on future user_version (B4-MIG-02, B4-FAULT-01)", async () => {
    const { dir, dbPath } = makeTempDbPath("fault-mig");
    let db = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      await seedPopulatedV2Database(db);

      // 1. Injected mid-transaction failure during 2 -> 3 migration rolls back atomically.
      let failOnce = true;
      const faultyAdapter = {
        execAsync: db.execAsync.bind(db),
        getFirstAsync: db.getFirstAsync.bind(db),
        getAllAsync: db.getAllAsync.bind(db),
        runAsync: db.runAsync.bind(db),
        closeAsync: db.closeAsync.bind(db),
        integrityCheck: db.integrityCheck.bind(db),
        withTransactionAsync: <T,>(fn: (tx: typeof db) => Promise<T>): Promise<T> =>
          db.withTransactionAsync(async (realTx) => {
            const wrappedTx = {
              execAsync: realTx.execAsync.bind(realTx),
              getFirstAsync: realTx.getFirstAsync.bind(realTx),
              getAllAsync: realTx.getAllAsync.bind(realTx),
              closeAsync: realTx.closeAsync.bind(realTx),
              integrityCheck: realTx.integrityCheck.bind(realTx),
              withTransactionAsync: realTx.withTransactionAsync.bind(realTx),
              runAsync: async (source: string, ...params: unknown[]) => {
                if (failOnce && source.includes("CREATE TABLE IF NOT EXISTS trusted_clock_anchor")) {
                  failOnce = false;
                  throw new Error("INJECTED_MID_MIGRATION_DISK_ERROR");
                }
                return realTx.runAsync(source, ...params);
              },
            } as unknown as typeof db;
            return fn(wrappedTx);
          }),
      };

      const failingStore = new SyncStore(faultyAdapter);
      await expect(failingStore.initialize()).rejects.toThrow("INJECTED_MID_MIGRATION_DISK_ERROR");

      // Schema stayed cleanly at 2 with zero partial v3 tables and intact v2 pending ops.
      const verAfterFail = await db.getFirstAsync<{ user_version: number }>("PRAGMA user_version");
      expect(verAfterFail?.user_version).toBe(2);
      const partialTable = await db.getFirstAsync<{ name: string }>(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'server_schedule_items'"
      );
      expect(partialTable).toBeNull();
      const intactOps = await db.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM pending_operations"
      );
      expect(intactOps?.cnt).toBe(2);

      // 2. Real OS SIGKILL hard crash mid-migration inside BEGIN IMMEDIATE rolls back cleanly on reopen.
      await db.simulateHardCrashMidTransaction("PRAGMA user_version = 3");

      db = await RealSqliteBridgeAdapter.open(dbPath);
      expect(await db.integrityCheck()).toBe("ok");
      const verAfterSigkill = await db.getFirstAsync<{ user_version: number }>(
        "PRAGMA user_version"
      );
      expect(verAfterSigkill?.user_version).toBe(2);

      const recoveredStore = new SyncStore(db);
      expect(await recoveredStore.initialize()).toBe(3);
      expect(await db.integrityCheck()).toBe("ok");
      expect(await recoveredStore.listAllPendingOperations()).toHaveLength(2);

      // 3. Future schema version fails closed without mutating DB.
      await db.runAsync("PRAGMA user_version = 99");
      await expect(recoveredStore.initialize()).rejects.toThrow(
        /Unsupported local account schema version 99/
      );
    } finally {
      await db.closeAsync();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("purges ALL R1.2 trip-scoped base, staging, preimage, queue, conflict, and clock-progression tables on scope revocation while preserving other trips (B4-SEC-01)", async () => {
    const { dir, dbPath } = makeTempDbPath("revoke-v3");
    const db = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const store = new SyncStore(db);
      await store.initialize();

      const tripA = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
      const tripB = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
      const scopeA = tripScopeId(tripA);
      const scopeB = tripScopeId(tripB);

      const snap = buildV3Snapshot({
        snapshot_cursor: "v3:200:1",
        authorized_scopes: [
          { scope_id: scopeA, scope_version: 1, key_epoch: 1 },
          { scope_id: scopeB, scope_version: 1, key_epoch: 1 },
        ],
        items: [makeTripDto({ id: tripA, title: "Trip A" }), makeTripDto({ id: tripB, title: "Trip B" })],
        schedule_items: [
          { id: "si-a", plan_id: "plan-a", trip_id: tripA, scope_id: scopeA, item_key: "a1", title: "Secret A", version: 1 },
          { id: "si-b", plan_id: "plan-b", trip_id: tripB, scope_id: scopeB, item_key: "b1", title: "Keep B", version: 1 },
        ],
        bookings: [
          { id: "bk-a", plan_id: "plan-a", trip_id: tripA, scope_id: scopeA, booking_key: "bk-a", title: "Flight A", version: 1 },
          { id: "bk-b", plan_id: "plan-b", trip_id: tripB, scope_id: scopeB, booking_key: "bk-b", title: "Flight B", version: 1 },
        ],
        trip_lodgings: [
          { id: "lg-a", plan_id: "plan-a", trip_id: tripA, scope_id: scopeA, leg_key: "leg-a", name: "Hotel A", version: 1 },
        ],
        checklist_items: [
          { id: "cl-a", trip_id: tripA, scope_id: scopeA, title: "Visa A", status: "NOT_STARTED", version: 1 },
        ],
      });
      await store.applySnapshotResync(snap);

      // Populate execution preimage, pending op, and clock progression on trip A.
      await store.queueExecutionCommandAtomically({
        operationId: "op-exec-a",
        commandType: "checklist.item.set_status",
        entityId: "cl-a",
        scopeId: scopeA,
        clientCreatedAtIso: "2026-12-15T04:05:00Z",
        prepareInTx: async () => ({
          baseVersion: 1,
          payload: { status: "DONE" },
          preimage: {
            baseRevision: 1,
            ruleSetVersion: "execution-rules/v1",
            previewInputHash: null,
            preImage: { status: "NOT_STARTED" },
            optimisticEffects: {
              checklist_items: [{ id: "cl-a", status: "DONE" }],
            },
          },
        }),
      });
      await store.saveTripClockProgression({
        tripId: tripA,
        scopeId: scopeA,
        highestEffectiveState: "ACTIVE",
        basisTripVersion: 3,
        basisStoredStatus: "PLANNING",
        basisStartAtUtc: "2026-11-01T00:00:00Z",
        basisEndAtUtc: "2026-11-08T14:59:59Z",
        basisEvaluatedAtUtc: "2026-11-02T00:00:00Z",
        updatedAt: "2026-12-15T04:05:00Z",
      });
      await store.saveTripClockProgression({
        tripId: tripB,
        scopeId: scopeB,
        highestEffectiveState: "PLANNING",
        basisTripVersion: 3,
        basisStoredStatus: "PLANNING",
        basisStartAtUtc: "2026-11-01T00:00:00Z",
        basisEndAtUtc: "2026-11-08T14:59:59Z",
        basisEvaluatedAtUtc: "2026-10-01T00:00:00Z",
        updatedAt: "2026-12-15T04:05:00Z",
      });

      // Revoke scopeA via entitlement control event.
      const { revokedScopeIds } = await store.applyPullBatch({
        entitlementEvents: [
          {
            control_seq: 1,
            control_cursor: "20:1",
            scope_id: scopeA,
            scope_version: 2,
            key_epoch: 2,
            status: "REVOKED",
            occurred_at: "2026-12-15T04:06:00Z",
          },
        ],
        nextControlCursor: "20:1",
        changes: [],
        nextCursor: "v3:200:1",
      });
      expect(revokedScopeIds).toEqual([scopeA]);

      // Zero rows remain for scopeA across all v3 tables, preimages, queues, and clock progressions.
      for (const table of [
        "server_trips",
        "server_schedule_items",
        "server_bookings",
        "server_trip_lodgings",
        "server_checklist_items",
        "local_execution_preimages",
        "pending_operations",
        "trip_clock_progressions",
      ]) {
        const row = await db.getFirstAsync<{ cnt: number }>(
          `SELECT COUNT(*) AS cnt FROM ${table} WHERE scope_id = ?`,
          scopeA
        );
        expect(row?.cnt).toBe(0);
      }
      expect(await store.listTripPendingChanges(tripA)).toEqual([]);

      // Trip B remains completely intact!
      expect(await store.getVisibleTrip(tripB)).not.toBeNull();
      expect((await store.listScheduleItemsForTrip(tripB)).data).toHaveLength(1);
      expect((await store.listBookingsForTrip(tripB)).data).toHaveLength(1);
      expect(await store.getTripClockProgression(tripB)).not.toBeNull();
    } finally {
      await db.closeAsync();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("separates soft-deleted trashed trips from active visible trips cleanly (B4-READ-01)", async () => {
    const { dir, dbPath } = makeTempDbPath("trash-sep");
    const db = await RealSqliteBridgeAdapter.open(dbPath);
    try {
      const store = new SyncStore(db);
      await store.initialize();
      const activeId = "11111111-1111-4111-8111-111111111111";
      const trashedId = "22222222-2222-4222-8222-222222222222";
      const snap = buildV3Snapshot({
        snapshot_cursor: "v3:10:1",
        authorized_scopes: [
          { scope_id: tripScopeId(activeId), scope_version: 1, key_epoch: 1 },
          { scope_id: tripScopeId(trashedId), scope_version: 1, key_epoch: 1 },
        ],
        items: [makeTripDto({ id: activeId, title: "Active Solo" })],
        tombstones: [
          {
            id: trashedId,
            scope_id: tripScopeId(trashedId),
            version: 4,
            deleted_at: "2026-12-12T00:00:00Z",
            updated_at: "2026-12-12T00:00:00Z",
          },
        ],
      });
      await store.applySnapshotResync(snap);

      const visible = await store.listVisibleTrips();
      const trashed = await store.listTrashedTrips();
      expect(visible.map((t) => t.id)).toEqual([activeId]);
      expect(trashed.map((t) => t.id)).toEqual([trashedId]);
      expect(trashed[0]?.deletedAt).toBe("2026-12-12T00:00:00Z");
    } finally {
      await db.closeAsync();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});
