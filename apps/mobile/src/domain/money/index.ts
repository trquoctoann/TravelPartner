/**
 * Pure TypeScript, Hermes-safe BigInt money, FX, route rollup, three-view budget,
 * and deterministic split domain module (ADR-005 / MONEY-01).
 *
 * Mirrors `backend/src/travel_partner/modules/finance/domain/` using native BigInt
 * and canonical decimal strings with ZERO IEEE-754 number arithmetic, ZERO `node:*`
 * imports, and ZERO `Buffer` usage.
 */

export const CURRENCY_REGISTRY_VERSION = "iso4217-subset/v1";
export const MAX_FX_RATE_FRACTIONAL_DIGITS = 12;
export const MAX_FX_RATE_INTEGER_DIGITS = 12;
export const MAX_FX_RATE_TOTAL_DIGITS = 24;
export const MAX_PERCENTAGE_FRACTIONAL_DIGITS = 6;

export type RoundingMode = "ROUND_HALF_EVEN" | "ROUND_HALF_UP" | "ROUND_DOWN";
export type CostLevel =
  | "DESTINATION_MAIN_STOP"
  | "DESTINATION_DAY_TRIP"
  | "INTERNAL_TRANSIT"
  | "COUNTRY_VISA"
  | "TRIP_LEVEL";
export type UnitBasis =
  | "PER_PERSON"
  | "PER_PERSON_PER_DAY"
  | "PER_ROOM_PER_NIGHT"
  | "PER_VEHICLE_OR_TRIP"
  | "GROUP_FLAT";
export type BaselineStatus = "UNSET" | "SET";
export type BudgetAlertStatus = "UNAVAILABLE" | "OK" | "WARNING_80" | "EXCEEDED_100";

export class MoneyDomainErrorTs extends Error {
  public readonly code: string;

  constructor(code: string, message: string) {
    super(`${code}: ${message}`);
    this.name = "MoneyDomainErrorTs";
    this.code = code;
  }
}

export interface CurrencySpecTs {
  readonly code: string;
  readonly minorUnitScale: number;
}

export const CURRENCY_REGISTRY_V1: Readonly<Record<string, CurrencySpecTs>> = {
  VND: { code: "VND", minorUnitScale: 0 },
  JPY: { code: "JPY", minorUnitScale: 0 },
  KRW: { code: "KRW", minorUnitScale: 0 },
  USD: { code: "USD", minorUnitScale: 2 },
  EUR: { code: "EUR", minorUnitScale: 2 },
  SGD: { code: "SGD", minorUnitScale: 2 },
  THB: { code: "THB", minorUnitScale: 2 },
  GBP: { code: "GBP", minorUnitScale: 2 },
  AUD: { code: "AUD", minorUnitScale: 2 },
  CAD: { code: "CAD", minorUnitScale: 2 },
  CHF: { code: "CHF", minorUnitScale: 2 },
  CNY: { code: "CNY", minorUnitScale: 2 },
  HKD: { code: "HKD", minorUnitScale: 2 },
  TWD: { code: "TWD", minorUnitScale: 2 },
  KWD: { code: "KWD", minorUnitScale: 3 },
  BHD: { code: "BHD", minorUnitScale: 3 },
  OMR: { code: "OMR", minorUnitScale: 3 },
  JOD: { code: "JOD", minorUnitScale: 3 },
  TND: { code: "TND", minorUnitScale: 3 },
};

const SIGNED_DECIMAL_RE = /^(-?)(0|[1-9][0-9]*)(?:\.([0-9]+))?$/;
const UNSIGNED_DECIMAL_RE = /^(0|[1-9][0-9]*)(?:\.([0-9]+))?$/;
const TEN = BigInt(10);
const ZERO = BigInt(0);
const ONE = BigInt(1);
const TWO = BigInt(2);
const HUNDRED = BigInt(100);
const EIGHTY = BigInt(80);
const TEN_THOUSAND = BigInt(10000);

function pow10(exp: number): bigint {
  let result = ONE;
  for (let i = 0; i < exp; i += 1) {
    result *= TEN;
  }
  return result;
}

function absBigInt(value: bigint): bigint {
  return value < ZERO ? -value : value;
}

export function getCurrencySpecTs(
  currency: unknown,
  registryVersion: string = CURRENCY_REGISTRY_VERSION
): CurrencySpecTs {
  if (registryVersion !== CURRENCY_REGISTRY_VERSION) {
    throw new MoneyDomainErrorTs(
      "UNSUPPORTED_CURRENCY_REGISTRY_VERSION",
      `Unsupported currency registry version: ${registryVersion}`
    );
  }
  if (typeof currency !== "string" || !Object.prototype.hasOwnProperty.call(CURRENCY_REGISTRY_V1, currency)) {
    throw new MoneyDomainErrorTs(
      "UNKNOWN_CURRENCY",
      `Currency ${String(currency)} is not present in ${CURRENCY_REGISTRY_VERSION}`
    );
  }
  const spec = CURRENCY_REGISTRY_V1[currency];
  if (!spec) {
    throw new MoneyDomainErrorTs("UNKNOWN_CURRENCY", `Unknown currency ${currency}`);
  }
  return spec;
}

