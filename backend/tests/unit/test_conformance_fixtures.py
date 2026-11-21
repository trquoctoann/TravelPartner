from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any

from travel_partner.platform.idempotency import _INT64_MAX, _INT64_MIN, _validate_minor_amount_str

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFORMANCE_DIR = REPO_ROOT / "contracts" / "conformance"

_MINOR_INT_RE = re.compile(r"^(?:0|-?[1-9][0-9]*)$")
_UTC_INSTANT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
_LOCAL_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
_LOCAL_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_OFFSET_RE = re.compile(r"^[+-](?:[01]\d|2[0-3]):[0-5]\d$")


def _parse_minor_units(raw: Any, currency: str, currencies: dict[str, dict[str, Any]]) -> int:
    if currency not in currencies:
        raise ValueError("UNKNOWN_CURRENCY")
    if not isinstance(raw, str):
        raise ValueError("NON_STRING_AMOUNT")
    if _MINOR_INT_RE.fullmatch(raw) is None:
        raise ValueError("INVALID_MINOR_INTEGER")
    parsed = int(raw)
    if parsed < _INT64_MIN or parsed > _INT64_MAX:
        raise ValueError("AMOUNT_OUT_OF_RANGE")
    # Cross-check against the production backend wire validator so bounds never diverge.
    _validate_minor_amount_str(raw)
    return parsed


def _format_canonical_decimal(amount_minor: int, minor_units: int) -> str:
    sign = "-" if amount_minor < 0 else ""
    digits = str(abs(amount_minor))
    if minor_units == 0:
        return f"{sign}{digits}"
    padded = digits.zfill(minor_units + 1)
    return f"{sign}{padded[:-minor_units]}.{padded[-minor_units:]}"


def _convert_fx_half_even(
    *,
    source_minor: int,
    source_decimals: int,
    target_decimals: int,
    rate_decimal: str,
) -> int:
    source_major = Decimal(source_minor) / (Decimal(10) ** source_decimals)
    target_major = source_major * Decimal(rate_decimal)
    target_minor = (target_major * (Decimal(10) ** target_decimals)).quantize(
        Decimal("1"), rounding=ROUND_HALF_EVEN
    )
    return int(target_minor)


def _deterministic_split(total_minor: int, participant_count: int) -> list[str]:
    # SIGN_PRESERVING_FIRST_N: split magnitude evenly so refund splits mirror expense splits.
    sign = -1 if total_minor < 0 else 1
    base, remainder = divmod(abs(total_minor), participant_count)
    return [
        str(sign * (base + (1 if index < remainder else 0))) for index in range(participant_count)
    ]


def _validate_temporal_value(value: dict[str, Any]) -> bool:
    basis = value.get("time_basis")
    if basis == "FIXED_INSTANT":
        utc_instant = value.get("utc_instant")
        local_dt = value.get("local_datetime")
        tz = value.get("timezone")
        if not isinstance(utc_instant, str) or _UTC_INSTANT_RE.fullmatch(utc_instant) is None:
            raise ValueError("INVALID_UTC_INSTANT")
        datetime.fromisoformat(utc_instant.replace("Z", "+00:00"))
        if not isinstance(local_dt, str) or _LOCAL_DATETIME_RE.fullmatch(local_dt) is None:
            raise ValueError("INVALID_LOCAL_DATETIME")
        datetime.fromisoformat(local_dt)
        if not isinstance(tz, str) or not tz.strip():
            raise ValueError("INVALID_TIMEZONE")
        return True

    if basis == "FIXED_LOCAL":
        local_dt = value.get("local_datetime")
        tz = value.get("timezone")
        offset = value.get("offset_at_confirmation")
        if not isinstance(local_dt, str) or _LOCAL_DATETIME_RE.fullmatch(local_dt) is None:
            raise ValueError("INVALID_LOCAL_DATETIME")
        datetime.fromisoformat(local_dt)
        if not isinstance(tz, str) or not tz.strip():
            raise ValueError("INVALID_TIMEZONE")
        if offset is not None and (
            not isinstance(offset, str) or _OFFSET_RE.fullmatch(offset) is None
        ):
            raise ValueError("INVALID_OFFSET")
        return False

    if basis == "RELATIVE_DAY":
        day_index = value.get("day_index")
        if not isinstance(day_index, int) or isinstance(day_index, bool) or day_index < 1:
            raise ValueError("INVALID_DAY_INDEX")
        if value.get("utc_instant") is not None:
            raise ValueError("RELATIVE_DAY_MUST_NOT_HAVE_UTC_INSTANT")
        local_time = value.get("local_time")
        if local_time is not None and (
            not isinstance(local_time, str) or _LOCAL_TIME_RE.fullmatch(local_time) is None
        ):
            raise ValueError("INVALID_LOCAL_TIME")
        return False

    if basis == "DATE_ONLY":
        raw_date = value.get("date")
        if not isinstance(raw_date, str) or _DATE_ONLY_RE.fullmatch(raw_date) is None:
            raise ValueError("INVALID_DATE_ONLY")
        try:
            date.fromisoformat(raw_date)
        except ValueError:
            raise ValueError("INVALID_DATE_ONLY") from None
        return False

    raise ValueError("INVALID_TIME_BASIS")


