import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { RealSqliteBridgeAdapter } from "./realSqliteAdapter";
import { SyncCoordinator } from "./syncCoordinator";
import {
  type ChangeEventDto,
  type EntitlementEventDto,
  type SnapshotResponseDto,
  SyncChecksumError,
  SyncStore,
  type TripRecord,
  ZERO_CURSOR,
  compareCursor,
  computeSnapshotChecksum,
  tripScopeId,
} from "./syncStore";

interface MockCommandPayload {
  operation_id: string;
  device_id: string;
  sync_protocol_version: number;
  command_type: "trip.create" | "trip.update" | "trip.delete";
  entity_id: string;
  base_version: number | null;
  client_created_at: string;
  payload: { title?: string; destination?: string; notes?: string };
}

/**
 * In-memory fault-injecting sync server simulator matching the backend SYNC-01 HTTP contract so
 * every transport hazard (timeout after commit, pull-before-ACK, ACK-before-pull, 409 conflict,
 * 410 expired cursor, corrupt snapshot checksum, revoke-while-offline, 401/426/120d) executes
 * deterministically against a real on-disk SQLite 3 database.
 */
class FaultInjectableSyncServer {
  trips = new Map<string, TripRecord>();
  changes: (ChangeEventDto & { cursor: string })[] = [];
  entitlements: (EntitlementEventDto & { control_cursor: string })[] = [];
  scopes = new Map<string, { scope_version: number; key_epoch: number; status: "ACTIVE" | "REVOKED" }>();
  idempotency = new Map<string, { status: number; body: Record<string, unknown> }>();
  minRetainedCursor = ZERO_CURSOR;
  dropNextCommandAck = false;
  corruptNextSnapshotChecksum = false;
  rejectWith401 = false;
  nextCommandInProgressRetryAfter: number | null = null;
  nextCommandIdempotencyMismatch = false;
  forcedSnapshotCursor: string | null = null;
  nowIso = "2026-12-02T02:00:00.000Z";
  pushedCommands: MockCommandPayload[] = [];

  private nextXid = 100;
  private nextChangeSeq = 0;
  private nextControlSeq = 0;

  private allocXid(): number {
    this.nextXid += 1;
    return this.nextXid;
  }

  seedServerTrip(trip: TripRecord): void {
    const xid = this.allocXid();
    this.trips.set(trip.id, trip);
    this.scopes.set(trip.scope_id, { scope_version: 1, key_epoch: 1, status: "ACTIVE" });
    this.nextControlSeq += 1;
    this.entitlements.push({
      control_seq: this.nextControlSeq,
      control_cursor: `${xid}:${this.nextControlSeq}`,
      scope_id: trip.scope_id,
      scope_version: 1,
      key_epoch: 1,
      status: "ACTIVE",
      occurred_at: trip.updated_at,
    });
    this.nextChangeSeq += 1;
    this.changes.push({
      change_seq: this.nextChangeSeq,
      cursor: `${xid}:${this.nextChangeSeq}`,
      scope_id: trip.scope_id,
      entity_type: "trip",
      entity_id: trip.id,
      change_type: "UPSERT",
      entity_version: trip.version,
      origin_operation_id: `seed-${trip.id}`,
      payload: { ...trip },
      occurred_at: trip.updated_at,
    });
  }

  mutateTripOnServer(tripId: string, patch: { title: string; notes: string; opId: string }): TripRecord {
    const existing = this.trips.get(tripId);
    if (!existing) {
      throw new Error(`Trip ${tripId} not found`);
    }
    const xid = this.allocXid();
    const updated: TripRecord = {
      ...existing,
      title: patch.title,
      notes: patch.notes,
      version: existing.version + 1,
      updated_at: this.nowIso,
    };
    this.trips.set(tripId, updated);
    this.nextChangeSeq += 1;
    this.changes.push({
      change_seq: this.nextChangeSeq,
      cursor: `${xid}:${this.nextChangeSeq}`,
      scope_id: updated.scope_id,
      entity_type: "trip",
      entity_id: updated.id,
      change_type: "UPSERT",
      entity_version: updated.version,
      origin_operation_id: patch.opId,
      payload: { ...updated },
      occurred_at: this.nowIso,
    });
    return updated;
  }

  deleteTripOnServer(tripId: string, opId: string): TripRecord {
    const existing = this.trips.get(tripId);
    if (!existing) {
      throw new Error(`Trip ${tripId} not found`);
    }
    const xid = this.allocXid();
    const deleted: TripRecord = {
      ...existing,
      version: existing.version + 1,
      deleted_at: this.nowIso,
      updated_at: this.nowIso,
    };
    this.trips.set(tripId, deleted);
    this.nextChangeSeq += 1;
    this.changes.push({
      change_seq: this.nextChangeSeq,
      cursor: `${xid}:${this.nextChangeSeq}`,
      scope_id: deleted.scope_id,
      entity_type: "trip",
      entity_id: deleted.id,
      change_type: "TOMBSTONE",
      entity_version: deleted.version,
      origin_operation_id: opId,
      payload: {
        id: deleted.id,
        scope_id: deleted.scope_id,
        version: deleted.version,
        deleted_at: deleted.deleted_at,
      },
      occurred_at: this.nowIso,
    });
    return deleted;
  }

