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
  const boundaryTransits: TripBoundaryTransitDto[] = rawBoundaries.map(asRecord).map((bt) => ({
    boundary_transit_id: asString(bt.boundary_key || bt.boundary_transit_id),
    boundary_kind: bt.boundary_kind === "END" ? "END" : "START",
    from_location_code: asString(bt.from_location_code),
    to_location_code: asString(bt.to_location_code),
    leg_id: asString(bt.leg_key || bt.leg_id),
    status: asTransitStatus(bt.status),
    departure_day: asNullableInt(bt.departure_day),
  }));

  const rawDayTrips = Array.isArray(wirePlan.day_trips) ? wirePlan.day_trips : [];
  const dayTrips: DayTripDestinationDto[] = rawDayTrips.map(asRecord).map((dt) => ({
    day_trip_id: asString(dt.day_trip_key || dt.day_trip_id),
    base_leg_id: asString(dt.base_leg_key || dt.base_leg_id),
    city_code: asString(dt.city_code),
    country_code: asString(dt.country_code),
    scheduled_day: asNullableInt(dt.scheduled_day),
    return_minute_of_day: asNullableInt(dt.return_minute_of_day),
    estimated_minor: asMinorStrOrNull(dt.estimated_minor),
  }));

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
  const origBoundariesByKind = new Map(
    (Array.isArray(originalWire.boundary_transits) ? originalWire.boundary_transits : [])
      .map(asRecord)
      .map((bt) => [asString(bt.boundary_kind), bt])
  );
  const origDtsByKey = new Map(
    (Array.isArray(originalWire.day_trips) ? originalWire.day_trips : [])
      .map(asRecord)
      .map((dt) => [asString(dt.day_trip_key || dt.day_trip_id), dt])
  );

  return {
    ...originalWire,
    plan_revision: updated.plan_revision,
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
      const prev = origBoundariesByKind.get(bt.boundary_kind);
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
        place_ids: prev && Array.isArray(prev.place_ids) ? prev.place_ids : [],
        estimated_minor: asMinorStrOrNull(dt.estimated_minor),
        notes: prev ? asString(prev.notes) : "",
      };
    }),
    bookings: updated.bookings ?? [],
    schedule_items: updated.schedule_items ?? [],
    needs_review: (updated.needs_review ?? []).map((nr) => ({
      entry_key: nr.entry_id,
      source_kind: nr.source_kind,
      source_id: nr.source_id,
      reason: nr.reason,
      original_target_id: nr.original_target_id,
      resolution_status: "OPEN",
    })),
    wishlist_place_ids: updated.wishlist_place_ids ?? [],
    updated_at: nowUtcIso,
  };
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
        estimated_minor: asMinorStrOrNull(dt.estimated_minor),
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
