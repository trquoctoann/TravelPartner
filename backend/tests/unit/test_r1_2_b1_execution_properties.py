"""Seeded randomized property suite for R1.2-B1 execution invariants (B1-PROP-01).

Runs 600 nontrivial randomized scenarios (300 Ripple Shift + 300 Disruption Recovery)
using deterministic seed `20261211` with zero third-party dependencies.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace

import pytest

from travel_partner.modules.exploration.domain.entities import ScheduleFixity
from travel_partner.modules.itinerary.domain import (
    BackupCandidate,
    BookingSnapshot,
    DisruptionDecisions,
    DisruptionItemDecision,
    DisruptionRecoveryRequest,
    DisruptionTrigger,
    ExecutionDomainError,
    ExecutionScheduleContext,
    ExecutionScheduleItem,
    ExecutionStatus,
    ExecutionTimeBasis,
    GeoPoint,
    LegExecutionContext,
    LocalTimeWindow,
    PlaceAvailability,
    RippleItemDecision,
    RippleShiftDecisions,
    RippleShiftRequest,
    SourceRevisions,
    TravelEstimate,
    TripWarningSettings,
    apply_disruption_recovery,
    apply_ripple_shift,
    preview_disruption_recovery,
    preview_ripple_shift,
)

PROPERTY_SEED = 20261211
RIPPLE_SCENARIO_COUNT = 300
DISRUPTION_SCENARIO_COUNT = 300


def _build_randomized_context(
    rng: random.Random,
    scenario_idx: int,
    stats: Counter[str],
) -> tuple[ExecutionScheduleContext, list[str], list[str], list[str]]:
    """Construct a nontrivial multi-leg schedule with all fixities, FIXED_INSTANT, and DONE."""
    leg_primary = LegExecutionContext("leg-tyo", "TYO", "JP", "Asia/Tokyo", 1, 5)
    leg_other = LegExecutionContext("leg-osa", "OSA", "JP", "Asia/Tokyo", 1, 5)

    items: list[ExecutionScheduleItem] = []
    bookings: list[BookingSnapshot] = []
    avails: list[PlaceAvailability] = []
    estimates: list[TravelEstimate] = []
    item_revs: list[tuple[str, int]] = []
    booking_revs: list[tuple[str, int]] = []

    protected_ids: list[str] = []
    eligible_flex_ids: list[str] = []
    unrelated_ids: list[str] = []

    cursor_min = 8 * 60 + rng.choice((0, 15, 30))
    n_primary = rng.randint(5, 8)
    prev_primary_id: str | None = None

    for j in range(n_primary):
        iid = f"p{scenario_idx}-it-{j}"
        item_revs.append((iid, 1))
        dur = rng.choice((30, 45, 60, 75, 90))
        hh, mm = divmod(cursor_min, 60)
        local_t = f"{hh:02d}:{mm:02d}:00"

        # Guarantee meaningful distribution of all fixities, FIXED_INSTANT, and DONE
        fixity_pool: tuple[ScheduleFixity, ...] = (
            "FLEXIBLE",
            "FLEXIBLE",
            "PINNED",
            "HARD_BOOKING",
        )
        fixity: ScheduleFixity
        exec_status: ExecutionStatus
        time_basis: ExecutionTimeBasis
        if j == 0 and scenario_idx % 3 == 0:
            fixity = "FLEXIBLE"
            exec_status = "DONE"
            time_basis = "FIXED_LOCAL"
        elif j == 1:
            fixity = "FLEXIBLE"
            exec_status = "PLANNED"
            time_basis = "FIXED_LOCAL"
        elif j == n_primary - 1 and scenario_idx % 2 == 0:
            fixity = "FLEXIBLE"
            exec_status = "PLANNED"
            time_basis = "FIXED_INSTANT"
        else:
            fixity = rng.choice(fixity_pool)
            exec_status = "PLANNED"
            time_basis = "FIXED_LOCAL"

        stats[f"fixity:{fixity}"] += 1
        stats[f"time_basis:{time_basis}"] += 1
        if exec_status == "DONE":
            stats["status:DONE"] += 1

        bk_id: str | None = None
        buf = 0
        if fixity == "HARD_BOOKING":
            bk_id = f"p{scenario_idx}-bk-{j}"
            buf = rng.choice((0, 15, 30))
            booking_revs.append((bk_id, 1))
            bookings.append(
                BookingSnapshot(
                    booking_id=bk_id,
                    title=f"Hard Booking {j}",
                    is_hard_booking=True,
                    target_kind="LEG",
                    target_id="leg-tyo",
                    status="ACTIVE",
                    time_basis="FIXED_LOCAL",
                    iana_timezone="Asia/Tokyo",
                    local_date="2026-05-10",
                    local_time=local_t,
                    check_in_buffer_minutes=buf,
                )
            )

        if time_basis == "FIXED_INSTANT":
            # Asia/Tokyo is UTC+9 -> subtract 540 min (cursor_min >= 540 by j >= 2)
            utc_start_min = max(0, cursor_min - 540)
            uh, um = divmod(utc_start_min, 60)
            eh, em = divmod(utc_start_min + dur, 60)
            it = ExecutionScheduleItem(
                item_id=iid,
                title=f"Shinkansen {j}",
                kind="FREE_REST",
                fixity=fixity,
                execution_status=exec_status,
                schedule_status="SCHEDULED",
                leg_id="leg-tyo",
                day_index=1,
                time_basis="FIXED_INSTANT",
                iana_timezone="Asia/Tokyo",
                duration_minutes=dur,
                start_utc=f"2026-05-10T{uh:02d}:{um:02d}:00Z",
                end_utc=f"2026-05-10T{eh:02d}:{em:02d}:00Z",
            )
            protected_ids.append(iid)
        else:
            pid = f"p{scenario_idx}-pl-{j}"
            close_min = rng.choice((1020, 1080, 1140, 1200))
            it = ExecutionScheduleItem(
                item_id=iid,
                title=f"Spot {j}",
                kind="SINGLE_PLACE",
                fixity=fixity,
                execution_status=exec_status,
                schedule_status="SCHEDULED",
                leg_id="leg-tyo",
                day_index=1,
                time_basis="FIXED_LOCAL",
                iana_timezone="Asia/Tokyo",
                duration_minutes=dur,
                local_date="2026-05-10",
                local_time=local_t,
                place_id=pid,
                booking_id=bk_id,
                check_in_buffer_minutes=buf,
                is_must_go=rng.choice((True, False)),
                indoor_suitable=rng.choice((True, False)),
                location=GeoPoint(f"35.{6400 + j * 11:04d}", f"139.{6900 + j * 13:04d}"),
            )
            avails.append(
                PlaceAvailability(
                    place_id=pid,
                    local_date="2026-05-10",
                    status="KNOWN_OPEN",
                    opening_windows=(LocalTimeWindow(480, close_min),),
                    indoor_suitable=bool(it.indoor_suitable),
                )
            )
            if fixity in ("PINNED", "HARD_BOOKING") or exec_status == "DONE":
                protected_ids.append(iid)
            else:
                eligible_flex_ids.append(iid)

        items.append(it)
        if prev_primary_id is not None:
            estimates.append(
                TravelEstimate(
                    from_item_id=prev_primary_id,
                    to_item_id=iid,
                    mode="PUBLIC_TRANSIT",
                    duration_minutes=rng.choice((0, 10, 15, 20)),
                )
            )
        prev_primary_id = iid
        cursor_min += dur + rng.choice((15, 20, 30, 45))

    # Unrelated day item (day 2, same leg) and unrelated leg item (leg-osa, day 1)
    for extra_id, leg_id, day_i, d_str in (
        (f"p{scenario_idx}-day2", "leg-tyo", 2, "2026-05-11"),
        (f"p{scenario_idx}-osa", "leg-osa", 1, "2026-05-12"),
    ):
        item_revs.append((extra_id, 1))
        unrelated_ids.append(extra_id)
        items.append(
            ExecutionScheduleItem(
                item_id=extra_id,
                title=f"Unrelated {extra_id}",
                kind="FREE_REST",
                fixity="FLEXIBLE",
                execution_status="PLANNED",
                schedule_status="SCHEDULED",
                leg_id=leg_id,
                day_index=day_i,
                time_basis="FIXED_LOCAL",
                iana_timezone="Asia/Tokyo",
                duration_minutes=60,
                local_date=d_str,
                local_time="10:00:00",
            )
        )
    stats["unrelated_scope_items"] += len(unrelated_ids)

    backups = (
        BackupCandidate(
            place_id=f"p{scenario_idx}-bkpl-1",
            title="Indoor Gallery Backup",
            leg_id="leg-tyo",
            location=GeoPoint("35.6700", "139.7100"),
            indoor_suitable=True,
            is_must_go=True,
        ),
    )
    avails.append(
        PlaceAvailability(
            place_id=f"p{scenario_idx}-bkpl-1",
            local_date="2026-05-10",
            status="KNOWN_OPEN",
            opening_windows=(LocalTimeWindow(420, 1320),),
            indoor_suitable=True,
        )
    )

    ctx = ExecutionScheduleContext(
        trip_id=f"trip-prop-{scenario_idx}",
        plan_id=f"plan-prop-{scenario_idx}",
        trip_currency="JPY",
        source_revisions=SourceRevisions(
            trip_version=1,
            plan_revision=1,
            settings_revision=1,
            item_revisions=tuple(sorted(item_revs)),
            booking_revisions=tuple(sorted(booking_revs)),
            availability_revision="avail-v1",
            travel_estimates_revision="travel-v1",
        ),
        legs=(leg_primary, leg_other),
        items=tuple(items),
        bookings=tuple(bookings),
        warning_settings=TripWarningSettings(missing_meal_enabled=False),
        place_availabilities=tuple(avails),
        travel_estimates=tuple(estimates),
        backup_candidates=backups,
        tzdb_version="iana-2026f",
    )
    return ctx, protected_ids, eligible_flex_ids, unrelated_ids


def _assert_protected_and_unrelated_unchanged(
    original: ExecutionScheduleContext,
    updated: ExecutionScheduleContext,
    protected_ids: list[str],
    unrelated_ids: list[str],
) -> None:
    orig_map = {it.item_id: it.to_canonical_dict() for it in original.items}
    upd_map = {it.item_id: it.to_canonical_dict() for it in updated.items}
    assert set(orig_map.keys()) == set(upd_map.keys())
    assert updated.bookings == original.bookings
    for pid in protected_ids:
        assert upd_map[pid] == orig_map[pid], f"Protected item {pid} was mutated!"
    for uid in unrelated_ids:
        assert upd_map[uid] == orig_map[uid], f"Unrelated-scope item {uid} was mutated!"


def test_r1_2_b1_600_seeded_randomized_ripple_and_disruption_invariants() -> None:
    """Verify 600 nontrivial seeded randomized Ripple & Disruption scenarios."""
    rng = random.Random(PROPERTY_SEED)  # noqa: S311
    stats: Counter[str] = Counter()

    # ------------------------------------------------------------------
    # Part 1: 300 nontrivial Ripple Shift scenarios
    # ------------------------------------------------------------------
    for i in range(RIPPLE_SCENARIO_COUNT):
        ctx, protected_ids, eligible_flex_ids, unrelated_ids = _build_randomized_context(
            rng, i, stats
        )
        assert eligible_flex_ids, "Every scenario must have at least one eligible flexible item"
        before_canon = ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version)

        anchor_id = eligible_flex_ids[0]
        delta = rng.choice((15, 30, 45, 60, 90))
        req = RippleShiftRequest(
            anchor_item_id=anchor_id,
            delta_minutes=delta,
            scope_leg_id="leg-tyo",
            scope_day_index=1,
        )
        prev = preview_ripple_shift(ctx, req)
        stats["op:RIPPLE_SHIFT"] += 1
        assert prev.is_noop is False
        assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon

        # Determinism & device-timezone invariance
        prev_repeat = preview_ripple_shift(replace(ctx, device_timezone="Pacific/Kiritimati"), req)
        assert prev_repeat.to_canonical_dict() == prev.to_canonical_dict()
        assert prev_repeat.preview_input_hash == prev.preview_input_hash

        # Exercise protected-item decision rejection every 10th scenario with a protected item
        if protected_ids and i % 10 == 0:
            bad_req = replace(
                req,
                decisions=RippleShiftDecisions(
                    item_actions={
                        protected_ids[0]: RippleItemDecision(
                            action="SHORTEN", new_duration_minutes=15
                        )
                    }
                ),
            )
            with pytest.raises(ExecutionDomainError) as exc_prot:
                preview_ripple_shift(ctx, bad_req)
            assert exc_prot.value.code == "PROTECTED_ITEM_MUTATION_FORBIDDEN"
            assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon
            stats["rejected:PROTECTED_ITEM_MUTATION_FORBIDDEN"] += 1

        if prev.can_apply:
            # Exercise stale-revision rejection every 12th clean scenario
            if i % 12 == 0:
                stale_ctx = replace(
                    ctx,
                    source_revisions=replace(ctx.source_revisions, plan_revision=2),
                )
                with pytest.raises(ExecutionDomainError) as exc_st:
                    apply_ripple_shift(stale_ctx, req, prev)
                assert exc_st.value.code == "STALE_PREVIEW_REVISION"
                stats["rejected:STALE_PREVIEW_REVISION"] += 1

            # Exercise tampered-hash rejection every 15th clean scenario
            if i % 15 == 0:
                with pytest.raises(ExecutionDomainError) as exc_hm:
                    apply_ripple_shift(ctx, req, replace(prev, preview_input_hash="f" * 64))
                assert exc_hm.value.code == "PREVIEW_HASH_MISMATCH"
                stats["rejected:PREVIEW_HASH_MISMATCH"] += 1

            applied = apply_ripple_shift(ctx, req, prev)
            stats["applied:RIPPLE_DIRECT_SHIFT"] += 1
            assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon
            _assert_protected_and_unrelated_unchanged(
                ctx, applied.updated_context, protected_ids, unrelated_ids
            )
        else:
            # Blocked preview MUST reject direct apply with DECISION_REQUIRED and zero mutation
            with pytest.raises(ExecutionDomainError) as exc_blk:
                apply_ripple_shift(ctx, req, prev)
            assert exc_blk.value.code == "DECISION_REQUIRED"
            assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon
            stats["rejected:DECISION_REQUIRED"] += 1

            # Resolve conflicting flexible items via KEEP_NEEDS_REVIEW or SKIP_TO_BACKUP
            red_ids = {
                iid
                for rf in prev.resulting_conflicts.red_errors
                for iid in rf.affected_item_ids
                if iid in eligible_flex_ids
            }
            if red_ids:
                mode = i % 2
                if mode == 0:
                    actions = {
                        iid: RippleItemDecision(action="KEEP_NEEDS_REVIEW") for iid in red_ids
                    }
                    req_res = replace(req, decisions=RippleShiftDecisions(item_actions=actions))
                    prev_res = preview_ripple_shift(ctx, req_res)
                    assert prev_res.can_apply is True
                    if i % 10 == 0:
                        stale_c = replace(
                            ctx,
                            source_revisions=replace(ctx.source_revisions, plan_revision=2),
                        )
                        with pytest.raises(ExecutionDomainError) as exc_st2:
                            apply_ripple_shift(stale_c, req_res, prev_res)
                        assert exc_st2.value.code == "STALE_PREVIEW_REVISION"
                        stats["rejected:STALE_PREVIEW_REVISION"] += 1
                    if i % 12 == 0:
                        with pytest.raises(ExecutionDomainError) as exc_hm2:
                            apply_ripple_shift(
                                ctx, req_res, replace(prev_res, preview_input_hash="a" * 64)
                            )
                        assert exc_hm2.value.code == "PREVIEW_HASH_MISMATCH"
                        stats["rejected:PREVIEW_HASH_MISMATCH"] += 1
                    # Red conflicts MUST remain visibly retained after KEEP_NEEDS_REVIEW!
                    assert len(prev_res.resulting_conflicts.red_errors) >= len(
                        prev.resulting_conflicts.red_errors
                    )
                    applied = apply_ripple_shift(ctx, req_res, prev_res)
                    assert len(applied.resulting_conflicts.red_errors) >= 1
                    stats["applied:RIPPLE_KEEP_NEEDS_REVIEW"] += 1
                else:
                    actions = {
                        iid: RippleItemDecision(action="SKIP_TO_BACKUP", return_to_backup=True)
                        for iid in red_ids
                    }
                    req_res = replace(req, decisions=RippleShiftDecisions(item_actions=actions))
                    prev_res = preview_ripple_shift(ctx, req_res)
                    if prev_res.can_apply:
                        applied = apply_ripple_shift(ctx, req_res, prev_res)
                        stats["applied:RIPPLE_SKIP_TO_BACKUP"] += 1
                    else:
                        continue
                assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon
                _assert_protected_and_unrelated_unchanged(
                    ctx, applied.updated_context, protected_ids, unrelated_ids
                )

    # ------------------------------------------------------------------
    # Part 2: 300 nontrivial Disruption Recovery scenarios
    # ------------------------------------------------------------------
    triggers: tuple[DisruptionTrigger, ...] = (
        "DELAY",
        "CANCELLATION",
        "PLACE_CLOSED",
        "BAD_WEATHER",
    )
    for j in range(DISRUPTION_SCENARIO_COUNT):
        scenario_idx = RIPPLE_SCENARIO_COUNT + j
        ctx, protected_ids, eligible_flex_ids, unrelated_ids = _build_randomized_context(
            rng, scenario_idx, stats
        )
        before_canon = ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version)
        trig = triggers[j % len(triggers)]
        stats[f"trigger:{trig}"] += 1
        stats["op:DISRUPTION_RECOVERY"] += 1

        target_flex = eligible_flex_ids[0]
        delay = rng.choice((15, 30, 45, 60)) if trig in ("DELAY", "CANCELLATION") else 0
        req_d = DisruptionRecoveryRequest(
            trigger=trig,
            scope_leg_id="leg-tyo",
            scope_day_index=1,
            resume_after_utc="2026-05-09T23:00:00Z",
            disrupted_item_id=target_flex if trig == "PLACE_CLOSED" else None,
            delay_minutes=delay,
            current_location=(GeoPoint("35.6650", "139.7050") if j % 3 == 0 else None),
        )
        prev_d = preview_disruption_recovery(ctx, req_d)
        assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon

        # Device-timezone invariance
        prev_d_pago = preview_disruption_recovery(
            replace(ctx, device_timezone="Pacific/Pago_Pago"), req_d
        )
        assert prev_d_pago.to_canonical_dict() == prev_d.to_canonical_dict()

        if prev_d.can_apply:
            # Apply a valid explicit action on target_flex (SHORTEN, DEFER_TO_DAY, or SWAP)
            choice_kind = j % 3
            if choice_kind == 0:
                dec = DisruptionItemDecision(action="SHORTEN", new_duration_minutes=15)
                label = "applied:DISRUPTION_SHORTEN"
            elif choice_kind == 1:
                dec = DisruptionItemDecision(action="DEFER_TO_DAY", target_day_index=2)
                label = "applied:DISRUPTION_DEFER_TO_DAY"
            else:
                dec = DisruptionItemDecision(
                    action="SWAP_WITH_BACKUP",
                    backup_place_id=f"p{scenario_idx}-bkpl-1",
                    return_to_backup=True,
                )
                label = "applied:DISRUPTION_SWAP_WITH_BACKUP"
            req_act = replace(req_d, decisions=DisruptionDecisions(item_actions={target_flex: dec}))
            prev_act = preview_disruption_recovery(ctx, req_act)
            if prev_act.can_apply:
                applied_d = apply_disruption_recovery(ctx, req_act, prev_act)
                stats[label] += 1
                assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon
                _assert_protected_and_unrelated_unchanged(
                    ctx, applied_d.updated_context, protected_ids, unrelated_ids
                )
        else:
            with pytest.raises(ExecutionDomainError) as exc_dblk:
                apply_disruption_recovery(ctx, req_d, prev_d)
            assert exc_dblk.value.code == "DECISION_REQUIRED"
            assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon
            stats["rejected:DISRUPTION_DECISION_REQUIRED"] += 1

            # Resolve blocked flexible items via SWAP_WITH_BACKUP (for PLACE_CLOSED) or SKIP
            red_flex = {
                iid
                for rf in prev_d.resulting_conflicts.red_errors
                for iid in rf.affected_item_ids
                if iid in eligible_flex_ids
            }
            if red_flex:
                act_map: dict[str, DisruptionItemDecision] = {}
                for iid in red_flex:
                    if trig == "PLACE_CLOSED" and iid == target_flex:
                        act_map[iid] = DisruptionItemDecision(
                            action="SWAP_WITH_BACKUP",
                            backup_place_id=f"p{scenario_idx}-bkpl-1",
                            return_to_backup=True,
                        )
                    else:
                        act_map[iid] = DisruptionItemDecision(
                            action="SKIP_TO_BACKUP", return_to_backup=True
                        )
                req_res_d = replace(req_d, decisions=DisruptionDecisions(item_actions=act_map))
                prev_res_d = preview_disruption_recovery(ctx, req_res_d)
                if prev_res_d.can_apply:
                    applied_d = apply_disruption_recovery(ctx, req_res_d, prev_res_d)
                    stats["applied:DISRUPTION_MITIGATED"] += 1
                    assert ctx.to_canonical_dict(tzdb_version=ctx.tzdb_version) == before_canon
                    _assert_protected_and_unrelated_unchanged(
                        ctx, applied_d.updated_context, protected_ids, unrelated_ids
                    )

    # Assert meaningful nonzero coverage across EVERY required B1-PROP-01 dimension
    assert stats["op:RIPPLE_SHIFT"] == RIPPLE_SCENARIO_COUNT
    assert stats["op:DISRUPTION_RECOVERY"] == DISRUPTION_SCENARIO_COUNT
    assert stats["op:RIPPLE_SHIFT"] + stats["op:DISRUPTION_RECOVERY"] == 600
    assert stats["fixity:FLEXIBLE"] > 0
    assert stats["fixity:PINNED"] > 0
    assert stats["fixity:HARD_BOOKING"] > 0
    assert stats["time_basis:FIXED_INSTANT"] > 0
    assert stats["status:DONE"] > 0
    assert stats["unrelated_scope_items"] == 1200
    for t in triggers:
        assert stats[f"trigger:{t}"] == 75
    assert stats["rejected:PROTECTED_ITEM_MUTATION_FORBIDDEN"] > 0
    assert stats["rejected:STALE_PREVIEW_REVISION"] > 0
    assert stats["rejected:PREVIEW_HASH_MISMATCH"] > 0
    assert stats["rejected:DECISION_REQUIRED"] > 0
    assert stats["rejected:DISRUPTION_DECISION_REQUIRED"] > 0
    assert stats["applied:RIPPLE_KEEP_NEEDS_REVIEW"] > 0
    assert stats["applied:RIPPLE_SKIP_TO_BACKUP"] > 0
    assert stats["applied:DISRUPTION_SWAP_WITH_BACKUP"] > 0
    assert stats["applied:DISRUPTION_DEFER_TO_DAY"] > 0
    assert stats["applied:DISRUPTION_SHORTEN"] > 0
    assert stats["applied:DISRUPTION_MITIGATED"] > 0

    print(f"\n[B1-PROP-01] seed={PROPERTY_SEED} stats={dict(sorted(stats.items()))}")
