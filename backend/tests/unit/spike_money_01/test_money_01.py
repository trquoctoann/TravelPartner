"""Verification suite for Sprint 0 spike MONEY-01.

Covers AC-MN-01 through AC-MN-08:
- Pure-domain AST boundary (zero web/DB/cloud SDK imports).
- Versioned 0/2/3-decimal ISO-4217 currency registry, minor-unit storage,
  canonical decimal-string serialization, float/invalid-input rejection,
  and lossless arithmetic above IEEE-754 Number.MAX_SAFE_INTEGER (2^53 - 1).
- Strict currency-mismatch protection and immutable FX rate snapshots.
- Exact rational FX conversion oracle-checked against 80-digit Decimal across
  1,000 seeded random cross-scale conversions and rounding modes.
- Historical actual immutability vs explicit read-only revalued view (AC-07.8).
- Four-level Candidate Route cost rollup, unit-basis scaling (AC-01.4),
  included_in_main_ticket zeroing (AC-01.9), Country Visa re-entry rules,
  and Anchor comparison (AC-01.1).
- Three-view budget engine (EC-01.1 UNSET -> SET set-once baseline, AC-07.7
  anti-double-counting, EC-07.2 exact integer 80%/100% alerts, linked Refunds,
  edit/soft-delete audit preservation, Solo privacy AC-07.9).
- Foundational deterministic remainder-conserving splits with 1,000 seeded
  property tests and exact refund negation symmetry.
- 500 seeded randomized three-view budget sequences verifying anti-double-count
  and baseline immutability invariants on every transition.
- 100% conformance against shared `money_conformance_vectors_v1.json`.
"""

from __future__ import annotations

import ast
import json
import random
from decimal import (
    ROUND_DOWN as DEC_ROUND_DOWN,
)
from decimal import (
    ROUND_HALF_EVEN as DEC_ROUND_HALF_EVEN,
)
from decimal import (
    ROUND_HALF_UP as DEC_ROUND_HALF_UP,
)
from decimal import (
    Decimal,
    localcontext,
)
from pathlib import Path
from typing import Any, cast

import pytest

from .money_prototype import (
    CURRENCY_REGISTRY_V1,
    CURRENCY_REGISTRY_VERSION,
    BudgetBookingCommitment,
    BudgetEstimateItem,
    CandidateRouteCostInput,
    CostCategory,
    CostLevel,
    FxRateSnapshot,
    Money,
    MoneyDomainError,
    RoundingMode,
    RouteCostLineInput,
    TripBudgetState,
    UnitBasis,
    compare_candidate_routes,
    confirm_initial_complete_estimate,
    convert_money,
    create_budget_from_known_route_shortcut,
    create_budget_from_standard_finalize,
    edit_expense,
    evaluate_three_view_budget,
    record_expense,
    record_refund,
    revalue_actuals_at_rates,
    rollup_candidate_route_cost,
    soft_delete_expense,
    split_by_exact_amounts,
    split_by_percentages,
    split_by_weights,
    split_equal,
    sum_money,
    update_forecast_estimates,
    upsert_booking_commitment,
)

SPIKE_DIR = Path(__file__).resolve().parent
CONFORMANCE_PATH = SPIKE_DIR / "money_conformance_vectors_v1.json"
PROTOTYPE_PATH = SPIKE_DIR / "money_prototype.py"

FORBIDDEN_FRAMEWORK_IMPORTS = frozenset(
    {
        "fastapi",
        "sqlalchemy",
        "pydantic",
        "pydantic_settings",
        "psycopg",
        "boto3",
        "botocore",
        "httpx",
        "uvicorn",
        "alembic",
        "travel_partner",
    }
)

_DEC_ROUNDING_MAP: dict[RoundingMode, str] = {
    "ROUND_HALF_EVEN": DEC_ROUND_HALF_EVEN,
    "ROUND_HALF_UP": DEC_ROUND_HALF_UP,
    "ROUND_DOWN": DEC_ROUND_DOWN,
}


def _fx_snap(
    base: str,
    quote: str,
    rate: str,
    *,
    snapshot_id: str = "fx-1",
    rounding_mode: RoundingMode = "ROUND_HALF_EVEN",
    observed_at_utc: str = "2026-12-03T01:00:00Z",
) -> FxRateSnapshot:
    return FxRateSnapshot(
        snapshot_id=snapshot_id,
        base_currency=base,
        quote_currency=quote,
        rate=rate,
        source_type="PROVIDER_REFERENCE",
        source_ref="ecb-test",
        observed_at_utc=observed_at_utc,
        rounding_mode=rounding_mode,
    )


# ---------------------------------------------------------------------------
# AC-MN-08: Architecture Purity (Zero Framework/DB/SDK Imports)
# ---------------------------------------------------------------------------


def test_money_prototype_imports_zero_frameworks_or_app_code() -> None:
    tree = ast.parse(PROTOTYPE_PATH.read_text(encoding="utf-8"))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".", 1)[0])
    assert imported_roots.isdisjoint(FORBIDDEN_FRAMEWORK_IMPORTS), (
        f"Forbidden imports detected: {imported_roots & FORBIDDEN_FRAMEWORK_IMPORTS}"
    )


# ---------------------------------------------------------------------------
# AC-MN-01: Minor Units, 0/2/3-Decimal Registry, Serialization & BigInt Safety
# ---------------------------------------------------------------------------


def test_money_parsing_formatting_and_fail_closed_validation() -> None:
    # 0-, 2-, and 3-decimal currencies
    assert Money.from_decimal_str("1650000", "VND").amount_minor == 1_650_000
    assert Money.from_decimal_str("1650000", "VND").to_decimal_str() == "1650000"
    assert Money.from_decimal_str("12.5", "USD").to_decimal_str() == "12.50"
    assert Money.from_decimal_str("-0.05", "USD").amount_minor == -5
    assert Money.from_decimal_str("-0.05", "USD").to_decimal_str() == "-0.05"
    assert Money.from_decimal_str("1.250", "KWD").amount_minor == 1250
    assert Money.from_decimal_str("1.25", "KWD").to_decimal_str() == "1.250"
    assert Money.from_decimal_str("-0.005", "BHD").to_decimal_str() == "-0.005"

    # Lossless arithmetic strictly above IEEE-754 Number.MAX_SAFE_INTEGER (2^53 - 1)
    huge_a = Money.from_decimal_str("9007199254740993", "VND")
    huge_b = Money.from_decimal_str("2", "VND")
    assert (huge_a + huge_b).to_decimal_str() == "9007199254740995"
    assert (huge_a + huge_b).to_wire_dict() == {
        "amount": "9007199254740995",
        "currency": "VND",
        "currency_registry_version": CURRENCY_REGISTRY_VERSION,
    }

    # Reject float, bool, Decimal, str in minor units
    for bad_minor in (12.5, True, False, Decimal("10"), "100"):
        with pytest.raises(MoneyDomainError) as exc_info:
            Money(cast(Any, bad_minor), "USD")
        assert exc_info.value.code == "INVALID_MINOR_UNIT_TYPE"

    # Reject non-string, malformed, scientific, negative-zero, excess-scale decimal inputs
    for raw_bad, ccy, expected_code in (
        (12.50, "USD", "INVALID_DECIMAL_STRING"),
        ("1e5", "VND", "INVALID_DECIMAL_STRING"),
        ("NaN", "USD", "INVALID_DECIMAL_STRING"),
        ("Infinity", "USD", "INVALID_DECIMAL_STRING"),
        ("+10.00", "USD", "INVALID_DECIMAL_STRING"),
        ("01.00", "USD", "INVALID_DECIMAL_STRING"),
        (" 10.00", "USD", "INVALID_DECIMAL_STRING"),
        ("1,000", "VND", "INVALID_DECIMAL_STRING"),
        ("-0", "VND", "INVALID_DECIMAL_STRING"),
        ("-0.00", "USD", "INVALID_DECIMAL_STRING"),
        ("1650000.0", "VND", "INVALID_DECIMAL_SCALE"),
        ("12.345", "USD", "INVALID_DECIMAL_SCALE"),
        ("1.2345", "KWD", "INVALID_DECIMAL_SCALE"),
        ("10.00", "usd", "UNKNOWN_CURRENCY"),
        ("10.00", "BTC", "UNKNOWN_CURRENCY"),
    ):
        with pytest.raises(MoneyDomainError) as exc_info:
            Money.from_decimal_str(raw_bad, ccy)
        assert exc_info.value.code == expected_code

    with pytest.raises(MoneyDomainError) as reg_exc:
        Money(100, "USD", currency_registry_version="iso4217-subset/v99")
    assert reg_exc.value.code == "UNSUPPORTED_CURRENCY_REGISTRY_VERSION"


