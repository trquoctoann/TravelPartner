/**
 * Pure TypeScript, Hermes-safe offline structural preview, optimistic apply, and wire-codec
 * bridge for `CandidateRoute` (`route.structure.apply`) and `TripPlan` (`plan.structure.apply`).
 *
 * Bridges authoritative local SQLCipher wire JSON (`StoredCandidateRoute.to_sync_dto()` /
 * `StoredTripPlan.to_sync_dto()`) with `src/domain/route/` and `src/domain/money/`, producing
 * RFC 8785 JCS `preview_input_hash` values byte-for-byte identical to the FastAPI backend so
 * offline structural edits cleanly reconcile on reconnect or trigger `409 REPREVIEW_REQUIRED`
 * without state loss.
 */

import {
  convertMoneyTs,
  createFxSnapshotTs,
  createMoneyTs,
  type RoundingMode,
  type UnitBasis,
} from "../../domain/money";
import {
  applyCandidateRouteStructureChangeTs,
  applyStructureChangeTs,
  type BookingRecordDto,
  type BoundaryPointDto,
  type CandidateDayTripDto,
  type CandidateMainStopDto,
  type CandidateRouteDto,
  type CandidateRouteImpactPreviewDto,
  type CandidateStructureCommandDto,
  type CandidateStructureDecisionsDto,
  type CandidateTransitDto,
  type DayTripDestinationDto,
  type DisplacedCandidateTransitDto,
  type DurationStrategy,
  type InterLegTransitDto,
  type NeedsReviewEntryDto,
  type OvernightKind,
  previewCandidateRouteStructureChangeTs,
  previewStructureChangeTs,
  ROUTE_RULE_SET_VERSION,
  RouteDomainErrorTs,
  type ScheduleItemRecordDto,
  type StructureChangeDecisionsDto,
  type StructureCommandDto,
  type StructureImpactPreviewDto,
  type TransitOptionDto,
  type TransitStatus,
  type TripBoundaryTransitDto,
  type TripLegDto,
  type TripPlanDto,
  type TripState,
} from "../../domain/route";

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function asNullableString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function asInt(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isInteger(value) ? value : fallback;
}

function asNullableInt(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) ? value : null;
}

function asMinorStrOrNull(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" && Number.isInteger(value)) {
    return String(value);
  }
  if (typeof value === "bigint") {
    return value.toString();
  }
  return null;
}

function asBoundary(value: unknown): BoundaryPointDto | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return null;
  }
  const r = value as Record<string, unknown>;
  const loc = asString(r.location_code);
  if (!loc) {
    return null;
  }
  return {
    location_code: loc,
    country_code: asString(r.country_code),
    timezone: asString(r.timezone, "UTC"),
  };
}

function asOvernightKind(value: unknown): OvernightKind {
  if (value === "ON_TRANSPORT" || value === "TRANSIT_LODGING") {
    return value;
  }
  return "NONE";
}

function asTransitStatus(value: unknown): TransitStatus {
  return value === "SPECIFIED" ? "SPECIFIED" : "UNSPECIFIED";
}

function computeExplicitCostLineOverrides(
  rawCostLines: readonly unknown[],
  params: {
    readonly tripCurrency: string;
    readonly travelers: number;
  }
): {
  readonly stopTotals: Map<string, string>;
  readonly transitTotals: Map<string, string>;
  readonly transitIncluded: Set<string>;
  readonly dayTripTotals: Map<string, string>;
} {
  const stopTotalsBig = new Map<string, bigint>();
  const transitTotalsBig = new Map<string, bigint>();
  const transitIncluded = new Set<string>();
  const dayTripTotalsBig = new Map<string, bigint>();

  const travelersBig = BigInt(Math.max(1, params.travelers));
  for (const rawItem of rawCostLines) {
    const line = asRecord(rawItem);
    const level = asString(line.level);
    const sourceRefId = asString(line.source_ref_id);
    const category = asString(line.category);
    const included = Boolean(line.included_in_main_ticket);
    if (!sourceRefId) {
      continue;
    }

    if (included) {
      if (level === "INTERNAL_TRANSIT") {
        transitIncluded.add(sourceRefId);
      }
      continue;
    }

    const unitMinorStr = asMinorStrOrNull(line.unit_amount_minor) ?? "0";
    const unitCurrency = asString(line.unit_currency, params.tripCurrency);
    const unitBasis = asString(line.unit_basis, "GROUP_FLAT") as UnitBasis;
    const fxObj = asRecord(line.fx_snapshot);
    const rate = asString(fxObj.rate, "1");
    const roundingMode = asString(fxObj.rounding_mode, "ROUND_HALF_EVEN") as RoundingMode;
    const daysApplied = Math.max(1, asInt(line.days_applied, 1));
    const nightsApplied = Math.max(0, asInt(line.nights_applied, 0));
    const roomCapacity = Math.max(1, asInt(line.room_capacity, 2));
    const vehicleCapacity = Math.max(1, asInt(line.vehicle_capacity, 4));
    const tripsCount = Math.max(1, asInt(line.trips_count, 1));

    let multiplier = 1n;
    switch (unitBasis) {
      case "GROUP_FLAT":
        multiplier = 1n;
        break;
      case "PER_PERSON":
        multiplier = travelersBig;
        break;
      case "PER_PERSON_PER_DAY":
        multiplier = travelersBig * BigInt(daysApplied);
        break;
      case "PER_ROOM_PER_NIGHT": {
        const rooms = (travelersBig + BigInt(roomCapacity) - 1n) / BigInt(roomCapacity);
        multiplier = rooms * BigInt(nightsApplied);
        break;
      }
      case "PER_VEHICLE_OR_TRIP": {
        const vehicles = (travelersBig + BigInt(vehicleCapacity) - 1n) / BigInt(vehicleCapacity);
        multiplier = vehicles * BigInt(tripsCount);
        break;
      }
    }

    const sourceTotalMinor = BigInt(unitMinorStr) * multiplier;
    const sourceMoney = createMoneyTs(sourceTotalMinor, unitCurrency);
    const fxSnap = createFxSnapshotTs({
      snapshotId: asString(fxObj.id, `fx-${asString(line.line_key, "line")}`),
      baseCurrency: unitCurrency,
      quoteCurrency: params.tripCurrency,
      rate,
      roundingMode,
    });
    const convertedMinor = convertMoneyTs(sourceMoney, fxSnap).converted.amountMinor;

    if (level === "DESTINATION_MAIN_STOP" && category !== "OVERLAP_LODGING") {
      stopTotalsBig.set(sourceRefId, (stopTotalsBig.get(sourceRefId) ?? 0n) + convertedMinor);
    } else if (level === "INTERNAL_TRANSIT") {
      transitTotalsBig.set(sourceRefId, (transitTotalsBig.get(sourceRefId) ?? 0n) + convertedMinor);
    } else if (level === "DESTINATION_DAY_TRIP") {
      dayTripTotalsBig.set(sourceRefId, (dayTripTotalsBig.get(sourceRefId) ?? 0n) + convertedMinor);
    }
  }

  const toStrMap = (src: Map<string, bigint>): Map<string, string> => {
    const out = new Map<string, string>();
    for (const [k, v] of src.entries()) {
      out.set(k, v.toString());
    }
    return out;
  };

  return {
    stopTotals: toStrMap(stopTotalsBig),
    transitTotals: toStrMap(transitTotalsBig),
    transitIncluded,
    dayTripTotals: toStrMap(dayTripTotalsBig),
  };
}

/**
 * Projects a stored wire `CandidateRoute` sync DTO into a domain `CandidateRouteDto`, matching
 * FastAPI's `StoredCandidateRoute.to_domain(trip_currency=...)` (including explicit `cost_lines`
 * estimate overrides) so `preview_input_hash` matches the server byte-for-byte.
 */
export function wireCandidateRouteToDomain(
  wireRoute: Readonly<Record<string, unknown>>,
  tripCurrency: string | null = null
): CandidateRouteDto {
  const rawCostLines = Array.isArray(wireRoute.cost_lines) ? wireRoute.cost_lines : [];
  const expectedTravelers = Math.max(1, asInt(wireRoute.expected_travelers, 1));
  const overrides =
    rawCostLines.length > 0 && tripCurrency
      ? computeExplicitCostLineOverrides(rawCostLines, {
          tripCurrency,
          travelers: expectedTravelers,
        })
      : {
          stopTotals: new Map<string, string>(),
          transitTotals: new Map<string, string>(),
          transitIncluded: new Set<string>(),
          dayTripTotals: new Map<string, string>(),
        };

  const rawStops = Array.isArray(wireRoute.main_stops) ? wireRoute.main_stops : [];
  const mainStops: CandidateMainStopDto[] = [...rawStops]
    .map(asRecord)
    .sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0))
    .map((s) => {
      const stopKey = asString(s.stop_key || s.stop_id);
      const wireEst = asMinorStrOrNull(s.estimated_minor);
      const est = overrides.stopTotals.has(stopKey) ? overrides.stopTotals.get(stopKey)! : wireEst;
      return {
        stop_id: stopKey,
        city_code: asString(s.city_code),
        country_code: asString(s.country_code),
        timezone: asString(s.timezone, "UTC"),
        nights: asInt(s.nights, 0),
        estimated_minor: est,
        purpose_note: asString(s.notes || s.purpose_note),
        overlap_lodging_minor: asMinorStrOrNull(s.overlap_lodging_minor) ?? "0",
      };
    });

  const rawTransits = Array.isArray(wireRoute.transits) ? wireRoute.transits : [];
  const transits: CandidateTransitDto[] = [...rawTransits]
    .map(asRecord)
    .sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0))
    .map((t) => {
      const transitKey = asString(t.transit_key || t.transit_id);
      const hasOverrideIncluded = overrides.transitIncluded.has(transitKey);
      const hasOverrideTotal = overrides.transitTotals.has(transitKey);
      const included =
        hasOverrideIncluded || hasOverrideTotal
          ? hasOverrideIncluded
          : Boolean(t.included_in_main_ticket);
      const est = hasOverrideIncluded
        ? "0"
        : hasOverrideTotal
          ? overrides.transitTotals.get(transitKey)!
          : asMinorStrOrNull(t.estimated_minor);
      return {
        transit_id: transitKey,
        from_stop_id: asString(t.from_stop_key || t.from_stop_id),
        to_stop_id: asString(t.to_stop_key || t.to_stop_id),
        status: asTransitStatus(t.status),
        options: Array.isArray(t.options) ? (t.options as TransitOptionDto[]) : [],
        selected_option_id: asNullableString(t.selected_option_id),
        estimated_minor: est,
        estimated_duration_minutes: asNullableInt(t.estimated_duration_minutes),
        overnight_kind: asOvernightKind(t.overnight_kind),
        overnight_nights: asInt(t.overnight_nights, 0),
        included_in_main_ticket: included,
      };
    });

  const rawDayTrips = Array.isArray(wireRoute.day_trips) ? wireRoute.day_trips : [];
  const dayTrips: CandidateDayTripDto[] = [...rawDayTrips]
    .map(asRecord)
    .sort((a, b) =>
      asString(a.day_trip_key || a.day_trip_id).localeCompare(
        asString(b.day_trip_key || b.day_trip_id)
      )
    )
    .map((dt) => {
      const dtKey = asString(dt.day_trip_key || dt.day_trip_id);
      const est = overrides.dayTripTotals.has(dtKey)
        ? overrides.dayTripTotals.get(dtKey)!
        : asMinorStrOrNull(dt.estimated_minor);
      return {
        day_trip_id: dtKey,
        base_stop_id: asString(dt.base_stop_key || dt.base_stop_id),
        city_code: asString(dt.city_code),
        country_code: asString(dt.country_code),
        estimated_minor: est,
        notes: asString(dt.notes),
      };
    });

  const rawContexts = Array.isArray(wireRoute.day_budget_contexts)
    ? wireRoute.day_budget_contexts
    : [];
  const dayBudgetContexts: [number, string][] = rawContexts
    .filter((entry): entry is [number, string] => Array.isArray(entry) && entry.length === 2)
    .map(([dayIdx, sid]) => [asInt(dayIdx, 1), asString(sid)] as [number, string])
    .sort((a, b) => (a[0] !== b[0] ? a[0] - b[0] : a[1].localeCompare(b[1])));

  const rawDisplaced = Array.isArray(wireRoute.displaced_transits_needs_review)
    ? wireRoute.displaced_transits_needs_review
    : [];
  const displaced: DisplacedCandidateTransitDto[] = rawDisplaced
    .map(asRecord)
    .map((entry) => {
      const orig = asRecord(entry.original_transit);
      return {
        entry_id: asString(entry.entry_id),
        original_transit: {
          transit_id: asString(orig.transit_id || orig.transit_key),
          from_stop_id: asString(orig.from_stop_id || orig.from_stop_key),
          to_stop_id: asString(orig.to_stop_id || orig.to_stop_key),
          status: asTransitStatus(orig.status),
          options: Array.isArray(orig.options) ? (orig.options as TransitOptionDto[]) : [],
          selected_option_id: asNullableString(orig.selected_option_id),
          estimated_minor: asMinorStrOrNull(orig.estimated_minor),
          estimated_duration_minutes: asNullableInt(orig.estimated_duration_minutes),
          overnight_kind: asOvernightKind(orig.overnight_kind),
          overnight_nights: asInt(orig.overnight_nights, 0),
          included_in_main_ticket: Boolean(orig.included_in_main_ticket),
        },
        original_from_city_code: asString(entry.original_from_city_code),
        original_to_city_code: asString(entry.original_to_city_code),
        reason: asString(entry.reason),
      };
    });

  return {
    route_id: asString(wireRoute.id || wireRoute.route_id),
    route_revision: asInt(wireRoute.version ?? wireRoute.route_revision, 1),
    total_days: asInt(wireRoute.total_days, 1),
    expected_travelers: expectedTravelers,
    main_stops: mainStops,
    transits,
    day_trips: dayTrips,
    day_budget_contexts: dayBudgetContexts,
    start_boundary: asBoundary(wireRoute.start_boundary),
    end_boundary: asBoundary(wireRoute.end_boundary),
    displaced_transits_needs_review: displaced,
  };
}

/**
 * Projects a domain `CandidateRouteDto` back into the stored wire DTO shape for local optimistic
 * SQLCipher overlays while preserving metadata (`title`, `notes`, `is_anchor`, `cost_lines`, etc.).
 */
export function domainCandidateRouteToWire(
  originalWire: Readonly<Record<string, unknown>>,
  updated: CandidateRouteDto,
  nowUtcIso: string
): Record<string, unknown> {
  const origStopsByKey = new Map(
    (Array.isArray(originalWire.main_stops) ? originalWire.main_stops : [])
      .map(asRecord)
      .map((s) => [asString(s.stop_key || s.stop_id), s])
  );
  const origTransitsByKey = new Map(
    (Array.isArray(originalWire.transits) ? originalWire.transits : [])
      .map(asRecord)
      .map((t) => [asString(t.transit_key || t.transit_id), t])
  );
  const origDtsByKey = new Map(
    (Array.isArray(originalWire.day_trips) ? originalWire.day_trips : [])
      .map(asRecord)
      .map((d) => [asString(d.day_trip_key || d.day_trip_id), d])
  );

  return {
    ...originalWire,
    version: updated.route_revision,
    route_revision: updated.route_revision,
    total_days: updated.total_days,
    expected_travelers: updated.expected_travelers,
    day_budget_contexts: updated.day_budget_contexts.map(([d, sid]) => [d, sid]),
    displaced_transits_needs_review: (updated.displaced_transits_needs_review ?? []).map((entry) => ({
      entry_id: entry.entry_id,
      original_transit: entry.original_transit,
      original_from_city_code: entry.original_from_city_code,
      original_to_city_code: entry.original_to_city_code,
      reason: entry.reason,
    })),
    main_stops: updated.main_stops.map((s, idx) => {
      const prev = origStopsByKey.get(s.stop_id);
      return {
        stop_key: s.stop_id,
        position: idx,
        city_code: s.city_code,
        country_code: s.country_code,
        timezone: s.timezone,
        nights: s.nights,
        estimated_minor: asMinorStrOrNull(s.estimated_minor),
        overlap_lodging_minor: asMinorStrOrNull(s.overlap_lodging_minor) ?? "0",
        spend_tier: prev ? (prev.spend_tier ?? null) : null,
        notes: s.purpose_note ?? (prev ? asString(prev.notes) : ""),
      };
    }),
    transits: updated.transits.map((t, idx) => {
      const prev = origTransitsByKey.get(t.transit_id);
      return {
        transit_key: t.transit_id,
        position: idx,
        from_stop_key: t.from_stop_id,
        to_stop_key: t.to_stop_id,
        status: t.status,
        options: t.options ?? (prev && Array.isArray(prev.options) ? prev.options : []),
        selected_option_id: t.selected_option_id ?? null,
        estimated_minor: asMinorStrOrNull(t.estimated_minor),
        estimated_duration_minutes: t.estimated_duration_minutes,
        overnight_kind: t.overnight_kind,
        overnight_nights: t.overnight_nights,
        included_in_main_ticket: t.included_in_main_ticket,
      };
    }),
    day_trips: updated.day_trips.map((dt) => {
      const prev = origDtsByKey.get(dt.day_trip_id);
      return {
        day_trip_key: dt.day_trip_id,
        base_stop_key: dt.base_stop_id,
        city_code: dt.city_code,
        country_code: dt.country_code,
        estimated_minor: asMinorStrOrNull(dt.estimated_minor),
        notes: dt.notes ?? (prev ? asString(prev.notes) : ""),
      };
    }),
    updated_at: nowUtcIso,
  };
}

