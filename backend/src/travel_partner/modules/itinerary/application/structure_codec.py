"""Pure application-layer codec for TripPlan structural preview/apply & date materialization.

Validates and canonicalizes all 10 `StructureCommand` variants, `StructureChangeDecisions`,
and `TIME-01` date materialization inputs/resolutions strictly (`extra="forbid"`), and
serializes previews consistently for both HTTP preview routes and `409 REPREVIEW_REQUIRED`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Any, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.exploration.domain.entities import (
    DayTripAction,
    DurationStrategy,
    HardBookingAction,
    TransitDataAction,
    compute_jcs_sha256,
    normalize_city,
    normalize_country,
)
from travel_partner.modules.itinerary.domain.entities import (
    DayTripDestination,
    TripLeg,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredMaterializedEvent,
    StoredTripPlan,
)
from travel_partner.modules.itinerary.domain.structure import (
    AddDayTripCommand,
    ApplyScheduleProposalCommand,
    DayTripDecision,
    DemoteTripLegToDayTripCommand,
    FullDaySwapCommand,
    InsertTripLegCommand,
    MoveTripLegCommand,
    PromoteDayTripToTripLegCommand,
    RemoveDayTripCommand,
    RemoveTripLegCommand,
    ScheduleDayTripCommand,
    ScheduleSlotProposal,
    StructureChangeDecisions,
    StructureCommand,
    StructureImpactPreview,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousPolicy,
    CalendarDateOnly,
    FixedInstantEvent,
    FixedLocalEvent,
    LocalTimeCandidate,
    LocalTimeProbe,
    LocalTimeResolutionChoice,
    MaterializationItemPreview,
    MaterializationPreview,
    NonexistentPolicy,
    RelativeDayItem,
    ScheduledTimelineEvent,
    TzProvider,
    probe_local_time,
)
from travel_partner.modules.trips.domain.entities import format_utc_iso

_UPPER_2_RE = re.compile(r"^[A-Z]{2}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_VALID_DURATION_STRATEGIES: frozenset[str] = frozenset({"EXTEND_TRIP", "REDISTRIBUTE_FUTURE_DAYS"})
_VALID_HARD_BOOKING_ACTIONS: frozenset[str] = frozenset(
    {"REATTACH_IF_VALID", "MOVE_TO_NEEDS_REVIEW", "CANCEL_OPERATION"}
)
_VALID_TRANSIT_ACTIONS: frozenset[str] = frozenset(
    {"REUSE", "KEEP_IN_NEEDS_REVIEW", "DISCARD_WITH_CONFIRMATION"}
)
_VALID_DAY_TRIP_ACTIONS: frozenset[str] = frozenset(
    {"REASSIGN_LEG", "PROMOTE_TO_LEG", "MOVE_PLACES_TO_WISHLIST", "REMOVE"}
)
_VALID_AMBIGUOUS_POLICIES: frozenset[str] = frozenset({"REJECT", "EARLIER", "LATER"})
_VALID_NONEXISTENT_POLICIES: frozenset[str] = frozenset({"REJECT", "NEXT_VALID", "SHIFT_FORWARD"})


def _val_err(
    field: str,
    code: str,
    message: str,
    *,
    blocking_reasons: list[str] | None = None,
) -> AppError:
    extensions = {"blocking_reasons": blocking_reasons} if blocking_reasons else None
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
        extensions=extensions,
    )


def _reject_extra_keys(raw: Mapping[str, Any], allowed: frozenset[str], prefix: str) -> None:
    extra = sorted(str(k) for k in raw if k not in allowed)
    if extra:
        raise _val_err(
            f"{prefix}.{extra[0]}",
            "extra_forbidden",
            "Unexpected field is not permitted.",
        )


def _parse_non_empty_str(raw: Any, field: str, *, max_len: int) -> str:
    if not isinstance(raw, str):
        raise _val_err(field, "string_type", "Value must be a string.")
    trimmed = raw.strip()
    if not trimmed:
        raise _val_err(field, "string_too_short", "Value must not be empty.")
    if len(trimmed) > max_len:
        raise _val_err(field, "string_too_long", f"Value must be at most {max_len} characters.")
    return trimmed


def _parse_notes(raw: Any, field: str, *, max_len: int = 1000) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise _val_err(field, "string_type", "Value must be a string.")
    trimmed = raw.strip()
    if len(trimmed) > max_len:
        raise _val_err(field, "string_too_long", f"Value must be at most {max_len} characters.")
    return trimmed


def _parse_int_range(raw: Any, field: str, *, lo: int, hi: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _val_err(field, "int_type", "Value must be an integer.")
    if raw < lo:
        raise _val_err(field, "greater_than_equal", f"Value must be >= {lo}.")
    if raw > hi:
        raise _val_err(field, "less_than_equal", f"Value must be <= {hi}.")
    return int(raw)


def _parse_non_negative_minor(raw: Any, field: str, *, allow_none: bool) -> int | None:
    if raw is None:
        if allow_none:
            return None
        raise _val_err(field, "missing", "Monetary minor-unit integer is required.")
    if isinstance(raw, bool):
        raise _val_err(
            field, "int_type", "Monetary minor-unit amount must be an integer or string."
        )
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        trimmed = raw.strip()
        if not trimmed or not re.fullmatch(r"-?[0-9]+", trimmed):
            raise _val_err(
                field, "value_error", "Monetary minor-unit string must be a base-10 integer."
            )
        val = int(trimmed)
    else:
        raise _val_err(
            field, "int_type", "Monetary minor-unit amount must be an integer or string."
        )
    if val < 0:
        raise _val_err(field, "greater_than_equal", "Monetary minor-unit amount must be >= 0.")
    if val > (2**63) - 1:
        raise _val_err(field, "less_than_equal", "Monetary minor-unit amount exceeds 64-bit bound.")
    return val


def _parse_country_code(raw: Any, field: str) -> str:
    val = normalize_country(_parse_non_empty_str(raw, field, max_len=2))
    if not _UPPER_2_RE.fullmatch(val):
        raise _val_err(field, "string_pattern_mismatch", "Expected 2-letter uppercase country.")
    return val


def _parse_timezone(raw: Any, field: str) -> str:
    tz = _parse_non_empty_str(raw, field, max_len=64)
    try:
        ZoneInfo(tz)
    except ZoneInfoNotFoundError as exc:
        raise _val_err(
            field,
            "value_error",
            "Timezone must be a valid IANA timezone identifier.",
            blocking_reasons=["INVALID_IANA_TIMEZONE"],
        ) from exc
    return tz


def _parse_redistributed_nights(raw: Any, field: str) -> tuple[tuple[str, int], ...]:
    if raw is None:
        return ()
    pairs: dict[str, int] = {}
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            lid = _parse_non_empty_str(k, field, max_len=64)
            nights = _parse_int_range(v, f"{field}.{lid}", lo=0, hi=89)
            pairs[lid] = nights
    elif isinstance(raw, list):
        for idx, entry in enumerate(raw):
            ef = f"{field}[{idx}]"
            if not isinstance(entry, list) or len(entry) != 2:
                raise _val_err(ef, "value_error", "Expected [leg_key, nights] pair.")
            lid = _parse_non_empty_str(entry[0], f"{ef}[0]", max_len=64)
            nights = _parse_int_range(entry[1], f"{ef}[1]", lo=0, hi=89)
            pairs[lid] = nights
    else:
        raise _val_err(
            field,
            "value_error",
            "redistributed_leg_nights must be a map or list of [leg_key, nights] pairs.",
        )
    return tuple((k, pairs[k]) for k in sorted(pairs))


def parse_and_canonicalize_plan_structure_command(
    raw: Any,
    *,
    field: str = "body.command",
) -> tuple[dict[str, Any], StructureCommand]:
    """Parse and canonicalize any of the 10 TripPlan StructureCommand variants strictly."""
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "command must be a JSON object.")
    cmd_type = _parse_non_empty_str(raw.get("type"), f"{field}.type", max_len=48)

    if cmd_type == "InsertTripLeg":
        _reject_extra_keys(
            raw,
            frozenset(
                {
                    "type",
                    "insert_index",
                    "new_leg",
                    "duration_strategy",
                    "added_days",
                    "redistributed_leg_nights",
                }
            ),
            field,
        )
        insert_index = _parse_int_range(
            raw.get("insert_index"), f"{field}.insert_index", lo=0, hi=30
        )
        strat = _parse_non_empty_str(
            raw.get("duration_strategy", "EXTEND_TRIP"),
            f"{field}.duration_strategy",
            max_len=32,
        )
        if strat not in _VALID_DURATION_STRATEGIES:
            raise _val_err(
                f"{field}.duration_strategy", "literal_error", "Invalid duration_strategy."
            )
        added_days = _parse_int_range(raw.get("added_days", 0), f"{field}.added_days", lo=0, hi=90)
        redistributed = _parse_redistributed_nights(
            raw.get("redistributed_leg_nights"), f"{field}.redistributed_leg_nights"
        )
        leg_raw = raw.get("new_leg")
        if not isinstance(leg_raw, Mapping):
            raise _val_err(f"{field}.new_leg", "dict_type", "new_leg must be a JSON object.")
        _reject_extra_keys(
            leg_raw,
            frozenset(
                {
                    "leg_key",
                    "city_code",
                    "country_code",
                    "timezone",
                    "nights",
                    "start_day",
                    "end_day",
                    "estimated_minor",
                }
            ),
            f"{field}.new_leg",
        )
        leg_key = _parse_non_empty_str(
            leg_raw.get("leg_key"), f"{field}.new_leg.leg_key", max_len=64
        )
        city_code = normalize_city(
            _parse_non_empty_str(leg_raw.get("city_code"), f"{field}.new_leg.city_code", max_len=32)
        )
        country_code = _parse_country_code(
            leg_raw.get("country_code"), f"{field}.new_leg.country_code"
        )
        timezone = _parse_timezone(leg_raw.get("timezone"), f"{field}.new_leg.timezone")
        nights = _parse_int_range(leg_raw.get("nights"), f"{field}.new_leg.nights", lo=0, hi=89)
        start_day = _parse_int_range(
            leg_raw.get("start_day", 1), f"{field}.new_leg.start_day", lo=1, hi=90
        )
        end_day_default = min(90, start_day + nights)
        end_day = _parse_int_range(
            leg_raw.get("end_day", end_day_default), f"{field}.new_leg.end_day", lo=1, hi=90
        )
        est_minor = _parse_non_negative_minor(
            leg_raw.get("estimated_minor"), f"{field}.new_leg.estimated_minor", allow_none=True
        )
        canonical = {
            "type": "InsertTripLeg",
            "insert_index": insert_index,
            "duration_strategy": strat,
            "added_days": added_days,
            "redistributed_leg_nights": [[lid, n] for lid, n in redistributed],
            "new_leg": {
                "leg_key": leg_key,
                "city_code": city_code,
                "country_code": country_code,
                "timezone": timezone,
                "nights": nights,
                "start_day": start_day,
                "end_day": end_day,
                "estimated_minor": str(est_minor) if est_minor is not None else None,
            },
        }
        return canonical, InsertTripLegCommand(
            new_leg=TripLeg(
                leg_id=leg_key,
                city_code=city_code,
                country_code=country_code,
                timezone=timezone,
                start_day=start_day,
                end_day=end_day,
                nights=nights,
                estimated_minor=est_minor,
            ),
            insert_index=insert_index,
            duration_strategy=cast(DurationStrategy, strat),
            added_days=added_days,
            redistributed_leg_nights=redistributed,
        )

    if cmd_type == "RemoveTripLeg":
        _reject_extra_keys(raw, frozenset({"type", "leg_key"}), field)
        leg_key = _parse_non_empty_str(raw.get("leg_key"), f"{field}.leg_key", max_len=64)
        return {"type": "RemoveTripLeg", "leg_key": leg_key}, RemoveTripLegCommand(leg_id=leg_key)

    if cmd_type == "MoveTripLeg":
        _reject_extra_keys(raw, frozenset({"type", "new_leg_order"}), field)
        order_raw = raw.get("new_leg_order")
        if not isinstance(order_raw, list) or not order_raw:
            raise _val_err(
                f"{field}.new_leg_order",
                "list_type",
                "new_leg_order must be a non-empty list of leg keys.",
            )
        order = [
            _parse_non_empty_str(item, f"{field}.new_leg_order[{idx}]", max_len=64)
            for idx, item in enumerate(order_raw)
        ]
        return (
            {"type": "MoveTripLeg", "new_leg_order": order},
            MoveTripLegCommand(new_leg_order=tuple(order)),
        )

    if cmd_type == "AddDayTrip":
        _reject_extra_keys(raw, frozenset({"type", "day_trip"}), field)
        dt_raw = raw.get("day_trip")
        if not isinstance(dt_raw, Mapping):
            raise _val_err(f"{field}.day_trip", "dict_type", "day_trip must be a JSON object.")
        _reject_extra_keys(
            dt_raw,
            frozenset(
                {
                    "day_trip_key",
                    "base_leg_key",
                    "city_code",
                    "country_code",
                    "scheduled_day",
                    "return_minute_of_day",
                    "place_ids",
                    "estimated_minor",
                    "notes",
                }
            ),
            f"{field}.day_trip",
        )
        dt_key = _parse_non_empty_str(
            dt_raw.get("day_trip_key"), f"{field}.day_trip.day_trip_key", max_len=64
        )
        base_leg = _parse_non_empty_str(
            dt_raw.get("base_leg_key"), f"{field}.day_trip.base_leg_key", max_len=64
        )
        city_code = normalize_city(
            _parse_non_empty_str(dt_raw.get("city_code"), f"{field}.day_trip.city_code", max_len=32)
        )
        country_code = _parse_country_code(
            dt_raw.get("country_code"), f"{field}.day_trip.country_code"
        )
        sched_raw = dt_raw.get("scheduled_day")
        sched_day = (
            _parse_int_range(sched_raw, f"{field}.day_trip.scheduled_day", lo=1, hi=90)
            if sched_raw is not None
            else None
        )
        ret_min_raw = dt_raw.get("return_minute_of_day")
        ret_min = (
            _parse_int_range(ret_min_raw, f"{field}.day_trip.return_minute_of_day", lo=0, hi=1439)
            if ret_min_raw is not None
            else None
        )
        places_raw = dt_raw.get("place_ids", [])
        if not isinstance(places_raw, list):
            raise _val_err(
                f"{field}.day_trip.place_ids", "list_type", "place_ids must be a list of strings."
            )
        place_ids = [
            _parse_non_empty_str(p, f"{field}.day_trip.place_ids[{i}]", max_len=96)
            for i, p in enumerate(places_raw)
        ]
        est_minor = _parse_non_negative_minor(
            dt_raw.get("estimated_minor"), f"{field}.day_trip.estimated_minor", allow_none=True
        )
        notes = _parse_notes(dt_raw.get("notes"), f"{field}.day_trip.notes")
        canonical = {
            "type": "AddDayTrip",
            "day_trip": {
                "day_trip_key": dt_key,
                "base_leg_key": base_leg,
                "city_code": city_code,
                "country_code": country_code,
                "scheduled_day": sched_day,
                "return_minute_of_day": ret_min,
                "place_ids": place_ids,
                "estimated_minor": str(est_minor) if est_minor is not None else None,
                "notes": notes,
            },
        }
        return canonical, AddDayTripCommand(
            day_trip=DayTripDestination(
                day_trip_id=dt_key,
                base_leg_id=base_leg,
                city_code=city_code,
                country_code=country_code,
                scheduled_day=sched_day,
                return_minute_of_day=ret_min,
                place_ids=tuple(place_ids),
                estimated_minor=est_minor,
                notes=notes,
            )
        )

    if cmd_type == "ScheduleDayTrip":
        _reject_extra_keys(
            raw, frozenset({"type", "day_trip_key", "scheduled_day", "return_minute_of_day"}), field
        )
        dt_key = _parse_non_empty_str(raw.get("day_trip_key"), f"{field}.day_trip_key", max_len=64)
        sched_day = _parse_int_range(
            raw.get("scheduled_day"), f"{field}.scheduled_day", lo=1, hi=90
        )
        ret_min = _parse_int_range(
            raw.get("return_minute_of_day"), f"{field}.return_minute_of_day", lo=0, hi=1439
        )
        return (
            {
                "type": "ScheduleDayTrip",
                "day_trip_key": dt_key,
                "scheduled_day": sched_day,
                "return_minute_of_day": ret_min,
            },
            ScheduleDayTripCommand(
                day_trip_id=dt_key,
                scheduled_day=sched_day,
                return_minute_of_day=ret_min,
            ),
        )

    if cmd_type == "RemoveDayTrip":
        _reject_extra_keys(raw, frozenset({"type", "day_trip_key"}), field)
        dt_key = _parse_non_empty_str(raw.get("day_trip_key"), f"{field}.day_trip_key", max_len=64)
        return (
            {"type": "RemoveDayTrip", "day_trip_key": dt_key},
            RemoveDayTripCommand(day_trip_id=dt_key),
        )

    if cmd_type == "PromoteDayTripToTripLeg":
        _reject_extra_keys(
            raw,
            frozenset(
                {
                    "type",
                    "day_trip_key",
                    "new_leg_key",
                    "new_leg_timezone",
                    "nights",
                    "split_base_leg",
                    "return_leg_key",
                    "added_days",
                    "duration_strategy",
                    "redistributed_leg_nights",
                }
            ),
            field,
        )
        dt_key = _parse_non_empty_str(raw.get("day_trip_key"), f"{field}.day_trip_key", max_len=64)
        new_leg_key = _parse_non_empty_str(
            raw.get("new_leg_key"), f"{field}.new_leg_key", max_len=64
        )
        new_tz = _parse_timezone(raw.get("new_leg_timezone"), f"{field}.new_leg_timezone")
        nights = _parse_int_range(raw.get("nights"), f"{field}.nights", lo=0, hi=89)
        split_base = raw.get("split_base_leg", True)
        if not isinstance(split_base, bool):
            raise _val_err(f"{field}.split_base_leg", "bool_type", "Expected boolean.")
        ret_leg_raw = raw.get("return_leg_key")
        ret_leg_key = (
            _parse_non_empty_str(ret_leg_raw, f"{field}.return_leg_key", max_len=64)
            if ret_leg_raw is not None
            else None
        )
        added_days = _parse_int_range(raw.get("added_days", 0), f"{field}.added_days", lo=0, hi=90)
        strat = _parse_non_empty_str(
            raw.get("duration_strategy", "EXTEND_TRIP"),
            f"{field}.duration_strategy",
            max_len=32,
        )
        if strat not in _VALID_DURATION_STRATEGIES:
            raise _val_err(
                f"{field}.duration_strategy", "literal_error", "Invalid duration_strategy."
            )
        redistributed = _parse_redistributed_nights(
            raw.get("redistributed_leg_nights"), f"{field}.redistributed_leg_nights"
        )
        canonical = {
            "type": "PromoteDayTripToTripLeg",
            "day_trip_key": dt_key,
            "new_leg_key": new_leg_key,
            "new_leg_timezone": new_tz,
            "nights": nights,
            "split_base_leg": split_base,
            "return_leg_key": ret_leg_key,
            "added_days": added_days,
            "duration_strategy": strat,
            "redistributed_leg_nights": [[lid, n] for lid, n in redistributed],
        }
        return canonical, PromoteDayTripToTripLegCommand(
            day_trip_id=dt_key,
            new_leg_id=new_leg_key,
            new_leg_timezone=new_tz,
            nights=nights,
            split_base_leg=split_base,
            return_leg_id=ret_leg_key,
            added_days=added_days,
            duration_strategy=cast(DurationStrategy, strat),
            redistributed_leg_nights=redistributed,
        )

    if cmd_type == "DemoteTripLegToDayTrip":
        _reject_extra_keys(raw, frozenset({"type", "leg_key", "target_base_leg_key"}), field)
        leg_key = _parse_non_empty_str(raw.get("leg_key"), f"{field}.leg_key", max_len=64)
        target_key = _parse_non_empty_str(
            raw.get("target_base_leg_key"), f"{field}.target_base_leg_key", max_len=64
        )
        return (
            {
                "type": "DemoteTripLegToDayTrip",
                "leg_key": leg_key,
                "target_base_leg_key": target_key,
            },
            DemoteTripLegToDayTripCommand(leg_id=leg_key, target_base_leg_id=target_key),
        )

    if cmd_type == "ApplyScheduleProposal":
        _reject_extra_keys(raw, frozenset({"type", "proposals"}), field)
        props_raw = raw.get("proposals")
        if not isinstance(props_raw, list) or not props_raw:
            raise _val_err(
                f"{field}.proposals",
                "list_type",
                "proposals must be a non-empty list of slot proposals.",
            )
        canonical_props: list[dict[str, Any]] = []
        domain_props: list[ScheduleSlotProposal] = []
        for idx, p in enumerate(props_raw):
            pf = f"{field}.proposals[{idx}]"
            if not isinstance(p, Mapping):
                raise _val_err(pf, "dict_type", "Proposal entry must be a JSON object.")
            _reject_extra_keys(
                p,
                frozenset({"item_id", "new_day_index", "new_start_minute", "new_end_minute"}),
                pf,
            )
            item_id = _parse_non_empty_str(p.get("item_id"), f"{pf}.item_id", max_len=96)
            day_idx = _parse_int_range(p.get("new_day_index"), f"{pf}.new_day_index", lo=1, hi=90)
            start_min = _parse_int_range(
                p.get("new_start_minute"), f"{pf}.new_start_minute", lo=0, hi=1439
            )
            end_min = _parse_int_range(
                p.get("new_end_minute"), f"{pf}.new_end_minute", lo=1, hi=1440
            )
            if end_min <= start_min:
                raise _val_err(
                    f"{pf}.new_end_minute",
                    "value_error",
                    "new_end_minute must be strictly greater than new_start_minute.",
                )
            canonical_props.append(
                {
                    "item_id": item_id,
                    "new_day_index": day_idx,
                    "new_start_minute": start_min,
                    "new_end_minute": end_min,
                }
            )
            domain_props.append(
                ScheduleSlotProposal(
                    item_id=item_id,
                    new_day_index=day_idx,
                    new_start_minute=start_min,
                    new_end_minute=end_min,
                )
            )
        return (
            {"type": "ApplyScheduleProposal", "proposals": canonical_props},
            ApplyScheduleProposalCommand(proposals=tuple(domain_props)),
        )

    if cmd_type == "FullDaySwap":
        _reject_extra_keys(raw, frozenset({"type", "leg_key", "day_a", "day_b"}), field)
        leg_key = _parse_non_empty_str(raw.get("leg_key"), f"{field}.leg_key", max_len=64)
        day_a = _parse_int_range(raw.get("day_a"), f"{field}.day_a", lo=1, hi=90)
        day_b = _parse_int_range(raw.get("day_b"), f"{field}.day_b", lo=1, hi=90)
        return (
            {"type": "FullDaySwap", "leg_key": leg_key, "day_a": day_a, "day_b": day_b},
            FullDaySwapCommand(leg_id=leg_key, day_a=day_a, day_b=day_b),
        )

    raise _val_err(f"{field}.type", "literal_error", "Unsupported TripPlan StructureCommand type.")


def parse_and_canonicalize_plan_decisions(
    raw: Any,
    *,
    field: str = "body.payload.decisions",
) -> tuple[dict[str, Any], StructureChangeDecisions]:
    """Parse and canonicalize TripPlan StructureChangeDecisions strictly."""
    if raw is None:
        return (
            {
                "hard_booking_actions": [],
                "transit_data_actions": [],
                "day_trip_actions": [],
                "confirm_adjacent_city_merge": False,
                "confirm_pinned_swap": False,
                "confirm_apply_with_red_conflicts": False,
            },
            StructureChangeDecisions(),
        )
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "decisions must be a JSON object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "hard_booking_actions",
                "transit_data_actions",
                "day_trip_actions",
                "confirm_adjacent_city_merge",
                "confirm_pinned_swap",
                "confirm_apply_with_red_conflicts",
            }
        ),
        field,
    )

    hb_map: dict[str, HardBookingAction] = {}
    hb_raw = raw.get("hard_booking_actions")
    if hb_raw is not None:
        if isinstance(hb_raw, Mapping):
            for k, v in hb_raw.items():
                bk_id = _parse_non_empty_str(k, f"{field}.hard_booking_actions", max_len=96)
                act = _parse_non_empty_str(v, f"{field}.hard_booking_actions.{bk_id}", max_len=32)
                if act not in _VALID_HARD_BOOKING_ACTIONS:
                    raise _val_err(
                        f"{field}.hard_booking_actions.{bk_id}",
                        "literal_error",
                        "Invalid HardBookingAction.",
                    )
                hb_map[bk_id] = cast(HardBookingAction, act)
        elif isinstance(hb_raw, list):
            for idx, entry in enumerate(hb_raw):
                ef = f"{field}.hard_booking_actions[{idx}]"
                if not isinstance(entry, list) or len(entry) != 2:
                    raise _val_err(ef, "value_error", "Expected [target_id, action].")
                bk_id = _parse_non_empty_str(entry[0], f"{ef}[0]", max_len=96)
                act = _parse_non_empty_str(entry[1], f"{ef}[1]", max_len=32)
                if act not in _VALID_HARD_BOOKING_ACTIONS:
                    raise _val_err(f"{ef}[1]", "literal_error", "Invalid HardBookingAction.")
                hb_map[bk_id] = cast(HardBookingAction, act)
        else:
            raise _val_err(
                f"{field}.hard_booking_actions",
                "value_error",
                "hard_booking_actions must be a map or list of [id, action] pairs.",
            )

    tr_map: dict[str, TransitDataAction] = {}
    tr_raw = raw.get("transit_data_actions")
    if tr_raw is not None:
        if isinstance(tr_raw, Mapping):
            for k, v in tr_raw.items():
                tk = _parse_non_empty_str(k, f"{field}.transit_data_actions", max_len=64)
                act = _parse_non_empty_str(v, f"{field}.transit_data_actions.{tk}", max_len=32)
                if act not in _VALID_TRANSIT_ACTIONS:
                    raise _val_err(
                        f"{field}.transit_data_actions.{tk}",
                        "literal_error",
                        "Invalid TransitDataAction.",
                    )
                tr_map[tk] = cast(TransitDataAction, act)
        elif isinstance(tr_raw, list):
            for idx, entry in enumerate(tr_raw):
                ef = f"{field}.transit_data_actions[{idx}]"
                if not isinstance(entry, list) or len(entry) != 2:
                    raise _val_err(ef, "value_error", "Expected [transit_key, action].")
                tk = _parse_non_empty_str(entry[0], f"{ef}[0]", max_len=64)
                act = _parse_non_empty_str(entry[1], f"{ef}[1]", max_len=32)
                if act not in _VALID_TRANSIT_ACTIONS:
                    raise _val_err(f"{ef}[1]", "literal_error", "Invalid TransitDataAction.")
                tr_map[tk] = cast(TransitDataAction, act)
        else:
            raise _val_err(
                f"{field}.transit_data_actions",
                "value_error",
                "transit_data_actions must be a map or list of [transit_key, action] pairs.",
            )

    dt_map: dict[str, DayTripDecision] = {}
    dt_raw = raw.get("day_trip_actions")
    if dt_raw is not None:
        dt_entries: list[tuple[str, Any, str]] = []
        if isinstance(dt_raw, Mapping):
            for k, v in dt_raw.items():
                dk = _parse_non_empty_str(k, f"{field}.day_trip_actions", max_len=64)
                dt_entries.append((dk, v, f"{field}.day_trip_actions.{dk}"))
        elif isinstance(dt_raw, list):
            for idx, entry in enumerate(dt_raw):
                ef = f"{field}.day_trip_actions[{idx}]"
                if not isinstance(entry, list) or len(entry) != 2:
                    raise _val_err(ef, "value_error", "Expected [day_trip_key, decision].")
                dk = _parse_non_empty_str(entry[0], f"{ef}[0]", max_len=64)
                dt_entries.append((dk, entry[1], f"{ef}[1]"))
        else:
            raise _val_err(
                f"{field}.day_trip_actions",
                "value_error",
                "day_trip_actions must be a map or list of [day_trip_key, decision] pairs.",
            )
        for dk, dec_obj, df in dt_entries:
            if not isinstance(dec_obj, Mapping):
                raise _val_err(df, "dict_type", "Day-trip decision must be a JSON object.")
            _reject_extra_keys(
                dec_obj,
                frozenset({"action", "target_leg_key", "promoted_leg_key", "promoted_timezone"}),
                df,
            )
            act = _parse_non_empty_str(dec_obj.get("action"), f"{df}.action", max_len=32)
            if act not in _VALID_DAY_TRIP_ACTIONS:
                raise _val_err(f"{df}.action", "literal_error", "Invalid DayTripAction.")
            target_raw = dec_obj.get("target_leg_key")
            target_leg = (
                _parse_non_empty_str(target_raw, f"{df}.target_leg_key", max_len=64)
                if target_raw is not None
                else None
            )
            promo_raw = dec_obj.get("promoted_leg_key")
            promo_leg = (
                _parse_non_empty_str(promo_raw, f"{df}.promoted_leg_key", max_len=64)
                if promo_raw is not None
                else None
            )
            promo_tz = _parse_timezone(
                dec_obj.get("promoted_timezone", "UTC"), f"{df}.promoted_timezone"
            )
            dt_map[dk] = DayTripDecision(
                action=cast(DayTripAction, act),
                target_leg_id=target_leg,
                promoted_leg_id=promo_leg,
                promoted_timezone=promo_tz,
            )

    confirm_merge = raw.get("confirm_adjacent_city_merge", False)
    if not isinstance(confirm_merge, bool):
        raise _val_err(f"{field}.confirm_adjacent_city_merge", "bool_type", "Expected boolean.")
    confirm_pinned = raw.get("confirm_pinned_swap", False)
    if not isinstance(confirm_pinned, bool):
        raise _val_err(f"{field}.confirm_pinned_swap", "bool_type", "Expected boolean.")
    confirm_red = raw.get("confirm_apply_with_red_conflicts", False)
    if not isinstance(confirm_red, bool):
        raise _val_err(
            f"{field}.confirm_apply_with_red_conflicts", "bool_type", "Expected boolean."
        )

    canonical = {
        "hard_booking_actions": [[k, hb_map[k]] for k in sorted(hb_map)],
        "transit_data_actions": [[k, tr_map[k]] for k in sorted(tr_map)],
        "day_trip_actions": [
            [
                k,
                {
                    "action": dt_map[k].action,
                    "target_leg_key": dt_map[k].target_leg_id,
                    "promoted_leg_key": dt_map[k].promoted_leg_id,
                    "promoted_timezone": dt_map[k].promoted_timezone,
                },
            ]
            for k in sorted(dt_map)
        ],
        "confirm_adjacent_city_merge": confirm_merge,
        "confirm_pinned_swap": confirm_pinned,
        "confirm_apply_with_red_conflicts": confirm_red,
    }
    domain = StructureChangeDecisions(
        hard_booking_actions=tuple((k, hb_map[k]) for k in sorted(hb_map)),
        transit_data_actions=tuple((k, tr_map[k]) for k in sorted(tr_map)),
        day_trip_actions=tuple((k, dt_map[k]) for k in sorted(dt_map)),
        confirm_adjacent_city_merge=confirm_merge,
        confirm_pinned_swap=confirm_pinned,
        confirm_apply_with_red_conflicts=confirm_red,
    )
    return canonical, domain


def serialize_plan_preview(
    preview: StructureImpactPreview,
    *,
    plan_id: UUID,
    signed_preview_token: str,
) -> dict[str, Any]:
    """Serialize StructureImpactPreview into canonical JSON-ready dictionary."""
    return {
        "command_type": preview.command_type,
        "plan_id": str(plan_id),
        "base_plan_revision": preview.base_plan_revision,
        "rule_set_version": preview.rule_set_version,
        "preview_input_hash": preview.preview_input_hash,
        "preview_token": signed_preview_token,
        "expires_at_utc": format_utc_iso(preview.expires_at_utc),
        "can_proceed_with_decisions": preview.can_proceed_with_decisions,
        "resulting_leg_count": preview.resulting_leg_count,
        "resulting_total_days": preview.resulting_total_days,
        "blocking_reasons": list(preview.blocking_reasons),
        "affected_hard_booking_ids": list(preview.affected_hard_booking_ids),
        "affected_hard_booking_item_ids": list(preview.affected_hard_booking_item_ids),
        "affected_soft_booking_ids": list(preview.affected_soft_booking_ids),
        "broken_transits_with_data_ids": list(preview.broken_transits_with_data_ids),
        "reusable_broken_transit_ids": list(preview.reusable_broken_transit_ids),
        "orphaned_day_trip_ids": list(preview.orphaned_day_trip_ids),
        "unscheduled_item_ids": list(preview.unscheduled_item_ids),
        "preserved_hard_booking_ids_on_original_slot": list(
            preview.preserved_hard_booking_ids_on_original_slot
        ),
        "red_conflict_item_ids": list(preview.red_conflict_item_ids),
        "adjacent_merge_pairs": [[a, b] for a, b in preview.adjacent_merge_pairs],
        "boundaries_changed": list(preview.boundaries_changed),
        "visa_reentry_warnings": list(preview.visa_reentry_warnings),
        "budget_forecast_revision_needed": preview.budget_forecast_revision_needed,
    }


def parse_iso_calendar_date(raw: Any, field: str) -> date:
    text = _parse_non_empty_str(raw, field, max_len=10)
    if not _ISO_DATE_RE.fullmatch(text):
        raise _val_err(field, "date_parsing", "Expected ISO calendar date YYYY-MM-DD.")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise _val_err(field, "date_parsing", "Invalid ISO calendar date.") from exc


def parse_and_canonicalize_materialize_resolutions(
    raw: Any,
    *,
    field: str = "body.resolutions",
) -> tuple[dict[str, dict[str, str]], dict[str, LocalTimeResolutionChoice]]:
    """Parse and canonicalize DST resolution choices keyed by relative item_id."""
    if raw is None:
        return {}, {}
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "resolutions must be a JSON object keyed by item_id.")
    canonical: dict[str, dict[str, str]] = {}
    domain: dict[str, LocalTimeResolutionChoice] = {}
    for k, v in sorted(raw.items(), key=lambda pair: str(pair[0])):
        item_id = _parse_non_empty_str(k, field, max_len=128)
        item_f = f"{field}.{item_id}"
        if not isinstance(v, Mapping):
            raise _val_err(item_f, "dict_type", "Resolution choice must be a JSON object.")
        _reject_extra_keys(v, frozenset({"ambiguous_policy", "nonexistent_policy"}), item_f)
        amb = _parse_non_empty_str(
            v.get("ambiguous_policy", "REJECT"), f"{item_f}.ambiguous_policy", max_len=16
        )
        if amb not in _VALID_AMBIGUOUS_POLICIES:
            raise _val_err(f"{item_f}.ambiguous_policy", "literal_error", "Invalid policy.")
        nonex = _parse_non_empty_str(
            v.get("nonexistent_policy", "REJECT"), f"{item_f}.nonexistent_policy", max_len=16
        )
        if nonex not in _VALID_NONEXISTENT_POLICIES:
            raise _val_err(f"{item_f}.nonexistent_policy", "literal_error", "Invalid policy.")
        canonical[item_id] = {"ambiguous_policy": amb, "nonexistent_policy": nonex}
        domain[item_id] = LocalTimeResolutionChoice(
            ambiguous_policy=cast(AmbiguousPolicy, amb),
            nonexistent_policy=cast(NonexistentPolicy, nonex),
        )
    return canonical, domain


def build_relative_items_from_plan(plan: StoredTripPlan) -> tuple[RelativeDayItem, ...]:
    """Deterministically extract all RELATIVE_DAY items from an authoritative StoredTripPlan."""
    ordered_legs = sorted(plan.legs, key=lambda leg: leg.position)
    if not ordered_legs:
        return ()
    leg_tz = {leg.leg_key: leg.timezone for leg in ordered_legs}
    default_leg = ordered_legs[0]
    dt_base_leg = {dt.day_trip_key: dt.base_leg_key for dt in plan.day_trips}
    active_hard_transits = {
        bk.target_id
        for bk in plan.bookings
        if bk.status == "ACTIVE" and bk.is_hard_booking and bk.target_kind == "TRANSIT"
    }
    active_hard_day_trips = {
        bk.target_id
        for bk in plan.bookings
        if bk.status == "ACTIVE" and bk.is_hard_booking and bk.target_kind == "DAY_TRIP"
    }

    items: list[RelativeDayItem] = []
    used_ids: set[str] = set()

    for sched in sorted(plan.schedule_items, key=lambda it: it.item_id):
        if sched.status != "SCHEDULED" or sched.day_index is None:
            continue
        resolved_leg_id = (
            sched.leg_id
            if sched.leg_id is not None and sched.leg_id in leg_tz
            else (
                dt_base_leg.get(sched.day_trip_id, default_leg.leg_key)
                if sched.day_trip_id is not None
                else default_leg.leg_key
            )
        )
        tz_name = leg_tz.get(resolved_leg_id, default_leg.timezone)
        start_h, start_m = divmod(max(0, min(1439, sched.start_minute)), 60)
        duration = max(1, sched.end_minute - sched.start_minute)
        used_ids.add(sched.item_id)
        items.append(
            RelativeDayItem(
                item_id=sched.item_id,
                title=sched.title,
                day_index=sched.day_index,
                local_time=time(start_h, start_m),
                leg_id=resolved_leg_id,
                iana_timezone=tz_name,
                target_basis="FIXED_INSTANT" if sched.fixity == "HARD_BOOKING" else "FIXED_LOCAL",
                duration_minutes=duration,
                is_hard_booking=sched.fixity == "HARD_BOOKING",
            )
        )

    for tr in sorted(plan.inter_leg_transits, key=lambda t: t.transit_key):
        if tr.departure_day is None:
            continue
        item_id = f"transit:{tr.transit_key}"
        if item_id in used_ids:
            continue
        used_ids.add(item_id)
        tz_name = leg_tz.get(tr.from_leg_key, default_leg.timezone)
        dep_time: time | None = None
        if tr.departure_minute_of_day is not None:
            dep_h, dep_m = divmod(tr.departure_minute_of_day, 60)
            dep_time = time(dep_h, dep_m)
        items.append(
            RelativeDayItem(
                item_id=item_id,
                title=f"Transit {tr.from_leg_key} -> {tr.to_leg_key}",
                day_index=tr.departure_day,
                local_time=dep_time,
                leg_id=tr.from_leg_key,
                iana_timezone=tz_name,
                target_basis="FIXED_INSTANT",
                duration_minutes=max(1, tr.estimated_duration_minutes or 60),
                is_hard_booking=tr.transit_key in active_hard_transits,
            )
        )

    for dt in sorted(plan.day_trips, key=lambda d: d.day_trip_key):
        if dt.scheduled_day is None:
            continue
        item_id = f"day_trip:{dt.day_trip_key}"
        if item_id in used_ids:
            continue
        used_ids.add(item_id)
        tz_name = leg_tz.get(dt.base_leg_key, default_leg.timezone)
        ret_time: time | None = None
        if dt.return_minute_of_day is not None:
            ret_h, ret_m = divmod(dt.return_minute_of_day, 60)
            ret_time = time(ret_h, ret_m)
        items.append(
            RelativeDayItem(
                item_id=item_id,
                title=f"Day trip {dt.city_code}",
                day_index=dt.scheduled_day,
                local_time=ret_time,
                leg_id=dt.base_leg_key,
                iana_timezone=tz_name,
                target_basis="FIXED_LOCAL",
                duration_minutes=60,
                is_hard_booking=dt.day_trip_key in active_hard_day_trips,
            )
        )

    return tuple(items)


@dataclass(frozen=True, slots=True)
class PlanTemporalMaterializationInputs:
    """Partitioned temporal inputs for preview/apply of TripPlan date materialization."""

    relative_items: tuple[RelativeDayItem, ...]
    existing_hard_bookings: tuple[ScheduledTimelineEvent, ...]
    preserved_hard_booking_events: tuple[StoredMaterializedEvent, ...]


def stored_materialized_event_to_domain(
    ev: StoredMaterializedEvent,
) -> ScheduledTimelineEvent | None:
    """Reconstruct a TIME-01 ScheduledTimelineEvent from a persisted StoredMaterializedEvent."""
    if (
        ev.utc_instant is None
        or ev.local_time is None
        or ev.offset_at_confirmation_seconds is None
        or ev.time_basis not in {"FIXED_INSTANT", "FIXED_LOCAL"}
    ):
        return None
    ev_date = date.fromisoformat(ev.local_date)
    ev_time = time.fromisoformat(ev.local_time)
    ev_utc = datetime.fromisoformat(ev.utc_instant.replace("Z", "+00:00"))
    if ev.time_basis == "FIXED_INSTANT":
        return FixedInstantEvent(
            event_id=ev.item_id,
            title=ev.title,
            utc_instant=ev_utc,
            iana_timezone=ev.iana_timezone,
            original_local_date=ev_date,
            original_local_time=ev_time,
            offset_at_confirmation_seconds=ev.offset_at_confirmation_seconds,
            tzdb_version=ev.tzdb_version,
            is_hard_booking=ev.is_hard_booking,
        )
    disamb: AmbiguousPolicy = ev.disambiguation if ev.disambiguation is not None else "EARLIER"
    fold_val: Literal[0, 1] = ev.fold if ev.fold is not None else 0
    return FixedLocalEvent(
        event_id=ev.item_id,
        title=ev.title,
        local_date=ev_date,
        local_time=ev_time,
        iana_timezone=ev.iana_timezone,
        disambiguation=disamb,
        fold=fold_val,
        offset_at_confirmation_seconds=ev.offset_at_confirmation_seconds,
        derived_utc_instant=ev_utc,
        tzdb_version=ev.tzdb_version,
        duration_minutes=max(1, ev.duration_minutes or 60),
        is_hard_booking=ev.is_hard_booking,
    )


def _resolve_parked_hard_booking_meta(
    plan: StoredTripPlan,
    ev: StoredMaterializedEvent,
) -> tuple[str, int] | None:
    """Validate a date-materialization-parked HardBooking (`day_index=None`) against live plan.

    Returns `(title, duration_minutes)` if the underlying HardBooking schedule item, transit, or
    day trip still exists in parked state with matching wall time, timezone, and time basis.
    """
    if not ev.is_hard_booking or ev.day_index is not None:
        return None
    ordered_legs = sorted(plan.legs, key=lambda leg: leg.position)
    if not ordered_legs:
        return None
    leg_tz = {leg.leg_key: leg.timezone for leg in ordered_legs}
    default_tz = ordered_legs[0].timezone
    dt_by_key = {dt.day_trip_key: dt for dt in plan.day_trips}
    sched_by_id = {sched.item_id: sched for sched in plan.schedule_items}
    tr_by_key = {tr.transit_key: tr for tr in plan.inter_leg_transits}

    if ev.item_id in sched_by_id:
        sched = sched_by_id[ev.item_id]
        if (
            sched.fixity != "HARD_BOOKING"
            or sched.status != "UNSCHEDULED"
            or sched.day_index is not None
        ):
            return None
        tz_name: str | None = None
        if sched.leg_id is not None:
            tz_name = leg_tz.get(sched.leg_id)
            if tz_name is None:
                return None
        if sched.day_trip_id is not None:
            dt_owner = dt_by_key.get(sched.day_trip_id)
            if dt_owner is None or dt_owner.base_leg_key not in leg_tz:
                return None
            if tz_name is None:
                tz_name = leg_tz[dt_owner.base_leg_key]
        if tz_name is None:
            tz_name = default_tz
        start_h, start_m = divmod(max(0, min(1439, sched.start_minute)), 60)
        if (
            tz_name != ev.iana_timezone
            or time(start_h, start_m).isoformat() != ev.local_time
            or ev.time_basis != "FIXED_INSTANT"
        ):
            return None
        return sched.title, max(1, sched.end_minute - sched.start_minute)

    if ev.item_id.startswith("transit:"):
        tr_key = ev.item_id.removeprefix("transit:")
        tr = tr_by_key.get(tr_key)
        if tr is None or tr.departure_day is not None or tr.departure_minute_of_day is None:
            return None
        has_hb = any(
            bk.is_hard_booking
            and bk.target_kind == "TRANSIT"
            and bk.target_id == tr_key
            and bk.status in {"ACTIVE", "NEEDS_REVIEW"}
            for bk in plan.bookings
        )
        if not has_hb:
            return None
        dep_h, dep_m = divmod(tr.departure_minute_of_day, 60)
        if (
            leg_tz.get(tr.from_leg_key) != ev.iana_timezone
            or time(dep_h, dep_m).isoformat() != ev.local_time
            or ev.time_basis != "FIXED_INSTANT"
        ):
            return None
        return f"Transit {tr.from_leg_key} -> {tr.to_leg_key}", max(
            1, tr.estimated_duration_minutes or 60
        )

    if ev.item_id.startswith("day_trip:"):
        dt_key = ev.item_id.removeprefix("day_trip:")
        dt = dt_by_key.get(dt_key)
        if dt is None or dt.scheduled_day is not None or dt.return_minute_of_day is None:
            return None
        has_hb = any(
            bk.is_hard_booking
            and bk.target_kind == "DAY_TRIP"
            and bk.target_id == dt_key
            and bk.status in {"ACTIVE", "NEEDS_REVIEW"}
            for bk in plan.bookings
        )
        if not has_hb:
            return None
        ret_h, ret_m = divmod(dt.return_minute_of_day, 60)
        if (
            leg_tz.get(dt.base_leg_key) != ev.iana_timezone
            or time(ret_h, ret_m).isoformat() != ev.local_time
            or ev.time_basis != "FIXED_LOCAL"
        ):
            return None
        return f"Day trip {dt.city_code}", 60

    return None


def partition_plan_temporal_inputs(
    plan: StoredTripPlan,
    *,
    trip_start_date: date,
    explicit_resolutions: Mapping[str, LocalTimeResolutionChoice] | None = None,
) -> PlanTemporalMaterializationInputs:
    """Split active plan items into relative items vs already-fixed HardBooking events.

    Already-materialized HardBookings (`is_hard_booking=True` with an authoritative UTC instant)
    — whether currently scheduled on a day or parked in Needs Review (`day_index=None`) — are NOT
    silently re-materialized as relative items when `trip_start_date` changes; instead they are
    passed via `existing_hard_bookings` so trip-range AND owning-window conflicts are surfaced and
    authoritative instants are preserved verbatim.
    """
    explicit = explicit_resolutions or {}
    all_relative = build_relative_items_from_plan(plan)
    rel_by_id = {it.item_id: it for it in all_relative}

    preserved_events: list[StoredMaterializedEvent] = []
    existing_hbs: list[ScheduledTimelineEvent] = []
    preserved_ids: set[str] = set()

    for ev in sorted(plan.materialized_events, key=lambda item: item.item_id):
        if not ev.is_hard_booking:
            continue
        rel = rel_by_id.get(ev.item_id)
        if rel is not None and rel.is_hard_booking:
            target_date = trip_start_date + timedelta(days=rel.day_index - 1)
            if ev.item_id in explicit and target_date.isoformat() == ev.local_date:
                continue
            refreshed_ev = replace(
                ev,
                title=rel.title,
                duration_minutes=rel.duration_minutes,
            )
        else:
            parked_meta = _resolve_parked_hard_booking_meta(plan, ev)
            if parked_meta is None:
                continue
            parked_title, parked_dur = parked_meta
            refreshed_ev = replace(
                ev,
                title=parked_title,
                duration_minutes=parked_dur,
            )
        domain_hb = stored_materialized_event_to_domain(refreshed_ev)
        if domain_hb is None:
            continue
        preserved_ids.add(ev.item_id)
        preserved_events.append(refreshed_ev)
        existing_hbs.append(domain_hb)

    remaining_relative = tuple(it for it in all_relative if it.item_id not in preserved_ids)
    return PlanTemporalMaterializationInputs(
        relative_items=remaining_relative,
        existing_hard_bookings=tuple(existing_hbs),
        preserved_hard_booking_events=tuple(preserved_events),
    )


def evaluate_preserved_hard_booking_placements(
    plan: StoredTripPlan,
    *,
    preserved_events: tuple[StoredMaterializedEvent, ...],
    trip_start_date: date,
) -> tuple[dict[str, int], tuple[str, ...]]:
    """Validate every preserved HardBooking's authoritative date against trip & owning windows.

    Checks:
    - Overall trip range (`1 <= shifted_day <= plan.total_days`),
    - Schedule items against owning `TripLeg` (`start_day..end_day`) or owning `DayTripDestination`
      base leg (`start_day..end_day`) and scheduled day alignment,
    - Inter-leg transits against `from_leg.start_day..from_leg.end_day` and
      `shifted_day + overnight_nights <= to_leg.start_day`,
    - Day-trip destinations against `base_leg.start_day..base_leg.end_day`.

    Returns `(valid_day_by_item_id, sorted_conflict_item_ids)`.
    """
    leg_by_key = {leg.leg_key: leg for leg in plan.legs}
    dt_by_key = {dt.day_trip_key: dt for dt in plan.day_trips}
    sched_by_id = {sched.item_id: sched for sched in plan.schedule_items}
    tr_by_key = {tr.transit_key: tr for tr in plan.inter_leg_transits}
    preserved_date_by_id = {ev.item_id: ev.local_date for ev in preserved_events}

    valid_days: dict[str, int] = {}
    conflict_ids: list[str] = []

    for hb_ev in preserved_events:
        shifted_day = (date.fromisoformat(hb_ev.local_date) - trip_start_date).days + 1
        in_trip_range = 1 <= shifted_day <= plan.total_days
        can_place = False
        if in_trip_range:
            if hb_ev.item_id in sched_by_id:
                sched_item = sched_by_id[hb_ev.item_id]
                can_place = True
                if sched_item.leg_id is not None:
                    owner_leg = leg_by_key.get(sched_item.leg_id)
                    if owner_leg is None or not (
                        owner_leg.start_day <= shifted_day <= owner_leg.end_day
                    ):
                        can_place = False
                if can_place and sched_item.day_trip_id is not None:
                    dt_owner = dt_by_key.get(sched_item.day_trip_id)
                    base_leg = (
                        leg_by_key.get(dt_owner.base_leg_key) if dt_owner is not None else None
                    )
                    dt_ev_date = (
                        preserved_date_by_id.get(f"day_trip:{dt_owner.day_trip_key}")
                        if dt_owner is not None
                        else None
                    )
                    if dt_ev_date is not None:
                        dt_day_ok = (
                            date.fromisoformat(dt_ev_date) - trip_start_date
                        ).days + 1 == shifted_day
                    else:
                        dt_day_ok = dt_owner is not None and (
                            dt_owner.scheduled_day is None or dt_owner.scheduled_day == shifted_day
                        )
                    if (
                        base_leg is None
                        or not (base_leg.start_day <= shifted_day <= base_leg.end_day)
                        or not dt_day_ok
                    ):
                        can_place = False
            elif hb_ev.item_id.startswith("transit:"):
                tr_key_hb = hb_ev.item_id.removeprefix("transit:")
                tr_item = tr_by_key.get(tr_key_hb)
                if tr_item is not None:
                    from_leg = leg_by_key.get(tr_item.from_leg_key)
                    to_leg = leg_by_key.get(tr_item.to_leg_key)
                    can_place = (
                        from_leg is not None
                        and to_leg is not None
                        and from_leg.start_day <= shifted_day <= from_leg.end_day
                        and shifted_day + tr_item.overnight_nights <= to_leg.start_day
                    )
            elif hb_ev.item_id.startswith("day_trip:"):
                dt_key_hb = hb_ev.item_id.removeprefix("day_trip:")
                dt_item = dt_by_key.get(dt_key_hb)
                if dt_item is not None:
                    base_leg = leg_by_key.get(dt_item.base_leg_key)
                    can_place = (
                        base_leg is not None
                        and base_leg.start_day <= shifted_day <= base_leg.end_day
                    )

        if can_place:
            valid_days[hb_ev.item_id] = shifted_day
        else:
            conflict_ids.append(hb_ev.item_id)

    return valid_days, tuple(sorted(set(conflict_ids)))


def merge_persisted_materialization_resolutions(
    plan: StoredTripPlan,
    *,
    trip_start_date: date,
    relative_items: tuple[RelativeDayItem, ...],
    explicit_resolutions: Mapping[str, LocalTimeResolutionChoice],
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> dict[str, LocalTimeResolutionChoice]:
    """Honor already-persisted DST choices when previewing/re-applying unchanged wall times.

    Explicit caller resolutions always override persisted ones; persisted choices apply only
    when `(local_date, local_time, iana_timezone, tzdb_version)` and resolved UTC instant still
    match the probed candidate exactly.
    """
    effective: dict[str, LocalTimeResolutionChoice] = dict(explicit_resolutions)
    persisted_by_id = {ev.item_id: ev for ev in plan.materialized_events}
    for item in relative_items:
        if item.item_id in explicit_resolutions:
            continue
        persisted = persisted_by_id.get(item.item_id)
        if persisted is None or item.local_time is None or persisted.utc_instant is None:
            continue
        target_date = trip_start_date + timedelta(days=item.day_index - 1)
        if (
            persisted.local_date != target_date.isoformat()
            or persisted.local_time != item.local_time.isoformat()
            or persisted.iana_timezone != item.iana_timezone
            or persisted.tzdb_version != tz_provider.tzdb_version
        ):
            continue
        probe = probe_local_time(
            target_date,
            item.local_time,
            item.iana_timezone,
            tz_provider=tz_provider,
        )
        if probe.status != "AMBIGUOUS_LOCAL_TIME" or len(probe.candidates) != 2:
            continue
        earlier_cand, later_cand = probe.candidates[0], probe.candidates[1]
        if format_utc_iso(earlier_cand.utc_instant) == persisted.utc_instant and (
            persisted.disambiguation in {None, "EARLIER"}
        ):
            effective[item.item_id] = LocalTimeResolutionChoice(ambiguous_policy="EARLIER")
        elif format_utc_iso(later_cand.utc_instant) == persisted.utc_instant and (
            persisted.disambiguation in {None, "LATER"}
        ):
            effective[item.item_id] = LocalTimeResolutionChoice(ambiguous_policy="LATER")
    return effective


def build_stored_materialized_events(
    *,
    relative_items: tuple[RelativeDayItem, ...],
    materialized_events: tuple[ScheduledTimelineEvent | CalendarDateOnly, ...],
    preview: MaterializationPreview,
    effective_resolutions: Mapping[str, LocalTimeResolutionChoice],
    preserved_hard_booking_events: tuple[StoredMaterializedEvent, ...] = (),
) -> tuple[StoredMaterializedEvent, ...]:
    """Convert TIME-01 materialized events into lossless persisted StoredMaterializedEvent rows."""
    preview_by_id = {it.item_id: it for it in preview.items}
    stored_by_id: dict[str, StoredMaterializedEvent] = {
        ev.item_id: ev for ev in preserved_hard_booking_events
    }
    for rel, ev in zip(relative_items, materialized_events, strict=True):
        it_prev = preview_by_id.get(rel.item_id)
        choice = effective_resolutions.get(rel.item_id, LocalTimeResolutionChoice())
        dst_status = it_prev.dst_status if it_prev is not None else None
        amb_val: AmbiguousPolicy | None = (
            choice.ambiguous_policy if dst_status == "AMBIGUOUS_LOCAL_TIME" else None
        )
        nonex_val: NonexistentPolicy | None = (
            choice.nonexistent_policy if dst_status == "NONEXISTENT_LOCAL_TIME" else None
        )

        if isinstance(ev, FixedInstantEvent):
            utc_iso = format_utc_iso(ev.utc_instant)
            fold_val: Literal[0, 1] = 0
            if it_prev is not None and it_prev.probe is not None:
                for cand in it_prev.probe.candidates:
                    if cand.utc_instant == ev.utc_instant:
                        fold_val = cand.fold
                        break
            stored_by_id[ev.event_id] = StoredMaterializedEvent(
                item_id=ev.event_id,
                title=ev.title,
                time_basis="FIXED_INSTANT",
                day_index=rel.day_index,
                local_date=ev.original_local_date.isoformat(),
                local_time=ev.original_local_time.isoformat(),
                iana_timezone=ev.iana_timezone,
                utc_instant=utc_iso,
                offset_at_confirmation_seconds=ev.offset_at_confirmation_seconds,
                fold=fold_val,
                disambiguation=amb_val,
                nonexistent_policy=nonex_val,
                duration_minutes=rel.duration_minutes,
                is_hard_booking=ev.is_hard_booking,
                tzdb_version=ev.tzdb_version,
            )
        elif isinstance(ev, FixedLocalEvent):
            stored_by_id[ev.event_id] = StoredMaterializedEvent(
                item_id=ev.event_id,
                title=ev.title,
                time_basis="FIXED_LOCAL",
                day_index=rel.day_index,
                local_date=ev.local_date.isoformat(),
                local_time=ev.local_time.isoformat(),
                iana_timezone=ev.iana_timezone,
                utc_instant=format_utc_iso(ev.derived_utc_instant),
                offset_at_confirmation_seconds=ev.offset_at_confirmation_seconds,
                fold=ev.fold,
                disambiguation=ev.disambiguation if dst_status == "AMBIGUOUS_LOCAL_TIME" else None,
                nonexistent_policy=nonex_val,
                duration_minutes=ev.duration_minutes,
                is_hard_booking=ev.is_hard_booking,
                tzdb_version=ev.tzdb_version,
            )
        else:
            stored_by_id[rel.item_id] = StoredMaterializedEvent(
                item_id=rel.item_id,
                title=ev.label,
                time_basis="CALENDAR_DATE_ONLY",
                day_index=rel.day_index,
                local_date=ev.calendar_date.isoformat(),
                local_time=None,
                iana_timezone=rel.iana_timezone,
                utc_instant=None,
                offset_at_confirmation_seconds=None,
                fold=None,
                disambiguation=None,
                nonexistent_policy=None,
                duration_minutes=rel.duration_minutes,
                is_hard_booking=rel.is_hard_booking,
                tzdb_version=preview.tzdb_version,
            )
    return tuple(sorted(stored_by_id.values(), key=lambda item: item.item_id))


def prune_stale_materialized_events(plan: StoredTripPlan) -> tuple[StoredMaterializedEvent, ...]:
    """Keep persisted materialized events whose source item still matches day/time/timezone/basis.

    Refreshes non-instant metadata (`title`, `duration_minutes`, `is_hard_booking`) in place when
    the anchored start day, start wall time, timezone, and time basis are unchanged so plan reads
    and sync snapshots stay consistent after duration-only edits. Also retains materialized
    HardBookings explicitly parked in Needs Review (`day_index=None`) while their underlying plan
    record remains intact.
    """
    if not plan.materialized_events:
        return ()
    current_by_id = {it.item_id: it for it in build_relative_items_from_plan(plan)}
    kept: list[StoredMaterializedEvent] = []
    for ev in plan.materialized_events:
        rel = current_by_id.get(ev.item_id)
        if rel is None:
            parked_meta = _resolve_parked_hard_booking_meta(plan, ev)
            if parked_meta is not None:
                parked_title, parked_dur = parked_meta
                kept.append(replace(ev, title=parked_title, duration_minutes=parked_dur))
            continue
        rel_time_iso = rel.local_time.isoformat() if rel.local_time is not None else None
        expected_basis = "CALENDAR_DATE_ONLY" if rel.local_time is None else rel.target_basis
        if (
            rel.day_index != ev.day_index
            or rel_time_iso != ev.local_time
            or rel.iana_timezone != ev.iana_timezone
            or ev.time_basis != expected_basis
        ):
            continue
        kept.append(
            replace(
                ev,
                title=rel.title,
                duration_minutes=rel.duration_minutes,
                is_hard_booking=rel.is_hard_booking,
            )
        )
    return tuple(sorted(kept, key=lambda item: item.item_id))


def compute_plan_materialization_input_hash(
    *,
    plan_id: UUID,
    base_plan_revision: int,
    preview: MaterializationPreview,
    placement_conflict_ids: tuple[str, ...] = (),
) -> str:
    """Bind MaterializationPreview.preview_hash & placement conflicts to TripPlan ID & revision."""
    all_hb_conflicts = sorted(set(preview.hard_booking_conflict_ids) | set(placement_conflict_ids))
    payload: dict[str, Any] = {
        "plan_id": str(plan_id),
        "base_plan_revision": base_plan_revision,
        "materialization_preview_hash": preview.preview_hash,
        "rule_set_version": preview.rule_set_version,
        "tzdb_version": preview.tzdb_version,
    }
    if all_hb_conflicts:
        payload["hard_booking_conflict_ids"] = all_hb_conflicts
    return compute_jcs_sha256(payload)


def _serialize_candidate(cand: LocalTimeCandidate | None) -> dict[str, Any] | None:
    if cand is None:
        return None
    return {
        "utc_instant": format_utc_iso(cand.utc_instant),
        "offset_seconds": cand.offset_seconds,
        "offset_label": cand.offset_label,
        "fold": cand.fold,
        "local_date": cand.local_date.isoformat(),
        "local_time": cand.local_time.isoformat(),
    }


def _serialize_probe(probe: LocalTimeProbe | None) -> dict[str, Any] | None:
    if probe is None:
        return None
    return {
        "local_date": probe.local_date.isoformat(),
        "local_time": probe.local_time.isoformat(),
        "iana_timezone": probe.iana_timezone,
        "tzdb_version": probe.tzdb_version,
        "status": probe.status,
        "candidates": [_serialize_candidate(c) for c in probe.candidates],
        "next_valid_after_gap": _serialize_candidate(probe.next_valid_after_gap),
        "shifted_after_gap": _serialize_candidate(probe.shifted_after_gap),
        "gap_duration_seconds": probe.gap_duration_seconds,
    }


def _serialize_mat_item(item: MaterializationItemPreview) -> dict[str, Any]:
    return {
        "item_id": item.item_id,
        "day_index": item.day_index,
        "target_local_date": item.target_local_date.isoformat(),
        "local_time": item.local_time.isoformat() if item.local_time is not None else None,
        "iana_timezone": item.iana_timezone,
        "target_basis": item.target_basis,
        "duration_minutes": item.duration_minutes,
        "is_hard_booking": item.is_hard_booking,
        "out_of_range": item.out_of_range,
        "dst_status": item.dst_status,
        "resolved_utc_instant": (
            format_utc_iso(item.resolved_utc_instant)
            if item.resolved_utc_instant is not None
            else None
        ),
        "resolved_offset_seconds": item.resolved_offset_seconds,
        "requires_resolution": item.requires_resolution,
        "probe": _serialize_probe(item.probe),
    }


def serialize_materialization_preview(
    preview: MaterializationPreview,
    *,
    plan_id: UUID,
    base_plan_revision: int,
    preview_input_hash: str,
    signed_preview_token: str,
    expires_at_utc: datetime,
    placement_conflict_ids: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Serialize MaterializationPreview into canonical JSON-ready dictionary."""
    all_hb_conflicts = sorted(set(preview.hard_booking_conflict_ids) | set(placement_conflict_ids))
    can_apply = preview.can_apply_directly and len(all_hb_conflicts) == 0
    return {
        "plan_id": str(plan_id),
        "base_plan_revision": base_plan_revision,
        "trip_start_date": preview.trip_start_date.isoformat(),
        "trip_end_date": preview.trip_end_date.isoformat(),
        "tzdb_version": preview.tzdb_version,
        "rule_set_version": preview.rule_set_version,
        "preview_hash": preview.preview_hash,
        "preview_input_hash": preview_input_hash,
        "preview_token": signed_preview_token,
        "expires_at_utc": format_utc_iso(expires_at_utc),
        "can_apply_directly": can_apply,
        "items": [_serialize_mat_item(it) for it in preview.items],
        "out_of_range_item_ids": list(preview.out_of_range_item_ids),
        "unresolved_dst_item_ids": list(preview.unresolved_dst_item_ids),
        "hard_booking_conflict_ids": all_hb_conflicts,
    }
