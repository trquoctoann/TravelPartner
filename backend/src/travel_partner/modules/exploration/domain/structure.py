"""Two-phase structural Preview -> Apply for Exploring `CandidateRoute` aggregates.

Protects user-entered `CandidateTransit` options/estimates (`has_user_data = True`),
handles orphaned `CandidateDayTrip`s and adjacent same-city merges explicitly, and
never requires a `TripPlan` to exist during the `Exploring` lifecycle stage.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from travel_partner.modules.exploration.domain.entities import (
    MAX_TRIP_DAYS,
    MAX_TRIP_LEGS,
    ROUTE_RULE_SET_VERSION,
    CandidateDayTrip,
    CandidateMainStop,
    CandidateRoute,
    CandidateTransit,
    DecisionRequiredError,
    DisplacedCandidateTransit,
    RepreviewRequiredError,
    RouteInvariantError,
    compute_jcs_sha256,
    detect_country_reentries,
    normalize_city,
    normalize_country,
    validate_candidate_route,
)

CandidateTransitDataAction = Literal["REUSE", "KEEP_IN_NEEDS_REVIEW", "DISCARD_WITH_CONFIRMATION"]
CandidateDayTripAction = Literal["REASSIGN_STOP", "REMOVE"]


@dataclass(frozen=True)
class CandidateInsertStopCommand:
    stop: CandidateMainStop
    insert_index: int


@dataclass(frozen=True)
class CandidateRemoveStopCommand:
    stop_id: str


@dataclass(frozen=True)
class CandidateReorderStopsCommand:
    ordered_stop_ids: tuple[str, ...]


@dataclass(frozen=True)
class CandidateRemoveDayTripCommand:
    day_trip_id: str


@dataclass(frozen=True)
class CandidateMergeAdjacentStopsCommand:
    first_stop_id: str
    second_stop_id: str


CandidateStructureCommand = (
    CandidateInsertStopCommand
    | CandidateRemoveStopCommand
    | CandidateReorderStopsCommand
    | CandidateRemoveDayTripCommand
    | CandidateMergeAdjacentStopsCommand
)


@dataclass(frozen=True)
class CandidateDayTripDecision:
    action: CandidateDayTripAction
    target_stop_id: str | None = None


@dataclass(frozen=True)
class CandidateStructureDecisions:
    transit_data_actions: tuple[tuple[str, CandidateTransitDataAction], ...] = ()
    day_trip_actions: tuple[tuple[str, CandidateDayTripDecision], ...] = ()
    confirm_adjacent_city_merge: bool = False

    def transit_action(self, transit_id: str) -> CandidateTransitDataAction | None:
        return dict(self.transit_data_actions).get(transit_id)

    def day_trip_action(self, day_trip_id: str) -> CandidateDayTripDecision | None:
        return dict(self.day_trip_actions).get(day_trip_id)


@dataclass(frozen=True)
class CandidateRouteImpactPreview:
    command_type: str
    route_id: str
    base_route_revision: int
    rule_set_version: str
    preview_input_hash: str
    preview_token: str
    expires_at_utc: datetime
    resulting_stop_count: int
    resulting_total_days: int
    blocking_reasons: tuple[str, ...]
    broken_transits_with_data_ids: tuple[str, ...]
    reusable_broken_transit_ids: tuple[str, ...]
    orphaned_day_trip_ids: tuple[str, ...]
    adjacent_merge_pairs: tuple[tuple[str, str], ...]
    country_reentry_warnings: tuple[str, ...]
    resulting_estimate_status: Literal["COMPLETE", "INCOMPLETE_ESTIMATE"]

    @property
    def can_proceed_with_decisions(self) -> bool:
        return len(self.blocking_reasons) == 0


def _minor_to_canonical_str(value: int | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise RouteInvariantError("INVALID_MINOR_UNIT_TYPE", "Monetary minor units must be int.")
    return str(value)


def _serialize_candidate_command_for_hash(command: CandidateStructureCommand) -> dict[str, Any]:
    if isinstance(command, CandidateInsertStopCommand):
        return {
            "type": "CandidateInsertStop",
            "insert_index": command.insert_index,
            "stop": {
                "stop_id": command.stop.stop_id,
                "city_code": normalize_city(command.stop.city_code),
                "country_code": normalize_country(command.stop.country_code),
                "timezone": command.stop.timezone,
                "nights": command.stop.nights,
                "estimated_minor": _minor_to_canonical_str(command.stop.estimated_minor),
            },
        }
    if isinstance(command, CandidateRemoveStopCommand):
        return {"type": "CandidateRemoveStop", "stop_id": command.stop_id}
    if isinstance(command, CandidateReorderStopsCommand):
        return {
            "type": "CandidateReorderStops",
            "ordered_stop_ids": list(command.ordered_stop_ids),
        }
    if isinstance(command, CandidateRemoveDayTripCommand):
        return {"type": "CandidateRemoveDayTrip", "day_trip_id": command.day_trip_id}
    return {
        "type": "CandidateMergeAdjacentStops",
        "first_stop_id": command.first_stop_id,
        "second_stop_id": command.second_stop_id,
    }


def _candidate_route_snapshot_for_hash(route: CandidateRoute) -> dict[str, Any]:
    return {
        "route_id": route.route_id,
        "route_revision": route.route_revision,
        "total_days": route.total_days,
        "expected_travelers": route.expected_travelers,
        "main_stops": [
            {
                "stop_id": s.stop_id,
                "city_code": normalize_city(s.city_code),
                "country_code": normalize_country(s.country_code),
                "timezone": s.timezone,
                "nights": s.nights,
                "estimated_minor": _minor_to_canonical_str(s.estimated_minor),
            }
            for s in route.main_stops
        ],
        "transits": [
            {
                "transit_id": t.transit_id,
                "from_stop_id": t.from_stop_id,
                "to_stop_id": t.to_stop_id,
                "status": t.status,
                "has_user_data": t.has_user_data,
                "overnight_kind": t.overnight_kind,
                "overnight_nights": t.overnight_nights,
                "included_in_main_ticket": t.included_in_main_ticket,
                "estimated_minor": _minor_to_canonical_str(t.estimated_minor),
                "estimated_duration_minutes": t.estimated_duration_minutes,
            }
            for t in route.transits
        ],
        "day_trips": [
            {
                "day_trip_id": dt.day_trip_id,
                "base_stop_id": dt.base_stop_id,
                "city_code": normalize_city(dt.city_code),
                "country_code": normalize_country(dt.country_code),
                "estimated_minor": _minor_to_canonical_str(dt.estimated_minor),
            }
            for dt in route.day_trips
        ],
        "displaced_transit_entry_ids": sorted(
            entry.entry_id for entry in route.displaced_transits_needs_review
        ),
        "day_budget_contexts": [[day_idx, sid] for day_idx, sid in route.day_budget_contexts],
        "start_boundary": (
            route.start_boundary.location_code if route.start_boundary is not None else None
        ),
        "end_boundary": (
            route.end_boundary.location_code if route.end_boundary is not None else None
        ),
    }


def _compute_candidate_adjacent_merge_plan(
    ordered_stops: tuple[CandidateMainStop, ...],
) -> tuple[tuple[CandidateMainStop, ...], tuple[tuple[str, str], ...], dict[str, str]]:
    merged: list[CandidateMainStop] = []
    merge_pairs: list[tuple[str, str]] = []
    merged_from_to: dict[str, str] = {}
    for stop in ordered_stops:
        if merged and normalize_city(merged[-1].city_code) == normalize_city(stop.city_code):
            keeper = merged[-1]
            combined_est = (
                keeper.estimated_minor + stop.estimated_minor
                if keeper.estimated_minor is not None and stop.estimated_minor is not None
                else None
            )
            combined_note = " | ".join(p for p in (keeper.purpose_note, stop.purpose_note) if p)
            merged[-1] = replace(
                keeper,
                nights=keeper.nights + stop.nights,
                estimated_minor=combined_est,
                purpose_note=combined_note,
                overlap_lodging_minor=keeper.overlap_lodging_minor + stop.overlap_lodging_minor,
            )
            merge_pairs.append((keeper.stop_id, stop.stop_id))
            merged_from_to[stop.stop_id] = keeper.stop_id
        else:
            merged.append(stop)
    return tuple(merged), tuple(merge_pairs), merged_from_to


def _compute_candidate_transit_reuse_plan(
    old_stops: tuple[CandidateMainStop, ...],
    old_transits: tuple[CandidateTransit, ...],
    new_stops: tuple[CandidateMainStop, ...],
) -> tuple[tuple[str, ...], tuple[str, ...], dict[str, tuple[str, str]]]:
    """Compute broken transits with user data and deterministic 1-to-1 reusable slot map."""
    old_city = {s.stop_id: normalize_city(s.city_code) for s in old_stops}
    new_city = {s.stop_id: normalize_city(s.city_code) for s in new_stops}

    old_by_pair: dict[tuple[str, str], CandidateTransit] = {
        (t.from_stop_id, t.to_stop_id): t for t in old_transits
    }
    new_pairs = [
        (new_stops[idx].stop_id, new_stops[idx + 1].stop_id) for idx in range(len(new_stops) - 1)
    ]
    new_pair_set = set(new_pairs)

    broken_with_data = sorted(
        (
            t
            for t in old_transits
            if (t.from_stop_id, t.to_stop_id) not in new_pair_set and t.has_user_data
        ),
        key=lambda tr: tr.transit_id,
    )
    empty_slots = [pair for pair in new_pairs if pair not in old_by_pair]
    claimed_slots: set[tuple[str, str]] = set()
    reuse_slot_by_transit_id: dict[str, tuple[str, str]] = {}

    for tr in broken_with_data:
        old_cities = (old_city.get(tr.from_stop_id, ""), old_city.get(tr.to_stop_id, ""))
        if not old_cities[0] or not old_cities[1]:
            continue
        for slot in empty_slots:
            if slot in claimed_slots:
                continue
            slot_cities = (new_city.get(slot[0], ""), new_city.get(slot[1], ""))
            if slot_cities != old_cities:
                continue
            segments_compatible = True
            for opt in tr.options:
                if opt.segments:
                    if (
                        normalize_city(opt.segments[0].origin_code) != slot_cities[0]
                        or normalize_city(opt.segments[-1].destination_code) != slot_cities[1]
                    ):
                        segments_compatible = False
                        break
                    for seg_idx in range(len(opt.segments) - 1):
                        if normalize_city(opt.segments[seg_idx].destination_code) != normalize_city(
                            opt.segments[seg_idx + 1].origin_code
                        ):
                            segments_compatible = False
                            break
                    if not segments_compatible:
                        break
            if segments_compatible:
                claimed_slots.add(slot)
                reuse_slot_by_transit_id[tr.transit_id] = slot
                break

    broken_ids = tuple(t.transit_id for t in broken_with_data)
    reusable_ids = tuple(sorted(reuse_slot_by_transit_id))
    return broken_ids, reusable_ids, reuse_slot_by_transit_id


def _assert_pre_route_structurally_valid(
    route: CandidateRoute,
    command: CandidateStructureCommand,
) -> None:
    validation = validate_candidate_route(route)
    if validation.is_structurally_valid:
        return
    if isinstance(command, CandidateMergeAdjacentStopsCommand):
        allowed_error = f"ADJACENT_DUPLICATE_CITY:{command.first_stop_id}:{command.second_stop_id}"
        remaining = [err for err in validation.structural_errors if err != allowed_error]
        if not remaining:
            return
        raise RouteInvariantError(remaining[0], f"Corrupt candidate route: {', '.join(remaining)}")
    raise RouteInvariantError(
        validation.structural_errors[0],
        f"Corrupt candidate route: {', '.join(validation.structural_errors)}",
    )


def _evaluate_candidate_command(
    route: CandidateRoute,
    command: CandidateStructureCommand,
) -> tuple[
    tuple[CandidateMainStop, ...],
    tuple[tuple[str, str], ...],
    dict[str, str],
    tuple[str, ...],
    tuple[str, ...],
    set[str],
]:
    """Compute resulting stops, merge plan, blocking reasons, orphaned Day-Trips, removed stops."""
    blocking: list[str] = []
    orphaned_day_trips: list[str] = []
    removed_stop_ids: set[str] = set()
    raw_stops: tuple[CandidateMainStop, ...] = route.main_stops

    if route.total_days > MAX_TRIP_DAYS:
        blocking.append("EXCEEDS_MAX_DAYS")

    if isinstance(command, CandidateInsertStopCommand):
        if command.insert_index < 0 or command.insert_index > len(route.main_stops):
            blocking.append("INVALID_INSERT_INDEX")
        if any(s.stop_id == command.stop.stop_id for s in route.main_stops):
            blocking.append("DUPLICATE_STOP_ID")
        if command.stop.nights < 0:
            blocking.append("NEGATIVE_STOP_NIGHTS")
        if 0 <= command.insert_index <= len(route.main_stops):
            raw_stops = (
                *route.main_stops[: command.insert_index],
                command.stop,
                *route.main_stops[command.insert_index :],
            )

    elif isinstance(command, CandidateRemoveStopCommand):
        if len(route.main_stops) <= 1:
            blocking.append("NO_MAIN_STOP")
        if not any(s.stop_id == command.stop_id for s in route.main_stops):
            blocking.append("UNKNOWN_STOP_ID")
        else:
            removed_stop_ids.add(command.stop_id)
            raw_stops = tuple(s for s in route.main_stops if s.stop_id != command.stop_id)
            orphaned_day_trips.extend(
                dt.day_trip_id for dt in route.day_trips if dt.base_stop_id == command.stop_id
            )

    elif isinstance(command, CandidateReorderStopsCommand):
        by_id = {s.stop_id: s for s in route.main_stops}
        if len(command.ordered_stop_ids) != len(route.main_stops) or set(
            command.ordered_stop_ids
        ) != set(by_id):
            blocking.append("INVALID_REORDER")
        else:
            raw_stops = tuple(by_id[sid] for sid in command.ordered_stop_ids)

    elif isinstance(command, CandidateRemoveDayTripCommand):
        if not any(dt.day_trip_id == command.day_trip_id for dt in route.day_trips):
            blocking.append("UNKNOWN_DAY_TRIP_ID")

    else:  # CandidateMergeAdjacentStopsCommand
        stop_ids = [s.stop_id for s in route.main_stops]
        if command.first_stop_id not in stop_ids or command.second_stop_id not in stop_ids:
            blocking.append("UNKNOWN_STOP_ID")
        else:
            idx_a = stop_ids.index(command.first_stop_id)
            idx_b = stop_ids.index(command.second_stop_id)
            if idx_b != idx_a + 1 or normalize_city(
                route.main_stops[idx_a].city_code
            ) != normalize_city(route.main_stops[idx_b].city_code):
                blocking.append("STOPS_NOT_ADJACENT_SAME_CITY")

    resulting_stops, merge_pairs, merged_from_to = _compute_candidate_adjacent_merge_plan(raw_stops)
    if len(resulting_stops) < 1:
        blocking.append("NO_MAIN_STOP")
    if len(resulting_stops) > MAX_TRIP_LEGS:
        blocking.append("EXCEEDS_MAX_LEGS")

    return (
        resulting_stops,
        merge_pairs,
        merged_from_to,
        tuple(sorted(set(blocking))),
        tuple(sorted(set(orphaned_day_trips))),
        removed_stop_ids,
    )


def _rebuild_candidate_transits(
    new_stops: tuple[CandidateMainStop, ...],
    old_transits: tuple[CandidateTransit, ...],
    *,
    reused_by_slot: dict[tuple[str, str], CandidateTransit],
    transit_id_prefix: str = "ct",
) -> tuple[CandidateTransit, ...]:
    old_by_pair: dict[tuple[str, str], CandidateTransit] = {
        (t.from_stop_id, t.to_stop_id): t for t in old_transits
    }
    used_ids: set[str] = {t.transit_id for t in old_transits}
    rebuilt: list[CandidateTransit] = []

    for idx in range(len(new_stops) - 1):
        pair = (new_stops[idx].stop_id, new_stops[idx + 1].stop_id)
        if pair in old_by_pair:
            rebuilt.append(old_by_pair[pair])
        elif pair in reused_by_slot:
            rebuilt.append(
                replace(
                    reused_by_slot[pair],
                    from_stop_id=pair[0],
                    to_stop_id=pair[1],
                )
            )
        else:
            candidate_id = f"{transit_id_prefix}-{pair[0]}-to-{pair[1]}"
            suffix = 1
            while candidate_id in used_ids:
                suffix += 1
                candidate_id = f"{transit_id_prefix}-{pair[0]}-to-{pair[1]}-{suffix}"
            used_ids.add(candidate_id)
            rebuilt.append(
                CandidateTransit(
                    transit_id=candidate_id,
                    from_stop_id=pair[0],
                    to_stop_id=pair[1],
                    status="UNSPECIFIED",
                )
            )

    return tuple(rebuilt)


def _reconcile_day_budget_contexts(
    contexts: tuple[tuple[int, str], ...],
    *,
    merged_from_to: dict[str, str],
    surviving_stop_ids: set[str],
) -> tuple[tuple[int, str], ...]:
    rebuilt: list[tuple[int, str]] = []
    for day_idx, stop_id in contexts:
        resolved = merged_from_to.get(stop_id, stop_id)
        if resolved in surviving_stop_ids:
            rebuilt.append((day_idx, resolved))
    return tuple(rebuilt)


def preview_candidate_route_structure_change(
    route: CandidateRoute,
    command: CandidateStructureCommand,
    *,
    now_utc: datetime,
    rule_set_version: str = ROUTE_RULE_SET_VERSION,
    token_ttl_seconds: int = 900,
) -> CandidateRouteImpactPreview:
    """Strictly pure Phase-1 Impact Preview for Exploring `CandidateRoute` structural edits."""
    _assert_pre_route_structurally_valid(route, command)

    (
        resulting_stops,
        merge_pairs,
        merged_from_to,
        blocking,
        orphaned_day_trips,
        removed_stop_ids,
    ) = _evaluate_candidate_command(route, command)

    if blocking:
        broken_ids: tuple[str, ...] = ()
        reusable_ids: tuple[str, ...] = ()
        resulting_estimate_status: Literal["COMPLETE", "INCOMPLETE_ESTIMATE"] = (
            "INCOMPLETE_ESTIMATE"
        )
    else:
        broken_ids, reusable_ids, _ = _compute_candidate_transit_reuse_plan(
            route.main_stops,
            route.transits,
            resulting_stops,
        )
        surviving_ids = {s.stop_id for s in resulting_stops}
        simulated_transits = _rebuild_candidate_transits(
            resulting_stops,
            route.transits,
            reused_by_slot={},
        )
        simulated_day_trips: list[CandidateDayTrip] = []
        for dt in route.day_trips:
            if (
                isinstance(command, CandidateRemoveDayTripCommand)
                and dt.day_trip_id == command.day_trip_id
            ):
                continue
            if dt.base_stop_id in removed_stop_ids:
                continue
            simulated_day_trips.append(
                replace(dt, base_stop_id=merged_from_to.get(dt.base_stop_id, dt.base_stop_id))
            )
        simulated_contexts = _reconcile_day_budget_contexts(
            route.day_budget_contexts,
            merged_from_to=merged_from_to,
            surviving_stop_ids=surviving_ids,
        )
        simulated_route = replace(
            route,
            main_stops=resulting_stops,
            transits=simulated_transits,
            day_trips=tuple(simulated_day_trips),
            day_budget_contexts=simulated_contexts,
        )
        resulting_estimate_status = validate_candidate_route(simulated_route).estimate_status

    reentries = detect_country_reentries(tuple(s.country_code for s in resulting_stops))
    cmd_payload = _serialize_candidate_command_for_hash(command)
    hash_input = {
        "base_route": _candidate_route_snapshot_for_hash(route),
        "command": cmd_payload,
        "rule_set_version": rule_set_version,
    }
    preview_input_hash = compute_jcs_sha256(hash_input)
    token_material = {
        "adjacent_merge_pairs": [[a, b] for a, b in merge_pairs],
        "blocking_reasons": list(blocking),
        "broken_transits_with_data_ids": list(broken_ids),
        "orphaned_day_trip_ids": list(orphaned_day_trips),
        "preview_input_hash": preview_input_hash,
        "resulting_stop_count": len(resulting_stops),
        "resulting_total_days": route.total_days,
    }
    preview_token = f"cprev_{compute_jcs_sha256(token_material)[:24]}"

    return CandidateRouteImpactPreview(
        command_type=str(cmd_payload["type"]),
        route_id=route.route_id,
        base_route_revision=route.route_revision,
        rule_set_version=rule_set_version,
        preview_input_hash=preview_input_hash,
        preview_token=preview_token,
        expires_at_utc=now_utc + timedelta(seconds=token_ttl_seconds),
        resulting_stop_count=len(resulting_stops),
        resulting_total_days=route.total_days,
        blocking_reasons=blocking,
        broken_transits_with_data_ids=broken_ids,
        reusable_broken_transit_ids=reusable_ids,
        orphaned_day_trip_ids=orphaned_day_trips,
        adjacent_merge_pairs=merge_pairs,
        country_reentry_warnings=reentries,
        resulting_estimate_status=resulting_estimate_status,
    )


def apply_candidate_route_structure_change(
    route: CandidateRoute,
    command: CandidateStructureCommand,
    preview: CandidateRouteImpactPreview,
    *,
    decisions: CandidateStructureDecisions = CandidateStructureDecisions(),
    now_utc: datetime,
    current_rule_set_version: str = ROUTE_RULE_SET_VERSION,
) -> CandidateRoute:
    """Atomic Phase-2 structural apply for `CandidateRoute`, preserving transit data safely."""
    if preview.route_id != route.route_id or preview.base_route_revision != route.route_revision:
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_STALE_REVISION",
            (
                f"Preview ({preview.route_id}@{preview.base_route_revision}) does not match "
                f"route ({route.route_id}@{route.route_revision})."
            ),
        )
    if preview.rule_set_version != current_rule_set_version:
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_RULE_SET_UPGRADED",
            f"Rule set changed from {preview.rule_set_version} to {current_rule_set_version}.",
        )
    if now_utc > preview.expires_at_utc:
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_TOKEN_EXPIRED",
            "Candidate route structure preview token has expired; run preview again.",
        )

    fresh = preview_candidate_route_structure_change(
        route,
        command,
        now_utc=now_utc,
        rule_set_version=current_rule_set_version,
    )
    if (
        fresh.preview_input_hash != preview.preview_input_hash
        or fresh.preview_token != preview.preview_token
    ):
        raise RepreviewRequiredError(
            "REPREVIEW_REQUIRED_IMPACT_DRIFT",
            "Recomputed candidate route preview hash/impact no longer matches supplied preview.",
        )

    if not fresh.can_proceed_with_decisions:
        raise RouteInvariantError(
            fresh.blocking_reasons[0],
            f"Candidate route command blocked: {', '.join(fresh.blocking_reasons)}",
        )

    if fresh.adjacent_merge_pairs and not decisions.confirm_adjacent_city_merge:
        raise DecisionRequiredError(
            "ADJACENT_CITY_MERGE_CONFIRMATION_REQUIRED",
            "Operation produces adjacent same-city stops; explicit merge confirmation is required.",
        )

    (
        resulting_stops,
        _,
        merged_from_to,
        _,
        orphaned_day_trips,
        removed_stop_ids,
    ) = _evaluate_candidate_command(route, command)

    broken_ids, reusable_ids, reuse_slot_by_tid = _compute_candidate_transit_reuse_plan(
        route.main_stops,
        route.transits,
        resulting_stops,
    )
    old_transit_by_id = {t.transit_id: t for t in route.transits}
    old_stop_city_by_id = {s.stop_id: normalize_city(s.city_code) for s in route.main_stops}
    reusable_set = set(reusable_ids)
    reused_by_slot: dict[tuple[str, str], CandidateTransit] = {}
    retained_displaced: list[DisplacedCandidateTransit] = list(
        route.displaced_transits_needs_review
    )
    retained_entry_ids = {entry.entry_id for entry in retained_displaced}

    for tid in broken_ids:
        action = decisions.transit_action(tid)
        if action is None:
            raise DecisionRequiredError(
                "BROKEN_TRANSIT_DECISION_REQUIRED",
                (
                    f"Broken CandidateTransit {tid} carries user options/estimates and requires "
                    "an explicit REUSE, KEEP_IN_NEEDS_REVIEW, or DISCARD_WITH_CONFIRMATION "
                    "decision."
                ),
            )
        if action == "REUSE":
            if tid not in reusable_set:
                raise RouteInvariantError(
                    "TRANSIT_REUSE_INCOMPATIBLE",
                    f"CandidateTransit {tid} has no compatible 1-to-1 destination slot to reuse.",
                )
            reused_by_slot[reuse_slot_by_tid[tid]] = old_transit_by_id[tid]
        elif action == "KEEP_IN_NEEDS_REVIEW":
            old_tr = old_transit_by_id[tid]
            base_entry_id = f"cnr-{tid}-rev-{route.route_revision + 1}"
            entry_id = base_entry_id
            suffix = 1
            while entry_id in retained_entry_ids:
                suffix += 1
                entry_id = f"{base_entry_id}-{suffix}"
            retained_entry_ids.add(entry_id)
            retained_displaced.append(
                DisplacedCandidateTransit(
                    entry_id=entry_id,
                    original_transit=old_tr,
                    original_from_city_code=old_stop_city_by_id.get(old_tr.from_stop_id, ""),
                    original_to_city_code=old_stop_city_by_id.get(old_tr.to_stop_id, ""),
                    reason="BROKEN_BY_CANDIDATE_STRUCTURE_CHANGE",
                )
            )

    surviving_stop_ids = {s.stop_id for s in resulting_stops}
    orphaned_set = set(orphaned_day_trips)
    new_day_trips: list[CandidateDayTrip] = []
    for dt in route.day_trips:
        if (
            isinstance(command, CandidateRemoveDayTripCommand)
            and dt.day_trip_id == command.day_trip_id
        ):
            continue
        if dt.day_trip_id in orphaned_set:
            dt_decision = decisions.day_trip_action(dt.day_trip_id)
            if dt_decision is None:
                raise DecisionRequiredError(
                    "ORPHAN_DAY_TRIP_DECISION_REQUIRED",
                    f"Orphaned CandidateDayTrip {dt.day_trip_id} requires REASSIGN_STOP or REMOVE.",
                )
            if dt_decision.action == "REMOVE":
                continue
            if (
                dt_decision.target_stop_id is None
                or dt_decision.target_stop_id not in surviving_stop_ids
            ):
                raise RouteInvariantError(
                    "INVALID_DAY_TRIP_REASSIGN_TARGET",
                    f"Invalid target_stop_id {dt_decision.target_stop_id!r} for {dt.day_trip_id}.",
                )
            new_day_trips.append(replace(dt, base_stop_id=dt_decision.target_stop_id))
            continue

        if dt.base_stop_id in removed_stop_ids:
            continue
        rebound_stop_id = merged_from_to.get(dt.base_stop_id, dt.base_stop_id)
        new_day_trips.append(replace(dt, base_stop_id=rebound_stop_id))

    rebuilt_transits = _rebuild_candidate_transits(
        resulting_stops,
        route.transits,
        reused_by_slot=reused_by_slot,
    )
    rebuilt_contexts = _reconcile_day_budget_contexts(
        route.day_budget_contexts,
        merged_from_to=merged_from_to,
        surviving_stop_ids=surviving_stop_ids,
    )

    updated = replace(
        route,
        route_revision=route.route_revision + 1,
        main_stops=resulting_stops,
        transits=rebuilt_transits,
        day_trips=tuple(new_day_trips),
        day_budget_contexts=rebuilt_contexts,
        displaced_transits_needs_review=tuple(retained_displaced),
    )
    post_validation = validate_candidate_route(updated)
    if not post_validation.is_structurally_valid:
        raise RouteInvariantError(
            post_validation.structural_errors[0],
            f"Post-apply invariant violation: {', '.join(post_validation.structural_errors)}",
        )
    return updated


__all__ = [
    "CandidateDayTripAction",
    "CandidateDayTripDecision",
    "CandidateInsertStopCommand",
    "CandidateMergeAdjacentStopsCommand",
    "CandidateRemoveDayTripCommand",
    "CandidateRemoveStopCommand",
    "CandidateReorderStopsCommand",
    "CandidateRouteImpactPreview",
    "CandidateStructureCommand",
    "CandidateStructureDecisions",
    "CandidateTransitDataAction",
    "apply_candidate_route_structure_change",
    "preview_candidate_route_structure_change",
]
