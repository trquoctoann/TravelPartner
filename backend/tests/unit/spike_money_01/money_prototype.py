"""Isolated pure-Python domain prototype for Sprint 0 spike MONEY-01.

Proves TravelPartner Gate A Solo monetary invariants with zero web, ORM,
or cloud SDK dependencies:
- Exact integer minor-unit storage and canonical decimal-string serialization
  (rejecting IEEE-754 floats, booleans, scientific notation, and excess scale).
- Versioned ISO-4217 currency metadata supporting 0-, 2-, and 3-decimal scales.
- Strict currency-mismatch protection across all arithmetic and comparisons.
- Immutable FX rate snapshots with exact rational integer conversion,
  deterministic rounding (ROUND_HALF_EVEN default, ROUND_HALF_UP, ROUND_DOWN),
  and historical immutability vs explicit separate revalued views.
- Four-level Candidate Route cost rollup (Destination, Internal Transit,
  Country Visa with explicit re-entry surcharges, Trip-level) with unit-basis
  scaling, `included_in_main_ticket` zeroing, and Anchor comparisons.
- Three-view budget separation (Initial Target Baseline with EC-01.1 UNSET -> SET
  set-once semantics, revisioned Current Forecast with anti-double-counting,
  and immutable-FX Actual Spending with linked Refunds, soft-delete tombstones,
  exact integer 80%/100% alert thresholds, and Solo privacy isolation).
- Foundational deterministic remainder-conserving split primitive with payer-first
  tie-breaking and exact refund negation symmetry.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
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
CostLevel = Literal[
    "DESTINATION_MAIN_STOP",
    "DESTINATION_DAY_TRIP",
    "INTERNAL_TRANSIT",
    "COUNTRY_VISA",
    "TRIP_LEVEL",
]
CostCategory = Literal[
    "MAIN_TICKET",
    "LODGING",
    "FOOD",
    "LOCAL_TRANSIT",
    "INTER_LEG_TRANSIT",
    "SIGHTSEEING",
    "VISA_DOCS",
    "INSURANCE",
    "CONTINGENCY",
    "OVERLAP_LODGING",
    "OTHER",
]
UnitBasis = Literal[
    "PER_PERSON",
    "PER_PERSON_PER_DAY",
    "PER_ROOM_PER_NIGHT",
    "PER_VEHICLE_OR_TRIP",
    "GROUP_FLAT",
]
BaselineStatus = Literal["UNSET", "SET"]
BookingStatus = Literal["CONFIRMED", "CANCELLED"]
ExpenseScope = Literal["TRIP_SHARED", "PERSONAL_PRIVATE"]
LedgerEntryKind = Literal["EXPENSE", "REFUND"]
BudgetAlertStatus = Literal["UNAVAILABLE", "OK", "WARNING_80", "EXCEEDED_100"]

_VALID_ROUNDING_MODES: frozenset[str] = frozenset(
    {"ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN"}
)
_VALID_FX_SOURCES: frozenset[str] = frozenset(
    {"PROVIDER_REFERENCE", "MANUAL_OVERRIDE", "CARD_STATEMENT", "CASH_EXCHANGE"}
)
_SIGNED_DECIMAL_RE = re.compile(r"\A(-?)(0|[1-9][0-9]*)(?:\.([0-9]+))?\Z")
_UNSIGNED_DECIMAL_RE = re.compile(r"\A(0|[1-9][0-9]*)(?:\.([0-9]+))?\Z")


class MoneyDomainError(ValueError):
    """Structured fail-closed domain error for MONEY-01 invariants."""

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


def _require_strict_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MoneyDomainError(
            "INVALID_MINOR_UNIT_TYPE",
            f"{field_name} must be a strict int (got {type(value).__name__})",
        )
    return value


def _require_non_empty_str(value: object, code: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise MoneyDomainError(code, f"{field_name} must be a non-empty trimmed string")
    return value


def _require_utc_iso_timestamp(value: object, field_name: str) -> str:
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
    _require_strict_int(numerator, "numerator")
    _require_strict_int(denominator, "denominator")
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
        _require_strict_int(self.amount_minor, "amount_minor")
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
        _require_strict_int(factor, "factor")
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
        _require_non_empty_str(self.snapshot_id, "INVALID_FX_SNAPSHOT", "snapshot_id")
        get_currency_spec(self.base_currency, self.currency_registry_version)
        get_currency_spec(self.quote_currency, self.currency_registry_version)
        if self.source_type not in _VALID_FX_SOURCES:
            raise MoneyDomainError(
                "INVALID_FX_SOURCE_TYPE",
                f"Unsupported FX source_type: {self.source_type!r}",
            )
        _require_non_empty_str(self.source_ref, "INVALID_FX_SNAPSHOT", "source_ref")
        _require_utc_iso_timestamp(self.observed_at_utc, "observed_at_utc")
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


# ---------------------------------------------------------------------------
# Four-level Candidate Route Cost Rollup & Anchor Comparison (MOD-01)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteCostLineInput:
    line_id: str
    level: CostLevel
    source_ref_id: str
    category: CostCategory
    unit_basis: UnitBasis
    unit_amount: Money
    fx_snapshot: FxRateSnapshot
    days_applied: int = 1
    nights_applied: int = 0
    room_capacity: int = 2
    vehicle_capacity: int = 4
    trips_count: int = 1
    included_in_main_ticket: bool = False
    country_code: str | None = None
    is_reentry_surcharge: bool = False


@dataclass(frozen=True)
class CandidateRouteCostInput:
    route_id: str
    trip_currency: str
    travelers: int
    total_days: int
    lines: tuple[RouteCostLineInput, ...]
    rounding_mode: RoundingMode = "ROUND_HALF_EVEN"


@dataclass(frozen=True)
class RolledUpCostLine:
    line_id: str
    level: CostLevel
    source_ref_id: str
    category: CostCategory
    unit_basis: UnitBasis
    multiplier: int
    included_in_main_ticket: bool
    source_total: Money
    converted_trip_total: Money
    fx_snapshot_id: str


@dataclass(frozen=True)
class RouteCostRollupResult:
    route_id: str
    trip_currency: str
    travelers: int
    total_days: int
    destination_total_minor: int
    internal_transit_total_minor: int
    country_visa_total_minor: int
    trip_level_total_minor: int
    group_total_minor: int
    per_person_minor: int
    per_person_per_day_minor: int
    included_in_main_ticket_line_ids: tuple[str, ...]
    lines: tuple[RolledUpCostLine, ...]


@dataclass(frozen=True)
class RouteComparisonEntry:
    route_id: str
    is_anchor: bool
    group_total_minor: int
    per_person_minor: int
    per_person_per_day_minor: int
    delta_vs_anchor_group_minor: int
    delta_vs_anchor_per_person_minor: int
    delta_vs_anchor_per_person_per_day_minor: int
    rollup: RouteCostRollupResult


def _ceil_div(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _compute_line_multiplier(line: RouteCostLineInput, travelers: int) -> int:
    if line.unit_basis == "GROUP_FLAT":
        return 1
    if line.unit_basis == "PER_PERSON":
        return travelers
    if line.unit_basis == "PER_PERSON_PER_DAY":
        _require_strict_int(line.days_applied, "days_applied")
        if line.days_applied < 1:
            raise MoneyDomainError(
                "INVALID_UNIT_QUANTITY",
                f"PER_PERSON_PER_DAY requires days_applied >= 1 (line {line.line_id})",
            )
        return travelers * line.days_applied
    if line.unit_basis == "PER_ROOM_PER_NIGHT":
        _require_strict_int(line.nights_applied, "nights_applied")
        _require_strict_int(line.room_capacity, "room_capacity")
        if line.nights_applied < 0 or line.room_capacity < 1:
            raise MoneyDomainError(
                "INVALID_UNIT_QUANTITY",
                f"Invalid room/night parameters on line {line.line_id}",
            )
        return _ceil_div(travelers, line.room_capacity) * line.nights_applied
    if line.unit_basis == "PER_VEHICLE_OR_TRIP":
        _require_strict_int(line.trips_count, "trips_count")
        _require_strict_int(line.vehicle_capacity, "vehicle_capacity")
        if line.trips_count < 1 or line.vehicle_capacity < 1:
            raise MoneyDomainError(
                "INVALID_UNIT_QUANTITY",
                f"Invalid vehicle/trip parameters on line {line.line_id}",
            )
        return _ceil_div(travelers, line.vehicle_capacity) * line.trips_count
    raise MoneyDomainError("INVALID_UNIT_BASIS", f"Unsupported unit_basis: {line.unit_basis!r}")


def rollup_candidate_route_cost(route: CandidateRouteCostInput) -> RouteCostRollupResult:
    get_currency_spec(route.trip_currency)
    _require_strict_int(route.travelers, "travelers")
    _require_strict_int(route.total_days, "total_days")
    if route.travelers < 1 or route.total_days < 1:
        raise MoneyDomainError(
            "INVALID_ROUTE_PARAMETERS",
            "travelers and total_days must both be >= 1",
        )

    seen_line_ids: set[str] = set()
    seen_base_visa_countries: set[str] = set()

    dest_minor = 0
    transit_minor = 0
    visa_minor = 0
    trip_level_minor = 0
    excluded_ids: list[str] = []
    rolled_lines: list[RolledUpCostLine] = []

    for line in route.lines:
        _require_non_empty_str(line.line_id, "INVALID_COST_LINE", "line_id")
        _require_non_empty_str(line.source_ref_id, "INVALID_COST_LINE", "source_ref_id")
        if line.line_id in seen_line_ids:
            raise MoneyDomainError("DUPLICATE_COST_LINE_ID", f"Duplicate line_id: {line.line_id}")
        seen_line_ids.add(line.line_id)

        if line.unit_amount.amount_minor < 0:
            raise MoneyDomainError(
                "NEGATIVE_ESTIMATE_AMOUNT",
                f"Estimate line {line.line_id} cannot have negative unit_amount",
            )
        if line.fx_snapshot.quote_currency != route.trip_currency:
            raise MoneyDomainError(
                "FX_QUOTE_MISMATCH",
                (
                    f"Line {line.line_id} FX quote currency {line.fx_snapshot.quote_currency} "
                    f"does not match trip currency {route.trip_currency}"
                ),
            )
        if line.level == "DESTINATION_DAY_TRIP" and line.category == "LODGING":
            raise MoneyDomainError(
                "DAY_TRIP_LODGING_FORBIDDEN",
                f"Day-Trip line {line.line_id} cannot create independent lodging costs",
            )
        if line.level == "COUNTRY_VISA":
            country = _require_non_empty_str(
                line.country_code, "MISSING_VISA_COUNTRY_CODE", "country_code"
            )
            if not line.is_reentry_surcharge:
                if country in seen_base_visa_countries:
                    raise MoneyDomainError(
                        "DUPLICATE_COUNTRY_VISA_LINE",
                        (
                            f"Duplicate base visa line for country {country}; use "
                            "is_reentry_surcharge=True for multi-entry surcharges"
                        ),
                    )
                seen_base_visa_countries.add(country)

        if line.included_in_main_ticket:
            if line.level not in ("INTERNAL_TRANSIT", "TRIP_LEVEL"):
                raise MoneyDomainError(
                    "INVALID_INCLUDED_IN_MAIN_TICKET_LEVEL",
                    f"Line {line.line_id} at level {line.level} cannot be included_in_main_ticket",
                )
            excluded_ids.append(line.line_id)
            zero_source = Money.zero(line.unit_amount.currency)
            zero_trip = Money.zero(route.trip_currency)
            rolled_lines.append(
                RolledUpCostLine(
                    line_id=line.line_id,
                    level=line.level,
                    source_ref_id=line.source_ref_id,
                    category=line.category,
                    unit_basis=line.unit_basis,
                    multiplier=0,
                    included_in_main_ticket=True,
                    source_total=zero_source,
                    converted_trip_total=zero_trip,
                    fx_snapshot_id=line.fx_snapshot.snapshot_id,
                )
            )
            continue

        multiplier = _compute_line_multiplier(line, route.travelers)
        source_total = line.unit_amount.multiply_int(multiplier)
        converted = convert_money(source_total, line.fx_snapshot)
        trip_minor = converted.converted.amount_minor

        if line.level in ("DESTINATION_MAIN_STOP", "DESTINATION_DAY_TRIP"):
            dest_minor += trip_minor
        elif line.level == "INTERNAL_TRANSIT":
            transit_minor += trip_minor
        elif line.level == "COUNTRY_VISA":
            visa_minor += trip_minor
        else:
            trip_level_minor += trip_minor

        rolled_lines.append(
            RolledUpCostLine(
                line_id=line.line_id,
                level=line.level,
                source_ref_id=line.source_ref_id,
                category=line.category,
                unit_basis=line.unit_basis,
                multiplier=multiplier,
                included_in_main_ticket=False,
                source_total=source_total,
                converted_trip_total=converted.converted,
                fx_snapshot_id=line.fx_snapshot.snapshot_id,
            )
        )

    group_total_minor = dest_minor + transit_minor + visa_minor + trip_level_minor
    per_person_minor = round_rational(group_total_minor, route.travelers, route.rounding_mode)
    per_person_per_day_minor = round_rational(
        group_total_minor,
        route.travelers * route.total_days,
        route.rounding_mode,
    )

    return RouteCostRollupResult(
        route_id=route.route_id,
        trip_currency=route.trip_currency,
        travelers=route.travelers,
        total_days=route.total_days,
        destination_total_minor=dest_minor,
        internal_transit_total_minor=transit_minor,
        country_visa_total_minor=visa_minor,
        trip_level_total_minor=trip_level_minor,
        group_total_minor=group_total_minor,
        per_person_minor=per_person_minor,
        per_person_per_day_minor=per_person_per_day_minor,
        included_in_main_ticket_line_ids=tuple(excluded_ids),
        lines=tuple(rolled_lines),
    )


def compare_candidate_routes(
    anchor: CandidateRouteCostInput,
    candidates: Sequence[CandidateRouteCostInput],
) -> tuple[RouteComparisonEntry, ...]:
    anchor_rollup = rollup_candidate_route_cost(anchor)
    entries: list[RouteComparisonEntry] = [
        RouteComparisonEntry(
            route_id=anchor_rollup.route_id,
            is_anchor=True,
            group_total_minor=anchor_rollup.group_total_minor,
            per_person_minor=anchor_rollup.per_person_minor,
            per_person_per_day_minor=anchor_rollup.per_person_per_day_minor,
            delta_vs_anchor_group_minor=0,
            delta_vs_anchor_per_person_minor=0,
            delta_vs_anchor_per_person_per_day_minor=0,
            rollup=anchor_rollup,
        )
    ]
    seen_route_ids = {anchor_rollup.route_id}
    for cand in candidates:
        if cand.trip_currency != anchor.trip_currency:
            raise MoneyDomainError(
                "CURRENCY_MISMATCH",
                (
                    f"Candidate {cand.route_id} currency {cand.trip_currency} does not match "
                    f"anchor trip currency {anchor.trip_currency}"
                ),
            )
        if cand.route_id in seen_route_ids:
            raise MoneyDomainError("DUPLICATE_ROUTE_ID", f"Duplicate route_id: {cand.route_id}")
        seen_route_ids.add(cand.route_id)
        rollup = rollup_candidate_route_cost(cand)
        entries.append(
            RouteComparisonEntry(
                route_id=rollup.route_id,
                is_anchor=False,
                group_total_minor=rollup.group_total_minor,
                per_person_minor=rollup.per_person_minor,
                per_person_per_day_minor=rollup.per_person_per_day_minor,
                delta_vs_anchor_group_minor=(
                    rollup.group_total_minor - anchor_rollup.group_total_minor
                ),
                delta_vs_anchor_per_person_minor=(
                    rollup.per_person_minor - anchor_rollup.per_person_minor
                ),
                delta_vs_anchor_per_person_per_day_minor=(
                    rollup.per_person_per_day_minor - anchor_rollup.per_person_per_day_minor
                ),
                rollup=rollup,
            )
        )
    return tuple(entries)


# ---------------------------------------------------------------------------
# Three-View Budget Engine & Anti-Double-Counting (BR-01.9, EC-01.1, BR-07.13)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BudgetEstimateItem:
    estimate_id: str
    level: CostLevel
    source_ref_id: str
    category: CostCategory
    amount: ConvertedMoney
    included_in_main_ticket: bool = False
    is_active: bool = True


@dataclass(frozen=True)
class BudgetBookingCommitment:
    booking_id: str
    amount: ConvertedMoney
    status: BookingStatus = "CONFIRMED"
    linked_estimate_id: str | None = None
    leg_id: str | None = None
    country_code: str | None = None


@dataclass(frozen=True)
class ExpenseAuditEvent:
    action: Literal["CREATED", "EDITED", "SOFT_DELETED"]
    actor_user_id: str
    at_utc: str
    before_trip_amount_minor: int | None
    after_trip_amount_minor: int | None
    note: str = ""


@dataclass(frozen=True)
class LedgerExpenseRecord:
    expense_id: str
    owner_user_id: str
    scope: ExpenseScope
    entry_kind: LedgerEntryKind
    original_amount: Money
    fx_snapshot: FxRateSnapshot
    trip_currency_amount_minor: int
    occurred_at_utc: str
    category: CostCategory
    leg_id: str | None = None
    country_code: str | None = None
    linked_booking_id: str | None = None
    linked_estimate_id: str | None = None
    linked_original_expense_id: str | None = None
    deleted_at_utc: str | None = None
    deleted_by_user_id: str | None = None
    audit_trail: tuple[ExpenseAuditEvent, ...] = ()


@dataclass(frozen=True)
class ForecastRevisionSnapshot:
    revision: int
    recorded_at_utc: str
    reason: str
    forecast_total_minor: int
    unbooked_estimates_minor: int
    confirmed_bookings_minor: int


@dataclass(frozen=True)
class TripBudgetState:
    trip_id: str
    trip_currency: str
    owner_user_id: str
    is_solo: bool
    baseline_status: BaselineStatus
    initial_target_budget_minor: int | None
    baseline_set_at_utc: str | None
    baseline_source_revision: int | None
    forecast_revision: int
    forecast_history: tuple[ForecastRevisionSnapshot, ...]
    estimates: tuple[BudgetEstimateItem, ...]
    bookings: tuple[BudgetBookingCommitment, ...]
    expenses: tuple[LedgerExpenseRecord, ...]


@dataclass(frozen=True)
class ThreeViewBudgetReport:
    trip_id: str
    trip_currency: str
    baseline_status: BaselineStatus
    initial_target_budget_minor: int | None
    initial_target_budget_decimal: str | None
    forecast_revision: int
    current_forecast_minor: int
    current_forecast_decimal: str
    unbooked_estimates_minor: int
    confirmed_bookings_minor: int
    replaced_estimate_ids: tuple[str, ...]
    included_in_main_ticket_estimate_ids: tuple[str, ...]
    actual_gross_expense_minor: int
    actual_total_refund_minor: int
    actual_net_minor: int
    actual_net_decimal: str
    active_expense_count: int
    deleted_expense_count: int
    variance_forecast_vs_baseline_minor: int | None
    variance_actual_vs_baseline_minor: int | None
    variance_actual_vs_baseline_bps: int | None
    progress_vs_forecast_bps: int | None
    progress_alert_status: BudgetAlertStatus
    actual_by_leg_minor: tuple[tuple[str, int], ...]
    actual_by_country_minor: tuple[tuple[str, int], ...]
    actual_trip_level_minor: int


@dataclass(frozen=True)
class RevaluedExpenseLine:
    expense_id: str
    original_amount: Money
    historical_trip_minor: int
    revalued_trip_minor: int
    delta_minor: int
    historical_snapshot_id: str
    revaluation_snapshot_id: str


@dataclass(frozen=True)
class RevaluedActualView:
    trip_id: str
    trip_currency: str
    historical_actual_net_minor: int
    revalued_actual_net_minor: int
    fx_revaluation_delta_minor: int
    lines: tuple[RevaluedExpenseLine, ...]


def _compute_forecast_components(
    estimates: Sequence[BudgetEstimateItem],
    bookings: Sequence[BudgetBookingCommitment],
) -> tuple[int, int, int, tuple[str, ...], tuple[str, ...]]:
    replaced_ids = sorted(
        {
            b.linked_estimate_id
            for b in bookings
            if b.status == "CONFIRMED" and b.linked_estimate_id is not None
        }
    )
    replaced_set = set(replaced_ids)
    included_ids = sorted(
        e.estimate_id for e in estimates if e.is_active and e.included_in_main_ticket
    )

    unbooked_minor = sum(
        e.amount.converted.amount_minor
        for e in estimates
        if e.is_active and not e.included_in_main_ticket and e.estimate_id not in replaced_set
    )
    confirmed_minor = sum(
        b.amount.converted.amount_minor for b in bookings if b.status == "CONFIRMED"
    )
    total_minor = unbooked_minor + confirmed_minor
    return (
        total_minor,
        unbooked_minor,
        confirmed_minor,
        tuple(replaced_ids),
        tuple(included_ids),
    )


def _validate_estimates(
    trip_currency: str,
    estimates: Sequence[BudgetEstimateItem],
) -> None:
    seen: set[str] = set()
    for est in estimates:
        _require_non_empty_str(est.estimate_id, "INVALID_ESTIMATE", "estimate_id")
        if est.estimate_id in seen:
            raise MoneyDomainError("DUPLICATE_ESTIMATE_ID", f"Duplicate estimate {est.estimate_id}")
        seen.add(est.estimate_id)
        if est.amount.converted.currency != trip_currency:
            raise MoneyDomainError(
                "CURRENCY_MISMATCH",
                f"Estimate {est.estimate_id} must convert into {trip_currency}",
            )
        if est.amount.original.amount_minor < 0 or est.amount.converted.amount_minor < 0:
            raise MoneyDomainError(
                "NEGATIVE_ESTIMATE_AMOUNT",
                f"Estimate {est.estimate_id} cannot be negative",
            )
        if est.included_in_main_ticket and est.level not in ("INTERNAL_TRANSIT", "TRIP_LEVEL"):
            raise MoneyDomainError(
                "INVALID_INCLUDED_IN_MAIN_TICKET_LEVEL",
                f"Estimate {est.estimate_id} level {est.level} cannot be included_in_main_ticket",
            )


def _validate_estimate_links(
    estimates: Sequence[BudgetEstimateItem],
    bookings: Sequence[BudgetBookingCommitment],
    expenses: Sequence[LedgerExpenseRecord],
) -> None:
    est_map = {e.estimate_id: e for e in estimates}
    for bk in bookings:
        if bk.linked_estimate_id is not None:
            target = est_map.get(bk.linked_estimate_id)
            if target is None:
                raise MoneyDomainError(
                    "BOOKING_LINKED_ESTIMATE_MISSING",
                    f"Booking {bk.booking_id} references missing estimate {bk.linked_estimate_id}",
                )
            if bk.status == "CONFIRMED" and target.included_in_main_ticket:
                raise MoneyDomainError(
                    "BOOKING_LINKED_TO_INCLUDED_TRANSIT",
                    (
                        f"Confirmed booking {bk.booking_id} cannot link to "
                        f"included_in_main_ticket estimate {target.estimate_id}"
                    ),
                )
    for exp in expenses:
        if exp.linked_estimate_id is not None and exp.linked_estimate_id not in est_map:
            raise MoneyDomainError(
                "EXPENSE_LINKED_ESTIMATE_MISSING",
                f"Expense {exp.expense_id} references missing estimate {exp.linked_estimate_id}",
            )


def _assert_cumulative_refunds_within_original(
    original: LedgerExpenseRecord,
    active_refunds: Sequence[LedgerExpenseRecord],
) -> None:
    """Checks cumulative refunds never exceed original expense while allowing same-ccy FX gain."""
    if not active_refunds:
        return
    same_ccy_refunds = [
        r for r in active_refunds if r.original_amount.currency == original.original_amount.currency
    ]
    same_ccy_abs = sum(abs(r.original_amount.amount_minor) for r in same_ccy_refunds)
    if same_ccy_abs > original.original_amount.amount_minor:
        raise MoneyDomainError(
            "REFUND_EXCEEDS_ORIGINAL_EXPENSE",
            (
                f"Cumulative refund exceeds original expense {original.expense_id} "
                f"amount ({original.original_amount.to_decimal_str()} "
                f"{original.original_amount.currency})"
            ),
        )
    if len(same_ccy_refunds) < len(active_refunds):
        # Mixed-currency refunds must also stay within original trip-currency amount.
        all_trip_abs = sum(abs(r.trip_currency_amount_minor) for r in active_refunds)
        if all_trip_abs > original.trip_currency_amount_minor:
            raise MoneyDomainError(
                "REFUND_EXCEEDS_ORIGINAL_EXPENSE",
                f"Mixed-currency refunds exceed original trip amount on {original.expense_id}",
            )


def create_budget_from_standard_finalize(
    *,
    trip_id: str,
    trip_currency: str,
    owner_user_id: str,
    estimates: Sequence[BudgetEstimateItem],
    finalized_at_utc: str,
    is_solo: bool = True,
) -> TripBudgetState:
    get_currency_spec(trip_currency)
    _require_non_empty_str(trip_id, "INVALID_TRIP", "trip_id")
    _require_non_empty_str(owner_user_id, "INVALID_USER", "owner_user_id")
    _require_utc_iso_timestamp(finalized_at_utc, "finalized_at_utc")
    if not estimates or not any(e.is_active for e in estimates):
        raise MoneyDomainError(
            "INCOMPLETE_ESTIMATE_FOR_BASELINE",
            "Standard finalization requires at least one active complete estimate item",
        )
    _validate_estimates(trip_currency, estimates)
    est_tuple = tuple(estimates)
    total, unbooked, confirmed, _, _ = _compute_forecast_components(est_tuple, ())
    rev_snap = ForecastRevisionSnapshot(
        revision=1,
        recorded_at_utc=finalized_at_utc,
        reason="STANDARD_FINALIZE",
        forecast_total_minor=total,
        unbooked_estimates_minor=unbooked,
        confirmed_bookings_minor=confirmed,
    )
    return TripBudgetState(
        trip_id=trip_id,
        trip_currency=trip_currency,
        owner_user_id=owner_user_id,
        is_solo=is_solo,
        baseline_status="SET",
        initial_target_budget_minor=total,
        baseline_set_at_utc=finalized_at_utc,
        baseline_source_revision=1,
        forecast_revision=1,
        forecast_history=(rev_snap,),
        estimates=est_tuple,
        bookings=(),
        expenses=(),
    )


def create_budget_from_known_route_shortcut(
    *,
    trip_id: str,
    trip_currency: str,
    owner_user_id: str,
    is_solo: bool = True,
) -> TripBudgetState:
    """EC-01.1 Known-Route Shortcut: baseline starts strictly UNSET (None, never 0)."""
    get_currency_spec(trip_currency)
    _require_non_empty_str(trip_id, "INVALID_TRIP", "trip_id")
    _require_non_empty_str(owner_user_id, "INVALID_USER", "owner_user_id")
    return TripBudgetState(
        trip_id=trip_id,
        trip_currency=trip_currency,
        owner_user_id=owner_user_id,
        is_solo=is_solo,
        baseline_status="UNSET",
        initial_target_budget_minor=None,
        baseline_set_at_utc=None,
        baseline_source_revision=None,
        forecast_revision=0,
        forecast_history=(),
        estimates=(),
        bookings=(),
        expenses=(),
    )


def confirm_initial_complete_estimate(
    state: TripBudgetState,
    *,
    estimates: Sequence[BudgetEstimateItem],
    confirmed_at_utc: str,
) -> TripBudgetState:
    """EC-01.1 / AC-01.19 set-once transition UNSET -> SET; immutable thereafter."""
    if state.baseline_status == "SET":
        raise MoneyDomainError(
            "BASELINE_ALREADY_SET",
            "Initial target budget baseline is immutable once SET (BR-01.9)",
        )
    _require_utc_iso_timestamp(confirmed_at_utc, "confirmed_at_utc")
    if not estimates or not any(e.is_active for e in estimates):
        raise MoneyDomainError(
            "INCOMPLETE_ESTIMATE_FOR_BASELINE",
            "Confirming initial baseline requires at least one active complete estimate item",
        )
    _validate_estimates(state.trip_currency, estimates)
    est_tuple = tuple(estimates)
    _validate_estimate_links(est_tuple, state.bookings, state.expenses)
    total, unbooked, confirmed, _, _ = _compute_forecast_components(est_tuple, state.bookings)
    next_rev = state.forecast_revision + 1
    rev_snap = ForecastRevisionSnapshot(
        revision=next_rev,
        recorded_at_utc=confirmed_at_utc,
        reason="INITIAL_BASELINE_CONFIRMED",
        forecast_total_minor=total,
        unbooked_estimates_minor=unbooked,
        confirmed_bookings_minor=confirmed,
    )
    return replace(
        state,
        baseline_status="SET",
        initial_target_budget_minor=total,
        baseline_set_at_utc=confirmed_at_utc,
        baseline_source_revision=next_rev,
        forecast_revision=next_rev,
        forecast_history=(*state.forecast_history, rev_snap),
        estimates=est_tuple,
    )


def update_forecast_estimates(
    state: TripBudgetState,
    *,
    estimates: Sequence[BudgetEstimateItem],
    updated_at_utc: str,
    reason: str = "ESTIMATE_UPDATED",
) -> TripBudgetState:
    """Updates Current Forecast monotonically without ever mutating Baseline."""
    _require_utc_iso_timestamp(updated_at_utc, "updated_at_utc")
    _require_non_empty_str(reason, "INVALID_REVISION_REASON", "reason")
    _validate_estimates(state.trip_currency, estimates)
    est_tuple = tuple(estimates)
    _validate_estimate_links(est_tuple, state.bookings, state.expenses)

    total, unbooked, confirmed, _, _ = _compute_forecast_components(est_tuple, state.bookings)
    next_rev = state.forecast_revision + 1
    rev_snap = ForecastRevisionSnapshot(
        revision=next_rev,
        recorded_at_utc=updated_at_utc,
        reason=reason,
        forecast_total_minor=total,
        unbooked_estimates_minor=unbooked,
        confirmed_bookings_minor=confirmed,
    )
    return replace(
        state,
        forecast_revision=next_rev,
        forecast_history=(*state.forecast_history, rev_snap),
        estimates=est_tuple,
    )


def upsert_booking_commitment(
    state: TripBudgetState,
    *,
    booking: BudgetBookingCommitment,
    recorded_at_utc: str,
) -> TripBudgetState:
    """Confirms/updates/cancels a Booking commitment; replaces linked Estimate in Forecast."""
    _require_utc_iso_timestamp(recorded_at_utc, "recorded_at_utc")
    _require_non_empty_str(booking.booking_id, "INVALID_BOOKING", "booking_id")
    if booking.amount.converted.currency != state.trip_currency:
        raise MoneyDomainError(
            "CURRENCY_MISMATCH",
            f"Booking {booking.booking_id} must convert into {state.trip_currency}",
        )
    if booking.amount.original.amount_minor < 0 or booking.amount.converted.amount_minor < 0:
        raise MoneyDomainError(
            "NEGATIVE_BOOKING_AMOUNT",
            f"Booking {booking.booking_id} cannot have negative amount",
        )
    est_map = {e.estimate_id: e for e in state.estimates}
    if booking.linked_estimate_id is not None:
        target = est_map.get(booking.linked_estimate_id)
        if target is None:
            raise MoneyDomainError(
                "BOOKING_LINKED_ESTIMATE_MISSING",
                f"Linked estimate {booking.linked_estimate_id} does not exist",
            )
        if booking.status == "CONFIRMED" and target.included_in_main_ticket:
            raise MoneyDomainError(
                "BOOKING_LINKED_TO_INCLUDED_TRANSIT",
                (
                    f"Confirmed booking {booking.booking_id} cannot link to "
                    f"included_in_main_ticket estimate {target.estimate_id}"
                ),
            )

    replaced = False
    new_bookings: list[BudgetBookingCommitment] = []
    for existing in state.bookings:
        if existing.booking_id == booking.booking_id:
            new_bookings.append(booking)
            replaced = True
        else:
            new_bookings.append(existing)
    if not replaced:
        new_bookings.append(booking)

    bookings_tuple = tuple(new_bookings)
    total, unbooked, confirmed, _, _ = _compute_forecast_components(state.estimates, bookings_tuple)
    next_rev = state.forecast_revision + 1
    reason = f"BOOKING_{booking.status}:{booking.booking_id}"
    rev_snap = ForecastRevisionSnapshot(
        revision=next_rev,
        recorded_at_utc=recorded_at_utc,
        reason=reason,
        forecast_total_minor=total,
        unbooked_estimates_minor=unbooked,
        confirmed_bookings_minor=confirmed,
    )
    return replace(
        state,
        forecast_revision=next_rev,
        forecast_history=(*state.forecast_history, rev_snap),
        bookings=bookings_tuple,
    )


def record_expense(
    state: TripBudgetState,
    *,
    expense_id: str,
    actor_user_id: str,
    scope: ExpenseScope,
    original_amount: Money,
    fx_snapshot: FxRateSnapshot,
    occurred_at_utc: str,
    category: CostCategory,
    leg_id: str | None = None,
    country_code: str | None = None,
    linked_booking_id: str | None = None,
    linked_estimate_id: str | None = None,
) -> TripBudgetState:
    """Records a positive actual Expense anchored to its immutable FX snapshot."""
    _require_non_empty_str(expense_id, "INVALID_EXPENSE", "expense_id")
    _require_non_empty_str(actor_user_id, "INVALID_USER", "actor_user_id")
    _require_utc_iso_timestamp(occurred_at_utc, "occurred_at_utc")
    if state.is_solo and actor_user_id != state.owner_user_id:
        raise MoneyDomainError(
            "ACCESS_DENIED",
            "Only the Solo trip owner may record expenses on this trip",
        )
    if any(e.expense_id == expense_id for e in state.expenses):
        raise MoneyDomainError("DUPLICATE_EXPENSE_ID", f"Duplicate expense_id: {expense_id}")
    if original_amount.amount_minor <= 0:
        raise MoneyDomainError(
            "INVALID_EXPENSE_AMOUNT",
            "EXPENSE original_amount must be strictly > 0; use record_refund for negative entries",
        )
    if fx_snapshot.quote_currency != state.trip_currency:
        raise MoneyDomainError(
            "FX_QUOTE_MISMATCH",
            f"FX quote currency {fx_snapshot.quote_currency} must match {state.trip_currency}",
        )
    if linked_booking_id is not None and not any(
        b.booking_id == linked_booking_id for b in state.bookings
    ):
        raise MoneyDomainError(
            "EXPENSE_LINKED_BOOKING_MISSING",
            f"Booking {linked_booking_id} does not exist",
        )
    if linked_estimate_id is not None and not any(
        e.estimate_id == linked_estimate_id for e in state.estimates
    ):
        raise MoneyDomainError(
            "EXPENSE_LINKED_ESTIMATE_MISSING",
            f"Estimate {linked_estimate_id} does not exist",
        )

    converted = convert_money(original_amount, fx_snapshot)
    audit = ExpenseAuditEvent(
        action="CREATED",
        actor_user_id=actor_user_id,
        at_utc=occurred_at_utc,
        before_trip_amount_minor=None,
        after_trip_amount_minor=converted.converted.amount_minor,
        note=f"fx={fx_snapshot.snapshot_id}@{fx_snapshot.canonical_rate_str}",
    )
    record = LedgerExpenseRecord(
        expense_id=expense_id,
        owner_user_id=actor_user_id,
        scope=scope,
        entry_kind="EXPENSE",
        original_amount=original_amount,
        fx_snapshot=fx_snapshot,
        trip_currency_amount_minor=converted.converted.amount_minor,
        occurred_at_utc=occurred_at_utc,
        category=category,
        leg_id=leg_id,
        country_code=country_code,
        linked_booking_id=linked_booking_id,
        linked_estimate_id=linked_estimate_id,
        linked_original_expense_id=None,
        audit_trail=(audit,),
    )
    return replace(state, expenses=(*state.expenses, record))


def record_refund(
    state: TripBudgetState,
    *,
    refund_id: str,
    actor_user_id: str,
    linked_original_expense_id: str,
    original_refund_amount: Money,
    fx_snapshot: FxRateSnapshot,
    occurred_at_utc: str,
) -> TripBudgetState:
    """Records a negative Refund linked to an active EXPENSE with its own refund-date FX."""
    _require_non_empty_str(refund_id, "INVALID_REFUND", "refund_id")
    _require_non_empty_str(actor_user_id, "INVALID_USER", "actor_user_id")
    _require_utc_iso_timestamp(occurred_at_utc, "occurred_at_utc")
    if state.is_solo and actor_user_id != state.owner_user_id:
        raise MoneyDomainError(
            "ACCESS_DENIED",
            "Only the Solo trip owner may record refunds on this trip",
        )
    if any(e.expense_id == refund_id for e in state.expenses):
        raise MoneyDomainError("DUPLICATE_EXPENSE_ID", f"Duplicate refund_id: {refund_id}")
    if original_refund_amount.amount_minor >= 0:
        raise MoneyDomainError(
            "INVALID_REFUND_AMOUNT",
            "Refund amount must be strictly negative (< 0)",
        )
    if fx_snapshot.quote_currency != state.trip_currency:
        raise MoneyDomainError(
            "FX_QUOTE_MISMATCH",
            f"FX quote currency {fx_snapshot.quote_currency} must match {state.trip_currency}",
        )

    original = next(
        (e for e in state.expenses if e.expense_id == linked_original_expense_id),
        None,
    )
    if original is None or original.deleted_at_utc is not None:
        raise MoneyDomainError(
            "REFUND_TARGET_NOT_FOUND",
            f"Active original expense {linked_original_expense_id} not found",
        )
    if original.entry_kind != "EXPENSE":
        raise MoneyDomainError(
            "REFUND_TARGET_INVALID",
            f"Refund cannot target another refund ({linked_original_expense_id})",
        )
    if original.scope == "PERSONAL_PRIVATE" and original.owner_user_id != actor_user_id:
        raise MoneyDomainError(
            "ACCESS_DENIED",
            "Cannot attach refund to another user's private expense",
        )

    converted = convert_money(original_refund_amount, fx_snapshot)

    # Guard against over-refunding across both same-currency and mixed-currency refunds,
    # while permitting real FX rate gain/loss when all refunds match original currency.
    existing_active_refunds = [
        e
        for e in state.expenses
        if e.entry_kind == "REFUND"
        and e.deleted_at_utc is None
        and e.linked_original_expense_id == original.expense_id
    ]
    audit = ExpenseAuditEvent(
        action="CREATED",
        actor_user_id=actor_user_id,
        at_utc=occurred_at_utc,
        before_trip_amount_minor=None,
        after_trip_amount_minor=converted.converted.amount_minor,
        note=(
            f"refund_of={original.expense_id};"
            f"fx={fx_snapshot.snapshot_id}@{fx_snapshot.canonical_rate_str}"
        ),
    )
    record = LedgerExpenseRecord(
        expense_id=refund_id,
        owner_user_id=original.owner_user_id,
        scope=original.scope,
        entry_kind="REFUND",
        original_amount=original_refund_amount,
        fx_snapshot=fx_snapshot,
        trip_currency_amount_minor=converted.converted.amount_minor,
        occurred_at_utc=occurred_at_utc,
        category=original.category,
        leg_id=original.leg_id,
        country_code=original.country_code,
        linked_booking_id=original.linked_booking_id,
        linked_estimate_id=original.linked_estimate_id,
        linked_original_expense_id=original.expense_id,
        audit_trail=(audit,),
    )
    _assert_cumulative_refunds_within_original(original, [*existing_active_refunds, record])
    return replace(state, expenses=(*state.expenses, record))


def edit_expense(
    state: TripBudgetState,
    *,
    expense_id: str,
    actor_user_id: str,
    edited_at_utc: str,
    new_original_amount: Money | None = None,
    new_fx_snapshot: FxRateSnapshot | None = None,
    note: str = "manual_edit",
) -> TripBudgetState:
    """Edits an active expense/refund with immutable before/after audit logging (BR-07.6)."""
    _require_utc_iso_timestamp(edited_at_utc, "edited_at_utc")
    target = next((e for e in state.expenses if e.expense_id == expense_id), None)
    if target is None:
        raise MoneyDomainError("EXPENSE_NOT_FOUND", f"Expense {expense_id} not found")
    if target.deleted_at_utc is not None:
        raise MoneyDomainError("EXPENSE_ALREADY_DELETED", f"Expense {expense_id} already deleted")
    if target.scope == "PERSONAL_PRIVATE" and target.owner_user_id != actor_user_id:
        raise MoneyDomainError("ACCESS_DENIED", "Cannot edit another user's private expense")
    if state.is_solo and actor_user_id != state.owner_user_id:
        raise MoneyDomainError("ACCESS_DENIED", "Only Solo trip owner may edit expenses")

    updated_amount = (
        new_original_amount if new_original_amount is not None else target.original_amount
    )
    updated_fx = new_fx_snapshot if new_fx_snapshot is not None else target.fx_snapshot
    if target.entry_kind == "EXPENSE" and updated_amount.amount_minor <= 0:
        raise MoneyDomainError("INVALID_EXPENSE_AMOUNT", "Edited EXPENSE amount must be > 0")
    if target.entry_kind == "REFUND" and updated_amount.amount_minor >= 0:
        raise MoneyDomainError("INVALID_REFUND_AMOUNT", "Edited REFUND amount must be < 0")
    if updated_fx.quote_currency != state.trip_currency:
        raise MoneyDomainError(
            "FX_QUOTE_MISMATCH",
            f"FX quote currency {updated_fx.quote_currency} must match {state.trip_currency}",
        )

    converted = convert_money(updated_amount, updated_fx)
    audit = ExpenseAuditEvent(
        action="EDITED",
        actor_user_id=actor_user_id,
        at_utc=edited_at_utc,
        before_trip_amount_minor=target.trip_currency_amount_minor,
        after_trip_amount_minor=converted.converted.amount_minor,
        note=note,
    )
    edited_record = replace(
        target,
        original_amount=updated_amount,
        fx_snapshot=updated_fx,
        trip_currency_amount_minor=converted.converted.amount_minor,
        audit_trail=(*target.audit_trail, audit),
    )

    if edited_record.entry_kind == "EXPENSE":
        active_child_refunds = [
            e
            for e in state.expenses
            if e.entry_kind == "REFUND"
            and e.deleted_at_utc is None
            and e.linked_original_expense_id == edited_record.expense_id
        ]
        _assert_cumulative_refunds_within_original(edited_record, active_child_refunds)
    elif edited_record.linked_original_expense_id is not None:
        parent = next(
            (e for e in state.expenses if e.expense_id == edited_record.linked_original_expense_id),
            None,
        )
        if parent is None or parent.deleted_at_utc is not None:
            raise MoneyDomainError(
                "REFUND_TARGET_NOT_FOUND",
                f"Active parent expense {edited_record.linked_original_expense_id} not found",
            )
        sibling_refunds = [
            edited_record if e.expense_id == edited_record.expense_id else e
            for e in state.expenses
            if e.entry_kind == "REFUND"
            and e.deleted_at_utc is None
            and e.linked_original_expense_id == parent.expense_id
        ]
        _assert_cumulative_refunds_within_original(parent, sibling_refunds)

    updated_expenses = tuple(
        edited_record if e.expense_id == expense_id else e for e in state.expenses
    )
    return replace(state, expenses=updated_expenses)


def soft_delete_expense(
    state: TripBudgetState,
    *,
    expense_id: str,
    actor_user_id: str,
    deleted_at_utc: str,
    cascade_delete_refunds: bool = False,
) -> TripBudgetState:
    """Soft-deletes an expense/refund, preserving immutable audit history (BR-07.6)."""
    _require_utc_iso_timestamp(deleted_at_utc, "deleted_at_utc")
    target = next((e for e in state.expenses if e.expense_id == expense_id), None)
    if target is None:
        raise MoneyDomainError("EXPENSE_NOT_FOUND", f"Expense {expense_id} not found")
    if target.deleted_at_utc is not None:
        raise MoneyDomainError("EXPENSE_ALREADY_DELETED", f"Expense {expense_id} already deleted")
    if target.scope == "PERSONAL_PRIVATE" and target.owner_user_id != actor_user_id:
        raise MoneyDomainError("ACCESS_DENIED", "Cannot delete another user's private expense")
    if state.is_solo and actor_user_id != state.owner_user_id:
        raise MoneyDomainError("ACCESS_DENIED", "Only Solo trip owner may delete expenses")

    active_child_refund_ids = {
        e.expense_id
        for e in state.expenses
        if e.entry_kind == "REFUND"
        and e.deleted_at_utc is None
        and e.linked_original_expense_id == expense_id
    }
    if active_child_refund_ids and not cascade_delete_refunds:
        raise MoneyDomainError(
            "CANNOT_DELETE_EXPENSE_WITH_ACTIVE_REFUNDS",
            (f"Expense {expense_id} still has active refunds: {sorted(active_child_refund_ids)}"),
        )

    ids_to_delete = {expense_id, *active_child_refund_ids}
    updated_expenses: list[LedgerExpenseRecord] = []
    for rec in state.expenses:
        if rec.expense_id in ids_to_delete:
            audit = ExpenseAuditEvent(
                action="SOFT_DELETED",
                actor_user_id=actor_user_id,
                at_utc=deleted_at_utc,
                before_trip_amount_minor=rec.trip_currency_amount_minor,
                after_trip_amount_minor=0,
                note="cascade_with_parent" if rec.expense_id != expense_id else "direct_delete",
            )
            updated_expenses.append(
                replace(
                    rec,
                    deleted_at_utc=deleted_at_utc,
                    deleted_by_user_id=actor_user_id,
                    audit_trail=(*rec.audit_trail, audit),
                )
            )
        else:
            updated_expenses.append(rec)
    return replace(state, expenses=tuple(updated_expenses))


def _visible_expenses_for_viewer(
    state: TripBudgetState,
    viewer_user_id: str,
    *,
    include_personal_for_viewer: bool = True,
) -> tuple[LedgerExpenseRecord, ...]:
    _require_non_empty_str(viewer_user_id, "INVALID_USER", "viewer_user_id")
    if state.is_solo and viewer_user_id != state.owner_user_id:
        raise MoneyDomainError(
            "ACCESS_DENIED",
            "Unauthorized viewer cannot access Solo trip expenses or budget summary (AC-07.9)",
        )
    visible: list[LedgerExpenseRecord] = []
    for rec in state.expenses:
        if rec.scope == "PERSONAL_PRIVATE":
            if include_personal_for_viewer and rec.owner_user_id == viewer_user_id:
                visible.append(rec)
        else:
            visible.append(rec)
    return tuple(visible)


def evaluate_three_view_budget(
    state: TripBudgetState,
    *,
    viewer_user_id: str,
    include_personal_for_viewer: bool = True,
) -> ThreeViewBudgetReport:
    """Computes Baseline, Current Forecast, and Actual Spending with zero double-counting."""
    visible_expenses = _visible_expenses_for_viewer(
        state,
        viewer_user_id,
        include_personal_for_viewer=include_personal_for_viewer,
    )
    (
        forecast_minor,
        unbooked_minor,
        confirmed_minor,
        replaced_est_ids,
        included_est_ids,
    ) = _compute_forecast_components(state.estimates, state.bookings)

    active_expenses = [e for e in visible_expenses if e.deleted_at_utc is None]
    deleted_count = len(visible_expenses) - len(active_expenses)

    gross_minor = sum(
        e.trip_currency_amount_minor for e in active_expenses if e.entry_kind == "EXPENSE"
    )
    refund_minor = sum(
        e.trip_currency_amount_minor for e in active_expenses if e.entry_kind == "REFUND"
    )
    actual_net_minor = gross_minor + refund_minor

    by_leg: dict[str, int] = {}
    by_country: dict[str, int] = {}
    trip_level_actual_minor = 0
    for rec in active_expenses:
        if rec.leg_id is not None:
            by_leg[rec.leg_id] = by_leg.get(rec.leg_id, 0) + rec.trip_currency_amount_minor
        if rec.country_code is not None:
            by_country[rec.country_code] = (
                by_country.get(rec.country_code, 0) + rec.trip_currency_amount_minor
            )
        if rec.leg_id is None and rec.country_code is None:
            trip_level_actual_minor += rec.trip_currency_amount_minor

    if state.baseline_status == "UNSET" or state.initial_target_budget_minor is None:
        baseline_decimal: str | None = None
        var_forecast_vs_base: int | None = None
        var_actual_vs_base: int | None = None
        var_actual_vs_base_bps: int | None = None
    else:
        base_minor = state.initial_target_budget_minor
        baseline_decimal = Money(base_minor, state.trip_currency).to_decimal_str()
        var_forecast_vs_base = forecast_minor - base_minor
        var_actual_vs_base = actual_net_minor - base_minor
        var_actual_vs_base_bps = (
            round_rational((actual_net_minor - base_minor) * 10_000, base_minor, "ROUND_HALF_EVEN")
            if base_minor > 0
            else None
        )

    if forecast_minor <= 0:
        progress_bps: int | None = None
        alert_status: BudgetAlertStatus = "UNAVAILABLE"
    else:
        progress_bps = round_rational(
            actual_net_minor * 10_000,
            forecast_minor,
            "ROUND_HALF_EVEN",
        )
        # Exact integer cross-multiplication avoids float threshold drift at 80% / 100%.
        if actual_net_minor * 100 >= forecast_minor * 100:
            alert_status = "EXCEEDED_100"
        elif actual_net_minor * 100 >= forecast_minor * 80:
            alert_status = "WARNING_80"
        else:
            alert_status = "OK"

    return ThreeViewBudgetReport(
        trip_id=state.trip_id,
        trip_currency=state.trip_currency,
        baseline_status=state.baseline_status,
        initial_target_budget_minor=state.initial_target_budget_minor,
        initial_target_budget_decimal=baseline_decimal,
        forecast_revision=state.forecast_revision,
        current_forecast_minor=forecast_minor,
        current_forecast_decimal=Money(forecast_minor, state.trip_currency).to_decimal_str(),
        unbooked_estimates_minor=unbooked_minor,
        confirmed_bookings_minor=confirmed_minor,
        replaced_estimate_ids=replaced_est_ids,
        included_in_main_ticket_estimate_ids=included_est_ids,
        actual_gross_expense_minor=gross_minor,
        actual_total_refund_minor=refund_minor,
        actual_net_minor=actual_net_minor,
        actual_net_decimal=Money(actual_net_minor, state.trip_currency).to_decimal_str(),
        active_expense_count=len(active_expenses),
        deleted_expense_count=deleted_count,
        variance_forecast_vs_baseline_minor=var_forecast_vs_base,
        variance_actual_vs_baseline_minor=var_actual_vs_base,
        variance_actual_vs_baseline_bps=var_actual_vs_base_bps,
        progress_vs_forecast_bps=progress_bps,
        progress_alert_status=alert_status,
        actual_by_leg_minor=tuple(sorted(by_leg.items())),
        actual_by_country_minor=tuple(sorted(by_country.items())),
        actual_trip_level_minor=trip_level_actual_minor,
    )


def revalue_actuals_at_rates(
    state: TripBudgetState,
    *,
    viewer_user_id: str,
    reference_snapshots_by_currency: Mapping[str, FxRateSnapshot],
    include_personal_for_viewer: bool = True,
) -> RevaluedActualView:
    """Read-only what-if revaluation using newer FX rates without mutating historical actuals."""
    visible_expenses = _visible_expenses_for_viewer(
        state,
        viewer_user_id,
        include_personal_for_viewer=include_personal_for_viewer,
    )
    active = [e for e in visible_expenses if e.deleted_at_utc is None]
    lines: list[RevaluedExpenseLine] = []
    hist_total = 0
    reval_total = 0

    for rec in active:
        src_ccy = rec.original_amount.currency
        snap = reference_snapshots_by_currency.get(src_ccy)
        if snap is None:
            if src_ccy == state.trip_currency:
                snap = FxRateSnapshot.identity(
                    state.trip_currency,
                    observed_at_utc=rec.occurred_at_utc,
                    snapshot_id=f"fx-identity-{state.trip_currency}",
                )
            else:
                raise MoneyDomainError(
                    "MISSING_REVALUATION_FX_SNAPSHOT",
                    f"No revaluation FX snapshot supplied for currency {src_ccy}",
                )
        if snap.quote_currency != state.trip_currency:
            raise MoneyDomainError(
                "FX_QUOTE_MISMATCH",
                f"Revaluation snapshot {snap.snapshot_id} quote currency must be "
                f"{state.trip_currency}",
            )
        revalued = convert_money(rec.original_amount, snap).converted.amount_minor
        hist_total += rec.trip_currency_amount_minor
        reval_total += revalued
        lines.append(
            RevaluedExpenseLine(
                expense_id=rec.expense_id,
                original_amount=rec.original_amount,
                historical_trip_minor=rec.trip_currency_amount_minor,
                revalued_trip_minor=revalued,
                delta_minor=revalued - rec.trip_currency_amount_minor,
                historical_snapshot_id=rec.fx_snapshot.snapshot_id,
                revaluation_snapshot_id=snap.snapshot_id,
            )
        )

    return RevaluedActualView(
        trip_id=state.trip_id,
        trip_currency=state.trip_currency,
        historical_actual_net_minor=hist_total,
        revalued_actual_net_minor=reval_total,
        fx_revaluation_delta_minor=reval_total - hist_total,
        lines=tuple(lines),
    )


# ---------------------------------------------------------------------------
# Foundational Deterministic Remainder-Conserving Split Primitive (BR-07.7)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SplitShare:
    participant_id: str
    amount: Money
    received_remainder_minor: int


@dataclass(frozen=True)
class SplitResult:
    total: Money
    payer_id: str
    total_remainder_minor: int
    remainder_recipient_ids: tuple[str, ...]
    shares: tuple[SplitShare, ...]


def split_by_weights(
    total: Money,
    weights: Mapping[str, int],
    *,
    payer_id: str,
) -> SplitResult:
    """Deterministic BR-07.7 split assigning rounding remainders to the payer by default.

    Algorithm on `abs(total.amount_minor)` with sign restored at the end:
    1. Each participant receives `floor(|total| * weight / total_weight)`.
    2. Residual `leftover = |total| - sum(floors)` (`0 <= leftover < len(eligible)`):
       - Default (`BR-07.7`): if `payer_id` participates with `weight > 0`, the full
         rounding discrepancy `leftover` is added to `payer_id`'s share and surfaced via
         `total_remainder_minor` / `remainder_recipient_ids` for preview before saving.
       - Fallback (payer paid externally or has `weight == 0`): distribute `+1` minor unit
         each to the top `leftover` eligible (`weight > 0`) participants ranked by
         `(descending fractional remainder, ascending participant_id)`.

    Guarantees:
    1. Exact conservation: `sum(share.amount.amount_minor) == total.amount_minor`.
    2. Sign consistency: positive expenses never produce negative shares (and vice versa).
    3. Exact refund negation symmetry: `split(-total) == -split(total)`.
    """
    if not isinstance(total, Money):
        raise MoneyDomainError("INVALID_MONEY_OPERAND", "total must be a Money instance")
    _require_non_empty_str(payer_id, "INVALID_PARTICIPANT", "payer_id")
    if not weights:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")

    validated_weights: list[tuple[str, int]] = []
    weight_map: dict[str, int] = {}
    total_weight = 0
    for pid, weight in sorted(weights.items()):
        _require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        _require_strict_int(weight, f"weight[{pid}]")
        if weight < 0:
            raise MoneyDomainError("NEGATIVE_SPLIT_WEIGHT", f"Weight for {pid} cannot be negative")
        validated_weights.append((pid, weight))
        weight_map[pid] = weight
        total_weight += weight

    if total_weight <= 0:
        raise MoneyDomainError("ZERO_TOTAL_SPLIT_WEIGHT", "Sum of split weights must be > 0")

    sign = -1 if total.amount_minor < 0 else 1
    abs_total = abs(total.amount_minor)

    floors: dict[str, int] = {}
    rem_numerators: dict[str, int] = {}
    floor_sum = 0
    for pid, weight in validated_weights:
        product = abs_total * weight
        q, r = divmod(product, total_weight)
        floors[pid] = q
        rem_numerators[pid] = r
        floor_sum += q

    leftover = abs_total - floor_sum
    extra_by_pid: dict[str, int] = {}
    if leftover > 0:
        if weight_map.get(payer_id, 0) > 0:
            extra_by_pid[payer_id] = leftover
            recipient_ids: tuple[str, ...] = (payer_id,)
        else:
            ranked = sorted(
                (pid for pid, weight in validated_weights if weight > 0),
                key=lambda pid: (-rem_numerators[pid], pid),
            )
            recipient_ids = tuple(ranked[:leftover])
            for pid in recipient_ids:
                extra_by_pid[pid] = 1
    else:
        recipient_ids = ()

    shares: list[SplitShare] = []
    for pid, _ in validated_weights:
        extra_abs = extra_by_pid.get(pid, 0)
        final_minor = sign * (floors[pid] + extra_abs)
        shares.append(
            SplitShare(
                participant_id=pid,
                amount=Money(
                    amount_minor=final_minor,
                    currency=total.currency,
                    currency_registry_version=total.currency_registry_version,
                ),
                received_remainder_minor=sign * extra_abs,
            )
        )

    return SplitResult(
        total=total,
        payer_id=payer_id,
        total_remainder_minor=sign * leftover,
        remainder_recipient_ids=recipient_ids,
        shares=tuple(shares),
    )


def split_equal(
    total: Money,
    participant_ids: Sequence[str],
    *,
    payer_id: str,
) -> SplitResult:
    if not participant_ids:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")
    weights: dict[str, int] = {}
    for pid in participant_ids:
        _require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        if pid in weights:
            raise MoneyDomainError("DUPLICATE_PARTICIPANT", f"Duplicate participant: {pid}")
        weights[pid] = 1
    return split_by_weights(total, weights, payer_id=payer_id)


def split_by_percentages(
    total: Money,
    percentages: Mapping[str, str],
    *,
    payer_id: str,
) -> SplitResult:
    """Validates exact 100% total (AC-07.2) with zero floats and splits deterministically."""
    if not percentages:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")
    parsed: list[tuple[str, int, int]] = []
    max_scale = 0
    for pid, raw_pct in sorted(percentages.items()):
        _require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        val, scale = parse_unsigned_decimal(raw_pct, error_code="INVALID_PERCENTAGE")
        if scale > MAX_PERCENTAGE_FRACTIONAL_DIGITS:
            raise MoneyDomainError(
                "INVALID_PERCENTAGE",
                f"Percentage fractional digits ({scale}) exceed {MAX_PERCENTAGE_FRACTIONAL_DIGITS}",
            )
        max_scale = max(max_scale, scale)
        parsed.append((pid, val, scale))

    weights: dict[str, int] = {}
    scaled_sum = 0
    target_sum = 100 * (10**max_scale)
    for pid, val, scale in parsed:
        scaled = val * (10 ** (max_scale - scale))
        weights[pid] = scaled
        scaled_sum += scaled

    if scaled_sum != target_sum:
        raise MoneyDomainError(
            "PERCENTAGE_SUM_NOT_100",
            f"Percentages must sum to exactly 100% (scaled sum {scaled_sum} != {target_sum})",
        )
    return split_by_weights(total, weights, payer_id=payer_id)


def split_by_exact_amounts(
    total: Money,
    exact_shares: Mapping[str, Money],
    *,
    payer_id: str,
) -> SplitResult:
    """Validates currency match, sign consistency, and exact sum == total (BR-07.7)."""
    if not isinstance(total, Money):
        raise MoneyDomainError("INVALID_MONEY_OPERAND", "total must be a Money instance")
    _require_non_empty_str(payer_id, "INVALID_PARTICIPANT", "payer_id")
    if not exact_shares:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")

    running = Money.zero(total.currency, total.currency_registry_version)
    shares: list[SplitShare] = []
    for pid, share_money in sorted(exact_shares.items()):
        _require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        running = running.add(share_money)
        if total.amount_minor > 0 and share_money.amount_minor < 0:
            raise MoneyDomainError(
                "INVALID_EXACT_SHARE_SIGN",
                f"Positive expense cannot have negative share for {pid}",
            )
        if total.amount_minor < 0 and share_money.amount_minor > 0:
            raise MoneyDomainError(
                "INVALID_EXACT_SHARE_SIGN",
                f"Negative refund cannot have positive share for {pid}",
            )
        if total.amount_minor == 0 and share_money.amount_minor != 0:
            raise MoneyDomainError(
                "INVALID_EXACT_SHARE_SIGN",
                f"Zero total cannot have non-zero share for {pid}",
            )
        shares.append(
            SplitShare(
                participant_id=pid,
                amount=share_money,
                received_remainder_minor=0,
            )
        )

    if running.amount_minor != total.amount_minor:
        raise MoneyDomainError(
            "EXACT_SPLIT_SUM_MISMATCH",
            (
                f"Exact split sum ({running.to_decimal_str()}) does not equal total "
                f"({total.to_decimal_str()})"
            ),
        )

    return SplitResult(
        total=total,
        payer_id=payer_id,
        total_remainder_minor=0,
        remainder_recipient_ids=(),
        shares=tuple(shares),
    )
