export type TimeBasis = "FIXED_INSTANT" | "FIXED_LOCAL" | "RELATIVE_DAY" | "DATE_ONLY";

export type DstResolutionErrorCode = "AMBIGUOUS_LOCAL_TIME" | "NONEXISTENT_LOCAL_TIME";

export type TimeErrorCode =
  | "INVALID_TIME_BASIS"
  | "INVALID_UTC_INSTANT"
  | "INVALID_LOCAL_DATETIME"
  | "INVALID_LOCAL_TIME"
  | "INVALID_TIMEZONE"
  | "INVALID_OFFSET"
  | "INVALID_DAY_INDEX"
  | "RELATIVE_DAY_MUST_NOT_HAVE_UTC_INSTANT"
  | "INVALID_DATE_ONLY";

export class TimeContractError extends Error {
  readonly code: TimeErrorCode;

  constructor(code: TimeErrorCode, message: string) {
    super(message);
    this.name = "TimeContractError";
    this.code = code;
  }
}

export interface FixedInstantTime {
  readonly time_basis: "FIXED_INSTANT";
  readonly utc_instant: string;
  readonly timezone: string;
  readonly local_datetime: string;
  readonly label?: string;
}

export interface FixedLocalTime {
  readonly time_basis: "FIXED_LOCAL";
  readonly local_datetime: string;
  readonly timezone: string;
  readonly offset_at_confirmation?: string | null;
  readonly disambiguation?: "EARLIER" | "LATER" | "REJECT";
  readonly label?: string;
}

export interface RelativeDayTime {
  readonly time_basis: "RELATIVE_DAY";
  readonly day_index: number;
  readonly local_time: string | null;
  readonly timezone: string | null;
  readonly utc_instant: null;
  readonly label?: string;
}

export interface DateOnlyTime {
  readonly time_basis: "DATE_ONLY";
  readonly date: string;
}

export type TemporalValue = FixedInstantTime | FixedLocalTime | RelativeDayTime | DateOnlyTime;

const UTC_INSTANT_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?Z$/;
const LOCAL_DATETIME_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})$/;
const LOCAL_TIME_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
const DATE_ONLY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const OFFSET_RE = /^[+-](?:[01]\d|2[0-3]):[0-5]\d$/;

function isValidCalendarDate(year: number, month: number, day: number): boolean {
  if (month < 1 || month > 12 || day < 1 || day > 31) {
    return false;
  }
  const probe = new Date(Date.UTC(year, month - 1, day));
  return (
    probe.getUTCFullYear() === year &&
    probe.getUTCMonth() === month - 1 &&
    probe.getUTCDate() === day
  );
}

function isValidWallTime(hour: number, minute: number, second: number): boolean {
  return hour >= 0 && hour <= 23 && minute >= 0 && minute <= 59 && second >= 0 && second <= 59;
}

function assertIsoDateParts(match: RegExpExecArray, errorCode: TimeErrorCode): void {
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (!isValidCalendarDate(year, month, day)) {
    throw new TimeContractError(errorCode, `Nonexistent calendar date: ${match[0]}`);
  }
  if (match[4] !== undefined && match[5] !== undefined && match[6] !== undefined) {
    if (!isValidWallTime(Number(match[4]), Number(match[5]), Number(match[6]))) {
      throw new TimeContractError(errorCode, `Invalid wall time: ${match[0]}`);
    }
  }
}

