"""Authoritative R1.1-B2 sync command validation, canonicalization, and execution handlers.

Pure application-layer orchestration (zero FastAPI/Pydantic/SQLAlchemy imports) delegating
all domain invariants to the promoted R1.1-B1 kernels in `exploration`, `itinerary`, and
`finance` while persisting atomically through `SyncUnitOfWork` under `SELECT ... FOR UPDATE`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.exploration.application.ports import DuplicateRouteIdentifierError
from travel_partner.modules.exploration.domain.entities import (
    ROUTE_RULE_SET_VERSION,
    BoundaryPoint,
    DecisionRequiredError,
    HardBookingAction,
    HardBookingProtectionError,
    IncompleteCandidateRouteError,
    OvernightKind,
    PricingBasis,
    RouteInvariantError,
    TransitOption,
    TransitSegment,
    TransitStatus,
    TransitWaypoint,
    normalize_city,
    normalize_country,
)
from travel_partner.modules.exploration.domain.records import (
    StoredCandidateDayTrip,
    StoredCandidateRoute,
    StoredCandidateStop,
    StoredCandidateTransit,
    StoredRouteCostLine,
    boundary_to_dict,
    transit_options_to_json,
)
from travel_partner.modules.finance.domain.budget import (
    CandidateRouteCostInput,
    CostCategory,
    CostLevel,
    UnitBasis,
    confirm_initial_complete_estimate,
    rollup_candidate_route_cost,
    update_forecast_estimates,
)
from travel_partner.modules.finance.domain.money import (
    CURRENCY_REGISTRY_VERSION,
    FxRateSnapshot,
    FxSourceType,
    Money,
    MoneyDomainError,
    RoundingMode,
    convert_money,
    get_currency_spec,
)
from travel_partner.modules.finance.domain.records import (
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.domain.entities import TripPlan
from travel_partner.modules.itinerary.domain.finalization import (
    RefinalizeDecisions,
    finalize_candidate_route,
    preview_refinalize_candidate_route,
    return_plan_to_exploring,
    start_planning_from_known_route,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredNeedsReviewEntry,
    StoredTripBoundaryTransit,
    StoredTripLeg,
    StoredTripPlan,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    TIME_RULE_SET_VERSION,
    TzProvider,
)
from travel_partner.modules.sync.application.ports import SyncIdempotentOutput, SyncUnitOfWork
from travel_partner.modules.sync.application.r1_1_b3_handlers import (
    B3_SYNC_COMMAND_TYPES,
    emit_plan_diff_sync_changes,
    execute_r1_1_b3_sync_command,
    validate_and_canonicalize_b3_command,
)
from travel_partner.modules.sync.application.r1_1_b4_handlers import (
    B4_SYNC_COMMAND_TYPES,
    execute_r1_1_b4_sync_command,
    validate_and_canonicalize_b4_command,
)
from travel_partner.modules.sync.application.r1_2_b3_hooks import (
    cancel_plan_tzdb_outbox,
    reconcile_trip_lifecycle_outbox,
)
from travel_partner.modules.sync.domain.entities import (
    AffectedEntityAck,
    SyncChangeType,
    SyncCommandType,
)
from travel_partner.modules.trips.domain.entities import Trip, TripStatus, format_utc_iso

_INT64_MAX = (2**63) - 1
_MINOR_NON_NEG_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")

_VALID_COST_LEVELS: frozenset[str] = frozenset(
    {
        "DESTINATION_MAIN_STOP",
        "DESTINATION_DAY_TRIP",
        "INTERNAL_TRANSIT",
        "COUNTRY_VISA",
        "TRIP_LEVEL",
    }
)
_VALID_COST_CATEGORIES: frozenset[str] = frozenset(
    {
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
    }
)
_VALID_UNIT_BASES: frozenset[str] = frozenset(
    {
        "PER_PERSON",
        "PER_PERSON_PER_DAY",
        "PER_ROOM_PER_NIGHT",
        "PER_VEHICLE_OR_TRIP",
        "GROUP_FLAT",
    }
)
_VALID_TRANSIT_STATUSES: frozenset[str] = frozenset({"UNSPECIFIED", "SPECIFIED"})
_VALID_OVERNIGHT_KINDS: frozenset[str] = frozenset({"NONE", "ON_TRANSPORT", "TRANSIT_LODGING"})
_VALID_HARD_BOOKING_ACTIONS: frozenset[str] = frozenset(
    {"REATTACH_IF_VALID", "KEEP_IN_NEEDS_REVIEW", "CANCEL_OPERATION"}
)


def _val_err(
    field: str,
    code: str,
    message: str,
    *,
    blocking_reasons: list[str] | None = None,
    required_decisions: list[str] | None = None,
) -> AppError:
    extensions: dict[str, Any] = {}
    if blocking_reasons:
        extensions["blocking_reasons"] = blocking_reasons
    if required_decisions:
        extensions["required_decisions"] = required_decisions
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail=message if blocking_reasons else "Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
        extensions=extensions or None,
    )


def _reject_extra_keys(
    raw: Mapping[str, Any],
    allowed: frozenset[str],
    prefix: str,
) -> None:
    extra = sorted(k for k in raw if k not in allowed)
    if extra:
        raise _val_err(
            f"{prefix}.{extra[0]}",
            "extra_forbidden",
            "Unexpected field is not permitted.",
        )


def _parse_uuid(value: Any, field: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise _val_err(field, "uuid_parsing", "Value must be a valid UUID string.")
    try:
        return UUID(value)
    except ValueError as exc:
        raise _val_err(field, "uuid_parsing", "Value must be a valid UUID string.") from exc


def _parse_non_empty_str(value: Any, field: str, *, max_len: int) -> str:
    if not isinstance(value, str):
        raise _val_err(field, "string_type", "Value must be a string.")
    trimmed = value.strip()
    if not trimmed:
        raise _val_err(field, "string_too_short", "Value must not be blank.")
    if len(trimmed) > max_len:
        raise _val_err(field, "string_too_long", f"Value exceeds {max_len} characters.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in trimmed):
        raise _val_err(field, "value_error", "Value must not contain control characters.")
    return trimmed


def _parse_notes_str(value: Any, field: str, *, max_len: int = 1000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _val_err(field, "string_type", "Notes must be a string.")
    if len(value) > max_len:
        raise _val_err(field, "string_too_long", f"Notes exceed {max_len} characters.")
    return value


def _parse_int_range(value: Any, field: str, *, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _val_err(field, "int_type", "Value must be a whole integer.")
    if value < lo or value > hi:
        raise _val_err(field, "value_error", f"Value must be between {lo} and {hi}.")
    return int(value)


def _parse_non_negative_minor(value: Any, field: str, *, allow_none: bool = False) -> int | None:
    if value is None:
        if allow_none:
            return None
        raise _val_err(field, "missing", "Monetary minor amount is required.")
    if isinstance(value, bool):
        raise _val_err(field, "int_type", "Monetary minor amount must be an integer or string.")
    if isinstance(value, int):
        if value < 0 or value > _INT64_MAX:
            raise _val_err(field, "value_error", "Monetary minor amount out of bounds.")
        return int(value)
    if isinstance(value, str):
        if not _MINOR_NON_NEG_RE.fullmatch(value):
            raise _val_err(
                field,
                "string_pattern_mismatch",
                "Monetary minor amount must be a canonical non-negative base-10 integer string.",
            )
        parsed = int(value)
        if parsed > _INT64_MAX:
            raise _val_err(field, "value_error", "Monetary minor amount out of int64 bounds.")
        return parsed
    raise _val_err(field, "value_error", "Monetary minor amount must be an integer or string.")


def _parse_required_minor(value: Any, field: str) -> int:
    parsed = _parse_non_negative_minor(value, field, allow_none=False)
    if parsed is None:
        raise _val_err(field, "missing", "Monetary minor amount is required.")
    return parsed


def _parse_iana_timezone(value: Any, field: str) -> str:
    tz = _parse_non_empty_str(value, field, max_len=64)
    try:
        ZoneInfo(tz)
    except ZoneInfoNotFoundError as exc:
        raise _val_err(
            field, "value_error", "Timezone must be a valid canonical IANA name."
        ) from exc
    return tz


def _parse_country_code(value: Any, field: str) -> str:
    raw = _parse_non_empty_str(value, field, max_len=8)
    normalized = normalize_country(raw)
    if not _COUNTRY_RE.fullmatch(normalized):
        raise _val_err(
            field, "string_pattern_mismatch", "Country code must be 2 uppercase letters."
        )
    return normalized


def _parse_currency_code(value: Any, field: str) -> str:
    raw = _parse_non_empty_str(value, field, max_len=8).upper()
    try:
        get_currency_spec(raw)
    except MoneyDomainError as exc:
        raise _val_err(field, "value_error", exc.message, blocking_reasons=[exc.code]) from exc
    return raw


def _parse_utc_datetime(value: Any, field: str) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise _val_err(field, "datetime_parsing", "Timestamp must be timezone-aware UTC.")
        return value.astimezone(UTC)
    if not isinstance(value, str):
        raise _val_err(field, "datetime_parsing", "Timestamp must be an ISO-8601 UTC string.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise _val_err(field, "datetime_parsing", "Invalid ISO-8601 timestamp.") from exc
    if parsed.tzinfo is None:
        raise _val_err(field, "datetime_parsing", "Timestamp must include a timezone offset.")
    return parsed.astimezone(UTC)


def _parse_boundary(raw: Any, field: str) -> BoundaryPoint | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "Boundary must be an object.")
    _reject_extra_keys(raw, frozenset({"location_code", "country_code", "timezone"}), field)
    return BoundaryPoint(
        location_code=normalize_city(
            _parse_non_empty_str(raw.get("location_code"), f"{field}.location_code", max_len=32)
        ),
        country_code=_parse_country_code(raw.get("country_code"), f"{field}.country_code"),
        timezone=_parse_iana_timezone(raw.get("timezone"), f"{field}.timezone"),
    )


def _parse_transit_options(raw_list: Any, field: str) -> tuple[TransitOption, ...]:
    if raw_list is None:
        return ()
    if not isinstance(raw_list, list):
        raise _val_err(field, "list_type", "options must be a list.")
    result: list[TransitOption] = []
    for idx, raw in enumerate(raw_list):
        item_field = f"{field}[{idx}]"
        if not isinstance(raw, Mapping):
            raise _val_err(item_field, "dict_type", "Transit option must be an object.")
        _reject_extra_keys(
            raw,
            frozenset(
                {
                    "option_id",
                    "mode",
                    "label",
                    "segments",
                    "door_to_door_buffer_minutes",
                    "overnight_kind",
                    "overnight_nights",
                    "included_in_main_ticket",
                    "estimated_minor",
                    "pricing_basis",
                    "vehicle_capacity",
                    "participant_ids",
                }
            ),
            item_field,
        )
        pb_raw = raw.get("pricing_basis", "PER_PERSON")
        if pb_raw not in {"PER_PERSON", "PER_VEHICLE"}:
            raise _val_err(f"{item_field}.pricing_basis", "literal_error", "Invalid pricing_basis.")
        ok_raw = raw.get("overnight_kind", "NONE")
        if ok_raw not in _VALID_OVERNIGHT_KINDS:
            raise _val_err(
                f"{item_field}.overnight_kind", "literal_error", "Invalid overnight_kind."
            )
        incl_raw = raw.get("included_in_main_ticket", False)
        if not isinstance(incl_raw, bool):
            raise _val_err(
                f"{item_field}.included_in_main_ticket", "bool_type", "Expected boolean."
            )
        vc_raw = raw.get("vehicle_capacity")
        vc_val = (
            _parse_int_range(vc_raw, f"{item_field}.vehicle_capacity", lo=1, hi=100)
            if vc_raw is not None
            else None
        )
        pids_raw = raw.get("participant_ids", [])
        if not isinstance(pids_raw, list):
            raise _val_err(
                f"{item_field}.participant_ids", "list_type", "participant_ids must be a list."
            )
        pids = tuple(
            _parse_non_empty_str(p, f"{item_field}.participant_ids[{pi}]", max_len=64)
            for pi, p in enumerate(pids_raw)
        )
        segments_raw = raw.get("segments", [])
        if not isinstance(segments_raw, list):
            raise _val_err(f"{item_field}.segments", "list_type", "segments must be a list.")
        segments: list[TransitSegment] = []
        for s_idx, s_raw in enumerate(segments_raw):
            sf = f"{item_field}.segments[{s_idx}]"
            if not isinstance(s_raw, Mapping):
                raise _val_err(sf, "dict_type", "Segment must be an object.")
            _reject_extra_keys(
                s_raw,
                frozenset(
                    {
                        "segment_id",
                        "origin_code",
                        "destination_code",
                        "mode",
                        "duration_minutes",
                        "waypoints",
                    }
                ),
                sf,
            )
            wps_raw = s_raw.get("waypoints", [])
            if not isinstance(wps_raw, list):
                raise _val_err(f"{sf}.waypoints", "list_type", "waypoints must be a list.")
            wps: list[TransitWaypoint] = []
            for w_idx, w_raw in enumerate(wps_raw):
                wf = f"{sf}.waypoints[{w_idx}]"
                if not isinstance(w_raw, Mapping):
                    raise _val_err(wf, "dict_type", "Waypoint must be an object.")
                _reject_extra_keys(
                    w_raw,
                    frozenset(
                        {
                            "waypoint_id",
                            "city_code",
                            "country_code",
                            "layover_minutes",
                            "transit_hotel_night",
                        }
                    ),
                    wf,
                )
                hotel_night = w_raw.get("transit_hotel_night", False)
                if not isinstance(hotel_night, bool):
                    raise _val_err(f"{wf}.transit_hotel_night", "bool_type", "Expected boolean.")
                wps.append(
                    TransitWaypoint(
                        waypoint_id=_parse_non_empty_str(
                            w_raw.get("waypoint_id"), f"{wf}.waypoint_id", max_len=64
                        ),
                        city_code=normalize_city(
                            _parse_non_empty_str(
                                w_raw.get("city_code"), f"{wf}.city_code", max_len=32
                            )
                        ),
                        country_code=_parse_country_code(
                            w_raw.get("country_code"), f"{wf}.country_code"
                        ),
                        layover_minutes=_parse_int_range(
                            w_raw.get("layover_minutes", 0),
                            f"{wf}.layover_minutes",
                            lo=0,
                            hi=100_000,
                        ),
                        transit_hotel_night=hotel_night,
                    )
                )
            segments.append(
                TransitSegment(
                    segment_id=_parse_non_empty_str(
                        s_raw.get("segment_id"), f"{sf}.segment_id", max_len=64
                    ),
                    origin_code=normalize_city(
                        _parse_non_empty_str(
                            s_raw.get("origin_code"), f"{sf}.origin_code", max_len=32
                        )
                    ),
                    destination_code=normalize_city(
                        _parse_non_empty_str(
                            s_raw.get("destination_code"), f"{sf}.destination_code", max_len=32
                        )
                    ),
                    mode=_parse_non_empty_str(s_raw.get("mode"), f"{sf}.mode", max_len=32),
                    duration_minutes=_parse_int_range(
                        s_raw.get("duration_minutes"), f"{sf}.duration_minutes", lo=0, hi=100_000
                    ),
                    waypoints=tuple(wps),
                )
            )
        result.append(
            TransitOption(
                option_id=_parse_non_empty_str(
                    raw.get("option_id"), f"{item_field}.option_id", max_len=64
                ),
                label=_parse_non_empty_str(raw.get("label"), f"{item_field}.label", max_len=160),
                mode=_parse_non_empty_str(raw.get("mode"), f"{item_field}.mode", max_len=32),
                segments=tuple(segments),
                door_to_door_buffer_minutes=_parse_int_range(
                    raw.get("door_to_door_buffer_minutes", 0),
                    f"{item_field}.door_to_door_buffer_minutes",
                    lo=0,
                    hi=100_000,
                ),
                overnight_kind=cast(OvernightKind, ok_raw),
                overnight_nights=_parse_int_range(
                    raw.get("overnight_nights", 0),
                    f"{item_field}.overnight_nights",
                    lo=0,
                    hi=30,
                ),
                included_in_main_ticket=incl_raw,
                estimated_minor=_parse_non_negative_minor(
                    raw.get("estimated_minor"), f"{item_field}.estimated_minor", allow_none=True
                ),
                pricing_basis=cast(PricingBasis, pb_raw),
                vehicle_capacity=vc_val,
                participant_ids=pids,
            )
        )
    return tuple(result)


def _parse_fx_snapshot_spec(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "fx_snapshot must be an object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "snapshot_key",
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
    snapshot_key = _parse_non_empty_str(
        raw.get("snapshot_key"), f"{field}.snapshot_key", max_len=96
    )
    base_ccy = _parse_currency_code(raw.get("base_currency"), f"{field}.base_currency")
    quote_ccy = _parse_currency_code(raw.get("quote_currency"), f"{field}.quote_currency")
    rate_raw = raw.get("rate")
    if not isinstance(rate_raw, str):
        raise _val_err(f"{field}.rate", "string_type", "FX rate must be a decimal string.")
    source_type_raw = _parse_non_empty_str(
        raw.get("source_type"), f"{field}.source_type", max_len=32
    )
    source_ref = _parse_non_empty_str(raw.get("source_ref"), f"{field}.source_ref", max_len=160)
    observed_dt = _parse_utc_datetime(raw.get("observed_at_utc"), f"{field}.observed_at_utc")
    rounding_raw = raw.get("rounding_mode", "ROUND_HALF_EVEN")
    if not isinstance(rounding_raw, str):
        raise _val_err(f"{field}.rounding_mode", "string_type", "rounding_mode must be a string.")
    reg_ver = raw.get("currency_registry_version", CURRENCY_REGISTRY_VERSION)
    if reg_ver != CURRENCY_REGISTRY_VERSION:
        raise _val_err(
            f"{field}.currency_registry_version",
            "value_error",
            f"Unsupported currency_registry_version; expected {CURRENCY_REGISTRY_VERSION}.",
        )
    try:
        validated = FxRateSnapshot(
            snapshot_id=snapshot_key,
            base_currency=base_ccy,
            quote_currency=quote_ccy,
            rate=rate_raw,
            source_type=cast(FxSourceType, source_type_raw),
            source_ref=source_ref,
            observed_at_utc=format_utc_iso(observed_dt),
            rounding_mode=cast(RoundingMode, rounding_raw),
            currency_registry_version=CURRENCY_REGISTRY_VERSION,
        )
    except MoneyDomainError as exc:
        raise _val_err(field, "value_error", exc.message, blocking_reasons=[exc.code]) from exc
    return {
        "snapshot_key": validated.snapshot_id,
        "base_currency": validated.base_currency,
        "quote_currency": validated.quote_currency,
        "rate": validated.canonical_rate_str,
        "source_type": validated.source_type,
        "source_ref": validated.source_ref,
        "observed_at_utc": format_utc_iso(observed_dt),
        "rounding_mode": validated.rounding_mode,
        "currency_registry_version": validated.currency_registry_version,
    }


def _parse_cost_line_spec(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "Cost line must be an object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "line_key",
                "level",
                "source_ref_id",
                "category",
                "unit_basis",
                "unit_amount_minor",
                "unit_currency",
                "currency_registry_version",
                "fx_snapshot_id",
                "fx_snapshot",
                "days_applied",
                "nights_applied",
                "room_capacity",
                "vehicle_capacity",
                "trips_count",
                "included_in_main_ticket",
                "country_code",
                "is_reentry_surcharge",
                "notes",
            }
        ),
        field,
    )
    line_key = _parse_non_empty_str(raw.get("line_key"), f"{field}.line_key", max_len=64)
    level = _parse_non_empty_str(raw.get("level"), f"{field}.level", max_len=32)
    if level not in _VALID_COST_LEVELS:
        raise _val_err(f"{field}.level", "literal_error", "Invalid cost level.")
    source_ref_id = _parse_non_empty_str(
        raw.get("source_ref_id"), f"{field}.source_ref_id", max_len=64
    )
    category = _parse_non_empty_str(raw.get("category"), f"{field}.category", max_len=32)
    if category not in _VALID_COST_CATEGORIES:
        raise _val_err(f"{field}.category", "literal_error", "Invalid cost category.")
    unit_basis = _parse_non_empty_str(raw.get("unit_basis"), f"{field}.unit_basis", max_len=32)
    if unit_basis not in _VALID_UNIT_BASES:
        raise _val_err(f"{field}.unit_basis", "literal_error", "Invalid unit_basis.")
    unit_minor = _parse_required_minor(raw.get("unit_amount_minor"), f"{field}.unit_amount_minor")
    unit_currency = _parse_currency_code(raw.get("unit_currency"), f"{field}.unit_currency")
    reg_ver = raw.get("currency_registry_version", CURRENCY_REGISTRY_VERSION)
    if reg_ver != CURRENCY_REGISTRY_VERSION:
        raise _val_err(
            f"{field}.currency_registry_version",
            "value_error",
            f"Unsupported currency_registry_version; expected {CURRENCY_REGISTRY_VERSION}.",
        )
    has_fx_id = raw.get("fx_snapshot_id") is not None
    has_fx_obj = raw.get("fx_snapshot") is not None
    if has_fx_id == has_fx_obj:
        raise _val_err(
            f"{field}.fx_snapshot",
            "value_error",
            "Provide exactly one of fx_snapshot_id or fx_snapshot.",
        )
    fx_snapshot_id = (
        str(_parse_uuid(raw["fx_snapshot_id"], f"{field}.fx_snapshot_id")) if has_fx_id else None
    )
    fx_snapshot = (
        _parse_fx_snapshot_spec(raw["fx_snapshot"], f"{field}.fx_snapshot") if has_fx_obj else None
    )
    incl = raw.get("included_in_main_ticket", False)
    if not isinstance(incl, bool):
        raise _val_err(f"{field}.included_in_main_ticket", "bool_type", "Expected boolean.")
    reentry = raw.get("is_reentry_surcharge", False)
    if not isinstance(reentry, bool):
        raise _val_err(f"{field}.is_reentry_surcharge", "bool_type", "Expected boolean.")
    country_raw = raw.get("country_code")
    country_code = (
        _parse_country_code(country_raw, f"{field}.country_code")
        if country_raw is not None
        else None
    )
    return {
        "line_key": line_key,
        "level": level,
        "source_ref_id": source_ref_id,
        "category": category,
        "unit_basis": unit_basis,
        "unit_amount_minor": str(unit_minor),
        "unit_currency": unit_currency,
        "currency_registry_version": CURRENCY_REGISTRY_VERSION,
        "fx_snapshot_id": fx_snapshot_id,
        "fx_snapshot": fx_snapshot,
        "days_applied": _parse_int_range(
            raw.get("days_applied", 1), f"{field}.days_applied", lo=1, hi=90
        ),
        "nights_applied": _parse_int_range(
            raw.get("nights_applied", 0), f"{field}.nights_applied", lo=0, hi=90
        ),
        "room_capacity": _parse_int_range(
            raw.get("room_capacity", 2), f"{field}.room_capacity", lo=1, hi=20
        ),
        "vehicle_capacity": _parse_int_range(
            raw.get("vehicle_capacity", 4), f"{field}.vehicle_capacity", lo=1, hi=50
        ),
        "trips_count": _parse_int_range(
            raw.get("trips_count", 1), f"{field}.trips_count", lo=1, hi=100
        ),
        "included_in_main_ticket": incl,
        "country_code": country_code,
        "is_reentry_surcharge": reentry,
        "notes": _parse_notes_str(raw.get("notes"), f"{field}.notes", max_len=1000),
    }


def _parse_day_budget_contexts(raw: Any, field: str) -> list[list[Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise _val_err(field, "list_type", "day_budget_contexts must be a list of [day, stop_key].")
    pairs: list[tuple[int, str]] = []
    for idx, item in enumerate(raw):
        item_f = f"{field}[{idx}]"
        if not isinstance(item, list) or len(item) != 2:
            raise _val_err(
                item_f, "value_error", "Each day budget context must be [day, stop_key]."
            )
        day_num = _parse_int_range(item[0], f"{item_f}[0]", lo=1, hi=90)
        stop_key = _parse_non_empty_str(item[1], f"{item_f}[1]", max_len=64)
        pairs.append((day_num, stop_key))
    pairs.sort()
    return [[d, sid] for d, sid in pairs]


def _parse_expected_versions(raw: Any, field: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "expected_versions must be an object.")
    _reject_extra_keys(
        raw,
        frozenset({"candidate_route_version", "plan_revision", "budget_version"}),
        field,
    )
    out: dict[str, int] = {}
    for k in ("candidate_route_version", "plan_revision", "budget_version"):
        if k in raw and raw[k] is not None:
            out[k] = _parse_int_range(raw[k], f"{field}.{k}", lo=1, hi=1_000_000_000)
    return out


def _parse_refinalize_decisions(raw: Any, field: str) -> list[list[str]]:
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "decisions must be an object.")
    _reject_extra_keys(raw, frozenset({"hard_booking_actions"}), field)
    actions_raw = raw.get("hard_booking_actions")
    if actions_raw is None:
        return []
    pairs: dict[str, str] = {}
    if isinstance(actions_raw, Mapping):
        for target_id, action in actions_raw.items():
            tid = _parse_non_empty_str(target_id, f"{field}.hard_booking_actions", max_len=96)
            act = _parse_non_empty_str(action, f"{field}.hard_booking_actions.{tid}", max_len=32)
            if act not in _VALID_HARD_BOOKING_ACTIONS:
                raise _val_err(
                    f"{field}.hard_booking_actions.{tid}",
                    "literal_error",
                    "Invalid HardBookingAction.",
                )
            pairs[tid] = act
    elif isinstance(actions_raw, list):
        for idx, entry in enumerate(actions_raw):
            ef = f"{field}.hard_booking_actions[{idx}]"
            if not isinstance(entry, list) or len(entry) != 2:
                raise _val_err(ef, "value_error", "Expected [target_id, action].")
            tid = _parse_non_empty_str(entry[0], f"{ef}[0]", max_len=96)
            act = _parse_non_empty_str(entry[1], f"{ef}[1]", max_len=32)
            if act not in _VALID_HARD_BOOKING_ACTIONS:
                raise _val_err(f"{ef}[1]", "literal_error", "Invalid HardBookingAction.")
            pairs[tid] = act
    else:
        raise _val_err(
            f"{field}.hard_booking_actions",
            "value_error",
            "hard_booking_actions must be a map or list of [id, action] pairs.",
        )
    return [[k, pairs[k]] for k in sorted(pairs)]


def validate_and_canonicalize_r1_1_command(
    *,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int | None,
    raw_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and canonicalize any R1.1-B2/B3 command payload (strict extra='forbid')."""
    if command_type in B3_SYNC_COMMAND_TYPES:
        return validate_and_canonicalize_b3_command(
            command_type=command_type,
            entity_id=entity_id,
            base_version=base_version,
            raw_payload=raw_payload,
        )
    if command_type in B4_SYNC_COMMAND_TYPES:
        return validate_and_canonicalize_b4_command(
            command_type=command_type,
            entity_id=entity_id,
            base_version=base_version,
            raw_payload=raw_payload,
        )
    if command_type == SyncCommandType.ROUTE_CREATE:
        if base_version is not None and base_version != 0:
            raise _val_err(
                "body.base_version",
                "value_error",
                "route.create must omit base_version or set it to 0.",
            )
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_id",
                    "title",
                    "notes",
                    "is_anchor",
                    "total_days",
                    "expected_travelers",
                    "start_boundary",
                    "end_boundary",
                    "main_stops",
                    "transits",
                    "day_trips",
                    "day_budget_contexts",
                    "cost_lines",
                }
            ),
            "body.payload",
        )
        trip_id = _parse_uuid(raw_payload.get("trip_id"), "body.payload.trip_id")
        title = _parse_non_empty_str(raw_payload.get("title"), "body.payload.title", max_len=160)
        notes = _parse_notes_str(raw_payload.get("notes"), "body.payload.notes", max_len=2000)
        is_anchor_raw = raw_payload.get("is_anchor")
        if is_anchor_raw is not None and not isinstance(is_anchor_raw, bool):
            raise _val_err("body.payload.is_anchor", "bool_type", "is_anchor must be a boolean.")
        total_days = _parse_int_range(
            raw_payload.get("total_days"), "body.payload.total_days", lo=1, hi=90
        )
        exp_trav_raw = raw_payload.get("expected_travelers")
        exp_trav = (
            _parse_int_range(exp_trav_raw, "body.payload.expected_travelers", lo=1, hi=20)
            if exp_trav_raw is not None
            else None
        )
        start_b = _parse_boundary(raw_payload.get("start_boundary"), "body.payload.start_boundary")
        end_b = _parse_boundary(raw_payload.get("end_boundary"), "body.payload.end_boundary")

        stops_raw = raw_payload.get("main_stops")
        if not isinstance(stops_raw, list) or not stops_raw:
            raise _val_err(
                "body.payload.main_stops",
                "value_error",
                "At least one main stop is required.",
                blocking_reasons=["NO_MAIN_STOP"],
            )
        if len(stops_raw) > 30:
            raise _val_err(
                "body.payload.main_stops",
                "value_error",
                "CandidateRoute exceeds 30 main stops.",
                blocking_reasons=["EXCEEDS_MAX_LEGS"],
            )
        stops_out: list[dict[str, Any]] = []
        for idx, s in enumerate(stops_raw):
            sf = f"body.payload.main_stops[{idx}]"
            if not isinstance(s, Mapping):
                raise _val_err(sf, "dict_type", "Main stop must be an object.")
            _reject_extra_keys(
                s,
                frozenset(
                    {
                        "stop_key",
                        "city_code",
                        "country_code",
                        "timezone",
                        "nights",
                        "estimated_minor",
                        "overlap_lodging_minor",
                        "spend_tier",
                        "notes",
                    }
                ),
                sf,
            )
            est = _parse_non_negative_minor(
                s.get("estimated_minor"), f"{sf}.estimated_minor", allow_none=True
            )
            ovl = _parse_required_minor(
                s.get("overlap_lodging_minor", 0), f"{sf}.overlap_lodging_minor"
            )
            spend_raw = s.get("spend_tier")
            spend_tier = (
                _parse_non_empty_str(spend_raw, f"{sf}.spend_tier", max_len=32)
                if spend_raw is not None
                else None
            )
            stops_out.append(
                {
                    "stop_key": _parse_non_empty_str(
                        s.get("stop_key"), f"{sf}.stop_key", max_len=64
                    ),
                    "city_code": normalize_city(
                        _parse_non_empty_str(s.get("city_code"), f"{sf}.city_code", max_len=32)
                    ),
                    "country_code": _parse_country_code(
                        s.get("country_code"), f"{sf}.country_code"
                    ),
                    "timezone": _parse_iana_timezone(s.get("timezone"), f"{sf}.timezone"),
                    "nights": _parse_int_range(s.get("nights"), f"{sf}.nights", lo=0, hi=89),
                    "estimated_minor": str(est) if est is not None else None,
                    "overlap_lodging_minor": str(ovl),
                    "spend_tier": spend_tier,
                    "notes": _parse_notes_str(s.get("notes"), f"{sf}.notes", max_len=1000),
                }
            )

        transits_raw = raw_payload.get("transits", [])
        if not isinstance(transits_raw, list):
            raise _val_err("body.payload.transits", "list_type", "transits must be a list.")
        transits_out: list[dict[str, Any]] = []
        for idx, t in enumerate(transits_raw):
            tf = f"body.payload.transits[{idx}]"
            if not isinstance(t, Mapping):
                raise _val_err(tf, "dict_type", "Transit must be an object.")
            _reject_extra_keys(
                t,
                frozenset(
                    {
                        "transit_key",
                        "from_stop_key",
                        "to_stop_key",
                        "status",
                        "options",
                        "selected_option_id",
                        "estimated_minor",
                        "estimated_duration_minutes",
                        "overnight_kind",
                        "overnight_nights",
                        "included_in_main_ticket",
                    }
                ),
                tf,
            )
            st_raw = t.get("status", "UNSPECIFIED")
            if st_raw not in _VALID_TRANSIT_STATUSES:
                raise _val_err(f"{tf}.status", "literal_error", "Invalid transit status.")
            ok_raw = t.get("overnight_kind", "NONE")
            if ok_raw not in _VALID_OVERNIGHT_KINDS:
                raise _val_err(f"{tf}.overnight_kind", "literal_error", "Invalid overnight_kind.")
            incl_raw = t.get("included_in_main_ticket", False)
            if not isinstance(incl_raw, bool):
                raise _val_err(f"{tf}.included_in_main_ticket", "bool_type", "Expected boolean.")
            opts = _parse_transit_options(t.get("options"), f"{tf}.options")
            sel_raw = t.get("selected_option_id")
            sel_id = (
                _parse_non_empty_str(sel_raw, f"{tf}.selected_option_id", max_len=64)
                if sel_raw is not None
                else None
            )
            est_t = _parse_non_negative_minor(
                t.get("estimated_minor"), f"{tf}.estimated_minor", allow_none=True
            )
            dur_t = (
                _parse_int_range(
                    t["estimated_duration_minutes"],
                    f"{tf}.estimated_duration_minutes",
                    lo=0,
                    hi=100_000,
                )
                if t.get("estimated_duration_minutes") is not None
                else None
            )
            transits_out.append(
                {
                    "transit_key": _parse_non_empty_str(
                        t.get("transit_key"), f"{tf}.transit_key", max_len=64
                    ),
                    "from_stop_key": _parse_non_empty_str(
                        t.get("from_stop_key"), f"{tf}.from_stop_key", max_len=64
                    ),
                    "to_stop_key": _parse_non_empty_str(
                        t.get("to_stop_key"), f"{tf}.to_stop_key", max_len=64
                    ),
                    "status": st_raw,
                    "options": transit_options_to_json(opts),
                    "selected_option_id": sel_id,
                    "estimated_minor": str(est_t) if est_t is not None else None,
                    "estimated_duration_minutes": dur_t,
                    "overnight_kind": ok_raw,
                    "overnight_nights": _parse_int_range(
                        t.get("overnight_nights", 0), f"{tf}.overnight_nights", lo=0, hi=89
                    ),
                    "included_in_main_ticket": incl_raw,
                }
            )

        dts_raw = raw_payload.get("day_trips", [])
        if not isinstance(dts_raw, list):
            raise _val_err("body.payload.day_trips", "list_type", "day_trips must be a list.")
        dts_out: list[dict[str, Any]] = []
        for idx, d in enumerate(dts_raw):
            df = f"body.payload.day_trips[{idx}]"
            if not isinstance(d, Mapping):
                raise _val_err(df, "dict_type", "Day trip must be an object.")
            _reject_extra_keys(
                d,
                frozenset(
                    {
                        "day_trip_key",
                        "base_stop_key",
                        "city_code",
                        "country_code",
                        "estimated_minor",
                        "notes",
                    }
                ),
                df,
            )
            est_d = _parse_non_negative_minor(
                d.get("estimated_minor"), f"{df}.estimated_minor", allow_none=True
            )
            dts_out.append(
                {
                    "day_trip_key": _parse_non_empty_str(
                        d.get("day_trip_key"), f"{df}.day_trip_key", max_len=64
                    ),
                    "base_stop_key": _parse_non_empty_str(
                        d.get("base_stop_key"), f"{df}.base_stop_key", max_len=64
                    ),
                    "city_code": normalize_city(
                        _parse_non_empty_str(d.get("city_code"), f"{df}.city_code", max_len=32)
                    ),
                    "country_code": _parse_country_code(
                        d.get("country_code"), f"{df}.country_code"
                    ),
                    "estimated_minor": str(est_d) if est_d is not None else None,
                    "notes": _parse_notes_str(d.get("notes"), f"{df}.notes", max_len=1000),
                }
            )

        cost_lines_raw = raw_payload.get("cost_lines", [])
        if not isinstance(cost_lines_raw, list):
            raise _val_err("body.payload.cost_lines", "list_type", "cost_lines must be a list.")
        cost_lines_out = [
            _parse_cost_line_spec(line, f"body.payload.cost_lines[{idx}]")
            for idx, line in enumerate(cost_lines_raw)
        ]

        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "trip_id": str(trip_id),
            "title": title,
            "notes": notes,
            "is_anchor": is_anchor_raw,
            "total_days": total_days,
            "expected_travelers": exp_trav,
            "start_boundary": boundary_to_dict(start_b),
            "end_boundary": boundary_to_dict(end_b),
            "main_stops": stops_out,
            "transits": transits_out,
            "day_trips": dts_out,
            "day_budget_contexts": _parse_day_budget_contexts(
                raw_payload.get("day_budget_contexts"), "body.payload.day_budget_contexts"
            ),
            "cost_lines": cost_lines_out,
        }

    # All remaining R1.1-B2 commands require base_version >= 1.
    if base_version is None or base_version < 1:
        raise _val_err(
            "body.base_version",
            "greater_than_equal",
            f"base_version >= 1 is required for {command_type.value}.",
        )

    if command_type in {SyncCommandType.ROUTE_SET_ANCHOR, SyncCommandType.ROUTE_DELETE}:
        if raw_payload:
            first_key = sorted(raw_payload)[0]
            raise _val_err(
                f"body.payload.{first_key}",
                "extra_forbidden",
                f"{command_type.value} requires an empty payload.",
            )
        return {"base_version": base_version, "entity_id": str(entity_id)}

    if command_type == SyncCommandType.ROUTE_UPDATE_META:
        allowed = frozenset(
            {
                "title",
                "notes",
                "total_days",
                "expected_travelers",
                "start_boundary",
                "end_boundary",
                "day_budget_contexts",
            }
        )
        _reject_extra_keys(raw_payload, allowed, "body.payload")
        if not raw_payload:
            raise _val_err(
                "body.payload",
                "value_error",
                "At least one updatable route metadata field must be provided.",
            )
        canon: dict[str, Any] = {"base_version": base_version, "entity_id": str(entity_id)}
        if "title" in raw_payload:
            canon["title"] = _parse_non_empty_str(
                raw_payload["title"], "body.payload.title", max_len=160
            )
        if "notes" in raw_payload:
            canon["notes"] = _parse_notes_str(
                raw_payload["notes"], "body.payload.notes", max_len=2000
            )
        if "total_days" in raw_payload:
            canon["total_days"] = _parse_int_range(
                raw_payload["total_days"], "body.payload.total_days", lo=1, hi=90
            )
        if "expected_travelers" in raw_payload:
            canon["expected_travelers"] = _parse_int_range(
                raw_payload["expected_travelers"],
                "body.payload.expected_travelers",
                lo=1,
                hi=20,
            )
        if "start_boundary" in raw_payload:
            canon["start_boundary"] = boundary_to_dict(
                _parse_boundary(raw_payload["start_boundary"], "body.payload.start_boundary")
            )
        if "end_boundary" in raw_payload:
            canon["end_boundary"] = boundary_to_dict(
                _parse_boundary(raw_payload["end_boundary"], "body.payload.end_boundary")
            )
        if "day_budget_contexts" in raw_payload:
            canon["day_budget_contexts"] = _parse_day_budget_contexts(
                raw_payload["day_budget_contexts"], "body.payload.day_budget_contexts"
            )
        return canon

    if command_type == SyncCommandType.ROUTE_STOP_UPDATE_DETAILS:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "stop_key",
                    "nights",
                    "estimated_minor",
                    "overlap_lodging_minor",
                    "spend_tier",
                    "notes",
                }
            ),
            "body.payload",
        )
        stop_key = _parse_non_empty_str(
            raw_payload.get("stop_key"), "body.payload.stop_key", max_len=64
        )
        mutable_keys = set(raw_payload) - {"stop_key"}
        if not mutable_keys:
            raise _val_err(
                "body.payload",
                "value_error",
                "At least one updatable stop detail field must be provided.",
            )
        canon = {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "stop_key": stop_key,
        }
        if "nights" in raw_payload:
            canon["nights"] = _parse_int_range(
                raw_payload["nights"], "body.payload.nights", lo=0, hi=89
            )
        if "estimated_minor" in raw_payload:
            est = _parse_non_negative_minor(
                raw_payload["estimated_minor"],
                "body.payload.estimated_minor",
                allow_none=True,
            )
            canon["estimated_minor"] = str(est) if est is not None else None
        if "overlap_lodging_minor" in raw_payload:
            ovl = _parse_required_minor(
                raw_payload["overlap_lodging_minor"],
                "body.payload.overlap_lodging_minor",
            )
            canon["overlap_lodging_minor"] = str(ovl)
        if "spend_tier" in raw_payload:
            st = raw_payload["spend_tier"]
            canon["spend_tier"] = (
                _parse_non_empty_str(st, "body.payload.spend_tier", max_len=32)
                if st is not None
                else None
            )
        if "notes" in raw_payload:
            canon["notes"] = _parse_notes_str(
                raw_payload["notes"], "body.payload.notes", max_len=1000
            )
        return canon

    if command_type == SyncCommandType.ROUTE_TRANSIT_UPSERT:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "transit_key",
                    "status",
                    "options",
                    "selected_option_id",
                    "estimated_minor",
                    "estimated_duration_minutes",
                    "overnight_kind",
                    "overnight_nights",
                    "included_in_main_ticket",
                }
            ),
            "body.payload",
        )
        transit_key = _parse_non_empty_str(
            raw_payload.get("transit_key"), "body.payload.transit_key", max_len=64
        )
        st_raw = raw_payload.get("status", "UNSPECIFIED")
        if st_raw not in _VALID_TRANSIT_STATUSES:
            raise _val_err("body.payload.status", "literal_error", "Invalid transit status.")
        ok_raw = raw_payload.get("overnight_kind", "NONE")
        if ok_raw not in _VALID_OVERNIGHT_KINDS:
            raise _val_err(
                "body.payload.overnight_kind", "literal_error", "Invalid overnight_kind."
            )
        incl_raw = raw_payload.get("included_in_main_ticket", False)
        if not isinstance(incl_raw, bool):
            raise _val_err("body.payload.included_in_main_ticket", "bool_type", "Expected boolean.")
        opts = _parse_transit_options(raw_payload.get("options"), "body.payload.options")
        sel_raw = raw_payload.get("selected_option_id")
        sel_id = (
            _parse_non_empty_str(sel_raw, "body.payload.selected_option_id", max_len=64)
            if sel_raw is not None
            else None
        )
        est_t = _parse_non_negative_minor(
            raw_payload.get("estimated_minor"), "body.payload.estimated_minor", allow_none=True
        )
        dur_t = (
            _parse_int_range(
                raw_payload["estimated_duration_minutes"],
                "body.payload.estimated_duration_minutes",
                lo=0,
                hi=100_000,
            )
            if raw_payload.get("estimated_duration_minutes") is not None
            else None
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "transit_key": transit_key,
            "status": st_raw,
            "options": transit_options_to_json(opts),
            "selected_option_id": sel_id,
            "estimated_minor": str(est_t) if est_t is not None else None,
            "estimated_duration_minutes": dur_t,
            "overnight_kind": ok_raw,
            "overnight_nights": _parse_int_range(
                raw_payload.get("overnight_nights", 0),
                "body.payload.overnight_nights",
                lo=0,
                hi=89,
            ),
            "included_in_main_ticket": incl_raw,
        }

    if command_type == SyncCommandType.ROUTE_DAY_TRIP_UPSERT:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "day_trip_key",
                    "base_stop_key",
                    "city_code",
                    "country_code",
                    "estimated_minor",
                    "notes",
                }
            ),
            "body.payload",
        )
        est_d = _parse_non_negative_minor(
            raw_payload.get("estimated_minor"), "body.payload.estimated_minor", allow_none=True
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "day_trip_key": _parse_non_empty_str(
                raw_payload.get("day_trip_key"), "body.payload.day_trip_key", max_len=64
            ),
            "base_stop_key": _parse_non_empty_str(
                raw_payload.get("base_stop_key"), "body.payload.base_stop_key", max_len=64
            ),
            "city_code": normalize_city(
                _parse_non_empty_str(
                    raw_payload.get("city_code"), "body.payload.city_code", max_len=32
                )
            ),
            "country_code": _parse_country_code(
                raw_payload.get("country_code"), "body.payload.country_code"
            ),
            "estimated_minor": str(est_d) if est_d is not None else None,
            "notes": _parse_notes_str(raw_payload.get("notes"), "body.payload.notes", max_len=1000),
        }

    if command_type == SyncCommandType.ROUTE_COST_LINE_UPSERT:
        line_spec = _parse_cost_line_spec(raw_payload, "body.payload")
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            **line_spec,
        }

    if command_type == SyncCommandType.ROUTE_COST_LINE_REMOVE:
        _reject_extra_keys(raw_payload, frozenset({"line_key"}), "body.payload")
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "line_key": _parse_non_empty_str(
                raw_payload.get("line_key"), "body.payload.line_key", max_len=64
            ),
        }

    if command_type == SyncCommandType.TRIP_FINALIZE_ROUTE:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "candidate_route_id",
                    "plan_id",
                    "budget_id",
                    "expected_versions",
                    "decisions",
                }
            ),
            "body.payload",
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "candidate_route_id": str(
                _parse_uuid(
                    raw_payload.get("candidate_route_id"), "body.payload.candidate_route_id"
                )
            ),
            "plan_id": (
                str(_parse_uuid(raw_payload["plan_id"], "body.payload.plan_id"))
                if raw_payload.get("plan_id") is not None
                else None
            ),
            "budget_id": (
                str(_parse_uuid(raw_payload["budget_id"], "body.payload.budget_id"))
                if raw_payload.get("budget_id") is not None
                else None
            ),
            "expected_versions": _parse_expected_versions(
                raw_payload.get("expected_versions"), "body.payload.expected_versions"
            ),
            "decisions": _parse_refinalize_decisions(
                raw_payload.get("decisions"), "body.payload.decisions"
            ),
        }

    if command_type == SyncCommandType.TRIP_START_KNOWN_ROUTE:
        _reject_extra_keys(
            raw_payload,
            frozenset({"candidate_route_id", "plan_id", "budget_id", "expected_versions"}),
            "body.payload",
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "candidate_route_id": str(
                _parse_uuid(
                    raw_payload.get("candidate_route_id"), "body.payload.candidate_route_id"
                )
            ),
            "plan_id": (
                str(_parse_uuid(raw_payload["plan_id"], "body.payload.plan_id"))
                if raw_payload.get("plan_id") is not None
                else None
            ),
            "budget_id": (
                str(_parse_uuid(raw_payload["budget_id"], "body.payload.budget_id"))
                if raw_payload.get("budget_id") is not None
                else None
            ),
            "expected_versions": _parse_expected_versions(
                raw_payload.get("expected_versions"), "body.payload.expected_versions"
            ),
        }

    if command_type == SyncCommandType.TRIP_RETURN_TO_EXPLORING:
        _reject_extra_keys(
            raw_payload,
            frozenset({"new_route_id", "title", "expected_versions"}),
            "body.payload",
        )
        title_raw = raw_payload.get("title")
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "new_route_id": str(
                _parse_uuid(raw_payload.get("new_route_id"), "body.payload.new_route_id")
            ),
            "title": (
                _parse_non_empty_str(title_raw, "body.payload.title", max_len=160)
                if title_raw is not None
                else None
            ),
            "expected_versions": _parse_expected_versions(
                raw_payload.get("expected_versions"), "body.payload.expected_versions"
            ),
        }

    if command_type == SyncCommandType.BUDGET_CONFIRM_INITIAL_BASELINE:
        _reject_extra_keys(raw_payload, frozenset({"target_amount_minor"}), "body.payload")
        target_minor = _parse_non_negative_minor(
            raw_payload.get("target_amount_minor"),
            "body.payload.target_amount_minor",
            allow_none=True,
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "target_amount_minor": str(target_minor) if target_minor is not None else None,
        }

    # SyncCommandType.BUDGET_ESTIMATE_UPSERT
    _reject_extra_keys(
        raw_payload,
        frozenset(
            {
                "estimate_key",
                "level",
                "source_ref_id",
                "category",
                "source_amount_minor",
                "source_currency",
                "currency_registry_version",
                "fx_snapshot_id",
                "fx_snapshot",
                "included_in_main_ticket",
                "country_code",
                "is_reentry_surcharge",
                "is_active",
                "reason",
                "notes",
            }
        ),
        "body.payload",
    )
    level = _parse_non_empty_str(raw_payload.get("level"), "body.payload.level", max_len=32)
    if level not in _VALID_COST_LEVELS:
        raise _val_err("body.payload.level", "literal_error", "Invalid estimate level.")
    category = _parse_non_empty_str(
        raw_payload.get("category"), "body.payload.category", max_len=32
    )
    if category not in _VALID_COST_CATEGORIES:
        raise _val_err("body.payload.category", "literal_error", "Invalid estimate category.")
    src_minor = _parse_required_minor(
        raw_payload.get("source_amount_minor"), "body.payload.source_amount_minor"
    )
    src_ccy = _parse_currency_code(
        raw_payload.get("source_currency"), "body.payload.source_currency"
    )
    reg_ver = raw_payload.get("currency_registry_version", CURRENCY_REGISTRY_VERSION)
    if reg_ver != CURRENCY_REGISTRY_VERSION:
        raise _val_err(
            "body.payload.currency_registry_version",
            "value_error",
            f"Unsupported currency_registry_version; expected {CURRENCY_REGISTRY_VERSION}.",
        )
    has_fx_id = raw_payload.get("fx_snapshot_id") is not None
    has_fx_obj = raw_payload.get("fx_snapshot") is not None
    if has_fx_id == has_fx_obj:
        raise _val_err(
            "body.payload.fx_snapshot",
            "value_error",
            "Provide exactly one of fx_snapshot_id or fx_snapshot.",
        )
    incl = raw_payload.get("included_in_main_ticket", False)
    if not isinstance(incl, bool):
        raise _val_err("body.payload.included_in_main_ticket", "bool_type", "Expected boolean.")
    country_raw = raw_payload.get("country_code")
    country_code = (
        _parse_country_code(country_raw, "body.payload.country_code")
        if country_raw is not None
        else None
    )
    reentry_raw = raw_payload.get("is_reentry_surcharge")
    if reentry_raw is not None and not isinstance(reentry_raw, bool):
        raise _val_err("body.payload.is_reentry_surcharge", "bool_type", "Expected boolean.")
    is_active = raw_payload.get("is_active", True)
    if not isinstance(is_active, bool):
        raise _val_err("body.payload.is_active", "bool_type", "Expected boolean.")
    reason = _parse_non_empty_str(
        raw_payload.get("reason", "ESTIMATE_UPDATED"), "body.payload.reason", max_len=160
    )
    return {
        "base_version": base_version,
        "entity_id": str(entity_id),
        "estimate_key": _parse_non_empty_str(
            raw_payload.get("estimate_key"), "body.payload.estimate_key", max_len=64
        ),
        "level": level,
        "source_ref_id": _parse_non_empty_str(
            raw_payload.get("source_ref_id"), "body.payload.source_ref_id", max_len=64
        ),
        "category": category,
        "source_amount_minor": str(src_minor),
        "source_currency": src_ccy,
        "currency_registry_version": CURRENCY_REGISTRY_VERSION,
        "fx_snapshot_id": (
            str(_parse_uuid(raw_payload["fx_snapshot_id"], "body.payload.fx_snapshot_id"))
            if has_fx_id
            else None
        ),
        "fx_snapshot": (
            _parse_fx_snapshot_spec(raw_payload["fx_snapshot"], "body.payload.fx_snapshot")
            if has_fx_obj
            else None
        ),
        "included_in_main_ticket": incl,
        "country_code": country_code,
        "is_reentry_surcharge": reentry_raw,
        "is_active": is_active,
        "reason": reason,
        "notes": _parse_notes_str(raw_payload.get("notes"), "body.payload.notes", max_len=1000),
    }


