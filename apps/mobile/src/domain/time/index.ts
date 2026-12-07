/**
 * Pure TypeScript, Hermes-safe IANA temporal & DST probing domain module (ADR-005 / TIME-01).
 *
 * Uses standard `Intl.DateTimeFormat` with zero `node:*` imports, zero `Buffer` usage,
 * and zero third-party date/timezone dependencies so offline mobile clients match
 * backend Python `ZoneInfo` DST gap/fold detection and dateline crossing semantics.
 */

export const TIME_RULE_SET_VERSION = "time-rules/v1";

export type LocalTimeStatus = "UNAMBIGUOUS" | "AMBIGUOUS_LOCAL_TIME" | "NONEXISTENT_LOCAL_TIME";

export interface TsLocalTimeCandidate {
  readonly utc_iso: string;
  readonly utc_ms: number;
  readonly offset_seconds: number;
  readonly fold: 0 | 1;
}

export interface TsLocalTimeProbe {
  readonly status: LocalTimeStatus;
  readonly candidates: readonly TsLocalTimeCandidate[];
  readonly next_valid_utc_iso: string | null;
  readonly gap_duration_seconds: number;
}

export interface DatelineTransitEvaluation {
  readonly elapsed_minutes: number;
  readonly local_calendar_day_delta: number;
  readonly day_delta_badge: string;
}

const formatterCache = new Map<string, Intl.DateTimeFormat>();

function getFormatter(ianaTimezone: string): Intl.DateTimeFormat {
  let fmt = formatterCache.get(ianaTimezone);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: ianaTimezone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    formatterCache.set(ianaTimezone, fmt);
  }
  return fmt;
}

function utcMsToLocalWallMs(utcMs: number, ianaTimezone: string): number {
  const parts = getFormatter(ianaTimezone).formatToParts(new Date(utcMs));
  let year = 0;
  let month = 0;
  let day = 0;
  let hour = 0;
  let minute = 0;
  let second = 0;
  for (const part of parts) {
    if (part.type === "year") year = Number(part.value);
    else if (part.type === "month") month = Number(part.value);
    else if (part.type === "day") day = Number(part.value);
    else if (part.type === "hour") hour = Number(part.value) % 24;
    else if (part.type === "minute") minute = Number(part.value);
    else if (part.type === "second") second = Number(part.value);
  }
  return Date.UTC(year, month - 1, day, hour, minute, second);
}

function offsetMsAtUtc(utcMs: number, ianaTimezone: string): number {
  return utcMsToLocalWallMs(utcMs, ianaTimezone) - utcMs;
}

function formatUtcIso(utcMs: number): string {
  return new Date(utcMs).toISOString().replace(".000Z", "Z");
}

function parseIsoDate(dateStr: string): [number, number, number] {
  const parts = dateStr.split("-").map(Number);
  return [parts[0] ?? 0, parts[1] ?? 1, parts[2] ?? 1];
}

function parseIsoTime(timeStr: string): [number, number, number] {
  const parts = timeStr.split(":").map(Number);
  return [parts[0] ?? 0, parts[1] ?? 0, parts[2] ?? 0];
}

