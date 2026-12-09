/**
 * Pure TypeScript, Hermes-safe route validation and two-phase structural preview mirrors
 * (ADR-005 / ROUTE-01).
 *
 * Mirrors:
 * - `backend/src/travel_partner/modules/exploration/domain/` (`validate_candidate_route`,
 *   `preview_candidate_route_structure_change`)
 * - `backend/src/travel_partner/modules/itinerary/domain/structure.py` (`preview_structure_change`)
 *
 * Strictly Hermes-safe: ZERO `node:*` imports, ZERO `Buffer` usage. Uses pure-TS
 * `canonicalizeJson` and `sha256HexPure` so mobile offline optimistic structural previews
 * produce byte-identical RFC 8785 JCS `preview_input_hash` and `preview_token` outputs
 * matching the FastAPI backend authority.
 */

import { sha256HexPure } from "@/platform/security/primitives";
import { canonicalizeJson } from "@/platform/sync/cursor";

export const MAX_TRIP_LEGS = 30;
export const MAX_TRIP_DAYS = 90;
export const ROUTE_RULE_SET_VERSION = "route-rules/v1";

export type OvernightKind = "NONE" | "ON_TRANSPORT" | "TRANSIT_LODGING";
export type TransitStatus = "UNSPECIFIED" | "SPECIFIED";
export type ScheduleFixity = "FLEXIBLE" | "PINNED" | "HARD_BOOKING";
export type TripState =
  | "EXPLORING"
  | "PLANNING"
  | "ACTIVE"
  | "COMPLETED"
  | "CANCELLED"
  | "ARCHIVED";
export type BoundaryKind = "START" | "END";
export type BookingTargetKind = "LEG" | "TRANSIT" | "BOUNDARY_TRANSIT" | "DAY_TRIP";
export type BookingStatus = "ACTIVE" | "NEEDS_REVIEW";
export type ScheduleItemStatus = "SCHEDULED" | "UNSCHEDULED" | "NEEDS_REVIEW";
export type DurationStrategy = "EXTEND_TRIP" | "REDISTRIBUTE_FUTURE_DAYS";
export type ExactMinorUnits = bigint | string;

const EXACT_MINOR_RE = /^-?(0|[1-9][0-9]*)$/;

export function parseExactMinorUnits(value: unknown, fieldName = "estimated_minor"): bigint {
  if (typeof value === "bigint") {
    return value;
  }
  if (typeof value === "string" && EXACT_MINOR_RE.test(value) && value !== "-0") {
    return BigInt(value);
  }
  throw new RouteDomainErrorTs(
    "INVALID_MINOR_UNIT_TYPE",
    `${fieldName} must be a BigInt or canonical integer string (got ${typeof value}).`
  );
}

function minorToCanonicalStr(
  value: ExactMinorUnits | null | undefined,
  fieldName = "estimated_minor"
): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  return parseExactMinorUnits(value, fieldName).toString();
}

export class RouteDomainErrorTs extends Error {
  public readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "RouteDomainErrorTs";
    this.code = code;
  }
}

export interface BoundaryPointDto {
  readonly location_code: string;
  readonly country_code: string;
  readonly timezone: string;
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
  readonly estimated_minor?: ExactMinorUnits | null;
}

export interface CandidateMainStopDto {
  readonly stop_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly timezone: string;
  readonly nights: number;
  readonly estimated_minor: ExactMinorUnits | null;
  readonly purpose_note?: string;
  readonly overlap_lodging_minor?: ExactMinorUnits;
}

export interface CandidateDayTripDto {
  readonly day_trip_id: string;
  readonly base_stop_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly estimated_minor: ExactMinorUnits | null;
  readonly notes?: string;
}

export interface CandidateTransitDto {
  readonly transit_id: string;
  readonly from_stop_id: string;
  readonly to_stop_id: string;
  readonly status: TransitStatus;
  readonly options?: readonly TransitOptionDto[];
  readonly selected_option_id?: string | null;
  readonly estimated_minor: ExactMinorUnits | null;
  readonly estimated_duration_minutes: number | null;
  readonly overnight_kind: OvernightKind;
  readonly overnight_nights: number;
  readonly included_in_main_ticket: boolean;
}

export interface DisplacedCandidateTransitDto {
  readonly entry_id: string;
  readonly original_transit: CandidateTransitDto;
  readonly original_from_city_code: string;
  readonly original_to_city_code: string;
  readonly reason: string;
}