export interface MoneyTs {
  readonly amountMinor: bigint;
  readonly currency: string;
  readonly currencyRegistryVersion: string;
}

export function createMoneyTs(
  amountMinor: unknown,
  currency: string,
  currencyRegistryVersion: string = CURRENCY_REGISTRY_VERSION
): MoneyTs {
  if (typeof amountMinor !== "bigint") {
    throw new MoneyDomainErrorTs(
      "INVALID_MINOR_UNIT_TYPE",
      `amountMinor must be bigint (got ${typeof amountMinor})`
    );
  }
  const spec = getCurrencySpecTs(currency, currencyRegistryVersion);
  return {
    amountMinor,
    currency: spec.code,
    currencyRegistryVersion,
  };
}

export function parseMoneyDecimalTs(
  raw: unknown,
  currency: string,
  currencyRegistryVersion: string = CURRENCY_REGISTRY_VERSION
): MoneyTs {
  const spec = getCurrencySpecTs(currency, currencyRegistryVersion);
  if (typeof raw !== "string") {
    throw new MoneyDomainErrorTs(
      "INVALID_DECIMAL_STRING",
      `Monetary decimal input must be a string (got ${typeof raw})`
    );
  }
  const match = SIGNED_DECIMAL_RE.exec(raw);
  if (!match) {
    throw new MoneyDomainErrorTs(
      "INVALID_DECIMAL_STRING",
      `Invalid monetary decimal string: ${raw}`
    );
  }
  const signStr = match[1] ?? "";
  const intPart = match[2] ?? "0";
  const fracPart = match[3] ?? "";
  if (fracPart.length > spec.minorUnitScale) {
    throw new MoneyDomainErrorTs(
      "INVALID_DECIMAL_SCALE",
      `Input ${raw} exceeds ${spec.code} scale ${spec.minorUnitScale}`
    );
  }
  const paddedFrac = fracPart.padEnd(spec.minorUnitScale, "0");
  const absMinor = BigInt(paddedFrac.length > 0 ? `${intPart}${paddedFrac}` : intPart);
  if (signStr === "-" && absMinor === ZERO) {
    throw new MoneyDomainErrorTs(
      "INVALID_DECIMAL_STRING",
      `Negative zero is not allowed: ${raw}`
    );
  }
  const signedMinor = signStr === "-" ? -absMinor : absMinor;
  return createMoneyTs(signedMinor, spec.code, currencyRegistryVersion);
}

export function formatMoneyDecimalTs(money: MoneyTs): string {
  const spec = getCurrencySpecTs(money.currency, money.currencyRegistryVersion);
  if (spec.minorUnitScale === 0) {
    return money.amountMinor.toString();
  }
  const sign = money.amountMinor < ZERO ? "-" : "";
  const absMinor = absBigInt(money.amountMinor);
  const divisor = pow10(spec.minorUnitScale);
  const whole = absMinor / divisor;
  const frac = absMinor % divisor;
  return `${sign}${whole.toString()}.${frac.toString().padStart(spec.minorUnitScale, "0")}`;
}

export function addMoneyTs(a: MoneyTs, b: MoneyTs): MoneyTs {
  if (a.currencyRegistryVersion !== b.currencyRegistryVersion) {
    throw new MoneyDomainErrorTs("CURRENCY_REGISTRY_MISMATCH", "Registry version mismatch");
  }
  if (a.currency !== b.currency) {
    throw new MoneyDomainErrorTs(
      "CURRENCY_MISMATCH",
      `Cannot combine ${a.currency} and ${b.currency} without FX conversion`
    );
  }
  return createMoneyTs(a.amountMinor + b.amountMinor, a.currency, a.currencyRegistryVersion);
}

function parseUnsignedDecimalTs(raw: unknown, errorCode: string): { scaled: bigint; scale: number } {
  if (typeof raw !== "string") {
    throw new MoneyDomainErrorTs(errorCode, `Decimal input must be string (got ${typeof raw})`);
  }
  const match = UNSIGNED_DECIMAL_RE.exec(raw);
  if (!match) {
    throw new MoneyDomainErrorTs(errorCode, `Invalid decimal string: ${raw}`);
  }
  const intPart = match[1] ?? "0";
  const fracPart = match[2] ?? "";
  return {
    scaled: BigInt(`${intPart}${fracPart}`),
    scale: fracPart.length,
  };
}

