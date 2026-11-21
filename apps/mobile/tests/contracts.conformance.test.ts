import moneyFixture from "@contracts/conformance/money-v1.json";
import timeFixture from "@contracts/conformance/time-v1.json";

import {
  addSameCurrency,
  convertFxHalfEven,
  formatCanonicalDecimal,
  MoneyContractError,
  parseMoneyWire,
  serializeMoneyMinor,
  splitDeterministically,
} from "@/platform/contracts/money";
import {
  hasMaterializedUtcInstant,
  parseTemporalContract,
  TimeContractError,
} from "@/platform/contracts/time";

describe("shared money-v1 conformance fixtures", () => {
  it("parses and formats every valid amount across 0, 2, 3 decimals and >MAX_SAFE_INTEGER", () => {
    for (const item of moneyFixture.valid_amounts) {
      const parsed = parseMoneyWire(item.amount_minor, item.currency);
      expect(serializeMoneyMinor(parsed)).toBe(item.amount_minor);
      expect(formatCanonicalDecimal(parsed)).toBe(item.canonical_decimal);
    }
  });

  it("rejects every invalid wire representation with the exact contract error code", () => {
    for (const item of moneyFixture.invalid_amounts) {
      let caught: unknown;
      try {
        parseMoneyWire(item.raw_amount_minor, item.currency);
      } catch (error) {
        caught = error;
      }
      expect(caught).toBeInstanceOf(MoneyContractError);
      expect((caught as MoneyContractError).code).toBe(item.expected_error);
    }
  });

  it("enforces same-currency addition, rejects currency mismatch, and guards INT64 overflow", () => {
    for (const item of moneyFixture.same_currency_additions) {
      const left = parseMoneyWire(item.left.amount_minor, item.left.currency);
      const right = parseMoneyWire(item.right.amount_minor, item.right.currency);
      if ("expected_error" in item && item.expected_error) {
        expect(() => addSameCurrency(left, right)).toThrow(MoneyContractError);
        try {
          addSameCurrency(left, right);
        } catch (error) {
          expect((error as MoneyContractError).code).toBe(item.expected_error);
        }
      } else {
        const sum = addSameCurrency(left, right);
        expect(serializeMoneyMinor(sum)).toBe(item.expected_amount_minor);
      }
    }

    const maxInt64 = parseMoneyWire(moneyFixture.int64_bounds.max, "USD");
    const oneCent = parseMoneyWire("1", "USD");
    expect(() => addSameCurrency(maxInt64, oneCent)).toThrow(MoneyContractError);
    try {
      addSameCurrency(maxInt64, oneCent);
    } catch (error) {
      expect((error as MoneyContractError).code).toBe("AMOUNT_OUT_OF_RANGE");
    }
  });

  it("executes exact BigInt HALF_EVEN FX conversions matching Python Decimal fixtures", () => {
    for (const item of moneyFixture.fx_conversions) {
      const source = parseMoneyWire(item.source.amount_minor, item.source.currency);
      const converted = convertFxHalfEven(source, item.target_currency, item.rate_decimal);
      expect(converted.currency).toBe(item.target_currency);
      expect(serializeMoneyMinor(converted)).toBe(item.expected_target_minor);
    }
  });

  it("splits amounts deterministically with share sum equal to total", () => {
    for (const item of moneyFixture.deterministic_splits) {
      const total = parseMoneyWire(item.total.amount_minor, item.total.currency);
      const shares = splitDeterministically(total, item.participant_count);
      expect(shares.map(serializeMoneyMinor)).toEqual(item.expected_shares_minor);
      const sum = shares.reduce((acc, share) => acc + share.amountMinor, 0n);
      expect(sum).toBe(total.amountMinor);
    }
  });
});

describe("shared time-v1 conformance fixtures", () => {
  it("parses every valid discriminated temporal value and preserves Unicode labels verbatim", () => {
    for (const item of timeFixture.valid_values) {
      const parsed = parseTemporalContract(item.value);
      expect(hasMaterializedUtcInstant(parsed)).toBe(item.expected_has_utc_instant);
      if ("label" in item.value && typeof item.value.label === "string" && "label" in parsed) {
        expect(parsed.label).toBe(item.value.label);
      }
    }
  });

  it("rejects every invalid temporal contract with the exact contract error code", () => {
    for (const item of timeFixture.invalid_values) {
      let caught: unknown;
      try {
        parseTemporalContract(item.value);
      } catch (error) {
        caught = error;
      }
      expect(caught).toBeInstanceOf(TimeContractError);
      expect((caught as TimeContractError).code).toBe(item.expected_error);
    }
  });

  it("declares standard DST error codes", () => {
    expect(timeFixture.dst_error_codes).toEqual(["AMBIGUOUS_LOCAL_TIME", "NONEXISTENT_LOCAL_TIME"]);
  });
});
