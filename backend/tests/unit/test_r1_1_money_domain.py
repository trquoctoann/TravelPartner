"""Production unit, property, Decimal oracle, and conformance tests for R1.1-B1 Finance domain."""

from __future__ import annotations

import json
import random
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest

from travel_partner.modules.accounts.domain.validators import SUPPORTED_CURRENCIES_V1
from travel_partner.modules.finance.domain import (
    CURRENCY_REGISTRY_V1,
    CURRENCY_REGISTRY_VERSION,
    MONEY_RULE_SET_VERSION,
    BookingStatus,
    BudgetBookingCommitment,
    BudgetEstimateItem,
    CandidateRouteCostInput,
    FxRateSnapshot,
    Money,
    MoneyDomainError,
    RoundingMode,
    RouteCostLineInput,
    TripBudgetState,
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
    update_forecast_estimates,
    upsert_booking_commitment,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFORMANCE_PATH = REPO_ROOT / "contracts" / "conformance" / "money-conformance-v1.json"
OBS_UTC = "2026-12-07T12:00:00Z"


def _load_conformance() -> dict[str, Any]:
    return json.loads(CONFORMANCE_PATH.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _run_three_view_budget_vector(vec: dict[str, Any]) -> Any:
    trip_currency: str = vec["trip_currency"]
    identity_fx = FxRateSnapshot.identity(trip_currency, observed_at_utc=OBS_UTC)

    estimates = tuple(
        BudgetEstimateItem(
            estimate_id=est["estimate_id"],
            level="INTERNAL_TRANSIT" if est["included_in_main_ticket"] else "TRIP_LEVEL",
            source_ref_id=est["estimate_id"],
            category="INTER_LEG_TRANSIT" if est["included_in_main_ticket"] else "OTHER",
            amount=convert_money(Money(int(est["amount_minor_str"]), trip_currency), identity_fx),
            included_in_main_ticket=est["included_in_main_ticket"],
            is_active=est["is_active"],
        )
        for est in vec["estimates"]
    )
    baseline_minor = (
        int(vec["initial_target_budget_minor_str"])
        if vec["initial_target_budget_minor_str"] is not None
        else None
    )
    state = TripBudgetState(
        trip_id=f"trip-{vec['name']}",
        trip_currency=trip_currency,
        owner_user_id="u-owner",
        is_solo=True,
        baseline_status=vec["baseline_status"],
        initial_target_budget_minor=baseline_minor,
        baseline_set_at_utc=OBS_UTC if vec["baseline_status"] == "SET" else None,
        baseline_source_revision=1 if vec["baseline_status"] == "SET" else None,
        forecast_revision=1 if vec["baseline_status"] == "SET" else 0,
        forecast_history=(),
        estimates=estimates,
        bookings=(),
        expenses=(),
    )

    for bk in vec["bookings"]:
        state = upsert_booking_commitment(
            state,
            booking=BudgetBookingCommitment(
                booking_id=bk["booking_id"],
                amount=convert_money(
                    Money(int(bk["amount_minor_str"]), trip_currency),
                    identity_fx,
                ),
                status=bk["status"],
                linked_estimate_id=bk["linked_estimate_id"],
            ),
            recorded_at_utc=OBS_UTC,
        )

    for exp in vec["expenses"]:
        orig_ccy = exp.get("original_currency", trip_currency)
        orig_minor = int(exp.get("original_amount_minor_str", exp["trip_amount_minor_str"]))
        fx_snap = (
            identity_fx
            if orig_ccy == trip_currency
            else FxRateSnapshot(
                snapshot_id=f"fx-{exp['expense_id']}",
                base_currency=orig_ccy,
                quote_currency=trip_currency,
                rate=exp["fx_rate"],
                source_type="PROVIDER_REFERENCE",
                source_ref="conformance",
                observed_at_utc=OBS_UTC,
            )
        )
        if exp["entry_kind"] == "EXPENSE":
            state = record_expense(
                state,
                expense_id=exp["expense_id"],
                actor_user_id="u-owner",
                scope="TRIP_SHARED",
                original_amount=Money(orig_minor, orig_ccy),
                fx_snapshot=fx_snap,
                occurred_at_utc=OBS_UTC,
                category="OTHER",
                linked_booking_id=exp["linked_booking_id"],
            )
        else:
            state = record_refund(
                state,
                refund_id=exp["expense_id"],
                actor_user_id="u-owner",
                linked_original_expense_id=exp["linked_original_expense_id"],
                original_refund_amount=Money(orig_minor, orig_ccy),
                fx_snapshot=fx_snap,
                occurred_at_utc=OBS_UTC,
            )
        if exp["deleted"]:
            state = soft_delete_expense(
                state,
                expense_id=exp["expense_id"],
                actor_user_id="u-owner",
                deleted_at_utc=OBS_UTC,
                cascade_delete_refunds=True,
            )

    return evaluate_three_view_budget(state, viewer_user_id="u-owner")


def test_currency_registry_matches_accounts_supported_currencies_v1() -> None:
    assert CURRENCY_REGISTRY_VERSION == "iso4217-subset/v1"
    assert MONEY_RULE_SET_VERSION == "money-01/v1"
    assert frozenset(CURRENCY_REGISTRY_V1.keys()) == SUPPORTED_CURRENCIES_V1


def test_money_conformance_fixture_full_parity() -> None:
    doc = _load_conformance()
    assert doc["currency_registry_version"] == CURRENCY_REGISTRY_VERSION

    for vec in doc["parse_and_format_vectors"]:
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                Money.from_decimal_str(vec["raw"], vec["currency"])
            assert exc.value.code == vec["expected_error_code"]
        else:
            m = Money.from_decimal_str(vec["raw"], vec["currency"])
            assert str(m.amount_minor) == vec["expected_minor_str"]
            assert m.to_decimal_str() == vec["expected_canonical"]

    for vec in doc["fx_conversion_vectors"]:
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                m = Money.from_decimal_str(vec["amount"], vec["base_currency"])
                snap = FxRateSnapshot(
                    snapshot_id=f"fx-{vec['name']}",
                    base_currency=vec["base_currency"],
                    quote_currency=vec["quote_currency"],
                    rate=vec["rate"],
                    source_type="PROVIDER_REFERENCE",
                    source_ref="conformance",
                    observed_at_utc=OBS_UTC,
                    rounding_mode=vec["rounding_mode"],
                )
                convert_money(m, snap)
            assert exc.value.code == vec["expected_error_code"]
        else:
            m = Money.from_decimal_str(vec["amount"], vec["base_currency"])
            snap = FxRateSnapshot(
                snapshot_id=f"fx-{vec['name']}",
                base_currency=vec["base_currency"],
                quote_currency=vec["quote_currency"],
                rate=vec["rate"],
                source_type="PROVIDER_REFERENCE",
                source_ref="conformance",
                observed_at_utc=OBS_UTC,
                rounding_mode=vec["rounding_mode"],
            )
            conv = convert_money(m, snap)
            assert str(conv.converted.amount_minor) == vec["expected_minor_str"]
            assert conv.converted.to_decimal_str() == vec["expected_canonical"]
            assert conv.was_rounded is vec["expected_was_rounded"]

    for vec in doc["split_vectors"]:
        total = Money.from_decimal_str(vec["total"], vec["currency"])
        mode = vec["mode"]
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                if mode == "PERCENTAGES":
                    split_by_percentages(total, vec["percentages"], payer_id=vec["payer_id"])
                elif mode == "EXACT":
                    exact = {
                        pid: Money.from_decimal_str(entry["amount"], entry["currency"])
                        for pid, entry in vec["exact_shares"].items()
                    }
                    split_by_exact_amounts(total, exact, payer_id=vec["payer_id"])
            assert exc.value.code == vec["expected_error_code"]
        else:
            if mode == "EQUAL":
                split_res = split_equal(total, vec["participants"], payer_id=vec["payer_id"])
            elif mode == "WEIGHTS":
                split_res = split_by_weights(total, vec["weights"], payer_id=vec["payer_id"])
            elif mode == "PERCENTAGES":
                split_res = split_by_percentages(
                    total, vec["percentages"], payer_id=vec["payer_id"]
                )
            else:
                exact = {
                    pid: Money.from_decimal_str(entry["amount"], entry["currency"])
                    for pid, entry in vec["exact_shares"].items()
                }
                split_res = split_by_exact_amounts(total, exact, payer_id=vec["payer_id"])

            assert sum(s.amount.amount_minor for s in split_res.shares) == total.amount_minor
            assert {s.participant_id: s.amount.to_decimal_str() for s in split_res.shares} == vec[
                "expected_shares"
            ]
            assert str(split_res.total_remainder_minor) == vec["expected_remainder_minor_str"]
            assert list(split_res.remainder_recipient_ids) == vec["expected_remainder_recipients"]

    for vec in doc["route_rollup_vectors"]:
        lines = tuple(
            RouteCostLineInput(
                line_id=line["line_id"],
                level=line["level"],
                source_ref_id=line["source_ref_id"],
                category=line["category"],
                unit_basis=line["unit_basis"],
                unit_amount=Money.from_decimal_str(line["unit_amount"], line["currency"]),
                fx_snapshot=FxRateSnapshot(
                    snapshot_id=f"fx-{line['line_id']}",
                    base_currency=line["currency"],
                    quote_currency=vec["trip_currency"],
                    rate=line["rate"],
                    source_type="PROVIDER_REFERENCE",
                    source_ref="conformance",
                    observed_at_utc=OBS_UTC,
                    rounding_mode=line.get("rounding_mode", "ROUND_HALF_EVEN"),
                ),
                days_applied=line.get("days_applied", 1),
                nights_applied=line.get("nights_applied", 0),
                room_capacity=line.get("room_capacity", 2),
                vehicle_capacity=line.get("vehicle_capacity", 4),
                trips_count=line.get("trips_count", 1),
                included_in_main_ticket=line.get("included_in_main_ticket", False),
                country_code=line.get("country_code"),
                is_reentry_surcharge=line.get("is_reentry_surcharge", False),
            )
            for line in vec["lines"]
        )
        route_in = CandidateRouteCostInput(
            route_id=vec["route_id"],
            trip_currency=vec["trip_currency"],
            travelers=vec["travelers"],
            total_days=vec["total_days"],
            lines=lines,
            rounding_mode=vec.get("rounding_mode", "ROUND_HALF_EVEN"),
        )
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                rollup_candidate_route_cost(route_in)
            assert exc.value.code == vec["expected_error_code"]
        else:
            rollup_res = rollup_candidate_route_cost(route_in)
            exp = vec["expected"]
            assert str(rollup_res.destination_total_minor) == exp["destination_total_minor_str"]
            assert (
                str(rollup_res.internal_transit_total_minor)
                == exp["internal_transit_total_minor_str"]
            )
            assert str(rollup_res.country_visa_total_minor) == exp["country_visa_total_minor_str"]
            assert str(rollup_res.trip_level_total_minor) == exp["trip_level_total_minor_str"]
            assert str(rollup_res.group_total_minor) == exp["group_total_minor_str"]
            assert str(rollup_res.per_person_minor) == exp["per_person_minor_str"]
            assert str(rollup_res.per_person_per_day_minor) == exp["per_person_per_day_minor_str"]
            assert (
                list(rollup_res.included_in_main_ticket_line_ids)
                == exp["included_in_main_ticket_line_ids"]
            )

    # Consume ALL shared three_view_budget_vectors (including valid zero-rounded FX conversions).
    for vec in doc["three_view_budget_vectors"]:
        if "expected_error_code" in vec:
            with pytest.raises(MoneyDomainError) as exc:
                _run_three_view_budget_vector(vec)
            assert exc.value.code == vec["expected_error_code"]
        else:
            budget_rep = _run_three_view_budget_vector(vec)
            exp = vec["expected"]
            assert budget_rep.baseline_status == exp["baseline_status"]
            assert budget_rep.initial_target_budget_decimal == exp["initial_target_budget_decimal"]
            assert budget_rep.current_forecast_decimal == exp["current_forecast_decimal"]
            assert budget_rep.actual_net_decimal == exp["actual_net_decimal"]
            assert (
                str(budget_rep.variance_forecast_vs_baseline_minor)
                if budget_rep.variance_forecast_vs_baseline_minor is not None
                else None
            ) == exp["variance_forecast_vs_baseline_minor_str"]
            assert (
                str(budget_rep.variance_actual_vs_baseline_minor)
                if budget_rep.variance_actual_vs_baseline_minor is not None
                else None
            ) == exp["variance_actual_vs_baseline_minor_str"]
            assert (
                budget_rep.variance_actual_vs_baseline_bps == exp["variance_actual_vs_baseline_bps"]
            )
            assert budget_rep.progress_vs_forecast_bps == exp["progress_vs_forecast_bps"]
            assert budget_rep.progress_alert_status == exp["progress_alert_status"]


def test_1000_case_decimal_fx_rounding_oracle() -> None:
    rng = random.Random(20261207)  # noqa: S311
    currencies = list(CURRENCY_REGISTRY_V1.keys())
    mode_map: dict[RoundingMode, str] = {
        "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
        "ROUND_HALF_UP": ROUND_HALF_UP,
        "ROUND_DOWN": ROUND_DOWN,
    }
    modes: list[RoundingMode] = ["ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN"]

    for idx in range(1000):
        base = rng.choice(currencies)
        quote = rng.choice(currencies)
        mode = rng.choice(modes)
        base_scale = CURRENCY_REGISTRY_V1[base].minor_unit_scale
        quote_scale = CURRENCY_REGISTRY_V1[quote].minor_unit_scale

        minor = rng.randint(-10_000_000, 10_000_000)
        if base == quote:
            rate_str = "1"
        else:
            int_part = rng.randint(0, 50_000)
            frac_digits = rng.randint(1, 8)
            frac_part = "".join(str(rng.randint(0, 9)) for _ in range(frac_digits))
            if int_part == 0 and set(frac_part) == {"0"}:
                frac_part = "000001"
            rate_str = f"{int_part}.{frac_part}"

        m = Money(amount_minor=minor, currency=base)
        snap = FxRateSnapshot(
            snapshot_id=f"fx-oracle-{idx}",
            base_currency=base,
            quote_currency=quote,
            rate=rate_str,
            source_type="PROVIDER_REFERENCE",
            source_ref="oracle",
            observed_at_utc=OBS_UTC,
            rounding_mode=mode,
        )
        actual = convert_money(m, snap).converted

        dec_amount = Decimal(minor) / (Decimal(10) ** base_scale)
        dec_rate = Decimal(rate_str)
        quant = Decimal(1) / (Decimal(10) ** quote_scale)
        expected_dec = (dec_amount * dec_rate).quantize(quant, rounding=mode_map[mode])
        expected_minor = int(expected_dec * (Decimal(10) ** quote_scale))
        assert actual.amount_minor == expected_minor


def test_anchor_comparison_three_view_budget_and_500_step_property_invariants() -> None:
    fx_jpy_usd = FxRateSnapshot(
        snapshot_id="fx-jpy-usd",
        base_currency="JPY",
        quote_currency="USD",
        rate="0.0067",
        source_type="PROVIDER_REFERENCE",
        source_ref="ecb",
        observed_at_utc=OBS_UTC,
    )
    fx_usd = FxRateSnapshot.identity("USD", observed_at_utc=OBS_UTC)

    anchor = CandidateRouteCostInput(
        route_id="r-anchor",
        trip_currency="USD",
        travelers=2,
        total_days=5,
        lines=(
            RouteCostLineInput(
                "l1",
                "DESTINATION_MAIN_STOP",
                "s1",
                "LODGING",
                "PER_ROOM_PER_NIGHT",
                Money.from_decimal_str("150.00", "USD"),
                fx_usd,
                nights_applied=4,
            ),
            RouteCostLineInput(
                "l2",
                "INTERNAL_TRANSIT",
                "t1",
                "INTER_LEG_TRANSIT",
                "PER_PERSON",
                Money.from_decimal_str("14000", "JPY"),
                fx_jpy_usd,
            ),
        ),
    )
    alt = CandidateRouteCostInput(
        route_id="r-alt",
        trip_currency="USD",
        travelers=2,
        total_days=5,
        lines=(
            RouteCostLineInput(
                "l3",
                "DESTINATION_MAIN_STOP",
                "s1",
                "LODGING",
                "PER_ROOM_PER_NIGHT",
                Money.from_decimal_str("120.00", "USD"),
                fx_usd,
                nights_applied=4,
            ),
        ),
    )
    comp = compare_candidate_routes(anchor, [alt])
    assert comp[0].is_anchor is True
    assert comp[0].delta_vs_anchor_group_minor == 0
    assert comp[1].delta_vs_anchor_group_minor < 0

    known = create_budget_from_known_route_shortcut(
        trip_id="trip-1", trip_currency="USD", owner_user_id="u-owner"
    )
    rep_unset = evaluate_three_view_budget(known, viewer_user_id="u-owner")
    assert rep_unset.baseline_status == "UNSET"
    assert rep_unset.initial_target_budget_minor is None
    assert rep_unset.variance_actual_vs_baseline_bps is None

    est1 = BudgetEstimateItem(
        estimate_id="e-hotel",
        level="DESTINATION_MAIN_STOP",
        source_ref_id="leg-1",
        category="LODGING",
        amount=convert_money(Money.from_decimal_str("500.00", "USD"), fx_usd),
    )
    est2 = BudgetEstimateItem(
        estimate_id="e-flight",
        level="TRIP_LEVEL",
        source_ref_id="trip-1",
        category="MAIN_TICKET",
        amount=convert_money(Money.from_decimal_str("400.00", "USD"), fx_usd),
    )
    state = confirm_initial_complete_estimate(
        known, estimates=(est1, est2), confirmed_at_utc=OBS_UTC
    )
    assert state.baseline_status == "SET"
    assert state.initial_target_budget_minor == 90000
    with pytest.raises(MoneyDomainError) as again:
        confirm_initial_complete_estimate(state, estimates=(est1,), confirmed_at_utc=OBS_UTC)
    assert again.value.code == "BASELINE_ALREADY_SET"

    std = create_budget_from_standard_finalize(
        trip_id="trip-std",
        trip_currency="USD",
        owner_user_id="u-owner",
        estimates=(est1, est2),
        finalized_at_utc=OBS_UTC,
    )
    assert std.initial_target_budget_minor == 90000

    state = upsert_booking_commitment(
        state,
        booking=BudgetBookingCommitment(
            booking_id="bk-hotel",
            amount=convert_money(Money.from_decimal_str("550.00", "USD"), fx_usd),
            status="CONFIRMED",
            linked_estimate_id="e-hotel",
        ),
        recorded_at_utc=OBS_UTC,
    )
    rep = evaluate_three_view_budget(state, viewer_user_id="u-owner")
    assert rep.current_forecast_minor == 95000
    assert rep.replaced_estimate_ids == ("e-hotel",)
    assert rep.initial_target_budget_minor == 90000

    state = record_expense(
        state,
        expense_id="exp-1",
        actor_user_id="u-owner",
        scope="TRIP_SHARED",
        original_amount=Money.from_decimal_str("10000", "JPY"),
        fx_snapshot=fx_jpy_usd,
        occurred_at_utc=OBS_UTC,
        category="FOOD",
    )
    reval = revalue_actuals_at_rates(
        state,
        viewer_user_id="u-owner",
        reference_snapshots_by_currency={
            "JPY": FxRateSnapshot(
                snapshot_id="fx-jpy-usd-new",
                base_currency="JPY",
                quote_currency="USD",
                rate="0.0070",
                source_type="PROVIDER_REFERENCE",
                source_ref="ecb-new",
                observed_at_utc=OBS_UTC,
            )
        },
    )
    assert reval.historical_actual_net_minor == 6700
    assert reval.revalued_actual_net_minor == 7000
    assert reval.fx_revaluation_delta_minor == 300

    # 500-step seeded property test on budget mutations preserving immutable baseline & audit trails
    rng = random.Random(20261207)  # noqa: S311
    booking_statuses: tuple[BookingStatus, ...] = ("CONFIRMED", "CANCELLED")
    exp_seq = 10
    active_exp_ids: list[str] = ["exp-1"]
    for _ in range(500):
        op = rng.choice(["forecast", "booking", "expense", "refund", "edit", "delete"])
        prev_rev = state.forecast_revision
        prev_base = state.initial_target_budget_minor
        if op == "forecast":
            amt = Money(rng.randint(10000, 100000), "USD")
            new_e2 = BudgetEstimateItem(
                "e-flight", "TRIP_LEVEL", "trip-1", "MAIN_TICKET", convert_money(amt, fx_usd)
            )
            state = update_forecast_estimates(
                state, estimates=(est1, new_e2), updated_at_utc=OBS_UTC
            )
            assert state.forecast_revision == prev_rev + 1
        elif op == "booking":
            amt = Money(rng.randint(20000, 80000), "USD")
            bk_status: BookingStatus = rng.choice(booking_statuses)
            state = upsert_booking_commitment(
                state,
                booking=BudgetBookingCommitment(
                    "bk-hotel",
                    convert_money(amt, fx_usd),
                    status=bk_status,
                    linked_estimate_id="e-hotel",
                ),
                recorded_at_utc=OBS_UTC,
            )
            assert state.forecast_revision == prev_rev + 1
        elif op == "expense":
            eid = f"exp-{exp_seq}"
            exp_seq += 1
            state = record_expense(
                state,
                expense_id=eid,
                actor_user_id="u-owner",
                scope="TRIP_SHARED",
                original_amount=Money(rng.randint(500, 20000), "USD"),
                fx_snapshot=fx_usd,
                occurred_at_utc=OBS_UTC,
                category="FOOD",
            )
            active_exp_ids.append(eid)
        elif op == "refund" and active_exp_ids:
            target_id = rng.choice(active_exp_ids)
            rid = f"ref-{exp_seq}"
            exp_seq += 1
            try:
                state = record_refund(
                    state,
                    refund_id=rid,
                    actor_user_id="u-owner",
                    linked_original_expense_id=target_id,
                    original_refund_amount=Money(-100, "USD"),
                    fx_snapshot=fx_usd,
                    occurred_at_utc=OBS_UTC,
                )
            except MoneyDomainError as exc:
                assert exc.code in {
                    "REFUND_EXCEEDS_ORIGINAL_EXPENSE",
                    "REFUND_TARGET_NOT_FOUND",
                }
        elif op == "edit" and active_exp_ids:
            target_id = rng.choice(active_exp_ids)
            try:
                state = edit_expense(
                    state,
                    expense_id=target_id,
                    actor_user_id="u-owner",
                    edited_at_utc=OBS_UTC,
                    new_original_amount=Money(rng.randint(500, 25000), "USD"),
                    new_fx_snapshot=fx_usd,
                )
            except MoneyDomainError as exc:
                assert exc.code in {"REFUND_EXCEEDS_ORIGINAL_EXPENSE", "EXPENSE_ALREADY_DELETED"}
        elif op == "delete" and len(active_exp_ids) > 2:
            target_id = active_exp_ids.pop()
            state = soft_delete_expense(
                state,
                expense_id=target_id,
                actor_user_id="u-owner",
                deleted_at_utc=OBS_UTC,
                cascade_delete_refunds=True,
            )

        assert state.initial_target_budget_minor == prev_base
        cur_rep = evaluate_three_view_budget(state, viewer_user_id="u-owner")
        assert cur_rep.current_forecast_minor == (
            cur_rep.unbooked_estimates_minor + cur_rep.confirmed_bookings_minor
        )
        assert cur_rep.actual_net_minor == (
            cur_rep.actual_gross_expense_minor + cur_rep.actual_total_refund_minor
        )
