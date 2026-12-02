/**
 * Isolated pure TypeScript preview & temporal conformance prototype for Sprint 0
 * ROUTE-01 and TIME-01 (test-only; excluded from production Android/iOS bundles).
 *
 * Implements the shared versioned rule specification independently in TypeScript
 * (using Node/Hermes-standard `Intl.DateTimeFormat` and SHA-256 JCS hashing) so
 * mobile optimistic previews match Python server authority identically.
 */

import crypto from "node:crypto";

export const MAX_TRIP_LEGS = 30;
export const MAX_TRIP_DAYS = 90;

export type OvernightKind = "NONE" | "ON_TRANSPORT" | "TRANSIT_LODGING";
export type TransitStatus = "UNSPECIFIED" | "SPECIFIED";
export type LocalTimeStatus = "UNAMBIGUOUS" | "AMBIGUOUS_LOCAL_TIME" | "NONEXISTENT_LOCAL_TIME";

export interface BoundaryPointDto {
  readonly location_code: string;
  readonly country_code: string;
  readonly timezone: string;
}

export interface CandidateMainStopDto {
  readonly stop_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly timezone: string;
  readonly nights: number;
  readonly estimated_minor: number | null;
}

export interface CandidateDayTripDto {
  readonly day_trip_id: string;
  readonly base_stop_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly estimated_minor: number | null;
}

export interface TransitWaypointDto {
  readonly waypoint_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly layover_minutes?: number;
  readonly transit_hotel_night?: boolean;
}

export interface TransitSegmentDto {
  readonly segment_id: string;
  readonly origin_code: string;
  readonly destination_code: string;
  readonly mode: string;
  readonly duration_minutes: number;
  readonly waypoints?: readonly TransitWaypointDto[];
}

export interface TransitOptionDto {
  readonly option_id: string;
  readonly label: string;
  readonly mode: string;
  readonly segments: readonly TransitSegmentDto[];
  readonly door_to_door_buffer_minutes?: number;
  readonly overnight_kind: OvernightKind;
  readonly overnight_nights: number;
  readonly included_in_main_ticket?: boolean;
  readonly estimated_minor?: number | null;
}

export interface CandidateTransitDto {
  readonly transit_id: string;
  readonly from_stop_id: string;
  readonly to_stop_id: string;
  readonly status: TransitStatus;
  readonly options?: readonly TransitOptionDto[];
  readonly selected_option_id?: string | null;
  readonly estimated_minor: number | null;
  readonly estimated_duration_minutes: number | null;
  readonly overnight_kind: OvernightKind;
  readonly overnight_nights: number;
  readonly included_in_main_ticket: boolean;
}

export interface CandidateRouteDto {
  readonly route_id: string;
  readonly route_revision: number;
  readonly total_days: number;
  readonly expected_travelers: number;
  readonly main_stops: readonly CandidateMainStopDto[];
  readonly transits: readonly CandidateTransitDto[];
  readonly day_trips: readonly CandidateDayTripDto[];
  readonly day_budget_contexts: readonly [number, string][];
  readonly start_boundary: BoundaryPointDto | null;
  readonly end_boundary: BoundaryPointDto | null;
}

export interface CandidateRouteValidationResult {
  readonly structural_errors: readonly string[];
  readonly completeness_issues: readonly string[];
  readonly country_reentry_warnings: readonly string[];
  readonly distinct_countries: readonly string[];
  readonly total_allocated_nights: number;
  readonly expected_nights: number;
  readonly is_structurally_valid: boolean;
  readonly is_complete_for_standard_finalize: boolean;
  readonly estimate_status: "COMPLETE" | "INCOMPLETE_ESTIMATE";
}

export function canonicalizeJcs(value: unknown): string {
  if (value === null) {
    return "null";
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "number") {
    if (!Number.isInteger(value)) {
      throw new TypeError("Floating-point values are forbidden in deterministic domain hashes.");
    }
    return String(value);
  }
  if (typeof value === "string") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalizeJcs(item)).join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record).sort();
    const parts = keys.map((k) => `${JSON.stringify(k)}:${canonicalizeJcs(record[k])}`);
    return `{${parts.join(",")}}`;
  }
  throw new TypeError(`Unsupported type for JCS canonicalization: ${typeof value}`);
}

