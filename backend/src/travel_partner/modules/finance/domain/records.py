"""Pure-Python persisted aggregate records and canonical v2 sync DTOs for R1.1 Finance."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from travel_partner.modules.finance.domain.budget import (
    BaselineStatus,
    BudgetBookingCommitment,
    BudgetEstimateItem,
    CostCategory,
    CostLevel,
    ForecastRevisionSnapshot,
    ThreeViewBudgetReport,
    TripBudgetState,
    UnitBasis,
    evaluate_three_view_budget,
)
from travel_partner.modules.finance.domain.budget import (
    BookingStatus as FinanceBookingStatus,
)
from travel_partner.modules.finance.domain.money import (
    ConvertedMoney,
    FxRateSnapshot,
    FxSourceType,
    Money,
    RoundingMode,
)
from travel_partner.modules.trips.domain.entities import format_utc_iso


@dataclass(frozen=True, slots=True)
class StoredFxRateSnapshot:
    """Persisted immutable FX rate snapshot anchored to a Solo Trip."""

    id: UUID
    snapshot_key: str
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    base_currency: str
    quote_currency: str
    currency_registry_version: str
    rate: str
    source_type: FxSourceType
    source_ref: str
    rounding_mode: RoundingMode
    observed_at_utc: datetime
    created_at: datetime

    def to_domain(self) -> FxRateSnapshot:
        return FxRateSnapshot(
            snapshot_id=self.snapshot_key,
            base_currency=self.base_currency,
            quote_currency=self.quote_currency,
            rate=self.rate,
            source_type=self.source_type,
            source_ref=self.source_ref,
            observed_at_utc=format_utc_iso(self.observed_at_utc),
            rounding_mode=self.rounding_mode,
            currency_registry_version=self.currency_registry_version,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        domain_fx = self.to_domain()
        return {
            "id": str(self.id),
            "snapshot_key": self.snapshot_key,
            "base_currency": self.base_currency,
            "quote_currency": self.quote_currency,
            "currency_registry_version": self.currency_registry_version,
            "rate": domain_fx.canonical_rate_str,
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "rounding_mode": self.rounding_mode,
            "observed_at_utc": format_utc_iso(self.observed_at_utc),
        }


@dataclass(frozen=True, slots=True)
class StoredForecastRevisionSnapshot:
    """Persisted append-only forecast revision history entry."""

    id: UUID
    budget_state_id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    revision: int
    recorded_at_utc: datetime
    reason: str
    forecast_total_minor: int
    unbooked_estimates_minor: int
    confirmed_bookings_minor: int
    created_at: datetime

    def to_domain(self) -> ForecastRevisionSnapshot:
        return ForecastRevisionSnapshot(
            revision=self.revision,
            recorded_at_utc=format_utc_iso(self.recorded_at_utc),
            reason=self.reason,
            forecast_total_minor=self.forecast_total_minor,
            unbooked_estimates_minor=self.unbooked_estimates_minor,
            confirmed_bookings_minor=self.confirmed_bookings_minor,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "recorded_at_utc": format_utc_iso(self.recorded_at_utc),
            "reason": self.reason,
            "forecast_total_minor": str(self.forecast_total_minor),
            "unbooked_estimates_minor": str(self.unbooked_estimates_minor),
            "confirmed_bookings_minor": str(self.confirmed_bookings_minor),
        }


@dataclass(frozen=True, slots=True)
class StoredBudgetEstimateItem:
    """Persisted CurrentForecast estimate line (strictly estimate, never booking/actual)."""

    id: UUID
    budget_state_id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    estimate_key: str
    level: CostLevel
    source_ref_id: str
    category: CostCategory
    unit_basis: UnitBasis
    unit_amount_minor: int
    days_applied: int
    nights_applied: int
    room_capacity: int
    vehicle_capacity: int
    trips_count: int
    source_amount_minor: int
    source_currency: str
    converted_trip_minor: int
    trip_currency: str
    currency_registry_version: str
    fx_snapshot_id: UUID
    fx_snapshot: StoredFxRateSnapshot
    included_in_main_ticket: bool
    country_code: str | None
    is_reentry_surcharge: bool
    is_active: bool
    notes: str
    created_at: datetime
    updated_at: datetime

    def to_domain(self) -> BudgetEstimateItem:
        source_money = Money(
            amount_minor=self.source_amount_minor,
            currency=self.source_currency,
            currency_registry_version=self.currency_registry_version,
        )
        converted_money = Money(
            amount_minor=self.converted_trip_minor,
            currency=self.trip_currency,
            currency_registry_version=self.currency_registry_version,
        )
        return BudgetEstimateItem(
            estimate_id=self.estimate_key,
            level=self.level,
            source_ref_id=self.source_ref_id,
            category=self.category,
            amount=ConvertedMoney(
                original=source_money,
                converted=converted_money,
                fx_snapshot=self.fx_snapshot.to_domain(),
                was_rounded=False,
            ),
            included_in_main_ticket=self.included_in_main_ticket,
            is_active=self.is_active,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "estimate_key": self.estimate_key,
            "level": self.level,
            "source_ref_id": self.source_ref_id,
            "category": self.category,
            "unit_basis": self.unit_basis,
            "unit_amount_minor": str(self.unit_amount_minor),
            "days_applied": self.days_applied,
            "nights_applied": self.nights_applied,
            "room_capacity": self.room_capacity,
            "vehicle_capacity": self.vehicle_capacity,
            "trips_count": self.trips_count,
            "source_amount_minor": str(self.source_amount_minor),
            "source_currency": self.source_currency,
            "converted_trip_minor": str(self.converted_trip_minor),
            "trip_currency": self.trip_currency,
            "currency_registry_version": self.currency_registry_version,
            "fx_snapshot_id": str(self.fx_snapshot_id),
            "fx_snapshot": self.fx_snapshot.to_sync_dto(),
            "included_in_main_ticket": self.included_in_main_ticket,
            "country_code": self.country_code,
            "is_reentry_surcharge": self.is_reentry_surcharge,
            "is_active": self.is_active,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class StoredBudgetBookingCommitment:
    """Persisted CurrentForecast booking commitment replacing linked estimate (AC-07.7)."""

    id: UUID
    budget_state_id: UUID
    booking_id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    booking_key: str
    status: FinanceBookingStatus
    source_amount_minor: int
    source_currency: str
    converted_trip_minor: int
    trip_currency: str
    currency_registry_version: str
    fx_snapshot_id: UUID
    fx_snapshot: StoredFxRateSnapshot
    linked_estimate_key: str | None
    leg_key: str | None
    country_code: str | None
    created_at: datetime
    updated_at: datetime

    def to_domain(self) -> BudgetBookingCommitment:
        source_money = Money(
            amount_minor=self.source_amount_minor,
            currency=self.source_currency,
            currency_registry_version=self.currency_registry_version,
        )
        converted_money = Money(
            amount_minor=self.converted_trip_minor,
            currency=self.trip_currency,
            currency_registry_version=self.currency_registry_version,
        )
        return BudgetBookingCommitment(
            booking_id=self.booking_key,
            amount=ConvertedMoney(
                original=source_money,
                converted=converted_money,
                fx_snapshot=self.fx_snapshot.to_domain(),
                was_rounded=False,
            ),
            status=self.status,
            linked_estimate_id=self.linked_estimate_key,
            leg_id=self.leg_key,
            country_code=self.country_code,
        )

    def to_sync_dto(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "booking_id": str(self.booking_id),
            "booking_key": self.booking_key,
            "status": self.status,
            "source_amount_minor": str(self.source_amount_minor),
            "source_currency": self.source_currency,
            "converted_trip_minor": str(self.converted_trip_minor),
            "trip_currency": self.trip_currency,
            "currency_registry_version": self.currency_registry_version,
            "fx_snapshot_id": str(self.fx_snapshot_id),
            "linked_estimate_key": self.linked_estimate_key,
            "leg_key": self.leg_key,
            "country_code": self.country_code,
        }


@dataclass(frozen=True, slots=True)
class StoredTripBudgetState:
    """Persisted Three-View TripBudgetState aggregate root."""

    id: UUID
    trip_id: UUID
    scope_id: str
    owner_account_id: UUID
    trip_currency: str
    currency_registry_version: str
    initial_target_budget_status: BaselineStatus
    initial_target_budget_minor: int | None
    baseline_set_at_utc: datetime | None
    baseline_source_revision: int | None
    forecast_revision: int
    version: int
    created_at: datetime
    updated_at: datetime
    estimates: tuple[StoredBudgetEstimateItem, ...] = ()
    forecast_history: tuple[StoredForecastRevisionSnapshot, ...] = ()
    booking_commitments: tuple[StoredBudgetBookingCommitment, ...] = ()

    def to_domain(self) -> TripBudgetState:
        return TripBudgetState(
            trip_id=str(self.trip_id),
            trip_currency=self.trip_currency,
            owner_user_id=str(self.owner_account_id),
            is_solo=True,
            baseline_status=self.initial_target_budget_status,
            initial_target_budget_minor=self.initial_target_budget_minor,
            baseline_set_at_utc=(
                format_utc_iso(self.baseline_set_at_utc)
                if self.baseline_set_at_utc is not None
                else None
            ),
            baseline_source_revision=self.baseline_source_revision,
            forecast_revision=self.forecast_revision,
            forecast_history=tuple(
                snap.to_domain() for snap in sorted(self.forecast_history, key=lambda s: s.revision)
            ),
            estimates=tuple(
                item.to_domain() for item in sorted(self.estimates, key=lambda e: e.estimate_key)
            ),
            bookings=tuple(
                bk.to_domain()
                for bk in sorted(self.booking_commitments, key=lambda b: b.booking_key)
            ),
            expenses=(),
        )

    def to_three_view_report(self) -> ThreeViewBudgetReport:
        return evaluate_three_view_budget(
            self.to_domain(),
            viewer_user_id=str(self.owner_account_id),
        )

    def to_sync_dto(self) -> dict[str, Any]:
        report = self.to_three_view_report()
        ordered_estimates = sorted(self.estimates, key=lambda e: e.estimate_key)
        ordered_history = sorted(self.forecast_history, key=lambda s: s.revision)
        baseline_money = (
            Money(
                amount_minor=self.initial_target_budget_minor,
                currency=self.trip_currency,
                currency_registry_version=self.currency_registry_version,
            ).to_decimal_str()
            if self.initial_target_budget_minor is not None
            else None
        )
        forecast_money = report.current_forecast_decimal
        actual_money = report.actual_net_decimal
        return {
            "id": str(self.id),
            "trip_id": str(self.trip_id),
            "scope_id": self.scope_id,
            "trip_currency": self.trip_currency,
            "currency_registry_version": self.currency_registry_version,
            "initial_target_budget_status": self.initial_target_budget_status,
            "initial_target_budget_minor": (
                str(self.initial_target_budget_minor)
                if self.initial_target_budget_minor is not None
                else None
            ),
            "initial_target_budget_amount": baseline_money,
            "baseline_set_at_utc": (
                format_utc_iso(self.baseline_set_at_utc)
                if self.baseline_set_at_utc is not None
                else None
            ),
            "baseline_source_revision": self.baseline_source_revision,
            "forecast_revision": self.forecast_revision,
            "current_forecast_total_minor": str(report.current_forecast_minor),
            "current_forecast_total_amount": forecast_money,
            "unbooked_estimates_minor": str(report.unbooked_estimates_minor),
            "confirmed_bookings_minor": str(report.confirmed_bookings_minor),
            "actual_spending_total_minor": str(report.actual_net_minor),
            "actual_spending_total_amount": actual_money,
            "alert_status": report.progress_alert_status,
            "forecast_vs_baseline_delta_minor": (
                str(report.variance_forecast_vs_baseline_minor)
                if report.variance_forecast_vs_baseline_minor is not None
                else None
            ),
            "progress_vs_forecast_bps": report.progress_vs_forecast_bps,
            "estimates": [item.to_sync_dto() for item in ordered_estimates],
            "forecast_history": [snap.to_sync_dto() for snap in ordered_history],
            "version": self.version,
            "created_at": format_utc_iso(self.created_at),
            "updated_at": format_utc_iso(self.updated_at),
        }
