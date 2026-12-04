/**
 * Production encrypted per-account local SQLite sync store (plan v1.5 §5.2–§5.3).
 *
 * Separates authoritative server state (`server_trips`, `account_profile`, `entitlement_scopes`)
 * from device-local `pending_operations` and non-lossy `sync_conflicts`, enforcing:
 * - Atomic `ACK-before-pull` and `pull-before-ACK` (`origin_operation_id`) reconciliation
 * - Dependent per-entity `base_version` rebasing
 * - Cryptographic-erasure-ready scope lock & purge (`entitlement_scopes.key_locked = 1`)
 * - Staging-table snapshot swap after RFC 8785 JCS SHA-256 checksum verification
 * - Blocking badge precedence (`Conflict` > `Sync failed` > `Pending sync` > `Synced`)
 */

import type {
  AccountProfileResponseDto,
  BootstrapAccountResponseDto,
  EntitlementEventResponseDto,
  SyncChangeResponseDto,
  SyncSnapshotResponseDto,
  SyncTripCommandPayloadDto,
  TripResponseDto,
} from "../api/errors";
import type { EncryptedSqliteAdapter } from "../database/sqlite";
import {
  compareCursor,
  computeSnapshotChecksum,
  isValidCursor,
  SyncChecksumError,
  tripScopeId,
  ZERO_CURSOR,
} from "./cursor";

export const LOCAL_ACCOUNT_SCHEMA_VERSION = 1;
export const DEFAULT_CURRENCY_REGISTRY_VERSION = "iso4217-subset/v1";

export type SyncBadge = "Pending sync" | "Synced" | "Conflict" | "Sync failed";
export type SyncCommandType = "trip.create" | "trip.update" | "trip.delete";
export type PendingOpStatus = "PENDING" | "CONFLICT" | "FAILED_TERMINAL";
export type ConflictResolutionStatus = "OPEN" | "RESOLVED" | "DISCARDED";
export type SyncAuthState =
  | "AUTHENTICATED"
  | "REAUTH_REQUIRED"
  | "LOCKED_REAUTH_REQUIRED"
  | "OFFLINE";
export type SyncProtocolState = "OK" | "UPGRADE_REQUIRED";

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

