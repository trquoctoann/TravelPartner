/**
 * Pure TypeScript, Hermes-safe immutable types, validation, and canonical RFC 8785 JCS
 * serialization for R1.2-B1 execution scheduling (`execution-rules/v1`).
 *
 * Zero React/UI, persistence, network/fetch, or Node (`node:*`, `Buffer`) imports.
 * Reuses pure domain helpers from `../money`, `../route`, and `../time`.
 */

import {
  CURRENCY_REGISTRY_VERSION,
  MoneyDomainErrorTs,
  type RoundingMode,
  convertMoneyTs,
  createFxSnapshotTs,
  createMoneyTs,
  getCurrencySpecTs,
} from "../money";
import {
  type ExactMinorUnits,
  type ScheduleFixity,
  type ScheduleItemStatus,
  computeJcsSha256,
} from "../route";
import {
  type AmbiguousPolicy,
  type NonexistentPolicy,
  TimeDomainErrorTs,
  parseStrictUtcIsoTs,
  validateIanaTimezoneTs,
} from "../time";

export const EXECUTION_RULE_SET_VERSION = "execution-rules/v1";
export const MAX_SCHEDULE_ITEMS_PER_TRIP = 1_000;
export const MIN_LONG_TRAVEL_MINUTES = 15;
export const MAX_LONG_TRAVEL_MINUTES = 300;
export const DEFAULT_LONG_TRAVEL_MINUTES = 60;
export const MIN_CONTINUOUS_DENSITY_HOURS = 2;
export const MAX_CONTINUOUS_DENSITY_HOURS = 12;
export const DEFAULT_CONTINUOUS_DENSITY_HOURS = 5;
export const MAX_RIPPLE_DELTA_MINUTES = 720;
export const LUNCH_WINDOW_START_MINUTE = 11 * 60;
export const LUNCH_WINDOW_END_MINUTE = 14 * 60;
export const DINNER_WINDOW_START_MINUTE = 18 * 60;
export const DINNER_WINDOW_END_MINUTE = 21 * 60;

export type ScheduleItemKind = "SINGLE_PLACE" | "FREE_REST" | "COMPOSITE_TOUR";
export type ExecutionStatus = "PLANNED" | "DONE" | "SKIPPED";
export type ExecutionTimeBasis = "FIXED_INSTANT" | "FIXED_LOCAL" | "RELATIVE_DAY";
export type TransportMode =
  | "WALK"
  | "PUBLIC_TRANSIT"
  | "TAXI"
  | "MOTORBIKE_SELF_DRIVE"
  | "CAR_SELF_DRIVE"
  | "BIKE"
  | "PLANE"
  | "TRAIN"
  | "BUS"
  | "FERRY"
  | "PRIVATE_TRANSFER"
  | "CUSTOM";
export type PlaceAvailabilityStatus =
  | "KNOWN_OPEN"
  | "KNOWN_CLOSED_HOLIDAY"
  | "KNOWN_CLOSED_REGULAR"
  | "UNKNOWN";
export type TravelEstimateSource =
  | "MANUAL_OVERRIDE"
  | "PROVIDER_ESTIMATE"
  | "HAVERSINE_OFFLINE"
  | "UNKNOWN";
export type ExecutionBookingStatus = "ACTIVE" | "NEEDS_REVIEW" | "CANCELLED";
export type ExecutionBookingTargetKind = "LEG" | "TRANSIT" | "BOUNDARY_TRANSIT" | "DAY_TRIP";
export type ConflictSeverity = "RED" | "YELLOW";
export type DisruptionTrigger = "DELAY" | "CANCELLATION" | "PLACE_CLOSED" | "BAD_WEATHER";
export type BackupAnchorSource =
  | "CURRENT_LOCATION"
  | "LAST_COMPLETED_ITEM"
  | "NEXT_SCHEDULED_ITEM"
  | "UNAVAILABLE";
export type ExecutionOperationKind =
  | "RIPPLE_SHIFT"
  | "DISRUPTION_RECOVERY"
  | "TRANSPORT_SWITCH";
export type RippleItemActionKind = "SHORTEN" | "SKIP_TO_BACKUP" | "KEEP_NEEDS_REVIEW";
export type DisruptionItemActionKind =
  | "KEEP"
  | "SHORTEN"
  | "SKIP_TO_BACKUP"
  | "DEFER_TO_DAY"
  | "SWAP_WITH_BACKUP";
export type DomainEffectKind =
  | "BACKUP_RETURN"
  | "NEEDS_REVIEW_FLAG"
  | "DEFER_TO_DAY"
  | "BACKUP_SWAP"
  | "BOOKING_DETACH_INTENT"
  | "SEGMENT_TRANSPORT_UPDATE"
  | "BUDGET_COST_IMPACT";

export const VALID_ITEM_KINDS: ReadonlySet<string> = new Set([
  "SINGLE_PLACE",
  "FREE_REST",
  "COMPOSITE_TOUR",
]);
export const VALID_FIXITIES: ReadonlySet<string> = new Set([
  "FLEXIBLE",
  "PINNED",
  "HARD_BOOKING",
]);
export const VALID_EXECUTION_STATUSES: ReadonlySet<string> = new Set([
  "PLANNED",
  "DONE",
  "SKIPPED",
]);
export const VALID_SCHEDULE_STATUSES: ReadonlySet<string> = new Set([
  "SCHEDULED",
  "UNSCHEDULED",
  "NEEDS_REVIEW",
]);
export const VALID_TIME_BASES: ReadonlySet<string> = new Set([
  "FIXED_INSTANT",
  "FIXED_LOCAL",
  "RELATIVE_DAY",
]);
export const VALID_TRANSPORT_MODES: ReadonlySet<string> = new Set([
  "WALK",
  "PUBLIC_TRANSIT",
  "TAXI",
  "MOTORBIKE_SELF_DRIVE",
  "CAR_SELF_DRIVE",
  "BIKE",
  "PLANE",
  "TRAIN",
  "BUS",
  "FERRY",
  "PRIVATE_TRANSFER",
  "CUSTOM",
]);
export const SELF_DRIVE_MODES: ReadonlySet<string> = new Set([
  "MOTORBIKE_SELF_DRIVE",
  "CAR_SELF_DRIVE",
]);
export const VALID_AVAILABILITY_STATUSES: ReadonlySet<string> = new Set([
  "KNOWN_OPEN",
  "KNOWN_CLOSED_HOLIDAY",
  "KNOWN_CLOSED_REGULAR",
  "UNKNOWN",
]);
export const VALID_TRAVEL_SOURCES: ReadonlySet<string> = new Set([
  "MANUAL_OVERRIDE",
  "PROVIDER_ESTIMATE",
  "HAVERSINE_OFFLINE",
  "UNKNOWN",
]);
export const VALID_BOOKING_STATUSES: ReadonlySet<string> = new Set([
  "ACTIVE",
  "NEEDS_REVIEW",
  "CANCELLED",
]);
export const VALID_BOOKING_TARGET_KINDS: ReadonlySet<string> = new Set([
  "LEG",
  "TRANSIT",
  "BOUNDARY_TRANSIT",
  "DAY_TRIP",
]);
export const VALID_AMBIGUOUS_POLICIES: ReadonlySet<string> = new Set([
  "REJECT",
  "EARLIER",
  "LATER",
]);
export const VALID_NONEXISTENT_POLICIES: ReadonlySet<string> = new Set([
  "REJECT",
  "NEXT_VALID",
  "SHIFT_FORWARD",
]);
export const VALID_DISRUPTION_TRIGGERS: ReadonlySet<string> = new Set([
  "DELAY",
  "CANCELLATION",
  "PLACE_CLOSED",
  "BAD_WEATHER",
]);
export const VALID_RIPPLE_ACTIONS: ReadonlySet<string> = new Set([
  "SHORTEN",
  "SKIP_TO_BACKUP",
  "KEEP_NEEDS_REVIEW",
]);
export const VALID_DISRUPTION_ACTIONS: ReadonlySet<string> = new Set([
  "KEEP",
  "SHORTEN",
  "SKIP_TO_BACKUP",
  "DEFER_TO_DAY",
  "SWAP_WITH_BACKUP",
]);
export const RED_CONFLICT_CODES: ReadonlySet<string> = new Set([
  "PLACE_CLOSED",
  "SCHEDULE_OVERLAP_OR_TRAVEL_GAP",
  "HARD_BOOKING_ENCROACHMENT",
  "DAY_BOUNDARY_OVERFLOW",
]);
export const YELLOW_CONFLICT_CODES: ReadonlySet<string> = new Set([
  "PEAK_HOURS_OVERLAP",
  "LONG_TRAVEL_SEGMENT",
  "ROUTE_BACKTRACKING",
  "CONTINUOUS_DENSE_SCHEDULE",
  "MISSING_MEAL_WINDOW",
  "SELF_DRIVE_VEHICLE_LEFT_BEHIND",
]);

