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
  type LegExecutionContextDto,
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
  parseStrictUtcIsoTs,
  probeLocalTimeTs,
  resolveLocalTimeTs,
  utcMsToLocalWallPartsTs,
  validateIanaTimezoneTs,
} from "../../domain/time";
import { sha256HexPure } from "../security/primitives";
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
export const DEFAULT_LOCAL_TZDB_VERSION = "2025b";
export const EARLY_ACTIVATION_WINDOW_HOURS = 24;
export const TRASH_RECOVERY_WINDOW_DAYS = 30;
export const EARLY_ARRIVAL_TOLERANCE_HOURS = 24;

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
  readonly deviceTimezone?: string;
  readonly tzdbVersion?: string;
}): ExecutionScheduleContextDto {
  const planWire = params.plan.data;
  const rawLegs = readPlanLegs(planWire);
  const rawDayTrips = readPlanDayTrips(planWire);
  const rawTransits = readPlanInterLegTransits(planWire);

  const dtByLeg = new Map<string, string[]>();
  for (const dt of rawDayTrips) {
    const baseLegKey = String(dt.base_leg_key ?? dt.base_leg_id ?? "");
    const dtKey = String(dt.day_trip_key ?? dt.day_trip_id ?? "");
    if (baseLegKey && dtKey) {
      const arr = dtByLeg.get(baseLegKey) ?? [];
      arr.push(dtKey);
      dtByLeg.set(baseLegKey, arr);
    }
  }

  const legTzByKey = new Map<string, string>();
  const legs: LegExecutionContextDto[] = [];
  for (const lg of rawLegs) {
    const legKey = String(lg.leg_key ?? lg.leg_id ?? "");
    const tz = typeof lg.timezone === "string" && lg.timezone.length > 0 ? lg.timezone : "UTC";
    legTzByKey.set(legKey, tz);
    const ts = asRecord(lg.transport_settings_json ?? lg.transport_settings);
    const rawDefMode = ts.default_transport_mode;
    const defaultMode: TransportMode =
      typeof rawDefMode === "string" && VALID_TRANSPORT_MODES.has(rawDefMode)
        ? (rawDefMode as TransportMode)
        : "PUBLIC_TRANSIT";
    const maxWalk =
      typeof ts.max_walk_minutes === "number" && Number.isInteger(ts.max_walk_minutes)
        ? ts.max_walk_minutes
        : 15;
    legs.push({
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
    });
  }

  const activeItems = [...params.scheduleItems]
    .filter((entry) => entry.data.deleted_at === null || entry.data.deleted_at === undefined)
    .sort((a, b) => String(a.data.item_key ?? a.id).localeCompare(String(b.data.item_key ?? b.id)));

  const activeBookings = [...params.bookings]
    .filter(
      (entry) =>
        (entry.data.deleted_at === null || entry.data.deleted_at === undefined) &&
        entry.data.status !== "CANCELLED"
    )
    .sort((a, b) =>
      String(a.data.booking_key ?? a.id).localeCompare(String(b.data.booking_key ?? b.id))
    );

  const placesById = new Map<string, VisibleEntityOverlay>();
  for (const pl of params.places ?? []) {
    if (pl.data.deleted_at === null || pl.data.deleted_at === undefined) {
      placesById.set(pl.id, pl);
    }
  }

  const bookingSnapshots: BookingSnapshotDto[] = [];
  const bookingKeyById = new Map<string, string>();
  for (const bkEntry of activeBookings) {
    const bk = bkEntry.data;
    const bkKey = String(bk.booking_key ?? bkEntry.id);
    bookingKeyById.set(bkEntry.id, bkKey);
    const bkTz =
      typeof bk.iana_timezone === "string" && bk.iana_timezone.length > 0
        ? bk.iana_timezone
        : params.trip.startTimezone ?? "UTC";
    bookingSnapshots.push({
      booking_id: bkKey,
      title: String(bk.title ?? ""),
      is_hard_booking: bk.is_hard_booking !== false,
      target_kind: (typeof bk.target_kind === "string"
        ? bk.target_kind
        : "LEG") as BookingSnapshotDto["target_kind"],
      target_id: String(bk.target_id ?? ""),
      status: (typeof bk.status === "string"
        ? bk.status
        : "ACTIVE") as BookingSnapshotDto["status"],
      time_basis: (typeof bk.time_basis === "string"
        ? bk.time_basis
        : "FIXED_LOCAL") as BookingSnapshotDto["time_basis"],
      iana_timezone: bkTz,
      start_utc: typeof bk.start_utc === "string" ? bk.start_utc : null,
      end_utc: typeof bk.end_utc === "string" ? bk.end_utc : null,
      local_date: typeof bk.local_date === "string" ? bk.local_date : null,
      local_time: normalizeTimeHms(bk.local_time),
      check_in_buffer_minutes:
        typeof bk.check_in_buffer_minutes === "number" ? bk.check_in_buffer_minutes : 0,
      tzdb_version: typeof bk.tzdb_version === "string" ? bk.tzdb_version : null,
      version: Math.max(1, bkEntry.version),
    });
  }

  const b1Items: ExecutionScheduleItemDto[] = [];
  const dismissals: WarningDismissalDto[] = [];
  const segmentTransportInputs: Array<{ item_key: string; transport: unknown }> = [];
  const itemRevisions: Record<string, number> = {};
  const bookingRevisions: Record<string, number> = {};

  for (const bkEntry of activeBookings) {
    const bkKey = String(bkEntry.data.booking_key ?? bkEntry.id);
    bookingRevisions[bkKey] = Math.max(1, bkEntry.version);
  }

  for (const itEntry of activeItems) {
    const it = itEntry.data;
    const itemKey = String(it.item_key ?? itEntry.id);
    itemRevisions[itemKey] = Math.max(1, itEntry.version);

    const legKey = typeof it.leg_key === "string" ? it.leg_key : "";
    const dayIndex = typeof it.day_index === "number" ? it.day_index : 1;
    const itTz =
      typeof it.iana_timezone === "string" && it.iana_timezone.length > 0
        ? it.iana_timezone
        : legTzByKey.get(legKey) ?? params.trip.startTimezone ?? "UTC";
    const segTr = it.segment_transport && typeof it.segment_transport === "object"
      ? (it.segment_transport as Record<string, unknown>)
      : null;
    if (segTr !== null) {
      segmentTransportInputs.push({ item_key: itemKey, transport: segTr });
    }
    const incomingMode =
      segTr && typeof segTr.mode === "string" && VALID_TRANSPORT_MODES.has(segTr.mode)
        ? (segTr.mode as TransportMode)
        : null;

    if (Array.isArray(it.dismissed_warnings)) {
      for (const dw of it.dismissed_warnings) {
        if (dw && typeof dw === "object") {
          const rec = dw as Record<string, unknown>;
          if (
            typeof rec.finding_fingerprint === "string" &&
            typeof rec.finding_code === "string" &&
            typeof rec.input_revision_hash === "string"
          ) {
            dismissals.push({
              finding_fingerprint: rec.finding_fingerprint,
              finding_code: rec.finding_code,
              input_revision_hash: rec.input_revision_hash,
            });
          }
        }
      }
    }

    const placeId = typeof it.place_id === "string" ? it.place_id : null;
    const placeObj = placeId ? placesById.get(placeId)?.data : undefined;
    const placeLoc =
      placeObj &&
      typeof placeObj.latitude === "string" &&
      typeof placeObj.longitude === "string"
        ? { lat: placeObj.latitude, lon: placeObj.longitude }
        : null;

    // Only include items assigned to an active leg in B1 execution context
    if (!legKey || !legTzByKey.has(legKey)) {
      continue;
    }

    const linkedBookingId = typeof it.booking_id === "string" ? it.booking_id : null;
    const linkedBookingKey = linkedBookingId
      ? bookingKeyById.get(linkedBookingId) ?? linkedBookingId
      : null;

    const timeBasis = (typeof it.time_basis === "string"
      ? it.time_basis
      : "RELATIVE_DAY") as ExecutionScheduleItemDto["time_basis"];
    const normDate = typeof it.local_date === "string" ? it.local_date : null;
    const normTime =
      normalizeTimeHms(it.local_time) ??
      (timeBasis === "RELATIVE_DAY"
        ? (() => {
            const sm = typeof it.start_minute === "number" ? Math.max(0, Math.min(1439, it.start_minute)) : 540;
            return `${String(Math.floor(sm / 60)).padStart(2, "0")}:${String(sm % 60).padStart(2, "0")}:00`;
          })()
        : null);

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
      day_index: dayIndex,
      time_basis: timeBasis,
      iana_timezone: itTz,
      duration_minutes: Math.max(1, typeof it.duration_minutes === "number" ? it.duration_minutes : 60),
      day_trip_id: typeof it.day_trip_key === "string" ? it.day_trip_key : null,
      start_utc: timeBasis === "FIXED_INSTANT" && typeof it.start_utc === "string" ? formatUtcClean(it.start_utc) : null,
      end_utc: timeBasis === "FIXED_INSTANT" && typeof it.end_utc === "string" ? formatUtcClean(it.end_utc) : null,
      original_local_date: timeBasis === "FIXED_INSTANT" ? normDate : null,
      original_local_time: timeBasis === "FIXED_INSTANT" ? normTime : null,
      local_date: timeBasis === "FIXED_LOCAL" ? normDate : null,
      local_time: timeBasis !== "FIXED_INSTANT" ? normTime : null,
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
      place_id: placeId,
      child_place_ids: Array.isArray(it.child_place_ids)
        ? it.child_place_ids.filter((x): x is string => typeof x === "string")
        : [],
      meals_included: Array.isArray(it.meals_included)
        ? it.meals_included.length > 0
        : Boolean(it.meals_included),
      is_meal: Boolean(it.is_meal),
      is_must_go: Boolean(it.is_must_go),
      booking_id: linkedBookingKey,
      check_in_buffer_minutes:
        typeof it.check_in_buffer_minutes === "number" ? it.check_in_buffer_minutes : 0,
      incoming_transport_mode: incomingMode,
      location: placeLoc,
      indoor_suitable: typeof it.indoor_suitable === "boolean" ? it.indoor_suitable : null,
      version: Math.max(1, itEntry.version),
    });
  }

  // Backup candidates from BACKUP wishlist items matched to owned Places & plan legs (matches execution_adapter.py)
  const backupCandidates: BackupCandidateDto[] = [];
  const activeWishlists = (params.wishlistItems ?? []).filter(
    (w) => w.data.deleted_at === null || w.data.deleted_at === undefined
  );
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
    const cityKey = String(wl.data.city_key ?? pl.city_key ?? "").toLowerCase();
    const matchedLeg =
      legs.find((l) => l.city_code.toLowerCase() === cityKey) ?? legs[0];
    if (!matchedLeg) {
      continue;
    }
    const loc =
      typeof pl.latitude === "string" && typeof pl.longitude === "string"
        ? { lat: pl.latitude, lon: pl.longitude }
        : null;
    seenBackupPlaceIds.add(placeId);
    backupCandidates.push({
      place_id: placeId,
      title: String(pl.display_name ?? placeId),
      leg_id: matchedLeg.leg_id,
      day_trip_id: null,
      location: loc,
      suggested_duration_minutes:
        typeof pl.suggested_duration_minutes === "number" ? pl.suggested_duration_minutes : 60,
      indoor_suitable: true,
      is_must_go: false,
    });
  }

  // Deterministic availability_revision & travel_estimates_revision matching execution_adapter.py
  const manualAvailSorted = [...(params.manualPlaceAvailabilities ?? [])].sort((a, b) =>
    `${a.place_id}|${a.local_date}`.localeCompare(`${b.place_id}|${b.local_date}`)
  );
  const manualOverridesSorted = [...(params.manualOpeningOverrides ?? [])].sort((a, b) =>
    `${a.place_id}|${a.local_date}|${a.reason}`.localeCompare(
      `${b.place_id}|${b.local_date}|${b.reason}`
    )
  );
  const placeRevRows = [...placesById.values()]
    .sort((a, b) => a.id.localeCompare(b.id))
    .map((p) => ({ id: p.id, version: Math.max(1, p.version) }));
  const wishlistRevRows = [...activeWishlists]
    .sort((a, b) => a.id.localeCompare(b.id))
    .map((w) => ({ id: w.id, version: Math.max(1, w.version) }));

  const availHashInputs = {
    manual_avail: manualAvailSorted,
    manual_overrides: manualOverridesSorted,
    places: placeRevRows,
    wishlist: wishlistRevRows,
  };
  const availabilityRevision =
    manualAvailSorted.length === 0 &&
    manualOverridesSorted.length === 0 &&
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
  const manualTravelSorted = [...(params.manualTravelEstimates ?? [])].sort((a, b) =>
    `${a.from_item_id}|${a.to_item_id}|${a.mode}`.localeCompare(
      `${b.from_item_id}|${b.to_item_id}|${b.mode}`
    )
  );
  const travelHashInputs = {
    inter_leg_transits: transitHashRows,
    manual: manualTravelSorted,
    segment_transport: segmentTransportInputs,
  };
  const travelEstimatesRevision =
    transitHashRows.length === 0 &&
    manualTravelSorted.length === 0 &&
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

  // Extract persisted segment_transport travel estimates referencing included items (parity with execution_adapter.py)
  const includedItemKeys = new Set(b1Items.map((it) => it.item_id));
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
  for (const mte of manualTravelSorted) {
    mergedTravelMap.set(`${mte.from_item_id}|${mte.to_item_id}|${mte.mode}`, mte);
  }
  const mergedTravelSorted = [...mergedTravelMap.values()].sort((a, b) =>
    `${a.from_item_id}|${a.to_item_id}|${a.mode}`.localeCompare(
      `${b.from_item_id}|${b.to_item_id}|${b.mode}`
    )
  );

  return {
    trip_id: params.trip.id,
    plan_id: params.plan.id,
    trip_currency: params.trip.baseCurrency,
    source_revisions: sourceRevisions,
    legs,
    items: b1Items,
    bookings: bookingSnapshots,
    warning_settings: warningSettings,
    place_availabilities: manualAvailSorted,
    opening_overrides: manualOverridesSorted,
    travel_estimates: mergedTravelSorted,
    dismissals,
    backup_candidates: backupCandidates,
    tzdb_version: params.tzdbVersion ?? DEFAULT_LOCAL_TZDB_VERSION,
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

  let forecastSum = 0n;
  for (const est of updatedEstimates) {
    if (est.is_active === false || est.included_in_main_ticket === true) {
      continue;
    }
    const m = parseOptionalBigIntStr(est.converted_trip_minor ?? est.source_amount_minor);
    if (m !== null) {
      forecastSum += m;
    }
  }
  const curForecastRev =
    typeof params.budget.data.forecast_revision === "number"
      ? params.budget.data.forecast_revision
      : 1;

  // InitialTargetBaseline & actual_spending_total_minor are STRICTLY untouched!
  return {
    ...params.budget.data,
    id: params.budget.id,
    estimates: updatedEstimates,
    current_forecast_total_minor: forecastSum.toString(),
    forecast_revision: curForecastRev + 1,
    version: params.budget.version + 1,
  };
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
  readonly nowUtcIso: string;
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
}

