"""Pure-Python exact monetary, currency registry, and FX conversion domain primitives.

Promoted from ADR-005 / MONEY-01 with zero framework, database, or cloud SDK imports.
All monetary storage uses strict integer minor units (`int`), canonical decimal-string
serialization, and exact rational integer FX conversion matching `NUMERIC(24, 12)`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

CURRENCY_REGISTRY_VERSION = "iso4217-subset/v1"
MONEY_RULE_SET_VERSION = "money-01/v1"
MAX_FX_RATE_FRACTIONAL_DIGITS = 12
MAX_FX_RATE_INTEGER_DIGITS = 12
MAX_FX_RATE_TOTAL_DIGITS = 24
MAX_PERCENTAGE_FRACTIONAL_DIGITS = 6

RoundingMode = Literal["ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN"]
FxSourceType = Literal[
    "PROVIDER_REFERENCE",
    "MANUAL_OVERRIDE",
    "CARD_STATEMENT",
    "CASH_EXCHANGE",
]

_VALID_ROUNDING_MODES: frozenset[str] = frozenset(
    {"ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN"}
)
_VALID_FX_SOURCES: frozenset[str] = frozenset(
    {"PROVIDER_REFERENCE", "MANUAL_OVERRIDE", "CARD_STATEMENT", "CASH_EXCHANGE"}
)
_SIGNED_DECIMAL_RE = re.compile(r"\A(-?)(0|[1-9][0-9]*)(?:\.([0-9]+))?\Z")
_UNSIGNED_DECIMAL_RE = re.compile(r"\A(0|[1-9][0-9]*)(?:\.([0-9]+))?\Z")


class MoneyDomainError(ValueError):
    """Structured fail-closed domain error for ADR-005 monetary invariants."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class CurrencySpec:
    code: str
    minor_unit_scale: int
    display_name: str


CURRENCY_REGISTRY_V1: Mapping[str, CurrencySpec] = {
    # 0-decimal currencies
    "VND": CurrencySpec(code="VND", minor_unit_scale=0, display_name="Vietnamese Dong"),
    "JPY": CurrencySpec(code="JPY", minor_unit_scale=0, display_name="Japanese Yen"),
    "KRW": CurrencySpec(code="KRW", minor_unit_scale=0, display_name="South Korean Won"),
    # 2-decimal currencies
    "USD": CurrencySpec(code="USD", minor_unit_scale=2, display_name="US Dollar"),
    "EUR": CurrencySpec(code="EUR", minor_unit_scale=2, display_name="Euro"),
    "SGD": CurrencySpec(code="SGD", minor_unit_scale=2, display_name="Singapore Dollar"),
    "THB": CurrencySpec(code="THB", minor_unit_scale=2, display_name="Thai Baht"),
    "GBP": CurrencySpec(code="GBP", minor_unit_scale=2, display_name="British Pound"),
    "AUD": CurrencySpec(code="AUD", minor_unit_scale=2, display_name="Australian Dollar"),
    "CAD": CurrencySpec(code="CAD", minor_unit_scale=2, display_name="Canadian Dollar"),
    "CHF": CurrencySpec(code="CHF", minor_unit_scale=2, display_name="Swiss Franc"),
    "CNY": CurrencySpec(code="CNY", minor_unit_scale=2, display_name="Chinese Yuan"),
    "HKD": CurrencySpec(code="HKD", minor_unit_scale=2, display_name="Hong Kong Dollar"),
    "TWD": CurrencySpec(code="TWD", minor_unit_scale=2, display_name="New Taiwan Dollar"),
    # 3-decimal currencies
    "KWD": CurrencySpec(code="KWD", minor_unit_scale=3, display_name="Kuwaiti Dinar"),
    "BHD": CurrencySpec(code="BHD", minor_unit_scale=3, display_name="Bahraini Dinar"),
    "OMR": CurrencySpec(code="OMR", minor_unit_scale=3, display_name="Omani Rial"),
    "JOD": CurrencySpec(code="JOD", minor_unit_scale=3, display_name="Jordanian Dinar"),
    "TND": CurrencySpec(code="TND", minor_unit_scale=3, display_name="Tunisian Dinar"),
}


