import {
  parseStrictUtcIsoTs,
  utcMsToLocalWallPartsTs,
  validateIanaTimezoneTs,
} from "@/domain/time";
import { safeFormatMinor, type ChipTone } from "@/features/r1_1/shared";
import type { SyncBadge } from "@/platform/sync/syncStore";
import type { TrustedClockEvaluation } from "@/platform/time/trustedClock";
import type { SyncStatus } from "@/shared/ui/SyncStatusBadge";

/** Exact ADR-005 `iso4217-subset/v1` currency allowlist aligned with FastAPI backend validators. */
export const SUPPORTED_CURRENCIES_V1 = new Set<string>([
  "VND",
  "JPY",
  "KRW",
  "USD",
  "EUR",
  "SGD",
  "THB",
  "GBP",
  "AUD",
  "CAD",
  "CHF",
  "CNY",
  "HKD",
  "TWD",
  "KWD",
  "BHD",
  "OMR",
  "JOD",
  "TND",
]);

export function mapSyncBadgeToStatus(badge: SyncBadge): SyncStatus {
  switch (badge) {
    case "Synced":
      return "synced";
    case "Conflict":
      return "conflict";
    case "Sync failed":
      return "failed";
    case "Pending sync":
    default:
      return "pending";
  }
}

export function isSupportedCurrency(code: string): boolean {
  return SUPPORTED_CURRENCIES_V1.has(code.trim().toUpperCase());
}

export function parseExpectedTravelers(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) {
    return null;
  }
  const value = Number.parseInt(trimmed, 10);
  if (!Number.isInteger(value) || value < 1 || value > 20) {
    return null;
  }
  return value;
}

export function formatTripPhaseLabel(status: string): string {
  switch (status.trim().toUpperCase()) {
    case "EXPLORING":
      return "Exploring";
    case "PLANNING":
      return "Planning";
    case "ACTIVE":
      return "Active";
    case "COMPLETED":
      return "Completed";
    case "CANCELLED":
      return "Cancelled";
    case "ARCHIVED":
      return "Archived";
    default:
      return status.replace(/[_-]+/g, " ").trim() || "Unknown";
  }
}

export function tripPhaseChipTone(status: string): ChipTone {
  switch (status.trim().toUpperCase()) {
    case "ACTIVE":
      return "success";
    case "PLANNING":
    case "EXPLORING":
      return "info";
    case "CANCELLED":
      return "warning";
    case "COMPLETED":
    case "ARCHIVED":
    default:
      return "neutral";
  }
}

export function formatTravelerCount(count: number): string {
  return count === 1 ? "1 traveler" : `${count} travelers`;
}

/**
 * Formats a UTC ISO boundary instant into the exact local calendar date (`YYYY-MM-DD`) in its
 * own accepted IANA boundary timezone using pure `@/domain/time` helpers.
 *
 * Strictly never slices raw UTC strings as local dates and never substitutes device/home
 * timezone. If no valid IANA boundary timezone is present, returns explicit `YYYY-MM-DD (UTC)`.
 */
export function formatBoundaryLocalDate(
  utcIso: string | null | undefined,
  boundaryTimezone: string | null | undefined
): string | null {
  if (typeof utcIso !== "string" || utcIso.trim().length === 0) {
    return null;
  }
  const trimmed = utcIso.trim();
  let utcMs: number;
  try {
    utcMs = parseStrictUtcIsoTs(trimmed).utc_ms;
  } catch {
    if (!/(?:Z|[+-]00:00)$/.test(trimmed)) {
      return null;
    }
    const parsed = Date.parse(trimmed);
    if (!Number.isFinite(parsed)) {
      return null;
    }
    utcMs = parsed;
  }

  const trimmedTz = typeof boundaryTimezone === "string" ? boundaryTimezone.trim() : "";
  if (trimmedTz.length > 0) {
    try {
      const validTz = validateIanaTimezoneTs(trimmedTz);
      return utcMsToLocalWallPartsTs(utcMs, validTz).local_date;
    } catch {
      // Unrecognized or invalid IANA timezone: fall back explicitly to labeled UTC, never device tz.
    }
  }
  return `${utcMsToLocalWallPartsTs(utcMs, "UTC").local_date} (UTC)`;
}

