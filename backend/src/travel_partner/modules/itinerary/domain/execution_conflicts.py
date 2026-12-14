"""Pure-Python schedule conflict evaluator (R1.2-B1 / BR-04.9, BR-04.10, EC-04.4, EC-04.6).

Evaluates non-dismissible Red errors (closed hours/holiday with trip-local overrides,
overlap/insufficient travel time, HardBooking & check-in buffer encroachment) and
configurable, individually dismissible Yellow warnings (peak hours, long travel, backtracking,
continuous density, missing meals, self-drive vehicle left behind), plus explicit unknown-data
diagnostics with deterministic ordering and zero side effects.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from travel_partner.modules.itinerary.domain.execution_types import (
    DINNER_WINDOW_END_MINUTE,
    DINNER_WINDOW_START_MINUTE,
    EXECUTION_RULE_SET_VERSION,
    LUNCH_WINDOW_END_MINUTE,
    LUNCH_WINDOW_START_MINUTE,
    RED_CONFLICT_CODES,
    SELF_DRIVE_MODES,
    BookingSnapshot,
    ConflictSeverity,
    ExecutionDomainError,
    ExecutionScheduleContext,
    ExecutionScheduleItem,
    GeoPoint,
    LegExecutionContext,
    LocalTimeWindow,
    PlaceAvailability,
    PlaceOpeningOverride,
    TransportMode,
    TravelEstimate,
    hash_canonical_payload,
    parse_iso_date_strict,
    parse_local_time_strict,
    parse_utc_instant_strict,
    round_non_negative_meters,
    validate_execution_context,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousLocalTimeError,
    NonexistentLocalTimeError,
    TzProvider,
    format_utc_iso,
    resolve_local_time,
)
from travel_partner.modules.places.domain.deduplication import haversine_distance_meters

FREE_REST_RESET_GAP_MINUTES = 30
MIN_FREE_REST_MEAL_OVERLAP_MINUTES = 30
BACKTRACKING_MIN_LEG_METERS = 500


@dataclass(frozen=True, slots=True)
class ResolvedExecutionItem:
    """Temporally resolved schedule item used internally for conflict & transform evaluation."""

    item: ExecutionScheduleItem
    start_utc: datetime | None
    end_utc: datetime | None
    start_utc_iso: str | None
    end_utc_iso: str | None
    local_date: str | None
    local_start_minute: int | None
    local_end_minute: int | None
    end_local_date: str | None
    offset_seconds: int | None
    fold: int | None
    effective_check_in_buffer_minutes: int
    local_start_second: int | None = None


@dataclass(frozen=True, slots=True)
class ScheduleConflictFinding:
    """Deterministic Red error or Yellow warning emitted by `evaluate_schedule_conflicts`."""

    code: str
    severity: ConflictSeverity
    dismissible: bool
    affected_item_ids: tuple[str, ...]
    finding_fingerprint: str
    input_revision_hash: str
    details: tuple[tuple[str, Any], ...] = ()

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "affected_item_ids": list(self.affected_item_ids),
            "code": self.code,
            "details": {k: v for k, v in sorted(self.details)},
            "dismissible": self.dismissible,
            "finding_fingerprint": self.finding_fingerprint,
            "input_revision_hash": self.input_revision_hash,
            "severity": self.severity,
        }


@dataclass(frozen=True, slots=True)
class ExecutionDiagnostic:
    """Explicit non-fabricating diagnostic (unknown hours/travel/location/mixed basis/etc.)."""

    code: str
    affected_item_ids: tuple[str, ...]
    detail_key: str
    details: tuple[tuple[str, Any], ...] = ()

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "affected_item_ids": list(self.affected_item_ids),
            "code": self.code,
            "detail_key": self.detail_key,
            "details": {k: v for k, v in sorted(self.details)},
        }


@dataclass(frozen=True, slots=True)
class ScheduleConflictEvaluation:
    """Complete deterministic output of `evaluate_schedule_conflicts`."""

    rule_set_version: str
    tzdb_version: str
    ordered_item_ids: tuple[str, ...]
    red_errors: tuple[ScheduleConflictFinding, ...]
    yellow_warnings: tuple[ScheduleConflictFinding, ...]
    dismissed_warnings: tuple[ScheduleConflictFinding, ...]
    diagnostics: tuple[ExecutionDiagnostic, ...]

    def to_canonical_dict(self) -> dict[str, Any]:
        return {
            "diagnostics": [d.to_canonical_dict() for d in self.diagnostics],
            "dismissed_warnings": [w.to_canonical_dict() for w in self.dismissed_warnings],
            "ordered_item_ids": list(self.ordered_item_ids),
            "red_errors": [r.to_canonical_dict() for r in self.red_errors],
            "rule_set_version": self.rule_set_version,
            "tzdb_version": self.tzdb_version,
            "yellow_warnings": [w.to_canonical_dict() for w in self.yellow_warnings],
        }


def make_conflict_finding(
    *,
    code: str,
    severity: ConflictSeverity,
    affected_item_ids: tuple[str, ...],
    scope_key: str,
    material_inputs: dict[str, Any],
    details: dict[str, Any],
) -> ScheduleConflictFinding:
    canonical_ids = tuple(affected_item_ids)
    fingerprint = hash_canonical_payload(
        {
            "affected_item_ids": list(canonical_ids),
            "code": code,
            "scope_key": scope_key,
        }
    )
    input_hash = hash_canonical_payload(
        {
            "code": code,
            "material_inputs": material_inputs,
        }
    )
    return ScheduleConflictFinding(
        code=code,
        severity=severity,
        dismissible=(severity == "YELLOW"),
        affected_item_ids=canonical_ids,
        finding_fingerprint=fingerprint,
        input_revision_hash=input_hash,
        details=tuple(sorted(details.items())),
    )


def resolve_execution_item(
    item: ExecutionScheduleItem,
    *,
    booking_by_id: dict[str, BookingSnapshot],
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> ResolvedExecutionItem:
    """Resolve an item's effective UTC/local interval using TIME-01 without guessing DST."""
    linked_bk = booking_by_id.get(item.booking_id) if item.booking_id is not None else None
    eff_buf = item.check_in_buffer_minutes
    if linked_bk is not None and linked_bk.check_in_buffer_minutes > eff_buf:
        eff_buf = linked_bk.check_in_buffer_minutes

    if item.time_basis == "FIXED_INSTANT":
        if item.start_utc is None or item.end_utc is None:
            raise ExecutionDomainError(
                "INVALID_TIME_VALUE",
                f"FIXED_INSTANT item {item.item_id} requires start_utc and end_utc.",
            )
        s_utc, s_iso = parse_utc_instant_strict(item.start_utc, "item.start_utc")
        e_utc, e_iso = parse_utc_instant_strict(item.end_utc, "item.end_utc")
        tz = tz_provider.get_tzinfo(item.iana_timezone)
        s_local = s_utc.astimezone(tz)
        e_local = e_utc.astimezone(tz)
        start_min = s_local.hour * 60 + s_local.minute
        day_diff = (e_local.date() - s_local.date()).days
        end_min = (
            day_diff * 1440 + e_local.hour * 60 + e_local.minute + (1 if e_local.second > 0 else 0)
        )
        off_td = s_local.utcoffset()
        off_sec = int(off_td.total_seconds()) if off_td is not None else 0
        return ResolvedExecutionItem(
            item=item,
            start_utc=s_utc,
            end_utc=e_utc,
            start_utc_iso=s_iso,
            end_utc_iso=e_iso,
            local_date=s_local.date().isoformat(),
            local_start_minute=start_min,
            local_end_minute=end_min,
            end_local_date=e_local.date().isoformat(),
            offset_seconds=off_sec,
            fold=s_local.fold,
            effective_check_in_buffer_minutes=eff_buf,
            local_start_second=s_local.hour * 3600 + s_local.minute * 60 + s_local.second,
        )

    if item.time_basis == "FIXED_LOCAL":
        if item.local_date is None or item.local_time is None:
            raise ExecutionDomainError(
                "INVALID_TIME_VALUE",
                f"FIXED_LOCAL item {item.item_id} requires local_date and local_time.",
            )
        l_date = parse_iso_date_strict(item.local_date, "item.local_date")
        l_time, _ = parse_local_time_strict(item.local_time, "item.local_time")
        try:
            cand = resolve_local_time(
                l_date,
                l_time,
                item.iana_timezone,
                ambiguous_policy=item.ambiguous_policy,
                nonexistent_policy=item.nonexistent_policy,
                tz_provider=tz_provider,
            )
        except (AmbiguousLocalTimeError, NonexistentLocalTimeError) as exc:
            raise ExecutionDomainError(
                "UNRESOLVED_DST_TIME",
                f"Item {item.item_id} has unresolved DST time ({exc.code}).",
                details={"dst_status": exc.code, "item_id": item.item_id},
            ) from exc
        s_utc = cand.utc_instant
        e_utc = s_utc + timedelta(minutes=item.duration_minutes)
        tz = tz_provider.get_tzinfo(item.iana_timezone)
        e_local = e_utc.astimezone(tz)
        start_min = cand.local_time.hour * 60 + cand.local_time.minute
        day_diff = (e_local.date() - cand.local_date).days
        end_min = (
            day_diff * 1440 + e_local.hour * 60 + e_local.minute + (1 if e_local.second > 0 else 0)
        )
        return ResolvedExecutionItem(
            item=item,
            start_utc=s_utc,
            end_utc=e_utc,
            start_utc_iso=format_utc_iso(s_utc),
            end_utc_iso=format_utc_iso(e_utc),
            local_date=cand.local_date.isoformat(),
            local_start_minute=start_min,
            local_end_minute=end_min,
            end_local_date=e_local.date().isoformat(),
            offset_seconds=cand.offset_seconds,
            fold=cand.fold,
            effective_check_in_buffer_minutes=eff_buf,
            local_start_second=(
                cand.local_time.hour * 3600 + cand.local_time.minute * 60 + cand.local_time.second
            ),
        )

    # RELATIVE_DAY: strictly NO fabricated UTC instants!
    if item.local_time is None:
        return ResolvedExecutionItem(
            item=item,
            start_utc=None,
            end_utc=None,
            start_utc_iso=None,
            end_utc_iso=None,
            local_date=None,
            local_start_minute=None,
            local_end_minute=None,
            end_local_date=None,
            offset_seconds=None,
            fold=None,
            effective_check_in_buffer_minutes=eff_buf,
        )
    l_time, _ = parse_local_time_strict(item.local_time, "item.local_time")
    start_min = l_time.hour * 60 + l_time.minute
    start_sec = l_time.hour * 3600 + l_time.minute * 60 + l_time.second
    end_min = start_min + item.duration_minutes
    return ResolvedExecutionItem(
        item=item,
        start_utc=None,
        end_utc=None,
        start_utc_iso=None,
        end_utc_iso=None,
        local_date=None,
        local_start_minute=start_min,
        local_end_minute=end_min,
        end_local_date=None,
        offset_seconds=None,
        fold=None,
        effective_check_in_buffer_minutes=eff_buf,
        local_start_second=start_sec,
    )