async function loadReadyTripBundle(
  store: SyncStore,
  tripId: string,
  includeTrashed = false
): Promise<LocalTripBundle> {
  await store.assertV3ReadyInTx(undefined, "readTripBundle");
  const trips = includeTrashed
    ? [...(await store.listVisibleTrips()), ...(await store.listTrashedTrips())]
    : await store.listVisibleTrips();
  const trip = trips.find((t) => t.id === tripId);
  if (!trip) {
    throw new ExecutionAdapterError("TRIP_NOT_FOUND", `Trip '${tripId}' was not found locally.`);
  }
  const [plan, budget, schedRes, bkRes, lgRes, clRes, wishlistItems, places] = await Promise.all([
    store.getTripPlanForTrip(tripId),
    store.getTripBudgetForTrip(tripId),
    store.listScheduleItemsForTrip(tripId),
    store.listBookingsForTrip(tripId),
    store.listTripLodgingsForTrip(tripId),
    store.listChecklistItemsForTrip(tripId),
    store.listWishlistItemsForTrip(tripId),
    store.listPlaces(),
  ]);
  if (
    schedRes.availability !== "READY" ||
    bkRes.availability !== "READY" ||
    lgRes.availability !== "READY" ||
    clRes.availability !== "READY"
  ) {
    await store.assertV3ReadyInTx(undefined, "loadReadyTripBundle");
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
  };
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
}): Promise<ScheduleConflictEvaluationDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);
  const ctx = buildLocalExecutionContext({
    trip: bundle.trip,
    plan,
    scheduleItems: bundle.scheduleItems,
    bookings: bundle.bookings,
    places: bundle.places,
    wishlistItems: bundle.wishlistItems,
    deviceTimezone: params.deviceTimezone,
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
  readonly tripId: string;
  readonly request: RippleShiftRequestDto;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly deviceTimezone?: string;
}): Promise<RippleShiftPreviewDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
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
  readonly tripId: string;
  readonly request: DisruptionRecoveryRequestDto;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly deviceTimezone?: string;
}): Promise<DisruptionRecoveryPreviewDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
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
  readonly tripId: string;
  readonly request: TransportSwitchRequestDto;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly deviceTimezone?: string;
}): Promise<TransportSwitchPreviewDto> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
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
  });
  return previewTransportSwitchTs(ctx, params.request);
}

