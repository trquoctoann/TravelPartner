from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from travel_partner.modules.finance.application.service import TripBudgetReadResult


class InitialTargetBaselineResponse(BaseModel):
    status: Literal["UNSET", "SET"]
    amount_minor: str | None = None
    amount: str | None = None
    set_at_utc: datetime | None = None
    source_revision: int | None = None


class CurrentForecastResponse(BaseModel):
    forecast_revision: int
    total_minor: str
    total_amount: str
    unbooked_estimates_minor: str
    confirmed_bookings_minor: str
    included_in_main_ticket_estimate_ids: list[str]
    variance_vs_baseline_minor: str | None = None
    progress_vs_forecast_bps: int | None = None
    alert_status: Literal["UNAVAILABLE", "OK", "WARNING_80", "EXCEEDED_100"]
    estimates: list[dict[str, Any]]
    revision_history: list[dict[str, Any]]


class ActualSpendingResponse(BaseModel):
    total_minor: str
    total_amount: str
    gross_expense_minor: str
    total_refund_minor: str
    active_expense_count: int
    variance_vs_baseline_minor: str | None = None
    variance_vs_baseline_bps: int | None = None


class TripBudgetResponse(BaseModel):
    """Three-View Trip Budget report preserving strict Baseline / Forecast / Actual separation."""

    id: UUID
    trip_id: UUID
    scope_id: str
    trip_currency: str
    currency_registry_version: str
    version: int
    initial_target_baseline: InitialTargetBaselineResponse
    current_forecast: CurrentForecastResponse
    actual_spending: ActualSpendingResponse
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_result(cls, result: TripBudgetReadResult) -> TripBudgetResponse:
        budget = result.budget
        r = result.report
        dto = budget.to_sync_dto()
        return cls(
            id=budget.id,
            trip_id=budget.trip_id,
            scope_id=budget.scope_id,
            trip_currency=budget.trip_currency,
            currency_registry_version=budget.currency_registry_version,
            version=budget.version,
            initial_target_baseline=InitialTargetBaselineResponse(
                status=r.baseline_status,
                amount_minor=(
                    str(r.initial_target_budget_minor)
                    if r.initial_target_budget_minor is not None
                    else None
                ),
                amount=r.initial_target_budget_decimal,
                set_at_utc=budget.baseline_set_at_utc,
                source_revision=budget.baseline_source_revision,
            ),
            current_forecast=CurrentForecastResponse(
                forecast_revision=r.forecast_revision,
                total_minor=str(r.current_forecast_minor),
                total_amount=r.current_forecast_decimal,
                unbooked_estimates_minor=str(r.unbooked_estimates_minor),
                confirmed_bookings_minor=str(r.confirmed_bookings_minor),
                included_in_main_ticket_estimate_ids=list(r.included_in_main_ticket_estimate_ids),
                variance_vs_baseline_minor=(
                    str(r.variance_forecast_vs_baseline_minor)
                    if r.variance_forecast_vs_baseline_minor is not None
                    else None
                ),
                progress_vs_forecast_bps=r.progress_vs_forecast_bps,
                alert_status=r.progress_alert_status,
                estimates=dto["estimates"],
                revision_history=dto["forecast_history"],
            ),
            actual_spending=ActualSpendingResponse(
                total_minor=str(r.actual_net_minor),
                total_amount=r.actual_net_decimal,
                gross_expense_minor=str(r.actual_gross_expense_minor),
                total_refund_minor=str(r.actual_total_refund_minor),
                active_expense_count=r.active_expense_count,
                variance_vs_baseline_minor=(
                    str(r.variance_actual_vs_baseline_minor)
                    if r.variance_actual_vs_baseline_minor is not None
                    else None
                ),
                variance_vs_baseline_bps=r.variance_actual_vs_baseline_bps,
            ),
            created_at=budget.created_at,
            updated_at=budget.updated_at,
        )
