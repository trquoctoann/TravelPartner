"""Authoritative R1.1-B3 sync handlers: structural Preview/Apply, date materialization & transits.

Pure application-layer orchestration (zero FastAPI/Pydantic/SQLAlchemy imports) executing inside
the atomic `SyncUnitOfWork` under `SELECT ... FROM public.trips WHERE id = :trip_id FOR UPDATE`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.preview_tokens import (
    DEFAULT_PREVIEW_TTL_SECONDS,
    PreviewTokenClaims,
    PreviewTokenSigner,
)
from travel_partner.modules.exploration.application.structure_codec import (
    parse_and_canonicalize_candidate_decisions,
    parse_and_canonicalize_candidate_structure_command,
    serialize_candidate_preview,
)
from travel_partner.modules.exploration.domain.entities import (
    ROUTE_RULE_SET_VERSION,
    BoundaryKind,
    BoundaryPoint,
    CandidateRoute,
    DecisionRequiredError,
    HardBookingProtectionError,
    OvernightKind,
    RepreviewRequiredError,
    RouteInvariantError,
    TransitOption,
    TransitStatus,
    TripState,
    UnsupportedCommandError,
    normalize_city,
)
from travel_partner.modules.exploration.domain.records import (
    StoredCandidateDayTrip,
    StoredCandidateRoute,
    StoredCandidateStop,
    StoredCandidateTransit,
    StoredRouteCostLine,
)
from travel_partner.modules.exploration.domain.structure import (
    CandidateMergeAdjacentStopsCommand,
    CandidateRouteImpactPreview,
    apply_candidate_route_structure_change,
    preview_candidate_route_structure_change,
)
from travel_partner.modules.finance.domain.budget import UnitBasis
from travel_partner.modules.finance.domain.records import (
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.application.structure_codec import (
    build_stored_materialized_events,
    compute_plan_materialization_input_hash,
    evaluate_preserved_hard_booking_placements,
    merge_persisted_materialization_resolutions,
    parse_and_canonicalize_materialize_resolutions,
    parse_and_canonicalize_plan_decisions,
    parse_and_canonicalize_plan_structure_command,
    parse_iso_calendar_date,
    partition_plan_temporal_inputs,
    prune_stale_materialized_events,
    serialize_materialization_preview,
    serialize_plan_preview,
)
from travel_partner.modules.itinerary.domain.entities import (
    TripPlan,
    assert_plan_invariants,
    build_boundary_transits,
)
from travel_partner.modules.itinerary.domain.records import (
    PlanSnapshotDiff,
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredMaterializedEvent,
    StoredNeedsReviewEntry,
    StoredTripBoundaryTransit,
    StoredTripLeg,
    StoredTripPlan,
)
from travel_partner.modules.itinerary.domain.structure import (
    StructureImpactPreview,
    apply_structure_change,
    preview_structure_change,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    TIME_RULE_SET_VERSION,
    FixedInstantEvent,
    FixedLocalEvent,
    MaterializationBlockedError,
    MaterializationPreview,
    TimeDomainError,
    TzProvider,
    apply_materialize_trip_dates,
    preview_materialize_trip_dates,
    resolve_local_time,
)
from travel_partner.modules.places.domain.entities import WishlistPriority
from travel_partner.modules.sync.application.ports import SyncIdempotentOutput, SyncUnitOfWork
from travel_partner.modules.sync.application.r1_2_b3_hooks import (
    cancel_plan_tzdb_outbox,
    reconcile_trip_lifecycle_outbox,
)
from travel_partner.modules.sync.domain.entities import (
    AffectedEntityAck,
    SyncChangeType,
    SyncCommandType,
)
from travel_partner.modules.trips.domain.entities import (
    Trip,
    TripStatus,
)
from travel_partner.modules.trips.domain.validators import validate_trip_time_boundaries

_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_TRANSIT_STATUSES: frozenset[str] = frozenset({"UNSPECIFIED", "SPECIFIED"})
_VALID_OVERNIGHT_KINDS: frozenset[str] = frozenset({"NONE", "ON_TRANSPORT", "TRANSIT_LODGING"})
_VALID_BOUNDARY_KINDS: frozenset[str] = frozenset({"START", "END"})

B3_SYNC_COMMAND_TYPES: frozenset[SyncCommandType] = frozenset(
    {
        SyncCommandType.ROUTE_STRUCTURE_APPLY,
        SyncCommandType.PLAN_STRUCTURE_APPLY,
        SyncCommandType.PLAN_DATES_MATERIALIZE,
        SyncCommandType.PLAN_TRANSIT_SELECT_OPTION,
        SyncCommandType.PLAN_BOUNDARY_TRANSIT_SET,
    }
)


def _val_err(
    field: str,
    code: str,
    message: str,
    *,
    blocking_reasons: list[str] | None = None,
    required_decisions: list[str] | None = None,
) -> AppError:
    ext: dict[str, Any] = {}
    if blocking_reasons:
        ext["blocking_reasons"] = blocking_reasons
    if required_decisions:
        ext["required_decisions"] = required_decisions
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
        extensions=ext or None,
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


def _parse_hash_64(raw: Any, field: str) -> str:
    val = _parse_non_empty_str(raw, field, max_len=64).lower()
    if not _HEX_64_RE.fullmatch(val):
        raise _val_err(
            field,
            "string_pattern_mismatch",
            "Expected 64-character lowercase hexadecimal SHA-256 hash.",
        )
    return val


def _parse_int_range(raw: Any, field: str, *, lo: int, hi: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _val_err(field, "int_type", "Value must be an integer.")
    if raw < lo:
        raise _val_err(field, "greater_than_equal", f"Value must be >= {lo}.")
    if raw > hi:
        raise _val_err(field, "less_than_equal", f"Value must be <= {hi}.")
    return int(raw)


def _parse_optional_minor(raw: Any, field: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise _val_err(field, "int_type", "Monetary minor-unit amount must be integer or string.")
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        trimmed = raw.strip()
        if not trimmed or not re.fullmatch(r"-?[0-9]+", trimmed):
            raise _val_err(field, "value_error", "Minor-unit string must be a base-10 integer.")
        val = int(trimmed)
    else:
        raise _val_err(field, "int_type", "Monetary minor-unit amount must be integer or string.")
    if val < 0:
        raise _val_err(field, "greater_than_equal", "Monetary minor-unit amount must be >= 0.")
    if val > (2**63) - 1:
        raise _val_err(field, "less_than_equal", "Monetary minor-unit amount exceeds 64-bit bound.")
    return val


def _parse_b3_expected_versions(raw: Any, field: str) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "expected_versions must be a JSON object.")
    _reject_extra_keys(raw, frozenset({"trip_version", "budget_version"}), field)
    out: dict[str, int] = {}
    for key in ("trip_version", "budget_version"):
        if key in raw and raw[key] is not None:
            out[key] = _parse_int_range(raw[key], f"{field}.{key}", lo=1, hi=1_000_000_000)
    return out


def validate_and_canonicalize_b3_command(
    *,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int | None,
    raw_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Strictly validate and canonicalize any R1.1-B3 sync command payload (`extra='forbid'`)."""
    from travel_partner.modules.exploration.domain.records import (
        boundary_to_dict,
        transit_options_to_json,
    )
    from travel_partner.modules.sync.application.r1_1_handlers import (
        _parse_boundary,
        _parse_transit_options,
    )

    if base_version is None or base_version < 1:
        raise _val_err(
            "body.base_version",
            "greater_than_equal",
            f"base_version >= 1 is required for {command_type.value}.",
        )

    if command_type == SyncCommandType.ROUTE_STRUCTURE_APPLY:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "command",
                    "rule_set_version",
                    "preview_input_hash",
                    "preview_token",
                    "decisions",
                }
            ),
            "body.payload",
        )
        canonical_cmd, _, _ = parse_and_canonicalize_candidate_structure_command(
            raw_payload.get("command"), field="body.payload.command"
        )
        canonical_dec, _ = parse_and_canonicalize_candidate_decisions(
            raw_payload.get("decisions"), field="body.payload.decisions"
        )
        rsv = _parse_non_empty_str(
            raw_payload.get("rule_set_version"), "body.payload.rule_set_version", max_len=32
        )
        preview_hash = _parse_hash_64(
            raw_payload.get("preview_input_hash"), "body.payload.preview_input_hash"
        )
        token_raw = raw_payload.get("preview_token")
        preview_token = (
            _parse_non_empty_str(token_raw, "body.payload.preview_token", max_len=1024)
            if token_raw is not None
            else None
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "command": canonical_cmd,
            "rule_set_version": rsv,
            "preview_input_hash": preview_hash,
            "preview_token": preview_token,
            "decisions": canonical_dec,
        }

    if command_type == SyncCommandType.PLAN_STRUCTURE_APPLY:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "command",
                    "rule_set_version",
                    "preview_input_hash",
                    "preview_token",
                    "decisions",
                    "expected_versions",
                }
            ),
            "body.payload",
        )
        canonical_cmd, _ = parse_and_canonicalize_plan_structure_command(
            raw_payload.get("command"), field="body.payload.command"
        )
        canonical_dec, _ = parse_and_canonicalize_plan_decisions(
            raw_payload.get("decisions"), field="body.payload.decisions"
        )
        rsv = _parse_non_empty_str(
            raw_payload.get("rule_set_version"), "body.payload.rule_set_version", max_len=32
        )
        preview_hash = _parse_hash_64(
            raw_payload.get("preview_input_hash"), "body.payload.preview_input_hash"
        )
        token_raw = raw_payload.get("preview_token")
        preview_token = (
            _parse_non_empty_str(token_raw, "body.payload.preview_token", max_len=1024)
            if token_raw is not None
            else None
        )
        exp_versions = _parse_b3_expected_versions(
            raw_payload.get("expected_versions"), "body.payload.expected_versions"
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "command": canonical_cmd,
            "rule_set_version": rsv,
            "preview_input_hash": preview_hash,
            "preview_token": preview_token,
            "decisions": canonical_dec,
            "expected_versions": exp_versions,
        }

    if command_type == SyncCommandType.PLAN_DATES_MATERIALIZE:
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_start_date",
                    "rule_set_version",
                    "preview_input_hash",
                    "preview_token",
                    "resolutions",
                    "confirm_hard_booking_needs_review",
                    "expected_versions",
                }
            ),
            "body.payload",
        )
        start_date = parse_iso_calendar_date(
            raw_payload.get("trip_start_date"), "body.payload.trip_start_date"
        )
        rsv = _parse_non_empty_str(
            raw_payload.get("rule_set_version"), "body.payload.rule_set_version", max_len=32
        )
        preview_hash = _parse_hash_64(
            raw_payload.get("preview_input_hash"), "body.payload.preview_input_hash"
        )
        token_raw = raw_payload.get("preview_token")
        preview_token = (
            _parse_non_empty_str(token_raw, "body.payload.preview_token", max_len=1024)
            if token_raw is not None
            else None
        )
        canonical_res, _ = parse_and_canonicalize_materialize_resolutions(
            raw_payload.get("resolutions"), field="body.payload.resolutions"
        )
        confirm_hb = raw_payload.get("confirm_hard_booking_needs_review", False)
        if not isinstance(confirm_hb, bool):
            raise _val_err(
                "body.payload.confirm_hard_booking_needs_review",
                "bool_type",
                "Expected boolean.",
            )
        exp_versions = _parse_b3_expected_versions(
            raw_payload.get("expected_versions"), "body.payload.expected_versions"
        )
        return {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "trip_start_date": start_date.isoformat(),
            "rule_set_version": rsv,
            "preview_input_hash": preview_hash,
            "preview_token": preview_token,
            "resolutions": canonical_res,
            "confirm_hard_booking_needs_review": confirm_hb,
            "expected_versions": exp_versions,
        }

    if command_type == SyncCommandType.PLAN_TRANSIT_SELECT_OPTION:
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
                    "departure_day",
                    "departure_minute_of_day",
                    "included_in_main_ticket",
                    "expected_versions",
                }
            ),
            "body.payload",
        )
        transit_key = _parse_non_empty_str(
            raw_payload.get("transit_key"), "body.payload.transit_key", max_len=64
        )
        out: dict[str, Any] = {
            "base_version": base_version,
            "entity_id": str(entity_id),
            "transit_key": transit_key,
            "provided": sorted(raw_payload.keys()),
        }
        if "status" in raw_payload:
            st = _parse_non_empty_str(raw_payload["status"], "body.payload.status", max_len=16)
            if st not in _VALID_TRANSIT_STATUSES:
                raise _val_err("body.payload.status", "literal_error", "Invalid transit status.")
            out["status"] = st
        if "options" in raw_payload:
            out["options"] = transit_options_to_json(
                _parse_transit_options(raw_payload["options"], "body.payload.options")
            )
        if "selected_option_id" in raw_payload:
            sel = raw_payload["selected_option_id"]
            out["selected_option_id"] = (
                _parse_non_empty_str(sel, "body.payload.selected_option_id", max_len=64)
                if sel is not None
                else None
            )
        if "estimated_minor" in raw_payload:
            em = _parse_optional_minor(
                raw_payload["estimated_minor"], "body.payload.estimated_minor"
            )
            out["estimated_minor"] = str(em) if em is not None else None
        if "estimated_duration_minutes" in raw_payload:
            dm = raw_payload["estimated_duration_minutes"]
            out["estimated_duration_minutes"] = (
                _parse_int_range(dm, "body.payload.estimated_duration_minutes", lo=0, hi=100_000)
                if dm is not None
                else None
            )
        if "overnight_kind" in raw_payload:
            ok = _parse_non_empty_str(
                raw_payload["overnight_kind"], "body.payload.overnight_kind", max_len=24
            )
            if ok not in _VALID_OVERNIGHT_KINDS:
                raise _val_err(
                    "body.payload.overnight_kind", "literal_error", "Invalid overnight_kind."
                )
            out["overnight_kind"] = ok
        if "overnight_nights" in raw_payload:
            out["overnight_nights"] = _parse_int_range(
                raw_payload["overnight_nights"], "body.payload.overnight_nights", lo=0, hi=30
            )
        if "departure_day" in raw_payload:
            dd = raw_payload["departure_day"]
            out["departure_day"] = (
                _parse_int_range(dd, "body.payload.departure_day", lo=1, hi=90)
                if dd is not None
                else None
            )
        if "departure_minute_of_day" in raw_payload:
            dmin = raw_payload["departure_minute_of_day"]
            out["departure_minute_of_day"] = (
                _parse_int_range(dmin, "body.payload.departure_minute_of_day", lo=0, hi=1439)
                if dmin is not None
                else None
            )
        if "included_in_main_ticket" in raw_payload:
            incl = raw_payload["included_in_main_ticket"]
            if not isinstance(incl, bool):
                raise _val_err(
                    "body.payload.included_in_main_ticket", "bool_type", "Expected boolean."
                )
            out["included_in_main_ticket"] = incl
        out["expected_versions"] = _parse_b3_expected_versions(
            raw_payload.get("expected_versions"), "body.payload.expected_versions"
        )
        return out

    # SyncCommandType.PLAN_BOUNDARY_TRANSIT_SET
    _reject_extra_keys(
        raw_payload,
        frozenset(
            {
                "boundary_kind",
                "boundary_point",
                "status",
                "options",
                "selected_option_id",
                "departure_day",
                "expected_versions",
            }
        ),
        "body.payload",
    )
    b_kind = _parse_non_empty_str(
        raw_payload.get("boundary_kind"), "body.payload.boundary_kind", max_len=8
    ).upper()
    if b_kind not in _VALID_BOUNDARY_KINDS:
        raise _val_err("body.payload.boundary_kind", "literal_error", "Expected START or END.")
    out_bt: dict[str, Any] = {
        "base_version": base_version,
        "entity_id": str(entity_id),
        "boundary_kind": b_kind,
        "provided": sorted(raw_payload.keys()),
    }
    if "boundary_point" in raw_payload:
        out_bt["boundary_point"] = boundary_to_dict(
            _parse_boundary(raw_payload["boundary_point"], "body.payload.boundary_point")
        )
    if "status" in raw_payload:
        st = _parse_non_empty_str(raw_payload["status"], "body.payload.status", max_len=16)
        if st not in _VALID_TRANSIT_STATUSES:
            raise _val_err("body.payload.status", "literal_error", "Invalid transit status.")
        out_bt["status"] = st
    if "options" in raw_payload:
        out_bt["options"] = transit_options_to_json(
            _parse_transit_options(raw_payload["options"], "body.payload.options")
        )
    if "selected_option_id" in raw_payload:
        sel = raw_payload["selected_option_id"]
        out_bt["selected_option_id"] = (
            _parse_non_empty_str(sel, "body.payload.selected_option_id", max_len=64)
            if sel is not None
            else None
        )
    if "departure_day" in raw_payload:
        dd = raw_payload["departure_day"]
        out_bt["departure_day"] = (
            _parse_int_range(dd, "body.payload.departure_day", lo=1, hi=90)
            if dd is not None
            else None
        )
    out_bt["expected_versions"] = _parse_b3_expected_versions(
        raw_payload.get("expected_versions"), "body.payload.expected_versions"
    )
    return out_bt


