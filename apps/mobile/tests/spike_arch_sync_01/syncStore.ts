import { sha256HexPure } from "../spike_android_closure/nativeSafePrimitives";
import type { SpikeSqliteAdapter } from "./sqliteTypes";

export type SyncBadge = "Pending sync" | "Synced" | "Conflict" | "Sync failed";
export type SyncCommandType = "trip.create" | "trip.update" | "trip.delete";
export type PendingOpStatus = "PENDING" | "CONFLICT" | "FAILED_TERMINAL";

export interface TripRecord {
  readonly id: string;
  readonly scope_id: string;
  readonly title: string;
  readonly destination: string;
  readonly notes: string;
  readonly version: number;
  readonly deleted_at: string | null;
  readonly updated_at: string;
}

export interface VisibleTripView {
  readonly id: string;
  readonly scopeId: string;
  readonly title: string;
  readonly destination: string;
  readonly notes: string;
  readonly version: number;
  readonly syncBadge: SyncBadge;
  readonly hasConflict: boolean;
  readonly hasTerminalFailure: boolean;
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
  readonly operationId: string;
  readonly entityId: string;
  readonly scopeId: string;
  readonly localDraft: Record<string, unknown>;
  readonly serverSnapshot: TripRecord | null;
  readonly serverVersion: number | null;
  readonly createdAt: string;
}

export interface EntitlementEventDto {
  readonly control_seq: number;
  readonly control_cursor?: string;
  readonly scope_id: string;
  readonly scope_version: number;
  readonly key_epoch: number;
  readonly status: "ACTIVE" | "REVOKED";
  readonly occurred_at: string;
}

export interface ChangeEventDto {
  readonly change_seq: number;
  readonly cursor?: string;
  readonly scope_id: string;
  readonly entity_type: "trip";
  readonly entity_id: string;
  readonly change_type: "UPSERT" | "TOMBSTONE";
  readonly entity_version: number;
  readonly origin_operation_id: string;
  readonly payload: Record<string, unknown>;
  readonly occurred_at: string;
}

export interface AuthorizedScopeDto {
  readonly scope_id: string;
  readonly scope_version: number;
  readonly key_epoch: number;
}

export interface SnapshotTombstoneDto {
  readonly id: string;
  readonly scope_id: string;
  readonly version: number;
  readonly deleted_at: string;
  readonly updated_at: string;
}

export interface SnapshotResponseDto {
  readonly protocol_version: number;
  readonly snapshot_cursor: string;
  readonly latest_control_cursor: string;
  readonly authorized_scopes: readonly AuthorizedScopeDto[];
  readonly items: readonly TripRecord[];
  readonly tombstones: readonly SnapshotTombstoneDto[];
  readonly checksum_sha256: string;
  readonly generated_at: string;
}

export const ZERO_CURSOR = "0:0";
const CURSOR_RE = /^(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$/;

export function parseCursorTuple(cursor: string): readonly [bigint, bigint] {
  const match = CURSOR_RE.exec(cursor.trim());
  if (!match) {
    throw new Error(`Invalid sync cursor token: ${cursor}`);
  }
  return [BigInt(match[1]!), BigInt(match[2]!)];
}

export function compareCursor(a: string, b: string): -1 | 0 | 1 {
  const [aXid, aSeq] = parseCursorTuple(a);
  const [bXid, bSeq] = parseCursorTuple(b);
  if (aXid !== bXid) {
    return aXid < bXid ? -1 : 1;
  }
  if (aSeq !== bSeq) {
    return aSeq < bSeq ? -1 : 1;
  }
  return 0;
}

export class SyncChecksumError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SyncChecksumError";
  }
}

export function tripScopeId(tripId: string): string {
  return `trip:${tripId}`;
}

/**
 * Deterministic canonical JSON serialization matching Python's RFC 8785 JCS serializer for
 * objects, arrays, strings, integers, booleans, and null.
 */
export function canonicalizeJson(value: unknown): string {
  if (value === null) {
    return "null";
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "number") {
    if (!Number.isInteger(value)) {
      throw new Error("Non-integer numbers are not permitted in canonical sync envelopes.");
    }
    return String(value);
  }
  if (typeof value === "string") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalizeJson(item)).join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record).sort();
    const entries = keys.map((key) => `${JSON.stringify(key)}:${canonicalizeJson(record[key])}`);
    return `{${entries.join(",")}}`;
  }
  throw new Error(`Unsupported canonical JSON type: ${typeof value}`);
}