export interface CandidateRouteDto {
  readonly route_id: string;
  readonly route_revision: number;
  readonly total_days: number;
  readonly expected_travelers: number;
  readonly main_stops: readonly CandidateMainStopDto[];
  readonly transits: readonly CandidateTransitDto[];
  readonly day_trips: readonly CandidateDayTripDto[];
  readonly day_budget_contexts: readonly (readonly [number, string])[];
  readonly start_boundary: BoundaryPointDto | null;
  readonly end_boundary: BoundaryPointDto | null;
  readonly displaced_transits_needs_review?: readonly DisplacedCandidateTransitDto[];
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

export type CandidateStructureCommandDto =
  | {
      readonly type: "CandidateInsertStop";
      readonly stop: CandidateMainStopDto;
      readonly insert_index: number;
    }
  | {
      readonly type: "CandidateRemoveStop";
      readonly stop_id: string;
    }
  | {
      readonly type: "CandidateReorderStops";
      readonly ordered_stop_ids: readonly string[];
    }
  | {
      readonly type: "CandidateRemoveDayTrip";
      readonly day_trip_id: string;
    }
  | {
      readonly type: "CandidateMergeAdjacentStops";
      readonly first_stop_id: string;
      readonly second_stop_id: string;
    };

export interface CandidateRouteImpactPreviewDto {
  readonly command_type: string;
  readonly route_id: string;
  readonly base_route_revision: number;
  readonly rule_set_version: string;
  readonly preview_input_hash: string;
  readonly preview_token: string;
  readonly expires_at_utc: string;
  readonly resulting_stop_count: number;
  readonly resulting_total_days: number;
  readonly blocking_reasons: readonly string[];
  readonly broken_transits_with_data_ids: readonly string[];
  readonly reusable_broken_transit_ids: readonly string[];
  readonly orphaned_day_trip_ids: readonly string[];
  readonly adjacent_merge_pairs: readonly (readonly [string, string])[];
  readonly country_reentry_warnings: readonly string[];
  readonly resulting_estimate_status: "COMPLETE" | "INCOMPLETE_ESTIMATE";
  readonly can_proceed_with_decisions: boolean;
}

export interface TripLegDto {
  readonly leg_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly timezone: string;
  readonly start_day: number;
  readonly end_day: number;
  readonly nights: number;
  readonly started?: boolean;
  readonly estimated_minor?: ExactMinorUnits | null;
}

export interface InterLegTransitDto {
  readonly transit_id: string;
  readonly from_leg_id: string;
  readonly to_leg_id: string;
  readonly status: TransitStatus;
  readonly options?: readonly TransitOptionDto[];
  readonly selected_option_id?: string | null;
  readonly overnight_kind: OvernightKind;
  readonly overnight_nights: number;
  readonly departure_day?: number | null;
  readonly departure_minute_of_day?: number | null;
  readonly started?: boolean;
  readonly estimated_minor?: ExactMinorUnits | null;
  readonly estimated_duration_minutes?: number | null;
  readonly included_in_main_ticket?: boolean;
}

export interface TripBoundaryTransitDto {
  readonly boundary_transit_id: string;
  readonly boundary_kind: BoundaryKind;
  readonly from_location_code: string;
  readonly to_location_code: string;
  readonly leg_id: string;
  readonly status?: TransitStatus;
  readonly departure_day?: number | null;
}

export interface DayTripDestinationDto {
  readonly day_trip_id: string;
  readonly base_leg_id: string;
  readonly city_code: string;
  readonly country_code: string;
  readonly scheduled_day?: number | null;
  readonly return_minute_of_day?: number | null;
  readonly place_ids?: readonly string[];
  readonly estimated_minor?: ExactMinorUnits | null;
  readonly notes?: string;
}

export interface BookingRecordDto {
  readonly booking_id: string;
  readonly title: string;
  readonly is_hard_booking: boolean;
  readonly target_kind: BookingTargetKind;
  readonly target_id: string;
  readonly scheduled_day?: number | null;
  readonly status: BookingStatus;
}

export interface ScheduleItemRecordDto {
  readonly item_id: string;
  readonly leg_id: string | null;
  readonly day_trip_id: string | null;
  readonly title: string;
  readonly day_index: number | null;
  readonly start_minute: number;
  readonly end_minute: number;
  readonly fixity: ScheduleFixity;
  readonly booking_id?: string | null;
  readonly participants?: readonly string[];
  readonly status: ScheduleItemStatus;
}

export type CandidateTransitDataAction = "REUSE" | "KEEP_IN_NEEDS_REVIEW" | "DISCARD_WITH_CONFIRMATION";
export type CandidateDayTripAction = "REASSIGN_STOP" | "REMOVE";
export type HardBookingAction = "REATTACH_IF_VALID" | "MOVE_TO_NEEDS_REVIEW" | "CANCEL_OPERATION";
export type PlanDayTripAction =
  | "REASSIGN_LEG"
  | "PROMOTE_TO_LEG"
  | "MOVE_PLACES_TO_WISHLIST"
  | "REMOVE";

export interface CandidateDayTripDecisionDto {
  readonly action: CandidateDayTripAction;
  readonly target_stop_id?: string | null;
}

export interface CandidateStructureDecisionsDto {
  readonly transit_data_actions?: readonly (readonly [string, CandidateTransitDataAction])[];
  readonly day_trip_actions?: readonly (readonly [string, CandidateDayTripDecisionDto])[];
  readonly confirm_adjacent_city_merge?: boolean;
}

export interface PlanDayTripDecisionDto {
  readonly action: PlanDayTripAction;
  readonly target_leg_id?: string | null;
  readonly promoted_leg_id?: string | null;
  readonly promoted_timezone?: string;
}

export interface StructureChangeDecisionsDto {
  readonly hard_booking_actions?: readonly (readonly [string, HardBookingAction])[];
  readonly transit_data_actions?: readonly (readonly [string, CandidateTransitDataAction])[];
  readonly day_trip_actions?: readonly (readonly [string, PlanDayTripDecisionDto])[];
  readonly confirm_adjacent_city_merge?: boolean;
  readonly confirm_pinned_swap?: boolean;
  readonly confirm_apply_with_red_conflicts?: boolean;
}

export interface NeedsReviewEntryDto {
  readonly entry_id: string;
  readonly source_kind: string;
  readonly source_id: string;
  readonly reason: string;
  readonly original_target_id: string;
}

export interface TripPlanDto {
  readonly plan_id: string;
  readonly plan_revision: number;
  readonly trip_state: TripState;
  readonly total_days: number;
  readonly expected_travelers: number;
  readonly legs: readonly TripLegDto[];
  readonly inter_leg_transits: readonly InterLegTransitDto[];
  readonly boundary_transits?: readonly TripBoundaryTransitDto[];
  readonly day_trips?: readonly DayTripDestinationDto[];
  readonly bookings?: readonly BookingRecordDto[];
  readonly schedule_items?: readonly ScheduleItemRecordDto[];
  readonly needs_review?: readonly NeedsReviewEntryDto[];
  readonly wishlist_place_ids?: readonly string[];
  readonly start_boundary?: BoundaryPointDto | null;
  readonly end_boundary?: BoundaryPointDto | null;
}

export interface ScheduleSlotProposalDto {
  readonly item_id: string;
  readonly new_day_index: number;
  readonly new_start_minute: number;
  readonly new_end_minute: number;
}

export type StructureCommandDto =
  | {
      readonly type: "InsertTripLeg";
      readonly new_leg: TripLegDto;
      readonly insert_index: number;
      readonly duration_strategy?: DurationStrategy;
      readonly added_days?: number;
      readonly redistributed_leg_nights?: readonly (readonly [string, number])[];
    }
  | {
      readonly type: "RemoveTripLeg";
      readonly leg_id: string;
    }
  | {
      readonly type: "MoveTripLeg";
      readonly new_leg_order: readonly string[];
    }
  | {
      readonly type: "AddDayTrip";
      readonly day_trip: DayTripDestinationDto;
    }
  | {
      readonly type: "ScheduleDayTrip";
      readonly day_trip_id: string;
      readonly scheduled_day: number;
      readonly return_minute_of_day: number;
    }
  | {
      readonly type: "RemoveDayTrip";
      readonly day_trip_id: string;
    }
  | {
      readonly type: "PromoteDayTripToTripLeg";
      readonly day_trip_id: string;
      readonly new_leg_id: string;
      readonly new_leg_timezone: string;
      readonly nights: number;
      readonly split_base_leg?: boolean;
      readonly return_leg_id?: string | null;
      readonly added_days?: number;
      readonly duration_strategy?: DurationStrategy;
      readonly redistributed_leg_nights?: readonly (readonly [string, number])[];
    }
  | {
      readonly type: "DemoteTripLegToDayTrip";
      readonly leg_id: string;
      readonly target_base_leg_id: string;
    }
  | {
      readonly type: "ApplyScheduleProposal";
      readonly proposals: readonly ScheduleSlotProposalDto[];
    }
  | {
      readonly type: "FullDaySwap";
      readonly leg_id: string;
      readonly day_a: number;
      readonly day_b: number;
    };

export interface StructureImpactPreviewDto {
  readonly command_type: string;
  readonly base_plan_revision: number;
  readonly rule_set_version: string;
  readonly preview_input_hash: string;
  readonly preview_token: string;
  readonly expires_at_utc: string;
  readonly resulting_leg_count: number;
  readonly resulting_total_days: number;
  readonly blocking_reasons: readonly string[];
  readonly affected_hard_booking_ids: readonly string[];
  readonly affected_soft_booking_ids: readonly string[];
  readonly broken_transits_with_data_ids: readonly string[];
  readonly reusable_broken_transit_ids: readonly string[];
  readonly orphaned_day_trip_ids: readonly string[];
  readonly unscheduled_item_ids: readonly string[];
  readonly preserved_hard_booking_ids_on_original_slot: readonly string[];
  readonly red_conflict_item_ids: readonly string[];
  readonly adjacent_merge_pairs: readonly (readonly [string, string])[];
  readonly boundaries_changed: readonly BoundaryKind[];
  readonly visa_reentry_warnings: readonly string[];
  readonly budget_forecast_revision_needed: boolean;
  readonly affected_hard_booking_item_ids: readonly string[];
  readonly can_proceed_with_decisions: boolean;
}

export function canonicalizeJcs(value: unknown): string {
  return canonicalizeJson(value);
}

export function computeJcsSha256(payload: Record<string, unknown>): string {
  return sha256HexPure(canonicalizeJson(payload));
}

function normCode(raw: string): string {
  return raw.trim().toUpperCase();
}

function sortedUnique(items: Iterable<string>): string[] {
  return Array.from(new Set(items)).sort();
}

function addSecondsUtcIso(nowUtcIso: string, seconds: number): string {
  const ms = Date.parse(nowUtcIso);
  if (Number.isNaN(ms)) {
    throw new RouteDomainErrorTs("INVALID_UTC_TIMESTAMP", `Invalid UTC timestamp: ${nowUtcIso}`);
  }
  return new Date(ms + seconds * 1000).toISOString().replace(".000Z", "Z");
}

function transitHasUserData(tr: {
  readonly status: TransitStatus;
  readonly options?: readonly TransitOptionDto[];
  readonly estimated_minor?: ExactMinorUnits | null;
  readonly estimated_duration_minutes?: number | null;
  readonly included_in_main_ticket?: boolean;
}): boolean {
  return (
    tr.status === "SPECIFIED" ||
    (tr.options !== undefined && tr.options.length > 0) ||
    (tr.estimated_minor !== undefined && tr.estimated_minor !== null) ||
    (tr.estimated_duration_minutes !== undefined && tr.estimated_duration_minutes !== null) ||
    Boolean(tr.included_in_main_ticket)
  );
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

  for (const stop of route.main_stops) {
    if (stop.nights < 0) {
      structuralErrors.push(`NEGATIVE_STOP_NIGHTS:${stop.stop_id}`);
    }
    if (stop.estimated_minor !== null) {
      parseExactMinorUnits(stop.estimated_minor, `main_stops[${stop.stop_id}].estimated_minor`);
    }
    if (stop.overlap_lodging_minor !== undefined) {
      parseExactMinorUnits(
        stop.overlap_lodging_minor,
        `main_stops[${stop.stop_id}].overlap_lodging_minor`
      );
    }
  }
  for (const tr of route.transits) {
    if (tr.estimated_minor !== null) {
      parseExactMinorUnits(tr.estimated_minor, `transits[${tr.transit_id}].estimated_minor`);
    }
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

  for (const dt of route.day_trips) {
    if (dt.estimated_minor !== null) {
      parseExactMinorUnits(dt.estimated_minor, `day_trips[${dt.day_trip_id}].estimated_minor`);
    }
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
// CandidateRoute Two-Phase Structural Preview Mirror (Exploring — Zero TripPlan Dependency)
// ---------------------------------------------------------------------------

function serializeCandidateCommandForHash(
  command: CandidateStructureCommandDto
): Record<string, unknown> {
  if (command.type === "CandidateInsertStop") {
    return {
      type: "CandidateInsertStop",
      insert_index: command.insert_index,
      stop: {
        stop_id: command.stop.stop_id,
        city_code: normCode(command.stop.city_code),
        country_code: normCode(command.stop.country_code),
        timezone: command.stop.timezone,
        nights: command.stop.nights,
        estimated_minor: minorToCanonicalStr(command.stop.estimated_minor, "command.stop.estimated_minor"),
      },
    };
  }
  if (command.type === "CandidateRemoveStop") {
    return { type: "CandidateRemoveStop", stop_id: command.stop_id };
  }
  if (command.type === "CandidateReorderStops") {
    return {
      type: "CandidateReorderStops",
      ordered_stop_ids: [...command.ordered_stop_ids],
    };
  }
  if (command.type === "CandidateRemoveDayTrip") {
    return { type: "CandidateRemoveDayTrip", day_trip_id: command.day_trip_id };
  }
  return {
    type: "CandidateMergeAdjacentStops",
    first_stop_id: command.first_stop_id,
    second_stop_id: command.second_stop_id,
  };
}

function candidateRouteSnapshotForHash(route: CandidateRouteDto): Record<string, unknown> {
  return {
    route_id: route.route_id,
    route_revision: route.route_revision,
    total_days: route.total_days,
    expected_travelers: route.expected_travelers,
    main_stops: route.main_stops.map((s) => ({
      stop_id: s.stop_id,
      city_code: normCode(s.city_code),
      country_code: normCode(s.country_code),
      timezone: s.timezone,
      nights: s.nights,
      estimated_minor: minorToCanonicalStr(s.estimated_minor, `main_stops[${s.stop_id}].estimated_minor`),
    })),
    transits: route.transits.map((t) => ({
      transit_id: t.transit_id,
      from_stop_id: t.from_stop_id,
      to_stop_id: t.to_stop_id,
      status: t.status,
      has_user_data: transitHasUserData(t),
      overnight_kind: t.overnight_kind,
      overnight_nights: t.overnight_nights,
      included_in_main_ticket: t.included_in_main_ticket,
      estimated_minor: minorToCanonicalStr(t.estimated_minor, `transits[${t.transit_id}].estimated_minor`),
      estimated_duration_minutes: t.estimated_duration_minutes,
    })),
    day_trips: route.day_trips.map((dt) => ({
      day_trip_id: dt.day_trip_id,
      base_stop_id: dt.base_stop_id,
      city_code: normCode(dt.city_code),
      country_code: normCode(dt.country_code),
      estimated_minor: minorToCanonicalStr(dt.estimated_minor, `day_trips[${dt.day_trip_id}].estimated_minor`),
    })),
    displaced_transit_entry_ids: (route.displaced_transits_needs_review ?? [])
      .map((entry) => entry.entry_id)
      .sort(),
    day_budget_contexts: route.day_budget_contexts.map(([dayIdx, sid]) => [dayIdx, sid]),
    start_boundary: route.start_boundary ? route.start_boundary.location_code : null,
    end_boundary: route.end_boundary ? route.end_boundary.location_code : null,
  };
}

function optionsSegmentsCompatible(
  options: readonly TransitOptionDto[] | undefined,
  fromCity: string,
  toCity: string
): boolean {
  for (const opt of options ?? []) {
    if (opt.segments.length > 0) {
      const firstSeg = opt.segments[0]!;
      const lastSeg = opt.segments[opt.segments.length - 1]!;
      if (normCode(firstSeg.origin_code) !== fromCity) return false;
      if (normCode(lastSeg.destination_code) !== toCity) return false;
      for (let i = 0; i < opt.segments.length - 1; i += 1) {
        if (
          normCode(opt.segments[i]!.destination_code) !== normCode(opt.segments[i + 1]!.origin_code)
        ) {
          return false;
        }
      }
    }
  }
  return true;
}

export function previewCandidateRouteStructureChangeTs(
  route: CandidateRouteDto,
  command: CandidateStructureCommandDto,
  options: {
    readonly now_utc: string;
    readonly rule_set_version?: string;
    readonly token_ttl_seconds?: number;
  }
): CandidateRouteImpactPreviewDto {
  const ruleSetVersion = options.rule_set_version ?? ROUTE_RULE_SET_VERSION;
  const ttlSeconds = options.token_ttl_seconds ?? 900;

  const preValidation = validateCandidateRouteTs(route);
  if (!preValidation.is_structurally_valid) {
    if (command.type === "CandidateMergeAdjacentStops") {
      const allowed = `ADJACENT_DUPLICATE_CITY:${command.first_stop_id}:${command.second_stop_id}`;
      const remaining = preValidation.structural_errors.filter((e) => e !== allowed);
      if (remaining.length > 0) {
        throw new RouteDomainErrorTs(
          remaining[0]!,
          `Corrupt candidate route: ${remaining.join(", ")}`
        );
      }
    } else {
      throw new RouteDomainErrorTs(
        preValidation.structural_errors[0]!,
        `Corrupt candidate route: ${preValidation.structural_errors.join(", ")}`
      );
    }
  }

  const blocking: string[] = [];
  const orphanedDayTrips: string[] = [];
  const removedStopIds = new Set<string>();
  let rawStops: readonly CandidateMainStopDto[] = route.main_stops;

  if (route.total_days > MAX_TRIP_DAYS) {
    blocking.push("EXCEEDS_MAX_DAYS");
  }

  if (command.type === "CandidateInsertStop") {
    if (command.insert_index < 0 || command.insert_index > route.main_stops.length) {
      blocking.push("INVALID_INSERT_INDEX");
    }
    if (route.main_stops.some((s) => s.stop_id === command.stop.stop_id)) {
      blocking.push("DUPLICATE_STOP_ID");
    }
    if (command.stop.nights < 0) {
      blocking.push("NEGATIVE_STOP_NIGHTS");
    }
    if (command.insert_index >= 0 && command.insert_index <= route.main_stops.length) {
      rawStops = [
        ...route.main_stops.slice(0, command.insert_index),
        command.stop,
        ...route.main_stops.slice(command.insert_index),
      ];
    }
  } else if (command.type === "CandidateRemoveStop") {
    if (route.main_stops.length <= 1) {
      blocking.push("NO_MAIN_STOP");
    }
    if (!route.main_stops.some((s) => s.stop_id === command.stop_id)) {
      blocking.push("UNKNOWN_STOP_ID");
    } else {
      removedStopIds.add(command.stop_id);
      rawStops = route.main_stops.filter((s) => s.stop_id !== command.stop_id);
      for (const dt of route.day_trips) {
        if (dt.base_stop_id === command.stop_id) {
          orphanedDayTrips.push(dt.day_trip_id);
        }
      }
    }
  } else if (command.type === "CandidateReorderStops") {
    const byId = new Map(route.main_stops.map((s) => [s.stop_id, s]));
    const orderSet = new Set(command.ordered_stop_ids);
    if (
      command.ordered_stop_ids.length !== route.main_stops.length ||
      orderSet.size !== byId.size ||
      command.ordered_stop_ids.some((sid) => !byId.has(sid))
    ) {
      blocking.push("INVALID_REORDER");
    } else {
      rawStops = command.ordered_stop_ids.map((sid) => byId.get(sid)!);
    }
  } else if (command.type === "CandidateRemoveDayTrip") {
    if (!route.day_trips.some((dt) => dt.day_trip_id === command.day_trip_id)) {
      blocking.push("UNKNOWN_DAY_TRIP_ID");
    }
  } else {
    const stopIds = route.main_stops.map((s) => s.stop_id);
    const idxA = stopIds.indexOf(command.first_stop_id);
    const idxB = stopIds.indexOf(command.second_stop_id);
    if (idxA === -1 || idxB === -1) {
      blocking.push("UNKNOWN_STOP_ID");
    } else if (
      idxB !== idxA + 1 ||
      normCode(route.main_stops[idxA]!.city_code) !== normCode(route.main_stops[idxB]!.city_code)
    ) {
      blocking.push("STOPS_NOT_ADJACENT_SAME_CITY");
    }
  }

  // Collapse adjacent same-city stops deterministically
  const resultingStops: CandidateMainStopDto[] = [];
  const mergePairs: [string, string][] = [];
  const mergedFromTo = new Map<string, string>();
  for (const stop of rawStops) {
    const prev = resultingStops[resultingStops.length - 1];
    if (prev && normCode(prev.city_code) === normCode(stop.city_code)) {
      const combinedEst =
        prev.estimated_minor !== null && stop.estimated_minor !== null
          ? (
              parseExactMinorUnits(prev.estimated_minor) +
              parseExactMinorUnits(stop.estimated_minor)
            ).toString()
          : null;
      const combinedOverlap = (
        (prev.overlap_lodging_minor !== undefined
          ? parseExactMinorUnits(prev.overlap_lodging_minor, "overlap_lodging_minor")
          : 0n) +
        (stop.overlap_lodging_minor !== undefined
          ? parseExactMinorUnits(stop.overlap_lodging_minor, "overlap_lodging_minor")
          : 0n)
      ).toString();
      const combinedNote = [prev.purpose_note ?? "", stop.purpose_note ?? ""]
        .filter((p) => p.length > 0)
        .join(" | ");
      resultingStops[resultingStops.length - 1] = {
        ...prev,
        nights: prev.nights + stop.nights,
        estimated_minor: combinedEst,
        purpose_note: combinedNote,
        overlap_lodging_minor: combinedOverlap,
      };
      mergePairs.push([prev.stop_id, stop.stop_id]);
      mergedFromTo.set(stop.stop_id, prev.stop_id);
    } else {
      resultingStops.push(stop);
    }
  }

  if (resultingStops.length < 1) {
    blocking.push("NO_MAIN_STOP");
  }
  if (resultingStops.length > MAX_TRIP_LEGS) {
    blocking.push("EXCEEDS_MAX_LEGS");
  }

  const blockingSorted = sortedUnique(blocking);
  const orphanedSorted = sortedUnique(orphanedDayTrips);

  let brokenIds: string[] = [];
  let reusableIds: string[] = [];
  let resultingEstimateStatus: "COMPLETE" | "INCOMPLETE_ESTIMATE" = "INCOMPLETE_ESTIMATE";

  if (blockingSorted.length === 0) {
    const oldCity = new Map(route.main_stops.map((s) => [s.stop_id, normCode(s.city_code)]));
    const newCity = new Map(resultingStops.map((s) => [s.stop_id, normCode(s.city_code)]));
    const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;
    const oldByPair = new Map(route.transits.map((t) => [pairKey(t.from_stop_id, t.to_stop_id), t]));
    const newPairs: [string, string][] = [];
    const newPairSet = new Set<string>();
    for (let i = 0; i < resultingStops.length - 1; i += 1) {
      const pair: [string, string] = [resultingStops[i]!.stop_id, resultingStops[i + 1]!.stop_id];
      newPairs.push(pair);
      newPairSet.add(pairKey(pair[0], pair[1]));
    }

    const brokenWithData = route.transits
      .filter((t) => !newPairSet.has(pairKey(t.from_stop_id, t.to_stop_id)) && transitHasUserData(t))
      .sort((a, b) => (a.transit_id < b.transit_id ? -1 : a.transit_id > b.transit_id ? 1 : 0));

    const emptySlots = newPairs.filter(([a, b]) => !oldByPair.has(pairKey(a, b)));
    const claimed = new Set<string>();
    const reusableList: string[] = [];

    for (const tr of brokenWithData) {
      const oldFromCity = oldCity.get(tr.from_stop_id) ?? "";
      const oldToCity = oldCity.get(tr.to_stop_id) ?? "";
      if (!oldFromCity || !oldToCity) continue;
      for (const slot of emptySlots) {
        const skey = pairKey(slot[0], slot[1]);
        if (claimed.has(skey)) continue;
        const slotFromCity = newCity.get(slot[0]) ?? "";
        const slotToCity = newCity.get(slot[1]) ?? "";
        if (
          slotFromCity === oldFromCity &&
          slotToCity === oldToCity &&
          optionsSegmentsCompatible(tr.options, slotFromCity, slotToCity)
        ) {
          claimed.add(skey);
          reusableList.push(tr.transit_id);
          break;
        }
      }
    }

    brokenIds = brokenWithData.map((t) => t.transit_id);
    reusableIds = sortedUnique(reusableList);

    // Simulate post-apply route for estimate completeness status
    const usedIds = new Set(route.transits.map((t) => t.transit_id));
    const simTransits: CandidateTransitDto[] = newPairs.map(([fromId, toId]) => {
      const existing = oldByPair.get(pairKey(fromId, toId));
      if (existing) return existing;
      let cid = `ct-${fromId}-to-${toId}`;
      let suffix = 1;
      while (usedIds.has(cid)) {
        suffix += 1;
        cid = `ct-${fromId}-to-${toId}-${suffix}`;
      }
      usedIds.add(cid);
      return {
        transit_id: cid,
        from_stop_id: fromId,
        to_stop_id: toId,
        status: "UNSPECIFIED",
        estimated_minor: null,
        estimated_duration_minutes: null,
        overnight_kind: "NONE",
        overnight_nights: 0,
        included_in_main_ticket: false,
      };
    });
    const survivingIds = new Set(resultingStops.map((s) => s.stop_id));
    const simDayTrips: CandidateDayTripDto[] = [];
    for (const dt of route.day_trips) {
      if (command.type === "CandidateRemoveDayTrip" && dt.day_trip_id === command.day_trip_id) {
        continue;
      }
      if (removedStopIds.has(dt.base_stop_id)) continue;
      simDayTrips.push({
        ...dt,
        base_stop_id: mergedFromTo.get(dt.base_stop_id) ?? dt.base_stop_id,
      });
    }
    const simContexts: [number, string][] = [];
    for (const [dayIdx, sid] of route.day_budget_contexts) {
      const resolved = mergedFromTo.get(sid) ?? sid;
      if (survivingIds.has(resolved)) {
        simContexts.push([dayIdx, resolved]);
      }
    }
    const simValidation = validateCandidateRouteTs({
      ...route,
      main_stops: resultingStops,
      transits: simTransits,
      day_trips: simDayTrips,
      day_budget_contexts: simContexts,
    });
    resultingEstimateStatus = simValidation.estimate_status;
  }

  const reentries = detectCountryReentries(resultingStops.map((s) => s.country_code));
  const cmdPayload = serializeCandidateCommandForHash(command);
  const previewInputHash = computeJcsSha256({
    base_route: candidateRouteSnapshotForHash(route),
    command: cmdPayload,
    rule_set_version: ruleSetVersion,
  });
  const tokenMaterial = {
    adjacent_merge_pairs: mergePairs.map(([a, b]) => [a, b]),
    blocking_reasons: blockingSorted,
    broken_transits_with_data_ids: brokenIds,
    orphaned_day_trip_ids: orphanedSorted,
    preview_input_hash: previewInputHash,
    resulting_stop_count: resultingStops.length,
    resulting_total_days: route.total_days,
  };
  const previewToken = `cprev_${computeJcsSha256(tokenMaterial).slice(0, 24)}`;

  return {
    command_type: String(cmdPayload.type),
    route_id: route.route_id,
    base_route_revision: route.route_revision,
    rule_set_version: ruleSetVersion,
    preview_input_hash: previewInputHash,
    preview_token: previewToken,
    expires_at_utc: addSecondsUtcIso(options.now_utc, ttlSeconds),
    resulting_stop_count: resultingStops.length,
    resulting_total_days: route.total_days,
    blocking_reasons: blockingSorted,
    broken_transits_with_data_ids: brokenIds,
    reusable_broken_transit_ids: reusableIds,
    orphaned_day_trip_ids: orphanedSorted,
    adjacent_merge_pairs: mergePairs,
    country_reentry_warnings: reentries,
    resulting_estimate_status: resultingEstimateStatus,
    can_proceed_with_decisions: blockingSorted.length === 0,
  };
}

// ---------------------------------------------------------------------------
// TripPlan Two-Phase Structural Preview Mirror (Planning / Active Offline Mirror)
// ---------------------------------------------------------------------------

function serializePlanCommandForHash(command: StructureCommandDto): Record<string, unknown> {
  if (command.type === "InsertTripLeg") {
    const redistributed = [...(command.redistributed_leg_nights ?? [])].sort((a, b) =>
      a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] - b[1]
    );
    return {
      type: "InsertTripLeg",
      insert_index: command.insert_index,
      duration_strategy: command.duration_strategy ?? "EXTEND_TRIP",
      added_days: command.added_days ?? 0,
      redistributed_leg_nights: redistributed.map(([legId, nights]) => [legId, nights]),
      new_leg: {
        leg_id: command.new_leg.leg_id,
        city_code: normCode(command.new_leg.city_code),
        country_code: normCode(command.new_leg.country_code),
        timezone: command.new_leg.timezone,
        start_day: command.new_leg.start_day,
        end_day: command.new_leg.end_day,
        nights: command.new_leg.nights,
        estimated_minor: minorToCanonicalStr(
          command.new_leg.estimated_minor,
          "command.new_leg.estimated_minor"
        ),
      },
    };
  }
  if (command.type === "RemoveTripLeg") {
    return { type: "RemoveTripLeg", leg_id: command.leg_id };
  }
  if (command.type === "MoveTripLeg") {
    return { type: "MoveTripLeg", new_leg_order: [...command.new_leg_order] };
  }
  if (command.type === "AddDayTrip") {
    return {
      type: "AddDayTrip",
      day_trip_id: command.day_trip.day_trip_id,
      base_leg_id: command.day_trip.base_leg_id,
      city_code: normCode(command.day_trip.city_code),
    };
  }
  if (command.type === "ScheduleDayTrip") {
    return {
      type: "ScheduleDayTrip",
      day_trip_id: command.day_trip_id,
      scheduled_day: command.scheduled_day,
      return_minute_of_day: command.return_minute_of_day,
    };
  }
  if (command.type === "RemoveDayTrip") {
    return { type: "RemoveDayTrip", day_trip_id: command.day_trip_id };
  }
  if (command.type === "PromoteDayTripToTripLeg") {
    const redistributed = [...(command.redistributed_leg_nights ?? [])].sort((a, b) =>
      a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] - b[1]
    );
    return {
      type: "PromoteDayTripToTripLeg",
      day_trip_id: command.day_trip_id,
      new_leg_id: command.new_leg_id,
      new_leg_timezone: command.new_leg_timezone,
      nights: command.nights,
      split_base_leg: command.split_base_leg ?? true,
      return_leg_id: command.return_leg_id ?? null,
      added_days: command.added_days ?? 0,
      duration_strategy: command.duration_strategy ?? "EXTEND_TRIP",
      redistributed_leg_nights: redistributed.map(([legId, nights]) => [legId, nights]),
    };
  }
  if (command.type === "DemoteTripLegToDayTrip") {
    return {
      type: "DemoteTripLegToDayTrip",
      leg_id: command.leg_id,
      target_base_leg_id: command.target_base_leg_id,
    };
  }
  if (command.type === "ApplyScheduleProposal") {
    return {
      type: "ApplyScheduleProposal",
      proposals: command.proposals.map((p) => ({
        item_id: p.item_id,
        new_day_index: p.new_day_index,
        new_start_minute: p.new_start_minute,
        new_end_minute: p.new_end_minute,
      })),
    };
  }
  return {
    type: "FullDaySwap",
    leg_id: command.leg_id,
    day_a: command.day_a,
    day_b: command.day_b,
  };
}

function compareStringOrNull(a: string | number | null, b: string | number | null): number {
  if (a === b) return 0;
  if (a === null) return -1;
  if (b === null) return 1;
  return a < b ? -1 : 1;
}

function planSnapshotForHash(plan: TripPlanDto): Record<string, unknown> {
  const bookings = plan.bookings ?? [];
  const scheduleItems = plan.schedule_items ?? [];

  const hardBookings = bookings
    .filter((bk) => bk.is_hard_booking && bk.status === "ACTIVE")
    .map((bk) => [bk.booking_id, bk.target_kind, bk.target_id, bk.scheduled_day ?? null] as const)
    .sort((a, b) => {
      for (let i = 0; i < 4; i += 1) {
        const cmp = compareStringOrNull(a[i]!, b[i]!);
        if (cmp !== 0) return cmp;
      }
      return 0;
    });

  const hardBookingItems = scheduleItems
    .filter((it) => it.fixity === "HARD_BOOKING" && it.status === "SCHEDULED")
    .map(
      (it) =>
        [it.item_id, it.leg_id, it.day_trip_id, it.day_index, it.booking_id ?? null] as const
    )
    .sort((a, b) => {
      for (let i = 0; i < 5; i += 1) {
        const cmp = compareStringOrNull(a[i]!, b[i]!);
        if (cmp !== 0) return cmp;
      }
      return 0;
    });

  return {
    plan_id: plan.plan_id,
    plan_revision: plan.plan_revision,
    trip_state: plan.trip_state,
    total_days: plan.total_days,
    legs: plan.legs.map((leg) => ({
      leg_id: leg.leg_id,
      city_code: normCode(leg.city_code),
      country_code: normCode(leg.country_code),
      start_day: leg.start_day,
      end_day: leg.end_day,
      nights: leg.nights,
      started: Boolean(leg.started),
      estimated_minor: minorToCanonicalStr(leg.estimated_minor, `legs[${leg.leg_id}].estimated_minor`),
    })),
    transits: plan.inter_leg_transits.map((t) => ({
      transit_id: t.transit_id,
      from_leg_id: t.from_leg_id,
      to_leg_id: t.to_leg_id,
      status: t.status,
      overnight_kind: t.overnight_kind,
      overnight_nights: t.overnight_nights,
      departure_day: t.departure_day ?? null,
      started: Boolean(t.started),
      estimated_minor: minorToCanonicalStr(
        t.estimated_minor,
        `transits[${t.transit_id}].estimated_minor`
      ),
    })),
    boundary_transits: (plan.boundary_transits ?? []).map((bt) => ({
      boundary_transit_id: bt.boundary_transit_id,
      boundary_kind: bt.boundary_kind,
      leg_id: bt.leg_id,
      departure_day: bt.departure_day ?? null,
    })),
    day_trips: (plan.day_trips ?? []).map((dt) => ({
      day_trip_id: dt.day_trip_id,
      base_leg_id: dt.base_leg_id,
      scheduled_day: dt.scheduled_day ?? null,
    })),
    hard_bookings: hardBookings,
    hard_booking_items: hardBookingItems,
  };
}

function isLegStartedOrInFlight(plan: TripPlanDto, legIndex: number): boolean {
  if (Boolean(plan.legs[legIndex]?.started)) return true;
  return legIndex > 0 && Boolean(plan.inter_leg_transits[legIndex - 1]?.started);
}

function computeAdjacentLegMergePlan(orderedLegs: readonly TripLegDto[]): {
  readonly merged: readonly TripLegDto[];
  readonly mergePairs: readonly (readonly [string, string])[];
  readonly mergedFromTo: ReadonlyMap<string, string>;
} {
  const merged: TripLegDto[] = [];
  const mergePairs: [string, string][] = [];
  const mergedFromTo = new Map<string, string>();
  for (const leg of orderedLegs) {
    const prev = merged[merged.length - 1];
    if (prev && normCode(prev.city_code) === normCode(leg.city_code)) {
      const combinedEst =
        prev.estimated_minor !== undefined &&
        prev.estimated_minor !== null &&
        leg.estimated_minor !== undefined &&
        leg.estimated_minor !== null
          ? (
              parseExactMinorUnits(prev.estimated_minor) +
              parseExactMinorUnits(leg.estimated_minor)
            ).toString()
          : null;
      merged[merged.length - 1] = {
        ...prev,
        end_day: Math.max(prev.end_day, leg.end_day),
        nights: prev.nights + leg.nights,
        started: Boolean(prev.started) || Boolean(leg.started),
        estimated_minor: combinedEst,
      };
      mergePairs.push([prev.leg_id, leg.leg_id]);
      mergedFromTo.set(leg.leg_id, prev.leg_id);
    } else {
      merged.push(leg);
    }
  }
  return { merged, mergePairs, mergedFromTo };
}

function applyRedistributedNights(
  plan: TripPlanDto,
  legs: readonly TripLegDto[],
  durationStrategy: DurationStrategy,
  redistributed: readonly (readonly [string, number])[]
): { readonly legs: readonly TripLegDto[]; readonly errors: readonly string[] } {
  const errors: string[] = [];
  if (redistributed.length === 0) return { legs, errors };
  if (durationStrategy !== "REDISTRIBUTE_FUTURE_DAYS") {
    errors.push("INVALID_DURATION_REDISTRIBUTION");
    return { legs, errors };
  }
  const indexById = new Map(plan.legs.map((l, idx) => [l.leg_id, idx]));
  const seen = new Set<string>();
  const updates = new Map<string, number>();
  for (const [targetLegId, newNights] of redistributed) {
    if (seen.has(targetLegId)) {
      errors.push("INVALID_DURATION_REDISTRIBUTION");
      continue;
    }
    seen.add(targetLegId);
    const idx = indexById.get(targetLegId);
    if (idx === undefined) {
      errors.push("UNKNOWN_REDISTRIBUTION_LEG");
      continue;
    }
    if (newNights < 0) {
      errors.push("NEGATIVE_LEG_NIGHTS");
      continue;
    }
    if (plan.trip_state === "ACTIVE" && isLegStartedOrInFlight(plan, idx)) {
      errors.push("ACTIVE_PAST_OR_STARTED_LEG_LOCKED");
      continue;
    }
    updates.set(targetLegId, newNights);
  }
  if (errors.length > 0) return { legs, errors };
  return {
    legs: legs.map((leg) =>
      updates.has(leg.leg_id) ? { ...leg, nights: updates.get(leg.leg_id)! } : leg
    ),
    errors,
  };
}

function computeReusableBrokenPlanTransits(
  oldLegs: readonly TripLegDto[],
  oldTransits: readonly InterLegTransitDto[],
  newLegs: readonly TripLegDto[],
  brokenIds: ReadonlySet<string>
): string[] {
  const oldLegById = new Map(oldLegs.map((l) => [l.leg_id, l]));
  const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;
  const oldPairs = new Set(oldTransits.map((t) => pairKey(t.from_leg_id, t.to_leg_id)));
  const newCreatedPairs: [TripLegDto, TripLegDto][] = [];
  for (let i = 0; i < newLegs.length - 1; i += 1) {
    const f = newLegs[i]!;
    const t = newLegs[i + 1]!;
    if (!oldPairs.has(pairKey(f.leg_id, t.leg_id))) {
      newCreatedPairs.push([f, t]);
    }
  }
  const reusable: string[] = [];
  for (const tr of oldTransits) {
    if (!brokenIds.has(tr.transit_id) || !transitHasUserData(tr)) continue;
    const oldFrom = oldLegById.get(tr.from_leg_id);
    const oldTo = oldLegById.get(tr.to_leg_id);
    if (!oldFrom || !oldTo) continue;
    const ok = newCreatedPairs.some(([nf, nt]) => {
      const fCity = normCode(nf.city_code);
      const tCity = normCode(nt.city_code);
      return (
        normCode(oldFrom.city_code) === fCity &&
        normCode(oldTo.city_code) === tCity &&
        optionsSegmentsCompatible(tr.options, fCity, tCity)
      );
    });
    if (ok) reusable.push(tr.transit_id);
  }
  return sortedUnique(reusable);
}

function tryRecalculateLegTimeline(
  legs: readonly TripLegDto[],
  totalDays: number,
  transits: readonly InterLegTransitDto[],
  startCursor = 1
): { readonly legs: readonly TripLegDto[] | null; readonly error: string | null } {
  const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;
  const overnightByPair = new Map(
    transits.map((t) => [pairKey(t.from_leg_id, t.to_leg_id), t.overnight_nights])
  );
  const recalculated: TripLegDto[] = [];
  let cursor = Math.max(1, startCursor);
  for (let i = 0; i < legs.length; i += 1) {
    const leg = legs[i]!;
    if (leg.nights < 0) return { legs: null, error: "NEGATIVE_LEG_NIGHTS" };
    if (Boolean(leg.started)) {
      if (leg.start_day < cursor) return { legs: null, error: "NON_MONOTONIC_LEG_TIMELINE" };
      if (leg.end_day - leg.start_day < leg.nights || leg.end_day > totalDays) {
        return { legs: null, error: "INSUFFICIENT_TRIP_DURATION" };
      }
      recalculated.push(leg);
      cursor = leg.end_day;
    } else {
      const startDay = cursor;
      const endDay = startDay + leg.nights;
      if (startDay > totalDays || endDay > totalDays) {
        return { legs: null, error: "INSUFFICIENT_TRIP_DURATION" };
      }
      recalculated.push({ ...leg, start_day: startDay, end_day: endDay });
      cursor = endDay;
    }
    if (i < legs.length - 1) {
      const overnight = overnightByPair.get(pairKey(leg.leg_id, legs[i + 1]!.leg_id)) ?? 0;
      if (overnight < 0) return { legs: null, error: "NEGATIVE_TRANSIT_NIGHTS" };
      cursor += overnight;
      if (cursor > totalDays) return { legs: null, error: "INSUFFICIENT_TRIP_DURATION" };
    }
  }
  return { legs: recalculated, error: null };
}

function computePreservedTransitDepartureDay(
  tr: InterLegTransitDto,
  oldFrom: TripLegDto | undefined,
  fromLeg: TripLegDto,
  toLeg: TripLegDto
): number | null {
  const depDay = tr.departure_day ?? null;
  if (Boolean(tr.started) || depDay === null) return depDay;
  const maxValidDep = Math.min(fromLeg.end_day, toLeg.start_day - tr.overnight_nights);
  if (
    oldFrom &&
    fromLeg.start_day === oldFrom.start_day &&
    fromLeg.end_day === oldFrom.end_day &&
    fromLeg.start_day <= depDay &&
    depDay <= maxValidDep
  ) {
    return depDay;
  }
  if (
    oldFrom &&
    fromLeg.start_day === oldFrom.start_day &&
    depDay < oldFrom.end_day &&
    fromLeg.start_day <= depDay &&
    depDay <= maxValidDep
  ) {
    return depDay;
  }
  let candidate: number;
  if (oldFrom && depDay === oldFrom.end_day) {
    candidate = maxValidDep;
  } else if (oldFrom) {
    candidate = depDay + (fromLeg.start_day - oldFrom.start_day);
  } else {
    candidate = maxValidDep;
  }
  return Math.max(fromLeg.start_day, Math.min(candidate, maxValidDep));
}

function computeReachableLegDeltas(
  plan: TripPlanDto,
  proposedLegs: readonly TripLegDto[],
  baseLegs: readonly TripLegDto[],
  baseTransits: readonly InterLegTransitDto[],
  newlyCreated: ReadonlySet<number>,
  proposedTotalDays: number,
  reusableBrokenIds: readonly string[]
): readonly (readonly number[])[] {
  const nLegs = proposedLegs.length;
  if (nLegs === 0) return [];
  const reusableSet = new Set(reusableBrokenIds);
  const oldLegById = new Map(plan.legs.map((l) => [l.leg_id, l]));
  const cityKey = (a: string, b: string): string => `${a}\u0000${b}`;

  const slotsByCityPair = new Map<string, number[]>();
  for (const idx of Array.from(newlyCreated).sort((a, b) => a - b)) {
    const key = cityKey(
      normCode(proposedLegs[idx]!.city_code),
      normCode(proposedLegs[idx + 1]!.city_code)
    );
    const list = slotsByCityPair.get(key) ?? [];
    list.push(idx);
    slotsByCityPair.set(key, list);
  }

  const weightsByCityPair = new Map<string, number[]>();
  for (const tr of plan.inter_leg_transits) {
    if (!reusableSet.has(tr.transit_id)) continue;
    const oldFrom = oldLegById.get(tr.from_leg_id);
    const oldTo = oldLegById.get(tr.to_leg_id);
    if (!oldFrom || !oldTo) continue;
    const key = cityKey(normCode(oldFrom.city_code), normCode(oldTo.city_code));
    if (slotsByCityPair.has(key)) {
      const list = weightsByCityPair.get(key) ?? [];
      list.push(tr.overnight_nights);
      weightsByCityPair.set(key, list);
    }
  }

  const overnightBuckets: [number[], number[]][] = [];
  for (const [key, weights] of weightsByCityPair.entries()) {
    if (weights.some((w) => w > 0)) {
      overnightBuckets.push([slotsByCityPair.get(key)!, weights]);
    }
  }
  if (overnightBuckets.length === 0) {
    return Array.from({ length: nLegs }, () => [0]);
  }

  const baseSlack = Math.max(0, proposedTotalDays - baseLegs[baseLegs.length - 1]!.end_day);
  const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;
  const overnightByPair = new Map(
    baseTransits.map((t) => [pairKey(t.from_leg_id, t.to_leg_id), t.overnight_nights])
  );

  const reachable: number[][] = [];
  for (let k = 0; k < nLegs; k += 1) {
    if (Boolean(proposedLegs[k]!.started)) {
      reachable.push([0]);
      continue;
    }
    let anchor = -1;
    for (let i = 0; i < k; i += 1) {
      if (Boolean(proposedLegs[i]!.started)) anchor = i;
    }
    let nxtStarted: number | null = null;
    for (let i = k + 1; i < nLegs; i += 1) {
      if (Boolean(proposedLegs[i]!.started)) {
        nxtStarted = i;
        break;
      }
    }
    let cap: number;
    if (nxtStarted !== null) {
      const prevOvernight =
        overnightByPair.get(
          pairKey(proposedLegs[nxtStarted - 1]!.leg_id, proposedLegs[nxtStarted]!.leg_id)
        ) ?? 0;
      const baseArrival = baseLegs[nxtStarted - 1]!.end_day + prevOvernight;
      cap = Math.max(0, Math.min(baseSlack, proposedLegs[nxtStarted]!.start_day - baseArrival));
    } else {
      cap = baseSlack;
    }
    if (cap === 0) {
      reachable.push([0]);
      continue;
    }

    const capMask = (1n << BigInt(cap + 1)) - 1n;
    let combinedMask = 1n;
    for (const [bucketSlots, bucketWeights] of overnightBuckets) {
      let cInSpan = 0;
      let cBeforeAnchor = 0;
      for (const s of bucketSlots) {
        if (s >= anchor && s < k) cInSpan += 1;
        if (s < anchor) cBeforeAnchor += 1;
      }
      if (cInSpan === 0) continue;
      const maxPick = Math.min(bucketWeights.length, cBeforeAnchor + cInSpan);
      const dp: bigint[] = Array.from({ length: maxPick + 1 }, () => 0n);
      dp[0] = 1n;
      for (const w of bucketWeights) {
        for (let u = maxPick; u >= 1; u -= 1) {
          if (dp[u - 1]! === 0n) continue;
          if (u <= cBeforeAnchor) {
            if (w === 0) dp[u] = dp[u]! | dp[u - 1]!;
          } else {
            dp[u] = dp[u]! | ((dp[u - 1]! << BigInt(w)) & capMask);
          }
        }
      }
      let bucketMask = 0n;
      for (const m of dp) bucketMask |= m;
      let nextCombined = 0n;
      let temp = bucketMask;
      let shift = 0n;
      while (temp > 0n) {
        if ((temp & 1n) !== 0n) {
          nextCombined |= (combinedMask << shift) & capMask;
        }
        temp >>= 1n;
        shift += 1n;
      }
      combinedMask = nextCombined;
    }

    const deltas: number[] = [];
    let shift = 0;
    let temp = combinedMask;
    while (temp > 0n) {
      if ((temp & 1n) !== 0n) deltas.push(shift);
      temp >>= 1n;
      shift += 1;
    }
    reachable.push(deltas);
  }
  return reachable;
}

interface TimelineProjection {
  readonly durationError: string | null;
  readonly shiftedLegIds: Set<string>;
  readonly shiftedTransitIds: Set<string>;
  readonly shiftedBoundaryIds: Set<string>;
  readonly shiftedDayTripIds: Set<string>;
  readonly outOfWindowHardItemIds: Set<string>;
  readonly projectedLegRangesById: Map<string, Set<string>>;
}

function projectProposedTimelineImpact(
  plan: TripPlanDto,
  proposedLegs: readonly TripLegDto[],
  proposedTotalDays: number,
  reusableBrokenIds: readonly string[],
  mergedFromTo: ReadonlyMap<string, string>,
  removedLegIds: ReadonlySet<string>
): TimelineProjection {
  const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;
  const oldByPair = new Map(
    plan.inter_leg_transits.map((t) => [pairKey(t.from_leg_id, t.to_leg_id), t])
  );
  const usedIds = new Set(plan.inter_leg_transits.map((t) => t.transit_id));
  const baseTransits: InterLegTransitDto[] = [];
  const newlyCreated = new Set<number>();

  for (let i = 0; i < proposedLegs.length - 1; i += 1) {
    const f = proposedLegs[i]!.leg_id;
    const t = proposedLegs[i + 1]!.leg_id;
    const existing = oldByPair.get(pairKey(f, t));
    if (existing) {
      baseTransits.push(existing);
    } else {
      newlyCreated.add(i);
      let cid = `tr-${f}-to-${t}`;
      let suffix = 1;
      while (usedIds.has(cid)) {
        suffix += 1;
        cid = `tr-${f}-to-${t}-${suffix}`;
      }
      usedIds.add(cid);
      baseTransits.push({
        transit_id: cid,
        from_leg_id: f,
        to_leg_id: t,
        status: "UNSPECIFIED",
        overnight_kind: "NONE",
        overnight_nights: 0,
      });
    }
  }

  const startCursor =
    proposedLegs.length > 0 && proposedLegs[0]!.leg_id === plan.legs[0]?.leg_id
      ? plan.legs[0]!.start_day
      : 1;
  const { legs: baseLegs, error: baseErr } = tryRecalculateLegTimeline(
    proposedLegs,
    proposedTotalDays,
    baseTransits,
    startCursor
  );
  if (baseErr !== null || baseLegs === null) {
    return {
      durationError: baseErr ?? "INSUFFICIENT_TRIP_DURATION",
      shiftedLegIds: new Set(),
      shiftedTransitIds: new Set(),
      shiftedBoundaryIds: new Set(),
      shiftedDayTripIds: new Set(),
      outOfWindowHardItemIds: new Set(),
      projectedLegRangesById: new Map(),
    };
  }

  const oldById = new Map(plan.legs.map((l) => [l.leg_id, l]));
  const newById = new Map(baseLegs.map((l) => [l.leg_id, l]));
  const shiftedTransits = new Set<string>();

  for (let i = 0; i < baseTransits.length; i += 1) {
    const tr = baseTransits[i]!;
    if (Boolean(tr.started) || newlyCreated.has(i)) continue;
    const candidate = computePreservedTransitDepartureDay(
      tr,
      oldById.get(tr.from_leg_id),
      baseLegs[i]!,
      baseLegs[i + 1]!
    );
    if (candidate !== (tr.departure_day ?? null)) {
      shiftedTransits.add(tr.transit_id);
    }
  }

  const shiftedLegs = new Set<string>();
  for (const leg of baseLegs) {
    const oldLeg = oldById.get(leg.leg_id);
    if (
      oldLeg &&
      (leg.start_day !== oldLeg.start_day ||
        leg.end_day !== oldLeg.end_day ||
        leg.nights !== oldLeg.nights)
    ) {
      shiftedLegs.add(leg.leg_id);
    }
  }

  const shiftedBounds = new Set<string>();
  for (const bt of plan.boundary_transits ?? []) {
    const oldLeg = oldById.get(bt.leg_id);
    const newLeg = newById.get(bt.leg_id);
    if (!oldLeg || !newLeg) continue;
    if (
      (bt.boundary_kind === "START" && newLeg.start_day !== oldLeg.start_day) ||
      (bt.boundary_kind === "END" && newLeg.end_day !== oldLeg.end_day)
    ) {
      shiftedBounds.add(bt.boundary_transit_id);
    }
  }

  const shiftedDts = new Set<string>();
  for (const dt of plan.day_trips ?? []) {
    const effBase = mergedFromTo.get(dt.base_leg_id) ?? dt.base_leg_id;
    const newBase = newById.get(effBase);
    if (!newBase) continue;
    if (dt.scheduled_day !== undefined && dt.scheduled_day !== null && shiftedLegs.has(effBase)) {
      shiftedDts.add(dt.day_trip_id);
      continue;
    }
    for (const bk of plan.bookings ?? []) {
      if (
        bk.status === "ACTIVE" &&
        bk.target_kind === "DAY_TRIP" &&
        bk.target_id === dt.day_trip_id &&
        bk.scheduled_day !== undefined &&
        bk.scheduled_day !== null &&
        !(newBase.start_day <= bk.scheduled_day && bk.scheduled_day <= newBase.end_day)
      ) {
        shiftedDts.add(dt.day_trip_id);
      }
    }
  }

  const orphanedDtIds = new Set(
    (plan.day_trips ?? []).filter((dt) => removedLegIds.has(dt.base_leg_id)).map((dt) => dt.day_trip_id)
  );
  const hardItems = new Set<string>();
  for (const it of plan.schedule_items ?? []) {
    if (it.fixity !== "HARD_BOOKING" || it.status !== "SCHEDULED") continue;
    if (
      (it.leg_id !== null && removedLegIds.has(it.leg_id)) ||
      (it.day_trip_id !== null && orphanedDtIds.has(it.day_trip_id))
    ) {
      hardItems.add(it.item_id);
      continue;
    }
    if (it.leg_id === null || it.day_index === null) continue;
    const effLeg = mergedFromTo.get(it.leg_id) ?? it.leg_id;
    const targetLeg = newById.get(effLeg);
    if (!targetLeg || !(targetLeg.start_day <= it.day_index && it.day_index <= targetLeg.end_day)) {
      hardItems.add(it.item_id);
    }
  }

  const projectedRanges = new Map<string, Set<string>>();
  for (const leg of baseLegs) {
    projectedRanges.set(leg.leg_id, new Set([`${leg.start_day}:${leg.end_day}`]));
  }

  const reachableDeltas = computeReachableLegDeltas(
    plan,
    proposedLegs,
    baseLegs,
    baseTransits,
    newlyCreated,
    proposedTotalDays,
    reusableBrokenIds
  );

  for (let k = 0; k < baseLegs.length; k += 1) {
    const baseLeg = baseLegs[k]!;
    for (const delta of reachableDeltas[k] ?? []) {
      if (delta === 0) continue;
      const candLeg: TripLegDto = Boolean(baseLeg.started)
        ? baseLeg
        : { ...baseLeg, start_day: baseLeg.start_day + delta, end_day: baseLeg.end_day + delta };
      const rset = projectedRanges.get(candLeg.leg_id) ?? new Set<string>();
      rset.add(`${candLeg.start_day}:${candLeg.end_day}`);
      projectedRanges.set(candLeg.leg_id, rset);

      const oldLeg = oldById.get(candLeg.leg_id);
      const legChanged =
        oldLeg !== undefined &&
        (candLeg.start_day !== oldLeg.start_day ||
          candLeg.end_day !== oldLeg.end_day ||
          candLeg.nights !== oldLeg.nights);
      if (legChanged) shiftedLegs.add(candLeg.leg_id);

      for (const bt of plan.boundary_transits ?? []) {
        if (bt.leg_id !== candLeg.leg_id || !oldLeg) continue;
        if (
          (bt.boundary_kind === "START" && candLeg.start_day !== oldLeg.start_day) ||
          (bt.boundary_kind === "END" && candLeg.end_day !== oldLeg.end_day)
        ) {
          shiftedBounds.add(bt.boundary_transit_id);
        }
      }

      for (const dt of plan.day_trips ?? []) {
        const effBase = mergedFromTo.get(dt.base_leg_id) ?? dt.base_leg_id;
        if (effBase !== candLeg.leg_id) continue;
        if (dt.scheduled_day !== undefined && dt.scheduled_day !== null && legChanged) {
          shiftedDts.add(dt.day_trip_id);
          continue;
        }
        for (const bk of plan.bookings ?? []) {
          if (
            bk.status === "ACTIVE" &&
            bk.target_kind === "DAY_TRIP" &&
            bk.target_id === dt.day_trip_id &&
            bk.scheduled_day !== undefined &&
            bk.scheduled_day !== null &&
            !(candLeg.start_day <= bk.scheduled_day && bk.scheduled_day <= candLeg.end_day)
          ) {
            shiftedDts.add(dt.day_trip_id);
          }
        }
      }

      for (const it of plan.schedule_items ?? []) {
        if (
          it.fixity !== "HARD_BOOKING" ||
          it.status !== "SCHEDULED" ||
          it.leg_id === null ||
          it.day_index === null
        ) {
          continue;
        }
        const effLeg = mergedFromTo.get(it.leg_id) ?? it.leg_id;
        if (
          effLeg === candLeg.leg_id &&
          !(candLeg.start_day <= it.day_index && it.day_index <= candLeg.end_day)
        ) {
          hardItems.add(it.item_id);
        }
      }
    }
  }

  for (let i = 0; i < baseTransits.length; i += 1) {
    const tr = baseTransits[i]!;
    if (newlyCreated.has(i) || Boolean(tr.started) || tr.departure_day === undefined || tr.departure_day === null) {
      continue;
    }
    const baseFrom = baseLegs[i]!;
    const baseTo = baseLegs[i + 1]!;
    for (const delta of reachableDeltas[i] ?? []) {
      if (delta === 0) continue;
      const candFrom = Boolean(baseFrom.started)
        ? baseFrom
        : { ...baseFrom, start_day: baseFrom.start_day + delta, end_day: baseFrom.end_day + delta };
      const candTo = Boolean(baseTo.started)
        ? baseTo
        : { ...baseTo, start_day: baseTo.start_day + delta, end_day: baseTo.end_day + delta };
      const newDep = computePreservedTransitDepartureDay(
        tr,
        oldById.get(tr.from_leg_id),
        candFrom,
        candTo
      );
      if (newDep !== tr.departure_day) shiftedTransits.add(tr.transit_id);
    }
  }

  return {
    durationError: null,
    shiftedLegIds: shiftedLegs,
    shiftedTransitIds: shiftedTransits,
    shiftedBoundaryIds: shiftedBounds,
    shiftedDayTripIds: shiftedDts,
    outOfWindowHardItemIds: hardItems,
    projectedLegRangesById: projectedRanges,
  };
}

function bookingsForTargets(
  plan: TripPlanDto,
  targets: {
    readonly legIds?: ReadonlySet<string>;
    readonly transitIds?: ReadonlySet<string>;
    readonly boundaryIds?: ReadonlySet<string>;
    readonly dayTripIds?: ReadonlySet<string>;
  }
): { readonly hard: string[]; readonly soft: string[] } {
  const hard: string[] = [];
  const soft: string[] = [];
  for (const bk of plan.bookings ?? []) {
    if (bk.status !== "ACTIVE") continue;
    const hit =
      (bk.target_kind === "LEG" && targets.legIds?.has(bk.target_id)) ||
      (bk.target_kind === "TRANSIT" && targets.transitIds?.has(bk.target_id)) ||
      (bk.target_kind === "BOUNDARY_TRANSIT" && targets.boundaryIds?.has(bk.target_id)) ||
      (bk.target_kind === "DAY_TRIP" && targets.dayTripIds?.has(bk.target_id));
    if (hit) {
      if (bk.is_hard_booking) hard.push(bk.booking_id);
      else soft.push(bk.booking_id);
    }
  }
  return { hard: sortedUnique(hard), soft: sortedUnique(soft) };
}

function uncoveredHardBookingItemIds(
  plan: TripPlanDto,
  candidateItemIds: ReadonlySet<string>,
  affectedHardIds: readonly string[]
): string[] {
  const covered = new Set(affectedHardIds);
  const uncovered: string[] = [];
  for (const it of plan.schedule_items ?? []) {
    if (!candidateItemIds.has(it.item_id)) continue;
    if (it.booking_id !== undefined && it.booking_id !== null && covered.has(it.booking_id)) {
      continue;
    }
    uncovered.push(it.item_id);
  }
  return sortedUnique(uncovered);
}

function intervalsOverlap(aStart: number, aEnd: number, bStart: number, bEnd: number): boolean {
  return aStart < bEnd && bStart < aEnd;
}

function participantsOverlap(
  a: readonly string[] | undefined,
  b: readonly string[] | undefined
): boolean {
  const setA = new Set(a ?? ["owner"]);
  for (const p of b ?? ["owner"]) {
    if (setA.has(p)) return true;
  }
  return false;
}

export function previewStructureChangeTs(
  plan: TripPlanDto,
  command: StructureCommandDto,
  options: {
    readonly now_utc: string;
    readonly rule_set_version?: string;
    readonly token_ttl_seconds?: number;
  }
): StructureImpactPreviewDto {
  if (command.type === "DemoteTripLegToDayTrip") {
    throw new RouteDomainErrorTs(
      "TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED",
      "Demoting TripLeg to DayTrip is excluded from the R1 baseline."
    );
  }

  const ruleSetVersion = options.rule_set_version ?? ROUTE_RULE_SET_VERSION;
  const ttlSeconds = options.token_ttl_seconds ?? 900;
  const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;

  const blocking: string[] = [];
  let affectedHard: string[] = [];
  let affectedSoft: string[] = [];
  let affectedHardItems: string[] = [];
  const brokenTransitsWithData: string[] = [];
  let orphanedDayTrips: string[] = [];
  const unscheduledItems: string[] = [];
  const preservedHardSlots: string[] = [];
  const redConflicts: string[] = [];
  const adjacentMergePairs: [string, string][] = [];
  const boundariesChanged: BoundaryKind[] = [];
  let resultingLegs: readonly TripLegDto[] = plan.legs;
  let resultingTotalDays = plan.total_days;
  let budgetRevisionNeeded = false;

  if (plan.trip_state !== "PLANNING" && plan.trip_state !== "ACTIVE") {
    blocking.push(`IMMUTABLE_TRIP_STATE:${plan.trip_state}`);
  }

  if (command.type === "InsertTripLeg") {
    budgetRevisionNeeded = true;
    const strategy = command.duration_strategy ?? "EXTEND_TRIP";
    const addedDays = command.added_days ?? 0;
    const redistributed = command.redistributed_leg_nights ?? [];

    if (command.insert_index < 0 || command.insert_index > plan.legs.length) {
      blocking.push("INVALID_INSERT_INDEX");
    }
    if (plan.legs.some((l) => l.leg_id === command.new_leg.leg_id)) {
      blocking.push("DUPLICATE_LEG_ID");
    }
    if (command.new_leg.nights < 0) blocking.push("NEGATIVE_LEG_NIGHTS");
    if (addedDays < 0) blocking.push("NEGATIVE_ADDED_DAYS");

    if (
      plan.trip_state === "ACTIVE" &&
      command.insert_index >= 0 &&
      command.insert_index <= plan.legs.length
    ) {
      for (let i = command.insert_index; i < plan.legs.length; i += 1) {
        if (isLegStartedOrInFlight(plan, i)) {
          blocking.push("ACTIVE_PAST_OR_STARTED_LEG_LOCKED");
          break;
        }
      }
    }

    const added = strategy === "EXTEND_TRIP" ? addedDays : 0;
    resultingTotalDays = plan.total_days + Math.max(0, added);
    if (plan.legs.length + 1 > MAX_TRIP_LEGS) blocking.push("EXCEEDS_MAX_LEGS");
    if (resultingTotalDays > MAX_TRIP_DAYS) blocking.push("EXCEEDS_MAX_DAYS");

    if (command.insert_index >= 0 && command.insert_index <= plan.legs.length) {
      const rawLegs = [
        ...plan.legs.slice(0, command.insert_index),
        command.new_leg,
        ...plan.legs.slice(command.insert_index),
      ];
      const redist = applyRedistributedNights(plan, rawLegs, strategy, redistributed);
      resultingLegs = redist.legs;
      blocking.push(...redist.errors);

      if (
        command.insert_index > 0 &&
        normCode(plan.legs[command.insert_index - 1]!.city_code) === normCode(command.new_leg.city_code)
      ) {
        blocking.push("ADJACENT_DUPLICATE_CITY");
      }
      if (
        command.insert_index < plan.legs.length &&
        normCode(plan.legs[command.insert_index]!.city_code) === normCode(command.new_leg.city_code)
      ) {
        blocking.push("ADJACENT_DUPLICATE_CITY");
      }

      const newPairs = new Set<string>();
      for (let i = 0; i < resultingLegs.length - 1; i += 1) {
        newPairs.add(pairKey(resultingLegs[i]!.leg_id, resultingLegs[i + 1]!.leg_id));
      }
      const brokenTIds = new Set<string>();
      for (const tr of plan.inter_leg_transits) {
        if (!newPairs.has(pairKey(tr.from_leg_id, tr.to_leg_id))) {
          brokenTIds.add(tr.transit_id);
          if (transitHasUserData(tr)) brokenTransitsWithData.push(tr.transit_id);
        }
      }

      const replacedBtIds = new Set<string>();
      if (command.insert_index === 0 && plan.start_boundary) {
        boundariesChanged.push("START");
        for (const bt of plan.boundary_transits ?? []) {
          if (bt.boundary_kind === "START") replacedBtIds.add(bt.boundary_transit_id);
        }
      }
      if (command.insert_index === plan.legs.length && plan.end_boundary) {
        boundariesChanged.push("END");
        for (const bt of plan.boundary_transits ?? []) {
          if (bt.boundary_kind === "END") replacedBtIds.add(bt.boundary_transit_id);
        }
      }

      const reusableProj = computeReusableBrokenPlanTransits(
        plan.legs,
        plan.inter_leg_transits,
        resultingLegs,
        new Set(brokenTransitsWithData)
      );
      const proj = projectProposedTimelineImpact(
        plan,
        resultingLegs,
        resultingTotalDays,
        reusableProj,
        new Map(),
        new Set()
      );
      if (proj.durationError !== null) blocking.push(proj.durationError);
      const bkHits = bookingsForTargets(plan, {
        legIds: proj.shiftedLegIds,
        transitIds: new Set([...brokenTIds, ...proj.shiftedTransitIds]),
        boundaryIds: new Set([...replacedBtIds, ...proj.shiftedBoundaryIds]),
        dayTripIds: proj.shiftedDayTripIds,
      });
      affectedHard = bkHits.hard;
      affectedSoft = bkHits.soft;
      affectedHardItems = uncoveredHardBookingItemIds(
        plan,
        proj.outOfWindowHardItemIds,
        affectedHard
      );
    }
  } else if (command.type === "RemoveTripLeg") {
    budgetRevisionNeeded = true;
    const remIdx = plan.legs.findIndex((l) => l.leg_id === command.leg_id);
    if (remIdx === -1) {
      blocking.push("UNKNOWN_LEG_ID");
    } else if (plan.legs.length <= 1) {
      blocking.push("LAST_LEG_CANNOT_BE_REMOVED");
    } else {
      if (plan.trip_state === "ACTIVE" && isLegStartedOrInFlight(plan, remIdx)) {
        blocking.push("ACTIVE_PAST_OR_STARTED_LEG_LOCKED");
      }
      const remaining = [...plan.legs.slice(0, remIdx), ...plan.legs.slice(remIdx + 1)];
      const mergePlan = computeAdjacentLegMergePlan(remaining);
      adjacentMergePairs.push(...mergePlan.mergePairs.map(([a, b]): [string, string] => [a, b]));
      resultingLegs = mergePlan.merged;

      const newPairs = new Set<string>();
      for (let i = 0; i < resultingLegs.length - 1; i += 1) {
        newPairs.add(pairKey(resultingLegs[i]!.leg_id, resultingLegs[i + 1]!.leg_id));
      }
      const brokenTIds = new Set<string>();
      for (const tr of plan.inter_leg_transits) {
        if (!newPairs.has(pairKey(tr.from_leg_id, tr.to_leg_id))) {
          brokenTIds.add(tr.transit_id);
          if (transitHasUserData(tr)) brokenTransitsWithData.push(tr.transit_id);
        }
      }

      const replacedBtIds = new Set<string>();
      if (
        resultingLegs.length > 0 &&
        resultingLegs[0]!.leg_id !== plan.legs[0]!.leg_id &&
        plan.start_boundary
      ) {
        boundariesChanged.push("START");
        for (const bt of plan.boundary_transits ?? []) {
          if (bt.boundary_kind === "START") replacedBtIds.add(bt.boundary_transit_id);
        }
      }
      if (
        resultingLegs.length > 0 &&
        resultingLegs[resultingLegs.length - 1]!.leg_id !== plan.legs[plan.legs.length - 1]!.leg_id &&
        plan.end_boundary
      ) {
        boundariesChanged.push("END");
        for (const bt of plan.boundary_transits ?? []) {
          if (bt.boundary_kind === "END") replacedBtIds.add(bt.boundary_transit_id);
        }
      }

      orphanedDayTrips = sortedUnique(
        (plan.day_trips ?? []).filter((dt) => dt.base_leg_id === command.leg_id).map((dt) => dt.day_trip_id)
      );
      const orphanedDtSet = new Set(orphanedDayTrips);
      for (const it of plan.schedule_items ?? []) {
        if (
          (it.leg_id === command.leg_id ||
            (it.day_trip_id !== null && orphanedDtSet.has(it.day_trip_id))) &&
          it.fixity !== "HARD_BOOKING"
        ) {
          unscheduledItems.push(it.item_id);
        }
      }

      const reusableProj = computeReusableBrokenPlanTransits(
        plan.legs,
        plan.inter_leg_transits,
        resultingLegs,
        new Set(brokenTransitsWithData)
      );
      const proj = projectProposedTimelineImpact(
        plan,
        resultingLegs,
        resultingTotalDays,
        reusableProj,
        mergePlan.mergedFromTo,
        new Set([command.leg_id])
      );
      if (proj.durationError !== null) blocking.push(proj.durationError);
      const affectedLegIds = new Set([
        command.leg_id,
        ...mergePlan.mergedFromTo.keys(),
        ...proj.shiftedLegIds,
      ]);
      const bkHits = bookingsForTargets(plan, {
        legIds: affectedLegIds,
        transitIds: new Set([...brokenTIds, ...proj.shiftedTransitIds]),
        boundaryIds: new Set([...replacedBtIds, ...proj.shiftedBoundaryIds]),
        dayTripIds: new Set([...orphanedDayTrips, ...proj.shiftedDayTripIds]),
      });
      affectedHard = bkHits.hard;
      affectedSoft = bkHits.soft;
      affectedHardItems = uncoveredHardBookingItemIds(
        plan,
        proj.outOfWindowHardItemIds,
        affectedHard
      );
    }
  } else if (command.type === "MoveTripLeg") {
    budgetRevisionNeeded = true;
    const byId = new Map(plan.legs.map((l) => [l.leg_id, l]));
    const orderSet = new Set(command.new_leg_order);
    if (
      command.new_leg_order.length !== plan.legs.length ||
      orderSet.size !== byId.size ||
      command.new_leg_order.some((lid) => !byId.has(lid))
    ) {
      blocking.push("INVALID_LEG_ORDER");
    } else {
      if (plan.trip_state === "ACTIVE") {
        for (let pos = 0; pos < plan.legs.length; pos += 1) {
          if (
            isLegStartedOrInFlight(plan, pos) &&
            command.new_leg_order[pos] !== plan.legs[pos]!.leg_id
          ) {
            blocking.push("ACTIVE_PAST_OR_STARTED_LEG_LOCKED");
            break;
          }
        }
      }
      const reordered = command.new_leg_order.map((lid) => byId.get(lid)!);
      const mergePlan = computeAdjacentLegMergePlan(reordered);
      adjacentMergePairs.push(...mergePlan.mergePairs.map(([a, b]): [string, string] => [a, b]));
      resultingLegs = mergePlan.merged;

      const newPairs = new Set<string>();
      for (let i = 0; i < resultingLegs.length - 1; i += 1) {
        newPairs.add(pairKey(resultingLegs[i]!.leg_id, resultingLegs[i + 1]!.leg_id));
      }
      const brokenTIds = new Set<string>();
      for (const tr of plan.inter_leg_transits) {
        if (!newPairs.has(pairKey(tr.from_leg_id, tr.to_leg_id))) {
          brokenTIds.add(tr.transit_id);
          if (transitHasUserData(tr)) brokenTransitsWithData.push(tr.transit_id);
        }
      }
      const movedLegIds = new Set<string>(mergePlan.mergedFromTo.keys());
      for (let idx = 0; idx < plan.legs.length; idx += 1) {
        if (command.new_leg_order[idx] !== plan.legs[idx]!.leg_id) {
          movedLegIds.add(plan.legs[idx]!.leg_id);
        }
      }
      const replacedBtIds = new Set<string>();
      if (resultingLegs[0]!.leg_id !== plan.legs[0]!.leg_id && plan.start_boundary) {
        boundariesChanged.push("START");
        for (const bt of plan.boundary_transits ?? []) {
          if (bt.boundary_kind === "START") replacedBtIds.add(bt.boundary_transit_id);
        }
      }
      if (
        resultingLegs[resultingLegs.length - 1]!.leg_id !== plan.legs[plan.legs.length - 1]!.leg_id &&
        plan.end_boundary
      ) {
        boundariesChanged.push("END");
        for (const bt of plan.boundary_transits ?? []) {
          if (bt.boundary_kind === "END") replacedBtIds.add(bt.boundary_transit_id);
        }
      }

      const reusableProj = computeReusableBrokenPlanTransits(
        plan.legs,
        plan.inter_leg_transits,
        resultingLegs,
        new Set(brokenTransitsWithData)
      );
      const proj = projectProposedTimelineImpact(
        plan,
        resultingLegs,
        resultingTotalDays,
        reusableProj,
        mergePlan.mergedFromTo,
        new Set()
      );
      if (proj.durationError !== null) blocking.push(proj.durationError);
      const bkHits = bookingsForTargets(plan, {
        legIds: new Set([...movedLegIds, ...proj.shiftedLegIds]),
        transitIds: new Set([...brokenTIds, ...proj.shiftedTransitIds]),
        boundaryIds: new Set([...replacedBtIds, ...proj.shiftedBoundaryIds]),
        dayTripIds: proj.shiftedDayTripIds,
      });
      affectedHard = bkHits.hard;
      affectedSoft = bkHits.soft;
      affectedHardItems = uncoveredHardBookingItemIds(
        plan,
        proj.outOfWindowHardItemIds,
        affectedHard
      );
    }
  } else if (command.type === "AddDayTrip") {
    const legIds = new Set(plan.legs.map((l) => l.leg_id));
    if (!legIds.has(command.day_trip.base_leg_id)) blocking.push("UNKNOWN_BASE_LEG");
    if ((plan.day_trips ?? []).some((dt) => dt.day_trip_id === command.day_trip.day_trip_id)) {
      blocking.push("DUPLICATE_DAY_TRIP_ID");
    }
    budgetRevisionNeeded =
      command.day_trip.estimated_minor !== undefined && command.day_trip.estimated_minor !== null;
  } else if (command.type === "ScheduleDayTrip") {
    const dt = (plan.day_trips ?? []).find((d) => d.day_trip_id === command.day_trip_id);
    if (!dt) {
      blocking.push("UNKNOWN_DAY_TRIP");
    } else {
      const baseLeg = plan.legs.find((l) => l.leg_id === dt.base_leg_id)!;
      if (!(baseLeg.start_day <= command.scheduled_day && command.scheduled_day <= baseLeg.end_day)) {
        blocking.push("DAY_TRIP_OUTSIDE_BASE_LEG_DAYS");
      }
      const outgoing = plan.inter_leg_transits.find((t) => t.from_leg_id === baseLeg.leg_id);
      if (
        outgoing &&
        outgoing.departure_day === command.scheduled_day &&
        outgoing.departure_minute_of_day !== undefined &&
        outgoing.departure_minute_of_day !== null &&
        command.return_minute_of_day > outgoing.departure_minute_of_day
      ) {
        blocking.push("DAY_TRIP_CONFLICTS_WITH_DEPARTING_TRANSIT");
      }
    }
  } else if (command.type === "RemoveDayTrip") {
    const dt = (plan.day_trips ?? []).find((d) => d.day_trip_id === command.day_trip_id);
    if (!dt) {
      blocking.push("UNKNOWN_DAY_TRIP");
    } else {
      budgetRevisionNeeded = true;
      const removedDtHardItems = new Set<string>();
      for (const it of plan.schedule_items ?? []) {
        if (it.day_trip_id === command.day_trip_id) {
          if (it.fixity === "HARD_BOOKING" && it.status === "SCHEDULED") {
            removedDtHardItems.add(it.item_id);
          } else if (it.fixity !== "HARD_BOOKING") {
            unscheduledItems.push(it.item_id);
          }
        }
      }
      const bkHits = bookingsForTargets(plan, { dayTripIds: new Set([command.day_trip_id]) });
      affectedHard = bkHits.hard;
      affectedSoft = bkHits.soft;
      affectedHardItems = uncoveredHardBookingItemIds(plan, removedDtHardItems, affectedHard);
    }
  } else if (command.type === "PromoteDayTripToTripLeg") {
    budgetRevisionNeeded = true;
    const dt = (plan.day_trips ?? []).find((d) => d.day_trip_id === command.day_trip_id);
    if (!dt) {
      blocking.push("UNKNOWN_DAY_TRIP");
    } else {
      const splitBaseLeg = command.split_base_leg ?? true;
      const strategy = command.duration_strategy ?? "EXTEND_TRIP";
      const addedDays = command.added_days ?? 0;
      const redistributed = command.redistributed_leg_nights ?? [];
      const baseIdx = plan.legs.findIndex((l) => l.leg_id === dt.base_leg_id);
      const baseLeg = plan.legs[baseIdx]!;

      if (plan.trip_state === "ACTIVE" && isLegStartedOrInFlight(plan, baseIdx)) {
        blocking.push("ACTIVE_PAST_OR_STARTED_LEG_LOCKED");
      }
      if (plan.legs.some((l) => l.leg_id === command.new_leg_id)) blocking.push("DUPLICATE_LEG_ID");
      if (normCode(dt.city_code) === normCode(baseLeg.city_code)) {
        blocking.push("ADJACENT_DUPLICATE_CITY");
      }
      if (command.nights < 0) blocking.push("NEGATIVE_LEG_NIGHTS");
      if (addedDays < 0) blocking.push("NEGATIVE_ADDED_DAYS");

      const extraLegs = splitBaseLeg ? 2 : 1;
      if (plan.legs.length + extraLegs > MAX_TRIP_LEGS) blocking.push("EXCEEDS_MAX_LEGS");
      const added = strategy === "EXTEND_TRIP" ? addedDays : 0;
      resultingTotalDays = plan.total_days + Math.max(0, added);
      if (resultingTotalDays > MAX_TRIP_DAYS) blocking.push("EXCEEDS_MAX_DAYS");

      const retId = command.return_leg_id ?? `${baseLeg.leg_id}-return`;
      if (splitBaseLeg) {
        if (plan.legs.some((l) => l.leg_id === retId) || retId === command.new_leg_id) {
          blocking.push("DUPLICATE_RETURN_LEG_ID");
        }
      } else if (
        baseIdx + 1 < plan.legs.length &&
        normCode(plan.legs[baseIdx + 1]!.city_code) === normCode(dt.city_code)
      ) {
        blocking.push("ADJACENT_DUPLICATE_CITY");
      }

      const splitDay = dt.scheduled_day ?? baseLeg.start_day;
      let rawPromoted: TripLegDto[];
      if (splitBaseLeg) {
        const firstNights = Math.min(baseLeg.nights, Math.max(0, splitDay - baseLeg.start_day));
        const remAfter = baseLeg.nights - firstNights;
        const secondNights = Math.min(
          remAfter,
          Math.max(0, remAfter - Math.max(0, command.nights) + Math.max(0, added))
        );
        const firstPart: TripLegDto = { ...baseLeg, end_day: splitDay, nights: firstNights };
        const promoLeg: TripLegDto = {
          leg_id: command.new_leg_id,
          city_code: dt.city_code,
          country_code: dt.country_code,
          timezone: command.new_leg_timezone,
          start_day: splitDay,
          end_day: splitDay + Math.max(0, command.nights),
          nights: command.nights,
          estimated_minor: dt.estimated_minor ?? null,
        };
        const secondPart: TripLegDto = {
          ...baseLeg,
          leg_id: retId,
          start_day: promoLeg.end_day,
          end_day: promoLeg.end_day + secondNights,
          nights: secondNights,
          estimated_minor: null,
        };
        rawPromoted = [
          ...plan.legs.slice(0, baseIdx),
          firstPart,
          promoLeg,
          secondPart,
          ...plan.legs.slice(baseIdx + 1),
        ];
      } else {
        const promoLeg: TripLegDto = {
          leg_id: command.new_leg_id,
          city_code: dt.city_code,
          country_code: dt.country_code,
          timezone: command.new_leg_timezone,
          start_day: baseLeg.end_day,
          end_day: baseLeg.end_day + Math.max(0, command.nights),
          nights: command.nights,
          estimated_minor: dt.estimated_minor ?? null,
        };
        rawPromoted = [
          ...plan.legs.slice(0, baseIdx + 1),
          promoLeg,
          ...plan.legs.slice(baseIdx + 1),
        ];
      }

      const redist = applyRedistributedNights(plan, rawPromoted, strategy, redistributed);
      resultingLegs = redist.legs;
      blocking.push(...redist.errors);

      const newPairs = new Set<string>();
      for (let i = 0; i < resultingLegs.length - 1; i += 1) {
        newPairs.add(pairKey(resultingLegs[i]!.leg_id, resultingLegs[i + 1]!.leg_id));
      }
      const brokenTIds = new Set<string>();
      for (const tr of plan.inter_leg_transits) {
        if (!newPairs.has(pairKey(tr.from_leg_id, tr.to_leg_id))) {
          brokenTIds.add(tr.transit_id);
          if (transitHasUserData(tr)) brokenTransitsWithData.push(tr.transit_id);
        }
      }
      const replacedBtIds = new Set<string>();
      if (baseIdx === plan.legs.length - 1 && plan.end_boundary) {
        boundariesChanged.push("END");
        for (const bt of plan.boundary_transits ?? []) {
          if (bt.boundary_kind === "END") replacedBtIds.add(bt.boundary_transit_id);
        }
      }

      const reusableProj = computeReusableBrokenPlanTransits(
        plan.legs,
        plan.inter_leg_transits,
        resultingLegs,
        new Set(brokenTransitsWithData)
      );
      const proj = projectProposedTimelineImpact(
        plan,
        resultingLegs,
        resultingTotalDays,
        reusableProj,
        new Map(),
        new Set()
      );
      if (proj.durationError !== null) blocking.push(proj.durationError);

      const affectedDtIds = new Set(
        Array.from(proj.shiftedDayTripIds).filter((id) => id !== command.day_trip_id)
      );
      const promotedRanges = proj.projectedLegRangesById.get(command.new_leg_id);
      if (promotedRanges && promotedRanges.size > 0) {
        for (const bk of plan.bookings ?? []) {
          if (
            bk.status === "ACTIVE" &&
            bk.target_kind === "DAY_TRIP" &&
            bk.target_id === command.day_trip_id &&
            bk.scheduled_day !== undefined &&
            bk.scheduled_day !== null
          ) {
            for (const rangeStr of promotedRanges) {
              const [pStart, pEnd] = rangeStr.split(":").map(Number);
              if (!(pStart! <= bk.scheduled_day && bk.scheduled_day <= pEnd!)) {
                affectedDtIds.add(command.day_trip_id);
                break;
              }
            }
          }
        }
      }

      const baseLegAffected = splitBaseLeg ? new Set([baseLeg.leg_id]) : new Set<string>();
      const bkHits = bookingsForTargets(plan, {
        legIds: new Set([...baseLegAffected, ...proj.shiftedLegIds]),
        transitIds: new Set([...brokenTIds, ...proj.shiftedTransitIds]),
        boundaryIds: new Set([...replacedBtIds, ...proj.shiftedBoundaryIds]),
        dayTripIds: affectedDtIds,
      });
      affectedHard = bkHits.hard;
      affectedSoft = bkHits.soft;
      affectedHardItems = uncoveredHardBookingItemIds(
        plan,
        proj.outOfWindowHardItemIds,
        affectedHard
      );
    }
  } else if (command.type === "ApplyScheduleProposal") {
    const itemsById = new Map((plan.schedule_items ?? []).map((it) => [it.item_id, it]));
    const hardItems = (plan.schedule_items ?? []).filter((it) => it.fixity === "HARD_BOOKING");
    for (const prop of command.proposals) {
      const proposedItem = itemsById.get(prop.item_id);
      if (!proposedItem) {
        blocking.push(`UNKNOWN_SCHEDULE_ITEM:${prop.item_id}`);
        continue;
      }
      if (proposedItem.fixity === "HARD_BOOKING") {
        blocking.push(`HARD_BOOKING_IMMUTABLE:${proposedItem.item_id}`);
        preservedHardSlots.push(proposedItem.item_id);
        continue;
      }
      if (proposedItem.fixity === "PINNED") {
        blocking.push(`PINNED_ITEM_PROTECTED_FROM_OPTIMIZER:${proposedItem.item_id}`);
        continue;
      }
      for (const hb of hardItems) {
        if (
          hb.leg_id === proposedItem.leg_id &&
          hb.day_index === prop.new_day_index &&
          participantsOverlap(proposedItem.participants, hb.participants) &&
          intervalsOverlap(prop.new_start_minute, prop.new_end_minute, hb.start_minute, hb.end_minute)
        ) {
          redConflicts.push(proposedItem.item_id);
          preservedHardSlots.push(hb.item_id);
        }
      }
    }
  } else if (command.type === "FullDaySwap") {
    const leg = plan.legs.find((l) => l.leg_id === command.leg_id);
    if (!leg) {
      blocking.push("UNKNOWN_LEG_ID");
    } else {
      if (
        !(leg.start_day <= command.day_a && command.day_a <= leg.end_day) ||
        !(leg.start_day <= command.day_b && command.day_b <= leg.end_day)
      ) {
        blocking.push("SWAP_DAY_OUTSIDE_LEG");
      }
      if (command.day_a === command.day_b) blocking.push("SWAP_SAME_DAY");
      const dayItems = (plan.schedule_items ?? []).filter(
        (it) =>
          it.leg_id === command.leg_id &&
          (it.day_index === command.day_a || it.day_index === command.day_b)
      );
      const hardOnA = dayItems.filter(
        (it) => it.fixity === "HARD_BOOKING" && it.day_index === command.day_a
      );
      const hardOnB = dayItems.filter(
        (it) => it.fixity === "HARD_BOOKING" && it.day_index === command.day_b
      );
      preservedHardSlots.push(...sortedUnique([...hardOnA, ...hardOnB].map((it) => it.item_id)));
      for (const it of dayItems) {
        if (it.fixity === "HARD_BOOKING") continue;
        const targetHards = it.day_index === command.day_a ? hardOnB : hardOnA;
        for (const hb of targetHards) {
          if (
            participantsOverlap(it.participants, hb.participants) &&
            intervalsOverlap(it.start_minute, it.end_minute, hb.start_minute, hb.end_minute)
          ) {
            redConflicts.push(it.item_id);
          }
        }
      }
    }
  }

  const visaReentries = detectCountryReentries(resultingLegs.map((l) => l.country_code));
  const reusableBroken = computeReusableBrokenPlanTransits(
    plan.legs,
    plan.inter_leg_transits,
    resultingLegs,
    new Set(brokenTransitsWithData)
  );
  const blockingSorted = sortedUnique(blocking);
  const cmdPayload = serializePlanCommandForHash(command);
  const previewInputHash = computeJcsSha256({
    base_plan: planSnapshotForHash(plan),
    command: cmdPayload,
    rule_set_version: ruleSetVersion,
  });
  const tokenMaterial = {
    blocking_reasons: blockingSorted,
    preview_input_hash: previewInputHash,
    resulting_leg_count: resultingLegs.length,
    resulting_total_days: resultingTotalDays,
  };
  const previewToken = `prev_${computeJcsSha256(tokenMaterial).slice(0, 24)}`;

  return {
    command_type: String(cmdPayload.type),
    base_plan_revision: plan.plan_revision,
    rule_set_version: ruleSetVersion,
    preview_input_hash: previewInputHash,
    preview_token: previewToken,
    expires_at_utc: addSecondsUtcIso(options.now_utc, ttlSeconds),
    resulting_leg_count: resultingLegs.length,
    resulting_total_days: resultingTotalDays,
    blocking_reasons: blockingSorted,
    affected_hard_booking_ids: affectedHard,
    affected_soft_booking_ids: affectedSoft,
    broken_transits_with_data_ids: sortedUnique(brokenTransitsWithData),
    reusable_broken_transit_ids: reusableBroken,
    orphaned_day_trip_ids: sortedUnique(orphanedDayTrips),
    unscheduled_item_ids: sortedUnique(unscheduledItems),
    preserved_hard_booking_ids_on_original_slot: sortedUnique(preservedHardSlots),
    red_conflict_item_ids: sortedUnique(redConflicts),
    adjacent_merge_pairs: adjacentMergePairs,
    boundaries_changed: boundariesChanged,
    visa_reentry_warnings: visaReentries,
    budget_forecast_revision_needed: budgetRevisionNeeded,
    affected_hard_booking_item_ids: affectedHardItems,
    can_proceed_with_decisions: blockingSorted.length === 0,
  };
}

// ---------------------------------------------------------------------------
// Pure-TS Optimistic Phase-2 Structural Apply Mirrors (ADR-005 Offline Apply)
// ---------------------------------------------------------------------------

function lookupPairDecision<T>(
  pairs: readonly (readonly [string, T])[] | undefined,
  key: string
): T | undefined {
  if (!pairs) {
    return undefined;
  }
  for (const [k, v] of pairs) {
    if (k === key) {
      return v;
    }
  }
  return undefined;
}

function isBoundaryDayWithinWindowTs(
  bt: TripBoundaryTransitDto,
  btLeg: TripLegDto,
  day: number,
  totalDays: number
): boolean {
  if (!(1 <= day && day <= totalDays)) return false;
  if (bt.boundary_kind === "START") {
    return 1 <= day && day <= btLeg.start_day;
  }
  return btLeg.end_day <= day && day <= totalDays;
}

function isBoundaryBookingDayValidTs(
  bt: TripBoundaryTransitDto,
  btLeg: TripLegDto,
  scheduledDay: number,
  totalDays: number
): boolean {
  if (!isBoundaryDayWithinWindowTs(bt, btLeg, scheduledDay, totalDays)) {
    return false;
  }
  return (
    bt.departure_day === undefined ||
    bt.departure_day === null ||
    scheduledDay === bt.departure_day
  );
}

function allocateUniqueBoundaryId(base: string, used: Set<string>): string {
  let candidate = base;
  let suffix = 1;
  while (used.has(candidate)) {
    suffix += 1;
    candidate = `${base}-${suffix}`;
  }
  used.add(candidate);
  return candidate;
}

export function buildBoundaryTransitsTs(
  legs: readonly TripLegDto[],
  startBoundary: BoundaryPointDto | null | undefined,
  endBoundary: BoundaryPointDto | null | undefined,
  existing: readonly TripBoundaryTransitDto[] | undefined,
  totalDays?: number
): readonly TripBoundaryTransitDto[] {
  if (legs.length === 0) {
    return [];
  }
  const existingByKind = new Map((existing ?? []).map((bt) => [bt.boundary_kind, bt]));
  const usedIds = new Set((existing ?? []).map((bt) => bt.boundary_transit_id));
  const result: TripBoundaryTransitDto[] = [];
  const firstLeg = legs[0]!;
  const lastLeg = legs[legs.length - 1]!;

  if (
    startBoundary &&
    normCode(startBoundary.location_code) &&
    normCode(startBoundary.location_code) !== normCode(firstLeg.city_code)
  ) {
    const prev = existingByKind.get("START");
    const sameTarget =
      prev &&
      prev.leg_id === firstLeg.leg_id &&
      normCode(prev.from_location_code) === normCode(startBoundary.location_code) &&
      normCode(prev.to_location_code) === normCode(firstLeg.city_code);
    if (sameTarget) {
      const dep =
        prev.departure_day !== undefined &&
        prev.departure_day !== null &&
        prev.departure_day > firstLeg.start_day
          ? firstLeg.start_day
          : (prev.departure_day ?? null);
      result.push({ ...prev, departure_day: dep });
    } else {
      const btId = allocateUniqueBoundaryId(`bt-start-${firstLeg.leg_id}`, usedIds);
      result.push({
        boundary_transit_id: btId,
        boundary_kind: "START",
        from_location_code: startBoundary.location_code,
        to_location_code: firstLeg.city_code,
        leg_id: firstLeg.leg_id,
        status: "UNSPECIFIED",
        departure_day: null,
      });
    }
  }

  if (
    endBoundary &&
    normCode(endBoundary.location_code) &&
    normCode(endBoundary.location_code) !== normCode(lastLeg.city_code)
  ) {
    const prev = existingByKind.get("END");
    const sameTarget =
      prev &&
      prev.leg_id === lastLeg.leg_id &&
      normCode(prev.from_location_code) === normCode(lastLeg.city_code) &&
      normCode(prev.to_location_code) === normCode(endBoundary.location_code);
    if (sameTarget) {
      const maxDay = totalDays ?? lastLeg.end_day;
      let dep = prev.departure_day ?? null;
      if (dep !== null && !(lastLeg.end_day <= dep && dep <= maxDay)) {
        dep = Math.max(lastLeg.end_day, Math.min(dep, maxDay));
      }
      result.push({ ...prev, departure_day: dep });
    } else {
      const btId = allocateUniqueBoundaryId(`bt-end-${lastLeg.leg_id}`, usedIds);
      result.push({
        boundary_transit_id: btId,
        boundary_kind: "END",
        from_location_code: lastLeg.city_code,
        to_location_code: endBoundary.location_code,
        leg_id: lastLeg.leg_id,
        status: "UNSPECIFIED",
        departure_day: null,
      });
    }
  }
  return result;
}

/**
 * Pure-TS Phase-2 optimistic structural apply for `CandidateRoute` (mirrors
 * `apply_candidate_route_structure_change` in backend `exploration/domain/structure.py`).
 */
export function applyCandidateRouteStructureChangeTs(
  route: CandidateRouteDto,
  command: CandidateStructureCommandDto,
  preview: CandidateRouteImpactPreviewDto,
  options: {
    readonly decisions?: CandidateStructureDecisionsDto;
    readonly now_utc: string;
    readonly current_rule_set_version?: string;
  }
): CandidateRouteDto {
  const currentRsv = options.current_rule_set_version ?? ROUTE_RULE_SET_VERSION;
  const decisions = options.decisions ?? {};

  if (preview.route_id !== route.route_id || preview.base_route_revision !== route.route_revision) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_STALE_REVISION",
      `Preview (${preview.route_id}@${preview.base_route_revision}) does not match route (${route.route_id}@${route.route_revision}).`
    );
  }
  if (preview.rule_set_version !== currentRsv) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_RULE_SET_UPGRADED",
      `Rule set changed from ${preview.rule_set_version} to ${currentRsv}.`
    );
  }
  if (Date.parse(options.now_utc) > Date.parse(preview.expires_at_utc)) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_TOKEN_EXPIRED",
      "Candidate route structure preview token has expired."
    );
  }

  const fresh = previewCandidateRouteStructureChangeTs(route, command, {
    now_utc: options.now_utc,
    rule_set_version: currentRsv,
  });
  if (
    fresh.preview_input_hash !== preview.preview_input_hash ||
    fresh.preview_token !== preview.preview_token
  ) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_IMPACT_DRIFT",
      "Recomputed candidate route preview hash/impact no longer matches supplied preview."
    );
  }
  if (!fresh.can_proceed_with_decisions) {
    throw new RouteDomainErrorTs(
      fresh.blocking_reasons[0] ?? "STRUCTURE_CHANGE_BLOCKED",
      `Candidate route command blocked: ${fresh.blocking_reasons.join(", ")}`
    );
  }
  if (fresh.adjacent_merge_pairs.length > 0 && !decisions.confirm_adjacent_city_merge) {
    throw new RouteDomainErrorTs(
      "ADJACENT_CITY_MERGE_CONFIRMATION_REQUIRED",
      "Operation produces adjacent same-city stops; explicit merge confirmation is required."
    );
  }

  let rawStops: readonly CandidateMainStopDto[] = route.main_stops;
  const removedStopIds = new Set<string>();
  if (command.type === "CandidateInsertStop") {
    rawStops = [
      ...route.main_stops.slice(0, command.insert_index),
      command.stop,
      ...route.main_stops.slice(command.insert_index),
    ];
  } else if (command.type === "CandidateRemoveStop") {
    removedStopIds.add(command.stop_id);
    rawStops = route.main_stops.filter((s) => s.stop_id !== command.stop_id);
  } else if (command.type === "CandidateReorderStops") {
    const byId = new Map(route.main_stops.map((s) => [s.stop_id, s]));
    rawStops = command.ordered_stop_ids.map((sid) => byId.get(sid)!);
  }

  const resultingStops: CandidateMainStopDto[] = [];
  const mergedFromTo = new Map<string, string>();
  for (const stop of rawStops) {
    const prev = resultingStops[resultingStops.length - 1];
    if (prev && normCode(prev.city_code) === normCode(stop.city_code)) {
      const combinedEst =
        prev.estimated_minor !== null && stop.estimated_minor !== null
          ? (
              parseExactMinorUnits(prev.estimated_minor) +
              parseExactMinorUnits(stop.estimated_minor)
            ).toString()
          : null;
      const combinedOverlap = (
        (prev.overlap_lodging_minor !== undefined
          ? parseExactMinorUnits(prev.overlap_lodging_minor, "overlap_lodging_minor")
          : 0n) +
        (stop.overlap_lodging_minor !== undefined
          ? parseExactMinorUnits(stop.overlap_lodging_minor, "overlap_lodging_minor")
          : 0n)
      ).toString();
      const combinedNote = [prev.purpose_note ?? "", stop.purpose_note ?? ""]
        .filter((p) => p.length > 0)
        .join(" | ");
      resultingStops[resultingStops.length - 1] = {
        ...prev,
        nights: prev.nights + stop.nights,
        estimated_minor: combinedEst,
        purpose_note: combinedNote,
        overlap_lodging_minor: combinedOverlap,
      };
      mergedFromTo.set(stop.stop_id, prev.stop_id);
    } else {
      resultingStops.push(stop);
    }
  }

  const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;
  const oldCity = new Map(route.main_stops.map((s) => [s.stop_id, normCode(s.city_code)]));
  const newCity = new Map(resultingStops.map((s) => [s.stop_id, normCode(s.city_code)]));
  const oldByPair = new Map(route.transits.map((t) => [pairKey(t.from_stop_id, t.to_stop_id), t]));
  const oldById = new Map(route.transits.map((t) => [t.transit_id, t]));
  const newPairs: [string, string][] = [];
  const newPairSet = new Set<string>();
  for (let i = 0; i < resultingStops.length - 1; i += 1) {
    const pair: [string, string] = [resultingStops[i]!.stop_id, resultingStops[i + 1]!.stop_id];
    newPairs.push(pair);
    newPairSet.add(pairKey(pair[0], pair[1]));
  }

  const brokenWithData = route.transits
    .filter((t) => !newPairSet.has(pairKey(t.from_stop_id, t.to_stop_id)) && transitHasUserData(t))
    .sort((a, b) => (a.transit_id < b.transit_id ? -1 : a.transit_id > b.transit_id ? 1 : 0));
  const emptySlots = newPairs.filter(([a, b]) => !oldByPair.has(pairKey(a, b)));
  const claimedSlots = new Set<string>();
  const reuseSlotByTid = new Map<string, [string, string]>();

  for (const tr of brokenWithData) {
    const oldFromCity = oldCity.get(tr.from_stop_id) ?? "";
    const oldToCity = oldCity.get(tr.to_stop_id) ?? "";
    if (!oldFromCity || !oldToCity) continue;
    for (const slot of emptySlots) {
      const skey = pairKey(slot[0], slot[1]);
      if (claimedSlots.has(skey)) continue;
      const slotFromCity = newCity.get(slot[0]) ?? "";
      const slotToCity = newCity.get(slot[1]) ?? "";
      if (
        slotFromCity === oldFromCity &&
        slotToCity === oldToCity &&
        optionsSegmentsCompatible(tr.options, slotFromCity, slotToCity)
      ) {
        claimedSlots.add(skey);
        reuseSlotByTid.set(tr.transit_id, slot);
        break;
      }
    }
  }

  const reusedBySlot = new Map<string, CandidateTransitDto>();
  const retainedDisplaced: DisplacedCandidateTransitDto[] = [
    ...(route.displaced_transits_needs_review ?? []),
  ];
  const retainedEntryIds = new Set(retainedDisplaced.map((entry) => entry.entry_id));

  for (const tr of brokenWithData) {
    const action = lookupPairDecision(decisions.transit_data_actions, tr.transit_id);
    if (!action) {
      throw new RouteDomainErrorTs(
        "BROKEN_TRANSIT_DECISION_REQUIRED",
        `Broken CandidateTransit ${tr.transit_id} carries user data and requires a decision.`
      );
    }
    if (action === "REUSE") {
      const slot = reuseSlotByTid.get(tr.transit_id);
      if (!slot) {
        throw new RouteDomainErrorTs(
          "TRANSIT_REUSE_INCOMPATIBLE",
          `CandidateTransit ${tr.transit_id} has no compatible 1-to-1 destination slot to reuse.`
        );
      }
      reusedBySlot.set(pairKey(slot[0], slot[1]), oldById.get(tr.transit_id)!);
    } else if (action === "KEEP_IN_NEEDS_REVIEW") {
      const baseEntryId = `cnr-${tr.transit_id}-rev-${route.route_revision + 1}`;
      let entryId = baseEntryId;
      let suffix = 1;
      while (retainedEntryIds.has(entryId)) {
        suffix += 1;
        entryId = `${baseEntryId}-${suffix}`;
      }
      retainedEntryIds.add(entryId);
      retainedDisplaced.push({
        entry_id: entryId,
        original_transit: tr,
        original_from_city_code: oldCity.get(tr.from_stop_id) ?? "",
        original_to_city_code: oldCity.get(tr.to_stop_id) ?? "",
        reason: "BROKEN_BY_CANDIDATE_STRUCTURE_CHANGE",
      });
    }
  }

  const survivingStopIds = new Set(resultingStops.map((s) => s.stop_id));
  const orphanedSet = new Set(fresh.orphaned_day_trip_ids);
  const newDayTrips: CandidateDayTripDto[] = [];
  for (const dt of route.day_trips) {
    if (command.type === "CandidateRemoveDayTrip" && dt.day_trip_id === command.day_trip_id) {
      continue;
    }
    if (orphanedSet.has(dt.day_trip_id)) {
      const dtDecision = lookupPairDecision(decisions.day_trip_actions, dt.day_trip_id);
      if (!dtDecision) {
        throw new RouteDomainErrorTs(
          "ORPHAN_DAY_TRIP_DECISION_REQUIRED",
          `Orphaned CandidateDayTrip ${dt.day_trip_id} requires REASSIGN_STOP or REMOVE.`
        );
      }
      if (dtDecision.action === "REMOVE") {
        continue;
      }
      if (!dtDecision.target_stop_id || !survivingStopIds.has(dtDecision.target_stop_id)) {
        throw new RouteDomainErrorTs(
          "INVALID_DAY_TRIP_REASSIGN_TARGET",
          `Invalid target_stop_id for ${dt.day_trip_id}.`
        );
      }
      newDayTrips.push({ ...dt, base_stop_id: dtDecision.target_stop_id });
      continue;
    }
    if (removedStopIds.has(dt.base_stop_id)) {
      continue;
    }
    newDayTrips.push({
      ...dt,
      base_stop_id: mergedFromTo.get(dt.base_stop_id) ?? dt.base_stop_id,
    });
  }

  const usedTransitIds = new Set(route.transits.map((t) => t.transit_id));
  const rebuiltTransits: CandidateTransitDto[] = newPairs.map(([fromId, toId]) => {
    const existing = oldByPair.get(pairKey(fromId, toId));
    if (existing) {
      return existing;
    }
    const reused = reusedBySlot.get(pairKey(fromId, toId));
    if (reused) {
      return {
        ...reused,
        from_stop_id: fromId,
        to_stop_id: toId,
      };
    }
    let cid = `ct-${fromId}-to-${toId}`;
    let suffix = 1;
    while (usedTransitIds.has(cid)) {
      suffix += 1;
      cid = `ct-${fromId}-to-${toId}-${suffix}`;
    }
    usedTransitIds.add(cid);
    return {
      transit_id: cid,
      from_stop_id: fromId,
      to_stop_id: toId,
      status: "UNSPECIFIED",
      estimated_minor: null,
      estimated_duration_minutes: null,
      overnight_kind: "NONE",
      overnight_nights: 0,
      included_in_main_ticket: false,
    };
  });

  const rebuiltContexts: [number, string][] = [];
  for (const [dayIdx, sid] of route.day_budget_contexts) {
    const resolved = mergedFromTo.get(sid) ?? sid;
    if (survivingStopIds.has(resolved)) {
      rebuiltContexts.push([dayIdx, resolved]);
    }
  }

  const updated: CandidateRouteDto = {
    ...route,
    route_revision: route.route_revision + 1,
    main_stops: resultingStops,
    transits: rebuiltTransits,
    day_trips: newDayTrips,
    day_budget_contexts: rebuiltContexts,
    displaced_transits_needs_review: retainedDisplaced,
  };
  const postValidation = validateCandidateRouteTs(updated);
  if (!postValidation.is_structurally_valid) {
    throw new RouteDomainErrorTs(
      postValidation.structural_errors[0] ?? "ROUTE_INVARIANT_VIOLATION",
      `Post-apply invariant violation: ${postValidation.structural_errors.join(", ")}`
    );
  }
  return updated;
}

