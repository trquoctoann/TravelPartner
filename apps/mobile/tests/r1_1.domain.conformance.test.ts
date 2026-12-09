import fs from "node:fs";
import path from "node:path";

import {
  CURRENCY_REGISTRY_VERSION,
  MoneyDomainErrorTs,
  ROUTE_RULE_SET_VERSION,
  RouteDomainErrorTs,
  type CandidateRouteDto,
  type CandidateRouteImpactPreviewDto,
  type CandidateStructureCommandDto,
  type RoundingMode,
  type RouteCostLineDto,
  type StructureCommandDto,
  type StructureImpactPreviewDto,
  type ThreeViewBudgetInputTs,
  type TripPlanDto,
  addMoneyTs,
  applyStructureChangeTs,
  canonicalizeJcs,
  computeJcsSha256,
  convertMoneyTs,
  createFxSnapshotTs,
  createMoneyTs,
  evaluateDatelineTransitTs,
  evaluateThreeViewBudgetTs,
  formatMoneyDecimalTs,
  parseMoneyDecimalTs,
  previewCandidateRouteStructureChangeTs,
  previewStructureChangeTs,
  probeLocalTimeTs,
  rollupCandidateRouteTs,
  splitByExactAmountsTs,
  splitByPercentagesTs,
  splitByWeightsTs,
  splitEqualTs,
  validateCandidateRouteTs,
} from "@/domain";

interface RouteTimeConformanceDoc {
  fixture_version: string;
  jcs_preview_hash_vectors: Array<{
    name: string;
    payload: Record<string, unknown>;
    expected_jcs: string;
    expected_sha256: string;
  }>;
  route_validation_vectors: Array<{
    name: string;
    route: CandidateRouteDto;
    expected: {
      is_structurally_valid: boolean;
      is_complete_for_standard_finalize: boolean;
      estimate_status: "COMPLETE" | "INCOMPLETE_ESTIMATE";
      distinct_countries?: string[];
      country_reentry_warnings?: string[];
      total_allocated_nights?: number;
      expected_nights?: number;
      required_structural_error_prefixes?: string[];
    };
  }>;
  candidate_route_structure_preview_vectors: Array<{
    name: string;
    now_utc: string;
    route: CandidateRouteDto;
    command: CandidateStructureCommandDto;
    expected: CandidateRouteImpactPreviewDto;
  }>;
  trip_plan_structure_preview_vectors: Array<{
    name: string;
    now_utc: string;
    plan: TripPlanDto;
    command: StructureCommandDto;
    expected: StructureImpactPreviewDto;
  }>;
  time_probe_vectors: Array<{
    name: string;
    local_date: string;
    local_time: string;
    iana_timezone: string;
    expected_status: "UNAMBIGUOUS" | "AMBIGUOUS_LOCAL_TIME" | "NONEXISTENT_LOCAL_TIME";
    expected_utc_candidates?: string[];
    expected_offset_seconds?: number[];
    expected_next_valid_utc?: string;
    expected_gap_duration_seconds?: number;
  }>;
  dateline_transit_vectors: Array<{
    name: string;
    departure: { local_date: string; local_time: string; iana_timezone: string };
    arrival: { local_date: string; local_time: string; iana_timezone: string };
    expected_elapsed_minutes: number;
    expected_local_calendar_day_delta: number;
    expected_badge: string;
  }>;
}