export async function previewTripCancelLocal(params: {
  readonly store: SyncStore;
  readonly tripId: string;
  readonly nowUtcIso: string;
}): Promise<LocalTripCancelImpact> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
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
  readonly tripId: string;
  readonly proposed: {
    readonly start_at_utc?: string | null;
    readonly end_at_utc?: string | null;
    readonly start_timezone?: string | null;
    readonly end_timezone?: string | null;
  };
  readonly nowUtcIso: string;
}): Promise<LocalTripBoundariesImpact> {
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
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

export async function queueScheduleItemCreateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly itemId: string;
  readonly payload: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult<{ readonly conflicts: ScheduleConflictEvaluationDto }>> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.item.create",
    entityType: "schedule_item",
    entityId: params.itemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: async () => {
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
      const ianaTz =
        typeof params.payload.iana_timezone === "string"
          ? params.payload.iana_timezone
          : String(leg.timezone ?? "UTC");
      const durationMin =
        typeof params.payload.duration_minutes === "number" ? params.payload.duration_minutes : 60;

      validateDayTripScopeAndReturnWindowLocal({
        planWire: plan.data,
        legKey,
        dayTripKey:
          typeof params.payload.day_trip_key === "string" ? params.payload.day_trip_key : null,
        dayIndex,
        timeBasis,
        ianaTimezone: ianaTz,
        localDate: typeof params.payload.local_date === "string" ? params.payload.local_date : null,
        localTime: typeof params.payload.local_time === "string" ? params.payload.local_time : null,
        startUtc: typeof params.payload.start_utc === "string" ? params.payload.start_utc : null,
        endUtc: typeof params.payload.end_utc === "string" ? params.payload.end_utc : null,
        durationMinutes: durationMin,
        ambiguousPolicy: params.payload.ambiguous_policy as "REJECT" | "EARLIER" | "LATER" | undefined,
        nonexistentPolicy: params.payload.nonexistent_policy as
          | "REJECT"
          | "NEXT_VALID"
          | "SHIFT_FORWARD"
          | undefined,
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
        scope_id: scopeId,
        item_key: itemKey,
        title: String(params.payload.title ?? ""),
        kind: String(params.payload.kind ?? "SINGLE_PLACE"),
        fixity,
        leg_key: legKey,
        day_trip_key: params.payload.day_trip_key ?? null,
        day_index: dayIndex,
        time_basis: timeBasis,
        iana_timezone: ianaTz,
        start_utc: params.payload.start_utc ?? null,
        end_utc: params.payload.end_utc ?? null,
        local_date: params.payload.local_date ?? null,
        local_time: normalizeTimeHms(params.payload.local_time),
        ambiguous_policy: params.payload.ambiguous_policy ?? "REJECT",
        nonexistent_policy: params.payload.nonexistent_policy ?? "REJECT",
        duration_minutes: durationMin,
        place_id: params.payload.place_id ?? null,
        child_place_ids: Array.isArray(params.payload.child_place_ids)
          ? params.payload.child_place_ids
          : [],
        meals_included: Boolean(params.payload.meals_included),
        is_meal: Boolean(params.payload.is_meal),
        is_must_go: Boolean(params.payload.is_must_go),
        indoor_suitable:
          typeof params.payload.indoor_suitable === "boolean" ? params.payload.indoor_suitable : null,
        notes: typeof params.payload.notes === "string" ? params.payload.notes : "",
        segment_transport: params.payload.segment_transport ?? null,
        plan_status: "SCHEDULED",
        execution_status: "PLANNED",
        version: 1,
      };

      const proposedOverlay: VisibleEntityOverlay = {
        id: params.itemId,
        scopeId,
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
      });
      const conflicts = evaluateScheduleConflictsTs(proposedCtx);
      const redAffectingItem = conflicts.red_errors.filter((e) =>
        e.affected_item_ids.includes(itemKey)
      );
      if (redAffectingItem.length > 0 && !allowNeedsReview) {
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
          entity_kind: "SCHEDULE_ITEM",
          entity_id: params.itemId,
          reason_codes: redAffectingItem.map((r) => r.code),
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
        extra: { conflicts },
      };
    },
  });
}