function collectTimelineDeltasTs(
  plan: TripPlanDto,
  recalcLegs: readonly TripLegDto[],
  mergedFromTo: ReadonlyMap<string, string>,
  removedLegIds: ReadonlySet<string>
): {
  readonly shiftedLegIds: Set<string>;
  readonly shiftedBoundaryIds: Set<string>;
  readonly shiftedDayTripIds: Set<string>;
  readonly outOfWindowHardItems: Set<string>;
} {
  const oldById = new Map(plan.legs.map((l) => [l.leg_id, l]));
  const newById = new Map(recalcLegs.map((l) => [l.leg_id, l]));
  const shiftedLegIds = new Set<string>();
  for (const leg of recalcLegs) {
    const oldLeg = oldById.get(leg.leg_id);
    if (
      oldLeg &&
      (leg.start_day !== oldLeg.start_day ||
        leg.end_day !== oldLeg.end_day ||
        leg.nights !== oldLeg.nights)
    ) {
      shiftedLegIds.add(leg.leg_id);
    }
  }

  const shiftedBoundaryIds = new Set<string>();
  for (const bt of plan.boundary_transits ?? []) {
    const oldLeg = oldById.get(bt.leg_id);
    const newLeg = newById.get(bt.leg_id);
    if (!oldLeg || !newLeg) continue;
    if (
      (bt.boundary_kind === "START" && newLeg.start_day !== oldLeg.start_day) ||
      (bt.boundary_kind === "END" && newLeg.end_day !== oldLeg.end_day)
    ) {
      shiftedBoundaryIds.add(bt.boundary_transit_id);
    }
  }

  const shiftedDayTripIds = new Set<string>();
  for (const dt of plan.day_trips ?? []) {
    const effBaseId = mergedFromTo.get(dt.base_leg_id) ?? dt.base_leg_id;
    const newBase = newById.get(effBaseId);
    if (!newBase) continue;
    if (dt.scheduled_day !== undefined && dt.scheduled_day !== null && shiftedLegIds.has(effBaseId)) {
      shiftedDayTripIds.add(dt.day_trip_id);
      continue;
    }
    for (const bk of plan.bookings ?? []) {
      if (
        bk.status === "ACTIVE" &&
        bk.target_kind === "DAY_TRIP" &&
        bk.target_id === dt.day_trip_id &&
        bk.scheduled_day !== undefined &&
        bk.scheduled_day !== null &&
        !(newBase.start_day <= bk.scheduled_day && bk.scheduled_day <= newBase.end_day)
      ) {
        shiftedDayTripIds.add(dt.day_trip_id);
      }
    }
  }

  const outOfWindowHardItems = new Set<string>();
  for (const it of plan.schedule_items ?? []) {
    if (it.fixity !== "HARD_BOOKING" || it.status !== "SCHEDULED") continue;
    if (it.leg_id !== null && removedLegIds.has(it.leg_id)) {
      outOfWindowHardItems.add(it.item_id);
      continue;
    }
    if (it.leg_id === null || it.day_index === null) continue;
    const effLegId = mergedFromTo.get(it.leg_id) ?? it.leg_id;
    const targetLeg = newById.get(effLegId);
    if (!targetLeg || !(targetLeg.start_day <= it.day_index && it.day_index <= targetLeg.end_day)) {
      outOfWindowHardItems.add(it.item_id);
    }
  }

  return { shiftedLegIds, shiftedBoundaryIds, shiftedDayTripIds, outOfWindowHardItems };
}

