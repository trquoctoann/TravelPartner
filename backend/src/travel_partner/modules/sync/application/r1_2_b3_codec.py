"""Strict canonicalization & validation for all 7 R1.2-B3 Sync v3 Trip commands and previews."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.sync.domain.entities import SyncCommandType
from travel_partner.modules.trips.domain.entities import (
    LIFECYCLE_RULE_SET_VERSION,
    format_utc_iso,
)
from travel_partner.modules.trips.domain.lifecycle import apply_warning_settings_patch
from travel_partner.modules.trips.domain.validators import (
    validate_optional_trip_timezone,
    validate_trip_time_boundaries,
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_RULE_SET_VERSION_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,63}$")

_BOUNDARY_FIELDS: frozenset[str] = frozenset(
    {"start_at_utc", "end_at_utc", "start_timezone", "end_timezone"}
)
_SETTINGS_FIELDS: frozenset[str] = frozenset(
    {
        "backtracking_enabled",
        "continuous_density_enabled",
        "continuous_density_hours",
        "long_travel_enabled",
        "long_travel_minutes",
        "missing_meal_enabled",
        "peak_overlap_enabled",
    }
)


def _val_err(
    field: str,
    code: str,
    message: str,
    *,
    blocking_reasons: list[str] | None = None,
) -> AppError:
    ext = {"blocking_reasons": blocking_reasons} if blocking_reasons else None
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


def _require_base_version(base_version: int | None, command_name: str) -> int:
    if isinstance(base_version, bool) or base_version is None or base_version < 1:
        raise _val_err(
            "body.base_version",
            "greater_than_equal",
            f"base_version >= 1 is required for {command_name}.",
        )
    return int(base_version)


def _parse_strict_bool(raw: Any, field: str) -> bool:
    if not isinstance(raw, bool):
        raise _val_err(field, "bool_type", "Value must be a boolean.")
    return raw


def _parse_sha256_hex(raw: Any, field: str) -> str:
    if not isinstance(raw, str) or _SHA256_HEX_RE.fullmatch(raw) is None:
        raise _val_err(
            field,
            "string_pattern_mismatch",
            "preview_input_hash must be a 64-character lowercase hex SHA-256 digest.",
        )
    return raw


def _parse_rule_set_version(raw: Any, field: str) -> str:
    if raw is None:
        return LIFECYCLE_RULE_SET_VERSION
    if not isinstance(raw, str) or _RULE_SET_VERSION_RE.fullmatch(raw) is None:
        raise _val_err(field, "value_error", "rule_set_version is invalid.")
    return raw


def _parse_optional_preview_token(raw: Any, field: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip() or raw != raw.strip() or len(raw) > 2048:
        raise _val_err(field, "value_error", "preview_token must be a valid non-empty token.")
    return raw


def _parse_optional_utc_datetime(raw: Any, field: str) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            raise _val_err(field, "datetime_parsing", "Timestamp must not be blank.")
        try:
            dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        except ValueError as exc:
            raise _val_err(field, "datetime_parsing", "Invalid ISO-8601 timestamp.") from exc
    else:
        raise _val_err(field, "datetime_parsing", "Timestamp must be an ISO-8601 string.")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise _val_err(field, "datetime_parsing", "Timestamp must include a timezone offset.")
    return dt.astimezone(UTC)


def _parse_expected_versions(raw: Any, field: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "expected_versions must be an object.")
    _reject_extra_keys(raw, frozenset({"plan_revision"}), field)
    out: dict[str, int] = {}
    if "plan_revision" in raw and raw["plan_revision"] is not None:
        val = raw["plan_revision"]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise _val_err(
                f"{field}.plan_revision",
                "greater_than_equal",
                "plan_revision must be an integer >= 1.",
            )
        out["plan_revision"] = int(val)
    return out


def parse_boundaries_preview_request(
    raw: Mapping[str, Any],
    *,
    field: str = "body",
) -> tuple[dict[str, Any], set[str]]:
    """Validate and canonicalize a boundary change proposal (shared by preview and command)."""
    provided = set(raw.keys()) & _BOUNDARY_FIELDS
    if not provided:
        raise _val_err(
            field,
            "value_error",
            "At least one boundary field (start_at_utc, end_at_utc, start_timezone, end_timezone) "
            "must be provided.",
        )

    parsed: dict[str, Any] = {}
    start_dt: datetime | None = None
    end_dt: datetime | None = None

    if "start_at_utc" in provided:
        start_dt = _parse_optional_utc_datetime(raw.get("start_at_utc"), f"{field}.start_at_utc")
        parsed["start_at_utc"] = format_utc_iso(start_dt) if start_dt is not None else None
    if "end_at_utc" in provided:
        end_dt = _parse_optional_utc_datetime(raw.get("end_at_utc"), f"{field}.end_at_utc")
        parsed["end_at_utc"] = format_utc_iso(end_dt) if end_dt is not None else None
    if "start_at_utc" in provided and "end_at_utc" in provided:
        validate_trip_time_boundaries(start_dt, end_dt)
    if "start_timezone" in provided:
        tz_val = raw.get("start_timezone")
        if tz_val is not None and not isinstance(tz_val, str):
            raise _val_err(
                f"{field}.start_timezone",
                "string_type",
                "start_timezone must be a canonical IANA timezone string or null.",
            )
        parsed["start_timezone"] = validate_optional_trip_timezone(
            tz_val, field=f"{field}.start_timezone"
        )
    if "end_timezone" in provided:
        tz_val = raw.get("end_timezone")
        if tz_val is not None and not isinstance(tz_val, str):
            raise _val_err(
                f"{field}.end_timezone",
                "string_type",
                "end_timezone must be a canonical IANA timezone string or null.",
            )
        parsed["end_timezone"] = validate_optional_trip_timezone(
            tz_val, field=f"{field}.end_timezone"
        )

    return parsed, provided


def validate_and_canonicalize_b3_command(
    *,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int | None,
    raw_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and canonicalize any of the 7 R1.2-B3 Sync v3 Trip commands."""
    bv = _require_base_version(base_version, command_type.value)
    base_meta: dict[str, Any] = {
        "base_version": bv,
        "entity_id": str(entity_id),
        "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
    }

    if command_type == SyncCommandType.TRIP_ACTIVATE:
        _reject_extra_keys(raw_payload, frozenset(), "body.payload")
        return base_meta

    if command_type == SyncCommandType.TRIP_COMPLETE:
        _reject_extra_keys(raw_payload, frozenset({"confirm_complete"}), "body.payload")
        if "confirm_complete" not in raw_payload:
            raise _val_err(
                "body.payload.confirm_complete",
                "missing",
                "confirm_complete=true is required to complete an active trip.",
                blocking_reasons=["CONFIRMATION_REQUIRED"],
            )
        confirm = _parse_strict_bool(
            raw_payload["confirm_complete"], "body.payload.confirm_complete"
        )
        return {**base_meta, "confirm_complete": confirm}

    if command_type == SyncCommandType.TRIP_CANCEL:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "rule_set_version",
                    "preview_input_hash",
                    "preview_token",
                    "confirm_cancel",
                    "acknowledge_active_hard_bookings",
                }
            ),
            "body.payload",
        )
        rsv = _parse_rule_set_version(
            raw_payload.get("rule_set_version"), "body.payload.rule_set_version"
        )
        if "preview_input_hash" not in raw_payload:
            raise _val_err(
                "body.payload.preview_input_hash",
                "missing",
                "preview_input_hash is required for trip.cancel.",
            )
        phash = _parse_sha256_hex(
            raw_payload["preview_input_hash"], "body.payload.preview_input_hash"
        )
        ptoken = _parse_optional_preview_token(
            raw_payload.get("preview_token"), "body.payload.preview_token"
        )
        if "confirm_cancel" not in raw_payload:
            raise _val_err(
                "body.payload.confirm_cancel",
                "missing",
                "confirm_cancel=true is required for trip.cancel.",
                blocking_reasons=["CONFIRMATION_REQUIRED"],
            )
        confirm_cancel = _parse_strict_bool(
            raw_payload["confirm_cancel"], "body.payload.confirm_cancel"
        )
        ack_hb = _parse_strict_bool(
            raw_payload.get("acknowledge_active_hard_bookings", False),
            "body.payload.acknowledge_active_hard_bookings",
        )
        return {
            "acknowledge_active_hard_bookings": ack_hb,
            "base_version": bv,
            "confirm_cancel": confirm_cancel,
            "entity_id": str(entity_id),
            "preview_input_hash": phash,
            "preview_token": ptoken,
            "rule_set_version": rsv,
        }

    if command_type == SyncCommandType.TRIP_ARCHIVE:
        _reject_extra_keys(raw_payload, frozenset(), "body.payload")
        return base_meta

    if command_type == SyncCommandType.TRIP_RESTORE:
        _reject_extra_keys(raw_payload, frozenset({"restore_kind"}), "body.payload")
        kind_raw = raw_payload.get("restore_kind")
        if kind_raw not in {"ARCHIVE", "TRASH"}:
            raise _val_err(
                "body.payload.restore_kind",
                "literal_error",
                "restore_kind must be explicitly 'ARCHIVE' or 'TRASH'.",
                blocking_reasons=["INVALID_RESTORE_KIND"],
            )
        return {**base_meta, "restore_kind": str(kind_raw)}

    if command_type == SyncCommandType.TRIP_UPDATE_BOUNDARIES:
        allowed_keys = _BOUNDARY_FIELDS | {
            "rule_set_version",
            "preview_input_hash",
            "preview_token",
            "confirm_hard_booking_impact",
            "out_of_range_schedule_decision",
            "expected_versions",
        }
        _reject_extra_keys(raw_payload, allowed_keys, "body.payload")
        parsed_bounds, provided_fields = parse_boundaries_preview_request(
            raw_payload, field="body.payload"
        )
        rsv = _parse_rule_set_version(
            raw_payload.get("rule_set_version"), "body.payload.rule_set_version"
        )
        if "preview_input_hash" not in raw_payload:
            raise _val_err(
                "body.payload.preview_input_hash",
                "missing",
                "preview_input_hash is required for trip.update_boundaries.",
            )
        phash = _parse_sha256_hex(
            raw_payload["preview_input_hash"], "body.payload.preview_input_hash"
        )
        ptoken = _parse_optional_preview_token(
            raw_payload.get("preview_token"), "body.payload.preview_token"
        )
        confirm_hb = _parse_strict_bool(
            raw_payload.get("confirm_hard_booking_impact", False),
            "body.payload.confirm_hard_booking_impact",
        )
        raw_sched_decision = raw_payload.get("out_of_range_schedule_decision")
        if raw_sched_decision is not None and raw_sched_decision != "PARK_NEEDS_REVIEW":
            raise _val_err(
                "body.payload.out_of_range_schedule_decision",
                "literal_error",
                "out_of_range_schedule_decision must be 'PARK_NEEDS_REVIEW' when provided.",
                blocking_reasons=["INVALID_SCHEDULE_IMPACT_DECISION"],
            )
        sched_decision: str | None = (
            str(raw_sched_decision) if raw_sched_decision is not None else None
        )
        exp_vers = _parse_expected_versions(
            raw_payload.get("expected_versions"), "body.payload.expected_versions"
        )
        canonical: dict[str, Any] = {
            "base_version": bv,
            "confirm_hard_booking_impact": confirm_hb,
            "entity_id": str(entity_id),
            "expected_versions": exp_vers,
            "out_of_range_schedule_decision": sched_decision,
            "preview_input_hash": phash,
            "preview_token": ptoken,
            "provided_fields": sorted(provided_fields),
            "rule_set_version": rsv,
        }
        for k, v in parsed_bounds.items():
            canonical[k] = v
        return canonical

    if command_type == SyncCommandType.TRIP_SETTINGS_UPDATE:
        allowed_settings = _SETTINGS_FIELDS | {"reset_to_defaults"}
        _reject_extra_keys(raw_payload, allowed_settings, "body.payload")
        reset_flag = _parse_strict_bool(
            raw_payload.get("reset_to_defaults", False),
            "body.payload.reset_to_defaults",
        )
        patch = {k: v for k, v in raw_payload.items() if k in _SETTINGS_FIELDS}
        # Validate ranges & types strictly upfront so invalid settings fail before idempotency.
        apply_warning_settings_patch(
            None,
            patch=patch,
            reset_to_defaults=reset_flag,
            field_prefix="body.payload",
        )
        canonical_settings: dict[str, Any] = {
            "base_version": bv,
            "entity_id": str(entity_id),
            "reset_to_defaults": reset_flag,
            "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
        }
        for k in sorted(patch):
            canonical_settings[k] = patch[k]
        return canonical_settings

    raise ValueError(f"Unsupported R1.2-B3 command type: {command_type!r}")


__all__ = [
    "parse_boundaries_preview_request",
    "validate_and_canonicalize_b3_command",
]