# ---------------------------------------------------------------------------
# AC-MN-02 & AC-MN-03: Currency Mismatch, FX Validation & Decimal Oracle
# ---------------------------------------------------------------------------


def test_currency_mismatch_and_fx_snapshot_fail_closed() -> None:
    usd = Money.from_decimal_str("10.00", "USD")
    vnd = Money.from_decimal_str("250000", "VND")

    for op in (
        lambda: usd + vnd,
        lambda: usd - vnd,
        lambda: usd.compare(vnd),
        lambda: sum_money([usd, vnd], "USD"),
    ):
        with pytest.raises(MoneyDomainError) as exc_info:
            op()
        assert exc_info.value.code == "CURRENCY_MISMATCH"

    # Non-positive rate, invalid rate, non-UTC timestamp, non-unit identity, NUMERIC(24,12) overflow
    for bad_rate, base, quote, code in (
        ("0", "USD", "VND", "NON_POSITIVE_FX_RATE"),
        ("0.000", "USD", "VND", "NON_POSITIVE_FX_RATE"),
        ("-165", "JPY", "VND", "INVALID_FX_RATE"),
        ("1e2", "JPY", "VND", "INVALID_FX_RATE"),
        (165.0, "JPY", "VND", "INVALID_FX_RATE"),
        ("1.0001", "USD", "USD", "IDENTITY_FX_RATE_MUST_BE_ONE"),
        ("0.1234567890123", "USD", "VND", "FX_RATE_PRECISION_EXCEEDED"),
        ("1000000000000", "USD", "VND", "FX_RATE_PRECISION_EXCEEDED"),
    ):
        with pytest.raises(MoneyDomainError) as exc_info:
            FxRateSnapshot(
                snapshot_id="fx-bad",
                base_currency=base,
                quote_currency=quote,
                rate=cast(Any, bad_rate),
                source_type="PROVIDER_REFERENCE",
                source_ref="test",
                observed_at_utc="2026-12-03T01:00:00Z",
            )
        assert exc_info.value.code == code

    # Identity rate "1.000" is valid and normalizes to canonical "1"
    id_snap = _fx_snap("USD", "USD", "1.000")
    assert id_snap.canonical_rate_str == "1"
    assert convert_money(usd, id_snap).converted == usd

    # Non-UTC timestamp rejected
    with pytest.raises(MoneyDomainError) as tz_exc:
        _fx_snap("JPY", "VND", "165", observed_at_utc="2026-12-03T08:00:00+07:00")
    assert tz_exc.value.code == "INVALID_UTC_TIMESTAMP"

    # Mismatched currency on convert rejected
    jpy_to_vnd = _fx_snap("JPY", "VND", "165")
    with pytest.raises(MoneyDomainError) as conv_exc:
        convert_money(usd, jpy_to_vnd)
    assert conv_exc.value.code == "FX_CURRENCY_MISMATCH"


def test_fx_conversion_matches_80_digit_decimal_oracle_1000_cases() -> None:
    rng = random.Random(20261203)  # noqa: S311 - deterministic property-test seed
    currencies = sorted(CURRENCY_REGISTRY_V1.keys())
    rounding_modes: tuple[RoundingMode, ...] = ("ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN")

    for idx in range(1_000):
        base = rng.choice(currencies)
        quote = rng.choice(currencies)
        mode = rng.choice(rounding_modes)
        base_scale = CURRENCY_REGISTRY_V1[base].minor_unit_scale
        quote_scale = CURRENCY_REGISTRY_V1[quote].minor_unit_scale

        # Mix small ties, negative refunds, and > 2^53 values
        bucket = idx % 4
        if bucket == 0:
            amount_minor = rng.randint(-50, 50)
        elif bucket == 1:
            amount_minor = rng.randint(-10_000_000, 10_000_000)
        elif bucket == 2:
            amount_minor = rng.randint(9_007_199_254_740_992, 9_007_199_254_999_999)
        else:
            amount_minor = -rng.randint(1, 500_000)

        if base == quote:
            rate_str = "1"
        else:
            rate_frac_digits = rng.randint(0, 8)
            int_val = rng.randint(0, 50_000)
            frac_val = rng.randint(0, (10**rate_frac_digits) - 1) if rate_frac_digits > 0 else 0
            if int_val == 0 and frac_val == 0:
                frac_val = 1
            rate_str = (
                f"{int_val}.{str(frac_val).zfill(rate_frac_digits)}"
                if rate_frac_digits > 0
                else str(int_val)
            )

        money = Money(amount_minor, base)
        snap = _fx_snap(base, quote, rate_str, snapshot_id=f"fx-{idx}", rounding_mode=mode)
        converted = convert_money(money, snap)

        # Independent high-precision Decimal oracle
        with localcontext() as ctx:
            ctx.prec = 80
            ctx.rounding = _DEC_ROUNDING_MAP[mode]
            dec_major = Decimal(amount_minor) / (Decimal(10) ** base_scale)
            dec_rate = Decimal(rate_str)
            dec_target_minor = (dec_major * dec_rate) * (Decimal(10) ** quote_scale)
            oracle_minor = int(dec_target_minor.quantize(Decimal("1")))

        assert converted.converted.amount_minor == oracle_minor, (
            f"Mismatch on case {idx}: {money} @ {rate_str} ({mode})"
        )


# ---------------------------------------------------------------------------
# AC-MN-04: Four-Level Candidate Route Cost Rollup & Anchor Comparison
# ---------------------------------------------------------------------------