function applyBookingDecisionsTs(params: {
  readonly bookings: readonly BookingRecordDto[];
  readonly affectedHardIds: readonly string[];
  readonly affectedSoftIds: readonly string[];
  readonly decisions: StructureChangeDecisionsDto;
  readonly reviewEntries: NeedsReviewEntryDto[];
  readonly validLegsById: ReadonlyMap<string, TripLegDto>;
  readonly validTransitsById: ReadonlyMap<string, InterLegTransitDto>;
  readonly validBoundariesById: ReadonlyMap<string, TripBoundaryTransitDto>;
  readonly validDayTripsById: ReadonlyMap<string, DayTripDestinationDto>;
  readonly scheduleItems: readonly ScheduleItemRecordDto[];
  readonly reattachDayTripToLeg: readonly [string, string] | null;
  readonly promotedDayTripTargets: ReadonlyMap<string, string>;
  readonly mergedLegRedirects: ReadonlyMap<string, string>;
  readonly totalDays: number;
}): BookingRecordDto[] {
  const affectedHardSet = new Set(params.affectedHardIds);
  const affectedSoftSet = new Set(params.affectedSoftIds);
  const dtToLeg = new Map(params.promotedDayTripTargets);
  if (params.reattachDayTripToLeg !== null) {
    dtToLeg.set(params.reattachDayTripToLeg[0], params.reattachDayTripToLeg[1]);
  }

  const updated: BookingRecordDto[] = [];
  for (const bk of params.bookings) {
    let effectiveKind: BookingTargetKind = bk.target_kind;
    let effectiveId = bk.target_id;
    if (bk.status === "ACTIVE" && bk.target_kind === "DAY_TRIP" && dtToLeg.has(bk.target_id)) {
      effectiveKind = "LEG";
      const promotedLegId = dtToLeg.get(bk.target_id)!;
      effectiveId = params.mergedLegRedirects.get(promotedLegId) ?? promotedLegId;
    } else if (bk.target_kind === "LEG") {
      effectiveId = params.mergedLegRedirects.get(bk.target_id) ?? bk.target_id;
    }

    let legWindowOk = true;
    if (effectiveKind === "LEG" && params.validLegsById.has(effectiveId)) {
      const targetLeg = params.validLegsById.get(effectiveId)!;
      if (bk.scheduled_day !== undefined && bk.scheduled_day !== null) {
        legWindowOk = targetLeg.start_day <= bk.scheduled_day && bk.scheduled_day <= targetLeg.end_day;
      }
      if (legWindowOk) {
        for (const it of params.scheduleItems) {
          if (
            it.booking_id === bk.booking_id &&
            it.fixity === "HARD_BOOKING" &&
            it.day_index !== null &&
            !(targetLeg.start_day <= it.day_index && it.day_index <= targetLeg.end_day)
          ) {
            legWindowOk = false;
            break;
          }
        }
      }
    }

    let transitDayOk = true;
    if (
      effectiveKind === "TRANSIT" &&
      params.validTransitsById.has(effectiveId) &&
      bk.scheduled_day !== undefined &&
      bk.scheduled_day !== null
    ) {
      const targetTr = params.validTransitsById.get(effectiveId)!;
      if (targetTr.departure_day !== undefined && targetTr.departure_day !== null) {
        transitDayOk = bk.scheduled_day === targetTr.departure_day;
      }
    }

    let boundaryDayOk = true;
    if (
      effectiveKind === "BOUNDARY_TRANSIT" &&
      params.validBoundariesById.has(effectiveId) &&
      bk.scheduled_day !== undefined &&
      bk.scheduled_day !== null
    ) {
      const targetBt = params.validBoundariesById.get(effectiveId)!;
      const btLeg = params.validLegsById.get(targetBt.leg_id);
      if (btLeg) {
        boundaryDayOk = isBoundaryBookingDayValidTs(
          targetBt,
          btLeg,
          bk.scheduled_day,
          params.totalDays
        );
      }
    }

    let dayTripDayOk = true;
    if (
      effectiveKind === "DAY_TRIP" &&
      params.validDayTripsById.has(effectiveId) &&
      bk.scheduled_day !== undefined &&
      bk.scheduled_day !== null
    ) {
      const targetDt = params.validDayTripsById.get(effectiveId)!;
      const baseLeg = params.validLegsById.get(targetDt.base_leg_id);
      if (
        !baseLeg ||
        !(baseLeg.start_day <= bk.scheduled_day && bk.scheduled_day <= baseLeg.end_day) ||
        (targetDt.scheduled_day !== undefined &&
          targetDt.scheduled_day !== null &&
          bk.scheduled_day !== targetDt.scheduled_day)
      ) {
        dayTripDayOk = false;
      }
    }

    const targetStillValid =
      (effectiveKind === "LEG" && params.validLegsById.has(effectiveId) && legWindowOk) ||
      (effectiveKind === "TRANSIT" && params.validTransitsById.has(effectiveId) && transitDayOk) ||
      (effectiveKind === "BOUNDARY_TRANSIT" &&
        params.validBoundariesById.has(effectiveId) &&
        boundaryDayOk) ||
      (effectiveKind === "DAY_TRIP" && params.validDayTripsById.has(effectiveId) && dayTripDayOk);
    const targetChanged = effectiveKind !== bk.target_kind || effectiveId !== bk.target_id;

    if (affectedHardSet.has(bk.booking_id)) {
      const action = lookupPairDecision(params.decisions.hard_booking_actions, bk.booking_id);
      if (!action) {
        throw new RouteDomainErrorTs(
          "HARD_BOOKING_DECISION_REQUIRED",
          `HardBooking ${bk.booking_id} requires explicit disposition before applying.`
        );
      }
      if (action === "CANCEL_OPERATION") {
        throw new RouteDomainErrorTs(
          "OPERATION_CANCELLED_FOR_HARD_BOOKING",
          `Owner cancelled operation to preserve HardBooking ${bk.booking_id}.`
        );
      }
      if (action === "REATTACH_IF_VALID") {
        if (!targetStillValid) {
          throw new RouteDomainErrorTs(
            "HARD_BOOKING_REATTACH_INVALID",
            `HardBooking ${bk.booking_id} target ${bk.target_id} is no longer valid for its booked day or target.`
          );
        }
        updated.push(
          targetChanged ? { ...bk, target_kind: effectiveKind, target_id: effectiveId } : bk
        );
      } else {
        updated.push({ ...bk, status: "NEEDS_REVIEW" });
        params.reviewEntries.push({
          entry_id: `nr-hb-${bk.booking_id}`,
          source_kind: "HARD_BOOKING",
          source_id: bk.booking_id,
          reason: "STRUCTURAL_ROUTE_CHANGE",
          original_target_id: bk.target_id,
        });
      }
    } else if (affectedSoftSet.has(bk.booking_id)) {
      if (!targetStillValid) {
        updated.push({ ...bk, status: "NEEDS_REVIEW" });
        params.reviewEntries.push({
          entry_id: `nr-bk-${bk.booking_id}`,
          source_kind: "BOOKING",
          source_id: bk.booking_id,
          reason: "STRUCTURAL_ROUTE_CHANGE",
          original_target_id: bk.target_id,
        });
      } else if (targetChanged) {
        updated.push({ ...bk, target_kind: effectiveKind, target_id: effectiveId });
      } else {
        updated.push(bk);
      }
    } else if (targetChanged && targetStillValid) {
      updated.push({ ...bk, target_kind: effectiveKind, target_id: effectiveId });
    } else {
      updated.push(bk);
    }
  }
  return updated;
}

