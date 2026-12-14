/**
 * Pure TypeScript, Hermes-safe mirror of Python `evaluate_schedule_conflicts` (R1.2-B1).
 *
 * Matches Python Red/Yellow conflict evaluation, trip-only overrides, whole-visit interval
 * containment, cross-midnight windows, HardBooking check-in buffers, pure-geometry
 * backtracking, per-finding dismissals, and deterministic ordering bit-for-bit.
 */

import {
  TimeDomainErrorTs,
  formatUtcIsoTs,
  offsetSecondsAtUtcTs,
  resolveLocalTimeTs,
  utcMsToLocalWallPartsTs,
} from "../time";
import {
  type BookingSnapshotDto,
  type ConflictSeverity,
  DINNER_WINDOW_END_MINUTE,
  DINNER_WINDOW_START_MINUTE,
  EXECUTION_RULE_SET_VERSION,
  ExecutionDomainErrorTs,
  type ExecutionScheduleContextDto,
  type ExecutionScheduleItemDto,
  type GeoPointDto,
  LUNCH_WINDOW_END_MINUTE,
  LUNCH_WINDOW_START_MINUTE,
  type LegExecutionContextDto,
  type LocalTimeWindowDto,
  type PlaceAvailabilityDto,
  type PlaceOpeningOverrideDto,
  RED_CONFLICT_CODES,
  SELF_DRIVE_MODES,
  type TransportMode,
  type TravelEstimateDto,
  cmpStr,
  cmpStrArray,
  hashCanonicalPayloadTs,
  haversineDistanceMetersTs,
  parseLocalTimeStrictTs,
  parseUtcStrictTs,
  validateExecutionContextTs,
} from "./types";

export const FREE_REST_RESET_GAP_MINUTES = 30;
export const MIN_FREE_REST_MEAL_OVERLAP_MINUTES = 30;
export const BACKTRACKING_MIN_LEG_METERS = 500;

export interface ResolvedExecutionItemTs {
  readonly item: ExecutionScheduleItemDto;
  readonly start_utc_ms: number | null;
  readonly end_utc_ms: number | null;
  readonly start_utc_iso: string | null;
  readonly end_utc_iso: string | null;
  readonly local_date: string | null;
  readonly local_start_minute: number | null;
  readonly local_start_second: number | null;
  readonly local_end_minute: number | null;
  readonly end_local_date: string | null;
  readonly offset_seconds: number | null;
  readonly fold: 0 | 1 | null;
  readonly effective_check_in_buffer_minutes: number;
}

export interface ScheduleConflictFindingDto {
  readonly code: string;
  readonly severity: ConflictSeverity;
  readonly dismissible: boolean;
  readonly affected_item_ids: readonly string[];
  readonly finding_fingerprint: string;
  readonly input_revision_hash: string;
  readonly details: Readonly<Record<string, unknown>>;
}

export interface ExecutionDiagnosticDto {
  readonly code: string;
  readonly affected_item_ids: readonly string[];
  readonly detail_key: string;
  readonly details: Readonly<Record<string, unknown>>;
}

export interface ScheduleConflictEvaluationDto {
  readonly rule_set_version: string;
  readonly tzdb_version: string;
  readonly ordered_item_ids: readonly string[];
  readonly red_errors: readonly ScheduleConflictFindingDto[];
  readonly yellow_warnings: readonly ScheduleConflictFindingDto[];
  readonly dismissed_warnings: readonly ScheduleConflictFindingDto[];
  readonly diagnostics: readonly ExecutionDiagnosticDto[];
}

function sortDict(obj: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const k of Object.keys(obj).sort()) {
    out[k] = obj[k];
  }
  return out;
}

export function makeConflictFindingTs(params: {
  readonly code: string;
  readonly severity: ConflictSeverity;
  readonly affected_item_ids: readonly string[];
  readonly scope_key: string;
  readonly material_inputs: Record<string, unknown>;
  readonly details: Record<string, unknown>;
}): ScheduleConflictFindingDto {
  const canonicalIds = [...params.affected_item_ids];
  const fingerprint = hashCanonicalPayloadTs({
    affected_item_ids: canonicalIds,
    code: params.code,
    scope_key: params.scope_key,
  });
  const inputHash = hashCanonicalPayloadTs({
    code: params.code,
    material_inputs: params.material_inputs,
  });
  return {
    affected_item_ids: canonicalIds,
    code: params.code,
    details: sortDict(params.details),
    dismissible: params.severity === "YELLOW",
    finding_fingerprint: fingerprint,
    input_revision_hash: inputHash,
    severity: params.severity,
  };
}

function dateDiffDays(startIso: string, endIso: string): number {
  const [sy, sm, sd] = startIso.split("-").map(Number);
  const [ey, em, ed] = endIso.split("-").map(Number);
  return Math.round(
    (Date.UTC(ey!, em! - 1, ed!) - Date.UTC(sy!, sm! - 1, sd!)) / 86_400_000
  );
}

