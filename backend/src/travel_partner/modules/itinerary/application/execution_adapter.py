"""Pure application-layer adapter between normalized persistence and R1.2-B1 execution domain.

Zero FastAPI, Pydantic, SQLAlchemy, or platform imports. Reconstructs authoritative
`ExecutionScheduleContext` & `SourceRevisions`, parses strict canonical execution preview/apply
requests (preserving F4 empty-string vs None distinction), maps `ExecutionDomainError` to
`AppError`, and projects mutated B1 items back to normalized `StoredScheduleItem` records.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any, Literal, cast, overload
from uuid import UUID

from travel_partner.core.canonical_json import canonicalize_jcs, compute_sha256_hex
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.exploration.domain.entities import normalize_city
from travel_partner.modules.finance.domain.money import (
    CURRENCY_REGISTRY_VERSION,
    FxRateSnapshot,
    MoneyDomainError,
    RoundingMode,
    get_currency_spec,
)
from travel_partner.modules.itinerary.domain.execution_conflicts import (
    ExecutionDiagnostic,
    ScheduleConflictFinding,
    make_conflict_finding,
    resolve_execution_item,
)
from travel_partner.modules.itinerary.domain.execution_transforms import (
    DisruptionDecisions,
    DisruptionItemDecision,
    DisruptionRecoveryPreview,
    DisruptionRecoveryRequest,
    RippleItemDecision,
    RippleShiftDecisions,
    RippleShiftPreview,
    RippleShiftRequest,
    TransportSwitchPreview,
    TransportSwitchRequest,
)
from travel_partner.modules.itinerary.domain.execution_types import (
    DEFAULT_CONTINUOUS_DENSITY_HOURS,
    DEFAULT_LONG_TRAVEL_MINUTES,
    MAX_RIPPLE_DELTA_MINUTES,
    VALID_AMBIGUOUS_POLICIES,
    VALID_AVAILABILITY_STATUSES,
    VALID_DISRUPTION_ACTIONS,
    VALID_DISRUPTION_TRIGGERS,
    VALID_NONEXISTENT_POLICIES,
    VALID_RIPPLE_ACTIONS,
    VALID_TRANSPORT_MODES,
    VALID_TRAVEL_SOURCES,
    BackupCandidate,
    BookingSnapshot,
    DisruptionItemActionKind,
    DisruptionTrigger,
    ExecutionDomainError,
    ExecutionScheduleContext,
    ExecutionScheduleItem,
    GeoPoint,
    LegExecutionContext,
    LocalTimeResolutionChoice,
    LocalTimeWindow,
    PlaceAvailability,
    PlaceAvailabilityStatus,
    PlaceOpeningOverride,
    RippleItemActionKind,
    SourceRevisions,
    TransportMode,
    TravelEstimate,
    TravelEstimateSource,
    TripWarningSettings,
    WarningDismissal,
    parse_exact_minor_int,
    parse_iso_date_strict,
    parse_local_time_strict,
    parse_utc_instant_strict,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredDayTripDestination,
    StoredMaterializedEvent,
    StoredScheduleItem,
    StoredTripPlan,
    _format_coord_canonical,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousPolicy,
    NonexistentPolicy,
    TzProvider,
    format_utc_iso,
    probe_local_time,
)
from travel_partner.modules.places.domain.entities import (
    StoredPlace,
    StoredTripWishlistItem,
)
from travel_partner.modules.trips.domain.entities import Trip

_WEEKDAY_NAMES: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKLY_RANGE_RE = re.compile(r"^\s*([0-2][0-9]):([0-5][0-9])\s*-\s*([0-2][0-9]):([0-5][0-9])\s*$")
_REPREVIEW_ERROR_CODES: frozenset[str] = frozenset(
    {
        "STALE_PREVIEW_REVISION",
        "PREVIEW_HASH_MISMATCH",
        "RULE_SET_VERSION_MISMATCH",
        "PREVIEW_OPERATION_MISMATCH",
    }
)


def _val_err(
    field: str,
    code: str,
    message: str,
    *,
    blocking_reasons: list[str] | None = None,
) -> AppError:
    ext: dict[str, Any] | None = (
        {"blocking_reasons": blocking_reasons} if blocking_reasons else None
    )
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
        extensions=ext,
    )


def _reject_extra_keys(raw: Mapping[str, Any], allowed: frozenset[str], field: str) -> None:
    extra = sorted(str(k) for k in raw if k not in allowed)
    if extra:
        raise _val_err(
            f"{field}.{extra[0]}",
            "extra_forbidden",
            "Unexpected field is not permitted.",
        )


def _parse_required_id(raw: Any, field: str, *, max_len: int = 128) -> str:
    if not isinstance(raw, str):
        raise _val_err(field, "string_type", "Identifier must be a string.")
    if not raw or raw != raw.strip():
        raise _val_err(
            field,
            "value_error",
            "Identifier must be a non-empty trimmed string.",
            blocking_reasons=["INVALID_IDENTIFIER"],
        )
    if len(raw) > max_len:
        raise _val_err(field, "string_too_long", f"Identifier exceeds {max_len} characters.")
    return raw


def _parse_optional_id_strict(raw: Any, field: str, *, max_len: int = 128) -> str | None:
    """Strictly distinguish None/omitted from empty or whitespace strings (B1 F4 parity)."""
    if raw is None:
        return None
    return _parse_required_id(raw, field, max_len=max_len)


def _parse_strict_int(raw: Any, field: str, *, lo: int | None = None, hi: int | None = None) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _val_err(field, "int_type", "Value must be an integer.")
    if lo is not None and raw < lo:
        raise _val_err(field, "greater_than_equal", f"Value must be >= {lo}.")
    if hi is not None and raw > hi:
        raise _val_err(field, "less_than_equal", f"Value must be <= {hi}.")
    return int(raw)


def _parse_strict_bool(raw: Any, field: str) -> bool:
    if not isinstance(raw, bool):
        raise _val_err(field, "bool_type", "Value must be a boolean.")
    return raw


def _parse_geo_point(raw: Any, field: str) -> GeoPoint | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "GeoPoint must be an object.")
    _reject_extra_keys(raw, frozenset({"lat", "lon"}), field)
    try:
        return GeoPoint(lat=raw.get("lat"), lon=raw.get("lon"))  # type: ignore[arg-type]
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field=field) from exc


def _parse_fx_snapshot(raw: Any, field: str) -> FxRateSnapshot | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "fx_snapshot must be an object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "snapshot_id",
                "base_currency",
                "quote_currency",
                "rate",
                "source_type",
                "source_ref",
                "observed_at_utc",
                "rounding_mode",
                "currency_registry_version",
            }
        ),
        field,
    )
    rounding_raw = raw.get("rounding_mode", "ROUND_HALF_EVEN")
    if rounding_raw not in {"ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN"}:
        raise _val_err(f"{field}.rounding_mode", "literal_error", "Invalid rounding_mode.")
    rounding: RoundingMode = cast(RoundingMode, rounding_raw)
    source_type_raw = raw.get("source_type", "MANUAL_OVERRIDE")
    if source_type_raw not in {
        "PROVIDER_REFERENCE",
        "MANUAL_OVERRIDE",
        "CARD_STATEMENT",
        "CASH_EXCHANGE",
    }:
        raise _val_err(f"{field}.source_type", "literal_error", "Invalid FX source_type.")
    try:
        return FxRateSnapshot(
            snapshot_id=_parse_required_id(raw.get("snapshot_id"), f"{field}.snapshot_id"),
            base_currency=_parse_required_id(
                raw.get("base_currency"), f"{field}.base_currency", max_len=3
            ).upper(),
            quote_currency=_parse_required_id(
                raw.get("quote_currency"), f"{field}.quote_currency", max_len=3
            ).upper(),
            rate=_parse_required_id(raw.get("rate"), f"{field}.rate", max_len=64),
            source_type=source_type_raw,
            source_ref=_parse_required_id(
                raw.get("source_ref", "manual"), f"{field}.source_ref", max_len=128
            ),
            observed_at_utc=_parse_required_id(
                raw.get("observed_at_utc"), f"{field}.observed_at_utc", max_len=64
            ),
            rounding_mode=rounding,
            currency_registry_version=_parse_required_id(
                raw.get("currency_registry_version", CURRENCY_REGISTRY_VERSION),
                f"{field}.currency_registry_version",
                max_len=64,
            ),
        )
    except MoneyDomainError as exc:
        raise _val_err(field, "value_error", exc.message, blocking_reasons=[exc.code]) from exc


def _parse_dst_resolutions(raw: Any, field: str) -> dict[str, LocalTimeResolutionChoice]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "dst_resolutions must be an object.")
    result: dict[str, LocalTimeResolutionChoice] = {}
    for key, val in sorted(raw.items(), key=lambda pair: str(pair[0])):
        item_key = _parse_required_id(key, f"{field}.{key}")
        entry_field = f"{field}.{item_key}"
        if not isinstance(val, Mapping):
            raise _val_err(entry_field, "dict_type", "DST resolution entry must be an object.")
        _reject_extra_keys(val, frozenset({"ambiguous_policy", "nonexistent_policy"}), entry_field)
        amb_raw = val.get("ambiguous_policy", "REJECT")
        nonex_raw = val.get("nonexistent_policy", "REJECT")
        if not isinstance(amb_raw, str) or amb_raw not in VALID_AMBIGUOUS_POLICIES:
            raise _val_err(
                f"{entry_field}.ambiguous_policy",
                "literal_error",
                "Invalid ambiguous_policy.",
            )
        if not isinstance(nonex_raw, str) or nonex_raw not in VALID_NONEXISTENT_POLICIES:
            raise _val_err(
                f"{entry_field}.nonexistent_policy",
                "literal_error",
                "Invalid nonexistent_policy.",
            )
        result[item_key] = LocalTimeResolutionChoice(
            ambiguous_policy=cast(AmbiguousPolicy, amb_raw),
            nonexistent_policy=cast(NonexistentPolicy, nonex_raw),
        )
    return result


def map_execution_domain_error(exc: ExecutionDomainError, *, field: str) -> AppError:
    """Translate a pure B1 ExecutionDomainError into a structured API AppError."""
    if exc.code in _REPREVIEW_ERROR_CODES:
        return AppError(
            code=ErrorCode.REPREVIEW_REQUIRED,
            detail=exc.message,
            extensions={"blocking_reasons": [exc.code]},
        )
    blocking: list[str] = [exc.code]
    extra_codes = exc.details.get("blocking_reason_codes")
    if isinstance(extra_codes, list):
        for code_item in extra_codes:
            if isinstance(code_item, str) and code_item not in blocking:
                blocking.append(code_item)
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail=exc.message,
        validation_issues=({"field": field, "code": "value_error", "message": exc.message},),
        extensions={"blocking_reasons": blocking},
    )


def parse_ripple_shift_request(
    raw: Any,
    *,
    field: str = "body.request",
) -> tuple[dict[str, Any], RippleShiftRequest]:
    """Strictly parse and canonicalize a RippleShiftRequest payload."""
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "Ripple shift request must be an object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "anchor_item_id",
                "delta_minutes",
                "scope_leg_id",
                "scope_day_index",
                "scope_day_trip_id",
                "cutoff_utc",
                "dst_resolutions",
                "decisions",
            }
        ),
        field,
    )
    anchor_item_id = _parse_required_id(raw.get("anchor_item_id"), f"{field}.anchor_item_id")
    delta_minutes = _parse_strict_int(
        raw.get("delta_minutes"),
        f"{field}.delta_minutes",
        lo=-MAX_RIPPLE_DELTA_MINUTES,
        hi=MAX_RIPPLE_DELTA_MINUTES,
    )
    scope_leg_id = _parse_required_id(raw.get("scope_leg_id"), f"{field}.scope_leg_id")
    scope_day_index = _parse_strict_int(
        raw.get("scope_day_index"), f"{field}.scope_day_index", lo=1, hi=90
    )
    scope_day_trip_id = _parse_optional_id_strict(
        raw.get("scope_day_trip_id"), f"{field}.scope_day_trip_id"
    )
    cutoff_raw = raw.get("cutoff_utc")
    cutoff_utc: str | None = None
    if cutoff_raw is not None:
        try:
            _, cutoff_utc = parse_utc_instant_strict(cutoff_raw, f"{field}.cutoff_utc")
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=f"{field}.cutoff_utc") from exc

    dst_resolutions = _parse_dst_resolutions(raw.get("dst_resolutions"), f"{field}.dst_resolutions")

    decisions_raw = raw.get("decisions")
    decisions: RippleShiftDecisions | None = None
    if decisions_raw is not None:
        if not isinstance(decisions_raw, Mapping):
            raise _val_err(f"{field}.decisions", "dict_type", "decisions must be an object.")
        _reject_extra_keys(decisions_raw, frozenset({"item_actions"}), f"{field}.decisions")
        item_actions_raw = decisions_raw.get("item_actions", {})
        if not isinstance(item_actions_raw, Mapping):
            raise _val_err(
                f"{field}.decisions.item_actions",
                "dict_type",
                "item_actions must be an object.",
            )
        parsed_actions: dict[str, RippleItemDecision] = {}
        for item_k, dec_raw in sorted(item_actions_raw.items(), key=lambda pair: str(pair[0])):
            ik = _parse_required_id(item_k, f"{field}.decisions.item_actions.{item_k}")
            df = f"{field}.decisions.item_actions.{ik}"
            if not isinstance(dec_raw, Mapping):
                raise _val_err(df, "dict_type", "Decision entry must be an object.")
            _reject_extra_keys(
                dec_raw,
                frozenset({"action", "new_duration_minutes", "return_to_backup"}),
                df,
            )
            action_raw = dec_raw.get("action")
            if not isinstance(action_raw, str) or action_raw not in VALID_RIPPLE_ACTIONS:
                raise _val_err(f"{df}.action", "literal_error", "Invalid ripple item action.")
            new_dur_raw = dec_raw.get("new_duration_minutes")
            new_dur = (
                _parse_strict_int(new_dur_raw, f"{df}.new_duration_minutes", lo=1, hi=1440)
                if new_dur_raw is not None
                else None
            )
            ret_backup = _parse_strict_bool(
                dec_raw.get("return_to_backup", True), f"{df}.return_to_backup"
            )
            try:
                parsed_actions[ik] = RippleItemDecision(
                    action=cast(RippleItemActionKind, action_raw),
                    new_duration_minutes=new_dur,
                    return_to_backup=ret_backup,
                )
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=df) from exc
        decisions = RippleShiftDecisions(item_actions=parsed_actions)

    req = RippleShiftRequest(
        anchor_item_id=anchor_item_id,
        delta_minutes=delta_minutes,
        scope_leg_id=scope_leg_id,
        scope_day_index=scope_day_index,
        scope_day_trip_id=scope_day_trip_id,
        cutoff_utc=cutoff_utc,
        dst_resolutions=dst_resolutions or None,
        decisions=decisions,
    )
    return req.to_canonical_dict(), req


def parse_disruption_recovery_request(
    raw: Any,
    *,
    field: str = "body.request",
) -> tuple[dict[str, Any], DisruptionRecoveryRequest]:
    """Strictly parse and canonicalize a DisruptionRecoveryRequest payload."""
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "Disruption recovery request must be an object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "trigger",
                "scope_leg_id",
                "scope_day_index",
                "resume_after_utc",
                "scope_day_trip_id",
                "disrupted_item_id",
                "delay_minutes",
                "current_location",
                "current_location_day_trip_id",
                "dst_resolutions",
                "decisions",
            }
        ),
        field,
    )
    trigger_raw = raw.get("trigger")
    if not isinstance(trigger_raw, str) or trigger_raw not in VALID_DISRUPTION_TRIGGERS:
        raise _val_err(f"{field}.trigger", "literal_error", "Invalid disruption trigger.")
    scope_leg_id = _parse_required_id(raw.get("scope_leg_id"), f"{field}.scope_leg_id")
    scope_day_index = _parse_strict_int(
        raw.get("scope_day_index"), f"{field}.scope_day_index", lo=1, hi=90
    )
    try:
        _, resume_after_utc = parse_utc_instant_strict(
            raw.get("resume_after_utc"), f"{field}.resume_after_utc"
        )
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field=f"{field}.resume_after_utc") from exc

    scope_day_trip_id = _parse_optional_id_strict(
        raw.get("scope_day_trip_id"), f"{field}.scope_day_trip_id"
    )
    disrupted_item_id = _parse_optional_id_strict(
        raw.get("disrupted_item_id"), f"{field}.disrupted_item_id"
    )
    delay_minutes = _parse_strict_int(
        raw.get("delay_minutes", 0),
        f"{field}.delay_minutes",
        lo=0,
        hi=MAX_RIPPLE_DELTA_MINUTES,
    )
    current_location = _parse_geo_point(raw.get("current_location"), f"{field}.current_location")
    current_location_day_trip_id = _parse_optional_id_strict(
        raw.get("current_location_day_trip_id"), f"{field}.current_location_day_trip_id"
    )
    dst_resolutions = _parse_dst_resolutions(raw.get("dst_resolutions"), f"{field}.dst_resolutions")

    decisions_raw = raw.get("decisions")
    decisions: DisruptionDecisions | None = None
    if decisions_raw is not None:
        if not isinstance(decisions_raw, Mapping):
            raise _val_err(f"{field}.decisions", "dict_type", "decisions must be an object.")
        _reject_extra_keys(decisions_raw, frozenset({"item_actions"}), f"{field}.decisions")
        item_actions_raw = decisions_raw.get("item_actions", {})
        if not isinstance(item_actions_raw, Mapping):
            raise _val_err(
                f"{field}.decisions.item_actions",
                "dict_type",
                "item_actions must be an object.",
            )
        parsed_actions: dict[str, DisruptionItemDecision] = {}
        for item_k, dec_raw in sorted(item_actions_raw.items(), key=lambda pair: str(pair[0])):
            ik = _parse_required_id(item_k, f"{field}.decisions.item_actions.{item_k}")
            df = f"{field}.decisions.item_actions.{ik}"
            if not isinstance(dec_raw, Mapping):
                raise _val_err(df, "dict_type", "Decision entry must be an object.")
            _reject_extra_keys(
                dec_raw,
                frozenset(
                    {
                        "action",
                        "new_duration_minutes",
                        "return_to_backup",
                        "target_day_index",
                        "backup_place_id",
                    }
                ),
                df,
            )
            action_raw = dec_raw.get("action")
            if not isinstance(action_raw, str) or action_raw not in VALID_DISRUPTION_ACTIONS:
                raise _val_err(f"{df}.action", "literal_error", "Invalid disruption action.")
            new_dur_raw = dec_raw.get("new_duration_minutes")
            new_dur = (
                _parse_strict_int(new_dur_raw, f"{df}.new_duration_minutes", lo=1, hi=1440)
                if new_dur_raw is not None
                else None
            )
            ret_backup = _parse_strict_bool(
                dec_raw.get("return_to_backup", True), f"{df}.return_to_backup"
            )
            target_day_raw = dec_raw.get("target_day_index")
            target_day = (
                _parse_strict_int(target_day_raw, f"{df}.target_day_index", lo=1, hi=90)
                if target_day_raw is not None
                else None
            )
            backup_place_id = _parse_optional_id_strict(
                dec_raw.get("backup_place_id"), f"{df}.backup_place_id"
            )
            try:
                parsed_actions[ik] = DisruptionItemDecision(
                    action=cast(DisruptionItemActionKind, action_raw),
                    new_duration_minutes=new_dur,
                    return_to_backup=ret_backup,
                    target_day_index=target_day,
                    backup_place_id=backup_place_id,
                )
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=df) from exc
        decisions = DisruptionDecisions(item_actions=parsed_actions)

    req = DisruptionRecoveryRequest(
        trigger=cast(DisruptionTrigger, trigger_raw),
        scope_leg_id=scope_leg_id,
        scope_day_index=scope_day_index,
        resume_after_utc=resume_after_utc,
        scope_day_trip_id=scope_day_trip_id,
        disrupted_item_id=disrupted_item_id,
        delay_minutes=delay_minutes,
        current_location=current_location,
        current_location_day_trip_id=current_location_day_trip_id,
        dst_resolutions=dst_resolutions or None,
        decisions=decisions,
    )
    return req.to_canonical_dict(), req


def _parse_optional_minor_non_negative(raw: Any, field: str) -> int | None:
    if raw is None:
        return None
    try:
        val = parse_exact_minor_int(raw, field)
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field=field) from exc
    if val < 0:
        raise _val_err(
            field,
            "greater_than_equal",
            "Monetary minor-unit amount must be >= 0.",
            blocking_reasons=["INVALID_MONEY_VALUE"],
        )
    return val


def _parse_optional_currency(raw: Any, field: str) -> str | None:
    if raw is None:
        return None
    code = _parse_required_id(raw, field, max_len=3).upper()
    try:
        get_currency_spec(code)
    except MoneyDomainError as exc:
        raise _val_err(field, "value_error", exc.message, blocking_reasons=[exc.code]) from exc
    return code


def parse_transport_switch_request(
    raw: Any,
    *,
    field: str = "body.request",
) -> tuple[dict[str, Any], TransportSwitchRequest]:
    """Strictly parse and canonicalize a TransportSwitchRequest payload."""
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "Transport switch request must be an object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "from_item_id",
                "to_item_id",
                "planned_mode",
                "new_mode",
                "planned_duration_minutes",
                "new_duration_minutes",
                "planned_cost_minor",
                "planned_cost_currency",
                "planned_fx_snapshot",
                "realtime_quote_minor",
                "realtime_quote_currency",
                "realtime_quote_fx_snapshot",
                "new_cost_minor",
                "new_cost_currency",
                "new_fx_snapshot",
                "inter_leg_booking_id",
                "new_check_in_buffer_minutes",
                "apply_ripple_shift",
                "confirm_hard_booking_detach",
                "confirm_keep_needs_review",
                "dst_resolutions",
            }
        ),
        field,
    )
    from_item_id = _parse_required_id(raw.get("from_item_id"), f"{field}.from_item_id")
    to_item_id = _parse_required_id(raw.get("to_item_id"), f"{field}.to_item_id")
    planned_mode_raw = raw.get("planned_mode")
    new_mode_raw = raw.get("new_mode")
    if not isinstance(planned_mode_raw, str) or planned_mode_raw not in VALID_TRANSPORT_MODES:
        raise _val_err(f"{field}.planned_mode", "literal_error", "Invalid planned_mode.")
    if not isinstance(new_mode_raw, str) or new_mode_raw not in VALID_TRANSPORT_MODES:
        raise _val_err(f"{field}.new_mode", "literal_error", "Invalid new_mode.")

    planned_dur_raw = raw.get("planned_duration_minutes")
    planned_dur = (
        _parse_strict_int(planned_dur_raw, f"{field}.planned_duration_minutes", lo=0, hi=10_000)
        if planned_dur_raw is not None
        else None
    )
    new_dur_raw = raw.get("new_duration_minutes")
    new_dur = (
        _parse_strict_int(new_dur_raw, f"{field}.new_duration_minutes", lo=0, hi=10_000)
        if new_dur_raw is not None
        else None
    )
    buf_raw = raw.get("new_check_in_buffer_minutes")
    new_buf = (
        _parse_strict_int(buf_raw, f"{field}.new_check_in_buffer_minutes", lo=0, hi=1440)
        if buf_raw is not None
        else None
    )

    req = TransportSwitchRequest(
        from_item_id=from_item_id,
        to_item_id=to_item_id,
        planned_mode=cast(TransportMode, planned_mode_raw),
        new_mode=cast(TransportMode, new_mode_raw),
        planned_duration_minutes=planned_dur,
        new_duration_minutes=new_dur,
        planned_cost_minor=_parse_optional_minor_non_negative(
            raw.get("planned_cost_minor"), f"{field}.planned_cost_minor"
        ),
        planned_cost_currency=_parse_optional_currency(
            raw.get("planned_cost_currency"), f"{field}.planned_cost_currency"
        ),
        planned_fx_snapshot=_parse_fx_snapshot(
            raw.get("planned_fx_snapshot"), f"{field}.planned_fx_snapshot"
        ),
        realtime_quote_minor=_parse_optional_minor_non_negative(
            raw.get("realtime_quote_minor"), f"{field}.realtime_quote_minor"
        ),
        realtime_quote_currency=_parse_optional_currency(
            raw.get("realtime_quote_currency"), f"{field}.realtime_quote_currency"
        ),
        realtime_quote_fx_snapshot=_parse_fx_snapshot(
            raw.get("realtime_quote_fx_snapshot"), f"{field}.realtime_quote_fx_snapshot"
        ),
        new_cost_minor=_parse_optional_minor_non_negative(
            raw.get("new_cost_minor"), f"{field}.new_cost_minor"
        ),
        new_cost_currency=_parse_optional_currency(
            raw.get("new_cost_currency"), f"{field}.new_cost_currency"
        ),
        new_fx_snapshot=_parse_fx_snapshot(raw.get("new_fx_snapshot"), f"{field}.new_fx_snapshot"),
        inter_leg_booking_id=_parse_optional_id_strict(
            raw.get("inter_leg_booking_id"), f"{field}.inter_leg_booking_id"
        ),
        new_check_in_buffer_minutes=new_buf,
        apply_ripple_shift=_parse_strict_bool(
            raw.get("apply_ripple_shift", False), f"{field}.apply_ripple_shift"
        ),
        confirm_hard_booking_detach=_parse_strict_bool(
            raw.get("confirm_hard_booking_detach", False), f"{field}.confirm_hard_booking_detach"
        ),
        confirm_keep_needs_review=_parse_strict_bool(
            raw.get("confirm_keep_needs_review", False), f"{field}.confirm_keep_needs_review"
        ),
        dst_resolutions=(
            _parse_dst_resolutions(raw.get("dst_resolutions"), f"{field}.dst_resolutions") or None
        ),
    )
    return req.to_canonical_dict(), req


def parse_manual_travel_estimates(
    raw: Any,
    *,
    field: str = "body.manual_travel_estimates",
) -> tuple[list[dict[str, Any]], tuple[TravelEstimate, ...]]:
    """Strictly parse optional caller-supplied TravelEstimate overrides."""
    if raw is None:
        return [], ()
    if not isinstance(raw, list):
        raise _val_err(field, "list_type", "manual_travel_estimates must be a list.")
    estimates: list[TravelEstimate] = []
    for idx, entry in enumerate(raw):
        ef = f"{field}[{idx}]"
        if not isinstance(entry, Mapping):
            raise _val_err(ef, "dict_type", "TravelEstimate must be an object.")
        _reject_extra_keys(
            entry,
            frozenset(
                {
                    "from_item_id",
                    "to_item_id",
                    "mode",
                    "duration_minutes",
                    "cost_minor",
                    "cost_currency",
                    "fx_snapshot",
                    "source",
                    "backtracking_detected",
                }
            ),
            ef,
        )
        mode_raw = entry.get("mode")
        if not isinstance(mode_raw, str) or mode_raw not in VALID_TRANSPORT_MODES:
            raise _val_err(f"{ef}.mode", "literal_error", "Invalid transport mode.")
        source_raw = entry.get("source", "MANUAL_OVERRIDE")
        if not isinstance(source_raw, str) or source_raw not in VALID_TRAVEL_SOURCES:
            raise _val_err(f"{ef}.source", "literal_error", "Invalid travel estimate source.")
        dur_raw = entry.get("duration_minutes")
        dur = (
            _parse_strict_int(dur_raw, f"{ef}.duration_minutes", lo=0, hi=10_000)
            if dur_raw is not None
            else None
        )
        bt_raw = entry.get("backtracking_detected")
        bt = (
            _parse_strict_bool(bt_raw, f"{ef}.backtracking_detected")
            if bt_raw is not None
            else None
        )
        try:
            estimates.append(
                TravelEstimate(
                    from_item_id=_parse_required_id(
                        entry.get("from_item_id"), f"{ef}.from_item_id"
                    ),
                    to_item_id=_parse_required_id(entry.get("to_item_id"), f"{ef}.to_item_id"),
                    mode=cast(TransportMode, mode_raw),
                    duration_minutes=dur,
                    cost_minor=_parse_optional_minor_non_negative(
                        entry.get("cost_minor"), f"{ef}.cost_minor"
                    ),
                    cost_currency=_parse_optional_currency(
                        entry.get("cost_currency"), f"{ef}.cost_currency"
                    ),
                    fx_snapshot=_parse_fx_snapshot(entry.get("fx_snapshot"), f"{ef}.fx_snapshot"),
                    source=cast(TravelEstimateSource, source_raw),
                    backtracking_detected=bt,
                )
            )
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=ef) from exc
    ordered = tuple(sorted(estimates, key=lambda t: (t.from_item_id, t.to_item_id, t.mode)))
    return [t.to_canonical_dict() for t in ordered], ordered


def _parse_windows_list(raw: Any, field: str) -> tuple[LocalTimeWindow, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise _val_err(field, "list_type", "Time windows must be a list.")
    windows: list[LocalTimeWindow] = []
    for idx, entry in enumerate(raw):
        wf = f"{field}[{idx}]"
        if not isinstance(entry, Mapping):
            raise _val_err(wf, "dict_type", "LocalTimeWindow must be an object.")
        _reject_extra_keys(entry, frozenset({"start_minute", "end_minute"}), wf)
        try:
            windows.append(
                LocalTimeWindow(
                    start_minute=_parse_strict_int(
                        entry.get("start_minute"), f"{wf}.start_minute", lo=0, hi=1439
                    ),
                    end_minute=_parse_strict_int(
                        entry.get("end_minute"), f"{wf}.end_minute", lo=1, hi=2880
                    ),
                )
            )
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=wf) from exc
    return tuple(sorted(windows, key=lambda w: (w.start_minute, w.end_minute)))


def parse_manual_place_availabilities(
    raw: Any,
    *,
    field: str = "body.manual_place_availabilities",
) -> tuple[list[dict[str, Any]], tuple[PlaceAvailability, ...]]:
    """Strictly parse optional caller-supplied PlaceAvailability snapshots."""
    if raw is None:
        return [], ()
    if not isinstance(raw, list):
        raise _val_err(field, "list_type", "manual_place_availabilities must be a list.")
    items: list[PlaceAvailability] = []
    for idx, entry in enumerate(raw):
        ef = f"{field}[{idx}]"
        if not isinstance(entry, Mapping):
            raise _val_err(ef, "dict_type", "PlaceAvailability must be an object.")
        _reject_extra_keys(
            entry,
            frozenset(
                {
                    "place_id",
                    "local_date",
                    "status",
                    "opening_windows",
                    "previous_day_overnight_windows",
                    "peak_windows",
                    "location",
                    "is_meal_venue",
                    "indoor_suitable",
                }
            ),
            ef,
        )
        status_raw = entry.get("status")
        if not isinstance(status_raw, str) or status_raw not in VALID_AVAILABILITY_STATUSES:
            raise _val_err(f"{ef}.status", "literal_error", "Invalid availability status.")
        try:
            items.append(
                PlaceAvailability(
                    place_id=_parse_required_id(entry.get("place_id"), f"{ef}.place_id"),
                    local_date=parse_iso_date_strict(
                        entry.get("local_date"), f"{ef}.local_date"
                    ).isoformat(),
                    status=cast(PlaceAvailabilityStatus, status_raw),
                    opening_windows=_parse_windows_list(
                        entry.get("opening_windows"), f"{ef}.opening_windows"
                    ),
                    previous_day_overnight_windows=_parse_windows_list(
                        entry.get("previous_day_overnight_windows"),
                        f"{ef}.previous_day_overnight_windows",
                    ),
                    peak_windows=_parse_windows_list(
                        entry.get("peak_windows"), f"{ef}.peak_windows"
                    ),
                    location=_parse_geo_point(entry.get("location"), f"{ef}.location"),
                    is_meal_venue=_parse_strict_bool(
                        entry.get("is_meal_venue", False), f"{ef}.is_meal_venue"
                    ),
                    indoor_suitable=_parse_strict_bool(
                        entry.get("indoor_suitable", True), f"{ef}.indoor_suitable"
                    ),
                )
            )
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=ef) from exc
    ordered = tuple(sorted(items, key=lambda p: (p.place_id, p.local_date)))
    return [p.to_canonical_dict() for p in ordered], ordered


def parse_manual_opening_overrides(
    raw: Any,
    *,
    field: str = "body.manual_opening_overrides",
) -> tuple[list[dict[str, Any]], tuple[PlaceOpeningOverride, ...]]:
    """Strictly parse optional caller-supplied PlaceOpeningOverride records."""
    if raw is None:
        return [], ()
    if not isinstance(raw, list):
        raise _val_err(field, "list_type", "manual_opening_overrides must be a list.")
    items: list[PlaceOpeningOverride] = []
    for idx, entry in enumerate(raw):
        ef = f"{field}[{idx}]"
        if not isinstance(entry, Mapping):
            raise _val_err(ef, "dict_type", "PlaceOpeningOverride must be an object.")
        _reject_extra_keys(
            entry,
            frozenset({"place_id", "local_date", "reason", "is_closed", "windows"}),
            ef,
        )
        local_date_raw = entry.get("local_date")
        if local_date_raw != "*":
            try:
                local_date_str = parse_iso_date_strict(
                    local_date_raw, f"{ef}.local_date"
                ).isoformat()
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{ef}.local_date") from exc
        else:
            local_date_str = "*"
        try:
            items.append(
                PlaceOpeningOverride(
                    place_id=_parse_required_id(entry.get("place_id"), f"{ef}.place_id"),
                    local_date=local_date_str,
                    reason=_parse_required_id(entry.get("reason"), f"{ef}.reason", max_len=240),
                    is_closed=_parse_strict_bool(entry.get("is_closed", False), f"{ef}.is_closed"),
                    windows=_parse_windows_list(entry.get("windows"), f"{ef}.windows"),
                )
            )
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=ef) from exc
    ordered = tuple(sorted(items, key=lambda o: (o.place_id, o.local_date, o.reason)))
    return [o.to_canonical_dict() for o in ordered], ordered


def _parse_dismissal_entry(raw_entry: str) -> WarningDismissal | None:
    """Decode a stored dismissal string (`fp|code|hash`) into a B1 WarningDismissal."""
    parts = raw_entry.split("|")
    if len(parts) != 3 or any(not p.strip() for p in parts):
        return None
    try:
        return WarningDismissal(
            finding_fingerprint=parts[0].strip(),
            finding_code=parts[1].strip(),
            input_revision_hash=parts[2].strip(),
        )
    except ExecutionDomainError:
        return None


def _parse_weekly_hours_range(
    raw_val: str,
) -> tuple[PlaceAvailabilityStatus, tuple[LocalTimeWindow, ...]]:
    cleaned = raw_val.strip().lower()
    if cleaned in {"closed", "off"}:
        return "KNOWN_CLOSED_REGULAR", ()
    if cleaned in {"24h", "24/7", "00:00-24:00"}:
        return "KNOWN_OPEN", (LocalTimeWindow(0, 1440),)
    windows: list[LocalTimeWindow] = []
    for segment in raw_val.split(","):
        match = _WEEKLY_RANGE_RE.fullmatch(segment)
        if match is None:
            return "UNKNOWN", ()
        sh, sm, eh, em = (
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
        )
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        if start_min >= 1440 or end_min > 1440:
            return "UNKNOWN", ()
        if end_min <= start_min:
            end_min += 1440
        windows.append(LocalTimeWindow(start_min, end_min))
    if not windows:
        return "UNKNOWN", ()
    return "KNOWN_OPEN", tuple(sorted(windows, key=lambda w: (w.start_minute, w.end_minute)))


def _place_geo_point(place: StoredPlace | None) -> GeoPoint | None:
    if place is None or place.latitude is None or place.longitude is None:
        return None
    lat_str = _format_coord_canonical(place.latitude)
    lon_str = _format_coord_canonical(place.longitude)
    if lat_str is None or lon_str is None:
        return None
    try:
        return GeoPoint(lat=lat_str, lon=lon_str)
    except ExecutionDomainError:
        return None


def _extract_place_availability(
    place: StoredPlace,
    *,
    local_date_str: str,
) -> PlaceAvailability | None:
    """Derive PlaceAvailability strictly from real StoredPlace metadata (never fabricating)."""
    oh = place.opening_hours
    loc = _place_geo_point(place)
    is_meal_venue = place.category.lower() in {
        "restaurant",
        "cafe",
        "food",
        "dining",
        "bakery",
        "bar",
    }
    peak_windows: tuple[LocalTimeWindow, ...] = ()
    if isinstance(place.peak_hours, Mapping):
        raw_pw = place.peak_hours.get("windows")
        if isinstance(raw_pw, list):
            parsed_pw: list[LocalTimeWindow] = []
            for item in raw_pw:
                if (
                    isinstance(item, Mapping)
                    and isinstance(item.get("start_minute"), int)
                    and isinstance(item.get("end_minute"), int)
                ):
                    try:
                        parsed_pw.append(
                            LocalTimeWindow(int(item["start_minute"]), int(item["end_minute"]))
                        )
                    except ExecutionDomainError:
                        continue
            peak_windows = tuple(sorted(parsed_pw, key=lambda w: (w.start_minute, w.end_minute)))

    if oh is None:
        return None
    if oh.get("is_24_7") is True:
        return PlaceAvailability(
            place_id=str(place.id),
            local_date=local_date_str,
            status="KNOWN_OPEN",
            opening_windows=(LocalTimeWindow(0, 1440),),
            peak_windows=peak_windows,
            location=loc,
            is_meal_venue=is_meal_venue,
            indoor_suitable=True,
        )
    weekly = oh.get("weekly")
    if isinstance(weekly, Mapping):
        d_obj = date.fromisoformat(local_date_str)
        day_key = _WEEKDAY_NAMES[d_obj.weekday()]
        day_val = weekly.get(day_key)
        if isinstance(day_val, str):
            status, windows = _parse_weekly_hours_range(day_val)
            prev_overnight: tuple[LocalTimeWindow, ...] = ()
            prev_key = _WEEKDAY_NAMES[(d_obj.weekday() - 1) % 7]
            prev_val = weekly.get(prev_key)
            if isinstance(prev_val, str):
                prev_status, prev_wins = _parse_weekly_hours_range(prev_val)
                if prev_status == "KNOWN_OPEN":
                    prev_overnight = tuple(w for w in prev_wins if w.end_minute > 1440)
            if status != "UNKNOWN":
                return PlaceAvailability(
                    place_id=str(place.id),
                    local_date=local_date_str,
                    status=status,
                    opening_windows=windows,
                    previous_day_overnight_windows=prev_overnight,
                    peak_windows=peak_windows,
                    location=loc,
                    is_meal_venue=is_meal_venue,
                    indoor_suitable=True,
                )
    return None


def _extract_wishlist_opening_overrides(
    wishlist_items: Sequence[StoredTripWishlistItem],
) -> list[PlaceOpeningOverride]:
    overrides: list[PlaceOpeningOverride] = []
    for wl in wishlist_items:
        if wl.deleted_at is not None or not isinstance(wl.opening_hours_override, Mapping):
            continue
        ov = wl.opening_hours_override
        if "is_closed" not in ov and "windows" not in ov:
            continue
        reason_raw = ov.get("reason") or ov.get("note") or "trip_wishlist_override"
        reason = str(reason_raw).strip() or "trip_wishlist_override"
        is_closed = bool(ov.get("is_closed", False))
        local_date_str = str(ov.get("local_date", "*")).strip() or "*"
        windows: list[LocalTimeWindow] = []
        raw_wins = ov.get("windows")
        if isinstance(raw_wins, list):
            for w in raw_wins:
                if (
                    isinstance(w, Mapping)
                    and isinstance(w.get("start_minute"), int)
                    and isinstance(w.get("end_minute"), int)
                ):
                    try:
                        windows.append(
                            LocalTimeWindow(int(w["start_minute"]), int(w["end_minute"]))
                        )
                    except ExecutionDomainError:
                        continue
        if not is_closed and not windows:
            continue
        try:
            overrides.append(
                PlaceOpeningOverride(
                    place_id=str(wl.place_id),
                    local_date=local_date_str,
                    reason=reason,
                    is_closed=is_closed,
                    windows=tuple(sorted(windows, key=lambda w: (w.start_minute, w.end_minute))),
                )
            )
        except ExecutionDomainError:
            continue
    return overrides


def validate_day_trip_scope_for_plan(
    *,
    plan: StoredTripPlan,
    leg_key: str,
    day_index: int,
    day_trip_key: str | None,
    field_prefix: str = "body.payload",
    day_trip_field: str = "day_trip_key",
    error_code: str = "CROSS_SCOPE_REFERENCE",
) -> StoredDayTripDestination | None:
    """Validate that a referenced DayTrip belongs to `leg_key` and is scheduled on `day_index`."""
    if day_trip_key is None:
        return None
    dt_map = {dt.day_trip_key: dt for dt in plan.day_trips}
    dt = dt_map.get(day_trip_key)
    if dt is None or dt.base_leg_key != leg_key:
        raise _val_err(
            f"{field_prefix}.{day_trip_field}",
            "value_error",
            f"{day_trip_field} '{day_trip_key}' does not belong to leg '{leg_key}'.",
            blocking_reasons=[error_code],
        )
    if dt.scheduled_day is None:
        reasons = (
            [error_code, "DAY_TRIP_UNSCHEDULED"]
            if error_code != "DAY_TRIP_UNSCHEDULED"
            else ["DAY_TRIP_UNSCHEDULED"]
        )
        raise _val_err(
            f"{field_prefix}.{day_trip_field}",
            "value_error",
            f"Day-Trip '{day_trip_key}' is not scheduled on any day in TripPlan.",
            blocking_reasons=reasons,
        )
    if day_index != dt.scheduled_day:
        reasons = (
            [error_code, "DAY_TRIP_DAY_MISMATCH"]
            if error_code != "DAY_TRIP_DAY_MISMATCH"
            else ["DAY_TRIP_DAY_MISMATCH"]
        )
        raise _val_err(
            f"{field_prefix}.{day_trip_field}",
            "value_error",
            (
                f"day_index={day_index} does not match Day-Trip '{day_trip_key}' "
                f"scheduled_day={dt.scheduled_day}."
            ),
            blocking_reasons=reasons,
        )
    return dt


@dataclass(frozen=True, slots=True)
class DayTripReturnWindowViolation:
    """Authoritative server violation when a proposed Day-Trip item exceeds its return cutoff."""

    item_key: str
    day_trip_key: str
    leg_timezone: str
    cutoff_minute: int
    cutoff_hhmm: str
    start_sec: int
    end_sec: int
    cutoff_source_id: str = ""
    cutoff_utc: datetime | None = None


CutoffUnresolvedReason = Literal[
    "AMBIGUOUS_LOCAL_TIME",
    "NONEXISTENT_LOCAL_TIME",
    "UNRESOLVED_TZDB_DRIFT",
]

_MAX_DST_GAP_SHIFT = timedelta(hours=2)


@dataclass(frozen=True, slots=True)
class DayTripCutoffUnresolved:
    """Fail-closed record when a Day-Trip/outgoing-transit cutoff requires DST/TZDB review."""

    item_key: str
    day_trip_key: str
    source_item_id: str
    dst_status: CutoffUnresolvedReason
    cutoff_minute: int
    cutoff_hhmm: str
    leg_timezone: str
    reference_date: date


@dataclass(frozen=True, slots=True)
class ResolvedDayTripCutoff:
    """Authoritative resolved UTC cutoff for a Day-Trip or same-day outgoing transit."""

    source_item_id: str
    cutoff_minute: int
    cutoff_hhmm: str
    cutoff_utc: datetime
    leg_timezone: str


def _collect_day_trip_cutoff_specs(
    *,
    plan: StoredTripPlan,
    day_trip: StoredDayTripDestination | None,
) -> tuple[tuple[str, Literal["FIXED_LOCAL", "FIXED_INSTANT"], int, int], ...]:
    """Return `(source_item_id, expected_basis, day_index, cutoff_minute)` cutoff sources."""
    if day_trip is None or day_trip.scheduled_day is None:
        return ()
    specs: list[tuple[str, Literal["FIXED_LOCAL", "FIXED_INSTANT"], int, int]] = []
    if day_trip.return_minute_of_day is not None:
        specs.append(
            (
                f"day_trip:{day_trip.day_trip_key}",
                "FIXED_LOCAL",
                day_trip.scheduled_day,
                day_trip.return_minute_of_day,
            )
        )
    for tr in sorted(plan.inter_leg_transits, key=lambda t: t.transit_key):
        if (
            tr.from_leg_key == day_trip.base_leg_key
            and tr.departure_day == day_trip.scheduled_day
            and tr.departure_minute_of_day is not None
        ):
            specs.append(
                (
                    f"transit:{tr.transit_key}",
                    "FIXED_INSTANT",
                    tr.departure_day,
                    tr.departure_minute_of_day,
                )
            )
    return tuple(specs)


def day_trip_return_cutoff_minute(
    *,
    plan: StoredTripPlan,
    day_trip: StoredDayTripDestination | None,
) -> int | None:
    """Return the strictest minute-of-day cutoff for a scheduled Day-Trip (`AC-04.17`)."""
    specs = _collect_day_trip_cutoff_specs(plan=plan, day_trip=day_trip)
    return min(spec[3] for spec in specs) if specs else None


def compute_local_window_seconds(
    *,
    leg_timezone: str,
    start_utc: datetime | None,
    end_utc: datetime | None,
    local_time_obj: time | None,
    duration_minutes: int,
    start_min_fallback: int = 0,
    end_min_fallback: int = 0,
    reference_date: date | None = None,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[int, int]:
    """Compute actual local `(start_sec, end_sec)` in `leg_timezone` relative to `reference_date`.

    Preserves exact `HH:MM:SS` precision and calendar-day offsets without fabricating wall-clock
    endpoints from elapsed duration across DST transitions.
    """
    if start_utc is not None and end_utc is not None:
        tz_info = tz_provider.get_tzinfo(leg_timezone)
        s_local = start_utc.astimezone(tz_info)
        e_local = end_utc.astimezone(tz_info)
        ref = reference_date if reference_date is not None else s_local.date()
        start_day_diff = (s_local.date() - ref).days
        end_day_diff = (e_local.date() - ref).days
        start_sec = (
            start_day_diff * 86400 + s_local.hour * 3600 + s_local.minute * 60 + s_local.second
        )
        end_sec = end_day_diff * 86400 + e_local.hour * 3600 + e_local.minute * 60 + e_local.second
        return start_sec, end_sec
    if local_time_obj is not None:
        start_sec = local_time_obj.hour * 3600 + local_time_obj.minute * 60 + local_time_obj.second
        return start_sec, start_sec + duration_minutes * 60
    return start_min_fallback * 60, end_min_fallback * 60


def _parse_self_consistent_materialized_event(
    ev: StoredMaterializedEvent,
) -> tuple[date, time, datetime, int] | None:
    """Validate wall-clock/offset/UTC/policy self-consistency of a StoredMaterializedEvent."""
    if (
        ev.local_date is None
        or ev.local_time is None
        or ev.utc_instant is None
        or ev.offset_at_confirmation_seconds is None
        or isinstance(ev.offset_at_confirmation_seconds, bool)
    ):
        return None
    if ev.disambiguation is not None and ev.nonexistent_policy is not None:
        return None
    if ev.disambiguation == "REJECT" or ev.nonexistent_policy == "REJECT":
        return None
    if ev.fold is not None and ev.fold not in (0, 1):
        return None
    if ev.disambiguation == "EARLIER" and ev.fold not in (None, 0):
        return None
    if ev.disambiguation == "LATER" and ev.fold not in (None, 1):
        return None
    if ev.nonexistent_policy is not None and ev.fold not in (None, 0):
        return None
    offset_sec = ev.offset_at_confirmation_seconds
    if not (-64800 <= offset_sec <= 64800):
        return None
    try:
        ev_date = parse_iso_date_strict(ev.local_date, "local_date")
        ev_time, _ = parse_local_time_strict(ev.local_time, "local_time")
        ev_utc, _ = parse_utc_instant_strict(ev.utc_instant, "utc_instant")
    except ExecutionDomainError:
        return None
    expected_utc = datetime.combine(
        ev_date, ev_time, tzinfo=timezone(timedelta(seconds=offset_sec))
    ).astimezone(UTC)
    if expected_utc != ev_utc:
        return None
    return ev_date, ev_time, ev_utc, offset_sec


def _resolve_single_cutoff_source_utc(
    *,
    source_item_id: str,
    expected_basis: Literal["FIXED_LOCAL", "FIXED_INSTANT"],
    expected_day_index: int,
    reference_date: date,
    cutoff_minute: int,
    leg_timezone: str,
    persisted_event: StoredMaterializedEvent | None,
    tz_provider: TzProvider,
) -> tuple[datetime | None, CutoffUnresolvedReason | None]:
    """Resolve one cutoff source using confirmed persisted provenance or fail closed on DST/TZDB.

    Never silently guesses `LATER`, `EARLIER`, `NEXT_VALID`, or `SHIFT_FORWARD` when a local
    cutoff falls inside a DST fold or gap without a validated, non-stale persisted resolution,
    and preserves validated `FIXED_INSTANT` UTC authority across TZDB updates (including gap-
    resolved departures whose raw wall time later becomes unambiguous), failing closed whenever
    drifted `FIXED_INSTANT` provenance cannot safely establish the bound.
    """
    hh, mm = divmod(cutoff_minute, 60)
    raw_time = time(hh, mm, 0)
    raw_naive = datetime.combine(reference_date, raw_time)
    probe = probe_local_time(reference_date, raw_time, leg_timezone, tz_provider=tz_provider)

    ev = persisted_event
    ev_common_ok = (
        ev is not None
        and ev.time_basis == expected_basis
        and ev.day_index in (None, expected_day_index)
        and ev.iana_timezone == leg_timezone
    )
    parsed_ev = (
        _parse_self_consistent_materialized_event(ev) if ev_common_ok and ev is not None else None
    )

    if (
        expected_basis == "FIXED_INSTANT"
        and ev is not None
        and ev.tzdb_version != tz_provider.tzdb_version
    ):
        if parsed_ev is not None:
            ev_date, ev_time, ev_utc, _ = parsed_ev
            ev_naive = datetime.combine(ev_date, ev_time)
            delta = ev_naive - raw_naive
            if (ev.nonexistent_policy is None and delta == timedelta(0)) or (
                ev.nonexistent_policy in ("NEXT_VALID", "SHIFT_FORWARD")
                and timedelta(0) <= delta <= _MAX_DST_GAP_SHIFT
            ):
                return ev_utc, None
        drift_reason: CutoffUnresolvedReason = (
            probe.status if probe.status != "UNAMBIGUOUS" else "UNRESOLVED_TZDB_DRIFT"
        )
        return None, drift_reason

    if probe.status == "UNAMBIGUOUS":
        cand = probe.candidates[0]
        if (
            expected_basis == "FIXED_INSTANT"
            and ev is not None
            and ev.tzdb_version == tz_provider.tzdb_version
            and ev.local_date == reference_date.isoformat()
            and ev.local_time == raw_time.isoformat()
            and ev.iana_timezone == leg_timezone
            and ev.day_index in (None, expected_day_index)
            and (
                parsed_ev is None
                or parsed_ev[2] != cand.utc_instant
                or parsed_ev[3] != cand.offset_seconds
            )
        ):
            return None, "UNRESOLVED_TZDB_DRIFT"
        return cand.utc_instant, None

    if probe.status == "AMBIGUOUS_LOCAL_TIME":
        if (
            ev_common_ok
            and ev is not None
            and parsed_ev is not None
            and ev.tzdb_version == tz_provider.tzdb_version
            and ev.nonexistent_policy is None
            and parsed_ev[0] == reference_date
            and parsed_ev[1] == raw_time
            and len(probe.candidates) == 2
        ):
            _, _, ev_utc, ev_offset = parsed_ev
            earlier, later = probe.candidates[0], probe.candidates[1]
            if (
                ev.disambiguation in (None, "EARLIER")
                and ev.fold in (None, earlier.fold)
                and ev_offset == earlier.offset_seconds
                and ev_utc == earlier.utc_instant
            ):
                return earlier.utc_instant, None
            if (
                ev.disambiguation in (None, "LATER")
                and ev.fold in (None, later.fold)
                and ev_offset == later.offset_seconds
                and ev_utc == later.utc_instant
            ):
                return later.utc_instant, None
        return None, "AMBIGUOUS_LOCAL_TIME"

    # NONEXISTENT_LOCAL_TIME (spring-forward gap)
    if (
        ev_common_ok
        and ev is not None
        and parsed_ev is not None
        and ev.tzdb_version == tz_provider.tzdb_version
        and ev.nonexistent_policy in ("NEXT_VALID", "SHIFT_FORWARD")
    ):
        ev_date, ev_time, ev_utc, ev_offset = parsed_ev
        gap_cand = (
            probe.next_valid_after_gap
            if ev.nonexistent_policy == "NEXT_VALID"
            else probe.shifted_after_gap
        )
        if (
            gap_cand is not None
            and ev_date == gap_cand.local_date
            and ev_time == gap_cand.local_time
            and ev_offset == gap_cand.offset_seconds
            and ev.fold in (None, gap_cand.fold)
            and ev_utc == gap_cand.utc_instant
        ):
            return gap_cand.utc_instant, None
    return None, "NONEXISTENT_LOCAL_TIME"


def resolve_day_trip_cutoffs_utc(
    *,
    plan: StoredTripPlan,
    day_trip: StoredDayTripDestination | None,
    reference_date: date,
    leg_timezone: str,
    item_key: str = "",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[ResolvedDayTripCutoff | None, tuple[DayTripCutoffUnresolved, ...]]:
    """Resolve all applicable Day-Trip/outgoing-transit cutoffs to the strictest UTC instant.

    Honors validated persisted `plan.materialized_events` resolutions (`EARLIER`/`LATER`,
    `NEXT_VALID`/`SHIFT_FORWARD`, `FIXED_LOCAL` vs `FIXED_INSTANT` authority) and fails closed
    whenever any applicable cutoff is ambiguous or nonexistent without a valid confirmed choice.
    """
    specs = _collect_day_trip_cutoff_specs(plan=plan, day_trip=day_trip)
    if not specs or day_trip is None:
        return None, ()

    mat_by_id = {ev.item_id: ev for ev in plan.materialized_events}
    resolved_list: list[ResolvedDayTripCutoff] = []
    unresolved_list: list[DayTripCutoffUnresolved] = []

    for src_id, exp_basis, exp_day, cut_min in specs:
        hh, mm = divmod(cut_min, 60)
        hhmm = f"{hh:02d}:{mm:02d}"
        cut_utc, dst_err = _resolve_single_cutoff_source_utc(
            source_item_id=src_id,
            expected_basis=exp_basis,
            expected_day_index=exp_day,
            reference_date=reference_date,
            cutoff_minute=cut_min,
            leg_timezone=leg_timezone,
            persisted_event=mat_by_id.get(src_id),
            tz_provider=tz_provider,
        )
        if dst_err is not None or cut_utc is None:
            unresolved_list.append(
                DayTripCutoffUnresolved(
                    item_key=item_key,
                    day_trip_key=day_trip.day_trip_key,
                    source_item_id=src_id,
                    dst_status=dst_err or "AMBIGUOUS_LOCAL_TIME",
                    cutoff_minute=cut_min,
                    cutoff_hhmm=hhmm,
                    leg_timezone=leg_timezone,
                    reference_date=reference_date,
                )
            )
        else:
            local_cut = cut_utc.astimezone(tz_provider.get_tzinfo(leg_timezone))
            eff_cut_min = local_cut.hour * 60 + local_cut.minute
            eff_hhmm = f"{local_cut.hour:02d}:{local_cut.minute:02d}"
            resolved_list.append(
                ResolvedDayTripCutoff(
                    source_item_id=src_id,
                    cutoff_minute=eff_cut_min,
                    cutoff_hhmm=eff_hhmm,
                    cutoff_utc=cut_utc,
                    leg_timezone=leg_timezone,
                )
            )

    if unresolved_list:
        return None, tuple(
            sorted(unresolved_list, key=lambda u: (u.item_key, u.source_item_id, u.dst_status))
        )

    strictest = min(resolved_list, key=lambda c: (c.cutoff_utc, c.source_item_id))
    return strictest, ()


def evaluate_day_trip_return_window(
    *,
    plan: StoredTripPlan | None = None,
    day_trip: StoredDayTripDestination | None = None,
    cutoff_minute: int | None = None,
    leg_timezone: str,
    start_utc: datetime | None,
    end_utc: datetime | None,
    local_time_obj: time | None,
    duration_minutes: int,
    start_min_fallback: int = 0,
    end_min_fallback: int = 0,
    reference_date: date | None = None,
    item_key: str = "",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[bool, tuple[DayTripCutoffUnresolved, ...], int, int, ResolvedDayTripCutoff | None]:
    """Evaluate whether an interval exceeds its Day-Trip/outgoing-transit return cutoff.

    For dated/instant intervals (`start_utc` and `end_utc` known), resolves all applicable cutoff
    sources on `reference_date` in `leg_timezone` using confirmed `plan.materialized_events`
    provenance (failing closed on unresolved DST folds/gaps) and compares exact UTC instants.
    For dateless `RELATIVE_DAY` intervals, compares exact local seconds without fabricating UTC.
    Returns `(exceeded, unresolved_cutoffs, local_start_sec, local_end_sec, strictest_cutoff)`.
    """
    start_sec, end_sec = compute_local_window_seconds(
        leg_timezone=leg_timezone,
        start_utc=start_utc,
        end_utc=end_utc,
        local_time_obj=local_time_obj,
        duration_minutes=duration_minutes,
        start_min_fallback=start_min_fallback,
        end_min_fallback=end_min_fallback,
        reference_date=reference_date,
        tz_provider=tz_provider,
    )
    if start_utc is not None and end_utc is not None:
        tz_info = tz_provider.get_tzinfo(leg_timezone)
        ref = reference_date if reference_date is not None else start_utc.astimezone(tz_info).date()
        if plan is not None and day_trip is not None:
            strictest, unresolved = resolve_day_trip_cutoffs_utc(
                plan=plan,
                day_trip=day_trip,
                reference_date=ref,
                leg_timezone=leg_timezone,
                item_key=item_key,
                tz_provider=tz_provider,
            )
            if unresolved:
                return False, unresolved, start_sec, end_sec, None
            if strictest is None:
                return False, (), start_sec, end_sec, None
            return (
                (start_utc > strictest.cutoff_utc or end_utc > strictest.cutoff_utc),
                (),
                start_sec,
                end_sec,
                strictest,
            )
        if cutoff_minute is None:
            return False, (), start_sec, end_sec, None
        hh, mm = divmod(cutoff_minute, 60)
        hhmm = f"{hh:02d}:{mm:02d}"
        cut_utc, dst_err = _resolve_single_cutoff_source_utc(
            source_item_id="day_trip:cutoff",
            expected_basis="FIXED_LOCAL",
            expected_day_index=1,
            reference_date=ref,
            cutoff_minute=cutoff_minute,
            leg_timezone=leg_timezone,
            persisted_event=None,
            tz_provider=tz_provider,
        )
        if dst_err is not None or cut_utc is None:
            return (
                False,
                (
                    DayTripCutoffUnresolved(
                        item_key=item_key,
                        day_trip_key="",
                        source_item_id="day_trip:cutoff",
                        dst_status=dst_err or "AMBIGUOUS_LOCAL_TIME",
                        cutoff_minute=cutoff_minute,
                        cutoff_hhmm=hhmm,
                        leg_timezone=leg_timezone,
                        reference_date=ref,
                    ),
                ),
                start_sec,
                end_sec,
                None,
            )
        strict_single = ResolvedDayTripCutoff(
            source_item_id="day_trip:cutoff",
            cutoff_minute=cutoff_minute,
            cutoff_hhmm=hhmm,
            cutoff_utc=cut_utc,
            leg_timezone=leg_timezone,
        )
        return (
            (start_utc > cut_utc or end_utc > cut_utc),
            (),
            start_sec,
            end_sec,
            strict_single,
        )

    eff_min = (
        day_trip_return_cutoff_minute(plan=plan, day_trip=day_trip)
        if (plan is not None and day_trip is not None)
        else cutoff_minute
    )
    if eff_min is None:
        return False, (), start_sec, end_sec, None
    cutoff_sec = eff_min * 60
    return (start_sec > cutoff_sec or end_sec > cutoff_sec), (), start_sec, end_sec, None


def find_day_trip_return_window_violations(
    *,
    trip: Trip,
    plan: StoredTripPlan,
    existing_items: Sequence[StoredScheduleItem],
    before_context: ExecutionScheduleContext,
    proposed_context: ExecutionScheduleContext,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[tuple[DayTripReturnWindowViolation, ...], tuple[DayTripCutoffUnresolved, ...]]:
    """Detect proposed execution items violating or hitting an unresolved Day-Trip cutoff."""
    dt_by_key = {dt.day_trip_key: dt for dt in plan.day_trips}
    leg_by_key = {lg.leg_key: lg for lg in plan.legs}
    existing_by_key = {it.item_key: it for it in existing_items if it.deleted_at is None}
    before_by_key = {it.item_id: it for it in before_context.items}
    before_bk_by_key = {bk.booking_id: bk for bk in before_context.bookings}
    proposed_bk_by_key = {bk.booking_id: bk for bk in proposed_context.bookings}

    violations: list[DayTripReturnWindowViolation] = []
    unresolved_all: list[DayTripCutoffUnresolved] = []
    for b1 in proposed_context.items:
        if b1.schedule_status == "UNSCHEDULED" or b1.execution_status == "SKIPPED":
            continue
        existing = existing_by_key.get(b1.item_id)
        if existing is None or existing.day_trip_key is None:
            continue
        # DEFER_TO_DAY moves an item off its Day-Trip (apply_b1_context clears day_trip_key).
        if b1.day_index != existing.day_index:
            continue

        before_b1 = before_by_key.get(b1.item_id)
        timing_or_active_changed = before_b1 is None or (
            b1.day_index != before_b1.day_index
            or b1.time_basis != before_b1.time_basis
            or b1.local_date != before_b1.local_date
            or b1.local_time != before_b1.local_time
            or b1.start_utc != before_b1.start_utc
            or b1.end_utc != before_b1.end_utc
            or b1.duration_minutes != before_b1.duration_minutes
            or b1.iana_timezone != before_b1.iana_timezone
            or b1.fold != before_b1.fold
            or before_b1.schedule_status == "UNSCHEDULED"
            or before_b1.execution_status == "SKIPPED"
        )
        if not timing_or_active_changed:
            continue

        dt = dt_by_key.get(existing.day_trip_key)
        cutoff_minute = day_trip_return_cutoff_minute(plan=plan, day_trip=dt)
        if dt is None or cutoff_minute is None:
            continue
        leg = leg_by_key.get(dt.base_leg_key)
        leg_timezone = leg.timezone if leg is not None else b1.iana_timezone

        resolved = resolve_execution_item(
            b1, booking_by_id=proposed_bk_by_key, tz_provider=tz_provider
        )
        ref_date: date | None = None
        if trip.start_at_utc is not None and dt.scheduled_day is not None:
            start_tz_name = trip.start_timezone or (
                plan.legs[0].timezone if plan.legs else leg_timezone
            )
            trip_start_local = trip.start_at_utc.astimezone(
                tz_provider.get_tzinfo(start_tz_name)
            ).date()
            ref_date = trip_start_local + timedelta(days=dt.scheduled_day - 1)
        elif before_b1 is not None:
            before_res = resolve_execution_item(
                before_b1, booking_by_id=before_bk_by_key, tz_provider=tz_provider
            )
            if before_res.start_utc is not None:
                ref_date = before_res.start_utc.astimezone(
                    tz_provider.get_tzinfo(leg_timezone)
                ).date()
            elif existing.local_date is not None:
                ref_date = existing.local_date
        elif existing.local_date is not None:
            ref_date = existing.local_date

        lt_obj: time | None = None
        if b1.local_time is not None:
            lt_obj = parse_local_time_strict(b1.local_time, "local_time")[0]
        elif resolved.local_start_second is not None:
            h, rem = divmod(resolved.local_start_second, 3600)
            m, s = divmod(rem, 60)
            if 0 <= h <= 23:
                lt_obj = time(h, m, s)

        exceeded, unresolved, start_sec, end_sec, strictest = evaluate_day_trip_return_window(
            plan=plan,
            day_trip=dt,
            leg_timezone=leg_timezone,
            start_utc=resolved.start_utc,
            end_utc=resolved.end_utc,
            local_time_obj=lt_obj,
            duration_minutes=b1.duration_minutes,
            start_min_fallback=existing.start_minute,
            end_min_fallback=existing.end_minute,
            reference_date=ref_date,
            item_key=b1.item_id,
            tz_provider=tz_provider,
        )
        if unresolved:
            unresolved_all.extend(unresolved)
            continue
        if exceeded:
            eff_min = strictest.cutoff_minute if strictest is not None else cutoff_minute
            hh, mm = divmod(eff_min, 60)
            violations.append(
                DayTripReturnWindowViolation(
                    item_key=b1.item_id,
                    day_trip_key=dt.day_trip_key,
                    leg_timezone=leg_timezone,
                    cutoff_minute=eff_min,
                    cutoff_hhmm=f"{hh:02d}:{mm:02d}",
                    start_sec=start_sec,
                    end_sec=end_sec,
                    cutoff_source_id=(
                        strictest.source_item_id
                        if strictest is not None
                        else f"day_trip:{dt.day_trip_key}"
                    ),
                    cutoff_utc=strictest.cutoff_utc if strictest is not None else None,
                )
            )

    return (
        tuple(sorted(violations, key=lambda v: (v.item_key, v.day_trip_key))),
        tuple(sorted(unresolved_all, key=lambda u: (u.item_key, u.source_item_id, u.dst_status))),
    )


@overload
def apply_day_trip_return_window_to_preview(
    preview: RippleShiftPreview,
    violations: Sequence[DayTripReturnWindowViolation],
    unresolved: Sequence[DayTripCutoffUnresolved] = (),
) -> RippleShiftPreview: ...


@overload
def apply_day_trip_return_window_to_preview(
    preview: DisruptionRecoveryPreview,
    violations: Sequence[DayTripReturnWindowViolation],
    unresolved: Sequence[DayTripCutoffUnresolved] = (),
) -> DisruptionRecoveryPreview: ...


@overload
def apply_day_trip_return_window_to_preview(
    preview: TransportSwitchPreview,
    violations: Sequence[DayTripReturnWindowViolation],
    unresolved: Sequence[DayTripCutoffUnresolved] = (),
) -> TransportSwitchPreview: ...


@overload
def apply_day_trip_return_window_to_preview(
    preview: RippleShiftPreview | DisruptionRecoveryPreview | TransportSwitchPreview,
    violations: Sequence[DayTripReturnWindowViolation],
    unresolved: Sequence[DayTripCutoffUnresolved] = (),
) -> RippleShiftPreview | DisruptionRecoveryPreview | TransportSwitchPreview: ...


def apply_day_trip_return_window_to_preview(
    preview: RippleShiftPreview | DisruptionRecoveryPreview | TransportSwitchPreview,
    violations: Sequence[DayTripReturnWindowViolation],
    unresolved: Sequence[DayTripCutoffUnresolved] = (),
) -> RippleShiftPreview | DisruptionRecoveryPreview | TransportSwitchPreview:
    """Attach server Day-Trip return-window blocking, RED findings, and DST diagnostics."""
    if not violations and not unresolved:
        return preview
    extra_red: list[ScheduleConflictFinding] = [
        make_conflict_finding(
            code="DAY_TRIP_RETURN_WINDOW_EXCEEDED",
            severity="RED",
            affected_item_ids=(v.item_key,),
            scope_key=f"day_trip_return:{v.day_trip_key}:{v.item_key}",
            material_inputs={
                "cutoff_hhmm": v.cutoff_hhmm,
                "cutoff_minute": v.cutoff_minute,
                "cutoff_source_id": v.cutoff_source_id,
                "cutoff_utc": format_utc_iso(v.cutoff_utc) if v.cutoff_utc is not None else None,
                "day_trip_key": v.day_trip_key,
                "item_id": v.item_key,
                "leg_timezone": v.leg_timezone,
                "proposed_end_sec": v.end_sec,
                "proposed_start_sec": v.start_sec,
            },
            details={
                "cutoff_hhmm": v.cutoff_hhmm,
                "cutoff_minute": v.cutoff_minute,
                "cutoff_source_id": v.cutoff_source_id,
                "day_trip_key": v.day_trip_key,
                "leg_timezone": v.leg_timezone,
            },
        )
        for v in violations
    ]
    merged_red = tuple(
        sorted(
            [*preview.resulting_conflicts.red_errors, *extra_red],
            key=lambda f: (f.code, f.affected_item_ids, f.finding_fingerprint),
        )
    )
    updated_conflicts = replace(preview.resulting_conflicts, red_errors=merged_red)

    extra_blocking: set[str] = set()
    if violations:
        extra_blocking.add("DAY_TRIP_RETURN_WINDOW_EXCEEDED")
    if unresolved:
        extra_blocking.add("UNRESOLVED_DST_TIME")
    merged_blocking = tuple(sorted({*preview.blocking_reason_codes, *extra_blocking}))

    extra_diags: list[ExecutionDiagnostic] = [
        ExecutionDiagnostic(
            code="UNRESOLVED_DST_TIME",
            affected_item_ids=(u.item_key,) if u.item_key else (),
            detail_key=f"day_trip_cutoff_dst:{u.source_item_id}:{u.dst_status}",
            details=(
                ("cutoff_hhmm", u.cutoff_hhmm),
                ("cutoff_source_id", u.source_item_id),
                ("day_trip_key", u.day_trip_key),
                ("dst_status", u.dst_status),
                ("leg_timezone", u.leg_timezone),
                ("reference_date", u.reference_date.isoformat()),
            ),
        )
        for u in unresolved
    ]
    merged_diags = tuple(
        sorted(
            [*preview.diagnostics, *extra_diags],
            key=lambda d: (d.code, d.affected_item_ids, d.detail_key),
        )
    )
    merged_unresolved_ids = tuple(
        sorted({*preview.unresolved_dst_item_ids, *(u.source_item_id for u in unresolved)})
    )

    if isinstance(preview, DisruptionRecoveryPreview):
        merged_impacted = tuple(
            sorted(
                {
                    *preview.impacted_item_ids,
                    *(v.item_key for v in violations),
                    *(u.item_key for u in unresolved if u.item_key),
                }
            )
        )
        return replace(
            preview,
            can_apply=False,
            blocking_reason_codes=merged_blocking,
            impacted_item_ids=merged_impacted,
            unresolved_dst_item_ids=merged_unresolved_ids,
            resulting_conflicts=updated_conflicts,
            diagnostics=merged_diags,
        )
    return replace(
        preview,
        can_apply=False,
        blocking_reason_codes=merged_blocking,
        unresolved_dst_item_ids=merged_unresolved_ids,
        resulting_conflicts=updated_conflicts,
        diagnostics=merged_diags,
    )


def build_authoritative_execution_context(
    *,
    trip: Trip,
    plan: StoredTripPlan,
    bookings: Sequence[StoredBooking],
    schedule_items: Sequence[StoredScheduleItem],
    places: Sequence[StoredPlace] = (),
    wishlist_items: Sequence[StoredTripWishlistItem] = (),
    manual_travel_estimates: Sequence[TravelEstimate] = (),
    manual_place_availabilities: Sequence[PlaceAvailability] = (),
    manual_opening_overrides: Sequence[PlaceOpeningOverride] = (),
    warning_settings: TripWarningSettings | None = None,
    preferred_scope_leg_id: str | None = None,
    device_timezone: str = "UTC",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> ExecutionScheduleContext:
    """Build a complete, authoritative B1 ExecutionScheduleContext from normalized DB state."""
    dt_by_leg: dict[str, list[str]] = {}
    all_dt_by_key: dict[str, StoredDayTripDestination] = {}
    for dt in plan.day_trips:
        dt_by_leg.setdefault(dt.base_leg_key, []).append(dt.day_trip_key)
        all_dt_by_key[dt.day_trip_key] = dt

    leg_tz: dict[str, str] = {}
    leg_by_key: dict[str, LegExecutionContext] = {}
    legs_list: list[LegExecutionContext] = []
    for lg in sorted(plan.legs, key=lambda x: x.position):
        ts = lg.transport_settings_json if isinstance(lg.transport_settings_json, Mapping) else {}
        def_mode_raw = ts.get("default_transport_mode", "PUBLIC_TRANSIT")
        def_mode: TransportMode = (
            cast(TransportMode, def_mode_raw)
            if isinstance(def_mode_raw, str) and def_mode_raw in VALID_TRANSPORT_MODES
            else "PUBLIC_TRANSIT"
        )
        mw_raw = ts.get("max_walk_minutes", 15)
        max_walk: int | None = (
            int(mw_raw)
            if (not isinstance(mw_raw, bool) and isinstance(mw_raw, int) and 5 <= mw_raw <= 60)
            else (None if mw_raw is None else 15)
        )
        pdd = bool(ts.get("prefer_door_to_door", False))
        leg_ctx = LegExecutionContext(
            leg_id=lg.leg_key,
            city_code=lg.city_code,
            country_code=lg.country_code,
            iana_timezone=lg.timezone,
            start_day=lg.start_day,
            end_day=lg.end_day,
            default_transport_mode=def_mode,
            max_walk_minutes=max_walk,
            prefer_door_to_door=pdd,
            day_trip_ids=tuple(sorted(dt_by_leg.get(lg.leg_key, ()))),
        )
        leg_tz[lg.leg_key] = lg.timezone
        leg_by_key[lg.leg_key] = leg_ctx
        legs_list.append(leg_ctx)

    default_tz = legs_list[0].iana_timezone if legs_list else "UTC"

    active_bookings = [bk for bk in bookings if bk.deleted_at is None]
    active_items = [it for it in schedule_items if it.deleted_at is None]
    places_by_id: dict[UUID, StoredPlace] = {p.id: p for p in places if p.deleted_at is None}
    places_by_str: dict[str, StoredPlace] = {str(p.id): p for p in places_by_id.values()}

    booking_by_uuid: dict[UUID, StoredBooking] = {bk.id: bk for bk in active_bookings}
    booking_by_key: dict[str, StoredBooking] = {bk.booking_key: bk for bk in active_bookings}

    # Bookings valid in current plan scope for B1 conflict/transform context.
    included_bookings: list[BookingSnapshot] = []
    included_booking_keys: set[str] = set()
    for bk in sorted(active_bookings, key=lambda b: b.booking_key):
        if bk.status == "CANCELLED":
            continue
        if bk.target_kind == "LEG" and bk.target_id not in leg_by_key:
            continue
        if bk.target_kind == "DAY_TRIP":
            dt_bk = all_dt_by_key.get(bk.target_id)
            if (
                dt_bk is None
                or dt_bk.base_leg_key not in leg_by_key
                or dt_bk.scheduled_day is None
                or (bk.scheduled_day is not None and bk.scheduled_day != dt_bk.scheduled_day)
            ):
                continue
        bk_tz = bk.iana_timezone or leg_tz.get(bk.target_id, default_tz)
        included_bookings.append(
            BookingSnapshot(
                booking_id=bk.booking_key,
                title=bk.title,
                is_hard_booking=bk.is_hard_booking,
                target_kind=bk.target_kind,
                target_id=bk.target_id,
                status=bk.status,
                time_basis=bk.time_basis,
                iana_timezone=bk_tz,
                start_utc=format_utc_iso(bk.start_utc) if bk.start_utc is not None else None,
                end_utc=format_utc_iso(bk.end_utc) if bk.end_utc is not None else None,
                local_date=bk.local_date.isoformat() if bk.local_date is not None else None,
                local_time=(
                    bk.local_time.strftime("%H:%M:%S") if bk.local_time is not None else None
                ),
                check_in_buffer_minutes=bk.check_in_buffer_minutes,
                tzdb_version=bk.tzdb_version,
                version=bk.version,
            )
        )
        included_booking_keys.add(bk.booking_key)

    b1_items: list[ExecutionScheduleItem] = []
    included_item_keys: set[str] = set()
    dismissals_map: dict[tuple[str, str, str], WarningDismissal] = {}
    stored_travel_estimates: dict[tuple[str, str, str], TravelEstimate] = {}
    place_dates_needed: set[tuple[str, str]] = set()

    for it in sorted(active_items, key=lambda x: (x.sort_order, x.item_key)):
        if it.leg_key is None or it.day_index is None:
            continue
        leg_ctx_opt = leg_by_key.get(it.leg_key)
        if leg_ctx_opt is None:
            continue
        if not (leg_ctx_opt.start_day <= it.day_index <= leg_ctx_opt.end_day):
            continue
        if it.day_trip_key is not None:
            dt_it = all_dt_by_key.get(it.day_trip_key)
            if (
                dt_it is None
                or dt_it.base_leg_key != it.leg_key
                or dt_it.scheduled_day is None
                or dt_it.scheduled_day != it.day_index
            ):
                continue

        item_tz = it.iana_timezone or leg_ctx_opt.iana_timezone
        linked_bk: StoredBooking | None = None
        if it.booking_id is not None:
            linked_bk = booking_by_uuid.get(it.booking_id)
        if linked_bk is None and it.booking_key is not None:
            linked_bk = booking_by_key.get(it.booking_key)

        b1_booking_id: str | None = None
        check_in_buf = 0
        if linked_bk is not None and linked_bk.booking_key in included_booking_keys:
            b1_booking_id = linked_bk.booking_key
            check_in_buf = linked_bk.check_in_buffer_minutes

        linked_place = places_by_id.get(it.place_id) if it.place_id is not None else None
        item_loc = _place_geo_point(linked_place)
        incoming_mode: TransportMode | None = None
        if isinstance(it.segment_transport, Mapping):
            m_raw = it.segment_transport.get("mode")
            if isinstance(m_raw, str) and m_raw in VALID_TRANSPORT_MODES:
                incoming_mode = cast(TransportMode, m_raw)

        start_utc_str: str | None = None
        end_utc_str: str | None = None
        local_date_str: str | None = None
        local_time_str: str | None = None
        if it.time_basis == "FIXED_INSTANT":
            if it.start_utc is None or it.end_utc is None:
                continue
            start_utc_str = format_utc_iso(it.start_utc)
            end_utc_str = format_utc_iso(it.end_utc)
            local_date_str = it.local_date.isoformat() if it.local_date is not None else None
            local_time_str = (
                it.local_time.strftime("%H:%M:%S") if it.local_time is not None else None
            )
        elif it.time_basis == "FIXED_LOCAL":
            if it.local_date is None or it.local_time is None:
                continue
            local_date_str = it.local_date.isoformat()
            local_time_str = it.local_time.strftime("%H:%M:%S")
        else:
            # RELATIVE_DAY: strictly null local_date / start_utc / end_utc, preserving seconds.
            if it.local_time is not None:
                local_time_str = it.local_time.strftime("%H:%M:%S")
            else:
                hh, mm = divmod(max(0, min(1439, it.start_minute)), 60)
                local_time_str = f"{hh:02d}:{mm:02d}:00"

        b1_item = ExecutionScheduleItem(
            item_id=it.item_key,
            title=it.title,
            kind=it.kind,
            fixity=it.fixity,
            execution_status=it.execution_status,
            schedule_status=it.plan_status,
            leg_id=it.leg_key,
            day_trip_id=it.day_trip_key,
            day_index=it.day_index,
            time_basis=it.time_basis,
            iana_timezone=item_tz,
            duration_minutes=max(1, it.duration_minutes),
            start_utc=start_utc_str,
            end_utc=end_utc_str,
            original_local_date=local_date_str if it.time_basis == "FIXED_INSTANT" else None,
            original_local_time=local_time_str if it.time_basis == "FIXED_INSTANT" else None,
            local_date=local_date_str if it.time_basis == "FIXED_LOCAL" else None,
            local_time=local_time_str if it.time_basis != "FIXED_INSTANT" else None,
            ambiguous_policy=it.ambiguous_policy or "REJECT",
            nonexistent_policy=it.nonexistent_policy or "REJECT",
            fold=it.fold,
            offset_at_confirmation_seconds=it.offset_seconds,
            tzdb_version=it.tzdb_version,
            place_id=it.effective_place_ref,
            child_place_ids=it.child_place_ids,
            meals_included=len(it.meals_included) > 0,
            is_meal=it.is_meal,
            is_must_go=it.is_must_go,
            booking_id=b1_booking_id,
            check_in_buffer_minutes=check_in_buf,
            incoming_transport_mode=incoming_mode,
            location=item_loc,
            indoor_suitable=it.indoor_suitable,
            version=it.version,
        )
        b1_items.append(b1_item)
        included_item_keys.add(it.item_key)

        if b1_item.place_id is not None and local_date_str is not None:
            place_dates_needed.add((b1_item.place_id, local_date_str))

        for raw_dism in it.dismissed_warnings:
            dism = _parse_dismissal_entry(raw_dism)
            if dism is not None:
                d_key = (dism.finding_fingerprint, dism.finding_code, dism.input_revision_hash)
                dismissals_map[d_key] = dism

    # Extract persisted segment_transport travel estimates referencing included items.
    for it in active_items:
        if it.item_key not in included_item_keys or not isinstance(it.segment_transport, Mapping):
            continue
        st = it.segment_transport
        from_key = st.get("from_item_id") or st.get("from_item_key")
        mode_raw = st.get("mode")
        if (
            isinstance(from_key, str)
            and from_key in included_item_keys
            and isinstance(mode_raw, str)
            and mode_raw in VALID_TRANSPORT_MODES
        ):
            dur_raw = st.get("duration_minutes")
            dur_val = (
                int(dur_raw)
                if (not isinstance(dur_raw, bool) and isinstance(dur_raw, int) and dur_raw >= 0)
                else None
            )
            cost_raw = st.get("cost_minor")
            cost_val: int | None = None
            if cost_raw is not None:
                try:
                    cost_val = parse_exact_minor_int(cost_raw, "segment_transport.cost_minor")
                except ExecutionDomainError:
                    cost_val = None
            curr_raw = st.get("cost_currency")
            curr_val = str(curr_raw) if isinstance(curr_raw, str) and cost_val is not None else None
            src_raw = st.get("source", "MANUAL_OVERRIDE")
            src_val: TravelEstimateSource = (
                cast(TravelEstimateSource, src_raw)
                if isinstance(src_raw, str) and src_raw in VALID_TRAVEL_SOURCES
                else "MANUAL_OVERRIDE"
            )
            try:
                te = TravelEstimate(
                    from_item_id=from_key,
                    to_item_id=it.item_key,
                    mode=cast(TransportMode, mode_raw),
                    duration_minutes=dur_val,
                    cost_minor=cost_val,
                    cost_currency=curr_val,
                    source=src_val,
                )
                stored_travel_estimates[(te.from_item_id, te.to_item_id, te.mode)] = te
            except ExecutionDomainError:
                continue

    # Merge explicit manual travel estimates (overriding stored ones on same triple).
    merged_travel: dict[tuple[str, str, str], TravelEstimate] = dict(stored_travel_estimates)
    for mte in manual_travel_estimates:
        merged_travel[(mte.from_item_id, mte.to_item_id, mte.mode)] = mte

    # Merge PlaceAvailability (derived from owned Places + manual overrides).
    merged_avail: dict[tuple[str, str], PlaceAvailability] = {}
    for pid_str, d_str in sorted(place_dates_needed):
        place_obj = places_by_str.get(pid_str)
        if place_obj is None:
            continue
        derived_pa = _extract_place_availability(place_obj, local_date_str=d_str)
        if derived_pa is not None:
            merged_avail[(derived_pa.place_id, derived_pa.local_date)] = derived_pa
    for mpa in manual_place_availabilities:
        merged_avail[(mpa.place_id, mpa.local_date)] = mpa

    # Merge PlaceOpeningOverride (wishlist overrides + manual overrides).
    merged_overrides: dict[tuple[str, str], PlaceOpeningOverride] = {}
    for w_ov in _extract_wishlist_opening_overrides(wishlist_items):
        merged_overrides[(w_ov.place_id, w_ov.local_date)] = w_ov
    for m_ov in manual_opening_overrides:
        merged_overrides[(m_ov.place_id, m_ov.local_date)] = m_ov

    # Build BackupCandidates from BACKUP wishlist items matched to owned Places & plan legs.
    leg_keys_by_city: dict[str, list[str]] = {}
    for lg_ctx in legs_list:
        leg_keys_by_city.setdefault(normalize_city(lg_ctx.city_code), []).append(lg_ctx.leg_id)

    backup_candidates: list[BackupCandidate] = []
    seen_backup_place_ids: set[str] = set()
    for wl in sorted(
        (w for w in wishlist_items if w.deleted_at is None and w.priority == "BACKUP"),
        key=lambda w: str(w.place_id),
    ):
        pid_str = str(wl.place_id)
        if pid_str in seen_backup_place_ids:
            continue
        place_obj = places_by_id.get(wl.place_id)
        if place_obj is None:
            continue
        candidate_legs: list[str] = [
            lk for lk, status in wl.leg_assignments if lk in leg_by_key and status != "SCHEDULED"
        ]
        if not candidate_legs:
            candidate_legs = list(leg_keys_by_city.get(wl.city_key, ()))
        if not candidate_legs:
            continue
        chosen_leg = (
            preferred_scope_leg_id
            if preferred_scope_leg_id is not None and preferred_scope_leg_id in candidate_legs
            else candidate_legs[0]
        )
        seen_backup_place_ids.add(pid_str)
        backup_candidates.append(
            BackupCandidate(
                place_id=pid_str,
                title=place_obj.display_name,
                leg_id=chosen_leg,
                day_trip_id=None,
                location=_place_geo_point(place_obj),
                suggested_duration_minutes=place_obj.suggested_duration_minutes or 60,
                indoor_suitable=True,
                is_must_go=False,
            )
        )

    # Derive deterministic availability_revision & travel_estimates_revision per sync-v3 §5.1.
    avail_hash_inputs = {
        "manual_avail": [
            pa.to_canonical_dict()
            for pa in sorted(manual_place_availabilities, key=lambda p: (p.place_id, p.local_date))
        ],
        "manual_overrides": [
            ov.to_canonical_dict()
            for ov in sorted(
                manual_opening_overrides, key=lambda o: (o.place_id, o.local_date, o.reason)
            )
        ],
        "places": [
            {"id": str(p.id), "version": p.version}
            for p in sorted(places_by_id.values(), key=lambda x: str(x.id))
        ],
        "wishlist": [
            {"id": str(w.id), "version": w.version}
            for w in sorted(
                (w for w in wishlist_items if w.deleted_at is None), key=lambda x: str(x.id)
            )
        ],
    }
    if (
        not avail_hash_inputs["manual_avail"]
        and not avail_hash_inputs["manual_overrides"]
        and not avail_hash_inputs["places"]
        and not avail_hash_inputs["wishlist"]
    ):
        availability_revision = "avail:empty"
    else:
        availability_revision = (
            "avail:" + compute_sha256_hex(canonicalize_jcs(avail_hash_inputs))[:16]
        )

    travel_hash_inputs = {
        "inter_leg_transits": [
            {
                "dur": tr.estimated_duration_minutes,
                "key": tr.transit_key,
                "opt": tr.selected_option_id,
                "status": tr.status,
            }
            for tr in sorted(plan.inter_leg_transits, key=lambda t: t.transit_key)
        ],
        "manual": [
            t.to_canonical_dict()
            for t in sorted(
                manual_travel_estimates, key=lambda x: (x.from_item_id, x.to_item_id, x.mode)
            )
        ],
        "segment_transport": [
            {"item_key": it.item_key, "transport": it.segment_transport}
            for it in sorted(active_items, key=lambda x: x.item_key)
            if it.segment_transport is not None
        ],
    }
    if (
        not travel_hash_inputs["inter_leg_transits"]
        and not travel_hash_inputs["manual"]
        and not travel_hash_inputs["segment_transport"]
    ):
        travel_estimates_revision = "travel:empty"
    else:
        travel_estimates_revision = (
            "travel:" + compute_sha256_hex(canonicalize_jcs(travel_hash_inputs))[:16]
        )

    source_revisions = SourceRevisions(
        trip_version=max(1, trip.version),
        plan_revision=plan.plan_revision,
        settings_revision=max(1, trip.version),
        item_revisions=tuple(sorted((it.item_key, it.version) for it in active_items)),
        booking_revisions=tuple(sorted((bk.booking_key, bk.version) for bk in active_bookings)),
        availability_revision=availability_revision,
        travel_estimates_revision=travel_estimates_revision,
    )

    eff_warning_settings = (
        warning_settings
        if warning_settings is not None
        else TripWarningSettings(
            long_travel_minutes=DEFAULT_LONG_TRAVEL_MINUTES,
            continuous_density_hours=DEFAULT_CONTINUOUS_DENSITY_HOURS,
        )
    )

    return ExecutionScheduleContext(
        trip_id=str(trip.id),
        plan_id=str(plan.id),
        trip_currency=trip.base_currency,
        source_revisions=source_revisions,
        legs=tuple(legs_list),
        items=tuple(b1_items),
        bookings=tuple(included_bookings),
        warning_settings=eff_warning_settings,
        place_availabilities=tuple(
            sorted(merged_avail.values(), key=lambda p: (p.place_id, p.local_date))
        ),
        opening_overrides=tuple(
            sorted(merged_overrides.values(), key=lambda o: (o.place_id, o.local_date, o.reason))
        ),
        travel_estimates=tuple(
            sorted(merged_travel.values(), key=lambda t: (t.from_item_id, t.to_item_id, t.mode))
        ),
        dismissals=tuple(
            sorted(
                dismissals_map.values(),
                key=lambda d: (d.finding_fingerprint, d.input_revision_hash, d.finding_code),
            )
        ),
        backup_candidates=tuple(sorted(backup_candidates, key=lambda b: b.place_id)),
        tzdb_version=tz_provider.tzdb_version,
        device_timezone=device_timezone,
    )


def _derive_minutes_from_local_time(
    local_time_obj: time | None,
    duration_minutes: int,
    fallback_start: int,
) -> tuple[int, int]:
    if local_time_obj is None:
        s = max(0, min(1439, fallback_start))
    else:
        s = local_time_obj.hour * 60 + local_time_obj.minute
    e = min(2880, max(s + 1, s + duration_minutes))
    return s, e


def apply_b1_context_to_stored_items(
    *,
    existing_items: Sequence[StoredScheduleItem],
    updated_context: ExecutionScheduleContext,
    now: datetime,
    places_by_str: Mapping[str, StoredPlace],
    segment_transport_overrides: Mapping[str, dict[str, Any]] | None = None,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[list[StoredScheduleItem], list[StoredScheduleItem]]:
    """Project mutated B1 ExecutionScheduleItems onto StoredScheduleItem records.

    Returns `(all_active_items, changed_items_only)`. Bumps `version += 1` strictly when a
    stored item's persisted fields actually changed, preserving exact `HH:MM:SS` seconds,
    DST provenance, notes, and dismissed warnings.
    """
    b1_by_key = {it.item_id: it for it in updated_context.items}
    booking_by_key = {bk.booking_id: bk for bk in updated_context.bookings}
    all_items: list[StoredScheduleItem] = []
    changed_items: list[StoredScheduleItem] = []

    for existing in existing_items:
        if existing.deleted_at is not None:
            continue
        b1 = b1_by_key.get(existing.item_key)
        if b1 is None:
            all_items.append(existing)
            continue

        resolved = resolve_execution_item(b1, booking_by_id=booking_by_key, tz_provider=tz_provider)

        new_local_date: date | None = None
        new_local_time: time | None = None
        new_start_utc: datetime | None = None
        new_end_utc: datetime | None = None
        new_offset = b1.offset_at_confirmation_seconds
        new_fold: Literal[0, 1] | None = b1.fold
        new_tzdb = b1.tzdb_version

        if b1.time_basis == "FIXED_INSTANT":
            new_start_utc = resolved.start_utc
            new_end_utc = resolved.end_utc
            new_local_date = (
                date.fromisoformat(b1.original_local_date)
                if b1.original_local_date is not None
                else existing.local_date
            )
            new_local_time = (
                parse_local_time_strict(b1.original_local_time, "original_local_time")[0]
                if b1.original_local_time is not None
                else existing.local_time
            )
        elif b1.time_basis == "FIXED_LOCAL":
            new_local_date = (
                date.fromisoformat(b1.local_date) if b1.local_date is not None else None
            )
            new_local_time = (
                parse_local_time_strict(b1.local_time, "local_time")[0]
                if b1.local_time is not None
                else None
            )
            new_start_utc = resolved.start_utc
            new_end_utc = resolved.end_utc
            if resolved.offset_seconds is not None:
                new_offset = resolved.offset_seconds
            if resolved.fold in (0, 1):
                new_fold = cast(Literal[0, 1], resolved.fold)
            new_tzdb = b1.tzdb_version or tz_provider.tzdb_version
        else:
            # RELATIVE_DAY strictly forbids fabricated UTC or calendar dates.
            new_local_date = None
            new_start_utc = None
            new_end_utc = None
            new_offset = None
            new_fold = None
            new_local_time = (
                parse_local_time_strict(b1.local_time, "local_time")[0]
                if b1.local_time is not None
                else None
            )

        new_start_min, new_end_min = _derive_minutes_from_local_time(
            new_local_time,
            b1.duration_minutes,
            existing.start_minute,
        )

        # Resolve place_id vs legacy_place_key cleanly.
        new_place_id = existing.place_id
        new_legacy_place_key = existing.legacy_place_key
        if b1.place_id != existing.effective_place_ref:
            if b1.place_id is None:
                new_place_id = None
                new_legacy_place_key = None
            elif b1.place_id in places_by_str:
                new_place_id = places_by_str[b1.place_id].id
                new_legacy_place_key = None
            else:
                try:
                    cand_uuid = UUID(b1.place_id)
                except ValueError:
                    new_place_id = None
                    new_legacy_place_key = b1.place_id
                else:
                    if str(cand_uuid) in places_by_str:
                        new_place_id = cand_uuid
                        new_legacy_place_key = None
                    else:
                        new_place_id = None
                        new_legacy_place_key = b1.place_id

        new_segment_transport = existing.segment_transport
        if segment_transport_overrides and existing.item_key in segment_transport_overrides:
            new_segment_transport = dict(segment_transport_overrides[existing.item_key])
        elif b1.incoming_transport_mode is not None:
            curr_mode = (
                existing.segment_transport.get("mode")
                if isinstance(existing.segment_transport, Mapping)
                else None
            )
            if curr_mode != b1.incoming_transport_mode:
                merged_st = (
                    dict(existing.segment_transport)
                    if isinstance(existing.segment_transport, Mapping)
                    else {}
                )
                merged_st["mode"] = b1.incoming_transport_mode
                new_segment_transport = merged_st

        new_day_trip_key = (
            None
            if (existing.day_trip_key is not None and b1.day_index != existing.day_index)
            else existing.day_trip_key
        )
        candidate = replace(
            existing,
            title=b1.title,
            kind=b1.kind,
            plan_status=b1.schedule_status,
            execution_status=b1.execution_status,
            day_trip_key=new_day_trip_key,
            day_index=b1.day_index,
            start_minute=new_start_min,
            end_minute=new_end_min,
            time_basis=b1.time_basis,
            start_utc=new_start_utc,
            end_utc=new_end_utc,
            local_date=new_local_date,
            local_time=new_local_time,
            iana_timezone=b1.iana_timezone,
            offset_seconds=new_offset,
            fold=new_fold,
            ambiguous_policy=b1.ambiguous_policy,
            nonexistent_policy=b1.nonexistent_policy,
            tzdb_version=new_tzdb,
            duration_minutes=b1.duration_minutes,
            place_id=new_place_id,
            legacy_place_key=new_legacy_place_key,
            is_must_go=b1.is_must_go,
            indoor_suitable=b1.indoor_suitable,
            segment_transport=new_segment_transport,
        )

        if candidate != existing:
            bumped = replace(
                candidate,
                version=existing.version + 1,
                updated_at=now,
            )
            all_items.append(bumped)
            changed_items.append(bumped)
        else:
            all_items.append(existing)

    return all_items, changed_items


def normalize_utc_datetime(raw: Any, field: str) -> datetime:
    """Parse strict UTC timestamp string into whole-second UTC datetime."""
    try:
        dt, _ = parse_utc_instant_strict(raw, field)
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field=field) from exc
    return dt.astimezone(UTC)


def compute_end_utc_from_duration(start_utc: datetime, duration_minutes: int) -> datetime:
    return start_utc + timedelta(minutes=duration_minutes)