def test_four_level_route_rollup_scaling_main_ticket_and_anchor_comparison() -> None:
    fx_vnd = _fx_snap("VND", "VND", "1", snapshot_id="fx-vnd")
    fx_jpy = _fx_snap("JPY", "VND", "165", snapshot_id="fx-jpy")
    fx_usd = _fx_snap("USD", "VND", "25000", snapshot_id="fx-usd")

    def build_route(route_id: str, travelers: int, total_days: int) -> CandidateRouteCostInput:
        return CandidateRouteCostInput(
            route_id=route_id,
            trip_currency="VND",
            travelers=travelers,
            total_days=total_days,
            lines=(
                RouteCostLineInput(
                    line_id="main-ticket",
                    level="TRIP_LEVEL",
                    source_ref_id="trip-1",
                    category="MAIN_TICKET",
                    unit_basis="PER_PERSON",
                    unit_amount=Money(15_000_000, "VND"),
                    fx_snapshot=fx_vnd,
                ),
                # AC-01.9: boundary and internal flights included in main ticket contribute 0
                RouteCostLineInput(
                    line_id="boundary-out",
                    level="TRIP_LEVEL",
                    source_ref_id="boundary-start",
                    category="INTER_LEG_TRANSIT",
                    unit_basis="PER_PERSON",
                    unit_amount=Money(6_000_000, "VND"),
                    fx_snapshot=fx_vnd,
                    included_in_main_ticket=True,
                ),
                RouteCostLineInput(
                    line_id="internal-air",
                    level="INTERNAL_TRANSIT",
                    source_ref_id="tr-tyo-osa",
                    category="INTER_LEG_TRANSIT",
                    unit_basis="PER_PERSON",
                    unit_amount=Money(3_000_000, "VND"),
                    fx_snapshot=fx_vnd,
                    included_in_main_ticket=True,
                ),
                # Lodging per room/night (capacity 2) + overnight train + overlap hotel
                RouteCostLineInput(
                    line_id="hotel-tokyo",
                    level="DESTINATION_MAIN_STOP",
                    source_ref_id="stop-tokyo",
                    category="LODGING",
                    unit_basis="PER_ROOM_PER_NIGHT",
                    unit_amount=Money(20_000, "JPY"),
                    fx_snapshot=fx_jpy,
                    nights_applied=3,
                    room_capacity=2,
                ),
                RouteCostLineInput(
                    line_id="daytrip-nikko",
                    level="DESTINATION_DAY_TRIP",
                    source_ref_id="dt-nikko",
                    category="SIGHTSEEING",
                    unit_basis="PER_VEHICLE_OR_TRIP",
                    unit_amount=Money(12_000, "JPY"),
                    fx_snapshot=fx_jpy,
                    vehicle_capacity=4,
                    trips_count=1,
                ),
                RouteCostLineInput(
                    line_id="visa-jp",
                    level="COUNTRY_VISA",
                    source_ref_id="JP",
                    category="VISA_DOCS",
                    unit_basis="PER_PERSON",
                    unit_amount=Money.from_decimal_str("30.00", "USD"),
                    fx_snapshot=fx_usd,
                    country_code="JP",
                ),
                # EC-01.5: Explicit multi-entry surcharge allowed without duplicating base visa
                RouteCostLineInput(
                    line_id="visa-jp-reentry",
                    level="COUNTRY_VISA",
                    source_ref_id="JP",
                    category="VISA_DOCS",
                    unit_basis="PER_PERSON",
                    unit_amount=Money.from_decimal_str("10.00", "USD"),
                    fx_snapshot=fx_usd,
                    country_code="JP",
                    is_reentry_surcharge=True,
                ),
                RouteCostLineInput(
                    line_id="group-wifi",
                    level="TRIP_LEVEL",
                    source_ref_id="trip-1",
                    category="OTHER",
                    unit_basis="GROUP_FLAT",
                    unit_amount=Money(500_000, "VND"),
                    fx_snapshot=fx_vnd,
                ),
            ),
        )

    # AC-01.4: 2 travelers vs 4 travelers scaling
    r2 = rollup_candidate_route_cost(build_route("jp-2pax", travelers=2, total_days=5))
    r4 = rollup_candidate_route_cost(build_route("jp-4pax", travelers=4, total_days=5))

    assert r2.included_in_main_ticket_line_ids == ("boundary-out", "internal-air")
    assert r2.internal_transit_total_minor == 0
    # 2 pax: 1 room * 3 nights * 20k JPY * 165 = 9.9M; 1 vehicle * 12k * 165 = 1.98M => 11.88M
    assert r2.destination_total_minor == 11_880_000
    # 2 pax visa: 2 * ($30+$10) * 25000 = 2.0M
    assert r2.country_visa_total_minor == 2_000_000
    # 2 pax trip: 2 * 15M + 0.5M flat = 30.5M
    assert r2.trip_level_total_minor == 30_500_000
    assert r2.group_total_minor == 44_380_000
    assert r2.per_person_minor == 22_190_000
    assert r2.per_person_per_day_minor == 4_438_000

    # 4 pax: rooms double (2 rooms -> 19.8M), vehicle stays 1 (cap 4 -> 1.98M),
    # group wifi stays 0.5M flat, per-person items double!
    assert r4.destination_total_minor == 21_780_000
    assert r4.country_visa_total_minor == 4_000_000
    assert r4.trip_level_total_minor == 60_500_000
    assert r4.group_total_minor == 86_280_000
    assert r4.per_person_minor == 21_570_000  # cheaper per person due to shared vehicle + flat wifi

    # AC-01.1: Anchor comparison reports group, per-person, per-person-per-day & signed deltas
    compared = compare_candidate_routes(
        build_route("anchor-2pax", travelers=2, total_days=5),
        [build_route("cand-4pax", travelers=4, total_days=5)],
    )
    assert compared[0].is_anchor is True
    assert compared[0].delta_vs_anchor_group_minor == 0
    assert compared[1].is_anchor is False
    assert compared[1].delta_vs_anchor_group_minor == 86_280_000 - 44_380_000
    assert compared[1].delta_vs_anchor_per_person_minor == 21_570_000 - 22_190_000

    # Negative guards: duplicate base country visa and Day-Trip lodging rejected
    with pytest.raises(MoneyDomainError) as visa_exc:
        rollup_candidate_route_cost(
            CandidateRouteCostInput(
                route_id="dup-visa",
                trip_currency="VND",
                travelers=1,
                total_days=3,
                lines=(
                    RouteCostLineInput(
                        line_id="v1",
                        level="COUNTRY_VISA",
                        source_ref_id="JP",
                        category="VISA_DOCS",
                        unit_basis="PER_PERSON",
                        unit_amount=Money(750_000, "VND"),
                        fx_snapshot=fx_vnd,
                        country_code="JP",
                    ),
                    RouteCostLineInput(
                        line_id="v2",
                        level="COUNTRY_VISA",
                        source_ref_id="JP",
                        category="VISA_DOCS",
                        unit_basis="PER_PERSON",
                        unit_amount=Money(750_000, "VND"),
                        fx_snapshot=fx_vnd,
                        country_code="JP",
                    ),
                ),
            )
        )
    assert visa_exc.value.code == "DUPLICATE_COUNTRY_VISA_LINE"

    with pytest.raises(MoneyDomainError) as dt_exc:
        rollup_candidate_route_cost(
            CandidateRouteCostInput(
                route_id="dt-lodging",
                trip_currency="VND",
                travelers=1,
                total_days=3,
                lines=(
                    RouteCostLineInput(
                        line_id="bad-dt",
                        level="DESTINATION_DAY_TRIP",
                        source_ref_id="dt-nikko",
                        category="LODGING",
                        unit_basis="PER_ROOM_PER_NIGHT",
                        unit_amount=Money(1_000_000, "VND"),
                        fx_snapshot=fx_vnd,
                        nights_applied=1,
                    ),
                ),
            )
        )
    assert dt_exc.value.code == "DAY_TRIP_LODGING_FORBIDDEN"


# ---------------------------------------------------------------------------
# AC-MN-05 & AC-MN-06: Three-View Budget, Anti-Double-Counting, Refunds & Privacy
# ---------------------------------------------------------------------------


def test_ec_01_1_shortcut_baseline_unset_then_set_once_immutable() -> None:
    fx_vnd = _fx_snap("VND", "VND", "1", snapshot_id="fx-vnd")
    state = create_budget_from_known_route_shortcut(
        trip_id="trip-shortcut",
        trip_currency="VND",
        owner_user_id="user-a",
    )

    # AC-01.18 & BR-07.13: baseline is UNSET (None, never 0), no fake variance percentage
    r0 = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert r0.baseline_status == "UNSET"
    assert r0.initial_target_budget_minor is None
    assert r0.initial_target_budget_decimal is None
    assert r0.variance_forecast_vs_baseline_minor is None
    assert r0.variance_actual_vs_baseline_minor is None
    assert r0.variance_actual_vs_baseline_bps is None
    assert r0.progress_alert_status == "UNAVAILABLE"

    # AC-01.19: first complete estimate confirmation sets immutable baseline to 30,000,000 VND
    est_30m = (
        BudgetEstimateItem(
            estimate_id="est-all",
            level="TRIP_LEVEL",
            source_ref_id="trip-shortcut",
            category="OTHER",
            amount=convert_money(Money(30_000_000, "VND"), fx_vnd),
        ),
    )
    state = confirm_initial_complete_estimate(
        state,
        estimates=est_30m,
        confirmed_at_utc="2026-12-03T02:00:00Z",
    )
    r1 = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert r1.baseline_status == "SET"
    assert r1.initial_target_budget_minor == 30_000_000
    assert r1.current_forecast_minor == 30_000_000
    assert r1.forecast_revision == 1

    # Second confirmation attempt must fail closed
    with pytest.raises(MoneyDomainError) as second_exc:
        confirm_initial_complete_estimate(
            state,
            estimates=est_30m,
            confirmed_at_utc="2026-12-03T02:05:00Z",
        )
    assert second_exc.value.code == "BASELINE_ALREADY_SET"

    # Later estimate change increments forecast_revision without altering baseline
    est_33m = (
        BudgetEstimateItem(
            estimate_id="est-all",
            level="TRIP_LEVEL",
            source_ref_id="trip-shortcut",
            category="OTHER",
            amount=convert_money(Money(33_000_000, "VND"), fx_vnd),
        ),
    )
    state = update_forecast_estimates(
        state,
        estimates=est_33m,
        updated_at_utc="2026-12-03T03:00:00Z",
        reason="ADDED_DAY_TRIP",
    )
    r2 = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert r2.initial_target_budget_minor == 30_000_000
    assert r2.current_forecast_minor == 33_000_000
    assert r2.forecast_revision == 2
    assert r2.variance_forecast_vs_baseline_minor == 3_000_000
    assert [h.forecast_total_minor for h in state.forecast_history] == [30_000_000, 33_000_000]