export function roundRationalTs(
  numerator: bigint,
  denominator: bigint,
  roundingMode: RoundingMode = "ROUND_HALF_EVEN"
): bigint {
  if (denominator <= ZERO) {
    throw new MoneyDomainErrorTs("INVALID_DENOMINATOR", "denominator must be > 0");
  }
  const isNeg = numerator < ZERO;
  const absNum = absBigInt(numerator);
  const quotient = absNum / denominator;
  const remainder = absNum % denominator;

  let roundedAbs = quotient;
  if (remainder !== ZERO) {
    switch (roundingMode) {
      case "ROUND_DOWN":
        roundedAbs = quotient;
        break;
      case "ROUND_HALF_UP":
        roundedAbs = remainder * TWO >= denominator ? quotient + ONE : quotient;
        break;
      case "ROUND_HALF_EVEN": {
        const twiceRem = remainder * TWO;
        if (twiceRem > denominator) {
          roundedAbs = quotient + ONE;
        } else if (twiceRem < denominator) {
          roundedAbs = quotient;
        } else {
          roundedAbs = quotient % TWO === ONE ? quotient + ONE : quotient;
        }
        break;
      }
      default:
        throw new MoneyDomainErrorTs("INVALID_ROUNDING_MODE", `Unsupported mode: ${String(roundingMode)}`);
    }
  }
  return isNeg ? -roundedAbs : roundedAbs;
}

export interface FxRateSnapshotTs {
  readonly snapshotId: string;
  readonly baseCurrency: string;
  readonly quoteCurrency: string;
  readonly rate: string;
  readonly roundingMode: RoundingMode;
  readonly currencyRegistryVersion: string;
}

function assertValidRoundingModeTs(mode: unknown): RoundingMode {
  if (mode !== "ROUND_HALF_EVEN" && mode !== "ROUND_HALF_UP" && mode !== "ROUND_DOWN") {
    throw new MoneyDomainErrorTs("INVALID_ROUNDING_MODE", `Unsupported mode: ${String(mode)}`);
  }
  return mode;
}

function requireParticipantIdTs(value: unknown, fieldName: string): string {
  if (typeof value !== "string" || value.length === 0 || value.trim() !== value) {
    throw new MoneyDomainErrorTs(
      "INVALID_PARTICIPANT",
      `${fieldName} must be a non-empty trimmed string`
    );
  }
  return value;
}

export function createFxSnapshotTs(params: {
  snapshotId: string;
  baseCurrency: string;
  quoteCurrency: string;
  rate: unknown;
  roundingMode?: RoundingMode;
  currencyRegistryVersion?: string;
}): FxRateSnapshotTs {
  const regVersion = params.currencyRegistryVersion ?? CURRENCY_REGISTRY_VERSION;
  const roundingMode = assertValidRoundingModeTs(params.roundingMode ?? "ROUND_HALF_EVEN");
  getCurrencySpecTs(params.baseCurrency, regVersion);
  getCurrencySpecTs(params.quoteCurrency, regVersion);

  const { scaled, scale } = parseUnsignedDecimalTs(params.rate, "INVALID_FX_RATE");
  if (scaled <= ZERO) {
    throw new MoneyDomainErrorTs("NON_POSITIVE_FX_RATE", "FX rate must be > 0");
  }
  if (scale > MAX_FX_RATE_FRACTIONAL_DIGITS) {
    throw new MoneyDomainErrorTs("FX_RATE_PRECISION_EXCEEDED", "FX fractional scale exceeded");
  }
  const rateStr = params.rate as string;
  const intPartStr = rateStr.split(".")[0] ?? "";
  if (intPartStr.length > MAX_FX_RATE_INTEGER_DIGITS) {
    throw new MoneyDomainErrorTs("FX_RATE_PRECISION_EXCEEDED", "FX integer digits exceeded");
  }
  if (scaled.toString().length > MAX_FX_RATE_TOTAL_DIGITS) {
    throw new MoneyDomainErrorTs("FX_RATE_PRECISION_EXCEEDED", "FX total digits exceeded");
  }
  if (params.baseCurrency === params.quoteCurrency && scaled !== pow10(scale)) {
    throw new MoneyDomainErrorTs(
      "IDENTITY_FX_RATE_MUST_BE_ONE",
      `Identity FX rate must equal 1 (got ${rateStr})`
    );
  }
  return {
    snapshotId: params.snapshotId,
    baseCurrency: params.baseCurrency,
    quoteCurrency: params.quoteCurrency,
    rate: rateStr,
    roundingMode,
    currencyRegistryVersion: regVersion,
  };
}

export interface ConvertedMoneyTs {
  readonly original: MoneyTs;
  readonly converted: MoneyTs;
  readonly fxSnapshot: FxRateSnapshotTs;
  readonly wasRounded: boolean;
}