@dataclass(slots=True)
class CommandExecutionContext:
    """Mutable holder carrying fresh snapshots from inside the atomic idempotent UoW."""

    trip: Trip | None = None
    affected_entities: list[AffectedEntityAck] | None = None


async def _resolve_or_create_fx_snapshot(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    fx_snapshot_id: str | None,
    fx_snapshot_spec: dict[str, Any] | None,
    now: datetime,
    field: str,
) -> StoredFxRateSnapshot:
    if fx_snapshot_id is not None:
        existing = await domain_uow.finance.get_fx_snapshot_by_id(snapshot_id=UUID(fx_snapshot_id))
        if existing is None or existing.trip_id != trip.id:
            raise _val_err(
                f"{field}.fx_snapshot_id",
                "value_error",
                "Referenced FX snapshot does not exist on this trip.",
                blocking_reasons=["FX_SNAPSHOT_NOT_FOUND"],
            )
        return existing

    if fx_snapshot_spec is None:
        raise _val_err(
            f"{field}.fx_snapshot",
            "missing",
            "Provide either fx_snapshot_id or fx_snapshot.",
        )
    by_key = await domain_uow.finance.get_fx_snapshot_by_key(
        trip_id=trip.id, snapshot_key=str(fx_snapshot_spec["snapshot_key"])
    )
    if by_key is not None:
        if (
            by_key.base_currency != fx_snapshot_spec["base_currency"]
            or by_key.quote_currency != fx_snapshot_spec["quote_currency"]
            or by_key.rate != fx_snapshot_spec["rate"]
            or by_key.source_type != fx_snapshot_spec["source_type"]
            or by_key.source_ref != fx_snapshot_spec["source_ref"]
            or by_key.rounding_mode != fx_snapshot_spec["rounding_mode"]
            or format_utc_iso(by_key.observed_at_utc) != fx_snapshot_spec["observed_at_utc"]
        ):
            raise _val_err(
                f"{field}.fx_snapshot",
                "value_error",
                "Existing FX snapshot key is immutable and cannot be modified.",
                blocking_reasons=["IMMUTABLE_FX_SNAPSHOT_CONFLICT"],
            )
        return by_key

    created = StoredFxRateSnapshot(
        id=uuid4(),
        snapshot_key=str(fx_snapshot_spec["snapshot_key"]),
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        base_currency=str(fx_snapshot_spec["base_currency"]),
        quote_currency=str(fx_snapshot_spec["quote_currency"]),
        currency_registry_version=str(fx_snapshot_spec["currency_registry_version"]),
        rate=str(fx_snapshot_spec["rate"]),
        source_type=cast(FxSourceType, fx_snapshot_spec["source_type"]),
        source_ref=str(fx_snapshot_spec["source_ref"]),
        rounding_mode=cast(RoundingMode, fx_snapshot_spec["rounding_mode"]),
        observed_at_utc=_parse_utc_datetime(
            fx_snapshot_spec["observed_at_utc"], f"{field}.fx_snapshot.observed_at_utc"
        ),
        created_at=now,
    )
    return await domain_uow.finance.create_fx_snapshot(created)