interface MoneyConformanceDoc {
  fixture_version: string;
  currency_registry_version: string;
  parse_and_format_vectors: Array<{
    name: string;
    raw: string;
    currency: string;
    expected_minor_str?: string;
    expected_canonical?: string;
    expected_error_code?: string;
  }>;
  fx_conversion_vectors: Array<{
    name: string;
    amount: string;
    base_currency: string;
    quote_currency: string;
    rate: string;
    rounding_mode: RoundingMode;
    expected_minor_str?: string;
    expected_canonical?: string;
    expected_was_rounded?: boolean;
    expected_error_code?: string;
  }>;
  split_vectors: Array<{
    name: string;
    mode: "EQUAL" | "WEIGHTS" | "PERCENTAGES" | "EXACT";
    total: string;
    currency: string;
    payer_id: string;
    participants?: string[];
    weights?: Record<string, number>;
    percentages?: Record<string, string>;
    exact_shares?: Record<string, { amount: string; currency: string }>;
    expected_shares?: Record<string, string>;
    expected_remainder_minor_str?: string;
    expected_remainder_recipients?: string[];
    expected_remainder_by_participant?: Record<string, string>;
    expected_error_code?: string;
  }>;
  route_rollup_vectors: Array<{
    name: string;
    route_id: string;
    trip_currency: string;
    travelers: number;
    total_days: number;
    rounding_mode?: RoundingMode;
    lines: RouteCostLineDto[];
    expected?: {
      destination_total_minor_str: string;
      internal_transit_total_minor_str: string;
      country_visa_total_minor_str: string;
      trip_level_total_minor_str: string;
      group_total_minor_str: string;
      per_person_minor_str: string;
      per_person_per_day_minor_str: string;
      included_in_main_ticket_line_ids: string[];
    };
    expected_error_code?: string;
  }>;
  three_view_budget_vectors: Array<
    ThreeViewBudgetInputTs & {
      name: string;
      expected?: {
        baseline_status: "UNSET" | "SET";
        initial_target_budget_decimal: string | null;
        current_forecast_decimal: string;
        actual_net_decimal: string;
        variance_forecast_vs_baseline_minor_str: string | null;
        variance_actual_vs_baseline_minor_str: string | null;
        variance_actual_vs_baseline_bps: number | null;
        progress_vs_forecast_bps: number | null;
        progress_alert_status: "UNAVAILABLE" | "OK" | "WARNING_80" | "EXCEEDED_100";
      };
      expected_error_code?: string;
    }
  >;
}

const CONFORMANCE_DIR = path.resolve(__dirname, "../../../contracts/conformance");
const routeTimeDoc = JSON.parse(
  fs.readFileSync(path.join(CONFORMANCE_DIR, "route-time-conformance-v1.json"), "utf8")
) as RouteTimeConformanceDoc;
const moneyDoc = JSON.parse(
  fs.readFileSync(path.join(CONFORMANCE_DIR, "money-conformance-v1.json"), "utf8")
) as MoneyConformanceDoc;

function expectMoneyError(fn: () => unknown, expectedCode: string): void {
  try {
    fn();
  } catch (err) {
    expect(err).toBeInstanceOf(MoneyDomainErrorTs);
    expect((err as MoneyDomainErrorTs).code).toBe(expectedCode);
    return;
  }
  throw new Error(`Expected MoneyDomainErrorTs(${expectedCode}) but call succeeded`);
}

describe("R1.1-B1 Promoted Domain — Route & Time Python <-> TypeScript Conformance", () => {
  it("produces byte-identical RFC 8785 JCS preview_input_hash digests without node:crypto", () => {
    expect(routeTimeDoc.fixture_version).toBe("route-time-conformance/v1");
    for (const vec of routeTimeDoc.jcs_preview_hash_vectors) {
      expect(canonicalizeJcs(vec.payload)).toBe(vec.expected_jcs);
      expect(computeJcsSha256(vec.payload)).toBe(vec.expected_sha256);
    }
  });

  it("matches Python validate_candidate_route across all route_validation_vectors", () => {
    for (const vec of routeTimeDoc.route_validation_vectors) {
      const actual = validateCandidateRouteTs(vec.route);
      expect(actual.is_structurally_valid).toBe(vec.expected.is_structurally_valid);
      expect(actual.is_complete_for_standard_finalize).toBe(
        vec.expected.is_complete_for_standard_finalize
      );
      expect(actual.estimate_status).toBe(vec.expected.estimate_status);
      if (vec.expected.distinct_countries !== undefined) {
        expect(actual.distinct_countries).toEqual(vec.expected.distinct_countries);
      }
      if (vec.expected.country_reentry_warnings !== undefined) {
        expect(actual.country_reentry_warnings).toEqual(vec.expected.country_reentry_warnings);
      }
      if (vec.expected.total_allocated_nights !== undefined) {
        expect(actual.total_allocated_nights).toBe(vec.expected.total_allocated_nights);
        expect(actual.expected_nights).toBe(vec.expected.expected_nights);
      }
      for (const prefix of vec.expected.required_structural_error_prefixes ?? []) {
        expect(actual.structural_errors.some((err) => err.startsWith(prefix))).toBe(true);
      }
    }
  });

  it("matches Python CandidateRoute two-phase structural preview hashes, tokens, and impacts (incl. > 2^53 BigInt)", () => {
    expect(routeTimeDoc.candidate_route_structure_preview_vectors.length).toBeGreaterThanOrEqual(5);
    for (const vec of routeTimeDoc.candidate_route_structure_preview_vectors) {
      const actual = previewCandidateRouteStructureChangeTs(vec.route, vec.command, {
        now_utc: vec.now_utc,
        rule_set_version: ROUTE_RULE_SET_VERSION,
      });
      expect(actual).toEqual(vec.expected);
    }

    // Regression (P2): exact BigInt 9007199254740993n matches "9007199254740993" and differs
    // from IEEE-754-rounded "9007199254740992"; JS numbers are rejected fail-closed.
    const bigVec = routeTimeDoc.candidate_route_structure_preview_vectors.find(
      (v) => v.name === "insert-stop-above-2p53-bigint-money-hash-parity"
    )!;
    const withBigInt = previewCandidateRouteStructureChangeTs(
      {
        ...bigVec.route,
        main_stops: bigVec.route.main_stops.map((s) => ({
          ...s,
          estimated_minor: s.estimated_minor !== null ? BigInt(s.estimated_minor) : null,
        })),
      },
      bigVec.command,
      { now_utc: bigVec.now_utc }
    );
    expect(withBigInt.preview_input_hash).toBe(bigVec.expected.preview_input_hash);
    expect(withBigInt.preview_token).toBe(bigVec.expected.preview_token);

    const roundedLoss = previewCandidateRouteStructureChangeTs(
      {
        ...bigVec.route,
        main_stops: [
          { ...bigVec.route.main_stops[0]!, estimated_minor: "9007199254740992" },
          ...bigVec.route.main_stops.slice(1),
        ],
      },
      bigVec.command,
      { now_utc: bigVec.now_utc }
    );
    expect(roundedLoss.preview_input_hash).not.toBe(bigVec.expected.preview_input_hash);

    expect(() =>
      validateCandidateRouteTs({
        ...bigVec.route,
        main_stops: [
          {
            ...bigVec.route.main_stops[0]!,
            estimated_minor: 9007199254740993 as unknown as string,
          },
          ...bigVec.route.main_stops.slice(1),
        ],
      })
    ).toThrow(RouteDomainErrorTs);
  });

  it("detects CandidateRoute revision and rule-set drift for offline RepreviewRequired checks", () => {
    const first = routeTimeDoc.candidate_route_structure_preview_vectors[0]!;
    const baseline = previewCandidateRouteStructureChangeTs(first.route, first.command, {
      now_utc: first.now_utc,
    });
    const bumpedRev = previewCandidateRouteStructureChangeTs(
      { ...first.route, route_revision: first.route.route_revision + 1 },
      first.command,
      { now_utc: first.now_utc }
    );
    const bumpedRules = previewCandidateRouteStructureChangeTs(first.route, first.command, {
      now_utc: first.now_utc,
      rule_set_version: "route-rules/v2",
    });
    expect(bumpedRev.preview_input_hash).not.toBe(baseline.preview_input_hash);
    expect(bumpedRev.preview_token).not.toBe(baseline.preview_token);
    expect(bumpedRules.preview_input_hash).not.toBe(baseline.preview_input_hash);
    expect(bumpedRules.preview_token).not.toBe(baseline.preview_token);
  });

  it("matches Python TripPlan two-phase structural preview hashes, tokens, and impacts (incl. > 2^53 BigInt)", () => {
    expect(routeTimeDoc.trip_plan_structure_preview_vectors.length).toBeGreaterThanOrEqual(7);
    for (const vec of routeTimeDoc.trip_plan_structure_preview_vectors) {
      const actual = previewStructureChangeTs(vec.plan, vec.command, {
        now_utc: vec.now_utc,
        rule_set_version: ROUTE_RULE_SET_VERSION,
      });
      expect(actual).toEqual(vec.expected);
    }
  });

  it("rejects DemoteTripLegToDayTrip fail-closed in mobile preview mirror", () => {
    const firstPlan = routeTimeDoc.trip_plan_structure_preview_vectors[0]!.plan;
    expect(() =>
      previewStructureChangeTs(
        firstPlan,
        {
          type: "DemoteTripLegToDayTrip",
          leg_id: "leg-kyo",
          target_base_leg_id: "leg-tyo1",
        },
        { now_utc: "2026-12-07T12:00:00Z" }
      )
    ).toThrow(RouteDomainErrorTs);
  });

  it("matches Python TIME-01 DST probes and dateline crossings identically", () => {
    for (const vec of routeTimeDoc.time_probe_vectors) {
      const probe = probeLocalTimeTs(vec.local_date, vec.local_time, vec.iana_timezone);
      expect(probe.status).toBe(vec.expected_status);
      if (vec.expected_utc_candidates !== undefined) {
        expect(probe.candidates.map((c) => c.utc_iso)).toEqual(vec.expected_utc_candidates);
        expect(probe.candidates.map((c) => c.offset_seconds)).toEqual(vec.expected_offset_seconds);
      }
      if (vec.expected_next_valid_utc !== undefined) {
        expect(probe.next_valid_utc_iso).toBe(vec.expected_next_valid_utc);
        expect(probe.gap_duration_seconds).toBe(vec.expected_gap_duration_seconds);
      }
    }

    for (const vec of routeTimeDoc.dateline_transit_vectors) {
      const span = evaluateDatelineTransitTs({
        departure: vec.departure,
        arrival: vec.arrival,
      });
      expect(span.elapsed_minutes).toBe(vec.expected_elapsed_minutes);
      expect(span.local_calendar_day_delta).toBe(vec.expected_local_calendar_day_delta);
      expect(span.day_delta_badge).toBe(vec.expected_badge);
    }
  });
});

describe("R1.1-B1 Promoted Domain — Money BigInt Conformance", () => {
  it("matches all parse_and_format_vectors, rejects floats, and handles > 2^53 BigInt", () => {
    expect(moneyDoc.currency_registry_version).toBe(CURRENCY_REGISTRY_VERSION);
    for (const vec of moneyDoc.parse_and_format_vectors) {
      if (vec.expected_error_code) {
        expectMoneyError(() => parseMoneyDecimalTs(vec.raw, vec.currency), vec.expected_error_code);
      } else {
        const m = parseMoneyDecimalTs(vec.raw, vec.currency);
        expect(m.amountMinor.toString()).toBe(vec.expected_minor_str);
        expect(formatMoneyDecimalTs(m)).toBe(vec.expected_canonical);
      }
    }

    expectMoneyError(() => createMoneyTs(12.5, "USD"), "INVALID_MINOR_UNIT_TYPE");
    const hugeA = parseMoneyDecimalTs("9007199254740993", "VND");
    const hugeB = parseMoneyDecimalTs("1", "VND");
    expect(formatMoneyDecimalTs(addMoneyTs(hugeA, hugeB))).toBe("9007199254740994");
  });

  it("matches all fx_conversion_vectors", () => {
    for (const vec of moneyDoc.fx_conversion_vectors) {
      const run = () => {
        const money = parseMoneyDecimalTs(vec.amount, vec.base_currency);
        const snap = createFxSnapshotTs({
          snapshotId: `fx-${vec.name}`,
          baseCurrency: vec.base_currency,
          quoteCurrency: vec.quote_currency,
          rate: vec.rate,
          roundingMode: vec.rounding_mode,
        });
        return convertMoneyTs(money, snap);
      };
      if (vec.expected_error_code) {
        expectMoneyError(run, vec.expected_error_code);
      } else {
        const conv = run();
        expect(conv.converted.amountMinor.toString()).toBe(vec.expected_minor_str);
        expect(formatMoneyDecimalTs(conv.converted)).toBe(vec.expected_canonical);
        expect(conv.wasRounded).toBe(vec.expected_was_rounded);
      }
    }
  });

  it("matches all deterministic split_vectors", () => {
    for (const vec of moneyDoc.split_vectors) {
      const total = parseMoneyDecimalTs(vec.total, vec.currency);
      const parseExactShares = (): Record<string, ReturnType<typeof parseMoneyDecimalTs>> =>
        Object.fromEntries(
          Object.entries(vec.exact_shares ?? {}).map(([pid, entry]) => [
            pid,
            parseMoneyDecimalTs(entry.amount, entry.currency),
          ])
        );
      if (vec.expected_error_code) {
        expectMoneyError(() => {
          if (vec.mode === "PERCENTAGES" && vec.percentages) {
            return splitByPercentagesTs(total, vec.percentages, vec.payer_id);
          }
          if (vec.mode === "EXACT" && vec.exact_shares) {
            return splitByExactAmountsTs(total, parseExactShares(), vec.payer_id);
          }
          throw new Error(`Unexpected split error mode: ${vec.mode}`);
        }, vec.expected_error_code);
      } else {
        const res =
          vec.mode === "EQUAL"
            ? splitEqualTs(total, vec.participants ?? [], vec.payer_id)
            : vec.mode === "WEIGHTS"
              ? splitByWeightsTs(
                  total,
                  Object.fromEntries(
                    Object.entries(vec.weights ?? {}).map(([k, v]) => [k, BigInt(v)])
                  ),
                  vec.payer_id
                )
              : vec.mode === "PERCENTAGES"
                ? splitByPercentagesTs(total, vec.percentages ?? {}, vec.payer_id)
                : splitByExactAmountsTs(total, parseExactShares(), vec.payer_id);

        const formatted: Record<string, string> = {};
        const remFormatted: Record<string, string> = {};
        let running = 0n;
        for (const [pid, m] of Object.entries(res.shares)) {
          formatted[pid] = formatMoneyDecimalTs(m);
          running += m.amountMinor;
          remFormatted[pid] = (res.remainderByParticipant[pid] ?? 0n).toString();
        }
        expect(running).toBe(total.amountMinor);
        expect(formatted).toEqual(vec.expected_shares);
        expect(res.totalRemainderMinor.toString()).toBe(vec.expected_remainder_minor_str);
        expect(res.remainderRecipientIds).toEqual(vec.expected_remainder_recipients);
        expect(remFormatted).toEqual(vec.expected_remainder_by_participant);
      }
    }
  });

  it("matches all route_rollup_vectors and three_view_budget_vectors", () => {
    for (const vec of moneyDoc.route_rollup_vectors) {
      if (vec.expected_error_code) {
        expectMoneyError(
          () =>
            rollupCandidateRouteTs({
              tripCurrency: vec.trip_currency,
              travelers: vec.travelers,
              totalDays: vec.total_days,
              roundingMode: vec.rounding_mode,
              lines: vec.lines,
            }),
          vec.expected_error_code
        );
      } else {
        const rollup = rollupCandidateRouteTs({
          tripCurrency: vec.trip_currency,
          travelers: vec.travelers,
          totalDays: vec.total_days,
          roundingMode: vec.rounding_mode,
          lines: vec.lines,
        });
        expect(rollup.destinationTotalMinor.toString()).toBe(
          vec.expected!.destination_total_minor_str
        );
        expect(rollup.internalTransitTotalMinor.toString()).toBe(
          vec.expected!.internal_transit_total_minor_str
        );
        expect(rollup.countryVisaTotalMinor.toString()).toBe(
          vec.expected!.country_visa_total_minor_str
        );
        expect(rollup.tripLevelTotalMinor.toString()).toBe(
          vec.expected!.trip_level_total_minor_str
        );
        expect(rollup.groupTotalMinor.toString()).toBe(vec.expected!.group_total_minor_str);
        expect(rollup.perPersonMinor.toString()).toBe(vec.expected!.per_person_minor_str);
        expect(rollup.perPersonPerDayMinor.toString()).toBe(
          vec.expected!.per_person_per_day_minor_str
        );
        expect(rollup.includedInMainTicketLineIds).toEqual(
          vec.expected!.included_in_main_ticket_line_ids
        );
      }
    }

    for (const vec of moneyDoc.three_view_budget_vectors) {
      if (vec.expected_error_code) {
        expectMoneyError(() => evaluateThreeViewBudgetTs(vec), vec.expected_error_code);
      } else {
        const rep = evaluateThreeViewBudgetTs(vec);
        expect(rep.baselineStatus).toBe(vec.expected!.baseline_status);
        expect(rep.initialTargetBudgetDecimal).toBe(vec.expected!.initial_target_budget_decimal);
        expect(rep.currentForecastDecimal).toBe(vec.expected!.current_forecast_decimal);
        expect(rep.actualNetDecimal).toBe(vec.expected!.actual_net_decimal);
        expect(
          rep.varianceForecastVsBaselineMinor !== null
            ? rep.varianceForecastVsBaselineMinor.toString()
            : null
        ).toBe(vec.expected!.variance_forecast_vs_baseline_minor_str);
        expect(
          rep.varianceActualVsBaselineMinor !== null
            ? rep.varianceActualVsBaselineMinor.toString()
            : null
        ).toBe(vec.expected!.variance_actual_vs_baseline_minor_str);
        expect(
          rep.varianceActualVsBaselineBps !== null ? Number(rep.varianceActualVsBaselineBps) : null
        ).toBe(vec.expected!.variance_actual_vs_baseline_bps);
        expect(
          rep.progressVsForecastBps !== null ? Number(rep.progressVsForecastBps) : null
        ).toBe(vec.expected!.progress_vs_forecast_bps);
        expect(rep.progressAlertStatus).toBe(vec.expected!.progress_alert_status);
      }
    }
  });

  it("emits deduplicated NeedsReviewEntry for standalone HARD_BOOKING items on RemoveTripLeg and RemoveDayTrip", () => {
    const plan: TripPlanDto = {
      plan_id: "plan-rm-hb-ts",
      plan_revision: 1,
      trip_state: "PLANNING",
      total_days: 7,
      expected_travelers: 2,
      legs: [
        {
          leg_id: "leg-tyo",
          city_code: "TYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 3,
          nights: 2,
          estimated_minor: "40000",
        },
        {
          leg_id: "leg-kyo",
          city_code: "KYO",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 3,
          end_day: 5,
          nights: 2,
          estimated_minor: "30000",
        },
        {
          leg_id: "leg-osa",
          city_code: "OSA",
          country_code: "JP",
          timezone: "Asia/Tokyo",
          start_day: 5,
          end_day: 7,
          nights: 2,
          estimated_minor: "30000",
        },
      ],
      inter_leg_transits: [
        {
          transit_id: "tr-1",
          from_leg_id: "leg-tyo",
          to_leg_id: "leg-kyo",
          status: "SPECIFIED",
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 3,
        },
        {
          transit_id: "tr-2",
          from_leg_id: "leg-kyo",
          to_leg_id: "leg-osa",
          status: "SPECIFIED",
          overnight_kind: "NONE",
          overnight_nights: 0,
          departure_day: 5,
        },
      ],
      day_trips: [
        {
          day_trip_id: "dt-nara",
          base_leg_id: "leg-osa",
          city_code: "NAR",
          country_code: "JP",
          scheduled_day: 6,
          return_minute_of_day: 1080,
          place_ids: ["pl-todaiji"],
        },
        {
          day_trip_id: "dt-kobe",
          base_leg_id: "leg-osa",
          city_code: "UKB",
          country_code: "JP",
          scheduled_day: 7,
          return_minute_of_day: 1140,
          place_ids: ["pl-harborland"],
        },
      ],
      schedule_items: [
        {
          item_id: "hb-leg-osa-dinner",
          title: "Osaka Kaiseki",
          leg_id: "leg-osa",
          day_trip_id: null,
          day_index: 6,
          start_minute: 1140,
          end_minute: 1260,
          fixity: "HARD_BOOKING",
          status: "SCHEDULED",
          booking_id: null,
        },
        {
          item_id: "hb-dt-nara-tea",
          title: "Nara Tea Ceremony",
          leg_id: null,
          day_trip_id: "dt-nara",
          day_index: 6,
          start_minute: 600,
          end_minute: 720,
          fixity: "HARD_BOOKING",
          status: "SCHEDULED",
          booking_id: null,
        },
        {
          item_id: "hb-dt-kobe-beef",
          title: "Kobe Teppanyaki",
          leg_id: "leg-osa",
          day_trip_id: "dt-kobe",
          day_index: 7,
          start_minute: 780,
          end_minute: 900,
          fixity: "HARD_BOOKING",
          status: "SCHEDULED",
          booking_id: null,
        },
      ],
    };

    const nowUtc = "2026-12-08T12:00:00Z";

    // 1. RemoveDayTrip(dt-nara)
    const rmDtCmd: StructureCommandDto = { type: "RemoveDayTrip", day_trip_id: "dt-nara" };
    const rmDtPrev = previewStructureChangeTs(plan, rmDtCmd, { now_utc: nowUtc });
    expect(rmDtPrev.affected_hard_booking_item_ids).toEqual(["hb-dt-nara-tea"]);

    expect(() => applyStructureChangeTs(plan, rmDtCmd, rmDtPrev, { now_utc: nowUtc })).toThrow(
      RouteDomainErrorTs
    );
    const afterDt = applyStructureChangeTs(plan, rmDtCmd, rmDtPrev, {
      now_utc: nowUtc,
      decisions: { hard_booking_actions: [["hb-dt-nara-tea", "MOVE_TO_NEEDS_REVIEW"]] },
    });
    expect(
      (afterDt.schedule_items ?? []).find((it) => it.item_id === "hb-dt-nara-tea")?.status
    ).toBe("NEEDS_REVIEW");
    expect(afterDt.needs_review).toEqual([
      {
        entry_id: "nr-hb-item-hb-dt-nara-tea",
        source_kind: "SCHEDULE_ITEM",
        source_id: "hb-dt-nara-tea",
        reason: "STRUCTURAL_ROUTE_CHANGE",
        original_target_id: "dt-nara",
      },
    ]);

    // 2. RemoveTripLeg(leg-osa)
    const rmLegCmd: StructureCommandDto = { type: "RemoveTripLeg", leg_id: "leg-osa" };
    const rmLegPrev = previewStructureChangeTs(plan, rmLegCmd, { now_utc: nowUtc });
    expect([...rmLegPrev.affected_hard_booking_item_ids].sort()).toEqual([
      "hb-dt-kobe-beef",
      "hb-dt-nara-tea",
      "hb-leg-osa-dinner",
    ]);

    const afterLeg = applyStructureChangeTs(plan, rmLegCmd, rmLegPrev, {
      now_utc: nowUtc,
      decisions: {
        day_trip_actions: [
          ["dt-nara", { action: "REMOVE" }],
          ["dt-kobe", { action: "REASSIGN_LEG", target_leg_id: "leg-kyo" }],
        ],
        transit_data_actions: [["tr-2", "KEEP_IN_NEEDS_REVIEW"]],
        hard_booking_actions: [
          ["hb-leg-osa-dinner", "MOVE_TO_NEEDS_REVIEW"],
          ["hb-dt-nara-tea", "MOVE_TO_NEEDS_REVIEW"],
          ["hb-dt-kobe-beef", "MOVE_TO_NEEDS_REVIEW"],
        ],
      },
    });
    const byId = new Map((afterLeg.schedule_items ?? []).map((it) => [it.item_id, it]));
    expect(byId.get("hb-leg-osa-dinner")?.status).toBe("NEEDS_REVIEW");
    expect(byId.get("hb-dt-nara-tea")?.status).toBe("NEEDS_REVIEW");
    expect(byId.get("hb-dt-kobe-beef")?.status).toBe("NEEDS_REVIEW");
    expect(byId.get("hb-dt-kobe-beef")?.leg_id).toBe("leg-kyo");

    const nrEntries = afterLeg.needs_review ?? [];
    const nrById = new Map(nrEntries.map((nr) => [nr.entry_id, nr]));
    expect(nrById.size).toBe(nrEntries.length);
    expect(nrById.get("nr-hb-item-hb-leg-osa-dinner")).toEqual({
      entry_id: "nr-hb-item-hb-leg-osa-dinner",
      source_kind: "SCHEDULE_ITEM",
      source_id: "hb-leg-osa-dinner",
      reason: "STRUCTURAL_ROUTE_CHANGE",
      original_target_id: "leg-osa",
    });
    expect(nrById.get("nr-hb-item-hb-dt-nara-tea")).toEqual({
      entry_id: "nr-hb-item-hb-dt-nara-tea",
      source_kind: "SCHEDULE_ITEM",
      source_id: "hb-dt-nara-tea",
      reason: "STRUCTURAL_ROUTE_CHANGE",
      original_target_id: "dt-nara",
    });
    expect(nrById.get("nr-hb-item-hb-dt-kobe-beef")).toEqual({
      entry_id: "nr-hb-item-hb-dt-kobe-beef",
      source_kind: "SCHEDULE_ITEM",
      source_id: "hb-dt-kobe-beef",
      reason: "STRUCTURAL_ROUTE_CHANGE",
      original_target_id: "dt-kobe",
    });
  });
});