export function formatTripDateSpan(
  startAtUtc: string | null | undefined,
  endAtUtc: string | null | undefined,
  startTimezone?: string | null,
  endTimezone?: string | null
): string {
  const startDate = formatBoundaryLocalDate(startAtUtc, startTimezone);
  const endDate = formatBoundaryLocalDate(endAtUtc, endTimezone);
  if (startDate && endDate) {
    return `${startDate} to ${endDate}`;
  }
  if (startDate) {
    return `Starts ${startDate}`;
  }
  if (endDate) {
    return `Ends ${endDate}`;
  }
  return "Dates not set";
}

export function formatBoundaryPoint(
  boundary: unknown,
  fallbackTimezone?: string | null
): string {
  if (boundary && typeof boundary === "object") {
    const rec = boundary as Record<string, unknown>;
    const code = typeof rec.location_code === "string" ? rec.location_code.trim() : "";
    const country = typeof rec.country_code === "string" ? rec.country_code.trim() : "";
    const tz = typeof rec.timezone === "string" ? rec.timezone.trim() : "";
    if (code) {
      const parts = [code, country, tz].filter((p) => p.length > 0);
      return parts.join(" · ");
    }
  }
  if (fallbackTimezone && fallbackTimezone.trim().length > 0) {
    return fallbackTimezone.trim();
  }
  return "Not set";
}

export function extractCandidateRoutePath(routeData: Readonly<Record<string, unknown>>): string {
  const rawStops = Array.isArray(routeData.main_stops) ? routeData.main_stops : [];
  const cities = rawStops
    .filter((entry): entry is Record<string, unknown> => Boolean(entry && typeof entry === "object"))
    .sort((a, b) => {
      const pa = typeof a.position === "number" ? a.position : 0;
      const pb = typeof b.position === "number" ? b.position : 0;
      return pa - pb;
    })
    .map((entry) => {
      const label =
        typeof entry.city_name === "string" && entry.city_name.trim().length > 0
          ? entry.city_name.trim()
          : typeof entry.city_code === "string"
            ? entry.city_code.trim()
            : "";
      return label;
    })
    .filter((name) => name.length > 0);

  return cities.length > 0 ? cities.join(" → ") : "No stops added yet";
}

export type OverviewPrimaryTarget = "explore" | "plan" | "today" | "details";

export interface OverviewPrimaryAction {
  readonly target: OverviewPrimaryTarget;
  readonly label: string;
}

/**
 * Pure phase-to-navigation primary CTA selector for Trip Overview (zero lifecycle writes).
 * `ARCHIVED` trips never offer "Resume travel".
 */
export function resolveOverviewPrimaryAction(effectiveStatus: string): OverviewPrimaryAction {
  switch (effectiveStatus.trim().toUpperCase()) {
    case "EXPLORING":
      return { target: "explore", label: "Explore route ideas" };
    case "PLANNING":
      return { target: "plan", label: "Continue planning your days" };
    case "ACTIVE":
      return { target: "today", label: "Open Today" };
    case "ARCHIVED":
      return { target: "details", label: "Review archived summary" };
    case "COMPLETED":
    case "CANCELLED":
    default:
      return { target: "plan", label: "Review saved plan" };
  }
}

export function formatClockTrustNote(clock: TrustedClockEvaluation): string {
  if (clock.anchorState === "UNANCHORED_OFFLINE") {
    return "Offline clock unanchored · Live phase transitions paused until server time is verified.";
  }
  if (clock.deviceClockSkewWarning) {
    return "Device clock differs from verified server time · Using trusted server time anchor.";
  }
  return "Verified against trusted server time anchor.";
}

/**
 * Pure BigInt-safe thousands-grouped money display helper built on `safeFormatMinor`.
 * Never coerces canonical minor-unit strings through `Number`, and produces comma-grouped
 * output that wraps cleanly with `softBreak` at 200% font scale on 360dp viewports.
 */
export function formatGroupedMinor(
  minor: bigint | string | number | null | undefined,
  currency: string
): string {
  const raw = safeFormatMinor(minor, currency);
  const spaceIdx = raw.indexOf(" ");
  if (spaceIdx <= 0) {
    return raw;
  }
  const numPart = raw.slice(0, spaceIdx);
  const rest = raw.slice(spaceIdx);
  const sign = numPart.startsWith("-") ? "-" : "";
  const unsigned = sign ? numPart.slice(1) : numPart;
  const dotIdx = unsigned.indexOf(".");
  const intPart = dotIdx >= 0 ? unsigned.slice(0, dotIdx) : unsigned;
  const fracPart = dotIdx >= 0 ? unsigned.slice(dotIdx) : "";
  if (!/^\d+$/.test(intPart)) {
    return raw;
  }
  const groupedInt = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}${groupedInt}${fracPart}${rest}`;
}
