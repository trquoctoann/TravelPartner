import React from "react";
import { StyleSheet, View } from "react-native";

import {
  createMoneyTs,
  formatMoneyDecimalTs,
  getCurrencySpecTs,
  rollupCandidateRouteTs,
  type RouteCostLineDto,
  type RouteRollupResultTs,
  type UnitBasis,
} from "@/domain/money";
import {
  type CandidateRouteValidationResult,
  validateCandidateRouteTs,
} from "@/domain/route";
import { wireCandidateRouteToDomain } from "@/platform/sync/offlineStructure";
import { ScalableText } from "@/shared/ui/fontLayout";
import { colors, radii, spacing, typography } from "@/shared/ui/tokens";

export type ChipTone = "neutral" | "info" | "success" | "warning" | "error";

const CHIP_PALETTES: Readonly<Record<ChipTone, { bg: string; border: string; text: string }>> = {
  neutral: { bg: colors.surfaceMuted, border: colors.controlBorder, text: colors.textSecondary },
  info: { bg: colors.infoBg, border: colors.infoBorder, text: colors.infoText },
  success: { bg: colors.successBg, border: colors.successBorder, text: colors.successText },
  warning: { bg: colors.warningBg, border: colors.warningBorder, text: colors.warningText },
  error: { bg: colors.errorBg, border: colors.errorBorder, text: colors.errorText },
};

export interface StatusChipProps {
  readonly label: string;
  readonly tone?: ChipTone;
  readonly testID?: string;
}

/**
 * Non-color-only pill chip with explicit text/symbol prefix and 200% font-scale-safe wrapping.
 */
export function StatusChip({
  label,
  tone = "neutral",
  testID,
}: StatusChipProps): React.JSX.Element {
  const palette = CHIP_PALETTES[tone];
  return (
    <View
      testID={testID}
      accessible
      accessibilityRole="text"
      accessibilityLabel={label}
      style={[
        styles.chip,
        {
          backgroundColor: palette.bg,
          borderColor: palette.border,
        },
      ]}
    >
      <ScalableText softBreak style={[styles.chipText, { color: palette.text }]}>
        {label}
      </ScalableText>
    </View>
  );
}

/**
 * Converts machine-readable SNAKE_CASE codes (e.g., `HARD_BOOKING_CONFLICT`) into
 * readable space-separated tokens that wrap cleanly at 200% font scale on 360dp viewports.
 */
