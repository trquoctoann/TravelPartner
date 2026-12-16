/**
 * Pure Hermes-safe local-first execution & trip lifecycle adapters (`R1.2-B4` Stage D).
 *
 * Zero React/UI, network/fetch, or Node (`node:*`, `Buffer`) imports.
 * Mirrors backend `execution_adapter.py`, `r1_2_b2_handlers.py`, `r1_2_b3_handlers.py`, and
 * `trips/domain/lifecycle.py` for:
 * - Authoritative `ExecutionScheduleContext` & `SourceRevisions` reconstruction
 * - Live Red-conflict & Day-Trip return-window guards on ordinary schedule writes (`BR-04.9`, `BR-04.17`)
 * - Surviving-visit wishlist reconciliation (`B2 F4`), deterministic `segtr:` transport budget updates
 *   (`B2 F2`), and confirmation-ref redaction (`NFR-32`)
 * - Byte-identical `preview_input_hash` generation for `trip.cancel` and `trip.update_boundaries`
 * - All 24 R1.2 Sync v3 commands queued atomically with durable `local_execution_preimages` (`B4-TXN-01`)
 */

import {
  convertMoneyTs,
  createFxSnapshotTs,
  createMoneyTs,
  evaluateThreeViewBudgetTs,
  formatMoneyDecimalTs,
  MoneyDomainErrorTs,
  type RoundingMode,
} from "../../domain/money";
import { computeJcsSha256 } from "../../domain/route";
import {
  applyDisruptionRecoveryTs,
  applyRippleShiftTs,
  applyTransportSwitchTs,
  type BackupCandidateDto,
  type BookingSnapshotDto,
  type DisruptionRecoveryPreviewDto,
  type DisruptionRecoveryRequestDto,
  evaluateScheduleConflictsTs,
  EXECUTION_RULE_SET_VERSION,
  ExecutionDomainErrorTs,
  type ExecutionScheduleContextDto,
  type ExecutionScheduleItemDto,
  type GeoPointDto,
  type LegExecutionContextDto,
  type LocalTimeWindowDto,
  MAX_CONTINUOUS_DENSITY_HOURS,
  MAX_LONG_TRAVEL_MINUTES,
  MAX_SCHEDULE_ITEMS_PER_TRIP,
  MIN_CONTINUOUS_DENSITY_HOURS,
  MIN_LONG_TRAVEL_MINUTES,
  type PlaceAvailabilityDto,
  type PlaceOpeningOverrideDto,
  previewDisruptionRecoveryTs,
  previewRippleShiftTs,
  previewTransportSwitchTs,
  resolveExecutionItemTs,
  type RippleShiftPreviewDto,
  type RippleShiftRequestDto,
  type ScheduleConflictEvaluationDto,
  type SourceRevisionsDto,
  type TransportMode,
  type TransportSwitchPreviewDto,
  type TransportSwitchRequestDto,
  type TravelEstimateDto,
  VALID_TRANSPORT_MODES,
  type WarningDismissalDto,
} from "../../domain/schedule";
import {
  formatUtcIsoTs,
  offsetSecondsAtUtcTs,
  parseStrictUtcIsoTs,
  probeLocalTimeTs,
  resolveLocalTimeTs,
  TimeDomainErrorTs,
  utcMsToLocalWallPartsTs,
  validateIanaTimezoneTs,
} from "../../domain/time";
import type { EncryptedSqliteAdapter } from "../database/sqlite";
import { sha256HexPure, uuidV5Pure } from "../security/primitives";
import {
  canonicalizeJson,
  canonicalizeTripAlertSettings,
  type CanonicalTripAlertSettings,
  DEFAULT_TRIP_ALERT_SETTINGS,
  tripScopeId,
} from "./cursor";
import {
  type ExecutionOptimisticEffects,
  type ExecutionPreimageRecord,
  type PendingOperationRecord,
  type SyncStore,
  type VisibleEntityOverlay,
  type VisibleTripView,
} from "./syncStore";

export const LIFECYCLE_RULE_SET_VERSION = "lifecycle-rules/v1";
export const EXECUTION_BACKFILL_UUID_NAMESPACE = "6b8b4567-327b-5c9e-a731-1f8e2c9a4b01";
export const EARLY_ACTIVATION_WINDOW_HOURS = 24;
export const TRASH_RECOVERY_WINDOW_DAYS = 30;
export const EARLY_ARRIVAL_TOLERANCE_HOURS = 24;

const WEEKDAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
const WEEKLY_RANGE_RE = /^\s*([0-2][0-9]):([0-5][0-9])\s*-\s*([0-2][0-9]):([0-5][0-9])\s*$/;
const MEAL_VENUE_CATEGORIES = new Set([
  "restaurant",
  "cafe",
  "food",
  "dining",
  "bakery",
  "bar",
]);
const VALID_TIME_BASES = new Set(["FIXED_INSTANT", "FIXED_LOCAL", "RELATIVE_DAY"]);
const VALID_AMBIGUOUS_POLICIES = new Set(["REJECT", "EARLIER", "LATER"]);
const VALID_NONEXISTENT_POLICIES = new Set(["REJECT", "NEXT_VALID", "SHIFT_FORWARD"]);
const UNKNOWN_RELATIVE_ONLY_TZDB_SENTINEL = "tzdb-relative-only-local";

/**
 * Deterministic RFC 4122 UUIDv5 matching backend `records.py:deterministic_schedule_item_uuid`.
 */
export function deterministicScheduleItemUuid(planId: string, itemKey: string): string {
  return uuidV5Pure(EXECUTION_BACKFILL_UUID_NAMESPACE, `schedule_item:${planId}:${itemKey}`);
}

function assertTripNotDeleted(trip: VisibleTripView): void {
  if (trip.deletedAt !== null && trip.deletedAt !== undefined) {
    throw new ExecutionAdapterError("TRIP_DELETED", "Owning trip has been deleted.");
  }
}

/**
 * Enforces backend `_lock_trip_and_plan` (`r1_2_b2_handlers.py:281-298`): execution, schedule,
 * booking, needs-review, and lodging mutations & previews require a non-deleted `PLANNING` or
 * `ACTIVE` trip (`B4-F5`).
 */
function assertTripPlanningOrActive(trip: VisibleTripView): void {
  assertTripNotDeleted(trip);
  if (trip.status !== "PLANNING" && trip.status !== "ACTIVE") {
    throw new ExecutionAdapterError(
      "TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE",
      `Execution command requires a trip in PLANNING or ACTIVE state (current: '${trip.status}').`
    );
  }
}

/**
 * Enforces backend `r1_2_b3_handlers.py:1617`: warning settings updates require a non-deleted
 * `EXPLORING`, `PLANNING`, or `ACTIVE` trip (`B4-F5`).
 */
function assertTripSettingsMutable(trip: VisibleTripView): void {
  assertTripNotDeleted(trip);
  if (trip.status !== "EXPLORING" && trip.status !== "PLANNING" && trip.status !== "ACTIVE") {
    throw new ExecutionAdapterError(
      "INVALID_STATE_TRANSITION",
      `Cannot update warning settings for a trip in '${trip.status}' status.`
    );
  }
}

function normalizeCityKey(raw: string): string {
  return raw.trim().toLowerCase().replace(/\s+/g, " ");
}

function formatCoordCanonical(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  const num =
    typeof value === "number"
      ? value
      : typeof value === "string" && value.trim().length > 0
        ? Number(value.trim())
        : Number.NaN;
  if (!Number.isFinite(num)) {
    return null;
  }
  const formatted = num.toFixed(7).replace(/0+$/, "").replace(/\.$/, "");
  if (formatted === "" || formatted === "-0") {
    return "0";
  }
  return formatted;
}

function extractPlaceGeoPoint(placeWire: Readonly<Record<string, unknown>> | undefined): GeoPointDto | null {
  if (!placeWire) {
    return null;
  }
  const lat = formatCoordCanonical(placeWire.latitude);
  const lon = formatCoordCanonical(placeWire.longitude);
  if (lat === null || lon === null) {
    return null;
  }
  return { lat, lon };
}

function parseDismissalEntry(raw: unknown): WarningDismissalDto | null {
  if (typeof raw === "string") {
    const parts = raw.split("|");
    if (parts.length !== 3) {
      return null;
    }
    const fp = parts[0]!.trim();
    const code = parts[1]!.trim();
    const hash = parts[2]!.trim();
    if (!fp || !code || !hash) {
      return null;
    }
    return {
      finding_fingerprint: fp,
      finding_code: code,
      input_revision_hash: hash,
    };
  }
  if (raw && typeof raw === "object") {
    const rec = raw as Record<string, unknown>;
    if (
      typeof rec.finding_fingerprint === "string" &&
      rec.finding_fingerprint.trim().length > 0 &&
      typeof rec.finding_code === "string" &&
      rec.finding_code.trim().length > 0 &&
      typeof rec.input_revision_hash === "string" &&
      rec.input_revision_hash.trim().length > 0
    ) {
      return {
        finding_fingerprint: rec.finding_fingerprint.trim(),
        finding_code: rec.finding_code.trim(),
        input_revision_hash: rec.input_revision_hash.trim(),
      };
    }
  }
  return null;
}

function parseWeeklyHoursRange(
  rawVal: string
): { readonly status: PlaceAvailabilityDto["status"]; readonly windows: LocalTimeWindowDto[] } {
  const cleaned = rawVal.trim().toLowerCase();
  if (cleaned === "closed" || cleaned === "off") {
    return { status: "KNOWN_CLOSED_REGULAR", windows: [] };
  }
  if (cleaned === "24h" || cleaned === "24/7" || cleaned === "00:00-24:00") {
    return { status: "KNOWN_OPEN", windows: [{ start_minute: 0, end_minute: 1440 }] };
  }
  const windows: LocalTimeWindowDto[] = [];
  for (const segment of rawVal.split(",")) {
    const match = WEEKLY_RANGE_RE.exec(segment);
    if (!match) {
      return { status: "UNKNOWN", windows: [] };
    }
    const sh = Number.parseInt(match[1]!, 10);
    const sm = Number.parseInt(match[2]!, 10);
    const eh = Number.parseInt(match[3]!, 10);
    const em = Number.parseInt(match[4]!, 10);
    const startMin = sh * 60 + sm;
    let endMin = eh * 60 + em;
    if (startMin >= 1440 || endMin > 1440) {
      return { status: "UNKNOWN", windows: [] };
    }
    if (endMin <= startMin) {
      endMin += 1440;
    }
    windows.push({ start_minute: startMin, end_minute: endMin });
  }
  if (windows.length === 0) {
    return { status: "UNKNOWN", windows: [] };
  }
  windows.sort((a, b) =>
    a.start_minute !== b.start_minute ? a.start_minute - b.start_minute : a.end_minute - b.end_minute
  );
  return { status: "KNOWN_OPEN", windows };
}

function weekdayIndexFromIsoDate(localDateStr: string): number | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(localDateStr.trim());
  if (!match) {
    return null;
  }
  const dt = new Date(
    Date.UTC(
      Number.parseInt(match[1]!, 10),
      Number.parseInt(match[2]!, 10) - 1,
      Number.parseInt(match[3]!, 10)
    )
  );
  // JS getUTCDay(): 0=Sun..6=Sat -> Python weekday(): 0=Mon..6=Sun
  return (dt.getUTCDay() + 6) % 7;
}

/**
 * Exact TypeScript mirror of `execution_adapter.py:_extract_place_availability` (`B4-F1`).
 */
function extractPlaceAvailabilityLocal(
  placeId: string,
  placeWire: Readonly<Record<string, unknown>>,
  localDateStr: string
): PlaceAvailabilityDto | null {
  const oh =
    placeWire.opening_hours && typeof placeWire.opening_hours === "object"
      ? (placeWire.opening_hours as Record<string, unknown>)
      : null;
  if (!oh) {
    return null;
  }
  const loc = extractPlaceGeoPoint(placeWire);
  const category = typeof placeWire.category === "string" ? placeWire.category.toLowerCase() : "";
  const isMealVenue = MEAL_VENUE_CATEGORIES.has(category);

  const peakWindows: LocalTimeWindowDto[] = [];
  if (placeWire.peak_hours && typeof placeWire.peak_hours === "object") {
    const rawPw = (placeWire.peak_hours as Record<string, unknown>).windows;
    if (Array.isArray(rawPw)) {
      for (const item of rawPw) {
        if (item && typeof item === "object") {
          const r = item as Record<string, unknown>;
          if (
            typeof r.start_minute === "number" &&
            Number.isInteger(r.start_minute) &&
            typeof r.end_minute === "number" &&
            Number.isInteger(r.end_minute) &&
            r.start_minute >= 0 &&
            r.start_minute < 1440 &&
            r.end_minute > r.start_minute &&
            r.end_minute <= 2880
          ) {
            peakWindows.push({ start_minute: r.start_minute, end_minute: r.end_minute });
          }
        }
      }
      peakWindows.sort((a, b) =>
        a.start_minute !== b.start_minute
          ? a.start_minute - b.start_minute
          : a.end_minute - b.end_minute
      );
    }
  }

  if (oh.is_24_7 === true) {
    return {
      place_id: placeId,
      local_date: localDateStr,
      status: "KNOWN_OPEN",
      opening_windows: [{ start_minute: 0, end_minute: 1440 }],
      previous_day_overnight_windows: [],
      peak_windows: peakWindows,
      location: loc,
      is_meal_venue: isMealVenue,
      indoor_suitable: true,
    };
  }

  const weekly =
    oh.weekly && typeof oh.weekly === "object" ? (oh.weekly as Record<string, unknown>) : null;
  if (weekly) {
    const wdIdx = weekdayIndexFromIsoDate(localDateStr);
    if (wdIdx !== null) {
      const dayKey = WEEKDAY_NAMES[wdIdx]!;
      const dayVal = weekly[dayKey];
      if (typeof dayVal === "string") {
        const { status, windows } = parseWeeklyHoursRange(dayVal);
        let prevOvernight: LocalTimeWindowDto[] = [];
        const prevKey = WEEKDAY_NAMES[(wdIdx + 6) % 7]!;
        const prevVal = weekly[prevKey];
        if (typeof prevVal === "string") {
          const prevParsed = parseWeeklyHoursRange(prevVal);
          if (prevParsed.status === "KNOWN_OPEN") {
            prevOvernight = prevParsed.windows.filter((w) => w.end_minute > 1440);
          }
        }
        if (status !== "UNKNOWN") {
          return {
            place_id: placeId,
            local_date: localDateStr,
            status,
            opening_windows: windows,
            previous_day_overnight_windows: prevOvernight,
            peak_windows: peakWindows,
            location: loc,
            is_meal_venue: isMealVenue,
            indoor_suitable: true,
          };
        }
      }
    }
  }
  return null;
}

/**
 * Exact TypeScript mirror of `execution_adapter.py:_extract_wishlist_opening_overrides` (`B4-F1`).
 */
function extractWishlistOpeningOverridesLocal(
  wishlistItems: readonly VisibleEntityOverlay[]
): PlaceOpeningOverrideDto[] {
  const overrides: PlaceOpeningOverrideDto[] = [];
  for (const wl of wishlistItems) {
    if (wl.data.deleted_at !== null && wl.data.deleted_at !== undefined) {
      continue;
    }
    const ovRaw = wl.data.opening_hours_override;
    if (!ovRaw || typeof ovRaw !== "object" || Array.isArray(ovRaw)) {
      continue;
    }
    const ov = ovRaw as Record<string, unknown>;
    if (!Object.prototype.hasOwnProperty.call(ov, "is_closed") && !Object.prototype.hasOwnProperty.call(ov, "windows")) {
      continue;
    }
    const placeId = typeof wl.data.place_id === "string" ? wl.data.place_id.trim() : "";
    if (!placeId) {
      continue;
    }
    const reasonRaw = ov.reason ?? ov.note ?? "trip_wishlist_override";
    const reason = String(reasonRaw ?? "").trim() || "trip_wishlist_override";
    const isClosed = Boolean(ov.is_closed ?? false);
    const localDateStr = String(ov.local_date ?? "*").trim() || "*";
    if (localDateStr !== "*" && !/^\d{4}-\d{2}-\d{2}$/.test(localDateStr)) {
      continue;
    }
    const windows: LocalTimeWindowDto[] = [];
    if (Array.isArray(ov.windows)) {
      for (const w of ov.windows) {
        if (w && typeof w === "object") {
          const rec = w as Record<string, unknown>;
          if (
            typeof rec.start_minute === "number" &&
            Number.isInteger(rec.start_minute) &&
            typeof rec.end_minute === "number" &&
            Number.isInteger(rec.end_minute) &&
            rec.start_minute >= 0 &&
            rec.start_minute < 1440 &&
            rec.end_minute > rec.start_minute &&
            rec.end_minute <= 2880
          ) {
            windows.push({ start_minute: rec.start_minute, end_minute: rec.end_minute });
          }
        }
      }
      windows.sort((a, b) =>
        a.start_minute !== b.start_minute
          ? a.start_minute - b.start_minute
          : a.end_minute - b.end_minute
      );
    }
    if (!isClosed && windows.length === 0) {
      continue;
    }
    overrides.push({
      place_id: placeId,
      local_date: localDateStr,
      reason,
      is_closed: isClosed,
      windows,
    });
  }
  return overrides;
}

function canonicalizePlaceAvailabilityForHash(pa: PlaceAvailabilityDto): Record<string, unknown> {
  const sortWins = (ws: readonly LocalTimeWindowDto[] | undefined) =>
    [...(ws ?? [])]
      .sort((a, b) =>
        a.start_minute !== b.start_minute
          ? a.start_minute - b.start_minute
          : a.end_minute - b.end_minute
      )
      .map((w) => ({ end_minute: w.end_minute, start_minute: w.start_minute }));
  return {
    indoor_suitable: pa.indoor_suitable ?? true,
    is_meal_venue: pa.is_meal_venue ?? false,
    local_date: pa.local_date,
    location: pa.location ? { lat: pa.location.lat, lon: pa.location.lon } : null,
    opening_windows: sortWins(pa.opening_windows),
    peak_windows: sortWins(pa.peak_windows),
    place_id: pa.place_id,
    previous_day_overnight_windows: sortWins(pa.previous_day_overnight_windows),
    status: pa.status,
  };
}

function canonicalizeOpeningOverrideForHash(ov: PlaceOpeningOverrideDto): Record<string, unknown> {
  const windows = [...(ov.windows ?? [])]
    .sort((a, b) =>
      a.start_minute !== b.start_minute
        ? a.start_minute - b.start_minute
        : a.end_minute - b.end_minute
    )
    .map((w) => ({ end_minute: w.end_minute, start_minute: w.start_minute }));
  return {
    is_closed: ov.is_closed ?? false,
    local_date: ov.local_date,
    place_id: ov.place_id,
    reason: ov.reason,
    windows,
  };
}

function canonicalizeTravelEstimateForHash(te: TravelEstimateDto): Record<string, unknown> {
  const fx = te.fx_snapshot
    ? {
        base_currency: te.fx_snapshot.base_currency,
        currency_registry_version: te.fx_snapshot.currency_registry_version,
        quote_currency: te.fx_snapshot.quote_currency,
        rate: te.fx_snapshot.rate,
        rounding_mode: te.fx_snapshot.rounding_mode,
        snapshot_id: te.fx_snapshot.snapshot_id,
      }
    : null;
  return {
    backtracking_detected: te.backtracking_detected ?? null,
    cost_currency: te.cost_currency ?? null,
    cost_minor: te.cost_minor !== undefined && te.cost_minor !== null ? String(te.cost_minor) : null,
    duration_minutes: te.duration_minutes ?? null,
    from_item_id: te.from_item_id,
    fx_snapshot: fx,
    mode: te.mode,
    source: te.source ?? "PROVIDER_ESTIMATE",
    to_item_id: te.to_item_id,
  };
}

/**
 * Resolves the validated current server execution-engine `tzdb_version` strictly from explicit
 * caller input or persisted `sync_meta.server_tzdb_version`.
 *
 * Immutable historical per-record confirmation provenance tags on `schedule_items`, `bookings`, or
 * `trip_plan.materialized_events` are NEVER treated as the current execution-engine basis (`B4-F1`).
 * Fails closed (`SERVER_TZDB_BASIS_UNAVAILABLE`) for hash-bound execution previews/applies whenever
 * a validated current server engine basis has not been established.
 */
export function resolveAuthoritativeTzdbVersion(params: {
  readonly explicitTzdbVersion?: string | null;
  readonly scheduleItems: readonly VisibleEntityOverlay[];
  readonly bookings: readonly VisibleEntityOverlay[];
  readonly planWire?: Readonly<Record<string, unknown>> | null;
  readonly persistedServerTzdbVersion?: string | null;
  readonly allowUnknownForConflictCheckOnly?: boolean;
}): string {
  const explicit = params.explicitTzdbVersion?.trim();
  if (explicit) {
    return explicit;
  }
  const persisted = params.persistedServerTzdbVersion?.trim();
  if (persisted) {
    return persisted;
  }
  if (params.allowUnknownForConflictCheckOnly) {
    return UNKNOWN_RELATIVE_ONLY_TZDB_SENTINEL;
  }
  throw new ExecutionAdapterError(
    "SERVER_TZDB_BASIS_UNAVAILABLE",
    "Authoritative current server tzdb_version basis is unavailable locally; run an online preview or refresh current server engine metadata first."
  );
}

interface ResolvedLocalTemporalFields {
  readonly time_basis: "FIXED_INSTANT" | "FIXED_LOCAL" | "RELATIVE_DAY";
  readonly start_utc: string | null;
  readonly end_utc: string | null;
  readonly local_date: string | null;
  readonly local_time: string | null;
  readonly iana_timezone: string;
  readonly offset_seconds: number | null;
  readonly fold: 0 | 1 | null;
  readonly ambiguous_policy: "REJECT" | "EARLIER" | "LATER" | null;
  readonly nonexistent_policy: "REJECT" | "NEXT_VALID" | "SHIFT_FORWARD" | null;
  readonly tzdb_version: string | null;
  readonly duration_minutes: number;
  readonly start_minute: number;
  readonly end_minute: number;
}

/**
 * Exact TypeScript mirror of backend `r1_2_b2_codec.py:resolve_temporal_fields` (`B4-F2`).
 * Computes authoritative derived UTC, offset, fold, and local parts for `FIXED_LOCAL` and
 * `FIXED_INSTANT`, while keeping `RELATIVE_DAY` strictly undated.
 */
function resolveTemporalFieldsLocal(params: {
  readonly timeBasis: unknown;
  readonly startUtcRaw?: unknown;
  readonly endUtcRaw?: unknown;
  readonly localDateRaw?: unknown;
  readonly localTimeRaw?: unknown;
  readonly ianaTimezoneRaw?: unknown;
  readonly ambiguousPolicyRaw?: unknown;
  readonly nonexistentPolicyRaw?: unknown;
  readonly durationMinutesRaw?: unknown;
  readonly defaultTimezone: string;
  readonly tzdbVersion: string | null;
  readonly requireLocalTimeForRelative?: boolean;
}): ResolvedLocalTemporalFields {
  const tb = typeof params.timeBasis === "string" ? params.timeBasis : "";
  if (!VALID_TIME_BASES.has(tb)) {
    throw new ExecutionAdapterError("INVALID_TIME_BASIS", `Invalid time_basis '${String(params.timeBasis)}'.`);
  }
  const tzName =
    typeof params.ianaTimezoneRaw === "string" && params.ianaTimezoneRaw.trim().length > 0
      ? params.ianaTimezoneRaw.trim()
      : params.defaultTimezone;
  try {
    validateIanaTimezoneTs(tzName);
  } catch (err) {
    throw new ExecutionAdapterError(
      "INVALID_TIMEZONE",
      err instanceof Error ? err.message : `Invalid IANA timezone '${tzName}'.`
    );
  }

  if (tb === "FIXED_INSTANT") {
    if (typeof params.startUtcRaw !== "string" || params.startUtcRaw.trim().length === 0) {
      throw new ExecutionAdapterError("INVALID_TIME_VALUE", "FIXED_INSTANT requires start_utc.");
    }
    const startParsed = parseStrictUtcIsoTs(params.startUtcRaw, "INVALID_TIME_VALUE");
    let endMs: number;
    let dur: number;
    if (typeof params.endUtcRaw === "string" && params.endUtcRaw.trim().length > 0) {
      const endParsed = parseStrictUtcIsoTs(params.endUtcRaw, "INVALID_TIME_VALUE");
      if (endParsed.utc_ms <= startParsed.utc_ms) {
        throw new ExecutionAdapterError("INVALID_DURATION", "end_utc must be strictly after start_utc.");
      }
      endMs = endParsed.utc_ms;
      dur = Math.max(1, Math.floor((endMs - startParsed.utc_ms) / 60_000));
    } else if (
      typeof params.durationMinutesRaw === "number" &&
      Number.isInteger(params.durationMinutesRaw) &&
      params.durationMinutesRaw >= 1 &&
      params.durationMinutesRaw <= 10_080
    ) {
      dur = params.durationMinutesRaw;
      endMs = startParsed.utc_ms + dur * 60_000;
    } else {
      throw new ExecutionAdapterError(
        "INVALID_DURATION",
        "FIXED_INSTANT requires end_utc or duration_minutes (1..10080)."
      );
    }
    const wall = utcMsToLocalWallPartsTs(startParsed.utc_ms, tzName);
    const offSec = offsetSecondsAtUtcTs(startParsed.utc_ms, tzName);
    const probe = probeLocalTimeTs(wall.local_date, wall.local_time, tzName);
    let fold: 0 | 1 = 0;
    if (probe.status === "AMBIGUOUS_LOCAL_TIME" && probe.candidates.length === 2) {
      fold = probe.candidates[1]!.utc_ms === startParsed.utc_ms ? 1 : 0;
    }
    const startMin = wall.hour * 60 + wall.minute;
    const endMin = Math.min(2880, Math.max(startMin + 1, startMin + dur));
    return {
      time_basis: "FIXED_INSTANT",
      start_utc: formatUtcIsoTs(startParsed.utc_ms),
      end_utc: formatUtcIsoTs(endMs),
      local_date: wall.local_date,
      local_time: wall.local_time,
      iana_timezone: tzName,
      offset_seconds: offSec,
      fold,
      ambiguous_policy: null,
      nonexistent_policy: null,
      tzdb_version: params.tzdbVersion,
      duration_minutes: dur,
      start_minute: startMin,
      end_minute: endMin,
    };
  }

  if (tb === "FIXED_LOCAL") {
    if (typeof params.localDateRaw !== "string" || typeof params.localTimeRaw !== "string") {
      throw new ExecutionAdapterError(
        "INVALID_TIME_VALUE",
        "FIXED_LOCAL requires local_date and local_time."
      );
    }
    const localDateStr = params.localDateRaw.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(localDateStr)) {
      throw new ExecutionAdapterError("INVALID_ISO_DATE", `Invalid local_date '${localDateStr}'.`);
    }
    const normTime = normalizeTimeHms(params.localTimeRaw);
    if (!normTime) {
      throw new ExecutionAdapterError("INVALID_TIME_VALUE", `Invalid local_time '${String(params.localTimeRaw)}'.`);
    }
    const dur =
      params.durationMinutesRaw !== undefined && params.durationMinutesRaw !== null
        ? Number(params.durationMinutesRaw)
        : 60;
    if (!Number.isInteger(dur) || dur < 1 || dur > 10_080) {
      throw new ExecutionAdapterError(
        "INVALID_DURATION",
        "duration_minutes must be an integer between 1 and 10080."
      );
    }
    const ambRaw = params.ambiguousPolicyRaw ?? "REJECT";
    const nonexRaw = params.nonexistentPolicyRaw ?? "REJECT";
    if (typeof ambRaw !== "string" || !VALID_AMBIGUOUS_POLICIES.has(ambRaw)) {
      throw new ExecutionAdapterError("INVALID_ENUM", `Invalid ambiguous_policy '${String(ambRaw)}'.`);
    }
    if (typeof nonexRaw !== "string" || !VALID_NONEXISTENT_POLICIES.has(nonexRaw)) {
      throw new ExecutionAdapterError("INVALID_ENUM", `Invalid nonexistent_policy '${String(nonexRaw)}'.`);
    }
    const amb = ambRaw as "REJECT" | "EARLIER" | "LATER";
    const nonex = nonexRaw as "REJECT" | "NEXT_VALID" | "SHIFT_FORWARD";
    let resolved;
    try {
      resolved = resolveLocalTimeTs(localDateStr, normTime, tzName, {
        ambiguous_policy: amb,
        nonexistent_policy: nonex,
      });
    } catch (err) {
      if (err instanceof TimeDomainErrorTs) {
        throw new ExecutionAdapterError(err.code, err.message);
      }
      throw err;
    }
    const endMs = resolved.utc_ms + dur * 60_000;
    const [hhStr, mmStr] = resolved.local_time.split(":");
    const startMin = Number.parseInt(hhStr ?? "0", 10) * 60 + Number.parseInt(mmStr ?? "0", 10);
    const endMin = Math.min(2880, Math.max(startMin + 1, startMin + dur));
    return {
      time_basis: "FIXED_LOCAL",
      start_utc: resolved.utc_iso,
      end_utc: formatUtcIsoTs(endMs),
      local_date: resolved.local_date,
      local_time: resolved.local_time,
      iana_timezone: tzName,
      offset_seconds: resolved.offset_seconds,
      fold: resolved.fold,
      ambiguous_policy: amb,
      nonexistent_policy: nonex,
      tzdb_version: params.tzdbVersion,
      duration_minutes: dur,
      start_minute: startMin,
      end_minute: endMin,
    };
  }

  // RELATIVE_DAY: strictly forbids fabricated UTC or calendar dates.
  if (
    (params.startUtcRaw !== undefined && params.startUtcRaw !== null) ||
    (params.endUtcRaw !== undefined && params.endUtcRaw !== null) ||
    (params.localDateRaw !== undefined && params.localDateRaw !== null)
  ) {
    throw new ExecutionAdapterError(
      "INVALID_TIME_VALUE",
      "RELATIVE_DAY items must not carry fabricated UTC instants or calendar dates."
    );
  }
  let normRelTime: string | null = null;
  if (params.localTimeRaw !== undefined && params.localTimeRaw !== null) {
    normRelTime = normalizeTimeHms(params.localTimeRaw);
    if (!normRelTime) {
      throw new ExecutionAdapterError("INVALID_TIME_VALUE", `Invalid local_time '${String(params.localTimeRaw)}'.`);
    }
  } else if (params.requireLocalTimeForRelative) {
    throw new ExecutionAdapterError("INVALID_TIME_VALUE", "RELATIVE_DAY requires local_time.");
  }
  const dur =
    params.durationMinutesRaw !== undefined && params.durationMinutesRaw !== null
      ? Number(params.durationMinutesRaw)
      : 60;
  if (!Number.isInteger(dur) || dur < 1 || dur > 1440) {
    throw new ExecutionAdapterError(
      "INVALID_DURATION",
      "RELATIVE_DAY duration_minutes must be an integer between 1 and 1440."
    );
  }
  let startMin = 540;
  if (normRelTime) {
    const [hhStr, mmStr] = normRelTime.split(":");
    startMin = Number.parseInt(hhStr ?? "0", 10) * 60 + Number.parseInt(mmStr ?? "0", 10);
  }
  const endMin = Math.min(2880, Math.max(startMin + 1, startMin + dur));
  return {
    time_basis: "RELATIVE_DAY",
    start_utc: null,
    end_utc: null,
    local_date: null,
    local_time: normRelTime,
    iana_timezone: tzName,
    offset_seconds: null,
    fold: null,
    ambiguous_policy: null,
    nonexistent_policy: null,
    tzdb_version: null,
    duration_minutes: dur,
    start_minute: startMin,
    end_minute: endMin,
  };
}

/**
 * Exact TypeScript mirror of backend `r1_2_b2_handlers.py:_validate_booking_target`.
 */
