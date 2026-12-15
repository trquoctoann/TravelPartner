/**
 * Production commit-safe xid8 sync cursor math, RFC 8785 JCS snapshot checksum (byte-for-byte
 * aligned with FastAPI `compute_snapshot_checksum`), and bounded exponential backoff helpers.
 *
 * Strictly Hermes-safe (zero `node:*` built-in imports).
 */

import type {
  AuthorizedScopeResponseDto,
  TripResponseDto,
  TripTombstoneResponseDto,
} from "../api/errors";
import { sha256HexPure } from "../security/primitives";

export const ZERO_CURSOR = "0:0";
export const ZERO_CURSOR_V2 = "v2:0:0";
export const ZERO_CURSOR_V3 = "v3:0:0";
export const SYNC_CURSOR_RE = /^(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$/;
export const V2_SYNC_CURSOR_RE = /^v2:(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$/;
export const V3_SYNC_CURSOR_RE = /^v3:(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$/;

export interface CanonicalTripAlertSettings {
  readonly backtracking_enabled: boolean;
  readonly continuous_density_enabled: boolean;
  readonly continuous_density_hours: number;
  readonly long_travel_enabled: boolean;
  readonly long_travel_minutes: number;
  readonly missing_meal_enabled: boolean;
  readonly peak_overlap_enabled: boolean;
}

export const DEFAULT_TRIP_ALERT_SETTINGS: CanonicalTripAlertSettings = {
  backtracking_enabled: true,
  continuous_density_enabled: true,
  continuous_density_hours: 6,
  long_travel_enabled: true,
  long_travel_minutes: 90,
  missing_meal_enabled: true,
  peak_overlap_enabled: true,
};

export function canonicalizeTripAlertSettings(raw: unknown): CanonicalTripAlertSettings {
  const base = { ...DEFAULT_TRIP_ALERT_SETTINGS };
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return base;
  }
  const rec = raw as Record<string, unknown>;
  if (typeof rec.backtracking_enabled === "boolean") {
    base.backtracking_enabled = rec.backtracking_enabled;
  }
  if (typeof rec.continuous_density_enabled === "boolean") {
    base.continuous_density_enabled = rec.continuous_density_enabled;
  }
  if (typeof rec.long_travel_enabled === "boolean") {
    base.long_travel_enabled = rec.long_travel_enabled;
  }
  if (typeof rec.missing_meal_enabled === "boolean") {
    base.missing_meal_enabled = rec.missing_meal_enabled;
  }
  if (typeof rec.peak_overlap_enabled === "boolean") {
    base.peak_overlap_enabled = rec.peak_overlap_enabled;
  }
  if (
    typeof rec.long_travel_minutes === "number" &&
    Number.isInteger(rec.long_travel_minutes) &&
    rec.long_travel_minutes >= 15 &&
    rec.long_travel_minutes <= 300
  ) {
    base.long_travel_minutes = rec.long_travel_minutes;
  }
  if (
    typeof rec.continuous_density_hours === "number" &&
    Number.isInteger(rec.continuous_density_hours) &&
    rec.continuous_density_hours >= 2 &&
    rec.continuous_density_hours <= 12
  ) {
    base.continuous_density_hours = rec.continuous_density_hours;
  }
  return base;
}

const MAX_XID8 = (1n << 64n) - 1n;
const MAX_INT64 = (1n << 63n) - 1n;

export const BACKOFF_BASE_MS = 2_000;
export const BACKOFF_MAX_MS = 300_000;
export const BACKOFF_JITTER_RATIO = 0.2;

export class SyncChecksumError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SyncChecksumError";
  }
}

export function tripScopeId(tripId: string): string {
  return `trip:${tripId}`;
}

export function extractTripIdFromScopeId(scopeId: string): string | null {
  if (!scopeId.startsWith("trip:")) {
    return null;
  }
  const tripId = scopeId.slice("trip:".length).trim();
  return tripId.length > 0 ? tripId : null;
}

export function isValidBareCursor(cursor: string): boolean {
  const match = SYNC_CURSOR_RE.exec(cursor.trim());
  if (!match) {
    return false;
  }
  const xid = BigInt(match[1]!);
  const seq = BigInt(match[2]!);
  return xid <= MAX_XID8 && seq <= MAX_INT64;
}

export function isValidV2Cursor(cursor: string): boolean {
  const match = V2_SYNC_CURSOR_RE.exec(cursor.trim());
  if (!match) {
    return false;
  }
  const xid = BigInt(match[1]!);
  const seq = BigInt(match[2]!);
  return xid <= MAX_XID8 && seq <= MAX_INT64;
}

export function isValidV3Cursor(cursor: string): boolean {
  const match = V3_SYNC_CURSOR_RE.exec(cursor.trim());
  if (!match) {
    return false;
  }
  const xid = BigInt(match[1]!);
  const seq = BigInt(match[2]!);
  return xid <= MAX_XID8 && seq <= MAX_INT64;
}

