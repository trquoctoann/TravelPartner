import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { createTravelPartnerApiClient } from "@/platform/api/client";
import type {
  BootstrapAccountResponseDto,
  SyncChangesResponseDto,
  SyncCommandResponseDto,
  SyncSnapshotResponseDto,
  TripResponseDto,
} from "@/platform/api/errors";
import { SupabaseAuthClient } from "@/platform/auth/authClient";
import {
  type AccountWipeReason,
  AuthSessionManager,
  decodeJwtExpEpochSec,
  type LockedSessionResolution,
} from "@/platform/auth/sessionManager";
import { ControllableConnectivityMonitor } from "@/platform/network/connectivity";
import type {
  AeadCipherPort,
  ExpoFileInfo,
  ExpoFileSystemPort,
  SecureStoreModulePort,
} from "@/platform/security/contracts";
import { EncryptedAccountVault } from "@/platform/security/encryptedVault";
import { ExpoSecureStoreKeyVault } from "@/platform/security/keyVault";
import {
  getAuthLockMarkerUri,
  readAuthLockMarkerFailClosed,
  readPendingCredentialCleanupFailClosed,
  runFailClosedBootstrap,
} from "@/platform/security/startupBootstrap";
import { SecureTokenStore, type SessionTokenStore } from "@/platform/security/tokenStore";
import {
  computeSnapshotChecksum,
  SyncChecksumError,
  tripScopeId,
  ZERO_CURSOR,
} from "@/platform/sync/cursor";
import {
  type AppStatePort,
  SyncCoordinator,
  type SyncCycleResult,
} from "@/platform/sync/syncCoordinator";
import { SyncStore } from "@/platform/sync/syncStore";

import { RealSqliteBridgeAdapter } from "./helpers/realSqliteAdapter";

async function waitUntil(predicate: () => boolean, timeoutMs = 2000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!predicate()) {
    if (Date.now() > deadline) {
      throw new Error(`Timed out after ${timeoutMs}ms waiting for condition.`);
    }
    await new Promise((r) => setTimeout(r, 10));
  }
}

async function readFetchCall(
  input: RequestInfo | URL,
  init?: RequestInit
): Promise<{
  readonly url: URL;
  readonly headers: Headers;
  readonly bodyText: string;
}> {
  const url = new URL(input instanceof Request ? input.url : String(input));
  const headers = new Headers(input instanceof Request ? input.headers : undefined);
  if (init?.headers) {
    new Headers(init.headers).forEach((v: string, k: string) => headers.set(k, v));
  }
  const bodyText =
    init?.body !== undefined && init.body !== null
      ? String(init.body)
      : input instanceof Request
        ? await input.clone().text()
        : "";
  return { url, headers, bodyText };
}

function makeJwtWithExp(expEpochSec: number, sub = "sub-alpha", sid = "sid-device-2"): string {
  const header = Buffer.from(JSON.stringify({ alg: "ES256", typ: "JWT" })).toString("base64url");
  const payload = Buffer.from(
    JSON.stringify({
      iss: "https://proj.supabase.co/auth/v1",
      aud: "authenticated",
      role: "authenticated",
      sub,
      session_id: sid,
      iat: expEpochSec - 3600,
      exp: expEpochSec,
    })
  ).toString("base64url");
  return `${header}.${payload}.sig-placeholder`;
}

function jsonResponse(
  status: number,
  body: unknown,
  headers: Record<string, string> = {}
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": status >= 400 ? "application/problem+json" : "application/json",
      ...headers,
    },
  });
}

function problemBody(
  status: number,
  code: string,
  detail: string,
  extensions: Record<string, unknown> = {}
): Record<string, unknown> {
  return {
    type: `https://api.travelpartner.app/problems/${code.toLowerCase()}`,
    title: code,
    status,
    detail,
    instance: `/api/v1/sync#${code}`,
    code,
    request_id: `req-${code.toLowerCase()}`,
    ...extensions,
  };
}

function makeTripDto(overrides: Partial<TripResponseDto> = {}): TripResponseDto {
  const id = overrides.id ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    scope_id: overrides.scope_id ?? tripScopeId(id),
    mode: "SOLO",
    status: "EXPLORING",
    title: "Osaka Food Tour",
    destination_summary: "Osaka, Japan",
    notes: "Takoyaki & street markets",
    base_currency: "JPY",
    currency_registry_version: "iso4217-subset/v1",
    expected_travelers: 1,
    start_timezone: "Asia/Tokyo",
    end_timezone: "Asia/Tokyo",
    start_at_utc: "2026-12-10T00:00:00Z",
    end_at_utc: "2026-12-15T00:00:00Z",
    version: 1,
    deleted_at: null,
    created_at: "2026-12-04T09:00:00Z",
    updated_at: "2026-12-04T09:00:00Z",
    ...overrides,
  };
}

function makeBootstrapDto(
  overrides: Partial<BootstrapAccountResponseDto> = {}
): BootstrapAccountResponseDto {
  return {
    account_id: "acct-alpha-001",
    display_name: "Traveler Alpha",
    preferred_locale: "en",
    preferred_currency: "USD",
    home_timezone: "Asia/Ho_Chi_Minh",
    status: "ACTIVE",
    session_epoch: 1,
    current_session_id: "sess-internal-1",
    version: 1,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-04T09:00:00Z",
    created: false,
    ...overrides,
  };
}

class FakeSecureStore implements SecureStoreModulePort {
  readonly WHEN_UNLOCKED_THIS_DEVICE_ONLY = 6;
  readonly entries = new Map<string, string>();
  failOnDeleteKey: string | null = null;

  async isAvailableAsync(): Promise<boolean> {
    return true;
  }

  async getItemAsync(key: string): Promise<string | null> {
    return this.entries.get(key) ?? null;
  }

  async setItemAsync(key: string, value: string): Promise<void> {
    this.entries.set(key, value);
  }

  async deleteItemAsync(key: string): Promise<void> {
    if (this.failOnDeleteKey === key) {
      throw new Error(`Simulated SecureStore crash/failure deleting ${key}`);
    }
    this.entries.delete(key);
  }
}

class InMemoryFileSystem implements ExpoFileSystemPort {
  readonly documentDirectory = "file:///app-docs/";
  readonly files = new Map<string, string>();
  readonly dirs = new Set<string>(["file:///app-docs"]);
  readonly ops: string[] = [];

  private norm(uri: string): string {
    return uri.replace(/\/+$/, "");
  }

  async getInfoAsync(fileUri: string): Promise<ExpoFileInfo> {
    const key = this.norm(fileUri);
    if (this.files.has(key)) {
      return { exists: true, isDirectory: false };
    }
    if (this.dirs.has(key)) {
      return { exists: true, isDirectory: true };
    }
    return { exists: false, isDirectory: false };
  }

  async makeDirectoryAsync(fileUri: string): Promise<void> {
    const key = this.norm(fileUri);
    const schemeEnd = key.indexOf("://");
    const prefix = schemeEnd >= 0 ? key.slice(0, schemeEnd + 3) : "";
    const rest = schemeEnd >= 0 ? key.slice(schemeEnd + 3) : key;
    const parts = rest.split("/").filter(Boolean);
    let current = prefix;
    for (const part of parts) {
      current = current.endsWith("://") ? `${current}/${part}` : `${current}/${part}`;
      this.dirs.add(current);
    }
    this.dirs.add(key);
  }

  async readAsStringAsync(fileUri: string): Promise<string> {
    const key = this.norm(fileUri);
    const val = this.files.get(key);
    if (val === undefined) {
      throw new Error(`File not found: ${key}`);
    }
    return val;
  }

  async writeAsStringAsync(fileUri: string, contents: string): Promise<void> {
    const key = this.norm(fileUri);
    this.ops.push(`write:${key}`);
    this.files.set(key, contents);
  }

  async moveAsync(options: { from: string; to: string }): Promise<void> {
    const from = this.norm(options.from);
    const to = this.norm(options.to);
    const val = this.files.get(from);
    if (val === undefined) {
      throw new Error(`Source file not found: ${from}`);
    }
    this.ops.push(`move:${from}->${to}`);
    this.files.set(to, val);
    this.files.delete(from);
  }

  async deleteAsync(fileUri: string, options?: { idempotent?: boolean }): Promise<void> {
    const key = this.norm(fileUri);
    this.ops.push(`delete:${key}`);
    const existed = this.files.delete(key) || this.dirs.delete(key);
    for (const fileKey of [...this.files.keys()]) {
      if (fileKey.startsWith(`${key}/`)) {
        this.files.delete(fileKey);
      }
    }
    for (const dirKey of [...this.dirs.values()]) {
      if (dirKey.startsWith(`${key}/`)) {
        this.dirs.delete(dirKey);
      }
    }
    if (!existed && !options?.idempotent) {
      throw new Error(`Delete target missing: ${key}`);
    }
  }

  async readDirectoryAsync(fileUri: string): Promise<string[]> {
    const prefix = `${this.norm(fileUri)}/`;
    const names = new Set<string>();
    for (const key of this.files.keys()) {
      if (key.startsWith(prefix)) {
        const rest = key.slice(prefix.length);
        const seg = rest.split("/")[0];
        if (seg) {
          names.add(seg);
        }
      }
    }
    return [...names].sort();
  }
}

class NodeAesGcmCipher implements AeadCipherPort {
  async randomBytes(length: number): Promise<Uint8Array> {
    return new Uint8Array(crypto.randomBytes(length));
  }

  sha256Hex(data: Uint8Array | string): string {
    return crypto.createHash("sha256").update(data).digest("hex");
  }

  async encryptAes256Gcm(
    key: Uint8Array,
    plaintext: Uint8Array,
    aad: string
  ): Promise<Uint8Array> {
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv("aes-256-gcm", Buffer.from(key), iv);
    cipher.setAAD(Buffer.from(aad, "utf8"));
    const ct = Buffer.concat([cipher.update(Buffer.from(plaintext)), cipher.final()]);
    const tag = cipher.getAuthTag();
    return new Uint8Array(Buffer.concat([iv, ct, tag]));
  }

  async decryptAes256Gcm(
    key: Uint8Array,
    envelope: Uint8Array,
    aad: string
  ): Promise<Uint8Array> {
    const buf = Buffer.from(envelope);
    const iv = buf.subarray(0, 12);
    const tag = buf.subarray(buf.length - 16);
    const ct = buf.subarray(12, buf.length - 16);
    const decipher = crypto.createDecipheriv("aes-256-gcm", Buffer.from(key), iv);
    decipher.setAAD(Buffer.from(aad, "utf8"));
    decipher.setAuthTag(tag);
    return new Uint8Array(Buffer.concat([decipher.update(ct), decipher.final()]));
  }
}

class ControllableAppState implements AppStatePort {
  private readonly listeners = new Set<(state: string) => void>();

  addEventListener(
    _type: "change",
    listener: (nextState: string) => void
  ): { remove(): void } {
    this.listeners.add(listener);
    return {
      remove: () => {
        this.listeners.delete(listener);
      },
    };
  }

  emit(nextState: string): void {
    for (const listener of this.listeners) {
      listener(nextState);
    }
  }

  get listenerCount(): number {
    return this.listeners.size;
  }
}

interface HarnessOptions {
  readonly accountId?: string;
  readonly sessionEpoch?: number;
  readonly initialNowMs?: number;
  readonly apiFetch: typeof fetch;
  readonly authFetch?: typeof fetch;
  readonly maxPullPages?: number;
  readonly pullPageLimit?: number;
  readonly protocolVersion?: number;
  readonly onScopeRevokedHook?: (scopeId: string) => Promise<void> | void;
}