def test_ac_07_7_anti_double_counting_booking_cancellation_and_ec_07_2_alerts() -> None:
    fx_vnd = _fx_snap("VND", "VND", "1", snapshot_id="fx-vnd")
    state = create_budget_from_standard_finalize(
        trip_id="trip-ac077",
        trip_currency="VND",
        owner_user_id="user-a",
        finalized_at_utc="2026-12-03T01:00:00Z",
        estimates=(
            BudgetEstimateItem(
                estimate_id="est-transit",
                level="INTERNAL_TRANSIT",
                source_ref_id="tr-1",
                category="INTER_LEG_TRANSIT",
                amount=convert_money(Money(5_000_000, "VND"), fx_vnd),
            ),
            BudgetEstimateItem(
                estimate_id="est-included",
                level="INTERNAL_TRANSIT",
                source_ref_id="tr-2",
                category="INTER_LEG_TRANSIT",
                amount=convert_money(Money(2_000_000, "VND"), fx_vnd),
                included_in_main_ticket=True,
            ),
        ),
    )
    # Included-in-main-ticket transit never enters baseline or forecast
    assert state.initial_target_budget_minor == 5_000_000

    # Linking a confirmed booking to an included_in_main_ticket estimate fails closed
    with pytest.raises(MoneyDomainError) as inc_exc:
        upsert_booking_commitment(
            state,
            booking=BudgetBookingCommitment(
                booking_id="bk-bad",
                linked_estimate_id="est-included",
                amount=convert_money(Money(1_000_000, "VND"), fx_vnd),
                status="CONFIRMED",
            ),
            recorded_at_utc="2026-12-03T01:10:00Z",
        )
    assert inc_exc.value.code == "BOOKING_LINKED_TO_INCLUDED_TRANSIT"

    # AC-07.7: Confirm 4.5M booking replacing 5M estimate
    state = upsert_booking_commitment(
        state,
        booking=BudgetBookingCommitment(
            booking_id="bk-transit",
            linked_estimate_id="est-transit",
            amount=convert_money(Money(4_500_000, "VND"), fx_vnd),
            status="CONFIRMED",
        ),
        recorded_at_utc="2026-12-03T01:20:00Z",
    )
    # Record 3.599999M partial deposit -> 79.9999% (< 80% -> OK)
    state = record_expense(
        state,
        expense_id="exp-deposit",
        actor_user_id="user-a",
        scope="PERSONAL_PRIVATE",
        original_amount=Money(3_599_999, "VND"),
        fx_snapshot=fx_vnd,
        occurred_at_utc="2026-12-03T01:30:00Z",
        category="INTER_LEG_TRANSIT",
        linked_booking_id="bk-transit",
    )
    rep_ok = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert rep_ok.initial_target_budget_minor == 5_000_000
    assert rep_ok.current_forecast_minor == 4_500_000
    assert rep_ok.actual_net_minor == 3_599_999
    assert rep_ok.progress_alert_status == "OK"

    # +1 VND -> exact 80.00% (3,600,000 / 4,500,000) -> WARNING_80
    state = record_expense(
        state,
        expense_id="exp-1vnd",
        actor_user_id="user-a",
        scope="PERSONAL_PRIVATE",
        original_amount=Money(1, "VND"),
        fx_snapshot=fx_vnd,
        occurred_at_utc="2026-12-03T01:31:00Z",
        category="INTER_LEG_TRANSIT",
        linked_booking_id="bk-transit",
    )
    rep_warn = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert rep_warn.current_forecast_minor == 4_500_000
    assert rep_warn.actual_net_minor == 3_600_000
    assert rep_warn.progress_alert_status == "WARNING_80"
    assert rep_warn.progress_vs_forecast_bps == 8000

    # Remaining 900,000 VND -> total actual 4.5M == Forecast 4.5M -> EXCEEDED_100
    state = record_expense(
        state,
        expense_id="exp-balance",
        actor_user_id="user-a",
        scope="PERSONAL_PRIVATE",
        original_amount=Money(900_000, "VND"),
        fx_snapshot=fx_vnd,
        occurred_at_utc="2026-12-03T01:32:00Z",
        category="INTER_LEG_TRANSIT",
        linked_booking_id="bk-transit",
    )
    rep_full = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert rep_full.current_forecast_minor == 4_500_000
    assert rep_full.actual_net_minor == 4_500_000
    assert rep_full.progress_alert_status == "EXCEEDED_100"

    # EC-07.2: Exceeding 100% does NOT block recording additional ad-hoc expenses
    state = record_expense(
        state,
        expense_id="exp-baggage",
        actor_user_id="user-a",
        scope="PERSONAL_PRIVATE",
        original_amount=Money(500_000, "VND"),
        fx_snapshot=fx_vnd,
        occurred_at_utc="2026-12-03T01:35:00Z",
        category="OTHER",
    )
    rep_over = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert rep_over.current_forecast_minor == 4_500_000
    assert rep_over.actual_net_minor == 5_000_000
    assert rep_over.variance_actual_vs_baseline_minor == 0
    assert rep_over.progress_alert_status == "EXCEEDED_100"

    # Cancelling booking falls back to active estimate (5M) cleanly without double-counting
    state = upsert_booking_commitment(
        state,
        booking=BudgetBookingCommitment(
            booking_id="bk-transit",
            linked_estimate_id="est-transit",
            amount=convert_money(Money(4_500_000, "VND"), fx_vnd),
            status="CANCELLED",
        ),
        recorded_at_utc="2026-12-03T01:40:00Z",
    )
    rep_cancelled = evaluate_three_view_budget(state, viewer_user_id="user-a")
    assert rep_cancelled.current_forecast_minor == 5_000_000
    assert rep_cancelled.replaced_estimate_ids == ()

    # Multi-booking linked to one estimate: both replace estimate once; partial cancel keeps active
    state_multi = create_budget_from_standard_finalize(
        trip_id="trip-multi-bk",
        trip_currency="VND",
        owner_user_id="user-a",
        finalized_at_utc="2026-12-03T00:00:00Z",
        estimates=(
            BudgetEstimateItem(
                estimate_id="est-hotel",
                level="DESTINATION_MAIN_STOP",
                source_ref_id="leg-tyo",
                category="LODGING",
                amount=convert_money(Money(6_000_000, "VND"), fx_vnd),
            ),
        ),
    )
    state_multi = upsert_booking_commitment(
        state_multi,
        booking=BudgetBookingCommitment(
            booking_id="bk-room-1",
            linked_estimate_id="est-hotel",
            amount=convert_money(Money(2_800_000, "VND"), fx_vnd),
            status="CONFIRMED",
        ),
        recorded_at_utc="2026-12-03T01:00:00Z",
    )
    state_multi = upsert_booking_commitment(
        state_multi,
        booking=BudgetBookingCommitment(
            booking_id="bk-room-2",
            linked_estimate_id="est-hotel",
            amount=convert_money(Money(2_900_000, "VND"), fx_vnd),
            status="CONFIRMED",
        ),
        recorded_at_utc="2026-12-03T01:05:00Z",
    )
    rep_m1 = evaluate_three_view_budget(state_multi, viewer_user_id="user-a")
    assert rep_m1.current_forecast_minor == 5_700_000
    assert rep_m1.unbooked_estimates_minor == 0
    assert rep_m1.replaced_estimate_ids == ("est-hotel",)

    state_multi = upsert_booking_commitment(
        state_multi,
        booking=BudgetBookingCommitment(
            booking_id="bk-room-2",
            linked_estimate_id="est-hotel",
            amount=convert_money(Money(2_900_000, "VND"), fx_vnd),
            status="CANCELLED",
        ),
        recorded_at_utc="2026-12-03T01:10:00Z",
    )
    assert (
        evaluate_three_view_budget(state_multi, viewer_user_id="user-a").current_forecast_minor
        == 2_800_000
    )

    state_multi = upsert_booking_commitment(
        state_multi,
        booking=BudgetBookingCommitment(
            booking_id="bk-room-1",
            linked_estimate_id="est-hotel",
            amount=convert_money(Money(2_800_000, "VND"), fx_vnd),
            status="CANCELLED",
        ),
        recorded_at_utc="2026-12-03T01:15:00Z",
    )
    assert (
        evaluate_three_view_budget(state_multi, viewer_user_id="user-a").current_forecast_minor
        == 6_000_000
    )

    # Shortcut with standalone booking BEFORE baseline confirmation locks combined forecast once
    sc = create_budget_from_known_route_shortcut(
        trip_id="trip-sc-early-bk",
        trip_currency="VND",
        owner_user_id="user-a",
    )
    sc = upsert_booking_commitment(
        sc,
        booking=BudgetBookingCommitment(
            booking_id="bk-early-flight",
            linked_estimate_id=None,
            amount=convert_money(Money(15_000_000, "VND"), fx_vnd),
            status="CONFIRMED",
        ),
        recorded_at_utc="2026-12-03T01:00:00Z",
    )
    assert evaluate_three_view_budget(sc, viewer_user_id="user-a").baseline_status == "UNSET"
    assert (
        evaluate_three_view_budget(sc, viewer_user_id="user-a").current_forecast_minor == 15_000_000
    )
    sc = confirm_initial_complete_estimate(
        sc,
        estimates=(
            BudgetEstimateItem(
                estimate_id="est-stay",
                level="DESTINATION_MAIN_STOP",
                source_ref_id="leg-1",
                category="LODGING",
                amount=convert_money(Money(10_000_000, "VND"), fx_vnd),
            ),
        ),
        confirmed_at_utc="2026-12-03T02:00:00Z",
    )
    rep_sc = evaluate_three_view_budget(sc, viewer_user_id="user-a")
    assert rep_sc.baseline_status == "SET"
    assert rep_sc.initial_target_budget_minor == 25_000_000
    assert rep_sc.current_forecast_minor == 25_000_000
    assert rep_sc.forecast_revision == 2