export interface PendingOperationRecord {
  readonly seq: number;
  readonly operationId: string;
  readonly entityId: string;
  readonly scopeId: string;
  readonly commandType: SyncCommandType;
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
  readonly entityId: string;
  readonly scopeId: string;
  readonly localDraft: SyncTripCommandPayloadDto;
  readonly serverSnapshot: TripResponseDto | null;
  readonly serverVersion: number | null;
  readonly resolutionStatus: ConflictResolutionStatus;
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

const LOCAL_SYNC_SCHEMA_DDL = `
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

CREATE TABLE IF NOT EXISTS pending_operations (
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
);

CREATE TABLE IF NOT EXISTS sync_conflicts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  operation_id TEXT NOT NULL UNIQUE,
  entity_id TEXT NOT NULL,
  scope_id TEXT NOT NULL,
  local_draft_json TEXT NOT NULL,
  server_snapshot_json TEXT NULL,
  server_version INTEGER NULL,
  resolution_status TEXT NOT NULL DEFAULT 'OPEN' CHECK (resolution_status IN ('OPEN', 'RESOLVED', 'DISCARDED')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staging_snapshot_trips (
  id TEXT PRIMARY KEY NOT NULL,
  scope_id TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'SOLO',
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

PRAGMA user_version = ${LOCAL_ACCOUNT_SCHEMA_VERSION};
`;

interface RawAccountProfileRow {
  account_id: string;
  display_name: string;
  preferred_locale: string;
  preferred_currency: string;
  home_timezone: string;
  session_epoch: number;
  current_session_id: string;
  version: number;
  updated_at: string;
}

interface RawServerTripRow {
  id: string;
  scope_id: string;
  mode: "SOLO";
  status: TripResponseDto["status"];
  title: string;
  destination_summary: string;
  notes: string;
  base_currency: string;
  currency_registry_version: string;
  expected_travelers: number;
  start_timezone: string | null;
  end_timezone: string | null;
  start_at_utc: string | null;
  end_at_utc: string | null;
  version: number;
  deleted_at: string | null;
  created_at: string;
  updated_at: string;
}

interface RawPendingRow {
  seq: number;
  operation_id: string;
  entity_id: string;
  scope_id: string;
  command_type: SyncCommandType;
  base_version: number | null;
  payload_json: string;
  client_created_at: string;
  status: PendingOpStatus;
  error_code: string | null;
  error_detail: string | null;
  retry_count: number;
}

interface RawConflictRow {
  id: number;
  operation_id: string;
  entity_id: string;
  scope_id: string;
  local_draft_json: string;
  server_snapshot_json: string | null;
  server_version: number | null;
  resolution_status: ConflictResolutionStatus;
  created_at: string;
}

function mapPendingRow(row: RawPendingRow): PendingOperationRecord {
  return {
    seq: row.seq,
    operationId: row.operation_id,
    entityId: row.entity_id,
    scopeId: row.scope_id,
    commandType: row.command_type,
    baseVersion: row.base_version,
    payloadJson: row.payload_json,
    clientCreatedAt: row.client_created_at,
    status: row.status,
    errorCode: row.error_code,
    errorDetail: row.error_detail,
    retryCount: row.retry_count,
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
    notes: dto.notes,
    base_currency: dto.base_currency,
    currency_registry_version: dto.currency_registry_version,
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

function coerceChangePayloadToTrip(change: SyncChangeResponseDto): RawServerTripRow {
  const p = change.payload;
  const optStr = (key: string): string | null => {
    const val = p[key];
    return typeof val === "string" ? val : null;
  };
  return {
    id: typeof p.id === "string" ? p.id : change.entity_id,
    scope_id: typeof p.scope_id === "string" ? p.scope_id : change.scope_id,
    mode: "SOLO",
    status: (typeof p.status === "string" ? p.status : "EXPLORING") as TripResponseDto["status"],
    title: typeof p.title === "string" ? p.title : "",
    destination_summary:
      typeof p.destination_summary === "string" ? p.destination_summary : "",
    notes: typeof p.notes === "string" ? p.notes : "",
    base_currency: typeof p.base_currency === "string" ? p.base_currency : "USD",
    currency_registry_version:
      typeof p.currency_registry_version === "string"
        ? p.currency_registry_version
        : DEFAULT_CURRENCY_REGISTRY_VERSION,
    expected_travelers: typeof p.expected_travelers === "number" ? p.expected_travelers : 1,
    start_timezone: optStr("start_timezone"),
    end_timezone: optStr("end_timezone"),
    start_at_utc: optStr("start_at_utc"),
    end_at_utc: optStr("end_at_utc"),
    version: typeof p.version === "number" ? p.version : change.entity_version,
    deleted_at: optStr("deleted_at"),
    created_at: typeof p.created_at === "string" ? p.created_at : change.occurred_at,
    updated_at: typeof p.updated_at === "string" ? p.updated_at : change.occurred_at,
  };
}

function stripUndefinedFields(
  input: SyncTripCommandPayloadDto
): Record<string, string | number | null> {
  const out: Record<string, string | number | null> = {};
  for (const [key, value] of Object.entries(input)) {
    if (value !== undefined) {
      out[key] = value as string | number | null;
    }
  }
  return out;
}

export class SyncStore {
  constructor(private readonly db: EncryptedSqliteAdapter) {}

  async initialize(): Promise<number> {
    await this.db.execAsync(LOCAL_SYNC_SCHEMA_DDL);
    const row = await this.db.getFirstAsync<{ user_version: number }>("PRAGMA user_version");
    return row?.user_version ?? LOCAL_ACCOUNT_SCHEMA_VERSION;
  }

  async saveAccountProfile(
    profile: AccountProfileResponseDto | BootstrapAccountResponseDto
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

  async getMeta(key: string, db: EncryptedSqliteAdapter = this.db): Promise<string | null> {
    const row = await db.getFirstAsync<{ value: string }>(
      "SELECT value FROM sync_meta WHERE key = ?",
      key
    );
    return row?.value ?? null;
  }

  async setMeta(key: string, value: string, db: EncryptedSqliteAdapter = this.db): Promise<void> {
    await db.runAsync(
      "INSERT INTO sync_meta (key, value) VALUES (?, ?) " +
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
      key,
      value
    );
  }

  async getCursor(db: EncryptedSqliteAdapter = this.db): Promise<string> {
    const raw = await this.getMeta("cursor", db);
    return raw && isValidCursor(raw) ? raw : ZERO_CURSOR;
  }

  async getControlCursor(db: EncryptedSqliteAdapter = this.db): Promise<string> {
    const raw = await this.getMeta("control_cursor", db);
    return raw && isValidCursor(raw) ? raw : ZERO_CURSOR;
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

  async setLastSyncedAt(isoUtc: string): Promise<void> {
    await this.setMeta("last_synced_at", isoUtc);
  }

  async getLastSyncedAt(): Promise<string | null> {
    return this.getMeta("last_synced_at");
  }

  async getBackoffState(): Promise<SyncBackoffState> {
    const rawFailures = await this.getMeta("consecutive_failures");
    const rawNextRetry = await this.getMeta("next_retry_at");
    const failures = rawFailures ? Number.parseInt(rawFailures, 10) : 0;
    const nextRetryMs = rawNextRetry ? Number.parseInt(rawNextRetry, 10) : Number.NaN;
    return {
      consecutiveFailures: Number.isFinite(failures) && failures > 0 ? failures : 0,
      nextRetryAtMs: Number.isFinite(nextRetryMs) && nextRetryMs > 0 ? nextRetryMs : null,
    };
  }

  async recordBackoff(state: SyncBackoffState): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      await this.setMeta("consecutive_failures", String(Math.max(0, state.consecutiveFailures)), tx);
      await this.setMeta(
        "next_retry_at",
        state.nextRetryAtMs !== null ? String(Math.floor(state.nextRetryAtMs)) : "",
        tx
      );
    });
  }

  async resetBackoff(): Promise<void> {
    await this.recordBackoff({ consecutiveFailures: 0, nextRetryAtMs: null });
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
  }): Promise<void> {
    const scopeId = tripScopeId(params.tripId);
    const payload = stripUndefinedFields({
      title: params.title,
      destination_summary: params.destinationSummary,
      notes: params.notes ?? "",
      base_currency: params.baseCurrency,
      expected_travelers: params.expectedTravelers,
      start_timezone: params.startTimezone,
      end_timezone: params.endTimezone,
      start_at_utc: params.startAtUtc,
      end_at_utc: params.endAtUtc,
    });
    await this.db.withTransactionAsync(async (tx) => {
      await tx.runAsync(
        "INSERT INTO pending_operations " +
          "(operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
          "VALUES (?, ?, ?, 'trip.create', 0, ?, ?, 'PENDING')",
        params.operationId,
        params.tripId,
        scopeId,
        JSON.stringify(payload),
        params.clientCreatedAtIso
      );
    });
  }

  async queueUpdateTrip(params: {
    readonly operationId: string;
    readonly tripId: string;
    readonly patch: SyncTripCommandPayloadDto;
    readonly clientCreatedAtIso: string;
    readonly overrideBaseVersion?: number | null;
  }): Promise<void> {
    const scopeId = tripScopeId(params.tripId);
    const payload = stripUndefinedFields(params.patch);
    if (Object.keys(payload).length === 0) {
      throw new Error("queueUpdateTrip requires at least one updatable trip field.");
    }
    await this.db.withTransactionAsync(async (tx) => {
      let baseVersion: number | null;
      if (params.overrideBaseVersion !== undefined) {
        baseVersion = params.overrideBaseVersion;
      } else {
        const priorPending = await tx.getFirstAsync<{ cnt: number }>(
          "SELECT COUNT(*) AS cnt FROM pending_operations WHERE entity_id = ?",
          params.tripId
        );
        if ((priorPending?.cnt ?? 0) > 0) {
          // Dependent operation: rebased atomically when the earlier operation commits.
          baseVersion = null;
        } else {
          const existing = await tx.getFirstAsync<{ version: number }>(
            "SELECT version FROM server_trips WHERE id = ?",
            params.tripId
          );
          baseVersion = existing?.version ?? null;
        }
      }
      await tx.runAsync(
        "INSERT INTO pending_operations " +
          "(operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
          "VALUES (?, ?, ?, 'trip.update', ?, ?, ?, 'PENDING')",
        params.operationId,
        params.tripId,
        scopeId,
        baseVersion,
        JSON.stringify(payload),
        params.clientCreatedAtIso
      );
    });
  }

  async queueDeleteTrip(params: {
    readonly operationId: string;
    readonly tripId: string;
    readonly clientCreatedAtIso: string;
    readonly overrideBaseVersion?: number | null;
  }): Promise<void> {
    const scopeId = tripScopeId(params.tripId);
    await this.db.withTransactionAsync(async (tx) => {
      let baseVersion: number | null;
      if (params.overrideBaseVersion !== undefined) {
        baseVersion = params.overrideBaseVersion;
      } else {
        const priorPending = await tx.getFirstAsync<{ cnt: number }>(
          "SELECT COUNT(*) AS cnt FROM pending_operations WHERE entity_id = ?",
          params.tripId
        );
        if ((priorPending?.cnt ?? 0) > 0) {
          baseVersion = null;
        } else {
          const existing = await tx.getFirstAsync<{ version: number }>(
            "SELECT version FROM server_trips WHERE id = ?",
            params.tripId
          );
          baseVersion = existing?.version ?? null;
        }
      }
      await tx.runAsync(
        "INSERT INTO pending_operations " +
          "(operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
          "VALUES (?, ?, ?, 'trip.delete', ?, '{}', ?, 'PENDING')",
        params.operationId,
        params.tripId,
        scopeId,
        baseVersion,
        params.clientCreatedAtIso
      );
    });
  }

  async getPendingOperation(operationId: string): Promise<PendingOperationRecord | null> {
    const row = await this.db.getFirstAsync<RawPendingRow>(
      "SELECT seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, " +
        "client_created_at, status, error_code, error_detail, retry_count " +
        "FROM pending_operations WHERE operation_id = ?",
      operationId
    );
    return row ? mapPendingRow(row) : null;
  }

  async listAllPendingOperations(): Promise<PendingOperationRecord[]> {
    const rows = await this.db.getAllAsync<RawPendingRow>(
      "SELECT seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, " +
        "client_created_at, status, error_code, error_detail, retry_count " +
        "FROM pending_operations ORDER BY seq ASC"
    );
    return rows.map(mapPendingRow);
  }

  /**
   * Returns the next uploadable PENDING operation respecting per-entity FIFO ordering:
   * a head CONFLICT or FAILED_TERMINAL op blocks downstream ops on that entity while
   * unrelated trips sync normally.
   */
  async getNextUploadableOperation(): Promise<PendingOperationRecord | null> {
    const all = await this.listAllPendingOperations();
    const blockedEntities = new Set<string>();
    for (const op of all) {
      if (blockedEntities.has(op.entityId)) {
        continue;
      }
      if (op.status !== "PENDING") {
        blockedEntities.add(op.entityId);
        continue;
      }
      return op;
    }
    return null;
  }

  async incrementRetryCount(operationId: string): Promise<void> {
    await this.db.runAsync(
      "UPDATE pending_operations SET retry_count = retry_count + 1 WHERE operation_id = ?",
      operationId
    );
  }

  async listConflicts(options?: { readonly includeResolved?: boolean }): Promise<SyncConflictRecord[]> {
    const includeResolved = options?.includeResolved ?? false;
    const rows = await this.db.getAllAsync<RawConflictRow>(
      includeResolved
        ? "SELECT id, operation_id, entity_id, scope_id, local_draft_json, server_snapshot_json, " +
            "server_version, resolution_status, created_at FROM sync_conflicts ORDER BY id ASC"
        : "SELECT id, operation_id, entity_id, scope_id, local_draft_json, server_snapshot_json, " +
            "server_version, resolution_status, created_at FROM sync_conflicts " +
            "WHERE resolution_status = 'OPEN' ORDER BY id ASC"
    );
    return rows.map((row) => ({
      id: row.id,
      operationId: row.operation_id,
      entityId: row.entity_id,
      scopeId: row.scope_id,
      localDraft: JSON.parse(row.local_draft_json) as SyncTripCommandPayloadDto,
      serverSnapshot: row.server_snapshot_json
        ? (JSON.parse(row.server_snapshot_json) as TripResponseDto)
        : null,
      serverVersion: row.server_version,
      resolutionStatus: row.resolution_status,
      createdAt: row.created_at,
    }));
  }

  async resolveConflictKeepServer(operationId: string): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      const op = await tx.getFirstAsync<{ entity_id: string }>(
        "SELECT entity_id FROM pending_operations WHERE operation_id = ?",
        operationId
      );
      await tx.runAsync(
        "UPDATE sync_conflicts SET resolution_status = 'RESOLVED' WHERE operation_id = ?",
        operationId
      );
      await tx.runAsync("DELETE FROM pending_operations WHERE operation_id = ?", operationId);
      if (op) {
        const srv = await tx.getFirstAsync<{ version: number }>(
          "SELECT version FROM server_trips WHERE id = ?",
          op.entity_id
        );
        if (srv) {
          await this.rebaseNextPendingOpInTx(tx, op.entity_id, srv.version);
        }
      }
    });
  }

  async resolveConflictKeepLocalAsNewEdit(params: {
    readonly operationId: string;
    readonly replacementOperationId: string;
    readonly clientCreatedAtIso: string;
    readonly updatedPayload?: SyncTripCommandPayloadDto;
  }): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      const op = await tx.getFirstAsync<RawPendingRow>(
        "SELECT seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, " +
          "client_created_at, status, error_code, error_detail, retry_count " +
          "FROM pending_operations WHERE operation_id = ?",
        params.operationId
      );
      if (!op) {
        return;
      }
      const srv = await tx.getFirstAsync<{ version: number }>(
        "SELECT version FROM server_trips WHERE id = ?",
        op.entity_id
      );
      const conflictRow = await tx.getFirstAsync<{ server_version: number | null }>(
        "SELECT server_version FROM sync_conflicts WHERE operation_id = ?",
        params.operationId
      );
      const nextBaseVersion = srv?.version ?? conflictRow?.server_version ?? op.base_version ?? 1;
      const nextPayloadJson = params.updatedPayload
        ? JSON.stringify(stripUndefinedFields(params.updatedPayload))
        : op.payload_json;

      await tx.runAsync(
        "UPDATE sync_conflicts SET resolution_status = 'RESOLVED' WHERE operation_id = ?",
        params.operationId
      );
      // Replace the conflicted row in-place so seq ordering ahead of any downstream pending ops stays intact!
      await tx.runAsync(
        "UPDATE pending_operations " +
          "SET operation_id = ?, base_version = ?, payload_json = ?, client_created_at = ?, " +
          "status = 'PENDING', error_code = NULL, error_detail = NULL, retry_count = 0 " +
          "WHERE seq = ?",
        params.replacementOperationId,
        nextBaseVersion,
        nextPayloadJson,
        params.clientCreatedAtIso,
        op.seq
      );
    });
  }

  async listScopes(db: EncryptedSqliteAdapter = this.db): Promise<EntitlementScopeRecord[]> {
    return db.getAllAsync<EntitlementScopeRecord>(
      "SELECT scope_id, scope_version, key_epoch, status, key_locked, updated_at " +
        "FROM entitlement_scopes ORDER BY scope_id ASC"
    );
  }

  /**
   * Returns currently active/unlocked server-known scopes missing from `authorizedScopeIds`
   * so callers can lock and cryptographically erase scope DEKs strictly before SQLite purge.
   */
  async findActiveScopesMissingFrom(
    authorizedScopeIds: ReadonlySet<string>
  ): Promise<EntitlementScopeRecord[]> {
    const scopes = await this.listScopes();
    return scopes.filter(
      (scope) =>
        !authorizedScopeIds.has(scope.scope_id) &&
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
      // Never resurrect a tombstoned trip from an equal-or-older non-tombstone replay.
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

  private async rebaseNextPendingOpInTx(
    tx: EncryptedSqliteAdapter,
    entityId: string,
    committedVersion: number
  ): Promise<void> {
    const nextOp = await tx.getFirstAsync<{ seq: number; base_version: number | null }>(
      "SELECT seq, base_version FROM pending_operations " +
        "WHERE entity_id = ? AND status = 'PENDING' ORDER BY seq ASC LIMIT 1",
      entityId
    );
    if (!nextOp) {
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
    if (isValidCursor(nextControlCursor) && compareCursor(nextControlCursor, current) > 0) {
      await this.setMeta("control_cursor", nextControlCursor, tx);
    }
    return [...new Set(revokedScopeIds)];
  }

  async applyCommandAck(params: {
    readonly operationId: string;
    readonly serverTrip: TripResponseDto;
    /**
     * Exact server version committed by `operationId` (`ack.version`). On idempotent replay after
     * a lost ACK, `serverTrip.version` may be newer due to another device's intervening edit;
     * rebasing dependent operations MUST use `committedVersion` so conflicts trigger `409`
     * instead of silently overwriting newer server changes.
     */
    readonly committedVersion?: number;
  }): Promise<void> {
    const normalized = normalizeServerTrip(params.serverTrip);
    const rebaseVersion = params.committedVersion ?? normalized.version;
    await this.db.withTransactionAsync(async (tx) => {
      const scopeRow = await tx.getFirstAsync<{ status: string; key_locked: number }>(
        "SELECT status, key_locked FROM entitlement_scopes WHERE scope_id = ?",
        normalized.scope_id
      );
      if (scopeRow && (scopeRow.status === "REVOKED" || scopeRow.key_locked === 1)) {
        // Never re-populate a locally revoked scope from a delayed ACK.
        await tx.runAsync(
          "DELETE FROM pending_operations WHERE operation_id = ?",
          params.operationId
        );
        return;
      }

      await this.upsertServerTripInTx(tx, normalized);
      if (!scopeRow) {
        await tx.runAsync(
          "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
            "VALUES (?, 1, 1, 'ACTIVE', 0, ?)",
          normalized.scope_id,
          normalized.updated_at
        );
      }
      await tx.runAsync(
        "DELETE FROM pending_operations WHERE operation_id = ?",
        params.operationId
      );
      await this.rebaseNextPendingOpInTx(tx, normalized.id, rebaseVersion);
    });
  }

  async applyEntitlementControlEvents(
    events: readonly EntitlementEventResponseDto[],
    nextControlCursor: string
  ): Promise<string[]> {
    const current = await this.getControlCursor();
    if (
      events.length === 0 &&
      (!isValidCursor(nextControlCursor) || compareCursor(nextControlCursor, current) <= 0)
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
  }): Promise<{ readonly revokedScopeIds: string[] }> {
    const revokedScopeIds = await this.db.withTransactionAsync(async (tx) => {
      // 1. Entitlement / revocation control stream ALWAYS runs before domain changes.
      const revoked = await this.applyEntitlementEventsInTx(
        tx,
        params.entitlementEvents,
        params.nextControlCursor
      );

      // 2. Apply domain changes for non-revoked scopes.
      for (const ch of params.changes) {
        const scope = await tx.getFirstAsync<{ status: string; key_locked: number }>(
          "SELECT status, key_locked FROM entitlement_scopes WHERE scope_id = ?",
          ch.scope_id
        );
        if (scope && (scope.status === "REVOKED" || scope.key_locked === 1)) {
          continue;
        }

        if (ch.change_type === "UPSERT") {
          await this.upsertServerTripInTx(tx, coerceChangePayloadToTrip(ch));
        } else {
          const existing = await tx.getFirstAsync<RawServerTripRow>(
            "SELECT id, scope_id, mode, status, title, destination_summary, notes, base_currency, " +
              "currency_registry_version, expected_travelers, start_timezone, end_timezone, " +
              "start_at_utc, end_at_utc, version, deleted_at, created_at, updated_at " +
              "FROM server_trips WHERE id = ?",
            ch.entity_id
          );
          const deletedAt =
            typeof ch.payload.deleted_at === "string" ? ch.payload.deleted_at : ch.occurred_at;
          await this.upsertServerTripInTx(tx, {
            id: ch.entity_id,
            scope_id: ch.scope_id,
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
            version: ch.entity_version,
            deleted_at: deletedAt,
            created_at: existing?.created_at ?? ch.occurred_at,
            updated_at: ch.occurred_at,
          });
        }

        // Pull-before-ACK reconciliation: match origin_operation_id & rebase dependent ops.
        const matched = await tx.getFirstAsync<{ operation_id: string }>(
          "SELECT operation_id FROM pending_operations WHERE operation_id = ?",
          ch.origin_operation_id
        );
        if (matched) {
          await tx.runAsync(
            "DELETE FROM pending_operations WHERE operation_id = ?",
            ch.origin_operation_id
          );
          await this.rebaseNextPendingOpInTx(tx, ch.entity_id, ch.entity_version);
        }
      }

      // 3. Advance domain cursor atomically with all applied changes.
      const currentCursor = await this.getCursor(tx);
      if (isValidCursor(params.nextCursor) && compareCursor(params.nextCursor, currentCursor) > 0) {
        await this.setMeta("cursor", params.nextCursor, tx);
      }
      return revoked;
    });

    return { revokedScopeIds };
  }

  async recordConflict(params: {
    readonly operationId: string;
    readonly serverVersion: number | null;
    readonly serverSnapshot: TripResponseDto | null;
    readonly detail: string;
    readonly recordedAtIso: string;
  }): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      const op = await tx.getFirstAsync<RawPendingRow>(
        "SELECT seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, " +
          "client_created_at, status, error_code, error_detail, retry_count " +
          "FROM pending_operations WHERE operation_id = ?",
        params.operationId
      );
      if (!op) {
        return;
      }
      await tx.runAsync(
        "UPDATE pending_operations SET status = 'CONFLICT', error_code = 'VERSION_CONFLICT', " +
          "error_detail = ? WHERE operation_id = ?",
        params.detail,
        params.operationId
      );
      await tx.runAsync(
        "INSERT INTO sync_conflicts " +
          "(operation_id, entity_id, scope_id, local_draft_json, server_snapshot_json, " +
          "server_version, resolution_status, created_at) " +
          "VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?) " +
          "ON CONFLICT(operation_id) DO UPDATE SET " +
          "server_snapshot_json = excluded.server_snapshot_json, " +
          "server_version = excluded.server_version, " +
          "resolution_status = 'OPEN', " +
          "created_at = excluded.created_at",
        op.operation_id,
        op.entity_id,
        op.scope_id,
        op.payload_json,
        params.serverSnapshot ? JSON.stringify(params.serverSnapshot) : null,
        params.serverVersion,
        params.recordedAtIso
      );
      if (params.serverSnapshot) {
        await this.upsertServerTripInTx(tx, normalizeServerTrip(params.serverSnapshot));
      }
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

  /**
   * Consistent snapshot resync (triggered by 410 SYNC_CURSOR_EXPIRED or initial clean pull):
   * verifies RFC 8785 JCS SHA-256 checksum BEFORE touching live tables, stages active items &
   * tombstones into `staging_snapshot_trips`, atomically swaps into `server_trips`, purges
   * revoked server-known scopes, and preserves unconfirmed offline `trip.create` scopes.
   */
  async applySnapshotResync(
    snapshot: SyncSnapshotResponseDto
  ): Promise<{ readonly newlyRevokedScopeIds: string[] }> {
    const computed = computeSnapshotChecksum(snapshot);
    if (computed !== snapshot.checksum_sha256) {
      await this.db.runAsync("DELETE FROM staging_snapshot_trips");
      throw new SyncChecksumError(
        `Snapshot checksum mismatch: expected ${snapshot.checksum_sha256}, computed ${computed}`
      );
    }

    const newlyRevokedScopeIds = await this.db.withTransactionAsync(async (tx) => {
      await tx.runAsync("DELETE FROM staging_snapshot_trips");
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

      const authorizedSet = new Set(snapshot.authorized_scopes.map((s) => s.scope_id));
      const revokedIds: string[] = [];

      // Purge previously server-known scopes missing from authorized_scopes while preserving
      // brand-new unconfirmed offline trip.create ops (not yet in entitlement_scopes).
      const priorScopes = await this.listScopes(tx);
      for (const prior of priorScopes) {
        if (!authorizedSet.has(prior.scope_id)) {
          if (prior.status === "REVOKED" && prior.key_locked === 1) {
            await tx.runAsync("DELETE FROM server_trips WHERE scope_id = ?", prior.scope_id);
            await tx.runAsync("DELETE FROM sync_conflicts WHERE scope_id = ?", prior.scope_id);
            await tx.runAsync(
              "DELETE FROM pending_operations WHERE scope_id = ?",
              prior.scope_id
            );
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

      // Atomic swap from staging_snapshot_trips -> server_trips.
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
      await tx.runAsync("DELETE FROM staging_snapshot_trips");

      // Advance cursors atomically.
      await this.setMeta("cursor", snapshot.snapshot_cursor, tx);
      const currentControl = await this.getControlCursor(tx);
      if (
        isValidCursor(snapshot.latest_control_cursor) &&
        compareCursor(snapshot.latest_control_cursor, currentControl) > 0
      ) {
        await this.setMeta("control_cursor", snapshot.latest_control_cursor, tx);
      }
      return revokedIds;
    });

    return { newlyRevokedScopeIds };
  }

  /**
   * Computes live visible Solo Trips strictly from local `server_trips` overlaid with
   * `pending_operations` (excluding tombstones & revoked scopes), enforcing blocking badge
   * precedence `Conflict > Sync failed > Pending sync > Synced`, sorted by `updated_at DESC, id ASC`.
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
      const parsed = JSON.parse(op.payloadJson) as Record<string, unknown>;
      const hasField = (k: string): boolean => Object.prototype.hasOwnProperty.call(parsed, k);
      const existing = stateById.get(op.entityId);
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
        stateById.set(op.entityId, {
          id: op.entityId,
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
        stateById.set(op.entityId, {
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
        stateById.set(op.entityId, {
          ...existing,
          deleted: op.status === "PENDING" && !nextHasConflict && !nextHasTerminalFailure,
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