export function resolveExecutionItemTs(
  item: ExecutionScheduleItemDto,
  bookingById: ReadonlyMap<string, BookingSnapshotDto>
): ResolvedExecutionItemTs {
  const linkedBk = item.booking_id ? bookingById.get(item.booking_id) : undefined;
  let effBuf = item.check_in_buffer_minutes ?? 0;
  if (linkedBk && (linkedBk.check_in_buffer_minutes ?? 0) > effBuf) {
    effBuf = linkedBk.check_in_buffer_minutes ?? 0;
  }

  if (item.time_basis === "FIXED_INSTANT") {
    const sParsed = parseUtcStrictTs(item.start_utc, "item.start_utc");
    const eParsed = parseUtcStrictTs(item.end_utc, "item.end_utc");
    const sLocal = utcMsToLocalWallPartsTs(sParsed.utc_ms, item.iana_timezone);
    const eLocal = utcMsToLocalWallPartsTs(eParsed.utc_ms, item.iana_timezone);
    const startMin = sLocal.hour * 60 + sLocal.minute;
    const dayDiff = dateDiffDays(sLocal.local_date, eLocal.local_date);
    const endMin =
      dayDiff * 1440 + eLocal.hour * 60 + eLocal.minute + (eLocal.second > 0 ? 1 : 0);
    const offSec = offsetSecondsAtUtcTs(sParsed.utc_ms, item.iana_timezone);
    return {
      item,
      start_utc_ms: sParsed.utc_ms,
      end_utc_ms: eParsed.utc_ms,
      start_utc_iso: sParsed.utc_iso,
      end_utc_iso: eParsed.utc_iso,
      local_date: sLocal.local_date,
      local_start_minute: startMin,
      local_start_second: sLocal.hour * 3600 + sLocal.minute * 60 + sLocal.second,
      local_end_minute: endMin,
      end_local_date: eLocal.local_date,
      offset_seconds: offSec,
      fold: 0,
      effective_check_in_buffer_minutes: effBuf,
    };
  }

  if (item.time_basis === "FIXED_LOCAL") {
    let cand;
    try {
      cand = resolveLocalTimeTs(item.local_date!, item.local_time!, item.iana_timezone, {
        ambiguous_policy: item.ambiguous_policy ?? "REJECT",
        nonexistent_policy: item.nonexistent_policy ?? "REJECT",
      });
    } catch (err) {
      if (
        err instanceof TimeDomainErrorTs &&
        (err.code === "AMBIGUOUS_LOCAL_TIME" || err.code === "NONEXISTENT_LOCAL_TIME")
      ) {
        throw new ExecutionDomainErrorTs(
          "UNRESOLVED_DST_TIME",
          `Item ${item.item_id} has unresolved DST time (${err.code}).`,
          { dst_status: err.code, item_id: item.item_id }
        );
      }
      throw err;
    }
    const sMs = cand.utc_ms;
    const eMs = sMs + item.duration_minutes * 60_000;
    const eLocal = utcMsToLocalWallPartsTs(eMs, item.iana_timezone);
    const startParts = parseLocalTimeStrictTs(cand.local_time, "cand.local_time");
    const startMin = startParts.hour * 60 + startParts.minute;
    const dayDiff = dateDiffDays(cand.local_date, eLocal.local_date);
    const endMin =
      dayDiff * 1440 + eLocal.hour * 60 + eLocal.minute + (eLocal.second > 0 ? 1 : 0);
    return {
      item,
      start_utc_ms: sMs,
      end_utc_ms: eMs,
      start_utc_iso: cand.utc_iso,
      end_utc_iso: formatUtcIsoTs(eMs),
      local_date: cand.local_date,
      local_start_minute: startMin,
      local_start_second: startParts.hour * 3600 + startParts.minute * 60 + startParts.second,
      local_end_minute: endMin,
      end_local_date: eLocal.local_date,
      offset_seconds: cand.offset_seconds,
      fold: cand.fold,
      effective_check_in_buffer_minutes: effBuf,
    };
  }

  // RELATIVE_DAY: strictly NO fabricated UTC instants.
  if (item.local_time === undefined || item.local_time === null) {
    return {
      item,
      start_utc_ms: null,
      end_utc_ms: null,
      start_utc_iso: null,
      end_utc_iso: null,
      local_date: null,
      local_start_minute: null,
      local_start_second: null,
      local_end_minute: null,
      end_local_date: null,
      offset_seconds: null,
      fold: null,
      effective_check_in_buffer_minutes: effBuf,
    };
  }
  const t = parseLocalTimeStrictTs(item.local_time, "item.local_time");
  const startMin = t.hour * 60 + t.minute;
  const startSec = t.hour * 3600 + t.minute * 60 + t.second;
  return {
    item,
    start_utc_ms: null,
    end_utc_ms: null,
    start_utc_iso: null,
    end_utc_iso: null,
    local_date: null,
    local_start_minute: startMin,
    local_start_second: startSec,
    local_end_minute: startMin + item.duration_minutes,
    end_local_date: null,
    offset_seconds: null,
    fold: null,
    effective_check_in_buffer_minutes: effBuf,
  };
}

function ceilMinutesFromMs(diffMs: number): number {
  if (diffMs <= 0) return 0;
  return Math.ceil(diffMs / 60_000);
}

function resolveItemLocationTs(
  item: ExecutionScheduleItemDto,
  avail: PlaceAvailabilityDto | undefined
): GeoPointDto | null {
  if (item.location) return item.location;
  if (avail?.location) return avail.location;
  return null;
}

function isGeometryBacktrackingTs(a: GeoPointDto, b: GeoPointDto, c: GeoPointDto): {
  readonly flagged: boolean;
  readonly d_ab: number;
  readonly d_bc: number;
  readonly d_ac: number;
} {
  const d_ab = haversineDistanceMetersTs(a, b);
  const d_bc = haversineDistanceMetersTs(b, c);
  const d_ac = haversineDistanceMetersTs(a, c);
  const flagged =
    d_ab >= BACKTRACKING_MIN_LEG_METERS &&
    d_bc >= BACKTRACKING_MIN_LEG_METERS &&
    d_ac < d_ab &&
    (d_ab + d_bc) * 2 > 3 * Math.max(d_ac, 1);
  return { flagged, d_ab, d_bc, d_ac };
}