def test_shared_money_conformance_fixtures_v1() -> None:
    fixture: dict[str, Any] = json.loads(
        (CONFORMANCE_DIR / "money-v1.json").read_text(encoding="utf-8")
    )
    assert fixture["int64_bounds"] == {"min": str(_INT64_MIN), "max": str(_INT64_MAX)}
    assert fixture["split_remainder_policy"] == "SIGN_PRESERVING_FIRST_N"
    currencies: dict[str, dict[str, Any]] = fixture["currencies"]

    for case in fixture["valid_amounts"]:
        minor = _parse_minor_units(case["amount_minor"], case["currency"], currencies)
        decimals = int(currencies[case["currency"]]["minor_units"])
        assert _format_canonical_decimal(minor, decimals) == case["canonical_decimal"], case["id"]

    for case in fixture["invalid_amounts"]:
        try:
            _parse_minor_units(case["raw_amount_minor"], case["currency"], currencies)
        except ValueError as exc:
            assert str(exc) == case["expected_error"], case["id"]
        else:
            raise AssertionError(f"Expected failure for invalid money case: {case['id']}")
        if case["expected_error"] != "UNKNOWN_CURRENCY":
            try:
                _validate_minor_amount_str(case["raw_amount_minor"])
            except ValueError:
                pass
            else:
                raise AssertionError(
                    f"Backend validator unexpectedly accepted invalid money case: {case['id']}"
                )

    for case in fixture["same_currency_additions"]:
        left_cur = case["left"]["currency"]
        right_cur = case["right"]["currency"]
        left_minor = _parse_minor_units(case["left"]["amount_minor"], left_cur, currencies)
        right_minor = _parse_minor_units(case["right"]["amount_minor"], right_cur, currencies)
        if "expected_error" in case:
            assert left_cur != right_cur
            assert case["expected_error"] == "CURRENCY_MISMATCH"
        else:
            assert left_cur == right_cur
            assert str(left_minor + right_minor) == case["expected_amount_minor"]

    for case in fixture["fx_conversions"]:
        src = case["source"]
        src_minor = _parse_minor_units(src["amount_minor"], src["currency"], currencies)
        src_decimals = int(currencies[src["currency"]]["minor_units"])
        tgt_decimals = int(currencies[case["target_currency"]]["minor_units"])
        assert case["rounding"] == "HALF_EVEN"
        actual = _convert_fx_half_even(
            source_minor=src_minor,
            source_decimals=src_decimals,
            target_decimals=tgt_decimals,
            rate_decimal=case["rate_decimal"],
        )
        assert str(actual) == case["expected_target_minor"], case["id"]

    for case in fixture["deterministic_splits"]:
        total = case["total"]
        total_minor = _parse_minor_units(total["amount_minor"], total["currency"], currencies)
        shares = _deterministic_split(total_minor, int(case["participant_count"]))
        assert shares == case["expected_shares_minor"], case["id"]
        assert sum(int(item) for item in shares) == total_minor


def test_shared_time_conformance_fixtures_v1() -> None:
    fixture: dict[str, Any] = json.loads(
        (CONFORMANCE_DIR / "time-v1.json").read_text(encoding="utf-8")
    )

    for case in fixture["valid_values"]:
        has_utc = _validate_temporal_value(case["value"])
        assert has_utc is case["expected_has_utc_instant"], case["id"]

    for case in fixture["invalid_values"]:
        try:
            _validate_temporal_value(case["value"])
        except ValueError as exc:
            assert str(exc) == case["expected_error"], case["id"]
        else:
            raise AssertionError(f"Expected failure for invalid temporal case: {case['id']}")

    assert fixture["dst_error_codes"] == ["AMBIGUOUS_LOCAL_TIME", "NONEXISTENT_LOCAL_TIME"]
