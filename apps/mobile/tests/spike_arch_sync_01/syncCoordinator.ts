import {
  type ChangeEventDto,
  type EntitlementEventDto,
  type SnapshotResponseDto,
  type SyncStore,
  type TripRecord,
  compareCursor,
} from "./syncStore";

export interface SyncCoordinatorOptions {
  readonly baseUrl: string;
  readonly store: SyncStore;
  readonly deviceId: string;
  readonly getAccessToken: () => Promise<string | null>;
  readonly fetchImpl?: typeof fetch;
  readonly protocolVersion?: number;
  readonly correlationIdPrefix?: string;
  readonly nowIso?: () => string;
  readonly maxPullPages?: number;
}

export interface SyncCycleOutcome {
  readonly status:
    | "OK"
    | "PARTIAL_PULL"
    | "RETRY_LATER"
    | "REAUTH_REQUIRED"
    | "UPGRADE_REQUIRED"
    | "OFFLINE";
  readonly pushedCount: number;
  readonly replayedCount: number;
  readonly conflictCount: number;
  readonly expiredOpCount: number;
  readonly pulledChangeCount: number;
  readonly controlEventCount: number;
  readonly resyncedFromSnapshot: boolean;
  readonly hasMore?: boolean;
  readonly retryAfterSeconds?: number;
}

interface CommandAckDto {
  readonly operation_id: string;
  readonly replayed: boolean;
  readonly entity_id: string;
  readonly scope_id: string;
  readonly version: number;
  readonly change_seq: number;
  readonly deleted_at: string | null;
  readonly server_trip: TripRecord;
  readonly applied_at: string;
}

interface PullChangesDto {
  readonly protocol_version: number;
  readonly entitlement_events: readonly EntitlementEventDto[];
  readonly next_control_cursor: string;
  readonly changes: readonly ChangeEventDto[];
  readonly next_cursor: string;
  readonly has_more: boolean;
  readonly server_time: string;
}

interface ProblemJson {
  readonly code?: string;
  readonly detail?: string;
  readonly server_version?: number | null;
  readonly server_snapshot?: TripRecord | null;
  readonly entitlement_events?: readonly EntitlementEventDto[];
  readonly next_control_cursor?: string;
}

function parseRetryAfterSeconds(headerValue: string | null, nowIso: string): number {
  if (!headerValue) {
    return 1;
  }
  const trimmed = headerValue.trim();
  if (/^\d+$/.test(trimmed)) {
    return Math.max(1, Number.parseInt(trimmed, 10));
  }
  const parsedDateMs = Date.parse(trimmed);
  if (!Number.isNaN(parsedDateMs)) {
    const deltaSeconds = Math.ceil((parsedDateMs - Date.parse(nowIso)) / 1000);
    return Math.max(1, deltaSeconds);
  }
  return 1;
}

/**
 * Minimal custom sync coordinator (API command upload + cursor change feed + entitlement control
 * stream + atomic snapshot resync) for SYNC-01 and the ARCH-01 host Walking Skeleton.
 */
export class SyncCoordinator {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private readonly protocolVersion: number;
  private readonly correlationIdPrefix: string;
  private readonly nowIso: () => string;
  private readonly maxPullPages: number;
  private reqCounter = 0;

  constructor(private readonly options: SyncCoordinatorOptions) {
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch;
    this.protocolVersion = options.protocolVersion ?? 1;
    this.correlationIdPrefix = options.correlationIdPrefix ?? "mob-sync";
    this.nowIso = options.nowIso ?? (() => new Date().toISOString());
    this.maxPullPages = Math.max(1, options.maxPullPages ?? 200);
  }

  private nextCorrelationId(): string {
    this.reqCounter += 1;
    return `${this.correlationIdPrefix}-${this.reqCounter}`;
  }

  private async buildAuthHeaders(): Promise<Record<string, string> | null> {
    const token = await this.options.getAccessToken();
    if (!token) {
      await this.options.store.setMeta("auth_state", "REAUTH_REQUIRED");
      return null;
    }
    return {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      "X-Correlation-ID": this.nextCorrelationId(),
    };
  }

