/**
 * Pure TypeScript, Hermes-safe IANA temporal, DST probing, and effective trip-state domain
 * module (ADR-005 / TIME-01 + R1.2-B1).
 *
 * Uses standard `Intl.DateTimeFormat` with zero `node:*` imports, zero `Buffer` usage,
 * zero ambient clock calls, and zero third-party date/timezone dependencies so offline
 * mobile clients match backend Python `ZoneInfo` semantics bit-for-bit.
 */

export const TIME_RULE_SET_VERSION = "time-rules/v1";

export type LocalTimeStatus = "UNAMBIGUOUS" | "AMBIGUOUS_LOCAL_TIME" | "NONEXISTENT_LOCAL_TIME";
export type AmbiguousPolicy = "REJECT" | "EARLIER" | "LATER";
export type NonexistentPolicy = "REJECT" | "NEXT_VALID" | "SHIFT_FORWARD";
export type EffectiveTripState = "PLANNING" | "ACTIVE" | "COMPLETED";

export class TimeDomainErrorTs extends Error {
  public readonly code: string;

  constructor(code: string, message: string) {
    super(`${code}: ${message}`);
    this.name = "TimeDomainErrorTs";
    this.code = code;
  }
}

export interface TsLocalTimeCandidate {
  readonly utc_iso: string;
  readonly utc_ms: number;
  readonly offset_seconds: number;
  readonly fold: 0 | 1;
  readonly local_date: string;
  readonly local_time: string;
}

export interface TsLocalTimeProbe {
  readonly status: LocalTimeStatus;
  readonly candidates: readonly TsLocalTimeCandidate[];
  readonly next_valid_utc_iso: string | null;
  readonly next_valid_candidate: TsLocalTimeCandidate | null;
  readonly shifted_after_gap_utc_iso: string | null;
  readonly shifted_after_gap_candidate: TsLocalTimeCandidate | null;
  readonly gap_duration_seconds: number;
}

export interface DatelineTransitEvaluation {
  readonly elapsed_minutes: number;
  readonly local_calendar_day_delta: number;
  readonly day_delta_badge: string;
}

const formatterCache = new Map<string, Intl.DateTimeFormat>();
const RAW_OFFSET_TZ_RE = /^(?:UTC|GMT)?[+-]\d{1,2}(?::?\d{2})?$/i;
const STRICT_UTC_ISO_RE =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.000)?(Z|\+00:00|-00:00)$/;
const STRICT_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const STRICT_TIME_RE = /^(\d{2}):(\d{2})(?::(\d{2}))?$/;

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function pad4(n: number): string {
  return String(n).padStart(4, "0");
}

export function validateIanaTimezoneTs(ianaTimezone: unknown): string {
  if (
    typeof ianaTimezone !== "string" ||
    ianaTimezone.length === 0 ||
    ianaTimezone.trim() !== ianaTimezone
  ) {
    throw new TimeDomainErrorTs(
      "INVALID_IANA_TIMEZONE",
      `Invalid timezone: ${String(ianaTimezone)}`
    );
  }
  if (RAW_OFFSET_TZ_RE.test(ianaTimezone)) {
    throw new TimeDomainErrorTs(
      "INVALID_IANA_TIMEZONE",
      `Raw offset timezone is not a canonical IANA identifier: ${ianaTimezone}`
    );
  }
  if (ianaTimezone !== "UTC" && !ianaTimezone.includes("/")) {
    throw new TimeDomainErrorTs(
      "INVALID_IANA_TIMEZONE",
      `Timezone ${ianaTimezone} is not a canonical Area/Location IANA identifier.`
    );
  }
  try {
    getFormatter(ianaTimezone);
  } catch {
    throw new TimeDomainErrorTs(
      "INVALID_IANA_TIMEZONE",
      `Timezone ${ianaTimezone} is not a recognized IANA identifier.`
    );
  }
  return ianaTimezone;
}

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

export interface LocalWallParts {
  readonly year: number;
  readonly month: number;
  readonly day: number;
  readonly hour: number;
  readonly minute: number;
  readonly second: number;
  readonly local_date: string;
  readonly local_time: string;
  readonly wall_ms: number;
}

export function utcMsToLocalWallPartsTs(utcMs: number, ianaTimezone: string): LocalWallParts {
  validateIanaTimezoneTs(ianaTimezone);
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
  return {
    year,
    month,
    day,
    hour,
    minute,
    second,
    local_date: `${pad4(year)}-${pad2(month)}-${pad2(day)}`,
    local_time: `${pad2(hour)}:${pad2(minute)}:${pad2(second)}`,
    wall_ms: Date.UTC(year, month - 1, day, hour, minute, second),
  };
}

function utcMsToLocalWallMs(utcMs: number, ianaTimezone: string): number {
  return utcMsToLocalWallPartsTs(utcMs, ianaTimezone).wall_ms;
}

