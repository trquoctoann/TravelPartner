import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type { MobileConfig } from "@/bootstrap/config";
import type { OpenedAccountStorage } from "@/bootstrap/providers";
import type { TravelPartnerApiClient } from "@/platform/api/client";
import type {
  AccountProfileResponseDto,
  AccountSessionListResponseDto,
  BootstrapAccountResponseDto,
  RevokeAllSessionsResponseDto,
  RevokeSessionResponseDto,
  SessionStatusResponseDto,
  SyncChangeResponseDto,
  SyncChangesResponseDto,
  SyncCommandResponseDto,
  SyncSnapshotResponseDto,
  TripListResponseDto,
  TripResponseDto,
} from "@/platform/api/errors";
import type { AuthProviderClient, AuthSessionTokens, SignUpResult } from "@/platform/auth/authClient";
import {
  type EncryptedSqliteAdapter,
  LocalShellDatabase,
  type SqliteAdapter,
} from "@/platform/database/sqlite";
import { ControllableConnectivityMonitor } from "@/platform/network/connectivity";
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
  computeSnapshotChecksumV3,
  tripScopeId,
  ZERO_CURSOR,
  ZERO_CURSOR_V3,
} from "@/platform/sync/cursor";
import { SyncStore } from "@/platform/sync/syncStore";

import { RealSqliteBridgeAdapter } from "./realSqliteAdapter";

export const TEST_MOBILE_CONFIG: MobileConfig = {
  environment: "local",
  apiBaseUrl: "http://127.0.0.1:8000",
  authBaseUrl: "http://127.0.0.1:54321/auth/v1",
  authPublishableKey: "sb_publishable_r1_test_key_123456",
  authRedirectUrl: "travelpartner://auth/callback",
  requestTimeoutMs: 5000,
};

export function makeTestJwt(
  expEpochSec: number,
  sub = "sub-r1-user",
  sid = "sid-r1-device-1"
): string {
  const header = Buffer.from(JSON.stringify({ alg: "ES256", typ: "JWT" })).toString("base64url");
  const payload = Buffer.from(
    JSON.stringify({
      iss: "http://127.0.0.1:54321/auth/v1",
      aud: "authenticated",
      role: "authenticated",
      sub,
      session_id: sid,
      iat: expEpochSec - 3600,
      exp: expEpochSec,
    })
  ).toString("base64url");
  return `${header}.${payload}.sig-test`;
}

export function makeFreshAuthTokens(overrides?: Partial<AuthSessionTokens>): AuthSessionTokens {
  const nowSec = Math.floor(Date.now() / 1000);
  return {
    accessToken: makeTestJwt(nowSec + 3600),
    refreshToken: "rt-fresh-token-1",
    tokenType: "bearer",
    expiresIn: 3600,
    expiresAtEpochSec: nowSec + 3600,
    user: { id: "sub-r1-user", email: "linh@example.com" },
    ...overrides,
  };
}

export function makeTestTripDto(overrides: Partial<TripResponseDto> = {}): TripResponseDto {
  const id = overrides.id ?? "11111111-1111-4111-8111-111111111111";
  return {
    id,
    scope_id: overrides.scope_id ?? tripScopeId(id),
    mode: "SOLO",
    status: "PLANNING",
    title: "Kyoto Autumn Trip",
    destination_summary: "Kyoto, Japan",
    notes: "",
    base_currency: "JPY",
    currency_registry_version: "iso4217-subset/v1",
    expected_travelers: 1,
    start_timezone: "Asia/Tokyo",
    end_timezone: null,
    start_at_utc: null,
    end_at_utc: null,
    version: 1,
    deleted_at: null,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
    ...overrides,
  };
}

export function makeUpsertSyncChange(
  trip: TripResponseDto,
  changeSeq: number,
  originOperationId = `op-seed-${changeSeq}`
): SyncChangeResponseDto {
  return {
    change_seq: changeSeq,
    change_type: "UPSERT",
    cursor: `v3:${100 + changeSeq}:${changeSeq}`,
    entity_id: trip.id,
    entity_type: "trip",
    entity_version: trip.version,
    occurred_at: trip.updated_at,
    origin_operation_id: originOperationId,
    payload: { ...trip },
    scope_id: trip.scope_id,
  };
}