def test_ac_07_8_fx_immutability_revaluation_refunds_edit_delete_and_privacy() -> None:
    fx_vnd = _fx_snap("VND", "VND", "1", snapshot_id="fx-vnd")
    fx_jpy_day1 = _fx_snap(
        "JPY",
        "VND",
        "165",
        snapshot_id="fx-jpy-d1",
        observed_at_utc="2026-12-03T01:00:00Z",
    )
    fx_jpy_day2 = _fx_snap(
        "JPY",
        "VND",
        "170",
        snapshot_id="fx-jpy-d2",
        observed_at_utc="2026-12-04T01:00:00Z",
    )

    state = create_budget_from_standard_finalize(
        trip_id="trip-solo-jp",
        trip_currency="VND",
        owner_user_id="user-a",
        finalized_at_utc="2026-12-03T00:00:00Z",
        estimates=(
            BudgetEstimateItem(
                estimate_id="est-food",
                level="DESTINATION_MAIN_STOP",
                source_ref_id="leg-tyo",
                category="FOOD",
                amount=convert_money(Money(10_000_000, "VND"), fx_vnd),
            ),
        ),
    )

    # AC-07.8: Record 10,000 JPY @ 165 VND/JPY => 1,650,000 VND locked forever
    state = record_expense(
        state,
        expense_id="exp-meal",
        actor_user_id="user-a",
        scope="PERSONAL_PRIVATE",
        original_amount=Money(10_000, "JPY"),
        fx_snapshot=fx_jpy_day1,
        occurred_at_utc="2026-12-03T12:00:00Z",
        category="FOOD",
        leg_id="leg-tyo",
        country_code="JP",
    )

    # Explicit read-only revalued view at 170 VND/JPY does NOT mutate historical actuals
    reval = revalue_actuals_at_rates(
        state,
        viewer_user_id="user-a",
        reference_snapshots_by_currency={"JPY": fx_jpy_day2},
    )
    assert reval.historical_actual_net_minor == 1_650_000
    assert reval.revalued_actual_net_minor == 1_700_000
    assert reval.fx_revaluation_delta_minor == 50_000
    # Ledger remains strictly 1,650,000 VND
    assert evaluate_three_view_budget(state, viewer_user_id="user-a").actual_net_minor == 1_650_000

    # AC-07.9: Unauthorized user B cannot read, edit, or delete A's Solo expenses
    with pytest.raises(MoneyDomainError) as priv_read:
        evaluate_three_view_budget(state, viewer_user_id="user-b")
    assert priv_read.value.code == "ACCESS_DENIED"
    with pytest.raises(MoneyDomainError) as priv_edit:
        edit_expense(
            state,
            expense_id="exp-meal",
            actor_user_id="user-b",
            edited_at_utc="2026-12-03T13:00:00Z",
            new_original_amount=Money(9_000, "JPY"),
        )
    assert priv_edit.value.code == "ACCESS_DENIED"

    # Full same-currency refund on day 2 at 170 VND/JPY preserves real -50,000 VND FX gain
    state_refunded = record_refund(
        state,
        refund_id="ref-meal-full",
        actor_user_id="user-a",
        linked_original_expense_id="exp-meal",
        original_refund_amount=Money(-10_000, "JPY"),
        fx_snapshot=fx_jpy_day2,
        occurred_at_utc="2026-12-04T12:00:00Z",
    )
    rep_ref = evaluate_three_view_budget(state_refunded, viewer_user_id="user-a")
    assert rep_ref.actual_gross_expense_minor == 1_650_000
    assert rep_ref.actual_total_refund_minor == -1_700_000
    assert rep_ref.actual_net_minor == -50_000
    assert rep_ref.actual_by_leg_minor == (("leg-tyo", -50_000),)
    assert rep_ref.actual_by_country_minor == (("JP", -50_000),)

    # Over-refund (same currency and mixed currency) rejected
    with pytest.raises(MoneyDomainError) as over_same:
        record_refund(
            state_refunded,
            refund_id="ref-extra",
            actor_user_id="user-a",
            linked_original_expense_id="exp-meal",
            original_refund_amount=Money(-1, "JPY"),
            fx_snapshot=fx_jpy_day2,
            occurred_at_utc="2026-12-04T12:05:00Z",
        )
    assert over_same.value.code == "REFUND_EXCEEDS_ORIGINAL_EXPENSE"

    # Mixed-currency partial refund guard (refund in VND first, then excessive JPY refund)
    state_partial_vnd = record_refund(
        state,
        refund_id="ref-vnd-part",
        actor_user_id="user-a",
        linked_original_expense_id="exp-meal",
        original_refund_amount=Money(-1_000_000, "VND"),
        fx_snapshot=fx_vnd,
        occurred_at_utc="2026-12-04T10:00:00Z",
    )
    with pytest.raises(MoneyDomainError) as over_mixed:
        record_refund(
            state_partial_vnd,
            refund_id="ref-jpy-too-much",
            actor_user_id="user-a",
            linked_original_expense_id="exp-meal",
            original_refund_amount=Money(-5_000, "JPY"),  # 850k + 1M = 1.85M > 1.65M
            fx_snapshot=fx_jpy_day2,
            occurred_at_utc="2026-12-04T10:05:00Z",
        )
    assert over_mixed.value.code == "REFUND_EXCEEDS_ORIGINAL_EXPENSE"

    # Editing parent expense below existing refund fails closed
    with pytest.raises(MoneyDomainError) as shrink_exc:
        edit_expense(
            state_refunded,
            expense_id="exp-meal",
            actor_user_id="user-a",
            edited_at_utc="2026-12-04T13:00:00Z",
            new_original_amount=Money(5_000, "JPY"),
        )
    assert shrink_exc.value.code == "REFUND_EXCEEDS_ORIGINAL_EXPENSE"

    # Soft-deleting parent with active refunds requires explicit cascade_delete_refunds=True
    with pytest.raises(MoneyDomainError) as del_exc:
        soft_delete_expense(
            state_refunded,
            expense_id="exp-meal",
            actor_user_id="user-a",
            deleted_at_utc="2026-12-04T14:00:00Z",
        )
    assert del_exc.value.code == "CANNOT_DELETE_EXPENSE_WITH_ACTIVE_REFUNDS"

    state_deleted = soft_delete_expense(
        state_refunded,
        expense_id="exp-meal",
        actor_user_id="user-a",
        deleted_at_utc="2026-12-04T14:00:00Z",
        cascade_delete_refunds=True,
    )
    rep_del = evaluate_three_view_budget(state_deleted, viewer_user_id="user-a")
    assert rep_del.actual_net_minor == 0
    assert rep_del.active_expense_count == 0
    assert rep_del.deleted_expense_count == 2
    assert state_deleted.expenses[0].audit_trail[-1].action == "SOFT_DELETED"

    # Non-solo privacy boundary (BR-07.2 / AC-07.5): B cannot see or infer A's private spend
    shared_state = create_budget_from_standard_finalize(
        trip_id="trip-group-preview",
        trip_currency="VND",
        owner_user_id="user-a",
        is_solo=False,
        finalized_at_utc="2026-12-03T00:00:00Z",
        estimates=(
            BudgetEstimateItem(
                estimate_id="est-g",
                level="TRIP_LEVEL",
                source_ref_id="trip-group-preview",
                category="OTHER",
                amount=convert_money(Money(10_000_000, "VND"), fx_vnd),
            ),
        ),
    )
    shared_state = record_expense(
        shared_state,
        expense_id="exp-shared",
        actor_user_id="user-a",
        scope="TRIP_SHARED",
        original_amount=Money(1_650_000, "VND"),
        fx_snapshot=fx_vnd,
        occurred_at_utc="2026-12-03T05:00:00Z",
        category="FOOD",
    )
    shared_state = record_expense(
        shared_state,
        expense_id="exp-a-private",
        actor_user_id="user-a",
        scope="PERSONAL_PRIVATE",
        original_amount=Money(2_000_000, "VND"),
        fx_snapshot=fx_vnd,
        occurred_at_utc="2026-12-03T06:00:00Z",
        category="OTHER",
    )
    rep_b = evaluate_three_view_budget(shared_state, viewer_user_id="user-b")
    rep_a = evaluate_three_view_budget(shared_state, viewer_user_id="user-a")
    assert rep_b.actual_net_minor == 1_650_000
    assert rep_a.actual_net_minor == 3_650_000