export function computeJcsSha256(payload: Record<string, unknown>): string {
  return crypto.createHash("sha256").update(canonicalizeJcs(payload), "utf8").digest("hex");
}

function normCode(raw: string): string {
  return raw.trim().toUpperCase();
}

export function detectCountryReentries(countries: readonly string[]): string[] {
  const compressed: string[] = [];
  for (const raw of countries) {
    const code = normCode(raw);
    if (!code) {
      continue;
    }
    if (compressed.length === 0 || compressed[compressed.length - 1] !== code) {
      compressed.push(code);
    }
  }
  const seen = new Set<string>();
  const reentered: string[] = [];
  for (const code of compressed) {
    if (seen.has(code) && !reentered.includes(code)) {
      reentered.push(code);
    }
    seen.add(code);
  }
  return reentered;
}

export function validateCandidateRouteTs(route: CandidateRouteDto): CandidateRouteValidationResult {
  const structuralErrors: string[] = [];
  const completenessIssues: string[] = [];

  if (route.total_days < 1) {
    structuralErrors.push("INVALID_TOTAL_DAYS");
  } else if (route.total_days > MAX_TRIP_DAYS) {
    structuralErrors.push("EXCEEDS_MAX_DAYS");
  }
  if (route.expected_travelers < 1) {
    structuralErrors.push("INVALID_EXPECTED_TRAVELERS");
  }
  if (route.main_stops.length < 1) {
    structuralErrors.push("NO_MAIN_STOP");
  } else if (route.main_stops.length > MAX_TRIP_LEGS) {
    structuralErrors.push("EXCEEDS_MAX_LEGS");
  }

  const stopIds = route.main_stops.map((s) => s.stop_id);
  const stopIdSet = new Set(stopIds);
  if (stopIdSet.size !== stopIds.length) {
    structuralErrors.push("DUPLICATE_STOP_ID");
  }
  const transitIds = route.transits.map((t) => t.transit_id);
  if (new Set(transitIds).size !== transitIds.length) {
    structuralErrors.push("DUPLICATE_TRANSIT_ID");
  }
  const dayTripIds = route.day_trips.map((dt) => dt.day_trip_id);
  if (new Set(dayTripIds).size !== dayTripIds.length) {
    structuralErrors.push("DUPLICATE_DAY_TRIP_ID");
  }
  for (const stop of route.main_stops) {
    if (stop.nights < 0) {
      structuralErrors.push(`NEGATIVE_STOP_NIGHTS:${stop.stop_id}`);
    }
  }
  for (const tr of route.transits) {
    if (tr.overnight_nights < 0) {
      structuralErrors.push(`NEGATIVE_TRANSIT_NIGHTS:${tr.transit_id}`);
    }
    if (tr.overnight_kind === "NONE" && tr.overnight_nights > 0) {
      structuralErrors.push(`INVALID_OVERNIGHT_COMBINATION:${tr.transit_id}`);
    }
    if (tr.overnight_kind !== "NONE" && tr.overnight_nights < 1) {
      structuralErrors.push(`INVALID_OVERNIGHT_COMBINATION:${tr.transit_id}`);
    }
    const opts = tr.options ?? [];
    const optIds = new Set(opts.map((o) => o.option_id));
    if (optIds.size !== opts.length) {
      structuralErrors.push(`DUPLICATE_OPTION_ID:${tr.transit_id}`);
    }
    if (tr.selected_option_id !== undefined && tr.selected_option_id !== null) {
      if (!optIds.has(tr.selected_option_id)) {
        structuralErrors.push(`UNKNOWN_SELECTED_OPTION:${tr.transit_id}`);
      }
    }
    for (const opt of opts) {
      if (opt.overnight_nights < 0) {
        structuralErrors.push(`INVALID_OPTION_OVERNIGHT:${opt.option_id}`);
      } else if (opt.overnight_kind === "NONE" && opt.overnight_nights > 0) {
        structuralErrors.push(`INVALID_OPTION_OVERNIGHT:${opt.option_id}`);
      } else if (opt.overnight_kind !== "NONE" && opt.overnight_nights < 1) {
        structuralErrors.push(`INVALID_OPTION_OVERNIGHT:${opt.option_id}`);
      }
    }
  }

  for (let i = 0; i < route.main_stops.length - 1; i += 1) {
    const cur = route.main_stops[i];
    const nxt = route.main_stops[i + 1];
    if (cur && nxt && normCode(cur.city_code) === normCode(nxt.city_code)) {
      structuralErrors.push(`ADJACENT_DUPLICATE_CITY:${cur.stop_id}:${nxt.stop_id}`);
    }
  }

  const expectedTransits = Math.max(0, route.main_stops.length - 1);
  if (route.transits.length !== expectedTransits) {
    structuralErrors.push(
      `TRANSIT_COUNT_MISMATCH:expected=${expectedTransits}:actual=${route.transits.length}`
    );
  } else {
    for (let i = 0; i < route.transits.length; i += 1) {
      const tr = route.transits[i];
      const fromStop = route.main_stops[i];
      const toStop = route.main_stops[i + 1];
      if (tr && fromStop && toStop) {
        if (tr.from_stop_id !== fromStop.stop_id || tr.to_stop_id !== toStop.stop_id) {
          structuralErrors.push(`TRANSIT_ENDPOINTS_MISMATCH:${tr.transit_id}`);
        }
      }
    }
  }

  for (const dt of route.day_trips) {
    if (!stopIdSet.has(dt.base_stop_id)) {
      structuralErrors.push(`ORPHAN_DAY_TRIP:${dt.day_trip_id}`);
    }
  }

  if (!route.start_boundary || !route.start_boundary.location_code.trim()) {
    completenessIssues.push("MISSING_START_BOUNDARY");
  }
  if (!route.end_boundary || !route.end_boundary.location_code.trim()) {
    completenessIssues.push("MISSING_END_BOUNDARY");
  }

  const daySeen = new Set<number>();
  let dayBad = false;
  for (const [dayIdx, ctxStopId] of route.day_budget_contexts) {
    if (dayIdx < 1 || dayIdx > route.total_days || !stopIdSet.has(ctxStopId)) {
      dayBad = true;
    }
    if (daySeen.has(dayIdx)) {
      completenessIssues.push(`DUPLICATE_DAY_BUDGET_CONTEXT:${dayIdx}`);
    }
    daySeen.add(dayIdx);
  }
  if (dayBad || daySeen.size !== Math.max(1, route.total_days)) {
    completenessIssues.push("INCOMPLETE_DAY_BUDGET_CONTEXTS");
  }

  const expectedNights = Math.max(0, route.total_days - 1);
  const allocatedNights =
    route.main_stops.reduce((acc, s) => acc + Math.max(0, s.nights), 0) +
    route.transits.reduce((acc, t) => acc + Math.max(0, t.overnight_nights), 0);
  if (allocatedNights !== expectedNights) {
    completenessIssues.push(
      `NIGHT_ALLOCATION_MISMATCH:allocated=${allocatedNights}:expected=${expectedNights}`
    );
  }

  for (const stop of route.main_stops) {
    if (stop.estimated_minor === null) {
      completenessIssues.push(`MISSING_STOP_ESTIMATE:${stop.stop_id}`);
    }
  }
  for (const tr of route.transits) {
    if (
      !tr.included_in_main_ticket &&
      (tr.estimated_minor === null || tr.estimated_duration_minutes === null)
    ) {
      completenessIssues.push(`MISSING_TRANSIT_ESTIMATE:${tr.transit_id}`);
    }
  }

  const reentries = detectCountryReentries(route.main_stops.map((s) => s.country_code));
  const distinctCountries = Array.from(
    new Set(route.main_stops.map((s) => normCode(s.country_code)))
  );

  const isStructurallyValid = structuralErrors.length === 0;
  const isComplete = isStructurallyValid && completenessIssues.length === 0;
  return {
    structural_errors: structuralErrors,
    completeness_issues: completenessIssues,
    country_reentry_warnings: reentries,
    distinct_countries: distinctCountries,
    total_allocated_nights: allocatedNights,
    expected_nights: expectedNights,
    is_structurally_valid: isStructurallyValid,
    is_complete_for_standard_finalize: isComplete,
    estimate_status: isComplete ? "COMPLETE" : "INCOMPLETE_ESTIMATE",
  };
}