function normalizedOvernightTailsTs(
  windows?: readonly LocalTimeWindowDto[]
): LocalTimeWindowDto[] {
  const tails: LocalTimeWindowDto[] = [];
  for (const w of windows ?? []) {
    if (w.end_minute > 1440) {
      tails.push({
        start_minute: Math.max(0, w.start_minute - 1440),
        end_minute: w.end_minute - 1440,
      });
    } else {
      tails.push({ start_minute: w.start_minute, end_minute: w.end_minute });
    }
  }
  return tails;
}

/**
 * Decompose a dated visit `[start_utc, end_utc)` into constant-offset local-second segments.
 *
 * Splitting at every exact UTC offset transition inside `(start_utc, end_utc)` guarantees
 * whole-visit opening and peak-hour evaluation across DST folds and spring-forward gaps,
 * matching Python `_decompose_visit_local_second_segments` bit-for-bit.
 */
function decomposeVisitLocalSecondSegmentsTs(
  res: ResolvedExecutionItemTs
): ReadonlyArray<readonly [number, number]> {
  if (res.start_utc_ms === null || res.end_utc_ms === null || res.local_date === null) {
    return [];
  }
  const startSec = Math.floor(res.start_utc_ms / 1000);
  const endSec = Math.floor(res.end_utc_ms / 1000);
  if (endSec <= startSec) {
    return [];
  }
  const [yStr, mStr, dStr] = res.local_date.split("-");
  const baseEpochSec = Math.floor(Date.UTC(Number(yStr), Number(mStr) - 1, Number(dStr)) / 1000);
  const tz = res.item.iana_timezone;

  const offsetAt = (epochSec: number): number => offsetSecondsAtUtcTs(epochSec * 1000, tz);

  const segments: Array<readonly [number, number]> = [];
  let tCur = startSec;
  let offCur = offsetAt(tCur);
  const lastInside = endSec - 1;
  let prevT = tCur;
  const step = 1800;

  while (prevT < lastInside) {
    const probe = Math.min(prevT + step, lastInside);
    const probeOff = offsetAt(probe);
    if (probeOff !== offCur) {
      let lo = prevT;
      let hi = probe;
      while (lo + 1 < hi) {
        const mid = Math.floor((lo + hi) / 2);
        if (offsetAt(mid) === offCur) {
          lo = mid;
        } else {
          hi = mid;
        }
      }
      const tTrans = hi;
      const segStart = tCur + offCur - baseEpochSec;
      segments.push([segStart, segStart + (tTrans - tCur)]);
      tCur = tTrans;
      offCur = offsetAt(tTrans);
      prevT = tTrans;
    } else {
      prevT = probe;
    }
  }

  const finalStart = tCur + offCur - baseEpochSec;
  segments.push([finalStart, finalStart + (endSec - tCur)]);
  return segments;
}

function isVisitContainedInWindowsTs(
  segments: ReadonlyArray<readonly [number, number]>,
  windows: readonly LocalTimeWindowDto[]
): boolean {
  if (segments.length === 0) return false;
  return windows.some((w) =>
    segments.every(([segS, segE]) => w.start_minute * 60 <= segS && segE <= w.end_minute * 60)
  );
}

function peakOverlapMinutesTs(
  segments: ReadonlyArray<readonly [number, number]>,
  peakWindow: LocalTimeWindowDto
): number {
  const pwS = peakWindow.start_minute * 60;
  const pwE = peakWindow.end_minute * 60;
  let overlapSec = 0;
  for (const [segS, segE] of segments) {
    const part = Math.min(segE, pwE) - Math.max(segS, pwS);
    if (part > 0) overlapSec += part;
  }
  return overlapSec > 0 ? Math.floor((overlapSec + 59) / 60) : 0;
}

function canonicalOverrideDict(ov: PlaceOpeningOverrideDto): Record<string, unknown> {
  return {
    is_closed: ov.is_closed ?? false,
    local_date: ov.local_date,
    place_id: ov.place_id,
    reason: ov.reason,
    windows: [...(ov.windows ?? [])]
      .sort((a, b) => a.start_minute - b.start_minute || a.end_minute - b.end_minute)
      .map((w) => ({ start_minute: w.start_minute, end_minute: w.end_minute })),
  };
}