export function isValidCursor(cursor: string): boolean {
  return isValidBareCursor(cursor) || isValidV2Cursor(cursor) || isValidV3Cursor(cursor);
}

export function isValidCursorForProtocol(cursor: string, protocolVersion: number): boolean {
  const cleaned = cursor.trim();
  if (protocolVersion <= 1) {
    return isValidBareCursor(cleaned);
  }
  if (protocolVersion === 2) {
    return isValidV2Cursor(cleaned) || cleaned === ZERO_CURSOR;
  }
  return isValidV3Cursor(cleaned) || cleaned === ZERO_CURSOR || cleaned === ZERO_CURSOR_V2;
}

export function isNonZeroBareV1Cursor(cursor: string): boolean {
  if (!isValidBareCursor(cursor)) {
    return false;
  }
  const [xid, seq] = parseCursorTuple(cursor);
  return xid > 0n || seq > 0n;
}

export function isNonZeroV2Cursor(cursor: string): boolean {
  if (!isValidV2Cursor(cursor)) {
    return false;
  }
  const [xid, seq] = parseCursorTuple(cursor);
  return xid > 0n || seq > 0n;
}

/**
 * Returns true when `cursor` is a non-zero v1 (`<xid>:<seq>`) or non-zero v2 (`v2:<xid>:<seq>`)
 * domain cursor that MUST trigger a verified Sync v3 snapshot resync rather than relabeling or
 * polling `changes?protocol_version=3`.
 */
export function isNonZeroPreV3Cursor(cursor: string): boolean {
  return isNonZeroBareV1Cursor(cursor) || isNonZeroV2Cursor(cursor);
}

export function zeroCursorForProtocol(protocolVersion: number): string {
  if (protocolVersion >= 3) {
    return ZERO_CURSOR_V3;
  }
  return protocolVersion === 2 ? ZERO_CURSOR_V2 : ZERO_CURSOR;
}

