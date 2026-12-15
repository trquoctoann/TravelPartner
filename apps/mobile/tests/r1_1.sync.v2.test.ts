import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { RouteDomainErrorTs } from "@/domain/route";
import { createTravelPartnerApiClient } from "@/platform/api/client";
import type {
  BootstrapAccountResponseDto,
  SyncChangesResponseDto,
  SyncCommandResponseDto,
  SyncSnapshotResponseDto,
  TripResponseDto,
} from "@/platform/api/errors";
import { SupabaseAuthClient } from "@/platform/auth/authClient";
import { AuthSessionManager } from "@/platform/auth/sessionManager";
import type {
  AeadCipherPort,
  ExpoFileInfo,
  ExpoFileSystemPort,
  SecureStoreModulePort,
} from "@/platform/security/contracts";
import { EncryptedAccountVault } from "@/platform/security/encryptedVault";
import { ExpoSecureStoreKeyVault } from "@/platform/security/keyVault";
import { SecureTokenStore } from "@/platform/security/tokenStore";
import {
  compareCursor,
  computeSnapshotChecksumV2,
  isNonZeroBareV1Cursor,
  isValidCursor,
  isValidCursorForProtocol,
  isValidV2Cursor,
  SyncChecksumError,
  tripScopeId,
  ZERO_CURSOR,
  ZERO_CURSOR_V2,
} from "@/platform/sync/cursor";
import {
  evaluateOfflineCandidateRouteStructureChange,
  evaluateOfflineTripPlanStructureChange,
} from "@/platform/sync/offlineStructure";
import { SyncCoordinator } from "@/platform/sync/syncCoordinator";
import {
  LOCAL_ACCOUNT_SCHEMA_VERSION,
  SyncStore,
  TripStateGuardError,
} from "@/platform/sync/syncStore";

import {
  assertOfflineFinalizationAndQueuedEditConvergeOnBackend,
  assertTransitSelectAndStructureConvergeOnBackend,
} from "./helpers/backendCommandValidator";
import { RealSqliteBridgeAdapter } from "./helpers/realSqliteAdapter";