async def _ensure_identity_fx_snapshot(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    now: datetime,
) -> StoredFxRateSnapshot:
    key = f"fx-identity-{trip.base_currency.lower()}"
    existing = await domain_uow.finance.get_fx_snapshot_by_key(trip_id=trip.id, snapshot_key=key)
    if existing is not None:
        return existing
    return await domain_uow.finance.create_fx_snapshot(
        StoredFxRateSnapshot(
            id=uuid4(),
            snapshot_key=key,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            base_currency=trip.base_currency,
            quote_currency=trip.base_currency,
            currency_registry_version=trip.currency_registry_version,
            rate="1",
            source_type="PROVIDER_REFERENCE",
            source_ref="identity",
            rounding_mode="ROUND_HALF_EVEN",
            observed_at_utc=now,
            created_at=now,
        )
    )


def _assert_route_structurally_valid(route: StoredCandidateRoute, *, trip_currency: str) -> None:
    validation = route.validate(trip_currency=trip_currency)
    if not validation.is_structurally_valid:
        raise _val_err(
            "body.payload",
            "value_error",
            f"Candidate route violates invariants: {', '.join(validation.structural_errors)}",
            blocking_reasons=list(validation.structural_errors),
        )
    if route.cost_lines:
        try:
            route.rollup_cost(trip_currency=trip_currency)
        except MoneyDomainError as exc:
            raise _val_err(
                "body.payload.cost_lines",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc


def _build_server_bundle(
    *,
    trip: Trip,
    route: StoredCandidateRoute | None = None,
    plan: StoredTripPlan | None = None,
    budget: StoredTripBudgetState | None = None,
) -> dict[str, Any]:
    return {
        "trip": trip.to_sync_dto(),
        "candidate_route": route.to_sync_dto() if route is not None else None,
        "trip_plan": plan.to_sync_dto() if plan is not None else None,
        "trip_budget": budget.to_sync_dto() if budget is not None else None,
    }


def _build_idempotent_output(
    *,
    operation_id: str,
    primary_entity_type: str,
    primary_entity_id: UUID,
    trip: Trip,
    primary_version: int,
    primary_deleted_at: datetime | None,
    affected: list[AffectedEntityAck],
    now: datetime,
    status_code: int,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    ctx.trip = trip
    ctx.affected_entities = affected
    highest_seq = max(item.change_seq for item in affected)
    return SyncIdempotentOutput(
        status_code=status_code,
        response_payload={
            "operation_id": operation_id,
            "entity_type": primary_entity_type,
            "entity_id": str(primary_entity_id),
            "trip_id": str(trip.id),
            "scope_id": trip.scope_id,
            "version": primary_version,
            "change_seq": highest_seq,
            "deleted_at": (
                format_utc_iso(primary_deleted_at) if primary_deleted_at is not None else None
            ),
            "applied_at": format_utc_iso(now),
            "affected_entities": [item.to_idempotency_metadata() for item in affected],
        },
    )


async def _require_mutable_route_for_update(
    domain_uow: SyncUnitOfWork,
    *,
    route_id: UUID,
    trip: Trip,
    base_version: int,
) -> StoredCandidateRoute:
    if trip.deleted_at is not None:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Owning trip has been deleted.",
            extensions={
                "conflict_entity_type": "trip",
                "conflict_entity_id": str(trip.id),
                "server_version": trip.version,
                "server_snapshot": trip.to_sync_dto(),
            },
        )
    if trip.status != TripStatus.EXPLORING:
        raise _val_err(
            "body.entity_id",
            "value_error",
            "Candidate routes can only be mutated while the trip is in EXPLORING state.",
            blocking_reasons=["TRIP_NOT_IN_EXPLORING_STATE"],
        )
    route = await domain_uow.exploration.get_route_by_id(route_id=route_id)
    if route is None or route.trip_id != trip.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Candidate route was not found.")
    if route.deleted_at is not None or route.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Candidate route version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "candidate_route",
                "conflict_entity_id": str(route.id),
                "server_version": route.version,
                "server_snapshot": route.to_sync_dto(),
            },
        )
    return route