  async pullOnce(): Promise<{
    status: "OK" | "PARTIAL_PULL" | "REAUTH_REQUIRED" | "UPGRADE_REQUIRED" | "OFFLINE";
    pulledChangeCount: number;
    controlEventCount: number;
    resyncedFromSnapshot: boolean;
    hasMore: boolean;
  }> {
    const headers = await this.buildAuthHeaders();
    if (!headers) {
      return {
        status: "REAUTH_REQUIRED",
        pulledChangeCount: 0,
        controlEventCount: 0,
        resyncedFromSnapshot: false,
        hasMore: false,
      };
    }

    let pulledChangeCount = 0;
    let controlEventCount = 0;
    let resyncedFromSnapshot = false;
    let hasMore = false;
    let fetchedPages = 0;

    while (fetchedPages < this.maxPullPages) {
      const cursor = await this.options.store.getCursor();
      const controlCursor = await this.options.store.getControlCursor();
      const url =
        `${this.baseUrl}/_spike/sync/changes?cursor=${encodeURIComponent(cursor)}` +
        `&control_cursor=${encodeURIComponent(controlCursor)}` +
        `&limit=50&protocol_version=${this.protocolVersion}`;

      let response: Response;
      try {
        response = await this.fetchImpl(url, {
          method: "GET",
          headers: { ...headers, "X-Correlation-ID": this.nextCorrelationId() },
        });
      } catch {
        return {
          status: "OFFLINE",
          pulledChangeCount,
          controlEventCount,
          resyncedFromSnapshot,
          hasMore,
        };
      }

      if (response.status === 401) {
        await this.options.store.setMeta("auth_state", "REAUTH_REQUIRED");
        return {
          status: "REAUTH_REQUIRED",
          pulledChangeCount,
          controlEventCount,
          resyncedFromSnapshot,
          hasMore,
        };
      }
      if (response.status === 426) {
        await this.options.store.setMeta("protocol_state", "UPGRADE_REQUIRED");
        return {
          status: "UPGRADE_REQUIRED",
          pulledChangeCount,
          controlEventCount,
          resyncedFromSnapshot,
          hasMore,
        };
      }
      if (response.status === 410) {
        if (resyncedFromSnapshot) {
          throw new Error("Server returned repeated 410 SYNC_CURSOR_EXPIRED after snapshot resync.");
        }
        const problem = (await response.json()) as ProblemJson;
        if (problem.entitlement_events && problem.entitlement_events.length > 0) {
          await this.options.store.applyEntitlementControlEvents(
            problem.entitlement_events,
            problem.next_control_cursor ?? controlCursor
          );
          controlEventCount += problem.entitlement_events.length;
        }
        const snapStatus = await this.resyncFromSnapshot(headers);
        if (snapStatus !== "OK") {
          return {
            status: snapStatus,
            pulledChangeCount,
            controlEventCount,
            resyncedFromSnapshot,
            hasMore,
          };
        }
        resyncedFromSnapshot = true;
        // Continue loop to perform incremental catch-up from snapshot_cursor without spending a page.
        continue;
      }
      if (!response.ok) {
        throw new Error(`Sync pull failed with HTTP ${response.status}`);
      }

      const body = (await response.json()) as PullChangesDto;
      if (body.has_more && compareCursor(body.next_cursor, cursor) <= 0) {
        throw new Error("Sync pull reported has_more=true without advancing cursor.");
      }
      await this.options.store.applyPullBatch({
        entitlementEvents: body.entitlement_events,
        nextControlCursor: body.next_control_cursor,
        changes: body.changes,
        nextCursor: body.next_cursor,
      });
      await this.options.store.setMeta("auth_state", "AUTHENTICATED");
      controlEventCount += body.entitlement_events.length;
      pulledChangeCount += body.changes.length;
      fetchedPages += 1;
      hasMore = body.has_more;
      if (!hasMore) {
        break;
      }
    }

    return {
      status: hasMore ? "PARTIAL_PULL" : "OK",
      pulledChangeCount,
      controlEventCount,
      resyncedFromSnapshot,
      hasMore,
    };
  }