export function makeDefaultBootstrapResponse(
  overrides: Partial<BootstrapAccountResponseDto> = {}
): BootstrapAccountResponseDto {
  return {
    account_id: "acct-r1-alpha",
    display_name: "Linh Nguyen",
    preferred_locale: "en",
    preferred_currency: "VND",
    home_timezone: "Asia/Ho_Chi_Minh",
    status: "ACTIVE",
    session_epoch: 1,
    current_session_id: "sess-current-1",
    version: 1,
    created_at: "2026-12-04T00:00:00Z",
    updated_at: "2026-12-04T00:00:00Z",
    created: false,
    ...overrides,
  };
}

export class InMemoryExpoFileSystem implements ExpoFileSystemPort {
  readonly documentDirectory = "file:///r1-test-doc/";
  private readonly files = new Map<string, string>();
  private readonly dirs = new Set<string>(["file:///r1-test-doc"]);

  private normalize(uri: string): string {
    return uri.endsWith("/") && uri.length > 1 ? uri.slice(0, -1) : uri;
  }

  async getInfoAsync(uri: string): Promise<ExpoFileInfo> {
    const key = this.normalize(uri);
    if (this.files.has(key)) {
      return { exists: true, isDirectory: false };
    }
    if (this.dirs.has(key)) {
      return { exists: true, isDirectory: true };
    }
    return { exists: false, isDirectory: false };
  }

  async makeDirectoryAsync(uri: string): Promise<void> {
    const key = this.normalize(uri);
    this.dirs.add(key);
    let idx = key.indexOf("/", "file:///".length);
    while (idx !== -1) {
      this.dirs.add(key.slice(0, idx));
      idx = key.indexOf("/", idx + 1);
    }
  }

  async readAsStringAsync(uri: string): Promise<string> {
    const key = this.normalize(uri);
    const value = this.files.get(key);
    if (value === undefined) {
      throw new Error(`ENOENT: ${uri}`);
    }
    return value;
  }

  async writeAsStringAsync(uri: string, contents: string): Promise<void> {
    const key = this.normalize(uri);
    const parent = key.slice(0, key.lastIndexOf("/"));
    if (parent) {
      await this.makeDirectoryAsync(parent);
    }
    this.files.set(key, contents);
  }

  async moveAsync(options: { from: string; to: string }): Promise<void> {
    const fromKey = this.normalize(options.from);
    const toKey = this.normalize(options.to);
    const value = this.files.get(fromKey);
    if (value === undefined) {
      throw new Error(`ENOENT move from: ${options.from}`);
    }
    this.files.delete(fromKey);
    this.files.set(toKey, value);
  }

  async deleteAsync(uri: string): Promise<void> {
    const key = this.normalize(uri);
    this.files.delete(key);
    this.dirs.delete(key);
    const prefix = `${key}/`;
    for (const f of [...this.files.keys()]) {
      if (f.startsWith(prefix)) {
        this.files.delete(f);
      }
    }
    for (const d of [...this.dirs]) {
      if (d.startsWith(prefix)) {
        this.dirs.delete(d);
      }
    }
  }

  async readDirectoryAsync(uri: string): Promise<string[]> {
    const key = this.normalize(uri);
    const prefix = `${key}/`;
    const entries = new Set<string>();
    for (const f of this.files.keys()) {
      if (f.startsWith(prefix)) {
        const rest = f.slice(prefix.length);
        entries.add(rest.split("/")[0] ?? rest);
      }
    }
    for (const d of this.dirs) {
      if (d.startsWith(prefix)) {
        const rest = d.slice(prefix.length);
        entries.add(rest.split("/")[0] ?? rest);
      }
    }
    return [...entries];
  }
}

export class InMemorySecureStore implements SecureStoreModulePort {
  readonly WHEN_UNLOCKED_THIS_DEVICE_ONLY = 6;
  readonly items = new Map<string, string>();
  failOnDelete = false;

  async isAvailableAsync(): Promise<boolean> {
    return true;
  }

  async getItemAsync(key: string): Promise<string | null> {
    return this.items.get(key) ?? null;
  }

  async setItemAsync(key: string, value: string): Promise<void> {
    this.items.set(key, value);
  }

  async deleteItemAsync(key: string): Promise<void> {
    if (this.failOnDelete) {
      throw new Error(`Simulated SecureStore delete failure for ${key}`);
    }
    this.items.delete(key);
  }
}