export async function queueScheduleItemUpdateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly itemId: string;
  readonly patch: Readonly<Record<string, unknown>>;
  readonly allowNeedsReview?: boolean;
  readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult<{ readonly conflicts: ScheduleConflictEvaluationDto }>> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);
  const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "SCHEDULE_ITEM_NOT_FOUND",
      `Schedule item '${params.itemId}' not found locally.`
    );
  }

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.item.update",
    entityType: "schedule_item",
    entityId: params.itemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: async () => {
      const metadataOnlyKeys = new Set(["notes", "dismissed_warnings"]);
      const patchKeys = Object.keys(params.patch);
      if (patchKeys.length === 0) {
        throw new ExecutionAdapterError(
          "EMPTY_UPDATE",
          "schedule.item.update requires at least one patch field."
        );
      }
      const isExecutionOnlyPatch = patchKeys.every((k) => metadataOnlyKeys.has(k));
      const structuralTimeKeys = new Set([
        "leg_key",
        "day_trip_key",
        "day_index",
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
      const mutatesTimingOrScope = patchKeys.some((k) => structuralTimeKeys.has(k));

      if (existing.data.fixity === "HARD_BOOKING" && mutatesTimingOrScope) {
        throw new ExecutionAdapterError(
          "HARD_BOOKING_PROTECTED",
          "Cannot reschedule a HARD_BOOKING item directly; update via booking.upsert."
        );
      }

      const mergedWire: Record<string, unknown> = {
        ...existing.data,
        ...params.patch,
        id: existing.id,
        version: existing.version + 1,
      };
      if (Object.prototype.hasOwnProperty.call(params.patch, "local_time")) {
        mergedWire.local_time = normalizeTimeHms(params.patch.local_time);
      }

      const legKey = typeof mergedWire.leg_key === "string" ? mergedWire.leg_key : "";
      const dayIndex = typeof mergedWire.day_index === "number" ? mergedWire.day_index : null;
      const timeBasis = String(mergedWire.time_basis ?? "RELATIVE_DAY");
      const legs = readPlanLegs(plan.data);
      const leg = legs.find((l) => String(l.leg_key ?? l.leg_id ?? "") === legKey);
      const ianaTz =
        typeof mergedWire.iana_timezone === "string"
          ? mergedWire.iana_timezone
          : String(leg?.timezone ?? "UTC");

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
      });
      const conflicts = evaluateScheduleConflictsTs(proposedCtx);
      const itemKey = String(mergedWire.item_key ?? existing.id);
      const redAffectingItem = conflicts.red_errors.filter((e) =>
        e.affected_item_ids.includes(itemKey)
      );

      if (!isExecutionOnlyPatch && redAffectingItem.length > 0 && !params.allowNeedsReview) {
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
        extra: { conflicts },
      };
    },
  });
}