export function convertMoneyTs(money: MoneyTs, snapshot: FxRateSnapshotTs): ConvertedMoneyTs {
  if (money.currencyRegistryVersion !== snapshot.currencyRegistryVersion) {
    throw new MoneyDomainErrorTs("CURRENCY_REGISTRY_MISMATCH", "Registry version mismatch");
  }
  if (money.currency !== snapshot.baseCurrency) {
    throw new MoneyDomainErrorTs(
      "FX_CURRENCY_MISMATCH",
      `Snapshot converts ${snapshot.baseCurrency}->${snapshot.quoteCurrency}, not ${money.currency}`
    );
  }
  const baseScale = getCurrencySpecTs(snapshot.baseCurrency).minorUnitScale;
  const quoteScale = getCurrencySpecTs(snapshot.quoteCurrency).minorUnitScale;
  const { scaled: rateNum, scale: rateScale } = parseUnsignedDecimalTs(
    snapshot.rate,
    "INVALID_FX_RATE"
  );

  const numerator = money.amountMinor * rateNum * pow10(quoteScale);
  const denominator = pow10(baseScale + rateScale);
  const convertedMinor = roundRationalTs(numerator, denominator, snapshot.roundingMode);
  const wasRounded = absBigInt(numerator) % denominator !== ZERO;

  return {
    original: money,
    converted: createMoneyTs(convertedMinor, snapshot.quoteCurrency, snapshot.currencyRegistryVersion),
    fxSnapshot: snapshot,
    wasRounded,
  };
}

export interface SplitResultTs {
  readonly shares: Readonly<Record<string, MoneyTs>>;
  readonly remainderByParticipant: Readonly<Record<string, bigint>>;
  readonly totalRemainderMinor: bigint;
  readonly remainderRecipientIds: readonly string[];
}

export function splitByWeightsTs(
  total: MoneyTs,
  weights: Readonly<Record<string, bigint>>,
  payerId: string
): SplitResultTs {
  requireParticipantIdTs(payerId, "payerId");
  const pids = Object.keys(weights).sort();
  if (pids.length === 0) {
    throw new MoneyDomainErrorTs("EMPTY_PARTICIPANTS", "At least one participant is required");
  }
  let totalWeight = ZERO;
  for (const pid of pids) {
    requireParticipantIdTs(pid, "participant_id");
    const w = weights[pid];
    if (w === undefined || w < ZERO) {
      throw new MoneyDomainErrorTs("NEGATIVE_SPLIT_WEIGHT", `Invalid weight for ${pid}`);
    }
    totalWeight += w;
  }
  if (totalWeight <= ZERO) {
    throw new MoneyDomainErrorTs("ZERO_TOTAL_SPLIT_WEIGHT", "Total weight must be > 0");
  }

  const isNeg = total.amountMinor < ZERO;
  const absTotal = absBigInt(total.amountMinor);
  const floors: Record<string, bigint> = {};
  const remNumerators: Record<string, bigint> = {};
  let floorSum = ZERO;

  for (const pid of pids) {
    const w = weights[pid] ?? ZERO;
    const product = absTotal * w;
    const q = product / totalWeight;
    const r = product % totalWeight;
    floors[pid] = q;
    remNumerators[pid] = r;
    floorSum += q;
  }

  const leftover = absTotal - floorSum;
  const extraByPid: Record<string, bigint> = {};
  let recipients: string[] = [];

  if (leftover > ZERO) {
    if ((weights[payerId] ?? ZERO) > ZERO) {
      extraByPid[payerId] = leftover;
      recipients = [payerId];
    } else {
      const eligible = pids.filter((pid) => (weights[pid] ?? ZERO) > ZERO);
      eligible.sort((a, b) => {
        const remA = remNumerators[a] ?? ZERO;
        const remB = remNumerators[b] ?? ZERO;
        if (remA !== remB) {
          return remB > remA ? 1 : -1;
        }
        return a < b ? -1 : a > b ? 1 : 0;
      });
      const leftoverCount = Number(leftover);
      recipients = eligible.slice(0, leftoverCount);
      for (const pid of recipients) {
        extraByPid[pid] = ONE;
      }
    }
  }

  const shares: Record<string, MoneyTs> = {};
  const remainderByParticipant: Record<string, bigint> = {};
  for (const pid of pids) {
    const extraAbs = extraByPid[pid] ?? ZERO;
    const absShare = (floors[pid] ?? ZERO) + extraAbs;
    const signedShare = isNeg ? -absShare : absShare;
    shares[pid] = createMoneyTs(signedShare, total.currency, total.currencyRegistryVersion);
    remainderByParticipant[pid] = isNeg ? -extraAbs : extraAbs;
  }

  return {
    shares,
    remainderByParticipant,
    totalRemainderMinor: isNeg ? -leftover : leftover,
    remainderRecipientIds: recipients,
  };
}

export function splitEqualTs(
  total: MoneyTs,
  participants: readonly string[],
  payerId: string
): SplitResultTs {
  if (participants.length === 0) {
    throw new MoneyDomainErrorTs("EMPTY_PARTICIPANTS", "At least one participant is required");
  }
  const weights: Record<string, bigint> = {};
  for (const pid of participants) {
    requireParticipantIdTs(pid, "participant_id");
    if (Object.prototype.hasOwnProperty.call(weights, pid)) {
      throw new MoneyDomainErrorTs("DUPLICATE_PARTICIPANT", `Duplicate participant ${pid}`);
    }
    weights[pid] = ONE;
  }
  return splitByWeightsTs(total, weights, payerId);
}