# ---------------------------------------------------------------------------
# AC-MN-07: Deterministic Split Conservation & 1,000 Property Tests
# ---------------------------------------------------------------------------


def test_deterministic_splits_exact_amounts_percentages_and_property_suite() -> None:
    # Exact amount validation (BR-07.7)
    res_exact = split_by_exact_amounts(
        Money.from_decimal_str("100.00", "USD"),
        {
            "u-a": Money.from_decimal_str("60.00", "USD"),
            "u-b": Money.from_decimal_str("40.00", "USD"),
        },
        payer_id="u-a",
    )
    assert sum(s.amount.amount_minor for s in res_exact.shares) == 10_000

    with pytest.raises(MoneyDomainError) as exact_err:
        split_by_exact_amounts(
            Money.from_decimal_str("100.00", "USD"),
            {
                "u-a": Money.from_decimal_str("60.00", "USD"),
                "u-b": Money.from_decimal_str("39.99", "USD"),
            },
            payer_id="u-a",
        )
    assert exact_err.value.code == "EXACT_SPLIT_SUM_MISMATCH"

    # AC-07.2: 60% + 30% != 100% rejected
    with pytest.raises(MoneyDomainError) as pct_err:
        split_by_percentages(
            Money.from_decimal_str("100.00", "USD"),
            {"u-a": "60", "u-b": "30"},
            payer_id="u-a",
        )
    assert pct_err.value.code == "PERCENTAGE_SUM_NOT_100"

    # BR-07.7 default: 1 cent at payer 20% / other 80% assigns the cent to the payer
    res_br077 = split_by_percentages(
        Money.from_decimal_str("0.01", "USD"),
        {"u-payer": "20", "u-other": "80"},
        payer_id="u-payer",
    )
    assert {s.participant_id: s.amount.to_decimal_str() for s in res_br077.shares} == {
        "u-payer": "0.01",
        "u-other": "0.00",
    }
    assert res_br077.remainder_recipient_ids == ("u-payer",)
    assert res_br077.total_remainder_minor == 1

    # 1,000 seeded randomized split property tests:
    # conservation, sign consistency, negation symmetry, BR-07.7 payer-absorbs-remainder
    rng = random.Random(2026120307)  # noqa: S311 - deterministic property-test seed
    currencies = ("VND", "USD", "KWD")
    for idx in range(1_000):
        ccy = currencies[idx % len(currencies)]
        n_part = rng.randint(1, 20)
        pids = [f"u-{i:02d}" for i in range(n_part)]
        payer = rng.choice([*pids, "u-external-payer"])
        weights = {pid: rng.randint(1, 50) for pid in pids}

        if idx % 5 == 0:
            total_minor = rng.randint(9_007_199_254_740_992, 9_007_199_254_999_999)
        else:
            total_minor = rng.randint(-1_000_000, 1_000_000)

        pos_money = Money(total_minor, ccy)
        neg_money = Money(-total_minor, ccy)
        res_pos = split_by_weights(pos_money, weights, payer_id=payer)
        res_neg = split_by_weights(neg_money, weights, payer_id=payer)

        # 1. Exact conservation: sum(shares) == total
        assert sum(s.amount.amount_minor for s in res_pos.shares) == total_minor
        assert sum(s.amount.amount_minor for s in res_neg.shares) == -total_minor

        # 2. Sign consistency & exact refund negation symmetry: split(-X) == -split(X)
        pos_map = {s.participant_id: s.amount.amount_minor for s in res_pos.shares}
        neg_map = {s.participant_id: s.amount.amount_minor for s in res_neg.shares}
        rem_map = {s.participant_id: s.received_remainder_minor for s in res_pos.shares}
        for pid in pids:
            assert pos_map[pid] + neg_map[pid] == 0
            if total_minor > 0:
                assert pos_map[pid] >= 0
            elif total_minor < 0:
                assert pos_map[pid] <= 0

        # 3. BR-07.7 remainder attribution & bounded error invariants
        total_w = sum(weights.values())
        payer_participates = weights.get(payer, 0) > 0
        if payer_participates:
            if res_pos.total_remainder_minor != 0:
                assert res_pos.remainder_recipient_ids == (payer,)
                assert rem_map[payer] == res_pos.total_remainder_minor
            for pid in pids:
                if pid != payer:
                    assert rem_map[pid] == 0
                    diff_scaled = abs(pos_map[pid] * total_w - total_minor * weights[pid])
                    assert diff_scaled < total_w
            assert abs(res_pos.total_remainder_minor) < n_part
        else:
            # External or 0-weight payer fallback: every eligible share within < 1 minor unit
            for pid in pids:
                diff_scaled = abs(pos_map[pid] * total_w - total_minor * weights[pid])
                assert diff_scaled < total_w


# ---------------------------------------------------------------------------
# AC-MN-05 / AC-MN-08: 500 Seeded Randomized Three-View Budget Sequences
# ---------------------------------------------------------------------------