  private async resyncFromSnapshot(
    headers: Record<string, string>
  ): Promise<"OK" | "REAUTH_REQUIRED" | "UPGRADE_REQUIRED" | "OFFLINE"> {
    const url = `${this.baseUrl}/_spike/sync/snapshot?protocol_version=${this.protocolVersion}`;
    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        method: "GET",
        headers: { ...headers, "X-Correlation-ID": this.nextCorrelationId() },
      });
    } catch {
      return "OFFLINE";
    }
    if (response.status === 401) {
      await this.options.store.setMeta("auth_state", "REAUTH_REQUIRED");
      return "REAUTH_REQUIRED";
    }
    if (response.status === 426) {
      await this.options.store.setMeta("protocol_state", "UPGRADE_REQUIRED");
      return "UPGRADE_REQUIRED";
    }
    if (!response.ok) {
      throw new Error(`Sync snapshot fetch failed with HTTP ${response.status}`);
    }
    const snapshot = (await response.json()) as SnapshotResponseDto;
    await this.options.store.applySnapshotResync(snapshot);
    return "OK";
  }

  async pushPending(): Promise<{
    status: "OK" | "RETRY_LATER" | "REAUTH_REQUIRED" | "UPGRADE_REQUIRED" | "OFFLINE";
    pushedCount: number;
    replayedCount: number;
    conflictCount: number;
    expiredOpCount: number;
    retryAfterSeconds?: number;
  }> {
    const headers = await this.buildAuthHeaders();
    if (!headers) {
      return {
        status: "REAUTH_REQUIRED",
        pushedCount: 0,
        replayedCount: 0,
        conflictCount: 0,
        expiredOpCount: 0,
      };
    }

    let pushedCount = 0;
    let replayedCount = 0;
    let conflictCount = 0;
    let expiredOpCount = 0;

    for (let step = 0; step < 100; step += 1) {
      const nextOp = await this.options.store.getNextUploadableOperation();
      if (!nextOp) {
        break;
      }

      const payload = JSON.parse(nextOp.payloadJson) as Record<string, unknown>;
      let response: Response;
      try {
        response = await this.fetchImpl(`${this.baseUrl}/_spike/sync/commands`, {
          method: "POST",
          headers: { ...headers, "X-Correlation-ID": this.nextCorrelationId() },
          body: JSON.stringify({
            operation_id: nextOp.operationId,
            device_id: this.options.deviceId,
            sync_protocol_version: this.protocolVersion,
            command_type: nextOp.commandType,
            entity_id: nextOp.entityId,
            base_version: nextOp.baseVersion,
            client_created_at: nextOp.clientCreatedAt,
            payload,
          }),
        });
      } catch {
        await this.options.store.incrementRetryCount(nextOp.operationId);
        return {
          status: "OFFLINE",
          pushedCount,
          replayedCount,
          conflictCount,
          expiredOpCount,
        };
      }

      if (response.status === 401) {
        await this.options.store.setMeta("auth_state", "REAUTH_REQUIRED");
        return {
          status: "REAUTH_REQUIRED",
          pushedCount,
          replayedCount,
          conflictCount,
          expiredOpCount,
        };
      }
      if (response.status === 426) {
        await this.options.store.setMeta("protocol_state", "UPGRADE_REQUIRED");
        return {
          status: "UPGRADE_REQUIRED",
          pushedCount,
          replayedCount,
          conflictCount,
          expiredOpCount,
        };
      }
      if (response.status === 403) {
        // Access was revoked or denied on server; pull entitlement control stream first to lock &
        // purge revoked scopes, and fail-terminal if the operation was not removed by revocation.
        await this.pullOnce();
        const remaining = await this.options.store.listAllPendingOperations();
        const stillPresent = remaining.find((item) => item.operationId === nextOp.operationId);
        if (stillPresent && stillPresent.status === "PENDING") {
          await this.options.store.markOperationFailedTerminal({
            operationId: nextOp.operationId,
            errorCode: "FORBIDDEN",
            errorDetail: "Server denied permission to apply this operation.",
          });
        }
        continue;
      }
      if (response.status === 409) {
        const problem = (await response.json()) as ProblemJson;
        switch (problem.code) {
          case "IDEMPOTENCY_IN_PROGRESS": {
            // Temporary contention: keep operation PENDING and stop this push cycle so caller
            // respects Retry-After rather than turning contention into a permanent conflict.
            const retryAfterSeconds = parseRetryAfterSeconds(
              response.headers.get("retry-after"),
              this.nowIso()
            );
            await this.options.store.incrementRetryCount(nextOp.operationId);
            return {
              status: "RETRY_LATER",
              retryAfterSeconds,
              pushedCount,
              replayedCount,
              conflictCount,
              expiredOpCount,
            };
          }
          case "SYNC_OPERATION_EXPIRED": {
            await this.options.store.markOperationFailedTerminal({
              operationId: nextOp.operationId,
              errorCode: "SYNC_OPERATION_EXPIRED",
              errorDetail: problem.detail ?? "Operation exceeded 120-day offline age limit.",
            });
            expiredOpCount += 1;
            continue;
          }
          case "VERSION_CONFLICT":
          case "REPREVIEW_REQUIRED": {
            await this.options.store.recordConflict({
              operationId: nextOp.operationId,
              serverVersion: problem.server_version ?? null,
              serverSnapshot: problem.server_snapshot ?? null,
              detail: problem.detail ?? "Version conflict with current server state.",
              recordedAtIso: this.nowIso(),
            });
            conflictCount += 1;
            continue;
          }
          case "IDEMPOTENCY_MISMATCH": {
            await this.options.store.markOperationFailedTerminal({
              operationId: nextOp.operationId,
              errorCode: "IDEMPOTENCY_MISMATCH",
              errorDetail:
                problem.detail ??
                "Operation ID was already committed with a different payload or version.",
            });
            continue;
          }
          default: {
            await this.options.store.markOperationFailedTerminal({
              operationId: nextOp.operationId,
              errorCode: problem.code ?? "HTTP_409",
              errorDetail: problem.detail ?? "Server rejected command with HTTP 409.",
            });
            continue;
          }
        }
      }
      if (!response.ok) {
        throw new Error(`Sync command push failed with HTTP ${response.status}`);
      }

      const ack = (await response.json()) as CommandAckDto;
      await this.options.store.applyCommandAck({
        operationId: ack.operation_id,
        serverTrip: ack.server_trip,
      });
      await this.options.store.setMeta("auth_state", "AUTHENTICATED");
      pushedCount += 1;
      if (ack.replayed) {
        replayedCount += 1;
      }
    }

    return {
      status: "OK",
      pushedCount,
      replayedCount,
      conflictCount,
      expiredOpCount,
    };
  }

  /**
   * Full sync cycle: pull control stream + server changes first (so revocation locks & purges
   * immediately and resolves pull-before-ACK), push pending queue, then pull convergence.
   */
  async syncOnce(): Promise<SyncCycleOutcome> {
    const firstPull = await this.pullOnce();
    if (firstPull.status !== "OK") {
      return {
        status: firstPull.status,
        pushedCount: 0,
        replayedCount: 0,
        conflictCount: 0,
        expiredOpCount: 0,
        pulledChangeCount: firstPull.pulledChangeCount,
        controlEventCount: firstPull.controlEventCount,
        resyncedFromSnapshot: firstPull.resyncedFromSnapshot,
        hasMore: firstPull.hasMore,
      };
    }

    const push = await this.pushPending();
    if (push.status !== "OK") {
      return {
        status: push.status,
        pushedCount: push.pushedCount,
        replayedCount: push.replayedCount,
        conflictCount: push.conflictCount,
        expiredOpCount: push.expiredOpCount,
        pulledChangeCount: firstPull.pulledChangeCount,
        controlEventCount: firstPull.controlEventCount,
        resyncedFromSnapshot: firstPull.resyncedFromSnapshot,
        hasMore: false,
        retryAfterSeconds: push.retryAfterSeconds,
      };
    }

    const secondPull = await this.pullOnce();
    return {
      status: secondPull.status,
      pushedCount: push.pushedCount,
      replayedCount: push.replayedCount,
      conflictCount: push.conflictCount,
      expiredOpCount: push.expiredOpCount,
      pulledChangeCount: firstPull.pulledChangeCount + secondPull.pulledChangeCount,
      controlEventCount: firstPull.controlEventCount + secondPull.controlEventCount,
      resyncedFromSnapshot: firstPull.resyncedFromSnapshot || secondPull.resyncedFromSnapshot,
      hasMore: secondPull.hasMore,
    };
  }
}