function enforceStandaloneHardItemDecisionTs(
  item: ScheduleItemRecordDto,
  coveredBookingIds: ReadonlySet<string>,
  decisions: StructureChangeDecisionsDto
): void {
  if (
    item.booking_id !== undefined &&
    item.booking_id !== null &&
    coveredBookingIds.has(item.booking_id)
  ) {
    return;
  }
  const action = lookupPairDecision(decisions.hard_booking_actions, item.item_id);
  if (!action) {
    throw new RouteDomainErrorTs(
      "HARD_BOOKING_DECISION_REQUIRED",
      `HardBooking schedule item ${item.item_id} requires explicit disposition.`
    );
  }
  if (action === "CANCEL_OPERATION") {
    throw new RouteDomainErrorTs(
      "OPERATION_CANCELLED_FOR_HARD_BOOKING",
      `Owner cancelled operation to preserve HardBooking item ${item.item_id}.`
    );
  }
  if (action === "REATTACH_IF_VALID") {
    throw new RouteDomainErrorTs(
      "HARD_BOOKING_REATTACH_INVALID",
      `HardBooking schedule item ${item.item_id} is outside its valid target/day window.`
    );
  }
}

/**
 * Pure-TS Phase-2 optimistic structural apply for `TripPlan` (mirrors `apply_structure_change`
 * in backend `itinerary/domain/structure.py` for offline optimistic SQLCipher overlay).
 */