@dataclass(frozen=True, slots=True)
class _TransitPricingResolution:
    """Resolved group budget total and pricing metadata for a transit or boundary option."""

    group_total_minor: int | None
    unit_basis: UnitBasis
    unit_amount_minor: int
    vehicle_capacity: int
    included_in_main_ticket: bool


def _resolve_transit_option_pricing(
    *,
    selected_opt: TransitOption | None,
    explicit_minor: int | None,
    explicit_minor_provided: bool,
    expected_travelers: int,
    included_in_main_ticket: bool,
) -> _TransitPricingResolution:
    """Compute group transit total from pricing_basis, participant_ids, and vehicle_capacity."""
    if included_in_main_ticket:
        return _TransitPricingResolution(
            group_total_minor=0,
            unit_basis="GROUP_FLAT",
            unit_amount_minor=0,
            vehicle_capacity=4,
            included_in_main_ticket=True,
        )
    if explicit_minor_provided:
        if explicit_minor is None:
            return _TransitPricingResolution(
                group_total_minor=None,
                unit_basis="GROUP_FLAT",
                unit_amount_minor=0,
                vehicle_capacity=4,
                included_in_main_ticket=False,
            )
        return _TransitPricingResolution(
            group_total_minor=explicit_minor,
            unit_basis="GROUP_FLAT",
            unit_amount_minor=explicit_minor,
            vehicle_capacity=4,
            included_in_main_ticket=False,
        )
    if selected_opt is None or selected_opt.estimated_minor is None:
        return _TransitPricingResolution(
            group_total_minor=None,
            unit_basis="GROUP_FLAT",
            unit_amount_minor=0,
            vehicle_capacity=4,
            included_in_main_ticket=False,
        )

    unit_minor = selected_opt.estimated_minor
    distinct_participants = (
        len(set(selected_opt.participant_ids))
        if selected_opt.participant_ids
        else max(1, expected_travelers)
    )
    has_partial_participants = bool(selected_opt.participant_ids)
    if selected_opt.pricing_basis == "PER_PERSON":
        group_total = unit_minor * distinct_participants
        return _TransitPricingResolution(
            group_total_minor=group_total,
            unit_basis="GROUP_FLAT" if has_partial_participants else "PER_PERSON",
            unit_amount_minor=group_total if has_partial_participants else unit_minor,
            vehicle_capacity=4,
            included_in_main_ticket=False,
        )

    cap = (
        selected_opt.vehicle_capacity
        if selected_opt.vehicle_capacity is not None and selected_opt.vehicle_capacity >= 1
        else distinct_participants
    )
    vehicles_needed = (distinct_participants + cap - 1) // cap
    group_total = unit_minor * vehicles_needed
    return _TransitPricingResolution(
        group_total_minor=group_total,
        unit_basis="GROUP_FLAT" if has_partial_participants else "PER_VEHICLE_OR_TRIP",
        unit_amount_minor=group_total if has_partial_participants else unit_minor,
        vehicle_capacity=cap,
        included_in_main_ticket=False,
    )


def _sign_candidate_preview(
    signer: PreviewTokenSigner,
    *,
    account_id: str,
    trip_id: UUID,
    route_id: UUID,
    preview: CandidateRouteImpactPreview,
) -> dict[str, Any]:
    token = signer.sign(
        PreviewTokenClaims(
            kind="candidate_route",
            account_id=account_id,
            trip_id=str(trip_id),
            entity_id=str(route_id),
            base_revision=preview.base_route_revision,
            rule_set_version=preview.rule_set_version,
            preview_input_hash=preview.preview_input_hash,
            expires_at_utc=preview.expires_at_utc,
            domain_token=preview.preview_token,
        )
    )
    return serialize_candidate_preview(preview, signed_preview_token=token)


def _sign_plan_preview(
    signer: PreviewTokenSigner,
    *,
    account_id: str,
    trip_id: UUID,
    plan_id: UUID,
    preview: StructureImpactPreview,
) -> dict[str, Any]:
    token = signer.sign(
        PreviewTokenClaims(
            kind="trip_plan",
            account_id=account_id,
            trip_id=str(trip_id),
            entity_id=str(plan_id),
            base_revision=preview.base_plan_revision,
            rule_set_version=preview.rule_set_version,
            preview_input_hash=preview.preview_input_hash,
            expires_at_utc=preview.expires_at_utc,
            domain_token=preview.preview_token,
        )
    )
    return serialize_plan_preview(preview, plan_id=plan_id, signed_preview_token=token)


def _sign_materialization_preview(
    signer: PreviewTokenSigner,
    *,
    account_id: str,
    trip_id: UUID,
    plan_id: UUID,
    base_plan_revision: int,
    preview: MaterializationPreview,
    preview_input_hash: str,
    now: datetime,
    placement_conflict_ids: tuple[str, ...] = (),
) -> dict[str, Any]:
    expires_at = now + timedelta(seconds=DEFAULT_PREVIEW_TTL_SECONDS)
    token = signer.sign(
        PreviewTokenClaims(
            kind="materialize_dates",
            account_id=account_id,
            trip_id=str(trip_id),
            entity_id=str(plan_id),
            base_revision=base_plan_revision,
            rule_set_version=preview.rule_set_version,
            preview_input_hash=preview_input_hash,
            expires_at_utc=expires_at,
            domain_token=preview.preview_hash,
        )
    )
    return serialize_materialization_preview(
        preview,
        plan_id=plan_id,
        base_plan_revision=base_plan_revision,
        preview_input_hash=preview_input_hash,
        signed_preview_token=token,
        expires_at_utc=expires_at,
        placement_conflict_ids=placement_conflict_ids,
    )


def _check_online_preview_token(
    signer: PreviewTokenSigner,
    *,
    raw_token: str | None,
    expected_kind: Literal["candidate_route", "trip_plan", "materialize_dates"],
    account_id: str,
    trip_id: UUID,
    entity_id: UUID,
    current_revision: int,
    current_rule_set_version: str,
    payload_preview_hash: str,
    now: datetime,
) -> str | None:
    """Validate optional online signed token; return REPREVIEW reason code if invalid/stale."""
    if raw_token is None:
        return None
    claims = signer.verify(raw_token)
    if claims is None:
        return "REPREVIEW_REQUIRED_INVALID_TOKEN"
    if (
        claims.kind != expected_kind
        or claims.account_id != account_id
        or claims.trip_id != str(trip_id)
        or claims.entity_id != str(entity_id)
    ):
        return "REPREVIEW_REQUIRED_INVALID_TOKEN"
    if claims.rule_set_version != current_rule_set_version:
        return "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
    if now > claims.expires_at_utc:
        return "REPREVIEW_REQUIRED_TOKEN_EXPIRED"
    if claims.base_revision != current_revision:
        return "REPREVIEW_REQUIRED_STALE_REVISION"
    if claims.preview_input_hash != payload_preview_hash:
        return "REPREVIEW_REQUIRED_IMPACT_DRIFT"
    return None