export function parseTemporalContract(raw: unknown): TemporalValue {
  if (typeof raw !== "object" || raw === null) {
    throw new TimeContractError("INVALID_TIME_BASIS", "Temporal contract must be an object.");
  }
  const obj = raw as Record<string, unknown>;
  const basis = obj.time_basis;

  if (basis === "FIXED_INSTANT") {
    if (typeof obj.utc_instant !== "string") {
      throw new TimeContractError("INVALID_UTC_INSTANT", "utc_instant must be an ISO UTC string.");
    }
    const utcMatch = UTC_INSTANT_RE.exec(obj.utc_instant);
    if (!utcMatch) {
      throw new TimeContractError("INVALID_UTC_INSTANT", "utc_instant must end with 'Z'.");
    }
    assertIsoDateParts(utcMatch, "INVALID_UTC_INSTANT");

    if (typeof obj.local_datetime !== "string") {
      throw new TimeContractError("INVALID_LOCAL_DATETIME", "local_datetime must be a string.");
    }
    const localMatch = LOCAL_DATETIME_RE.exec(obj.local_datetime);
    if (!localMatch) {
      throw new TimeContractError("INVALID_LOCAL_DATETIME", "Invalid local_datetime format.");
    }
    assertIsoDateParts(localMatch, "INVALID_LOCAL_DATETIME");

    if (typeof obj.timezone !== "string" || !obj.timezone.trim()) {
      throw new TimeContractError("INVALID_TIMEZONE", "timezone must be a non-empty IANA name.");
    }
    return {
      time_basis: "FIXED_INSTANT",
      utc_instant: obj.utc_instant,
      timezone: obj.timezone,
      local_datetime: obj.local_datetime,
      label: typeof obj.label === "string" ? obj.label : undefined,
    };
  }

  if (basis === "FIXED_LOCAL") {
    if (typeof obj.local_datetime !== "string") {
      throw new TimeContractError("INVALID_LOCAL_DATETIME", "local_datetime must be a string.");
    }
    const localMatch = LOCAL_DATETIME_RE.exec(obj.local_datetime);
    if (!localMatch) {
      throw new TimeContractError(
        "INVALID_LOCAL_DATETIME",
        "FIXED_LOCAL local_datetime must not embed a UTC suffix or numeric offset."
      );
    }
    assertIsoDateParts(localMatch, "INVALID_LOCAL_DATETIME");

    if (typeof obj.timezone !== "string" || !obj.timezone.trim()) {
      throw new TimeContractError("INVALID_TIMEZONE", "timezone must be a non-empty IANA name.");
    }
    const offset = obj.offset_at_confirmation;
    if (offset !== undefined && offset !== null) {
      if (typeof offset !== "string" || !OFFSET_RE.test(offset)) {
        throw new TimeContractError("INVALID_OFFSET", "Invalid UTC offset format.");
      }
    }
    const disambiguation = obj.disambiguation;
    return {
      time_basis: "FIXED_LOCAL",
      local_datetime: obj.local_datetime,
      timezone: obj.timezone,
      offset_at_confirmation: typeof offset === "string" ? offset : null,
      disambiguation:
        disambiguation === "EARLIER" || disambiguation === "LATER" || disambiguation === "REJECT"
          ? disambiguation
          : undefined,
      label: typeof obj.label === "string" ? obj.label : undefined,
    };
  }

  if (basis === "RELATIVE_DAY") {
    const dayIndex = obj.day_index;
    if (typeof dayIndex !== "number" || !Number.isInteger(dayIndex) || dayIndex < 1) {
      throw new TimeContractError("INVALID_DAY_INDEX", "day_index must be an integer >= 1.");
    }
    if (obj.utc_instant !== null && obj.utc_instant !== undefined) {
      throw new TimeContractError(
        "RELATIVE_DAY_MUST_NOT_HAVE_UTC_INSTANT",
        "RELATIVE_DAY values must never carry a materialized UTC instant."
      );
    }
    const localTime = obj.local_time;
    if (localTime !== null && localTime !== undefined) {
      if (typeof localTime !== "string" || !LOCAL_TIME_RE.test(localTime)) {
        throw new TimeContractError("INVALID_LOCAL_TIME", "local_time must use HH:MM format.");
      }
    }
    const timezone = typeof obj.timezone === "string" ? obj.timezone : null;
    return {
      time_basis: "RELATIVE_DAY",
      day_index: dayIndex,
      local_time: typeof localTime === "string" ? localTime : null,
      timezone,
      utc_instant: null,
      label: typeof obj.label === "string" ? obj.label : undefined,
    };
  }

  if (basis === "DATE_ONLY") {
    if (typeof obj.date !== "string") {
      throw new TimeContractError("INVALID_DATE_ONLY", "DATE_ONLY requires a YYYY-MM-DD string.");
    }
    const dateMatch = DATE_ONLY_RE.exec(obj.date);
    if (!dateMatch) {
      throw new TimeContractError("INVALID_DATE_ONLY", "DATE_ONLY must use YYYY-MM-DD format.");
    }
    assertIsoDateParts(dateMatch, "INVALID_DATE_ONLY");
    return {
      time_basis: "DATE_ONLY",
      date: obj.date,
    };
  }

  throw new TimeContractError("INVALID_TIME_BASIS", "Missing or unsupported time_basis.");
}

export function hasMaterializedUtcInstant(value: TemporalValue): boolean {
  return value.time_basis === "FIXED_INSTANT";
}
