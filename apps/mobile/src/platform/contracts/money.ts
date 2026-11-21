export type CurrencyCode = "JPY" | "VND" | "USD" | "EUR" | "KWD";

export interface CurrencySpec {
  readonly code: CurrencyCode;
  readonly minorUnits: 0 | 2 | 3;
}

export const CURRENCY_SPECS: Readonly<Record<CurrencyCode, CurrencySpec>> = {
  JPY: { code: "JPY", minorUnits: 0 },
  VND: { code: "VND", minorUnits: 0 },
  USD: { code: "USD", minorUnits: 2 },
  EUR: { code: "EUR", minorUnits: 2 },
  KWD: { code: "KWD", minorUnits: 3 },
};

// Matches backend signed 64-bit integer wire/PostgreSQL BIGINT bounds.
export const INT64_MIN = -9223372036854775808n;
export const INT64_MAX = 9223372036854775807n;

export type MoneyErrorCode =
  | "UNKNOWN_CURRENCY"
  | "NON_STRING_AMOUNT"
  | "INVALID_MINOR_INTEGER"
  | "AMOUNT_OUT_OF_RANGE"
  | "CURRENCY_MISMATCH"
  | "INVALID_FX_RATE"
  | "INVALID_PARTICIPANT_COUNT";

export class MoneyContractError extends Error {
  readonly code: MoneyErrorCode;

  constructor(code: MoneyErrorCode, message: string) {
    super(message);
    this.name = "MoneyContractError";
    this.code = code;
  }
}

export interface MoneyValue {
  readonly currency: CurrencyCode;
  readonly amountMinor: bigint;
}

const MINOR_INT_RE = /^(?:0|-?[1-9][0-9]*)$/;
const POSITIVE_DECIMAL_RE = /^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$/;

function getCurrencySpec(currency: string): CurrencySpec {
  if (!(currency in CURRENCY_SPECS)) {
    throw new MoneyContractError("UNKNOWN_CURRENCY", `Unsupported currency code: ${currency}`);
  }
  return CURRENCY_SPECS[currency as CurrencyCode];
}

function assertInt64Bounds(amountMinor: bigint): bigint {
  if (amountMinor < INT64_MIN || amountMinor > INT64_MAX) {
    throw new MoneyContractError(
      "AMOUNT_OUT_OF_RANGE",
      "Monetary minor units exceed signed 64-bit wire bounds."
    );
  }
  return amountMinor;
}

export function parseMoneyWire(rawAmountMinor: unknown, currency: string): MoneyValue {
  const spec = getCurrencySpec(currency);
  if (typeof rawAmountMinor !== "string") {
    throw new MoneyContractError(
      "NON_STRING_AMOUNT",
      "Monetary minor units must be transmitted as canonical base-10 integer strings."
    );
  }
  if (!MINOR_INT_RE.test(rawAmountMinor)) {
    throw new MoneyContractError(
      "INVALID_MINOR_INTEGER",
      `Invalid canonical minor-unit integer string: ${rawAmountMinor}`
    );
  }
  return {
    currency: spec.code,
    amountMinor: assertInt64Bounds(BigInt(rawAmountMinor)),
  };
}

export function serializeMoneyMinor(money: MoneyValue): string {
  return money.amountMinor.toString(10);
}

export function formatCanonicalDecimal(money: MoneyValue): string {
  const { minorUnits } = getCurrencySpec(money.currency);
  const sign = money.amountMinor < 0n ? "-" : "";
  const absDigits = (money.amountMinor < 0n ? -money.amountMinor : money.amountMinor).toString(10);
  if (minorUnits === 0) {
    return `${sign}${absDigits}`;
  }
  const padded = absDigits.padStart(minorUnits + 1, "0");
  const splitIndex = padded.length - minorUnits;
  return `${sign}${padded.slice(0, splitIndex)}.${padded.slice(splitIndex)}`;
}

export function addSameCurrency(left: MoneyValue, right: MoneyValue): MoneyValue {
  if (left.currency !== right.currency) {
    throw new MoneyContractError(
      "CURRENCY_MISMATCH",
      `Cannot add ${left.currency} and ${right.currency} without an explicit FX snapshot.`
    );
  }
  return {
    currency: left.currency,
    amountMinor: assertInt64Bounds(left.amountMinor + right.amountMinor),
  };
}

function divideHalfEven(numerator: bigint, denominator: bigint): bigint {
  const negative = numerator < 0n;
  const absNum = negative ? -numerator : numerator;
  let quotient = absNum / denominator;
  const remainder = absNum % denominator;
  const twiceRemainder = remainder * 2n;

  if (twiceRemainder > denominator || (twiceRemainder === denominator && quotient % 2n === 1n)) {
    quotient += 1n;
  }
  return negative ? -quotient : quotient;
}

export function convertFxHalfEven(
  source: MoneyValue,
  targetCurrency: string,
  rateDecimal: string
): MoneyValue {
  const sourceSpec = getCurrencySpec(source.currency);
  const targetSpec = getCurrencySpec(targetCurrency);

  if (!POSITIVE_DECIMAL_RE.test(rateDecimal)) {
    throw new MoneyContractError("INVALID_FX_RATE", `Invalid decimal FX rate: ${rateDecimal}`);
  }
  const [intPart = "0", fracPart = ""] = rateDecimal.split(".");
  const rateScale = fracPart.length;
  const rateInt = BigInt(intPart + fracPart);
  if (rateInt <= 0n) {
    throw new MoneyContractError("INVALID_FX_RATE", "FX rate must be strictly positive.");
  }

  // Exact scaled BigInt arithmetic avoids IEEE-754 float rounding drift on both sides of the wire.
  const numerator = source.amountMinor * rateInt * 10n ** BigInt(targetSpec.minorUnits);
  const denominator = 10n ** BigInt(sourceSpec.minorUnits + rateScale);
  return {
    currency: targetSpec.code,
    amountMinor: assertInt64Bounds(divideHalfEven(numerator, denominator)),
  };
}

/**
 * Splits minor units using SIGN_PRESERVING_FIRST_N: distributes magnitude evenly and assigns the
 * extra 1 minor unit (with original sign) to the first `remainder` participants so refunds mirror
 * positive expense splits and share sums always equal the exact total.
 */
export function splitDeterministically(total: MoneyValue, participantCount: number): MoneyValue[] {
  if (!Number.isInteger(participantCount) || participantCount <= 0) {
    throw new MoneyContractError(
      "INVALID_PARTICIPANT_COUNT",
      "Participant count must be a positive integer."
    );
  }
  const sign = total.amountMinor < 0n ? -1n : 1n;
  const absTotal = total.amountMinor < 0n ? -total.amountMinor : total.amountMinor;
  const count = BigInt(participantCount);
  const base = absTotal / count;
  const remainder = absTotal % count;

  const shares: MoneyValue[] = [];
  for (let i = 0; i < participantCount; i += 1) {
    const magnitude = base + (BigInt(i) < remainder ? 1n : 0n);
    shares.push({
      currency: total.currency,
      amountMinor: sign * magnitude,
    });
  }
  return shares;
}
