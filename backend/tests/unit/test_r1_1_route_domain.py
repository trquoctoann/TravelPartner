"""Production unit, property, and conformance tests for R1.1-B1 Route & Exploration domain."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from travel_partner.modules.exploration.domain import (
    MAX_TRIP_DAYS,
    MAX_TRIP_LEGS,
    ROUTE_RULE_SET_VERSION,
    BoundaryPoint,
    CandidateDayTrip,
    CandidateDayTripDecision,
    CandidateInsertStopCommand,
    CandidateMainStop,
    CandidateMergeAdjacentStopsCommand,
    CandidateRemoveDayTripCommand,
    CandidateRemoveStopCommand,
    CandidateReorderStopsCommand,
    CandidateRoute,
    CandidateStructureCommand,
    CandidateStructureDecisions,
    CandidateTransit,
    DecisionRequiredError,
    HardBookingProtectionError,
    IncompleteCandidateRouteError,
    RepreviewRequiredError,
    RouteInvariantError,
    TransitOption,
    TransitSegment,
    TransitWaypoint,
    UnsupportedCommandError,
    apply_candidate_route_structure_change,
    canonicalize_jcs,
    compute_jcs_sha256,
    preview_candidate_route_structure_change,
    validate_candidate_route,
)
from travel_partner.modules.itinerary.domain import (
    AddDayTripCommand,
    ApplyScheduleProposalCommand,
    BookingRecord,
    DayTripDecision,
    DayTripDestination,
    DemoteTripLegToDayTripCommand,
    FullDaySwapCommand,
    InsertTripLegCommand,
    InterLegTransit,
    MoveTripLegCommand,
    NeedsReviewEntry,
    PromoteDayTripToTripLegCommand,
    RefinalizeDecisions,
    RemoveDayTripCommand,
    RemoveTripLegCommand,
    ScheduleDayTripCommand,
    ScheduleItemRecord,
    ScheduleSlotProposal,
    StructureChangeDecisions,
    StructureCommand,
    TripBoundaryTransit,
    TripLeg,
    TripPlan,
    apply_structure_change,
    assert_plan_invariants,
    finalize_candidate_route,
    preview_refinalize_candidate_route,
    preview_structure_change,
    return_plan_to_exploring,
    start_planning_from_known_route,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFORMANCE_PATH = REPO_ROOT / "contracts" / "conformance" / "route-time-conformance-v1.json"
NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)


def _load_conformance() -> dict[str, Any]:
    return json.loads(CONFORMANCE_PATH.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _parse_minor(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        return int(raw)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    raise TypeError(f"Expected canonical integer string or int, got {raw!r}")


def _make_option(opt_id: str, origin: str, dest: str, price: int = 14000) -> TransitOption:
    return TransitOption(
        option_id=opt_id,
        label=f"{origin}-{dest}",
        mode="TRAIN",
        segments=(TransitSegment(f"seg-{opt_id}", origin, dest, "TRAIN", 150),),
        estimated_minor=price,
    )


def _make_japan_candidate_route() -> CandidateRoute:
    return CandidateRoute(
        route_id="cr-jp-base",
        route_revision=1,
        total_days=6,
        expected_travelers=2,
        main_stops=(
            CandidateMainStop("s-tyo1", "TYO", "JP", "Asia/Tokyo", 2, 60000),
            CandidateMainStop("s-kyo", "KYO", "JP", "Asia/Tokyo", 1, 35000),
            CandidateMainStop("s-tyo2", "TYO", "JP", "Asia/Tokyo", 1, 30000),
            CandidateMainStop("s-osa", "OSA", "JP", "Asia/Tokyo", 1, 30000),
        ),
        transits=(
            CandidateTransit(
                transit_id="ct-1",
                from_stop_id="s-tyo1",
                to_stop_id="s-kyo",
                status="SPECIFIED",
                estimated_minor=14000,
                estimated_duration_minutes=135,
            ),
            CandidateTransit(
                transit_id="ct-2",
                from_stop_id="s-kyo",
                to_stop_id="s-tyo2",
                status="UNSPECIFIED",
            ),
            CandidateTransit(
                transit_id="ct-3",
                from_stop_id="s-tyo2",
                to_stop_id="s-osa",
                status="SPECIFIED",
                options=(_make_option("opt-nozomi", "TYO", "OSA", 14500),),
                selected_option_id="opt-nozomi",
                estimated_minor=14500,
                estimated_duration_minutes=150,
            ),
        ),
        day_trips=(
            CandidateDayTrip("dt-nara", "s-kyo", "NARA", "JP", 5000),
            CandidateDayTrip("dt-nikko", "s-tyo2", "NIKKO", "JP", 6000),
        ),
        day_budget_contexts=(
            (1, "s-tyo1"),
            (2, "s-tyo1"),
            (3, "s-kyo"),
            (4, "s-tyo2"),
            (5, "s-osa"),
            (6, "s-osa"),
        ),
        start_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
        end_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
    )


def _hydrate_candidate_route(raw: dict[str, Any]) -> CandidateRoute:
    return CandidateRoute(
        route_id=raw["route_id"],
        route_revision=raw["route_revision"],
        total_days=raw["total_days"],
        expected_travelers=raw["expected_travelers"],
        main_stops=tuple(
            CandidateMainStop(
                stop_id=s["stop_id"],
                city_code=s["city_code"],
                country_code=s["country_code"],
                timezone=s["timezone"],
                nights=s["nights"],
                estimated_minor=_parse_minor(s["estimated_minor"]),
            )
            for s in raw["main_stops"]
        ),
        transits=tuple(
            CandidateTransit(
                transit_id=t["transit_id"],
                from_stop_id=t["from_stop_id"],
                to_stop_id=t["to_stop_id"],
                status=t["status"],
                options=tuple(
                    TransitOption(
                        option_id=o["option_id"],
                        label=o["label"],
                        mode=o["mode"],
                        segments=tuple(
                            TransitSegment(
                                segment_id=seg["segment_id"],
                                origin_code=seg["origin_code"],
                                destination_code=seg["destination_code"],
                                mode=seg["mode"],
                                duration_minutes=seg["duration_minutes"],
                                waypoints=tuple(
                                    TransitWaypoint(
                                        waypoint_id=w["waypoint_id"],
                                        city_code=w["city_code"],
                                        country_code=w["country_code"],
                                        layover_minutes=w.get("layover_minutes", 0),
                                        transit_hotel_night=w.get("transit_hotel_night", False),
                                    )
                                    for w in seg.get("waypoints", [])
                                ),
                            )
                            for seg in o["segments"]
                        ),
                        overnight_kind=o["overnight_kind"],
                        overnight_nights=o["overnight_nights"],
                        included_in_main_ticket=o.get("included_in_main_ticket", False),
                        estimated_minor=_parse_minor(o.get("estimated_minor")),
                    )
                    for o in t.get("options", [])
                ),
                selected_option_id=t.get("selected_option_id"),
                estimated_minor=_parse_minor(t["estimated_minor"]),
                estimated_duration_minutes=t["estimated_duration_minutes"],
                overnight_kind=t["overnight_kind"],
                overnight_nights=t["overnight_nights"],
                included_in_main_ticket=t["included_in_main_ticket"],
            )
            for t in raw["transits"]
        ),
        day_trips=tuple(
            CandidateDayTrip(
                day_trip_id=dt["day_trip_id"],
                base_stop_id=dt["base_stop_id"],
                city_code=dt["city_code"],
                country_code=dt["country_code"],
                estimated_minor=_parse_minor(dt["estimated_minor"]),
            )
            for dt in raw["day_trips"]
        ),
        day_budget_contexts=tuple((int(d), str(sid)) for d, sid in raw["day_budget_contexts"]),
        start_boundary=(
            BoundaryPoint(**raw["start_boundary"]) if raw["start_boundary"] is not None else None
        ),
        end_boundary=(
            BoundaryPoint(**raw["end_boundary"]) if raw["end_boundary"] is not None else None
        ),
    )


def _hydrate_candidate_command(raw: dict[str, Any]) -> CandidateStructureCommand:
    ctype = raw["type"]
    if ctype == "CandidateInsertStop":
        s = raw["stop"]
        return CandidateInsertStopCommand(
            stop=CandidateMainStop(
                stop_id=s["stop_id"],
                city_code=s["city_code"],
                country_code=s["country_code"],
                timezone=s["timezone"],
                nights=s["nights"],
                estimated_minor=_parse_minor(s["estimated_minor"]),
            ),
            insert_index=raw["insert_index"],
        )
    if ctype == "CandidateRemoveStop":
        return CandidateRemoveStopCommand(stop_id=raw["stop_id"])
    if ctype == "CandidateReorderStops":
        return CandidateReorderStopsCommand(ordered_stop_ids=tuple(raw["ordered_stop_ids"]))
    if ctype == "CandidateRemoveDayTrip":
        return CandidateRemoveDayTripCommand(day_trip_id=raw["day_trip_id"])
    return CandidateMergeAdjacentStopsCommand(
        first_stop_id=raw["first_stop_id"],
        second_stop_id=raw["second_stop_id"],
    )


def _hydrate_trip_plan(raw: dict[str, Any]) -> TripPlan:
    return TripPlan(
        plan_id=raw["plan_id"],
        plan_revision=raw["plan_revision"],
        plan_revision_id=f"{raw['plan_id']}-rev-{raw['plan_revision']}",
        trip_state=raw["trip_state"],
        total_days=raw["total_days"],
        expected_travelers=raw["expected_travelers"],
        legs=tuple(
            TripLeg(
                leg_id=leg["leg_id"],
                city_code=leg["city_code"],
                country_code=leg["country_code"],
                timezone=leg["timezone"],
                start_day=leg["start_day"],
                end_day=leg["end_day"],
                nights=leg["nights"],
                started=leg.get("started", False),
                estimated_minor=_parse_minor(leg.get("estimated_minor")),
            )
            for leg in raw["legs"]
        ),
        inter_leg_transits=tuple(
            InterLegTransit(
                transit_id=t["transit_id"],
                from_leg_id=t["from_leg_id"],
                to_leg_id=t["to_leg_id"],
                status=t["status"],
                options=tuple(
                    TransitOption(
                        option_id=o["option_id"],
                        label=o["label"],
                        mode=o["mode"],
                        segments=tuple(
                            TransitSegment(
                                segment_id=seg["segment_id"],
                                origin_code=seg["origin_code"],
                                destination_code=seg["destination_code"],
                                mode=seg["mode"],
                                duration_minutes=seg["duration_minutes"],
                            )
                            for seg in o["segments"]
                        ),
                        overnight_kind=o["overnight_kind"],
                        overnight_nights=o["overnight_nights"],
                        included_in_main_ticket=o.get("included_in_main_ticket", False),
                        estimated_minor=_parse_minor(o.get("estimated_minor")),
                    )
                    for o in t.get("options", [])
                ),
                selected_option_id=t.get("selected_option_id"),
                overnight_kind=t["overnight_kind"],
                overnight_nights=t["overnight_nights"],
                departure_day=t.get("departure_day"),
                departure_minute_of_day=t.get("departure_minute_of_day"),
                started=t.get("started", False),
                estimated_minor=_parse_minor(t.get("estimated_minor")),
                estimated_duration_minutes=t.get("estimated_duration_minutes"),
                included_in_main_ticket=t.get("included_in_main_ticket", False),
            )
            for t in raw["inter_leg_transits"]
        ),
        boundary_transits=tuple(
            TripBoundaryTransit(
                boundary_transit_id=bt["boundary_transit_id"],
                boundary_kind=bt["boundary_kind"],
                from_location_code=bt["from_location_code"],
                to_location_code=bt["to_location_code"],
                leg_id=bt["leg_id"],
                status=bt.get("status", "UNSPECIFIED"),
                departure_day=bt.get("departure_day"),
            )
            for bt in raw.get("boundary_transits", [])
        ),
        day_trips=tuple(
            DayTripDestination(
                day_trip_id=dt["day_trip_id"],
                base_leg_id=dt["base_leg_id"],
                city_code=dt["city_code"],
                country_code=dt["country_code"],
                scheduled_day=dt.get("scheduled_day"),
                return_minute_of_day=dt.get("return_minute_of_day"),
                estimated_minor=_parse_minor(dt.get("estimated_minor")),
            )
            for dt in raw.get("day_trips", [])
        ),
        bookings=tuple(
            BookingRecord(
                booking_id=bk["booking_id"],
                title=bk["title"],
                is_hard_booking=bk["is_hard_booking"],
                target_kind=bk["target_kind"],
                target_id=bk["target_id"],
                scheduled_day=bk.get("scheduled_day"),
                status=bk["status"],
            )
            for bk in raw.get("bookings", [])
        ),
        schedule_items=tuple(
            ScheduleItemRecord(
                item_id=it["item_id"],
                leg_id=it["leg_id"],
                day_trip_id=it["day_trip_id"],
                title=it["title"],
                day_index=it["day_index"],
                start_minute=it["start_minute"],
                end_minute=it["end_minute"],
                fixity=it["fixity"],
                booking_id=it.get("booking_id"),
                participants=tuple(it.get("participants", ["owner"])),
                status=it["status"],
            )
            for it in raw.get("schedule_items", [])
        ),
        start_boundary=(
            BoundaryPoint(**raw["start_boundary"]) if raw.get("start_boundary") else None
        ),
        end_boundary=(BoundaryPoint(**raw["end_boundary"]) if raw.get("end_boundary") else None),
    )


def _hydrate_plan_command(raw: dict[str, Any]) -> StructureCommand:
    ctype = raw["type"]
    if ctype == "InsertTripLeg":
        nl = raw["new_leg"]
        return InsertTripLegCommand(
            new_leg=TripLeg(
                leg_id=nl["leg_id"],
                city_code=nl["city_code"],
                country_code=nl["country_code"],
                timezone=nl["timezone"],
                start_day=nl["start_day"],
                end_day=nl["end_day"],
                nights=nl["nights"],
                estimated_minor=_parse_minor(nl.get("estimated_minor")),
            ),
            insert_index=raw["insert_index"],
            duration_strategy=raw.get("duration_strategy", "EXTEND_TRIP"),
            added_days=raw.get("added_days", 0),
            redistributed_leg_nights=tuple(
                (str(lid), int(n)) for lid, n in raw.get("redistributed_leg_nights", [])
            ),
        )
    if ctype == "RemoveTripLeg":
        return RemoveTripLegCommand(leg_id=raw["leg_id"])
    if ctype == "MoveTripLeg":
        return MoveTripLegCommand(new_leg_order=tuple(raw["new_leg_order"]))
    if ctype == "AddDayTrip":
        dt = raw["day_trip"]
        return AddDayTripCommand(
            day_trip=DayTripDestination(
                day_trip_id=dt["day_trip_id"],
                base_leg_id=dt["base_leg_id"],
                city_code=dt["city_code"],
                country_code=dt["country_code"],
                scheduled_day=dt.get("scheduled_day"),
                estimated_minor=_parse_minor(dt.get("estimated_minor")),
            )
        )
    if ctype == "ScheduleDayTrip":
        return ScheduleDayTripCommand(
            day_trip_id=raw["day_trip_id"],
            scheduled_day=raw["scheduled_day"],
            return_minute_of_day=raw["return_minute_of_day"],
        )
    if ctype == "RemoveDayTrip":
        return RemoveDayTripCommand(day_trip_id=raw["day_trip_id"])
    if ctype == "PromoteDayTripToTripLeg":
        return PromoteDayTripToTripLegCommand(
            day_trip_id=raw["day_trip_id"],
            new_leg_id=raw["new_leg_id"],
            new_leg_timezone=raw["new_leg_timezone"],
            nights=raw["nights"],
            split_base_leg=raw.get("split_base_leg", True),
            return_leg_id=raw.get("return_leg_id"),
            added_days=raw.get("added_days", 0),
            duration_strategy=raw.get("duration_strategy", "EXTEND_TRIP"),
            redistributed_leg_nights=tuple(
                (str(lid), int(n)) for lid, n in raw.get("redistributed_leg_nights", [])
            ),
        )
    if ctype == "ApplyScheduleProposal":
        return ApplyScheduleProposalCommand(
            proposals=tuple(ScheduleSlotProposal(**p) for p in raw["proposals"])
        )
    return FullDaySwapCommand(leg_id=raw["leg_id"], day_a=raw["day_a"], day_b=raw["day_b"])


def test_shared_route_conformance_vectors_match_promoted_domain() -> None:
    doc = _load_conformance()
    assert doc["fixture_version"] == "route-time-conformance/v1"

    for vec in doc["jcs_preview_hash_vectors"]:
        assert canonicalize_jcs(vec["payload"]) == vec["expected_jcs"]
        assert compute_jcs_sha256(vec["payload"]) == vec["expected_sha256"]

    for vec in doc["route_validation_vectors"]:
        route = _hydrate_candidate_route(vec["route"])
        actual = validate_candidate_route(route)
        exp = vec["expected"]
        assert actual.is_structurally_valid is exp["is_structurally_valid"]
        assert actual.is_complete_for_standard_finalize is exp["is_complete_for_standard_finalize"]
        assert actual.estimate_status == exp["estimate_status"]
        if "distinct_countries" in exp:
            assert list(actual.distinct_countries) == exp["distinct_countries"]
        if "country_reentry_warnings" in exp:
            assert list(actual.country_reentry_warnings) == exp["country_reentry_warnings"]
        for prefix in exp.get("required_structural_error_prefixes", []):
            assert any(err.startswith(prefix) for err in actual.structural_errors)

    for vec in doc["candidate_route_structure_preview_vectors"]:
        route = _hydrate_candidate_route(vec["route"])
        cr_cmd = _hydrate_candidate_command(vec["command"])
        now_dt = datetime.fromisoformat(vec["now_utc"].replace("Z", "+00:00"))
        cr_preview = preview_candidate_route_structure_change(route, cr_cmd, now_utc=now_dt)
        exp = vec["expected"]
        assert cr_preview.preview_input_hash == exp["preview_input_hash"]
        assert cr_preview.preview_token == exp["preview_token"]
        assert list(cr_preview.blocking_reasons) == exp["blocking_reasons"]
        assert (
            list(cr_preview.broken_transits_with_data_ids) == exp["broken_transits_with_data_ids"]
        )
        assert list(cr_preview.reusable_broken_transit_ids) == exp["reusable_broken_transit_ids"]
        assert list(cr_preview.orphaned_day_trip_ids) == exp["orphaned_day_trip_ids"]
        assert [[a, b] for a, b in cr_preview.adjacent_merge_pairs] == exp["adjacent_merge_pairs"]
        assert list(cr_preview.country_reentry_warnings) == exp["country_reentry_warnings"]
        assert cr_preview.resulting_estimate_status == exp["resulting_estimate_status"]

    for vec in doc["trip_plan_structure_preview_vectors"]:
        plan = _hydrate_trip_plan(vec["plan"])
        plan_cmd = _hydrate_plan_command(vec["command"])
        now_dt = datetime.fromisoformat(vec["now_utc"].replace("Z", "+00:00"))
        plan_preview = preview_structure_change(plan, plan_cmd, now_utc=now_dt)
        exp = vec["expected"]
        assert plan_preview.preview_input_hash == exp["preview_input_hash"]
        assert plan_preview.preview_token == exp["preview_token"]
        assert list(plan_preview.blocking_reasons) == exp["blocking_reasons"]
        assert list(plan_preview.affected_hard_booking_ids) == exp["affected_hard_booking_ids"]
        assert (
            list(plan_preview.broken_transits_with_data_ids) == exp["broken_transits_with_data_ids"]
        )
        assert list(plan_preview.reusable_broken_transit_ids) == exp["reusable_broken_transit_ids"]
        assert list(plan_preview.orphaned_day_trip_ids) == exp["orphaned_day_trip_ids"]
        assert [[a, b] for a, b in plan_preview.adjacent_merge_pairs] == exp["adjacent_merge_pairs"]
        assert list(plan_preview.boundaries_changed) == exp["boundaries_changed"]
        assert list(plan_preview.visa_reentry_warnings) == exp["visa_reentry_warnings"]
        assert plan_preview.resulting_leg_count == exp["resulting_leg_count"]
        assert plan_preview.resulting_total_days == exp["resulting_total_days"]


def test_candidate_route_two_phase_protects_and_retains_displaced_transit_data() -> None:
    route = _make_japan_candidate_route()
    cmd = CandidateRemoveStopCommand(stop_id="s-kyo")
    preview = preview_candidate_route_structure_change(route, cmd, now_utc=NOW)

    assert preview.can_proceed_with_decisions is True
    assert preview.adjacent_merge_pairs == (("s-tyo1", "s-tyo2"),)
    assert preview.broken_transits_with_data_ids == ("ct-1", "ct-3")
    # ct-3 (TYO->OSA) matches the merged slot (s-tyo1->s-osa); ct-1 (TYO->KYO) does not.
    assert preview.reusable_broken_transit_ids == ("ct-3",)
    assert preview.orphaned_day_trip_ids == ("dt-nara",)

    # Missing merge confirmation fails closed.
    with pytest.raises(DecisionRequiredError) as merge_err:
        apply_candidate_route_structure_change(route, cmd, preview, now_utc=NOW)
    assert merge_err.value.code == "ADJACENT_CITY_MERGE_CONFIRMATION_REQUIRED"

    # Missing broken transit decision fails closed (never silently drops transit options).
    with pytest.raises(DecisionRequiredError) as tr_err:
        apply_candidate_route_structure_change(
            route,
            cmd,
            preview,
            decisions=CandidateStructureDecisions(confirm_adjacent_city_merge=True),
            now_utc=NOW,
        )
    assert tr_err.value.code == "BROKEN_TRANSIT_DECISION_REQUIRED"

    # Incompatible REUSE on ct-1 (TYO->KYO onto TYO->OSA) fails closed.
    with pytest.raises(RouteInvariantError) as reuse_err:
        apply_candidate_route_structure_change(
            route,
            cmd,
            preview,
            decisions=CandidateStructureDecisions(
                confirm_adjacent_city_merge=True,
                transit_data_actions=(("ct-1", "REUSE"), ("ct-3", "REUSE")),
                day_trip_actions=(("dt-nara", CandidateDayTripDecision("REMOVE")),),
            ),
            now_utc=NOW,
        )
    assert reuse_err.value.code == "TRANSIT_REUSE_INCOMPATIBLE"

    # Missing orphaned Day-Trip decision fails closed.
    with pytest.raises(DecisionRequiredError) as dt_err:
        apply_candidate_route_structure_change(
            route,
            cmd,
            preview,
            decisions=CandidateStructureDecisions(
                confirm_adjacent_city_merge=True,
                transit_data_actions=(
                    ("ct-1", "KEEP_IN_NEEDS_REVIEW"),
                    ("ct-3", "REUSE"),
                ),
            ),
            now_utc=NOW,
        )
    assert dt_err.value.code == "ORPHAN_DAY_TRIP_DECISION_REQUIRED"

    # Explicit KEEP_IN_NEEDS_REVIEW retains ct-1's full options/estimates without forcing discard,
    # while REUSE migrates ct-3 onto the merged (s-tyo1 -> s-osa) slot (BR-01.15, AC-01.15).
    updated = apply_candidate_route_structure_change(
        route,
        cmd,
        preview,
        decisions=CandidateStructureDecisions(
            confirm_adjacent_city_merge=True,
            transit_data_actions=(
                ("ct-1", "KEEP_IN_NEEDS_REVIEW"),
                ("ct-3", "REUSE"),
            ),
            day_trip_actions=(("dt-nara", CandidateDayTripDecision("REASSIGN_STOP", "s-osa")),),
        ),
        now_utc=NOW,
    )
    assert updated.route_revision == route.route_revision + 1
    assert [s.stop_id for s in updated.main_stops] == ["s-tyo1", "s-osa"]
    assert updated.main_stops[0].nights == 3  # merged 2 + 1
    assert updated.main_stops[0].estimated_minor == 90000  # merged 60000 + 30000
    assert len(updated.transits) == 1
    reused = updated.transits[0]
    assert reused.transit_id == "ct-3"
    assert reused.from_stop_id == "s-tyo1"
    assert reused.to_stop_id == "s-osa"
    assert reused.selected_option_id == "opt-nozomi"
    assert reused.estimated_minor == 14500

    # Verify ct-1 was preserved in displaced_transits_needs_review (zero silent loss).
    assert len(updated.displaced_transits_needs_review) == 1
    parked = updated.displaced_transits_needs_review[0]
    assert parked.original_transit.transit_id == "ct-1"
    assert parked.original_transit.estimated_minor == 14000
    assert parked.original_from_city_code == "TYO"
    assert parked.original_to_city_code == "KYO"

    # Regression (P2): Inserting stop X into populated A->B has no compatible reuse slot,
    # yet KEEP_IN_NEEDS_REVIEW preserves the full A->B transit options/estimates cleanly.
    insert_cmd = CandidateInsertStopCommand(
        stop=CandidateMainStop("s-nag", "NAGOYA", "JP", "Asia/Tokyo", 0, 5000),
        insert_index=1,
    )
    insert_prev = preview_candidate_route_structure_change(updated, insert_cmd, now_utc=NOW)
    assert insert_prev.broken_transits_with_data_ids == ("ct-3",)
    assert insert_prev.reusable_broken_transit_ids == ()
    inserted = apply_candidate_route_structure_change(
        updated,
        insert_cmd,
        insert_prev,
        decisions=CandidateStructureDecisions(
            transit_data_actions=(("ct-3", "KEEP_IN_NEEDS_REVIEW"),),
        ),
        now_utc=NOW,
    )
    assert len(inserted.displaced_transits_needs_review) == 2
    retained_ids = {e.original_transit.transit_id for e in inserted.displaced_transits_needs_review}
    assert retained_ids == {"ct-1", "ct-3"}
    ct3_retained = next(
        e
        for e in inserted.displaced_transits_needs_review
        if e.original_transit.transit_id == "ct-3"
    )
    assert ct3_retained.original_transit.selected_option_id == "opt-nozomi"
    assert ct3_retained.original_transit.estimated_minor == 14500
    assert validate_candidate_route(inserted).is_structurally_valid is True


def test_candidate_route_repreview_required_guards_and_explicit_merge() -> None:
    route = _make_japan_candidate_route()
    cmd = CandidateRemoveDayTripCommand(day_trip_id="dt-nara")
    preview = preview_candidate_route_structure_change(route, cmd, now_utc=NOW)

    # 1. Stale revision
    drifted_rev = replace(route, route_revision=route.route_revision + 1)
    with pytest.raises(RepreviewRequiredError) as err1:
        apply_candidate_route_structure_change(drifted_rev, cmd, preview, now_utc=NOW)
    assert err1.value.code == "REPREVIEW_REQUIRED_STALE_REVISION"

    # 2. Upgraded rule_set_version
    with pytest.raises(RepreviewRequiredError) as err2:
        apply_candidate_route_structure_change(
            route,
            cmd,
            preview,
            now_utc=NOW,
            current_rule_set_version="route-rules/v2",
        )
    assert err2.value.code == "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"

    # 3. Expired token
    with pytest.raises(RepreviewRequiredError) as err3:
        apply_candidate_route_structure_change(
            route,
            cmd,
            preview,
            now_utc=NOW + timedelta(minutes=16),
        )
    assert err3.value.code == "REPREVIEW_REQUIRED_TOKEN_EXPIRED"

    # 4. Impact drift (same revision, mutated route estimate including > 2^53 value)
    drifted_state = replace(
        route,
        main_stops=(
            CandidateMainStop("s-tyo1", "TYO", "JP", "Asia/Tokyo", 2, 9007199254740993),
            *route.main_stops[1:],
        ),
    )
    with pytest.raises(RepreviewRequiredError) as err4:
        apply_candidate_route_structure_change(drifted_state, cmd, preview, now_utc=NOW)
    assert err4.value.code == "REPREVIEW_REQUIRED_IMPACT_DRIFT"

    # 5. Explicit merge command on adjacent duplicate draft stops repairs cleanly.
    draft_adj = CandidateRoute(
        route_id="cr-draft",
        route_revision=1,
        total_days=4,
        expected_travelers=1,
        main_stops=(
            CandidateMainStop("a", "TYO", "JP", "Asia/Tokyo", 1, 20000),
            CandidateMainStop("b", "TYO", "JP", "Asia/Tokyo", 2, 30000),
        ),
        transits=(CandidateTransit("t-ab", "a", "b", "UNSPECIFIED"),),
    )
    merge_cmd = CandidateMergeAdjacentStopsCommand("a", "b")
    merge_prev = preview_candidate_route_structure_change(draft_adj, merge_cmd, now_utc=NOW)
    assert merge_prev.adjacent_merge_pairs == (("a", "b"),)
    merged = apply_candidate_route_structure_change(
        draft_adj,
        merge_cmd,
        merge_prev,
        decisions=CandidateStructureDecisions(confirm_adjacent_city_merge=True),
        now_utc=NOW,
    )
    assert [s.stop_id for s in merged.main_stops] == ["a"]
    assert merged.main_stops[0].nights == 3
    assert len(merged.transits) == 0


def test_finalization_preserves_plan_data_and_restores_unchanged_known_route() -> None:
    # Regression (P2 / AC-ST10): Known-route shortcut with UNSET baseline and missing estimates
    # MUST restore cleanly when returned to Exploring and re-selected unmodified.
    incomplete = CandidateRoute(
        route_id="cr-known",
        route_revision=1,
        total_days=4,
        expected_travelers=2,
        main_stops=(
            CandidateMainStop("s1", "HAN", "VN", "Asia/Ho_Chi_Minh", 2, None),
            CandidateMainStop("s2", "DAD", "VN", "Asia/Ho_Chi_Minh", 1, None),
        ),
        transits=(CandidateTransit("ct1", "s1", "s2", "UNSPECIFIED"),),
        start_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
        end_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
    )
    with pytest.raises(IncompleteCandidateRouteError):
        finalize_candidate_route(incomplete, plan_id="plan-1")

    known_plan = start_planning_from_known_route(incomplete, plan_id="plan-known")
    assert known_plan.initial_target_budget_status == "UNSET"
    assert known_plan.initial_target_budget_minor is None
    known_with_details = replace(
        known_plan,
        wishlist_place_ids=("place-hoan-kiem",),
        schedule_items=(
            ScheduleItemRecord(
                "it-known-1",
                "leg-s1",
                None,
                "Old Quarter Dinner",
                1,
                1080,
                1200,
                "HARD_BOOKING",
                status="SCHEDULED",
            ),
        ),
    )
    mirrored_known = return_plan_to_exploring(known_with_details, new_route_id="cr-known-mirror")
    restored_known = finalize_candidate_route(
        mirrored_known,
        plan_id="plan-known",
        existing_plan=known_with_details,
    )
    assert restored_known == known_with_details
    assert restored_known.initial_target_budget_status == "UNSET"

    # Modifying an incomplete mirrored known-route STILL triggers the completeness gate.
    edited_incomplete = replace(
        mirrored_known,
        main_stops=(
            replace(mirrored_known.main_stops[0], nights=1),
            replace(mirrored_known.main_stops[1], nights=2),
        ),
    )
    with pytest.raises(IncompleteCandidateRouteError):
        finalize_candidate_route(
            edited_incomplete,
            plan_id="plan-known",
            existing_plan=known_with_details,
        )

    # Regression (P1 / BR-ST04): Returning to Exploring, changing one estimate from 100 -> 101,
    # and re-finalizing MUST preserve schedule_items (incl. HARD_BOOKING), wishlist_place_ids,
    # bookings, and prior needs_review entries with zero data loss!
    complete = CandidateRoute(
        route_id="cr-complete",
        route_revision=1,
        total_days=4,
        expected_travelers=2,
        main_stops=(
            CandidateMainStop("s1", "HAN", "VN", "Asia/Ho_Chi_Minh", 2, 100),
            CandidateMainStop("s2", "DAD", "VN", "Asia/Ho_Chi_Minh", 1, 200),
        ),
        transits=(
            CandidateTransit(
                "ct1",
                "s1",
                "s2",
                "SPECIFIED",
                estimated_minor=50,
                estimated_duration_minutes=80,
            ),
        ),
        day_trips=(CandidateDayTrip("dt1", "s1", "NINHBINH", "VN", 30),),
        day_budget_contexts=((1, "s1"), (2, "s1"), (3, "s1"), (4, "s2")),
        start_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
        end_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
    )
    base_plan = finalize_candidate_route(complete, plan_id="plan-std")
    enriched_plan = replace(
        base_plan,
        bookings=(
            BookingRecord("bk-han", "Hanoi Hotel", True, "LEG", "leg-s1", scheduled_day=1),
            BookingRecord("bk-dad", "Da Nang Resort", True, "LEG", "leg-s2", scheduled_day=4),
        ),
        schedule_items=(
            ScheduleItemRecord(
                "it-hb-han",
                "leg-s1",
                None,
                "Water Puppet Show",
                2,
                1140,
                1230,
                "HARD_BOOKING",
                booking_id="bk-han",
                status="SCHEDULED",
            ),
            ScheduleItemRecord(
                "it-flex-dad",
                "leg-s2",
                None,
                "My Khe Beach",
                4,
                540,
                660,
                "FLEXIBLE",
                place_id="place-my-khe",
                status="SCHEDULED",
            ),
        ),
        wishlist_place_ids=("place-hoan-kiem", "place-ba-na"),
        needs_review=(
            NeedsReviewEntry(
                entry_id="nr-prior-1",
                source_kind="BOOKING",
                source_id="bk-old",
                reason="PRIOR_EDIT",
                original_target_id="leg-old",
            ),
        ),
    )

    mirrored = return_plan_to_exploring(enriched_plan, new_route_id="cr-mirrored")
    # Change ONLY stop s1 estimate from 100 -> 101 and re-finalize.
    tweaked_estimate_route = replace(
        mirrored,
        main_stops=(replace(mirrored.main_stops[0], estimated_minor=101), mirrored.main_stops[1]),
    )
    refinalized = finalize_candidate_route(
        tweaked_estimate_route,
        plan_id="plan-std",
        existing_plan=enriched_plan,
    )
    assert refinalized.plan_revision == enriched_plan.plan_revision + 1
    assert refinalized.initial_target_budget_minor == 380  # immutable original baseline!
    assert refinalized.forecast_revision == enriched_plan.forecast_revision + 1
    assert {it.item_id: it.status for it in refinalized.schedule_items} == {
        "it-hb-han": "SCHEDULED",
        "it-flex-dad": "SCHEDULED",
    }
    assert refinalized.wishlist_place_ids == ("place-hoan-kiem", "place-ba-na")
    assert any(nr.entry_id == "nr-prior-1" for nr in refinalized.needs_review)
    assert {bk.booking_id: bk.status for bk in refinalized.bookings} == {
        "bk-han": "ACTIVE",
        "bk-dad": "ACTIVE",
    }

    # Structurally different re-finalization (dropping s2 / Da Nang) previews & preserves
    # displaced HardBookings, schedule items, wishlist, and prior Needs Review entries safely.
    single_stop_route = CandidateRoute(
        route_id="cr-hanoi-only",
        route_revision=2,
        total_days=4,
        expected_travelers=2,
        main_stops=(CandidateMainStop("s1", "HAN", "VN", "Asia/Ho_Chi_Minh", 3, 250),),
        transits=(),
        day_trips=(CandidateDayTrip("dt1", "s1", "NINHBINH", "VN", 30),),
        day_budget_contexts=((1, "s1"), (2, "s1"), (3, "s1"), (4, "s1")),
        start_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
        end_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
    )
    refin_prev = preview_refinalize_candidate_route(single_stop_route, enriched_plan)
    assert refin_prev.is_exact_restore is False
    assert refin_prev.displaced_hard_booking_ids == ("bk-dad",)
    assert refin_prev.unscheduled_item_ids == ("it-flex-dad",)
    assert refin_prev.displaced_transit_ids == ("ilt-ct1",)

    # Explicit CANCEL_OPERATION on displaced HardBooking aborts safely.
    with pytest.raises(HardBookingProtectionError):
        finalize_candidate_route(
            single_stop_route,
            plan_id="plan-std",
            existing_plan=enriched_plan,
            decisions=RefinalizeDecisions(hard_booking_actions=(("bk-dad", "CANCEL_OPERATION"),)),
        )

    # Missing HardBooking decision fails closed BY DEFAULT (ADR-005).
    with pytest.raises(DecisionRequiredError) as default_err:
        finalize_candidate_route(
            single_stop_route,
            plan_id="plan-std",
            existing_plan=enriched_plan,
        )
    assert default_err.value.code == "HARD_BOOKING_DECISION_REQUIRED"

    # REATTACH_IF_VALID on an already-displaced HardBooking fails closed.
    with pytest.raises(HardBookingProtectionError) as reattach_err:
        finalize_candidate_route(
            single_stop_route,
            plan_id="plan-std",
            existing_plan=enriched_plan,
            decisions=RefinalizeDecisions(hard_booking_actions=(("bk-dad", "REATTACH_IF_VALID"),)),
        )
    assert reattach_err.value.code == "HARD_BOOKING_REATTACH_INVALID"

    # Re-finalizing with KEEP_IN_NEEDS_REVIEW preserves ALL items, wishlist, and prior reviews.
    replaced_plan = finalize_candidate_route(
        single_stop_route,
        plan_id="plan-std",
        existing_plan=enriched_plan,
        decisions=RefinalizeDecisions(
            hard_booking_actions=(("bk-dad", "KEEP_IN_NEEDS_REVIEW"),),
        ),
    )
    assert replaced_plan.initial_target_budget_minor == 380
    assert {bk.booking_id: bk.status for bk in replaced_plan.bookings} == {
        "bk-han": "ACTIVE",
        "bk-dad": "NEEDS_REVIEW",
    }
    assert {it.item_id: it.status for it in replaced_plan.schedule_items} == {
        "it-hb-han": "SCHEDULED",
        "it-flex-dad": "UNSCHEDULED",
    }
    assert set(replaced_plan.wishlist_place_ids) >= {
        "place-hoan-kiem",
        "place-ba-na",
        "place-my-khe",
    }
    nr_ids = {nr.entry_id for nr in replaced_plan.needs_review}
    assert "nr-prior-1" in nr_ids
    assert "nr-refinalize-bk-dad" in nr_ids
    assert "nr-refinalize-transit-ilt-ct1" in nr_ids
    assert_plan_invariants(replaced_plan)


def test_refinalize_reconciles_destination_boundary_and_default_hard_booking_decisions() -> None:
    """Regressions for B1 review P2s: leg/day-trip destinations, boundaries, default decisions."""
    route = CandidateRoute(
        route_id="cr-vn",
        route_revision=1,
        total_days=4,
        expected_travelers=2,
        main_stops=(
            CandidateMainStop("a", "HAN", "VN", "Asia/Ho_Chi_Minh", 2, 100),
            CandidateMainStop("b", "DAD", "VN", "Asia/Ho_Chi_Minh", 1, 200),
        ),
        transits=(
            CandidateTransit(
                "ct1",
                "a",
                "b",
                "SPECIFIED",
                estimated_minor=50,
                estimated_duration_minutes=80,
            ),
        ),
        day_trips=(CandidateDayTrip("dt1", "a", "NINHBINH", "VN", 30),),
        day_budget_contexts=((1, "a"), (2, "a"), (3, "a"), (4, "b")),
        start_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
        end_boundary=BoundaryPoint("SGN", "VN", "Asia/Ho_Chi_Minh"),
    )
    base_plan = finalize_candidate_route(route, plan_id="plan-vn")
    assert [leg.leg_id for leg in base_plan.legs] == ["leg-a", "leg-b"]
    assert [bt.boundary_transit_id for bt in base_plan.boundary_transits] == [
        "bt-start-leg-a",
        "bt-end-leg-b",
    ]
    assert [dt.day_trip_id for dt in base_plan.day_trips] == ["dt-dt1"]

    enriched_plan = replace(
        base_plan,
        day_trips=(
            replace(
                base_plan.day_trips[0],
                scheduled_day=2,
                place_ids=("place-trang-an",),
            ),
        ),
        bookings=(
            BookingRecord("bk-han-hotel", "Hanoi Hotel", True, "LEG", "leg-a", scheduled_day=1),
            BookingRecord("bk-dad-hotel", "Da Nang Resort", True, "LEG", "leg-b", scheduled_day=4),
            BookingRecord(
                "bk-flight-han-dad",
                "HAN->DAD Flight",
                True,
                "TRANSIT",
                "ilt-ct1",
                scheduled_day=3,
            ),
            BookingRecord(
                "bk-dt-nb",
                "Ninh Binh Boat Tour",
                True,
                "DAY_TRIP",
                "dt-dt1",
                scheduled_day=2,
            ),
            BookingRecord(
                "bk-bt-start",
                "SGN->HAN Flight",
                True,
                "BOUNDARY_TRANSIT",
                "bt-start-leg-a",
                scheduled_day=1,
            ),
            BookingRecord(
                "bk-bt-end",
                "DAD->SGN Flight",
                True,
                "BOUNDARY_TRANSIT",
                "bt-end-leg-b",
                scheduled_day=4,
            ),
        ),
        schedule_items=(
            ScheduleItemRecord(
                "it-hb-han",
                "leg-a",
                None,
                "Hanoi Check-in",
                1,
                840,
                900,
                "HARD_BOOKING",
                booking_id="bk-han-hotel",
                status="SCHEDULED",
            ),
            ScheduleItemRecord(
                "it-hb-standalone",
                "leg-a",
                None,
                "Non-refundable Hanoi Tasting Menu",
                2,
                1140,
                1260,
                "HARD_BOOKING",
                booking_id=None,
                status="SCHEDULED",
            ),
        ),
    )
    assert_plan_invariants(enriched_plan)
    mirrored = return_plan_to_exploring(enriched_plan, new_route_id="cr-vn-mirror")

    # 1a. Leg destination change on mirrored stop 'a' (HAN -> HUE) must allocate a fresh leg ID,
    # detect all displaced bookings/items, and require explicit dispositions by default.
    hue_route = replace(
        mirrored,
        main_stops=(
            replace(mirrored.main_stops[0], city_code="HUE"),
            mirrored.main_stops[1],
        ),
    )
    hue_preview = preview_refinalize_candidate_route(hue_route, enriched_plan)
    assert hue_preview.is_exact_restore is False
    assert hue_preview.displaced_hard_booking_ids == (
        "bk-bt-start",
        "bk-dt-nb",
        "bk-flight-han-dad",
        "bk-han-hotel",
    )
    assert hue_preview.displaced_hard_schedule_item_ids == ("it-hb-han", "it-hb-standalone")
    assert hue_preview.displaced_day_trip_ids == ("dt-dt1",)

    with pytest.raises(DecisionRequiredError) as hue_default_err:
        finalize_candidate_route(hue_route, plan_id="plan-vn", existing_plan=enriched_plan)
    assert hue_default_err.value.code == "HARD_BOOKING_DECISION_REQUIRED"

    # Supplying decisions for bookings only (omitting standalone HARD_BOOKING item) fails closed.
    with pytest.raises(DecisionRequiredError) as standalone_err:
        finalize_candidate_route(
            hue_route,
            plan_id="plan-vn",
            existing_plan=enriched_plan,
            decisions=RefinalizeDecisions(
                hard_booking_actions=(
                    ("bk-han-hotel", "KEEP_IN_NEEDS_REVIEW"),
                    ("bk-flight-han-dad", "KEEP_IN_NEEDS_REVIEW"),
                    ("bk-dt-nb", "KEEP_IN_NEEDS_REVIEW"),
                    ("bk-bt-start", "KEEP_IN_NEEDS_REVIEW"),
                )
            ),
        )
    assert standalone_err.value.code == "HARD_BOOKING_DECISION_REQUIRED"

    hue_plan = finalize_candidate_route(
        hue_route,
        plan_id="plan-vn",
        existing_plan=enriched_plan,
        decisions=RefinalizeDecisions(
            hard_booking_actions=(
                ("bk-han-hotel", "KEEP_IN_NEEDS_REVIEW"),
                ("bk-flight-han-dad", "KEEP_IN_NEEDS_REVIEW"),
                ("bk-dt-nb", "KEEP_IN_NEEDS_REVIEW"),
                ("bk-bt-start", "KEEP_IN_NEEDS_REVIEW"),
                ("it-hb-standalone", "KEEP_IN_NEEDS_REVIEW"),
            )
        ),
    )
    assert hue_plan.legs[0].city_code == "HUE"
    assert hue_plan.legs[0].leg_id != "leg-a"
    assert hue_plan.legs[1].leg_id == "leg-b"
    assert {bk.booking_id: bk.status for bk in hue_plan.bookings} == {
        "bk-han-hotel": "NEEDS_REVIEW",
        "bk-dad-hotel": "ACTIVE",
        "bk-flight-han-dad": "NEEDS_REVIEW",
        "bk-dt-nb": "NEEDS_REVIEW",
        "bk-bt-start": "NEEDS_REVIEW",
        "bk-bt-end": "ACTIVE",
    }
    assert {it.item_id: it.status for it in hue_plan.schedule_items} == {
        "it-hb-han": "NEEDS_REVIEW",
        "it-hb-standalone": "NEEDS_REVIEW",
    }
    assert_plan_invariants(hue_plan)

    # 1b. Day-Trip destination change (NINHBINH -> HALONG) on BOTH mirrored ('from-dt-dt1')
    # and direct ('dt1') routes must displace the Day-Trip HardBooking and allocate a fresh ID.
    mirrored_halong = replace(
        mirrored,
        day_trips=(replace(mirrored.day_trips[0], city_code="HALONG"),),
    )
    direct_halong = replace(
        route,
        day_trips=(CandidateDayTrip("dt1", "a", "HALONG", "VN", 30),),
    )
    for halong_route in (mirrored_halong, direct_halong):
        dt_preview = preview_refinalize_candidate_route(halong_route, enriched_plan)
        assert dt_preview.displaced_hard_booking_ids == ("bk-dt-nb",)
        assert dt_preview.displaced_day_trip_ids == ("dt-dt1",)

        with pytest.raises(DecisionRequiredError) as dt_default_err:
            finalize_candidate_route(halong_route, plan_id="plan-vn", existing_plan=enriched_plan)
        assert dt_default_err.value.code == "HARD_BOOKING_DECISION_REQUIRED"

        halong_plan = finalize_candidate_route(
            halong_route,
            plan_id="plan-vn",
            existing_plan=enriched_plan,
            decisions=RefinalizeDecisions(
                hard_booking_actions=(("bk-dt-nb", "KEEP_IN_NEEDS_REVIEW"),)
            ),
        )
        assert len(halong_plan.day_trips) == 1
        assert halong_plan.day_trips[0].city_code == "HALONG"
        assert halong_plan.day_trips[0].day_trip_id != "dt-dt1"
        assert {bk.booking_id: bk.status for bk in halong_plan.bookings} == {
            "bk-han-hotel": "ACTIVE",
            "bk-dad-hotel": "ACTIVE",
            "bk-flight-han-dad": "ACTIVE",
            "bk-dt-nb": "NEEDS_REVIEW",
            "bk-bt-start": "ACTIVE",
            "bk-bt-end": "ACTIVE",
        }
        assert "place-trang-an" in halong_plan.wishlist_place_ids
        assert_plan_invariants(halong_plan)

    # 2a. Start boundary endpoint change (SGN -> SIN) must allocate a fresh boundary-transit ID,
    # report the original SGN->HAN flight booking as displaced, and require explicit disposition.
    sin_start_route = replace(
        mirrored,
        start_boundary=BoundaryPoint("SIN", "SG", "Asia/Singapore"),
    )
    start_bt_preview = preview_refinalize_candidate_route(sin_start_route, enriched_plan)
    assert start_bt_preview.displaced_hard_booking_ids == ("bk-bt-start",)

    with pytest.raises(DecisionRequiredError) as start_bt_err:
        finalize_candidate_route(sin_start_route, plan_id="plan-vn", existing_plan=enriched_plan)
    assert start_bt_err.value.code == "HARD_BOOKING_DECISION_REQUIRED"

    sin_start_plan = finalize_candidate_route(
        sin_start_route,
        plan_id="plan-vn",
        existing_plan=enriched_plan,
        decisions=RefinalizeDecisions(
            hard_booking_actions=(("bk-bt-start", "KEEP_IN_NEEDS_REVIEW"),)
        ),
    )
    new_start_bt = next(
        bt for bt in sin_start_plan.boundary_transits if bt.boundary_kind == "START"
    )
    assert new_start_bt.from_location_code == "SIN"
    assert new_start_bt.to_location_code == "HAN"
    assert new_start_bt.boundary_transit_id != "bt-start-leg-a"
    assert {bk.booking_id: bk.status for bk in sin_start_plan.bookings} == {
        "bk-han-hotel": "ACTIVE",
        "bk-dad-hotel": "ACTIVE",
        "bk-flight-han-dad": "ACTIVE",
        "bk-dt-nb": "ACTIVE",
        "bk-bt-start": "NEEDS_REVIEW",
        "bk-bt-end": "ACTIVE",
    }
    assert_plan_invariants(sin_start_plan)

    # 2b. End boundary endpoint change (SGN -> SIN) similarly displaces DAD->SGN booking.
    sin_end_route = replace(
        mirrored,
        end_boundary=BoundaryPoint("SIN", "SG", "Asia/Singapore"),
    )
    end_bt_preview = preview_refinalize_candidate_route(sin_end_route, enriched_plan)
    assert end_bt_preview.displaced_hard_booking_ids == ("bk-bt-end",)

    with pytest.raises(DecisionRequiredError) as end_bt_err:
        finalize_candidate_route(sin_end_route, plan_id="plan-vn", existing_plan=enriched_plan)
    assert end_bt_err.value.code == "HARD_BOOKING_DECISION_REQUIRED"

    sin_end_plan = finalize_candidate_route(
        sin_end_route,
        plan_id="plan-vn",
        existing_plan=enriched_plan,
        decisions=RefinalizeDecisions(
            hard_booking_actions=(("bk-bt-end", "KEEP_IN_NEEDS_REVIEW"),)
        ),
    )
    new_end_bt = next(bt for bt in sin_end_plan.boundary_transits if bt.boundary_kind == "END")
    assert new_end_bt.from_location_code == "DAD"
    assert new_end_bt.to_location_code == "SIN"
    assert new_end_bt.boundary_transit_id != "bt-end-leg-b"
    assert {bk.booking_id: bk.status for bk in sin_end_plan.bookings} == {
        "bk-han-hotel": "ACTIVE",
        "bk-dad-hotel": "ACTIVE",
        "bk-flight-han-dad": "ACTIVE",
        "bk-dt-nb": "ACTIVE",
        "bk-bt-start": "ACTIVE",
        "bk-bt-end": "NEEDS_REVIEW",
    }
    assert_plan_invariants(sin_end_plan)


def test_trip_plan_structure_hard_booking_promotion_and_unsupported_demotion() -> None:
    base_plan = TripPlan(
        plan_id="plan-struct",
        plan_revision=1,
        plan_revision_id="plan-struct-rev-1",
        trip_state="PLANNING",
        total_days=5,
        expected_travelers=2,
        legs=(
            TripLeg("leg-tyo", "TYO", "JP", "Asia/Tokyo", 1, 4, 3, estimated_minor=90000),
            TripLeg("leg-kyo", "KYO", "JP", "Asia/Tokyo", 4, 5, 1, estimated_minor=35000),
        ),
        inter_leg_transits=(
            InterLegTransit(
                "tr-tk",
                "leg-tyo",
                "leg-kyo",
                "SPECIFIED",
                departure_day=4,
                estimated_minor=14000,
                estimated_duration_minutes=135,
            ),
        ),
        day_trips=(DayTripDestination("dt-nikko", "leg-tyo", "NIKKO", "JP", scheduled_day=2),),
        bookings=(BookingRecord("bk-1", "Kyoto Hotel", True, "LEG", "leg-kyo", scheduled_day=4),),
        schedule_items=(
            ScheduleItemRecord(
                "it-hb",
                "leg-tyo",
                None,
                "TeamLab Ticket",
                2,
                600,
                720,
                "HARD_BOOKING",
                status="SCHEDULED",
            ),
        ),
    )

    with pytest.raises(UnsupportedCommandError) as unsup:
        preview_structure_change(
            base_plan,
            DemoteTripLegToDayTripCommand("leg-kyo", "leg-tyo"),
            now_utc=NOW,
        )
    assert unsup.value.code == "TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED"

    # Optimizer proposal touching HardBooking fails closed with HardBookingProtectionError.
    opt_cmd = ApplyScheduleProposalCommand(proposals=(ScheduleSlotProposal("it-hb", 3, 600, 720),))
    opt_prev = preview_structure_change(base_plan, opt_cmd, now_utc=NOW)
    assert not opt_prev.can_proceed_with_decisions
    with pytest.raises(HardBookingProtectionError):
        apply_structure_change(base_plan, opt_cmd, opt_prev, now_utc=NOW)

    # Promote Day-Trip splitting base leg (Tokyo -> Nikko -> Tokyo-return -> Kyoto).
    promo_cmd = PromoteDayTripToTripLegCommand(
        day_trip_id="dt-nikko",
        new_leg_id="leg-nikko",
        new_leg_timezone="Asia/Tokyo",
        nights=1,
        split_base_leg=True,
        return_leg_id="leg-tyo-ret",
        added_days=1,
        duration_strategy="EXTEND_TRIP",
    )
    promo_prev = preview_structure_change(base_plan, promo_cmd, now_utc=NOW)
    assert promo_prev.can_proceed_with_decisions is True
    assert promo_prev.resulting_leg_count == 4
    assert promo_prev.resulting_total_days == 6
    promoted = apply_structure_change(
        base_plan,
        promo_cmd,
        promo_prev,
        decisions=StructureChangeDecisions(
            hard_booking_actions=(("bk-1", "KEEP_IN_NEEDS_REVIEW"),),
            transit_data_actions=(("tr-tk", "KEEP_IN_NEEDS_REVIEW"),),
        ),
        now_utc=NOW,
    )
    assert [leg.leg_id for leg in promoted.legs] == [
        "leg-tyo",
        "leg-nikko",
        "leg-tyo-ret",
        "leg-kyo",
    ]
    assert len(promoted.inter_leg_transits) == 3
    assert promoted.day_trips == ()
    assert_plan_invariants(promoted)

    rem_cmd = RemoveTripLegCommand(leg_id="leg-kyo")
    rem_prev = preview_structure_change(promoted, rem_cmd, now_utc=NOW)
    assert rem_prev.can_proceed_with_decisions is True
    removed = apply_structure_change(
        promoted,
        rem_cmd,
        rem_prev,
        decisions=StructureChangeDecisions(
            day_trip_actions=(),
            transit_data_actions=tuple(
                (tid, "KEEP_IN_NEEDS_REVIEW") for tid in rem_prev.broken_transits_with_data_ids
            ),
        ),
        now_utc=NOW,
    )
    assert len(removed.legs) == 3
    assert len(removed.inter_leg_transits) == 2
    assert_plan_invariants(removed)


def test_500_sequence_property_invariants_for_candidate_route_and_trip_plan() -> None:
    rng = random.Random(20261207)  # noqa: S311
    city_pool = [
        ("TYO", "JP", "Asia/Tokyo"),
        ("KYO", "JP", "Asia/Tokyo"),
        ("OSA", "JP", "Asia/Tokyo"),
        ("SEL", "KR", "Asia/Seoul"),
        ("PUS", "KR", "Asia/Seoul"),
        ("HAN", "VN", "Asia/Ho_Chi_Minh"),
        ("DAD", "VN", "Asia/Ho_Chi_Minh"),
        ("SGN", "VN", "Asia/Ho_Chi_Minh"),
        ("BKK", "TH", "Asia/Bangkok"),
        ("SIN", "SG", "Asia/Singapore"),
    ]

    route = CandidateRoute(
        route_id="prop-cr",
        route_revision=1,
        total_days=20,
        expected_travelers=2,
        main_stops=(
            CandidateMainStop("s0", "TYO", "JP", "Asia/Tokyo", 2, 40000),
            CandidateMainStop("s1", "KYO", "JP", "Asia/Tokyo", 2, 30000),
        ),
        transits=(
            CandidateTransit(
                "ct0",
                "s0",
                "s1",
                "SPECIFIED",
                estimated_minor=14000,
                estimated_duration_minutes=135,
            ),
        ),
    )

    plan = TripPlan(
        plan_id="prop-plan",
        plan_revision=1,
        plan_revision_id="prop-plan-rev-1",
        trip_state="PLANNING",
        total_days=45,
        expected_travelers=2,
        legs=(
            TripLeg("l0", "TYO", "JP", "Asia/Tokyo", 1, 3, 2, estimated_minor=40000),
            TripLeg("l1", "KYO", "JP", "Asia/Tokyo", 3, 5, 2, estimated_minor=30000),
        ),
        inter_leg_transits=(
            InterLegTransit(
                "tr0",
                "l0",
                "l1",
                "SPECIFIED",
                departure_day=3,
                estimated_minor=14000,
                estimated_duration_minutes=135,
            ),
        ),
    )

    next_id = 10
    for step in range(500):
        if step % 2 == 0:
            action = rng.choice(["insert", "remove", "reorder"])
            if action == "insert" and len(route.main_stops) < 12:
                city, country, tz = rng.choice(city_pool)
                idx = rng.randint(0, len(route.main_stops))
                cmd: CandidateStructureCommand = CandidateInsertStopCommand(
                    stop=CandidateMainStop(
                        f"s{next_id}", city, country, tz, rng.randint(0, 2), 10000
                    ),
                    insert_index=idx,
                )
                next_id += 1
            elif action == "remove" and len(route.main_stops) > 1:
                target = rng.choice(route.main_stops).stop_id
                cmd = CandidateRemoveStopCommand(stop_id=target)
            else:
                perm = [s.stop_id for s in route.main_stops]
                rng.shuffle(perm)
                cmd = CandidateReorderStopsCommand(ordered_stop_ids=tuple(perm))

            prev = preview_candidate_route_structure_change(
                route,
                cmd,
                now_utc=NOW,
                rule_set_version=ROUTE_RULE_SET_VERSION,
            )
            if prev.can_proceed_with_decisions:
                reusable_set = set(prev.reusable_broken_transit_ids)
                decisions = CandidateStructureDecisions(
                    confirm_adjacent_city_merge=bool(prev.adjacent_merge_pairs),
                    transit_data_actions=tuple(
                        (tid, "REUSE" if tid in reusable_set else "KEEP_IN_NEEDS_REVIEW")
                        for tid in prev.broken_transits_with_data_ids
                    ),
                    day_trip_actions=tuple(
                        (dt_id, CandidateDayTripDecision("REMOVE"))
                        for dt_id in prev.orphaned_day_trip_ids
                    ),
                )
                updated_route = apply_candidate_route_structure_change(
                    route,
                    cmd,
                    prev,
                    decisions=decisions,
                    now_utc=NOW,
                )
                assert updated_route.route_revision == route.route_revision + 1
                assert len(updated_route.transits) == len(updated_route.main_stops) - 1
                assert validate_candidate_route(updated_route).is_structurally_valid
                assert 1 <= len(updated_route.main_stops) <= MAX_TRIP_LEGS
                assert updated_route.total_days <= MAX_TRIP_DAYS
                route = updated_route
        else:
            p_action = rng.choice(["insert", "remove", "move"])
            if p_action == "insert" and len(plan.legs) < 10:
                city, country, tz = rng.choice(city_pool)
                idx = rng.randint(0, len(plan.legs))
                p_cmd: StructureCommand = InsertTripLegCommand(
                    new_leg=TripLeg(f"l{next_id}", city, country, tz, 1, 2, rng.randint(0, 2)),
                    insert_index=idx,
                    duration_strategy="EXTEND_TRIP",
                    added_days=rng.randint(0, 2),
                )
                next_id += 1
            elif p_action == "remove" and len(plan.legs) > 1:
                p_cmd = RemoveTripLegCommand(leg_id=rng.choice(plan.legs).leg_id)
            else:
                l_perm = [leg.leg_id for leg in plan.legs]
                rng.shuffle(l_perm)
                p_cmd = MoveTripLegCommand(new_leg_order=tuple(l_perm))

            p_prev = preview_structure_change(plan, p_cmd, now_utc=NOW)
            if p_prev.can_proceed_with_decisions:
                p_decisions = StructureChangeDecisions(
                    confirm_adjacent_city_merge=bool(p_prev.adjacent_merge_pairs),
                    transit_data_actions=tuple(
                        (tid, "KEEP_IN_NEEDS_REVIEW")
                        for tid in p_prev.broken_transits_with_data_ids
                    ),
                    day_trip_actions=tuple(
                        (dt_id, DayTripDecision("REMOVE")) for dt_id in p_prev.orphaned_day_trip_ids
                    ),
                    hard_booking_actions=tuple(
                        (bid, "KEEP_IN_NEEDS_REVIEW") for bid in p_prev.affected_hard_booking_ids
                    ),
                )
                updated_plan = apply_structure_change(
                    plan,
                    p_cmd,
                    p_prev,
                    decisions=p_decisions,
                    now_utc=NOW,
                )
                assert updated_plan.plan_revision == plan.plan_revision + 1
                assert len(updated_plan.inter_leg_transits) == len(updated_plan.legs) - 1
                assert_plan_invariants(updated_plan)
                plan = updated_plan


def test_remove_leg_and_day_trip_emit_needs_review_entries_for_standalone_hard_bookings() -> None:
    """RemoveTripLeg and RemoveDayTrip must emit deduplicated NeedsReviewEntry rows."""
    plan = TripPlan(
        plan_id="plan-rm-hb",
        plan_revision=1,
        plan_revision_id="plan-rm-hb-rev-1",
        trip_state="PLANNING",
        total_days=7,
        expected_travelers=2,
        legs=(
            TripLeg("leg-tyo", "TYO", "JP", "Asia/Tokyo", 1, 3, 2, estimated_minor=40000),
            TripLeg("leg-kyo", "KYO", "JP", "Asia/Tokyo", 3, 5, 2, estimated_minor=30000),
            TripLeg("leg-osa", "OSA", "JP", "Asia/Tokyo", 5, 7, 2, estimated_minor=30000),
        ),
        inter_leg_transits=(
            InterLegTransit("tr-1", "leg-tyo", "leg-kyo", "SPECIFIED", departure_day=3),
            InterLegTransit("tr-2", "leg-kyo", "leg-osa", "SPECIFIED", departure_day=5),
        ),
        day_trips=(
            DayTripDestination(
                day_trip_id="dt-nara",
                base_leg_id="leg-osa",
                city_code="NAR",
                country_code="JP",
                scheduled_day=6,
                return_minute_of_day=1080,
                place_ids=("pl-todaiji",),
            ),
            DayTripDestination(
                day_trip_id="dt-kobe",
                base_leg_id="leg-osa",
                city_code="UKB",
                country_code="JP",
                scheduled_day=7,
                return_minute_of_day=1140,
                place_ids=("pl-harborland",),
            ),
        ),
        schedule_items=(
            ScheduleItemRecord(
                item_id="hb-leg-osa-dinner",
                title="Osaka Kaiseki",
                leg_id="leg-osa",
                day_trip_id=None,
                day_index=6,
                start_minute=1140,
                end_minute=1260,
                fixity="HARD_BOOKING",
                status="SCHEDULED",
                booking_id=None,
            ),
            ScheduleItemRecord(
                item_id="hb-dt-nara-tea",
                title="Nara Tea Ceremony",
                leg_id=None,
                day_trip_id="dt-nara",
                day_index=6,
                start_minute=600,
                end_minute=720,
                fixity="HARD_BOOKING",
                status="SCHEDULED",
                booking_id=None,
            ),
            ScheduleItemRecord(
                item_id="hb-dt-kobe-beef",
                title="Kobe Teppanyaki",
                leg_id="leg-osa",
                day_trip_id="dt-kobe",
                day_index=7,
                start_minute=780,
                end_minute=900,
                fixity="HARD_BOOKING",
                status="SCHEDULED",
                booking_id=None,
            ),
        ),
    )

    # 1. RemoveDayTrip(dt-nara): requires explicit decision & creates NeedsReviewEntry.
    rm_dt_cmd = RemoveDayTripCommand(day_trip_id="dt-nara")
    rm_dt_prev = preview_structure_change(plan, rm_dt_cmd, now_utc=NOW)
    assert rm_dt_prev.affected_hard_booking_item_ids == ("hb-dt-nara-tea",)

    with pytest.raises(HardBookingProtectionError) as exc_missing_dt:
        apply_structure_change(plan, rm_dt_cmd, rm_dt_prev, now_utc=NOW)
    assert exc_missing_dt.value.code == "HARD_BOOKING_DECISION_REQUIRED"

    with pytest.raises(HardBookingProtectionError) as exc_reattach_dt:
        apply_structure_change(
            plan,
            rm_dt_cmd,
            rm_dt_prev,
            decisions=StructureChangeDecisions(
                hard_booking_actions=(("hb-dt-nara-tea", "REATTACH_IF_VALID"),)
            ),
            now_utc=NOW,
        )
    assert exc_reattach_dt.value.code == "HARD_BOOKING_REATTACH_INVALID"

    after_rm_dt = apply_structure_change(
        plan,
        rm_dt_cmd,
        rm_dt_prev,
        decisions=StructureChangeDecisions(
            hard_booking_actions=(("hb-dt-nara-tea", "KEEP_IN_NEEDS_REVIEW"),)
        ),
        now_utc=NOW,
    )
    dt_item_after = next(it for it in after_rm_dt.schedule_items if it.item_id == "hb-dt-nara-tea")
    assert dt_item_after.status == "NEEDS_REVIEW"
    dt_nr = [nr for nr in after_rm_dt.needs_review if nr.source_id == "hb-dt-nara-tea"]
    assert dt_nr == [
        NeedsReviewEntry(
            entry_id="nr-hb-item-hb-dt-nara-tea",
            source_kind="SCHEDULE_ITEM",
            source_id="hb-dt-nara-tea",
            reason="STRUCTURAL_ROUTE_CHANGE",
            original_target_id="dt-nara",
        )
    ]
    assert_plan_invariants(after_rm_dt)

    # 2. RemoveTripLeg(leg-osa): covers direct leg item, removed orphaned day-trip item
    #    (leg_id=None), and reassigned orphaned day-trip item (deduplicated out-of-range).
    rm_leg_cmd = RemoveTripLegCommand(leg_id="leg-osa")
    rm_leg_prev = preview_structure_change(plan, rm_leg_cmd, now_utc=NOW)
    assert set(rm_leg_prev.affected_hard_booking_item_ids) == {
        "hb-leg-osa-dinner",
        "hb-dt-nara-tea",
        "hb-dt-kobe-beef",
    }

    with pytest.raises(HardBookingProtectionError) as exc_missing_leg:
        apply_structure_change(
            plan,
            rm_leg_cmd,
            rm_leg_prev,
            decisions=StructureChangeDecisions(
                day_trip_actions=(
                    ("dt-nara", DayTripDecision("REMOVE")),
                    ("dt-kobe", DayTripDecision("REASSIGN_LEG", target_leg_id="leg-kyo")),
                ),
                transit_data_actions=(("tr-2", "KEEP_IN_NEEDS_REVIEW"),),
                hard_booking_actions=(
                    ("hb-leg-osa-dinner", "KEEP_IN_NEEDS_REVIEW"),
                    ("hb-dt-kobe-beef", "KEEP_IN_NEEDS_REVIEW"),
                ),
            ),
            now_utc=NOW,
        )
    assert exc_missing_leg.value.code == "HARD_BOOKING_DECISION_REQUIRED"

    after_rm_leg = apply_structure_change(
        plan,
        rm_leg_cmd,
        rm_leg_prev,
        decisions=StructureChangeDecisions(
            day_trip_actions=(
                ("dt-nara", DayTripDecision("REMOVE")),
                ("dt-kobe", DayTripDecision("REASSIGN_LEG", target_leg_id="leg-kyo")),
            ),
            transit_data_actions=(("tr-2", "KEEP_IN_NEEDS_REVIEW"),),
            hard_booking_actions=(
                ("hb-leg-osa-dinner", "KEEP_IN_NEEDS_REVIEW"),
                ("hb-dt-nara-tea", "KEEP_IN_NEEDS_REVIEW"),
                ("hb-dt-kobe-beef", "KEEP_IN_NEEDS_REVIEW"),
            ),
        ),
        now_utc=NOW,
    )
    items_by_id = {it.item_id: it for it in after_rm_leg.schedule_items}
    assert items_by_id["hb-leg-osa-dinner"].status == "NEEDS_REVIEW"
    assert items_by_id["hb-dt-nara-tea"].status == "NEEDS_REVIEW"
    assert items_by_id["hb-dt-kobe-beef"].status == "NEEDS_REVIEW"
    assert items_by_id["hb-dt-kobe-beef"].leg_id == "leg-kyo"

    nr_by_id = {nr.entry_id: nr for nr in after_rm_leg.needs_review}
    # Zero duplicate entry_ids even though hb-dt-kobe-beef is also outside leg-kyo's window.
    assert len(nr_by_id) == len(after_rm_leg.needs_review)
    assert nr_by_id["nr-hb-item-hb-leg-osa-dinner"] == NeedsReviewEntry(
        entry_id="nr-hb-item-hb-leg-osa-dinner",
        source_kind="SCHEDULE_ITEM",
        source_id="hb-leg-osa-dinner",
        reason="STRUCTURAL_ROUTE_CHANGE",
        original_target_id="leg-osa",
    )
    assert nr_by_id["nr-hb-item-hb-dt-nara-tea"] == NeedsReviewEntry(
        entry_id="nr-hb-item-hb-dt-nara-tea",
        source_kind="SCHEDULE_ITEM",
        source_id="hb-dt-nara-tea",
        reason="STRUCTURAL_ROUTE_CHANGE",
        original_target_id="dt-nara",
    )
    assert nr_by_id["nr-hb-item-hb-dt-kobe-beef"] == NeedsReviewEntry(
        entry_id="nr-hb-item-hb-dt-kobe-beef",
        source_kind="SCHEDULE_ITEM",
        source_id="hb-dt-kobe-beef",
        reason="STRUCTURAL_ROUTE_CHANGE",
        original_target_id="dt-kobe",
    )
    assert_plan_invariants(after_rm_leg)