const LEGACY_V1_SCHEMA_STATEMENTS = [
  `CREATE TABLE account_profile (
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
  `CREATE TABLE sync_meta (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL
  )`,
  `CREATE TABLE entitlement_scopes (
    scope_id TEXT PRIMARY KEY NOT NULL,
    scope_version INTEGER NOT NULL,
    key_epoch INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'REVOKED')),
    key_locked INTEGER NOT NULL DEFAULT 0 CHECK (key_locked IN (0, 1)),
    updated_at TEXT NOT NULL
  )`,
  `CREATE TABLE server_trips (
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
  `CREATE TABLE pending_operations (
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
  `CREATE TABLE sync_conflicts (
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
  `CREATE TABLE staging_snapshot_trips (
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
  `PRAGMA user_version = 1`,
];

async function initLegacyV1Database(db: RealSqliteBridgeAdapter): Promise<void> {
  await db.withTransactionAsync(async (tx) => {
    for (const stmt of LEGACY_V1_SCHEMA_STATEMENTS) {
      await tx.runAsync(stmt);
    }
  });
}

function makeJwt(expEpochSec: number): string {
  const header = Buffer.from(JSON.stringify({ alg: "ES256", typ: "JWT" })).toString("base64url");
  const payload = Buffer.from(
    JSON.stringify({
      iss: "https://proj.supabase.co/auth/v1",
      aud: "authenticated",
      role: "authenticated",
      sub: "sub-b5",
      session_id: "sid-b5",
      iat: expEpochSec - 3600,
      exp: expEpochSec,
    })
  ).toString("base64url");
  return `${header}.${payload}.sig-b5`;
}

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": status >= 400 ? "application/problem+json" : "application/json",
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

async function readFetchCall(
  input: RequestInfo | URL,
  init?: RequestInit
): Promise<{ readonly url: URL; readonly bodyText: string }> {
  const url = new URL(input instanceof Request ? input.url : String(input));
  const bodyText =
    init?.body !== undefined && init.body !== null
      ? String(init.body)
      : input instanceof Request
        ? await input.clone().text()
        : "";
  return { url, bodyText };
}

function makeTripDto(overrides: Partial<TripResponseDto> = {}): TripResponseDto {
  const id = overrides.id ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    scope_id: overrides.scope_id ?? tripScopeId(id),
    mode: "SOLO",
    status: "EXPLORING",
    title: "Japan Autumn Loop",
    destination_summary: "Tokyo & Osaka",
    notes: "",
    base_currency: "JPY",
    currency_registry_version: "iso4217-subset/v1",
    expected_travelers: 2,
    start_timezone: "Asia/Tokyo",
    end_timezone: "Asia/Tokyo",
    start_at_utc: null,
    end_at_utc: null,
    version: 1,
    deleted_at: null,
    created_at: "2026-12-08T09:00:00Z",
    updated_at: "2026-12-08T09:00:00Z",
    ...overrides,
  };
}

function makeWireRoute(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const id = (overrides.id as string | undefined) ?? "33333333-3333-4333-8333-333333333333";
  const tripId = (overrides.trip_id as string | undefined) ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    trip_id: tripId,
    scope_id: tripScopeId(tripId),
    title: "Classic Golden Route",
    notes: "",
    is_anchor: true,
    total_days: 5,
    expected_travelers: 2,
    start_boundary: { location_code: "HAN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    end_boundary: { location_code: "HAN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
    day_budget_contexts: [
      [1, "s1"],
      [2, "s1"],
      [3, "s2"],
      [4, "s2"],
      [5, "s2"],
    ],
    displaced_transits_needs_review: [],
    source_plan_revision_id: null,
    main_stops: [
      {
        stop_key: "s1",
        position: 0,
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 2,
        estimated_minor: "80000",
        overlap_lodging_minor: "0",
        spend_tier: "MID",
        notes: "",
      },
      {
        stop_key: "s2",
        position: 1,
        city_code: "OSA",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        nights: 2,
        estimated_minor: "60000",
        overlap_lodging_minor: "0",
        spend_tier: "MID",
        notes: "",
      },
    ],
    transits: [
      {
        transit_key: "ct-1",
        position: 0,
        from_stop_key: "s1",
        to_stop_key: "s2",
        status: "SPECIFIED",
        options: [],
        selected_option_id: null,
        estimated_minor: "25000",
        estimated_duration_minutes: 150,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      },
    ],
    day_trips: [],
    cost_lines: [],
    version: 1,
    deleted_at: null,
    created_at: "2026-12-08T09:00:00Z",
    updated_at: "2026-12-08T09:00:00Z",
    ...overrides,
  };
}

function makeWirePlan(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const id = (overrides.id as string | undefined) ?? "55555555-5555-4555-8555-555555555555";
  const tripId = (overrides.trip_id as string | undefined) ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    trip_id: tripId,
    scope_id: tripScopeId(tripId),
    plan_revision: 1,
    plan_revision_id: "rev-1",
    rule_set_version: "route-rules/v1",
    total_days: 5,
    expected_travelers: 2,
    start_boundary: null,
    end_boundary: null,
    day_budget_contexts: [],
    wishlist_place_ids: [],
    bookings: [],
    schedule_items: [],
    materialized_events: [],
    source_candidate_route_id: "33333333-3333-4333-8333-333333333333",
    legs: [
      {
        leg_key: "l1",
        position: 0,
        city_code: "TYO",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 1,
        end_day: 3,
        nights: 2,
        requires_lodging: true,
        started: false,
        estimated_minor: "80000",
        source_stop_key: "s1",
      },
      {
        leg_key: "l2",
        position: 1,
        city_code: "OSA",
        country_code: "JP",
        timezone: "Asia/Tokyo",
        start_day: 3,
        end_day: 5,
        nights: 2,
        requires_lodging: true,
        started: false,
        estimated_minor: "60000",
        source_stop_key: "s2",
      },
    ],
    inter_leg_transits: [
      {
        transit_key: "tr-1",
        position: 0,
        from_leg_key: "l1",
        to_leg_key: "l2",
        status: "SPECIFIED",
        options: [],
        selected_option_id: null,
        overnight_kind: "NONE",
        overnight_nights: 0,
        departure_day: 3,
        departure_minute_of_day: null,
        started: false,
        estimated_minor: "25000",
        estimated_duration_minutes: 150,
        included_in_main_ticket: false,
      },
    ],
    boundary_transits: [],
    day_trips: [],
    needs_review: [],
    created_at: "2026-12-08T09:00:00Z",
    updated_at: "2026-12-08T09:00:00Z",
    ...overrides,
  };
}

function makeWireBudget(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const id = (overrides.id as string | undefined) ?? "66666666-6666-4666-8666-666666666666";
  const tripId = (overrides.trip_id as string | undefined) ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    trip_id: tripId,
    scope_id: tripScopeId(tripId),
    trip_currency: "JPY",
    currency_registry_version: "iso4217-subset/v1",
    initial_target_budget_status: "SET",
    initial_target_budget_minor: "165000",
    forecast_revision: 1,
    version: 1,
    created_at: "2026-12-08T09:00:00Z",
    updated_at: "2026-12-08T09:00:00Z",
    ...overrides,
  };
}

function makeWirePlace(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "77777777-7777-4777-8777-777777777777",
    display_name: "Phở Bát Đàn",
    native_name: null,
    normalized_name: "pho bat dan",
    city: "Hà Nội",
    city_key: "ha noi",
    country_code: "VN",
    iana_timezone: "Asia/Ho_Chi_Minh",
    address: "49 Bat Dan",
    category: "FOOD",
    latitude: "21.033781",
    longitude: "105.84713",
    source_type: "MANUAL_USER",
    source_ref: null,
    attribution_text: "",
    is_verified: false,
    opening_hours: null,
    observed_at_utc: "2026-12-08T09:00:00Z",
    expires_at_utc: null,
    notes: "Unverified",
    version: 1,
    deleted_at: null,
    created_at: "2026-12-08T09:00:00Z",
    updated_at: "2026-12-08T09:00:00Z",
    ...overrides,
  };
}

function makeWireWishlist(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const tripId = (overrides.trip_id as string | undefined) ?? "11111111-1111-4111-8111-111111111111";
  return {
    id: "88888888-8888-4888-8888-888888888888",
    trip_id: tripId,
    scope_id: tripScopeId(tripId),
    place_id: "77777777-7777-4777-8777-777777777777",
    city_key: "ha noi",
    priority: "MUST_GO",
    leg_assignments: {},
    opening_hours_override: null,
    notes: "",
    version: 1,
    deleted_at: null,
    created_at: "2026-12-08T09:00:00Z",
    updated_at: "2026-12-08T09:00:00Z",
    ...overrides,
  };
}

class MemorySecureStore implements SecureStoreModulePort {
  readonly WHEN_UNLOCKED_THIS_DEVICE_ONLY = 6;
  readonly map = new Map<string, string>();
  async isAvailableAsync(): Promise<boolean> {
    return true;
  }
  async getItemAsync(key: string): Promise<string | null> {
    return this.map.get(key) ?? null;
  }
  async setItemAsync(key: string, value: string): Promise<void> {
    this.map.set(key, value);
  }
  async deleteItemAsync(key: string): Promise<void> {
    this.map.delete(key);
  }
}

class MemoryFs implements ExpoFileSystemPort {
  readonly documentDirectory = "file:///b5-docs/";
  readonly files = new Map<string, string>();
  readonly dirs = new Set<string>(["file:///b5-docs"]);
  private norm(u: string): string {
    return u.replace(/\/+$/, "");
  }
  async getInfoAsync(uri: string): Promise<ExpoFileInfo> {
    const k = this.norm(uri);
    if (this.files.has(k)) return { exists: true, isDirectory: false };
    if (this.dirs.has(k)) return { exists: true, isDirectory: true };
    return { exists: false, isDirectory: false };
  }
  async makeDirectoryAsync(uri: string): Promise<void> {
    this.dirs.add(this.norm(uri));
  }
  async readAsStringAsync(uri: string): Promise<string> {
    const v = this.files.get(this.norm(uri));
    if (v === undefined) throw new Error(`ENOENT: ${uri}`);
    return v;
  }
  async writeAsStringAsync(uri: string, contents: string): Promise<void> {
    this.files.set(this.norm(uri), contents);
  }
  async moveAsync(options: { from: string; to: string }): Promise<void> {
    const v = await this.readAsStringAsync(options.from);
    this.files.set(this.norm(options.to), v);
    this.files.delete(this.norm(options.from));
  }
  async deleteAsync(uri: string): Promise<void> {
    const k = this.norm(uri);
    this.files.delete(k);
    this.dirs.delete(k);
  }
  async readDirectoryAsync(uri: string): Promise<string[]> {
    const prefix = `${this.norm(uri)}/`;
    const names = new Set<string>();
    for (const f of this.files.keys()) {
      if (f.startsWith(prefix)) names.add(f.slice(prefix.length).split("/")[0]!);
    }
    return [...names];
  }
}

class NodeCipher implements AeadCipherPort {
  async randomBytes(length: number): Promise<Uint8Array> {
    return new Uint8Array(crypto.randomBytes(length));
  }
  sha256Hex(data: Uint8Array | string): string {
    return crypto.createHash("sha256").update(data).digest("hex");
  }
  async encryptAes256Gcm(key: Uint8Array, pt: Uint8Array, aad: string): Promise<Uint8Array> {
    const iv = crypto.randomBytes(12);
    const c = crypto.createCipheriv("aes-256-gcm", Buffer.from(key), iv);
    c.setAAD(Buffer.from(aad, "utf8"));
    const ct = Buffer.concat([c.update(Buffer.from(pt)), c.final()]);
    return new Uint8Array(Buffer.concat([iv, ct, c.getAuthTag()]));
  }
  async decryptAes256Gcm(key: Uint8Array, env: Uint8Array, aad: string): Promise<Uint8Array> {
    const buf = Buffer.from(env);
    const d = crypto.createDecipheriv("aes-256-gcm", Buffer.from(key), buf.subarray(0, 12));
    d.setAAD(Buffer.from(aad, "utf8"));
    d.setAuthTag(buf.subarray(buf.length - 16));
    return new Uint8Array(Buffer.concat([d.update(buf.subarray(12, buf.length - 16)), d.final()]));
  }
}

async function createB5Harness(opts: {
  readonly apiFetch: typeof fetch;
  readonly seedLegacyV1?: (db: RealSqliteBridgeAdapter) => Promise<void>;
  readonly onScopeRevokedHook?: (scopeId: string) => Promise<void> | void;
}) {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b5-sync-v2-"));
  const dbPath = path.join(tmpDir, "account.db");
  const accountId = "acct-b5-001";
  const nowMs = Date.parse("2026-12-08T10:00:00Z");

  const secureStore = new MemorySecureStore();
  const fileSystem = new MemoryFs();
  const cipher = new NodeCipher();
  const keyVault = new ExpoSecureStoreKeyVault(secureStore);
  const tokenStore = new SecureTokenStore(secureStore);
  const vault = new EncryptedAccountVault(fileSystem, accountId, keyVault, cipher);
  await vault.unlock();
  await vault.getOrCreateSqlCipherKeyHex();

  const db = await RealSqliteBridgeAdapter.open(dbPath);
  try {
    if (opts.seedLegacyV1) {
      await initLegacyV1Database(db);
      await opts.seedLegacyV1(db);
    }
    const store = new SyncStore(db);
    await store.initialize();

    const bootstrap: BootstrapAccountResponseDto = {
      account_id: accountId,
      display_name: "Traveler B5",
      preferred_locale: "en",
      preferred_currency: "JPY",
      home_timezone: "Asia/Tokyo",
      status: "ACTIVE",
      session_epoch: 1,
      current_session_id: "sess-b5-1",
      version: 1,
      created_at: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-08T09:00:00Z",
      created: false,
    };
    await store.saveAccountProfile(bootstrap);

    await tokenStore.setAccessToken(makeJwt(Math.floor(nowMs / 1000) + 3600));
    await tokenStore.setRefreshToken("rt-b5-1");
    await tokenStore.setActiveAccountId(accountId);
    await tokenStore.setDeviceId("device-b5-1");

    const apiClient = createTravelPartnerApiClient({
      baseUrl: "https://api.travelpartner.test",
      tokenStore,
      fetchImpl: opts.apiFetch,
    });

    const authClient = new SupabaseAuthClient({
      authBaseUrl: "https://proj.supabase.co/auth/v1",
      publishableKey: "sb_publishable_b5_test_key_123456",
      redirectUrl: "travelpartner://auth/callback",
      environment: "production",
      fetchImpl: (jest.fn(async () => jsonResponse(500, {})) as unknown as typeof fetch),
    });

    const authSessionManager = new AuthSessionManager({
      authClient,
      apiClient,
      tokenStore,
      fileSystem,
      nowMs: () => nowMs,
      getKnownAccountContext: async () => ({ accountId, sessionEpoch: 1 }),
      onLockProtectedData: async () => undefined,
      onWipeAccountData: async () => undefined,
      onAccountSessionReady: async () => undefined,
    });

    const coordinator = new SyncCoordinator({
      apiClient,
      authSessionManager,
      store,
      deviceId: "device-b5-1",
      protocolVersion: 2,
      nowMs: () => nowMs,
      jitterRandom: () => 0.5,
      onScopeRevoked: async (scopeId) => {
        await opts.onScopeRevokedHook?.(scopeId);
        if (vault.isUnlocked()) {
          await vault.wipeScope(scopeId);
        }
      },
    });

    return {
      tmpDir,
      dbPath,
      db,
      store,
      vault,
      apiClient,
      authSessionManager,
      coordinator,
      cleanup: async () => {
        await db.closeAsync();
        fs.rmSync(tmpDir, { recursive: true, force: true });
      },
    };
  } catch (error) {
    await db.closeAsync();
    fs.rmSync(tmpDir, { recursive: true, force: true });
    throw error;
  }
}

describe("R1.1-B5 Sync v2 protocol, JCS parity, offline structural preview, and SQLCipher v1->v2", () => {
  it("matches FastAPI compute_snapshot_checksum_v2 and structural preview_input_hash byte-for-byte", () => {
    // Cursors (v1 bare vs v2 prefixed + silent-skip guard helper)
    expect(isValidV2Cursor(ZERO_CURSOR_V2)).toBe(true);
    expect(isValidV2Cursor("v2:9001:42")).toBe(true);
    expect(isValidV2Cursor("9001:42")).toBe(false);
    expect(isValidCursor("v2:9001:42")).toBe(true);
    expect(isValidCursorForProtocol("v2:9001:42", 2)).toBe(true);
    expect(isValidCursorForProtocol("v2:9001:42", 1)).toBe(false);
    expect(isValidCursorForProtocol("0:0", 2)).toBe(true);
    expect(isNonZeroBareV1Cursor("0:0")).toBe(false);
    expect(isNonZeroBareV1Cursor("500:10")).toBe(true);
    expect(isNonZeroBareV1Cursor("v2:500:10")).toBe(false);
    expect(compareCursor("v2:10:2", "v2:10:10")).toBe(-1);
    expect(compareCursor("v2:10:10", "10:10")).toBe(0);

    // Golden SHA-256 generated directly by backend compute_snapshot_checksum_v2 over all 6 entity types
    const expectedSnapshotV2Sha256 =
      "17a36415c22e47df5a9b5c92cd61eb11ed1b318527a5fc434d1480b354e677cf";

    const computedSnap = computeSnapshotChecksumV2({
      snapshot_cursor: "v2:9001:42",
      authorized_scopes: [
        {
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          scope_version: 2,
          key_epoch: 1,
        },
      ],
      items: [
        {
          id: "11111111-1111-4111-8111-111111111111",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          mode: "SOLO",
          status: "PLANNING",
          title: "Chuyến đi Đà Lạt 🏔️",
          destination_summary: "Tokyo & Kyoto",
          notes: "Cà phê sáng & 東京",
          base_currency: "JPY",
          currency_registry_version: "iso4217-subset/v1",
          expected_travelers: 2,
          start_timezone: "Asia/Tokyo",
          end_timezone: "Asia/Tokyo",
          start_at_utc: "2026-11-01T00:00:00Z",
          end_at_utc: "2026-11-06T00:00:00Z",
          version: 3,
          deleted_at: null,
          created_at: "2026-12-04T09:00:00Z",
          updated_at: "2026-12-04T10:30:00Z",
        },
      ],
      tombstones: [
        {
          id: "22222222-2222-4222-8222-222222222222",
          scope_id: "trip:22222222-2222-4222-8222-222222222222",
          version: 4,
          deleted_at: "2026-12-04T11:00:00Z",
          updated_at: "2026-12-04T11:00:00Z",
        },
      ],
      candidate_routes: [
        {
          id: "33333333-3333-4333-8333-333333333333",
          trip_id: "11111111-1111-4111-8111-111111111111",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          title: "Option A",
          notes: "",
          is_anchor: true,
          total_days: 6,
          expected_travelers: 2,
          start_boundary: {
            location_code: "HAN",
            country_code: "VN",
            timezone: "Asia/Ho_Chi_Minh",
          },
          end_boundary: {
            location_code: "HAN",
            country_code: "VN",
            timezone: "Asia/Ho_Chi_Minh",
          },
          day_budget_contexts: [
            [1, "s1"],
            [2, "s1"],
            [3, "s1"],
            [4, "s2"],
            [5, "s2"],
            [6, "s2"],
          ],
          displaced_transits_needs_review: [],
          source_plan_revision_id: null,
          main_stops: [
            {
              stop_key: "s1",
              position: 0,
              city_code: "TYO",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              nights: 3,
              estimated_minor: "90000",
              overlap_lodging_minor: "0",
              spend_tier: "MID",
              notes: "",
            },
          ],
          transits: [],
          day_trips: [],
          cost_lines: [],
          version: 2,
          deleted_at: null,
          created_at: "2026-12-04T09:00:00Z",
          updated_at: "2026-12-04T09:30:00Z",
        },
      ],
      candidate_route_tombstones: [
        {
          id: "44444444-4444-4444-8444-444444444444",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          version: 2,
          deleted_at: "2026-12-04T10:00:00Z",
          updated_at: "2026-12-04T10:00:00Z",
        },
      ],
      trip_plans: [
        {
          id: "55555555-5555-4555-8555-555555555555",
          trip_id: "11111111-1111-4111-8111-111111111111",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          plan_revision: 1,
          plan_revision_id: "rev-1",
          rule_set_version: "route-rules/v1",
          total_days: 6,
          expected_travelers: 2,
          legs: [],
          inter_leg_transits: [],
          boundary_transits: [],
          day_trips: [],
          needs_review: [],
          bookings: [],
          schedule_items: [],
          materialized_events: [],
          created_at: "2026-12-04T09:00:00Z",
          updated_at: "2026-12-04T09:30:00Z",
        },
      ],
      trip_budgets: [
        {
          id: "66666666-6666-4666-8666-666666666666",
          trip_id: "11111111-1111-4111-8111-111111111111",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          trip_currency: "JPY",
          currency_registry_version: "iso4217-subset/v1",
          initial_target_budget_status: "SET",
          initial_target_budget_minor: "150000",
          forecast_revision: 1,
          version: 1,
          created_at: "2026-12-04T09:00:00Z",
          updated_at: "2026-12-04T09:30:00Z",
        },
      ],
      places: [
        {
          id: "77777777-7777-4777-8777-777777777777",
          display_name: "Phở Bát Đàn",
          native_name: null,
          normalized_name: "pho bat dan",
          city: "Hà Nội",
          city_key: "ha noi",
          country_code: "VN",
          iana_timezone: "Asia/Ho_Chi_Minh",
          address: "49 Bat Dan",
          category: "FOOD",
          latitude: "21.033781",
          longitude: "105.84713",
          source_type: "MANUAL_USER",
          source_ref: null,
          attribution_text: "",
          is_verified: false,
          opening_hours: null,
          observed_at_utc: "2026-12-04T09:00:00Z",
          expires_at_utc: null,
          notes: "Unverified",
          version: 1,
          deleted_at: null,
          created_at: "2026-12-04T09:00:00Z",
          updated_at: "2026-12-04T09:00:00Z",
        },
      ],
      wishlist_items: [
        {
          id: "88888888-8888-4888-8888-888888888888",
          trip_id: "11111111-1111-4111-8111-111111111111",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          place_id: "77777777-7777-4777-8777-777777777777",
          city_key: "ha noi",
          priority: "MUST_GO",
          leg_assignments: {},
          opening_hours_override: null,
          notes: "",
          version: 1,
          deleted_at: null,
          created_at: "2026-12-04T09:00:00Z",
          updated_at: "2026-12-04T09:00:00Z",
        },
      ],
      wishlist_item_tombstones: [
        {
          id: "99999999-9999-4999-8999-999999999999",
          scope_id: "trip:11111111-1111-4111-8111-111111111111",
          version: 2,
          deleted_at: "2026-12-04T10:30:00Z",
          updated_at: "2026-12-04T10:30:00Z",
        },
      ],
    });
    expect(computedSnap).toBe(expectedSnapshotV2Sha256);

    // Golden structural preview_input_hash parity against backend Python domain
    const routeEval = evaluateOfflineCandidateRouteStructureChange({
      wireRoute: makeWireRoute(),
      tripCurrency: "JPY",
      wireCommand: {
        type: "CandidateInsertStop",
        insert_index: 1,
        stop: {
          stop_key: "s3",
          city_code: "KYT",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          nights: 0,
          estimated_minor: "10000",
        },
      },
      wireDecisions: {
        transit_data_actions: [["ct-1", "KEEP_IN_NEEDS_REVIEW"]],
        day_trip_actions: [],
        confirm_adjacent_city_merge: false,
      },
      nowUtcIso: "2026-12-08T10:00:00Z",
    });
    expect(routeEval.preview.preview_input_hash).toBe(
      "738a69bcfd35477516da015ba79955488b948e15942f86f0310bafdf80bd0bc7"
    );
    expect(routeEval.commandPayload.preview_token).toBeNull();

    const planEval = evaluateOfflineTripPlanStructureChange({
      wirePlan: makeWirePlan(),
      tripState: "PLANNING",
      wireCommand: {
        type: "InsertTripLeg",
        insert_index: 1,
        duration_strategy: "EXTEND_TRIP",
        added_days: 2,
        new_leg: {
          leg_key: "l3",
          city_code: "KYT",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 3,
          end_day: 5,
          nights: 2,
          estimated_minor: "50000",
        },
      },
      wireDecisions: {
        hard_booking_actions: [],
        transit_data_actions: [["tr-1", "KEEP_IN_NEEDS_REVIEW"]],
        day_trip_actions: [],
        confirm_adjacent_city_merge: false,
        confirm_pinned_swap: false,
        confirm_apply_with_red_conflicts: false,
      },
      nowUtcIso: "2026-12-08T10:00:00Z",
    });
    expect(planEval.preview.preview_input_hash).toBe(
      "95d3fb6397c217cc3e0a260a88002463c7700a72d95221810aa2ff7388f44668"
    );
    expect(planEval.commandPayload.preview_token).toBeNull();
  });

  it("migrates on-disk v1 SQLite atomically to v2, runs mandatory v2 snapshot before changes, and replays pre-upgrade v1 ops at protocol v1", async () => {
    const tripExisting = "11111111-1111-4111-8111-111111111111";
    const tripOfflineV1 = "22222222-2222-4222-8222-222222222222";
    const routeNewV2 = "33333333-3333-4333-8333-333333333333";

    const httpCalls: Array<{ readonly path: string; readonly query: string; readonly body?: unknown }> =
      [];

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      const parsedBody = bodyText ? JSON.parse(bodyText) : undefined;
      httpCalls.push({ path: url.pathname, query: url.search, body: parsedBody });

      if (url.pathname === "/api/v1/sync/snapshot") {
        expect(url.searchParams.get("protocol_version")).toBe("2");
        const baseSnap: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
          protocol_version: 2,
          snapshot_cursor: "v2:600:15",
          latest_control_cursor: "600:2",
          authorized_scopes: [
            { scope_id: tripScopeId(tripExisting), scope_version: 2, key_epoch: 1 },
          ],
          items: [makeTripDto({ id: tripExisting, title: "Server Trip v2", version: 2 })],
          tombstones: [],
          candidate_routes: [],
          candidate_route_tombstones: [],
          trip_plans: [],
          trip_budgets: [],
          places: [makeWirePlace()],
          wishlist_items: [makeWireWishlist({ trip_id: tripExisting })],
          wishlist_item_tombstones: [],
          generated_at: "2026-12-08T10:00:00Z",
        };
        return jsonResponse(200, {
          ...baseSnap,
          checksum_sha256: computeSnapshotChecksumV2(baseSnap),
        });
      }

      if (url.pathname === "/api/v1/sync/changes") {
        // Silent-skip defense: MUST NEVER be called with old bare v1 cursor "500:10"!
        expect(url.searchParams.get("protocol_version")).toBe("2");
        expect(url.searchParams.get("cursor")).toBe("v2:600:15");
        const resp: SyncChangesResponseDto = {
          protocol_version: 2,
          entitlement_events: [],
          next_control_cursor: "600:2",
          changes: [],
          next_cursor: "v2:600:15",
          has_more: false,
          server_time: "2026-12-08T10:00:01Z",
        };
        return jsonResponse(200, resp);
      }

      if (url.pathname === "/api/v1/sync/commands") {
        const req = parsedBody as {
          operation_id: string;
          command_type: string;
          entity_id: string;
          sync_protocol_version: number;
          base_version: number | null;
        };
        if (req.operation_id === "op-v1-lost-ack") {
          expect(req.sync_protocol_version).toBe(1);
          const ack: SyncCommandResponseDto = {
            operation_id: req.operation_id,
            replayed: true,
            entity_type: "trip",
            entity_id: tripExisting,
            scope_id: tripScopeId(tripExisting),
            version: 2,
            change_seq: 12,
            server_trip: makeTripDto({ id: tripExisting, title: "Server Trip v2", version: 2 }),
            applied_at: "2026-12-08T09:50:00Z",
          };
          return jsonResponse(200, ack);
        }
        if (req.operation_id === "op-v1-offline-create") {
          expect(req.sync_protocol_version).toBe(1);
          const created = makeTripDto({
            id: tripOfflineV1,
            title: "Pre-Upgrade Offline Create",
            version: 1,
          });
          return jsonResponse(201, {
            operation_id: req.operation_id,
            replayed: false,
            entity_type: "trip",
            entity_id: tripOfflineV1,
            scope_id: tripScopeId(tripOfflineV1),
            version: 1,
            change_seq: 16,
            server_trip: created,
            applied_at: "2026-12-08T10:00:02Z",
          } satisfies SyncCommandResponseDto);
        }
        if (req.operation_id === "op-v2-route-create") {
          expect(req.sync_protocol_version).toBe(2);
          const wireRoute = makeWireRoute({ id: routeNewV2, trip_id: tripExisting, version: 1 });
          return jsonResponse(201, {
            operation_id: req.operation_id,
            replayed: false,
            entity_type: "candidate_route",
            entity_id: routeNewV2,
            scope_id: tripScopeId(tripExisting),
            version: 1,
            change_seq: 17,
            server_trip: makeTripDto({ id: tripExisting, title: "Server Trip v2", version: 2 }),
            affected_entities: [
              {
                entity_type: "candidate_route",
                entity_id: routeNewV2,
                scope_id: tripScopeId(tripExisting),
                committed_version: 1,
                change_seq: 17,
                deleted_at: null,
                snapshot: wireRoute,
              },
            ],
            applied_at: "2026-12-08T10:00:03Z",
          } satisfies SyncCommandResponseDto);
        }
      }

      throw new Error(`Unexpected call: ${url.toString()}`);
    }) as unknown as typeof fetch;

    const h = await createB5Harness({
      apiFetch,
      seedLegacyV1: async (db) => {
        await db.withTransactionAsync(async (tx) => {
          await tx.runAsync(
            "INSERT INTO sync_meta (key, value) VALUES ('cursor', '500:10'), ('control_cursor', '500:1')"
          );
          await tx.runAsync(
            "INSERT INTO entitlement_scopes (scope_id, scope_version, key_epoch, status, key_locked, updated_at) " +
              "VALUES (?, 1, 1, 'ACTIVE', 0, '2026-12-07T00:00:00Z')",
            tripScopeId(tripExisting)
          );
          await tx.runAsync(
            "INSERT INTO server_trips (id, scope_id, mode, status, title, destination_summary, notes, " +
              "base_currency, currency_registry_version, expected_travelers, version, created_at, updated_at) " +
              "VALUES (?, ?, 'SOLO', 'EXPLORING', 'Old Title', 'Tokyo', '', 'JPY', 'iso4217-subset/v1', 2, 1, '2026-12-07T00:00:00Z', '2026-12-07T00:00:00Z')",
            tripExisting,
            tripScopeId(tripExisting)
          );
          await tx.runAsync(
            "INSERT INTO pending_operations (seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
              "VALUES (1, 'op-v1-lost-ack', ?, ?, 'trip.update', 1, ?, '2026-12-07T12:00:00Z', 'PENDING')",
            tripExisting,
            tripScopeId(tripExisting),
            JSON.stringify({ title: "Server Trip v2" })
          );
          await tx.runAsync(
            "INSERT INTO pending_operations (seq, operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
              "VALUES (2, 'op-v1-offline-create', ?, ?, 'trip.create', 0, ?, '2026-12-07T12:05:00Z', 'PENDING')",
            tripOfflineV1,
            tripScopeId(tripOfflineV1),
            JSON.stringify({
              title: "Pre-Upgrade Offline Create",
              destination_summary: "Da Nang",
            })
          );
          await tx.runAsync(
            "INSERT INTO sync_conflicts (id, operation_id, entity_id, scope_id, local_draft_json, server_snapshot_json, server_version, resolution_status, created_at) " +
              "VALUES (1, 'op-v1-old-conflict', ?, ?, ?, NULL, 2, 'RESOLVED', '2026-12-07T11:00:00Z')",
            tripExisting,
            tripScopeId(tripExisting),
            JSON.stringify({ title: "Old Conflict Draft" })
          );
        });
      },
    });

    try {
      // Verify v1 -> v2 migration preserved rows & flagged mandatory v2 snapshot resync
      expect(await h.store.getSchemaVersion()).toBe(LOCAL_ACCOUNT_SCHEMA_VERSION);
      expect(await h.store.initialize()).toBe(LOCAL_ACCOUNT_SCHEMA_VERSION); // idempotent
      expect(await h.store.getSyncProtocolMetadata()).toEqual({
        syncedProtocolVersion: 1,
        protocolUpgradeResyncRequired: true,
        cursor: "500:10",
        controlCursor: "500:1",
      });
      expect(await h.store.requiresProtocolUpgradeResync(2)).toBe(true);

      const preservedConflicts = await h.store.listConflicts({ includeResolved: true });
      expect(preservedConflicts).toHaveLength(1);
      expect(preservedConflicts[0]).toMatchObject({
        operationId: "op-v1-old-conflict",
        conflictKind: "VERSION_CONFLICT",
        entityType: "trip",
        resolutionStatus: "RESOLVED",
      });

      // Queue a new post-upgrade R1.1 operation -> must get sync_protocol_version = 2 and seq > 2
      const newOp = await h.store.queueCommand({
        operationId: "op-v2-route-create",
        commandType: "route.create",
        entityId: routeNewV2,
        scopeId: tripScopeId(tripExisting),
        baseVersion: 0,
        payload: { trip_id: tripExisting, title: "Classic Golden Route" },
        clientCreatedAtIso: "2026-12-08T09:55:00Z",
      });
      expect(newOp.syncProtocolVersion).toBe(2);
      expect(newOp.seq).toBeGreaterThan(2);

      const preSyncOps = await h.store.listAllPendingOperations();
      expect(preSyncOps.map((o) => [o.operationId, o.syncProtocolVersion])).toEqual([
        ["op-v1-lost-ack", 1],
        ["op-v1-offline-create", 1],
        ["op-v2-route-create", 2],
      ]);

      // Execute first R1.1 sync cycle
      const res = await h.coordinator.syncOnce();
      expect(res.status).toBe("OK");
      expect(res.resyncedFromSnapshot).toBe(true);
      expect(res.pushedCount).toBe(3);
      expect(res.replayedCount).toBe(1);

      // First HTTP call MUST be /api/v1/sync/snapshot?protocol_version=2 (never changes with bare v1 cursor)
      expect(httpCalls[0]?.path).toBe("/api/v1/sync/snapshot");
      expect(httpCalls[1]?.path).toBe("/api/v1/sync/changes");

      expect(await h.store.getSyncProtocolMetadata()).toEqual({
        syncedProtocolVersion: 2,
        protocolUpgradeResyncRequired: false,
        cursor: "v2:600:15",
        controlCursor: "600:2",
      });
      expect(await h.store.listPlaces()).toHaveLength(1);
      expect(await h.store.listWishlistItemsForTrip(tripExisting)).toHaveLength(1);
      expect(await h.store.listCandidateRoutesForTrip(tripExisting)).toHaveLength(1);
      expect((await h.store.getVisibleTrip(tripOfflineV1))?.syncBadge).toBe("Synced");
      expect(await h.db.integrityCheck()).toBe("ok");
    } finally {
      await h.cleanup();
    }
  });

  it("rebases multi-entity dependent ops strictly to exact committed_version on lost-ACK replay and pull-before-ACK", async () => {
    const tripId = "11111111-1111-4111-8111-111111111111";
    const planId = "55555555-5555-4555-8555-555555555555";
    const budgetId = "66666666-6666-4666-8666-666666666666";

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b5-multi-ack-"));
    const db = await RealSqliteBridgeAdapter.open(path.join(tmpDir, "account.db"));
    const store = new SyncStore(db);
    await store.initialize();

    try {
      await store.applyCommandAck({
        operationId: "seed-trip",
        committedVersion: 1,
        serverTrip: makeTripDto({ id: tripId, version: 1, status: "EXPLORING" }),
      });

      // Queue multi-entity trip.finalize_route followed by dependent ops on trip, plan, and budget
      await store.queueCommand({
        operationId: "op-finalize-lost-ack",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId: tripScopeId(tripId),
        baseVersion: 1,
        payload: { candidate_route_id: "33333333-3333-4333-8333-333333333333" },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });
      await store.queueUpdateTrip({
        operationId: "op-dep-trip",
        tripId,
        patch: { notes: "Post-finalize note" },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });
      await store.queueCommand({
        operationId: "op-dep-plan",
        commandType: "plan.boundary_transit.set",
        entityType: "trip_plan",
        entityId: planId,
        scopeId: tripScopeId(tripId),
        baseVersion: null,
        payload: { boundary_kind: "START", status: "SPECIFIED" },
        clientCreatedAtIso: "2026-12-08T10:02:00Z",
      });
      await store.queueCommand({
        operationId: "op-dep-budget",
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budgetId,
        scopeId: tripScopeId(tripId),
        baseVersion: null,
        payload: { estimate_key: "e1" },
        clientCreatedAtIso: "2026-12-08T10:03:00Z",
      });

      // Per-trip barrier: ONLY op-finalize-lost-ack is uploadable while pending!
      expect((await store.getNextUploadableOperation())?.operationId).toBe("op-finalize-lost-ack");

      // Simulate lost-ACK replay where Device 2 already advanced trip->v3, plan->rev2, budget->v2,
      // while op-finalize-lost-ack's exact committed_version values are 2, 1, 1!
      await store.applyCommandAck({
        operationId: "op-finalize-lost-ack",
        entityType: "trip",
        entityId: tripId,
        committedVersion: 2,
        serverTrip: makeTripDto({ id: tripId, version: 3, status: "PLANNING" }),
        affectedEntities: [
          {
            entity_type: "trip",
            entity_id: tripId,
            scope_id: tripScopeId(tripId),
            committed_version: 2,
            change_seq: 10,
            deleted_at: null,
            snapshot: makeTripDto({ id: tripId, version: 3, status: "PLANNING" }),
          },
          {
            entity_type: "trip_plan",
            entity_id: planId,
            scope_id: tripScopeId(tripId),
            committed_version: 1,
            change_seq: 11,
            deleted_at: null,
            snapshot: makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 2 }),
          },
          {
            entity_type: "trip_budget",
            entity_id: budgetId,
            scope_id: tripScopeId(tripId),
            committed_version: 1,
            change_seq: 12,
            deleted_at: null,
            snapshot: makeWireBudget({ id: budgetId, trip_id: tripId, version: 2 }),
          },
        ],
      });

      // Local server caches hold latest Device 2 versions (3, 2, 2), while dependent ops rebased
      // strictly to committed_version (2, 1, 1) so conflicts trigger 409 cleanly. Because
      // `op-dep-plan` (`plan.boundary_transit.set`) is still PENDING on top of server rev 2,
      // the projected TripPlan overlay advances to revision 3 while server_trip_plans stays at 2.
      const rawServerPlan = await db.getFirstAsync<{ plan_revision: number }>(
        "SELECT plan_revision FROM server_trip_plans WHERE id = ?",
        planId
      );
      expect(rawServerPlan?.plan_revision).toBe(2);
      expect((await store.getTripPlan(planId))?.version).toBe(3);
      expect((await store.getTripBudgetForTrip(tripId))?.version).toBe(2);
      expect((await store.getPendingOperation("op-dep-trip"))?.baseVersion).toBe(2);
      expect((await store.getPendingOperation("op-dep-plan"))?.baseVersion).toBe(1);
      expect((await store.getPendingOperation("op-dep-budget"))?.baseVersion).toBe(1);

      // Now verify multi-entity pull-before-ACK across 2 entities sharing origin_operation_id
      await store.queueCommand({
        operationId: "op-transit-select",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId: tripScopeId(tripId),
        baseVersion: 2,
        payload: { transit_key: "tr-1" },
        clientCreatedAtIso: "2026-12-08T10:04:00Z",
      });
      await store.queueCommand({
        operationId: "op-after-transit-plan",
        commandType: "plan.boundary_transit.set",
        entityType: "trip_plan",
        entityId: planId,
        scopeId: tripScopeId(tripId),
        baseVersion: null,
        payload: { boundary_kind: "END" },
        clientCreatedAtIso: "2026-12-08T10:05:00Z",
      });
      await store.queueCommand({
        operationId: "op-after-transit-budget",
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budgetId,
        scopeId: tripScopeId(tripId),
        baseVersion: null,
        payload: { estimate_key: "e2" },
        clientCreatedAtIso: "2026-12-08T10:06:00Z",
      });

      // Clear earlier op-dep-plan/op-dep-budget so op-after-transit-* are next in line per entity
      await store.applyCommandAck({
        operationId: "op-dep-plan",
        entityType: "trip_plan",
        entityId: planId,
        committedVersion: 2,
        serverTrip: makeTripDto({ id: tripId, version: 3, status: "PLANNING" }),
      });
      await store.applyCommandAck({
        operationId: "op-dep-budget",
        entityType: "trip_budget",
        entityId: budgetId,
        committedVersion: 2,
        serverTrip: makeTripDto({ id: tripId, version: 3, status: "PLANNING" }),
      });

      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:700:21",
        changes: [
          {
            change_seq: 20,
            cursor: "v2:700:20",
            scope_id: tripScopeId(tripId),
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 3,
            origin_operation_id: "op-transit-select",
            payload: makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 3 }),
            occurred_at: "2026-12-08T10:04:05Z",
          },
          {
            change_seq: 21,
            cursor: "v2:700:21",
            scope_id: tripScopeId(tripId),
            entity_type: "trip_budget",
            entity_id: budgetId,
            change_type: "UPSERT",
            entity_version: 3,
            origin_operation_id: "op-transit-select",
            payload: makeWireBudget({ id: budgetId, trip_id: tripId, version: 3 }),
            occurred_at: "2026-12-08T10:04:05Z",
          },
        ],
      });

      expect(await store.getPendingOperation("op-transit-select")).toBeNull();
      expect((await store.getPendingOperation("op-after-transit-plan"))?.baseVersion).toBe(3);
      expect((await store.getPendingOperation("op-after-transit-budget"))?.baseVersion).toBe(3);
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("handles offline CandidateRoute & TripPlan structural edits, 409 REPREVIEW_REQUIRED preservation, Re-apply, Discard, and per-trip barrier isolation", async () => {
    const tripA = "11111111-1111-4111-8111-111111111111";
    const tripB = "22222222-2222-4222-8222-222222222222";
    const routeA = "33333333-3333-4333-8333-333333333333";
    const planA = "55555555-5555-4555-8555-555555555555";
    const budgetA = "66666666-6666-4666-8666-666666666666";

    let routeApplyAttempts = 0;
    let planApplyAttempts = 0;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/sync/changes") {
        return jsonResponse(200, {
          protocol_version: 2,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: ZERO_CURSOR_V2,
          has_more: false,
          server_time: "2026-12-08T10:05:00Z",
        } satisfies SyncChangesResponseDto);
      }

      if (url.pathname === "/api/v1/sync/commands") {
        const req = JSON.parse(bodyText) as {
          operation_id: string;
          command_type: string;
          entity_id: string;
          base_version: number | null;
          payload: Record<string, unknown>;
        };

        if (req.command_type === "route.structure.apply") {
          routeApplyAttempts += 1;
          if (routeApplyAttempts === 1) {
            // Return 409 REPREVIEW_REQUIRED (stale revision 1 -> server is 2) with fresh server_bundle + impact_preview
            const routeRev2 = makeWireRoute({
              id: routeA,
              trip_id: tripA,
              version: 2,
              notes: "Edited on another device",
            });
            const freshEval = evaluateOfflineCandidateRouteStructureChange({
              wireRoute: routeRev2,
              tripCurrency: "JPY",
              wireCommand: req.payload.command as Record<string, unknown>,
              wireDecisions: req.payload.decisions as Record<string, unknown>,
              nowUtcIso: "2026-12-08T10:05:00Z",
            });
            return jsonResponse(
              409,
              problemBody(
                409,
                "REPREVIEW_REQUIRED",
                "Candidate route revision changed on server.",
                {
                  rule_set_version: "route-rules/v1",
                  current_route_revision: 2,
                  conflict_entity_type: "candidate_route",
                  conflict_entity_id: routeA,
                  blocking_reasons: ["REPREVIEW_REQUIRED_STALE_REVISION"],
                  server_bundle: {
                    trip: makeTripDto({ id: tripA, version: 1, status: "EXPLORING" }),
                    candidate_route: routeRev2,
                    trip_plan: null,
                    trip_budget: null,
                  },
                  impact_preview: freshEval.preview,
                }
              )
            );
          }

          // Second attempt after explicit Re-apply succeeds at rev 2 -> commits rev 3!
          expect(req.base_version).toBe(2);
          const committedRoute = makeWireRoute({
            id: routeA,
            trip_id: tripA,
            version: 3,
            main_stops: [
              ...(makeWireRoute().main_stops as unknown[]).slice(0, 1),
              {
                stop_key: "s3",
                position: 1,
                city_code: "KYT",
                country_code: "JP",
                timezone: "Asia/Tokyo",
                nights: 0,
                estimated_minor: "10000",
                overlap_lodging_minor: "0",
                spend_tier: null,
                notes: "",
              },
              ...(makeWireRoute().main_stops as unknown[]).slice(1),
            ],
          });
          return jsonResponse(200, {
            operation_id: req.operation_id,
            replayed: false,
            entity_type: "candidate_route",
            entity_id: routeA,
            scope_id: tripScopeId(tripA),
            version: 3,
            change_seq: 30,
            server_trip: makeTripDto({ id: tripA, version: 1, status: "EXPLORING" }),
            affected_entities: [
              {
                entity_type: "candidate_route",
                entity_id: routeA,
                scope_id: tripScopeId(tripA),
                committed_version: 3,
                change_seq: 30,
                deleted_at: null,
                snapshot: committedRoute,
              },
            ],
            applied_at: "2026-12-08T10:06:00Z",
          } satisfies SyncCommandResponseDto);
        }

        if (req.command_type === "plan.structure.apply") {
          planApplyAttempts += 1;
          const planRev2 = makeWirePlan({
            id: planA,
            trip_id: tripA,
            plan_revision: 2,
            rule_set_version: "route-rules/v2",
          });
          return jsonResponse(
            409,
            problemBody(409, "REPREVIEW_REQUIRED", "Server upgraded structural rule set to v2.", {
              rule_set_version: "route-rules/v2",
              current_plan_revision: 2,
              conflict_entity_type: "trip_plan",
              conflict_entity_id: planA,
              blocking_reasons: ["REPREVIEW_REQUIRED_RULE_SET_UPGRADED"],
              server_bundle: {
                trip: makeTripDto({ id: tripA, version: 2, status: "PLANNING" }),
                candidate_route: null,
                trip_plan: planRev2,
                trip_budget: makeWireBudget({ id: budgetA, trip_id: tripA, version: 1 }),
              },
              impact_preview: {
                command_type: "InsertTripLeg",
                plan_id: planA,
                base_plan_revision: 2,
                rule_set_version: "route-rules/v2",
                preview_input_hash: "a".repeat(64),
                preview_token: "srv_signed_v2_token_xyz",
                expires_at_utc: "2026-12-08T10:25:00Z",
                can_proceed_with_decisions: true,
              },
            })
          );
        }

        if (req.command_type === "trip.create" && req.entity_id === tripB) {
          const tripBDto = makeTripDto({ id: tripB, title: "Independent Trip B", version: 1 });
          return jsonResponse(201, {
            operation_id: req.operation_id,
            replayed: false,
            entity_type: "trip",
            entity_id: tripB,
            scope_id: tripScopeId(tripB),
            version: 1,
            change_seq: 31,
            server_trip: tripBDto,
            applied_at: "2026-12-08T10:05:05Z",
          } satisfies SyncCommandResponseDto);
        }
      }

      throw new Error(`Unexpected call: ${url.toString()}`);
    }) as unknown as typeof fetch;

    const h = await createB5Harness({ apiFetch });
    try {
      // Seed Trip A + CandidateRoute rev 1 locally
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:10:2",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:10:1",
            scope_id: tripScopeId(tripA),
            entity_type: "trip",
            entity_id: tripA,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-1",
            payload: makeTripDto({ id: tripA, status: "EXPLORING", version: 1 }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:10:2",
            scope_id: tripScopeId(tripA),
            entity_type: "candidate_route",
            entity_id: routeA,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-2",
            payload: makeWireRoute({ id: routeA, trip_id: tripA, version: 1 }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      // 1. Offline CandidateRoute structural edit -> optimistic overlay + pre-image saved!
      const { operation: routeOp } = await h.store.queueOfflineCandidateRouteStructureChange({
        operationId: "op-route-struct-1",
        routeId: routeA,
        command: {
          type: "CandidateInsertStop",
          insert_index: 1,
          stop: {
            stop_key: "s3",
            city_code: "KYT",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 0,
            estimated_minor: "10000",
          },
        },
        decisions: {
          transit_data_actions: [["ct-1", "KEEP_IN_NEEDS_REVIEW"]],
          day_trip_actions: [],
          confirm_adjacent_city_merge: false,
        },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });
      expect(routeOp.syncProtocolVersion).toBe(2);
      expect(routeOp.baseVersion).toBe(1);

      const optimisticRoute = await h.store.getCandidateRoute(routeA);
      expect(optimisticRoute?.hasOptimisticStructuralOverlay).toBe(true);
      expect(optimisticRoute?.syncBadge).toBe("Pending sync");
      expect((optimisticRoute?.data.main_stops as unknown[]).length).toBe(3);
      expect(await h.store.getStructurePreimage("op-route-struct-1")).not.toBeNull();

      // Queue a downstream op on routeA AND an independent create on Trip B
      await h.store.queueCommand({
        operationId: "op-route-meta-downstream",
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: routeA,
        scopeId: tripScopeId(tripA),
        payload: { title: "Updated Title" },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });
      await h.store.queueCreateTrip({
        operationId: "op-trip-b-create",
        tripId: tripB,
        title: "Independent Trip B",
        destinationSummary: "Seoul",
        clientCreatedAtIso: "2026-12-08T10:02:00Z",
      });

      // Sync #1: routeA hits 409 REPREVIEW_REQUIRED (blocking downstream op-route-meta-downstream),
      // while independent Trip B pushes cleanly in the same cycle!
      const sync1 = await h.coordinator.syncOnce();
      expect(sync1.status).toBe("OK");
      expect(sync1.conflictCount).toBe(1);
      expect(sync1.pushedCount).toBe(1); // Trip B succeeded!
      expect((await h.store.getVisibleTrip(tripB))?.syncBadge).toBe("Synced");
      expect((await h.store.getVisibleTrip(tripA))?.syncBadge).toBe("Conflict");

      const repreviewConflict = await h.store.getConflict("op-route-struct-1");
      expect(repreviewConflict).toMatchObject({
        conflictKind: "REPREVIEW_REQUIRED",
        entityType: "candidate_route",
        serverVersion: 2,
        ruleSetVersion: "route-rules/v1",
        blockingReasons: ["REPREVIEW_REQUIRED_STALE_REVISION"],
        resolutionStatus: "OPEN",
      });
      // Draft command & decisions strictly preserved!
      expect(repreviewConflict?.rawLocalDraft.command).toMatchObject({
        type: "CandidateInsertStop",
        insert_index: 1,
      });

      // Downstream op on routeA is strictly blocked behind conflicted structural op
      expect(await h.store.getNextUploadableOperation()).toBeNull();

      // 2. Explicit Re-apply against hydrated rev 2 -> updates in-place with fresh op_id & hash
      const reapplied = await h.store.resolveRepreviewReapply({
        operationId: "op-route-struct-1",
        replacementOperationId: "op-route-struct-1-reapplied",
        clientCreatedAtIso: "2026-12-08T10:05:30Z",
      });
      expect(reapplied.operationId).toBe("op-route-struct-1-reapplied");
      expect(reapplied.baseVersion).toBe(2);
      expect(reapplied.status).toBe("PENDING");

      // Remove downstream op-route-meta-downstream before pushing so mock only sees reapplied op
      await h.db.runAsync(
        "DELETE FROM pending_operations WHERE operation_id = 'op-route-meta-downstream'"
      );
      const sync2 = await h.coordinator.syncOnce();
      expect(sync2.status).toBe("OK");
      expect(sync2.pushedCount).toBe(1);
      expect(await h.store.getStructurePreimage("op-route-struct-1-reapplied")).toBeNull();
      const syncedRoute = await h.store.getCandidateRoute(routeA);
      expect(syncedRoute?.hasOptimisticStructuralOverlay).toBe(false);
      expect(syncedRoute?.version).toBe(3);
      expect(syncedRoute?.syncBadge).toBe("Synced");

      // 3. Offline TripPlan structural edit -> 409 REPREVIEW_REQUIRED (rule-set upgraded to v2)
      //    -> test rule-set-upgrade reapply guard AND explicit Discard rollback!
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:40:4",
        changes: [
          {
            change_seq: 39,
            cursor: "v2:40:3",
            scope_id: tripScopeId(tripA),
            entity_type: "trip",
            entity_id: tripA,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "fin-1",
            payload: makeTripDto({ id: tripA, status: "PLANNING", version: 2 }),
            occurred_at: "2026-12-08T10:07:00Z",
          },
          {
            change_seq: 40,
            cursor: "v2:40:4",
            scope_id: tripScopeId(tripA),
            entity_type: "trip_plan",
            entity_id: planA,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "fin-1",
            payload: makeWirePlan({ id: planA, trip_id: tripA, plan_revision: 1 }),
            occurred_at: "2026-12-08T10:07:00Z",
          },
        ],
      });

      await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-plan-struct-1",
        planId: planA,
        command: {
          type: "InsertTripLeg",
          insert_index: 1,
          duration_strategy: "EXTEND_TRIP",
          added_days: 2,
          new_leg: {
            leg_key: "l3",
            city_code: "KYT",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 3,
            end_day: 5,
            nights: 2,
            estimated_minor: "50000",
          },
        },
        decisions: {
          hard_booking_actions: [],
          transit_data_actions: [["tr-1", "KEEP_IN_NEEDS_REVIEW"]],
          day_trip_actions: [],
          confirm_adjacent_city_merge: false,
          confirm_pinned_swap: false,
          confirm_apply_with_red_conflicts: false,
        },
        clientCreatedAtIso: "2026-12-08T10:08:00Z",
      });

      // Optimistic overlay immediately shows 3 legs & 7 days
      const optPlan = await h.store.getTripPlan(planA);
      expect(optPlan?.hasOptimisticStructuralOverlay).toBe(true);
      expect((optPlan?.data.legs as unknown[]).length).toBe(3);
      expect(optPlan?.data.total_days).toBe(7);

      // Push -> server returns 409 REPREVIEW_REQUIRED (rule_set_version: route-rules/v2)
      const sync3 = await h.coordinator.syncOnce();
      expect(sync3.conflictCount).toBe(1);
      expect(planApplyAttempts).toBe(1);

      const planConflict = await h.store.getConflict("op-plan-struct-1");
      expect(planConflict).toMatchObject({
        conflictKind: "REPREVIEW_REQUIRED",
        entityType: "trip_plan",
        serverVersion: 2,
        ruleSetVersion: "route-rules/v2",
        blockingReasons: ["REPREVIEW_REQUIRED_RULE_SET_UPGRADED"],
      });

      // Under upgraded server rule-set v2, modifying the command without an authoritative server
      // preview_input_hash fails closed!
      await expect(
        h.store.resolveRepreviewReapply({
          operationId: "op-plan-struct-1",
          replacementOperationId: "op-plan-bad-mut",
          clientCreatedAtIso: "2026-12-08T10:09:00Z",
          updatedCommand: { type: "RemoveTripLeg", leg_key: "l2" },
        })
      ).rejects.toThrow("route-rules/v2");

      // Re-applying with unmodified command preserves server's authoritative v2 hash & token
      // (then verify Discard cleanly rolls back overlay to authoritative server rev 2!)
      await h.store.resolveRepreviewDiscard("op-plan-struct-1");
      expect(await h.store.getPendingOperation("op-plan-struct-1")).toBeNull();
      expect(await h.store.getStructurePreimage("op-plan-struct-1")).toBeNull();
      expect((await h.store.getConflict("op-plan-struct-1"))?.resolutionStatus).toBe("DISCARDED");

      const revertedPlan = await h.store.getTripPlan(planA);
      expect(revertedPlan?.hasOptimisticStructuralOverlay).toBe(false);
      expect(revertedPlan?.version).toBe(2);
      expect((revertedPlan?.data.legs as unknown[]).length).toBe(2);
      expect(revertedPlan?.syncBadge).toBe("Synced");
    } finally {
      await h.cleanup();
    }
  });

  it("purges all trip-scoped v2 tables on scope revocation in cryptographic-erasure-first order, rejects corrupt v2 snapshots, and recovers OS SIGKILL mid-migration", async () => {
    const tripRevoked = "11111111-1111-4111-8111-111111111111";
    const routeRevoked = "33333333-3333-4333-8333-333333333333";
    const planRevoked = "55555555-5555-4555-8555-555555555555";
    const budgetRevoked = "66666666-6666-4666-8666-666666666666";
    const events: string[] = [];

    const apiFetch = jest.fn(async (input: RequestInfo | URL) => {
      const { url } = await readFetchCall(input);
      if (url.pathname === "/api/v1/sync/snapshot") {
        return jsonResponse(200, {
          protocol_version: 2,
          snapshot_cursor: "v2:999:1",
          latest_control_cursor: "999:1",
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
          checksum_sha256: "f".repeat(64), // Tampered!
          generated_at: "2026-12-08T10:15:00Z",
        });
      }
      if (url.pathname === "/api/v1/sync/changes") {
        return jsonResponse(200, {
          protocol_version: 2,
          entitlement_events: [
            {
              control_seq: 5,
              control_cursor: "800:5",
              scope_id: tripScopeId(tripRevoked),
              scope_version: 2,
              key_epoch: 2,
              status: "REVOKED",
              occurred_at: "2026-12-08T10:12:00Z",
            },
          ],
          next_control_cursor: "800:5",
          changes: [],
          next_cursor: "v2:800:5",
          has_more: false,
          server_time: "2026-12-08T10:12:01Z",
        } satisfies SyncChangesResponseDto);
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB5Harness({
      apiFetch,
      onScopeRevokedHook: async (scopeId) => {
        // Verify scope is ALREADY key_locked before cryptographic erasure runs
        expect(await h.store.isScopeAccessible(scopeId)).toBe(false);
        expect(await h.store.getVisibleTrip(tripRevoked)).toBeNull();
        events.push(`erased:${scopeId}`);
      },
    });

    try {
      // Seed full v2 snapshot with all 6 entity types + optimistic pre-image on revoked trip
      const seedSnapBase: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
        protocol_version: 2,
        snapshot_cursor: "v2:100:1",
        latest_control_cursor: "100:1",
        authorized_scopes: [
          { scope_id: tripScopeId(tripRevoked), scope_version: 1, key_epoch: 1 },
        ],
        items: [makeTripDto({ id: tripRevoked, status: "EXPLORING", version: 1 })],
        tombstones: [],
        candidate_routes: [makeWireRoute({ id: routeRevoked, trip_id: tripRevoked })],
        candidate_route_tombstones: [],
        trip_plans: [makeWirePlan({ id: planRevoked, trip_id: tripRevoked })],
        trip_budgets: [makeWireBudget({ id: budgetRevoked, trip_id: tripRevoked })],
        places: [makeWirePlace()],
        wishlist_items: [makeWireWishlist({ trip_id: tripRevoked })],
        wishlist_item_tombstones: [],
        generated_at: "2026-12-08T10:00:00Z",
      };
      await h.store.applySnapshotResync({
        ...seedSnapBase,
        checksum_sha256: computeSnapshotChecksumV2(seedSnapBase),
      });
      await h.store.queueOfflineCandidateRouteStructureChange({
        operationId: "op-revoked-struct",
        routeId: routeRevoked,
        command: {
          type: "CandidateInsertStop",
          insert_index: 1,
          stop: {
            stop_key: "s3",
            city_code: "KYT",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 0,
            estimated_minor: "10000",
          },
        },
        decisions: {
          transit_data_actions: [["ct-1", "KEEP_IN_NEEDS_REVIEW"]],
          day_trip_actions: [],
          confirm_adjacent_city_merge: false,
        },
        clientCreatedAtIso: "2026-12-08T10:05:00Z",
      });

      // 1. Corrupt v2 snapshot fails closed with SyncChecksumError without mutating live tables
      await expect(h.coordinator.resyncFromSnapshot()).rejects.toThrow(SyncChecksumError);
      expect(await h.store.getVisibleTrip(tripRevoked)).not.toBeNull();

      // 2. Revocation event wipes all trip-scoped tables (keeping account-owned server_places)
      const pullRes = await h.coordinator.pullOnce();
      expect(pullRes.status).toBe("OK");
      expect(events).toEqual([`erased:${tripScopeId(tripRevoked)}`]);

      expect(await h.store.listRawServerTrips()).toHaveLength(0);
      expect(
        await h.db.getAllAsync("SELECT id FROM server_candidate_routes")
      ).toHaveLength(0);
      expect(await h.db.getAllAsync("SELECT id FROM server_trip_plans")).toHaveLength(0);
      expect(await h.db.getAllAsync("SELECT id FROM server_trip_budgets")).toHaveLength(0);
      expect(await h.db.getAllAsync("SELECT id FROM server_wishlist_items")).toHaveLength(0);
      expect(
        await h.db.getAllAsync("SELECT operation_id FROM local_structure_preimages")
      ).toHaveLength(0);
      expect(await h.store.listAllPendingOperations()).toHaveLength(0);
      // Account-owned Place remains intact after single-trip scope revocation!
      expect(await h.store.listPlaces()).toHaveLength(1);
    } finally {
      await h.cleanup();
    }

    // 3. Real OS SIGKILL WAL crash recovery during v1 -> v2 upgrade:
    //    uncommitted write inside BEGIN IMMEDIATE rolls back cleanly, leaving user_version = 1
    //    and pre-existing R1.0 pending_operations intact so restart migrates 1 -> 2 cleanly.
    const crashDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b5-sigkill-"));
    const crashDbPath = path.join(crashDir, "crash.db");
    let crashDb = await RealSqliteBridgeAdapter.open(crashDbPath);
    try {
      await initLegacyV1Database(crashDb);
      await crashDb.runAsync(
        "INSERT INTO pending_operations (operation_id, entity_id, scope_id, command_type, base_version, payload_json, client_created_at, status) " +
          "VALUES ('op-v1-survives-sigkill', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'trip:aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'trip.create', 0, ?, '2026-12-08T09:00:00Z', 'PENDING')",
        JSON.stringify({ title: "Survives SIGKILL", destination_summary: "Hue" })
      );

      // Simulate hard OS crash mid-migration after uncommitted user_version bump
      await crashDb.simulateHardCrashMidTransaction("PRAGMA user_version = 2");

      crashDb = await RealSqliteBridgeAdapter.open(crashDbPath);
      expect(await crashDb.integrityCheck()).toBe("ok");
      const versionAfterCrash = await crashDb.getFirstAsync<{ user_version: number }>(
        "PRAGMA user_version"
      );
      expect(versionAfterCrash?.user_version).toBe(1);

      // Re-running initialize() completes atomic 1 -> 2 migration preserving op with protocol v1!
      const recoveredStore = new SyncStore(crashDb);
      expect(await recoveredStore.initialize()).toBe(LOCAL_ACCOUNT_SCHEMA_VERSION);
      expect(await crashDb.integrityCheck()).toBe("ok");
      const ops = await recoveredStore.listAllPendingOperations();
      expect(ops).toHaveLength(1);
      expect(ops[0]).toMatchObject({
        operationId: "op-v1-survives-sigkill",
        syncProtocolVersion: 1,
        entityType: "trip",
      });
    } finally {
      await crashDb.closeAsync();
      fs.rmSync(crashDir, { recursive: true, force: true });
    }
  });

  it("preserves primary target version on multi-entity 409 VERSION_CONFLICT, handles expired preview tokens, overlays offline v2 drafts, and fails closed on future schema versions", async () => {
    const tripId = "11111111-1111-4111-8111-111111111111";
    const routeId = "33333333-3333-4333-8333-333333333333";
    const offlineRouteId = "34343434-3434-4343-8343-343434343434";
    const offlinePlaceId = "78787878-7878-4787-8787-787878787878";
    const offlineWishlistId = "89898989-8989-4898-8898-898989898989";

    let tokenAttempts = 0;
    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      if (url.pathname === "/api/v1/sync/changes") {
        return jsonResponse(200, {
          protocol_version: 2,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: ZERO_CURSOR_V2,
          has_more: false,
          server_time: "2026-12-08T10:30:00Z",
        } satisfies SyncChangesResponseDto);
      }
      if (url.pathname === "/api/v1/sync/commands") {
        const req = JSON.parse(bodyText) as {
          operation_id: string;
          command_type: string;
          entity_id: string;
          payload: Record<string, unknown>;
        };
        if (req.command_type === "trip.finalize_route") {
          // Secondary entity (candidate_route v4) triggers multi-entity 409 while trip is at v2!
          return jsonResponse(
            409,
            problemBody(409, "VERSION_CONFLICT", "Candidate route version drifted to 4.", {
              conflict_entity_type: "candidate_route",
              conflict_entity_id: routeId,
              server_version: 4,
              server_snapshot: makeWireRoute({ id: routeId, trip_id: tripId, version: 4 }),
              server_bundle: {
                trip: makeTripDto({ id: tripId, version: 2, status: "EXPLORING" }),
                candidate_route: makeWireRoute({ id: routeId, trip_id: tripId, version: 4 }),
                trip_plan: null,
                trip_budget: null,
              },
            })
          );
        }
        if (req.command_type === "route.structure.apply") {
          tokenAttempts += 1;
          if (tokenAttempts === 1) {
            expect(req.payload.preview_token).toBe("expired_online_token_1");
            return jsonResponse(
              409,
              problemBody(409, "REPREVIEW_REQUIRED", "Online preview token expired.", {
                rule_set_version: "route-rules/v1",
                current_route_revision: 4,
                conflict_entity_type: "candidate_route",
                conflict_entity_id: routeId,
                blocking_reasons: ["REPREVIEW_REQUIRED_TOKEN_EXPIRED"],
                server_bundle: {
                  trip: makeTripDto({ id: tripId, version: 2, status: "EXPLORING" }),
                  candidate_route: makeWireRoute({ id: routeId, trip_id: tripId, version: 4 }),
                  trip_plan: null,
                  trip_budget: null,
                },
                impact_preview: {
                  command_type: "CandidateInsertStop",
                  route_id: routeId,
                  base_route_revision: 4,
                  rule_set_version: "route-rules/v1",
                  preview_input_hash: req.payload.preview_input_hash,
                  preview_token: "fresh_online_token_2",
                  expires_at_utc: "2026-12-08T10:45:00Z",
                  can_proceed_with_decisions: true,
                },
              })
            );
          }
          expect(req.payload.preview_token).toBe("fresh_online_token_2");
          return jsonResponse(200, {
            operation_id: req.operation_id,
            replayed: false,
            entity_type: "candidate_route",
            entity_id: routeId,
            scope_id: tripScopeId(tripId),
            version: 5,
            change_seq: 55,
            server_trip: makeTripDto({ id: tripId, version: 2, status: "EXPLORING" }),
            affected_entities: [
              {
                entity_type: "candidate_route",
                entity_id: routeId,
                scope_id: tripScopeId(tripId),
                committed_version: 5,
                change_seq: 55,
                deleted_at: null,
                snapshot: makeWireRoute({ id: routeId, trip_id: tripId, version: 5 }),
              },
            ],
            applied_at: "2026-12-08T10:31:00Z",
          } satisfies SyncCommandResponseDto);
        }
      }
      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB5Harness({ apiFetch });
    try {
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:10:2",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:10:1",
            scope_id: tripScopeId(tripId),
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-1",
            payload: makeTripDto({ id: tripId, version: 1, status: "EXPLORING" }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:10:2",
            scope_id: tripScopeId(tripId),
            entity_type: "candidate_route",
            entity_id: routeId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-2",
            payload: makeWireRoute({ id: routeId, trip_id: tripId, version: 1 }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      // 1. Multi-entity 409 VERSION_CONFLICT where secondary entity (candidate_route v4) conflicts
      //    while primary entity (trip) is v2: server_bundle hydrates BOTH, and conflict records
      //    primary entity_type='trip' + serverVersion=2 (NEVER route's 4!).
      await h.store.queueCommand({
        operationId: "op-fin-secondary-conflict",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId: tripScopeId(tripId),
        baseVersion: 1,
        payload: { candidate_route_id: routeId, expected_versions: { candidate_route_version: 1 } },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });
      await h.store.queueUpdateTrip({
        operationId: "op-after-fin-trip-update",
        tripId,
        patch: { notes: "Downstream note" },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });

      const cycle1 = await h.coordinator.syncOnce();
      expect(cycle1.conflictCount).toBe(1);
      expect((await h.store.getCandidateRoute(routeId))?.version).toBe(4);
      const finConflict = await h.store.getConflict("op-fin-secondary-conflict");
      expect(finConflict).toMatchObject({
        conflictKind: "VERSION_CONFLICT",
        entityType: "trip",
        entityId: tripId,
        serverVersion: 2,
      });

      // Discarding finalize conflict rebases downstream trip.update strictly to trip's v2 (NOT 4!)
      await h.store.resolveConflictKeepServer("op-fin-secondary-conflict");
      expect((await h.store.getPendingOperation("op-after-fin-trip-update"))?.baseVersion).toBe(2);
      await h.db.runAsync(
        "DELETE FROM pending_operations WHERE operation_id = 'op-after-fin-trip-update'"
      );

      // 2. Expired online preview token -> 409 REPREVIEW_REQUIRED_TOKEN_EXPIRED -> reapply with fresh token
      await h.store.queueOfflineCandidateRouteStructureChange({
        operationId: "op-route-expired-token",
        routeId,
        command: {
          type: "CandidateInsertStop",
          insert_index: 1,
          stop: {
            stop_key: "s3",
            city_code: "KYT",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 0,
            estimated_minor: "10000",
          },
        },
        decisions: {
          transit_data_actions: [["ct-1", "KEEP_IN_NEEDS_REVIEW"]],
          day_trip_actions: [],
          confirm_adjacent_city_merge: false,
        },
        onlinePreviewToken: "expired_online_token_1",
        clientCreatedAtIso: "2026-12-08T10:05:00Z",
      });

      const cycle2 = await h.coordinator.syncOnce();
      expect(cycle2.conflictCount).toBe(1);
      const tokenConflict = await h.store.getConflict("op-route-expired-token");
      expect(tokenConflict).toMatchObject({
        conflictKind: "REPREVIEW_REQUIRED",
        blockingReasons: ["REPREVIEW_REQUIRED_TOKEN_EXPIRED"],
      });
      await h.store.resolveRepreviewReapply({
        operationId: "op-route-expired-token",
        replacementOperationId: "op-route-fresh-token",
        clientCreatedAtIso: "2026-12-08T10:30:30Z",
        updatedPreviewToken: "fresh_online_token_2",
      });
      const cycle3 = await h.coordinator.syncOnce();
      expect(cycle3.pushedCount).toBe(1);
      expect((await h.store.getCandidateRoute(routeId))?.version).toBe(5);

      // 3. Offline local-first overlays for route.create, place.create_manual, wishlist.upsert +
      //    causal FIFO ordering between place.create_manual and dependent wishlist.upsert
      await h.store.queueCommand({
        operationId: "op-offline-route",
        commandType: "route.create",
        entityId: offlineRouteId,
        scopeId: tripScopeId(tripId),
        baseVersion: 0,
        payload: { trip_id: tripId, title: "Offline Alt Route" },
        clientCreatedAtIso: "2026-12-08T10:32:00Z",
      });
      await h.store.queueCommand({
        operationId: "op-offline-place",
        commandType: "place.create_manual",
        entityId: offlinePlaceId,
        scopeId: tripScopeId(tripId),
        baseVersion: 0,
        payload: { trip_id: tripId, display_name: "Bún Chả Offline", city: "Hanoi" },
        clientCreatedAtIso: "2026-12-08T10:33:00Z",
      });
      await h.store.queueCommand({
        operationId: "op-offline-wishlist",
        commandType: "wishlist.upsert",
        entityId: offlineWishlistId,
        scopeId: tripScopeId(tripId),
        baseVersion: 0,
        payload: { trip_id: tripId, place_id: offlinePlaceId, priority: "MUST_GO" },
        clientCreatedAtIso: "2026-12-08T10:34:00Z",
      });

      const routes = await h.store.listCandidateRoutesForTrip(tripId);
      expect(routes.find((r) => r.id === offlineRouteId)?.syncBadge).toBe("Pending sync");
      const places = await h.store.listPlaces();
      expect(places.find((p) => p.id === offlinePlaceId)).toMatchObject({
        syncBadge: "Pending sync",
        data: expect.objectContaining({ source_type: "MANUAL_USER", is_verified: false }),
      });
      const wishlist = await h.store.listWishlistItemsForTrip(tripId);
      expect(wishlist.find((w) => w.id === offlineWishlistId)?.syncBadge).toBe("Pending sync");

      // If place.create_manual fails terminally, dependent wishlist.upsert MUST NOT upload!
      await h.store.markOperationFailedTerminal({
        operationId: "op-offline-place",
        errorCode: "VALIDATION_ERROR",
        errorDetail: "Rejected",
      });
      // First uploadable is op-offline-route; delete it to prove op-offline-wishlist stays blocked!
      await h.db.runAsync("DELETE FROM pending_operations WHERE operation_id = 'op-offline-route'");
      expect(await h.store.getNextUploadableOperation()).toBeNull();

      // 4. Future schema downgrade attempt fails closed
      await h.db.runAsync("PRAGMA user_version = 99");
      await expect(h.store.initialize()).rejects.toThrow("Unsupported local account schema version 99");
    } finally {
      await h.cleanup();
    }
  });

  it("preserves multi-entity pull origin reconciliation across paginated responses and app restarts", async () => {
    const tripId = "11111111-1111-4111-8111-111111111111";
    const planId = "55555555-5555-4555-8555-555555555555";
    const budgetId = "66666666-6666-4666-8666-666666666666";
    const scopeId = tripScopeId(tripId);

    // Part A: Direct 2-page applyPullBatch across a full SQLite close/reopen restart
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b5-paginated-origin-"));
    const dbPath = path.join(tmpDir, "account.db");
    let db = await RealSqliteBridgeAdapter.open(dbPath);
    let store = new SyncStore(db);
    await store.initialize();

    try {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:100:3",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:100:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-1",
            payload: makeTripDto({ id: tripId, version: 1, status: "PLANNING" }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:100:2",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-2",
            payload: makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 1 }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 3,
            cursor: "v2:100:3",
            scope_id: scopeId,
            entity_type: "trip_budget",
            entity_id: budgetId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-3",
            payload: makeWireBudget({ id: budgetId, trip_id: tripId, version: 1 }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      // Queue transit selection (emits plan v2 + budget v2) followed by dependent budget edit at v1
      await store.queueCommand({
        operationId: "op-transit-select-paged",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        baseVersion: 1,
        payload: { transit_key: "tr-1", option_id: "opt-shinkansen" },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });
      await store.queueCommand({
        operationId: "op-budget-after-transit",
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budgetId,
        scopeId,
        baseVersion: 1,
        payload: { estimate_key: "food-1", amount_minor: "15000" },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });

      // Page 1 delivers ONLY trip_plan v2 (deletes op-transit-select-paged from pending_operations)
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:101:4",
        changes: [
          {
            change_seq: 4,
            cursor: "v2:101:4",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "op-transit-select-paged",
            payload: makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 2 }),
            occurred_at: "2026-12-08T10:02:00Z",
          },
        ],
      });
      expect(await store.getPendingOperation("op-transit-select-paged")).toBeNull();

      // Simulate full app restart between pull pages
      await db.closeAsync();
      db = await RealSqliteBridgeAdapter.open(dbPath);
      store = new SyncStore(db);
      await store.initialize();

      // Page 2 delivers trip_budget v2 sharing the same origin_operation_id -> must rebase budget edit to v2
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:101:5",
        changes: [
          {
            change_seq: 5,
            cursor: "v2:101:5",
            scope_id: scopeId,
            entity_type: "trip_budget",
            entity_id: budgetId,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "op-transit-select-paged",
            payload: makeWireBudget({ id: budgetId, trip_id: tripId, version: 2 }),
            occurred_at: "2026-12-08T10:02:00Z",
          },
        ],
      });

      const nextOp = await store.getNextUploadableOperation();
      expect(nextOp).toMatchObject({
        operationId: "op-budget-after-transit",
        baseVersion: 2,
      });

      // Scope revocation purges persisted reconciled_pull_origins rows for that scope
      await store.applyEntitlementControlEvents(
        [
          {
            control_seq: 1,
            control_cursor: "102:1",
            scope_id: scopeId,
            scope_version: 2,
            key_epoch: 2,
            status: "REVOKED",
            occurred_at: "2026-12-08T10:05:00Z",
          },
        ],
        "102:1"
      );
      const remainingOrigins = await db.getFirstAsync<{ cnt: number }>(
        "SELECT COUNT(*) AS cnt FROM reconciled_pull_origins WHERE scope_id = ?",
        scopeId
      );
      expect(remainingOrigins?.cnt).toBe(0);
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }

    // Part B: End-to-end SyncCoordinator paginated pull (1 change/page, maxPullPages=1) + restart
    const pushedBudgets: Array<{ operation_id: string; base_version: number | null }> = [];
    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      const parsedBody = bodyText ? JSON.parse(bodyText) : undefined;

      if (url.pathname === "/api/v1/sync/changes") {
        const cur = url.searchParams.get("cursor");
        if (cur === "v2:100:3") {
          return jsonResponse(200, {
            protocol_version: 2,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [
              {
                change_seq: 4,
                cursor: "v2:101:4",
                scope_id: scopeId,
                entity_type: "trip_plan",
                entity_id: planId,
                change_type: "UPSERT",
                entity_version: 2,
                origin_operation_id: "op-coord-transit",
                payload: makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 2 }),
                occurred_at: "2026-12-08T10:02:00Z",
              },
            ],
            next_cursor: "v2:101:4",
            has_more: true,
            server_time: "2026-12-08T10:02:01Z",
          } satisfies SyncChangesResponseDto);
        }
        if (cur === "v2:101:4") {
          return jsonResponse(200, {
            protocol_version: 2,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [
              {
                change_seq: 5,
                cursor: "v2:101:5",
                scope_id: scopeId,
                entity_type: "trip_budget",
                entity_id: budgetId,
                change_type: "UPSERT",
                entity_version: 2,
                origin_operation_id: "op-coord-transit",
                payload: makeWireBudget({ id: budgetId, trip_id: tripId, version: 2 }),
                occurred_at: "2026-12-08T10:02:00Z",
              },
            ],
            next_cursor: "v2:101:5",
            has_more: false,
            server_time: "2026-12-08T10:02:02Z",
          } satisfies SyncChangesResponseDto);
        }
        return jsonResponse(200, {
          protocol_version: 2,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: cur ?? "v2:101:5",
          has_more: false,
          server_time: "2026-12-08T10:02:03Z",
        } satisfies SyncChangesResponseDto);
      }

      if (url.pathname === "/api/v1/sync/commands") {
        const req = parsedBody as { operation_id: string; base_version: number | null };
        pushedBudgets.push({ operation_id: req.operation_id, base_version: req.base_version });
        expect(req.base_version).toBe(2);
        return jsonResponse(200, {
          operation_id: req.operation_id,
          replayed: false,
          entity_type: "trip_budget",
          entity_id: budgetId,
          scope_id: scopeId,
          version: 3,
          change_seq: 6,
          server_trip: makeTripDto({ id: tripId, version: 1, status: "PLANNING" }),
          affected_entities: [
            {
              entity_type: "trip_budget",
              entity_id: budgetId,
              scope_id: scopeId,
              committed_version: 3,
              change_seq: 6,
              deleted_at: null,
              snapshot: makeWireBudget({ id: budgetId, trip_id: tripId, version: 3 }),
            },
          ],
          applied_at: "2026-12-08T10:02:03Z",
        } satisfies SyncCommandResponseDto);
      }

      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB5Harness({ apiFetch });
    try {
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:100:3",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:100:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-1",
            payload: makeTripDto({ id: tripId, version: 1, status: "PLANNING" }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:100:2",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-2",
            payload: makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 1 }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 3,
            cursor: "v2:100:3",
            scope_id: scopeId,
            entity_type: "trip_budget",
            entity_id: budgetId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-3",
            payload: makeWireBudget({ id: budgetId, trip_id: tripId, version: 1 }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      await h.store.queueCommand({
        operationId: "op-coord-transit",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        baseVersion: 1,
        payload: { transit_key: "tr-1", option_id: "opt-1" },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });
      await h.store.queueCommand({
        operationId: "op-coord-budget",
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budgetId,
        scopeId,
        baseVersion: 1,
        payload: { estimate_key: "e-paged" },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });

      const pagedCoord1 = new SyncCoordinator({
        apiClient: h.apiClient,
        authSessionManager: h.authSessionManager,
        store: h.store,
        deviceId: "device-b5-1",
        protocolVersion: 2,
        pullPageLimit: 1,
        maxPullPages: 1,
        nowMs: () => Date.parse("2026-12-08T10:02:00Z"),
        jitterRandom: () => 0.5,
      });

      const partial = await pagedCoord1.syncOnce();
      expect(partial.status).toBe("PARTIAL_PULL");
      expect(partial.pushedCount).toBe(0);
      expect(pushedBudgets).toHaveLength(0);

      // Restart with a fresh SyncStore + SyncCoordinator over the same SQLite file
      await h.db.closeAsync();
      const reopenedDb = await RealSqliteBridgeAdapter.open(h.dbPath);
      try {
        const reopenedStore = new SyncStore(reopenedDb);
        await reopenedStore.initialize();
        const pagedCoord2 = new SyncCoordinator({
          apiClient: h.apiClient,
          authSessionManager: h.authSessionManager,
          store: reopenedStore,
          deviceId: "device-b5-1",
          protocolVersion: 2,
          pullPageLimit: 1,
          maxPullPages: 10,
          nowMs: () => Date.parse("2026-12-08T10:02:05Z"),
          jitterRandom: () => 0.5,
        });
        const finalRes = await pagedCoord2.syncOnce();
        expect(finalRes.status).toBe("OK");
        expect(finalRes.pushedCount).toBe(1);
        expect(finalRes.conflictCount).toBe(0);
        expect(pushedBudgets).toEqual([{ operation_id: "op-coord-budget", base_version: 2 }]);
      } finally {
        await reopenedDb.closeAsync();
      }
    } finally {
      fs.rmSync(h.tmpDir, { recursive: true, force: true });
    }
  });

  it("validates HardBooking reattachment targets, booked-day windows, and valid redirects before offline optimistic apply", async () => {
    const tripId = "11111111-1111-4111-8111-111111111111";
    const planId = "55555555-5555-4555-8555-555555555555";
    const scopeId = tripScopeId(tripId);

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b5-hb-reattach-"));
    const db = await RealSqliteBridgeAdapter.open(path.join(tmpDir, "account.db"));
    const store = new SyncStore(db);
    await store.initialize();

    try {
      // 1. Removing l2 with HardBooking targeting l2 MUST reject REATTACH_IF_VALID with HARD_BOOKING_REATTACH_INVALID
      const planWithRemovedLegHb = makeWirePlan({
        id: planId,
        trip_id: tripId,
        plan_revision: 1,
        bookings: [
          {
            booking_id: "hb-l2",
            title: "Osaka Non-Refundable Hotel",
            is_hard_booking: true,
            target_kind: "LEG",
            target_id: "l2",
            scheduled_day: 4,
            status: "ACTIVE",
          },
        ],
      });
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:200:2",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:200:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-1",
            payload: makeTripDto({ id: tripId, version: 1, status: "PLANNING" }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:200:2",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-2",
            payload: planWithRemovedLegHb,
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      await expect(
        store.queueOfflineTripPlanStructureChange({
          operationId: "op-remove-l2-invalid-reattach",
          planId,
          command: { type: "RemoveTripLeg", leg_key: "l2" },
          decisions: {
            hard_booking_actions: [["hb-l2", "REATTACH_IF_VALID"]],
            transit_data_actions: [["tr-1", "KEEP_IN_NEEDS_REVIEW"]],
            day_trip_actions: [],
            confirm_adjacent_city_merge: false,
            confirm_pinned_swap: false,
            confirm_apply_with_red_conflicts: false,
          },
          clientCreatedAtIso: "2026-12-08T10:00:00Z",
        })
      ).rejects.toMatchObject({ code: "HARD_BOOKING_REATTACH_INVALID" });

      // Atomic rollback: zero pending ops or optimistic overlays written
      expect(await store.listAllPendingOperations()).toEqual([]);
      expect((await store.getTripPlan(planId))?.hasOptimisticStructuralOverlay).toBe(false);

      // 2. Booked-day outside shifted leg window MUST also reject REATTACH_IF_VALID
      let windowErr: unknown = null;
      try {
        evaluateOfflineTripPlanStructureChange({
          wirePlan: planWithRemovedLegHb,
          tripState: "PLANNING",
          wireCommand: {
            type: "InsertTripLeg",
            insert_index: 1,
            duration_strategy: "EXTEND_TRIP",
            added_days: 2,
            redistributed_leg_nights: [],
            new_leg: {
              leg_key: "l-kyt",
              city_code: "KYT",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              start_day: 3,
              end_day: 5,
              nights: 2,
              estimated_minor: "30000",
            },
          },
          wireDecisions: {
            hard_booking_actions: [["hb-l2", "REATTACH_IF_VALID"]],
            transit_data_actions: [["tr-1", "KEEP_IN_NEEDS_REVIEW"]],
            day_trip_actions: [],
          },
          nowUtcIso: "2026-12-08T10:00:00Z",
        });
      } catch (err) {
        windowErr = err;
      }
      expect(windowErr).toBeInstanceOf(RouteDomainErrorTs);
      expect((windowErr as RouteDomainErrorTs).code).toBe("HARD_BOOKING_REATTACH_INVALID");

      // 3. Explicit MOVE_TO_NEEDS_REVIEW succeeds and records HARD_BOOKING Needs Review entry
      const moved = await store.queueOfflineTripPlanStructureChange({
        operationId: "op-remove-l2-needs-review",
        planId,
        command: { type: "RemoveTripLeg", leg_key: "l2" },
        decisions: {
          hard_booking_actions: [["hb-l2", "MOVE_TO_NEEDS_REVIEW"]],
          transit_data_actions: [["tr-1", "KEEP_IN_NEEDS_REVIEW"]],
          day_trip_actions: [],
        },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });
      const movedBookings = moved.evaluation.optimisticWirePlan.bookings as Array<
        Record<string, unknown>
      >;
      expect(movedBookings[0]).toMatchObject({ booking_id: "hb-l2", status: "NEEDS_REVIEW" });
      const movedNr = moved.evaluation.optimisticWirePlan.needs_review as Array<
        Record<string, unknown>
      >;
      expect(movedNr).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            entry_key: "nr-hb-hb-l2",
            source_kind: "HARD_BOOKING",
            source_id: "hb-l2",
            resolution_status: "OPEN",
          }),
        ])
      );

      // 4. Valid-target redirect on adjacent same-city merge (l3 -> l1) preserves ACTIVE booking on merged target
      const mergePlanWire = makeWirePlan({
        id: planId,
        trip_id: tripId,
        total_days: 7,
        legs: [
          {
            leg_key: "l1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 1,
            end_day: 3,
            nights: 2,
            requires_lodging: true,
            started: false,
            estimated_minor: "40000",
          },
          {
            leg_key: "l2",
            position: 1,
            city_code: "OSA",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 3,
            end_day: 5,
            nights: 2,
            requires_lodging: true,
            started: false,
            estimated_minor: "30000",
          },
          {
            leg_key: "l3",
            position: 2,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 5,
            end_day: 7,
            nights: 2,
            requires_lodging: true,
            started: false,
            estimated_minor: "40000",
          },
        ],
        inter_leg_transits: [
          {
            transit_key: "tr-1",
            position: 0,
            from_leg_key: "l1",
            to_leg_key: "l2",
            status: "UNSPECIFIED",
            options: [],
            selected_option_id: null,
            overnight_kind: "NONE",
            overnight_nights: 0,
            departure_day: 3,
            departure_minute_of_day: null,
            started: false,
            estimated_minor: null,
            estimated_duration_minutes: null,
            included_in_main_ticket: false,
          },
          {
            transit_key: "tr-2",
            position: 1,
            from_leg_key: "l2",
            to_leg_key: "l3",
            status: "UNSPECIFIED",
            options: [],
            selected_option_id: null,
            overnight_kind: "NONE",
            overnight_nights: 0,
            departure_day: 5,
            departure_minute_of_day: null,
            started: false,
            estimated_minor: null,
            estimated_duration_minutes: null,
            included_in_main_ticket: false,
          },
        ],
        bookings: [
          {
            booking_id: "hb-l3",
            title: "Tokyo Finale Dinner",
            is_hard_booking: true,
            target_kind: "LEG",
            target_id: "l3",
            scheduled_day: 5,
            status: "ACTIVE",
          },
        ],
      });
      const mergedEval = evaluateOfflineTripPlanStructureChange({
        wirePlan: mergePlanWire,
        tripState: "PLANNING",
        wireCommand: { type: "RemoveTripLeg", leg_key: "l2" },
        wireDecisions: {
          hard_booking_actions: [["hb-l3", "REATTACH_IF_VALID"]],
          transit_data_actions: [],
          day_trip_actions: [],
          confirm_adjacent_city_merge: true,
        },
        nowUtcIso: "2026-12-08T10:02:00Z",
      });
      const redirectedBookings = mergedEval.optimisticWirePlan.bookings as Array<
        Record<string, unknown>
      >;
      expect(redirectedBookings[0]).toMatchObject({
        booking_id: "hb-l3",
        target_kind: "LEG",
        target_id: "l1",
        status: "ACTIVE",
      });

      // 5. Valid-target redirect on PromoteDayTripToTripLeg redirects DAY_TRIP booking -> LEG
      const promoPlanWire = makeWirePlan({
        id: planId,
        trip_id: tripId,
        total_days: 7,
        legs: [
          {
            leg_key: "l1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 1,
            end_day: 5,
            nights: 4,
            requires_lodging: true,
            started: false,
            estimated_minor: "80000",
          },
          {
            leg_key: "l2",
            position: 1,
            city_code: "OSA",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 5,
            end_day: 7,
            nights: 2,
            requires_lodging: true,
            started: false,
            estimated_minor: "40000",
          },
        ],
        inter_leg_transits: [
          {
            transit_key: "tr-1",
            position: 0,
            from_leg_key: "l1",
            to_leg_key: "l2",
            status: "UNSPECIFIED",
            options: [],
            selected_option_id: null,
            overnight_kind: "NONE",
            overnight_nights: 0,
            departure_day: 5,
            departure_minute_of_day: null,
            started: false,
            estimated_minor: null,
            estimated_duration_minutes: null,
            included_in_main_ticket: false,
          },
        ],
        day_trips: [
          {
            day_trip_key: "dt-1",
            base_leg_key: "l1",
            city_code: "NIK",
            country_code: "JP",
            scheduled_day: 3,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "12000",
            notes: "",
          },
        ],
        bookings: [
          {
            booking_id: "hb-dt",
            title: "Nikko Shrine Tour",
            is_hard_booking: true,
            target_kind: "DAY_TRIP",
            target_id: "dt-1",
            scheduled_day: 3,
            status: "ACTIVE",
          },
        ],
      });
      const promoEval = evaluateOfflineTripPlanStructureChange({
        wirePlan: promoPlanWire,
        tripState: "PLANNING",
        wireCommand: {
          type: "PromoteDayTripToTripLeg",
          day_trip_key: "dt-1",
          new_leg_key: "l-nik",
          new_leg_timezone: "Asia/Tokyo",
          nights: 1,
          split_base_leg: true,
          return_leg_key: "l1-return",
          added_days: 1,
          duration_strategy: "EXTEND_TRIP",
          redistributed_leg_nights: [],
        },
        wireDecisions: {
          hard_booking_actions: [["hb-dt", "REATTACH_IF_VALID"]],
          transit_data_actions: [],
          day_trip_actions: [],
        },
        nowUtcIso: "2026-12-08T10:03:00Z",
      });
      expect(
        (promoEval.optimisticWirePlan.bookings as Array<Record<string, unknown>>)[0]
      ).toMatchObject({
        booking_id: "hb-dt",
        target_kind: "LEG",
        target_id: "l-nik",
        status: "ACTIVE",
      });
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("reconciles materialized_events after offline structural edits, refreshing unchanged metadata and preserving fixed HardBooking instants", () => {
    const planWire = makeWirePlan({
      schedule_items: [
        {
          item_id: "flex-move",
          leg_id: "l1",
          day_trip_id: null,
          title: "Meiji Shrine",
          day_index: 1,
          start_minute: 600,
          end_minute: 660,
          fixity: "FLEXIBLE",
          booking_id: null,
          participants: ["owner"],
          status: "SCHEDULED",
        },
        {
          item_id: "flex-extend",
          leg_id: "l1",
          day_trip_id: null,
          title: "Shibuya Walk",
          day_index: 1,
          start_minute: 840,
          end_minute: 900,
          fixity: "FLEXIBLE",
          booking_id: null,
          participants: ["owner"],
          status: "SCHEDULED",
        },
        {
          item_id: "hb-fixed",
          leg_id: "l1",
          day_trip_id: null,
          title: "TeamLab Ticket",
          day_index: 1,
          start_minute: 540,
          end_minute: 600,
          fixity: "HARD_BOOKING",
          booking_id: "bk-1",
          participants: ["owner"],
          status: "SCHEDULED",
        },
        {
          item_id: "hb-parked",
          leg_id: "l1",
          day_trip_id: null,
          title: "Parked Flight Transfer",
          day_index: null,
          start_minute: 480,
          end_minute: 540,
          fixity: "HARD_BOOKING",
          booking_id: "bk-2",
          participants: ["owner"],
          status: "UNSCHEDULED",
        },
      ],
      materialized_events: [
        {
          item_id: "flex-move",
          title: "Meiji Shrine",
          time_basis: "FIXED_LOCAL",
          day_index: 1,
          local_date: "2026-10-10",
          local_time: "10:00:00",
          iana_timezone: "Asia/Tokyo",
          utc_instant: "2026-10-10T01:00:00Z",
          offset_at_confirmation_seconds: 32400,
          fold: 0,
          disambiguation: null,
          nonexistent_policy: null,
          duration_minutes: 60,
          is_hard_booking: false,
          tzdb_version: "2025a",
        },
        {
          item_id: "flex-extend",
          title: "Shibuya Walk",
          time_basis: "FIXED_LOCAL",
          day_index: 1,
          local_date: "2026-10-10",
          local_time: "14:00:00",
          iana_timezone: "Asia/Tokyo",
          utc_instant: "2026-10-10T05:00:00Z",
          offset_at_confirmation_seconds: 32400,
          fold: 0,
          disambiguation: null,
          nonexistent_policy: null,
          duration_minutes: 60,
          is_hard_booking: false,
          tzdb_version: "2025a",
        },
        {
          item_id: "hb-fixed",
          title: "TeamLab Ticket",
          time_basis: "FIXED_INSTANT",
          day_index: 1,
          local_date: "2026-10-10",
          local_time: "09:00:00",
          iana_timezone: "Asia/Tokyo",
          utc_instant: "2026-10-10T00:00:00Z",
          offset_at_confirmation_seconds: 32400,
          fold: 0,
          disambiguation: null,
          nonexistent_policy: null,
          duration_minutes: 60,
          is_hard_booking: true,
          tzdb_version: "2025a",
        },
        {
          item_id: "hb-parked",
          title: "Parked Flight Transfer",
          time_basis: "FIXED_INSTANT",
          day_index: null,
          local_date: "2026-10-09",
          local_time: "08:00:00",
          iana_timezone: "Asia/Tokyo",
          utc_instant: "2026-10-08T23:00:00Z",
          offset_at_confirmation_seconds: 32400,
          fold: 0,
          disambiguation: null,
          nonexistent_policy: null,
          duration_minutes: 60,
          is_hard_booking: true,
          tzdb_version: "2025a",
        },
      ],
    });

    const evalRes = evaluateOfflineTripPlanStructureChange({
      wirePlan: planWire,
      tripState: "PLANNING",
      wireCommand: {
        type: "ApplyScheduleProposal",
        proposals: [
          {
            item_id: "flex-move",
            new_day_index: 2,
            new_start_minute: 600,
            new_end_minute: 660,
          },
          {
            item_id: "flex-extend",
            new_day_index: 1,
            new_start_minute: 840,
            new_end_minute: 960,
          },
        ],
      },
      nowUtcIso: "2026-12-08T10:00:00Z",
    });

    const events = evalRes.optimisticWirePlan.materialized_events as Array<Record<string, unknown>>;
    expect(events.map((e) => e.item_id)).toEqual(["flex-extend", "hb-fixed", "hb-parked"]);
    expect(events.find((e) => e.item_id === "flex-move")).toBeUndefined();
    expect(events.find((e) => e.item_id === "flex-extend")).toMatchObject({
      day_index: 1,
      local_time: "14:00:00",
      utc_instant: "2026-10-10T05:00:00Z",
      duration_minutes: 120,
    });
    expect(events.find((e) => e.item_id === "hb-fixed")).toMatchObject({
      time_basis: "FIXED_INSTANT",
      day_index: 1,
      utc_instant: "2026-10-10T00:00:00Z",
      is_hard_booking: true,
    });
    expect(events.find((e) => e.item_id === "hb-parked")).toMatchObject({
      time_basis: "FIXED_INSTANT",
      day_index: null,
      utc_instant: "2026-10-08T23:00:00Z",
      is_hard_booking: true,
    });
  });

  it("clears duplicated estimated_minor on split return leg during PromoteDayTripToTripLeg and matches Python subsequent preview hash", () => {
    const planWire = makeWirePlan({
      id: "55555555-5555-4555-8555-555555555555",
      plan_revision: 1,
      total_days: 7,
      legs: [
        {
          leg_key: "l1",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 5,
          nights: 4,
          requires_lodging: true,
          started: false,
          estimated_minor: "80000",
        },
        {
          leg_key: "l2",
          position: 1,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 5,
          end_day: 7,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "40000",
        },
      ],
      inter_leg_transits: [
        {
          transit_key: "tr-1",
          position: 0,
          from_leg_key: "l1",
          to_leg_key: "l2",
          status: "UNSPECIFIED",
          options: [],
          selected_option_id: null,
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 5,
          departure_minute_of_day: null,
          started: false,
          estimated_minor: null,
          estimated_duration_minutes: null,
          included_in_main_ticket: false,
        },
      ],
      day_trips: [
        {
          day_trip_key: "dt-1",
          base_leg_key: "l1",
          city_code: "NIK",
          country_code: "JP",
          scheduled_day: 3,
          return_minute_of_day: 1080,
          place_ids: [],
          estimated_minor: "12000",
          notes: "",
        },
      ],
    });

    const promoEval = evaluateOfflineTripPlanStructureChange({
      wirePlan: planWire,
      tripState: "PLANNING",
      wireCommand: {
        type: "PromoteDayTripToTripLeg",
        day_trip_key: "dt-1",
        new_leg_key: "l-nik",
        new_leg_timezone: "Asia/Tokyo",
        nights: 1,
        split_base_leg: true,
        return_leg_key: "l1-return",
        added_days: 1,
        duration_strategy: "EXTEND_TRIP",
        redistributed_leg_nights: [],
      },
      nowUtcIso: "2026-12-08T10:00:00Z",
    });

    // Exact Python golden preview_input_hash for PromoteDayTripToTripLeg
    expect(promoEval.preview.preview_input_hash).toBe(
      "57c3dbfa90faaac9a61c8015df0eeae63556b21f7bf74a5bbb43723f85427cde"
    );

    const optLegs = promoEval.optimisticWirePlan.legs as Array<Record<string, unknown>>;
    expect(optLegs.map((l) => [l.leg_key, l.start_day, l.end_day, l.nights, l.estimated_minor])).toEqual([
      ["l1", 1, 3, 2, "80000"],
      ["l-nik", 3, 4, 1, "12000"],
      ["l1-return", 4, 6, 2, null],
      ["l2", 6, 8, 2, "40000"],
    ]);

    // Subsequent offline structural preview over the optimistic plan must match Python golden hash
    // verbatim (which fails if l1-return duplicated estimated_minor = "80000")!
    const followUpEval = evaluateOfflineTripPlanStructureChange({
      wirePlan: promoEval.optimisticWirePlan,
      tripState: "PLANNING",
      wireCommand: { type: "RemoveTripLeg", leg_key: "l2" },
      nowUtcIso: "2026-12-08T10:00:00Z",
    });
    expect(followUpEval.preview.preview_input_hash).toBe(
      "54b117a84f8f019be6789f66f7ef5193d14cdfe00d73e0a8a62115e03e1db910"
    );
  });

  it("preserves resolution_status and resolved_at on existing Needs Review entries while defaulting newly created entries to OPEN", () => {
    const planWire = makeWirePlan({
      schedule_items: [
        {
          item_id: "hb-slot",
          leg_id: "l1",
          day_trip_id: null,
          title: "Reserved Museum Entry",
          day_index: 2,
          start_minute: 600,
          end_minute: 660,
          fixity: "HARD_BOOKING",
          booking_id: "bk-1",
          participants: ["owner"],
          status: "SCHEDULED",
        },
        {
          item_id: "flex-1",
          leg_id: "l1",
          day_trip_id: null,
          title: "Cafe Visit",
          day_index: 1,
          start_minute: 600,
          end_minute: 660,
          fixity: "FLEXIBLE",
          booking_id: null,
          participants: ["owner"],
          status: "SCHEDULED",
        },
      ],
      needs_review: [
        {
          entry_key: "nr-old-resolved",
          source_kind: "TRANSIT",
          source_id: "tr-old",
          reason: "STRUCTURAL_ROUTE_CHANGE",
          original_target_id: "l0->l1",
          resolution_status: "RESOLVED",
          resolved_at: "2026-12-08T08:15:00Z",
        },
        {
          entry_key: "nr-old-open",
          source_kind: "BOOKING",
          source_id: "bk-old",
          reason: "STRUCTURAL_ROUTE_CHANGE",
          original_target_id: "l0",
          resolution_status: "OPEN",
          resolved_at: null,
        },
      ],
    });

    // Unrelated schedule move preserves existing RESOLVED metadata verbatim
    const nonConflictEval = evaluateOfflineTripPlanStructureChange({
      wirePlan: planWire,
      tripState: "PLANNING",
      wireCommand: {
        type: "ApplyScheduleProposal",
        proposals: [
          {
            item_id: "flex-1",
            new_day_index: 1,
            new_start_minute: 720,
            new_end_minute: 780,
          },
        ],
      },
      nowUtcIso: "2026-12-08T10:00:00Z",
    });
    expect(nonConflictEval.optimisticWirePlan.needs_review).toEqual([
      {
        entry_key: "nr-old-resolved",
        source_kind: "TRANSIT",
        source_id: "tr-old",
        reason: "STRUCTURAL_ROUTE_CHANGE",
        original_target_id: "l0->l1",
        resolution_status: "RESOLVED",
        resolved_at: "2026-12-08T08:15:00Z",
      },
      {
        entry_key: "nr-old-open",
        source_kind: "BOOKING",
        source_id: "bk-old",
        reason: "STRUCTURAL_ROUTE_CHANGE",
        original_target_id: "l0",
        resolution_status: "OPEN",
        resolved_at: null,
      },
    ]);

    // Edit that ALSO introduces a new Needs Review entry preserves RESOLVED while defaulting new entry to OPEN/null
    const conflictEval = evaluateOfflineTripPlanStructureChange({
      wirePlan: planWire,
      tripState: "PLANNING",
      wireCommand: {
        type: "ApplyScheduleProposal",
        proposals: [
          {
            item_id: "flex-1",
            new_day_index: 2,
            new_start_minute: 615,
            new_end_minute: 675,
          },
        ],
      },
      wireDecisions: {
        confirm_apply_with_red_conflicts: true,
      },
      nowUtcIso: "2026-12-08T10:01:00Z",
    });
    expect(conflictEval.optimisticWirePlan.needs_review).toEqual([
      {
        entry_key: "nr-old-resolved",
        source_kind: "TRANSIT",
        source_id: "tr-old",
        reason: "STRUCTURAL_ROUTE_CHANGE",
        original_target_id: "l0->l1",
        resolution_status: "RESOLVED",
        resolved_at: "2026-12-08T08:15:00Z",
      },
      {
        entry_key: "nr-old-open",
        source_kind: "BOOKING",
        source_id: "bk-old",
        reason: "STRUCTURAL_ROUTE_CHANGE",
        original_target_id: "l0",
        resolution_status: "OPEN",
        resolved_at: null,
      },
      {
        entry_key: "nr-conflict-flex-1",
        source_kind: "SCHEDULE_ITEM",
        source_id: "flex-1",
        reason: "HARD_BOOKING_TIME_CONFLICT",
        original_target_id: "flex-1",
        resolution_status: "OPEN",
        resolved_at: null,
      },
    ]);
  });

  it("preserves incomplete multi-entity reconciliation across 410 snapshot recovery so dependent uncached budget ops never upload with null baseVersion", async () => {
    const tripId = "11111111-1111-4111-8111-111111111111";
    const planId = "55555555-5555-4555-8555-555555555555";
    const budgetId = "66666666-6666-4666-8666-666666666666";
    const scopeId = tripScopeId(tripId);

    // Part A: Full SyncCoordinator flow (Page 1 trip v2 has_more=true -> Page 2 410 snapshot with budget v1 -> replay start_known_route -> rebase budget edit to 1)
    const pushedCommands: Array<readonly [string, number | null]> = [];
    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      const parsedBody = bodyText ? JSON.parse(bodyText) : undefined;

      if (url.pathname === "/api/v1/sync/changes") {
        const cur = url.searchParams.get("cursor");
        if (cur === "v2:100:1") {
          return jsonResponse(200, {
            protocol_version: 2,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [
              {
                change_seq: 10,
                cursor: "v2:200:10",
                scope_id: scopeId,
                entity_type: "trip",
                entity_id: tripId,
                change_type: "UPSERT",
                entity_version: 2,
                origin_operation_id: "op-start-known-410",
                payload: makeTripDto({ id: tripId, version: 2, status: "PLANNING" }),
                occurred_at: "2026-12-08T10:02:00Z",
              },
            ],
            next_cursor: "v2:200:10",
            has_more: true,
            server_time: "2026-12-08T10:02:01Z",
          } satisfies SyncChangesResponseDto);
        }
        if (cur === "v2:200:10") {
          return jsonResponse(
            410,
            problemBody(
              410,
              "SYNC_CURSOR_EXPIRED",
              "Cursor compacted between pull pages; resync via snapshot.",
              {
                entitlement_events: [],
                next_control_cursor: ZERO_CURSOR,
              }
            )
          );
        }
        return jsonResponse(200, {
          protocol_version: 2,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: cur ?? "v2:200:15",
          has_more: false,
          server_time: "2026-12-08T10:02:04Z",
        } satisfies SyncChangesResponseDto);
      }

      if (url.pathname === "/api/v1/sync/snapshot") {
        const baseSnap: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
          protocol_version: 2,
          snapshot_cursor: "v2:200:15",
          latest_control_cursor: ZERO_CURSOR,
          authorized_scopes: [{ scope_id: scopeId, scope_version: 1, key_epoch: 1 }],
          items: [makeTripDto({ id: tripId, version: 2, status: "PLANNING" })],
          tombstones: [],
          candidate_routes: [],
          candidate_route_tombstones: [],
          trip_plans: [makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 1 })],
          trip_budgets: [makeWireBudget({ id: budgetId, trip_id: tripId, version: 1 })],
          places: [],
          wishlist_items: [],
          wishlist_item_tombstones: [],
          generated_at: "2026-12-08T10:02:03Z",
        };
        return jsonResponse(200, {
          ...baseSnap,
          checksum_sha256: computeSnapshotChecksumV2(baseSnap),
        });
      }

      if (url.pathname === "/api/v1/sync/commands") {
        const req = parsedBody as {
          operation_id: string;
          command_type: string;
          base_version: number | null;
        };
        pushedCommands.push([req.operation_id, req.base_version]);
        if (req.operation_id === "op-start-known-410") {
          expect(req.base_version).toBe(1);
          return jsonResponse(200, {
            operation_id: req.operation_id,
            replayed: true,
            entity_type: "trip",
            entity_id: tripId,
            scope_id: scopeId,
            version: 2,
            change_seq: 10,
            server_trip: makeTripDto({ id: tripId, version: 2, status: "PLANNING" }),
            affected_entities: [
              {
                entity_type: "trip",
                entity_id: tripId,
                scope_id: scopeId,
                committed_version: 2,
                change_seq: 10,
                deleted_at: null,
                snapshot: makeTripDto({ id: tripId, version: 2, status: "PLANNING" }),
              },
              {
                entity_type: "trip_plan",
                entity_id: planId,
                scope_id: scopeId,
                committed_version: 1,
                change_seq: 11,
                deleted_at: null,
                snapshot: makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 1 }),
              },
              {
                entity_type: "trip_budget",
                entity_id: budgetId,
                scope_id: scopeId,
                committed_version: 1,
                change_seq: 12,
                deleted_at: null,
                snapshot: makeWireBudget({ id: budgetId, trip_id: tripId, version: 1 }),
              },
            ],
            applied_at: "2026-12-08T10:02:00Z",
          } satisfies SyncCommandResponseDto);
        }
        if (req.operation_id === "op-budget-null-base-410") {
          // Must have been rebased from null -> 1 before upload (never null -> terminal 422)!
          expect(req.base_version).toBe(1);
          return jsonResponse(200, {
            operation_id: req.operation_id,
            replayed: false,
            entity_type: "trip_budget",
            entity_id: budgetId,
            scope_id: scopeId,
            version: 2,
            change_seq: 16,
            server_trip: makeTripDto({ id: tripId, version: 2, status: "PLANNING" }),
            affected_entities: [
              {
                entity_type: "trip_budget",
                entity_id: budgetId,
                scope_id: scopeId,
                committed_version: 2,
                change_seq: 16,
                deleted_at: null,
                snapshot: makeWireBudget({ id: budgetId, trip_id: tripId, version: 2 }),
              },
            ],
            applied_at: "2026-12-08T10:02:05Z",
          } satisfies SyncCommandResponseDto);
        }
      }

      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB5Harness({ apiFetch });
    try {
      // Seed ONLY trip v1 (budget is NOT cached yet so dependent budget op gets baseVersion=null)
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:100:1",
        hasMore: false,
        changes: [
          {
            change_seq: 1,
            cursor: "v2:100:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-1",
            payload: makeTripDto({ id: tripId, version: 1, status: "EXPLORING" }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      await h.store.queueCommand({
        operationId: "op-start-known-410",
        commandType: "trip.start_known_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 1,
        payload: { total_days: 5, legs: [{ leg_key: "l1", city_code: "TYO" }] },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });
      const depBudget = await h.store.queueCommand({
        operationId: "op-budget-null-base-410",
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budgetId,
        scopeId,
        payload: { estimate_key: "lodging-1", amount_minor: "50000" },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });
      expect(depBudget.baseVersion).toBeNull();

      const res = await h.coordinator.syncOnce();
      expect(res.status).toBe("OK");
      expect(res.resyncedFromSnapshot).toBe(true);
      expect(res.pushedCount).toBe(2);
      expect(res.replayedCount).toBe(1);
      expect(res.terminalFailureCount).toBe(0);
      expect(pushedCommands).toEqual([
        ["op-start-known-410", 1],
        ["op-budget-null-base-410", 1],
      ]);
      expect(await h.store.listAllPendingOperations()).toEqual([]);
      expect((await h.store.getTripBudgetForTrip(tripId))?.version).toBe(2);
    } finally {
      await h.cleanup();
    }

    // Part B: Direct SyncStore applyPullBatch (without hasMore) -> restart -> applySnapshotResync
    // must restore the replayable command at its original seq before dependent null-base budget op,
    // AND existing v2 DBs with the legacy 3-column reconciled_pull_origins schema upgrade cleanly.
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b5-410-direct-"));
    const dbPath = path.join(tmpDir, "account.db");
    let db = await RealSqliteBridgeAdapter.open(dbPath);
    let store = new SyncStore(db);
    await store.initialize();
    try {
      // Simulate pre-existing v2 DB having the old 3-column reconciled_pull_origins table
      await db.runAsync("DROP TABLE reconciled_pull_origins");
      await db.runAsync(
        "CREATE TABLE reconciled_pull_origins (operation_id TEXT PRIMARY KEY NOT NULL, scope_id TEXT NOT NULL, reconciled_at TEXT NOT NULL)"
      );
      await store.initialize(); // must upgrade table columns idempotently without error

      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:100:1",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:100:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-direct",
            payload: makeTripDto({ id: tripId, version: 1, status: "EXPLORING" }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      const startOp = await store.queueCommand({
        operationId: "op-start-direct",
        commandType: "trip.start_known_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 1,
        payload: { total_days: 5 },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });
      const budgetOp = await store.queueCommand({
        operationId: "op-budget-direct",
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budgetId,
        scopeId,
        payload: { estimate_key: "food-direct" },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });
      expect(budgetOp.baseVersion).toBeNull();

      // Page 1 arrives without hasMore, delivering only trip v2
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:200:10",
        changes: [
          {
            change_seq: 10,
            cursor: "v2:200:10",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "op-start-direct",
            payload: makeTripDto({ id: tripId, version: 2, status: "PLANNING" }),
            occurred_at: "2026-12-08T10:02:00Z",
          },
        ],
      });

      // Restart and recover via snapshot (skipping page 2 budget v1 change)
      await db.closeAsync();
      db = await RealSqliteBridgeAdapter.open(dbPath);
      store = new SyncStore(db);
      await store.initialize();

      const snapBody: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
        protocol_version: 2,
        snapshot_cursor: "v2:200:15",
        latest_control_cursor: ZERO_CURSOR,
        authorized_scopes: [{ scope_id: scopeId, scope_version: 1, key_epoch: 1 }],
        items: [makeTripDto({ id: tripId, version: 2, status: "PLANNING" })],
        tombstones: [],
        candidate_routes: [],
        candidate_route_tombstones: [],
        trip_plans: [makeWirePlan({ id: planId, trip_id: tripId, plan_revision: 1 })],
        trip_budgets: [makeWireBudget({ id: budgetId, trip_id: tripId, version: 1 })],
        places: [],
        wishlist_items: [],
        wishlist_item_tombstones: [],
        generated_at: "2026-12-08T10:02:03Z",
      };
      await store.applySnapshotResync({
        ...snapBody,
        checksum_sha256: computeSnapshotChecksumV2(snapBody),
      });

      // Replayable op-start-direct MUST be restored ahead of op-budget-direct!
      const nextAfterSnap = await store.getNextUploadableOperation();
      expect(nextAfterSnap).toMatchObject({
        seq: startOp.seq,
        operationId: "op-start-direct",
        baseVersion: 1,
      });

      await store.applyCommandAck({
        operationId: "op-start-direct",
        entityType: "trip",
        entityId: tripId,
        committedVersion: 2,
        serverTrip: makeTripDto({ id: tripId, version: 2, status: "PLANNING" }),
        affectedEntities: [
          {
            entity_type: "trip",
            entity_id: tripId,
            scope_id: scopeId,
            committed_version: 2,
            change_seq: 10,
            deleted_at: null,
            snapshot: makeTripDto({ id: tripId, version: 2, status: "PLANNING" }),
          },
          {
            entity_type: "trip_budget",
            entity_id: budgetId,
            scope_id: scopeId,
            committed_version: 1,
            change_seq: 12,
            deleted_at: null,
            snapshot: makeWireBudget({ id: budgetId, trip_id: tripId, version: 1 }),
          },
        ],
      });

      expect(await store.getNextUploadableOperation()).toMatchObject({
        operationId: "op-budget-direct",
        baseVersion: 1,
      });
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("preserves place_ids and notes on offline AddDayTrip and transfers place_ids to wishlist on subsequent offline RemoveDayTrip", async () => {
    const tripId = "11111111-1111-4111-8111-111111111111";
    const planId = "55555555-5555-4555-8555-555555555555";
    const scopeId = tripScopeId(tripId);

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b5-add-remove-dt-"));
    const db = await RealSqliteBridgeAdapter.open(path.join(tmpDir, "account.db"));
    const store = new SyncStore(db);
    await store.initialize();

    try {
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:300:2",
        hasMore: false,
        changes: [
          {
            change_seq: 1,
            cursor: "v2:300:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-1",
            payload: makeTripDto({ id: tripId, version: 1, status: "PLANNING" }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:300:2",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-2",
            payload: makeWirePlan({
              id: planId,
              trip_id: tripId,
              day_trips: [],
              wishlist_place_ids: [],
            }),
            occurred_at: "2026-12-08T09:00:00Z",
          },
        ],
      });

      // 1. Offline AddDayTrip with place_ids and notes
      await store.queueOfflineTripPlanStructureChange({
        operationId: "op-add-dt-offline",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-kamakura",
            base_leg_key: "l1",
            city_code: "KAM",
            country_code: "JP",
            scheduled_day: 2,
            return_minute_of_day: 1080,
            place_ids: ["museum-1", "shrine-2"],
            estimated_minor: "9000",
            notes: "Take early Yokosuka line",
          },
        },
        clientCreatedAtIso: "2026-12-08T10:00:00Z",
      });

      const afterAdd = await store.getTripPlan(planId);
      expect(afterAdd?.data.day_trips).toEqual([
        {
          day_trip_key: "dt-kamakura",
          base_leg_key: "l1",
          city_code: "KAM",
          country_code: "JP",
          scheduled_day: 2,
          return_minute_of_day: 1080,
          place_ids: ["museum-1", "shrine-2"],
          estimated_minor: "9000",
          notes: "Take early Yokosuka line",
        },
      ]);

      // 2. Offline RemoveDayTrip before syncing MUST transfer place_ids to wishlist_place_ids
      await store.queueOfflineTripPlanStructureChange({
        operationId: "op-remove-dt-offline",
        planId,
        command: {
          type: "RemoveDayTrip",
          day_trip_key: "dt-kamakura",
        },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });

      const afterRemove = await store.getTripPlan(planId);
      expect(afterRemove?.data.day_trips).toEqual([]);
      expect(afterRemove?.data.wishlist_place_ids).toEqual(["museum-1", "shrine-2"]);
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("matches backend 60-minute fallback for zero-duration transits on both scheduled and parked HardBooking materialized events", () => {
    const planWire = makeWirePlan({
      total_days: 7,
      legs: [
        {
          leg_key: "l1",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 3,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "40000",
        },
        {
          leg_key: "l2",
          position: 1,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 3,
          end_day: 5,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "30000",
        },
        {
          leg_key: "l3",
          position: 2,
          city_code: "KYT",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 5,
          end_day: 7,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "30000",
        },
      ],
      inter_leg_transits: [
        {
          transit_key: "tr-sched-zero",
          position: 0,
          from_leg_key: "l1",
          to_leg_key: "l2",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 3,
          departure_minute_of_day: 600,
          started: false,
          estimated_minor: "14000",
          estimated_duration_minutes: 0,
          included_in_main_ticket: false,
        },
        {
          transit_key: "tr-parked-zero",
          position: 1,
          from_leg_key: "l2",
          to_leg_key: "l3",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: null,
          departure_minute_of_day: 720,
          started: false,
          estimated_minor: "5000",
          estimated_duration_minutes: 0,
          included_in_main_ticket: false,
        },
      ],
      bookings: [
        {
          booking_id: "hb-tr-parked",
          title: "Express Rail Ticket",
          is_hard_booking: true,
          target_kind: "TRANSIT",
          target_id: "tr-parked-zero",
          scheduled_day: null,
          status: "NEEDS_REVIEW",
        },
      ],
      schedule_items: [
        {
          item_id: "flex-unrelated",
          leg_id: "l1",
          day_trip_id: null,
          title: "Park Stroll",
          day_index: 1,
          start_minute: 600,
          end_minute: 660,
          fixity: "FLEXIBLE",
          booking_id: null,
          participants: ["owner"],
          status: "SCHEDULED",
        },
      ],
      materialized_events: [
        {
          item_id: "transit:tr-sched-zero",
          title: "Transit l1 -> l2",
          time_basis: "FIXED_INSTANT",
          day_index: 3,
          local_date: "2026-10-12",
          local_time: "10:00:00",
          iana_timezone: "Asia/Tokyo",
          utc_instant: "2026-10-12T01:00:00Z",
          offset_at_confirmation_seconds: 32400,
          fold: 0,
          disambiguation: null,
          nonexistent_policy: null,
          duration_minutes: 60,
          is_hard_booking: false,
          tzdb_version: "2025a",
        },
        {
          item_id: "transit:tr-parked-zero",
          title: "Transit l2 -> l3",
          time_basis: "FIXED_INSTANT",
          day_index: null,
          local_date: "2026-10-14",
          local_time: "12:00:00",
          iana_timezone: "Asia/Tokyo",
          utc_instant: "2026-10-14T03:00:00Z",
          offset_at_confirmation_seconds: 32400,
          fold: 0,
          disambiguation: null,
          nonexistent_policy: null,
          duration_minutes: 60,
          is_hard_booking: true,
          tzdb_version: "2025a",
        },
      ],
    });

    const evalRes = evaluateOfflineTripPlanStructureChange({
      wirePlan: planWire,
      tripState: "PLANNING",
      wireCommand: {
        type: "ApplyScheduleProposal",
        proposals: [
          {
            item_id: "flex-unrelated",
            new_day_index: 2,
            new_start_minute: 600,
            new_end_minute: 660,
          },
        ],
      },
      nowUtcIso: "2026-12-08T10:00:00Z",
    });

    const events = evalRes.optimisticWirePlan.materialized_events as Array<Record<string, unknown>>;
    expect(events.map((e) => [e.item_id, e.duration_minutes, e.utc_instant])).toEqual([
      ["transit:tr-parked-zero", 60, "2026-10-14T03:00:00Z"],
      ["transit:tr-sched-zero", 60, "2026-10-12T01:00:00Z"],
    ]);
  });

  it("folds pre-refinalization preimages, preserves exact-restore revisions, and respects superseding return_to_exploring", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b6-refin-edges-"));
    const dbPath = path.join(tmpDir, "account.db");
    const db = await RealSqliteBridgeAdapter.open(dbPath);
    const store = new SyncStore(db);
    await store.initialize();

    try {
      const tripId = "88888888-8888-4888-8888-888888888881";
      const planId = "88888888-8888-4888-8888-888888888882";
      const budgetId = "88888888-8888-4888-8888-888888888883";
      const exactRouteId = "88888888-8888-4888-8888-888888888884";
      const kyotoRouteId = "88888888-8888-4888-8888-888888888885";
      const scopeId = tripScopeId(tripId);

      const basePlanDto: Record<string, unknown> = {
        id: planId,
        trip_id: tripId,
        scope_id: scopeId,
        source_candidate_route_id: exactRouteId,
        plan_revision: 1,
        plan_revision_id: `${planId}-rev-1`,
        rule_set_version: "route-01/v1",
        total_days: 6,
        expected_travelers: 1,
        start_boundary: null,
        end_boundary: null,
        day_budget_contexts: [
          [1, "s1"],
          [2, "s1"],
          [3, "s1"],
          [4, "s2"],
          [5, "s2"],
          [6, "s2"],
        ],
        legs: [
          {
            leg_key: "leg-s1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 1,
            end_day: 4,
            nights: 3,
            requires_lodging: true,
            started: false,
            estimated_minor: "20000",
            source_stop_key: "s1",
          },
          {
            leg_key: "leg-s2",
            position: 1,
            city_code: "OSA",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 4,
            end_day: 6,
            nights: 2,
            requires_lodging: true,
            started: false,
            estimated_minor: "15000",
            source_stop_key: "s2",
          },
        ],
        inter_leg_transits: [
          {
            transit_key: "ilt-tr-1",
            position: 0,
            from_leg_key: "leg-s1",
            to_leg_key: "leg-s2",
            status: "SPECIFIED",
            options: [],
            selected_option_id: null,
            overnight_kind: "NONE",
            overnight_nights: 0,
            departure_day: 4,
            departure_minute_of_day: null,
            started: false,
            estimated_minor: "5000",
            estimated_duration_minutes: 150,
            included_in_main_ticket: false,
          },
        ],
        boundary_transits: [],
        day_trips: [],
        bookings: [],
        schedule_items: [],
        needs_review: [],
        wishlist_place_ids: [],
        materialized_events: [],
      };

      const baseBudgetDto: Record<string, unknown> = {
        id: budgetId,
        trip_id: tripId,
        scope_id: scopeId,
        version: 1,
        trip_currency: "JPY",
        currency_registry_version: "iso4217-subset/v1",
        initial_target_budget_status: "SET",
        initial_target_budget_minor: "40000",
        forecast_revision: 1,
        current_forecast_total_minor: "40000",
        actual_spending_total_minor: "0",
        estimates: [
          {
            estimate_key: "__agg_stop_leg-s1",
            level: "DESTINATION_MAIN_STOP",
            source_ref_id: "leg-s1",
            category: "LODGING",
            unit_basis: "GROUP_FLAT",
            unit_amount_minor: "20000",
            source_amount_minor: "20000",
            source_currency: "JPY",
            converted_trip_minor: "20000",
            included_in_main_ticket: false,
            is_active: true,
          },
          {
            estimate_key: "__agg_stop_leg-s2",
            level: "DESTINATION_MAIN_STOP",
            source_ref_id: "leg-s2",
            category: "LODGING",
            unit_basis: "GROUP_FLAT",
            unit_amount_minor: "15000",
            source_amount_minor: "15000",
            source_currency: "JPY",
            converted_trip_minor: "15000",
            included_in_main_ticket: false,
            is_active: true,
          },
          {
            estimate_key: "__agg_transit_ilt-tr-1",
            level: "INTERNAL_TRANSIT",
            source_ref_id: "ilt-tr-1",
            category: "INTER_LEG_TRANSIT",
            unit_basis: "GROUP_FLAT",
            unit_amount_minor: "5000",
            source_amount_minor: "5000",
            source_currency: "JPY",
            converted_trip_minor: "5000",
            included_in_main_ticket: false,
            is_active: true,
          },
        ],
      };

      const exactRestoreRouteDto: Record<string, unknown> = {
        id: exactRouteId,
        trip_id: tripId,
        scope_id: scopeId,
        title: "Unchanged Mirror",
        notes: "",
        is_anchor: true,
        total_days: 6,
        expected_travelers: 1,
        version: 1,
        route_revision: 1,
        source_plan_revision_id: `${planId}-rev-1`,
        start_boundary: null,
        end_boundary: null,
        day_budget_contexts: [
          [1, "s1"],
          [2, "s1"],
          [3, "s1"],
          [4, "s2"],
          [5, "s2"],
          [6, "s2"],
        ],
        main_stops: [
          {
            stop_key: "s1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 3,
            estimated_minor: "20000",
            overlap_lodging_minor: "0",
          },
          {
            stop_key: "s2",
            position: 1,
            city_code: "OSA",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "15000",
            overlap_lodging_minor: "0",
          },
        ],
        transits: [
          {
            transit_key: "from-ilt-tr-1",
            position: 0,
            from_stop_key: "s1",
            to_stop_key: "s2",
            status: "SPECIFIED",
            options: [],
            selected_option_id: null,
            estimated_minor: "5000",
            estimated_duration_minutes: 150,
            overnight_kind: "NONE",
            overnight_nights: 0,
            included_in_main_ticket: false,
          },
        ],
        day_trips: [],
        cost_lines: [],
      };

      const kyotoRouteDto: Record<string, unknown> = {
        id: kyotoRouteId,
        trip_id: tripId,
        scope_id: scopeId,
        title: "Kyoto Switch",
        notes: "",
        is_anchor: false,
        total_days: 6,
        expected_travelers: 1,
        version: 1,
        route_revision: 1,
        start_boundary: null,
        end_boundary: null,
        day_budget_contexts: [
          [1, "s1"],
          [2, "s1"],
          [3, "s1"],
          [4, "s-kyo"],
          [5, "s-kyo"],
          [6, "s-kyo"],
        ],
        main_stops: [
          {
            stop_key: "s1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 3,
            estimated_minor: "20000",
            overlap_lodging_minor: "0",
          },
          {
            stop_key: "s-kyo",
            position: 1,
            city_code: "KYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "25000",
            overlap_lodging_minor: "0",
          },
        ],
        transits: [
          {
            transit_key: "tr-tyo-kyo",
            position: 0,
            from_stop_key: "s1",
            to_stop_key: "s-kyo",
            status: "SPECIFIED",
            options: [],
            selected_option_id: null,
            estimated_minor: "5000",
            estimated_duration_minutes: 135,
            overnight_kind: "NONE",
            overnight_nights: 0,
            included_in_main_ticket: false,
          },
        ],
        day_trips: [],
        cost_lines: [],
      };

      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:500:5",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:500:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "seed-ref-1",
            payload: makeTripDto({
              id: tripId,
              version: 2,
              status: "EXPLORING",
              base_currency: "JPY",
            }),
            occurred_at: "2026-12-08T10:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:500:2",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-ref-2",
            payload: basePlanDto,
            occurred_at: "2026-12-08T10:00:00Z",
          },
          {
            change_seq: 3,
            cursor: "v2:500:3",
            scope_id: scopeId,
            entity_type: "trip_budget",
            entity_id: budgetId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-ref-3",
            payload: baseBudgetDto,
            occurred_at: "2026-12-08T10:00:00Z",
          },
          {
            change_seq: 4,
            cursor: "v2:500:4",
            scope_id: scopeId,
            entity_type: "candidate_route",
            entity_id: exactRouteId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-ref-4",
            payload: exactRestoreRouteDto,
            occurred_at: "2026-12-08T10:00:00Z",
          },
          {
            change_seq: 5,
            cursor: "v2:500:5",
            scope_id: scopeId,
            entity_type: "candidate_route",
            entity_id: kyotoRouteId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-ref-5",
            payload: kyotoRouteDto,
            occurred_at: "2026-12-08T10:00:00Z",
          },
        ],
      });

      // A. Exact-restore re-finalization keeps plan_revision=1 and forecast_revision=1 (matches Python!)
      await store.queueCommand({
        operationId: "op-exact-restore",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 2,
        payload: { candidate_route_id: exactRouteId },
        clientCreatedAtIso: "2026-12-08T10:01:00Z",
      });
      const exactPlan = await store.getTripPlanForTrip(tripId);
      const exactBudget = await store.getTripBudgetForTrip(tripId);
      expect(exactPlan?.version).toBe(1);
      expect(exactBudget?.version).toBe(1);
      expect(exactBudget?.data.forecast_revision).toBe(1);
      assertOfflineFinalizationAndQueuedEditConvergeOnBackend({
        routeDto: exactRestoreRouteDto,
        tripCurrency: "JPY",
        offlinePlanWire: exactPlan!.data,
        offlineBudgetWire: exactBudget!.data,
        existingPlanDto: basePlanDto,
        existingBudgetDto: baseBudgetDto,
      });

      // B. Pre-refinalization structural edit (rev 1 -> rev 2) + return_to_exploring + Kyoto re-finalize (rev 2 -> rev 3):
      //    Older preimage MUST NOT stomp on the newer Kyoto re-finalization projection!
      await store.queueOfflineTripPlanStructureChange({
        operationId: "op-pre-refin-edit",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            base_leg_key: "leg-s2",
            day_trip_key: "dt-old-osa",
            city_code: "UKB",
            country_code: "JP",
          },
        },
        clientCreatedAtIso: "2026-12-08T10:02:00Z",
      });
      expect((await store.getTripPlanForTrip(tripId))?.version).toBe(2);

      await store.queueCommand({
        operationId: "op-ret-exploring-1",
        commandType: "trip.return_to_exploring",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        payload: { new_route_id: "88888888-8888-4888-8888-888888888889" },
        clientCreatedAtIso: "2026-12-08T10:03:00Z",
      });
      // While return_to_exploring supersedes prior finalizes, plan reads see the pre-return plan (rev 2 Osaka + dt-old-osa)
      const supersededPlan = await store.getTripPlanForTrip(tripId);
      expect(supersededPlan?.version).toBe(2);
      expect(
        (supersededPlan?.data.legs as Array<Record<string, unknown>>).map((l) => l.city_code)
      ).toEqual(["TYO", "OSA"]);

      // Now re-finalize to Kyoto -> folds rev 2 (with dt-old-osa) into rev 3 Tokyo-Kyoto!
      await store.queueCommand({
        operationId: "op-refin-kyoto",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        payload: { candidate_route_id: kyotoRouteId },
        clientCreatedAtIso: "2026-12-08T10:04:00Z",
      });
      const kyotoPlan = await store.getTripPlanForTrip(tripId);
      const kyotoBudget = await store.getTripBudgetForTrip(tripId);
      expect(kyotoPlan?.version).toBe(3);
      expect(
        (kyotoPlan?.data.legs as Array<Record<string, unknown>>).map((l) => [l.leg_key, l.city_code])
      ).toEqual([
        ["leg-s1", "TYO"],
        ["leg-s-kyo", "KYO"],
      ]);
      // Displaced dt-old-osa from the pre-refinalization preimage was reconciled into needs_review!
      expect(
        (kyotoPlan?.data.needs_review as Array<Record<string, unknown>>).some(
          (nr) => nr.source_kind === "DAY_TRIP" && nr.source_id === "dt-old-osa"
        )
      ).toBe(true);
      expect(kyotoBudget?.data).toMatchObject({
        initial_target_budget_status: "SET",
        initial_target_budget_minor: "40000",
        current_forecast_total_minor: "50000",
        forecast_revision: 2,
      });

      // Structural write after Kyoto re-finalization MUST see rev 3 Kyoto (NOT stale rev 2 Osaka preimage!)
      const postRefinStruct = await store.queueOfflineTripPlanStructureChange({
        operationId: "op-post-refin-edit",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            base_leg_key: "leg-s-kyo",
            day_trip_key: "dt-uji",
            city_code: "UJI",
            country_code: "JP",
          },
        },
        clientCreatedAtIso: "2026-12-08T10:05:00Z",
      });
      expect(postRefinStruct.operation.baseVersion).toBe(3);
      expect((await store.getTripPlan(planId))?.version).toBe(4);
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("does not project a finalized plan or budget twice when a partial pull caches committed entities while retaining the pending op", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b6-partial-pull-finalize-"));
    const dbPath = path.join(tmpDir, "account.db");
    let db = await RealSqliteBridgeAdapter.open(dbPath);
    let store = new SyncStore(db);
    await store.initialize();

    try {
      const tripId = "99999999-9999-4999-8999-999999999991";
      const planId = "99999999-9999-4999-8999-999999999992";
      const budgetId = "99999999-9999-4999-8999-999999999993";
      const routeId = "99999999-9999-4999-8999-999999999994";
      const scopeId = tripScopeId(tripId);

      const routeDto: Record<string, unknown> = {
        id: routeId,
        trip_id: tripId,
        scope_id: scopeId,
        title: "Tokyo + Kyoto",
        notes: "",
        is_anchor: true,
        total_days: 6,
        expected_travelers: 2,
        version: 1,
        route_revision: 1,
        start_boundary: null,
        end_boundary: null,
        day_budget_contexts: [
          [1, "s1"],
          [2, "s1"],
          [3, "s1"],
          [4, "s2"],
          [5, "s2"],
          [6, "s2"],
        ],
        main_stops: [
          {
            stop_key: "s1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 3,
            estimated_minor: "20000",
            overlap_lodging_minor: "0",
          },
          {
            stop_key: "s2",
            position: 1,
            city_code: "KYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "30000",
            overlap_lodging_minor: "0",
          },
        ],
        transits: [
          {
            transit_key: "tr-1",
            position: 0,
            from_stop_key: "s1",
            to_stop_key: "s2",
            status: "SPECIFIED",
            options: [],
            selected_option_id: null,
            estimated_minor: "5000",
            estimated_duration_minutes: 135,
            overnight_kind: "NONE",
            overnight_nights: 0,
            included_in_main_ticket: false,
          },
        ],
        day_trips: [],
        cost_lines: [],
      };

      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:600:2",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:600:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-p-1",
            payload: makeTripDto({
              id: tripId,
              version: 1,
              status: "EXPLORING",
              base_currency: "JPY",
              expected_travelers: 2,
            }),
            occurred_at: "2026-12-08T11:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:600:2",
            scope_id: scopeId,
            entity_type: "candidate_route",
            entity_id: routeId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-p-2",
            payload: routeDto,
            occurred_at: "2026-12-08T11:00:00Z",
          },
        ],
      });

      // 1. Queue fresh offline finalization -> projects rev 1 plan & v1 budget
      await store.queueCommand({
        operationId: "op-fin-partial-1",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 1,
        payload: { candidate_route_id: routeId, plan_id: planId, budget_id: budgetId },
        clientCreatedAtIso: "2026-12-08T11:01:00Z",
      });
      const prePullPlan = await store.getTripPlanForTrip(tripId);
      const prePullBudget = await store.getTripBudgetForTrip(tripId);
      expect(prePullPlan?.version).toBe(1);
      expect(prePullBudget?.version).toBe(1);
      expect(prePullBudget?.data).toMatchObject({
        initial_target_budget_status: "SET",
        initial_target_budget_minor: "55000",
        current_forecast_total_minor: "55000",
        forecast_revision: 1,
      });

      // 2. Partial pull Page 1 (hasMore: true): delivers committed trip v2 + trip_plan rev 1,
      //    retaining op-fin-partial-1 in pending_operations while trip_budget awaits Page 2!
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:601:4",
        hasMore: true,
        changes: [
          {
            change_seq: 3,
            cursor: "v2:601:3",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "op-fin-partial-1",
            payload: makeTripDto({
              id: tripId,
              version: 2,
              status: "PLANNING",
              base_currency: "JPY",
              expected_travelers: 2,
            }),
            occurred_at: "2026-12-08T11:02:00Z",
          },
          {
            change_seq: 4,
            cursor: "v2:601:4",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "op-fin-partial-1",
            payload: prePullPlan!.data,
            occurred_at: "2026-12-08T11:02:00Z",
          },
        ],
      });

      // Verify pending op is still retained for pagination/410 recovery, YET plan stays at rev 1 (NOT rev 2!)
      expect((await store.listAllPendingOperations()).map((o) => o.operationId)).toEqual([
        "op-fin-partial-1",
      ]);
      const midPullPlanByTrip = await store.getTripPlanForTrip(tripId);
      const midPullPlanById = await store.getTripPlan(planId);
      expect(midPullPlanByTrip?.version).toBe(1);
      expect(midPullPlanById?.version).toBe(1);
      expect(midPullPlanByTrip?.data.plan_revision).toBe(1);
      // Budget has not arrived on Page 1 yet -> still accurately projected at v1 / 55000
      const midPullBudget = await store.getTripBudgetForTrip(tripId);
      expect(midPullBudget?.version).toBe(1);
      expect(midPullBudget?.data).toMatchObject({
        initial_target_budget_minor: "55000",
        current_forecast_total_minor: "55000",
        forecast_revision: 1,
      });

      // Queue a subsequent structural edit between Page 1 and Page 2 -> MUST use baseVersion 1 (NOT 2!)
      const queuedEdit = await store.queueOfflineTripPlanStructureChange({
        operationId: "op-struct-mid-pull",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            base_leg_key: "leg-s2",
            day_trip_key: "dt-nara-mid",
            city_code: "NAR",
            country_code: "JP",
          },
        },
        clientCreatedAtIso: "2026-12-08T11:03:00Z",
      });
      expect(queuedEdit.operation.baseVersion).toBe(1);
      expect(queuedEdit.evaluation.preview.base_plan_revision).toBe(1);
      expect((await store.getTripPlanForTrip(tripId))?.version).toBe(2);

      // Survives full SQLite close/reopen restart between pages without double-projecting!
      await db.closeAsync();
      db = await RealSqliteBridgeAdapter.open(dbPath);
      store = new SyncStore(db);
      await store.initialize();
      expect((await store.getTripPlanForTrip(tripId))?.version).toBe(2);

      // 3. Deliver Page 2 (hasMore: false) with committed trip_budget v1 -> finalizes op-fin-partial-1!
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:601:5",
        hasMore: false,
        changes: [
          {
            change_seq: 5,
            cursor: "v2:601:5",
            scope_id: scopeId,
            entity_type: "trip_budget",
            entity_id: budgetId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "op-fin-partial-1",
            payload: prePullBudget!.data,
            occurred_at: "2026-12-08T11:02:00Z",
          },
        ],
      });
      const nextUpload = await store.getNextUploadableOperation();
      expect(nextUpload?.operationId).toBe("op-struct-mid-pull");
      expect(nextUpload?.baseVersion).toBe(1);
      expect((await store.getTripBudgetForTrip(tripId))?.version).toBe(1);

      // 4. Reverse partial-pull order on re-finalization: Page 1 delivers committed trip_budget v2 FIRST
      //    while trip_plan rev 2 awaits Page 2 -> budget MUST stay v2 / forecast_revision 2 (NOT v3!)
      await db.runAsync("DELETE FROM local_structure_preimages");
      await db.runAsync("DELETE FROM pending_operations");
      const altRouteId = "99999999-9999-4999-8999-999999999995";
      const altRouteDto: Record<string, unknown> = {
        ...routeDto,
        id: altRouteId,
        main_stops: [
          (routeDto.main_stops as Array<Record<string, unknown>>)[0],
          {
            stop_key: "s-osaka",
            position: 1,
            city_code: "OSA",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "35000",
            overlap_lodging_minor: "0",
          },
        ],
        transits: [
          {
            transit_key: "tr-osa",
            position: 0,
            from_stop_key: "s1",
            to_stop_key: "s-osaka",
            status: "SPECIFIED",
            options: [],
            selected_option_id: null,
            estimated_minor: "5000",
            estimated_duration_minutes: 150,
            overnight_kind: "NONE",
            overnight_nights: 0,
            included_in_main_ticket: false,
          },
        ],
        day_budget_contexts: [
          [1, "s1"],
          [2, "s1"],
          [3, "s1"],
          [4, "s-osaka"],
          [5, "s-osaka"],
          [6, "s-osaka"],
        ],
      };
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:602:7",
        changes: [
          {
            change_seq: 6,
            cursor: "v2:602:6",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 3,
            origin_operation_id: "seed-p-ret",
            payload: makeTripDto({
              id: tripId,
              version: 3,
              status: "EXPLORING",
              base_currency: "JPY",
              expected_travelers: 2,
            }),
            occurred_at: "2026-12-08T11:04:00Z",
          },
          {
            change_seq: 7,
            cursor: "v2:602:7",
            scope_id: scopeId,
            entity_type: "candidate_route",
            entity_id: altRouteId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-p-alt",
            payload: altRouteDto,
            occurred_at: "2026-12-08T11:04:00Z",
          },
        ],
      });
      await store.queueCommand({
        operationId: "op-refin-partial-budget-first",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 3,
        payload: { candidate_route_id: altRouteId },
        clientCreatedAtIso: "2026-12-08T11:05:00Z",
      });
      const projectedRefinBudget = await store.getTripBudgetForTrip(tripId);
      expect(projectedRefinBudget?.version).toBe(2);
      expect(projectedRefinBudget?.data).toMatchObject({
        initial_target_budget_minor: "55000",
        current_forecast_total_minor: "60000",
        forecast_revision: 2,
      });

      // Page 1 delivers committed trip_budget v2 FIRST (hasMore: true); trip_plan rev 2 still on Page 2
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:603:8",
        hasMore: true,
        changes: [
          {
            change_seq: 8,
            cursor: "v2:603:8",
            scope_id: scopeId,
            entity_type: "trip_budget",
            entity_id: budgetId,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "op-refin-partial-budget-first",
            payload: projectedRefinBudget!.data,
            occurred_at: "2026-12-08T11:06:00Z",
          },
        ],
      });
      const midBudgetAfterBudgetPage = await store.getTripBudgetForTrip(tripId);
      const midPlanAfterBudgetPage = await store.getTripPlanForTrip(tripId);
      expect(midBudgetAfterBudgetPage?.version).toBe(2);
      expect(midBudgetAfterBudgetPage?.data.forecast_revision).toBe(2);
      expect(midPlanAfterBudgetPage?.version).toBe(2);
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("preserves committed lifecycle state through partial pull -> 410 snapshot -> deferred replay -> offline edit", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-b6-partial-410-deferred-"));
    const dbPath = path.join(tmpDir, "account.db");
    let db = await RealSqliteBridgeAdapter.open(dbPath);
    let store = new SyncStore(db);
    await store.initialize();

    try {
      const tripId = "bbbb1111-bbbb-4bbb-8bbb-bbbbbbbbbbb1";
      const planId = "bbbb1111-bbbb-4bbb-8bbb-bbbbbbbbbbb2";
      const budgetId = "bbbb1111-bbbb-4bbb-8bbb-bbbbbbbbbbb3";
      const routeId = "bbbb1111-bbbb-4bbb-8bbb-bbbbbbbbbbb4";
      const scopeId = tripScopeId(tripId);

      const routeDto: Record<string, unknown> = {
        id: routeId,
        trip_id: tripId,
        scope_id: scopeId,
        title: "Tokyo + Kyoto 410 Recovery",
        notes: "",
        is_anchor: true,
        total_days: 6,
        expected_travelers: 2,
        version: 1,
        route_revision: 1,
        start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
        end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
        day_budget_contexts: [
          [1, "s1"],
          [2, "s1"],
          [3, "s1"],
          [4, "s2"],
          [5, "s2"],
          [6, "s2"],
        ],
        main_stops: [
          {
            stop_key: "s1",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 3,
            estimated_minor: "20000",
            overlap_lodging_minor: "0",
          },
          {
            stop_key: "s2",
            position: 1,
            city_code: "KYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "30000",
            overlap_lodging_minor: "0",
          },
        ],
        transits: [
          {
            transit_key: "tr-1",
            position: 0,
            from_stop_key: "s1",
            to_stop_key: "s2",
            status: "SPECIFIED",
            options: [],
            selected_option_id: null,
            estimated_minor: "5000",
            estimated_duration_minutes: 135,
            overnight_kind: "NONE",
            overnight_nights: 0,
            included_in_main_ticket: false,
          },
        ],
        day_trips: [],
        cost_lines: [],
      };

      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:700:2",
        changes: [
          {
            change_seq: 1,
            cursor: "v2:700:1",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-410-1",
            payload: makeTripDto({
              id: tripId,
              version: 1,
              status: "EXPLORING",
              base_currency: "JPY",
              expected_travelers: 2,
            }),
            occurred_at: "2026-12-08T12:00:00Z",
          },
          {
            change_seq: 2,
            cursor: "v2:700:2",
            scope_id: scopeId,
            entity_type: "candidate_route",
            entity_id: routeId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-410-2",
            payload: routeDto,
            occurred_at: "2026-12-08T12:00:00Z",
          },
        ],
      });

      // 1. Queue fresh offline finalization -> projects rev 1 plan & v1 budget
      await store.queueCommand({
        operationId: "op-fin-410-rec",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 1,
        payload: { candidate_route_id: routeId, plan_id: planId, budget_id: budgetId },
        clientCreatedAtIso: "2026-12-08T12:01:00Z",
      });
      const projectedPlan = (await store.getTripPlanForTrip(tripId))!.data;
      const projectedBudget = (await store.getTripBudgetForTrip(tripId))!.data;
      expect(projectedPlan.plan_revision).toBe(1);
      expect(projectedBudget).toMatchObject({
        version: 1,
        forecast_revision: 1,
        initial_target_budget_status: "SET",
        initial_target_budget_minor: "55000",
        current_forecast_total_minor: "55000",
      });

      // 2. Partial pull Page 1 (hasMore: true): delivers committed trip v2 + trip_plan rev 1,
      //    retaining op-fin-410-rec in pending_operations while Page 2 hits 410 GONE!
      const committedTripV2 = makeTripDto({
        id: tripId,
        version: 2,
        status: "PLANNING",
        base_currency: "JPY",
        expected_travelers: 2,
      });
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:701:4",
        hasMore: true,
        changes: [
          {
            change_seq: 3,
            cursor: "v2:701:3",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 2,
            origin_operation_id: "op-fin-410-rec",
            payload: committedTripV2,
            occurred_at: "2026-12-08T12:02:00Z",
          },
          {
            change_seq: 4,
            cursor: "v2:701:4",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "op-fin-410-rec",
            payload: projectedPlan,
            occurred_at: "2026-12-08T12:02:00Z",
          },
        ],
      });
      expect((await store.getTripPlanForTrip(tripId))?.version).toBe(1);

      // 3. Page 2 hits 410 GONE -> valid v2 snapshot resync delivers committed plan rev 1 & budget v1!
      const snapBody: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
        protocol_version: 2,
        snapshot_cursor: "v2:702:10",
        latest_control_cursor: ZERO_CURSOR,
        authorized_scopes: [{ scope_id: scopeId, scope_version: 1, key_epoch: 1 }],
        items: [committedTripV2],
        tombstones: [],
        candidate_routes: [routeDto],
        candidate_route_tombstones: [],
        trip_plans: [projectedPlan],
        trip_budgets: [projectedBudget],
        places: [],
        wishlist_items: [],
        wishlist_item_tombstones: [],
        generated_at: "2026-12-08T12:02:05Z",
      };
      await store.applySnapshotResync({
        ...snapBody,
        checksum_sha256: computeSnapshotChecksumV2(snapBody),
      });

      // 4. Deferred replay: connectivity drops after snapshot, app restarts, and even an empty pull
      //    arrives before replay -> op-fin-410-rec stays retained for replay, YET committed plan
      //    stays at revision 1 and budget stays at version 1 / forecast_revision 1 (NO double apply!)
      await db.closeAsync();
      db = await RealSqliteBridgeAdapter.open(dbPath);
      store = new SyncStore(db);
      await store.initialize();

      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:702:10",
        hasMore: false,
        changes: [],
      });

      expect((await store.listAllPendingOperations()).map((o) => o.operationId)).toEqual([
        "op-fin-410-rec",
      ]);
      const postSnapPlanByTrip = await store.getTripPlanForTrip(tripId);
      const postSnapPlanById = await store.getTripPlan(planId);
      const postSnapBudget = await store.getTripBudgetForTrip(tripId);
      expect(postSnapPlanByTrip?.version).toBe(1);
      expect(postSnapPlanById?.version).toBe(1);
      expect(postSnapPlanByTrip?.data.plan_revision).toBe(1);
      expect(postSnapBudget?.version).toBe(1);
      expect(postSnapBudget?.data).toMatchObject({
        version: 1,
        forecast_revision: 1,
        initial_target_budget_minor: "55000",
        current_forecast_total_minor: "55000",
      });

      // 5. Offline structural edit queued while replay is deferred MUST bind to baseVersion 1
      //    (NOT nonexistent revision 2!) and converge byte-for-byte on the real Python backend!
      const deferredEdit = await store.queueOfflineTripPlanStructureChange({
        operationId: "op-struct-after-410",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            base_leg_key: "leg-s2",
            day_trip_key: "dt-nara-410",
            city_code: "NAR",
            country_code: "JP",
          },
        },
        clientCreatedAtIso: "2026-12-08T12:03:00Z",
      });
      expect(deferredEdit.operation.baseVersion).toBe(1);
      expect(deferredEdit.evaluation.preview.base_plan_revision).toBe(1);
      expect((await store.getTripPlanForTrip(tripId))?.version).toBe(2);

      assertOfflineFinalizationAndQueuedEditConvergeOnBackend({
        routeDto,
        tripCurrency: "JPY",
        offlinePlanWire: postSnapPlanByTrip!.data,
        offlineBudgetWire: postSnapBudget!.data,
        queuedStructureOp: deferredEdit.operation,
      });

      // 6. Connectivity returns: FIFO replays op-fin-410-rec -> ACK clears replay marker ->
      //    op-struct-after-410 is immediately uploadable at exact baseVersion 1!
      expect((await store.getNextUploadableOperation())?.operationId).toBe("op-fin-410-rec");
      await store.applyCommandAck({
        operationId: "op-fin-410-rec",
        entityType: "trip",
        entityId: tripId,
        committedVersion: 2,
        serverTrip: committedTripV2,
        affectedEntities: [
          {
            entity_type: "trip",
            entity_id: tripId,
            scope_id: scopeId,
            committed_version: 2,
            change_seq: 3,
            deleted_at: null,
            snapshot: committedTripV2,
          },
          {
            entity_type: "trip_plan",
            entity_id: planId,
            scope_id: scopeId,
            committed_version: 1,
            change_seq: 4,
            deleted_at: null,
            snapshot: projectedPlan,
          },
          {
            entity_type: "trip_budget",
            entity_id: budgetId,
            scope_id: scopeId,
            committed_version: 1,
            change_seq: 5,
            deleted_at: null,
            snapshot: projectedBudget,
          },
        ],
      });

      const remainingMarkers = await db.getAllAsync<{ operation_id: string }>(
        "SELECT operation_id FROM reconciled_pull_origins"
      );
      expect(remainingMarkers).toEqual([]);
      const nextUpload = await store.getNextUploadableOperation();
      expect(nextUpload?.operationId).toBe("op-struct-after-410");
      expect(nextUpload?.baseVersion).toBe(1);

      // 7. Also verify trip-only Page 1 (before trip_plan OR trip_budget arrived) -> 410 snapshot
      //    on an existing-plan re-finalization (rev 1 -> rev 2): neither plan nor budget double-increments!
      await db.runAsync("DELETE FROM local_structure_preimages");
      await db.runAsync("DELETE FROM pending_operations");
      const altRouteId = "bbbb1111-bbbb-4bbb-8bbb-bbbbbbbbbbb5";
      const altRouteDto: Record<string, unknown> = {
        ...routeDto,
        id: altRouteId,
        main_stops: [
          (routeDto.main_stops as Array<Record<string, unknown>>)[0],
          {
            stop_key: "s-osaka",
            position: 1,
            city_code: "OSA",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "35000",
            overlap_lodging_minor: "0",
          },
        ],
        transits: [
          {
            transit_key: "tr-osa",
            position: 0,
            from_stop_key: "s1",
            to_stop_key: "s-osaka",
            status: "SPECIFIED",
            options: [],
            selected_option_id: null,
            estimated_minor: "5000",
            estimated_duration_minutes: 150,
            overnight_kind: "NONE",
            overnight_nights: 0,
            included_in_main_ticket: false,
          },
        ],
        day_budget_contexts: [
          [1, "s1"],
          [2, "s1"],
          [3, "s1"],
          [4, "s-osaka"],
          [5, "s-osaka"],
          [6, "s-osaka"],
        ],
      };
      const exploringTripV3 = makeTripDto({
        id: tripId,
        version: 3,
        status: "EXPLORING",
        base_currency: "JPY",
        expected_travelers: 2,
      });
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:703:12",
        changes: [
          {
            change_seq: 11,
            cursor: "v2:703:11",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 3,
            origin_operation_id: "seed-410-ret",
            payload: exploringTripV3,
            occurred_at: "2026-12-08T12:04:00Z",
          },
          {
            change_seq: 12,
            cursor: "v2:703:12",
            scope_id: scopeId,
            entity_type: "candidate_route",
            entity_id: altRouteId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-410-alt",
            payload: altRouteDto,
            occurred_at: "2026-12-08T12:04:00Z",
          },
        ],
      });
      await store.queueCommand({
        operationId: "op-refin-410-trip-only",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 3,
        payload: { candidate_route_id: altRouteId },
        clientCreatedAtIso: "2026-12-08T12:05:00Z",
      });
      const expectedRefinPlanV2 = (await store.getTripPlanForTrip(tripId))!.data;
      const expectedRefinBudgetV2 = (await store.getTripBudgetForTrip(tripId))!.data;
      expect(expectedRefinPlanV2.plan_revision).toBe(2);
      expect(expectedRefinBudgetV2.version).toBe(2);

      // Page 1 delivers ONLY trip v4 (neither trip_plan nor trip_budget yet!) before 410 snapshot
      const planningTripV4 = makeTripDto({
        id: tripId,
        version: 4,
        status: "PLANNING",
        base_currency: "JPY",
        expected_travelers: 2,
      });
      await store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:704:13",
        hasMore: true,
        changes: [
          {
            change_seq: 13,
            cursor: "v2:704:13",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 4,
            origin_operation_id: "op-refin-410-trip-only",
            payload: planningTripV4,
            occurred_at: "2026-12-08T12:06:00Z",
          },
        ],
      });
      const snapBody2: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
        protocol_version: 2,
        snapshot_cursor: "v2:705:20",
        latest_control_cursor: ZERO_CURSOR,
        authorized_scopes: [{ scope_id: scopeId, scope_version: 1, key_epoch: 1 }],
        items: [planningTripV4],
        tombstones: [],
        candidate_routes: [routeDto, altRouteDto],
        candidate_route_tombstones: [],
        trip_plans: [expectedRefinPlanV2],
        trip_budgets: [expectedRefinBudgetV2],
        places: [],
        wishlist_items: [],
        wishlist_item_tombstones: [],
        generated_at: "2026-12-08T12:06:05Z",
      };
      await store.applySnapshotResync({
        ...snapBody2,
        checksum_sha256: computeSnapshotChecksumV2(snapBody2),
      });

      // Committed rev 2 plan & v2 budget MUST stay at rev 2 / v2 (never double-projected to rev 3 / v3!)
      expect((await store.getTripPlanForTrip(tripId))?.version).toBe(2);
      expect((await store.getTripBudgetForTrip(tripId))?.version).toBe(2);
      expect((await store.getTripBudgetForTrip(tripId))?.data.forecast_revision).toBe(2);
      const editAfterRefinSnap = await store.queueOfflineTripPlanStructureChange({
        operationId: "op-struct-after-refin-410",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            base_leg_key: "leg-s-osaka",
            day_trip_key: "dt-kobe-410",
            city_code: "UKB",
            country_code: "JP",
          },
        },
        clientCreatedAtIso: "2026-12-08T12:07:00Z",
      });
      expect(editAfterRefinSnap.operation.baseVersion).toBe(2);
    } finally {
      await db.closeAsync();
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("projects and converges NeedsReviewEntry for standalone HARD_BOOKING items on RemoveDayTrip and RemoveTripLeg offline apply and replay", async () => {
    const tripId = "99999999-1111-4111-8111-111111111111";
    const scopeId = tripScopeId(tripId);
    const planId = "99999999-2222-4222-8222-222222222222";
    const routeId = "99999999-3333-4333-8333-333333333333";

    const initialPlanWire = makeWirePlan({
      id: planId,
      trip_id: tripId,
      scope_id: scopeId,
      plan_revision: 1,
      plan_revision_id: `${planId}-rev-1`,
      total_days: 7,
      source_candidate_route_id: routeId,
      legs: [
        {
          leg_key: "leg-tyo",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 3,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "40000",
          source_stop_key: "s-tyo",
        },
        {
          leg_key: "leg-kyo",
          position: 1,
          city_code: "KYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 3,
          end_day: 5,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "35000",
          source_stop_key: "s-kyo",
        },
        {
          leg_key: "leg-osa",
          position: 2,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 5,
          end_day: 7,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "35000",
          source_stop_key: "s-osa",
        },
      ],
      inter_leg_transits: [
        {
          transit_key: "tr-1",
          position: 0,
          from_leg_key: "leg-tyo",
          to_leg_key: "leg-kyo",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: 3,
          departure_minute_of_day: 600,
          estimated_duration_minutes: 135,
          estimated_minor: "14000",
          overnight_kind: "NONE",
          overnight_nights: 0,
          started: false,
        },
        {
          transit_key: "tr-2",
          position: 1,
          from_leg_key: "leg-kyo",
          to_leg_key: "leg-osa",
          status: "SPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: 5,
          departure_minute_of_day: 660,
          estimated_duration_minutes: 45,
          estimated_minor: "4000",
          overnight_kind: "NONE",
          overnight_nights: 0,
          started: false,
        },
      ],
      day_trips: [
        {
          day_trip_key: "dt-nara",
          base_leg_key: "leg-kyo",
          city_code: "NAR",
          country_code: "JP",
          scheduled_day: 4,
          return_minute_of_day: 1080,
          estimated_minor: "5000",
          place_ids: ["pl-todaiji"],
        },
      ],
      schedule_items: [
        {
          item_id: "hb-item-nara-tea",
          title: "Nara Tea Ceremony",
          leg_id: "leg-kyo",
          day_trip_id: "dt-nara",
          day_index: 4,
          start_minute: 600,
          end_minute: 720,
          fixity: "HARD_BOOKING",
          status: "SCHEDULED",
          booking_id: null,
          participants: ["p1"],
        },
        {
          item_id: "hb-item-osa-kaiseki",
          title: "Osaka Kaiseki",
          leg_id: "leg-osa",
          day_trip_id: null,
          day_index: 6,
          start_minute: 1140,
          end_minute: 1260,
          fixity: "HARD_BOOKING",
          status: "SCHEDULED",
          booking_id: null,
          participants: ["p1"],
        },
      ],
      needs_review: [],
    });

    let serverPlanWire = initialPlanWire;
    let changeSeq = 10;
    const processedOps = new Map<string, Record<string, unknown>>();
    let failFirstLegAckOnce = true;
    let replayedCount = 0;

    const apiFetch = jest.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const { url, bodyText } = await readFetchCall(input, init);
      const parsedBody = bodyText ? JSON.parse(bodyText) : undefined;

      if (url.pathname === "/api/v1/sync/commands") {
        const req = parsedBody as {
          operation_id: string;
          command_type: string;
          entity_id: string;
          base_version: number | null;
          payload: {
            command: Record<string, unknown>;
            decisions?: Record<string, unknown>;
          };
        };
        const existingResp = processedOps.get(req.operation_id);
        if (existingResp) {
          replayedCount += 1;
          return jsonResponse(200, { ...existingResp, replayed: true });
        }
        const evalRes = evaluateOfflineTripPlanStructureChange({
          wirePlan: serverPlanWire,
          tripState: "PLANNING",
          wireCommand: req.payload.command,
          wireDecisions: req.payload.decisions,
          nowUtcIso: "2026-12-08T10:01:00Z",
        });
        serverPlanWire = evalRes.optimisticWirePlan;
        const rev = Number(serverPlanWire.plan_revision);
        changeSeq += 1;
        const respBody = {
          operation_id: req.operation_id,
          replayed: false,
          entity_type: "trip_plan",
          entity_id: planId,
          scope_id: scopeId,
          version: rev,
          change_seq: changeSeq,
          server_trip: makeTripDto({ id: tripId, version: 1, status: "PLANNING" }),
          affected_entities: [
            {
              entity_type: "trip_plan",
              entity_id: planId,
              scope_id: scopeId,
              committed_version: rev,
              change_seq: changeSeq,
              deleted_at: null,
              snapshot: serverPlanWire,
            },
          ],
          applied_at: "2026-12-08T12:01:00Z",
        } satisfies SyncCommandResponseDto;
        processedOps.set(req.operation_id, respBody);

        // Simulate dropped response on the second command so SyncCoordinator replays it.
        if (req.operation_id === "op-rm-leg-osa" && failFirstLegAckOnce) {
          failFirstLegAckOnce = false;
          return jsonResponse(503, { code: "TEMPORARY_UNAVAILABLE", message: "Lost ACK" });
        }
        return jsonResponse(200, respBody);
      }

      if (url.pathname === "/api/v1/sync/changes") {
        const cur = url.searchParams.get("cursor") ?? "v2:100:10";
        const lastSeq = Number(cur.split(":").pop() ?? "10");
        if (lastSeq < changeSeq && replayedCount >= 1) {
          return jsonResponse(200, {
            protocol_version: 2,
            entitlement_events: [],
            next_control_cursor: ZERO_CURSOR,
            changes: [
              {
                change_seq: changeSeq,
                cursor: `v2:100:${changeSeq}`,
                scope_id: scopeId,
                entity_type: "trip_plan",
                entity_id: planId,
                change_type: "UPSERT",
                entity_version: Number(serverPlanWire.plan_revision),
                origin_operation_id: "op-rm-leg-osa",
                payload: serverPlanWire,
                occurred_at: "2026-12-08T12:01:00Z",
              },
            ],
            next_cursor: `v2:100:${changeSeq}`,
            has_more: false,
            server_time: "2026-12-08T12:01:01Z",
          } satisfies SyncChangesResponseDto);
        }
        return jsonResponse(200, {
          protocol_version: 2,
          entitlement_events: [],
          next_control_cursor: ZERO_CURSOR,
          changes: [],
          next_cursor: cur,
          has_more: false,
          server_time: "2026-12-08T12:01:02Z",
        } satisfies SyncChangesResponseDto);
      }

      throw new Error(`Unexpected path: ${url.pathname}`);
    }) as unknown as typeof fetch;

    const h = await createB5Harness({ apiFetch });
    try {
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:100:10",
        hasMore: false,
        changes: [
          {
            change_seq: 9,
            cursor: "v2:100:9",
            scope_id: scopeId,
            entity_type: "trip",
            entity_id: tripId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-rmhb-trip",
            payload: makeTripDto({ id: tripId, version: 1, status: "PLANNING" }),
            occurred_at: "2026-12-08T12:00:00Z",
          },
          {
            change_seq: 10,
            cursor: "v2:100:10",
            scope_id: scopeId,
            entity_type: "trip_plan",
            entity_id: planId,
            change_type: "UPSERT",
            entity_version: 1,
            origin_operation_id: "seed-rmhb-plan",
            payload: initialPlanWire,
            occurred_at: "2026-12-08T12:00:00Z",
          },
        ],
      });

      // 1. Offline RemoveDayTrip(dt-nara) immediately exposes OPEN NeedsReviewEntry in SQLite.
      const qDt = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-rm-dt-nara",
        planId,
        command: { type: "RemoveDayTrip", day_trip_key: "dt-nara" },
        decisions: { hard_booking_actions: [["hb-item-nara-tea", "MOVE_TO_NEEDS_REVIEW"]] },
        clientCreatedAtIso: "2026-12-08T12:00:10Z",
      });
      expect(qDt.operation.baseVersion).toBe(1);
      const offlineAfterDt = (await h.store.getTripPlanForTrip(tripId))!.data;
      const nrAfterDt = offlineAfterDt.needs_review as Array<Record<string, unknown>>;
      expect(nrAfterDt).toEqual([
        expect.objectContaining({
          entry_key: "nr-hb-item-hb-item-nara-tea",
          source_kind: "SCHEDULE_ITEM",
          source_id: "hb-item-nara-tea",
          reason: "STRUCTURAL_ROUTE_CHANGE",
          resolution_status: "OPEN",
        }),
      ]);

      // 2. Offline RemoveTripLeg(leg-osa) stacks cleanly onto rev 2 and exposes both OPEN entries.
      const qLeg = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-rm-leg-osa",
        planId,
        command: { type: "RemoveTripLeg", leg_key: "leg-osa" },
        decisions: {
          hard_booking_actions: [["hb-item-osa-kaiseki", "MOVE_TO_NEEDS_REVIEW"]],
          transit_data_actions: [["tr-2", "KEEP_IN_NEEDS_REVIEW"]],
        },
        clientCreatedAtIso: "2026-12-08T12:00:20Z",
      });
      expect(qLeg.operation.baseVersion).toBe(2);
      const offlineAfterLeg = (await h.store.getTripPlanForTrip(tripId))!.data;
      const nrOfflineKeys = (offlineAfterLeg.needs_review as Array<Record<string, unknown>>).map(
        (nr) => String(nr.entry_key)
      );
      expect(nrOfflineKeys).toEqual(
        expect.arrayContaining(["nr-hb-item-hb-item-nara-tea", "nr-hb-item-hb-item-osa-kaiseki"])
      );
      expect(nrOfflineKeys.length).toBe(new Set(nrOfflineKeys).size);

      // 3. First sync hits simulated lost ACK on op-rm-leg-osa; second sync replays op-rm-leg-osa
      //    (replayed=true) after backoff elapses and converges cleanly with zero duplicates.
      let nowMs = Date.parse("2026-12-08T10:01:00Z");
      const replayCoord = new SyncCoordinator({
        apiClient: h.apiClient,
        authSessionManager: h.authSessionManager,
        store: h.store,
        deviceId: "device-rm-hb",
        protocolVersion: 2,
        nowMs: () => nowMs,
        jitterRandom: () => 0.5,
      });
      const firstSync = await replayCoord.syncOnce();
      expect(firstSync.status).toBe("OFFLINE");
      expect(firstSync.pushedCount).toBe(1);
      expect((await h.store.listAllPendingOperations()).length).toBe(1);
      nowMs += 60_000;
      const secondSync = await replayCoord.syncOnce();
      expect(secondSync.status).toBe("OK");
      expect(secondSync.replayedCount).toBe(1);
      expect(replayedCount).toBe(1);
      expect((await h.store.listAllPendingOperations()).length).toBe(0);

      const finalPlan = (await h.store.getTripPlanForTrip(tripId))!.data;
      expect(finalPlan.plan_revision).toBe(3);
      const finalNr = finalPlan.needs_review as Array<Record<string, unknown>>;
      const finalNrByKey = new Map(finalNr.map((nr) => [String(nr.entry_key), nr]));
      expect(finalNrByKey.size).toBe(finalNr.length);
      expect(finalNrByKey.get("nr-hb-item-hb-item-nara-tea")).toMatchObject({
        source_kind: "SCHEDULE_ITEM",
        source_id: "hb-item-nara-tea",
        reason: "STRUCTURAL_ROUTE_CHANGE",
        resolution_status: "OPEN",
      });
      expect(finalNrByKey.get("nr-hb-item-hb-item-osa-kaiseki")).toMatchObject({
        source_kind: "SCHEDULE_ITEM",
        source_id: "hb-item-osa-kaiseki",
        reason: "STRUCTURAL_ROUTE_CHANGE",
        resolution_status: "OPEN",
      });
    } finally {
      await h.cleanup();
    }
  });

  it("advances offline plan and route revisions consistently across transit selection, boundary transit set, date materialization, and stacked structural edits (DEFECT-B7B-03)", async () => {
    const tripId = "d3000001-1111-4111-8111-111111111111";
    const routeAId = "d3000002-2222-4222-8222-222222222221";
    const routeBId = "d3000002-2222-4222-8222-222222222222";
    const planId = "d3000003-3333-4333-8333-333333333331";
    const budgetId = "d3000004-4444-4444-8444-444444444441";
    const scopeId = tripScopeId(tripId);

    const h = await createB5Harness({ apiFetch: jest.fn() });
    try {
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:500:1",
        changes: [
          {
            change_seq: 1,
            change_type: "UPSERT",
            cursor: "v2:500:1",
            entity_type: "trip",
            entity_id: tripId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-b7b03-seed-trip",
            occurred_at: "2026-12-09T03:00:00Z",
            payload: makeTripDto({
              id: tripId,
              scope_id: scopeId,
              status: "EXPLORING",
              base_currency: "JPY",
              expected_travelers: 2,
              version: 1,
            }),
          },
        ],
      });

      // Part 1: Offline CandidateRoute stack: route.create (v1) -> route.update_meta (v2) ->
      //         route.stop.update_details (v3) -> route.structure.apply (base=3 -> v4) ->
      //         second route set_anchor demotes routeA (v4 -> v5) -> routeB set_anchor (v1 -> v2)
      await h.store.queueCommand({
        operationId: "op-b7b03-rc-a",
        commandType: "route.create",
        entityType: "candidate_route",
        entityId: routeAId,
        scopeId,
        baseVersion: 0,
        payload: {
          trip_id: tripId,
          title: "Unseeded Route A",
          is_anchor: true,
          total_days: 5,
          expected_travelers: 2,
          start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
          end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
          day_budget_contexts: [],
          main_stops: [
            {
              stop_key: "stop-1",
              city_code: "TYO",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              nights: 2,
              estimated_minor: null,
              overlap_lodging_minor: "0",
              notes: "",
            },
          ],
          transits: [],
          day_trips: [],
          cost_lines: [],
        },
        clientCreatedAtIso: "2026-12-09T03:01:00Z",
      });
      expect((await h.store.getCandidateRoute(routeAId))?.version).toBe(1);

      await h.store.queueCommand({
        operationId: "op-b7b03-meta-a",
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: routeAId,
        scopeId,
        payload: {
          title: "Unseeded Route A Refined",
          day_budget_contexts: [
            [1, "stop-1"],
            [2, "stop-1"],
            [3, "stop-1"],
          ],
        },
        clientCreatedAtIso: "2026-12-09T03:02:00Z",
      });
      expect((await h.store.getCandidateRoute(routeAId))?.version).toBe(2);

      await h.store.queueCommand({
        operationId: "op-b7b03-stop-a",
        commandType: "route.stop.update_details",
        entityType: "candidate_route",
        entityId: routeAId,
        scopeId,
        payload: {
          stop_key: "stop-1",
          nights: 2,
          estimated_minor: "40000",
          overlap_lodging_minor: "5000",
        },
        clientCreatedAtIso: "2026-12-09T03:03:00Z",
      });
      expect((await h.store.getCandidateRoute(routeAId))?.version).toBe(3);

      const structRoute = await h.store.queueOfflineCandidateRouteStructureChange({
        operationId: "op-b7b03-insert-stop-a",
        routeId: routeAId,
        command: {
          type: "CandidateInsertStop",
          insert_index: 1,
          stop: {
            stop_key: "stop-2",
            city_code: "KYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 2,
            estimated_minor: "30000",
            overlap_lodging_minor: "0",
            notes: "",
          },
        },
        clientCreatedAtIso: "2026-12-09T03:04:00Z",
      });
      expect(structRoute.operation.baseVersion).toBe(3);
      expect((await h.store.getCandidateRoute(routeAId))?.version).toBe(4);

      // Creating routeB (non-anchor) leaves routeA at v4; setting routeB as anchor demotes routeA to v5
      await h.store.queueCommand({
        operationId: "op-b7b03-rc-b",
        commandType: "route.create",
        entityType: "candidate_route",
        entityId: routeBId,
        scopeId,
        baseVersion: 0,
        payload: {
          trip_id: tripId,
          title: "Alt Route B",
          is_anchor: false,
          total_days: 5,
          expected_travelers: 2,
          main_stops: [
            {
              stop_key: "stop-1",
              city_code: "OSA",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              nights: 4,
              estimated_minor: "50000",
              overlap_lodging_minor: "0",
              notes: "",
            },
          ],
          transits: [],
          day_trips: [],
          cost_lines: [],
        },
        clientCreatedAtIso: "2026-12-09T03:05:00Z",
      });
      expect((await h.store.getCandidateRoute(routeAId))?.version).toBe(4);
      await h.store.queueCommand({
        operationId: "op-b7b03-anchor-b",
        commandType: "route.set_anchor",
        entityType: "candidate_route",
        entityId: routeBId,
        scopeId,
        payload: {},
        clientCreatedAtIso: "2026-12-09T03:06:00Z",
      });
      const routeAAfterDemote = await h.store.getCandidateRoute(routeAId);
      const routeBAfterPromote = await h.store.getCandidateRoute(routeBId);
      expect(routeAAfterDemote?.data.is_anchor).toBe(false);
      expect(routeAAfterDemote?.version).toBe(5);
      expect(routeBAfterPromote?.data.is_anchor).toBe(true);
      expect(routeBAfterPromote?.version).toBe(2);

      // Finish routeA transit + day_budget_contexts so it can finalize cleanly
      await h.store.queueCommand({
        operationId: "op-b7b03-tr-a",
        commandType: "route.transit.upsert",
        entityType: "candidate_route",
        entityId: routeAId,
        scopeId,
        payload: {
          transit_key: "ct-stop-1-to-stop-2",
          status: "SPECIFIED",
          estimated_minor: "14000",
          estimated_duration_minutes: 135,
          overnight_kind: "NONE",
          overnight_nights: 0,
          included_in_main_ticket: false,
        },
        clientCreatedAtIso: "2026-12-09T03:07:00Z",
      });
      await h.store.queueCommand({
        operationId: "op-b7b03-ctx-a",
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: routeAId,
        scopeId,
        payload: {
          day_budget_contexts: [
            [1, "stop-1"],
            [2, "stop-1"],
            [3, "stop-2"],
            [4, "stop-2"],
            [5, "stop-2"],
          ],
        },
        clientCreatedAtIso: "2026-12-09T03:08:00Z",
      });
      expect((await h.store.getCandidateRoute(routeAId))?.version).toBe(7);

      // Part 2: Offline TripPlan stack:
      //   trip.finalize_route (rev 1) -> plan.transit.select_option (rev 2) ->
      //   plan.boundary_transit.set (rev 3) -> plan.structure.apply AddDayTrip (base=3 -> rev 4)
      await h.store.queueCommand({
        operationId: "op-b7b03-finalize",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        baseVersion: 1,
        payload: {
          candidate_route_id: routeAId,
          plan_id: planId,
          budget_id: budgetId,
        },
        clientCreatedAtIso: "2026-12-09T03:09:00Z",
      });
      const planAfterFinalize = await h.store.getTripPlanForTrip(tripId);
      expect(planAfterFinalize?.version).toBe(1);
      expect(planAfterFinalize?.data.plan_revision).toBe(1);
      const trKey = String(
        ((planAfterFinalize!.data.inter_leg_transits as Array<Record<string, unknown>>)[0] ?? {})
          .transit_key
      );
      expect(trKey).toBe("ilt-ct-stop-1-to-stop-2");

      await h.store.queueCommand({
        operationId: "op-b7b03-transit-select",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        payload: {
          transit_key: trKey,
          status: "SPECIFIED",
          selected_option_id: "opt-private",
          options: [
            {
              option_id: "opt-private",
              label: "Private Transfer",
              mode: "CAR",
              estimated_minor: "12000",
              door_to_door_buffer_minutes: 15,
              overnight_kind: "NONE",
              overnight_nights: 0,
              included_in_main_ticket: false,
              pricing_basis: "PER_PERSON",
              vehicle_capacity: null,
              participant_ids: [],
              segments: [
                {
                  segment_id: "seg-1",
                  origin_code: "TYO",
                  destination_code: "KYO",
                  mode: "CAR",
                  duration_minutes: 180,
                  waypoints: [],
                },
              ],
            },
          ],
          departure_day: 3,
          overnight_kind: "NONE",
          overnight_nights: 0,
          included_in_main_ticket: false,
        },
        clientCreatedAtIso: "2026-12-09T03:10:00Z",
      });
      const planAfterTransit = await h.store.getTripPlanForTrip(tripId);
      expect(planAfterTransit?.version).toBe(2);
      expect(planAfterTransit?.data.plan_revision).toBe(2);
      expect(planAfterTransit?.data.plan_revision_id).toBe(`${planId}-rev-2`);

      await h.store.queueCommand({
        operationId: "op-b7b03-boundary-set",
        commandType: "plan.boundary_transit.set",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        payload: {
          boundary_kind: "END",
          boundary_point: {
            location_code: "HAN",
            country_code: "VN",
            timezone: "Asia/Ho_Chi_Minh",
          },
          status: "SPECIFIED",
          departure_day: 5,
        },
        clientCreatedAtIso: "2026-12-09T03:11:00Z",
      });
      const planAfterBoundary = await h.store.getTripPlanForTrip(tripId);
      expect(planAfterBoundary?.version).toBe(3);
      expect(planAfterBoundary?.data.plan_revision).toBe(3);
      expect(planAfterBoundary?.data.plan_revision_id).toBe(`${planId}-rev-3`);
      expect((planAfterBoundary?.data.end_boundary as Record<string, unknown>)?.location_code).toBe(
        "HAN"
      );

      // Stacked offline AddDayTrip MUST bind to base_version = 3 (matching server revision after
      // finalize -> transit.select_option -> boundary_transit.set), NEVER stale base_version = 1!
      const structPlan = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-b7b03-add-dt",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-nikko-stacked",
            base_leg_key: "leg-stop-1",
            city_code: "NIKKO",
            country_code: "JP",
            scheduled_day: 2,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "4500",
            notes: "",
          },
        },
        clientCreatedAtIso: "2026-12-09T03:12:00Z",
      });
      expect(structPlan.operation.baseVersion).toBe(3);
      expect(structPlan.evaluation.preview.base_plan_revision).toBe(3);
      expect((await h.store.getTripPlanForTrip(tripId))?.version).toBe(4);

      // Re-evaluating the exact same AddDayTrip on the rev-3 projected plan yields an identical hash
      const parityEval = evaluateOfflineTripPlanStructureChange({
        wirePlan: planAfterBoundary!.data,
        tripState: "PLANNING",
        wireCommand: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-nikko-stacked",
            base_leg_key: "leg-stop-1",
            city_code: "NIKKO",
            country_code: "JP",
            scheduled_day: 2,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "4500",
            notes: "",
          },
        },
        nowUtcIso: "2026-12-09T03:12:00Z",
      });
      expect(structPlan.evaluation.preview.preview_input_hash).toBe(
        parityEval.preview.preview_input_hash
      );

      // Part 3: Synced plan at rev 1 with preserved HardBooking -> offline plan.dates.materialize
      //         advances plan_revision 1 -> 2 AND updates HardBooking placement/status -> stacked
      //         offline plan.structure.apply binds to base_version = 2 with matching hash!
      const matTripId = "d3000009-1111-4111-8111-111111111111";
      const matPlanId = "d3000009-3333-4333-8333-333333333331";
      const matScopeId = tripScopeId(matTripId);
      const syncedMatPlan = makeWirePlan({
        id: matPlanId,
        trip_id: matTripId,
        scope_id: matScopeId,
        plan_revision: 1,
        total_days: 5,
        legs: [
          {
            leg_key: "leg-tyo",
            position: 0,
            city_code: "TYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 1,
            end_day: 3,
            nights: 2,
            requires_lodging: true,
            started: false,
            estimated_minor: "40000",
          },
          {
            leg_key: "leg-kyo",
            position: 1,
            city_code: "KYO",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            start_day: 3,
            end_day: 5,
            nights: 2,
            requires_lodging: true,
            started: false,
            estimated_minor: "30000",
          },
        ],
        inter_leg_transits: [
          {
            transit_key: "ilt-tyo-kyo",
            position: 0,
            from_leg_key: "leg-tyo",
            to_leg_key: "leg-kyo",
            status: "SPECIFIED",
            estimated_minor: "14000",
            estimated_duration_minutes: 135,
            overnight_kind: "NONE",
            overnight_nights: 0,
            departure_day: 3,
            started: false,
            included_in_main_ticket: false,
          },
        ],
        bookings: [
          {
            booking_id: "bk-tyo-fixed",
            title: "Tokyo Flight Arrival",
            is_hard_booking: true,
            target_kind: "LEG",
            target_id: "leg-tyo",
            scheduled_day: 2,
            status: "ACTIVE",
          },
        ],
        schedule_items: [
          {
            item_id: "hb-tyo-fixed",
            leg_id: "leg-tyo",
            day_trip_id: null,
            title: "Tokyo Flight Arrival",
            day_index: 2,
            start_minute: 600,
            end_minute: 660,
            fixity: "HARD_BOOKING",
            booking_id: "bk-tyo-fixed",
            participants: ["p1"],
            status: "SCHEDULED",
          },
        ],
        materialized_events: [
          {
            item_id: "hb-tyo-fixed",
            is_hard_booking: true,
            temporal_type: "FIXED_INSTANT",
            local_date: "2026-10-11",
            day_index: 2,
          },
        ],
      });
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:501:2",
        changes: [
          {
            change_seq: 2,
            change_type: "UPSERT",
            cursor: "v2:501:1",
            entity_type: "trip",
            entity_id: matTripId,
            entity_version: 1,
            scope_id: matScopeId,
            origin_operation_id: "op-mat-seed-t",
            occurred_at: "2026-12-09T03:15:00Z",
            payload: makeTripDto({
              id: matTripId,
              scope_id: matScopeId,
              status: "PLANNING",
              base_currency: "JPY",
              version: 1,
            }),
          },
          {
            change_seq: 3,
            change_type: "UPSERT",
            cursor: "v2:501:2",
            entity_type: "trip_plan",
            entity_id: matPlanId,
            entity_version: 1,
            scope_id: matScopeId,
            origin_operation_id: "op-mat-seed-p",
            occurred_at: "2026-12-09T03:15:00Z",
            payload: syncedMatPlan,
          },
        ],
      });

      // Shift trip_start_date to 2026-10-20 -> 2026-10-11 falls outside trip window ->
      // confirm_hard_booking_needs_review=true parks hb-tyo-fixed & bk-tyo-fixed AND bumps rev 1 -> 2!
      await h.store.queueCommand({
        operationId: "op-b7b03-materialize",
        commandType: "plan.dates.materialize",
        entityType: "trip_plan",
        entityId: matPlanId,
        scopeId: matScopeId,
        baseVersion: 1,
        payload: {
          trip_start_date: "2026-10-20",
          rule_set_version: "time-01/v1",
          preview_input_hash: "a".repeat(64),
          preview_token: "signed-token",
          resolutions: {},
          confirm_hard_booking_needs_review: true,
        },
        clientCreatedAtIso: "2026-12-09T03:16:00Z",
      });
      const planAfterMat = await h.store.getTripPlan(matPlanId);
      expect(planAfterMat?.version).toBe(2);
      expect(planAfterMat?.data.plan_revision).toBe(2);
      expect(planAfterMat?.data.time_basis).toBe("FIXED_LOCAL");
      expect(planAfterMat?.data.trip_start_date).toBe("2026-10-20");
      expect(
        ((planAfterMat!.data.bookings as Array<Record<string, unknown>>)[0] ?? {}).status
      ).toBe("NEEDS_REVIEW");
      expect(
        ((planAfterMat!.data.schedule_items as Array<Record<string, unknown>>)[0] ?? {}).status
      ).toBe("UNSCHEDULED");

      const postMatStruct = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-b7b03-post-mat-dt",
        planId: matPlanId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-kamakura",
            base_leg_key: "leg-tyo",
            city_code: "KAM",
            country_code: "JP",
            scheduled_day: 2,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "2500",
            notes: "",
          },
        },
        clientCreatedAtIso: "2026-12-09T03:17:00Z",
      });
      expect(postMatStruct.operation.baseVersion).toBe(2);
      expect((await h.store.getTripPlan(matPlanId))?.version).toBe(3);
    } finally {
      await h.cleanup();
    }
  });

  it("preserves non-double-projection through partial pull and 410 snapshot recovery for transit selection, date materialization, and structural edits while preserving genuine 409 REPREVIEW_REQUIRED", async () => {
    const tripId = "d4000001-1111-4111-8111-111111111111";
    const planId = "d4000003-3333-4333-8333-333333333331";
    const scopeId = tripScopeId(tripId);

    const basePlan = makeWirePlan({
      id: planId,
      trip_id: tripId,
      scope_id: scopeId,
      plan_revision: 1,
      total_days: 5,
      legs: [
        {
          leg_key: "leg-tyo",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 3,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "40000",
        },
        {
          leg_key: "leg-osa",
          position: 1,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 3,
          end_day: 5,
          nights: 2,
          requires_lodging: true,
          started: false,
          estimated_minor: "30000",
        },
      ],
      inter_leg_transits: [
        {
          transit_key: "ilt-tyo-osa",
          position: 0,
          from_leg_key: "leg-tyo",
          to_leg_key: "leg-osa",
          status: "SPECIFIED",
          estimated_minor: "14500",
          estimated_duration_minutes: 150,
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 3,
          started: false,
          included_in_main_ticket: false,
          options: [
            {
              option_id: "opt-shinkansen",
              label: "Shinkansen",
              mode: "TRAIN",
              estimated_minor: "14500",
              door_to_door_buffer_minutes: 20,
              overnight_kind: "NONE",
              overnight_nights: 0,
              included_in_main_ticket: false,
              pricing_basis: "PER_PERSON",
              vehicle_capacity: null,
              participant_ids: [],
              segments: [
                {
                  segment_id: "s1",
                  origin_code: "TYO",
                  destination_code: "OSA",
                  mode: "TRAIN",
                  duration_minutes: 150,
                  waypoints: [],
                },
              ],
            },
          ],
          selected_option_id: "opt-shinkansen",
        },
      ],
      day_trips: [],
    });

    const h = await createB5Harness({ apiFetch: jest.fn() });
    try {
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:600:2",
        changes: [
          {
            change_seq: 1,
            change_type: "UPSERT",
            cursor: "v2:600:1",
            entity_type: "trip",
            entity_id: tripId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-rec-seed-t",
            occurred_at: "2026-12-09T03:20:00Z",
            payload: makeTripDto({
              id: tripId,
              scope_id: scopeId,
              status: "PLANNING",
              base_currency: "JPY",
              version: 1,
            }),
          },
          {
            change_seq: 2,
            change_type: "UPSERT",
            cursor: "v2:600:2",
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-rec-seed-p",
            occurred_at: "2026-12-09T03:20:00Z",
            payload: basePlan,
          },
        ],
      });

      // 1. Queue plan.dates.materialize offline (projects rev 1 -> 2)
      await h.store.queueCommand({
        operationId: "op-rec-mat-1",
        commandType: "plan.dates.materialize",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        baseVersion: 1,
        payload: {
          trip_start_date: "2026-10-10",
          rule_set_version: "time-01/v1",
          preview_input_hash: "b".repeat(64),
          preview_token: "tok-1",
          resolutions: {},
          confirm_hard_booking_needs_review: false,
        },
        clientCreatedAtIso: "2026-12-09T03:21:00Z",
      });
      expect((await h.store.getTripPlan(planId))?.version).toBe(2);

      // 2. Partial pull (hasMore = true) caches committed plan rev 2 from op-rec-mat-1 while
      //    retaining op-rec-mat-1 in pending_operations (trip v2 awaits page 2).
      const committedPlanRev2 = {
        ...basePlan,
        plan_revision: 2,
        plan_revision_id: `${planId}-rev-2`,
        time_basis: "FIXED_LOCAL",
        trip_start_date: "2026-10-10",
      };
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:601:3",
        hasMore: true,
        changes: [
          {
            change_seq: 3,
            change_type: "UPSERT",
            cursor: "v2:601:3",
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: 2,
            scope_id: scopeId,
            origin_operation_id: "op-rec-mat-1",
            occurred_at: "2026-12-09T03:21:30Z",
            payload: committedPlanRev2,
          },
        ],
      });
      // Must NOT double-project rev 2 -> rev 3!
      expect((await h.store.getTripPlan(planId))?.version).toBe(2);

      // 3. 410 Snapshot recovery delivers committed rev 2 (and trip v2) while retaining op-rec-mat-1
      //    for deferred idempotent replay (`SNAPSHOT_AWAITING_REPLAY`).
      const snapshotBody: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
        protocol_version: 2,
        snapshot_cursor: "v2:601:4",
        latest_control_cursor: ZERO_CURSOR,
        generated_at: "2026-12-09T03:22:00Z",
        authorized_scopes: [
          {
            scope_id: scopeId,
            scope_version: 1,
            key_epoch: 1,
          },
        ],
        items: [
          makeTripDto({
            id: tripId,
            scope_id: scopeId,
            status: "PLANNING",
            base_currency: "JPY",
            version: 2,
          }),
        ],
        tombstones: [],
        candidate_routes: [],
        candidate_route_tombstones: [],
        trip_plans: [committedPlanRev2],
        trip_budgets: [],
        places: [],
        wishlist_items: [],
        wishlist_item_tombstones: [],
      };
      await h.store.applySnapshotResync({
        ...snapshotBody,
        checksum_sha256: computeSnapshotChecksumV2(snapshotBody),
      });

      // Still MUST stay at committed rev 2 (zero double-projection across snapshot recovery)!
      expect((await h.store.getTripPlan(planId))?.version).toBe(2);

      // 4. Subsequent offline structural edit BEFORE deferred replay binds to exact rev 2 (NOT 3!)
      const followUpStruct = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-rec-struct-after-snap",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-uji-after-snap",
            base_leg_key: "leg-osa",
            city_code: "UJI",
            country_code: "JP",
            scheduled_day: 4,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "3000",
            notes: "",
          },
        },
        clientCreatedAtIso: "2026-12-09T03:23:00Z",
      });
      expect(followUpStruct.operation.baseVersion).toBe(2);
      expect((await h.store.getTripPlan(planId))?.version).toBe(3);

      // 5. Partial pull caches committed rev 3 from op-rec-struct-after-snap (while retaining its
      //    pending row because hasMore=true) + Device 2 advances server plan to rev 4 ->
      //    reconciled preimage MUST NOT shadow newer server rev 4!
      const optimisticAfterSnap = followUpStruct.evaluation.optimisticWirePlan as Record<
        string,
        unknown
      >;
      const committedRev3: Record<string, unknown> = {
        ...optimisticAfterSnap,
        plan_revision: 3,
      };
      const competingRev4: Record<string, unknown> = {
        ...committedRev3,
        plan_revision: 4,
        plan_revision_id: `${planId}-rev-4`,
        day_trips: [
          ...((committedRev3.day_trips as unknown[]) ?? []),
          {
            day_trip_key: "dt-host-nara",
            base_leg_key: "leg-osa",
            city_code: "NARA",
            country_code: "JP",
            scheduled_day: 4,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "2000",
            notes: "",
          },
        ],
      };
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:603:6",
        hasMore: true,
        changes: [
          {
            change_seq: 5,
            change_type: "UPSERT",
            cursor: "v2:602:5",
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: 3,
            scope_id: scopeId,
            origin_operation_id: "op-rec-struct-after-snap",
            occurred_at: "2026-12-09T03:24:00Z",
            payload: committedRev3,
          },
          {
            change_seq: 6,
            change_type: "UPSERT",
            cursor: "v2:603:6",
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: 4,
            scope_id: scopeId,
            origin_operation_id: "op-device2-compete",
            occurred_at: "2026-12-09T03:24:30Z",
            payload: competingRev4,
          },
        ],
      });
      const planAfterCompete = await h.store.getTripPlan(planId);
      expect(planAfterCompete?.version).toBe(4);
      expect(
        (planAfterCompete?.data.day_trips as Array<Record<string, unknown>>).map(
          (d) => d.day_trip_key
        )
      ).toEqual(["dt-uji-after-snap", "dt-host-nara"]);
    } finally {
      await h.cleanup();
    }
  });

  it("preserves manual transit overrides on timing-only and non-pricing edits and matches Python structural preview hashes byte-for-byte", async () => {
    const h = await createB5Harness({ apiFetch: jest.fn() as unknown as typeof fetch });
    const tripId = "99999999-9999-4999-8999-999999999901";
    const planId = "99999999-9999-4999-8999-999999999902";
    const scopeId = tripScopeId(tripId);

    const opt1 = {
      option_id: "opt-1",
      label: "Local Express",
      mode: "TRAIN",
      segments: [
        {
          segment_id: "seg-1",
          origin_code: "TYO",
          destination_code: "OSA",
          mode: "TRAIN",
          duration_minutes: 60,
          waypoints: [],
        },
      ],
      door_to_door_buffer_minutes: 0,
      overnight_kind: "NONE",
      overnight_nights: 0,
      included_in_main_ticket: false,
      estimated_minor: "1000",
      pricing_basis: "PER_PERSON",
      vehicle_capacity: null,
      participant_ids: [],
    };
    const opt2 = {
      option_id: "opt-2",
      label: "Shinkansen Nozomi",
      mode: "TRAIN",
      segments: [
        {
          segment_id: "seg-2",
          origin_code: "TYO",
          destination_code: "OSA",
          mode: "TRAIN",
          duration_minutes: 75,
          waypoints: [],
        },
      ],
      door_to_door_buffer_minutes: 0,
      overnight_kind: "NONE",
      overnight_nights: 0,
      included_in_main_ticket: false,
      estimated_minor: "2500",
      pricing_basis: "PER_PERSON",
      vehicle_capacity: null,
      participant_ids: [],
    };

    const makeBasePlanDto = (planRev: number): Record<string, unknown> => ({
      id: planId,
      trip_id: tripId,
      scope_id: scopeId,
      source_candidate_route_id: null,
      plan_revision: planRev,
      plan_revision_id: `${planId}-rev-${planRev}`,
      rule_set_version: "route-rules/v1",
      total_days: 5,
      expected_travelers: 2,
      start_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      end_boundary: { location_code: "SGN", country_code: "VN", timezone: "Asia/Ho_Chi_Minh" },
      day_budget_contexts: [
        [1, "leg-tyo"],
        [2, "leg-tyo"],
        [3, "leg-osa"],
        [4, "leg-osa"],
        [5, "leg-osa"],
      ],
      legs: [
        {
          leg_key: "leg-tyo",
          position: 0,
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 3,
          nights: 2,
          started: false,
          estimated_minor: "30000",
          source_stop_key: "s1",
        },
        {
          leg_key: "leg-osa",
          position: 1,
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 3,
          end_day: 5,
          nights: 2,
          started: false,
          estimated_minor: "25000",
          source_stop_key: "s2",
        },
      ],
      inter_leg_transits: [
        {
          transit_key: "ilt-1",
          position: 0,
          from_leg_key: "leg-tyo",
          to_leg_key: "leg-osa",
          status: "SPECIFIED",
          options: [opt1],
          selected_option_id: "opt-1",
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 3,
          departure_minute_of_day: 480,
          started: false,
          // Manual overrides distinct from opt-1's 1000/60!
          estimated_minor: "5000",
          estimated_duration_minutes: 90,
          included_in_main_ticket: false,
          source_candidate_transit_key: "ct-1",
        },
      ],
      boundary_transits: [
        {
          boundary_key: "bt-start",
          boundary_kind: "START",
          from_location_code: "SGN",
          to_location_code: "TYO",
          leg_key: "leg-tyo",
          status: "UNSPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: 1,
        },
        {
          boundary_key: "bt-end",
          boundary_kind: "END",
          from_location_code: "OSA",
          to_location_code: "SGN",
          leg_key: "leg-osa",
          status: "UNSPECIFIED",
          options: [],
          selected_option_id: null,
          departure_day: 5,
        },
      ],
      day_trips: [],
      bookings: [],
      schedule_items: [],
      needs_review: [],
      materialized_events: [],
      wishlist_place_ids: [],
    });

    const resetServerPlan = async (planDto: Record<string, unknown>, seqBase: number) => {
      await h.db.runAsync("DELETE FROM pending_operations");
      await h.db.runAsync("DELETE FROM local_structure_preimages");
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: `v2:${700 + seqBase}:${seqBase + 2}`,
        changes: [
          {
            change_seq: seqBase + 1,
            change_type: "UPSERT",
            cursor: `v2:${700 + seqBase}:${seqBase + 1}`,
            entity_type: "trip",
            entity_id: tripId,
            entity_version: 2,
            scope_id: scopeId,
            origin_operation_id: `op-seed-trip-${seqBase}`,
            occurred_at: "2026-12-09T03:30:00Z",
            payload: makeTripDto({
              id: tripId,
              scope_id: scopeId,
              status: "PLANNING",
              base_currency: "JPY",
              expected_travelers: 2,
              version: 2,
            }),
          },
          {
            change_seq: seqBase + 2,
            change_type: "UPSERT",
            cursor: `v2:${700 + seqBase}:${seqBase + 2}`,
            entity_type: "trip_plan",
            entity_id: planId,
            entity_version: Number(planDto.plan_revision),
            scope_id: scopeId,
            origin_operation_id: `op-seed-plan-${seqBase}`,
            occurred_at: "2026-12-09T03:30:00Z",
            payload: planDto,
          },
        ],
      });
    };

    try {
      // Case A: Timing-only update on transit with selected_option_id='opt-1' (1000/60) and
      // manual overrides (5000/90) MUST preserve 5000/90 and converge on real Python backend
      // with an identical subsequent structural preview_input_hash!
      const basePlanA = makeBasePlanDto(1);
      await resetServerPlan(basePlanA, 10);
      const timingOp = await h.store.queueCommand({
        operationId: "op-timing-only-1",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        payload: {
          transit_key: "ilt-1",
          departure_day: 2,
          departure_minute_of_day: 540,
        },
        clientCreatedAtIso: "2026-12-09T03:31:00Z",
      });
      const planAfterTiming = await h.store.getTripPlan(planId);
      expect(planAfterTiming?.version).toBe(2);
      const timingTr = (
        planAfterTiming?.data.inter_leg_transits as Array<Record<string, unknown>>
      )[0]!;
      expect(timingTr.estimated_minor).toBe("5000");
      expect(timingTr.estimated_duration_minutes).toBe(90);
      expect(timingTr.departure_day).toBe(2);
      expect(timingTr.departure_minute_of_day).toBe(540);

      const stackedStructA = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-struct-after-timing-1",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-nara-timing",
            base_leg_key: "leg-osa",
            city_code: "NARA",
            country_code: "JP",
            scheduled_day: 4,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "2500",
            notes: "",
          },
        },
        clientCreatedAtIso: "2026-12-09T03:31:30Z",
      });
      expect(stackedStructA.operation.baseVersion).toBe(2);
      assertTransitSelectAndStructureConvergeOnBackend({
        initialPlanDto: basePlanA,
        transitOp: timingOp,
        offlinePlanAfterTransit: planAfterTiming!.data,
        stackedStructureOp: stackedStructA.operation,
      });

      // Case B: Adding an alternative unselected option (opt-1 unchanged) MUST preserve 5000/90
      // and converge with zero REPREVIEW_REQUIRED on Python!
      const basePlanB = makeBasePlanDto(1);
      await resetServerPlan(basePlanB, 20);
      const addAltOp = await h.store.queueCommand({
        operationId: "op-add-alt-option",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        payload: {
          transit_key: "ilt-1",
          options: [opt1, opt2],
        },
        clientCreatedAtIso: "2026-12-09T03:32:00Z",
      });
      const planAfterAlt = await h.store.getTripPlan(planId);
      const altTr = (planAfterAlt?.data.inter_leg_transits as Array<Record<string, unknown>>)[0]!;
      expect(altTr.estimated_minor).toBe("5000");
      expect(altTr.estimated_duration_minutes).toBe(90);

      const stackedStructB = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-struct-after-alt",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-uji-alt",
            base_leg_key: "leg-osa",
            city_code: "UJI",
            country_code: "JP",
            scheduled_day: 4,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "1500",
            notes: "",
          },
        },
        clientCreatedAtIso: "2026-12-09T03:32:30Z",
      });
      assertTransitSelectAndStructureConvergeOnBackend({
        initialPlanDto: basePlanB,
        transitOp: addAltOp,
        offlinePlanAfterTransit: planAfterAlt!.data,
        stackedStructureOp: stackedStructB.operation,
      });

      // Case C: Switching selected_option_id to opt-2 recalculates price (2500 * 2 = 5000) & duration (75)
      const basePlanC = makeBasePlanDto(1);
      await resetServerPlan(basePlanC, 30);
      const switchOptOp = await h.store.queueCommand({
        operationId: "op-switch-opt-2",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        payload: {
          transit_key: "ilt-1",
          options: [opt1, opt2],
          selected_option_id: "opt-2",
        },
        clientCreatedAtIso: "2026-12-09T03:33:00Z",
      });
      const planAfterSwitch = await h.store.getTripPlan(planId);
      const switchTr = (
        planAfterSwitch?.data.inter_leg_transits as Array<Record<string, unknown>>
      )[0]!;
      expect(switchTr.estimated_minor).toBe("5000");
      expect(switchTr.estimated_duration_minutes).toBe(75);
      const stackedStructC = await h.store.queueOfflineTripPlanStructureChange({
        operationId: "op-struct-after-switch",
        planId,
        command: {
          type: "AddDayTrip",
          day_trip: {
            day_trip_key: "dt-kobe-switch",
            base_leg_key: "leg-osa",
            city_code: "UKB",
            country_code: "JP",
            scheduled_day: 4,
            return_minute_of_day: 1080,
            place_ids: [],
            estimated_minor: "2000",
            notes: "",
          },
        },
        clientCreatedAtIso: "2026-12-09T03:33:30Z",
      });
      assertTransitSelectAndStructureConvergeOnBackend({
        initialPlanDto: basePlanC,
        transitOp: switchOptOp,
        offlinePlanAfterTransit: planAfterSwitch!.data,
        stackedStructureOp: stackedStructC.operation,
      });

      // Case D: Clearing selected_option_id to null without explicit estimated_minor clears estimate to null
      const basePlanD = makeBasePlanDto(1);
      await resetServerPlan(basePlanD, 40);
      const clearOptOp = await h.store.queueCommand({
        operationId: "op-clear-opt",
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: planId,
        scopeId,
        payload: {
          transit_key: "ilt-1",
          selected_option_id: null,
        },
        clientCreatedAtIso: "2026-12-09T03:34:00Z",
      });
      const planAfterClear = await h.store.getTripPlan(planId);
      const clearTr = (
        planAfterClear?.data.inter_leg_transits as Array<Record<string, unknown>>
      )[0]!;
      expect(clearTr.selected_option_id).toBeNull();
      expect(clearTr.estimated_minor).toBeNull();
      expect(clearTr.estimated_duration_minutes).toBe(90);
      assertTransitSelectAndStructureConvergeOnBackend({
        initialPlanDto: basePlanD,
        transitOp: clearOptOp,
        offlinePlanAfterTransit: planAfterClear!.data,
      });
    } finally {
      await h.cleanup();
    }
  });

  it("enforces effective EXPLORING trip state transactionally at the queue boundary across server pulls, pending finalization, and pending Return to Exploring", async () => {
    const h = await createB5Harness({ apiFetch: jest.fn() as unknown as typeof fetch });
    const tripId = "99999999-9999-4999-8999-999999999911";
    const routeId = "99999999-9999-4999-8999-999999999912";
    const route2Id = "99999999-9999-4999-8999-999999999913";
    const scopeId = tripScopeId(tripId);

    try {
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:800:2",
        changes: [
          {
            change_seq: 1,
            change_type: "UPSERT",
            cursor: "v2:800:1",
            entity_type: "trip",
            entity_id: tripId,
            entity_version: 2,
            scope_id: scopeId,
            origin_operation_id: "op-guard-seed-trip",
            occurred_at: "2026-12-09T03:40:00Z",
            payload: makeTripDto({
              id: tripId,
              scope_id: scopeId,
              status: "PLANNING",
              base_currency: "JPY",
              version: 2,
            }),
          },
          {
            change_seq: 2,
            change_type: "UPSERT",
            cursor: "v2:800:2",
            entity_type: "candidate_route",
            entity_id: routeId,
            entity_version: 1,
            scope_id: scopeId,
            origin_operation_id: "op-guard-seed-route",
            occurred_at: "2026-12-09T03:40:00Z",
            payload: makeWireRoute({ id: routeId, trip_id: tripId, version: 1 }),
          },
        ],
      });

      // 1. Server PLANNING trip rejects all EXPLORING-only commands & candidate structural edits transactionally
      await expect(
        h.store.queueCommand({
          operationId: "op-guard-reject-meta",
          commandType: "route.update_meta",
          entityType: "candidate_route",
          entityId: routeId,
          scopeId,
          payload: { title: "Disallowed Edit" },
          clientCreatedAtIso: "2026-12-09T03:41:00Z",
        })
      ).rejects.toThrow(TripStateGuardError);

      await expect(
        h.store.queueCommand({
          operationId: "op-guard-reject-create",
          commandType: "route.create",
          entityType: "candidate_route",
          entityId: route2Id,
          scopeId,
          payload: { trip_id: tripId, title: "Disallowed Route" },
          clientCreatedAtIso: "2026-12-09T03:41:10Z",
        })
      ).rejects.toThrow(TripStateGuardError);

      await expect(
        h.store.queueCommand({
          operationId: "op-guard-reject-fin",
          commandType: "trip.finalize_route",
          entityType: "trip",
          entityId: tripId,
          scopeId,
          payload: { candidate_route_id: routeId },
          clientCreatedAtIso: "2026-12-09T03:41:20Z",
        })
      ).rejects.toThrow(TripStateGuardError);

      await expect(
        h.store.queueOfflineCandidateRouteStructureChange({
          operationId: "op-guard-reject-struct",
          routeId,
          command: {
            type: "CandidateInsertStop",
            insert_index: 1,
            stop: {
              stop_key: "s-disallowed",
              city_code: "KYT",
              country_code: "JP",
              timezone: "Asia/Tokyo",
              nights: 1,
              estimated_minor: "10000",
            },
          },
          clientCreatedAtIso: "2026-12-09T03:41:30Z",
        })
      ).rejects.toThrow(TripStateGuardError);

      expect(await h.store.listAllPendingOperations()).toEqual([]);

      // 2. Pending trip.return_to_exploring restores effective EXPLORING state, allowing route edits,
      //    structural changes, and re-finalization!
      await h.store.queueCommand({
        operationId: "op-guard-return-exploring",
        commandType: "trip.return_to_exploring",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        payload: { new_route_id: route2Id },
        clientCreatedAtIso: "2026-12-09T03:42:00Z",
      });

      const allowedMeta = await h.store.queueCommand({
        operationId: "op-guard-allow-meta",
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: routeId,
        scopeId,
        payload: { title: "Allowed After Return" },
        clientCreatedAtIso: "2026-12-09T03:42:10Z",
      });
      expect(allowedMeta.commandType).toBe("route.update_meta");

      const allowedStruct = await h.store.queueOfflineCandidateRouteStructureChange({
        operationId: "op-guard-allow-struct",
        routeId,
        command: {
          type: "CandidateInsertStop",
          insert_index: 1,
          stop: {
            stop_key: "s-allowed",
            city_code: "KYT",
            country_code: "JP",
            timezone: "Asia/Tokyo",
            nights: 0,
            estimated_minor: null,
          },
        },
        decisions: {
          transit_data_actions: [["ct-1", "KEEP_IN_NEEDS_REVIEW"]],
          day_trip_actions: [],
          confirm_adjacent_city_merge: false,
        },
        clientCreatedAtIso: "2026-12-09T03:42:20Z",
      });
      expect(allowedStruct.operation.commandType).toBe("route.structure.apply");

      // 3. Pending trip.finalize_route transitions effective state back to PLANNING ->
      //    subsequent route mutation MUST be rejected!
      await h.store.queueCommand({
        operationId: "op-guard-pending-finalize",
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        scopeId,
        payload: { candidate_route_id: routeId },
        clientCreatedAtIso: "2026-12-09T03:42:30Z",
      });
      await expect(
        h.store.queueCommand({
          operationId: "op-guard-reject-after-pending-fin",
          commandType: "route.update_meta",
          entityType: "candidate_route",
          entityId: routeId,
          scopeId,
          payload: { title: "Disallowed After Pending Finalize" },
          clientCreatedAtIso: "2026-12-09T03:42:40Z",
        })
      ).rejects.toThrow(TripStateGuardError);

      // 4. Reconciled partial-pull case: server commits op-guard-pending-finalize (PLANNING), then
      //    another device returns trip to EXPLORING while op-guard-pending-finalize is still retained
      //    (hasMore=true) -> effective state is EXPLORING, so route edits succeed!
      await h.store.applyPullBatch({
        entitlementEvents: [],
        nextControlCursor: ZERO_CURSOR,
        nextCursor: "v2:802:4",
        hasMore: true,
        changes: [
          {
            change_seq: 3,
            change_type: "UPSERT",
            cursor: "v2:801:3",
            entity_type: "trip",
            entity_id: tripId,
            entity_version: 3,
            scope_id: scopeId,
            origin_operation_id: "op-guard-pending-finalize",
            occurred_at: "2026-12-09T03:43:00Z",
            payload: makeTripDto({
              id: tripId,
              scope_id: scopeId,
              status: "PLANNING",
              base_currency: "JPY",
              version: 3,
            }),
          },
          {
            change_seq: 4,
            change_type: "UPSERT",
            cursor: "v2:802:4",
            entity_type: "trip",
            entity_id: tripId,
            entity_version: 4,
            scope_id: scopeId,
            origin_operation_id: "op-device2-return-exploring",
            occurred_at: "2026-12-09T03:43:10Z",
            payload: makeTripDto({
              id: tripId,
              scope_id: scopeId,
              status: "EXPLORING",
              base_currency: "JPY",
              version: 4,
            }),
          },
        ],
      });
      const allowedAfterReconciled = await h.store.queueCommand({
        operationId: "op-guard-allow-after-reconciled-return",
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: routeId,
        scopeId,
        payload: { title: "Allowed After Server Return" },
        clientCreatedAtIso: "2026-12-09T03:43:20Z",
      });
      expect(allowedAfterReconciled.commandType).toBe("route.update_meta");
    } finally {
      await h.cleanup();
    }
  });

  it("enforces zero node:* built-in imports and zero Buffer usages across apps/mobile/src (Hermes-safe)", () => {
    const srcRoot = path.resolve(__dirname, "../src");
    const violations: string[] = [];

    const walk = (dir: string): void => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          walk(full);
        } else if (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) {
          const content = fs.readFileSync(full, "utf-8");
          if (/from\s+["']node:|require\(["']node:/.test(content)) {
            violations.push(`node: import in ${path.relative(srcRoot, full)}`);
          }
          if (/\bBuffer\./.test(content)) {
            violations.push(`Buffer. usage in ${path.relative(srcRoot, full)}`);
          }
        }
      }
    };

    walk(srcRoot);
    expect(violations).toEqual([]);
  });
});
