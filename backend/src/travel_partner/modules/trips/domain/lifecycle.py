"""Pure domain rules for R1.2-B3 Trip lifecycle, boundaries, restore, and warning settings.

Zero framework, persistence, I/O, or ambient clock imports. All functions accept explicit
`now: datetime` and `tz_provider: TzProvider` inputs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

from travel_partner.core.canonical_json import canonicalize_jcs, compute_sha256_hex
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.execution.domain.entities import StoredChecklistItem
from travel_partner.modules.finance.domain.records import StoredTripBudgetState
from travel_partner.modules.itinerary.domain.execution_types import (
    DEFAULT_CONTINUOUS_DENSITY_HOURS,
    DEFAULT_LONG_TRAVEL_MINUTES,
    MAX_CONTINUOUS_DENSITY_HOURS,
    MAX_LONG_TRAVEL_MINUTES,
    MIN_CONTINUOUS_DENSITY_HOURS,
    MIN_LONG_TRAVEL_MINUTES,
    TripWarningSettings,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredMaterializedEvent,
    StoredScheduleItem,
    StoredTripLodging,
    StoredTripPlan,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    TzProvider,
    resolve_local_time,
)
from travel_partner.modules.trips.domain.entities import (
    EARLY_ACTIVATION_WINDOW_HOURS,
    LIFECYCLE_RULE_SET_VERSION,
    TRASH_RECOVERY_WINDOW_DAYS,
    Trip,
    TripStatus,
    canonicalize_alert_settings,
    default_alert_settings_dict,
    format_utc_iso,
)
from travel_partner.modules.trips.domain.validators import (
    validate_optional_trip_timezone,
    validate_trip_time_boundaries,
)

RestoreKind = Literal["ARCHIVE", "TRASH"]
LifecycleEffectKind = Literal[
    "NONE",
    "SCHEDULE_ACTIVE",
    "SCHEDULE_COMPLETED",
    "IMMEDIATE_CATCHUP_ACTIVE",
    "IMMEDIATE_CATCHUP_COMPLETED",
]

EARLY_ARRIVAL_TOLERANCE_HOURS = 24
FINAL_LODGING_CHECKOUT_NOON = time(12, 0, 0)

_ALERT_SETTING_BOOL_KEYS: frozenset[str] = frozenset(
    {
        "backtracking_enabled",
        "continuous_density_enabled",
        "long_travel_enabled",
        "missing_meal_enabled",
        "peak_overlap_enabled",
    }
)
_ALERT_SETTING_ALL_KEYS: frozenset[str] = _ALERT_SETTING_BOOL_KEYS | {
    "long_travel_minutes",
    "continuous_density_hours",
}


def _lifecycle_error(
    *,
    field: str,
    message: str,
    blocking_reason: str,
    code: ErrorCode = ErrorCode.VALIDATION_ERROR,
    extra_extensions: Mapping[str, Any] | None = None,
) -> AppError:
    ext: dict[str, Any] = {"blocking_reasons": [blocking_reason]}
    if extra_extensions:
        ext.update(extra_extensions)
    return AppError(
        code=code,
        detail=message,
        validation_issues=(
            ({"field": field, "code": "value_error", "message": message},)
            if code == ErrorCode.VALIDATION_ERROR
            else ()
        ),
        extensions=ext,
    )


def build_warning_settings_from_trip(trip: Trip) -> TripWarningSettings:
    """Convert persisted Trip.alert_settings into a validated B1 TripWarningSettings."""
    clean = canonicalize_alert_settings(trip.alert_settings)
    return TripWarningSettings(
        long_travel_minutes=int(clean.get("long_travel_minutes", DEFAULT_LONG_TRAVEL_MINUTES)),
        continuous_density_hours=int(
            clean.get("continuous_density_hours", DEFAULT_CONTINUOUS_DENSITY_HOURS)
        ),
        peak_overlap_enabled=bool(clean.get("peak_overlap_enabled", True)),
        long_travel_enabled=bool(clean.get("long_travel_enabled", True)),
        backtracking_enabled=bool(clean.get("backtracking_enabled", True)),
        continuous_density_enabled=bool(clean.get("continuous_density_enabled", True)),
        missing_meal_enabled=bool(clean.get("missing_meal_enabled", True)),
    )


def apply_warning_settings_patch(
    current: Mapping[str, Any] | None,
    *,
    patch: Mapping[str, Any],
    reset_to_defaults: bool = False,
    field_prefix: str = "body.payload",
) -> tuple[dict[str, Any], list[str]]:
    """Validate and apply a strict partial patch or full reset to TripWarningSettings."""
    unknown = sorted(str(k) for k in patch if k not in _ALERT_SETTING_ALL_KEYS)
    if unknown:
        raise _lifecycle_error(
            field=f"{field_prefix}.{unknown[0]}",
            message=f"Unexpected warning settings field '{unknown[0]}'.",
            blocking_reason="EXTRA_FORBIDDEN",
        )
    if reset_to_defaults:
        if patch:
            raise _lifecycle_error(
                field=f"{field_prefix}.reset_to_defaults",
                message="reset_to_defaults=true cannot be combined with individual field updates.",
                blocking_reason="CONFLICTING_SETTINGS_RESET",
            )
        return default_alert_settings_dict(), sorted(_ALERT_SETTING_ALL_KEYS)

    if not patch:
        raise _lifecycle_error(
            field=field_prefix,
            message="Provide at least one warning setting field or reset_to_defaults=true.",
            blocking_reason="EMPTY_SETTINGS_UPDATE",
        )

    merged = canonicalize_alert_settings(current)
    changed: list[str] = []

    if "long_travel_minutes" in patch:
        raw_lt = patch["long_travel_minutes"]
        if isinstance(raw_lt, bool) or not isinstance(raw_lt, int):
            raise _lifecycle_error(
                field=f"{field_prefix}.long_travel_minutes",
                message="long_travel_minutes must be a strict integer.",
                blocking_reason="INVALID_WARNING_THRESHOLD",
            )
        if not (MIN_LONG_TRAVEL_MINUTES <= raw_lt <= MAX_LONG_TRAVEL_MINUTES):
            raise _lifecycle_error(
                field=f"{field_prefix}.long_travel_minutes",
                message=(
                    f"long_travel_minutes must be between {MIN_LONG_TRAVEL_MINUTES} "
                    f"and {MAX_LONG_TRAVEL_MINUTES}."
                ),
                blocking_reason="INVALID_WARNING_THRESHOLD",
            )
        merged["long_travel_minutes"] = raw_lt
        changed.append("long_travel_minutes")

    if "continuous_density_hours" in patch:
        raw_cd = patch["continuous_density_hours"]
        if isinstance(raw_cd, bool) or not isinstance(raw_cd, int):
            raise _lifecycle_error(
                field=f"{field_prefix}.continuous_density_hours",
                message="continuous_density_hours must be a strict integer.",
                blocking_reason="INVALID_WARNING_THRESHOLD",
            )
        if not (MIN_CONTINUOUS_DENSITY_HOURS <= raw_cd <= MAX_CONTINUOUS_DENSITY_HOURS):
            raise _lifecycle_error(
                field=f"{field_prefix}.continuous_density_hours",
                message=(
                    f"continuous_density_hours must be between {MIN_CONTINUOUS_DENSITY_HOURS} "
                    f"and {MAX_CONTINUOUS_DENSITY_HOURS}."
                ),
                blocking_reason="INVALID_WARNING_THRESHOLD",
            )
        merged["continuous_density_hours"] = raw_cd
        changed.append("continuous_density_hours")

    for bool_key in sorted(_ALERT_SETTING_BOOL_KEYS):
        if bool_key in patch:
            raw_b = patch[bool_key]
            if not isinstance(raw_b, bool):
                raise _lifecycle_error(
                    field=f"{field_prefix}.{bool_key}",
                    message=f"{bool_key} must be a boolean.",
                    blocking_reason="INVALID_WARNING_SETTING",
                )
            merged[bool_key] = raw_b
            changed.append(bool_key)

    return merged, sorted(changed)


def validate_manual_activate(trip: Trip, *, now: datetime) -> None:
    """Enforce BR-ST03 / AC-ST04 manual activation rules without mutating planned boundaries."""
    if trip.status != TripStatus.PLANNING:
        raise _lifecycle_error(
            field="body.entity_id",
            message=f"Cannot manually activate a trip in '{trip.status.value}' status.",
            blocking_reason="INVALID_STATE_TRANSITION",
        )
    if (
        trip.start_at_utc is None
        or trip.end_at_utc is None
        or not trip.start_timezone
        or not trip.end_timezone
    ):
        raise _lifecycle_error(
            field="body.entity_id",
            message=(
                "Trip must have concrete start/end timestamps and IANA timezones before activation."
            ),
            blocking_reason="TRIP_DATES_REQUIRED_FOR_ACTIVATION",
        )
    validate_optional_trip_timezone(trip.start_timezone, field="body.entity_id")
    validate_optional_trip_timezone(trip.end_timezone, field="body.entity_id")
    start_utc, end_utc = validate_trip_time_boundaries(trip.start_at_utc, trip.end_at_utc)
    if start_utc is None or end_utc is None:
        raise _lifecycle_error(
            field="body.entity_id",
            message="Trip boundaries are incomplete.",
            blocking_reason="TRIP_DATES_REQUIRED_FOR_ACTIVATION",
        )

    now_utc = now.astimezone(UTC)
    if end_utc <= now_utc:
        raise _lifecycle_error(
            field="body.entity_id",
            message=(
                "Trip end timestamp has already elapsed; trip cannot be activated and is due for "
                "completion or boundary extension."
            ),
            blocking_reason="TRIP_END_ALREADY_ELAPSED",
        )

    earliest_activate = start_utc - timedelta(hours=EARLY_ACTIVATION_WINDOW_HOURS)
    if now_utc < earliest_activate:
        raise _lifecycle_error(
            field="body.entity_id",
            message=(
                "Manual activation is allowed only within 24 hours of the planned start boundary."
            ),
            blocking_reason="ACTIVATION_WINDOW_NOT_OPEN",
        )


def validate_manual_complete(trip: Trip, *, confirm_complete: bool) -> None:
    """Enforce BR-ST04 / AC-ST05 manual completion rules."""
    if trip.status != TripStatus.ACTIVE:
        raise _lifecycle_error(
            field="body.entity_id",
            message=f"Only ACTIVE trips can be completed (current status: '{trip.status.value}').",
            blocking_reason="INVALID_STATE_TRANSITION",
        )
    if confirm_complete is not True:
        raise _lifecycle_error(
            field="body.payload.confirm_complete",
            message="Explicit confirm_complete=true is required to complete an active trip.",
            blocking_reason="CONFIRMATION_REQUIRED",
        )


def validate_trip_cancel_state(trip: Trip) -> None:
    """Enforce BR-ST05 / AC-ST11 cancellable states."""
    if trip.status not in {TripStatus.EXPLORING, TripStatus.PLANNING, TripStatus.ACTIVE}:
        raise _lifecycle_error(
            field="body.entity_id",
            message=f"Cannot cancel a trip in '{trip.status.value}' status.",
            blocking_reason="INVALID_STATE_TRANSITION",
        )


def validate_trip_archive(trip: Trip) -> TripStatus:
    """Enforce BR-ST06 / AC-ST08 archive transition and capture exact terminal previous_status."""
    if trip.status not in {TripStatus.COMPLETED, TripStatus.CANCELLED}:
        raise _lifecycle_error(
            field="body.entity_id",
            message=(
                "Only COMPLETED or CANCELLED trips can be archived "
                f"(current status: '{trip.status.value}')."
            ),
            blocking_reason="INVALID_STATE_TRANSITION",
        )
    return trip.status


def validate_trip_restore(
    trip: Trip,
    *,
    restore_kind: RestoreKind,
    now: datetime,
) -> tuple[TripStatus, TripStatus | None]:
    """Enforce explicit ARCHIVE vs TRASH restoration rules without guessing prior state."""
    now_utc = now.astimezone(UTC)
    if restore_kind == "ARCHIVE":
        if trip.deleted_at is not None:
            raise _lifecycle_error(
                field="body.payload.restore_kind",
                message="Soft-deleted trips must be restored with restore_kind='TRASH'.",
                blocking_reason="RESTORE_KIND_MISMATCH",
            )
        if trip.status != TripStatus.ARCHIVED:
            raise _lifecycle_error(
                field="body.entity_id",
                message=(
                    "Only ARCHIVED trips can be restored with restore_kind='ARCHIVE' "
                    f"(current status: '{trip.status.value}')."
                ),
                blocking_reason="INVALID_STATE_TRANSITION",
            )
        if trip.previous_status not in {TripStatus.COMPLETED, TripStatus.CANCELLED}:
            raise _lifecycle_error(
                field="body.entity_id",
                message=(
                    "Archived trip is missing a valid terminal previous_status; "
                    "refusing to infer prior state."
                ),
                blocking_reason="MISSING_ARCHIVE_PREVIOUS_STATUS",
            )
        return trip.previous_status, None

    # restore_kind == "TRASH"
    if trip.deleted_at is None:
        raise _lifecycle_error(
            field="body.payload.restore_kind",
            message="Active non-deleted trips cannot be restored with restore_kind='TRASH'.",
            blocking_reason="RESTORE_KIND_MISMATCH",
        )
    deadline_utc = trip.deleted_at.astimezone(UTC) + timedelta(days=TRASH_RECOVERY_WINDOW_DAYS)
    if not (now_utc < deadline_utc):
        raise _lifecycle_error(
            field="body.entity_id",
            message=(
                f"Trash recovery window ({TRASH_RECOVERY_WINDOW_DAYS} days) has expired; "
                "trip can no longer be restored."
            ),
            blocking_reason="TRASH_RETENTION_WINDOW_EXPIRED",
        )
    return trip.status, trip.previous_status


# ---------------------------------------------------------------------------
# Cancellation Impact Preview (Non-Mutating)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CancelHardBookingSummary:
    """Redacted non-PII HardBooking summary shown in trip cancel impact preview."""

    booking_id: str
    booking_key: str
    title: str
    target_kind: str
    status: str
    start_utc: str | None
    end_utc: str | None
    free_cancellation_deadline_utc: str | None
    free_cancellation_expired: bool
    converted_trip_minor: str | None
    trip_currency: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "booking_id": self.booking_id,
            "booking_key": self.booking_key,
            "title": self.title,
            "target_kind": self.target_kind,
            "status": self.status,
            "start_utc": self.start_utc,
            "end_utc": self.end_utc,
            "free_cancellation_deadline_utc": self.free_cancellation_deadline_utc,
            "free_cancellation_expired": self.free_cancellation_expired,
            "converted_trip_minor": self.converted_trip_minor,
            "trip_currency": self.trip_currency,
        }


@dataclass(frozen=True, slots=True)
class TripCancelImpact:
    """Authoritative non-mutating impact summary for cancelling a Trip."""

    trip_id: UUID
    trip_version: int
    current_status: TripStatus
    rule_set_version: str
    active_booking_count: int
    active_hard_booking_count: int
    active_hard_booking_ids: tuple[str, ...]
    active_hard_bookings: tuple[CancelHardBookingSummary, ...]
    active_schedule_item_count: int
    pending_checklist_count: int
    confirmed_bookings_total_minor: int
    trip_currency: str
    requires_hard_booking_acknowledgement: bool
    warnings: tuple[str, ...]
    can_apply: bool
    preview_input_hash: str

    def to_serialized_dict(
        self,
        *,
        preview_token: str | None = None,
        expires_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "trip_id": str(self.trip_id),
            "trip_version": self.trip_version,
            "current_status": self.current_status.value,
            "rule_set_version": self.rule_set_version,
            "active_booking_count": self.active_booking_count,
            "active_hard_booking_count": self.active_hard_booking_count,
            "active_hard_booking_ids": list(self.active_hard_booking_ids),
            "active_hard_bookings": [b.to_dict() for b in self.active_hard_bookings],
            "active_schedule_item_count": self.active_schedule_item_count,
            "pending_checklist_count": self.pending_checklist_count,
            "confirmed_bookings_total_minor": str(self.confirmed_bookings_total_minor),
            "trip_currency": self.trip_currency,
            "requires_hard_booking_acknowledgement": self.requires_hard_booking_acknowledgement,
            "warnings": list(self.warnings),
            "can_apply": self.can_apply,
            "preview_input_hash": self.preview_input_hash,
        }
        if preview_token is not None:
            out["preview_token"] = preview_token
        if expires_at_utc is not None:
            out["expires_at_utc"] = format_utc_iso(expires_at_utc)
        return out


def compute_cancel_impact(
    *,
    trip: Trip,
    bookings: Sequence[StoredBooking],
    schedule_items: Sequence[StoredScheduleItem],
    checklist_items: Sequence[StoredChecklistItem],
    budget: StoredTripBudgetState | None,
    now: datetime,
    rule_set_version: str = LIFECYCLE_RULE_SET_VERSION,
) -> TripCancelImpact:
    """Compute deterministic, non-mutating cancel impact without fabricating R2/expense data."""
    validate_trip_cancel_state(trip)
    now_utc = now.astimezone(UTC)

    active_bookings = sorted(
        (bk for bk in bookings if bk.deleted_at is None and bk.status != "CANCELLED"),
        key=lambda b: (b.booking_key, str(b.id)),
    )
    active_hard: list[CancelHardBookingSummary] = []
    any_non_refundable_or_expired = False
    confirmed_minor_from_bookings = 0

    booking_hash_rows: list[dict[str, Any]] = []
    for bk in active_bookings:
        if bk.converted_trip_minor is not None:
            confirmed_minor_from_bookings += bk.converted_trip_minor
        free_exp = (
            bk.free_cancellation_deadline_utc is not None
            and bk.free_cancellation_deadline_utc.astimezone(UTC) <= now_utc
        )
        booking_hash_rows.append(
            {
                "converted_trip_minor": (
                    str(bk.converted_trip_minor) if bk.converted_trip_minor is not None else None
                ),
                "free_cancel_deadline": (
                    format_utc_iso(bk.free_cancellation_deadline_utc)
                    if bk.free_cancellation_deadline_utc is not None
                    else None
                ),
                "free_cancel_expired": free_exp,
                "id": str(bk.id),
                "is_hard_booking": bk.is_hard_booking,
                "start_utc": format_utc_iso(bk.start_utc) if bk.start_utc is not None else None,
                "status": bk.status,
                "version": bk.version,
            }
        )
        if bk.is_hard_booking:
            if free_exp or bk.free_cancellation_deadline_utc is None:
                any_non_refundable_or_expired = True
            active_hard.append(
                CancelHardBookingSummary(
                    booking_id=str(bk.id),
                    booking_key=bk.booking_key,
                    title=bk.title,
                    target_kind=bk.target_kind,
                    status=bk.status,
                    start_utc=format_utc_iso(bk.start_utc) if bk.start_utc is not None else None,
                    end_utc=format_utc_iso(bk.end_utc) if bk.end_utc is not None else None,
                    free_cancellation_deadline_utc=(
                        format_utc_iso(bk.free_cancellation_deadline_utc)
                        if bk.free_cancellation_deadline_utc is not None
                        else None
                    ),
                    free_cancellation_expired=free_exp,
                    converted_trip_minor=(
                        str(bk.converted_trip_minor)
                        if bk.converted_trip_minor is not None
                        else None
                    ),
                    trip_currency=bk.trip_currency,
                )
            )

    active_sched_count = sum(
        1
        for si in schedule_items
        if si.deleted_at is None and si.execution_status not in {"DONE", "SKIPPED"}
    )
    pending_check_count = sum(
        1
        for cl in checklist_items
        if cl.deleted_at is None and cl.status in {"NOT_STARTED", "IN_PROGRESS"}
    )
    confirmed_total = (
        budget.to_three_view_report().confirmed_bookings_minor
        if budget is not None
        else confirmed_minor_from_bookings
    )
    warnings: list[str] = []
    if active_hard:
        warnings.append("ACTIVE_HARD_BOOKINGS_PRESENT")
        warnings.append("EXTERNAL_VENDOR_BOOKINGS_NOT_AUTO_CANCELLED")
    if any_non_refundable_or_expired:
        warnings.append("NON_REFUNDABLE_OR_PAST_FREE_CANCEL_BOOKINGS")
    if trip.status == TripStatus.ACTIVE:
        warnings.append("ACTIVE_TRIP_CANCELLATION_IS_TERMINAL")
    warnings.append("PENDING_FUTURE_REMINDERS_WILL_STOP")

    hash_basis = {
        "active_schedule_item_count": active_sched_count,
        "bookings": booking_hash_rows,
        "confirmed_bookings_total_minor": str(confirmed_total),
        "current_status": trip.status.value,
        "pending_checklist_count": pending_check_count,
        "rule_set_version": rule_set_version,
        "trip_id": str(trip.id),
        "trip_version": trip.version,
    }
    preview_hash = compute_sha256_hex(canonicalize_jcs(hash_basis))

    return TripCancelImpact(
        trip_id=trip.id,
        trip_version=trip.version,
        current_status=trip.status,
        rule_set_version=rule_set_version,
        active_booking_count=len(active_bookings),
        active_hard_booking_count=len(active_hard),
        active_hard_booking_ids=tuple(h.booking_id for h in active_hard),
        active_hard_bookings=tuple(active_hard),
        active_schedule_item_count=active_sched_count,
        pending_checklist_count=pending_check_count,
        confirmed_bookings_total_minor=confirmed_total,
        trip_currency=trip.base_currency,
        requires_hard_booking_acknowledgement=len(active_hard) > 0,
        warnings=tuple(warnings),
        can_apply=True,
        preview_input_hash=preview_hash,
    )


# ---------------------------------------------------------------------------
# Boundary Impact Preview & HardBooking Protection (Non-Mutating)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TripBoundarySnapshot:
    start_at_utc: datetime | None
    end_at_utc: datetime | None
    start_timezone: str | None
    end_timezone: str | None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "start_at_utc": (
                format_utc_iso(self.start_at_utc) if self.start_at_utc is not None else None
            ),
            "end_at_utc": (
                format_utc_iso(self.end_at_utc) if self.end_at_utc is not None else None
            ),
            "start_timezone": self.start_timezone,
            "end_timezone": self.end_timezone,
        }


@dataclass(frozen=True, slots=True)
class TripBoundariesImpact:
    """Authoritative non-mutating impact analysis for trip.update_boundaries."""

    trip_id: UUID
    trip_version: int
    plan_id: UUID | None
    plan_revision: int | None
    current_status: TripStatus
    rule_set_version: str
    current_boundaries: TripBoundarySnapshot
    proposed_boundaries: TripBoundarySnapshot
    can_apply: bool
    blocking_reasons: tuple[str, ...]
    protected_hard_booking_ids: tuple[str, ...]
    out_of_range_hard_booking_ids: tuple[str, ...]
    out_of_range_schedule_item_ids: tuple[str, ...]
    affected_materialized_event_ids: tuple[str, ...]
    requires_hard_booking_confirmation: bool
    requires_schedule_item_decision: bool
    lifecycle_effect: LifecycleEffectKind
    preview_input_hash: str

    def to_serialized_dict(
        self,
        *,
        preview_token: str | None = None,
        expires_at_utc: datetime | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "trip_id": str(self.trip_id),
            "trip_version": self.trip_version,
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "plan_revision": self.plan_revision,
            "current_status": self.current_status.value,
            "rule_set_version": self.rule_set_version,
            "current_boundaries": self.current_boundaries.to_dict(),
            "proposed_boundaries": self.proposed_boundaries.to_dict(),
            "can_apply": self.can_apply,
            "blocking_reasons": list(self.blocking_reasons),
            "protected_hard_booking_ids": list(self.protected_hard_booking_ids),
            "out_of_range_hard_booking_ids": list(self.out_of_range_hard_booking_ids),
            "out_of_range_schedule_item_ids": list(self.out_of_range_schedule_item_ids),
            "affected_materialized_event_ids": list(self.affected_materialized_event_ids),
            "requires_hard_booking_confirmation": self.requires_hard_booking_confirmation,
            "requires_schedule_item_decision": self.requires_schedule_item_decision,
            "lifecycle_effect": self.lifecycle_effect,
            "preview_input_hash": self.preview_input_hash,
        }
        if preview_token is not None:
            out["preview_token"] = preview_token
        if expires_at_utc is not None:
            out["expires_at_utc"] = format_utc_iso(expires_at_utc)
        return out


def _resolve_local_dt_utc(
    d: date,
    t: time,
    iana_timezone: str,
    *,
    offset_seconds: int | None = None,
    ambiguous_policy: Literal["REJECT", "EARLIER", "LATER"] | None = None,
    nonexistent_policy: Literal["REJECT", "NEXT_VALID", "SHIFT_FORWARD"] | None = None,
    fold: Literal[0, 1] | None = None,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> datetime:
    if offset_seconds is not None and -64800 <= offset_seconds <= 64800:
        return datetime.combine(
            d, t, tzinfo=timezone(timedelta(seconds=offset_seconds))
        ).astimezone(UTC)
    amb: Literal["EARLIER", "LATER"] = (
        "LATER" if (ambiguous_policy == "LATER" or fold == 1) else "EARLIER"
    )
    nonex: Literal["NEXT_VALID", "SHIFT_FORWARD"] = (
        "SHIFT_FORWARD" if nonexistent_policy == "SHIFT_FORWARD" else "NEXT_VALID"
    )
    resolved = resolve_local_time(
        d,
        t,
        iana_timezone,
        ambiguous_policy=amb,
        nonexistent_policy=nonex,
        tz_provider=tz_provider,
    )
    return resolved.utc_instant.astimezone(UTC)


def _resolve_lodging_utc_span(
    lodging: StoredTripLodging,
    *,
    tz_provider: TzProvider,
) -> tuple[datetime, datetime]:
    ci_time = lodging.check_in_local_time or time(14, 0, 0)
    co_time = lodging.check_out_local_time or time(11, 0, 0)
    ci_utc = _resolve_local_dt_utc(
        lodging.check_in_local_date,
        ci_time,
        lodging.iana_timezone,
        tz_provider=tz_provider,
    )
    co_utc = _resolve_local_dt_utc(
        lodging.check_out_local_date,
        co_time,
        lodging.iana_timezone,
        tz_provider=tz_provider,
    )
    if co_utc < ci_utc:
        co_utc = ci_utc
    return ci_utc, co_utc


def _is_settled_final_lodging_checkout(
    *,
    lodging: StoredTripLodging,
    final_leg_key: str | None,
    proposed_end_utc: datetime,
    proposed_end_timezone: str | None,
    tz_provider: TzProvider,
) -> bool:
    """Respect settled final-night lodging checkout on the morning of (end_local_date + 1)."""
    ci_utc, co_utc = _resolve_lodging_utc_span(lodging, tz_provider=tz_provider)
    if ci_utc <= proposed_end_utc and co_utc <= proposed_end_utc:
        return True
    if final_leg_key is not None and lodging.leg_key != final_leg_key:
        return False
    ref_tz_name = proposed_end_timezone or lodging.iana_timezone
    end_local_date = proposed_end_utc.astimezone(tz_provider.get_tzinfo(ref_tz_name)).date()
    if lodging.check_in_local_date > end_local_date:
        return False
    next_morning = end_local_date + timedelta(days=1)
    if lodging.check_out_local_date > next_morning:
        return False
    co_time = lodging.check_out_local_time or time(11, 0, 0)
    return co_time <= FINAL_LODGING_CHECKOUT_NOON


def _resolve_booking_utc_span(
    booking: StoredBooking,
    *,
    linked_items: Sequence[StoredScheduleItem],
    linked_lodgings: Sequence[StoredTripLodging],
    mat_by_item_id: Mapping[str, StoredMaterializedEvent],
    default_tz: str,
    tz_provider: TzProvider,
) -> tuple[datetime | None, datetime | None]:
    """Resolve exact UTC seconds span `[start_utc, end_utc]` for a HardBooking without guessing."""
    if booking.start_utc is not None:
        s_utc = booking.start_utc.astimezone(UTC)
        if booking.end_utc is not None:
            e_utc = booking.end_utc.astimezone(UTC)
        elif booking.duration_minutes is not None and booking.duration_minutes > 0:
            e_utc = s_utc + timedelta(minutes=booking.duration_minutes)
        else:
            e_utc = s_utc
        return s_utc, max(s_utc, e_utc)

    if booking.local_date is not None:
        lt = booking.local_time or time(0, 0, 0)
        tz_name = booking.iana_timezone or default_tz
        s_utc = _resolve_local_dt_utc(
            booking.local_date,
            lt,
            tz_name,
            offset_seconds=booking.offset_seconds,
            ambiguous_policy=booking.ambiguous_policy,
            nonexistent_policy=booking.nonexistent_policy,
            fold=booking.fold,
            tz_provider=tz_provider,
        )
        dur = (
            booking.duration_minutes
            if booking.duration_minutes and booking.duration_minutes > 0
            else 0
        )
        e_utc = s_utc + timedelta(minutes=dur)
        return s_utc, e_utc

    for si in linked_items:
        if si.start_utc is not None:
            s_utc = si.start_utc.astimezone(UTC)
            e_utc = (
                si.end_utc.astimezone(UTC)
                if si.end_utc is not None
                else s_utc + timedelta(minutes=max(0, si.duration_minutes))
            )
            return s_utc, max(s_utc, e_utc)
        if si.local_date is not None:
            lt = si.local_time or time(0, 0, 0)
            tz_name = si.iana_timezone or default_tz
            s_utc = _resolve_local_dt_utc(
                si.local_date,
                lt,
                tz_name,
                offset_seconds=si.offset_seconds,
                ambiguous_policy=si.ambiguous_policy,
                nonexistent_policy=si.nonexistent_policy,
                fold=si.fold,
                tz_provider=tz_provider,
            )
            return s_utc, s_utc + timedelta(minutes=max(0, si.duration_minutes))

    if linked_lodgings:
        ci_min: datetime | None = None
        co_max: datetime | None = None
        for lg in linked_lodgings:
            ci, co = _resolve_lodging_utc_span(lg, tz_provider=tz_provider)
            ci_min = ci if ci_min is None else min(ci_min, ci)
            co_max = co if co_max is None else max(co_max, co)
        if ci_min is not None and co_max is not None:
            return ci_min, co_max

    for cand_key in (
        booking.booking_key,
        f"transit:{booking.target_id}",
        f"day_trip:{booking.target_id}",
    ):
        ev = mat_by_item_id.get(cand_key)
        if ev is not None and ev.utc_instant is not None:
            raw_iso = ev.utc_instant.replace("Z", "+00:00")
            s_utc = datetime.fromisoformat(raw_iso).astimezone(UTC)
            e_utc = s_utc + timedelta(minutes=max(0, ev.duration_minutes or 0))
            return s_utc, e_utc

    return None, None


def _compute_lifecycle_effect(
    *,
    status: TripStatus,
    proposed_start_utc: datetime | None,
    proposed_end_utc: datetime | None,
    now_utc: datetime,
) -> LifecycleEffectKind:
    if status == TripStatus.PLANNING:
        if proposed_start_utc is None:
            return "NONE"
        if proposed_end_utc is not None and proposed_end_utc <= now_utc:
            return "IMMEDIATE_CATCHUP_COMPLETED"
        if proposed_start_utc <= now_utc:
            return "IMMEDIATE_CATCHUP_ACTIVE"
        return "SCHEDULE_ACTIVE"
    if status == TripStatus.ACTIVE:
        if proposed_end_utc is None:
            return "NONE"
        if proposed_end_utc <= now_utc:
            return "IMMEDIATE_CATCHUP_COMPLETED"
        return "SCHEDULE_COMPLETED"
    return "NONE"


def is_completed_history_schedule_item(
    item: StoredScheduleItem,
    *,
    end_utc: datetime | None = None,
    now_utc: datetime | None = None,
) -> bool:
    """Return True iff `item` is immutable completed execution history (B1 / B3-F5).

    - Ordinary (`FLEXIBLE` / `PINNED`) `DONE` items are always historical and immutable:
      they must never be parked into `NEEDS_REVIEW`, cleared of `day_index`, or stripped
      of materialized provenance by a boundary update.
    - `HARD_BOOKING` items remain protected in the future even when marked `DONE` (B3-F2);
      only already-past (`end_utc <= now_utc`) `DONE` HardBooking items qualify as completed
      history.
    """
    if item.deleted_at is not None or item.execution_status != "DONE":
        return False
    if item.fixity != "HARD_BOOKING":
        return True
    return end_utc is not None and now_utc is not None and end_utc <= now_utc


def compute_boundaries_impact(
    *,
    trip: Trip,
    plan: StoredTripPlan | None,
    bookings: Sequence[StoredBooking],
    schedule_items: Sequence[StoredScheduleItem],
    lodgings: Sequence[StoredTripLodging],
    new_start_at_utc: datetime | None,
    new_end_at_utc: datetime | None,
    new_start_timezone: str | None,
    new_end_timezone: str | None,
    now: datetime,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    rule_set_version: str = LIFECYCLE_RULE_SET_VERSION,
) -> TripBoundariesImpact:
    """Non-mutating authoritative boundary impact and ACTIVE HardBooking protection evaluator."""
    if trip.status not in {TripStatus.EXPLORING, TripStatus.PLANNING, TripStatus.ACTIVE}:
        raise _lifecycle_error(
            field="body.entity_id",
            message=f"Cannot update boundaries for a trip in '{trip.status.value}' status.",
            blocking_reason="INVALID_STATE_TRANSITION",
        )

    now_utc = now.astimezone(UTC)
    norm_start, norm_end = validate_trip_time_boundaries(new_start_at_utc, new_end_at_utc)
    norm_start_tz = validate_optional_trip_timezone(
        new_start_timezone, field="body.payload.start_timezone"
    )
    norm_end_tz = validate_optional_trip_timezone(
        new_end_timezone, field="body.payload.end_timezone"
    )

    cur_bounds = TripBoundarySnapshot(
        start_at_utc=trip.start_at_utc.astimezone(UTC) if trip.start_at_utc is not None else None,
        end_at_utc=trip.end_at_utc.astimezone(UTC) if trip.end_at_utc is not None else None,
        start_timezone=trip.start_timezone,
        end_timezone=trip.end_timezone,
    )
    prop_bounds = TripBoundarySnapshot(
        start_at_utc=norm_start,
        end_at_utc=norm_end,
        start_timezone=norm_start_tz,
        end_timezone=norm_end_tz,
    )

    blocking_reasons: list[str] = []
    protected_hb_ids: set[str] = set()
    out_of_range_hb_ids: set[str] = set()
    out_of_range_item_ids: set[str] = set()
    ordinary_out_of_range_item_ids: set[str] = set()
    affected_mat_ids: set[str] = set()
    ordinary_affected_mat_ids: set[str] = set()
    hb_event_ids: set[str] = set()
    preserved_history_event_ids: set[str] = set()

    if trip.status == TripStatus.ACTIVE:
        if prop_bounds.start_at_utc != cur_bounds.start_at_utc or (
            prop_bounds.start_timezone != cur_bounds.start_timezone
        ):
            blocking_reasons.append("ACTIVE_TRIP_START_IMMUTABLE")
        if prop_bounds.end_at_utc is None:
            blocking_reasons.append("ACTIVE_TRIP_END_REQUIRED")
        elif prop_bounds.end_at_utc < now_utc:
            blocking_reasons.append("ACTIVE_TRIP_END_IN_PAST")

    ordered_legs = sorted(plan.legs, key=lambda lg: lg.position) if plan is not None else []
    final_leg_key = ordered_legs[-1].leg_key if ordered_legs else None
    default_tz = (
        prop_bounds.start_timezone or (ordered_legs[0].timezone if ordered_legs else None) or "UTC"
    )
    bt_kind_by_id: dict[str, str] = (
        {bt.boundary_key: bt.boundary_kind for bt in plan.boundary_transits}
        if plan is not None
        else {}
    )
    mat_by_id: dict[str, StoredMaterializedEvent] = (
        {ev.item_id: ev for ev in plan.materialized_events} if plan is not None else {}
    )

    active_items = [si for si in schedule_items if si.deleted_at is None]
    active_bookings = [bk for bk in bookings if bk.deleted_at is None and bk.status != "CANCELLED"]
    active_lodgings = [lg for lg in lodgings if lg.deleted_at is None]

    items_by_booking_uuid: dict[UUID, list[StoredScheduleItem]] = {}
    items_by_booking_key: dict[str, list[StoredScheduleItem]] = {}
    for si in active_items:
        if si.booking_id is not None:
            items_by_booking_uuid.setdefault(si.booking_id, []).append(si)
        if si.booking_key is not None:
            items_by_booking_key.setdefault(si.booking_key, []).append(si)

    lodgings_by_booking_uuid: dict[UUID, list[StoredTripLodging]] = {}
    for lg in active_lodgings:
        if lg.booking_id is not None:
            lodgings_by_booking_uuid.setdefault(lg.booking_id, []).append(lg)

    is_active_shortening = (
        trip.status == TripStatus.ACTIVE
        and cur_bounds.end_at_utc is not None
        and prop_bounds.end_at_utc is not None
        and prop_bounds.end_at_utc < cur_bounds.end_at_utc
    )

    # 1. Evaluate EVERY non-cancelled HardBooking (including parked/detached NEEDS_REVIEW).
    #    Execution-only SKIPPED/DONE on linked schedule_items NEVER exempts an ACTIVE future
    #    HardBooking; only booking cancellation, rescheduling in-range, past completion, or
    #    settled final-leg morning checkout lifts the shortening block (B3-F2).
    covered_item_ids: set[UUID] = set()
    for bk in sorted(active_bookings, key=lambda b: (b.booking_key, str(b.id))):
        if not bk.is_hard_booking:
            continue
        hb_event_ids.add(bk.booking_key)
        linked_sis = list(items_by_booking_uuid.get(bk.id, ()))
        for si in items_by_booking_key.get(bk.booking_key, ()):
            if all(existing.id != si.id for existing in linked_sis):
                linked_sis.append(si)
        for si in linked_sis:
            covered_item_ids.add(si.id)
            hb_event_ids.add(si.item_key)
            hb_event_ids.add(str(si.id))

        linked_lgs = lodgings_by_booking_uuid.get(bk.id, [])
        hb_start, hb_end = _resolve_booking_utc_span(
            bk,
            linked_items=linked_sis,
            linked_lodgings=linked_lgs,
            mat_by_item_id=mat_by_id,
            default_tz=default_tz,
            tz_provider=tz_provider,
        )
        if (
            hb_start is None
            and hb_end is None
            and bk.scheduled_day is not None
            and prop_bounds.start_at_utc is not None
        ):
            start_local_date = prop_bounds.start_at_utc.astimezone(
                tz_provider.get_tzinfo(default_tz)
            ).date()
            day_date = start_local_date + timedelta(days=max(0, bk.scheduled_day - 1))
            hb_start = _resolve_local_dt_utc(
                day_date, time(0, 0, 0), default_tz, tz_provider=tz_provider
            )
            hb_end = _resolve_local_dt_utc(
                day_date, time(23, 59, 59), default_tz, tz_provider=tz_provider
            )

        # Past DONE HardBookings (hb_end <= now_utc and every linked item DONE) are immutable
        # completed history (B3-F5); future ACTIVE HardBookings remain strictly protected (B3-F2).
        if (
            linked_sis
            and hb_end is not None
            and hb_end <= now_utc
            and all(
                is_completed_history_schedule_item(si, end_utc=hb_end, now_utc=now_utc)
                for si in linked_sis
            )
        ):
            preserved_history_event_ids.add(bk.booking_key)
            for si in linked_sis:
                preserved_history_event_ids.add(si.item_key)
                preserved_history_event_ids.add(str(si.id))
            continue

        # Early-arrival START boundary transit allowance (up to 24h before new_start_at_utc).
        is_start_boundary_transit = (
            bk.target_kind == "BOUNDARY_TRANSIT" and bt_kind_by_id.get(bk.target_id) == "START"
        )
        effective_start_floor = (
            prop_bounds.start_at_utc - timedelta(hours=EARLY_ARRIVAL_TOLERANCE_HOURS)
            if (is_start_boundary_transit and prop_bounds.start_at_utc is not None)
            else prop_bounds.start_at_utc
        )

        # Final-leg lodging checkout morning allowance.
        final_lodging_ok = False
        if linked_lgs and prop_bounds.end_at_utc is not None:
            final_lodging_ok = all(
                _is_settled_final_lodging_checkout(
                    lodging=lg,
                    final_leg_key=final_leg_key,
                    proposed_end_utc=prop_bounds.end_at_utc,
                    proposed_end_timezone=prop_bounds.end_timezone,
                    tz_provider=tz_provider,
                )
                for lg in linked_lgs
            )

        # Parked/detached NEEDS_REVIEW HardBookings whose exact UTC window is unresolved
        # fail closed when shortening an ACTIVE trip so they are never silently stranded.
        unplaced_parked_blocks_shorten = (
            is_active_shortening
            and bk.status == "NEEDS_REVIEW"
            and hb_start is None
            and hb_end is None
        )
        exceeds_end = unplaced_parked_blocks_shorten or (
            prop_bounds.end_at_utc is not None
            and not final_lodging_ok
            and (
                (hb_start is not None and hb_start > prop_bounds.end_at_utc)
                or (hb_end is not None and hb_end > prop_bounds.end_at_utc)
            )
        )
        precedes_start = (
            effective_start_floor is not None
            and hb_start is not None
            and hb_start < effective_start_floor
        )

        # For ACTIVE shortening, any unhandled future HardBooking (including parked NEEDS_REVIEW)
        # exceeding new_end_at_utc blocks shortening outright.
        is_future_or_uncompleted = hb_end is None or hb_end > now_utc or bk.status == "NEEDS_REVIEW"
        if is_active_shortening and exceeds_end and is_future_or_uncompleted:
            protected_hb_ids.add(str(bk.id))
        if exceeds_end or precedes_start:
            out_of_range_hb_ids.add(str(bk.id))
            for si in linked_sis:
                out_of_range_item_ids.add(str(si.id))

    # 2. Evaluate unlinked HARD_BOOKING and ordinary schedule_items.
    #    - Unlinked future HARD_BOOKING items are NEVER exempted by SKIPPED/DONE status (B3-F2).
    #    - Completed history (`DONE` ordinary items and past `DONE` HardBookings) is preserved
    #      immutably across both schedule items and materialized_events (B3-F5).
    #    - Ordinary (FLEXIBLE / PINNED) items already parked in NEEDS_REVIEW with day_index=None
    #      are not re-flagged.
    for si in sorted(active_items, key=lambda s: (s.item_key, str(s.id))):
        if si.id in covered_item_ids:
            continue
        if si.fixity == "HARD_BOOKING":
            hb_event_ids.add(si.item_key)
            hb_event_ids.add(str(si.id))
        else:
            if is_completed_history_schedule_item(si, now_utc=now_utc):
                preserved_history_event_ids.add(si.item_key)
                preserved_history_event_ids.add(str(si.id))
                continue
            if si.plan_status == "NEEDS_REVIEW" and si.day_index is None:
                continue

        si_start: datetime | None = None
        si_end: datetime | None = None
        if si.start_utc is not None:
            si_start = si.start_utc.astimezone(UTC)
            si_end = (
                si.end_utc.astimezone(UTC)
                if si.end_utc is not None
                else si_start + timedelta(minutes=max(0, si.duration_minutes))
            )
        elif si.local_date is not None:
            si_start = _resolve_local_dt_utc(
                si.local_date,
                si.local_time or time(0, 0, 0),
                si.iana_timezone or default_tz,
                offset_seconds=si.offset_seconds,
                ambiguous_policy=si.ambiguous_policy,
                nonexistent_policy=si.nonexistent_policy,
                fold=si.fold,
                tz_provider=tz_provider,
            )
            si_end = si_start + timedelta(minutes=max(0, si.duration_minutes))
        elif si.item_key in mat_by_id and mat_by_id[si.item_key].utc_instant is not None:
            ev = mat_by_id[si.item_key]
            ev_utc = ev.utc_instant
            if ev_utc is not None:
                si_start = datetime.fromisoformat(ev_utc.replace("Z", "+00:00")).astimezone(UTC)
                si_end = si_start + timedelta(
                    minutes=max(0, ev.duration_minutes or si.duration_minutes)
                )
        elif si.day_index is not None and prop_bounds.start_at_utc is not None:
            si_tz = si.iana_timezone or default_tz
            start_local_date = prop_bounds.start_at_utc.astimezone(
                tz_provider.get_tzinfo(si_tz)
            ).date()
            day_date = start_local_date + timedelta(days=max(0, si.day_index - 1))
            start_min = max(0, si.start_minute or 0)
            s_t = time(min(23, start_min // 60), start_min % 60, 0)
            si_start = _resolve_local_dt_utc(day_date, s_t, si_tz, tz_provider=tz_provider)
            dur_m = (
                si.duration_minutes
                if si.duration_minutes > 0
                else max(0, (si.end_minute or start_min) - start_min)
            )
            si_end = si_start + timedelta(minutes=dur_m)

        if is_completed_history_schedule_item(si, end_utc=si_end, now_utc=now_utc):
            preserved_history_event_ids.add(si.item_key)
            preserved_history_event_ids.add(str(si.id))
            continue

        unplaced_si_blocks = (
            is_active_shortening
            and si.fixity == "HARD_BOOKING"
            and si.plan_status == "NEEDS_REVIEW"
            and si_start is None
            and si_end is None
        )
        exceeds_end = unplaced_si_blocks or (
            prop_bounds.end_at_utc is not None
            and (
                (si_start is not None and si_start > prop_bounds.end_at_utc)
                or (si_end is not None and si_end > prop_bounds.end_at_utc)
            )
        )
        precedes_start = (
            prop_bounds.start_at_utc is not None
            and si_start is not None
            and si_start < prop_bounds.start_at_utc
        )
        if si.fixity == "HARD_BOOKING":
            is_future_or_parked = (
                si_end is None or si_end > now_utc or si.plan_status == "NEEDS_REVIEW"
            )
            if is_active_shortening and exceeds_end and is_future_or_parked:
                protected_hb_ids.add(si.item_key)
            if exceeds_end or precedes_start:
                out_of_range_hb_ids.add(si.item_key)
                out_of_range_item_ids.add(str(si.id))
        elif exceeds_end or precedes_start:
            out_of_range_item_ids.add(str(si.id))
            ordinary_out_of_range_item_ids.add(str(si.id))

    # 3. Evaluate unlinked TripLodgings anchored to legs when shortening or shifting boundaries.
    #    TripLodging has no NEEDS_REVIEW state, so out-of-range unlinked lodgings block fail-closed.
    lodging_out_of_range = False
    for lg in sorted(active_lodgings, key=lambda x: (x.leg_key, str(x.id))):
        if lg.booking_id is not None:
            continue
        ci_utc, co_utc = _resolve_lodging_utc_span(lg, tz_provider=tz_provider)
        final_ok = prop_bounds.end_at_utc is not None and _is_settled_final_lodging_checkout(
            lodging=lg,
            final_leg_key=final_leg_key,
            proposed_end_utc=prop_bounds.end_at_utc,
            proposed_end_timezone=prop_bounds.end_timezone,
            tz_provider=tz_provider,
        )
        lg_precedes_start = (
            prop_bounds.start_at_utc is not None and ci_utc < prop_bounds.start_at_utc
        )
        lg_exceeds_end = (
            prop_bounds.end_at_utc is not None
            and not final_ok
            and (ci_utc > prop_bounds.end_at_utc or co_utc > prop_bounds.end_at_utc)
        )
        if lg_precedes_start or lg_exceeds_end:
            out_of_range_item_ids.add(f"lodging:{lg.id}")
            lodging_out_of_range = True

    if lodging_out_of_range:
        blocking_reasons.append("LODGING_OUTSIDE_TRIP_BOUNDARIES")

    # 4. Evaluate materialized_events affected by boundary shifts (excluding DONE history).
    if plan is not None:
        for ev in sorted(plan.materialized_events, key=lambda e: e.item_id):
            if ev.utc_instant is None or ev.item_id in preserved_history_event_ids:
                continue
            ev_start = datetime.fromisoformat(ev.utc_instant.replace("Z", "+00:00")).astimezone(UTC)
            ev_end = ev_start + timedelta(minutes=max(0, ev.duration_minutes or 0))
            out_start = prop_bounds.start_at_utc is not None and ev_start < prop_bounds.start_at_utc
            out_end = prop_bounds.end_at_utc is not None and (
                ev_start > prop_bounds.end_at_utc or ev_end > prop_bounds.end_at_utc
            )
            if out_start or out_end:
                affected_mat_ids.add(ev.item_id)
                if not ev.is_hard_booking and ev.item_id not in hb_event_ids:
                    ordinary_affected_mat_ids.add(ev.item_id)

    if protected_hb_ids:
        blocking_reasons.append("ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING")

    blocking_tuple = tuple(sorted(set(blocking_reasons)))
    protected_tuple = tuple(sorted(protected_hb_ids))
    out_hb_tuple = tuple(sorted(out_of_range_hb_ids))
    out_item_tuple = tuple(sorted(out_of_range_item_ids))
    affected_mat_tuple = tuple(sorted(affected_mat_ids))
    can_apply = len(blocking_tuple) == 0
    requires_hb_confirm = can_apply and len(out_hb_tuple) > 0
    requires_schedule_decision = can_apply and bool(
        ordinary_out_of_range_item_ids or ordinary_affected_mat_ids
    )
    lifecycle_effect = _compute_lifecycle_effect(
        status=trip.status,
        proposed_start_utc=prop_bounds.start_at_utc,
        proposed_end_utc=prop_bounds.end_at_utc,
        now_utc=now_utc,
    )

    hash_basis = {
        "affected_materialized_event_ids": list(affected_mat_tuple),
        "blocking_reasons": list(blocking_tuple),
        "booking_revisions": [
            {"id": str(b.id), "status": b.status, "version": b.version}
            for b in sorted(active_bookings, key=lambda x: str(x.id))
        ],
        "current_boundaries": cur_bounds.to_dict(),
        "current_status": trip.status.value,
        "item_revisions": [
            {
                "id": str(s.id),
                "plan_status": s.plan_status,
                "status": s.execution_status,
                "version": s.version,
            }
            for s in sorted(active_items, key=lambda x: str(x.id))
        ],
        "lodging_revisions": [
            {"id": str(lg.id), "version": lg.version}
            for lg in sorted(active_lodgings, key=lambda x: str(x.id))
        ],
        "out_of_range_hard_booking_ids": list(out_hb_tuple),
        "out_of_range_schedule_item_ids": list(out_item_tuple),
        "plan_revision": plan.plan_revision if plan is not None else None,
        "proposed_boundaries": prop_bounds.to_dict(),
        "protected_hard_booking_ids": list(protected_tuple),
        "requires_schedule_item_decision": requires_schedule_decision,
        "rule_set_version": rule_set_version,
        "trip_id": str(trip.id),
        "trip_version": trip.version,
    }
    preview_hash = compute_sha256_hex(canonicalize_jcs(hash_basis))

    return TripBoundariesImpact(
        trip_id=trip.id,
        trip_version=trip.version,
        plan_id=plan.id if plan is not None else None,
        plan_revision=plan.plan_revision if plan is not None else None,
        current_status=trip.status,
        rule_set_version=rule_set_version,
        current_boundaries=cur_bounds,
        proposed_boundaries=prop_bounds,
        can_apply=can_apply,
        blocking_reasons=blocking_tuple,
        protected_hard_booking_ids=protected_tuple,
        out_of_range_hard_booking_ids=out_hb_tuple,
        out_of_range_schedule_item_ids=out_item_tuple,
        affected_materialized_event_ids=affected_mat_tuple,
        requires_hard_booking_confirmation=requires_hb_confirm,
        requires_schedule_item_decision=requires_schedule_decision,
        lifecycle_effect=lifecycle_effect,
        preview_input_hash=preview_hash,
    )


__all__ = [
    "EARLY_ARRIVAL_TOLERANCE_HOURS",
    "FINAL_LODGING_CHECKOUT_NOON",
    "CancelHardBookingSummary",
    "LifecycleEffectKind",
    "RestoreKind",
    "TripBoundariesImpact",
    "TripBoundarySnapshot",
    "TripCancelImpact",
    "apply_warning_settings_patch",
    "build_warning_settings_from_trip",
    "compute_boundaries_impact",
    "compute_cancel_impact",
    "is_completed_history_schedule_item",
    "validate_manual_activate",
    "validate_manual_complete",
    "validate_trip_archive",
    "validate_trip_cancel_state",
    "validate_trip_restore",
]