function validateBookingTargetLocal(params: {
  readonly planWire: Readonly<Record<string, unknown>>;
  readonly targetKind: string;
  readonly targetId: string;
  readonly scheduledDay: number | null;
  readonly errorCode?: string;
}): {
  readonly legKey: string | null;
  readonly dayTripKey: string | null;
  readonly defaultTz: string;
  readonly targetDayTrip: Record<string, unknown> | null;
} {
  const errCode = params.errorCode ?? "CROSS_SCOPE_REFERENCE";
  const legs = readPlanLegs(params.planWire);
  const legByKey = new Map<string, Record<string, unknown>>();
  for (const lg of legs) {
    legByKey.set(String(lg.leg_key ?? lg.leg_id ?? ""), lg);
  }
  const dayTrips = readPlanDayTrips(params.planWire);
  const dtByKey = new Map<string, Record<string, unknown>>();
  for (const dt of dayTrips) {
    dtByKey.set(String(dt.day_trip_key ?? dt.day_trip_id ?? ""), dt);
  }
  const transits = readPlanInterLegTransits(params.planWire);
  const trByKey = new Map<string, Record<string, unknown>>();
  for (const tr of transits) {
    trByKey.set(String(tr.transit_key ?? tr.transit_id ?? ""), tr);
  }
  const boundaryTransits = Array.isArray(params.planWire.boundary_transits)
    ? params.planWire.boundary_transits
        .filter((e): e is Record<string, unknown> => Boolean(e && typeof e === "object"))
    : [];
  const btByKey = new Map<string, Record<string, unknown>>();
  for (const bt of boundaryTransits) {
    btByKey.set(String(bt.boundary_key ?? bt.transit_key ?? bt.transit_id ?? ""), bt);
  }
  const defaultTz =
    legs.length > 0 && typeof legs[0]!.timezone === "string" ? legs[0]!.timezone : "UTC";

  if (params.targetKind === "LEG") {
    const leg = legByKey.get(params.targetId);
    if (!leg) {
      throw new ExecutionAdapterError(errCode, `Target leg '${params.targetId}' does not exist in TripPlan.`);
    }
    const startDay = typeof leg.start_day === "number" ? leg.start_day : 1;
    const endDay = typeof leg.end_day === "number" ? leg.end_day : 1;
    if (params.scheduledDay !== null && (params.scheduledDay < startDay || params.scheduledDay > endDay)) {
      throw new ExecutionAdapterError(
        errCode,
        `scheduled_day=${params.scheduledDay} outside leg '${params.targetId}' (${startDay}..${endDay}).`
      );
    }
    return {
      legKey: String(leg.leg_key ?? leg.leg_id ?? ""),
      dayTripKey: null,
      defaultTz: typeof leg.timezone === "string" ? leg.timezone : defaultTz,
      targetDayTrip: null,
    };
  }

  if (params.targetKind === "DAY_TRIP") {
    const dt = dtByKey.get(params.targetId);
    const baseLegKey = dt ? String(dt.base_leg_key ?? dt.base_leg_id ?? "") : "";
    const baseLeg = baseLegKey ? legByKey.get(baseLegKey) : undefined;
    if (!dt || !baseLeg) {
      throw new ExecutionAdapterError(
        errCode,
        `Target Day-Trip '${params.targetId}' does not exist in TripPlan.`
      );
    }
    const dtDay = typeof dt.scheduled_day === "number" ? dt.scheduled_day : null;
    if (dtDay === null) {
      throw new ExecutionAdapterError(
        "DAY_TRIP_UNSCHEDULED",
        `Day-Trip '${params.targetId}' is not scheduled on any day in TripPlan.`,
        { blockingReasons: errCode === "DAY_TRIP_UNSCHEDULED" ? ["DAY_TRIP_UNSCHEDULED"] : [errCode, "DAY_TRIP_UNSCHEDULED"] }
      );
    }
    if (params.scheduledDay !== null && params.scheduledDay !== dtDay) {
      throw new ExecutionAdapterError(
        "DAY_TRIP_DAY_MISMATCH",
        `scheduled_day=${params.scheduledDay} does not match Day-Trip '${params.targetId}' scheduled_day=${dtDay}.`,
        { blockingReasons: errCode === "DAY_TRIP_DAY_MISMATCH" ? ["DAY_TRIP_DAY_MISMATCH"] : [errCode, "DAY_TRIP_DAY_MISMATCH"] }
      );
    }
    return {
      legKey: baseLegKey,
      dayTripKey: String(dt.day_trip_key ?? dt.day_trip_id ?? ""),
      defaultTz: typeof baseLeg.timezone === "string" ? baseLeg.timezone : defaultTz,
      targetDayTrip: dt,
    };
  }

  if (params.targetKind === "TRANSIT") {
    const tr = trByKey.get(params.targetId);
    if (!tr) {
      throw new ExecutionAdapterError(
        errCode,
        `Target transit '${params.targetId}' does not exist in TripPlan.`
      );
    }
    const fromLegKey = String(tr.from_leg_key ?? tr.from_leg_id ?? "");
    const fromLeg = fromLegKey ? legByKey.get(fromLegKey) : undefined;
    return {
      legKey: fromLeg ? fromLegKey : null,
      dayTripKey: null,
      defaultTz: fromLeg && typeof fromLeg.timezone === "string" ? fromLeg.timezone : defaultTz,
      targetDayTrip: null,
    };
  }

  if (params.targetKind === "BOUNDARY_TRANSIT") {
    const bt = btByKey.get(params.targetId);
    if (!bt) {
      throw new ExecutionAdapterError(
        errCode,
        `Target boundary transit '${params.targetId}' does not exist in TripPlan.`
      );
    }
    const boundKind = String(bt.boundary_kind ?? bt.kind ?? "").toUpperCase();
    const leg = boundKind === "START" ? legs[0] : legs[legs.length - 1];
    return {
      legKey: leg ? String(leg.leg_key ?? leg.leg_id ?? "") : null,
      dayTripKey: null,
      defaultTz: leg && typeof leg.timezone === "string" ? leg.timezone : defaultTz,
      targetDayTrip: null,
    };
  }

  throw new ExecutionAdapterError("INVALID_ENUM", `Invalid booking target_kind '${params.targetKind}'.`);
}

/**
 * Recomputes authoritative three-view budget fields (`current_forecast_total_minor`,
 * `confirmed_bookings_minor`, `unbooked_estimates_minor`, variance, progress, `forecast_revision`,
 * `version`) matching backend `StoredTripBudgetState.to_sync_dto()` while keeping
 * `initial_target_budget_*` and `actual_spending_total_*` strictly untouched (`B4-F3`).
 */
function recomputeTripBudgetWireWithCommitments(params: {
  readonly budget: VisibleEntityOverlay;
  readonly estimates: readonly Readonly<Record<string, unknown>>[];
  readonly bookings: readonly Readonly<Record<string, unknown>>[];
}): Record<string, unknown> {
  const bData = params.budget.data;
  const tripCurrency =
    typeof bData.trip_currency === "string" && bData.trip_currency.length > 0
      ? bData.trip_currency
      : "USD";
  const baselineStatus =
    bData.initial_target_budget_status === "SET" ? ("SET" as const) : ("UNSET" as const);
  const initialBaselineMinor =
    typeof bData.initial_target_budget_minor === "string"
      ? bData.initial_target_budget_minor
      : typeof bData.initial_target_budget_minor === "number"
        ? String(bData.initial_target_budget_minor)
        : null;
  const actualMinorBig = parseOptionalBigIntStr(bData.actual_spending_total_minor) ?? 0n;

  const evalEstimates = params.estimates.map((est, idx) => ({
    estimate_id: String(est.estimate_key ?? `est-${idx}`),
    amount_minor_str: (
      parseOptionalBigIntStr(est.converted_trip_minor ?? est.source_amount_minor) ?? 0n
    ).toString(),
    included_in_main_ticket: est.included_in_main_ticket === true,
    is_active: est.is_active !== false,
  }));

  const evalBookings: Array<{
    readonly booking_id: string;
    readonly linked_estimate_id: string | null;
    readonly amount_minor_str: string;
    readonly status: "CONFIRMED" | "CANCELLED";
  }> = [];
  for (const bk of params.bookings) {
    if (bk.deleted_at !== null && bk.deleted_at !== undefined) {
      continue;
    }
    const convMinor = parseOptionalBigIntStr(bk.converted_trip_minor);
    if (convMinor === null) {
      continue;
    }
    const bkKey = String(bk.booking_key ?? bk.id ?? "");
    const linkedEst =
      typeof bk.linked_estimate_key === "string" && bk.linked_estimate_key.length > 0
        ? bk.linked_estimate_key
        : null;
    evalBookings.push({
      booking_id: bkKey,
      linked_estimate_id: linkedEst,
      amount_minor_str: convMinor.toString(),
      status: bk.status === "CANCELLED" ? "CANCELLED" : "CONFIRMED",
    });
  }

  const evalExpenses =
    actualMinorBig !== 0n
      ? [
          {
            expense_id: "__actual_net__",
            entry_kind: actualMinorBig > 0n ? ("EXPENSE" as const) : ("REFUND" as const),
            trip_amount_minor_str: actualMinorBig.toString(),
            linked_booking_id: null,
            deleted: false,
          },
        ]
      : [];

  let report;
  try {
    report = evaluateThreeViewBudgetTs({
      trip_currency: tripCurrency,
      baseline_status: baselineStatus,
      initial_target_budget_minor_str: initialBaselineMinor,
      estimates: evalEstimates,
      bookings: evalBookings,
      expenses: evalExpenses,
    });
  } catch (err) {
    if (err instanceof MoneyDomainErrorTs) {
      throw new ExecutionAdapterError(err.code, err.message);
    }
    throw err;
  }

  // Also compute exact confirmed_bookings_minor and unbooked_estimates_minor mirroring budget.py
  const replacedSet = new Set<string>();
  let confirmedMinor = 0n;
  for (const bk of evalBookings) {
    if (bk.status === "CONFIRMED") {
      confirmedMinor += BigInt(bk.amount_minor_str);
      if (bk.linked_estimate_id !== null) {
        replacedSet.add(bk.linked_estimate_id);
      }
    }
  }
  let unbookedMinor = 0n;
  for (const est of evalEstimates) {
    if (est.is_active && !est.included_in_main_ticket && !replacedSet.has(est.estimate_id)) {
      unbookedMinor += BigInt(est.amount_minor_str);
    }
  }
  const forecastMinor = unbookedMinor + confirmedMinor;
  const curForecastRev =
    typeof bData.forecast_revision === "number" && Number.isInteger(bData.forecast_revision)
      ? bData.forecast_revision
      : 1;

  return {
    ...bData,
    id: params.budget.id,
    estimates: params.estimates,
    forecast_revision: curForecastRev + 1,
    current_forecast_total_minor: forecastMinor.toString(),
    current_forecast_total_amount: formatMoneyDecimalTs(
      createMoneyTs(forecastMinor, tripCurrency)
    ),
    unbooked_estimates_minor: unbookedMinor.toString(),
    confirmed_bookings_minor: confirmedMinor.toString(),
    alert_status: report.progressAlertStatus,
    forecast_vs_baseline_delta_minor:
      report.varianceForecastVsBaselineMinor !== null
        ? report.varianceForecastVsBaselineMinor.toString()
        : null,
    progress_vs_forecast_bps:
      report.progressVsForecastBps !== null ? Number(report.progressVsForecastBps) : null,
    version: params.budget.version + 1,
  };
}

export class ExecutionAdapterError extends Error {
  readonly code: string;
  readonly blockingReasons: readonly string[];
  readonly details: Readonly<Record<string, unknown>>;

  constructor(
    code: string,
    message: string,
    opts?: {
      readonly blockingReasons?: readonly string[];
      readonly details?: Readonly<Record<string, unknown>>;
    }
  ) {
    super(`${code}: ${message}`);
    this.name = "ExecutionAdapterError";
    this.code = code;
    this.blockingReasons = opts?.blockingReasons ?? [code];
    this.details = opts?.details ?? {};
  }
}

export interface LocalAtomicQueueResult<TExtra = undefined> {
  readonly operation: PendingOperationRecord;
  readonly preimage: ExecutionPreimageRecord;
  readonly extra: TExtra;
}

export interface LocalTripCancelImpact {
  readonly trip_id: string;
  readonly trip_version: number;
  readonly current_status: string;
  readonly rule_set_version: string;
  readonly active_booking_count: number;
  readonly active_hard_booking_count: number;
  readonly active_hard_booking_ids: readonly string[];
  readonly active_hard_bookings: readonly Readonly<Record<string, unknown>>[];
  readonly active_schedule_item_count: number;
  readonly pending_checklist_count: number;
  readonly confirmed_bookings_total_minor: string;
  readonly trip_currency: string;
  readonly requires_hard_booking_acknowledgement: boolean;
  readonly warnings: readonly string[];
  readonly can_apply: boolean;
  readonly preview_input_hash: string;
}

export type LocalLifecycleEffectKind =
  | "NONE"
  | "SCHEDULE_ACTIVE"
  | "SCHEDULE_COMPLETED"
  | "IMMEDIATE_CATCHUP_ACTIVE"
  | "IMMEDIATE_CATCHUP_COMPLETED";

export interface LocalTripBoundarySnapshot {
  readonly start_at_utc: string | null;
  readonly end_at_utc: string | null;
  readonly start_timezone: string | null;
  readonly end_timezone: string | null;
}

export interface LocalTripBoundariesImpact {
  readonly trip_id: string;
  readonly trip_version: number;
  readonly plan_id: string | null;
  readonly plan_revision: number | null;
  readonly current_status: string;
  readonly rule_set_version: string;
  readonly current_boundaries: LocalTripBoundarySnapshot;
  readonly proposed_boundaries: LocalTripBoundarySnapshot;
  readonly can_apply: boolean;
  readonly blocking_reasons: readonly string[];
  readonly protected_hard_booking_ids: readonly string[];
  readonly out_of_range_hard_booking_ids: readonly string[];
  readonly out_of_range_schedule_item_ids: readonly string[];
  readonly affected_materialized_event_ids: readonly string[];
  readonly requires_hard_booking_confirmation: boolean;
  readonly requires_schedule_item_decision: boolean;
  readonly lifecycle_effect: LocalLifecycleEffectKind;
  readonly preview_input_hash: string;
}

export interface ClockTrustSnapshot {
  readonly anchorState: "ANCHORED" | "UNANCHORED_OFFLINE";
  readonly trustedNowUtcIso: string;
}

// ---------------------------------------------------------------------------
// Helpers: Redaction, Deterministic Keys, Time & Parsing
// ---------------------------------------------------------------------------

export function redactConfirmationRef(raw: string | null | undefined): string | null {
  if (raw === null || raw === undefined) {
    return null;
  }
  const trimmed = raw.trim();
  if (trimmed.length === 0) {
    return null;
  }
  if (trimmed.length >= 6) {
    return `***${trimmed.slice(-4)}`;
  }
  return "***";
}

export function segmentTransportEstimateKey(fromItemId: string, toItemId: string): string {
  const digest = sha256HexPure(`${fromItemId}->${toItemId}`).slice(0, 16);
  return `segtr:${digest}`;
}

function normalizeTimeHms(raw: unknown): string | null {
  if (typeof raw !== "string") {
    return null;
  }
  const trimmed = raw.trim();
  const match = /^(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(trimmed);
  if (!match) {
    return null;
  }
  const hh = Number.parseInt(match[1]!, 10);
  const mm = Number.parseInt(match[2]!, 10);
  const ss = match[3] ? Number.parseInt(match[3], 10) : 0;
  if (hh < 0 || hh > 23 || mm < 0 || mm > 59 || ss < 0 || ss > 59) {
    return null;
  }
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
}

function timeHmsToSeconds(hms: string): number {
  const parts = hms.split(":");
  const hh = Number.parseInt(parts[0] ?? "0", 10);
  const mm = Number.parseInt(parts[1] ?? "0", 10);
  const ss = Number.parseInt(parts[2] ?? "0", 10);
  return hh * 3600 + mm * 60 + ss;
}

function formatUtcClean(raw: string | null | undefined): string | null {
  if (!raw || typeof raw !== "string") {
    return null;
  }
  const parsed = parseStrictUtcIsoTs(raw, "INVALID_UTC_TIMESTAMP");
  return formatUtcIsoTs(parsed.utc_ms);
}

function parseIsoDateAddDays(isoDate: string, addDays: number): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim());
  if (!match) {
    throw new ExecutionAdapterError("INVALID_ISO_DATE", `Invalid ISO date: ${isoDate}`);
  }
  const dt = new Date(
    Date.UTC(
      Number.parseInt(match[1]!, 10),
      Number.parseInt(match[2]!, 10) - 1,
      Number.parseInt(match[3]!, 10) + addDays
    )
  );
  return (
    `${String(dt.getUTCFullYear()).padStart(4, "0")}-` +
    `${String(dt.getUTCMonth() + 1).padStart(2, "0")}-` +
    `${String(dt.getUTCDate()).padStart(2, "0")}`
  );
}

function parseOptionalBigIntStr(raw: unknown): bigint | null {
  if (typeof raw === "number" && Number.isInteger(raw)) {
    return BigInt(raw);
  }
  if (typeof raw === "string" && /^-?(0|[1-9][0-9]*)$/.test(raw.trim())) {
    return BigInt(raw.trim());
  }
  return null;
}

function asRecord(val: unknown): Record<string, unknown> {
  return val && typeof val === "object" && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : {};
}

function readPlanLegs(planWire: Readonly<Record<string, unknown>>): Record<string, unknown>[] {
  if (!Array.isArray(planWire.legs)) {
    return [];
  }
  return [...planWire.legs]
    .filter((entry): entry is Record<string, unknown> => Boolean(entry && typeof entry === "object"))
    .sort((a, b) => {
      const pa = typeof a.position === "number" ? a.position : 0;
      const pb = typeof b.position === "number" ? b.position : 0;
      return pa - pb;
    });
}

function readPlanDayTrips(planWire: Readonly<Record<string, unknown>>): Record<string, unknown>[] {
  if (!Array.isArray(planWire.day_trips)) {
    return [];
  }
  return planWire.day_trips.filter(
    (entry): entry is Record<string, unknown> => Boolean(entry && typeof entry === "object")
  );
}

function readPlanInterLegTransits(
  planWire: Readonly<Record<string, unknown>>
): Record<string, unknown>[] {
  if (!Array.isArray(planWire.inter_leg_transits)) {
    return [];
  }
  return planWire.inter_leg_transits.filter(
    (entry): entry is Record<string, unknown> => Boolean(entry && typeof entry === "object")
  );
}

function readPlanMaterializedEvents(
  planWire: Readonly<Record<string, unknown>>
): Record<string, unknown>[] {
  if (!Array.isArray(planWire.materialized_events)) {
    return [];
  }
  return planWire.materialized_events.filter(
    (entry): entry is Record<string, unknown> => Boolean(entry && typeof entry === "object")
  );
}

function bumpPlanWireRevision(planWire: Readonly<Record<string, unknown>>): Record<string, unknown> {
  const curRev =
    typeof planWire.plan_revision === "number" && Number.isInteger(planWire.plan_revision)
      ? planWire.plan_revision
      : 1;
  const nextRev = curRev + 1;
  const planId = typeof planWire.id === "string" ? planWire.id : "plan";
  return {
    ...planWire,
    plan_revision: nextRev,
    plan_revision_id: `${planId}-rev-${nextRev}`,
  };
}

// ---------------------------------------------------------------------------
// 1. Authoritative Local Execution Context & SourceRevisions Builder
// ---------------------------------------------------------------------------