export function parseCursorTuple(cursor: string): readonly [bigint, bigint] {
  const cleaned = cursor.trim();
  const match =
    SYNC_CURSOR_RE.exec(cleaned) ??
    V2_SYNC_CURSOR_RE.exec(cleaned) ??
    V3_SYNC_CURSOR_RE.exec(cleaned);
  if (!match) {
    throw new Error(`Invalid sync cursor token: ${cursor}`);
  }
  const xid = BigInt(match[1]!);
  const seq = BigInt(match[2]!);
  if (xid > MAX_XID8 || seq > MAX_INT64) {
    throw new Error(`Sync cursor exceeds integer bounds: ${cursor}`);
  }
  return [xid, seq];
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

/**
 * Deterministic RFC 8785 (JCS) canonical JSON serializer matching Python's `canonicalize_jcs`
 * for objects, arrays, strings, finite integers, booleans, and null.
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

function normalizeTripForChecksum(item: TripResponseDto): Record<string, unknown> {
  return {
    base_currency: item.base_currency,
    created_at: item.created_at,
    currency_registry_version: item.currency_registry_version,
    deleted_at: item.deleted_at ?? null,
    destination_summary: item.destination_summary,
    end_at_utc: item.end_at_utc ?? null,
    end_timezone: item.end_timezone ?? null,
    expected_travelers: item.expected_travelers,
    id: item.id,
    mode: item.mode,
    notes: item.notes,
    scope_id: item.scope_id,
    start_at_utc: item.start_at_utc ?? null,
    start_timezone: item.start_timezone ?? null,
    status: item.status,
    title: item.title,
    updated_at: item.updated_at,
    version: item.version,
  };
}

function normalizeTripForChecksumV3(item: TripResponseDto): Record<string, unknown> {
  return {
    ...normalizeTripForChecksum(item),
    previous_status: item.previous_status ?? null,
    alert_settings: canonicalizeTripAlertSettings(
      item.alert_settings as Readonly<Record<string, unknown>> | null | undefined
    ),
  };
}

function normalizeTombstoneForChecksum(
  tombstone: TripTombstoneResponseDto
): Record<string, unknown> {
  return {
    deleted_at: tombstone.deleted_at,
    id: tombstone.id,
    scope_id: tombstone.scope_id,
    updated_at: tombstone.updated_at,
    version: tombstone.version,
  };
}

/**
 * Computes the exact RFC 8785 JCS SHA-256 digest matching FastAPI's `compute_snapshot_checksum`
 * over canonical 18-field R1.0 Solo Trip DTOs, authorized scopes, and minimal tombstones.
 */
export function computeSnapshotChecksum(snapshot: {
  readonly snapshot_cursor: string;
  readonly authorized_scopes: readonly AuthorizedScopeResponseDto[];
  readonly items: readonly TripResponseDto[];
  readonly tombstones?: readonly TripTombstoneResponseDto[];
}): string {
  const canonical = canonicalizeJson({
    authorized_scopes: snapshot.authorized_scopes.map((scope) => ({
      key_epoch: scope.key_epoch,
      scope_id: scope.scope_id,
      scope_version: scope.scope_version,
    })),
    items: snapshot.items.map(normalizeTripForChecksum),
    snapshot_cursor: snapshot.snapshot_cursor,
    tombstones: (snapshot.tombstones ?? []).map(normalizeTombstoneForChecksum),
  });
  return sha256HexPure(canonical);
}

/**
 * Computes the exact RFC 8785 JCS SHA-256 digest matching FastAPI's `compute_snapshot_checksum_v2`
 * across all R1.1 multi-entity collections (`trips`, `candidate_routes`, `trip_plans`,
 * `trip_budgets`, `places`, `wishlist_items`, and minimal tombstones).
 */
export function computeSnapshotChecksumV2(snapshot: {
  readonly snapshot_cursor: string;
  readonly authorized_scopes: readonly AuthorizedScopeResponseDto[];
  readonly items: readonly TripResponseDto[];
  readonly tombstones?: readonly TripTombstoneResponseDto[];
  readonly candidate_routes?: readonly Record<string, unknown>[] | null;
  readonly candidate_route_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly trip_plans?: readonly Record<string, unknown>[] | null;
  readonly trip_budgets?: readonly Record<string, unknown>[] | null;
  readonly places?: readonly Record<string, unknown>[] | null;
  readonly wishlist_items?: readonly Record<string, unknown>[] | null;
  readonly wishlist_item_tombstones?: readonly TripTombstoneResponseDto[] | null;
}): string {
  const canonical = canonicalizeJson({
    authorized_scopes: snapshot.authorized_scopes.map((scope) => ({
      key_epoch: scope.key_epoch,
      scope_id: scope.scope_id,
      scope_version: scope.scope_version,
    })),
    candidate_route_tombstones: (snapshot.candidate_route_tombstones ?? []).map(
      normalizeTombstoneForChecksum
    ),
    candidate_routes: snapshot.candidate_routes ?? [],
    items: snapshot.items.map(normalizeTripForChecksum),
    places: snapshot.places ?? [],
    protocol_version: 2,
    snapshot_cursor: snapshot.snapshot_cursor,
    tombstones: (snapshot.tombstones ?? []).map(normalizeTombstoneForChecksum),
    trip_budgets: snapshot.trip_budgets ?? [],
    trip_plans: snapshot.trip_plans ?? [],
    wishlist_item_tombstones: (snapshot.wishlist_item_tombstones ?? []).map(
      normalizeTombstoneForChecksum
    ),
    wishlist_items: snapshot.wishlist_items ?? [],
  });
  return sha256HexPure(canonical);
}

/**
 * Computes the exact 20-key RFC 8785 JCS SHA-256 digest matching FastAPI's
 * `compute_snapshot_checksum_v3` across all R1.2 normalized collections & tombstones.
 */
export function computeSnapshotChecksumV3(snapshot: {
  readonly snapshot_cursor: string;
  readonly authorized_scopes: readonly AuthorizedScopeResponseDto[];
  readonly items: readonly TripResponseDto[];
  readonly tombstones?: readonly TripTombstoneResponseDto[];
  readonly candidate_routes?: readonly Record<string, unknown>[] | null;
  readonly candidate_route_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly trip_plans?: readonly Record<string, unknown>[] | null;
  readonly trip_budgets?: readonly Record<string, unknown>[] | null;
  readonly places?: readonly Record<string, unknown>[] | null;
  readonly wishlist_items?: readonly Record<string, unknown>[] | null;
  readonly wishlist_item_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly bookings?: readonly Record<string, unknown>[] | null;
  readonly booking_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly schedule_items?: readonly Record<string, unknown>[] | null;
  readonly schedule_item_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly trip_lodgings?: readonly Record<string, unknown>[] | null;
  readonly trip_lodging_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly checklist_items?: readonly Record<string, unknown>[] | null;
  readonly checklist_item_tombstones?: readonly TripTombstoneResponseDto[] | null;
}): string {
  const canonical = canonicalizeJson({
    authorized_scopes: snapshot.authorized_scopes.map((scope) => ({
      key_epoch: scope.key_epoch,
      scope_id: scope.scope_id,
      scope_version: scope.scope_version,
    })),
    booking_tombstones: (snapshot.booking_tombstones ?? []).map(normalizeTombstoneForChecksum),
    bookings: snapshot.bookings ?? [],
    candidate_route_tombstones: (snapshot.candidate_route_tombstones ?? []).map(
      normalizeTombstoneForChecksum
    ),
    candidate_routes: snapshot.candidate_routes ?? [],
    checklist_item_tombstones: (snapshot.checklist_item_tombstones ?? []).map(
      normalizeTombstoneForChecksum
    ),
    checklist_items: snapshot.checklist_items ?? [],
    items: snapshot.items.map(normalizeTripForChecksumV3),
    places: snapshot.places ?? [],
    protocol_version: 3,
    schedule_item_tombstones: (snapshot.schedule_item_tombstones ?? []).map(
      normalizeTombstoneForChecksum
    ),
    schedule_items: snapshot.schedule_items ?? [],
    snapshot_cursor: snapshot.snapshot_cursor,
    tombstones: (snapshot.tombstones ?? []).map(normalizeTombstoneForChecksum),
    trip_budgets: snapshot.trip_budgets ?? [],
    trip_lodging_tombstones: (snapshot.trip_lodging_tombstones ?? []).map(
      normalizeTombstoneForChecksum
    ),
    trip_lodgings: snapshot.trip_lodgings ?? [],
    trip_plans: snapshot.trip_plans ?? [],
    wishlist_item_tombstones: (snapshot.wishlist_item_tombstones ?? []).map(
      normalizeTombstoneForChecksum
    ),
    wishlist_items: snapshot.wishlist_items ?? [],
  });
  return sha256HexPure(canonical);
}

/**
 * Computes the appropriate RFC 8785 JCS SHA-256 checksum for a v1, v2, or v3 consistent snapshot.
 */
export function computeSnapshotChecksumForSnapshot(snapshot: {
  readonly protocol_version?: number;
  readonly snapshot_cursor: string;
  readonly authorized_scopes: readonly AuthorizedScopeResponseDto[];
  readonly items: readonly TripResponseDto[];
  readonly tombstones?: readonly TripTombstoneResponseDto[];
  readonly candidate_routes?: readonly Record<string, unknown>[] | null;
  readonly candidate_route_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly trip_plans?: readonly Record<string, unknown>[] | null;
  readonly trip_budgets?: readonly Record<string, unknown>[] | null;
  readonly places?: readonly Record<string, unknown>[] | null;
  readonly wishlist_items?: readonly Record<string, unknown>[] | null;
  readonly wishlist_item_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly bookings?: readonly Record<string, unknown>[] | null;
  readonly booking_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly schedule_items?: readonly Record<string, unknown>[] | null;
  readonly schedule_item_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly trip_lodgings?: readonly Record<string, unknown>[] | null;
  readonly trip_lodging_tombstones?: readonly TripTombstoneResponseDto[] | null;
  readonly checklist_items?: readonly Record<string, unknown>[] | null;
  readonly checklist_item_tombstones?: readonly TripTombstoneResponseDto[] | null;
}): string {
  const version = snapshot.protocol_version ?? 1;
  if (version === 3) {
    return computeSnapshotChecksumV3(snapshot);
  }
  if (version === 2) {
    return computeSnapshotChecksumV2(snapshot);
  }
  if (version === 1) {
    return computeSnapshotChecksum(snapshot);
  }
  throw new SyncChecksumError(`Unsupported snapshot protocol_version: ${String(version)}`);
}

/**
 * Bounded exponential backoff with ±20% jitter (`2s, 4s, 8s, 16s, 32s, 64s, 128s`, capped at `300s`)
 * respecting optional `Retry-After` seconds (`>= 1s`).
 */
export function computeBackoffDelayMs(params: {
  readonly consecutiveFailures: number;
  readonly retryAfterSeconds?: number;
  readonly jitterRandom?: number;
}): number {
  const failures = Math.max(0, Math.floor(params.consecutiveFailures));
  const retryAfterFloorMs =
    params.retryAfterSeconds !== undefined && Number.isFinite(params.retryAfterSeconds)
      ? Math.min(Math.max(1, Math.ceil(params.retryAfterSeconds)) * 1_000, BACKOFF_MAX_MS)
      : 0;

  if (failures === 0) {
    return retryAfterFloorMs;
  }

  const exponent = Math.min(failures - 1, 7);
  const baseMs = Math.min(BACKOFF_BASE_MS * Math.pow(2, exponent), BACKOFF_MAX_MS);
  const rawRand = params.jitterRandom ?? Math.random();
  const clampedRand = Math.min(1, Math.max(0, Number.isFinite(rawRand) ? rawRand : 0.5));
  const multiplier = 1 - BACKOFF_JITTER_RATIO + 2 * BACKOFF_JITTER_RATIO * clampedRand;
  const jitteredMs = Math.min(Math.round(baseMs * multiplier), BACKOFF_MAX_MS);
  return Math.max(jitteredMs, retryAfterFloorMs);
}