def _ceil_minutes_from_seconds(seconds: float) -> int:
    if seconds <= 0.0:
        return 0
    return math.ceil(seconds / 60.0)


def _resolve_item_location(
    item: ExecutionScheduleItem,
    avail: PlaceAvailability | None,
) -> GeoPoint | None:
    if item.location is not None:
        return item.location
    if avail is not None:
        return avail.location
    return None


def _is_geometry_backtracking(a: GeoPoint, b: GeoPoint, c: GeoPoint) -> tuple[bool, int, int, int]:
    """Pure great-circle backtracking detector without external routing providers."""
    d_ab = round_non_negative_meters(
        haversine_distance_meters(a.lat_deg, a.lon_deg, b.lat_deg, b.lon_deg)
    )
    d_bc = round_non_negative_meters(
        haversine_distance_meters(b.lat_deg, b.lon_deg, c.lat_deg, c.lon_deg)
    )
    d_ac = round_non_negative_meters(
        haversine_distance_meters(a.lat_deg, a.lon_deg, c.lat_deg, c.lon_deg)
    )
    # Integer comparison: (d_ab + d_bc) * 2 > 3 * max(d_ac, 1) <=> detour ratio > 1.5
    is_back = (
        d_ab >= BACKTRACKING_MIN_LEG_METERS
        and d_bc >= BACKTRACKING_MIN_LEG_METERS
        and d_ac < d_ab
        and (d_ab + d_bc) * 2 > 3 * max(d_ac, 1)
    )
    return is_back, d_ab, d_bc, d_ac