export function buildLocalExecutionContext(params: {
  readonly trip: VisibleTripView;
  readonly plan: VisibleEntityOverlay;
  readonly scheduleItems: readonly VisibleEntityOverlay[];
  readonly bookings: readonly VisibleEntityOverlay[];
  readonly places?: readonly VisibleEntityOverlay[];
  readonly wishlistItems?: readonly VisibleEntityOverlay[];
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly preferredScopeLegId?: string | null;
  readonly deviceTimezone?: string;
  readonly tzdbVersion?: string | null;
  readonly persistedServerTzdbVersion?: string | null;
  readonly allowUnknownTzdbForConflictCheckOnly?: boolean;
}): ExecutionScheduleContextDto {
  const planWire = params.plan.data;
  const rawLegs = readPlanLegs(planWire);
  const rawDayTrips = readPlanDayTrips(planWire);
  const rawTransits = readPlanInterLegTransits(planWire);

  const tzdbVersion = resolveAuthoritativeTzdbVersion({
    explicitTzdbVersion: params.tzdbVersion,
    scheduleItems: params.scheduleItems,
    bookings: params.bookings,
    planWire,
    persistedServerTzdbVersion: params.persistedServerTzdbVersion,
    allowUnknownForConflictCheckOnly: params.allowUnknownTzdbForConflictCheckOnly,
  });

  const dtByLeg = new Map<string, string[]>();
  const allDtByKey = new Map<string, Record<string, unknown>>();
  for (const dt of rawDayTrips) {
    const baseLegKey = String(dt.base_leg_key ?? dt.base_leg_id ?? "");
    const dtKey = String(dt.day_trip_key ?? dt.day_trip_id ?? "");
    if (dtKey) {
      allDtByKey.set(dtKey, dt);
    }
    if (baseLegKey && dtKey) {
      const arr = dtByLeg.get(baseLegKey) ?? [];
      arr.push(dtKey);
      dtByLeg.set(baseLegKey, arr);
    }
  }

  const legTzByKey = new Map<string, string>();
  const legByKey = new Map<string, LegExecutionContextDto>();
  const legs: LegExecutionContextDto[] = [];
  for (const lg of rawLegs) {
    const legKey = String(lg.leg_key ?? lg.leg_id ?? "");
    const tz = typeof lg.timezone === "string" && lg.timezone.length > 0 ? lg.timezone : "UTC";
    legTzByKey.set(legKey, tz);
    const ts = asRecord(lg.transport_settings_json ?? lg.transport_settings);
    const rawDefMode = ts.default_transport_mode ?? ts.default_mode;
    const defaultMode: TransportMode =
      typeof rawDefMode === "string" && VALID_TRANSPORT_MODES.has(rawDefMode)
        ? (rawDefMode as TransportMode)
        : "PUBLIC_TRANSIT";
    const mwRaw = Object.prototype.hasOwnProperty.call(ts, "max_walk_minutes")
      ? ts.max_walk_minutes
      : 15;
    const maxWalk: number | null =
      typeof mwRaw === "number" && Number.isInteger(mwRaw) && mwRaw >= 5 && mwRaw <= 60
        ? mwRaw
        : mwRaw === null
          ? null
          : 15;
    const legCtx: LegExecutionContextDto = {
      leg_id: legKey,
      city_code: String(lg.city_code ?? ""),
      country_code: String(lg.country_code ?? ""),
      iana_timezone: tz,
      start_day: typeof lg.start_day === "number" ? lg.start_day : 1,
      end_day: typeof lg.end_day === "number" ? lg.end_day : 1,
      default_transport_mode: defaultMode,
      max_walk_minutes: maxWalk,
      prefer_door_to_door: Boolean(ts.prefer_door_to_door),
      day_trip_ids: [...(dtByLeg.get(legKey) ?? [])].sort(),
    };
    legByKey.set(legKey, legCtx);
    legs.push(legCtx);
  }
  const defaultTz = legs[0]?.iana_timezone ?? "UTC";

  // Match execution_adapter.py:1969-1975: active_bookings includes CANCELLED for booking_revisions,
  // while included_bookings filters out CANCELLED and out-of-plan targets.
  const activeBookings = [...params.bookings].filter(
    (entry) => entry.data.deleted_at === null || entry.data.deleted_at === undefined
  );
  const activeItems = [...params.scheduleItems].filter(
    (entry) => entry.data.deleted_at === null || entry.data.deleted_at === undefined
  );

  const placesById = new Map<string, VisibleEntityOverlay>();
  for (const pl of params.places ?? []) {
    if (pl.data.deleted_at === null || pl.data.deleted_at === undefined) {
      placesById.set(pl.id, pl);
    }
  }

  const bookingByUuid = new Map<string, VisibleEntityOverlay>();
  const bookingByKey = new Map<string, VisibleEntityOverlay>();
  const bookingRevisions: Record<string, number> = {};
  for (const bkEntry of [...activeBookings].sort((a, b) =>
    String(a.data.booking_key ?? a.id).localeCompare(String(b.data.booking_key ?? b.id))
  )) {
    const bkKey = String(bkEntry.data.booking_key ?? bkEntry.id);
    bookingByUuid.set(bkEntry.id, bkEntry);
    bookingByKey.set(bkKey, bkEntry);
    bookingRevisions[bkKey] = Math.max(1, bkEntry.version);
  }

  const bookingSnapshots: BookingSnapshotDto[] = [];
  const includedBookingKeys = new Set<string>();
  for (const bkEntry of [...activeBookings].sort((a, b) =>
    String(a.data.booking_key ?? a.id).localeCompare(String(b.data.booking_key ?? b.id))
  )) {
    const bk = bkEntry.data;
    if (bk.status === "CANCELLED") {
      continue;
    }
    const targetKind = (typeof bk.target_kind === "string"
      ? bk.target_kind
      : "LEG") as BookingSnapshotDto["target_kind"];
    const targetId = String(bk.target_id ?? "");
    if (targetKind === "LEG" && !legByKey.has(targetId)) {
      continue;
    }
    if (targetKind === "DAY_TRIP") {
      const dtBk = allDtByKey.get(targetId);
      const dtBaseLeg = dtBk ? String(dtBk.base_leg_key ?? dtBk.base_leg_id ?? "") : "";
      const dtSchedDay = dtBk && typeof dtBk.scheduled_day === "number" ? dtBk.scheduled_day : null;
      const bkSchedDay = typeof bk.scheduled_day === "number" ? bk.scheduled_day : null;
      if (
        !dtBk ||
        !legByKey.has(dtBaseLeg) ||
        dtSchedDay === null ||
        (bkSchedDay !== null && bkSchedDay !== dtSchedDay)
      ) {
        continue;
      }
    }
    const bkKey = String(bk.booking_key ?? bkEntry.id);
    const bkTz =
      typeof bk.iana_timezone === "string" && bk.iana_timezone.length > 0
        ? bk.iana_timezone
        : (legTzByKey.get(targetId) ?? defaultTz);
    bookingSnapshots.push({
      booking_id: bkKey,
      title: String(bk.title ?? ""),
      is_hard_booking: bk.is_hard_booking !== false,
      target_kind: targetKind,
      target_id: targetId,
      status: (typeof bk.status === "string"
        ? bk.status
        : "ACTIVE") as BookingSnapshotDto["status"],
      time_basis: (typeof bk.time_basis === "string"
        ? bk.time_basis
        : "FIXED_LOCAL") as BookingSnapshotDto["time_basis"],
      iana_timezone: bkTz,
      start_utc: typeof bk.start_utc === "string" ? formatUtcClean(bk.start_utc) : null,
      end_utc: typeof bk.end_utc === "string" ? formatUtcClean(bk.end_utc) : null,
      local_date: typeof bk.local_date === "string" ? bk.local_date : null,
      local_time: normalizeTimeHms(bk.local_time),
      check_in_buffer_minutes:
        typeof bk.check_in_buffer_minutes === "number" ? bk.check_in_buffer_minutes : 0,
      tzdb_version: typeof bk.tzdb_version === "string" ? bk.tzdb_version : null,
      version: Math.max(1, bkEntry.version),
    });
    includedBookingKeys.add(bkKey);
  }

  const b1Items: ExecutionScheduleItemDto[] = [];
  const includedItemKeys = new Set<string>();
  const dismissalsMap = new Map<string, WarningDismissalDto>();
  const placeDatesNeeded = new Set<string>();
  const itemRevisions: Record<string, number> = {};

  for (const itEntry of [...activeItems].sort((a, b) =>
    String(a.data.item_key ?? a.id).localeCompare(String(b.data.item_key ?? b.id))
  )) {
    const itemKey = String(itEntry.data.item_key ?? itEntry.id);
    itemRevisions[itemKey] = Math.max(1, itEntry.version);
  }

  const itemsSortedForBuild = [...activeItems].sort((a, b) => {
    const sa = typeof a.data.sort_order === "number" ? a.data.sort_order : 0;
    const sb = typeof b.data.sort_order === "number" ? b.data.sort_order : 0;
    if (sa !== sb) {
      return sa - sb;
    }
    return String(a.data.item_key ?? a.id).localeCompare(String(b.data.item_key ?? b.id));
  });

  for (const itEntry of itemsSortedForBuild) {
    const it = itEntry.data;
    const itemKey = String(it.item_key ?? itEntry.id);
    const legKey = typeof it.leg_key === "string" ? it.leg_key : null;
    const dayIndex = typeof it.day_index === "number" ? it.day_index : null;
    if (!legKey || dayIndex === null) {
      continue;
    }
    const legCtxOpt = legByKey.get(legKey);
    if (!legCtxOpt) {
      continue;
    }
    if (dayIndex < legCtxOpt.start_day || dayIndex > legCtxOpt.end_day) {
      continue;
    }
    const dayTripKey = typeof it.day_trip_key === "string" ? it.day_trip_key : null;
    if (dayTripKey !== null) {
      const dtIt = allDtByKey.get(dayTripKey);
      const dtBase = dtIt ? String(dtIt.base_leg_key ?? dtIt.base_leg_id ?? "") : "";
      const dtDay = dtIt && typeof dtIt.scheduled_day === "number" ? dtIt.scheduled_day : null;
      if (!dtIt || dtBase !== legKey || dtDay === null || dtDay !== dayIndex) {
        continue;
      }
    }

    const itTz =
      typeof it.iana_timezone === "string" && it.iana_timezone.length > 0
        ? it.iana_timezone
        : legCtxOpt.iana_timezone;

    let linkedBk: VisibleEntityOverlay | undefined;
    if (typeof it.booking_id === "string") {
      linkedBk = bookingByUuid.get(it.booking_id);
    }
    if (!linkedBk && typeof it.booking_key === "string") {
      linkedBk = bookingByKey.get(it.booking_key);
    }
    let b1BookingId: string | null = null;
    let checkInBuf = 0;
    if (linkedBk) {
      const lbkKey = String(linkedBk.data.booking_key ?? linkedBk.id);
      if (includedBookingKeys.has(lbkKey)) {
        b1BookingId = lbkKey;
        checkInBuf =
          typeof linkedBk.data.check_in_buffer_minutes === "number"
            ? linkedBk.data.check_in_buffer_minutes
            : 0;
      }
    }

    const placeUuid = typeof it.place_id === "string" ? it.place_id : null;
    const effectivePlaceRef =
      placeUuid ?? (typeof it.legacy_place_key === "string" ? it.legacy_place_key : null);
    const linkedPlace = placeUuid ? placesById.get(placeUuid)?.data : undefined;
    const itemLoc = extractPlaceGeoPoint(linkedPlace);

    const segTr =
      it.segment_transport && typeof it.segment_transport === "object"
        ? (it.segment_transport as Record<string, unknown>)
        : null;
    const incomingMode =
      segTr && typeof segTr.mode === "string" && VALID_TRANSPORT_MODES.has(segTr.mode)
        ? (segTr.mode as TransportMode)
        : null;

    const timeBasis = (typeof it.time_basis === "string"
      ? it.time_basis
      : "RELATIVE_DAY") as ExecutionScheduleItemDto["time_basis"];
    let startUtcStr: string | null = null;
    let endUtcStr: string | null = null;
    let localDateStr: string | null = null;
    let localTimeStr: string | null = null;

    if (timeBasis === "FIXED_INSTANT") {
      if (typeof it.start_utc !== "string" || typeof it.end_utc !== "string") {
        continue;
      }
      startUtcStr = formatUtcClean(it.start_utc);
      endUtcStr = formatUtcClean(it.end_utc);
      localDateStr = typeof it.local_date === "string" ? it.local_date : null;
      localTimeStr = normalizeTimeHms(it.local_time);
    } else if (timeBasis === "FIXED_LOCAL") {
      const normTime = normalizeTimeHms(it.local_time);
      if (typeof it.local_date !== "string" || !normTime) {
        continue;
      }
      localDateStr = it.local_date;
      localTimeStr = normTime;
    } else {
      const normRel = normalizeTimeHms(it.local_time);
      if (normRel) {
        localTimeStr = normRel;
      } else {
        const sm =
          typeof it.start_minute === "number" ? Math.max(0, Math.min(1439, it.start_minute)) : 540;
        localTimeStr = `${String(Math.floor(sm / 60)).padStart(2, "0")}:${String(sm % 60).padStart(2, "0")}:00`;
      }
    }

    b1Items.push({
      item_id: itemKey,
      title: String(it.title ?? ""),
      kind: (typeof it.kind === "string" ? it.kind : "SINGLE_PLACE") as ExecutionScheduleItemDto["kind"],
      fixity: (typeof it.fixity === "string" ? it.fixity : "FLEXIBLE") as ExecutionScheduleItemDto["fixity"],
      execution_status: (typeof it.execution_status === "string"
        ? it.execution_status
        : "PLANNED") as ExecutionScheduleItemDto["execution_status"],
      schedule_status: (typeof it.plan_status === "string"
        ? it.plan_status
        : "SCHEDULED") as ExecutionScheduleItemDto["schedule_status"],
      leg_id: legKey,
      day_trip_id: dayTripKey,
      day_index: dayIndex,
      time_basis: timeBasis,
      iana_timezone: itTz,
      duration_minutes: Math.max(1, typeof it.duration_minutes === "number" ? it.duration_minutes : 60),
      start_utc: startUtcStr,
      end_utc: endUtcStr,
      original_local_date: timeBasis === "FIXED_INSTANT" ? localDateStr : null,
      original_local_time: timeBasis === "FIXED_INSTANT" ? localTimeStr : null,
      local_date: timeBasis === "FIXED_LOCAL" ? localDateStr : null,
      local_time: timeBasis !== "FIXED_INSTANT" ? localTimeStr : null,
      ambiguous_policy: (typeof it.ambiguous_policy === "string"
        ? it.ambiguous_policy
        : "REJECT") as ExecutionScheduleItemDto["ambiguous_policy"],
      nonexistent_policy: (typeof it.nonexistent_policy === "string"
        ? it.nonexistent_policy
        : "REJECT") as ExecutionScheduleItemDto["nonexistent_policy"],
      fold: it.fold === 0 || it.fold === 1 ? it.fold : null,
      offset_at_confirmation_seconds:
        typeof it.offset_seconds === "number" ? it.offset_seconds : null,
      tzdb_version: typeof it.tzdb_version === "string" ? it.tzdb_version : null,
      place_id: effectivePlaceRef,
      child_place_ids: Array.isArray(it.child_place_ids)
        ? it.child_place_ids.filter((x): x is string => typeof x === "string")
        : [],
      meals_included: Array.isArray(it.meals_included)
        ? it.meals_included.length > 0
        : Boolean(it.meals_included),
      is_meal: Boolean(it.is_meal),
      is_must_go: Boolean(it.is_must_go),
      booking_id: b1BookingId,
      check_in_buffer_minutes: checkInBuf,
      incoming_transport_mode: incomingMode,
      location: itemLoc,
      indoor_suitable: typeof it.indoor_suitable === "boolean" ? it.indoor_suitable : null,
      version: Math.max(1, itEntry.version),
    });
    includedItemKeys.add(itemKey);

    if (effectivePlaceRef !== null && localDateStr !== null) {
      placeDatesNeeded.add(`${effectivePlaceRef}|${localDateStr}`);
    }

    if (Array.isArray(it.dismissed_warnings)) {
      for (const rawDw of it.dismissed_warnings) {
        const parsedDw = parseDismissalEntry(rawDw);
        if (parsedDw) {
          const dk = `${parsedDw.finding_fingerprint}|${parsedDw.finding_code}|${parsedDw.input_revision_hash}`;
          dismissalsMap.set(dk, parsedDw);
        }
      }
    }
  }

  const dismissals = [...dismissalsMap.values()].sort((a, b) => {
    if (a.finding_fingerprint !== b.finding_fingerprint) {
      return a.finding_fingerprint.localeCompare(b.finding_fingerprint);
    }
    if (a.input_revision_hash !== b.input_revision_hash) {
      return a.input_revision_hash.localeCompare(b.input_revision_hash);
    }
    return a.finding_code.localeCompare(b.finding_code);
  });

  // Extract persisted segment_transport travel estimates referencing included items (parity with execution_adapter.py:2138-2189)
  const mergedTravelMap = new Map<string, TravelEstimateDto>();
  for (const itEntry of activeItems) {
    const it = itEntry.data;
    const itemKey = String(it.item_key ?? itEntry.id);
    if (!includedItemKeys.has(itemKey) || !it.segment_transport || typeof it.segment_transport !== "object") {
      continue;
    }
    const st = it.segment_transport as Record<string, unknown>;
    const fromKey =
      typeof st.from_item_id === "string"
        ? st.from_item_id
        : typeof st.from_item_key === "string"
          ? st.from_item_key
          : null;
    const modeRaw = typeof st.mode === "string" ? st.mode : null;
    if (!fromKey || !includedItemKeys.has(fromKey) || !modeRaw || !VALID_TRANSPORT_MODES.has(modeRaw)) {
      continue;
    }
    const durVal =
      typeof st.duration_minutes === "number" && Number.isInteger(st.duration_minutes) && st.duration_minutes >= 0
        ? st.duration_minutes
        : null;
    const costBig = parseOptionalBigIntStr(st.cost_minor);
    const costCurr =
      typeof st.cost_currency === "string" && costBig !== null ? st.cost_currency : null;
    const srcRaw = typeof st.source === "string" ? st.source : "MANUAL_OVERRIDE";
    const srcVal = (
      srcRaw === "MANUAL_OVERRIDE" ||
      srcRaw === "PROVIDER_ESTIMATE" ||
      srcRaw === "HAVERSINE_OFFLINE" ||
      srcRaw === "UNKNOWN"
        ? srcRaw
        : "MANUAL_OVERRIDE"
    ) as TravelEstimateDto["source"];
    const te: TravelEstimateDto = {
      from_item_id: fromKey,
      to_item_id: itemKey,
      mode: modeRaw as TransportMode,
      duration_minutes: durVal,
      cost_minor: costBig !== null ? costBig.toString() : null,
      cost_currency: costCurr,
      source: srcVal,
    };
    mergedTravelMap.set(`${te.from_item_id}|${te.to_item_id}|${te.mode}`, te);
  }
  const manualTravelSorted = [...(params.manualTravelEstimates ?? [])].sort((a, b) =>
    `${a.from_item_id}|${a.to_item_id}|${a.mode}`.localeCompare(
      `${b.from_item_id}|${b.to_item_id}|${b.mode}`
    )
  );
  for (const mte of manualTravelSorted) {
    mergedTravelMap.set(`${mte.from_item_id}|${mte.to_item_id}|${mte.mode}`, mte);
  }
  const mergedTravelSorted = [...mergedTravelMap.values()].sort((a, b) =>
    `${a.from_item_id}|${a.to_item_id}|${a.mode}`.localeCompare(
      `${b.from_item_id}|${b.to_item_id}|${b.mode}`
    )
  );

  // Merge PlaceAvailability (derived from owned Places + manual overrides, parity with execution_adapter.py:2191-2201)
  const mergedAvailMap = new Map<string, PlaceAvailabilityDto>();
  for (const pair of [...placeDatesNeeded].sort()) {
    const sep = pair.lastIndexOf("|");
    if (sep <= 0) {
      continue;
    }
    const pid = pair.slice(0, sep);
    const dStr = pair.slice(sep + 1);
    const placeObj = placesById.get(pid)?.data;
    if (!placeObj) {
      continue;
    }
    const derivedPa = extractPlaceAvailabilityLocal(pid, placeObj, dStr);
    if (derivedPa) {
      mergedAvailMap.set(`${derivedPa.place_id}|${derivedPa.local_date}`, derivedPa);
    }
  }
  const manualAvailSorted = [...(params.manualPlaceAvailabilities ?? [])].sort((a, b) =>
    `${a.place_id}|${a.local_date}`.localeCompare(`${b.place_id}|${b.local_date}`)
  );
  for (const mpa of manualAvailSorted) {
    mergedAvailMap.set(`${mpa.place_id}|${mpa.local_date}`, mpa);
  }
  const mergedAvailSorted = [...mergedAvailMap.values()].sort((a, b) =>
    `${a.place_id}|${a.local_date}`.localeCompare(`${b.place_id}|${b.local_date}`)
  );

  // Merge PlaceOpeningOverride (wishlist overrides + manual overrides, parity with execution_adapter.py:2203-2208)
  const activeWishlists = (params.wishlistItems ?? []).filter(
    (w) => w.data.deleted_at === null || w.data.deleted_at === undefined
  );
  const mergedOverridesMap = new Map<string, PlaceOpeningOverrideDto>();
  for (const wOv of extractWishlistOpeningOverridesLocal(activeWishlists)) {
    mergedOverridesMap.set(`${wOv.place_id}|${wOv.local_date}`, wOv);
  }
  const manualOverridesSorted = [...(params.manualOpeningOverrides ?? [])].sort((a, b) =>
    `${a.place_id}|${a.local_date}|${a.reason}`.localeCompare(
      `${b.place_id}|${b.local_date}|${b.reason}`
    )
  );
  for (const mOv of manualOverridesSorted) {
    mergedOverridesMap.set(`${mOv.place_id}|${mOv.local_date}`, mOv);
  }
  const mergedOverridesSorted = [...mergedOverridesMap.values()].sort((a, b) =>
    `${a.place_id}|${a.local_date}|${a.reason}`.localeCompare(
      `${b.place_id}|${b.local_date}|${b.reason}`
    )
  );

  // Backup candidates from BACKUP wishlist items matched to owned Places & plan legs (parity with execution_adapter.py:2210-2250)
  const legKeysByCity = new Map<string, string[]>();
  for (const lgCtx of legs) {
    const ck = normalizeCityKey(lgCtx.city_code);
    const list = legKeysByCity.get(ck) ?? [];
    list.push(lgCtx.leg_id);
    legKeysByCity.set(ck, list);
  }

  const backupCandidates: BackupCandidateDto[] = [];
  const seenBackupPlaceIds = new Set<string>();
  const sortedBackupWishlists = activeWishlists
    .filter((w) => w.data.priority === "BACKUP")
    .sort((a, b) => String(a.data.place_id ?? "").localeCompare(String(b.data.place_id ?? "")));
  for (const wl of sortedBackupWishlists) {
    const placeId = typeof wl.data.place_id === "string" ? wl.data.place_id : null;
    if (!placeId || seenBackupPlaceIds.has(placeId)) {
      continue;
    }
    const pl = placesById.get(placeId)?.data;
    if (!pl) {
      continue;
    }
    let candidateLegs: string[] = [];
    const rawAssignments = wl.data.leg_assignments;
    if (Array.isArray(rawAssignments)) {
      for (const pair of rawAssignments) {
        if (Array.isArray(pair) && typeof pair[0] === "string" && legByKey.has(pair[0]) && pair[1] !== "SCHEDULED") {
          candidateLegs.push(pair[0]);
        }
      }
    } else if (rawAssignments && typeof rawAssignments === "object") {
      for (const [lk, status] of Object.entries(rawAssignments as Record<string, unknown>)) {
        if (legByKey.has(lk) && status !== "SCHEDULED") {
          candidateLegs.push(lk);
        }
      }
    }
    if (candidateLegs.length === 0) {
      const cityKey = normalizeCityKey(String(wl.data.city_key ?? pl.city_key ?? ""));
      candidateLegs = [...(legKeysByCity.get(cityKey) ?? [])];
    }
    if (candidateLegs.length === 0) {
      continue;
    }
    const chosenLeg =
      params.preferredScopeLegId && candidateLegs.includes(params.preferredScopeLegId)
        ? params.preferredScopeLegId
        : candidateLegs[0]!;
    seenBackupPlaceIds.add(placeId);
    backupCandidates.push({
      place_id: placeId,
      title: String(pl.display_name ?? placeId),
      leg_id: chosenLeg,
      day_trip_id: null,
      location: extractPlaceGeoPoint(pl),
      suggested_duration_minutes:
        typeof pl.suggested_duration_minutes === "number" && pl.suggested_duration_minutes > 0
          ? pl.suggested_duration_minutes
          : 60,
      indoor_suitable: true,
      is_must_go: false,
    });
  }
  backupCandidates.sort((a, b) => a.place_id.localeCompare(b.place_id));

  // Deterministic availability_revision & travel_estimates_revision matching execution_adapter.py:2253-2318
  const placeRevRows = [...placesById.values()]
    .sort((a, b) => a.id.localeCompare(b.id))
    .map((p) => ({ id: p.id, version: Math.max(1, p.version) }));
  const wishlistRevRows = [...activeWishlists]
    .sort((a, b) => a.id.localeCompare(b.id))
    .map((w) => ({ id: w.id, version: Math.max(1, w.version) }));

  const availHashInputs = {
    manual_avail: manualAvailSorted.map(canonicalizePlaceAvailabilityForHash),
    manual_overrides: manualOverridesSorted.map(canonicalizeOpeningOverrideForHash),
    places: placeRevRows,
    wishlist: wishlistRevRows,
  };
  const availabilityRevision =
    availHashInputs.manual_avail.length === 0 &&
    availHashInputs.manual_overrides.length === 0 &&
    placeRevRows.length === 0 &&
    wishlistRevRows.length === 0
      ? "avail:empty"
      : `avail:${computeJcsSha256(availHashInputs).slice(0, 16)}`;

  const transitHashRows = [...rawTransits]
    .sort((a, b) => String(a.transit_key ?? "").localeCompare(String(b.transit_key ?? "")))
    .map((tr) => ({
      dur: typeof tr.estimated_duration_minutes === "number" ? tr.estimated_duration_minutes : null,
      key: String(tr.transit_key ?? ""),
      opt: typeof tr.selected_option_id === "string" ? tr.selected_option_id : null,
      status: String(tr.status ?? "UNSPECIFIED"),
    }));
  const segmentTransportInputs = [...activeItems]
    .sort((a, b) => String(a.data.item_key ?? a.id).localeCompare(String(b.data.item_key ?? b.id)))
    .filter((it) => it.data.segment_transport !== null && it.data.segment_transport !== undefined)
    .map((it) => ({
      item_key: String(it.data.item_key ?? it.id),
      transport: it.data.segment_transport,
    }));
  const travelHashInputs = {
    inter_leg_transits: transitHashRows,
    manual: manualTravelSorted.map(canonicalizeTravelEstimateForHash),
    segment_transport: segmentTransportInputs,
  };
  const travelEstimatesRevision =
    transitHashRows.length === 0 &&
    travelHashInputs.manual.length === 0 &&
    segmentTransportInputs.length === 0
      ? "travel:empty"
      : `travel:${computeJcsSha256(travelHashInputs).slice(0, 16)}`;

  const tripVer = Math.max(1, params.trip.version);
  const planRev =
    typeof planWire.plan_revision === "number" && planWire.plan_revision >= 1
      ? planWire.plan_revision
      : Math.max(1, params.plan.version);

  const sourceRevisions: SourceRevisionsDto = {
    trip_version: tripVer,
    plan_revision: planRev,
    settings_revision: tripVer,
    item_revisions: itemRevisions,
    booking_revisions: bookingRevisions,
    availability_revision: availabilityRevision,
    travel_estimates_revision: travelEstimatesRevision,
  };

  const warningSettings = canonicalizeTripAlertSettings(params.trip.alertSettings);

  return {
    trip_id: params.trip.id,
    plan_id: params.plan.id,
    trip_currency: params.trip.baseCurrency,
    source_revisions: sourceRevisions,
    legs,
    items: b1Items,
    bookings: bookingSnapshots,
    warning_settings: warningSettings,
    place_availabilities: mergedAvailSorted,
    opening_overrides: mergedOverridesSorted,
    travel_estimates: mergedTravelSorted,
    dismissals,
    backup_candidates: backupCandidates,
    tzdb_version: tzdbVersion,
    device_timezone: params.deviceTimezone ?? "UTC",
  };
}

// ---------------------------------------------------------------------------
// 2. Day-Trip Scope & Return-Window Guard (`BR-04.17` / B2 F3, F6, F7)
// ---------------------------------------------------------------------------

function resolveDayTripCutoffMinute(
  planWire: Readonly<Record<string, unknown>>,
  dayTrip: Readonly<Record<string, unknown>>
): number | null {
  let cutoff: number | null =
    typeof dayTrip.return_minute_of_day === "number" ? dayTrip.return_minute_of_day : null;
  const baseLegKey = String(dayTrip.base_leg_key ?? dayTrip.base_leg_id ?? "");
  const scheduledDay =
    typeof dayTrip.scheduled_day === "number" ? dayTrip.scheduled_day : null;
  if (baseLegKey && scheduledDay !== null) {
    for (const tr of readPlanInterLegTransits(planWire)) {
      const fromLeg = String(tr.from_leg_key ?? tr.from_leg_id ?? "");
      if (
        fromLeg === baseLegKey &&
        typeof tr.departure_day === "number" &&
        tr.departure_day === scheduledDay &&
        typeof tr.departure_minute_of_day === "number"
      ) {
        cutoff =
          cutoff === null
            ? tr.departure_minute_of_day
            : Math.min(cutoff, tr.departure_minute_of_day);
      }
    }
  }
  return cutoff;
}

export function validateDayTripScopeAndReturnWindowLocal(params: {
  readonly planWire: Readonly<Record<string, unknown>>;
  readonly legKey: string;
  readonly dayTripKey: string | null | undefined;
  readonly dayIndex: number | null | undefined;
  readonly timeBasis: string;
  readonly ianaTimezone: string;
  readonly localDate?: string | null;
  readonly localTime?: string | null;
  readonly startUtc?: string | null;
  readonly endUtc?: string | null;
  readonly durationMinutes: number;
  readonly ambiguousPolicy?: "REJECT" | "EARLIER" | "LATER";
  readonly nonexistentPolicy?: "REJECT" | "NEXT_VALID" | "SHIFT_FORWARD";
  readonly fold?: 0 | 1 | null;
}): void {
  if (!params.dayTripKey) {
    return;
  }
  const dayTrip = readPlanDayTrips(params.planWire).find(
    (dt) => String(dt.day_trip_key ?? dt.day_trip_id ?? "") === params.dayTripKey
  );
  if (!dayTrip) {
    throw new ExecutionAdapterError(
      "DAY_TRIP_NOT_FOUND",
      `Day-Trip '${params.dayTripKey}' does not exist in TripPlan.`
    );
  }
  const baseLegKey = String(dayTrip.base_leg_key ?? dayTrip.base_leg_id ?? "");
  if (baseLegKey !== params.legKey) {
    throw new ExecutionAdapterError(
      "DAY_TRIP_LEG_MISMATCH",
      `Day-Trip '${params.dayTripKey}' belongs to leg '${baseLegKey}', not '${params.legKey}'.`
    );
  }
  const scheduledDay = typeof dayTrip.scheduled_day === "number" ? dayTrip.scheduled_day : null;
  if (scheduledDay === null) {
    throw new ExecutionAdapterError(
      "DAY_TRIP_UNSCHEDULED",
      `Day-Trip '${params.dayTripKey}' must be scheduled on a specific day before attaching items.`
    );
  }
  if (params.dayIndex !== scheduledDay) {
    throw new ExecutionAdapterError(
      "DAY_TRIP_DAY_MISMATCH",
      `Day-Trip '${params.dayTripKey}' is scheduled on Day ${scheduledDay}, not Day ${String(params.dayIndex)}.`
    );
  }

  const cutoffMinute = resolveDayTripCutoffMinute(params.planWire, dayTrip);
  if (cutoffMinute === null) {
    return;
  }

  const cutoffHms = `${String(Math.floor(cutoffMinute / 60)).padStart(2, "0")}:${String(cutoffMinute % 60).padStart(2, "0")}:00`;
  const cutoffSec = cutoffMinute * 60;

  // DST-safe exact-instant evaluation when concrete UTC or FIXED_LOCAL timestamps are present
  if (params.timeBasis === "FIXED_INSTANT" && params.startUtc) {
    const startMs = parseStrictUtcIsoTs(params.startUtc, "INVALID_UTC").utc_ms;
    const endMs = params.endUtc
      ? parseStrictUtcIsoTs(params.endUtc, "INVALID_UTC").utc_ms
      : startMs + Math.max(0, params.durationMinutes) * 60_000;
    const startWall = utcMsToLocalWallPartsTs(startMs, params.ianaTimezone);
    const localDate = startWall.local_date;
    const probe = probeLocalTimeTs(localDate, cutoffHms, params.ianaTimezone);
    let cutoffMs: number | null = null;
    if (probe.status === "UNAMBIGUOUS") {
      cutoffMs = probe.candidates[0]!.utc_ms;
    } else if (probe.status === "AMBIGUOUS_LOCAL_TIME") {
      // Match confirmed fold or fail closed to earlier occurrence
      const idx = params.fold === 1 ? 1 : 0;
      cutoffMs = probe.candidates[idx]!.utc_ms;
    } else if (probe.next_valid_candidate) {
      cutoffMs = probe.next_valid_candidate.utc_ms;
    }
    if (cutoffMs !== null && endMs > cutoffMs) {
      throw new ExecutionAdapterError(
        "DAY_TRIP_RETURN_WINDOW_EXCEEDED",
        `Item ends past Day-Trip return cutoff (${cutoffHms} ${params.ianaTimezone}).`
      );
    }
    return;
  }

  if (params.timeBasis === "FIXED_LOCAL" && params.localDate && params.localTime) {
    const normTime = normalizeTimeHms(params.localTime);
    if (!normTime) {
      return;
    }
    const resolvedStart = resolveLocalTimeTs(params.localDate, normTime, params.ianaTimezone, {
      ambiguous_policy: params.ambiguousPolicy ?? "REJECT",
      nonexistent_policy: params.nonexistentPolicy ?? "REJECT",
    });
    const endMs = resolvedStart.utc_ms + Math.max(0, params.durationMinutes) * 60_000;
    const cutoffProbe = probeLocalTimeTs(params.localDate, cutoffHms, params.ianaTimezone);
    let cutoffMs: number | null = null;
    if (cutoffProbe.status === "UNAMBIGUOUS") {
      cutoffMs = cutoffProbe.candidates[0]!.utc_ms;
    } else if (cutoffProbe.status === "AMBIGUOUS_LOCAL_TIME") {
      const idx =
        params.ambiguousPolicy === "LATER" || params.fold === 1 ? 1 : 0;
      cutoffMs = cutoffProbe.candidates[idx]!.utc_ms;
    } else if (cutoffProbe.next_valid_candidate) {
      cutoffMs = cutoffProbe.next_valid_candidate.utc_ms;
    }
    if (cutoffMs !== null && endMs > cutoffMs) {
      throw new ExecutionAdapterError(
        "DAY_TRIP_RETURN_WINDOW_EXCEEDED",
        `Item ends past Day-Trip return cutoff (${cutoffHms} ${params.ianaTimezone}).`
      );
    }
    return;
  }

  // RELATIVE_DAY comparison preserving exact HH:MM:SS seconds
  const normRel = normalizeTimeHms(params.localTime);
  if (normRel) {
    const endSec = timeHmsToSeconds(normRel) + Math.max(0, params.durationMinutes) * 60;
    if (endSec > cutoffSec) {
      throw new ExecutionAdapterError(
        "DAY_TRIP_RETURN_WINDOW_EXCEEDED",
        `Item ends past Day-Trip return cutoff (${cutoffHms}).`
      );
    }
  }
}

// ---------------------------------------------------------------------------
// 3. Surviving-Visit Wishlist & Transport Budget Side-Effect Projectors
// ---------------------------------------------------------------------------

function reconcileWishlistForPlaces(params: {
  readonly placeIds: readonly string[];
  readonly survivingScheduleItems: readonly Readonly<Record<string, unknown>>[];
  readonly wishlistItems: readonly VisibleEntityOverlay[];
  readonly returnToBackup?: boolean;
}): Record<string, unknown>[] {
  const uniquePlaces = new Set(params.placeIds.filter((p) => p.length > 0));
  if (uniquePlaces.size === 0) {
    return [];
  }
  const updates: Record<string, unknown>[] = [];
  for (const wl of params.wishlistItems) {
    const pid = typeof wl.data.place_id === "string" ? wl.data.place_id : null;
    if (!pid || !uniquePlaces.has(pid)) {
      continue;
    }
    const survivingForPlace = params.survivingScheduleItems.filter(
      (si) =>
        (si.deleted_at === null || si.deleted_at === undefined) &&
        si.plan_status === "SCHEDULED" &&
        si.execution_status !== "SKIPPED" &&
        (si.place_id === pid ||
          (Array.isArray(si.child_place_ids) && si.child_place_ids.includes(pid)))
    );
    const survivingLegs = new Set(
      survivingForPlace
        .map((si) => (typeof si.leg_key === "string" ? si.leg_key : ""))
        .filter((lk) => lk.length > 0)
    );
    const hasSurvivingVisit = survivingForPlace.length > 0;
    const nextScheduleStatus = hasSurvivingVisit ? "SCHEDULED" : "UNSCHEDULED";
    const nextPriority =
      !hasSurvivingVisit && params.returnToBackup ? "BACKUP" : wl.data.priority ?? "BACKUP";

    const origLegAssignments = asRecord(wl.data.leg_assignments);
    const nextLegAssignments: Record<string, string> = {};
    let legAssignmentsChanged = false;
    for (const [lk, status] of Object.entries(origLegAssignments)) {
      const nextSt = survivingLegs.has(lk) ? "SCHEDULED" : "UNSCHEDULED";
      nextLegAssignments[lk] = nextSt;
      if (status !== nextSt) {
        legAssignmentsChanged = true;
      }
    }
    for (const lk of survivingLegs) {
      if (nextLegAssignments[lk] !== "SCHEDULED") {
        nextLegAssignments[lk] = "SCHEDULED";
        legAssignmentsChanged = true;
      }
    }

    if (
      legAssignmentsChanged ||
      wl.data.schedule_status !== nextScheduleStatus ||
      wl.data.priority !== nextPriority
    ) {
      updates.push({
        ...wl.data,
        id: wl.id,
        leg_assignments: nextLegAssignments,
        schedule_status: nextScheduleStatus,
        priority: nextPriority,
        version: wl.version + 1,
      });
    }
  }
  return updates;
}

function projectTransportSwitchBudgetEffect(params: {
  readonly budget: VisibleEntityOverlay | null;
  readonly bookings: readonly VisibleEntityOverlay[];
  readonly fromItemId: string;
  readonly toItemId: string;
  readonly newCostTripMinorStr: string | null | undefined;
  readonly plannedCostTripMinorStr?: string | null;
  readonly legKey: string;
}): Record<string, unknown> | null {
  if (!params.budget || !params.newCostTripMinorStr) {
    return null;
  }
  const newCost = parseOptionalBigIntStr(params.newCostTripMinorStr);
  if (newCost === null || newCost < 0n) {
    return null;
  }
  const plannedCost = parseOptionalBigIntStr(params.plannedCostTripMinorStr ?? null);
  const estimateKey = segmentTransportEstimateKey(params.fromItemId, params.toItemId);
  const existingEstimates = Array.isArray(params.budget.data.estimates)
    ? params.budget.data.estimates.map((e) => ({ ...asRecord(e) }))
    : [];

  let matched = false;
  const updatedEstimates = existingEstimates.map((est) => {
    const key = String(est.estimate_key ?? "");
    if (key === estimateKey) {
      matched = true;
      return {
        ...est,
        estimate_key: estimateKey,
        source_amount_minor: newCost.toString(),
        converted_trip_minor: newCost.toString(),
        is_active: true,
        included_in_main_ticket: false,
      };
    }
    return est;
  });

  // Carve out planned cost from matching local transit estimate if present (mirroring r1_2_b2_handlers.py)
  if (!matched && plannedCost !== null && plannedCost > 0n) {
    const localIdx = updatedEstimates.findIndex(
      (e) =>
        e.is_active !== false &&
        e.included_in_main_ticket !== true &&
        e.category === "LOCAL_TRANSIT" &&
        e.source_ref_id === params.legKey &&
        !String(e.estimate_key ?? "").startsWith("segtr:")
    );
    if (localIdx >= 0) {
      const target = updatedEstimates[localIdx]!;
      const curMinor = parseOptionalBigIntStr(target.converted_trip_minor) ?? 0n;
      if (curMinor > 0n) {
        const carve = curMinor < plannedCost ? curMinor : plannedCost;
        const remaining = curMinor - carve;
        updatedEstimates[localIdx] = {
          ...target,
          source_amount_minor: remaining.toString(),
          converted_trip_minor: remaining.toString(),
        };
      }
    }
  }

  if (!matched) {
    updatedEstimates.push({
      estimate_key: estimateKey,
      level: "DESTINATION_MAIN_STOP",
      source_ref_id: params.legKey,
      category: "LOCAL_TRANSIT",
      source_amount_minor: newCost.toString(),
      converted_trip_minor: newCost.toString(),
      is_active: true,
      included_in_main_ticket: false,
    });
  }

  // InitialTargetBaseline & actual_spending_total_minor are STRICTLY untouched!
  return recomputeTripBudgetWireWithCommitments({
    budget: params.budget,
    estimates: updatedEstimates,
    bookings: params.bookings.map((b) => b.data),
  });
}

// ---------------------------------------------------------------------------
// 4. R1.2-B3 Trip Lifecycle, Cancel & Boundaries Impact Mirrors (`B4-TRIP-01`)
// ---------------------------------------------------------------------------

export function applyWarningSettingsPatchLocal(params: {
  readonly current: CanonicalTripAlertSettings | null | undefined;
  readonly patch: Readonly<Record<string, unknown>>;
  readonly resetToDefaults?: boolean;
}): { readonly merged: CanonicalTripAlertSettings; readonly changedFields: readonly string[] } {
  const allowedBoolKeys = [
    "backtracking_enabled",
    "continuous_density_enabled",
    "long_travel_enabled",
    "missing_meal_enabled",
    "peak_overlap_enabled",
  ] as const;
  const allKeys = new Set<string>([
    ...allowedBoolKeys,
    "long_travel_minutes",
    "continuous_density_hours",
  ]);
  const unknown = Object.keys(params.patch).filter((k) => !allKeys.has(k));
  if (unknown.length > 0) {
    throw new ExecutionAdapterError(
      "EXTRA_FORBIDDEN",
      `Unexpected warning settings field '${unknown[0]}'.`
    );
  }
  if (params.resetToDefaults) {
    if (Object.keys(params.patch).length > 0) {
      throw new ExecutionAdapterError(
        "CONFLICTING_SETTINGS_RESET",
        "reset_to_defaults=true cannot be combined with individual field updates."
      );
    }
    return {
      merged: { ...DEFAULT_TRIP_ALERT_SETTINGS },
      changedFields: [...allKeys].sort(),
    };
  }
  if (Object.keys(params.patch).length === 0) {
    throw new ExecutionAdapterError(
      "EMPTY_SETTINGS_UPDATE",
      "Provide at least one warning setting field or reset_to_defaults=true."
    );
  }

  const merged = { ...canonicalizeTripAlertSettings(params.current) };
  const changed: string[] = [];

  if (Object.prototype.hasOwnProperty.call(params.patch, "long_travel_minutes")) {
    const raw = params.patch.long_travel_minutes;
    if (
      typeof raw !== "number" ||
      !Number.isInteger(raw) ||
      raw < MIN_LONG_TRAVEL_MINUTES ||
      raw > MAX_LONG_TRAVEL_MINUTES
    ) {
      throw new ExecutionAdapterError(
        "INVALID_WARNING_THRESHOLD",
        `long_travel_minutes must be an integer between ${MIN_LONG_TRAVEL_MINUTES} and ${MAX_LONG_TRAVEL_MINUTES}.`
      );
    }
    merged.long_travel_minutes = raw;
    changed.push("long_travel_minutes");
  }

  if (Object.prototype.hasOwnProperty.call(params.patch, "continuous_density_hours")) {
    const raw = params.patch.continuous_density_hours;
    if (
      typeof raw !== "number" ||
      !Number.isInteger(raw) ||
      raw < MIN_CONTINUOUS_DENSITY_HOURS ||
      raw > MAX_CONTINUOUS_DENSITY_HOURS
    ) {
      throw new ExecutionAdapterError(
        "INVALID_WARNING_THRESHOLD",
        `continuous_density_hours must be an integer between ${MIN_CONTINUOUS_DENSITY_HOURS} and ${MAX_CONTINUOUS_DENSITY_HOURS}.`
      );
    }
    merged.continuous_density_hours = raw;
    changed.push("continuous_density_hours");
  }

  for (const bk of allowedBoolKeys) {
    if (Object.prototype.hasOwnProperty.call(params.patch, bk)) {
      const raw = params.patch[bk];
      if (typeof raw !== "boolean") {
        throw new ExecutionAdapterError("INVALID_WARNING_SETTING", `${bk} must be a boolean.`);
      }
      merged[bk] = raw;
      changed.push(bk);
    }
  }

  return { merged, changedFields: changed.sort() };
}