  revokeScopeOnServer(scopeId: string): void {
    const xid = this.allocXid();
    const prev = this.scopes.get(scopeId) ?? { scope_version: 1, key_epoch: 1, status: "ACTIVE" as const };
    const nextVersion = prev.scope_version + 1;
    const nextEpoch = prev.key_epoch + 1;
    this.scopes.set(scopeId, { scope_version: nextVersion, key_epoch: nextEpoch, status: "REVOKED" });
    this.nextControlSeq += 1;
    this.entitlements.push({
      control_seq: this.nextControlSeq,
      control_cursor: `${xid}:${this.nextControlSeq}`,
      scope_id: scopeId,
      scope_version: nextVersion,
      key_epoch: nextEpoch,
      status: "REVOKED",
      occurred_at: this.nowIso,
    });
  }

  createFetch(): typeof fetch {
    return (async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const url = new URL(typeof input === "string" ? input : input.toString());
      if (this.rejectWith401) {
        return new Response(JSON.stringify({ code: "UNAUTHENTICATED", detail: "Token expired." }), {
          status: 401,
          headers: { "Content-Type": "application/problem+json" },
        });
      }

      if (url.pathname === "/_spike/sync/commands" && init?.method === "POST") {
        const cmd = JSON.parse(String(init.body)) as MockCommandPayload;
        this.pushedCommands.push(cmd);

        if (cmd.sync_protocol_version !== 1) {
          return new Response(
            JSON.stringify({ code: "SYNC_PROTOCOL_UNSUPPORTED", supported_versions: [1] }),
            { status: 426, headers: { "Content-Type": "application/problem+json" } }
          );
        }

        if (this.nextCommandInProgressRetryAfter !== null) {
          const retryAfter = this.nextCommandInProgressRetryAfter;
          this.nextCommandInProgressRetryAfter = null;
          return new Response(
            JSON.stringify({
              code: "IDEMPOTENCY_IN_PROGRESS",
              detail: "This operation is currently being processed; retry shortly.",
            }),
            {
              status: 409,
              headers: {
                "Content-Type": "application/problem+json",
                "Retry-After": String(retryAfter),
              },
            }
          );
        }

        if (this.nextCommandIdempotencyMismatch) {
          this.nextCommandIdempotencyMismatch = false;
          return new Response(
            JSON.stringify({
              code: "IDEMPOTENCY_MISMATCH",
              detail: "Operation ID was already used with a different command or payload.",
            }),
            { status: 409, headers: { "Content-Type": "application/problem+json" } }
          );
        }

        const scopeId = tripScopeId(cmd.entity_id);
        const scope = this.scopes.get(scopeId);
        if (scope?.status === "REVOKED") {
          return new Response(JSON.stringify({ code: "FORBIDDEN", detail: "Scope revoked." }), {
            status: 403,
            headers: { "Content-Type": "application/problem+json" },
          });
        }

        const existingAck = this.idempotency.get(cmd.operation_id);
        if (existingAck) {
          return new Response(JSON.stringify({ ...existingAck.body, replayed: true }), {
            status: existingAck.status,
            headers: { "Content-Type": "application/json" },
          });
        }

        const ageMs = Date.parse(this.nowIso) - Date.parse(cmd.client_created_at);
        if (ageMs > 120 * 24 * 60 * 60 * 1000) {
          return new Response(
            JSON.stringify({
              code: "SYNC_OPERATION_EXPIRED",
              detail: "Offline operation exceeded 120 days.",
              max_offline_days: 120,
            }),
            { status: 409, headers: { "Content-Type": "application/problem+json" } }
          );
        }

        const xid = this.allocXid();
        let committedTrip: TripRecord;
        let statusCode = 200;
        let changeType: "UPSERT" | "TOMBSTONE" = "UPSERT";

        if (cmd.command_type === "trip.create") {
          committedTrip = {
            id: cmd.entity_id,
            scope_id: scopeId,
            title: cmd.payload.title ?? "",
            destination: cmd.payload.destination ?? "",
            notes: cmd.payload.notes ?? "",
            version: 1,
            deleted_at: null,
            updated_at: this.nowIso,
          };
          this.trips.set(cmd.entity_id, committedTrip);
          this.scopes.set(scopeId, { scope_version: 1, key_epoch: 1, status: "ACTIVE" });
          this.nextControlSeq += 1;
          this.entitlements.push({
            control_seq: this.nextControlSeq,
            control_cursor: `${xid}:${this.nextControlSeq}`,
            scope_id: scopeId,
            scope_version: 1,
            key_epoch: 1,
            status: "ACTIVE",
            occurred_at: this.nowIso,
          });
          statusCode = 201;
        } else {
          const current = this.trips.get(cmd.entity_id);
          if (!current) {
            return new Response(JSON.stringify({ code: "NOT_FOUND" }), { status: 404 });
          }
          if (current.deleted_at !== null || current.version !== cmd.base_version) {
            return new Response(
              JSON.stringify({
                code: "VERSION_CONFLICT",
                detail: "Server version moved ahead.",
                server_version: current.version,
                server_snapshot: current,
              }),
              { status: 409, headers: { "Content-Type": "application/problem+json" } }
            );
          }
          if (cmd.command_type === "trip.update") {
            committedTrip = {
              ...current,
              title: cmd.payload.title ?? current.title,
              destination: cmd.payload.destination ?? current.destination,
              notes: cmd.payload.notes ?? current.notes,
              version: current.version + 1,
              updated_at: this.nowIso,
            };
          } else {
            committedTrip = {
              ...current,
              version: current.version + 1,
              deleted_at: this.nowIso,
              updated_at: this.nowIso,
            };
            changeType = "TOMBSTONE";
          }
          this.trips.set(cmd.entity_id, committedTrip);
        }

        this.nextChangeSeq += 1;
        this.changes.push({
          change_seq: this.nextChangeSeq,
          cursor: `${xid}:${this.nextChangeSeq}`,
          scope_id: scopeId,
          entity_type: "trip",
          entity_id: committedTrip.id,
          change_type: changeType,
          entity_version: committedTrip.version,
          origin_operation_id: cmd.operation_id,
          payload:
            changeType === "TOMBSTONE"
              ? {
                  id: committedTrip.id,
                  scope_id: scopeId,
                  version: committedTrip.version,
                  deleted_at: committedTrip.deleted_at,
                }
              : { ...committedTrip },
          occurred_at: this.nowIso,
        });

        const ackBody = {
          operation_id: cmd.operation_id,
          replayed: false,
          entity_id: committedTrip.id,
          scope_id: scopeId,
          version: committedTrip.version,
          change_seq: this.nextChangeSeq,
          deleted_at: committedTrip.deleted_at,
          server_trip: committedTrip,
          applied_at: this.nowIso,
        };
        this.idempotency.set(cmd.operation_id, { status: statusCode, body: ackBody });

        if (this.dropNextCommandAck) {
          this.dropNextCommandAck = false;
          throw new TypeError("Simulated network timeout after server commit");
        }

        return new Response(JSON.stringify(ackBody), {
          status: statusCode,
          headers: { "Content-Type": "application/json" },
        });
      }

      if (url.pathname === "/_spike/sync/changes" && init?.method === "GET") {
        const protocol = Number(url.searchParams.get("protocol_version") ?? "1");
        if (protocol !== 1) {
          return new Response(JSON.stringify({ code: "SYNC_PROTOCOL_UNSUPPORTED" }), {
            status: 426,
          });
        }
        const cursor = url.searchParams.get("cursor") ?? ZERO_CURSOR;
        const controlCursor = url.searchParams.get("control_cursor") ?? ZERO_CURSOR;
        const pendingControl = this.entitlements.filter(
          (ev) => compareCursor(ev.control_cursor, controlCursor) > 0
        );
        const nextControlCursor =
          pendingControl.length > 0
            ? pendingControl[pendingControl.length - 1]!.control_cursor
            : controlCursor;

        if (compareCursor(cursor, this.minRetainedCursor) < 0) {
          return new Response(
            JSON.stringify({
              code: "SYNC_CURSOR_EXPIRED",
              min_retained_cursor: this.minRetainedCursor,
              resync_required: true,
              entitlement_events: pendingControl,
              next_control_cursor: nextControlCursor,
            }),
            { status: 410, headers: { "Content-Type": "application/problem+json" } }
          );
        }

        // Domain RLS filters out changes for REVOKED scopes while still returning control events.
        const limit = Math.max(1, Number(url.searchParams.get("limit") ?? "50"));
        const visibleChanges = this.changes.filter((ch) => {
          if (compareCursor(ch.cursor, cursor) <= 0) {
            return false;
          }
          const scope = this.scopes.get(ch.scope_id);
          return scope?.status === "ACTIVE";
        });
        const page = visibleChanges.slice(0, limit);
        const hasMore = visibleChanges.length > limit;
        const nextCursor = page.length > 0 ? page[page.length - 1]!.cursor : cursor;
        return new Response(
          JSON.stringify({
            protocol_version: 1,
            entitlement_events: pendingControl,
            next_control_cursor: nextControlCursor,
            changes: page,
            next_cursor: nextCursor,
            has_more: hasMore,
            server_time: this.nowIso,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }

      if (url.pathname === "/_spike/sync/snapshot" && init?.method === "GET") {
        const authorizedScopes = Array.from(this.scopes.entries())
          .filter(([, meta]) => meta.status === "ACTIVE")
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([scopeId, meta]) => ({
            scope_id: scopeId,
            scope_version: meta.scope_version,
            key_epoch: meta.key_epoch,
          }));
        const activeScopeSet = new Set(authorizedScopes.map((s) => s.scope_id));
        const items = Array.from(this.trips.values())
          .filter((t) => t.deleted_at === null && activeScopeSet.has(t.scope_id))
          .sort((a, b) => a.id.localeCompare(b.id));
        const tombstones = Array.from(this.trips.values())
          .filter((t) => t.deleted_at !== null && activeScopeSet.has(t.scope_id))
          .sort((a, b) => a.id.localeCompare(b.id))
          .map((t) => ({
            id: t.id,
            scope_id: t.scope_id,
            version: t.version,
            deleted_at: t.deleted_at!,
            updated_at: t.updated_at,
          }));
        const latestChangeCursor =
          this.changes.length > 0 ? this.changes[this.changes.length - 1]!.cursor : ZERO_CURSOR;
        const defaultSnapshotCursor =
          compareCursor(latestChangeCursor, this.minRetainedCursor) >= 0
            ? latestChangeCursor
            : this.minRetainedCursor;
        const snapshotCursor = this.forcedSnapshotCursor ?? defaultSnapshotCursor;
        const latestControlCursor =
          this.entitlements.length > 0
            ? this.entitlements[this.entitlements.length - 1]!.control_cursor
            : ZERO_CURSOR;
        const checksum = computeSnapshotChecksum({
          snapshot_cursor: snapshotCursor,
          authorized_scopes: authorizedScopes,
          items,
          tombstones,
        });
        const body: SnapshotResponseDto = {
          protocol_version: 1,
          snapshot_cursor: snapshotCursor,
          latest_control_cursor: latestControlCursor,
          authorized_scopes: authorizedScopes,
          items,
          tombstones,
          checksum_sha256: this.corruptNextSnapshotChecksum ? "0".repeat(64) : checksum,
          generated_at: this.nowIso,
        };
        this.corruptNextSnapshotChecksum = false;
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }

      return new Response("Not Found", { status: 404 });
    }) as typeof fetch;
  }
}

describe("SYNC-01 client engine against real on-disk SQLite 3", () => {
  let tempDir: string;
  let openAdapters: RealSqliteBridgeAdapter[] = [];

  beforeEach(() => {
    tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-sync01-"));
    openAdapters = [];
  });

  afterEach(async () => {
    for (const adapter of openAdapters) {
      await adapter.closeAsync();
    }
    openAdapters = [];
    fs.rmSync(tempDir, { recursive: true, force: true });
  });

  async function openStore(filename = "client.db"): Promise<{
    adapter: RealSqliteBridgeAdapter;
    store: SyncStore;
    dbPath: string;
  }> {
    const dbPath = path.join(tempDir, filename);
    const adapter = await RealSqliteBridgeAdapter.open(dbPath);
    openAdapters.push(adapter);
    const store = new SyncStore(adapter);
    await store.initialize();
    return { adapter, store, dbPath };
  }

  it("persists offline create across real SQLite reopen, syncs online, and remains readable offline", async () => {
    const server = new FaultInjectableSyncServer();
    const { adapter, store } = await openStore();

    await store.queueCreateTrip({
      operationId: "op-offline-create-1",
      tripId: "11111111-1111-4111-8111-111111111111",
      title: "Da Nang Surf Week",
      destination: "Da Nang",
      notes: "Created in airplane mode",
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });
    expect(await store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        title: "Da Nang Surf Week",
        syncBadge: "Pending sync",
      }),
    ]);

    // Close SQLite completely and reopen from disk while still offline.
    await adapter.closeAsync();
    const reopened = await openStore();
    expect(await reopened.store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        title: "Da Nang Surf Week",
        syncBadge: "Pending sync",
      }),
    ]);

    // Come online and sync.
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store: reopened.store,
      deviceId: "dev-android-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    const outcome = await coord.syncOnce();
    expect(outcome.status).toBe("OK");
    expect(outcome.pushedCount).toBe(1);
    expect(await reopened.store.listAllPendingOperations()).toEqual([]);
    expect(await reopened.store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        title: "Da Nang Surf Week",
        version: 1,
        syncBadge: "Synced",
      }),
    ]);

    // Reopen again strictly offline and verify authoritative server copy is readable on disk.
    await reopened.adapter.closeAsync();
    const offlineRead = await openStore();
    expect(await offlineRead.store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        title: "Da Nang Surf Week",
        version: 1,
        syncBadge: "Synced",
      }),
    ]);
  });

  it("handles timeout after commit (retry dedup), pull-before-ACK, and ACK-before-pull cleanly", async () => {
    const server = new FaultInjectableSyncServer();
    const { store } = await openStore();
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-android-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });

    const tripId = "22222222-2222-4222-8222-222222222222";
    await store.queueCreateTrip({
      operationId: "op-create-timeout",
      tripId,
      title: "Hoi An Lanterns",
      destination: "Hoi An",
      notes: "Initial",
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });

    // 1. Timeout AFTER server commits -> retry same operation_id gets idempotent replay, zero duplicates.
    server.dropNextCommandAck = true;
    const failedPush = await coord.pushPending();
    expect(failedPush.status).toBe("OFFLINE");
    expect(server.trips.size).toBe(1);

    // Retry push before pull -> server replays canonical ACK cleanly (ACK-before-pull).
    const retryPush = await coord.pushPending();
    expect(retryPush.status).toBe("OK");
    expect(retryPush.replayedCount).toBe(1);
    expect(server.trips.size).toBe(1);
    expect(await store.listAllPendingOperations()).toEqual([]);

    // Queue op2 (update) + op3 (dependent update) BEFORE pull arrives for op1.
    await store.queueUpdateTrip({
      operationId: "op-upd-pull-before-ack",
      tripId,
      title: "Hoi An Night Market",
      destination: "Hoi An",
      notes: "v2 edit",
      clientCreatedAtIso: "2026-12-02T01:56:00.000Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-upd-dependent-v3",
      tripId,
      title: "Hoi An Final Plan",
      destination: "Hoi An",
      notes: "v3 edit",
      clientCreatedAtIso: "2026-12-02T01:57:00.000Z",
    });

    // 2. Push op2 with dropped ACK (server commits v2), then run PULL BEFORE retrying op2 (pull-before-ACK).
    server.dropNextCommandAck = true;
    const push2 = await coord.pushPending();
    expect(push2.status).toBe("OFFLINE");

    const pullResult = await coord.pullOnce();
    expect(pullResult.status).toBe("OK");
    // Pull matched origin_operation_id="op-upd-pull-before-ack", deleted it, preserved op3, and rebased op3 to baseVersion=2!
    const remaining = await store.listAllPendingOperations();
    expect(remaining).toHaveLength(1);
    expect(remaining[0]!.operationId).toBe("op-upd-dependent-v3");
    expect(remaining[0]!.baseVersion).toBe(2);

    // 3. Push op3 -> cleanly commits v3 with zero conflicts or overwrites.
    const finalSync = await coord.syncOnce();
    expect(finalSync.status).toBe("OK");
    expect(finalSync.pushedCount).toBe(1);
    expect(await store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        title: "Hoi An Final Plan",
        version: 3,
        syncBadge: "Synced",
      }),
    ]);
  });

  it("blocks downstream dependent ops on 409 VERSION_CONFLICT while preserving local draft and server snapshot", async () => {
    const server = new FaultInjectableSyncServer();
    const tripId = "33333333-3333-4333-8333-333333333333";
    server.seedServerTrip({
      id: tripId,
      scope_id: tripScopeId(tripId),
      title: "Sapa Trek v1",
      destination: "Sapa",
      notes: "Initial",
      version: 1,
      deleted_at: null,
      updated_at: "2026-12-02T01:00:00.000Z",
    });

    const { store } = await openStore();
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    await coord.pullOnce();

    // Another device updates the trip on server to v2 while this client is offline.
    server.mutateTripOnServer(tripId, {
      title: "Sapa Server v2",
      notes: "Authoritative server edit",
      opId: "remote-op-v2",
    });

    // Offline client queues two dependent edits against stale v1.
    await store.queueUpdateTrip({
      operationId: "op-conflict-head",
      tripId,
      title: "Local Draft A",
      destination: "Sapa",
      notes: "Must not be silently lost",
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });
    await store.queueUpdateTrip({
      operationId: "op-blocked-downstream",
      tripId,
      title: "Local Draft B",
      destination: "Sapa",
      notes: "Must not upload out of order",
      clientCreatedAtIso: "2026-12-02T01:56:00.000Z",
    });

    const push = await coord.pushPending();
    expect(push.status).toBe("OK");
    expect(push.conflictCount).toBe(1);

    // Downstream op was NEVER sent to server because head op conflicted.
    expect(server.pushedCommands.map((c) => c.operation_id)).toEqual(["op-conflict-head"]);

    // Subsequent pushPending does NOT retry conflicted op in an infinite loop.
    const secondPush = await coord.pushPending();
    expect(secondPush.pushedCount).toBe(0);
    expect(server.pushedCommands).toHaveLength(1);

    // Both local draft and authoritative server snapshot are preserved in sync_conflicts.
    const conflicts = await store.listConflicts();
    expect(conflicts).toHaveLength(1);
    expect(conflicts[0]!.localDraft).toEqual(expect.objectContaining({ title: "Local Draft A" }));
    expect(conflicts[0]!.serverSnapshot?.title).toBe("Sapa Server v2");
    expect(conflicts[0]!.serverVersion).toBe(2);

    const visible = await store.listVisibleTrips();
    expect(visible[0]!.syncBadge).toBe("Conflict");
    expect(visible[0]!.hasConflict).toBe(true);
  });

  it("handles explicit tombstone deletes cleanly across client sync", async () => {
    const server = new FaultInjectableSyncServer();
    const tripId = "44444444-4444-4444-8444-444444444444";
    server.seedServerTrip({
      id: tripId,
      scope_id: tripScopeId(tripId),
      title: "Temporary Trip",
      destination: "Can Tho",
      notes: "To delete",
      version: 1,
      deleted_at: null,
      updated_at: "2026-12-02T01:00:00.000Z",
    });

    const { store } = await openStore();
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    await coord.pullOnce();
    expect(await store.listVisibleTrips()).toHaveLength(1);

    await store.queueDeleteTrip({
      operationId: "op-delete-1",
      tripId,
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });
    expect(await store.listVisibleTrips()).toEqual([]);

    const syncRes = await coord.syncOnce();
    expect(syncRes.status).toBe("OK");
    expect(syncRes.pushedCount).toBe(1);
    expect(await store.listVisibleTrips()).toEqual([]);
    const raw = await store.listRawServerTrips();
    expect(raw[0]!.deleted_at).not.toBeNull();
  });

  it("recovers from 410 expired cursor via staging snapshot swap while preserving pending ops, and aborts on corrupt checksum", async () => {
    const server = new FaultInjectableSyncServer();
    const existingTripId = "55555555-5555-4555-8555-555555555555";
    const offlineNewTripId = "66666666-6666-4666-8666-666666666666";
    server.seedServerTrip({
      id: existingTripId,
      scope_id: tripScopeId(existingTripId),
      title: "Mekong Delta v1",
      destination: "Can Tho",
      notes: "v1",
      version: 1,
      deleted_at: null,
      updated_at: "2026-12-02T01:00:00.000Z",
    });

    const { store } = await openStore();
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    await coord.pullOnce();

    // Server advances and compacts old changes past client's cursor.
    server.mutateTripOnServer(existingTripId, {
      title: "Mekong Delta v2",
      notes: "Updated while client offline",
      opId: "remote-op-compact",
    });
    const cursorBeforeCompaction = await store.getCursor();
    server.minRetainedCursor = "200:5";

    // Meanwhile client creates a brand-new trip offline before resyncing.
    await store.queueCreateTrip({
      operationId: "op-offline-preserved",
      tripId: offlineNewTripId,
      title: "Preserved Offline Draft",
      destination: "Ninh Binh",
      notes: "Must survive 410 snapshot swap",
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });

    // 1. Corrupt snapshot checksum MUST abort without modifying live server_trips, cursor, or pending_operations.
    server.corruptNextSnapshotChecksum = true;
    await expect(coord.pullOnce()).rejects.toThrow(SyncChecksumError);
    expect(await store.getCursor()).toBe(cursorBeforeCompaction);
    expect((await store.listRawServerTrips())[0]!.title).toBe("Mekong Delta v1");
    expect(await store.listAllPendingOperations()).toHaveLength(1);

    // 2. Valid snapshot checksum atomically swaps staging -> server_trips, advances cursor, and preserves pending ops!
    const pullRes = await coord.pullOnce();
    expect(pullRes.status).toBe("OK");
    expect(pullRes.resyncedFromSnapshot).toBe(true);
    expect(compareCursor(await store.getCursor(), "200:5")).toBeGreaterThanOrEqual(0);
    expect((await store.listRawServerTrips())[0]!.title).toBe("Mekong Delta v2");
    expect(await store.listAllPendingOperations()).toHaveLength(1);
    expect((await store.listVisibleTrips()).map((t) => t.title)).toEqual([
      "Mekong Delta v2",
      "Preserved Offline Draft",
    ]);
  });

  it("processes revoke-while-offline control stream FIRST, locking scope key and purging server cache and pending edits", async () => {
    const server = new FaultInjectableSyncServer();
    const sharedTripId = "77777777-7777-4777-8777-777777777777";
    const sharedScope = tripScopeId(sharedTripId);
    server.seedServerTrip({
      id: sharedTripId,
      scope_id: sharedScope,
      title: "Shared Private Trip",
      destination: "Phu Quoc",
      notes: "Confidential hotel confirmation",
      version: 1,
      deleted_at: null,
      updated_at: "2026-12-02T01:00:00.000Z",
    });

    const { store } = await openStore();
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-revoked",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    await coord.pullOnce();
    expect(await store.listVisibleTrips()).toHaveLength(1);

    // User queues an offline edit while revoked on server.
    await store.queueUpdateTrip({
      operationId: "op-edit-while-revoked",
      tripId: sharedTripId,
      title: "Offline Edit After Revoke",
      destination: "Phu Quoc",
      notes: "Should be purged on revocation",
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });
    server.revokeScopeOnServer(sharedScope);

    // Sync runs control-stream pull first -> locks key & purges server_trips, conflicts, and pending_operations.
    const res = await coord.syncOnce();
    expect(res.status).toBe("OK");
    expect(res.controlEventCount).toBe(1);
    expect(server.pushedCommands).toHaveLength(0);
    expect(await store.listVisibleTrips()).toEqual([]);
    expect(await store.listRawServerTrips()).toEqual([]);
    expect(await store.listAllPendingOperations()).toEqual([]);
    const scopes = await store.listScopes();
    expect(scopes).toEqual([
      expect.objectContaining({
        scope_id: sharedScope,
        status: "REVOKED",
        key_locked: 1,
        key_epoch: 2,
      }),
    ]);
  });

  it("recovers real on-disk SQLite WAL cleanly after OS SIGKILL mid-transaction without losing prior pending ops", async () => {
    const { adapter, store, dbPath } = await openStore("crash-recovery.db");
    await store.queueCreateTrip({
      operationId: "op-before-crash",
      tripId: "88888888-8888-4888-8888-888888888888",
      title: "Committed Before Crash",
      destination: "Dalat",
      notes: "Safe in WAL",
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });

    // Begin a real SQLite transaction, write an uncommitted pending op, and hard-kill the OS worker.
    await adapter.simulateHardCrashMidTransaction(
      "INSERT INTO pending_operations " +
        "(operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
        "VALUES (?, ?, ?, 'trip.create', NULL, ?, ?, 'PENDING')",
      "op-uncommitted-crash",
      "99999999-9999-4999-8999-999999999999",
      "trip:99999999-9999-4999-8999-999999999999",
      JSON.stringify({ title: "Half Written", destination: "Nowhere", notes: "" }),
      "2026-12-02T01:56:00.000Z"
    );

    // Reopen the exact same on-disk .db file with a brand-new SQLite process.
    const recoveredAdapter = await RealSqliteBridgeAdapter.open(dbPath);
    openAdapters.push(recoveredAdapter);
    expect(await recoveredAdapter.integrityCheck()).toBe("ok");

    const recoveredStore = new SyncStore(recoveredAdapter);
    const pending = await recoveredStore.listAllPendingOperations();
    expect(pending.map((op) => op.operationId)).toEqual(["op-before-crash"]);
    expect((await recoveredStore.listVisibleTrips()).map((t) => t.title)).toEqual([
      "Committed Before Crash",
    ]);
  });

  it("preserves local drafts safely on expired JWT (401), >120-day age cutoff, and unsupported protocol version (426)", async () => {
    const server = new FaultInjectableSyncServer();
    const { store } = await openStore();

    await store.queueCreateTrip({
      operationId: "op-ancient-125d",
      tripId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
      title: "Old Offline Draft",
      destination: "Hue",
      notes: "Created 125 days ago",
      clientCreatedAtIso: "2026-07-25T00:00:00.000Z",
    });

    // 1. Expired JWT -> REAUTH_REQUIRED, local draft intact.
    server.rejectWith401 = true;
    const coord401 = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "expired-jwt",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    expect((await coord401.syncOnce()).status).toBe("REAUTH_REQUIRED");
    expect(await store.getMeta("auth_state")).toBe("REAUTH_REQUIRED");
    expect(await store.listVisibleTrips()).toHaveLength(1);

    // 2. Unsupported protocol version -> UPGRADE_REQUIRED, local draft intact.
    server.rejectWith401 = false;
    const coord426 = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      protocolVersion: 99,
      nowIso: () => server.nowIso,
    });
    expect((await coord426.syncOnce()).status).toBe("UPGRADE_REQUIRED");
    expect(await store.getMeta("protocol_state")).toBe("UPGRADE_REQUIRED");
    expect(await store.listVisibleTrips()).toHaveLength(1);

    // 3. Valid protocol + auth, >120-day op -> marked FAILED_TERMINAL ("Sync failed") without discarding draft.
    const coordOk = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    const res = await coordOk.syncOnce();
    expect(res.status).toBe("OK");
    expect(res.expiredOpCount).toBe(1);
    const visible = await store.listVisibleTrips();
    expect(visible).toEqual([
      expect.objectContaining({
        title: "Old Offline Draft",
        syncBadge: "Sync failed",
        hasTerminalFailure: true,
      }),
    ]);
  });

  it("keeps 409 IDEMPOTENCY_IN_PROGRESS pending with Retry-After and marks 409 IDEMPOTENCY_MISMATCH terminal", async () => {
    const server = new FaultInjectableSyncServer();
    const { store } = await openStore();
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });

    const tripId = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
    await store.queueCreateTrip({
      operationId: "op-in-progress-contention",
      tripId,
      title: "Contended Create",
      destination: "Nha Trang",
      notes: "Must remain pending and retry cleanly",
      clientCreatedAtIso: "2026-12-02T01:55:00.000Z",
    });

    // 1. Temporary 409 IDEMPOTENCY_IN_PROGRESS with Retry-After: 3 must NOT record a conflict.
    server.nextCommandInProgressRetryAfter = 3;
    const contended = await coord.syncOnce();
    expect(contended.status).toBe("RETRY_LATER");
    expect(contended.retryAfterSeconds).toBe(3);
    expect(contended.conflictCount).toBe(0);
    expect(await store.listConflicts()).toEqual([]);

    const pendingAfterContention = await store.listAllPendingOperations();
    expect(pendingAfterContention).toHaveLength(1);
    expect(pendingAfterContention[0]!.status).toBe("PENDING");
    expect(pendingAfterContention[0]!.retryCount).toBe(1);
    expect((await store.listVisibleTrips())[0]!.syncBadge).toBe("Pending sync");

    // 2. Subsequent retry succeeds cleanly once server contention clears.
    const retried = await coord.syncOnce();
    expect(retried.status).toBe("OK");
    expect(retried.pushedCount).toBe(1);
    expect(await store.listAllPendingOperations()).toEqual([]);
    expect((await store.listVisibleTrips())[0]!.syncBadge).toBe("Synced");

    // 3. 409 IDEMPOTENCY_MISMATCH marks FAILED_TERMINAL ("Sync failed") without creating a version conflict.
    await store.queueUpdateTrip({
      operationId: "op-mismatch-terminal",
      tripId,
      title: "Tampered Replay",
      destination: "Nha Trang",
      notes: "Mismatch test",
      clientCreatedAtIso: "2026-12-02T01:58:00.000Z",
    });
    server.nextCommandIdempotencyMismatch = true;
    const mismatchRes = await coord.pushPending();
    expect(mismatchRes.status).toBe("OK");
    expect(mismatchRes.conflictCount).toBe(0);
    expect(await store.listConflicts()).toEqual([]);
    const opsAfterMismatch = await store.listAllPendingOperations();
    expect(opsAfterMismatch[0]!.status).toBe("FAILED_TERMINAL");
    expect(opsAfterMismatch[0]!.errorCode).toBe("IDEMPOTENCY_MISMATCH");
    expect((await store.listVisibleTrips())[0]!.syncBadge).toBe("Sync failed");
  });

  it("preserves blocking Sync failed badge across subsequent dependent pending edits and deletes", async () => {
    const server = new FaultInjectableSyncServer();
    const { store } = await openStore();
    const coord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });

    const tripId = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
    await store.queueCreateTrip({
      operationId: "op-failed-create-head",
      tripId,
      title: "Expired Offline Create",
      destination: "Quy Nhon",
      notes: "Fails terminally (>120d)",
      clientCreatedAtIso: "2026-07-20T00:00:00.000Z",
    });

    const firstPush = await coord.pushPending();
    expect(firstPush.expiredOpCount).toBe(1);
    expect(await store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        id: tripId,
        title: "Expired Offline Create",
        syncBadge: "Sync failed",
        hasTerminalFailure: true,
      }),
    ]);

    // Queue a later PENDING update on the same entity: upload stays blocked and badge MUST stay "Sync failed".
    await store.queueUpdateTrip({
      operationId: "op-pending-update-after-failed-create",
      tripId,
      title: "Edited After Failed Create",
      destination: "Quy Nhon",
      notes: "Still blocked behind failed create",
      clientCreatedAtIso: "2026-12-02T01:58:00.000Z",
    });

    expect(await store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        id: tripId,
        title: "Edited After Failed Create",
        syncBadge: "Sync failed",
        hasTerminalFailure: true,
      }),
    ]);

    const blockedPush = await coord.pushPending();
    expect(blockedPush.pushedCount).toBe(0);
    expect(server.pushedCommands.map((c) => c.operation_id)).toEqual(["op-failed-create-head"]);

    // Even a subsequent PENDING delete must not silently hide the blocking Sync failed entity.
    await store.queueDeleteTrip({
      operationId: "op-pending-delete-after-failed-create",
      tripId,
      clientCreatedAtIso: "2026-12-02T01:59:00.000Z",
    });
    expect(await store.listVisibleTrips()).toEqual([
      expect.objectContaining({
        id: tripId,
        syncBadge: "Sync failed",
        hasTerminalFailure: true,
      }),
    ]);
  });

  it("does not resurrect deleted trips during paginated snapshot catch-up across 2,002 historical events", async () => {
    const server = new FaultInjectableSyncServer();
    const deletedTripId = "dddddddd-dddd-4ddd-8ddd-dddddddddddd";
    const activeTripId = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee";

    // Event #1: UPSERT v1 of deletedTripId.
    server.seedServerTrip({
      id: deletedTripId,
      scope_id: tripScopeId(deletedTripId),
      title: "Deleted Trip That Must Never Resurrect",
      destination: "Phu Quoc",
      notes: "v1 created before 2,000 events",
      version: 1,
      deleted_at: null,
      updated_at: "2026-12-02T01:00:00.000Z",
    });

    // Event #2: UPSERT v1 of activeTripId, followed by 1,999 updates (2,001 events total so far).
    server.seedServerTrip({
      id: activeTripId,
      scope_id: tripScopeId(activeTripId),
      title: "Active Long-History Trip",
      destination: "Da Lat",
      notes: "v1",
      version: 1,
      deleted_at: null,
      updated_at: "2026-12-02T01:01:00.000Z",
    });
    for (let i = 1; i <= 1999; i += 1) {
      server.mutateTripOnServer(activeTripId, {
        title: `Active Long-History Trip rev ${i + 1}`,
        notes: `Update ${i}`,
        opId: `hist-op-${i}`,
      });
    }

    // Event #2,002: TOMBSTONE v2 of deletedTripId at the tail of paginated history.
    server.deleteTripOnServer(deletedTripId, "hist-op-delete-tail");
    expect(server.changes).toHaveLength(2002);

    // Simulate cursor expiration (410) where snapshot_cursor is anchored BEFORE all 2,002 events
    // (mirroring safe_xmin held back by an earlier concurrent transaction).
    server.minRetainedCursor = "50:0";
    server.forcedSnapshotCursor = "50:0";

    const { store } = await openStore("snapshot-tombstone-2002.db");

    // 1. Bounded partial catch-up (5 pages = 250 events): replays Event #1 (UPSERT v1 of deletedTripId)
    //    and stops long before reaching Event #2,002 (TOMBSTONE v2).
    const boundedCoord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
      maxPullPages: 5,
    });
    const partialOutcome = await boundedCoord.syncOnce();
    expect(partialOutcome.status).toBe("PARTIAL_PULL");
    expect(partialOutcome.hasMore).toBe(true);
    expect(partialOutcome.resyncedFromSnapshot).toBe(true);
    expect(partialOutcome.pulledChangeCount).toBe(250);

    // Deleted trip MUST NOT be resurrected even mid-catch-up before reaching the tombstone page!
    const midVisible = await store.listVisibleTrips();
    expect(midVisible.map((t) => t.id)).toEqual([activeTripId]);
    const midDeletedRaw = (await store.listRawServerTrips()).find((t) => t.id === deletedTripId);
    expect(midDeletedRaw?.version).toBe(2);
    expect(midDeletedRaw?.deleted_at).not.toBeNull();

    // 2. Drain the remaining 1,752 events through Event #2,002 with default page budget.
    const fullCoord = new SyncCoordinator({
      baseUrl: "http://sync.test",
      store,
      deviceId: "dev-1",
      getAccessToken: async () => "valid-token",
      fetchImpl: server.createFetch(),
      nowIso: () => server.nowIso,
    });
    const drainedOutcome = await fullCoord.syncOnce();
    expect(drainedOutcome.status).toBe("OK");
    expect(drainedOutcome.hasMore).toBe(false);
    expect(drainedOutcome.pulledChangeCount).toBe(1752);

    const finalVisible = await store.listVisibleTrips();
    expect(finalVisible).toEqual([
      expect.objectContaining({
        id: activeTripId,
        version: 2000,
        syncBadge: "Synced",
      }),
    ]);
  }, 20000);
});