export function computeSnapshotChecksum(snapshot: {
  snapshot_cursor: string;
  authorized_scopes: readonly AuthorizedScopeDto[];
  items: readonly TripRecord[];
  tombstones?: readonly SnapshotTombstoneDto[];
}): string {
  const canonical = canonicalizeJson({
    authorized_scopes: snapshot.authorized_scopes.map((scope) => ({
      key_epoch: scope.key_epoch,
      scope_id: scope.scope_id,
      scope_version: scope.scope_version,
    })),
    items: snapshot.items.map((item) => ({
      deleted_at: item.deleted_at,
      destination: item.destination,
      id: item.id,
      notes: item.notes,
      scope_id: item.scope_id,
      title: item.title,
      updated_at: item.updated_at,
      version: item.version,
    })),
    snapshot_cursor: snapshot.snapshot_cursor,
    tombstones: (snapshot.tombstones ?? []).map((tombstone) => ({
      deleted_at: tombstone.deleted_at,
      id: tombstone.id,
      scope_id: tombstone.scope_id,
      updated_at: tombstone.updated_at,
      version: tombstone.version,
    })),
  });
  return sha256HexPure(canonical);
}

const SYNC_SCHEMA_DDL = `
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
  title TEXT NOT NULL,
  destination TEXT NOT NULL,
  notes TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  deleted_at TEXT NULL,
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
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS staging_snapshot_trips (
  id TEXT PRIMARY KEY NOT NULL,
  scope_id TEXT NOT NULL,
  title TEXT NOT NULL,
  destination TEXT NOT NULL,
  notes TEXT NOT NULL,
  version INTEGER NOT NULL CHECK (version >= 1),
  deleted_at TEXT NULL,
  updated_at TEXT NOT NULL
);
`;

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
  operation_id: string;
  entity_id: string;
  scope_id: string;
  local_draft_json: string;
  server_snapshot_json: string | null;
  server_version: number | null;
  created_at: string;
}

interface RawScopeRow {
  scope_id: string;
  scope_version: number;
  key_epoch: number;
  status: "ACTIVE" | "REVOKED";
  key_locked: number;
  updated_at: string;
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

/**
 * Local SQLite sync store separating authoritative server state (`server_trips`) from local
 * `pending_operations`, with atomic ACK/pull reconciliation, control-stream revocation purge, and
 * staging-table snapshot swap.
 */
export class SyncStore {
  constructor(private readonly db: SpikeSqliteAdapter) {}

  async initialize(): Promise<void> {
    await this.db.execAsync(SYNC_SCHEMA_DDL);
  }

  async getMeta(key: string, db: SpikeSqliteAdapter = this.db): Promise<string | null> {
    const row = await db.getFirstAsync<{ value: string }>(
      "SELECT value FROM sync_meta WHERE key = ?",
      key
    );
    return row?.value ?? null;
  }

  async setMeta(key: string, value: string, db: SpikeSqliteAdapter = this.db): Promise<void> {
    await db.runAsync(
      "INSERT INTO sync_meta (key, value) VALUES (?, ?) " +
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
      key,
      value
    );
  }

  async getCursor(db: SpikeSqliteAdapter = this.db): Promise<string> {
    const raw = await this.getMeta("cursor", db);
    return raw && CURSOR_RE.test(raw) ? raw : ZERO_CURSOR;
  }

  async getControlCursor(db: SpikeSqliteAdapter = this.db): Promise<string> {
    const raw = await this.getMeta("control_cursor", db);
    return raw && CURSOR_RE.test(raw) ? raw : ZERO_CURSOR;
  }

  async queueCreateTrip(params: {
    operationId: string;
    tripId: string;
    title: string;
    destination: string;
    notes: string;
    clientCreatedAtIso: string;
  }): Promise<void> {
    const scopeId = tripScopeId(params.tripId);
    const payload = JSON.stringify({
      title: params.title,
      destination: params.destination,
      notes: params.notes,
    });
    await this.db.withTransactionAsync(async (tx) => {
      await tx.runAsync(
        "INSERT INTO pending_operations " +
          "(operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
          "VALUES (?, ?, ?, 'trip.create', NULL, ?, ?, 'PENDING')",
        params.operationId,
        params.tripId,
        scopeId,
        payload,
        params.clientCreatedAtIso
      );
    });
  }