def test_500_randomized_three_view_budget_sequences_preserve_all_invariants() -> None:
    rng = random.Random(2026120399)  # noqa: S311 - deterministic property-test seed
    fx_vnd = _fx_snap("VND", "VND", "1", snapshot_id="fx-vnd")
    fx_jpy = _fx_snap("JPY", "VND", "165", snapshot_id="fx-jpy")
    fx_usd = _fx_snap("USD", "VND", "25000", snapshot_id="fx-usd")

    for seq in range(500):
        use_shortcut = (seq % 2) == 0
        est_items = [
            BudgetEstimateItem(
                estimate_id=f"est-{i}",
                level="INTERNAL_TRANSIT" if i == 0 else "DESTINATION_MAIN_STOP",
                source_ref_id=f"ref-{i}",
                category="INTER_LEG_TRANSIT" if i == 0 else "LODGING",
                amount=convert_money(Money(rng.randint(100_000, 5_000_000), "VND"), fx_vnd),
                included_in_main_ticket=(i == 0 and (seq % 5 == 0)),
            )
            for i in range(rng.randint(2, 5))
        ]

        if use_shortcut:
            state: TripBudgetState = create_budget_from_known_route_shortcut(
                trip_id=f"trip-{seq}",
                trip_currency="VND",
                owner_user_id="owner",
            )
            locked_baseline: int | None = None
        else:
            state = create_budget_from_standard_finalize(
                trip_id=f"trip-{seq}",
                trip_currency="VND",
                owner_user_id="owner",
                estimates=est_items,
                finalized_at_utc="2026-12-03T00:00:00Z",
            )
            locked_baseline = state.initial_target_budget_minor
            assert locked_baseline is not None

        prev_rev = state.forecast_revision
        exp_counter = 0

        for step in range(12):
            ts = f"2026-12-03T00:{step + 1:02d}:00Z"
            action = rng.choice(
                [
                    "confirm_baseline",
                    "update_est",
                    "upsert_booking",
                    "record_expense",
                    "record_refund",
                    "delete_expense",
                ]
            )

            if action == "confirm_baseline":
                if state.baseline_status == "UNSET":
                    state = confirm_initial_complete_estimate(
                        state,
                        estimates=est_items,
                        confirmed_at_utc=ts,
                    )
                    locked_baseline = state.initial_target_budget_minor
                    assert locked_baseline is not None
                else:
                    with pytest.raises(MoneyDomainError) as exc:
                        confirm_initial_complete_estimate(
                            state,
                            estimates=est_items,
                            confirmed_at_utc=ts,
                        )
                    assert exc.value.code == "BASELINE_ALREADY_SET"

            elif action == "update_est" and state.estimates:
                idx = rng.randrange(len(state.estimates))
                updated = list(state.estimates)
                old_e = updated[idx]
                updated[idx] = BudgetEstimateItem(
                    estimate_id=old_e.estimate_id,
                    level=old_e.level,
                    source_ref_id=old_e.source_ref_id,
                    category=old_e.category,
                    amount=convert_money(Money(rng.randint(100_000, 6_000_000), "VND"), fx_vnd),
                    included_in_main_ticket=old_e.included_in_main_ticket,
                    is_active=old_e.is_active,
                )
                state = update_forecast_estimates(state, estimates=updated, updated_at_utc=ts)

            elif action == "upsert_booking":
                eligible_ests = [
                    e.estimate_id for e in state.estimates if not e.included_in_main_ticket
                ]
                linked_est = rng.choice([*eligible_ests, None]) if eligible_ests else None
                bk_id = f"bk-{rng.randint(0, 2)}"
                bk_status = rng.choice(["CONFIRMED", "CANCELLED"])
                bk_amt = convert_money(Money(rng.randint(100_000, 4_000_000), "VND"), fx_vnd)
                state = upsert_booking_commitment(
                    state,
                    booking=BudgetBookingCommitment(
                        booking_id=bk_id,
                        linked_estimate_id=linked_est,
                        amount=bk_amt,
                        status="CONFIRMED" if bk_status == "CONFIRMED" else "CANCELLED",
                    ),
                    recorded_at_utc=ts,
                )

            elif action == "record_expense":
                exp_counter += 1
                ccy_choice = rng.choice(["VND", "JPY", "USD"])
                if ccy_choice == "VND":
                    orig = Money(rng.randint(50_000, 2_000_000), "VND")
                    snap = fx_vnd
                elif ccy_choice == "JPY":
                    orig = Money(rng.randint(500, 20_000), "JPY")
                    snap = fx_jpy
                else:
                    orig = Money(rng.randint(500, 20_000), "USD")
                    snap = fx_usd
                linked_bk = (
                    rng.choice([b.booking_id for b in state.bookings])
                    if state.bookings and rng.random() < 0.5
                    else None
                )
                state = record_expense(
                    state,
                    expense_id=f"exp-{seq}-{exp_counter}",
                    actor_user_id="owner",
                    scope="PERSONAL_PRIVATE",
                    original_amount=orig,
                    fx_snapshot=snap,
                    occurred_at_utc=ts,
                    category="OTHER",
                    linked_booking_id=linked_bk,
                )

            elif action == "record_refund":
                active_exps = [
                    e
                    for e in state.expenses
                    if e.entry_kind == "EXPENSE" and e.deleted_at_utc is None
                ]
                if active_exps:
                    target = rng.choice(active_exps)
                    prior_abs = sum(
                        abs(r.original_amount.amount_minor)
                        for r in state.expenses
                        if r.entry_kind == "REFUND"
                        and r.deleted_at_utc is None
                        and r.linked_original_expense_id == target.expense_id
                    )
                    rem = target.original_amount.amount_minor - prior_abs
                    if rem > 0:
                        exp_counter += 1
                        ref_amt = Money(-rng.randint(1, rem), target.original_amount.currency)
                        state = record_refund(
                            state,
                            refund_id=f"ref-{seq}-{exp_counter}",
                            actor_user_id="owner",
                            linked_original_expense_id=target.expense_id,
                            original_refund_amount=ref_amt,
                            fx_snapshot=target.fx_snapshot,
                            occurred_at_utc=ts,
                        )

            elif action == "delete_expense":
                active_all = [e for e in state.expenses if e.deleted_at_utc is None]
                if active_all:
                    victim = rng.choice(active_all)
                    state = soft_delete_expense(
                        state,
                        expense_id=victim.expense_id,
                        actor_user_id="owner",
                        deleted_at_utc=ts,
                        cascade_delete_refunds=True,
                    )

            # Assert core MONEY-01 invariants after EVERY transition!
            rep = evaluate_three_view_budget(state, viewer_user_id="owner")

            # 1. Baseline immutability & UNSET never equals 0
            if locked_baseline is None:
                assert rep.baseline_status == "UNSET"
                assert rep.initial_target_budget_minor is None
                assert rep.variance_actual_vs_baseline_bps is None
            else:
                assert rep.baseline_status == "SET"
                assert rep.initial_target_budget_minor == locked_baseline

            # 2. Forecast revision is strictly monotonic non-decreasing
            assert rep.forecast_revision >= prev_rev
            prev_rev = rep.forecast_revision

            # 3. Anti-double-counting: Forecast NEVER depends on linked expenses/refunds
            expected_replaced = {
                b.linked_estimate_id
                for b in state.bookings
                if b.status == "CONFIRMED" and b.linked_estimate_id is not None
            }
            expected_forecast = sum(
                e.amount.converted.amount_minor
                for e in state.estimates
                if e.is_active
                and not e.included_in_main_ticket
                and e.estimate_id not in expected_replaced
            ) + sum(
                b.amount.converted.amount_minor for b in state.bookings if b.status == "CONFIRMED"
            )
            assert rep.current_forecast_minor == expected_forecast

            # 4. Actual strictly equals sum of active non-deleted expenses + refunds
            expected_actual = sum(
                e.trip_currency_amount_minor for e in state.expenses if e.deleted_at_utc is None
            )
            assert rep.actual_net_minor == expected_actual

            # 5. Exact integer alert classification
            if rep.current_forecast_minor <= 0:
                assert rep.progress_alert_status == "UNAVAILABLE"
            elif rep.actual_net_minor * 100 >= rep.current_forecast_minor * 100:
                assert rep.progress_alert_status == "EXCEEDED_100"
            elif rep.actual_net_minor * 100 >= rep.current_forecast_minor * 80:
                assert rep.progress_alert_status == "WARNING_80"
            else:
                assert rep.progress_alert_status == "OK"


# ---------------------------------------------------------------------------
# AC-MN-08: Shared Cross-Language Conformance Vectors (Python Side)
# ---------------------------------------------------------------------------