export function probeLocalTimeTs(
  localDateIso: string,
  localTimeIso: string,
  ianaTimezone: string
): TsLocalTimeProbe {
  const [year, month, day] = parseIsoDate(localDateIso);
  const [hour, minute, second] = parseIsoTime(localTimeIso);
  const targetWallMs = Date.UTC(year, month - 1, day, hour, minute, second);

  const sampleOffsets = new Set<number>([
    offsetMsAtUtc(targetWallMs - 24 * 3600_000, ianaTimezone),
    offsetMsAtUtc(targetWallMs - 12 * 3600_000, ianaTimezone),
    offsetMsAtUtc(targetWallMs, ianaTimezone),
    offsetMsAtUtc(targetWallMs + 12 * 3600_000, ianaTimezone),
    offsetMsAtUtc(targetWallMs + 24 * 3600_000, ianaTimezone),
  ]);

  const matchingUtc = new Set<number>();
  for (const offMs of sampleOffsets) {
    const candidateUtc = targetWallMs - offMs;
    if (utcMsToLocalWallMs(candidateUtc, ianaTimezone) === targetWallMs) {
      matchingUtc.add(candidateUtc);
    }
  }

  const sortedUtc = Array.from(matchingUtc).sort((a, b) => a - b);
  if (sortedUtc.length === 1) {
    const utcMs = sortedUtc[0]!;
    return {
      status: "UNAMBIGUOUS",
      candidates: [
        {
          utc_iso: formatUtcIso(utcMs),
          utc_ms: utcMs,
          offset_seconds: Math.round(offsetMsAtUtc(utcMs, ianaTimezone) / 1000),
          fold: 0,
        },
      ],
      next_valid_utc_iso: null,
      gap_duration_seconds: 0,
    };
  }
  if (sortedUtc.length >= 2) {
    const first = sortedUtc[0]!;
    const second = sortedUtc[1]!;
    return {
      status: "AMBIGUOUS_LOCAL_TIME",
      candidates: [
        {
          utc_iso: formatUtcIso(first),
          utc_ms: first,
          offset_seconds: Math.round(offsetMsAtUtc(first, ianaTimezone) / 1000),
          fold: 0,
        },
        {
          utc_iso: formatUtcIso(second),
          utc_ms: second,
          offset_seconds: Math.round(offsetMsAtUtc(second, ianaTimezone) / 1000),
          fold: 1,
        },
      ],
      next_valid_utc_iso: null,
      gap_duration_seconds: 0,
    };
  }

  // NONEXISTENT_LOCAL_TIME: binary search exact first valid UTC second after the gap.
  let lo = Math.floor((targetWallMs - 36 * 3600_000) / 1000);
  let hi = Math.floor((targetWallMs + 36 * 3600_000) / 1000);
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (utcMsToLocalWallMs(mid * 1000, ianaTimezone) >= targetWallMs) {
      hi = mid;
    } else {
      lo = mid + 1;
    }
  }
  const firstValidMs = lo * 1000;
  const gapSec = Math.round(
    (offsetMsAtUtc(firstValidMs, ianaTimezone) - offsetMsAtUtc(firstValidMs - 1000, ianaTimezone)) /
      1000
  );
  return {
    status: "NONEXISTENT_LOCAL_TIME",
    candidates: [],
    next_valid_utc_iso: formatUtcIso(firstValidMs),
    gap_duration_seconds: Math.max(0, gapSec),
  };
}

export function evaluateDatelineTransitTs(params: {
  readonly departure: {
    readonly local_date: string;
    readonly local_time: string;
    readonly iana_timezone: string;
  };
  readonly arrival: {
    readonly local_date: string;
    readonly local_time: string;
    readonly iana_timezone: string;
  };
}): DatelineTransitEvaluation {
  const depProbe = probeLocalTimeTs(
    params.departure.local_date,
    params.departure.local_time,
    params.departure.iana_timezone
  );
  const arrProbe = probeLocalTimeTs(
    params.arrival.local_date,
    params.arrival.local_time,
    params.arrival.iana_timezone
  );
  if (depProbe.status !== "UNAMBIGUOUS" || arrProbe.status !== "UNAMBIGUOUS") {
    throw new Error("Expected unambiguous transit endpoints.");
  }
  const depUtc = depProbe.candidates[0]!.utc_ms;
  const arrUtc = arrProbe.candidates[0]!.utc_ms;
  if (arrUtc <= depUtc) {
    throw new Error("Arrival UTC instant must be strictly after departure UTC instant.");
  }
  const elapsedMinutes = Math.floor((arrUtc - depUtc) / 60_000);
  const [dy, dm, dd] = parseIsoDate(params.departure.local_date);
  const [ay, am, ad] = parseIsoDate(params.arrival.local_date);
  const dayDelta = Math.round(
    (Date.UTC(ay, am - 1, ad) - Date.UTC(dy, dm - 1, dd)) / 86_400_000
  );
  let badge = "";
  if (dayDelta < 0) {
    badge = dayDelta === -1 ? "(-1 day)" : `(${dayDelta} days)`;
  } else if (dayDelta > 0) {
    badge = dayDelta === 1 ? "(+1 day)" : `(+${dayDelta} days)`;
  }
  return {
    elapsed_minutes: elapsedMinutes,
    local_calendar_day_delta: dayDelta,
    day_delta_badge: badge,
  };
}