def get_currency_spec(
    currency: object,
    registry_version: str = CURRENCY_REGISTRY_VERSION,
) -> CurrencySpec:
    if registry_version != CURRENCY_REGISTRY_VERSION:
        raise MoneyDomainError(
            "UNSUPPORTED_CURRENCY_REGISTRY_VERSION",
            f"Unsupported currency registry version: {registry_version!r}",
        )
    if not isinstance(currency, str) or currency not in CURRENCY_REGISTRY_V1:
        raise MoneyDomainError(
            "UNKNOWN_CURRENCY",
            f"Currency {currency!r} is not present in {CURRENCY_REGISTRY_VERSION}",
        )
    return CURRENCY_REGISTRY_V1[currency]


def require_strict_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MoneyDomainError(
            "INVALID_MINOR_UNIT_TYPE",
            f"{field_name} must be a strict int (got {type(value).__name__})",
        )
    return value


def require_non_empty_str(value: object, code: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise MoneyDomainError(code, f"{field_name} must be a non-empty trimmed string")
    return value


def require_utc_iso_timestamp(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise MoneyDomainError("INVALID_UTC_TIMESTAMP", f"{field_name} must be an ISO UTC string")
    if not (value.endswith("Z") or value.endswith("+00:00") or value.endswith("-00:00")):
        raise MoneyDomainError(
            "INVALID_UTC_TIMESTAMP",
            f"{field_name} must be strictly UTC (ending in Z or +00:00): {value!r}",
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise MoneyDomainError(
            "INVALID_UTC_TIMESTAMP",
            f"{field_name} is not a valid ISO-8601 timestamp: {value!r}",
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        raise MoneyDomainError(
            "INVALID_UTC_TIMESTAMP",
            f"{field_name} must carry zero UTC offset: {value!r}",
        )
    return value


def parse_unsigned_decimal(raw: object, *, error_code: str) -> tuple[int, int]:
    """Parse a strict unsigned decimal string into (scaled_int, scale) with zero floats."""
    if not isinstance(raw, str):
        raise MoneyDomainError(
            error_code,
            f"Decimal value must be a string (got {type(raw).__name__})",
        )
    match = _UNSIGNED_DECIMAL_RE.fullmatch(raw)
    if match is None:
        raise MoneyDomainError(error_code, f"Invalid decimal string: {raw!r}")
    int_part, frac_part = match.group(1), match.group(2) or ""
    scale = len(frac_part)
    scaled_int = int(int_part + frac_part)
    return scaled_int, scale


def format_canonical_unsigned_decimal(scaled_int: int, scale: int) -> str:
    """Format a positive decimal trimming insignificant trailing fractional zeros."""
    if scaled_int < 0 or scale < 0:
        raise MoneyDomainError("INVALID_DECIMAL_STRING", "Expected non-negative scaled value")
    if scale == 0:
        return str(scaled_int)
    divisor = 10**scale
    whole, frac = divmod(scaled_int, divisor)
    frac_str = str(frac).zfill(scale).rstrip("0")
    if not frac_str:
        return str(whole)
    return f"{whole}.{frac_str}"


def round_rational(
    numerator: int,
    denominator: int,
    rounding_mode: RoundingMode = "ROUND_HALF_EVEN",
) -> int:
    """Exact rational rounding symmetric around zero (matches Decimal.quantize)."""
    require_strict_int(numerator, "numerator")
    require_strict_int(denominator, "denominator")
    if denominator <= 0:
        raise MoneyDomainError("INVALID_DENOMINATOR", "denominator must be > 0")
    if rounding_mode not in _VALID_ROUNDING_MODES:
        raise MoneyDomainError("INVALID_ROUNDING_MODE", f"Unsupported mode: {rounding_mode!r}")

    sign = -1 if numerator < 0 else 1
    abs_num = abs(numerator)
    quotient, remainder = divmod(abs_num, denominator)

    if rounding_mode == "ROUND_DOWN" or remainder == 0:
        rounded_abs = quotient
    elif rounding_mode == "ROUND_HALF_UP":
        rounded_abs = quotient + (1 if remainder * 2 >= denominator else 0)
    else:  # ROUND_HALF_EVEN
        twice_rem = remainder * 2
        if twice_rem > denominator:
            rounded_abs = quotient + 1
        elif twice_rem < denominator:
            rounded_abs = quotient
        else:
            rounded_abs = quotient + (1 if quotient % 2 == 1 else 0)

    return sign * rounded_abs


@dataclass(frozen=True)
class Money:
    """Immutable exact minor-unit monetary value object."""

    amount_minor: int
    currency: str
    currency_registry_version: str = CURRENCY_REGISTRY_VERSION

    def __post_init__(self) -> None:
        require_strict_int(self.amount_minor, "amount_minor")
        get_currency_spec(self.currency, self.currency_registry_version)

    @property
    def scale(self) -> int:
        return CURRENCY_REGISTRY_V1[self.currency].minor_unit_scale

    @classmethod
    def zero(
        cls,
        currency: str,
        currency_registry_version: str = CURRENCY_REGISTRY_VERSION,
    ) -> Money:
        return cls(
            amount_minor=0,
            currency=currency,
            currency_registry_version=currency_registry_version,
        )

    @classmethod
    def from_decimal_str(
        cls,
        raw: object,
        currency: str,
        currency_registry_version: str = CURRENCY_REGISTRY_VERSION,
    ) -> Money:
        spec = get_currency_spec(currency, currency_registry_version)
        if not isinstance(raw, str):
            raise MoneyDomainError(
                "INVALID_DECIMAL_STRING",
                f"Monetary decimal input must be a string (got {type(raw).__name__})",
            )
        match = _SIGNED_DECIMAL_RE.fullmatch(raw)
        if match is None:
            raise MoneyDomainError(
                "INVALID_DECIMAL_STRING",
                f"Invalid monetary decimal string: {raw!r}",
            )
        sign_str, int_part, frac_part = match.group(1), match.group(2), match.group(3) or ""
        if len(frac_part) > spec.minor_unit_scale:
            raise MoneyDomainError(
                "INVALID_DECIMAL_SCALE",
                (
                    f"Input {raw!r} has {len(frac_part)} fractional digits, exceeding "
                    f"{spec.code} scale {spec.minor_unit_scale}"
                ),
            )
        padded_frac = frac_part.ljust(spec.minor_unit_scale, "0")
        abs_minor = int(int_part + padded_frac) if padded_frac else int(int_part)
        if sign_str == "-" and abs_minor == 0:
            raise MoneyDomainError(
                "INVALID_DECIMAL_STRING",
                f"Negative zero is not allowed in canonical decimal input: {raw!r}",
            )
        signed_minor = -abs_minor if sign_str == "-" else abs_minor
        return cls(
            amount_minor=signed_minor,
            currency=spec.code,
            currency_registry_version=currency_registry_version,
        )

    def to_decimal_str(self) -> str:
        scale = self.scale
        if scale == 0:
            return str(self.amount_minor)
        sign = "-" if self.amount_minor < 0 else ""
        abs_minor = abs(self.amount_minor)
        whole, frac = divmod(abs_minor, 10**scale)
        return f"{sign}{whole}.{str(frac).zfill(scale)}"

    def to_wire_dict(self) -> dict[str, str]:
        return {
            "amount": self.to_decimal_str(),
            "currency": self.currency,
            "currency_registry_version": self.currency_registry_version,
        }

    def _assert_same_currency(self, other: object) -> Money:
        if not isinstance(other, Money):
            raise MoneyDomainError(
                "INVALID_MONEY_OPERAND",
                f"Expected Money operand (got {type(other).__name__})",
            )
        if self.currency_registry_version != other.currency_registry_version:
            raise MoneyDomainError(
                "CURRENCY_REGISTRY_MISMATCH",
                (
                    f"Cannot combine {self.currency_registry_version} with "
                    f"{other.currency_registry_version}"
                ),
            )
        if self.currency != other.currency:
            raise MoneyDomainError(
                "CURRENCY_MISMATCH",
                f"Cannot combine {self.currency} and {other.currency} without FX conversion",
            )
        return other

    def add(self, other: Money) -> Money:
        other_money = self._assert_same_currency(other)
        return Money(
            amount_minor=self.amount_minor + other_money.amount_minor,
            currency=self.currency,
            currency_registry_version=self.currency_registry_version,
        )

    def sub(self, other: Money) -> Money:
        other_money = self._assert_same_currency(other)
        return Money(
            amount_minor=self.amount_minor - other_money.amount_minor,
            currency=self.currency,
            currency_registry_version=self.currency_registry_version,
        )

    def negate(self) -> Money:
        return Money(
            amount_minor=-self.amount_minor,
            currency=self.currency,
            currency_registry_version=self.currency_registry_version,
        )

    def multiply_int(self, factor: int) -> Money:
        require_strict_int(factor, "factor")
        return Money(
            amount_minor=self.amount_minor * factor,
            currency=self.currency,
            currency_registry_version=self.currency_registry_version,
        )

    def compare(self, other: Money) -> int:
        other_money = self._assert_same_currency(other)
        if self.amount_minor < other_money.amount_minor:
            return -1
        if self.amount_minor > other_money.amount_minor:
            return 1
        return 0

    def __add__(self, other: object) -> Money:
        if not isinstance(other, Money):
            raise MoneyDomainError(
                "INVALID_MONEY_OPERAND",
                f"Cannot add Money and {type(other).__name__}",
            )
        return self.add(other)

    def __sub__(self, other: object) -> Money:
        if not isinstance(other, Money):
            raise MoneyDomainError(
                "INVALID_MONEY_OPERAND",
                f"Cannot subtract {type(other).__name__} from Money",
            )
        return self.sub(other)


def sum_money(
    items: Sequence[Money],
    currency: str,
    currency_registry_version: str = CURRENCY_REGISTRY_VERSION,
) -> Money:
    total = Money.zero(currency, currency_registry_version)
    for item in items:
        total = total.add(item)
    return total


@dataclass(frozen=True)
class FxRateSnapshot:
    """Immutable FX conversion rate snapshot with provenance and rounding policy."""

    snapshot_id: str
    base_currency: str
    quote_currency: str
    rate: str
    source_type: FxSourceType
    source_ref: str
    observed_at_utc: str
    rounding_mode: RoundingMode = "ROUND_HALF_EVEN"
    currency_registry_version: str = CURRENCY_REGISTRY_VERSION

    def __post_init__(self) -> None:
        require_non_empty_str(self.snapshot_id, "INVALID_FX_SNAPSHOT", "snapshot_id")
        get_currency_spec(self.base_currency, self.currency_registry_version)
        get_currency_spec(self.quote_currency, self.currency_registry_version)
        if self.source_type not in _VALID_FX_SOURCES:
            raise MoneyDomainError(
                "INVALID_FX_SOURCE_TYPE",
                f"Unsupported FX source_type: {self.source_type!r}",
            )
        require_non_empty_str(self.source_ref, "INVALID_FX_SNAPSHOT", "source_ref")
        require_utc_iso_timestamp(self.observed_at_utc, "observed_at_utc")
        if self.rounding_mode not in _VALID_ROUNDING_MODES:
            raise MoneyDomainError(
                "INVALID_ROUNDING_MODE",
                f"Unsupported rounding mode: {self.rounding_mode!r}",
            )
        scaled_int, scale = parse_unsigned_decimal(self.rate, error_code="INVALID_FX_RATE")
        if scaled_int <= 0:
            raise MoneyDomainError("NON_POSITIVE_FX_RATE", "FX rate must be strictly > 0")
        if scale > MAX_FX_RATE_FRACTIONAL_DIGITS:
            raise MoneyDomainError(
                "FX_RATE_PRECISION_EXCEEDED",
                f"FX rate fractional digits ({scale}) exceed {MAX_FX_RATE_FRACTIONAL_DIGITS}",
            )
        int_part_str = self.rate.split(".", 1)[0]
        if len(int_part_str) > MAX_FX_RATE_INTEGER_DIGITS:
            raise MoneyDomainError(
                "FX_RATE_PRECISION_EXCEEDED",
                (
                    f"FX rate integer digits ({len(int_part_str)}) exceed "
                    f"{MAX_FX_RATE_INTEGER_DIGITS} (PostgreSQL NUMERIC(24, 12) bound)"
                ),
            )
        total_digits = len(str(scaled_int))
        if total_digits > MAX_FX_RATE_TOTAL_DIGITS:
            raise MoneyDomainError(
                "FX_RATE_PRECISION_EXCEEDED",
                f"FX rate total digits ({total_digits}) exceed {MAX_FX_RATE_TOTAL_DIGITS}",
            )
        if self.base_currency == self.quote_currency and scaled_int != 10**scale:
            raise MoneyDomainError(
                "IDENTITY_FX_RATE_MUST_BE_ONE",
                (
                    f"Identity conversion {self.base_currency}->{self.quote_currency} "
                    f"requires rate 1 (got {self.rate!r})"
                ),
            )

    @property
    def canonical_rate_str(self) -> str:
        scaled_int, scale = parse_unsigned_decimal(self.rate, error_code="INVALID_FX_RATE")
        return format_canonical_unsigned_decimal(scaled_int, scale)

    @classmethod
    def identity(
        cls,
        currency: str,
        *,
        observed_at_utc: str,
        snapshot_id: str = "fx-identity",
        rounding_mode: RoundingMode = "ROUND_HALF_EVEN",
    ) -> FxRateSnapshot:
        return cls(
            snapshot_id=snapshot_id,
            base_currency=currency,
            quote_currency=currency,
            rate="1",
            source_type="PROVIDER_REFERENCE",
            source_ref="identity",
            observed_at_utc=observed_at_utc,
            rounding_mode=rounding_mode,
        )


@dataclass(frozen=True)
class ConvertedMoney:
    """Result of converting a Money amount under an immutable FxRateSnapshot."""

    original: Money
    converted: Money
    fx_snapshot: FxRateSnapshot
    was_rounded: bool


def convert_money(money: Money, snapshot: FxRateSnapshot) -> ConvertedMoney:
    if not isinstance(money, Money):
        raise MoneyDomainError("INVALID_MONEY_OPERAND", "money must be a Money instance")
    if not isinstance(snapshot, FxRateSnapshot):
        raise MoneyDomainError("INVALID_FX_SNAPSHOT", "snapshot must be an FxRateSnapshot")
    if money.currency_registry_version != snapshot.currency_registry_version:
        raise MoneyDomainError(
            "CURRENCY_REGISTRY_MISMATCH",
            "Money and FxRateSnapshot registry versions do not match",
        )
    if money.currency != snapshot.base_currency:
        raise MoneyDomainError(
            "FX_CURRENCY_MISMATCH",
            (
                f"Snapshot {snapshot.snapshot_id} converts "
                f"{snapshot.base_currency}->{snapshot.quote_currency}, "
                f"not {money.currency}"
            ),
        )

    base_scale = get_currency_spec(snapshot.base_currency).minor_unit_scale
    quote_scale = get_currency_spec(snapshot.quote_currency).minor_unit_scale
    rate_num, rate_scale = parse_unsigned_decimal(snapshot.rate, error_code="INVALID_FX_RATE")

    numerator = money.amount_minor * rate_num * (10**quote_scale)
    denominator = 10 ** (base_scale + rate_scale)
    converted_minor = round_rational(numerator, denominator, snapshot.rounding_mode)
    was_rounded = (abs(numerator) % denominator) != 0

    return ConvertedMoney(
        original=money,
        converted=Money(
            amount_minor=converted_minor,
            currency=snapshot.quote_currency,
            currency_registry_version=snapshot.currency_registry_version,
        ),
        fx_snapshot=snapshot,
        was_rounded=was_rounded,
    )