export async function queueScheduleItemDeleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly itemId: string;
  readonly returnToBackup?: boolean;
  readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);
  const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "SCHEDULE_ITEM_NOT_FOUND",
      `Schedule item '${params.itemId}' not found locally.`
    );
  }

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.item.delete",
    entityType: "schedule_item",
    entityId: params.itemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueScheduleItemSetStatusOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly itemId: string;
  readonly executionStatus: "PLANNED" | "DONE" | "SKIPPED";
  readonly returnToBackup?: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "SCHEDULE_ITEM_NOT_FOUND",
      `Schedule item '${params.itemId}' not found locally.`
    );
  }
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
    prepareInTx: async () => {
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
    },
  });
}

export async function queueScheduleItemPinToggleOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly itemId: string;
  readonly pinned: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);
  const existing = bundle.scheduleItems.find((s) => s.id === params.itemId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "SCHEDULE_ITEM_NOT_FOUND",
      `Schedule item '${params.itemId}' not found locally.`
    );
  }

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.item.pin_toggle",
    entityType: "schedule_item",
    entityId: params.itemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

function projectMutatedB1ItemsToWire(params: {
  readonly originalItems: readonly VisibleEntityOverlay[];
  readonly updatedB1Items: readonly ExecutionScheduleItemDto[];
}): Record<string, unknown>[] {
  const origByKey = new Map<string, VisibleEntityOverlay>();
  for (const item of params.originalItems) {
    origByKey.set(String(item.data.item_key ?? item.id), item);
  }
  const mutated: Record<string, unknown>[] = [];
  for (const nextB1 of params.updatedB1Items) {
    const orig = origByKey.get(nextB1.item_id);
    if (!orig) {
      continue;
    }
    const nextWire: Record<string, unknown> = {
      ...orig.data,
      id: orig.id,
      day_index: nextB1.day_index,
      plan_status: nextB1.schedule_status ?? orig.data.plan_status ?? "SCHEDULED",
      execution_status: nextB1.execution_status ?? orig.data.execution_status ?? "PLANNED",
      start_utc: nextB1.start_utc ?? null,
      end_utc: nextB1.end_utc ?? null,
      local_date: nextB1.local_date ?? null,
      local_time: nextB1.local_time ?? null,
      duration_minutes: nextB1.duration_minutes,
      ambiguous_policy: nextB1.ambiguous_policy ?? orig.data.ambiguous_policy ?? "REJECT",
      nonexistent_policy: nextB1.nonexistent_policy ?? orig.data.nonexistent_policy ?? "REJECT",
      fold: nextB1.fold ?? null,
      offset_seconds: nextB1.offset_at_confirmation_seconds ?? null,
      place_id: nextB1.place_id ?? null,
      title: nextB1.title,
      version: orig.version + 1,
    };
    if (canonicalizeJson(orig.data) !== canonicalizeJson({ ...nextWire, version: orig.version })) {
      mutated.push(nextWire);
    }
  }
  return mutated;
}

