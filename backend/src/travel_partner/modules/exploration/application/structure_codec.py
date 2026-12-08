"""Pure application-layer codec for Exploring CandidateRoute structural preview & apply.

Validates and canonicalizes `CandidateStructureCommand` and `CandidateStructureDecisions`
payloads strictly (extra keys forbidden) and serializes `CandidateRouteImpactPreview`
consistently across both preview endpoints and `409 REPREVIEW_REQUIRED` responses.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.exploration.domain.entities import (
    CandidateMainStop,
    normalize_city,
    normalize_country,
)
from travel_partner.modules.exploration.domain.structure import (
    CandidateDayTripAction,
    CandidateDayTripDecision,
    CandidateInsertStopCommand,
    CandidateMergeAdjacentStopsCommand,
    CandidateRemoveDayTripCommand,
    CandidateRemoveStopCommand,
    CandidateReorderStopsCommand,
    CandidateRouteImpactPreview,
    CandidateStructureCommand,
    CandidateStructureDecisions,
    CandidateTransitDataAction,
)
from travel_partner.modules.trips.domain.entities import format_utc_iso

_UPPER_2_RE = re.compile(r"^[A-Z]{2}$")
_VALID_TRANSIT_ACTIONS: frozenset[str] = frozenset(
    {"REUSE", "KEEP_IN_NEEDS_REVIEW", "DISCARD_WITH_CONFIRMATION"}
)
_VALID_DAY_TRIP_ACTIONS: frozenset[str] = frozenset({"REASSIGN_STOP", "REMOVE"})
_VALID_SPEND_TIERS: frozenset[str] = frozenset({"BUDGET", "MID", "COMFORT", "LUXURY"})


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


def parse_and_canonicalize_candidate_structure_command(
    raw: Any,
    *,
    field: str = "body.command",
) -> tuple[dict[str, Any], CandidateStructureCommand, dict[str, Any]]:
    """Parse and canonicalize CandidateStructureCommand strictly with extra stop metadata."""
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "command must be a JSON object.")
    cmd_type = _parse_non_empty_str(raw.get("type"), f"{field}.type", max_len=48)

    if cmd_type == "CandidateInsertStop":
        _reject_extra_keys(raw, frozenset({"type", "insert_index", "stop"}), field)
        insert_index = _parse_int_range(
            raw.get("insert_index"), f"{field}.insert_index", lo=0, hi=30
        )
        stop_raw = raw.get("stop")
        if not isinstance(stop_raw, Mapping):
            raise _val_err(f"{field}.stop", "dict_type", "stop must be a JSON object.")
        _reject_extra_keys(
            stop_raw,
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
            f"{field}.stop",
        )
        stop_key = _parse_non_empty_str(
            stop_raw.get("stop_key"), f"{field}.stop.stop_key", max_len=64
        )
        city_code = normalize_city(
            _parse_non_empty_str(stop_raw.get("city_code"), f"{field}.stop.city_code", max_len=32)
        )
        country_code = _parse_country_code(
            stop_raw.get("country_code"), f"{field}.stop.country_code"
        )
        timezone = _parse_timezone(stop_raw.get("timezone"), f"{field}.stop.timezone")
        nights = _parse_int_range(stop_raw.get("nights"), f"{field}.stop.nights", lo=0, hi=89)
        est_minor = _parse_non_negative_minor(
            stop_raw.get("estimated_minor"), f"{field}.stop.estimated_minor", allow_none=True
        )
        overlap_minor = (
            _parse_non_negative_minor(
                stop_raw.get("overlap_lodging_minor", 0),
                f"{field}.stop.overlap_lodging_minor",
                allow_none=False,
            )
            or 0
        )
        spend_tier_raw = stop_raw.get("spend_tier")
        spend_tier: str | None = None
        if spend_tier_raw is not None:
            spend_tier = _parse_non_empty_str(
                spend_tier_raw, f"{field}.stop.spend_tier", max_len=16
            ).upper()
            if spend_tier not in _VALID_SPEND_TIERS:
                raise _val_err(
                    f"{field}.stop.spend_tier", "literal_error", "Invalid spend_tier value."
                )
        notes = _parse_notes(stop_raw.get("notes"), f"{field}.stop.notes")
        canonical = {
            "type": "CandidateInsertStop",
            "insert_index": insert_index,
            "stop": {
                "stop_key": stop_key,
                "city_code": city_code,
                "country_code": country_code,
                "timezone": timezone,
                "nights": nights,
                "estimated_minor": str(est_minor) if est_minor is not None else None,
                "overlap_lodging_minor": str(overlap_minor),
                "spend_tier": spend_tier,
                "notes": notes,
            },
        }
        domain_cmd: CandidateStructureCommand = CandidateInsertStopCommand(
            stop=CandidateMainStop(
                stop_id=stop_key,
                city_code=city_code,
                country_code=country_code,
                timezone=timezone,
                nights=nights,
                estimated_minor=est_minor,
                overlap_lodging_minor=overlap_minor,
                purpose_note=notes,
            ),
            insert_index=insert_index,
        )
        return (
            canonical,
            domain_cmd,
            {"stop_key": stop_key, "spend_tier": spend_tier, "notes": notes},
        )

    if cmd_type == "CandidateRemoveStop":
        _reject_extra_keys(raw, frozenset({"type", "stop_key"}), field)
        stop_key = _parse_non_empty_str(raw.get("stop_key"), f"{field}.stop_key", max_len=64)
        return (
            {"type": "CandidateRemoveStop", "stop_key": stop_key},
            CandidateRemoveStopCommand(stop_id=stop_key),
            {},
        )

    if cmd_type == "CandidateReorderStops":
        _reject_extra_keys(raw, frozenset({"type", "ordered_stop_keys"}), field)
        order_raw = raw.get("ordered_stop_keys")
        if not isinstance(order_raw, list) or not order_raw:
            raise _val_err(
                f"{field}.ordered_stop_keys",
                "list_type",
                "ordered_stop_keys must be a non-empty list of stop keys.",
            )
        ordered = [
            _parse_non_empty_str(item, f"{field}.ordered_stop_keys[{idx}]", max_len=64)
            for idx, item in enumerate(order_raw)
        ]
        return (
            {"type": "CandidateReorderStops", "ordered_stop_keys": ordered},
            CandidateReorderStopsCommand(ordered_stop_ids=tuple(ordered)),
            {},
        )

    if cmd_type == "CandidateRemoveDayTrip":
        _reject_extra_keys(raw, frozenset({"type", "day_trip_key"}), field)
        dt_key = _parse_non_empty_str(raw.get("day_trip_key"), f"{field}.day_trip_key", max_len=64)
        return (
            {"type": "CandidateRemoveDayTrip", "day_trip_key": dt_key},
            CandidateRemoveDayTripCommand(day_trip_id=dt_key),
            {},
        )

    if cmd_type == "CandidateMergeAdjacentStops":
        _reject_extra_keys(raw, frozenset({"type", "first_stop_key", "second_stop_key"}), field)
        first_key = _parse_non_empty_str(
            raw.get("first_stop_key"), f"{field}.first_stop_key", max_len=64
        )
        second_key = _parse_non_empty_str(
            raw.get("second_stop_key"), f"{field}.second_stop_key", max_len=64
        )
        return (
            {
                "type": "CandidateMergeAdjacentStops",
                "first_stop_key": first_key,
                "second_stop_key": second_key,
            },
            CandidateMergeAdjacentStopsCommand(first_stop_id=first_key, second_stop_id=second_key),
            {},
        )

    raise _val_err(
        f"{field}.type",
        "literal_error",
        "Unsupported CandidateStructureCommand type.",
    )


def parse_and_canonicalize_candidate_decisions(
    raw: Any,
    *,
    field: str = "body.payload.decisions",
) -> tuple[dict[str, Any], CandidateStructureDecisions]:
    """Parse and canonicalize CandidateStructureDecisions strictly."""
    if raw is None:
        return (
            {
                "transit_data_actions": [],
                "day_trip_actions": [],
                "confirm_adjacent_city_merge": False,
            },
            CandidateStructureDecisions(),
        )
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "decisions must be a JSON object.")
    _reject_extra_keys(
        raw,
        frozenset({"transit_data_actions", "day_trip_actions", "confirm_adjacent_city_merge"}),
        field,
    )

    transit_map: dict[str, CandidateTransitDataAction] = {}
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
                        "Invalid CandidateTransitDataAction.",
                    )
                transit_map[tk] = cast(CandidateTransitDataAction, act)
        elif isinstance(tr_raw, list):
            for idx, entry in enumerate(tr_raw):
                ef = f"{field}.transit_data_actions[{idx}]"
                if not isinstance(entry, list) or len(entry) != 2:
                    raise _val_err(ef, "value_error", "Expected [transit_key, action].")
                tk = _parse_non_empty_str(entry[0], f"{ef}[0]", max_len=64)
                act = _parse_non_empty_str(entry[1], f"{ef}[1]", max_len=32)
                if act not in _VALID_TRANSIT_ACTIONS:
                    raise _val_err(f"{ef}[1]", "literal_error", "Invalid transit action.")
                transit_map[tk] = cast(CandidateTransitDataAction, act)
        else:
            raise _val_err(
                f"{field}.transit_data_actions",
                "value_error",
                "transit_data_actions must be a map or list of [transit_key, action] pairs.",
            )

    dt_map: dict[str, CandidateDayTripDecision] = {}
    dt_raw = raw.get("day_trip_actions")
    if dt_raw is not None:
        entries: list[tuple[str, Any, str]] = []
        if isinstance(dt_raw, Mapping):
            for k, v in dt_raw.items():
                dk = _parse_non_empty_str(k, f"{field}.day_trip_actions", max_len=64)
                entries.append((dk, v, f"{field}.day_trip_actions.{dk}"))
        elif isinstance(dt_raw, list):
            for idx, item in enumerate(dt_raw):
                ef = f"{field}.day_trip_actions[{idx}]"
                if not isinstance(item, list) or len(item) != 2:
                    raise _val_err(ef, "value_error", "Expected [day_trip_key, decision].")
                dk = _parse_non_empty_str(item[0], f"{ef}[0]", max_len=64)
                entries.append((dk, item[1], f"{ef}[1]"))
        else:
            raise _val_err(
                f"{field}.day_trip_actions",
                "value_error",
                "day_trip_actions must be a map or list of [day_trip_key, decision] pairs.",
            )
        for dk, dec_obj, dec_field in entries:
            if not isinstance(dec_obj, Mapping):
                raise _val_err(dec_field, "dict_type", "Day-trip decision must be a JSON object.")
            _reject_extra_keys(dec_obj, frozenset({"action", "target_stop_key"}), dec_field)
            act = _parse_non_empty_str(dec_obj.get("action"), f"{dec_field}.action", max_len=32)
            if act not in _VALID_DAY_TRIP_ACTIONS:
                raise _val_err(
                    f"{dec_field}.action", "literal_error", "Invalid CandidateDayTripAction."
                )
            target_raw = dec_obj.get("target_stop_key")
            target_stop = (
                _parse_non_empty_str(target_raw, f"{dec_field}.target_stop_key", max_len=64)
                if target_raw is not None
                else None
            )
            dt_map[dk] = CandidateDayTripDecision(
                action=cast(CandidateDayTripAction, act),
                target_stop_id=target_stop,
            )

    confirm_merge = raw.get("confirm_adjacent_city_merge", False)
    if not isinstance(confirm_merge, bool):
        raise _val_err(f"{field}.confirm_adjacent_city_merge", "bool_type", "Expected boolean.")

    canonical = {
        "transit_data_actions": [[k, transit_map[k]] for k in sorted(transit_map)],
        "day_trip_actions": [
            [
                k,
                {
                    "action": dt_map[k].action,
                    "target_stop_key": dt_map[k].target_stop_id,
                },
            ]
            for k in sorted(dt_map)
        ],
        "confirm_adjacent_city_merge": confirm_merge,
    }
    domain = CandidateStructureDecisions(
        transit_data_actions=tuple((k, transit_map[k]) for k in sorted(transit_map)),
        day_trip_actions=tuple((k, dt_map[k]) for k in sorted(dt_map)),
        confirm_adjacent_city_merge=confirm_merge,
    )
    return canonical, domain


def serialize_candidate_preview(
    preview: CandidateRouteImpactPreview,
    *,
    signed_preview_token: str,
) -> dict[str, Any]:
    """Serialize CandidateRouteImpactPreview into canonical JSON-ready dictionary."""
    return {
        "command_type": preview.command_type,
        "route_id": preview.route_id,
        "base_route_revision": preview.base_route_revision,
        "rule_set_version": preview.rule_set_version,
        "preview_input_hash": preview.preview_input_hash,
        "preview_token": signed_preview_token,
        "expires_at_utc": format_utc_iso(preview.expires_at_utc),
        "can_proceed_with_decisions": preview.can_proceed_with_decisions,
        "resulting_stop_count": preview.resulting_stop_count,
        "resulting_total_days": preview.resulting_total_days,
        "blocking_reasons": list(preview.blocking_reasons),
        "broken_transits_with_data_ids": list(preview.broken_transits_with_data_ids),
        "reusable_broken_transit_ids": list(preview.reusable_broken_transit_ids),
        "orphaned_day_trip_ids": list(preview.orphaned_day_trip_ids),
        "adjacent_merge_pairs": [[a, b] for a, b in preview.adjacent_merge_pairs],
        "country_reentry_warnings": list(preview.country_reentry_warnings),
        "resulting_estimate_status": preview.resulting_estimate_status,
    }