def test_python_matches_all_shared_money_conformance_vectors() -> None:
    doc: dict[str, Any] = json.loads(CONFORMANCE_PATH.read_text(encoding="utf-8"))
    assert doc["currency_registry_version"] == CURRENCY_REGISTRY_VERSION

    # 1. Parse & format vectors
    for vec in doc["parse_and_format_vectors"]:
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                Money.from_decimal_str(vec["raw"], vec["currency"])
            assert exc.value.code == vec["expected_error_code"], vec["name"]
        else:
            m = Money.from_decimal_str(vec["raw"], vec["currency"])
            assert str(m.amount_minor) == vec["expected_minor_str"], vec["name"]
            assert m.to_decimal_str() == vec["expected_canonical"], vec["name"]

    # 2. FX conversion vectors
    for vec in doc["fx_conversion_vectors"]:
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                money = Money.from_decimal_str(vec["amount"], vec["base_currency"])
                snap = _fx_snap(
                    vec["base_currency"],
                    vec["quote_currency"],
                    vec["rate"],
                    rounding_mode=cast(RoundingMode, vec["rounding_mode"]),
                )
                convert_money(money, snap)
            assert exc.value.code == vec["expected_error_code"], vec["name"]
        else:
            money = Money.from_decimal_str(vec["amount"], vec["base_currency"])
            snap = _fx_snap(
                vec["base_currency"],
                vec["quote_currency"],
                vec["rate"],
                rounding_mode=cast(RoundingMode, vec["rounding_mode"]),
            )
            conv = convert_money(money, snap)
            assert str(conv.converted.amount_minor) == vec["expected_minor_str"], vec["name"]
            assert conv.converted.to_decimal_str() == vec["expected_canonical"], vec["name"]
            assert conv.was_rounded is vec["expected_was_rounded"], vec["name"]

    # 3. Split vectors
    for vec in doc["split_vectors"]:
        total = Money.from_decimal_str(vec["total"], vec["currency"])
        mode = vec["mode"]
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                if mode == "PERCENTAGES":
                    split_by_percentages(total, vec["percentages"], payer_id=vec["payer_id"])
                elif mode == "EXACT":
                    exact_shares = {
                        pid: Money.from_decimal_str(entry["amount"], entry["currency"])
                        for pid, entry in vec["exact_shares"].items()
                    }
                    split_by_exact_amounts(total, exact_shares, payer_id=vec["payer_id"])
                else:
                    raise AssertionError(f"Unexpected error mode {mode}")
            assert exc.value.code == vec["expected_error_code"], vec["name"]
        else:
            if mode == "EQUAL":
                res = split_equal(total, vec["participants"], payer_id=vec["payer_id"])
            elif mode == "WEIGHTS":
                res = split_by_weights(total, vec["weights"], payer_id=vec["payer_id"])
            elif mode == "PERCENTAGES":
                res = split_by_percentages(total, vec["percentages"], payer_id=vec["payer_id"])
            elif mode == "EXACT":
                exact_shares = {
                    pid: Money.from_decimal_str(entry["amount"], entry["currency"])
                    for pid, entry in vec["exact_shares"].items()
                }
                res = split_by_exact_amounts(total, exact_shares, payer_id=vec["payer_id"])
            else:
                raise AssertionError(f"Unknown split mode {mode}")
            actual_shares = {s.participant_id: s.amount.to_decimal_str() for s in res.shares}
            actual_rem_map = {s.participant_id: str(s.received_remainder_minor) for s in res.shares}
            assert actual_shares == vec["expected_shares"], vec["name"]
            assert str(res.total_remainder_minor) == vec["expected_remainder_minor_str"], vec[
                "name"
            ]
            assert list(res.remainder_recipient_ids) == vec["expected_remainder_recipients"], vec[
                "name"
            ]
            assert actual_rem_map == vec["expected_remainder_by_participant"], vec["name"]

    # 4. Route rollup vectors
    for vec in doc["route_rollup_vectors"]:
        route_rounding = cast(RoundingMode, vec.get("rounding_mode", "ROUND_HALF_EVEN"))
        lines = tuple(
            RouteCostLineInput(
                line_id=ln["line_id"],
                level=cast(CostLevel, ln["level"]),
                source_ref_id=ln["source_ref_id"],
                category=cast(CostCategory, ln["category"]),
                unit_basis=cast(UnitBasis, ln["unit_basis"]),
                unit_amount=Money.from_decimal_str(ln["unit_amount"], ln["currency"]),
                fx_snapshot=_fx_snap(
                    ln["currency"],
                    vec["trip_currency"],
                    ln["rate"],
                    snapshot_id=f"fx-{ln['line_id']}",
                    rounding_mode=cast(RoundingMode, ln.get("rounding_mode", "ROUND_HALF_EVEN")),
                ),
                days_applied=ln.get("days_applied", 1),
                nights_applied=ln.get("nights_applied", 0),
                room_capacity=ln.get("room_capacity", 2),
                vehicle_capacity=ln.get("vehicle_capacity", 4),
                trips_count=ln.get("trips_count", 1),
                included_in_main_ticket=ln["included_in_main_ticket"],
                country_code=ln.get("country_code"),
            )
            for ln in vec["lines"]
        )
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                rollup_candidate_route_cost(
                    CandidateRouteCostInput(
                        route_id=vec["route_id"],
                        trip_currency=vec["trip_currency"],
                        travelers=vec["travelers"],
                        total_days=vec["total_days"],
                        lines=lines,
                        rounding_mode=route_rounding,
                    )
                )
            assert exc.value.code == vec["expected_error_code"], vec["name"]
            continue
        rollup = rollup_candidate_route_cost(
            CandidateRouteCostInput(
                route_id=vec["route_id"],
                trip_currency=vec["trip_currency"],
                travelers=vec["travelers"],
                total_days=vec["total_days"],
                lines=lines,
                rounding_mode=route_rounding,
            )
        )
        exp = vec["expected"]
        assert str(rollup.destination_total_minor) == exp["destination_total_minor_str"]
        assert str(rollup.internal_transit_total_minor) == exp["internal_transit_total_minor_str"]
        assert str(rollup.country_visa_total_minor) == exp["country_visa_total_minor_str"]
        assert str(rollup.trip_level_total_minor) == exp["trip_level_total_minor_str"]
        assert str(rollup.group_total_minor) == exp["group_total_minor_str"]
        assert str(rollup.per_person_minor) == exp["per_person_minor_str"]
        assert str(rollup.per_person_per_day_minor) == exp["per_person_per_day_minor_str"]
        assert (
            list(rollup.included_in_main_ticket_line_ids) == exp["included_in_main_ticket_line_ids"]
        )

    # 5. Three-view budget vectors
    for vec in doc["three_view_budget_vectors"]:
        ccy = vec["trip_currency"]
        id_snap = _fx_snap(ccy, ccy, "1", snapshot_id=f"fx-id-{ccy}")
        estimates = tuple(
            BudgetEstimateItem(
                estimate_id=e["estimate_id"],
                level="TRIP_LEVEL",
                source_ref_id="trip",
                category="OTHER",
                amount=convert_money(Money(int(e["amount_minor_str"]), ccy), id_snap),
                included_in_main_ticket=e["included_in_main_ticket"],
                is_active=e["is_active"],
            )
            for e in vec["estimates"]
        )
        bookings = tuple(
            BudgetBookingCommitment(
                booking_id=b["booking_id"],
                linked_estimate_id=b["linked_estimate_id"],
                amount=convert_money(Money(int(b["amount_minor_str"]), ccy), id_snap),
                status=b["status"],
            )
            for b in vec["bookings"]
        )
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                if vec["baseline_status"] == "UNSET":
                    bad_state = create_budget_from_known_route_shortcut(
                        trip_id=vec["name"],
                        trip_currency=ccy,
                        owner_user_id="owner",
                    )
                else:
                    bad_state = create_budget_from_standard_finalize(
                        trip_id=vec["name"],
                        trip_currency=ccy,
                        owner_user_id="owner",
                        estimates=estimates,
                        finalized_at_utc="2026-12-03T00:00:00Z",
                    )
                for bk in bookings:
                    bad_state = upsert_booking_commitment(
                        bad_state,
                        booking=bk,
                        recorded_at_utc="2026-12-03T01:00:00Z",
                    )
                evaluate_three_view_budget(bad_state, viewer_user_id="owner")
            assert exc.value.code == vec["expected_error_code"], vec["name"]
            continue
        if vec["baseline_status"] == "UNSET":
            state = create_budget_from_known_route_shortcut(
                trip_id=vec["name"],
                trip_currency=ccy,
                owner_user_id="owner",
            )
        else:
            state = create_budget_from_standard_finalize(
                trip_id=vec["name"],
                trip_currency=ccy,
                owner_user_id="owner",
                estimates=estimates,
                finalized_at_utc="2026-12-03T00:00:00Z",
            )
            assert str(state.initial_target_budget_minor) == vec["initial_target_budget_minor_str"]
        for bk in bookings:
            state = upsert_booking_commitment(
                state,
                booking=bk,
                recorded_at_utc="2026-12-03T01:00:00Z",
            )
        for ex in vec["expenses"]:
            amt = Money(int(ex["trip_amount_minor_str"]), ccy)
            state = record_expense(
                state,
                expense_id=ex["expense_id"],
                actor_user_id="owner",
                scope="PERSONAL_PRIVATE",
                original_amount=amt,
                fx_snapshot=id_snap,
                occurred_at_utc="2026-12-03T02:00:00Z",
                category="OTHER",
                linked_booking_id=ex["linked_booking_id"],
            )
            if ex["deleted"]:
                state = soft_delete_expense(
                    state,
                    expense_id=ex["expense_id"],
                    actor_user_id="owner",
                    deleted_at_utc="2026-12-03T02:05:00Z",
                )

        rep = evaluate_three_view_budget(state, viewer_user_id="owner")
        exp = vec["expected"]
        assert rep.baseline_status == exp["baseline_status"], vec["name"]
        assert rep.initial_target_budget_decimal == exp["initial_target_budget_decimal"]
        assert rep.current_forecast_decimal == exp["current_forecast_decimal"]
        assert rep.actual_net_decimal == exp["actual_net_decimal"]
        assert (
            None
            if rep.variance_forecast_vs_baseline_minor is None
            else str(rep.variance_forecast_vs_baseline_minor)
        ) == exp["variance_forecast_vs_baseline_minor_str"]
        assert (
            None
            if rep.variance_actual_vs_baseline_minor is None
            else str(rep.variance_actual_vs_baseline_minor)
        ) == exp["variance_actual_vs_baseline_minor_str"]
        assert rep.variance_actual_vs_baseline_bps == exp["variance_actual_vs_baseline_bps"]
        assert rep.progress_vs_forecast_bps == exp["progress_vs_forecast_bps"]
        assert rep.progress_alert_status == exp["progress_alert_status"]