async function createB4Harness(opts: HarnessOptions) {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b4-coord-"));
  const dbPath = path.join(tmpDir, "account.db");
  const accountId = opts.accountId ?? "acct-alpha-001";
  let nowMs = opts.initialNowMs ?? Date.parse("2026-12-04T12:00:00Z");
  let offline = false;
  let dbClosed = false;

  const secureStore = new FakeSecureStore();
  const fileSystem = new InMemoryFileSystem();
  const cipher = new NodeAesGcmCipher();
  const keyVault = new ExpoSecureStoreKeyVault(secureStore);
  const tokenStore = new SecureTokenStore(secureStore);
  const vault = new EncryptedAccountVault(fileSystem, accountId, keyVault, cipher);
  await vault.unlock();
  await vault.getOrCreateSqlCipherKeyHex();

  let db = await RealSqliteBridgeAdapter.open(dbPath);
  let store = new SyncStore(db);
  await store.initialize();
  await store.saveAccountProfile(
    makeBootstrapDto({ account_id: accountId, session_epoch: opts.sessionEpoch ?? 1 })
  );

  // Seed a fresh non-expiring access token + refresh token by default
  const initialExp = Math.floor(nowMs / 1000) + 3600;
  await tokenStore.setAccessToken(makeJwtWithExp(initialExp));
  await tokenStore.setRefreshToken("rt-initial-1");
  await tokenStore.setActiveAccountId(accountId);
  await tokenStore.setDeviceId("device-alpha-2");

  const apiClient = createTravelPartnerApiClient({
    baseUrl: "https://api.travelpartner.test",
    tokenStore,
    fetchImpl: opts.apiFetch,
  });

  const authClient = new SupabaseAuthClient({
    authBaseUrl: "https://proj.supabase.co/auth/v1",
    publishableKey: "sb_publishable_b4_test_key",
    redirectUrl: "travelpartner://auth/callback",
    environment: "production",
    fetchImpl:
      opts.authFetch ??
      (jest.fn(async () =>
        jsonResponse(500, { error: "unexpected_auth_call" })
      ) as unknown as typeof fetch),
    nowEpochSec: () => Math.floor(nowMs / 1000),
  });

  const events: string[] = [];
  const lockCalls: (string | null)[] = [];
  const wipeCalls: { targetAccountId: string; reason: AccountWipeReason }[] = [];
  const readyCalls: { accountId: string; outcome: string }[] = [];

  const closeDbOnce = async () => {
    if (!dbClosed) {
      dbClosed = true;
      await db.closeAsync();
      events.push("db:closed");
    }
  };

  const authSessionManager = new AuthSessionManager({
    authClient,
    apiClient,
    tokenStore,
    fileSystem,
    isOffline: () => offline,
    nowMs: () => nowMs,
    generateNonceHex: () => "a1b2c3d4e5f6",
    getKnownAccountContext: async () => {
      if (dbClosed) {
        return null;
      }
      const prof = await store.getAccountProfile();
      return prof ? { accountId: prof.accountId, sessionEpoch: prof.sessionEpoch } : null;
    },
    onLockProtectedData: async (marker) => {
      lockCalls.push(marker?.account_id ?? null);
      vault.lock();
      await closeDbOnce();
      events.push("lock:protected_data");
    },
    onWipeAccountData: async (targetAccountId, reason) => {
      wipeCalls.push({ targetAccountId, reason });
      events.push(`wipe:start:${targetAccountId}:${reason}`);
      const targetVault =
        targetAccountId === accountId
          ? vault
          : new EncryptedAccountVault(fileSystem, targetAccountId, keyVault, cipher);
      await targetVault.wipeAccount(reason, {
        onCloseDb: async () => {
          if (targetAccountId === accountId) {
            await closeDbOnce();
          }
        },
      });
      events.push(`wipe:done:${targetAccountId}:${reason}`);
    },
    onAfterWipeCleared: async (reason) => {
      events.push(`wipe:cleared:${reason}`);
    },
    onAccountSessionReady: async ({ bootstrap, outcome }) => {
      readyCalls.push({ accountId: bootstrap.account_id, outcome });
      if (dbClosed) {
        if (outcome === "WIPED_EPOCH_ADVANCED" || outcome === "ACCOUNT_SWITCHED_AND_WIPED" || outcome === "WIPED_AND_REINITIALIZED") {
          // Reinitialize fresh DB after wipe
          if (fs.existsSync(dbPath)) {
            fs.rmSync(dbPath, { force: true });
          }
        }
        db = await RealSqliteBridgeAdapter.open(dbPath);
        dbClosed = false;
        store = new SyncStore(db);
        await store.initialize();
      }
      await store.saveAccountProfile(bootstrap);
      events.push(`ready:${bootstrap.account_id}:${outcome}`);
    },
  });

  const coordinator = new SyncCoordinator({
    apiClient,
    authSessionManager,
    store,
    deviceId: async () => (await tokenStore.getDeviceId()) ?? "device-alpha-2",
    protocolVersion: opts.protocolVersion ?? 1,
    maxPullPages: opts.maxPullPages,
    pullPageLimit: opts.pullPageLimit,
    nowMs: () => nowMs,
    jitterRandom: () => 0.5, // Deterministic midpoint (multiplier = 1.0)
    isOffline: () => offline,
    onScopeRevoked: async (scopeId) => {
      events.push(`scope:wipe_dek:${scopeId}`);
      await opts.onScopeRevokedHook?.(scopeId);
      if (vault.isUnlocked()) {
        await vault.wipeScope(scopeId);
      }
    },
  });

  return {
    tmpDir,
    dbPath,
    accountId,
    secureStore,
    fileSystem,
    cipher,
    keyVault,
    tokenStore,
    vault,
    getDb: () => db,
    getStore: () => store,
    isDbClosed: () => dbClosed,
    apiClient,
    authClient,
    authSessionManager,
    coordinator,
    events,
    lockCalls,
    wipeCalls,
    readyCalls,
    setNowMs: (ms: number) => {
      nowMs = ms;
    },
    advanceMs: (deltaMs: number) => {
      nowMs += deltaMs;
    },
    setOffline: (next: boolean) => {
      offline = next;
    },
    cleanup: async () => {
      if (!dbClosed) {
        dbClosed = true;
        await db.closeAsync();
      }
      fs.rmSync(tmpDir, { recursive: true, force: true });
    },
  };
}