export async function queueRippleShiftApplyOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly request: RippleShiftRequestDto;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly clientCreatedAtIso: string;
  readonly onBeforeCommitInTx?: (tx: Parameters<SyncStore["assertV3ReadyInTx"]>[0]) => Promise<void>;
}): Promise<LocalAtomicQueueResult<{ readonly preview: RippleShiftPreviewDto }>> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.ripple_shift.apply",
    entityType: "trip_plan",
    entityId: plan.id,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    onBeforeCommitInTx: params.onBeforeCommitInTx,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueDisruptionApplyOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly request: DisruptionRecoveryRequestDto;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly preview: DisruptionRecoveryPreviewDto }>> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.disruption.apply",
    entityType: "trip_plan",
    entityId: plan.id,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueTransportSwitchOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly request: TransportSwitchRequestDto;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly manualTravelEstimates?: readonly TravelEstimateDto[];
  readonly manualPlaceAvailabilities?: readonly PlaceAvailabilityDto[];
  readonly manualOpeningOverrides?: readonly PlaceOpeningOverrideDto[];
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly preview: TransportSwitchPreviewDto }>> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "schedule.transport.switch",
    entityType: "trip_plan",
    entityId: plan.id,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueBookingUpsertOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly bookingId: string;
  readonly payload: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);
  const existing = bundle.bookings.find((b) => b.id === params.bookingId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "booking.upsert",
    entityType: "booking",
    entityId: params.bookingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
      const targetKind = String(params.payload.target_kind ?? "LEG");
      const targetId = String(params.payload.target_id ?? "");
      const isHard = params.payload.is_hard_booking !== false;
      const bookingKey =
        typeof params.payload.booking_key === "string" && params.payload.booking_key.length > 0
          ? params.payload.booking_key
          : existing
            ? String(existing.data.booking_key ?? existing.id)
            : params.bookingId;

      if (targetKind === "DAY_TRIP") {
        const dt = readPlanDayTrips(plan.data).find(
          (d) => String(d.day_trip_key ?? d.day_trip_id ?? "") === targetId
        );
        const baseLegKey = String(dt?.base_leg_key ?? dt?.base_leg_id ?? "");
        validateDayTripScopeAndReturnWindowLocal({
          planWire: plan.data,
          legKey: baseLegKey,
          dayTripKey: targetId,
          dayIndex: typeof params.payload.scheduled_day === "number" ? params.payload.scheduled_day : null,
          timeBasis: String(params.payload.time_basis ?? "FIXED_LOCAL"),
          ianaTimezone: String(params.payload.iana_timezone ?? "UTC"),
          localDate: typeof params.payload.local_date === "string" ? params.payload.local_date : null,
          localTime: typeof params.payload.local_time === "string" ? params.payload.local_time : null,
          startUtc: typeof params.payload.start_utc === "string" ? params.payload.start_utc : null,
          endUtc: typeof params.payload.end_utc === "string" ? params.payload.end_utc : null,
          durationMinutes:
            typeof params.payload.duration_minutes === "number" ? params.payload.duration_minutes : 60,
        });
      }

      // Compute converted_trip_minor if priced
      let convertedTripMinor: string | null = null;
      const srcMinor = parseOptionalBigIntStr(params.payload.source_amount_minor);
      const srcCurr =
        typeof params.payload.source_currency === "string"
          ? params.payload.source_currency.toUpperCase()
          : null;
      if (srcMinor !== null && srcCurr) {
        if (srcCurr === bundle.trip.baseCurrency) {
          convertedTripMinor = srcMinor.toString();
        } else if (params.payload.fx_snapshot && typeof params.payload.fx_snapshot === "object") {
          const fx = params.payload.fx_snapshot as Record<string, unknown>;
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
        }
      }

      // Redact confirmation_ref strictly — NEVER persist raw PNR in optimistic_effects or pre_image!
      const redactedRef = redactConfirmationRef(
        typeof params.payload.confirmation_ref === "string"
          ? params.payload.confirmation_ref
          : null
      );
      const nextVersion = existing ? existing.version + 1 : 1;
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
        scheduled_day: params.payload.scheduled_day ?? null,
        time_basis: String(params.payload.time_basis ?? "FIXED_LOCAL"),
        start_utc: params.payload.start_utc ?? null,
        end_utc: params.payload.end_utc ?? null,
        local_date: params.payload.local_date ?? null,
        local_time: normalizeTimeHms(params.payload.local_time),
        iana_timezone: String(params.payload.iana_timezone ?? "UTC"),
        duration_minutes: params.payload.duration_minutes ?? null,
        check_in_buffer_minutes: params.payload.check_in_buffer_minutes ?? 0,
        provider_name: params.payload.provider_name ?? "",
        confirmation_ref_redacted: redactedRef,
        source_amount_minor: srcMinor !== null ? srcMinor.toString() : null,
        source_currency: srcCurr,
        converted_trip_minor: convertedTripMinor,
        trip_currency: bundle.trip.baseCurrency,
        free_cancellation_deadline_utc: params.payload.free_cancellation_deadline_utc ?? null,
        place_id: params.payload.place_id ?? null,
        notes: params.payload.notes ?? "",
        status: "ACTIVE",
        version: nextVersion,
      };
      // Explicitly strip raw confirmation_ref from optimistic cache projection
      delete optimisticBooking.confirmation_ref;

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
          preImage: { booking: existing?.data ?? null, plan_revision: plan.version },
          optimisticEffects: {
            bookings: [optimisticBooking],
            trip_plan: bumpPlanWireRevision(plan.data),
          },
        },
      };
    },
  });
}