export class NodeTestAeadCipher implements AeadCipherPort {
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
    const enc = Buffer.concat([cipher.update(Buffer.from(plaintext)), cipher.final()]);
    const tag = cipher.getAuthTag();
    return new Uint8Array(Buffer.concat([iv, enc, tag]));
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

export function makeFakeShellDb(): LocalShellDatabase {
  const adapter: SqliteAdapter = {
    execAsync: async () => undefined,
    getFirstAsync: async <T,>() => ({ user_version: 1 }) as T,
    runAsync: async () => ({ changes: 1 }),
    closeAsync: async () => undefined,
  };
  return new LocalShellDatabase(async () => adapter);
}

export interface R1TestRuntimeFixture {
  readonly tmpDir: string;
  readonly fileSystem: InMemoryExpoFileSystem;
  readonly secureStore: InMemorySecureStore;
  readonly keyVault: ExpoSecureStoreKeyVault;
  readonly tokenStore: SecureTokenStore;
  readonly cipher: NodeTestAeadCipher;
  readonly localDb: LocalShellDatabase;
  readonly connectivityMonitor: ControllableConnectivityMonitor;
  readonly authClient: jest.Mocked<AuthProviderClient>;
  readonly apiClient: jest.Mocked<TravelPartnerApiClient>;
  readonly openAccountStorage: (accountId: string) => Promise<OpenedAccountStorage>;
  readonly wipeAccountStorage: (
    accountId: string,
    reason: "LOGOUT" | "REMOTE_SESSION_REVOKED" | "ACCOUNT_SWITCH"
  ) => Promise<void>;
  readonly getOpenCallCount: () => number;
  readonly resetOpenCallCount: () => void;
  readonly seedLocalAccountData: (
    accountId: string,
    seedFn: (store: SyncStore) => Promise<void>
  ) => Promise<void>;
  readonly cleanup: () => Promise<void>;
}

export function createR1TestFixture(options?: {
  readonly initialOffline?: boolean;
  readonly bootstrap?: Partial<BootstrapAccountResponseDto>;
}): R1TestRuntimeFixture {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-r1-ui-"));
  const fileSystem = new InMemoryExpoFileSystem();
  const secureStore = new InMemorySecureStore();
  const cipher = new NodeTestAeadCipher();
  const keyVault = new ExpoSecureStoreKeyVault(secureStore);
  const tokenStore = new SecureTokenStore(secureStore);
  const localDb = makeFakeShellDb();
  const connectivityMonitor = new ControllableConnectivityMonitor(options?.initialOffline ?? false);

  const bootstrapDto = makeDefaultBootstrapResponse(options?.bootstrap);

  const authClient: jest.Mocked<AuthProviderClient> = {
    signUp: jest.fn<
      Promise<SignUpResult>,
      Parameters<AuthProviderClient["signUp"]>
    >(async () => ({
      status: "AUTHENTICATED",
      session: makeFreshAuthTokens(),
    })),
    signInWithPassword: jest.fn<
      Promise<AuthSessionTokens>,
      Parameters<AuthProviderClient["signInWithPassword"]>
    >(async () => makeFreshAuthTokens()),
    refreshSession: jest.fn<
      Promise<AuthSessionTokens>,
      Parameters<AuthProviderClient["refreshSession"]>
    >(async () => makeFreshAuthTokens({ refreshToken: "rt-rotated-2" })),
    recoverPassword: jest.fn<
      Promise<void>,
      Parameters<AuthProviderClient["recoverPassword"]>
    >(async () => undefined),
    updatePassword: jest.fn<
      ReturnType<AuthProviderClient["updatePassword"]>,
      Parameters<AuthProviderClient["updatePassword"]>
    >(async () => ({ id: "sub-r1-user", email: "linh@example.com" })),
    signOut: jest.fn<
      Promise<void>,
      Parameters<AuthProviderClient["signOut"]>
    >(async () => undefined),
  };

  const emptyTripsList: TripListResponseDto = {
    items: [],
    has_more: false,
    next_cursor: null,
  };
  const emptyChanges: SyncChangesResponseDto = {
    protocol_version: 3,
    changes: [],
    next_cursor: ZERO_CURSOR_V3,
    entitlement_events: [],
    next_control_cursor: ZERO_CURSOR,
    has_more: false,
    server_time: "2026-12-04T06:00:00Z",
  };
  const baseSnapshot: Omit<SyncSnapshotResponseDto, "checksum_sha256"> = {
    protocol_version: 3,
    generated_at: "2026-12-04T06:00:00Z",
    snapshot_cursor: ZERO_CURSOR_V3,
    latest_control_cursor: ZERO_CURSOR,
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
  };
  const emptySnapshot: SyncSnapshotResponseDto = {
    ...baseSnapshot,
    checksum_sha256: computeSnapshotChecksumV3(baseSnapshot),
  };

  const apiClient: jest.Mocked<TravelPartnerApiClient> = {
    checkLiveness: jest.fn(async () => ({ status: "alive" as const, requestId: "req-live" })),
    checkReadiness: jest.fn(async () => ({ status: "ready" as const, requestId: "req-ready" })),
    checkBackendStatus: jest.fn(async () => ({
      live: true,
      dataReady: true,
      livenessRequestId: "req-live",
      readinessRequestId: "req-ready",
    })),
    getCurrentPrincipal: jest.fn(async () => ({
      issuer: "http://127.0.0.1:54321/auth/v1",
      subject: "sub-r1-user",
      scopes: ["authenticated"],
    })),
    bootstrapAccount: jest.fn(async () => bootstrapDto),
    checkAccountSessionStatus: jest.fn(async (): Promise<SessionStatusResponseDto> => ({
      session_status: "EXPIRED_NOT_REVOKED",
    })),
    getCurrentAccount: jest.fn(async (): Promise<AccountProfileResponseDto> => ({
      account_id: bootstrapDto.account_id,
      display_name: bootstrapDto.display_name,
      preferred_locale: bootstrapDto.preferred_locale,
      preferred_currency: bootstrapDto.preferred_currency,
      home_timezone: bootstrapDto.home_timezone,
      status: bootstrapDto.status,
      session_epoch: bootstrapDto.session_epoch,
      current_session_id: bootstrapDto.current_session_id,
      version: bootstrapDto.version,
      created_at: bootstrapDto.created_at,
      updated_at: bootstrapDto.updated_at,
    })),
    updateCurrentAccount: jest.fn<
      ReturnType<TravelPartnerApiClient["updateCurrentAccount"]>,
      Parameters<TravelPartnerApiClient["updateCurrentAccount"]>
    >(async (): Promise<AccountProfileResponseDto> => ({
      account_id: bootstrapDto.account_id,
      display_name: bootstrapDto.display_name,
      preferred_locale: bootstrapDto.preferred_locale,
      preferred_currency: bootstrapDto.preferred_currency,
      home_timezone: bootstrapDto.home_timezone,
      status: bootstrapDto.status,
      session_epoch: bootstrapDto.session_epoch,
      current_session_id: bootstrapDto.current_session_id,
      version: bootstrapDto.version + 1,
      created_at: bootstrapDto.created_at,
      updated_at: "2026-12-04T06:00:00Z",
    })),
    listAccountSessions: jest.fn(async (): Promise<AccountSessionListResponseDto> => ({
      sessions: [
        {
          id: "sess-current-1",
          device_id: "dev-1",
          device_label: "Pixel 9 Pro",
          status: "ACTIVE",
          created_at: "2026-12-04T01:00:00Z",
          last_seen_at: "2026-12-04T06:00:00Z",
          revoked_at: null,
          is_current: true,
        },
      ],
    })),
    revokeCurrentAccountSession: jest.fn(async (): Promise<RevokeSessionResponseDto> => ({
      session_id: "sess-current-1",
      status: "REVOKED",
      revoked_at: "2026-12-04T06:05:00Z",
    })),
    revokeAccountSession: jest.fn(async (sessionId: string): Promise<RevokeSessionResponseDto> => ({
      session_id: sessionId,
      status: "REVOKED",
      revoked_at: "2026-12-04T06:05:00Z",
    })),
    revokeAllAccountSessions: jest.fn(async (): Promise<RevokeAllSessionsResponseDto> => ({
      revoked_count: 2,
      session_epoch: bootstrapDto.session_epoch + 1,
      revoked_before_utc: "2026-12-04T06:05:00Z",
    })),
    listTrips: jest.fn(async () => emptyTripsList),
    getTrip: jest.fn(async (tripId: string): Promise<TripResponseDto> =>
      makeTestTripDto({ id: tripId })
    ),
    executeSyncCommand: jest.fn<
      ReturnType<TravelPartnerApiClient["executeSyncCommand"]>,
      Parameters<TravelPartnerApiClient["executeSyncCommand"]>
    >(async (): Promise<SyncCommandResponseDto> => {
      throw new Error("executeSyncCommand mock not configured for this test");
    }),
    pullSyncChanges: jest.fn(async () => emptyChanges),
    getSyncSnapshot: jest.fn(async () => emptySnapshot),
    searchPlaces: jest.fn<
      ReturnType<TravelPartnerApiClient["searchPlaces"]>,
      Parameters<TravelPartnerApiClient["searchPlaces"]>
    >(async () => ({
      items: [],
      provider_status: "OK" as const,
      attribution_text: "© OpenStreetMap contributors",
      cache_hit: false,
      manual_fallback_available: true,
    })),
    reverseGeocodePlace: jest.fn<
      ReturnType<TravelPartnerApiClient["reverseGeocodePlace"]>,
      Parameters<TravelPartnerApiClient["reverseGeocodePlace"]>
    >(async () => ({
      candidate: null,
      duplicate_matches: [],
      provider_status: "OK" as const,
      attribution_text: "© OpenStreetMap contributors",
      cache_hit: false,
      manual_fallback_available: true,
    })),
    estimateTransitDuration: jest.fn<
      ReturnType<TravelPartnerApiClient["estimateTransitDuration"]>,
      Parameters<TravelPartnerApiClient["estimateTransitDuration"]>
    >(async (body) => ({
      estimate: {
        mode: body.mode,
        distance_km: 120,
        duration_minutes: 95,
        source_type: "HAVERSINE_OFFLINE" as const,
        source_ref: "haversine:v1",
        observed_at_utc: "2026-12-04T06:00:00Z",
        expires_at_utc: null,
        attribution_text: "Offline Haversine distance estimate",
        is_fallback: true,
      },
      provider_status: "FALLBACK_HAVERSINE" as const,
      cache_hit: false,
    })),
    previewCandidateRouteStructureChange: jest.fn<
      ReturnType<TravelPartnerApiClient["previewCandidateRouteStructureChange"]>,
      Parameters<TravelPartnerApiClient["previewCandidateRouteStructureChange"]>
    >(async (_tripId, routeId) => ({
      command_type: "CandidateInsertStop",
      route_id: routeId,
      base_route_revision: 1,
      rule_set_version: "route-rules/v1",
      preview_input_hash: "mock-hash-route",
      preview_token: "mock-token-route",
      expires_at_utc: "2026-12-04T07:00:00Z",
      resulting_stop_count: 2,
      resulting_total_days: 5,
      blocking_reasons: [],
      broken_transits_with_data_ids: [],
      reusable_broken_transit_ids: [],
      orphaned_day_trip_ids: [],
      adjacent_merge_pairs: [],
      country_reentry_warnings: [],
      resulting_estimate_status: "COMPLETE" as const,
      can_proceed_with_decisions: true,
    })),
    previewStructureChange: jest.fn<
      ReturnType<TravelPartnerApiClient["previewStructureChange"]>,
      Parameters<TravelPartnerApiClient["previewStructureChange"]>
    >(async (tripId) => ({
      command_type: "InsertTripLeg",
      plan_id: tripId,
      base_plan_revision: 1,
      rule_set_version: "route-rules/v1",
      preview_input_hash: "mock-hash-plan",
      preview_token: "mock-token-plan",
      expires_at_utc: "2026-12-04T07:00:00Z",
      resulting_leg_count: 2,
      resulting_total_days: 5,
      blocking_reasons: [],
      affected_hard_booking_ids: [],
      affected_hard_booking_item_ids: [],
      preserved_hard_booking_ids_on_original_slot: [],
      affected_soft_booking_ids: [],
      broken_transits_with_data_ids: [],
      reusable_broken_transit_ids: [],
      orphaned_day_trip_ids: [],
      adjacent_merge_pairs: [],
      boundaries_changed: [],
      unscheduled_item_ids: [],
      red_conflict_item_ids: [],
      visa_reentry_warnings: [],
      budget_forecast_revision_needed: false,
      can_proceed_with_decisions: true,
    })),
    previewMaterializeTripDates: jest.fn<
      ReturnType<TravelPartnerApiClient["previewMaterializeTripDates"]>,
      Parameters<TravelPartnerApiClient["previewMaterializeTripDates"]>
    >(async (tripId, body) => ({
      plan_id: tripId,
      base_plan_revision: 1,
      rule_set_version: "route-rules/v1",
      trip_start_date: body.trip_start_date,
      trip_end_date: body.trip_start_date,
      tzdb_version: "2025b",
      items: [],
      unresolved_dst_item_ids: [],
      out_of_range_item_ids: [],
      hard_booking_conflict_ids: [],
      can_apply_directly: true,
      preview_hash: "mock-mat-hash",
      preview_input_hash: "mock-mat-input-hash",
      preview_token: "mock-mat-token",
      expires_at_utc: "2026-12-04T07:00:00Z",
    })),
    getTripSchedule: jest.fn<
      ReturnType<TravelPartnerApiClient["getTripSchedule"]>,
      Parameters<TravelPartnerApiClient["getTripSchedule"]>
    >(async (tripId) => ({
      trip_id: tripId,
      scope_id: tripScopeId(tripId),
      plan_id: tripId,
      plan_revision: 1,
      trip_state: "PLANNING",
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: {},
        booking_revisions: {},
        availability_revision: "avail:empty",
        travel_estimates_revision: "travel:empty",
      },
      items: [],
    })),
    getTripBookings: jest.fn<
      ReturnType<TravelPartnerApiClient["getTripBookings"]>,
      Parameters<TravelPartnerApiClient["getTripBookings"]>
    >(async (tripId) => ({
      trip_id: tripId,
      scope_id: tripScopeId(tripId),
      plan_id: tripId,
      plan_revision: 1,
      bookings: [],
      needs_review: [],
    })),
    getTripLodgings: jest.fn<
      ReturnType<TravelPartnerApiClient["getTripLodgings"]>,
      Parameters<TravelPartnerApiClient["getTripLodgings"]>
    >(async (tripId) => ({
      trip_id: tripId,
      scope_id: tripScopeId(tripId),
      plan_id: tripId,
      plan_revision: 1,
      lodgings: [],
    })),
    getTripChecklist: jest.fn<
      ReturnType<TravelPartnerApiClient["getTripChecklist"]>,
      Parameters<TravelPartnerApiClient["getTripChecklist"]>
    >(async (tripId) => ({
      trip_id: tripId,
      scope_id: tripScopeId(tripId),
      items: [],
    })),
    getTripConflicts: jest.fn<
      ReturnType<TravelPartnerApiClient["getTripConflicts"]>,
      Parameters<TravelPartnerApiClient["getTripConflicts"]>
    >(async (tripId) => ({
      trip_id: tripId,
      plan_id: tripId,
      plan_revision: 1,
      rule_set_version: "execution-rules/v1",
      tzdb_version: "2025b",
      ordered_item_ids: [],
      red_errors: [],
      yellow_warnings: [],
      dismissed_warnings: [],
      diagnostics: [],
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: {},
        booking_revisions: {},
        availability_revision: "avail:empty",
        travel_estimates_revision: "travel:empty",
      },
    })),
    getTripToday: jest.fn<
      ReturnType<TravelPartnerApiClient["getTripToday"]>,
      Parameters<TravelPartnerApiClient["getTripToday"]>
    >(async (tripId) => ({
      trip_id: tripId,
      scope_id: tripScopeId(tripId),
      plan_id: tripId,
      stored_trip_state: "PLANNING",
      effective_trip_state: "PLANNING",
      evaluated_at_utc: "2026-12-04T06:00:00Z",
      device_timezone: "UTC",
      tzdb_version: "2025b",
      active_leg: null,
      timezone_dividers: [],
      ordered_items: [],
    })),
    previewRippleShift: jest.fn<
      ReturnType<TravelPartnerApiClient["previewRippleShift"]>,
      Parameters<TravelPartnerApiClient["previewRippleShift"]>
    >(async (tripId) => ({
      trip_id: tripId,
      plan_id: tripId,
      operation: "RIPPLE_SHIFT",
      is_noop: false,
      can_apply: true,
      blocking_reason_codes: [],
      rule_set_version: "execution-rules/v1",
      tzdb_version: "2025b",
      preview_input_hash: "0".repeat(64),
      preview_token: "mock-ripple-token",
      expires_at_utc: "2026-12-04T07:00:00Z",
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: {},
        booking_revisions: {},
        availability_revision: "avail:empty",
        travel_estimates_revision: "travel:empty",
      },
      shifted_items: [],
      proposed_effects: [],
      protected_item_ids: [],
      unresolved_dst_item_ids: [],
      diagnostics: [],
      resulting_conflicts: {
        red_errors: [],
        yellow_warnings: [],
        diagnostics: [],
      },
    })),
    previewDisruptionRecovery: jest.fn<
      ReturnType<TravelPartnerApiClient["previewDisruptionRecovery"]>,
      Parameters<TravelPartnerApiClient["previewDisruptionRecovery"]>
    >(async (tripId) => ({
      trip_id: tripId,
      plan_id: tripId,
      operation: "DISRUPTION_RECOVERY",
      trigger: "WEATHER",
      can_apply: true,
      blocking_reason_codes: [],
      rule_set_version: "execution-rules/v1",
      tzdb_version: "2025b",
      preview_input_hash: "0".repeat(64),
      preview_token: "mock-disruption-token",
      expires_at_utc: "2026-12-04T07:00:00Z",
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: {},
        booking_revisions: {},
        availability_revision: "avail:empty",
        travel_estimates_revision: "travel:empty",
      },
      backup_anchor_item_id: null,
      backup_anchor_source: "NONE",
      backup_rankings: [],
      impacted_item_ids: [],
      prioritized_must_go_item_ids: [],
      proposed_effects: [],
      protected_item_ids: [],
      suggestions: [],
      unresolved_dst_item_ids: [],
      diagnostics: [],
      resulting_conflicts: {
        red_errors: [],
        yellow_warnings: [],
        diagnostics: [],
      },
    })),
    previewTransportSwitch: jest.fn<
      ReturnType<TravelPartnerApiClient["previewTransportSwitch"]>,
      Parameters<TravelPartnerApiClient["previewTransportSwitch"]>
    >(async (tripId) => ({
      trip_id: tripId,
      plan_id: tripId,
      operation: "TRANSPORT_SWITCH",
      from_item_id: "item-1",
      to_item_id: "item-2",
      planned_mode: "TRAIN",
      new_mode: "TAXI",
      trip_currency: "JPY",
      planned_duration_minutes: 30,
      new_duration_minutes: 15,
      duration_delta_minutes: -15,
      planned_cost_trip_minor_str: null,
      new_cost_trip_minor_str: null,
      realtime_quote_trip_minor_str: null,
      cost_delta_vs_planned_minor_str: null,
      cost_delta_vs_realtime_quote_minor_str: null,
      combined_ripple_eligible: false,
      can_apply: true,
      blocking_reason_codes: [],
      rule_set_version: "execution-rules/v1",
      tzdb_version: "2025b",
      preview_input_hash: "0".repeat(64),
      preview_token: "mock-transport-token",
      expires_at_utc: "2026-12-04T07:00:00Z",
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: {},
        booking_revisions: {},
        availability_revision: "avail:empty",
        travel_estimates_revision: "travel:empty",
      },
      requires_hard_booking_detach_confirmation: false,
      shifted_items: [],
      proposed_effects: [],
      unresolved_dst_item_ids: [],
      diagnostics: [],
      resulting_conflicts: {
        red_errors: [],
        yellow_warnings: [],
        diagnostics: [],
      },
    })),
    previewTripCancel: jest.fn<
      ReturnType<TravelPartnerApiClient["previewTripCancel"]>,
      Parameters<TravelPartnerApiClient["previewTripCancel"]>
    >(async (tripId) => ({
      trip_id: tripId,
      trip_version: 1,
      current_status: "PLANNING",
      can_apply: true,
      active_booking_count: 0,
      active_hard_booking_count: 0,
      active_hard_booking_ids: [],
      active_hard_bookings: [],
      active_schedule_item_count: 0,
      confirmed_bookings_total_minor: "0",
      pending_checklist_count: 0,
      requires_hard_booking_acknowledgement: false,
      trip_currency: "JPY",
      warnings: [],
      preview_input_hash: "0".repeat(64),
      preview_token: "mock-cancel-token",
      expires_at_utc: "2026-12-04T07:00:00Z",
      rule_set_version: "lifecycle-rules/v1",
    })),
    previewTripBoundaries: jest.fn<
      ReturnType<TravelPartnerApiClient["previewTripBoundaries"]>,
      Parameters<TravelPartnerApiClient["previewTripBoundaries"]>
    >(async (tripId) => ({
      trip_id: tripId,
      trip_version: 1,
      current_status: "PLANNING",
      can_apply: true,
      blocking_reasons: [],
      lifecycle_effect: "NONE",
      current_boundaries: {
        start_at_utc: null,
        end_at_utc: null,
        start_timezone: null,
        end_timezone: null,
      },
      proposed_boundaries: {
        start_at_utc: null,
        end_at_utc: null,
        start_timezone: null,
        end_timezone: null,
      },
      plan_id: tripId,
      plan_revision: 1,
      protected_hard_booking_ids: [],
      out_of_range_hard_booking_ids: [],
      out_of_range_schedule_item_ids: [],
      affected_materialized_event_ids: [],
      requires_hard_booking_confirmation: false,
      requires_schedule_item_decision: false,
      preview_input_hash: "0".repeat(64),
      preview_token: "mock-boundaries-token",
      expires_at_utc: "2026-12-04T07:00:00Z",
      rule_set_version: "lifecycle-rules/v1",
    })),
  };

  let openCallCount = 0;
  const openAdaptersByAccount = new Map<string, Set<EncryptedSqliteAdapter>>();

  const wrapIdempotentClose = (raw: RealSqliteBridgeAdapter): EncryptedSqliteAdapter => {
    let closePromise: Promise<void> | null = null;
    return {
      execAsync: (sql) => raw.execAsync(sql),
      runAsync: (sql, ...params) => raw.runAsync(sql, ...params),
      getFirstAsync: <T,>(sql: string, ...params: unknown[]) => raw.getFirstAsync<T>(sql, ...params),
      getAllAsync: <T,>(sql: string, ...params: unknown[]) => raw.getAllAsync<T>(sql, ...params),
      withTransactionAsync: <T,>(fn: (tx: EncryptedSqliteAdapter) => Promise<T>) =>
        raw.withTransactionAsync((tx) => fn(tx as unknown as EncryptedSqliteAdapter)),
      integrityCheck: () => raw.integrityCheck(),
      closeAsync: () => {
        if (!closePromise) {
          closePromise = raw.closeAsync().catch(() => undefined);
        }
        return closePromise;
      },
    };
  };

  const dbPathFor = (accountId: string): string => path.join(tmpDir, `${accountId}.sqlite3`);

  const openAccountStorage = async (accountId: string): Promise<OpenedAccountStorage> => {
    openCallCount += 1;
    const vault = new EncryptedAccountVault(fileSystem, accountId, keyVault, cipher);
    await vault.unlock();
    const db = wrapIdempotentClose(await RealSqliteBridgeAdapter.open(dbPathFor(accountId)));
    let bucket = openAdaptersByAccount.get(accountId);
    if (!bucket) {
      bucket = new Set();
      openAdaptersByAccount.set(accountId, bucket);
    }
    bucket.add(db);
    const store = new SyncStore(db);
    await store.initialize();
    return { accountId, vault, db, store };
  };

  const wipeAccountStorage = async (
    accountId: string,
    reason: "LOGOUT" | "REMOTE_SESSION_REVOKED" | "ACCOUNT_SWITCH"
  ): Promise<void> => {
    const vault = new EncryptedAccountVault(fileSystem, accountId, keyVault, cipher);
    await vault.wipeAccount(reason);
    const bucket = openAdaptersByAccount.get(accountId);
    if (bucket) {
      for (const adapter of [...bucket]) {
        await adapter.closeAsync().catch(() => undefined);
      }
      openAdaptersByAccount.delete(accountId);
    }
    const targetFile = dbPathFor(accountId);
    if (fs.existsSync(targetFile)) {
      fs.rmSync(targetFile, { force: true });
    }
  };

  const seedLocalAccountData = async (
    accountId: string,
    seedFn: (store: SyncStore) => Promise<void>
  ): Promise<void> => {
    const db = await RealSqliteBridgeAdapter.open(dbPathFor(accountId));
    try {
      const store = new SyncStore(db);
      await store.initialize();
      await seedFn(store);
    } finally {
      await db.closeAsync().catch(() => undefined);
    }
  };

  const cleanup = async (): Promise<void> => {
    for (const bucket of openAdaptersByAccount.values()) {
      for (const adapter of [...bucket]) {
        await adapter.closeAsync().catch(() => undefined);
      }
    }
    openAdaptersByAccount.clear();
    fs.rmSync(tmpDir, { recursive: true, force: true });
  };

  return {
    tmpDir,
    fileSystem,
    secureStore,
    keyVault,
    tokenStore,
    cipher,
    localDb,
    connectivityMonitor,
    authClient,
    apiClient,
    openAccountStorage,
    wipeAccountStorage,
    getOpenCallCount: () => openCallCount,
    resetOpenCallCount: () => {
      openCallCount = 0;
    },
    seedLocalAccountData,
    cleanup,
  };
}

export interface ActWarningGuard {
  readonly assertNoActWarnings: () => void;
  readonly restore: () => void;
}

/**
 * Intercepts `console.error` during RNTL tests and fails immediately if any React
 * `not wrapped in act(...)` warning is emitted, while forwarding all other errors unchanged.
 */
export function installActWarningGuard(): ActWarningGuard {
  const originalError = console.error;
  const actWarnings: string[] = [];
  const spy = jest.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
    const rendered = args.map((item) => String(item)).join(" ");
    if (rendered.includes("not wrapped in act(")) {
      actWarnings.push(rendered);
      return;
    }
    originalError(...args);
  });

  return {
    assertNoActWarnings: () => {
      expect(actWarnings).toEqual([]);
    },
    restore: () => {
      spy.mockRestore();
    },
  };
}