// ---------------------------------------------------------------------------
// Pure TypeScript IANA Temporal Probing (Intl.DateTimeFormat, Zero Dependencies)
// ---------------------------------------------------------------------------

export interface TsLocalTimeCandidate {
  readonly utc_iso: string;
  readonly utc_ms: number;
  readonly offset_seconds: number;
  readonly fold: 0 | 1;
}

export interface TsLocalTimeProbe {
  readonly status: LocalTimeStatus;
  readonly candidates: readonly TsLocalTimeCandidate[];
  readonly next_valid_utc_iso: string | null;
  readonly gap_duration_seconds: number;
}

const formatterCache = new Map<string, Intl.DateTimeFormat>();

function getFormatter(ianaTimezone: string): Intl.DateTimeFormat {
  let fmt = formatterCache.get(ianaTimezone);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: ianaTimezone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    formatterCache.set(ianaTimezone, fmt);
  }
  return fmt;
}

function utcMsToLocalWallMs(utcMs: number, ianaTimezone: string): number {
  const parts = getFormatter(ianaTimezone).formatToParts(new Date(utcMs));
  let year = 0;
  let month = 0;
  let day = 0;
  let hour = 0;
  let minute = 0;
  let second = 0;
  for (const part of parts) {
    if (part.type === "year") year = Number(part.value);
    else if (part.type === "month") month = Number(part.value);
    else if (part.type === "day") day = Number(part.value);
    else if (part.type === "hour") hour = Number(part.value) % 24;
    else if (part.type === "minute") minute = Number(part.value);
    else if (part.type === "second") second = Number(part.value);
  }
  return Date.UTC(year, month - 1, day, hour, minute, second);
}