const COORD_DECIMAL_RE = /^(-?)(0|[1-9][0-9]*)(?:\.([0-9]{1,8}))?$/;
const EXACT_INT_STR_RE = /^-?(0|[1-9][0-9]*)$/;
const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_TIME_RE = /^(\d{2}):(\d{2})(?::(\d{2}))?$/;
const EARTH_MEAN_RADIUS_METERS = 6_371_008.8;

export class ExecutionDomainErrorTs extends Error {
  public readonly code: string;
  public readonly details: Readonly<Record<string, unknown>>;

  constructor(code: string, message: string, details: Record<string, unknown> = {}) {
    super(`${code}: ${message}`);
    this.name = "ExecutionDomainErrorTs";
    this.code = code;
    this.details = details;
  }
}

export interface GeoPointDto {
  readonly lat: string;
  readonly lon: string;
}

export interface LocalTimeWindowDto {
  readonly start_minute: number;
  readonly end_minute: number;
}

export interface FxRateSnapshotWireDto {
  readonly snapshot_id: string;
  readonly base_currency: string;
  readonly quote_currency: string;
  readonly rate: string;
  readonly source_type?: "PROVIDER_REFERENCE" | "MANUAL_OVERRIDE" | "CARD_STATEMENT" | "CASH_EXCHANGE";
  readonly source_ref?: string;
  readonly observed_at_utc?: string;
  readonly rounding_mode?: RoundingMode;
  readonly currency_registry_version?: string;
}

export interface SourceRevisionsDto {
  readonly trip_version: number;
  readonly plan_revision: number;
  readonly settings_revision: number;
  readonly item_revisions: Readonly<Record<string, number>>;
  readonly booking_revisions: Readonly<Record<string, number>>;
  readonly availability_revision: string;
  readonly travel_estimates_revision: string;
}

export interface TripWarningSettingsDto {
  readonly long_travel_minutes?: number;
  readonly continuous_density_hours?: number;
  readonly peak_overlap_enabled?: boolean;
  readonly long_travel_enabled?: boolean;
  readonly backtracking_enabled?: boolean;
  readonly continuous_density_enabled?: boolean;
  readonly missing_meal_enabled?: boolean;
}

export interface NormalizedTripWarningSettings {
  readonly long_travel_minutes: number;
  readonly continuous_density_hours: number;
  readonly peak_overlap_enabled: boolean;
  readonly long_travel_enabled: boolean;
  readonly backtracking_enabled: boolean;
  readonly continuous_density_enabled: boolean;
  readonly missing_meal_enabled: boolean;
}

export interface WarningDismissalDto {
  readonly finding_fingerprint: string;
  readonly finding_code: string;
  readonly input_revision_hash: string;
}

export interface PlaceAvailabilityDto {
  readonly place_id: string;
  readonly local_date: string;
  readonly status: PlaceAvailabilityStatus;
  readonly opening_windows?: readonly LocalTimeWindowDto[];
  readonly previous_day_overnight_windows?: readonly LocalTimeWindowDto[];
  readonly peak_windows?: readonly LocalTimeWindowDto[];
  readonly location?: GeoPointDto | null;
  readonly is_meal_venue?: boolean;
  readonly indoor_suitable?: boolean;
}

export interface PlaceOpeningOverrideDto {
  readonly place_id: string;
  readonly local_date: string;
  readonly reason: string;
  readonly is_closed?: boolean;
  readonly windows?: readonly LocalTimeWindowDto[];
}

export interface TravelEstimateDto {
  readonly from_item_id: string;
  readonly to_item_id: string;
  readonly mode: TransportMode;
  readonly duration_minutes?: number | null;
  readonly cost_minor?: ExactMinorUnits | null;
  readonly cost_currency?: string | null;
  readonly fx_snapshot?: FxRateSnapshotWireDto | null;
  readonly source?: TravelEstimateSource;
  readonly backtracking_detected?: boolean | null;
}

export interface BookingSnapshotDto {
  readonly booking_id: string;
  readonly title: string;
  readonly is_hard_booking: boolean;
  readonly target_kind: ExecutionBookingTargetKind;
  readonly target_id: string;
  readonly status?: ExecutionBookingStatus;
  readonly time_basis?: ExecutionTimeBasis;
  readonly iana_timezone: string;
  readonly start_utc?: string | null;
  readonly end_utc?: string | null;
  readonly local_date?: string | null;
  readonly local_time?: string | null;
  readonly check_in_buffer_minutes?: number;
  readonly tzdb_version?: string | null;
  readonly version?: number;
}

export interface LegExecutionContextDto {
  readonly leg_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly iana_timezone: string;
  readonly start_day: number;
  readonly end_day: number;
  readonly default_transport_mode?: TransportMode;
  readonly max_walk_minutes?: number | null;
  readonly prefer_door_to_door?: boolean;
  readonly day_trip_ids?: readonly string[];
}

export interface ExecutionScheduleItemDto {
  readonly item_id: string;
  readonly title: string;
  readonly kind?: ScheduleItemKind;
  readonly fixity: ScheduleFixity;
  readonly execution_status?: ExecutionStatus;
  readonly schedule_status?: ScheduleItemStatus;
  readonly leg_id: string;
  readonly day_index: number;
  readonly time_basis: ExecutionTimeBasis;
  readonly iana_timezone: string;
  readonly duration_minutes: number;
  readonly day_trip_id?: string | null;
  readonly start_utc?: string | null;
  readonly end_utc?: string | null;
  readonly original_local_date?: string | null;
  readonly original_local_time?: string | null;
  readonly local_date?: string | null;
  readonly local_time?: string | null;
  readonly ambiguous_policy?: AmbiguousPolicy;
  readonly nonexistent_policy?: NonexistentPolicy;
  readonly fold?: 0 | 1 | null;
  readonly offset_at_confirmation_seconds?: number | null;
  readonly tzdb_version?: string | null;
  readonly place_id?: string | null;
  readonly child_place_ids?: readonly string[];
  readonly meals_included?: boolean;
  readonly is_meal?: boolean;
  readonly is_must_go?: boolean;
  readonly min_duration_minutes?: number | null;
  readonly booking_id?: string | null;
  readonly check_in_buffer_minutes?: number;
  readonly incoming_transport_mode?: TransportMode | null;
  readonly location?: GeoPointDto | null;
  readonly indoor_suitable?: boolean | null;
  readonly version?: number;
}

