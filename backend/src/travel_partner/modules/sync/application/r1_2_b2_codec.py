"""Strict validation and canonicalization codec for the 17 R1.2-B2 Sync v3 commands.

Pure application-layer module (zero FastAPI, Pydantic, SQLAlchemy, or platform imports).
Enforces `extra='forbid'`, F4 strict optional identifier semantics (distinguishing None/omitted
from invalid empty/whitespace strings), canonical UTC/local-time/date parsing preserving exact
HH:MM:SS seconds, exact integer minor-unit money parsing, and fail-closed DST resolution.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, cast
from uuid import UUID

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.execution.domain.entities import (
    VALID_CHECKLIST_PHASES,
    VALID_CHECKLIST_STATUSES,
)
from travel_partner.modules.finance.domain.money import (
    CURRENCY_REGISTRY_VERSION,
    MoneyDomainError,
    get_currency_spec,
)
from travel_partner.modules.itinerary.application.execution_adapter import (
    map_execution_domain_error,
    parse_disruption_recovery_request,
    parse_manual_opening_overrides,
    parse_manual_place_availabilities,
    parse_manual_travel_estimates,
    parse_ripple_shift_request,
    parse_transport_switch_request,
)
from travel_partner.modules.itinerary.domain.execution_types import (
    EXECUTION_RULE_SET_VERSION,
    RED_CONFLICT_CODES,
    VALID_AMBIGUOUS_POLICIES,
    VALID_BOOKING_TARGET_KINDS,
    VALID_EXECUTION_STATUSES,
    VALID_ITEM_KINDS,
    VALID_NONEXISTENT_POLICIES,
    VALID_TIME_BASES,
    VALID_TRANSPORT_MODES,
    ExecutionDomainError,
    parse_exact_minor_int,
    parse_iso_date_strict,
    parse_local_time_strict,
    parse_utc_instant_strict,
    validate_iana_timezone,
)
from travel_partner.modules.itinerary.domain.records import (
    MaterializedAmbiguousPolicy,
    MaterializedNonexistentPolicy,
    NormalizedTimeBasis,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousLocalTimeError,
    NonexistentLocalTimeError,
    TimeDomainError,
    TzProvider,
    format_utc_iso,
    resolve_local_time,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType

_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
_INT64_MAX = (2**63) - 1
_VALID_RESOLUTION_ACTIONS: frozenset[str] = frozenset({"REATTACH", "EDIT", "MARK_CANCELLED"})
_VALID_FX_SOURCE_TYPES: frozenset[str] = frozenset(
    {"PROVIDER_REFERENCE", "MANUAL_OVERRIDE", "CARD_STATEMENT", "CASH_EXCHANGE"}
)
_VALID_ROUNDING_MODES: frozenset[str] = frozenset(
    {"ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_DOWN"}
)


def b2_val_err(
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
        detail=message if blocking_reasons else "Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
        extensions=ext,
    )


def reject_extra_keys(raw: Mapping[str, Any], allowed: frozenset[str], field: str) -> None:
    extra = sorted(str(k) for k in raw if k not in allowed)
    if extra:
        raise b2_val_err(
            f"{field}.{extra[0]}",
            "extra_forbidden",
            "Unexpected field is not permitted.",
        )


def parse_uuid_str(raw: Any, field: str) -> str:
    if isinstance(raw, UUID):
        return str(raw)
    if not isinstance(raw, str):
        raise b2_val_err(field, "uuid_parsing", "Value must be a valid UUID string.")
    try:
        return str(UUID(raw))
    except ValueError as exc:
        raise b2_val_err(field, "uuid_parsing", "Value must be a valid UUID string.") from exc


def parse_optional_uuid_str(raw: Any, field: str) -> str | None:
    """Strictly distinguish None from invalid/empty string (F4 parity)."""
    if raw is None:
        return None
    return parse_uuid_str(raw, field)


def parse_required_text(raw: Any, field: str, *, max_len: int) -> str:
    if not isinstance(raw, str):
        raise b2_val_err(field, "string_type", "Value must be a string.")
    trimmed = raw.strip()
    if not trimmed:
        raise b2_val_err(field, "string_too_short", "Value must not be empty.")
    if len(trimmed) > max_len:
        raise b2_val_err(field, "string_too_long", f"Value exceeds {max_len} characters.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in trimmed):
        raise b2_val_err(field, "value_error", "Value must not contain control characters.")
    return trimmed


def parse_required_id_strict(raw: Any, field: str, *, max_len: int = 128) -> str:
    if not isinstance(raw, str):
        raise b2_val_err(field, "string_type", "Identifier must be a string.")
    if not raw or raw != raw.strip():
        raise b2_val_err(
            field,
            "value_error",
            "Identifier must be a non-empty trimmed string.",
            blocking_reasons=["INVALID_IDENTIFIER"],
        )
    if len(raw) > max_len:
        raise b2_val_err(field, "string_too_long", f"Identifier exceeds {max_len} characters.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise b2_val_err(field, "value_error", "Identifier must not contain control characters.")
    return raw


def parse_optional_id_strict(raw: Any, field: str, *, max_len: int = 128) -> str | None:
    if raw is None:
        return None
    return parse_required_id_strict(raw, field, max_len=max_len)


def parse_notes(raw: Any, field: str, *, max_len: int = 2000) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise b2_val_err(field, "string_type", "Notes must be a string.")
    if len(raw) > max_len:
        raise b2_val_err(field, "string_too_long", f"Notes exceed {max_len} characters.")
    return raw


def parse_int_range(raw: Any, field: str, *, lo: int, hi: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise b2_val_err(field, "int_type", "Value must be an integer.")
    if raw < lo or raw > hi:
        raise b2_val_err(field, "value_error", f"Value must be between {lo} and {hi}.")
    return int(raw)


def parse_bool_strict(raw: Any, field: str) -> bool:
    if not isinstance(raw, bool):
        raise b2_val_err(field, "bool_type", "Value must be a boolean.")
    return raw


def parse_hash_64(raw: Any, field: str) -> str:
    val = parse_required_text(raw, field, max_len=64).lower()
    if _HEX_64_RE.fullmatch(val) is None:
        raise b2_val_err(
            field,
            "string_pattern_mismatch",
            "Expected 64-character lowercase hexadecimal SHA-256 hash.",
        )
    return val


def parse_optional_minor_str(raw: Any, field: str) -> str | None:
    if raw is None:
        return None
    try:
        val = parse_exact_minor_int(raw, field)
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field=field) from exc
    if val < 0 or val > _INT64_MAX:
        raise b2_val_err(
            field,
            "value_error",
            "Monetary minor-unit amount must be in 0..2^63-1.",
            blocking_reasons=["INVALID_MONEY_VALUE"],
        )
    return str(val)


def parse_optional_currency_code(raw: Any, field: str) -> str | None:
    if raw is None:
        return None
    code = parse_required_id_strict(raw, field, max_len=3).upper()
    try:
        get_currency_spec(code)
    except MoneyDomainError as exc:
        raise b2_val_err(field, "value_error", exc.message, blocking_reasons=[exc.code]) from exc
    return code


def parse_expected_versions(
    raw: Any,
    *,
    allowed_keys: frozenset[str],
    field: str,
) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise b2_val_err(field, "dict_type", "expected_versions must be an object.")
    reject_extra_keys(raw, allowed_keys, field)
    out: dict[str, int] = {}
    for key in sorted(raw.keys()):
        val = raw[key]
        if val is not None:
            out[key] = parse_int_range(val, f"{field}.{key}", lo=1, hi=_INT64_MAX)
    return out


def parse_string_list(raw: Any, field: str, *, max_items: int, max_len: int = 128) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise b2_val_err(field, "list_type", "Value must be a list.")
    if len(raw) > max_items:
        raise b2_val_err(field, "too_long", f"List cannot exceed {max_items} entries.")
    return [
        parse_required_id_strict(item, f"{field}[{i}]", max_len=max_len)
        for i, item in enumerate(raw)
    ]


def parse_dismissed_warnings(raw: Any, field: str) -> list[str]:
    """Validate and normalize Yellow warning dismissals; block dismissing Red conflicts."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise b2_val_err(field, "list_type", "dismissed_warnings must be a list.")
    if len(raw) > 200:
        raise b2_val_err(field, "too_long", "dismissed_warnings cannot exceed 200 entries.")
    normalized: list[str] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        ef = f"{field}[{idx}]"
        if isinstance(entry, str):
            parts = entry.split("|")
            if len(parts) != 3 or any(not p.strip() for p in parts):
                raise b2_val_err(
                    ef,
                    "value_error",
                    (
                        "Dismissal string must match "
                        "'<finding_fingerprint>|<finding_code>|<input_revision_hash>'."
                    ),
                )
            fp, code, rev_hash = parts[0].strip(), parts[1].strip(), parts[2].strip()
        elif isinstance(entry, Mapping):
            reject_extra_keys(
                entry,
                frozenset({"finding_fingerprint", "finding_code", "input_revision_hash"}),
                ef,
            )
            fp = parse_required_id_strict(
                entry.get("finding_fingerprint"), f"{ef}.finding_fingerprint"
            )
            code = parse_required_id_strict(entry.get("finding_code"), f"{ef}.finding_code")
            rev_hash = parse_required_id_strict(
                entry.get("input_revision_hash"), f"{ef}.input_revision_hash"
            )
        else:
            raise b2_val_err(ef, "value_error", "Dismissal entry must be a string or object.")
        if code in RED_CONFLICT_CODES:
            raise b2_val_err(
                ef,
                "value_error",
                f"Red conflict '{code}' is non-dismissible.",
                blocking_reasons=["RED_CONFLICT_NON_DISMISSIBLE"],
            )
        token = f"{fp}|{code}|{rev_hash}"
        if token not in seen:
            seen.add(token)
            normalized.append(token)
    return sorted(normalized)