export function validateManualActivateLocal(params: {
  readonly trip: VisibleTripView;
  readonly clock: ClockTrustSnapshot;
}): void {
  // BR-ST10 / B4-CLOCK-04: Fail closed offline when trusted clock anchor is missing/unverified!
  if (params.clock.anchorState !== "ANCHORED") {
    throw new ExecutionAdapterError(
      "UNVERIFIED_OFFLINE_CLOCK",
      "Cannot start trip offline without a verified server-anchored clock."
    );
  }
  if (params.trip.status !== "PLANNING") {
    throw new ExecutionAdapterError(
      "INVALID_STATE_TRANSITION",
      `Cannot manually activate a trip in '${params.trip.status}' status.`
    );
  }
  if (
    !params.trip.startAtUtc ||
    !params.trip.endAtUtc ||
    !params.trip.startTimezone ||
    !params.trip.endTimezone
  ) {
    throw new ExecutionAdapterError(
      "TRIP_DATES_REQUIRED_FOR_ACTIVATION",
      "Trip must have concrete start/end timestamps and IANA timezones before activation."
    );
  }
  validateIanaTimezoneTs(params.trip.startTimezone);
  validateIanaTimezoneTs(params.trip.endTimezone);
  const startMs = parseStrictUtcIsoTs(params.trip.startAtUtc, "INVALID_BOUNDARY_UTC").utc_ms;
  const endMs = parseStrictUtcIsoTs(params.trip.endAtUtc, "INVALID_BOUNDARY_UTC").utc_ms;
  const nowMs = parseStrictUtcIsoTs(params.clock.trustedNowUtcIso, "INVALID_NOW_UTC").utc_ms;
  if (endMs <= nowMs) {
    throw new ExecutionAdapterError(
      "TRIP_END_ALREADY_ELAPSED",
      "Trip end timestamp has already elapsed; trip cannot be activated."
    );
  }
  const earliestMs = startMs - EARLY_ACTIVATION_WINDOW_HOURS * 3_600_000;
  if (nowMs < earliestMs) {
    throw new ExecutionAdapterError(
      "ACTIVATION_WINDOW_NOT_OPEN",
      "Manual activation is allowed only within 24 hours of the planned start boundary."
    );
  }
}

export function validateManualCompleteLocal(trip: VisibleTripView): void {
  if (trip.status !== "ACTIVE") {
    throw new ExecutionAdapterError(
      "INVALID_STATE_TRANSITION",
      `Only an ACTIVE trip can be completed manually (current status: '${trip.status}').`
    );
  }
}

export function validateTripCancelStateLocal(trip: VisibleTripView): void {
  if (trip.status !== "PLANNING" && trip.status !== "ACTIVE") {
    throw new ExecutionAdapterError(
      "INVALID_STATE_TRANSITION",
      `Only PLANNING or ACTIVE trips can be cancelled (current status: '${trip.status}').`
    );
  }
}

export function validateTripArchiveLocal(trip: VisibleTripView): void {
  if (trip.status !== "COMPLETED" && trip.status !== "CANCELLED") {
    throw new ExecutionAdapterError(
      "INVALID_STATE_TRANSITION",
      `Only COMPLETED or CANCELLED trips can be archived (current status: '${trip.status}').`
    );
  }
}

export function validateTripRestoreLocal(params: {
  readonly trip: VisibleTripView;
  readonly restoreKind: "ARCHIVE" | "TRASH";
  readonly nowUtcIso?: string;
}): { readonly restoredStatus: VisibleTripView["status"] } {
  if (params.restoreKind === "ARCHIVE") {
    if (params.trip.deletedAt) {
      throw new ExecutionAdapterError(
        "INVALID_RESTORE_KIND",
        "Trip is in Trash; use restore_kind='TRASH'."
      );
    }
    if (params.trip.status !== "ARCHIVED") {
      throw new ExecutionAdapterError(
        "INVALID_STATE_TRANSITION",
        `Trip is not ARCHIVED (current status: '${params.trip.status}').`
      );
    }
    return { restoredStatus: params.trip.previousStatus ?? "COMPLETED" };
  }

  if (!params.trip.deletedAt) {
    throw new ExecutionAdapterError(
      "INVALID_RESTORE_KIND",
      "Trip is not in Trash; use restore_kind='ARCHIVE' for archived trips."
    );
  }
  if (!params.nowUtcIso) throw new ExecutionAdapterError("TRUSTED_TIME_REQUIRED", "Trash restore requires current trusted time.");
  const deletedMs = parseStrictUtcIsoTs(params.trip.deletedAt, "INVALID_DELETED_AT").utc_ms;
  const nowMs = parseStrictUtcIsoTs(params.nowUtcIso, "INVALID_NOW_UTC").utc_ms;
  const cutoffMs = deletedMs + TRASH_RECOVERY_WINDOW_DAYS * 86_400_000;
  if (nowMs > cutoffMs) {
    throw new ExecutionAdapterError(
      "TRASH_RETENTION_EXPIRED",
      "Trip exceeded the 30-day Trash recovery window."
    );
  }
  return { restoredStatus: params.trip.status };
}

/**
 * Exact byte-identical TypeScript mirror of backend `lifecycle.py:compute_cancel_impact`.
 */
export function computeCancelImpactLocal(params: {
  readonly trip: VisibleTripView;
  readonly bookings: readonly VisibleEntityOverlay[];
  readonly scheduleItems: readonly VisibleEntityOverlay[];
  readonly checklistItems: readonly VisibleEntityOverlay[];
  readonly budget: VisibleEntityOverlay | null;
  readonly nowUtcIso: string;
  readonly ruleSetVersion?: string;
}): LocalTripCancelImpact {
  validateTripCancelStateLocal(params.trip);
  const rsv = params.ruleSetVersion ?? LIFECYCLE_RULE_SET_VERSION;
  const nowMs = parseStrictUtcIsoTs(params.nowUtcIso, "INVALID_NOW_UTC").utc_ms;

  const activeBookings = [...params.bookings]
    .filter(
      (entry) =>
        (entry.data.deleted_at === null || entry.data.deleted_at === undefined) &&
        entry.data.status !== "CANCELLED"
    )
    .sort((a, b) => {
      const ka = String(a.data.booking_key ?? a.id);
      const kb = String(b.data.booking_key ?? b.id);
      return ka !== kb ? ka.localeCompare(kb) : a.id.localeCompare(b.id);
    });

  const activeHard: Record<string, unknown>[] = [];
  const activeHardIds: string[] = [];
  let anyNonRefundableOrExpired = false;
  let confirmedMinorFromBookings = 0n;
  const bookingHashRows: Record<string, unknown>[] = [];

  for (const bkEntry of activeBookings) {
    const bk = bkEntry.data;
    const convMinor = parseOptionalBigIntStr(bk.converted_trip_minor);
    if (convMinor !== null) {
      confirmedMinorFromBookings += convMinor;
    }
    const fcdIso = formatUtcClean(
      typeof bk.free_cancellation_deadline_utc === "string"
        ? bk.free_cancellation_deadline_utc
        : null
    );
    const freeExp =
      fcdIso !== null && parseStrictUtcIsoTs(fcdIso, "INVALID_FCD").utc_ms <= nowMs;
    const startUtcIso = formatUtcClean(typeof bk.start_utc === "string" ? bk.start_utc : null);
    const endUtcIso = formatUtcClean(typeof bk.end_utc === "string" ? bk.end_utc : null);
    const isHard = bk.is_hard_booking !== false;
    const status = typeof bk.status === "string" ? bk.status : "ACTIVE";
    const version = Math.max(1, bkEntry.version);

    bookingHashRows.push({
      converted_trip_minor: convMinor !== null ? convMinor.toString() : null,
      free_cancel_deadline: fcdIso,
      free_cancel_expired: freeExp,
      id: bkEntry.id,
      is_hard_booking: isHard,
      start_utc: startUtcIso,
      status,
      version,
    });

    if (isHard) {
      if (freeExp || fcdIso === null) {
        anyNonRefundableOrExpired = true;
      }
      activeHardIds.push(bkEntry.id);
      activeHard.push({
        booking_id: bkEntry.id,
        booking_key: String(bk.booking_key ?? bkEntry.id),
        title: String(bk.title ?? ""),
        target_kind: String(bk.target_kind ?? "LEG"),
        status,
        start_utc: startUtcIso,
        end_utc: endUtcIso,
        free_cancellation_deadline_utc: fcdIso,
        free_cancellation_expired: freeExp,
        converted_trip_minor: convMinor !== null ? convMinor.toString() : null,
        trip_currency:
          typeof bk.trip_currency === "string" ? bk.trip_currency : params.trip.baseCurrency,
      });
    }
  }

  const activeSchedCount = params.scheduleItems.filter(
    (si) =>
      (si.data.deleted_at === null || si.data.deleted_at === undefined) &&
      si.data.execution_status !== "DONE" &&
      si.data.execution_status !== "SKIPPED"
  ).length;

  const pendingCheckCount = params.checklistItems.filter(
    (cl) =>
      (cl.data.deleted_at === null || cl.data.deleted_at === undefined) &&
      (cl.data.status === "NOT_STARTED" || cl.data.status === "IN_PROGRESS")
  ).length;

  let confirmedTotal = confirmedMinorFromBookings;
  if (params.budget) {
    const fromBudgetCommitments = computeConfirmedBookingsMinorFromBudget(params.budget.data);
    if (fromBudgetCommitments !== null) {
      confirmedTotal = fromBudgetCommitments;
    }
  }

  const warnings: string[] = [];
  if (activeHard.length > 0) {
    warnings.push("ACTIVE_HARD_BOOKINGS_PRESENT");
    warnings.push("EXTERNAL_VENDOR_BOOKINGS_NOT_AUTO_CANCELLED");
  }
  if (anyNonRefundableOrExpired) {
    warnings.push("NON_REFUNDABLE_OR_PAST_FREE_CANCEL_BOOKINGS");
  }
  if (params.trip.status === "ACTIVE") {
    warnings.push("ACTIVE_TRIP_CANCELLATION_IS_TERMINAL");
  }
  warnings.push("PENDING_FUTURE_REMINDERS_WILL_STOP");

  const hashBasis = {
    active_schedule_item_count: activeSchedCount,
    bookings: bookingHashRows,
    confirmed_bookings_total_minor: confirmedTotal.toString(),
    current_status: params.trip.status,
    pending_checklist_count: pendingCheckCount,
    rule_set_version: rsv,
    trip_id: params.trip.id,
    trip_version: params.trip.version,
  };
  const previewInputHash = computeJcsSha256(hashBasis);

  return {
    trip_id: params.trip.id,
    trip_version: params.trip.version,
    current_status: params.trip.status,
    rule_set_version: rsv,
    active_booking_count: activeBookings.length,
    active_hard_booking_count: activeHard.length,
    active_hard_booking_ids: activeHardIds,
    active_hard_bookings: activeHard,
    active_schedule_item_count: activeSchedCount,
    pending_checklist_count: pendingCheckCount,
    confirmed_bookings_total_minor: confirmedTotal.toString(),
    trip_currency: params.trip.baseCurrency,
    requires_hard_booking_acknowledgement: activeHard.length > 0,
    warnings,
    can_apply: true,
    preview_input_hash: previewInputHash,
  };
}

function computeConfirmedBookingsMinorFromBudget(
  budgetWire: Readonly<Record<string, unknown>>
): bigint | null {
  if (
    typeof budgetWire.confirmed_bookings_minor === "string" &&
    /^-?\d+$/.test(budgetWire.confirmed_bookings_minor)
  ) {
    return BigInt(budgetWire.confirmed_bookings_minor);
  }
  if (Array.isArray(budgetWire.booking_commitments)) {
    let sum = 0n;
    for (const raw of budgetWire.booking_commitments) {
      const c = asRecord(raw);
      if (c.status === "CONFIRMED") {
        const m = parseOptionalBigIntStr(c.converted_trip_minor);
        if (m !== null) {
          sum += m;
        }
      }
    }
    return sum;
  }
  return null;
}

function resolveLocalDateTimeUtcMs(params: {
  readonly localDate: string;
  readonly localTime: string;
  readonly ianaTimezone: string;
  readonly ambiguousPolicy?: string | null;
  readonly nonexistentPolicy?: string | null;
  readonly fold?: number | null;
}): number {
  const normTime = normalizeTimeHms(params.localTime) ?? "00:00:00";
  const probe = probeLocalTimeTs(params.localDate, normTime, params.ianaTimezone);
  if (probe.status === "UNAMBIGUOUS") {
    return probe.candidates[0]!.utc_ms;
  }
  if (probe.status === "AMBIGUOUS_LOCAL_TIME") {
    const idx = params.ambiguousPolicy === "LATER" || params.fold === 1 ? 1 : 0;
    return probe.candidates[idx]!.utc_ms;
  }
  if (params.nonexistentPolicy === "SHIFT_FORWARD" && probe.shifted_after_gap_candidate) {
    return probe.shifted_after_gap_candidate.utc_ms;
  }
  if (probe.next_valid_candidate) {
    return probe.next_valid_candidate.utc_ms;
  }
  throw new ExecutionAdapterError(
    "NONEXISTENT_LOCAL_TIME",
    `Cannot resolve nonexistent local time ${params.localDate}T${normTime} in ${params.ianaTimezone}.`
  );
}

function isCompletedHistoryScheduleItem(
  item: Readonly<Record<string, unknown>>,
  endUtcMs: number | null,
  nowMs: number
): boolean {
  if (item.execution_status !== "DONE") {
    return false;
  }
  if (item.fixity === "HARD_BOOKING") {
    return endUtcMs !== null && endUtcMs <= nowMs;
  }
  return true;
}

/**
 * Exact byte-identical TypeScript mirror of backend `lifecycle.py:compute_boundaries_impact`
 * (including `ACTIVE` start immutability, B3-F2 future HardBooking protection regardless of
 * `SKIPPED`/`DONE`, settled 24h early-arrival `START` transit, settled final-leg checkout
 * `<= 12:00`, and B3-F5 immutable `DONE` history preservation).
 */
export function computeBoundariesImpactLocal(params: {
  readonly trip: VisibleTripView;
  readonly plan: VisibleEntityOverlay | null;
  readonly bookings: readonly VisibleEntityOverlay[];
  readonly scheduleItems: readonly VisibleEntityOverlay[];
  readonly lodgings: readonly VisibleEntityOverlay[];
  readonly proposed: {
    readonly start_at_utc?: string | null;
    readonly end_at_utc?: string | null;
    readonly start_timezone?: string | null;
    readonly end_timezone?: string | null;
  };
  readonly providedFields: ReadonlySet<string>;
  readonly nowUtcIso: string;
  readonly ruleSetVersion?: string;
}): LocalTripBoundariesImpact {
  const rsv = params.ruleSetVersion ?? LIFECYCLE_RULE_SET_VERSION;
  const nowMs = parseStrictUtcIsoTs(params.nowUtcIso, "INVALID_NOW_UTC").utc_ms;

  const curStartIso = formatUtcClean(params.trip.startAtUtc);
  const curEndIso = formatUtcClean(params.trip.endAtUtc);
  const curBounds: LocalTripBoundarySnapshot = {
    start_at_utc: curStartIso,
    end_at_utc: curEndIso,
    start_timezone: params.trip.startTimezone,
    end_timezone: params.trip.endTimezone,
  };

  const propStartIso = params.providedFields.has("start_at_utc")
    ? formatUtcClean(params.proposed.start_at_utc ?? null)
    : curStartIso;
  const propEndIso = params.providedFields.has("end_at_utc")
    ? formatUtcClean(params.proposed.end_at_utc ?? null)
    : curEndIso;
  const propStartTz = params.providedFields.has("start_timezone")
    ? (params.proposed.start_timezone ?? null)
    : params.trip.startTimezone;
  const propEndTz = params.providedFields.has("end_timezone")
    ? (params.proposed.end_timezone ?? null)
    : params.trip.endTimezone;

  if (propStartTz) {
    validateIanaTimezoneTs(propStartTz);
  }
  if (propEndTz) {
    validateIanaTimezoneTs(propEndTz);
  }

  const curStartMs = curStartIso ? parseStrictUtcIsoTs(curStartIso, "INVALID_UTC").utc_ms : null;
  const curEndMs = curEndIso ? parseStrictUtcIsoTs(curEndIso, "INVALID_UTC").utc_ms : null;
  const propStartMs = propStartIso ? parseStrictUtcIsoTs(propStartIso, "INVALID_UTC").utc_ms : null;
  const propEndMs = propEndIso ? parseStrictUtcIsoTs(propEndIso, "INVALID_UTC").utc_ms : null;

  if (propStartMs !== null && propEndMs !== null && propEndMs < propStartMs) {
    throw new ExecutionAdapterError(
      "INVALID_TRIP_BOUNDARY_RANGE",
      "Proposed end_at_utc must not precede start_at_utc."
    );
  }

  const propBounds: LocalTripBoundarySnapshot = {
    start_at_utc: propStartIso,
    end_at_utc: propEndIso,
    start_timezone: propStartTz,
    end_timezone: propEndTz,
  };

  const blockingReasons: string[] = [];
  if (
    params.trip.status === "COMPLETED" ||
    params.trip.status === "CANCELLED" ||
    params.trip.status === "ARCHIVED"
  ) {
    blockingReasons.push("TRIP_NOT_MUTABLE_FOR_BOUNDARIES");
  }
  if (params.trip.status === "ACTIVE") {
    const startChanged =
      (params.providedFields.has("start_at_utc") && propStartMs !== curStartMs) ||
      (params.providedFields.has("start_timezone") && propStartTz !== curBounds.start_timezone);
    if (startChanged) {
      blockingReasons.push("ACTIVE_TRIP_START_IMMUTABLE");
    }
    if (params.providedFields.has("end_at_utc") && propEndMs === null) {
      blockingReasons.push("ACTIVE_TRIP_END_REQUIRED");
    }
  }

  const isActiveShortening =
    params.trip.status === "ACTIVE" &&
    propEndMs !== null &&
    (curEndMs === null || propEndMs < curEndMs);

  const planWire = params.plan?.data ?? null;
  const legs = planWire ? readPlanLegs(planWire) : [];
  const finalLegKey =
    legs.length > 0 ? String(legs[legs.length - 1]!.leg_key ?? legs[legs.length - 1]!.leg_id ?? "") : null;
  const defaultTz = propStartTz ?? curBounds.start_timezone ?? "UTC";

  const activeBookings = [...params.bookings].filter(
    (b) =>
      (b.data.deleted_at === null || b.data.deleted_at === undefined) &&
      b.data.status !== "CANCELLED"
  );
  const activeItems = [...params.scheduleItems].filter(
    (si) => si.data.deleted_at === null || si.data.deleted_at === undefined
  );
  const activeLodgings = [...params.lodgings].filter(
    (lg) => lg.data.deleted_at === null || lg.data.deleted_at === undefined
  );

  const matById = new Map<string, Record<string, unknown>>();
  if (planWire) {
    for (const ev of readPlanMaterializedEvents(planWire)) {
      if (typeof ev.item_id === "string") {
        matById.set(ev.item_id, ev);
      }
    }
  }

  const itemsByBookingId = new Map<string, VisibleEntityOverlay[]>();
  for (const si of activeItems) {
    const bid = typeof si.data.booking_id === "string" ? si.data.booking_id : null;
    if (bid) {
      const list = itemsByBookingId.get(bid) ?? [];
      list.push(si);
      itemsByBookingId.set(bid, list);
    }
  }

  const lodgingByBookingId = new Map<string, VisibleEntityOverlay>();
  for (const lg of activeLodgings) {
    const bid = typeof lg.data.booking_id === "string" ? lg.data.booking_id : null;
    if (bid) {
      lodgingByBookingId.set(bid, lg);
    }
  }

  const protectedHbIds = new Set<string>();
  const outOfRangeHbIds = new Set<string>();
  const outOfRangeItemIds = new Set<string>();
  const ordinaryOutOfRangeItemIds = new Set<string>();
  const affectedMatIds = new Set<string>();
  const ordinaryAffectedMatIds = new Set<string>();
  const coveredItemIds = new Set<string>();
  const hbEventIds = new Set<string>();
  const preservedHistoryEventIds = new Set<string>();

  const isSettledFinalLodgingCheckout = (lg: Record<string, unknown>): boolean => {
    if (!finalLegKey || propEndMs === null) {
      return false;
    }
    if (String(lg.leg_key ?? "") !== finalLegKey) {
      return false;
    }
    const coDate = typeof lg.check_out_local_date === "string" ? lg.check_out_local_date : null;
    if (!coDate) {
      return false;
    }
    const coTz = typeof lg.iana_timezone === "string" ? lg.iana_timezone : propEndTz ?? "UTC";
    const endWall = utcMsToLocalWallPartsTs(propEndMs, coTz);
    const endLocalDate = endWall.local_date;
    if (coDate !== endLocalDate) {
      return false;
    }
    const coTime = normalizeTimeHms(lg.check_out_local_time) ?? "12:00:00";
    return timeHmsToSeconds(coTime) <= 12 * 3600;
  };

  // 1. Evaluate active HardBookings (B3-F2: SKIPPED/DONE linked items NEVER exempt future HardBookings!)
  const sortedHardBookings = activeBookings
    .filter((b) => b.data.is_hard_booking !== false)
    .sort((a, b) => {
      const ka = String(a.data.booking_key ?? a.id);
      const kb = String(b.data.booking_key ?? b.id);
      return ka !== kb ? ka.localeCompare(kb) : a.id.localeCompare(b.id);
    });

  for (const bkEntry of sortedHardBookings) {
    const bk = bkEntry.data;
    const linkedSis = itemsByBookingId.get(bkEntry.id) ?? [];
    for (const si of linkedSis) {
      coveredItemIds.add(si.id);
      hbEventIds.add(String(si.data.item_key ?? si.id));
      hbEventIds.add(si.id);
    }

    let hbStartMs: number | null = null;
    let hbEndMs: number | null = null;
    if (typeof bk.start_utc === "string") {
      hbStartMs = parseStrictUtcIsoTs(bk.start_utc, "INVALID_UTC").utc_ms;
      hbEndMs =
        typeof bk.end_utc === "string"
          ? parseStrictUtcIsoTs(bk.end_utc, "INVALID_UTC").utc_ms
          : hbStartMs;
    } else if (typeof bk.local_date === "string") {
      const tz = typeof bk.iana_timezone === "string" ? bk.iana_timezone : defaultTz;
      hbStartMs = resolveLocalDateTimeUtcMs({
        localDate: bk.local_date,
        localTime: typeof bk.local_time === "string" ? bk.local_time : "00:00:00",
        ianaTimezone: tz,
        ambiguousPolicy: typeof bk.ambiguous_policy === "string" ? bk.ambiguous_policy : null,
        nonexistentPolicy: typeof bk.nonexistent_policy === "string" ? bk.nonexistent_policy : null,
        fold: typeof bk.fold === "number" ? bk.fold : null,
      });
      const dur = typeof bk.duration_minutes === "number" ? bk.duration_minutes : 0;
      hbEndMs = hbStartMs + Math.max(0, dur) * 60_000;
    }

    const linkedLodging = lodgingByBookingId.get(bkEntry.id);
    if (hbStartMs === null && linkedLodging) {
      const lg = linkedLodging.data;
      const tz = typeof lg.iana_timezone === "string" ? lg.iana_timezone : defaultTz;
      if (typeof lg.check_in_local_date === "string" && typeof lg.check_out_local_date === "string") {
        hbStartMs = resolveLocalDateTimeUtcMs({
          localDate: lg.check_in_local_date,
          localTime: typeof lg.check_in_local_time === "string" ? lg.check_in_local_time : "15:00:00",
          ianaTimezone: tz,
        });
        hbEndMs = resolveLocalDateTimeUtcMs({
          localDate: lg.check_out_local_date,
          localTime: typeof lg.check_out_local_time === "string" ? lg.check_out_local_time : "11:00:00",
          ianaTimezone: tz,
        });
      }
    }

    // Completed past HardBooking history is preserved immutably (B3-F5).
    if (
      hbEndMs !== null &&
      hbEndMs <= nowMs &&
      linkedSis.length > 0 &&
      linkedSis.every((si) => si.data.execution_status === "DONE")
    ) {
      for (const si of linkedSis) {
        preservedHistoryEventIds.add(String(si.data.item_key ?? si.id));
        preservedHistoryEventIds.add(si.id);
      }
      continue;
    }

    const btList = planWire && Array.isArray(planWire.boundary_transits) ? planWire.boundary_transits : [];
    const matchedBt = btList
      .map((entry) => asRecord(entry))
      .find((bt) => String(bt.transit_key ?? bt.transit_id ?? "") === String(bk.target_id ?? ""));
    const isStartBoundaryTransit =
      bk.target_kind === "BOUNDARY_TRANSIT" &&
      (matchedBt
        ? String(matchedBt.boundary_kind ?? matchedBt.kind ?? "").toUpperCase() === "START"
        : String(bk.target_id ?? "").toUpperCase().includes("START"));
    const effectiveStartFloor =
      propStartMs !== null
        ? isStartBoundaryTransit
          ? propStartMs - EARLY_ARRIVAL_TOLERANCE_HOURS * 3_600_000
          : propStartMs
        : null;

    const finalLodgingOk = linkedLodging ? isSettledFinalLodgingCheckout(linkedLodging.data) : false;

    const unplacedNeedsReviewBlocks =
      isActiveShortening && bk.status === "NEEDS_REVIEW" && hbStartMs === null && hbEndMs === null;
    const exceedsEnd =
      unplacedNeedsReviewBlocks ||
      (propEndMs !== null &&
        !finalLodgingOk &&
        ((hbStartMs !== null && hbStartMs > propEndMs) ||
          (hbEndMs !== null && hbEndMs > propEndMs)));
    const precedesStart =
      effectiveStartFloor !== null && hbStartMs !== null && hbStartMs < effectiveStartFloor;

    const isFutureOrUncompleted =
      hbEndMs === null || hbEndMs > nowMs || bk.status === "NEEDS_REVIEW";
    if (isActiveShortening && exceedsEnd && isFutureOrUncompleted) {
      protectedHbIds.add(bkEntry.id);
    }
    if (exceedsEnd || precedesStart) {
      outOfRangeHbIds.add(bkEntry.id);
      for (const si of linkedSis) {
        outOfRangeItemIds.add(si.id);
      }
    }
  }

  // 2. Evaluate unlinked schedule_items (preserving DONE history B3-F5)
  const sortedItems = [...activeItems].sort((a, b) => {
    const ka = String(a.data.item_key ?? a.id);
    const kb = String(b.data.item_key ?? b.id);
    return ka !== kb ? ka.localeCompare(kb) : a.id.localeCompare(b.id);
  });

  for (const siEntry of sortedItems) {
    if (coveredItemIds.has(siEntry.id)) {
      continue;
    }
    const si = siEntry.data;
    const itemKey = String(si.item_key ?? siEntry.id);
    if (si.fixity === "HARD_BOOKING") {
      hbEventIds.add(itemKey);
      hbEventIds.add(siEntry.id);
    } else {
      if (isCompletedHistoryScheduleItem(si, null, nowMs)) {
        preservedHistoryEventIds.add(itemKey);
        preservedHistoryEventIds.add(siEntry.id);
        continue;
      }
      if (si.plan_status === "NEEDS_REVIEW" && (si.day_index === null || si.day_index === undefined)) {
        continue;
      }
    }

    let siStartMs: number | null = null;
    let siEndMs: number | null = null;
    const durMin = typeof si.duration_minutes === "number" ? si.duration_minutes : 0;

    if (typeof si.start_utc === "string") {
      siStartMs = parseStrictUtcIsoTs(si.start_utc, "INVALID_UTC").utc_ms;
      siEndMs =
        typeof si.end_utc === "string"
          ? parseStrictUtcIsoTs(si.end_utc, "INVALID_UTC").utc_ms
          : siStartMs + Math.max(0, durMin) * 60_000;
    } else if (typeof si.local_date === "string") {
      const tz = typeof si.iana_timezone === "string" ? si.iana_timezone : defaultTz;
      siStartMs = resolveLocalDateTimeUtcMs({
        localDate: si.local_date,
        localTime: typeof si.local_time === "string" ? si.local_time : "00:00:00",
        ianaTimezone: tz,
        ambiguousPolicy: typeof si.ambiguous_policy === "string" ? si.ambiguous_policy : null,
        nonexistentPolicy: typeof si.nonexistent_policy === "string" ? si.nonexistent_policy : null,
        fold: typeof si.fold === "number" ? si.fold : null,
      });
      siEndMs = siStartMs + Math.max(0, durMin) * 60_000;
    } else if (matById.has(itemKey) && typeof matById.get(itemKey)?.utc_instant === "string") {
      const ev = matById.get(itemKey)!;
      siStartMs = parseStrictUtcIsoTs(String(ev.utc_instant), "INVALID_UTC").utc_ms;
      const evDur = typeof ev.duration_minutes === "number" ? ev.duration_minutes : durMin;
      siEndMs = siStartMs + Math.max(0, evDur) * 60_000;
    } else if (typeof si.day_index === "number" && propStartMs !== null) {
      const siTz = typeof si.iana_timezone === "string" ? si.iana_timezone : defaultTz;
      const startWall = utcMsToLocalWallPartsTs(propStartMs, siTz);
      const baseDate = startWall.local_date;
      const dayDate = parseIsoDateAddDays(baseDate, Math.max(0, si.day_index - 1));
      const startMin = typeof si.start_minute === "number" ? Math.max(0, si.start_minute) : 0;
      const sHms = `${String(Math.min(23, Math.floor(startMin / 60))).padStart(2, "0")}:${String(startMin % 60).padStart(2, "0")}:00`;
      siStartMs = resolveLocalDateTimeUtcMs({
        localDate: dayDate,
        localTime: sHms,
        ianaTimezone: siTz,
      });
      const endMin = typeof si.end_minute === "number" ? si.end_minute : startMin;
      const effDur = durMin > 0 ? durMin : Math.max(0, endMin - startMin);
      siEndMs = siStartMs + effDur * 60_000;
    }

    if (isCompletedHistoryScheduleItem(si, siEndMs, nowMs)) {
      preservedHistoryEventIds.add(itemKey);
      preservedHistoryEventIds.add(siEntry.id);
      continue;
    }

    const unplacedSiBlocks =
      isActiveShortening &&
      si.fixity === "HARD_BOOKING" &&
      si.plan_status === "NEEDS_REVIEW" &&
      siStartMs === null &&
      siEndMs === null;
    const exceedsEnd =
      unplacedSiBlocks ||
      (propEndMs !== null &&
        ((siStartMs !== null && siStartMs > propEndMs) ||
          (siEndMs !== null && siEndMs > propEndMs)));
    const precedesStart = propStartMs !== null && siStartMs !== null && siStartMs < propStartMs;

    if (si.fixity === "HARD_BOOKING") {
      const isFutureOrParked =
        siEndMs === null || siEndMs > nowMs || si.plan_status === "NEEDS_REVIEW";
      if (isActiveShortening && exceedsEnd && isFutureOrParked) {
        protectedHbIds.add(itemKey);
      }
      if (exceedsEnd || precedesStart) {
        outOfRangeHbIds.add(itemKey);
        outOfRangeItemIds.add(siEntry.id);
      }
    } else if (exceedsEnd || precedesStart) {
      outOfRangeItemIds.add(siEntry.id);
      ordinaryOutOfRangeItemIds.add(siEntry.id);
    }
  }

  // 3. Evaluate unlinked TripLodgings
  let lodgingOutOfRange = false;
  for (const lgEntry of activeLodgings) {
    const lg = lgEntry.data;
    if (lg.booking_id !== null && lg.booking_id !== undefined) {
      continue;
    }
    const tz = typeof lg.iana_timezone === "string" ? lg.iana_timezone : defaultTz;
    if (typeof lg.check_in_local_date !== "string" || typeof lg.check_out_local_date !== "string") {
      continue;
    }
    const ciMs = resolveLocalDateTimeUtcMs({
      localDate: lg.check_in_local_date,
      localTime: typeof lg.check_in_local_time === "string" ? lg.check_in_local_time : "15:00:00",
      ianaTimezone: tz,
    });
    const coMs = resolveLocalDateTimeUtcMs({
      localDate: lg.check_out_local_date,
      localTime: typeof lg.check_out_local_time === "string" ? lg.check_out_local_time : "11:00:00",
      ianaTimezone: tz,
    });
    const finalOk = isSettledFinalLodgingCheckout(lg);
    const lgPrecedes = propStartMs !== null && ciMs < propStartMs;
    const lgExceeds = propEndMs !== null && !finalOk && (ciMs > propEndMs || coMs > propEndMs);
    if (lgPrecedes || lgExceeds) {
      outOfRangeItemIds.add(`lodging:${lgEntry.id}`);
      lodgingOutOfRange = true;
    }
  }
  if (lodgingOutOfRange) {
    blockingReasons.push("LODGING_OUTSIDE_TRIP_BOUNDARIES");
  }

  // 4. Evaluate materialized_events affected by boundary shifts (excluding DONE history B3-F5)
  if (planWire) {
    for (const ev of readPlanMaterializedEvents(planWire)) {
      const evId = typeof ev.item_id === "string" ? ev.item_id : "";
      if (!evId || typeof ev.utc_instant !== "string" || preservedHistoryEventIds.has(evId)) {
        continue;
      }
      const evStartMs = parseStrictUtcIsoTs(ev.utc_instant, "INVALID_UTC").utc_ms;
      const evDur = typeof ev.duration_minutes === "number" ? ev.duration_minutes : 0;
      const evEndMs = evStartMs + Math.max(0, evDur) * 60_000;
      const outStart = propStartMs !== null && evStartMs < propStartMs;
      const outEnd = propEndMs !== null && (evStartMs > propEndMs || evEndMs > propEndMs);
      if (outStart || outEnd) {
        affectedMatIds.add(evId);
        if (ev.is_hard_booking !== true && !hbEventIds.has(evId)) {
          ordinaryAffectedMatIds.add(evId);
        }
      }
    }
  }

  if (protectedHbIds.size > 0) {
    blockingReasons.push("ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING");
  }

  const blockingSorted = [...new Set(blockingReasons)].sort();
  const protectedSorted = [...protectedHbIds].sort();
  const outHbSorted = [...outOfRangeHbIds].sort();
  const outItemSorted = [...outOfRangeItemIds].sort();
  const affectedMatSorted = [...affectedMatIds].sort();
  const canApply = blockingSorted.length === 0;
  const requiresHbConfirm = canApply && outHbSorted.length > 0;
  const requiresScheduleDecision =
    canApply && (ordinaryOutOfRangeItemIds.size > 0 || ordinaryAffectedMatIds.size > 0);

  let lifecycleEffect: LocalLifecycleEffectKind = "NONE";
  if (params.trip.status === "PLANNING" || params.trip.status === "ACTIVE") {
    if (propEndMs !== null && propEndMs <= nowMs) {
      lifecycleEffect = "IMMEDIATE_CATCHUP_COMPLETED";
    } else if (params.trip.status === "PLANNING" && propStartMs !== null && propStartMs <= nowMs) {
      lifecycleEffect = "IMMEDIATE_CATCHUP_ACTIVE";
    } else if (params.trip.status === "PLANNING" && propStartMs !== null && propStartMs > nowMs) {
      lifecycleEffect = "SCHEDULE_ACTIVE";
    } else if (params.trip.status === "ACTIVE" && propEndMs !== null && propEndMs > nowMs) {
      lifecycleEffect = "SCHEDULE_COMPLETED";
    }
  }

  const planRev =
    params.plan !== null
      ? typeof params.plan.data.plan_revision === "number"
        ? params.plan.data.plan_revision
        : Math.max(1, params.plan.version)
      : null;

  const hashBasis = {
    affected_materialized_event_ids: affectedMatSorted,
    blocking_reasons: blockingSorted,
    booking_revisions: [...activeBookings]
      .sort((a, b) => a.id.localeCompare(b.id))
      .map((b) => ({
        id: b.id,
        status: String(b.data.status ?? "ACTIVE"),
        version: Math.max(1, b.version),
      })),
    current_boundaries: curBounds,
    current_status: params.trip.status,
    item_revisions: [...activeItems]
      .sort((a, b) => a.id.localeCompare(b.id))
      .map((s) => ({
        id: s.id,
        plan_status: String(s.data.plan_status ?? "SCHEDULED"),
        status: String(s.data.execution_status ?? "PLANNED"),
        version: Math.max(1, s.version),
      })),
    lodging_revisions: [...activeLodgings]
      .sort((a, b) => a.id.localeCompare(b.id))
      .map((lg) => ({ id: lg.id, version: Math.max(1, lg.version) })),
    out_of_range_hard_booking_ids: outHbSorted,
    out_of_range_schedule_item_ids: outItemSorted,
    plan_revision: planRev,
    proposed_boundaries: propBounds,
    protected_hard_booking_ids: protectedSorted,
    requires_schedule_item_decision: requiresScheduleDecision,
    rule_set_version: rsv,
    trip_id: params.trip.id,
    trip_version: params.trip.version,
  };
  const previewInputHash = computeJcsSha256(hashBasis);

  return {
    trip_id: params.trip.id,
    trip_version: params.trip.version,
    plan_id: params.plan?.id ?? null,
    plan_revision: planRev,
    current_status: params.trip.status,
    rule_set_version: rsv,
    current_boundaries: curBounds,
    proposed_boundaries: propBounds,
    can_apply: canApply,
    blocking_reasons: blockingSorted,
    protected_hard_booking_ids: protectedSorted,
    out_of_range_hard_booking_ids: outHbSorted,
    out_of_range_schedule_item_ids: outItemSorted,
    affected_materialized_event_ids: affectedMatSorted,
    requires_hard_booking_confirmation: requiresHbConfirm,
    requires_schedule_item_decision: requiresScheduleDecision,
    lifecycle_effect: lifecycleEffect,
    preview_input_hash: previewInputHash,
  };
}