/**
 * Converts wire `CandidateStructureCommand` (using `stop_key` / `ordered_stop_keys` /
 * `day_trip_key` / `first_stop_key` / `second_stop_key`) into domain `CandidateStructureCommandDto`.
 */
export function wireCandidateCommandToDomain(
  wireCommand: Readonly<Record<string, unknown>>
): CandidateStructureCommandDto {
  const cmdType = asString(wireCommand.type);
  if (cmdType === "CandidateInsertStop") {
    const stop = asRecord(wireCommand.stop);
    return {
      type: "CandidateInsertStop",
      insert_index: asInt(wireCommand.insert_index, 0),
      stop: {
        stop_id: asString(stop.stop_key || stop.stop_id),
        city_code: asString(stop.city_code),
        country_code: asString(stop.country_code),
        timezone: asString(stop.timezone, "UTC"),
        nights: asInt(stop.nights, 0),
        estimated_minor: asMinorStrOrNull(stop.estimated_minor),
        overlap_lodging_minor: asMinorStrOrNull(stop.overlap_lodging_minor) ?? "0",
        purpose_note: asString(stop.notes || stop.purpose_note),
      },
    };
  }
  if (cmdType === "CandidateRemoveStop") {
    return {
      type: "CandidateRemoveStop",
      stop_id: asString(wireCommand.stop_key || wireCommand.stop_id),
    };
  }
  if (cmdType === "CandidateReorderStops") {
    const rawOrder = Array.isArray(wireCommand.ordered_stop_keys)
      ? wireCommand.ordered_stop_keys
      : Array.isArray(wireCommand.ordered_stop_ids)
        ? wireCommand.ordered_stop_ids
        : [];
    return {
      type: "CandidateReorderStops",
      ordered_stop_ids: rawOrder.map((x) => asString(x)),
    };
  }
  if (cmdType === "CandidateRemoveDayTrip") {
    return {
      type: "CandidateRemoveDayTrip",
      day_trip_id: asString(wireCommand.day_trip_key || wireCommand.day_trip_id),
    };
  }
  if (cmdType === "CandidateMergeAdjacentStops") {
    return {
      type: "CandidateMergeAdjacentStops",
      first_stop_id: asString(wireCommand.first_stop_key || wireCommand.first_stop_id),
      second_stop_id: asString(wireCommand.second_stop_key || wireCommand.second_stop_id),
    };
  }
  throw new RouteDomainErrorTs(
    "UNSUPPORTED_CANDIDATE_COMMAND",
    `Unsupported CandidateStructureCommand type: ${cmdType}`
  );
}

function parseWirePairs<T>(raw: unknown): Array<[string, T]> {
  if (Array.isArray(raw)) {
    const out: Array<[string, T]> = [];
    for (const entry of raw) {
      if (Array.isArray(entry) && entry.length === 2 && typeof entry[0] === "string") {
        out.push([entry[0], entry[1] as T]);
      }
    }
    return out;
  }
  if (raw && typeof raw === "object") {
    return Object.entries(raw as Record<string, T>);
  }
  return [];
}

export function wireCandidateDecisionsToDomain(
  wireDecisions: Readonly<Record<string, unknown>> | undefined
): CandidateStructureDecisionsDto {
  if (!wireDecisions) {
    return {
      transit_data_actions: [],
      day_trip_actions: [],
      confirm_adjacent_city_merge: false,
    };
  }
  const transitActions = parseWirePairs<"REUSE" | "KEEP_IN_NEEDS_REVIEW" | "DISCARD_WITH_CONFIRMATION">(
    wireDecisions.transit_data_actions
  );
  const dtActions = parseWirePairs<Record<string, unknown>>(wireDecisions.day_trip_actions).map(
    ([dk, rawDec]) => {
      const dec = asRecord(rawDec);
      return [
        dk,
        {
          action: asString(dec.action, "REMOVE") as "REASSIGN_STOP" | "REMOVE",
          target_stop_id: asNullableString(dec.target_stop_key ?? dec.target_stop_id),
        },
      ] as const;
    }
  );
  return {
    transit_data_actions: transitActions,
    day_trip_actions: dtActions,
    confirm_adjacent_city_merge: Boolean(wireDecisions.confirm_adjacent_city_merge),
  };
}

/**
 * Projects a stored wire `TripPlan` sync DTO + owning trip status into a domain `TripPlanDto`
 * matching FastAPI's `StoredTripPlan.to_domain(trip_state=...)`.
 */
export function wireTripPlanToDomain(
  wirePlan: Readonly<Record<string, unknown>>,
  tripState: TripState = "PLANNING"
): TripPlanDto {
  const rawLegs = Array.isArray(wirePlan.legs) ? wirePlan.legs : [];
  const legs: TripLegDto[] = [...rawLegs]
    .map(asRecord)
    .sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0))
    .map((l) => ({
      leg_id: asString(l.leg_key || l.leg_id),
      city_code: asString(l.city_code),
      country_code: asString(l.country_code),
      timezone: asString(l.timezone, "UTC"),
      start_day: asInt(l.start_day, 1),
      end_day: asInt(l.end_day, 1),
      nights: asInt(l.nights, 0),
      started: Boolean(l.started),
      estimated_minor: asMinorStrOrNull(l.estimated_minor),
    }));

  const rawTransits = Array.isArray(wirePlan.inter_leg_transits)
    ? wirePlan.inter_leg_transits
    : [];
  const interLegTransits: InterLegTransitDto[] = [...rawTransits]
    .map(asRecord)
    .sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0))
    .map((t) => ({
      transit_id: asString(t.transit_key || t.transit_id),
      from_leg_id: asString(t.from_leg_key || t.from_leg_id),
      to_leg_id: asString(t.to_leg_key || t.to_leg_id),
      status: asTransitStatus(t.status),
      options: Array.isArray(t.options) ? (t.options as TransitOptionDto[]) : [],
      selected_option_id: asNullableString(t.selected_option_id),
      overnight_kind: asOvernightKind(t.overnight_kind),
      overnight_nights: asInt(t.overnight_nights, 0),
      departure_day: asNullableInt(t.departure_day),
      departure_minute_of_day: asNullableInt(t.departure_minute_of_day),
      started: Boolean(t.started),
      estimated_minor: asMinorStrOrNull(t.estimated_minor),
      estimated_duration_minutes: asNullableInt(t.estimated_duration_minutes),
      included_in_main_ticket: Boolean(t.included_in_main_ticket),
    }));

  const rawBoundaries = Array.isArray(wirePlan.boundary_transits) ? wirePlan.boundary_transits : [];
  const boundaryTransits: TripBoundaryTransitDto[] = rawBoundaries
    .map(asRecord)
    .map((bt) => ({
      boundary_transit_id: asString(bt.boundary_key || bt.boundary_transit_id),
      boundary_kind: (bt.boundary_kind === "END" ? "END" : "START") as "START" | "END",
      from_location_code: asString(bt.from_location_code),
      to_location_code: asString(bt.to_location_code),
      leg_id: asString(bt.leg_key || bt.leg_id),
      status: asTransitStatus(bt.status),
      departure_day: asNullableInt(bt.departure_day),
    }))
    .sort((a, b) => compareCodePoint(a.boundary_kind, b.boundary_kind));

  const rawDayTrips = Array.isArray(wirePlan.day_trips) ? wirePlan.day_trips : [];
  const dayTrips: DayTripDestinationDto[] = rawDayTrips
    .map(asRecord)
    .map((dt) => ({
      day_trip_id: asString(dt.day_trip_key || dt.day_trip_id),
      base_leg_id: asString(dt.base_leg_key || dt.base_leg_id),
      city_code: asString(dt.city_code),
      country_code: asString(dt.country_code),
      scheduled_day: asNullableInt(dt.scheduled_day),
      return_minute_of_day: asNullableInt(dt.return_minute_of_day),
      place_ids: Array.isArray(dt.place_ids) ? dt.place_ids.map((p) => asString(p)) : [],
      estimated_minor: asMinorStrOrNull(dt.estimated_minor),
      notes: asString(dt.notes),
    }))
    .sort((a, b) => compareCodePoint(a.day_trip_id, b.day_trip_id));

  const bookings: BookingRecordDto[] = Array.isArray(wirePlan.bookings)
    ? (wirePlan.bookings as BookingRecordDto[])
    : [];
  const scheduleItems: ScheduleItemRecordDto[] = Array.isArray(wirePlan.schedule_items)
    ? (wirePlan.schedule_items as ScheduleItemRecordDto[])
    : [];
  const needsReview: NeedsReviewEntryDto[] = (
    Array.isArray(wirePlan.needs_review) ? wirePlan.needs_review : []
  )
    .map(asRecord)
    .map((nr) => ({
      entry_id: asString(nr.entry_key || nr.entry_id),
      source_kind: asString(nr.source_kind),
      source_id: asString(nr.source_id),
      reason: asString(nr.reason),
      original_target_id: asString(nr.original_target_id),
    }));

  return {
    plan_id: asString(wirePlan.id || wirePlan.plan_id),
    plan_revision: asInt(wirePlan.plan_revision, 1),
    trip_state: tripState,
    total_days: asInt(wirePlan.total_days, 1),
    expected_travelers: Math.max(1, asInt(wirePlan.expected_travelers, 1)),
    legs,
    inter_leg_transits: interLegTransits,
    boundary_transits: boundaryTransits,
    day_trips: dayTrips,
    bookings,
    schedule_items: scheduleItems,
    needs_review: needsReview,
    wishlist_place_ids: Array.isArray(wirePlan.wishlist_place_ids)
      ? wirePlan.wishlist_place_ids.map((p) => asString(p))
      : [],
    start_boundary: asBoundary(wirePlan.start_boundary),
    end_boundary: asBoundary(wirePlan.end_boundary),
  };
}

interface WireRelativeItemMeta {
  readonly itemId: string;
  readonly title: string;
  readonly dayIndex: number;
  readonly localTime: string | null;
  readonly ianaTimezone: string;
  readonly targetBasis: "FIXED_INSTANT" | "FIXED_LOCAL";
  readonly durationMinutes: number;
  readonly isHardBooking: boolean;
}