def _budget_projection_signature(
    estimates: tuple[StoredBudgetEstimateItem, ...] | list[StoredBudgetEstimateItem],
) -> tuple[tuple[Any, ...], ...]:
    """Canonical sorted signature of active budget estimates for exact-restore comparison."""
    return tuple(
        sorted(
            (
                item.estimate_key,
                item.level,
                item.source_ref_id,
                item.category,
                item.unit_basis,
                item.unit_amount_minor,
                item.days_applied,
                item.nights_applied,
                item.room_capacity,
                item.vehicle_capacity,
                item.trips_count,
                item.source_amount_minor,
                item.source_currency,
                item.converted_trip_minor,
                str(item.fx_snapshot_id),
                item.included_in_main_ticket,
                item.country_code,
                item.is_reentry_surcharge,
                item.notes,
            )
            for item in estimates
            if item.is_active
        )
    )


async def _build_estimate_items_for_route(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    route: StoredCandidateRoute,
    domain_plan: TripPlan,
    budget_state_id: UUID,
    now: datetime,
) -> list[StoredBudgetEstimateItem]:
    """Derive Planning BudgetEstimateItems combining explicit cost_lines & uncovered aggregates."""
    ordered_stops = sorted(route.main_stops, key=lambda s: s.position)
    ordered_transits = sorted(route.transits, key=lambda t: t.position)
    ordered_dts = sorted(route.day_trips, key=lambda d: d.day_trip_key)

    stop_to_leg_id = {
        stop.stop_key: leg.leg_id
        for stop, leg in zip(ordered_stops, domain_plan.legs, strict=False)
    }
    transit_to_plan_id = {
        tr.transit_key: plan_tr.transit_id
        for tr, plan_tr in zip(ordered_transits, domain_plan.inter_leg_transits, strict=False)
    }
    day_trip_to_plan_id = {
        dt.day_trip_key: plan_dt.day_trip_id
        for dt, plan_dt in zip(ordered_dts, domain_plan.day_trips, strict=False)
    }

    def _remap_source_ref(level: CostLevel, raw_ref: str) -> str:
        if level == "DESTINATION_MAIN_STOP":
            return stop_to_leg_id.get(raw_ref, raw_ref)
        if level == "INTERNAL_TRANSIT":
            return transit_to_plan_id.get(raw_ref, raw_ref)
        if level == "DESTINATION_DAY_TRIP":
            return day_trip_to_plan_id.get(raw_ref, raw_ref)
        return raw_ref

    items: list[StoredBudgetEstimateItem] = []
    used_keys: set[str] = set()

    def _alloc_key(base: str) -> str:
        candidate = base
        suffix = 1
        while candidate in used_keys:
            suffix += 1
            candidate = f"{base}-{suffix}"
        used_keys.add(candidate)
        return candidate

    ordered_lines = sorted(route.cost_lines, key=lambda line: line.line_key)
    if ordered_lines:
        explicit_rollup = rollup_candidate_route_cost(
            CandidateRouteCostInput(
                route_id=str(route.id),
                trip_currency=trip.base_currency,
                travelers=route.expected_travelers,
                total_days=route.total_days,
                lines=tuple(line.to_domain_input() for line in ordered_lines),
            )
        )
        line_by_key = {line.line_key: line for line in ordered_lines}
        for rolled in explicit_rollup.lines:
            src_line = line_by_key[rolled.line_id]
            est_key = _alloc_key(src_line.line_key)
            items.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=budget_state_id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=est_key,
                    level=src_line.level,
                    source_ref_id=_remap_source_ref(src_line.level, src_line.source_ref_id),
                    category=src_line.category,
                    unit_basis=src_line.unit_basis,
                    unit_amount_minor=src_line.unit_amount_minor,
                    days_applied=src_line.days_applied,
                    nights_applied=src_line.nights_applied,
                    room_capacity=src_line.room_capacity,
                    vehicle_capacity=src_line.vehicle_capacity,
                    trips_count=src_line.trips_count,
                    source_amount_minor=rolled.source_total.amount_minor,
                    source_currency=rolled.source_total.currency,
                    converted_trip_minor=rolled.converted_trip_total.amount_minor,
                    trip_currency=trip.base_currency,
                    currency_registry_version=src_line.currency_registry_version,
                    fx_snapshot_id=src_line.fx_snapshot_id,
                    fx_snapshot=src_line.fx_snapshot,
                    included_in_main_ticket=src_line.included_in_main_ticket,
                    country_code=src_line.country_code,
                    is_reentry_surcharge=src_line.is_reentry_surcharge,
                    is_active=True,
                    notes=src_line.notes,
                    created_at=now,
                    updated_at=now,
                )
            )

    covered_stops, covered_overlaps, covered_transits, covered_day_trips = (
        route.explicit_covered_scopes()
    )
    needs_identity_fx = (
        any(
            (s.estimated_minor is not None and s.stop_key not in covered_stops)
            or (s.overlap_lodging_minor > 0 and s.stop_key not in covered_overlaps)
            for s in ordered_stops
        )
        or any(
            (tr.estimated_minor is not None or tr.included_in_main_ticket)
            and tr.transit_key not in covered_transits
            for tr in ordered_transits
        )
        or any(
            dt.estimated_minor is not None and dt.day_trip_key not in covered_day_trips
            for dt in ordered_dts
        )
    )
    if not needs_identity_fx:
        return items

    identity_fx = await _ensure_identity_fx_snapshot(domain_uow, trip=trip, now=now)
    for stop in ordered_stops:
        leg_ref = stop_to_leg_id.get(stop.stop_key, stop.stop_key)
        if stop.estimated_minor is not None and stop.stop_key not in covered_stops:
            items.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=budget_state_id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=_alloc_key(f"__agg_stop_{leg_ref}"),
                    level="DESTINATION_MAIN_STOP",
                    source_ref_id=leg_ref,
                    category="LODGING",
                    unit_basis="GROUP_FLAT",
                    unit_amount_minor=stop.estimated_minor,
                    days_applied=1,
                    nights_applied=0,
                    room_capacity=2,
                    vehicle_capacity=4,
                    trips_count=1,
                    source_amount_minor=stop.estimated_minor,
                    source_currency=trip.base_currency,
                    converted_trip_minor=stop.estimated_minor,
                    trip_currency=trip.base_currency,
                    currency_registry_version=trip.currency_registry_version,
                    fx_snapshot_id=identity_fx.id,
                    fx_snapshot=identity_fx,
                    included_in_main_ticket=False,
                    country_code=None,
                    is_reentry_surcharge=False,
                    is_active=True,
                    notes="",
                    created_at=now,
                    updated_at=now,
                )
            )
        if stop.overlap_lodging_minor > 0 and stop.stop_key not in covered_overlaps:
            items.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=budget_state_id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=_alloc_key(f"__agg_overlap_{leg_ref}"),
                    level="DESTINATION_MAIN_STOP",
                    source_ref_id=leg_ref,
                    category="OVERLAP_LODGING",
                    unit_basis="GROUP_FLAT",
                    unit_amount_minor=stop.overlap_lodging_minor,
                    days_applied=1,
                    nights_applied=0,
                    room_capacity=2,
                    vehicle_capacity=4,
                    trips_count=1,
                    source_amount_minor=stop.overlap_lodging_minor,
                    source_currency=trip.base_currency,
                    converted_trip_minor=stop.overlap_lodging_minor,
                    trip_currency=trip.base_currency,
                    currency_registry_version=trip.currency_registry_version,
                    fx_snapshot_id=identity_fx.id,
                    fx_snapshot=identity_fx,
                    included_in_main_ticket=False,
                    country_code=None,
                    is_reentry_surcharge=False,
                    is_active=True,
                    notes="",
                    created_at=now,
                    updated_at=now,
                )
            )
    for tr in ordered_transits:
        if (
            tr.estimated_minor is not None or tr.included_in_main_ticket
        ) and tr.transit_key not in covered_transits:
            tr_ref = transit_to_plan_id.get(tr.transit_key, tr.transit_key)
            amt = 0 if tr.included_in_main_ticket else (tr.estimated_minor or 0)
            items.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=budget_state_id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=_alloc_key(f"__agg_transit_{tr_ref}"),
                    level="INTERNAL_TRANSIT",
                    source_ref_id=tr_ref,
                    category="INTER_LEG_TRANSIT",
                    unit_basis="GROUP_FLAT",
                    unit_amount_minor=amt,
                    days_applied=1,
                    nights_applied=0,
                    room_capacity=2,
                    vehicle_capacity=4,
                    trips_count=1,
                    source_amount_minor=amt,
                    source_currency=trip.base_currency,
                    converted_trip_minor=amt,
                    trip_currency=trip.base_currency,
                    currency_registry_version=trip.currency_registry_version,
                    fx_snapshot_id=identity_fx.id,
                    fx_snapshot=identity_fx,
                    included_in_main_ticket=tr.included_in_main_ticket,
                    country_code=None,
                    is_reentry_surcharge=False,
                    is_active=True,
                    notes="",
                    created_at=now,
                    updated_at=now,
                )
            )
    for dt in ordered_dts:
        if dt.estimated_minor is not None and dt.day_trip_key not in covered_day_trips:
            dt_ref = day_trip_to_plan_id.get(dt.day_trip_key, dt.day_trip_key)
            items.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=budget_state_id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=_alloc_key(f"__agg_daytrip_{dt_ref}"),
                    level="DESTINATION_DAY_TRIP",
                    source_ref_id=dt_ref,
                    category="SIGHTSEEING",
                    unit_basis="GROUP_FLAT",
                    unit_amount_minor=dt.estimated_minor,
                    days_applied=1,
                    nights_applied=0,
                    room_capacity=2,
                    vehicle_capacity=4,
                    trips_count=1,
                    source_amount_minor=dt.estimated_minor,
                    source_currency=trip.base_currency,
                    converted_trip_minor=dt.estimated_minor,
                    trip_currency=trip.base_currency,
                    currency_registry_version=trip.currency_registry_version,
                    fx_snapshot_id=identity_fx.id,
                    fx_snapshot=identity_fx,
                    included_in_main_ticket=False,
                    country_code=None,
                    is_reentry_surcharge=False,
                    is_active=True,
                    notes="",
                    created_at=now,
                    updated_at=now,
                )
            )
    return items