def _normalized_overnight_tails(windows: tuple[LocalTimeWindow, ...]) -> list[LocalTimeWindow]:
    tails: list[LocalTimeWindow] = []
    for w in windows:
        if w.end_minute > 1440:
            tails.append(LocalTimeWindow(max(0, w.start_minute - 1440), w.end_minute - 1440))
        else:
            tails.append(w)
    return tails


def _decompose_visit_local_second_segments(
    res: ResolvedExecutionItem,
    *,
    tz_provider: TzProvider,
) -> tuple[tuple[int, int], ...]:
    """Decompose a dated visit `[start_utc, end_utc)` into constant-offset local-second segments.

    Splitting at every exact UTC offset transition inside `(start_utc, end_utc)` guarantees
    whole-visit opening and peak-hour evaluation across DST folds and spring-forward gaps.
    """
    if res.start_utc is None or res.end_utc is None or res.local_date is None:
        return ()
    start_sec = int(res.start_utc.timestamp())
    end_sec = int(res.end_utc.timestamp())
    if end_sec <= start_sec:
        return ()

    d = parse_iso_date_strict(res.local_date, "local_date")
    base_epoch_sec = int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())
    tz = tz_provider.get_tzinfo(res.item.iana_timezone)

    def _offset_at(epoch_sec: int) -> int:
        off_td = datetime.fromtimestamp(epoch_sec, tz=UTC).astimezone(tz).utcoffset()
        return int(off_td.total_seconds()) if off_td is not None else 0

    segments: list[tuple[int, int]] = []
    t_cur = start_sec
    off_cur = _offset_at(t_cur)
    last_inside = end_sec - 1
    prev_t = t_cur
    step = 1800

    while prev_t < last_inside:
        probe = min(prev_t + step, last_inside)
        probe_off = _offset_at(probe)
        if probe_off != off_cur:
            lo, hi = prev_t, probe
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if _offset_at(mid) == off_cur:
                    lo = mid
                else:
                    hi = mid
            t_trans = hi
            seg_start = (t_cur + off_cur) - base_epoch_sec
            segments.append((seg_start, seg_start + (t_trans - t_cur)))
            t_cur = t_trans
            off_cur = _offset_at(t_trans)
            prev_t = t_trans
        else:
            prev_t = probe

    final_start = (t_cur + off_cur) - base_epoch_sec
    segments.append((final_start, final_start + (end_sec - t_cur)))
    return tuple(segments)


def _is_visit_contained_in_windows(
    segments: tuple[tuple[int, int], ...],
    windows: list[LocalTimeWindow],
) -> bool:
    """Return True iff every constant-offset sub-interval lies within a single opening window."""
    if not segments:
        return False
    return any(
        all(
            w.start_minute * 60 <= seg_s and seg_e <= w.end_minute * 60 for seg_s, seg_e in segments
        )
        for w in windows
    )


def _peak_overlap_minutes(
    segments: tuple[tuple[int, int], ...],
    peak_window: LocalTimeWindow,
) -> int:
    """Compute exact real elapsed minutes of overlap across all constant-offset segments."""
    pw_s = peak_window.start_minute * 60
    pw_e = peak_window.end_minute * 60
    overlap_sec = 0
    for seg_s, seg_e in segments:
        part = min(seg_e, pw_e) - max(seg_s, pw_s)
        if part > 0:
            overlap_sec += part
    return (overlap_sec + 59) // 60 if overlap_sec > 0 else 0


def _select_override(
    overrides_by_key: dict[tuple[str, str], PlaceOpeningOverride],
    place_id: str,
    local_date: str,
) -> PlaceOpeningOverride | None:
    exact = overrides_by_key.get((place_id, local_date))
    if exact is not None:
        return exact
    return overrides_by_key.get((place_id, "*"))


def _lookup_travel_estimate(
    estimates_by_key: dict[tuple[str, str, str], TravelEstimate],
    from_item_id: str,
    to_item_id: str,
    selected_mode: TransportMode,
) -> TravelEstimate | None:
    return estimates_by_key.get((from_item_id, to_item_id, selected_mode))