export function splitByPercentagesTs(
  total: MoneyTs,
  percentages: Readonly<Record<string, string>>,
  payerId: string
): SplitResultTs {
  const pids = Object.keys(percentages).sort();
  if (pids.length === 0) {
    throw new MoneyDomainErrorTs("EMPTY_PARTICIPANTS", "At least one participant is required");
  }
  const parsed: Array<{ pid: string; scaled: bigint; scale: number }> = [];
  let maxScale = 0;
  for (const pid of pids) {
    requireParticipantIdTs(pid, "participant_id");
    const raw = percentages[pid];
    const { scaled, scale } = parseUnsignedDecimalTs(raw, "INVALID_PERCENTAGE");
    if (scale > MAX_PERCENTAGE_FRACTIONAL_DIGITS) {
      throw new MoneyDomainErrorTs("INVALID_PERCENTAGE", "Percentage precision exceeded");
    }
    if (scale > maxScale) {
      maxScale = scale;
    }
    parsed.push({ pid, scaled, scale });
  }
  const weights: Record<string, bigint> = {};
  let scaledSum = ZERO;
  const targetSum = HUNDRED * pow10(maxScale);
  for (const entry of parsed) {
    const w = entry.scaled * pow10(maxScale - entry.scale);
    weights[entry.pid] = w;
    scaledSum += w;
  }
  if (scaledSum !== targetSum) {
    throw new MoneyDomainErrorTs(
      "PERCENTAGE_SUM_NOT_100",
      `Percentages must sum to exactly 100%`
    );
  }
  return splitByWeightsTs(total, weights, payerId);
}

export function splitByExactAmountsTs(
  total: MoneyTs,
  exactShares: Readonly<Record<string, MoneyTs>>,
  payerId: string
): SplitResultTs {
  requireParticipantIdTs(payerId, "payerId");
  const pids = Object.keys(exactShares).sort();
  if (pids.length === 0) {
    throw new MoneyDomainErrorTs("EMPTY_PARTICIPANTS", "At least one participant is required");
  }

  let running = createMoneyTs(ZERO, total.currency, total.currencyRegistryVersion);
  const shares: Record<string, MoneyTs> = {};
  const remainderByParticipant: Record<string, bigint> = {};

  for (const pid of pids) {
    requireParticipantIdTs(pid, "participant_id");
    const shareMoney = exactShares[pid];
    if (!shareMoney) {
      throw new MoneyDomainErrorTs("INVALID_MONEY_OPERAND", `Missing share for ${pid}`);
    }
    running = addMoneyTs(running, shareMoney);
    if (total.amountMinor > ZERO && shareMoney.amountMinor < ZERO) {
      throw new MoneyDomainErrorTs(
        "INVALID_EXACT_SHARE_SIGN",
        `Positive expense cannot have negative share for ${pid}`
      );
    }
    if (total.amountMinor < ZERO && shareMoney.amountMinor > ZERO) {
      throw new MoneyDomainErrorTs(
        "INVALID_EXACT_SHARE_SIGN",
        `Negative refund cannot have positive share for ${pid}`
      );
    }
    if (total.amountMinor === ZERO && shareMoney.amountMinor !== ZERO) {
      throw new MoneyDomainErrorTs(
        "INVALID_EXACT_SHARE_SIGN",
        `Zero total cannot have non-zero share for ${pid}`
      );
    }
    shares[pid] = shareMoney;
    remainderByParticipant[pid] = ZERO;
  }

  if (running.amountMinor !== total.amountMinor) {
    throw new MoneyDomainErrorTs(
      "EXACT_SPLIT_SUM_MISMATCH",
      `Exact split sum (${formatMoneyDecimalTs(running)}) does not equal total (${formatMoneyDecimalTs(total)})`
    );
  }

  return {
    shares,
    remainderByParticipant,
    totalRemainderMinor: ZERO,
    remainderRecipientIds: [],
  };
}

export interface RouteCostLineDto {
  readonly line_id: string;
  readonly level: CostLevel;
  readonly source_ref_id: string;
  readonly category: string;
  readonly unit_basis: UnitBasis;
  readonly unit_amount: string;
  readonly currency: string;
  readonly rate: string;
  readonly rounding_mode?: RoundingMode;
  readonly days_applied?: number;
  readonly nights_applied?: number;
  readonly room_capacity?: number;
  readonly vehicle_capacity?: number;
  readonly trips_count?: number;
  readonly included_in_main_ticket: boolean;
  readonly country_code?: string;
  readonly is_reentry_surcharge?: boolean;
}

export interface RouteRollupResultTs {
  readonly destinationTotalMinor: bigint;
  readonly internalTransitTotalMinor: bigint;
  readonly countryVisaTotalMinor: bigint;
  readonly tripLevelTotalMinor: bigint;
  readonly groupTotalMinor: bigint;
  readonly perPersonMinor: bigint;
  readonly perPersonPerDayMinor: bigint;
  readonly includedInMainTicketLineIds: readonly string[];
}

function ceilDivBigInt(numerator: bigint, denominator: bigint): bigint {
  return (numerator + denominator - ONE) / denominator;
}