export function offsetSecondsAtUtcTs(utcMs: number, ianaTimezone: string): number {
  return Math.round((utcMsToLocalWallMs(utcMs, ianaTimezone) - utcMs) / 1000);
}

function offsetMsAtUtc(utcMs: number, ianaTimezone: string): number {
  return utcMsToLocalWallMs(utcMs, ianaTimezone) - utcMs;
}

export function formatUtcIsoTs(utcMs: number): string {
  return new Date(utcMs).toISOString().replace(".000Z", "Z");
}

export function parseStrictUtcIsoTs(raw: unknown, errorCode = "INVALID_UTC_INSTANT"): {
  readonly utc_ms: number;
  readonly utc_iso: string;
} {
  if (typeof raw !== "string") {
    throw new TimeDomainErrorTs(errorCode, `Expected UTC ISO string (got ${typeof raw}).`);
  }
  const match = STRICT_UTC_ISO_RE.exec(raw);
  if (!match) {
    throw new TimeDomainErrorTs(errorCode, `Timestamp must be strict UTC ISO-8601: ${raw}`);
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = Number(match[6]);
  const utcMs = Date.UTC(year, month - 1, day, hour, minute, second);
  const check = new Date(utcMs);
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() + 1 !== month ||
    check.getUTCDate() !== day ||
    check.getUTCHours() !== hour ||
    check.getUTCMinutes() !== minute ||
    check.getUTCSeconds() !== second
  ) {
    throw new TimeDomainErrorTs(errorCode, `Invalid calendar date/time in UTC timestamp: ${raw}`);
  }
  return { utc_ms: utcMs, utc_iso: formatUtcIsoTs(utcMs) };
}