function formatMinuteToIsoTime(minute: number): string {
  const clamped = Math.max(0, Math.min(1439, Math.trunc(minute)));
  const hh = Math.floor(clamped / 60);
  const mm = clamped % 60;
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:00`;
}

function compareCodePoint(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

/** Matches Python `max(1, tr.estimated_duration_minutes or 60)` where `0` is treated as unspecified. */
function resolveTransitDurationMinutes(estDur: number | null): number {
  return Math.max(1, estDur !== null && estDur !== 0 ? estDur : 60);
}

function buildRelativeItemsFromWirePlan(
  wirePlan: Readonly<Record<string, unknown>>
): Map<string, WireRelativeItemMeta> {
  const rawLegs = Array.isArray(wirePlan.legs) ? wirePlan.legs.map(asRecord) : [];
  const orderedLegs = [...rawLegs].sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0));
  const result = new Map<string, WireRelativeItemMeta>();
  if (orderedLegs.length === 0) {
    return result;
  }

  const legTz = new Map<string, string>();
  for (const leg of orderedLegs) {
    legTz.set(asString(leg.leg_key || leg.leg_id), asString(leg.timezone, "UTC"));
  }
  const defaultLegKey = asString(orderedLegs[0]!.leg_key || orderedLegs[0]!.leg_id);
  const defaultTz = asString(orderedLegs[0]!.timezone, "UTC");

  const rawDayTrips = Array.isArray(wirePlan.day_trips) ? wirePlan.day_trips.map(asRecord) : [];
  const dtBaseLeg = new Map<string, string>();
  for (const dt of rawDayTrips) {
    dtBaseLeg.set(
      asString(dt.day_trip_key || dt.day_trip_id),
      asString(dt.base_leg_key || dt.base_leg_id)
    );
  }

  const rawBookings = Array.isArray(wirePlan.bookings) ? wirePlan.bookings.map(asRecord) : [];
  const activeHardTransits = new Set<string>();
  const activeHardDayTrips = new Set<string>();
  for (const bk of rawBookings) {
    if (bk.status !== "ACTIVE" || bk.is_hard_booking !== true) continue;
    if (bk.target_kind === "TRANSIT") activeHardTransits.add(asString(bk.target_id));
    if (bk.target_kind === "DAY_TRIP") activeHardDayTrips.add(asString(bk.target_id));
  }

  const usedIds = new Set<string>();
  const rawScheds = Array.isArray(wirePlan.schedule_items)
    ? wirePlan.schedule_items.map(asRecord)
    : [];
  const sortedScheds = [...rawScheds].sort((a, b) =>
    compareCodePoint(asString(a.item_id), asString(b.item_id))
  );
  for (const sched of sortedScheds) {
    const dayIndex = asNullableInt(sched.day_index);
    if (sched.status !== "SCHEDULED" || dayIndex === null) {
      continue;
    }
    const itemId = asString(sched.item_id);
    const legId = asNullableString(sched.leg_id);
    const dayTripId = asNullableString(sched.day_trip_id);
    const resolvedLegId =
      legId !== null && legTz.has(legId)
        ? legId
        : dayTripId !== null
          ? (dtBaseLeg.get(dayTripId) ?? defaultLegKey)
          : defaultLegKey;
    const tzName = legTz.get(resolvedLegId) ?? defaultTz;
    const startMin = asInt(sched.start_minute, 0);
    const endMin = asInt(sched.end_minute, startMin);
    const isHard = sched.fixity === "HARD_BOOKING";
    usedIds.add(itemId);
    result.set(itemId, {
      itemId,
      title: asString(sched.title),
      dayIndex,
      localTime: formatMinuteToIsoTime(startMin),
      ianaTimezone: tzName,
      targetBasis: isHard ? "FIXED_INSTANT" : "FIXED_LOCAL",
      durationMinutes: Math.max(1, endMin - startMin),
      isHardBooking: isHard,
    });
  }

  const rawTransits = Array.isArray(wirePlan.inter_leg_transits)
    ? wirePlan.inter_leg_transits.map(asRecord)
    : [];
  const sortedTransits = [...rawTransits].sort((a, b) =>
    compareCodePoint(
      asString(a.transit_key || a.transit_id),
      asString(b.transit_key || b.transit_id)
    )
  );
  for (const tr of sortedTransits) {
    const depDay = asNullableInt(tr.departure_day);
    if (depDay === null) continue;
    const trKey = asString(tr.transit_key || tr.transit_id);
    const itemId = `transit:${trKey}`;
    if (usedIds.has(itemId)) continue;
    usedIds.add(itemId);
    const fromKey = asString(tr.from_leg_key || tr.from_leg_id);
    const toKey = asString(tr.to_leg_key || tr.to_leg_id);
    const depMin = asNullableInt(tr.departure_minute_of_day);
    const estDur = asNullableInt(tr.estimated_duration_minutes);
    result.set(itemId, {
      itemId,
      title: `Transit ${fromKey} -> ${toKey}`,
      dayIndex: depDay,
      localTime: depMin !== null ? formatMinuteToIsoTime(depMin) : null,
      ianaTimezone: legTz.get(fromKey) ?? defaultTz,
      targetBasis: "FIXED_INSTANT",
      durationMinutes: resolveTransitDurationMinutes(estDur),
      isHardBooking: activeHardTransits.has(trKey),
    });
  }

  const sortedDts = [...rawDayTrips].sort((a, b) =>
    compareCodePoint(
      asString(a.day_trip_key || a.day_trip_id),
      asString(b.day_trip_key || b.day_trip_id)
    )
  );
  for (const dt of sortedDts) {
    const schedDay = asNullableInt(dt.scheduled_day);
    if (schedDay === null) continue;
    const dtKey = asString(dt.day_trip_key || dt.day_trip_id);
    const itemId = `day_trip:${dtKey}`;
    if (usedIds.has(itemId)) continue;
    usedIds.add(itemId);
    const baseKey = asString(dt.base_leg_key || dt.base_leg_id);
    const retMin = asNullableInt(dt.return_minute_of_day);
    result.set(itemId, {
      itemId,
      title: `Day trip ${asString(dt.city_code)}`,
      dayIndex: schedDay,
      localTime: retMin !== null ? formatMinuteToIsoTime(retMin) : null,
      ianaTimezone: legTz.get(baseKey) ?? defaultTz,
      targetBasis: "FIXED_LOCAL",
      durationMinutes: 60,
      isHardBooking: activeHardDayTrips.has(dtKey),
    });
  }

  return result;
}

function resolveParkedHardBookingMetaWire(
  wirePlan: Readonly<Record<string, unknown>>,
  ev: Readonly<Record<string, unknown>>
): { readonly title: string; readonly durationMinutes: number } | null {
  if (ev.is_hard_booking !== true || asNullableInt(ev.day_index) !== null) {
    return null;
  }
  const rawLegs = Array.isArray(wirePlan.legs) ? wirePlan.legs.map(asRecord) : [];
  const orderedLegs = [...rawLegs].sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0));
  if (orderedLegs.length === 0) {
    return null;
  }
  const legTz = new Map<string, string>();
  for (const leg of orderedLegs) {
    legTz.set(asString(leg.leg_key || leg.leg_id), asString(leg.timezone, "UTC"));
  }
  const defaultTz = asString(orderedLegs[0]!.timezone, "UTC");

  const rawDayTrips = Array.isArray(wirePlan.day_trips) ? wirePlan.day_trips.map(asRecord) : [];
  const dtByKey = new Map(
    rawDayTrips.map((dt) => [asString(dt.day_trip_key || dt.day_trip_id), dt])
  );
  const rawScheds = Array.isArray(wirePlan.schedule_items)
    ? wirePlan.schedule_items.map(asRecord)
    : [];
  const schedById = new Map(rawScheds.map((s) => [asString(s.item_id), s]));
  const rawTransits = Array.isArray(wirePlan.inter_leg_transits)
    ? wirePlan.inter_leg_transits.map(asRecord)
    : [];
  const trByKey = new Map(
    rawTransits.map((tr) => [asString(tr.transit_key || tr.transit_id), tr])
  );
  const rawBookings = Array.isArray(wirePlan.bookings) ? wirePlan.bookings.map(asRecord) : [];

  const itemId = asString(ev.item_id);
  const evTz = asString(ev.iana_timezone);
  const evLocalTime = asNullableString(ev.local_time);
  const evTimeBasis = asString(ev.time_basis);

  const sched = schedById.get(itemId);
  if (sched) {
    if (
      sched.fixity !== "HARD_BOOKING" ||
      sched.status !== "UNSCHEDULED" ||
      asNullableInt(sched.day_index) !== null
    ) {
      return null;
    }
    let tzName: string | null = null;
    const legId = asNullableString(sched.leg_id);
    if (legId !== null) {
      tzName = legTz.get(legId) ?? null;
      if (tzName === null) {
        return null;
      }
    }
    const dayTripId = asNullableString(sched.day_trip_id);
    if (dayTripId !== null) {
      const dtOwner = dtByKey.get(dayTripId);
      const ownerBaseKey = dtOwner ? asString(dtOwner.base_leg_key || dtOwner.base_leg_id) : "";
      if (!dtOwner || !legTz.has(ownerBaseKey)) {
        return null;
      }
      if (tzName === null) {
        tzName = legTz.get(ownerBaseKey)!;
      }
    }
    if (tzName === null) {
      tzName = defaultTz;
    }
    const startMin = asInt(sched.start_minute, 0);
    const endMin = asInt(sched.end_minute, startMin);
    if (
      tzName !== evTz ||
      formatMinuteToIsoTime(startMin) !== evLocalTime ||
      evTimeBasis !== "FIXED_INSTANT"
    ) {
      return null;
    }
    return {
      title: asString(sched.title),
      durationMinutes: Math.max(1, endMin - startMin),
    };
  }

  if (itemId.startsWith("transit:")) {
    const trKey = itemId.slice("transit:".length);
    const tr = trByKey.get(trKey);
    const depMin = tr ? asNullableInt(tr.departure_minute_of_day) : null;
    if (!tr || asNullableInt(tr.departure_day) !== null || depMin === null) {
      return null;
    }
    const hasHb = rawBookings.some(
      (bk) =>
        bk.is_hard_booking === true &&
        bk.target_kind === "TRANSIT" &&
        asString(bk.target_id) === trKey &&
        (bk.status === "ACTIVE" || bk.status === "NEEDS_REVIEW")
    );
    if (!hasHb) return null;
    const fromKey = asString(tr.from_leg_key || tr.from_leg_id);
    const toKey = asString(tr.to_leg_key || tr.to_leg_id);
    if (
      legTz.get(fromKey) !== evTz ||
      formatMinuteToIsoTime(depMin) !== evLocalTime ||
      evTimeBasis !== "FIXED_INSTANT"
    ) {
      return null;
    }
    return {
      title: `Transit ${fromKey} -> ${toKey}`,
      durationMinutes: resolveTransitDurationMinutes(asNullableInt(tr.estimated_duration_minutes)),
    };
  }

  if (itemId.startsWith("day_trip:")) {
    const dtKey = itemId.slice("day_trip:".length);
    const dt = dtByKey.get(dtKey);
    const retMin = dt ? asNullableInt(dt.return_minute_of_day) : null;
    if (!dt || asNullableInt(dt.scheduled_day) !== null || retMin === null) {
      return null;
    }
    const hasHb = rawBookings.some(
      (bk) =>
        bk.is_hard_booking === true &&
        bk.target_kind === "DAY_TRIP" &&
        asString(bk.target_id) === dtKey &&
        (bk.status === "ACTIVE" || bk.status === "NEEDS_REVIEW")
    );
    if (!hasHb) return null;
    const baseKey = asString(dt.base_leg_key || dt.base_leg_id);
    if (
      legTz.get(baseKey) !== evTz ||
      formatMinuteToIsoTime(retMin) !== evLocalTime ||
      evTimeBasis !== "FIXED_LOCAL"
    ) {
      return null;
    }
    return {
      title: `Day trip ${asString(dt.city_code)}`,
      durationMinutes: 60,
    };
  }

  return null;
}

/**
 * Mirrors backend `prune_stale_materialized_events` (`itinerary/application/structure_codec.py`):
 * drops materialized events whose source item moved/changed start time/timezone/basis or vanished,
 * refreshes `title`/`duration_minutes`/`is_hard_booking` in place for unchanged items, and
 * preserves authoritative fixed `HardBooking` instants (both scheduled and parked in Needs Review).
 */
export function pruneStaleMaterializedEventsTs(
  wirePlan: Readonly<Record<string, unknown>>
): Record<string, unknown>[] {
  const rawEvents = Array.isArray(wirePlan.materialized_events)
    ? wirePlan.materialized_events.map(asRecord)
    : [];
  if (rawEvents.length === 0) {
    return [];
  }
  const currentById = buildRelativeItemsFromWirePlan(wirePlan);
  const kept: Record<string, unknown>[] = [];

  for (const ev of rawEvents) {
    const itemId = asString(ev.item_id);
    const rel = currentById.get(itemId);
    if (!rel) {
      const parked = resolveParkedHardBookingMetaWire(wirePlan, ev);
      if (parked !== null) {
        kept.push({
          ...ev,
          title: parked.title,
          duration_minutes: parked.durationMinutes,
        });
      }
      continue;
    }
    const expectedBasis = rel.localTime === null ? "CALENDAR_DATE_ONLY" : rel.targetBasis;
    if (
      rel.dayIndex !== asNullableInt(ev.day_index) ||
      rel.localTime !== asNullableString(ev.local_time) ||
      rel.ianaTimezone !== asString(ev.iana_timezone) ||
      asString(ev.time_basis) !== expectedBasis
    ) {
      continue;
    }
    kept.push({
      ...ev,
      title: rel.title,
      duration_minutes: rel.durationMinutes,
      is_hard_booking: rel.isHardBooking,
    });
  }

  return kept.sort((a, b) => compareCodePoint(asString(a.item_id), asString(b.item_id)));
}

export function domainTripPlanToWire(
  originalWire: Readonly<Record<string, unknown>>,
  updated: TripPlanDto,
  nowUtcIso: string
): Record<string, unknown> {
  const origLegsByKey = new Map(
    (Array.isArray(originalWire.legs) ? originalWire.legs : [])
      .map(asRecord)
      .map((l) => [asString(l.leg_key || l.leg_id), l])
  );
  const boundarySig = (kind: string, from: string, to: string, legKey: string): string =>
    `${kind}\u0000${from}\u0000${to}\u0000${legKey}`;
  const origBoundariesBySig = new Map(
    (Array.isArray(originalWire.boundary_transits) ? originalWire.boundary_transits : [])
      .map(asRecord)
      .map((bt) => [
        boundarySig(
          asString(bt.boundary_kind),
          asString(bt.from_location_code),
          asString(bt.to_location_code),
          asString(bt.leg_key || bt.leg_id)
        ),
        bt,
      ])
  );
  const origDtsByKey = new Map(
    (Array.isArray(originalWire.day_trips) ? originalWire.day_trips : [])
      .map(asRecord)
      .map((dt) => [asString(dt.day_trip_key || dt.day_trip_id), dt])
  );
  const origNeedsReviewByKey = new Map(
    (Array.isArray(originalWire.needs_review) ? originalWire.needs_review : [])
      .map(asRecord)
      .map((nr) => [asString(nr.entry_key || nr.entry_id), nr])
  );

  const wireNeedsReview: Record<string, unknown>[] = [];
  const seenNrKeys = new Set<string>();
  for (const nr of updated.needs_review ?? []) {
    if (seenNrKeys.has(nr.entry_id)) {
      continue;
    }
    seenNrKeys.add(nr.entry_id);
    const prev = origNeedsReviewByKey.get(nr.entry_id);
    const resolutionStatus =
      prev && (prev.resolution_status === "RESOLVED" || prev.resolution_status === "OPEN")
        ? prev.resolution_status
        : "OPEN";
    const resolvedAt = prev && typeof prev.resolved_at === "string" ? prev.resolved_at : null;
    wireNeedsReview.push({
      entry_key: nr.entry_id,
      source_kind: nr.source_kind,
      source_id: nr.source_id,
      reason: nr.reason,
      original_target_id: nr.original_target_id,
      resolution_status: resolutionStatus,
      resolved_at: resolvedAt,
    });
  }

  const built: Record<string, unknown> = {
    ...originalWire,
    plan_revision: updated.plan_revision,
    plan_revision_id: `${updated.plan_id}-rev-${updated.plan_revision}`,
    total_days: updated.total_days,
    legs: updated.legs.map((l, idx) => {
      const prev = origLegsByKey.get(l.leg_id);
      return {
        leg_key: l.leg_id,
        position: idx,
        city_code: l.city_code,
        country_code: l.country_code,
        timezone: l.timezone,
        start_day: l.start_day,
        end_day: l.end_day,
        nights: l.nights,
        requires_lodging: l.nights > 0,
        started: Boolean(l.started),
        estimated_minor: asMinorStrOrNull(l.estimated_minor),
        source_stop_key: prev ? (prev.source_stop_key ?? null) : null,
      };
    }),
    inter_leg_transits: updated.inter_leg_transits.map((t, idx) => ({
      transit_key: t.transit_id,
      position: idx,
      from_leg_key: t.from_leg_id,
      to_leg_key: t.to_leg_id,
      status: t.status,
      options: t.options ?? [],
      selected_option_id: t.selected_option_id ?? null,
      overnight_kind: t.overnight_kind,
      overnight_nights: t.overnight_nights,
      departure_day: t.departure_day ?? null,
      departure_minute_of_day: t.departure_minute_of_day ?? null,
      started: Boolean(t.started),
      estimated_minor: asMinorStrOrNull(t.estimated_minor),
      estimated_duration_minutes: t.estimated_duration_minutes ?? null,
      included_in_main_ticket: Boolean(t.included_in_main_ticket),
    })),
    boundary_transits: (updated.boundary_transits ?? []).map((bt) => {
      const prev = origBoundariesBySig.get(
        boundarySig(bt.boundary_kind, bt.from_location_code, bt.to_location_code, bt.leg_id)
      );
      return {
        boundary_key: bt.boundary_transit_id,
        boundary_kind: bt.boundary_kind,
        from_location_code: bt.from_location_code,
        to_location_code: bt.to_location_code,
        leg_key: bt.leg_id,
        status: bt.status ?? "UNSPECIFIED",
        options: prev && Array.isArray(prev.options) ? prev.options : [],
        selected_option_id: prev ? (prev.selected_option_id ?? null) : null,
        departure_day: bt.departure_day ?? null,
      };
    }),
    day_trips: (updated.day_trips ?? []).map((dt) => {
      const prev = origDtsByKey.get(dt.day_trip_id);
      return {
        day_trip_key: dt.day_trip_id,
        base_leg_key: dt.base_leg_id,
        city_code: dt.city_code,
        country_code: dt.country_code,
        scheduled_day: dt.scheduled_day ?? null,
        return_minute_of_day: dt.return_minute_of_day ?? null,
        place_ids:
          dt.place_ids !== undefined
            ? [...dt.place_ids]
            : prev && Array.isArray(prev.place_ids)
              ? prev.place_ids
              : [],
        estimated_minor: asMinorStrOrNull(dt.estimated_minor),
        notes: dt.notes !== undefined ? dt.notes : prev ? asString(prev.notes) : "",
      };
    }),
    bookings: updated.bookings ?? [],
    schedule_items: updated.schedule_items ?? [],
    needs_review: wireNeedsReview,
    wishlist_place_ids: updated.wishlist_place_ids ?? [],
    updated_at: nowUtcIso,
  };

  if (Array.isArray(originalWire.materialized_events)) {
    built.materialized_events = pruneStaleMaterializedEventsTs(built);
  }
  return built;
}

export function wirePlanCommandToDomain(
  wireCommand: Readonly<Record<string, unknown>>
): StructureCommandDto {
  const cmdType = asString(wireCommand.type);
  if (cmdType === "InsertTripLeg") {
    const leg = asRecord(wireCommand.new_leg);
    const nights = asInt(leg.nights, 0);
    const startDay = asInt(leg.start_day, 1);
    const endDay = asInt(leg.end_day, Math.min(90, startDay + nights));
    const redistributed = parseWirePairs<number>(wireCommand.redistributed_leg_nights);
    return {
      type: "InsertTripLeg",
      insert_index: asInt(wireCommand.insert_index, 0),
      duration_strategy: (asString(wireCommand.duration_strategy, "EXTEND_TRIP") as DurationStrategy),
      added_days: asInt(wireCommand.added_days, 0),
      redistributed_leg_nights: redistributed,
      new_leg: {
        leg_id: asString(leg.leg_key || leg.leg_id),
        city_code: asString(leg.city_code),
        country_code: asString(leg.country_code),
        timezone: asString(leg.timezone, "UTC"),
        start_day: startDay,
        end_day: endDay,
        nights,
        estimated_minor: asMinorStrOrNull(leg.estimated_minor),
      },
    };
  }
  if (cmdType === "RemoveTripLeg") {
    return {
      type: "RemoveTripLeg",
      leg_id: asString(wireCommand.leg_key || wireCommand.leg_id),
    };
  }
  if (cmdType === "MoveTripLeg") {
    const rawOrder = Array.isArray(wireCommand.new_leg_order) ? wireCommand.new_leg_order : [];
    return {
      type: "MoveTripLeg",
      new_leg_order: rawOrder.map((x) => asString(x)),
    };
  }
  if (cmdType === "AddDayTrip") {
    const dt = asRecord(wireCommand.day_trip);
    return {
      type: "AddDayTrip",
      day_trip: {
        day_trip_id: asString(dt.day_trip_key || dt.day_trip_id),
        base_leg_id: asString(dt.base_leg_key || dt.base_leg_id),
        city_code: asString(dt.city_code),
        country_code: asString(dt.country_code),
        scheduled_day: asNullableInt(dt.scheduled_day),
        return_minute_of_day: asNullableInt(dt.return_minute_of_day),
        place_ids: Array.isArray(dt.place_ids) ? dt.place_ids.map((p) => asString(p)) : [],
        estimated_minor: asMinorStrOrNull(dt.estimated_minor),
        notes: asString(dt.notes),
      },
    };
  }
  if (cmdType === "ScheduleDayTrip") {
    return {
      type: "ScheduleDayTrip",
      day_trip_id: asString(wireCommand.day_trip_key || wireCommand.day_trip_id),
      scheduled_day: asInt(wireCommand.scheduled_day, 1),
      return_minute_of_day: asInt(wireCommand.return_minute_of_day, 1080),
    };
  }
  if (cmdType === "RemoveDayTrip") {
    return {
      type: "RemoveDayTrip",
      day_trip_id: asString(wireCommand.day_trip_key || wireCommand.day_trip_id),
    };
  }
  if (cmdType === "PromoteDayTripToTripLeg") {
    const redistributed = parseWirePairs<number>(wireCommand.redistributed_leg_nights);
    return {
      type: "PromoteDayTripToTripLeg",
      day_trip_id: asString(wireCommand.day_trip_key || wireCommand.day_trip_id),
      new_leg_id: asString(wireCommand.new_leg_key || wireCommand.new_leg_id),
      new_leg_timezone: asString(wireCommand.new_leg_timezone, "UTC"),
      nights: asInt(wireCommand.nights, 1),
      split_base_leg:
        typeof wireCommand.split_base_leg === "boolean" ? wireCommand.split_base_leg : true,
      return_leg_id: asNullableString(wireCommand.return_leg_key ?? wireCommand.return_leg_id),
      added_days: asInt(wireCommand.added_days, 0),
      duration_strategy: (asString(wireCommand.duration_strategy, "EXTEND_TRIP") as DurationStrategy),
      redistributed_leg_nights: redistributed,
    };
  }
  if (cmdType === "DemoteTripLegToDayTrip") {
    return {
      type: "DemoteTripLegToDayTrip",
      leg_id: asString(wireCommand.leg_key || wireCommand.leg_id),
      target_base_leg_id: asString(
        wireCommand.target_base_leg_key || wireCommand.target_base_leg_id
      ),
    };
  }
  if (cmdType === "ApplyScheduleProposal") {
    const props = Array.isArray(wireCommand.proposals) ? wireCommand.proposals : [];
    return {
      type: "ApplyScheduleProposal",
      proposals: props.map(asRecord).map((p) => ({
        item_id: asString(p.item_id),
        new_day_index: asInt(p.new_day_index, 1),
        new_start_minute: asInt(p.new_start_minute, 540),
        new_end_minute: asInt(p.new_end_minute, 600),
      })),
    };
  }
  if (cmdType === "FullDaySwap") {
    return {
      type: "FullDaySwap",
      leg_id: asString(wireCommand.leg_key || wireCommand.leg_id),
      day_a: asInt(wireCommand.day_a, 1),
      day_b: asInt(wireCommand.day_b, 2),
    };
  }
  throw new RouteDomainErrorTs(
    "UNSUPPORTED_PLAN_COMMAND",
    `Unsupported TripPlan StructureCommand type: ${cmdType}`
  );
}

export function wirePlanDecisionsToDomain(
  wireDecisions: Readonly<Record<string, unknown>> | undefined
): StructureChangeDecisionsDto {
  if (!wireDecisions) {
    return {
      hard_booking_actions: [],
      transit_data_actions: [],
      day_trip_actions: [],
      confirm_adjacent_city_merge: false,
      confirm_pinned_swap: false,
      confirm_apply_with_red_conflicts: false,
    };
  }
  const hbActions = parseWirePairs<"REATTACH_IF_VALID" | "MOVE_TO_NEEDS_REVIEW" | "CANCEL_OPERATION">(
    wireDecisions.hard_booking_actions
  );
  const trActions = parseWirePairs<"REUSE" | "KEEP_IN_NEEDS_REVIEW" | "DISCARD_WITH_CONFIRMATION">(
    wireDecisions.transit_data_actions
  );
  const dtActions = parseWirePairs<Record<string, unknown>>(wireDecisions.day_trip_actions).map(
    ([dk, rawDec]) => {
      const dec = asRecord(rawDec);
      return [
        dk,
        {
          action: asString(dec.action, "REMOVE") as
            | "REASSIGN_LEG"
            | "PROMOTE_TO_LEG"
            | "MOVE_PLACES_TO_WISHLIST"
            | "REMOVE",
          target_leg_id: asNullableString(dec.target_leg_key ?? dec.target_leg_id),
          promoted_leg_id: asNullableString(dec.promoted_leg_key ?? dec.promoted_leg_id),
          promoted_timezone: asString(dec.promoted_timezone, "UTC"),
        },
      ] as const;
    }
  );
  return {
    hard_booking_actions: hbActions,
    transit_data_actions: trActions,
    day_trip_actions: dtActions,
    confirm_adjacent_city_merge: Boolean(wireDecisions.confirm_adjacent_city_merge),
    confirm_pinned_swap: Boolean(wireDecisions.confirm_pinned_swap),
    confirm_apply_with_red_conflicts: Boolean(wireDecisions.confirm_apply_with_red_conflicts),
  };
}

export interface OfflineCandidateStructureResult {
  readonly preview: CandidateRouteImpactPreviewDto;
  readonly optimisticWireRoute: Record<string, unknown>;
  readonly commandPayload: Record<string, unknown>;
}

/**
 * Evaluates a `CandidateRoute` structural command locally in pure TS (Phase-1 preview + Phase-2
 * optimistic apply), returning the optimistic wire snapshot and canonical `route.structure.apply`
 * sync command payload. Client preview tokens are NEVER sent as server proof (`preview_token: null`
 * unless explicitly supplied from an online server preview).
 */
export function evaluateOfflineCandidateRouteStructureChange(params: {
  readonly wireRoute: Readonly<Record<string, unknown>>;
  readonly tripCurrency: string | null;
  readonly wireCommand: Readonly<Record<string, unknown>>;
  readonly wireDecisions?: Readonly<Record<string, unknown>>;
  readonly nowUtcIso: string;
  readonly ruleSetVersion?: string;
  readonly onlinePreviewToken?: string | null;
}): OfflineCandidateStructureResult {
  const ruleSetVersion = params.ruleSetVersion ?? ROUTE_RULE_SET_VERSION;
  const domainRoute = wireCandidateRouteToDomain(params.wireRoute, params.tripCurrency);
  const domainCommand = wireCandidateCommandToDomain(params.wireCommand);
  const domainDecisions = wireCandidateDecisionsToDomain(params.wireDecisions);

  const preview = previewCandidateRouteStructureChangeTs(domainRoute, domainCommand, {
    now_utc: params.nowUtcIso,
    rule_set_version: ruleSetVersion,
  });
  const optimisticDomain = applyCandidateRouteStructureChangeTs(
    domainRoute,
    domainCommand,
    preview,
    {
      decisions: domainDecisions,
      now_utc: params.nowUtcIso,
      current_rule_set_version: ruleSetVersion,
    }
  );
  const optimisticWireRoute = domainCandidateRouteToWire(
    params.wireRoute,
    optimisticDomain,
    params.nowUtcIso
  );

  const commandPayload: Record<string, unknown> = {
    command: params.wireCommand,
    rule_set_version: preview.rule_set_version,
    preview_input_hash: preview.preview_input_hash,
    preview_token: params.onlinePreviewToken ?? null,
    decisions: params.wireDecisions ?? {
      transit_data_actions: [],
      day_trip_actions: [],
      confirm_adjacent_city_merge: false,
    },
  };

  return { preview, optimisticWireRoute, commandPayload };
}

export interface OfflineTripPlanStructureResult {
  readonly preview: StructureImpactPreviewDto;
  readonly optimisticWirePlan: Record<string, unknown>;
  readonly commandPayload: Record<string, unknown>;
}

/**
 * Evaluates a `TripPlan` structural command locally in pure TS (Phase-1 preview + Phase-2
 * optimistic apply), returning the optimistic wire snapshot and canonical `plan.structure.apply`
 * sync command payload.
 */
export function evaluateOfflineTripPlanStructureChange(params: {
  readonly wirePlan: Readonly<Record<string, unknown>>;
  readonly tripState: TripState;
  readonly wireCommand: Readonly<Record<string, unknown>>;
  readonly wireDecisions?: Readonly<Record<string, unknown>>;
  readonly nowUtcIso: string;
  readonly ruleSetVersion?: string;
  readonly onlinePreviewToken?: string | null;
  readonly expectedVersions?: Readonly<Record<string, number>>;
}): OfflineTripPlanStructureResult {
  const ruleSetVersion = params.ruleSetVersion ?? ROUTE_RULE_SET_VERSION;
  const domainPlan = wireTripPlanToDomain(params.wirePlan, params.tripState);
  const domainCommand = wirePlanCommandToDomain(params.wireCommand);
  const domainDecisions = wirePlanDecisionsToDomain(params.wireDecisions);

  const preview = previewStructureChangeTs(domainPlan, domainCommand, {
    now_utc: params.nowUtcIso,
    rule_set_version: ruleSetVersion,
  });
  const optimisticDomain = applyStructureChangeTs(domainPlan, domainCommand, preview, {
    decisions: domainDecisions,
    now_utc: params.nowUtcIso,
    current_rule_set_version: ruleSetVersion,
  });
  const optimisticWirePlan = domainTripPlanToWire(
    params.wirePlan,
    optimisticDomain,
    params.nowUtcIso
  );

  const commandPayload: Record<string, unknown> = {
    command: params.wireCommand,
    rule_set_version: preview.rule_set_version,
    preview_input_hash: preview.preview_input_hash,
    preview_token: params.onlinePreviewToken ?? null,
    decisions: params.wireDecisions ?? {
      hard_booking_actions: [],
      transit_data_actions: [],
      day_trip_actions: [],
      confirm_adjacent_city_merge: false,
      confirm_pinned_swap: false,
      confirm_apply_with_red_conflicts: false,
    },
    ...(params.expectedVersions && Object.keys(params.expectedVersions).length > 0
      ? { expected_versions: params.expectedVersions }
      : {}),
  };

  return { preview, optimisticWirePlan, commandPayload };
}

function normRouteCode(code: string): string {
  return code.trim().toUpperCase();
}

function sameRouteDestination(
  cityA: string,
  countryA: string,
  cityB: string,
  countryB: string
): boolean {
  return normRouteCode(cityA) === normRouteCode(cityB) && normRouteCode(countryA) === normRouteCode(countryB);
}

function sameBoundaryPoint(a: BoundaryPointDto | null, b: BoundaryPointDto | null): boolean {
  if (!a || !b) {
    return a === null && b === null;
  }
  return sameRouteDestination(a.location_code, a.country_code, b.location_code, b.country_code);
}

function allocateUniqueId(base: string, used: Set<string>): string {
  let candidate = base;
  let suffix = 1;
  while (used.has(candidate)) {
    suffix += 1;
    candidate = `${base}-${suffix}`;
  }
  used.add(candidate);
  return candidate;
}

/**
 * Computes exact door-to-door minutes for a `TransitOption`, mirroring backend
 * `TransitOption.door_to_door_minutes` (`segments[].duration_minutes` +
 * `segments[].waypoints[].layover_minutes` + `door_to_door_buffer_minutes`).
 */
export function computeTransitOptionDoorToDoorMinutes(
  opt: Readonly<Record<string, unknown>>
): number {
  const segments = Array.isArray(opt.segments) ? opt.segments : [];
  let segMinutes = 0;
  let layoverMinutes = 0;
  for (const rawSeg of segments) {
    const seg = asRecord(rawSeg);
    if (typeof seg.duration_minutes === "number" && Number.isFinite(seg.duration_minutes)) {
      segMinutes += Math.trunc(seg.duration_minutes);
    }
    const waypoints = Array.isArray(seg.waypoints) ? seg.waypoints : [];
    for (const rawWp of waypoints) {
      const wp = asRecord(rawWp);
      if (typeof wp.layover_minutes === "number" && Number.isFinite(wp.layover_minutes)) {
        layoverMinutes += Math.trunc(wp.layover_minutes);
      }
    }
  }
  const buffer =
    typeof opt.door_to_door_buffer_minutes === "number" &&
    Number.isFinite(opt.door_to_door_buffer_minutes)
      ? Math.trunc(opt.door_to_door_buffer_minutes)
      : 0;
  return segMinutes + layoverMinutes + buffer;
}

/**
 * Computes exact group transit total minor units from a `TransitOption`'s `pricing_basis`,
 * `participant_ids`, `vehicle_capacity`, `included_in_main_ticket`, and `expectedTravelers`,
 * mirroring backend `_resolve_transit_option_pricing`.
 */
export function computeTransitOptionGroupMinor(
  opt: Readonly<Record<string, unknown>>,
  expectedTravelers: number,
  includedInMainTicketOverride?: boolean
): string | null {
  const included =
    includedInMainTicketOverride !== undefined
      ? includedInMainTicketOverride
      : Boolean(opt.included_in_main_ticket);
  if (included) {
    return "0";
  }
  const unitMinorStr = asMinorStrOrNull(opt.estimated_minor);
  if (unitMinorStr === null || !/^-?\d+$/.test(unitMinorStr.trim())) {
    return null;
  }
  const unitMinor = BigInt(unitMinorStr.trim());
  const rawParticipants = Array.isArray(opt.participant_ids)
    ? opt.participant_ids.filter((p): p is string => typeof p === "string" && p.trim().length > 0)
    : [];
  const distinctParticipants =
    rawParticipants.length > 0 ? new Set(rawParticipants).size : Math.max(1, expectedTravelers);

  const pricingBasis = asString(opt.pricing_basis, "PER_PERSON").trim().toUpperCase();
  if (pricingBasis === "PER_PERSON") {
    return (unitMinor * BigInt(distinctParticipants)).toString();
  }
  if (pricingBasis === "GROUP_FLAT") {
    return unitMinor.toString();
  }
  const capRaw = asNullableInt(opt.vehicle_capacity);
  const cap = capRaw !== null && capRaw >= 1 ? capRaw : distinctParticipants;
  const vehiclesNeeded = Math.floor((distinctParticipants + cap - 1) / cap);
  return (unitMinor * BigInt(vehiclesNeeded)).toString();
}

export interface OfflineFinalizedPlanProjection {
  readonly wirePlan: Record<string, unknown>;
  readonly stopToLegKey: ReadonlyMap<string, string>;
  readonly transitToPlanKey: ReadonlyMap<string, string>;
  readonly dayTripToPlanKey: ReadonlyMap<string, string>;
  readonly isExactRestore: boolean;
  readonly refinalizeImpact: OfflineRefinalizeImpactPreview;
}

function canonicalBoundaryKey(bp: BoundaryPointDto | null | undefined): unknown {
  if (!bp) {
    return null;
  }
  return [normRouteCode(bp.location_code), normRouteCode(bp.country_code), bp.timezone];
}

function canonicalMinorForKey(value: unknown): string | null {
  return asMinorStrOrNull(value);
}

function canonicalRouteEquivalenceJson(route: {
  readonly total_days: number;
  readonly expected_travelers: number;
  readonly start_boundary?: BoundaryPointDto | null;
  readonly end_boundary?: BoundaryPointDto | null;
  readonly main_stops: readonly {
    readonly stop_id: string;
    readonly city_code: string;
    readonly country_code: string;
    readonly timezone: string;
    readonly nights: number;
    readonly estimated_minor?: unknown;
    readonly overlap_lodging_minor?: unknown;
  }[];
  readonly transits: readonly {
    readonly from_stop_id: string;
    readonly to_stop_id: string;
    readonly status: string;
    readonly options?: readonly TransitOptionDto[];
    readonly selected_option_id?: string | null;
    readonly estimated_minor?: unknown;
    readonly estimated_duration_minutes?: number | null;
    readonly overnight_kind: string;
    readonly overnight_nights: number;
    readonly included_in_main_ticket?: boolean;
  }[];
  readonly day_trips: readonly {
    readonly base_stop_id: string;
    readonly city_code: string;
    readonly country_code: string;
    readonly estimated_minor?: unknown;
    readonly notes?: string;
  }[];
  readonly day_budget_contexts: readonly (readonly [number, string])[];
}): string {
  const sortedDayTrips = route.day_trips
    .map((dt) => [
      dt.base_stop_id,
      normRouteCode(dt.city_code),
      normRouteCode(dt.country_code),
      canonicalMinorForKey(dt.estimated_minor),
      dt.notes ?? "",
    ])
    .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
  const sortedContexts = [...route.day_budget_contexts].sort((a, b) =>
    a[0] !== b[0] ? a[0] - b[0] : a[1].localeCompare(b[1])
  );
  return JSON.stringify({
    total_days: route.total_days,
    expected_travelers: route.expected_travelers,
    start_boundary: canonicalBoundaryKey(route.start_boundary),
    end_boundary: canonicalBoundaryKey(route.end_boundary),
    main_stops: route.main_stops.map((s) => [
      s.stop_id,
      normRouteCode(s.city_code),
      normRouteCode(s.country_code),
      s.timezone,
      s.nights,
      canonicalMinorForKey(s.estimated_minor),
      canonicalMinorForKey(s.overlap_lodging_minor) ?? "0",
    ]),
    transits: route.transits.map((t) => [
      t.from_stop_id,
      t.to_stop_id,
      t.status,
      t.options ?? [],
      t.selected_option_id ?? null,
      canonicalMinorForKey(t.estimated_minor),
      t.estimated_duration_minutes ?? null,
      t.overnight_kind,
      t.overnight_nights,
      Boolean(t.included_in_main_ticket),
    ]),
    day_trips: sortedDayTrips,
    day_budget_contexts: sortedContexts,
  });
}

function routeMatchesExistingPlanExactly(
  domainRoute: CandidateRouteDto,
  existingDomain: TripPlanDto,
  existingPlanWire: Readonly<Record<string, unknown>>,
  existingSourceStopByLegKey: ReadonlyMap<string, string>
): boolean {
  const legToStop = new Map<string, string>();
  const projectedStops = existingDomain.legs.map((leg) => {
    const stopId = existingSourceStopByLegKey.get(leg.leg_id) ?? leg.leg_id;
    legToStop.set(leg.leg_id, stopId);
    return {
      stop_id: stopId,
      city_code: leg.city_code,
      country_code: leg.country_code,
      timezone: leg.timezone,
      nights: leg.nights,
      estimated_minor: leg.estimated_minor ?? null,
      overlap_lodging_minor: "0",
    };
  });
  const projectedTransits = existingDomain.inter_leg_transits.map((t) => ({
    from_stop_id: legToStop.get(t.from_leg_id) ?? t.from_leg_id,
    to_stop_id: legToStop.get(t.to_leg_id) ?? t.to_leg_id,
    status: t.status,
    options: t.options ?? [],
    selected_option_id: t.selected_option_id ?? null,
    estimated_minor: t.estimated_minor ?? null,
    estimated_duration_minutes: t.estimated_duration_minutes ?? null,
    overnight_kind: t.overnight_kind,
    overnight_nights: t.overnight_nights,
    included_in_main_ticket: Boolean(t.included_in_main_ticket),
  }));
  const projectedDayTrips = (existingDomain.day_trips ?? []).map((dt) => ({
    base_stop_id: legToStop.get(dt.base_leg_id) ?? dt.base_leg_id,
    city_code: dt.city_code,
    country_code: dt.country_code,
    estimated_minor: dt.estimated_minor ?? null,
    notes: dt.notes ?? "",
  }));

  const validStopIds = new Set(projectedStops.map((s) => s.stop_id));
  const rawStoredCtx = Array.isArray(existingPlanWire.day_budget_contexts)
    ? existingPlanWire.day_budget_contexts
    : [];
  const storedCtx: [number, string][] = [];
  for (const item of rawStoredCtx) {
    if (Array.isArray(item) && item.length >= 2) {
      const day = asNullableInt(item[0]);
      const sid = asNullableString(item[1]);
      if (day !== null && sid !== null) {
        storedCtx.push([day, sid]);
      }
    }
  }
  const storedDays = new Set(storedCtx.map(([d]) => d));
  let projectedContexts: [number, string][];
  if (
    storedCtx.length === existingDomain.total_days &&
    storedDays.size === existingDomain.total_days &&
    storedCtx.every(([d, sid]) => d >= 1 && d <= existingDomain.total_days && validStopIds.has(sid))
  ) {
    projectedContexts = storedCtx;
  } else {
    projectedContexts = [];
    const assignedDays = new Set<number>();
    for (const leg of existingDomain.legs) {
      const sid = legToStop.get(leg.leg_id) ?? leg.leg_id;
      for (let d = leg.start_day; d <= leg.end_day; d += 1) {
        if (d >= 1 && d <= existingDomain.total_days && !assignedDays.has(d)) {
          projectedContexts.push([d, sid]);
          assignedDays.add(d);
        }
      }
    }
    const lastStopId =
      existingDomain.legs.length > 0
        ? (legToStop.get(existingDomain.legs[existingDomain.legs.length - 1]!.leg_id) ??
          existingDomain.legs[existingDomain.legs.length - 1]!.leg_id)
        : "";
    if (lastStopId) {
      for (let d = 1; d <= existingDomain.total_days; d += 1) {
        if (!assignedDays.has(d)) {
          projectedContexts.push([d, lastStopId]);
        }
      }
    }
  }

  return (
    canonicalRouteEquivalenceJson(domainRoute) ===
    canonicalRouteEquivalenceJson({
      total_days: existingDomain.total_days,
      expected_travelers: existingDomain.expected_travelers,
      start_boundary: existingDomain.start_boundary ?? null,
      end_boundary: existingDomain.end_boundary ?? null,
      main_stops: projectedStops,
      transits: projectedTransits,
      day_trips: projectedDayTrips,
      day_budget_contexts: projectedContexts,
    })
  );
}

function isBoundaryBookingDayValidForFinalize(
  bt: { readonly boundary_kind: string; readonly departure_day: number | null },
  btLeg: { readonly start_day: number; readonly end_day: number },
  scheduledDay: number,
  totalDays: number
): boolean {
  if (scheduledDay < 1 || scheduledDay > totalDays) {
    return false;
  }
  const withinWindow =
    bt.boundary_kind === "START"
      ? scheduledDay >= 1 && scheduledDay <= btLeg.start_day
      : scheduledDay >= btLeg.end_day && scheduledDay <= totalDays;
  if (!withinWindow) {
    return false;
  }
  return bt.departure_day === null || scheduledDay === bt.departure_day;
}

function transitHasUserData(tr: InterLegTransitDto): boolean {
  return (
    tr.status === "SPECIFIED" ||
    (tr.options?.length ?? 0) > 0 ||
    (tr.estimated_minor !== null && tr.estimated_minor !== undefined) ||
    (tr.estimated_duration_minutes !== null && tr.estimated_duration_minutes !== undefined) ||
    Boolean(tr.included_in_main_ticket)
  );
}

export interface OfflineRefinalizeDisplacedHardItem {
  readonly id: string;
  readonly title: string;
  readonly targetKind: string;
  readonly targetId: string;
  readonly kind: "HARD_BOOKING" | "HARD_SCHEDULE_ITEM";
}

export interface OfflineRefinalizeImpactPreview {
  readonly isExactRestore: boolean;
  readonly displacedHardBookings: readonly OfflineRefinalizeDisplacedHardItem[];
  readonly displacedHardBookingIds: readonly string[];
  readonly displacedHardScheduleItemIds: readonly string[];
  readonly displacedSoftBookingIds: readonly string[];
  readonly unscheduledItemIds: readonly string[];
  readonly displacedTransitIds: readonly string[];
  readonly displacedDayTripIds: readonly string[];
}

function parseWireRefinalizeDecisions(raw: unknown): Map<string, string> {
  const result = new Map<string, string>();
  if (raw === null || raw === undefined) {
    return result;
  }
  const actionsRaw =
    Array.isArray(raw)
      ? raw
      : typeof raw === "object" && !Array.isArray(raw)
        ? (raw as Record<string, unknown>).hard_booking_actions
        : null;
  if (Array.isArray(actionsRaw)) {
    for (const entry of actionsRaw) {
      if (
        Array.isArray(entry) &&
        entry.length === 2 &&
        typeof entry[0] === "string" &&
        typeof entry[1] === "string" &&
        entry[0].trim().length > 0 &&
        entry[1].trim().length > 0
      ) {
        result.set(entry[0].trim(), entry[1].trim());
      }
    }
  } else if (actionsRaw && typeof actionsRaw === "object" && !Array.isArray(actionsRaw)) {
    for (const [k, v] of Object.entries(actionsRaw as Record<string, unknown>)) {
      if (typeof v === "string" && k.trim().length > 0 && v.trim().length > 0) {
        result.set(k.trim(), v.trim());
      }
    }
  }
  return result;
}

function reconcileExistingPlanDetailsForFinalize(params: {
  readonly existingDomain: TripPlanDto;
  readonly existingPlanWire: Readonly<Record<string, unknown>>;
  readonly legs: readonly {
    readonly leg_key: string;
    readonly city_code: string;
    readonly country_code: string;
    readonly start_day: number;
    readonly end_day: number;
  }[];
  readonly transits: readonly {
    readonly transit_key: string;
    readonly from_leg_key: string;
    readonly to_leg_key: string;
    readonly departure_day: number | null;
  }[];
  readonly boundaryTransits: readonly Record<string, unknown>[];
  readonly dayTrips: readonly {
    readonly day_trip_key: string;
    readonly base_leg_key: string;
    readonly city_code: string;
    readonly country_code: string;
    readonly scheduled_day: number | null;
  }[];
  readonly newStartBoundary: BoundaryPointDto | null;
  readonly newEndBoundary: BoundaryPointDto | null;
  readonly totalDays: number;
  readonly decisionsMap: ReadonlyMap<string, string>;
  readonly enforceDecisions: boolean;
}): {
  readonly bookings: BookingRecordDto[];
  readonly scheduleItems: ScheduleItemRecordDto[];
  readonly wishlistPlaceIds: string[];
  readonly needsReview: Record<string, unknown>[];
  readonly displacedHardBookings: OfflineRefinalizeDisplacedHardItem[];
  readonly displacedHardBookingIds: string[];
  readonly displacedHardScheduleItemIds: string[];
  readonly displacedSoftBookingIds: string[];
  readonly unscheduledItemIds: string[];
  readonly displacedTransitIds: string[];
  readonly displacedDayTripIds: string[];
} {
  const { existingDomain, existingPlanWire, totalDays } = params;
  const legById = new Map(params.legs.map((l) => [l.leg_key, l]));
  const transitById = new Map(params.transits.map((t) => [t.transit_key, t]));
  const boundaryById = new Map(
    params.boundaryTransits.map((bt) => [asString(bt.boundary_key || bt.boundary_transit_id), bt])
  );
  const dayTripById = new Map(params.dayTrips.map((dt) => [dt.day_trip_key, dt]));
  const oldLegById = new Map(existingDomain.legs.map((l) => [l.leg_id, l]));
  const oldTransitById = new Map(existingDomain.inter_leg_transits.map((t) => [t.transit_id, t]));
  const oldBoundaryById = new Map(
    (existingDomain.boundary_transits ?? []).map((bt) => [bt.boundary_transit_id, bt])
  );
  const oldDayTripById = new Map((existingDomain.day_trips ?? []).map((dt) => [dt.day_trip_id, dt]));

  const origNeedsReviewByKey = new Map<string, Record<string, unknown>>();
  for (const rawNr of Array.isArray(existingPlanWire.needs_review)
    ? existingPlanWire.needs_review
    : []) {
    const rec = asRecord(rawNr);
    const key = asString(rec.entry_key || rec.entry_id);
    if (key) {
      origNeedsReviewByKey.set(key, rec);
    }
  }

  const carriedReview: Record<string, unknown>[] = [];
  const existingReviewIds = new Set<string>();
  const appendReview = (entry: {
    readonly entry_key: string;
    readonly source_kind: string;
    readonly source_id: string;
    readonly reason: string;
    readonly original_target_id: string;
  }): void => {
    if (existingReviewIds.has(entry.entry_key)) {
      return;
    }
    existingReviewIds.add(entry.entry_key);
    const prev = origNeedsReviewByKey.get(entry.entry_key);
    carriedReview.push({
      entry_key: entry.entry_key,
      source_kind: entry.source_kind,
      source_id: entry.source_id,
      reason: entry.reason,
      original_target_id: entry.original_target_id,
      resolution_status:
        prev && (prev.resolution_status === "RESOLVED" || prev.resolution_status === "OPEN")
          ? prev.resolution_status
          : "OPEN",
      resolved_at: prev && typeof prev.resolved_at === "string" ? prev.resolved_at : null,
    });
  };
  for (const nr of existingDomain.needs_review ?? []) {
    appendReview({
      entry_key: nr.entry_id,
      source_kind: nr.source_kind,
      source_id: nr.source_id,
      reason: nr.reason,
      original_target_id: nr.original_target_id,
    });
  }

  const carriedWishlist: string[] = [...(existingDomain.wishlist_place_ids ?? [])];
  const wishlistSeen = new Set<string>(carriedWishlist);
  const appendWishlist = (placeId: string | null | undefined): void => {
    if (typeof placeId === "string" && placeId.length > 0 && !wishlistSeen.has(placeId)) {
      wishlistSeen.add(placeId);
      carriedWishlist.push(placeId);
    }
  };

  const isBookingValid = (bk: BookingRecordDto): boolean => {
    if (bk.target_kind === "LEG") {
      const leg = legById.get(bk.target_id);
      if (!leg) return false;
      const oldLeg = oldLegById.get(bk.target_id);
      if (
        oldLeg &&
        !sameRouteDestination(oldLeg.city_code, oldLeg.country_code, leg.city_code, leg.country_code)
      ) {
        return false;
      }
      return (
        bk.scheduled_day === null ||
        bk.scheduled_day === undefined ||
        (bk.scheduled_day >= leg.start_day && bk.scheduled_day <= leg.end_day)
      );
    }
    if (bk.target_kind === "TRANSIT") {
      const tr = transitById.get(bk.target_id);
      if (!tr) return false;
      const oldTr = oldTransitById.get(bk.target_id);
      if (oldTr) {
        if (oldTr.from_leg_id !== tr.from_leg_key || oldTr.to_leg_id !== tr.to_leg_key) {
          return false;
        }
        const oldFrom = oldLegById.get(oldTr.from_leg_id);
        const oldTo = oldLegById.get(oldTr.to_leg_id);
        const newFrom = legById.get(tr.from_leg_key);
        const newTo = legById.get(tr.to_leg_key);
        if (
          !oldFrom ||
          !oldTo ||
          !newFrom ||
          !newTo ||
          !sameRouteDestination(
            oldFrom.city_code,
            oldFrom.country_code,
            newFrom.city_code,
            newFrom.country_code
          ) ||
          !sameRouteDestination(
            oldTo.city_code,
            oldTo.country_code,
            newTo.city_code,
            newTo.country_code
          )
        ) {
          return false;
        }
      }
      return (
        bk.scheduled_day === null ||
        bk.scheduled_day === undefined ||
        tr.departure_day === null ||
        bk.scheduled_day === tr.departure_day
      );
    }
    if (bk.target_kind === "DAY_TRIP") {
      const dt = dayTripById.get(bk.target_id);
      if (!dt) return false;
      const baseLeg = legById.get(dt.base_leg_key);
      if (!baseLeg) return false;
      const oldDt = oldDayTripById.get(bk.target_id);
      if (oldDt) {
        if (
          oldDt.base_leg_id !== dt.base_leg_key ||
          !sameRouteDestination(oldDt.city_code, oldDt.country_code, dt.city_code, dt.country_code)
        ) {
          return false;
        }
        const oldBase = oldLegById.get(oldDt.base_leg_id);
        if (
          oldBase &&
          !sameRouteDestination(
            oldBase.city_code,
            oldBase.country_code,
            baseLeg.city_code,
            baseLeg.country_code
          )
        ) {
          return false;
        }
      }
      if (bk.scheduled_day === null || bk.scheduled_day === undefined) {
        return true;
      }
      return (
        bk.scheduled_day >= baseLeg.start_day &&
        bk.scheduled_day <= baseLeg.end_day &&
        (dt.scheduled_day === null || bk.scheduled_day === dt.scheduled_day)
      );
    }
    const bt = boundaryById.get(bk.target_id);
    if (!bt) return false;
    const btLegKey = asString(bt.leg_key || bt.leg_id);
    const btLeg = legById.get(btLegKey);
    if (!btLeg) return false;
    const btKind = asString(bt.boundary_kind);
    const btFrom = asString(bt.from_location_code);
    const btTo = asString(bt.to_location_code);
    const btDep = asNullableInt(bt.departure_day);
    const oldBt = oldBoundaryById.get(bk.target_id);
    if (oldBt) {
      if (
        oldBt.boundary_kind !== btKind ||
        oldBt.leg_id !== btLegKey ||
        normRouteCode(oldBt.from_location_code) !== normRouteCode(btFrom) ||
        normRouteCode(oldBt.to_location_code) !== normRouteCode(btTo)
      ) {
        return false;
      }
      const oldBtLeg = oldLegById.get(oldBt.leg_id);
      if (
        oldBtLeg &&
        !sameRouteDestination(
          oldBtLeg.city_code,
          oldBtLeg.country_code,
          btLeg.city_code,
          btLeg.country_code
        )
      ) {
        return false;
      }
      if (
        btKind === "START" &&
        !sameBoundaryPoint(existingDomain.start_boundary ?? null, params.newStartBoundary)
      ) {
        return false;
      }
      if (
        btKind === "END" &&
        !sameBoundaryPoint(existingDomain.end_boundary ?? null, params.newEndBoundary)
      ) {
        return false;
      }
    }
    return (
      bk.scheduled_day === null ||
      bk.scheduled_day === undefined ||
      isBoundaryBookingDayValidForFinalize(
        { boundary_kind: btKind, departure_day: btDep },
        btLeg,
        bk.scheduled_day,
        totalDays
      )
    );
  };

  const { decisionsMap, enforceDecisions } = params;
  const carriedBookings: BookingRecordDto[] = [];
  const displacedBookingIds = new Set<string>();
  const displacedHardBookingIds = new Set<string>();
  const displacedHardBookingList: string[] = [];
  const displacedSoftBookingList: string[] = [];
  const displacedHardItemsForUi: OfflineRefinalizeDisplacedHardItem[] = [];

  for (const bk of existingDomain.bookings ?? []) {
    if (bk.status === "NEEDS_REVIEW" || isBookingValid(bk)) {
      carriedBookings.push(bk);
      continue;
    }
    displacedBookingIds.add(bk.booking_id);
    if (bk.is_hard_booking) {
      displacedHardBookingIds.add(bk.booking_id);
      displacedHardBookingList.push(bk.booking_id);
      displacedHardItemsForUi.push({
        id: bk.booking_id,
        title: bk.title || bk.booking_id,
        targetKind: bk.target_kind,
        targetId: bk.target_id,
        kind: "HARD_BOOKING",
      });
      if (enforceDecisions) {
        const action = decisionsMap.get(bk.booking_id);
        if (!action) {
          throw new RouteDomainErrorTs(
            "HARD_BOOKING_DECISION_REQUIRED",
            `HardBooking ${bk.booking_id} requires an explicit disposition.`
          );
        }
        if (action === "CANCEL_OPERATION") {
          throw new RouteDomainErrorTs(
            "OPERATION_CANCELLED_BY_HARD_BOOKING_DECISION",
            `Re-finalization cancelled by HardBooking ${bk.booking_id} decision.`
          );
        }
        if (action === "REATTACH_IF_VALID") {
          throw new RouteDomainErrorTs(
            "HARD_BOOKING_REATTACH_INVALID",
            `HardBooking ${bk.booking_id} target ${bk.target_id} is no longer valid on the updated candidate route.`
          );
        }
        if (action !== "KEEP_IN_NEEDS_REVIEW") {
          throw new RouteDomainErrorTs(
            "INVALID_HARD_BOOKING_ACTION",
            `Unsupported HardBooking action '${action}' for ${bk.booking_id}.`
          );
        }
      }
    } else {
      displacedSoftBookingList.push(bk.booking_id);
    }
    carriedBookings.push({ ...bk, status: "NEEDS_REVIEW" });
    appendReview({
      entry_key: `nr-refinalize-${bk.booking_id}`,
      source_kind: bk.is_hard_booking ? "HARD_BOOKING" : "BOOKING",
      source_id: bk.booking_id,
      reason: "REPLACED_BY_NEW_CANDIDATE_ROUTE",
      original_target_id: bk.target_id,
    });
  }

  const carriedItems: ScheduleItemRecordDto[] = [];
  const displacedHardScheduleItemList: string[] = [];
  const unscheduledItemList: string[] = [];
  for (const it of existingDomain.schedule_items ?? []) {
    if (it.status === "NEEDS_REVIEW") {
      carriedItems.push(it);
      continue;
    }
    if (it.status === "UNSCHEDULED") {
      const newLegId = it.leg_id && legById.has(it.leg_id) ? it.leg_id : null;
      const newDtId = it.day_trip_id && dayTripById.has(it.day_trip_id) ? it.day_trip_id : null;
      if ((it.leg_id && newLegId === null) || (it.day_trip_id && newDtId === null)) {
        appendWishlist(asNullableString((it as unknown as Record<string, unknown>).place_id));
      }
      carriedItems.push({ ...it, leg_id: newLegId, day_trip_id: newDtId });
      continue;
    }

    let legOk = it.leg_id === null || it.leg_id === undefined || legById.has(it.leg_id);
    if (legOk && it.leg_id) {
      const oldItLeg = oldLegById.get(it.leg_id);
      const newItLeg = legById.get(it.leg_id)!;
      if (
        oldItLeg &&
        !sameRouteDestination(
          oldItLeg.city_code,
          oldItLeg.country_code,
          newItLeg.city_code,
          newItLeg.country_code
        )
      ) {
        legOk = false;
      }
    }
    let dtOk =
      it.day_trip_id === null || it.day_trip_id === undefined || dayTripById.has(it.day_trip_id);
    if (dtOk && it.day_trip_id) {
      const oldItDt = oldDayTripById.get(it.day_trip_id);
      const newItDt = dayTripById.get(it.day_trip_id)!;
      if (
        oldItDt &&
        (oldItDt.base_leg_id !== newItDt.base_leg_key ||
          !sameRouteDestination(
            oldItDt.city_code,
            oldItDt.country_code,
            newItDt.city_code,
            newItDt.country_code
          ))
      ) {
        dtOk = false;
      }
    }
    let dayOk = true;
    if (legOk && it.leg_id && it.day_index !== null && it.day_index !== undefined) {
      const targetLeg = legById.get(it.leg_id)!;
      dayOk = it.day_index >= targetLeg.start_day && it.day_index <= targetLeg.end_day;
    }
    if (dayOk && dtOk && it.day_trip_id && it.day_index !== null && it.day_index !== undefined) {
      const targetDt = dayTripById.get(it.day_trip_id)!;
      const dtBaseLeg = legById.get(targetDt.base_leg_key);
      if (
        !dtBaseLeg ||
        it.day_index < dtBaseLeg.start_day ||
        it.day_index > dtBaseLeg.end_day ||
        (targetDt.scheduled_day !== null && it.day_index !== targetDt.scheduled_day)
      ) {
        dayOk = false;
      }
    }
    const linkedBookingOk =
      it.booking_id === null ||
      it.booking_id === undefined ||
      !displacedBookingIds.has(it.booking_id);

    if (legOk && dtOk && dayOk && linkedBookingOk) {
      carriedItems.push(it);
      continue;
    }

    if (it.fixity === "HARD_BOOKING") {
      displacedHardScheduleItemList.push(it.item_id);
      const linkedAlreadyHandled = Boolean(
        it.booking_id && displacedHardBookingIds.has(it.booking_id)
      );
      if (!linkedAlreadyHandled) {
        displacedHardItemsForUi.push({
          id: it.item_id,
          title: it.title || it.item_id,
          targetKind: it.day_trip_id ? "DAY_TRIP" : "LEG",
          targetId: it.leg_id ?? it.day_trip_id ?? "plan",
          kind: "HARD_SCHEDULE_ITEM",
        });
      }
      if (enforceDecisions) {
        const action =
          decisionsMap.get(it.item_id) ??
          (it.booking_id ? decisionsMap.get(it.booking_id) : undefined);
        if (action === "CANCEL_OPERATION") {
          throw new RouteDomainErrorTs(
            "OPERATION_CANCELLED_BY_HARD_BOOKING_DECISION",
            `Re-finalization cancelled by HardBooking item ${it.item_id} decision.`
          );
        }
        if (action === "REATTACH_IF_VALID") {
          throw new RouteDomainErrorTs(
            "HARD_BOOKING_REATTACH_INVALID",
            `HardBooking schedule item ${it.item_id} is no longer valid on the updated candidate route.`
          );
        }
        if (!action && !linkedAlreadyHandled) {
          throw new RouteDomainErrorTs(
            "HARD_BOOKING_DECISION_REQUIRED",
            `HardBooking schedule item ${it.item_id} requires an explicit disposition.`
          );
        }
        if (action && action !== "KEEP_IN_NEEDS_REVIEW") {
          throw new RouteDomainErrorTs(
            "INVALID_HARD_BOOKING_ACTION",
            `Unsupported HardBooking action '${action}' for schedule item ${it.item_id}.`
          );
        }
      }
      carriedItems.push({ ...it, status: "NEEDS_REVIEW" });
      appendReview({
        entry_key: `nr-refinalize-item-${it.item_id}`,
        source_kind: "SCHEDULE_ITEM",
        source_id: it.item_id,
        reason: "REPLACED_BY_NEW_CANDIDATE_ROUTE",
        original_target_id: it.leg_id ?? it.day_trip_id ?? "plan",
      });
    } else {
      unscheduledItemList.push(it.item_id);
      const newLegId = legOk && it.leg_id && legById.has(it.leg_id) ? it.leg_id : null;
      const newDtId = dtOk && it.day_trip_id && dayTripById.has(it.day_trip_id) ? it.day_trip_id : null;
      carriedItems.push({
        ...it,
        status: "UNSCHEDULED",
        day_index: null,
        leg_id: newLegId,
        day_trip_id: newDtId,
      });
      if (!legOk || !dtOk) {
        appendWishlist(asNullableString((it as unknown as Record<string, unknown>).place_id));
        appendReview({
          entry_key: `nr-refinalize-item-${it.item_id}`,
          source_kind: "SCHEDULE_ITEM",
          source_id: it.item_id,
          reason: "REPLACED_BY_NEW_CANDIDATE_ROUTE",
          original_target_id: it.leg_id ?? it.day_trip_id ?? "plan",
        });
      }
    }
  }

  const displacedTransitList: string[] = [];
  for (const oldTr of existingDomain.inter_leg_transits) {
    if (!transitById.has(oldTr.transit_id) && transitHasUserData(oldTr)) {
      displacedTransitList.push(oldTr.transit_id);
      appendReview({
        entry_key: `nr-refinalize-transit-${oldTr.transit_id}`,
        source_kind: "TRANSIT",
        source_id: oldTr.transit_id,
        reason: "REPLACED_BY_NEW_CANDIDATE_ROUTE",
        original_target_id: `${oldTr.from_leg_id}->${oldTr.to_leg_id}`,
      });
    }
  }

  const displacedDayTripList: string[] = [];
  for (const oldDt of existingDomain.day_trips ?? []) {
    if (!dayTripById.has(oldDt.day_trip_id)) {
      displacedDayTripList.push(oldDt.day_trip_id);
      for (const pid of oldDt.place_ids ?? []) {
        appendWishlist(pid);
      }
      appendReview({
        entry_key: `nr-refinalize-dt-${oldDt.day_trip_id}`,
        source_kind: "DAY_TRIP",
        source_id: oldDt.day_trip_id,
        reason: "REPLACED_BY_NEW_CANDIDATE_ROUTE",
        original_target_id: oldDt.base_leg_id,
      });
    }
  }

  carriedReview.sort((a, b) => compareCodePoint(asString(a.entry_key), asString(b.entry_key)));
  displacedHardItemsForUi.sort((a, b) => compareCodePoint(a.id, b.id));

  return {
    bookings: carriedBookings,
    scheduleItems: carriedItems,
    wishlistPlaceIds: carriedWishlist,
    needsReview: carriedReview,
    displacedHardBookings: displacedHardItemsForUi,
    displacedHardBookingIds: [...displacedHardBookingList].sort(compareCodePoint),
    displacedHardScheduleItemIds: [...displacedHardScheduleItemList].sort(compareCodePoint),
    displacedSoftBookingIds: [...displacedSoftBookingList].sort(compareCodePoint),
    unscheduledItemIds: [...unscheduledItemList].sort(compareCodePoint),
    displacedTransitIds: [...displacedTransitList].sort(compareCodePoint),
    displacedDayTripIds: [...displacedDayTripList].sort(compareCodePoint),
  };
}

/**
 * Mirrors backend `finalize_candidate_route` / `start_planning_from_known_route` +
 * `_build_reconciled_plan_topology` + `_reconcile_existing_plan_details` +
 * `build_boundary_transits` + `StoredTripPlan.to_sync_dto()` so offline finalized and
 * re-finalized plans use exact server leg/transit/boundary/day-trip identities,
 * reconciled bookings/schedule_items/needs_review/wishlist, overnight day ranges,
 * boundaries, pruned `materialized_events`, and `day_budget_contexts`.
 */
export function projectOfflineFinalizedPlanWire(params: {
  readonly planId: string;
  readonly tripId: string;
  readonly scopeId: string;
  readonly sourceRouteId: string | null;
  readonly routeWire: Readonly<Record<string, unknown>>;
  readonly tripCurrency: string;
  readonly existingPlanWire?: Readonly<Record<string, unknown>> | null;
  readonly decisions?: unknown;
  readonly enforceDecisions?: boolean;
}): OfflineFinalizedPlanProjection {
  const domainRoute = wireCandidateRouteToDomain(params.routeWire, params.tripCurrency);
  const existingDomain = params.existingPlanWire
    ? wireTripPlanToDomain(params.existingPlanWire, "PLANNING")
    : null;

  // Build existing leg -> source_stop_key map upfront for both exact-restore and reconciliation
  const existingSourceStopByLegKey = new Map<string, string>();
  if (params.existingPlanWire && Array.isArray(params.existingPlanWire.legs)) {
    for (const rawLeg of params.existingPlanWire.legs) {
      const rec = asRecord(rawLeg);
      const lk = asString(rec.leg_key || rec.leg_id);
      const sk = asString(rec.source_stop_key || rec.source_stop_id);
      if (lk && sk) {
        existingSourceStopByLegKey.set(lk, sk);
      }
    }
  }

  // BR-ST04 / AC-ST10: Restore unchanged existing plan at identical revision when route matches
  const routeSourcePlanRevId = asNullableString(params.routeWire.source_plan_revision_id);
  const existingPlanRevId =
    asNullableString(params.existingPlanWire?.plan_revision_id) ??
    (existingDomain ? `${existingDomain.plan_id}-rev-${existingDomain.plan_revision}` : null);
  if (
    existingDomain &&
    params.existingPlanWire &&
    routeSourcePlanRevId !== null &&
    existingPlanRevId !== null &&
    routeSourcePlanRevId === existingPlanRevId &&
    routeMatchesExistingPlanExactly(
      domainRoute,
      existingDomain,
      params.existingPlanWire,
      existingSourceStopByLegKey
    )
  ) {
    const stopToLegKey = new Map<string, string>();
    for (const leg of existingDomain.legs) {
      const sk = existingSourceStopByLegKey.get(leg.leg_id) ?? leg.leg_id;
      stopToLegKey.set(sk, leg.leg_id);
      stopToLegKey.set(leg.leg_id, leg.leg_id);
    }
    const transitToPlanKey = new Map<string, string>();
    for (const tr of domainRoute.transits) {
      const fromLeg = stopToLegKey.get(tr.from_stop_id) ?? tr.from_stop_id;
      const toLeg = stopToLegKey.get(tr.to_stop_id) ?? tr.to_stop_id;
      const matched = existingDomain.inter_leg_transits.find(
        (et) => et.from_leg_id === fromLeg && et.to_leg_id === toLeg
      );
      if (matched) {
        transitToPlanKey.set(tr.transit_id, matched.transit_id);
      }
    }
    const dayTripToPlanKey = new Map<string, string>();
    for (const dt of domainRoute.day_trips) {
      const baseLeg = stopToLegKey.get(dt.base_stop_id) ?? dt.base_stop_id;
      const matched = (existingDomain.day_trips ?? []).find(
        (edt) =>
          edt.base_leg_id === baseLeg &&
          sameRouteDestination(edt.city_code, edt.country_code, dt.city_code, dt.country_code)
      );
      if (matched) {
        dayTripToPlanKey.set(dt.day_trip_id, matched.day_trip_id);
      }
    }
    return {
      wirePlan: { ...params.existingPlanWire },
      stopToLegKey,
      transitToPlanKey,
      dayTripToPlanKey,
      isExactRestore: true,
      refinalizeImpact: {
        isExactRestore: true,
        displacedHardBookings: [],
        displacedHardBookingIds: [],
        displacedHardScheduleItemIds: [],
        displacedSoftBookingIds: [],
        unscheduledItemIds: [],
        displacedTransitIds: [],
        displacedDayTripIds: [],
      },
    };
  }

  // 1. Exact _derive_leg_day_ranges with overnight_nights allocation
  const overnightByPair = new Map<string, number>();
  for (const tr of domainRoute.transits) {
    overnightByPair.set(`${tr.from_stop_id}->${tr.to_stop_id}`, Math.max(0, tr.overnight_nights));
  }
  const ranges = new Map<string, readonly [number, number]>();
  let cursor = 1;
  for (let idx = 0; idx < domainRoute.main_stops.length; idx += 1) {
    const stop = domainRoute.main_stops[idx]!;
    const nights = Math.max(0, stop.nights);
    const startDay = cursor;
    const endDay = startDay + nights;
    ranges.set(stop.stop_id, [startDay, endDay]);
    cursor = endDay;
    if (idx < domainRoute.main_stops.length - 1) {
      const nextStop = domainRoute.main_stops[idx + 1]!;
      cursor += overnightByPair.get(`${stop.stop_id}->${nextStop.stop_id}`) ?? 0;
    }
  }

  // 2. Leg keys (`leg-${stop_id}` on fresh finalize; semantic reconciliation on refinalize)
  const usedLegIds = new Set<string>();
  if (existingDomain) {
    for (const oldLeg of existingDomain.legs) {
      usedLegIds.add(oldLeg.leg_id);
    }
    for (const bk of existingDomain.bookings ?? []) {
      if (bk.target_kind === "LEG") {
        usedLegIds.add(bk.target_id);
      }
    }
    for (const it of existingDomain.schedule_items ?? []) {
      if (it.leg_id) {
        usedLegIds.add(it.leg_id);
      }
    }
  }
  const claimedOldLegs = new Set<string>();
  const stopToLegKey = new Map<string, string>();
  for (const stop of domainRoute.main_stops) {
    let matchedLegId: string | null = null;
    if (existingDomain) {
      for (const oldLeg of existingDomain.legs) {
        if (claimedOldLegs.has(oldLeg.leg_id)) {
          continue;
        }
        if (
          !sameRouteDestination(
            oldLeg.city_code,
            oldLeg.country_code,
            stop.city_code,
            stop.country_code
          )
        ) {
          continue;
        }
        const oldSourceStopId = existingSourceStopByLegKey.get(oldLeg.leg_id) ?? null;
        if (
          stop.stop_id === oldSourceStopId ||
          stop.stop_id === oldLeg.leg_id ||
          `leg-${stop.stop_id}` === oldLeg.leg_id
        ) {
          matchedLegId = oldLeg.leg_id;
          break;
        }
      }
    }
    if (matchedLegId !== null) {
      claimedOldLegs.add(matchedLegId);
      usedLegIds.add(matchedLegId);
      stopToLegKey.set(stop.stop_id, matchedLegId);
    } else {
      stopToLegKey.set(stop.stop_id, allocateUniqueId(`leg-${stop.stop_id}`, usedLegIds));
    }
  }

  const legs = domainRoute.main_stops.map((stop, idx) => {
    const legKey = stopToLegKey.get(stop.stop_id)!;
    const [startDay, endDay] = ranges.get(stop.stop_id) ?? [1, 1 + Math.max(0, stop.nights)];
    return {
      leg_key: legKey,
      position: idx,
      city_code: stop.city_code,
      country_code: stop.country_code,
      timezone: stop.timezone,
      start_day: startDay,
      end_day: endDay,
      nights: stop.nights,
      requires_lodging: stop.nights > 0,
      started: false,
      estimated_minor: stop.estimated_minor,
      source_stop_key: stop.stop_id,
    };
  });
  const legByKey = new Map(legs.map((l) => [l.leg_key, l]));
  const oldLegById = new Map((existingDomain?.legs ?? []).map((l) => [l.leg_id, l]));

  // 3. Inter-leg transits (`ilt-${transit_id}` + `departure_day = ranges[from_stop_id][1]`)
  const oldTransitByPair = new Map<string, InterLegTransitDto>();
  const usedTransitIds = new Set<string>();
  if (existingDomain) {
    for (const tr of existingDomain.inter_leg_transits) {
      oldTransitByPair.set(`${tr.from_leg_id}->${tr.to_leg_id}`, tr);
      usedTransitIds.add(tr.transit_id);
    }
    for (const bk of existingDomain.bookings ?? []) {
      if (bk.target_kind === "TRANSIT") {
        usedTransitIds.add(bk.target_id);
      }
    }
  }
  const claimedOldTransits = new Set<string>();
  const transitToPlanKey = new Map<string, string>();
  const sourceTransits =
    domainRoute.transits.length > 0
      ? domainRoute.transits
      : domainRoute.main_stops.slice(0, -1).map((fromStop, idx) => {
          const toStop = domainRoute.main_stops[idx + 1]!;
          return {
            transit_id: `tr-${idx + 1}`,
            from_stop_id: fromStop.stop_id,
            to_stop_id: toStop.stop_id,
            status: "UNSPECIFIED" as TransitStatus,
            options: [] as readonly TransitOptionDto[],
            selected_option_id: null,
            estimated_minor: null,
            estimated_duration_minutes: null,
            overnight_kind: "NONE" as OvernightKind,
            overnight_nights: 0,
            included_in_main_ticket: false,
          };
        });

  const interLegTransits = sourceTransits.map((tr, idx) => {
    const fromLegKey = stopToLegKey.get(tr.from_stop_id) ?? `leg-${tr.from_stop_id}`;
    const toLegKey = stopToLegKey.get(tr.to_stop_id) ?? `leg-${tr.to_stop_id}`;
    const oldTr = oldTransitByPair.get(`${fromLegKey}->${toLegKey}`);
    const oldFrom = oldLegById.get(fromLegKey);
    const oldTo = oldLegById.get(toLegKey);
    const newFrom = legByKey.get(fromLegKey);
    const newTo = legByKey.get(toLegKey);
    let transitKey: string;
    let depMin: number | null = null;
    if (
      oldTr &&
      !claimedOldTransits.has(oldTr.transit_id) &&
      oldFrom &&
      oldTo &&
      newFrom &&
      newTo &&
      sameRouteDestination(oldFrom.city_code, oldFrom.country_code, newFrom.city_code, newFrom.country_code) &&
      sameRouteDestination(oldTo.city_code, oldTo.country_code, newTo.city_code, newTo.country_code)
    ) {
      transitKey = oldTr.transit_id;
      claimedOldTransits.add(transitKey);
      usedTransitIds.add(transitKey);
      depMin = oldTr.departure_minute_of_day ?? null;
    } else {
      transitKey = allocateUniqueId(`ilt-${tr.transit_id}`, usedTransitIds);
    }
    transitToPlanKey.set(tr.transit_id, transitKey);
    const fromRange = ranges.get(tr.from_stop_id);
    return {
      transit_key: transitKey,
      position: idx,
      from_leg_key: fromLegKey,
      to_leg_key: toLegKey,
      status: tr.status,
      options: tr.options,
      selected_option_id: tr.selected_option_id,
      overnight_kind: tr.overnight_kind,
      overnight_nights: tr.overnight_nights,
      departure_day: fromRange ? fromRange[1] : null,
      departure_minute_of_day: depMin,
      started: false,
      estimated_minor: tr.estimated_minor,
      estimated_duration_minutes: tr.estimated_duration_minutes,
      included_in_main_ticket: tr.included_in_main_ticket,
    };
  });

  // 4. Day-trips (`dt-${day_trip_id}` + `base_leg_key = stopToLegKey[base_stop_id]`)
  const usedDtIds = new Set<string>();
  if (existingDomain) {
    for (const oldDt of existingDomain.day_trips ?? []) {
      usedDtIds.add(oldDt.day_trip_id);
    }
    for (const bk of existingDomain.bookings ?? []) {
      if (bk.target_kind === "DAY_TRIP") {
        usedDtIds.add(bk.target_id);
      }
    }
    for (const it of existingDomain.schedule_items ?? []) {
      if (it.day_trip_id) {
        usedDtIds.add(it.day_trip_id);
      }
    }
  }
  const claimedOldDts = new Set<string>();
  const dayTripToPlanKey = new Map<string, string>();
  const dayTrips = domainRoute.day_trips.map((dt) => {
    const baseLegKey = stopToLegKey.get(dt.base_stop_id) ?? `leg-${dt.base_stop_id}`;
    const baseLeg = legByKey.get(baseLegKey);
    let matchedOld: DayTripDestinationDto | null = null;
    if (existingDomain) {
      const candidates = (existingDomain.day_trips ?? []).filter(
        (oldDt) =>
          !claimedOldDts.has(oldDt.day_trip_id) &&
          oldDt.base_leg_id === baseLegKey &&
          sameRouteDestination(oldDt.city_code, oldDt.country_code, dt.city_code, dt.country_code)
      );
      matchedOld =
        candidates.find(
          (oldDt) =>
            dt.day_trip_id === oldDt.day_trip_id ||
            dt.day_trip_id === `from-${oldDt.day_trip_id}` ||
            `dt-${dt.day_trip_id}` === oldDt.day_trip_id
        ) ??
        candidates[0] ??
        null;
    }
    if (matchedOld) {
      claimedOldDts.add(matchedOld.day_trip_id);
      usedDtIds.add(matchedOld.day_trip_id);
      dayTripToPlanKey.set(dt.day_trip_id, matchedOld.day_trip_id);
      const oldSchedDay = matchedOld.scheduled_day ?? null;
      const preservedDay =
        oldSchedDay !== null &&
        baseLeg &&
        oldSchedDay >= baseLeg.start_day &&
        oldSchedDay <= baseLeg.end_day
          ? oldSchedDay
          : null;
      return {
        day_trip_key: matchedOld.day_trip_id,
        base_leg_key: baseLegKey,
        city_code: dt.city_code,
        country_code: dt.country_code,
        scheduled_day: preservedDay,
        return_minute_of_day: preservedDay !== null ? (matchedOld.return_minute_of_day ?? null) : null,
        place_ids: [...(matchedOld.place_ids ?? [])],
        estimated_minor: dt.estimated_minor,
        notes: dt.notes,
      };
    }
    const dtKey = allocateUniqueId(`dt-${dt.day_trip_id}`, usedDtIds);
    dayTripToPlanKey.set(dt.day_trip_id, dtKey);
    return {
      day_trip_key: dtKey,
      base_leg_key: baseLegKey,
      city_code: dt.city_code,
      country_code: dt.country_code,
      scheduled_day: null,
      return_minute_of_day: null,
      place_ids: [] as string[],
      estimated_minor: dt.estimated_minor,
      notes: dt.notes,
    };
  });

  dayTrips.sort((a, b) => compareCodePoint(a.day_trip_key, b.day_trip_key));

  // 5. Boundary transits (`build_boundary_transits`: `bt-start-${firstLeg}` / `bt-end-${lastLeg}`)
  const usedBtIds = new Set<string>();
  const reusableBoundaries = new Map<"START" | "END", TripBoundaryTransitDto>();
  if (existingDomain) {
    for (const bt of existingDomain.boundary_transits ?? []) {
      usedBtIds.add(bt.boundary_transit_id);
      if (
        bt.boundary_kind === "START" &&
        sameBoundaryPoint(
          existingDomain.start_boundary ?? null,
          domainRoute.start_boundary ?? null
        )
      ) {
        reusableBoundaries.set("START", bt);
      } else if (
        bt.boundary_kind === "END" &&
        sameBoundaryPoint(existingDomain.end_boundary ?? null, domainRoute.end_boundary ?? null)
      ) {
        reusableBoundaries.set("END", bt);
      }
    }
    for (const bk of existingDomain.bookings ?? []) {
      if (bk.target_kind === "BOUNDARY_TRANSIT") {
        usedBtIds.add(bk.target_id);
      }
    }
  }
  const boundaryTransits: Record<string, unknown>[] = [];
  const totalDays = Math.max(domainRoute.total_days, cursor);
  if (
    legs.length > 0 &&
    domainRoute.start_boundary !== null &&
    domainRoute.start_boundary !== undefined &&
    normRouteCode(domainRoute.start_boundary.location_code) !== normRouteCode(legs[0]!.city_code)
  ) {
    const firstLeg = legs[0]!;
    const prev = reusableBoundaries.get("START");
    if (
      prev &&
      normRouteCode(prev.from_location_code) === normRouteCode(domainRoute.start_boundary.location_code) &&
      normRouteCode(prev.to_location_code) === normRouteCode(firstLeg.city_code) &&
      prev.leg_id === firstLeg.leg_key
    ) {
      const prevDep = prev.departure_day ?? null;
      boundaryTransits.push({
        boundary_key: prev.boundary_transit_id,
        boundary_kind: "START",
        from_location_code: prev.from_location_code,
        to_location_code: prev.to_location_code,
        leg_key: prev.leg_id,
        status: prev.status,
        options: [],
        selected_option_id: null,
        departure_day: prevDep !== null && prevDep > firstLeg.start_day ? firstLeg.start_day : prevDep,
      });
    } else {
      const btKey = allocateUniqueId(`bt-start-${firstLeg.leg_key}`, usedBtIds);
      boundaryTransits.push({
        boundary_key: btKey,
        boundary_kind: "START",
        from_location_code: domainRoute.start_boundary.location_code,
        to_location_code: firstLeg.city_code,
        leg_key: firstLeg.leg_key,
        status: "UNSPECIFIED",
        options: [],
        selected_option_id: null,
        departure_day: null,
      });
    }
  }
  if (
    legs.length > 0 &&
    domainRoute.end_boundary !== null &&
    domainRoute.end_boundary !== undefined &&
    normRouteCode(domainRoute.end_boundary.location_code) !==
      normRouteCode(legs[legs.length - 1]!.city_code)
  ) {
    const lastLeg = legs[legs.length - 1]!;
    const prev = reusableBoundaries.get("END");
    if (
      prev &&
      normRouteCode(prev.from_location_code) === normRouteCode(lastLeg.city_code) &&
      normRouteCode(prev.to_location_code) === normRouteCode(domainRoute.end_boundary.location_code) &&
      prev.leg_id === lastLeg.leg_key
    ) {
      const prevDep = prev.departure_day ?? null;
      const clampedDep =
        prevDep !== null && (prevDep < lastLeg.end_day || prevDep > totalDays)
          ? Math.max(lastLeg.end_day, Math.min(prevDep, totalDays))
          : prevDep;
      boundaryTransits.push({
        boundary_key: prev.boundary_transit_id,
        boundary_kind: "END",
        from_location_code: prev.from_location_code,
        to_location_code: prev.to_location_code,
        leg_key: prev.leg_id,
        status: prev.status,
        options: [],
        selected_option_id: null,
        departure_day: clampedDep,
      });
    } else {
      const btKey = allocateUniqueId(`bt-end-${lastLeg.leg_key}`, usedBtIds);
      boundaryTransits.push({
        boundary_key: btKey,
        boundary_kind: "END",
        from_location_code: lastLeg.city_code,
        to_location_code: domainRoute.end_boundary.location_code,
        leg_key: lastLeg.leg_key,
        status: "UNSPECIFIED",
        options: [],
        selected_option_id: null,
        departure_day: null,
      });
    }
  }
  boundaryTransits.sort((a, b) =>
    String(a.boundary_kind).localeCompare(String(b.boundary_kind))
  );

  // 6. Sorted `day_budget_contexts` (exact `StoredTripPlan.to_sync_dto()` format `[[day, stopKey]]`)
  const sortedDayBudgetContexts = [...domainRoute.day_budget_contexts]
    .sort((a, b) => (a[0] !== b[0] ? a[0] - b[0] : a[1].localeCompare(b[1])))
    .map(([day, stopId]) => [day, stopId]);

  const decisionsMap = parseWireRefinalizeDecisions(params.decisions);
  const enforceDecisions = params.enforceDecisions ?? true;

  const reconciledDetails =
    existingDomain && params.existingPlanWire
      ? reconcileExistingPlanDetailsForFinalize({
          existingDomain,
          existingPlanWire: params.existingPlanWire,
          legs,
          transits: interLegTransits,
          boundaryTransits,
          dayTrips,
          newStartBoundary: domainRoute.start_boundary ?? null,
          newEndBoundary: domainRoute.end_boundary ?? null,
          totalDays,
          decisionsMap,
          enforceDecisions,
        })
      : {
          bookings: [] as BookingRecordDto[],
          scheduleItems: [] as ScheduleItemRecordDto[],
          wishlistPlaceIds: [] as string[],
          needsReview: [] as Record<string, unknown>[],
          displacedHardBookings: [] as OfflineRefinalizeDisplacedHardItem[],
          displacedHardBookingIds: [] as string[],
          displacedHardScheduleItemIds: [] as string[],
          displacedSoftBookingIds: [] as string[],
          unscheduledItemIds: [] as string[],
          displacedTransitIds: [] as string[],
          displacedDayTripIds: [] as string[],
        };

  const nextRev = existingDomain ? existingDomain.plan_revision + 1 : 1;
  const wirePlan: Record<string, unknown> = {
    id: params.planId,
    trip_id: params.tripId,
    scope_id: params.scopeId,
    source_candidate_route_id: params.sourceRouteId,
    plan_revision: nextRev,
    plan_revision_id: `${params.planId}-rev-${nextRev}`,
    rule_set_version: ROUTE_RULE_SET_VERSION,
    total_days: totalDays,
    expected_travelers: domainRoute.expected_travelers,
    start_boundary: domainRoute.start_boundary,
    end_boundary: domainRoute.end_boundary,
    day_budget_contexts: sortedDayBudgetContexts,
    legs,
    inter_leg_transits: interLegTransits,
    boundary_transits: boundaryTransits,
    day_trips: dayTrips,
    bookings: reconciledDetails.bookings,
    schedule_items: reconciledDetails.scheduleItems,
    needs_review: reconciledDetails.needsReview,
    wishlist_place_ids: reconciledDetails.wishlistPlaceIds,
    materialized_events:
      existingDomain && Array.isArray(params.existingPlanWire?.materialized_events)
        ? params.existingPlanWire.materialized_events
        : [],
  };

  if (existingDomain && Array.isArray(wirePlan.materialized_events)) {
    wirePlan.materialized_events = pruneStaleMaterializedEventsTs(wirePlan);
  }

  return {
    wirePlan,
    stopToLegKey,
    transitToPlanKey,
    dayTripToPlanKey,
    isExactRestore: false,
    refinalizeImpact: {
      isExactRestore: false,
      displacedHardBookings: reconciledDetails.displacedHardBookings,
      displacedHardBookingIds: reconciledDetails.displacedHardBookingIds,
      displacedHardScheduleItemIds: reconciledDetails.displacedHardScheduleItemIds,
      displacedSoftBookingIds: reconciledDetails.displacedSoftBookingIds,
      unscheduledItemIds: reconciledDetails.unscheduledItemIds,
      displacedTransitIds: reconciledDetails.displacedTransitIds,
      displacedDayTripIds: reconciledDetails.displacedDayTripIds,
    },
  };
}

/**
 * Pure Phase-1 preview mirroring backend `preview_refinalize_candidate_route`: reports whether
 * finalizing `routeWire` onto `existingPlanWire` is an exact restore and lists every displaced
 * HardBooking / standalone HARD_BOOKING schedule item that requires an explicit disposition.
 */
export function previewOfflineRefinalizePlanWire(params: {
  readonly routeWire: Readonly<Record<string, unknown>>;
  readonly tripCurrency: string;
  readonly existingPlanWire: Readonly<Record<string, unknown>>;
}): OfflineRefinalizeImpactPreview {
  return projectOfflineFinalizedPlanWire({
    planId: asString(params.existingPlanWire.id, "preview-plan"),
    tripId: asString(params.existingPlanWire.trip_id, "preview-trip"),
    scopeId: asString(params.existingPlanWire.scope_id, "trip:preview"),
    sourceRouteId: asNullableString(params.routeWire.id),
    routeWire: params.routeWire,
    tripCurrency: params.tripCurrency,
    existingPlanWire: params.existingPlanWire,
    enforceDecisions: false,
  }).refinalizeImpact;
}

/**
 * Builds route-to-plan identity maps from an ALREADY-COMMITTED server `TripPlan` wire snapshot
 * (e.g., when a partial pull cached `trip_plan` while `trip_budget` awaits a subsequent page),
 * without re-projecting or incrementing `plan_revision`.
 */
export function deriveCommittedFinalizedPlanProjection(params: {
  readonly committedPlanWire: Readonly<Record<string, unknown>>;
  readonly routeWire: Readonly<Record<string, unknown>>;
  readonly tripCurrency: string;
}): OfflineFinalizedPlanProjection {
  const domainRoute = wireCandidateRouteToDomain(params.routeWire, params.tripCurrency);
  const committedDomain = wireTripPlanToDomain(params.committedPlanWire, "PLANNING");
  const stopToLegKey = new Map<string, string>();
  const rawLegs = Array.isArray(params.committedPlanWire.legs)
    ? params.committedPlanWire.legs.map(asRecord)
    : [];
  for (const leg of rawLegs) {
    const lk = asString(leg.leg_key || leg.leg_id);
    const sk = asString(leg.source_stop_key || leg.source_stop_id);
    if (lk) {
      if (sk) {
        stopToLegKey.set(sk, lk);
      }
      stopToLegKey.set(lk, lk);
    }
  }
  for (let idx = 0; idx < domainRoute.main_stops.length; idx += 1) {
    const stop = domainRoute.main_stops[idx]!;
    if (!stopToLegKey.has(stop.stop_id)) {
      const positionalLeg = committedDomain.legs[idx];
      if (
        positionalLeg &&
        sameRouteDestination(
          positionalLeg.city_code,
          positionalLeg.country_code,
          stop.city_code,
          stop.country_code
        )
      ) {
        stopToLegKey.set(stop.stop_id, positionalLeg.leg_id);
      }
    }
  }

  const transitToPlanKey = new Map<string, string>();
  for (const tr of domainRoute.transits) {
    const fromLeg = stopToLegKey.get(tr.from_stop_id) ?? `leg-${tr.from_stop_id}`;
    const toLeg = stopToLegKey.get(tr.to_stop_id) ?? `leg-${tr.to_stop_id}`;
    const matched = committedDomain.inter_leg_transits.find(
      (ct) => ct.from_leg_id === fromLeg && ct.to_leg_id === toLeg
    );
    if (matched) {
      transitToPlanKey.set(tr.transit_id, matched.transit_id);
    }
  }

  const dayTripToPlanKey = new Map<string, string>();
  for (const dt of domainRoute.day_trips) {
    const baseLeg = stopToLegKey.get(dt.base_stop_id) ?? `leg-${dt.base_stop_id}`;
    const matched = (committedDomain.day_trips ?? []).find(
      (cdt) =>
        cdt.base_leg_id === baseLeg &&
        sameRouteDestination(cdt.city_code, cdt.country_code, dt.city_code, dt.country_code)
    );
    if (matched) {
      dayTripToPlanKey.set(dt.day_trip_id, matched.day_trip_id);
    }
  }

  return {
    wirePlan: { ...params.committedPlanWire },
    stopToLegKey,
    transitToPlanKey,
    dayTripToPlanKey,
    isExactRestore: false,
    refinalizeImpact: {
      isExactRestore: false,
      displacedHardBookings: [],
      displacedHardBookingIds: [],
      displacedHardScheduleItemIds: [],
      displacedSoftBookingIds: [],
      unscheduledItemIds: [],
      displacedTransitIds: [],
      displacedDayTripIds: [],
    },
  };
}

/**
 * Mirrors backend `_build_estimate_items_for_route` + `TRIP_FINALIZE_ROUTE` /
 * `TRIP_START_KNOWN_ROUTE` budget state projection from a `CandidateRoute` wire DTO,
 * deriving exact estimates, FX-converted minor totals, and baseline status (`SET` with
 * computed forecast for standard finalization; `UNSET` with `null` baseline for EC-01.1).
 */
export function projectOfflineFinalizedBudgetWire(params: {
  readonly budgetId: string;
  readonly tripId: string;
  readonly scopeId: string;
  readonly tripCurrency: string;
  readonly routeWire: Readonly<Record<string, unknown>>;
  readonly projectedPlan: OfflineFinalizedPlanProjection;
  readonly isStandardFinalize: boolean;
  readonly existingBudgetWire?: Readonly<Record<string, unknown>> | null;
}): Record<string, unknown> {
  const tripCurrency = params.tripCurrency.trim().toUpperCase() || "USD";
  const expectedTravelers = Math.max(1, asInt(params.routeWire.expected_travelers, 1));
  const travelersBig = BigInt(expectedTravelers);

  const remapSourceRef = (level: string, rawRef: string): string => {
    if (level === "DESTINATION_MAIN_STOP") {
      return params.projectedPlan.stopToLegKey.get(rawRef) ?? rawRef;
    }
    if (level === "INTERNAL_TRANSIT") {
      return params.projectedPlan.transitToPlanKey.get(rawRef) ?? rawRef;
    }
    if (level === "DESTINATION_DAY_TRIP") {
      return params.projectedPlan.dayTripToPlanKey.get(rawRef) ?? rawRef;
    }
    return rawRef;
  };

  const usedKeys = new Set<string>();
  const allocKey = (base: string): string => allocateUniqueId(base, usedKeys);
  const estimates: Record<string, unknown>[] = [];

  const coveredStops = new Set<string>();
  const coveredOverlaps = new Set<string>();
  const coveredTransits = new Set<string>();
  const coveredDayTrips = new Set<string>();

  // 1. Explicit route.cost_lines sorted by line_key with exact FX conversion
  const rawCostLines = Array.isArray(params.routeWire.cost_lines) ? params.routeWire.cost_lines : [];
  const orderedLines = [...rawCostLines]
    .map(asRecord)
    .sort((a, b) => asString(a.line_key).localeCompare(asString(b.line_key)));

  for (const line of orderedLines) {
    const level = asString(line.level, "TRIP_LEVEL");
    const rawSourceRef = asString(line.source_ref_id, "trip");
    const category = asString(line.category, "OTHER");
    const lineKey = asString(line.line_key, "line");
    const included = Boolean(line.included_in_main_ticket);

    if (level === "DESTINATION_MAIN_STOP") {
      if (category === "OVERLAP_LODGING") {
        coveredOverlaps.add(rawSourceRef);
      } else {
        coveredStops.add(rawSourceRef);
      }
    } else if (level === "INTERNAL_TRANSIT") {
      coveredTransits.add(rawSourceRef);
    } else if (level === "DESTINATION_DAY_TRIP") {
      coveredDayTrips.add(rawSourceRef);
    }

    const unitMinorStr = asMinorStrOrNull(line.unit_amount_minor) ?? "0";
    const unitCurrency = asString(line.unit_currency, tripCurrency).trim().toUpperCase() || tripCurrency;
    const unitBasis = asString(line.unit_basis, "GROUP_FLAT") as UnitBasis;
    const daysApplied = Math.max(1, asInt(line.days_applied, 1));
    const nightsApplied = Math.max(0, asInt(line.nights_applied, 0));
    const roomCapacity = Math.max(1, asInt(line.room_capacity, 2));
    const vehicleCapacity = Math.max(1, asInt(line.vehicle_capacity, 4));
    const tripsCount = Math.max(1, asInt(line.trips_count, 1));

    let multiplier = 1n;
    switch (unitBasis) {
      case "GROUP_FLAT":
        multiplier = 1n;
        break;
      case "PER_PERSON":
        multiplier = travelersBig;
        break;
      case "PER_PERSON_PER_DAY":
        multiplier = travelersBig * BigInt(daysApplied);
        break;
      case "PER_ROOM_PER_NIGHT": {
        const rooms = (travelersBig + BigInt(roomCapacity) - 1n) / BigInt(roomCapacity);
        multiplier = rooms * BigInt(nightsApplied);
        break;
      }
      case "PER_VEHICLE_OR_TRIP": {
        const vehicles = (travelersBig + BigInt(vehicleCapacity) - 1n) / BigInt(vehicleCapacity);
        multiplier = vehicles * BigInt(tripsCount);
        break;
      }
    }

    const sourceTotalMinor = /^-?\d+$/.test(unitMinorStr.trim())
      ? BigInt(unitMinorStr.trim()) * multiplier
      : 0n;
    const fxObj = asRecord(line.fx_snapshot);
    const rate = asString(fxObj.rate, unitCurrency === tripCurrency ? "1" : "1");
    const roundingRaw = asString(fxObj.rounding_mode, "ROUND_HALF_EVEN");
    const roundingMode: RoundingMode =
      roundingRaw === "ROUND_HALF_UP" || roundingRaw === "ROUND_DOWN"
        ? roundingRaw
        : "ROUND_HALF_EVEN";

    let convertedMinor = sourceTotalMinor;
    if (included) {
      convertedMinor = 0n;
    } else {
      try {
        const snap = createFxSnapshotTs({
          snapshotId: asString(fxObj.snapshot_key || fxObj.id, `fx-${lineKey}`),
          baseCurrency: unitCurrency,
          quoteCurrency: tripCurrency,
          rate,
          roundingMode,
        });
        convertedMinor = convertMoneyTs(createMoneyTs(sourceTotalMinor, unitCurrency), snap)
          .converted.amountMinor;
      } catch {
        convertedMinor = sourceTotalMinor;
      }
    }

    estimates.push({
      estimate_key: allocKey(lineKey),
      level,
      source_ref_id: remapSourceRef(level, rawSourceRef),
      category,
      unit_basis: unitBasis,
      unit_amount_minor: unitMinorStr,
      days_applied: daysApplied,
      nights_applied: nightsApplied,
      room_capacity: roomCapacity,
      vehicle_capacity: vehicleCapacity,
      trips_count: tripsCount,
      source_amount_minor: included ? "0" : sourceTotalMinor.toString(),
      source_currency: unitCurrency,
      currency_registry_version: asString(line.currency_registry_version, "iso4217-subset/v1"),
      fx_snapshot_id: asNullableString(line.fx_snapshot_id),
      fx_snapshot: Object.keys(fxObj).length > 0 ? fxObj : null,
      converted_trip_minor: convertedMinor.toString(),
      included_in_main_ticket: included,
      country_code: asNullableString(line.country_code),
      is_reentry_surcharge:
        typeof line.is_reentry_surcharge === "boolean" ? line.is_reentry_surcharge : null,
      is_active: true,
      notes: asString(line.notes),
    });
  }

  // 2. Uncovered aggregate estimates (stops, overlap_lodging_minor, transits, day-trips)
  const orderedStops = [...(Array.isArray(params.routeWire.main_stops) ? params.routeWire.main_stops : [])]
    .map((raw, idx) => ({ rec: asRecord(raw), idx }))
    .sort((a, b) => asInt(a.rec.position, a.idx) - asInt(b.rec.position, b.idx));

  for (const { rec: stop } of orderedStops) {
    const stopKey = asString(stop.stop_key || stop.stop_id);
    const legRef = params.projectedPlan.stopToLegKey.get(stopKey) ?? stopKey;
    const stopEst = asMinorStrOrNull(stop.estimated_minor);
    if (stopEst !== null && /^-?\d+$/.test(stopEst.trim()) && !coveredStops.has(stopKey)) {
      estimates.push({
        estimate_key: allocKey(`__agg_stop_${legRef}`),
        level: "DESTINATION_MAIN_STOP",
        source_ref_id: legRef,
        category: "LODGING",
        unit_basis: "GROUP_FLAT",
        unit_amount_minor: stopEst.trim(),
        source_amount_minor: stopEst.trim(),
        source_currency: tripCurrency,
        currency_registry_version: "iso4217-subset/v1",
        fx_snapshot_id: null,
        converted_trip_minor: stopEst.trim(),
        included_in_main_ticket: false,
        country_code: null,
        is_reentry_surcharge: false,
        is_active: true,
        notes: "",
      });
    }
    const overlapStr = asMinorStrOrNull(stop.overlap_lodging_minor) ?? "0";
    if (
      /^-?\d+$/.test(overlapStr.trim()) &&
      BigInt(overlapStr.trim()) > 0n &&
      !coveredOverlaps.has(stopKey)
    ) {
      estimates.push({
        estimate_key: allocKey(`__agg_overlap_${legRef}`),
        level: "DESTINATION_MAIN_STOP",
        source_ref_id: legRef,
        category: "OVERLAP_LODGING",
        unit_basis: "GROUP_FLAT",
        unit_amount_minor: overlapStr.trim(),
        source_amount_minor: overlapStr.trim(),
        source_currency: tripCurrency,
        currency_registry_version: "iso4217-subset/v1",
        fx_snapshot_id: null,
        converted_trip_minor: overlapStr.trim(),
        included_in_main_ticket: false,
        country_code: null,
        is_reentry_surcharge: false,
        is_active: true,
        notes: "",
      });
    }
  }

  const orderedTransits = [
    ...(Array.isArray(params.routeWire.transits) ? params.routeWire.transits : []),
  ]
    .map((raw, idx) => ({ rec: asRecord(raw), idx }))
    .sort((a, b) => asInt(a.rec.position, a.idx) - asInt(b.rec.position, b.idx));

  for (const { rec: tr } of orderedTransits) {
    const trKey = asString(tr.transit_key || tr.transit_id);
    const included = Boolean(tr.included_in_main_ticket);
    const trEst = asMinorStrOrNull(tr.estimated_minor);
    if ((trEst !== null || included) && !coveredTransits.has(trKey)) {
      const trRef = params.projectedPlan.transitToPlanKey.get(trKey) ?? trKey;
      const amt = included ? "0" : (trEst?.trim() ?? "0");
      estimates.push({
        estimate_key: allocKey(`__agg_transit_${trRef}`),
        level: "INTERNAL_TRANSIT",
        source_ref_id: trRef,
        category: "INTER_LEG_TRANSIT",
        unit_basis: "GROUP_FLAT",
        unit_amount_minor: amt,
        source_amount_minor: amt,
        source_currency: tripCurrency,
        currency_registry_version: "iso4217-subset/v1",
        fx_snapshot_id: null,
        converted_trip_minor: amt,
        included_in_main_ticket: included,
        country_code: null,
        is_reentry_surcharge: false,
        is_active: true,
        notes: "",
      });
    }
  }

  const orderedDts = [...(Array.isArray(params.routeWire.day_trips) ? params.routeWire.day_trips : [])]
    .map(asRecord)
    .sort((a, b) =>
      asString(a.day_trip_key || a.day_trip_id).localeCompare(
        asString(b.day_trip_key || b.day_trip_id)
      )
    );

  for (const dt of orderedDts) {
    const dtKey = asString(dt.day_trip_key || dt.day_trip_id);
    const dtEst = asMinorStrOrNull(dt.estimated_minor);
    if (dtEst !== null && /^-?\d+$/.test(dtEst.trim()) && !coveredDayTrips.has(dtKey)) {
      const dtRef = params.projectedPlan.dayTripToPlanKey.get(dtKey) ?? dtKey;
      estimates.push({
        estimate_key: allocKey(`__agg_daytrip_${dtRef}`),
        level: "DESTINATION_DAY_TRIP",
        source_ref_id: dtRef,
        category: "SIGHTSEEING",
        unit_basis: "GROUP_FLAT",
        unit_amount_minor: dtEst.trim(),
        source_amount_minor: dtEst.trim(),
        source_currency: tripCurrency,
        currency_registry_version: "iso4217-subset/v1",
        fx_snapshot_id: null,
        converted_trip_minor: dtEst.trim(),
        included_in_main_ticket: false,
        country_code: null,
        is_reentry_surcharge: false,
        is_active: true,
        notes: "",
      });
    }
  }

  let forecastTotalMinor = 0n;
  for (const item of estimates) {
    if (item.is_active === false || item.included_in_main_ticket === true) {
      continue;
    }
    const minorStr = asMinorStrOrNull(item.converted_trip_minor) ?? "0";
    if (/^-?\d+$/.test(minorStr)) {
      forecastTotalMinor += BigInt(minorStr);
    }
  }

  const existingBudget = params.existingBudgetWire ?? null;
  if (params.projectedPlan.isExactRestore && existingBudget) {
    const budgetSig = (rawList: readonly unknown[]): string =>
      JSON.stringify(
        rawList
          .map(asRecord)
          .filter((item) => item.is_active !== false)
          .map((item) => [
            asString(item.estimate_key || item.estimate_id || item.item_key),
            asString(item.level),
            asString(item.source_ref_id),
            asString(item.category),
            asString(item.unit_basis, "GROUP_FLAT"),
            asMinorStrOrNull(item.unit_amount_minor) ?? "0",
            asInt(item.days_applied, 1),
            asInt(item.nights_applied, 0),
            asInt(item.room_capacity, 2),
            asInt(item.vehicle_capacity, 4),
            asInt(item.trips_count, 1),
            asMinorStrOrNull(item.source_amount_minor) ?? "0",
            asString(item.source_currency, tripCurrency).trim().toUpperCase(),
            asMinorStrOrNull(item.converted_trip_minor) ?? "0",
            asNullableString(item.fx_snapshot_id),
            Boolean(item.included_in_main_ticket),
            asNullableString(item.country_code),
            typeof item.is_reentry_surcharge === "boolean" ? item.is_reentry_surcharge : false,
            asString(item.notes),
          ])
          .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)))
      );
    const existingRawEstimates = Array.isArray(existingBudget.estimates)
      ? existingBudget.estimates
      : Array.isArray(existingBudget.estimate_items)
        ? existingBudget.estimate_items
        : [];
    if (budgetSig(estimates) === budgetSig(existingRawEstimates)) {
      return { ...existingBudget };
    }
  }

  const existingSet = existingBudget?.initial_target_budget_status === "SET";
  const existingBaselineMinor = asMinorStrOrNull(existingBudget?.initial_target_budget_minor);
  const nextForecastRev = existingBudget
    ? asInt(existingBudget.forecast_revision, 1) + 1
    : 1;
  const nextVersion = existingBudget ? asInt(existingBudget.version, 1) + 1 : 1;

  let baselineStatus: "SET" | "UNSET";
  let baselineMinor: string | null;
  if (params.isStandardFinalize) {
    baselineStatus = "SET";
    baselineMinor =
      existingSet && existingBaselineMinor !== null
        ? existingBaselineMinor
        : forecastTotalMinor.toString();
  } else {
    baselineStatus = "UNSET";
    baselineMinor = null;
  }

  return {
    id: params.budgetId,
    trip_id: params.tripId,
    scope_id: params.scopeId,
    version: nextVersion,
    trip_currency: tripCurrency,
    currency_registry_version: "iso4217-subset/v1",
    initial_target_budget_status: baselineStatus,
    initial_target_budget_minor: baselineMinor,
    forecast_revision: nextForecastRev,
    current_forecast_total_minor: forecastTotalMinor.toString(),
    actual_spending_total_minor:
      asMinorStrOrNull(existingBudget?.actual_spending_total_minor) ?? "0",
    estimates,
  };
}