describe("R1.0-B4 SyncCoordinator & AuthSessionManager integration/fault suite", () => {
  it("coalesces single-flight syncOnce and pauses push on PARTIAL_PULL until pull drains", async () => {
    const tripServer = "11111111-1111-4111-8111-111111111111";
    const tripLocal = "22222222-2222-4222-8222-222222222222";
    let pullCalls = 0;
    let pushCalls = 0;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/sync/changes") {
        pullCalls += 1;
        // Small async delay to exercise concurrent single-flight coalescing
        await new Promise((r) => setTimeout(r, 15));
        const cursor = url.searchParams.get("cursor") ?? ZERO_CURSOR;
        if (cursor === ZERO_CURSOR) {
          const body: SyncChangesResponseDto = {
            protocol_version: 1,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [
              {
                change_seq: 1,
                cursor: "10:1",
                scope_id: tripScopeId(tripServer),
                entity_type: "trip",
                entity_id: tripServer,
                change_type: "UPSERT",
                entity_version: 1,
                origin_operation_id: "srv-op-1",
                payload: makeTripDto({ id: tripServer, title: "Server Page 1", version: 1 }),
                occurred_at: "2026-12-04T11:00:00Z",
              },
            ],
            next_cursor: "10:1",
            has_more: true, // Page budget (maxPullPages=1) will pause push!
            server_time: "2026-12-04T12:00:00Z",
          };
          return jsonResponse(200, body);
        }
        const body: SyncChangesResponseDto = {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: "10:2",
          has_more: false,
          server_time: "2026-12-04T12:00:01Z",
        };
        return jsonResponse(200, body);
      }

      if (url.pathname === "/api/v1/sync/commands") {
        pushCalls += 1;
        const req = JSON.parse(bodyText) as {
          operation_id: string;
          entity_id: string;
          payload: { title: string; destination_summary: string };
        };
        const ack: SyncCommandResponseDto = {
          operation_id: req.operation_id,
          replayed: false,
          entity_id: req.entity_id,
          scope_id: tripScopeId(req.entity_id),
          version: 1,
          change_seq: 3,
          server_trip: makeTripDto({
            id: req.entity_id,
            title: req.payload.title,
            destination_summary: req.payload.destination_summary,
            version: 1,
          }),
          applied_at: "2026-12-04T12:00:02Z",
        };
        return jsonResponse(201, ack);
      }

      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB4Harness({ apiFetch, maxPullPages: 1, pullPageLimit: 1 });
    try {
      await h.getStore().queueCreateTrip({
        operationId: "op-local-1",
        tripId: tripLocal,
        title: "Offline Local Trip",
        destinationSummary: "Nha Trang",
        clientCreatedAtIso: "2026-12-04T11:50:00Z",
      });

      // Fire 2 concurrent syncOnce calls -> must coalesce into a single PARTIAL_PULL with 0 pushes!
      const [resA, resB] = await Promise.all([
        h.coordinator.syncOnce(),
        h.coordinator.syncOnce(),
      ]);

      expect(resA).toEqual(resB);
      expect(resA.status).toBe("PARTIAL_PULL");
      expect(resA.hasMore).toBe(true);
      expect(resA.pulledChanges).toBe(1);
      expect(resA.pushedCount).toBe(0);
      expect(pullCalls).toBe(1);
      expect(pushCalls).toBe(0); // Push paused cleanly during PARTIAL_PULL!

      // Second syncOnce drains remaining pull, pushes local create, and runs final catch-up pull
      const res2 = await h.coordinator.syncOnce();
      expect(res2.status).toBe("OK");
      expect(res2.pushedCount).toBe(1);
      expect(pushCalls).toBe(1);
      expect((await h.getStore().getVisibleTrip(tripLocal))?.syncBadge).toBe("Synced");
      expect((await h.getStore().getVisibleTrip(tripServer))?.syncBadge).toBe("Synced");
    } finally {
      await h.cleanup();
    }
  });

  it("handles 409 dispositions, 426 upgrade, exponential backoff, connectivity reset, and foreground triggers", async () => {
    const tripInProgress = "11111111-1111-4111-8111-111111111111";
    const tripConflict = "22222222-2222-4222-8222-222222222222";
    const tripExpired = "33333333-3333-4333-8333-333333333333";
    const tripOk = "44444444-4444-4444-8444-444444444444";

    let inProgressAttempts = 0;
    let simulate503 = false;
    let simulate426 = false;
    const seenOpIds: string[] = [];

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      if (simulate426) {
        return jsonResponse(
          426,
          problemBody(426, "SYNC_PROTOCOL_UNSUPPORTED", "Upgrade client to protocol v2.", {
            supported_versions: [2],
          })
        );
      }
      if (simulate503) {
        return jsonResponse(
          503,
          problemBody(503, "DEPENDENCY_UNAVAILABLE", "Database momentarily unavailable.")
        );
      }
      if (url.pathname === "/api/v1/sync/changes") {
        const body: SyncChangesResponseDto = {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: ZERO_CURSOR,
          has_more: false,
          server_time: "2026-12-04T12:00:00Z",
        };
        return jsonResponse(200, body);
      }
      if (url.pathname === "/api/v1/sync/commands") {
        const req = JSON.parse(bodyText) as {
          operation_id: string;
          entity_id: string;
        };
        seenOpIds.push(req.operation_id);

        if (req.operation_id === "op-in-progress") {
          inProgressAttempts += 1;
          if (inProgressAttempts === 1) {
            return jsonResponse(
              409,
              problemBody(409, "IDEMPOTENCY_IN_PROGRESS", "Command currently executing."),
              { "Retry-After": "3" }
            );
          }
          return jsonResponse(200, {
            operation_id: req.operation_id,
            replayed: true,
            entity_id: req.entity_id,
            scope_id: tripScopeId(req.entity_id),
            version: 1,
            change_seq: 1,
            server_trip: makeTripDto({ id: req.entity_id, title: "Retried OK", version: 1 }),
            applied_at: "2026-12-04T12:00:05Z",
          } satisfies SyncCommandResponseDto);
        }

        if (req.operation_id === "op-conflict") {
          return jsonResponse(
            409,
            problemBody(409, "VERSION_CONFLICT", "Expected version 1, server is 2.", {
              server_version: 2,
              server_snapshot: makeTripDto({
                id: tripConflict,
                title: "Server Conflict Title",
                version: 2,
              }),
            })
          );
        }

        if (req.operation_id === "op-expired-120d") {
          return jsonResponse(
            409,
            problemBody(409, "SYNC_OPERATION_EXPIRED", "Exceeded 120-day cutoff.", {
              max_offline_days: 120,
            })
          );
        }

        return jsonResponse(201, {
          operation_id: req.operation_id,
          replayed: false,
          entity_id: req.entity_id,
          scope_id: tripScopeId(req.entity_id),
          version: 1,
          change_seq: 2,
          server_trip: makeTripDto({ id: req.entity_id, title: "Independent OK", version: 1 }),
          applied_at: "2026-12-04T12:00:06Z",
        } satisfies SyncCommandResponseDto);
      }

      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB4Harness({ apiFetch });
    try {
      const store = h.getStore();
      await store.applyCommandAck({
        operationId: "seed-conflict",
        serverTrip: makeTripDto({ id: tripConflict, version: 1 }),
      });
      await store.queueCreateTrip({
        operationId: "op-in-progress",
        tripId: tripInProgress,
        title: "In Progress Trip",
        destinationSummary: "Hanoi",
        clientCreatedAtIso: "2026-12-04T11:55:00Z",
      });
      await store.queueUpdateTrip({
        operationId: "op-conflict",
        tripId: tripConflict,
        patch: { title: "Local Stale Edit" },
        clientCreatedAtIso: "2026-12-04T11:56:00Z",
      });
      await store.queueCreateTrip({
        operationId: "op-expired-120d",
        tripId: tripExpired,
        title: "Very Old Draft",
        destinationSummary: "Hue",
        clientCreatedAtIso: "2026-06-01T00:00:00Z",
      });
      await store.queueCreateTrip({
        operationId: "op-ok",
        tripId: tripOk,
        title: "Independent OK",
        destinationSummary: "Da Nang",
        clientCreatedAtIso: "2026-12-04T11:57:00Z",
      });

      // 1. 409 IDEMPOTENCY_IN_PROGRESS respects Retry-After=3 and keeps op PENDING
      const r1 = await h.coordinator.syncOnce();
      expect(r1.status).toBe("RETRY_LATER");
      expect(r1.retryAfterSeconds).toBe(3);
      expect((await store.getPendingOperation("op-in-progress"))?.retryCount).toBe(1);
      expect(await store.listConflicts()).toHaveLength(0);

      // Immediate non-forced retry respects backoff window without hitting network
      const rBlocked = await h.coordinator.syncOnce();
      expect(rBlocked.status).toBe("RETRY_LATER");
      expect(inProgressAttempts).toBe(1);

      // Advance past 3s -> retries exact same operation_id -> replays + handles conflict, expired, and OK!
      h.advanceMs(3_100);
      const r2 = await h.coordinator.syncOnce();
      expect(r2.status).toBe("OK");
      expect(r2.replayedCount).toBe(1);
      expect(r2.pushedCount).toBe(2); // op-in-progress (replayed) + op-ok
      expect(r2.conflictCount).toBe(1);
      expect(r2.terminalFailureCount).toBe(1);
      expect(seenOpIds.filter((id) => id === "op-in-progress")).toHaveLength(2);
      expect((await store.getVisibleTrip(tripConflict))?.syncBadge).toBe("Conflict");
      expect((await store.getVisibleTrip(tripExpired))?.syncBadge).toBe("Sync failed");
      expect((await store.getVisibleTrip(tripOk))?.syncBadge).toBe("Synced");

      // 2. Transient 503 applies bounded exponential backoff (2s -> 4s), then connectivity restore resets immediately
      simulate503 = true;
      const f1 = await h.coordinator.syncOnce();
      expect(f1.status).toBe("OFFLINE");
      expect(f1.retryAfterSeconds).toBe(2);

      h.advanceMs(2_100);
      const f2 = await h.coordinator.syncOnce();
      expect(f2.status).toBe("OFFLINE");
      expect(f2.retryAfterSeconds).toBe(4);
      expect((await store.getBackoffState()).consecutiveFailures).toBe(2);

      // Wire connectivity monitor + AppState foreground triggers
      const conn = new ControllableConnectivityMonitor(true);
      const appState = new ControllableAppState();
      const triggerResults: SyncCycleResult[] = [];
      const binding = h.coordinator.attachSyncTriggers({
        connectivityMonitor: conn,
        appState,
        onCycleComplete: (res) => triggerResults.push(res),
      });

      simulate503 = false;
      // Restoring connectivity fires force=true, resetting active 4s backoff immediately!
      conn.setOffline(false);
      await waitUntil(() => triggerResults.length >= 1);
      expect(triggerResults).toHaveLength(1);
      expect(triggerResults[0]?.status).toBe("OK");
      expect((await store.getBackoffState()).consecutiveFailures).toBe(0);

      // App foreground resume skips while monitor is offline and fires once online
      conn.setOffline(true);
      appState.emit("active");
      await new Promise((r) => setTimeout(r, 30));
      expect(triggerResults).toHaveLength(1);

      conn.setOffline(false);
      await waitUntil(() => triggerResults.length >= 2);
      expect(triggerResults).toHaveLength(2);

      appState.emit("active");
      await waitUntil(() => triggerResults.length >= 3);
      expect(triggerResults).toHaveLength(3);

      binding.detach();
      expect(appState.listenerCount).toBe(0);

      // 3. 426 SYNC_PROTOCOL_UNSUPPORTED sets UPGRADE_REQUIRED and preserves local drafts
      simulate426 = true;
      const r426 = await h.coordinator.syncOnce({ force: true });
      expect(r426.status).toBe("UPGRADE_REQUIRED");
      expect(await store.getProtocolState()).toBe("UPGRADE_REQUIRED");
      expect(await store.getPendingOperation("op-expired-120d")).not.toBeNull();
    } finally {
      await h.cleanup();
    }
  });

  it("enforces cryptographic-erasure-first on 410 SYNC_CURSOR_EXPIRED + snapshot swap and handles 403 revoked vs unrevoked", async () => {
    const revokedTripId = "11111111-1111-4111-8111-111111111111";
    const keptTripId = "22222222-2222-4222-8222-222222222222";
    const offlineNewId = "33333333-3333-4333-8333-333333333333";
    const forbiddenTripId = "44444444-4444-4444-8444-444444444444";

    let returnCorruptChecksumOnce = true;
    let firstPull410 = true;
    let revokedRowsPresentWhenWipingDek: number | null = null;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/sync/changes") {
        if (firstPull410) {
          firstPull410 = false;
          return jsonResponse(
            410,
            problemBody(410, "SYNC_CURSOR_EXPIRED", "Cursor older than retention horizon.", {
              min_retained_cursor: "500:1",
              resync_required: true,
              next_control_cursor: "500:2",
              entitlement_events: [
                {
                  control_seq: 2,
                  control_cursor: "500:2",
                  scope_id: tripScopeId(revokedTripId),
                  scope_version: 2,
                  key_epoch: 2,
                  status: "REVOKED",
                  occurred_at: "2026-12-04T11:59:00Z",
                },
              ],
            })
          );
        }
        return jsonResponse(200, {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: "500:2",
          changes: [],
          next_cursor: "500:10",
          has_more: false,
          server_time: "2026-12-04T12:00:00Z",
        } satisfies SyncChangesResponseDto);
      }

      if (url.pathname === "/api/v1/sync/snapshot") {
        const base = {
          protocol_version: 1,
          snapshot_cursor: "500:10",
          latest_control_cursor: "500:2",
          authorized_scopes: [
            { scope_id: tripScopeId(keptTripId), scope_version: 2, key_epoch: 1 },
          ],
          items: [makeTripDto({ id: keptTripId, title: "Snapshot Kept v2", version: 2 })],
          tombstones: [],
          generated_at: "2026-12-04T12:00:00Z",
        };
        const checksum = returnCorruptChecksumOnce
          ? "f".repeat(64)
          : computeSnapshotChecksum(base);
        returnCorruptChecksumOnce = false;
        return jsonResponse(200, { ...base, checksum_sha256: checksum } satisfies SyncSnapshotResponseDto);
      }

      if (url.pathname === "/api/v1/sync/commands") {
        const req = JSON.parse(bodyText) as { operation_id: string; entity_id: string };
        if (req.entity_id === forbiddenTripId) {
          return jsonResponse(
            403,
            problemBody(403, "FORBIDDEN", "Insufficient scope trips:write.")
          );
        }
        return jsonResponse(201, {
          operation_id: req.operation_id,
          replayed: false,
          entity_id: req.entity_id,
          scope_id: tripScopeId(req.entity_id),
          version: 1,
          change_seq: 11,
          server_trip: makeTripDto({
            id: req.entity_id,
            title: "Preserved Offline Create",
            version: 1,
          }),
          applied_at: "2026-12-04T12:00:05Z",
        } satisfies SyncCommandResponseDto);
      }

      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    let hStoreRef: SyncStore | null = null;
    const h = await createB4Harness({
      apiFetch,
      onScopeRevokedHook: async (scopeId) => {
        if (scopeId === tripScopeId(revokedTripId) && hStoreRef) {
          // Verify SQLite rows STILL exist (scope is locked, not yet purged) when scope DEK is destroyed!
          const raw = await hStoreRef.listRawServerTrips();
          revokedRowsPresentWhenWipingDek = raw.filter((t) => t.scope_id === scopeId).length;
          expect(await hStoreRef.getVisibleTrip(revokedTripId)).toBeNull();
        }
      },
    });
    hStoreRef = h.getStore();

    try {
      const store = h.getStore();
      // Provision encrypted scope DEK & encrypted cache blob for revokedTripId in real vault
      await h.vault.writeEncryptedBlob({
        scopeId: tripScopeId(revokedTripId),
        keyEpoch: 1,
        documentId: "revoked-note",
        content: new Uint8Array([1, 2, 3, 4]),
      });
      await store.applyCommandAck({
        operationId: "seed-revoked",
        serverTrip: makeTripDto({ id: revokedTripId, title: "Will Be Revoked", version: 1 }),
      });
      await store.applyCommandAck({
        operationId: "seed-kept",
        serverTrip: makeTripDto({ id: keptTripId, title: "Old Kept", version: 1 }),
      });
      await store.queueCreateTrip({
        operationId: "op-offline-preserved",
        tripId: offlineNewId,
        title: "Preserved Offline Create",
        destinationSummary: "Sapa",
        clientCreatedAtIso: "2026-12-04T11:50:00Z",
      });

      // 1. First sync hits 410 (processes revoked scope DEK erasure FIRST!) then corrupt snapshot checksum aborts swap
      await expect(h.coordinator.syncOnce()).rejects.toThrow(SyncChecksumError);
      // Scope DEK erasure happened STRICTLY BEFORE SQLite purge!
      expect(revokedRowsPresentWhenWipingDek).toBe(1);
      // Revoked scope SQLite rows were purged & scope DEK destroyed even though snapshot failed
      expect(await store.getVisibleTrip(revokedTripId)).toBeNull();
      expect((await h.keyVault.listKeys()).some((k) => k.includes("dek"))).toBe(false);
      // Kept trip was NOT corrupted by failed snapshot
      expect((await store.getVisibleTrip(keptTripId))?.title).toBe("Old Kept");
      expect(await store.getCursor()).toBe(ZERO_CURSOR);

      // 2. Retry with valid snapshot checksum -> swaps server_trips, preserves & pushes offline create!
      firstPull410 = true;
      const okRes = await h.coordinator.syncOnce();
      expect(okRes.status).toBe("OK");
      expect(okRes.resyncedFromSnapshot).toBe(true);
      expect(okRes.pushedCount).toBe(1);
      expect((await store.getVisibleTrip(keptTripId))?.title).toBe("Snapshot Kept v2");
      expect((await store.getVisibleTrip(offlineNewId))?.syncBadge).toBe("Synced");

      // 3. Unrevoked 403 FORBIDDEN on push triggers pullOnce then marks FAILED_TERMINAL
      await store.queueCreateTrip({
        operationId: "op-403",
        tripId: forbiddenTripId,
        title: "Forbidden Draft",
        destinationSummary: "Locked City",
        clientCreatedAtIso: "2026-12-04T12:01:00Z",
      });
      const r403 = await h.coordinator.syncOnce();
      expect(r403.status).toBe("OK");
      expect(r403.terminalFailureCount).toBe(1);
      expect((await store.getPendingOperation("op-403"))?.status).toBe("FAILED_TERMINAL");
      expect((await store.getVisibleTrip(forbiddenTripId))?.syncBadge).toBe("Sync failed");
    } finally {
      await h.cleanup();
    }
  });

  it("executes single-flight refresh once on concurrent 401 UNAUTHENTICATED and preserves offline drafts on transient failure", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const validFreshJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600, "sub-alpha", "sid-2");
    const staleJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 600, "sub-alpha", "sid-2");
    const expiredJwt = makeJwtWithExp(Math.floor(nowMs / 1000) - 120, "sub-alpha", "sid-2");

    let refreshCalls = 0;
    let authTransientOutage = false;

    const authFetch = jest.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("grant_type=refresh_token")) {
        refreshCalls += 1;
        await new Promise((r) => setTimeout(r, 20));
        if (authTransientOutage) {
          return jsonResponse(503, { error: "service_unavailable", msg: "Auth upstream busy" });
        }
        return jsonResponse(200, {
          access_token: validFreshJwt,
          refresh_token: "rt-rotated-2",
          token_type: "bearer",
          expires_in: 3600,
          expires_at: Math.floor(nowMs / 1000) + 3600,
        });
      }
      throw new Error(`Unexpected auth URL: ${url}`);
    }) as unknown as typeof fetch;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, headers } = await readFetchCall(input, init);
      const authHeader = headers.get("Authorization");
      if (authHeader === `Bearer ${staleJwt}`) {
        return jsonResponse(
          401,
          problemBody(401, "UNAUTHENTICATED", "Access token expired.")
        );
      }
      if (url.pathname === "/api/v1/account") {
        return jsonResponse(200, makeBootstrapDto());
      }
      if (url.pathname === "/api/v1/sync/changes") {
        return jsonResponse(200, {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: ZERO_CURSOR,
          has_more: false,
          server_time: "2026-12-04T12:00:00Z",
        } satisfies SyncChangesResponseDto);
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      expect(decodeJwtExpEpochSec(validFreshJwt)).toBe(Math.floor(nowMs / 1000) + 3600);
      await h.tokenStore.setAccessToken(staleJwt);

      // Two concurrent calls hit 401 UNAUTHENTICATED simultaneously -> refreshSession called ONLY ONCE!
      const [c1, c2] = await Promise.all([
        h.authSessionManager.executeAuthorizedApiCall(() => h.apiClient.getCurrentAccount()),
        h.authSessionManager.executeAuthorizedApiCall(() => h.apiClient.getCurrentAccount()),
      ]);
      expect(c1.ok).toBe(true);
      expect(c2.ok).toBe(true);
      expect(refreshCalls).toBe(1);
      expect(await h.tokenStore.getAccessToken()).toBe(validFreshJwt);
      expect(await h.tokenStore.getRefreshToken()).toBe("rt-rotated-2");

      // Offline / transient IdP outage with expired JWT -> REAUTH_REQUIRED, zero wipe, zero lock marker, drafts readable!
      const draftId = "55555555-5555-4555-8555-555555555555";
      await h.getStore().queueCreateTrip({
        operationId: "op-midflight-draft",
        tripId: draftId,
        title: "Mid-Flight Offline Draft",
        destinationSummary: "Tokyo",
        clientCreatedAtIso: "2026-12-04T12:00:00Z",
      });

      await h.tokenStore.setAccessToken(expiredJwt);
      authTransientOutage = true;
      const syncOut = await h.coordinator.syncOnce();
      expect(syncOut.status).toBe("REAUTH_REQUIRED");
      expect(await h.getStore().getAuthState()).toBe("REAUTH_REQUIRED");
      expect(h.isDbClosed()).toBe(false);
      expect(h.wipeCalls).toHaveLength(0);
      expect((await readAuthLockMarkerFailClosed(h.fileSystem)).locked).toBe(false);
      // Traveler mid-flight retains full offline readability of local drafts!
      expect((await h.getStore().getVisibleTrip(draftId))?.title).toBe("Mid-Flight Offline Draft");
    } finally {
      await h.cleanup();
    }
  });

  it("never refreshes on direct 401 SESSION_REVOKED and executes immediate full cryptographic wipe", async () => {
    const authFetch = jest.fn(async () =>
      jsonResponse(200, { access_token: "should-never-happen", refresh_token: "nope", token_type: "bearer", expires_in: 3600 })
    ) as unknown as typeof fetch;

    const apiFetch = jest.fn(async () =>
      jsonResponse(
        401,
        problemBody(401, "SESSION_REVOKED", "Session was revoked remotely.", {
          session_revoked: true,
        })
      )
    ) as unknown as typeof fetch;

    const h = await createB4Harness({ apiFetch, authFetch });
    try {
      const res = await h.coordinator.syncOnce();
      expect(res.status).toBe("WIPED_SESSION_REVOKED");
      expect(authFetch).not.toHaveBeenCalled(); // Strictly NEVER calls refreshSession on SESSION_REVOKED!
      expect(h.wipeCalls).toEqual([
        { targetAccountId: h.accountId, reason: "REMOTE_SESSION_REVOKED" },
      ]);
      expect(h.isDbClosed()).toBe(true);
      expect(h.vault.isUnlocked()).toBe(false);
      expect(await h.tokenStore.getAccessToken()).toBeNull();
      expect(await h.tokenStore.getRefreshToken()).toBeNull();
      expect(await h.tokenStore.getActiveAccountId()).toBeNull();
      expect((await h.keyVault.listKeys()).filter((k) => k.includes(h.vault.accountHash))).toHaveLength(0);
    } finally {
      await h.cleanup();
    }
  });

  it("enforces crash-safe global-logout expired-JWT lock -> interrupted cleanup force-stop -> offline cold restart locked -> reconnect session-status 401 wipe", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const expiredJwt = makeJwtWithExp(Math.floor(nowMs / 1000) - 600, "sub-alpha", "sid-device-2");
    const sessionStatusTokens: string[] = [];

    // 1. Supabase Auth rejects refresh terminally after Device 1 ran logout?scope=global
    const authFetch = jest.fn(async () =>
      jsonResponse(400, {
        error: "invalid_grant",
        error_description: "Invalid Refresh Token: Already Used",
        error_code: "refresh_token_already_used",
      })
    ) as unknown as typeof fetch;

    // 2. FastAPI session-status confirms 401 SESSION_REVOKED when Device 2 calls with expired JWT
    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, headers } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/session-status") {
        const auth = headers.get("Authorization") ?? "";
        sessionStatusTokens.push(auth);
        return jsonResponse(
          401,
          problemBody(401, "SESSION_REVOKED", "Global revoke-all revoked this session.", {
            session_revoked: true,
          })
        );
      }
      throw new Error(`No domain route should be reached with expired JWT: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      await h.getStore().queueCreateTrip({
        operationId: "op-device2-draft",
        tripId: "66666666-6666-4666-8666-666666666666",
        title: "Device 2 Sensitive Offline Trip",
        destinationSummary: "Da Lat",
        clientCreatedAtIso: "2026-12-04T11:30:00Z",
      });
      await h.tokenStore.setAccessToken(expiredJwt);
      await h.tokenStore.setRefreshToken("rt-revoked-by-global-logout");

      // Simulate OS force-stop (SIGKILL) RIGHT AFTER atomic auth_lock_marker.json rename
      // BEFORE clearRefreshToken() completes, BEFORE SQLCipher closes, and BEFORE session-status runs!
      let resolveProcessKilled!: () => void;
      const processKilled = new Promise<void>((resolve) => {
        resolveProcessKilled = resolve;
      });

      const crashedProcessTokenStore: SessionTokenStore = {
        getAccessToken: () => h.tokenStore.getAccessToken(),
        setAccessToken: (t) => h.tokenStore.setAccessToken(t),
        clearAccessToken: () => h.tokenStore.clearAccessToken(),
        getRefreshToken: () => h.tokenStore.getRefreshToken(),
        setRefreshToken: (t) => h.tokenStore.setRefreshToken(t),
        clearRefreshToken: () => {
          // Process 1 is killed by OS right here — AFTER atomic rename, BEFORE token deletion!
          resolveProcessKilled();
          return new Promise<void>(() => {
            // Never resolves: simulates abrupt SIGKILL / am force-stop.
          });
        },
        getActiveAccountId: () => h.tokenStore.getActiveAccountId(),
        setActiveAccountId: (id) => h.tokenStore.setActiveAccountId(id),
        clearActiveAccountId: () => h.tokenStore.clearActiveAccountId(),
        getDeviceId: () => h.tokenStore.getDeviceId(),
        setDeviceId: (id) => h.tokenStore.setDeviceId(id),
        getOrCreateDeviceId: (factory) => h.tokenStore.getOrCreateDeviceId(factory),
        clearSessionTokens: () => h.tokenStore.clearSessionTokens(),
      };

      let crashedProcessLockCallbackRan = false;
      const crashedProcessManager = new AuthSessionManager({
        authClient: h.authClient,
        apiClient: h.apiClient,
        tokenStore: crashedProcessTokenStore,
        fileSystem: h.fileSystem,
        nowMs: () => nowMs,
        generateNonceHex: () => "c0ffee1234",
        getKnownAccountContext: async () => ({ accountId: h.accountId, sessionEpoch: 1 }),
        onLockProtectedData: async () => {
          crashedProcessLockCallbackRan = true;
        },
        onWipeAccountData: async () => {
          throw new Error("Should not wipe inside crashed process");
        },
      });

      // Trigger proactive refresh in Process 1 -> atomic marker rename completes, then Process 1 dies!
      void crashedProcessManager.executeAuthorizedApiCall(() => h.apiClient.pullSyncChanges());
      await processKilled;
      expect(crashedProcessLockCallbackRan).toBe(false);
      expect(sessionStatusTokens).toHaveLength(0);

      // Verify state left on disk by the abrupt crash BEFORE Step 1 cleanup completed:
      // - Durable auth_lock_marker.json IS on disk (with zero PII/tokens)
      // - refresh_token and expired access_token are STILL in SecureTokenStore!
      const rawMarker = await h.fileSystem.readAsStringAsync(getAuthLockMarkerUri(h.fileSystem));
      expect(rawMarker).not.toContain("rt-revoked");
      expect(rawMarker).not.toContain(expiredJwt);
      expect(rawMarker).not.toContain("Sensitive");
      expect(await h.tokenStore.getRefreshToken()).toBe("rt-revoked-by-global-logout");
      expect(await h.tokenStore.getAccessToken()).toBe(expiredJwt);

      // === PROCESS 2: OFFLINE COLD RESTART ===
      h.setOffline(true);
      let sqlCipherOpenedOnOfflineRestart = false;
      const boot = await runFailClosedBootstrap({
        fileSystem: h.fileSystem,
        keyVault: h.keyVault,
        tokenStore: h.tokenStore,
        openProtectedStorage: async () => {
          sqlCipherOpenedOnOfflineRestart = true;
        },
      });

      // CRITICAL SECURITY PROOF:
      // - SQLCipher NEVER opened (no fallback to readable offline mode!)
      // - Idempotently finished deleting lingering refresh_token!
      // - Retained expired access_token solely for POST /api/v1/account/session-status!
      expect(boot.status).toBe("LOCKED_REAUTH_REQUIRED");
      expect(boot.lockMarker?.account_id).toBe(h.accountId);
      expect(boot.lockMarker?.session_epoch).toBe(1);
      expect(boot.refreshTokenCleanupAttempted).toBe(true);
      expect(boot.refreshTokenCleanupSucceeded).toBe(true);
      expect(boot.hasExpiredAccessTokenForStatusCheck).toBe(true);
      expect(sqlCipherOpenedOnOfflineRestart).toBe(false);
      expect(await h.tokenStore.getRefreshToken()).toBeNull();
      expect(await h.tokenStore.getAccessToken()).toBe(expiredJwt);

      // Calling syncOnce() while locked & offline MUST fail closed without querying SQLCipher
      const lockedOfflineSync = await h.coordinator.syncOnce();
      expect(lockedOfflineSync.status).toBe("LOCKED_REAUTH_REQUIRED");
      expect(sessionStatusTokens).toHaveLength(0);

      // === ONLINE RECONNECT -> AUTOMATIC session-status 401 SESSION_REVOKED -> IMMEDIATE FULL WIPE ===
      const conn = new ControllableConnectivityMonitor(true);
      const resolutions: LockedSessionResolution[] = [];
      const triggers = h.coordinator.attachSyncTriggers({
        connectivityMonitor: conn,
        onLockedStatusResolved: (res) => resolutions.push(res),
      });

      h.setOffline(false);
      conn.setOffline(false);
      await waitUntil(() => resolutions.length >= 1);
      triggers.detach();

      expect(sessionStatusTokens).toEqual([`Bearer ${expiredJwt}`]);
      expect(resolutions).toEqual([{ status: "WIPED_SESSION_REVOKED" }]);
      expect(h.wipeCalls).toEqual([
        { targetAccountId: h.accountId, reason: "REMOTE_SESSION_REVOKED" },
      ]);
      expect(await h.tokenStore.getAccessToken()).toBeNull();
      expect(await h.tokenStore.getActiveAccountId()).toBeNull();
      expect((await readAuthLockMarkerFailClosed(h.fileSystem)).locked).toBe(false);
    } finally {
      await h.cleanup();
    }
  });

  it("resolves 200 EXPIRED_NOT_REVOKED and 3-way post-reauth (account_id, session_epoch) + corrupt marker fail-closed", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const expiredJwt = makeJwtWithExp(Math.floor(nowMs / 1000) - 300);
    const freshJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600);

    let sessionStatusFails503 = true;
    let bootstrapResponse = makeBootstrapDto({ account_id: "acct-alpha-001", session_epoch: 1 });
    let pushedAfterUnlock = 0;

    const authFetch = jest.fn(async () =>
      jsonResponse(400, { error: "invalid_grant", error_code: "refresh_token_not_found" })
    ) as unknown as typeof fetch;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, headers, bodyText } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/session-status") {
        if (sessionStatusFails503) {
          return jsonResponse(503, problemBody(503, "DEPENDENCY_UNAVAILABLE", "Temporary outage"));
        }
        return jsonResponse(200, { session_status: "EXPIRED_NOT_REVOKED" });
      }
      if (url.pathname === "/api/v1/account/bootstrap") {
        // Verify fresh sign-in token is sent via accessTokenOverride BEFORE touching locked tokenStore!
        expect(headers.get("Authorization")).toBe(`Bearer ${freshJwt}`);
        return jsonResponse(200, bootstrapResponse);
      }
      if (url.pathname === "/api/v1/sync/changes") {
        return jsonResponse(200, {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: ZERO_CURSOR,
          has_more: false,
          server_time: "2026-12-04T12:05:00Z",
        } satisfies SyncChangesResponseDto);
      }
      if (url.pathname === "/api/v1/sync/commands") {
        pushedAfterUnlock += 1;
        const req = JSON.parse(bodyText) as { operation_id: string; entity_id: string };
        return jsonResponse(201, {
          operation_id: req.operation_id,
          replayed: false,
          entity_id: req.entity_id,
          scope_id: tripScopeId(req.entity_id),
          version: 1,
          change_seq: 1,
          server_trip: makeTripDto({ id: req.entity_id, title: "Preserved Draft Synced", version: 1 }),
          applied_at: "2026-12-04T12:05:01Z",
        } satisfies SyncCommandResponseDto);
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    // --- Branch A: Transient 503 -> retry -> 200 EXPIRED_NOT_REVOKED -> matching (account_id, session_epoch) unlocks & syncs drafts ---
    const hA = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      const draftId = "77777777-7777-4777-8777-777777777777";
      await hA.getStore().queueCreateTrip({
        operationId: "op-preserved-draft",
        tripId: draftId,
        title: "Preserved Draft Synced",
        destinationSummary: "Hoi An",
        clientCreatedAtIso: "2026-12-04T11:45:00Z",
      });
      await hA.tokenStore.setAccessToken(expiredJwt);

      // Step 1 + Step 2 (503 transient) -> locks protected data, closes DB, retains expired access_token for retry
      const lockOutcome = await hA.authSessionManager.refreshAccessToken();
      expect(lockOutcome).toEqual({ status: "LOCKED_REAUTH_REQUIRED", retryStatusLater: true });
      expect(hA.isDbClosed()).toBe(true);
      expect(await hA.tokenStore.getRefreshToken()).toBeNull();
      expect(await hA.tokenStore.getAccessToken()).toBe(expiredJwt);
      expect((await readAuthLockMarkerFailClosed(hA.fileSystem)).locked).toBe(true);

      // Retry session-status once backend recovers -> 200 EXPIRED_NOT_REVOKED -> deletes expired access_token, stays locked
      sessionStatusFails503 = false;
      const resolved = await hA.authSessionManager.resolveLockedSessionStatus();
      expect(resolved).toEqual({ status: "LOCKED_EXPIRED_NOT_REVOKED" });
      expect(await hA.tokenStore.getAccessToken()).toBeNull();
      expect((await readAuthLockMarkerFailClosed(hA.fileSystem)).locked).toBe(true);
      expect(hA.wipeCalls).toHaveLength(0);

      // Step 3: Owner signs back in with matching (account_id, session_epoch=1) -> unlocks preserved drafts!
      const reauth = await hA.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: freshJwt,
          refreshToken: "rt-fresh-1",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(reauth.outcome).toBe("UNLOCKED_PRESERVED_DRAFTS");
      expect((await readAuthLockMarkerFailClosed(hA.fileSystem)).locked).toBe(false);
      expect(hA.wipeCalls).toHaveLength(0);

      // SyncCoordinator (bound to reopened store) pushes preserved offline draft!
      const freshCoordinator = new SyncCoordinator({
        apiClient: hA.apiClient,
        authSessionManager: hA.authSessionManager,
        store: hA.getStore(),
        deviceId: "device-alpha-2",
        protocolVersion: 1,
        nowMs: () => nowMs,
      });
      const synced = await freshCoordinator.syncOnce();
      expect(synced.status).toBe("OK");
      expect(pushedAfterUnlock).toBe(1);
      expect((await hA.getStore().getVisibleTrip(draftId))?.syncBadge).toBe("Synced");
    } finally {
      await hA.cleanup();
    }

    // --- Branch B: Same account_id, bumped session_epoch (2 > 1) -> WIPED_EPOCH_ADVANCED ---
    const hB = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      sessionStatusFails503 = false;
      await hB.tokenStore.setAccessToken(expiredJwt);
      await hB.authSessionManager.refreshAccessToken();
      expect((await readAuthLockMarkerFailClosed(hB.fileSystem)).locked).toBe(true);

      bootstrapResponse = makeBootstrapDto({ account_id: "acct-alpha-001", session_epoch: 2 });
      const resB = await hB.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: freshJwt,
          refreshToken: "rt-fresh-2",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(resB.outcome).toBe("WIPED_EPOCH_ADVANCED");
      expect(hB.wipeCalls).toEqual([
        { targetAccountId: "acct-alpha-001", reason: "REMOTE_SESSION_REVOKED" },
      ]);
      expect((await readAuthLockMarkerFailClosed(hB.fileSystem)).locked).toBe(false);
    } finally {
      await hB.cleanup();
    }

    // --- Branch C: Different account_id -> ACCOUNT_SWITCHED_AND_WIPED ---
    const hC = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      sessionStatusFails503 = false;
      await hC.tokenStore.setAccessToken(expiredJwt);
      await hC.authSessionManager.refreshAccessToken();

      bootstrapResponse = makeBootstrapDto({ account_id: "acct-bravo-002", session_epoch: 1 });
      const resC = await hC.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: freshJwt,
          refreshToken: "rt-fresh-3",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(resC.outcome).toBe("ACCOUNT_SWITCHED_AND_WIPED");
      expect(hC.wipeCalls).toEqual([
        { targetAccountId: "acct-alpha-001", reason: "ACCOUNT_SWITCH" },
      ]);
      expect(await hC.tokenStore.getActiveAccountId()).toBe("acct-bravo-002");
    } finally {
      await hC.cleanup();
    }

    // --- Branch D: Corrupt auth_lock_marker.json (even if active_account_id was cleared) -> fails closed & wipes target account ---
    const hD = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      await hD.tokenStore.clearActiveAccountId();
      await hD.fileSystem.writeAsStringAsync(getAuthLockMarkerUri(hD.fileSystem), "{corrupt-json");
      const bootCorrupt = await runFailClosedBootstrap({
        fileSystem: hD.fileSystem,
        keyVault: hD.keyVault,
        tokenStore: hD.tokenStore,
      });
      expect(bootCorrupt.status).toBe("LOCKED_REAUTH_REQUIRED");
      expect(bootCorrupt.lockMarkerCorrupt).toBe(true);

      bootstrapResponse = makeBootstrapDto({ account_id: "acct-alpha-001", session_epoch: 1 });
      const resD = await hD.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: freshJwt,
          refreshToken: "rt-fresh-4",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(resD.outcome).toBe("WIPED_AND_REINITIALIZED");
      expect(hD.wipeCalls).toEqual([
        { targetAccountId: "acct-alpha-001", reason: "REMOTE_SESSION_REVOKED" },
      ]);
      expect((await readAuthLockMarkerFailClosed(hD.fileSystem)).locked).toBe(false);
    } finally {
      await hD.cleanup();
    }

    // --- Branch E: Unlocked manual re-sign-in after offline expiry when session_epoch advanced -> wipes stale account ---
    const hE = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      bootstrapResponse = makeBootstrapDto({ account_id: "acct-alpha-001", session_epoch: 3 });
      const resE = await hE.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: freshJwt,
          refreshToken: "rt-fresh-5",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(resE.outcome).toBe("WIPED_EPOCH_ADVANCED");
      expect(hE.wipeCalls).toEqual([
        { targetAccountId: "acct-alpha-001", reason: "REMOTE_SESSION_REVOKED" },
      ]);
    } finally {
      await hE.cleanup();
    }
  });

  it("handles explicit logout (online & offline unconditional wipe) and global revoke-all with auto-refresh", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const nearExpiryJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 20); // within 60s proactive window
    const freshJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600);
    const seenAuthPaths: string[] = [];
    const seenApiPaths: string[] = [];

    const authFetch = jest.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      seenAuthPaths.push(url);
      if (url.includes("grant_type=refresh_token")) {
        return jsonResponse(200, {
          access_token: freshJwt,
          refresh_token: "rt-refreshed-for-revoke-all",
          token_type: "bearer",
          expires_in: 3600,
          expires_at: Math.floor(nowMs / 1000) + 3600,
        });
      }
      if (url.includes("/logout")) {
        return new Response(null, { status: 204 });
      }
      throw new Error(`Unexpected auth URL: ${url}`);
    }) as unknown as typeof fetch;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, headers } = await readFetchCall(input, init);
      seenApiPaths.push(url.pathname);
      if (url.pathname === "/api/v1/account/sessions/current/revoke") {
        return jsonResponse(200, {
          session_id: "sess-internal-1",
          status: "REVOKED",
          revoked_at: "2026-12-04T12:00:00Z",
        });
      }
      if (url.pathname === "/api/v1/account/sessions/revoke-all") {
        // Must arrive with proactively refreshed JWT!
        expect(headers.get("Authorization")).toBe(`Bearer ${freshJwt}`);
        return jsonResponse(200, {
          session_epoch: 2,
          revoked_before_utc: "2026-12-04T12:00:00Z",
          revoked_count: 2,
        });
      }
      throw new Error(`Unexpected API path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    // 1. Online logoutCurrentDevice -> current/revoke + logout?scope=local + unconditional LOGOUT wipe
    const hOnline = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      await hOnline.authSessionManager.logoutCurrentDevice();
      expect(seenApiPaths).toContain("/api/v1/account/sessions/current/revoke");
      expect(seenAuthPaths.some((u) => u.endsWith("/logout?scope=local"))).toBe(true);
      expect(hOnline.wipeCalls).toEqual([
        { targetAccountId: hOnline.accountId, reason: "LOGOUT" },
      ]);
      expect(await hOnline.tokenStore.getAccessToken()).toBeNull();
    } finally {
      await hOnline.cleanup();
    }

    // 2. Offline logoutCurrentDevice -> skips network & STILL unconditionally wipes locally!
    seenApiPaths.length = 0;
    seenAuthPaths.length = 0;
    const hOffline = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      hOffline.setOffline(true);
      await hOffline.authSessionManager.logoutCurrentDevice();
      expect(seenApiPaths).toHaveLength(0);
      expect(seenAuthPaths).toHaveLength(0);
      expect(hOffline.wipeCalls).toEqual([
        { targetAccountId: hOffline.accountId, reason: "LOGOUT" },
      ]);
      expect(hOffline.isDbClosed()).toBe(true);
      expect(await hOffline.tokenStore.getRefreshToken()).toBeNull();
    } finally {
      await hOffline.cleanup();
    }

    // 3. revokeAllSessionsAndLogout with near-expiry JWT -> proactive refresh -> revoke-all -> logout?scope=global -> LOGOUT wipe
    const hGlobal = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      await hGlobal.tokenStore.setAccessToken(nearExpiryJwt);
      const outcome = await hGlobal.authSessionManager.revokeAllSessionsAndLogout();
      expect(outcome).toEqual({
        status: "REVOKED_AND_WIPED",
        response: {
          session_epoch: 2,
          revoked_before_utc: "2026-12-04T12:00:00Z",
          revoked_count: 2,
        },
      });
      expect(seenAuthPaths.some((u) => u.includes("grant_type=refresh_token"))).toBe(true);
      expect(seenApiPaths).toContain("/api/v1/account/sessions/revoke-all");
      expect(seenAuthPaths.some((u) => u.endsWith("/logout?scope=global"))).toBe(true);
      expect(hGlobal.wipeCalls).toEqual([
        { targetAccountId: hGlobal.accountId, reason: "LOGOUT" },
      ]);
      expect(await hGlobal.tokenStore.getAccessToken()).toBeNull();
    } finally {
      await hGlobal.cleanup();
    }
  });

  it("P1 regression: fences delayed Account A refresh, terminal rejection, and 401 SESSION_REVOKED across account switch and logout", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const acctBJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600, "sub-bravo", "sid-bravo-1");
    const acctARotatedJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600, "sub-alpha", "sid-alpha-1");

    // --- 1A: Delayed Account A refresh resolves AFTER Account B sign-in -> must NOT overwrite Account B tokens ---
    let releaseRefreshA!: (resp: Response) => void;
    let refreshAStarted!: () => void;
    const refreshAStartedPromise = new Promise<void>((r) => {
      refreshAStarted = r;
    });

    const authFetchA = jest.fn(async () => {
      refreshAStarted();
      return new Promise<Response>((resolve) => {
        releaseRefreshA = resolve;
      });
    }) as unknown as typeof fetch;

    const apiFetchSwitch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/bootstrap") {
        return jsonResponse(200, makeBootstrapDto({ account_id: "acct-bravo-002", session_epoch: 1 }));
      }
      if (url.pathname === "/api/v1/account/session-status") {
        throw new Error("Stale Account A refresh must NEVER call session-status on Account B");
      }
      throw new Error(`Unexpected API path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h1 = await createB4Harness({ initialNowMs: nowMs, apiFetch: apiFetchSwitch, authFetch: authFetchA });
    try {
      const delayedRefreshPromise = h1.authSessionManager.refreshAccessToken();
      await refreshAStartedPromise;

      // Switch to Account B while Account A's refresh is still in flight!
      const switched = await h1.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: acctBJwt,
          refreshToken: "rt-bravo-fresh",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(switched.outcome).toBe("ACCOUNT_SWITCHED_AND_WIPED");

      // Now Account A's delayed refresh resolves with rotated Account A tokens!
      releaseRefreshA(
        jsonResponse(200, {
          access_token: acctARotatedJwt,
          refresh_token: "rt-alpha-rotated-stale",
          token_type: "bearer",
          expires_in: 3600,
          expires_at: Math.floor(nowMs / 1000) + 3600,
        })
      );
      const staleResult = await delayedRefreshPromise;

      expect(staleResult).toEqual({ status: "STALE_SESSION" });
      expect(await h1.tokenStore.getActiveAccountId()).toBe("acct-bravo-002");
      expect(await h1.tokenStore.getAccessToken()).toBe(acctBJwt);
      expect(await h1.tokenStore.getRefreshToken()).toBe("rt-bravo-fresh");
    } finally {
      await h1.cleanup();
    }

    // --- 1B: Delayed Account A terminal refresh rejection AFTER Account B sign-in -> must NOT lock/wipe Account B ---
    let releaseTerminalReject!: (resp: Response) => void;
    let rejectStarted!: () => void;
    const rejectStartedPromise = new Promise<void>((r) => {
      rejectStarted = r;
    });

    const authFetchReject = jest.fn(async () => {
      rejectStarted();
      return new Promise<Response>((resolve) => {
        releaseTerminalReject = resolve;
      });
    }) as unknown as typeof fetch;

    const h2 = await createB4Harness({ initialNowMs: nowMs, apiFetch: apiFetchSwitch, authFetch: authFetchReject });
    try {
      const delayedRejectPromise = h2.authSessionManager.refreshAccessToken();
      await rejectStartedPromise;

      await h2.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: acctBJwt,
          refreshToken: "rt-bravo-fresh-2",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });

      releaseTerminalReject(
        jsonResponse(400, { error: "invalid_grant", error_code: "refresh_token_already_used" })
      );
      const rejectOutcome = await delayedRejectPromise;

      expect(rejectOutcome).toEqual({ status: "STALE_SESSION" });
      expect(await h2.authSessionManager.isProtectedDataLocked()).toBe(false);
      expect(h2.lockCalls).toHaveLength(0);
      expect(await h2.tokenStore.getActiveAccountId()).toBe("acct-bravo-002");
      expect(await h2.tokenStore.getRefreshToken()).toBe("rt-bravo-fresh-2");
      expect(await h2.tokenStore.getAccessToken()).toBe(acctBJwt);
    } finally {
      await h2.cleanup();
    }

    // --- 1C: Delayed Account A 401 SESSION_REVOKED AFTER Account B sign-in -> must NOT wipe Account B ---
    let releaseRevokedApi!: (resp: Response) => void;
    let revokedApiStarted!: () => void;
    const revokedApiStartedPromise = new Promise<void>((r) => {
      revokedApiStarted = r;
    });

    const apiFetchDelayedRevoked = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/bootstrap") {
        return jsonResponse(200, makeBootstrapDto({ account_id: "acct-bravo-002", session_epoch: 1 }));
      }
      if (url.pathname === "/api/v1/account") {
        revokedApiStarted();
        return new Promise<Response>((resolve) => {
          releaseRevokedApi = resolve;
        });
      }
      throw new Error(`Unexpected API path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h3 = await createB4Harness({ initialNowMs: nowMs, apiFetch: apiFetchDelayedRevoked });
    try {
      const delayedApiPromise = h3.authSessionManager.executeAuthorizedApiCall(() =>
        h3.apiClient.getCurrentAccount()
      );
      await revokedApiStartedPromise;

      await h3.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: acctBJwt,
          refreshToken: "rt-bravo-fresh-3",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });

      releaseRevokedApi(
        jsonResponse(
          401,
          problemBody(401, "SESSION_REVOKED", "Old Account A session revoked.", {
            session_revoked: true,
          })
        )
      );
      const apiOutcome = await delayedApiPromise;

      expect(apiOutcome).toEqual({ ok: false, outcome: "STALE_SESSION" });
      // Only Account A was wiped during ACCOUNT_SWITCH; Account B was NEVER wiped!
      expect(h3.wipeCalls).toEqual([
        { targetAccountId: "acct-alpha-001", reason: "ACCOUNT_SWITCH" },
      ]);
      expect(await h3.tokenStore.getActiveAccountId()).toBe("acct-bravo-002");
      expect(await h3.tokenStore.getAccessToken()).toBe(acctBJwt);
    } finally {
      await h3.cleanup();
    }

    // --- 1D: Delayed Account A refresh resolves AFTER explicit logout -> must NOT restore tokens ---
    let releaseAfterLogout!: (resp: Response) => void;
    let logoutRefreshStarted!: () => void;
    const logoutRefreshStartedPromise = new Promise<void>((r) => {
      logoutRefreshStarted = r;
    });

    const authFetchLogoutRace = jest.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/logout")) {
        return new Response(null, { status: 204 });
      }
      logoutRefreshStarted();
      return new Promise<Response>((resolve) => {
        releaseAfterLogout = resolve;
      });
    }) as unknown as typeof fetch;

    const apiFetchLogoutRace = jest.fn(async () =>
      jsonResponse(200, {
        session_id: "sess-internal-1",
        status: "REVOKED",
        revoked_at: "2026-12-04T12:00:00Z",
      })
    ) as unknown as typeof fetch;

    const h4 = await createB4Harness({
      initialNowMs: nowMs,
      apiFetch: apiFetchLogoutRace,
      authFetch: authFetchLogoutRace,
    });
    try {
      const delayedPromise = h4.authSessionManager.refreshAccessToken();
      await logoutRefreshStartedPromise;

      await h4.authSessionManager.logoutCurrentDevice();
      releaseAfterLogout(
        jsonResponse(200, {
          access_token: acctARotatedJwt,
          refresh_token: "rt-zombie",
          token_type: "bearer",
          expires_in: 3600,
          expires_at: Math.floor(nowMs / 1000) + 3600,
        })
      );
      const outcome = await delayedPromise;

      expect(outcome).toEqual({ status: "STALE_SESSION" });
      expect(await h4.tokenStore.getAccessToken()).toBeNull();
      expect(await h4.tokenStore.getRefreshToken()).toBeNull();
      expect(await h4.tokenStore.getActiveAccountId()).toBeNull();
    } finally {
      await h4.cleanup();
    }
  });

  it("P1 regression: lost-ACK replay with intervening concurrent edit rebases to ack.version and triggers 409 conflict instead of silent overwrite", async () => {
    const tripId = "88888888-8888-4888-8888-888888888888";
    const uploadedCommands: { operation_id: string; base_version: number | null }[] = [];

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/sync/changes") {
        return jsonResponse(200, {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: ZERO_CURSOR,
          has_more: false,
          server_time: "2026-12-04T12:05:00Z",
        } satisfies SyncChangesResponseDto);
      }
      if (url.pathname === "/api/v1/sync/commands") {
        const req = JSON.parse(bodyText) as {
          operation_id: string;
          base_version: number | null;
        };
        uploadedCommands.push({
          operation_id: req.operation_id,
          base_version: req.base_version,
        });

        // op-1 had a lost ACK on server at v2; meanwhile Device 2 already advanced trip to v3!
        if (req.operation_id === "op-1-lost-ack") {
          return jsonResponse(200, {
            operation_id: "op-1-lost-ack",
            replayed: true,
            entity_id: tripId,
            scope_id: tripScopeId(tripId),
            version: 2, // Confirmed version of op-1!
            change_seq: 2,
            server_trip: makeTripDto({
              id: tripId,
              title: "Device 2 Concurrent Edit v3",
              version: 3, // Newer current server state!
              updated_at: "2026-12-04T12:03:00Z",
            }),
            applied_at: "2026-12-04T12:01:00Z",
          } satisfies SyncCommandResponseDto);
        }

        // op-2 MUST upload with base_version=2 (NOT 3!), triggering 409 VERSION_CONFLICT against v3!
        if (req.operation_id === "op-2-dependent") {
          if (req.base_version !== 2) {
            throw new Error(`Expected base_version=2 to detect conflict, got ${req.base_version}`);
          }
          return jsonResponse(
            409,
            problemBody(409, "VERSION_CONFLICT", "Expected version 2, server is 3.", {
              server_version: 3,
              server_snapshot: makeTripDto({
                id: tripId,
                title: "Device 2 Concurrent Edit v3",
                version: 3,
                updated_at: "2026-12-04T12:03:00Z",
              }),
            })
          );
        }
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB4Harness({ apiFetch });
    try {
      const store = h.getStore();
      await store.applyCommandAck({
        operationId: "seed-v1",
        committedVersion: 1,
        serverTrip: makeTripDto({ id: tripId, title: "Trip v1", version: 1 }),
      });
      await store.queueUpdateTrip({
        operationId: "op-1-lost-ack",
        tripId,
        patch: { title: "Device 1 Edit v2" },
        clientCreatedAtIso: "2026-12-04T12:00:00Z",
      });
      await store.queueUpdateTrip({
        operationId: "op-2-dependent",
        tripId,
        patch: { notes: "Device 1 Dependent Edit" },
        clientCreatedAtIso: "2026-12-04T12:02:00Z",
      });

      const res = await h.coordinator.syncOnce();
      expect(res.status).toBe("OK");
      expect(res.replayedCount).toBe(1);
      expect(res.conflictCount).toBe(1);
      expect(uploadedCommands).toEqual([
        { operation_id: "op-1-lost-ack", base_version: 1 },
        { operation_id: "op-2-dependent", base_version: 2 },
      ]);

      const view = await store.getVisibleTrip(tripId);
      expect(view?.syncBadge).toBe("Conflict");
      expect(view?.version).toBe(3);
      const conflicts = await store.listConflicts();
      expect(conflicts).toHaveLength(1);
      expect(conflicts[0]?.serverVersion).toBe(3);
      expect(conflicts[0]?.serverSnapshot?.title).toBe("Device 2 Concurrent Edit v3");
    } finally {
      await h.cleanup();
    }
  });

  it("P2 regression: retains durable cleanup state and keeps access blocked on SecureStore deletion failure until startup retry succeeds", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const expiredJwt = makeJwtWithExp(Math.floor(nowMs / 1000) - 120);

    const authFetch = jest.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/logout")) {
        return new Response(null, { status: 204 });
      }
      return jsonResponse(400, { error: "invalid_grant", error_code: "refresh_token_not_found" });
    }) as unknown as typeof fetch;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/sessions/current/revoke") {
        return jsonResponse(200, {
          session_id: "sess-internal-1",
          status: "REVOKED",
          revoked_at: "2026-12-04T12:00:00Z",
        });
      }
      if (url.pathname === "/api/v1/account/session-status") {
        return jsonResponse(
          401,
          problemBody(401, "SESSION_REVOKED", "Revoked remotely.", { session_revoked: true })
        );
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    // --- 3A: Logout fails deleting access_token -> rejects, retains durable marker, blocks startup until retry succeeds ---
    const hLogout = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      hLogout.secureStore.failOnDeleteKey = "tp.auth.access_token";

      await expect(hLogout.authSessionManager.logoutCurrentDevice()).rejects.toThrow(
        "Simulated SecureStore crash/failure"
      );

      // Account data was wiped, refresh_token & active_account_id were cleared, access_token remains persisted,
      // durable pending_credential_cleanup.json is on disk, and access stays fail-closed blocked!
      expect(hLogout.wipeCalls).toEqual([
        { targetAccountId: hLogout.accountId, reason: "LOGOUT" },
      ]);
      expect(await hLogout.tokenStore.getRefreshToken()).toBeNull();
      expect(await hLogout.tokenStore.getAccessToken()).not.toBeNull();
      expect((await readPendingCredentialCleanupFailClosed(hLogout.fileSystem)).pending).toBe(true);
      expect(await hLogout.authSessionManager.isProtectedDataLocked()).toBe(true);
      expect((await hLogout.coordinator.syncOnce()).status).toBe("LOCKED_REAUTH_REQUIRED");

      // Cold restart #1 while SecureStore STILL fails -> startup stays LOCKED and NEVER opens protected storage!
      let openedOnFailedRetry = false;
      const bootFail = await runFailClosedBootstrap({
        fileSystem: hLogout.fileSystem,
        keyVault: hLogout.keyVault,
        tokenStore: hLogout.tokenStore,
        openProtectedStorage: async () => {
          openedOnFailedRetry = true;
        },
      });
      expect(bootFail.status).toBe("LOCKED_REAUTH_REQUIRED");
      expect(bootFail.pendingCredentialCleanupAttempted).toBe(true);
      expect(bootFail.pendingCredentialCleanupSucceeded).toBe(false);
      expect(openedOnFailedRetry).toBe(false);
      expect((await readPendingCredentialCleanupFailClosed(hLogout.fileSystem)).pending).toBe(true);

      // Cold restart #2 after SecureStore recovers -> deletes retained access_token & clears pending marker!
      hLogout.secureStore.failOnDeleteKey = null;
      let openedOnCleanBoot = false;
      const bootRecovered = await runFailClosedBootstrap({
        fileSystem: hLogout.fileSystem,
        keyVault: hLogout.keyVault,
        tokenStore: hLogout.tokenStore,
        openProtectedStorage: async () => {
          openedOnCleanBoot = true;
        },
      });
      expect(bootRecovered.status).toBe("READY");
      expect(bootRecovered.pendingCredentialCleanupAttempted).toBe(true);
      expect(bootRecovered.pendingCredentialCleanupSucceeded).toBe(true);
      expect(openedOnCleanBoot).toBe(true);
      expect(await hLogout.tokenStore.getAccessToken()).toBeNull();
      expect((await readPendingCredentialCleanupFailClosed(hLogout.fileSystem)).pending).toBe(false);
    } finally {
      await hLogout.cleanup();
    }

    // --- 3B: Locked session-status 401 SESSION_REVOKED with SecureStore deletion failure retains BOTH lock & cleanup markers ---
    const hRevoked = await createB4Harness({ initialNowMs: nowMs, apiFetch, authFetch });
    try {
      await hRevoked.tokenStore.setAccessToken(expiredJwt);
      // Allow clearRefreshToken during lock engagement, fail clearAccessToken during full wipe!
      hRevoked.secureStore.failOnDeleteKey = "tp.auth.access_token";

      const lockRes = await hRevoked.authSessionManager.refreshAccessToken();
      expect(lockRes).toEqual({ status: "LOCKED_REAUTH_REQUIRED", retryStatusLater: true });
      // BOTH auth_lock_marker.json and pending_credential_cleanup.json remain on disk!
      expect((await readAuthLockMarkerFailClosed(hRevoked.fileSystem)).locked).toBe(true);
      expect((await readPendingCredentialCleanupFailClosed(hRevoked.fileSystem)).pending).toBe(true);
      expect(await hRevoked.tokenStore.getAccessToken()).toBe(expiredJwt);

      // Once SecureStore recovers, retrying resolveLockedSessionStatus finishes clearing tokens & markers!
      hRevoked.secureStore.failOnDeleteKey = null;
      const retryRes = await hRevoked.authSessionManager.resolveLockedSessionStatus();
      expect(retryRes).toEqual({ status: "WIPED_SESSION_REVOKED" });
      expect(await hRevoked.tokenStore.getAccessToken()).toBeNull();
      expect((await readAuthLockMarkerFailClosed(hRevoked.fileSystem)).locked).toBe(false);
      expect((await readPendingCredentialCleanupFailClosed(hRevoked.fileSystem)).pending).toBe(false);
    } finally {
      await hRevoked.cleanup();
    }
  });

  it("P2 regression: preserves pending command on 403 when follow-up pull is deferred (RETRY_LATER or PARTIAL_PULL)", async () => {
    const tripRetryLater = "99999999-9999-4999-8999-999999999999";
    const tripPartialPull = "10101010-1010-4101-8101-101010101010";

    // --- 4A: 403 followed by 429 (RETRY_LATER) keeps operation PENDING ---
    let pullCount4A = 0;
    const apiFetch4A = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/sync/changes") {
        pullCount4A += 1;
        if (pullCount4A === 1) {
          // Initial pull before push succeeds
          return jsonResponse(200, {
            protocol_version: 1,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [],
            next_cursor: ZERO_CURSOR,
            has_more: false,
            server_time: "2026-12-04T12:00:00Z",
          } satisfies SyncChangesResponseDto);
        }
        // Reconciliation pull after 403 is rate-limited -> RETRY_LATER!
        return jsonResponse(
          429,
          problemBody(429, "RATE_LIMITED", "Too many pull requests."),
          { "Retry-After": "5" }
        );
      }
      if (url.pathname === "/api/v1/sync/commands") {
        return jsonResponse(403, problemBody(403, "FORBIDDEN", "Scope check required."));
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h4A = await createB4Harness({ apiFetch: apiFetch4A });
    try {
      await h4A.getStore().queueCreateTrip({
        operationId: "op-403-retry-later",
        tripId: tripRetryLater,
        title: "Pending Until Reconciled",
        destinationSummary: "Sapa",
        clientCreatedAtIso: "2026-12-04T12:00:00Z",
      });

      const res = await h4A.coordinator.syncOnce();
      expect(res.status).toBe("RETRY_LATER");
      expect(res.retryAfterSeconds).toBe(5);
      expect(res.terminalFailureCount).toBe(0);
      expect((await h4A.getStore().getPendingOperation("op-403-retry-later"))?.status).toBe(
        "PENDING"
      );
      expect((await h4A.getStore().getVisibleTrip(tripRetryLater))?.syncBadge).toBe("Pending sync");
    } finally {
      await h4A.cleanup();
    }

    // --- 4B: 403 followed by PARTIAL_PULL (has_more=true) keeps operation PENDING until pull completes ---
    let pullCount4B = 0;
    const apiFetch4B = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/sync/changes") {
        pullCount4B += 1;
        if (pullCount4B === 1) {
          // Initial pull before push
          return jsonResponse(200, {
            protocol_version: 1,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [],
            next_cursor: ZERO_CURSOR,
            has_more: false,
            server_time: "2026-12-04T12:00:00Z",
          } satisfies SyncChangesResponseDto);
        }
        if (pullCount4B === 2) {
          // Reconciliation pull hits maxPullPages=1 with has_more=true -> PARTIAL_PULL!
          return jsonResponse(200, {
            protocol_version: 1,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [],
            next_cursor: "20:1",
            has_more: true,
            server_time: "2026-12-04T12:00:01Z",
          } satisfies SyncChangesResponseDto);
        }
        // Next pull drains completely (no revocation event) -> now unrevoked 403 IS terminal!
        return jsonResponse(200, {
          protocol_version: 1,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: "20:2",
          has_more: false,
          server_time: "2026-12-04T12:00:02Z",
        } satisfies SyncChangesResponseDto);
      }
      if (url.pathname === "/api/v1/sync/commands") {
        return jsonResponse(403, problemBody(403, "FORBIDDEN", "Insufficient scope trips:write."));
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h4B = await createB4Harness({ apiFetch: apiFetch4B, maxPullPages: 1 });
    try {
      await h4B.getStore().queueCreateTrip({
        operationId: "op-403-partial-pull",
        tripId: tripPartialPull,
        title: "Pending Through Partial Pull",
        destinationSummary: "Hue",
        clientCreatedAtIso: "2026-12-04T12:00:00Z",
      });

      const firstSync = await h4B.coordinator.syncOnce();
      expect(firstSync.status).toBe("PARTIAL_PULL");
      expect(firstSync.hasMore).toBe(true);
      expect(firstSync.terminalFailureCount).toBe(0);
      expect((await h4B.getStore().getPendingOperation("op-403-partial-pull"))?.status).toBe(
        "PENDING"
      );

      // Once follow-up reconciliation pull completes cleanly (OK) with no revocation, classify terminal
      const secondSync = await h4B.coordinator.syncOnce();
      expect(secondSync.status).toBe("OK");
      expect(secondSync.terminalFailureCount).toBe(1);
      expect((await h4B.getStore().getPendingOperation("op-403-partial-pull"))?.status).toBe(
        "FAILED_TERMINAL"
      );
    } finally {
      await h4B.cleanup();
    }
  });

  it("P1 regression: paused token read during account switch never dispatches Account A payload with Account B credentials", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const acctAJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600, "sub-alpha", "sid-alpha-1");
    const acctBJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600, "sub-bravo", "sid-bravo-1");
    const dispatchedAuthHeaders: string[] = [];

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, headers } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/bootstrap") {
        return jsonResponse(
          200,
          makeBootstrapDto({ account_id: "acct-bravo-002", session_epoch: 1 })
        );
      }
      if (url.pathname === "/api/v1/sync/commands") {
        dispatchedAuthHeaders.push(headers.get("Authorization") ?? "");
        return jsonResponse(201, {
          operation_id: "op-a-cross-boundary",
          replayed: false,
          entity_id: "12121212-1212-4121-8121-121212121212",
          scope_id: "trip:12121212-1212-4121-8121-121212121212",
          version: 1,
          change_seq: 1,
          server_trip: makeTripDto({ id: "12121212-1212-4121-8121-121212121212", version: 1 }),
          applied_at: "2026-12-04T12:00:00Z",
        } satisfies SyncCommandResponseDto);
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB4Harness({ initialNowMs: nowMs, apiFetch });
    try {
      await h.tokenStore.setAccessToken(acctAJwt);

      // Pause Account A's pre-dispatch getAccessToken() read (the 2nd read in executeAuthorizedApiCall)
      // while Account B signs in and overwrites tokenStore with Account B's credentials!
      const origGetAccessToken = h.tokenStore.getAccessToken.bind(h.tokenStore);
      let readCount = 0;
      let pauseReached!: () => void;
      const pauseReachedPromise = new Promise<void>((r) => {
        pauseReached = r;
      });
      let resumePausedRead!: () => void;
      const resumePausedReadPromise = new Promise<void>((r) => {
        resumePausedRead = r;
      });

      h.tokenStore.getAccessToken = async () => {
        readCount += 1;
        if (readCount === 2) {
          pauseReached();
          await resumePausedReadPromise;
        }
        return origGetAccessToken();
      };

      let operationInvoked = false;
      const acctACallPromise = h.authSessionManager.executeAuthorizedApiCall((boundToken) => {
        operationInvoked = true;
        return h.apiClient.executeSyncCommand(
          {
            operation_id: "op-a-cross-boundary",
            command_type: "trip.create",
            entity_id: "12121212-1212-4121-8121-121212121212",
            base_version: 0,
            payload: { title: "Account A Private Trip", destination_summary: "Hanoi" },
            client_created_at: "2026-12-04T12:00:00Z",
            device_id: "device-alpha-2",
            sync_protocol_version: 1,
          },
          boundToken
        );
      });

      // Wait until Account A is paused right at the pre-dispatch token read
      await pauseReachedPromise;

      // Switch to Account B while Account A's token read is still pending!
      h.tokenStore.getAccessToken = origGetAccessToken;
      const switched = await h.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: acctBJwt,
          refreshToken: "rt-bravo-fresh",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(switched.outcome).toBe("ACCOUNT_SWITCHED_AND_WIPED");
      expect(await h.tokenStore.getAccessToken()).toBe(acctBJwt);

      // Resume Account A's paused token read (which now sees Account B's token in tokenStore!)
      resumePausedRead();
      const outcome = await acctACallPromise;

      // CRITICAL: Account A's stale call MUST be rejected BEFORE dispatch -> zero HTTP traffic!
      expect(outcome).toEqual({ ok: false, outcome: "STALE_SESSION" });
      expect(operationInvoked).toBe(false);
      expect(dispatchedAuthHeaders).toHaveLength(0);
    } finally {
      await h.cleanup();
    }
  });

  it("P1 regression: delayed Account A logout and revoke-all resuming after Account B sign-in never wipe Account B", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const acctAJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600, "sub-alpha", "sid-alpha-1");
    const acctBJwt = makeJwtWithExp(Math.floor(nowMs / 1000) + 3600, "sub-bravo", "sid-bravo-1");

    // --- 2A: Paused logoutCurrentDevice() on Account A resumes AFTER Account B signs in ---
    let revokeStarted!: () => void;
    const revokeStartedPromise = new Promise<void>((r) => {
      revokeStarted = r;
    });
    let releaseRevoke!: (resp: Response) => void;
    const seenRevokeAuth: string[] = [];

    const apiFetchLogout = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, headers } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/sessions/current/revoke") {
        seenRevokeAuth.push(headers.get("Authorization") ?? "");
        revokeStarted();
        return new Promise<Response>((resolve) => {
          releaseRevoke = resolve;
        });
      }
      if (url.pathname === "/api/v1/account/bootstrap") {
        return jsonResponse(
          200,
          makeBootstrapDto({ account_id: "acct-bravo-002", session_epoch: 1 })
        );
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const authFetchLogout = jest.fn(async () => new Response(null, { status: 204 })) as unknown as typeof fetch;

    const hA = await createB4Harness({
      initialNowMs: nowMs,
      apiFetch: apiFetchLogout,
      authFetch: authFetchLogout,
    });
    try {
      await hA.tokenStore.setAccessToken(acctAJwt);

      // Start Account A's logout -> pauses inside remote current/revoke
      const delayedLogoutPromise = hA.authSessionManager.logoutCurrentDevice();
      await revokeStartedPromise;
      expect(seenRevokeAuth).toEqual([`Bearer ${acctAJwt}`]);

      // Account B signs in while Account A's logout is paused!
      const switched = await hA.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: acctBJwt,
          refreshToken: "rt-bravo-active",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });
      expect(switched.outcome).toBe("ACCOUNT_SWITCHED_AND_WIPED");

      // Resume Account A's delayed logout -> MUST NOT wipe Account B!
      releaseRevoke(
        jsonResponse(200, {
          session_id: "sess-internal-1",
          status: "REVOKED",
          revoked_at: "2026-12-04T12:00:05Z",
        })
      );
      await delayedLogoutPromise;

      expect(hA.wipeCalls).toEqual([
        { targetAccountId: "acct-alpha-001", reason: "ACCOUNT_SWITCH" },
      ]);
      expect(await hA.tokenStore.getActiveAccountId()).toBe("acct-bravo-002");
      expect(await hA.tokenStore.getAccessToken()).toBe(acctBJwt);
      expect(await hA.tokenStore.getRefreshToken()).toBe("rt-bravo-active");
      expect(await hA.authSessionManager.isProtectedDataLocked()).toBe(false);
    } finally {
      await hA.cleanup();
    }

    // --- 2B: Paused revokeAllSessionsAndLogout() on Account A resumes AFTER Account B signs in ---
    let signOutStarted!: () => void;
    const signOutStartedPromise = new Promise<void>((r) => {
      signOutStarted = r;
    });
    let releaseSignOut!: (resp: Response) => void;

    const apiFetchRevokeAll = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/account/sessions/revoke-all") {
        return jsonResponse(200, {
          session_epoch: 2,
          revoked_before_utc: "2026-12-04T12:00:00Z",
          revoked_count: 1,
        });
      }
      if (url.pathname === "/api/v1/account/bootstrap") {
        return jsonResponse(
          200,
          makeBootstrapDto({ account_id: "acct-bravo-002", session_epoch: 1 })
        );
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const authFetchRevokeAll = jest.fn(async () => {
      signOutStarted();
      return new Promise<Response>((resolve) => {
        releaseSignOut = resolve;
      });
    }) as unknown as typeof fetch;

    const hB = await createB4Harness({
      initialNowMs: nowMs,
      apiFetch: apiFetchRevokeAll,
      authFetch: authFetchRevokeAll,
    });
    try {
      await hB.tokenStore.setAccessToken(acctAJwt);

      const delayedRevokeAllPromise = hB.authSessionManager.revokeAllSessionsAndLogout();
      await signOutStartedPromise;

      await hB.authSessionManager.completeSignInBootstrap({
        tokens: {
          accessToken: acctBJwt,
          refreshToken: "rt-bravo-active-2",
          tokenType: "bearer",
          expiresIn: 3600,
          expiresAtEpochSec: Math.floor(nowMs / 1000) + 3600,
        },
      });

      releaseSignOut(new Response(null, { status: 204 }));
      const revokeAllOutcome = await delayedRevokeAllPromise;

      expect(revokeAllOutcome).toEqual({ status: "STALE_SESSION" });
      expect(hB.wipeCalls).toEqual([
        { targetAccountId: "acct-alpha-001", reason: "ACCOUNT_SWITCH" },
      ]);
      expect(await hB.tokenStore.getActiveAccountId()).toBe("acct-bravo-002");
      expect(await hB.tokenStore.getAccessToken()).toBe(acctBJwt);
      expect(await hB.tokenStore.getRefreshToken()).toBe("rt-bravo-active-2");
    } finally {
      await hB.cleanup();
    }
  });

  it("P2 regression: upfront logout cleanup journal closes crash windows both before and after data wipe and recovers both phases on startup", async () => {
    const nowMs = Date.parse("2026-12-04T12:00:00Z");
    const apiFetchNoop = jest.fn(async () =>
      jsonResponse(200, {
        session_id: "sess-internal-1",
        status: "REVOKED",
        revoked_at: "2026-12-04T12:00:00Z",
      })
    ) as unknown as typeof fetch;
    const authFetchNoop = jest.fn(async () => new Response(null, { status: 204 })) as unknown as typeof fetch;

    // --- 3A: Crash RIGHT AFTER onWipeAccountData clears pending_wipe_journal.json, BEFORE clearSessionTokens() ---
    const hPostWipeCrash = await createB4Harness({
      initialNowMs: nowMs,
      apiFetch: apiFetchNoop,
      authFetch: authFetchNoop,
    });
    try {
      let crashAfterDataWipe!: () => void;
      const crashedPromise = new Promise<void>((r) => {
        crashAfterDataWipe = r;
      });
      const origClearSessionTokens = hPostWipeCrash.tokenStore.clearSessionTokens.bind(
        hPostWipeCrash.tokenStore
      );
      hPostWipeCrash.tokenStore.clearSessionTokens = () => {
        // Simulate SIGKILL right after onWipeAccountData finished & cleared its wipe journal!
        crashAfterDataWipe();
        return new Promise<void>(() => {
          // Process dies here before deleting any credentials.
        });
      };

      void hPostWipeCrash.authSessionManager.logoutCurrentDevice();
      await crashedPromise;

      // Restore tokenStore for the cold-restarted process
      hPostWipeCrash.tokenStore.clearSessionTokens = origClearSessionTokens;

      // Verify state left on disk: pending_credential_cleanup.json IS ALREADY ON DISK,
      // while all 3 credentials are still persisted in SecureTokenStore!
      const cleanupRead = await readPendingCredentialCleanupFailClosed(hPostWipeCrash.fileSystem);
      expect(cleanupRead.pending).toBe(true);
      expect(cleanupRead.marker?.target_account_id).toBe(hPostWipeCrash.accountId);
      expect(await hPostWipeCrash.tokenStore.getAccessToken()).not.toBeNull();
      expect(await hPostWipeCrash.tokenStore.getRefreshToken()).not.toBeNull();

      // Cold restart with SecureStore still failing -> MUST stay LOCKED (never READY!)
      hPostWipeCrash.secureStore.failOnDeleteKey = "tp.auth.refresh_token";
      let openedWhileBlocked = false;
      const bootBlocked = await runFailClosedBootstrap({
        fileSystem: hPostWipeCrash.fileSystem,
        keyVault: hPostWipeCrash.keyVault,
        tokenStore: hPostWipeCrash.tokenStore,
        openProtectedStorage: async () => {
          openedWhileBlocked = true;
        },
      });
      expect(bootBlocked.status).toBe("LOCKED_REAUTH_REQUIRED");
      expect(openedWhileBlocked).toBe(false);

      // Cold restart once SecureStore works -> recovers credential deletion & clears marker!
      hPostWipeCrash.secureStore.failOnDeleteKey = null;
      const bootClean = await runFailClosedBootstrap({
        fileSystem: hPostWipeCrash.fileSystem,
        keyVault: hPostWipeCrash.keyVault,
        tokenStore: hPostWipeCrash.tokenStore,
      });
      expect(bootClean.status).toBe("READY");
      expect(bootClean.pendingCredentialCleanupAttempted).toBe(true);
      expect(bootClean.pendingCredentialCleanupSucceeded).toBe(true);
      expect(await hPostWipeCrash.tokenStore.getAccessToken()).toBeNull();
      expect(await hPostWipeCrash.tokenStore.getRefreshToken()).toBeNull();
      expect(await hPostWipeCrash.tokenStore.getActiveAccountId()).toBeNull();
      expect((await readPendingCredentialCleanupFailClosed(hPostWipeCrash.fileSystem)).pending).toBe(
        false
      );
    } finally {
      await hPostWipeCrash.cleanup();
    }

    // --- 3B: Crash RIGHT AFTER pending_credential_cleanup.json is written, BEFORE onWipeAccountData starts ---
    const hPreWipeCrash = await createB4Harness({
      initialNowMs: nowMs,
      apiFetch: apiFetchNoop,
      authFetch: authFetchNoop,
    });
    try {
      // Write an encrypted blob so vault dir + scope DEK + account KEK + dbkey all exist on disk!
      await hPreWipeCrash.vault.writeEncryptedBlob({
        scopeId: "trip:13131313-1313-4131-8131-131313131313",
        keyEpoch: 1,
        documentId: "pre-crash-blob",
        content: new Uint8Array([9, 8, 7, 6]),
      });
      expect((await hPreWipeCrash.keyVault.listKeys()).some((k) => k.includes(hPreWipeCrash.vault.accountHash))).toBe(true);
      expect((await hPreWipeCrash.fileSystem.getInfoAsync(hPreWipeCrash.vault.accountRootUri)).exists).toBe(true);

      let crashBeforeWipe!: () => void;
      const preWipeCrashed = new Promise<void>((r) => {
        crashBeforeWipe = r;
      });

      const crashedManager = new AuthSessionManager({
        authClient: hPreWipeCrash.authClient,
        apiClient: hPreWipeCrash.apiClient,
        tokenStore: hPreWipeCrash.tokenStore,
        fileSystem: hPreWipeCrash.fileSystem,
        nowMs: () => nowMs,
        generateNonceHex: () => "deadbeef01",
        getKnownAccountContext: async () => ({ accountId: hPreWipeCrash.accountId, sessionEpoch: 1 }),
        onLockProtectedData: () => undefined,
        onWipeAccountData: () => {
          // Simulate SIGKILL right AFTER pending_credential_cleanup.json persisted, BEFORE wipe starts!
          crashBeforeWipe();
          return new Promise<void>(() => {
            // Process dies before destroying any keys, files, or tokens.
          });
        },
      });

      void crashedManager.logoutCurrentDevice();
      await preWipeCrashed;

      // Verify BOTH account data AND credentials are still present on disk while cleanup intent IS durable!
      const intent = await readPendingCredentialCleanupFailClosed(hPreWipeCrash.fileSystem);
      expect(intent.pending).toBe(true);
      expect(intent.marker?.target_account_id).toBe(hPreWipeCrash.accountId);
      expect((await hPreWipeCrash.keyVault.listKeys()).some((k) => k.includes(hPreWipeCrash.vault.accountHash))).toBe(true);
      expect(await hPreWipeCrash.tokenStore.getAccessToken()).not.toBeNull();

      // Cold restart runFailClosedBootstrap() MUST recover BOTH Phase 1 (keys + vault files) AND Phase 2 (tokens)!
      const recovered = await runFailClosedBootstrap({
        fileSystem: hPreWipeCrash.fileSystem,
        keyVault: hPreWipeCrash.keyVault,
        tokenStore: hPreWipeCrash.tokenStore,
      });
      expect(recovered.status).toBe("READY");
      expect(recovered.pendingCredentialCleanupAttempted).toBe(true);
      expect(recovered.pendingCredentialCleanupSucceeded).toBe(true);
      expect((await hPreWipeCrash.keyVault.listKeys()).filter((k) => k.includes(hPreWipeCrash.vault.accountHash))).toHaveLength(0);
      expect((await hPreWipeCrash.fileSystem.getInfoAsync(hPreWipeCrash.vault.accountRootUri)).exists).toBe(false);
      expect((await hPreWipeCrash.fileSystem.getInfoAsync(hPreWipeCrash.vault.cacheDirUri)).exists).toBe(false);
      expect(await hPreWipeCrash.tokenStore.getAccessToken()).toBeNull();
      expect(await hPreWipeCrash.tokenStore.getRefreshToken()).toBeNull();
      expect(await hPreWipeCrash.tokenStore.getActiveAccountId()).toBeNull();
      expect((await readPendingCredentialCleanupFailClosed(hPreWipeCrash.fileSystem)).pending).toBe(false);
    } finally {
      await hPreWipeCrash.cleanup();
    }
  });
});