export interface BackupCandidateDto {
  readonly place_id: string;
  readonly title: string;
  readonly leg_id: string;
  readonly day_trip_id?: string | null;
  readonly location?: GeoPointDto | null;
  readonly suggested_duration_minutes?: number;
  readonly indoor_suitable?: boolean;
  readonly is_must_go?: boolean;
}

export interface ExecutionScheduleContextDto {
  readonly trip_id: string;
  readonly plan_id: string;
  readonly trip_currency: string;
  readonly source_revisions: SourceRevisionsDto;
  readonly legs: readonly LegExecutionContextDto[];
  readonly items: readonly ExecutionScheduleItemDto[];
  readonly bookings?: readonly BookingSnapshotDto[];
  readonly warning_settings?: TripWarningSettingsDto;
  readonly place_availabilities?: readonly PlaceAvailabilityDto[];
  readonly opening_overrides?: readonly PlaceOpeningOverrideDto[];
  readonly travel_estimates?: readonly TravelEstimateDto[];
  readonly dismissals?: readonly WarningDismissalDto[];
  readonly backup_candidates?: readonly BackupCandidateDto[];
  readonly tzdb_version: string;
  readonly device_timezone?: string;
}

export interface LocalTimeResolutionChoiceDto {
  readonly ambiguous_policy?: AmbiguousPolicy;
  readonly nonexistent_policy?: NonexistentPolicy;
}

export function requireStrictIntTs(value: unknown, code: string, fieldName: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || !Number.isSafeInteger(value)) {
    throw new ExecutionDomainErrorTs(
      code,
      `${fieldName} must be a safe integer (got ${String(value)}).`
    );
  }
  return value;
}

export function requireStrictBoolTs(value: unknown, code: string, fieldName: string): boolean {
  if (typeof value !== "boolean") {
    throw new ExecutionDomainErrorTs(
      code,
      `${fieldName} must be a boolean (got ${typeof value}).`
    );
  }
  return value;
}

export function requireNonEmptyIdTs(value: unknown, fieldName: string): string {
  if (typeof value !== "string" || value.length === 0 || value.trim() !== value) {
    throw new ExecutionDomainErrorTs(
      "INVALID_IDENTIFIER",
      `${fieldName} must be a non-empty trimmed string.`
    );
  }
  return value;
}

export function requireEnumTs<T extends string>(
  value: unknown,
  allowed: ReadonlySet<string>,
  fieldName: string
): T {
  if (typeof value !== "string" || !allowed.has(value)) {
    throw new ExecutionDomainErrorTs("INVALID_ENUM", `Invalid ${fieldName}: ${String(value)}.`, {
      field: fieldName,
    });
  }
  return value as T;
}

export function parseExactMinorBigIntTs(value: unknown, fieldName: string): bigint {
  if (typeof value === "bigint") {
    return value;
  }
  if (typeof value === "string" && EXACT_INT_STR_RE.test(value) && value !== "-0") {
    return BigInt(value);
  }
  if (typeof value === "number" && Number.isSafeInteger(value)) {
    return BigInt(value);
  }
  throw new ExecutionDomainErrorTs(
    "INVALID_MONEY_VALUE",
    `${fieldName} must be a BigInt, safe integer, or canonical integer string.`
  );
}

export function parseIsoDateStrictTs(raw: unknown, fieldName: string): string {
  if (typeof raw !== "string") {
    throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName} must be YYYY-MM-DD.`);
  }
  const m = ISO_DATE_RE.exec(raw);
  if (!m) {
    throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName} must be YYYY-MM-DD.`);
  }
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  const dt = new Date(Date.UTC(year, month - 1, day));
  if (
    dt.getUTCFullYear() !== year ||
    dt.getUTCMonth() + 1 !== month ||
    dt.getUTCDate() !== day
  ) {
    throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName} is invalid date: ${raw}`);
  }
  return raw;
}

export function parseLocalTimeStrictTs(raw: unknown, fieldName: string): {
  readonly hour: number;
  readonly minute: number;
  readonly second: number;
  readonly canonical: string;
} {
  if (typeof raw !== "string") {
    throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName} must be a time string.`);
  }
  const m = ISO_TIME_RE.exec(raw);
  if (!m) {
    throw new ExecutionDomainErrorTs(
      "INVALID_TIME_VALUE",
      `${fieldName} must be HH:MM or HH:MM:SS: ${raw}`
    );
  }
  const hour = Number(m[1]);
  const minute = Number(m[2]);
  const second = Number(m[3] ?? "0");
  if (hour > 23 || minute > 59 || second > 59) {
    throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName} out of range: ${raw}`);
  }
  const canonical = `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}:${String(second).padStart(2, "0")}`;
  return { hour, minute, second, canonical };
}

export function parseUtcStrictTs(raw: unknown, fieldName: string): {
  readonly utc_ms: number;
  readonly utc_iso: string;
} {
  try {
    return parseStrictUtcIsoTs(raw, "INVALID_TIME_VALUE");
  } catch (err) {
    if (err instanceof TimeDomainErrorTs) {
      throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName}: ${err.message}`);
    }
    throw err;
  }
}

