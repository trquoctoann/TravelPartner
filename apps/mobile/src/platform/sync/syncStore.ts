/**
 * Production encrypted per-account local SQLite sync store (R1.0 + R1.1-B5 Sync v2).
 *
 * Separates authoritative server state (`server_trips`, `server_candidate_routes`,
 * `server_trip_plans`, `server_trip_budgets`, `server_places`, `server_wishlist_items`,
 * `account_profile`, `entitlement_scopes`) from device-local `pending_operations`,
 * `local_structure_preimages`, and non-lossy `sync_conflicts`, enforcing:
 * - Atomic, crash-safe `LOCAL_ACCOUNT_SCHEMA_VERSION` `1 -> 2` migration preserving all pre-existing
 *   R1.0 `pending_operations` with `sync_protocol_version = 1` and flagging mandatory `v2` snapshot
 *   resync (`protocol_upgrade_resync_required = "1"`)
 * - Multi-entity `affected_entities` ACK-before-pull & pull-before-ACK (`origin_operation_id`)
 *   reconciliation with exact per-`(entity_type, entity_id)` `committed_version` rebasing
 * - Per-trip FIFO barriers for multi-entity/structural commands alongside per-entity FIFO ordering
 * - Cryptographic-erasure-ready scope lock & purge across all trip-scoped tables
 * - Staging-table atomic snapshot swap after RFC 8785 JCS SHA-256 verification (v1 & v2)
 * - Offline structural preview, optimistic local apply with pre-images, and `409 REPREVIEW_REQUIRED`
 *   draft preservation with explicit Re-apply and Discard resolution
 * - Blocking badge precedence (`Conflict` > `Sync failed` > `Pending sync` > `Synced`)
 */

import {
  convertMoneyTs,
  createFxSnapshotTs,
  createMoneyTs,
  type RoundingMode,
} from "../../domain/money";
import {
  type BoundaryPointDto,
  buildBoundaryTransitsTs,
  ROUTE_RULE_SET_VERSION,
  RouteDomainErrorTs,
  type TripBoundaryTransitDto,
  type TripLegDto,
  type TripState,
} from "../../domain/route";
import type {
  AccountProfileResponseDto,
  AffectedEntityAckResponseDto,
  BootstrapAccountResponseDto,
  EntitlementEventResponseDto,
  ServerBundleDto,
  SyncChangeResponseDto,
  SyncCommandPayloadDto,
  SyncEntityType,
  SyncSnapshotResponseDto,
  SyncTripCommandPayloadDto,
  TripResponseDto,
} from "../api/errors";
import { isSyncEntityType, isTripPayload } from "../api/errors";
import type { EncryptedSqliteAdapter } from "../database/sqlite";
import {
  canonicalizeJson,
  compareCursor,
  computeSnapshotChecksumForSnapshot,
  extractTripIdFromScopeId,
  isNonZeroBareV1Cursor,
  isValidBareCursor,
  isValidCursor,
  parseCursorTuple,
  SyncChecksumError,
  tripScopeId,
  ZERO_CURSOR,
  ZERO_CURSOR_V2,
} from "./cursor";
import {
  computeTransitOptionDoorToDoorMinutes,
  computeTransitOptionGroupMinor,
  deriveCommittedFinalizedPlanProjection,
  evaluateOfflineCandidateRouteStructureChange,
  evaluateOfflineTripPlanStructureChange,
  type OfflineCandidateStructureResult,
  type OfflineFinalizedPlanProjection,
  type OfflineTripPlanStructureResult,
  projectOfflineFinalizedBudgetWire,
  projectOfflineFinalizedPlanWire,
} from "./offlineStructure";

export const LOCAL_ACCOUNT_SCHEMA_VERSION = 2;
export const DEFAULT_CURRENCY_REGISTRY_VERSION = "iso4217-subset/v1";

export const ALL_SYNC_COMMAND_TYPES = [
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
] as const;

export type SyncBadge = "Pending sync" | "Synced" | "Conflict" | "Sync failed";
export type SyncCommandType = (typeof ALL_SYNC_COMMAND_TYPES)[number];
export type PendingOpStatus = "PENDING" | "CONFLICT" | "FAILED_TERMINAL";
export type ConflictResolutionStatus = "OPEN" | "RESOLVED" | "DISCARDED";
export type ConflictKind = "VERSION_CONFLICT" | "REPREVIEW_REQUIRED";
export type SyncAuthState =
  | "AUTHENTICATED"
  | "REAUTH_REQUIRED"
  | "LOCKED_REAUTH_REQUIRED"
  | "OFFLINE";
export type SyncProtocolState = "OK" | "UPGRADE_REQUIRED";

const TRIP_FIFO_BARRIER_COMMANDS: ReadonlySet<SyncCommandType> = new Set<SyncCommandType>([
  "trip.create",
  "trip.delete",
  "trip.finalize_route",
  "trip.start_known_route",
  "trip.return_to_exploring",
  "plan.structure.apply",
  "plan.dates.materialize",
  "plan.transit.select_option",
  "plan.boundary_transit.set",
]);

const STRUCTURAL_HASH_BOUND_COMMANDS: ReadonlySet<SyncCommandType> = new Set<SyncCommandType>([
  "route.structure.apply",
  "plan.structure.apply",
  "plan.dates.materialize",
]);

const EXPLORING_ONLY_COMMANDS: ReadonlySet<SyncCommandType> = new Set<SyncCommandType>([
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
]);

export class TripStateGuardError extends Error {
  readonly code = "TRIP_NOT_IN_EXPLORING_STATE" as const;
  readonly tripId: string | null;
  readonly effectiveStatus: TripState | "DELETED" | "UNKNOWN";
  readonly commandType: SyncCommandType;

  constructor(params: {
    readonly tripId: string | null;
    readonly effectiveStatus: TripState | "DELETED" | "UNKNOWN";
    readonly commandType: SyncCommandType;
  }) {
    super(
      `Cannot queue ${params.commandType} while trip is in ${params.effectiveStatus} state; return to Exploring first.`
    );
    this.name = "TripStateGuardError";
    this.tripId = params.tripId;
    this.effectiveStatus = params.effectiveStatus;
    this.commandType = params.commandType;
  }
}

const COMMAND_TYPE_CHECK_SQL = ALL_SYNC_COMMAND_TYPES.map((c) => `'${c}'`).join(", ");
const ENTITY_TYPE_CHECK_SQL =
  "'trip', 'candidate_route', 'trip_plan', 'trip_budget', 'place', 'wishlist_item'";

export interface LocalAccountProfile {
  readonly accountId: string;
  readonly displayName: string;
  readonly preferredLocale: string;
  readonly preferredCurrency: string;
  readonly homeTimezone: string;
  readonly sessionEpoch: number;
  readonly currentSessionId: string;
  readonly version: number;
  readonly updatedAt: string;
}

export interface VisibleTripView {
  readonly id: string;
  readonly scopeId: string;
  readonly mode: "SOLO";
  readonly status: TripResponseDto["status"];
  readonly title: string;
  readonly destinationSummary: string;
  readonly notes: string;
  readonly baseCurrency: string;
  readonly currencyRegistryVersion: string;
  readonly expectedTravelers: number;
  readonly startTimezone: string | null;
  readonly endTimezone: string | null;
  readonly startAtUtc: string | null;
  readonly endAtUtc: string | null;
  readonly version: number;
  readonly createdAt: string;
  readonly updatedAt: string;
  readonly syncBadge: SyncBadge;
  readonly hasConflict: boolean;
  readonly hasTerminalFailure: boolean;
  readonly pendingCount: number;
}

export interface VisibleEntityOverlay<T = Record<string, unknown>> {
  readonly id: string;
  readonly scopeId: string | null;
  readonly entityType: SyncEntityType;
  readonly version: number;
  readonly data: T;
  readonly hasOptimisticStructuralOverlay: boolean;
  readonly syncBadge: SyncBadge;
  readonly hasConflict: boolean;
  readonly hasTerminalFailure: boolean;
  readonly pendingCount: number;
}

export interface PendingOperationRecord {
  readonly seq: number;
  readonly operationId: string;
  readonly entityType: SyncEntityType;
  readonly entityId: string;
  readonly scopeId: string;
  readonly commandType: SyncCommandType;
  readonly syncProtocolVersion: number;
  readonly baseVersion: number | null;
  readonly payloadJson: string;
  readonly clientCreatedAt: string;
  readonly status: PendingOpStatus;
  readonly errorCode: string | null;
  readonly errorDetail: string | null;
  readonly retryCount: number;
}

export interface SyncConflictRecord {
  readonly id: number;
  readonly operationId: string;
  readonly conflictKind: ConflictKind;
  readonly entityType: SyncEntityType;
  readonly entityId: string;
  readonly scopeId: string;
  readonly localDraft: SyncCommandPayloadDto;
  readonly rawLocalDraft: Readonly<Record<string, unknown>>;
  readonly serverSnapshot: TripResponseDto | null;
  readonly rawServerSnapshot: Readonly<Record<string, unknown>> | null;
  readonly serverBundle: ServerBundleDto | null;
  readonly impactPreview: Readonly<Record<string, unknown>> | null;
  readonly ruleSetVersion: string | null;
  readonly blockingReasons: readonly string[];
  readonly serverVersion: number | null;
  readonly resolutionStatus: ConflictResolutionStatus;
  readonly createdAt: string;
}

export interface StructurePreimageRecord {
  readonly operationId: string;
  readonly entityType: "candidate_route" | "trip_plan";
  readonly entityId: string;
  readonly scopeId: string;
  readonly baseRevision: number;
  readonly ruleSetVersion: string;
  readonly previewInputHash: string;
  readonly preImage: Readonly<Record<string, unknown>>;
  readonly optimisticImage: Readonly<Record<string, unknown>>;
  readonly createdAt: string;
}

export interface EntitlementScopeRecord {
  readonly scope_id: string;
  readonly scope_version: number;
  readonly key_epoch: number;
  readonly status: "ACTIVE" | "REVOKED";
  readonly key_locked: number;
  readonly updated_at: string;
}

export interface SyncBackoffState {
  readonly consecutiveFailures: number;
  readonly nextRetryAtMs: number | null;
}

export interface SyncProtocolMetadata {
  readonly syncedProtocolVersion: number;
  readonly protocolUpgradeResyncRequired: boolean;
  readonly cursor: string;
  readonly controlCursor: string;
}

const R1_1_CACHE_AND_PREIMAGE_DDL = `
CREATE TABLE IF NOT EXISTS server_candidate_routes (
  id TEXT PRIMARY KEY NOT NULL,
  trip_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  is_anchor INTEGER NOT NULL DEFAULT 0 CHECK (is_anchor IN (0, 1)),
  version INTEGER NOT NULL CHECK (version >= 1),
  deleted_at TEXT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_server_candidate_routes_trip
  ON server_candidate_routes (trip_id, id);

CREATE TABLE IF NOT EXISTS staging_snapshot_candidate_routes (
  id TEXT PRIMARY KEY NOT NULL,
  trip_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  is_anchor INTEGER NOT NULL DEFAULT 0 CHECK (is_anchor IN (0, 1)),
  version INTEGER NOT NULL CHECK (version >= 1),
  deleted_at TEXT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS server_trip_plans (
  id TEXT PRIMARY KEY NOT NULL,
  trip_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  plan_revision INTEGER NOT NULL CHECK (plan_revision >= 1),
  rule_set_version TEXT NOT NULL DEFAULT 'route-rules/v1',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_server_trip_plans_trip
  ON server_trip_plans (trip_id);

CREATE TABLE IF NOT EXISTS staging_snapshot_trip_plans (
  id TEXT PRIMARY KEY NOT NULL,
  trip_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  plan_revision INTEGER NOT NULL CHECK (plan_revision >= 1),
  rule_set_version TEXT NOT NULL DEFAULT 'route-rules/v1',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS server_trip_budgets (
  id TEXT PRIMARY KEY NOT NULL,
  trip_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  initial_target_budget_status TEXT NOT NULL DEFAULT 'UNSET',
  forecast_revision INTEGER NOT NULL DEFAULT 1,
  version INTEGER NOT NULL CHECK (version >= 1),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_server_trip_budgets_trip
  ON server_trip_budgets (trip_id);

CREATE TABLE IF NOT EXISTS staging_snapshot_trip_budgets (
  id TEXT PRIMARY KEY NOT NULL,
  trip_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  initial_target_budget_status TEXT NOT NULL DEFAULT 'UNSET',
  forecast_revision INTEGER NOT NULL DEFAULT 1,
  version INTEGER NOT NULL CHECK (version >= 1),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS server_places (
  id TEXT PRIMARY KEY NOT NULL,
  display_name TEXT NOT NULL DEFAULT '',
  normalized_name TEXT NOT NULL DEFAULT '',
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
);

CREATE INDEX IF NOT EXISTS idx_server_places_city_key
  ON server_places (city_key, id);

CREATE TABLE IF NOT EXISTS staging_snapshot_places (
  id TEXT PRIMARY KEY NOT NULL,
  display_name TEXT NOT NULL DEFAULT '',
  normalized_name TEXT NOT NULL DEFAULT '',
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
);

CREATE TABLE IF NOT EXISTS server_wishlist_items (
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
);

CREATE INDEX IF NOT EXISTS idx_server_wishlist_trip_city
  ON server_wishlist_items (trip_id, city_key, id);

CREATE TABLE IF NOT EXISTS staging_snapshot_wishlist_items (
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
);

CREATE TABLE IF NOT EXISTS local_structure_preimages (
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
);

CREATE INDEX IF NOT EXISTS idx_local_preimages_entity
  ON local_structure_preimages (entity_type, entity_id);

CREATE TABLE IF NOT EXISTS reconciled_pull_origins (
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
);

CREATE INDEX IF NOT EXISTS idx_reconciled_pull_origins_scope
  ON reconciled_pull_origins (scope_id);
`;

const RECONCILED_PULL_ORIGINS_DDL = `
CREATE TABLE IF NOT EXISTS reconciled_pull_origins (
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
);

CREATE INDEX IF NOT EXISTS idx_reconciled_pull_origins_scope
  ON reconciled_pull_origins (scope_id);
`;

const LOCAL_SYNC_SCHEMA_V2_DDL = `
CREATE TABLE IF NOT EXISTS account_profile (
  account_id TEXT PRIMARY KEY NOT NULL,
  display_name TEXT NOT NULL,
  preferred_locale TEXT NOT NULL,
  preferred_currency TEXT NOT NULL,
  home_timezone TEXT NOT NULL,
  session_epoch INTEGER NOT NULL CHECK (session_epoch >= 1),
  current_session_id TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_meta (
  key TEXT PRIMARY KEY NOT NULL,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entitlement_scopes (
  scope_id TEXT PRIMARY KEY NOT NULL,
  scope_version INTEGER NOT NULL,
  key_epoch INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'REVOKED')),
  key_locked INTEGER NOT NULL DEFAULT 0 CHECK (key_locked IN (0, 1)),
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS server_trips (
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
);

CREATE TABLE IF NOT EXISTS staging_snapshot_trips (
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
);

CREATE TABLE IF NOT EXISTS pending_operations (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL UNIQUE,
  entity_type TEXT NOT NULL DEFAULT 'trip' CHECK (entity_type IN (${ENTITY_TYPE_CHECK_SQL})),
  entity_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  command_type TEXT NOT NULL CHECK (command_type IN (${COMMAND_TYPE_CHECK_SQL})),
  sync_protocol_version INTEGER NOT NULL DEFAULT 1 CHECK (sync_protocol_version IN (1, 2)),
  base_version INTEGER NULL,
  payload_json TEXT NOT NULL,
  client_created_at TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFLICT', 'FAILED_TERMINAL')),
  error_code TEXT NULL,
  error_detail TEXT NULL,
  retry_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_pending_ops_entity_seq
  ON pending_operations (entity_type, entity_id, seq);

CREATE INDEX IF NOT EXISTS idx_pending_ops_scope_seq
  ON pending_operations (scope_id, seq);

CREATE TABLE IF NOT EXISTS sync_conflicts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL UNIQUE,
  conflict_kind TEXT NOT NULL DEFAULT 'VERSION_CONFLICT' CHECK (conflict_kind IN ('VERSION_CONFLICT', 'REPREVIEW_REQUIRED')),
  entity_type TEXT NOT NULL DEFAULT 'trip' CHECK (entity_type IN (${ENTITY_TYPE_CHECK_SQL})),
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
);

${R1_1_CACHE_AND_PREIMAGE_DDL}
`;

const MIGRATE_V1_TO_V2_DDL = `
CREATE TABLE pending_operations_v2 (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL UNIQUE,
  entity_type TEXT NOT NULL DEFAULT 'trip' CHECK (entity_type IN (${ENTITY_TYPE_CHECK_SQL})),
  entity_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  command_type TEXT NOT NULL CHECK (command_type IN (${COMMAND_TYPE_CHECK_SQL})),
  sync_protocol_version INTEGER NOT NULL DEFAULT 1 CHECK (sync_protocol_version IN (1, 2)),
  base_version INTEGER NULL,
  payload_json TEXT NOT NULL,
  client_created_at TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFLICT', 'FAILED_TERMINAL')),
  error_code TEXT NULL,
  error_detail TEXT NULL,
  retry_count INTEGER NOT NULL DEFAULT 0
);

INSERT INTO pending_operations_v2 (
  seq, operation_id, entity_type, entity_id, scope_id, command_type,
  sync_protocol_version, base_version, payload_json, client_created_at,
  status, error_code, error_detail, retry_count
)
SELECT
  seq, operation_id, 'trip', entity_id, scope_id, command_type,
  1, base_version, payload_json, client_created_at,
  status, error_code, error_detail, retry_count
FROM pending_operations;

DROP TABLE pending_operations;
ALTER TABLE pending_operations_v2 RENAME TO pending_operations;

CREATE INDEX IF NOT EXISTS idx_pending_ops_entity_seq
  ON pending_operations (entity_type, entity_id, seq);

CREATE INDEX IF NOT EXISTS idx_pending_ops_scope_seq
  ON pending_operations (scope_id, seq);

CREATE TABLE sync_conflicts_v2 (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL UNIQUE,
  conflict_kind TEXT NOT NULL DEFAULT 'VERSION_CONFLICT' CHECK (conflict_kind IN ('VERSION_CONFLICT', 'REPREVIEW_REQUIRED')),
  entity_type TEXT NOT NULL DEFAULT 'trip' CHECK (entity_type IN (${ENTITY_TYPE_CHECK_SQL})),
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
);

INSERT INTO sync_conflicts_v2 (
  id, operation_id, conflict_kind, entity_type, entity_id, scope_id,
  local_draft_json, server_snapshot_json, server_bundle_json, impact_preview_json,
  rule_set_version, blocking_reasons_json, server_version, resolution_status, created_at
)
SELECT
  id, operation_id, 'VERSION_CONFLICT', 'trip', entity_id, scope_id,
  local_draft_json, server_snapshot_json, NULL, NULL,
  NULL, NULL, server_version, resolution_status, created_at
FROM sync_conflicts;

DROP TABLE sync_conflicts;
ALTER TABLE sync_conflicts_v2 RENAME TO sync_conflicts;

${R1_1_CACHE_AND_PREIMAGE_DDL}
`;

function splitSqlStatements(script: string): string[] {
  return script
    .split(";")
    .map((stmt) => stmt.trim())
    .filter((stmt) => stmt.length > 0);
}

const LOCAL_SYNC_SCHEMA_V2_STATEMENTS = splitSqlStatements(LOCAL_SYNC_SCHEMA_V2_DDL);
const MIGRATE_V1_TO_V2_STATEMENTS = splitSqlStatements(MIGRATE_V1_TO_V2_DDL);
const RECONCILED_PULL_ORIGINS_STATEMENTS = splitSqlStatements(RECONCILED_PULL_ORIGINS_DDL);

interface RawPendingRow {
  readonly seq: number;
  readonly operation_id: string;
  readonly entity_type: SyncEntityType;
  readonly entity_id: string;
  readonly scope_id: string;
  readonly command_type: SyncCommandType;
  readonly sync_protocol_version: number;
  readonly base_version: number | null;
  readonly payload_json: string;
  readonly client_created_at: string;
  readonly status: PendingOpStatus;
  readonly error_code: string | null;
  readonly error_detail: string | null;
  readonly retry_count: number;
}

interface RawReconciledPullOriginRow {
  readonly operation_id: string;
  readonly seq: number;
  readonly entity_type: SyncEntityType;
  readonly entity_id: string;
  readonly scope_id: string;
  readonly command_type: SyncCommandType;
  readonly sync_protocol_version: number;
  readonly base_version: number | null;
  readonly payload_json: string;
  readonly client_created_at: string;
  readonly commit_xid: string;
  readonly reconciled_targets_json: string;
  readonly reconciled_at: string;
}

const RECONCILED_ORIGIN_SELECT_COLUMNS =
  "operation_id, seq, entity_type, entity_id, scope_id, command_type, " +
  "sync_protocol_version, base_version, payload_json, client_created_at, " +
  "commit_xid, reconciled_targets_json, reconciled_at";

interface RawConflictRow {
  readonly id: number;
  readonly operation_id: string;
  readonly conflict_kind: ConflictKind;
  readonly entity_type: SyncEntityType;
  readonly entity_id: string;
  readonly scope_id: string;
  readonly local_draft_json: string;
  readonly server_snapshot_json: string | null;
  readonly server_bundle_json: string | null;
  readonly impact_preview_json: string | null;
  readonly rule_set_version: string | null;
  readonly blocking_reasons_json: string | null;
  readonly server_version: number | null;
  readonly resolution_status: ConflictResolutionStatus;
  readonly created_at: string;
}

interface RawServerTripRow {
  readonly id: string;
  readonly scope_id: string;
  readonly mode: "SOLO";
  readonly status: TripResponseDto["status"];
  readonly title: string;
  readonly destination_summary: string;
  readonly notes: string;
  readonly base_currency: string;
  readonly currency_registry_version: string;
  readonly expected_travelers: number;
  readonly start_timezone: string | null;
  readonly end_timezone: string | null;
  readonly start_at_utc: string | null;
  readonly end_at_utc: string | null;
  readonly version: number;
  readonly deleted_at: string | null;
  readonly created_at: string;
  readonly updated_at: string;
}

interface RawAccountProfileRow {
  readonly account_id: string;
  readonly display_name: string;
  readonly preferred_locale: string;
  readonly preferred_currency: string;
  readonly home_timezone: string;
  readonly session_epoch: number;
  readonly current_session_id: string;
  readonly version: number;
  readonly updated_at: string;
}

interface RawPreimageRow {
  readonly operation_id: string;
  readonly entity_type: "candidate_route" | "trip_plan";
  readonly entity_id: string;
  readonly scope_id: string;
  readonly base_revision: number;
  readonly rule_set_version: string;
  readonly preview_input_hash: string;
  readonly pre_image_json: string;
  readonly optimistic_image_json: string;
  readonly created_at: string;
}

interface RawPayloadCacheRow {
  readonly id: string;
  readonly scope_id?: string;
  readonly version: number;
  readonly deleted_at?: string | null;
  readonly payload_json: string;
}

const PENDING_SELECT_COLUMNS =
  "seq, operation_id, entity_type, entity_id, scope_id, command_type, sync_protocol_version, " +
  "base_version, payload_json, client_created_at, status, error_code, error_detail, retry_count";

const CONFLICT_SELECT_COLUMNS =
  "id, operation_id, conflict_kind, entity_type, entity_id, scope_id, local_draft_json, " +
  "server_snapshot_json, server_bundle_json, impact_preview_json, rule_set_version, " +
  "blocking_reasons_json, server_version, resolution_status, created_at";

const SNAPSHOT_AWAITING_REPLAY_XID = "SNAPSHOT_AWAITING_REPLAY";

function isTargetReconciledForOp(
  reconciledTargetsByOpId: ReadonlyMap<string, ReadonlySet<string>>,
  operationId: string,
  targetKey: string
): boolean {
  const targets = reconciledTargetsByOpId.get(operationId);
  return Boolean(targets && (targets.has(targetKey) || targets.has("*")));
}

function parseJsonRecord(raw: string | null): Record<string, unknown> | null {
  if (!raw) {
    return null;
  }
  const parsed: unknown = JSON.parse(raw);
  if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
    return parsed as Record<string, unknown>;
  }
  return null;
}

function parseJsonStringArray(raw: string | null): string[] {
  if (!raw) {
    return [];
  }
  const parsed: unknown = JSON.parse(raw);
  return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : [];
}

function mapPendingRow(row: RawPendingRow): PendingOperationRecord {
  return {
    seq: row.seq,
    operationId: row.operation_id,
    entityType: row.entity_type,
    entityId: row.entity_id,
    scopeId: row.scope_id,
    commandType: row.command_type,
    syncProtocolVersion: row.sync_protocol_version,
    baseVersion: row.base_version,
    payloadJson: row.payload_json,
    clientCreatedAt: row.client_created_at,
    status: row.status,
    errorCode: row.error_code,
    errorDetail: row.error_detail,
    retryCount: row.retry_count,
  };
}

function mapConflictRow(row: RawConflictRow): SyncConflictRecord {
  const rawLocalDraft = parseJsonRecord(row.local_draft_json) ?? {};
  const rawServerSnapshot = parseJsonRecord(row.server_snapshot_json);
  const serverBundle = parseJsonRecord(row.server_bundle_json) as ServerBundleDto | null;
  const impactPreview = parseJsonRecord(row.impact_preview_json);
  const blockingReasons = parseJsonStringArray(row.blocking_reasons_json);

  return {
    id: row.id,
    operationId: row.operation_id,
    conflictKind: row.conflict_kind,
    entityType: row.entity_type,
    entityId: row.entity_id,
    scopeId: row.scope_id,
    localDraft: rawLocalDraft as SyncCommandPayloadDto,
    rawLocalDraft,
    serverSnapshot: isTripPayload(rawServerSnapshot) ? rawServerSnapshot : null,
    rawServerSnapshot,
    serverBundle,
    impactPreview,
    ruleSetVersion: row.rule_set_version,
    blockingReasons,
    serverVersion: row.server_version,
    resolutionStatus: row.resolution_status,
    createdAt: row.created_at,
  };
}

function mapPreimageRow(row: RawPreimageRow): StructurePreimageRecord {
  return {
    operationId: row.operation_id,
    entityType: row.entity_type,
    entityId: row.entity_id,
    scopeId: row.scope_id,
    baseRevision: row.base_revision,
    ruleSetVersion: row.rule_set_version,
    previewInputHash: row.preview_input_hash,
    preImage: parseJsonRecord(row.pre_image_json) ?? {},
    optimisticImage: parseJsonRecord(row.optimistic_image_json) ?? {},
    createdAt: row.created_at,
  };
}

function normalizeServerTrip(dto: TripResponseDto): RawServerTripRow {
  return {
    id: dto.id,
    scope_id: dto.scope_id,
    mode: "SOLO",
    status: dto.status,
    title: dto.title,
    destination_summary: dto.destination_summary,
    notes: dto.notes ?? "",
    base_currency: dto.base_currency,
    currency_registry_version: dto.currency_registry_version ?? DEFAULT_CURRENCY_REGISTRY_VERSION,
    expected_travelers: dto.expected_travelers,
    start_timezone: dto.start_timezone ?? null,
    end_timezone: dto.end_timezone ?? null,
    start_at_utc: dto.start_at_utc ?? null,
    end_at_utc: dto.end_at_utc ?? null,
    version: dto.version,
    deleted_at: dto.deleted_at ?? null,
    created_at: dto.created_at,
    updated_at: dto.updated_at,
  };
}

function coerceChangePayloadToTrip(ch: SyncChangeResponseDto): RawServerTripRow {
  const p = ch.payload as Record<string, unknown>;
  const nowIso = ch.occurred_at;
  return {
    id: typeof p.id === "string" ? p.id : ch.entity_id,
    scope_id: typeof p.scope_id === "string" ? p.scope_id : ch.scope_id,
    mode: "SOLO",
    status:
      typeof p.status === "string" ? (p.status as TripResponseDto["status"]) : "EXPLORING",
    title: typeof p.title === "string" ? p.title : "",
    destination_summary: typeof p.destination_summary === "string" ? p.destination_summary : "",
    notes: typeof p.notes === "string" ? p.notes : "",
    base_currency: typeof p.base_currency === "string" ? p.base_currency : "USD",
    currency_registry_version:
      typeof p.currency_registry_version === "string"
        ? p.currency_registry_version
        : DEFAULT_CURRENCY_REGISTRY_VERSION,
    expected_travelers: typeof p.expected_travelers === "number" ? p.expected_travelers : 1,
    start_timezone: typeof p.start_timezone === "string" ? p.start_timezone : null,
    end_timezone: typeof p.end_timezone === "string" ? p.end_timezone : null,
    start_at_utc: typeof p.start_at_utc === "string" ? p.start_at_utc : null,
    end_at_utc: typeof p.end_at_utc === "string" ? p.end_at_utc : null,
    version: typeof p.version === "number" ? p.version : ch.entity_version,
    deleted_at: typeof p.deleted_at === "string" ? p.deleted_at : null,
    created_at: typeof p.created_at === "string" ? p.created_at : nowIso,
    updated_at: typeof p.updated_at === "string" ? p.updated_at : nowIso,
  };
}

function readEntityVersionFromSnapshot(
  entityType: SyncEntityType,
  snapshot: Readonly<Record<string, unknown>>
): number | null {
  if (entityType === "trip_plan") {
    if (typeof snapshot.plan_revision === "number" && Number.isInteger(snapshot.plan_revision)) {
      return snapshot.plan_revision;
    }
  }
  if (typeof snapshot.version === "number" && Number.isInteger(snapshot.version)) {
    return snapshot.version;
  }
  if (
    entityType === "candidate_route" &&
    typeof snapshot.route_revision === "number" &&
    Number.isInteger(snapshot.route_revision)
  ) {
    return snapshot.route_revision;
  }
  return null;
}

function incrementPlanRevision(wire: Readonly<Record<string, unknown>>): {
  readonly plan_revision: number;
  readonly plan_revision_id: string;
} {
  const currentRev = readEntityVersionFromSnapshot("trip_plan", wire) ?? 1;
  const nextRev = currentRev + 1;
  const planId =
    typeof wire.id === "string" && wire.id.length > 0
      ? wire.id
      : typeof wire.plan_id === "string" && wire.plan_id.length > 0
        ? wire.plan_id
        : "plan";
  return {
    plan_revision: nextRev,
    plan_revision_id: `${planId}-rev-${nextRev}`,
  };
}