export function applyStructureChangeTs(
  plan: TripPlanDto,
  command: StructureCommandDto,
  preview: StructureImpactPreviewDto,
  options: {
    readonly decisions?: StructureChangeDecisionsDto;
    readonly now_utc: string;
    readonly current_rule_set_version?: string;
  }
): TripPlanDto {
  const currentRsv = options.current_rule_set_version ?? ROUTE_RULE_SET_VERSION;
  const decisions = options.decisions ?? {};

  if (preview.base_plan_revision !== plan.plan_revision) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_STALE_REVISION",
      `Preview revision ${preview.base_plan_revision} does not match plan revision ${plan.plan_revision}.`
    );
  }
  if (preview.rule_set_version !== currentRsv) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_RULE_SET_UPGRADED",
      `Rule set changed from ${preview.rule_set_version} to ${currentRsv}.`
    );
  }
  if (Date.parse(options.now_utc) > Date.parse(preview.expires_at_utc)) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_TOKEN_EXPIRED",
      "Trip plan structure preview token has expired."
    );
  }

  const fresh = previewStructureChangeTs(plan, command, {
    now_utc: options.now_utc,
    rule_set_version: currentRsv,
  });
  if (
    fresh.preview_input_hash !== preview.preview_input_hash ||
    fresh.preview_token !== preview.preview_token
  ) {
    throw new RouteDomainErrorTs(
      "REPREVIEW_REQUIRED_IMPACT_DRIFT",
      "Recomputed plan preview hash/impact no longer matches supplied preview."
    );
  }
  if (!fresh.can_proceed_with_decisions) {
    throw new RouteDomainErrorTs(
      fresh.blocking_reasons[0] ?? "STRUCTURE_CHANGE_BLOCKED",
      `Trip plan structural command blocked: ${fresh.blocking_reasons.join(", ")}`
    );
  }
  if (fresh.adjacent_merge_pairs.length > 0 && !decisions.confirm_adjacent_city_merge) {
    throw new RouteDomainErrorTs(
      "ADJACENT_CITY_MERGE_CONFIRMATION_REQUIRED",
      "Operation produces adjacent same-city legs; explicit merge confirmation is required."
    );
  }

  const pairKey = (a: string, b: string): string => `${a}\u0000${b}`;
  const reviewEntries: NeedsReviewEntryDto[] = [...(plan.needs_review ?? [])];
  const existingReviewIds = new Set(reviewEntries.map((entry) => entry.entry_id));
  const appendReview = (entry: NeedsReviewEntryDto): void => {
    if (!existingReviewIds.has(entry.entry_id)) {
      reviewEntries.push(entry);
      existingReviewIds.add(entry.entry_id);
    }
  };
  const wishlistPlaceIds: string[] = [...(plan.wishlist_place_ids ?? [])];
  let newLegs: readonly TripLegDto[] = plan.legs;
  const newTotalDays = fresh.resulting_total_days;
  let newDayTrips: readonly DayTripDestinationDto[] = plan.day_trips ?? [];
  let newScheduleItems: readonly ScheduleItemRecordDto[] = plan.schedule_items ?? [];
  let mergedFromTo = new Map<string, string>();
  const promotedDayTripTargets = new Map<string, string>();
  const promotedItemOriginDay = new Map<string, number>();
  const removedLegIds = new Set<string>();
  const removedDayTripHardItems: ScheduleItemRecordDto[] = [];
  let legStructureChanged = false;

  if (command.type === "InsertTripLeg") {
    legStructureChanged = true;
    const strategy = command.duration_strategy ?? "EXTEND_TRIP";
    const redistributed = command.redistributed_leg_nights ?? [];
    const rawLegs = [
      ...plan.legs.slice(0, command.insert_index),
      command.new_leg,
      ...plan.legs.slice(command.insert_index),
    ];
    newLegs = applyRedistributedNights(plan, rawLegs, strategy, redistributed).legs;
  } else if (command.type === "RemoveTripLeg") {
    legStructureChanged = true;
    removedLegIds.add(command.leg_id);
    const remIdx = plan.legs.findIndex((l) => l.leg_id === command.leg_id);
    let remainingList: TripLegDto[] = [
      ...plan.legs.slice(0, remIdx),
      ...plan.legs.slice(remIdx + 1),
    ];

    const rebuiltDayTrips: DayTripDestinationDto[] = [];
    const promotedFromRemoved: TripLegDto[] = [];
    const reassignedDayTripTargets = new Map<string, string>();
    const promotedDtScheduledDay = new Map<string, number | null>();
    const removedOrphanedDtIds = new Set<string>();
    for (const dt of newDayTrips) {
      if (dt.base_leg_id !== command.leg_id) {
        rebuiltDayTrips.push(dt);
        continue;
      }
      const dtDec = lookupPairDecision(decisions.day_trip_actions, dt.day_trip_id);
      if (!dtDec) {
        throw new RouteDomainErrorTs(
          "DAY_TRIP_DECISION_REQUIRED",
          `Orphaned DayTrip ${dt.day_trip_id} requires an explicit decision.`
        );
      }
      if (dtDec.action === "REASSIGN_LEG") {
        const validRemainingIds = new Set(remainingList.map((l) => l.leg_id));
        if (!dtDec.target_leg_id || !validRemainingIds.has(dtDec.target_leg_id)) {
          throw new RouteDomainErrorTs(
            "INVALID_DAY_TRIP_REASSIGN_TARGET",
            `Invalid target_leg_id for ${dt.day_trip_id}.`
          );
        }
        reassignedDayTripTargets.set(dt.day_trip_id, dtDec.target_leg_id);
        rebuiltDayTrips.push({ ...dt, base_leg_id: dtDec.target_leg_id, scheduled_day: null });
      } else if (dtDec.action === "PROMOTE_TO_LEG") {
        const promoId = dtDec.promoted_leg_id ?? `leg-from-${dt.day_trip_id}`;
        promotedDayTripTargets.set(dt.day_trip_id, promoId);
        promotedDtScheduledDay.set(dt.day_trip_id, dt.scheduled_day ?? null);
        promotedFromRemoved.push({
          leg_id: promoId,
          city_code: dt.city_code,
          country_code: dt.country_code,
          timezone: dtDec.promoted_timezone ?? "UTC",
          start_day: plan.legs[remIdx]!.start_day,
          end_day: plan.legs[remIdx]!.start_day,
          nights: 0,
          estimated_minor: dt.estimated_minor ?? null,
        });
      } else if (dtDec.action === "MOVE_PLACES_TO_WISHLIST") {
        removedOrphanedDtIds.add(dt.day_trip_id);
        for (const pid of dt.place_ids ?? []) {
          if (!wishlistPlaceIds.includes(pid)) {
            wishlistPlaceIds.push(pid);
          }
        }
      } else if (dtDec.action === "REMOVE") {
        removedOrphanedDtIds.add(dt.day_trip_id);
      }
    }
    newDayTrips = rebuiltDayTrips;

    if (promotedFromRemoved.length > 0) {
      remainingList = [
        ...remainingList.slice(0, remIdx),
        ...promotedFromRemoved,
        ...remainingList.slice(remIdx),
      ];
    }

    if (decisions.confirm_adjacent_city_merge) {
      const mergePlan = computeAdjacentLegMergePlan(remainingList);
      newLegs = mergePlan.merged;
      mergedFromTo = new Map(mergePlan.mergedFromTo);
    } else {
      newLegs = remainingList;
    }

    if (mergedFromTo.size > 0) {
      newDayTrips = newDayTrips.map((dt) => ({
        ...dt,
        base_leg_id: mergedFromTo.get(dt.base_leg_id) ?? dt.base_leg_id,
      }));
    }

    const updatedItems: ScheduleItemRecordDto[] = [];
    for (const item of newScheduleItems) {
      if (item.day_trip_id !== null && promotedDayTripTargets.has(item.day_trip_id)) {
        const promoLegId = promotedDayTripTargets.get(item.day_trip_id)!;
        const resolvedPromoLeg = mergedFromTo.get(promoLegId) ?? promoLegId;
        const origDtDay = promotedDtScheduledDay.get(item.day_trip_id);
        if (origDtDay !== undefined && origDtDay !== null) {
          promotedItemOriginDay.set(item.item_id, origDtDay);
        }
        updatedItems.push({ ...item, leg_id: resolvedPromoLeg, day_trip_id: null });
      } else if (item.day_trip_id !== null && reassignedDayTripTargets.has(item.day_trip_id)) {
        const targetBase = reassignedDayTripTargets.get(item.day_trip_id)!;
        const resolvedBase = mergedFromTo.get(targetBase) ?? targetBase;
        if (item.fixity === "HARD_BOOKING") {
          if (item.status === "SCHEDULED") {
            removedDayTripHardItems.push(item);
          }
          appendReview({
            entry_id: `nr-hb-item-${item.item_id}`,
            source_kind: "SCHEDULE_ITEM",
            source_id: item.item_id,
            reason: "STRUCTURAL_ROUTE_CHANGE",
            original_target_id: item.day_trip_id || item.leg_id || command.leg_id,
          });
          updatedItems.push({ ...item, leg_id: resolvedBase, status: "NEEDS_REVIEW" });
        } else {
          updatedItems.push({
            ...item,
            leg_id: resolvedBase,
            day_index: null,
            status: "UNSCHEDULED",
          });
        }
      } else if (
        item.leg_id === command.leg_id ||
        (item.day_trip_id !== null && removedOrphanedDtIds.has(item.day_trip_id))
      ) {
        if (item.fixity === "HARD_BOOKING") {
          if (item.status === "SCHEDULED") {
            removedDayTripHardItems.push(item);
          }
          appendReview({
            entry_id: `nr-hb-item-${item.item_id}`,
            source_kind: "SCHEDULE_ITEM",
            source_id: item.item_id,
            reason: "STRUCTURAL_ROUTE_CHANGE",
            original_target_id: item.day_trip_id || item.leg_id || command.leg_id,
          });
          updatedItems.push({ ...item, status: "NEEDS_REVIEW" });
        } else {
          updatedItems.push({
            ...item,
            leg_id: null,
            day_trip_id: null,
            day_index: null,
            status: "UNSCHEDULED",
          });
        }
      } else if (item.leg_id !== null && mergedFromTo.has(item.leg_id)) {
        updatedItems.push({ ...item, leg_id: mergedFromTo.get(item.leg_id)! });
      } else {
        updatedItems.push(item);
      }
    }
    newScheduleItems = updatedItems;
  } else if (command.type === "MoveTripLeg") {
    legStructureChanged = true;
    const byId = new Map(plan.legs.map((l) => [l.leg_id, l]));
    const reordered = command.new_leg_order.map((lid) => byId.get(lid)!);
    if (decisions.confirm_adjacent_city_merge) {
      const mergePlan = computeAdjacentLegMergePlan(reordered);
      newLegs = mergePlan.merged;
      mergedFromTo = new Map(mergePlan.mergedFromTo);
    } else {
      newLegs = reordered;
    }
    if (mergedFromTo.size > 0) {
      newDayTrips = newDayTrips.map((dt) => ({
        ...dt,
        base_leg_id: mergedFromTo.get(dt.base_leg_id) ?? dt.base_leg_id,
      }));
      newScheduleItems = newScheduleItems.map((it) =>
        it.leg_id !== null ? { ...it, leg_id: mergedFromTo.get(it.leg_id) ?? it.leg_id } : it
      );
    }
  } else if (command.type === "AddDayTrip") {
    newDayTrips = [...newDayTrips, command.day_trip];
  } else if (command.type === "ScheduleDayTrip") {
    newDayTrips = newDayTrips.map((dt) =>
      dt.day_trip_id === command.day_trip_id
        ? {
            ...dt,
            scheduled_day: command.scheduled_day,
            return_minute_of_day: command.return_minute_of_day,
          }
        : dt
    );
  } else if (command.type === "RemoveDayTrip") {
    const targetDt = newDayTrips.find((dt) => dt.day_trip_id === command.day_trip_id);
    newDayTrips = newDayTrips.filter((dt) => dt.day_trip_id !== command.day_trip_id);
    for (const pid of targetDt?.place_ids ?? []) {
      if (!wishlistPlaceIds.includes(pid)) {
        wishlistPlaceIds.push(pid);
      }
    }
    newScheduleItems = newScheduleItems.map((it) => {
      if (it.day_trip_id !== command.day_trip_id) return it;
      if (it.fixity === "HARD_BOOKING") {
        if (it.status === "SCHEDULED") {
          removedDayTripHardItems.push(it);
        }
        appendReview({
          entry_id: `nr-hb-item-${it.item_id}`,
          source_kind: "SCHEDULE_ITEM",
          source_id: it.item_id,
          reason: "STRUCTURAL_ROUTE_CHANGE",
          original_target_id: it.day_trip_id || it.leg_id || command.day_trip_id,
        });
        return { ...it, status: "NEEDS_REVIEW" as const };
      }
      return { ...it, day_trip_id: null, day_index: null, status: "UNSCHEDULED" as const };
    });
  } else if (command.type === "PromoteDayTripToTripLeg") {
    legStructureChanged = true;
    const dt = newDayTrips.find((d) => d.day_trip_id === command.day_trip_id)!;
    const splitBaseLeg = command.split_base_leg ?? true;
    const strategy = command.duration_strategy ?? "EXTEND_TRIP";
    const addedDays = command.added_days ?? 0;
    const redistributed = command.redistributed_leg_nights ?? [];
    const added = strategy === "EXTEND_TRIP" ? Math.max(0, addedDays) : 0;
    const baseIdx = plan.legs.findIndex((l) => l.leg_id === dt.base_leg_id);
    const baseLeg = plan.legs[baseIdx]!;
    const retId = command.return_leg_id ?? `${baseLeg.leg_id}-return`;
    const splitDay = dt.scheduled_day ?? baseLeg.start_day;
    let rawPromoted: TripLegDto[];
    if (splitBaseLeg) {
      const firstNights = Math.min(baseLeg.nights, Math.max(0, splitDay - baseLeg.start_day));
      const remAfter = baseLeg.nights - firstNights;
      const secondNights = Math.min(
        remAfter,
        Math.max(0, remAfter - Math.max(0, command.nights) + added)
      );
      const firstPart: TripLegDto = { ...baseLeg, end_day: splitDay, nights: firstNights };
      const promoLeg: TripLegDto = {
        leg_id: command.new_leg_id,
        city_code: dt.city_code,
        country_code: dt.country_code,
        timezone: command.new_leg_timezone,
        start_day: splitDay,
        end_day: splitDay + Math.max(0, command.nights),
        nights: command.nights,
        estimated_minor: dt.estimated_minor ?? null,
      };
      const secondPart: TripLegDto = {
        ...baseLeg,
        leg_id: retId,
        start_day: promoLeg.end_day,
        end_day: promoLeg.end_day + secondNights,
        nights: secondNights,
        estimated_minor: null,
      };
      rawPromoted = [
        ...plan.legs.slice(0, baseIdx),
        firstPart,
        promoLeg,
        secondPart,
        ...plan.legs.slice(baseIdx + 1),
      ];
    } else {
      const promoLeg: TripLegDto = {
        leg_id: command.new_leg_id,
        city_code: dt.city_code,
        country_code: dt.country_code,
        timezone: command.new_leg_timezone,
        start_day: baseLeg.end_day,
        end_day: baseLeg.end_day + Math.max(0, command.nights),
        nights: command.nights,
        estimated_minor: dt.estimated_minor ?? null,
      };
      rawPromoted = [
        ...plan.legs.slice(0, baseIdx + 1),
        promoLeg,
        ...plan.legs.slice(baseIdx + 1),
      ];
    }
    newLegs = applyRedistributedNights(plan, rawPromoted, strategy, redistributed).legs;

    const reanchoredDayTrips: DayTripDestinationDto[] = [];
    for (const candidateDt of newDayTrips) {
      if (candidateDt.day_trip_id === command.day_trip_id) {
        continue;
      }
      if (
        splitBaseLeg &&
        candidateDt.base_leg_id === baseLeg.leg_id &&
        candidateDt.scheduled_day !== undefined &&
        candidateDt.scheduled_day !== null &&
        candidateDt.scheduled_day > splitDay
      ) {
        reanchoredDayTrips.push({ ...candidateDt, base_leg_id: retId });
      } else {
        reanchoredDayTrips.push(candidateDt);
      }
    }
    newDayTrips = reanchoredDayTrips;
    newScheduleItems = newScheduleItems.map((it) =>
      it.day_trip_id === command.day_trip_id
        ? { ...it, leg_id: command.new_leg_id, day_trip_id: null }
        : it
    );
  } else if (command.type === "ApplyScheduleProposal") {
    const byItemId = new Map(command.proposals.map((p) => [p.item_id, p]));
    newScheduleItems = newScheduleItems.map((it) => {
      const prop = byItemId.get(it.item_id);
      if (!prop) return it;
      return {
        ...it,
        day_index: prop.new_day_index,
        start_minute: prop.new_start_minute,
        end_minute: prop.new_end_minute,
      };
    });
  } else if (command.type === "FullDaySwap") {
    const hasPinned = newScheduleItems.some(
      (it) =>
        it.leg_id === command.leg_id &&
        it.fixity === "PINNED" &&
        (it.day_index === command.day_a || it.day_index === command.day_b)
    );
    if (hasPinned && !decisions.confirm_pinned_swap) {
      throw new RouteDomainErrorTs(
        "PINNED_SWAP_CONFIRMATION_REQUIRED",
        "FullDaySwap moves PINNED items; explicit confirmation is required."
      );
    }
    newScheduleItems = newScheduleItems.map((it) => {
      if (it.leg_id !== command.leg_id || it.fixity === "HARD_BOOKING") {
        return it;
      }
      if (it.day_index === command.day_a) return { ...it, day_index: command.day_b };
      if (it.day_index === command.day_b) return { ...it, day_index: command.day_a };
      return it;
    });
  }

  const reattachDayTripToLeg: readonly [string, string] | null =
    command.type === "PromoteDayTripToTripLeg"
      ? [command.day_trip_id, command.new_leg_id]
      : null;

  if (command.type === "ApplyScheduleProposal" && fresh.red_conflict_item_ids.length > 0) {
    if (!decisions.confirm_apply_with_red_conflicts) {
      throw new RouteDomainErrorTs(
        "RED_CONFLICT_CONFIRMATION_REQUIRED",
        "Schedule proposal collides with a HardBooking; explicit confirmation is required."
      );
    }
    const redSet = new Set(fresh.red_conflict_item_ids);
    newScheduleItems = newScheduleItems.map((it) =>
      redSet.has(it.item_id) ? { ...it, status: "NEEDS_REVIEW" as const } : it
    );
    for (const conflictId of fresh.red_conflict_item_ids) {
      reviewEntries.push({
        entry_id: `nr-conflict-${conflictId}`,
        source_kind: "SCHEDULE_ITEM",
        source_id: conflictId,
        reason: "HARD_BOOKING_TIME_CONFLICT",
        original_target_id: conflictId,
      });
    }
  } else if (command.type === "FullDaySwap" && fresh.red_conflict_item_ids.length > 0) {
    if (!decisions.confirm_apply_with_red_conflicts) {
      throw new RouteDomainErrorTs(
        "RED_CONFLICT_CONFIRMATION_REQUIRED",
        "FullDaySwap creates a HardBooking overlap; explicit confirmation is required."
      );
    }
    const redSet = new Set(fresh.red_conflict_item_ids);
    newScheduleItems = newScheduleItems.map((it) =>
      redSet.has(it.item_id) ? { ...it, status: "NEEDS_REVIEW" as const } : it
    );
    for (const conflictId of fresh.red_conflict_item_ids) {
      reviewEntries.push({
        entry_id: `nr-swap-conflict-${conflictId}`,
        source_kind: "SCHEDULE_ITEM",
        source_id: conflictId,
        reason: "HARD_BOOKING_TIME_CONFLICT",
        original_target_id: conflictId,
      });
    }
  }

  let finalLegs: readonly TripLegDto[] = newLegs;
  let finalTransits: readonly InterLegTransitDto[] = plan.inter_leg_transits;
  let finalBoundaries: readonly TripBoundaryTransitDto[] = plan.boundary_transits ?? [];
  let actualShiftedLegs = new Set<string>();
  const actualShiftedTransits = new Set<string>();
  let actualShiftedBounds = new Set<string>();
  let actualShiftedDts = new Set<string>();
  const outOfWindowHardItems: ScheduleItemRecordDto[] = [...removedDayTripHardItems];

  if (legStructureChanged) {
    // 1. Rebuild N-1 InterLegTransits honoring broken transit decisions BEFORE timeline dates.
    const oldByPair = new Map(
      plan.inter_leg_transits.map((t) => [pairKey(t.from_leg_id, t.to_leg_id), t])
    );
    const oldLegById = new Map(plan.legs.map((l) => [l.leg_id, l]));
    const usedTransitIds = new Set<string>();
    const existingTransitIds = new Set(plan.inter_leg_transits.map((t) => t.transit_id));
    const newlyCreatedIndices = new Set<number>();
    const reusedFromByIdx = new Map<number, InterLegTransitDto>();
    const rebuiltTransits: InterLegTransitDto[] = [];

    for (let i = 0; i < newLegs.length - 1; i += 1) {
      const f = newLegs[i]!.leg_id;
      const t = newLegs[i + 1]!.leg_id;
      const existing = oldByPair.get(pairKey(f, t));
      if (existing) {
        rebuiltTransits.push(existing);
        usedTransitIds.add(existing.transit_id);
      } else {
        let tid = `ilt-${f}-to-${t}`;
        let counter = 1;
        while (existingTransitIds.has(tid)) {
          counter += 1;
          tid = `ilt-${f}-to-${t}-${counter}`;
        }
        existingTransitIds.add(tid);
        newlyCreatedIndices.add(i);
        rebuiltTransits.push({
          transit_id: tid,
          from_leg_id: f,
          to_leg_id: t,
          status: "UNSPECIFIED",
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: null,
        });
      }
    }

    const claimedReuseIndices = new Set<number>();
    for (const oldTr of plan.inter_leg_transits) {
      if (!usedTransitIds.has(oldTr.transit_id) && transitHasUserData(oldTr)) {
        const act = lookupPairDecision(decisions.transit_data_actions, oldTr.transit_id);
        if (!act) {
          throw new RouteDomainErrorTs(
            "TRANSIT_DECISION_REQUIRED",
            `Broken transit ${oldTr.transit_id} with user data requires a decision.`
          );
        }
        if (act === "KEEP_IN_NEEDS_REVIEW") {
          reviewEntries.push({
            entry_id: `nr-transit-${oldTr.transit_id}`,
            source_kind: "TRANSIT",
            source_id: oldTr.transit_id,
            reason: "STRUCTURAL_ROUTE_CHANGE",
            original_target_id: `${oldTr.from_leg_id}->${oldTr.to_leg_id}`,
          });
        } else if (act === "REUSE") {
          const oldFrom = oldLegById.get(oldTr.from_leg_id);
          const oldTo = oldLegById.get(oldTr.to_leg_id);
          let matchedIdx: number | null = null;
          if (oldFrom && oldTo) {
            for (const idx of Array.from(newlyCreatedIndices).sort((a, b) => a - b)) {
              if (claimedReuseIndices.has(idx)) continue;
              const nf = newLegs[idx]!;
              const nt = newLegs[idx + 1]!;
              if (
                normCode(oldFrom.city_code) === normCode(nf.city_code) &&
                normCode(oldTo.city_code) === normCode(nt.city_code) &&
                optionsSegmentsCompatible(
                  oldTr.options,
                  normCode(nf.city_code),
                  normCode(nt.city_code)
                )
              ) {
                matchedIdx = idx;
                break;
              }
            }
          }
          if (matchedIdx === null) {
            throw new RouteDomainErrorTs(
              "INCOMPATIBLE_TRANSIT_REUSE",
              `Broken transit ${oldTr.transit_id} has no compatible reuse slot.`
            );
          }
          claimedReuseIndices.add(matchedIdx);
          reusedFromByIdx.set(matchedIdx, oldTr);
          const slot = rebuiltTransits[matchedIdx]!;
          rebuiltTransits[matchedIdx] = {
            ...slot,
            status: oldTr.status,
            options: oldTr.options,
            selected_option_id: oldTr.selected_option_id,
            overnight_kind: oldTr.overnight_kind,
            overnight_nights: oldTr.overnight_nights,
            estimated_minor: oldTr.estimated_minor,
            estimated_duration_minutes: oldTr.estimated_duration_minutes,
            included_in_main_ticket: oldTr.included_in_main_ticket,
          };
        }
      }
    }

    // 2. Allocate non-truncated leg dates honoring both leg.nights and rebuilt overnight_nights.
    const oldRanges = new Map(
      plan.legs.map((l): [string, readonly [number, number]] => [l.leg_id, [l.start_day, l.end_day]])
    );
    const startCursor =
      newLegs.length > 0 && newLegs[0]!.leg_id === plan.legs[0]?.leg_id
        ? plan.legs[0]!.start_day
        : 1;
    const timeline = tryRecalculateLegTimeline(
      newLegs,
      newTotalDays,
      rebuiltTransits,
      startCursor
    );
    if (timeline.error !== null || timeline.legs === null) {
      throw new RouteDomainErrorTs(
        timeline.error ?? "INSUFFICIENT_TRIP_DURATION",
        `Unable to allocate leg timeline: ${timeline.error ?? "unknown"}`
      );
    }
    finalLegs = timeline.legs;
    const newRanges = new Map(
      finalLegs.map((l): [string, readonly [number, number]] => [l.leg_id, [l.start_day, l.end_day]])
    );

    // 3. Synchronize transit departure days without clobbering valid unchanged departures.
    finalTransits = rebuiltTransits.map((tr, idx) => {
      const fLeg = finalLegs[idx]!;
      const tLeg = finalLegs[idx + 1]!;
      const maxDep = Math.min(fLeg.end_day, tLeg.start_day - tr.overnight_nights);
      if (Boolean(tr.started)) return tr;
      if (newlyCreatedIndices.has(idx)) {
        const reusedSrc = reusedFromByIdx.get(idx);
        const dep =
          reusedSrc &&
          reusedSrc.departure_day !== undefined &&
          reusedSrc.departure_day !== null &&
          fLeg.start_day <= reusedSrc.departure_day &&
          reusedSrc.departure_day <= maxDep
            ? reusedSrc.departure_day
            : maxDep;
        return { ...tr, departure_day: dep };
      }
      const syncedDep = computePreservedTransitDepartureDay(
        tr,
        oldLegById.get(tr.from_leg_id),
        fLeg,
        tLeg
      );
      if (syncedDep !== (tr.departure_day ?? null)) {
        actualShiftedTransits.add(tr.transit_id);
        return { ...tr, departure_day: syncedDep };
      }
      return tr;
    });

    finalBoundaries = buildBoundaryTransitsTs(
      finalLegs,
      plan.start_boundary,
      plan.end_boundary,
      plan.boundary_transits,
      newTotalDays
    );

    const deltas = collectTimelineDeltasTs(plan, finalLegs, mergedFromTo, removedLegIds);
    actualShiftedLegs = deltas.shiftedLegIds;
    actualShiftedBounds = deltas.shiftedBoundaryIds;
    actualShiftedDts = deltas.shiftedDayTripIds;

    if (reattachDayTripToLeg !== null) {
      const [promoDtId, promoLegId] = reattachDayTripToLeg;
      actualShiftedDts.delete(promoDtId);
      const promoLeg = finalLegs.find((l) => l.leg_id === promoLegId);
      if (promoLeg) {
        for (const bk of plan.bookings ?? []) {
          if (
            bk.status === "ACTIVE" &&
            bk.target_kind === "DAY_TRIP" &&
            bk.target_id === promoDtId &&
            bk.scheduled_day !== undefined &&
            bk.scheduled_day !== null &&
            !(promoLeg.start_day <= bk.scheduled_day && bk.scheduled_day <= promoLeg.end_day)
          ) {
            actualShiftedDts.add(promoDtId);
          }
        }
      }
    }

    // Reconcile scheduled Day-Trips with recalculated leg windows.
    newDayTrips = newDayTrips.map((dt) => {
      if (
        dt.scheduled_day !== undefined &&
        dt.scheduled_day !== null &&
        newRanges.has(dt.base_leg_id)
      ) {
        const [nStart, nEnd] = newRanges.get(dt.base_leg_id)!;
        const oStart = (oldRanges.get(dt.base_leg_id) ?? [nStart, nEnd])[0];
        const shifted = dt.scheduled_day + (nStart - oStart);
        return nStart <= shifted && shifted <= nEnd
          ? { ...dt, scheduled_day: shifted }
          : { ...dt, scheduled_day: null };
      }
      return dt;
    });

    // Shift FLEXIBLE/PINNED items with their leg; NEVER auto-shift HardBookings.
    const reconciledItems: ScheduleItemRecordDto[] = [];
    for (const it of newScheduleItems) {
      if (it.leg_id === null || it.day_index === null || !newRanges.has(it.leg_id)) {
        reconciledItems.push(it);
        continue;
      }
      const [nStart, nEnd] = newRanges.get(it.leg_id)!;
      const oStart =
        promotedItemOriginDay.get(it.item_id) ?? (oldRanges.get(it.leg_id) ?? [nStart, nEnd])[0];
      if (it.fixity === "HARD_BOOKING") {
        if (!(nStart <= it.day_index && it.day_index <= nEnd)) {
          if (it.status === "SCHEDULED") {
            outOfWindowHardItems.push(it);
          }
          reconciledItems.push({ ...it, status: "NEEDS_REVIEW" });
          appendReview({
            entry_id: `nr-hb-item-${it.item_id}`,
            source_kind: "SCHEDULE_ITEM",
            source_id: it.item_id,
            reason: "HARD_BOOKING_OUTSIDE_RECALCULATED_LEG_DAYS",
            original_target_id: it.leg_id,
          });
        } else {
          reconciledItems.push(it);
        }
      } else {
        const shiftedDay = it.day_index + (nStart - oStart);
        if (nStart <= shiftedDay && shiftedDay <= nEnd) {
          reconciledItems.push({ ...it, day_index: shiftedDay });
        } else {
          reconciledItems.push({ ...it, day_index: null, status: "UNSCHEDULED" });
        }
      }
    }
    newScheduleItems = reconciledItems;
  }

  const actualBk = bookingsForTargets(plan, {
    legIds: actualShiftedLegs,
    transitIds: actualShiftedTransits,
    boundaryIds: actualShiftedBounds,
    dayTripIds: actualShiftedDts,
  });
  const allAffectedHard = sortedUnique([...fresh.affected_hard_booking_ids, ...actualBk.hard]);
  const allAffectedSoft = sortedUnique([...fresh.affected_soft_booking_ids, ...actualBk.soft]);

  const finalBookings = applyBookingDecisionsTs({
    bookings: plan.bookings ?? [],
    affectedHardIds: allAffectedHard,
    affectedSoftIds: allAffectedSoft,
    decisions,
    reviewEntries,
    validLegsById: new Map(finalLegs.map((l) => [l.leg_id, l])),
    validTransitsById: new Map(finalTransits.map((t) => [t.transit_id, t])),
    validBoundariesById: new Map(finalBoundaries.map((bt) => [bt.boundary_transit_id, bt])),
    validDayTripsById: new Map(newDayTrips.map((dt) => [dt.day_trip_id, dt])),
    scheduleItems: (plan.schedule_items ?? []).filter((it) => it.status === "SCHEDULED"),
    reattachDayTripToLeg,
    promotedDayTripTargets,
    mergedLegRedirects: mergedFromTo,
    totalDays: newTotalDays,
  });

  const coveredHardIds = new Set(allAffectedHard);
  for (const hbItem of outOfWindowHardItems) {
    enforceStandaloneHardItemDecisionTs(hbItem, coveredHardIds, decisions);
  }

  return {
    ...plan,
    plan_revision: plan.plan_revision + 1,
    total_days: newTotalDays,
    legs: finalLegs,
    inter_leg_transits: finalTransits,
    boundary_transits: finalBoundaries,
    day_trips: newDayTrips,
    bookings: finalBookings,
    schedule_items: newScheduleItems,
    needs_review: reviewEntries,
    wishlist_place_ids: sortedUnique(wishlistPlaceIds),
  };
}