function requireSafeIntTs(value: number, fieldName: string, errorCode: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value)) {
    throw new MoneyDomainErrorTs(errorCode, `${fieldName} must be a safe integer`);
  }
  return value;
}

export function rollupCandidateRouteTs(params: {
  tripCurrency: string;
  travelers: number;
  totalDays: number;
  lines: readonly RouteCostLineDto[];
  roundingMode?: RoundingMode;
}): RouteRollupResultTs {
  getCurrencySpecTs(params.tripCurrency);
  const routeRoundingMode = assertValidRoundingModeTs(params.roundingMode ?? "ROUND_HALF_EVEN");
  const travelers = requireSafeIntTs(params.travelers, "travelers", "INVALID_ROUTE_PARAMETERS");
  const totalDays = requireSafeIntTs(params.totalDays, "totalDays", "INVALID_ROUTE_PARAMETERS");
  if (travelers < 1 || totalDays < 1) {
    throw new MoneyDomainErrorTs(
      "INVALID_ROUTE_PARAMETERS",
      "travelers and totalDays must both be >= 1"
    );
  }
  const travelersBig = BigInt(travelers);
  const totalDaysBig = BigInt(totalDays);

  let destMinor = ZERO;
  let transitMinor = ZERO;
  let visaMinor = ZERO;
  let tripLevelMinor = ZERO;
  const excludedIds: string[] = [];
  const seenLineIds = new Set<string>();
  const seenBaseVisaCountries = new Set<string>();

  for (const line of params.lines) {
    if (!line.line_id || line.line_id.trim() !== line.line_id) {
      throw new MoneyDomainErrorTs("INVALID_COST_LINE", "line_id must be non-empty trimmed");
    }
    if (seenLineIds.has(line.line_id)) {
      throw new MoneyDomainErrorTs("DUPLICATE_COST_LINE_ID", `Duplicate line_id: ${line.line_id}`);
    }
    seenLineIds.add(line.line_id);

    const unitMoney = parseMoneyDecimalTs(line.unit_amount, line.currency);
    if (unitMoney.amountMinor < ZERO) {
      throw new MoneyDomainErrorTs(
        "NEGATIVE_ESTIMATE_AMOUNT",
        `Line ${line.line_id} cannot have negative unit_amount`
      );
    }
    if (line.level === "DESTINATION_DAY_TRIP" && line.category === "LODGING") {
      throw new MoneyDomainErrorTs(
        "DAY_TRIP_LODGING_FORBIDDEN",
        `Day-Trip line ${line.line_id} cannot create independent lodging costs`
      );
    }
    if (line.level === "COUNTRY_VISA") {
      if (!line.country_code || line.country_code.trim() !== line.country_code) {
        throw new MoneyDomainErrorTs(
          "MISSING_VISA_COUNTRY_CODE",
          `Visa line ${line.line_id} requires country_code`
        );
      }
      if (!line.is_reentry_surcharge) {
        if (seenBaseVisaCountries.has(line.country_code)) {
          throw new MoneyDomainErrorTs(
            "DUPLICATE_COUNTRY_VISA_LINE",
            `Duplicate base visa line for country ${line.country_code}`
          );
        }
        seenBaseVisaCountries.add(line.country_code);
      }
    }

    const snap = createFxSnapshotTs({
      snapshotId: `fx-${line.line_id}`,
      baseCurrency: line.currency,
      quoteCurrency: params.tripCurrency,
      rate: line.rate,
      roundingMode: line.rounding_mode ?? "ROUND_HALF_EVEN",
    });

    if (line.included_in_main_ticket) {
      if (line.level !== "INTERNAL_TRANSIT" && line.level !== "TRIP_LEVEL") {
        throw new MoneyDomainErrorTs(
          "INVALID_INCLUDED_IN_MAIN_TICKET_LEVEL",
          `Line ${line.line_id} at level ${line.level} cannot be included_in_main_ticket`
        );
      }
      excludedIds.push(line.line_id);
      continue;
    }

    let multiplier = ONE;
    switch (line.unit_basis) {
      case "GROUP_FLAT":
        multiplier = ONE;
        break;
      case "PER_PERSON":
        multiplier = travelersBig;
        break;
      case "PER_PERSON_PER_DAY": {
        const daysApplied = requireSafeIntTs(
          line.days_applied ?? 1,
          "days_applied",
          "INVALID_UNIT_QUANTITY"
        );
        if (daysApplied < 1) {
          throw new MoneyDomainErrorTs("INVALID_UNIT_QUANTITY", "days_applied must be >= 1");
        }
        multiplier = travelersBig * BigInt(daysApplied);
        break;
      }
      case "PER_ROOM_PER_NIGHT": {
        const nightsApplied = requireSafeIntTs(
          line.nights_applied ?? 0,
          "nights_applied",
          "INVALID_UNIT_QUANTITY"
        );
        const roomCap = requireSafeIntTs(
          line.room_capacity ?? 2,
          "room_capacity",
          "INVALID_UNIT_QUANTITY"
        );
        if (nightsApplied < 0 || roomCap < 1) {
          throw new MoneyDomainErrorTs("INVALID_UNIT_QUANTITY", "Invalid room/night parameters");
        }
        multiplier = ceilDivBigInt(travelersBig, BigInt(roomCap)) * BigInt(nightsApplied);
        break;
      }
      case "PER_VEHICLE_OR_TRIP": {
        const tripsCount = requireSafeIntTs(
          line.trips_count ?? 1,
          "trips_count",
          "INVALID_UNIT_QUANTITY"
        );
        const vehicleCap = requireSafeIntTs(
          line.vehicle_capacity ?? 4,
          "vehicle_capacity",
          "INVALID_UNIT_QUANTITY"
        );
        if (tripsCount < 1 || vehicleCap < 1) {
          throw new MoneyDomainErrorTs("INVALID_UNIT_QUANTITY", "Invalid vehicle/trip parameters");
        }
        multiplier = ceilDivBigInt(travelersBig, BigInt(vehicleCap)) * BigInt(tripsCount);
        break;
      }
    }
    const sourceTotal = createMoneyTs(
      unitMoney.amountMinor * multiplier,
      unitMoney.currency,
      unitMoney.currencyRegistryVersion
    );
    const converted = convertMoneyTs(sourceTotal, snap).converted.amountMinor;
    if (line.level === "DESTINATION_MAIN_STOP" || line.level === "DESTINATION_DAY_TRIP") {
      destMinor += converted;
    } else if (line.level === "INTERNAL_TRANSIT") {
      transitMinor += converted;
    } else if (line.level === "COUNTRY_VISA") {
      visaMinor += converted;
    } else {
      tripLevelMinor += converted;
    }
  }

  const groupTotal = destMinor + transitMinor + visaMinor + tripLevelMinor;
  const perPerson = roundRationalTs(groupTotal, travelersBig, routeRoundingMode);
  const perPersonPerDay = roundRationalTs(
    groupTotal,
    travelersBig * totalDaysBig,
    routeRoundingMode
  );

  return {
    destinationTotalMinor: destMinor,
    internalTransitTotalMinor: transitMinor,
    countryVisaTotalMinor: visaMinor,
    tripLevelTotalMinor: tripLevelMinor,
    groupTotalMinor: groupTotal,
    perPersonMinor: perPerson,
    perPersonPerDayMinor: perPersonPerDay,
    includedInMainTicketLineIds: excludedIds,
  };
}