export function validateIanaOrThrowTs(raw: unknown, fieldName: string): string {
  try {
    return validateIanaTimezoneTs(raw);
  } catch (err) {
    if (err instanceof TimeDomainErrorTs) {
      throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName}: ${err.message}`);
    }
    throw err;
  }
}

export function validateGeoPointTs(pt: GeoPointDto, fieldName: string): GeoPointDto {
  const checkCoord = (raw: unknown, minV: number, maxV: number, sub: string): string => {
    if (typeof raw !== "string" || !COORD_DECIMAL_RE.test(raw)) {
      throw new ExecutionDomainErrorTs(
        "INVALID_COORDINATES",
        `${fieldName}.${sub} must be a canonical decimal string.`
      );
    }
    const v = Number(raw);
    if (!Number.isFinite(v) || v < minV || v > maxV) {
      throw new ExecutionDomainErrorTs(
        "INVALID_COORDINATES",
        `${fieldName}.${sub} out of bounds [${minV}, ${maxV}].`
      );
    }
    if (raw.startsWith("-") && v === 0) {
      throw new ExecutionDomainErrorTs(
        "INVALID_COORDINATES",
        `${fieldName}.${sub} must not be negative zero.`
      );
    }
    return raw;
  };
  return {
    lat: checkCoord(pt.lat, -90, 90, "lat"),
    lon: checkCoord(pt.lon, -180, 180, "lon"),
  };
}

export function validateWindowTs(w: LocalTimeWindowDto, fieldName: string): LocalTimeWindowDto {
  const s = requireStrictIntTs(w.start_minute, "INVALID_TIME_VALUE", `${fieldName}.start_minute`);
  const e = requireStrictIntTs(w.end_minute, "INVALID_TIME_VALUE", `${fieldName}.end_minute`);
  if (s < 0 || s >= 1440) {
    throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `${fieldName}.start_minute out of 0..1439.`);
  }
  if (e <= s || e > 2880) {
    throw new ExecutionDomainErrorTs(
      "INVALID_TIME_VALUE",
      `${fieldName}.end_minute must satisfy start < end <= 2880.`
    );
  }
  return { start_minute: s, end_minute: e };
}

export function haversineDistanceMetersTs(a: GeoPointDto, b: GeoPointDto): number {
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const lat1 = Number(a.lat);
  const lon1 = Number(a.lon);
  const lat2 = Number(b.lat);
  const lon2 = Number(b.lon);
  const phi1 = toRad(lat1);
  const phi2 = toRad(lat2);
  const dPhi = toRad(lat2 - lat1);
  const dLam = toRad(lon2 - lon1);
  const sinHalfPhi = Math.sin(dPhi / 2);
  const sinHalfLam = Math.sin(dLam / 2);
  const h =
    sinHalfPhi * sinHalfPhi + Math.cos(phi1) * Math.cos(phi2) * sinHalfLam * sinHalfLam;
  const c = 2 * Math.atan2(Math.sqrt(h), Math.sqrt(Math.max(0, 1 - h)));
  return Math.floor(EARTH_MEAN_RADIUS_METERS * c + 0.5);
}

export function convertMinorToTripCurrencyTs(params: {
  readonly amountMinor: bigint;
  readonly currency: string;
  readonly tripCurrency: string;
  readonly fxSnapshot: FxRateSnapshotWireDto | null | undefined;
}): bigint {
  try {
    const money = createMoneyTs(params.amountMinor, params.currency);
    if (params.currency === params.tripCurrency) {
      return money.amountMinor;
    }
    if (!params.fxSnapshot) {
      throw new ExecutionDomainErrorTs(
        "CURRENCY_MISMATCH",
        `FX snapshot required to convert ${params.currency} -> ${params.tripCurrency}.`
      );
    }
    if (
      params.fxSnapshot.base_currency !== params.currency ||
      params.fxSnapshot.quote_currency !== params.tripCurrency
    ) {
      throw new ExecutionDomainErrorTs(
        "CURRENCY_MISMATCH",
        `FX snapshot ${params.fxSnapshot.base_currency}->${params.fxSnapshot.quote_currency} does not match ${params.currency}->${params.tripCurrency}.`
      );
    }
    const snap = createFxSnapshotTs({
      snapshotId: params.fxSnapshot.snapshot_id,
      baseCurrency: params.fxSnapshot.base_currency,
      quoteCurrency: params.fxSnapshot.quote_currency,
      rate: params.fxSnapshot.rate,
      roundingMode: params.fxSnapshot.rounding_mode ?? "ROUND_HALF_EVEN",
      currencyRegistryVersion:
        params.fxSnapshot.currency_registry_version ?? CURRENCY_REGISTRY_VERSION,
    });
    return convertMoneyTs(money, snap).converted.amountMinor;
  } catch (err) {
    if (err instanceof ExecutionDomainErrorTs) {
      throw err;
    }
    if (err instanceof MoneyDomainErrorTs) {
      const code = err.code.includes("CURRENCY") ? "CURRENCY_MISMATCH" : "INVALID_MONEY_VALUE";
      throw new ExecutionDomainErrorTs(code, err.message);
    }
    throw err;
  }
}

export function normalizeWarningSettingsTs(
  raw?: TripWarningSettingsDto
): NormalizedTripWarningSettings {
  const lt = requireStrictIntTs(
    raw?.long_travel_minutes ?? DEFAULT_LONG_TRAVEL_MINUTES,
    "INVALID_WARNING_THRESHOLD",
    "long_travel_minutes"
  );
  if (lt < MIN_LONG_TRAVEL_MINUTES || lt > MAX_LONG_TRAVEL_MINUTES) {
    throw new ExecutionDomainErrorTs(
      "INVALID_WARNING_THRESHOLD",
      `long_travel_minutes must be in 15..300 (got ${lt}).`
    );
  }
  const cd = requireStrictIntTs(
    raw?.continuous_density_hours ?? DEFAULT_CONTINUOUS_DENSITY_HOURS,
    "INVALID_WARNING_THRESHOLD",
    "continuous_density_hours"
  );
  if (cd < MIN_CONTINUOUS_DENSITY_HOURS || cd > MAX_CONTINUOUS_DENSITY_HOURS) {
    throw new ExecutionDomainErrorTs(
      "INVALID_WARNING_THRESHOLD",
      `continuous_density_hours must be in 2..12 (got ${cd}).`
    );
  }
  return {
    long_travel_minutes: lt,
    continuous_density_hours: cd,
    peak_overlap_enabled: requireStrictBoolTs(
      raw?.peak_overlap_enabled ?? true,
      "INVALID_WARNING_THRESHOLD",
      "peak_overlap_enabled"
    ),
    long_travel_enabled: requireStrictBoolTs(
      raw?.long_travel_enabled ?? true,
      "INVALID_WARNING_THRESHOLD",
      "long_travel_enabled"
    ),
    backtracking_enabled: requireStrictBoolTs(
      raw?.backtracking_enabled ?? true,
      "INVALID_WARNING_THRESHOLD",
      "backtracking_enabled"
    ),
    continuous_density_enabled: requireStrictBoolTs(
      raw?.continuous_density_enabled ?? true,
      "INVALID_WARNING_THRESHOLD",
      "continuous_density_enabled"
    ),
    missing_meal_enabled: requireStrictBoolTs(
      raw?.missing_meal_enabled ?? true,
      "INVALID_WARNING_THRESHOLD",
      "missing_meal_enabled"
    ),
  };
}

export function serializeFxSnapshotCanonicalTs(
  snap: FxRateSnapshotWireDto | null | undefined
): Record<string, unknown> | null {
  if (!snap) {
    return null;
  }
  return {
    base_currency: snap.base_currency,
    currency_registry_version: snap.currency_registry_version ?? CURRENCY_REGISTRY_VERSION,
    observed_at_utc: snap.observed_at_utc ?? "2026-12-11T00:00:00Z",
    quote_currency: snap.quote_currency,
    rate: snap.rate,
    rounding_mode: snap.rounding_mode ?? "ROUND_HALF_EVEN",
    snapshot_id: snap.snapshot_id,
    source_ref: snap.source_ref ?? "conformance",
    source_type: snap.source_type ?? "PROVIDER_REFERENCE",
  };
}

export function serializeContextCanonicalTs(
  ctx: ExecutionScheduleContextDto,
  settings: NormalizedTripWarningSettings,
  tzdbVersion: string
): Record<string, unknown> {
  const sortedRecord = (rec: Readonly<Record<string, number>>): Record<string, number> => {
    const out: Record<string, number> = {};
    for (const k of Object.keys(rec).sort()) {
      out[k] = rec[k]!;
    }
    return out;
  };
  const sortWindows = (ws?: readonly LocalTimeWindowDto[]) =>
    [...(ws ?? [])]
      .sort((a, b) => a.start_minute - b.start_minute || a.end_minute - b.end_minute)
      .map((w) => ({ start_minute: w.start_minute, end_minute: w.end_minute }));

  return {
    backup_candidates: [...(ctx.backup_candidates ?? [])]
      .sort((a, b) => (a.place_id < b.place_id ? -1 : a.place_id > b.place_id ? 1 : 0))
      .map((bc) => ({
        day_trip_id: bc.day_trip_id ?? null,
        indoor_suitable: bc.indoor_suitable ?? true,
        is_must_go: bc.is_must_go ?? false,
        leg_id: bc.leg_id,
        location: bc.location ? { lat: bc.location.lat, lon: bc.location.lon } : null,
        place_id: bc.place_id,
        suggested_duration_minutes: bc.suggested_duration_minutes ?? 60,
        title: bc.title,
      })),
    bookings: [...(ctx.bookings ?? [])]
      .sort((a, b) => (a.booking_id < b.booking_id ? -1 : a.booking_id > b.booking_id ? 1 : 0))
      .map((bk) => ({
        booking_id: bk.booking_id,
        check_in_buffer_minutes: bk.check_in_buffer_minutes ?? 0,
        end_utc: bk.end_utc ? parseUtcStrictTs(bk.end_utc, "booking.end_utc").utc_iso : null,
        iana_timezone: bk.iana_timezone,
        is_hard_booking: bk.is_hard_booking,
        local_date: bk.local_date ?? null,
        local_time: bk.local_time
          ? parseLocalTimeStrictTs(bk.local_time, "booking.local_time").canonical
          : null,
        start_utc: bk.start_utc
          ? parseUtcStrictTs(bk.start_utc, "booking.start_utc").utc_iso
          : null,
        status: bk.status ?? "ACTIVE",
        target_id: bk.target_id,
        target_kind: bk.target_kind,
        time_basis: bk.time_basis ?? "FIXED_LOCAL",
        title: bk.title,
        tzdb_version: bk.tzdb_version ?? null,
        version: bk.version ?? 1,
      })),
    dismissals: [...(ctx.dismissals ?? [])]
      .sort(
        (a, b) =>
          cmpStr(a.finding_fingerprint, b.finding_fingerprint) ||
          cmpStr(a.input_revision_hash, b.input_revision_hash) ||
          cmpStr(a.finding_code, b.finding_code)
      )
      .map((d) => ({
        finding_code: d.finding_code,
        finding_fingerprint: d.finding_fingerprint,
        input_revision_hash: d.input_revision_hash,
      })),
    items: [...ctx.items]
      .sort((a, b) => cmpStr(a.item_id, b.item_id))
      .map((it) => ({
        ambiguous_policy: it.ambiguous_policy ?? "REJECT",
        booking_id: it.booking_id ?? null,
        check_in_buffer_minutes: it.check_in_buffer_minutes ?? 0,
        child_place_ids: [...(it.child_place_ids ?? [])].sort(cmpStr),
        day_index: it.day_index,
        day_trip_id: it.day_trip_id ?? null,
        duration_minutes: it.duration_minutes,
        end_utc: it.end_utc ? parseUtcStrictTs(it.end_utc, "item.end_utc").utc_iso : null,
        execution_status: it.execution_status ?? "PLANNED",
        fixity: it.fixity,
        fold: it.fold ?? null,
        iana_timezone: it.iana_timezone,
        incoming_transport_mode: it.incoming_transport_mode ?? null,
        indoor_suitable: it.indoor_suitable ?? null,
        is_meal: it.is_meal ?? false,
        is_must_go: it.is_must_go ?? false,
        item_id: it.item_id,
        kind: it.kind ?? "SINGLE_PLACE",
        leg_id: it.leg_id,
        local_date: it.local_date ?? null,
        local_time: it.local_time
          ? parseLocalTimeStrictTs(it.local_time, "item.local_time").canonical
          : null,
        location: it.location ? { lat: it.location.lat, lon: it.location.lon } : null,
        meals_included: it.meals_included ?? false,
        min_duration_minutes: it.min_duration_minutes ?? null,
        nonexistent_policy: it.nonexistent_policy ?? "REJECT",
        offset_at_confirmation_seconds: it.offset_at_confirmation_seconds ?? null,
        original_local_date: it.original_local_date ?? null,
        original_local_time: it.original_local_time
          ? parseLocalTimeStrictTs(it.original_local_time, "item.original_local_time").canonical
          : null,
        place_id: it.place_id ?? null,
        schedule_status: it.schedule_status ?? "SCHEDULED",
        start_utc: it.start_utc ? parseUtcStrictTs(it.start_utc, "item.start_utc").utc_iso : null,
        time_basis: it.time_basis,
        title: it.title,
        tzdb_version: it.tzdb_version ?? null,
        version: it.version ?? 1,
      })),
    legs: ctx.legs.map((lg) => ({
      city_code: lg.city_code,
      country_code: lg.country_code,
      day_trip_ids: [...(lg.day_trip_ids ?? [])].sort(cmpStr),
      default_transport_mode: lg.default_transport_mode ?? "PUBLIC_TRANSIT",
      end_day: lg.end_day,
      iana_timezone: lg.iana_timezone,
      leg_id: lg.leg_id,
      max_walk_minutes: lg.max_walk_minutes === undefined ? 15 : lg.max_walk_minutes,
      prefer_door_to_door: lg.prefer_door_to_door ?? false,
      start_day: lg.start_day,
    })),
    opening_overrides: [...(ctx.opening_overrides ?? [])]
      .sort(
        (a, b) =>
          cmpStr(a.place_id, b.place_id) ||
          cmpStr(a.local_date, b.local_date) ||
          cmpStr(a.reason, b.reason)
      )
      .map((o) => ({
        is_closed: o.is_closed ?? false,
        local_date: o.local_date,
        place_id: o.place_id,
        reason: o.reason,
        windows: sortWindows(o.windows),
      })),
    place_availabilities: [...(ctx.place_availabilities ?? [])]
      .sort((a, b) => cmpStr(a.place_id, b.place_id) || cmpStr(a.local_date, b.local_date))
      .map((p) => ({
        indoor_suitable: p.indoor_suitable ?? true,
        is_meal_venue: p.is_meal_venue ?? false,
        local_date: p.local_date,
        location: p.location ? { lat: p.location.lat, lon: p.location.lon } : null,
        opening_windows: sortWindows(p.opening_windows),
        peak_windows: sortWindows(p.peak_windows),
        place_id: p.place_id,
        previous_day_overnight_windows: sortWindows(p.previous_day_overnight_windows),
        status: p.status,
      })),
    plan_id: ctx.plan_id,
    source_revisions: {
      availability_revision: ctx.source_revisions.availability_revision,
      booking_revisions: sortedRecord(ctx.source_revisions.booking_revisions),
      item_revisions: sortedRecord(ctx.source_revisions.item_revisions),
      plan_revision: ctx.source_revisions.plan_revision,
      settings_revision: ctx.source_revisions.settings_revision,
      travel_estimates_revision: ctx.source_revisions.travel_estimates_revision,
      trip_version: ctx.source_revisions.trip_version,
    },
    travel_estimates: [...(ctx.travel_estimates ?? [])]
      .sort(
        (a, b) =>
          cmpStr(a.from_item_id, b.from_item_id) ||
          cmpStr(a.to_item_id, b.to_item_id) ||
          cmpStr(a.mode, b.mode)
      )
      .map((te) => ({
        backtracking_detected: te.backtracking_detected ?? null,
        cost_currency: te.cost_currency ?? null,
        cost_minor:
          te.cost_minor !== null && te.cost_minor !== undefined
            ? parseExactMinorBigIntTs(te.cost_minor, "travel_estimate.cost_minor").toString()
            : null,
        duration_minutes: te.duration_minutes ?? null,
        from_item_id: te.from_item_id,
        fx_snapshot: serializeFxSnapshotCanonicalTs(te.fx_snapshot),
        mode: te.mode,
        source: te.source ?? "PROVIDER_ESTIMATE",
        to_item_id: te.to_item_id,
      })),
    trip_currency: ctx.trip_currency,
    trip_id: ctx.trip_id,
    tzdb_version: tzdbVersion,
    warning_settings: {
      backtracking_enabled: settings.backtracking_enabled,
      continuous_density_enabled: settings.continuous_density_enabled,
      continuous_density_hours: settings.continuous_density_hours,
      long_travel_enabled: settings.long_travel_enabled,
      long_travel_minutes: settings.long_travel_minutes,
      missing_meal_enabled: settings.missing_meal_enabled,
      peak_overlap_enabled: settings.peak_overlap_enabled,
    },
  };
}

export function cmpStr(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

export function cmpStrArray(a: readonly string[], b: readonly string[]): number {
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i += 1) {
    const d = cmpStr(a[i]!, b[i]!);
    if (d !== 0) return d;
  }
  return a.length - b.length;
}

export function hashCanonicalPayloadTs(payload: Record<string, unknown>): string {
  return computeJcsSha256(payload);
}

export function validateExecutionContextTs(ctx: ExecutionScheduleContextDto): {
  readonly tzdb_version: string;
  readonly warning_settings: NormalizedTripWarningSettings;
} {
  requireNonEmptyIdTs(ctx.trip_id, "trip_id");
  requireNonEmptyIdTs(ctx.plan_id, "plan_id");
  try {
    getCurrencySpecTs(ctx.trip_currency);
  } catch (err) {
    throw new ExecutionDomainErrorTs(
      "INVALID_MONEY_VALUE",
      err instanceof Error ? err.message : "Invalid trip_currency."
    );
  }
  validateIanaOrThrowTs(ctx.device_timezone ?? "UTC", "device_timezone");

  const rev = ctx.source_revisions;
  for (const [fname, val] of [
    ["trip_version", rev.trip_version],
    ["plan_revision", rev.plan_revision],
    ["settings_revision", rev.settings_revision],
  ] as const) {
    const n = requireStrictIntTs(val, "INVALID_REVISION", fname);
    if (n < 1) {
      throw new ExecutionDomainErrorTs("INVALID_REVISION", `${fname} must be >= 1.`);
    }
  }
  requireNonEmptyIdTs(rev.availability_revision, "availability_revision");
  requireNonEmptyIdTs(rev.travel_estimates_revision, "travel_estimates_revision");
  for (const [k, v] of Object.entries(rev.item_revisions ?? {})) {
    requireNonEmptyIdTs(k, "item_revisions.key");
    if (requireStrictIntTs(v, "INVALID_REVISION", `item_revisions[${k}]`) < 1) {
      throw new ExecutionDomainErrorTs("INVALID_REVISION", "item revision must be >= 1.");
    }
  }
  for (const [k, v] of Object.entries(rev.booking_revisions ?? {})) {
    requireNonEmptyIdTs(k, "booking_revisions.key");
    if (requireStrictIntTs(v, "INVALID_REVISION", `booking_revisions[${k}]`) < 1) {
      throw new ExecutionDomainErrorTs("INVALID_REVISION", "booking revision must be >= 1.");
    }
  }

  const warningSettings = normalizeWarningSettingsTs(ctx.warning_settings);
  if (ctx.items.length > MAX_SCHEDULE_ITEMS_PER_TRIP) {
    throw new ExecutionDomainErrorTs(
      "SCHEDULE_ITEM_LIMIT_EXCEEDED",
      `Schedule item count ${ctx.items.length} exceeds hard cap ${MAX_SCHEDULE_ITEMS_PER_TRIP}.`,
      { count: ctx.items.length, limit: MAX_SCHEDULE_ITEMS_PER_TRIP }
    );
  }

  const legById = new Map<string, LegExecutionContextDto>();
  const dtToLeg = new Map<string, string>();
  for (const leg of ctx.legs) {
    requireNonEmptyIdTs(leg.leg_id, "leg.leg_id");
    requireNonEmptyIdTs(leg.city_code, "leg.city_code");
    requireNonEmptyIdTs(leg.country_code, "leg.country_code");
    validateIanaOrThrowTs(leg.iana_timezone, `leg[${leg.leg_id}].iana_timezone`);
    const sd = requireStrictIntTs(leg.start_day, "INVALID_TIME_VALUE", "leg.start_day");
    const ed = requireStrictIntTs(leg.end_day, "INVALID_TIME_VALUE", "leg.end_day");
    if (sd < 1 || ed < sd || ed > 90) {
      throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `Invalid leg day bounds ${sd}..${ed}.`);
    }
    requireEnumTs(
      leg.default_transport_mode ?? "PUBLIC_TRANSIT",
      VALID_TRANSPORT_MODES,
      "leg.default_transport_mode"
    );
    if (leg.max_walk_minutes !== undefined && leg.max_walk_minutes !== null) {
      const mw = requireStrictIntTs(leg.max_walk_minutes, "INVALID_DURATION", "max_walk_minutes");
      if (mw < 5 || mw > 60) {
        throw new ExecutionDomainErrorTs("INVALID_DURATION", "max_walk_minutes must be 5..60.");
      }
    }
    if (leg.prefer_door_to_door !== undefined) {
      requireStrictBoolTs(leg.prefer_door_to_door, "INVALID_ENUM", "prefer_door_to_door");
    }
    if (legById.has(leg.leg_id)) {
      throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate leg_id: ${leg.leg_id}`);
    }
    legById.set(leg.leg_id, leg);
    for (const dtId of leg.day_trip_ids ?? []) {
      requireNonEmptyIdTs(dtId, "leg.day_trip_ids");
      if (dtToLeg.has(dtId)) {
        throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate day_trip_id: ${dtId}`);
      }
      dtToLeg.set(dtId, leg.leg_id);
    }
  }

  const bookingById = new Map<string, BookingSnapshotDto>();
  for (const bk of ctx.bookings ?? []) {
    requireNonEmptyIdTs(bk.booking_id, "booking.booking_id");
    requireNonEmptyIdTs(bk.title, "booking.title");
    requireStrictBoolTs(bk.is_hard_booking, "INVALID_ENUM", "booking.is_hard_booking");
    requireEnumTs(bk.target_kind, VALID_BOOKING_TARGET_KINDS, "booking.target_kind");
    requireNonEmptyIdTs(bk.target_id, "booking.target_id");
    requireEnumTs(bk.status ?? "ACTIVE", VALID_BOOKING_STATUSES, "booking.status");
    requireEnumTs(bk.time_basis ?? "FIXED_LOCAL", VALID_TIME_BASES, "booking.time_basis");
    validateIanaOrThrowTs(bk.iana_timezone, `booking[${bk.booking_id}].iana_timezone`);
    const buf = requireStrictIntTs(
      bk.check_in_buffer_minutes ?? 0,
      "INVALID_DURATION",
      "booking.check_in_buffer_minutes"
    );
    if (buf < 0) {
      throw new ExecutionDomainErrorTs("INVALID_DURATION", "check_in_buffer_minutes must be >= 0.");
    }
    if (requireStrictIntTs(bk.version ?? 1, "INVALID_REVISION", "booking.version") < 1) {
      throw new ExecutionDomainErrorTs("INVALID_REVISION", "booking.version must be >= 1.");
    }
    if (bk.start_utc !== undefined && bk.start_utc !== null) {
      parseUtcStrictTs(bk.start_utc, "booking.start_utc");
    }
    if (bk.end_utc !== undefined && bk.end_utc !== null) {
      parseUtcStrictTs(bk.end_utc, "booking.end_utc");
    }
    if (bk.local_date !== undefined && bk.local_date !== null) {
      parseIsoDateStrictTs(bk.local_date, "booking.local_date");
    }
    if (bk.local_time !== undefined && bk.local_time !== null) {
      parseLocalTimeStrictTs(bk.local_time, "booking.local_time");
    }
    if (bookingById.has(bk.booking_id)) {
      throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate booking_id: ${bk.booking_id}`);
    }
    if (bk.target_kind === "LEG" && !legById.has(bk.target_id)) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `Booking ${bk.booking_id} targets unknown leg ${bk.target_id}.`
      );
    }
    if (bk.target_kind === "DAY_TRIP" && !dtToLeg.has(bk.target_id)) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `Booking ${bk.booking_id} targets unknown day_trip ${bk.target_id}.`
      );
    }
    bookingById.set(bk.booking_id, bk);
  }

  const itemIds = new Set<string>();
  for (const item of ctx.items) {
    requireNonEmptyIdTs(item.item_id, "item.item_id");
    requireNonEmptyIdTs(item.title, "item.title");
    requireEnumTs(item.kind ?? "SINGLE_PLACE", VALID_ITEM_KINDS, "item.kind");
    requireEnumTs(item.fixity, VALID_FIXITIES, "item.fixity");
    requireEnumTs(item.execution_status ?? "PLANNED", VALID_EXECUTION_STATUSES, "item.execution_status");
    requireEnumTs(item.schedule_status ?? "SCHEDULED", VALID_SCHEDULE_STATUSES, "item.schedule_status");
    requireNonEmptyIdTs(item.leg_id, "item.leg_id");
    const dayIdx = requireStrictIntTs(item.day_index, "INVALID_TIME_VALUE", "item.day_index");
    if (dayIdx < 1 || dayIdx > 90) {
      throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", `day_index out of 1..90: ${dayIdx}`);
    }
    requireEnumTs(item.time_basis, VALID_TIME_BASES, "item.time_basis");
    validateIanaOrThrowTs(item.iana_timezone, `item[${item.item_id}].iana_timezone`);
    const dur = requireStrictIntTs(item.duration_minutes, "INVALID_DURATION", "item.duration_minutes");
    if (dur <= 0) {
      throw new ExecutionDomainErrorTs("INVALID_DURATION", "duration_minutes must be > 0.");
    }
    requireEnumTs(item.ambiguous_policy ?? "REJECT", VALID_AMBIGUOUS_POLICIES, "ambiguous_policy");
    requireEnumTs(
      item.nonexistent_policy ?? "REJECT",
      VALID_NONEXISTENT_POLICIES,
      "nonexistent_policy"
    );
    if (item.fold !== undefined && item.fold !== null && item.fold !== 0 && item.fold !== 1) {
      throw new ExecutionDomainErrorTs("INVALID_TIME_VALUE", "fold must be 0 or 1.");
    }
    const buf = requireStrictIntTs(
      item.check_in_buffer_minutes ?? 0,
      "INVALID_DURATION",
      "check_in_buffer_minutes"
    );
    if (buf < 0) {
      throw new ExecutionDomainErrorTs("INVALID_DURATION", "check_in_buffer_minutes must be >= 0.");
    }
    if (item.min_duration_minutes !== undefined && item.min_duration_minutes !== null) {
      const md = requireStrictIntTs(
        item.min_duration_minutes,
        "INVALID_DURATION",
        "min_duration_minutes"
      );
      if (md <= 0 || md > dur) {
        throw new ExecutionDomainErrorTs(
          "INVALID_DURATION",
          "min_duration_minutes must be in 1..duration_minutes."
        );
      }
    }
    if (item.incoming_transport_mode !== undefined && item.incoming_transport_mode !== null) {
      requireEnumTs(
        item.incoming_transport_mode,
        VALID_TRANSPORT_MODES,
        "incoming_transport_mode"
      );
    }
    if (requireStrictIntTs(item.version ?? 1, "INVALID_REVISION", "item.version") < 1) {
      throw new ExecutionDomainErrorTs("INVALID_REVISION", "item.version must be >= 1.");
    }
    if (item.location) {
      validateGeoPointTs(item.location, `item[${item.item_id}].location`);
    }
    if (item.time_basis === "FIXED_INSTANT") {
      if (!item.start_utc || !item.end_utc) {
        throw new ExecutionDomainErrorTs(
          "INVALID_TIME_VALUE",
          `FIXED_INSTANT item ${item.item_id} requires start_utc and end_utc.`
        );
      }
      const s = parseUtcStrictTs(item.start_utc, "start_utc");
      const e = parseUtcStrictTs(item.end_utc, "end_utc");
      if (e.utc_ms <= s.utc_ms) {
        throw new ExecutionDomainErrorTs(
          "INVALID_DURATION",
          `FIXED_INSTANT item ${item.item_id} end_utc must be after start_utc.`
        );
      }
    } else if (item.time_basis === "FIXED_LOCAL") {
      if (!item.local_date || !item.local_time) {
        throw new ExecutionDomainErrorTs(
          "INVALID_TIME_VALUE",
          `FIXED_LOCAL item ${item.item_id} requires local_date and local_time.`
        );
      }
      parseIsoDateStrictTs(item.local_date, "local_date");
      parseLocalTimeStrictTs(item.local_time, "local_time");
    } else {
      if (
        (item.start_utc !== undefined && item.start_utc !== null) ||
        (item.end_utc !== undefined && item.end_utc !== null)
      ) {
        throw new ExecutionDomainErrorTs(
          "INVALID_TIME_VALUE",
          `RELATIVE_DAY item ${item.item_id} must not carry fabricated UTC instants.`
        );
      }
      if (item.local_time !== undefined && item.local_time !== null) {
        parseLocalTimeStrictTs(item.local_time, "local_time");
      }
    }
    if (itemIds.has(item.item_id)) {
      throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate item_id: ${item.item_id}`);
    }
    itemIds.add(item.item_id);

    const leg = legById.get(item.leg_id);
    if (!leg) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `Item ${item.item_id} references unknown leg ${item.leg_id}.`
      );
    }
    if (dayIdx < leg.start_day || dayIdx > leg.end_day) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `Item ${item.item_id} day_index=${dayIdx} outside leg ${leg.leg_id}.`
      );
    }
    if (item.day_trip_id !== undefined && item.day_trip_id !== null) {
      requireNonEmptyIdTs(item.day_trip_id, "day_trip_id");
      if (dtToLeg.get(item.day_trip_id) !== item.leg_id) {
        throw new ExecutionDomainErrorTs(
          "CROSS_SCOPE_REFERENCE",
          `Item ${item.item_id} day_trip_id=${item.day_trip_id} does not belong to leg ${item.leg_id}.`
        );
      }
    }
    if (item.place_id !== undefined && item.place_id !== null) {
      requireNonEmptyIdTs(item.place_id, "place_id");
    }
    if (item.booking_id !== undefined && item.booking_id !== null) {
      requireNonEmptyIdTs(item.booking_id, "booking_id");
      if (!bookingById.has(item.booking_id)) {
        throw new ExecutionDomainErrorTs(
          "CROSS_SCOPE_REFERENCE",
          `Item ${item.item_id} references unknown booking ${item.booking_id}.`
        );
      }
    }
  }

  const seenAvail = new Set<string>();
  for (const pa of ctx.place_availabilities ?? []) {
    requireNonEmptyIdTs(pa.place_id, "place_availability.place_id");
    parseIsoDateStrictTs(pa.local_date, "place_availability.local_date");
    requireEnumTs(pa.status, VALID_AVAILABILITY_STATUSES, "place_availability.status");
    for (const w of pa.opening_windows ?? []) validateWindowTs(w, "opening_windows");
    for (const w of pa.previous_day_overnight_windows ?? []) {
      validateWindowTs(w, "previous_day_overnight_windows");
    }
    for (const w of pa.peak_windows ?? []) validateWindowTs(w, "peak_windows");
    if (pa.location) validateGeoPointTs(pa.location, "place_availability.location");
    const k = `${pa.place_id}::${pa.local_date}`;
    if (seenAvail.has(k)) {
      throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate PlaceAvailability: ${k}`);
    }
    seenAvail.add(k);
  }

  const seenOv = new Set<string>();
  for (const ov of ctx.opening_overrides ?? []) {
    requireNonEmptyIdTs(ov.place_id, "opening_override.place_id");
    if (ov.local_date !== "*") {
      parseIsoDateStrictTs(ov.local_date, "opening_override.local_date");
    }
    requireNonEmptyIdTs(ov.reason, "opening_override.reason");
    const isClosed = requireStrictBoolTs(
      ov.is_closed ?? false,
      "INVALID_ENUM",
      "opening_override.is_closed"
    );
    const ws = (ov.windows ?? []).map((w) => validateWindowTs(w, "opening_override.windows"));
    if (!isClosed && ws.length === 0) {
      throw new ExecutionDomainErrorTs(
        "INVALID_TIME_VALUE",
        "Open PlaceOpeningOverride must supply at least one window."
      );
    }
    const k = `${ov.place_id}::${ov.local_date}`;
    if (seenOv.has(k)) {
      throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate PlaceOpeningOverride: ${k}`);
    }
    seenOv.add(k);
  }

  const seenEst = new Set<string>();
  for (const te of ctx.travel_estimates ?? []) {
    requireNonEmptyIdTs(te.from_item_id, "travel_estimate.from_item_id");
    requireNonEmptyIdTs(te.to_item_id, "travel_estimate.to_item_id");
    requireEnumTs(te.mode, VALID_TRANSPORT_MODES, "travel_estimate.mode");
    requireEnumTs(te.source ?? "PROVIDER_ESTIMATE", VALID_TRAVEL_SOURCES, "travel_estimate.source");
    if (!itemIds.has(te.from_item_id) || !itemIds.has(te.to_item_id)) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `TravelEstimate (${te.from_item_id}->${te.to_item_id}) references unknown item.`
      );
    }
    if (te.duration_minutes !== undefined && te.duration_minutes !== null) {
      const d = requireStrictIntTs(
        te.duration_minutes,
        "INVALID_DURATION",
        "travel_estimate.duration_minutes"
      );
      if (d < 0) {
        throw new ExecutionDomainErrorTs("INVALID_DURATION", "duration_minutes must be >= 0.");
      }
    }
    if (te.cost_minor !== undefined && te.cost_minor !== null) {
      const c = parseExactMinorBigIntTs(te.cost_minor, "travel_estimate.cost_minor");
      if (c < 0n) {
        throw new ExecutionDomainErrorTs("INVALID_MONEY_VALUE", "cost_minor must be >= 0.");
      }
      if (!te.cost_currency) {
        throw new ExecutionDomainErrorTs(
          "INVALID_MONEY_VALUE",
          "cost_currency required when cost_minor provided."
        );
      }
      try {
        getCurrencySpecTs(te.cost_currency);
      } catch (err) {
        throw new ExecutionDomainErrorTs(
          "INVALID_MONEY_VALUE",
          err instanceof Error ? err.message : "Invalid cost_currency."
        );
      }
    }
    if (te.backtracking_detected !== undefined && te.backtracking_detected !== null) {
      requireStrictBoolTs(
        te.backtracking_detected,
        "INVALID_ENUM",
        "travel_estimate.backtracking_detected"
      );
    }
    const k = `${te.from_item_id}::${te.to_item_id}::${te.mode}`;
    if (seenEst.has(k)) {
      throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate TravelEstimate: ${k}`);
    }
    seenEst.add(k);
  }

  for (const d of ctx.dismissals ?? []) {
    requireNonEmptyIdTs(d.finding_fingerprint, "dismissal.finding_fingerprint");
    requireNonEmptyIdTs(d.finding_code, "dismissal.finding_code");
    requireNonEmptyIdTs(d.input_revision_hash, "dismissal.input_revision_hash");
  }

  const seenBackups = new Set<string>();
  for (const bc of ctx.backup_candidates ?? []) {
    requireNonEmptyIdTs(bc.place_id, "backup.place_id");
    requireNonEmptyIdTs(bc.title, "backup.title");
    requireNonEmptyIdTs(bc.leg_id, "backup.leg_id");
    if (bc.location) validateGeoPointTs(bc.location, `backup[${bc.place_id}].location`);
    const dur = requireStrictIntTs(
      bc.suggested_duration_minutes ?? 60,
      "INVALID_DURATION",
      "backup.suggested_duration_minutes"
    );
    if (dur <= 0) {
      throw new ExecutionDomainErrorTs("INVALID_DURATION", "suggested_duration_minutes must be > 0.");
    }
    if (seenBackups.has(bc.place_id)) {
      throw new ExecutionDomainErrorTs("DUPLICATE_ID", `Duplicate BackupCandidate: ${bc.place_id}`);
    }
    seenBackups.add(bc.place_id);
    if (!legById.has(bc.leg_id)) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `BackupCandidate ${bc.place_id} references unknown leg ${bc.leg_id}.`
      );
    }
    if (bc.day_trip_id !== undefined && bc.day_trip_id !== null) {
      requireNonEmptyIdTs(bc.day_trip_id, "backup.day_trip_id");
      if (dtToLeg.get(bc.day_trip_id) !== bc.leg_id) {
        throw new ExecutionDomainErrorTs(
          "CROSS_SCOPE_REFERENCE",
          `BackupCandidate ${bc.place_id} day_trip_id=${bc.day_trip_id} does not belong to leg ${bc.leg_id}.`
        );
      }
    }
  }

  const tzdbVersion = requireNonEmptyIdTs(ctx.tzdb_version, "tzdb_version");
  return { tzdb_version: tzdbVersion, warning_settings: warningSettings };
}