export async function queueBookingCancelOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly bookingId: string;
  readonly reason?: string;
  readonly removeLinkedScheduleItems?: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);
  const existing = bundle.bookings.find((b) => b.id === params.bookingId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "BOOKING_NOT_FOUND",
      `Booking '${params.bookingId}' not found locally.`
    );
  }

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "booking.cancel",
    entityType: "booking",
    entityId: params.bookingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
      const removeLinked = params.removeLinkedScheduleItems ?? true;
      const linkedItemIds = bundle.scheduleItems
        .filter((s) => s.data.booking_id === existing.id)
        .map((s) => s.id);
      const cancelledBooking: Record<string, unknown> = {
        ...existing.data,
        id: existing.id,
        status: "CANCELLED",
        version: existing.version + 1,
      };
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
          preImage: { booking: existing.data, plan_revision: plan.version },
          optimisticEffects: {
            bookings: [cancelledBooking],
            ...(removeLinked && linkedItemIds.length > 0
              ? { deleted_schedule_item_ids: linkedItemIds }
              : {}),
            trip_plan: bumpPlanWireRevision(plan.data),
          },
        },
      };
    },
  });
}

export async function queueNeedsReviewResolveOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly entryKey: string;
  readonly resolutionAction: "REATTACH" | "EDIT" | "MARK_CANCELLED";
  readonly targetKind?: "LEG" | "TRANSIT" | "BOUNDARY_TRANSIT" | "DAY_TRIP";
  readonly targetId?: string;
  readonly scheduledDay?: number | null;
  readonly bookingUpdates?: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "needs_review.resolve",
    entityType: "trip_plan",
    entityId: plan.id,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
      const nextPlanWire = bumpPlanWireRevision(plan.data);
      const prevReviews = Array.isArray(nextPlanWire.needs_review)
        ? nextPlanWire.needs_review.map((r) => asRecord(r))
        : [];
      nextPlanWire.needs_review = prevReviews.map((entry) =>
        entry.entry_key === params.entryKey ? { ...entry, status: "RESOLVED" } : entry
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
        baseVersion: plan.version,
        payload: wirePayload,
        preimage: {
          baseRevision: plan.version,
          ruleSetVersion: EXECUTION_RULE_SET_VERSION,
          previewInputHash: null,
          preImage: { trip_plan: plan.data },
          optimisticEffects: {
            trip_plan: nextPlanWire,
          },
        },
      };
    },
  });
}