export interface ThreeViewBudgetInputTs {
  readonly trip_currency: string;
  readonly baseline_status: BaselineStatus;
  readonly initial_target_budget_minor_str: string | null;
  readonly estimates: ReadonlyArray<{
    readonly estimate_id: string;
    readonly amount_minor_str: string;
    readonly included_in_main_ticket: boolean;
    readonly is_active: boolean;
  }>;
  readonly bookings: ReadonlyArray<{
    readonly booking_id: string;
    readonly linked_estimate_id: string | null;
    readonly amount_minor_str: string;
    readonly status: "CONFIRMED" | "CANCELLED";
  }>;
  readonly expenses: ReadonlyArray<{
    readonly expense_id: string;
    readonly entry_kind: "EXPENSE" | "REFUND";
    readonly original_amount_minor_str?: string;
    readonly trip_amount_minor_str: string;
    readonly linked_booking_id: string | null;
    readonly deleted: boolean;
  }>;
}

export interface ThreeViewBudgetOutputTs {
  readonly baselineStatus: BaselineStatus;
  readonly initialTargetBudgetDecimal: string | null;
  readonly currentForecastDecimal: string;
  readonly actualNetDecimal: string;
  readonly varianceForecastVsBaselineMinor: bigint | null;
  readonly varianceActualVsBaselineMinor: bigint | null;
  readonly varianceActualVsBaselineBps: bigint | null;
  readonly progressVsForecastBps: bigint | null;
  readonly progressAlertStatus: BudgetAlertStatus;
}

