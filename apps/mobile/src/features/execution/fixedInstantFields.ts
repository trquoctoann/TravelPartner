import { formatUtcIsoTs, parseStrictUtcIsoTs } from "@/domain/time";

/** Match B4's end-authoritative whole-minute projection; never round stored UTC seconds. */
function intervalMinutes(fields: Readonly<Record<string, unknown>>): string | null {
    try {
        const elapsed = parseStrictUtcIsoTs(fields.end_utc).utc_ms - parseStrictUtcIsoTs(fields.start_utc).utc_ms;
        return elapsed > 0 ? String(Math.max(1, Math.floor(elapsed / 60_000))) : null;
    } catch { return null; }
}

export function editFixedInstant(fields: Readonly<Record<string, unknown>>, field: string, value: string): Record<string, string> {
    const patch: Record<string, string> = { [field]: value };
    if (fields.time_basis !== "FIXED_INSTANT") return patch;
    if (field === "duration_minutes" && /^\d+$/.test(value) && Number(value) >= 1 && Number(value) <= 10080) {
        try { patch.end_utc = formatUtcIsoTs(parseStrictUtcIsoTs(fields.start_utc).utc_ms + Number(value) * 60_000); }
        catch { /* Preserve typed input; validation blocks an invalid start/interval. */ }
    } else if (field === "start_utc" || field === "end_utc") {
        patch.duration_minutes = intervalMinutes({ ...fields, ...patch }) ?? "";
    }
    return patch;
}

export function fixedInstantError(fields: Readonly<Record<string, unknown>>): string | null {
    if (fields.time_basis !== "FIXED_INSTANT") return null;
    const duration = String(fields.duration_minutes ?? "");
    if (!/^\d+$/.test(duration) || Number(duration) < 1 || Number(duration) > 10080) return "Enter 1–10080 whole minutes.";
    if (intervalMinutes(fields) !== String(Number(duration))) return "Duration differs from the UTC interval. Edit duration or an interval boundary to review again.";
    return null;
}