def evaluate_schedule_conflicts(
    context: ExecutionScheduleContext,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    extra_red_findings: tuple[ScheduleConflictFinding, ...] = (),
) -> ScheduleConflictEvaluation:
    """Evaluate all Red errors, Yellow warnings, dismissals, and diagnostics deterministically."""
    tzdb_version = validate_execution_context(context, tz_provider=tz_provider)

    leg_by_id: dict[str, LegExecutionContext] = {lg.leg_id: lg for lg in context.legs}
    booking_by_id: dict[str, BookingSnapshot] = {bk.booking_id: bk for bk in context.bookings}
    avail_by_key: dict[tuple[str, str], PlaceAvailability] = {
        (pa.place_id, pa.local_date): pa for pa in context.place_availabilities
    }
    override_by_key: dict[tuple[str, str], PlaceOpeningOverride] = {
        (ov.place_id, ov.local_date): ov for ov in context.opening_overrides
    }
    estimate_by_key: dict[tuple[str, str, str], TravelEstimate] = {
        (te.from_item_id, te.to_item_id, te.mode): te for te in context.travel_estimates
    }

    active_items = [
        it
        for it in context.items
        if it.schedule_status in ("SCHEDULED", "NEEDS_REVIEW") and it.execution_status != "SKIPPED"
    ]

    resolved_items: list[ResolvedExecutionItem] = [
        resolve_execution_item(it, booking_by_id=booking_by_id, tz_provider=tz_provider)
        for it in active_items
    ]

    dated_items = [r for r in resolved_items if r.start_utc is not None and r.end_utc is not None]
    relative_items = [r for r in resolved_items if r.item.time_basis == "RELATIVE_DAY"]

    red_findings: list[ScheduleConflictFinding] = list(extra_red_findings)
    yellow_candidates: list[ScheduleConflictFinding] = []
    diagnostics: list[ExecutionDiagnostic] = []

    if dated_items and relative_items:
        rel_ids = tuple(sorted(r.item.item_id for r in relative_items))
        diagnostics.append(
            ExecutionDiagnostic(
                code="MIXED_TIME_BASIS_UNCOMPARABLE",
                affected_item_ids=rel_ids,
                detail_key="mixed_dated_and_relative",
                details=(
                    ("dated_count", len(dated_items)),
                    ("relative_count", len(relative_items)),
                ),
            )
        )

    for rel in relative_items:
        if rel.local_start_minute is None:
            diagnostics.append(
                ExecutionDiagnostic(
                    code="RELATIVE_DAY_UNMATERIALIZED",
                    affected_item_ids=(rel.item.item_id,),
                    detail_key=f"relative_no_time:{rel.item.item_id}",
                    details=(("day_index", rel.item.day_index),),
                )
            )
        elif not dated_items:
            diagnostics.append(
                ExecutionDiagnostic(
                    code="RELATIVE_DAY_UNMATERIALIZED",
                    affected_item_ids=(rel.item.item_id,),
                    detail_key=f"relative_no_utc:{rel.item.item_id}",
                    details=(("day_index", rel.item.day_index),),
                )
            )

    # Sort dated items strictly by UTC instant, never lexicographic wall clock!
    dated_ordered = sorted(
        dated_items,
        key=lambda r: (
            r.start_utc or datetime.min.replace(tzinfo=None),
            r.end_utc or datetime.min.replace(tzinfo=None),
            r.item.item_id,
        ),
    )
    relative_ordered = sorted(
        relative_items,
        key=lambda r: (
            r.item.day_index,
            r.local_start_second if r.local_start_second is not None else 999999,
            r.item.item_id,
        ),
    )
    ordered_item_ids = tuple(
        [r.item.item_id for r in dated_ordered] + [r.item.item_id for r in relative_ordered]
    )

    avail_rev = context.source_revisions.availability_revision
    travel_rev = context.source_revisions.travel_estimates_revision

    # 1. Per-item availability (PLACE_CLOSED Red) & peak hours (PEAK_HOURS_OVERLAP Yellow)
    avail_for_item: dict[str, PlaceAvailability | None] = {}
    for res in dated_ordered:
        it = res.item
        if res.local_date is None or res.local_start_minute is None or res.local_end_minute is None:
            continue

        if it.kind == "FREE_REST" or it.place_id is None:
            avail_for_item[it.item_id] = None
            continue

        avail = avail_by_key.get((it.place_id, res.local_date))
        avail_for_item[it.item_id] = avail
        override = _select_override(override_by_key, it.place_id, res.local_date)
        visit_segments = _decompose_visit_local_second_segments(res, tz_provider=tz_provider)

        # Effective opening hours: trip-only override takes strict precedence.
        if override is not None:
            if override.is_closed:
                red_findings.append(
                    make_conflict_finding(
                        code="PLACE_CLOSED",
                        severity="RED",
                        affected_item_ids=(it.item_id,),
                        scope_key=f"closed:{it.item_id}:{res.local_date}",
                        material_inputs={
                            "availability_revision": avail_rev,
                            "item_end_utc": res.end_utc_iso,
                            "item_start_utc": res.start_utc_iso,
                            "override": override.to_canonical_dict(),
                            "place_id": it.place_id,
                        },
                        details={
                            "local_date": res.local_date,
                            "override_reason": override.reason,
                            "place_id": it.place_id,
                            "reason": "TRIP_OVERRIDE_CLOSED",
                            "used_trip_override": True,
                        },
                    )
                )
            else:
                overnight_tails = (
                    _normalized_overnight_tails(avail.previous_day_overnight_windows)
                    if avail is not None
                    else []
                )
                windows = list(override.windows) + overnight_tails
                contained = _is_visit_contained_in_windows(visit_segments, windows)
                if not contained:
                    red_findings.append(
                        make_conflict_finding(
                            code="PLACE_CLOSED",
                            severity="RED",
                            affected_item_ids=(it.item_id,),
                            scope_key=f"closed:{it.item_id}:{res.local_date}",
                            material_inputs={
                                "availability_revision": avail_rev,
                                "item_end_utc": res.end_utc_iso,
                                "item_start_utc": res.start_utc_iso,
                                "override": override.to_canonical_dict(),
                                "place_id": it.place_id,
                            },
                            details={
                                "local_date": res.local_date,
                                "override_reason": override.reason,
                                "place_id": it.place_id,
                                "reason": "OUTSIDE_OPENING_HOURS",
                                "used_trip_override": True,
                                "visit_end_minute": res.local_end_minute,
                                "visit_start_minute": res.local_start_minute,
                            },
                        )
                    )
        elif avail is None or avail.status == "UNKNOWN":
            diagnostics.append(
                ExecutionDiagnostic(
                    code="MISSING_OPENING_HOURS",
                    affected_item_ids=(it.item_id,),
                    detail_key=f"missing_hours:{it.place_id}:{res.local_date}",
                    details=(("local_date", res.local_date), ("place_id", it.place_id)),
                )
            )
        elif avail.status in ("KNOWN_CLOSED_HOLIDAY", "KNOWN_CLOSED_REGULAR"):
            reason = "HOLIDAY" if avail.status == "KNOWN_CLOSED_HOLIDAY" else "REGULAR_CLOSED"
            red_findings.append(
                make_conflict_finding(
                    code="PLACE_CLOSED",
                    severity="RED",
                    affected_item_ids=(it.item_id,),
                    scope_key=f"closed:{it.item_id}:{res.local_date}",
                    material_inputs={
                        "availability_revision": avail_rev,
                        "item_end_utc": res.end_utc_iso,
                        "item_start_utc": res.start_utc_iso,
                        "place_id": it.place_id,
                        "status": avail.status,
                    },
                    details={
                        "local_date": res.local_date,
                        "place_id": it.place_id,
                        "reason": reason,
                        "used_trip_override": False,
                    },
                )
            )
        else:
            windows = list(avail.opening_windows) + _normalized_overnight_tails(
                avail.previous_day_overnight_windows
            )
            contained = _is_visit_contained_in_windows(visit_segments, windows)
            if not contained:
                red_findings.append(
                    make_conflict_finding(
                        code="PLACE_CLOSED",
                        severity="RED",
                        affected_item_ids=(it.item_id,),
                        scope_key=f"closed:{it.item_id}:{res.local_date}",
                        material_inputs={
                            "availability_revision": avail_rev,
                            "item_end_utc": res.end_utc_iso,
                            "item_start_utc": res.start_utc_iso,
                            "opening_windows": [w.to_canonical_dict() for w in windows],
                            "place_id": it.place_id,
                        },
                        details={
                            "local_date": res.local_date,
                            "place_id": it.place_id,
                            "reason": "OUTSIDE_OPENING_HOURS",
                            "used_trip_override": False,
                            "visit_end_minute": res.local_end_minute,
                            "visit_start_minute": res.local_start_minute,
                        },
                    )
                )

        # Peak hours overlap (Yellow, configurable)
        if (
            context.warning_settings.peak_overlap_enabled
            and avail is not None
            and avail.peak_windows
        ):
            max_overlap = 0
            for pw in avail.peak_windows:
                overlap = _peak_overlap_minutes(visit_segments, pw)
                if overlap > max_overlap:
                    max_overlap = overlap
            if max_overlap > 0:
                yellow_candidates.append(
                    make_conflict_finding(
                        code="PEAK_HOURS_OVERLAP",
                        severity="YELLOW",
                        affected_item_ids=(it.item_id,),
                        scope_key=f"peak:{it.item_id}:{res.local_date}",
                        material_inputs={
                            "availability_revision": avail_rev,
                            "item_end_utc": res.end_utc_iso,
                            "item_start_utc": res.start_utc_iso,
                            "overlap_minutes": max_overlap,
                            "place_id": it.place_id,
                        },
                        details={
                            "local_date": res.local_date,
                            "overlap_minutes": max_overlap,
                            "place_id": it.place_id,
                        },
                    )
                )

    # 2. Pairwise direct overlaps + consecutive travel-time, HardBooking encroachment,
    #    long-travel, backtracking, and self-drive reminders across dated timeline.
    emitted_pair_red: set[tuple[str, str]] = set()
    for idx in range(len(dated_ordered) - 1):
        prev = dated_ordered[idx]
        curr = dated_ordered[idx + 1]
        if prev.end_utc is None or curr.start_utc is None:
            continue

        curr_leg = leg_by_id[curr.item.leg_id]
        selected_mode: TransportMode = (
            curr.item.incoming_transport_mode
            if curr.item.incoming_transport_mode is not None
            else curr_leg.default_transport_mode
        )
        estimate = _lookup_travel_estimate(
            estimate_by_key, prev.item.item_id, curr.item.item_id, selected_mode
        )
        same_day_leg = (
            prev.item.leg_id == curr.item.leg_id and prev.item.day_index == curr.item.day_index
        )
        travel_minutes = estimate.duration_minutes if estimate is not None else None
        needs_travel = (
            (same_day_leg or estimate is not None)
            and prev.item.kind != "FREE_REST"
            and curr.item.kind != "FREE_REST"
            and not (
                prev.item.place_id is not None
                and curr.item.place_id is not None
                and prev.item.place_id == curr.item.place_id
            )
        )
        if travel_minutes is None and needs_travel:
            diagnostics.append(
                ExecutionDiagnostic(
                    code="MISSING_TRAVEL_ESTIMATE",
                    affected_item_ids=(prev.item.item_id, curr.item.item_id),
                    detail_key=f"missing_travel:{prev.item.item_id}:{curr.item.item_id}:{selected_mode}",
                    details=(("mode", selected_mode),),
                )
            )

        effective_travel_min = travel_minutes if travel_minutes is not None else 0
        arrival_utc = prev.end_utc + timedelta(minutes=effective_travel_min)
        pair_key = (prev.item.item_id, curr.item.item_id)

        if curr.item.fixity == "HARD_BOOKING":
            deadline_utc = curr.start_utc - timedelta(
                minutes=curr.effective_check_in_buffer_minutes
            )
            if arrival_utc > deadline_utc:
                encroach_min = _ceil_minutes_from_seconds(
                    (arrival_utc - deadline_utc).total_seconds()
                )
                emitted_pair_red.add(pair_key)
                red_findings.append(
                    make_conflict_finding(
                        code="HARD_BOOKING_ENCROACHMENT",
                        severity="RED",
                        affected_item_ids=(prev.item.item_id, curr.item.item_id),
                        scope_key=f"hb:{prev.item.item_id}:{curr.item.item_id}",
                        material_inputs={
                            "buffer_minutes": curr.effective_check_in_buffer_minutes,
                            "curr_start_utc": curr.start_utc_iso,
                            "prev_end_utc": prev.end_utc_iso,
                            "selected_mode": selected_mode,
                            "travel_minutes": travel_minutes,
                        },
                        details={
                            "booking_id": curr.item.booking_id,
                            "check_in_buffer_minutes": curr.effective_check_in_buffer_minutes,
                            "encroachment_minutes": encroach_min,
                            "selected_mode": selected_mode,
                            "travel_minutes": travel_minutes,
                        },
                    )
                )
        else:
            if arrival_utc > curr.start_utc:
                deficit_min = _ceil_minutes_from_seconds(
                    (arrival_utc - curr.start_utc).total_seconds()
                )
                emitted_pair_red.add(pair_key)
                red_findings.append(
                    make_conflict_finding(
                        code="SCHEDULE_OVERLAP_OR_TRAVEL_GAP",
                        severity="RED",
                        affected_item_ids=(prev.item.item_id, curr.item.item_id),
                        scope_key=f"gap:{prev.item.item_id}:{curr.item.item_id}",
                        material_inputs={
                            "curr_start_utc": curr.start_utc_iso,
                            "prev_end_utc": prev.end_utc_iso,
                            "selected_mode": selected_mode,
                            "travel_minutes": travel_minutes,
                        },
                        details={
                            "deficit_minutes": deficit_min,
                            "selected_mode": selected_mode,
                            "travel_minutes": travel_minutes,
                        },
                    )
                )

        # Long travel segment (Yellow, strictly > threshold)
        if (
            context.warning_settings.long_travel_enabled
            and travel_minutes is not None
            and travel_minutes > context.warning_settings.long_travel_minutes
        ):
            yellow_candidates.append(
                make_conflict_finding(
                    code="LONG_TRAVEL_SEGMENT",
                    severity="YELLOW",
                    affected_item_ids=(prev.item.item_id, curr.item.item_id),
                    scope_key=f"long_travel:{prev.item.item_id}:{curr.item.item_id}",
                    material_inputs={
                        "mode": selected_mode,
                        "settings_threshold": context.warning_settings.long_travel_minutes,
                        "travel_estimates_revision": travel_rev,
                        "travel_minutes": travel_minutes,
                    },
                    details={
                        "mode": selected_mode,
                        "threshold_minutes": context.warning_settings.long_travel_minutes,
                        "travel_minutes": travel_minutes,
                    },
                )
            )

    # Non-adjacent direct overlaps (e.g., long item spanning across multiple later items)
    for i in range(len(dated_ordered)):
        a = dated_ordered[i]
        if a.end_utc is None:
            continue
        for j in range(i + 2, len(dated_ordered)):
            b = dated_ordered[j]
            if b.start_utc is None:
                continue
            if (a.item.item_id, b.item.item_id) in emitted_pair_red:
                continue
            if b.item.fixity == "HARD_BOOKING":
                deadline = b.start_utc - timedelta(minutes=b.effective_check_in_buffer_minutes)
                if a.end_utc > deadline:
                    encroach_min = _ceil_minutes_from_seconds(
                        (a.end_utc - deadline).total_seconds()
                    )
                    red_findings.append(
                        make_conflict_finding(
                            code="HARD_BOOKING_ENCROACHMENT",
                            severity="RED",
                            affected_item_ids=(a.item.item_id, b.item.item_id),
                            scope_key=f"hb:{a.item.item_id}:{b.item.item_id}",
                            material_inputs={
                                "a_end_utc": a.end_utc_iso,
                                "b_start_utc": b.start_utc_iso,
                                "buffer_minutes": b.effective_check_in_buffer_minutes,
                            },
                            details={
                                "booking_id": b.item.booking_id,
                                "check_in_buffer_minutes": b.effective_check_in_buffer_minutes,
                                "encroachment_minutes": encroach_min,
                                "selected_mode": None,
                                "travel_minutes": None,
                            },
                        )
                    )
            elif a.end_utc > b.start_utc:
                deficit_min = _ceil_minutes_from_seconds((a.end_utc - b.start_utc).total_seconds())
                red_findings.append(
                    make_conflict_finding(
                        code="SCHEDULE_OVERLAP_OR_TRAVEL_GAP",
                        severity="RED",
                        affected_item_ids=(a.item.item_id, b.item.item_id),
                        scope_key=f"gap:{a.item.item_id}:{b.item.item_id}",
                        material_inputs={
                            "a_end_utc": a.end_utc_iso,
                            "b_start_utc": b.start_utc_iso,
                        },
                        details={
                            "deficit_minutes": deficit_min,
                            "selected_mode": None,
                            "travel_minutes": None,
                        },
                    )
                )

    # 3. Same-leg / same-local-date checks: backtracking, density, meals, self-drive.
    by_leg_day: dict[tuple[str, str], list[ResolvedExecutionItem]] = {}
    for res in dated_ordered:
        if res.local_date is None:
            continue
        by_leg_day.setdefault((res.item.leg_id, res.local_date), []).append(res)

    for (leg_id, local_date), day_items in sorted(by_leg_day.items()):
        leg = leg_by_id[leg_id]

        # 3a. Backtracking (Yellow, supplied evidence or pure Haversine geometry)
        if context.warning_settings.backtracking_enabled:
            place_items = [r for r in day_items if r.item.kind != "FREE_REST"]
            for idx in range(len(place_items) - 2):
                a_res = place_items[idx]
                b_res = place_items[idx + 1]
                c_res = place_items[idx + 2]
                c_mode: TransportMode = (
                    c_res.item.incoming_transport_mode
                    if c_res.item.incoming_transport_mode is not None
                    else leg.default_transport_mode
                )
                est_bc = _lookup_travel_estimate(
                    estimate_by_key, b_res.item.item_id, c_res.item.item_id, c_mode
                )
                flagged = False
                source_kind = "GEOMETRY"
                dist_details: dict[str, Any] = {}
                if est_bc is not None and est_bc.backtracking_detected is not None:
                    flagged = est_bc.backtracking_detected
                    source_kind = "SUPPLIED_EVIDENCE"
                else:
                    loc_a = _resolve_item_location(
                        a_res.item, avail_for_item.get(a_res.item.item_id)
                    )
                    loc_b = _resolve_item_location(
                        b_res.item, avail_for_item.get(b_res.item.item_id)
                    )
                    loc_c = _resolve_item_location(
                        c_res.item, avail_for_item.get(c_res.item.item_id)
                    )
                    if loc_a is not None and loc_b is not None and loc_c is not None:
                        flagged, d_ab, d_bc, d_ac = _is_geometry_backtracking(loc_a, loc_b, loc_c)
                        dist_details = {
                            "distance_ab_meters": d_ab,
                            "distance_ac_meters": d_ac,
                            "distance_bc_meters": d_bc,
                        }
                if flagged:
                    bt_ids = (a_res.item.item_id, b_res.item.item_id, c_res.item.item_id)
                    yellow_candidates.append(
                        make_conflict_finding(
                            code="ROUTE_BACKTRACKING",
                            severity="YELLOW",
                            affected_item_ids=bt_ids,
                            scope_key=(
                                f"backtrack:{leg_id}:{local_date}:"
                                f"{a_res.item.item_id}:{b_res.item.item_id}:{c_res.item.item_id}"
                            ),
                            material_inputs={
                                "ids": list(bt_ids),
                                "source": source_kind,
                                "travel_estimates_revision": travel_rev,
                                **dist_details,
                            },
                            details={
                                "local_date": local_date,
                                "source": source_kind,
                                **dist_details,
                            },
                        )
                    )

        # 3b. Self-drive left behind mid-day (EC-04.6)
        last_self_drive_item: str | None = None
        last_self_drive_mode: str | None = None
        for idx, curr_r in enumerate(day_items):
            if idx == 0 and curr_r.item.incoming_transport_mode is None:
                continue
            mode = (
                curr_r.item.incoming_transport_mode
                if curr_r.item.incoming_transport_mode is not None
                else leg.default_transport_mode
            )
            if mode in SELF_DRIVE_MODES:
                last_self_drive_item = curr_r.item.item_id
                last_self_drive_mode = mode
            elif last_self_drive_item is not None and mode not in SELF_DRIVE_MODES:
                yellow_candidates.append(
                    make_conflict_finding(
                        code="SELF_DRIVE_VEHICLE_LEFT_BEHIND",
                        severity="YELLOW",
                        affected_item_ids=(last_self_drive_item, curr_r.item.item_id),
                        scope_key=f"self_drive:{leg_id}:{local_date}:{last_self_drive_item}:{curr_r.item.item_id}",
                        material_inputs={
                            "new_mode": mode,
                            "parked_item_id": last_self_drive_item,
                            "previous_mode": last_self_drive_mode,
                        },
                        details={
                            "local_date": local_date,
                            "new_mode": mode,
                            "parked_item_id": last_self_drive_item,
                            "previous_mode": last_self_drive_mode,
                        },
                    )
                )
                last_self_drive_item = None
                last_self_drive_mode = None

        # 3c. Continuous dense schedule (Yellow, strictly > continuous_density_hours * 60)
        if context.warning_settings.continuous_density_enabled:
            threshold_hours = context.warning_settings.continuous_density_hours
            threshold_min = threshold_hours * 60
            streak: list[ResolvedExecutionItem] = []

            def _flush_streak(
                cur_streak: list[ResolvedExecutionItem],
                *,
                cur_leg_id: str = leg_id,
                cur_local_date: str = local_date,
                cur_threshold_hours: int = threshold_hours,
                cur_threshold_min: int = threshold_min,
            ) -> None:
                if not cur_streak:
                    return
                s0 = cur_streak[0].start_utc
                if s0 is None:
                    return
                e_max = max(x.end_utc for x in cur_streak if x.end_utc is not None)
                span_min = int((e_max - s0).total_seconds() // 60)
                if span_min > cur_threshold_min:
                    streak_ids = tuple(x.item.item_id for x in cur_streak)
                    yellow_candidates.append(
                        make_conflict_finding(
                            code="CONTINUOUS_DENSE_SCHEDULE",
                            severity="YELLOW",
                            affected_item_ids=streak_ids,
                            scope_key=f"dense:{cur_leg_id}:{cur_local_date}:{streak_ids[0]}",
                            material_inputs={
                                "continuous_minutes": span_min,
                                "item_ids": list(streak_ids),
                                "threshold_minutes": cur_threshold_min,
                            },
                            details={
                                "continuous_minutes": span_min,
                                "local_date": cur_local_date,
                                "threshold_hours": cur_threshold_hours,
                                "threshold_minutes": cur_threshold_min,
                            },
                        )
                    )

            for r in day_items:
                avail = avail_for_item.get(r.item.item_id)
                is_break = (
                    r.item.kind == "FREE_REST"
                    or r.item.is_meal
                    or (avail is not None and avail.is_meal_venue)
                )
                if is_break:
                    _flush_streak(streak)
                    streak = []
                    continue
                if streak:
                    prev_r = streak[-1]
                    if prev_r.end_utc is None or r.start_utc is None:
                        continue
                    mode = (
                        r.item.incoming_transport_mode
                        if r.item.incoming_transport_mode is not None
                        else leg.default_transport_mode
                    )
                    est = _lookup_travel_estimate(
                        estimate_by_key, prev_r.item.item_id, r.item.item_id, mode
                    )
                    tr_min = (
                        est.duration_minutes if (est and est.duration_minutes is not None) else 0
                    )
                    gap_min = int((r.start_utc - prev_r.end_utc).total_seconds() // 60) - tr_min
                    if gap_min >= FREE_REST_RESET_GAP_MINUTES:
                        _flush_streak(streak)
                        streak = [r]
                    else:
                        streak.append(r)
                else:
                    streak = [r]
            _flush_streak(streak)

        # 3d. Missing meal windows (Lunch 11:00-14:00, Dinner 18:00-21:00)
        if context.warning_settings.missing_meal_enabled:
            non_rest = [r for r in day_items if r.item.kind != "FREE_REST"]
            if non_rest:
                for slot_name, w_start, w_end in (
                    ("LUNCH", LUNCH_WINDOW_START_MINUTE, LUNCH_WINDOW_END_MINUTE),
                    ("DINNER", DINNER_WINDOW_START_MINUTE, DINNER_WINDOW_END_MINUTE),
                ):
                    overlapping_non_rest = [
                        r
                        for r in non_rest
                        if r.local_start_minute is not None
                        and r.local_end_minute is not None
                        and r.local_start_minute < w_end
                        and r.local_end_minute > w_start
                    ]
                    if not overlapping_non_rest:
                        continue

                    satisfied = False
                    for r in day_items:
                        if r.local_start_minute is None or r.local_end_minute is None:
                            continue
                        overlap = min(r.local_end_minute, w_end) - max(
                            r.local_start_minute, w_start
                        )
                        if overlap <= 0:
                            continue
                        avail = avail_for_item.get(r.item.item_id)
                        if r.item.is_meal or (avail is not None and avail.is_meal_venue):
                            satisfied = True
                            break
                        if r.item.kind == "COMPOSITE_TOUR" and r.item.meals_included:
                            satisfied = True
                            break
                        if (
                            r.item.kind == "FREE_REST"
                            and overlap >= MIN_FREE_REST_MEAL_OVERLAP_MINUTES
                        ):
                            satisfied = True
                            break
                    if not satisfied:
                        meal_ids = tuple(r.item.item_id for r in overlapping_non_rest)
                        yellow_candidates.append(
                            make_conflict_finding(
                                code="MISSING_MEAL_WINDOW",
                                severity="YELLOW",
                                affected_item_ids=meal_ids,
                                scope_key=f"meal:{leg_id}:{local_date}:{slot_name}",
                                material_inputs={
                                    "item_ids": list(meal_ids),
                                    "local_date": local_date,
                                    "meal_slot": slot_name,
                                    "window_end": w_end,
                                    "window_start": w_start,
                                },
                                details={
                                    "local_date": local_date,
                                    "meal_slot": slot_name,
                                    "window_end_minute": w_end,
                                    "window_start_minute": w_start,
                                },
                            )
                        )

    # 4. Apply individual Yellow warning dismissals (NEVER suppress Red errors!)
    dismissal_keys: set[tuple[str, str]] = set()
    red_fingerprints = {r.finding_fingerprint for r in red_findings}
    for dis in context.dismissals:
        if dis.finding_code in RED_CONFLICT_CODES or dis.finding_fingerprint in red_fingerprints:
            diagnostics.append(
                ExecutionDiagnostic(
                    code="RED_ERROR_NOT_DISMISSIBLE",
                    affected_item_ids=(),
                    detail_key=f"red_dismiss_rejected:{dis.finding_fingerprint}",
                    details=(
                        ("finding_code", dis.finding_code),
                        ("finding_fingerprint", dis.finding_fingerprint),
                    ),
                )
            )
            continue
        dismissal_keys.add((dis.finding_fingerprint, dis.input_revision_hash))

    active_yellow: list[ScheduleConflictFinding] = []
    dismissed_yellow: list[ScheduleConflictFinding] = []
    for y in yellow_candidates:
        if (y.finding_fingerprint, y.input_revision_hash) in dismissal_keys:
            dismissed_yellow.append(y)
        else:
            active_yellow.append(y)

    # Deterministic sorting for all collections
    sorted_red = tuple(
        sorted(red_findings, key=lambda f: (f.code, f.affected_item_ids, f.finding_fingerprint))
    )
    sorted_yellow = tuple(
        sorted(active_yellow, key=lambda f: (f.code, f.affected_item_ids, f.finding_fingerprint))
    )
    sorted_dismissed = tuple(
        sorted(dismissed_yellow, key=lambda f: (f.code, f.affected_item_ids, f.finding_fingerprint))
    )
    sorted_diags = tuple(
        sorted(diagnostics, key=lambda d: (d.code, d.affected_item_ids, d.detail_key))
    )

    return ScheduleConflictEvaluation(
        rule_set_version=EXECUTION_RULE_SET_VERSION,
        tzdb_version=tzdb_version,
        ordered_item_ids=ordered_item_ids,
        red_errors=sorted_red,
        yellow_warnings=sorted_yellow,
        dismissed_warnings=sorted_dismissed,
        diagnostics=sorted_diags,
    )


__all__ = [
    "BACKTRACKING_MIN_LEG_METERS",
    "FREE_REST_RESET_GAP_MINUTES",
    "MIN_FREE_REST_MEAL_OVERLAP_MINUTES",
    "ExecutionDiagnostic",
    "ResolvedExecutionItem",
    "ScheduleConflictEvaluation",
    "ScheduleConflictFinding",
    "evaluate_schedule_conflicts",
    "make_conflict_finding",
    "resolve_execution_item",
]