def parse_segment_transport(raw: Any, field: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise b2_val_err(field, "dict_type", "segment_transport must be an object.")
    reject_extra_keys(
        raw,
        frozenset(
            {
                "mode",
                "from_item_id",
                "duration_minutes",
                "cost_minor",
                "cost_currency",
                "source",
            }
        ),
        field,
    )
    mode_raw = raw.get("mode")
    if not isinstance(mode_raw, str) or mode_raw not in VALID_TRANSPORT_MODES:
        raise b2_val_err(f"{field}.mode", "literal_error", "Invalid segment transport mode.")
    out: dict[str, Any] = {"mode": mode_raw}
    if "from_item_id" in raw and raw["from_item_id"] is not None:
        out["from_item_id"] = parse_required_id_strict(raw["from_item_id"], f"{field}.from_item_id")
    if "duration_minutes" in raw and raw["duration_minutes"] is not None:
        out["duration_minutes"] = parse_int_range(
            raw["duration_minutes"], f"{field}.duration_minutes", lo=0, hi=10_000
        )
    if "cost_minor" in raw and raw["cost_minor"] is not None:
        out["cost_minor"] = parse_optional_minor_str(raw["cost_minor"], f"{field}.cost_minor")
        curr = parse_optional_currency_code(raw.get("cost_currency"), f"{field}.cost_currency")
        if curr is None:
            raise b2_val_err(
                f"{field}.cost_currency",
                "missing",
                "cost_currency is required when cost_minor is provided.",
            )
        out["cost_currency"] = curr
    if "source" in raw and raw["source"] is not None:
        src = parse_required_id_strict(raw["source"], f"{field}.source", max_len=64)
        out["source"] = src
    return out


def parse_inline_fx_snapshot_dict(raw: Any, field: str) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise b2_val_err(field, "dict_type", "fx_snapshot must be an object.")
    reject_extra_keys(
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
    source_type = raw.get("source_type", "MANUAL_OVERRIDE")
    if source_type not in _VALID_FX_SOURCE_TYPES:
        raise b2_val_err(f"{field}.source_type", "literal_error", "Invalid FX source_type.")
    rounding_mode = raw.get("rounding_mode", "ROUND_HALF_EVEN")
    if rounding_mode not in _VALID_ROUNDING_MODES:
        raise b2_val_err(f"{field}.rounding_mode", "literal_error", "Invalid FX rounding_mode.")
    try:
        _, obs_iso = parse_utc_instant_strict(
            raw.get("observed_at_utc"), f"{field}.observed_at_utc"
        )
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field=f"{field}.observed_at_utc") from exc
    base_c = parse_optional_currency_code(raw.get("base_currency"), f"{field}.base_currency")
    quote_c = parse_optional_currency_code(raw.get("quote_currency"), f"{field}.quote_currency")
    if base_c is None or quote_c is None:
        raise b2_val_err(field, "missing", "base_currency and quote_currency are required.")
    return {
        "snapshot_key": parse_required_id_strict(
            raw.get("snapshot_key"), f"{field}.snapshot_key", max_len=128
        ),
        "base_currency": base_c,
        "quote_currency": quote_c,
        "rate": parse_required_id_strict(raw.get("rate"), f"{field}.rate", max_len=64),
        "source_type": source_type,
        "source_ref": parse_required_text(
            raw.get("source_ref", "manual"), f"{field}.source_ref", max_len=160
        ),
        "observed_at_utc": obs_iso,
        "rounding_mode": rounding_mode,
        "currency_registry_version": parse_required_id_strict(
            raw.get("currency_registry_version", CURRENCY_REGISTRY_VERSION),
            f"{field}.currency_registry_version",
            max_len=64,
        ),
    }


@dataclass(frozen=True, slots=True)
class ResolvedTemporalFields:
    """Authoritative resolved temporal columns for StoredScheduleItem / StoredBooking."""

    time_basis: NormalizedTimeBasis
    start_utc: datetime | None
    end_utc: datetime | None
    local_date: date | None
    local_time: time | None
    iana_timezone: str | None
    offset_seconds: int | None
    fold: Literal[0, 1] | None
    ambiguous_policy: MaterializedAmbiguousPolicy | None
    nonexistent_policy: MaterializedNonexistentPolicy | None
    tzdb_version: str | None
    duration_minutes: int
    start_minute: int
    end_minute: int


def resolve_temporal_fields(
    *,
    time_basis: str,
    start_utc_raw: Any = None,
    end_utc_raw: Any = None,
    local_date_raw: Any = None,
    local_time_raw: Any = None,
    iana_timezone_raw: Any = None,
    ambiguous_policy_raw: Any = None,
    nonexistent_policy_raw: Any = None,
    duration_minutes_raw: Any = None,
    default_timezone: str = "UTC",
    require_local_time_for_relative: bool = False,
    field_prefix: str = "body.payload",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> ResolvedTemporalFields:
    """Resolve and validate FIXED_INSTANT / FIXED_LOCAL / RELATIVE_DAY fields fail-closed."""
    if time_basis not in VALID_TIME_BASES:
        raise b2_val_err(f"{field_prefix}.time_basis", "literal_error", "Invalid time_basis.")

    tz_name: str
    if iana_timezone_raw is not None:
        try:
            tz_name = validate_iana_timezone(
                iana_timezone_raw, f"{field_prefix}.iana_timezone", tz_provider=tz_provider
            )
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=f"{field_prefix}.iana_timezone") from exc
    else:
        tz_name = default_timezone

    tz_info = tz_provider.get_tzinfo(tz_name)

    if time_basis == "FIXED_INSTANT":
        if start_utc_raw is None:
            raise b2_val_err(
                f"{field_prefix}.start_utc",
                "missing",
                "FIXED_INSTANT requires start_utc.",
            )
        try:
            s_dt, _ = parse_utc_instant_strict(start_utc_raw, f"{field_prefix}.start_utc")
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=f"{field_prefix}.start_utc") from exc
        if end_utc_raw is not None:
            try:
                e_dt, _ = parse_utc_instant_strict(end_utc_raw, f"{field_prefix}.end_utc")
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{field_prefix}.end_utc") from exc
            if e_dt <= s_dt:
                raise b2_val_err(
                    f"{field_prefix}.end_utc",
                    "value_error",
                    "end_utc must be strictly after start_utc.",
                    blocking_reasons=["INVALID_DURATION"],
                )
            dur = max(1, int((e_dt - s_dt).total_seconds() // 60))
        elif duration_minutes_raw is not None:
            dur = parse_int_range(
                duration_minutes_raw, f"{field_prefix}.duration_minutes", lo=1, hi=10_080
            )
            e_dt = s_dt + timedelta(minutes=dur)
        else:
            raise b2_val_err(
                f"{field_prefix}.end_utc",
                "missing",
                "FIXED_INSTANT requires end_utc or duration_minutes.",
            )
        local_dt = s_dt.astimezone(tz_info)
        off_td = local_dt.utcoffset()
        off_sec = int(off_td.total_seconds()) if off_td is not None else 0
        ld = local_dt.date()
        lt = local_dt.time().replace(microsecond=0)
        s_min = lt.hour * 60 + lt.minute
        e_min = min(2880, max(s_min + 1, s_min + dur))
        return ResolvedTemporalFields(
            time_basis="FIXED_INSTANT",
            start_utc=s_dt.astimezone(UTC),
            end_utc=e_dt.astimezone(UTC),
            local_date=ld,
            local_time=lt,
            iana_timezone=tz_name,
            offset_seconds=off_sec,
            fold=1 if local_dt.fold == 1 else 0,
            ambiguous_policy=None,
            nonexistent_policy=None,
            tzdb_version=tz_provider.tzdb_version,
            duration_minutes=dur,
            start_minute=s_min,
            end_minute=e_min,
        )

    if time_basis == "FIXED_LOCAL":
        if local_date_raw is None or local_time_raw is None:
            raise b2_val_err(
                f"{field_prefix}.local_date",
                "missing",
                "FIXED_LOCAL requires local_date and local_time.",
            )
        try:
            ld = parse_iso_date_strict(local_date_raw, f"{field_prefix}.local_date")
            lt, _ = parse_local_time_strict(local_time_raw, f"{field_prefix}.local_time")
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=f"{field_prefix}.local_time") from exc
        dur = parse_int_range(
            duration_minutes_raw if duration_minutes_raw is not None else 60,
            f"{field_prefix}.duration_minutes",
            lo=1,
            hi=10_080,
        )
        amb_raw = ambiguous_policy_raw if ambiguous_policy_raw is not None else "REJECT"
        nonex_raw = nonexistent_policy_raw if nonexistent_policy_raw is not None else "REJECT"
        if amb_raw not in VALID_AMBIGUOUS_POLICIES:
            raise b2_val_err(
                f"{field_prefix}.ambiguous_policy", "literal_error", "Invalid ambiguous_policy."
            )
        if nonex_raw not in VALID_NONEXISTENT_POLICIES:
            raise b2_val_err(
                f"{field_prefix}.nonexistent_policy",
                "literal_error",
                "Invalid nonexistent_policy.",
            )
        amb: MaterializedAmbiguousPolicy = cast(MaterializedAmbiguousPolicy, amb_raw)
        nonex: MaterializedNonexistentPolicy = cast(MaterializedNonexistentPolicy, nonex_raw)
        try:
            resolved = resolve_local_time(
                ld,
                lt,
                tz_name,
                ambiguous_policy=amb,
                nonexistent_policy=nonex,
                tz_provider=tz_provider,
            )
        except (AmbiguousLocalTimeError, NonexistentLocalTimeError, TimeDomainError) as exc:
            raise b2_val_err(
                f"{field_prefix}.local_time",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc
        s_utc = resolved.utc_instant.astimezone(UTC)
        e_utc = s_utc + timedelta(minutes=dur)
        s_min = resolved.local_time.hour * 60 + resolved.local_time.minute
        e_min = min(2880, max(s_min + 1, s_min + dur))
        return ResolvedTemporalFields(
            time_basis="FIXED_LOCAL",
            start_utc=s_utc,
            end_utc=e_utc,
            local_date=resolved.local_date,
            local_time=resolved.local_time,
            iana_timezone=tz_name,
            offset_seconds=resolved.offset_seconds,
            fold=1 if resolved.fold == 1 else 0,
            ambiguous_policy=amb,
            nonexistent_policy=nonex,
            tzdb_version=tz_provider.tzdb_version,
            duration_minutes=dur,
            start_minute=s_min,
            end_minute=e_min,
        )

    # RELATIVE_DAY: strictly forbids fabricated UTC or calendar dates.
    if start_utc_raw is not None or end_utc_raw is not None or local_date_raw is not None:
        raise b2_val_err(
            f"{field_prefix}.time_basis",
            "value_error",
            "RELATIVE_DAY items must not carry fabricated UTC instants or calendar dates.",
            blocking_reasons=["INVALID_TIME_VALUE"],
        )
    lt_opt: time | None = None
    if local_time_raw is not None:
        try:
            lt_opt, _ = parse_local_time_strict(local_time_raw, f"{field_prefix}.local_time")
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=f"{field_prefix}.local_time") from exc
    elif require_local_time_for_relative:
        raise b2_val_err(
            f"{field_prefix}.local_time",
            "missing",
            "RELATIVE_DAY requires local_time.",
        )
    dur = parse_int_range(
        duration_minutes_raw if duration_minutes_raw is not None else 60,
        f"{field_prefix}.duration_minutes",
        lo=1,
        hi=1440,
    )
    s_min = (lt_opt.hour * 60 + lt_opt.minute) if lt_opt is not None else 540
    e_min = min(2880, max(s_min + 1, s_min + dur))
    return ResolvedTemporalFields(
        time_basis="RELATIVE_DAY",
        start_utc=None,
        end_utc=None,
        local_date=None,
        local_time=lt_opt,
        iana_timezone=tz_name,
        offset_seconds=None,
        fold=None,
        ambiguous_policy=None,
        nonexistent_policy=None,
        tzdb_version=None,
        duration_minutes=dur,
        start_minute=s_min,
        end_minute=e_min,
    )


def _require_create_base_version(base_version: int | None) -> None:
    if base_version is not None and base_version != 0:
        raise b2_val_err(
            "body.base_version",
            "value_error",
            "Create command requires base_version to be null or 0.",
        )


def _require_existing_base_version(base_version: int | None) -> int:
    if base_version is None or isinstance(base_version, bool) or base_version < 1:
        raise b2_val_err(
            "body.base_version",
            "greater_than_equal",
            "Command requires base_version >= 1.",
        )
    return int(base_version)


def _parse_wgs84_opt(raw: Any, field: str, lo: float, hi: float) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise b2_val_err(
            field, "float_type", "Coordinate must be a finite number or decimal string."
        )
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            raise b2_val_err(field, "float_parsing", "Coordinate must be a finite number.")
        try:
            val = float(cleaned)
        except ValueError as exc:
            raise b2_val_err(field, "float_parsing", "Coordinate must be a finite number.") from exc
    else:
        raise b2_val_err(
            field, "float_type", "Coordinate must be a finite number or decimal string."
        )
    if not math.isfinite(val) or val < lo or val > hi:
        raise b2_val_err(field, "value_error", f"Coordinate must be finite and in [{lo}, {hi}].")
    return 0.0 if val == 0.0 else val


def _canonicalize_temporal_input(raw: Mapping[str, Any], field: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "time_basis" in raw:
        tb = raw["time_basis"]
        if not isinstance(tb, str) or tb not in VALID_TIME_BASES:
            raise b2_val_err(f"{field}.time_basis", "literal_error", "Invalid time_basis.")
        out["time_basis"] = tb
    if "start_utc" in raw:
        if raw["start_utc"] is None:
            out["start_utc"] = None
        else:
            try:
                _, iso = parse_utc_instant_strict(raw["start_utc"], f"{field}.start_utc")
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{field}.start_utc") from exc
            out["start_utc"] = iso
    if "end_utc" in raw:
        if raw["end_utc"] is None:
            out["end_utc"] = None
        else:
            try:
                _, iso = parse_utc_instant_strict(raw["end_utc"], f"{field}.end_utc")
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{field}.end_utc") from exc
            out["end_utc"] = iso
    if "local_date" in raw:
        if raw["local_date"] is None:
            out["local_date"] = None
        else:
            try:
                out["local_date"] = parse_iso_date_strict(
                    raw["local_date"], f"{field}.local_date"
                ).isoformat()
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{field}.local_date") from exc
    if "local_time" in raw:
        if raw["local_time"] is None:
            out["local_time"] = None
        else:
            try:
                _, lt_str = parse_local_time_strict(raw["local_time"], f"{field}.local_time")
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{field}.local_time") from exc
            out["local_time"] = lt_str
    if "iana_timezone" in raw:
        if raw["iana_timezone"] is None:
            out["iana_timezone"] = None
        else:
            try:
                out["iana_timezone"] = validate_iana_timezone(
                    raw["iana_timezone"], f"{field}.iana_timezone"
                )
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{field}.iana_timezone") from exc
    if "ambiguous_policy" in raw:
        ap = raw["ambiguous_policy"]
        if ap is not None and (not isinstance(ap, str) or ap not in VALID_AMBIGUOUS_POLICIES):
            raise b2_val_err(
                f"{field}.ambiguous_policy", "literal_error", "Invalid ambiguous_policy."
            )
        out["ambiguous_policy"] = ap
    if "nonexistent_policy" in raw:
        np_val = raw["nonexistent_policy"]
        if np_val is not None and (
            not isinstance(np_val, str) or np_val not in VALID_NONEXISTENT_POLICIES
        ):
            raise b2_val_err(
                f"{field}.nonexistent_policy", "literal_error", "Invalid nonexistent_policy."
            )
        out["nonexistent_policy"] = np_val
    if "duration_minutes" in raw:
        dm = raw["duration_minutes"]
        out["duration_minutes"] = (
            parse_int_range(dm, f"{field}.duration_minutes", lo=1, hi=10_080)
            if dm is not None
            else None
        )
    return out


def validate_and_canonicalize_b2_command(
    *,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int | None,
    raw_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Strictly validate and canonicalize any of the 17 R1.2-B2 Sync v3 commands."""
    if not isinstance(raw_payload, Mapping):
        raise b2_val_err("body.payload", "dict_type", "Command payload must be an object.")
    pf = "body.payload"

    if command_type == SyncCommandType.SCHEDULE_ITEM_CREATE:
        _require_create_base_version(base_version)
        reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_id",
                    "plan_id",
                    "item_key",
                    "title",
                    "kind",
                    "fixity",
                    "leg_key",
                    "day_trip_key",
                    "day_index",
                    "time_basis",
                    "start_utc",
                    "end_utc",
                    "local_date",
                    "local_time",
                    "iana_timezone",
                    "ambiguous_policy",
                    "nonexistent_policy",
                    "duration_minutes",
                    "place_id",
                    "child_place_ids",
                    "meals_included",
                    "is_meal",
                    "is_must_go",
                    "indoor_suitable",
                    "notes",
                    "segment_transport",
                    "allow_needs_review",
                    "expected_versions",
                }
            ),
            pf,
        )
        fixity_raw = raw_payload.get("fixity", "FLEXIBLE")
        if fixity_raw == "HARD_BOOKING":
            raise b2_val_err(
                f"{pf}.fixity",
                "value_error",
                "HardBooking items must be created via booking.upsert, not schedule.item.create.",
                blocking_reasons=["HARD_BOOKING_PROTECTED"],
            )
        if fixity_raw not in {"FLEXIBLE", "PINNED"}:
            raise b2_val_err(f"{pf}.fixity", "literal_error", "fixity must be FLEXIBLE or PINNED.")
        kind_raw = raw_payload.get("kind", "SINGLE_PLACE")
        if not isinstance(kind_raw, str) or kind_raw not in VALID_ITEM_KINDS:
            raise b2_val_err(f"{pf}.kind", "literal_error", "Invalid schedule item kind.")
        if "time_basis" not in raw_payload:
            raise b2_val_err(f"{pf}.time_basis", "missing", "time_basis is required.")
        temporal = _canonicalize_temporal_input(raw_payload, pf)
        indoor_raw = raw_payload.get("indoor_suitable")
        out: dict[str, Any] = {
            "entity_id": str(entity_id),
            "trip_id": parse_uuid_str(raw_payload.get("trip_id"), f"{pf}.trip_id"),
            "plan_id": parse_optional_uuid_str(raw_payload.get("plan_id"), f"{pf}.plan_id"),
            "item_key": parse_optional_id_strict(
                raw_payload.get("item_key"), f"{pf}.item_key", max_len=128
            )
            or str(entity_id),
            "title": parse_required_text(raw_payload.get("title"), f"{pf}.title", max_len=240),
            "kind": kind_raw,
            "fixity": fixity_raw,
            "leg_key": parse_required_id_strict(
                raw_payload.get("leg_key"), f"{pf}.leg_key", max_len=64
            ),
            "day_trip_key": parse_optional_id_strict(
                raw_payload.get("day_trip_key"), f"{pf}.day_trip_key", max_len=64
            ),
            "day_index": parse_int_range(
                raw_payload.get("day_index"), f"{pf}.day_index", lo=1, hi=90
            ),
            "place_id": parse_optional_id_strict(
                raw_payload.get("place_id"), f"{pf}.place_id", max_len=128
            ),
            "child_place_ids": parse_string_list(
                raw_payload.get("child_place_ids"), f"{pf}.child_place_ids", max_items=50
            ),
            "meals_included": parse_string_list(
                raw_payload.get("meals_included"), f"{pf}.meals_included", max_items=10, max_len=32
            ),
            "is_meal": parse_bool_strict(raw_payload.get("is_meal", False), f"{pf}.is_meal"),
            "is_must_go": parse_bool_strict(
                raw_payload.get("is_must_go", False), f"{pf}.is_must_go"
            ),
            "indoor_suitable": (
                parse_bool_strict(indoor_raw, f"{pf}.indoor_suitable")
                if indoor_raw is not None
                else None
            ),
            "notes": parse_notes(raw_payload.get("notes"), f"{pf}.notes"),
            "segment_transport": parse_segment_transport(
                raw_payload.get("segment_transport"), f"{pf}.segment_transport"
            ),
            "allow_needs_review": parse_bool_strict(
                raw_payload.get("allow_needs_review", False), f"{pf}.allow_needs_review"
            ),
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=frozenset({"plan_revision"}),
                field=f"{pf}.expected_versions",
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }
        out.update(temporal)
        return out

    if command_type == SyncCommandType.SCHEDULE_ITEM_UPDATE:
        bv = _require_existing_base_version(base_version)
        allowed_patch = frozenset(
            {
                "title",
                "kind",
                "leg_key",
                "day_trip_key",
                "day_index",
                "time_basis",
                "start_utc",
                "end_utc",
                "local_date",
                "local_time",
                "iana_timezone",
                "ambiguous_policy",
                "nonexistent_policy",
                "duration_minutes",
                "place_id",
                "child_place_ids",
                "meals_included",
                "is_meal",
                "is_must_go",
                "indoor_suitable",
                "notes",
                "segment_transport",
                "dismissed_warnings",
                "allow_needs_review",
                "expected_versions",
            }
        )
        reject_extra_keys(raw_payload, allowed_patch, pf)
        patch: dict[str, Any] = {}
        if "title" in raw_payload:
            patch["title"] = parse_required_text(raw_payload["title"], f"{pf}.title", max_len=240)
        if "kind" in raw_payload:
            kr = raw_payload["kind"]
            if not isinstance(kr, str) or kr not in VALID_ITEM_KINDS:
                raise b2_val_err(f"{pf}.kind", "literal_error", "Invalid schedule item kind.")
            patch["kind"] = kr
        if "leg_key" in raw_payload:
            patch["leg_key"] = parse_required_id_strict(
                raw_payload["leg_key"], f"{pf}.leg_key", max_len=64
            )
        if "day_trip_key" in raw_payload:
            patch["day_trip_key"] = parse_optional_id_strict(
                raw_payload["day_trip_key"], f"{pf}.day_trip_key", max_len=64
            )
        if "day_index" in raw_payload:
            patch["day_index"] = parse_int_range(
                raw_payload["day_index"], f"{pf}.day_index", lo=1, hi=90
            )
        patch.update(_canonicalize_temporal_input(raw_payload, pf))
        if "place_id" in raw_payload:
            patch["place_id"] = parse_optional_id_strict(
                raw_payload["place_id"], f"{pf}.place_id", max_len=128
            )
        if "child_place_ids" in raw_payload:
            patch["child_place_ids"] = parse_string_list(
                raw_payload["child_place_ids"], f"{pf}.child_place_ids", max_items=50
            )
        if "meals_included" in raw_payload:
            patch["meals_included"] = parse_string_list(
                raw_payload["meals_included"], f"{pf}.meals_included", max_items=10, max_len=32
            )
        if "is_meal" in raw_payload:
            patch["is_meal"] = parse_bool_strict(raw_payload["is_meal"], f"{pf}.is_meal")
        if "is_must_go" in raw_payload:
            patch["is_must_go"] = parse_bool_strict(raw_payload["is_must_go"], f"{pf}.is_must_go")
        if "indoor_suitable" in raw_payload:
            iv = raw_payload["indoor_suitable"]
            patch["indoor_suitable"] = (
                parse_bool_strict(iv, f"{pf}.indoor_suitable") if iv is not None else None
            )
        if "notes" in raw_payload:
            patch["notes"] = parse_notes(raw_payload["notes"], f"{pf}.notes")
        if "segment_transport" in raw_payload:
            patch["segment_transport"] = parse_segment_transport(
                raw_payload["segment_transport"], f"{pf}.segment_transport"
            )
        if "dismissed_warnings" in raw_payload:
            patch["dismissed_warnings"] = parse_dismissed_warnings(
                raw_payload["dismissed_warnings"], f"{pf}.dismissed_warnings"
            )
        if not patch:
            raise b2_val_err(pf, "value_error", "schedule.item.update requires at least one field.")
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "patch": patch,
            "allow_needs_review": parse_bool_strict(
                raw_payload.get("allow_needs_review", False), f"{pf}.allow_needs_review"
            ),
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=frozenset({"plan_revision"}),
                field=f"{pf}.expected_versions",
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.SCHEDULE_ITEM_DELETE:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(raw_payload, frozenset({"return_to_backup", "expected_versions"}), pf)
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "return_to_backup": parse_bool_strict(
                raw_payload.get("return_to_backup", True), f"{pf}.return_to_backup"
            ),
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=frozenset({"plan_revision"}),
                field=f"{pf}.expected_versions",
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.SCHEDULE_ITEM_SET_STATUS:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(raw_payload, frozenset({"execution_status", "return_to_backup"}), pf)
        st = raw_payload.get("execution_status")
        if not isinstance(st, str) or st not in VALID_EXECUTION_STATUSES:
            raise b2_val_err(f"{pf}.execution_status", "literal_error", "Invalid execution_status.")
        ret_b = parse_bool_strict(
            raw_payload.get("return_to_backup", False), f"{pf}.return_to_backup"
        )
        if ret_b and st != "SKIPPED":
            raise b2_val_err(
                f"{pf}.return_to_backup",
                "value_error",
                "return_to_backup is only permitted when execution_status is SKIPPED.",
            )
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "execution_status": st,
            "return_to_backup": ret_b,
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.SCHEDULE_ITEM_PIN_TOGGLE:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(raw_payload, frozenset({"pinned", "expected_versions"}), pf)
        if "pinned" not in raw_payload:
            raise b2_val_err(f"{pf}.pinned", "missing", "pinned boolean is required.")
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "pinned": parse_bool_strict(raw_payload["pinned"], f"{pf}.pinned"),
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=frozenset({"plan_revision"}),
                field=f"{pf}.expected_versions",
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type in {
        SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
        SyncCommandType.SCHEDULE_DISRUPTION_APPLY,
        SyncCommandType.SCHEDULE_TRANSPORT_SWITCH,
    }:
        bv = _require_existing_base_version(base_version)
        allowed_exp = (
            frozenset({"trip_version", "budget_version"})
            if command_type == SyncCommandType.SCHEDULE_TRANSPORT_SWITCH
            else frozenset({"trip_version"})
        )
        reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "preview_input_hash",
                    "rule_set_version",
                    "preview_token",
                    "request",
                    "manual_travel_estimates",
                    "manual_place_availabilities",
                    "manual_opening_overrides",
                    "expected_versions",
                }
            ),
            pf,
        )
        rsv = parse_required_id_strict(
            raw_payload.get("rule_set_version"), f"{pf}.rule_set_version", max_len=64
        )
        p_hash = parse_hash_64(raw_payload.get("preview_input_hash"), f"{pf}.preview_input_hash")
        p_token = parse_optional_id_strict(
            raw_payload.get("preview_token"), f"{pf}.preview_token", max_len=2048
        )
        if command_type == SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY:
            canon_req, _ = parse_ripple_shift_request(
                raw_payload.get("request"), field=f"{pf}.request"
            )
        elif command_type == SyncCommandType.SCHEDULE_DISRUPTION_APPLY:
            canon_req, _ = parse_disruption_recovery_request(
                raw_payload.get("request"), field=f"{pf}.request"
            )
        else:
            canon_req, _ = parse_transport_switch_request(
                raw_payload.get("request"), field=f"{pf}.request"
            )
        canon_travel, _ = parse_manual_travel_estimates(
            raw_payload.get("manual_travel_estimates"), field=f"{pf}.manual_travel_estimates"
        )
        canon_avail, _ = parse_manual_place_availabilities(
            raw_payload.get("manual_place_availabilities"),
            field=f"{pf}.manual_place_availabilities",
        )
        canon_overrides, _ = parse_manual_opening_overrides(
            raw_payload.get("manual_opening_overrides"), field=f"{pf}.manual_opening_overrides"
        )
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "rule_set_version": rsv,
            "preview_input_hash": p_hash,
            "preview_token": p_token,
            "request": canon_req,
            "manual_travel_estimates": canon_travel,
            "manual_place_availabilities": canon_avail,
            "manual_opening_overrides": canon_overrides,
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=allowed_exp,
                field=f"{pf}.expected_versions",
            ),
        }

    if command_type == SyncCommandType.BOOKING_UPSERT:
        if base_version is not None and (isinstance(base_version, bool) or base_version < 0):
            raise b2_val_err(
                "body.base_version", "greater_than_equal", "base_version must be >= 0 or null."
            )
        reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_id",
                    "plan_id",
                    "booking_key",
                    "title",
                    "is_hard_booking",
                    "target_kind",
                    "target_id",
                    "scheduled_day",
                    "time_basis",
                    "start_utc",
                    "end_utc",
                    "local_date",
                    "local_time",
                    "iana_timezone",
                    "ambiguous_policy",
                    "nonexistent_policy",
                    "duration_minutes",
                    "check_in_buffer_minutes",
                    "provider_name",
                    "confirmation_ref",
                    "source_amount_minor",
                    "source_currency",
                    "fx_snapshot_id",
                    "fx_snapshot",
                    "linked_estimate_key",
                    "free_cancellation_deadline_utc",
                    "place_id",
                    "notes",
                    "expected_versions",
                }
            ),
            pf,
        )
        tk = raw_payload.get("target_kind")
        if not isinstance(tk, str) or tk not in VALID_BOOKING_TARGET_KINDS:
            raise b2_val_err(f"{pf}.target_kind", "literal_error", "Invalid booking target_kind.")
        if "time_basis" not in raw_payload:
            raise b2_val_err(f"{pf}.time_basis", "missing", "time_basis is required.")
        temporal = _canonicalize_temporal_input(raw_payload, pf)
        sched_day_raw = raw_payload.get("scheduled_day")
        sched_day = (
            parse_int_range(sched_day_raw, f"{pf}.scheduled_day", lo=1, hi=90)
            if sched_day_raw is not None
            else None
        )
        fcd_raw = raw_payload.get("free_cancellation_deadline_utc")
        fcd_iso: str | None = None
        if fcd_raw is not None:
            try:
                _, fcd_iso = parse_utc_instant_strict(
                    fcd_raw, f"{pf}.free_cancellation_deadline_utc"
                )
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(
                    exc, field=f"{pf}.free_cancellation_deadline_utc"
                ) from exc
        src_minor = parse_optional_minor_str(
            raw_payload.get("source_amount_minor"), f"{pf}.source_amount_minor"
        )
        src_curr = parse_optional_currency_code(
            raw_payload.get("source_currency"), f"{pf}.source_currency"
        )
        if src_minor is not None and src_curr is None:
            raise b2_val_err(
                f"{pf}.source_currency",
                "missing",
                "source_currency is required when source_amount_minor is provided.",
            )
        if src_minor is None and src_curr is not None:
            raise b2_val_err(
                f"{pf}.source_amount_minor",
                "missing",
                "source_amount_minor is required when source_currency is provided.",
            )
        fx_snap_id = parse_optional_uuid_str(
            raw_payload.get("fx_snapshot_id"), f"{pf}.fx_snapshot_id"
        )
        fx_snap = parse_inline_fx_snapshot_dict(raw_payload.get("fx_snapshot"), f"{pf}.fx_snapshot")
        if fx_snap_id is not None and fx_snap is not None:
            raise b2_val_err(
                f"{pf}.fx_snapshot",
                "value_error",
                "Provide either fx_snapshot_id or inline fx_snapshot, not both.",
            )
        conf_ref_provided = "confirmation_ref" in raw_payload
        conf_ref_val: str | None = None
        if conf_ref_provided and raw_payload["confirmation_ref"] is not None:
            conf_ref_val = parse_required_text(
                raw_payload["confirmation_ref"], f"{pf}.confirmation_ref", max_len=128
            )
        out = {
            "entity_id": str(entity_id),
            "base_version": int(base_version) if base_version is not None else 0,
            "trip_id": parse_uuid_str(raw_payload.get("trip_id"), f"{pf}.trip_id"),
            "plan_id": parse_optional_uuid_str(raw_payload.get("plan_id"), f"{pf}.plan_id"),
            "booking_key": parse_optional_id_strict(
                raw_payload.get("booking_key"), f"{pf}.booking_key", max_len=128
            )
            or str(entity_id),
            "title": parse_required_text(raw_payload.get("title"), f"{pf}.title", max_len=240),
            "is_hard_booking": parse_bool_strict(
                raw_payload.get("is_hard_booking", True), f"{pf}.is_hard_booking"
            ),
            "target_kind": tk,
            "target_id": parse_required_id_strict(
                raw_payload.get("target_id"), f"{pf}.target_id", max_len=128
            ),
            "scheduled_day": sched_day,
            "check_in_buffer_minutes": parse_int_range(
                raw_payload.get("check_in_buffer_minutes", 0),
                f"{pf}.check_in_buffer_minutes",
                lo=0,
                hi=1440,
            ),
            "provider_name": parse_notes(
                raw_payload.get("provider_name"), f"{pf}.provider_name", max_len=160
            ).strip(),
            "confirmation_ref_provided": conf_ref_provided,
            "confirmation_ref": conf_ref_val,
            "source_amount_minor": src_minor,
            "source_currency": src_curr,
            "fx_snapshot_id": fx_snap_id,
            "fx_snapshot": fx_snap,
            "linked_estimate_key": parse_optional_id_strict(
                raw_payload.get("linked_estimate_key"), f"{pf}.linked_estimate_key", max_len=128
            ),
            "free_cancellation_deadline_utc": fcd_iso,
            "place_id": parse_optional_uuid_str(raw_payload.get("place_id"), f"{pf}.place_id"),
            "notes": parse_notes(raw_payload.get("notes"), f"{pf}.notes"),
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=frozenset({"plan_revision", "budget_version"}),
                field=f"{pf}.expected_versions",
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }
        out.update(temporal)
        return out

    if command_type == SyncCommandType.BOOKING_CANCEL:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(
            raw_payload,
            frozenset({"reason", "remove_linked_schedule_items", "expected_versions"}),
            pf,
        )
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "reason": parse_notes(raw_payload.get("reason"), f"{pf}.reason", max_len=240).strip(),
            "remove_linked_schedule_items": parse_bool_strict(
                raw_payload.get("remove_linked_schedule_items", True),
                f"{pf}.remove_linked_schedule_items",
            ),
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=frozenset({"plan_revision", "budget_version"}),
                field=f"{pf}.expected_versions",
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.NEEDS_REVIEW_RESOLVE:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "entry_key",
                    "resolution_action",
                    "target_kind",
                    "target_id",
                    "scheduled_day",
                    "booking_updates",
                    "expected_versions",
                }
            ),
            pf,
        )
        action_raw = raw_payload.get("resolution_action")
        if not isinstance(action_raw, str) or action_raw not in _VALID_RESOLUTION_ACTIONS:
            raise b2_val_err(
                f"{pf}.resolution_action",
                "literal_error",
                "resolution_action must be REATTACH, EDIT, or MARK_CANCELLED.",
            )
        tk_raw = raw_payload.get("target_kind")
        if tk_raw is not None and (
            not isinstance(tk_raw, str) or tk_raw not in VALID_BOOKING_TARGET_KINDS
        ):
            raise b2_val_err(f"{pf}.target_kind", "literal_error", "Invalid target_kind.")
        sd_raw = raw_payload.get("scheduled_day")
        sd = (
            parse_int_range(sd_raw, f"{pf}.scheduled_day", lo=1, hi=90)
            if sd_raw is not None
            else None
        )
        bu_raw = raw_payload.get("booking_updates")
        booking_updates: dict[str, Any] = {}
        if bu_raw is not None:
            if not isinstance(bu_raw, Mapping):
                raise b2_val_err(
                    f"{pf}.booking_updates", "dict_type", "booking_updates must be an object."
                )
            reject_extra_keys(
                bu_raw,
                frozenset(
                    {
                        "title",
                        "notes",
                        "target_kind",
                        "target_id",
                        "scheduled_day",
                        "time_basis",
                        "start_utc",
                        "end_utc",
                        "local_date",
                        "local_time",
                        "iana_timezone",
                        "ambiguous_policy",
                        "nonexistent_policy",
                        "duration_minutes",
                    }
                ),
                f"{pf}.booking_updates",
            )
            if "title" in bu_raw:
                booking_updates["title"] = parse_required_text(
                    bu_raw["title"], f"{pf}.booking_updates.title", max_len=240
                )
            if "notes" in bu_raw:
                booking_updates["notes"] = parse_notes(
                    bu_raw["notes"], f"{pf}.booking_updates.notes"
                )
            if "target_kind" in bu_raw:
                btk = bu_raw["target_kind"]
                if not isinstance(btk, str) or btk not in VALID_BOOKING_TARGET_KINDS:
                    raise b2_val_err(
                        f"{pf}.booking_updates.target_kind", "literal_error", "Invalid target_kind."
                    )
                booking_updates["target_kind"] = btk
            if "target_id" in bu_raw:
                booking_updates["target_id"] = parse_required_id_strict(
                    bu_raw["target_id"], f"{pf}.booking_updates.target_id", max_len=128
                )
            if "scheduled_day" in bu_raw:
                bs = bu_raw["scheduled_day"]
                booking_updates["scheduled_day"] = (
                    parse_int_range(bs, f"{pf}.booking_updates.scheduled_day", lo=1, hi=90)
                    if bs is not None
                    else None
                )
            booking_updates.update(_canonicalize_temporal_input(bu_raw, f"{pf}.booking_updates"))
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "entry_key": parse_required_id_strict(
                raw_payload.get("entry_key"), f"{pf}.entry_key", max_len=128
            ),
            "resolution_action": action_raw,
            "target_kind": tk_raw,
            "target_id": parse_optional_id_strict(
                raw_payload.get("target_id"), f"{pf}.target_id", max_len=128
            ),
            "scheduled_day": sd,
            "booking_updates": booking_updates,
            "expected_versions": parse_expected_versions(
                raw_payload.get("expected_versions"),
                allowed_keys=frozenset({"booking_version", "budget_version"}),
                field=f"{pf}.expected_versions",
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.LODGING_UPSERT:
        if base_version is not None and (isinstance(base_version, bool) or base_version < 0):
            raise b2_val_err(
                "body.base_version", "greater_than_equal", "base_version must be >= 0 or null."
            )
        reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_id",
                    "plan_id",
                    "leg_key",
                    "name",
                    "address",
                    "latitude",
                    "longitude",
                    "check_in_local_date",
                    "check_in_local_time",
                    "check_out_local_date",
                    "check_out_local_time",
                    "iana_timezone",
                    "occupants",
                    "estimated_minor",
                    "booking_id",
                    "notes",
                }
            ),
            pf,
        )
        try:
            ci_date = parse_iso_date_strict(
                raw_payload.get("check_in_local_date"), f"{pf}.check_in_local_date"
            )
            co_date = parse_iso_date_strict(
                raw_payload.get("check_out_local_date"), f"{pf}.check_out_local_date"
            )
            tz_val = validate_iana_timezone(raw_payload.get("iana_timezone"), f"{pf}.iana_timezone")
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field=pf) from exc
        if co_date < ci_date:
            raise b2_val_err(
                f"{pf}.check_out_local_date",
                "value_error",
                "check_out_local_date must be >= check_in_local_date.",
            )
        ci_time_raw = raw_payload.get("check_in_local_time")
        co_time_raw = raw_payload.get("check_out_local_time")
        ci_time_str: str | None = None
        co_time_str: str | None = None
        if ci_time_raw is not None:
            try:
                _, ci_time_str = parse_local_time_strict(ci_time_raw, f"{pf}.check_in_local_time")
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{pf}.check_in_local_time") from exc
        if co_time_raw is not None:
            try:
                _, co_time_str = parse_local_time_strict(co_time_raw, f"{pf}.check_out_local_time")
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{pf}.check_out_local_time") from exc
        lat = _parse_wgs84_opt(raw_payload.get("latitude"), f"{pf}.latitude", -90.0, 90.0)
        lon = _parse_wgs84_opt(raw_payload.get("longitude"), f"{pf}.longitude", -180.0, 180.0)
        if (lat is None) != (lon is None):
            raise b2_val_err(
                f"{pf}.latitude",
                "value_error",
                "latitude and longitude must either both be provided or both be null.",
            )
        return {
            "entity_id": str(entity_id),
            "base_version": int(base_version) if base_version is not None else 0,
            "trip_id": parse_uuid_str(raw_payload.get("trip_id"), f"{pf}.trip_id"),
            "plan_id": parse_optional_uuid_str(raw_payload.get("plan_id"), f"{pf}.plan_id"),
            "leg_key": parse_required_id_strict(
                raw_payload.get("leg_key"), f"{pf}.leg_key", max_len=64
            ),
            "name": parse_required_text(raw_payload.get("name"), f"{pf}.name", max_len=240),
            "address": parse_notes(
                raw_payload.get("address"), f"{pf}.address", max_len=400
            ).strip(),
            "latitude": f"{lat:.7f}".rstrip("0").rstrip(".") if lat is not None else None,
            "longitude": f"{lon:.7f}".rstrip("0").rstrip(".") if lon is not None else None,
            "check_in_local_date": ci_date.isoformat(),
            "check_in_local_time": ci_time_str,
            "check_out_local_date": co_date.isoformat(),
            "check_out_local_time": co_time_str,
            "iana_timezone": tz_val,
            "occupants": parse_int_range(
                raw_payload.get("occupants", 1), f"{pf}.occupants", lo=1, hi=50
            ),
            "estimated_minor": parse_optional_minor_str(
                raw_payload.get("estimated_minor"), f"{pf}.estimated_minor"
            ),
            "booking_id": parse_optional_uuid_str(
                raw_payload.get("booking_id"), f"{pf}.booking_id"
            ),
            "notes": parse_notes(raw_payload.get("notes"), f"{pf}.notes"),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.LODGING_DELETE:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(raw_payload, frozenset(), pf)
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.CHECKLIST_ITEM_CREATE:
        _require_create_base_version(base_version)
        reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_id",
                    "title",
                    "phase",
                    "due_date",
                    "notes",
                    "linked_place_id",
                    "linked_booking_id",
                }
            ),
            pf,
        )
        phase_raw = raw_payload.get("phase", "OTHER")
        if not isinstance(phase_raw, str) or phase_raw not in VALID_CHECKLIST_PHASES:
            raise b2_val_err(f"{pf}.phase", "literal_error", "Invalid checklist phase.")
        due_raw = raw_payload.get("due_date")
        due_str: str | None = None
        if due_raw is not None:
            try:
                due_str = parse_iso_date_strict(due_raw, f"{pf}.due_date").isoformat()
            except ExecutionDomainError as exc:
                raise map_execution_domain_error(exc, field=f"{pf}.due_date") from exc
        return {
            "entity_id": str(entity_id),
            "trip_id": parse_uuid_str(raw_payload.get("trip_id"), f"{pf}.trip_id"),
            "title": parse_required_text(raw_payload.get("title"), f"{pf}.title", max_len=240),
            "phase": phase_raw,
            "due_date": due_str,
            "notes": parse_notes(raw_payload.get("notes"), f"{pf}.notes"),
            "linked_place_id": parse_optional_uuid_str(
                raw_payload.get("linked_place_id"), f"{pf}.linked_place_id"
            ),
            "linked_booking_id": parse_optional_uuid_str(
                raw_payload.get("linked_booking_id"), f"{pf}.linked_booking_id"
            ),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.CHECKLIST_ITEM_UPDATE:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(
            raw_payload,
            frozenset(
                {"title", "phase", "due_date", "notes", "linked_place_id", "linked_booking_id"}
            ),
            pf,
        )
        patch = {}
        if "title" in raw_payload:
            patch["title"] = parse_required_text(raw_payload["title"], f"{pf}.title", max_len=240)
        if "phase" in raw_payload:
            ph = raw_payload["phase"]
            if not isinstance(ph, str) or ph not in VALID_CHECKLIST_PHASES:
                raise b2_val_err(f"{pf}.phase", "literal_error", "Invalid checklist phase.")
            patch["phase"] = ph
        if "due_date" in raw_payload:
            dd = raw_payload["due_date"]
            if dd is None:
                patch["due_date"] = None
            else:
                try:
                    patch["due_date"] = parse_iso_date_strict(dd, f"{pf}.due_date").isoformat()
                except ExecutionDomainError as exc:
                    raise map_execution_domain_error(exc, field=f"{pf}.due_date") from exc
        if "notes" in raw_payload:
            patch["notes"] = parse_notes(raw_payload["notes"], f"{pf}.notes")
        if "linked_place_id" in raw_payload:
            patch["linked_place_id"] = parse_optional_uuid_str(
                raw_payload["linked_place_id"], f"{pf}.linked_place_id"
            )
        if "linked_booking_id" in raw_payload:
            patch["linked_booking_id"] = parse_optional_uuid_str(
                raw_payload["linked_booking_id"], f"{pf}.linked_booking_id"
            )
        if not patch:
            raise b2_val_err(
                pf, "value_error", "checklist.item.update requires at least one field."
            )
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "patch": patch,
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.CHECKLIST_ITEM_SET_STATUS:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(raw_payload, frozenset({"status"}), pf)
        st = raw_payload.get("status")
        if not isinstance(st, str) or st not in VALID_CHECKLIST_STATUSES:
            raise b2_val_err(f"{pf}.status", "literal_error", "Invalid checklist status.")
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "status": st,
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    if command_type == SyncCommandType.CHECKLIST_ITEM_DELETE:
        bv = _require_existing_base_version(base_version)
        reject_extra_keys(raw_payload, frozenset(), pf)
        return {
            "entity_id": str(entity_id),
            "base_version": bv,
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }

    raise b2_val_err(
        "body.command_type", "literal_error", f"Unsupported B2 command: {command_type}"
    )


def checklist_due_milestone_utc(due_date: date) -> datetime:
    """Canonical UTC milestone (`YYYY-MM-DDT09:00:00Z`) for a checklist DATE_ONLY due date."""
    return datetime(due_date.year, due_date.month, due_date.day, 9, 0, 0, tzinfo=UTC)


def format_canonical_utc(dt: datetime) -> str:
    return format_utc_iso(dt)