def _stored_route_from_domain_structure(
    *,
    original: StoredCandidateRoute,
    updated_domain: CandidateRoute,
    command: Any,
    extra_stop_meta: dict[str, Any],
    trip: Trip,
    identity_fx: StoredFxRateSnapshot | None,
    now: datetime,
) -> StoredCandidateRoute:
    """Project updated domain CandidateRoute back to StoredCandidateRoute preserving metadata."""
    old_stops_by_key = {s.stop_key: s for s in original.main_stops}
    old_transits_by_key = {t.transit_key: t for t in original.transits}
    old_dts_by_key = {d.day_trip_key: d for d in original.day_trips}

    new_stops: list[StoredCandidateStop] = []
    for idx, dom_s in enumerate(updated_domain.main_stops):
        prev = old_stops_by_key.get(dom_s.stop_id)
        if prev is not None:
            # Preserve raw aggregate estimated_minor when stop was not merged with another stop.
            same_stay = prev.nights == dom_s.nights and prev.overlap_lodging_minor == (
                dom_s.overlap_lodging_minor
            )
            est_val = prev.estimated_minor if same_stay else dom_s.estimated_minor
            notes_val = dom_s.purpose_note if dom_s.purpose_note else prev.notes
            spend_val = prev.spend_tier
        else:
            est_val = dom_s.estimated_minor
            notes_val = (
                str(extra_stop_meta.get("notes", ""))
                if extra_stop_meta.get("stop_key") == dom_s.stop_id
                else dom_s.purpose_note
            )
            spend_val = (
                cast(str | None, extra_stop_meta.get("spend_tier"))
                if extra_stop_meta.get("stop_key") == dom_s.stop_id
                else None
            )
        new_stops.append(
            StoredCandidateStop(
                id=uuid4(),
                route_id=original.id,
                stop_key=dom_s.stop_id,
                position=idx,
                city_code=dom_s.city_code,
                country_code=dom_s.country_code,
                timezone=dom_s.timezone,
                nights=dom_s.nights,
                estimated_minor=est_val,
                overlap_lodging_minor=dom_s.overlap_lodging_minor,
                spend_tier=spend_val,
                notes=notes_val,
            )
        )

    new_transits: list[StoredCandidateTransit] = []
    for idx, dom_t in enumerate(updated_domain.transits):
        prev_t = old_transits_by_key.get(dom_t.transit_id)
        new_transits.append(
            StoredCandidateTransit(
                id=uuid4(),
                route_id=original.id,
                transit_key=dom_t.transit_id,
                position=idx,
                from_stop_key=dom_t.from_stop_id,
                to_stop_key=dom_t.to_stop_id,
                status=dom_t.status,
                options=dom_t.options,
                selected_option_id=dom_t.selected_option_id,
                estimated_minor=(
                    prev_t.estimated_minor if prev_t is not None else dom_t.estimated_minor
                ),
                estimated_duration_minutes=dom_t.estimated_duration_minutes,
                overnight_kind=dom_t.overnight_kind,
                overnight_nights=dom_t.overnight_nights,
                included_in_main_ticket=(
                    prev_t.included_in_main_ticket
                    if prev_t is not None
                    else dom_t.included_in_main_ticket
                ),
            )
        )

    new_dts: list[StoredCandidateDayTrip] = []
    for dom_d in updated_domain.day_trips:
        prev_d = old_dts_by_key.get(dom_d.day_trip_id)
        new_dts.append(
            StoredCandidateDayTrip(
                id=uuid4(),
                route_id=original.id,
                day_trip_key=dom_d.day_trip_id,
                base_stop_key=dom_d.base_stop_id,
                city_code=dom_d.city_code,
                country_code=dom_d.country_code,
                estimated_minor=(
                    prev_d.estimated_minor if prev_d is not None else dom_d.estimated_minor
                ),
                notes=dom_d.notes,
            )
        )

    surviving_stops = {s.stop_key for s in new_stops}
    surviving_transits = {t.transit_key for t in new_transits}
    surviving_dts = {d.day_trip_key for d in new_dts}
    merged_stop_redirect: dict[str, str] = {}
    if isinstance(command, CandidateMergeAdjacentStopsCommand):
        merged_stop_redirect[command.second_stop_id] = command.first_stop_id
    else:
        # Detect any implicit adjacent merge (keeper in same city) for removed stops not explicitly
        # removed by CandidateRemoveStopCommand.
        surviving_by_city: dict[str, str] = {}
        for s in new_stops:
            surviving_by_city.setdefault(normalize_city(s.city_code), s.stop_key)
        for old_s in original.main_stops:
            if old_s.stop_key not in surviving_stops:
                keeper = surviving_by_city.get(normalize_city(old_s.city_code))
                if keeper is not None and old_s.stop_key != getattr(command, "stop_id", None):
                    merged_stop_redirect[old_s.stop_key] = keeper

    orig_covered_stops = {
        line.source_ref_id
        for line in original.cost_lines
        if line.level == "DESTINATION_MAIN_STOP" and line.category != "OVERLAP_LODGING"
    }
    keeper_already_covered = set(orig_covered_stops)
    kept_lines: list[StoredRouteCostLine] = []
    used_line_keys: set[str] = {line.line_key for line in original.cost_lines}
    synthesized_keepers: set[str] = set()
    for line in original.cost_lines:
        if line.level in {"TRIP_LEVEL", "COUNTRY_VISA"}:
            kept_lines.append(replace(line, id=uuid4()))
        elif line.level == "DESTINATION_MAIN_STOP":
            if line.source_ref_id in surviving_stops:
                kept_lines.append(replace(line, id=uuid4()))
            elif line.source_ref_id in merged_stop_redirect:
                keeper_ref = merged_stop_redirect[line.source_ref_id]
                if keeper_ref in surviving_stops:
                    if (
                        line.category != "OVERLAP_LODGING"
                        and keeper_ref not in keeper_already_covered
                        and keeper_ref not in synthesized_keepers
                    ):
                        prev_keeper = old_stops_by_key.get(keeper_ref)
                        if (
                            prev_keeper is not None
                            and prev_keeper.estimated_minor is not None
                            and prev_keeper.estimated_minor > 0
                            and identity_fx is not None
                        ):
                            synth_key = f"__merged_stop_{keeper_ref}"
                            suffix = 1
                            while synth_key in used_line_keys:
                                suffix += 1
                                synth_key = f"__merged_stop_{keeper_ref}_{suffix}"
                            used_line_keys.add(synth_key)
                            kept_lines.append(
                                StoredRouteCostLine(
                                    id=uuid4(),
                                    route_id=original.id,
                                    line_key=synth_key,
                                    level="DESTINATION_MAIN_STOP",
                                    source_ref_id=keeper_ref,
                                    category="LODGING",
                                    unit_basis="GROUP_FLAT",
                                    unit_amount_minor=prev_keeper.estimated_minor,
                                    unit_currency=trip.base_currency,
                                    currency_registry_version=trip.currency_registry_version,
                                    fx_snapshot_id=identity_fx.id,
                                    fx_snapshot=identity_fx,
                                    days_applied=1,
                                    nights_applied=0,
                                    room_capacity=2,
                                    vehicle_capacity=4,
                                    trips_count=1,
                                    included_in_main_ticket=False,
                                    country_code=None,
                                    is_reentry_surcharge=False,
                                    notes=prev_keeper.notes,
                                )
                            )
                        synthesized_keepers.add(keeper_ref)
                        keeper_already_covered.add(keeper_ref)
                    kept_lines.append(replace(line, id=uuid4(), source_ref_id=keeper_ref))
        elif line.level == "INTERNAL_TRANSIT":
            if line.source_ref_id in surviving_transits:
                kept_lines.append(replace(line, id=uuid4()))
        elif line.level == "DESTINATION_DAY_TRIP" and line.source_ref_id in surviving_dts:
            kept_lines.append(replace(line, id=uuid4()))

    # Symmetric merge guard: if keeper has explicit cost_lines while a merged-away stop only had
    # an aggregate estimated_minor, preserve the merged-away stop's aggregate as a line so it is
    # not masked by keeper's explicit coverage.
    for merged_src_key, keeper_ref in sorted(merged_stop_redirect.items()):
        if (
            keeper_ref in surviving_stops
            and keeper_ref in keeper_already_covered
            and merged_src_key not in orig_covered_stops
            and identity_fx is not None
        ):
            prev_src = old_stops_by_key.get(merged_src_key)
            if (
                prev_src is not None
                and prev_src.estimated_minor is not None
                and prev_src.estimated_minor > 0
            ):
                synth_key = f"__merged_stop_{merged_src_key}"
                suffix = 1
                while synth_key in used_line_keys:
                    suffix += 1
                    synth_key = f"__merged_stop_{merged_src_key}_{suffix}"
                used_line_keys.add(synth_key)
                kept_lines.append(
                    StoredRouteCostLine(
                        id=uuid4(),
                        route_id=original.id,
                        line_key=synth_key,
                        level="DESTINATION_MAIN_STOP",
                        source_ref_id=keeper_ref,
                        category="LODGING",
                        unit_basis="GROUP_FLAT",
                        unit_amount_minor=prev_src.estimated_minor,
                        unit_currency=trip.base_currency,
                        currency_registry_version=trip.currency_registry_version,
                        fx_snapshot_id=identity_fx.id,
                        fx_snapshot=identity_fx,
                        days_applied=1,
                        nights_applied=0,
                        room_capacity=2,
                        vehicle_capacity=4,
                        trips_count=1,
                        included_in_main_ticket=False,
                        country_code=None,
                        is_reentry_surcharge=False,
                        notes=prev_src.notes,
                    )
                )

    return replace(
        original,
        day_budget_contexts=updated_domain.day_budget_contexts,
        displaced_transits=updated_domain.displaced_transits_needs_review,
        version=updated_domain.route_revision,
        updated_at=now,
        main_stops=tuple(new_stops),
        transits=tuple(new_transits),
        day_trips=tuple(new_dts),
        cost_lines=tuple(kept_lines),
    )