export function evaluateThreeViewBudgetTs(input: ThreeViewBudgetInputTs): ThreeViewBudgetOutputTs {
  getCurrencySpecTs(input.trip_currency);
  const estById = new Map<
    string,
    { includedInMainTicket: boolean; isActive: boolean; amountMinor: bigint }
  >();
  for (const est of input.estimates) {
    if (estById.has(est.estimate_id)) {
      throw new MoneyDomainErrorTs("DUPLICATE_ESTIMATE_ID", `Duplicate estimate ${est.estimate_id}`);
    }
    const amt = BigInt(est.amount_minor_str);
    if (amt < ZERO) {
      throw new MoneyDomainErrorTs(
        "NEGATIVE_ESTIMATE_AMOUNT",
        `Estimate ${est.estimate_id} cannot be negative`
      );
    }
    estById.set(est.estimate_id, {
      includedInMainTicket: est.included_in_main_ticket,
      isActive: est.is_active,
      amountMinor: amt,
    });
  }

  const replacedSet = new Set<string>();
  let confirmedMinor = ZERO;
  for (const bk of input.bookings) {
    const bkAmt = BigInt(bk.amount_minor_str);
    if (bkAmt < ZERO) {
      throw new MoneyDomainErrorTs(
        "NEGATIVE_BOOKING_AMOUNT",
        `Booking ${bk.booking_id} cannot be negative`
      );
    }
    if (bk.linked_estimate_id !== null) {
      const target = estById.get(bk.linked_estimate_id);
      if (!target) {
        throw new MoneyDomainErrorTs(
          "BOOKING_LINKED_ESTIMATE_MISSING",
          `Linked estimate ${bk.linked_estimate_id} does not exist`
        );
      }
      if (bk.status === "CONFIRMED" && target.includedInMainTicket) {
        throw new MoneyDomainErrorTs(
          "BOOKING_LINKED_TO_INCLUDED_TRANSIT",
          `Confirmed booking ${bk.booking_id} cannot link to included_in_main_ticket estimate`
        );
      }
      if (bk.status === "CONFIRMED") {
        replacedSet.add(bk.linked_estimate_id);
      }
    }
    if (bk.status === "CONFIRMED") {
      confirmedMinor += bkAmt;
    }
  }

  let unbookedMinor = ZERO;
  for (const [estId, est] of estById.entries()) {
    if (est.isActive && !est.includedInMainTicket && !replacedSet.has(estId)) {
      unbookedMinor += est.amountMinor;
    }
  }

  const forecastMinor = unbookedMinor + confirmedMinor;

  let actualNetMinor = ZERO;
  for (const exp of input.expenses) {
    const amt = BigInt(exp.trip_amount_minor_str);
    if (exp.original_amount_minor_str !== undefined) {
      const origAmt = BigInt(exp.original_amount_minor_str);
      if (exp.entry_kind === "EXPENSE" && origAmt <= ZERO) {
        throw new MoneyDomainErrorTs(
          "INVALID_EXPENSE_AMOUNT",
          "EXPENSE original amount must be > 0"
        );
      }
      if (exp.entry_kind === "REFUND" && origAmt >= ZERO) {
        throw new MoneyDomainErrorTs(
          "INVALID_REFUND_AMOUNT",
          "REFUND original amount must be < 0"
        );
      }
    }
    // Valid positive expenses or negative refunds may round to 0 under FX conversion
    // (e.g., 1 VND at 0.00004 USD -> 0.00 USD), so converted sign allows 0 while forbidding sign flips.
    if (exp.entry_kind === "EXPENSE" && amt < ZERO) {
      throw new MoneyDomainErrorTs("INVALID_EXPENSE_AMOUNT", "EXPENSE converted amount must be >= 0");
    }
    if (exp.entry_kind === "REFUND" && amt > ZERO) {
      throw new MoneyDomainErrorTs("INVALID_REFUND_AMOUNT", "REFUND converted amount must be <= 0");
    }
    if (!exp.deleted) {
      actualNetMinor += amt;
    }
  }

  let baselineDecimal: string | null = null;
  let varForecast: bigint | null = null;
  let varActual: bigint | null = null;
  let varActualBps: bigint | null = null;

  if (input.baseline_status === "SET" && input.initial_target_budget_minor_str !== null) {
    const baseMinor = BigInt(input.initial_target_budget_minor_str);
    baselineDecimal = formatMoneyDecimalTs(createMoneyTs(baseMinor, input.trip_currency));
    varForecast = forecastMinor - baseMinor;
    varActual = actualNetMinor - baseMinor;
    varActualBps =
      baseMinor > ZERO
        ? roundRationalTs((actualNetMinor - baseMinor) * TEN_THOUSAND, baseMinor)
        : null;
  }

  let progressBps: bigint | null = null;
  let alertStatus: BudgetAlertStatus = "UNAVAILABLE";
  if (forecastMinor > ZERO) {
    progressBps = roundRationalTs(actualNetMinor * TEN_THOUSAND, forecastMinor);
    if (actualNetMinor * HUNDRED >= forecastMinor * HUNDRED) {
      alertStatus = "EXCEEDED_100";
    } else if (actualNetMinor * HUNDRED >= forecastMinor * EIGHTY) {
      alertStatus = "WARNING_80";
    } else {
      alertStatus = "OK";
    }
  }

  return {
    baselineStatus: input.baseline_status,
    initialTargetBudgetDecimal: baselineDecimal,
    currentForecastDecimal: formatMoneyDecimalTs(createMoneyTs(forecastMinor, input.trip_currency)),
    actualNetDecimal: formatMoneyDecimalTs(createMoneyTs(actualNetMinor, input.trip_currency)),
    varianceForecastVsBaselineMinor: varForecast,
    varianceActualVsBaselineMinor: varActual,
    varianceActualVsBaselineBps: varActualBps,
    progressVsForecastBps: progressBps,
    progressAlertStatus: alertStatus,
  };
}