// ---------------------------------------------------------------------------
// 5. Store State Loader Helper
// ---------------------------------------------------------------------------

interface LocalTripBundle {
  readonly trip: VisibleTripView;
  readonly plan: VisibleEntityOverlay | null;
  readonly budget: VisibleEntityOverlay | null;
  readonly scheduleItems: VisibleEntityOverlay[];
  readonly bookings: VisibleEntityOverlay[];
  readonly lodgings: VisibleEntityOverlay[];
  readonly checklistItems: VisibleEntityOverlay[];
  readonly wishlistItems: VisibleEntityOverlay[];
  readonly places: VisibleEntityOverlay[];
  readonly serverTzdbVersion: string | null;
}

async function loadReadyTripBundle(
  store: SyncStore,
  tripId: string,
  options?: {
    readonly tx?: EncryptedSqliteAdapter;
    readonly includeTrashed?: boolean;
  }
): Promise<LocalTripBundle> {
  const tx = options?.tx;
  const includeTrashed = options?.includeTrashed ?? false;
  await store.assertV3ReadyInTx(tx, "readTripBundle");
  const trips = includeTrashed
    ? [...(await store.listVisibleTrips(tx)), ...(await store.listTrashedTrips(tx))]
    : await store.listVisibleTrips(tx);
  const trip = trips.find((t) => t.id === tripId);
  if (!trip) {
    throw new ExecutionAdapterError("TRIP_NOT_FOUND", `Trip '${tripId}' was not found locally.`);
  }
  const [
    plan,
    budget,
    schedRes,
    bkRes,
    lgRes,
    clRes,
    wishlistItems,
    places,
    serverTzdbVersion,
  ] = await Promise.all([
    store.getTripPlanForTrip(tripId, tx),
    store.getTripBudgetForTrip(tripId, tx),
    store.listScheduleItemsForTrip(tripId, tx),
    store.listBookingsForTrip(tripId, tx),
    store.listTripLodgingsForTrip(tripId, tx),
    store.listChecklistItemsForTrip(tripId, tx),
    store.listWishlistItemsForTrip(tripId, tx),
    store.listPlaces(tx),
    store.getServerTzdbVersion(tx),
  ]);
  if (
    schedRes.availability !== "READY" ||
    bkRes.availability !== "READY" ||
    lgRes.availability !== "READY" ||
    clRes.availability !== "READY"
  ) {
    await store.assertV3ReadyInTx(tx, "loadReadyTripBundle");
  }
  return {
    trip,
    plan,
    budget,
    scheduleItems: schedRes.data ?? [],
    bookings: bkRes.data ?? [],
    lodgings: lgRes.data ?? [],
    checklistItems: clRes.data ?? [],
    wishlistItems,
    places,
    serverTzdbVersion,
  };
}

function executionBundleSourceKey(bundle: LocalTripBundle): string {
  return computeJcsSha256({ trip: bundle.trip, plan: bundle.plan?.data ?? null,
    items: bundle.scheduleItems.map(e => e.data), bookings: bundle.bookings.map(e => e.data),
    lodgings: bundle.lodgings.map(e => e.data), checklist: bundle.checklistItems.map(e => e.data),
    budget: bundle.budget?.data ?? null, places: bundle.places.map(e => e.data),
    wishlist: bundle.wishlistItems.map(e => e.data), tzdb: bundle.serverTzdbVersion });
}

function requirePlan(bundle: LocalTripBundle): VisibleEntityOverlay {
  if (!bundle.plan) {
    throw new ExecutionAdapterError(
      "TRIP_PLAN_NOT_FOUND",
      `Trip '${bundle.trip.id}' does not have an active TripPlan.`
    );
  }
  return bundle.plan;
}

// ---------------------------------------------------------------------------
// 6. Non-Mutating Local Preview Functions (Execution & Lifecycle)
// ---------------------------------------------------------------------------

export async function evaluateTripConflictsLocal(params: {
  readonly store: SyncStore;
  readonly tripId: string;
  readonly deviceTimezone?: string;
  readonly tzdbVersion?: string;
}): Promise<ScheduleConflictEvaluationDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  assertTripPlanningOrActive(bundle.trip);
  const plan = requirePlan(bundle);
  const ctx = buildLocalExecutionContext({
    trip: bundle.trip,
    plan,
    scheduleItems: bundle.scheduleItems,
    bookings: bundle.bookings,
    places: bundle.places,
    wishlistItems: bundle.wishlistItems,
    deviceTimezone: params.deviceTimezone,
    tzdbVersion: params.tzdbVersion,
    persistedServerTzdbVersion: bundle.serverTzdbVersion,
    allowUnknownTzdbForConflictCheckOnly: true,
  });
  return evaluateScheduleConflictsTs(ctx);
}

function enforceDayTripReturnWindowOnPreview<
  TPreview extends {
    readonly can_apply: boolean;
    readonly blocking_reason_codes: readonly string[];
  },
>(params: {
  readonly preview: TPreview;
  readonly planWire: Readonly<Record<string, unknown>>;
  readonly computeUpdatedItems: () => readonly ExecutionScheduleItemDto[];
}): TPreview {
  if (!params.preview.can_apply) {
    return params.preview;
  }
  const updatedItems = params.computeUpdatedItems();
  const extraCodes: string[] = [];
  for (const nextIt of updatedItems) {
    if (!nextIt.day_trip_id) {
      continue;
    }
    try {
      validateDayTripScopeAndReturnWindowLocal({
        planWire: params.planWire,
        legKey: nextIt.leg_id,
        dayTripKey: nextIt.day_trip_id,
        dayIndex: nextIt.day_index,
        timeBasis: nextIt.time_basis,
        ianaTimezone: nextIt.iana_timezone,
        localDate: nextIt.local_date ?? null,
        localTime: nextIt.local_time ?? null,
        startUtc: nextIt.start_utc ?? null,
        endUtc: nextIt.end_utc ?? null,
        durationMinutes: nextIt.duration_minutes,
        ambiguousPolicy: nextIt.ambiguous_policy,
        nonexistentPolicy: nextIt.nonexistent_policy,
        fold: nextIt.fold ?? null,
      });
    } catch (err) {
      if (err instanceof ExecutionAdapterError) {
        extraCodes.push(err.code);
      } else {
        throw err;
      }
    }
  }
  if (extraCodes.length === 0) {
    return params.preview;
  }
  return {
    ...params.preview,
    can_apply: false,
    blocking_reason_codes: [...new Set([...params.preview.blocking_reason_codes, ...extraCodes])].sort(),
  };
}

export async function previewRippleShiftLocal(params: {
  readonly store: SyncStore;
  readonly tx?: EncryptedSqliteAdapter;
  readonly tripId: string;
  readonly request: RippleShiftRequestDto;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly deviceTimezone?: string;
  readonly tzdbVersion?: string;
}): Promise<RippleShiftPreviewDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx: params.tx });
  assertTripPlanningOrActive(bundle.trip);
  const plan = requirePlan(bundle);
  const ctx = buildLocalExecutionContext({
    trip: bundle.trip,
    plan,
    scheduleItems: bundle.scheduleItems,
    bookings: bundle.bookings,
    places: bundle.places,
    wishlistItems: bundle.wishlistItems,
    manualTravelEstimates: params.manualTravelEstimates,
    manualPlaceAvailabilities: params.manualPlaceAvailabilities,
    manualOpeningOverrides: params.manualOpeningOverrides,
    deviceTimezone: params.deviceTimezone,
    tzdbVersion: params.tzdbVersion,
    persistedServerTzdbVersion: bundle.serverTzdbVersion,
  });
  const preview = previewRippleShiftTs(ctx, params.request);
  return enforceDayTripReturnWindowOnPreview({
    preview,
    planWire: plan.data,
    computeUpdatedItems: () => applyRippleShiftTs(ctx, params.request, preview).updated_context.items,
  });
}

export async function previewDisruptionRecoveryLocal(params: {
  readonly store: SyncStore;
  readonly tx?: EncryptedSqliteAdapter;
  readonly tripId: string;
  readonly request: DisruptionRecoveryRequestDto;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly deviceTimezone?: string;
  readonly tzdbVersion?: string;
}): Promise<DisruptionRecoveryPreviewDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx: params.tx });
  assertTripPlanningOrActive(bundle.trip);
  const plan = requirePlan(bundle);
  const ctx = buildLocalExecutionContext({
    trip: bundle.trip,
    plan,
    scheduleItems: bundle.scheduleItems,
    bookings: bundle.bookings,
    places: bundle.places,
    wishlistItems: bundle.wishlistItems,
    manualTravelEstimates: params.manualTravelEstimates,
    manualPlaceAvailabilities: params.manualPlaceAvailabilities,
    manualOpeningOverrides: params.manualOpeningOverrides,
    preferredScopeLegId: params.request.scope_leg_id,
    deviceTimezone: params.deviceTimezone,
    tzdbVersion: params.tzdbVersion,
    persistedServerTzdbVersion: bundle.serverTzdbVersion,
  });
  const preview = previewDisruptionRecoveryTs(ctx, params.request);
  return enforceDayTripReturnWindowOnPreview({
    preview,
    planWire: plan.data,
    computeUpdatedItems: () =>
      applyDisruptionRecoveryTs(ctx, params.request, preview).updated_context.items,
  });
}

export async function previewTransportSwitchLocal(params: {
  readonly store: SyncStore;
  readonly tx?: EncryptedSqliteAdapter;
  readonly tripId: string;
  readonly request: TransportSwitchRequestDto;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly deviceTimezone?: string;
  readonly tzdbVersion?: string;
}): Promise<TransportSwitchPreviewDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx: params.tx });
  assertTripPlanningOrActive(bundle.trip);
  const plan = requirePlan(bundle);
  const ctx = buildLocalExecutionContext({
    trip: bundle.trip,
    plan,
    scheduleItems: bundle.scheduleItems,
    bookings: bundle.bookings,
    places: bundle.places,
    wishlistItems: bundle.wishlistItems,
    manualTravelEstimates: params.manualTravelEstimates,
    manualPlaceAvailabilities: params.manualPlaceAvailabilities,
    manualOpeningOverrides: params.manualOpeningOverrides,
    deviceTimezone: params.deviceTimezone,
    tzdbVersion: params.tzdbVersion,
    persistedServerTzdbVersion: bundle.serverTzdbVersion,
  });
  return previewTransportSwitchTs(ctx, params.request);
}

export async function previewTripCancelLocal(params: {
  readonly store: SyncStore;
  readonly tx?: EncryptedSqliteAdapter;
  readonly tripId: string;
  readonly nowUtcIso: string;
}): Promise<LocalTripCancelImpact> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx: params.tx });
  return computeCancelImpactLocal({
    trip: bundle.trip,
    bookings: bundle.bookings,
    scheduleItems: bundle.scheduleItems,
    checklistItems: bundle.checklistItems,
    budget: bundle.budget,
    nowUtcIso: params.nowUtcIso,
  });
}

export async function previewTripBoundariesLocal(params: {
  readonly store: SyncStore;
  readonly tx?: EncryptedSqliteAdapter;
  readonly tripId: string;
  readonly proposed: {
    readonly start_at_utc?: string | null;
    readonly end_at_utc?: string | null;
    readonly start_timezone?: string | null;
    readonly end_timezone?: string | null;
  };
  readonly nowUtcIso: string;
}): Promise<LocalTripBoundariesImpact> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx: params.tx });
  const providedFields = new Set(Object.keys(params.proposed));
  return computeBoundariesImpactLocal({
    trip: bundle.trip,
    plan: bundle.plan,
    bookings: bundle.bookings,
    scheduleItems: bundle.scheduleItems,
    lodgings: bundle.lodgings,
    proposed: params.proposed,
    providedFields,
    nowUtcIso: params.nowUtcIso,
  });
}

// ---------------------------------------------------------------------------
// 7. All 17 R1.2-B2 Atomic Local Queue Adapters
// ---------------------------------------------------------------------------

function buildCleanPayload(raw: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (v !== undefined) {
      out[k] = v;
    }
  }
  return out;
}

export interface ScheduleCreateDraftInput {
  readonly store: SyncStore;
  readonly tripId: string;
  readonly itemId: string;
  readonly payload: Readonly<Record<string, unknown>>;
  readonly expectedSourceKey?: string;
}

function scheduleDraftSourceKey(bundle: LocalTripBundle): string {
  return computeJcsSha256({ trip: bundle.trip, plan: bundle.plan?.data ?? null,
    items: bundle.scheduleItems.map(e => e.data), bookings: bundle.bookings.map(e => e.data),
    places: bundle.places.map(e => e.data), wishlist: bundle.wishlistItems.map(e => e.data),
    tzdb: bundle.serverTzdbVersion });
}

async function prepareScheduleItemCreate(params: ScheduleCreateDraftInput,
  tx?: Parameters<SyncStore["assertV3ReadyInTx"]>[0], previewOnly = false) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);
      const sourceKey = scheduleDraftSourceKey(bundle);
      if (params.expectedSourceKey && params.expectedSourceKey !== sourceKey) {
        throw new ExecutionAdapterError("STALE_SCHEDULE_DRAFT", "The plan or place facts changed. Review this draft again.");
      }

      if (bundle.scheduleItems.length >= MAX_SCHEDULE_ITEMS_PER_TRIP) {
        throw new ExecutionAdapterError(
          "SCHEDULE_ITEM_LIMIT_EXCEEDED",
          `Trip cannot exceed ${MAX_SCHEDULE_ITEMS_PER_TRIP} schedule items.`
        );
      }
      const fixity = typeof params.payload.fixity === "string" ? params.payload.fixity : "FLEXIBLE";
      if (fixity === "HARD_BOOKING") {
        throw new ExecutionAdapterError(
          "HARD_BOOKING_PROTECTED",
          "Cannot create a HARD_BOOKING via schedule.item.create; use booking.upsert."
        );
      }
      const legKey = String(params.payload.leg_key ?? "");
      const dayIndex = typeof params.payload.day_index === "number" ? params.payload.day_index : 1;
      const timeBasis = String(params.payload.time_basis ?? "RELATIVE_DAY");
      const legs = readPlanLegs(plan.data);
      const leg = legs.find((l) => String(l.leg_key ?? l.leg_id ?? "") === legKey);
      if (!leg) {
        throw new ExecutionAdapterError("LEG_NOT_FOUND", `Leg '${legKey}' not found in TripPlan.`);
      }
      const defaultTz = String(leg.timezone ?? "UTC");
      const observedTzdb = resolveAuthoritativeTzdbVersion({
        scheduleItems: bundle.scheduleItems,
        bookings: bundle.bookings,
        planWire: plan.data,
        persistedServerTzdbVersion: bundle.serverTzdbVersion,
        allowUnknownForConflictCheckOnly: true,
      });
      const persistedTzdbForItem =
        observedTzdb === UNKNOWN_RELATIVE_ONLY_TZDB_SENTINEL ? null : observedTzdb;

      const temporal = resolveTemporalFieldsLocal({
        timeBasis,
        startUtcRaw: params.payload.start_utc,
        endUtcRaw: params.payload.end_utc,
        localDateRaw: params.payload.local_date,
        localTimeRaw: params.payload.local_time,
        ianaTimezoneRaw: params.payload.iana_timezone,
        ambiguousPolicyRaw: params.payload.ambiguous_policy,
        nonexistentPolicyRaw: params.payload.nonexistent_policy,
        durationMinutesRaw: params.payload.duration_minutes,
        defaultTimezone: defaultTz,
        tzdbVersion: persistedTzdbForItem,
      });

      validateDayTripScopeAndReturnWindowLocal({
        planWire: plan.data,
        legKey,
        dayTripKey:
          typeof params.payload.day_trip_key === "string" ? params.payload.day_trip_key : null,
        dayIndex,
        timeBasis: temporal.time_basis,
        ianaTimezone: temporal.iana_timezone,
        localDate: temporal.local_date,
        localTime: temporal.local_time,
        startUtc: temporal.start_utc,
        endUtc: temporal.end_utc,
        durationMinutes: temporal.duration_minutes,
        ambiguousPolicy: temporal.ambiguous_policy ?? undefined,
        nonexistentPolicy: temporal.nonexistent_policy ?? undefined,
        fold: temporal.fold,
      });

      const itemKey =
        typeof params.payload.item_key === "string" && params.payload.item_key.length > 0
          ? params.payload.item_key
          : params.itemId;
      const allowNeedsReview = params.payload.allow_needs_review === true;

      const proposedItemWire: Record<string, unknown> = {
        id: params.itemId,
        plan_id: plan.id,
        trip_id: params.tripId,
        scope_id: tripScopeId(params.tripId),
        item_key: itemKey,
        sort_order: bundle.scheduleItems.length,
        title: String(params.payload.title ?? ""),
        kind: String(params.payload.kind ?? "SINGLE_PLACE"),
        fixity,
        leg_key: legKey,
        day_trip_key: params.payload.day_trip_key ?? null,
        day_index: dayIndex,
        start_minute: temporal.start_minute,
        end_minute: temporal.end_minute,
        time_basis: temporal.time_basis,
        iana_timezone: temporal.iana_timezone,
        start_utc: temporal.start_utc,
        end_utc: temporal.end_utc,
        local_date: temporal.local_date,
        local_time: temporal.local_time,
        offset_seconds: temporal.offset_seconds,
        fold: temporal.fold,
        ambiguous_policy: temporal.ambiguous_policy,
        nonexistent_policy: temporal.nonexistent_policy,
        tzdb_version: temporal.tzdb_version,
        duration_minutes: temporal.duration_minutes,
        booking_id: null,
        booking_key: null,
        place_id: params.payload.place_id ?? null,
        legacy_place_key: null,
        child_place_ids: Array.isArray(params.payload.child_place_ids)
          ? params.payload.child_place_ids
          : [],
        participants: Array.isArray(params.payload.participants)
          ? params.payload.participants
          : ["owner"],
        meals_included: Array.isArray(params.payload.meals_included)
          ? params.payload.meals_included
          : [],
        is_meal: Boolean(params.payload.is_meal),
        is_must_go: Boolean(params.payload.is_must_go),
        indoor_suitable:
          typeof params.payload.indoor_suitable === "boolean" ? params.payload.indoor_suitable : null,
        dismissed_warnings: [],
        notes: typeof params.payload.notes === "string" ? params.payload.notes : "",
        segment_transport: params.payload.segment_transport ?? null,
        plan_status: "SCHEDULED",
        execution_status: "PLANNED",
        version: 1,
      };

      const proposedOverlay: VisibleEntityOverlay = {
        id: params.itemId,
        scopeId: tripScopeId(params.tripId),
        entityType: "schedule_item",
        version: 1,
        data: proposedItemWire,
        hasOptimisticStructuralOverlay: true,
        syncBadge: "Pending sync",
        hasConflict: false,
        hasTerminalFailure: false,
        pendingCount: 1,
      };

      // Live Red-conflict evaluation (BR-04.9): Yellow warnings & diagnostics never block!
      const proposedCtx = buildLocalExecutionContext({
        trip: bundle.trip,
        plan,
        scheduleItems: [...bundle.scheduleItems, proposedOverlay],
        bookings: bundle.bookings,
        places: bundle.places,
        wishlistItems: bundle.wishlistItems,
        persistedServerTzdbVersion: bundle.serverTzdbVersion,
        allowUnknownTzdbForConflictCheckOnly: true,
      });
      const conflicts = evaluateScheduleConflictsTs(proposedCtx);
      const redAffectingItem = conflicts.red_errors.filter((e) =>
        e.affected_item_ids.includes(itemKey)
      );
      if (redAffectingItem.length > 0 && !allowNeedsReview && !previewOnly) {
        throw new ExecutionAdapterError(
          "RED_CONFLICTS_REQUIRE_DECISION",
          "Schedule item creates Red conflicts; resolve them or set allow_needs_review=true.",
          {
            blockingReasons: redAffectingItem.map((r) => r.code),
            details: { conflicts },
          }
        );
      }

      const nextPlanWire = bumpPlanWireRevision(plan.data);
      if (redAffectingItem.length > 0 && allowNeedsReview) {
        proposedItemWire.plan_status = "NEEDS_REVIEW";
        const prevReviews = Array.isArray(nextPlanWire.needs_review)
          ? [...nextPlanWire.needs_review]
          : [];
        prevReviews.push({
          entry_key: `item_review:${itemKey}:${String(nextPlanWire.plan_revision)}`,
          source_kind: "SCHEDULE_ITEM",
          source_id: itemKey,
          entity_kind: "SCHEDULE_ITEM",
          entity_id: params.itemId,
          reason: redAffectingItem.map((r) => r.code).join(","),
          original_target_id: legKey,
          resolution_status: "OPEN",
          status: "OPEN",
        });
        nextPlanWire.needs_review = prevReviews;
      }

      const allSurvivingItems = [
        ...bundle.scheduleItems.map((e) => e.data),
        proposedItemWire,
      ];
      const placeIdsToReconcile: string[] = [];
      if (typeof proposedItemWire.place_id === "string") {
        placeIdsToReconcile.push(proposedItemWire.place_id);
      }
      const wishlistUpdates = reconcileWishlistForPlaces({
        placeIds: placeIdsToReconcile,
        survivingScheduleItems: allSurvivingItems,
        wishlistItems: bundle.wishlistItems,
      });

      const wirePayload = buildCleanPayload({
        ...params.payload,
        trip_id: params.tripId,
        plan_id: params.payload.plan_id ?? plan.id,
        expected_versions: params.payload.expected_versions ?? {
          plan_revision: plan.version,
        },
      });

      return {
        baseVersion: 0,
        payload: wirePayload,
        preimage: {
          baseRevision: plan.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { plan_revision: plan.version },
          optimisticEffects: {
            schedule_items: [proposedItemWire],
            trip_plan: nextPlanWire,
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
          },
        },
        extra: { conflicts, sourceKey, proposedItem: proposedItemWire },
      };
}

/** Read-only: shares temporal, identity and conflict preparation with the atomic create. */
export async function previewScheduleItemCreateOffline(params: ScheduleCreateDraftInput) {
  const prepared = await prepareScheduleItemCreate(params, undefined, true);
  return prepared.extra;
}

export async function queueScheduleItemCreateOffline(params: ScheduleCreateDraftInput & {
  readonly operationId: string;
  readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult<{ readonly conflicts: ScheduleConflictEvaluationDto }>> {
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId, commandType: "schedule.item.create", entityType: "schedule_item",
    entityId: params.itemId, scopeId: tripScopeId(params.tripId), clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: tx => prepareScheduleItemCreate(params, tx),
  });
}

