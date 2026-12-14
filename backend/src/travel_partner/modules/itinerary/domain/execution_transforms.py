"""Pure-Python two-phase Preview -> Apply execution transforms (R1.2-B1).

Implements:
- `preview_ripple_shift` / `apply_ripple_shift` (`BR-06.4`, `AC-06.1`)
- `preview_disruption_recovery` / `apply_disruption_recovery` (`BR-04.13`, `BR-06.8`, `EC-06.3/5`)
- `preview_transport_switch` / `apply_transport_switch` (`BR-06.5`, `EC-06.4`, `EC-04.6`, `AC-06.2`)

Strictly pure: zero I/O, zero ambient clock, zero mutation of inputs, RFC 8785 JCS
`preview_input_hash` binding every behavior-relevant input under `execution-rules/v1`,
and explicit `ProposedDomainEffect` outputs for B2 transactional orchestration.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from travel_partner.modules.finance.domain.money import FxRateSnapshot
from travel_partner.modules.itinerary.domain.execution_conflicts import (
    ExecutionDiagnostic,
    ResolvedExecutionItem,
    ScheduleConflictEvaluation,
    ScheduleConflictFinding,
    evaluate_schedule_conflicts,
    make_conflict_finding,
    resolve_execution_item,
)
from travel_partner.modules.itinerary.domain.execution_types import (
    EXECUTION_RULE_SET_VERSION,
    MAX_RIPPLE_DELTA_MINUTES,
    SELF_DRIVE_MODES,
    VALID_AMBIGUOUS_POLICIES,
    VALID_DISRUPTION_ACTIONS,
    VALID_DISRUPTION_TRIGGERS,
    VALID_NONEXISTENT_POLICIES,
    VALID_RIPPLE_ACTIONS,
    VALID_TRANSPORT_MODES,
    BackupAnchorSource,
    BackupCandidate,
    BookingSnapshot,
    DisruptionItemActionKind,
    DisruptionTrigger,
    DomainEffectKind,
    ExecutionDomainError,
    ExecutionOperationKind,
    ExecutionScheduleContext,
    ExecutionScheduleItem,
    GeoPoint,
    LegExecutionContext,
    LocalTimeResolutionChoice,
    PlaceAvailability,
    RippleItemActionKind,
    SourceRevisions,
    TransportMode,
    TravelEstimate,
    convert_minor_to_trip_currency,
    hash_canonical_payload,
    parse_exact_minor_int,
    parse_iso_date_strict,
    parse_local_time_strict,
    parse_utc_instant_strict,
    require_enum,
    require_non_empty_id,
    require_strict_bool,
    require_strict_int,
    round_non_negative_meters,
    serialize_fx_snapshot,
    validate_execution_context,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousPolicy,
    NonexistentPolicy,
    TzProvider,
    format_utc_iso,
    probe_local_time,
    resolve_local_time,
)
from travel_partner.modules.places.domain.deduplication import haversine_distance_meters

# ---------------------------------------------------------------------------
# Shared Output & Effect Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProposedDomainEffect:
    """Explicit non-executing domain effect returned by Apply for B2 persistence/audit."""

    effect_type: DomainEffectKind
    target_id: str
    reason_code: str
    details: tuple[tuple[str, Any], ...] = ()

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "details": {k: v for k, v in sorted(self.details)},
            "effect_type": self.effect_type,
            "reason_code": self.reason_code,
            "target_id": self.target_id,
        }


def _sort_effects(effects: list[ProposedDomainEffect]) -> tuple[ProposedDomainEffect, ...]:
    return tuple(sorted(effects, key=lambda e: (e.effect_type, e.target_id, e.reason_code)))


@dataclass(frozen=True, slots=True)
class ShiftedItemDelta:
    """Before/after temporal summary for an item moved or shortened in preview."""

    item_id: str
    original_local_date: str | None
    original_local_time: str | None
    new_local_date: str | None
    new_local_time: str | None
    original_duration_minutes: int
    new_duration_minutes: int
    action_applied: str

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "action_applied": self.action_applied,
            "item_id": self.item_id,
            "new_duration_minutes": self.new_duration_minutes,
            "new_local_date": self.new_local_date,
            "new_local_time": self.new_local_time,
            "original_duration_minutes": self.original_duration_minutes,
            "original_local_date": self.original_local_date,
            "original_local_time": self.original_local_time,
        }


@dataclass(frozen=True, slots=True)
class ExecutionApplyResult:
    """Immutable Phase-2 output: brand-new validated context + preview + proposed effects."""

    updated_context: ExecutionScheduleContext
    preview_input_hash: str
    rule_set_version: str
    operation: ExecutionOperationKind
    proposed_effects: tuple[ProposedDomainEffect, ...]
    resulting_conflicts: ScheduleConflictEvaluation


# ---------------------------------------------------------------------------
# Shared Internal Helpers (DST Shifting, Protection, Revalidation)
# ---------------------------------------------------------------------------


def _serialize_dst_resolutions(
    resolutions: Mapping[str, LocalTimeResolutionChoice],
) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for item_id in sorted(resolutions.keys()):
        choice = resolutions[item_id]
        require_non_empty_id(item_id, "dst_resolutions.key")
        require_enum(choice.ambiguous_policy, VALID_AMBIGUOUS_POLICIES, "ambiguous_policy")
        require_enum(choice.nonexistent_policy, VALID_NONEXISTENT_POLICIES, "nonexistent_policy")
        out[item_id] = {
            "ambiguous_policy": choice.ambiguous_policy,
            "nonexistent_policy": choice.nonexistent_policy,
        }
    return out


def _shift_fixed_local_item(
    item: ExecutionScheduleItem,
    *,
    delta_minutes: int,
    new_duration_minutes: int,
    dst_choice: LocalTimeResolutionChoice,
    tzdb_version: str,
    tz_provider: TzProvider,
) -> tuple[ExecutionScheduleItem | None, ScheduleConflictFinding | None, str | None]:
    """Shift a FIXED_LOCAL item by `delta_minutes`, failing closed on unresolved DST."""
    if item.local_date is None or item.local_time is None:
        raise ExecutionDomainError(
            "INVALID_TIME_VALUE", f"FIXED_LOCAL item {item.item_id} missing local date/time."
        )
    orig_date = parse_iso_date_strict(item.local_date, "item.local_date")
    orig_time, _ = parse_local_time_strict(item.local_time, "item.local_time")
    orig_cand = resolve_local_time(
        orig_date,
        orig_time,
        item.iana_timezone,
        ambiguous_policy=item.ambiguous_policy,
        nonexistent_policy=item.nonexistent_policy,
        tz_provider=tz_provider,
    )
    tz = tz_provider.get_tzinfo(item.iana_timezone)
    orig_end_local = (orig_cand.utc_instant + timedelta(minutes=item.duration_minutes)).astimezone(
        tz
    )
    orig_ended_same_day = orig_end_local.date() == orig_cand.local_date

    target_naive = datetime.combine(orig_date, orig_time) + timedelta(minutes=delta_minutes)
    target_date = target_naive.date()
    target_time = target_naive.time()

    probe = probe_local_time(target_date, target_time, item.iana_timezone, tz_provider=tz_provider)
    eff_ambig: AmbiguousPolicy = item.ambiguous_policy
    eff_nonex: NonexistentPolicy = item.nonexistent_policy
    if probe.status == "AMBIGUOUS_LOCAL_TIME":
        if dst_choice.ambiguous_policy == "REJECT":
            return None, None, "AMBIGUOUS_LOCAL_TIME"
        resolved = resolve_local_time(
            target_date,
            target_time,
            item.iana_timezone,
            ambiguous_policy=dst_choice.ambiguous_policy,
            tz_provider=tz_provider,
        )
        eff_ambig = dst_choice.ambiguous_policy
    elif probe.status == "NONEXISTENT_LOCAL_TIME":
        if dst_choice.nonexistent_policy == "REJECT":
            return None, None, "NONEXISTENT_LOCAL_TIME"
        resolved = resolve_local_time(
            target_date,
            target_time,
            item.iana_timezone,
            nonexistent_policy=dst_choice.nonexistent_policy,
            tz_provider=tz_provider,
        )
        eff_nonex = dst_choice.nonexistent_policy
    else:
        resolved = probe.candidates[0]

    shifted_end_utc = resolved.utc_instant + timedelta(minutes=new_duration_minutes)
    shifted_end_local = shifted_end_utc.astimezone(tz)
    overflow_finding: ScheduleConflictFinding | None = None
    if orig_ended_same_day and (
        resolved.local_date != orig_date or shifted_end_local.date() != orig_date
    ):
        overflow_finding = make_conflict_finding(
            code="DAY_BOUNDARY_OVERFLOW",
            severity="RED",
            affected_item_ids=(item.item_id,),
            scope_key=f"overflow:{item.item_id}:{orig_date.isoformat()}",
            material_inputs={
                "new_end_local_date": shifted_end_local.date().isoformat(),
                "new_local_date": resolved.local_date.isoformat(),
                "new_start_utc": format_utc_iso(resolved.utc_instant),
                "original_local_date": orig_date.isoformat(),
            },
            details={
                "new_end_local_date": shifted_end_local.date().isoformat(),
                "new_local_date": resolved.local_date.isoformat(),
                "original_local_date": orig_date.isoformat(),
            },
        )

    updated_item = replace(
        item,
        local_date=resolved.local_date.isoformat(),
        local_time=resolved.local_time.strftime("%H:%M:%S"),
        duration_minutes=new_duration_minutes,
        ambiguous_policy=eff_ambig,
        nonexistent_policy=eff_nonex,
        fold=resolved.fold,
        offset_at_confirmation_seconds=resolved.offset_seconds,
        tzdb_version=tzdb_version,
    )
    return updated_item, overflow_finding, None


def _shift_relative_day_item(
    item: ExecutionScheduleItem,
    *,
    delta_minutes: int,
    new_duration_minutes: int,
) -> tuple[ExecutionScheduleItem | None, ScheduleConflictFinding | None, bool]:
    """Shift a RELATIVE_DAY item in pure local seconds without fabricating UTC or clamping.

    If the shifted start falls outside `[00:00:00, 23:59:59]` on the relative day, fail closed
    (`updated_item=None`, `unrepresentable_start=True`) rather than silently clamping the shift.
    """
    if item.local_time is None:
        raise ExecutionDomainError(
            "RELATIVE_DAY_UNMATERIALIZED",
            f"RELATIVE_DAY item {item.item_id} has no local_time to shift.",
        )
    orig_t, _ = parse_local_time_strict(item.local_time, "item.local_time")
    orig_start_sec = orig_t.hour * 3600 + orig_t.minute * 60 + orig_t.second
    orig_end_sec = orig_start_sec + item.duration_minutes * 60
    orig_ended_same_day = orig_end_sec <= 86400
    new_start_sec = orig_start_sec + delta_minutes * 60
    new_end_sec = new_start_sec + new_duration_minutes * 60
    new_start_min = orig_t.hour * 60 + orig_t.minute + delta_minutes
    new_end_min = new_start_min + new_duration_minutes

    unrepresentable_start = new_start_sec < 0 or new_start_sec >= 86400
    newly_introduced_end_overflow = orig_ended_same_day and new_end_sec > 86400
    overflow_finding: ScheduleConflictFinding | None = None
    if unrepresentable_start or newly_introduced_end_overflow:
        overflow_finding = make_conflict_finding(
            code="DAY_BOUNDARY_OVERFLOW",
            severity="RED",
            affected_item_ids=(item.item_id,),
            scope_key=f"overflow_rel:{item.item_id}:{item.day_index}",
            material_inputs={
                "day_index": item.day_index,
                "new_end_minute": new_end_min,
                "new_start_minute": new_start_min,
                "requested_delta_minutes": delta_minutes,
                "unrepresentable_relative_start": unrepresentable_start,
            },
            details={
                "day_index": item.day_index,
                "new_end_minute": new_end_min,
                "new_start_minute": new_start_min,
                "requested_delta_minutes": delta_minutes,
                "unrepresentable_relative_start": unrepresentable_start,
            },
        )
    if unrepresentable_start:
        return None, overflow_finding, True

    hh, rem = divmod(new_start_sec, 3600)
    mm, ss = divmod(rem, 60)
    updated_item = replace(
        item,
        local_time=f"{hh:02d}:{mm:02d}:{ss:02d}",
        duration_minutes=new_duration_minutes,
    )
    return updated_item, overflow_finding, False


def _is_protected_item(item: ExecutionScheduleItem) -> bool:
    return (
        item.fixity in ("PINNED", "HARD_BOOKING")
        or item.time_basis == "FIXED_INSTANT"
        or item.execution_status == "DONE"
    )


def _validate_preview_envelope(
    *,
    expected_operation: ExecutionOperationKind,
    context: ExecutionScheduleContext,
    preview_operation: ExecutionOperationKind,
    preview_rule_set_version: str,
    preview_trip_id: str,
    preview_plan_id: str,
    preview_source_revisions: SourceRevisions,
    preview_input_hash: str,
    fresh_input_hash: str,
) -> None:
    if preview_rule_set_version != EXECUTION_RULE_SET_VERSION:
        raise ExecutionDomainError(
            "INVALID_RULE_SET_VERSION",
            f"Unsupported rule_set_version: {preview_rule_set_version!r}.",
        )
    if (
        preview_operation != expected_operation
        or preview_trip_id != context.trip_id
        or preview_plan_id != context.plan_id
    ):
        raise ExecutionDomainError(
            "PREVIEW_SCOPE_MISMATCH",
            "Preview does not match operation, trip_id, or plan_id.",
        )
    if preview_source_revisions.to_canonical_dict() != context.source_revisions.to_canonical_dict():
        raise ExecutionDomainError(
            "STALE_PREVIEW_REVISION",
            "Source revisions changed since preview was generated.",
        )
    if fresh_input_hash != preview_input_hash:
        raise ExecutionDomainError(
            "PREVIEW_HASH_MISMATCH",
            "Canonical preview_input_hash does not match current inputs.",
        )


# ---------------------------------------------------------------------------
# 1. Ripple Shift (`BR-06.4`, `AC-06.1`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RippleItemDecision:
    """Explicit user choice for an impacted flexible item in Ripple Shift."""

    action: RippleItemActionKind
    new_duration_minutes: int | None = None
    return_to_backup: bool = True

    def __post_init__(self) -> None:
        require_enum(self.action, VALID_RIPPLE_ACTIONS, "RippleItemDecision.action")
        require_strict_bool(self.return_to_backup, "INVALID_DECISION", "return_to_backup")
        if self.action == "SHORTEN":
            if self.new_duration_minutes is None:
                raise ExecutionDomainError(
                    "INVALID_DECISION", "SHORTEN requires new_duration_minutes."
                )
            d = require_strict_int(
                self.new_duration_minutes, "INVALID_DECISION", "new_duration_minutes"
            )
            if d <= 0:
                raise ExecutionDomainError(
                    "INVALID_DECISION", "SHORTEN new_duration_minutes must be > 0."
                )
        elif self.new_duration_minutes is not None:
            raise ExecutionDomainError(
                "INVALID_DECISION", "new_duration_minutes is only valid for SHORTEN."
            )

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "new_duration_minutes": self.new_duration_minutes,
            "return_to_backup": self.return_to_backup,
        }


@dataclass(frozen=True, slots=True)
class RippleShiftDecisions:
    item_actions: Mapping[str, RippleItemDecision]

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "item_actions": {
                k: self.item_actions[k].to_canonical_dict()
                for k in sorted(self.item_actions.keys())
            }
        }


@dataclass(frozen=True, slots=True)
class RippleShiftRequest:
    anchor_item_id: str
    delta_minutes: int
    scope_leg_id: str
    scope_day_index: int
    scope_day_trip_id: str | None = None
    cutoff_utc: str | None = None
    dst_resolutions: Mapping[str, LocalTimeResolutionChoice] | None = None
    decisions: RippleShiftDecisions | None = None

    def to_canonical_dict(self) -> dict[str, Any]:
        norm_cutoff = (
            parse_utc_instant_strict(self.cutoff_utc, "cutoff_utc")[1]
            if self.cutoff_utc is not None
            else None
        )
        return {
            "anchor_item_id": self.anchor_item_id,
            "cutoff_utc": norm_cutoff,
            "decisions": (
                self.decisions.to_canonical_dict()
                if self.decisions is not None
                else {"item_actions": {}}
            ),
            "delta_minutes": self.delta_minutes,
            "dst_resolutions": _serialize_dst_resolutions(self.dst_resolutions or {}),
            "scope_day_index": self.scope_day_index,
            "scope_day_trip_id": self.scope_day_trip_id,
            "scope_leg_id": self.scope_leg_id,
        }


@dataclass(frozen=True, slots=True)
class RippleShiftPreview:
    operation: ExecutionOperationKind
    rule_set_version: str
    tzdb_version: str
    trip_id: str
    plan_id: str
    source_revisions: SourceRevisions
    preview_input_hash: str
    is_noop: bool
    can_apply: bool
    blocking_reason_codes: tuple[str, ...]
    shifted_items: tuple[ShiftedItemDelta, ...]
    protected_item_ids: tuple[str, ...]
    unresolved_dst_item_ids: tuple[str, ...]
    resulting_conflicts: ScheduleConflictEvaluation
    proposed_effects: tuple[ProposedDomainEffect, ...]
    diagnostics: tuple[ExecutionDiagnostic, ...]

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "blocking_reason_codes": list(self.blocking_reason_codes),
            "can_apply": self.can_apply,
            "diagnostics": [d.to_canonical_dict() for d in self.diagnostics],
            "is_noop": self.is_noop,
            "operation": self.operation,
            "plan_id": self.plan_id,
            "preview_input_hash": self.preview_input_hash,
            "proposed_effects": [e.to_canonical_dict() for e in self.proposed_effects],
            "protected_item_ids": list(self.protected_item_ids),
            "resulting_conflicts": self.resulting_conflicts.to_canonical_dict(),
            "rule_set_version": self.rule_set_version,
            "shifted_items": [s.to_canonical_dict() for s in self.shifted_items],
            "source_revisions": self.source_revisions.to_canonical_dict(),
            "trip_id": self.trip_id,
            "tzdb_version": self.tzdb_version,
            "unresolved_dst_item_ids": list(self.unresolved_dst_item_ids),
        }


def _compute_ripple_state(
    context: ExecutionScheduleContext,
    request: RippleShiftRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[RippleShiftPreview, ExecutionScheduleContext]:
    tzdb_version = validate_execution_context(context, tz_provider=tz_provider)

    require_non_empty_id(request.anchor_item_id, "request.anchor_item_id")
    require_non_empty_id(request.scope_leg_id, "request.scope_leg_id")
    delta = require_strict_int(request.delta_minutes, "INVALID_RIPPLE_DELTA", "delta_minutes")
    if abs(delta) > MAX_RIPPLE_DELTA_MINUTES:
        raise ExecutionDomainError(
            "INVALID_RIPPLE_DELTA",
            f"delta_minutes must be within "
            f"[-{MAX_RIPPLE_DELTA_MINUTES}, {MAX_RIPPLE_DELTA_MINUTES}].",
        )
    scope_day = require_strict_int(request.scope_day_index, "INVALID_TIME_VALUE", "scope_day_index")
    cutoff_dt = (
        parse_utc_instant_strict(request.cutoff_utc, "cutoff_utc")[0]
        if request.cutoff_utc is not None
        else None
    )

    leg_by_id = {lg.leg_id: lg for lg in context.legs}
    scope_leg = leg_by_id.get(request.scope_leg_id)
    if scope_leg is None or not (scope_leg.start_day <= scope_day <= scope_leg.end_day):
        raise ExecutionDomainError(
            "CROSS_SCOPE_REFERENCE",
            f"Scope ({request.scope_leg_id}, day {scope_day}) is outside trip legs.",
        )
    if request.scope_day_trip_id is not None and (
        request.scope_day_trip_id not in scope_leg.day_trip_ids
    ):
        raise ExecutionDomainError(
            "CROSS_SCOPE_REFERENCE",
            f"scope_day_trip_id={request.scope_day_trip_id} does not belong to "
            f"leg {scope_leg.leg_id}.",
        )

    item_by_id = {it.item_id: it for it in context.items}
    anchor = item_by_id.get(request.anchor_item_id)
    if anchor is None:
        raise ExecutionDomainError(
            "CROSS_SCOPE_REFERENCE", f"Unknown anchor_item_id: {request.anchor_item_id}."
        )
    if (
        anchor.leg_id != request.scope_leg_id
        or anchor.day_index != scope_day
        or (
            request.scope_day_trip_id is not None
            and anchor.day_trip_id != request.scope_day_trip_id
        )
    ):
        raise ExecutionDomainError(
            "CROSS_SCOPE_REFERENCE",
            f"Anchor item {anchor.item_id} is outside requested Ripple scope.",
        )

    booking_by_id = {bk.booking_id: bk for bk in context.bookings}
    resolved_by_id: dict[str, ResolvedExecutionItem] = {
        it.item_id: resolve_execution_item(it, booking_by_id=booking_by_id, tz_provider=tz_provider)
        for it in context.items
    }
    anchor_res = resolved_by_id[anchor.item_id]
    if anchor.time_basis == "RELATIVE_DAY" and anchor_res.local_start_minute is None:
        raise ExecutionDomainError(
            "RELATIVE_DAY_UNMATERIALIZED",
            f"Anchor RELATIVE_DAY item {anchor.item_id} has no local_time.",
        )

    dst_map = dict(request.dst_resolutions or {})
    actions = dict(request.decisions.item_actions) if request.decisions is not None else {}

    def _in_scope(it: ExecutionScheduleItem) -> bool:
        return (
            it.leg_id == request.scope_leg_id
            and it.day_index == scope_day
            and (request.scope_day_trip_id is None or it.day_trip_id == request.scope_day_trip_id)
        )

    def _is_after_or_at_anchor(res: ResolvedExecutionItem) -> bool:
        if anchor_res.start_utc is not None and res.start_utc is not None:
            return res.start_utc >= anchor_res.start_utc
        if anchor_res.local_start_second is not None and res.local_start_second is not None:
            return res.local_start_second >= anchor_res.local_start_second
        return False

    eligible_ids: set[str] = set()
    protected_ids: list[str] = []
    for it in context.items:
        if not _in_scope(it):
            continue
        res = resolved_by_id[it.item_id]
        is_past = cutoff_dt is not None and res.start_utc is not None and res.start_utc < cutoff_dt
        if _is_protected_item(it) or is_past:
            protected_ids.append(it.item_id)
            continue
        if (
            it.schedule_status in ("SCHEDULED", "NEEDS_REVIEW")
            and it.execution_status == "PLANNED"
            and it.fixity == "FLEXIBLE"
            and it.time_basis != "FIXED_INSTANT"
            and _is_after_or_at_anchor(res)
        ):
            eligible_ids.add(it.item_id)

    # Validate explicit decisions fail-closed (never allow mutating protected/foreign items!)
    for act_item_id, dec in actions.items():
        target = item_by_id.get(act_item_id)
        if target is None:
            raise ExecutionDomainError(
                "INVALID_DECISION", f"Decision targets unknown item_id: {act_item_id}."
            )
        if not _in_scope(target):
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE", f"Decision targets out-of-scope item: {act_item_id}."
            )
        if _is_protected_item(target) or act_item_id not in eligible_ids:
            raise ExecutionDomainError(
                "PROTECTED_ITEM_MUTATION_FORBIDDEN",
                f"Cannot apply Ripple decision to protected or ineligible item: {act_item_id}.",
            )
        if dec.action == "SHORTEN" and (
            dec.new_duration_minutes is None or dec.new_duration_minutes >= target.duration_minutes
        ):
            raise ExecutionDomainError(
                "INVALID_DECISION",
                f"SHORTEN duration for {act_item_id} must be strictly less than "
                f"{target.duration_minutes}.",
            )

    preview_hash = hash_canonical_payload(
        {
            "context": context.to_canonical_dict(tzdb_version=tzdb_version),
            "operation": "RIPPLE_SHIFT",
            "request": request.to_canonical_dict(),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }
    )

    # Safe no-op path
    if (delta == 0 and not actions) or (not eligible_ids and not actions):
        baseline_conflicts = evaluate_schedule_conflicts(context, tz_provider=tz_provider)
        preview = RippleShiftPreview(
            operation="RIPPLE_SHIFT",
            rule_set_version=EXECUTION_RULE_SET_VERSION,
            tzdb_version=tzdb_version,
            trip_id=context.trip_id,
            plan_id=context.plan_id,
            source_revisions=context.source_revisions,
            preview_input_hash=preview_hash,
            is_noop=True,
            can_apply=True,
            blocking_reason_codes=(),
            shifted_items=(),
            protected_item_ids=tuple(sorted(protected_ids)),
            unresolved_dst_item_ids=(),
            resulting_conflicts=baseline_conflicts,
            proposed_effects=(),
            diagnostics=(),
        )
        return preview, context

    updated_items: list[ExecutionScheduleItem] = []
    shifted_deltas: list[ShiftedItemDelta] = []
    extra_red: list[ScheduleConflictFinding] = []
    unresolved_dst: list[str] = []
    unrepresentable_relative: list[str] = []
    effects: list[ProposedDomainEffect] = []
    extra_diags: list[ExecutionDiagnostic] = []
    keep_needs_review_ids: set[str] = set()

    for it in context.items:
        if it.item_id not in eligible_ids:
            updated_items.append(it)
            continue

        item_dec = actions.get(it.item_id)
        if item_dec is not None and item_dec.action == "SKIP_TO_BACKUP":
            skipped_item = replace(
                it,
                execution_status="SKIPPED",
                schedule_status="UNSCHEDULED",
            )
            updated_items.append(skipped_item)
            shifted_deltas.append(
                ShiftedItemDelta(
                    item_id=it.item_id,
                    original_local_date=it.local_date,
                    original_local_time=(
                        parse_local_time_strict(it.local_time, "local_time")[1]
                        if it.local_time is not None
                        else None
                    ),
                    new_local_date=None,
                    new_local_time=None,
                    original_duration_minutes=it.duration_minutes,
                    new_duration_minutes=0,
                    action_applied="SKIP_TO_BACKUP",
                )
            )
            if item_dec.return_to_backup and it.place_id is not None:
                effects.append(
                    ProposedDomainEffect(
                        effect_type="BACKUP_RETURN",
                        target_id=it.place_id,
                        reason_code="RIPPLE_SHIFT_SKIPPED",
                        details=(
                            ("day_trip_id", it.day_trip_id),
                            ("item_id", it.item_id),
                            ("leg_id", it.leg_id),
                            ("place_id", it.place_id),
                        ),
                    )
                )
            continue

        new_dur = (
            item_dec.new_duration_minutes
            if (
                item_dec is not None
                and item_dec.action == "SHORTEN"
                and item_dec.new_duration_minutes is not None
            )
            else it.duration_minutes
        )
        action_label = item_dec.action if item_dec is not None else "SHIFT"

        if it.time_basis == "FIXED_LOCAL":
            dst_choice = dst_map.get(it.item_id, LocalTimeResolutionChoice())
            shifted_it, overflow_finding, dst_err = _shift_fixed_local_item(
                it,
                delta_minutes=delta,
                new_duration_minutes=new_dur,
                dst_choice=dst_choice,
                tzdb_version=tzdb_version,
                tz_provider=tz_provider,
            )
            if dst_err is not None or shifted_it is None:
                unresolved_dst.append(it.item_id)
                extra_diags.append(
                    ExecutionDiagnostic(
                        code="UNRESOLVED_DST_TIME",
                        affected_item_ids=(it.item_id,),
                        detail_key=f"dst:{it.item_id}:{dst_err}",
                        details=(("dst_status", dst_err), ("item_id", it.item_id)),
                    )
                )
                updated_items.append(it)
                continue
            if overflow_finding is not None:
                extra_red.append(overflow_finding)
        else:
            shifted_rel, overflow_finding, unrep_start = _shift_relative_day_item(
                it, delta_minutes=delta, new_duration_minutes=new_dur
            )
            if overflow_finding is not None:
                extra_red.append(overflow_finding)
            if unrep_start or shifted_rel is None:
                unrepresentable_relative.append(it.item_id)
                extra_diags.append(
                    ExecutionDiagnostic(
                        code="UNREPRESENTABLE_RELATIVE_DAY_START",
                        affected_item_ids=(it.item_id,),
                        detail_key=f"rel_overflow:{it.item_id}:{it.day_index}",
                        details=(
                            ("day_index", it.day_index),
                            ("item_id", it.item_id),
                            ("requested_delta_minutes", delta),
                        ),
                    )
                )
                updated_items.append(it)
                continue
            shifted_it = shifted_rel

        if item_dec is not None and item_dec.action == "KEEP_NEEDS_REVIEW":
            shifted_it = replace(shifted_it, schedule_status="NEEDS_REVIEW")
            keep_needs_review_ids.add(it.item_id)

        updated_items.append(shifted_it)
        shifted_deltas.append(
            ShiftedItemDelta(
                item_id=it.item_id,
                original_local_date=it.local_date,
                original_local_time=(
                    parse_local_time_strict(it.local_time, "local_time")[1]
                    if it.local_time is not None
                    else None
                ),
                new_local_date=shifted_it.local_date,
                new_local_time=shifted_it.local_time,
                original_duration_minutes=it.duration_minutes,
                new_duration_minutes=shifted_it.duration_minutes,
                action_applied=action_label,
            )
        )

    proposed_ctx = replace(context, items=tuple(updated_items))
    resulting_conflicts = evaluate_schedule_conflicts(
        proposed_ctx,
        tz_provider=tz_provider,
        extra_red_findings=tuple(extra_red),
    )

    blocking_codes: list[str] = []
    if unresolved_dst:
        blocking_codes.append("UNRESOLVED_DST_TIME")
    if unrepresentable_relative:
        blocking_codes.append("UNREPRESENTABLE_RELATIVE_DAY_START")

    # Red errors touching an eligible/shifted item block apply unless kept in Needs Review.
    unacknowledged_red = False
    needs_review_codes_by_item: dict[str, set[str]] = {}
    for rf in resulting_conflicts.red_errors:
        involved_eligible = [iid for iid in rf.affected_item_ids if iid in eligible_ids]
        if not involved_eligible:
            continue
        if all(iid in keep_needs_review_ids for iid in involved_eligible):
            for iid in involved_eligible:
                needs_review_codes_by_item.setdefault(iid, set()).add(rf.code)
        else:
            unacknowledged_red = True

    if unacknowledged_red:
        blocking_codes.append("RED_CONFLICTS_REQUIRE_DECISION")

    for iid in sorted(keep_needs_review_ids):
        codes_list = sorted(needs_review_codes_by_item.get(iid, set()))
        effects.append(
            ProposedDomainEffect(
                effect_type="NEEDS_REVIEW_FLAG",
                target_id=iid,
                reason_code="RIPPLE_KEEP_NEEDS_REVIEW",
                details=(("conflict_codes", codes_list), ("item_id", iid)),
            )
        )

    sorted_deltas = tuple(sorted(shifted_deltas, key=lambda s: s.item_id))
    sorted_diags = tuple(
        sorted(extra_diags, key=lambda d: (d.code, d.affected_item_ids, d.detail_key))
    )
    preview = RippleShiftPreview(
        operation="RIPPLE_SHIFT",
        rule_set_version=EXECUTION_RULE_SET_VERSION,
        tzdb_version=tzdb_version,
        trip_id=context.trip_id,
        plan_id=context.plan_id,
        source_revisions=context.source_revisions,
        preview_input_hash=preview_hash,
        is_noop=False,
        can_apply=(len(blocking_codes) == 0),
        blocking_reason_codes=tuple(sorted(set(blocking_codes))),
        shifted_items=sorted_deltas,
        protected_item_ids=tuple(sorted(protected_ids)),
        unresolved_dst_item_ids=tuple(sorted(unresolved_dst)),
        resulting_conflicts=resulting_conflicts,
        proposed_effects=_sort_effects(effects),
        diagnostics=sorted_diags,
    )
    return preview, proposed_ctx


def preview_ripple_shift(
    context: ExecutionScheduleContext,
    request: RippleShiftRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> RippleShiftPreview:
    """Pure Phase-1 Ripple Shift preview (non-mutating; shifts only scoped flexible items)."""
    preview, _ = _compute_ripple_state(context, request, tz_provider=tz_provider)
    return preview


def preview_ripple_shift_with_context(
    context: ExecutionScheduleContext,
    request: RippleShiftRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[RippleShiftPreview, ExecutionScheduleContext]:
    """Pure Phase-1 Ripple Shift preview plus proposed context for server-policy validation."""
    return _compute_ripple_state(context, request, tz_provider=tz_provider)


def apply_ripple_shift(
    context: ExecutionScheduleContext,
    request: RippleShiftRequest,
    preview: RippleShiftPreview,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> ExecutionApplyResult:
    """Pure Phase-2 Ripple Shift apply; revalidates revisions, hash, and decisions fail-closed."""
    fresh, proposed_ctx = _compute_ripple_state(context, request, tz_provider=tz_provider)
    _validate_preview_envelope(
        expected_operation="RIPPLE_SHIFT",
        context=context,
        preview_operation=preview.operation,
        preview_rule_set_version=preview.rule_set_version,
        preview_trip_id=preview.trip_id,
        preview_plan_id=preview.plan_id,
        preview_source_revisions=preview.source_revisions,
        preview_input_hash=preview.preview_input_hash,
        fresh_input_hash=fresh.preview_input_hash,
    )
    if not fresh.can_apply:
        if fresh.unresolved_dst_item_ids:
            raise ExecutionDomainError(
                "UNRESOLVED_DST_TIME",
                f"DST resolution required for items: {', '.join(fresh.unresolved_dst_item_ids)}.",
            )
        raise ExecutionDomainError(
            "DECISION_REQUIRED",
            f"Ripple Shift blocked by: {', '.join(fresh.blocking_reason_codes)}.",
            details={"blocking_reason_codes": list(fresh.blocking_reason_codes)},
        )
    return ExecutionApplyResult(
        updated_context=proposed_ctx,
        preview_input_hash=fresh.preview_input_hash,
        rule_set_version=EXECUTION_RULE_SET_VERSION,
        operation="RIPPLE_SHIFT",
        proposed_effects=fresh.proposed_effects,
        resulting_conflicts=fresh.resulting_conflicts,
    )


# ---------------------------------------------------------------------------
# 2. Disruption Recovery (`BR-04.13`, `BR-06.8`, `EC-06.3`, `EC-06.5`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DisruptionItemDecision:
    """Explicit user recovery choice for an eligible remaining-day flexible item."""

    action: DisruptionItemActionKind
    new_duration_minutes: int | None = None
    return_to_backup: bool = True
    target_day_index: int | None = None
    backup_place_id: str | None = None

    def __post_init__(self) -> None:
        require_enum(self.action, VALID_DISRUPTION_ACTIONS, "DisruptionItemDecision.action")
        require_strict_bool(self.return_to_backup, "INVALID_DECISION", "return_to_backup")
        if self.action == "SHORTEN":
            if self.new_duration_minutes is None:
                raise ExecutionDomainError(
                    "INVALID_DECISION", "SHORTEN requires new_duration_minutes."
                )
            d = require_strict_int(
                self.new_duration_minutes, "INVALID_DECISION", "new_duration_minutes"
            )
            if d <= 0:
                raise ExecutionDomainError("INVALID_DECISION", "SHORTEN duration must be > 0.")
        elif self.new_duration_minutes is not None:
            raise ExecutionDomainError(
                "INVALID_DECISION", "new_duration_minutes is only valid for SHORTEN."
            )
        if self.action == "DEFER_TO_DAY":
            if self.target_day_index is None:
                raise ExecutionDomainError(
                    "INVALID_DECISION", "DEFER_TO_DAY requires target_day_index."
                )
            require_strict_int(self.target_day_index, "INVALID_DECISION", "target_day_index")
        elif self.target_day_index is not None:
            raise ExecutionDomainError(
                "INVALID_DECISION", "target_day_index is only valid for DEFER_TO_DAY."
            )
        if self.action == "SWAP_WITH_BACKUP":
            require_non_empty_id(self.backup_place_id, "backup_place_id")
        elif self.backup_place_id is not None:
            raise ExecutionDomainError(
                "INVALID_DECISION", "backup_place_id is only valid for SWAP_WITH_BACKUP."
            )

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "backup_place_id": self.backup_place_id,
            "new_duration_minutes": self.new_duration_minutes,
            "return_to_backup": self.return_to_backup,
            "target_day_index": self.target_day_index,
        }


@dataclass(frozen=True, slots=True)
class DisruptionDecisions:
    item_actions: Mapping[str, DisruptionItemDecision]

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "item_actions": {
                k: self.item_actions[k].to_canonical_dict()
                for k in sorted(self.item_actions.keys())
            }
        }


@dataclass(frozen=True, slots=True)
class DisruptionRecoveryRequest:
    trigger: DisruptionTrigger
    scope_leg_id: str
    scope_day_index: int
    resume_after_utc: str
    scope_day_trip_id: str | None = None
    disrupted_item_id: str | None = None
    delay_minutes: int = 0
    current_location: GeoPoint | None = None
    current_location_day_trip_id: str | None = None
    dst_resolutions: Mapping[str, LocalTimeResolutionChoice] | None = None
    decisions: DisruptionDecisions | None = None

    def to_canonical_dict(self) -> dict[str, Any]:
        _, norm_resume = parse_utc_instant_strict(self.resume_after_utc, "resume_after_utc")
        return {
            "current_location": (
                self.current_location.to_canonical_dict()
                if self.current_location is not None
                else None
            ),
            "current_location_day_trip_id": self.current_location_day_trip_id,
            "decisions": (
                self.decisions.to_canonical_dict()
                if self.decisions is not None
                else {"item_actions": {}}
            ),
            "delay_minutes": self.delay_minutes,
            "disrupted_item_id": self.disrupted_item_id,
            "dst_resolutions": _serialize_dst_resolutions(self.dst_resolutions or {}),
            "resume_after_utc": norm_resume,
            "scope_day_index": self.scope_day_index,
            "scope_day_trip_id": self.scope_day_trip_id,
            "scope_leg_id": self.scope_leg_id,
            "trigger": self.trigger,
        }


@dataclass(frozen=True, slots=True)
class RankedBackupCandidate:
    place_id: str
    title: str
    leg_id: str
    day_trip_id: str | None
    distance_meters: int | None
    indoor_suitable: bool
    is_must_go: bool
    scope_match: bool

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "day_trip_id": self.day_trip_id,
            "distance_meters": self.distance_meters,
            "indoor_suitable": self.indoor_suitable,
            "is_must_go": self.is_must_go,
            "leg_id": self.leg_id,
            "place_id": self.place_id,
            "scope_match": self.scope_match,
            "title": self.title,
        }


@dataclass(frozen=True, slots=True)
class DisruptionSuggestion:
    item_id: str
    recommended_action: DisruptionItemActionKind
    reason_code: str
    suggested_backup_place_id: str | None = None

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "reason_code": self.reason_code,
            "recommended_action": self.recommended_action,
            "suggested_backup_place_id": self.suggested_backup_place_id,
        }


@dataclass(frozen=True, slots=True)
class DisruptionRecoveryPreview:
    operation: ExecutionOperationKind
    rule_set_version: str
    tzdb_version: str
    trip_id: str
    plan_id: str
    source_revisions: SourceRevisions
    preview_input_hash: str
    trigger: DisruptionTrigger
    can_apply: bool
    blocking_reason_codes: tuple[str, ...]
    protected_item_ids: tuple[str, ...]
    prioritized_must_go_item_ids: tuple[str, ...]
    impacted_item_ids: tuple[str, ...]
    backup_anchor_source: BackupAnchorSource
    backup_anchor_item_id: str | None
    backup_rankings: tuple[RankedBackupCandidate, ...]
    suggestions: tuple[DisruptionSuggestion, ...]
    unresolved_dst_item_ids: tuple[str, ...]
    resulting_conflicts: ScheduleConflictEvaluation
    proposed_effects: tuple[ProposedDomainEffect, ...]
    diagnostics: tuple[ExecutionDiagnostic, ...]

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "backup_anchor_item_id": self.backup_anchor_item_id,
            "backup_anchor_source": self.backup_anchor_source,
            "backup_rankings": [b.to_canonical_dict() for b in self.backup_rankings],
            "blocking_reason_codes": list(self.blocking_reason_codes),
            "can_apply": self.can_apply,
            "diagnostics": [d.to_canonical_dict() for d in self.diagnostics],
            "impacted_item_ids": list(self.impacted_item_ids),
            "operation": self.operation,
            "plan_id": self.plan_id,
            "preview_input_hash": self.preview_input_hash,
            "prioritized_must_go_item_ids": list(self.prioritized_must_go_item_ids),
            "proposed_effects": [e.to_canonical_dict() for e in self.proposed_effects],
            "protected_item_ids": list(self.protected_item_ids),
            "resulting_conflicts": self.resulting_conflicts.to_canonical_dict(),
            "rule_set_version": self.rule_set_version,
            "source_revisions": self.source_revisions.to_canonical_dict(),
            "suggestions": [s.to_canonical_dict() for s in self.suggestions],
            "trigger": self.trigger,
            "trip_id": self.trip_id,
            "tzdb_version": self.tzdb_version,
            "unresolved_dst_item_ids": list(self.unresolved_dst_item_ids),
        }


def _resolve_backup_anchor(
    *,
    request: DisruptionRecoveryRequest,
    scope_items: list[ResolvedExecutionItem],
    resume_dt: datetime,
    avail_by_key: dict[tuple[str, str], PlaceAvailability],
) -> tuple[BackupAnchorSource, str | None, GeoPoint | None]:
    # 1. Explicit supplied current_location matching visit/day-trip scope
    if request.current_location is not None and (
        request.scope_day_trip_id is None
        or request.current_location_day_trip_id in (None, request.scope_day_trip_id)
    ):
        return "CURRENT_LOCATION", None, request.current_location

    def _item_loc(res: ResolvedExecutionItem) -> GeoPoint | None:
        if res.item.location is not None:
            return res.item.location
        if res.item.place_id is not None and res.local_date is not None:
            pa = avail_by_key.get((res.item.place_id, res.local_date))
            if pa is not None:
                return pa.location
        return None

    # 2. Fallback to latest DONE item in scope with coordinates
    done_with_loc: list[tuple[datetime, str, GeoPoint]] = []
    for res in scope_items:
        if res.item.execution_status == "DONE" and res.end_utc is not None:
            loc = _item_loc(res)
            if loc is not None:
                done_with_loc.append((res.end_utc, res.item.item_id, loc))
    if done_with_loc:
        done_with_loc.sort(key=lambda x: (x[0], x[1]))
        _, iid, loc = done_with_loc[-1]
        return "LAST_COMPLETED_ITEM", iid, loc

    # 3. Fallback to earliest upcoming PLANNED item in scope with coordinates
    next_with_loc: list[tuple[datetime, str, GeoPoint]] = []
    for res in scope_items:
        if (
            res.item.execution_status == "PLANNED"
            and res.start_utc is not None
            and res.start_utc >= resume_dt
        ):
            loc = _item_loc(res)
            if loc is not None:
                next_with_loc.append((res.start_utc, res.item.item_id, loc))
    if next_with_loc:
        next_with_loc.sort(key=lambda x: (x[0], x[1]))
        _, iid, loc = next_with_loc[0]
        return "NEXT_SCHEDULED_ITEM", iid, loc

    return "UNAVAILABLE", None, None


def _rank_backup_candidates(
    *,
    candidates: tuple[BackupCandidate, ...],
    scope_leg_id: str,
    scope_day_trip_id: str | None,
    trigger: DisruptionTrigger,
    anchor_point: GeoPoint | None,
) -> tuple[RankedBackupCandidate, ...]:
    in_leg = [bc for bc in candidates if bc.leg_id == scope_leg_id]
    ranked: list[RankedBackupCandidate] = []
    for bc in in_leg:
        scope_match = (scope_day_trip_id is not None and bc.day_trip_id == scope_day_trip_id) or (
            scope_day_trip_id is None and bc.day_trip_id is None
        )
        dist: int | None = None
        if anchor_point is not None and bc.location is not None:
            dist = round_non_negative_meters(
                haversine_distance_meters(
                    anchor_point.lat_deg,
                    anchor_point.lon_deg,
                    bc.location.lat_deg,
                    bc.location.lon_deg,
                )
            )
        ranked.append(
            RankedBackupCandidate(
                place_id=bc.place_id,
                title=bc.title,
                leg_id=bc.leg_id,
                day_trip_id=bc.day_trip_id,
                distance_meters=dist,
                indoor_suitable=bc.indoor_suitable,
                is_must_go=bc.is_must_go,
                scope_match=scope_match,
            )
        )

    def _sort_key(rb: RankedBackupCandidate) -> tuple[int, int, int, int, int, str]:
        scope_rank = 0 if rb.scope_match else 1
        weather_rank = 0 if (trigger != "BAD_WEATHER" or rb.indoor_suitable) else 1
        has_dist_rank = 0 if rb.distance_meters is not None else 1
        dist_val = rb.distance_meters if rb.distance_meters is not None else 0
        must_go_rank = 0 if rb.is_must_go else 1
        return (scope_rank, weather_rank, has_dist_rank, dist_val, must_go_rank, rb.place_id)

    ranked.sort(key=_sort_key)
    return tuple(ranked)


def _compute_disruption_state(
    context: ExecutionScheduleContext,
    request: DisruptionRecoveryRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[DisruptionRecoveryPreview, ExecutionScheduleContext]:
    tzdb_version = validate_execution_context(context, tz_provider=tz_provider)

    require_enum(request.trigger, VALID_DISRUPTION_TRIGGERS, "DisruptionRecoveryRequest.trigger")
    require_non_empty_id(request.scope_leg_id, "scope_leg_id")
    scope_day = require_strict_int(request.scope_day_index, "INVALID_TIME_VALUE", "scope_day_index")
    resume_dt, _ = parse_utc_instant_strict(request.resume_after_utc, "resume_after_utc")
    delay = require_strict_int(request.delay_minutes, "INVALID_DURATION", "delay_minutes")
    if delay < 0 or delay > MAX_RIPPLE_DELTA_MINUTES:
        raise ExecutionDomainError(
            "INVALID_DURATION",
            f"delay_minutes must be in 0..{MAX_RIPPLE_DELTA_MINUTES} (got {delay}).",
        )
    if request.trigger == "DELAY" and delay <= 0:
        raise ExecutionDomainError(
            "INVALID_DURATION", "DELAY disruption requires delay_minutes > 0."
        )

    leg_by_id: dict[str, LegExecutionContext] = {lg.leg_id: lg for lg in context.legs}
    scope_leg = leg_by_id.get(request.scope_leg_id)
    if scope_leg is None or not (scope_leg.start_day <= scope_day <= scope_leg.end_day):
        raise ExecutionDomainError(
            "CROSS_SCOPE_REFERENCE",
            f"Scope ({request.scope_leg_id}, day {scope_day}) is outside trip legs.",
        )
    if request.scope_day_trip_id is not None and (
        request.scope_day_trip_id not in scope_leg.day_trip_ids
    ):
        raise ExecutionDomainError(
            "CROSS_SCOPE_REFERENCE",
            f"scope_day_trip_id={request.scope_day_trip_id} does not belong to "
            f"leg {scope_leg.leg_id}.",
        )

    def _in_scope(it: ExecutionScheduleItem) -> bool:
        return (
            it.leg_id == request.scope_leg_id
            and it.day_index == scope_day
            and (request.scope_day_trip_id is None or it.day_trip_id == request.scope_day_trip_id)
        )

    item_by_id = {it.item_id: it for it in context.items}
    if request.trigger == "PLACE_CLOSED" and request.disrupted_item_id is None:
        raise ExecutionDomainError(
            "INVALID_DISRUPTION_TRIGGER", "PLACE_CLOSED trigger requires disrupted_item_id."
        )
    if request.disrupted_item_id is not None:
        d_item = item_by_id.get(request.disrupted_item_id)
        if d_item is None or not _in_scope(d_item):
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"disrupted_item_id={request.disrupted_item_id} is outside scope.",
            )

    booking_by_id = {bk.booking_id: bk for bk in context.bookings}
    avail_by_key = {(pa.place_id, pa.local_date): pa for pa in context.place_availabilities}
    backup_by_place = {bc.place_id: bc for bc in context.backup_candidates}
    resolved_by_id = {
        it.item_id: resolve_execution_item(it, booking_by_id=booking_by_id, tz_provider=tz_provider)
        for it in context.items
    }

    scope_resolved = [resolved_by_id[it.item_id] for it in context.items if _in_scope(it)]
    eligible_ids: set[str] = set()
    protected_ids: list[str] = []
    for res in scope_resolved:
        it = res.item
        is_past = res.end_utc is not None and res.end_utc <= resume_dt
        if _is_protected_item(it) or is_past:
            protected_ids.append(it.item_id)
            continue
        if (
            it.schedule_status in ("SCHEDULED", "NEEDS_REVIEW")
            and it.execution_status == "PLANNED"
            and it.fixity == "FLEXIBLE"
            and it.time_basis != "FIXED_INSTANT"
        ):
            eligible_ids.add(it.item_id)

    actions = dict(request.decisions.item_actions) if request.decisions is not None else {}
    dst_map = dict(request.dst_resolutions or {})

    for act_item_id, dec in actions.items():
        target = item_by_id.get(act_item_id)
        if target is None:
            raise ExecutionDomainError(
                "INVALID_DECISION", f"Decision targets unknown item_id: {act_item_id}."
            )
        if not _in_scope(target):
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE", f"Decision targets out-of-scope item: {act_item_id}."
            )
        if _is_protected_item(target) or act_item_id not in eligible_ids:
            raise ExecutionDomainError(
                "PROTECTED_ITEM_MUTATION_FORBIDDEN",
                f"Cannot apply Disruption decision to protected/ineligible item: {act_item_id}.",
            )
        if dec.action == "SHORTEN" and (
            dec.new_duration_minutes is None or dec.new_duration_minutes >= target.duration_minutes
        ):
            raise ExecutionDomainError(
                "INVALID_DECISION",
                f"SHORTEN duration for {act_item_id} must be < {target.duration_minutes}.",
            )
        if dec.action == "DEFER_TO_DAY" and (
            dec.target_day_index is None
            or not (scope_leg.start_day <= dec.target_day_index <= scope_leg.end_day)
            or dec.target_day_index == scope_day
        ):
            raise ExecutionDomainError(
                "INVALID_DECISION",
                f"DEFER_TO_DAY target_day_index={dec.target_day_index} invalid "
                f"for leg {scope_leg.leg_id}.",
            )
        if dec.action == "SWAP_WITH_BACKUP":
            bc = backup_by_place.get(dec.backup_place_id or "")
            if bc is None or bc.leg_id != scope_leg.leg_id:
                raise ExecutionDomainError(
                    "INVALID_DECISION",
                    f"SWAP_WITH_BACKUP backup_place_id={dec.backup_place_id!r} "
                    f"not in leg {scope_leg.leg_id}.",
                )

    anchor_source, anchor_item_id, anchor_point = _resolve_backup_anchor(
        request=request,
        scope_items=scope_resolved,
        resume_dt=resume_dt,
        avail_by_key=avail_by_key,
    )
    backup_rankings = _rank_backup_candidates(
        candidates=context.backup_candidates,
        scope_leg_id=scope_leg.leg_id,
        scope_day_trip_id=request.scope_day_trip_id,
        trigger=request.trigger,
        anchor_point=anchor_point,
    )

    extra_diags: list[ExecutionDiagnostic] = []
    if anchor_source == "UNAVAILABLE":
        extra_diags.append(
            ExecutionDiagnostic(
                code="BACKUP_ANCHOR_UNAVAILABLE",
                affected_item_ids=(),
                detail_key=f"backup_anchor_unavailable:{scope_leg.leg_id}:{scope_day}",
                details=(
                    ("day_index", scope_day),
                    ("leg_id", scope_leg.leg_id),
                    ("scope_day_trip_id", request.scope_day_trip_id),
                ),
            )
        )

    top_backup_id = backup_rankings[0].place_id if backup_rankings else None

    preview_hash = hash_canonical_payload(
        {
            "context": context.to_canonical_dict(tzdb_version=tzdb_version),
            "operation": "DISRUPTION_RECOVERY",
            "request": request.to_canonical_dict(),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }
    )

    updated_items: list[ExecutionScheduleItem] = []
    extra_red: list[ScheduleConflictFinding] = []
    unresolved_dst: list[str] = []
    unrepresentable_relative: list[str] = []
    effects: list[ProposedDomainEffect] = []

    for it in context.items:
        if it.item_id not in eligible_ids:
            updated_items.append(it)
            continue

        dis_dec = actions.get(it.item_id)
        if dis_dec is not None and dis_dec.action == "SKIP_TO_BACKUP":
            updated_items.append(
                replace(it, execution_status="SKIPPED", schedule_status="UNSCHEDULED")
            )
            if dis_dec.return_to_backup and it.place_id is not None:
                effects.append(
                    ProposedDomainEffect(
                        effect_type="BACKUP_RETURN",
                        target_id=it.place_id,
                        reason_code=f"DISRUPTION_{request.trigger}_SKIPPED",
                        details=(
                            ("day_trip_id", it.day_trip_id),
                            ("item_id", it.item_id),
                            ("leg_id", it.leg_id),
                            ("place_id", it.place_id),
                        ),
                    )
                )
            continue

        if (
            dis_dec is not None
            and dis_dec.action == "DEFER_TO_DAY"
            and dis_dec.target_day_index is not None
        ):
            updated_items.append(
                replace(it, day_index=dis_dec.target_day_index, schedule_status="UNSCHEDULED")
            )
            effects.append(
                ProposedDomainEffect(
                    effect_type="DEFER_TO_DAY",
                    target_id=it.item_id,
                    reason_code=f"DISRUPTION_{request.trigger}_DEFERRED",
                    details=(
                        ("from_day_index", scope_day),
                        ("leg_id", it.leg_id),
                        ("target_day_index", dis_dec.target_day_index),
                    ),
                )
            )
            continue

        if (
            dis_dec is not None
            and dis_dec.action == "SWAP_WITH_BACKUP"
            and dis_dec.backup_place_id is not None
        ):
            bc = backup_by_place[dis_dec.backup_place_id]
            swapped = replace(
                it,
                title=bc.title,
                kind="SINGLE_PLACE",
                place_id=bc.place_id,
                location=bc.location,
                indoor_suitable=bc.indoor_suitable,
                is_must_go=bc.is_must_go,
            )
            if delay > 0 and swapped.time_basis == "FIXED_LOCAL":
                dst_choice = dst_map.get(it.item_id, LocalTimeResolutionChoice())
                shifted_s, overflow_f, dst_err = _shift_fixed_local_item(
                    swapped,
                    delta_minutes=delay,
                    new_duration_minutes=swapped.duration_minutes,
                    dst_choice=dst_choice,
                    tzdb_version=tzdb_version,
                    tz_provider=tz_provider,
                )
                if dst_err is not None or shifted_s is None:
                    unresolved_dst.append(it.item_id)
                    extra_diags.append(
                        ExecutionDiagnostic(
                            code="UNRESOLVED_DST_TIME",
                            affected_item_ids=(it.item_id,),
                            detail_key=f"dst:{it.item_id}:{dst_err}",
                            details=(("dst_status", dst_err), ("item_id", it.item_id)),
                        )
                    )
                else:
                    swapped = shifted_s
                    if overflow_f is not None:
                        extra_red.append(overflow_f)
            elif delay > 0 and swapped.time_basis == "RELATIVE_DAY":
                shifted_rel_s, overflow_f, unrep_s = _shift_relative_day_item(
                    swapped,
                    delta_minutes=delay,
                    new_duration_minutes=swapped.duration_minutes,
                )
                if overflow_f is not None:
                    extra_red.append(overflow_f)
                if unrep_s or shifted_rel_s is None:
                    unrepresentable_relative.append(it.item_id)
                    extra_diags.append(
                        ExecutionDiagnostic(
                            code="UNREPRESENTABLE_RELATIVE_DAY_START",
                            affected_item_ids=(it.item_id,),
                            detail_key=f"rel_overflow:{it.item_id}:{it.day_index}",
                            details=(
                                ("day_index", it.day_index),
                                ("item_id", it.item_id),
                                ("requested_delta_minutes", delay),
                            ),
                        )
                    )
                else:
                    swapped = shifted_rel_s
            updated_items.append(swapped)
            effects.append(
                ProposedDomainEffect(
                    effect_type="BACKUP_SWAP",
                    target_id=it.item_id,
                    reason_code=f"DISRUPTION_{request.trigger}_SWAPPED",
                    details=(
                        ("previous_place_id", it.place_id),
                        ("replacement_place_id", bc.place_id),
                        ("replacement_title", bc.title),
                        ("return_previous_to_backup", dis_dec.return_to_backup),
                    ),
                )
            )
            if dis_dec.return_to_backup and it.place_id is not None:
                effects.append(
                    ProposedDomainEffect(
                        effect_type="BACKUP_RETURN",
                        target_id=it.place_id,
                        reason_code=f"DISRUPTION_{request.trigger}_REPLACED",
                        details=(
                            ("day_trip_id", it.day_trip_id),
                            ("item_id", it.item_id),
                            ("leg_id", it.leg_id),
                            ("place_id", it.place_id),
                        ),
                    )
                )
            continue

        # KEEP or SHORTEN (with optional delay shift for DELAY/CANCELLATION)
        new_dur = (
            dis_dec.new_duration_minutes
            if (
                dis_dec is not None
                and dis_dec.action == "SHORTEN"
                and dis_dec.new_duration_minutes is not None
            )
            else it.duration_minutes
        )
        if delay > 0 and it.time_basis == "FIXED_LOCAL":
            dst_choice = dst_map.get(it.item_id, LocalTimeResolutionChoice())
            shifted_it, overflow_f, dst_err = _shift_fixed_local_item(
                it,
                delta_minutes=delay,
                new_duration_minutes=new_dur,
                dst_choice=dst_choice,
                tzdb_version=tzdb_version,
                tz_provider=tz_provider,
            )
            if dst_err is not None or shifted_it is None:
                unresolved_dst.append(it.item_id)
                extra_diags.append(
                    ExecutionDiagnostic(
                        code="UNRESOLVED_DST_TIME",
                        affected_item_ids=(it.item_id,),
                        detail_key=f"dst:{it.item_id}:{dst_err}",
                        details=(("dst_status", dst_err), ("item_id", it.item_id)),
                    )
                )
                updated_items.append(it)
            else:
                updated_items.append(shifted_it)
                if overflow_f is not None:
                    extra_red.append(overflow_f)
        elif delay > 0 and it.time_basis == "RELATIVE_DAY":
            shifted_rel, overflow_f, unrep_rel = _shift_relative_day_item(
                it, delta_minutes=delay, new_duration_minutes=new_dur
            )
            if overflow_f is not None:
                extra_red.append(overflow_f)
            if unrep_rel or shifted_rel is None:
                unrepresentable_relative.append(it.item_id)
                extra_diags.append(
                    ExecutionDiagnostic(
                        code="UNREPRESENTABLE_RELATIVE_DAY_START",
                        affected_item_ids=(it.item_id,),
                        detail_key=f"rel_overflow:{it.item_id}:{it.day_index}",
                        details=(
                            ("day_index", it.day_index),
                            ("item_id", it.item_id),
                            ("requested_delta_minutes", delay),
                        ),
                    )
                )
                updated_items.append(it)
            else:
                updated_items.append(shifted_rel)
        else:
            updated_items.append(replace(it, duration_minutes=new_dur))

        # If PLACE_CLOSED targets this unmitigated item, ensure PLACE_CLOSED Red is surfaced.
        if (
            request.trigger == "PLACE_CLOSED"
            and request.disrupted_item_id == it.item_id
            and (dis_dec is None or dis_dec.action in ("KEEP", "SHORTEN"))
        ):
            extra_red.append(
                make_conflict_finding(
                    code="PLACE_CLOSED",
                    severity="RED",
                    affected_item_ids=(it.item_id,),
                    scope_key=f"disruption_closed:{it.item_id}",
                    material_inputs={"disrupted_item_id": it.item_id, "trigger": "PLACE_CLOSED"},
                    details={"place_id": it.place_id, "reason": "DISRUPTION_REPORTED_CLOSED"},
                )
            )

    proposed_ctx = replace(context, items=tuple(updated_items))
    resulting_conflicts = evaluate_schedule_conflicts(
        proposed_ctx,
        tz_provider=tz_provider,
        extra_red_findings=tuple(extra_red),
    )

    # Identify impacted eligible items, feasible Must-go items, and deterministic suggestions
    red_item_ids = {iid for rf in resulting_conflicts.red_errors for iid in rf.affected_item_ids}
    impacted_ids: set[str] = set()
    prioritized_must_go: list[tuple[datetime, str]] = []
    suggestions: list[DisruptionSuggestion] = []

    for it in proposed_ctx.items:
        if it.item_id not in eligible_ids:
            continue
        if it.schedule_status == "UNSCHEDULED" or it.execution_status == "SKIPPED":
            continue
        res = resolve_execution_item(it, booking_by_id=booking_by_id, tz_provider=tz_provider)
        avail = (
            avail_by_key.get((it.place_id, res.local_date))
            if (it.place_id is not None and res.local_date is not None)
            else None
        )
        eff_indoor = (
            it.indoor_suitable
            if it.indoor_suitable is not None
            else (avail.indoor_suitable if avail is not None else True)
        )
        is_weather_impacted = request.trigger == "BAD_WEATHER" and not eff_indoor
        is_closed_impacted = (
            request.trigger == "PLACE_CLOSED" and request.disrupted_item_id == it.item_id
        )
        is_red_impacted = it.item_id in red_item_ids

        if is_weather_impacted or is_closed_impacted or is_red_impacted:
            impacted_ids.add(it.item_id)
            if is_closed_impacted or is_weather_impacted:
                rec_act: DisruptionItemActionKind = (
                    "SWAP_WITH_BACKUP" if top_backup_id is not None else "SKIP_TO_BACKUP"
                )
                suggestions.append(
                    DisruptionSuggestion(
                        item_id=it.item_id,
                        recommended_action=rec_act,
                        reason_code="PLACE_CLOSED_SWAP"
                        if is_closed_impacted
                        else "OUTDOOR_BAD_WEATHER",
                        suggested_backup_place_id=(
                            top_backup_id if rec_act == "SWAP_WITH_BACKUP" else None
                        ),
                    )
                )
            elif it.is_must_go and it.duration_minutes > 30:
                suggestions.append(
                    DisruptionSuggestion(
                        item_id=it.item_id,
                        recommended_action="SHORTEN",
                        reason_code="PRESERVE_MUST_GO_BEFORE_CONFLICT",
                    )
                )
            else:
                suggestions.append(
                    DisruptionSuggestion(
                        item_id=it.item_id,
                        recommended_action="SKIP_TO_BACKUP",
                        reason_code="FLEXIBLE_CONFLICT_CLEARANCE",
                    )
                )
        elif it.is_must_go and res.start_utc is not None:
            prioritized_must_go.append((res.start_utc, it.item_id))
            suggestions.append(
                DisruptionSuggestion(
                    item_id=it.item_id,
                    recommended_action="KEEP",
                    reason_code="FEASIBLE_MUST_GO_PRIORITY",
                )
            )

    prioritized_must_go.sort(key=lambda x: (x[0], x[1]))

    blocking_codes: list[str] = []
    if unresolved_dst:
        blocking_codes.append("UNRESOLVED_DST_TIME")
    if unrepresentable_relative:
        blocking_codes.append("UNREPRESENTABLE_RELATIVE_DAY_START")
    if any(iid in eligible_ids for iid in red_item_ids):
        blocking_codes.append("RED_CONFLICTS_REQUIRE_DECISION")

    sorted_suggestions = tuple(sorted(suggestions, key=lambda s: (s.item_id, s.reason_code)))
    sorted_diags = tuple(
        sorted(extra_diags, key=lambda d: (d.code, d.affected_item_ids, d.detail_key))
    )

    preview = DisruptionRecoveryPreview(
        operation="DISRUPTION_RECOVERY",
        rule_set_version=EXECUTION_RULE_SET_VERSION,
        tzdb_version=tzdb_version,
        trip_id=context.trip_id,
        plan_id=context.plan_id,
        source_revisions=context.source_revisions,
        preview_input_hash=preview_hash,
        trigger=request.trigger,
        can_apply=(len(blocking_codes) == 0),
        blocking_reason_codes=tuple(sorted(set(blocking_codes))),
        protected_item_ids=tuple(sorted(protected_ids)),
        prioritized_must_go_item_ids=tuple(iid for _, iid in prioritized_must_go),
        impacted_item_ids=tuple(sorted(impacted_ids)),
        backup_anchor_source=anchor_source,
        backup_anchor_item_id=anchor_item_id,
        backup_rankings=backup_rankings,
        suggestions=sorted_suggestions,
        unresolved_dst_item_ids=tuple(sorted(unresolved_dst)),
        resulting_conflicts=resulting_conflicts,
        proposed_effects=_sort_effects(effects),
        diagnostics=sorted_diags,
    )
    return preview, proposed_ctx


def preview_disruption_recovery(
    context: ExecutionScheduleContext,
    request: DisruptionRecoveryRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> DisruptionRecoveryPreview:
    """Pure Phase-1 manual disruption recovery preview (non-mutating, no optimizer/provider)."""
    preview, _ = _compute_disruption_state(context, request, tz_provider=tz_provider)
    return preview


def preview_disruption_recovery_with_context(
    context: ExecutionScheduleContext,
    request: DisruptionRecoveryRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[DisruptionRecoveryPreview, ExecutionScheduleContext]:
    """Pure Phase-1 disruption recovery preview plus proposed context for server validation."""
    return _compute_disruption_state(context, request, tz_provider=tz_provider)


def apply_disruption_recovery(
    context: ExecutionScheduleContext,
    request: DisruptionRecoveryRequest,
    preview: DisruptionRecoveryPreview,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> ExecutionApplyResult:
    """Pure Phase-2 manual disruption recovery apply with fail-closed revalidation."""
    fresh, proposed_ctx = _compute_disruption_state(context, request, tz_provider=tz_provider)
    _validate_preview_envelope(
        expected_operation="DISRUPTION_RECOVERY",
        context=context,
        preview_operation=preview.operation,
        preview_rule_set_version=preview.rule_set_version,
        preview_trip_id=preview.trip_id,
        preview_plan_id=preview.plan_id,
        preview_source_revisions=preview.source_revisions,
        preview_input_hash=preview.preview_input_hash,
        fresh_input_hash=fresh.preview_input_hash,
    )
    if not fresh.can_apply:
        if fresh.unresolved_dst_item_ids:
            raise ExecutionDomainError(
                "UNRESOLVED_DST_TIME",
                f"DST resolution required for items: {', '.join(fresh.unresolved_dst_item_ids)}.",
            )
        raise ExecutionDomainError(
            "DECISION_REQUIRED",
            f"Disruption Recovery blocked by: {', '.join(fresh.blocking_reason_codes)}.",
            details={"blocking_reason_codes": list(fresh.blocking_reason_codes)},
        )
    return ExecutionApplyResult(
        updated_context=proposed_ctx,
        preview_input_hash=fresh.preview_input_hash,
        rule_set_version=EXECUTION_RULE_SET_VERSION,
        operation="DISRUPTION_RECOVERY",
        proposed_effects=fresh.proposed_effects,
        resulting_conflicts=fresh.resulting_conflicts,
    )


# ---------------------------------------------------------------------------
# 3. Live Transport Switch (`BR-06.5`, `EC-06.4`, `EC-04.6`, `AC-06.2`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TransportSwitchRequest:
    from_item_id: str
    to_item_id: str
    planned_mode: TransportMode
    new_mode: TransportMode
    planned_duration_minutes: int | None = None
    new_duration_minutes: int | None = None
    planned_cost_minor: int | None = None
    planned_cost_currency: str | None = None
    planned_fx_snapshot: FxRateSnapshot | None = None
    realtime_quote_minor: int | None = None
    realtime_quote_currency: str | None = None
    realtime_quote_fx_snapshot: FxRateSnapshot | None = None
    new_cost_minor: int | None = None
    new_cost_currency: str | None = None
    new_fx_snapshot: FxRateSnapshot | None = None
    inter_leg_booking_id: str | None = None
    new_check_in_buffer_minutes: int | None = None
    apply_ripple_shift: bool = False
    confirm_hard_booking_detach: bool = False
    confirm_keep_needs_review: bool = False
    dst_resolutions: Mapping[str, LocalTimeResolutionChoice] | None = None

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "apply_ripple_shift": self.apply_ripple_shift,
            "confirm_hard_booking_detach": self.confirm_hard_booking_detach,
            "confirm_keep_needs_review": self.confirm_keep_needs_review,
            "dst_resolutions": _serialize_dst_resolutions(self.dst_resolutions or {}),
            "from_item_id": self.from_item_id,
            "inter_leg_booking_id": self.inter_leg_booking_id,
            "new_check_in_buffer_minutes": self.new_check_in_buffer_minutes,
            "new_cost_currency": self.new_cost_currency,
            "new_cost_minor": str(self.new_cost_minor) if self.new_cost_minor is not None else None,
            "new_duration_minutes": self.new_duration_minutes,
            "new_fx_snapshot": serialize_fx_snapshot(self.new_fx_snapshot),
            "new_mode": self.new_mode,
            "planned_cost_currency": self.planned_cost_currency,
            "planned_cost_minor": (
                str(self.planned_cost_minor) if self.planned_cost_minor is not None else None
            ),
            "planned_duration_minutes": self.planned_duration_minutes,
            "planned_fx_snapshot": serialize_fx_snapshot(self.planned_fx_snapshot),
            "planned_mode": self.planned_mode,
            "realtime_quote_currency": self.realtime_quote_currency,
            "realtime_quote_minor": (
                str(self.realtime_quote_minor) if self.realtime_quote_minor is not None else None
            ),
            "realtime_quote_fx_snapshot": serialize_fx_snapshot(self.realtime_quote_fx_snapshot),
            "to_item_id": self.to_item_id,
        }


@dataclass(frozen=True, slots=True)
class TransportSwitchPreview:
    operation: ExecutionOperationKind
    rule_set_version: str
    tzdb_version: str
    trip_id: str
    plan_id: str
    trip_currency: str
    source_revisions: SourceRevisions
    preview_input_hash: str
    from_item_id: str
    to_item_id: str
    planned_mode: TransportMode
    new_mode: TransportMode
    planned_duration_minutes: int | None
    new_duration_minutes: int | None
    duration_delta_minutes: int | None
    planned_cost_trip_minor_str: str | None
    realtime_quote_trip_minor_str: str | None
    new_cost_trip_minor_str: str | None
    cost_delta_vs_planned_minor_str: str | None
    cost_delta_vs_realtime_quote_minor_str: str | None
    combined_ripple_eligible: bool
    requires_hard_booking_detach_confirmation: bool
    can_apply: bool
    blocking_reason_codes: tuple[str, ...]
    shifted_items: tuple[ShiftedItemDelta, ...]
    unresolved_dst_item_ids: tuple[str, ...]
    resulting_conflicts: ScheduleConflictEvaluation
    proposed_effects: tuple[ProposedDomainEffect, ...]
    diagnostics: tuple[ExecutionDiagnostic, ...]

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "blocking_reason_codes": list(self.blocking_reason_codes),
            "can_apply": self.can_apply,
            "combined_ripple_eligible": self.combined_ripple_eligible,
            "cost_delta_vs_planned_minor_str": self.cost_delta_vs_planned_minor_str,
            "cost_delta_vs_realtime_quote_minor_str": self.cost_delta_vs_realtime_quote_minor_str,
            "diagnostics": [d.to_canonical_dict() for d in self.diagnostics],
            "duration_delta_minutes": self.duration_delta_minutes,
            "from_item_id": self.from_item_id,
            "new_cost_trip_minor_str": self.new_cost_trip_minor_str,
            "new_duration_minutes": self.new_duration_minutes,
            "new_mode": self.new_mode,
            "operation": self.operation,
            "plan_id": self.plan_id,
            "planned_cost_trip_minor_str": self.planned_cost_trip_minor_str,
            "planned_duration_minutes": self.planned_duration_minutes,
            "planned_mode": self.planned_mode,
            "preview_input_hash": self.preview_input_hash,
            "proposed_effects": [e.to_canonical_dict() for e in self.proposed_effects],
            "realtime_quote_trip_minor_str": self.realtime_quote_trip_minor_str,
            "requires_hard_booking_detach_confirmation": (
                self.requires_hard_booking_detach_confirmation
            ),
            "resulting_conflicts": self.resulting_conflicts.to_canonical_dict(),
            "rule_set_version": self.rule_set_version,
            "shifted_items": [s.to_canonical_dict() for s in self.shifted_items],
            "source_revisions": self.source_revisions.to_canonical_dict(),
            "to_item_id": self.to_item_id,
            "trip_currency": self.trip_currency,
            "trip_id": self.trip_id,
            "tzdb_version": self.tzdb_version,
            "unresolved_dst_item_ids": list(self.unresolved_dst_item_ids),
        }


def _compute_transport_switch_state(
    context: ExecutionScheduleContext,
    request: TransportSwitchRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[TransportSwitchPreview, ExecutionScheduleContext]:
    tzdb_version = validate_execution_context(context, tz_provider=tz_provider)

    require_non_empty_id(request.from_item_id, "from_item_id")
    require_non_empty_id(request.to_item_id, "to_item_id")
    if request.from_item_id == request.to_item_id:
        raise ExecutionDomainError(
            "INVALID_TRANSPORT_SWITCH", "from_item_id and to_item_id must be distinct."
        )
    require_enum(request.planned_mode, VALID_TRANSPORT_MODES, "planned_mode")
    require_enum(request.new_mode, VALID_TRANSPORT_MODES, "new_mode")
    require_strict_bool(request.apply_ripple_shift, "INVALID_DECISION", "apply_ripple_shift")
    require_strict_bool(
        request.confirm_hard_booking_detach, "INVALID_DECISION", "confirm_hard_booking_detach"
    )
    require_strict_bool(
        request.confirm_keep_needs_review, "INVALID_DECISION", "confirm_keep_needs_review"
    )

    item_by_id = {it.item_id: it for it in context.items}
    from_item = item_by_id.get(request.from_item_id)
    to_item = item_by_id.get(request.to_item_id)
    if from_item is None or to_item is None:
        raise ExecutionDomainError(
            "CROSS_SCOPE_REFERENCE",
            f"Transport switch segment ({request.from_item_id} -> {request.to_item_id}) "
            f"references unknown item.",
        )

    booking_by_id: dict[str, BookingSnapshot] = {bk.booking_id: bk for bk in context.bookings}
    inter_leg_bk: BookingSnapshot | None = None
    if request.inter_leg_booking_id is not None:
        inter_leg_bk = booking_by_id.get(request.inter_leg_booking_id)
        if inter_leg_bk is None:
            raise ExecutionDomainError(
                "CROSS_SCOPE_REFERENCE",
                f"Unknown inter_leg_booking_id: {request.inter_leg_booking_id}.",
            )

    if request.new_check_in_buffer_minutes is not None:
        nb = require_strict_int(
            request.new_check_in_buffer_minutes, "INVALID_DURATION", "new_check_in_buffer_minutes"
        )
        if nb < 0:
            raise ExecutionDomainError(
                "INVALID_DURATION", "new_check_in_buffer_minutes must be >= 0."
            )

    est_by_key = {(t.from_item_id, t.to_item_id, t.mode): t for t in context.travel_estimates}
    planned_est = est_by_key.get((request.from_item_id, request.to_item_id, request.planned_mode))
    new_est = est_by_key.get((request.from_item_id, request.to_item_id, request.new_mode))

    # Durations
    planned_dur = (
        request.planned_duration_minutes
        if request.planned_duration_minutes is not None
        else (planned_est.duration_minutes if planned_est is not None else None)
    )
    new_dur = (
        request.new_duration_minutes
        if request.new_duration_minutes is not None
        else (new_est.duration_minutes if new_est is not None else None)
    )
    if planned_dur is not None:
        pd = require_strict_int(planned_dur, "INVALID_DURATION", "planned_duration_minutes")
        if pd < 0:
            raise ExecutionDomainError("INVALID_DURATION", "planned_duration_minutes must be >= 0.")
        planned_dur = pd
    if new_dur is not None:
        nd = require_strict_int(new_dur, "INVALID_DURATION", "new_duration_minutes")
        if nd < 0:
            raise ExecutionDomainError("INVALID_DURATION", "new_duration_minutes must be >= 0.")
        new_dur = nd

    duration_delta: int | None = (
        new_dur - planned_dur if (planned_dur is not None and new_dur is not None) else None
    )

    diagnostics: list[ExecutionDiagnostic] = []
    if duration_delta is None:
        diagnostics.append(
            ExecutionDiagnostic(
                code="UNKNOWN_TRAVEL_DURATION",
                affected_item_ids=(request.from_item_id, request.to_item_id),
                detail_key=f"unknown_duration:{request.from_item_id}:{request.to_item_id}",
                details=(
                    ("new_duration_minutes", new_dur),
                    ("planned_duration_minutes", planned_dur),
                ),
            )
        )

    # Exact minor-unit monetary conversions (never fabricate 0 for unknown costs!)
    def _resolve_trip_minor(
        raw_minor: int | None,
        raw_curr: str | None,
        raw_fx: FxRateSnapshot | None,
        fallback_est: TravelEstimate | None,
        field_prefix: str,
    ) -> int | None:
        m = raw_minor
        c = raw_curr
        fx = raw_fx
        if m is None and fallback_est is not None and fallback_est.cost_minor is not None:
            m = fallback_est.cost_minor
            c = fallback_est.cost_currency
            fx = fallback_est.fx_snapshot
        if m is None:
            return None
        minor_int = parse_exact_minor_int(m, f"{field_prefix}_minor")
        if minor_int < 0:
            raise ExecutionDomainError("INVALID_MONEY_VALUE", f"{field_prefix}_minor must be >= 0.")
        eff_curr = c if c is not None else context.trip_currency
        return convert_minor_to_trip_currency(
            amount_minor=minor_int,
            currency=eff_curr,
            trip_currency=context.trip_currency,
            fx_snapshot=fx,
        )

    planned_trip_minor = _resolve_trip_minor(
        request.planned_cost_minor,
        request.planned_cost_currency,
        request.planned_fx_snapshot,
        planned_est,
        "planned_cost",
    )
    quote_trip_minor = _resolve_trip_minor(
        request.realtime_quote_minor,
        request.realtime_quote_currency,
        request.realtime_quote_fx_snapshot,
        None,
        "realtime_quote",
    )
    new_trip_minor = _resolve_trip_minor(
        request.new_cost_minor,
        request.new_cost_currency,
        request.new_fx_snapshot,
        new_est,
        "new_cost",
    )

    cost_delta_vs_planned = (
        new_trip_minor - planned_trip_minor
        if (new_trip_minor is not None and planned_trip_minor is not None)
        else None
    )
    cost_delta_vs_quote = (
        new_trip_minor - quote_trip_minor
        if (new_trip_minor is not None and quote_trip_minor is not None)
        else None
    )
    if new_trip_minor is None or planned_trip_minor is None:
        diagnostics.append(
            ExecutionDiagnostic(
                code="UNKNOWN_TRANSPORT_COST",
                affected_item_ids=(request.from_item_id, request.to_item_id),
                detail_key=f"unknown_cost:{request.from_item_id}:{request.to_item_id}",
                details=(
                    ("new_cost_known", new_trip_minor is not None),
                    ("planned_cost_known", planned_trip_minor is not None),
                ),
            )
        )

    # Combined switch + ripple eligibility (only for eligible flexible items!)
    combined_ripple_eligible = (
        duration_delta is not None
        and duration_delta > 0
        and to_item.fixity == "FLEXIBLE"
        and to_item.time_basis != "FIXED_INSTANT"
        and to_item.execution_status == "PLANNED"
        and to_item.schedule_status in ("SCHEDULED", "NEEDS_REVIEW")
    )
    if request.apply_ripple_shift and (
        to_item.fixity in ("PINNED", "HARD_BOOKING")
        or to_item.time_basis == "FIXED_INSTANT"
        or to_item.execution_status == "DONE"
    ):
        raise ExecutionDomainError(
            "PROTECTED_ITEM_MUTATION_FORBIDDEN",
            f"Cannot apply combined Ripple Shift to protected item {to_item.item_id}.",
        )

    preview_hash = hash_canonical_payload(
        {
            "context": context.to_canonical_dict(tzdb_version=tzdb_version),
            "operation": "TRANSPORT_SWITCH",
            "request": request.to_canonical_dict(),
            "rule_set_version": EXECUTION_RULE_SET_VERSION,
        }
    )

    # Build updated travel estimates with the new segment mode & duration/cost.
    new_estimate_record = TravelEstimate(
        from_item_id=request.from_item_id,
        to_item_id=request.to_item_id,
        mode=request.new_mode,
        duration_minutes=new_dur,
        cost_minor=new_trip_minor,
        cost_currency=context.trip_currency if new_trip_minor is not None else None,
        source="MANUAL_OVERRIDE",
        backtracking_detected=new_est.backtracking_detected if new_est is not None else None,
    )
    updated_estimates = tuple(
        [
            te
            for te in context.travel_estimates
            if not (
                te.from_item_id == request.from_item_id
                and te.to_item_id == request.to_item_id
                and te.mode == request.new_mode
            )
        ]
        + [new_estimate_record]
    )

    # Apply incoming_transport_mode without altering protected timing, fixity, or booking records.
    base_updated_items = tuple(
        replace(it, incoming_transport_mode=request.new_mode)
        if it.item_id == to_item.item_id
        else it
        for it in context.items
    )
    working_ctx = replace(context, items=base_updated_items, travel_estimates=updated_estimates)

    # Evaluate new_check_in_buffer_minutes on an evaluation-only copy so protected bookings
    # stay 100% immutable in the returned context.
    eval_ctx = working_ctx
    if request.new_check_in_buffer_minutes is not None:
        eval_items = tuple(
            replace(it, check_in_buffer_minutes=request.new_check_in_buffer_minutes)
            if it.item_id == to_item.item_id
            else it
            for it in working_ctx.items
        )
        eval_ctx = replace(working_ctx, items=eval_items)

    shifted_items: tuple[ShiftedItemDelta, ...] = ()
    unresolved_dst: tuple[str, ...] = ()
    ripple_unrepresentable_relative = False
    extra_red: list[ScheduleConflictFinding] = []
    if request.apply_ripple_shift and duration_delta is not None and duration_delta > 0:
        ripple_req = RippleShiftRequest(
            anchor_item_id=to_item.item_id,
            delta_minutes=duration_delta,
            scope_leg_id=to_item.leg_id,
            scope_day_index=to_item.day_index,
            scope_day_trip_id=to_item.day_trip_id,
            dst_resolutions=request.dst_resolutions,
        )
        ripple_prev, rippled_ctx = _compute_ripple_state(
            working_ctx, ripple_req, tz_provider=tz_provider
        )
        working_ctx = rippled_ctx
        eval_ctx = rippled_ctx
        if request.new_check_in_buffer_minutes is not None:
            eval_ctx = replace(
                rippled_ctx,
                items=tuple(
                    replace(it, check_in_buffer_minutes=request.new_check_in_buffer_minutes)
                    if it.item_id == to_item.item_id
                    else it
                    for it in rippled_ctx.items
                ),
            )
        shifted_items = ripple_prev.shifted_items
        unresolved_dst = ripple_prev.unresolved_dst_item_ids
        ripple_unrepresentable_relative = (
            "UNREPRESENTABLE_RELATIVE_DAY_START" in ripple_prev.blocking_reason_codes
        )
        diagnostics.extend(ripple_prev.diagnostics)
        extra_red.extend(
            r
            for r in ripple_prev.resulting_conflicts.red_errors
            if r.code == "DAY_BOUNDARY_OVERFLOW"
        )

    resulting_conflicts = evaluate_schedule_conflicts(
        eval_ctx,
        tz_provider=tz_provider,
        extra_red_findings=tuple(extra_red),
    )

    # EC-04.6: Explicit self-drive reminder when switching off a self-drive mode mid-day.
    if request.planned_mode in SELF_DRIVE_MODES and request.new_mode not in SELF_DRIVE_MODES:
        has_sd_warn = any(
            w.code == "SELF_DRIVE_VEHICLE_LEFT_BEHIND" for w in resulting_conflicts.yellow_warnings
        )
        if not has_sd_warn:
            sd_finding = make_conflict_finding(
                code="SELF_DRIVE_VEHICLE_LEFT_BEHIND",
                severity="YELLOW",
                affected_item_ids=(request.from_item_id, request.to_item_id),
                scope_key=f"self_drive_switch:{request.from_item_id}:{request.to_item_id}",
                material_inputs={
                    "new_mode": request.new_mode,
                    "parked_item_id": request.from_item_id,
                    "previous_mode": request.planned_mode,
                },
                details={
                    "new_mode": request.new_mode,
                    "parked_item_id": request.from_item_id,
                    "previous_mode": request.planned_mode,
                },
            )
            resulting_conflicts = replace(
                resulting_conflicts,
                yellow_warnings=tuple(
                    sorted(
                        [*resulting_conflicts.yellow_warnings, sd_finding],
                        key=lambda f: (f.code, f.affected_item_ids, f.finding_fingerprint),
                    )
                ),
            )

    requires_detach = (
        inter_leg_bk is not None
        and inter_leg_bk.is_hard_booking
        and inter_leg_bk.status == "ACTIVE"
    )
    blocking_codes: list[str] = []
    if unresolved_dst:
        blocking_codes.append("UNRESOLVED_DST_TIME")
    if ripple_unrepresentable_relative:
        blocking_codes.append("UNREPRESENTABLE_RELATIVE_DAY_START")
    if requires_detach and not request.confirm_hard_booking_detach:
        blocking_codes.append("HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED")
    if resulting_conflicts.red_errors and not request.confirm_keep_needs_review:
        blocking_codes.append("RED_CONFLICTS_REQUIRE_DECISION")

    effects: list[ProposedDomainEffect] = [
        ProposedDomainEffect(
            effect_type="SEGMENT_TRANSPORT_UPDATE",
            target_id=f"{request.from_item_id}->{request.to_item_id}",
            reason_code="LIVE_TRANSPORT_SWITCH",
            details=(
                ("from_item_id", request.from_item_id),
                ("new_duration_minutes", new_dur),
                ("new_mode", request.new_mode),
                ("planned_mode", request.planned_mode),
                ("to_item_id", request.to_item_id),
            ),
        )
    ]
    if new_trip_minor is not None or cost_delta_vs_planned is not None:
        effects.append(
            ProposedDomainEffect(
                effect_type="BUDGET_COST_IMPACT",
                target_id=f"{request.from_item_id}->{request.to_item_id}",
                reason_code="TRANSPORT_SWITCH_COST_DELTA",
                details=(
                    (
                        "cost_delta_vs_planned_minor_str",
                        str(cost_delta_vs_planned) if cost_delta_vs_planned is not None else None,
                    ),
                    (
                        "cost_delta_vs_realtime_quote_minor_str",
                        str(cost_delta_vs_quote) if cost_delta_vs_quote is not None else None,
                    ),
                    ("currency", context.trip_currency),
                    (
                        "new_cost_minor_str",
                        str(new_trip_minor) if new_trip_minor is not None else None,
                    ),
                ),
            )
        )
    if requires_detach and request.confirm_hard_booking_detach and inter_leg_bk is not None:
        effects.append(
            ProposedDomainEffect(
                effect_type="BOOKING_DETACH_INTENT",
                target_id=inter_leg_bk.booking_id,
                reason_code="INTER_LEG_TRANSPORT_SWITCH",
                details=(
                    ("booking_id", inter_leg_bk.booking_id),
                    ("external_vendor_cancelled", False),
                    ("target_status", "NEEDS_REVIEW"),
                ),
            )
        )
    if resulting_conflicts.red_errors and request.confirm_keep_needs_review:
        effects.append(
            ProposedDomainEffect(
                effect_type="NEEDS_REVIEW_FLAG",
                target_id=request.to_item_id,
                reason_code="TRANSPORT_SWITCH_KEEP_NEEDS_REVIEW",
                details=(
                    ("conflict_codes", sorted({r.code for r in resulting_conflicts.red_errors})),
                    ("item_id", request.to_item_id),
                ),
            )
        )

    sorted_diags = tuple(
        sorted(diagnostics, key=lambda d: (d.code, d.affected_item_ids, d.detail_key))
    )
    preview = TransportSwitchPreview(
        operation="TRANSPORT_SWITCH",
        rule_set_version=EXECUTION_RULE_SET_VERSION,
        tzdb_version=tzdb_version,
        trip_id=context.trip_id,
        plan_id=context.plan_id,
        trip_currency=context.trip_currency,
        source_revisions=context.source_revisions,
        preview_input_hash=preview_hash,
        from_item_id=request.from_item_id,
        to_item_id=request.to_item_id,
        planned_mode=request.planned_mode,
        new_mode=request.new_mode,
        planned_duration_minutes=planned_dur,
        new_duration_minutes=new_dur,
        duration_delta_minutes=duration_delta,
        planned_cost_trip_minor_str=(
            str(planned_trip_minor) if planned_trip_minor is not None else None
        ),
        realtime_quote_trip_minor_str=(
            str(quote_trip_minor) if quote_trip_minor is not None else None
        ),
        new_cost_trip_minor_str=str(new_trip_minor) if new_trip_minor is not None else None,
        cost_delta_vs_planned_minor_str=(
            str(cost_delta_vs_planned) if cost_delta_vs_planned is not None else None
        ),
        cost_delta_vs_realtime_quote_minor_str=(
            str(cost_delta_vs_quote) if cost_delta_vs_quote is not None else None
        ),
        combined_ripple_eligible=combined_ripple_eligible,
        requires_hard_booking_detach_confirmation=requires_detach,
        can_apply=(len(blocking_codes) == 0),
        blocking_reason_codes=tuple(sorted(set(blocking_codes))),
        shifted_items=shifted_items,
        unresolved_dst_item_ids=unresolved_dst,
        resulting_conflicts=resulting_conflicts,
        proposed_effects=_sort_effects(effects),
        diagnostics=sorted_diags,
    )
    return preview, working_ctx


def preview_transport_switch(
    context: ExecutionScheduleContext,
    request: TransportSwitchRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> TransportSwitchPreview:
    """Pure Phase-1 live transport switch preview (duration/cost deltas + conflicts)."""
    preview, _ = _compute_transport_switch_state(context, request, tz_provider=tz_provider)
    return preview


def preview_transport_switch_with_context(
    context: ExecutionScheduleContext,
    request: TransportSwitchRequest,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[TransportSwitchPreview, ExecutionScheduleContext]:
    """Pure Phase-1 live transport switch preview plus proposed context for server validation."""
    return _compute_transport_switch_state(context, request, tz_provider=tz_provider)


def apply_transport_switch(
    context: ExecutionScheduleContext,
    request: TransportSwitchRequest,
    preview: TransportSwitchPreview,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> ExecutionApplyResult:
    """Pure Phase-2 live transport switch apply with fail-closed revalidation."""
    fresh, proposed_ctx = _compute_transport_switch_state(context, request, tz_provider=tz_provider)
    _validate_preview_envelope(
        expected_operation="TRANSPORT_SWITCH",
        context=context,
        preview_operation=preview.operation,
        preview_rule_set_version=preview.rule_set_version,
        preview_trip_id=preview.trip_id,
        preview_plan_id=preview.plan_id,
        preview_source_revisions=preview.source_revisions,
        preview_input_hash=preview.preview_input_hash,
        fresh_input_hash=fresh.preview_input_hash,
    )
    if not fresh.can_apply:
        if "HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED" in fresh.blocking_reason_codes:
            raise ExecutionDomainError(
                "HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED",
                "Booked inter-leg transit switch requires explicit detachment confirmation.",
            )
        if fresh.unresolved_dst_item_ids:
            raise ExecutionDomainError(
                "UNRESOLVED_DST_TIME",
                f"DST resolution required for items: {', '.join(fresh.unresolved_dst_item_ids)}.",
            )
        raise ExecutionDomainError(
            "DECISION_REQUIRED",
            f"Transport Switch blocked by: {', '.join(fresh.blocking_reason_codes)}.",
            details={"blocking_reason_codes": list(fresh.blocking_reason_codes)},
        )
    return ExecutionApplyResult(
        updated_context=proposed_ctx,
        preview_input_hash=fresh.preview_input_hash,
        rule_set_version=EXECUTION_RULE_SET_VERSION,
        operation="TRANSPORT_SWITCH",
        proposed_effects=fresh.proposed_effects,
        resulting_conflicts=fresh.resulting_conflicts,
    )


__all__ = [
    "DisruptionDecisions",
    "DisruptionItemDecision",
    "DisruptionRecoveryPreview",
    "DisruptionRecoveryRequest",
    "DisruptionSuggestion",
    "ExecutionApplyResult",
    "ProposedDomainEffect",
    "RankedBackupCandidate",
    "RippleItemDecision",
    "RippleShiftDecisions",
    "RippleShiftPreview",
    "RippleShiftRequest",
    "ShiftedItemDelta",
    "TransportSwitchPreview",
    "TransportSwitchRequest",
    "apply_disruption_recovery",
    "apply_ripple_shift",
    "apply_transport_switch",
    "preview_disruption_recovery",
    "preview_disruption_recovery_with_context",
    "preview_ripple_shift",
    "preview_ripple_shift_with_context",
    "preview_transport_switch",
    "preview_transport_switch_with_context",
]