def _project_budget_cost_lines_for_mirror(
    *,
    existing_budget: StoredTripBudgetState | None,
    existing_plan: StoredTripPlan,
    mirrored_stops: tuple[StoredCandidateStop, ...],
    mirrored_transits: tuple[StoredCandidateTransit, ...],
    mirrored_day_trips: tuple[StoredCandidateDayTrip, ...],
    new_route_id: UUID,
) -> tuple[StoredRouteCostLine, ...]:
    """Preserve 4-level budget estimates on mirrored CandidateRoute without duplicating defaults."""
    if existing_budget is None:
        return ()
    active_estimates = [est for est in existing_budget.estimates if est.is_active]
    if not active_estimates:
        return ()

    leg_to_stop = {leg.leg_key: (leg.source_stop_key or leg.leg_key) for leg in existing_plan.legs}
    plan_tr_to_cand = {
        tr.transit_key: f"from-{tr.transit_key}" for tr in existing_plan.inter_leg_transits
    }
    plan_dt_to_cand = {dt.day_trip_key: f"from-{dt.day_trip_key}" for dt in existing_plan.day_trips}
    stop_by_key = {s.stop_key: s for s in mirrored_stops}
    tr_by_key = {t.transit_key: t for t in mirrored_transits}
    dt_by_key = {d.day_trip_key: d for d in mirrored_day_trips}

    def _map_ref(est: StoredBudgetEstimateItem) -> str:
        if est.level == "DESTINATION_MAIN_STOP":
            return leg_to_stop.get(est.source_ref_id, est.source_ref_id)
        if est.level == "INTERNAL_TRANSIT":
            return plan_tr_to_cand.get(est.source_ref_id, est.source_ref_id)
        if est.level == "DESTINATION_DAY_TRIP":
            return plan_dt_to_cand.get(est.source_ref_id, est.source_ref_id)
        return est.source_ref_id

    stop_non_overlap_counts: dict[str, int] = {}
    stop_overlap_counts: dict[str, int] = {}
    transit_counts: dict[str, int] = {}
    dt_counts: dict[str, int] = {}
    for est in active_estimates:
        ref = _map_ref(est)
        if est.level == "DESTINATION_MAIN_STOP" and est.category == "OVERLAP_LODGING":
            stop_overlap_counts[ref] = stop_overlap_counts.get(ref, 0) + 1
        elif est.level == "DESTINATION_MAIN_STOP":
            stop_non_overlap_counts[ref] = stop_non_overlap_counts.get(ref, 0) + 1
        elif est.level == "INTERNAL_TRANSIT":
            transit_counts[ref] = transit_counts.get(ref, 0) + 1
        elif est.level == "DESTINATION_DAY_TRIP":
            dt_counts[ref] = dt_counts.get(ref, 0) + 1

    projected_lines: list[StoredRouteCostLine] = []
    for est in sorted(active_estimates, key=lambda e: e.estimate_key):
        mapped_ref = _map_ref(est)
        is_identity_same_ccy = (
            est.unit_basis == "GROUP_FLAT"
            and est.unit_amount_minor == est.source_amount_minor
            and est.source_currency == existing_budget.trip_currency
            and est.fx_snapshot.base_currency == existing_budget.trip_currency
            and est.fx_snapshot.quote_currency == existing_budget.trip_currency
            and est.fx_snapshot.rate == "1"
            and est.notes == ""
        )
        # Skip only 1-to-1 synthetic aggregates already represented verbatim on mirrored children.
        if (
            is_identity_same_ccy
            and est.estimate_key.startswith("__agg_stop_")
            and est.level == "DESTINATION_MAIN_STOP"
            and est.category == "LODGING"
            and stop_non_overlap_counts.get(mapped_ref) == 1
            and mapped_ref in stop_by_key
            and stop_by_key[mapped_ref].estimated_minor == est.converted_trip_minor
        ):
            continue
        if (
            is_identity_same_ccy
            and est.estimate_key.startswith("__agg_overlap_")
            and est.level == "DESTINATION_MAIN_STOP"
            and est.category == "OVERLAP_LODGING"
            and stop_overlap_counts.get(mapped_ref) == 1
            and mapped_ref in stop_by_key
            and stop_by_key[mapped_ref].overlap_lodging_minor == est.converted_trip_minor
        ):
            continue
        if (
            is_identity_same_ccy
            and est.estimate_key.startswith("__agg_transit_")
            and est.level == "INTERNAL_TRANSIT"
            and est.category == "INTER_LEG_TRANSIT"
            and transit_counts.get(mapped_ref) == 1
            and mapped_ref in tr_by_key
            and tr_by_key[mapped_ref].included_in_main_ticket == est.included_in_main_ticket
            and (
                est.included_in_main_ticket
                or tr_by_key[mapped_ref].estimated_minor == est.converted_trip_minor
            )
        ):
            continue
        if (
            is_identity_same_ccy
            and est.estimate_key.startswith("__agg_daytrip_")
            and est.level == "DESTINATION_DAY_TRIP"
            and est.category == "SIGHTSEEING"
            and dt_counts.get(mapped_ref) == 1
            and mapped_ref in dt_by_key
            and dt_by_key[mapped_ref].estimated_minor == est.converted_trip_minor
        ):
            continue

        projected_lines.append(
            StoredRouteCostLine(
                id=uuid4(),
                route_id=new_route_id,
                line_key=est.estimate_key,
                level=est.level,
                source_ref_id=mapped_ref,
                category=est.category,
                unit_basis=est.unit_basis,
                unit_amount_minor=est.unit_amount_minor,
                unit_currency=est.source_currency,
                currency_registry_version=est.currency_registry_version,
                fx_snapshot_id=est.fx_snapshot_id,
                fx_snapshot=est.fx_snapshot,
                days_applied=est.days_applied,
                nights_applied=est.nights_applied,
                room_capacity=est.room_capacity,
                vehicle_capacity=est.vehicle_capacity,
                trips_count=est.trips_count,
                included_in_main_ticket=est.included_in_main_ticket,
                country_code=est.country_code,
                is_reentry_surcharge=est.is_reentry_surcharge,
                notes=est.notes,
            )
        )
    return tuple(projected_lines)


def _domain_plan_to_stored(
    *,
    domain_plan: Any,
    plan_uuid: UUID,
    trip: Trip,
    source_route_id: UUID,
    created_at: datetime,
    now: datetime,
    existing_plan: StoredTripPlan | None = None,
) -> StoredTripPlan:
    from travel_partner.modules.itinerary.application.structure_codec import (
        prune_stale_materialized_events,
    )

    built_plan = StoredTripPlan(
        id=plan_uuid,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        plan_revision=domain_plan.plan_revision,
        plan_revision_id=domain_plan.plan_revision_id,
        rule_set_version=ROUTE_RULE_SET_VERSION,
        total_days=domain_plan.total_days,
        expected_travelers=domain_plan.expected_travelers,
        start_boundary=domain_plan.start_boundary,
        end_boundary=domain_plan.end_boundary,
        day_budget_contexts=domain_plan.day_budget_contexts,
        wishlist_place_ids=domain_plan.wishlist_place_ids,
        bookings=domain_plan.bookings,
        schedule_items=domain_plan.schedule_items,
        source_candidate_route_id=source_route_id,
        created_at=created_at,
        updated_at=now,
        legs=tuple(
            StoredTripLeg(
                id=uuid4(),
                plan_id=plan_uuid,
                leg_key=leg.leg_id,
                position=idx,
                city_code=leg.city_code,
                country_code=leg.country_code,
                timezone=leg.timezone,
                start_day=leg.start_day,
                end_day=leg.end_day,
                nights=leg.nights,
                started=leg.started,
                estimated_minor=leg.estimated_minor,
                source_stop_key=leg.source_stop_id,
            )
            for idx, leg in enumerate(domain_plan.legs)
        ),
        inter_leg_transits=tuple(
            StoredInterLegTransit(
                id=uuid4(),
                plan_id=plan_uuid,
                transit_key=tr.transit_id,
                position=idx,
                from_leg_key=tr.from_leg_id,
                to_leg_key=tr.to_leg_id,
                status=tr.status,
                options=tr.options,
                selected_option_id=tr.selected_option_id,
                overnight_kind=tr.overnight_kind,
                overnight_nights=tr.overnight_nights,
                departure_day=tr.departure_day,
                departure_minute_of_day=tr.departure_minute_of_day,
                started=tr.started,
                estimated_minor=tr.estimated_minor,
                estimated_duration_minutes=tr.estimated_duration_minutes,
                included_in_main_ticket=tr.included_in_main_ticket,
            )
            for idx, tr in enumerate(domain_plan.inter_leg_transits)
        ),
        boundary_transits=tuple(
            StoredTripBoundaryTransit(
                id=uuid4(),
                plan_id=plan_uuid,
                boundary_key=bt.boundary_transit_id,
                boundary_kind=bt.boundary_kind,
                from_location_code=bt.from_location_code,
                to_location_code=bt.to_location_code,
                leg_key=bt.leg_id,
                status=bt.status,
                options=(),
                selected_option_id=None,
                departure_day=bt.departure_day,
            )
            for bt in domain_plan.boundary_transits
        ),
        day_trips=tuple(
            StoredDayTripDestination(
                id=uuid4(),
                plan_id=plan_uuid,
                day_trip_key=dt.day_trip_id,
                base_leg_key=dt.base_leg_id,
                city_code=dt.city_code,
                country_code=dt.country_code,
                scheduled_day=dt.scheduled_day,
                return_minute_of_day=dt.return_minute_of_day,
                place_ids=dt.place_ids,
                estimated_minor=dt.estimated_minor,
                notes=dt.notes,
            )
            for dt in domain_plan.day_trips
        ),
        needs_review=tuple(
            StoredNeedsReviewEntry(
                id=uuid4(),
                plan_id=plan_uuid,
                entry_key=nr.entry_id,
                source_kind=nr.source_kind,
                source_id=nr.source_id,
                reason=nr.reason,
                original_target_id=nr.original_target_id,
                resolution_status="OPEN",
                resolved_at=None,
            )
            for nr in domain_plan.needs_review
        ),
        materialized_events=(
            existing_plan.materialized_events if existing_plan is not None else ()
        ),
    )
    return replace(built_plan, materialized_events=prune_stale_materialized_events(built_plan))