function parseIsoDate(dateStr: string): [number, number, number] {
  const match = STRICT_DATE_RE.exec(dateStr);
  if (!match) {
    throw new TimeDomainErrorTs("INVALID_LOCAL_DATE", `Invalid ISO date: ${dateStr}`);
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const dt = new Date(Date.UTC(year, month - 1, day));
  if (
    dt.getUTCFullYear() !== year ||
    dt.getUTCMonth() + 1 !== month ||
    dt.getUTCDate() !== day
  ) {
    throw new TimeDomainErrorTs("INVALID_LOCAL_DATE", `Nonexistent calendar date: ${dateStr}`);
  }
  return [year, month, day];
}

function parseIsoTime(timeStr: string): [number, number, number] {
  const match = STRICT_TIME_RE.exec(timeStr);
  if (!match) {
    throw new TimeDomainErrorTs("INVALID_LOCAL_TIME", `Invalid ISO local time: ${timeStr}`);
  }
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  const second = Number(match[3] ?? "0");
  if (hour > 23 || minute > 59 || second > 59) {
    throw new TimeDomainErrorTs("INVALID_LOCAL_TIME", `Local time out of range: ${timeStr}`);
  }
  return [hour, minute, second];
}

function buildCandidate(utcMs: number, ianaTimezone: string, fold: 0 | 1): TsLocalTimeCandidate {
  const local = utcMsToLocalWallPartsTs(utcMs, ianaTimezone);
  return {
    utc_iso: formatUtcIsoTs(utcMs),
    utc_ms: utcMs,
    offset_seconds: Math.round((local.wall_ms - utcMs) / 1000),
    fold,
    local_date: local.local_date,
    local_time: local.local_time,
  };
}

export function probeLocalTimeTs(
  localDateIso: string,
  localTimeIso: string,
  ianaTimezone: string
): TsLocalTimeProbe {
  validateIanaTimezoneTs(ianaTimezone);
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
      candidates: [buildCandidate(utcMs, ianaTimezone, 0)],
      next_valid_utc_iso: null,
      next_valid_candidate: null,
      shifted_after_gap_utc_iso: null,
      shifted_after_gap_candidate: null,
      gap_duration_seconds: 0,
    };
  }
  if (sortedUtc.length >= 2) {
    const first = sortedUtc[0]!;
    const second = sortedUtc[1]!;
    return {
      status: "AMBIGUOUS_LOCAL_TIME",
      candidates: [
        buildCandidate(first, ianaTimezone, 0),
        buildCandidate(second, ianaTimezone, 1),
      ],
      next_valid_utc_iso: null,
      next_valid_candidate: null,
      shifted_after_gap_utc_iso: null,
      shifted_after_gap_candidate: null,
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
  const preOffsetMs = offsetMsAtUtc(firstValidMs - 1000, ianaTimezone);
  const postOffsetMs = offsetMsAtUtc(firstValidMs, ianaTimezone);
  const gapSec = Math.round((postOffsetMs - preOffsetMs) / 1000);
  const shiftedMs = Math.max(targetWallMs - preOffsetMs, firstValidMs);

  const nextValidCand = buildCandidate(firstValidMs, ianaTimezone, 0);
  const shiftedCand = buildCandidate(shiftedMs, ianaTimezone, 0);
  return {
    status: "NONEXISTENT_LOCAL_TIME",
    candidates: [],
    next_valid_utc_iso: nextValidCand.utc_iso,
    next_valid_candidate: nextValidCand,
    shifted_after_gap_utc_iso: shiftedCand.utc_iso,
    shifted_after_gap_candidate: shiftedCand,
    gap_duration_seconds: Math.max(0, gapSec),
  };
}

export function resolveLocalTimeTs(
  localDateIso: string,
  localTimeIso: string,
  ianaTimezone: string,
  options?: {
    readonly ambiguous_policy?: AmbiguousPolicy;
    readonly nonexistent_policy?: NonexistentPolicy;
  }
): TsLocalTimeCandidate {
  const ambiguousPolicy = options?.ambiguous_policy ?? "REJECT";
  const nonexistentPolicy = options?.nonexistent_policy ?? "REJECT";
  const probe = probeLocalTimeTs(localDateIso, localTimeIso, ianaTimezone);

  if (probe.status === "UNAMBIGUOUS") {
    return probe.candidates[0]!;
  }
  if (probe.status === "AMBIGUOUS_LOCAL_TIME") {
    if (ambiguousPolicy === "REJECT") {
      throw new TimeDomainErrorTs(
        "AMBIGUOUS_LOCAL_TIME",
        `Local time ${localDateIso}T${localTimeIso} in ${ianaTimezone} occurs twice during DST fall-back.`
      );
    }
    if (ambiguousPolicy === "EARLIER") {
      return probe.candidates[0]!;
    }
    if (ambiguousPolicy === "LATER") {
      return probe.candidates[1]!;
    }
    throw new TimeDomainErrorTs(
      "INVALID_AMBIGUOUS_POLICY",
      `Unsupported ambiguous_policy: ${String(ambiguousPolicy)}`
    );
  }
  if (nonexistentPolicy === "REJECT") {
    throw new TimeDomainErrorTs(
      "NONEXISTENT_LOCAL_TIME",
      `Local time ${localDateIso}T${localTimeIso} in ${ianaTimezone} does not exist during DST spring-forward.`
    );
  }
  if (nonexistentPolicy === "NEXT_VALID") {
    if (!probe.next_valid_candidate) {
      throw new TimeDomainErrorTs("MISSING_GAP_CANDIDATE", "Missing next_valid_candidate.");
    }
    return probe.next_valid_candidate;
  }
  if (nonexistentPolicy === "SHIFT_FORWARD") {
    if (!probe.shifted_after_gap_candidate) {
      throw new TimeDomainErrorTs(
        "MISSING_GAP_CANDIDATE",
        "Missing shifted_after_gap_candidate."
      );
    }
    return probe.shifted_after_gap_candidate;
  }
  throw new TimeDomainErrorTs(
    "INVALID_NONEXISTENT_POLICY",
    `Unsupported nonexistent_policy: ${String(nonexistentPolicy)}`
  );
}

/**
 * Pure TypeScript mirror of Python `compute_effective_trip_state` (AC-ST02 / ADR-005).
 *
 * Evaluates strictly against supplied boundary UTC instants and supplied `now_utc` with
 * exact boundary equality (`>=`), zero backward ACTIVE/COMPLETED regression, complete
 * invariance to `device_timezone`, and zero ambient clock or anchor persistence.
 */
export function computeEffectiveTripStateTs(params: {
  readonly stored_state: EffectiveTripState;
  readonly start_boundary_utc: string;
  readonly end_boundary_utc: string;
  readonly now_utc: string;
  readonly device_timezone?: string;
}): EffectiveTripState {
  const { stored_state, start_boundary_utc, end_boundary_utc, now_utc } = params;
  if (
    stored_state !== "PLANNING" &&
    stored_state !== "ACTIVE" &&
    stored_state !== "COMPLETED"
  ) {
    throw new TimeDomainErrorTs(
      "INVALID_STORED_STATE",
      `Unsupported stored_state: ${String(stored_state)}`
    );
  }
  validateIanaTimezoneTs(params.device_timezone ?? "UTC");
  const startParsed = parseStrictUtcIsoTs(start_boundary_utc, "INVALID_BOUNDARY_UTC");
  const endParsed = parseStrictUtcIsoTs(end_boundary_utc, "INVALID_BOUNDARY_UTC");
  if (endParsed.utc_ms < startParsed.utc_ms) {
    throw new TimeDomainErrorTs(
      "INVALID_TRIP_BOUNDARY_RANGE",
      "end_boundary_utc must not precede start_boundary_utc."
    );
  }
  const nowParsed = parseStrictUtcIsoTs(now_utc, "NON_UTC_NOW");

  if (stored_state === "COMPLETED" || nowParsed.utc_ms >= endParsed.utc_ms) {
    return "COMPLETED";
  }
  if (stored_state === "ACTIVE" || nowParsed.utc_ms >= startParsed.utc_ms) {
    return "ACTIVE";
  }
  return "PLANNING";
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