export interface ScheduleUpdateDraftInput {
  readonly store: SyncStore; readonly tripId: string; readonly itemId: string;
  readonly patch: Readonly<Record<string, unknown>>; readonly allowNeedsReview?: boolean;
  readonly expectedSourceKey?: string;
}
async function prepareScheduleItemUpdate(params: ScheduleUpdateDraftInput,
  tx?: Parameters<SyncStore["assertV3ReadyInTx"]>[0], previewOnly = false) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);
      const sourceKey = scheduleDraftSourceKey(bundle);
      if (params.expectedSourceKey && params.expectedSourceKey !== sourceKey) {
        throw new ExecutionAdapterError("STALE_SCHEDULE_DRAFT", "The saved plan changed. Review this draft again.");
      }
      const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
      if (!existing) {
        throw new ExecutionAdapterError(
          "SCHEDULE_ITEM_NOT_FOUND",
          `Schedule item '${params.itemId}' not found locally.`
        );
      }

      const metadataOnlyKeys = new Set(["notes", "dismissed_warnings"]);
      const patchKeys = Object.keys(params.patch);
      if (patchKeys.length === 0) {
        throw new ExecutionAdapterError(
          "EMPTY_UPDATE",
          "schedule.item.update requires at least one patch field."
        );
      }
      const isExecutionOnlyPatch = patchKeys.every((k) => metadataOnlyKeys.has(k));
      const temporalKeys = new Set([
        "time_basis",
        "start_utc",
        "end_utc",
        "local_date",
        "local_time",
        "iana_timezone",
        "ambiguous_policy",
        "nonexistent_policy",
        "duration_minutes",
      ]);
      const structuralTimeKeys = new Set([
        "leg_key",
        "day_trip_key",
        "day_index",
        ...temporalKeys,
      ]);
      const mutatesTemporal = patchKeys.some((k) => temporalKeys.has(k));
      const mutatesTimingOrScope = patchKeys.some((k) => structuralTimeKeys.has(k));

      if (existing.data.fixity === "HARD_BOOKING" && mutatesTimingOrScope) {
        throw new ExecutionAdapterError(
          "HARD_BOOKING_PROTECTED",
          "Cannot reschedule a HARD_BOOKING item directly; update via booking.upsert."
        );
      }

      const hasPatchKey = (k: string): boolean => Object.prototype.hasOwnProperty.call(params.patch, k);
      const mergedWire: Record<string, unknown> = {
        ...existing.data,
        ...params.patch,
        id: existing.id,
        version: existing.version + 1,
      };

      const legKey = typeof mergedWire.leg_key === "string" ? mergedWire.leg_key : "";
      const dayIndex = typeof mergedWire.day_index === "number" ? mergedWire.day_index : null;
      const legs = readPlanLegs(plan.data);
      const leg = legs.find((l) => String(l.leg_key ?? l.leg_id ?? "") === legKey);
      const defaultTz = String(leg?.timezone ?? existing.data.iana_timezone ?? "UTC");

      // Recompute authoritative derived temporal fields whenever any temporal field is patched (`B4-F2`)
      if (mutatesTemporal) {
        const nextBasis = String(
          hasPatchKey("time_basis") ? params.patch.time_basis : (existing.data.time_basis ?? "RELATIVE_DAY")
        );
        const observedTzdb = resolveAuthoritativeTzdbVersion({
          scheduleItems: bundle.scheduleItems,
          bookings: bundle.bookings,
          planWire: plan.data,
          persistedServerTzdbVersion: bundle.serverTzdbVersion,
          allowUnknownForConflictCheckOnly: true,
        });
        const tzdbForItem =
          observedTzdb === UNKNOWN_RELATIVE_ONLY_TZDB_SENTINEL
            ? (typeof existing.data.tzdb_version === "string" ? existing.data.tzdb_version : null)
            : observedTzdb;

        const resolved = resolveTemporalFieldsLocal({
          timeBasis: nextBasis,
          startUtcRaw: hasPatchKey("start_utc")
            ? params.patch.start_utc
            : nextBasis === "FIXED_INSTANT"
              ? existing.data.start_utc
              : null,
          endUtcRaw: hasPatchKey("end_utc")
            ? params.patch.end_utc
            : nextBasis === "FIXED_INSTANT" && !hasPatchKey("duration_minutes")
              ? existing.data.end_utc
              : null,
          localDateRaw: hasPatchKey("local_date")
            ? params.patch.local_date
            : nextBasis === "FIXED_LOCAL"
              ? existing.data.local_date
              : null,
          localTimeRaw: hasPatchKey("local_time")
            ? params.patch.local_time
            : nextBasis !== "FIXED_INSTANT"
              ? existing.data.local_time
              : null,
          ianaTimezoneRaw: hasPatchKey("iana_timezone")
            ? params.patch.iana_timezone
            : existing.data.iana_timezone,
          ambiguousPolicyRaw: hasPatchKey("ambiguous_policy")
            ? params.patch.ambiguous_policy
            : existing.data.ambiguous_policy,
          nonexistentPolicyRaw: hasPatchKey("nonexistent_policy")
            ? params.patch.nonexistent_policy
            : existing.data.nonexistent_policy,
          durationMinutesRaw: hasPatchKey("duration_minutes")
            ? params.patch.duration_minutes
            : existing.data.duration_minutes,
          defaultTimezone: defaultTz,
          tzdbVersion: tzdbForItem,
        });

        mergedWire.time_basis = resolved.time_basis;
        mergedWire.start_utc = resolved.start_utc;
        mergedWire.end_utc = resolved.end_utc;
        mergedWire.local_date = resolved.local_date;
        mergedWire.local_time = resolved.local_time;
        mergedWire.iana_timezone = resolved.iana_timezone;
        mergedWire.offset_seconds = resolved.offset_seconds;
        mergedWire.fold = resolved.fold;
        mergedWire.ambiguous_policy = resolved.ambiguous_policy;
        mergedWire.nonexistent_policy = resolved.nonexistent_policy;
        mergedWire.tzdb_version = resolved.tzdb_version;
        mergedWire.duration_minutes = resolved.duration_minutes;
        mergedWire.start_minute = resolved.start_minute;
        mergedWire.end_minute = resolved.end_minute;
      }

      const timeBasis = String(mergedWire.time_basis ?? "RELATIVE_DAY");
      const ianaTz =
        typeof mergedWire.iana_timezone === "string"
          ? mergedWire.iana_timezone
          : defaultTz;

      if (mutatesTimingOrScope && leg) {
        validateDayTripScopeAndReturnWindowLocal({
          planWire: plan.data,
          legKey,
          dayTripKey:
            typeof mergedWire.day_trip_key === "string" ? mergedWire.day_trip_key : null,
          dayIndex,
          timeBasis,
          ianaTimezone: ianaTz,
          localDate: typeof mergedWire.local_date === "string" ? mergedWire.local_date : null,
          localTime: typeof mergedWire.local_time === "string" ? mergedWire.local_time : null,
          startUtc: typeof mergedWire.start_utc === "string" ? mergedWire.start_utc : null,
          endUtc: typeof mergedWire.end_utc === "string" ? mergedWire.end_utc : null,
          durationMinutes:
            typeof mergedWire.duration_minutes === "number" ? mergedWire.duration_minutes : 60,
          ambiguousPolicy: mergedWire.ambiguous_policy as "REJECT" | "EARLIER" | "LATER" | undefined,
          nonexistentPolicy: mergedWire.nonexistent_policy as
            | "REJECT"
            | "NEXT_VALID"
            | "SHIFT_FORWARD"
            | undefined,
          fold: mergedWire.fold === 0 || mergedWire.fold === 1 ? mergedWire.fold : null,
        });
      }

      const proposedList = bundle.scheduleItems.map((entry) =>
        entry.id === existing.id ? { ...entry, data: mergedWire, version: existing.version + 1 } : entry
      );
      const proposedCtx = buildLocalExecutionContext({
        trip: bundle.trip,
        plan,
        scheduleItems: proposedList,
        bookings: bundle.bookings,
        places: bundle.places,
        wishlistItems: bundle.wishlistItems,
        persistedServerTzdbVersion: bundle.serverTzdbVersion,
        allowUnknownTzdbForConflictCheckOnly: true,
      });
      const conflicts = evaluateScheduleConflictsTs(proposedCtx);
      const itemKey = String(mergedWire.item_key ?? existing.id);
      const redAffectingItem = conflicts.red_errors.filter((e) =>
        e.affected_item_ids.includes(itemKey)
      );

      if (!isExecutionOnlyPatch && redAffectingItem.length > 0 && !params.allowNeedsReview && !previewOnly) {
        throw new ExecutionAdapterError(
          "RED_CONFLICTS_REQUIRE_DECISION",
          "Schedule item update introduces Red conflicts; resolve or set allow_needs_review=true.",
          {
            blockingReasons: redAffectingItem.map((r) => r.code),
            details: { conflicts },
          }
        );
      }

      // B2 F5 parity: metadata-only edits (e.g. title rename) on a NEEDS_REVIEW item MUST preserve
      // NEEDS_REVIEW; only conflict-free timing/scope edits on a valid non-detached item clear it.
      if (redAffectingItem.length > 0 && params.allowNeedsReview) {
        mergedWire.plan_status = "NEEDS_REVIEW";
      } else if (
        existing.data.plan_status === "NEEDS_REVIEW" &&
        mutatesTimingOrScope &&
        leg !== undefined &&
        dayIndex !== null &&
        redAffectingItem.length === 0
      ) {
        const linkedBk =
          typeof mergedWire.booking_id === "string"
            ? bundle.bookings.find((b) => b.id === mergedWire.booking_id)
            : null;
        const bookingHealthy = !linkedBk || linkedBk.data.status === "ACTIVE";
        if (bookingHealthy) {
          mergedWire.plan_status = "SCHEDULED";
        }
      }

      const oldPlaceId = typeof existing.data.place_id === "string" ? existing.data.place_id : null;
      const newPlaceId = typeof mergedWire.place_id === "string" ? mergedWire.place_id : null;
      const wishlistUpdates = !isExecutionOnlyPatch
        ? reconcileWishlistForPlaces({
            placeIds: [oldPlaceId ?? "", newPlaceId ?? ""],
            survivingScheduleItems: proposedList.map((e) => e.data),
            wishlistItems: bundle.wishlistItems,
          })
        : [];

      const effects: ExecutionOptimisticEffects = {
        schedule_items: [mergedWire],
        ...(!isExecutionOnlyPatch ? { trip_plan: bumpPlanWireRevision(plan.data) } : {}),
        ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
      };

      const wirePayload = buildCleanPayload({
        ...params.patch,
        ...(params.allowNeedsReview !== undefined
          ? { allow_needs_review: params.allowNeedsReview }
          : {}),
        ...(!isExecutionOnlyPatch
          ? { expected_versions: { plan_revision: plan.version } }
          : {}),
      });

      return {
        baseVersion: existing.version,
        payload: wirePayload,
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { schedule_item: existing.data, plan_revision: plan.version },
          optimisticEffects: effects,
        },
        extra: { conflicts, sourceKey, proposedItem: mergedWire },
      };
}
export async function previewScheduleItemUpdateOffline(params: ScheduleUpdateDraftInput) {
  return (await prepareScheduleItemUpdate(params, undefined, true)).extra;
}
export async function queueScheduleItemUpdateOffline(params: ScheduleUpdateDraftInput & {
  readonly operationId: string; readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult<{ readonly conflicts: ScheduleConflictEvaluationDto }>> {
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId, commandType: "schedule.item.update", entityType: "schedule_item",
    entityId: params.itemId, scopeId: tripScopeId(params.tripId), clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx, prepareInTx: tx => prepareScheduleItemUpdate(params, tx),
  });
}

export async function queueScheduleItemDeleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly expectedSourceKey?: string;
  readonly itemId: string;
  readonly expectedItemData?: Readonly<Record<string,unknown>>;
  readonly returnToBackup?: boolean;
  readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.item.delete",
    entityType: "schedule_item",
    entityId: params.itemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareScheduleItemDeleteOffline(params, tx),
  });
}

async function prepareScheduleItemDeleteOffline(params: Parameters<typeof queueScheduleItemDeleteOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);
      const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
      if (existing && params.expectedItemData && canonicalizeJson(existing.data) !== canonicalizeJson(params.expectedItemData)) {
        throw new ExecutionAdapterError("STALE_SCHEDULE_DRAFT", "This activity changed. Review its current saved details first.");
      }
      if (!existing) {
        throw new ExecutionAdapterError(
          "SCHEDULE_ITEM_NOT_FOUND",
          `Schedule item '${params.itemId}' not found locally.`
        );
      }
      if (existing.data.fixity === "HARD_BOOKING") {
        throw new ExecutionAdapterError(
          "HARD_BOOKING_PROTECTED",
          "Cannot delete a HARD_BOOKING schedule item directly; cancel via booking.cancel."
        );
      }
      const returnToBackup = params.returnToBackup ?? true;
      const surviving = bundle.scheduleItems
        .filter((s) => s.id !== existing.id)
        .map((s) => s.data);
      const placeId = typeof existing.data.place_id === "string" ? existing.data.place_id : "";
      const wishlistUpdates = reconcileWishlistForPlaces({
        placeIds: [placeId],
        survivingScheduleItems: surviving,
        wishlistItems: bundle.wishlistItems,
        returnToBackup,
      });

      return {
        baseVersion: existing.version,
        payload: {
          return_to_backup: returnToBackup,
          expected_versions: { plan_revision: plan.version },
        },
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { schedule_item: existing.data, plan_revision: plan.version },
          optimisticEffects: {
            deleted_schedule_item_ids: [existing.id],
            trip_plan: bumpPlanWireRevision(plan.data),
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
          },
        },
      };
}


export async function queueScheduleItemSetStatusOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly itemId: string;
  readonly executionStatus: "PLANNED" | "DONE" | "SKIPPED";
  readonly returnToBackup?: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const returnToBackup = params.returnToBackup ?? false;
  if (returnToBackup && params.executionStatus !== "SKIPPED") {
    throw new ExecutionAdapterError(
      "INVALID_RETURN_TO_BACKUP",
      "return_to_backup is only permitted when execution_status is SKIPPED."
    );
  }

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.item.set_status",
    entityType: "schedule_item",
    entityId: params.itemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareScheduleItemSetStatusOffline(params, tx),
  });
}

async function prepareScheduleItemSetStatusOffline(params: Parameters<typeof queueScheduleItemSetStatusOffline>[0], tx?: EncryptedSqliteAdapter) {
      const returnToBackup = params.returnToBackup ?? false;
      if (returnToBackup && params.executionStatus !== "SKIPPED") throw new ExecutionAdapterError("INVALID_RETURN_TO_BACKUP", "Only a skipped activity may return to Backup.");
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
      if (!existing) {
        throw new ExecutionAdapterError(
          "SCHEDULE_ITEM_NOT_FOUND",
          `Schedule item '${params.itemId}' not found locally.`
        );
      }

      const updatedWire: Record<string, unknown> = {
        ...existing.data,
        id: existing.id,
        execution_status: params.executionStatus,
        version: existing.version + 1,
      };
      const surviving = bundle.scheduleItems.map((s) =>
        s.id === existing.id ? updatedWire : s.data
      );
      const placeId = typeof existing.data.place_id === "string" ? existing.data.place_id : "";
      const wishlistUpdates = returnToBackup
        ? reconcileWishlistForPlaces({
            placeIds: [placeId],
            survivingScheduleItems: surviving,
            wishlistItems: bundle.wishlistItems,
            returnToBackup: true,
          })
        : [];

      // Execution-only status update: does NOT bump trip_plan.plan_revision!
      return {
        baseVersion: existing.version,
        payload: {
          execution_status: params.executionStatus,
          ...(returnToBackup ? { return_to_backup: true } : {}),
        },
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { schedule_item: existing.data },
          optimisticEffects: {
            schedule_items: [updatedWire],
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
          },
        },
      };
}


export async function queueScheduleItemPinToggleOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly itemId: string;
  readonly expectedItemData?: Readonly<Record<string,unknown>>;
  readonly pinned: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.item.pin_toggle",
    entityType: "schedule_item",
    entityId: params.itemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareScheduleItemPinToggleOffline(params, tx),
  });
}

async function prepareScheduleItemPinToggleOffline(params: Parameters<typeof queueScheduleItemPinToggleOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);
      const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
      if (existing && params.expectedItemData && canonicalizeJson(existing.data) !== canonicalizeJson(params.expectedItemData)) {
        throw new ExecutionAdapterError("STALE_SCHEDULE_DRAFT", "This activity changed. Review its current saved details first.");
      }
      if (!existing) {
        throw new ExecutionAdapterError(
          "SCHEDULE_ITEM_NOT_FOUND",
          `Schedule item '${params.itemId}' not found locally.`
        );
      }
      if (existing.data.fixity === "HARD_BOOKING") {
        throw new ExecutionAdapterError(
          "HARD_BOOKING_PROTECTED",
          "Cannot toggle pin fixity on a HARD_BOOKING item."
        );
      }
      const nextFixity = params.pinned ? "PINNED" : "FLEXIBLE";
      const updatedWire: Record<string, unknown> = {
        ...existing.data,
        id: existing.id,
        fixity: nextFixity,
        version: existing.version + 1,
      };
      return {
        baseVersion: existing.version,
        payload: {
          pinned: params.pinned,
          expected_versions: { plan_revision: plan.version },
        },
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { schedule_item: existing.data, plan_revision: plan.version },
          optimisticEffects: {
            schedule_items: [updatedWire],
            trip_plan: bumpPlanWireRevision(plan.data),
          },
        },
      };
}


/**
 * Exact TypeScript mirror of backend `execution_adapter.py:apply_b1_context_to_stored_items`
 * (`B4-F2`). Resolves authoritative derived `start_utc`, `end_utc`, `offset_seconds`, `fold`,
 * `start_minute`, `end_minute`, and `tzdb_version` for `FIXED_LOCAL` items via
 * `resolveExecutionItemTs`, preserves confirmed `FIXED_INSTANT` timestamps, keeps `RELATIVE_DAY`
 * undated, and emits ONLY items whose persisted fields actually changed.
 */
function projectMutatedB1ItemsToWire(params: {
  readonly originalItems: readonly VisibleEntityOverlay[];
  readonly updatedB1Items: readonly ExecutionScheduleItemDto[];
  readonly bookings: readonly BookingSnapshotDto[];
  readonly tzdbVersion: string;
}): Record<string, unknown>[] {
  const origByKey = new Map<string, VisibleEntityOverlay>();
  for (const item of params.originalItems) {
    origByKey.set(String(item.data.item_key ?? item.id), item);
  }
  const bookingById = new Map<string, BookingSnapshotDto>();
  for (const bk of params.bookings) {
    bookingById.set(bk.booking_id, bk);
  }

  const mutated: Record<string, unknown>[] = [];
  for (const nextB1 of params.updatedB1Items) {
    const orig = origByKey.get(nextB1.item_id);
    if (!orig) {
      continue;
    }

    const resolved = resolveExecutionItemTs(nextB1, bookingById);
    let newLocalDate: string | null = null;
    let newLocalTime: string | null = null;
    let newStartUtc: string | null = null;
    let newEndUtc: string | null = null;
    let newOffset: number | null =
      typeof nextB1.offset_at_confirmation_seconds === "number"
        ? nextB1.offset_at_confirmation_seconds
        : typeof orig.data.offset_seconds === "number"
          ? orig.data.offset_seconds
          : null;
    let newFold: 0 | 1 | null =
      nextB1.fold === 0 || nextB1.fold === 1
        ? nextB1.fold
        : orig.data.fold === 0 || orig.data.fold === 1
          ? orig.data.fold
          : null;
    let newTzdb: string | null =
      typeof nextB1.tzdb_version === "string"
        ? nextB1.tzdb_version
        : typeof orig.data.tzdb_version === "string"
          ? orig.data.tzdb_version
          : null;

    if (nextB1.time_basis === "FIXED_INSTANT") {
      newStartUtc = resolved.start_utc_iso;
      newEndUtc = resolved.end_utc_iso;
      newLocalDate =
        nextB1.original_local_date ??
        (typeof orig.data.local_date === "string" ? orig.data.local_date : null);
      newLocalTime =
        normalizeTimeHms(nextB1.original_local_time) ??
        normalizeTimeHms(orig.data.local_time);
    } else if (nextB1.time_basis === "FIXED_LOCAL") {
      newLocalDate = nextB1.local_date ?? null;
      newLocalTime = normalizeTimeHms(nextB1.local_time);
      newStartUtc = resolved.start_utc_iso;
      newEndUtc = resolved.end_utc_iso;
      if (typeof resolved.offset_seconds === "number") {
        newOffset = resolved.offset_seconds;
      }
      if (resolved.fold === 0 || resolved.fold === 1) {
        newFold = resolved.fold;
      }
      newTzdb =
        typeof nextB1.tzdb_version === "string" && nextB1.tzdb_version.length > 0
          ? nextB1.tzdb_version
          : params.tzdbVersion;
    } else {
      newLocalDate = null;
      newStartUtc = null;
      newEndUtc = null;
      newOffset = null;
      newFold = null;
      newTzdb = null;
      newLocalTime = normalizeTimeHms(nextB1.local_time);
    }

    const fallbackStartMin =
      typeof orig.data.start_minute === "number"
        ? Math.max(0, Math.min(1439, orig.data.start_minute))
        : 540;
    let newStartMin = fallbackStartMin;
    if (newLocalTime) {
      const [hhStr, mmStr] = newLocalTime.split(":");
      newStartMin = Number.parseInt(hhStr ?? "0", 10) * 60 + Number.parseInt(mmStr ?? "0", 10);
    }
    const newEndMin = Math.min(2880, Math.max(newStartMin + 1, newStartMin + nextB1.duration_minutes));

    const newDayTripKey =
      orig.data.day_trip_key !== null &&
      orig.data.day_trip_key !== undefined &&
      nextB1.day_index !== orig.data.day_index
        ? null
        : (orig.data.day_trip_key ?? null);

    let newSegmentTransport = orig.data.segment_transport ?? null;
    if (nextB1.incoming_transport_mode) {
      const currSt =
        orig.data.segment_transport && typeof orig.data.segment_transport === "object"
          ? (orig.data.segment_transport as Record<string, unknown>)
          : null;
      if (!currSt || currSt.mode !== nextB1.incoming_transport_mode) {
        newSegmentTransport = {
          ...(currSt ?? {}),
          mode: nextB1.incoming_transport_mode,
        };
      }
    }

    const candidateFields: Record<string, unknown> = {
      ...orig.data,
      id: orig.id,
      title: nextB1.title,
      kind: nextB1.kind,
      plan_status: nextB1.schedule_status ?? orig.data.plan_status ?? "SCHEDULED",
      execution_status: nextB1.execution_status ?? orig.data.execution_status ?? "PLANNED",
      day_trip_key: newDayTripKey,
      day_index: nextB1.day_index,
      start_minute: newStartMin,
      end_minute: newEndMin,
      time_basis: nextB1.time_basis,
      start_utc: newStartUtc,
      end_utc: newEndUtc,
      local_date: newLocalDate,
      local_time: newLocalTime,
      iana_timezone: nextB1.iana_timezone,
      offset_seconds: newOffset,
      fold: newFold,
      ambiguous_policy: nextB1.ambiguous_policy ?? orig.data.ambiguous_policy ?? null,
      nonexistent_policy: nextB1.nonexistent_policy ?? orig.data.nonexistent_policy ?? null,
      tzdb_version: newTzdb,
      duration_minutes: nextB1.duration_minutes,
      place_id: nextB1.place_id ?? null,
      is_must_go: nextB1.is_must_go ?? Boolean(orig.data.is_must_go),
      indoor_suitable:
        nextB1.indoor_suitable !== undefined
          ? nextB1.indoor_suitable
          : (orig.data.indoor_suitable ?? null),
      segment_transport: newSegmentTransport,
    };

    const origCompare: Record<string, unknown> = {
      ...orig.data,
      id: orig.id,
      start_utc: typeof orig.data.start_utc === "string" ? formatUtcClean(orig.data.start_utc) : null,
      end_utc: typeof orig.data.end_utc === "string" ? formatUtcClean(orig.data.end_utc) : null,
      local_time: normalizeTimeHms(orig.data.local_time),
      ambiguous_policy:
        orig.data.ambiguous_policy ??
        (nextB1.time_basis === "FIXED_LOCAL" ? "REJECT" : null),
      nonexistent_policy:
        orig.data.nonexistent_policy ??
        (nextB1.time_basis === "FIXED_LOCAL" ? "REJECT" : null),
    };
    const nextCompare: Record<string, unknown> = {
      ...candidateFields,
      version: orig.data.version ?? orig.version,
    };

    if (canonicalizeJson(origCompare) !== canonicalizeJson(nextCompare)) {
      mutated.push({
        ...candidateFields,
        version: orig.version + 1,
      });
    }
  }
  return mutated;
}

export async function queueRippleShiftApplyOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly expectedSourceKey?: string;
  readonly request: RippleShiftRequestDto;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly tzdbVersion?: string;
  readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult<{ readonly preview: RippleShiftPreviewDto }>> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.ripple_shift.apply",
    entityType: "trip_plan",
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareRippleShiftApplyOffline(params, tx),
  });
}

async function prepareRippleShiftApplyOffline(params: Parameters<typeof queueRippleShiftApplyOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);

      const ctx = buildLocalExecutionContext({
        trip: bundle.trip,
        plan,
        scheduleItems: bundle.scheduleItems,
        bookings: bundle.bookings,
        places: bundle.places,
        wishlistItems: bundle.wishlistItems,
        manualTravelEstimates: params.manualTravelEstimates,
        manualPlaceAvailabilities: params.manualPlaceAvailabilities,
        manualOpeningOverrides: params.manualOpeningOverrides,
        tzdbVersion: params.tzdbVersion,
        persistedServerTzdbVersion: bundle.serverTzdbVersion,
      });
      const preview = previewRippleShiftTs(ctx, params.request);
      if (
        params.expectedPreviewInputHash &&
        params.expectedPreviewInputHash !== preview.preview_input_hash
      ) {
        throw new ExecutionAdapterError(
          "PREVIEW_HASH_MISMATCH",
          "Local Ripple Shift preview is stale; re-preview required before Apply."
        );
      }
      if (!preview.can_apply) {
        throw new ExecutionAdapterError(
          preview.blocking_reason_codes[0] ?? "DECISION_REQUIRED",
          "Ripple Shift preview has unresolved blocking reasons.",
          { blockingReasons: preview.blocking_reason_codes, details: { preview } }
        );
      }
      const applied = applyRippleShiftTs(ctx, params.request, preview);
      // Enforce Day-Trip return window on every shifted item (B2 F3 parity)
      for (const nextIt of applied.updated_context.items) {
        if (nextIt.day_trip_id) {
          validateDayTripScopeAndReturnWindowLocal({
            planWire: plan.data,
            legKey: nextIt.leg_id,
            dayTripKey: nextIt.day_trip_id,
            dayIndex: nextIt.day_index,
            timeBasis: nextIt.time_basis,
            ianaTimezone: nextIt.iana_timezone,
            localDate: nextIt.local_date ?? null,
            localTime: nextIt.local_time ?? null,
            startUtc: nextIt.start_utc ?? null,
            endUtc: nextIt.end_utc ?? null,
            durationMinutes: nextIt.duration_minutes,
            ambiguousPolicy: nextIt.ambiguous_policy,
            nonexistentPolicy: nextIt.nonexistent_policy,
            fold: nextIt.fold ?? null,
          });
        }
      }

      const mutatedItems = projectMutatedB1ItemsToWire({
        originalItems: bundle.scheduleItems,
        updatedB1Items: applied.updated_context.items,
        bookings: applied.updated_context.bookings ?? [],
        tzdbVersion: ctx.tzdb_version,
      });
      const backupReturnPlaces = applied.proposed_effects
        .filter((e) => e.effect_type === "BACKUP_RETURN" && typeof e.details.place_id === "string")
        .map((e) => String(e.details.place_id));
      const nextScheduleList = bundle.scheduleItems.map(
        (orig) => mutatedItems.find((m) => m.id === orig.id) ?? orig.data
      );
      const wishlistUpdates = reconcileWishlistForPlaces({
        placeIds: backupReturnPlaces,
        survivingScheduleItems: nextScheduleList,
        wishlistItems: bundle.wishlistItems,
        returnToBackup: true,
      });

      const wirePayload = buildCleanPayload({
        preview_input_hash: preview.preview_input_hash,
        rule_set_version: EXECUTION_RULE_SET_VERSION,
        ...(params.previewToken ? { preview_token: params.previewToken } : {}),
        request: params.request as unknown as Record<string, unknown>,
        ...(params.manualTravelEstimates?.length
          ? { manual_travel_estimates: params.manualTravelEstimates }
          : {}),
        ...(params.manualPlaceAvailabilities?.length
          ? { manual_place_availabilities: params.manualPlaceAvailabilities }
          : {}),
        ...(params.manualOpeningOverrides?.length
          ? { manual_opening_overrides: params.manualOpeningOverrides }
          : {}),
        expected_versions: { trip_version: Math.max(1, bundle.trip.version) },
      });

      return {
        entityId: plan.id,
        baseVersion: plan.version,
        payload: wirePayload,
        preimage: {
          baseRevision: plan.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: preview.preview_input_hash,
          preImage: {
            trip_plan: plan.data,
            schedule_items: bundle.scheduleItems.map((s) => s.data),
          },
          optimisticEffects: {
            trip_plan: bumpPlanWireRevision(plan.data),
            schedule_items: mutatedItems,
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
          },
        },
        extra: { preview },
      };
}


export async function queueDisruptionApplyOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly request: DisruptionRecoveryRequestDto;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly tzdbVersion?: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly preview: DisruptionRecoveryPreviewDto }>> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.disruption.apply",
    entityType: "trip_plan",
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareDisruptionApplyOffline(params, tx),
  });
}

async function prepareDisruptionApplyOffline(params: Parameters<typeof queueDisruptionApplyOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);

      const ctx = buildLocalExecutionContext({
        trip: bundle.trip,
        plan,
        scheduleItems: bundle.scheduleItems,
        bookings: bundle.bookings,
        places: bundle.places,
        wishlistItems: bundle.wishlistItems,
        manualTravelEstimates: params.manualTravelEstimates,
        manualPlaceAvailabilities: params.manualPlaceAvailabilities,
        manualOpeningOverrides: params.manualOpeningOverrides,
        preferredScopeLegId: params.request.scope_leg_id,
        tzdbVersion: params.tzdbVersion,
        persistedServerTzdbVersion: bundle.serverTzdbVersion,
      });
      const preview = previewDisruptionRecoveryTs(ctx, params.request);
      if (
        params.expectedPreviewInputHash &&
        params.expectedPreviewInputHash !== preview.preview_input_hash
      ) {
        throw new ExecutionAdapterError(
          "PREVIEW_HASH_MISMATCH",
          "Local Disruption Recovery preview is stale; re-preview required before Apply."
        );
      }
      if (!preview.can_apply) {
        throw new ExecutionAdapterError(
          preview.blocking_reason_codes[0] ?? "DECISION_REQUIRED",
          "Disruption Recovery preview has unresolved blocking reasons.",
          { blockingReasons: preview.blocking_reason_codes, details: { preview } }
        );
      }
      const applied = applyDisruptionRecoveryTs(ctx, params.request, preview);
      for (const nextIt of applied.updated_context.items) {
        if (nextIt.day_trip_id) {
          validateDayTripScopeAndReturnWindowLocal({
            planWire: plan.data,
            legKey: nextIt.leg_id,
            dayTripKey: nextIt.day_trip_id,
            dayIndex: nextIt.day_index,
            timeBasis: nextIt.time_basis,
            ianaTimezone: nextIt.iana_timezone,
            localDate: nextIt.local_date ?? null,
            localTime: nextIt.local_time ?? null,
            startUtc: nextIt.start_utc ?? null,
            endUtc: nextIt.end_utc ?? null,
            durationMinutes: nextIt.duration_minutes,
            ambiguousPolicy: nextIt.ambiguous_policy,
            nonexistentPolicy: nextIt.nonexistent_policy,
            fold: nextIt.fold ?? null,
          });
        }
      }
      const mutatedItems = projectMutatedB1ItemsToWire({
        originalItems: bundle.scheduleItems,
        updatedB1Items: applied.updated_context.items,
        bookings: applied.updated_context.bookings ?? [],
        tzdbVersion: ctx.tzdb_version,
      });
      const touchedPlaces: string[] = [];
      let returnedToBackup = false;
      for (const eff of applied.proposed_effects) {
        if (eff.effect_type === "BACKUP_RETURN" || eff.effect_type === "BACKUP_SWAP") {
          if (eff.effect_type === "BACKUP_RETURN") {
            returnedToBackup = true;
          }
          if (typeof eff.details.place_id === "string") {
            touchedPlaces.push(eff.details.place_id);
          }
          if (typeof eff.details.replacement_place_id === "string") {
            touchedPlaces.push(eff.details.replacement_place_id);
          }
        }
      }
      const nextScheduleList = bundle.scheduleItems.map(
        (orig) => mutatedItems.find((m) => m.id === orig.id) ?? orig.data
      );
      const wishlistUpdates = reconcileWishlistForPlaces({
        placeIds: touchedPlaces,
        survivingScheduleItems: nextScheduleList,
        wishlistItems: bundle.wishlistItems,
        returnToBackup: returnedToBackup,
      });

      const wirePayload = buildCleanPayload({
        preview_input_hash: preview.preview_input_hash,
        rule_set_version: EXECUTION_RULE_SET_VERSION,
        ...(params.previewToken ? { preview_token: params.previewToken } : {}),
        request: params.request as unknown as Record<string, unknown>,
        ...(params.manualTravelEstimates?.length
          ? { manual_travel_estimates: params.manualTravelEstimates }
          : {}),
        ...(params.manualPlaceAvailabilities?.length
          ? { manual_place_availabilities: params.manualPlaceAvailabilities }
          : {}),
        ...(params.manualOpeningOverrides?.length
          ? { manual_opening_overrides: params.manualOpeningOverrides }
          : {}),
        expected_versions: { trip_version: Math.max(1, bundle.trip.version) },
      });

      return {
        entityId: plan.id,
        baseVersion: plan.version,
        payload: wirePayload,
        preimage: {
          baseRevision: plan.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: preview.preview_input_hash,
          preImage: {
            trip_plan: plan.data,
            schedule_items: bundle.scheduleItems.map((s) => s.data),
          },
          optimisticEffects: {
            trip_plan: bumpPlanWireRevision(plan.data),
            schedule_items: mutatedItems,
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
          },
        },
        extra: { preview },
      };
}


export async function queueTransportSwitchOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly request: TransportSwitchRequestDto;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly tzdbVersion?: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly preview: TransportSwitchPreviewDto }>> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.transport.switch",
    entityType: "trip_plan",
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTransportSwitchOffline(params, tx),
  });
}

async function prepareTransportSwitchOffline(params: Parameters<typeof queueTransportSwitchOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);

      const ctx = buildLocalExecutionContext({
        trip: bundle.trip,
        plan,
        scheduleItems: bundle.scheduleItems,
        bookings: bundle.bookings,
        places: bundle.places,
        wishlistItems: bundle.wishlistItems,
        manualTravelEstimates: params.manualTravelEstimates,
        manualPlaceAvailabilities: params.manualPlaceAvailabilities,
        manualOpeningOverrides: params.manualOpeningOverrides,
        tzdbVersion: params.tzdbVersion,
        persistedServerTzdbVersion: bundle.serverTzdbVersion,
      });
      const preview = previewTransportSwitchTs(ctx, params.request);
      if (
        params.expectedPreviewInputHash &&
        params.expectedPreviewInputHash !== preview.preview_input_hash
      ) {
        throw new ExecutionAdapterError(
          "PREVIEW_HASH_MISMATCH",
          "Local Transport Switch preview is stale; re-preview required before Apply."
        );
      }
      if (!preview.can_apply) {
        throw new ExecutionAdapterError(
          preview.blocking_reason_codes[0] ?? "DECISION_REQUIRED",
          "Transport Switch preview has unresolved blocking reasons.",
          { blockingReasons: preview.blocking_reason_codes, details: { preview } }
        );
      }
      const applied = applyTransportSwitchTs(ctx, params.request, preview);
      const mutatedItems = projectMutatedB1ItemsToWire({
        originalItems: bundle.scheduleItems,
        updatedB1Items: applied.updated_context.items,
        bookings: applied.updated_context.bookings ?? [],
        tzdbVersion: ctx.tzdb_version,
      });

      // Apply segment_transport update on to_item_id
      const toItemOrig = bundle.scheduleItems.find(
        (s) => String(s.data.item_key ?? s.id) === preview.to_item_id || s.id === preview.to_item_id
      );
      if (toItemOrig) {
        const existingMut = mutatedItems.find((m) => m.id === toItemOrig.id);
        const segPayload = {
          mode: preview.new_mode,
          from_item_id: preview.from_item_id,
          duration_minutes: preview.new_duration_minutes,
          cost_minor: preview.new_cost_trip_minor_str,
          cost_currency: preview.trip_currency,
        };
        if (existingMut) {
          existingMut.segment_transport = segPayload;
        } else {
          mutatedItems.push({
            ...toItemOrig.data,
            id: toItemOrig.id,
            segment_transport: segPayload,
            version: toItemOrig.version + 1,
          });
        }
      }

      // Booking detach to NEEDS_REVIEW (NEVER auto-cancelling external booking!)
      const detachedBookings: Record<string, unknown>[] = [];
      for (const eff of applied.proposed_effects) {
        if (eff.effect_type === "BOOKING_DETACH_INTENT" && typeof eff.details.booking_id === "string") {
          const bk = bundle.bookings.find(
            (b) =>
              b.id === eff.details.booking_id ||
              String(b.data.booking_key ?? "") === eff.details.booking_id
          );
          if (bk) {
            detachedBookings.push({
              ...bk.data,
              id: bk.id,
              status: "NEEDS_REVIEW",
              version: bk.version + 1,
            });
          }
        }
      }

      // B2 F2 BUDGET_COST_IMPACT optimistic projection (only when new_cost_trip_minor_str is known!)
      const budgetEffect = applied.proposed_effects.find(
        (e) => e.effect_type === "BUDGET_COST_IMPACT"
      );
      const targetLegKey = String(toItemOrig?.data.leg_key ?? ctx.legs[0]?.leg_id ?? "");
      const updatedBudget = budgetEffect
        ? projectTransportSwitchBudgetEffect({
            budget: bundle.budget,
            bookings: bundle.bookings,
            fromItemId: preview.from_item_id,
            toItemId: preview.to_item_id,
            newCostTripMinorStr: preview.new_cost_trip_minor_str,
            plannedCostTripMinorStr: preview.planned_cost_trip_minor_str,
            legKey: targetLegKey,
          })
        : null;

      const wirePayload = buildCleanPayload({
        preview_input_hash: preview.preview_input_hash,
        rule_set_version: EXECUTION_RULE_SET_VERSION,
        ...(params.previewToken ? { preview_token: params.previewToken } : {}),
        request: params.request as unknown as Record<string, unknown>,
        ...(params.manualTravelEstimates?.length
          ? { manual_travel_estimates: params.manualTravelEstimates }
          : {}),
        ...(params.manualPlaceAvailabilities?.length
          ? { manual_place_availabilities: params.manualPlaceAvailabilities }
          : {}),
        ...(params.manualOpeningOverrides?.length
          ? { manual_opening_overrides: params.manualOpeningOverrides }
          : {}),
        expected_versions: {
          trip_version: Math.max(1, bundle.trip.version),
          ...(bundle.budget ? { budget_version: bundle.budget.version } : {}),
        },
      });

      return {
        entityId: plan.id,
        baseVersion: plan.version,
        payload: wirePayload,
        preimage: {
          baseRevision: plan.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: preview.preview_input_hash,
          preImage: {
            trip_plan: plan.data,
            trip_budget: bundle.budget?.data ?? null,
            bookings: detachedBookings.map((d) => bundle.bookings.find((b) => b.id === d.id)?.data),
          },
          optimisticEffects: {
            trip_plan: bumpPlanWireRevision(plan.data),
            schedule_items: mutatedItems,
            ...(detachedBookings.length > 0 ? { bookings: detachedBookings } : {}),
            ...(updatedBudget ? { trip_budget: updatedBudget } : {}),
          },
        },
        extra: { preview },
      };
}