export function humanizeCode(code: string): string {
  return code
    .replace(/[:/_]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function normalizeCityKey(value: string): string {
  return value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d")
    .replace(/Đ/g, "d")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

export function safeFormatMinor(
  minor: bigint | string | number | null | undefined,
  currency: string
): string {
  if (minor === null || minor === undefined) {
    return `— ${currency}`;
  }
  try {
    const big =
      typeof minor === "bigint"
        ? minor
        : typeof minor === "number" && Number.isInteger(minor)
          ? BigInt(minor)
          : typeof minor === "string" && /^-?\d+$/.test(minor.trim())
            ? BigInt(minor.trim())
            : null;
    if (big === null) {
      return `${String(minor)} ${currency}`;
    }
    const spec = getCurrencySpecTs(currency);
    const formatted = formatMoneyDecimalTs(createMoneyTs(big, spec.code));
    return `${formatted} ${spec.code}`;
  } catch {
    return `${String(minor)} ${currency}`;
  }
}

export function formatSignedMinorDelta(delta: bigint, currency: string): string {
  if (delta === 0n) {
    return `0 ${currency}`;
  }
  const prefix = delta > 0n ? "+" : "-";
  const absVal = delta < 0n ? -delta : delta;
  return `${prefix}${safeFormatMinor(absVal, currency)}`;
}

export interface EvaluatedCandidateRouteSummary {
  readonly validation: CandidateRouteValidationResult;
  readonly rollup: RouteRollupResultTs;
  readonly fxDates: readonly string[];
}

function minorStrToDecimalForCurrency(minorStr: string, currency: string): string {
  try {
    const spec = getCurrencySpecTs(currency);
    return formatMoneyDecimalTs(createMoneyTs(BigInt(minorStr), spec.code));
  } catch {
    return "0";
  }
}

/**
 * Computes pure-TS CandidateRoute validation and 4-level BigInt cost rollup directly from local
 * SQLCipher wire JSON (zero network call required).
 */
export function evaluateCandidateRouteLocally(
  wireRoute: Readonly<Record<string, unknown>>,
  tripCurrency: string
): EvaluatedCandidateRouteSummary {
  const safeCurrency = (() => {
    try {
      return getCurrencySpecTs(tripCurrency).code;
    } catch {
      return "USD";
    }
  })();

  const domainRoute = wireCandidateRouteToDomain(wireRoute, safeCurrency);
  const validation = validateCandidateRouteTs(domainRoute);

  const rawCostLines = Array.isArray(wireRoute.cost_lines) ? wireRoute.cost_lines : [];
  const lines: RouteCostLineDto[] = [];
  const fxDatesSet = new Set<string>();
  const usedIds = new Set<string>();
  const coveredStopIds = new Set<string>();
  const coveredOverlapStopIds = new Set<string>();
  const coveredTransitIds = new Set<string>();
  const coveredDayTripIds = new Set<string>();

  for (let i = 0; i < rawCostLines.length; i += 1) {
    const raw = rawCostLines[i];
    if (!raw || typeof raw !== "object") {
      continue;
    }
    const rec = raw as Record<string, unknown>;
    const rawId = String(rec.line_key ?? rec.line_id ?? `line-${i + 1}`).trim() || `line-${i + 1}`;
    const lineId = usedIds.has(rawId) ? `${rawId}-${i + 1}` : rawId;
    usedIds.add(lineId);

    const levelRaw = String(rec.level ?? "TRIP_LEVEL");
    const level: RouteCostLineDto["level"] =
      levelRaw === "DESTINATION_MAIN_STOP" ||
      levelRaw === "DESTINATION_DAY_TRIP" ||
      levelRaw === "INTERNAL_TRANSIT" ||
      levelRaw === "COUNTRY_VISA" ||
      levelRaw === "TRIP_LEVEL"
        ? levelRaw
        : "TRIP_LEVEL";
    const sourceRefId = typeof rec.source_ref_id === "string" ? rec.source_ref_id : "";
    const categoryUpper = String(rec.category ?? "OTHER").toUpperCase();
    if (level === "DESTINATION_MAIN_STOP" && sourceRefId) {
      if (categoryUpper === "OVERLAP_LODGING") {
        coveredOverlapStopIds.add(sourceRefId);
      } else {
        coveredStopIds.add(sourceRefId);
      }
    } else if (level === "INTERNAL_TRANSIT" && sourceRefId) {
      coveredTransitIds.add(sourceRefId);
    } else if (level === "DESTINATION_DAY_TRIP" && sourceRefId) {
      coveredDayTripIds.add(sourceRefId);
    }

    const lineCurrencyRaw =
      typeof rec.unit_currency === "string"
        ? rec.unit_currency
        : typeof rec.currency === "string"
          ? rec.currency
          : safeCurrency;
    const lineCurrency = (() => {
      try {
        return getCurrencySpecTs(lineCurrencyRaw).code;
      } catch {
        return safeCurrency;
      }
    })();

    const fxObj =
      rec.fx_snapshot && typeof rec.fx_snapshot === "object"
        ? (rec.fx_snapshot as Record<string, unknown>)
        : {};
    const rateStr =
      typeof fxObj.rate === "string"
        ? fxObj.rate
        : typeof rec.rate === "string"
          ? rec.rate
          : "1";
    const observedDate =
      typeof fxObj.observed_at_utc === "string"
        ? fxObj.observed_at_utc.slice(0, 10)
        : typeof fxObj.observed_at === "string"
          ? fxObj.observed_at.slice(0, 10)
          : typeof fxObj.as_of_date === "string"
            ? fxObj.as_of_date
            : null;
    if (lineCurrency !== safeCurrency || observedDate) {
      fxDatesSet.add(
        `${lineCurrency} -> ${safeCurrency} @ ${rateStr}${observedDate ? ` (${observedDate})` : ""}`
      );
    }

    const unitBasisRaw = String(rec.unit_basis ?? "GROUP_FLAT");
    const unitBasis: UnitBasis =
      unitBasisRaw === "PER_PERSON" ||
      unitBasisRaw === "PER_PERSON_PER_DAY" ||
      unitBasisRaw === "PER_ROOM_PER_NIGHT" ||
      unitBasisRaw === "PER_VEHICLE_OR_TRIP" ||
      unitBasisRaw === "GROUP_FLAT"
        ? unitBasisRaw
        : "GROUP_FLAT";

    const unitAmount =
      typeof rec.unit_amount === "string" && /^\d+(\.\d+)?$/.test(rec.unit_amount)
        ? rec.unit_amount
        : minorStrToDecimalForCurrency(String(rec.unit_amount_minor ?? "0"), lineCurrency);

    lines.push({
      line_id: lineId,
      level,
      source_ref_id: sourceRefId || lineId,
      category: String(rec.category ?? "ESTIMATE"),
      unit_basis: unitBasis,
      unit_amount: unitAmount,
      currency: lineCurrency,
      rate: lineCurrency === safeCurrency ? "1" : rateStr,
      days_applied: typeof rec.days_applied === "number" ? Math.max(1, rec.days_applied) : 1,
      nights_applied: typeof rec.nights_applied === "number" ? Math.max(0, rec.nights_applied) : 1,
      room_capacity: typeof rec.room_capacity === "number" ? Math.max(1, rec.room_capacity) : 2,
      vehicle_capacity:
        typeof rec.vehicle_capacity === "number" ? Math.max(1, rec.vehicle_capacity) : 4,
      trips_count: typeof rec.trips_count === "number" ? Math.max(1, rec.trips_count) : 1,
      included_in_main_ticket: Boolean(rec.included_in_main_ticket),
      ...(level === "COUNTRY_VISA"
        ? {
            country_code: String(rec.country_code ?? "XX"),
            is_reentry_surcharge: Boolean(rec.is_reentry_surcharge),
          }
        : {}),
    });
  }

  // Add synthetic cost lines for stop / overlap-lodging / transit / day-trip direct estimates
  // mirroring backend `StoredCandidateRoute.to_cost_input()` separate coverage semantics.
  for (const stop of domainRoute.main_stops) {
    if (!coveredStopIds.has(stop.stop_id) && stop.estimated_minor !== null) {
      const id = `stop-${stop.stop_id}`;
      if (!usedIds.has(id)) {
        usedIds.add(id);
        lines.push({
          line_id: id,
          level: "DESTINATION_MAIN_STOP",
          source_ref_id: stop.stop_id,
          category: "LODGING",
          unit_basis: "GROUP_FLAT",
          unit_amount: minorStrToDecimalForCurrency(String(stop.estimated_minor), safeCurrency),
          currency: safeCurrency,
          rate: "1",
          included_in_main_ticket: false,
        });
      }
    }
    const overlapMinorStr = String(stop.overlap_lodging_minor ?? "0").trim();
    const overlapMinor = /^\d+$/.test(overlapMinorStr) ? BigInt(overlapMinorStr) : 0n;
    if (overlapMinor > 0n && !coveredOverlapStopIds.has(stop.stop_id)) {
      const overlapId = `overlap-${stop.stop_id}`;
      if (!usedIds.has(overlapId)) {
        usedIds.add(overlapId);
        lines.push({
          line_id: overlapId,
          level: "DESTINATION_MAIN_STOP",
          source_ref_id: stop.stop_id,
          category: "OVERLAP_LODGING",
          unit_basis: "GROUP_FLAT",
          unit_amount: minorStrToDecimalForCurrency(overlapMinor.toString(), safeCurrency),
          currency: safeCurrency,
          rate: "1",
          included_in_main_ticket: false,
        });
      }
    }
  }
  for (const transit of domainRoute.transits) {
    if (!coveredTransitIds.has(transit.transit_id) && transit.estimated_minor !== null) {
      const id = `transit-${transit.transit_id}`;
      if (!usedIds.has(id)) {
        usedIds.add(id);
        lines.push({
          line_id: id,
          level: "INTERNAL_TRANSIT",
          source_ref_id: transit.transit_id,
          category: "TRANSIT",
          unit_basis: "GROUP_FLAT",
          unit_amount: minorStrToDecimalForCurrency(String(transit.estimated_minor), safeCurrency),
          currency: safeCurrency,
          rate: "1",
          included_in_main_ticket: transit.included_in_main_ticket,
        });
      }
    }
  }
  for (const dt of domainRoute.day_trips) {
    if (!coveredDayTripIds.has(dt.day_trip_id) && dt.estimated_minor !== null) {
      const id = `dt-${dt.day_trip_id}`;
      if (!usedIds.has(id)) {
        usedIds.add(id);
        lines.push({
          line_id: id,
          level: "DESTINATION_DAY_TRIP",
          source_ref_id: dt.day_trip_id,
          category: "DAY_TRIP",
          unit_basis: "GROUP_FLAT",
          unit_amount: minorStrToDecimalForCurrency(String(dt.estimated_minor), safeCurrency),
          currency: safeCurrency,
          rate: "1",
          included_in_main_ticket: false,
        });
      }
    }
  }

  let rollup: RouteRollupResultTs;
  try {
    rollup = rollupCandidateRouteTs({
      tripCurrency: safeCurrency,
      travelers: Math.max(1, domainRoute.expected_travelers),
      totalDays: Math.max(1, domainRoute.total_days),
      lines,
    });
  } catch {
    rollup = {
      destinationTotalMinor: 0n,
      internalTransitTotalMinor: 0n,
      countryVisaTotalMinor: 0n,
      tripLevelTotalMinor: 0n,
      groupTotalMinor: 0n,
      perPersonMinor: 0n,
      perPersonPerDayMinor: 0n,
      includedInMainTicketLineIds: [],
    };
  }

  return {
    validation,
    rollup,
    fxDates: [...fxDatesSet],
  };
}

const HAVERSINE_SPEED_KMH: Readonly<Record<string, number>> = {
  PLANE: 720,
  TRAIN: 110,
  CAR: 75,
  BUS: 60,
  FERRY: 35,
  BIKE: 16,
  WALK: 4.5,
};

/**
 * Pure-TS Hermes-safe Haversine fallback estimator for offline / degraded routing
 * (`HAVERSINE_OFFLINE`), mirroring backend deterministic fallback speeds.
 */
export function estimateHaversineOffline(params: {
  readonly originLat: number;
  readonly originLon: number;
  readonly destLat: number;
  readonly destLon: number;
  readonly mode: "CAR" | "BUS" | "TRAIN" | "PLANE" | "FERRY" | "WALK" | "BIKE";
}): {
  readonly distanceKm: number;
  readonly durationMinutes: number;
  readonly sourceType: "HAVERSINE_OFFLINE";
  readonly attributionText: string;
} {
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(params.destLat - params.originLat);
  const dLon = toRad(params.destLon - params.originLon);
  const lat1 = toRad(params.originLat);
  const lat2 = toRad(params.destLat);
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
  const distanceKm = Math.round(6371 * c * 10) / 10;
  const speed = HAVERSINE_SPEED_KMH[params.mode] ?? 60;
  const durationMinutes = Math.max(5, Math.round((distanceKm / speed) * 60));
  return {
    distanceKm,
    durationMinutes,
    sourceType: "HAVERSINE_OFFLINE",
    attributionText: "Offline Haversine distance estimate",
  };
}

/**
 * Pure-TS Haversine distance in meters for offline 100m soft-duplicate detection.
 */
export function haversineMeters(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number
): number {
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
  return Math.round(6371000 * c);
}

const styles = StyleSheet.create({
  chip: {
    alignSelf: "flex-start",
    borderRadius: radii.pill,
    borderWidth: 1,
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.xs,
  },
  chipText: {
    fontSize: typography.caption,
    fontWeight: "600",
  },
});