def _stored_plan_from_domain_structure(
    *,
    existing_plan: StoredTripPlan,
    updated_domain: TripPlan,
    rule_set_version: str,
    now: datetime,
) -> StoredTripPlan:
    """Project updated domain TripPlan back to StoredTripPlan preserving boundary options/review."""
    old_bt_by_sig = {
        (bt.boundary_kind, bt.from_location_code, bt.to_location_code, bt.leg_key): bt
        for bt in existing_plan.boundary_transits
    }
    old_nr_by_key = {nr.entry_key: nr for nr in existing_plan.needs_review}

    stored_boundaries: list[StoredTripBoundaryTransit] = []
    for bt in updated_domain.boundary_transits:
        prev_bt = old_bt_by_sig.get(
            (bt.boundary_kind, bt.from_location_code, bt.to_location_code, bt.leg_id)
        )
        stored_boundaries.append(
            StoredTripBoundaryTransit(
                id=uuid4(),
                plan_id=existing_plan.id,
                boundary_key=bt.boundary_transit_id,
                boundary_kind=bt.boundary_kind,
                from_location_code=bt.from_location_code,
                to_location_code=bt.to_location_code,
                leg_key=bt.leg_id,
                status=bt.status,
                options=prev_bt.options if prev_bt is not None else (),
                selected_option_id=prev_bt.selected_option_id if prev_bt is not None else None,
                departure_day=bt.departure_day,
            )
        )

    stored_nr: list[StoredNeedsReviewEntry] = []
    seen_nr: set[str] = set()
    for nr in updated_domain.needs_review:
        if nr.entry_id in seen_nr:
            continue
        seen_nr.add(nr.entry_id)
        prev_nr = old_nr_by_key.get(nr.entry_id)
        stored_nr.append(
            StoredNeedsReviewEntry(
                id=prev_nr.id if prev_nr is not None else uuid4(),
                plan_id=existing_plan.id,
                entry_key=nr.entry_id,
                source_kind=nr.source_kind,
                source_id=nr.source_id,
                reason=nr.reason,
                original_target_id=nr.original_target_id,
                resolution_status=prev_nr.resolution_status if prev_nr is not None else "OPEN",
                resolved_at=prev_nr.resolved_at if prev_nr is not None else None,
            )
        )

    built = StoredTripPlan(
        id=existing_plan.id,
        trip_id=existing_plan.trip_id,
        scope_id=existing_plan.scope_id,
        owner_account_id=existing_plan.owner_account_id,
        plan_revision=updated_domain.plan_revision,
        plan_revision_id=updated_domain.plan_revision_id,
        rule_set_version=rule_set_version,
        total_days=updated_domain.total_days,
        expected_travelers=updated_domain.expected_travelers,
        start_boundary=updated_domain.start_boundary,
        end_boundary=updated_domain.end_boundary,
        day_budget_contexts=updated_domain.day_budget_contexts,
        wishlist_place_ids=updated_domain.wishlist_place_ids,
        bookings=updated_domain.bookings,
        schedule_items=updated_domain.schedule_items,
        source_candidate_route_id=existing_plan.source_candidate_route_id,
        created_at=existing_plan.created_at,
        updated_at=now,
        legs=tuple(
            StoredTripLeg(
                id=uuid4(),
                plan_id=existing_plan.id,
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
            for idx, leg in enumerate(updated_domain.legs)
        ),
        inter_leg_transits=tuple(
            StoredInterLegTransit(
                id=uuid4(),
                plan_id=existing_plan.id,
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
            for idx, tr in enumerate(updated_domain.inter_leg_transits)
        ),
        boundary_transits=tuple(stored_boundaries),
        day_trips=tuple(
            StoredDayTripDestination(
                id=uuid4(),
                plan_id=existing_plan.id,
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
            for dt in updated_domain.day_trips
        ),
        needs_review=tuple(stored_nr),
        materialized_events=existing_plan.materialized_events,
    )
    return replace(built, materialized_events=prune_stale_materialized_events(built))


async def _reconcile_budget_after_plan_structure_change(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    saved_plan: StoredTripPlan,
    existing_budget: StoredTripBudgetState,
    updated_domain_plan: TripPlan,
    adjacent_merge_pairs: tuple[tuple[str, str], ...],
    confirm_adjacent_city_merge: bool,
    reason: str,
    now: datetime,
) -> StoredTripBudgetState:
    """Create a new forecast revision after a TripPlan structural edit (preserving baseline).

    Preserves each surviving or merged leg's original cost contribution exactly once (never
    double-counting synthetic and explicit lines during adjacent same-city merges).
    """
    from travel_partner.modules.sync.application.r1_1_handlers import _ensure_identity_fx_snapshot

    surviving_legs = {leg.leg_id for leg in updated_domain_plan.legs}
    surviving_transits = {tr.transit_id for tr in updated_domain_plan.inter_leg_transits}
    surviving_dts = {dt.day_trip_id for dt in updated_domain_plan.day_trips}
    active_selected_boundaries = {
        f"__agg_boundary_{bt.boundary_kind.lower()}"
        for bt in saved_plan.boundary_transits
        if bt.selected_option_id is not None
    }

    merged_leg_redirect: dict[str, str] = {}
    if confirm_adjacent_city_merge:
        for first_id, second_id in adjacent_merge_pairs:
            root = merged_leg_redirect.get(first_id, first_id)
            merged_leg_redirect[second_id] = root

    kept: list[StoredBudgetEstimateItem] = []
    covered_legs: set[str] = set()
    covered_transits: set[str] = set()
    covered_dts: set[str] = set()
    used_keys: set[str] = set()

    for item in existing_budget.estimates:
        if not item.is_active:
            continue
        if item.level in {"TRIP_LEVEL", "COUNTRY_VISA"}:
            if (
                item.estimate_key in {"__agg_boundary_start", "__agg_boundary_end"}
                and item.estimate_key not in active_selected_boundaries
            ):
                continue
            kept.append(replace(item, id=uuid4(), updated_at=now))
            used_keys.add(item.estimate_key)
        elif item.level == "DESTINATION_MAIN_STOP" and item.source_ref_id in surviving_legs:
            kept.append(replace(item, id=uuid4(), updated_at=now))
            used_keys.add(item.estimate_key)
            if item.category != "OVERLAP_LODGING":
                covered_legs.add(item.source_ref_id)
        elif (
            item.level == "DESTINATION_MAIN_STOP"
            and item.source_ref_id in merged_leg_redirect
            and merged_leg_redirect[item.source_ref_id] in surviving_legs
        ):
            keeper_leg_id = merged_leg_redirect[item.source_ref_id]
            kept.append(replace(item, id=uuid4(), source_ref_id=keeper_leg_id, updated_at=now))
            used_keys.add(item.estimate_key)
            if item.category != "OVERLAP_LODGING":
                covered_legs.add(keeper_leg_id)
        elif item.level == "INTERNAL_TRANSIT" and item.source_ref_id in surviving_transits:
            kept.append(replace(item, id=uuid4(), updated_at=now))
            used_keys.add(item.estimate_key)
            covered_transits.add(item.source_ref_id)
        elif item.level == "DESTINATION_DAY_TRIP" and item.source_ref_id in surviving_dts:
            kept.append(replace(item, id=uuid4(), updated_at=now))
            used_keys.add(item.estimate_key)
            covered_dts.add(item.source_ref_id)

    def _alloc_key(base: str) -> str:
        cand = base
        suffix = 1
        while cand in used_keys:
            suffix += 1
            cand = f"{base}-{suffix}"
        used_keys.add(cand)
        return cand

    new_leg_estimates = [
        leg
        for leg in updated_domain_plan.legs
        if leg.estimated_minor is not None and leg.leg_id not in covered_legs
    ]
    new_transit_estimates = [
        tr
        for tr in updated_domain_plan.inter_leg_transits
        if (tr.estimated_minor is not None or tr.included_in_main_ticket)
        and tr.transit_id not in covered_transits
    ]
    new_dt_estimates = [
        dt
        for dt in updated_domain_plan.day_trips
        if dt.estimated_minor is not None and dt.day_trip_id not in covered_dts
    ]
    if new_leg_estimates or new_transit_estimates or new_dt_estimates:
        identity_fx = await _ensure_identity_fx_snapshot(domain_uow, trip=trip, now=now)
        for leg in new_leg_estimates:
            if leg.estimated_minor is None:
                continue
            kept.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=existing_budget.id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=_alloc_key(f"__agg_stop_{leg.leg_id}"),
                    level="DESTINATION_MAIN_STOP",
                    source_ref_id=leg.leg_id,
                    category="LODGING",
                    unit_basis="GROUP_FLAT",
                    unit_amount_minor=leg.estimated_minor,
                    days_applied=1,
                    nights_applied=0,
                    room_capacity=2,
                    vehicle_capacity=4,
                    trips_count=1,
                    source_amount_minor=leg.estimated_minor,
                    source_currency=trip.base_currency,
                    converted_trip_minor=leg.estimated_minor,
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
        for tr in new_transit_estimates:
            amt = 0 if tr.included_in_main_ticket else (tr.estimated_minor or 0)
            kept.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=existing_budget.id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=_alloc_key(f"__agg_transit_{tr.transit_id}"),
                    level="INTERNAL_TRANSIT",
                    source_ref_id=tr.transit_id,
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
        for dt in new_dt_estimates:
            if dt.estimated_minor is None:
                continue
            kept.append(
                StoredBudgetEstimateItem(
                    id=uuid4(),
                    budget_state_id=existing_budget.id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    estimate_key=_alloc_key(f"__agg_daytrip_{dt.day_trip_id}"),
                    level="DESTINATION_DAY_TRIP",
                    source_ref_id=dt.day_trip_id,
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

    forecast_total = sum(
        it.converted_trip_minor for it in kept if it.is_active and not it.included_in_main_ticket
    )
    next_rev = existing_budget.forecast_revision + 1
    await domain_uow.finance.replace_budget_estimates(
        budget_state_id=existing_budget.id,
        items=kept,
        retired_at=now,
    )
    await domain_uow.finance.append_forecast_revision(
        StoredForecastRevisionSnapshot(
            id=uuid4(),
            budget_state_id=existing_budget.id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=trip.owner_account_id,
            revision=next_rev,
            recorded_at_utc=now,
            reason=reason,
            forecast_total_minor=forecast_total,
            unbooked_estimates_minor=forecast_total,
            confirmed_bookings_minor=0,
            created_at=now,
        )
    )
    return await domain_uow.finance.update_budget_state(
        replace(
            existing_budget,
            forecast_revision=next_rev,
            version=existing_budget.version + 1,
            updated_at=now,
        )
    )


async def emit_plan_diff_sync_changes(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    diff: PlanSnapshotDiff,
    operation_id: str,
    now: datetime,
    sync_protocol_version: int,
    affected: list[AffectedEntityAck],
) -> None:
    """Emit booking & schedule_item sync_changes from a v2 TripPlan diff under the same xid."""
    for bk in diff.changed_bookings:
        is_deleted = bk.deleted_at is not None
        change_type = SyncChangeType.TOMBSTONE.value if is_deleted else SyncChangeType.UPSERT.value
        dto = bk.to_tombstone_dto() if is_deleted else bk.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="booking",
            entity_id=bk.id,
            change_type=change_type,
            entity_version=bk.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        if sync_protocol_version >= 3:
            affected.append(
                AffectedEntityAck(
                    entity_type="booking",
                    entity_id=bk.id,
                    scope_id=trip.scope_id,
                    committed_version=bk.version,
                    change_seq=ch.change_seq,
                    deleted_at=bk.deleted_at,
                    snapshot=dto,
                )
            )
    retired_by_plan: dict[UUID, dict[UUID, set[str | None]]] = {}
    for it in diff.changed_schedule_items:
        is_deleted = it.deleted_at is not None
        change_type = SyncChangeType.TOMBSTONE.value if is_deleted else SyncChangeType.UPSERT.value
        dto = it.to_tombstone_dto() if is_deleted else it.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="schedule_item",
            entity_id=it.id,
            change_type=change_type,
            entity_version=it.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        if sync_protocol_version >= 3:
            affected.append(
                AffectedEntityAck(
                    entity_type="schedule_item",
                    entity_id=it.id,
                    scope_id=trip.scope_id,
                    committed_version=it.version,
                    change_seq=ch.change_seq,
                    deleted_at=it.deleted_at,
                    snapshot=dto,
                )
            )
        if (is_deleted or it.plan_status == "UNSCHEDULED") and it.place_id is not None:
            retired_by_plan.setdefault(it.plan_id, {}).setdefault(it.place_id, set()).add(
                it.leg_key
            )

    for plan_id, place_legs in retired_by_plan.items():
        active_items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan_id)
        surviving_scopes: set[tuple[UUID, str]] = {
            (active.place_id, active.leg_key)
            for active in active_items
            if (
                active.deleted_at is None
                and active.place_id is not None
                and active.leg_key is not None
                and active.plan_status in ("SCHEDULED", "NEEDS_REVIEW")
                and active.execution_status != "SKIPPED"
            )
        }
        for place_id in sorted(place_legs.keys(), key=str):
            wl = await domain_uow.places.get_active_wishlist_item_for_trip_place(
                trip_id=trip.id,
                place_id=place_id,
            )
            if wl is None:
                continue
            assignments = wl.leg_assignments_dict()
            needs_update = False
            retired_legs = place_legs[place_id]
            if None in retired_legs:
                candidate_legs = [
                    key_leg
                    for key_leg, val_status in assignments.items()
                    if val_status == "SCHEDULED"
                ]
            else:
                candidate_legs = [
                    lk
                    for lk in sorted(k for k in retired_legs if k is not None)
                    if assignments.get(lk) == "SCHEDULED"
                ]
            for key_leg in candidate_legs:
                if (place_id, key_leg) not in surviving_scopes:
                    assignments[key_leg] = "UNSCHEDULED"
                    needs_update = True
            if needs_update:
                next_priority: WishlistPriority = "BACKUP"
                updated_wl = replace(
                    wl,
                    priority=next_priority,
                    leg_assignments=tuple(sorted(assignments.items())),
                    version=wl.version + 1,
                    updated_at=now,
                )
                saved_wl = await domain_uow.places.update_wishlist_item(updated_wl)
                wl_dto = saved_wl.to_sync_dto()
                wl_ch = await domain_uow.sync.append_sync_change(
                    scope_id=trip.scope_id,
                    entity_type="wishlist_item",
                    entity_id=saved_wl.id,
                    change_type=SyncChangeType.UPSERT.value,
                    entity_version=saved_wl.version,
                    origin_operation_id=operation_id,
                    payload_json=wl_dto,
                    occurred_at=now,
                )
                if sync_protocol_version >= 3:
                    affected.append(
                        AffectedEntityAck(
                            entity_type="wishlist_item",
                            entity_id=saved_wl.id,
                            scope_id=trip.scope_id,
                            committed_version=saved_wl.version,
                            change_seq=wl_ch.change_seq,
                            deleted_at=None,
                            snapshot=wl_dto,
                        )
                    )


async def execute_r1_1_b3_sync_command(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    trip: Trip,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int,
    operation_id: str,
    device_id: str,
    canonical_payload: Mapping[str, Any],
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: Any,
    preview_signer: PreviewTokenSigner,
    route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
    time_rule_set_version: str = TIME_RULE_SET_VERSION,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    sync_protocol_version: int = 2,
) -> SyncIdempotentOutput:
    """Execute one R1.1-B3 command inside the trip-locked atomic SyncUnitOfWork."""
    from travel_partner.modules.exploration.domain.records import (
        boundary_from_dict,
        transit_options_from_json,
    )
    from travel_partner.modules.sync.application.r1_1_handlers import (
        _build_idempotent_output,
        _build_server_bundle,
        _ensure_identity_fx_snapshot,
    )

    caller_account_id = str(trip.owner_account_id)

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

    # ------------------------------------------------------------------
    # 1. route.structure.apply (Exploring CandidateRoute two-phase apply)
    # ------------------------------------------------------------------
    if command_type == SyncCommandType.ROUTE_STRUCTURE_APPLY:
        if trip.status != TripStatus.EXPLORING:
            raise _val_err(
                "body.entity_id",
                "value_error",
                "Candidate routes can only be structurally edited while in EXPLORING state.",
                blocking_reasons=["TRIP_NOT_IN_EXPLORING_STATE"],
            )
        route = await domain_uow.exploration.get_route_by_id(route_id=entity_id)
        if route is None or route.trip_id != trip.id:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Candidate route was not found.")
        if route.deleted_at is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Candidate route has been deleted.",
                extensions={
                    "conflict_entity_type": "candidate_route",
                    "conflict_entity_id": str(route.id),
                    "server_version": route.version,
                    "server_snapshot": route.to_tombstone_dto(),
                },
            )

        _, domain_cmd, extra_stop_meta = parse_and_canonicalize_candidate_structure_command(
            canonical_payload["command"], field="body.payload.command"
        )
        _, decisions = parse_and_canonicalize_candidate_decisions(
            canonical_payload["decisions"], field="body.payload.decisions"
        )
        req_rsv = str(canonical_payload["rule_set_version"])
        req_hash = str(canonical_payload["preview_input_hash"])
        req_token = cast(str | None, canonical_payload["preview_token"])

        domain_route = route.to_domain(trip_currency=trip.base_currency)
        try:
            fresh_preview = preview_candidate_route_structure_change(
                domain_route,
                domain_cmd,
                now_utc=now,
                rule_set_version=route_rule_set_version,
                token_ttl_seconds=DEFAULT_PREVIEW_TTL_SECONDS,
            )
        except RouteInvariantError as exc:
            raise _val_err(
                "body.payload.command",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc

        repreview_reason = _check_online_preview_token(
            preview_signer,
            raw_token=req_token,
            expected_kind="candidate_route",
            account_id=caller_account_id,
            trip_id=trip.id,
            entity_id=route.id,
            current_revision=route.version,
            current_rule_set_version=route_rule_set_version,
            payload_preview_hash=req_hash,
            now=now,
        )
        if repreview_reason is None:
            if req_rsv != route_rule_set_version:
                repreview_reason = "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
            elif base_version != route.version:
                repreview_reason = "REPREVIEW_REQUIRED_STALE_REVISION"
            elif fresh_preview.preview_input_hash != req_hash:
                repreview_reason = "REPREVIEW_REQUIRED_IMPACT_DRIFT"

        if repreview_reason is not None:
            fresh_serialized = _sign_candidate_preview(
                preview_signer,
                account_id=caller_account_id,
                trip_id=trip.id,
                route_id=route.id,
                preview=fresh_preview,
            )
            raise AppError(
                code=ErrorCode.REPREVIEW_REQUIRED,
                detail="Candidate route structure preview must be refreshed before applying.",
                extensions={
                    "rule_set_version": route_rule_set_version,
                    "current_route_revision": route.version,
                    "conflict_entity_type": "candidate_route",
                    "conflict_entity_id": str(route.id),
                    "blocking_reasons": [repreview_reason],
                    "server_bundle": _build_server_bundle(trip=trip, route=route),
                    "impact_preview": fresh_serialized,
                },
            )

        try:
            updated_domain = apply_candidate_route_structure_change(
                domain_route,
                domain_cmd,
                fresh_preview,
                decisions=decisions,
                now_utc=now,
                current_rule_set_version=route_rule_set_version,
            )
        except RepreviewRequiredError as exc:
            fresh_serialized = _sign_candidate_preview(
                preview_signer,
                account_id=caller_account_id,
                trip_id=trip.id,
                route_id=route.id,
                preview=fresh_preview,
            )
            raise AppError(
                code=ErrorCode.REPREVIEW_REQUIRED,
                detail=exc.message,
                extensions={
                    "rule_set_version": route_rule_set_version,
                    "current_route_revision": route.version,
                    "conflict_entity_type": "candidate_route",
                    "conflict_entity_id": str(route.id),
                    "blocking_reasons": [exc.code],
                    "server_bundle": _build_server_bundle(trip=trip, route=route),
                    "impact_preview": fresh_serialized,
                },
            ) from exc
        except DecisionRequiredError as exc:
            req_dec = sorted(
                set(fresh_preview.broken_transits_with_data_ids)
                | set(fresh_preview.orphaned_day_trip_ids)
                | {f"{a}+{b}" for a, b in fresh_preview.adjacent_merge_pairs}
            )
            raise _val_err(
                "body.payload.decisions",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
                required_decisions=req_dec or None,
            ) from exc
        except RouteInvariantError as exc:
            raise _val_err(
                "body.payload",
                "value_error",
                exc.message,
                blocking_reasons=list(fresh_preview.blocking_reasons) or [exc.code],
            ) from exc

        identity_fx = (
            await _ensure_identity_fx_snapshot(domain_uow, trip=trip, now=now)
            if route.cost_lines
            else None
        )
        stored_updated = _stored_route_from_domain_structure(
            original=route,
            updated_domain=updated_domain,
            command=domain_cmd,
            extra_stop_meta=extra_stop_meta,
            trip=trip,
            identity_fx=identity_fx,
            now=now,
        )
        saved_route = await domain_uow.exploration.replace_route_snapshot(
            stored_updated, retired_at=now
        )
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
        await domain_uow.record_audit(
            principal=auth_principal,
            action="route.structure.apply",
            target_type="candidate_route",
            target_id=str(saved_route.id),
            before_version=route.version,
            after_version=saved_route.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "device_id": device_id,
                "command_kind": fresh_preview.command_type,
                "rule_set_version": route_rule_set_version,
            },
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="candidate_route",
            primary_entity_id=saved_route.id,
            trip=trip,
            primary_version=saved_route.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="candidate_route",
                    entity_id=saved_route.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_route.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=route_dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    # ------------------------------------------------------------------
    # Shared TripPlan precondition for plan.* commands
    # ------------------------------------------------------------------
    if trip.status not in {TripStatus.PLANNING, TripStatus.ACTIVE}:
        raise _val_err(
            "body.entity_id",
            "value_error",
            "TripPlan commands require the trip to be in PLANNING or ACTIVE state.",
            blocking_reasons=["TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE"],
        )
    existing_plan = await domain_uow.itinerary.get_plan_by_id_for_update(plan_id=entity_id)
    if existing_plan is None or existing_plan.trip_id != trip.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Trip plan was not found.")
    existing_budget = await domain_uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)
    trip_state = cast(TripState, cast(Literal["PLANNING", "ACTIVE"], trip.status.value))

    # ------------------------------------------------------------------
    # 2. plan.structure.apply (Planning/Active TripPlan two-phase apply)
    # ------------------------------------------------------------------
    if command_type == SyncCommandType.PLAN_STRUCTURE_APPLY:
        exp_versions: dict[str, int] = canonical_payload["expected_versions"]
        bundle = _build_server_bundle(trip=trip, plan=existing_plan, budget=existing_budget)
        if "trip_version" in exp_versions and trip.version != exp_versions["trip_version"]:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip version conflict during plan structure apply.",
                extensions={
                    "conflict_entity_type": "trip",
                    "conflict_entity_id": str(trip.id),
                    "server_version": trip.version,
                    "server_snapshot": trip.to_sync_dto(),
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
                detail="Trip budget version conflict during plan structure apply.",
                extensions={
                    "conflict_entity_type": "trip_budget",
                    "conflict_entity_id": str(existing_budget.id),
                    "server_version": existing_budget.version,
                    "server_snapshot": existing_budget.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )

        _, plan_cmd = parse_and_canonicalize_plan_structure_command(
            canonical_payload["command"], field="body.payload.command"
        )
        _, plan_decisions = parse_and_canonicalize_plan_decisions(
            canonical_payload["decisions"], field="body.payload.decisions"
        )
        req_rsv = str(canonical_payload["rule_set_version"])
        req_hash = str(canonical_payload["preview_input_hash"])
        req_token = cast(str | None, canonical_payload["preview_token"])

        domain_plan = existing_plan.to_domain(
            trip_state=trip_state,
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
        try:
            fresh_plan_preview = preview_structure_change(
                domain_plan,
                plan_cmd,
                now_utc=now,
                rule_set_version=route_rule_set_version,
                token_ttl_seconds=DEFAULT_PREVIEW_TTL_SECONDS,
            )
        except (UnsupportedCommandError, RouteInvariantError) as exc:
            raise _val_err(
                "body.payload.command",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc

        repreview_reason = _check_online_preview_token(
            preview_signer,
            raw_token=req_token,
            expected_kind="trip_plan",
            account_id=caller_account_id,
            trip_id=trip.id,
            entity_id=existing_plan.id,
            current_revision=existing_plan.plan_revision,
            current_rule_set_version=route_rule_set_version,
            payload_preview_hash=req_hash,
            now=now,
        )
        if repreview_reason is None:
            if req_rsv != route_rule_set_version:
                repreview_reason = "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
            elif base_version != existing_plan.plan_revision:
                repreview_reason = "REPREVIEW_REQUIRED_STALE_REVISION"
            elif fresh_plan_preview.preview_input_hash != req_hash:
                repreview_reason = "REPREVIEW_REQUIRED_IMPACT_DRIFT"

        if repreview_reason is not None:
            fresh_serialized = _sign_plan_preview(
                preview_signer,
                account_id=caller_account_id,
                trip_id=trip.id,
                plan_id=existing_plan.id,
                preview=fresh_plan_preview,
            )
            raise AppError(
                code=ErrorCode.REPREVIEW_REQUIRED,
                detail="Trip plan structural preview must be refreshed before applying.",
                extensions={
                    "rule_set_version": route_rule_set_version,
                    "current_plan_revision": existing_plan.plan_revision,
                    "conflict_entity_type": "trip_plan",
                    "conflict_entity_id": str(existing_plan.id),
                    "blocking_reasons": [repreview_reason],
                    "server_bundle": bundle,
                    "impact_preview": fresh_serialized,
                },
            )

        try:
            updated_plan_domain = apply_structure_change(
                domain_plan,
                plan_cmd,
                fresh_plan_preview,
                decisions=plan_decisions,
                now_utc=now,
                current_rule_set_version=route_rule_set_version,
            )
        except RepreviewRequiredError as exc:
            fresh_serialized = _sign_plan_preview(
                preview_signer,
                account_id=caller_account_id,
                trip_id=trip.id,
                plan_id=existing_plan.id,
                preview=fresh_plan_preview,
            )
            raise AppError(
                code=ErrorCode.REPREVIEW_REQUIRED,
                detail=exc.message,
                extensions={
                    "rule_set_version": route_rule_set_version,
                    "current_plan_revision": existing_plan.plan_revision,
                    "conflict_entity_type": "trip_plan",
                    "conflict_entity_id": str(existing_plan.id),
                    "blocking_reasons": [exc.code],
                    "server_bundle": bundle,
                    "impact_preview": fresh_serialized,
                },
            ) from exc
        except (DecisionRequiredError, HardBookingProtectionError) as exc:
            req_dec = sorted(
                set(fresh_plan_preview.affected_hard_booking_ids)
                | set(fresh_plan_preview.affected_hard_booking_item_ids)
                | set(fresh_plan_preview.broken_transits_with_data_ids)
                | set(fresh_plan_preview.orphaned_day_trip_ids)
                | set(fresh_plan_preview.red_conflict_item_ids)
                | {f"{a}+{b}" for a, b in fresh_plan_preview.adjacent_merge_pairs}
            )
            raise _val_err(
                "body.payload.decisions",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
                required_decisions=req_dec or None,
            ) from exc
        except (UnsupportedCommandError, RouteInvariantError) as exc:
            raise _val_err(
                "body.payload",
                "value_error",
                exc.message,
                blocking_reasons=list(fresh_plan_preview.blocking_reasons) or [exc.code],
            ) from exc

        stored_plan = _stored_plan_from_domain_structure(
            existing_plan=existing_plan,
            updated_domain=updated_plan_domain,
            rule_set_version=route_rule_set_version,
            now=now,
        )
        plan_diff = await domain_uow.itinerary.upsert_plan_snapshot_with_diff(
            stored_plan, retired_at=now
        )
        saved_plan = plan_diff.plan
        await cancel_plan_tzdb_outbox(domain_uow, plan_id=saved_plan.id)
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
        affected: list[AffectedEntityAck] = [
            AffectedEntityAck(
                entity_type="trip_plan",
                entity_id=saved_plan.id,
                scope_id=trip.scope_id,
                committed_version=saved_plan.plan_revision,
                change_seq=plan_ch.change_seq,
                deleted_at=None,
                snapshot=plan_dto,
            )
        ]
        await emit_plan_diff_sync_changes(
            domain_uow,
            trip=trip,
            diff=plan_diff,
            operation_id=operation_id,
            now=now,
            sync_protocol_version=sync_protocol_version,
            affected=affected,
        )

        if existing_budget is not None and fresh_plan_preview.budget_forecast_revision_needed:
            saved_budget = await _reconcile_budget_after_plan_structure_change(
                domain_uow,
                trip=trip,
                saved_plan=saved_plan,
                existing_budget=existing_budget,
                updated_domain_plan=updated_plan_domain,
                adjacent_merge_pairs=fresh_plan_preview.adjacent_merge_pairs,
                confirm_adjacent_city_merge=plan_decisions.confirm_adjacent_city_merge,
                reason="PLAN_STRUCTURE_CHANGE",
                now=now,
            )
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

        effective_trip = trip
        if (
            saved_plan.total_days != existing_plan.total_days
            and trip.start_at_utc is not None
            and trip.end_at_utc is not None
        ):
            start_tz_name = trip.start_timezone or saved_plan.legs[0].timezone
            end_tz_name = trip.end_timezone or saved_plan.legs[-1].timezone
            start_tz = tz_provider.get_tzinfo(start_tz_name)
            start_local_date = trip.start_at_utc.astimezone(start_tz).date()
            new_end_date = start_local_date + timedelta(days=saved_plan.total_days - 1)
            end_resolved = resolve_local_time(
                new_end_date,
                time(23, 59, 59),
                end_tz_name,
                ambiguous_policy="LATER",
                nonexistent_policy="NEXT_VALID",
                tz_provider=tz_provider,
            )
            next_end_utc = end_resolved.utc_instant
            if next_end_utc <= trip.start_at_utc:
                next_end_utc = trip.start_at_utc + timedelta(hours=23, minutes=59, seconds=59)
            validate_trip_time_boundaries(trip.start_at_utc, next_end_utc)
            effective_trip = await domain_uow.sync.update_trip(
                replace(
                    trip,
                    end_at_utc=next_end_utc,
                    end_timezone=end_tz_name,
                    version=trip.version + 1,
                    updated_at=now,
                )
            )
            trip_dto = effective_trip.to_sync_dto(protocol_version=sync_protocol_version)
            trip_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="trip",
                entity_id=effective_trip.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=effective_trip.version,
                origin_operation_id=operation_id,
                payload_json=effective_trip.to_v3_sync_dto(),
                occurred_at=now,
            )
            await reconcile_trip_lifecycle_outbox(
                domain_uow,
                trip=effective_trip,
                now=now,
                previous_status=trip.status,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=effective_trip.id,
                    scope_id=trip.scope_id,
                    committed_version=effective_trip.version,
                    change_seq=trip_ch.change_seq,
                    deleted_at=None,
                    snapshot=trip_dto,
                )
            )

        await domain_uow.record_audit(
            principal=auth_principal,
            action="plan.structure.apply",
            target_type="trip_plan",
            target_id=str(saved_plan.id),
            before_version=existing_plan.plan_revision,
            after_version=saved_plan.plan_revision,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "device_id": device_id,
                "command_kind": fresh_plan_preview.command_type,
                "rule_set_version": route_rule_set_version,
            },
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="trip_plan",
            primary_entity_id=saved_plan.id,
            trip=effective_trip,
            primary_version=saved_plan.plan_revision,
            primary_deleted_at=None,
            affected=affected,
            now=now,
            status_code=200,
            ctx=ctx,
        )

    # ------------------------------------------------------------------
    # 3. plan.dates.materialize (TIME-01 RELATIVE_DAY -> real dates apply)
    # ------------------------------------------------------------------
    if command_type == SyncCommandType.PLAN_DATES_MATERIALIZE:
        exp_versions = canonical_payload["expected_versions"]
        bundle = _build_server_bundle(trip=trip, plan=existing_plan, budget=existing_budget)
        if "trip_version" in exp_versions and trip.version != exp_versions["trip_version"]:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip version conflict during date materialization.",
                extensions={
                    "conflict_entity_type": "trip",
                    "conflict_entity_id": str(trip.id),
                    "server_version": trip.version,
                    "server_snapshot": trip.to_sync_dto(),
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
                detail="Trip budget version conflict during date materialization.",
                extensions={
                    "conflict_entity_type": "trip_budget",
                    "conflict_entity_id": str(existing_budget.id),
                    "server_version": existing_budget.version,
                    "server_snapshot": existing_budget.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )

        start_date = parse_iso_calendar_date(
            canonical_payload["trip_start_date"], "body.payload.trip_start_date"
        )
        _, resolutions = parse_and_canonicalize_materialize_resolutions(
            canonical_payload["resolutions"], field="body.payload.resolutions"
        )
        req_rsv = str(canonical_payload["rule_set_version"])
        req_hash = str(canonical_payload["preview_input_hash"])
        req_token = cast(str | None, canonical_payload["preview_token"])
        confirm_hb = bool(canonical_payload["confirm_hard_booking_needs_review"])

        temporal_inputs = partition_plan_temporal_inputs(
            existing_plan,
            trip_start_date=start_date,
            explicit_resolutions=resolutions,
        )
        effective_resolutions = merge_persisted_materialization_resolutions(
            existing_plan,
            trip_start_date=start_date,
            relative_items=temporal_inputs.relative_items,
            explicit_resolutions=resolutions,
            tz_provider=tz_provider,
        )
        try:
            fresh_mat = preview_materialize_trip_dates(
                trip_start_date=start_date,
                total_days=existing_plan.total_days,
                relative_items=temporal_inputs.relative_items,
                existing_hard_bookings=temporal_inputs.existing_hard_bookings,
                resolutions=effective_resolutions,
                tz_provider=tz_provider,
                rule_set_version=time_rule_set_version,
            )
        except TimeDomainError as exc:
            raise _val_err(
                "body.payload.trip_start_date",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc

        valid_hb_days, placement_conflicts = evaluate_preserved_hard_booking_placements(
            existing_plan,
            preserved_events=temporal_inputs.preserved_hard_booking_events,
            trip_start_date=start_date,
        )
        all_hb_conflicts = tuple(
            sorted(set(fresh_mat.hard_booking_conflict_ids) | set(placement_conflicts))
        )
        fresh_input_hash = compute_plan_materialization_input_hash(
            plan_id=existing_plan.id,
            base_plan_revision=existing_plan.plan_revision,
            preview=fresh_mat,
            placement_conflict_ids=placement_conflicts,
        )
        repreview_reason = _check_online_preview_token(
            preview_signer,
            raw_token=req_token,
            expected_kind="materialize_dates",
            account_id=caller_account_id,
            trip_id=trip.id,
            entity_id=existing_plan.id,
            current_revision=existing_plan.plan_revision,
            current_rule_set_version=time_rule_set_version,
            payload_preview_hash=req_hash,
            now=now,
        )
        if repreview_reason is None:
            if req_rsv != time_rule_set_version:
                repreview_reason = "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
            elif base_version != existing_plan.plan_revision:
                repreview_reason = "REPREVIEW_REQUIRED_STALE_REVISION"
            elif fresh_input_hash != req_hash:
                repreview_reason = "REPREVIEW_REQUIRED_IMPACT_DRIFT"

        if repreview_reason is not None:
            fresh_serialized = _sign_materialization_preview(
                preview_signer,
                account_id=caller_account_id,
                trip_id=trip.id,
                plan_id=existing_plan.id,
                base_plan_revision=existing_plan.plan_revision,
                preview=fresh_mat,
                preview_input_hash=fresh_input_hash,
                now=now,
                placement_conflict_ids=placement_conflicts,
            )
            raise AppError(
                code=ErrorCode.REPREVIEW_REQUIRED,
                detail="Date materialization preview must be refreshed before applying.",
                extensions={
                    "rule_set_version": time_rule_set_version,
                    "current_plan_revision": existing_plan.plan_revision,
                    "conflict_entity_type": "trip_plan",
                    "conflict_entity_id": str(existing_plan.id),
                    "blocking_reasons": [repreview_reason],
                    "server_bundle": bundle,
                    "impact_preview": fresh_serialized,
                },
            )

        if trip.status == TripStatus.ACTIVE:
            ordered_existing_legs = sorted(existing_plan.legs, key=lambda leg: leg.position)
            proposed_start_tz = (
                existing_plan.start_boundary.timezone
                if existing_plan.start_boundary is not None
                else ordered_existing_legs[0].timezone
            )
            proposed_start_utc = resolve_local_time(
                start_date,
                time(0, 0, 0),
                proposed_start_tz,
                ambiguous_policy="EARLIER",
                nonexistent_policy="NEXT_VALID",
                tz_provider=tz_provider,
            ).utc_instant.astimezone(UTC)
            if (
                trip.start_at_utc is not None
                and proposed_start_utc != trip.start_at_utc.astimezone(UTC)
            ) or (trip.start_timezone is not None and proposed_start_tz != trip.start_timezone):
                raise _val_err(
                    "body.payload.trip_start_date",
                    "value_error",
                    "Cannot change the start date or start timezone of an ACTIVE trip.",
                    blocking_reasons=["ACTIVE_TRIP_START_IMMUTABLE"],
                )

        try:
            materialized_events = apply_materialize_trip_dates(
                trip_start_date=start_date,
                total_days=existing_plan.total_days,
                relative_items=temporal_inputs.relative_items,
                preview=fresh_mat,
                existing_hard_bookings=temporal_inputs.existing_hard_bookings,
                resolutions=effective_resolutions,
                confirm_hard_booking_needs_review=confirm_hb,
                tz_provider=tz_provider,
                rule_set_version=time_rule_set_version,
            )
        except MaterializationBlockedError as exc:
            reasons = [exc.code]
            for it_prev in fresh_mat.items:
                if (
                    it_prev.requires_resolution
                    and it_prev.dst_status is not None
                    and it_prev.dst_status not in reasons
                ):
                    reasons.append(it_prev.dst_status)
            req_dec = sorted(
                set(fresh_mat.unresolved_dst_item_ids)
                | set(all_hb_conflicts)
                | set(fresh_mat.out_of_range_item_ids)
            )
            raise _val_err(
                "body.payload",
                "value_error",
                exc.message,
                blocking_reasons=reasons,
                required_decisions=req_dec or None,
            ) from exc

        if all_hb_conflicts and not confirm_hb:
            raise _val_err(
                "body.payload",
                "value_error",
                "Materialized trip dates place preserved HardBookings outside their owning "
                "leg, transit, or day-trip window; confirm Needs Review.",
                blocking_reasons=["HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"],
                required_decisions=list(all_hb_conflicts),
            )

        # Keep every preserved HardBooking's authoritative UTC instant & local_date verbatim;
        # assign exact shifted day_index when within owning window, or clear day_index (None) and
        # park the relative item in Needs Review when unplaceable so indices never contradict dates.
        conflict_hb_set = set(all_hb_conflicts)
        preserved_hbs: list[StoredMaterializedEvent] = []
        for hb_ev in temporal_inputs.preserved_hard_booking_events:
            if hb_ev.item_id in valid_hb_days:
                preserved_hbs.append(replace(hb_ev, day_index=valid_hb_days[hb_ev.item_id]))
            else:
                preserved_hbs.append(replace(hb_ev, day_index=None))

        stored_mat_events = build_stored_materialized_events(
            relative_items=temporal_inputs.relative_items,
            materialized_events=materialized_events,
            preview=fresh_mat,
            effective_resolutions=effective_resolutions,
            preserved_hard_booking_events=tuple(preserved_hbs),
        )

        # Apply any DST-adjusted local times (NEXT_VALID / SHIFT_FORWARD) cleanly onto plan items.
        adjusted_minutes: dict[str, int] = {}
        for ev in materialized_events:
            if isinstance(ev, FixedInstantEvent):
                adjusted_minutes[ev.event_id] = (
                    ev.original_local_time.hour * 60 + ev.original_local_time.minute
                )
            elif isinstance(ev, FixedLocalEvent):
                adjusted_minutes[ev.event_id] = ev.local_time.hour * 60 + ev.local_time.minute

        booking_day_updates: dict[str, int] = {}
        booking_parked_ids: set[str] = set()
        updated_schedule_items = []
        for sched in existing_plan.schedule_items:
            next_sched = sched
            if next_sched.item_id in valid_hb_days:
                next_sched = replace(
                    next_sched,
                    status="SCHEDULED",
                    day_index=valid_hb_days[next_sched.item_id],
                )
                if next_sched.booking_id is not None:
                    booking_day_updates[next_sched.booking_id] = valid_hb_days[next_sched.item_id]
            elif next_sched.item_id in conflict_hb_set:
                next_sched = replace(next_sched, status="UNSCHEDULED", day_index=None)
                if next_sched.booking_id is not None:
                    booking_parked_ids.add(next_sched.booking_id)
            if next_sched.item_id in adjusted_minutes and next_sched.status == "SCHEDULED":
                new_start = adjusted_minutes[next_sched.item_id]
                dur = max(1, next_sched.end_minute - next_sched.start_minute)
                new_end = min(1440, new_start + dur)
                next_sched = replace(next_sched, start_minute=new_start, end_minute=new_end)
            updated_schedule_items.append(next_sched)

        updated_transits = []
        for tr in existing_plan.inter_leg_transits:
            key_id = f"transit:{tr.transit_key}"
            if key_id in valid_hb_days:
                next_tr_day: int | None = valid_hb_days[key_id]
            elif key_id in conflict_hb_set:
                next_tr_day = None
            else:
                next_tr_day = tr.departure_day
            next_tr_min = (
                adjusted_minutes[key_id]
                if key_id in adjusted_minutes and tr.departure_minute_of_day is not None
                else tr.departure_minute_of_day
            )
            updated_transits.append(
                replace(
                    tr,
                    id=uuid4(),
                    departure_day=next_tr_day,
                    departure_minute_of_day=next_tr_min,
                )
            )

        updated_day_trips = []
        for dt in existing_plan.day_trips:
            key_id = f"day_trip:{dt.day_trip_key}"
            if key_id in valid_hb_days:
                next_dt_day: int | None = valid_hb_days[key_id]
            elif key_id in conflict_hb_set:
                next_dt_day = None
            else:
                next_dt_day = dt.scheduled_day
            next_dt_min = (
                adjusted_minutes[key_id]
                if key_id in adjusted_minutes and dt.return_minute_of_day is not None
                else dt.return_minute_of_day
            )
            updated_day_trips.append(
                replace(
                    dt,
                    id=uuid4(),
                    scheduled_day=next_dt_day,
                    return_minute_of_day=next_dt_min,
                )
            )

        updated_bookings = []
        for bk in existing_plan.bookings:
            next_bk = bk
            if bk.booking_id in booking_day_updates:
                next_bk = replace(
                    bk, status="ACTIVE", scheduled_day=booking_day_updates[bk.booking_id]
                )
            elif bk.booking_id in booking_parked_ids:
                next_bk = replace(bk, status="NEEDS_REVIEW", scheduled_day=None)
            elif bk.is_hard_booking and bk.target_kind == "TRANSIT":
                tr_ev_id = f"transit:{bk.target_id}"
                if tr_ev_id in valid_hb_days:
                    next_bk = replace(bk, status="ACTIVE", scheduled_day=valid_hb_days[tr_ev_id])
                elif tr_ev_id in conflict_hb_set:
                    next_bk = replace(bk, status="NEEDS_REVIEW", scheduled_day=None)
            elif bk.is_hard_booking and bk.target_kind == "DAY_TRIP":
                dt_ev_id = f"day_trip:{bk.target_id}"
                if dt_ev_id in valid_hb_days:
                    next_bk = replace(bk, status="ACTIVE", scheduled_day=valid_hb_days[dt_ev_id])
                elif dt_ev_id in conflict_hb_set:
                    next_bk = replace(bk, status="NEEDS_REVIEW", scheduled_day=None)
            updated_bookings.append(next_bk)

        # Record explicit NeedsReview entries for confirmed out-of-window HardBookings and resolve
        # prior materialization entries once a HardBooking returns inside its valid window.
        nr_by_key: dict[str, StoredNeedsReviewEntry] = {}
        for nr in existing_plan.needs_review:
            if (
                nr.reason == "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES"
                and nr.source_id not in conflict_hb_set
                and nr.resolution_status != "RESOLVED"
            ):
                nr_by_key[nr.entry_key] = replace(nr, resolution_status="RESOLVED", resolved_at=now)
            else:
                nr_by_key[nr.entry_key] = nr
        for hb_id in all_hb_conflicts:
            entry_key = f"mat-hb-{hb_id}"[:96]
            prev_nr = nr_by_key.get(entry_key)
            nr_by_key[entry_key] = StoredNeedsReviewEntry(
                id=prev_nr.id if prev_nr is not None else uuid4(),
                plan_id=existing_plan.id,
                entry_key=entry_key,
                source_kind="HARD_BOOKING",
                source_id=hb_id[:96],
                reason="HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES",
                original_target_id=hb_id[:96],
                resolution_status="OPEN",
                resolved_at=None,
            )

        next_plan_rev = existing_plan.plan_revision + 1
        updated_stored_plan = replace(
            existing_plan,
            plan_revision=next_plan_rev,
            plan_revision_id=f"{existing_plan.id}-rev-{next_plan_rev}",
            bookings=tuple(updated_bookings),
            schedule_items=tuple(updated_schedule_items),
            legs=tuple(replace(leg, id=uuid4()) for leg in existing_plan.legs),
            inter_leg_transits=tuple(updated_transits),
            boundary_transits=tuple(
                replace(bt, id=uuid4()) for bt in existing_plan.boundary_transits
            ),
            day_trips=tuple(updated_day_trips),
            needs_review=tuple(sorted(nr_by_key.values(), key=lambda entry: entry.entry_key)),
            materialized_events=stored_mat_events,
            updated_at=now,
        )
        assert_plan_invariants(updated_stored_plan.to_domain(trip_state=trip_state))
        mat_plan_diff = await domain_uow.itinerary.upsert_plan_snapshot_with_diff(
            updated_stored_plan, retired_at=now
        )
        saved_plan = mat_plan_diff.plan

        ordered_legs = sorted(saved_plan.legs, key=lambda leg: leg.position)
        mat_start_tz = (
            saved_plan.start_boundary.timezone
            if saved_plan.start_boundary is not None
            else ordered_legs[0].timezone
        )
        mat_end_tz = (
            saved_plan.end_boundary.timezone
            if saved_plan.end_boundary is not None
            else ordered_legs[-1].timezone
        )
        start_resolved = resolve_local_time(
            start_date,
            time(0, 0, 0),
            mat_start_tz,
            ambiguous_policy="EARLIER",
            nonexistent_policy="NEXT_VALID",
            tz_provider=tz_provider,
        )
        end_date = start_date + timedelta(days=saved_plan.total_days - 1)
        end_resolved = resolve_local_time(
            end_date,
            time(23, 59, 59),
            mat_end_tz,
            ambiguous_policy="LATER",
            nonexistent_policy="NEXT_VALID",
            tz_provider=tz_provider,
        )
        start_utc = start_resolved.utc_instant.astimezone(UTC)
        end_utc = end_resolved.utc_instant.astimezone(UTC)
        if end_utc <= start_utc:
            end_utc = start_utc + timedelta(hours=23, minutes=59, seconds=59)
        validate_trip_time_boundaries(start_utc, end_utc)

        saved_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                start_timezone=mat_start_tz,
                end_timezone=mat_end_tz,
                start_at_utc=start_utc,
                end_at_utc=end_utc,
                version=trip.version + 1,
                updated_at=now,
            )
        )

        plan_dto = saved_plan.to_sync_dto()
        trip_dto = saved_trip.to_sync_dto(protocol_version=sync_protocol_version)
        await cancel_plan_tzdb_outbox(domain_uow, plan_id=saved_plan.id)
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
                entity_type="trip_plan",
                entity_id=saved_plan.id,
                scope_id=trip.scope_id,
                committed_version=saved_plan.plan_revision,
                change_seq=plan_ch.change_seq,
                deleted_at=None,
                snapshot=plan_dto,
            ),
            AffectedEntityAck(
                entity_type="trip",
                entity_id=saved_trip.id,
                scope_id=trip.scope_id,
                committed_version=saved_trip.version,
                change_seq=trip_ch.change_seq,
                deleted_at=None,
                snapshot=trip_dto,
            ),
        ]
        await emit_plan_diff_sync_changes(
            domain_uow,
            trip=saved_trip,
            diff=mat_plan_diff,
            operation_id=operation_id,
            now=now,
            sync_protocol_version=sync_protocol_version,
            affected=affected,
        )

        if existing_budget is not None:
            report = existing_budget.to_three_view_report()
            next_frev = existing_budget.forecast_revision + 1
            await domain_uow.finance.append_forecast_revision(
                StoredForecastRevisionSnapshot(
                    id=uuid4(),
                    budget_state_id=existing_budget.id,
                    trip_id=saved_trip.id,
                    scope_id=saved_trip.scope_id,
                    owner_account_id=saved_trip.owner_account_id,
                    revision=next_frev,
                    recorded_at_utc=now,
                    reason="DATES_MATERIALIZED",
                    forecast_total_minor=report.current_forecast_minor,
                    unbooked_estimates_minor=report.unbooked_estimates_minor,
                    confirmed_bookings_minor=report.confirmed_bookings_minor,
                    created_at=now,
                )
            )
            saved_budget = await domain_uow.finance.update_budget_state(
                replace(
                    existing_budget,
                    forecast_revision=next_frev,
                    version=existing_budget.version + 1,
                    updated_at=now,
                )
            )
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
            action="plan.dates.materialize",
            target_type="trip_plan",
            target_id=str(saved_plan.id),
            before_version=existing_plan.plan_revision,
            after_version=saved_plan.plan_revision,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "device_id": device_id,
                "trip_start_date": start_date.isoformat(),
                "tzdb_version": fresh_mat.tzdb_version,
            },
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="trip_plan",
            primary_entity_id=saved_plan.id,
            trip=saved_trip,
            primary_version=saved_plan.plan_revision,
            primary_deleted_at=None,
            affected=affected,
            now=now,
            status_code=200,
            ctx=ctx,
        )

    # ------------------------------------------------------------------
    # 4. plan.transit.select_option (InterLegTransit option/cost/timing)
    # ------------------------------------------------------------------
    if command_type == SyncCommandType.PLAN_TRANSIT_SELECT_OPTION:
        bundle = _build_server_bundle(trip=trip, plan=existing_plan, budget=existing_budget)
        if existing_plan.plan_revision != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip plan revision conflict; refresh and retry.",
                extensions={
                    "conflict_entity_type": "trip_plan",
                    "conflict_entity_id": str(existing_plan.id),
                    "server_version": existing_plan.plan_revision,
                    "server_snapshot": existing_plan.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )
        exp_versions = canonical_payload["expected_versions"]
        if (
            "budget_version" in exp_versions
            and existing_budget is not None
            and existing_budget.version != exp_versions["budget_version"]
        ):
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip budget version conflict; refresh and retry.",
                extensions={
                    "conflict_entity_type": "trip_budget",
                    "conflict_entity_id": str(existing_budget.id),
                    "server_version": existing_budget.version,
                    "server_snapshot": existing_budget.to_sync_dto(),
                    "server_bundle": bundle,
                },
            )

        transit_key = str(canonical_payload["transit_key"])
        provided = set(canonical_payload["provided"])
        target_tr = next(
            (tr for tr in existing_plan.inter_leg_transits if tr.transit_key == transit_key),
            None,
        )
        if target_tr is None:
            raise _val_err(
                "body.payload.transit_key",
                "value_error",
                f"InterLegTransit '{transit_key}' was not found on this TripPlan.",
                blocking_reasons=["TRANSIT_NOT_FOUND"],
            )
        if trip.status == TripStatus.ACTIVE and target_tr.started:
            raise _val_err(
                "body.payload.transit_key",
                "value_error",
                "Cannot modify an already started transit while the trip is ACTIVE.",
                blocking_reasons=["ACTIVE_PAST_OR_STARTED_TRANSIT_LOCKED"],
            )

        next_options = (
            transit_options_from_json(list(canonical_payload["options"]))
            if "options" in provided
            else target_tr.options
        )
        next_selected = (
            cast(str | None, canonical_payload["selected_option_id"])
            if "selected_option_id" in provided
            else target_tr.selected_option_id
        )
        selected_opt = None
        if next_selected is not None:
            selected_opt = next((o for o in next_options if o.option_id == next_selected), None)
            if selected_opt is None:
                raise _val_err(
                    "body.payload.selected_option_id",
                    "value_error",
                    "selected_option_id must reference an option in options.",
                    blocking_reasons=["SELECTED_OPTION_NOT_FOUND"],
                )

        prev_selected_opt = (
            next(
                (o for o in target_tr.options if o.option_id == target_tr.selected_option_id),
                None,
            )
            if target_tr.selected_option_id is not None
            else None
        )
        explicit_est_provided = "estimated_minor" in provided
        explicit_est_val: int | None = None
        if explicit_est_provided:
            raw_est = canonical_payload["estimated_minor"]
            explicit_est_val = int(raw_est) if raw_est is not None else None

        selected_option_changed = "selected_option_id" in provided and (
            next_selected != target_tr.selected_option_id
            or (not explicit_est_provided and next_selected is not None)
        )
        selected_option_pricing_changed = (
            "options" in provided
            and selected_opt is not None
            and (
                prev_selected_opt is None
                or prev_selected_opt.option_id != selected_opt.option_id
                or prev_selected_opt.estimated_minor != selected_opt.estimated_minor
                or prev_selected_opt.pricing_basis != selected_opt.pricing_basis
                or prev_selected_opt.participant_ids != selected_opt.participant_ids
                or prev_selected_opt.vehicle_capacity != selected_opt.vehicle_capacity
                or prev_selected_opt.included_in_main_ticket != selected_opt.included_in_main_ticket
            )
        )
        included_changed = (
            "included_in_main_ticket" in provided
            and bool(canonical_payload["included_in_main_ticket"])
            != target_tr.included_in_main_ticket
        )
        next_included: bool = (
            bool(canonical_payload["included_in_main_ticket"])
            if "included_in_main_ticket" in provided
            else (
                selected_opt.included_in_main_ticket
                if (selected_option_changed or selected_option_pricing_changed)
                and selected_opt is not None
                else target_tr.included_in_main_ticket
            )
        )
        pricing_recalc_needed = (
            explicit_est_provided
            or selected_option_changed
            or selected_option_pricing_changed
            or ("selected_option_id" in provided and next_selected is None)
            or included_changed
        )

        if pricing_recalc_needed:
            tr_pricing = _resolve_transit_option_pricing(
                selected_opt=selected_opt,
                explicit_minor=explicit_est_val,
                explicit_minor_provided=explicit_est_provided,
                expected_travelers=existing_plan.expected_travelers,
                included_in_main_ticket=next_included,
            )
            next_est: int | None = tr_pricing.group_total_minor
        else:
            next_est = target_tr.estimated_minor
            tr_pricing = _TransitPricingResolution(
                group_total_minor=next_est,
                unit_basis="GROUP_FLAT",
                unit_amount_minor=next_est or 0,
                vehicle_capacity=4,
                included_in_main_ticket=next_included,
            )

        option_attrs_changed = selected_option_changed or (
            "options" in provided and selected_opt is not None and prev_selected_opt != selected_opt
        )
        if "estimated_duration_minutes" in provided:
            next_dur: int | None = canonical_payload["estimated_duration_minutes"]
        elif option_attrs_changed and selected_opt is not None:
            next_dur = selected_opt.door_to_door_minutes
        else:
            next_dur = target_tr.estimated_duration_minutes

        next_status: TransitStatus = (
            cast(TransitStatus, canonical_payload["status"])
            if "status" in provided
            else (
                "SPECIFIED"
                if (
                    next_selected is not None
                    or len(next_options) > 0
                    or next_est is not None
                    or next_dur is not None
                )
                else target_tr.status
            )
        )
        next_overnight_kind: OvernightKind = (
            cast(OvernightKind, canonical_payload["overnight_kind"])
            if "overnight_kind" in provided
            else (
                selected_opt.overnight_kind
                if option_attrs_changed and selected_opt is not None
                else target_tr.overnight_kind
            )
        )
        next_overnight_nights: int = (
            int(canonical_payload["overnight_nights"])
            if "overnight_nights" in provided
            else (
                selected_opt.overnight_nights
                if option_attrs_changed and selected_opt is not None
                else target_tr.overnight_nights
            )
        )
        next_dep_day: int | None = (
            canonical_payload["departure_day"]
            if "departure_day" in provided
            else target_tr.departure_day
        )
        next_dep_min: int | None = (
            canonical_payload["departure_minute_of_day"]
            if "departure_minute_of_day" in provided
            else target_tr.departure_minute_of_day
        )

        next_tr = replace(
            target_tr,
            id=uuid4(),
            status=next_status,
            options=next_options,
            selected_option_id=next_selected,
            overnight_kind=next_overnight_kind,
            overnight_nights=next_overnight_nights,
            departure_day=next_dep_day,
            departure_minute_of_day=next_dep_min,
            estimated_minor=next_est,
            estimated_duration_minutes=next_dur,
            included_in_main_ticket=next_included,
        )
        next_plan_rev = existing_plan.plan_revision + 1
        raw_candidate_plan = replace(
            existing_plan,
            plan_revision=next_plan_rev,
            plan_revision_id=f"{existing_plan.id}-rev-{next_plan_rev}",
            legs=tuple(replace(leg, id=uuid4()) for leg in existing_plan.legs),
            inter_leg_transits=tuple(
                next_tr if tr.transit_key == transit_key else replace(tr, id=uuid4())
                for tr in existing_plan.inter_leg_transits
            ),
            boundary_transits=tuple(
                replace(bt, id=uuid4()) for bt in existing_plan.boundary_transits
            ),
            day_trips=tuple(replace(dt, id=uuid4()) for dt in existing_plan.day_trips),
            updated_at=now,
        )
        candidate_plan = replace(
            raw_candidate_plan,
            materialized_events=prune_stale_materialized_events(raw_candidate_plan),
        )
        try:
            assert_plan_invariants(candidate_plan.to_domain(trip_state=trip_state))
        except RouteInvariantError as exc:
            raise _val_err(
                "body.payload",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc

        tr_plan_diff = await domain_uow.itinerary.upsert_plan_snapshot_with_diff(
            candidate_plan, retired_at=now
        )
        saved_plan = tr_plan_diff.plan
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
        affected = [
            AffectedEntityAck(
                entity_type="trip_plan",
                entity_id=saved_plan.id,
                scope_id=trip.scope_id,
                committed_version=saved_plan.plan_revision,
                change_seq=plan_ch.change_seq,
                deleted_at=None,
                snapshot=plan_dto,
            )
        ]
        await emit_plan_diff_sync_changes(
            domain_uow,
            trip=trip,
            diff=tr_plan_diff,
            operation_id=operation_id,
            now=now,
            sync_protocol_version=sync_protocol_version,
            affected=affected,
        )

        if existing_budget is not None:
            prior_tr_items = [
                it
                for it in existing_budget.estimates
                if it.is_active
                and it.level == "INTERNAL_TRANSIT"
                and it.source_ref_id == transit_key
            ]
            prior_tr_sig = [
                (
                    it.converted_trip_minor,
                    it.included_in_main_ticket,
                    it.unit_basis,
                    it.unit_amount_minor,
                    it.vehicle_capacity,
                )
                for it in prior_tr_items
            ]
            desired_tr_sig = (
                [
                    (
                        0
                        if tr_pricing.included_in_main_ticket
                        else (tr_pricing.group_total_minor or 0),
                        tr_pricing.included_in_main_ticket,
                        tr_pricing.unit_basis,
                        tr_pricing.unit_amount_minor,
                        tr_pricing.vehicle_capacity,
                    )
                ]
                if (tr_pricing.group_total_minor is not None or tr_pricing.included_in_main_ticket)
                else []
            )
            if pricing_recalc_needed and prior_tr_sig != desired_tr_sig:
                identity_fx = await _ensure_identity_fx_snapshot(domain_uow, trip=trip, now=now)
                kept_est = [
                    replace(it, id=uuid4(), updated_at=now)
                    for it in existing_budget.estimates
                    if not (it.level == "INTERNAL_TRANSIT" and it.source_ref_id == transit_key)
                ]
                if tr_pricing.group_total_minor is not None or tr_pricing.included_in_main_ticket:
                    amt = (
                        0
                        if tr_pricing.included_in_main_ticket
                        else (tr_pricing.group_total_minor or 0)
                    )
                    kept_est.append(
                        StoredBudgetEstimateItem(
                            id=uuid4(),
                            budget_state_id=existing_budget.id,
                            trip_id=trip.id,
                            scope_id=trip.scope_id,
                            owner_account_id=trip.owner_account_id,
                            estimate_key=f"__agg_transit_{transit_key}",
                            level="INTERNAL_TRANSIT",
                            source_ref_id=transit_key,
                            category="INTER_LEG_TRANSIT",
                            unit_basis=tr_pricing.unit_basis,
                            unit_amount_minor=tr_pricing.unit_amount_minor,
                            days_applied=1,
                            nights_applied=0,
                            room_capacity=2,
                            vehicle_capacity=tr_pricing.vehicle_capacity,
                            trips_count=1,
                            source_amount_minor=amt,
                            source_currency=trip.base_currency,
                            converted_trip_minor=amt,
                            trip_currency=trip.base_currency,
                            currency_registry_version=trip.currency_registry_version,
                            fx_snapshot_id=identity_fx.id,
                            fx_snapshot=identity_fx,
                            included_in_main_ticket=tr_pricing.included_in_main_ticket,
                            country_code=None,
                            is_reentry_surcharge=False,
                            is_active=True,
                            notes="",
                            created_at=now,
                            updated_at=now,
                        )
                    )
                forecast_total = sum(
                    it.converted_trip_minor
                    for it in kept_est
                    if it.is_active and not it.included_in_main_ticket
                )
                next_frev = existing_budget.forecast_revision + 1
                await domain_uow.finance.replace_budget_estimates(
                    budget_state_id=existing_budget.id,
                    items=kept_est,
                    retired_at=now,
                )
                await domain_uow.finance.append_forecast_revision(
                    StoredForecastRevisionSnapshot(
                        id=uuid4(),
                        budget_state_id=existing_budget.id,
                        trip_id=trip.id,
                        scope_id=trip.scope_id,
                        owner_account_id=trip.owner_account_id,
                        revision=next_frev,
                        recorded_at_utc=now,
                        reason="TRANSIT_OPTION_SELECTED",
                        forecast_total_minor=forecast_total,
                        unbooked_estimates_minor=forecast_total,
                        confirmed_bookings_minor=0,
                        created_at=now,
                    )
                )
                saved_budget = await domain_uow.finance.update_budget_state(
                    replace(
                        existing_budget,
                        forecast_revision=next_frev,
                        version=existing_budget.version + 1,
                        updated_at=now,
                    )
                )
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
            action="plan.transit.select_option",
            target_type="trip_plan",
            target_id=str(saved_plan.id),
            before_version=existing_plan.plan_revision,
            after_version=saved_plan.plan_revision,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "transit_key": transit_key},
        )
        return _build_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="trip_plan",
            primary_entity_id=saved_plan.id,
            trip=trip,
            primary_version=saved_plan.plan_revision,
            primary_deleted_at=None,
            affected=affected,
            now=now,
            status_code=200,
            ctx=ctx,
        )

    # ------------------------------------------------------------------
    # 5. plan.boundary_transit.set (START/END TripBoundaryTransit update)
    # ------------------------------------------------------------------
    bundle = _build_server_bundle(trip=trip, plan=existing_plan, budget=existing_budget)
    if existing_plan.plan_revision != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Trip plan revision conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_plan",
                "conflict_entity_id": str(existing_plan.id),
                "server_version": existing_plan.plan_revision,
                "server_snapshot": existing_plan.to_sync_dto(),
                "server_bundle": bundle,
            },
        )
    exp_versions = canonical_payload["expected_versions"]
    if (
        "budget_version" in exp_versions
        and existing_budget is not None
        and existing_budget.version != exp_versions["budget_version"]
    ):
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Trip budget version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_budget",
                "conflict_entity_id": str(existing_budget.id),
                "server_version": existing_budget.version,
                "server_snapshot": existing_budget.to_sync_dto(),
                "server_bundle": bundle,
            },
        )

    b_kind = cast(BoundaryKind, canonical_payload["boundary_kind"])
    provided = set(canonical_payload["provided"])
    next_start_b: BoundaryPoint | None = existing_plan.start_boundary
    next_end_b: BoundaryPoint | None = existing_plan.end_boundary
    if "boundary_point" in provided:
        parsed_bp = boundary_from_dict(canonical_payload["boundary_point"])
        if b_kind == "START":
            next_start_b = parsed_bp
        else:
            next_end_b = parsed_bp

    domain_legs = tuple(
        leg.to_domain() for leg in sorted(existing_plan.legs, key=lambda x: x.position)
    )
    rebuilt_domain_bts = build_boundary_transits(
        domain_legs,
        next_start_b,
        next_end_b,
        existing=tuple(bt.to_domain() for bt in existing_plan.boundary_transits),
        total_days=existing_plan.total_days,
    )
    existing_bt_by_kind = {bt.boundary_kind: bt for bt in existing_plan.boundary_transits}
    prev_bt = existing_bt_by_kind.get(b_kind)
    target_dom_bt = next((bt for bt in rebuilt_domain_bts if bt.boundary_kind == b_kind), None)

    segment_changed = prev_bt is not None and (
        target_dom_bt is None
        or prev_bt.from_location_code != target_dom_bt.from_location_code
        or prev_bt.to_location_code != target_dom_bt.to_location_code
        or prev_bt.leg_key != target_dom_bt.leg_id
    )
    if segment_changed and prev_bt is not None:
        blocking_hard_bookings = sorted(
            bk.booking_id
            for bk in existing_plan.bookings
            if bk.status == "ACTIVE"
            and bk.is_hard_booking
            and bk.target_kind == "BOUNDARY_TRANSIT"
            and bk.target_id == prev_bt.boundary_key
        )
        if blocking_hard_bookings:
            raise _val_err(
                "body.payload.boundary_point",
                "value_error",
                "Cannot change or remove a boundary transit with active HardBookings.",
                blocking_reasons=["HARD_BOOKING_PROTECTION_REQUIRED"],
                required_decisions=blocking_hard_bookings,
            )

    if target_dom_bt is None:
        if "boundary_point" not in provided:
            raise _val_err(
                "body.payload.boundary_kind",
                "value_error",
                f"No {b_kind} TripBoundaryTransit exists on this TripPlan.",
                blocking_reasons=["BOUNDARY_TRANSIT_NOT_FOUND"],
            )
        # User explicitly cleared boundary_point or set it equal to first/last leg city.
        stored_bts = tuple(
            StoredTripBoundaryTransit(
                id=uuid4(),
                plan_id=existing_plan.id,
                boundary_key=bt.boundary_transit_id,
                boundary_kind=bt.boundary_kind,
                from_location_code=bt.from_location_code,
                to_location_code=bt.to_location_code,
                leg_key=bt.leg_id,
                status=bt.status,
                options=(
                    existing_bt_by_kind[bt.boundary_kind].options
                    if bt.boundary_kind in existing_bt_by_kind
                    else ()
                ),
                selected_option_id=(
                    existing_bt_by_kind[bt.boundary_kind].selected_option_id
                    if bt.boundary_kind in existing_bt_by_kind
                    else None
                ),
                departure_day=bt.departure_day,
            )
            for bt in rebuilt_domain_bts
        )
    else:
        same_segment_prev = None if segment_changed else prev_bt
        next_options = (
            transit_options_from_json(list(canonical_payload["options"]))
            if "options" in provided
            else (same_segment_prev.options if same_segment_prev is not None else ())
        )
        next_selected = (
            cast(str | None, canonical_payload["selected_option_id"])
            if "selected_option_id" in provided
            else (same_segment_prev.selected_option_id if same_segment_prev is not None else None)
        )
        if next_selected is not None and not any(
            o.option_id == next_selected for o in next_options
        ):
            raise _val_err(
                "body.payload.selected_option_id",
                "value_error",
                "selected_option_id must reference an option in options.",
                blocking_reasons=["SELECTED_OPTION_NOT_FOUND"],
            )
        next_status = (
            cast(TransitStatus, canonical_payload["status"])
            if "status" in provided
            else (
                "SPECIFIED"
                if (next_selected is not None or len(next_options) > 0)
                else target_dom_bt.status
            )
        )
        next_dep_day = (
            canonical_payload["departure_day"]
            if "departure_day" in provided
            else target_dom_bt.departure_day
        )
        stored_bts_list: list[StoredTripBoundaryTransit] = []
        for bt in rebuilt_domain_bts:
            if bt.boundary_kind == b_kind:
                stored_bts_list.append(
                    StoredTripBoundaryTransit(
                        id=uuid4(),
                        plan_id=existing_plan.id,
                        boundary_key=bt.boundary_transit_id,
                        boundary_kind=bt.boundary_kind,
                        from_location_code=bt.from_location_code,
                        to_location_code=bt.to_location_code,
                        leg_key=bt.leg_id,
                        status=next_status,
                        options=next_options,
                        selected_option_id=next_selected,
                        departure_day=next_dep_day,
                    )
                )
            else:
                other_prev = existing_bt_by_kind.get(bt.boundary_kind)
                stored_bts_list.append(
                    StoredTripBoundaryTransit(
                        id=uuid4(),
                        plan_id=existing_plan.id,
                        boundary_key=bt.boundary_transit_id,
                        boundary_kind=bt.boundary_kind,
                        from_location_code=bt.from_location_code,
                        to_location_code=bt.to_location_code,
                        leg_key=bt.leg_id,
                        status=bt.status,
                        options=other_prev.options if other_prev is not None else (),
                        selected_option_id=(
                            other_prev.selected_option_id if other_prev is not None else None
                        ),
                        departure_day=bt.departure_day,
                    )
                )
        stored_bts = tuple(stored_bts_list)

    next_plan_rev = existing_plan.plan_revision + 1
    candidate_plan = replace(
        existing_plan,
        plan_revision=next_plan_rev,
        plan_revision_id=f"{existing_plan.id}-rev-{next_plan_rev}",
        start_boundary=next_start_b,
        end_boundary=next_end_b,
        legs=tuple(replace(leg, id=uuid4()) for leg in existing_plan.legs),
        inter_leg_transits=tuple(
            replace(tr, id=uuid4()) for tr in existing_plan.inter_leg_transits
        ),
        boundary_transits=stored_bts,
        day_trips=tuple(replace(dt, id=uuid4()) for dt in existing_plan.day_trips),
        updated_at=now,
    )
    try:
        assert_plan_invariants(candidate_plan.to_domain(trip_state=trip_state))
    except RouteInvariantError as exc:
        raise _val_err(
            "body.payload",
            "value_error",
            exc.message,
            blocking_reasons=[exc.code],
        ) from exc

    bt_plan_diff = await domain_uow.itinerary.upsert_plan_snapshot_with_diff(
        candidate_plan, retired_at=now
    )
    saved_plan = bt_plan_diff.plan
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
    affected = [
        AffectedEntityAck(
            entity_type="trip_plan",
            entity_id=saved_plan.id,
            scope_id=trip.scope_id,
            committed_version=saved_plan.plan_revision,
            change_seq=plan_ch.change_seq,
            deleted_at=None,
            snapshot=plan_dto,
        )
    ]
    await emit_plan_diff_sync_changes(
        domain_uow,
        trip=trip,
        diff=bt_plan_diff,
        operation_id=operation_id,
        now=now,
        sync_protocol_version=sync_protocol_version,
        affected=affected,
    )

    if existing_budget is not None:
        resulting_bt = next(
            (bt for bt in saved_plan.boundary_transits if bt.boundary_kind == b_kind),
            None,
        )
        selected_bt_opt: TransitOption | None = None
        if resulting_bt is not None and resulting_bt.selected_option_id is not None:
            selected_bt_opt = next(
                (o for o in resulting_bt.options if o.option_id == resulting_bt.selected_option_id),
                None,
            )
        bt_pricing = _resolve_transit_option_pricing(
            selected_opt=selected_bt_opt,
            explicit_minor=None,
            explicit_minor_provided=False,
            expected_travelers=existing_plan.expected_travelers,
            included_in_main_ticket=(
                selected_bt_opt.included_in_main_ticket if selected_bt_opt is not None else False
            ),
        )
        bt_est_key = f"__agg_boundary_{b_kind.lower()}"
        bt_source_ref = f"boundary:{b_kind}"
        prior_bt_items = [
            it for it in existing_budget.estimates if it.is_active and it.estimate_key == bt_est_key
        ]
        prior_bt_sig = [
            (
                it.converted_trip_minor,
                it.included_in_main_ticket,
                it.unit_basis,
                it.unit_amount_minor,
                it.vehicle_capacity,
            )
            for it in prior_bt_items
        ]
        desired_bt_sig = (
            [
                (
                    0
                    if bt_pricing.included_in_main_ticket
                    else (bt_pricing.group_total_minor or 0),
                    bt_pricing.included_in_main_ticket,
                    bt_pricing.unit_basis,
                    bt_pricing.unit_amount_minor,
                    bt_pricing.vehicle_capacity,
                )
            ]
            if (bt_pricing.group_total_minor is not None or bt_pricing.included_in_main_ticket)
            else []
        )
        if prior_bt_sig != desired_bt_sig:
            identity_fx = await _ensure_identity_fx_snapshot(domain_uow, trip=trip, now=now)
            kept_est = [
                replace(it, id=uuid4(), updated_at=now)
                for it in existing_budget.estimates
                if it.estimate_key != bt_est_key
            ]
            if bt_pricing.group_total_minor is not None or bt_pricing.included_in_main_ticket:
                amt = (
                    0 if bt_pricing.included_in_main_ticket else (bt_pricing.group_total_minor or 0)
                )
                kept_est.append(
                    StoredBudgetEstimateItem(
                        id=uuid4(),
                        budget_state_id=existing_budget.id,
                        trip_id=trip.id,
                        scope_id=trip.scope_id,
                        owner_account_id=trip.owner_account_id,
                        estimate_key=bt_est_key,
                        level="TRIP_LEVEL",
                        source_ref_id=bt_source_ref,
                        category="MAIN_TICKET",
                        unit_basis=bt_pricing.unit_basis,
                        unit_amount_minor=bt_pricing.unit_amount_minor,
                        days_applied=1,
                        nights_applied=0,
                        room_capacity=2,
                        vehicle_capacity=bt_pricing.vehicle_capacity,
                        trips_count=1,
                        source_amount_minor=amt,
                        source_currency=trip.base_currency,
                        converted_trip_minor=amt,
                        trip_currency=trip.base_currency,
                        currency_registry_version=trip.currency_registry_version,
                        fx_snapshot_id=identity_fx.id,
                        fx_snapshot=identity_fx,
                        included_in_main_ticket=bt_pricing.included_in_main_ticket,
                        country_code=None,
                        is_reentry_surcharge=False,
                        is_active=True,
                        notes="",
                        created_at=now,
                        updated_at=now,
                    )
                )
            forecast_total = sum(
                it.converted_trip_minor
                for it in kept_est
                if it.is_active and not it.included_in_main_ticket
            )
            next_frev = existing_budget.forecast_revision + 1
            await domain_uow.finance.replace_budget_estimates(
                budget_state_id=existing_budget.id,
                items=kept_est,
                retired_at=now,
            )
            await domain_uow.finance.append_forecast_revision(
                StoredForecastRevisionSnapshot(
                    id=uuid4(),
                    budget_state_id=existing_budget.id,
                    trip_id=trip.id,
                    scope_id=trip.scope_id,
                    owner_account_id=trip.owner_account_id,
                    revision=next_frev,
                    recorded_at_utc=now,
                    reason="BOUNDARY_TRANSIT_SELECTED",
                    forecast_total_minor=forecast_total,
                    unbooked_estimates_minor=forecast_total,
                    confirmed_bookings_minor=0,
                    created_at=now,
                )
            )
            saved_budget = await domain_uow.finance.update_budget_state(
                replace(
                    existing_budget,
                    forecast_revision=next_frev,
                    version=existing_budget.version + 1,
                    updated_at=now,
                )
            )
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
        action="plan.boundary_transit.set",
        target_type="trip_plan",
        target_id=str(saved_plan.id),
        before_version=existing_plan.plan_revision,
        after_version=saved_plan.plan_revision,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"device_id": device_id, "boundary_kind": b_kind},
    )
    return _build_idempotent_output(
        operation_id=operation_id,
        primary_entity_type="trip_plan",
        primary_entity_id=saved_plan.id,
        trip=trip,
        primary_version=saved_plan.plan_revision,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )
