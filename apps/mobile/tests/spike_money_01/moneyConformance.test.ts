import fs from "node:fs";
import path from "node:path";

import {
  CURRENCY_REGISTRY_VERSION,
  MoneyDomainErrorTs,
  type RoundingMode,
  type RouteCostLineDto,
  type ThreeViewBudgetInputTs,
  addMoneyTs,
  convertMoneyTs,
  createFxSnapshotTs,
  createMoneyTs,
  evaluateThreeViewBudgetTs,
  formatMoneyDecimalTs,
  parseMoneyDecimalTs,
  rollupCandidateRouteTs,
  splitByExactAmountsTs,
  splitByPercentagesTs,
  splitByWeightsTs,
  splitEqualTs,
} from "./moneyEngine";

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

const FIXTURE_PATH = path.resolve(
  __dirname,
  "../../../../backend/tests/unit/spike_money_01/money_conformance_vectors_v1.json"
);

function loadConformanceDoc(): MoneyConformanceDoc {
  return JSON.parse(fs.readFileSync(FIXTURE_PATH, "utf-8")) as MoneyConformanceDoc;
}

function expectDomainError(fn: () => unknown, expectedCode: string): void {
  try {
    fn();
  } catch (err) {
    expect(err).toBeInstanceOf(MoneyDomainErrorTs);
    expect((err as MoneyDomainErrorTs).code).toBe(expectedCode);
    return;
  }
  throw new Error(`Expected MoneyDomainErrorTs(${expectedCode}) but call succeeded`);
}

describe("MONEY-01 Python <-> TypeScript BigInt Conformance", () => {
  const doc = loadConformanceDoc();

  it("matches all parse_and_format_vectors including 0/2/3-decimal and > 2^53 BigInt", () => {
    expect(doc.currency_registry_version).toBe(CURRENCY_REGISTRY_VERSION);
    for (const vec of doc.parse_and_format_vectors) {
      if (vec.expected_error_code) {
        expectDomainError(
          () => parseMoneyDecimalTs(vec.raw, vec.currency),
          vec.expected_error_code
        );
      } else {
        const m = parseMoneyDecimalTs(vec.raw, vec.currency);
        expect(m.amountMinor.toString()).toBe(vec.expected_minor_str);
        expect(formatMoneyDecimalTs(m)).toBe(vec.expected_canonical);
      }
    }
  });

  it("rejects JS numbers and floats fail-closed and guards currency mismatches", () => {
    expectDomainError(() => createMoneyTs(12.5, "USD"), "INVALID_MINOR_UNIT_TYPE");
    expectDomainError(() => createMoneyTs(100, "USD"), "INVALID_MINOR_UNIT_TYPE");
    expectDomainError(() => parseMoneyDecimalTs(12.5, "USD"), "INVALID_DECIMAL_STRING");
    expectDomainError(
      () =>
        createFxSnapshotTs({
          snapshotId: "fx-num",
          baseCurrency: "JPY",
          quoteCurrency: "VND",
          rate: 165,
        }),
      "INVALID_FX_RATE"
    );

    const usd = parseMoneyDecimalTs("10.00", "USD");
    const vnd = parseMoneyDecimalTs("250000", "VND");
    expectDomainError(() => addMoneyTs(usd, vnd), "CURRENCY_MISMATCH");

    // Exact BigInt addition above IEEE-754 MAX_SAFE_INTEGER (2^53 - 1 = 9007199254740991)
    const hugeA = parseMoneyDecimalTs("9007199254740993", "VND");
    const hugeB = parseMoneyDecimalTs("1", "VND");
    expect(formatMoneyDecimalTs(addMoneyTs(hugeA, hugeB))).toBe("9007199254740994");
  });

  it("matches all fx_conversion_vectors across scales, ties, negative refunds, and BigInt", () => {
    for (const vec of doc.fx_conversion_vectors) {
      if (vec.expected_error_code) {
        expectDomainError(() => {
          const money = parseMoneyDecimalTs(vec.amount, vec.base_currency);
          const snap = createFxSnapshotTs({
            snapshotId: `fx-${vec.name}`,
            baseCurrency: vec.base_currency,
            quoteCurrency: vec.quote_currency,
            rate: vec.rate,
            roundingMode: vec.rounding_mode,
          });
          return convertMoneyTs(money, snap);
        }, vec.expected_error_code);
      } else {
        const money = parseMoneyDecimalTs(vec.amount, vec.base_currency);
        const snap = createFxSnapshotTs({
          snapshotId: `fx-${vec.name}`,
          baseCurrency: vec.base_currency,
          quoteCurrency: vec.quote_currency,
          rate: vec.rate,
          roundingMode: vec.rounding_mode,
        });
        const conv = convertMoneyTs(money, snap);
        expect(conv.converted.amountMinor.toString()).toBe(vec.expected_minor_str);
        expect(formatMoneyDecimalTs(conv.converted)).toBe(vec.expected_canonical);
        expect(conv.wasRounded).toBe(vec.expected_was_rounded);
      }
    }
  });

  it("matches all deterministic split_vectors including BR-07.7 payer default and EXACT parity", () => {
    for (const vec of doc.split_vectors) {
      const total = parseMoneyDecimalTs(vec.total, vec.currency);
      const parseExactShares = (): Record<string, ReturnType<typeof parseMoneyDecimalTs>> =>
        Object.fromEntries(
          Object.entries(vec.exact_shares ?? {}).map(([pid, entry]) => [
            pid,
            parseMoneyDecimalTs(entry.amount, entry.currency),
          ])
        );
      if (vec.expected_error_code) {
        expectDomainError(() => {
          if (vec.mode === "PERCENTAGES" && vec.percentages) {
            return splitByPercentagesTs(total, vec.percentages, vec.payer_id);
          }
          if (vec.mode === "EXACT" && vec.exact_shares) {
            return splitByExactAmountsTs(total, parseExactShares(), vec.payer_id);
          }
          throw new Error(`Unexpected error split mode: ${vec.mode}`);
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
        let runningSum = BigInt(0);
        for (const [pid, m] of Object.entries(res.shares)) {
          formatted[pid] = formatMoneyDecimalTs(m);
          runningSum += m.amountMinor;
          remFormatted[pid] = (res.remainderByParticipant[pid] ?? BigInt(0)).toString();
        }
        expect(runningSum).toBe(total.amountMinor);
        expect(formatted).toEqual(vec.expected_shares);
        expect(res.totalRemainderMinor.toString()).toBe(vec.expected_remainder_minor_str);
        expect(res.remainderRecipientIds).toEqual(vec.expected_remainder_recipients);
        expect(remFormatted).toEqual(vec.expected_remainder_by_participant);
      }
    }
  });

  it("matches all route_rollup_vectors (including line/route rounding ties) and three_view_budget_vectors", () => {
    for (const vec of doc.route_rollup_vectors) {
      if (vec.expected_error_code) {
        expectDomainError(
          () =>
            rollupCandidateRouteTs({
              tripCurrency: vec.trip_currency,
              travelers: vec.travelers,
              totalDays: vec.total_days,
              lines: vec.lines,
              roundingMode: vec.rounding_mode,
            }),
          vec.expected_error_code
        );
        continue;
      }
      const expected = vec.expected;
      if (!expected) {
        throw new Error(`Missing expected block for ${vec.name}`);
      }
      const rollup = rollupCandidateRouteTs({
        tripCurrency: vec.trip_currency,
        travelers: vec.travelers,
        totalDays: vec.total_days,
        lines: vec.lines,
        roundingMode: vec.rounding_mode,
      });
      expect(rollup.destinationTotalMinor.toString()).toBe(expected.destination_total_minor_str);
      expect(rollup.internalTransitTotalMinor.toString()).toBe(
        expected.internal_transit_total_minor_str
      );
      expect(rollup.countryVisaTotalMinor.toString()).toBe(expected.country_visa_total_minor_str);
      expect(rollup.tripLevelTotalMinor.toString()).toBe(expected.trip_level_total_minor_str);
      expect(rollup.groupTotalMinor.toString()).toBe(expected.group_total_minor_str);
      expect(rollup.perPersonMinor.toString()).toBe(expected.per_person_minor_str);
      expect(rollup.perPersonPerDayMinor.toString()).toBe(expected.per_person_per_day_minor_str);
      expect(rollup.includedInMainTicketLineIds).toEqual(expected.included_in_main_ticket_line_ids);
    }

    for (const vec of doc.three_view_budget_vectors) {
      if (vec.expected_error_code) {
        expectDomainError(() => evaluateThreeViewBudgetTs(vec), vec.expected_error_code);
        continue;
      }
      const expected = vec.expected;
      if (!expected) {
        throw new Error(`Missing expected block for ${vec.name}`);
      }
      const rep = evaluateThreeViewBudgetTs(vec);
      expect(rep.baselineStatus).toBe(expected.baseline_status);
      expect(rep.initialTargetBudgetDecimal).toBe(expected.initial_target_budget_decimal);
      expect(rep.currentForecastDecimal).toBe(expected.current_forecast_decimal);
      expect(rep.actualNetDecimal).toBe(expected.actual_net_decimal);
      expect(
        rep.varianceForecastVsBaselineMinor === null
          ? null
          : rep.varianceForecastVsBaselineMinor.toString()
      ).toBe(expected.variance_forecast_vs_baseline_minor_str);
      expect(
        rep.varianceActualVsBaselineMinor === null
          ? null
          : rep.varianceActualVsBaselineMinor.toString()
      ).toBe(expected.variance_actual_vs_baseline_minor_str);
      expect(
        rep.varianceActualVsBaselineBps === null ? null : Number(rep.varianceActualVsBaselineBps)
      ).toBe(expected.variance_actual_vs_baseline_bps);
      expect(rep.progressVsForecastBps === null ? null : Number(rep.progressVsForecastBps)).toBe(
        expected.progress_vs_forecast_bps
      );
      expect(rep.progressAlertStatus).toBe(expected.progress_alert_status);
    }
  });
});