export async function queueBookingUpsertOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly bookingId: string;
  readonly payload: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "booking.upsert",
    entityType: "booking",
    entityId: params.bookingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareBookingUpsertOffline(params, tx),
  });
}

async function prepareBookingUpsertOffline(params: Parameters<typeof queueBookingUpsertOffline>[0], tx?: EncryptedSqliteAdapter) {
      const scopeId = tripScopeId(params.tripId);
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);
      const existing = bundle.bookings.find((b) => b.id === params.bookingId);

      const targetKind = String(params.payload.target_kind ?? "LEG");
      const targetId = String(params.payload.target_id ?? "");
      const isHard = params.payload.is_hard_booking !== false;
      const bookingKey =
        existing
          ? String(existing.data.booking_key ?? existing.id)
          : typeof params.payload.booking_key === "string" && params.payload.booking_key.length > 0
            ? params.payload.booking_key
            : params.bookingId;
      const scheduledDay =
        typeof params.payload.scheduled_day === "number" ? params.payload.scheduled_day : null;

      const { legKey, dayTripKey, defaultTz, targetDayTrip } = validateBookingTargetLocal({
        planWire: plan.data,
        targetKind,
        targetId,
        scheduledDay,
      });

      const observedTzdb = resolveAuthoritativeTzdbVersion({
        scheduleItems: bundle.scheduleItems,
        bookings: bundle.bookings,
        planWire: plan.data,
        persistedServerTzdbVersion: bundle.serverTzdbVersion,
        allowUnknownForConflictCheckOnly: true,
      });
      const persistedTzdbForBooking =
        observedTzdb === UNKNOWN_RELATIVE_ONLY_TZDB_SENTINEL ? null : observedTzdb;

      const temporal = resolveTemporalFieldsLocal({
        timeBasis: params.payload.time_basis ?? "FIXED_LOCAL",
        startUtcRaw: params.payload.start_utc,
        endUtcRaw: params.payload.end_utc,
        localDateRaw: params.payload.local_date,
        localTimeRaw: params.payload.local_time,
        ianaTimezoneRaw: params.payload.iana_timezone,
        ambiguousPolicyRaw: params.payload.ambiguous_policy,
        nonexistentPolicyRaw: params.payload.nonexistent_policy,
        durationMinutesRaw: params.payload.duration_minutes,
        defaultTimezone: defaultTz,
        tzdbVersion: persistedTzdbForBooking,
      });

      if (targetKind === "DAY_TRIP" && legKey) {
        validateDayTripScopeAndReturnWindowLocal({
          planWire: plan.data,
          legKey,
          dayTripKey: targetId,
          dayIndex: scheduledDay ?? (typeof targetDayTrip?.scheduled_day === "number" ? targetDayTrip.scheduled_day : null),
          timeBasis: temporal.time_basis,
          ianaTimezone: temporal.iana_timezone,
          localDate: temporal.local_date,
          localTime: temporal.local_time,
          startUtc: temporal.start_utc,
          endUtc: temporal.end_utc,
          durationMinutes: temporal.duration_minutes,
          ambiguousPolicy: temporal.ambiguous_policy ?? undefined,
          nonexistentPolicy: temporal.nonexistent_policy ?? undefined,
          fold: temporal.fold,
        });
      }

      // Compute converted_trip_minor if priced & enforce included_in_main_ticket fail-closed guard (`B4-F3`)
      let convertedTripMinor: string | null = null;
      const srcMinor = parseOptionalBigIntStr(params.payload.source_amount_minor);
      const srcCurr =
        typeof params.payload.source_currency === "string"
          ? params.payload.source_currency.toUpperCase()
          : null;

      if (targetKind === "TRANSIT" && srcMinor !== null && srcMinor > 0n) {
        const targetTransit = readPlanInterLegTransits(plan.data).find(
          (t) => String(t.transit_key ?? t.transit_id ?? "") === targetId
        );
        if (targetTransit && targetTransit.included_in_main_ticket === true) {
          throw new ExecutionAdapterError(
            "BOOKING_LINKED_TO_INCLUDED_TRANSIT",
            `Transit '${targetId}' is marked included_in_main_ticket and cannot carry a separate priced booking.`
          );
        }
      }

      if (srcMinor !== null && srcCurr) {
        if (srcCurr === bundle.trip.baseCurrency) {
          convertedTripMinor = srcMinor.toString();
        } else if (params.payload.fx_snapshot && typeof params.payload.fx_snapshot === "object") {
          const fx = params.payload.fx_snapshot as Record<string, unknown>;
          try {
            const snap = createFxSnapshotTs({
              snapshotId: String(fx.snapshot_key ?? "fx-bk"),
              baseCurrency: srcCurr,
              quoteCurrency: bundle.trip.baseCurrency,
              rate: String(fx.rate ?? "1"),
              roundingMode: (typeof fx.rounding_mode === "string"
                ? fx.rounding_mode
                : "ROUND_HALF_EVEN") as RoundingMode,
            });
            convertedTripMinor = convertMoneyTs(createMoneyTs(srcMinor, srcCurr), snap)
              .converted.amountMinor.toString();
          } catch (err) {
            if (err instanceof MoneyDomainErrorTs) {
              throw new ExecutionAdapterError(err.code, err.message);
            }
            throw err;
          }
        } else if (
          existing &&
          typeof params.payload.fx_snapshot_id === "string" &&
          existing.data.fx_snapshot_id === params.payload.fx_snapshot_id &&
          existing.data.source_currency === srcCurr &&
          String(existing.data.source_amount_minor ?? "") === srcMinor.toString() &&
          typeof existing.data.converted_trip_minor === "string"
        ) {
          convertedTripMinor = existing.data.converted_trip_minor;
        } else if (typeof params.payload.fx_snapshot_id !== "string") {
          throw new ExecutionAdapterError(
            "FX_SNAPSHOT_REQUIRED",
            `Foreign currency booking (${srcCurr} -> ${bundle.trip.baseCurrency}) requires fx_snapshot or fx_snapshot_id.`
          );
        }
      }

      const linkedEstimateKey =
        typeof params.payload.linked_estimate_key === "string" &&
        params.payload.linked_estimate_key.trim().length > 0
          ? params.payload.linked_estimate_key.trim()
          : null;

      // Redact confirmation_ref strictly — NEVER persist raw PNR in optimistic_effects or pre_image!
      const hasConfRef = Object.prototype.hasOwnProperty.call(params.payload, "confirmation_ref");
      const redactedRef = hasConfRef
        ? redactConfirmationRef(
            typeof params.payload.confirmation_ref === "string"
              ? params.payload.confirmation_ref
              : null
          )
        : (typeof existing?.data.confirmation_ref_redacted === "string"
            ? existing.data.confirmation_ref_redacted
            : null);

      const nextVersion = existing ? existing.version + 1 : 1;
      const placeIdVal =
        typeof params.payload.place_id === "string" ? params.payload.place_id : null;
      const notesVal = typeof params.payload.notes === "string" ? params.payload.notes : "";

      const optimisticBooking: Record<string, unknown> = {
        ...(existing?.data ?? {}),
        id: params.bookingId,
        plan_id: plan.id,
        trip_id: params.tripId,
        scope_id: scopeId,
        booking_key: bookingKey,
        title: String(params.payload.title ?? ""),
        is_hard_booking: isHard,
        target_kind: targetKind,
        target_id: targetId,
        scheduled_day: scheduledDay,
        time_basis: temporal.time_basis,
        start_utc: temporal.start_utc,
        end_utc: temporal.end_utc,
        local_date: temporal.local_date,
        local_time: temporal.local_time,
        iana_timezone: temporal.iana_timezone,
        offset_seconds: temporal.offset_seconds,
        fold: temporal.fold,
        ambiguous_policy: temporal.ambiguous_policy,
        nonexistent_policy: temporal.nonexistent_policy,
        tzdb_version: temporal.tzdb_version,
        duration_minutes: temporal.duration_minutes,
        check_in_buffer_minutes:
          typeof params.payload.check_in_buffer_minutes === "number"
            ? params.payload.check_in_buffer_minutes
            : 0,
        provider_name: typeof params.payload.provider_name === "string" ? params.payload.provider_name : "",
        confirmation_ref_redacted: redactedRef,
        source_amount_minor: srcMinor !== null ? srcMinor.toString() : null,
        source_currency: srcCurr,
        converted_trip_minor: convertedTripMinor,
        trip_currency: convertedTripMinor !== null ? bundle.trip.baseCurrency : null,
        linked_estimate_key: linkedEstimateKey,
        free_cancellation_deadline_utc: params.payload.free_cancellation_deadline_utc ?? null,
        place_id: placeIdVal,
        notes: notesVal,
        status: "ACTIVE",
        version: nextVersion,
      };
      // Explicitly strip raw confirmation_ref from optimistic cache projection
      delete optimisticBooking.confirmation_ref;

      // Project financial commitment & three-view forecast impact BEFORE mutating (fail-closed, `B4-F3`)
      let updatedBudgetWire: Record<string, unknown> | null = null;
      if (bundle.budget && convertedTripMinor !== null) {
        const nextBookingsForBudget = existing
          ? bundle.bookings.map((b) => (b.id === existing.id ? optimisticBooking : b.data))
          : [...bundle.bookings.map((b) => b.data), optimisticBooking];
        const existingEstimates = Array.isArray(bundle.budget.data.estimates)
          ? bundle.budget.data.estimates.map((e) => ({ ...asRecord(e) }))
          : [];
        updatedBudgetWire = recomputeTripBudgetWireWithCommitments({
          budget: bundle.budget,
          estimates: existingEstimates,
          bookings: nextBookingsForBudget,
        });
      }

      // Sync linked HARD_BOOKING schedule_item atomically matching r1_2_b2_handlers.py:3862-4084 (`B4-F3`)
      const legs = readPlanLegs(plan.data);
      const matchedLeg = legKey
        ? legs.find((l) => String(l.leg_key ?? l.leg_id ?? "") === legKey)
        : undefined;
      let schedDayForItem = scheduledDay;
      if (schedDayForItem === null && targetDayTrip && typeof targetDayTrip.scheduled_day === "number") {
        schedDayForItem = targetDayTrip.scheduled_day;
      }
      if (schedDayForItem === null && matchedLeg && typeof matchedLeg.start_day === "number") {
        schedDayForItem = matchedLeg.start_day;
      }

      const existingLinkedItem = bundle.scheduleItems.find(
        (it) =>
          it.data.booking_id === params.bookingId ||
          (existing !== undefined && it.data.booking_key === existing.data.booking_key) ||
          it.data.booking_key === bookingKey
      );
      const shouldSyncHardItem = isHard && legKey !== null && schedDayForItem !== null;
      if (
        shouldSyncHardItem &&
        !existingLinkedItem &&
        bundle.scheduleItems.length >= MAX_SCHEDULE_ITEMS_PER_TRIP
      ) {
        throw new ExecutionAdapterError(
          "SCHEDULE_ITEM_LIMIT_EXCEEDED",
          `Trip schedule already has ${bundle.scheduleItems.length} active items (limit ${MAX_SCHEDULE_ITEMS_PER_TRIP}).`
        );
      }

      let linkedScheduleItemWire: Record<string, unknown> | null = null;
      let wishlistUpdates: Record<string, unknown>[] = [];
      if (shouldSyncHardItem) {
        if (existingLinkedItem) {
          linkedScheduleItemWire = {
            ...existingLinkedItem.data,
            id: existingLinkedItem.id,
            leg_key: legKey,
            day_trip_key: dayTripKey,
            title: optimisticBooking.title,
            fixity: "HARD_BOOKING",
            plan_status: "SCHEDULED",
            day_index: schedDayForItem,
            start_minute: temporal.start_minute,
            end_minute: temporal.end_minute,
            time_basis: temporal.time_basis,
            start_utc: temporal.start_utc,
            end_utc: temporal.end_utc,
            local_date: temporal.local_date,
            local_time: temporal.local_time,
            iana_timezone: temporal.iana_timezone,
            offset_seconds: temporal.offset_seconds,
            fold: temporal.fold,
            ambiguous_policy: temporal.ambiguous_policy,
            nonexistent_policy: temporal.nonexistent_policy,
            tzdb_version: temporal.tzdb_version,
            duration_minutes: temporal.duration_minutes,
            booking_id: params.bookingId,
            booking_key: bookingKey,
            place_id: placeIdVal,
            version: existingLinkedItem.version + 1,
          };
        } else {
          const hbItemKey = `hb:${bookingKey}`;
          const hbItemId = deterministicScheduleItemUuid(plan.id, hbItemKey);
          linkedScheduleItemWire = {
            id: hbItemId,
            plan_id: plan.id,
            trip_id: params.tripId,
            scope_id: scopeId,
            item_key: hbItemKey,
            sort_order: bundle.scheduleItems.length,
            leg_key: legKey,
            day_trip_key: dayTripKey,
            title: optimisticBooking.title,
            kind: placeIdVal !== null ? "SINGLE_PLACE" : "FREE_REST",
            fixity: "HARD_BOOKING",
            plan_status: "SCHEDULED",
            execution_status: "PLANNED",
            day_index: schedDayForItem,
            start_minute: temporal.start_minute,
            end_minute: temporal.end_minute,
            time_basis: temporal.time_basis,
            start_utc: temporal.start_utc,
            end_utc: temporal.end_utc,
            local_date: temporal.local_date,
            local_time: temporal.local_time,
            iana_timezone: temporal.iana_timezone,
            offset_seconds: temporal.offset_seconds,
            fold: temporal.fold,
            ambiguous_policy: temporal.ambiguous_policy,
            nonexistent_policy: temporal.nonexistent_policy,
            tzdb_version: temporal.tzdb_version,
            duration_minutes: temporal.duration_minutes,
            booking_id: params.bookingId,
            booking_key: bookingKey,
            place_id: placeIdVal,
            legacy_place_key: null,
            child_place_ids: [],
            participants: ["owner"],
            meals_included: [],
            is_meal: false,
            is_must_go: false,
            indoor_suitable: null,
            dismissed_warnings: [],
            segment_transport: null,
            notes: notesVal,
            version: 1,
          };
        }

        const touchedPlaces: string[] = [];
        if (existingLinkedItem && typeof existingLinkedItem.data.place_id === "string") {
          touchedPlaces.push(existingLinkedItem.data.place_id);
        }
        if (placeIdVal) {
          touchedPlaces.push(placeIdVal);
        }
        if (touchedPlaces.length > 0) {
          const survivingItems = existingLinkedItem
            ? bundle.scheduleItems.map((it) =>
                it.id === existingLinkedItem.id ? linkedScheduleItemWire! : it.data
              )
            : [...bundle.scheduleItems.map((it) => it.data), linkedScheduleItemWire];
          wishlistUpdates = reconcileWishlistForPlaces({
            placeIds: touchedPlaces,
            survivingScheduleItems: survivingItems,
            wishlistItems: bundle.wishlistItems,
          });
        }
      }

      const wirePayload = buildCleanPayload({
        ...params.payload,
        trip_id: params.tripId,
        plan_id: params.payload.plan_id ?? plan.id,
        expected_versions: params.payload.expected_versions ?? {
          plan_revision: plan.version,
          ...(bundle.budget ? { budget_version: bundle.budget.version } : {}),
        },
      });

      return {
        baseVersion: existing ? existing.version : 0,
        payload: wirePayload,
        preimage: {
          baseRevision: existing ? existing.version : 0,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: {
            booking: existing?.data ?? null,
            schedule_item: existingLinkedItem?.data ?? null,
            trip_budget: bundle.budget?.data ?? null,
            plan_revision: plan.version,
          },
          optimisticEffects: {
            bookings: [optimisticBooking],
            ...(linkedScheduleItemWire ? { schedule_items: [linkedScheduleItemWire] } : {}),
            ...(updatedBudgetWire ? { trip_budget: updatedBudgetWire } : {}),
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
            trip_plan: bumpPlanWireRevision(plan.data),
          },
        },
      };
}


export async function queueBookingCancelOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly bookingId: string;
  readonly reason?: string;
  readonly removeLinkedScheduleItems?: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "booking.cancel",
    entityType: "booking",
    entityId: params.bookingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareBookingCancelOffline(params, tx),
  });
}

async function prepareBookingCancelOffline(params: Parameters<typeof queueBookingCancelOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);
      const existing = bundle.bookings.find((b) => b.id === params.bookingId);
      if (!existing) {
        throw new ExecutionAdapterError(
          "BOOKING_NOT_FOUND",
          `Booking '${params.bookingId}' not found locally.`
        );
      }
      if (existing.data.status === "CANCELLED") {
        throw new ExecutionAdapterError(
          "BOOKING_ALREADY_CANCELLED",
          "Booking is already cancelled."
        );
      }

      const bookingKey = String(existing.data.booking_key ?? existing.id);
      const removeLinked = params.removeLinkedScheduleItems ?? true;
      const linkedItems = bundle.scheduleItems.filter(
        (s) => s.data.booking_id === existing.id || s.data.booking_key === bookingKey
      );
      const cancelledBooking: Record<string, unknown> = {
        ...existing.data,
        id: existing.id,
        status: "CANCELLED",
        version: existing.version + 1,
      };

      const deletedScheduleItemIds: string[] = [];
      const unlinkedScheduleItems: Record<string, unknown>[] = [];
      const touchedPlaces: string[] = [];

      for (const it of linkedItems) {
        if (typeof it.data.place_id === "string") {
          touchedPlaces.push(it.data.place_id);
        }
        if (removeLinked) {
          deletedScheduleItemIds.push(it.id);
        } else {
          unlinkedScheduleItems.push({
            ...it.data,
            id: it.id,
            fixity: "FLEXIBLE",
            plan_status: "UNSCHEDULED",
            execution_status: "SKIPPED",
            booking_id: null,
            booking_key: null,
            version: it.version + 1,
          });
        }
      }

      let wishlistUpdates: Record<string, unknown>[] = [];
      if (touchedPlaces.length > 0) {
        const deletedSet = new Set(deletedScheduleItemIds);
        const unlinkedById = new Map(unlinkedScheduleItems.map((u) => [String(u.id), u]));
        const surviving = bundle.scheduleItems
          .filter((s) => !deletedSet.has(s.id))
          .map((s) => unlinkedById.get(s.id) ?? s.data);
        wishlistUpdates = reconcileWishlistForPlaces({
          placeIds: touchedPlaces,
          survivingScheduleItems: surviving,
          wishlistItems: bundle.wishlistItems,
        });
      }

      // Restore linked estimate fallback in CurrentForecast when cancelling a priced booking (`B4-F3`)
      let updatedBudgetWire: Record<string, unknown> | null = null;
      if (bundle.budget && parseOptionalBigIntStr(existing.data.converted_trip_minor) !== null) {
        const nextBookingsForBudget = bundle.bookings.map((b) =>
          b.id === existing.id ? cancelledBooking : b.data
        );
        const existingEstimates = Array.isArray(bundle.budget.data.estimates)
          ? bundle.budget.data.estimates.map((e) => ({ ...asRecord(e) }))
          : [];
        updatedBudgetWire = recomputeTripBudgetWireWithCommitments({
          budget: bundle.budget,
          estimates: existingEstimates,
          bookings: nextBookingsForBudget,
        });
      }

      const nextPlanWire = bumpPlanWireRevision(plan.data);
      if (Array.isArray(nextPlanWire.needs_review)) {
        nextPlanWire.needs_review = nextPlanWire.needs_review.map((rawNr) => {
          const nr = asRecord(rawNr);
          const isOpen = nr.resolution_status === "OPEN" || nr.status === "OPEN";
          if (isOpen && (nr.source_id === bookingKey || nr.entity_id === existing.id)) {
            return {
              ...nr,
              resolution_status: "RESOLVED",
              status: "RESOLVED",
              resolved_at: params.clientCreatedAtIso,
            };
          }
          return nr;
        });
      }

      return {
        baseVersion: existing.version,
        payload: buildCleanPayload({
          ...(params.reason !== undefined ? { reason: params.reason } : {}),
          remove_linked_schedule_items: removeLinked,
          expected_versions: {
            plan_revision: plan.version,
            ...(bundle.budget ? { budget_version: bundle.budget.version } : {}),
          },
        }),
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: {
            booking: existing.data,
            schedule_items: linkedItems.map((it) => it.data),
            trip_budget: bundle.budget?.data ?? null,
            plan_revision: plan.version,
          },
          optimisticEffects: {
            bookings: [cancelledBooking],
            ...(deletedScheduleItemIds.length > 0
              ? { deleted_schedule_item_ids: deletedScheduleItemIds }
              : {}),
            ...(unlinkedScheduleItems.length > 0 ? { schedule_items: unlinkedScheduleItems } : {}),
            ...(updatedBudgetWire ? { trip_budget: updatedBudgetWire } : {}),
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
            trip_plan: nextPlanWire,
          },
        },
      };
}


export async function queueNeedsReviewResolveOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly entryKey: string;
  readonly resolutionAction: "REATTACH" | "EDIT" | "MARK_CANCELLED";
  readonly targetKind?: "LEG" | "TRANSIT" | "BOUNDARY_TRANSIT" | "DAY_TRIP";
  readonly targetId?: string;
  readonly scheduledDay?: number | null;
  readonly bookingUpdates?: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "needs_review.resolve",
    entityType: "trip_plan",
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareNeedsReviewResolveOffline(params, tx),
  });
}

async function prepareNeedsReviewResolveOffline(params: Parameters<typeof queueNeedsReviewResolveOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);

      const prevReviews = Array.isArray(plan.data.needs_review)
        ? plan.data.needs_review.map((r) => asRecord(r))
        : [];
      const targetEntry = prevReviews.find(
        (nr) =>
          nr.entry_key === params.entryKey &&
          (nr.resolution_status === "OPEN" || nr.status === "OPEN")
      );
      if (!targetEntry) {
        throw new ExecutionAdapterError(
          "NEEDS_REVIEW_ENTRY_NOT_FOUND",
          `Open NeedsReview entry '${params.entryKey}' was not found.`
        );
      }

      const sourceId = String(targetEntry.source_id ?? targetEntry.entity_id ?? "");
      const targetBooking = bundle.bookings.find(
        (b) =>
          (b.data.deleted_at === null || b.data.deleted_at === undefined) &&
          (String(b.data.booking_key ?? "") === sourceId || b.id === sourceId)
      );

      const updatedBookings: Record<string, unknown>[] = [];
      const updatedItems: Record<string, unknown>[] = [];
      const deletedItemIds: string[] = [];
      let updatedBudgetWire: Record<string, unknown> | null = null;
      const touchedPlaces: string[] = [];
      const bu = params.bookingUpdates ?? {};

      if (params.resolutionAction === "REATTACH" || params.resolutionAction === "EDIT") {
        if (targetBooking) {
          const newTk = String(
            bu.target_kind ?? params.targetKind ?? targetBooking.data.target_kind ?? "LEG"
          );
          const newTid = String(
            bu.target_id ?? params.targetId ?? targetBooking.data.target_id ?? ""
          );
          const hasBuDay = Object.prototype.hasOwnProperty.call(bu, "scheduled_day");
          let newDay: number | null = hasBuDay
            ? (typeof bu.scheduled_day === "number" ? bu.scheduled_day : null)
            : params.scheduledDay !== undefined
              ? params.scheduledDay
              : (typeof targetBooking.data.scheduled_day === "number"
                  ? targetBooking.data.scheduled_day
                  : null);

          const { legKey, dayTripKey, defaultTz, targetDayTrip } = validateBookingTargetLocal({
            planWire: plan.data,
            targetKind: newTk,
            targetId: newTid,
            scheduledDay: newDay,
            errorCode: "HARD_BOOKING_REATTACH_INVALID",
          });
          if (newDay === null && targetDayTrip && typeof targetDayTrip.scheduled_day === "number") {
            newDay = targetDayTrip.scheduled_day;
          }

          let temporalUpdates: Record<string, unknown> = {};
          const temporalKeys = [
            "time_basis",
            "start_utc",
            "end_utc",
            "local_date",
            "local_time",
            "iana_timezone",
            "ambiguous_policy",
            "nonexistent_policy",
            "duration_minutes",
          ];
          if (temporalKeys.some((k) => Object.prototype.hasOwnProperty.call(bu, k))) {
            const tb = String(bu.time_basis ?? targetBooking.data.time_basis ?? "FIXED_LOCAL");
            const observedTzdb = resolveAuthoritativeTzdbVersion({
              scheduleItems: bundle.scheduleItems,
              bookings: bundle.bookings,
              planWire: plan.data,
              persistedServerTzdbVersion: bundle.serverTzdbVersion,
              allowUnknownForConflictCheckOnly: true,
            });
            const tzdbForBk =
              observedTzdb === UNKNOWN_RELATIVE_ONLY_TZDB_SENTINEL
                ? (typeof targetBooking.data.tzdb_version === "string"
                    ? targetBooking.data.tzdb_version
                    : null)
                : observedTzdb;
            const resolved = resolveTemporalFieldsLocal({
              timeBasis: tb,
              startUtcRaw: Object.prototype.hasOwnProperty.call(bu, "start_utc")
                ? bu.start_utc
                : tb === "FIXED_INSTANT"
                  ? targetBooking.data.start_utc
                  : null,
              endUtcRaw: Object.prototype.hasOwnProperty.call(bu, "end_utc")
                ? bu.end_utc
                : tb === "FIXED_INSTANT" && !Object.prototype.hasOwnProperty.call(bu, "duration_minutes")
                  ? targetBooking.data.end_utc
                  : null,
              localDateRaw: Object.prototype.hasOwnProperty.call(bu, "local_date")
                ? bu.local_date
                : tb === "FIXED_LOCAL"
                  ? targetBooking.data.local_date
                  : null,
              localTimeRaw: Object.prototype.hasOwnProperty.call(bu, "local_time")
                ? bu.local_time
                : tb !== "FIXED_INSTANT"
                  ? targetBooking.data.local_time
                  : null,
              ianaTimezoneRaw: bu.iana_timezone ?? targetBooking.data.iana_timezone,
              ambiguousPolicyRaw: bu.ambiguous_policy ?? targetBooking.data.ambiguous_policy,
              nonexistentPolicyRaw: bu.nonexistent_policy ?? targetBooking.data.nonexistent_policy,
              durationMinutesRaw: bu.duration_minutes ?? targetBooking.data.duration_minutes,
              defaultTimezone: defaultTz,
              tzdbVersion: tzdbForBk,
            });
            temporalUpdates = {
              time_basis: resolved.time_basis,
              start_utc: resolved.start_utc,
              end_utc: resolved.end_utc,
              local_date: resolved.local_date,
              local_time: resolved.local_time,
              iana_timezone: resolved.iana_timezone,
              offset_seconds: resolved.offset_seconds,
              fold: resolved.fold,
              ambiguous_policy: resolved.ambiguous_policy,
              nonexistent_policy: resolved.nonexistent_policy,
              tzdb_version: resolved.tzdb_version,
              duration_minutes: resolved.duration_minutes,
            };
          }

          const updatedBk: Record<string, unknown> = {
            ...targetBooking.data,
            ...temporalUpdates,
            id: targetBooking.id,
            title: typeof bu.title === "string" ? bu.title : targetBooking.data.title,
            notes: typeof bu.notes === "string" ? bu.notes : targetBooking.data.notes,
            target_kind: newTk,
            target_id: newTid,
            scheduled_day: newDay,
            status: "ACTIVE",
            version: targetBooking.version + 1,
          };
          updatedBookings.push(updatedBk);

          const bkKey = String(targetBooking.data.booking_key ?? targetBooking.id);
          for (const it of bundle.scheduleItems) {
            if (it.data.booking_id === targetBooking.id || it.data.booking_key === bkKey) {
              if (typeof it.data.place_id === "string") {
                touchedPlaces.push(it.data.place_id);
              }
              updatedItems.push({
                ...it.data,
                ...temporalUpdates,
                id: it.id,
                leg_key: legKey,
                day_trip_key: dayTripKey,
                day_index: newDay ?? it.data.day_index ?? null,
                title: updatedBk.title,
                plan_status: "SCHEDULED",
                version: it.version + 1,
              });
            }
          }
        } else {
          const targetItem = bundle.scheduleItems.find(
            (it) => String(it.data.item_key ?? "") === sourceId || it.id === sourceId
          );
          if (targetItem) {
            if (typeof targetItem.data.place_id === "string") {
              touchedPlaces.push(targetItem.data.place_id);
            }
            const newLeg = params.targetId ?? (typeof targetItem.data.leg_key === "string" ? targetItem.data.leg_key : null);
            const newDayIdx =
              params.scheduledDay !== undefined
                ? params.scheduledDay
                : (typeof targetItem.data.day_index === "number" ? targetItem.data.day_index : null);
            updatedItems.push({
              ...targetItem.data,
              id: targetItem.id,
              title: typeof bu.title === "string" ? bu.title : targetItem.data.title,
              notes: typeof bu.notes === "string" ? bu.notes : targetItem.data.notes,
              leg_key: newLeg,
              day_index: newDayIdx,
              plan_status: "SCHEDULED",
              version: targetItem.version + 1,
            });
          }
        }
      } else {
        // MARK_CANCELLED (`B4-F3`)
        if (targetBooking) {
          const cancelledBk: Record<string, unknown> = {
            ...targetBooking.data,
            id: targetBooking.id,
            status: "CANCELLED",
            version: targetBooking.version + 1,
          };
          updatedBookings.push(cancelledBk);
          const bkKey = String(targetBooking.data.booking_key ?? targetBooking.id);
          for (const it of bundle.scheduleItems) {
            if (it.data.booking_id === targetBooking.id || it.data.booking_key === bkKey) {
              if (typeof it.data.place_id === "string") {
                touchedPlaces.push(it.data.place_id);
              }
              deletedItemIds.push(it.id);
            }
          }
          if (bundle.budget && parseOptionalBigIntStr(targetBooking.data.converted_trip_minor) !== null) {
            const nextBookingsForBudget = bundle.bookings.map((b) =>
              b.id === targetBooking.id ? cancelledBk : b.data
            );
            const existingEstimates = Array.isArray(bundle.budget.data.estimates)
              ? bundle.budget.data.estimates.map((e) => ({ ...asRecord(e) }))
              : [];
            updatedBudgetWire = recomputeTripBudgetWireWithCommitments({
              budget: bundle.budget,
              estimates: existingEstimates,
              bookings: nextBookingsForBudget,
            });
          }
        } else {
          const targetItem = bundle.scheduleItems.find(
            (it) => String(it.data.item_key ?? "") === sourceId || it.id === sourceId
          );
          if (targetItem) {
            if (typeof targetItem.data.place_id === "string") {
              touchedPlaces.push(targetItem.data.place_id);
            }
            updatedItems.push({
              ...targetItem.data,
              id: targetItem.id,
              plan_status: "UNSCHEDULED",
              execution_status: "SKIPPED",
              version: targetItem.version + 1,
            });
          }
        }
      }

      let wishlistUpdates: Record<string, unknown>[] = [];
      if (touchedPlaces.length > 0) {
        const deletedSet = new Set(deletedItemIds);
        const updatedById = new Map(updatedItems.map((u) => [String(u.id), u]));
        const surviving = bundle.scheduleItems
          .filter((s) => !deletedSet.has(s.id))
          .map((s) => updatedById.get(s.id) ?? s.data);
        wishlistUpdates = reconcileWishlistForPlaces({
          placeIds: touchedPlaces,
          survivingScheduleItems: surviving,
          wishlistItems: bundle.wishlistItems,
        });
      }

      const nextPlanWire = bumpPlanWireRevision(plan.data);
      nextPlanWire.needs_review = prevReviews.map((entry) =>
        entry.entry_key === params.entryKey
          ? {
              ...entry,
              resolution_status: "RESOLVED",
              status: "RESOLVED",
              resolved_at: params.clientCreatedAtIso,
            }
          : entry
      );

      const wirePayload = buildCleanPayload({
        entry_key: params.entryKey,
        resolution_action: params.resolutionAction,
        target_kind: params.targetKind,
        target_id: params.targetId,
        scheduled_day: params.scheduledDay,
        booking_updates: params.bookingUpdates,
      });

      return {
        entityId: plan.id,
        baseVersion: plan.version,
        payload: wirePayload,
        preimage: {
          baseRevision: plan.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: {
            trip_plan: plan.data,
            booking: targetBooking?.data ?? null,
            trip_budget: bundle.budget?.data ?? null,
          },
          optimisticEffects: {
            trip_plan: nextPlanWire,
            ...(updatedBookings.length > 0 ? { bookings: updatedBookings } : {}),
            ...(updatedItems.length > 0 ? { schedule_items: updatedItems } : {}),
            ...(deletedItemIds.length > 0 ? { deleted_schedule_item_ids: deletedItemIds } : {}),
            ...(updatedBudgetWire ? { trip_budget: updatedBudgetWire } : {}),
            ...(wishlistUpdates.length > 0 ? { wishlist_items: wishlistUpdates } : {}),
          },
        },
      };
}


export async function queueLodgingUpsertOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly lodgingId: string;
  readonly payload: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "lodging.upsert",
    entityType: "trip_lodging",
    entityId: params.lodgingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareLodgingUpsertOffline(params, tx),
  });
}

async function prepareLodgingUpsertOffline(params: Parameters<typeof queueLodgingUpsertOffline>[0], tx?: EncryptedSqliteAdapter) {
      const scopeId = tripScopeId(params.tripId);
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const plan = requirePlan(bundle);
      const existing = bundle.lodgings.find((l) => l.id === params.lodgingId);

      const ciDate = String(params.payload.check_in_local_date ?? "");
      const coDate = String(params.payload.check_out_local_date ?? "");
      if (!ciDate || !coDate || coDate < ciDate) {
        throw new ExecutionAdapterError(
          "INVALID_LODGING_DATES",
          "check_out_local_date must be >= check_in_local_date."
        );
      }
      validateIanaTimezoneTs(params.payload.iana_timezone);
      const nextVersion = existing ? existing.version + 1 : 1;
      const optimisticLodging: Record<string, unknown> = {
        ...(existing?.data ?? {}),
        ...params.payload,
        id: params.lodgingId,
        trip_id: params.tripId,
        plan_id: params.payload.plan_id ?? plan.id,
        scope_id: scopeId,
        version: nextVersion,
      };
      return {
        baseVersion: existing ? existing.version : 0,
        payload: buildCleanPayload({
          ...params.payload,
          trip_id: params.tripId,
          plan_id: params.payload.plan_id ?? plan.id,
        }),
        preimage: {
          baseRevision: existing ? existing.version : 0,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { trip_lodging: existing?.data ?? null },
          optimisticEffects: {
            trip_lodgings: [optimisticLodging],
          },
        },
      };
}


export async function queueLodgingDeleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly lodgingId: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "lodging.delete",
    entityType: "trip_lodging",
    entityId: params.lodgingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareLodgingDeleteOffline(params, tx),
  });
}

async function prepareLodgingDeleteOffline(params: Parameters<typeof queueLodgingDeleteOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripPlanningOrActive(bundle.trip);
      const existing = bundle.lodgings.find((l) => l.id === params.lodgingId);
      if (!existing) {
        throw new ExecutionAdapterError(
          "LODGING_NOT_FOUND",
          `Lodging '${params.lodgingId}' not found locally.`
        );
      }
      return {
        baseVersion: existing.version,
        payload: {},
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { trip_lodging: existing.data },
          optimisticEffects: {
            deleted_trip_lodging_ids: [existing.id],
          },
        },
      };
}


export async function queueChecklistItemCreateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly checklistItemId: string;
  readonly title: string;
  readonly phase?: "BEFORE_DEPARTURE" | "PACKING" | "DOCUMENTS" | "ON_TRIP" | "OTHER";
  readonly dueDate?: string | null;
  readonly notes?: string;
  readonly linkedPlaceId?: string | null;
  readonly linkedBookingId?: string | null;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.create",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareChecklistItemCreateOffline(params, tx),
  });
}

async function prepareChecklistItemCreateOffline(params: Parameters<typeof queueChecklistItemCreateOffline>[0], tx?: EncryptedSqliteAdapter) {
      const scopeId = tripScopeId(params.tripId);
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      const title = params.title.trim();
      if (!title) {
        throw new ExecutionAdapterError("INVALID_TITLE", "Checklist item title cannot be empty.");
      }
      const optimisticItem: Record<string, unknown> = {
        id: params.checklistItemId,
        trip_id: params.tripId,
        scope_id: scopeId,
        title,
        phase: params.phase ?? "OTHER",
        status: "NOT_STARTED",
        due_date: params.dueDate ?? null,
        notes: params.notes ?? "",
        linked_place_id: params.linkedPlaceId ?? null,
        linked_booking_id: params.linkedBookingId ?? null,
        version: 1,
      };
      return {
        baseVersion: 0,
        payload: buildCleanPayload({
          trip_id: params.tripId,
          title,
          phase: params.phase ?? "OTHER",
          ...(params.dueDate !== undefined ? { due_date: params.dueDate } : {}),
          ...(params.notes !== undefined ? { notes: params.notes } : {}),
          ...(params.linkedPlaceId !== undefined ? { linked_place_id: params.linkedPlaceId } : {}),
          ...(params.linkedBookingId !== undefined
            ? { linked_booking_id: params.linkedBookingId }
            : {}),
        }),
        preimage: {
          baseRevision: 0,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { checklist_item: null },
          optimisticEffects: {
            checklist_items: [optimisticItem],
          },
        },
      };
}


export async function queueChecklistItemUpdateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly checklistItemId: string;
  readonly patch: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.update",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareChecklistItemUpdateOffline(params, tx),
  });
}

async function prepareChecklistItemUpdateOffline(params: Parameters<typeof queueChecklistItemUpdateOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      const existing = bundle.checklistItems.find((c) => c.id === params.checklistItemId);
      if (!existing) {
        throw new ExecutionAdapterError(
          "CHECKLIST_ITEM_NOT_FOUND",
          `Checklist item '${params.checklistItemId}' not found locally.`
        );
      }
      if (Object.keys(params.patch).length === 0) {
        throw new ExecutionAdapterError(
          "EMPTY_UPDATE",
          "checklist.item.update requires at least one field."
        );
      }
      const updatedItem: Record<string, unknown> = {
        ...existing.data,
        ...params.patch,
        id: existing.id,
        version: existing.version + 1,
      };
      return {
        baseVersion: existing.version,
        payload: buildCleanPayload({ ...params.patch }),
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { checklist_item: existing.data },
          optimisticEffects: {
            checklist_items: [updatedItem],
          },
        },
      };
}


export async function queueChecklistItemSetStatusOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly checklistItemId: string;
  readonly status: "NOT_STARTED" | "IN_PROGRESS" | "DONE" | "SKIPPED";
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.set_status",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareChecklistItemSetStatusOffline(params, tx),
  });
}

async function prepareChecklistItemSetStatusOffline(params: Parameters<typeof queueChecklistItemSetStatusOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      const existing = bundle.checklistItems.find((c) => c.id === params.checklistItemId);
      if (!existing) {
        throw new ExecutionAdapterError(
          "CHECKLIST_ITEM_NOT_FOUND",
          `Checklist item '${params.checklistItemId}' not found locally.`
        );
      }
      return {
        baseVersion: existing.version,
        payload: { status: params.status },
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { checklist_item: existing.data },
          optimisticEffects: {
            checklist_items: [
              {
                ...existing.data,
                id: existing.id,
                status: params.status,
                version: existing.version + 1,
              },
            ],
          },
        },
      };
}


export async function queueChecklistItemDeleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly checklistItemId: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.delete",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareChecklistItemDeleteOffline(params, tx),
  });
}

async function prepareChecklistItemDeleteOffline(params: Parameters<typeof queueChecklistItemDeleteOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      const existing = bundle.checklistItems.find((c) => c.id === params.checklistItemId);
      if (!existing) {
        throw new ExecutionAdapterError(
          "CHECKLIST_ITEM_NOT_FOUND",
          `Checklist item '${params.checklistItemId}' not found locally.`
        );
      }
      return {
        baseVersion: existing.version,
        payload: {},
        preimage: {
          baseRevision: existing.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { checklist_item: existing.data },
          optimisticEffects: {
            deleted_checklist_item_ids: [existing.id],
          },
        },
      };
}


// ---------------------------------------------------------------------------
// 8. All 7 R1.2-B3 Atomic Local Lifecycle Queue Adapters
// ---------------------------------------------------------------------------

export async function queueTripActivateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly clock: ClockTrustSnapshot;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.activate",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTripActivateOffline(params, tx),
  });
}

async function prepareTripActivateOffline(params: Parameters<typeof queueTripActivateOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      validateManualActivateLocal({ trip: bundle.trip, clock: params.clock });
      return {
        baseVersion: bundle.trip.version,
        payload: {},
        preimage: {
          baseRevision: bundle.trip.version,
          ruleSetVersion: LIFECYCLE_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { status: bundle.trip.status },
          optimisticEffects: {
            trip: { status: "ACTIVE" },
          },
        },
      };
}


export async function queueTripCompleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly confirmComplete: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.complete",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTripCompleteOffline(params, tx),
  });
}

async function prepareTripCompleteOffline(params: Parameters<typeof queueTripCompleteOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      if (!params.confirmComplete) {
        throw new ExecutionAdapterError(
          "CONFIRMATION_REQUIRED",
          "confirm_complete=true is required to complete an active trip."
        );
      }
      validateManualCompleteLocal(bundle.trip);
      return {
        baseVersion: bundle.trip.version,
        payload: { confirm_complete: true },
        preimage: {
          baseRevision: bundle.trip.version,
          ruleSetVersion: LIFECYCLE_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { status: bundle.trip.status },
          optimisticEffects: {
            trip: { status: "COMPLETED" },
          },
        },
      };
}


export async function queueTripCancelOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly confirmCancel: boolean;
  readonly acknowledgeActiveHardBookings?: boolean;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly nowUtcIso: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly impact: LocalTripCancelImpact }>> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.cancel",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTripCancelOffline(params, tx),
  });
}

async function prepareTripCancelOffline(params: Parameters<typeof queueTripCancelOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      if (!params.confirmCancel) {
        throw new ExecutionAdapterError(
          "CONFIRMATION_REQUIRED",
          "confirm_cancel=true is required to cancel a trip."
        );
      }
      const impact = computeCancelImpactLocal({
        trip: bundle.trip,
        bookings: bundle.bookings,
        scheduleItems: bundle.scheduleItems,
        checklistItems: bundle.checklistItems,
        budget: bundle.budget,
        nowUtcIso: params.nowUtcIso,
      });
      if (
        params.expectedPreviewInputHash &&
        params.expectedPreviewInputHash !== impact.preview_input_hash
      ) {
        throw new ExecutionAdapterError(
          "PREVIEW_HASH_MISMATCH",
          "Cancel preview is stale; re-preview required before confirming."
        );
      }
      const ackHb = params.acknowledgeActiveHardBookings ?? false;
      if (impact.requires_hard_booking_acknowledgement && !ackHb) {
        throw new ExecutionAdapterError(
          "HARD_BOOKING_ACKNOWLEDGEMENT_REQUIRED",
          "Active HardBookings must be acknowledged before cancelling this trip."
        );
      }
      return {
        baseVersion: bundle.trip.version,
        payload: buildCleanPayload({
          rule_set_version: LIFECYCLE_RULE_SET_VERSION,
          preview_input_hash: impact.preview_input_hash,
          ...(params.previewToken ? { preview_token: params.previewToken } : {}),
          confirm_cancel: true,
          acknowledge_active_hard_bookings: ackHb,
        }),
        preimage: {
          baseRevision: bundle.trip.version,
          ruleSetVersion: LIFECYCLE_RULE_SET_VERSION,
          previewInputHash: impact.preview_input_hash,
          preImage: { status: bundle.trip.status },
          optimisticEffects: {
            trip: { status: "CANCELLED" },
          },
        },
        extra: { impact },
      };
}


export async function queueTripArchiveOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.archive",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTripArchiveOffline(params, tx),
  });
}

async function prepareTripArchiveOffline(params: Parameters<typeof queueTripArchiveOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      validateTripArchiveLocal(bundle.trip);
      return {
        baseVersion: bundle.trip.version,
        payload: {},
        preimage: {
          baseRevision: bundle.trip.version,
          ruleSetVersion: LIFECYCLE_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { status: bundle.trip.status, previous_status: bundle.trip.previousStatus ?? null },
          optimisticEffects: {
            trip: {
              status: "ARCHIVED",
              previous_status: bundle.trip.status,
            },
          },
        },
      };
}


export async function queueTripRestoreOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly restoreKind: "ARCHIVE" | "TRASH";
  readonly nowUtcIso?: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.restore",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTripRestoreOffline(params, tx),
  });
}

async function prepareTripRestoreOffline(params: Parameters<typeof queueTripRestoreOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, {
        tx,
        includeTrashed: true,
      });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      const { restoredStatus } = validateTripRestoreLocal({
        trip: bundle.trip,
        restoreKind: params.restoreKind,
        nowUtcIso: params.nowUtcIso,
      });
      return {
        baseVersion: bundle.trip.version,
        payload: { restore_kind: params.restoreKind },
        preimage: {
          baseRevision: bundle.trip.version,
          ruleSetVersion: LIFECYCLE_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: {
            status: bundle.trip.status,
            previous_status: bundle.trip.previousStatus ?? null,
            deleted_at: bundle.trip.deletedAt ?? null,
          },
          optimisticEffects: {
            trip: {
              status: restoredStatus,
              previous_status: null,
              deleted_at: null,
            },
          },
        },
      };
}


export async function queueTripUpdateBoundariesOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly proposed: {
    readonly start_at_utc?: string | null;
    readonly end_at_utc?: string | null;
    readonly start_timezone?: string | null;
    readonly end_timezone?: string | null;
  };
  readonly confirmHardBookingImpact?: boolean;
  readonly outOfRangeScheduleDecision?: "PARK_NEEDS_REVIEW" | null;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly nowUtcIso: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly impact: LocalTripBoundariesImpact }>> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.update_boundaries",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTripUpdateBoundariesOffline(params, tx),
  });
}

async function prepareTripUpdateBoundariesOffline(params: Parameters<typeof queueTripUpdateBoundariesOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripNotDeleted(bundle.trip);
      const providedFields = new Set(Object.keys(params.proposed));
      if (providedFields.size === 0) {
        throw new ExecutionAdapterError(
          "EMPTY_BOUNDARY_UPDATE",
          "Provide at least one boundary field to update."
        );
      }
      const impact = computeBoundariesImpactLocal({
        trip: bundle.trip,
        plan: bundle.plan,
        bookings: bundle.bookings,
        scheduleItems: bundle.scheduleItems,
        lodgings: bundle.lodgings,
        proposed: params.proposed,
        providedFields,
        nowUtcIso: params.nowUtcIso,
      });
      if (
        params.expectedPreviewInputHash &&
        params.expectedPreviewInputHash !== impact.preview_input_hash
      ) {
        throw new ExecutionAdapterError(
          "PREVIEW_HASH_MISMATCH",
          "Boundary preview is stale; re-preview required before Apply."
        );
      }
      if (!impact.can_apply) {
        throw new ExecutionAdapterError(
          impact.blocking_reasons[0] ?? "BOUNDARY_UPDATE_BLOCKED",
          "Proposed boundary update is blocked.",
          { blockingReasons: impact.blocking_reasons, details: { impact } }
        );
      }
      const confirmHb = params.confirmHardBookingImpact ?? false;
      if (impact.requires_hard_booking_confirmation && !confirmHb) {
        throw new ExecutionAdapterError(
          "HARD_BOOKING_CONFIRMATION_REQUIRED",
          "Out-of-range HardBookings require confirm_hard_booking_impact=true."
        );
      }
      if (
        impact.requires_schedule_item_decision &&
        params.outOfRangeScheduleDecision !== "PARK_NEEDS_REVIEW"
      ) {
        throw new ExecutionAdapterError(
          "SCHEDULE_IMPACT_DECISION_REQUIRED",
          "Out-of-range schedule items require out_of_range_schedule_decision='PARK_NEEDS_REVIEW'."
        );
      }

      // Optimistically park out-of-range schedule items into NEEDS_REVIEW (preserving DONE history!)
      const parkedItems: Record<string, unknown>[] = [];
      if (params.outOfRangeScheduleDecision === "PARK_NEEDS_REVIEW") {
        const outSet = new Set(impact.out_of_range_schedule_item_ids);
        for (const si of bundle.scheduleItems) {
          if (outSet.has(si.id) && si.data.execution_status !== "DONE") {
            parkedItems.push({
              ...si.data,
              id: si.id,
              plan_status: "NEEDS_REVIEW",
              day_index: null,
              version: si.version + 1,
            });
          }
        }
      }

      const wirePayload = buildCleanPayload({
        ...params.proposed,
        rule_set_version: LIFECYCLE_RULE_SET_VERSION,
        preview_input_hash: impact.preview_input_hash,
        ...(params.previewToken ? { preview_token: params.previewToken } : {}),
        confirm_hard_booking_impact: confirmHb,
        ...(params.outOfRangeScheduleDecision !== undefined &&
        params.outOfRangeScheduleDecision !== null
          ? { out_of_range_schedule_decision: params.outOfRangeScheduleDecision }
          : {}),
        ...(bundle.plan ? { expected_versions: { plan_revision: bundle.plan.version } } : {}),
      });

      return {
        baseVersion: bundle.trip.version,
        payload: wirePayload,
        preimage: {
          baseRevision: bundle.trip.version,
          ruleSetVersion: LIFECYCLE_RULE_SET_VERSION,
          previewInputHash: impact.preview_input_hash,
          preImage: {
            boundaries: impact.current_boundaries,
            schedule_items: parkedItems.map(
              (p) => bundle.scheduleItems.find((s) => s.id === p.id)?.data
            ),
          },
          optimisticEffects: {
            trip: {
              start_at_utc: impact.proposed_boundaries.start_at_utc,
              end_at_utc: impact.proposed_boundaries.end_at_utc,
              start_timezone: impact.proposed_boundaries.start_timezone,
              end_timezone: impact.proposed_boundaries.end_timezone,
            },
            ...(parkedItems.length > 0 ? { schedule_items: parkedItems } : {}),
            ...(bundle.plan && parkedItems.length > 0
              ? { trip_plan: bumpPlanWireRevision(bundle.plan.data) }
              : {}),
          },
        },
        extra: { impact },
      };
}


export async function queueTripSettingsUpdateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void>;
  readonly expectedSourceKey?: string;
  readonly patch: Readonly<Record<string, unknown>>;
  readonly resetToDefaults?: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly alertSettings: CanonicalTripAlertSettings }>> {
  const scopeId = tripScopeId(params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.settings.update",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: (tx) => prepareTripSettingsUpdateOffline(params, tx),
  });
}

async function prepareTripSettingsUpdateOffline(params: Parameters<typeof queueTripSettingsUpdateOffline>[0], tx?: EncryptedSqliteAdapter) {
      const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx });
      if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(bundle)) {
        throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "Saved records changed. Review the current source and renew decisions.");
      }
      assertTripSettingsMutable(bundle.trip);
      const { merged } = applyWarningSettingsPatchLocal({
        current: bundle.trip.alertSettings,
        patch: params.patch,
        resetToDefaults: params.resetToDefaults,
      });
      const wirePayload = params.resetToDefaults
        ? { reset_to_defaults: true }
        : buildCleanPayload({ ...params.patch });
      return {
        baseVersion: bundle.trip.version,
        payload: wirePayload,
        preimage: {
          baseRevision: bundle.trip.version,
          ruleSetVersion: LIFECYCLE_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { alert_settings: bundle.trip.alertSettings ?? DEFAULT_TRIP_ALERT_SETTINGS },
          optimisticEffects: {
            trip: { alert_settings: merged },
          },
        },
        extra: { alertSettings: merged },
      };
}


export { ExecutionDomainErrorTs };

/** Whitelisted semantic intent; callers never supply prepared images, hashes or queue IDs. */
export interface ExecutionEditorIntent {
  readonly commandType: PendingOperationRecord["commandType"];
  readonly entityId: string;
  readonly payload: Readonly<Record<string, unknown>>;
}
interface PreparedEditorIntent {
  readonly entityId?: string;
  readonly baseVersion: number | null;
  readonly payload: Readonly<Record<string, unknown>>;
  readonly preimage: { readonly baseRevision: number; readonly ruleSetVersion: string; readonly previewInputHash: string | null; readonly preImage: Readonly<Record<string, unknown>>; readonly optimisticEffects: ExecutionOptimisticEffects };
  readonly extra?: unknown;
}
async function prepareEditorIntent(params: { store: SyncStore; tripId: string; intent: ExecutionEditorIntent; clock?: ClockTrustSnapshot; clientCreatedAtIso: string; expectedSourceKey?: string }, tx?: EncryptedSqliteAdapter): Promise<PreparedEditorIntent> {
  const { intent } = params; const p = Object.fromEntries(Object.entries(intent.payload).filter(([key]) => !["expected_versions", "preview_input_hash", "preview_token", "rule_set_version"].includes(key)));
  const basis = await loadReadyTripBundle(params.store, params.tripId, { tx, includeTrashed: intent.commandType === "trip.restore" });
  if (params.expectedSourceKey && params.expectedSourceKey !== executionBundleSourceKey(basis)) throw new ExecutionAdapterError("STALE_EXECUTION_DRAFT", "The current authorized source changed. Renew the review.");
  const common = { store: params.store, tripId: params.tripId, operationId: "preparation-only", clientCreatedAtIso: params.clientCreatedAtIso, expectedSourceKey: params.expectedSourceKey };
  const manual = { manualTravelEstimates: p.manual_travel_estimates as readonly TravelEstimateDto[] | undefined, manualPlaceAvailabilities: p.manual_place_availabilities as readonly PlaceAvailabilityDto[] | undefined, manualOpeningOverrides: p.manual_opening_overrides as readonly PlaceOpeningOverrideDto[] | undefined };
  const trustedNow = () => { if (!params.clock || params.clock.anchorState !== "ANCHORED") throw new ExecutionAdapterError("TRUSTED_TIME_REQUIRED", "Reconnect to obtain current trusted trip time. Saved data and your draft remain available."); return params.clock.trustedNowUtcIso; };
  switch (intent.commandType) {
    case "schedule.item.create": return prepareScheduleItemCreate({ ...common, expectedSourceKey: undefined, itemId: intent.entityId, payload: p }, tx);
    case "schedule.item.update": return prepareScheduleItemUpdate({ ...common, expectedSourceKey: undefined, itemId: intent.entityId, patch: p }, tx);
    case "schedule.item.delete": return prepareScheduleItemDeleteOffline({ ...common, itemId: intent.entityId, returnToBackup: p.return_to_backup === true }, tx);
    case "schedule.item.set_status": return prepareScheduleItemSetStatusOffline({ ...common, itemId: intent.entityId, executionStatus: p.execution_status as "PLANNED" | "DONE" | "SKIPPED", returnToBackup: p.return_to_backup === true }, tx);
    case "schedule.item.pin_toggle": return prepareScheduleItemPinToggleOffline({ ...common, itemId: intent.entityId, pinned: p.pinned === true }, tx);
    case "schedule.ripple_shift.apply": return prepareRippleShiftApplyOffline({ ...common, ...manual, request: p.request as unknown as RippleShiftRequestDto }, tx);
    case "schedule.disruption.apply": return prepareDisruptionApplyOffline({ ...common, ...manual, request: p.request as unknown as DisruptionRecoveryRequestDto }, tx);
    case "schedule.transport.switch": return prepareTransportSwitchOffline({ ...common, ...manual, request: p.request as unknown as TransportSwitchRequestDto }, tx);
    case "booking.upsert": return prepareBookingUpsertOffline({ ...common, bookingId: intent.entityId, payload: p }, tx);
    case "booking.cancel": return prepareBookingCancelOffline({ ...common, bookingId: intent.entityId, reason: typeof p.reason === "string" ? p.reason : undefined, removeLinkedScheduleItems: p.remove_linked_schedule_items === true }, tx);
    case "needs_review.resolve": return prepareNeedsReviewResolveOffline({ ...common, entryKey: textFrom(p.entry_key), resolutionAction: p.resolution_action as "REATTACH" | "EDIT" | "MARK_CANCELLED", targetKind: p.target_kind as "LEG" | "TRANSIT" | "BOUNDARY_TRANSIT" | "DAY_TRIP" | undefined, targetId: typeof p.target_id === "string" ? p.target_id : undefined, scheduledDay: p.scheduled_day as number | null | undefined, bookingUpdates: p.booking_updates as Record<string, unknown> | undefined }, tx);
    case "lodging.upsert": return prepareLodgingUpsertOffline({ ...common, lodgingId: intent.entityId, payload: p }, tx);
    case "lodging.delete": return prepareLodgingDeleteOffline({ ...common, lodgingId: intent.entityId }, tx);
    case "checklist.item.create": return prepareChecklistItemCreateOffline({ ...common, checklistItemId: intent.entityId, title: textFrom(p.title), phase: p.phase as "OTHER", dueDate: p.due_date as string | null | undefined, notes: p.notes as string | undefined, linkedPlaceId: p.linked_place_id as string | null | undefined, linkedBookingId: p.linked_booking_id as string | null | undefined }, tx);
    case "checklist.item.update": return prepareChecklistItemUpdateOffline({ ...common, checklistItemId: intent.entityId, patch: p }, tx);
    case "checklist.item.set_status": return prepareChecklistItemSetStatusOffline({ ...common, checklistItemId: intent.entityId, status: p.status as "NOT_STARTED" | "IN_PROGRESS" | "DONE" | "SKIPPED" }, tx);
    case "checklist.item.delete": return prepareChecklistItemDeleteOffline({ ...common, checklistItemId: intent.entityId }, tx);
    case "trip.settings.update": return prepareTripSettingsUpdateOffline({ ...common, patch: Object.fromEntries(Object.entries(p).filter(([k]) => k !== "reset_to_defaults")), resetToDefaults: p.reset_to_defaults === true }, tx);
    case "trip.activate": {
      if (!params.clock) throw new ExecutionAdapterError("TRUSTED_TIME_REQUIRED", "Reconnect for current trusted activation time.");
      return prepareTripActivateOffline({ ...common, clock: params.clock }, tx);
    }
    case "trip.complete": return prepareTripCompleteOffline({ ...common, confirmComplete: p.confirm_complete === true }, tx);
    case "trip.cancel": return prepareTripCancelOffline({ ...common, confirmCancel: p.confirm_cancel === true, acknowledgeActiveHardBookings: p.acknowledge_active_hard_bookings === true, nowUtcIso: trustedNow() }, tx);
    case "trip.archive": return prepareTripArchiveOffline(common, tx);
    case "trip.restore": return prepareTripRestoreOffline({ ...common, restoreKind: p.restore_kind as "ARCHIVE" | "TRASH", nowUtcIso: p.restore_kind === "TRASH" ? trustedNow() : undefined }, tx);
    case "trip.update_boundaries": return prepareTripUpdateBoundariesOffline({ ...common, proposed: p, confirmHardBookingImpact: p.confirm_hard_booking_impact === true, outOfRangeScheduleDecision: p.out_of_range_schedule_decision as "PARK_NEEDS_REVIEW" | null | undefined, nowUtcIso: trustedNow() }, tx);
    default: throw new ExecutionAdapterError("EDITOR_NOT_SUPPORTED", "This change belongs to its existing R1.1 recovery editor.");
  }
}
function textFrom(value: unknown): string { return typeof value === "string" ? value : ""; }

export async function previewExecutionEditorIntent(params: { store: SyncStore; tripId: string; intent: ExecutionEditorIntent; clock?: ClockTrustSnapshot; clientCreatedAtIso: string; operationId?: string }) {
  const run = async (tx?: EncryptedSqliteAdapter) => {
    const bundle = await loadReadyTripBundle(params.store, params.tripId, { tx, includeTrashed: params.intent.commandType === "trip.restore" });
    const sourceKey = executionBundleSourceKey(bundle);
    const prepared = await prepareEditorIntent(params, tx);
    return { sourceKey, prepared, plan: bundle.plan, items: bundle.scheduleItems, bookings: bundle.bookings, lodgings: bundle.lodgings, checklist: bundle.checklistItems, trip: bundle.trip };
  };
  return params.operationId ? params.store.withExecutionRecoveryBasis(params.operationId, (op, tx) => {
    if (op.commandType !== params.intent.commandType || op.entityId !== params.intent.entityId || op.scopeId !== tripScopeId(params.tripId)) throw new ExecutionAdapterError("RECOVERY_SCOPE_CHANGED", "The identified change no longer matches this editor.");
    return run(tx);
  }) : run();
}

export async function loadExecutionRecoveryEditor(store: SyncStore, operationId: string) {
  return store.withExecutionRecoveryBasis(operationId, async (operation, tx) => {
    const tripId = operation.scopeId?.startsWith("trip:") ? operation.scopeId.slice(5) : "";
    if (!tripId) throw new ExecutionAdapterError("RECOVERY_SCOPE_CHANGED", "This change has no accessible trip scope.");
    const bundle = await loadReadyTripBundle(store, tripId, { tx, includeTrashed: operation.commandType === "trip.restore" });
    const preimage = await store.getExecutionPreimage(operationId, tx);
    return { operation, preimage, ...bundle };
  });
}

export async function reapplyExecutionEditorIntent(params: { store: SyncStore; operationId: string; replacementOperationId: string; tripId: string; intent: ExecutionEditorIntent; expectedSourceKey: string; clock?: ClockTrustSnapshot; clientCreatedAtIso: string; onBeforeCommitInTx?: (tx: EncryptedSqliteAdapter) => Promise<void> }) {
  return params.store.resolveRepreviewReapply({ operationId: params.operationId, replacementOperationId: params.replacementOperationId, clientCreatedAtIso: params.clientCreatedAtIso, onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareExecutionInTx: async (operation, tx) => {
      if (operation.commandType !== params.intent.commandType || operation.entityId !== params.intent.entityId || operation.scopeId !== tripScopeId(params.tripId)) throw new ExecutionAdapterError("RECOVERY_SCOPE_CHANGED", "The identified change no longer matches this editor.");
      const prepared = await prepareEditorIntent(params, tx);
      return { updatedPayload: prepared.payload, updatedBaseVersion: Math.max(0, prepared.baseVersion ?? prepared.preimage.baseRevision), updatedRuleSetVersion: prepared.preimage.ruleSetVersion, updatedPreviewInputHash: prepared.preimage.previewInputHash ?? undefined, updatedExecutionPreImage: prepared.preimage.preImage, updatedExecutionOptimisticEffects: prepared.preimage.optimisticEffects };
    },
  });
}