  async queueUpdateTrip(params: {
    operationId: string;
    tripId: string;
    title: string;
    destination: string;
    notes: string;
    clientCreatedAtIso: string;
    overrideBaseVersion?: number | null;
  }): Promise<void> {
    const scopeId = tripScopeId(params.tripId);
    const payload = JSON.stringify({
      title: params.title,
      destination: params.destination,
      notes: params.notes,
    });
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
          // Dependent operation: will be rebased atomically when earlier op commits.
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
        payload,
        params.clientCreatedAtIso
      );
    });
  }

  async queueDeleteTrip(params: {
    operationId: string;
    tripId: string;
    clientCreatedAtIso: string;
    overrideBaseVersion?: number | null;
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

  async listAllPendingOperations(): Promise<PendingOperationRecord[]> {
    const rows = await this.db.getAllAsync<RawPendingRow>(
      "SELECT seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, " +
        "client_created_at, status, error_code, error_detail, retry_count " +
        "FROM pending_operations ORDER BY seq ASC"
    );
    return rows.map(mapPendingRow);
  }

  /**
   * Return the next uploadable PENDING operation respecting per-entity FIFO ordering: if an entity
   * has a CONFLICT or FAILED_TERMINAL head operation, downstream ops on that entity stay blocked.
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

  async listConflicts(): Promise<SyncConflictRecord[]> {
    const rows = await this.db.getAllAsync<RawConflictRow>(
      "SELECT operation_id, entity_id, scope_id, local_draft_json, server_snapshot_json, " +
        "server_version, created_at FROM sync_conflicts ORDER BY id ASC"
    );
    return rows.map((row) => ({
      operationId: row.operation_id,
      entityId: row.entity_id,
      scopeId: row.scope_id,
      localDraft: JSON.parse(row.local_draft_json) as Record<string, unknown>,
      serverSnapshot: row.server_snapshot_json
        ? (JSON.parse(row.server_snapshot_json) as TripRecord)
        : null,
      serverVersion: row.server_version,
      createdAt: row.created_at,
    }));
  }

  async listScopes(db: SpikeSqliteAdapter = this.db): Promise<RawScopeRow[]> {
    return db.getAllAsync<RawScopeRow>(
      "SELECT scope_id, scope_version, key_epoch, status, key_locked, updated_at " +
        "FROM entitlement_scopes ORDER BY scope_id ASC"
    );
  }

  async listRawServerTrips(): Promise<TripRecord[]> {
    return this.db.getAllAsync<TripRecord>(
      "SELECT id, scope_id, title, destination, notes, version, deleted_at, updated_at " +
        "FROM server_trips ORDER BY id ASC"
    );
  }

  private async upsertServerTripInTx(tx: SpikeSqliteAdapter, trip: TripRecord): Promise<void> {
    const existing = await tx.getFirstAsync<{ version: number; deleted_at: string | null }>(
      "SELECT version, deleted_at FROM server_trips WHERE id = ?",
      trip.id
    );
    if (existing) {
      if (existing.version > trip.version) {
        return;
      }
      // Never resurrect a tombstoned trip from an equal-or-older non-tombstone replay.
      if (existing.deleted_at !== null && trip.deleted_at === null && existing.version >= trip.version) {
        return;
      }
    }
    await tx.runAsync(
      "INSERT INTO server_trips (id, scope_id, title, destination, notes, version, deleted_at, updated_at) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) " +
        "ON CONFLICT(id) DO UPDATE SET " +
        "scope_id = excluded.scope_id, " +
        "title = excluded.title, " +
        "destination = excluded.destination, " +
        "notes = excluded.notes, " +
        "version = excluded.version, " +
        "deleted_at = excluded.deleted_at, " +
        "updated_at = excluded.updated_at",
      trip.id,
      trip.scope_id,
      trip.title,
      trip.destination,
      trip.notes,
      trip.version,
      trip.deleted_at,
      trip.updated_at
    );
  }

  private async rebaseNextPendingOpInTx(
    tx: SpikeSqliteAdapter,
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
    tx: SpikeSqliteAdapter,
    params: {
      scopeId: string;
      scopeVersion: number;
      keyEpoch: number;
      occurredAt: string;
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
    tx: SpikeSqliteAdapter,
    events: readonly EntitlementEventDto[],
    nextControlCursor: string
  ): Promise<void> {
    for (const ev of events) {
      if (ev.status === "REVOKED") {
        await this.purgeRevokedScopeInTx(tx, {
          scopeId: ev.scope_id,
          scopeVersion: ev.scope_version,
          keyEpoch: ev.key_epoch,
          occurredAt: ev.occurred_at,
        });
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
    if (compareCursor(nextControlCursor, current) > 0) {
      await this.setMeta("control_cursor", nextControlCursor, tx);
    }
  }

  /**
   * Apply a server command ACK atomically: upsert server_trips, remove the acknowledged op,
   * and rebase the next dependent pending operation on the same entity.
   */
  async applyCommandAck(params: {
    operationId: string;
    serverTrip: TripRecord;
  }): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      const scopeRow = await tx.getFirstAsync<{ status: string; key_locked: number }>(
        "SELECT status, key_locked FROM entitlement_scopes WHERE scope_id = ?",
        params.serverTrip.scope_id
      );
      if (scopeRow && (scopeRow.status === "REVOKED" || scopeRow.key_locked === 1)) {
        // Never re-populate a locally revoked scope from a delayed ACK.
        await tx.runAsync(
          "DELETE FROM pending_operations WHERE operation_id = ?",
          params.operationId
        );
        return;
      }

      await this.upsertServerTripInTx(tx, params.serverTrip);
      if (!scopeRow) {
        await tx.runAsync(
          "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
            "VALUES (?, 1, 1, 'ACTIVE', 0, ?)",
          params.serverTrip.scope_id,
          params.serverTrip.updated_at
        );
      }
      await tx.runAsync(
        "DELETE FROM pending_operations WHERE operation_id = ?",
        params.operationId
      );
      await this.rebaseNextPendingOpInTx(tx, params.serverTrip.id, params.serverTrip.version);
    });
  }

  /**
   * Apply control-stream events ONLY (e.g., when a 410 GONE response carries REVOKED events
   * before full snapshot resync runs).
   */
  async applyEntitlementControlEvents(
    events: readonly EntitlementEventDto[],
    nextControlCursor: string
  ): Promise<void> {
    if (events.length === 0 && compareCursor(nextControlCursor, await this.getControlCursor()) <= 0) {
      return;
    }
    await this.db.withTransactionAsync(async (tx) => {
      await this.applyEntitlementEventsInTx(tx, events, nextControlCursor);
    });
  }

  /**
   * Atomically process a pull batch: entitlement control stream FIRST, then domain changes
   * (including pull-before-ACK reconciliation by origin_operation_id and tombstones), then cursor.
   */
  async applyPullBatch(params: {
    entitlementEvents: readonly EntitlementEventDto[];
    nextControlCursor: string;
    changes: readonly ChangeEventDto[];
    nextCursor: string;
  }): Promise<void> {
    await this.db.withTransactionAsync(async (tx) => {
      // 1. Entitlement / revocation control stream ALWAYS executes before domain changes.
      await this.applyEntitlementEventsInTx(tx, params.entitlementEvents, params.nextControlCursor);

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
          const payload = ch.payload;
          const trip: TripRecord = {
            id: String(payload.id ?? ch.entity_id),
            scope_id: String(payload.scope_id ?? ch.scope_id),
            title: String(payload.title ?? ""),
            destination: String(payload.destination ?? ""),
            notes: String(payload.notes ?? ""),
            version: Number(payload.version ?? ch.entity_version),
            deleted_at:
              payload.deleted_at === null || payload.deleted_at === undefined
                ? null
                : String(payload.deleted_at),
            updated_at: String(payload.updated_at ?? ch.occurred_at),
          };
          await this.upsertServerTripInTx(tx, trip);
        } else {
          // Explicit tombstone: preserve tombstone marker in server_trips so overlay hides entity.
          const existing = await tx.getFirstAsync<TripRecord>(
            "SELECT id, scope_id, title, destination, notes, version, deleted_at, updated_at " +
              "FROM server_trips WHERE id = ?",
            ch.entity_id
          );
          const deletedAt = String(ch.payload.deleted_at ?? ch.occurred_at);
          await this.upsertServerTripInTx(tx, {
            id: ch.entity_id,
            scope_id: ch.scope_id,
            title: existing?.title ?? "[deleted]",
            destination: existing?.destination ?? "[deleted]",
            notes: "",
            version: ch.entity_version,
            deleted_at: deletedAt,
            updated_at: ch.occurred_at,
          });
        }

        // Pull-before-ACK reconciliation: if this server change originated from our pending op,
        // remove it and rebase any remaining dependent pending op in the same transaction.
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
      if (compareCursor(params.nextCursor, currentCursor) > 0) {
        await this.setMeta("cursor", params.nextCursor, tx);
      }
    });
  }

  /**
   * Record a 409 VERSION_CONFLICT without silent LWW or infinite retry: preserve local draft +
   * server snapshot and update server_trips to the latest authoritative server version.
   */
  async recordConflict(params: {
    operationId: string;
    serverVersion: number | null;
    serverSnapshot: TripRecord | null;
    detail: string;
    recordedAtIso: string;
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
          "(operation_id, entity_id, scope_id, local_draft_json, server_snapshot_json, server_version, created_at) " +
          "VALUES (?, ?, ?, ?, ?, ?, ?) " +
          "ON CONFLICT(operation_id) DO UPDATE SET " +
          "server_snapshot_json = excluded.server_snapshot_json, " +
          "server_version = excluded.server_version, " +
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
        await this.upsertServerTripInTx(tx, params.serverSnapshot);
      }
    });
  }

  async markOperationFailedTerminal(params: {
    operationId: string;
    errorCode: string;
    errorDetail: string;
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
   * Expired-cursor full snapshot resync: verify SHA-256 checksum BEFORE touching live tables,
   * stage into staging_snapshot_trips, atomically swap server_trips, purge revoked server scopes,
   * and preserve valid pending operations (including brand-new offline creates).
   */
  async applySnapshotResync(snapshot: SnapshotResponseDto): Promise<void> {
    const computed = computeSnapshotChecksum(snapshot);
    if (computed !== snapshot.checksum_sha256) {
      await this.db.runAsync("DELETE FROM staging_snapshot_trips");
      throw new SyncChecksumError(
        `Snapshot checksum mismatch: expected ${snapshot.checksum_sha256}, computed ${computed}`
      );
    }

    await this.db.withTransactionAsync(async (tx) => {
      await tx.runAsync("DELETE FROM staging_snapshot_trips");
      for (const item of snapshot.items) {
        await tx.runAsync(
          "INSERT INTO staging_snapshot_trips " +
            "(id, scope_id, title, destination, notes, version, deleted_at, updated_at) " +
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
          item.id,
          item.scope_id,
          item.title,
          item.destination,
          item.notes,
          item.version,
          item.deleted_at,
          item.updated_at
        );
      }
      // Stage minimal tombstone deletion versions so replayed older UPSERTs during catch-up
      // cannot resurrect deleted trips even across paginated or interrupted pulls.
      for (const tombstone of snapshot.tombstones ?? []) {
        await tx.runAsync(
          "INSERT INTO staging_snapshot_trips " +
            "(id, scope_id, title, destination, notes, version, deleted_at, updated_at) " +
            "VALUES (?, ?, '[deleted]', '[deleted]', '', ?, ?, ?) " +
            "ON CONFLICT(id) DO UPDATE SET " +
            "scope_id = excluded.scope_id, " +
            "title = '[deleted]', " +
            "destination = '[deleted]', " +
            "notes = '', " +
            "version = excluded.version, " +
            "deleted_at = excluded.deleted_at, " +
            "updated_at = excluded.updated_at " +
            "WHERE excluded.version >= staging_snapshot_trips.version",
          tombstone.id,
          tombstone.scope_id,
          tombstone.version,
          tombstone.deleted_at,
          tombstone.updated_at
        );
      }

      const authorizedSet = new Set(snapshot.authorized_scopes.map((s) => s.scope_id));

      // Any previously server-known active scope absent from authorized_scopes is revoked and purged.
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
          }
        }
      }

      // Upsert currently authorized scopes.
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

      // Atomic swap from staging_snapshot_trips into server_trips.
      await tx.runAsync("DELETE FROM server_trips");
      await tx.runAsync(
        "INSERT INTO server_trips (id, scope_id, title, destination, notes, version, deleted_at, updated_at) " +
          "SELECT id, scope_id, title, destination, notes, version, deleted_at, updated_at " +
          "FROM staging_snapshot_trips"
      );
      await tx.runAsync("DELETE FROM staging_snapshot_trips");

      // Advance cursors atomically (strictly anchored below snapshot xmin by server).
      await this.setMeta("cursor", snapshot.snapshot_cursor, tx);
      const currentControl = await this.getControlCursor(tx);
      if (compareCursor(snapshot.latest_control_cursor, currentControl) > 0) {
        await this.setMeta("control_cursor", snapshot.latest_control_cursor, tx);
      }
    });
  }

  /**
   * Compute visible UI trips strictly from `server_trips` overlaid with `pending_operations`,
   * filtering out tombstones and revoked scopes while preserving blocking Conflict / Sync failed
   * status across dependent follow-up edits.
   */
  async listVisibleTrips(): Promise<VisibleTripView[]> {
    const scopes = await this.listScopes();
    const revokedScopes = new Set(
      scopes.filter((s) => s.status === "REVOKED" || s.key_locked === 1).map((s) => s.scope_id)
    );
    const serverTrips = await this.listRawServerTrips();
    const pendingOps = await this.listAllPendingOperations();

    const stateById = new Map<
      string,
      {
        id: string;
        scopeId: string;
        title: string;
        destination: string;
        notes: string;
        version: number;
        deleted: boolean;
        syncBadge: SyncBadge;
        hasConflict: boolean;
        hasTerminalFailure: boolean;
      }
    >();

    for (const trip of serverTrips) {
      if (revokedScopes.has(trip.scope_id)) {
        continue;
      }
      stateById.set(trip.id, {
        id: trip.id,
        scopeId: trip.scope_id,
        title: trip.title,
        destination: trip.destination,
        notes: trip.notes,
        version: trip.version,
        deleted: trip.deleted_at !== null,
        syncBadge: "Synced",
        hasConflict: false,
        hasTerminalFailure: false,
      });
    }

    for (const op of pendingOps) {
      if (revokedScopes.has(op.scopeId)) {
        continue;
      }
      const parsed = JSON.parse(op.payloadJson) as {
        title?: string;
        destination?: string;
        notes?: string;
      };
      const existing = stateById.get(op.entityId);
      const nextHasConflict = (existing?.hasConflict ?? false) || op.status === "CONFLICT";
      const nextHasTerminalFailure =
        (existing?.hasTerminalFailure ?? false) || op.status === "FAILED_TERMINAL";
      const mergedBadge: SyncBadge = nextHasConflict
        ? "Conflict"
        : nextHasTerminalFailure
          ? "Sync failed"
          : "Pending sync";

      if (op.commandType === "trip.create") {
        stateById.set(op.entityId, {
          id: op.entityId,
          scopeId: op.scopeId,
          title: parsed.title ?? "",
          destination: parsed.destination ?? "",
          notes: parsed.notes ?? "",
          version: existing?.version ?? 0,
          deleted: false,
          syncBadge: mergedBadge,
          hasConflict: nextHasConflict,
          hasTerminalFailure: nextHasTerminalFailure,
        });
      } else if (op.commandType === "trip.update" && existing) {
        stateById.set(op.entityId, {
          ...existing,
          title: parsed.title ?? existing.title,
          destination: parsed.destination ?? existing.destination,
          notes: parsed.notes ?? existing.notes,
          deleted: false,
          syncBadge: mergedBadge,
          hasConflict: nextHasConflict,
          hasTerminalFailure: nextHasTerminalFailure,
        });
      } else if (op.commandType === "trip.delete" && existing) {
        stateById.set(op.entityId, {
          ...existing,
          deleted: op.status === "PENDING" && !nextHasConflict && !nextHasTerminalFailure,
          syncBadge: mergedBadge,
          hasConflict: nextHasConflict,
          hasTerminalFailure: nextHasTerminalFailure,
        });
      }
    }

    return Array.from(stateById.values())
      .filter((item) => !item.deleted)
      .sort((a, b) => a.id.localeCompare(b.id))
      .map((item) => ({
        id: item.id,
        scopeId: item.scopeId,
        title: item.title,
        destination: item.destination,
        notes: item.notes,
        version: item.version,
        syncBadge: item.syncBadge,
        hasConflict: item.hasConflict,
        hasTerminalFailure: item.hasTerminalFailure,
      }));
  }
}