function incrementCandidateRouteRevision(wire: Readonly<Record<string, unknown>>): {
  readonly version: number;
  readonly route_revision: number;
} {
  const currentVer = readEntityVersionFromSnapshot("candidate_route", wire) ?? 1;
  const nextVer = currentVer + 1;
  return {
    version: nextVer,
    route_revision: nextVer,
  };
}

function normalizeOptionalMinorString(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === "number" && Number.isFinite(value)) {
    return String(Math.trunc(value));
  }
  if (typeof value === "string" && value.trim().length > 0) {
    return value.trim();
  }
  return null;
}

function normalizeOptionalIntValue(value: unknown): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === "number" && Number.isFinite(value)) {
    return Math.trunc(value);
  }
  if (typeof value === "string" && /^-?\d+$/.test(value.trim())) {
    return Number.parseInt(value.trim(), 10);
  }
  return null;
}

function normalizeParticipantIdsTuple(value: unknown): readonly string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.map((entry) => String(entry));
}

function normalizeTransitOptionForComparison(
  raw: Readonly<Record<string, unknown>>
): Record<string, unknown> {
  const rawSegments = Array.isArray(raw.segments) ? raw.segments : [];
  const segments = rawSegments.map((segRaw) => {
    const seg = (segRaw && typeof segRaw === "object" ? segRaw : {}) as Record<string, unknown>;
    const rawWaypoints = Array.isArray(seg.waypoints) ? seg.waypoints : [];
    const waypoints = rawWaypoints.map((wpRaw) => {
      const wp = (wpRaw && typeof wpRaw === "object" ? wpRaw : {}) as Record<string, unknown>;
      return {
        waypoint_id: String(wp.waypoint_id ?? ""),
        city_code: String(wp.city_code ?? ""),
        country_code: String(wp.country_code ?? ""),
        layover_minutes: normalizeOptionalIntValue(wp.layover_minutes) ?? 0,
        transit_hotel_night: Boolean(wp.transit_hotel_night),
      };
    });
    return {
      segment_id: String(seg.segment_id ?? ""),
      origin_code: String(seg.origin_code ?? ""),
      destination_code: String(seg.destination_code ?? ""),
      mode: String(seg.mode ?? ""),
      duration_minutes: normalizeOptionalIntValue(seg.duration_minutes) ?? 0,
      waypoints,
    };
  });
  return {
    option_id: String(raw.option_id ?? ""),
    label: String(raw.label ?? ""),
    mode: String(raw.mode ?? ""),
    segments,
    door_to_door_buffer_minutes: normalizeOptionalIntValue(raw.door_to_door_buffer_minutes) ?? 0,
    overnight_kind: typeof raw.overnight_kind === "string" ? raw.overnight_kind : "NONE",
    overnight_nights: normalizeOptionalIntValue(raw.overnight_nights) ?? 0,
    included_in_main_ticket: Boolean(raw.included_in_main_ticket),
    estimated_minor: normalizeOptionalMinorString(raw.estimated_minor),
    pricing_basis: typeof raw.pricing_basis === "string" ? raw.pricing_basis : "PER_PERSON",
    vehicle_capacity: normalizeOptionalIntValue(raw.vehicle_capacity),
    participant_ids: normalizeParticipantIdsTuple(raw.participant_ids),
  };
}

function findTransitOptionById(
  options: readonly unknown[],
  optionId: string | null
): Record<string, unknown> | undefined {
  if (optionId === null) {
    return undefined;
  }
  return options.find((o) => {
    const rec = (o && typeof o === "object" ? o : {}) as Record<string, unknown>;
    return rec.option_id === optionId;
  }) as Record<string, unknown> | undefined;
}

function transitOptionPricingChanged(
  prevOpt: Readonly<Record<string, unknown>> | undefined,
  nextOpt: Readonly<Record<string, unknown>>
): boolean {
  if (!prevOpt) {
    return true;
  }
  if (String(prevOpt.option_id ?? "") !== String(nextOpt.option_id ?? "")) {
    return true;
  }
  if (
    normalizeOptionalMinorString(prevOpt.estimated_minor) !==
    normalizeOptionalMinorString(nextOpt.estimated_minor)
  ) {
    return true;
  }
  const prevBasis = typeof prevOpt.pricing_basis === "string" ? prevOpt.pricing_basis : "PER_PERSON";
  const nextBasis = typeof nextOpt.pricing_basis === "string" ? nextOpt.pricing_basis : "PER_PERSON";
  if (prevBasis !== nextBasis) {
    return true;
  }
  const prevParticipants = normalizeParticipantIdsTuple(prevOpt.participant_ids);
  const nextParticipants = normalizeParticipantIdsTuple(nextOpt.participant_ids);
  if (
    prevParticipants.length !== nextParticipants.length ||
    prevParticipants.some((val, idx) => val !== nextParticipants[idx])
  ) {
    return true;
  }
  if (
    normalizeOptionalIntValue(prevOpt.vehicle_capacity) !==
    normalizeOptionalIntValue(nextOpt.vehicle_capacity)
  ) {
    return true;
  }
  if (Boolean(prevOpt.included_in_main_ticket) !== Boolean(nextOpt.included_in_main_ticket)) {
    return true;
  }
  return false;
}

function transitOptionsEqual(
  prevOpt: Readonly<Record<string, unknown>> | undefined,
  nextOpt: Readonly<Record<string, unknown>>
): boolean {
  if (!prevOpt) {
    return false;
  }
  return (
    canonicalizeJson(normalizeTransitOptionForComparison(prevOpt)) ===
    canonicalizeJson(normalizeTransitOptionForComparison(nextOpt))
  );
}

function parseBoundaryPointFromWire(raw: unknown): BoundaryPointDto | null {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const rec = raw as Record<string, unknown>;
  const code = typeof rec.location_code === "string" ? rec.location_code.trim().toUpperCase() : "";
  const country = typeof rec.country_code === "string" ? rec.country_code.trim().toUpperCase() : "";
  const tz = typeof rec.timezone === "string" ? rec.timezone.trim() : "";
  if (!code || !country || !tz) {
    return null;
  }
  return {
    location_code: code,
    country_code: country,
    timezone: tz,
  };
}

function parseIsoCalendarDayNumber(isoDate: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!match) {
    return null;
  }
  const year = Number.parseInt(match[1]!, 10);
  const month = Number.parseInt(match[2]!, 10);
  const day = Number.parseInt(match[3]!, 10);
  const ms = Date.UTC(year, month - 1, day);
  if (!Number.isFinite(ms)) {
    return null;
  }
  return Math.floor(ms / 86_400_000);
}

function projectBoundaryTransitSetWire(
  baseData: Readonly<Record<string, unknown>>,
  payload: Readonly<Record<string, unknown>>
): Record<string, unknown> {
  const kind = payload.boundary_kind === "END" ? "END" : payload.boundary_kind === "START" ? "START" : "";
  if (!kind) {
    return {
      ...baseData,
      ...incrementPlanRevision(baseData),
    };
  }

  const hasBoundaryPoint = Object.prototype.hasOwnProperty.call(payload, "boundary_point");
  let nextStartBoundary = parseBoundaryPointFromWire(baseData.start_boundary);
  let nextEndBoundary = parseBoundaryPointFromWire(baseData.end_boundary);
  if (hasBoundaryPoint) {
    const parsedBp = parseBoundaryPointFromWire(payload.boundary_point);
    if (kind === "START") {
      nextStartBoundary = parsedBp;
    } else {
      nextEndBoundary = parsedBp;
    }
  }

  const rawLegs = Array.isArray(baseData.legs)
    ? [...baseData.legs]
        .filter((l): l is Record<string, unknown> => Boolean(l && typeof l === "object"))
        .sort((a, b) => {
          const pa = typeof a.position === "number" ? a.position : 0;
          const pb = typeof b.position === "number" ? b.position : 0;
          return pa - pb;
        })
    : [];
  const domainLegs: TripLegDto[] = rawLegs.map((l, idx) => ({
    leg_id: String(l.leg_key ?? l.leg_id ?? `leg-${idx + 1}`),
    city_code: String(l.city_code ?? ""),
    country_code: String(l.country_code ?? ""),
    timezone: String(l.timezone ?? "UTC"),
    start_day: typeof l.start_day === "number" ? l.start_day : 1,
    end_day: typeof l.end_day === "number" ? l.end_day : 1,
    nights: typeof l.nights === "number" ? l.nights : 0,
    started: Boolean(l.started),
    estimated_minor: typeof l.estimated_minor === "string" ? l.estimated_minor : null,
  }));

  const rawExistingBts = Array.isArray(baseData.boundary_transits)
    ? baseData.boundary_transits.filter(
        (bt): bt is Record<string, unknown> => Boolean(bt && typeof bt === "object")
      )
    : [];
  const existingByKind = new Map<string, Record<string, unknown>>();
  const domainExistingBts: TripBoundaryTransitDto[] = [];
  for (const bt of rawExistingBts) {
    const bKind = bt.boundary_kind === "END" ? "END" : "START";
    existingByKind.set(bKind, bt);
    domainExistingBts.push({
      boundary_transit_id: String(bt.boundary_key ?? bt.boundary_transit_id ?? ""),
      boundary_kind: bKind,
      from_location_code: String(bt.from_location_code ?? ""),
      to_location_code: String(bt.to_location_code ?? ""),
      leg_id: String(bt.leg_key ?? bt.leg_id ?? ""),
      status: bt.status === "SPECIFIED" ? "SPECIFIED" : "UNSPECIFIED",
      departure_day: typeof bt.departure_day === "number" ? bt.departure_day : null,
    });
  }

  const totalDays =
    typeof baseData.total_days === "number" && Number.isInteger(baseData.total_days)
      ? baseData.total_days
      : undefined;
  const rebuiltDomain = buildBoundaryTransitsTs(
    domainLegs,
    nextStartBoundary,
    nextEndBoundary,
    domainExistingBts,
    totalDays
  );

  const prevBt = existingByKind.get(kind);
  const targetDom = rebuiltDomain.find((bt) => bt.boundary_kind === kind) ?? null;
  const segmentChanged =
    prevBt !== undefined &&
    (targetDom === null ||
      String(prevBt.from_location_code ?? "") !== targetDom.from_location_code ||
      String(prevBt.to_location_code ?? "") !== targetDom.to_location_code ||
      String(prevBt.leg_key ?? prevBt.leg_id ?? "") !== targetDom.leg_id);

  const hasOptions = Object.prototype.hasOwnProperty.call(payload, "options");
  const hasSelected = Object.prototype.hasOwnProperty.call(payload, "selected_option_id");
  const hasStatus = Object.prototype.hasOwnProperty.call(payload, "status");
  const hasDepDay = Object.prototype.hasOwnProperty.call(payload, "departure_day");

  const nextBts = rebuiltDomain.map((bt) => {
    const existing = existingByKind.get(bt.boundary_kind);
    if (bt.boundary_kind === kind) {
      const sameSegmentPrev = segmentChanged ? undefined : existing;
      const nextOptions = hasOptions
        ? Array.isArray(payload.options)
          ? payload.options
          : []
        : Array.isArray(sameSegmentPrev?.options)
          ? sameSegmentPrev.options
          : [];
      const nextSelected = hasSelected
        ? typeof payload.selected_option_id === "string"
          ? payload.selected_option_id
          : null
        : typeof sameSegmentPrev?.selected_option_id === "string"
          ? sameSegmentPrev.selected_option_id
          : null;
      const nextStatus = hasStatus
        ? String(payload.status ?? bt.status ?? "UNSPECIFIED")
        : nextSelected !== null || nextOptions.length > 0
          ? "SPECIFIED"
          : (bt.status ?? "UNSPECIFIED");
      const nextDepDay = hasDepDay
        ? typeof payload.departure_day === "number"
          ? payload.departure_day
          : null
        : (bt.departure_day ?? null);
      return {
        boundary_key: bt.boundary_transit_id,
        boundary_kind: bt.boundary_kind,
        from_location_code: bt.from_location_code,
        to_location_code: bt.to_location_code,
        leg_key: bt.leg_id,
        status: nextStatus,
        options: nextOptions,
        selected_option_id: nextSelected,
        departure_day: nextDepDay,
      };
    }
    return {
      boundary_key: bt.boundary_transit_id,
      boundary_kind: bt.boundary_kind,
      from_location_code: bt.from_location_code,
      to_location_code: bt.to_location_code,
      leg_key: bt.leg_id,
      status: bt.status ?? "UNSPECIFIED",
      options: Array.isArray(existing?.options) ? existing.options : [],
      selected_option_id:
        typeof existing?.selected_option_id === "string" ? existing.selected_option_id : null,
      departure_day: bt.departure_day ?? null,
    };
  });

  return {
    ...baseData,
    start_boundary: nextStartBoundary,
    end_boundary: nextEndBoundary,
    boundary_transits: nextBts,
    ...incrementPlanRevision(baseData),
  };
}

function projectMaterializedPlanWire(
  baseData: Readonly<Record<string, unknown>>,
  payload: Readonly<Record<string, unknown>>
): Record<string, unknown> {
  const tripStartDate =
    typeof payload.trip_start_date === "string" ? payload.trip_start_date.trim() : null;
  const startDayNum = tripStartDate ? parseIsoCalendarDayNumber(tripStartDate) : null;
  const totalDays =
    typeof baseData.total_days === "number" && Number.isInteger(baseData.total_days)
      ? baseData.total_days
      : 1;

  const next: Record<string, unknown> = {
    ...baseData,
    time_basis: "FIXED_LOCAL",
    ...(tripStartDate ? { trip_start_date: tripStartDate } : {}),
    ...incrementPlanRevision(baseData),
  };

  if (startDayNum === null) {
    return next;
  }

  const rawMatEvents = Array.isArray(baseData.materialized_events)
    ? baseData.materialized_events.filter(
        (ev): ev is Record<string, unknown> => Boolean(ev && typeof ev === "object")
      )
    : [];
  const preservedHbs = rawMatEvents.filter(
    (ev) => ev.is_hard_booking === true && typeof ev.local_date === "string"
  );
  if (preservedHbs.length === 0) {
    return next;
  }

  const rawLegs = Array.isArray(baseData.legs)
    ? baseData.legs.filter((l): l is Record<string, unknown> => Boolean(l && typeof l === "object"))
    : [];
  const legByKey = new Map<string, Record<string, unknown>>();
  for (const leg of rawLegs) {
    const key = String(leg.leg_key ?? leg.leg_id ?? "");
    if (key) {
      legByKey.set(key, leg);
    }
  }
  const rawDts = Array.isArray(baseData.day_trips)
    ? baseData.day_trips.filter(
        (d): d is Record<string, unknown> => Boolean(d && typeof d === "object")
      )
    : [];
  const dtByKey = new Map<string, Record<string, unknown>>();
  for (const dt of rawDts) {
    const key = String(dt.day_trip_key ?? dt.day_trip_id ?? "");
    if (key) {
      dtByKey.set(key, dt);
    }
  }
  const rawScheds = Array.isArray(baseData.schedule_items)
    ? baseData.schedule_items.filter(
        (s): s is Record<string, unknown> => Boolean(s && typeof s === "object")
      )
    : [];
  const schedById = new Map<string, Record<string, unknown>>();
  for (const s of rawScheds) {
    const key = String(s.item_id ?? "");
    if (key) {
      schedById.set(key, s);
    }
  }
  const rawTransits = Array.isArray(baseData.inter_leg_transits)
    ? baseData.inter_leg_transits.filter(
        (t): t is Record<string, unknown> => Boolean(t && typeof t === "object")
      )
    : [];
  const trByKey = new Map<string, Record<string, unknown>>();
  for (const tr of rawTransits) {
    const key = String(tr.transit_key ?? tr.transit_id ?? "");
    if (key) {
      trByKey.set(key, tr);
    }
  }
  const preservedDateById = new Map<string, string>();
  for (const ev of preservedHbs) {
    if (typeof ev.item_id === "string" && typeof ev.local_date === "string") {
      preservedDateById.set(ev.item_id, ev.local_date);
    }
  }

  const validHbDays = new Map<string, number>();
  const conflictHbIds: string[] = [];

  for (const ev of preservedHbs) {
    const itemId = typeof ev.item_id === "string" ? ev.item_id : "";
    const evDayNum = parseIsoCalendarDayNumber(String(ev.local_date));
    if (!itemId || evDayNum === null) {
      continue;
    }
    const shiftedDay = evDayNum - startDayNum + 1;
    let canPlace = false;
    if (shiftedDay >= 1 && shiftedDay <= totalDays) {
      if (schedById.has(itemId)) {
        const sched = schedById.get(itemId)!;
        canPlace = true;
        const legId = typeof sched.leg_id === "string" ? sched.leg_id : null;
        if (legId !== null) {
          const ownerLeg = legByKey.get(legId);
          const sDay = typeof ownerLeg?.start_day === "number" ? ownerLeg.start_day : 0;
          const eDay = typeof ownerLeg?.end_day === "number" ? ownerLeg.end_day : -1;
          if (!ownerLeg || !(sDay <= shiftedDay && shiftedDay <= eDay)) {
            canPlace = false;
          }
        }
        const dtId = typeof sched.day_trip_id === "string" ? sched.day_trip_id : null;
        if (canPlace && dtId !== null) {
          const dtOwner = dtByKey.get(dtId);
          const baseLegKey =
            typeof dtOwner?.base_leg_key === "string"
              ? dtOwner.base_leg_key
              : typeof dtOwner?.base_leg_id === "string"
                ? dtOwner.base_leg_id
                : "";
          const baseLeg = baseLegKey ? legByKey.get(baseLegKey) : undefined;
          const dtEvDate = dtOwner
            ? preservedDateById.get(`day_trip:${String(dtOwner.day_trip_key ?? dtOwner.day_trip_id ?? "")}`)
            : undefined;
          let dtDayOk = false;
          if (dtEvDate) {
            const dtDayNum = parseIsoCalendarDayNumber(dtEvDate);
            dtDayOk = dtDayNum !== null && dtDayNum - startDayNum + 1 === shiftedDay;
          } else if (dtOwner) {
            const schedDay = typeof dtOwner.scheduled_day === "number" ? dtOwner.scheduled_day : null;
            dtDayOk = schedDay === null || schedDay === shiftedDay;
          }
          const bStart = typeof baseLeg?.start_day === "number" ? baseLeg.start_day : 0;
          const bEnd = typeof baseLeg?.end_day === "number" ? baseLeg.end_day : -1;
          if (!baseLeg || !(bStart <= shiftedDay && shiftedDay <= bEnd) || !dtDayOk) {
            canPlace = false;
          }
        }
      } else if (itemId.startsWith("transit:")) {
        const tr = trByKey.get(itemId.slice("transit:".length));
        if (tr) {
          const fromLeg = legByKey.get(String(tr.from_leg_key ?? tr.from_leg_id ?? ""));
          const toLeg = legByKey.get(String(tr.to_leg_key ?? tr.to_leg_id ?? ""));
          const overnight = typeof tr.overnight_nights === "number" ? tr.overnight_nights : 0;
          if (
            fromLeg &&
            toLeg &&
            typeof fromLeg.start_day === "number" &&
            typeof fromLeg.end_day === "number" &&
            typeof toLeg.start_day === "number" &&
            fromLeg.start_day <= shiftedDay &&
            shiftedDay <= fromLeg.end_day &&
            shiftedDay + overnight <= toLeg.start_day
          ) {
            canPlace = true;
          }
        }
      } else if (itemId.startsWith("day_trip:")) {
        const dt = dtByKey.get(itemId.slice("day_trip:".length));
        if (dt) {
          const baseLeg = legByKey.get(String(dt.base_leg_key ?? dt.base_leg_id ?? ""));
          if (
            baseLeg &&
            typeof baseLeg.start_day === "number" &&
            typeof baseLeg.end_day === "number" &&
            baseLeg.start_day <= shiftedDay &&
            shiftedDay <= baseLeg.end_day
          ) {
            canPlace = true;
          }
        }
      }
    }
    if (canPlace) {
      validHbDays.set(itemId, shiftedDay);
    } else {
      conflictHbIds.push(itemId);
    }
  }

  const conflictHbSet = new Set(conflictHbIds);
  if (conflictHbSet.size > 0 && !payload.confirm_hard_booking_needs_review) {
    return next;
  }

  const bookingDayUpdates = new Map<string, number>();
  const bookingParkedIds = new Set<string>();

  if (rawScheds.length > 0) {
    next.schedule_items = rawScheds.map((sched) => {
      const itemId = String(sched.item_id ?? "");
      const bookingId = typeof sched.booking_id === "string" ? sched.booking_id : null;
      if (validHbDays.has(itemId)) {
        const day = validHbDays.get(itemId)!;
        if (bookingId) {
          bookingDayUpdates.set(bookingId, day);
        }
        return { ...sched, status: "SCHEDULED", day_index: day };
      }
      if (conflictHbSet.has(itemId)) {
        if (bookingId) {
          bookingParkedIds.add(bookingId);
        }
        return { ...sched, status: "UNSCHEDULED", day_index: null };
      }
      return sched;
    });
  }

  if (rawTransits.length > 0) {
    next.inter_leg_transits = rawTransits.map((tr) => {
      const keyId = `transit:${String(tr.transit_key ?? tr.transit_id ?? "")}`;
      if (validHbDays.has(keyId)) {
        return { ...tr, departure_day: validHbDays.get(keyId)! };
      }
      if (conflictHbSet.has(keyId)) {
        return { ...tr, departure_day: null };
      }
      return tr;
    });
  }

  if (rawDts.length > 0) {
    next.day_trips = rawDts.map((dt) => {
      const keyId = `day_trip:${String(dt.day_trip_key ?? dt.day_trip_id ?? "")}`;
      if (validHbDays.has(keyId)) {
        return { ...dt, scheduled_day: validHbDays.get(keyId)! };
      }
      if (conflictHbSet.has(keyId)) {
        return { ...dt, scheduled_day: null };
      }
      return dt;
    });
  }

  if (Array.isArray(baseData.bookings)) {
    next.bookings = baseData.bookings.map((rawBk) => {
      if (!rawBk || typeof rawBk !== "object") {
        return rawBk;
      }
      const bk = rawBk as Record<string, unknown>;
      const bkId = String(bk.booking_id ?? "");
      if (bookingDayUpdates.has(bkId)) {
        return { ...bk, status: "ACTIVE", scheduled_day: bookingDayUpdates.get(bkId)! };
      }
      if (bookingParkedIds.has(bkId)) {
        return { ...bk, status: "NEEDS_REVIEW", scheduled_day: null };
      }
      if (bk.is_hard_booking === true && bk.target_kind === "TRANSIT") {
        const trEvId = `transit:${String(bk.target_id ?? "")}`;
        if (validHbDays.has(trEvId)) {
          return { ...bk, status: "ACTIVE", scheduled_day: validHbDays.get(trEvId)! };
        }
        if (conflictHbSet.has(trEvId)) {
          return { ...bk, status: "NEEDS_REVIEW", scheduled_day: null };
        }
      } else if (bk.is_hard_booking === true && bk.target_kind === "DAY_TRIP") {
        const dtEvId = `day_trip:${String(bk.target_id ?? "")}`;
        if (validHbDays.has(dtEvId)) {
          return { ...bk, status: "ACTIVE", scheduled_day: validHbDays.get(dtEvId)! };
        }
        if (conflictHbSet.has(dtEvId)) {
          return { ...bk, status: "NEEDS_REVIEW", scheduled_day: null };
        }
      }
      return bk;
    });
  }

  return next;
}

function defaultEntityTypeForCommand(commandType: SyncCommandType): SyncEntityType {
  if (
    commandType === "trip.create" ||
    commandType === "trip.update" ||
    commandType === "trip.delete" ||
    commandType === "trip.finalize_route" ||
    commandType === "trip.start_known_route" ||
    commandType === "trip.return_to_exploring"
  ) {
    return "trip";
  }
  if (commandType.startsWith("route.")) {
    return "candidate_route";
  }
  if (commandType.startsWith("plan.")) {
    return "trip_plan";
  }
  if (commandType.startsWith("budget.")) {
    return "trip_budget";
  }
  if (commandType.startsWith("place.")) {
    return "place";
  }
  return "wishlist_item";
}

function computeEntitySyncBadge(
  ops: readonly PendingOperationRecord[]
): {
  readonly syncBadge: SyncBadge;
  readonly hasConflict: boolean;
  readonly hasTerminalFailure: boolean;
  readonly pendingCount: number;
} {
  let hasConflict = false;
  let hasTerminalFailure = false;
  for (const op of ops) {
    if (op.status === "CONFLICT") {
      hasConflict = true;
    } else if (op.status === "FAILED_TERMINAL") {
      hasTerminalFailure = true;
    }
  }
  const syncBadge: SyncBadge = hasConflict
    ? "Conflict"
    : hasTerminalFailure
      ? "Sync failed"
      : ops.length > 0
        ? "Pending sync"
        : "Synced";
  return {
    syncBadge,
    hasConflict,
    hasTerminalFailure,
    pendingCount: ops.length,
  };
}

export class SyncStore {
  constructor(private readonly db: EncryptedSqliteAdapter) {}

  /**
   * Initializes a fresh local SQLCipher database at schema version 2, or atomically migrates an
   * existing R1.0 (`user_version == 1`) database to version 2 inside a single `BEGIN IMMEDIATE`
   * transaction without losing any pre-existing `pending_operations` or `sync_conflicts`.
   */
  async initialize(): Promise<number> {
    return this.db.withTransactionAsync(async (tx) => {
      const row = await tx.getFirstAsync<{ user_version: number }>("PRAGMA user_version");
      const currentVersion = row?.user_version ?? 0;

      if (currentVersion === LOCAL_ACCOUNT_SCHEMA_VERSION) {
        const cols = await tx.getAllAsync<{ name: string }>(
          "PRAGMA table_info(reconciled_pull_origins)"
        );
        const hasReplayColumns = cols.some((c) => c.name === "reconciled_targets_json");
        if (!hasReplayColumns) {
          await tx.runAsync("DROP TABLE IF EXISTS reconciled_pull_origins");
          for (const stmt of RECONCILED_PULL_ORIGINS_STATEMENTS) {
            await tx.runAsync(stmt);
          }
        }
        return LOCAL_ACCOUNT_SCHEMA_VERSION;
      }

      if (currentVersion > LOCAL_ACCOUNT_SCHEMA_VERSION) {
        throw new Error(
          `Unsupported local account schema version ${currentVersion}; upgrade app to open this database.`
        );
      }

      if (currentVersion === 0) {
        for (const stmt of LOCAL_SYNC_SCHEMA_V2_STATEMENTS) {
          await tx.runAsync(stmt);
        }
        await tx.runAsync(
          "INSERT OR IGNORE INTO sync_meta (key, value) VALUES ('synced_protocol_version', '2')"
        );
        await tx.runAsync(
          "INSERT OR IGNORE INTO sync_meta (key, value) VALUES ('protocol_upgrade_resync_required', '0')"
        );
        await tx.runAsync(`PRAGMA user_version = ${LOCAL_ACCOUNT_SCHEMA_VERSION}`);
        return LOCAL_ACCOUNT_SCHEMA_VERSION;
      }

      if (currentVersion === 1) {
        // Atomic non-destructive R1.0 (v1) -> R1.1 (v2) migration:
        // - Preserves all pre-existing R1.0 pending_operations with sync_protocol_version = 1
        // - Preserves all pre-existing sync_conflicts as VERSION_CONFLICT / trip
        // - Flags protocol_upgrade_resync_required = "1" so first R1.1 sync performs a consistent
        //   v2 snapshot resync instead of reusing a stale bare v1 cursor on protocol_version = 2.
        for (const stmt of MIGRATE_V1_TO_V2_STATEMENTS) {
          await tx.runAsync(stmt);
        }
        await this.setMeta("synced_protocol_version", "1", tx);
        await this.setMeta("protocol_upgrade_resync_required", "1", tx);
        await tx.runAsync(`PRAGMA user_version = ${LOCAL_ACCOUNT_SCHEMA_VERSION}`);
        return LOCAL_ACCOUNT_SCHEMA_VERSION;
      }

      throw new Error(`Unexpected local account schema version: ${currentVersion}`);
    });
  }

  async getSchemaVersion(): Promise<number> {
    const row = await this.db.getFirstAsync<{ user_version: number }>("PRAGMA user_version");
    return row?.user_version ?? 0;
  }

  async getMeta(key: string, tx: EncryptedSqliteAdapter = this.db): Promise<string | null> {
    const row = await tx.getFirstAsync<{ value: string }>(
      "SELECT value FROM sync_meta WHERE key = ?",
      key
    );
    return row?.value ?? null;
  }

  async setMeta(key: string, value: string, tx: EncryptedSqliteAdapter = this.db): Promise<void> {
    await tx.runAsync(
      "INSERT INTO sync_meta (key, value) VALUES (?, ?) " +
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
      key,
      value
    );
  }

  async deleteMeta(key: string, tx: EncryptedSqliteAdapter = this.db): Promise<void> {
    await tx.runAsync("DELETE FROM sync_meta WHERE key = ?", key);
  }

  async getCursor(tx: EncryptedSqliteAdapter = this.db): Promise<string> {
    return (await this.getMeta("cursor", tx)) ?? ZERO_CURSOR;
  }

  async getControlCursor(tx: EncryptedSqliteAdapter = this.db): Promise<string> {
    return (await this.getMeta("control_cursor", tx)) ?? ZERO_CURSOR;
  }

  async getSyncedProtocolVersion(tx: EncryptedSqliteAdapter = this.db): Promise<number> {
    const raw = await this.getMeta("synced_protocol_version", tx);
    const parsed = raw ? Number.parseInt(raw, 10) : 2;
    return Number.isInteger(parsed) && parsed >= 1 ? parsed : 2;
  }

  async isProtocolUpgradeResyncRequired(tx: EncryptedSqliteAdapter = this.db): Promise<boolean> {
    return (await this.getMeta("protocol_upgrade_resync_required", tx)) === "1";
  }

  async getSyncProtocolMetadata(): Promise<SyncProtocolMetadata> {
    const [syncedProtocolVersion, protocolUpgradeResyncRequired, cursor, controlCursor] =
      await Promise.all([
        this.getSyncedProtocolVersion(),
        this.isProtocolUpgradeResyncRequired(),
        this.getCursor(),
        this.getControlCursor(),
      ]);
    return {
      syncedProtocolVersion,
      protocolUpgradeResyncRequired,
      cursor,
      controlCursor,
    };
  }