function offsetMsAtUtc(utcMs: number, ianaTimezone: string): number {
  return utcMsToLocalWallMs(utcMs, ianaTimezone) - utcMs;
}

function formatUtcIso(utcMs: number): string {
  return new Date(utcMs).toISOString().replace(".000Z", "Z");
}

function parseIsoDate(dateStr: string): [number, number, number] {
  const parts = dateStr.split("-").map(Number);
  return [parts[0] ?? 0, parts[1] ?? 1, parts[2] ?? 1];
}

function parseIsoTime(timeStr: string): [number, number, number] {
  const parts = timeStr.split(":").map(Number);
  return [parts[0] ?? 0, parts[1] ?? 0, parts[2] ?? 0];
}

export function probeLocalTimeTs(
  localDateIso: string,
  localTimeIso: string,
  ianaTimezone: string
): TsLocalTimeProbe {
  const [year, month, day] = parseIsoDate(localDateIso);
  const [hour, minute, second] = parseIsoTime(localTimeIso);
  const targetWallMs = Date.UTC(year, month - 1, day, hour, minute, second);

  const sampleOffsets = new Set<number>([
    offsetMsAtUtc(targetWallMs - 24 * 3600_000, ianaTimezone),
    offsetMsAtUtc(targetWallMs - 12 * 3600_000, ianaTimezone),
    offsetMsAtUtc(targetWallMs, ianaTimezone),
    offsetMsAtUtc(targetWallMs + 12 * 3600_000, ianaTimezone),
    offsetMsAtUtc(targetWallMs + 24 * 3600_000, ianaTimezone),
  ]);

  const matchingUtc = new Set<number>();
  for (const offMs of sampleOffsets) {
    const candidateUtc = targetWallMs - offMs;
    if (utcMsToLocalWallMs(candidateUtc, ianaTimezone) === targetWallMs) {
      matchingUtc.add(candidateUtc);
    }
  }

  const sortedUtc = Array.from(matchingUtc).sort((a, b) => a - b);
  if (sortedUtc.length === 1) {
    const utcMs = sortedUtc[0]!;
    return {
      status: "UNAMBIGUOUS",
      candidates: [
        {
          utc_iso: formatUtcIso(utcMs),
          utc_ms: utcMs,
          offset_seconds: Math.round(offsetMsAtUtc(utcMs, ianaTimezone) / 1000),
          fold: 0,
        },
      ],
      next_valid_utc_iso: null,
      gap_duration_seconds: 0,
    };
  }
  if (sortedUtc.length >= 2) {
    const first = sortedUtc[0]!;
    const second = sortedUtc[1]!;
    return {
      status: "AMBIGUOUS_LOCAL_TIME",
      candidates: [
        {
          utc_iso: formatUtcIso(first),
          utc_ms: first,
          offset_seconds: Math.round(offsetMsAtUtc(first, ianaTimezone) / 1000),
          fold: 0,
        },
        {
          utc_iso: formatUtcIso(second),
          utc_ms: second,
          offset_seconds: Math.round(offsetMsAtUtc(second, ianaTimezone) / 1000),
          fold: 1,
        },
      ],
      next_valid_utc_iso: null,
      gap_duration_seconds: 0,
    };
  }

  // NONEXISTENT_LOCAL_TIME: binary search exact first valid UTC second after the gap.
  let lo = Math.floor((targetWallMs - 36 * 3600_000) / 1000);
  let hi = Math.floor((targetWallMs + 36 * 3600_000) / 1000);
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (utcMsToLocalWallMs(mid * 1000, ianaTimezone) >= targetWallMs) {
      hi = mid;
    } else {
      lo = mid + 1;
    }
  }
  const firstValidMs = lo * 1000;
  const gapSec = Math.round(
    (offsetMsAtUtc(firstValidMs, ianaTimezone) - offsetMsAtUtc(firstValidMs - 1000, ianaTimezone)) /
      1000
  );
  return {
    status: "NONEXISTENT_LOCAL_TIME",
    candidates: [],
    next_valid_utc_iso: formatUtcIso(firstValidMs),
    gap_duration_seconds: Math.max(0, gapSec),
  };
}