export async function queueLodgingUpsertOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly lodgingId: string;
  readonly payload: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const plan = requirePlan(bundle);
  const existing = bundle.lodgings.find((l) => l.id === params.lodgingId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "lodging.upsert",
    entityType: "trip_lodging",
    entityId: params.lodgingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueLodgingDeleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly lodgingId: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const existing = bundle.lodgings.find((l) => l.id === params.lodgingId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "LODGING_NOT_FOUND",
      `Lodging '${params.lodgingId}' not found locally.`
    );
  }
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "lodging.delete",
    entityType: "trip_lodging",
    entityId: params.lodgingId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => ({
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
    }),
  });
}

export async function queueChecklistItemCreateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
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
  await loadReadyTripBundle(params.store, params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.create",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueChecklistItemUpdateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly checklistItemId: string;
  readonly patch: Readonly<Record<string, unknown>>;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const existing = bundle.checklistItems.find((c) => c.id === params.checklistItemId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "CHECKLIST_ITEM_NOT_FOUND",
      `Checklist item '${params.checklistItemId}' not found locally.`
    );
  }
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.update",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueChecklistItemSetStatusOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly checklistItemId: string;
  readonly status: "NOT_STARTED" | "IN_PROGRESS" | "DONE" | "SKIPPED";
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const existing = bundle.checklistItems.find((c) => c.id === params.checklistItemId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "CHECKLIST_ITEM_NOT_FOUND",
      `Checklist item '${params.checklistItemId}' not found locally.`
    );
  }
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.set_status",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => ({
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
    }),
  });
}

export async function queueChecklistItemDeleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly checklistItemId: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);
  const existing = bundle.checklistItems.find((c) => c.id === params.checklistItemId);
  if (!existing) {
    throw new ExecutionAdapterError(
      "CHECKLIST_ITEM_NOT_FOUND",
      `Checklist item '${params.checklistItemId}' not found locally.`
    );
  }
  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "checklist.item.delete",
    entityType: "checklist_item",
    entityId: params.checklistItemId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => ({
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
    }),
  });
}

// ---------------------------------------------------------------------------
// 8. All 7 R1.2-B3 Atomic Local Lifecycle Queue Adapters
// ---------------------------------------------------------------------------

export async function queueTripActivateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly clock: ClockTrustSnapshot;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.activate",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueTripCompleteOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly confirmComplete: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.complete",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueTripCancelOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly confirmCancel: boolean;
  readonly acknowledgeActiveHardBookings?: boolean;
  readonly expectedPreviewInputHash?: string;
  readonly previewToken?: string | null;
  readonly nowUtcIso: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly impact: LocalTripCancelImpact }>> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.cancel",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueTripArchiveOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.archive",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueTripRestoreOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly restoreKind: "ARCHIVE" | "TRASH";
  readonly nowUtcIso: string;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId, true);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.restore",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueTripUpdateBoundariesOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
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
  const bundle = await loadReadyTripBundle(params.store, params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.update_boundaries",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export async function queueTripSettingsUpdateOffline(params: {
  readonly store: SyncStore;
  readonly operationId: string;
  readonly tripId: string;
  readonly patch: Readonly<Record<string, unknown>>;
  readonly resetToDefaults?: boolean;
  readonly clientCreatedAtIso: string;
}): Promise<LocalAtomicQueueResult<{ readonly alertSettings: CanonicalTripAlertSettings }>> {
  const scopeId = tripScopeId(params.tripId);
  const bundle = await loadReadyTripBundle(params.store, params.tripId);

  return params.store.queueExecutionCommandAtomically({
    operationId: params.operationId,
    commandType: "trip.settings.update",
    entityType: "trip",
    entityId: params.tripId,
    scopeId,
    clientCreatedAtIso: params.clientCreatedAtIso,
    prepareInTx: async () => {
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
    },
  });
}

export { ExecutionDomainErrorTs };
