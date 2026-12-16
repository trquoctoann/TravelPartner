import { safeFormatMinor } from "@/features/r1_1/shared";
/** Incomplete rollups are known subtotals, never a zero-valued complete estimate. */
export function comparisonAmount(minor: bigint, currency: string, complete: boolean): string {
    if (!complete && minor === 0n)
        return "Unknown · Estimate incomplete";
    return `${safeFormatMinor(minor, currency)}${complete ? "" : " · Known subtotal, incomplete"}`;
}