export function evaluateScheduleConflictsTs(
  context: ExecutionScheduleContextDto,
  options?: {
    readonly extra_red_findings?: readonly ScheduleConflictFindingDto[];
  }
): ScheduleConflictEvaluationDto {
  const { tzdb_version: tzdbVersion, warning_settings: settings } =
    validateExecutionContextTs(context);

  const legById = new Map<string, LegExecutionContextDto>(
    context.legs.map((lg) => [lg.leg_id, lg])
  );
  const bookingById = new Map<string, BookingSnapshotDto>(
    (context.bookings ?? []).map((bk) => [bk.booking_id, bk])
  );
  const availByKey = new Map<string, PlaceAvailabilityDto>(
    (context.place_availabilities ?? []).map((pa) => [`${pa.place_id}::${pa.local_date}`, pa])
  );
  const overrideByKey = new Map<string, PlaceOpeningOverrideDto>(
    (context.opening_overrides ?? []).map((ov) => [`${ov.place_id}::${ov.local_date}`, ov])
  );
  const estimateByKey = new Map<string, TravelEstimateDto>(
    (context.travel_estimates ?? []).map((te) => [
      `${te.from_item_id}::${te.to_item_id}::${te.mode}`,
      te,
    ])
  );

  const activeItems = context.items.filter((it) => {
    const ss = it.schedule_status ?? "SCHEDULED";
    const es = it.execution_status ?? "PLANNED";
    return (ss === "SCHEDULED" || ss === "NEEDS_REVIEW") && es !== "SKIPPED";
  });

  const resolvedItems = activeItems.map((it) => resolveExecutionItemTs(it, bookingById));
  const datedItems = resolvedItems.filter(
    (r) => r.start_utc_ms !== null && r.end_utc_ms !== null
  );
  const relativeItems = resolvedItems.filter((r) => r.item.time_basis === "RELATIVE_DAY");

  const redFindings: ScheduleConflictFindingDto[] = [...(options?.extra_red_findings ?? [])];
  const yellowCandidates: ScheduleConflictFindingDto[] = [];
  const diagnostics: ExecutionDiagnosticDto[] = [];

  if (datedItems.length > 0 && relativeItems.length > 0) {
    const relIds = relativeItems.map((r) => r.item.item_id).sort(cmpStr);
    diagnostics.push({
      affected_item_ids: relIds,
      code: "MIXED_TIME_BASIS_UNCOMPARABLE",
      detail_key: "mixed_dated_and_relative",
      details: { dated_count: datedItems.length, relative_count: relativeItems.length },
    });
  }

  for (const rel of relativeItems) {
    if (rel.local_start_minute === null) {
      diagnostics.push({
        affected_item_ids: [rel.item.item_id],
        code: "RELATIVE_DAY_UNMATERIALIZED",
        detail_key: `relative_no_time:${rel.item.item_id}`,
        details: { day_index: rel.item.day_index },
      });
    } else if (datedItems.length === 0) {
      diagnostics.push({
        affected_item_ids: [rel.item.item_id],
        code: "RELATIVE_DAY_UNMATERIALIZED",
        detail_key: `relative_no_utc:${rel.item.item_id}`,
        details: { day_index: rel.item.day_index },
      });
    }
  }

  const datedOrdered = [...datedItems].sort(
    (a, b) =>
      a.start_utc_ms! - b.start_utc_ms! ||
      a.end_utc_ms! - b.end_utc_ms! ||
      cmpStr(a.item.item_id, b.item.item_id)
  );
  const relativeOrdered = [...relativeItems].sort(
    (a, b) =>
      a.item.day_index - b.item.day_index ||
      (a.local_start_second ?? 999999) - (b.local_start_second ?? 999999) ||
      cmpStr(a.item.item_id, b.item.item_id)
  );
  const orderedItemIds = [
    ...datedOrdered.map((r) => r.item.item_id),
    ...relativeOrdered.map((r) => r.item.item_id),
  ];

  // 1. Per-item availability & peak hours
  const availForItem = new Map<string, PlaceAvailabilityDto | undefined>();
  for (const res of datedOrdered) {
    const it = res.item;
    const kind = it.kind ?? "SINGLE_PLACE";
    if (kind === "FREE_REST" || !it.place_id) {
      availForItem.set(it.item_id, undefined);
      continue;
    }
    const localDate = res.local_date!;
    const vStart = res.local_start_minute!;
    const vEnd = res.local_end_minute!;
    const avail = availByKey.get(`${it.place_id}::${localDate}`);
    availForItem.set(it.item_id, avail);
    const override =
      overrideByKey.get(`${it.place_id}::${localDate}`) ??
      overrideByKey.get(`${it.place_id}::*`);

    if (override) {
      if (override.is_closed ?? false) {
        redFindings.push(
          makeConflictFindingTs({
            code: "PLACE_CLOSED",
            severity: "RED",
            affected_item_ids: [it.item_id],
            scope_key: `closed:${it.item_id}:${localDate}`,
            material_inputs: {
              availability_revision: context.source_revisions.availability_revision,
              item_end_utc: res.end_utc_iso,
              item_start_utc: res.start_utc_iso,
              override: canonicalOverrideDict(override),
              place_id: it.place_id,
            },
            details: {
              local_date: localDate,
              override_reason: override.reason,
              place_id: it.place_id,
              reason: "TRIP_OVERRIDE_CLOSED",
              used_trip_override: true,
            },
          })
        );
      } else {
        const windows = [
          ...(override.windows ?? []),
          ...(avail ? normalizedOvernightTailsTs(avail.previous_day_overnight_windows) : []),
        ];
        const visitSegments = decomposeVisitLocalSecondSegmentsTs(res);
        const contained = isVisitContainedInWindowsTs(visitSegments, windows);
        if (!contained) {
          redFindings.push(
            makeConflictFindingTs({
              code: "PLACE_CLOSED",
              severity: "RED",
              affected_item_ids: [it.item_id],
              scope_key: `closed:${it.item_id}:${localDate}`,
              material_inputs: {
                availability_revision: context.source_revisions.availability_revision,
                item_end_utc: res.end_utc_iso,
                item_start_utc: res.start_utc_iso,
                override: canonicalOverrideDict(override),
                place_id: it.place_id,
              },
              details: {
                local_date: localDate,
                override_reason: override.reason,
                place_id: it.place_id,
                reason: "OUTSIDE_OPENING_HOURS",
                used_trip_override: true,
                visit_end_minute: vEnd,
                visit_start_minute: vStart,
              },
            })
          );
        }
      }
    } else if (!avail || avail.status === "UNKNOWN") {
      diagnostics.push({
        affected_item_ids: [it.item_id],
        code: "MISSING_OPENING_HOURS",
        detail_key: `missing_hours:${it.place_id}:${localDate}`,
        details: { local_date: localDate, place_id: it.place_id },
      });
    } else if (avail.status === "KNOWN_CLOSED_HOLIDAY" || avail.status === "KNOWN_CLOSED_REGULAR") {
      const reason = avail.status === "KNOWN_CLOSED_HOLIDAY" ? "HOLIDAY" : "REGULAR_CLOSED";
      redFindings.push(
        makeConflictFindingTs({
          code: "PLACE_CLOSED",
          severity: "RED",
          affected_item_ids: [it.item_id],
          scope_key: `closed:${it.item_id}:${localDate}`,
          material_inputs: {
            availability_revision: context.source_revisions.availability_revision,
            item_end_utc: res.end_utc_iso,
            item_start_utc: res.start_utc_iso,
            place_id: it.place_id,
            status: avail.status,
          },
          details: {
            local_date: localDate,
            place_id: it.place_id,
            reason,
            used_trip_override: false,
          },
        })
      );
    } else {
      const windows = [
        ...(avail.opening_windows ?? []),
        ...normalizedOvernightTailsTs(avail.previous_day_overnight_windows),
      ];
      const visitSegments = decomposeVisitLocalSecondSegmentsTs(res);
      const contained = isVisitContainedInWindowsTs(visitSegments, windows);
      if (!contained) {
        redFindings.push(
          makeConflictFindingTs({
            code: "PLACE_CLOSED",
            severity: "RED",
            affected_item_ids: [it.item_id],
            scope_key: `closed:${it.item_id}:${localDate}`,
            material_inputs: {
              availability_revision: context.source_revisions.availability_revision,
              item_end_utc: res.end_utc_iso,
              item_start_utc: res.start_utc_iso,
              opening_windows: windows.map((w) => ({
                start_minute: w.start_minute,
                end_minute: w.end_minute,
              })),
              place_id: it.place_id,
            },
            details: {
              local_date: localDate,
              place_id: it.place_id,
              reason: "OUTSIDE_OPENING_HOURS",
              used_trip_override: false,
              visit_end_minute: vEnd,
              visit_start_minute: vStart,
            },
          })
        );
      }
    }

    if (settings.peak_overlap_enabled && avail && (avail.peak_windows?.length ?? 0) > 0) {
      const visitSegments = decomposeVisitLocalSecondSegmentsTs(res);
      let maxOverlap = 0;
      for (const pw of avail.peak_windows ?? []) {
        const overlap = peakOverlapMinutesTs(visitSegments, pw);
        if (overlap > maxOverlap) maxOverlap = overlap;
      }
      if (maxOverlap > 0) {
        yellowCandidates.push(
          makeConflictFindingTs({
            code: "PEAK_HOURS_OVERLAP",
            severity: "YELLOW",
            affected_item_ids: [it.item_id],
            scope_key: `peak:${it.item_id}:${localDate}`,
            material_inputs: {
              availability_revision: context.source_revisions.availability_revision,
              item_end_utc: res.end_utc_iso,
              item_start_utc: res.start_utc_iso,
              overlap_minutes: maxOverlap,
              place_id: it.place_id,
            },
            details: {
              local_date: localDate,
              overlap_minutes: maxOverlap,
              place_id: it.place_id,
            },
          })
        );
      }
    }
  }

  // 2. Pairwise overlaps, travel-time gaps, HardBooking encroachment, and long-travel warnings
  const emittedPairRed = new Set<string>();
  for (let idx = 0; idx < datedOrdered.length - 1; idx += 1) {
    const prev = datedOrdered[idx]!;
    const curr = datedOrdered[idx + 1]!;
    const currLeg = legById.get(curr.item.leg_id)!;
    const selectedMode: TransportMode =
      curr.item.incoming_transport_mode ?? currLeg.default_transport_mode ?? "PUBLIC_TRANSIT";
    const estimate = estimateByKey.get(
      `${prev.item.item_id}::${curr.item.item_id}::${selectedMode}`
    );
    const sameDayLeg =
      prev.item.leg_id === curr.item.leg_id && prev.item.day_index === curr.item.day_index;
    const travelMinutes =
      estimate?.duration_minutes !== undefined ? estimate.duration_minutes : null;
    const needsTravel =
      (sameDayLeg || estimate !== undefined) &&
      (prev.item.kind ?? "SINGLE_PLACE") !== "FREE_REST" &&
      (curr.item.kind ?? "SINGLE_PLACE") !== "FREE_REST" &&
      !(prev.item.place_id && curr.item.place_id && prev.item.place_id === curr.item.place_id);

    if (travelMinutes === null && needsTravel) {
      diagnostics.push({
        affected_item_ids: [prev.item.item_id, curr.item.item_id],
        code: "MISSING_TRAVEL_ESTIMATE",
        detail_key: `missing_travel:${prev.item.item_id}:${curr.item.item_id}:${selectedMode}`,
        details: { mode: selectedMode },
      });
    }

    const effTravelMin = travelMinutes ?? 0;
    const arrivalMs = prev.end_utc_ms! + effTravelMin * 60_000;
    const pairKey = `${prev.item.item_id}::${curr.item.item_id}`;

    if (curr.item.fixity === "HARD_BOOKING") {
      const deadlineMs = curr.start_utc_ms! - curr.effective_check_in_buffer_minutes * 60_000;
      if (arrivalMs > deadlineMs) {
        const encroachMin = ceilMinutesFromMs(arrivalMs - deadlineMs);
        emittedPairRed.add(pairKey);
        redFindings.push(
          makeConflictFindingTs({
            code: "HARD_BOOKING_ENCROACHMENT",
            severity: "RED",
            affected_item_ids: [prev.item.item_id, curr.item.item_id],
            scope_key: `hb:${prev.item.item_id}:${curr.item.item_id}`,
            material_inputs: {
              buffer_minutes: curr.effective_check_in_buffer_minutes,
              curr_start_utc: curr.start_utc_iso,
              prev_end_utc: prev.end_utc_iso,
              selected_mode: selectedMode,
              travel_minutes: travelMinutes,
            },
            details: {
              booking_id: curr.item.booking_id ?? null,
              check_in_buffer_minutes: curr.effective_check_in_buffer_minutes,
              encroachment_minutes: encroachMin,
              selected_mode: selectedMode,
              travel_minutes: travelMinutes,
            },
          })
        );
      }
    } else if (arrivalMs > curr.start_utc_ms!) {
      const deficitMin = ceilMinutesFromMs(arrivalMs - curr.start_utc_ms!);
      emittedPairRed.add(pairKey);
      redFindings.push(
        makeConflictFindingTs({
          code: "SCHEDULE_OVERLAP_OR_TRAVEL_GAP",
          severity: "RED",
          affected_item_ids: [prev.item.item_id, curr.item.item_id],
          scope_key: `gap:${prev.item.item_id}:${curr.item.item_id}`,
          material_inputs: {
            curr_start_utc: curr.start_utc_iso,
            prev_end_utc: prev.end_utc_iso,
            selected_mode: selectedMode,
            travel_minutes: travelMinutes,
          },
          details: {
            deficit_minutes: deficitMin,
            selected_mode: selectedMode,
            travel_minutes: travelMinutes,
          },
        })
      );
    }

    if (
      settings.long_travel_enabled &&
      travelMinutes !== null &&
      travelMinutes > settings.long_travel_minutes
    ) {
      yellowCandidates.push(
        makeConflictFindingTs({
          code: "LONG_TRAVEL_SEGMENT",
          severity: "YELLOW",
          affected_item_ids: [prev.item.item_id, curr.item.item_id],
          scope_key: `long_travel:${prev.item.item_id}:${curr.item.item_id}`,
          material_inputs: {
            mode: selectedMode,
            settings_threshold: settings.long_travel_minutes,
            travel_estimates_revision: context.source_revisions.travel_estimates_revision,
            travel_minutes: travelMinutes,
          },
          details: {
            mode: selectedMode,
            threshold_minutes: settings.long_travel_minutes,
            travel_minutes: travelMinutes,
          },
        })
      );
    }
  }

  // Non-adjacent direct overlaps
  for (let i = 0; i < datedOrdered.length; i += 1) {
    const a = datedOrdered[i]!;
    for (let j = i + 2; j < datedOrdered.length; j += 1) {
      const b = datedOrdered[j]!;
      const pairKey = `${a.item.item_id}::${b.item.item_id}`;
      if (emittedPairRed.has(pairKey)) continue;
      if (b.item.fixity === "HARD_BOOKING") {
        const deadline = b.start_utc_ms! - b.effective_check_in_buffer_minutes * 60_000;
        if (a.end_utc_ms! > deadline) {
          redFindings.push(
            makeConflictFindingTs({
              code: "HARD_BOOKING_ENCROACHMENT",
              severity: "RED",
              affected_item_ids: [a.item.item_id, b.item.item_id],
              scope_key: `hb:${a.item.item_id}:${b.item.item_id}`,
              material_inputs: {
                a_end_utc: a.end_utc_iso,
                b_start_utc: b.start_utc_iso,
                buffer_minutes: b.effective_check_in_buffer_minutes,
              },
              details: {
                booking_id: b.item.booking_id ?? null,
                check_in_buffer_minutes: b.effective_check_in_buffer_minutes,
                encroachment_minutes: ceilMinutesFromMs(a.end_utc_ms! - deadline),
                selected_mode: null,
                travel_minutes: null,
              },
            })
          );
        }
      } else if (a.end_utc_ms! > b.start_utc_ms!) {
        redFindings.push(
          makeConflictFindingTs({
            code: "SCHEDULE_OVERLAP_OR_TRAVEL_GAP",
            severity: "RED",
            affected_item_ids: [a.item.item_id, b.item.item_id],
            scope_key: `gap:${a.item.item_id}:${b.item.item_id}`,
            material_inputs: {
              a_end_utc: a.end_utc_iso,
              b_start_utc: b.start_utc_iso,
            },
            details: {
              deficit_minutes: ceilMinutesFromMs(a.end_utc_ms! - b.start_utc_ms!),
              selected_mode: null,
              travel_minutes: null,
            },
          })
        );
      }
    }
  }

  // 3. Per-leg / per-local-date checks
  const byLegDay = new Map<string, { legId: string; localDate: string; items: ResolvedExecutionItemTs[] }>();
  for (const res of datedOrdered) {
    const key = `${res.item.leg_id}::${res.local_date!}`;
    let bucket = byLegDay.get(key);
    if (!bucket) {
      bucket = { legId: res.item.leg_id, localDate: res.local_date!, items: [] };
      byLegDay.set(key, bucket);
    }
    bucket.items.push(res);
  }

  const sortedBuckets = Array.from(byLegDay.values()).sort(
    (a, b) => cmpStr(a.legId, b.legId) || cmpStr(a.localDate, b.localDate)
  );

  for (const { legId, localDate, items: dayItems } of sortedBuckets) {
    const leg = legById.get(legId)!;

    // 3a. Backtracking
    if (settings.backtracking_enabled) {
      const placeItems = dayItems.filter((r) => (r.item.kind ?? "SINGLE_PLACE") !== "FREE_REST");
      for (let idx = 0; idx < placeItems.length - 2; idx += 1) {
        const aRes = placeItems[idx]!;
        const bRes = placeItems[idx + 1]!;
        const cRes = placeItems[idx + 2]!;
        const cMode: TransportMode =
          cRes.item.incoming_transport_mode ?? leg.default_transport_mode ?? "PUBLIC_TRANSIT";
        const estBc = estimateByKey.get(`${bRes.item.item_id}::${cRes.item.item_id}::${cMode}`);
        let flagged = false;
        let sourceKind = "GEOMETRY";
        let distDetails: Record<string, unknown> = {};
        if (estBc && estBc.backtracking_detected !== undefined && estBc.backtracking_detected !== null) {
          flagged = estBc.backtracking_detected;
          sourceKind = "SUPPLIED_EVIDENCE";
        } else {
          const locA = resolveItemLocationTs(aRes.item, availForItem.get(aRes.item.item_id));
          const locB = resolveItemLocationTs(bRes.item, availForItem.get(bRes.item.item_id));
          const locC = resolveItemLocationTs(cRes.item, availForItem.get(cRes.item.item_id));
          if (locA && locB && locC) {
            const g = isGeometryBacktrackingTs(locA, locB, locC);
            flagged = g.flagged;
            distDetails = {
              distance_ab_meters: g.d_ab,
              distance_ac_meters: g.d_ac,
              distance_bc_meters: g.d_bc,
            };
          }
        }
        if (flagged) {
          const ids = [aRes.item.item_id, bRes.item.item_id, cRes.item.item_id];
          yellowCandidates.push(
            makeConflictFindingTs({
              code: "ROUTE_BACKTRACKING",
              severity: "YELLOW",
              affected_item_ids: ids,
              scope_key: `backtrack:${legId}:${localDate}:${ids[0]}:${ids[1]}:${ids[2]}`,
              material_inputs: {
                ids,
                source: sourceKind,
                travel_estimates_revision: context.source_revisions.travel_estimates_revision,
                ...distDetails,
              },
              details: {
                local_date: localDate,
                source: sourceKind,
                ...distDetails,
              },
            })
          );
        }
      }
    }

    // 3b. Self-drive left behind (EC-04.6)
    let lastSelfDriveItem: string | null = null;
    let lastSelfDriveMode: string | null = null;
    for (let idx = 0; idx < dayItems.length; idx += 1) {
      const currR = dayItems[idx]!;
      if (idx === 0 && !currR.item.incoming_transport_mode) {
        continue;
      }
      const mode: TransportMode =
        currR.item.incoming_transport_mode ?? leg.default_transport_mode ?? "PUBLIC_TRANSIT";
      if (SELF_DRIVE_MODES.has(mode)) {
        lastSelfDriveItem = currR.item.item_id;
        lastSelfDriveMode = mode;
      } else if (lastSelfDriveItem !== null && !SELF_DRIVE_MODES.has(mode)) {
        yellowCandidates.push(
          makeConflictFindingTs({
            code: "SELF_DRIVE_VEHICLE_LEFT_BEHIND",
            severity: "YELLOW",
            affected_item_ids: [lastSelfDriveItem, currR.item.item_id],
            scope_key: `self_drive:${legId}:${localDate}:${lastSelfDriveItem}:${currR.item.item_id}`,
            material_inputs: {
              new_mode: mode,
              parked_item_id: lastSelfDriveItem,
              previous_mode: lastSelfDriveMode,
            },
            details: {
              local_date: localDate,
              new_mode: mode,
              parked_item_id: lastSelfDriveItem,
              previous_mode: lastSelfDriveMode,
            },
          })
        );
        lastSelfDriveItem = null;
        lastSelfDriveMode = null;
      }
    }

    // 3c. Continuous dense schedule
    if (settings.continuous_density_enabled) {
      const thresholdMin = settings.continuous_density_hours * 60;
      let streak: ResolvedExecutionItemTs[] = [];
      const flushStreak = (curStreak: ResolvedExecutionItemTs[]): void => {
        if (curStreak.length === 0) return;
        const s0 = curStreak[0]!.start_utc_ms!;
        let eMax = curStreak[0]!.end_utc_ms!;
        for (const x of curStreak) {
          if (x.end_utc_ms! > eMax) eMax = x.end_utc_ms!;
        }
        const spanMin = Math.floor((eMax - s0) / 60_000);
        if (spanMin > thresholdMin) {
          const ids = curStreak.map((x) => x.item.item_id);
          yellowCandidates.push(
            makeConflictFindingTs({
              code: "CONTINUOUS_DENSE_SCHEDULE",
              severity: "YELLOW",
              affected_item_ids: ids,
              scope_key: `dense:${legId}:${localDate}:${ids[0]}`,
              material_inputs: {
                continuous_minutes: spanMin,
                item_ids: ids,
                threshold_minutes: thresholdMin,
              },
              details: {
                continuous_minutes: spanMin,
                local_date: localDate,
                threshold_hours: settings.continuous_density_hours,
                threshold_minutes: thresholdMin,
              },
            })
          );
        }
      };

      for (const r of dayItems) {
        const avail = availForItem.get(r.item.item_id);
        const isBreak =
          (r.item.kind ?? "SINGLE_PLACE") === "FREE_REST" ||
          (r.item.is_meal ?? false) ||
          (avail?.is_meal_venue ?? false);
        if (isBreak) {
          flushStreak(streak);
          streak = [];
          continue;
        }
        if (streak.length > 0) {
          const prevR = streak[streak.length - 1]!;
          const mode: TransportMode =
            r.item.incoming_transport_mode ?? leg.default_transport_mode ?? "PUBLIC_TRANSIT";
          const est = estimateByKey.get(`${prevR.item.item_id}::${r.item.item_id}::${mode}`);
          const trMin = est?.duration_minutes ?? 0;
          const gapMin = Math.floor((r.start_utc_ms! - prevR.end_utc_ms!) / 60_000) - trMin;
          if (gapMin >= FREE_REST_RESET_GAP_MINUTES) {
            flushStreak(streak);
            streak = [r];
          } else {
            streak.push(r);
          }
        } else {
          streak = [r];
        }
      }
      flushStreak(streak);
    }

    // 3d. Missing meal windows
    if (settings.missing_meal_enabled) {
      const nonRest = dayItems.filter((r) => (r.item.kind ?? "SINGLE_PLACE") !== "FREE_REST");
      if (nonRest.length > 0) {
        const mealWindows: ReadonlyArray<readonly [string, number, number]> = [
          ["LUNCH", LUNCH_WINDOW_START_MINUTE, LUNCH_WINDOW_END_MINUTE],
          ["DINNER", DINNER_WINDOW_START_MINUTE, DINNER_WINDOW_END_MINUTE],
        ];
        for (const [slotName, wStart, wEnd] of mealWindows) {
          const overlappingNonRest = nonRest.filter(
            (r) =>
              r.local_start_minute !== null &&
              r.local_end_minute !== null &&
              r.local_start_minute < wEnd &&
              r.local_end_minute > wStart
          );
          if (overlappingNonRest.length === 0) continue;

          let satisfied = false;
          for (const r of dayItems) {
            if (r.local_start_minute === null || r.local_end_minute === null) continue;
            const overlap =
              Math.min(r.local_end_minute, wEnd) - Math.max(r.local_start_minute, wStart);
            if (overlap <= 0) continue;
            const avail = availForItem.get(r.item.item_id);
            if ((r.item.is_meal ?? false) || (avail?.is_meal_venue ?? false)) {
              satisfied = true;
              break;
            }
            if ((r.item.kind ?? "SINGLE_PLACE") === "COMPOSITE_TOUR" && (r.item.meals_included ?? false)) {
              satisfied = true;
              break;
            }
            if (
              (r.item.kind ?? "SINGLE_PLACE") === "FREE_REST" &&
              overlap >= MIN_FREE_REST_MEAL_OVERLAP_MINUTES
            ) {
              satisfied = true;
              break;
            }
          }
          if (!satisfied) {
            const ids = overlappingNonRest.map((r) => r.item.item_id);
            yellowCandidates.push(
              makeConflictFindingTs({
                code: "MISSING_MEAL_WINDOW",
                severity: "YELLOW",
                affected_item_ids: ids,
                scope_key: `meal:${legId}:${localDate}:${slotName}`,
                material_inputs: {
                  item_ids: ids,
                  local_date: localDate,
                  meal_slot: slotName,
                  window_end: wEnd,
                  window_start: wStart,
                },
                details: {
                  local_date: localDate,
                  meal_slot: slotName,
                  window_end_minute: wEnd,
                  window_start_minute: wStart,
                },
              })
            );
          }
        }
      }
    }
  }

  // 4. Individual Yellow dismissals (Red errors NEVER dismissed!)
  const dismissalKeys = new Set<string>();
  const redFingerprints = new Set(redFindings.map((r) => r.finding_fingerprint));
  for (const dis of context.dismissals ?? []) {
    if (RED_CONFLICT_CODES.has(dis.finding_code) || redFingerprints.has(dis.finding_fingerprint)) {
      diagnostics.push({
        affected_item_ids: [],
        code: "RED_ERROR_NOT_DISMISSIBLE",
        detail_key: `red_dismiss_rejected:${dis.finding_fingerprint}`,
        details: {
          finding_code: dis.finding_code,
          finding_fingerprint: dis.finding_fingerprint,
        },
      });
      continue;
    }
    dismissalKeys.add(`${dis.finding_fingerprint}::${dis.input_revision_hash}`);
  }

  const activeYellow: ScheduleConflictFindingDto[] = [];
  const dismissedYellow: ScheduleConflictFindingDto[] = [];
  for (const y of yellowCandidates) {
    if (dismissalKeys.has(`${y.finding_fingerprint}::${y.input_revision_hash}`)) {
      dismissedYellow.push(y);
    } else {
      activeYellow.push(y);
    }
  }

  const sortFinding = (a: ScheduleConflictFindingDto, b: ScheduleConflictFindingDto) =>
    cmpStr(a.code, b.code) ||
    cmpStrArray(a.affected_item_ids, b.affected_item_ids) ||
    cmpStr(a.finding_fingerprint, b.finding_fingerprint);

  const sortDiag = (a: ExecutionDiagnosticDto, b: ExecutionDiagnosticDto) =>
    cmpStr(a.code, b.code) ||
    cmpStrArray(a.affected_item_ids, b.affected_item_ids) ||
    cmpStr(a.detail_key, b.detail_key);

  return {
    diagnostics: [...diagnostics].sort(sortDiag),
    dismissed_warnings: [...dismissedYellow].sort(sortFinding),
    ordered_item_ids: orderedItemIds,
    red_errors: [...redFindings].sort(sortFinding),
    rule_set_version: EXECUTION_RULE_SET_VERSION,
    tzdb_version: tzdbVersion,
    yellow_warnings: [...activeYellow].sort(sortFinding),
  };
}