export function evaluateDatelineTransitTs(params: {
  departure: { local_date: string; local_time: string; iana_timezone: string };
  arrival: { local_date: string; local_time: string; iana_timezone: string };
}): {
  elapsed_minutes: number;
  local_calendar_day_delta: number;
  day_delta_badge: string;
} {
  const depProbe = probeLocalTimeTs(
    params.departure.local_date,
    params.departure.local_time,
    params.departure.iana_timezone
  );
  const arrProbe = probeLocalTimeTs(
    params.arrival.local_date,
    params.arrival.local_time,
    params.arrival.iana_timezone
  );
  if (depProbe.status !== "UNAMBIGUOUS" || arrProbe.status !== "UNAMBIGUOUS") {
    throw new Error("Expected unambiguous conformance transit endpoints.");
  }
  const depUtc = depProbe.candidates[0]!.utc_ms;
  const arrUtc = arrProbe.candidates[0]!.utc_ms;
  if (arrUtc <= depUtc) {
    throw new Error("Arrival UTC instant must be strictly after departure UTC instant.");
  }
  const elapsedMinutes = Math.floor((arrUtc - depUtc) / 60_000);
  const [dy, dm, dd] = parseIsoDate(params.departure.local_date);
  const [ay, am, ad] = parseIsoDate(params.arrival.local_date);
  const dayDelta = Math.round(
    (Date.UTC(ay, am - 1, ad) - Date.UTC(dy, dm - 1, dd)) / 86_400_000
  );
  let badge = "";
  if (dayDelta < 0) {
    badge = dayDelta === -1 ? "(-1 day)" : `(${dayDelta} days)`;
  } else if (dayDelta > 0) {
    badge = dayDelta === 1 ? "(+1 day)" : `(+${dayDelta} days)`;
  }
  return {
    elapsed_minutes: elapsedMinutes,
    local_calendar_day_delta: dayDelta,
    day_delta_badge: badge,
  };
}