async def execute_r1_1_sync_command(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    trip_id: UUID,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int | None,
    operation_id: str,
    device_id: str,
    canonical_payload: dict[str, Any],
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    preview_signer: PreviewTokenSigner | None = None,
    route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
    time_rule_set_version: str = TIME_RULE_SET_VERSION,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    sync_protocol_version: int = 2,
) -> SyncIdempotentOutput:
    """Execute one R1.1-B2/B3 command inside an active transaction holding `trips FOR UPDATE`."""
    trip = await domain_uow.sync.get_trip_for_update(trip_id=trip_id)
    if trip is None:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="The requested trip was not found.")

    if command_type in B3_SYNC_COMMAND_TYPES:
        if base_version is None or base_version < 1:
            raise _val_err(
                "body.base_version",
                "greater_than_equal",
                f"base_version >= 1 is required for {command_type.value}.",
            )
        return await execute_r1_1_b3_sync_command(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            trip=trip,
            command_type=command_type,
            entity_id=entity_id,
            base_version=base_version,
            operation_id=operation_id,
            device_id=device_id,
            canonical_payload=canonical_payload,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
            preview_signer=(
                preview_signer if preview_signer is not None else PreviewTokenSigner.generate()
            ),
            route_rule_set_version=route_rule_set_version,
            time_rule_set_version=time_rule_set_version,
            tz_provider=tz_provider,
            sync_protocol_version=sync_protocol_version,
        )

    if command_type in B4_SYNC_COMMAND_TYPES:
        return await execute_r1_1_b4_sync_command(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            trip=trip,
            command_type=command_type,
            entity_id=entity_id,
            base_version=base_version,
            operation_id=operation_id,
            device_id=device_id,
            canonical_payload=canonical_payload,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_CREATE:
        if trip.deleted_at is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Cannot create a candidate route on a deleted trip.",
                extensions={
                    "conflict_entity_type": "trip",
                    "conflict_entity_id": str(trip.id),
                    "server_version": trip.version,
                    "server_snapshot": trip.to_sync_dto(),
                },
            )
        if trip.status != TripStatus.EXPLORING:
            raise _val_err(
                "body.payload.trip_id",
                "value_error",
                "Candidate routes can only be created while the trip is in EXPLORING state.",
                blocking_reasons=["TRIP_NOT_IN_EXPLORING_STATE"],
            )
        existing_route = await domain_uow.exploration.get_route_by_id(route_id=entity_id)
        if existing_route is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Candidate route already exists on the server.",
                extensions={
                    "conflict_entity_type": "candidate_route",
                    "conflict_entity_id": str(existing_route.id),
                    "server_version": existing_route.version,
                    "server_snapshot": existing_route.to_sync_dto(),
                },
            )

        existing_anchor = await domain_uow.exploration.get_active_anchor_route(trip_id=trip.id)
        requested_anchor = canonical_payload["is_anchor"]
        effective_anchor = (
            bool(requested_anchor) if requested_anchor is not None else (existing_anchor is None)
        )

        stops = tuple(
            StoredCandidateStop(
                id=uuid4(),
                route_id=entity_id,
                stop_key=str(s["stop_key"]),
                position=idx,
                city_code=str(s["city_code"]),
                country_code=str(s["country_code"]),
                timezone=str(s["timezone"]),
                nights=int(s["nights"]),
                estimated_minor=(
                    int(s["estimated_minor"]) if s["estimated_minor"] is not None else None
                ),
                overlap_lodging_minor=int(s["overlap_lodging_minor"]),
                spend_tier=s["spend_tier"],
                notes=str(s["notes"]),
            )
            for idx, s in enumerate(canonical_payload["main_stops"])
        )
        transits = tuple(
            StoredCandidateTransit(
                id=uuid4(),
                route_id=entity_id,
                transit_key=str(t["transit_key"]),
                position=idx,
                from_stop_key=str(t["from_stop_key"]),
                to_stop_key=str(t["to_stop_key"]),
                status=cast(TransitStatus, t["status"]),
                options=_parse_transit_options(t["options"], f"body.payload.transits[{idx}]"),
                selected_option_id=t["selected_option_id"],
                estimated_minor=(
                    int(t["estimated_minor"]) if t["estimated_minor"] is not None else None
                ),
                estimated_duration_minutes=t["estimated_duration_minutes"],
                overnight_kind=cast(OvernightKind, t["overnight_kind"]),
                overnight_nights=int(t["overnight_nights"]),
                included_in_main_ticket=bool(t["included_in_main_ticket"]),
            )
            for idx, t in enumerate(canonical_payload["transits"])
        )
        day_trips = tuple(
            StoredCandidateDayTrip(
                id=uuid4(),
                route_id=entity_id,
                day_trip_key=str(d["day_trip_key"]),
                base_stop_key=str(d["base_stop_key"]),
                city_code=str(d["city_code"]),
                country_code=str(d["country_code"]),
                estimated_minor=(
                    int(d["estimated_minor"]) if d["estimated_minor"] is not None else None
                ),
                notes=str(d["notes"]),
            )
            for d in canonical_payload["day_trips"]
        )

        cost_lines_list: list[StoredRouteCostLine] = []
        for idx, cl in enumerate(canonical_payload["cost_lines"]):
            fx_snap = await _resolve_or_create_fx_snapshot(
                domain_uow,
                trip=trip,
                fx_snapshot_id=cl["fx_snapshot_id"],
                fx_snapshot_spec=cl["fx_snapshot"],
                now=now,
                field=f"body.payload.cost_lines[{idx}]",
            )
            cost_lines_list.append(
                StoredRouteCostLine(
                    id=uuid4(),
                    route_id=entity_id,
                    line_key=str(cl["line_key"]),
                    level=cast(CostLevel, cl["level"]),
                    source_ref_id=str(cl["source_ref_id"]),
                    category=cast(CostCategory, cl["category"]),
                    unit_basis=cast(UnitBasis, cl["unit_basis"]),
                    unit_amount_minor=int(cl["unit_amount_minor"]),
                    unit_currency=str(cl["unit_currency"]),
                    currency_registry_version=str(cl["currency_registry_version"]),
                    fx_snapshot_id=fx_snap.id,
                    fx_snapshot=fx_snap,
                    days_applied=int(cl["days_applied"]),
                    nights_applied=int(cl["nights_applied"]),
                    room_capacity=int(cl["room_capacity"]),
                    vehicle_capacity=int(cl["vehicle_capacity"]),
                    trips_count=int(cl["trips_count"]),
                    included_in_main_ticket=bool(cl["included_in_main_ticket"]),
                    country_code=cl["country_code"],
                    is_reentry_surcharge=bool(cl["is_reentry_surcharge"]),
                    notes=str(cl["notes"]),
                )
            )

        new_route = StoredCandidateRoute(
            id=entity_id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            title=str(canonical_payload["title"]),
            notes=str(canonical_payload["notes"]),
            is_anchor=effective_anchor,
            total_days=int(canonical_payload["total_days"]),
            expected_travelers=(
                int(canonical_payload["expected_travelers"])
                if canonical_payload["expected_travelers"] is not None
                else trip.expected_travelers
            ),
            start_boundary=_parse_boundary(
                canonical_payload["start_boundary"], "body.payload.start_boundary"
            ),
            end_boundary=_parse_boundary(
                canonical_payload["end_boundary"], "body.payload.end_boundary"
            ),
            day_budget_contexts=tuple(
                (int(pair[0]), str(pair[1])) for pair in canonical_payload["day_budget_contexts"]
            ),
            displaced_transits=(),
            source_plan_revision_id=None,
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
            main_stops=stops,
            transits=transits,
            day_trips=day_trips,
            cost_lines=tuple(cost_lines_list),
        )
        _assert_route_structurally_valid(new_route, trip_currency=trip.base_currency)

        affected: list[AffectedEntityAck] = []
        if effective_anchor and existing_anchor is not None:
            demoted = replace(
                existing_anchor,
                is_anchor=False,
                version=existing_anchor.version + 1,
                updated_at=now,
            )
            saved_demoted = await domain_uow.exploration.update_route_header(demoted)
            demoted_dto = saved_demoted.to_sync_dto()
            demoted_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="candidate_route",
                entity_id=saved_demoted.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=saved_demoted.version,
                origin_operation_id=operation_id,
                payload_json=demoted_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved_demoted.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_demoted.version,
                    change_seq=demoted_ch.change_seq,
                    deleted_at=None,
                    snapshot=demoted_dto,
                )
            )

        try:
            saved_route = await domain_uow.exploration.create_route(new_route)
        except DuplicateRouteIdentifierError as exc:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Target candidate route identifier is unavailable.",
            ) from exc

        route_dto = saved_route.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved_route.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_route.version,
            origin_operation_id=operation_id,
            payload_json=route_dto,
            occurred_at=now,
        )
        affected.append(
            AffectedEntityAck(
                entity_type="candidate_route",
                entity_id=saved_route.id,
                scope_id=trip.scope_id,
                committed_version=saved_route.version,
                change_seq=ch.change_seq,
                deleted_at=None,
                snapshot=route_dto,
            )
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.create",
            target_type="candidate_route",
            target_id=str(saved_route.id),
            before_version=None,
            after_version=saved_route.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "trip_id": str(trip.id)},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved_route.id,
            trip=trip,
            primary_version=saved_route.version,
            primary_deleted_at=None,
            affected=affected,
            now=now,
            status_code=201,
            ctx=ctx,
        )

    if base_version is None:
        raise _val_err(
            "body.base_version",
            "missing",
            "base_version is required for update, delete, and state-transition commands.",
        )

    if command_type == SyncCommandType.ROUTE_UPDATE_META:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        updated = replace(
            route,
            title=str(canonical_payload.get("title", route.title)),
            notes=str(canonical_payload.get("notes", route.notes)),
            total_days=int(canonical_payload.get("total_days", route.total_days)),
            expected_travelers=int(
                canonical_payload.get("expected_travelers", route.expected_travelers)
            ),
            start_boundary=(
                _parse_boundary(canonical_payload["start_boundary"], "body.payload.start_boundary")
                if "start_boundary" in canonical_payload
                else route.start_boundary
            ),
            end_boundary=(
                _parse_boundary(canonical_payload["end_boundary"], "body.payload.end_boundary")
                if "end_boundary" in canonical_payload
                else route.end_boundary
            ),
            day_budget_contexts=(
                tuple(
                    (int(pair[0]), str(pair[1]))
                    for pair in canonical_payload["day_budget_contexts"]
                )
                if "day_budget_contexts" in canonical_payload
                else route.day_budget_contexts
            ),
            version=route.version + 1,
            updated_at=now,
        )
        _assert_route_structurally_valid(updated, trip_currency=trip.base_currency)
        saved = await domain_uow.exploration.update_route_header(updated)
        dto = saved.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.update_meta",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "trip_id": str(trip.id)},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved.id,
                    scope_id=trip.scope_id,
                    committed_version=saved.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_SET_ANCHOR:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        affected = []
        existing_anchor = await domain_uow.exploration.get_active_anchor_route(trip_id=trip.id)
        if existing_anchor is not None and existing_anchor.id != route.id:
            demoted = replace(
                existing_anchor,
                is_anchor=False,
                version=existing_anchor.version + 1,
                updated_at=now,
            )
            saved_demoted = await domain_uow.exploration.update_route_header(demoted)
            demoted_dto = saved_demoted.to_sync_dto()
            demoted_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="candidate_route",
                entity_id=saved_demoted.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=saved_demoted.version,
                origin_operation_id=operation_id,
                payload_json=demoted_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved_demoted.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_demoted.version,
                    change_seq=demoted_ch.change_seq,
                    deleted_at=None,
                    snapshot=demoted_dto,
                )
            )
        promoted = replace(route, is_anchor=True, version=route.version + 1, updated_at=now)
        saved = await domain_uow.exploration.update_route_header(promoted)
        dto = saved.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        affected.append(
            AffectedEntityAck(
                entity_type="candidate_route",
                entity_id=saved.id,
                scope_id=trip.scope_id,
                committed_version=saved.version,
                change_seq=ch.change_seq,
                deleted_at=None,
                snapshot=dto,
            )
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.set_anchor",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "trip_id": str(trip.id)},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=None,
            affected=affected,
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_STOP_UPDATE_DETAILS:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        stop_key = str(canonical_payload["stop_key"])
        existing_stop = next((s for s in route.main_stops if s.stop_key == stop_key), None)
        if existing_stop is None:
            raise _val_err(
                "body.payload.stop_key",
                "value_error",
                f"Stop '{stop_key}' does not exist on this candidate route.",
                blocking_reasons=["UNKNOWN_STOP_KEY"],
            )
        new_nights = int(canonical_payload.get("nights", existing_stop.nights))
        new_est = (
            (
                int(canonical_payload["estimated_minor"])
                if canonical_payload["estimated_minor"] is not None
                else None
            )
            if "estimated_minor" in canonical_payload
            else existing_stop.estimated_minor
        )
        new_ovl = (
            int(canonical_payload["overlap_lodging_minor"])
            if "overlap_lodging_minor" in canonical_payload
            else existing_stop.overlap_lodging_minor
        )
        new_tier = canonical_payload.get("spend_tier", existing_stop.spend_tier)
        new_notes = str(canonical_payload.get("notes", existing_stop.notes))
        candidate_stops = tuple(
            replace(
                s,
                nights=new_nights,
                estimated_minor=new_est,
                overlap_lodging_minor=new_ovl,
                spend_tier=new_tier,
                notes=new_notes,
            )
            if s.stop_key == stop_key
            else s
            for s in route.main_stops
        )
        candidate_route = replace(
            route, main_stops=candidate_stops, version=route.version + 1, updated_at=now
        )
        _assert_route_structurally_valid(candidate_route, trip_currency=trip.base_currency)

        await domain_uow.exploration.update_stop_details(
            route_id=route.id,
            stop_key=stop_key,
            nights=new_nights,
            estimated_minor=new_est,
            overlap_lodging_minor=new_ovl,
            spend_tier=new_tier,
            notes=new_notes,
            updated_at=now,
        )
        saved = await domain_uow.exploration.update_route_header(candidate_route)
        dto = saved.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.stop.update_details",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "stop_key": stop_key},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved.id,
                    scope_id=trip.scope_id,
                    committed_version=saved.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_TRANSIT_UPSERT:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        transit_key = str(canonical_payload["transit_key"])
        existing_tr = next((t for t in route.transits if t.transit_key == transit_key), None)
        if existing_tr is None:
            raise _val_err(
                "body.payload.transit_key",
                "value_error",
                f"Transit '{transit_key}' does not match an existing N-1 slot on this route.",
                blocking_reasons=["UNKNOWN_TRANSIT_KEY"],
            )
        updated_tr = replace(
            existing_tr,
            status=cast(TransitStatus, canonical_payload["status"]),
            options=_parse_transit_options(canonical_payload["options"], "body.payload.options"),
            selected_option_id=canonical_payload["selected_option_id"],
            estimated_minor=(
                int(canonical_payload["estimated_minor"])
                if canonical_payload["estimated_minor"] is not None
                else None
            ),
            estimated_duration_minutes=canonical_payload["estimated_duration_minutes"],
            overnight_kind=cast(OvernightKind, canonical_payload["overnight_kind"]),
            overnight_nights=int(canonical_payload["overnight_nights"]),
            included_in_main_ticket=bool(canonical_payload["included_in_main_ticket"]),
        )
        candidate_transits = tuple(
            updated_tr if t.transit_key == transit_key else t for t in route.transits
        )
        candidate_route = replace(
            route, transits=candidate_transits, version=route.version + 1, updated_at=now
        )
        _assert_route_structurally_valid(candidate_route, trip_currency=trip.base_currency)

        await domain_uow.exploration.update_transit(
            route_id=route.id, transit=updated_tr, updated_at=now
        )
        saved = await domain_uow.exploration.update_route_header(candidate_route)
        dto = saved.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.transit.upsert",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "transit_key": transit_key},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved.id,
                    scope_id=trip.scope_id,
                    committed_version=saved.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_DAY_TRIP_UPSERT:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        dt_key = str(canonical_payload["day_trip_key"])
        existing_dt = next((d for d in route.day_trips if d.day_trip_key == dt_key), None)
        new_dt = StoredCandidateDayTrip(
            id=existing_dt.id if existing_dt is not None else uuid4(),
            route_id=route.id,
            day_trip_key=dt_key,
            base_stop_key=str(canonical_payload["base_stop_key"]),
            city_code=str(canonical_payload["city_code"]),
            country_code=str(canonical_payload["country_code"]),
            estimated_minor=(
                int(canonical_payload["estimated_minor"])
                if canonical_payload["estimated_minor"] is not None
                else None
            ),
            notes=str(canonical_payload["notes"]),
        )
        next_dts = tuple([d for d in route.day_trips if d.day_trip_key != dt_key] + [new_dt])
        candidate_route = replace(
            route, day_trips=next_dts, version=route.version + 1, updated_at=now
        )
        _assert_route_structurally_valid(candidate_route, trip_currency=trip.base_currency)

        await domain_uow.exploration.upsert_day_trip(
            route_id=route.id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            day_trip=new_dt,
            now=now,
        )
        saved = await domain_uow.exploration.update_route_header(candidate_route)
        dto = saved.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.day_trip.upsert",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "day_trip_key": dt_key},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved.id,
                    scope_id=trip.scope_id,
                    committed_version=saved.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_COST_LINE_UPSERT:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        fx_snap = await _resolve_or_create_fx_snapshot(
            domain_uow,
            trip=trip,
            fx_snapshot_id=canonical_payload["fx_snapshot_id"],
            fx_snapshot_spec=canonical_payload["fx_snapshot"],
            now=now,
            field="body.payload",
        )
        line_key = str(canonical_payload["line_key"])
        existing_line = next((cl for cl in route.cost_lines if cl.line_key == line_key), None)
        new_line = StoredRouteCostLine(
            id=existing_line.id if existing_line is not None else uuid4(),
            route_id=route.id,
            line_key=line_key,
            level=cast(CostLevel, canonical_payload["level"]),
            source_ref_id=str(canonical_payload["source_ref_id"]),
            category=cast(CostCategory, canonical_payload["category"]),
            unit_basis=cast(UnitBasis, canonical_payload["unit_basis"]),
            unit_amount_minor=int(canonical_payload["unit_amount_minor"]),
            unit_currency=str(canonical_payload["unit_currency"]),
            currency_registry_version=str(canonical_payload["currency_registry_version"]),
            fx_snapshot_id=fx_snap.id,
            fx_snapshot=fx_snap,
            days_applied=int(canonical_payload["days_applied"]),
            nights_applied=int(canonical_payload["nights_applied"]),
            room_capacity=int(canonical_payload["room_capacity"]),
            vehicle_capacity=int(canonical_payload["vehicle_capacity"]),
            trips_count=int(canonical_payload["trips_count"]),
            included_in_main_ticket=bool(canonical_payload["included_in_main_ticket"]),
            country_code=canonical_payload["country_code"],
            is_reentry_surcharge=bool(canonical_payload["is_reentry_surcharge"]),
            notes=str(canonical_payload["notes"]),
        )
        next_lines = tuple([cl for cl in route.cost_lines if cl.line_key != line_key] + [new_line])
        candidate_route = replace(
            route, cost_lines=next_lines, version=route.version + 1, updated_at=now
        )
        _assert_route_structurally_valid(candidate_route, trip_currency=trip.base_currency)

        await domain_uow.exploration.upsert_cost_line(
            route_id=route.id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            line=new_line,
            now=now,
        )
        saved = await domain_uow.exploration.update_route_header(candidate_route)
        dto = saved.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.cost_line.upsert",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "line_key": line_key},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved.id,
                    scope_id=trip.scope_id,
                    committed_version=saved.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_COST_LINE_REMOVE:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        line_key = str(canonical_payload["line_key"])
        removed = await domain_uow.exploration.soft_delete_cost_line(
            route_id=route.id, line_key=line_key, deleted_at=now
        )
        if not removed:
            raise _val_err(
                "body.payload.line_key",
                "value_error",
                f"Cost line '{line_key}' was not found on this candidate route.",
                blocking_reasons=["COST_LINE_NOT_FOUND"],
            )
        updated = replace(route, version=route.version + 1, updated_at=now)
        saved = await domain_uow.exploration.update_route_header(updated)
        dto = saved.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.cost_line.remove",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "line_key": line_key},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved.id,
                    scope_id=trip.scope_id,
                    committed_version=saved.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.ROUTE_DELETE:
        route = await _require_mutable_route_for_update(
            domain_uow, route_id=entity_id, trip=trip, base_version=base_version
        )
        tombstoned = replace(
            route,
            is_anchor=False,
            version=route.version + 1,
            deleted_at=now,
            updated_at=now,
        )
        saved = await domain_uow.exploration.update_route_header(tombstoned)
        tombstone_dto = saved.to_tombstone_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved.id,
            change_type=SyncChangeType.TOMBSTONE.value,
            entity_version=saved.version,
            origin_operation_id=operation_id,
            payload_json=tombstone_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.delete",
            target_type="candidate_route",
            target_id=str(saved.id),
            before_version=route.version,
            after_version=saved.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "trip_id": str(trip.id)},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved.id,
            trip=trip,
            primary_version=saved.version,
            primary_deleted_at=saved.deleted_at,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved.id,
                    scope_id=trip.scope_id,
                    committed_version=saved.version,
                    change_seq=ch.change_seq,
                    deleted_at=saved.deleted_at,
                    snapshot=tombstone_dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.TRIP_FINALIZE_ROUTE:
        route_id = UUID(str(canonical_payload["candidate_route_id"]))
        target_route = await domain_uow.exploration.get_route_by_id(route_id=route_id)
        existing_plan = await domain_uow.itinerary.get_plan_by_trip_id_for_update(trip_id=trip.id)
        existing_budget = await domain_uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)
        if (
            target_route is None
            or target_route.trip_id != trip.id
            or target_route.deleted_at is not None
        ):
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="Target candidate route was not found on this trip.",
            )
        route = target_route

        bundle = _build_server_bundle(
            trip=trip, route=route, plan=existing_plan, budget=existing_budget
        )
        if trip.deleted_at is not None or trip.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip version conflict during route finalization.",
                extensions={
                    "conflict_entity_type": "trip",
                    "conflict_entity_id": str(trip.id),
                    "server_version": trip.version,
                    "server_snapshot": trip.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        exp_versions: dict[str, int] = canonical_payload["expected_versions"]
        if (
            "candidate_route_version" in exp_versions
            and route.version != exp_versions["candidate_route_version"]
        ):
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Candidate route version conflict during finalization.",
                extensions={
                    "conflict_entity_type": "candidate_route",
                    "conflict_entity_id": str(route.id),
                    "server_version": route.version,
                    "server_snapshot": route.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        if (
            "plan_revision" in exp_versions
            and existing_plan is not None
            and existing_plan.plan_revision != exp_versions["plan_revision"]
        ):
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip plan revision conflict during finalization.",
                extensions={
                    "conflict_entity_type": "trip_plan",
                    "conflict_entity_id": str(existing_plan.id),
                    "server_version": existing_plan.plan_revision,
                    "server_snapshot": existing_plan.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        if (
            "budget_version" in exp_versions
            and existing_budget is not None
            and existing_budget.version != exp_versions["budget_version"]
        ):
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip budget version conflict during finalization.",
                extensions={
                    "conflict_entity_type": "trip_budget",
                    "conflict_entity_id": str(existing_budget.id),
                    "server_version": existing_budget.version,
                    "server_snapshot": existing_budget.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        if trip.status != TripStatus.EXPLORING:
            raise _val_err(
                "body.entity_id",
                "value_error",
                "Trip must be in EXPLORING state to finalize a candidate route.",
                blocking_reasons=["INVALID_STATE_TRANSITION"],
            )

        plan_uuid = (
            existing_plan.id
            if existing_plan is not None
            else (
                UUID(str(canonical_payload["plan_id"]))
                if canonical_payload["plan_id"] is not None
                else uuid4()
            )
        )
        budget_uuid = (
            existing_budget.id
            if existing_budget is not None
            else (
                UUID(str(canonical_payload["budget_id"]))
                if canonical_payload["budget_id"] is not None
                else uuid4()
            )
        )
        domain_route = route.to_domain(trip_currency=trip.base_currency)
        existing_domain_plan = (
            existing_plan.to_domain(
                trip_state="PLANNING",
                baseline_status=(
                    existing_budget.initial_target_budget_status
                    if existing_budget is not None
                    else "UNSET"
                ),
                baseline_minor=(
                    existing_budget.initial_target_budget_minor
                    if existing_budget is not None
                    else None
                ),
                forecast_revision=(
                    existing_budget.forecast_revision if existing_budget is not None else 1
                ),
            )
            if existing_plan is not None
            else None
        )
        decisions_obj = RefinalizeDecisions(
            hard_booking_actions=tuple(
                (str(pair[0]), cast(HardBookingAction, pair[1]))
                for pair in canonical_payload["decisions"]
            )
        )
        try:
            finalized_domain_plan = finalize_candidate_route(
                domain_route,
                plan_id=str(plan_uuid),
                existing_plan=existing_domain_plan,
                decisions=decisions_obj,
            )
        except IncompleteCandidateRouteError as exc:
            raise _val_err(
                "body.payload.candidate_route_id",
                "value_error",
                exc.message,
                blocking_reasons=list(exc.issues),
            ) from exc
        except DecisionRequiredError as exc:
            req_dec: list[str] = []
            if existing_domain_plan is not None:
                prev = preview_refinalize_candidate_route(domain_route, existing_domain_plan)
                req_dec = sorted(
                    set(prev.displaced_hard_booking_ids)
                    | set(prev.displaced_hard_schedule_item_ids)
                )
            raise _val_err(
                "body.payload.decisions",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
                required_decisions=req_dec or None,
            ) from exc
        except (HardBookingProtectionError, RouteInvariantError) as exc:
            raise _val_err(
                "body.payload",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc

        plan_changed = (
            existing_plan is None
            or finalized_domain_plan.plan_revision != existing_plan.plan_revision
        )
        estimate_items = await _build_estimate_items_for_route(
            domain_uow,
            trip=trip,
            route=route,
            domain_plan=finalized_domain_plan,
            budget_state_id=budget_uuid,
            now=now,
        )
        estimates_changed = existing_budget is None or _budget_projection_signature(
            estimate_items
        ) != _budget_projection_signature(existing_budget.estimates)
        # BR-01.9: Any plan/assumption change (travelers, dates/duration, structure) OR estimate
        # change creates a new forecast revision while keeping an already-SET baseline immutable.
        budget_changed = existing_budget is None or plan_changed or estimates_changed
        is_exact_restore = (not plan_changed) and (not estimates_changed)

        # If costs changed while structure matched an existing plan (e.g. an UNSET known-route
        # mirror with a newly added cost line), enforce standard completeness before finalizing.
        if budget_changed and not plan_changed:
            route_val = route.validate(trip_currency=trip.base_currency)
            if not route_val.is_complete_for_standard_finalize:
                raise _val_err(
                    "body.payload.candidate_route_id",
                    "value_error",
                    "Candidate route estimate is incomplete for standard finalization.",
                    blocking_reasons=list(route_val.completeness_issues),
                )

        # AC-01.24: Adopt the finalized route's traveler assumption without changing memberships.
        updated_trip = replace(
            trip,
            status=TripStatus.PLANNING,
            expected_travelers=route.expected_travelers,
            version=trip.version + 1,
            updated_at=now,
        )
        saved_trip = await domain_uow.sync.update_trip(updated_trip)
        trip_dto = saved_trip.to_sync_dto(protocol_version=sync_protocol_version)
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip",
            entity_id=saved_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_trip.version,
            origin_operation_id=operation_id,
            payload_json=saved_trip.to_v3_sync_dto(),
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=saved_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        affected = [
            AffectedEntityAck(
                entity_type="trip",
                entity_id=saved_trip.id,
                scope_id=trip.scope_id,
                committed_version=saved_trip.version,
                change_seq=trip_ch.change_seq,
                deleted_at=None,
                snapshot=trip_dto,
            )
        ]

        if plan_changed:
            stored_plan = _domain_plan_to_stored(
                domain_plan=finalized_domain_plan,
                plan_uuid=plan_uuid,
                trip=saved_trip,
                source_route_id=route.id,
                created_at=existing_plan.created_at if existing_plan is not None else now,
                now=now,
                existing_plan=existing_plan,
            )
            fin_plan_diff = await domain_uow.itinerary.upsert_plan_snapshot_with_diff(
                stored_plan, retired_at=now
            )
            saved_plan = fin_plan_diff.plan
            plan_dto = saved_plan.to_sync_dto()
            plan_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="trip_plan",
                entity_id=saved_plan.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=saved_plan.plan_revision,
                origin_operation_id=operation_id,
                payload_json=plan_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="trip_plan",
                    entity_id=saved_plan.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_plan.plan_revision,
                    change_seq=plan_ch.change_seq,
                    deleted_at=None,
                    snapshot=plan_dto,
                )
            )
            await emit_plan_diff_sync_changes(
                domain_uow,
                trip=saved_trip,
                diff=fin_plan_diff,
                operation_id=operation_id,
                now=now,
                sync_protocol_version=sync_protocol_version,
                affected=affected,
            )

        if budget_changed:
            forecast_total_minor = sum(
                item.converted_trip_minor
                for item in estimate_items
                if item.is_active and not item.included_in_main_ticket
            )
            if existing_budget is None:
                rev_snap = StoredForecastRevisionSnapshot(
                    id=uuid4(),
                    budget_state_id=budget_uuid,
                    trip_id=saved_trip.id,
                    scope_id=saved_trip.scope_id,
                    owner_account_id=saved_trip.owner_account_id,
                    revision=1,
                    recorded_at_utc=now,
                    reason="STANDARD_FINALIZE",
                    forecast_total_minor=forecast_total_minor,
                    unbooked_estimates_minor=forecast_total_minor,
                    confirmed_bookings_minor=0,
                    created_at=now,
                )
                new_budget = StoredTripBudgetState(
                    id=budget_uuid,
                    trip_id=saved_trip.id,
                    scope_id=saved_trip.scope_id,
                    owner_account_id=saved_trip.owner_account_id,
                    trip_currency=saved_trip.base_currency,
                    currency_registry_version=saved_trip.currency_registry_version,
                    initial_target_budget_status="SET",
                    initial_target_budget_minor=forecast_total_minor,
                    baseline_set_at_utc=now,
                    baseline_source_revision=1,
                    forecast_revision=1,
                    version=1,
                    created_at=now,
                    updated_at=now,
                    estimates=tuple(estimate_items),
                    forecast_history=(rev_snap,),
                )
                saved_budget = await domain_uow.finance.create_budget_state(new_budget)
            else:
                next_forecast_rev = existing_budget.forecast_revision + 1
                await domain_uow.finance.replace_budget_estimates(
                    budget_state_id=existing_budget.id,
                    items=estimate_items,
                    retired_at=now,
                )
                await domain_uow.finance.append_forecast_revision(
                    StoredForecastRevisionSnapshot(
                        id=uuid4(),
                        budget_state_id=existing_budget.id,
                        trip_id=saved_trip.id,
                        scope_id=saved_trip.scope_id,
                        owner_account_id=saved_trip.owner_account_id,
                        revision=next_forecast_rev,
                        recorded_at_utc=now,
                        reason="REFINALIZATION_FORECAST_UPDATE",
                        forecast_total_minor=forecast_total_minor,
                        unbooked_estimates_minor=forecast_total_minor,
                        confirmed_bookings_minor=0,
                        created_at=now,
                    )
                )
                # Preserve immutable InitialTargetBaseline once SET (BR-01.9); lock SET if UNSET.
                if existing_budget.initial_target_budget_status == "SET":
                    next_budget = replace(
                        existing_budget,
                        forecast_revision=next_forecast_rev,
                        version=existing_budget.version + 1,
                        updated_at=now,
                    )
                else:
                    next_budget = replace(
                        existing_budget,
                        initial_target_budget_status="SET",
                        initial_target_budget_minor=forecast_total_minor,
                        baseline_set_at_utc=now,
                        baseline_source_revision=next_forecast_rev,
                        forecast_revision=next_forecast_rev,
                        version=existing_budget.version + 1,
                        updated_at=now,
                    )
                saved_budget = await domain_uow.finance.update_budget_state(next_budget)

            budget_dto = saved_budget.to_sync_dto()
            budget_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="trip_budget",
                entity_id=saved_budget.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=saved_budget.version,
                origin_operation_id=operation_id,
                payload_json=budget_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="trip_budget",
                    entity_id=saved_budget.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_budget.version,
                    change_seq=budget_ch.change_seq,
                    deleted_at=None,
                    snapshot=budget_dto,
                )
            )

        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.finalize_route",
            target_type="trip",
            target_id=str(saved_trip.id),
            before_version=trip.version,
            after_version=saved_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "device_id": device_id,
                "candidate_route_id": str(route.id),
                "exact_restore": is_exact_restore,
            },
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="trip",
            primary_entity_id=saved_trip.id,
            trip=saved_trip,
            primary_version=saved_trip.version,
            primary_deleted_at=None,
            affected=affected,
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.TRIP_START_KNOWN_ROUTE:
        route_id = UUID(str(canonical_payload["candidate_route_id"]))
        known_route = await domain_uow.exploration.get_route_by_id(route_id=route_id)
        existing_plan = await domain_uow.itinerary.get_plan_by_trip_id_for_update(trip_id=trip.id)
        existing_budget = await domain_uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)
        if (
            known_route is None
            or known_route.trip_id != trip.id
            or known_route.deleted_at is not None
        ):
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="Target candidate route was not found on this trip.",
            )
        route = known_route
        bundle = _build_server_bundle(
            trip=trip, route=route, plan=existing_plan, budget=existing_budget
        )
        if trip.deleted_at is not None or trip.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip version conflict during known-route shortcut.",
                extensions={
                    "conflict_entity_type": "trip",
                    "conflict_entity_id": str(trip.id),
                    "server_version": trip.version,
                    "server_snapshot": trip.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        exp_versions = canonical_payload["expected_versions"]
        if (
            "candidate_route_version" in exp_versions
            and route.version != exp_versions["candidate_route_version"]
        ):
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Candidate route version conflict during known-route shortcut.",
                extensions={
                    "conflict_entity_type": "candidate_route",
                    "conflict_entity_id": str(route.id),
                    "server_version": route.version,
                    "server_snapshot": route.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        if trip.status != TripStatus.EXPLORING or existing_plan is not None:
            raise _val_err(
                "body.entity_id",
                "value_error",
                "Known-route shortcut is only available on EXPLORING trips with no existing plan.",
                blocking_reasons=[
                    "PLAN_ALREADY_EXISTS" if existing_plan else "INVALID_STATE_TRANSITION"
                ],
            )

        plan_uuid = (
            UUID(str(canonical_payload["plan_id"]))
            if canonical_payload["plan_id"] is not None
            else uuid4()
        )
        budget_uuid = (
            UUID(str(canonical_payload["budget_id"]))
            if canonical_payload["budget_id"] is not None
            else uuid4()
        )
        domain_route = route.to_domain(trip_currency=trip.base_currency)
        try:
            known_domain_plan = start_planning_from_known_route(
                domain_route, plan_id=str(plan_uuid)
            )
        except RouteInvariantError as exc:
            raise _val_err(
                "body.payload.candidate_route_id",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc

        # AC-01.24: Adopt the finalized route's traveler assumption without changing memberships.
        updated_trip = replace(
            trip,
            status=TripStatus.PLANNING,
            expected_travelers=route.expected_travelers,
            version=trip.version + 1,
            updated_at=now,
        )
        saved_trip = await domain_uow.sync.update_trip(updated_trip)
        stored_plan = _domain_plan_to_stored(
            domain_plan=known_domain_plan,
            plan_uuid=plan_uuid,
            trip=saved_trip,
            source_route_id=route.id,
            created_at=now,
            now=now,
        )
        known_plan_diff = await domain_uow.itinerary.upsert_plan_snapshot_with_diff(
            stored_plan, retired_at=now
        )
        saved_plan = known_plan_diff.plan

        estimate_items = await _build_estimate_items_for_route(
            domain_uow,
            trip=saved_trip,
            route=route,
            domain_plan=known_domain_plan,
            budget_state_id=budget_uuid,
            now=now,
        )
        forecast_total_minor = sum(
            item.converted_trip_minor
            for item in estimate_items
            if item.is_active and not item.included_in_main_ticket
        )
        rev_snap = StoredForecastRevisionSnapshot(
            id=uuid4(),
            budget_state_id=budget_uuid,
            trip_id=saved_trip.id,
            scope_id=saved_trip.scope_id,
            owner_account_id=saved_trip.owner_account_id,
            revision=1,
            recorded_at_utc=now,
            reason="KNOWN_ROUTE_SHORTCUT",
            forecast_total_minor=forecast_total_minor,
            unbooked_estimates_minor=forecast_total_minor,
            confirmed_bookings_minor=0,
            created_at=now,
        )
        # EC-01.1: Baseline starts strictly UNSET (None, never 0).
        new_budget = StoredTripBudgetState(
            id=budget_uuid,
            trip_id=saved_trip.id,
            scope_id=saved_trip.scope_id,
            owner_account_id=saved_trip.owner_account_id,
            trip_currency=saved_trip.base_currency,
            currency_registry_version=saved_trip.currency_registry_version,
            initial_target_budget_status="UNSET",
            initial_target_budget_minor=None,
            baseline_set_at_utc=None,
            baseline_source_revision=None,
            forecast_revision=1,
            version=1,
            created_at=now,
            updated_at=now,
            estimates=tuple(estimate_items),
            forecast_history=(rev_snap,),
        )
        saved_budget = await domain_uow.finance.create_budget_state(new_budget)

        trip_dto = saved_trip.to_sync_dto(protocol_version=sync_protocol_version)
        plan_dto = saved_plan.to_sync_dto()
        budget_dto = saved_budget.to_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip",
            entity_id=saved_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_trip.version,
            origin_operation_id=operation_id,
            payload_json=saved_trip.to_v3_sync_dto(),
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=saved_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        plan_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip_plan",
            entity_id=saved_plan.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_plan.plan_revision,
            origin_operation_id=operation_id,
            payload_json=plan_dto,
            occurred_at=now,
        )
        budget_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip_budget",
            entity_id=saved_budget.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_budget.version,
            origin_operation_id=operation_id,
            payload_json=budget_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.start_known_route",
            target_type="trip",
            target_id=str(saved_trip.id),
            before_version=trip.version,
            after_version=saved_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "candidate_route_id": str(route.id)},
        )
        known_affected = [
            AffectedEntityAck(
                entity_type="trip",
                entity_id=saved_trip.id,
                scope_id=trip.scope_id,
                committed_version=saved_trip.version,
                change_seq=trip_ch.change_seq,
                deleted_at=None,
                snapshot=trip_dto,
            ),
            AffectedEntityAck(
                entity_type="trip_plan",
                entity_id=saved_plan.id,
                scope_id=trip.scope_id,
                committed_version=saved_plan.plan_revision,
                change_seq=plan_ch.change_seq,
                deleted_at=None,
                snapshot=plan_dto,
            ),
            AffectedEntityAck(
                entity_type="trip_budget",
                entity_id=saved_budget.id,
                scope_id=trip.scope_id,
                committed_version=saved_budget.version,
                change_seq=budget_ch.change_seq,
                deleted_at=None,
                snapshot=budget_dto,
            ),
        ]
        await emit_plan_diff_sync_changes(
            domain_uow,
            trip=saved_trip,
            diff=known_plan_diff,
            operation_id=operation_id,
            now=now,
            sync_protocol_version=sync_protocol_version,
            affected=known_affected,
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="trip",
            primary_entity_id=saved_trip.id,
            trip=saved_trip,
            primary_version=saved_trip.version,
            primary_deleted_at=None,
            affected=known_affected,
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.TRIP_RETURN_TO_EXPLORING:
        existing_plan = await domain_uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
        existing_budget = await domain_uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)
        bundle = _build_server_bundle(trip=trip, plan=existing_plan, budget=existing_budget)
        if trip.deleted_at is not None or trip.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip version conflict during return to exploring.",
                extensions={
                    "conflict_entity_type": "trip",
                    "conflict_entity_id": str(trip.id),
                    "server_version": trip.version,
                    "server_snapshot": trip.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        exp_versions = canonical_payload["expected_versions"]
        if (
            "plan_revision" in exp_versions
            and existing_plan is not None
            and existing_plan.plan_revision != exp_versions["plan_revision"]
        ):
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip plan revision conflict during return to exploring.",
                extensions={
                    "conflict_entity_type": "trip_plan",
                    "conflict_entity_id": str(existing_plan.id),
                    "server_version": existing_plan.plan_revision,
                    "server_snapshot": existing_plan.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        if trip.status != TripStatus.PLANNING or existing_plan is None:
            raise _val_err(
                "body.entity_id",
                "value_error",
                "Only PLANNING trips with an active TripPlan may return to EXPLORING.",
                blocking_reasons=["INVALID_STATE_TRANSITION"],
            )

        new_route_id = UUID(str(canonical_payload["new_route_id"]))
        colliding = await domain_uow.exploration.get_route_by_id(route_id=new_route_id)
        if colliding is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Target mirrored candidate route ID already exists.",
                extensions={
                    "conflict_entity_type": "candidate_route",
                    "conflict_entity_id": str(colliding.id),
                    "server_version": colliding.version,
                    "server_snapshot": colliding.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )

        domain_plan = existing_plan.to_domain(
            trip_state="PLANNING",
            baseline_status=(
                existing_budget.initial_target_budget_status
                if existing_budget is not None
                else "UNSET"
            ),
            baseline_minor=(
                existing_budget.initial_target_budget_minor if existing_budget is not None else None
            ),
            forecast_revision=(
                existing_budget.forecast_revision if existing_budget is not None else 1
            ),
        )
        projected = return_plan_to_exploring(domain_plan, new_route_id=str(new_route_id))
        route_title = (
            str(canonical_payload["title"])
            if canonical_payload["title"] is not None
            else f"{trip.title} (Plan rev {existing_plan.plan_revision})"[:160]
        )
        mirrored_stops = tuple(
            StoredCandidateStop(
                id=uuid4(),
                route_id=new_route_id,
                stop_key=s.stop_id,
                position=idx,
                city_code=s.city_code,
                country_code=s.country_code,
                timezone=s.timezone,
                nights=s.nights,
                estimated_minor=s.estimated_minor,
                overlap_lodging_minor=s.overlap_lodging_minor,
                spend_tier=None,
                notes="",
            )
            for idx, s in enumerate(projected.main_stops)
        )
        mirrored_transits = tuple(
            StoredCandidateTransit(
                id=uuid4(),
                route_id=new_route_id,
                transit_key=t.transit_id,
                position=idx,
                from_stop_key=t.from_stop_id,
                to_stop_key=t.to_stop_id,
                status=t.status,
                options=t.options,
                selected_option_id=t.selected_option_id,
                estimated_minor=t.estimated_minor,
                estimated_duration_minutes=t.estimated_duration_minutes,
                overnight_kind=t.overnight_kind,
                overnight_nights=t.overnight_nights,
                included_in_main_ticket=t.included_in_main_ticket,
            )
            for idx, t in enumerate(projected.transits)
        )
        mirrored_day_trips = tuple(
            StoredCandidateDayTrip(
                id=uuid4(),
                route_id=new_route_id,
                day_trip_key=d.day_trip_id,
                base_stop_key=d.base_stop_id,
                city_code=d.city_code,
                country_code=d.country_code,
                estimated_minor=d.estimated_minor,
                notes=d.notes,
            )
            for d in projected.day_trips
        )
        mirrored_cost_lines = _project_budget_cost_lines_for_mirror(
            existing_budget=existing_budget,
            existing_plan=existing_plan,
            mirrored_stops=mirrored_stops,
            mirrored_transits=mirrored_transits,
            mirrored_day_trips=mirrored_day_trips,
            new_route_id=new_route_id,
        )
        mirrored_route = StoredCandidateRoute(
            id=new_route_id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            title=route_title,
            notes="",
            is_anchor=False,
            total_days=projected.total_days,
            expected_travelers=projected.expected_travelers,
            start_boundary=projected.start_boundary,
            end_boundary=projected.end_boundary,
            day_budget_contexts=projected.day_budget_contexts,
            displaced_transits=(),
            source_plan_revision_id=projected.source_plan_revision_id,
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
            main_stops=mirrored_stops,
            transits=mirrored_transits,
            day_trips=mirrored_day_trips,
            cost_lines=mirrored_cost_lines,
        )
        try:
            saved_route = await domain_uow.exploration.create_route(mirrored_route)
        except DuplicateRouteIdentifierError as exc:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Target mirrored candidate route identifier is unavailable.",
            ) from exc

        updated_trip = replace(
            trip,
            status=TripStatus.EXPLORING,
            version=trip.version + 1,
            updated_at=now,
        )
        saved_trip = await domain_uow.sync.update_trip(updated_trip)
        trip_dto = saved_trip.to_sync_dto(protocol_version=sync_protocol_version)
        route_dto = saved_route.to_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip",
            entity_id=saved_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_trip.version,
            origin_operation_id=operation_id,
            payload_json=saved_trip.to_v3_sync_dto(),
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=saved_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await cancel_plan_tzdb_outbox(domain_uow, plan_id=existing_plan.id)
        route_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=saved_route.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_route.version,
            origin_operation_id=operation_id,
            payload_json=route_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.return_to_exploring",
            target_type="trip",
            target_id=str(saved_trip.id),
            before_version=trip.version,
            after_version=saved_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "mirrored_route_id": str(saved_route.id)},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="trip",
            primary_entity_id=saved_trip.id,
            trip=saved_trip,
            primary_version=saved_trip.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=saved_trip.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_trip.version,
                    change_seq=trip_ch.change_seq,
                    deleted_at=None,
                    snapshot=trip_dto,
                ),
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved_route.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_route.version,
                    change_seq=route_ch.change_seq,
                    deleted_at=None,
                    snapshot=route_dto,
                ),
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.BUDGET_CONFIRM_INITIAL_BASELINE:
        if trip.deleted_at is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Owning trip has been deleted.",
                extensions={
                    "conflict_entity_type": "trip",
                    "conflict_entity_id": str(trip.id),
                    "server_version": trip.version,
                    "server_snapshot": trip.to_sync_dto(),
                },
            )
        if trip.status not in {TripStatus.PLANNING, TripStatus.ACTIVE}:
            raise _val_err(
                "body.entity_id",
                "value_error",
                "Budget baseline can only be confirmed while the trip is PLANNING or ACTIVE.",
                blocking_reasons=["TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE"],
            )
        budget = await domain_uow.finance.get_budget_state_by_id(budget_id=entity_id)
        if budget is None or budget.trip_id != trip.id:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Trip budget state was not found.")
        if budget.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip budget version conflict; refresh and retry.",
                extensions={
                    "conflict_entity_type": "trip_budget",
                    "conflict_entity_id": str(budget.id),
                    "server_version": budget.version,
                    "server_snapshot": budget.to_sync_dto(),
                },
            )
        domain_budget = budget.to_domain()
        target_override = canonical_payload["target_amount_minor"]
        if target_override is not None:
            if domain_budget.baseline_status == "SET":
                raise _val_err(
                    "body.entity_id",
                    "value_error",
                    "Initial target budget baseline is immutable once SET (BR-01.9).",
                    blocking_reasons=["BASELINE_ALREADY_SET"],
                )
            override_minor = int(target_override)
            Money(
                amount_minor=override_minor,
                currency=trip.base_currency,
                currency_registry_version=trip.currency_registry_version,
            )
            current_report = budget.to_three_view_report()
            baseline_minor = override_minor
            next_rev = budget.forecast_revision + 1
            forecast_total = current_report.current_forecast_minor
            unbooked_minor = current_report.unbooked_estimates_minor
            confirmed_minor = current_report.confirmed_bookings_minor
        else:
            try:
                confirmed_domain = confirm_initial_complete_estimate(
                    domain_budget,
                    estimates=domain_budget.estimates,
                    confirmed_at_utc=format_utc_iso(now),
                )
            except MoneyDomainError as exc:
                raise _val_err(
                    "body.payload",
                    "value_error",
                    exc.message,
                    blocking_reasons=[exc.code],
                ) from exc
            if confirmed_domain.initial_target_budget_minor is None:
                raise RuntimeError("Confirmed baseline missing initial_target_budget_minor.")
            baseline_minor = confirmed_domain.initial_target_budget_minor
            next_rev = confirmed_domain.forecast_revision
            last_snap = confirmed_domain.forecast_history[-1]
            forecast_total = last_snap.forecast_total_minor
            unbooked_minor = last_snap.unbooked_estimates_minor
            confirmed_minor = last_snap.confirmed_bookings_minor

        await domain_uow.finance.append_forecast_revision(
            StoredForecastRevisionSnapshot(
                id=uuid4(),
                budget_state_id=budget.id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=trip.owner_account_id,
                revision=next_rev,
                recorded_at_utc=now,
                reason="INITIAL_BASELINE_CONFIRMED",
                forecast_total_minor=forecast_total,
                unbooked_estimates_minor=unbooked_minor,
                confirmed_bookings_minor=confirmed_minor,
                created_at=now,
            )
        )
        updated_budget = replace(
            budget,
            initial_target_budget_status="SET",
            initial_target_budget_minor=baseline_minor,
            baseline_set_at_utc=now,
            baseline_source_revision=next_rev,
            forecast_revision=next_rev,
            version=budget.version + 1,
            updated_at=now,
        )
        saved_budget = await domain_uow.finance.update_budget_state(updated_budget)
        budget_dto = saved_budget.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip_budget",
            entity_id=saved_budget.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_budget.version,
            origin_operation_id=operation_id,
            payload_json=budget_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="budget.confirm_initial_baseline",
            target_type="trip_budget",
            target_id=str(saved_budget.id),
            before_version=budget.version,
            after_version=saved_budget.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "trip_id": str(trip.id)},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="trip_budget",
            primary_entity_id=saved_budget.id,
            trip=trip,
            primary_version=saved_budget.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="trip_budget",
                    entity_id=saved_budget.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_budget.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=budget_dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    # SyncCommandType.BUDGET_ESTIMATE_UPSERT
    if trip.deleted_at is not None:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Owning trip has been deleted.",
            extensions={
                "conflict_entity_type": "trip",
                "conflict_entity_id": str(trip.id),
                "server_version": trip.version,
                "server_snapshot": trip.to_sync_dto(),
            },
        )
    if trip.status not in {TripStatus.PLANNING, TripStatus.ACTIVE}:
        raise _val_err(
            "body.entity_id",
            "value_error",
            "Budget estimates can only be updated while the trip is PLANNING or ACTIVE.",
            blocking_reasons=["TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE"],
        )
    budget = await domain_uow.finance.get_budget_state_by_id(budget_id=entity_id)
    if budget is None or budget.trip_id != trip.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Trip budget state was not found.")
    if budget.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Trip budget version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_budget",
                "conflict_entity_id": str(budget.id),
                "server_version": budget.version,
                "server_snapshot": budget.to_sync_dto(),
            },
        )
    fx_snap = await _resolve_or_create_fx_snapshot(
        domain_uow,
        trip=trip,
        fx_snapshot_id=canonical_payload["fx_snapshot_id"],
        fx_snapshot_spec=canonical_payload["fx_snapshot"],
        now=now,
        field="body.payload",
    )
    src_money = Money(
        amount_minor=int(canonical_payload["source_amount_minor"]),
        currency=str(canonical_payload["source_currency"]),
        currency_registry_version=str(canonical_payload["currency_registry_version"]),
    )
    try:
        converted = convert_money(src_money, fx_snap.to_domain())
    except MoneyDomainError as exc:
        raise _val_err(
            "body.payload",
            "value_error",
            exc.message,
            blocking_reasons=[exc.code],
        ) from exc

    est_key = str(canonical_payload["estimate_key"])
    est_level = cast(CostLevel, canonical_payload["level"])
    est_source_ref = str(canonical_payload["source_ref_id"])
    existing_est = next((e for e in budget.estimates if e.estimate_key == est_key), None)
    est_country_code: str | None = canonical_payload["country_code"]
    reentry_override: bool | None = canonical_payload["is_reentry_surcharge"]
    if est_level == "COUNTRY_VISA":
        if est_country_code is None:
            if (
                existing_est is not None
                and existing_est.level == "COUNTRY_VISA"
                and existing_est.country_code is not None
            ):
                est_country_code = existing_est.country_code
            elif len(est_source_ref) == 2 and est_source_ref.isalpha():
                est_country_code = est_source_ref.upper()
            else:
                raise _val_err(
                    "body.payload.country_code",
                    "value_error",
                    "COUNTRY_VISA estimate requires an explicit ISO-2 country_code.",
                    blocking_reasons=["MISSING_VISA_COUNTRY_CODE"],
                )
        est_is_reentry = (
            reentry_override
            if reentry_override is not None
            else (
                existing_est.is_reentry_surcharge
                if existing_est is not None and existing_est.level == "COUNTRY_VISA"
                else False
            )
        )
    else:
        est_is_reentry = bool(reentry_override) if reentry_override is not None else False

    new_estimate_item = StoredBudgetEstimateItem(
        id=existing_est.id if existing_est is not None else uuid4(),
        budget_state_id=budget.id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=trip.owner_account_id,
        estimate_key=est_key,
        level=est_level,
        source_ref_id=est_source_ref,
        category=cast(CostCategory, canonical_payload["category"]),
        unit_basis="GROUP_FLAT",
        unit_amount_minor=src_money.amount_minor,
        days_applied=1,
        nights_applied=0,
        room_capacity=2,
        vehicle_capacity=4,
        trips_count=1,
        source_amount_minor=src_money.amount_minor,
        source_currency=src_money.currency,
        converted_trip_minor=converted.converted.amount_minor,
        trip_currency=budget.trip_currency,
        currency_registry_version=str(canonical_payload["currency_registry_version"]),
        fx_snapshot_id=fx_snap.id,
        fx_snapshot=fx_snap,
        included_in_main_ticket=bool(canonical_payload["included_in_main_ticket"]),
        country_code=est_country_code,
        is_reentry_surcharge=est_is_reentry,
        is_active=bool(canonical_payload["is_active"]),
        notes=str(canonical_payload["notes"]),
        created_at=existing_est.created_at if existing_est is not None else now,
        updated_at=now,
    )
    next_estimates = tuple(
        [e for e in budget.estimates if e.estimate_key != est_key] + [new_estimate_item]
    )
    try:
        updated_domain = update_forecast_estimates(
            budget.to_domain(),
            estimates=tuple(est.to_domain() for est in next_estimates),
            updated_at_utc=format_utc_iso(now),
            reason=str(canonical_payload["reason"]),
        )
    except MoneyDomainError as exc:
        raise _val_err(
            "body.payload",
            "value_error",
            exc.message,
            blocking_reasons=[exc.code],
        ) from exc

    await domain_uow.finance.upsert_budget_estimate(new_estimate_item)
    latest_rev = updated_domain.forecast_history[-1]
    await domain_uow.finance.append_forecast_revision(
        StoredForecastRevisionSnapshot(
            id=uuid4(),
            budget_state_id=budget.id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            revision=latest_rev.revision,
            recorded_at_utc=now,
            reason=latest_rev.reason,
            forecast_total_minor=latest_rev.forecast_total_minor,
            unbooked_estimates_minor=latest_rev.unbooked_estimates_minor,
            confirmed_bookings_minor=latest_rev.confirmed_bookings_minor,
            created_at=now,
        )
    )
    saved_budget = await domain_uow.finance.update_budget_state(
        replace(
            budget,
            forecast_revision=updated_domain.forecast_revision,
            version=budget.version + 1,
            updated_at=now,
        )
    )
    budget_dto = saved_budget.to_sync_dto()
    ch = await domain_uow.sync.append_sync_change(
        scope_id=trip.scope_id,
        entity_type="trip_budget",
        entity_id=saved_budget.id,
        change_type=SyncChangeType.UPSERT.value,
        entity_version=saved_budget.version,
        origin_operation_id=operation_id,
        payload_json=budget_dto,
        occurred_at=now,
    )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="budget.estimate.upsert",
        target_type="trip_budget",
        target_id=str(saved_budget.id),
        before_version=budget.version,
        after_version=saved_budget.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"device_id": device_id, "estimate_key": est_key},
    )
    return _build_idempotent_output(
        operation_id=operation_id,
        primary_entity_type="trip_budget",
        primary_entity_id=saved_budget.id,
        trip=trip,
        primary_version=saved_budget.version,
        primary_deleted_at=None,
        affected=[
            AffectedEntityAck(
                entity_type="trip_budget",
                entity_id=saved_budget.id,
                scope_id=trip.scope_id,
                committed_version=saved_budget.version,
                change_seq=ch.change_seq,
                deleted_at=None,
                snapshot=budget_dto,
            )
        ],
        now=now,
        status_code=200,
        ctx=ctx,
    )