  /**
   * Determines whether `SyncCoordinator` MUST run a consistent `v2` snapshot resync before
   * polling `GET /api/v1/sync/changes?protocol_version=2` (preventing silent R1.1 entity skips).
   */
  async requiresProtocolUpgradeResync(targetProtocolVersion: number): Promise<boolean> {
    if (targetProtocolVersion < 2) {
      return false;
    }
    const [flag, syncedVer, cursor] = await Promise.all([
      this.isProtocolUpgradeResyncRequired(),
      this.getSyncedProtocolVersion(),
      this.getCursor(),
    ]);
    return flag || syncedVer < targetProtocolVersion || isNonZeroBareV1Cursor(cursor);
  }

  async getAuthState(): Promise<SyncAuthState | null> {
    const raw = await this.getMeta("auth_state");
    if (
      raw === "AUTHENTICATED" ||
      raw === "REAUTH_REQUIRED" ||
      raw === "LOCKED_REAUTH_REQUIRED" ||
      raw === "OFFLINE"
    ) {
      return raw;
    }
    return null;
  }

  async setAuthState(state: SyncAuthState): Promise<void> {
    await this.setMeta("auth_state", state);
  }

  async getProtocolState(): Promise<SyncProtocolState> {
    const raw = await this.getMeta("protocol_state");
    return raw === "UPGRADE_REQUIRED" ? "UPGRADE_REQUIRED" : "OK";
  }

  async setProtocolState(state: SyncProtocolState): Promise<void> {
    await this.setMeta("protocol_state", state);
  }

  async getLastSyncedAt(): Promise<string | null> {
    return this.getMeta("last_synced_at");
  }

  async setLastSyncedAt(isoUtc: string): Promise<void> {
    await this.setMeta("last_synced_at", isoUtc);
  }

  async getBackoffState(): Promise<SyncBackoffState> {
    const failuresRaw = await this.getMeta("consecutive_failures");
    const nextRetryRaw = await this.getMeta("next_retry_at_ms");
    const consecutiveFailures = failuresRaw ? Math.max(0, Number.parseInt(failuresRaw, 10) || 0) : 0;
    const nextRetryAtMs =
      nextRetryRaw && /^\d+$/.test(nextRetryRaw) ? Number.parseInt(nextRetryRaw, 10) : null;
    return { consecutiveFailures, nextRetryAtMs };
  }

