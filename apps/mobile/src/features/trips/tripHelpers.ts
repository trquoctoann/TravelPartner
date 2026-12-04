import type { SyncBadge } from "@/platform/sync/syncStore";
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