  async recordBackoff(params: {
    readonly consecutiveFailures: number;
    readonly nextRetryAtMs: number;
  }): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      await this.setMeta("consecutive_failures", String(Math.max(0, params.consecutiveFailures)), tx);
      await this.setMeta("next_retry_at_ms", String(Math.max(0, Math.floor(params.nextRetryAtMs))), tx);
    });
  }

  async resetBackoff(): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      await this.setMeta("consecutive_failures", "0", tx);
      await this.deleteMeta("next_retry_at_ms", tx);
    });
  }

  async saveAccountProfile(
    profile: BootstrapAccountResponseDto | AccountProfileResponseDto
  ): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      await tx.runAsync(
        "INSERT INTO account_profile " +
          "(account_id, display_name, preferred_locale, preferred_currency, home_timezone, " +
          "session_epoch, current_session_id, version, updated_at) " +
          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) " +
          "ON CONFLICT(account_id) DO UPDATE SET " +
          "display_name = excluded.display_name, " +
          "preferred_locale = excluded.preferred_locale, " +
          "preferred_currency = excluded.preferred_currency, " +
          "home_timezone = excluded.home_timezone, " +
          "session_epoch = excluded.session_epoch, " +
          "current_session_id = excluded.current_session_id, " +
          "version = excluded.version, " +
          "updated_at = excluded.updated_at",
        profile.account_id,
        profile.display_name,
        profile.preferred_locale,
        profile.preferred_currency,
        profile.home_timezone,
        profile.session_epoch,
        profile.current_session_id,
        profile.version,
        profile.updated_at
      );
    });
  }

  async getAccountProfile(): Promise<LocalAccountProfile | null> {
    const row = await this.db.getFirstAsync<RawAccountProfileRow>(
      "SELECT account_id, display_name, preferred_locale, preferred_currency, home_timezone, " +
        "session_epoch, current_session_id, version, updated_at " +
        "FROM account_profile LIMIT 1"
    );
    if (!row) {
      return null;
    }
    return {
      accountId: row.account_id,
      displayName: row.display_name,
      preferredLocale: row.preferred_locale,
      preferredCurrency: row.preferred_currency,
      homeTimezone: row.home_timezone,
      sessionEpoch: row.session_epoch,
      currentSessionId: row.current_session_id,
      version: row.version,
      updatedAt: row.updated_at,
    };
  }

  private async resolveCurrentServerVersionInTx(
    tx: EncryptedSqliteAdapter,
    entityType: SyncEntityType,
    entityId: string
  ): Promise<number | null> {
    if (entityType === "trip") {
      const r = await tx.getFirstAsync<{ version: number }>(
        "SELECT version FROM server_trips WHERE id = ?",
        entityId
      );
      return r?.version ?? null;
    }
    if (entityType === "candidate_route") {
      const r = await tx.getFirstAsync<{ version: number }>(
        "SELECT version FROM server_candidate_routes WHERE id = ?",
        entityId
      );
      return r?.version ?? null;
    }
    if (entityType === "trip_plan") {
      const r = await tx.getFirstAsync<{ plan_revision: number }>(
        "SELECT plan_revision FROM server_trip_plans WHERE id = ?",
        entityId
      );
      return r?.plan_revision ?? null;
    }
    if (entityType === "trip_budget") {
      const r = await tx.getFirstAsync<{ version: number }>(
        "SELECT version FROM server_trip_budgets WHERE id = ?",
        entityId
      );
      return r?.version ?? null;
    }
    if (entityType === "place") {
      const r = await tx.getFirstAsync<{ version: number }>(
        "SELECT version FROM server_places WHERE id = ?",
        entityId
      );
      return r?.version ?? null;
    }
    const r = await tx.getFirstAsync<{ version: number }>(
      "SELECT version FROM server_wishlist_items WHERE id = ?",
      entityId
    );
    return r?.version ?? null;
  }

  private async resolveEffectiveTripStatusInTx(
    tx: EncryptedSqliteAdapter,
    tripId: string
  ): Promise<TripState | "DELETED" | null> {
    const scopeId = tripScopeId(tripId);
    const serverTrip = await tx.getFirstAsync<{
      status: TripState;
      deleted_at: string | null;
    }>("SELECT status, deleted_at FROM server_trips WHERE id = ?", tripId);
    let status: TripState | "DELETED" | null = serverTrip
      ? serverTrip.deleted_at !== null
        ? "DELETED"
        : serverTrip.status
      : null;

    const [scopePendingRows, reconciledTargetsByOpId] = await Promise.all([
      tx.getAllAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations ` +
          "WHERE scope_id = ? OR (entity_type = 'trip' AND entity_id = ?) ORDER BY seq ASC",
        scopeId,
        tripId
      ),
      this.loadReconciledTargetsByOpIdInTx(tx, scopeId),
    ]);
    const tripTargetKey = `trip:${tripId}`;

    for (const row of scopePendingRows) {
      const op = mapPendingRow(row);
      if (op.status !== "PENDING") {
        continue;
      }
      if (isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, tripTargetKey)) {
        continue;
      }
      if (op.commandType === "trip.create" && (status === null || status === "DELETED")) {
        status = "EXPLORING";
      } else if (op.commandType === "trip.delete") {
        status = "DELETED";
      } else if (
        op.commandType === "trip.finalize_route" ||
        op.commandType === "trip.start_known_route"
      ) {
        status = "PLANNING";
      } else if (op.commandType === "trip.return_to_exploring") {
        status = "EXPLORING";
      }
    }

    return status;
  }

  private async assertTripExploringInTx(
    tx: EncryptedSqliteAdapter,
    tripId: string | null,
    commandType: SyncCommandType
  ): Promise<void> {
    if (!tripId) {
      throw new TripStateGuardError({
        tripId: null,
        effectiveStatus: "UNKNOWN",
        commandType,
      });
    }
    const effectiveStatus = await this.resolveEffectiveTripStatusInTx(tx, tripId);
    if (effectiveStatus !== "EXPLORING") {
      throw new TripStateGuardError({
        tripId,
        effectiveStatus: effectiveStatus ?? "UNKNOWN",
        commandType,
      });
    }
  }

  private async resolveTripIdForCommandInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly entityType: SyncEntityType;
      readonly entityId: string;
      readonly scopeId: string;
      readonly payload: Record<string, unknown>;
    }
  ): Promise<string | null> {
    const fromScope = extractTripIdFromScopeId(params.scopeId);
    if (fromScope) {
      return fromScope;
    }
    if (typeof params.payload.trip_id === "string" && params.payload.trip_id.trim().length > 0) {
      return params.payload.trip_id.trim();
    }
    if (params.entityType === "trip") {
      return params.entityId;
    }
    if (params.entityType === "candidate_route") {
      const serverRoute = await tx.getFirstAsync<{ trip_id: string }>(
        "SELECT trip_id FROM server_candidate_routes WHERE id = ?",
        params.entityId
      );
      if (serverRoute?.trip_id) {
        return serverRoute.trip_id;
      }
      const createOp = await tx.getFirstAsync<{ scope_id: string; payload_json: string }>(
        "SELECT scope_id, payload_json FROM pending_operations " +
          "WHERE entity_type = 'candidate_route' AND entity_id = ? AND command_type = 'route.create' " +
          "ORDER BY seq DESC LIMIT 1",
        params.entityId
      );
      if (createOp) {
        const p = parseJsonRecord(createOp.payload_json);
        if (typeof p?.trip_id === "string" && p.trip_id.trim().length > 0) {
          return p.trip_id.trim();
        }
        return extractTripIdFromScopeId(createOp.scope_id);
      }
    }
    return null;
  }

  /**
   * Generic local-first command queue helper for any R1.0 or R1.1 sync command.
   * Writes `sync_protocol_version = 2` by default (while preserving `1` on migrated R1.0 rows).
   */
  async queueCommand(params: {
    readonly operationId: string;
    readonly commandType: SyncCommandType;
    readonly entityType?: SyncEntityType;
    readonly entityId: string;
    readonly scopeId: string;
    readonly baseVersion?: number | null;
    readonly payload: Record<string, unknown>;
    readonly clientCreatedAtIso: string;
    readonly syncProtocolVersion?: 1 | 2;
  }): Promise<PendingOperationRecord> {
    const entityType = params.entityType ?? defaultEntityTypeForCommand(params.commandType);
    const protocolVer = params.syncProtocolVersion ?? 2;

    return this.db.withTransactionAsync(async (tx) => {
      if (EXPLORING_ONLY_COMMANDS.has(params.commandType)) {
        const targetTripId = await this.resolveTripIdForCommandInTx(tx, {
          entityType,
          entityId: params.entityId,
          scopeId: params.scopeId,
          payload: params.payload,
        });
        await this.assertTripExploringInTx(tx, targetTripId, params.commandType);
      }

      let baseVersion: number | null;
      if (params.baseVersion !== undefined) {
        baseVersion = params.baseVersion;
      } else {
        const priorCount = await tx.getFirstAsync<{ cnt: number }>(
          "SELECT COUNT(*) AS cnt FROM pending_operations WHERE entity_type = ? AND entity_id = ?",
          entityType,
          params.entityId
        );
        if ((priorCount?.cnt ?? 0) === 0) {
          baseVersion = await this.resolveCurrentServerVersionInTx(tx, entityType, params.entityId);
        } else {
          baseVersion = null;
        }
      }

      await tx.runAsync(
        "INSERT INTO pending_operations " +
          "(operation_id, entity_type, entity_id, scope_id, command_type, sync_protocol_version, " +
          "base_version, payload_json, client_created_at, status) " +
          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')",
        params.operationId,
        entityType,
        params.entityId,
        params.scopeId,
        params.commandType,
        protocolVer,
        baseVersion,
        JSON.stringify(params.payload),
        params.clientCreatedAtIso
      );

      const inserted = await tx.getFirstAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
        params.operationId
      );
      if (!inserted) {
        throw new Error(`Failed to persist ${params.commandType} pending operation.`);
      }
      return mapPendingRow(inserted);
    });
  }

  async queueCreateTrip(params: {
    readonly operationId: string;
    readonly tripId: string;
    readonly title: string;
    readonly destinationSummary: string;
    readonly notes?: string;
    readonly baseCurrency?: string;
    readonly expectedTravelers?: number;
    readonly startTimezone?: string | null;
    readonly endTimezone?: string | null;
    readonly startAtUtc?: string | null;
    readonly endAtUtc?: string | null;
    readonly clientCreatedAtIso: string;
    readonly syncProtocolVersion?: 1 | 2;
  }): Promise<PendingOperationRecord> {
    const payload: SyncTripCommandPayloadDto = {
      title: params.title,
      destination_summary: params.destinationSummary,
      ...(params.notes !== undefined ? { notes: params.notes } : {}),
      ...(params.baseCurrency !== undefined ? { base_currency: params.baseCurrency } : {}),
      ...(params.expectedTravelers !== undefined
        ? { expected_travelers: params.expectedTravelers }
        : {}),
      ...(params.startTimezone !== undefined ? { start_timezone: params.startTimezone } : {}),
      ...(params.endTimezone !== undefined ? { end_timezone: params.endTimezone } : {}),
      ...(params.startAtUtc !== undefined ? { start_at_utc: params.startAtUtc } : {}),
      ...(params.endAtUtc !== undefined ? { end_at_utc: params.endAtUtc } : {}),
    };

    return this.queueCommand({
      operationId: params.operationId,
      commandType: "trip.create",
      entityType: "trip",
      entityId: params.tripId,
      scopeId: tripScopeId(params.tripId),
      baseVersion: 0,
      payload: payload as Record<string, unknown>,
      clientCreatedAtIso: params.clientCreatedAtIso,
      syncProtocolVersion: params.syncProtocolVersion ?? 2,
    });
  }

  async queueUpdateTrip(params: {
    readonly operationId: string;
    readonly tripId: string;
    readonly patch: SyncTripCommandPayloadDto;
    readonly clientCreatedAtIso: string;
    readonly syncProtocolVersion?: 1 | 2;
  }): Promise<PendingOperationRecord> {
    return this.queueCommand({
      operationId: params.operationId,
      commandType: "trip.update",
      entityType: "trip",
      entityId: params.tripId,
      scopeId: tripScopeId(params.tripId),
      payload: params.patch as Record<string, unknown>,
      clientCreatedAtIso: params.clientCreatedAtIso,
      syncProtocolVersion: params.syncProtocolVersion ?? 2,
    });
  }

  async queueDeleteTrip(params: {
    readonly operationId: string;
    readonly tripId: string;
    readonly clientCreatedAtIso: string;
    readonly syncProtocolVersion?: 1 | 2;
  }): Promise<PendingOperationRecord> {
    return this.queueCommand({
      operationId: params.operationId,
      commandType: "trip.delete",
      entityType: "trip",
      entityId: params.tripId,
      scopeId: tripScopeId(params.tripId),
      payload: {},
      clientCreatedAtIso: params.clientCreatedAtIso,
      syncProtocolVersion: params.syncProtocolVersion ?? 2,
    });
  }

  private async resolveTripCurrencyInTx(
    tx: EncryptedSqliteAdapter,
    tripId: string,
    pendingOps: readonly PendingOperationRecord[]
  ): Promise<string> {
    const tripRow = await tx.getFirstAsync<{ base_currency: string }>(
      "SELECT base_currency FROM server_trips WHERE id = ?",
      tripId
    );
    let currency = tripRow?.base_currency ?? null;
    for (const op of pendingOps) {
      if (op.entityType === "trip" && op.entityId === tripId && op.status === "PENDING") {
        const p = parseJsonRecord(op.payloadJson);
        if (p && typeof p.base_currency === "string" && p.base_currency.trim().length === 3) {
          currency = p.base_currency.trim().toUpperCase();
        }
      }
    }
    return currency ?? "USD";
  }

  private async listPendingOperationsInTx(
    tx: EncryptedSqliteAdapter
  ): Promise<PendingOperationRecord[]> {
    const rows = await tx.getAllAsync<RawPendingRow>(
      `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations ORDER BY seq ASC`
    );
    return rows.map(mapPendingRow);
  }

  private async findLatestUnreconciledPreimageInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly entityType: "candidate_route" | "trip_plan";
      readonly entityId: string;
      readonly reconciledTargetsByOpId: ReadonlyMap<string, ReadonlySet<string>>;
      readonly minSeqExclusive?: number;
      readonly maxSeqInclusive?: number;
      readonly maxSeqExclusive?: number;
    }
  ): Promise<{ readonly optimistic_image_json: string; readonly seq: number } | null> {
    const clauses = ["p.entity_type = ?", "p.entity_id = ?"];
    const args: Array<string | number> = [params.entityType, params.entityId];
    if (params.minSeqExclusive !== undefined) {
      clauses.push("o.seq > ?");
      args.push(params.minSeqExclusive);
    }
    if (params.maxSeqInclusive !== undefined) {
      clauses.push("o.seq <= ?");
      args.push(params.maxSeqInclusive);
    }
    if (params.maxSeqExclusive !== undefined) {
      clauses.push("o.seq < ?");
      args.push(params.maxSeqExclusive);
    }
    const rows = await tx.getAllAsync<{
      operation_id: string;
      optimistic_image_json: string;
      seq: number;
    }>(
      "SELECT p.operation_id, p.optimistic_image_json, o.seq FROM local_structure_preimages p " +
        "INNER JOIN pending_operations o ON o.operation_id = p.operation_id " +
        `WHERE ${clauses.join(" AND ")} ORDER BY o.seq DESC`,
      ...args
    );
    const targetKey = `${params.entityType}:${params.entityId}`;
    for (const row of rows) {
      if (!isTargetReconciledForOp(params.reconciledTargetsByOpId, row.operation_id, targetKey)) {
        return { optimistic_image_json: row.optimistic_image_json, seq: row.seq };
      }
    }
    return null;
  }

  private async getEffectiveCandidateRouteWireInTx(
    tx: EncryptedSqliteAdapter,
    routeId: string,
    maxSeq?: number
  ): Promise<{ readonly scopeId: string; readonly wire: Record<string, unknown> } | null> {
    const serverRow = await tx.getFirstAsync<{
      scope_id: string;
      deleted_at: string | null;
      payload_json: string;
    }>(
      "SELECT scope_id, deleted_at, payload_json FROM server_candidate_routes WHERE id = ?",
      routeId
    );
    const pendingOps = await this.listPendingOperationsInTx(tx);
    const routeTargetKey = `candidate_route:${routeId}`;

    if (serverRow && serverRow.deleted_at === null) {
      const reconciledTargetsByOpId = await this.loadReconciledTargetsByOpIdInTx(
        tx,
        serverRow.scope_id
      );
      const latestPreimage = await this.findLatestUnreconciledPreimageInTx(tx, {
        entityType: "candidate_route",
        entityId: routeId,
        reconciledTargetsByOpId,
        maxSeqInclusive: maxSeq,
      });
      const scopeOps = pendingOps.filter(
        (op) =>
          op.scopeId === serverRow.scope_id &&
          op.entityType === "candidate_route" &&
          (maxSeq === undefined || op.seq <= maxSeq) &&
          !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, routeTargetKey)
      );
      const baseWire =
        parseJsonRecord(latestPreimage?.optimistic_image_json ?? serverRow.payload_json) ?? {};
      const wire = this.applyPendingCandidateRouteNonStructuralOverlay(
        baseWire,
        scopeOps,
        latestPreimage?.seq ?? 0,
        routeId
      );
      return { scopeId: serverRow.scope_id, wire };
    }

    const createOp = pendingOps.find(
      (op) =>
        op.entityType === "candidate_route" &&
        op.entityId === routeId &&
        op.commandType === "route.create" &&
        op.status === "PENDING" &&
        (maxSeq === undefined || op.seq <= maxSeq)
    );
    if (!createOp) {
      return null;
    }
    const reconciledTargetsByOpId = await this.loadReconciledTargetsByOpIdInTx(
      tx,
      createOp.scopeId
    );
    const latestPreimage = await this.findLatestUnreconciledPreimageInTx(tx, {
      entityType: "candidate_route",
      entityId: routeId,
      reconciledTargetsByOpId,
      maxSeqInclusive: maxSeq,
    });
    const scopeOps = pendingOps.filter(
      (op) =>
        op.scopeId === createOp.scopeId &&
        op.entityType === "candidate_route" &&
        (maxSeq === undefined || op.seq <= maxSeq) &&
        !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, routeTargetKey)
    );
    const tripId = extractTripIdFromScopeId(createOp.scopeId) ?? "";
    const draft = parseJsonRecord(createOp.payloadJson) ?? {};
    const synthesizedBase: Record<string, unknown> = {
      id: routeId,
      trip_id: tripId,
      scope_id: createOp.scopeId,
      version: 1,
      route_revision: 1,
      is_anchor: Boolean(draft.is_anchor),
      main_stops: Array.isArray(draft.main_stops) ? draft.main_stops : [],
      transits: Array.isArray(draft.transits) ? draft.transits : [],
      day_trips: Array.isArray(draft.day_trips) ? draft.day_trips : [],
      cost_lines: Array.isArray(draft.cost_lines) ? draft.cost_lines : [],
      day_budget_contexts: Array.isArray(draft.day_budget_contexts)
        ? draft.day_budget_contexts
        : [],
      ...draft,
    };
    const baseWire = latestPreimage
      ? (parseJsonRecord(latestPreimage.optimistic_image_json) ?? synthesizedBase)
      : synthesizedBase;
    const wire = this.applyPendingCandidateRouteNonStructuralOverlay(
      baseWire,
      scopeOps,
      latestPreimage?.seq ?? createOp.seq,
      routeId
    );
    return { scopeId: createOp.scopeId, wire };
  }

  private async loadReconciledTargetsByOpIdInTx(
    tx: EncryptedSqliteAdapter,
    scopeId: string
  ): Promise<ReadonlyMap<string, ReadonlySet<string>>> {
    const rows = await tx.getAllAsync<{
      operation_id: string;
      reconciled_targets_json: string;
    }>(
      "SELECT operation_id, reconciled_targets_json FROM reconciled_pull_origins WHERE scope_id = ?",
      scopeId
    );
    const map = new Map<string, Set<string>>();
    for (const row of rows) {
      const parsed = parseJsonRecord(row.reconciled_targets_json) ?? {};
      map.set(row.operation_id, new Set(Object.keys(parsed)));
    }
    return map;
  }

  private async resolvePendingOfflinePlanInTx(
    tx: EncryptedSqliteAdapter,
    filter: { readonly tripId?: string; readonly planId?: string }
  ): Promise<{
    readonly planId: string;
    readonly tripId: string;
    readonly scopeId: string;
    readonly tripCurrency: string;
    readonly originOp: PendingOperationRecord;
    readonly baseWire: Record<string, unknown>;
    readonly routeWire: Record<string, unknown> | null;
    readonly projection: OfflineFinalizedPlanProjection | null;
    readonly reconciledTargetsByOpId: ReadonlyMap<string, ReadonlySet<string>>;
    readonly lifecycleSteps: readonly {
      readonly op: PendingOperationRecord;
      readonly routeWire: Record<string, unknown> | null;
      readonly projection: OfflineFinalizedPlanProjection | null;
    }[];
  } | null> {
    const pendingOps = await this.listPendingOperationsInTx(tx);
    const activeLifecycleOps = pendingOps.filter(
      (op) =>
        op.status === "PENDING" &&
        (op.commandType === "trip.finalize_route" || op.commandType === "trip.start_known_route")
    );

    for (let i = activeLifecycleOps.length - 1; i >= 0; i -= 1) {
      const targetOp = activeLifecycleOps[i]!;
      const opTripId = extractTripIdFromScopeId(targetOp.scopeId) ?? targetOp.entityId;
      if (filter.tripId && opTripId !== filter.tripId) {
        continue;
      }
      // If a later pending `trip.return_to_exploring` supersedes this lifecycle finalization, skip it.
      const superseded = pendingOps.some(
        (later) =>
          later.seq > targetOp.seq &&
          later.scopeId === targetOp.scopeId &&
          later.status === "PENDING" &&
          later.commandType === "trip.return_to_exploring"
      );
      if (superseded) {
        continue;
      }

      const tripLifecycleOps = activeLifecycleOps.filter(
        (candidate) =>
          candidate.seq <= targetOp.seq &&
          (extractTripIdFromScopeId(candidate.scopeId) ?? candidate.entityId) === opTripId
      );
      const firstLifecycleOp = tripLifecycleOps[0] ?? targetOp;
      const firstPayload = parseJsonRecord(firstLifecycleOp.payloadJson) ?? {};
      const existingServerPlanRow = await tx.getFirstAsync<{ id: string; payload_json: string }>(
        "SELECT id, payload_json FROM server_trip_plans WHERE trip_id = ? LIMIT 1",
        opTripId
      );
      const planId =
        existingServerPlanRow?.id ??
        (typeof firstPayload.plan_id === "string" && firstPayload.plan_id.trim().length > 0
          ? firstPayload.plan_id.trim()
          : firstLifecycleOp.operationId);
      if (filter.planId && planId !== filter.planId) {
        continue;
      }

      const [tripCurrency, reconciledTargetsByOpId] = await Promise.all([
        this.resolveTripCurrencyInTx(tx, opTripId, pendingOps),
        this.loadReconciledTargetsByOpIdInTx(tx, targetOp.scopeId),
      ]);
      const planTargetKey = `trip_plan:${planId}`;
      const planEntityOps = pendingOps.filter(
        (op) =>
          op.entityType === "trip_plan" &&
          op.entityId === planId &&
          !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, planTargetKey)
      );

      // If a partial pull or subsequent 410 snapshot recovery already cached the committed
      // `trip_plan` for any lifecycle step while retaining its pending row for pagination /
      // idempotent replay, never project that lifecycle step a second time over the server row.
      let lastReconciledPlanStepSeq = 0;
      if (existingServerPlanRow !== null) {
        for (const stepOp of tripLifecycleOps) {
          if (isTargetReconciledForOp(reconciledTargetsByOpId, stepOp.operationId, planTargetKey)) {
            lastReconciledPlanStepSeq = Math.max(lastReconciledPlanStepSeq, stepOp.seq);
          }
        }
      }

      let currentPlanWire: Record<string, unknown> | null = parseJsonRecord(
        existingServerPlanRow?.payload_json ?? null
      );
      let lastAnchorSeq = 0;
      const lifecycleSteps: Array<{
        readonly op: PendingOperationRecord;
        readonly routeWire: Record<string, unknown> | null;
        readonly projection: OfflineFinalizedPlanProjection | null;
      }> = [];
      let resolvedTarget = false;
      let projectionRejected = false;

      for (const stepOp of tripLifecycleOps) {
        const stepPayload = parseJsonRecord(stepOp.payloadJson) ?? {};
        const sourceRouteId =
          typeof stepPayload.candidate_route_id === "string" &&
          stepPayload.candidate_route_id.trim().length > 0
            ? stepPayload.candidate_route_id.trim()
            : typeof stepPayload.route_id === "string" && stepPayload.route_id.trim().length > 0
              ? stepPayload.route_id.trim()
              : null;
        const resolvedRoute = sourceRouteId
          ? await this.getEffectiveCandidateRouteWireInTx(tx, sourceRouteId, stepOp.seq)
          : null;

        if (stepOp.seq <= lastReconciledPlanStepSeq && existingServerPlanRow !== null) {
          // Server already committed this lifecycle step's TripPlan snapshot during partial pull.
          currentPlanWire = parseJsonRecord(existingServerPlanRow.payload_json) ?? currentPlanWire;
          const committedProjection =
            currentPlanWire !== null && resolvedRoute
              ? deriveCommittedFinalizedPlanProjection({
                  committedPlanWire: currentPlanWire,
                  routeWire: resolvedRoute.wire,
                  tripCurrency,
                })
              : null;
          lifecycleSteps.push({
            op: stepOp,
            routeWire: resolvedRoute?.wire ?? null,
            projection: committedProjection,
          });
          if (stepOp.operationId === targetOp.operationId) {
            resolvedTarget = true;
          }
          lastAnchorSeq = stepOp.seq;
          continue;
        }

        if (currentPlanWire !== null) {
          const windowPreimage = await this.findLatestUnreconciledPreimageInTx(tx, {
            entityType: "trip_plan",
            entityId: planId,
            reconciledTargetsByOpId,
            minSeqExclusive: lastAnchorSeq,
            maxSeqExclusive: stepOp.seq,
          });
          if (windowPreimage) {
            currentPlanWire =
              parseJsonRecord(windowPreimage.optimistic_image_json) ?? currentPlanWire;
          }
          const preStepPlanOps = planEntityOps.filter((op) => op.seq < stepOp.seq);
          currentPlanWire = this.applyPendingTripPlanNonStructuralOverlay(
            currentPlanWire,
            preStepPlanOps,
            Math.max(windowPreimage?.seq ?? 0, lastAnchorSeq)
          );
        }

        if (resolvedRoute) {
          try {
            const projection = projectOfflineFinalizedPlanWire({
              planId,
              tripId: opTripId,
              scopeId: stepOp.scopeId,
              sourceRouteId,
              routeWire: resolvedRoute.wire,
              tripCurrency,
              existingPlanWire: currentPlanWire,
              decisions: stepPayload.decisions,
              enforceDecisions: true,
            });
            currentPlanWire = projection.wirePlan;
            lifecycleSteps.push({ op: stepOp, routeWire: resolvedRoute.wire, projection });
            if (stepOp.operationId === targetOp.operationId) {
              resolvedTarget = true;
            }
          } catch (error) {
            if (error instanceof RouteDomainErrorTs) {
              // Fail closed: an undecided/cancelled HardBooking re-finalization cannot succeed
              // on the backend (422), so do not fabricate an optimistic projected plan.
              projectionRejected = true;
              break;
            }
            throw error;
          }
        } else if (stepOp.commandType === "trip.start_known_route" && Array.isArray(stepPayload.legs)) {
          // Legacy fallback if an older queued start_known_route payload carried inline legs.
          let cursorDay = 1;
          const legs = stepPayload.legs.map((raw, idx) => {
            const rec = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
            const nights = typeof rec.nights === "number" ? rec.nights : 1;
            const startDay = typeof rec.start_day === "number" ? rec.start_day : cursorDay;
            const endDay = typeof rec.end_day === "number" ? rec.end_day : startDay + nights;
            cursorDay = endDay;
            return {
              leg_key: String(rec.leg_key ?? rec.leg_id ?? `leg-${idx + 1}`),
              position: idx,
              city_code: String(rec.city_code ?? ""),
              country_code: String(rec.country_code ?? ""),
              timezone: String(rec.timezone ?? "UTC"),
              start_day: startDay,
              end_day: endDay,
              nights,
              requires_lodging: nights > 0,
              started: false,
              estimated_minor: rec.estimated_minor ?? null,
            };
          });
          currentPlanWire = {
            id: planId,
            trip_id: opTripId,
            scope_id: stepOp.scopeId,
            plan_revision: 1,
            plan_revision_id: `${planId}-rev-1`,
            rule_set_version: ROUTE_RULE_SET_VERSION,
            total_days:
              typeof stepPayload.total_days === "number"
                ? stepPayload.total_days
                : Math.max(1, cursorDay),
            expected_travelers:
              typeof stepPayload.expected_travelers === "number"
                ? stepPayload.expected_travelers
                : 1,
            start_boundary: null,
            end_boundary: null,
            day_budget_contexts: [],
            legs,
            inter_leg_transits: Array.isArray(stepPayload.inter_leg_transits)
              ? stepPayload.inter_leg_transits
              : [],
            boundary_transits: Array.isArray(stepPayload.boundary_transits)
              ? stepPayload.boundary_transits
              : [],
            day_trips: Array.isArray(stepPayload.day_trips) ? stepPayload.day_trips : [],
            bookings: [],
            schedule_items: [],
            needs_review: [],
            wishlist_place_ids: [],
            materialized_events: [],
          };
          lifecycleSteps.push({ op: stepOp, routeWire: null, projection: null });
          if (stepOp.operationId === targetOp.operationId) {
            resolvedTarget = true;
          }
        }
        lastAnchorSeq = stepOp.seq;
      }

      if (
        !projectionRejected &&
        resolvedTarget &&
        currentPlanWire !== null &&
        lifecycleSteps.length > 0
      ) {
        const lastStep = lifecycleSteps[lifecycleSteps.length - 1]!;
        return {
          planId,
          tripId: opTripId,
          scopeId: targetOp.scopeId,
          tripCurrency,
          originOp: targetOp,
          baseWire: currentPlanWire,
          routeWire: lastStep.routeWire,
          projection: lastStep.projection,
          reconciledTargetsByOpId,
          lifecycleSteps,
        };
      }
    }

    return null;
  }

  private async getEffectiveTripPlanWireInTx(
    tx: EncryptedSqliteAdapter,
    planId: string
  ): Promise<{
    readonly scopeId: string;
    readonly tripId: string;
    readonly wire: Record<string, unknown>;
  } | null> {
    const pendingOps = await this.listPendingOperationsInTx(tx);
    const planTargetKey = `trip_plan:${planId}`;

    // Prioritize an active pending lifecycle finalization / re-finalization over the cached
    // server row (which is used inside `resolvePendingOfflinePlanInTx` as reconciliation input),
    // overlaying only structural preimages and non-structural ops queued AFTER `originOp.seq`.
    const offlineOrigin = await this.resolvePendingOfflinePlanInTx(tx, { planId });
    if (offlineOrigin) {
      const entityOps = pendingOps.filter(
        (op) =>
          op.entityType === "trip_plan" &&
          op.entityId === planId &&
          !isTargetReconciledForOp(
            offlineOrigin.reconciledTargetsByOpId,
            op.operationId,
            planTargetKey
          )
      );
      const latestPostOriginPreimage = await this.findLatestUnreconciledPreimageInTx(tx, {
        entityType: "trip_plan",
        entityId: planId,
        reconciledTargetsByOpId: offlineOrigin.reconciledTargetsByOpId,
        minSeqExclusive: offlineOrigin.originOp.seq,
      });
      const baseWire = latestPostOriginPreimage
        ? (parseJsonRecord(latestPostOriginPreimage.optimistic_image_json) ?? offlineOrigin.baseWire)
        : offlineOrigin.baseWire;
      const wire = this.applyPendingTripPlanNonStructuralOverlay(
        baseWire,
        entityOps,
        Math.max(latestPostOriginPreimage?.seq ?? 0, offlineOrigin.originOp.seq)
      );
      return { scopeId: offlineOrigin.scopeId, tripId: offlineOrigin.tripId, wire };
    }

    const serverRow = await tx.getFirstAsync<{
      trip_id: string;
      scope_id: string;
      payload_json: string;
    }>("SELECT trip_id, scope_id, payload_json FROM server_trip_plans WHERE id = ?", planId);
    if (!serverRow) {
      return null;
    }
    const reconciledTargetsByOpId = await this.loadReconciledTargetsByOpIdInTx(
      tx,
      serverRow.scope_id
    );
    const entityOps = pendingOps.filter(
      (op) =>
        op.entityType === "trip_plan" &&
        op.entityId === planId &&
        !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, planTargetKey)
    );
    const latestPreimage = await this.findLatestUnreconciledPreimageInTx(tx, {
      entityType: "trip_plan",
      entityId: planId,
      reconciledTargetsByOpId,
    });
    const baseWire =
      parseJsonRecord(latestPreimage?.optimistic_image_json ?? serverRow.payload_json) ?? {};
    const wire = this.applyPendingTripPlanNonStructuralOverlay(
      baseWire,
      entityOps,
      latestPreimage?.seq ?? 0
    );
    return { scopeId: serverRow.scope_id, tripId: serverRow.trip_id, wire };
  }

  /**
   * Computes pure-TS Phase-1 preview + Phase-2 optimistic local apply on a `CandidateRoute`,
   * stores the exact pre-image and optimistic image in `local_structure_preimages`, and queues
   * `route.structure.apply` (`sync_protocol_version = 2`) inside ONE atomic SQLite transaction.
   *
   * Fails closed without modifying SQLite if preview reports blocking reasons or missing decisions.
   */
  async queueOfflineCandidateRouteStructureChange(params: {
    readonly operationId: string;
    readonly routeId: string;
    readonly command: Readonly<Record<string, unknown>>;
    readonly decisions?: Readonly<Record<string, unknown>>;
    readonly clientCreatedAtIso: string;
    readonly ruleSetVersion?: string;
    readonly onlinePreviewToken?: string | null;
  }): Promise<{
    readonly operation: PendingOperationRecord;
    readonly evaluation: OfflineCandidateStructureResult;
  }> {
    return this.db.withTransactionAsync(async (tx) => {
      const effective = await this.getEffectiveCandidateRouteWireInTx(tx, params.routeId);
      if (!effective) {
        throw new Error(`Candidate route not found locally: ${params.routeId}`);
      }
      const tripId =
        typeof effective.wire.trip_id === "string"
          ? effective.wire.trip_id
          : extractTripIdFromScopeId(effective.scopeId);
      await this.assertTripExploringInTx(tx, tripId, "route.structure.apply");
      const tripRow = tripId
        ? await tx.getFirstAsync<{ base_currency: string }>(
            "SELECT base_currency FROM server_trips WHERE id = ?",
            tripId
          )
        : null;

      const evaluation = evaluateOfflineCandidateRouteStructureChange({
        wireRoute: effective.wire,
        tripCurrency: tripRow?.base_currency ?? null,
        wireCommand: params.command,
        wireDecisions: params.decisions,
        nowUtcIso: params.clientCreatedAtIso,
        ruleSetVersion: params.ruleSetVersion,
        onlinePreviewToken: params.onlinePreviewToken,
      });

      const baseRevision = evaluation.preview.base_route_revision;
      await tx.runAsync(
        "INSERT INTO local_structure_preimages " +
          "(operation_id, entity_type, entity_id, scope_id, base_revision, rule_set_version, " +
          "preview_input_hash, pre_image_json, optimistic_image_json, created_at) " +
          "VALUES (?, 'candidate_route', ?, ?, ?, ?, ?, ?, ?, ?)",
        params.operationId,
        params.routeId,
        effective.scopeId,
        baseRevision,
        evaluation.preview.rule_set_version,
        evaluation.preview.preview_input_hash,
        JSON.stringify(effective.wire),
        JSON.stringify(evaluation.optimisticWireRoute),
        params.clientCreatedAtIso
      );

      await tx.runAsync(
        "INSERT INTO pending_operations " +
          "(operation_id, entity_type, entity_id, scope_id, command_type, sync_protocol_version, " +
          "base_version, payload_json, client_created_at, status) " +
          "VALUES (?, 'candidate_route', ?, ?, 'route.structure.apply', 2, ?, ?, ?, 'PENDING')",
        params.operationId,
        params.routeId,
        effective.scopeId,
        baseRevision,
        JSON.stringify(evaluation.commandPayload),
        params.clientCreatedAtIso
      );

      const inserted = await tx.getFirstAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
        params.operationId
      );
      if (!inserted) {
        throw new Error("Failed to persist offline route.structure.apply operation.");
      }
      return { operation: mapPendingRow(inserted), evaluation };
    });
  }

  /**
   * Computes pure-TS Phase-1 preview + Phase-2 optimistic local apply on a `TripPlan`, stores the
   * exact pre-image and optimistic image in `local_structure_preimages`, and queues
   * `plan.structure.apply` (`sync_protocol_version = 2`) inside ONE atomic SQLite transaction.
   *
   * Fails closed without modifying SQLite if preview reports blocking reasons or missing decisions.
   */
  async queueOfflineTripPlanStructureChange(params: {
    readonly operationId: string;
    readonly planId: string;
    readonly command: Readonly<Record<string, unknown>>;
    readonly decisions?: Readonly<Record<string, unknown>>;
    readonly clientCreatedAtIso: string;
    readonly ruleSetVersion?: string;
    readonly onlinePreviewToken?: string | null;
    readonly expectedVersions?: Readonly<Record<string, number>>;
  }): Promise<{
    readonly operation: PendingOperationRecord;
    readonly evaluation: OfflineTripPlanStructureResult;
  }> {
    return this.db.withTransactionAsync(async (tx) => {
      const effective = await this.getEffectiveTripPlanWireInTx(tx, params.planId);
      if (!effective) {
        throw new Error(`Trip plan not found locally: ${params.planId}`);
      }
      const tripRow = await tx.getFirstAsync<{ status: TripState }>(
        "SELECT status FROM server_trips WHERE id = ?",
        effective.tripId
      );
      let tripState: TripState = tripRow?.status ?? "PLANNING";
      const [allScopePendingOps, reconciledTargetsByOpId] = await Promise.all([
        this.listPendingOperationsInTx(tx),
        this.loadReconciledTargetsByOpIdInTx(tx, effective.scopeId),
      ]);
      const tripTargetKey = `trip:${effective.tripId}`;
      const scopeOps = allScopePendingOps.filter(
        (op) =>
          op.scopeId === effective.scopeId &&
          op.status === "PENDING" &&
          !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, tripTargetKey)
      );
      for (const op of scopeOps) {
        if (
          op.commandType === "trip.finalize_route" ||
          op.commandType === "trip.start_known_route"
        ) {
          tripState = "PLANNING";
        } else if (op.commandType === "trip.return_to_exploring") {
          tripState = "EXPLORING";
        }
      }

      const evaluation = evaluateOfflineTripPlanStructureChange({
        wirePlan: effective.wire,
        tripState,
        wireCommand: params.command,
        wireDecisions: params.decisions,
        nowUtcIso: params.clientCreatedAtIso,
        ruleSetVersion: params.ruleSetVersion,
        onlinePreviewToken: params.onlinePreviewToken,
        expectedVersions: params.expectedVersions,
      });

      const baseRevision = evaluation.preview.base_plan_revision;
      await tx.runAsync(
        "INSERT INTO local_structure_preimages " +
          "(operation_id, entity_type, entity_id, scope_id, base_revision, rule_set_version, " +
          "preview_input_hash, pre_image_json, optimistic_image_json, created_at) " +
          "VALUES (?, 'trip_plan', ?, ?, ?, ?, ?, ?, ?, ?)",
        params.operationId,
        params.planId,
        effective.scopeId,
        baseRevision,
        evaluation.preview.rule_set_version,
        evaluation.preview.preview_input_hash,
        JSON.stringify(effective.wire),
        JSON.stringify(evaluation.optimisticWirePlan),
        params.clientCreatedAtIso
      );

      await tx.runAsync(
        "INSERT INTO pending_operations " +
          "(operation_id, entity_type, entity_id, scope_id, command_type, sync_protocol_version, " +
          "base_version, payload_json, client_created_at, status) " +
          "VALUES (?, 'trip_plan', ?, ?, 'plan.structure.apply', 2, ?, ?, ?, 'PENDING')",
        params.operationId,
        params.planId,
        effective.scopeId,
        baseRevision,
        JSON.stringify(evaluation.commandPayload),
        params.clientCreatedAtIso
      );

      const inserted = await tx.getFirstAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
        params.operationId
      );
      if (!inserted) {
        throw new Error("Failed to persist offline plan.structure.apply operation.");
      }
      return { operation: mapPendingRow(inserted), evaluation };
    });
  }

  async getStructurePreimage(operationId: string): Promise<StructurePreimageRecord | null> {
    const row = await this.db.getFirstAsync<RawPreimageRow>(
      "SELECT operation_id, entity_type, entity_id, scope_id, base_revision, rule_set_version, " +
        "preview_input_hash, pre_image_json, optimistic_image_json, created_at " +
        "FROM local_structure_preimages WHERE operation_id = ?",
      operationId
    );
    return row ? mapPreimageRow(row) : null;
  }

  async listAllPendingOperations(): Promise<PendingOperationRecord[]> {
    const rows = await this.db.getAllAsync<RawPendingRow>(
      `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations ORDER BY seq ASC`
    );
    return rows.map(mapPendingRow);
  }

  async getPendingOperation(operationId: string): Promise<PendingOperationRecord | null> {
    const row = await this.db.getFirstAsync<RawPendingRow>(
      `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
      operationId
    );
    return row ? mapPendingRow(row) : null;
  }

  /**
   * Returns the earliest `PENDING` operation whose causal ordering & barrier prerequisites are
   * clear:
   * 1. No earlier operation (`seq < candidate.seq`) on the SAME `(entity_type, entity_id)` in any
   *    status (`PENDING`, `CONFLICT`, `FAILED_TERMINAL`) — strict per-entity FIFO.
   * 2. No earlier **trip-level FIFO barrier** (`trip.create`, `trip.delete`, `trip.finalize_route`,
   *    `trip.start_known_route`, `trip.return_to_exploring`, `plan.structure.apply`,
   *    `plan.dates.materialize`, `plan.transit.select_option`) on the SAME `scope_id`.
   * 3. If the candidate itself is a trip-level FIFO barrier, no earlier operation of ANY kind on
   *    the SAME `scope_id` may still be queued/blocked.
   * 4. If the candidate is `wishlist.upsert` referencing a `place_id` whose `place.create_manual`
   *    is still earlier in the queue, wait until that place creation completes.
   *
   * Operations on unrelated trips (`scope_id`) are never blocked by conflicts on another trip.
   */
  async getNextUploadableOperation(): Promise<PendingOperationRecord | null> {
    const allOps = await this.listAllPendingOperations();
    const blockedEntities = new Set<string>();
    const scopesWithAnyPriorOp = new Set<string>();
    const scopesWithPriorBarrier = new Set<string>();
    const pendingPlaceIds = new Set<string>();

    for (const op of allOps) {
      const entityKey = `${op.entityType}:${op.entityId}`;
      const isTripBarrier = TRIP_FIFO_BARRIER_COMMANDS.has(op.commandType);
      const alreadyBlockedEntity = blockedEntities.has(entityKey);
      const alreadyBlockedByScopeBarrier = scopesWithPriorBarrier.has(op.scopeId);
      const barrierBlockedByPriorScopeOp = isTripBarrier && scopesWithAnyPriorOp.has(op.scopeId);

      let blockedByPendingPlace = false;
      if (op.commandType === "wishlist.upsert" && pendingPlaceIds.size > 0) {
        const parsed = parseJsonRecord(op.payloadJson);
        const placeId = parsed && typeof parsed.place_id === "string" ? parsed.place_id : null;
        if (placeId && pendingPlaceIds.has(placeId)) {
          blockedByPendingPlace = true;
        }
      }

      if (
        op.status === "PENDING" &&
        !alreadyBlockedEntity &&
        !alreadyBlockedByScopeBarrier &&
        !barrierBlockedByPriorScopeOp &&
        !blockedByPendingPlace
      ) {
        return op;
      }

      blockedEntities.add(entityKey);
      scopesWithAnyPriorOp.add(op.scopeId);
      if (isTripBarrier) {
        scopesWithPriorBarrier.add(op.scopeId);
      }
      if (op.commandType === "place.create_manual") {
        pendingPlaceIds.add(op.entityId);
      }
    }

    return null;
  }

  async incrementRetryCount(operationId: string): Promise<void> {
    await this.db.runAsync(
      "UPDATE pending_operations SET retry_count = retry_count + 1 WHERE operation_id = ?",
      operationId
    );
  }

  async listConflicts(options?: {
    readonly includeResolved?: boolean;
    readonly conflictKind?: ConflictKind;
  }): Promise<SyncConflictRecord[]> {
    const clauses: string[] = [];
    const params: unknown[] = [];
    if (!options?.includeResolved) {
      clauses.push("resolution_status = 'OPEN'");
    }
    if (options?.conflictKind) {
      clauses.push("conflict_kind = ?");
      params.push(options.conflictKind);
    }
    const whereSql = clauses.length > 0 ? `WHERE ${clauses.join(" AND ")}` : "";
    const rows = await this.db.getAllAsync<RawConflictRow>(
      `SELECT ${CONFLICT_SELECT_COLUMNS} FROM sync_conflicts ${whereSql} ORDER BY id ASC`,
      ...params
    );
    return rows.map(mapConflictRow);
  }

  async getConflict(operationId: string): Promise<SyncConflictRecord | null> {
    const row = await this.db.getFirstAsync<RawConflictRow>(
      `SELECT ${CONFLICT_SELECT_COLUMNS} FROM sync_conflicts WHERE operation_id = ?`,
      operationId
    );
    return row ? mapConflictRow(row) : null;
  }

  async resolveConflictKeepServer(operationId: string): Promise<void> {
    await this.resolveRepreviewDiscard(operationId);
  }

  /**
   * Discards a conflicted draft (either `REPREVIEW_REQUIRED` or `VERSION_CONFLICT`), clears any
   * associated `local_structure_preimages` overlay so reads immediately reflect authoritative
   * server state, marks the conflict `DISCARDED`, removes the pending op, and rebases any
   * downstream non-structural `PENDING` op on the same `(entity_type, entity_id)`.
   */
  async resolveRepreviewDiscard(operationId: string): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      const conflict = await tx.getFirstAsync<RawConflictRow>(
        `SELECT ${CONFLICT_SELECT_COLUMNS} FROM sync_conflicts WHERE operation_id = ?`,
        operationId
      );
      if (!conflict) {
        return;
      }
      await tx.runAsync(
        "UPDATE sync_conflicts SET resolution_status = 'DISCARDED' WHERE operation_id = ?",
        operationId
      );
      await tx.runAsync(
        "DELETE FROM local_structure_preimages WHERE operation_id = ?",
        operationId
      );
      await tx.runAsync(
        "DELETE FROM reconciled_pull_origins WHERE operation_id = ?",
        operationId
      );
      await tx.runAsync(
        "DELETE FROM pending_operations WHERE operation_id = ?",
        operationId
      );

      const serverVersion =
        conflict.server_version ??
        (await this.resolveCurrentServerVersionInTx(tx, conflict.entity_type, conflict.entity_id));
      if (serverVersion !== null) {
        await this.rebaseNextPendingOpInTx(
          tx,
          conflict.entity_type,
          conflict.entity_id,
          serverVersion
        );
      }
    });
  }

  async resolveConflictKeepLocalAsNewEdit(params: {
    readonly operationId: string;
    readonly replacementOperationId: string;
    readonly clientCreatedAtIso: string;
    readonly updatedPayload?: SyncCommandPayloadDto;
  }): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      const conflict = await tx.getFirstAsync<RawConflictRow>(
        `SELECT ${CONFLICT_SELECT_COLUMNS} FROM sync_conflicts WHERE operation_id = ?`,
        params.operationId
      );
      if (!conflict) {
        throw new Error(`Sync conflict not found for operation ${params.operationId}.`);
      }
      const existingOp = await tx.getFirstAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
        params.operationId
      );
      if (!existingOp) {
        throw new Error(`Conflicted pending operation missing: ${params.operationId}.`);
      }

      const currentServerVersion =
        conflict.server_version ??
        (await this.resolveCurrentServerVersionInTx(
          tx,
          existingOp.entity_type,
          existingOp.entity_id
        )) ??
        1;
      const nextPayloadJson =
        params.updatedPayload !== undefined
          ? JSON.stringify(params.updatedPayload)
          : existingOp.payload_json;

      await tx.runAsync(
        "UPDATE sync_conflicts SET resolution_status = 'RESOLVED' WHERE operation_id = ?",
        params.operationId
      );
      await tx.runAsync(
        "UPDATE local_structure_preimages SET operation_id = ? WHERE operation_id = ?",
        params.replacementOperationId,
        params.operationId
      );
      // Replace the conflicted head operation IN-PLACE at its original `seq` so downstream
      // queued edits remain strictly ordered behind it.
      await tx.runAsync(
        "UPDATE pending_operations " +
          "SET operation_id = ?, base_version = ?, payload_json = ?, client_created_at = ?, " +
          "status = 'PENDING', error_code = NULL, error_detail = NULL, retry_count = 0 " +
          "WHERE seq = ?",
        params.replacementOperationId,
        currentServerVersion,
        nextPayloadJson,
        params.clientCreatedAtIso,
        existingOp.seq
      );
    });
  }

  /**
   * Resolves an open `409 REPREVIEW_REQUIRED` conflict by updating the conflicted structural
   * operation IN-PLACE at its original `seq` with a fresh `replacementOperationId`, updated
   * authoritative revision / `rule_set_version` / `preview_input_hash` / `decisions`, refreshed
   * pre-image & optimistic overlay, and resetting status back to `PENDING`.
   */
  async resolveRepreviewReapply(params: {
    readonly operationId: string;
    readonly replacementOperationId: string;
    readonly clientCreatedAtIso: string;
    readonly updatedCommand?: Readonly<Record<string, unknown>>;
    readonly updatedDecisions?: Readonly<Record<string, unknown>>;
    readonly updatedResolutions?: Readonly<Record<string, unknown>>;
    readonly confirmHardBookingNeedsReview?: boolean;
    readonly updatedPreviewInputHash?: string;
    readonly updatedPreviewToken?: string | null;
    readonly updatedRuleSetVersion?: string;
    readonly updatedBaseVersion?: number;
    readonly updatedExpectedVersions?: Readonly<Record<string, number>>;
  }): Promise<PendingOperationRecord> {
    return this.db.withTransactionAsync(async (tx) => {
      const conflict = await tx.getFirstAsync<RawConflictRow>(
        `SELECT ${CONFLICT_SELECT_COLUMNS} FROM sync_conflicts WHERE operation_id = ?`,
        params.operationId
      );
      if (!conflict) {
        throw new Error(`Sync conflict not found for operation ${params.operationId}.`);
      }
      const existingOp = await tx.getFirstAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
        params.operationId
      );
      if (!existingOp) {
        throw new Error(`Conflicted pending operation missing: ${params.operationId}.`);
      }

      const oldPayload = parseJsonRecord(existingOp.payload_json) ?? {};
      const freshImpact = parseJsonRecord(conflict.impact_preview_json);
      const currentServerRev =
        params.updatedBaseVersion ??
        conflict.server_version ??
        (await this.resolveCurrentServerVersionInTx(
          tx,
          existingOp.entity_type,
          existingOp.entity_id
        )) ??
        1;
      const targetRuleSetVersion =
        params.updatedRuleSetVersion ??
        conflict.rule_set_version ??
        (typeof freshImpact?.rule_set_version === "string"
          ? freshImpact.rule_set_version
          : typeof oldPayload.rule_set_version === "string"
            ? oldPayload.rule_set_version
            : "route-rules/v1");

      let nextPayload: Record<string, unknown>;
      let nextPreviewHash =
        params.updatedPreviewInputHash ??
        (typeof freshImpact?.preview_input_hash === "string"
          ? freshImpact.preview_input_hash
          : typeof oldPayload.preview_input_hash === "string"
            ? oldPayload.preview_input_hash
            : "");
      let nextPreImage: Record<string, unknown> | null = null;
      let nextOptimisticImage: Record<string, unknown> | null = null;

      if (existingOp.command_type === "route.structure.apply") {
        const commandObj =
          params.updatedCommand ??
          (oldPayload.command && typeof oldPayload.command === "object"
            ? (oldPayload.command as Record<string, unknown>)
            : {});
        const decisionsObj =
          params.updatedDecisions ??
          (oldPayload.decisions && typeof oldPayload.decisions === "object"
            ? (oldPayload.decisions as Record<string, unknown>)
            : {
                transit_data_actions: [],
                day_trip_actions: [],
                confirm_adjacent_city_merge: false,
              });

        const serverRow = await tx.getFirstAsync<{ payload_json: string }>(
          "SELECT payload_json FROM server_candidate_routes WHERE id = ?",
          existingOp.entity_id
        );
        const authoritativeWire = parseJsonRecord(serverRow?.payload_json ?? null);
        const targetTripId =
          typeof authoritativeWire?.trip_id === "string"
            ? authoritativeWire.trip_id
            : extractTripIdFromScopeId(existingOp.scope_id);
        await this.assertTripExploringInTx(tx, targetTripId, "route.structure.apply");
        const canRecomputeLocally =
          authoritativeWire !== null &&
          !params.updatedPreviewInputHash &&
          targetRuleSetVersion === ROUTE_RULE_SET_VERSION;
        if (canRecomputeLocally) {
          const tripId =
            typeof authoritativeWire.trip_id === "string"
              ? authoritativeWire.trip_id
              : extractTripIdFromScopeId(existingOp.scope_id);
          const tripRow = tripId
            ? await tx.getFirstAsync<{ base_currency: string }>(
                "SELECT base_currency FROM server_trips WHERE id = ?",
                tripId
              )
            : null;
          const evaluated = evaluateOfflineCandidateRouteStructureChange({
            wireRoute: authoritativeWire,
            tripCurrency: tripRow?.base_currency ?? null,
            wireCommand: commandObj,
            wireDecisions: decisionsObj,
            nowUtcIso: params.clientCreatedAtIso,
            ruleSetVersion: targetRuleSetVersion,
            onlinePreviewToken: params.updatedPreviewToken ?? null,
          });
          nextPreviewHash = evaluated.preview.preview_input_hash;
          nextPayload = evaluated.commandPayload;
          nextPreImage = authoritativeWire;
          nextOptimisticImage = evaluated.optimisticWireRoute;
        } else {
          if (
            targetRuleSetVersion !== ROUTE_RULE_SET_VERSION &&
            params.updatedCommand !== undefined &&
            !params.updatedPreviewInputHash
          ) {
            throw new Error(
              `Server rule_set_version '${targetRuleSetVersion}' requires an authoritative server preview_input_hash when modifying the command.`
            );
          }
          if (!nextPreviewHash) {
            throw new Error("Missing preview_input_hash for route.structure.apply re-apply.");
          }
          nextPayload = {
            command: commandObj,
            rule_set_version: targetRuleSetVersion,
            preview_input_hash: nextPreviewHash,
            preview_token:
              params.updatedPreviewToken !== undefined
                ? params.updatedPreviewToken
                : typeof freshImpact?.preview_token === "string"
                  ? freshImpact.preview_token
                  : null,
            decisions: decisionsObj,
          };
          if (authoritativeWire) {
            nextPreImage = authoritativeWire;
            nextOptimisticImage = authoritativeWire;
          }
        }
      } else if (existingOp.command_type === "plan.structure.apply") {
        const commandObj =
          params.updatedCommand ??
          (oldPayload.command && typeof oldPayload.command === "object"
            ? (oldPayload.command as Record<string, unknown>)
            : {});
        const decisionsObj =
          params.updatedDecisions ??
          (oldPayload.decisions && typeof oldPayload.decisions === "object"
            ? (oldPayload.decisions as Record<string, unknown>)
            : {
                hard_booking_actions: [],
                transit_data_actions: [],
                day_trip_actions: [],
                confirm_adjacent_city_merge: false,
                confirm_pinned_swap: false,
                confirm_apply_with_red_conflicts: false,
              });
        const expectedVersions =
          params.updatedExpectedVersions ??
          (oldPayload.expected_versions && typeof oldPayload.expected_versions === "object"
            ? (oldPayload.expected_versions as Record<string, number>)
            : undefined);

        const serverRow = await tx.getFirstAsync<{ trip_id: string; payload_json: string }>(
          "SELECT trip_id, payload_json FROM server_trip_plans WHERE id = ?",
          existingOp.entity_id
        );
        const authoritativeWire = parseJsonRecord(serverRow?.payload_json ?? null);
        const canRecomputeLocally =
          authoritativeWire !== null &&
          !params.updatedPreviewInputHash &&
          targetRuleSetVersion === ROUTE_RULE_SET_VERSION;
        if (canRecomputeLocally) {
          const tripRow = serverRow
            ? await tx.getFirstAsync<{ status: TripState }>(
                "SELECT status FROM server_trips WHERE id = ?",
                serverRow.trip_id
              )
            : null;
          const evaluated = evaluateOfflineTripPlanStructureChange({
            wirePlan: authoritativeWire,
            tripState: tripRow?.status ?? "PLANNING",
            wireCommand: commandObj,
            wireDecisions: decisionsObj,
            nowUtcIso: params.clientCreatedAtIso,
            ruleSetVersion: targetRuleSetVersion,
            onlinePreviewToken: params.updatedPreviewToken ?? null,
            expectedVersions,
          });
          nextPreviewHash = evaluated.preview.preview_input_hash;
          nextPayload = evaluated.commandPayload;
          nextPreImage = authoritativeWire;
          nextOptimisticImage = evaluated.optimisticWirePlan;
        } else {
          if (
            targetRuleSetVersion !== ROUTE_RULE_SET_VERSION &&
            params.updatedCommand !== undefined &&
            !params.updatedPreviewInputHash
          ) {
            throw new Error(
              `Server rule_set_version '${targetRuleSetVersion}' requires an authoritative server preview_input_hash when modifying the command.`
            );
          }
          if (!nextPreviewHash) {
            throw new Error("Missing preview_input_hash for plan.structure.apply re-apply.");
          }
          nextPayload = {
            command: commandObj,
            rule_set_version: targetRuleSetVersion,
            preview_input_hash: nextPreviewHash,
            preview_token:
              params.updatedPreviewToken !== undefined
                ? params.updatedPreviewToken
                : typeof freshImpact?.preview_token === "string"
                  ? freshImpact.preview_token
                  : null,
            decisions: decisionsObj,
            ...(expectedVersions && Object.keys(expectedVersions).length > 0
              ? { expected_versions: expectedVersions }
              : {}),
          };
          if (authoritativeWire) {
            nextPreImage = authoritativeWire;
            nextOptimisticImage = authoritativeWire;
          }
        }
      } else {
        // plan.dates.materialize (or other repreviewable structural command)
        nextPayload = {
          ...oldPayload,
          rule_set_version: targetRuleSetVersion,
          preview_input_hash: nextPreviewHash,
          preview_token:
            params.updatedPreviewToken !== undefined
              ? params.updatedPreviewToken
              : typeof freshImpact?.preview_token === "string"
                ? freshImpact.preview_token
                : null,
          ...(params.updatedResolutions !== undefined
            ? { resolutions: params.updatedResolutions }
            : {}),
          ...(params.confirmHardBookingNeedsReview !== undefined
            ? { confirm_hard_booking_needs_review: params.confirmHardBookingNeedsReview }
            : {}),
          ...(params.updatedExpectedVersions !== undefined
            ? { expected_versions: params.updatedExpectedVersions }
            : {}),
        };
      }

      await tx.runAsync(
        "UPDATE sync_conflicts SET resolution_status = 'RESOLVED' WHERE operation_id = ?",
        params.operationId
      );
      await tx.runAsync(
        "DELETE FROM local_structure_preimages WHERE operation_id = ?",
        params.operationId
      );
      if (
        nextPreImage &&
        nextOptimisticImage &&
        (existingOp.entity_type === "candidate_route" || existingOp.entity_type === "trip_plan")
      ) {
        await tx.runAsync(
          "INSERT INTO local_structure_preimages " +
            "(operation_id, entity_type, entity_id, scope_id, base_revision, rule_set_version, " +
            "preview_input_hash, pre_image_json, optimistic_image_json, created_at) " +
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
          params.replacementOperationId,
          existingOp.entity_type,
          existingOp.entity_id,
          existingOp.scope_id,
          currentServerRev,
          targetRuleSetVersion,
          nextPreviewHash,
          JSON.stringify(nextPreImage),
          JSON.stringify(nextOptimisticImage),
          params.clientCreatedAtIso
        );
      }

      await tx.runAsync(
        "UPDATE pending_operations " +
          "SET operation_id = ?, base_version = ?, payload_json = ?, client_created_at = ?, " +
          "status = 'PENDING', error_code = NULL, error_detail = NULL, retry_count = 0 " +
          "WHERE seq = ?",
        params.replacementOperationId,
        currentServerRev,
        JSON.stringify(nextPayload),
        params.clientCreatedAtIso,
        existingOp.seq
      );

      const updated = await tx.getFirstAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE seq = ?`,
        existingOp.seq
      );
      if (!updated) {
        throw new Error("Failed to read updated pending operation after repreview reapply.");
      }
      return mapPendingRow(updated);
    });
  }

  async listScopes(tx: EncryptedSqliteAdapter = this.db): Promise<EntitlementScopeRecord[]> {
    return tx.getAllAsync<EntitlementScopeRecord>(
      "SELECT scope_id, scope_version, key_epoch, status, key_locked, updated_at " +
        "FROM entitlement_scopes ORDER BY scope_id ASC"
    );
  }

  async isScopeAccessible(scopeId: string): Promise<boolean> {
    const row = await this.db.getFirstAsync<{ status: string; key_locked: number }>(
      "SELECT status, key_locked FROM entitlement_scopes WHERE scope_id = ?",
      scopeId
    );
    if (!row) {
      return true;
    }
    return row.status === "ACTIVE" && row.key_locked === 0;
  }

  async findActiveScopesMissingFrom(
    authorizedSet: ReadonlySet<string>
  ): Promise<EntitlementScopeRecord[]> {
    const prior = await this.listScopes();
    return prior.filter(
      (scope) =>
        !authorizedSet.has(scope.scope_id) &&
        (scope.status !== "REVOKED" || scope.key_locked === 0)
    );
  }

  async getScopesMissingFromAuthorized(authorizedScopeIds: readonly string[]): Promise<string[]> {
    const missing = await this.findActiveScopesMissingFrom(new Set(authorizedScopeIds));
    return missing.map((scope) => scope.scope_id);
  }

  async hasUnpurgedRevokedScopes(authorizedScopeIds: readonly string[]): Promise<boolean> {
    const authorized = new Set(authorizedScopeIds);
    const prior = await this.listScopes();
    return prior.some(
      (scope) =>
        !authorized.has(scope.scope_id) &&
        (scope.status !== "REVOKED" || scope.key_locked === 0)
    );
  }

  async listRawServerTrips(): Promise<TripResponseDto[]> {
    return this.db.getAllAsync<RawServerTripRow>(
      "SELECT id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
        "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
        "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at " +
        "FROM server_trips ORDER BY id ASC"
    );
  }

  /**
   * Immediately locks revoked scopes (`key_locked = 1, status = 'REVOKED'`) before cryptographic
   * scope DEK erasure runs, ensuring UI queries never surface revoked scope data mid-wipe.
   */
  async lockRevokedScopes(events: readonly EntitlementEventResponseDto[]): Promise<string[]> {
    const revoked = events.filter((ev) => ev.status === "REVOKED");
    if (revoked.length === 0) {
      return [];
    }
    await this.db.withTransactionAsync(async (tx) => {
      for (const ev of revoked) {
        await tx.runAsync(
          "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
            "VALUES (?, ?, ?, 'REVOKED', 1, ?) " +
            "ON CONFLICT(scope_id) DO UPDATE SET " +
            "scope_version = excluded.scope_version, " +
            "key_epoch = excluded.key_epoch, " +
            "status = 'REVOKED', " +
            "key_locked = 1, " +
            "updated_at = excluded.updated_at",
          ev.scope_id,
          ev.scope_version,
          ev.key_epoch,
          ev.occurred_at
        );
      }
    });
    return [...new Set(revoked.map((ev) => ev.scope_id))];
  }

  private async upsertServerTripInTx(
    tx: EncryptedSqliteAdapter,
    trip: RawServerTripRow
  ): Promise<void> {
    const existing = await tx.getFirstAsync<{ version: number; deleted_at: string | null }>(
      "SELECT version, deleted_at FROM server_trips WHERE id = ?",
      trip.id
    );
    if (existing) {
      if (existing.version > trip.version) {
        return;
      }
      if (
        existing.deleted_at !== null &&
        trip.deleted_at === null &&
        existing.version >= trip.version
      ) {
        return;
      }
    }
    await tx.runAsync(
      "INSERT INTO server_trips " +
        "(id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
        "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
        "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET " +
        "scope_id = excluded.scope_id, " +
        "mode = excluded.mode, " +
        "status = excluded.status, " +
        "title = excluded.title, " +
        "destination_summary = excluded.destination_summary, " +
        "notes = excluded.notes, " +
        "base_currency = excluded.base_currency, " +
        "currency_registry_version = excluded.currency_registry_version, " +
        "expected_travelers = excluded.expected_travelers, " +
        "start_timezone = excluded.start_timezone, " +
        "end_timezone = excluded.end_timezone, " +
        "start_at_utc = excluded.start_at_utc, " +
        "end_at_utc = excluded.end_at_utc, " +
        "version = excluded.version, " +
        "deleted_at = excluded.deleted_at, " +
        "created_at = excluded.created_at, " +
        "updated_at = excluded.updated_at",
      trip.id,
      trip.scope_id,
      trip.mode,
      trip.status,
      trip.title,
      trip.destination_summary,
      trip.notes,
      trip.base_currency,
      trip.currency_registry_version,
      trip.expected_travelers,
      trip.start_timezone,
      trip.end_timezone,
      trip.start_at_utc,
      trip.end_at_utc,
      trip.version,
      trip.deleted_at,
      trip.created_at,
      trip.updated_at
    );
  }

  private async upsertServerCandidateRouteInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly id: string;
      readonly scopeId: string;
      readonly version: number;
      readonly deletedAt: string | null;
      readonly snapshot: Readonly<Record<string, unknown>>;
      readonly fallbackTimestamp: string;
    }
  ): Promise<void> {
    const existing = await tx.getFirstAsync<{
      version: number;
      deleted_at: string | null;
      trip_id: string;
      created_at: string;
    }>(
      "SELECT version, deleted_at, trip_id, created_at FROM server_candidate_routes WHERE id = ?",
      params.id
    );
    if (existing) {
      if (existing.version > params.version) {
        return;
      }
      if (
        existing.deleted_at !== null &&
        params.deletedAt === null &&
        existing.version >= params.version
      ) {
        return;
      }
    }
    const tripId =
      typeof params.snapshot.trip_id === "string"
        ? params.snapshot.trip_id
        : (existing?.trip_id ?? extractTripIdFromScopeId(params.scopeId) ?? "");
    const title = typeof params.snapshot.title === "string" ? params.snapshot.title : "";
    const isAnchor = params.snapshot.is_anchor === true ? 1 : 0;
    const createdAt =
      typeof params.snapshot.created_at === "string"
        ? params.snapshot.created_at
        : (existing?.created_at ?? params.fallbackTimestamp);
    const updatedAt =
      typeof params.snapshot.updated_at === "string"
        ? params.snapshot.updated_at
        : params.fallbackTimestamp;

    await tx.runAsync(
      "INSERT INTO server_candidate_routes " +
        "(id, trip_id, scope_id, title, is_anchor, version, deleted_at, created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET " +
        "trip_id = excluded.trip_id, " +
        "scope_id = excluded.scope_id, " +
        "title = excluded.title, " +
        "is_anchor = excluded.is_anchor, " +
        "version = excluded.version, " +
        "deleted_at = excluded.deleted_at, " +
        "created_at = excluded.created_at, " +
        "updated_at = excluded.updated_at, " +
        "payload_json = excluded.payload_json",
      params.id,
      tripId,
      params.scopeId,
      title,
      isAnchor,
      params.version,
      params.deletedAt,
      createdAt,
      updatedAt,
      JSON.stringify(params.snapshot)
    );
  }

  private async upsertServerTripPlanInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly id: string;
      readonly scopeId: string;
      readonly planRevision: number;
      readonly snapshot: Readonly<Record<string, unknown>>;
      readonly fallbackTimestamp: string;
    }
  ): Promise<void> {
    const existing = await tx.getFirstAsync<{
      plan_revision: number;
      trip_id: string;
      created_at: string;
    }>(
      "SELECT plan_revision, trip_id, created_at FROM server_trip_plans WHERE id = ?",
      params.id
    );
    if (existing && existing.plan_revision > params.planRevision) {
      return;
    }
    const tripId =
      typeof params.snapshot.trip_id === "string"
        ? params.snapshot.trip_id
        : (existing?.trip_id ?? extractTripIdFromScopeId(params.scopeId) ?? "");
    const ruleSetVersion =
      typeof params.snapshot.rule_set_version === "string"
        ? params.snapshot.rule_set_version
        : "route-rules/v1";
    const createdAt =
      typeof params.snapshot.created_at === "string"
        ? params.snapshot.created_at
        : (existing?.created_at ?? params.fallbackTimestamp);
    const updatedAt =
      typeof params.snapshot.updated_at === "string"
        ? params.snapshot.updated_at
        : params.fallbackTimestamp;

    await tx.runAsync(
      "INSERT INTO server_trip_plans " +
        "(id, trip_id, scope_id, plan_revision, rule_set_version, created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET " +
        "trip_id = excluded.trip_id, " +
        "scope_id = excluded.scope_id, " +
        "plan_revision = excluded.plan_revision, " +
        "rule_set_version = excluded.rule_set_version, " +
        "created_at = excluded.created_at, " +
        "updated_at = excluded.updated_at, " +
        "payload_json = excluded.payload_json",
      params.id,
      tripId,
      params.scopeId,
      params.planRevision,
      ruleSetVersion,
      createdAt,
      updatedAt,
      JSON.stringify(params.snapshot)
    );
  }

  private async upsertServerTripBudgetInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly id: string;
      readonly scopeId: string;
      readonly version: number;
      readonly snapshot: Readonly<Record<string, unknown>>;
      readonly fallbackTimestamp: string;
    }
  ): Promise<void> {
    const existing = await tx.getFirstAsync<{
      version: number;
      trip_id: string;
      created_at: string;
    }>(
      "SELECT version, trip_id, created_at FROM server_trip_budgets WHERE id = ?",
      params.id
    );
    if (existing && existing.version > params.version) {
      return;
    }
    const tripId =
      typeof params.snapshot.trip_id === "string"
        ? params.snapshot.trip_id
        : (existing?.trip_id ?? extractTripIdFromScopeId(params.scopeId) ?? "");
    const baselineStatus =
      typeof params.snapshot.initial_target_budget_status === "string"
        ? params.snapshot.initial_target_budget_status
        : "UNSET";
    const forecastRevision =
      typeof params.snapshot.forecast_revision === "number"
        ? params.snapshot.forecast_revision
        : 1;
    const createdAt =
      typeof params.snapshot.created_at === "string"
        ? params.snapshot.created_at
        : (existing?.created_at ?? params.fallbackTimestamp);
    const updatedAt =
      typeof params.snapshot.updated_at === "string"
        ? params.snapshot.updated_at
        : params.fallbackTimestamp;

    await tx.runAsync(
      "INSERT INTO server_trip_budgets " +
        "(id, trip_id, scope_id, initial_target_budget_status, forecast_revision, version, " +
        "created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET " +
        "trip_id = excluded.trip_id, " +
        "scope_id = excluded.scope_id, " +
        "initial_target_budget_status = excluded.initial_target_budget_status, " +
        "forecast_revision = excluded.forecast_revision, " +
        "version = excluded.version, " +
        "created_at = excluded.created_at, " +
        "updated_at = excluded.updated_at, " +
        "payload_json = excluded.payload_json",
      params.id,
      tripId,
      params.scopeId,
      baselineStatus,
      forecastRevision,
      params.version,
      createdAt,
      updatedAt,
      JSON.stringify(params.snapshot)
    );
  }

  private async upsertServerPlaceInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly id: string;
      readonly version: number;
      readonly deletedAt: string | null;
      readonly snapshot: Readonly<Record<string, unknown>>;
      readonly fallbackTimestamp: string;
    }
  ): Promise<void> {
    const existing = await tx.getFirstAsync<{
      version: number;
      deleted_at: string | null;
      created_at: string;
    }>("SELECT version, deleted_at, created_at FROM server_places WHERE id = ?", params.id);
    if (existing) {
      if (existing.version > params.version) {
        return;
      }
      if (
        existing.deleted_at !== null &&
        params.deletedAt === null &&
        existing.version >= params.version
      ) {
        return;
      }
    }
    const createdAt =
      typeof params.snapshot.created_at === "string"
        ? params.snapshot.created_at
        : (existing?.created_at ?? params.fallbackTimestamp);
    const updatedAt =
      typeof params.snapshot.updated_at === "string"
        ? params.snapshot.updated_at
        : params.fallbackTimestamp;

    await tx.runAsync(
      "INSERT INTO server_places " +
        "(id, display_name, normalized_name, city, city_key, country_code, source_type, " +
        "is_verified, version, deleted_at, created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET " +
        "display_name = excluded.display_name, " +
        "normalized_name = excluded.normalized_name, " +
        "city = excluded.city, " +
        "city_key = excluded.city_key, " +
        "country_code = excluded.country_code, " +
        "source_type = excluded.source_type, " +
        "is_verified = excluded.is_verified, " +
        "version = excluded.version, " +
        "deleted_at = excluded.deleted_at, " +
        "created_at = excluded.created_at, " +
        "updated_at = excluded.updated_at, " +
        "payload_json = excluded.payload_json",
      params.id,
      typeof params.snapshot.display_name === "string" ? params.snapshot.display_name : "",
      typeof params.snapshot.normalized_name === "string" ? params.snapshot.normalized_name : "",
      typeof params.snapshot.city === "string" ? params.snapshot.city : "",
      typeof params.snapshot.city_key === "string" ? params.snapshot.city_key : "",
      typeof params.snapshot.country_code === "string" ? params.snapshot.country_code : "",
      typeof params.snapshot.source_type === "string" ? params.snapshot.source_type : "MANUAL_USER",
      params.snapshot.is_verified === true ? 1 : 0,
      params.version,
      params.deletedAt,
      createdAt,
      updatedAt,
      JSON.stringify(params.snapshot)
    );
  }

  private async upsertServerWishlistItemInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly id: string;
      readonly scopeId: string;
      readonly version: number;
      readonly deletedAt: string | null;
      readonly snapshot: Readonly<Record<string, unknown>>;
      readonly fallbackTimestamp: string;
    }
  ): Promise<void> {
    const existing = await tx.getFirstAsync<{
      version: number;
      deleted_at: string | null;
      trip_id: string;
      created_at: string;
    }>(
      "SELECT version, deleted_at, trip_id, created_at FROM server_wishlist_items WHERE id = ?",
      params.id
    );
    if (existing) {
      if (existing.version > params.version) {
        return;
      }
      if (
        existing.deleted_at !== null &&
        params.deletedAt === null &&
        existing.version >= params.version
      ) {
        return;
      }
    }
    const tripId =
      typeof params.snapshot.trip_id === "string"
        ? params.snapshot.trip_id
        : (existing?.trip_id ?? extractTripIdFromScopeId(params.scopeId) ?? "");
    const createdAt =
      typeof params.snapshot.created_at === "string"
        ? params.snapshot.created_at
        : (existing?.created_at ?? params.fallbackTimestamp);
    const updatedAt =
      typeof params.snapshot.updated_at === "string"
        ? params.snapshot.updated_at
        : params.fallbackTimestamp;

    await tx.runAsync(
      "INSERT INTO server_wishlist_items " +
        "(id, trip_id, scope_id, place_id, city_key, priority, version, deleted_at, " +
        "created_at, updated_at, payload_json) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET " +
        "trip_id = excluded.trip_id, " +
        "scope_id = excluded.scope_id, " +
        "place_id = excluded.place_id, " +
        "city_key = excluded.city_key, " +
        "priority = excluded.priority, " +
        "version = excluded.version, " +
        "deleted_at = excluded.deleted_at, " +
        "created_at = excluded.created_at, " +
        "updated_at = excluded.updated_at, " +
        "payload_json = excluded.payload_json",
      params.id,
      tripId,
      params.scopeId,
      typeof params.snapshot.place_id === "string" ? params.snapshot.place_id : null,
      typeof params.snapshot.city_key === "string" ? params.snapshot.city_key : "",
      typeof params.snapshot.priority === "string" ? params.snapshot.priority : "BACKUP",
      params.version,
      params.deletedAt,
      createdAt,
      updatedAt,
      JSON.stringify(params.snapshot)
    );
  }

  private async upsertServerEntityInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly entityType: SyncEntityType;
      readonly entityId: string;
      readonly scopeId: string;
      readonly version: number;
      readonly deletedAt: string | null;
      readonly snapshot: Readonly<Record<string, unknown>>;
      readonly fallbackTimestamp: string;
    }
  ): Promise<void> {
    if (params.entityType === "trip") {
      if (isTripPayload(params.snapshot)) {
        await this.upsertServerTripInTx(tx, normalizeServerTrip(params.snapshot));
      } else if (params.deletedAt !== null) {
        const existing = await tx.getFirstAsync<RawServerTripRow>(
          "SELECT id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
            "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
            "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at " +
            "FROM server_trips WHERE id = ?",
          params.entityId
        );
        await this.upsertServerTripInTx(tx, {
          id: params.entityId,
          scope_id: params.scopeId,
          mode: "SOLO",
          status: existing?.status ?? "CANCELLED",
          title: existing?.title ?? "[deleted]",
          destination_summary: existing?.destination_summary ?? "[deleted]",
          notes: "",
          base_currency: existing?.base_currency ?? "USD",
          currency_registry_version:
            existing?.currency_registry_version ?? DEFAULT_CURRENCY_REGISTRY_VERSION,
          expected_travelers: existing?.expected_travelers ?? 1,
          start_timezone: null,
          end_timezone: null,
          start_at_utc: null,
          end_at_utc: null,
          version: params.version,
          deleted_at: params.deletedAt,
          created_at: existing?.created_at ?? params.fallbackTimestamp,
          updated_at:
            typeof params.snapshot.updated_at === "string"
              ? params.snapshot.updated_at
              : params.fallbackTimestamp,
        });
      }
      return;
    }
    if (params.entityType === "candidate_route") {
      await this.upsertServerCandidateRouteInTx(tx, {
        id: params.entityId,
        scopeId: params.scopeId,
        version: params.version,
        deletedAt: params.deletedAt,
        snapshot: params.snapshot,
        fallbackTimestamp: params.fallbackTimestamp,
      });
      return;
    }
    if (params.entityType === "trip_plan") {
      await this.upsertServerTripPlanInTx(tx, {
        id: params.entityId,
        scopeId: params.scopeId,
        planRevision: params.version,
        snapshot: params.snapshot,
        fallbackTimestamp: params.fallbackTimestamp,
      });
      return;
    }
    if (params.entityType === "trip_budget") {
      await this.upsertServerTripBudgetInTx(tx, {
        id: params.entityId,
        scopeId: params.scopeId,
        version: params.version,
        snapshot: params.snapshot,
        fallbackTimestamp: params.fallbackTimestamp,
      });
      return;
    }
    if (params.entityType === "place") {
      await this.upsertServerPlaceInTx(tx, {
        id: params.entityId,
        version: params.version,
        deletedAt: params.deletedAt,
        snapshot: params.snapshot,
        fallbackTimestamp: params.fallbackTimestamp,
      });
      return;
    }
    await this.upsertServerWishlistItemInTx(tx, {
      id: params.entityId,
      scopeId: params.scopeId,
      version: params.version,
      deletedAt: params.deletedAt,
      snapshot: params.snapshot,
      fallbackTimestamp: params.fallbackTimestamp,
    });
  }

  private async upsertServerBundleInTx(
    tx: EncryptedSqliteAdapter,
    bundle: ServerBundleDto,
    fallbackTimestamp: string
  ): Promise<void> {
    if (bundle.trip && isTripPayload(bundle.trip)) {
      await this.upsertServerTripInTx(tx, normalizeServerTrip(bundle.trip));
    }
    if (bundle.candidate_route && typeof bundle.candidate_route === "object") {
      const r = bundle.candidate_route;
      if (typeof r.id === "string" && typeof r.scope_id === "string") {
        await this.upsertServerCandidateRouteInTx(tx, {
          id: r.id,
          scopeId: r.scope_id,
          version: readEntityVersionFromSnapshot("candidate_route", r) ?? 1,
          deletedAt: typeof r.deleted_at === "string" ? r.deleted_at : null,
          snapshot: r,
          fallbackTimestamp,
        });
      }
    }
    if (bundle.trip_plan && typeof bundle.trip_plan === "object") {
      const p = bundle.trip_plan;
      if (typeof p.id === "string" && typeof p.scope_id === "string") {
        await this.upsertServerTripPlanInTx(tx, {
          id: p.id,
          scopeId: p.scope_id,
          planRevision: readEntityVersionFromSnapshot("trip_plan", p) ?? 1,
          snapshot: p,
          fallbackTimestamp,
        });
      }
    }
    if (bundle.trip_budget && typeof bundle.trip_budget === "object") {
      const b = bundle.trip_budget;
      if (typeof b.id === "string" && typeof b.scope_id === "string") {
        await this.upsertServerTripBudgetInTx(tx, {
          id: b.id,
          scopeId: b.scope_id,
          version: readEntityVersionFromSnapshot("trip_budget", b) ?? 1,
          snapshot: b,
          fallbackTimestamp,
        });
      }
    }
  }

  /**
   * Rebases ONLY the earliest dependent `PENDING` operation targeting `(entityType, entityId)` to
   * the exact `committedVersion` of the just-acknowledged operation. Structural commands that
   * already carry an explicit `base_version >= 1` bound to a JCS `preview_input_hash` are NOT
   * silently mutated so drift triggers `409 REPREVIEW_REQUIRED` cleanly.
   */
  private async rebaseNextPendingOpInTx(
    tx: EncryptedSqliteAdapter,
    entityType: SyncEntityType,
    entityId: string,
    committedVersion: number,
    excludeOperationId?: string
  ): Promise<void> {
    const nextOp = excludeOperationId
      ? await tx.getFirstAsync<{
          seq: number;
          base_version: number | null;
          command_type: SyncCommandType;
        }>(
          "SELECT seq, base_version, command_type FROM pending_operations " +
            "WHERE entity_type = ? AND entity_id = ? AND status = 'PENDING' AND operation_id != ? " +
            "ORDER BY seq ASC LIMIT 1",
          entityType,
          entityId,
          excludeOperationId
        )
      : await tx.getFirstAsync<{
          seq: number;
          base_version: number | null;
          command_type: SyncCommandType;
        }>(
          "SELECT seq, base_version, command_type FROM pending_operations " +
            "WHERE entity_type = ? AND entity_id = ? AND status = 'PENDING' ORDER BY seq ASC LIMIT 1",
          entityType,
          entityId
        );
    if (!nextOp) {
      return;
    }
    if (
      STRUCTURAL_HASH_BOUND_COMMANDS.has(nextOp.command_type) &&
      nextOp.base_version !== null &&
      nextOp.base_version >= 1
    ) {
      return;
    }
    if (nextOp.base_version === null || nextOp.base_version < committedVersion) {
      await tx.runAsync(
        "UPDATE pending_operations SET base_version = ? WHERE seq = ?",
        committedVersion,
        nextOp.seq
      );
    }
  }

  private async finalizeReconciledPullOriginInTx(
    tx: EncryptedSqliteAdapter,
    row: RawReconciledPullOriginRow
  ): Promise<void> {
    await tx.runAsync(
      "DELETE FROM local_structure_preimages WHERE operation_id = ?",
      row.operation_id
    );
    await tx.runAsync(
      "DELETE FROM pending_operations WHERE operation_id = ?",
      row.operation_id
    );
    await tx.runAsync(
      "DELETE FROM reconciled_pull_origins WHERE operation_id = ?",
      row.operation_id
    );

    const targets = parseJsonRecord(row.reconciled_targets_json) ?? {};
    for (const [key, versionVal] of Object.entries(targets)) {
      const sep = key.indexOf(":");
      if (
        sep <= 0 ||
        typeof versionVal !== "number" ||
        !Number.isInteger(versionVal) ||
        versionVal < 1
      ) {
        continue;
      }
      const entityType = key.slice(0, sep);
      const entityId = key.slice(sep + 1);
      if (isSyncEntityType(entityType) && entityId.length > 0) {
        await this.rebaseNextPendingOpInTx(tx, entityType, entityId, versionVal);
      }
    }
  }

  private async finalizeReconciledPullOriginsBeforeXidInTx(
    tx: EncryptedSqliteAdapter,
    currentXid: bigint
  ): Promise<void> {
    if (currentXid <= 0n) {
      return;
    }
    const rows = await tx.getAllAsync<RawReconciledPullOriginRow>(
      `SELECT ${RECONCILED_ORIGIN_SELECT_COLUMNS} FROM reconciled_pull_origins ORDER BY seq ASC`
    );
    for (const row of rows) {
      if (row.commit_xid === SNAPSHOT_AWAITING_REPLAY_XID) {
        continue;
      }
      let rowXid = 0n;
      try {
        rowXid = BigInt(row.commit_xid);
      } catch {
        rowXid = 0n;
      }
      if (rowXid < currentXid) {
        await this.finalizeReconciledPullOriginInTx(tx, row);
      }
    }
  }

  private async restoreIncompletePullOriginsAfterSnapshotInTx(
    tx: EncryptedSqliteAdapter
  ): Promise<void> {
    const origins = await tx.getAllAsync<RawReconciledPullOriginRow>(
      `SELECT ${RECONCILED_ORIGIN_SELECT_COLUMNS} FROM reconciled_pull_origins ORDER BY seq ASC`
    );
    for (const origin of origins) {
      const stillPending = await tx.getFirstAsync<{ operation_id: string }>(
        "SELECT operation_id FROM pending_operations WHERE operation_id = ?",
        origin.operation_id
      );
      let retainedForReplay = Boolean(stillPending);
      if (!stillPending) {
        const reconciledTargets = parseJsonRecord(origin.reconciled_targets_json) ?? {};
        const downstream = await tx.getAllAsync<{
          entity_type: SyncEntityType;
          entity_id: string;
          base_version: number | null;
        }>(
          "SELECT entity_type, entity_id, base_version FROM pending_operations " +
            "WHERE scope_id = ? AND seq > ? AND status = 'PENDING'",
          origin.scope_id,
          origin.seq
        );
        const needsReplayForDependent = downstream.some(
          (dep) =>
            dep.base_version === null ||
            !Object.prototype.hasOwnProperty.call(
              reconciledTargets,
              `${dep.entity_type}:${dep.entity_id}`
            )
        );
        if (needsReplayForDependent) {
          retainedForReplay = true;
          await tx.runAsync(
            "INSERT OR IGNORE INTO pending_operations " +
              "(seq, operation_id, entity_type, entity_id, scope_id, command_type, " +
              "sync_protocol_version, base_version, payload_json, client_created_at, " +
              "status, error_code, error_detail, retry_count) " +
              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', NULL, NULL, 0)",
            origin.seq,
            origin.operation_id,
            origin.entity_type,
            origin.entity_id,
            origin.scope_id,
            origin.command_type,
            origin.sync_protocol_version,
            origin.base_version,
            origin.payload_json,
            origin.client_created_at
          );
        }
      }

      if (retainedForReplay) {
        // Because this origin already committed before the snapshot cursor, every affected entity
        // is now present in the snapshot's authoritative `server_*` tables. Retain its marker
        // with `SNAPSHOT_AWAITING_REPLAY` so reads/writes never project it a second time while
        // deferred replay awaits connectivity, yet future pulls never drop it before ACK replay.
        const mergedTargets = {
          ...(parseJsonRecord(origin.reconciled_targets_json) ?? {}),
          "*": 1,
        };
        await tx.runAsync(
          "UPDATE reconciled_pull_origins SET commit_xid = ?, reconciled_targets_json = ? " +
            "WHERE operation_id = ?",
          SNAPSHOT_AWAITING_REPLAY_XID,
          JSON.stringify(mergedTargets),
          origin.operation_id
        );
      } else {
        await tx.runAsync(
          "DELETE FROM reconciled_pull_origins WHERE operation_id = ?",
          origin.operation_id
        );
      }
    }
  }

  private async purgeRevokedScopeInTx(
    tx: EncryptedSqliteAdapter,
    params: {
      readonly scopeId: string;
      readonly scopeVersion: number;
      readonly keyEpoch: number;
      readonly occurredAt: string;
    }
  ): Promise<void> {
    await tx.runAsync(
      "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
        "VALUES (?, ?, ?, 'REVOKED', 1, ?) " +
        "ON CONFLICT(scope_id) DO UPDATE SET " +
        "scope_version = excluded.scope_version, " +
        "key_epoch = excluded.key_epoch, " +
        "status = 'REVOKED', " +
        "key_locked = 1, " +
        "updated_at = excluded.updated_at",
      params.scopeId,
      params.scopeVersion,
      params.keyEpoch,
      params.occurredAt
    );
    await tx.runAsync("DELETE FROM server_trips WHERE scope_id = ?", params.scopeId);
    await tx.runAsync("DELETE FROM staging_snapshot_trips WHERE scope_id = ?", params.scopeId);
    await tx.runAsync("DELETE FROM server_candidate_routes WHERE scope_id = ?", params.scopeId);
    await tx.runAsync(
      "DELETE FROM staging_snapshot_candidate_routes WHERE scope_id = ?",
      params.scopeId
    );
    await tx.runAsync("DELETE FROM server_trip_plans WHERE scope_id = ?", params.scopeId);
    await tx.runAsync(
      "DELETE FROM staging_snapshot_trip_plans WHERE scope_id = ?",
      params.scopeId
    );
    await tx.runAsync("DELETE FROM server_trip_budgets WHERE scope_id = ?", params.scopeId);
    await tx.runAsync(
      "DELETE FROM staging_snapshot_trip_budgets WHERE scope_id = ?",
      params.scopeId
    );
    await tx.runAsync("DELETE FROM server_wishlist_items WHERE scope_id = ?", params.scopeId);
    await tx.runAsync(
      "DELETE FROM staging_snapshot_wishlist_items WHERE scope_id = ?",
      params.scopeId
    );
    await tx.runAsync(
      "DELETE FROM local_structure_preimages WHERE scope_id = ?",
      params.scopeId
    );
    await tx.runAsync(
      "DELETE FROM reconciled_pull_origins WHERE scope_id = ?",
      params.scopeId
    );
    await tx.runAsync("DELETE FROM sync_conflicts WHERE scope_id = ?", params.scopeId);
    await tx.runAsync("DELETE FROM pending_operations WHERE scope_id = ?", params.scopeId);
  }

  private async applyEntitlementEventsInTx(
    tx: EncryptedSqliteAdapter,
    events: readonly EntitlementEventResponseDto[],
    nextControlCursor: string
  ): Promise<string[]> {
    const revokedScopeIds: string[] = [];
    for (const ev of events) {
      if (ev.status === "REVOKED") {
        await this.purgeRevokedScopeInTx(tx, {
          scopeId: ev.scope_id,
          scopeVersion: ev.scope_version,
          keyEpoch: ev.key_epoch,
          occurredAt: ev.occurred_at,
        });
        revokedScopeIds.push(ev.scope_id);
      } else {
        await tx.runAsync(
          "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
            "VALUES (?, ?, ?, 'ACTIVE', 0, ?) " +
            "ON CONFLICT(scope_id) DO UPDATE SET " +
            "scope_version = excluded.scope_version, " +
            "key_epoch = excluded.key_epoch, " +
            "status = 'ACTIVE', " +
            "key_locked = 0, " +
            "updated_at = excluded.updated_at " +
            "WHERE excluded.scope_version >= entitlement_scopes.scope_version",
          ev.scope_id,
          ev.scope_version,
          ev.key_epoch,
          ev.occurred_at
        );
      }
    }
    const current = await this.getControlCursor(tx);
    if (isValidBareCursor(nextControlCursor) && compareCursor(nextControlCursor, current) > 0) {
      await this.setMeta("control_cursor", nextControlCursor, tx);
    }
    return [...new Set(revokedScopeIds)];
  }

  async applyCommandAck(params: {
    readonly operationId: string;
    readonly serverTrip: TripResponseDto;
    readonly entityType?: SyncEntityType | null;
    readonly entityId?: string;
    /**
     * Exact server version committed by `operationId` (`ack.version`). On idempotent replay after
     * a lost ACK, live snapshots may be newer due to another device's intervening edit; rebasing
     * dependent operations MUST use each entity's exact `committed_version` so conflicts trigger
     * `409` instead of silently overwriting newer server changes.
     */
    readonly committedVersion?: number;
    readonly affectedEntities?: readonly AffectedEntityAckResponseDto[] | null;
  }): Promise<void> {
    const normalizedTrip = normalizeServerTrip(params.serverTrip);
    const primaryType: SyncEntityType =
      params.entityType && isSyncEntityType(params.entityType) ? params.entityType : "trip";
    const primaryEntityId = params.entityId ?? normalizedTrip.id;
    const primaryRebaseVersion = params.committedVersion ?? normalizedTrip.version;

    await this.db.withTransactionAsync(async (tx) => {
      const scopeRow = await tx.getFirstAsync<{ status: string; key_locked: number }>(
        "SELECT status, key_locked FROM entitlement_scopes WHERE scope_id = ?",
        normalizedTrip.scope_id
      );
      if (scopeRow && (scopeRow.status === "REVOKED" || scopeRow.key_locked === 1)) {
        await tx.runAsync(
          "DELETE FROM local_structure_preimages WHERE operation_id = ?",
          params.operationId
        );
        await tx.runAsync(
          "DELETE FROM pending_operations WHERE operation_id = ?",
          params.operationId
        );
        return;
      }

      await this.upsertServerTripInTx(tx, normalizedTrip);
      if (!scopeRow) {
        await tx.runAsync(
          "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
            "VALUES (?, 1, 1, 'ACTIVE', 0, ?)",
          normalizedTrip.scope_id,
          normalizedTrip.updated_at
        );
      }

      const rebasedTargets: Array<{
        readonly entityType: SyncEntityType;
        readonly entityId: string;
        readonly committedVersion: number;
      }> = [];

      if (params.affectedEntities && params.affectedEntities.length > 0) {
        for (const aff of params.affectedEntities) {
          const affScope = await tx.getFirstAsync<{ status: string; key_locked: number }>(
            "SELECT status, key_locked FROM entitlement_scopes WHERE scope_id = ?",
            aff.scope_id
          );
          if (affScope && (affScope.status === "REVOKED" || affScope.key_locked === 1)) {
            continue;
          }
          const snapshotVersion =
            readEntityVersionFromSnapshot(aff.entity_type, aff.snapshot) ?? aff.committed_version;
          await this.upsertServerEntityInTx(tx, {
            entityType: aff.entity_type,
            entityId: aff.entity_id,
            scopeId: aff.scope_id,
            version: snapshotVersion,
            deletedAt:
              aff.deleted_at ??
              (typeof aff.snapshot.deleted_at === "string" ? aff.snapshot.deleted_at : null),
            snapshot: aff.snapshot,
            fallbackTimestamp: normalizedTrip.updated_at,
          });
          rebasedTargets.push({
            entityType: aff.entity_type,
            entityId: aff.entity_id,
            committedVersion: aff.committed_version,
          });
        }
      } else {
        rebasedTargets.push({
          entityType: primaryType,
          entityId: primaryEntityId,
          committedVersion: primaryRebaseVersion,
        });
      }

      await tx.runAsync(
        "DELETE FROM local_structure_preimages WHERE operation_id = ?",
        params.operationId
      );
      await tx.runAsync(
        "DELETE FROM reconciled_pull_origins WHERE operation_id = ?",
        params.operationId
      );
      await tx.runAsync(
        "DELETE FROM pending_operations WHERE operation_id = ?",
        params.operationId
      );

      for (const target of rebasedTargets) {
        await this.rebaseNextPendingOpInTx(
          tx,
          target.entityType,
          target.entityId,
          target.committedVersion
        );
      }
    });
  }

  async applyEntitlementControlEvents(
    events: readonly EntitlementEventResponseDto[],
    nextControlCursor: string
  ): Promise<string[]> {
    const current = await this.getControlCursor();
    if (
      events.length === 0 &&
      (!isValidBareCursor(nextControlCursor) || compareCursor(nextControlCursor, current) <= 0)
    ) {
      return [];
    }
    return this.db.withTransactionAsync((tx) =>
      this.applyEntitlementEventsInTx(tx, events, nextControlCursor)
    );
  }

  async applyPullBatch(params: {
    readonly entitlementEvents: readonly EntitlementEventResponseDto[];
    readonly nextControlCursor: string;
    readonly changes: readonly SyncChangeResponseDto[];
    readonly nextCursor: string;
    readonly hasMore?: boolean;
  }): Promise<{ readonly revokedScopeIds: string[] }> {
    const extractCommitXid = (cursorStr: string, fallbackCursor: string): bigint => {
      if (isValidCursor(cursorStr)) {
        return parseCursorTuple(cursorStr)[0];
      }
      if (isValidCursor(fallbackCursor)) {
        return parseCursorTuple(fallbackCursor)[0];
      }
      return 0n;
    };

    const revokedScopeIds = await this.db.withTransactionAsync(async (tx) => {
      // 1. Entitlement / revocation control stream ALWAYS runs before domain changes.
      const revoked = await this.applyEntitlementEventsInTx(
        tx,
        params.entitlementEvents,
        params.nextControlCursor
      );

      // 2. Apply domain changes for non-revoked scopes across all 6 v2 entity types.
      let touchedOrigins = false;
      for (const ch of params.changes) {
        const scope = await tx.getFirstAsync<{ status: string; key_locked: number }>(
          "SELECT status, key_locked FROM entitlement_scopes WHERE scope_id = ?",
          ch.scope_id
        );
        if (scope && (scope.status === "REVOKED" || scope.key_locked === 1)) {
          continue;
        }

        if (ch.entity_type === "trip") {
          if (ch.change_type === "UPSERT") {
            await this.upsertServerTripInTx(tx, coerceChangePayloadToTrip(ch));
          } else {
            const deletedAt =
              typeof ch.payload.deleted_at === "string" ? ch.payload.deleted_at : ch.occurred_at;
            await this.upsertServerEntityInTx(tx, {
              entityType: "trip",
              entityId: ch.entity_id,
              scopeId: ch.scope_id,
              version: ch.entity_version,
              deletedAt,
              snapshot: ch.payload,
              fallbackTimestamp: ch.occurred_at,
            });
          }
        } else {
          const deletedAt =
            ch.change_type === "TOMBSTONE"
              ? typeof ch.payload.deleted_at === "string"
                ? ch.payload.deleted_at
                : ch.occurred_at
              : typeof ch.payload.deleted_at === "string"
                ? ch.payload.deleted_at
                : null;
          await this.upsertServerEntityInTx(tx, {
            entityType: ch.entity_type,
            entityId: ch.entity_id,
            scopeId: ch.scope_id,
            version: ch.entity_version,
            deletedAt,
            snapshot: ch.payload,
            fallbackTimestamp: ch.occurred_at,
          });
        }

        const chXid = extractCommitXid(ch.cursor, params.nextCursor);
        if (chXid > 0n) {
          // PostgreSQL commits all sync_changes for one command under a single commit_xid;
          // advancing to a strictly greater xid guarantees all earlier origins are complete.
          await this.finalizeReconciledPullOriginsBeforeXidInTx(tx, chXid);
        }

        // Pull-before-ACK reconciliation across single- and multi-entity commands:
        // preserve full replayable command state in `reconciled_pull_origins` (and keep the
        // pending row in `pending_operations` while `hasMore === true`) until every affected
        // entity reconciles or a 410 snapshot safely replays the command to obtain exact
        // `affected_entities` committed versions.
        const targetKey = `${ch.entity_type}:${ch.entity_id}`;
        let matched = false;
        const persistedOrigin = await tx.getFirstAsync<RawReconciledPullOriginRow>(
          `SELECT ${RECONCILED_ORIGIN_SELECT_COLUMNS} FROM reconciled_pull_origins WHERE operation_id = ?`,
          ch.origin_operation_id
        );
        if (persistedOrigin) {
          matched = true;
          touchedOrigins = true;
          const targets = parseJsonRecord(persistedOrigin.reconciled_targets_json) ?? {};
          targets[targetKey] = ch.entity_version;
          await tx.runAsync(
            "UPDATE reconciled_pull_origins SET reconciled_targets_json = ?, reconciled_at = ? " +
              "WHERE operation_id = ?",
            JSON.stringify(targets),
            ch.occurred_at,
            ch.origin_operation_id
          );
          if (
            ch.entity_type === persistedOrigin.entity_type &&
            ch.entity_id === persistedOrigin.entity_id
          ) {
            await tx.runAsync(
              "DELETE FROM local_structure_preimages WHERE operation_id = ?",
              ch.origin_operation_id
            );
          }
        } else {
          const pendingMatch = await tx.getFirstAsync<RawPendingRow>(
            `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
            ch.origin_operation_id
          );
          if (pendingMatch) {
            matched = true;
            touchedOrigins = true;
            const initialTargets = JSON.stringify({ [targetKey]: ch.entity_version });
            await tx.runAsync(
              "INSERT INTO reconciled_pull_origins " +
                "(operation_id, seq, entity_type, entity_id, scope_id, command_type, " +
                "sync_protocol_version, base_version, payload_json, client_created_at, " +
                "commit_xid, reconciled_targets_json, reconciled_at) " +
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) " +
                "ON CONFLICT(operation_id) DO UPDATE SET " +
                "commit_xid = excluded.commit_xid, " +
                "reconciled_targets_json = excluded.reconciled_targets_json, " +
                "reconciled_at = excluded.reconciled_at",
              pendingMatch.operation_id,
              pendingMatch.seq,
              pendingMatch.entity_type,
              pendingMatch.entity_id,
              pendingMatch.scope_id,
              pendingMatch.command_type,
              pendingMatch.sync_protocol_version,
              pendingMatch.base_version,
              pendingMatch.payload_json,
              pendingMatch.client_created_at,
              chXid.toString(),
              initialTargets,
              ch.occurred_at
            );
            if (params.hasMore === true) {
              // Keep pending_operations intact while more pull pages remain so dependent ops
              // stay behind the barrier and 410 snapshot recovery can replay idempotently.
              if (
                ch.entity_type === pendingMatch.entity_type &&
                ch.entity_id === pendingMatch.entity_id
              ) {
                await tx.runAsync(
                  "DELETE FROM local_structure_preimages WHERE operation_id = ?",
                  ch.origin_operation_id
                );
              }
            } else if (params.hasMore === undefined) {
              await tx.runAsync(
                "DELETE FROM local_structure_preimages WHERE operation_id = ?",
                ch.origin_operation_id
              );
              await tx.runAsync(
                "DELETE FROM pending_operations WHERE operation_id = ?",
                ch.origin_operation_id
              );
            }
          }
        }
        if (matched) {
          await this.rebaseNextPendingOpInTx(
            tx,
            ch.entity_type,
            ch.entity_id,
            ch.entity_version,
            ch.origin_operation_id
          );
        }
      }

      if (params.hasMore === false) {
        const completedOrigins = await tx.getAllAsync<RawReconciledPullOriginRow>(
          `SELECT ${RECONCILED_ORIGIN_SELECT_COLUMNS} FROM reconciled_pull_origins WHERE commit_xid != ? ORDER BY seq ASC`,
          SNAPSHOT_AWAITING_REPLAY_XID
        );
        for (const row of completedOrigins) {
          await this.finalizeReconciledPullOriginInTx(tx, row);
        }
      } else if (params.hasMore === undefined && touchedOrigins) {
        await tx.runAsync(
          "DELETE FROM reconciled_pull_origins WHERE commit_xid != ? AND rowid NOT IN (" +
            "SELECT rowid FROM reconciled_pull_origins ORDER BY rowid DESC LIMIT 512" +
            ")",
          SNAPSHOT_AWAITING_REPLAY_XID
        );
      }

      // 3. Advance domain cursor atomically with all applied changes.
      const currentCursor = await this.getCursor(tx);
      if (
        isValidCursor(params.nextCursor) &&
        (compareCursor(params.nextCursor, currentCursor) > 0 ||
          (currentCursor === ZERO_CURSOR && params.nextCursor === ZERO_CURSOR_V2))
      ) {
        await this.setMeta("cursor", params.nextCursor, tx);
      }
      return revoked;
    });

    return { revokedScopeIds };
  }

  async recordConflict(params: {
    readonly operationId: string;
    readonly conflictKind?: ConflictKind;
    readonly entityType?: SyncEntityType | string;
    readonly serverVersion: number | null;
    readonly serverSnapshot: TripResponseDto | Readonly<Record<string, unknown>> | null;
    readonly serverBundle?: ServerBundleDto | null;
    readonly impactPreview?: Readonly<Record<string, unknown>> | null;
    readonly ruleSetVersion?: string | null;
    readonly blockingReasons?: readonly string[] | null;
    readonly detail: string;
    readonly recordedAtIso: string;
  }): Promise<void> {
    const conflictKind: ConflictKind = params.conflictKind ?? "VERSION_CONFLICT";
    await this.db.withTransactionAsync(async (tx) => {
      const op = await tx.getFirstAsync<RawPendingRow>(
        `SELECT ${PENDING_SELECT_COLUMNS} FROM pending_operations WHERE operation_id = ?`,
        params.operationId
      );
      if (!op) {
        return;
      }
      const conflictEntityType: SyncEntityType =
        params.entityType && isSyncEntityType(params.entityType)
          ? params.entityType
          : op.entity_type;

      // Hydrate authoritative server state FIRST (preferring complete server_bundle so coupled
      // trip/route/plan/budget entities never tear) so primaryServerVersion below always reflects
      // the authoritative server version of `op.entity_type`/`op.entity_id` even when a secondary
      // entity (e.g. candidate_route or trip_budget) caused the multi-entity 409 conflict.
      if (params.serverBundle) {
        await this.upsertServerBundleInTx(tx, params.serverBundle, params.recordedAtIso);
      } else if (params.serverSnapshot) {
        const snap = params.serverSnapshot as Record<string, unknown>;
        if (isTripPayload(snap)) {
          await this.upsertServerTripInTx(tx, normalizeServerTrip(snap));
        } else {
          const snapVersion =
            readEntityVersionFromSnapshot(conflictEntityType, snap) ?? params.serverVersion ?? 1;
          await this.upsertServerEntityInTx(tx, {
            entityType: conflictEntityType,
            entityId: typeof snap.id === "string" ? snap.id : op.entity_id,
            scopeId: typeof snap.scope_id === "string" ? snap.scope_id : op.scope_id,
            version: snapVersion,
            deletedAt: typeof snap.deleted_at === "string" ? snap.deleted_at : null,
            snapshot: snap,
            fallbackTimestamp: params.recordedAtIso,
          });
        }
      }

      const primaryServerVersion =
        conflictEntityType === op.entity_type
          ? params.serverVersion
          : ((await this.resolveCurrentServerVersionInTx(tx, op.entity_type, op.entity_id)) ??
            params.serverVersion);

      await tx.runAsync(
        "UPDATE pending_operations SET status = 'CONFLICT', error_code = ?, " +
          "error_detail = ? WHERE operation_id = ?",
        conflictKind,
        params.detail,
        params.operationId
      );
      await tx.runAsync(
        "INSERT INTO sync_conflicts " +
          "(operation_id, conflict_kind, entity_type, entity_id, scope_id, local_draft_json, " +
          "server_snapshot_json, server_bundle_json, impact_preview_json, rule_set_version, " +
          "blocking_reasons_json, server_version, resolution_status, created_at) " +
          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?) " +
          "ON CONFLICT(operation_id) DO UPDATE SET " +
          "conflict_kind = excluded.conflict_kind, " +
          "entity_type = excluded.entity_type, " +
          "server_snapshot_json = excluded.server_snapshot_json, " +
          "server_bundle_json = excluded.server_bundle_json, " +
          "impact_preview_json = excluded.impact_preview_json, " +
          "rule_set_version = excluded.rule_set_version, " +
          "blocking_reasons_json = excluded.blocking_reasons_json, " +
          "server_version = excluded.server_version, " +
          "resolution_status = 'OPEN', " +
          "created_at = excluded.created_at",
        op.operation_id,
        conflictKind,
        op.entity_type,
        op.entity_id,
        op.scope_id,
        op.payload_json,
        params.serverSnapshot ? JSON.stringify(params.serverSnapshot) : null,
        params.serverBundle ? JSON.stringify(params.serverBundle) : null,
        params.impactPreview ? JSON.stringify(params.impactPreview) : null,
        params.ruleSetVersion ?? null,
        params.blockingReasons ? JSON.stringify(params.blockingReasons) : null,
        primaryServerVersion,
        params.recordedAtIso
      );
    });
  }

  async markOperationFailedTerminal(params: {
    readonly operationId: string;
    readonly errorCode: string;
    readonly errorDetail: string;
  }): Promise<void> {
    await this.db.runAsync(
      "UPDATE pending_operations SET status = 'FAILED_TERMINAL', error_code = ?, error_detail = ? " +
        "WHERE operation_id = ?",
      params.errorCode,
      params.errorDetail,
      params.operationId
    );
  }

  private async clearAllStagingTablesInTx(tx: EncryptedSqliteAdapter): Promise<void> {
    await tx.runAsync("DELETE FROM staging_snapshot_trips");
    await tx.runAsync("DELETE FROM staging_snapshot_candidate_routes");
    await tx.runAsync("DELETE FROM staging_snapshot_trip_plans");
    await tx.runAsync("DELETE FROM staging_snapshot_trip_budgets");
    await tx.runAsync("DELETE FROM staging_snapshot_places");
    await tx.runAsync("DELETE FROM staging_snapshot_wishlist_items");
  }

  /**
   * Consistent snapshot resync (triggered by v1->v2 protocol upgrade, `410 SYNC_CURSOR_EXPIRED`,
   * or clean bootstrap): verifies RFC 8785 JCS SHA-256 checksum (v1 or v2) BEFORE touching live
   * tables, stages all entities & tombstones into `staging_snapshot_*`, atomically swaps into
   * `server_*`, purges revoked server-known scopes, preserves unconfirmed offline
   * `pending_operations`, and resets protocol upgrade flags on `v2`.
   */
  async applySnapshotResync(
    snapshot: SyncSnapshotResponseDto
  ): Promise<{ readonly newlyRevokedScopeIds: string[] }> {
    let computed: string;
    try {
      computed = computeSnapshotChecksumForSnapshot(snapshot);
    } catch (error) {
      await this.db.withTransactionAsync((tx) => this.clearAllStagingTablesInTx(tx));
      throw new SyncChecksumError(
        `Snapshot canonicalization failed: ${error instanceof Error ? error.message : String(error)}`
      );
    }
    if (computed !== snapshot.checksum_sha256) {
      await this.db.withTransactionAsync((tx) => this.clearAllStagingTablesInTx(tx));
      throw new SyncChecksumError(
        `Snapshot checksum mismatch: expected ${snapshot.checksum_sha256}, computed ${computed}`
      );
    }

    const isV2 = snapshot.protocol_version >= 2;
    const newlyRevokedScopeIds = await this.db.withTransactionAsync(async (tx) => {
      await this.clearAllStagingTablesInTx(tx);

      // 1. Stage Trips + Trip Tombstones
      for (const itemDto of snapshot.items) {
        const item = normalizeServerTrip(itemDto);
        await tx.runAsync(
          "INSERT INTO staging_snapshot_trips " +
            "(id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
            "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
            "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at) " +
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
          item.id,
          item.scope_id,
          item.mode,
          item.status,
          item.title,
          item.destination_summary,
          item.notes,
          item.base_currency,
          item.currency_registry_version,
          item.expected_travelers,
          item.start_timezone,
          item.end_timezone,
          item.start_at_utc,
          item.end_at_utc,
          item.version,
          item.deleted_at,
          item.created_at,
          item.updated_at
        );
      }
      for (const tombstone of snapshot.tombstones ?? []) {
        await tx.runAsync(
          "INSERT INTO staging_snapshot_trips " +
            "(id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
            "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
            "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at) " +
            "VALUES (?, ?, 'SOLO', 'CANCELLED', '[deleted]', '[deleted]', '', 'USD', ?, 1, " +
            "NULL, NULL, NULL, NULL, ?, ?, ?, ?) " +
            "ON CONFLICT(id) DO UPDATE SET " +
            "scope_id = excluded.scope_id, " +
            "title = '[deleted]', " +
            "destination_summary = '[deleted]', " +
            "notes = '', " +
            "version = excluded.version, " +
            "deleted_at = excluded.deleted_at, " +
            "updated_at = excluded.updated_at " +
            "WHERE excluded.version >= staging_snapshot_trips.version",
          tombstone.id,
          tombstone.scope_id,
          DEFAULT_CURRENCY_REGISTRY_VERSION,
          tombstone.version,
          tombstone.deleted_at,
          tombstone.updated_at,
          tombstone.updated_at
        );
      }

      // 2. Stage v2 R1.1 entities when protocol_version >= 2
      if (isV2) {
        for (const r of snapshot.candidate_routes ?? []) {
          const id = String(r.id ?? "");
          const scopeId = String(r.scope_id ?? "");
          const tripId =
            typeof r.trip_id === "string"
              ? r.trip_id
              : (extractTripIdFromScopeId(scopeId) ?? "");
          await tx.runAsync(
            "INSERT INTO staging_snapshot_candidate_routes " +
              "(id, trip_id, scope_id, title, is_anchor, version, deleted_at, created_at, updated_at, payload_json) " +
              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            id,
            tripId,
            scopeId,
            typeof r.title === "string" ? r.title : "",
            r.is_anchor === true ? 1 : 0,
            typeof r.version === "number" ? r.version : 1,
            typeof r.deleted_at === "string" ? r.deleted_at : null,
            typeof r.created_at === "string" ? r.created_at : snapshot.generated_at,
            typeof r.updated_at === "string" ? r.updated_at : snapshot.generated_at,
            JSON.stringify(r)
          );
        }
        for (const rt of snapshot.candidate_route_tombstones ?? []) {
          const tripId = extractTripIdFromScopeId(rt.scope_id) ?? "";
          await tx.runAsync(
            "INSERT INTO staging_snapshot_candidate_routes " +
              "(id, trip_id, scope_id, title, is_anchor, version, deleted_at, created_at, updated_at, payload_json) " +
              "VALUES (?, ?, ?, '[deleted]', 0, ?, ?, ?, ?, ?) " +
              "ON CONFLICT(id) DO UPDATE SET " +
              "version = excluded.version, deleted_at = excluded.deleted_at, " +
              "updated_at = excluded.updated_at, payload_json = excluded.payload_json " +
              "WHERE excluded.version >= staging_snapshot_candidate_routes.version",
            rt.id,
            tripId,
            rt.scope_id,
            rt.version,
            rt.deleted_at,
            rt.updated_at,
            rt.updated_at,
            JSON.stringify(rt)
          );
        }

        for (const p of snapshot.trip_plans ?? []) {
          const id = String(p.id ?? "");
          const scopeId = String(p.scope_id ?? "");
          const tripId =
            typeof p.trip_id === "string"
              ? p.trip_id
              : (extractTripIdFromScopeId(scopeId) ?? "");
          await tx.runAsync(
            "INSERT INTO staging_snapshot_trip_plans " +
              "(id, trip_id, scope_id, plan_revision, rule_set_version, created_at, updated_at, payload_json) " +
              "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            id,
            tripId,
            scopeId,
            typeof p.plan_revision === "number" ? p.plan_revision : 1,
            typeof p.rule_set_version === "string" ? p.rule_set_version : "route-rules/v1",
            typeof p.created_at === "string" ? p.created_at : snapshot.generated_at,
            typeof p.updated_at === "string" ? p.updated_at : snapshot.generated_at,
            JSON.stringify(p)
          );
        }

        for (const b of snapshot.trip_budgets ?? []) {
          const id = String(b.id ?? "");
          const scopeId = String(b.scope_id ?? "");
          const tripId =
            typeof b.trip_id === "string"
              ? b.trip_id
              : (extractTripIdFromScopeId(scopeId) ?? "");
          await tx.runAsync(
            "INSERT INTO staging_snapshot_trip_budgets " +
              "(id, trip_id, scope_id, initial_target_budget_status, forecast_revision, version, " +
              "created_at, updated_at, payload_json) " +
              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            id,
            tripId,
            scopeId,
            typeof b.initial_target_budget_status === "string"
              ? b.initial_target_budget_status
              : "UNSET",
            typeof b.forecast_revision === "number" ? b.forecast_revision : 1,
            typeof b.version === "number" ? b.version : 1,
            typeof b.created_at === "string" ? b.created_at : snapshot.generated_at,
            typeof b.updated_at === "string" ? b.updated_at : snapshot.generated_at,
            JSON.stringify(b)
          );
        }

        for (const pl of snapshot.places ?? []) {
          const id = String(pl.id ?? "");
          await tx.runAsync(
            "INSERT INTO staging_snapshot_places " +
              "(id, display_name, normalized_name, city, city_key, country_code, source_type, " +
              "is_verified, version, deleted_at, created_at, updated_at, payload_json) " +
              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            id,
            typeof pl.display_name === "string" ? pl.display_name : "",
            typeof pl.normalized_name === "string" ? pl.normalized_name : "",
            typeof pl.city === "string" ? pl.city : "",
            typeof pl.city_key === "string" ? pl.city_key : "",
            typeof pl.country_code === "string" ? pl.country_code : "",
            typeof pl.source_type === "string" ? pl.source_type : "MANUAL_USER",
            pl.is_verified === true ? 1 : 0,
            typeof pl.version === "number" ? pl.version : 1,
            typeof pl.deleted_at === "string" ? pl.deleted_at : null,
            typeof pl.created_at === "string" ? pl.created_at : snapshot.generated_at,
            typeof pl.updated_at === "string" ? pl.updated_at : snapshot.generated_at,
            JSON.stringify(pl)
          );
        }

        for (const w of snapshot.wishlist_items ?? []) {
          const id = String(w.id ?? "");
          const scopeId = String(w.scope_id ?? "");
          const tripId =
            typeof w.trip_id === "string"
              ? w.trip_id
              : (extractTripIdFromScopeId(scopeId) ?? "");
          await tx.runAsync(
            "INSERT INTO staging_snapshot_wishlist_items " +
              "(id, trip_id, scope_id, place_id, city_key, priority, version, deleted_at, " +
              "created_at, updated_at, payload_json) " +
              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            id,
            tripId,
            scopeId,
            typeof w.place_id === "string" ? w.place_id : null,
            typeof w.city_key === "string" ? w.city_key : "",
            typeof w.priority === "string" ? w.priority : "BACKUP",
            typeof w.version === "number" ? w.version : 1,
            typeof w.deleted_at === "string" ? w.deleted_at : null,
            typeof w.created_at === "string" ? w.created_at : snapshot.generated_at,
            typeof w.updated_at === "string" ? w.updated_at : snapshot.generated_at,
            JSON.stringify(w)
          );
        }
        for (const wt of snapshot.wishlist_item_tombstones ?? []) {
          const tripId = extractTripIdFromScopeId(wt.scope_id) ?? "";
          await tx.runAsync(
            "INSERT INTO staging_snapshot_wishlist_items " +
              "(id, trip_id, scope_id, place_id, city_key, priority, version, deleted_at, " +
              "created_at, updated_at, payload_json) " +
              "VALUES (?, ?, ?, NULL, '', 'BACKUP', ?, ?, ?, ?, ?) " +
              "ON CONFLICT(id) DO UPDATE SET " +
              "version = excluded.version, deleted_at = excluded.deleted_at, " +
              "updated_at = excluded.updated_at, payload_json = excluded.payload_json " +
              "WHERE excluded.version >= staging_snapshot_wishlist_items.version",
            wt.id,
            tripId,
            wt.scope_id,
            wt.version,
            wt.deleted_at,
            wt.updated_at,
            wt.updated_at,
            JSON.stringify(wt)
          );
        }
      }

      // 3. Purge previously server-known scopes missing from authorized_scopes while strictly
      //    preserving brand-new unconfirmed offline creates (not yet in entitlement_scopes).
      const authorizedSet = new Set(snapshot.authorized_scopes.map((s) => s.scope_id));
      const revokedIds: string[] = [];
      const priorScopes = await this.listScopes(tx);
      for (const prior of priorScopes) {
        if (!authorizedSet.has(prior.scope_id)) {
          if (prior.status === "REVOKED" && prior.key_locked === 1) {
            await this.purgeRevokedScopeInTx(tx, {
              scopeId: prior.scope_id,
              scopeVersion: prior.scope_version,
              keyEpoch: prior.key_epoch,
              occurredAt: prior.updated_at,
            });
          } else {
            await this.purgeRevokedScopeInTx(tx, {
              scopeId: prior.scope_id,
              scopeVersion: prior.scope_version + 1,
              keyEpoch: prior.key_epoch + 1,
              occurredAt: snapshot.generated_at,
            });
            revokedIds.push(prior.scope_id);
          }
        }
      }

      for (const scope of snapshot.authorized_scopes) {
        await tx.runAsync(
          "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
            "VALUES (?, ?, ?, 'ACTIVE', 0, ?) " +
            "ON CONFLICT(scope_id) DO UPDATE SET " +
            "scope_version = excluded.scope_version, " +
            "key_epoch = excluded.key_epoch, " +
            "status = 'ACTIVE', " +
            "key_locked = 0, " +
            "updated_at = excluded.updated_at",
          scope.scope_id,
          scope.scope_version,
          scope.key_epoch,
          snapshot.generated_at
        );
      }

      // 4. Atomic swap from staging tables -> authoritative server_* tables.
      await tx.runAsync("DELETE FROM server_trips");
      await tx.runAsync(
        "INSERT INTO server_trips " +
          "(id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
          "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
          "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at) " +
          "SELECT id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
          "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
          "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at " +
          "FROM staging_snapshot_trips"
      );

      if (isV2) {
        await tx.runAsync("DELETE FROM server_candidate_routes");
        await tx.runAsync(
          "INSERT INTO server_candidate_routes " +
            "(id, trip_id, scope_id, title, is_anchor, version, deleted_at, created_at, updated_at, payload_json) " +
            "SELECT id, trip_id, scope_id, title, is_anchor, version, deleted_at, created_at, updated_at, payload_json " +
            "FROM staging_snapshot_candidate_routes"
        );

        await tx.runAsync("DELETE FROM server_trip_plans");
        await tx.runAsync(
          "INSERT INTO server_trip_plans " +
            "(id, trip_id, scope_id, plan_revision, rule_set_version, created_at, updated_at, payload_json) " +
            "SELECT id, trip_id, scope_id, plan_revision, rule_set_version, created_at, updated_at, payload_json " +
            "FROM staging_snapshot_trip_plans"
        );

        await tx.runAsync("DELETE FROM server_trip_budgets");
        await tx.runAsync(
          "INSERT INTO server_trip_budgets " +
            "(id, trip_id, scope_id, initial_target_budget_status, forecast_revision, version, " +
            "created_at, updated_at, payload_json) " +
            "SELECT id, trip_id, scope_id, initial_target_budget_status, forecast_revision, version, " +
            "created_at, updated_at, payload_json " +
            "FROM staging_snapshot_trip_budgets"
        );

        await tx.runAsync("DELETE FROM server_places");
        await tx.runAsync(
          "INSERT INTO server_places " +
            "(id, display_name, normalized_name, city, city_key, country_code, source_type, " +
            "is_verified, version, deleted_at, created_at, updated_at, payload_json) " +
            "SELECT id, display_name, normalized_name, city, city_key, country_code, source_type, " +
            "is_verified, version, deleted_at, created_at, updated_at, payload_json " +
            "FROM staging_snapshot_places"
        );

        await tx.runAsync("DELETE FROM server_wishlist_items");
        await tx.runAsync(
          "INSERT INTO server_wishlist_items " +
            "(id, trip_id, scope_id, place_id, city_key, priority, version, deleted_at, " +
            "created_at, updated_at, payload_json) " +
            "SELECT id, trip_id, scope_id, place_id, city_key, priority, version, deleted_at, " +
            "created_at, updated_at, payload_json " +
            "FROM staging_snapshot_wishlist_items"
        );
      }

      await this.clearAllStagingTablesInTx(tx);
      await this.restoreIncompletePullOriginsAfterSnapshotInTx(tx);

      // 5. Advance cursors & protocol upgrade state atomically.
      await this.setMeta("cursor", snapshot.snapshot_cursor, tx);
      const currentControl = await this.getControlCursor(tx);
      if (
        isValidBareCursor(snapshot.latest_control_cursor) &&
        compareCursor(snapshot.latest_control_cursor, currentControl) > 0
      ) {
        await this.setMeta("control_cursor", snapshot.latest_control_cursor, tx);
      }
      if (isV2) {
        await this.setMeta("synced_protocol_version", String(snapshot.protocol_version), tx);
        await this.setMeta("protocol_upgrade_resync_required", "0", tx);
      }
      return revokedIds;
    });

    return { newlyRevokedScopeIds };
  }

  // ---------------------------------------------------------------------------
  // Local SQLCipher Read Overlays (Single Source of Truth for UI & R1.1 Screens)
  // ---------------------------------------------------------------------------

  private applyPendingCandidateRouteNonStructuralOverlay(
    baseData: Record<string, unknown>,
    scopeOps: readonly PendingOperationRecord[],
    afterSeq: number,
    routeId: string
  ): Record<string, unknown> {
    let next: Record<string, unknown> = { ...baseData };
    for (const op of scopeOps) {
      if (op.seq <= afterSeq || op.status !== "PENDING" || op.entityType !== "candidate_route") {
        continue;
      }
      const p = parseJsonRecord(op.payloadJson) ?? {};
      if (op.entityId !== routeId) {
        // Backend increments the demoted anchor route's version whenever another route claims
        // anchor status in the same trip via `route.set_anchor` or `route.create(is_anchor=true)`.
        if (
          next.is_anchor === true &&
          (op.commandType === "route.set_anchor" ||
            (op.commandType === "route.create" && p.is_anchor === true))
        ) {
          next = {
            ...next,
            is_anchor: false,
            ...incrementCandidateRouteRevision(next),
          };
        }
        continue;
      }
      if (op.commandType === "route.update_meta") {
        next = { ...next, ...p, ...incrementCandidateRouteRevision(next) };
      } else if (op.commandType === "route.set_anchor") {
        next = { ...next, is_anchor: true, ...incrementCandidateRouteRevision(next) };
      } else if (op.commandType === "route.stop.update_details") {
        const targetKey =
          typeof p.stop_key === "string"
            ? p.stop_key
            : typeof p.stop_id === "string"
              ? p.stop_id
              : "";
        const stops = Array.isArray(next.main_stops) ? [...next.main_stops] : [];
        next = {
          ...next,
          main_stops: stops.map((raw) => {
            const s = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
            const key = String(s.stop_key ?? s.stop_id ?? "");
            if (targetKey && key === targetKey) {
              return { ...s, ...p };
            }
            return s;
          }),
          ...incrementCandidateRouteRevision(next),
        };
      } else if (op.commandType === "route.transit.upsert") {
        const targetKey =
          typeof p.transit_key === "string"
            ? p.transit_key
            : typeof p.transit_id === "string"
              ? p.transit_id
              : "";
        const transits = Array.isArray(next.transits) ? [...next.transits] : [];
        let matched = false;
        const updated = transits.map((raw) => {
          const item = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
          const key = String(item.transit_key ?? item.transit_id ?? "");
          if (targetKey && key === targetKey) {
            matched = true;
            return { ...item, ...p };
          }
          return item;
        });
        if (!matched && targetKey) {
          updated.push({ ...p });
        }
        next = { ...next, transits: updated, ...incrementCandidateRouteRevision(next) };
      } else if (op.commandType === "route.day_trip.upsert") {
        const targetKey =
          typeof p.day_trip_key === "string"
            ? p.day_trip_key
            : typeof p.day_trip_id === "string"
              ? p.day_trip_id
              : "";
        const dayTrips = Array.isArray(next.day_trips) ? [...next.day_trips] : [];
        let matched = false;
        const updated = dayTrips.map((raw) => {
          const item = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
          const key = String(item.day_trip_key ?? item.day_trip_id ?? "");
          if (targetKey && key === targetKey) {
            matched = true;
            return { ...item, ...p };
          }
          return item;
        });
        if (!matched && targetKey) {
          updated.push({ ...p });
        }
        next = { ...next, day_trips: updated, ...incrementCandidateRouteRevision(next) };
      } else if (op.commandType === "route.cost_line.upsert") {
        const targetKey =
          typeof p.line_key === "string"
            ? p.line_key
            : typeof p.line_id === "string"
              ? p.line_id
              : "";
        const costLines = Array.isArray(next.cost_lines) ? [...next.cost_lines] : [];
        let matched = false;
        const updated = costLines.map((raw) => {
          const item = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
          const key = String(item.line_key ?? item.line_id ?? "");
          if (targetKey && key === targetKey) {
            matched = true;
            return { ...item, ...p };
          }
          return item;
        });
        if (!matched && targetKey) {
          updated.push({ ...p });
        }
        next = { ...next, cost_lines: updated, ...incrementCandidateRouteRevision(next) };
      } else if (op.commandType === "route.cost_line.remove") {
        const targetKey =
          typeof p.line_key === "string"
            ? p.line_key
            : typeof p.line_id === "string"
              ? p.line_id
              : "";
        const costLines = Array.isArray(next.cost_lines) ? [...next.cost_lines] : [];
        next = {
          ...next,
          cost_lines: costLines.filter((raw) => {
            const item = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
            const key = String(item.line_key ?? item.line_id ?? "");
            return !targetKey || key !== targetKey;
          }),
          ...incrementCandidateRouteRevision(next),
        };
      }
    }
    return next;
  }

  private applyPendingTripPlanNonStructuralOverlay(
    baseData: Record<string, unknown>,
    entityOps: readonly PendingOperationRecord[],
    afterSeq: number
  ): Record<string, unknown> {
    let next: Record<string, unknown> = { ...baseData };
    for (const op of entityOps) {
      if (op.seq <= afterSeq || op.status !== "PENDING") {
        continue;
      }
      const p = parseJsonRecord(op.payloadJson) ?? {};
      if (op.commandType === "plan.transit.select_option") {
        const targetKey =
          typeof p.transit_key === "string"
            ? p.transit_key
            : typeof p.transit_id === "string"
              ? p.transit_id
              : "";
        const transits = Array.isArray(next.inter_leg_transits) ? [...next.inter_leg_transits] : [];
        next = {
          ...next,
          inter_leg_transits: transits.map((raw) => {
            const item = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
            const key = String(item.transit_key ?? item.transit_id ?? "");
            if (!targetKey || key !== targetKey) {
              return item;
            }
            const hasOptionsProvided = Object.prototype.hasOwnProperty.call(p, "options");
            const hasSelectedProvided =
              Object.prototype.hasOwnProperty.call(p, "selected_option_id") ||
              Object.prototype.hasOwnProperty.call(p, "option_id");
            const prevOptions = Array.isArray(item.options) ? item.options : [];
            const nextOptions =
              hasOptionsProvided && Array.isArray(p.options) ? p.options : prevOptions;
            const prevSelectedId =
              typeof item.selected_option_id === "string" ? item.selected_option_id : null;
            const nextSelectedId = hasSelectedProvided
              ? typeof p.selected_option_id === "string"
                ? p.selected_option_id
                : typeof p.option_id === "string"
                  ? p.option_id
                  : null
              : prevSelectedId;
            const prevSelectedOpt = findTransitOptionById(prevOptions, prevSelectedId);
            const selectedOpt = findTransitOptionById(nextOptions, nextSelectedId);
            const expectedTravelers =
              typeof next.expected_travelers === "number" &&
              Number.isInteger(next.expected_travelers) &&
              next.expected_travelers >= 1
                ? next.expected_travelers
                : 1;
            const explicitEstProvided = Object.prototype.hasOwnProperty.call(p, "estimated_minor");
            const hasExplicitDuration = Object.prototype.hasOwnProperty.call(
              p,
              "estimated_duration_minutes"
            );
            const hasExplicitIncluded = Object.prototype.hasOwnProperty.call(
              p,
              "included_in_main_ticket"
            );
            const hasExplicitStatus = Object.prototype.hasOwnProperty.call(p, "status");
            const hasExplicitOvernightKind = Object.prototype.hasOwnProperty.call(
              p,
              "overnight_kind"
            );
            const hasExplicitOvernightNights = Object.prototype.hasOwnProperty.call(
              p,
              "overnight_nights"
            );
            const hasExplicitDepDay = Object.prototype.hasOwnProperty.call(p, "departure_day");
            const hasExplicitDepMin = Object.prototype.hasOwnProperty.call(
              p,
              "departure_minute_of_day"
            );

            // Mirror backend `r1_1_b3_handlers.py` recalculation conditions so timing-only or
            // non-pricing edits preserve existing manual cost/duration overrides identically.
            const selectedOptionChanged =
              hasSelectedProvided &&
              (nextSelectedId !== prevSelectedId ||
                (!explicitEstProvided && nextSelectedId !== null));
            const selectedOptionPricingChanged =
              hasOptionsProvided &&
              selectedOpt !== undefined &&
              transitOptionPricingChanged(prevSelectedOpt, selectedOpt);
            const prevIncluded = Boolean(item.included_in_main_ticket);
            const includedChanged =
              hasExplicitIncluded && Boolean(p.included_in_main_ticket) !== prevIncluded;
            const nextIncluded = hasExplicitIncluded
              ? Boolean(p.included_in_main_ticket)
              : (selectedOptionChanged || selectedOptionPricingChanged) && selectedOpt !== undefined
                ? Boolean(selectedOpt.included_in_main_ticket)
                : prevIncluded;
            const pricingRecalcNeeded =
              explicitEstProvided ||
              selectedOptionChanged ||
              selectedOptionPricingChanged ||
              (hasSelectedProvided && nextSelectedId === null) ||
              includedChanged;
            const resolvedMinor = pricingRecalcNeeded
              ? nextIncluded
                ? "0"
                : explicitEstProvided
                  ? normalizeOptionalMinorString(p.estimated_minor)
                  : selectedOpt !== undefined
                    ? computeTransitOptionGroupMinor(selectedOpt, expectedTravelers, false)
                    : null
              : item.estimated_minor;

            const optionAttrsChanged =
              selectedOptionChanged ||
              (hasOptionsProvided &&
                selectedOpt !== undefined &&
                !transitOptionsEqual(prevSelectedOpt, selectedOpt));
            const resolvedDuration = hasExplicitDuration
              ? p.estimated_duration_minutes
              : optionAttrsChanged && selectedOpt !== undefined
                ? computeTransitOptionDoorToDoorMinutes(selectedOpt)
                : item.estimated_duration_minutes;

            const resolvedStatus =
              hasExplicitStatus && typeof p.status === "string"
                ? p.status
                : nextSelectedId !== null ||
                    nextOptions.length > 0 ||
                    (resolvedMinor !== null && resolvedMinor !== undefined) ||
                    (resolvedDuration !== null && resolvedDuration !== undefined)
                  ? "SPECIFIED"
                  : typeof item.status === "string"
                    ? item.status
                    : "UNSPECIFIED";
            const resolvedOvernightKind = hasExplicitOvernightKind
              ? p.overnight_kind
              : optionAttrsChanged &&
                  selectedOpt !== undefined &&
                  selectedOpt.overnight_kind !== undefined
                ? selectedOpt.overnight_kind
                : item.overnight_kind;
            const resolvedOvernightNights = hasExplicitOvernightNights
              ? p.overnight_nights
              : optionAttrsChanged &&
                  selectedOpt !== undefined &&
                  selectedOpt.overnight_nights !== undefined
                ? selectedOpt.overnight_nights
                : item.overnight_nights;

            return {
              ...item,
              options: nextOptions,
              selected_option_id: nextSelectedId,
              status: resolvedStatus,
              ...(resolvedMinor !== undefined ? { estimated_minor: resolvedMinor } : {}),
              ...(resolvedDuration !== undefined
                ? { estimated_duration_minutes: resolvedDuration }
                : {}),
              ...(resolvedOvernightKind !== undefined
                ? { overnight_kind: resolvedOvernightKind }
                : {}),
              ...(resolvedOvernightNights !== undefined
                ? { overnight_nights: resolvedOvernightNights }
                : {}),
              ...(hasExplicitDepDay ? { departure_day: p.departure_day ?? null } : {}),
              ...(hasExplicitDepMin
                ? { departure_minute_of_day: p.departure_minute_of_day ?? null }
                : {}),
              included_in_main_ticket: nextIncluded,
            };
          }),
          ...incrementPlanRevision(next),
        };
      } else if (op.commandType === "plan.boundary_transit.set") {
        next = projectBoundaryTransitSetWire(next, p);
      } else if (op.commandType === "plan.dates.materialize") {
        next = projectMaterializedPlanWire(next, p);
      }
    }
    return next;
  }

  private applyPendingBudgetOverlay(
    baseData: Record<string, unknown>,
    entityOps: readonly PendingOperationRecord[]
  ): Record<string, unknown> {
    let next: Record<string, unknown> = { ...baseData };
    const tripCurrency =
      typeof next.trip_currency === "string" && next.trip_currency.trim().length === 3
        ? next.trip_currency.trim().toUpperCase()
        : "USD";

    const computeConvertedMinor = (p: Record<string, unknown>): string => {
      if (typeof p.converted_trip_minor === "string" && /^-?\d+$/.test(p.converted_trip_minor)) {
        return p.converted_trip_minor;
      }
      const rawSrc =
        typeof p.source_amount_minor === "string"
          ? p.source_amount_minor
          : typeof p.source_amount_minor === "number" && Number.isInteger(p.source_amount_minor)
            ? String(p.source_amount_minor)
            : typeof p.amount_minor === "string"
              ? p.amount_minor
              : "0";
      const srcCcy =
        typeof p.source_currency === "string" && p.source_currency.trim().length === 3
          ? p.source_currency.trim().toUpperCase()
          : tripCurrency;
      const fx =
        p.fx_snapshot && typeof p.fx_snapshot === "object"
          ? (p.fx_snapshot as Record<string, unknown>)
          : null;
      const rate = fx && typeof fx.rate === "string" ? fx.rate : srcCcy === tripCurrency ? "1" : null;
      if (rate !== null && /^-?\d+$/.test(rawSrc)) {
        try {
          const rmRaw = String(fx?.rounding_mode ?? "ROUND_HALF_EVEN");
          const roundingMode: RoundingMode =
            rmRaw === "ROUND_HALF_UP" || rmRaw === "ROUND_DOWN" ? rmRaw : "ROUND_HALF_EVEN";
          const snap = createFxSnapshotTs({
            snapshotId: String(fx?.snapshot_key ?? fx?.id ?? "fx-local"),
            baseCurrency: srcCcy,
            quoteCurrency: tripCurrency,
            rate,
            roundingMode,
          });
          return convertMoneyTs(createMoneyTs(BigInt(rawSrc), srcCcy), snap).converted.amountMinor.toString();
        } catch {
          return rawSrc;
        }
      }
      return rawSrc;
    };

    for (const op of entityOps) {
      if (op.status !== "PENDING") {
        continue;
      }
      const p = parseJsonRecord(op.payloadJson) ?? {};
      if (op.commandType === "budget.confirm_initial_baseline") {
        const targetMinor =
          typeof p.target_amount_minor === "string"
            ? p.target_amount_minor
            : typeof p.target_amount_minor === "number" && Number.isInteger(p.target_amount_minor)
              ? String(p.target_amount_minor)
              : typeof p.initial_target_budget_minor === "string"
                ? p.initial_target_budget_minor
                : typeof p.target_budget_minor === "string"
                  ? p.target_budget_minor
                  : typeof next.current_forecast_total_minor === "string"
                    ? next.current_forecast_total_minor
                    : typeof next.current_forecast_minor === "string"
                      ? next.current_forecast_minor
                      : "0";
        next = {
          ...next,
          initial_target_budget_status: "SET",
          initial_target_budget_minor: targetMinor,
        };
      } else if (op.commandType === "budget.estimate.upsert") {
        const targetKey =
          typeof p.estimate_key === "string"
            ? p.estimate_key
            : typeof p.estimate_id === "string"
              ? p.estimate_id
              : typeof p.item_key === "string"
                ? p.item_key
                : "";
        const items = Array.isArray(next.estimates)
          ? [...next.estimates]
          : Array.isArray(next.estimate_items)
            ? [...next.estimate_items]
            : [];
        const convertedMinor = computeConvertedMinor(p);
        const normalizedEntry: Record<string, unknown> = {
          ...p,
          estimate_key: targetKey,
          converted_trip_minor: convertedMinor,
          is_active: p.is_active ?? true,
          included_in_main_ticket: Boolean(p.included_in_main_ticket),
        };
        let matched = false;
        const updated = items.map((raw) => {
          const item = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
          const key = String(item.estimate_key ?? item.estimate_id ?? item.item_key ?? "");
          if (targetKey && key === targetKey) {
            matched = true;
            return { ...item, ...normalizedEntry };
          }
          return item;
        });
        if (!matched && targetKey) {
          updated.push(normalizedEntry);
        }
        let forecastSum = 0n;
        for (const rawItem of updated) {
          const rec = (rawItem && typeof rawItem === "object" ? rawItem : {}) as Record<string, unknown>;
          if (rec.is_active === false || rec.included_in_main_ticket === true) {
            continue;
          }
          const minorStr = String(
            rec.converted_trip_minor ?? rec.source_amount_minor ?? rec.amount_minor ?? "0"
          );
          if (/^-?\d+$/.test(minorStr)) {
            forecastSum += BigInt(minorStr);
          }
        }
        next = {
          ...next,
          estimates: updated,
          current_forecast_total_minor: forecastSum.toString(),
          forecast_revision:
            typeof next.forecast_revision === "number" ? next.forecast_revision + 1 : 2,
        };
      }
    }
    return next;
  }

  private applyPendingWishlistOverlay(
    baseData: Record<string, unknown>,
    entityOps: readonly PendingOperationRecord[]
  ): Record<string, unknown> {
    let next: Record<string, unknown> = { ...baseData };
    for (const op of entityOps) {
      if (op.status !== "PENDING") {
        continue;
      }
      const p = parseJsonRecord(op.payloadJson) ?? {};
      if (op.commandType === "wishlist.upsert") {
        const { place_snapshot: _ignoredSnapshot, ...rest } = p;
        next = { ...next, ...rest };
      } else if (op.commandType === "wishlist.override_hours") {
        next = {
          ...next,
          opening_hours_override: p.opening_hours_override ?? p.opening_hours ?? null,
        };
      }
    }
    return next;
  }

  async listCandidateRoutesForTrip(tripId: string): Promise<VisibleEntityOverlay[]> {
    const scopeId = tripScopeId(tripId);
    if (!(await this.isScopeAccessible(scopeId))) {
      return [];
    }
    const [rows, pendingOps, reconciledTargetsByOpId] = await Promise.all([
      this.db.getAllAsync<RawPayloadCacheRow>(
        "SELECT id, scope_id, version, deleted_at, payload_json FROM server_candidate_routes " +
          "WHERE trip_id = ? AND deleted_at IS NULL ORDER BY is_anchor DESC, id ASC",
        tripId
      ),
      this.listAllPendingOperations(),
      this.loadReconciledTargetsByOpIdInTx(this.db, scopeId),
    ]);

    const scopeRouteOps = pendingOps.filter(
      (op) => op.scopeId === scopeId && op.entityType === "candidate_route"
    );

    const result: VisibleEntityOverlay[] = [];
    const seenIds = new Set<string>();
    for (const row of rows) {
      seenIds.add(row.id);
      const routeTargetKey = `candidate_route:${row.id}`;
      const entityOps = scopeRouteOps.filter((op) => op.entityId === row.id);
      const unreconciledScopeOps = scopeRouteOps.filter(
        (op) => !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, routeTargetKey)
      );
      const badge = computeEntitySyncBadge(entityOps);
      const hasCleanPendingDelete =
        unreconciledScopeOps.some(
          (op) => op.entityId === row.id && op.commandType === "route.delete" && op.status === "PENDING"
        ) &&
        !badge.hasConflict &&
        !badge.hasTerminalFailure;
      if (hasCleanPendingDelete) {
        continue;
      }
      const latestPreimage = await this.findLatestUnreconciledPreimageInTx(this.db, {
        entityType: "candidate_route",
        entityId: row.id,
        reconciledTargetsByOpId,
      });
      const baseData =
        parseJsonRecord(latestPreimage?.optimistic_image_json ?? row.payload_json) ?? {};
      const data = this.applyPendingCandidateRouteNonStructuralOverlay(
        baseData,
        unreconciledScopeOps,
        latestPreimage?.seq ?? 0,
        row.id
      );
      result.push({
        id: row.id,
        scopeId: row.scope_id ?? scopeId,
        entityType: "candidate_route",
        version: readEntityVersionFromSnapshot("candidate_route", data) ?? row.version,
        data,
        hasOptimisticStructuralOverlay: latestPreimage !== null,
        ...badge,
      });
    }

    // Overlay unconfirmed offline route.create drafts for local-first visibility
    for (const op of scopeRouteOps) {
      if (op.commandType === "route.create" && !seenIds.has(op.entityId)) {
        seenIds.add(op.entityId);
        const routeTargetKey = `candidate_route:${op.entityId}`;
        const entityOps = scopeRouteOps.filter((candidate) => candidate.entityId === op.entityId);
        const unreconciledScopeOps = scopeRouteOps.filter(
          (candidate) =>
            !isTargetReconciledForOp(reconciledTargetsByOpId, candidate.operationId, routeTargetKey)
        );
        const badge = computeEntitySyncBadge(entityOps);
        const hasCleanPendingDelete =
          unreconciledScopeOps.some(
            (c) =>
              c.entityId === op.entityId && c.commandType === "route.delete" && c.status === "PENDING"
          ) &&
          !badge.hasConflict &&
          !badge.hasTerminalFailure;
        if (hasCleanPendingDelete) {
          continue;
        }
        const latestPreimage = await this.findLatestUnreconciledPreimageInTx(this.db, {
          entityType: "candidate_route",
          entityId: op.entityId,
          reconciledTargetsByOpId,
        });
        const draft = parseJsonRecord(op.payloadJson) ?? {};
        const synthesizedBase: Record<string, unknown> = {
          id: op.entityId,
          trip_id: tripId,
          scope_id: scopeId,
          version: 1,
          route_revision: 1,
          is_anchor: Boolean(draft.is_anchor),
          main_stops: Array.isArray(draft.main_stops) ? draft.main_stops : [],
          transits: Array.isArray(draft.transits) ? draft.transits : [],
          day_trips: Array.isArray(draft.day_trips) ? draft.day_trips : [],
          cost_lines: Array.isArray(draft.cost_lines) ? draft.cost_lines : [],
          day_budget_contexts: Array.isArray(draft.day_budget_contexts)
            ? draft.day_budget_contexts
            : [],
          ...draft,
        };
        const baseData = latestPreimage
          ? (parseJsonRecord(latestPreimage.optimistic_image_json) ?? synthesizedBase)
          : synthesizedBase;
        const data = this.applyPendingCandidateRouteNonStructuralOverlay(
          baseData,
          unreconciledScopeOps,
          latestPreimage?.seq ?? op.seq,
          op.entityId
        );
        result.push({
          id: op.entityId,
          scopeId,
          entityType: "candidate_route",
          version: readEntityVersionFromSnapshot("candidate_route", data) ?? 1,
          data,
          hasOptimisticStructuralOverlay: latestPreimage !== null,
          ...badge,
        });
      }
    }
    return result.sort((a, b) => {
      const aAnchor = a.data.is_anchor === true ? 1 : 0;
      const bAnchor = b.data.is_anchor === true ? 1 : 0;
      if (aAnchor !== bAnchor) {
        return bAnchor - aAnchor;
      }
      return a.id.localeCompare(b.id);
    });
  }

  async getCandidateRoute(routeId: string): Promise<VisibleEntityOverlay | null> {
    const [row, pendingOps] = await Promise.all([
      this.db.getFirstAsync<RawPayloadCacheRow>(
        "SELECT id, scope_id, version, deleted_at, payload_json FROM server_candidate_routes " +
          "WHERE id = ? AND deleted_at IS NULL",
        routeId
      ),
      this.listAllPendingOperations(),
    ]);
    const routeTargetKey = `candidate_route:${routeId}`;

    if (!row) {
      const createOp = pendingOps.find(
        (op) =>
          op.entityType === "candidate_route" &&
          op.entityId === routeId &&
          op.commandType === "route.create"
      );
      if (!createOp) {
        return null;
      }
      if (!(await this.isScopeAccessible(createOp.scopeId))) {
        return null;
      }
      const reconciledTargetsByOpId = await this.loadReconciledTargetsByOpIdInTx(
        this.db,
        createOp.scopeId
      );
      const scopeRouteOps = pendingOps.filter(
        (op) => op.scopeId === createOp.scopeId && op.entityType === "candidate_route"
      );
      const entityOps = scopeRouteOps.filter((op) => op.entityId === routeId);
      const unreconciledScopeOps = scopeRouteOps.filter(
        (op) => !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, routeTargetKey)
      );
      const badge = computeEntitySyncBadge(entityOps);
      const hasCleanPendingDelete =
        unreconciledScopeOps.some(
          (c) => c.entityId === routeId && c.commandType === "route.delete" && c.status === "PENDING"
        ) &&
        !badge.hasConflict &&
        !badge.hasTerminalFailure;
      if (hasCleanPendingDelete) {
        return null;
      }
      const latestPreimage = await this.findLatestUnreconciledPreimageInTx(this.db, {
        entityType: "candidate_route",
        entityId: routeId,
        reconciledTargetsByOpId,
      });
      const tripId = extractTripIdFromScopeId(createOp.scopeId) ?? "";
      const draft = parseJsonRecord(createOp.payloadJson) ?? {};
      const synthesizedBase: Record<string, unknown> = {
        id: routeId,
        trip_id: tripId,
        scope_id: createOp.scopeId,
        version: 1,
        route_revision: 1,
        is_anchor: Boolean(draft.is_anchor),
        main_stops: Array.isArray(draft.main_stops) ? draft.main_stops : [],
        transits: Array.isArray(draft.transits) ? draft.transits : [],
        day_trips: Array.isArray(draft.day_trips) ? draft.day_trips : [],
        cost_lines: Array.isArray(draft.cost_lines) ? draft.cost_lines : [],
        day_budget_contexts: Array.isArray(draft.day_budget_contexts)
          ? draft.day_budget_contexts
          : [],
        ...draft,
      };
      const baseData = latestPreimage
        ? (parseJsonRecord(latestPreimage.optimistic_image_json) ?? synthesizedBase)
        : synthesizedBase;
      const data = this.applyPendingCandidateRouteNonStructuralOverlay(
        baseData,
        unreconciledScopeOps,
        latestPreimage?.seq ?? createOp.seq,
        routeId
      );
      return {
        id: routeId,
        scopeId: createOp.scopeId,
        entityType: "candidate_route",
        version: readEntityVersionFromSnapshot("candidate_route", data) ?? 1,
        data,
        hasOptimisticStructuralOverlay: latestPreimage !== null,
        ...badge,
      };
    }

    if (row.scope_id && !(await this.isScopeAccessible(row.scope_id))) {
      return null;
    }
    const reconciledTargetsByOpId = row.scope_id
      ? await this.loadReconciledTargetsByOpIdInTx(this.db, row.scope_id)
      : new Map<string, ReadonlySet<string>>();
    const latestPreimage = await this.findLatestUnreconciledPreimageInTx(this.db, {
      entityType: "candidate_route",
      entityId: routeId,
      reconciledTargetsByOpId,
    });
    const scopeRouteOps = pendingOps.filter(
      (op) =>
        op.entityType === "candidate_route" &&
        (row.scope_id ? op.scopeId === row.scope_id : op.entityId === routeId)
    );
    const entityOps = scopeRouteOps.filter((op) => op.entityId === routeId);
    const unreconciledScopeOps = scopeRouteOps.filter(
      (op) => !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, routeTargetKey)
    );
    const baseData =
      parseJsonRecord(latestPreimage?.optimistic_image_json ?? row.payload_json) ?? {};
    const data = this.applyPendingCandidateRouteNonStructuralOverlay(
      baseData,
      unreconciledScopeOps,
      latestPreimage?.seq ?? 0,
      routeId
    );
    return {
      id: row.id,
      scopeId: row.scope_id ?? null,
      entityType: "candidate_route",
      version: readEntityVersionFromSnapshot("candidate_route", data) ?? row.version,
      data,
      hasOptimisticStructuralOverlay: latestPreimage !== null,
      ...computeEntitySyncBadge(entityOps),
    };
  }

  private async buildOfflineOriginTripPlanOverlay(offlineOrigin: {
    readonly planId: string;
    readonly scopeId: string;
    readonly originOp: PendingOperationRecord;
    readonly baseWire: Record<string, unknown>;
    readonly reconciledTargetsByOpId: ReadonlyMap<string, ReadonlySet<string>>;
  }): Promise<VisibleEntityOverlay> {
    const [pendingOps, latestPostOriginPreimage] = await Promise.all([
      this.listAllPendingOperations(),
      this.findLatestUnreconciledPreimageInTx(this.db, {
        entityType: "trip_plan",
        entityId: offlineOrigin.planId,
        reconciledTargetsByOpId: offlineOrigin.reconciledTargetsByOpId,
        minSeqExclusive: offlineOrigin.originOp.seq,
      }),
    ]);
    const planTargetKey = `trip_plan:${offlineOrigin.planId}`;
    const planOps = pendingOps.filter(
      (op) =>
        (op.entityType === "trip_plan" && op.entityId === offlineOrigin.planId) ||
        op.operationId === offlineOrigin.originOp.operationId
    );
    const unreconciledPlanOps = planOps.filter(
      (op) =>
        !isTargetReconciledForOp(offlineOrigin.reconciledTargetsByOpId, op.operationId, planTargetKey)
    );
    const baseData = latestPostOriginPreimage
      ? (parseJsonRecord(latestPostOriginPreimage.optimistic_image_json) ?? offlineOrigin.baseWire)
      : offlineOrigin.baseWire;
    const data = this.applyPendingTripPlanNonStructuralOverlay(
      baseData,
      unreconciledPlanOps,
      Math.max(latestPostOriginPreimage?.seq ?? 0, offlineOrigin.originOp.seq)
    );
    return {
      id: offlineOrigin.planId,
      scopeId: offlineOrigin.scopeId,
      entityType: "trip_plan",
      version: readEntityVersionFromSnapshot("trip_plan", data) ?? 1,
      data,
      hasOptimisticStructuralOverlay: latestPostOriginPreimage !== null,
      ...computeEntitySyncBadge(planOps),
    };
  }

  async getTripPlanForTrip(tripId: string): Promise<VisibleEntityOverlay | null> {
    const scopeId = tripScopeId(tripId);
    if (!(await this.isScopeAccessible(scopeId))) {
      return null;
    }

    // Prioritize an active pending `trip.start_known_route` or `trip.finalize_route`
    // (including re-finalization onto a cached server TripPlan) before reading the cached
    // server row directly, using the cached server plan as reconciliation input.
    const offlineOrigin = await this.resolvePendingOfflinePlanInTx(this.db, { tripId });
    if (offlineOrigin) {
      return this.buildOfflineOriginTripPlanOverlay(offlineOrigin);
    }

    const row = await this.db.getFirstAsync<{
      id: string;
      scope_id: string;
      plan_revision: number;
      payload_json: string;
    }>(
      "SELECT id, scope_id, plan_revision, payload_json FROM server_trip_plans WHERE trip_id = ? LIMIT 1",
      tripId
    );
    if (row) {
      return this.getTripPlan(row.id);
    }
    return null;
  }

  async getTripPlan(planId: string): Promise<VisibleEntityOverlay | null> {
    // Prioritize an active pending lifecycle finalization / re-finalization consistently
    // with `getTripPlanForTrip` and `getEffectiveTripPlanWireInTx`.
    const offlineOrigin = await this.resolvePendingOfflinePlanInTx(this.db, { planId });
    if (offlineOrigin) {
      if (!(await this.isScopeAccessible(offlineOrigin.scopeId))) {
        return null;
      }
      return this.buildOfflineOriginTripPlanOverlay(offlineOrigin);
    }

    const row = await this.db.getFirstAsync<{
      id: string;
      scope_id: string;
      plan_revision: number;
      payload_json: string;
    }>(
      "SELECT id, scope_id, plan_revision, payload_json FROM server_trip_plans WHERE id = ?",
      planId
    );
    if (!row) {
      return null;
    }
    if (!(await this.isScopeAccessible(row.scope_id))) {
      return null;
    }
    const [pendingOps, reconciledTargetsByOpId] = await Promise.all([
      this.listAllPendingOperations(),
      this.loadReconciledTargetsByOpIdInTx(this.db, row.scope_id),
    ]);
    const latestPreimage = await this.findLatestUnreconciledPreimageInTx(this.db, {
      entityType: "trip_plan",
      entityId: planId,
      reconciledTargetsByOpId,
    });
    const planTargetKey = `trip_plan:${planId}`;
    const entityOps = pendingOps.filter(
      (op) => op.entityType === "trip_plan" && op.entityId === planId
    );
    const unreconciledEntityOps = entityOps.filter(
      (op) => !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, planTargetKey)
    );
    const baseData =
      parseJsonRecord(latestPreimage?.optimistic_image_json ?? row.payload_json) ?? {};
    const data = this.applyPendingTripPlanNonStructuralOverlay(
      baseData,
      unreconciledEntityOps,
      latestPreimage?.seq ?? 0
    );
    return {
      id: row.id,
      scopeId: row.scope_id,
      entityType: "trip_plan",
      version: readEntityVersionFromSnapshot("trip_plan", data) ?? row.plan_revision,
      data,
      hasOptimisticStructuralOverlay: latestPreimage !== null,
      ...computeEntitySyncBadge(entityOps),
    };
  }

  async getTripBudgetForTrip(tripId: string): Promise<VisibleEntityOverlay | null> {
    const scopeId = tripScopeId(tripId);
    if (!(await this.isScopeAccessible(scopeId))) {
      return null;
    }
    const [row, pendingOps, tripRow, offlinePlan] = await Promise.all([
      this.db.getFirstAsync<{
        id: string;
        scope_id: string;
        version: number;
        payload_json: string;
      }>(
        "SELECT id, scope_id, version, payload_json FROM server_trip_budgets WHERE trip_id = ? LIMIT 1",
        tripId
      ),
      this.listAllPendingOperations(),
      this.db.getFirstAsync<{ base_currency: string }>(
        "SELECT base_currency FROM server_trips WHERE id = ?",
        tripId
      ),
      this.resolvePendingOfflinePlanInTx(this.db, { tripId }),
    ]);

    // Prioritize an active pending lifecycle finalization / re-finalization over the cached
    // server budget row, preserving any immutable SET baseline while updating forecast estimates
    // and never re-applying a step whose `trip_budget` change was already cached by partial pull.
    if (offlinePlan) {
      const firstStepOp = offlinePlan.lifecycleSteps[0]?.op ?? offlinePlan.originOp;
      const firstPayload = parseJsonRecord(firstStepOp.payloadJson) ?? {};
      const budgetId =
        row?.id ??
        (typeof firstPayload.budget_id === "string" && firstPayload.budget_id.trim().length > 0
          ? firstPayload.budget_id.trim()
          : firstStepOp.operationId);
      const budgetTargetKey = `trip_budget:${budgetId}`;
      const resolvedCurrency =
        offlinePlan.tripCurrency ??
        tripRow?.base_currency ??
        (await this.resolveTripCurrencyInTx(this.db, tripId, pendingOps));
      const allBudgetOps = pendingOps.filter(
        (op) =>
          op.entityType === "trip_budget" &&
          (op.entityId === budgetId || op.scopeId === scopeId) &&
          !isTargetReconciledForOp(
            offlinePlan.reconciledTargetsByOpId,
            op.operationId,
            budgetTargetKey
          )
      );
      const badgeOps = pendingOps.filter(
        (op) =>
          (op.entityType === "trip_budget" && (op.entityId === budgetId || op.scopeId === scopeId)) ||
          op.operationId === offlinePlan.originOp.operationId
      );

      let lastReconciledBudgetStepSeq = 0;
      if (row !== null) {
        for (const step of offlinePlan.lifecycleSteps) {
          if (
            isTargetReconciledForOp(
              offlinePlan.reconciledTargetsByOpId,
              step.op.operationId,
              budgetTargetKey
            )
          ) {
            lastReconciledBudgetStepSeq = Math.max(lastReconciledBudgetStepSeq, step.op.seq);
          }
        }
      }

      let currentBudgetWire: Record<string, unknown> | null = parseJsonRecord(
        row?.payload_json ?? null
      );
      let lastAnchorSeq = 0;
      for (const step of offlinePlan.lifecycleSteps) {
        if (step.op.seq <= lastReconciledBudgetStepSeq && row !== null) {
          currentBudgetWire = parseJsonRecord(row.payload_json) ?? currentBudgetWire;
          lastAnchorSeq = step.op.seq;
          continue;
        }
        if (currentBudgetWire !== null) {
          const intermediateOps = allBudgetOps.filter(
            (op) => op.seq > lastAnchorSeq && op.seq < step.op.seq
          );
          if (intermediateOps.length > 0) {
            currentBudgetWire = this.applyPendingBudgetOverlay(currentBudgetWire, intermediateOps);
          }
        }
        const isFinalize = step.op.commandType === "trip.finalize_route";
        if (step.routeWire && step.projection) {
          currentBudgetWire = projectOfflineFinalizedBudgetWire({
            budgetId,
            tripId,
            scopeId,
            tripCurrency: resolvedCurrency,
            routeWire: step.routeWire,
            projectedPlan: step.projection,
            isStandardFinalize: isFinalize,
            existingBudgetWire: currentBudgetWire,
          });
        } else if (currentBudgetWire === null) {
          currentBudgetWire = {
            id: budgetId,
            trip_id: tripId,
            scope_id: scopeId,
            version: 1,
            trip_currency: resolvedCurrency,
            currency_registry_version: DEFAULT_CURRENCY_REGISTRY_VERSION,
            initial_target_budget_status: isFinalize ? "SET" : "UNSET",
            initial_target_budget_minor: isFinalize ? "0" : null,
            forecast_revision: 1,
            current_forecast_total_minor: "0",
            actual_spending_total_minor: "0",
            estimates: [],
          };
        }
        lastAnchorSeq = step.op.seq;
      }

      const postOriginBudgetOps = allBudgetOps.filter(
        (op) => op.seq > offlinePlan.originOp.seq
      );
      const data = this.applyPendingBudgetOverlay(currentBudgetWire ?? {}, postOriginBudgetOps);
      return {
        id: budgetId,
        scopeId,
        entityType: "trip_budget",
        version:
          readEntityVersionFromSnapshot("trip_budget", data) ?? (row ? row.version + 1 : 1),
        data,
        hasOptimisticStructuralOverlay: false,
        ...computeEntitySyncBadge(badgeOps),
      };
    }

    if (!row) {
      const scopeOps = pendingOps.filter(
        (op) => op.scopeId === scopeId && op.status === "PENDING"
      );
      const originOp = [...scopeOps]
        .reverse()
        .find(
          (op) =>
            op.commandType === "trip.start_known_route" || op.commandType === "trip.finalize_route"
        );
      if (!originOp) {
        return null;
      }
      const superseded = scopeOps.some(
        (later) => later.seq > originOp.seq && later.commandType === "trip.return_to_exploring"
      );
      if (superseded) {
        return null;
      }
      const p = parseJsonRecord(originOp.payloadJson) ?? {};
      const budgetId =
        typeof p.budget_id === "string" && p.budget_id.trim().length > 0
          ? p.budget_id.trim()
          : originOp.operationId;
      const budgetOps = pendingOps.filter(
        (op) =>
          (op.entityType === "trip_budget" && (op.entityId === budgetId || op.scopeId === scopeId)) ||
          op.operationId === originOp.operationId
      );
      const isFinalize = originOp.commandType === "trip.finalize_route";
      const resolvedCurrency =
        tripRow?.base_currency ??
        (await this.resolveTripCurrencyInTx(this.db, tripId, pendingOps));
      const baseData: Record<string, unknown> = {
        id: budgetId,
        trip_id: tripId,
        scope_id: scopeId,
        version: 1,
        trip_currency: resolvedCurrency,
        currency_registry_version: DEFAULT_CURRENCY_REGISTRY_VERSION,
        initial_target_budget_status: isFinalize ? "SET" : "UNSET",
        initial_target_budget_minor: isFinalize ? "0" : null,
        forecast_revision: 1,
        current_forecast_total_minor: "0",
        actual_spending_total_minor: "0",
        estimates: [],
      };
      const data = this.applyPendingBudgetOverlay(baseData, budgetOps);
      return {
        id: budgetId,
        scopeId,
        entityType: "trip_budget",
        version: 1,
        data,
        hasOptimisticStructuralOverlay: false,
        ...computeEntitySyncBadge(budgetOps),
      };
    }
    const reconciledTargetsByOpId = await this.loadReconciledTargetsByOpIdInTx(
      this.db,
      row.scope_id
    );
    const budgetTargetKey = `trip_budget:${row.id}`;
    const entityOps = pendingOps.filter(
      (op) => op.entityType === "trip_budget" && op.entityId === row.id
    );
    const unreconciledEntityOps = entityOps.filter(
      (op) => !isTargetReconciledForOp(reconciledTargetsByOpId, op.operationId, budgetTargetKey)
    );
    const baseData = parseJsonRecord(row.payload_json) ?? {};
    const data = this.applyPendingBudgetOverlay(baseData, unreconciledEntityOps);
    return {
      id: row.id,
      scopeId: row.scope_id,
      entityType: "trip_budget",
      version: row.version,
      data,
      hasOptimisticStructuralOverlay: false,
      ...computeEntitySyncBadge(entityOps),
    };
  }

  async listPlaces(): Promise<VisibleEntityOverlay[]> {
    const [rows, pendingOps] = await Promise.all([
      this.db.getAllAsync<{ id: string; version: number; payload_json: string }>(
        "SELECT id, version, payload_json FROM server_places WHERE deleted_at IS NULL ORDER BY id ASC"
      ),
      this.listAllPendingOperations(),
    ]);
    const seenIds = new Set<string>();
    const results: VisibleEntityOverlay[] = rows.map((row) => {
      seenIds.add(row.id);
      const entityOps = pendingOps.filter(
        (op) => op.entityType === "place" && op.entityId === row.id
      );
      return {
        id: row.id,
        scopeId: null,
        entityType: "place",
        version: row.version,
        data: parseJsonRecord(row.payload_json) ?? {},
        hasOptimisticStructuralOverlay: false,
        ...computeEntitySyncBadge(entityOps),
      };
    });

    // Overlay unconfirmed offline place.create_manual drafts (private Unverified local-first)
    for (const op of pendingOps) {
      if (
        op.entityType === "place" &&
        op.commandType === "place.create_manual" &&
        !seenIds.has(op.entityId)
      ) {
        seenIds.add(op.entityId);
        const entityOps = pendingOps.filter(
          (candidate) => candidate.entityType === "place" && candidate.entityId === op.entityId
        );
        const draft = parseJsonRecord(op.payloadJson) ?? {};
        results.push({
          id: op.entityId,
          scopeId: null,
          entityType: "place",
          version: 0,
          data: {
            id: op.entityId,
            source_type: "MANUAL_USER",
            is_verified: false,
            ...draft,
          },
          hasOptimisticStructuralOverlay: false,
          ...computeEntitySyncBadge(entityOps),
        });
      }
    }

    // Also project provider place snapshots queued atomically inside `wishlist.upsert`
    for (const op of pendingOps) {
      if (op.entityType !== "wishlist_item" || op.commandType !== "wishlist.upsert") {
        continue;
      }
      const draft = parseJsonRecord(op.payloadJson) ?? {};
      const placeId = typeof draft.place_id === "string" ? draft.place_id : "";
      const snap =
        draft.place_snapshot && typeof draft.place_snapshot === "object"
          ? (draft.place_snapshot as Record<string, unknown>)
          : null;
      if (!placeId || !snap || seenIds.has(placeId)) {
        continue;
      }
      seenIds.add(placeId);
      const sourceType = String(snap.source_type ?? "MANUAL_USER");
      results.push({
        id: placeId,
        scopeId: null,
        entityType: "place",
        version: 0,
        data: {
          id: placeId,
          ...snap,
          is_verified: sourceType !== "MANUAL_USER",
        },
        hasOptimisticStructuralOverlay: false,
        ...computeEntitySyncBadge([op]),
      });
    }
    return results;
  }

  async listWishlistItemsForTrip(tripId: string): Promise<VisibleEntityOverlay[]> {
    const scopeId = tripScopeId(tripId);
    if (!(await this.isScopeAccessible(scopeId))) {
      return [];
    }
    const [rows, pendingOps] = await Promise.all([
      this.db.getAllAsync<RawPayloadCacheRow>(
        "SELECT id, scope_id, version, deleted_at, payload_json FROM server_wishlist_items " +
          "WHERE trip_id = ? AND deleted_at IS NULL ORDER BY id ASC",
        tripId
      ),
      this.listAllPendingOperations(),
    ]);
    const seenIds = new Set<string>();
    const results: VisibleEntityOverlay[] = [];
    for (const row of rows) {
      seenIds.add(row.id);
      const entityOps = pendingOps.filter(
        (op) => op.entityType === "wishlist_item" && op.entityId === row.id
      );
      const badge = computeEntitySyncBadge(entityOps);
      const hasCleanPendingRemove =
        entityOps.some((op) => op.commandType === "wishlist.remove" && op.status === "PENDING") &&
        !badge.hasConflict &&
        !badge.hasTerminalFailure;
      if (hasCleanPendingRemove) {
        continue;
      }
      const baseData = parseJsonRecord(row.payload_json) ?? {};
      const data = this.applyPendingWishlistOverlay(baseData, entityOps);
      results.push({
        id: row.id,
        scopeId: row.scope_id ?? scopeId,
        entityType: "wishlist_item",
        version: row.version,
        data,
        hasOptimisticStructuralOverlay: false,
        ...badge,
      });
    }

    // Overlay unconfirmed offline wishlist.upsert drafts
    for (const op of pendingOps) {
      if (
        op.entityType === "wishlist_item" &&
        op.commandType === "wishlist.upsert" &&
        op.scopeId === scopeId &&
        !seenIds.has(op.entityId)
      ) {
        seenIds.add(op.entityId);
        const entityOps = pendingOps.filter(
          (candidate) =>
            candidate.entityType === "wishlist_item" && candidate.entityId === op.entityId
        );
        const badge = computeEntitySyncBadge(entityOps);
        const hasCleanPendingRemove =
          entityOps.some((c) => c.commandType === "wishlist.remove" && c.status === "PENDING") &&
          !badge.hasConflict &&
          !badge.hasTerminalFailure;
        if (hasCleanPendingRemove) {
          continue;
        }
        const draft = parseJsonRecord(op.payloadJson) ?? {};
        const baseData: Record<string, unknown> = {
          id: op.entityId,
          trip_id: tripId,
          scope_id: scopeId,
          ...draft,
        };
        const data = this.applyPendingWishlistOverlay(baseData, entityOps);
        results.push({
          id: op.entityId,
          scopeId,
          entityType: "wishlist_item",
          version: 0,
          data,
          hasOptimisticStructuralOverlay: false,
          ...badge,
        });
      }
    }
    return results;
  }

  /**
   * Computes live visible Solo Trips strictly from local `server_trips` overlaid with
   * `pending_operations` (including child R1.1 entity pending/conflict badges rolled up to the
   * owning Trip, excluding tombstones & revoked scopes), enforcing blocking badge precedence
   * `Conflict > Sync failed > Pending sync > Synced`, sorted by `updated_at DESC, id ASC`.
   */
  async listVisibleTrips(): Promise<VisibleTripView[]> {
    const profile = await this.getAccountProfile();
    const defaultCurrency = profile?.preferredCurrency ?? "USD";
    const scopes = await this.listScopes();
    const revokedScopes = new Set(
      scopes.filter((s) => s.status === "REVOKED" || s.key_locked === 1).map((s) => s.scope_id)
    );
    const serverTrips = await this.listRawServerTrips();
    const pendingOps = await this.listAllPendingOperations();

    interface MutableView {
      id: string;
      scopeId: string;
      mode: "SOLO";
      status: TripResponseDto["status"];
      title: string;
      destinationSummary: string;
      notes: string;
      baseCurrency: string;
      currencyRegistryVersion: string;
      expectedTravelers: number;
      startTimezone: string | null;
      endTimezone: string | null;
      startAtUtc: string | null;
      endAtUtc: string | null;
      version: number;
      createdAt: string;
      updatedAt: string;
      deleted: boolean;
      syncBadge: SyncBadge;
      hasConflict: boolean;
      hasTerminalFailure: boolean;
      pendingCount: number;
    }

    const stateById = new Map<string, MutableView>();

    for (const trip of serverTrips) {
      if (revokedScopes.has(trip.scope_id)) {
        continue;
      }
      stateById.set(trip.id, {
        id: trip.id,
        scopeId: trip.scope_id,
        mode: "SOLO",
        status: trip.status,
        title: trip.title,
        destinationSummary: trip.destination_summary,
        notes: trip.notes,
        baseCurrency: trip.base_currency,
        currencyRegistryVersion: trip.currency_registry_version,
        expectedTravelers: trip.expected_travelers,
        startTimezone: trip.start_timezone ?? null,
        endTimezone: trip.end_timezone ?? null,
        startAtUtc: trip.start_at_utc ?? null,
        endAtUtc: trip.end_at_utc ?? null,
        version: trip.version,
        createdAt: trip.created_at,
        updatedAt: trip.updated_at,
        deleted: trip.deleted_at !== null && trip.deleted_at !== undefined,
        syncBadge: "Synced",
        hasConflict: false,
        hasTerminalFailure: false,
        pendingCount: 0,
      });
    }

    for (const op of pendingOps) {
      if (revokedScopes.has(op.scopeId)) {
        continue;
      }
      const parsed = parseJsonRecord(op.payloadJson) ?? {};
      const hasField = (k: string): boolean => Object.prototype.hasOwnProperty.call(parsed, k);
      const owningTripId =
        op.entityType === "trip" ? op.entityId : extractTripIdFromScopeId(op.scopeId);
      if (!owningTripId) {
        continue;
      }
      const existing = stateById.get(owningTripId);
      const nextHasConflict = (existing?.hasConflict ?? false) || op.status === "CONFLICT";
      const nextHasTerminalFailure =
        (existing?.hasTerminalFailure ?? false) || op.status === "FAILED_TERMINAL";
      const nextPendingCount = (existing?.pendingCount ?? 0) + 1;
      const mergedBadge: SyncBadge = nextHasConflict
        ? "Conflict"
        : nextHasTerminalFailure
          ? "Sync failed"
          : "Pending sync";

      if (op.commandType === "trip.create") {
        stateById.set(owningTripId, {
          id: owningTripId,
          scopeId: op.scopeId,
          mode: "SOLO",
          status: "EXPLORING",
          title: typeof parsed.title === "string" ? parsed.title : "",
          destinationSummary:
            typeof parsed.destination_summary === "string" ? parsed.destination_summary : "",
          notes: typeof parsed.notes === "string" ? parsed.notes : "",
          baseCurrency:
            typeof parsed.base_currency === "string" ? parsed.base_currency : defaultCurrency,
          currencyRegistryVersion: DEFAULT_CURRENCY_REGISTRY_VERSION,
          expectedTravelers:
            typeof parsed.expected_travelers === "number" ? parsed.expected_travelers : 1,
          startTimezone: typeof parsed.start_timezone === "string" ? parsed.start_timezone : null,
          endTimezone: typeof parsed.end_timezone === "string" ? parsed.end_timezone : null,
          startAtUtc: typeof parsed.start_at_utc === "string" ? parsed.start_at_utc : null,
          endAtUtc: typeof parsed.end_at_utc === "string" ? parsed.end_at_utc : null,
          version: existing?.version ?? 0,
          createdAt: existing?.createdAt ?? op.clientCreatedAt,
          updatedAt: op.clientCreatedAt,
          deleted: false,
          syncBadge: mergedBadge,
          hasConflict: nextHasConflict,
          hasTerminalFailure: nextHasTerminalFailure,
          pendingCount: nextPendingCount,
        });
      } else if (op.commandType === "trip.update" && existing) {
        stateById.set(owningTripId, {
          ...existing,
          title:
            hasField("title") && typeof parsed.title === "string" ? parsed.title : existing.title,
          destinationSummary:
            hasField("destination_summary") && typeof parsed.destination_summary === "string"
              ? parsed.destination_summary
              : existing.destinationSummary,
          notes:
            hasField("notes") && typeof parsed.notes === "string" ? parsed.notes : existing.notes,
          baseCurrency:
            hasField("base_currency") && typeof parsed.base_currency === "string"
              ? parsed.base_currency
              : existing.baseCurrency,
          expectedTravelers:
            hasField("expected_travelers") && typeof parsed.expected_travelers === "number"
              ? parsed.expected_travelers
              : existing.expectedTravelers,
          startTimezone: hasField("start_timezone")
            ? typeof parsed.start_timezone === "string"
              ? parsed.start_timezone
              : null
            : existing.startTimezone,
          endTimezone: hasField("end_timezone")
            ? typeof parsed.end_timezone === "string"
              ? parsed.end_timezone
              : null
            : existing.endTimezone,
          startAtUtc: hasField("start_at_utc")
            ? typeof parsed.start_at_utc === "string"
              ? parsed.start_at_utc
              : null
            : existing.startAtUtc,
          endAtUtc: hasField("end_at_utc")
            ? typeof parsed.end_at_utc === "string"
              ? parsed.end_at_utc
              : null
            : existing.endAtUtc,
          updatedAt:
            op.clientCreatedAt > existing.updatedAt ? op.clientCreatedAt : existing.updatedAt,
          deleted: false,
          syncBadge: mergedBadge,
          hasConflict: nextHasConflict,
          hasTerminalFailure: nextHasTerminalFailure,
          pendingCount: nextPendingCount,
        });
      } else if (op.commandType === "trip.delete" && existing) {
        stateById.set(owningTripId, {
          ...existing,
          deleted: op.status === "PENDING" && !nextHasConflict && !nextHasTerminalFailure,
          syncBadge: mergedBadge,
          hasConflict: nextHasConflict,
          hasTerminalFailure: nextHasTerminalFailure,
          pendingCount: nextPendingCount,
        });
      } else if (existing) {
        // Roll up R1.1 lifecycle/route/plan/budget/wishlist pending/conflict status onto owning Trip.
        const nextStatus =
          op.status === "PENDING" && !nextHasConflict && !nextHasTerminalFailure
            ? op.commandType === "trip.finalize_route" ||
              op.commandType === "trip.start_known_route"
              ? "PLANNING"
              : op.commandType === "trip.return_to_exploring"
                ? "EXPLORING"
                : existing.status
            : existing.status;
        stateById.set(owningTripId, {
          ...existing,
          status: nextStatus,
          syncBadge: mergedBadge,
          hasConflict: nextHasConflict,
          hasTerminalFailure: nextHasTerminalFailure,
          pendingCount: nextPendingCount,
        });
      }
    }

    return Array.from(stateById.values())
      .filter((item) => !item.deleted)
      .sort((a, b) => {
        if (a.updatedAt !== b.updatedAt) {
          return b.updatedAt.localeCompare(a.updatedAt);
        }
        return a.id.localeCompare(b.id);
      })
      .map(({ deleted: _deleted, ...view }) => view);
  }

  async getVisibleTrip(tripId: string): Promise<VisibleTripView | null> {
    const all = await this.listVisibleTrips();
    return all.find((item) => item.id === tripId) ?? null;
  }
}
